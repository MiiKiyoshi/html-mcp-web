"""The M of a deck's page numbers "N / M", kept true when slides are added, taken away or moved.

N is PowerPoint's own field and follows its slide. M is plain text, in a shape the pptx export names
"Page total", on the slides and on the layouts new slides are made from. It counts the slides before
the appendix, whose own labels have no such shape: a deck of 39 slides that says "/ 35" has four of
them at its end. So the slides after the first M are the appendix, and the new M is how many now stand
before the first of those left. A deck without the shape is not touched.
"""
from __future__ import annotations

import re
from collections.abc import Iterator

from lxml import etree

from html_mcp_web.received.package import Package

NAME = "Page total"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_LAST_NUMBER = re.compile(r"\d+(?=\D*\Z)")


def _holding(file: Package) -> list[str]:
    """The slides, in their order, then the layouts and masters, that may hold the shape."""
    others = sorted(name for name in file.names if re.fullmatch(r"ppt/slide(?:Layout|Master)s/[^/]+\.xml", name))
    return [name for name in (*file.sections, *others) if NAME.encode() in file.read(name)]


def _texts(root: etree._Element) -> Iterator[etree._Element]:
    """The text of each such shape that holds its total: the last number written in its runs."""
    for shape in root.iter("{*}sp"):
        named = shape.find("{*}nvSpPr/{*}cNvPr")
        if named is not None and named.get("name") == NAME:
            texts = [text for text in shape.iterfind(f".//{_A}r/{_A}t") if _LAST_NUMBER.search(text.text or "")]
            if texts:
                yield texts[-1]


def total(file: Package) -> int | None:
    """The total the deck says, or None when it says none."""
    for name in _holding(file):
        for text in _texts(file.xml(name)):
            return int(_LAST_NUMBER.search(text.text)[0])
    return None


def recounted(before: bytes, after: bytes) -> tuple[bytes, int | None]:
    """The deck *after* with the total its slides have, when they are not those of *before*, and that
    total; *after* itself and None when they are, or when there is no total to keep."""
    old, new = Package.open(before), Package.open(after)
    if old.sections == new.sections or not (said := total(old)):
        return after, None
    appendix = set(old.sections[said:])
    now = next((at for at, slide in enumerate(new.sections) if slide in appendix), len(new.sections))
    out = with_total(after, now)
    return out, now if out != after else None


def with_total(data: bytes, now: int) -> bytes:
    """The deck *data* saying the total *now*, every other byte of its parts as it was."""
    from hwpx.patch import rewrite_package_parts

    from html_mcp_web.received.export import keep_zip_info
    from html_mcp_web.received.splice import PartEdit

    file, written = Package.open(data), {}
    for name in _holding(file):
        edit, changed = PartEdit(file.read(name), name), False
        for text in _texts(edit.root):
            if (said := _LAST_NUMBER.sub(str(now), text.text)) != text.text:
                text.text = said
                edit.changed(text)
                changed = True
        if changed:
            written[name] = edit.to_bytes()
    return keep_zip_info(data, rewrite_package_parts(data, written)) if written else data


def same_totals(o: bytes, *versions: bytes) -> list[bytes]:
    """The *versions* of the deck *o* saying the total it says."""
    said = total(Package.open(o))
    return [version if not said else with_total(version, said) for version in versions]
