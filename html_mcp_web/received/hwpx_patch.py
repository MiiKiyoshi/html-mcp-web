"""An agent's edits written back into a received Hangul file, each at the smallest element.

patch_hwpx walks the content and the imported HTML as compare does and checks that it finds the
changes the diff reports. Every address is resolved to its element in its part's PartEdit tree
before anything moves; then new paragraphs and rows go in, changed paragraphs get their text,
fields their values, and deletions come last.

A Hangul run is a container: it holds the section settings, controls, tables and pictures
beside its text. In a changed paragraph every run keeps its place and its controls; only the
hp:t of text the agent changed is removed. A run holding text alone (a run group the import
showed as one span) is removed whole when its span changed. New text is one hp:run per stretch
of one character shape, holding one hp:t, put beside the run it was typed in; text between two
controls of one run is written into that run as an hp:t, in the run's own shape. A look no
character shape of the header has is a copy of the run's shape with the marks set, appended to
hh:charProperties; text typed beside a run (not its own) takes the copy without its outline,
shadow, emboss, engrave, emphasis mark, baseline offset or character border, which the page
does not draw. Every paragraph whose text changed loses its hp:linesegarray, and so do the
paragraphs holding its cell (Hangul presses new text into a stale line cache; a table's line is
as tall as the table). What cannot be written back safely raises ReceivedFileError naming every
block, and nothing is returned.
"""
from __future__ import annotations

import copy
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field, replace

from html_mcp_web.document.writing import clean
from html_mcp_web.received.address import Address, element_children, format_address, parse_address
from html_mcp_web.received.diff import Diff, increasing, paragraph_source
from html_mcp_web.received.hwpx_import import (
    HH, HP, LINESEGS, P, RUN, SUBLIST, T, TBL, TC, TR, char_marks, ctrl_only, plain_t, pure_t, story_ctrl,
    t_text)
from html_mcp_web.received.markup import (
    Content, Field, Locked, Marks, Para, Piece, Row, Tab, TableBlock, Text, block_text, frame, label)
from html_mcp_web.received.package import HWPX_CONTENT, Package, ReceivedFileError, shown
from html_mcp_web.received.splice import PartEdit

#: The order of hh:charPr's children, as python-hwpx writes them.
CHAR_PR_ORDER = ("fontRef", "ratio", "spacing", "relSz", "offset", "italic", "bold", "underline", "strikeout",
                 "outline", "shadow", "emboss", "engrave", "supscript", "subscript")
_RANK = {name: rank for rank, name in enumerate(CHAR_PR_ORDER)}
_TRACKED = tuple(f"{{{HP}}}{name}" for name in ("insertBegin", "insertEnd", "deleteBegin", "deleteEnd"))
#: Boxes whose hp:subList grows the line of the paragraph holding them (python-hwpx's).
_GROWING = {TC, f"{{{HP}}}caption"}
_CELL_ZONE = f"{{{HP}}}cellzoneList"
SETTINGS = "section settings"


def _q(name: str) -> str:
    return f"{{{HP}}}{name}"


def _h(name: str) -> str:
    return f"{{{HH}}}{name}"


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _next_element(element):
    """The next sibling that is an element: a new one goes before it, never before a comment."""
    sibling = element.getnext()
    while sibling is not None and not isinstance(sibling.tag, str):
        sibling = sibling.getnext()
    return sibling


#: hh:charPr children drawing an effect the page does not draw, and their off value: a type of
#: NONE, or no element at all.
_EFFECTS = {"outline": "NONE", "shadow": "NONE", "emboss": None, "engrave": None}


def _without_effects(shape, border: str | None) -> bool:
    """Take off the character shape's outline, shadow, emboss, engrave, emphasis mark (symMark)
    and baseline offset (hh:offset), and give it the plain shape's character border *border*
    (None: none), which change how text looks but nothing the page draws; whether any was on."""
    changed = False
    for offset in shape.findall(f"{{{HH}}}offset"):
        for name, value in offset.attrib.items():
            if value != "0":
                offset.set(name, "0")
                changed = True
    if shape.get("borderFillIDRef") != border:
        if border is None:
            del shape.attrib["borderFillIDRef"]
        else:
            shape.set("borderFillIDRef", border)
        changed = True
    for name, off in _EFFECTS.items():
        for found in shape.findall(f"{{{HH}}}{name}"):
            if off is None:
                shape.remove(found)
                changed = True
            elif (found.get("type") or off).upper() != off:
                found.set("type", off)
                changed = True
    if (shape.get("symMark") or "NONE").upper() != "NONE":
        shape.set("symMark", "NONE")
        changed = True
    return changed


def _detached(element):
    """A deep copy of a received element, without the text after it."""
    found = copy.deepcopy(element)
    found.tail = None
    return found


