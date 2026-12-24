"""The mark of a Word file given to its editor: one small part more, holding a random id for that load.

The editor keeps a part it does not know, so each of its outputs carries the mark of the load it
was made from. An output without it, or with another, is another document, opened in the editor in
the place of this one, and is not saved. The mark is for the editor alone: it is taken out of what the
editor gives back before anything is written. Hangul's editor drops a part it does not know, and says
itself that another document is open (editors/apps/hwp).
"""
from __future__ import annotations

import io
import uuid
import zipfile

from html_mcp_web.received.package import Package

MARK = "customXml/html-mcp.xml"


def stamped(data: bytes) -> bytes:
    """The .docx *data* with a new mark."""
    out = io.BytesIO(unstamped(data)[0])
    with zipfile.ZipFile(out, "a") as archive:
        archive.writestr(MARK, f'<load xmlns="urn:html-mcp" id="{uuid.uuid4().hex}"/>')
    return out.getvalue()


def unstamped(data: bytes) -> tuple[bytes, bytes | None]:
    """The .docx *data* without its mark, and the mark; *data* itself and None when it has none.
    It raises ReceivedFileError for a file past the bounds a received one is read under."""
    package = Package(data)
    if MARK not in package.names:
        return data, None
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as archive:
        for entry in source.infolist():
            if entry.filename != MARK:
                archive.writestr(entry, package.read(entry.filename), compresslevel=1)
    return out.getvalue(), package.read(MARK)
