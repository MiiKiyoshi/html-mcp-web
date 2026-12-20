"""The editors bundle and the Node it runs with.

The built editors (rhwp-studio, the Word editor's page, the headless hosts, their fonts) are one
release asset, pinned by its sha256 in editors.json beside this file. It is downloaded once into
the user's cache, checked and unpacked into a folder named by the first 16 hex digits of its
sha256 (short enough for Windows' path limit), and read from there. Without it, or without Node
20.16 or later, a received file opens in the Read view only."""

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

MANIFEST = Path(__file__).with_name("editors.json")
# A download or an unpacking in progress, in the cache folder; one left by a crash is removed by
# a later fetch once it is an hour old.
TEMP_PREFIX = ".fetch-"
TEMP_SECONDS = 3600
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)\s*")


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


def fetch(progress: Callable[[int, int], None] | None = None) -> Path:
    """Download the bundle editors.json names, check its sha256, unpack it and put it in place,
    then remove the versions before it. *progress* is called with the bytes read so far and the
    whole size (0 when the server does not say)."""
    pinned = manifest()
    root = cache_root()
    root.mkdir(parents=True, exist_ok=True)
    handle, download = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=".tar.gz", dir=root)
    staging: Path | None = None
    try:
        digest = hashlib.sha256()
        with os.fdopen(handle, "wb") as stream:
            try:
                with urllib.request.urlopen(pinned["url"], timeout=60) as reply:
                    total = int(reply.headers.get("Content-Length") or 0)
                    done = 0
                    while chunk := reply.read(1 << 20):
                        stream.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        if progress is not None:
                            progress(done, total)
            except urllib.error.HTTPError as error:
                raise EditorsError(f"could not download the editors: {error}") from error
            except (OSError, ValueError) as error:
                raise EditorsError(f"could not download the editors: {getattr(error, 'reason', error)}") from error
        if digest.hexdigest() != pinned["sha256"]:
            raise EditorsError("the editors download did not match its checksum; nothing was installed")
        staging = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX, dir=root))
        _unpack(Path(download), staging)
        target = _folder(pinned)
        if target.exists():
            shutil.rmtree(target)
        os.replace(staging, target)
        staging = None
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
        elif not (re.fullmatch(r"[0-9a-f]{16}", entry.name) and entry.is_dir()):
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
