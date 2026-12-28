"""The editors bundle and the Node it runs with.

The built editors (rhwp-studio, the Word editor's page, the headless hosts, their fonts) are one
release asset, pinned by its sha256 in editors.json beside this file. It is downloaded once into
the user's cache, checked and unpacked into a folder named by the first 16 hex digits of its
sha256 (short enough for Windows' path limit), and read from there. Without it, or without Node
20.16 or later, a received file opens in the Read view only. An update of html-mcp-web may name a
newer bundle: outdated() says that only an earlier one is there, and renew() brings the newer."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit

from html_mcp_web.shared import filelock, shared_file

MANIFEST = Path(__file__).with_name("editors.json")
# A download or an unpacking in progress, in the cache folder; one left by a crash is removed by
# a later fetch once it is an hour old.
TEMP_PREFIX = ".fetch-"
# Held in the cache folder while a server brings the bundle an update named (renew).
RENEWING = ".renew.lock"
BUNDLE_FOLDER = re.compile(r"[0-9a-f]{16}")
# What is kept compressed too (_press), from this size on.
PRESSED = (".wasm", ".js", ".ttf")
PRESSED_BYTES = 100_000
TEMP_SECONDS = 3600
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)\s*")
# What a download may be: https, or http to this machine for the tests; at most the size the
# manifest names plus a little and never more than LARGEST bytes; done within DOWNLOAD_SECONDS
# altogether, however the server spaces its bytes.
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
SLACK = 2**20
LARGEST = 150 * 10**6
DOWNLOAD_SECONDS = 900.0
# The hosts a download may be sent on to beyond its own: GitHub answers a release asset's URL
# with a redirect to its download host.
REDIRECT_HOSTS = {"github.com": {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}}


class EditorsError(RuntimeError):
    """The editors could not be installed; nothing was."""


def manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def cache_root() -> Path:
    """Where bundles are kept: HTML_MCP_EDITORS_DIR when set, else the system's cache folder."""
    named = os.environ.get("HTML_MCP_EDITORS_DIR")
    if named:
        return Path(named).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "html-mcp-web" / "editors"


def _folder(pinned: dict) -> Path:
    return cache_root() / pinned["sha256"][:16]


def installed() -> Path | None:
    """The folder of the bundle editors.json names, when it is installed and was built from the
    lockfile and rhwp commit the manifest names."""
    pinned = manifest()
    folder = _folder(pinned)
    try:
        built = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(built, dict):
        return None
    same = built.get("lock_sha256") == pinned["lock_sha256"] and built.get("rhwp_commit") == pinned["rhwp_commit"]
    return folder if same else None


def outdated() -> bool:
    """Whether the editors were installed here for an earlier version, and not yet those this one names."""
    if installed() is not None:
        return False
    try:
        return any(BUNDLE_FOLDER.fullmatch(entry.name) and (entry / "bundle.json").is_file()
                   for entry in cache_root().iterdir())
    except OSError:
        return False


def renew() -> Path:
    """The bundle editors.json names, fetched in place of the earlier one. After an update every
    server of the install starts again at once: one of them fetches, and the others wait for it."""
    with (cache_root() / RENEWING).open("a") as handle:
        filelock.lock(handle)
        try:
            return installed() or fetch()
        finally:
            filelock.unlock(handle)


