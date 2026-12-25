"""The M of a deck's page numbers "N / M", kept true when slides are added, taken away or moved.

N is PowerPoint's own field and follows its slide. M is plain text, in a shape the pptx export names
"Page total", on the slides and on the layouts new slides are made from. It counts the slides before
the appendix, whose own labels have no such shape: a deck of 39 slides that says "/ 35" has four of
them at its end. So the slides after the first M are the appendix, and the new M is how many now stand
before the first of those left. A deck without the shape is not touched.

An editor makes a new slide with its layout's boxes but without its slide number. numbered() writes that
in, as the layout has it. The editor that made the slide goes on without it until it opens the file
again, so as_the_file() gives it to what that editor saves.
"""
from __future__ import annotations

import copy
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

from lxml import etree

from html_mcp_web.received.package import Package

if TYPE_CHECKING:
    from html_mcp_web.received.splice import PartEdit

NAME = "Page total"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_LAYOUT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
#: How far above a slide's other shape ids its number's is: the open editor, which does not know of it,
#: gives the next ones.
_APART = 1000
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
    now = _before_appendix(old, new, said)
    out = with_total(after, now)
    return out, now if out != after else None


def _before_appendix(old: Package, new: Package, said: int) -> int:
    """How many slides *new* has before the first of the appendix, the slides of *old* after *said*."""
    appendix = set(old.sections[said:])
    return next((at for at, slide in enumerate(new.sections) if slide in appendix), len(new.sections))


def _number_of(root: etree._Element) -> etree._Element | None:
    """The shape that shows the slide's number."""
    return next((shape for shape in root.iterfind(f"{_P}cSld/{_P}spTree/{_P}sp")
                 if (place := shape.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")) is not None and place.get("type") == "sldNum"), None)


def layout_of(file: Package, slide: str) -> str | None:
    """The part of the layout *slide* is made from."""
    return next((target for kind, target, _ in file.relationships(slide).values() if kind == _LAYOUT), None)


def _put(edit: PartEdit, shape: etree._Element) -> None:
    """*shape* as the last of the slide's drawing."""
    tree = edit.root.find(f"{_P}cSld/{_P}spTree")
    shape.tail = None
    tree.insert(len(tree) - (tree[-1].tag == f"{_P}extLst"), shape)
    edit.added(shape)


def numbered(before: bytes, after: bytes) -> bytes:
    """The deck *after* with the page number on each slide *before* lacks, where the slide's layout has it and
    is the pptx export's or that of another slide showing it. A slide of the appendix gets none, nor the
    copy of a slide that has none."""
    from html_mcp_web.received.splice import PartEdit

    old, new = Package.open(before), Package.open(after)
    if set(new.sections) <= set(old.sections):
        return after
    said = total(old)
    end = _before_appendix(old, new, said) if said else len(new.sections)
    had = {slide: old.xml(slide) for slide in old.sections}
    bare = {_words(root) for root in had.values() if _number_of(root) is None} - {""}
    showing = {layout_of(old, slide) for slide, root in had.items() if _number_of(root) is not None}
    written = {}
    for at, slide in enumerate(new.sections[:end], 1):
        if slide in had:
            continue
        edit, layout = PartEdit(new.read(slide), slide), layout_of(new, slide)
        shape = _number_of(new.xml(layout)) if layout is not None else None
        if shape is None or _number_of(edit.root) is not None or _words(edit.root) in bare \
                or layout not in showing and shape.find(f"{_P}nvSpPr/{_P}cNvPr").get("name") != NAME:
            continue
        shape = copy.deepcopy(shape)
        shape.find(f"{_P}nvSpPr/{_P}cNvPr").set("id", str(_APART + max(
            int(one.get("id")) for one in edit.root.iter("{*}cNvPr") if one.get("id", "").isdigit())))
        for text in shape.iterfind(f".//{_A}fld[@type='slidenum']/{_A}t"):
            text.text = str(at)
        _put(edit, shape)
        written[slide] = edit.to_bytes()
    return _with(after, written)


def _words(root: etree._Element) -> str:
    return "".join(root.itertext(f"{_A}t"))


def as_the_file(o: bytes, n0: bytes, n1: bytes) -> tuple[bytes, bytes]:
    """The editor's outputs *n0* and *n1* with the page number the file *o* has on a slide and the editor, which
    made the slide, has not seen."""
    from html_mcp_web.received.splice import PartEdit

    file, before, after = Package.open(o), Package.open(n0), Package.open(n1)
    written: tuple[dict[str, bytes], dict[str, bytes]] = {}, {}
    for slide in file.sections:
        if b"sldNum" not in file.read(slide) or slide not in before.sections or b"sldNum" in before.read(slide):
            continue
        shape = _number_of(file.xml(slide))
        for version, out in zip((before, after), written) if shape is not None else ():
            if slide in version.sections and b"sldNum" not in version.read(slide):
                edit = PartEdit(version.read(slide), slide)
                _put(edit, copy.deepcopy(shape))
                out[slide] = edit.to_bytes()
    return _with(n0, written[0]), _with(n1, written[1])


def _with(data: bytes, written: dict[str, bytes]) -> bytes:
    """The deck *data* with the parts *written* in their new form."""
    from hwpx.patch import rewrite_package_parts

    from html_mcp_web.received.export import keep_zip_info

    return keep_zip_info(data, rewrite_package_parts(data, written)) if written else data


def with_total(data: bytes, now: int) -> bytes:
    """The deck *data* saying the total *now*, every other byte of its parts as it was."""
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
    return _with(data, written)


def same_totals(o: bytes, *versions: bytes) -> list[bytes]:
    """The *versions* of the deck *o* saying the total it says."""
    said = total(Package.open(o))
    return [version if not said else with_total(version, said) for version in versions]
