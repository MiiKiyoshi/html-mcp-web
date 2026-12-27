"""What ONLYOFFICE saves, put into the form the splices take (save.py, pptx_save.py).

ONLYOFFICE writes a whole new package: every style, number, relationship and shape has another id, each
paragraph an empty property list, and what it cannot represent is gone. None of that is the owner's. Its two
outputs around an edit, n0 and n1, differ in what the owner did alone. So as_the_file() gives the received file
*o* itself for n0 and, for n1, *o* with that difference done on it: what n0 and n1 both have is *o*'s own
element, whatever the editor made of it; what is new is n1's, cleaned, its ids given as *o*'s. The splice then
judges and writes the change as any other editor's.

What stands for what is found anew at each save: *o* and n0 hold the same things in the same order, n0 and n1
are of one opening of the editor, which keeps the paragraphs' (w14:paraId) and shapes' ids it began with. Where
that does not hold the save is refused. *seen* is what the editor opened first in this session with its output
of it: what was deleted and is back is taken from there.
"""
from __future__ import annotations

import copy
import difflib
import io
import zipfile
from collections.abc import Callable, Hashable, Iterable

from lxml import etree

from html_mcp_web.received.package import ReceivedFileError

#: Past this many pairs the middle of two texts is taken as written anew: difflib's time grows with it.
_MOST_PAIRS = 4_000_000

Element = etree._Element


def as_the_file(o: bytes, n0: bytes, n1: bytes, seen: tuple[bytes, bytes] | None = None) -> bytes:
    """*o* with what the owner did between ONLYOFFICE's outputs *n0* and *n1*."""
    from html_mcp_web.received.package import sniff

    if sniff(o) == "pptx":
        from html_mcp_web.received.office_pptx import told
    else:
        from html_mcp_web.received.office_docx import told
    return told(o, n0, n1, seen)


def missing(o: bytes, n0: bytes) -> list[str]:
    """What the received file shows and ONLYOFFICE, whose output right after opening it is *n0*, does not."""
    from html_mcp_web.received.package import sniff

    if sniff(o) == "pptx":
        from html_mcp_web.received.office_pptx import lost
    else:
        from html_mcp_web.received.office_docx import lost
    return lost(o, n0)


def refuse(what: str) -> ReceivedFileError:
    return ReceivedFileError(f"{what}; nothing was written")


def kids(element: Element | None) -> list[Element]:
    return [] if element is None else [kid for kid in element if isinstance(kid.tag, str)]


def local(element: Element) -> str:
    return element.tag.rpartition("}")[2]


def pairs(a: list[Hashable], b: list[Hashable]) -> list[tuple[int, int]]:
    """The places of *a* and *b* that hold the same, in order."""
    start = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    end = 0
    while end < min(len(a), len(b)) - start and a[-1 - end] == b[-1 - end]:
        end += 1
    out = [(k, k) for k in range(start)]
    mid_a, mid_b = a[start:len(a) - end], b[start:len(b) - end]
    if mid_a and mid_b and len(mid_a) * len(mid_b) <= _MOST_PAIRS:
        for block in difflib.SequenceMatcher(None, mid_a, mid_b, autojunk=False).get_matching_blocks():
            out += [(start + block.a + k, start + block.b + k) for k in range(block.size)]
    return out + [(len(a) - end + k, len(b) - end + k) for k in range(end)]


def alike(a: list, b: list, *keys: Callable) -> list[tuple[int, int]]:
    """The places of the lists *a* and *b* that stand for each other: those the first of *keys* gives the
    same for, then, between them, those the next does."""
    found = [(-1, -1), *pairs([keys[0](one) for one in a], [keys[0](one) for one in b]), (len(a), len(b))]
    if len(keys) == 1:
        return found[1:-1]
    out: list[tuple[int, int]] = []
    for (i, j), (i2, j2) in zip(found, found[1:]):
        out += [(i + 1 + p, j + 1 + q) for p, q in alike(a[i + 1:i2], b[j + 1:j2], *keys[1:])]
        out.append((i2, j2))
    return out[:-1]


class Merge:
    """Three-way merges of what a format calls properties. *clean* gives an element's form for comparing;
    *key* tells two children of one list apart; *rank* gives the place the schema has for a child."""

    def __init__(self, clean: Callable[[Element], bytes], key: Callable[[Element], Hashable],
                 rank: Callable[[Element, Element], int], new: Callable[[Element], Element | None]):
        self.clean, self.key, self.rank, self.new = clean, key, rank, new

    def same(self, a: Element | None, b: Element | None) -> bool:
        blank = b""
        return a is b or (blank if a is None else self.clean(a)) == (blank if b is None else self.clean(b))

    def child(self, parent: Element, o: Element | None, n0: Element | None, n1: Element | None) -> Element | None:
        """*o*, a child of *parent* or None, with the change from *n0* to *n1* done in place."""
        if self.same(n0, n1):
            return o
        if n1 is None or not self.clean(n1):
            if o is not None:
                parent.remove(o)
            return None
        if o is None:
            made = self.new(n1)
            if made is not None:
                self.put(parent, made)
            return made
        if n0 is None:
            made = self.new(n1)
            if made is not None:
                made.tail = o.tail
                parent.replace(o, made)
            return made
        self.inside(o, n0, n1)
        return o

    def inside(self, o: Element, n0: Element, n1: Element) -> None:
        """The change from *n0* to *n1* done on *o* itself: its attributes, text and children."""
        fresh = self.new(n1)
        if fresh is None:
            return
        old = self.new(n0)
        before = {} if old is None else dict(old.attrib)
        for name in {*before, *fresh.attrib}:
            if before.get(name) != fresh.get(name):
                if fresh.get(name) is None:
                    o.attrib.pop(name, None)
                else:
                    o.set(name, fresh.get(name))
        if not len(n0) and not len(n1) and (n0.text or "") != (n1.text or ""):
            o.text = n1.text
        mine, was, now = ({self.key(kid): kid for kid in kids(side)} for side in (o, n0, n1))
        if any(len(found) != len(kids(side)) for found, side in ((was, n0), (now, n1), (mine, o))):
            # A list whose entries nothing tells apart, such as tab stops: taken whole.
            if [self.clean(kid) for kid in kids(n0)] != [self.clean(kid) for kid in kids(n1)]:
                o[:] = [copy.deepcopy(kid) for kid in fresh]
            return
        for name in dict.fromkeys([*was, *now]):
            self.child(o, mine.get(name), was.get(name), now.get(name))

    def put(self, parent: Element, made: Element) -> None:
        """*made* among the children of *parent*, where the schema has it."""
        rank = self.rank(parent, made)
        at = next((index for index, kid in enumerate(parent) if isinstance(kid.tag, str)
                   and self.rank(parent, kid) > rank), len(parent))
        parent.insert(at, made)


def spread(found: Iterable[tuple[Element, Element]]) -> dict[Element, Element]:
    return dict(found)


def packed(data: bytes, written: dict[str, bytes], gone: Iterable[str] = ()) -> bytes:
    """The package *data* with the parts *written*, those it lacks last, and without those *gone*."""
    out, gone = io.BytesIO(), set(gone)
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        names = set()
        for entry in source.infolist():
            names.add(entry.filename)
            if entry.filename not in gone:
                archive.writestr(entry, written.get(entry.filename, None) or source.read(entry), compresslevel=1)
        for name, part in written.items():
            if name not in names:
                archive.writestr(name, part)
    return out.getvalue()


def xml(root: Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
