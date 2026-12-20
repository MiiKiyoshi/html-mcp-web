"""What an agent changed in an imported document: its content compared with the HTML the import wrote.

The export writes back exactly what this reports, so the comparison leans one way: an edit it
called unchanged would be lost, while a block it called changed for nothing is only rewritten.
Blocks are compared per container (the body, the header, the footer, each cell; rows per
table) by their addresses:

- A received block keeps its place: the blocks kept are a longest run in received order, and a
  block outside it is an error ("moved"), as is an address from another container.
- A block without an address, or a later copy of a kept one, is added. Its src is the received
  block it is cloned from: the copy's own address, else the nearest received paragraph (or row)
  before it in its container, else the one after it; its anchor is the received block it
  follows (None: first in its container, the container named by Change.container).
- A received block whose address is gone is deleted.
- A paragraph is changed when its text, looks or runs differ; its own format (style) cannot.
- Locked items and fields are compared on their own: each is kept once, in its paragraph and
  received order. A field's value is a change of its own; an edited locked item is marked
  (locked_edited, locked_errors) for the page and refused by the export.

This module imports no lxml.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field

from html_mcp_web.received.markup import (
    Content, Field, Locked, Para, Piece, Row, Story, TableBlock, block_text, frame, label, locked_text, read_content)
from html_mcp_web.received.package import ReceivedFileError, shown

MOVED = ("{where}: {label} moved; an imported document keeps its blocks in their received order: delete it and "
         "write it again where it belongs")
STYLE = ("{where}: {label}: its alignment, indent or spacing changed; an imported paragraph keeps the received "
         "paragraph's format")
SHAPE = "{where}: {label}: its cells changed shape; an imported table keeps its columns and merges"


@dataclass
class Change:
    """kind: changed, added or deleted; what: paragraph, row, table, field or checkbox.

    For an added block, src is the received block it is cloned from and anchor the received
    block it follows (None: first in its container). container is the address of the story,
    cell or table the block stands in (None: the body, and for a field or checkbox change)."""

    kind: str
    what: str
    src: str | None
    anchor: str | None
    text: str
    container: str | None = None


@dataclass
class Diff:
    """unchanged holds the blocks, rows, cells and stories left as received, kept_items the
    locked items and fields, and received_runs the runs left as received in a paragraph that
    changed; the last two mark the page only, and a comparison of diffs leaves them out."""

    changes: list[Change]
    unchanged: set[str]
    locked_edited: set[str]
    errors: list[str]
    locked_errors: list[str] = field(default_factory=list)
    kept_items: set[str] = field(default_factory=set, compare=False)
    # The received paragraphs that are headings, which the patchers' walk takes too.
    headings: set[str] = field(default_factory=set, compare=False)
    received_runs: set[str] = field(default_factory=set, compare=False)


def compare(content_html: str, imported_html: str, headings=frozenset()) -> Diff:
    """The content's changes against the imported HTML, whose paragraphs at *headings* are
    headings. A content the reader refuses raises its ReceivedFileError."""
    imported = read_content(imported_html)
    return Compare(imported, headings).run(read_content(content_html))


def increasing(positions: list[tuple[int, int]]) -> set[int]:
    """The positions of a longest strictly increasing run of received indices; of equal indices
    the earliest is taken, so a later copy is the copy."""
    tails: list[int] = []
    keys: list[int] = []
    previous: list[int | None] = [None] * len(positions)
    for k, (_, index) in enumerate(positions):
        at = bisect_left(keys, index)
        if at < len(keys) and keys[at] == index:
            continue
        previous[k] = tails[at - 1] if at else None
        if at == len(tails):
            tails.append(k)
            keys.append(index)
        else:
            tails[at] = k
            keys[at] = index
    kept: set[int] = set()
    k = tails[-1] if tails else None
    while k is not None:
        kept.add(positions[k][0])
        k = previous[k]
    return kept


def _what(block) -> str:
    if isinstance(block, Para):
        return "paragraph"
    if isinstance(block, TableBlock):
        return "table"
    if isinstance(block, Row):
        return "row"
    return f"locked {block.kind}"


def _label(block) -> str:
    return label(_what(block), block.src, block_text(block))


def _item_name(item: Locked | Field) -> str:
    if isinstance(item, Locked):
        text = locked_text(item)
        return f"locked {item.kind} {item.src}" + (f' "{shown(text[:40], 200)}"' if text else "")
    if item.kind == "checkbox":
        return f"checkbox {item.src}"
    return f'field {item.src} "{shown(str(item.value)[:40], 200)}"'


def _paragraphs(blocks) -> list[Para]:
    found = []
    for block in blocks:
        if isinstance(block, Para):
            found.append(block)
        elif isinstance(block, TableBlock):
            for row in block.rows:
                for cell in row.cells:
                    found.extend(_paragraphs(cell.blocks))
    return found


def _runs(para: Para) -> dict[str, list[Piece]]:
    """The paragraph's pieces by the run they stand in."""
    runs: dict[str, list[Piece]] = {}
    for item in para.items:
        if isinstance(item, Piece) and item.run is not None:
            runs.setdefault(item.run, []).append(item)
    return runs


