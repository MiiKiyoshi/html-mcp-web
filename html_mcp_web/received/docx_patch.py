"""An agent's edits written back into a received Word file, each at the smallest element.

patch_docx walks the content and the imported HTML as compare does and checks that it finds the
changes the diff reports. Every address is resolved to its element in its part's PartEdit tree
before anything moves; then new paragraphs and rows go in, changed paragraphs get their runs,
fields their values, and deletions come last.

In a changed paragraph the w:pPr, every locked item and field, and every run group whose span
the agent left as imported stay in the tree untouched, so their bytes are kept. Only runs whose
text or look changed are removed and written again: one w:r per stretch of one look, its w:rPr
a copy of a received run's with only the marks that differ set. Text new to that run (typed
beside it, or in a new paragraph) keeps of the copy only the format the page does not draw and
that changes nothing the text says (_TYPED_KEEPS). A new paragraph or row is built from the
received one it is cloned from, its mark stripped the same way. What cannot be written back
safely raises ReceivedFileError naming the block, and nothing is returned.
"""
from __future__ import annotations

import copy
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING

from html_mcp_web.document.writing import clean
from html_mcp_web.received.address import element_children, parse_address
from html_mcp_web.received.diff import Diff, increasing, paragraph_source
from html_mcp_web.received.docx_import import (
    HIGHLIGHTS, W, W14, Styles, field_char, marks_of, prompting_or_bound, rpr_key)
from html_mcp_web.received.importing import ATTRIBUTE_CONTROL
from html_mcp_web.received.labels import docx_labels
from html_mcp_web.received.markup import (
    Content, Field, Locked, Marks, Para, Piece, Row, Tab, TableBlock, Text, block_text, frame, label)
from html_mcp_web.received.package import Package, ReceivedFileError, shown
from html_mcp_web.received.splice import PartEdit

if TYPE_CHECKING:
    from lxml import etree

#: The order of w:rPr's children (ECMA-376 CT_RPr); w:rPrChange comes last.
RPR_ORDER = ("rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow",
             "emboss", "imprint", "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing", "w", "kern",
             "position", "sz", "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign", "rtl", "cs",
             "em", "lang", "eastAsianLayout", "specVanish", "oMath")
_RANK = {name: rank for rank, name in enumerate(RPR_ORDER)}
#: w:pPr children that come after w:numPr (ECMA-376 CT_PPr).
_AFTER_NUMBERING = {"suppressLineNumbers", "pBdr", "shd", "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap",
                    "overflowPunct", "topLinePunct", "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd",
                    "snapToGrid", "spacing", "ind", "contextualSpacing", "mirrorIndents", "suppressOverlap", "jc",
                    "textDirection", "textAlignment", "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr",
                    "sectPr", "pPrChange"}
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_IDS = (f"{{{W14}}}paraId", f"{{{W14}}}textId")
#: Tracked changes a copied w:pPr, w:rPr or w:trPr would claim for the new block.
_TRACKED = ("ins", "del", "moveFrom", "moveTo")
_BLOCKS = {f"{{{W}}}{name}" for name in ("p", "tbl", "sdt", "customXml", "altChunk")}
_CONTAINERS = {f"{{{W}}}{name}" for name in ("body", "tc", "hdr", "ftr", "tbl")}
_SCRIPT = {"super": "superscript", "sub": "subscript", None: "baseline"}
#: What text new to a run, or a new paragraph's mark, keeps of the w:rPr it is copied from: the
#: format the page does not draw and that changes nothing the text says (face, size class,
#: language, glyph width and spacing). Strike, highlight, shading, caps, hiding, effects, a
#: baseline move (w:position), East Asian layout and a character style (whose face is kept) are
#: left out; set_marks writes what the page draws.
_TYPED_KEEPS = {"rFonts", "spacing", "w", "kern", "sz", "szCs", "rtl", "cs", "lang"}
#: What a field's fill keeps of its old value's w:rPr: as typed text, the marks the page does not
#: draw on a field but the form was set in (bold, italic, underline, colour, script), and the
#: w:noProof Word sets on a form field's result.
_FILL_KEEPS = _TYPED_KEEPS | {"b", "bCs", "i", "iCs", "u", "color", "vertAlign", "noProof"}
_FONT_SLOTS = ("ascii", "hAnsi", "eastAsia", "cs")
_DATE_PARTS = {"yyyy": ("y", r"\d{4}"), "MM": ("m", r"\d{2}"), "M": ("m", r"\d{1,2}"), "dd": ("d", r"\d{2}"),
               "d": ("d", r"\d{1,2}")}


def _q(name: str) -> str:
    return f"{{{W}}}{name}"


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _next_element(element):
    """The next sibling that is an element: a new one goes before it, never before a comment."""
    sibling = element.getnext()
    while sibling is not None and not isinstance(sibling.tag, str):
        sibling = sibling.getnext()
    return sibling


def _ends_in_paragraph(holder) -> bool:
    """Whether the cell, header or footer's last block is a w:p, looking into content controls
    and custom XML at its end."""
    node = holder
    while True:
        if node.tag == _q("sdt"):
            node = node.find(_q("sdtContent"))
            if node is None:
                return False
        blocks = [child for child in element_children(node) if child.tag in _BLOCKS]
        if not blocks:
            return False
        node = blocks[-1]
        if node.tag == _q("p"):
            return True
        if node.tag not in (_q("sdt"), _q("customXml")):
            return False


def _typed(properties, keeps: set[str] = _TYPED_KEEPS) -> None:
    """Keep in a copied w:rPr only what *keeps* names."""
    for child in list(properties):
        if not (isinstance(child.tag, str) and child.tag.startswith(f"{{{W}}}") and _local(child.tag) in keeps):
            properties.remove(child)


def _typed_alike(run) -> bool:
    """Whether text typed beside *run* would keep all of its w:rPr (_typed takes nothing out)."""
    properties = run.find(_q("rPr")) if run is not None else None
    return properties is None or all(isinstance(child.tag, str) and child.tag.startswith(f"{{{W}}}")
                                     and _local(child.tag) in _TYPED_KEEPS for child in properties)


def _detached(element):
    """A deep copy of a received element, without the text after it."""
    found = copy.deepcopy(element)
    found.tail = None
    return found


def _mismatch(src: str) -> ReceivedFileError:
    return ReceivedFileError(f"the record of the import does not match the received file at {shown(src)}; import the "
                             "file again")


