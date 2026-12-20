"""What two versions of a received part are compared by, so that only real edits count.

An editor that loads a received file and writes it back changes things no reader sees: Word
editors number paragraphs (w14:paraId, w14:textId), keep revision marks (w:rsid*) and write
xml:space where it changes nothing; rhwp numbers Hangul paragraphs (hp:p@id), drops or adds the
line caches Hangul keeps (hp:linesegarray) and groups a paragraph's controls into runs of its
own. canonical() removes those differences from a copy and gives its exclusive C14N, so two
elements are the same() when a reader cannot tell them apart.

A Hangul paragraph is compared as its items(): the elements its runs hold, each with the
character shape it is drawn in. Only text (hp:t) is drawn in a shape, so a section's settings
or a control moved to a run of another shape is no change; adjacent text in one shape reads as
one hp:t, however the runs split it.
"""
from __future__ import annotations

import copy

from lxml import etree

from html_mcp_web.received.docx_import import W, W14
from html_mcp_web.received.hwpx_import import HP

#: The attributes an editor renumbers on each save, which the splice restores from the file:
#: a Clark attribute name on any element, or "<Clark element name>@<attribute>" on that element.
RENUMBERED: dict[str, tuple[str, ...]] = {
    "docx": (f"{{{W14}}}paraId", f"{{{W14}}}textId"),
    "hwpx": (f"{{{HP}}}p@id",),
}

_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_XML_WHITESPACE = " \t\r\n"  # not str.strip()'s: a no-break or full-width space is text
_RSID = f"{{{W}}}rsid"
_W_R, _W_RPR, _W_T = (f"{{{W}}}{name}" for name in ("r", "rPr", "t"))
_HP_P, _HP_RUN, _HP_T, _HP_LINESEG = (f"{{{HP}}}{name}" for name in ("p", "run", "t", "linesegarray"))


def fmt_of(part: str, package_format: str) -> str:
    """The canonical form *part* compares by: "opc" (C14N alone) for the package's content
    types and relationships, else *package_format*."""
    return "opc" if part == "[Content_Types].xml" or part.endswith(".rels") else package_format


def items(p: etree._Element, fmt: str) -> list[tuple[str | None, etree._Element]]:
    """The paragraph *p*'s items in order, as (shape, element) with each element *p*'s own.

    hwpx: the children of each hp:run, shape the run's charPrIDRef for hp:t and None for
    anything that draws no text (hp:secPr, hp:ctrl, ...); hp:linesegarray is left out, and any
    other child of *p* is an item of shape None. docx: the children of each w:r but its w:rPr,
    shape the run's w:rPr in canonical form ("" without one); any other child of *p* (w:pPr,
    w:hyperlink, w:ins, a bookmark, ...) is an item of shape None."""
    listed: list[tuple[str | None, etree._Element]] = []
    if fmt == "hwpx":
        for child in p:
            if child.tag == _HP_RUN:
                shape = child.get("charPrIDRef")
                listed += [(shape if item.tag == _HP_T else None, item) for item in child]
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
    return etree.tostring(copied, method="c14n", exclusive=True)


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
        if element.tag == _W_T:
            text = element.text or ""
            inner = text.strip(_XML_WHITESPACE)
            if not inner and ("\n" in text or "\r" in text):  # a lone space or tab is text
                element.text = None
            if not element.text or inner == text:
                element.attrib.pop(_XML_SPACE, None)


def _hwpx(root: etree._Element) -> None:
    for cache in list(root.iter(_HP_LINESEG)):
        if cache.getparent() is not None:
            cache.getparent().remove(cache)
    for p in list(root.iter(_HP_P)):
        _drop_renumbered(p, "hwpx")
        listed = items(p, "hwpx")
        for child in list(p):
            p.remove(child)
        text = shape = None
        for item_shape, item in listed:
            item.tail = None
            if item.tag == _HP_T and text is not None and item_shape == shape:
                _join(text, item)
                continue
            run = etree.SubElement(p, _HP_RUN)
            if item.tag == _HP_T:
                if item_shape is not None:
                    run.set("charPrIDRef", item_shape)
                text, shape = item, item_shape
            else:
                text = shape = None
            run.append(item)


def _join(text: etree._Element, more: etree._Element) -> None:
    """Append hp:t *more*'s mixed content (text, hp:tab, hp:lineBreak, ...) to hp:t *text*."""
    if len(text):
        text[-1].tail = (text[-1].tail or "") + (more.text or "")
    else:
        text.text = (text.text or "") + (more.text or "")
    for child in list(more):
        text.append(child)
