"""What an editor's change may write into a received file: the splice's edit classes.

graft() asks its Rules at each write point, before anything is written there: an element written
whole or retagged (o, n0 and n1 all given), inserted (o and n0 None) or deleted (n1 None).
decide() puts the change in one class:

- copy: written as the graft writes it, from n1, attributes merged three ways.
- rewrite: written by rewrite() in the file's own form, where the editor writes it in another
  (a check box, a Hangul table's size), or not written where it is only the editor's way of
  drawing what did not change (the glyph inside a check box). The graft walks no further under
  a write point it was told to rewrite.
- refuse: the save is refused; what() names what the editor changed, for the message.

A write point is judged with what is above it and below it. Above: a refused element anywhere on
the way up (a section's settings, a drawing, an equation) refuses, so does a rewritten one that
rewrite() cannot write, and otherwise the write point's own tag must be one the format copies, or
sit inside a property list it copies whole (w:pPr, w:rPr). Below: the subtree a copy writes or
removes must hold no refused element the editor changed (n0 against n1; one inserted or deleted
refuses). It is compared with n0, not with o, because a retag writes none of it and the editors
redraw a picture they did not touch (rhwp adds hp:effects and hp:outMargin to every hp:pic).

One Rules serves one graft: a Hangul table whose row count changed is remembered between its
write points.
"""
from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Literal, Protocol

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.docx_import import W, W14
from html_mcp_web.received.docx_patch import _control_box, write_docx_checkbox
from html_mcp_web.received.hwpx_import import HP

if TYPE_CHECKING:
    from html_mcp_web.received.splice import PartEdit

Answer = Literal["copy", "rewrite", "refuse"]

_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_MATH = "http://schemas.openxmlformats.org/officeDocument/2006/math"


def _w(name: str) -> str:
    return f"{{{W}}}{name}"


def _hp(name: str) -> str:
    return f"{{{HP}}}{name}"


class Rules(Protocol):
    def decide(self, o: etree._Element | None, n0: etree._Element | None, n1: etree._Element | None,
               part: str) -> Answer:
        """The class of the change at a write point: o, n0 and n1 its three versions, o and n0
        None for an insert, n1 None for a delete."""

    def rewrite(self, edit: PartEdit, o: etree._Element | None, n1: etree._Element | None) -> None:
        """Write the change decide() answered "rewrite" for into *edit*, in the file's own form."""

    def what(self, o: etree._Element | None, n0: etree._Element | None, n1: etree._Element | None) -> str:
        """What the editor changed at a write point decide() refused, as the message names it."""


def _chain(element: etree._Element) -> list[etree._Element]:
    """*element* and its ancestors, nearest first."""
    out = []
    while element is not None:
        out.append(element)
        element = element.getparent()
    return out


def _named(element: etree._Element) -> str:
    local = etree.QName(element).localname
    return f"{element.prefix}:{local}" if element.prefix else local


def _changed_attributes(n0: etree._Element, n1: etree._Element) -> set[str]:
    return {name for name in {*n0.attrib, *n1.attrib} if n0.get(name) != n1.get(name)}


class _Rules:
    fmt: str
    #: The tags copied at a write point.
    copied: frozenset[str]
    #: The tags whose descendants are copied with them: a property list.
    properties: frozenset[str] = frozenset()
    #: The refused tags, each with what a refusal calls it.
    refused: dict[str, str]

    def decide(self, o, n0, n1, part) -> Answer:
        return self.judge(o, n0, n1)[0]

    def what(self, o, n0, n1) -> str:
        return self.judge(o, n0, n1)[1]

    def judge(self, o, n0, n1) -> tuple[Answer, str]:
        """The answer and, for a refusal, what it names. Called again by what(), so it changes
        nothing but what it remembers for later write points."""
        element = o if o is not None else n1
        chain = _chain(element)
        for node in chain:
            if node.tag in self.refused:
                return "refuse", self.refused[node.tag]
        special = self.special(o, n0, n1, element, chain)
        if special is not None:
            return special
        holder = next((node for node in chain if node.tag in self.copied), None)
        if holder is not None and (holder is element or holder.tag in self.properties):
            inside = self.refused_inside(o, n0, n1)
            return ("refuse", inside) if inside else ("copy", "")
        return "refuse", _named(element)

    def special(self, o, n0, n1, element, chain) -> tuple[Answer, str] | None:
        """The answer for the format's own classes, or None to judge by tag."""
        return None

    def outermost_refused(self, root: etree._Element) -> list[etree._Element]:
        """The refused elements under *root*, in document order, none inside another."""
        found, stack = [], list(reversed([kid for kid in root if isinstance(kid.tag, str)]))
        while stack:
            node = stack.pop()
            if node.tag in self.refused:
                found.append(node)
            else:
                stack += reversed([kid for kid in node if isinstance(kid.tag, str)])
        return found

    def refused_inside(self, o, n0, n1) -> str | None:
        """What a copy at this write point would change of a refused element in its subtree."""
        if o is None or n1 is None:
            found = self.outermost_refused(n1 if o is None else o)
            return self.refused[found[0].tag] if found else None
        before, after = self.outermost_refused(n0), self.outermost_refused(n1)
        for a, b in zip(before, after):
            if a.tag != b.tag or canonical(a, self.fmt) != canonical(b, self.fmt):
                return self.refused[b.tag]
        if len(before) != len(after):
            return self.refused[(after if len(after) > len(before) else before)[min(len(before), len(after))].tag]
        return None