def _full_date(value: str, pattern: str) -> str | None:
    """The date *value* shows in the control's format (yyyy, M or MM, d or dd and literal text) as
    w:fullDate writes it, or None when the format or the value is anything else."""
    regex, used, at = [], set(), 0
    while at < len(pattern):
        char = pattern[at]
        if char == "'":
            end = pattern.find("'", at + 1)
            if end < 0:
                return None
            regex.append(re.escape(pattern[at + 1:end]))
            at = end + 1
        elif char.isascii() and char.isalpha():
            end = at
            while end < len(pattern) and pattern[end] == char:
                end += 1
            part = _DATE_PARTS.get(pattern[at:end])
            if part is None or part[0] in used:
                return None
            used.add(part[0])
            regex.append(f"(?P<{part[0]}>{part[1]})")
            at = end
        else:
            regex.append(re.escape(char))
            at += 1
    match = re.fullmatch("".join(regex), value)
    if match is None or used != {"y", "m", "d"}:
        return None
    try:
        return date(int(match["y"]), int(match["m"]), int(match["d"])).isoformat() + "T00:00:00Z"
    except ValueError:
        return None


def _control_box(sdt: etree._Element) -> tuple[etree._Element, etree._Element] | None:
    """The w14:checkbox of the content control *sdt* and the one run its content draws the box
    in, or None when it is not a check box html-mcp can write."""
    properties, content = sdt.find(_q("sdtPr")), sdt.find(_q("sdtContent"))
    box = properties.find(f"{{{W14}}}checkbox") if properties is not None else None
    runs = [child for child in element_children(content) if child.tag == _q("r")] if content is not None else []
    return (box, runs[0]) if box is not None and len(runs) == 1 else None


def write_docx_checkbox(edit: PartEdit, box: etree._Element, checked: bool) -> None:
    """The check box *box* set to *checked* in the file's own form, written into *edit* at once.

    *box* is the w:sdt of a content control: its w14:checked is set (added first in w14:checkbox
    when missing) and its run shows the glyph its w14:checkedState or w14:uncheckedState names in
    one w:t. Or *box* is the w:checkBox of a legacy form field: its w:checked is set, or added after
    w:default (else w:size or w:sizeAuto) as CT_FFCheckBox orders it."""
    value = "1" if checked else "0"
    if box.tag == _q("checkBox"):
        found = box.find(_q("checked"))
        if found is not None:
            found.set(_q("val"), value)
            edit.retagged(found)
            return
        after = next((box.find(_q(name)) for name in ("default", "sizeAuto", "size") if box.find(_q(name)) is not None),
                     None)
        before = _next_element(after) if after is not None else next(iter(element_children(box)), None)
        new = box.makeelement(_q("checked"), {_q("val"): value})
        if before is None:
            box.append(new)
        else:
            before.addprevious(new)
        edit.added(new)
        return
    found = _control_box(box) if box.tag == _q("sdt") else None
    if found is None:
        raise ReceivedFileError(f"{shown(edit.part)}: a check box html-mcp cannot write (not a w14:checkbox content "
                                "control holding one run, nor a legacy w:checkBox); nothing was saved")
    control, run = found
    state = control.find(f"{{{W14}}}{'checkedState' if checked else 'uncheckedState'}")
    try:
        glyph = chr(int(state.get(f"{{{W14}}}val", ""), 16)) if state is not None else ""
    except (ValueError, OverflowError):
        glyph = ""
    glyph = clean(glyph) or ("☒" if checked else "☐")
    texts = [child for child in element_children(run) if child.tag != _q("rPr")]
    flag = control.find(f"{{{W14}}}checked")
    if flag is None:
        flag = control.makeelement(f"{{{W14}}}checked", {f"{{{W14}}}val": value})
        first = next(iter(element_children(control)), None)
        if first is None:
            control.append(flag)
        else:
            first.addprevious(flag)
        edit.added(flag)
    else:
        flag.set(f"{{{W14}}}val", value)
        edit.retagged(flag)
    if len(texts) == 1 and texts[0].tag == _q("t"):
        texts[0].text = glyph
        edit.changed(texts[0])
        return
    new = run.makeelement(_q("t"), {})
    new.text = glyph
    run.append(new)
    edit.added(new)
    for text in texts:
        edit.remove(text)


@dataclass
class _Slot:
    """A received run group (run is its address), locked item or field of a paragraph: its
    elements, and for a run group the pieces the import showed."""

    elements: list
    run: str | None = None
    pieces: list[Piece] = field(default_factory=list)


def patch_docx(package: Package, content: Content, imported: Content, diff: Diff) -> dict[str, bytes]:
    """The parts the edits reach, by name, as their new bytes. *diff* is compare's for
    *content* against *imported* and holds no errors."""
    return Patch(package).plan(content, imported, diff).write()


