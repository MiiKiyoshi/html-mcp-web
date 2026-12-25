"""Write an editor's edit into a received XML part at the smallest elements its two outputs differ in.

graft(o, n0, n1) takes three versions of one part: o, the file on disk; n0, what an editor (or
html-mcp itself, in file mode) wrote before the edit; n1, what it wrote after. The three trees are
walked together from the root. Where n0 and n1 are the same (canon.same), o's element and its
bytes stay. Where they differ:

- Attributes merge three ways: o's value where n0 and n1 agree, else n1's. The ids an editor
  renumbers (canon.RENUMBERED) always keep o's value.
- Children are aligned between n0 and n1 by canonical form, then by tag inside an unequal range;
  paired children are walked, inserted ones copied from n1, deleted ones removed from o. o's
  children are paired with n0's one for one when their tags agree, else aligned the same way.
- A paragraph (w:p, hp:p) is compared as canon.items(), its run children each with the look it is
  drawn in, not as its runs. When o's items are n0's item for item, the paragraph is rebuilt from
  o's own elements: unchanged items keep their bytes, changed ones are walked, new ones go into o's
  run of their look beside them, or a run split from it. A Hangul paragraph whose items changed
  loses its line cache, and so does each paragraph holding the table cell it stands in.
- Where o and n0 cannot be paired (the editor dropped or added something on its own) the element
  is written whole from n1, with the renumbered ids restored from o at equal paths and new ones
  made unique in the part.
- A text change (an element's own text or the tails of its children) writes that element whole.

In file mode all three trees are html-mcp's own files, so o differing from n0 at a paragraph or
element n0 to n1 changes is a conflict: SpliceConflict names the block and nothing is written.
Where the schema gives an element's children an order and lets each stand once (a property list, a
cell), a child added beside one the file gained since goes where the order has it; two of one kind
are merged when they are property lists themselves, and are a conflict when they differ.
The height of a Hangul table is no such change where it was only counted: rhwp raises it to what the
text takes, and says in hp:cellSz when a person drags a row. One set so wins, on either side; of two
counted ones the file's stays, and two set ones are a conflict.
With *pristine* (the file as received), a written element that a reader cannot tell from the
received element at the same path (a Word paragraph: the one of the same w14:paraId) takes the
received bytes, climbing to the outermost such ancestor, so typing a word and undoing it, or
rejecting a proposal, which leaves a Word run in pieces, gives the received bytes back.

PR 3's PartEdit writes the edited tree into o's bytes.
"""
from __future__ import annotations

import bisect
import copy
import difflib
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from lxml import etree

from html_mcp_web.received.address import element_children
from html_mcp_web.received.canon import RENUMBERED, canonical, items, settled
from html_mcp_web.received.docx_import import R, W, W14
from html_mcp_web.received.docx_patch import RPR_ORDER
from html_mcp_web.received.hwpx_import import HC, HP
from html_mcp_web.received.package import ReceivedFileError, parse_xml, shown
from html_mcp_web.received.splice import PartEdit, element_spans
from html_mcp_web.received.wording import say

if TYPE_CHECKING:
    from html_mcp_web.received.rules import Rules

_W_P, _W_R, _W_RPR, _W_T, _W_BODY, _W_DOCUMENT, _W_TBL, _W_VAL = (
    f"{{{W}}}{name}" for name in ("p", "r", "rPr", "t", "body", "document", "tbl", "val"))
_HP_P, _HP_RUN, _HP_T, _HP_LINESEG, _HP_SUBLIST, _HP_TC, _HP_CAPTION, _HP_TBL = (
    f"{{{HP}}}{name}" for name in ("p", "run", "t", "linesegarray", "subList", "tc", "caption", "tbl"))
_W_SDT, _W14_CHECKBOX = f"{{{W}}}sdt", f"{{{W}}}sdtPr/{{{W14}}}checkbox"
_HP_TR, _HP_CELL_ADDR = f"{{{HP}}}tr", f"{{{HP}}}cellAddr"
_PARA_ID = f"{{{W14}}}paraId"
_HP_PIC, _HC_IMG = f"{{{HP}}}pic", f"{{{HC}}}img"
_HP_SZ, _HP_CELL_SZ = f"{{{HP}}}sz", f"{{{HP}}}cellSz"
_PARAGRAPHS = frozenset((_W_P, _HP_P))
_RUNS = frozenset((_W_R, _HP_RUN))
_TEXTS = (_W_T, _HP_T)
#: The children that stand once, in the schema's order, by what holds them (ECMA-376 CT_RPr, CT_SdtPr,
#: CT_TrPr and others; OWPML's hp:tc): name to rank. A row's settings stand in any order before its marks.
_ORDERS: dict[str, dict[str, int]] = {
    f"{{{space}}}{holder}": {f"{{{space}}}{name}": rank for rank, names in enumerate(order) for name in names.split()}
    for space, holder, order in (
        (W, "rPr", (*RPR_ORDER, "rPrChange")),
        (W, "sdtPr", ("rPr", "alias", "tag", "id", "lock", "placeholder", "temporary", "showingPlcHdr", "dataBinding",
                      "label", "tabIndex")),
        (W, "trPr", ("cnfStyle divId gridBefore gridAfter wBefore wAfter cantSplit trHeight tblHeader tblCellSpacing "
                     "jc hidden", "ins", "del", "trPrChange")),
        (W, "tr", ("tblPrEx", "trPr")), (W, "tc", ("tcPr",)), (W, "tbl", ("tblPr", "tblGrid")),
        (W, "sdt", ("sdtPr", "sdtEndPr", "sdtContent")),
        (HP, "tc", ("subList", "cellAddr", "cellSpan", "cellSz", "cellMargin")))}
#: The parts whose top-level blocks the agent's refs number (b0, b1, ... and t<n> for a table).
_MAIN_PARTS = frozenset(("word/document.xml", "Contents/section0.xml"))
#: The references a written element may make, by the name Grafted.new_refs gives them.
_HWPX_REFS = ("charPrIDRef", "paraPrIDRef", "borderFillIDRef")
_DOCX_REF_ATTRIBUTES = {f"{{{R}}}id": "r:id", f"{{{R}}}embed": "r:embed"}
_DOCX_REF_ELEMENTS = {f"{{{W}}}{name}": f"w:{name}" for name in ("numId", "rStyle", "pStyle", "tblStyle")}
#: The ids a new drawing carries that must not be another's in the part: a Word picture's
#: wp:docPr id, and a Hangul object's id and instid (every Hangul object has a zOrder).
_WP_DOC_PR = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr"
_W_TR, _W_TC, _W_TCPR = f"{{{W}}}tr", f"{{{W}}}tc", f"{{{W}}}tcPr"
_W_MERGES = frozenset((f"{{{W}}}gridSpan", f"{{{W}}}vMerge"))
_W_HYPERLINK, _W_ANCHOR = f"{{{W}}}hyperlink", f"{{{W}}}anchor"
#: Word's limit on w14:paraId and w14:textId.
_WORD_ID_LIMIT = 0x80000000
#: The most tags (counted as "<") each of o, n0 and n1 may hold, read at each call. The graft is
#: linear in the part: about 20 microseconds a tag for one edit and 40 when every paragraph is
#: edited, so this bounds one save near 10 s; a 23-page report is about 6,000 tags.
MAX_GRAFT_TAGS = 250_000
#: Past this many pairs (len(a) * len(b)) a range is aligned in linear time, not by difflib,
#: whose cost grows with the product (18 s for 10,000 paragraphs all edited).
_DIFFLIB_PAIRS = 250_000


