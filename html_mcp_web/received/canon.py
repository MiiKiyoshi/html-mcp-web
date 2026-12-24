"""What two versions of a received part are compared by, so that only real edits count.

An editor that loads a received file and writes it back changes things no reader sees: Word
editors number paragraphs (w14:paraId, w14:textId), keep revision marks (w:rsid*) and write
xml:space where it changes nothing; rhwp numbers Hangul paragraphs (hp:p@id), drops or adds the
line caches Hangul keeps (hp:linesegarray) and groups a paragraph's controls into runs of its
own. canonical() removes those differences from a copy and gives its exclusive C14N, so two
elements are the same() when a reader cannot tell them apart.

A Hangul paragraph is compared as its items(): the elements its runs hold, each with the
character shape it is drawn in. Text (hp:t), a page or note number (hp:autoNum) and a note's
mark (hp:footNote, hp:endNote) are drawn in a shape; a section's settings or any other control
moved to a run of another shape is no change. Adjacent text in one shape and character style
reads as one hp:t, however the runs split it. A paragraph with no text is a blank line whose
height its run's shape sets, so that shape counts, whether the run is empty or holds an empty
hp:t.
"""
from __future__ import annotations

import copy

from lxml import etree

from html_mcp_web.received.docx_import import W, W14
from html_mcp_web.received.hwpx_import import HP
from html_mcp_web.received.package import ReceivedFileError

#: The attributes an editor renumbers on each save, which the splice restores from the file:
#: a Clark attribute name on any element, or "<Clark element name>@<attribute>" on that element.
RENUMBERED: dict[str, tuple[str, ...]] = {
    "docx": (f"{{{W14}}}paraId", f"{{{W14}}}textId"),
    "hwpx": (f"{{{HP}}}p@id",),
}

_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_XML_WHITESPACE = " \t\r\n"  # not str.strip()'s: a no-break or full-width space is text
_RSID = f"{{{W}}}rsid"
_W_R, _W_RPR, _W_T, _W_DEL_TEXT = (f"{{{W}}}{name}" for name in ("r", "rPr", "t", "delText"))
_HP_P, _HP_RUN, _HP_T, _HP_CTRL, _HP_LINESEG = (
    f"{{{HP}}}{name}" for name in ("p", "run", "t", "ctrl", "linesegarray"))
#: The controls drawn in their run's character shape: a page or note number, a note's mark.
_DRAWN_CONTROLS = frozenset(f"{{{HP}}}{name}" for name in ("autoNum", "footNote", "endNote"))


def fmt_of(part: str, package_format: str) -> str:
    """The canonical form *part* compares by: "opc" (C14N alone) for the package's content
    types and relationships, else *package_format*."""
    return "opc" if part == "[Content_Types].xml" or part.lower().endswith(".rels") else package_format


def items(p: etree._Element, fmt: str) -> list[tuple[str | None, etree._Element]]:
    """The paragraph *p*'s items in order, as (shape, element) with each element *p*'s own.

    hwpx: the children of each hp:run, shape the run's charPrIDRef for what is drawn in it
    (hp:t, and an hp:ctrl holding hp:autoNum, hp:footNote or hp:endNote) and None for the rest
    (hp:secPr, other controls, ...); a run with no children is an item itself, the blank it
    draws in its shape; hp:linesegarray is left out, and any other child of *p* is an item of
    shape None. docx: the children of each w:r but its w:rPr,
    shape the run's w:rPr in canonical form ("" without one); any other child of *p* (w:pPr,
    w:hyperlink, w:ins, a bookmark, ...) is an item of shape None."""
    listed: list[tuple[str | None, etree._Element]] = []
    if fmt == "hwpx":
        for child in p:
            if child.tag == _HP_RUN:
                shape = child.get("charPrIDRef")
                listed += [(shape if _drawn(item) else None, item) for item in child] or [(shape, child)]
            elif child.tag != _HP_LINESEG:
                listed.append((None, child))
    elif fmt == "docx":
        for child in p:
            if child.tag == _W_R:
                look = child.find(_W_RPR)
                shape = "" if look is None else canonical(look, "docx").decode()
                listed += [(shape, item) for item in child if item.tag != _W_RPR]
            else:
                listed.append((None, child))
    else:
        raise ValueError(f"no paragraph items for {fmt!r}")
    return listed


def canonical(element: etree._Element, fmt: str) -> bytes:
    """The exclusive C14N of a copy of *element* without what no reader sees in *fmt*."""
    if fmt not in ("docx", "hwpx", "opc"):
        raise ValueError(f"no canonical form for {fmt!r}")
    copied = copy.deepcopy(element)
    if fmt == "docx":
        _docx(copied)
    elif fmt == "hwpx":
        _hwpx(copied)
    try:
        return etree.tostring(copied, method="c14n", exclusive=True)
    except etree.C14NError as error:
        raise ReceivedFileError("the part declares an XML namespace that is not an absolute URI, which Word "
                                "and Hangul never write, so it cannot be compared") from error


