"""The editors bundle: the manifest that pins it, its download and unpacking into the user's cache,
the Node it runs with, and what it may and may not hold."""
import asyncio
import dataclasses
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

import pytest
import yaml
from aiohttp import web
from aiohttp.test_utils import TestServer

from html_mcp_web import cli
from html_mcp_web.config import Config
from html_mcp_web.native import editors
from html_mcp_web.native.editors import EditorsError
from html_mcp_web.server import HtmlReviewServer
from tests.native import BUNDLE, needs_editors

REPO = Path(__file__).resolve().parent.parent
LOCK = REPO / "editors" / "package-lock.json"
LOCK_SHA = "a" * 64
COMMIT = "c" * 40
# No package of these may be installed (plan Global Constraints, spec Call 21): eigenpal's
# evaluation-licence and Pro packages, telemetry, the studio's AI client and what it pulls in.
FORBIDDEN_NAMES = re.compile(r"editor-api|@docx-editor\.dev/pro\b|docx-to-pdf|telemetry|superdoc|pptist|"
                             r"@anthropic-ai/|@opentelemetry/", re.IGNORECASE)
FORBIDDEN_LICENCES = re.compile(r"GPL|SSPL|BUSL|Commons-Clause|Elastic|SEE LICEN[CS]E|UNLICENSED|"
                                r"commercial|evaluation|proprietary", re.IGNORECASE)
# What the bundle ships its code and fonts under.
ALLOWED = {"MIT", "Apache-2.0", "ISC", "BSD-2-Clause", "BSD-3-Clause", "0BSD", "Zlib", "CC0-1.0", "Unlicense",
           "BlueOak-1.0.0", "OFL-1.1", "LicenseRef-GUST-Font-License", "GUST-Font-License-1.0", "LPPL-1.3c-or-later"}
FONT_LICENCES = {"OFL-1.1", "Apache-2.0", "MIT", "LicenseRef-GUST-Font-License", "GUST-Font-License-1.0"}
FONT = re.compile(r"\.(ttf|otf|woff2?)$", re.IGNORECASE)
# How rhwp-studio's built code holds the build's web-font switch: a function answering it, which
# the viewer settings' default calls. `!0` is true: external web fonts are off.
WEBFONT_SWITCH = re.compile(rb"function ([\w$]+)\(\)\{return(![01])\}function [\w$]+\(\)\{return\{"
                            rb"disableExternalWebFonts:\1\(\)\}\}")


def forbidden_packages(packages: dict[str, dict]) -> list[str]:
    """The packages, by lockfile key, that may not be installed: a forbidden name, a licence that
    is not free to ship, or none at all."""
    found = []
    for key, entry in packages.items():
        if not key:
            continue
        licence = entry.get("license")
        if FORBIDDEN_NAMES.search(key) or not isinstance(licence, str) or FORBIDDEN_LICENCES.search(licence):
            found.append(key)
    return found


def licence_ids(expression: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9.+-]+", expression)) - {"AND", "OR", "WITH"}