@dataclass(frozen=True)
class Placed:
    """One element written: its path in the written part (in o, for one removed), its Clark tag
    and the first 40 characters of its text."""

    kind: Literal["changed", "added", "removed", "retagged"]
    path: tuple[int, ...]
    tag: str
    text: str


@dataclass
class Grafted:
    """The part's bytes, what was written, the reference ids the written elements use by attribute
    ("charPrIDRef", "r:id", ...), for the reference check, and each paragraph changed and element
    deleted between other blocks, as n0 has it with what n1 has for it (None when deleted)."""

    data: bytes
    placed: list[Placed] = field(default_factory=list)
    new_refs: dict[str, set[str]] = field(default_factory=dict)
    edited: list[tuple[etree._Element, etree._Element | None]] = field(default_factory=list)


class SpliceConflict(ReceivedFileError):
    """In file mode, a place the file changed at since the version the splice takes back from."""

    def __init__(self, ref: str, text: str, where: str | None = None):
        super().__init__(say("changed since", where=where or say("block", ref=ref, text=shown(text[:40]))))
        self.ref = ref
        self.text = text


def graft(o: bytes, n0: bytes, n1: bytes, part: str, fmt: str, mode: Literal["editor", "file"],
          pristine: bytes | None = None, rules: Rules | None = None) -> Grafted:
    """*o* with the change from *n0* to *n1* written at the smallest elements, as the module says.

    *fmt* is the canonical form the part compares by ("docx", "hwpx", or "opc" for content types
    and relationships). *rules* is asked before each write and may rewrite it or refuse."""
    if fmt not in ("docx", "hwpx", "opc"):
        raise ValueError(f"no graft for {fmt!r}")
    if n0 == n1:
        return Grafted(o)
    too_large(part, o, n0, n1)
    n0_root, n1_root = parse_xml(n0, part), parse_xml(n1, part)
    work = _Graft(PartEdit(o, part), fmt, mode, rules)
    if work.same(n0_root, n1_root):
        return Grafted(o)
    work.walk(n0_root, n1_root)
    if not work.placed and not work.rewritten:
        return Grafted(o)
    data = work.edit.to_bytes()
    if pristine is not None:
        data = work.with_received_bytes(data, pristine)
    return Grafted(data, work.placed_list(), work.refs, work.edited)


def _property_list(element: etree._Element) -> bool:
    """Whether *element* is one of Word's property lists (w:rPr, w:tcPr, ...)."""
    return element.tag.startswith(f"{{{W}}}") and element.tag.endswith("Pr")


def too_large(part: str, *versions: bytes) -> None:
    """Refuse a part one of whose *versions* holds more than MAX_GRAFT_TAGS tags, counted as "<"
    before anything parses it."""
    if max(data.count(b"<") for data in versions) > MAX_GRAFT_TAGS:
        raise ReceivedFileError(say("too large", part=shown(part), tags=f"{MAX_GRAFT_TAGS:,}"))


def _row_key(row: etree._Element) -> bytes:
    """A Hangul table row's canonical form without its cells' rowAddr, which only numbers the row:
    an editor that adds or removes a row renumbers every row after it, and those rows are still the
    file's (graft renumbers them after placing the rows)."""
    bare = copy.deepcopy(row)
    for address in bare.iterfind(f"{_HP_TC}/{_HP_CELL_ADDR}"):
        address.attrib.pop("rowAddr", None)
    return canonical(bare, "hwpx")


def _heights_set(before: etree._Element, after: etree._Element) -> bool:
    """Whether somebody set a row's height between two versions of a Hangul table: a cell has a height
    that none had (a new row takes its neighbour's), as many cells share out the old ones anew, or, with
    rows come or gone, a row that stayed, known by its cells and text, has other heights."""
    old, new = ([size.get("height") for size in table.iterfind(f"{_HP_TR}/{_HP_TC}/{_HP_CELL_SZ}")]
                for table in (before, after))
    if not set(new) <= set(old) or len(new) == len(old):
        return Counter(new) != Counter(old)
    was, now = (_row_heights(table) for table in (before, after))
    return any((was[shape] - now[shape]) and (now[shape] - was[shape]) for shape in was.keys() & now.keys())


def _row_heights(table: etree._Element) -> dict[tuple, Counter]:
    """How often each row of cells' heights stands in a Hangul table, by the row's shape."""
    rows: dict[tuple, Counter] = {}
    for row in table.iterfind(_HP_TR):
        heights = tuple(size.get("height") for size in row.iterfind(f"{_HP_TC}/{_HP_CELL_SZ}"))
        rows.setdefault(_row_shape(row), Counter())[heights] += 1
    return rows


def _uncounted(element: etree._Element) -> bytes:
    """A Hangul element's canonical form without the heights of the tables in it, which are counted."""
    bare = copy.deepcopy(element)
    for size in bare.iterfind(f".//{_HP_TBL}/{_HP_SZ}"):
        size.attrib.pop("height", None)
    return canonical(bare, "hwpx")


def _row_shape(row: etree._Element) -> tuple:
    """A Hangul table row's cell layout, each cell's column and spans, and its text."""
    layout = tuple((cell.find(f"{{{HP}}}cellAddr").get("colAddr") if cell.find(f"{{{HP}}}cellAddr") is not None else None,
                    *((span.get("colSpan"), span.get("rowSpan")) if (span := cell.find(f"{{{HP}}}cellSpan")) is not None
                      else (None, None)))
                   for cell in row.iterfind(_HP_TC))
    return layout, "".join(t.text or "" for t in row.iter(f"{{{HP}}}t"))


def _unpair_rows(pairs: Pairs, kids_0: list, kids_1: list) -> Pairs:
    """*pairs* with each pair of Hangul rows whose cell layout and text both differ taken apart, as a
    delete and an insert: a row the agent inserted beside a row of another layout it deleted, which
    pairing by tag would take for one row whose cells were merged or split. A row merged or split
    in place keeps its text, stays paired, and the rules judge its cells."""
    out: Pairs = []
    for i, j in pairs:
        if (i is not None and j is not None and kids_0[i].tag == _HP_TR and kids_1[j].tag == _HP_TR
                and all(a != b for a, b in zip(_row_shape(kids_0[i]), _row_shape(kids_1[j])))):
            out += [(i, None), (None, j)]
        else:
            out.append((i, j))
    return out


#: The elements of a slide whose children stand in the order the owner gave them.
_FREE_LISTS = frozenset(("spTree", "grpSp", "txBody", "tbl", "tr"))


def _own_text(element: etree._Element) -> tuple:
    return (element.text, *(child.tail for child in element))


def _holds_text(element: etree._Element) -> bool:
    """Whether *element*'s own text counts: it has no children (w:t, hp:t, a parameter), or
    text that is not only whitespace between them (an hp:t holding hp:tab)."""
    return not len(element) or any(piece and piece.strip(" \t\r\n") for piece in _own_text(element))


def _text(element: etree._Element) -> str:
    """The text a reader sees in *element*: its w:t and hp:t."""
    if element.tag in _TEXTS:
        return "".join(element.itertext())
    return "".join("".join(text.itertext()) for text in element.iter(*_TEXTS))


#: What holds text a block shows apart from its own: a Hangul control's (a header, footer or
#: note in the title's run), a shape's or a Word text box's.
_ELSEWHERE = frozenset((f"{{{HP}}}ctrl", f"{{{HP}}}drawText", f"{{{W}}}txbxContent"))


