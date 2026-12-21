"""The projection of a received file edited in place: its content.html, the Read view.

The working file document.<ext> is read by PR 3's importer, as the import read the received file,
and its content file and pictures are written as the import writes them. The page and the comments
read that file: it is made again from each revision, never edited. Only what differs is written,
so projecting a revision that changed nothing writes nothing and builds nothing.
"""
from __future__ import annotations

import contextlib
from pathlib import Path

from html_mcp_web.native.revisions import write_atomically


def write_projection(folder: Path, data: bytes, title: str, media_dir: str = "media") -> None:
    """content.html and its pictures under media/ in *folder*, made from the file *data* as the
    import makes them, with *title*; a picture's src is under *media_dir*, the folder's media/
    relative to the project (the import's media_dir). Each file is written atomically, the
    pictures before the content that names them."""
    from html_mcp_web.received.docx_import import import_docx
    from html_mcp_web.received.hwpx_import import import_hwpx
    from html_mcp_web.received.importer import _content
    from html_mcp_web.received.package import Package, ReceivedFileError
    from html_mcp_web.template_content import read_look, read_page

    folder = Path(folder)
    package = Package.open(data)
    imported = (import_docx if package.format == "docx" else import_hwpx)(package, title, media_dir=media_dir)
    try:
        read_page(imported.page)
        read_look(imported.look)
    except ValueError as error:
        raise ReceivedFileError(f"{title}: {error}") from None
    if imported.media:
        (folder / "media").mkdir(exist_ok=True)
        for name, payload in imported.media.items():
            _written(folder / "media" / name, payload)
    _written(folder / "content.html", _content(title, imported.html, imported.page, imported.look).encode("utf-8"))


def _written(path: Path, data: bytes) -> None:
    """*data* at *path* unless it holds them already: the server takes every write of a watched
    file as a change."""
    with contextlib.suppress(OSError):
        if path.stat().st_size == len(data) and path.read_bytes() == data:
            return
    write_atomically(path, data)