class Patch:
    """plan() reads the content models and resolves every address; write() edits the parts and
    returns them, so a caller can let the models go in between."""

    def __init__(self, package: Package) -> None:
        self.package = package
        self.main = package.main
        self.edits: dict[str, PartEdit] = {}
        self.kids: dict[object, list] = {}
        styles = None
        for kind, target, external in package.relationships(self.main).values():
            if kind.endswith("/styles") and not external and target in package.names:
                styles = package.xml(target)
                break
        self.styles = Styles(styles)
        self.labels = None
        # What the walk finds, as the diff writes its changes, to check the two agree.
        self.events: list[tuple] = []
        self.inserts: list = []
        self.rewrites: list = []
        self.fills: list = []
        self.removals: list[tuple[PartEdit, object]] = []
        # Each cell, header or footer a deletion reaches: whether it was received ending in a
        # paragraph and the message naming the last paragraph deleted from it.
        self.ends: dict[object, tuple[object, str]] = {}
        self.fields: dict[str, tuple[Para, Field]] = {}
        # Each received paragraph's slots by its address, resolved once.
        self.found: dict[str, tuple] = {}
        self.rows_at: dict[int, tuple] = {}
        # Each block's refusal, raised together once the walk is done.
        self.refusals: list[str] = []
        # The address of each received run a new run may copy its w:rPr from, and its breaks.
        self.run_names: dict[object, str] = {}
        self.breaks: dict[str, list] = {}

    # Resolving addresses, all before any element moves.

    def edit(self, part: str) -> PartEdit:
        if part not in self.edits:
            if part not in self.package.names:
                raise _mismatch(part)
            self.edits[part] = PartEdit(self.package.read(part), part)
        return self.edits[part]

    def children(self, element) -> list:
        if element not in self.kids:
            self.kids[element] = element_children(element)
        return self.kids[element]

    def resolve(self, src: str) -> tuple[PartEdit, object]:
        address = parse_address(src, self.main)
        edit = self.edit(address.part)
        element = edit.root
        for index in address.path:
            children = self.children(element)
            if not 0 <= index < len(children):
                raise _mismatch(src)
            element = children[index]
        return edit, element

    def element(self, src: str, tag: str) -> tuple[PartEdit, object]:
        edit, element = self.resolve(src)
        if element.tag != _q(tag):
            raise _mismatch(src)
        return edit, element

    def elements(self, src: str, parent) -> list:
        """The element or sibling range *src* names, which must be children of *parent*."""
        address = parse_address(src, self.main)
        _, first = self.resolve(src)
        if not address.path or first.getparent() is not parent:
            raise _mismatch(src)
        siblings = self.children(parent)
        last = address.path[-1] if address.last is None else address.last
        if last >= len(siblings):
            raise _mismatch(src)
        return siblings[address.path[-1]:last + 1]

    def container(self, key: str | None):
        """The element of the story, cell or table *key* names; the body for None."""
        if key is not None:
            return self.resolve(key)
        edit = self.edit(self.main)
        body = next((child for child in self.children(edit.root) if child.tag == _q("body")), None)
        if body is None:
            raise _mismatch("the body")
        return edit, body

    # The walk, as compare's.

    def plan(self, content: Content, imported: Content, diff: Diff) -> Patch:
        self.headings = diff.headings
        for story in (imported.header, imported.body, imported.footer):
            if story is not None:
                self.index(story.blocks)
        for story, received in ((content.header, imported.header), (content.body, imported.body),
                                (content.footer, imported.footer)):
            if story is not None and received is not None:
                self.blocks(story.blocks, received.blocks, received.src)
        for change in diff.changes:
            if change.what in ("field", "checkbox"):
                self.events.append((change.kind, change.what, change.src, None, change.text, None))
                self.attempt(self.fill, change.src,
                             change.text == "checked" if change.what == "checkbox" else change.text)
        if self.refusals:
            raise ReceivedFileError("\n".join(self.refusals))
        theirs = Counter((c.kind, c.what, c.src, c.anchor, c.text, c.container) for c in diff.changes)
        if Counter(self.events) != theirs:
            raise ReceivedFileError("the export and the comparison found different changes; nothing was written")
        self.fields.clear()
        self.found.clear()
        self.rows_at.clear()
        return self

    def write(self) -> dict[str, bytes]:
        for step in (*self.inserts, *self.rewrites, *self.fills):
            step()
        for edit, element in self.removals:
            edit.remove(element)
        refusals = [message for holder, (received_end, message) in self.ends.items()
                    if received_end and not _ends_in_paragraph(holder)]
        if refusals:
            raise ReceivedFileError("\n".join(refusals))
        out = {}
        for part, edit in self.edits.items():
            data = edit.to_bytes()
            if data != edit.data:
                out[part] = data
        return out

    def attempt(self, step, *arguments) -> None:
        """Run one block's step; a refusal is kept, so the export names every block it refuses."""
        try:
            step(*arguments)
        except ReceivedFileError as error:
            self.refusals.append(str(error))

    def index(self, blocks) -> None:
        for block in blocks:
            if isinstance(block, Para):
                for item in block.items:
                    if isinstance(item, Field):
                        self.fields[item.src] = (block, item)
            elif isinstance(block, TableBlock):
                for row in block.rows:
                    for cell in row.cells:
                        self.index(cell.blocks)

    def blocks(self, blocks: list, received: list, key: str | None, table: TableBlock | None = None) -> None:
        """One container's blocks (a table's rows when *table*) against the received ones."""
        index = {block.src: n for n, block in enumerate(received)}
        positions = [(pos, index[block.src]) for pos, block in enumerate(blocks)
                     if block.src in index and type(block) is type(received[index[block.src]])]
        kept = increasing(positions)
        received_at = {pos: n for pos, n in positions if pos in kept}
        kept_indices = set(received_at.values())
        anchor, rows, following = None, 0, None
        for pos, block in enumerate(blocks):
            if pos in received_at:
                anchor = received[received_at[pos]].src
                after = received_at[pos] + 1
                following = received[after].src if after < len(received) else None
                self.attempt(self.pair, block, received[received_at[pos]], key)
                rows += 1
                continue
            copied = received[index[block.src]] if block.src in index else None
            source = copied or (self.source(pos, blocks, received_at, received, Row) if table is not None
                                else paragraph_source(pos, blocks, received_at, received, self.headings)[0])
            if source is None:
                self.refusals.append(str(_mismatch(key or "the body")))
            elif table is not None:
                self.attempt(self.add_row, block, source, anchor, key, received)
                rows += 1
            else:
                self.attempt(self.add_paragraph, block, source, anchor, key, following)
        for n, gone in enumerate(received):
            if n not in kept_indices:
                self.attempt(self.delete, gone, key, received, n)
        if table is not None and not rows:
            self.refusals.append(f"{label('table', table.src, block_text(table))}: its last row cannot be deleted; "
                                 "delete the table instead")

    @staticmethod
    def source(pos: int, blocks: list, received_at: dict[int, int], received: list, kind: type):
        for step in (range(pos - 1, -1, -1), range(pos + 1, len(blocks))):
            for at in step:
                if at in received_at and isinstance(received[received_at[at]], kind):
                    return received[received_at[at]]
        return None

    def pair(self, block, received, key: str | None) -> None:
        if isinstance(block, Para):
            if frame(block) != frame(received):
                self.events.append(("changed", "paragraph", received.src, None, block.text, key))
                self.rewrite(block, received)
        elif isinstance(block, TableBlock):
            self.blocks(block.rows, received.rows, received.src, table=received)
        elif isinstance(block, Row):
            for cell, received_cell in zip(block.cells, received.cells):
                self.blocks(cell.blocks, received_cell.blocks, received_cell.src)

    # Runs.

    def slots(self, para: Para, element) -> tuple[list[_Slot], dict[str, _Slot], dict[str, _Slot]]:
        """The received paragraph's run groups, locked items and fields in order, with the run
        groups by address and the others by address."""
        if para.src in self.found:
            return self.found[para.src]
        slots: list[_Slot] = []
        runs: dict[str, _Slot] = {}
        items: dict[str, _Slot] = {}
        for item in para.items:
            if isinstance(item, Piece):
                if item.run not in runs:
                    found = self.elements(item.run, element)
                    if any(run.tag != _q("r") for run in found):
                        raise _mismatch(item.run)
                    runs[item.run] = _Slot(found, item.run)
                    slots.append(runs[item.run])
                    self.named(found, item.run)
                runs[item.run].pieces.append(item)
            else:
                items[item.src] = _Slot(self.elements(item.src, element))
                slots.append(items[item.src])
        self.found[para.src] = slots, runs, items
        return slots, runs, items

    def named(self, runs: list, src: str) -> None:
        """Remember a received run group's address by its first run, and its line breaks."""
        self.run_names[runs[0]] = src
        self.breaks[src] = [child for run in runs for child in self.children(run)
                            if child.tag in (_q("br"), _q("cr"))]

    @staticmethod
    def spans(items: list) -> list[tuple]:
        """The content paragraph's items as ("span", run, pieces) for each stretch of pieces of
        one data-run (None outside every run) and ("item", src) for a locked item or field."""
        out: list[tuple] = []
        for item in items:
            if isinstance(item, Piece):
                if out and out[-1][0] == "span" and out[-1][1] == item.run:
                    out[-1][2].append(item)
                else:
                    out.append(("span", item.run, [item]))
            else:
                out.append(("item", item.src))
        return out

    def rewrite(self, block: Para, received: Para) -> None:
        """A changed paragraph: the received run groups its spans keep stay, in received order
        between the locked items and fields, which never move; every other run is new."""
        edit, paragraph = self.element(received.src, "p")
        where = label("paragraph", received.src, received.text)
        slots, runs, items = self.slots(received, paragraph)
        order = {id(slot): n for n, slot in enumerate(slots)}
        entries = self.spans(block.items)
        # A run the import showed as an empty span, which the reader drops: text the agent typed
        # into it is new, in its look, and the empty run goes.
        empty: list[_Slot] = []
        for entry in entries:
            if entry[0] == "span" and entry[1] is not None and entry[1] not in runs:
                try:
                    found = self.elements(entry[1], paragraph)
                except ReceivedFileError:  # an address the paragraph does not hold: the agent's change
                    found = [paragraph]
                if any(run.tag != _q("r") for run in found) or any(
                        child.tag not in (_q("rPr"), _q("lastRenderedPageBreak")) for run in found
                        for child in self.children(run)):
                    raise ReceivedFileError(f"{where}: run {shown(entry[1])} is not a run of the received paragraph; "
                                            "write its text without data-run")
                runs = {**runs, entry[1]: _Slot(found, entry[1])}
                empty.append(runs[entry[1]])
                self.named(found, entry[1])
        # The received place of the next locked item or field after each entry.
        posts, after = [], len(slots)
        for entry in reversed(entries):
            posts.append(after)
            if entry[0] == "item":
                if entry[1] not in items:
                    raise _mismatch(entry[1])
                after = order[id(items[entry[1]])]
        posts.reverse()
        plan: list[tuple] = []
        kept: set[int] = set()
        last = -1
        for entry, post in zip(entries, posts):
            if entry[0] == "item":
                slot = items[entry[1]]
                plan.append(("keep", slot))
                kept.add(id(slot))
                last = order[id(slot)]
                continue
            _, run, pieces = entry
            slot = self.run_slot(runs, run, where)
            # Kept in strictly increasing received order, so a run group is kept once at most.
            if slot is not None and slot.pieces == pieces and last < order[id(slot)] < post:
                plan.append(("keep", slot))
                kept.add(id(slot))
                last = order[id(slot)]
            else:
                plan.append(("new", pieces))
        first = next((slot.elements[0] for slot in slots if slot.run is not None), None)
        written = self.written(plan, runs, first, self.styles.paragraph_style_id(paragraph), where, paragraph)
        # Each new run goes before the first element of the next step kept in place.
        following, before = [None] * len(plan), None
        for at in range(len(plan) - 1, -1, -1):
            following[at] = before
            if plan[at][0] == "keep":
                before = plan[at][1].elements[0]
        placed = [(run, following[at]) for at, run in written]
        gone = [element for slot in [*slots, *empty] if slot.run is not None and id(slot) not in kept
                for element in slot.elements]

        def apply() -> None:
            for run, before in placed:
                if before is None:
                    paragraph.append(run)
                else:
                    before.addprevious(run)
                edit.added(run)
            for element in gone:
                edit.remove(element)

        self.rewrites.append(apply)

    @staticmethod
    def run_slot(runs: dict[str, _Slot], run: str | None, where: str) -> _Slot | None:
        if run is None:
            return None
        if run not in runs:
            raise ReceivedFileError(f"{where}: run {shown(run)} is not a run of the received paragraph; write its text "
                                    "without data-run")
        return runs[run]

    def written(self, plan: list[tuple], runs: dict[str, _Slot], first, style_id: str | None, where: str,
                factory) -> list[tuple[int, object]]:
        """The elements the plan's "new" and "copy" steps write, each with its step's index: a
        copy is the received run group as it is; new pieces become one run per stretch of one
        look and one source run, whose w:rPr new_run takes from the source's: the piece's own
        run, else the nearest received run before it in the paragraph, else after it, else
        *first*."""
        # The pieces in paragraph order: (piece, new, step), a locked item or field as None.
        flat: list[tuple] = []
        for at, step in enumerate(plan):
            if step[0] == "new":
                flat += [(piece, True, at) for piece in step[1]]
            elif step[1].run is None:
                flat.append((None, False, at))
            else:
                flat += [(piece, False, at) for piece in step[1].pieces]
        # The first run of the nearest received run group at or before, and at or after, each piece.
        before: list = [None] * len(flat)
        after: list = [None] * len(flat)
        for order, sources in ((range(len(flat)), before), (range(len(flat) - 1, -1, -1), after)):
            nearest = None
            for k in order:
                piece = flat[k][0]
                if piece is not None and piece.run in runs:
                    nearest = runs[piece.run].elements[0]
                sources[k] = nearest
        out: list[tuple[int, object]] = []
        group: list = []
        # How many line breaks of each received run group the new runs have written.
        counts: dict[str, int] = {}

        def source(k: int):
            return next((found for found in (before[k], after[k]) if found is not None), first)

        def flush() -> None:
            if group:
                out.append((group[0][2], self.new_run([piece for piece, _, _ in group], group[0][1], style_id,
                                                      where, factory, counts)))
                group.clear()

        for k, (piece, new, at) in enumerate(flat):
            if not new:
                flush()
                if plan[at][0] == "copy" and (not out or out[-1][0] != at):
                    out += [(at, _detached(element)) for element in plan[at][1].elements]
                continue
            run = source(k)
            # A run holds one look and one source. Its own text and typed text share it only when
            # its w:rPr holds nothing typed text may not take (a revision, caps, a border...):
            # new_run tells a run's own text from typed text by its first piece's run.
            if group and (group[-1][0].marks != piece.marks or group[-1][1] is not run
                          or (group[-1][0].run != piece.run and not _typed_alike(run))):
                flush()
            group.append((piece, run, at))
        flush()
        return out

    def new_run(self, pieces: list[Piece], source, style_id: str | None, where: str, factory, counts: dict[str, int]):
        """One w:r of *pieces*, all of one look, its w:rPr a copy of *source*'s (none for None),
        only its _TYPED_KEEPS when the text is not *source*'s own, with each mark that differs
        from what that copy shows set, and any hiding its paragraph style gives taken off. A line
        break of a received run is written as that run's break in the same place among its
        breaks (w:br with its w:type and w:clear, or w:cr), counted in *counts*. A source whose
        w:rPr is another author's tracked format change (w:rPrChange) is copied only when no
        mark changes; text that is not the source's own drops the revision."""
        attributes = {} if source is None else {
            name: value for name, value in source.attrib.items() if not _local(name).startswith("rsid")}
        run = factory.makeelement(_q("r"), attributes)
        properties = source.find(_q("rPr")) if source is not None else None
        own = source is not None and self.run_names.get(source) == pieces[0].run
        if properties is not None:
            properties = _detached(properties)
            if not own:  # text new to this run takes only its undrawn, unmeaning format (no revision)
                self.typed(properties)
            if len(properties) or own:
                run.append(properties)
            else:
                properties = None
        values = self.styles.run_values(style_id, run, rpr_key(run))
        have = marks_of(values)
        want = pieces[0].marks
        if own and have != want and properties is not None and properties.find(_q("rPrChange")) is not None:
            raise ReceivedFileError(f"{where}: run {shown(self.run_names.get(source, '?'))}: its look cannot change: "
                                    "its formatting is another author's tracked change (w:rPrChange); accept or reject "
                                    "it in Word first")
        self.set_marks(run, have, want, where, values)
        self.unhide(run, style_id)
        for piece in pieces:
            item = piece.item
            if isinstance(item, Text):
                for at, part in enumerate(item.text.split("\t")):
                    if at:
                        run.append(run.makeelement(_q("tab"), {}))
                    if part:
                        text = run.makeelement(_q("t"), {_XML_SPACE: "preserve"})
                        text.text = clean(part)
                        run.append(text)
            elif isinstance(item, Tab):
                run.append(run.makeelement(_q("tab"), {}))
            else:
                received = self.breaks.get(piece.run or "", [])
                at = counts.get(piece.run or "", 0)
                counts[piece.run or ""] = at + 1
                like = received[min(at, len(received) - 1)] if received else None
                run.append(run.makeelement(like.tag, dict(like.attrib)) if like is not None
                           else run.makeelement(_q("br"), {}))
        if self.styles.run_marks(style_id, run, rpr_key(run)) != want:
            text = "".join(piece.item.text for piece in pieces if isinstance(piece.item, Text))
            raise ReceivedFileError(f'{where}: "{shown(text[:40], 200)}" cannot be written back in its look '
                                    f'("{want.css()}"); give it a look a Word run can hold')
        return run

    def typed(self, properties, keeps: set[str] = _TYPED_KEEPS) -> None:
        """Keep in a copied w:rPr only *keeps*, with the face its character style gave it (the
        style goes) under the w:rFonts it sets itself."""
        style = properties.find(_q("rStyle"))
        fonts: dict = {}
        if style is not None and style.get(_q("val")):
            for found in self.styles.chain("character", style.get(_q("val"))):
                face = found.find(f"{_q('rPr')}/{_q('rFonts')}")
                if face is not None:
                    fonts.update(face.attrib)
        _typed(properties, keeps)
        if not fonts:
            return
        face = self.property(properties, "rFonts")
        own = dict(face.attrib)
        for slot in _FONT_SLOTS:  # a slot the run sets, by name or theme, is the run's
            if _q(slot) in own or _q(f"{slot}Theme") in own:
                fonts.pop(_q(slot), None)
                fonts.pop(_q(f"{slot}Theme"), None)
        face.attrib.clear()
        face.attrib.update({**fonts, **own})

    def unhide(self, holder, style_id: str | None) -> None:
        """Turn off the hiding *holder* (a new run, or a new paragraph's w:pPr for its mark) would
        take from its paragraph's style."""
        values = self.styles.run_values(style_id, holder, rpr_key(holder))
        if not values["vanish"] and not values["specVanish"]:
            return
        properties = holder.find(_q("rPr"))
        if properties is None:
            properties = holder.makeelement(_q("rPr"), {})
            if holder.tag == _q("r"):
                holder.insert(0, properties)
            else:
                holder.append(properties)  # w:sectPr and w:pPrChange, which follow it, are gone
        for name in ("vanish", "specVanish"):
            if values[name]:
                self.toggle(properties, name, False)

    def set_marks(self, run, have: Marks, want: Marks, where: str, values: dict) -> None:
        """Set on *run* each mark of *want* that differs from *have*; *values* are what the run
        resolves to, to take off a strike or ground wherever it comes from."""
        def properties():
            found = run.find(_q("rPr"))
            if found is None:
                found = run.makeelement(_q("rPr"), {})
                run.insert(0, found)
            return found

        if have.bold != want.bold:
            self.toggle(properties(), "b", want.bold)
        if have.italic != want.italic:
            self.toggle(properties(), "i", want.italic)
        if have.underline != want.underline:
            self.set_value(properties(), "u", "single" if want.underline else "none")
        if have.color != want.color:
            # A colour taken off is Word's automatic one, not black.
            value = "auto" if want.color == "000000" else want.color
            color = self.set_value(properties(), "color", value)
            color.attrib.clear()  # a theme colour would win over the value
            color.set(_q("val"), value)
        if have.size != want.size:
            half = want.size * 2
            if half != int(half) or not 1 <= half <= 3276:
                raise ReceivedFileError(f"{where}: font-size {_number(want.size)}pt cannot be written back; Word sizes "
                                        "are whole or half points from 0.5 to 1638")
            self.set_value(properties(), "sz", str(int(half)))
            twin = properties().find(_q("szCs"))
            if twin is not None:
                twin.set(_q("val"), str(int(half)))
        if have.script != want.script:
            self.set_value(properties(), "vertAlign", _SCRIPT[want.script])
        if have.strike != want.strike:
            for name in ("strike",) if want.strike else ("strike", "dstrike"):
                if want.strike or values[name]:
                    self.toggle(properties(), name, want.strike)
        if have.highlight != want.highlight:
            # w:highlight, which wins over w:shd, holds Word's sixteen colours; any other is a fill.
            named = next((name for name, rgb in HIGHLIGHTS.items() if rgb == want.highlight), None)
            if named is not None:
                self.set_value(properties(), "highlight", named)
            else:
                if values["highlight"] is not None:
                    self.set_value(properties(), "highlight", "none")
                if want.highlight is not None or values["shading"] is not None:
                    shading = self.property(properties(), "shd")
                    shading.attrib.clear()  # a theme fill would win over the fill
                    shading.set(_q("val"), "clear")
                    shading.set(_q("color"), "auto")
                    shading.set(_q("fill"), want.highlight or "auto")

    @staticmethod
    def property(properties, name: str):
        """w:rPr's child *name*, added in RPR_ORDER when there is none."""
        found = properties.find(_q(name))
        if found is not None:
            return found
        found = properties.makeelement(_q(name), {})
        rank = _RANK[name]

        def rank_of(child) -> int:
            local = _local(child.tag)
            if child.tag == _q("rPrChange"):
                return len(RPR_ORDER) + 1
            return _RANK.get(local, len(RPR_ORDER)) if child.tag.startswith(f"{{{W}}}") else len(RPR_ORDER)

        later = next((child for child in properties if isinstance(child.tag, str) and rank_of(child) > rank), None)
        if later is None:
            properties.append(found)
        else:
            later.addprevious(found)
        return found

    def toggle(self, properties, name: str, on: bool) -> None:
        found = self.property(properties, name)
        if on:
            found.attrib.pop(_q("val"), None)
        else:
            found.set(_q("val"), "0")

    def set_value(self, properties, name: str, value: str):
        found = self.property(properties, name)
        found.set(_q("val"), value)
        return found

    # New paragraphs and rows.

    def add_paragraph(self, block: Para, source: Para, anchor: str | None, key: str | None,
                      following: str | None = None) -> None:
        self.events.append(("added", "paragraph", source.src, anchor, block.text, key))
        edit, clone = self.element(source.src, "p")
        where = label("paragraph", None, block.text)
        if anchor is not None:
            _, before = self.resolve(anchor)
            if before.tag == _q("p") and self.styles.mark_hidden(before):
                # Word would draw the new paragraph's text on the line of the one before it.
                if following is not None and self.resolve(following)[1].tag == _q("p"):
                    raise ReceivedFileError(f"{where} cannot stand between paragraphs {anchor} and {following}, "
                                            "which Word draws as one (the first one's paragraph mark is hidden); put "
                                            "it after the last of the joined paragraphs")
                raise ReceivedFileError(f"{where} cannot stand after paragraph {anchor}: its paragraph mark is "
                                        f"hidden, so Word would draw the new paragraph on its line; put it before "
                                        f"paragraph {anchor}")
        self.insert(edit, self.new_paragraph(block, source, clone, where), anchor, key, where)

    def new_paragraph(self, block: Para, source: Para, clone, where: str):
        """A paragraph built from *clone*: its attributes but w14:paraId and w14:textId, its
        w:pPr without w:sectPr or tracked changes, and no numbering when *block* shows no label
        and *source* does; its runs from *block*, a span equal to the clone's written as the
        clone's runs."""
        paragraph = clone.makeelement(clone.tag, {name: value for name, value in clone.attrib.items()
                                                  if name not in _IDS})
        properties = clone.find(_q("pPr"))
        if properties is not None:
            properties = _detached(properties)
            for name in ("sectPr", "pPrChange"):
                for found in properties.findall(_q(name)):
                    properties.remove(found)
            mark = properties.find(_q("rPr"))
            if mark is not None:  # the mark takes what typed text takes: no hiding, which joins paragraphs
                self.typed(mark)
                if not len(mark):
                    properties.remove(mark)
            paragraph.append(properties)
            self.unhide(properties, self.styles.paragraph_style_id(paragraph))
        if not block.label and source.label:
            self.unnumber(paragraph)
        _, runs, _ = self.slots(source, clone)
        plan: list[tuple] = []
        used: set[int] = set()
        for entry in self.spans(block.items):
            if entry[0] == "item":
                raise ReceivedFileError(f"{where}: its item {shown(entry[1])} cannot be added")
            _, run, pieces = entry
            slot = self.run_slot(runs, run, where)
            if slot is not None and id(slot) not in used and slot.pieces == pieces:
                plan.append(("copy", slot))
                used.add(id(slot))
            else:
                plan.append(("new", pieces))
        first = next(iter(runs.values())).elements[0] if runs else None
        for _, element in self.written(plan, runs, first, self.styles.paragraph_style_id(paragraph), where, clone):
            paragraph.append(element)
        return paragraph

    def unnumber(self, paragraph) -> None:
        """Drop the paragraph's w:numPr; when its style still numbers it, write numId 0."""
        properties = paragraph.find(_q("pPr"))
        if properties is None:
            return
        for found in properties.findall(_q("numPr")):
            properties.remove(found)
        if self.labels is None:
            self.labels = docx_labels(self.package)
        if self.labels(paragraph) is None:
            return
        numbering = properties.makeelement(_q("numPr"), {})
        numbering.append(numbering.makeelement(_q("numId"), {_q("val"): "0"}))
        later = next((child for child in properties if isinstance(child.tag, str)
                      and child.tag.startswith(f"{{{W}}}") and _local(child.tag) in _AFTER_NUMBERING), None)
        if later is None:
            properties.append(numbering)
        else:
            later.addprevious(numbering)

    def insert(self, edit: PartEdit, new, anchor: str | None, key: str | None, where: str) -> None:
        """Put *new* after the anchor's element, or first in its container."""
        if anchor is None:
            _, holder = self.container(key)
            skip = {_q("tcPr"), _q("tblPr"), _q("tblGrid")}
            parent, before = holder, next((child for child in self.children(holder) if child.tag not in skip), None)
        else:
            _, element = self.resolve(anchor)
            element = self.outside_control(element, anchor, where)
            parent, before = element.getparent(), _next_element(element)

        def apply() -> None:
            if before is None:
                parent.append(new)
            else:
                before.addprevious(new)
            edit.added(new)

        self.inserts.append(apply)

    @staticmethod
    def outside_control(element, anchor: str, where: str):
        """The element to place a new block after: *element*, or the outermost data-bound or
        placeholder control holding it, which Word fills itself, when it holds no later block."""
        outer, node = None, element
        while node.getparent() is not None and node.getparent().tag not in _CONTAINERS:
            node = node.getparent()
            if node.tag == _q("sdt") and prompting_or_bound(node):
                outer = node
        if outer is None:
            return element
        node = element
        while node is not outer:
            later = _next_element(node)
            while later is not None:
                if later.tag in _BLOCKS or later.tag == _q("sdtContent"):
                    raise ReceivedFileError(f"{where} cannot stand after {anchor}: that block is inside a control "
                                            "Word fills itself; put it after the control's last block")
                later = _next_element(later)
            node = node.getparent()
        return outer

    @staticmethod
    def cells(row) -> list:
        """The row's w:tc, through content controls and custom XML around them."""
        found = []
        for child in element_children(row):
            if child.tag == _q("tc"):
                found.append(child)
            elif child.tag == _q("sdt"):
                content = child.find(_q("sdtContent"))
                found += Patch.cells(content) if content is not None else []
            elif child.tag == _q("customXml"):
                found += Patch.cells(child)
        return found

    def places(self, received: list) -> dict[str, int]:
        """Each received row's place in its table, found once per table."""
        if id(received) not in self.rows_at:
            self.rows_at[id(received)] = (received, {found.src: n for n, found in enumerate(received)})
        return self.rows_at[id(received)][1]

    def merges(self, row) -> list[str]:
        out = []
        for cell in self.cells(row):
            merge = cell.find(f"{_q('tcPr')}/{_q('vMerge')}")
            if merge is not None:
                out.append("restart" if merge.get(_q("val")) == "restart" else "continue")
        return out

    def add_row(self, row: Row, source: Row, anchor: str | None, key: str, received: list) -> None:
        self.events.append(("added", "row", source.src, anchor, block_text(row), key))
        where = label("row", None, block_text(row))
        edit, clone = self.element(source.src, "tr")
        if self.merges(clone):
            raise ReceivedFileError(f"{where} cannot be cloned from row {source.src}: a vertical merge crosses that row")
        place = 0 if anchor is None else self.places(received)[anchor] + 1
        if place < len(received) and "continue" in self.merges(self.element(received[place].src, "tr")[1]):
            spot = f"after row {anchor}" if anchor is not None else f"first in table {key}"
            raise ReceivedFileError(f"{where} cannot go {spot}: a vertical merge crosses that place")
        cells = self.cells(clone)
        if len(cells) != len(row.cells):
            raise ReceivedFileError(f"{where} has {len(row.cells)} cells where row {source.src} has {len(cells)}")
        new = clone.makeelement(clone.tag, {name: value for name, value in clone.attrib.items() if name not in _IDS})
        for child in element_children(clone):
            if child.tag in (_q("tblPrEx"), _q("trPr")):
                copied = _detached(child)
                for name in _TRACKED:
                    for found in copied.findall(_q(name)):
                        copied.remove(found)
                new.append(copied)
        for cell, content_cell, received_cell in zip(cells, row.cells, source.cells):
            built = cell.makeelement(cell.tag, dict(cell.attrib))
            properties = cell.find(_q("tcPr"))
            if properties is not None:
                built.append(_detached(properties))
            paragraphs = {block.src: block for block in received_cell.blocks if isinstance(block, Para)}
            first = next(iter(paragraphs.values()), None)
            if first is None:
                raise ReceivedFileError(f"{where}: cell {received_cell.src} of row {source.src} holds no paragraph to "
                                        "copy")
            for block in content_cell.blocks or [Para(None, first.style, [], "", "")]:
                clone_para = paragraphs.get(block.src, first)
                _, clone_element = self.element(clone_para.src, "p")
                built.append(self.new_paragraph(block, clone_para, clone_element, where))
            new.append(built)
        self.insert(edit, new, anchor, key, where)

    # Deletions.

    def delete(self, gone, key: str | None, received: list, n: int) -> None:
        what = ("paragraph" if isinstance(gone, Para) else "table" if isinstance(gone, TableBlock)
                else "row" if isinstance(gone, Row) else f"locked {gone.kind}")
        self.events.append(("deleted", what, gone.src, None, block_text(gone), key))
        name = label(what, gone.src, block_text(gone))
        held = self.held([gone] if not isinstance(gone, Row) else [block for cell in gone.cells for block in cell.blocks])
        if held is not None:
            raise ReceivedFileError(f"{name} cannot be deleted: it holds {held}; an imported document keeps it")
        if isinstance(gone, Locked):
            raise _mismatch(gone.src)
        edit, element = self.element(gone.src, {"paragraph": "p", "table": "tbl", "row": "tr"}[what])
        if isinstance(gone, Row):
            merges = self.merges(element)
            following = self.merges(self.element(received[n + 1].src, "tr")[1]) if n + 1 < len(received) else []
            if "continue" in merges or merges and "continue" in following:
                raise ReceivedFileError(f"{name} cannot be deleted: a vertical merge in its cells reaches another row")
        else:
            if element.find(f"{_q('pPr')}/{_q('sectPr')}") is not None:
                raise ReceivedFileError(f"{name} cannot be deleted: it holds its section's page settings (w:sectPr); "
                                        "clear its text instead")
            holder = element.getparent()
            while holder is not None and holder.tag not in _CONTAINERS:
                holder = holder.getparent()
            if holder is not None and holder.tag in (_q("tc"), _q("hdr"), _q("ftr")):
                place = f"cell {key}" if holder.tag == _q("tc") else f"the {'header' if holder.tag == _q('hdr') else 'footer'} {key}"
                received_end = self.ends[holder][0] if holder in self.ends else _ends_in_paragraph(holder)
                self.ends[holder] = (received_end, f"{name} cannot be deleted: it is the last paragraph of {place}, "
                                                   "which Word needs; clear its text instead")
        self.removals.append((edit, element))

    def held(self, blocks) -> str | None:
        """The first locked item or field the blocks hold, named, or None."""
        for block in blocks:
            if isinstance(block, Locked):
                return f"locked {block.kind} {block.src}"
            if isinstance(block, Para):
                item = next((item for item in block.items if isinstance(item, (Locked, Field))), None)
                if isinstance(item, Locked):
                    return f"locked {item.kind} {item.src}"
                if item is not None:
                    return f"field {item.src}"
            elif isinstance(block, TableBlock):
                found = self.held([inner for row in block.rows for cell in row.cells for inner in cell.blocks])
                if found is not None:
                    return found
        return None

    # Fields.

    def fill(self, src: str, value: str | bool) -> None:
        if src not in self.fields:
            raise _mismatch(src)
        holder, item = self.fields[src]
        shown_value = ("checked" if value else "unchecked") if isinstance(value, bool) else value
        where = (f'{label("paragraph", holder.src, holder.text)}: its {"checkbox" if item.kind == "checkbox" else "field"}'
                 f' {src} "{shown(shown_value[:40], 200)}"')
        edit, first = self.resolve(src)
        if first.tag == _q("sdt"):
            self.fill_control(edit, first, item, value, where)
        else:
            self.fill_form(edit, self.elements(src, first.getparent()), item, value, where)

    def field_run(self, source, value: str, factory):
        """One run of *value* (a tab as w:tab) with *source*'s w:rPr, without the placeholder's
        character style, keeping only _FILL_KEEPS and taking off any hiding its paragraph style
        gives."""
        run = factory.makeelement(_q("r"), {})
        properties = source.find(_q("rPr")) if source is not None else None
        if properties is not None:
            properties = _detached(properties)
            style = properties.find(_q("rStyle"))
            if style is not None and style.get(_q("val")) == "PlaceholderText":
                properties.remove(style)
            self.typed(properties, _FILL_KEEPS)  # a fill is typed text: no hiding, strike, caps or ground
            if len(properties):
                run.append(properties)
        paragraph = factory
        while paragraph is not None and paragraph.tag != _q("p"):
            paragraph = paragraph.getparent()
        self.unhide(run, self.styles.paragraph_style_id(paragraph) if paragraph is not None else None)
        for at, part in enumerate(value.split("\t")):
            if at:
                run.append(run.makeelement(_q("tab"), {}))
            if part:
                text = run.makeelement(_q("t"), {_XML_SPACE: "preserve"})
                text.text = clean(part)
                run.append(text)
        return run

    def fill_control(self, edit: PartEdit, sdt, item: Field, value: str | bool, where: str) -> None:
        properties = sdt.find(_q("sdtPr"))
        content = sdt.find(_q("sdtContent"))
        if properties is None or content is None:
            raise _mismatch(item.src)
        inner = self.children(content)
        if isinstance(value, bool):
            if _control_box(sdt) is None:
                raise _mismatch(item.src)
            self.fills.append(lambda: write_docx_checkbox(edit, sdt, value))
            return
        kind = next((child for child in self.children(properties)
                     if child.tag in (_q("dropDownList"), _q("comboBox"), _q("date"))), None)
        last_value = None
        if kind is not None and kind.tag == _q("dropDownList") and value not in (item.choices or []):
            raise ReceivedFileError(f"{where} is not one of its choices; choose one of: "
                                    f"{shown(', '.join(item.choices or []), 200)}")
        if kind is not None and kind.tag in (_q("dropDownList"), _q("comboBox")):
            chosen = next((entry for entry in kind.findall(_q("listItem"))
                           if ATTRIBUTE_CONTROL.sub(" ", entry.get(_q("displayText"), entry.get(_q("value"), "")))
                           == value), None)
            last_value = value if chosen is None else chosen.get(_q("value"), chosen.get(_q("displayText"), value))
        full_date = None
        if kind is not None and kind.tag == _q("date"):
            pattern = kind.find(_q("dateFormat"))
            full_date = _full_date(value, pattern.get(_q("val"), "") if pattern is not None else "")
        showing = properties.find(_q("showingPlcHdr"))
        # Text typed into a shown placeholder takes the control's own w:sdtPr/w:rPr, as in Word; the
        # placeholder run's look (italic, grey) belongs to the prompt.
        prompt = showing is not None and showing.get(_q("val"), "1") not in ("0", "false", "off")
        source = properties if prompt else next((child for child in inner if child.tag == _q("r")), None)
        run = self.field_run(source, value, content)

        def apply_text() -> None:
            content.append(run)
            edit.added(run)
            for child in inner:
                edit.remove(child)
            if showing is not None and value:
                edit.remove(showing)
            if last_value is not None:
                kind.set(_q("lastValue"), last_value)
                edit.retagged(kind)
            if kind is not None and kind.tag == _q("date") and kind.get(_q("fullDate")) != full_date:
                if full_date is None:
                    del kind.attrib[_q("fullDate")]
                else:
                    kind.set(_q("fullDate"), full_date)
                edit.retagged(kind)

        self.fills.append(apply_text)

    def fill_form(self, edit: PartEdit, runs: list, item: Field, value: str | bool, where: str) -> None:
        """A legacy form field over *runs*, from its begin to its end."""
        begin = runs[0].find(_q("fldChar"))
        data = begin.find(_q("ffData")) if begin is not None else None
        kind = next((child for child in self.children(data) if child.tag in (_q("textInput"), _q("checkBox"),
                                                                             _q("ddList"))), None) if data is not None else None
        if kind is None:
            raise _mismatch(item.src)
        if kind.tag == _q("checkBox"):
            if not isinstance(value, bool):
                raise _mismatch(item.src)
            self.fill_form_checkbox(edit, kind, value)
        elif kind.tag == _q("ddList"):
            entries = [ATTRIBUTE_CONTROL.sub(" ", entry.get(_q("val"), "")) for entry in kind.findall(_q("listEntry"))]
            if value not in entries:
                raise ReceivedFileError(f"{where} is not one of its choices; choose one of: "
                                        f"{shown(', '.join(entries), 200)}")
            self.fill_form_value(edit, kind, "result", str(entries.index(value)))
        else:
            limit = kind.find(_q("maxLength"))
            try:
                most = int(limit.get(_q("val"), "")) if limit is not None else 0
            except ValueError:
                most = 0
            if most > 0 and len(value) > most:
                raise ReceivedFileError(f"{where} is longer than its {most} characters")
            separate = next((at for at, run in enumerate(runs) if field_char(run, "separate") is not None), None)
            if separate is None or separate == len(runs) - 1:
                raise _mismatch(item.src)
            result = runs[separate + 1:-1]
            source = next((run for run in result if run.tag == _q("r")), runs[separate])
            run = self.field_run(source, value, runs[0])
            end = runs[-1]

            def apply() -> None:
                end.addprevious(run)
                edit.added(run)
                for element in result:
                    edit.remove(element)

            self.fills.append(apply)

    def fill_form_checkbox(self, edit: PartEdit, box, value: bool) -> None:
        self.fills.append(lambda: write_docx_checkbox(edit, box, value))

    def fill_form_value(self, edit: PartEdit, holder, name: str, value: str) -> None:
        """*holder*'s child *name* given w:val *value*; a missing one is added first."""
        found = holder.find(_q(name))
        first = next(iter(self.children(holder)), None)

        def apply() -> None:
            if found is None:
                new = holder.makeelement(_q(name), {_q("val"): value})
                if first is None:
                    holder.append(new)
                else:
                    first.addprevious(new)
                edit.added(new)
            else:
                found.set(_q("val"), value)
                edit.retagged(found)

        self.fills.append(apply)


def _number(value: float) -> str:
    return format(round(value, 2), "g")