def block_text(block: etree._Element) -> str:
    """The text of a top-level block as its owner reads it there: its w:t and hp:t, not those of
    the header, footer, notes or text boxes it holds (a table's cells are its own)."""
    out, stack = [], [block]
    while stack:
        node = stack.pop()
        if node.tag in _TEXTS:
            out.append("".join(node.itertext()))
        elif node.tag not in _ELSEWHERE:
            stack += reversed([kid for kid in node if isinstance(kid.tag, str)])
    return "".join(out)


def _blank(item: etree._Element) -> bool:
    return item.tag in (_HP_RUN, _HP_T) and not item.text and not len(item)


Pairs = list[tuple[int | None, int | None]]


def _align(keys_a: list, keys_b: list, tags_a: list, tags_b: list, looks=None) -> Pairs:
    """The pairs (i, j) of two lists in order, (i, None) a deleted a[i] and (None, j) an inserted
    b[j]: equal keys first, then equal tags inside each range the keys leave unequal (with
    *looks*, two functions giving an element of a and of b by place its shape, first by those:
    see _by_tag).

    A range drops its common start and end in one pass. What is left goes to difflib while its
    size allows; past that, the keys found once in each list anchor it, in the longest run that
    keeps both orders (patience diff, n log n), and the gaps between anchors are aligned the same
    way. A range with no such key is paired by tag (see _by_tag)."""
    out: Pairs = []
    work: list = [(0, len(keys_a), 0, len(keys_b))]
    while work:
        task = work.pop()
        if isinstance(task, list):
            out += task
            continue
        i1, i2, j1, j2 = task
        start = 0
        while i1 + start < i2 and j1 + start < j2 and keys_a[i1 + start] == keys_b[j1 + start]:
            start += 1
        end = 0
        while i2 - end > i1 + start and j2 - end > j1 + start and keys_a[i2 - 1 - end] == keys_b[j2 - 1 - end]:
            end += 1
        head = [(i1 + k, j1 + k) for k in range(start)]
        tail = [(i2 - end + k, j2 - end + k) for k in range(end)]
        i1, j1, i2, j2 = i1 + start, j1 + start, i2 - end, j2 - end
        middle: list = []
        if i1 == i2 or j1 == j2:
            middle.append([(i, None) for i in range(i1, i2)] + [(None, j) for j in range(j1, j2)])
        elif (i2 - i1) * (j2 - j1) <= _DIFFLIB_PAIRS:
            pairs: Pairs = []
            opcodes = difflib.SequenceMatcher(None, keys_a[i1:i2], keys_b[j1:j2], autojunk=False).get_opcodes()
            for op, p1, p2, q1, q2 in opcodes:
                if op == "equal":
                    pairs += [(i1 + p1 + k, j1 + q1 + k) for k in range(p2 - p1)]
                else:
                    pairs += _by_tag(tags_a, tags_b, i1 + p1, i1 + p2, j1 + q1, j1 + q2, looks)
            middle.append(pairs)
        else:
            anchors = _unique_anchors(keys_a, keys_b, i1, i2, j1, j2)
            if not anchors:
                middle.append(_by_tag(tags_a, tags_b, i1, i2, j1, j2, looks))
            else:
                at_a, at_b = i1, j1
                for i, j in anchors:
                    middle += [(at_a, i, at_b, j), [(i, j)]]
                    at_a, at_b = i + 1, j + 1
                middle.append((at_a, i2, at_b, j2))
        work.append(tail)
        work += reversed(middle)
        work.append(head)
    return out


def _unique_anchors(keys_a: list, keys_b: list, i1: int, i2: int, j1: int, j2: int) -> Pairs:
    """The pairs of keys found once in keys_a[i1:i2] and once in keys_b[j1:j2], the longest run of
    them in the same order in both (longest increasing subsequence, n log n)."""
    seen_a: dict = {}
    for i in range(i1, i2):
        seen_a[keys_a[i]] = None if keys_a[i] in seen_a else i
    seen_b: dict = {}
    for j in range(j1, j2):
        seen_b[keys_b[j]] = None if keys_b[j] in seen_b else j
    candidates = sorted((i, seen_b[key]) for key, i in seen_a.items()
                        if i is not None and seen_b.get(key) is not None)
    tails: list[int] = []  # the smallest last j of an increasing run of each length
    ends: list[int] = []  # the candidate index ending that run
    back: list[int] = []
    for index, (_, j) in enumerate(candidates):
        length = bisect.bisect_left(tails, j)
        if length == len(tails):
            tails.append(j)
            ends.append(index)
        else:
            tails[length] = j
            ends[length] = index
        back.append(ends[length - 1] if length else -1)
    run, index = [], ends[-1] if ends else -1
    while index >= 0:
        run.append(candidates[index])
        index = back[index]
    return run[::-1]


def _by_tag(tags_a: list, tags_b: list, i1: int, i2: int, j1: int, j2: int, looks=None) -> Pairs:
    """tags_a[i1:i2] and tags_b[j1:j2] paired by tag: one for one when the tags agree (a select
    all and format), by difflib while small, else the common start and end by tag and the rest
    deleted and inserted. With *looks*, elements of the same shape (a paragraph by what it holds
    besides its text) pair first, and the rest by tag: so Enter pressed before a field pairs the
    field's paragraph with the part holding it, and typing in the next paragraph in the same save
    leaves that one paired with itself, not with the new paragraph; and a row put in above one with
    a merged cell is not taken for it."""
    a, b = tags_a[i1:i2], tags_b[j1:j2]
    if a == b:
        return [(i1 + k, j1 + k) for k in range(len(a))]
    pairs: Pairs = []
    if looks is not None and len(a) * len(b) <= _DIFFLIB_PAIRS:
        look_a, look_b = [looks[0](i) for i in range(i1, i2)], [looks[1](j) for j in range(j1, j2)]
        for op, p1, p2, q1, q2 in difflib.SequenceMatcher(None, look_a, look_b, autojunk=False).get_opcodes():
            if op == "equal":
                pairs += [(i1 + p1 + k, j1 + q1 + k) for k in range(p2 - p1)]
            else:
                pairs += _by_tag(tags_a, tags_b, i1 + p1, i1 + p2, j1 + q1, j1 + q2)
        return pairs
    if len(a) * len(b) <= _DIFFLIB_PAIRS:
        for op, p1, p2, q1, q2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if op == "equal":
                pairs += [(i1 + p1 + k, j1 + q1 + k) for k in range(p2 - p1)]
            else:
                pairs += [(i1 + i, None) for i in range(p1, p2)] + [(None, j1 + j) for j in range(q1, q2)]
        return pairs
    start = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    end = 0
    while end < min(len(a), len(b)) - start and a[len(a) - 1 - end] == b[len(b) - 1 - end]:
        end += 1
    pairs += [(i1 + k, j1 + k) for k in range(start)]
    pairs += [(i1 + i, None) for i in range(start, len(a) - end)]
    pairs += [(None, j1 + j) for j in range(start, len(b) - end)]
    pairs += [(i2 - end + k, j2 - end + k) for k in range(end)]
    return pairs


def _numbers(kids: list) -> Counter:
    """How often each w14:paraId is among *kids*: a paragraph the editor kept has the same one before
    and after, so accepting every change pairs each with itself past the paragraphs that went."""
    return Counter(kid.get(_PARA_ID) for kid in kids if kid.get(_PARA_ID) is not None)


def _by_path(root: etree._Element) -> dict[tuple[int, ...], etree._Element]:
    """Every element under *root*, *root* included as (), by its path of element children."""
    found = {(): root}
    stack = [((), root)]
    while stack:
        path, element = stack.pop()
        for index, child in enumerate(element_children(element)):
            found[(*path, index)] = child
            stack.append(((*path, index), child))
    return found