def archive(members: list[tuple[str, bytes | None, str | None]]) -> bytes:
    """A tar.gz of (name, bytes, link target) members: a file when bytes is given, a symbolic link
    when the target is."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for name, data, link in members:
            info = tarfile.TarInfo(name)
            if link is not None:
                info.type = tarfile.LNKTYPE if name.endswith("hard") else tarfile.SYMTYPE
                info.linkname = link
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return stream.getvalue()


def bundle(*extra: tuple[str, bytes | None, str | None]) -> bytes:
    return archive([("bundle.json", json.dumps({"lock_sha256": LOCK_SHA, "rhwp_commit": COMMIT}).encode(), None),
                    ("apps/hwp/index.html", b"<!doctype html>", None), *extra])


@pytest.fixture
def cache(tmp_path, monkeypatch):
    root = tmp_path / "editors"
    monkeypatch.setenv("HTML_MCP_EDITORS_DIR", str(root))
    return root


@pytest.fixture
async def served():
    """A local server answering /<name> with the bytes put in its dict, and its base URL."""
    files: dict[str, bytes] = {}

    async def answer(request):
        data = files.get(request.match_info["name"])
        if data is None:
            return web.Response(status=404)
        if isinstance(data, str):  # a redirect
            return web.Response(status=302, headers={"Location": data})
        if isinstance(data, tuple):  # bytes sent without a length, or a byte at a time
            data, how = data
            if how is True:
                return web.Response(body=data)
            reply = web.StreamResponse()
            await reply.prepare(request)
            for start in range(0, len(data), 1 if how == "drip" else 65536):
                await reply.write(data[start:start + (1 if how == "drip" else 65536)])
                if how == "drip":
                    await asyncio.sleep(0.05)
            await reply.write_eof()
            return reply
        return web.Response(body=data)

    app = web.Application()
    app.router.add_get("/{name}", answer)
    server = TestServer(app)
    await server.start_server()
    try:
        yield files, str(server.make_url("/"))
    finally:
        await server.close()


def pin(monkeypatch, tmp_path, url: str, data: bytes, sha256: str | None = None, size: int | None = None) -> dict:
    manifest = {"version": 1, "url": url, "sha256": sha256 or hashlib.sha256(data).hexdigest(),
                "size": len(data) if size is None else size, "lock_sha256": LOCK_SHA, "rhwp_commit": COMMIT}
    path = tmp_path / "editors.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(editors, "MANIFEST", path)
    return manifest


async def test_a_download_must_match_its_checksum(cache, served, monkeypatch, tmp_path):
    files, base = served
    data = files["bundle.tar.gz"] = bundle()
    pin(monkeypatch, tmp_path, base + "bundle.tar.gz", data, sha256="1" * 64)
    with pytest.raises(EditorsError, match="^the editors download did not match its checksum; nothing was installed$"):
        await asyncio.to_thread(editors.fetch)
    assert not cache.exists() or list(cache.iterdir()) == []
    assert editors.installed() is None

    # A right one is installed in a folder named by its checksum, an older version beside it is
    # removed, and a folder html-mcp-web did not make is left.
    manifest = pin(monkeypatch, tmp_path, base + "bundle.tar.gz", data)
    old, other = cache / "0123456789abcdef", cache / "notes"
    old.mkdir(parents=True)
    (old / "bundle.json").write_text("{}", encoding="utf-8")
    other.mkdir()
    seen = []
    folder = await asyncio.to_thread(editors.fetch, lambda done, total: seen.append((done, total)))
    assert folder == cache / manifest["sha256"][:16]
    assert editors.installed() == folder
    assert (folder / "apps" / "hwp" / "index.html").read_bytes() == b"<!doctype html>"
    assert not old.exists() and other.is_dir()
    assert seen[-1] == (len(data), len(data))
    assert sorted(path.name for path in cache.iterdir()) == sorted([folder.name, "notes"])

    # A bundle built from another lockfile is not the one the manifest names.
    (folder / "bundle.json").write_text(json.dumps({"lock_sha256": "b" * 64, "rhwp_commit": COMMIT}), encoding="utf-8")
    assert editors.installed() is None


async def test_the_pages_large_files_are_kept_compressed_too(cache, served, monkeypatch, tmp_path):
    """Catches: 29 MB compressed anew for each browser, and a small or a finished file kept twice."""
    files, base = served
    program = b"wasm " * 40_000
    data = files["bundle.tar.gz"] = bundle(("apps/hwp/a.wasm", program, None), ("apps/hwp/a.woff2", program, None),
                                           ("host/a.wasm", program, None), ("apps/hwp/a.js", b"1", None))
    pin(monkeypatch, tmp_path, base + "bundle.tar.gz", data)
    installed = await asyncio.to_thread(editors.fetch)
    assert [path.relative_to(installed).as_posix() for path in installed.rglob("*.gz")] == ["apps/hwp/a.wasm.gz"]
    assert gzip.decompress((installed / "apps/hwp/a.wasm.gz").read_bytes()) == program


async def test_a_failed_download_says_so_and_installs_nothing(cache, served, monkeypatch, tmp_path):
    _, base = served
    pin(monkeypatch, tmp_path, base + "missing.tar.gz", b"")
    with pytest.raises(EditorsError, match="could not download the editors"):
        await asyncio.to_thread(editors.fetch)
    assert not cache.exists() or list(cache.iterdir()) == []


def test_a_placeholder_manifest_says_so(cache, monkeypatch):
    """Review M6. Catches: editors.json before its release failing as a download or a checksum."""
    monkeypatch.setattr(editors, "manifest", lambda: {**json.loads(editors.MANIFEST.read_text("utf-8")),
                                                      "sha256": "0" * 64})
    with pytest.raises(EditorsError, match="names no released editors yet"):
        editors.fetch()


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://127.0.0.1/bundle.tar.gz",
                                 "http://example.com/bundle.tar.gz", "https:///bundle.tar.gz"])
def test_only_https_is_downloaded(cache, monkeypatch, tmp_path, url):
    # Refused before any connection: http only to this machine, for the tests.
    pin(monkeypatch, tmp_path, url, b"x")
    with pytest.raises(EditorsError, match="^the editors are downloaded over https only; refused "):
        editors.fetch()
    assert not cache.exists() or list(cache.iterdir()) == []


async def test_a_redirect_stays_on_https_and_its_host(cache, served, monkeypatch, tmp_path):
    files, base = served
    data = files["bundle.tar.gz"] = bundle()
    for target in (base + "bundle.tar.gz", "https://elsewhere.example/bundle.tar.gz", "ftp://127.0.0.1/x"):
        files["hop"] = target  # the server answers /hop with a redirect there
        pin(monkeypatch, tmp_path, base + "hop", data)
        with pytest.raises(EditorsError, match="^the editors download was sent on to .*, which is not https on "
                                               "the same host; refused$"):
            await asyncio.to_thread(editors.fetch)
        assert not cache.exists() or list(cache.iterdir()) == []
    # GitHub sends a release's asset on to its own download host, the one other host taken.
    assert editors.redirect_allowed("https://github.com/o/r/releases/download/editors-1/x.tar.gz",
                                    "https://release-assets.githubusercontent.com/x?sig=1")
    assert editors.redirect_allowed("https://github.com/a", "https://github.com/b")
    assert not editors.redirect_allowed("https://github.com/a", "http://github.com/b")
    assert not editors.redirect_allowed("https://github.com/a", "https://evil.example/b")
    assert not editors.redirect_allowed("https://elsewhere.example/a", "https://release-assets.githubusercontent.com/b")


@pytest.mark.parametrize("told", [True, False], ids=["content-length", "chunked"])
async def test_a_download_larger_than_pinned_is_stopped(cache, served, monkeypatch, tmp_path, told):
    files, base = served
    data = bundle()
    files["big.tar.gz"] = (data + b"\0" * (2 * 2**20), told)
    pin(monkeypatch, tmp_path, base + "big.tar.gz", data)
    with pytest.raises(EditorsError, match=f"^the editors download is larger than the {len(data)} bytes editors.json "
                                           "names; nothing was installed$"):
        await asyncio.to_thread(editors.fetch)
    assert not cache.exists() or list(cache.iterdir()) == []
    pin(monkeypatch, tmp_path, base + "big.tar.gz", data, size=editors.LARGEST + 1)
    with pytest.raises(EditorsError, match="more than the .* bytes html-mcp-web downloads; refused$"):
        await asyncio.to_thread(editors.fetch)


async def test_a_download_has_one_deadline(cache, served, monkeypatch, tmp_path):
    files, base = served
    data = bundle()
    files["slow.tar.gz"] = (data, "drip")  # a byte at a time, each well inside a read's timeout
    pin(monkeypatch, tmp_path, base + "slow.tar.gz", data)
    monkeypatch.setattr(editors, "DOWNLOAD_SECONDS", 1.0)
    started = time.monotonic()
    with pytest.raises(EditorsError, match="^the editors download took longer than 1 seconds; nothing was installed$"):
        await asyncio.to_thread(editors.fetch)
    assert time.monotonic() - started < 10
    assert not cache.exists() or list(cache.iterdir()) == []


async def test_an_installed_bundle_is_kept_when_fetched_again(cache, served, monkeypatch, tmp_path):
    # Another fetch, or a server, may have put it there and be serving it.
    files, base = served
    data = files["bundle.tar.gz"] = bundle()
    manifest = pin(monkeypatch, tmp_path, base + "bundle.tar.gz", data)
    folder = await asyncio.to_thread(editors.fetch)
    (folder / "in-use").write_text("x", encoding="utf-8")
    assert await asyncio.to_thread(editors.fetch) == folder == cache / manifest["sha256"][:16]
    assert (folder / "in-use").exists()
    assert sorted(path.name for path in cache.iterdir()) == [folder.name]


@pytest.mark.parametrize("member", [
    ("../x", b"outside", None),
    ("/abs", b"outside", None),
    ("apps/link", None, "../../x"),
    ("apps/../../x", b"outside", None),
    ("apps\\..\\..\\x", b"outside", None),
    ("C:x", b"outside", None),
    ("apps/hard", None, "bundle.json"),
], ids=["parent", "absolute", "symlink", "inner-parent", "backslash", "drive", "hardlink"])
async def test_an_archive_cannot_write_outside_its_folder(cache, served, monkeypatch, tmp_path, member):
    files, base = served
    data = files["bundle.tar.gz"] = bundle(member)
    pin(monkeypatch, tmp_path, base + "bundle.tar.gz", data)
    with pytest.raises(EditorsError, match="refused"):
        await asyncio.to_thread(editors.fetch)
    assert not cache.exists() or list(cache.iterdir()) == []
    assert not (tmp_path / "x").exists() and not Path("/abs").exists()


def stub_node(folder: Path, version: str) -> Path:
    """A `node` that prints *version*: a .cmd on Windows, a shell script elsewhere."""
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        path = folder / "node.cmd"
        path.write_text(f"@echo {version}\r\n", encoding="ascii")
    else:
        path = folder / "node"
        path.write_text(f"#!/bin/sh\necho {version}\n", encoding="ascii")
        path.chmod(0o755)
    return path


@pytest.mark.parametrize("version, accepted", [
    ("v20.15.0", False), ("v21.7.0", False), ("v22.2.0", False), ("v20.16.0", True), ("v22.3.0", True),
    ("v24.1.0", True), ("v18.20.4", False), ("not a version", False),
])
def test_node_versions(tmp_path, monkeypatch, version, accepted):
    stub = stub_node(tmp_path / "bin", version)
    monkeypatch.setenv("PATH", str(stub.parent))
    found = editors.node()
    assert (found is not None) is accepted
    if accepted:
        assert Path(found).resolve() == stub.resolve()
    # The config's node: is taken instead of the one on PATH.
    named = editors.node(str(stub))
    assert (named is not None) is accepted
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert editors.node() is None
    assert editors.node(str(tmp_path / "no-such-node")) is None


def test_the_cache_follows_the_system(monkeypatch, tmp_path):
    monkeypatch.delenv("HTML_MCP_EDITORS_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    root = editors.cache_root()
    if sys.platform == "win32":
        assert root == tmp_path / "local" / "html-mcp-web" / "editors"
    elif sys.platform == "darwin":
        assert root == Path.home() / "Library" / "Caches" / "html-mcp-web" / "editors"
    else:
        assert root == tmp_path / "xdg" / "html-mcp-web" / "editors"
    monkeypatch.setenv("HTML_MCP_EDITORS_DIR", str(tmp_path / "set"))
    assert editors.cache_root() == tmp_path / "set"


def test_the_manifest_names_the_lockfile_it_was_built_from():
    manifest = json.loads(editors.MANIFEST.read_text(encoding="utf-8"))
    assert set(manifest) == {"version", "url", "sha256", "size", "lock_sha256", "rhwp_commit"}
    assert isinstance(manifest["size"], int) and 0 < manifest["size"] <= editors.LARGEST
    assert manifest["lock_sha256"] == hashlib.sha256(LOCK.read_bytes()).hexdigest()
    rhwp = json.loads((REPO / "editors" / "rhwp.json").read_text(encoding="utf-8"))
    assert manifest["rhwp_commit"] == rhwp["commit"] and re.fullmatch(r"[0-9a-f]{40}", rhwp["commit"])
    n = manifest["version"]
    assert isinstance(n, int) and n >= 1
    assert re.fullmatch(rf"https://github\.com/[A-Za-z0-9-]+/html-mcp-web/releases/download/editors-{n}/"
                        rf"html-mcp-web-editors-{n}\.tar\.gz", manifest["url"])
    assert re.fullmatch(r"[0-9a-f]{64}", manifest["sha256"])


def test_a_release_never_replaces_its_asset():
    # Every editors.json pins the asset's sha256: new bytes under its name would fail every
    # install. And the asset is packed by exactly the Node its sha256 was checked on.
    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "editors.yml").read_text(encoding="utf-8"))
    steps = [step for job in workflow["jobs"].values() for step in job["steps"]]
    scripts = "\n".join(step.get("run", "") for step in steps)
    assert "--clobber" not in scripts
    assert "gh release upload" in scripts and "already has" in scripts and "exit 1" in scripts
    assert [step["with"]["node-version"] for step in steps if "setup-node" in step.get("uses", "")] == ["22.20.0"]
    assert all(re.search(r"@[0-9a-f]{40}\b", step["uses"]) for step in steps if "uses" in step)


def test_the_lockfile_holds_no_forbidden_package():
    assert forbidden_packages(json.loads(LOCK.read_text(encoding="utf-8"))["packages"]) == []
    # The check finds each kind it is for.
    poisoned = {"": {}, "node_modules/react": {"license": "MIT"},
                "node_modules/@docx-editor.dev/editor-api": {"license": "Apache-2.0"},
                "node_modules/@docx-editor.dev/pro": {"license": "SEE LICENSE IN LICENSE.md"},
                "node_modules/@docx-editor.dev/docx-to-pdf": {"license": "Apache-2.0"},
                "node_modules/some-telemetry": {"license": "MIT"},
                "node_modules/@anthropic-ai/sdk": {"license": "MIT"},
                "node_modules/@opentelemetry/api": {"license": "Apache-2.0"},
                "node_modules/copyleft": {"license": "AGPL-3.0-only"},
                "node_modules/unlabelled": {}}
    assert forbidden_packages(poisoned) == [key for key in poisoned if key not in ("", "node_modules/react")]


@needs_editors
def test_the_bundle_holds_no_evaluation_or_telemetry_package():
    # What the build put in, by package: the editors' own and the studio's (bundle.json).
    shipped = json.loads((BUNDLE / "bundle.json").read_text(encoding="utf-8"))["packages"]
    assert {"@rhwp/core", "@rhwp/editor", "@docx-editor.dev/core", "@docx-editor.dev/react", "react"} <= set(shipped)
    assert forbidden_packages({f"node_modules/{name}": entry for name, entry in shipped.items()}) == []
    for name, entry in shipped.items():
        assert licence_ids(entry["license"]) <= ALLOWED, name
    # And by what the files say: no telemetry endpoint, no evaluation API, no AI client. The
    # licence texts under licenses/ are the packages' own and may name what the bundle leaves out.
    for path in BUNDLE.rglob("*"):
        if path.is_file() and path.relative_to(BUNDLE).parts[0] != "licenses":
            data = path.read_bytes()
            for word in (b"ingest.superdoc.dev", b"editor-api", b"@anthropic-ai", b"opentelemetry"):
                assert word not in data, f"{path.relative_to(BUNDLE)} holds {word.decode()}"
    notice = (BUNDLE / "NOTICE.md").read_text(encoding="utf-8")
    rows = {cells[0]: cells[1:] for line in notice.splitlines() if line.startswith("|")
            for cells in [[cell.strip(" `") for cell in line.strip("|").split("|")]]}
    assert rows["@rhwp/core"][1] == "MIT"
    assert rows["@docx-editor.dev/core"][1] == "Apache-2.0"
    fonts = [path.relative_to(BUNDLE).as_posix() for path in BUNDLE.rglob("*") if FONT.search(path.name)]
    assert len(fonts) > 40
    for font in fonts:
        assert font in rows, f"NOTICE.md does not list {font}"
        assert licence_ids(rows[font][0]) & FONT_LICENCES and licence_ids(rows[font][0]) <= ALLOWED, font
        for text in rows[font][1].split(","):
            assert (BUNDLE / text.strip(" `")).is_file(), f"{font}: no licence text at {text}"


@needs_editors
def test_the_bundle_names_no_outside_address_but_the_listed_ones():
    # Every http(s) address in the bundle's code is one editors/outside-urls.json names with why it
    # is never requested. The rest are requests that would leave the server.
    allowed = json.loads((REPO / "editors" / "outside-urls.json").read_text(encoding="utf-8"))
    found: dict[str, set[str]] = {}
    for path in BUNDLE.rglob("*"):
        if path.suffix in (".js", ".mjs", ".html", ".css") and path.relative_to(BUNDLE).parts[0] != "licenses":
            for host in re.findall(rb"https?://([A-Za-z0-9.-]+)", path.read_bytes()):
                found.setdefault(host.decode().lower(), set()).add(path.relative_to(BUNDLE).as_posix())
    assert {host: sorted(paths)[:3] for host, paths in found.items() if host not in allowed} == {}
    assert "cdn.jsdelivr.net" in found  # the studio's web-font addresses, switched off below


@needs_editors
def test_the_studio_is_built_with_its_web_fonts_off():
    # rhwp-studio reads the build's __RHWP_DISABLE_EXTERNAL_WEBFONTS__ into its viewer settings,
    # which decide whether the font rules may fetch from the jsDelivr addresses above. The built
    # code holds the value the build gave it.
    code = b"".join(path.read_bytes() for path in (BUNDLE / "apps" / "hwp" / "studio" / "assets").glob("*.js"))
    assert [found.group(2) for found in WEBFONT_SWITCH.finditer(code)] == [b"!0"]


def test_ci_stops_without_the_editors(tmp_path):
    env = {**os.environ, "CI": "true", "HTML_MCP_EDITORS_DIR": str(tmp_path / "none")}
    done = subprocess.run([sys.executable, "-c", "import tests.native"], cwd=REPO, env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode != 0
    assert "CI runs the tests with the editors, but the editors bundle" in done.stderr


async def test_the_cli_fetches_once_and_names_the_folder(cache, served, monkeypatch, tmp_path, capsys):
    files, base = served
    data = files["bundle.tar.gz"] = bundle()
    manifest = pin(monkeypatch, tmp_path, base + "bundle.tar.gz", data)
    assert await asyncio.to_thread(cli.main, ["editors", "path"]) == 1
    assert "html-mcp-web editors fetch" in capsys.readouterr().err
    assert await asyncio.to_thread(cli.main, ["editors", "fetch"]) == 0
    folder = cache / manifest["sha256"][:16]
    assert capsys.readouterr().out.strip().splitlines()[-1] == str(folder)
    del files["bundle.tar.gz"]  # installed, so not downloaded again
    assert await asyncio.to_thread(cli.main, ["editors", "fetch"]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == str(folder)
    assert await asyncio.to_thread(cli.main, ["editors", "path"]) == 0
    assert capsys.readouterr().out.strip() == str(folder)
    pin(monkeypatch, tmp_path, base + "bundle.tar.gz", data, sha256="1" * 64)
    assert await asyncio.to_thread(cli.main, ["editors", "fetch"]) == 1
    assert capsys.readouterr().err.strip() == "could not download the editors: HTTP Error 404: Not Found"


async def test_an_updated_install_brings_its_editors(cache, served, monkeypatch, tmp_path):
    """The page's Update brings the code alone: where the newer code named newer editors, Edit was
    refused until somebody ran the download by hand. The server that starts on it downloads them,
    where earlier ones are installed and the install updates itself, and says so meanwhile."""
    files, base = served
    config = Config.from_dict({"artifacts": {"a": {"layout": "report", "main": "a.html"}}}, tmp_path / ".html-mcp-web.yaml")
    (tmp_path / "a.html").write_text("<p>Bread</p>", encoding="utf-8")
    held = files["new.tar.gz"] = bundle(("apps/new", b"new", None))
    manifest = pin(monkeypatch, tmp_path, base + "new.tar.gz", held)

    async def reasons(way: str | None, **settings) -> tuple[str | None, str | None]:
        """What Edit is refused with as a server starts, and once its download has ended."""
        review = HtmlReviewServer(dataclasses.replace(config, **settings))
        monkeypatch.setattr(review.update, "way", lambda: way)
        await review.renew_editors(web.Application())
        first = review.native_editors()["reason"]
        for thread in threading.enumerate():
            if thread.name == "editors":
                await asyncio.to_thread(thread.join)
        await asyncio.sleep(0)
        return first, review.native_editors()["reason"]

    missing = "the editors are not installed; run html-mcp-web editors fetch"
    assert await reasons("checkout") == (missing, missing)  # never installed here
    earlier = cache / ("e" * 16)
    earlier.mkdir(parents=True)
    (earlier / "bundle.json").write_text("{}", encoding="utf-8")
    assert await reasons(None) == (missing, missing)  # a checkout that is worked on
    assert await reasons("checkout", update_check=False) == (missing, missing)
    del files["new.tar.gz"]
    first, then = await reasons("checkout")
    assert "being downloaded" in first
    assert "HTTP Error 404" in then and "run html-mcp-web editors fetch" in then
    assert earlier.exists() and editors.outdated()
    files["new.tar.gz"] = held
    first, then = await reasons("checkout")
    # Without Node here, the editors are told of as installed, and Node is what is asked for.
    assert "being downloaded" in first and (then is None or then.startswith("Node 20.16"))
    assert (editors.installed() / "apps" / "new").read_bytes() == b"new"
    assert editors.installed().name == manifest["sha256"][:16] and not earlier.exists()


def test_the_config_names_node(tmp_path):
    entry = {"artifacts": {"a": {"layout": "report", "main": "a/a.html"}}}
    assert Config.from_dict(entry).node is None
    # An absolute path as the system spells one: /opt/node/bin/node has no drive on Windows.
    named = str(tmp_path / "bin" / "node")
    config = Config.from_dict({**entry, "node": named})
    assert config.node == named
    assert config.to_dict()["node"] == named and "node" not in Config.from_dict(entry).to_dict()
    with pytest.raises(ValueError, match="node must be"):
        Config.from_dict({**entry, "node": 20})
    # A relative path would be read from wherever the server or the CLI was started.
    with pytest.raises(ValueError, match="node must be"):
        Config.from_dict({**entry, "node": "bin/node"})
    assert Config.from_dict({**entry, "node": "node"}).node == "node"
