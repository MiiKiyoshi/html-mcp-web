"""The projection of a received file edited in place: its content.html, the Read view.

The working file document.<ext> is read by PR 3's importer, as the import read the received file,
and its content file and pictures are written as the import writes them. The page and the comments
read that file: it is made again from each revision, never edited. Only what differs is written,
so projecting a revision that changed nothing writes nothing and builds nothing.

A deck's slides are drawn by the editors bundle in Node. Without them its pages hold its texts, so
what a deck's projection was drawn with is kept beside what it was made from, and it is made again
once other editors are installed.
"""
from __future__ import annotations

import contextlib
import json
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from html_mcp_web.native.faces import embedded, painter_with, with_notes_face, with_page_look
from html_mcp_web.native.revisions import write_atomically

if TYPE_CHECKING:
    from html_mcp_web.received.importing import Imported
    from html_mcp_web.received.package import Package

#: How this version draws a Hangul file's Read view. Another name has every one made again.
HANGUL_LOOKS = "tables-1"
#: How long the painter may take over a deck (one of 60 slides and 29 MB takes 2 s).
PAINT_SECONDS = 60.0


def write_projection(folder: Path, data: bytes, title: str, media_dir: str = "media", made: bool = False,
                     lang: str | None = None) -> str | None:
    """content.html and its pictures under media/ in *folder*, made from the file *data* as the
    import makes them, with *title*; a picture's src is under *media_dir*, the folder's media/
    relative to the project (the import's media_dir). Each file is written atomically, the
    pictures before the content that names them. *made*: the file was made from an artifact's
    page, whose faces the page keeps (faces.py), and whose language is *lang* where it is known. Returns the editors that drew a deck, as
    read_deck does, or HANGUL_LOOKS."""
    from html_mcp_web.config import find_config
    from html_mcp_web.received.docx_import import import_docx
    from html_mcp_web.received.hwpx_import import import_hwpx
    from html_mcp_web.received.importer import _content
    from html_mcp_web.received.package import Package, ReceivedFileError
    from html_mcp_web.received.pptx_import import stale_faces
    from html_mcp_web.template_content import read_look, read_page

    folder = Path(folder)
    package = Package.open(data)
    drawn_by = None
    if package.format == "pptx":
        imported, drawn_by = read_deck(package, title, media_dir, find_config(folder), folder / "media", made)
    else:
        if package.format == "docx":
            imported = import_docx(package, title, media_dir=media_dir)
        else:
            imported, drawn_by = import_hwpx(package, title, media_dir=media_dir, looks=not made), HANGUL_LOOKS
        if made:
            imported = with_page_look(package, imported)
    try:
        read_page(imported.page)
        read_look(imported.look)
    except ValueError as error:
        raise ReceivedFileError(f"{title}: {error}") from None
    if imported.media:
        (folder / "media").mkdir(exist_ok=True)
        for name, payload in imported.media.items():
            _written(folder / "media" / name, payload)
    content = _content(title, imported, lang)
    _written(folder / "content.html", content.encode("utf-8"))
    if package.format == "pptx":
        # The page shown until the next build names faces of its own.
        page = folder / "document.html"
        for file in stale_faces(folder / "media", content, page.read_text("utf-8") if page.is_file() else ""):
            file.unlink(missing_ok=True)
    return drawn_by


def read_deck(package: Package, title: str, media_dir: str, config_path: Path | None,
              kept: Path | None = None, made: bool = False) -> tuple[Imported, str | None]:
    """The deck *package* as the import makes it, its slides drawn when the editors are installed
    and Node (the one the config at *config_path* names) runs them; and the name of the bundle
    that was asked for the drawings, None when there is none to ask. *made*: in the faces the deck
    carries, and its notes too."""
    from html_mcp_web.received.package import ReceivedFileError
    from html_mcp_web.received.pptx_import import HOW_TO_DRAW, import_pptx

    faces = embedded(package) if made else []
    with _painted(package, config_path, faces) as (painted, bundle, why):
        if painted is not None:
            try:
                imported = import_pptx(package, title, painted, media_dir, kept)
                return with_notes_face(imported, faces, painted, media_dir, kept) if made else imported, bundle
            except ReceivedFileError as error:
                why = f"The slides are not drawn: {error}."
        return import_pptx(package, title, None, media_dir, why=why or HOW_TO_DRAW), bundle


@contextlib.contextmanager
def _painted(package: Package, config_path: Path | None, faces: list[dict]) -> Iterator[tuple[Path | None, str | None, str | None]]:
    """The folder the painter drew the deck into, gone afterwards, or None; the name of the bundle
    asked; and why it gave no drawing. The painter knows the deck's own *faces* besides the bundle's."""
    from html_mcp_web.config import load_config
    from html_mcp_web.native import editors
    from html_mcp_web.received.package import shown
    from html_mcp_web.received.save import _parts

    bundle = editors.installed()
    node = None
    if bundle is not None:
        named = None
        if config_path is not None and config_path.is_file():
            with contextlib.suppress(OSError, ValueError):
                named = load_config(config_path).node
        node = editors.node(named)
    if node is None:
        yield None, None, None
        return
    # The whole archive under the received file's budgets, before the painter unpacks it.
    _parts(package, "the file", "pptx")
    with tempfile.TemporaryDirectory(prefix="html_mcp_slides_") as made:
        file, out = Path(made) / "deck.pptx", Path(made) / "painted"
        file.write_bytes(package.data)
        job = {"do": "paint", "file": str(file), "format": "pptx", "out": str(out)}
        why = None
        try:
            host = painter_with(faces, bundle, out) if faces else bundle / "host" / "host.mjs"
            done = subprocess.run([node, str(host)], input=json.dumps(job).encode("utf-8"),
                                  capture_output=True, timeout=PAINT_SECONDS,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            answer = json.loads(done.stdout.decode("utf-8"))
            if "result" not in answer:
                why = str(answer.get("refused") or answer.get("failed"))
        except subprocess.TimeoutExpired:
            why = f"drawing them took longer than {PAINT_SECONDS:g} s"
        except (OSError, ValueError, TypeError, AttributeError) as error:
            why = f"the editors gave no drawing ({type(error).__name__})"
        yield (out if why is None else None), bundle.name, why and f"The slides are not drawn: {shown(why, 300)}."


def marker(sha256: str, drawn_by: str | None) -> str:
    """What the revisions' folder keeps of a projection: the file it was made from and, for a deck,
    the editors asked to draw it, for a Hangul file HANGUL_LOOKS."""
    return f"{sha256} {drawn_by}" if drawn_by else sha256


def is_current(marked: str | None, sha256: str, fmt: str) -> bool:
    """Whether the projection *marked* is the one to show of the file *sha256*. A deck's is made
    again when the editors installed now are not those that drew it, and never because there are
    none now: a drawing is not given up for the slide's texts. A Hangul file's is made again when
    this version draws it another way."""
    from html_mcp_web.native import editors

    made_from, _, drawn_by = (marked or "").partition(" ")
    if made_from != sha256:
        return False
    if fmt == "hwpx":
        return drawn_by == HANGUL_LOOKS
    bundle = editors.installed() if fmt == "pptx" else None
    return bundle is None or bundle.name == drawn_by


def _written(path: Path, data: bytes) -> None:
    """*data* at *path* unless it holds them already: the server takes every write of a watched
    file as a change."""
    with contextlib.suppress(OSError):
        if path.stat().st_size == len(data) and path.read_bytes() == data:
            return
    write_atomically(path, data)
