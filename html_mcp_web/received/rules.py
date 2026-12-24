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
removes must hold the refused elements, and the guarded ones (note references, tracked table and
section changes, simple fields, subdocuments; Hangul notes and fields), as the editor had them:
none inserted, no refused one deleted, none changed from n0 to n1 (a guarded one by its tag and
attributes), and none the editor dropped from the file's or added on its own (o against n0, by
tag), which a paragraph written whole from n1 would lose or gain. Changes are compared with n0,
not with o, because a retag writes none of the subtree and the editors redraw a picture they did
not touch (rhwp adds hp:effects and hp:outMargin to every hp:pic).

The review marks (a Word file's tracked insertions, deletions, moves and format changes, and its
comments' marks) are copied like text: made, changed or taken away by the owner's proposal,
decision or comment. The last comparison holds for them too: one the editor did not show, or made
on its own, is not lost or gained by a paragraph written whole. So is a Hangul memo, a field of type
MEMO whose begin holds its text, with its end; every other Hangul field stays guarded.

A new picture (an inline Word picture whose one link is its image; a Hangul hp:pic of an image
the package holds), a new Word table and a Word hyperlink (to an outside address or a bookmark)
are copied like a new paragraph. A guarded element may enter an inserted paragraph only when the
same element leaves the paragraph before it in the same save: Enter pressed before a field or a
note reference moves it into the new paragraph (moved() is told each paragraph the
inserts follow; the graft writes the moved element with the file's attributes, see moving()).

A Word picture may show another image: the r:embed of its a:blip changes and nothing else does,
where the drawing is inline and that is its one link (swapped()). With a second link, an SVG original
beside its PNG, the swap would change the copy and leave the original, so it is refused.

One Rules serves one graft: a Hangul table whose row count changed, and the guarded elements a
paragraph gave up to the paragraph inserted after it, are remembered between its write points.
"""
from __future__ import annotations

import copy
from collections import Counter
from typing import TYPE_CHECKING, Literal, Protocol

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.docx_import import R, W, W14
from html_mcp_web.received.docx_patch import _control_box, write_docx_checkbox
from html_mcp_web.received.hwpx_import import HC, HP
from html_mcp_web.received.wording import say, thing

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

    def moved(self, o: etree._Element | None, n0: etree._Element | None, n1: etree._Element | None) -> None:
        """The paragraph the next inserts follow, as the file, the editor before and after have it
        (None when they follow none): the guarded elements it gives up may enter them."""

    def within(self, o: etree._Element, n0: etree._Element, n1: etree._Element) -> None:
        """The paragraph the next writes are in, as the file, the editor before and after have it."""

    def moving(self, n1: etree._Element) -> list[tuple[etree._Element, etree._Element | None, etree._Element]]:
        """For the insert *n1* decide() just let take moved elements: each one (n1's element) with
        the file's and the editor's element before the edit, whose attributes the graft merges."""

    def whole(self, old: list[etree._Element], o: etree._Element) -> None:
        """After *o* was written whole from n1 (its children before: *old*): put back in the file's
        form what the editor draws its own way there."""


def _chain(element: etree._Element) -> list[etree._Element]:
    """*element* and its ancestors, nearest first."""
    out = []
    while element is not None:
        out.append(element)
        element = element.getparent()
    return out


def _changed_attributes(n0: etree._Element, n1: etree._Element) -> set[str]:
    return {name for name in {*n0.attrib, *n1.attrib} if n0.get(name) != n1.get(name)}


class _Rules:
    fmt: str
    #: The tags copied at a write point.
    copied: frozenset[str]
    #: The tags whose descendants are copied with them: a property list.
    properties: frozenset[str] = frozenset()
    #: The refused tags, each with what a refusal calls it (a wording.PHRASES key).
    refused: dict[str, str]
    #: The tags a copy may write only as the editor already had them, each with what a refusal
    #: calls it: references to notes, fields and content brought in from elsewhere, whose other
    #: half a copy does not write.
    guarded: dict[str, str] = {}
    #: The tags of review marks, which a copy makes, changes or takes away, but only where the
    #: editor showed the file's, each with what a refusal calls it.
    review: dict[str, str] = {}
    #: The paragraph tag.
    paragraph: str

    def __init__(self) -> None:
        #: The guarded elements the paragraph the next inserts follow gives up: their keys, each
        #: with the file's element (None when the file's and the editor's do not pair) and n0's.
        self.credit: list[tuple[tuple, etree._Element | None, etree._Element]] = []
        self.credit_from: etree._Element | None = None
        #: Whether the paragraph being written keeps all its guarded elements (within()).
        self.staying = False
        #: The guarded elements an insert took from a paragraph, by n0's paragraph: its own
        #: write points may then give them up.
        self.departed: dict[etree._Element, Counter] = {}
        #: The moved elements of each insert let through, for moving().
        self.moves: dict[etree._Element, list] = {}
        self.pending: list = []  # what decide() records when it answers "copy"
        #: What a picture shows, for a deleted one: media(side, element) gives the sha256 of the
        #: bytes the picture *element* of o ("o") or n0 ("n0") names through that side's own
        #: package, or None (a picture linked from outside, a part missing). The save sets it;
        #: without it no picture is deleted.
        self.media = None
        #: Whether a picture was given another image.
        self.swaps = False

    def decide(self, o, n0, n1, part) -> Answer:
        self.pending = []
        answer = self.judge(o, n0, n1)[0]
        if answer == "copy":
            for record in self.pending:
                record()
        self.pending = []
        return answer

    def what(self, o, n0, n1) -> str:
        return self.judge(o, n0, n1)[1]

    def judge(self, o, n0, n1) -> tuple[Answer, str]:
        """The answer and, for a refusal, what it names. Called again by what(), so it changes
        nothing itself: what a copy takes up (moved elements) is recorded in self.pending, which
        decide() applies."""
        element = o if o is not None else n1
        chain = _chain(element)
        if self.swapped(o, n0, n1):
            self.pending.append(lambda: setattr(self, "swaps", True))
            return "copy", ""
        new = o is None and n0 is None and self.new_object(element)  # a picture inserted
        gone = n1 is None and n0 is not None and self.same_picture(o, n0)  # one deleted, the file's as n0 showed it
        for node in (chain[1:] if new or gone else chain):
            if node.tag in self.refused:
                return "refuse", say(self.refused[node.tag])
        if gone:
            return "copy", ""
        if new:
            inside = self.refused_inside(o, n0, n1)
            return ("refuse", inside) if inside else ("copy", "")
        special = self.special(o, n0, n1, element, chain)
        if special is not None:
            return special
        if n1 is None and self.departing(o, n0):
            return "copy", ""
        if element.tag in self.guarded and self.staying:
            return "copy", ""
        holder = next((node for node in chain if node.tag in self.copied), None)
        if holder is not None and (holder is element or holder.tag in self.properties):
            inside = self.refused_inside(o, n0, n1)
            return ("refuse", inside) if inside else ("copy", "")
        inner = next(element.iter(*self.refused, *self.guarded), None) if element.tag == _hp("ctrl") else None
        if inner is not None:  # a Hangul control is named by what it holds
            return "refuse", say({**self.refused, **self.guarded}[inner.tag])
        return "refuse", say(self.guarded[element.tag]) if element.tag in self.guarded else thing(element)

    def swapped(self, o, n0, n1) -> bool:
        """Whether the write point is a picture's link to its image and nothing but it changed."""
        return False

    def special(self, o, n0, n1, element, chain) -> tuple[Answer, str] | None:
        """The answer for the format's own classes, or None to judge by tag."""
        return None

    def new_object(self, element: etree._Element) -> bool:
        """Whether *element*, inserted, is a new object of a kind a save adds (a picture)."""
        return False

    def picture(self, element: etree._Element) -> bool:
        """Whether *element* is a picture of one embedded image, which may be deleted."""
        return False

    def same_picture(self, o, n0) -> bool:
        """Whether the deleted *o* and *n0* are each a picture and show the same bytes, each read
        through its own side's package (self.media)."""
        if self.media is None or o is None or n0 is None or not (self.picture(o) and self.picture(n0)):
            return False
        mine = self.media("o", o)
        return mine is not None and mine == self.media("n0", n0)

    def whole(self, old, o) -> None:
        return None

    def outermost(self, root: etree._Element, tags) -> list[etree._Element]:
        """The elements of *tags* under *root*, in document order, none inside another."""
        found, stack = [], list(reversed([kid for kid in root if isinstance(kid.tag, str)]))
        while stack:
            node = stack.pop()
            if node.tag in tags:
                found.append(node)
            else:
                stack += reversed([kid for kid in node if isinstance(kid.tag, str)])
        return found

    def every(self, root: etree._Element, tags) -> list[etree._Element]:
        """The elements of *tags* under *root*, in document order, those inside another included."""
        return [node for node in root.iter(*tags) if node is not root]

    def free(self, element: etree._Element) -> bool:
        """Whether the guarded *element* of n0 or n1 may come, change and go (a Hangul memo)."""
        return False

    def compared(self, element: etree._Element) -> dict[str, str]:
        """The attributes a guarded element is compared by."""
        return dict(element.attrib)

    def start_tag(self, element: etree._Element) -> bytes:
        """A guarded element's tag, attributes and own text (a field's instruction), not its
        children: each guarded one among them is compared on its own."""
        bare = etree.Element(element.tag, self.compared(element))
        bare.text = element.text
        return canonical(bare, self.fmt)

    def key(self, element: etree._Element) -> tuple:
        return element.tag, self.start_tag(element)

    # Moved guarded elements

    def within(self, o, n0, n1) -> None:
        return None

    def moved(self, o, n0, n1) -> None:
        self.staying = False
        self.credit, self.credit_from = [], n0
        if n0 is None or n1 is None or n0.tag != self.paragraph:
            return
        before = [node for node in n0.iter(*self.guarded) if node is not n0]
        mine = [node for node in o.iter(*self.guarded) if node is not o] if o is not None else []
        if [node.tag for node in mine] != [node.tag for node in before]:
            return  # what moves must be the file's own: an element only the editor holds does not
        staying = Counter(self.key(node) for node in self.every(n1, self.guarded))
        for index, node in enumerate(before):
            key = self.key(node)
            if staying[key]:
                staying[key] -= 1
            else:
                self.credit.append((key, mine[index], node))

    def entering(self, n1: etree._Element) -> list | None:
        """The credit entries the guarded elements of the insert *n1* take, in their order, or None
        when one of them did not leave the paragraph before."""
        left = list(self.credit)
        taken = []
        for node in self.every(n1, self.guarded):
            found = next((entry for entry in left if entry[0] == self.key(node)), None)
            if found is None:
                if self.free(node):
                    continue
                return None
            left.remove(found)
            taken.append((node, found))
        return taken

    def take(self, n1: etree._Element, taken: list) -> None:
        for node, entry in taken:
            self.credit.remove(entry)
            self.departed.setdefault(self.credit_from, Counter())[entry[0]] += 1
        self.moves[n1] = [(node, entry[1], entry[2]) for node, entry in taken]

    def moving(self, n1):
        return self.moves.pop(n1, [])

    def departing(self, o, n0) -> bool:
        """Whether the write point (o, n0) deleted from a paragraph holds only guarded elements an
        insert took from that paragraph (Enter moved them), and no refused one; records it."""
        if n0 is None or self.refused_inside(o, n0, None):
            return False
        kids = [kid for kid in n0 if isinstance(kid.tag, str) and kid.tag not in self.properties]
        if n0.tag not in self.guarded and not (kids and all(kid.tag in self.guarded for kid in kids)):
            return False  # a run or control holding only them: anything else (a content control) stays
        paragraph = next((node for node in _chain(n0) if node.tag == self.paragraph), None)
        gone = [n0] if n0.tag in self.guarded else []
        gone += self.every(n0, self.guarded)
        left = Counter(self.departed.get(paragraph, Counter()))
        if not gone:
            return False
        for node in gone:
            key = self.key(node)
            if not left[key]:
                return False
            left[key] -= 1

        def record():
            self.departed[paragraph] = left
        self.pending.append(record)
        return True

    def refused_inside(self, o, n0, n1) -> str | None:
        """What a copy at this write point would change of a refused or guarded element in its
        subtree: one inserted (or a refused one deleted), one n1 changed from n0, or one the
        editor dropped from the file's or added on its own (o's against n0's, by tag), which a
        paragraph written whole from n1 would lose or gain. A new object of a kind a save adds is
        not refused; a guarded element is let into an insert when it left the paragraph before,
        and out of that paragraph when an insert took it."""
        for tags, key in ((self.refused, lambda element: canonical(element, self.fmt)), (self.guarded, self.start_tag)):
            find = self.outermost if tags is self.refused else self.every
            if tags is self.guarded and o is not None and n1 is not None and self.review:
                differing = _differing(self.every(o, self.review), self.every(n0, self.review), lambda node: node.tag)
                if differing is not None:
                    return say(self.review[differing.tag])
            if o is None:  # an insert may carry none, but what left the paragraph before
                found = [node for node in find(n1, tags) if not (tags is self.refused and self.new_object(node))]
                if found and tags is self.guarded:
                    if self.staying:
                        continue
                    taken = self.entering(n1)
                    if taken is not None:
                        self.pending.append(lambda n1=n1, taken=taken: self.take(n1, taken))
                        continue
                if found:
                    return say(tags[found[0].tag])
                continue
            if n1 is None:  # a delete may take a guarded one with its paragraph, not a refused one but a picture
                found = self.without_gone(o, n0, tags) if tags is self.refused else []
                if found:
                    return say(tags[found[0].tag])
                continue
            mine, before, after = (find(side, tags) for side in (o, n0, n1))
            if tags is self.refused:
                after = self.without_new(before, after, key)
                mine, before = self.without_deleted(mine, before, after, key)
            else:
                mine, before = self.without_departed(n0, mine, before)
            differing = _differing(mine, before, lambda element: element.tag)
            if tags is self.guarded:
                before, after = ([node for node in side if not self.free(node)] for side in (before, after))
            if differing is None:
                differing = _differing(before, after, lambda element: (element.tag, key(element)))
            if differing is not None:
                return say(tags[differing.tag])
        return None

    def without_new(self, before: list, after: list, key) -> list:
        """*after* without the new objects of a kind a save adds that *before* does not hold."""
        had = Counter(key(element) for element in before)
        kept = []
        for element in after:
            if had[key(element)]:
                had[key(element)] -= 1
                kept.append(element)
            elif not self.new_object(element):
                kept.append(element)
        return kept

    def without_gone(self, o, n0, tags) -> list:
        """The refused elements of the deleted *o* but the pictures that show what n0's in their
        place show."""
        mine = self.outermost(o, tags)
        before = self.outermost(n0, tags) if n0 is not None else []
        if [node.tag for node in mine] != [node.tag for node in before]:
            return mine
        return [node for node, theirs in zip(mine, before) if not self.same_picture(node, theirs)]

    def without_deleted(self, mine: list, before: list, after: list, key) -> tuple[list, list]:
        """o's and n0's refused elements without the pictures n1 no longer holds that show the same
        bytes on both sides (a picture the owner deleted from a paragraph written whole)."""
        if [node.tag for node in mine] != [node.tag for node in before]:
            return mine, before
        staying = Counter(key(element) for element in after)
        keep = []
        for index, (node, theirs) in enumerate(zip(mine, before)):
            if staying[key(theirs)]:
                staying[key(theirs)] -= 1
                keep.append(index)
            elif not self.same_picture(node, theirs):
                keep.append(index)
        return [mine[index] for index in keep], [before[index] for index in keep]

    def without_departed(self, n0, mine: list, before: list) -> tuple[list, list]:
        """o's and n0's guarded elements of the paragraph *n0* without those an insert took from it."""
        left = Counter(self.departed.get(n0, Counter()))
        if not left:
            return mine, before
        keep = []
        for index, node in enumerate(before):
            if left[self.key(node)]:
                left[self.key(node)] -= 1
            else:
                keep.append(index)
        paired = [node.tag for node in mine] == [node.tag for node in before]
        return ([mine[index] for index in keep] if paired else mine), [before[index] for index in keep]


def _differing(a: list[etree._Element], b: list[etree._Element], key) -> etree._Element | None:
    """The first element where the lists *a* and *b* differ by *key*, or one has more."""
    for x, y in zip(a, b):
        if key(x) != key(y):
            return y
    return (b[len(a)] if len(b) > len(a) else a[len(b)]) if len(a) != len(b) else None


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


_GLYPHS = (_w("t"), _w("sym"))


def _glyph_only(sdt: etree._Element) -> bool:
    """Whether the content-control box *sdt* holds one run drawing one glyph (w:t or w:sym), the
    only thing an editor writes there: anything else typed into the box is refused, not dropped."""
    content = sdt.find(_SDT_CONTENT)
    runs = [kid for kid in content if isinstance(kid.tag, str)] if content is not None else []
    if len(runs) != 1 or runs[0].tag != _w("r"):
        return False
    drawn = [kid for kid in runs[0] if isinstance(kid.tag, str) and kid.tag != _w("rPr")]
    return len(drawn) == 1 and drawn[0].tag in _GLYPHS and len(drawn[0].text or "") <= 1


def _drawing_box(element: etree._Element, box: etree._Element) -> bool:
    """Whether *element* is inside the content that draws the content-control box *box*."""
    node = element
    while node is not None and node is not box:
        if node.tag == _SDT_CONTENT and node.getparent() is box:
            return True
        node = node.getparent()
    return False


_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
#: What an inline picture holds: its size, its name, its frame settings and the picture.
_INLINE = frozenset((f"{{{_WP}}}extent", f"{{{_WP}}}effectExtent", f"{{{_WP}}}docPr", f"{{{_WP}}}cNvGraphicFramePr",
                     f"{{{_A}}}graphic"))
_HYPERLINK = _w("hyperlink")
_TR_PR, _ROW_MARKS = _w("trPr"), (_w("ins"), _w("del"))
#: A hyperlink's settings a save writes: its target (a relationship, or a bookmark of the
#: document), whether it is kept in the history, and its tip.
_HYPERLINK_SETTINGS = frozenset((f"{{{R}}}id", _w("anchor"), _w("history"), _w("tooltip")))


def _inline_picture(drawing: etree._Element) -> bool:
    """Whether the w:drawing *drawing* is an inline picture and nothing else: one wp:inline of a
    size, a name and one pic:pic, in DrawingML's own names, whose one link is its image's
    (a:blip r:embed: no linked image, no hyperlink on it)."""
    kids = [kid for kid in drawing if isinstance(kid.tag, str)]
    if len(kids) != 1 or kids[0].tag != f"{{{_WP}}}inline":
        return False
    inline = kids[0]
    if any(kid.tag not in _INLINE for kid in inline if isinstance(kid.tag, str)):
        return False
    extent = inline.find(f"{{{_WP}}}extent")  # ST_PositiveCoordinate, as Word reads a size
    if extent is None or not all(_coordinate(extent.get(name)) for name in ("cx", "cy")):
        return False
    data = inline.find(f"{{{_A}}}graphic/{{{_A}}}graphicData")
    if data is None or data.get("uri") != _PIC:
        return False
    if [kid.tag for kid in data if isinstance(kid.tag, str)] != [f"{{{_PIC}}}pic"]:
        return False
    if any(etree.QName(node).namespace not in (_WP, _A, _PIC) for node in inline.iter(etree.Element)):
        return False
    links = [(node.tag, name) for node in drawing.iter(etree.Element) for name in node.attrib
             if name.startswith(f"{{{R}}}")]
    return links == [(f"{{{_A}}}blip", f"{{{R}}}embed")]


def _coordinate(value: str | None) -> bool:
    return value is not None and value.isascii() and value.isdigit() and int(value) <= 27273042316900


def _embedded_picture(drawing: etree._Element) -> bool:
    """Whether the w:drawing *drawing* is an inline picture of one embedded image (one a:blip
    r:embed, nothing linked): the file's own pictures, which may hold more than a new one."""
    inline = [kid for kid in drawing if isinstance(kid.tag, str)]
    if len(inline) != 1 or inline[0].tag != f"{{{_WP}}}inline":
        return False
    data = inline[0].find(f"{{{_A}}}graphic/{{{_A}}}graphicData")
    links = [(node.tag, name) for node in drawing.iter(etree.Element) for name in node.attrib
             if name.startswith(f"{{{R}}}")]
    return data is not None and data.get("uri") == _PIC and links == [(f"{{{_A}}}blip", f"{{{R}}}embed")]


def _box_name(sdt: etree._Element) -> str | None:
    properties = sdt.find(_SDT_PR)
    named = [found.get(_w("val")) for found in (properties.find(_w("alias")), properties.find(_w("tag")))
             if found is not None] if properties is not None else []
    return "/".join(name or "" for name in named) or None


class _Unmarked:
    """PR 3's check box writer's PartEdit, for a box inside an element written whole: nothing
    needs marking, and a removed element only leaves the tree."""

    part = ""

    def changed(self, element: etree._Element) -> None:
        pass

    retagged = added = changed

    def remove(self, element: etree._Element) -> None:
        element.getparent().remove(element)


class DocxRules(_Rules):
    """The edit classes of a Word part (spec "What the splicer accepts")."""

    fmt = "docx"
    paragraph = _w("p")
    review = {**{_w(name): "a comment" for name in ("commentReference", "commentRangeStart", "commentRangeEnd")},
              **{_w(name): "a tracked change" for name in (
                  "ins", "del", "moveFrom", "moveTo", "rPrChange", "pPrChange", "moveFromRangeStart",
                  "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd")}}
    copied = frozenset((*(_w(name) for name in ("p", "r", "t", "delText", "tab", "br", "cr", "sym", "noBreakHyphen",
                                                "softHyphen", "rPr", "pPr", "tr", "tc", "sdtContent", "comment",
                                                "annotationRef", "proofErr",
                                                "lastRenderedPageBreak")), *review))
    properties = frozenset((_w("rPr"), _w("pPr")))
    refused = {_w("sectPr"): "the section settings", _w("drawing"): "a drawing",
               f"{{{_MC}}}AlternateContent": "a drawing", _w("pict"): "a drawing", _w("object"): "an embedded object",
               f"{{{_MATH}}}oMath": "an equation", f"{{{_MATH}}}oMathPara": "an equation"}
    guarded = {**{_w(name): "a note reference" for name in ("footnoteReference", "endnoteReference")},
               # The other revision marks of WordprocessingML: a table's, a section's and custom XML's.
               **{_w(name): "a tracked change" for name in (
                   "sectPrChange", "tblPrChange", "tblPrExChange", "trPrChange", "tcPrChange", "tblGridChange",
                   "numberingChange", "cellIns", "cellDel", "cellMerge", "customXmlInsRangeStart",
                   "customXmlInsRangeEnd", "customXmlDelRangeStart", "customXmlDelRangeEnd",
                   "customXmlMoveFromRangeStart", "customXmlMoveFromRangeEnd", "customXmlMoveToRangeStart",
                   "customXmlMoveToRangeEnd")},
               **{_w(name): "a field" for name in ("fldSimple", "fldChar", "instrText", "delInstrText")},
               _w("dataBinding"): "a content control's data binding",
               _w("subDoc"): "a subdocument", _w("altChunk"): "imported content"}

    def new_object(self, element):
        return element.tag == _w("drawing") and _inline_picture(element)

    def within(self, o, n0, n1):
        """A paragraph with the same fields and notes in the same order before and after may move them
        between its runs and tracked changes: accepting an insertion that holds a field takes it
        out, proposing its deletion strikes it out, accepting a format change writes its run anew."""
        mine, before, after = (self.every(side, self.guarded) for side in (o, n0, n1))
        self.staying = ([self.key(node)[0] for node in mine] == [self.key(node)[0] for node in before]
                        and [self.key(node) for node in before] == [self.key(node) for node in after])

    def key(self, element):
        """As _Rules', but a field's instruction is the same one struck out."""
        if element.tag != _w("delInstrText"):
            return super().key(element)
        plain = etree.Element(_w("instrText"), dict(element.attrib))
        plain.text = element.text
        return super().key(plain)

    def picture(self, element):
        return element.tag == _w("drawing") and _embedded_picture(element)

    def swapped(self, o, n0, n1):
        """As _Rules': the r:embed of the a:blip of an inline picture of one image, which o shows as n0
        did, in no other drawing or embedded object."""
        if any(side is None or side.tag != f"{{{_A}}}blip" for side in (o, n0, n1)):
            return False
        if _changed_attributes(n0, n1) != {f"{{{R}}}embed"} or not same_children(n0, n1, self.fmt):
            return False
        above = [node for node in _chain(o) if node.tag in self.refused]
        drawings = [next((node for node in _chain(side) if node.tag == _w("drawing")), None) for side in (n0, n1)]
        return (len(above) == 1 and None not in drawings and self.picture(drawings[1])
                and self.same_picture(above[0], drawings[0]))

    def start_tag(self, element):
        """As _Rules', but a field's begin is compared with its form field settings (a drop-down's
        choices), all but a legacy check box's state, which the check box class writes."""
        if element.tag != _w("fldChar"):
            return super().start_tag(element)
        bare = copy.deepcopy(element)
        for state in bare.iterfind(f"{_w('ffData')}/{_CHECK_BOX}/{_CHECKED}"):
            state.getparent().remove(state)
        return canonical(bare, self.fmt)

    def special(self, o, n0, n1, element, chain):
        box = _docx_box(chain)
        if box is not None:
            return self.box(o, n0, n1, element, box)
        if element.tag in _CONTROL_VALUES and o is not None and n1 is not None and element.getparent().tag == _SDT_PR:
            if _changed_attributes(n0, n1) <= _CONTROL_VALUES[element.tag] and same_children(n0, n1, self.fmt):
                return "copy", ""
        if element.tag == _w("showingPlcHdr") and n1 is None and element.getparent().tag == _SDT_PR:
            return "copy", ""  # a placeholder control given a value, as PR 3's writer does
        # Written whole, a box holds only its glyph, which whole() draws in the file's form.
        boxes = n1.iter(_SDT) if o is not None and n1 is not None else ()
        if any(_content_box(box) and not _glyph_only(box) for box in boxes):
            return "refuse", say("a check box")
        if element.tag == _TR_PR and self.row_marks_only(o, n0, n1):
            return "copy", ""
        if element.tag == _HYPERLINK:  # a link made, re-aimed or taken off; its target is checked with the package
            if n1 is not None and (set(n1.attrib) - _HYPERLINK_SETTINGS or n1.find(f".//{_w('t')}") is None
                                   or n1.get(f"{{{R}}}id") is None and n1.get(_w("anchor")) is None):
                return "refuse", say("a hyperlink's settings")
            inside = self.refused_inside(o, n0, n1)
            return ("refuse", inside) if inside else ("copy", "")
        if element.tag == _w("tbl") and (o is None or n1 is None):  # a table inserted or deleted whole
            inside = self.refused_inside(o, n0, n1)
            return ("refuse", inside) if inside else ("copy", "")
        return None

    @staticmethod
    def row_marks_only(o, n0, n1) -> bool:
        """Whether a table row's settings change by its tracked insertion or deletion alone, and hold
        nothing else the editor did not show (an editor leaves <w:trPr/> of an accepted row)."""
        def others(settings):
            return [canonical(kid, "docx") for kid in settings if isinstance(kid.tag, str) and kid.tag not in _ROW_MARKS] \
                if settings is not None else []
        return others(o) == others(n0) == others(n1)

    def whole(self, old, o):
        """Each content-control check box in *o*, written whole from n1, drawn again in the file's
        form: its content taken from the file's box of the same name (else at the same place)
        and its glyph set by PR 3's writer from n1's state, so eigenpal's w:sym stays out."""
        before = [box for kid in old for box in kid.iter(_SDT) if _content_box(box)]
        after = [box for box in o.iter(_SDT) if _content_box(box)]
        for index, box in enumerate(after):
            name = _box_name(box)
            mine = next((found for found in before if name is not None and _box_name(found) == name),
                        before[index] if len(before) == len(after) else None)
            content, theirs = box.find(_SDT_CONTENT), mine.find(_SDT_CONTENT) if mine is not None else None
            if content is None or theirs is None or _control_box(mine) is None:
                continue
            drawn = copy.deepcopy(theirs)
            drawn.tail = content.tail
            box.replace(content, drawn)
            write_docx_checkbox(_Unmarked(), box, _box_state(box))

    def box(self, o, n0, n1, element, box) -> tuple[Answer, str]:
        """A write point in a check box. The state is the box's flag (w14:checked, w:checked);
        a content control's run only draws it, so a change there alone is the editor's drawing
        (eigenpal writes a ticked box as w:sym) and is not written. A changed flag is written by
        rewrite() through PR 3's writer, which draws the glyph in the file's own form."""
        if box.tag == _SDT and _control_box(box) is None:
            return "refuse", say("a check box")
        if box.tag == _SDT and element is not box and _drawing_box(element, box):
            after = _docx_box(_chain(n1)) if n1 is not None else None
            glyph = (_glyph_only(after) if after is not None else
                     element.tag in _GLYPHS or any(node.tag == _w("rPr") for node in _chain(element)))
            if not glyph:
                return "refuse", say("a check box")
            return "rewrite", ""
        if o is not None and n1 is not None:
            before, after = _docx_box(_chain(n0)), _docx_box(_chain(n1))
            if before is not None and after is not None and _box_without_state(before) == _box_without_state(after):
                return "rewrite", ""
        elif box.tag == _SDT and element.tag == _W14_CHECKED and n1 is None:
            return "rewrite", ""  # the flag taken away: unchecked
        elif box.tag == _CHECK_BOX and element.tag == _CHECKED:
            return "copy", ""  # a legacy box draws nothing but its flag, so n1's flag is its form
        return "refuse", say("a check box")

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

_TBL, _TR, _SUBLIST, _SZ, _CHECK_BTN, _FIELD_BEGIN = (_hp(name) for name in (
    "tbl", "tr", "subList", "sz", "checkBtn", "fieldBegin"))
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


#: What a new picture holds, as rhwp writes one: its sizes, place, turn and clip, and the image.
_PICTURE_PARTS = frozenset((*(_hp(name) for name in (
    "offset", "orgSz", "curSz", "flip", "rotationInfo", "renderingInfo", "imgRect", "imgClip", "inMargin", "imgDim",
    "effects", "sz", "pos", "outMargin", "shapeComment")), f"{{{HC}}}img"))


def _new_picture(pic: etree._Element) -> bool:
    """Whether the hp:pic *pic* is a picture of an image and nothing else: no link (href), no
    caption or other content, and its image named by binaryItemIDRef (the package check finds
    that item, the part and its type)."""
    if pic.tag != _hp("pic") or pic.get("href", "") != "":
        return False
    if any(kid.tag not in _PICTURE_PARTS for kid in pic if isinstance(kid.tag, str)):
        return False
    images = pic.findall(f"{{{HC}}}img")
    return len(images) == 1 and bool(images[0].get("binaryItemIDRef"))


def is_memo(element: etree._Element) -> bool:
    """Whether *element* is a memo's hp:fieldBegin, or the hp:fieldEnd of one of its tree."""
    if element.tag == _FIELD_BEGIN:
        return element.get("type") == "MEMO"
    return element.tag == _hp("fieldEnd") and any(
        begin.get("type") == "MEMO" and begin.get("id") == element.get("beginIDRef")
        for begin in element.getroottree().getroot().iter(_FIELD_BEGIN))


class HwpxRules(_Rules):
    """The edit classes of a Hangul part (spec "What the splicer accepts")."""

    fmt = "hwpx"
    paragraph = _hp("p")
    copied = frozenset(_hp(name) for name in ("p", "run", "t", "tr", "tc", "subList"))
    refused = {_hp("secPr"): "the section settings", _hp("pagePr"): "the page setup", _hp("colPr"): "the columns",
               _hp("pic"): "a picture", _hp("ole"): "an OLE object", _hp("equation"): "an equation",
               _hp("chart"): "a chart", **{_hp(name): "a drawing" for name in _DRAWINGS}}
    guarded = {_hp("footNote"): "a footnote", _hp("endNote"): "an endnote", _hp("fieldBegin"): "a field",
               _hp("fieldEnd"): "a field", _hp("hiddenComment"): "a memo"}

    def __init__(self) -> None:
        super().__init__()
        #: The tables (o's, n0's and n1's) whose row count the editor changed.
        self.resized: set[etree._Element] = set()

    def new_object(self, element):
        return _new_picture(element)

    def free(self, element):
        return is_memo(element)

    def picture(self, element):
        images = element.findall(f"{{{HC}}}img") if element.tag == _hp("pic") else []
        return len(images) == 1 and bool(images[0].get("binaryItemIDRef"))

    def same_picture(self, o, n0):
        """As _Rules', or two frames with no picture in them yet, which one put in takes the place of."""
        def frame(element) -> bool:
            images = element.findall(f"{{{HC}}}img") if element is not None and element.tag == _hp("pic") else []
            return len(images) == 1 and not images[0].get("binaryItemIDRef")
        return super().same_picture(o, n0) or frame(o) and frame(n0)

    def key(self, element):
        """As _Rules', but a field moved by Enter is compared whole, its settings with it (a link
        field's target), as in place; only its dirty flag is not."""
        if element.tag != _FIELD_BEGIN:
            return super().key(element)
        bare = copy.deepcopy(element)
        bare.attrib.pop("dirty", None)
        return element.tag, canonical(bare, self.fmt)

    def compared(self, element: etree._Element) -> dict[str, str]:
        """As _Rules', but a field's dirty flag, which Hangul sets when it is filled, is not compared."""
        attributes = dict(element.attrib)
        if element.tag == _FIELD_BEGIN:
            attributes.pop("dirty", None)
        return attributes

    def special(self, o, n0, n1, element, chain):
        both = o is not None and n1 is not None
        if self.memo(o, n0, n1):
            inside = self.refused_inside(o, n0, n1)
            return ("refuse", inside) if inside else ("copy", "")
        if element.tag == _CHECK_BTN:
            if (both and _changed_attributes(n0, n1) <= {"value"} and n1.get("value") is not None
                    and same_children(n0, n1, self.fmt)):
                return "rewrite", ""
            return "refuse", say("a check box")
        if any(node.tag == _CHECK_BTN for node in chain):
            return "refuse", say("a check box")
        if element.tag == _hp("tab") and both:  # a tab's width is where the line puts the next text
            return ("copy", "") if _changed_attributes(n0, n1) <= {"width"} else ("refuse", say("a tab"))
        if element.tag == _FIELD_BEGIN and both:  # Hangul marks a filled 누름틀 dirty, as PR 3's writer does
            return (("copy", "") if _changed_attributes(n0, n1) <= {"dirty"} and same_children(n0, n1, self.fmt)
                    else ("refuse", say("a field's settings")))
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
            return "refuse", say("the table's layout")
        if element.tag == _SZ and element.getparent() is table:
            if both and _changed_attributes(n0, n1) <= {"width", "height"}:
                return "rewrite", ""  # rhwp recomputes the size: the width stays the file's
            return "refuse", say("the table's layout")
        row = next((node for node in chain if node.getparent() is table), None)
        if row is None or row.tag != _TR:
            return "refuse", say("the table's layout")
        sides = [node for node in (o, n1) if node is not None]
        if not any(_table_of(_chain(side)) in self.resized for side in sides):
            return None  # rows unchanged: a cell merged or split is refused by its tags
        # Rows were added or deleted: graft pairs the rows without their rowAddr and numbers them
        # again after placing them; a row whose cells changed with them (a merged cell spanning one
        # more row) is written from n1.
        inside = self.refused_inside(o, n0, n1)
        return ("refuse", inside) if inside else ("copy", "")

    @staticmethod
    def memo(o, n0, n1) -> bool:
        """Whether the write point is a memo's begin or end, its control, or in what a memo says of
        itself (its text is a paragraph's), on each side that has it."""
        def of_memo(node) -> bool:
            if node.tag == _hp("ctrl"):
                kids = [kid for kid in node if isinstance(kid.tag, str)]
                return len(kids) == 1 and is_memo(kids[0])
            if is_memo(node):
                return True
            return any(above.tag == _hp("parameters") and is_memo(above.getparent()) for above in _chain(node))
        return all(of_memo(node) for node in (n0, n1) if node is not None) if n0 is not None or o is None else False

    def rewrite(self, edit, o, n1) -> None:
        if o.tag == _SZ:
            if n1.get("height") is not None:
                o.set("height", n1.get("height"))
        else:
            o.set("value", n1.get("value"))
        edit.retagged(o)
