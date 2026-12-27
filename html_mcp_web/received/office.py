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
import hashlib
import io
import posixpath
import re
import zipfile
from collections.abc import Callable, Hashable, Iterable

from urllib.parse import quote, unquote

from lxml import etree

from html_mcp_web.received.package import CONTENT_TYPES, Package, ReceivedFileError, parse_xml, sniff

#: Past this many pairs the middle of two texts is taken as written anew: difflib's time grows with it.
_MOST_PAIRS = 4_000_000

OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_RELS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
#: The parts that hold the owner's words, and what holds them there.
_SAYING = re.compile(r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml|ppt/(slides|notesSlides)/[^/]*\.xml")
_SAID = (f"{{{_W}}}t", f"{{{_W}}}sym", f"{{{_W}}}delText", f"{{{_W}}}fldChar", f"{{{_A}}}t", f"{{{_A}}}blip")

Element = etree._Element


def as_the_file(o: bytes, n0: bytes, n1: bytes, seen: tuple[bytes, bytes] | None = None) -> bytes:
    """*o* with what the owner did between ONLYOFFICE's outputs *n0* and *n1*."""
    if sniff(o) == "pptx":
        from html_mcp_web.received.office_pptx import told
    else:
        from html_mcp_web.received.office_docx import told
    made = told(o, n0, n1, seen)
    file, before, after, now = (_wordings(data) for data in (o, n0, n1, made))
    gone, new = before - after, after - before
    # Where the file says more than the editor, a slide's own number box say, what is due may stand beside it.
    lost = now != after if file == before else gone <= file and not all(
        any(one in said for said in now) for one in (file - gone) | new)
    if before != after and (now == file or lost):
        raise refuse("the editor changed words in a place html-mcp does not know")
    return made


def _wordings(data: bytes) -> set[str]:
    """What each part says, with a mark for a picture, without the spaces and what a field works out. A note whose
    place in the text is gone says nothing: the file keeps it, as Word does until it saves."""
    package = Package.open(data)
    out, placed = set(), set()
    if not package.main.startswith("ppt/"):
        placed = {(f"{{{_W}}}{local(one)[:-9]}", one.get(f"{{{_W}}}id")) for one in parse_xml(package.read(package.main), package.main).iter(
            f"{{{_W}}}footnoteReference", f"{{{_W}}}endnoteReference")}
    for name in package.names:
        if not _SAYING.fullmatch(name):
            continue
        said, fields = [], 0
        root = parse_xml(package.read(name), name)
        if local(root) in ("footnotes", "endnotes"):
            root[:] = [note for note in kids(root) if (note.tag, note.get(f"{{{_W}}}id")) in placed]
        for element in root.iter(*_SAID):
            kind = local(element)
            if kind == "fldChar":
                fields += {"begin": 1, "end": -1}.get(element.get(f"{{{_W}}}fldCharType"), 0)
            elif not fields and not any(local(one) in ("Fallback", "fld", "fldSimple") for one in element.iterancestors()):
                said.append("\ufffc" if kind == "blip" else "".join(((symbol(element) if kind == "sym" else element.text) or "").split()))
        out.add("".join(said))
    return out - {""}


def missing(o: bytes, n0: bytes) -> list[str]:
    """What the received file shows and ONLYOFFICE, whose output right after opening it is *n0*, does not."""
    if sniff(o) == "pptx":
        from html_mcp_web.received.office_pptx import lost
    else:
        from html_mcp_web.received.office_docx import lost
    return lost(o, n0)


def refuse(what: str) -> ReceivedFileError:
    return ReceivedFileError(f"{what}; nothing was saved")


def kids(element: Element | None) -> list[Element]:
    return [] if element is None else [kid for kid in element if isinstance(kid.tag, str)]


def local(element: Element) -> str:
    return element.tag.rpartition("}")[2]


def symbol(element: Element) -> str | None:
    """The character ONLYOFFICE shows for a w:sym, in the font it names; None for one it does not know."""
    number = int(element.get(f"{{{_W}}}char", "0"), 16)
    number -= 0xF000 if number >= 0xF000 else 0
    return chr(number) if 0x20 < number < 0x100 else None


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
        if not o.tag == n0.tag == n1.tag:  # one of a choice, such as a kind of fill, for another
            made = self.new(n1)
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


class Side:
    """One version of the file: its parts, and what their relationships lead to."""

    def __init__(self, data: bytes, label: str, fmt: str):
        from html_mcp_web.received.save import _parts

        package = Package.open(data)
        self.main, self.slides, self.parts = package.main, package.sections, _parts(package, label, fmt)
        self.roots: dict[str, Element] = {}

    def root(self, name: str) -> Element | None:
        if name not in self.roots and name in self.parts:
            self.roots[name] = parse_xml(self.parts[name], name)
        return self.roots.get(name)

    def links(self, part: str) -> dict[str, tuple[str, bool, str]]:
        """The relationships of *part*: the type, whether it leads outside, and the address or the part."""
        out = {}
        for entry in kids(self.root(rels_of(part))):
            outside, target = entry.get("TargetMode") == "External", entry.get("Target", "")
            if not outside:
                path = unquote(target)
                target = posixpath.normpath(path[1:] if path.startswith("/") else posixpath.join(posixpath.dirname(part), path))
            out[entry.get("Id")] = entry.get("Type", ""), outside, target
        return out

    def meaning(self, part: str, rid: str) -> tuple[str, str]:
        """What the relationship *rid* of *part* leads to: its type's name, and the address, the part, or the
        sha256 of the picture."""
        kind, outside, target = self.links(part).get(rid, ("", True, rid))
        kind = kind.rpartition("/")[2]
        if not outside and target in self.parts and "/media/" in target:
            return kind, hashlib.sha256(self.parts[target]).hexdigest()
        return kind, target


class Writer:
    """Writes into the file's version *o*: relationships, pictures and new parts."""

    def __init__(self, data: bytes, o: Side, n0: Side, n1: Side | None):
        self.data, self.o, self.n0, self.n1 = data, o, n0, n1 or n0
        self.written: dict[str, bytes] = {}
        self.changed: set[str] = set()  # the parts whose tree was changed
        self.part = o.main

    def link(self, kind: str, what: str) -> str:
        """The relationship of the part being written that leads to *what*, made when there is none."""
        for rid in self.o.links(self.part):
            if self.o.meaning(self.part, rid) == (kind, what):
                return rid
        if kind == "hyperlink" and what not in self.o.parts:
            return self.led(self.part, f"{OFFICE}{kind}", what, outside=True)
        return self.led(self.part, f"{OFFICE}{kind}", self.linked(kind, what))

    def led(self, part: str, kind: str, target: str, outside: bool = False) -> str:
        """A new relationship of *part*, of the type *kind*; its id."""
        rels = rels_of(part)
        root = self.o.root(rels)
        if root is None:
            root = self.o.roots[rels] = etree.Element(f"{_RELS}Relationships", nsmap={None: _RELS[1:-1]})
        ids = {entry.get("Id") for entry in kids(root)}
        rid = next(f"rId{number}" for number in range(1, len(ids) + 2) if f"rId{number}" not in ids)
        entry = etree.SubElement(root, f"{_RELS}Relationship", Id=rid, Type=kind,
                                 Target=target if outside else quote(posixpath.relpath(target, posixpath.dirname(part))))
        if outside:
            entry.set("TargetMode", "External")
        self.changed.add(rels)
        return rid

    def linked(self, kind: str, what: str) -> str:
        """The part a new relationship leads to, put in the file when it has none."""
        if kind == "image":
            return self.picture(what)
        raise refuse(f"an object of a kind ({kind or 'unknown'}) that cannot be written into this file was put in")

    def picture(self, sha: str) -> str:
        """The part of the picture with the sha256 *sha*, n1's put in the file when it has none."""
        media = f"{posixpath.dirname(self.o.main)}/media/"
        for parts in (self.o.parts, self.n1.parts):
            for name, data in parts.items():
                if name.startswith(media) and hashlib.sha256(data).hexdigest() == sha:
                    if parts is self.o.parts:
                        return name
                    ending = name.rpartition(".")[2].lower()
                    number = next(number for number in range(1, 10**6) if not any(
                        f"{media}image{number}." in held.lower() for held in self.o.parts))
                    made = f"{media}image{number}.{ending}"
                    self.o.parts[made] = self.written[made] = data
                    self.typed(ending=ending)
                    return made
        raise refuse("the editor gave no bytes for a new picture")

    def add(self, name: str, root: Element, content: str) -> None:
        self.o.roots[name] = root
        self.o.parts[name] = b""
        self.changed.add(name)
        self.typed(part=name, content=content)

    def typed(self, part: str | None = None, content: str | None = None, ending: str | None = None) -> None:
        """The content type of a new part, by its name or by its *ending*."""
        root = self.o.root(CONTENT_TYPES)
        if ending is not None:
            if any(entry.get("Extension", "").lower() == ending for entry in kids(root)):
                return
            kind = {"jpg": "jpeg", "tif": "tiff"}.get(ending, ending)
            entry = etree.Element(f"{_TYPES}Default", Extension=ending, ContentType=f"image/{kind}")
            root.insert(0, entry)
        else:
            etree.SubElement(root, f"{_TYPES}Override", PartName=f"/{quote(part)}", ContentType=content)
        self.changed.add(CONTENT_TYPES)

    def package(self, gone: Iterable[str] = ()) -> bytes:
        for name in self.changed.difference(gone):
            self.written[name] = xml(self.o.root(name))
        return packed(self.data, self.written, gone)


def rels_of(part: str) -> str:
    folder, base = posixpath.split(part)
    return f"{folder}/_rels/{base}.rels"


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