def settled(element: etree._Element, fmt: str) -> bytes:
    """canonical(), and in Word a text cut into several runs of one look, or several w:t, as one, as a
    Hangul paragraph always compares: a proposal cuts a run at its words, and rejecting it leaves
    the pieces."""
    if fmt != "docx":
        return canonical(element, fmt)
    copied = copy.deepcopy(element)
    for run in list(copied.iter(_W_R)):
        before = run.getprevious()
        joined = before is not None and before.tag == _W_R and _look(before) == _look(run)
        target = before if joined else run
        for kid in [kid for kid in run if kid.tag != _W_RPR]:
            last = target[-1] if joined and len(target) else kid.getprevious()
            if last is not None and last.tag == kid.tag and _whole_text(last) and _whole_text(kid):
                last.text = (last.text or "") + (kid.text or "")
                last.set(_XML_SPACE, "preserve")
                run.remove(kid)
            elif joined:
                target.append(kid)
        if joined:  # the joined run takes this one's place, for the next run to find it before itself
            run.getparent().replace(run, before)
    return canonical(copied, fmt)


def _look(run: etree._Element) -> tuple:
    look = run.find(_W_RPR)
    attributes = {name: value for name, value in run.attrib.items() if not name.startswith(_RSID)}
    return attributes, canonical(look, "docx") if look is not None else b""


def _whole_text(element: etree._Element) -> bool:
    """Whether *element* is a text Word draws whole: its outer spaces kept, or none there."""
    text = element.text or ""
    return element.tag in (_W_T, _W_DEL_TEXT) and (element.get(_XML_SPACE) == "preserve" or text == text.strip(_XML_WHITESPACE))


def same(a: etree._Element, b: etree._Element, fmt: str) -> bool:
    """Whether a reader cannot tell *a* from *b*."""
    return canonical(a, fmt) == canonical(b, fmt)


def _drop_renumbered(element: etree._Element, fmt: str) -> None:
    for name in RENUMBERED[fmt]:
        tag, _, attribute = name.rpartition("@")
        if not tag or element.tag == tag:
            element.attrib.pop(attribute, None)


def _docx(root: etree._Element) -> None:
    for element in root.iter(etree.Element):
        _drop_renumbered(element, "docx")
        for name in [name for name in element.attrib if name.startswith(_RSID)]:
            del element.attrib[name]
        if element.tag in (_W_T, _W_DEL_TEXT):
            text = element.text or ""
            inner = text.strip(_XML_WHITESPACE)
            if not inner and ("\n" in text or "\r" in text):  # a lone space or tab is text
                element.text = None
            if not element.text or inner == text:
                element.attrib.pop(_XML_SPACE, None)


def _drawn(item: etree._Element) -> bool:
    return item.tag == _HP_T or (item.tag == _HP_CTRL and any(child.tag in _DRAWN_CONTROLS for child in item))


def _blank(item: etree._Element) -> bool:
    """An empty run, or an hp:t with neither text nor children: no text, only a shape."""
    return item.tag in (_HP_RUN, _HP_T) and not item.text and not len(item)


def _hwpx(root: etree._Element) -> None:
    for p in list(root.iter(_HP_P)):
        _drop_renumbered(p, "hwpx")
        listed = items(p, "hwpx")
        for child in list(p):
            p.remove(child)
        # Beside text a blank draws nothing; in a paragraph without text it is the line's shape.
        has_text = any(item.tag == _HP_T and not _blank(item) for _, item in listed)
        groups: list[tuple[str | None, list[etree._Element]]] = []
        for shape, item in listed:
            if _blank(item):
                if has_text:
                    continue
                if item.tag == _HP_RUN:
                    item = etree.Element(_HP_T, nsmap={p.prefix: HP})
            item.tail = None
            last = groups[-1][1] if groups else None
            if (item.tag == _HP_T and last and last[0].tag == _HP_T and groups[-1][0] == shape
                    and dict(last[0].attrib) == dict(item.attrib)):
                last.append(item)
            else:
                groups.append((shape, [item]))
        for shape, group in groups:
            run = etree.SubElement(p, _HP_RUN)
            if shape is not None:
                run.set("charPrIDRef", shape)
            run.append(_joined(group))


def _joined(texts: list[etree._Element]) -> etree._Element:
    """The first hp:t of *texts* holding the mixed content (text, hp:tab, hp:lineBreak, ...) of
    them all in order, each text slot written once so the cost is linear in the content."""
    first = texts[0]
    if len(texts) == 1:
        return first
    owner = first[-1] if len(first) else None  # whose text slot is open: None for first.text
    pieces = [(first.text if owner is None else owner.tail) or ""]
    for more in texts[1:]:
        pieces.append(more.text or "")
        for child in list(more):
            _fill(first, owner, pieces)
            pieces = [child.tail or ""]
            first.append(child)
            owner = child
    _fill(first, owner, pieces)
    return first


def _fill(first: etree._Element, owner: etree._Element | None, pieces: list[str]) -> None:
    text = "".join(pieces) or None
    if owner is None:
        first.text = text
    else:
        owner.tail = text
