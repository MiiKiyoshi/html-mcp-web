"""ONLYOFFICE's editors (native/office.py): put in beside the editors bundle, served under a prefix of
their own with nothing let out, and not used for a file they cannot open whole. A stand-in of a bundle."""
from __future__ import annotations

import gzip
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.cli import main  # noqa: E402
from html_mcp_web.native import editors, office  # noqa: E402
from html_mcp_web.server import EDITORS_CSP  # noqa: E402
from tests.native import NODE, needs_editors  # noqa: E402
from tests.received import word_docx  # noqa: E402
from tests.test_native_routes import BASE, served  # noqa: E402,F401

pytestmark = needs_editors
SCRIPT = b"let x = 1;\n" * 20_000


@pytest.fixture
def made(tmp_path: Path) -> tuple[Path, Path]:
    """A bundle's folder and a fonts' folder, as they are made."""
    bundle, fonts = tmp_path / "made/bundle", tmp_path / "made/own"
    wasm = b"\0asm" + bytes(5000)
    packed = subprocess.run([NODE, "-e", "process.stdout.write(require('zlib').brotliCompressSync(require('fs').readFileSync(0)))"],
                            input=wasm, capture_output=True, check=True).stdout
    for name, data in {"bundle.json": json.dumps({"schema": 1, "onlyoffice": office.ONLYOFFICE}).encode(),
                       "editor.html": b"<!doctype html>", "sdkjs/word/sdk-all.js": SCRIPT, "NOTICE": b"AGPL",
                       "sdkjs/x2t.wasm.br": packed, "fonts/0001": b"bundled", "fonts/0002": b"bundled", "tools/x.js": b"x"}.items():
        (bundle / name).parent.mkdir(parents=True, exist_ok=True)
        (bundle / name).write_bytes(data)
    fonts.mkdir()
    (fonts / "0002").write_bytes(b"own")
    return bundle, fonts


@pytest.fixture
def cache(tmp_path: Path, monkeypatch) -> Path:
    """A cache folder of the test's own, with the editors bundle that is installed."""
    root = tmp_path / "cache"
    root.mkdir()
    found = editors.installed()
    (root / found.name).symlink_to(found, target_is_directory=True)
    monkeypatch.setenv("HTML_MCP_EDITORS_DIR", str(root))
    return root


def test_the_command_keeps_the_bundle_and_the_fonts(cache, made, capsys) -> None:
    assert office.installed() is None
    assert main(["editors", "office", *map(str, made)]) == 0
    assert capsys.readouterr().out.strip() == str(cache / "office")
    first = office.installed()
    assert first is not None and gzip.decompress((cache / "office/sdkjs/word/sdk-all.js.gz").read_bytes()) == SCRIPT
    # The prefix is another once a font is.
    (made[1] / "0003").write_bytes(b"new")
    office.install(*made, NODE)
    assert office.installed() not in (None, first) and not list(cache.glob(f"{editors.TEMP_PREFIX}*"))
    # A bundle the page was not made for is neither put in nor used.
    (made[0] / "bundle.json").write_text(json.dumps({"onlyoffice": "1.0"}), "utf-8")
    assert main(["editors", "office", str(made[0])]) == 1 and "1.0" in capsys.readouterr().err
    shutil.copy(made[0] / "bundle.json", cache / "office/bundle.json")
    assert office.installed() is None


async def test_its_files_are_served_offline_under_their_own_prefix(cache, made, served) -> None:  # noqa: F811
    """Catches: a file out of the bundle's pages; the fonts of this computer not taken before the bundle's;
    a program that a browser without brotli cannot read."""
    office.install(*made, NODE)
    client, server = served
    server._editors = None
    prefix = server.native_editors()["office"]

    async def got(path: str, **headers: str):
        return await client.get(f"/_editors/{prefix}/{path}", headers=headers)

    reply = await got("editor.html")
    assert reply.status == 200 and reply.headers["Content-Security-Policy"] == EDITORS_CSP
    assert reply.headers["Cache-Control"] == "max-age=31536000, immutable"
    assert (await got("sdkjs/word/sdk-all.js", **{"Accept-Encoding": "gzip"})).headers["Content-Encoding"] == "gzip"
    assert [await (await got(f"fonts/{name}")).read() for name in ("0001", "0002")] == [b"bundled", b"own"]
    assert (await got("fonts/0002")).content_type == "application/octet-stream"
    reply = await got("sdkjs/x2t.wasm.br", **{"Accept-Encoding": "gzip"})
    assert (reply.headers["Content-Encoding"], reply.content_type) == ("gzip", "application/wasm")
    assert (await reply.read()).startswith(b"\0asm")
    assert await (await got("apps/docx/")).read() == await (await got("apps/pptx/")).read()
    for path in ("bundle.json", "tools/x.js", "fonts/0009", "apps/none.js", "fonts/%2E%2E/bundle.json", "sdkjs/..%2Fbundle.json"):
        assert (await got(path)).status == 404, path


async def test_a_file_it_cannot_open_whole_is_left_to_the_present_editor(cache, made, served, tmp_path) -> None:  # noqa: F811
    office.install(*made, NODE)
    client, server = served
    server._editors = None
    state = await (await client.get(f"{BASE}/native/state")).json()
    assert state["office"] == office.installed()
    server.natives["Letter"]._lost = (state["sha256"], ["a", "b", "c", "d"])
    state = await (await client.get(f"{BASE}/native/state")).json()
    assert state["office"] is None and state["office_reason"] == "ONLYOFFICE does not show a, b, c and 1 more"

    ruby = tmp_path / "ruby.docx"
    ruby.write_bytes(word_docx("<w:p><w:r><w:ruby><w:rt/></w:ruby></w:r></w:p>"))
    assert "ruby" in office.unshown(ruby, "1")
    drawing = tmp_path / "drawing.pptx"
    with zipfile.ZipFile(drawing, "w") as archive:
        archive.writestr("ppt/diagrams/data1.xml", "<x/>")
    assert "SmartArt" in office.unshown(drawing, "2")
