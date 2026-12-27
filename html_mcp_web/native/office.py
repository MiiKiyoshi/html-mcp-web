"""ONLYOFFICE's editors, which a Word or PowerPoint file opens in where they are installed.

They are no part of html-mcp-web or of its editors bundle: they are put in by hand, by
`html-mcp-web editors office <bundle> [<fonts>]`, which keeps the bundle (under its own licence, with
its notices) as office/ and the fonts of this computer as office-fonts/ in the folder of the editors
bundle. The page that speaks to them in the page's protocol is html-mcp-web's own (static/office)."""

from __future__ import annotations

import functools
import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path

from html_mcp_web.native.editors import TEMP_PREFIX, EditorsError, cache_root

# The build this package's page was made for: it reaches into the editors, whose names change.
ONLYOFFICE = "9.3.0.133"
FORMATS = ("docx", "pptx")
PAGES = Path(__file__).resolve().parents[1] / "static" / "office"
# What the browser may have of the bundle.
SERVED = {"editor.html", "assets", "sdkjs", "web-apps", "fonts", "licenses", "source", "plugins.json", "themes.json", "LICENSE", "NOTICE"}


def bundle() -> Path:
    return cache_root() / "office"


def fonts() -> Path:
    return cache_root() / "office-fonts"


def installed() -> str | None:
    """The prefix the editors are served under, which changes with any file of theirs, of the fonts or of
    the page around them; None where they are not installed or are of another build."""
    if _build(bundle()) != ONLYOFFICE:
        return None
    told = hashlib.sha256()
    for root in (bundle(), fonts(), PAGES):
        for path in sorted(root.rglob("*")):
            if path.is_file():
                at = path.stat()
                told.update(f"{path.relative_to(root).as_posix()}\0{at.st_size}\0{at.st_mtime_ns}\0".encode())
    return told.hexdigest()[:12]


def _build(folder: Path) -> str | None:
    try:
        return json.loads((folder / "bundle.json").read_text(encoding="utf-8")).get("onlyoffice")
    except (OSError, ValueError, AttributeError):
        return None


def served(parts: list[str]) -> tuple[Path, Path] | None:
    """The file that the address *parts* names, and the folder it must be in; None for no such one."""
    if parts[0] == "apps":
        # One page is there for both formats.
        root, parts = PAGES, parts[2:] if parts[1:2] and parts[1] in FORMATS else parts[1:]
    elif parts[0] not in SERVED:
        return None
    elif parts[0] == "fonts" and fonts().joinpath(*parts[1:]).is_file():
        root, parts = fonts(), parts[1:]
    else:
        root = bundle()
    path = root.joinpath(*parts)
    return (path / "index.html" if path.is_dir() else path), root


_OUTSIDE = re.compile(rb"""<Relationship\b[^>]*\bTargetMode\s*=\s*["']External["'][^>]*>""")
_KIND = re.compile(rb"""\bType\s*=\s*["'][^"']*/(\w+)["']""")


@functools.lru_cache(maxsize=64)
def _unshown(sha256: str, path: Path) -> str | None:
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if name.startswith("word/") and name.endswith(".xml") and b"<w:ruby>" in archive.read(name):
                return "it holds ruby text, which ONLYOFFICE takes apart"
            if name.endswith(".rels"):
                for link in _OUTSIDE.findall(archive.read(name)):
                    kind = _KIND.search(link)
                    # A Word file with any but its template, which nothing is read from, is refused; a deck with a picture from outside never finishes opening.
                    if kind and (kind[1] == b"image" or name.startswith("word/") and kind[1] not in (b"hyperlink", b"attachedTemplate")):
                        return f"it uses a file kept elsewhere ({kind[1].decode()}), which ONLYOFFICE does not open"
    return None


def unshown(path: Path, sha256: str) -> str | None:
    """Why the file at *path* is not one for ONLYOFFICE, as far as its parts tell before it is opened."""
    try:
        return _unshown(sha256, path)
    except (OSError, zipfile.BadZipFile):
        return None  # the editor will say


def install(source: Path, own_fonts: Path | None) -> Path:
    """Keep the bundle at *source*, and the fonts at *own_fonts*, in the cache folder, in the place of
    those there. Both come with their large files kept compressed beside them, as <name>.gz."""
    found = _build(source)
    if found != ONLYOFFICE:
        raise EditorsError(f"{source} is not a bundle of ONLYOFFICE {ONLYOFFICE} ({found or 'no bundle.json'})")
    for folder, target in ((source, bundle()), (own_fonts, fonts())):
        if folder is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        made = target.with_name(f"{TEMP_PREFIX}{target.name}")
        shutil.rmtree(made, ignore_errors=True)
        shutil.copytree(folder, made)
        shutil.rmtree(target, ignore_errors=True)
        made.rename(target)
    return bundle()