def paragraph_source(pos: int, blocks: list, received_at: dict[int, int], received: list,
                     headings: set[str]) -> tuple[Para | None, Para | None]:
    """The received paragraph a new paragraph at *pos* is cloned from (C9), and the heading it
    follows when it has none: the nearest kept paragraph before it, else after it; after a
    heading, the nearest after it that is no heading, so a new paragraph there is body text."""
    def kept(at: int) -> Para | None:
        found = received[received_at[at]] if at in received_at else None
        return found if isinstance(found, Para) else None

    prior = next((found for at in range(pos - 1, -1, -1) if (found := kept(at)) is not None), None)
    later = [found for at in range(pos + 1, len(blocks)) if (found := kept(at)) is not None]
    if prior is None:
        return (later[0] if later else None), None
    if prior.src not in headings:
        return prior, None
    body = next((found for found in later if found.src not in headings), None)
    return body, None if body is not None else prior


def _stories(content: Content) -> list[Story]:
    return [story for story in (content.header, content.body, content.footer) if story is not None]


class Compare:
    def __init__(self, imported: Content, headings=frozenset()) -> None:
        self.imported = imported
        # The received paragraphs that are headings, which a new paragraph after one is not cloned from.
        self.headings = set(headings)
        self.diff = Diff([], set(), set(), [], [], headings=self.headings)
        self.addresses: set[str] = set()
        # The container each received block or row was received in.
        self.homes: dict[str, str | None] = {}
        for story in _stories(imported):
            if story.src is not None:
                self.address(story.src)
            self.index(story.blocks, story.src)
        # The containers each address stands in, in the content.
        self.present: dict[str, set[str | None]] = {}
        # Content paragraphs kept in place, by id, with the imported paragraph they stand for.
        self.kept: dict[int, Para] = {}

    def address(self, src: str) -> None:
        if src in self.addresses:
            raise ReceivedFileError(f"the imported HTML repeats {shown(src)}; import the file again")
        self.addresses.add(src)

    def index(self, blocks, key: str | None) -> None:
        for block in blocks:
            self.address(block.src)
            self.homes[block.src] = key
            if isinstance(block, TableBlock):
                for row in block.rows:
                    self.address(row.src)
                    self.homes[row.src] = block.src
                    for cell in row.cells:
                        self.address(cell.src)
                        self.index(cell.blocks, cell.src)

    def place(self, blocks, key: str | None) -> None:
        for block in blocks:
            if block.src is not None:
                self.present.setdefault(block.src, set()).add(key)
            if isinstance(block, TableBlock):
                for row in block.rows:
                    if row.src is not None:
                        self.present.setdefault(row.src, set()).add(block.src)
                    for cell in row.cells:
                        self.place(cell.blocks, cell.src)

    def error(self, message: str) -> None:
        self.diff.errors.append(message)

    def run(self, content: Content) -> Diff:
        for story in _stories(content):
            self.place(story.blocks, story.src)
        if content.look != self.imported.look:
            self.error(f'the page setting changed (body data-look="{shown(content.look, 80)}"); a received file keeps '
                       f'its defaults: restore data-look="{self.imported.look}"')
        if content.page != self.imported.page:
            self.error(f'the page setting changed (body data-page="{shown(content.page, 80)}"); a received file keeps '
                       f'its page size and margins: restore data-page="{self.imported.page}"')
        self.story("header", content.header, self.imported.header)
        self.container("the body", None, content.body.blocks, self.imported.body.blocks)
        self.story("footer", content.footer, self.imported.footer)
        self.anchored(content)
        return self.diff

    def story(self, name: str, story: Story | None, imported: Story | None) -> None:
        if story is None and imported is None:
            return
        if imported is None:
            self.error(f"the {name} {shown(story.src)} is not in the imported document; an imported document keeps "
                       "its received header and footer")
        elif story is None:
            self.error(f"the {name} {imported.src} was removed; an imported document keeps its header and footer")
        elif story.src != imported.src:
            self.error(f"the {name} {shown(story.src)} is not the received {name} {imported.src}")
        elif self.container(f"the {name} {imported.src}", imported.src, story.blocks, imported.blocks):
            self.diff.unchanged.add(imported.src)

    def container(self, where: str, key: str | None, blocks: list, received: list, rows: bool = False) -> bool:
        """Compare one container's blocks (or a table's rows) and say whether all are unchanged."""
        index = {block.src: n for n, block in enumerate(received)}
        positions: list[tuple[int, int]] = []
        moved: set[int] = set()
        same = len(blocks) == len(received)
        for pos, block in enumerate(blocks):
            if block.src is None:
                continue
            n = index.get(block.src)
            if n is None:
                same = False
                if block.src in self.homes and self.homes[block.src] in self.present.get(block.src, ()):
                    self.error(f"{where}: {_label(block)} is a copy of a block received in another place; remove "
                               "its data-src to write it as new")
                elif block.src in self.addresses:
                    self.error(MOVED.format(where=where, label=_label(block)))
                else:
                    self.error(f"{where}: {_label(block)} names no received block; remove its data-src to write it "
                               "as new")
            elif type(block) is not type(received[n]):
                same = False
                moved.add(n)
                self.error(f"{where}: {_label(block)} is no longer a {_what(received[n])}; an imported document "
                           "keeps its blocks as received")
            else:
                positions.append((pos, n))
        kept = increasing(positions)
        kept_indices = {n for pos, n in positions if pos in kept}
        for pos, n in positions:
            if pos not in kept and n not in kept_indices and n not in moved:
                moved.add(n)
                self.error(MOVED.format(where=where, label=_label(blocks[pos])))
        received_at = {pos: n for pos, n in positions if pos in kept}
        last = -1
        anchor = None
        for pos, block in enumerate(blocks):
            if pos in received_at:
                n = received_at[pos]
                for gone in range(last + 1, n):
                    same = False
                    self.deleted(where, key, received[gone], gone in moved)
                last = n
                same = self.pair(where, key, block, received[n]) and same
                anchor = block.src
            elif block.src is None or index.get(block.src) in kept_indices:
                same = False
                copied = received[index[block.src]] if block.src is not None else None
                if rows:
                    self.added_row(where, key, block, anchor, pos, blocks, received_at, received, copied)
                else:
                    self.added(where, key, block, anchor, pos, blocks, received_at, received, copied)
        for gone in range(last + 1, len(received)):
            same = False
            self.deleted(where, key, received[gone], gone in moved)
        return same

    def deleted(self, where: str, key: str | None, block, moved: bool) -> None:
        if moved:
            return
        if isinstance(block, Locked):
            self.error(f"{where}: {_label(block)} was removed; an imported document keeps its locked items")
        else:
            self.diff.changes.append(Change("deleted", _what(block), block.src, None, block_text(block), key))

    def source(self, pos: int, blocks: list, received_at: dict[int, int], received: list, kind: type):
        """The received block of *kind* a new block at *pos* is cloned from: the nearest kept one
        before it, else after it (C9)."""
        for step in (range(pos - 1, -1, -1), range(pos + 1, len(blocks))):
            for at in step:
                if at in received_at and isinstance(received[received_at[at]], kind):
                    return received[received_at[at]]
        return None

    def added(self, where: str, key: str | None, block, anchor: str | None, pos: int, blocks: list,
              received_at: dict[int, int], received: list, copied) -> None:
        if not isinstance(block, Para):
            what = "a table" if isinstance(block, TableBlock) else "a locked item"
            self.error(f"{where}: {_label(block)} is repeated; {what} cannot be added to an imported document; add "
                       "paragraphs or rows")
            return
        name = label("paragraph", None, block.text)
        source, heading = (copied, None) if copied is not None else paragraph_source(
            pos, blocks, received_at, received, self.headings)
        if heading is not None:
            self.error(f"{where}: {name} follows heading {heading.src}, and no paragraph after it in {where} is a "
                       "body paragraph to take its format from; put it after a paragraph that is not a heading")
            return
        if source is None:
            self.error(f"{where}: {name} has no received paragraph in {where} to take its format from; keep one of "
                       "the received paragraphs there")
        elif block.style != source.style:
            self.error(f'{where}: {name} takes its format from paragraph {source.src}, so its alignment, indent or '
                       f'spacing must be that paragraph\'s: style="{source.style}"')
        elif not self.label_fits(where, name, block, source):
            pass
        else:
            self.diff.changes.append(Change("added", "paragraph", source.src, anchor, block.text, key))

    def added_row(self, where: str, key: str | None, row: Row, anchor: str | None, pos: int, rows: list,
                  received_at: dict[int, int], received: list, copied) -> None:
        name = label("row", None, block_text(row))
        source = copied or self.source(pos, rows, received_at, received, Row)
        if source is None:
            self.error(f"{where}: {name} has no received row in {where} to take its format from; keep one of the "
                       "received rows there")
        elif [cell.span for cell in row.cells] != [cell.span for cell in source.cells]:
            self.error(SHAPE.format(where=where, label=f"{name} (cloned from row {source.src})"))
        elif self.new_cells(where, name, row, source):
            self.diff.changes.append(Change("added", "row", source.src, anchor, block_text(row), key))

    def new_cells(self, where: str, name: str, row: Row, source: Row) -> bool:
        """A new row's cells hold new paragraphs, or copies of the paragraphs of the source row's
        cell at their place, each in the format of the paragraph it is cloned from."""
        errors = len(self.diff.errors)
        for cell, received in zip(row.cells, source.cells):
            if cell.src is not None and cell.src != received.src:
                self.error(f"{where}: {name}: its cell {shown(cell.src)} is not the cell of row {source.src} at its "
                           "place; write a new row's cells without data-src")
                continue
            paragraphs = {block.src: block for block in received.blocks if isinstance(block, Para)}
            first = next(iter(paragraphs.values()), None)
            for block in cell.blocks:
                if block.src is not None and not (isinstance(block, Para) and block.src in paragraphs):
                    self.error(f"{where}: {name}: {_label(block)} cannot stand in a new row; write a new row's "
                               "paragraphs without data-src")
                    continue
                clone = paragraphs[block.src] if block.src is not None else first
                if clone is None:
                    self.error(f"{where}: {name}: cell {received.src} of row {source.src} holds no paragraph to take "
                               "a new paragraph's format from")
                elif block.style != clone.style:
                    self.error(f"{where}: {name}: {label('paragraph', None, block.text)} takes its format from "
                               f"paragraph {clone.src}, so its alignment, indent or spacing must be that paragraph's: "
                               f'style="{clone.style}"')
                else:
                    self.label_fits(f"{where}: {name}", label("paragraph", None, block.text), block, clone)
        return len(self.diff.errors) == errors

    def label_fits(self, where: str, name: str, block: Para, source: Para) -> bool:
        """A new paragraph shows a list label only when the paragraph it is cloned from has one,
        since the clone carries that paragraph's numbering and nothing else does."""
        if block.label and not source.label:
            self.error(f'{where}: {name}: its list label "{shown(block.label, 40)}" has no numbering to come from: '
                       f"paragraph {source.src}, whose format it takes, has none; remove the label")
            return False
        return True

    def pair(self, where: str, key: str | None, block, received) -> bool:
        if isinstance(block, Para):
            self.kept[id(block)] = received
            if block.style != received.style:
                self.error(STYLE.format(where=where, label=_label(received)))
                return False
            if block.label != received.label:
                if block.label:
                    self.error(f'{where}: {_label(received)}: its list label "{shown(block.label, 40)}" is not the '
                               f'received "{shown(received.label, 40)}"; the export keeps the received numbering: '
                               "undo the edit")
                else:
                    self.error(f'{where}: {_label(received)}: its list label "{shown(received.label, 40)}" was '
                               "removed; the export keeps the received numbering: restore "
                               f"<span data-label>{shown(received.label, 40)}</span>")
                return False
            changed = frame(block) != frame(received)
            if changed:
                self.diff.changes.append(Change("changed", "paragraph", block.src, None, block.text, key))
            same = not changed and block.canonical == received.canonical
            if not same:
                # The runs the edit left alone hold the sender's text, which the page's checks leave alone.
                runs = _runs(received)
                self.diff.received_runs.update(run for run, pieces in _runs(block).items() if runs.get(run) == pieces)
        elif isinstance(block, Locked):
            same = block.html == received.html
            if not same:
                self.diff.locked_edited.add(block.src)
                self.diff.locked_errors.append(f"{where}: {_label(received)} was edited; undo the edit: the export "
                                               "keeps it as received")
        elif isinstance(block, TableBlock):
            same = self.container(f"table {block.src}", block.src, block.rows, received.rows, rows=True)
        else:
            same = self.row(where, block, received)
        if same:
            self.diff.unchanged.add(block.src)
        return same

    def row(self, where: str, row: Row, received: Row) -> bool:
        if [cell.span for cell in row.cells] != [cell.span for cell in received.cells]:
            self.error(SHAPE.format(where=where, label=_label(received)))
            return False
        same = True
        for cell, received_cell in zip(row.cells, received.cells):
            if cell.src != received_cell.src:
                self.error(MOVED.format(where=where, label=label("cell", cell.src, block_text(cell))))
                same = False
                continue
            if self.container(f"cell {cell.src}", cell.src, cell.blocks, received_cell.blocks):
                self.diff.unchanged.add(cell.src)
            else:
                same = False
        return same

    def anchored(self, content: Content) -> None:
        """Each received locked item and field once, in its paragraph, in received order."""
        holders: dict[str, Para] = {}
        received: dict[str, Locked | Field] = {}
        for story in _stories(self.imported):
            for para in _paragraphs(story.blocks):
                for item in para.items:
                    if isinstance(item, (Locked, Field)):
                        if item.src in received:
                            raise ReceivedFileError(
                                f"the imported HTML repeats {shown(item.src)}; import the file again")
                        holders[item.src], received[item.src] = para, item
        found: dict[str, list[tuple[Para, Locked | Field]]] = {}
        for story in _stories(content):
            for para in _paragraphs(story.blocks):
                for item in para.items:
                    if isinstance(item, (Locked, Field)):
                        if item.src not in received:
                            self.error(f"{label('paragraph', para.src, para.text)}: its {_item_name(item)} is not a "
                                       "received item; a new one cannot be added to an imported document")
                        found.setdefault(item.src, []).append((para, item))
        placed: dict[str, Locked | Field] = {}
        for src, item in received.items():
            holder = holders[src]
            where = label("paragraph", holder.src, holder.text)
            occurrences = found.get(src, [])
            if not occurrences:
                self.error(f"{where}: its {_item_name(item)} was removed; an imported document keeps its locked items "
                           "and fields: undo the removal")
            elif len(occurrences) > 1:
                self.error(f"{where}: its {_item_name(item)} is repeated; an imported document keeps each locked item "
                           "and field once")
            elif self.kept.get(id(occurrences[0][0])) is not holder:
                self.error(f"{where}: its {_item_name(item)} moved out of the paragraph; an imported document keeps "
                           "its locked items and fields where they were received")
            else:
                placed[src] = occurrences[0][1]
        for para in [p for story in _stories(content) for p in _paragraphs(story.blocks)]:
            holder = self.kept.get(id(para))
            if holder is None:
                continue
            order = [item.src for item in para.items if isinstance(item, (Locked, Field)) and item.src in placed]
            expected = [item.src for item in holder.items if isinstance(item, (Locked, Field)) and item.src in placed]
            if order != expected:
                first = next(src for src, want in zip(order, expected) if src != want)
                self.error(f"{label('paragraph', holder.src, holder.text)}: its {_item_name(received[first])} moved; "
                           "an imported document keeps its locked items and fields in their received order")
        for src, item in placed.items():
            was = received[src]
            holder = holders[src]
            where = label("paragraph", holder.src, holder.text)
            if isinstance(item, Locked) != isinstance(was, Locked):
                self.error(f"{where}: its {_item_name(was)} became {'a locked item' if isinstance(item, Locked) else 'a field'}"
                           "; an imported document keeps each locked item and field as received: undo the change")
            elif isinstance(item, Locked):
                if item.html != was.html:
                    self.diff.locked_edited.add(src)
                    self.diff.locked_errors.append(f"{where}: its {_item_name(was)} was edited; undo the edit: the "
                                                   "export keeps it as received")
                else:
                    self.diff.kept_items.add(src)
            elif (item.kind, item.name, item.placeholder, item.choices, item.caption) != (
                    was.kind, was.name, was.placeholder, was.choices, was.caption):
                self.error(f"{where}: its {_item_name(was)} changed its name, caption, placeholder or choices; an imported "
                           "field keeps its received definition")
            elif item.value != was.value:
                text = ("checked" if item.value else "unchecked") if item.kind == "checkbox" else item.value
                what = "checkbox" if item.kind == "checkbox" else "field"
                self.diff.changes.append(Change("changed", what, src, None, text))
            else:
                self.diff.kept_items.add(src)