def _integer(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


def _place(value: str | None) -> int | None:
    """A place in a header list named by an IDRef: a plain decimal, never a sign."""
    if value is None or not value.isascii() or not value.isdigit() or len(value) > 9:
        return None
    return int(value)


def _mismatch(src: str) -> ReceivedFileError:
    return ReceivedFileError(f"the record of the import does not match the received file at {shown(src)}; import the "
                             "file again")


def _number(value: float) -> str:
    return format(round(value, 2), "g")


def _spans(items: list) -> list[tuple]:
    """The paragraph's items as ("span", run, pieces) for each stretch of pieces of one data-run
    (None outside every run) and ("item", src) for a locked item or field."""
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


def _pieces_text(pieces: list[Piece]) -> str:
    return "".join(piece.item.text if isinstance(piece.item, Text) else "\t" if isinstance(piece.item, Tab)
                   else "\n" for piece in pieces)


@dataclass
class _Unit:
    """A received paragraph's run group (kind "group": its runs), a stretch of one run's text
    between its controls ("text": its children there, the run in *run*), or a locked item or
    field ("item": its elements). *name* is the data-run address of a group or a text stretch's
    run; *fixed* marks a stretch sharing an hp:t with a mark, which cannot be written again."""

    kind: str
    atoms: list
    name: str | None = None
    run: object = None
    pieces: list[Piece] = field(default_factory=list)
    fixed: bool = False


@dataclass
class _Layout:
    """A received paragraph resolved: its units in order, its groups and each run's text
    stretches by data-run address, its items by address and the runs each item touches."""

    element: object
    units: list[_Unit]
    groups: dict[str, _Unit]
    stretches: dict[str, list[_Unit]]
    items: dict[str, _Unit]
    touches: dict[str, list[str]]
    runs: list


def patch_hwpx(package: Package, content: Content, imported: Content, diff: Diff) -> dict[str, bytes]:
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
        self.events: list[tuple] = []
        self.inserts: list = []
        self.rewrites: list = []
        self.fills: list = []
        self.removals: list[tuple[PartEdit, object]] = []
        self.removing: set = set()
        self.refusals: list[str] = []
        self.fields: dict[str, tuple[Para, Field]] = {}
        # The address of every locked item a paragraph shows.
        self.shown_items: set[str] = set()
        self.layouts: dict[str, _Layout] = {}
        # Each table whose rows change: its edit, its received rows and each received row's place.
        self.tables: dict[object, tuple[PartEdit, list, dict]] = {}
        # Each hp:subList a deleted paragraph leaves and the message naming that paragraph.
        self.sublists: dict[object, str] = {}
        # Each paragraph holding a deleted table: its edit, those tables and the first one's name.
        self.held_tables: dict[object, tuple[PartEdit, list, str]] = {}
        self.ids: dict[str, tuple[set[int], list[int]]] = {}
        self.tracked: dict[str, tuple[set, set]] = {}
        self.header_part = self.find_header()
        self.shapes: dict[str, tuple] = {}
        self.char_refs: dict[tuple, str] = {}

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
        if element.tag != tag:
            raise _mismatch(src)
        return edit, element

    def address(self, part: str, path: tuple[int, ...], last: int | None = None) -> str:
        return format_address(Address(part, path, last), self.main)

    # The header: character and paragraph shapes found by their place.

    def find_header(self) -> str | None:
        """The header part, found as the importer finds it."""
        from hwpx.opc.relationships import is_header_part_name, normalize_part_name

        names = {normalize_part_name(name): name for name in self.package.names}
        for holder in self.package.xml(HWPX_CONTENT):
            if _local(holder.tag) != "manifest":
                continue
            for item in holder:
                if _local(item.tag) != "item" or item.get("id") is None:
                    continue
                for candidate in (item.get("href", ""), f"Contents/{item.get('href', '')}"):
                    try:
                        name = names.get(normalize_part_name(candidate.replace("\\", "/").strip()))
                    except ValueError:
                        name = None
                    if name is not None:
                        if is_header_part_name(name):
                            return name
                        break
        return "Contents/header.xml" if "Contents/header.xml" in self.package.names else None

    def definitions(self, holder: str, name: str) -> tuple:
        """(edit, the holder element, its definitions in place order, canonical form -> place,
        next id) of the header's *holder* list; None for the holder when there is none."""
        if holder not in self.shapes:
            if self.header_part is None:
                self.shapes[holder] = (None, None, [], {}, 0)
            else:
                edit = self.edit(self.header_part)
                found = edit.root.find(f"{_h('refList')}/{_h(holder)}")
                if found is None:
                    found = next(edit.root.iter(_h(holder)), None)
                defined = [child for child in found if child.tag == _h(name)] if found is not None else []
                ids = [value for value in (_integer(child.get("id")) for child in defined) if value is not None]
                self.shapes[holder] = (edit, found, defined, None, max(ids, default=-1) + 1)
        return self.shapes[holder]

    @staticmethod
    def canonical(definition) -> bytes:
        from lxml import etree

        bare = _detached(definition)
        bare.attrib.pop("id", None)
        return etree.tostring(bare, method="c14n2", with_tail=False)

    def definition_place(self, holder: str, name: str, new) -> str:
        """The place of a definition equal to *new* apart from its id, appended last (with the
        next free id and itemCnt raised) when the list holds none."""
        edit, found, defined, known, next_id = self.definitions(holder, name)
        if known is None:
            known = {}
            for place, definition in enumerate(defined):
                known.setdefault(self.canonical(definition), place)
            self.shapes[holder] = (edit, found, defined, known, next_id)
        key = self.canonical(new)
        if key in known:
            return str(known[key])
        new.set("id", str(next_id))
        found.append(new)
        edit.added(new)
        count = _integer(found.get("itemCnt"))
        found.set("itemCnt", str(count + 1 if count is not None else len(defined) + 1))
        edit.retagged(found)
        known[key] = len(defined)
        defined.append(new)
        self.shapes[holder] = (edit, found, defined, known, next_id + 1)
        return str(len(defined) - 1)

    def char_shape(self, ref: str | None):
        place = _place(ref)
        defined = self.definitions("charProperties", "charPr")[2]
        return defined[place] if place is not None and place < len(defined) else None

    def marks_of(self, ref: str | None) -> Marks:
        shape = self.char_shape(ref)
        return Marks() if shape is None else char_marks(shape)

    def char_ref(self, ref: str | None, want: Marks, where: str, text: str, typed: bool = False) -> str:
        """The charPrIDRef of text in *want* written in or beside a run of *ref*: *ref* itself
        when it looks so, else the place of a copy of its shape with the marks set. Text *typed*
        beside the run (not its own) takes none of the shape's effects the page does not draw."""
        key = (ref, want, typed)
        if key in self.char_refs:
            return self.char_refs[key]
        have = self.marks_of(ref)
        shape = self.char_shape(ref)
        new = _detached(shape) if shape is not None else None
        base = self.char_shape("0")  # Hangul's plain character shape, first in the header
        plain = typed and new is not None and _without_effects(
            new, base.get("borderFillIDRef") if base is not None else None)
        if have == want and not plain:
            found = ref if ref is not None else "0"
        elif new is None:
            raise ReceivedFileError(f'{where}: "{shown(text[:40], 200)}" cannot take its look: the received run\'s '
                                    "character shape is not in the header")
        else:
            self.set_marks(new, have, want, where)
            if char_marks(new) != want:
                raise ReceivedFileError(f'{where}: "{shown(text[:40], 200)}" cannot be written back in its look '
                                        f'("{want.css()}"); give it a look a Hangul character shape can hold')
            found = self.definition_place("charProperties", "charPr", new)
        self.char_refs[key] = found
        return found

    def set_marks(self, shape, have: Marks, want: Marks, where: str) -> None:
        def flag(name: str, on: bool) -> None:
            for old in shape.findall(_h(name)):
                shape.remove(old)
            if on:
                self.property(shape, name)

        if have.bold != want.bold:
            flag("bold", want.bold)
        if have.italic != want.italic:
            flag("italic", want.italic)
        if have.color != want.color:
            shape.set("textColor", f"#{want.color}")
            for name, kept in (("underline", want.underline and have.underline),
                               ("strikeout", want.strike and have.strike)):
                line = shape.find(_h(name))
                if kept and line is not None:
                    line.set("color", f"#{want.color}")  # the page draws the line in the text colour
        if have.underline != want.underline:
            underline = self.property(shape, "underline")
            if want.underline:
                underline.set("type", "BOTTOM")
                underline.set("shape", "SOLID")
                underline.set("color", f"#{want.color}")
            else:
                underline.set("type", "NONE")
        if have.size != want.size:
            # 9.3 * 100 is 930.0000000000001 in binary: the nearest hundredth is the size asked for.
            height = round(want.size * 100)
            if abs(want.size * 100 - height) > 1e-6 or not 100 <= height <= 409_600:
                raise ReceivedFileError(f"{where}: font-size {_number(want.size)}pt cannot be written back; Hangul sizes "
                                        "are hundredths of a point from 1 to 4096")
            shape.set("height", str(height))
        if have.script != want.script:
            flag("supscript", want.script == "super")
            flag("subscript", want.script == "sub")
        if have.strike != want.strike:
            strikeout = self.property(shape, "strikeout")
            if want.strike:
                strikeout.set("shape", "SOLID")
                strikeout.set("color", f"#{want.color}")
            else:
                strikeout.set("shape", "NONE")
        if have.highlight != want.highlight:
            shape.set("shadeColor", f"#{want.highlight}" if want.highlight is not None else "none")

    @staticmethod
    def property(shape, name: str):
        """hh:charPr's child *name*, added in CHAR_PR_ORDER when there is none."""
        found = shape.find(_h(name))
        if found is not None:
            return found
        found = shape.makeelement(_h(name), {})
        rank = _RANK[name]
        later = next((child for child in shape if isinstance(child.tag, str)
                      and _RANK.get(_local(child.tag), len(CHAR_PR_ORDER)) > rank), None)
        if later is None:
            shape.append(found)
        else:
            later.addprevious(found)
        return found

    def unnumbered(self, ref: str | None, where: str) -> str:
        """The place of a paragraph shape like *ref*'s with no numbering or bullet."""
        defined = self.definitions("paraProperties", "paraPr")[2]
        place = _place(ref)
        if place is None or place >= len(defined):
            raise ReceivedFileError(f"{where}: its numbering cannot be taken off: the paragraph shape it is cloned "
                                    "from is not in the header")
        new = _detached(defined[place])
        heading = new.find(_h("heading"))
        if heading is None:
            return str(place)
        heading.attrib.clear()
        heading.set("type", "NONE")
        heading.set("idRef", "0")
        heading.set("level", "0")
        return self.definition_place("paraProperties", "paraPr", new)

    # Paragraph ids, line caches and tracked changes.

    def fresh_id(self, edit: PartEdit) -> str:
        """The lowest positive integer no hp:p of the part uses yet."""
        if edit.part not in self.ids:
            used = {value for value in (_integer(paragraph.get("id")) for paragraph in edit.root.iter(P))
                    if value is not None}
            self.ids[edit.part] = (used, [1])
        used, cursor = self.ids[edit.part]
        while cursor[0] in used:
            cursor[0] += 1
        used.add(cursor[0])
        return str(cursor[0])

    def remove(self, edit: PartEdit, element) -> None:
        if element not in self.removing:
            self.removing.add(element)
            self.removals.append((edit, element))

    def uncache(self, edit: PartEdit, node, own: bool = True) -> None:
        """Drop the line cache of the paragraph *node* (unless not *own*), or of the paragraph
        holding the table *node*, and of every paragraph holding the cell or caption they stand in
        (python-hwpx's rule: such a paragraph's line is as tall as its table). *node* may also be
        the hp:subList or section a paragraph was added to or deleted from."""
        current = node
        if node.tag == TBL:
            current = node.getparent()
            while current is not None and current.tag != P:
                current = current.getparent()
            if current is None:
                return
        if current.tag == P and (own or current is not node):
            self.drop_cache(edit, current)
        while True:
            sublist = current if current.tag == SUBLIST else current.getparent()
            box = sublist.getparent() if sublist is not None and sublist.tag == SUBLIST else None
            if box is None or box.tag not in _GROWING:
                return
            current = box.getparent()
            while current is not None and current.tag != P:
                current = current.getparent()
            if current is None:
                return
            self.drop_cache(edit, current)

    def drop_cache(self, edit: PartEdit, paragraph) -> None:
        for child in self.children(paragraph):
            if child.tag == LINESEGS:
                self.remove(edit, child)

    def inside_change(self, edit: PartEdit) -> tuple[set, set]:
        """The paragraphs of the part a tracked change is open at the start of, and those it is
        open at the end of, in document order (a change may run over several paragraphs)."""
        if edit.part not in self.tracked:
            starts, ends = set(), set()
            if b"insertBegin" in edit.data or b"deleteBegin" in edit.data:
                from lxml import etree

                opened: set = set()
                for event, element in etree.iterwalk(edit.root, events=("start", "end"), tag=(P, *_TRACKED)):
                    if element.tag == P:
                        if opened:
                            (starts if event == "start" else ends).add(element)
                    elif event == "start":
                        key = (_local(element.tag)[:6], element.get("Id"))
                        if element.tag.endswith("Begin"):
                            opened.add(key)
                        else:
                            opened.discard(key)
            self.tracked[edit.part] = (starts, ends)
        return self.tracked[edit.part]

    def refuse_inside(self, edit: PartEdit, paragraph, name: str, at_end: bool = False) -> None:
        starts, ends = self.inside_change(edit)
        if paragraph in (ends if at_end else starts):
            raise ReceivedFileError(f"{name} lies inside another author's tracked change; accept or reject it in "
                                    "Hangul first")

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
        for paragraph, (edit, tables, name) in self.held_tables.items():
            self.attempt(self.delete_tables, paragraph, edit, tables, name)
        if self.refusals:
            raise ReceivedFileError("\n".join(self.refusals))
        theirs = Counter((c.kind, c.what, c.src, c.anchor, c.text, c.container) for c in diff.changes)
        if Counter(self.events) != theirs:
            raise ReceivedFileError("the export and the comparison found different changes; nothing was written")
        self.fields.clear()
        self.layouts.clear()
        return self

    def write(self) -> dict[str, bytes]:
        for step in (*self.inserts, *self.rewrites, *self.fills):
            step()
        for edit, element in self.removals:
            edit.remove(element)
        for table, (edit, received, places) in self.tables.items():
            self.renumber(edit, table, places)
        refusals = [message for sublist, message in self.sublists.items()
                    if not any(child.tag == P for child in sublist)]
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
                    elif isinstance(item, Locked):
                        self.shown_items.add(item.src)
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
        anchor, rows = None, 0
        for pos, block in enumerate(blocks):
            if pos in received_at:
                anchor = received[received_at[pos]].src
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
                self.attempt(self.add_paragraph, block, source, anchor, key)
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

    # A received paragraph resolved.

    def layout(self, para: Para) -> _Layout:
        """The received paragraph's units in order: run groups, each run's text stretches
        between its controls, and its locked items and fields, with the pieces the import
        showed. A stretch's text must be the text of its hp:t, or the record does not match."""
        if para.src in self.layouts:
            return self.layouts[para.src]
        edit, paragraph = self.element(para.src, P)
        base = parse_address(para.src, self.main)
        children = self.children(paragraph)
        flat = [(child, run) for run in children if run.tag == RUN for child in self.children(run)]
        at = {child: n for n, (child, _) in enumerate(flat)}
        ends: dict[str | None, list[int]] = {}
        for n, (child, _) in enumerate(flat):
            end = ctrl_only(child, "fieldEnd")
            if end is not None:
                ends.setdefault(end.get("beginIDRef"), []).append(n)
        owner: dict[object, str] = {}
        atoms_of: dict[str, list] = {}
        mixed: dict[object, list[str]] = {}
        touches: dict[str, list[str]] = {}
        runs_named = {run: self.address(base.part, (*base.path, n)) for n, run in enumerate(children) if run.tag == RUN}
        for item in para.items:
            if isinstance(item, Piece) or item.src == para.src:
                continue
            _, element = self.resolve(item.src)
            parent = element.getparent()
            if parent is paragraph and element.tag not in (RUN, LINESEGS):
                atoms, runs = [element], []
            elif parent is not None and parent.getparent() is paragraph and parent.tag == RUN:
                atoms, runs = [element], [parent]
                if isinstance(item, Field) and item.kind == "text":
                    begin = ctrl_only(element, "fieldBegin")
                    if begin is None:
                        raise _mismatch(item.src)
                    found = ends.get(begin.get("id"), [])
                    k = bisect_right(found, at[element])
                    if k == len(found):
                        raise _mismatch(item.src)
                    atoms = [child for child, _ in flat[at[element]:found[k] + 1]]
                    runs = list(dict.fromkeys(run for _, run in flat[at[element]:found[k] + 1]))
            elif (parent is not None and parent.tag == T and parent.getparent() is not None
                  and parent.getparent().getparent() is paragraph):
                atoms, runs = [element], [parent.getparent()]
                mixed.setdefault(parent, []).append(item.src)
            else:
                raise _mismatch(item.src)
            for atom in atoms:
                owner[atom] = item.src
            atoms_of[item.src] = atoms
            touches[item.src] = [runs_named[run] for run in runs]
        units: list[_Unit] = []
        groups: dict[str, _Unit] = {}
        stretches: dict[str, list[_Unit]] = {}
        items: dict[str, _Unit] = {}

        def item_unit(src: str) -> None:
            if src not in items:
                items[src] = _Unit("item", atoms_of[src])
                units.append(items[src])

        def whole(run) -> bool:
            return all(plain_t(child) and child not in owner and child not in mixed for child in self.children(run))

        n = 0
        while n < len(children):
            child = children[n]
            if child.tag == LINESEGS:
                n += 1
                continue
            if child.tag != RUN:
                if child in owner:
                    item_unit(owner[child])
                n += 1
                continue
            if whole(child):
                last = n
                while (last + 1 < len(children) and children[last + 1].tag == RUN and whole(children[last + 1])
                       and children[last + 1].get("charPrIDRef") == child.get("charPrIDRef")):
                    last += 1
                name = self.address(base.part, (*base.path, n), last if last > n else None)
                groups[name] = _Unit("group", children[n:last + 1], name)
                units.append(groups[name])
                n = last + 1
                continue
            name = runs_named[child]
            current = _Unit("text", [], name, child)
            stretches[name] = [current]
            units.append(current)
            previous = None
            for kid in self.children(child):
                if kid in owner:
                    if owner[kid] != previous:
                        item_unit(owner[kid])
                        current = _Unit("text", [], name, child)
                        stretches[name].append(current)
                        units.append(current)
                    previous = owner[kid]
                    continue
                previous = None
                current.atoms.append(kid)
                if kid in mixed:
                    current.fixed = True
                    for src in mixed[kid]:
                        item_unit(src)
                        current = _Unit("text", [kid], name, child, fixed=True)
                        stretches[name].append(current)
                        units.append(current)
            n += 1
        counter: dict[str, int] = {}
        for item in para.items:
            if isinstance(item, Piece):
                if item.run in groups:
                    groups[item.run].pieces.append(item)
                elif item.run in stretches and counter.get(item.run, 0) < len(stretches[item.run]):
                    stretches[item.run][counter.get(item.run, 0)].pieces.append(item)
                else:
                    raise _mismatch(item.run or para.src)
            elif item.src != para.src:
                for name in touches[item.src]:
                    counter[name] = counter.get(name, 0) + 1
        if set(items) != set(atoms_of):
            raise _mismatch(para.src)
        for unit in units:
            if unit.kind != "item" and not unit.fixed and "".join(
                    t_text(atom) for atom in self.texts(unit)) != _pieces_text(unit.pieces):
                raise _mismatch(unit.name)
        found = _Layout(paragraph, units, groups, stretches, items, touches, [c for c in children if c.tag == RUN])
        self.layouts[para.src] = found
        return found

    def texts(self, unit: _Unit) -> list:
        """The hp:t a group's runs or a text stretch hold."""
        if unit.kind == "group":
            return [child for run in unit.atoms for child in self.children(run) if child.tag == T]
        return [atom for atom in unit.atoms if atom.tag == T]

    # Changed paragraphs.

    def rewrite(self, block: Para, received: Para) -> None:
        """A changed paragraph: the units its content keeps stay, in received order between the
        locked items and fields, which never move; the text of every other unit goes, and new
        text is written beside the kept units."""
        where = label("paragraph", received.src, received.text)
        edit, paragraph = self.element(received.src, P)
        self.refuse_inside(edit, paragraph, where)
        found = self.layout(received)
        order = {id(unit): n for n, unit in enumerate(found.units)}
        entries = [entry for entry in _spans(block.items) if entry[0] == "span" or entry[1] != received.src]
        posts, after = [], len(found.units)
        for entry in reversed(entries):
            posts.append(after)
            if entry[0] == "item":
                if entry[1] not in found.items:
                    raise _mismatch(entry[1])
                after = order[id(found.items[entry[1]])]
        posts.reverse()
        plan: list[tuple] = []
        kept: set[int] = set()
        named: set[int] = set()
        counter: dict[str, int] = {}
        last = -1
        for entry, post in zip(entries, posts):
            if entry[0] == "item":
                unit = found.items[entry[1]]
                plan.append(("keep", unit))
                kept.add(id(unit))
                last = order[id(unit)]
                for name in found.touches[entry[1]]:
                    counter[name] = counter.get(name, 0) + 1
                continue
            _, run, pieces = entry
            unit = None
            if run is not None:
                if run in found.groups:
                    unit = found.groups[run]
                elif run in found.stretches:
                    at = counter.get(run, 0)
                    unit = found.stretches[run][at] if at < len(found.stretches[run]) else None
                else:
                    raise ReceivedFileError(f"{where}: run {shown(run)} is not a run of the received paragraph; write "
                                            "its text without data-run")
            if unit is not None:
                named.add(id(unit))
            if unit is not None and unit.pieces == pieces and last < order[id(unit)] < post:
                plan.append(("keep", unit))
                kept.add(id(unit))
                last = order[id(unit)]
            else:
                plan.append(("new", pieces))
        gone = []
        for unit in found.units:
            if unit.kind == "item" or id(unit) in kept or not unit.pieces and id(unit) not in named:
                continue
            if unit.fixed:
                mark = next(src for src, other in found.items.items() if set(other.atoms) & {
                    child for atom in unit.atoms for child in self.children(atom)})
                raise ReceivedFileError(f"{where}: its text beside {mark} shares an hp:t with that mark and cannot be "
                                        "rewritten; undo the edit there")
            gone += unit.atoms if unit.kind == "group" else self.texts(unit)
        placed = self.place(plan, found, received, where)
        runs_left = len([run for run in found.runs if run not in gone]) + sum(
            1 for element, _ in placed if element.tag == RUN)
        empty, end = None, self.end_of_runs(paragraph)
        if not runs_left:
            empty = paragraph.makeelement(RUN, {"charPrIDRef": found.runs[0].get("charPrIDRef", "0")
                                                if found.runs else "0"})
            empty.append(empty.makeelement(T, {}))
        self.uncache(edit, paragraph)

        def apply() -> None:
            for element, (how, anchor) in placed:
                if how == "before":
                    anchor.addprevious(element)
                else:
                    anchor.append(element)
                edit.added(element)
            if empty is not None:
                if end[0] == "before":
                    end[1].addprevious(empty)
                else:
                    paragraph.append(empty)
                edit.added(empty)
            for element in gone:
                edit.remove(element)

        self.rewrites.append(apply)

    def place(self, plan: list[tuple], found: _Layout, received: Para, where: str) -> list[tuple]:
        """The new elements of the plan's "new" steps, each with where it goes: ("before",
        element) or ("in", parent) at its end. A stretch of new pieces between
        two kept steps goes beside the run it meets; between two children of one run it is an hp:t
        in that run, in the run's own shape."""
        paragraph = found.element
        sources = self.sources(plan, found, received)
        out: list[tuple] = []
        at = 0
        while at < len(plan):
            if plan[at][0] == "keep":
                at += 1
                continue
            end = at
            while end < len(plan) and plan[end][0] == "new":
                end += 1
            pieces = [(piece, *source) for k in range(at, end) for piece, source in zip(plan[k][1], sources[k])]
            before = next((plan[k][1].atoms[-1] for k in range(at - 1, -1, -1) if plan[k][1].atoms), None)
            after = next((plan[k][1].atoms[0] for k in range(end, len(plan)) if plan[k][1].atoms), None)
            run_before, run_after = self.run_of(before, paragraph), self.run_of(after, paragraph)
            if run_after is not None and run_after is run_before:
                child = self.child_in(run_after, after)
                if child is self.child_in(run_before, before):
                    raise ReceivedFileError(f"{where}: new text cannot stand inside the hp:t of a mark; undo the edit "
                                            "there")
                ref = run_after.get("charPrIDRef")
                runs = self.new_runs(pieces, run_after, where)
                if len(runs) != 1 or runs[0].get("charPrIDRef") != ref:
                    raise ReceivedFileError(f"{where}: text between two controls of run "
                                            f"{shown(self.run_name(run_after, found))} takes that run's look; undo "
                                            "the restyle there")
                out.append((runs[0][0], ("before", child)))
            else:
                if run_after is not None:
                    spot = ("before", run_after)
                elif run_before is not None or before is not None:
                    following = _next_element(run_before if run_before is not None else before)
                    spot = ("before", following) if following is not None else self.end_of_runs(paragraph)
                elif after is not None:
                    spot = ("before", after)
                else:
                    spot = self.end_of_runs(paragraph)
                for run in self.new_runs(pieces, paragraph, where):
                    out.append((run, spot))
            at = end
        return out

    def end_of_runs(self, paragraph) -> tuple:
        """After the paragraph's last run: before its line cache, which Hangul writes last."""
        cache = next((child for child in self.children(paragraph) if child.tag == LINESEGS), None)
        return ("before", cache) if cache is not None else ("in", paragraph)

    @staticmethod
    def run_name(run, found: _Layout) -> str:
        return next((unit.name for unit in found.units if unit.run is run), "?")

    @staticmethod
    def run_of(atom, paragraph):
        """The hp:run of the paragraph holding *atom*, None when *atom* is a run or stands in the
        paragraph itself."""
        if atom is None:
            return None
        node = atom.getparent()
        while node is not None and node is not paragraph:
            if node.tag == RUN and node.getparent() is paragraph:
                return node
            node = node.getparent()
        return None

    @staticmethod
    def child_in(run, atom):
        while atom is not None and atom.getparent() is not run:
            atom = atom.getparent()
        return atom

    @staticmethod
    def run_refs(found: _Layout) -> dict[str, str | None]:
        """Each received run group's and run's charPrIDRef by its address."""
        return {**{name: unit.atoms[0].get("charPrIDRef") for name, unit in found.groups.items()},
                **{name: units[0].run.get("charPrIDRef") for name, units in found.stretches.items()}}

    def sources(self, plan: list[tuple], found: _Layout, received: Para) -> list[list]:
        """For each step, (the charPrIDRef each new piece starts from, whether it is typed text):
        its own run's, else (typed) the nearest received run's before it in the paragraph, else
        after it, else the first run's."""
        names = self.run_refs(found)
        flat: list[tuple] = []
        for k, step in enumerate(plan):
            pieces = step[1] if step[0] == "new" else step[1].pieces
            flat += [(k, piece.run) for piece in pieces]
        refs: list = [None] * len(flat)
        for order in (range(len(flat)), range(len(flat) - 1, -1, -1)):
            nearest = None
            for n in order:
                if flat[n][1] in names:
                    nearest = names[flat[n][1]]
                if refs[n] is None:
                    refs[n] = names.get(flat[n][1]) or nearest
        first = found.runs[0].get("charPrIDRef") if found.runs else self.style_char(found.element)
        out: list[list] = [[] for _ in plan]
        for (k, run), ref in zip(flat, refs):
            out[k].append((ref if ref is not None else first, run not in names))
        return out

    def style_char(self, paragraph) -> str:
        """The charPrIDRef of the paragraph's style, "0" when the header names none."""
        style = self.definitions("styles", "style")[2]
        place = _place(paragraph.get("styleIDRef"))
        return (style[place].get("charPrIDRef") if place is not None and place < len(style) else None) or "0"

    def new_runs(self, pieces: list[tuple[Piece, str, bool]], factory, where: str) -> list:
        """One hp:run per stretch of pieces of one character shape, each holding one hp:t: text,
        hp:tab, hp:lineBreak and U+00A0 as hp:nbSpace. Each piece comes with the charPrIDRef it
        starts from and whether it is typed beside that run rather than its own text."""
        groups: list[tuple[str, list[Piece]]] = []
        for piece, source, typed in pieces:
            text = piece.item.text if isinstance(piece.item, Text) else ""
            ref = self.char_ref(source, piece.marks, where, text, typed)
            if groups and groups[-1][0] == ref:
                groups[-1][1].append(piece)
            else:
                groups.append((ref, [piece]))
        out = []
        for ref, group in groups:
            run = factory.makeelement(RUN, {"charPrIDRef": ref})
            run.append(self.new_t(run, group))
            out.append(run)
        return out

    @staticmethod
    def new_t(factory, pieces: list[Piece]):
        text = factory.makeelement(T, {})
        last = None

        def add(value: str) -> None:
            if not value:
                return
            if last is None:
                text.text = (text.text or "") + value
            else:
                last.tail = (last.tail or "") + value

        def mark(name: str) -> None:
            nonlocal last
            last = text.makeelement(_q(name), {})
            text.append(last)

        for piece in pieces:
            if isinstance(piece.item, Text):
                for at, part in enumerate(piece.item.text.split("\t")):
                    if at:
                        mark("tab")
                    for k, bit in enumerate(clean(part).split("\u00a0")):
                        if k:
                            mark("nbSpace")
                        add(bit)
            elif isinstance(piece.item, Tab):
                mark("tab")
            else:
                mark("lineBreak")
        return text

    # New paragraphs and rows.

    def add_paragraph(self, block: Para, source: Para, anchor: str | None, key: str | None) -> None:
        self.events.append(("added", "paragraph", source.src, anchor, block.text, key))
        _, clone = self.element(source.src, P)
        where = label("paragraph", None, block.text)
        edit, parent, before, check, at_end = self.insert_place(anchor, key, where)
        self.refuse_inside(edit, check, where, at_end)
        new = self.new_paragraph(block, source, clone, edit, where)
        self.uncache(edit, parent, own=False)

        def apply() -> None:
            if before is None:
                parent.append(new)
            else:
                before.addprevious(new)
            edit.added(new)

        self.inserts.append(apply)

    def insert_place(self, anchor: str | None, key: str | None, where: str) -> tuple:
        """Where a new paragraph goes: (its part's edit, parent, the element it goes before or None
        for the end, the paragraph whose tracked-change state it takes, whether at that
        paragraph's end)."""
        if anchor is None:
            if key is None:
                raise ReceivedFileError(f"{where} cannot stand before paragraph {self.address(self.main, (0,))}, which "
                                        f"holds the {SETTINGS}; put it after that paragraph")
            edit, holder = self.resolve(key)
            sublist = next((child for child in self.children(holder) if child.tag == SUBLIST), None)
            if sublist is None:
                raise _mismatch(key)
            first = next(iter(self.children(sublist)), None)
            return edit, sublist, first, first, False
        edit, element = self.resolve(anchor)
        table = None
        if element.tag == TBL:
            table = element
            element = element.getparent().getparent() if element.getparent() is not None else None
        if element is None or element.tag != P:
            raise _mismatch(anchor)
        tables = [child for run in self.children(element) if run.tag == RUN for child in self.children(run)
                  if child.tag == TBL]
        if tables and tables[-1] is not table:
            raise ReceivedFileError(f"{where} cannot stand after {anchor}: the paragraph holding it holds a table "
                                    "after it; put it after that table")
        return edit, element.getparent(), _next_element(element), element, True

    def new_paragraph(self, block: Para, source: Para, clone, edit: PartEdit, where: str):
        """A paragraph built from *clone*: its attributes with a fresh id and no page or column
        break, without its controls, section settings or line cache, and without numbering when
        *block* shows no label and *source* does; its runs from *block*, a span equal to one of
        the clone's run groups written as copies of those runs."""
        attributes = dict(clone.attrib)
        attributes.update({"id": self.fresh_id(edit), "pageBreak": "0", "columnBreak": "0"})
        if not block.label and source.label:
            attributes["paraPrIDRef"] = self.unnumbered(clone.get("paraPrIDRef"), where)
        paragraph = clone.makeelement(P, attributes)
        found = self.layout(source)
        plan: list[tuple] = []
        used: set[int] = set()
        for entry in _spans(block.items):
            if entry[0] == "item":
                raise ReceivedFileError(f"{where}: its item {shown(entry[1])} cannot be added")
            _, run, pieces = entry
            unit = found.groups.get(run) if run is not None else None
            if run is not None and unit is None and run not in found.stretches:
                raise ReceivedFileError(f"{where}: run {shown(run)} is not a run of the received paragraph; write its "
                                        "text without data-run")
            if unit is not None and id(unit) not in used and unit.pieces == pieces:
                plan.append(("copy", unit))
                used.add(id(unit))
            else:
                plan.append(("new", pieces))
        first = found.runs[0].get("charPrIDRef") if found.runs else self.style_char(clone)
        names = self.run_refs(found)
        for step in plan:
            if step[0] == "copy":
                for run in step[1].atoms:
                    paragraph.append(_detached(run))
            else:
                for run in self.new_runs([(piece, names.get(piece.run, first), piece.run not in names)
                                          for piece in step[1]], paragraph, where):
                    paragraph.append(run)
        if not any(child.tag == RUN for child in paragraph):
            # An empty run sets the line's size and what the owner types there takes its shape:
            # the source's without strike, shade or effects, as typed text.
            plain = replace(self.marks_of(first), strike=False, highlight=None)
            run = paragraph.makeelement(RUN, {"charPrIDRef": self.char_ref(first, plain, where, "", typed=True)})
            run.append(run.makeelement(T, {}))
            paragraph.append(run)
        return paragraph

    def table_rows(self, edit: PartEdit, table) -> tuple[list, dict]:
        """The table's own rows and each one's place, found once."""
        if table not in self.tables:
            rows = [child for child in self.children(table) if child.tag == TR]
            self.tables[table] = (edit, rows, {row: n for n, row in enumerate(rows)})
        return self.tables[table][1], self.tables[table][2]

    def row_spans(self, table, rows: list) -> list[tuple[int, int, str]]:
        """Each cell of the table spanning more than one row: (its row's place, its rowSpan, its
        address)."""
        found = []
        for n, row in enumerate(rows):
            for k, cell in enumerate(child for child in self.children(row) if child.tag == TC):
                span = cell.find(_q("cellSpan"))
                count = _integer(span.get("rowSpan")) if span is not None else 1
                if count is not None and count > 1:
                    found.append((n, count, f"{self.address_of(row)}/{self.children(row).index(cell)}"))
        return found

    def address_of(self, element) -> str:
        from html_mcp_web.received.address import path_of

        part = next(name for name, edit in self.edits.items() if edit.root is element.getroottree().getroot())
        return self.address(part, path_of(element))

    def add_row(self, row: Row, source: Row, anchor: str | None, key: str, received: list) -> None:
        self.events.append(("added", "row", source.src, anchor, block_text(row), key))
        where = label("row", None, block_text(row))
        edit, table = self.element(key, TBL)
        _, clone = self.element(source.src, TR)
        rows, places = self.table_rows(edit, table)
        spans = self.row_spans(table, rows)
        at = places[clone]
        crossing = next((name for start, count, name in spans if start <= at < start + count), None)
        if crossing is not None:
            raise ReceivedFileError(f"{where} cannot be cloned from row {source.src}: cell {crossing} spans rows")
        if anchor is None:
            place, before = 0, rows[0] if rows else None
        else:
            _, anchor_row = self.element(anchor, TR)
            place, before = places[anchor_row] + 1, _next_element(anchor_row)
        crossing = next((name for start, count, name in spans if start < place < start + count), None)
        if crossing is not None:
            spot = f"after row {anchor}" if anchor is not None else f"first in table {key}"
            raise ReceivedFileError(f"{where} cannot go {spot}: cell {crossing} spans rows across that place")
        holder = self.row_paragraph(rows, place)
        if holder is not None:
            self.refuse_inside(edit, holder[0], where, at_end=holder[1])
        cells = [child for child in self.children(clone) if child.tag == TC]
        if len(cells) != len(row.cells):
            raise ReceivedFileError(f"{where} has {len(row.cells)} cells where row {source.src} has {len(cells)}")
        new = clone.makeelement(TR, dict(clone.attrib))
        for cell, content_cell, received_cell in zip(cells, row.cells, source.cells):
            built = cell.makeelement(TC, dict(cell.attrib))
            paragraphs = {block.src: block for block in received_cell.blocks if isinstance(block, Para)}
            first = next(iter(paragraphs.values()), None)
            if first is None:
                raise ReceivedFileError(f"{where}: cell {received_cell.src} of row {source.src} holds no paragraph to "
                                        "copy")
            for child in self.children(cell):
                if child.tag == SUBLIST:
                    sublist = child.makeelement(SUBLIST, dict(child.attrib))
                    for block in content_cell.blocks or [Para(None, first.style, [], "", "")]:
                        clone_para = paragraphs.get(block.src, first)
                        _, clone_element = self.element(clone_para.src, P)
                        sublist.append(self.new_paragraph(block, clone_para, clone_element, edit, where))
                    built.append(sublist)
                else:
                    built.append(_detached(child))
            new.append(built)
        self.uncache(edit, table, own=False)

        def apply() -> None:
            if before is None:
                table.append(new)
            else:
                before.addprevious(new)
            edit.added(new)

        self.inserts.append(apply)

    @staticmethod
    def row_paragraph(rows: list, place: int):
        """The paragraph whose tracked-change state a row put at *place* takes: the last of the
        row before (at its end), else the first of the row after (at its start)."""
        if place:
            found = list(rows[place - 1].iter(P))
            return (found[-1], True) if found else None
        found = next(rows[0].iter(P), None) if rows else None
        return (found, False) if found is not None else None

    def renumber(self, edit: PartEdit, table, places: dict) -> None:
        """Each received row's cells' rowAddr moved by the rows added and deleted before it, a new
        row's set to its place, the table's rowCnt and its cell zones with them."""
        rows = [child for child in table if child.tag == TR]
        final: dict[int, int] = {}
        for n, row in enumerate(rows):
            cells = [child for child in row if child.tag == TC]
            if row in places:
                final[places[row]] = n
                shift = n - places[row]
                if not shift:
                    continue
                for cell in cells:
                    address = cell.find(_q("cellAddr"))
                    value = _integer(address.get("rowAddr")) if address is not None else None
                    if value is None:
                        raise _mismatch(self.address_of(cell))
                    address.set("rowAddr", str(value + shift))
                    edit.retagged(address)
            else:
                for cell in cells:
                    address = cell.find(_q("cellAddr"))
                    if address is not None:
                        address.set("rowAddr", str(n))
        if table.get("rowCnt") is not None and _integer(table.get("rowCnt")) != len(rows):
            table.set("rowCnt", str(len(rows)))
            edit.retagged(table)
        zones = table.find(_CELL_ZONE)
        for zone in zones.findall(_q("cellzone")) if zones is not None else []:
            start, end = _integer(zone.get("startRowAddr")), _integer(zone.get("endRowAddr"))
            if start is None or end is None:
                raise _mismatch(self.address_of(zone))
            kept = [final[n] for n in range(start, end + 1) if n in final]
            if not kept:
                raise ReceivedFileError(f"table {self.address_of(table)}: every row of its cell zone over rows "
                                        f"{start} to {end} was deleted; keep one or delete the table")
            if (kept[0], kept[-1]) != (start, end):
                zone.set("startRowAddr", str(kept[0]))
                zone.set("endRowAddr", str(kept[-1]))
                edit.retagged(zone)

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
        if isinstance(gone, Row):
            edit, element = self.element(gone.src, TR)
            table = element.getparent()
            rows, places = self.table_rows(edit, table)
            at = places[element]
            crossing = next((cell for start, count, cell in self.row_spans(table, rows) if start <= at < start + count),
                            None)
            if crossing is not None:
                raise ReceivedFileError(f"{name} cannot be deleted: cell {crossing} spans rows across it")
            for paragraph in element.iter(P):
                self.refuse_inside(edit, paragraph, name)
            self.uncache(edit, table, own=False)
            self.remove(edit, element)
            return
        if isinstance(gone, TableBlock):
            edit, element = self.element(gone.src, TBL)
            paragraph = element.getparent().getparent() if element.getparent() is not None else None
            if paragraph is None or paragraph.tag != P:
                raise _mismatch(gone.src)
            if gone.src in self.shown_items:
                raise ReceivedFileError(f"{name} cannot be deleted: paragraph "
                                        f"{self.address_of(paragraph)} shows it as a locked item beside its text")
            self.refuse_inside(edit, paragraph, name)
            # A table inside a tracked range opened in its own paragraph: its first cell paragraph
            # starts inside the range, though the paragraph holding it does not.
            inner = next(element.iter(P), None)
            if inner is not None:
                self.refuse_inside(edit, inner, name)
            self.uncache(edit, paragraph)
            self.held_tables.setdefault(paragraph, (edit, [], name))[1].append(element)
            return
        edit, element = self.element(gone.src, P)
        self.refuse_inside(edit, element, name)
        if any(story_ctrl(child) for run in self.children(element) if run.tag == RUN for child in self.children(run)):
            raise ReceivedFileError(f"{name} cannot be deleted: it holds the section's header or footer; clear its "
                                    "text instead")
        holder = element.getparent()
        if holder.tag == SUBLIST:
            self.sublists[holder] = (f"{name} cannot be deleted: it is the last paragraph of "
                                     f"{'cell' if holder.getparent().tag == TC else 'the story'} {key}, which Hangul "
                                     "needs; clear its text instead")
            self.uncache(edit, holder, own=False)
        self.remove(edit, element)

    def delete_tables(self, paragraph, edit: PartEdit, tables: list, name: str) -> None:
        """Deleted tables of one paragraph the page does not show: the paragraph goes with them
        when it holds nothing else; only they go when it holds another table, so the page still
        does not show it; else it would stay as an empty paragraph the page does not show."""
        if self.holds_only(paragraph, tables):
            self.remove(edit, paragraph)
            if paragraph.getparent().tag == SUBLIST:
                self.sublists[paragraph.getparent()] = (f"{name} cannot be deleted with the paragraph holding it: "
                                                        "that is the last paragraph of its cell")
        elif any(child.tag == TBL and child not in tables for run in self.children(paragraph) if run.tag == RUN
                 for child in self.children(run)):
            for table in tables:
                self.remove(edit, table)
        elif next(paragraph.iter(*_TRACKED), None) is not None:
            raise ReceivedFileError(f"{name} cannot be deleted: paragraph {self.address_of(paragraph)} holding it holds "
                                    "another author's tracked change, which would stay as a paragraph the page does "
                                    "not show; accept or reject the change in Hangul first")
        else:
            raise ReceivedFileError(f"{name} cannot be deleted: paragraph {self.address_of(paragraph)} holding it "
                                    "holds what the page does not show (a header, a footer or a control), which "
                                    "would stay as an empty paragraph; keep the table")

    def holds_only(self, paragraph, tables: list) -> bool:
        """Whether the paragraph holds nothing but *tables*, runs, empty hp:t and its line cache."""
        for child in self.children(paragraph):
            if child.tag == LINESEGS:
                continue
            if child.tag != RUN:
                return False
            for kid in self.children(child):
                if kid in tables:
                    continue
                if kid.tag != T or kid.text or len(kid):
                    return False
        return True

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
                    return f"{'checkbox' if item.kind == 'checkbox' else 'field'} {item.src}"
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
        edit, paragraph = self.element(holder.src, P)
        self.refuse_inside(edit, paragraph, where)
        _, element = self.resolve(src)
        if isinstance(value, bool):
            if element.tag != _q("checkBtn"):
                raise _mismatch(src)

            def apply_box() -> None:
                element.set("value", "CHECKED" if value else "UNCHECKED")
                edit.retagged(element)

            self.fills.append(apply_box)
            return
        if "\t" in value or "\n" in value:
            raise ReceivedFileError(f"{where}: a 누름틀 holds no tab or line break; write its value on one line "
                                    "without tabs")
        found = self.layout(holder)
        atoms = found.items[src].atoms
        begin = ctrl_only(atoms[0], "fieldBegin")
        between = atoms[1:-1]
        if begin is None or any(not pure_t(atom) for atom in between):
            raise _mismatch(src)
        start_run = atoms[0].getparent()
        first = between[0] if between else None
        if first is None or first.getparent() is start_run:
            new = self.new_t(start_run, [Piece(Text(value), Marks(), None)]) if value else None
            following = _next_element(atoms[0])
            spot = ("before", following) if following is not None else ("in", start_run)
        else:
            run = first.getparent()
            new = run.makeelement(RUN, {"charPrIDRef": run.get("charPrIDRef", "0")}) if value else None
            if new is not None:
                new.append(self.new_t(new, [Piece(Text(value), Marks(), None)]))
            spot = ("before", run)
        gone = []
        for run in dict.fromkeys(atom.getparent() for atom in between):
            inside = [atom for atom in between if atom.getparent() is run]
            gone += [run] if len(inside) == len(self.children(run)) else inside
        dirty = bool(value) and begin.get("dirty") != "1"
        self.uncache(edit, paragraph)

        def apply_text() -> None:
            if new is not None:
                if spot[0] == "before":
                    spot[1].addprevious(new)
                else:
                    spot[1].append(new)
                edit.added(new)
            for element in gone:
                edit.remove(element)
            if dirty:
                begin.set("dirty", "1")
                edit.retagged(begin)

        self.fills.append(apply_text)
