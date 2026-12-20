"""Write changed elements into a received XML part, every other byte staying as received.

The caller edits the tree PartEdit parsed and says what it did: an element changed (written
whole), retagged (only its start tag changes), added or removed. to_bytes serialises the
edited tree once, finds each element's bytes in the received part and in the serialisation by
its path, and replaces only the edited places in the received bytes. The result must be the
edited tree as canonical XML, or nothing is written. Canonical XML does not see a namespace
declaration that is in scope but not used by a name, such as one Word names only in
mc:Ignorable; the check cannot catch one lost, but no edit loses one, since unchanged bytes
stay as received and lxml writes an element with the declarations it holds.

Positions are byte offsets. An element's span runs from its "<" to the ">" that ends it; a
start tag ends at the first ">" outside a quoted attribute value.
"""
from __future__ import annotations

import re
import xml.parsers.expat
from dataclasses import dataclass
from typing import TYPE_CHECKING

from html_mcp_web.received.package import ReceivedFileError, parse_xml, shown

if TYPE_CHECKING:
    from lxml import etree

_START_TAG = re.compile(rb"""[^>"']*(?:(?:"[^"]*"|'[^']*')[^>"']*)*>""")
_CDATA = b"<![CDATA["


@dataclass(frozen=True, slots=True)
class Span:
    """The bytes of an element: data[start:end], its start tag ending at tag_end. A start tag
    written "<x/>" is the whole element, so tag_end == end."""

    start: int
    tag_end: int
    end: int


def element_spans(data: bytes, wanted: set[tuple[int, ...]] | None = None) -> dict[tuple[int, ...], Span]:
    """Each element of the XML bytes *data* by its path of element children, in one expat pass;
    with *wanted*, only the elements at those paths.

    Expat reports an end event after a "<x/>" tag but at the "<" of an end tag, so the end of an
    element is found from its start tag and, for one with an end tag, the ">" after that event."""
    parser = xml.parsers.expat.ParserCreate("UTF-8")
    spans: dict[tuple[int, ...], Span] = {}
    on_the_way = None if wanted is None else {path[:depth] for path in wanted for depth in range(len(path) + 1)}
    # Each open element: its path, its start, the end of its start tag and how many element
    # children it has had; None for one neither wanted nor holding a wanted element.
    open_elements: list[list | None] = []

    def start(name, attributes):
        if open_elements:
            parent = open_elements[-1]
            if parent is None:
                open_elements.append(None)
                return
            path = parent[0] + (parent[3],)
            parent[3] += 1
        else:
            path = ()
        if on_the_way is not None and path not in on_the_way:
            open_elements.append(None)
            return
        begin = parser.CurrentByteIndex
        tag = _START_TAG.match(data, begin + 1)
        if tag is None:
            raise ValueError(f"no start tag at byte {begin}")
        open_elements.append([path, begin, tag.end(), 0])

    def end(name):
        entry = open_elements.pop()
        if entry is None or wanted is not None and entry[0] not in wanted:
            return
        path, begin, tag_end, _ = entry
        closing = tag_end if data[tag_end - 2:tag_end] == b"/>" else data.index(b">", parser.CurrentByteIndex) + 1
        spans[path] = Span(begin, tag_end, closing)

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.Parse(data, True)
    return spans


def _element_paths(root: etree._Element) -> dict[etree._Element, tuple[int, ...]]:
    """Every element under *root*, *root* included, by its path of element children, in one walk."""
    from lxml import etree

    paths = {root: ()}
    for element in root.iter(etree.Element):
        index = 0
        for child in element:
            if isinstance(child.tag, str):
                paths[child] = paths[element] + (index,)
                index += 1
    return paths


def _paths_in(root: etree._Element, elements) -> dict[etree._Element, tuple[int, ...]]:
    """The paths of *elements*, all under *root*, each parent's children indexed once."""
    from html_mcp_web.received.address import element_children

    indexes: dict[etree._Element, dict[etree._Element, int]] = {}
    paths = {}
    for element in elements:
        steps, node = [], element
        while node is not root:
            parent = node.getparent()
            if parent not in indexes:
                indexes[parent] = {child: index for index, child in enumerate(element_children(parent))}
            steps.append(indexes[parent][node])
            node = parent
        paths[element] = tuple(reversed(steps))
    return paths