def redirect_allowed(old: str, new: str) -> bool:
    """Whether a download from *old* may follow a redirect to *new*: https, on the same host or
    one REDIRECT_HOSTS names for it."""
    was, to = urlsplit(old), urlsplit(urljoin(old, new))
    return to.scheme == "https" and bool(to.hostname) and (
        to.hostname == was.hostname or to.hostname in REDIRECT_HOSTS.get(was.hostname or "", ()))


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not redirect_allowed(req.full_url, newurl):
            shown = urljoin(req.full_url, newurl)[:120]
            raise EditorsError(f"the editors download was sent on to {shown}, which is not https on the same host; "
                               "refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(progress: Callable[[int, int], None] | None = None) -> Path:
    """Download the bundle editors.json names, check its sha256, unpack it and put it in place,
    then remove the versions before it. *progress* is called with the bytes read so far and the
    whole size (0 when the server does not say)."""
    pinned = manifest()
    if set(pinned["sha256"]) == {"0"}:
        raise EditorsError("editors.json names no released editors yet (its sha256 is a placeholder); a release "
                           "of html-mcp-web that names them brings them")
    url = pinned["url"]
    parts = urlsplit(url)
    if not (parts.hostname and (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK))):
        raise EditorsError(f"the editors are downloaded over https only; refused {url[:120]}")
    size = pinned["size"]
    if not isinstance(size, int) or size > LARGEST:
        raise EditorsError(f"editors.json names a bundle of {size} bytes, more than the {LARGEST} bytes html-mcp-web "
                           "downloads; refused")
    most = size + SLACK
    too_large = f"the editors download is larger than the {size} bytes editors.json names; nothing was installed"
    root = cache_root()
    root.mkdir(parents=True, exist_ok=True)
    target = _folder(pinned)
    handle, download = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=".tar.gz", dir=root)
    staging: Path | None = None
    deadline = time.monotonic() + DOWNLOAD_SECONDS

    def left() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise EditorsError(f"the editors download took longer than {DOWNLOAD_SECONDS:.0f} seconds; "
                               "nothing was installed")
        return remaining

    try:
        digest = hashlib.sha256()
        with os.fdopen(handle, "wb") as stream:
            try:
                opener = urllib.request.build_opener(_Redirects)
                # Each read waits at most this long, and reads at most one packet's worth, so the
                # deadline is checked between them.
                with opener.open(url, timeout=min(30.0, left())) as reply:
                    total = int(reply.headers.get("Content-Length") or 0)
                    if total > most:
                        raise EditorsError(too_large)
                    done = 0
                    while chunk := reply.read1(1 << 16):
                        done += len(chunk)
                        if done > most:
                            raise EditorsError(too_large)
                        stream.write(chunk)
                        digest.update(chunk)
                        if progress is not None:
                            progress(done, total)
                        left()
            except urllib.error.HTTPError as error:
                raise EditorsError(f"could not download the editors: {error}") from error
            except (OSError, ValueError) as error:
                left()  # a read that timed out past the deadline says so
                raise EditorsError(f"could not download the editors: {getattr(error, 'reason', error)}") from error
        if digest.hexdigest() != pinned["sha256"]:
            raise EditorsError("the editors download did not match its checksum; nothing was installed")
        staging = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX, dir=root))
        _unpack(Path(download), staging)
        _press(staging)
        if installed() != target:
            if target.exists():
                shutil.rmtree(target)
            shared_file.replace(staging, target)
            staging = None
        # else another fetch put the same bundle in place meanwhile, and a server may be serving it.
    finally:
        Path(download).unlink(missing_ok=True)
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
    _remove_others(root, target.name)
    return target


def _unpack(archive: Path, target: Path) -> None:
    """Write the archive's files under target. Every member is checked before any is written:
    only files and folders, each named by a relative path that stays inside target."""
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = tar.getmembers()
            for member in members:
                _check(member)
            for member in members:
                path = target.joinpath(*PurePosixPath(member.name).parts)
                if member.isdir():
                    path.mkdir(parents=True, exist_ok=True)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                assert source is not None  # a regular file, checked above
                with source, path.open("xb") as stream:
                    shutil.copyfileobj(source, stream)
    except FileExistsError as error:
        raise EditorsError(f"the editors download names {Path(error.filename).name!r} twice; refused") from error
    except (tarfile.TarError, EOFError, zlib.error, gzip.BadGzipFile) as error:
        raise EditorsError(f"the editors download is not a readable archive ({error}); refused") from error


def _press(folder: Path) -> None:
    """Keep the pages' large files compressed beside themselves, as <name>.gz: the Hangul editor's
    program is 29 MB, and compressing it anew for each browser took two seconds."""
    for path in sorted((folder / "apps").rglob("*")):
        if path.suffix in PRESSED and path.is_file() and path.stat().st_size > PRESSED_BYTES:
            path.with_name(path.name + ".gz").write_bytes(gzip.compress(path.read_bytes(), 6, mtime=0))


def _check(member: tarfile.TarInfo) -> None:
    name = member.name
    if not (member.isfile() or member.isdir()):
        raise EditorsError(f"the editors download holds {name!r}, which is not a file or a folder; refused")
    parts = PurePosixPath(name).parts
    if not parts and member.isdir() and name in (".", "./"):
        return  # the folder itself, as `tar -C dist .` names it
    if (not parts or name.startswith("/") or "\\" in name or ":" in name or ".." in parts
            or any(ord(character) < 32 for character in name)):
        raise EditorsError(f"the editors download holds {name!r}, which would be written outside its folder; refused")


def _remove_others(root: Path, keep: str) -> None:
    """Remove the bundles before this one and what a crashed fetch left, and nothing else: the
    cache folder can be one the user named."""
    for entry in root.iterdir():
        if entry.name == keep:
            continue
        if entry.name.startswith(TEMP_PREFIX):
            try:
                if time.time() - entry.stat().st_mtime < TEMP_SECONDS:
                    continue
            except OSError:
                continue
        elif not (BUNDLE_FOLDER.fullmatch(entry.name) and entry.is_dir()):
            continue
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)


def node(config_node: str | None = None) -> str | None:
    """The Node to run the hosts with: the config's node: when given, else the one on PATH, taken
    only when it is a version eigenpal's packages accept (^20.16.0 || >=22.3.0)."""
    found = shutil.which(os.path.expanduser(config_node) if config_node else "node")
    if found is None:
        return None
    try:
        done = subprocess.run([found, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    version = VERSION.fullmatch(done.stdout) if done.returncode == 0 else None
    if version is None:
        return None
    major, minor, _ = (int(number) for number in version.groups())
    accepted = (major == 20 and minor >= 16) or (major == 22 and minor >= 3) or major >= 23
    return found if accepted else None