class _Graft:
    def __init__(self, edit: PartEdit, fmt: str, mode: str, rules):
        self.edit, self.fmt, self.mode, self.rules = edit, fmt, mode, rules
        self.keys: dict[etree._Element, bytes] = {}  # canonical forms of n0's and n1's elements
        self.looks: dict[etree._Element, tuple] = {}  # see look()
        self.stack: list[tuple[etree._Element, etree._Element, etree._Element]] = []
        self.placed: list[tuple[str, etree._Element, tuple[int, ...] | None]] = []
        self.written: dict[etree._Element, None] = {}
        self.refs: dict[str, set[str]] = {}
        self.edited: list[tuple[etree._Element, etree._Element | None]] = []  # see Grafted
        self.indexes: dict[etree._Element, dict[etree._Element, int]] = {}  # see path()
        self.rewritten = False  # whether the rules wrote something themselves
        self.ids: dict[str, Counter] | None = None  # see unique()
        # The renumbered attributes this part's elements carry: (element tag or None, attribute).
        self.renumbered = [(tag or None, attribute) for tag, _, attribute in
                           (name.rpartition("@") for name in RENUMBERED.get(fmt, ()))]
        #: The Hangul tables of o whose rows somebody gave another height since n0, as read before
        #: anything is written into them.
        self.heights_set: set[etree._Element] = set()
        self.used: dict[tuple[str | None, str], set[int]] = {name: set() for name in self.renumbered}
        self.cursor = dict.fromkeys(self.renumbered, 1)  # no id below it is free
        for element in edit.root.iter(etree.Element):
            for name in self.names(element):
                value = self.number(element.get(name[1]))
                if value is not None:
                    self.used[name].add(value)
        # Each top-level block's ref and text as the file has them, read before anything is
        # written, so a refusal names the block as it was.
        self.body = edit.root.find(_W_BODY) if edit.root.tag == _W_DOCUMENT else edit.root
        self.blocks: dict[etree._Element, tuple[str, str]] = {}
        if self.body is not None:
            for index, node in enumerate(element_children(self.body)):
                self.blocks[node] = (self.ref(node, index), block_text(node))

    # Comparing

    def key(self, element: etree._Element) -> bytes:
        """The canonical form of an element of n0 or n1, which do not change (a Hangul row's
        without its place, see _row_key)."""
        if element not in self.keys:
            self.keys[element] = _row_key(element) if element.tag == _HP_TR else canonical(element, self.fmt)
        return self.keys[element]

    def same(self, a: etree._Element, b: etree._Element) -> bool:
        return self.key(a) == self.key(b)

    def item_key(self, item: tuple[str | None, etree._Element]) -> tuple:
        shape, element = item
        return ("", shape) if _blank(element) else (shape, self.key(element))

    @staticmethod
    def item_match(item: tuple[str | None, etree._Element]) -> tuple:
        """What o's item must share with n0's to stand for it: tag, text and look. A Hangul table
        is matched by its tag alone: its cells are walked as places of their own. So is a Word
        check box control, whose glyph the file and an editor draw differently (eigenpal's w:sym
        for the file's w:t): the rules write the box in the file's form from its flag."""
        shape, element = item
        if _blank(element):
            return ("", "", shape)
        by_tag = element.tag == _HP_TBL or element.tag == _W_SDT and element.find(_W14_CHECKBOX) is not None
        return (element.tag, "" if by_tag else "".join(element.itertext()), shape)

    def look(self, element: etree._Element) -> tuple:
        """An element of n0 or n1 by its shape alone: a paragraph by the tags of the items it holds
        besides its text (a field, a note, a check box, a picture; not their text or look), a Word
        row by its cells' widths in columns and vertical merges, anything else by its tag."""
        if element not in self.looks:
            held: list = []
            if element.tag in _PARAGRAPHS:
                held = [item.tag for _, item in items(element, self.fmt) if item.tag not in _TEXTS and not _blank(item)]
            elif element.tag == _W_TR:
                held = [tuple((found.tag, found.get(_W_VAL)) for found in cell.iterfind(_W_TCPR + "/*") if found.tag in _W_MERGES)
                        for cell in element.iterfind(_W_TC)]
            self.looks[element] = (element.tag, *held)
        return self.looks[element]

    def paragraph_key(self, p: etree._Element) -> bytes:
        """The canonical form of a paragraph without the Hangul tables it holds, which file mode
        compares: an edit in one cell does not make the paragraph holding the table changed, so
        edits in two cells of one table are two places."""
        if self.fmt != "hwpx" or p.find(f"{_HP_RUN}/{_HP_TBL}") is None:
            return canonical(p, self.fmt)
        bare = copy.deepcopy(p)
        for table in bare.findall(f"{_HP_RUN}/{_HP_TBL}"):
            table.getparent().remove(table)
        return canonical(bare, self.fmt)

    # Walking

    def walk(self, n0_root: etree._Element, n1_root: etree._Element) -> None:
        o_root = self.edit.root
        if not o_root.tag == n0_root.tag == n1_root.tag:
            raise ReceivedFileError(say("other root", part=shown(self.edit.part)))
        self.stack.append((o_root, n0_root, n1_root))
        while self.stack:
            self.frame(*self.stack.pop())

    def frame(self, o: etree._Element, n0: etree._Element, n1: etree._Element) -> None:
        if self.same(n0, n1):
            return
        self.moved(None, None, None)
        if o.tag in _PARAGRAPHS:
            if self.mode == "file" and self.paragraph_key(o) != self.paragraph_key(n0):
                raise self.conflict(o)
            self.edited.append((n0, n1))
            if not self.paragraph(o, n0, n1):
                self.whole(o, n0, n1)
            return
        # A property list holds no text, also when it is empty: one changed since is merged by its children.
        listed = self.mode == "file" and _property_list(o) and self.o_key(o) != self.key(n0)
        if not listed and (_holds_text(n0) or _holds_text(n1)) and _own_text(n0) != _own_text(n1):
            self.whole(o, n0, n1)
            return
        if o.tag == _HP_TBL and _heights_set(n0, o):
            self.heights_set.add(o)
        kids_o, kids_0, kids_1 = element_children(o), element_children(n0), element_children(n1)
        keys_o, keys_0, keys_1 = ([self.o_key(kid) for kid in kids_o], [self.key(kid) for kid in kids_0],
                                  [self.key(kid) for kid in kids_1])
        tags_o, tags_0, tags_1 = ([kid.tag for kid in kids] for kids in (kids_o, kids_0, kids_1))
        # o's children are paired with n0's by content, never by position: in file mode o is a
        # later revision, which may have lost one child and gained another.
        o_of: dict[int, etree._Element] = {}
        gained: list[etree._Element] = []  # o's children that no child of n0 stands for
        exact: set[int] = set()  # the children of n0 whose partner in o is the same
        for k, i in _align(keys_o, keys_0, tags_o, tags_0):
            if k is not None and i is not None:
                o_of[i] = kids_o[k]
                if keys_o[k] == keys_0[i] or self.only_counted(kids_o[k], kids_0[i]):
                    exact.add(i)
            elif k is not None:
                gained.append(kids_o[k])
        numbers_0, numbers_1 = _numbers(kids_0), _numbers(kids_1)

        def look(kid: etree._Element) -> tuple:
            number = kid.get(_PARA_ID)
            return (_PARA_ID, number) if numbers_0[number] == numbers_1[number] == 1 else self.look(kid)

        pairs = _align(keys_0, keys_1, tags_0, tags_1, (lambda i: look(kids_0[i]), lambda j: look(kids_1[j])))
        if o.tag == _HP_TBL:
            pairs = _unpair_rows(pairs, kids_0, kids_1)
        for i, j in pairs:
            if i is not None and i not in o_of and (j is None or keys_0[i] != keys_1[j]):
                if self.mode == "file":
                    raise self.conflict(kids_0[i])
                self.whole(o, n0, n1)
                return
        merged = self.merged(o, n0, n1)
        if merged is not None:
            if not self.allowed(o, n0, n1):
                return
            self.retag(o, *merged)
        wrote = merged is not None or o.tag == _HP_SZ  # all attributes: the file's height may stay
        # Where an insert goes. In editor mode: after the last of o's children placed so far. In
        # file mode: beside the o child standing for the n0 child before it or after it, whichever
        # is the same as n0's (unchanged since); next to the previous when both are and are
        # adjacent in o. Both changed, or something new between them, and the place n1 names is
        # not known in o: SpliceConflict. At the start of the list only the next child can say.
        following: list[int | None] = [None] * len(pairs)
        upcoming = None
        for index in range(len(pairs) - 1, -1, -1):
            following[index] = upcoming
            if pairs[index][0] is not None:
                upcoming = pairs[index][0]
        cursor = None  # editor mode: the last child of o placed
        previous: int | None = None  # the n0 child before the next insert
        placed = None  # the child this run of inserts placed last
        removing: list[etree._Element] = []  # removed after the inserts are placed beside them
        for index, (i, j) in enumerate(pairs):
            if i is not None:
                kid = o_of.get(i)
                previous, placed = i, None
                if kid is not None:
                    cursor = kid
                # The inserts after a paragraph may take the guarded elements it gives up.
                self.moved(kid, kids_0[i], kids_1[j] if j is not None else None)
                if j is not None:
                    if kid is not None and keys_0[i] != keys_1[j]:
                        self.stack.append((kid, kids_0[i], kids_1[j]))
                        wrote = True
                    continue
                if self.mode == "file" and i not in exact:
                    raise self.conflict(kid)
                if self.allowed(kid, kids_0[i], None):
                    removing.append(kid)
                    self.edited.append((kids_0[i], None))
                wrote = True
            elif kids_1[j].tag != _HP_LINESEG:
                wrote = True
                ordered = self.ordered_place(o, kids_1[j], gained) if self.mode == "file" and gained else None
                if ordered == -1:
                    continue
                if ordered is not None:
                    at = ordered
                elif placed is not None:
                    at = o.index(placed) + 1
                elif self.mode == "file":
                    at = self.file_place(o, kids_0, o_of, exact, previous, following[index])
                else:
                    at = 0 if cursor is None else o.index(cursor) + 1
                if self.allowed(None, None, kids_1[j], where=o, at=at):
                    new = self.copied(kids_1[j], self.moving(kids_1[j]))
                    o.insert(at, new)
                    self.add(new)
                    self.uncache(new)
                    cursor = placed = new
        for kid in removing:
            self.remove(kid)
            self.uncache(o)
        if o.tag == _HP_TBL and (any(kid.tag == _HP_TR for kid in removing) or any(
                i is None and kids_1[j].tag == _HP_TR for i, j in pairs)):
            self.renumber_rows(o)
        if not wrote:  # a difference no child or attribute holds (a comment, a prefix): write it whole
            self.whole(o, n0, n1)

    def renumber_rows(self, table: etree._Element) -> None:
        """Each cell's rowAddr in the Hangul *table* set to its row's place, after rows were added
        or removed: rows are paired without it (_row_key), so a row after the change keeps the
        file's bytes but for this number."""
        rows = [kid for kid in table if kid.tag == _HP_TR]
        for place, row in enumerate(rows):
            for cell in row:
                address = cell.find(_HP_CELL_ADDR) if cell.tag == _HP_TC else None
                if address is not None and address.get("rowAddr") != str(place):
                    address.set("rowAddr", str(place))
                    if self.edit.received_path(address) is not None:
                        self.edit.retagged(address)
                        self.mark("retagged", address)

    def ordered_place(self, o: etree._Element, new: etree._Element, gained: list) -> int | None:
        """Where in *o*, which *gained* children since n0, the child *new* of n1 goes by the schema's order,
        -1 when the file has it already (or it is merged into the file's own), and None when *o* is a
        free list, whose neighbours give the place. SpliceConflict when both sides gave *o* the same
        thing differently, or the order is not known here."""
        order = _ORDERS.get(o.tag)
        properties = _property_list(o)
        if not properties and (order is None or new.tag not in order):
            return None
        twin = next((kid for kid in gained if kid.tag == new.tag), None)
        if twin is not None:
            if self.o_key(twin) == self.key(new) or _property_list(new) and not len(new) and not new.attrib:
                return -1
            if not _property_list(new):
                raise self.conflict(o)
            self.stack.append((twin, etree.Element(new.tag), new))
            return -1
        if order is None:
            raise self.conflict(o)
        known = [(index, order[kid.tag]) for index, kid in enumerate(o) if kid.tag in order]
        ranks = [rank for _, rank in known]
        if ranks != sorted(ranks):
            raise self.conflict(o)
        rank = order.get(new.tag, len(order))  # a later version's own property comes last
        return max((index + 1 for index, other in known if other <= rank), default=0)

    def file_place(self, o: etree._Element, kids_0: list, o_of: dict, exact: set,
                   previous: int | None, following: int | None) -> int:
        """Where in *o* a file-mode insert between n0's children *previous* and *following* goes
        (None for the start or end of the list), or SpliceConflict when o does not say."""
        before = o_of[previous] if previous is not None and previous in exact else None
        after = o_of[following] if following is not None and following in exact else None
        if self.fmt == "opc" and etree.QName(o).localname not in _FREE_LISTS:
            # The schema fixes the order of o's children: a look the file has gained there since (a
            # second fill, or a line where a fill goes) is no place to put another beside.
            left = None if previous is None else o_of.get(previous)
            right = None if following is None else o_of.get(following)
            if (len(o) if right is None else o.index(right)) != (0 if left is None else o.index(left) + 1):
                raise self.conflict(o)
        if previous is None and following is None:
            if len(o):
                raise self.conflict(o)
            return 0
        if previous is None:  # the start: only n0's first child, unchanged, gives the place
            if after is None:
                raise self.conflict(o_of.get(following, kids_0[following]))
            return o.index(after)
        if before is not None and after is not None and o.index(after) != o.index(before) + 1:
            raise self.conflict(before)  # something new between them since: which side is unknown
        if before is not None:
            return o.index(before) + 1
        if after is not None:
            return o.index(after)
        raise self.conflict(o_of.get(previous, kids_0[previous]))

    def o_key(self, element: etree._Element) -> bytes:
        """The canonical form of o's element, to align o's children with n0's; o's tree changes as
        the walk writes, so it is not kept."""
        return _row_key(element) if element.tag == _HP_TR else canonical(element, self.fmt)

    def only_counted(self, o: etree._Element, n0: etree._Element) -> bool:
        """Whether *o* is *n0* but for the height of a Hangul table in it (see _uncounted)."""
        return (self.mode == "file" and self.fmt == "hwpx" and o.find(f".//{_HP_TBL}") is not None
                and _uncounted(o) == _uncounted(n0))

    # Paragraphs

    def paragraph(self, o: etree._Element, n0: etree._Element, n1: etree._Element) -> bool:
        """Rebuild *o* from its own items with n0 to n1's change; False when o's items are not n0's
        or nothing could be placed, for the caller to write the paragraph whole."""
        items_o, items_0, items_1 = items(o, self.fmt), items(n0, self.fmt), items(n1, self.fmt)
        if [self.item_match(item) for item in items_o] != [self.item_match(item) for item in items_0]:
            return False
        # Inside a replaced range an item pairs with one of its own tag and look, so a word made bold
        # in the middle of o's text leaves o's element holding the text that kept its look. A Hangul
        # picture of another image is another picture: the first was deleted and the second put in.
        def kind(item: tuple[str | None, etree._Element]) -> tuple:
            image = item[1].find(_HC_IMG) if item[1].tag == _HP_PIC and self.rules is not None else None
            return item[1].tag, item[0], image.get("binaryItemIDRef") if image is not None else None

        pairs = _align([self.item_key(item) for item in items_0], [self.item_key(item) for item in items_1],
                       [kind(item) for item in items_0], [kind(item) for item in items_1])

        def kept(i: int, j: int) -> bool:
            return (self.item_key(items_0[i]) == self.item_key(items_1[j])
                    or (kind(items_0[i]) == kind(items_1[j]) and items_o[i][1].tag == items_0[i][1].tag))

        # The next of o's items that stays where it is, after each pair.
        following: list[etree._Element | None] = [None] * len(pairs)
        upcoming = None
        for index in range(len(pairs) - 1, -1, -1):
            following[index] = upcoming
            i, j = pairs[index]
            if i is not None and j is not None and kept(i, j):
                upcoming = items_o[i][1]

        hook = getattr(self.rules, "within", None)
        if hook is not None:
            hook(o, n0, n1)
        merged = self.merged(o, n0, n1)
        if merged is not None:
            if not self.allowed(o, n0, n1):
                return True
            self.retag(o, *merged)
        wrote = merged is not None
        previous = None  # the item placed last, o's or new, which an insert goes after
        for index, (i, j) in enumerate(pairs):
            if i is not None and j is not None and kept(i, j):
                previous = items_o[i][1]
                if self.item_key(items_0[i]) != self.item_key(items_1[j]):
                    self.stack.append((items_o[i][1], items_0[i][1], items_1[j][1]))
                    wrote = True
                continue
            if i is not None:
                self.remove_item(o, items_o[i][1], items_0[i][1])
                wrote = True
            if j is not None:
                shape, element = items_1[j]
                if self.allowed(None, None, element, where=o):
                    new = self.copied(element)
                    previous = self.place(o, new, shape, element, previous, following[index])
                wrote = True
        if not wrote:
            return False
        self.uncache(o)
        return True

    def remove_item(self, p: etree._Element, item: etree._Element, before: etree._Element) -> None:
        if not self.allowed(item, before, None):
            return
        run = item.getparent()
        self.remove(item)
        if run is not p and run.tag in _RUNS and all(
                not isinstance(kid.tag, str) or kid.tag == _W_RPR for kid in run):
            self.remove(run)

    def run_shape(self, run: etree._Element) -> str:
        """The look of a run, as canon.items gives it to the text it holds."""
        if run.tag == _HP_RUN:
            return run.get("charPrIDRef")
        look = run.find(_W_RPR)
        return "" if look is None else canonical(look, "docx").decode()

    def place(self, p: etree._Element, new: etree._Element, shape: str | None, source: etree._Element,
              previous: etree._Element | None, following: etree._Element | None) -> etree._Element:
        """Put *new*, a copy of n1's item *source* drawn in *shape*, after *previous* and before
        *following* in the paragraph *p*: in the run of either when it has that look (any run for a
        look of None), else in a run of its own, splitting *previous*'s run when *following* is in
        it too. The element placed is returned, for the next insert to go after."""
        def holder(element):
            parent = None if element is None else element.getparent()
            return parent if parent is not None and parent is not p and parent.tag in _RUNS else None

        def top(element):
            return holder(element) if holder(element) is not None else element

        def insert(parent, at, element):
            parent.insert(at, element)
            self.add(element)
            return element

        if new.tag in _RUNS or holder(source) is None:  # a blank run, or a child of the paragraph itself
            if previous is not None:
                if holder(previous) is not None:
                    self.split(p, previous)
                return insert(p, p.index(top(previous)) + 1, new)
            return insert(p, self.paragraph_start(p, following), new)
        before, after = holder(previous), holder(following)
        if before is not None and (shape is None or self.run_shape(before) == shape):
            return insert(before, before.index(previous) + 1, new)
        if after is not None and (shape is None or self.run_shape(after) == shape):
            return insert(after, after.index(following), new)
        run = p.makeelement(source.getparent().tag, dict(source.getparent().attrib))
        look = source.getparent().find(_W_RPR)
        if look is not None:
            run.append(copy.deepcopy(look))
        run.append(new)
        self.collect(run)
        if before is not None:
            self.split(p, previous)
            p.insert(p.index(before) + 1, run)
        elif previous is not None:
            p.insert(p.index(previous) + 1, run)
        else:
            p.insert(self.paragraph_start(p, following), run)
        self.add(run, collect=False)
        return new

    def split(self, p: etree._Element, previous: etree._Element) -> None:
        """Split *previous*'s run in the paragraph *p* after it, when it holds more: what follows
        *previous* goes into a run of the same look."""
        before = previous.getparent()
        rest = list(before)[before.index(previous) + 1:]
        if not rest:
            return
        split = p.makeelement(before.tag, dict(before.attrib))
        look = before.find(_W_RPR)
        if look is not None:
            split.append(copy.deepcopy(look))
        for kid in rest:
            split.append(kid)
        p.insert(p.index(before) + 1, split)
        if self.edit.received_path(before) is not None:
            self.change(before)
        self.add(split, collect=False)

    @staticmethod
    def paragraph_start(p: etree._Element, following: etree._Element | None) -> int:
        """Where an item goes in *p* when none is before it: before *following*'s run (or itself),
        else before the line cache, else at the end."""
        if following is not None:
            parent = following.getparent()
            return p.index(parent if parent is not p else following)
        cache = p.find(_HP_LINESEG)
        return p.index(cache) if cache is not None else len(p)

    # Writing

    def allowed(self, o, n0, n1, where: etree._Element | None = None, at: int | None = None) -> bool:
        """Ask the rules about a write: True to write it here, False when they rewrote it. A refusal
        names the block holding *o*, or *where* (o's element an insert goes into, at index *at*),
        and what the rules say the editor changed there."""
        if self.rules is None:
            return True
        answer = self.rules.decide(o, n0, n1, self.edit.part)
        if answer == "copy":
            return True
        if answer == "rewrite":
            self.rules.rewrite(self.edit, o, n1)
            self.rewritten = True
            if o is not None:
                self.mark("changed", o)
            return False
        raise self.refused(o, n0, n1, where, at)

    def merged(self, o, n0, n1) -> tuple[dict[str, str], set[str]] | None:
        """o's attributes merged three ways and the names taken from n1, or None when nothing
        changes. In file mode an attribute n0 to n1 changes must be o's as in n0."""
        renumbered = {attribute for tag, attribute in self.renumbered if tag is None or tag == o.tag}
        attributes, taken = dict(o.attrib), set()
        for name in dict.fromkeys([*n0.attrib, *n1.attrib]):
            before, after = n0.get(name), n1.get(name)
            if before == after or name in renumbered:
                continue
            if self.mode == "file" and name == "height" and o.tag == _HP_SZ and o.getparent().tag == _HP_TBL:
                since = o.getparent() in self.heights_set
                if not _heights_set(n0.getparent(), n1.getparent()):
                    if since or o.get(name) != before:
                        continue
                elif since:
                    raise self.conflict(o)
            elif self.mode == "file" and o.get(name) != before:
                raise self.conflict(o)
            if after is None:
                attributes.pop(name, None)
            else:
                attributes[name] = after
            taken.add(name)
        return None if attributes == dict(o.attrib) else (attributes, taken)

    def retag(self, o: etree._Element, attributes: dict[str, str], taken: set[str]) -> None:
        for name in [name for name in o.attrib if name not in attributes]:
            del o.attrib[name]
        for name, value in attributes.items():
            o.set(name, value)
        self.edit.retagged(o)
        self.mark("retagged", o)
        self.collect(o, taken)
        self.uncache(o)

    def whole(self, o: etree._Element, n0: etree._Element, n1: etree._Element) -> None:
        """Write *o* as *n1*: its attributes merged three ways, its content copied from n1 with the
        renumbered ids restored from o at equal paths and new ones made unique."""
        if self.mode == "file" and self.o_key(o) != self.key(n0):
            raise self.conflict(o)
        if not self.allowed(o, n0, n1):
            return
        merged = self.merged(o, n0, n1)
        if merged is not None:
            for name in [name for name in o.attrib if name not in merged[0]]:
                del o.attrib[name]
            o.attrib.update(merged[0])
            self.collect(o, merged[1])
        before = _by_path(o)
        old = list(o)
        for kid in old:
            o.remove(kid)
        o.text = n1.text
        for kid in n1:
            o.append(copy.deepcopy(kid))
        self.drop_caches(o)
        for path, element in _by_path(o).items():
            if path:
                self.renumber(element, before.get(path))
        self.unique(o, old)
        hook = getattr(self.rules, "whole", None)
        if hook is not None:
            hook(old, o)
        for path, element in _by_path(o).items():
            if path:
                self.collect(element)
        self.change(o)
        self.uncache(o)

    def copied(self, element: etree._Element, moves: list = ()) -> etree._Element:
        """A copy of n1's *element* to insert: no tail, no line caches, new ids. Each guarded
        element *moves* names (n1's, with the file's and n0's elements it left the paragraph
        before as) takes the file's attributes but those the editor changed, as a paired element
        would: rhwp drops a 누름틀's zorder, which the file's keeps."""
        new = copy.deepcopy(element)
        new.tail = None
        if moves:
            twins = dict(zip(element.iter(), new.iter()))
            for source, mine, before in moves:
                if mine is None or source not in twins:
                    continue
                attributes = dict(mine.attrib)
                for name in dict.fromkeys([*before.attrib, *source.attrib]):
                    if before.get(name) != source.get(name):
                        if source.get(name) is None:
                            attributes.pop(name, None)
                        else:
                            attributes[name] = source.get(name)
                target = twins[source]
                target.attrib.clear()
                target.attrib.update(attributes)
        self.drop_caches(new)
        for kid in new.iter(etree.Element):
            self.renumber(kid, None)
        self.unique(new)
        return new

    def unique(self, new: etree._Element, old: list[etree._Element] = ()) -> None:
        """Give each drawing in *new* (n1's, being written in place of *old*) an id no other element
        of the part has: a Word picture's wp:docPr id, a Hangul object's id and instid. An editor
        numbers them from its own output, which a file the splice wrote before may not match."""
        wanted = self.id_names()
        if not any(test(node) for node in new.iter(etree.Element) for test, _ in wanted):
            return
        counted = self.ids is not None  # then old's were counted, and new's not
        if not counted:
            inside = set(new.iter(etree.Element))
            self.ids = {attribute: Counter(node.get(attribute) for node in self.edit.root.iter(etree.Element)
                                           if node not in inside and test(node) and node.get(attribute) is not None)
                        for test, attribute in wanted}
        for test, attribute in wanted:
            used = self.ids[attribute]
            for gone in old if counted else ():
                used.subtract(node.get(attribute) for node in gone.iter(etree.Element) if test(node))
            for node in new.iter(etree.Element):
                if not test(node) or node.get(attribute) is None:
                    continue
                if used[node.get(attribute)] > 0:
                    numbers = [int(value) for value, count in used.items()
                               if count > 0 and value.isascii() and value.isdigit()]
                    node.set(attribute, str(max(numbers, default=0) + 1))
                used[node.get(attribute)] += 1

    def id_names(self) -> list:
        if self.fmt == "docx":
            return [(lambda node: node.tag == _WP_DOC_PR, "id")]
        if self.fmt == "hwpx":
            return [(lambda node: "zOrder" in node.attrib, "id"), (lambda node: "instid" in node.attrib, "instid")]
        return []

    def moved(self, o, n0, n1) -> None:
        hook = getattr(self.rules, "moved", None)
        if hook is not None:
            hook(o, n0, n1)

    def moving(self, n1: etree._Element) -> list:
        hook = getattr(self.rules, "moving", None)
        return hook(n1) if hook is not None else []

    def drop_caches(self, element: etree._Element) -> None:
        if self.fmt == "hwpx":
            for cache in list(element.iter(_HP_LINESEG)):
                if cache is not element:
                    cache.getparent().remove(cache)

    def names(self, element: etree._Element) -> list[tuple[str | None, str]]:
        return [(tag, attribute) for tag, attribute in self.renumbered if tag is None or tag == element.tag]

    def number(self, value: str | None) -> int | None:
        if value is None:
            return None
        try:
            return int(value, 16 if self.fmt == "docx" else 10)
        except ValueError:
            return None

    def renumber(self, element: etree._Element, received: etree._Element | None) -> None:
        """Give *element* the renumbered ids of *received*, o's element at its path, or new ones."""
        for name in self.names(element):
            attribute = name[1]
            if received is not None and received.tag == element.tag:
                if attribute in received.attrib:
                    element.set(attribute, received.get(attribute))
                else:
                    element.attrib.pop(attribute, None)
            elif attribute in element.attrib:
                element.set(attribute, self.fresh(name))

    def fresh(self, name: tuple[str | None, str]) -> str:
        """An id the part does not use: hwpx the lowest unused positive integer, as PR 3's
        hwpx_patch.Patch.fresh_id; docx the lowest unused below Word's 0x80000000, in 8 hex digits."""
        used = self.used[name]
        value = self.cursor[name]
        while value in used:
            value += 1
        self.cursor[name] = value + 1
        if self.fmt == "docx":
            if value >= _WORD_ID_LIMIT:
                raise ReceivedFileError(say("no paragraph id", part=shown(self.edit.part)))
            used.add(value)
            return f"{value:08X}"
        used.add(value)
        return str(value)

    def collect(self, element: etree._Element, names=None) -> None:
        """Note the references *element* makes, all of them or only the attributes *names*, in a
        subtree written from n1."""
        targets = [element] if names is not None else list(element.iter(etree.Element))
        for target in targets:
            for name, value in target.attrib.items():
                if names is not None and name not in names:
                    continue
                if self.fmt == "hwpx" and name in _HWPX_REFS:
                    self.refs.setdefault(name, set()).add(value)
                elif self.fmt == "docx" and name in _DOCX_REF_ATTRIBUTES:
                    self.refs.setdefault(_DOCX_REF_ATTRIBUTES[name], set()).add(value)
                elif self.fmt == "docx" and name == _W_VAL and target.tag in _DOCX_REF_ELEMENTS:
                    self.refs.setdefault(_DOCX_REF_ELEMENTS[target.tag], set()).add(value)
                elif self.fmt == "docx" and name == _W_ANCHOR and target.tag == _W_HYPERLINK:
                    self.refs.setdefault("w:anchor", set()).add(value)

    def uncache(self, node: etree._Element) -> None:
        """Drop the Hangul line cache of the paragraph holding *node*. The paragraph holding a table
        drops its own as well when a cell changes, since the walk reaches the cell through that
        paragraph's items (PR 3's hwpx_patch.Patch.uncache drops both too)."""
        if self.fmt != "hwpx":
            return
        p = node
        while p is not None and p.tag != _HP_P:
            p = p.getparent()
        if p is not None:
            for cache in [kid for kid in p if kid.tag == _HP_LINESEG]:
                self.remove(cache)

    def add(self, element: etree._Element, collect: bool = True) -> None:
        self.edit.added(element)
        self.mark("added", element)
        if collect:
            self.collect(element)

    def change(self, element: etree._Element) -> None:
        self.edit.changed(element)
        self.mark("changed", element)

    def remove(self, element: etree._Element) -> None:
        parent = element.getparent()
        self.placed.append(("removed", element, self.edit.received_path(element)))
        self.edit.remove(element)
        self.written[parent] = None

    def path(self, element: etree._Element) -> tuple[int, ...]:
        """*element*'s path in the edited tree, each parent's children indexed once for all calls
        (the tree no longer changes when paths are asked for)."""
        steps, node = [], element
        while (parent := node.getparent()) is not None:
            if parent not in self.indexes:
                self.indexes[parent] = {kid: index for index, kid in enumerate(element_children(parent))}
            steps.append(self.indexes[parent][node])
            node = parent
        return tuple(reversed(steps))

    def attached(self, element: etree._Element) -> bool:
        return element.getroottree().getroot() is self.edit.root

    def mark(self, kind: str, element: etree._Element) -> None:
        self.placed.append((kind, element, None))
        self.written[element] = None

    # Naming

    def ref(self, node: etree._Element, index: int) -> str:
        """The ref of the top-level block *node*, the *index*th of its part: t<i> for a table
        (a Hangul paragraph holding one), b<i> otherwise, after the part's name outside the
        main part."""
        table = node.tag == _W_TBL or (node.tag == _HP_P and any(
            kid.tag == _HP_TBL for run in node if run.tag == _HP_RUN for kid in run))
        ref = f"{'t' if table else 'b'}{index}"
        return ref if self.edit.part in _MAIN_PARTS else f"{shown(self.edit.part)} {ref}"

    def block(self, element: etree._Element) -> tuple[str, str]:
        """The ref of the top-level block holding *element* and that block's text, as the file
        had them before the save (a block the save added: as it is now)."""
        root = element.getroottree().getroot()
        body = root.find(_W_BODY) if root.tag == _W_DOCUMENT else root
        node = element
        while node is not None and node.getparent() is not body:
            node = node.getparent()
        if node is None or body is None:
            return shown(self.edit.part), block_text(element)
        if node in self.blocks:
            return self.blocks[node]
        return self.ref(node, element_children(body).index(node)), block_text(node)

    def named(self, element: etree._Element) -> str:
        ref, text = self.block(element)
        return say("block", ref=ref, text=shown(text[:40]))

    def refused(self, o, n0, n1, where: etree._Element | None, at: int | None) -> ReceivedFileError:
        """The refusal of a write the rules refused: it names the block holding *o*, or holding
        *where* (o's element an insert goes into); an insert at the top of a part names the
        block it goes after (before, at the start), which the owner can find."""
        what = self.rules.what(o, n0, n1)
        if o is None and where is not None and where is self.body and at is not None:
            kids = [kid for kid in list(where)[:at] if isinstance(kid.tag, str)]
            if kids:
                return ReceivedFileError(say("added after", where=self.named(kids[-1]), what=what))
            later = [kid for kid in list(where)[at:] if isinstance(kid.tag, str)]
            if later:
                return ReceivedFileError(say("added before", where=self.named(later[0]), what=what))
            return ReceivedFileError(say("added to part", where=shown(self.edit.part), what=what))
        return ReceivedFileError(say("changed", where=self.named(o if o is not None else where if where is not None
                                                                 else self.edit.root), what=what))

    def conflict(self, element: etree._Element) -> SpliceConflict:
        return SpliceConflict(*self.block(element))

    def placed_list(self) -> list[Placed]:
        out: dict[tuple, Placed] = {}
        for kind, element, received in self.placed:
            if kind == "removed":
                path = received
            elif self.attached(element):
                path = self.path(element)
            else:
                continue
            if path is not None:
                placed = Placed(kind, path, element.tag, _text(element)[:40])
                out.setdefault((kind, path), placed)
        return sorted(out.values(), key=lambda placed: (placed.path, placed.kind))

    # The received bytes

    @staticmethod
    def inside_paragraph(element: etree._Element) -> bool:
        return element.tag != _W_P and next(element.iterancestors(_W_P), None) is not None

    def with_received_bytes(self, data: bytes, pristine: bytes) -> bytes:
        """*data* with each written element that a reader cannot tell from the received element at
        the same path, climbing to its outermost such ancestor, taking the received bytes."""
        received_root = parse_xml(pristine, self.edit.part)
        received = _by_path(received_root)
        paths = {element: path for path, element in received.items()}
        numbered = Counter(p.get(_PARA_ID) for p in received_root.iter(_W_P))
        paragraphs = {p.get(_PARA_ID): p for p in received_root.iter(_W_P) if numbered[p.get(_PARA_ID)] == 1}
        verdicts: dict[tuple[etree._Element, etree._Element], bool] = {}
        received_keys: dict[etree._Element, bytes] = {}

        def unchanged(element: etree._Element, other: etree._Element | None) -> bool:
            if other is None or other.tag != element.tag:
                return False
            if (element, other) not in verdicts:
                if other not in received_keys:
                    received_keys[other] = settled(other, self.fmt)
                verdicts[element, other] = settled(element, self.fmt) == received_keys[other]
            return verdicts[element, other]

        chosen: dict[tuple[int, ...], tuple[int, ...]] = {}  # the path written to the received path
        for element in self.written:
            if not self.attached(element):
                continue
            best = None
            other = received.get(self.path(element))
            while True:
                if element.tag == _W_P and element.get(_PARA_ID) is not None:
                    other = paragraphs.get(element.get(_PARA_ID), other)
                if not unchanged(element, other):
                    # A run whose text a proposal cut is not the received one, the paragraph is.
                    if best is not None or not self.inside_paragraph(element):
                        break
                else:
                    best = (self.path(element), paths[other])
                element = element.getparent()
                if element is None:
                    break
                other = other.getparent() if other is not None else None
            if best is not None:
                chosen[best[0]] = best[1]
        chosen = {path: source for path, source in chosen.items()
                  if not any(path[:depth] in chosen for depth in range(len(path)))}
        if not chosen:
            return data
        if () in chosen:
            out = pristine
        else:
            written_spans, received_spans = element_spans(data, set(chosen)), element_spans(pristine, set(chosen.values()))
            pieces, cursor = [], 0
            for path in sorted(chosen, key=lambda path: written_spans[path].start):
                span, source = written_spans[path], received_spans[chosen[path]]
                pieces += [data[cursor:span.start], pristine[source.start:source.end]]
                cursor = span.end
            out = b"".join(pieces + [data[cursor:]])
        try:
            if settled(parse_xml(out, self.edit.part), self.fmt) == settled(self.edit.root, self.fmt):
                return out
        except ReceivedFileError:
            pass
        return data