def _element_only(element: etree._Element, method: str) -> None:
    if not isinstance(element.tag, str):
        raise TypeError(f"PartEdit.{method} takes an element, not a comment or processing instruction")


def _next_markup(data: bytes, position: int) -> int:
    """The first "<" at or after *position* that does not open a CDATA section: where the text
    after an element ends."""
    while data.startswith(_CDATA, index := data.index(b"<", position)):
        position = data.index(b"]]>", index) + 3
    return index


def _end_tag(data: bytes, span: Span) -> int:
    """Where the end tag of an element that has one starts; an end tag holds no other "<"."""
    return data.rindex(b"<", span.tag_end, span.end)


class PartEdit:
    """A received XML part to edit: change the tree at .root and record each edit."""

    def __init__(self, data: bytes, part: str):
        self.data = data
        self.part = part
        self.root = parse_xml(data, part)
        self._old = _element_paths(self.root)
        self._changed: dict[etree._Element, None] = {}
        self._retagged: dict[etree._Element, None] = {}
        # Each added element and the received element it goes before, None for its parent's end.
        self._added: dict[etree._Element, etree._Element | None] = {}
        # Each removed received element and whether its tail is now held by an added element.
        self._removed: dict[etree._Element, bool] = {}
        # Each element whose tail ends in received tails moved onto it: how many characters at
        # the end of its tail they are and the removed elements they came from.
        self._holds: dict[etree._Element, tuple[int, list[etree._Element]]] = {}

    def received_path(self, element: etree._Element) -> tuple[int, ...] | None:
        """The path *element* had in the received part, or None for an element the caller made."""
        return self._old.get(element)

    def changed(self, element: etree._Element) -> None:
        """The element is written whole."""
        _element_only(element, "changed")
        self._changed[element] = None

    def retagged(self, element: etree._Element) -> None:
        """Only the element's start tag changed."""
        _element_only(element, "retagged")
        self._retagged[element] = None

    def added(self, element: etree._Element) -> None:
        """The caller inserted *element*. It goes before the next received sibling element, which
        is found now since that sibling may be removed later."""
        anchor = None
        sibling = element.getnext()
        while sibling is not None:
            if sibling in self._old:
                anchor = sibling
                break
            if sibling in self._added:
                anchor = self._added[sibling]
                break
            sibling = sibling.getnext()
        self._added[element] = anchor

    def remove(self, element: etree._Element) -> None:
        """Detach *element*. Received text in its tail would be dropped with it by lxml, so it is
        moved onto the node before, leaving the detached element without it; an added element's
        own tail goes with it."""
        parent = element.getparent()
        previous = element.getprevious()
        # The received text that moves on: the whole tail of a received element, which may end in
        # tails moved onto it before; only the held end of an added element's.
        length, holders = self._holds.pop(element, (0, []))
        tail = element.tail or ""
        if element in self._added:
            del self._added[element]
        elif element in self._old:
            length, holders = len(tail), [element, *holders]
        moved = tail[len(tail) - length:] if length else ""
        if moved:
            if previous is None:
                parent.text = (parent.text or "") + moved
            else:
                previous.tail = (previous.tail or "") + moved
            element.tail = tail[:len(tail) - length] or None
            if previous is not None:
                earlier, held_before = self._holds.get(previous, (0, []))
                self._holds[previous] = (earlier + len(moved), held_before + holders)
        # Text moved onto an added element is written with it, so the received copy is cut;
        # moved onto a received node, the received copy stays where it was.
        held = previous is not None and previous in self._added
        for holder in holders:
            self._removed[holder] = held
        parent.remove(element)

    def to_bytes(self) -> bytes:
        """The received bytes with the edits written in; ReceivedFileError if the result is not
        the edited tree."""
        from lxml import etree

        try:
            out = self._spliced()
        except ReceivedFileError:
            raise
        except (xml.parsers.expat.ExpatError, KeyError, ValueError) as error:
            # Expat is not libxml2: bytes lxml read that expat or the scans here cannot, or whose
            # elements they count differently, are refused.
            raise self._differs() from error

        try:
            patched = parse_xml(out, self.part)
        except ReceivedFileError as error:
            if isinstance(error.__cause__, etree.XMLSyntaxError):
                raise self._differs() from error
            raise
        if etree.tostring(patched, method="c14n2") != etree.tostring(self.root, method="c14n2"):
            raise self._differs()
        return out

    def _attached(self, element: etree._Element) -> bool:
        while (parent := element.getparent()) is not None:
            element = parent
        return element is self.root

    def _spliced(self) -> bytes:
        """The received bytes with the edits written in, unchecked."""
        from lxml import etree

        data, old = self.data, self._old
        new = etree.tostring(self.root, encoding="UTF-8")
        changed = {element: None for element in self._changed if element in old and self._attached(element)}
        retags = [element for element in self._retagged if element in old and self._attached(element)]
        added = [element for element in self._added if self._attached(element)]
        ends = [element.getparent() for element in added
                if self._added[element] is None and element.getparent() in old]
        # Spans are found only for the elements the edits name, the places they go and their parents.
        new_paths = _paths_in(self.root, [*changed, *retags, *added, *ends])
        old_paths = {old[element] for element in [*changed, *retags, *ends, *self._removed]}
        old_paths |= {old[anchor] for anchor in self._added.values() if anchor is not None}
        old_spans, new_spans = element_spans(data, old_paths), element_spans(new, set(new_paths.values()))

        def received(element):
            return old_spans[old[element]]

        def written(element):
            return new_spans[new_paths[element]]

        retagged = []
        for element in retags:
            before, after = received(element), written(element)
            if (before.tag_end == before.end) != (after.tag_end == after.end):
                changed[element] = None
            else:
                retagged.append(element)
        for parent in ends:
            span = received(parent)
            if span.tag_end == span.end:
                changed[parent] = None

        def carried(element):
            """Whether an outer edit writes this element: an ancestor changed or added."""
            parent = element.getparent()
            while parent is not None:
                if parent in changed or parent not in old:
                    return True
                parent = parent.getparent()
            return False

        edits: list[tuple[int, int, bytes]] = []
        for element in changed:
            if not carried(element):
                before, after = received(element), written(element)
                edits.append((before.start, before.end, new[after.start:after.end]))
        for element in retagged:
            if element not in changed and not carried(element):
                before, after = received(element), written(element)
                edits.append((before.start, before.tag_end, new[after.start:after.tag_end]))
        outer = {old[element] for element in changed} | {old[element] for element in self._removed}
        for element, with_tail in self._removed.items():
            path = old[element]
            if any(path[:depth] in outer for depth in range(len(path))):
                continue
            span = old_spans[path]
            edits.append((span.start, _next_markup(data, span.end) if with_tail else span.end, b""))
        runs: dict[object, list[etree._Element]] = {}
        for element in added:
            if not carried(element):
                anchor = self._added[element]
                runs.setdefault(anchor if anchor is not None else ("end", element.getparent()), []).append(element)
        for key, elements in runs.items():
            position = received(key).start if not isinstance(key, tuple) else _end_tag(data, received(key[1]))
            elements.sort(key=lambda element: written(element).start)
            # Each added element is written with its tail, the text between it and the next node.
            edits.append((position, position, b"".join(
                new[written(element).start:_next_markup(new, written(element).end)] for element in elements)))

        edits.sort(key=lambda edit: (edit[0], edit[1]))
        pieces, cursor = [], 0
        for start, end, replacement in edits:
            if start < cursor:
                raise self._differs()
            pieces += [data[cursor:start], replacement]
            cursor = end
        pieces.append(data[cursor:])
        return b"".join(pieces)

    def _differs(self) -> ReceivedFileError:
        return ReceivedFileError(f"the patched part {shown(self.part)} differs from the edit; nothing was written")