# Word

_SDT, _SDT_PR, _SDT_CONTENT, _CHECK_BOX, _CHECKED = (_w(name) for name in (
    "sdt", "sdtPr", "sdtContent", "checkBox", "checked"))
_W14_CHECKBOX, _W14_CHECKED = f"{{{W14}}}checkbox", f"{{{W14}}}checked"
#: Changes PR 3's writer makes to a content control's properties when it writes its value.
_CONTROL_VALUES = {_w("dropDownList"): {_w("lastValue")}, _w("comboBox"): {_w("lastValue")},
                   _w("date"): {_w("fullDate")}}
_TRUE = ("1", "true", "on")


def _content_box(sdt: etree._Element) -> bool:
    properties = sdt.find(_SDT_PR)
    return properties is not None and properties.find(_W14_CHECKBOX) is not None


def _docx_box(chain: list[etree._Element]) -> etree._Element | None:
    """The check box holding the first element of *chain*: a content control's w:sdt or a legacy
    field's w:checkBox."""
    return next((node for node in chain if node.tag == _CHECK_BOX or node.tag == _SDT and _content_box(node)), None)


def _box_state(box: etree._Element) -> bool:
    """Whether the check box *box* (an element of n1) is checked."""
    if box.tag == _SDT:
        flag = box.find(f"{_SDT_PR}/{_W14_CHECKBOX}/{_W14_CHECKED}")
        return flag is not None and flag.get(f"{{{W14}}}val", "0").lower() in _TRUE
    flag = box.find(_CHECKED)
    if flag is None:
        flag = box.find(_w("default"))
        return flag is not None and flag.get(_w("val"), "0").lower() in _TRUE
    return flag.get(_w("val"), "1").lower() in _TRUE


def _box_without_state(box: etree._Element) -> bytes:
    """*box* without its state and the run that draws it, as two editors' versions compare."""
    bare = copy.deepcopy(box)
    if bare.tag == _SDT:
        for gone in (bare.find(_SDT_CONTENT), bare.find(f"{_SDT_PR}/{_W14_CHECKBOX}/{_W14_CHECKED}")):
            if gone is not None:
                gone.getparent().remove(gone)
    else:
        for gone in bare.findall(_CHECKED):
            bare.remove(gone)
    return canonical(bare, "docx")


def _drawing_box(element: etree._Element, box: etree._Element) -> bool:
    """Whether *element* is inside the content that draws the content-control box *box*."""
    node = element
    while node is not None and node is not box:
        if node.tag == _SDT_CONTENT and node.getparent() is box:
            return True
        node = node.getparent()
    return False


class DocxRules(_Rules):
    """The edit classes of a Word part (spec "What the splicer accepts")."""

    fmt = "docx"
    copied = frozenset(_w(name) for name in ("p", "r", "t", "tab", "br", "rPr", "pPr", "tr", "tc", "sdtContent"))
    properties = frozenset((_w("rPr"), _w("pPr")))
    refused = {_w("sectPr"): "the section settings", _w("drawing"): "a drawing",
               f"{{{_MC}}}AlternateContent": "a drawing", _w("pict"): "a drawing", _w("object"): "an embedded object",
               f"{{{_MATH}}}oMath": "an equation", f"{{{_MATH}}}oMathPara": "an equation"}

    def special(self, o, n0, n1, element, chain):
        box = _docx_box(chain)
        if box is not None:
            return self.box(o, n0, n1, element, box)
        if element.tag in _CONTROL_VALUES and o is not None and n1 is not None and element.getparent().tag == _SDT_PR:
            if _changed_attributes(n0, n1) <= _CONTROL_VALUES[element.tag] and same_children(n0, n1, self.fmt):
                return "copy", ""
        if element.tag == _w("showingPlcHdr") and n1 is None and element.getparent().tag == _SDT_PR:
            return "copy", ""  # a placeholder control given a value, as PR 3's writer does
        return None

    def box(self, o, n0, n1, element, box) -> tuple[Answer, str]:
        """A write point in a check box. The state is the box's flag (w14:checked, w:checked);
        a content control's run only draws it, so a change there alone is the editor's drawing
        (eigenpal writes a ticked box as w:sym) and is not written. A changed flag is written by
        rewrite() through PR 3's writer, which draws the glyph in the file's own form."""
        if box.tag == _SDT and _control_box(box) is None:
            return "refuse", "a check box"
        if box.tag == _SDT and element is not box and _drawing_box(element, box):
            return "rewrite", ""
        if o is not None and n1 is not None:
            before, after = _docx_box(_chain(n0)), _docx_box(_chain(n1))
            if before is not None and after is not None and _box_without_state(before) == _box_without_state(after):
                return "rewrite", ""
        elif box.tag == _SDT and element.tag == _W14_CHECKED and n1 is None:
            return "rewrite", ""  # the flag taken away: unchecked
        elif box.tag == _CHECK_BOX and element.tag == _CHECKED:
            return "copy", ""  # a legacy box draws nothing but its flag, so n1's flag is its form
        return "refuse", "a check box"

    def rewrite(self, edit, o, n1) -> None:
        if o is None:
            return
        box = _docx_box(_chain(o))
        if box.tag == _SDT and o is not box and _drawing_box(o, box):
            return
        write_docx_checkbox(edit, box, False if n1 is None else _box_state(_docx_box(_chain(n1))))


def same_children(a: etree._Element, b: etree._Element, fmt: str) -> bool:
    kids_a = [canonical(kid, fmt) for kid in a if isinstance(kid.tag, str)]
    return kids_a == [canonical(kid, fmt) for kid in b if isinstance(kid.tag, str)]


# Hangul

_TBL, _TR, _SUBLIST, _SZ, _CELL_ADDR, _CHECK_BTN, _FIELD_BEGIN = (_hp(name) for name in (
    "tbl", "tr", "subList", "sz", "cellAddr", "checkBtn", "fieldBegin"))
_DRAWINGS = ("rect", "container", "line", "ellipse", "arc", "polygon", "curve", "connectLine", "textart")


def _table_of(chain: list[etree._Element]) -> etree._Element | None:
    """The hp:tbl whose own structure (rows, cells, size; not a cell's text) the first element of
    *chain* is part of."""
    for node in chain:
        if node.tag == _SUBLIST:
            return None
        if node.tag == _TBL:
            return node
    return None


class HwpxRules(_Rules):
    """The edit classes of a Hangul part (spec "What the splicer accepts")."""

    fmt = "hwpx"
    copied = frozenset(_hp(name) for name in ("p", "run", "t", "tr", "tc", "subList"))
    refused = {_hp("secPr"): "the section settings", _hp("pagePr"): "the page setup", _hp("colPr"): "the columns",
               _hp("pic"): "a picture", _hp("ole"): "an OLE object", _hp("equation"): "an equation",
               _hp("chart"): "a chart", **{_hp(name): "a drawing" for name in _DRAWINGS}}

    def __init__(self) -> None:
        #: The tables (o's, n0's and n1's) whose row count the editor changed.
        self.resized: set[etree._Element] = set()

    def special(self, o, n0, n1, element, chain):
        both = o is not None and n1 is not None
        if element.tag == _CHECK_BTN:
            if both and _changed_attributes(n0, n1) <= {"value"} and same_children(n0, n1, self.fmt):
                return "rewrite", ""
            return "refuse", "a check box"
        if any(node.tag == _CHECK_BTN for node in chain):
            return "refuse", "a check box"
        if element.tag == _FIELD_BEGIN and both:  # Hangul marks a filled 누름틀 dirty, as PR 3's writer does
            return (("copy", "") if _changed_attributes(n0, n1) <= {"dirty"} and same_children(n0, n1, self.fmt)
                    else ("refuse", "a field's settings"))
        table = _table_of(chain)
        if table is None:
            return None
        if element is table:
            if not both:  # a whole table inserted or deleted
                inside = self.refused_inside(o, n0, n1)
                return ("refuse", inside) if inside else ("copy", "")
            changed = _changed_attributes(n0, n1)
            if changed and changed <= {"rowCnt"}:
                self.resized.update((o, n0, n1))
                return "copy", ""
            return "refuse", "the table's layout"
        if element.tag == _SZ and element.getparent() is table:
            if both and _changed_attributes(n0, n1) <= {"width", "height"}:
                return "rewrite", ""  # rhwp recomputes the size: the width stays the file's
            return "refuse", "the table's layout"
        row = next((node for node in chain if node.getparent() is table), None)
        if row is None or row.tag != _TR:
            return "refuse", "the table's layout"
        sides = [node for node in (o, n1) if node is not None]
        if not any(_table_of(_chain(side)) in self.resized for side in sides):
            return None  # rows unchanged: a cell merged or split is refused by its tags
        # Rows were added or deleted: the editor renumbered the rowAddr of each row after the
        # change, so graft cannot pair those rows by content and pairs them by place; they are
        # written from n1 cell by cell.
        if element.tag == _CELL_ADDR and both:
            return "rewrite", ""
        inside = self.refused_inside(o, n0, n1)
        return ("refuse", inside) if inside else ("copy", "")

    def rewrite(self, edit, o, n1) -> None:
        if o.tag == _SZ:
            if n1.get("height") is not None:
                o.set("height", n1.get("height"))
        elif o.tag == _CELL_ADDR:
            row = o.getparent().getparent()
            rows = [kid for kid in row.getparent() if kid.tag == _TR]
            o.set("rowAddr", str(rows.index(row)))
            if n1.get("colAddr") is not None:
                o.set("colAddr", n1.get("colAddr"))
        else:
            o.set("value", n1.get("value"))
        edit.retagged(o)
