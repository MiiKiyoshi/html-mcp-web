"""office.as_the_file for a Word file.

Each part that holds text (the body, headers, footers, notes, comments) is walked in its three versions. A
paragraph the owner did not touch stays *o*'s. One that changed is read as tokens, a character or an object
each, in the look and inside the links and tracked changes it stands in: a token n1 took over from n0 is *o*'s
token, with what changed of its look, a new one takes the look of its neighbour in *o* where the editor gave
it that one, and what only *o* has, such as a mark the editor drops, stays where it stands. Several
paragraphs are read as one text where one was split or some were joined.

The ids of ONLYOFFICE's outputs are first written as what they name (_Names), so that they compare, and given
as *o*'s ids, or as new ones, when an element is written.
"""
from __future__ import annotations

import copy
import hashlib
import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from urllib.parse import quote, unquote

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.docx_import import R, W, W14
from html_mcp_web.received.docx_patch import RPR_ORDER
from html_mcp_web.received.office import Merge, alike, kids, local, packed, pairs, refuse, xml
from html_mcp_web.received.package import CONTENT_TYPES, Package, parse_xml

Element = etree._Element
_W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_RELS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_ML = "application/vnd.openxmlformats-officedocument.wordprocessingml."


def _w(name: str) -> str:
    return f"{{{W}}}{name}"


_P, _RUN, _RPR, _PPR, _T, _DEL_TEXT, _TBL, _TR, _TC, _SDT, _VAL, _ID = (
    _w(name) for name in ("p", "r", "rPr", "pPr", "t", "delText", "tbl", "tr", "tc", "sdt", "val", "id"))
_PARA_ID = f"{{{W14}}}paraId"
_REVISIONS = frozenset(_w(name) for name in ("ins", "del", "moveFrom", "moveTo"))
#: What holds runs inside a paragraph.
_WRAPS = _REVISIONS | {_w(name) for name in ("hyperlink", "sdt", "smartTag", "customXml", "fldSimple", "dir", "bdo")}
#: Of those, the ones with settings beside what they hold, by the child that holds it.
_INSIDE = {_SDT: _w("sdtContent")}
_BLOCKS = frozenset((_P, _TBL, _SDT, _w("customXml")))
#: What stands at a place of a text and shows nothing there.
_MARKS = frozenset(_w(f"{name}{end}") for name in ("bookmark", "commentRange", "moveFromRange", "moveToRange") for end in ("Start", "End")) \
    | {_w("commentReference")}
#: What Word writes for itself.
_NOISE = frozenset(_w(name) for name in ("lastRenderedPageBreak", "proofErr"))
_DRAWN = frozenset((_w("drawing"), _w("pict"), _w("object"), f"{_MC}AlternateContent"))
#: Lists of properties the editor writes also where they hold nothing.
_EMPTY = frozenset(_w(name) for name in ("pBdr", "spacing", "ind", "rPr", "pPr", "tblBorders", "tcBorders", "trPr", "ins", "del",
                                         "tblCellMar", "tcMar", "sdtEndPr"))
_BORDERS = "top left start bottom right end insideH insideV between bar tl2br tr2bl"
#: The children of each list of properties in the schema's order (ECMA-376).
_ORDER = {name: {_w(kid): rank for rank, kid in enumerate(order.split())} for name, order in {
    "rPr": f"ins del moveFrom moveTo {' '.join(RPR_ORDER)} rPrChange",
    "pPr": "pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers pBdr shd tabs "
           "suppressAutoHyphens kinsoku wordWrap overflowPunct topLinePunct autoSpaceDE autoSpaceDN bidi adjustRightInd "
           "snapToGrid spacing ind contextualSpacing mirrorIndents suppressOverlap jc textDirection textAlignment "
           "textboxTightWrap outlineLvl divId cnfStyle rPr sectPr pPrChange",
    "numPr": "ilvl numId ins",
    "tblPr": "tblStyle tblpPr tblOverlap bidiVisual tblStyleRowBandSize tblStyleColBandSize tblW jc tblCellSpacing tblInd "
             "tblBorders shd tblLayout tblCellMar tblLook tblCaption tblDescription tblPrChange",
    "tcPr": "cnfStyle tcW gridSpan hMerge vMerge tcBorders shd noWrap tcMar textDirection tcFitText vAlign hideMark "
            "cellIns cellDel cellMerge tcPrChange",
    "trPr": "cnfStyle divId gridBefore gridAfter wBefore wAfter cantSplit trHeight tblHeader tblCellSpacing jc hidden "
            "ins del trPrChange",
    "tbl": "tblPr tblGrid", "tr": "tblPrEx trPr", "tc": "tcPr", "sdt": "sdtPr sdtEndPr sdtContent",
    "sectPr": "headerReference footerReference footnotePr endnotePr type pgSz pgMar paperSrc pgBorders lnNumType "
              "pgNumType cols formProt vAlign noEndnote titlePg textDirection bidi rtlGutter docGrid printerSettings sectPrChange",
    "lvl": "start numFmt lvlRestart pStyle isLgl suff lvlText lvlPicBulletId legacy lvlJc pPr rPr",
    "abstractNum": "nsid multiLevelType tmpl name styleLink numStyleLink lvl",
    "style": "name aliases basedOn next link autoRedefine hidden uiPriority semiHidden unhideWhenUsed qFormat locked "
             "personal personalCompose personalReply rsid pPr rPr tblPr trPr tcPr tblStylePr",
    "tblStylePr": "pPr rPr tblPr trPr tcPr",
    **dict.fromkeys(("pBdr", "tblBorders", "tcBorders", "tcMar", "tblCellMar"), _BORDERS)}.items()}
#: The places of a style's id, and of a list's.
_STYLES = {_w(name): "paragraph" for name in ("pStyle", "basedOn", "next", "link")} | {_w("rStyle"): "character", _w("tblStyle"): "table"}
_NOTES = {_w("footnoteReference"): "footnotes", _w("endnoteReference"): "endnotes"}
_COMMENTS = frozenset(_w(name) for name in ("commentRangeStart", "commentRangeEnd", "commentReference"))
#: The parts the editor writes anew for itself at each save.
_OWN = re.compile(r"(docProps/.*|word/(fontTable|webSettings|people|commentsIds|commentsExtensible)\.xml|word/theme/.*"
                  r"|customXml/.*|.*/_rels/.*|_rels/.*|\[Content_Types\]\.xml|word/media/.*)")


class _Side:
    """One version of the file: its parts, and what its ids name."""

    def __init__(self, data: bytes, label: str):
        from html_mcp_web.received.save import _parts

        package = Package.open(data)
        self.main, self.parts = package.main, _parts(package, label, "docx")
        self.roots: dict[str, Element] = {}
        self.styles = {style.get(_w("styleId")): (style.get(_w("type")), _named(style)) for style in self.all("word/styles.xml", "style")}
        self.numbers = {num.get(_w("numId")): num for num in self.all("word/numbering.xml", "num")}
        self.lists = {one.get(_w("abstractNumId")): one for one in self.all("word/numbering.xml", "abstractNum")}

    def root(self, name: str) -> Element | None:
        if name not in self.roots and name in self.parts:
            self.roots[name] = parse_xml(self.parts[name], name)
        return self.roots.get(name)

    def all(self, name: str, tag: str) -> list[Element]:
        root = self.root(name)
        return [] if root is None else root.findall(_w(tag))

    def links(self, part: str) -> dict[str, tuple[str, bool, str]]:
        """The relationships of *part*: the type, whether it leads outside, and the address or the part."""
        folder, base = posixpath.split(part)
        root = self.root(f"{folder}/_rels/{base}.rels")
        out = {}
        for entry in kids(root):
            outside, target = entry.get("TargetMode") == "External", entry.get("Target", "")
            if not outside:
                path = unquote(target)
                target = posixpath.normpath(path[1:] if path.startswith("/") else posixpath.join(folder, path))
            out[entry.get("Id")] = entry.get("Type", ""), outside, target
        return out

    def meaning(self, part: str, rid: str) -> tuple[str, str]:
        """What the relationship *rid* of *part* leads to: its type, and the address, or what the part holds."""
        kind, outside, target = self.links(part).get(rid, ("", True, rid))
        kind = kind.rpartition("/")[2]
        if outside or target not in self.parts:
            return kind, target
        if kind in ("header", "footer"):
            return kind, target
        return kind, hashlib.sha256(self.parts[target]).hexdigest()

    def sections(self) -> dict[tuple[int, str, str], str]:
        """The part of each header and footer, by its section's number, its kind and its pages."""
        links = self.links(self.main)
        return {(number, local(entry), entry.get(_w("type"), "default")): links[entry.get(f"{{{R}}}id")][2]
                for number, section in enumerate(self.root(self.main).iter(_w("sectPr")))
                for entry in section.iter(_w("headerReference"), _w("footerReference")) if entry.get(f"{{{R}}}id") in links}


def _named(style: Element) -> str:
    name = style.find(_w("name"))
    return "" if name is None else name.get(_VAL, "").casefold()


@dataclass(eq=False)
class Token:
    """A character, or an object in the text, as *element*, with the look of its run and what it stands in."""

    key: tuple
    element: Element
    run: Element | None = None
    look: Element | None = None
    wraps: tuple[Element, ...] = ()
    #: The look it is written in where that is not its run's, and what its run is joined by.
    given: Element | None = None
    joined: object = None
    deleted: bool = False
    source: "Token | None" = field(default=None, repr=False)


def tokens(holder: Element, wraps: tuple[Element, ...] = ()) -> Iterator[Token]:
    """The tokens of a paragraph, or of what holds runs in it."""
    for kid in kids(holder):
        if kid.tag == _PPR or kid.tag in (_w("sdtPr"), _w("sdtEndPr"), _w("customXmlPr"), _w("smartTagPr")):
            continue
        if kid.tag == _RUN:
            look = kid.find(_RPR)
            for one in kids(kid):
                if one.tag in (_T, _DEL_TEXT):
                    for char in one.text or "":
                        yield Token(("c", char), one, kid, look, wraps, deleted=one.tag == _DEL_TEXT)
                elif one.tag != _RPR:
                    yield Token(_object(one), one, kid, look, wraps)
        elif kid.tag in _WRAPS:
            yield from tokens(kid.find(_INSIDE[kid.tag]) if kid.tag in _INSIDE and kid.find(_INSIDE[kid.tag]) is not None
                              else kid, (*wraps, kid))
        else:
            yield Token(_object(kid), kid, None, None, wraps)


def _object(element: Element) -> tuple:
    if element.tag in _DRAWN:
        return ("o", "drawing")
    name = local(element)
    if element.tag in _COMMENTS or element.tag in _NOTES:
        return ("o", name, element.get(_ID))
    if name == "bookmarkStart":
        return ("o", name, element.get(_w("name")))
    if name in ("instrText", "delInstrText"):
        return ("o", "instrText", " ".join((element.text or "").split()))
    return ("o", name, element.get(_w("fldCharType")), element.get(_w("type")) if name == "br" else None)


class _Story:
    """What the three versions of one part that holds text have for each other."""

    def __init__(self, part: str):
        self.part = part
        #: The file's element for n0's.
        self.of: dict[Element, Element] = {}


def told(o: bytes, n0: bytes, n1: bytes, seen: tuple[bytes, bytes] | None = None) -> bytes:
    return _Told(o, n0, n1, seen).run()


def lost(o: bytes, n0: bytes) -> list[str]:
    """What the page of *o* shows and n0 lacks, in words."""
    work = _Told(o, n0, n0, None)
    return work.lost()


class _Told:
    def __init__(self, o: bytes, n0: bytes, n1: bytes, seen: tuple[bytes, bytes] | None):
        self.data = o
        self.o, self.n0 = _Side(o, "the file"), _Side(n0, "the editor's output before the edit")
        self.n1 = self.n0 if n1 is n0 else _Side(n1, "the editor's output after the edit")
        #: The file and the editor's output as the editor opened it, for what is undone since.
        self.seen = None if seen is None or seen == (o, n0) else _Told(*seen, seen[1], None)
        self.merge = Merge(self.clean, _key, _rank, self.new)
        self.of: dict[Element, Element] = {}  # the file's element for n0's, in every story
        self.before: dict[str, Element] = {}  # n0's paragraph of each id
        self.written: dict[str, bytes] = {}
        self.changed: set[str] = set()
        self.part = self.o.main
        self.sides = [self.n0] if self.n1 is self.n0 else [self.n0, self.n1]
        self.taken: dict[str, set[int]] = {}
        self.styled: dict[str, str] = {}  # the ids given to styles the file lacked
        self.listed: dict[str, str] = {}  # and to its lists
        self.cleaned: dict[Element, bytes] = {}
        self.wrote: dict[str, str] = {}  # the ids given to new comments
        self.para_ids: set[str] = set()  # and to their paragraphs
        self.stories = self.name()

    # What the ids name

    def name(self) -> list[tuple[str, str, str | None]]:
        """Pair the parts and blocks of the file and n0, learn from them what n0's ids are in the file, and
        write in n0 and n1 each id as what it names. The parts, as the file's, n0's and n1's name."""
        if self.n1 is not self.n0:
            self.recounted()
        stories = [(self.o.main, self.n0.main)]
        mine, theirs = self.o.sections(), self.n0.sections()
        for place, part in theirs.items():
            if place in mine and (mine[place], part) not in stories:
                stories.append((mine[place], part))
        stories += [(name, name) for name in ("word/footnotes.xml", "word/endnotes.xml", "word/comments.xml")
                    if name in self.o.parts and name in self.n0.parts]
        self.notes = {name: self.numbered(name) for name in ("footnotes", "endnotes")}
        for part, other in stories:
            self.pair(part, self.o.root(part), self.n0.root(other))
        self.learn()
        # A list the owner gave other numbers or bullets is a new one: other text may stand in the file's.
        self.known_lists = self.list_ids
        kept = self.same_lists = {number: mine for number, mine in self.list_ids.items() if self.unchanged(number)}
        for side in self.sides:
            if side is not self.n0:
                self.list_ids = kept
            for name in side.parts:
                if name.startswith("word/") and name.endswith(".xml") and b"wordprocessingml" in side.parts[name]:
                    self.meant(side, name)
        for part, other in stories:
            for paragraph in self.n0.root(other).iter(_P):
                if paragraph.get(_PARA_ID):
                    self.before[paragraph.get(_PARA_ID)] = paragraph
        homes = {theirs[place]: mine[place] for place in theirs if place in mine}
        now = {part: homes.get(theirs.get(place)) for place, part in self.n1.sections().items()}
        out = []
        for part, other in stories:
            same = other if "header" not in other and "footer" not in other else next(
                (name for name, home in now.items() if home == part), None)
            out.append((part, other, same if same in self.n1.parts else None))
        self.homes = now
        return out

    def recounted(self) -> None:
        """Give n1's comments and notes n0's ids: the editor counts both anew at each save."""
        name, threads = "word/comments.xml", "word/commentsExtended.xml"
        old, new = self.n0.all(name, "comment"), self.n1.all(name, "comment")
        ids, taken = {}, len(old)
        same = {new[j]: old[i] for i, j in _matched(old, new)}
        for index, one in enumerate(new):
            ids[one.get(_ID)] = same[one].get(_ID) if one in same else str(taken + index)
        paragraphs = {last: _last_id(same[one]) if one in same else f"new {last}" for one in new if (last := _last_id(one))}
        for one in new:
            one.set(_ID, ids[one.get(_ID)])
            for paragraph in one.iter(_P):
                paragraph.set(_PARA_ID, paragraphs.get(paragraph.get(_PARA_ID), ""))
        for entry in kids(self.n1.root(threads)):
            for key in ("paraId", "paraIdParent"):
                if entry.get(f"{{{_W15}}}{key}"):
                    entry.set(f"{{{_W15}}}{key}", paragraphs.get(entry.get(f"{{{_W15}}}{key}"), ""))
        for root in [self.n1.root(name) for name in self.n1.parts if name.startswith("word/") and name.endswith(".xml")]:
            for one in root.iter(*_COMMENTS):
                one.set(_ID, ids.get(one.get(_ID), one.get(_ID)))
        for name, tag in (("footnotes", _w("footnoteReference")), ("endnotes", _w("endnoteReference"))):
            held = {paragraph: note.get(_ID) for note in kids(self.n0.root(f"word/{name}.xml")) for paragraph in _ids(note)}
            ids = {}
            for note in kids(self.n1.root(f"word/{name}.xml")):
                if int(note.get(_ID, 0)) > 0 and _ids(note):
                    ids[note.get(_ID)] = next((held[one] for one in _ids(note) if one in held), f"new {note.get(_ID)}")
                    note.set(_ID, ids[note.get(_ID)])
            for one in self.n1.root(self.n1.main).iter(tag):
                one.set(_ID, ids.get(one.get(_ID), one.get(_ID)))

    def numbered(self, name: str) -> dict[str, str]:
        """n0's ids of the notes *name*, by the file's: both number them, in the order the text refers to them."""
        tag = _w("footnoteReference" if name == "footnotes" else "endnoteReference")
        mine, theirs = ([one.get(_ID) for one in side.root(side.main).iter(tag)] for side in (self.o, self.n0))
        return dict(zip(theirs, mine)) if len(mine) == len(theirs) else {}

    def pair(self, part: str, mine: Element, theirs: Element) -> None:
        """Find the file's element for each block of n0 under *theirs*."""
        name = part.rpartition("/")[2]
        if name in ("footnotes.xml", "endnotes.xml"):
            ids, notes = self.notes[name[:-4]], {one.get(_ID): one for one in kids(mine)}
            for one in kids(theirs):
                if (note := notes.get(ids.get(one.get(_ID)))) is not None:
                    self.of[one] = note
                    self.blocks(note, one)
        elif name == "comments.xml":
            for i, j in _matched(kids(mine), kids(theirs)):
                self.of[kids(theirs)[j]] = kids(mine)[i]
        else:
            body = _w("body")
            self.blocks(mine.find(body) if mine.find(body) is not None else mine,
                        theirs.find(body) if theirs.find(body) is not None else theirs)

    def blocks(self, mine: Element, theirs: Element) -> None:
        self.of[theirs] = mine
        a, b = _blocks(mine), _blocks(theirs)
        for i, j in alike(a, b, lambda one: (one.tag, _text(one)), lambda one: one.tag):
            self.of[b[j]] = a[i]
            if a[i].tag == _TBL:
                self.table(a[i], b[j])
            elif a[i].tag != _P:
                inside = [one if one.find(_w("sdtContent")) is None else one.find(_w("sdtContent")) for one in (a[i], b[j])]
                self.blocks(*inside)

    def table(self, mine: Element, theirs: Element) -> None:
        a, b = _rows(mine), _rows(theirs)
        for i, j in alike(a, b, _text, lambda row: len(_cells(row)), lambda row: 0):
            self.of[b[j]] = a[i]
            x, y = _cells(a[i]), _cells(b[j])
            if len(x) != len(y):
                raise refuse("the editor reads a table's row otherwise than the file has it")
            for cell, other in zip(x, y):
                self.blocks(cell, other)

    def learn(self) -> None:
        """The file's ids of n0's styles, lists and comments."""
        names: dict[tuple, str] = {}
        for style, named in self.o.styles.items():
            names.setdefault(named, style)
        self.style_ids = {style: names[named] for style, named in self.n0.styles.items() if named in names}
        self.list_ids: dict[str, str] = {}
        for theirs, mine in self.of.items():
            if theirs.tag == _P:
                a, b = (side.find(f"{_PPR}/{_w('numPr')}/{_w('numId')}") for side in (mine, theirs))
                if a is not None and b is not None:
                    self.list_ids.setdefault(b.get(_VAL), a.get(_VAL))
        for number, num in self.n0.numbers.items():
            if number not in self.list_ids and number in self.o.numbers and self.levels(self.n0, num) == self.levels(
                    self.o, self.o.numbers[number]):
                self.list_ids[number] = number
        self.comment_ids = {theirs.get(_ID): mine.get(_ID) for theirs, mine in self.of.items() if theirs.tag == _w("comment")}

    def unchanged(self, number: str) -> bool:
        old, new = (side.lists.get(side.numbers[number].find(_w("abstractNumId")).get(_VAL)) if number in side.numbers else None
                    for side in (self.n0, self.n1))
        return old is None or new is None or self.said(old) == self.said(new)

    @staticmethod
    def levels(side: _Side, num: Element) -> list[tuple]:
        held = side.lists.get(num.find(_w("abstractNumId")).get(_VAL))
        return [tuple(one.get(_VAL) if (one := level.find(_w(name))) is not None else None for name in ("numFmt", "lvlText"))
                for level in ([] if held is None else held.iter(_w("lvl")))]

    def meant(self, side: _Side, part: str) -> None:
        """Each id in *part* written as what it names: the file's id where it has the thing, else a name that
        begins with "\ufdd0", which new() makes one of the file's."""
        root, marks = side.root(part), {}
        for element in root.iter(etree.Element):
            tag = element.tag
            for name in [name for name in element.attrib if name == "oouserid" or name.startswith(_w("rsid"))]:
                del element.attrib[name]
            if tag in _STYLES and element.get(_VAL):
                value = element.get(_VAL)
                element.set(_VAL, self.style_ids.get(value, f"\ufdd0{value}"))
            elif tag == _w("numId"):
                value = element.get(_VAL)
                element.set(_VAL, self.list_ids.get(value, value if value == "0" else f"\ufdd0{value}"))
            elif tag in _COMMENTS:
                element.set(_ID, self.comment_ids.get(element.get(_ID), f"\ufdd0{element.get(_ID)}"))
            elif tag in _NOTES:
                element.set(_ID, self.notes[_NOTES[tag]].get(element.get(_ID), f"\ufdd0{element.get(_ID)}"))
            elif tag == _w("bookmarkStart"):
                marks[element.get(_ID)] = element.get(_w("name"))
            elif tag == _w("bookmarkEnd"):
                element.set(_w("name"), marks.get(element.get(_ID), ""))
            for name in [name for name in element.attrib if name.startswith(f"{{{R}}}")]:
                kind, what = side.meaning(part, element.get(name))
                element.set(name, f"\ufdd0{kind} {what}")

    # Comparing

    def clean(self, element: Element) -> bytes:
        """What *element* of n0 or n1 says, without what the editor numbers or writes for nothing."""
        if element not in self.cleaned:
            self.cleaned[element] = self.said(element)
        return self.cleaned[element]

    @staticmethod
    def said(element: Element) -> bytes:
        bare = copy.deepcopy(element)
        bare.tail = None
        _tidy(bare)
        for one in bare.iter(etree.Element):
            one.attrib.pop(_PARA_ID, None)
            if one.tag in _REVISIONS or local(one).endswith(("Change", "RangeStart", "RangeEnd")) and one.tag not in _COMMENTS:
                one.attrib.pop(_ID, None)
            if one.tag in (_w("bookmarkStart"), _w("bookmarkEnd")):
                one.attrib.pop(_ID, None)
            if one.tag == f"{_MC}AlternateContent":
                etree.strip_elements(one, f"{_MC}Fallback", with_tail=False)
            elif local(one) in ("docPr", "cNvPr"):
                one.attrib.pop("id", None)
        if bare.tag in _EMPTY and not len(bare) and not bare.attrib:
            return b""
        return canonical(bare, "docx")

    # Writing the file's ids

    def new(self, element: Element) -> Element | None:
        """A copy of n1's *element* as the file writes it, or None for one that says nothing."""
        out = copy.deepcopy(element)
        out.tail = None
        if out.tag in (_TBL, _TR):
            _unmerged(out, element)
        _tidy(out)
        if out.tag in _EMPTY and not len(out) and not out.attrib:
            return None
        for one in list(out.iter(etree.Element)):
            one.attrib.pop(_PARA_ID, None)  # the editor counts them from 1 at each opening
            _ordered(one)
            self.numbers_given(one)
            for name, value in one.attrib.items():
                if value.startswith("\ufdd0"):
                    one.set(name, self.given(one, name, value[1:]))
        for one in [one for one in out.iter(f"{_MC}AlternateContent") if _picture(one) is not None]:
            shown = _picture(one)
            if one is out:
                out = shown
            else:
                one.getparent().replace(one, shown)
        etree.cleanup_namespaces(out)
        return out

    def numbers_given(self, element: Element) -> None:
        """New numbers for what counts through a part."""
        if element.tag in _REVISIONS or element.tag in (_w("bookmarkStart"), _w("bookmarkEnd")) or local(element).endswith("Change") \
                or local(element).startswith("move") and element.get(_ID) is not None:
            element.set(_ID, str(self.free("w:id", element.get(_w("name")) if "Range" in local(element) or "bookmark" in element.tag else None)))
            if element.tag == _w("bookmarkEnd"):
                element.attrib.pop(_w("name"), None)
        elif element.tag == f"{_WP}docPr":
            element.set("id", str(self.free("docPr")))

    def free(self, kind: str, named: str | None = None) -> int:
        """A number of *kind* the part does not use; the same one again for the same *named*."""
        if kind not in self.taken:
            root = self.o.root(self.part)
            found = (one.get("id") for one in root.iter(f"{_WP}docPr")) if kind == "docPr" else (
                one.get(_ID) for one in root.iter(etree.Element) if one.get(_ID) and one.tag not in _COMMENTS)
            self.taken[kind] = {int(number) for number in found if number and number.lstrip("-").isdigit()}
            self.taken[f"{kind} names"] = {}
        names = self.taken[f"{kind} names"]
        if named is not None and named in names:
            return names[named]
        number = max(self.taken[kind], default=0) + 1
        self.taken[kind].add(number)
        if named is not None:
            names[named] = number
        return number

    def given(self, element: Element, name: str, value: str) -> str:
        """The file's id for what *value*, written by meant(), names."""
        if name.startswith(f"{{{R}}}"):
            kind, _, what = value.partition(" ")
            return self.link(kind, what)
        if element.tag in _STYLES:
            return self.style(value)
        if element.tag == _w("numId"):
            return self.number(value)
        if element.tag in _COMMENTS:
            return self.comment(value)
        return self.note(_NOTES[element.tag], value)

    def link(self, kind: str, what: str) -> str:
        """The relationship of the part being written that leads to *what*, made when there is none."""
        for rid in self.o.links(self.part):
            if self.o.meaning(self.part, rid) == (kind, what):
                return rid
        folder, base = posixpath.split(self.part)
        rels = f"{folder}/_rels/{base}.rels"
        root = self.o.root(rels)
        if root is None:
            root = self.o.roots[rels] = etree.Element(f"{_RELS}Relationships", nsmap={None: _RELS[1:-1]})
        ids = {entry.get("Id") for entry in kids(root)}
        rid = next(f"rId{number}" for number in range(1, len(ids) + 2) if f"rId{number}" not in ids)
        entry = etree.SubElement(root, f"{_RELS}Relationship", Id=rid, Type=f"{_OFFICE}{kind}")
        if kind == "image":
            entry.set("Target", posixpath.relpath(self.picture(what), folder))
        elif kind == "hyperlink":
            entry.set("Target", what)
            entry.set("TargetMode", "External")
        elif kind in ("header", "footer"):
            entry.set("Target", posixpath.relpath(self.furniture(kind, what), folder))
        else:
            raise refuse(f"an object of a kind ({kind or 'unknown'}) that cannot be written into this file was put in")
        self.changed.add(rels)
        return rid

    def picture(self, sha: str) -> str:
        """The part of the picture with the sha256 *sha*, n1's put in the file when it has none."""
        for parts in (self.o.parts, self.n1.parts):
            for name, data in parts.items():
                if name.startswith("word/media/") and hashlib.sha256(data).hexdigest() == sha:
                    if parts is self.o.parts:
                        return name
                    ending = name.rpartition(".")[2].lower()
                    number = next(number for number in range(1, 10**6) if not any(
                        f"word/media/image{number}." in held.lower() for held in self.o.parts))
                    made = f"word/media/image{number}.{ending}"
                    self.o.parts[made] = self.written[made] = data
                    self.typed(ending=ending)
                    return made
        raise refuse("the editor gave no bytes for a new picture")

    def furniture(self, kind: str, theirs: str) -> str:
        """A header or footer the owner made, put in the file."""
        number = next(number for number in range(1, 10**4) if f"word/{kind}{number}.xml" not in self.o.parts)
        name = f"word/{kind}{number}.xml"
        source = self.n1.root(theirs)
        root = etree.Element(source.tag, nsmap=self.o.root(self.o.main).nsmap)
        self.add(name, root, f"{_ML}{kind}+xml")
        within, self.part = self.part, name
        taken, self.taken = self.taken, {}
        for block in kids(source):
            if (made := self.new(block)) is not None:
                root.append(made)
        self.part, self.taken = within, taken
        self.homes[theirs] = name
        return name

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

    def related(self, name: str, kind: str, content: str, tag: str) -> Element:
        """The root of the part *name* the main document leads to, made when the file has none."""
        if self.o.root(name) is None:
            root = etree.Element(tag, nsmap=self.o.root(self.o.main).nsmap)
            self.add(name, root, content)
            folder, base = posixpath.split(self.o.main)
            rels = f"{folder}/_rels/{base}.rels"
            links = self.o.root(rels)
            ids = {entry.get("Id") for entry in kids(links)}
            rid = next(f"rId{number}" for number in range(1, len(ids) + 2) if f"rId{number}" not in ids)
            etree.SubElement(links, f"{_RELS}Relationship", Id=rid, Type=kind, Target=posixpath.relpath(name, folder))
            self.changed.add(rels)
        self.changed.add(name)
        return self.o.root(name)

    def style(self, theirs: str) -> str:
        """A style the file lacks, put in with those it stands on; its id."""
        if theirs in self.styled:
            return self.styled[theirs]
        found = next((one for one in self.n1.all("word/styles.xml", "style") if one.get(_w("styleId")) == theirs), None)
        if found is None:
            raise refuse("the editor gave text a style it does not describe")
        root = self.related("word/styles.xml", f"{_OFFICE}styles", f"{_ML}styles+xml", _w("styles"))
        name = found.find(_w("name")).get(_VAL)
        base = re.sub(r"[^\w]", "", name.title() if name.islower() else name) or "Style"
        ids = {one.get(_w("styleId"), "").casefold() for one in root}
        made = next(one for one in (base, *(f"{base}{number}" for number in range(1, 10**4))) if one.casefold() not in ids)
        self.styled[theirs] = made
        etree.SubElement(root, _w("style"))  # its place, before those it stands on
        place = root[-1]
        for after in found.findall(_w("next")):
            if after.get(_VAL, "").startswith("\ufdd0"):
                found.remove(after)
        entry = self.new(found)
        entry.set(_w("styleId"), made)
        entry.attrib.pop(_w("default"), None)
        root.replace(place, entry)
        return made

    def number(self, theirs: str) -> str:
        """A list the file lacks, put in; its id."""
        if theirs in self.listed:
            return self.listed[theirs]
        num = self.n1.numbers.get(theirs)
        held = None if num is None else self.n1.lists.get(num.find(_w("abstractNumId")).get(_VAL))
        if held is None:
            raise refuse("the editor put text in a list it does not describe")
        root = self.related("word/numbering.xml", f"{_OFFICE}numbering", f"{_ML}numbering+xml", _w("numbering"))
        numbers = {int(one.get(_w("numId"))) for one in root.findall(_w("num"))}
        abstract = {int(one.get(_w("abstractNumId"))) for one in root.findall(_w("abstractNum"))}
        made, base = str(max(numbers, default=0) + 1), str(max(abstract, default=-1) + 1)
        self.listed[theirs] = made
        entry, level = self.new(num), self.new(held)
        entry.set(_w("numId"), made)
        entry.find(_w("abstractNumId")).set(_VAL, base)
        level.set(_w("abstractNumId"), base)
        if level.find(_w("multiLevelType")) is None:
            kind = etree.Element(_w("multiLevelType"))
            kind.set(_VAL, "hybridMultilevel")
            self.merge.put(level, kind)
        after = root.findall(_w("abstractNum"))
        root.insert(0 if not after else root.index(after[-1]) + 1, level)
        after = root.findall(_w("num"))
        root.insert(root.index(after[-1] if after else level) + 1, entry)
        return made

    def comment(self, theirs: str) -> str:
        """The file's id of a comment the owner wrote in the editor, whose text comments() writes."""
        self.wrote.setdefault(theirs, str(max((int(one.get(_ID)) for one in self.o.all("word/comments.xml", "comment")
                                               if one.get(_ID, "").isdigit()), default=-1) + 1 + len(self.wrote)))
        return self.wrote[theirs]

    def note(self, kind: str, theirs: str) -> str:
        raise refuse(f"a new {kind[:-1]} cannot be written into a received Word file here; undo it, or add it in Word")

    # The edit

    def run(self) -> bytes:
        if self.n0.parts == self.n1.parts:
            return self.data
        ids = [{one.get(_PARA_ID) for one in side.root(side.main).iter(_P)} for side in (self.n0, self.n1)]
        if ids[0] and not ids[0] & ids[1]:
            raise refuse("another document was opened in the editor in the place of this file")
        for part, before, after in self.stories:
            if part == "word/comments.xml":
                continue
            old, new = self.n0.root(before), self.n1.root(after) if after is not None else None
            if new is None or self.n0.parts[before] == self.n1.parts[after] and len(self.same_lists) == len(self.known_lists):
                continue
            self.part, self.taken = part, {}
            self.story(old, new)
            self.changed.add(part)
        self.part, self.taken = self.o.main, {}
        self.comments()
        self.rest()
        for name in self.changed:
            self.written[name] = xml(self.o.root(name))
        return packed(self.data, self.written)

    def story(self, old: Element, new: Element) -> None:
        name = local(old)
        if name in ("footnotes", "endnotes"):
            before = {one.get(_ID): one for one in kids(old)}
            for note in kids(new):
                was = before.get(note.get(_ID))
                if was is not None and was in self.of:
                    self.container(self.of[was], was, note)
            return
        if name == "document":
            old, new = old.find(_w("body")), new.find(_w("body"))
        mine = self.of[old]
        self.container(mine, old, new)
        section = _w("sectPr")
        if name == "document":
            self.merge.child(mine, mine.find(section), old.find(section), new.find(section))

    def container(self, mine: Element, old: Element, new: Element) -> None:
        """The change of the blocks of *old* to those of *new* done on the file's *mine*."""
        before, after = _blocks(old), _blocks(new)
        stays: dict[Element, Element] = {}  # n0's block of n1's
        ids: dict[str, Element] = {}
        for block in before:
            for name in _ids(block):
                ids.setdefault(name, block)
        for block in after:
            found = next((ids[name] for name in _ids(block) if name in ids and ids[name].tag == block.tag
                          and ids[name] not in stays.values()), None)
            if found is not None and found in self.of:
                stays[block] = found
        used = set(stays.values())
        gone = [block for block in before if block not in used and block in self.of]
        groups = self.groups(before, after, stays, gone)
        last: Element | None = None
        for block in after:
            if block in stays:
                was = stays[block]
                place = self.of[was]
                if last is not None and not _follows(place, last):
                    _after(mine, last, place)
                changed = block in groups if block.tag == _P else self.clean(was) != self.clean(block) or self.moves(was, block)
                if changed and (back := self.again(block)) is not None:
                    place.getparent().replace(place, back)
                    self.of[was] = last = back
                    continue
                if block.tag == _P:
                    if block in groups:
                        last = self.paragraphs(mine, place, groups[block])
                        continue
                elif changed:
                    self.inside(place, was, block)
                last = place
            elif block.tag != _P or not any(block in after_ for _, after_ in groups.values()):
                made = self.again(block)
                made = self.new(block) if made is None else made
                if made is None:
                    continue
                if last is None:
                    first = next((index for index, kid in enumerate(mine) if kid.tag in _BLOCKS), None)
                    first = first if first is not None else len(mine) - (len(mine) > 0 and mine[-1].tag == _w("sectPr"))
                    mine.insert(first, made)
                else:
                    _after(mine, last, made)
                last = made
        for block in gone:
            place = self.of[block]
            if place.getparent() is not None:
                _taken(place)

    def groups(self, before: list[Element], after: list[Element], stays: dict[Element, Element],
               gone: list[Element]) -> dict[Element, tuple[list[Element], list[Element]]]:
        """The paragraphs to be read as one text, by n1's first: n0's, that one and those after it that are gone;
        and n1's, it and the new ones after it."""
        out = {}
        for at, block in enumerate(after):
            if block.tag != _P or block not in stays:
                continue
            was = stays[block]
            news, olds = [block], [was]
            if self.again(block) is not None:
                if self.clean(was) != self.clean(block):
                    out[block] = olds, news
                continue
            for one in after[at + 1:]:
                if one.tag != _P or one in stays or self.again(one) is not None:
                    break
                news.append(one)
            for one in before[before.index(was) + 1:]:
                if one.tag != _P or one not in gone:
                    break
                olds.append(one)
            if len(news) > 1 or self.clean(was) != self.clean(block):
                out[block] = olds, news
        return out

    def moves(self, was: Element, block: Element) -> bool:
        return _ids(was) != _ids(block)

    def again(self, block: Element) -> Element | None:
        """The file's own element of a block that is again as the editor opened it, or None."""
        if self.seen is None or not (ids := _ids(block)):
            return None
        was = self.seen.before.get(ids[0])
        while was is not None and was.tag != block.tag:
            was = was.getparent()
        if was not in self.seen.of or _ids(was) != ids or self.seen.clean(was) != self.clean(block):
            return None
        return _bare(self.seen.of[was])

    def inside(self, place: Element, was: Element, block: Element) -> None:
        if block.tag == _TBL:
            self.merge.child(place, place.find(_w("tblPr")), was.find(_w("tblPr")), block.find(_w("tblPr")))
            grids = [side.find(_w("tblGrid")) for side in (place, was, block)]
            if None not in grids and self.clean(grids[1]) != self.clean(grids[2]):
                grids[0][:] = [copy.deepcopy(column) for column in kids(grids[2])]
            self.listing(place, _rows(was), _rows(block), self.row)
            return
        content = _w("sdtContent")
        if block.tag == _SDT:
            self.merge.child(place, place.find(_w("sdtPr")), was.find(_w("sdtPr")), block.find(_w("sdtPr")))
            place, was, block = place.find(content), was.find(content), block.find(content)
        self.container(place, was, block)

    def listing(self, holder: Element, before: list[Element], after: list[Element], inside) -> None:
        """Rows of a table, or cells of a row, by the paragraphs in them."""
        ids = {name: one for one in before for name in _ids(one)}
        used, last = set(), None
        for one in after:
            was = next((ids[name] for name in _ids(one) if name in ids and ids[name] not in used), None)
            if was is None:
                made = self.new(one)
                if last is None:
                    first = next(index for index, kid in enumerate(holder) if kid.tag not in (
                        _w("tblPr"), _w("tblGrid"), _w("trPr"), _w("tblPrEx")))
                    holder.insert(first, made)
                else:
                    _after(holder, last, made)
                last = made
                continue
            used.add(was)
            place = self.of.get(was)
            if place is None:
                raise refuse("the editor reads a table otherwise than the file has it")
            if last is not None and not _follows(place, last):
                _after(holder, last, place)
            if self.clean(was) != self.clean(one) or self.moves(was, one):
                inside(place, was, one)
            last = place
        for one in before:
            if one not in used and one in self.of:
                _taken(self.of[one])

    def row(self, place: Element, was: Element, row: Element) -> None:
        for name in (_w("tblPrEx"), _w("trPr")):
            self.merge.child(place, place.find(name), was.find(name), row.find(name))
        self.listing(place, _cells(was), _cells(row), self.cell)

    def cell(self, place: Element, was: Element, cell: Element) -> None:
        self.merge.child(place, place.find(_w("tcPr")), was.find(_w("tcPr")), cell.find(_w("tcPr")))
        self.container(place, was, cell)

    # A text

    def paragraphs(self, holder: Element, place: Element, group: tuple[list[Element], list[Element]]) -> Element:
        """Write the text of n1's paragraphs of *group* at the file's *place*, and new ones after it; the last."""
        olds, news = group
        mine = {old: list(tokens(self.of[old])) for old in olds}
        before = [(old, token) for old in olds for token in self.read(old)]
        after = [(new, token) for new in news for token in self.read(new)]
        partner: dict[Token, Token] = {}
        for old in olds:
            theirs = [token for one, token in before if one is old]
            self.match(mine[old], theirs, partner)
        kept = pairs([token.key for _, token in before], [token.key for _, token in after])
        source = {after[j][1]: before[i][1] for i, j in kept}
        source |= _marks([token for _, token in before], [token for _, token in after], source)
        wraps = self.wrapped(source, partner)
        out: dict[Token, Token] = {}  # the file's token by its own, as it is written
        written: list[tuple[Element, Token]] = []
        for at, (new, token) in enumerate(after):
            old = source.get(token)
            if old is not None:
                base = partner.get(old)
                if base is None:
                    if self.says(old) == self.says(token):
                        continue  # the editor's own
                    written.append((new, self.fresh(token, wraps)))
                    continue
                written.append((new, self.kept(base, old, token, wraps)))
                out[base] = written[-1][1]
            else:
                written.append((new, self.fresh(token, wraps)))
                self.look(written[-1][1], at, after, source, partner, out)
        self.unseen(mine, olds, news, set(partner.values()), written, out)
        last = place
        for new in news:
            row = [token for one, token in written if one is new]
            target = place
            if new is not news[0]:
                target = etree.Element(_P)
                if (look := self.first_pr) is not None:
                    target.append(copy.deepcopy(look))
                _after(holder, last, target)
            else:
                self.first_pr = copy.deepcopy(place.find(_PPR))
            was = olds[0].find(_PPR)
            self.merge.child(target, target.find(_PPR), was, new.find(_PPR))
            if new is not news[0] or row != [] or mine[olds[0]]:
                self.fill(target, row, mine[olds[0]] if new is news[0] and len(olds) == 1 else None)
            last = target
        return last

    def read(self, paragraph: Element) -> list[Token]:
        """The tokens of n0's or n1's paragraph that say something."""
        return list(tokens(paragraph))

    @staticmethod
    def match(mine: list[Token], theirs: list[Token], partner: dict[Token, Token]) -> None:
        for i, j in pairs([token.key for token in mine], [token.key for token in theirs]):
            partner[theirs[j]] = mine[i]
        held = set(partner.values())
        left = {}
        for token in mine:
            if token not in held and token.element.tag in _MARKS:
                left.setdefault(_mark(token), token)
        for token in theirs:
            if token not in partner and token.element.tag in _MARKS and _mark(token) in left:
                partner[token] = left.pop(_mark(token))

    def says(self, token: Token) -> tuple:
        """What tells whether the owner changed a token: its look, what it stands in, and an object itself."""
        return (b"" if token.look is None else self.clean(token.look), tuple(self.wrap_key(one) for one in token.wraps),
                b"" if token.key[0] == "c" or token.element.tag in _MARKS else self.clean(token.element), token.deleted)

    def wrap_key(self, wrap: Element) -> tuple:
        settings = wrap.find(_w("sdtPr"))
        return (wrap.tag, tuple(sorted((name, value) for name, value in wrap.attrib.items() if name != _ID)),
                b"" if settings is None else self.clean(settings))

    def wrapped(self, source: dict[Token, Token], partner: dict[Token, Token]) -> dict[Element, Element]:
        """The file's link, tracked change or control for each of n1's that was there before."""
        out: dict[Element, Element] = {}
        for new, old in source.items():
            base = partner.get(old)
            if base is None or len(old.wraps) != len(base.wraps):
                continue
            for a, b in zip(old.wraps, base.wraps):
                same = next((one for one in new.wraps if self.wrap_key(one) == self.wrap_key(a)), None)
                if same is not None and a.tag == b.tag:
                    out.setdefault(same, b)
        return out

    def kept(self, base: Token, old: Token, token: Token, wraps: dict[Element, Element]) -> Token:
        """The file's token *base*, with what the owner changed between *old* and *token*."""
        out = replace(base, source=base, joined=base.run)
        a, b = self.says(old), self.says(token)
        if a == b:
            return out
        if a[1] != b[1] or a[3] != b[3]:
            out.wraps = tuple(wraps.get(one, one) for one in token.wraps)
            out.deleted = token.deleted
        if a[0] != b[0]:
            holder = etree.Element(_RUN)
            if base.look is not None:
                holder.append(copy.deepcopy(base.look))
            self.merge.child(holder, holder.find(_RPR), old.look, token.look)
            out.given = holder.find(_RPR) if holder.find(_RPR) is not None else etree.Element(_RPR)
            out.joined = (canonical(out.given, "docx"),)
        if a[2] != b[2]:
            changed = self.object(base.element, old.element, token.element)
            out.element = changed
        return out

    def object(self, mine: Element, old: Element, new: Element) -> Element:
        """An object in the text the owner changed, such as a picture's size."""
        made = self.new(new)
        was = self.new(old)
        shown = mine
        if made is None or was is None or made.tag != mine.tag or was.tag != mine.tag:
            return self.new(new)
        out = copy.deepcopy(shown)
        Merge(lambda one: canonical(_bare(one), "docx"), _key, lambda parent, kid: 0, copy.deepcopy).inside(out, was, made)
        return out

    def fresh(self, token: Token, wraps: dict[Element, Element]) -> Token:
        out = replace(token, source=None)
        out.wraps = tuple(wraps.get(one, one) for one in token.wraps)
        look = None if token.look is None else self.new(token.look)
        out.given = etree.Element(_RPR) if look is None else look
        out.joined = (canonical(out.given, "docx"),)
        if token.key[0] != "c":
            made = self.new(token.element)
            if made is None:
                raise refuse("the editor put in something it does not describe")
            out.element = made
        return out

    def look(self, out: Token, at: int, after: list, source: dict, partner: dict, done: dict) -> None:
        """Give the new token *out*, n1's *at*, the file's look of the nearest token kept beside it."""
        token = after[at][1]
        if token.run is None:
            return
        said = b"" if token.look is None else self.clean(token.look)
        near = None
        for step in (-1, 1):
            place = at + step
            while 0 <= place < len(after) and abs(place - at) < 200:
                other = after[place][1]
                base = partner.get(source.get(other))
                if base is not None and base.run is not None and base.key[0] == "c":
                    if (b"" if other.look is None else self.clean(other.look)) == said:
                        found = done.get(base, base)
                        out.given, out.joined = found.given, found.joined if found.joined is not None else base.run
                        out.run, out.look = base.run, base.look
                        return
                    near = near or (base, other)
                    break
                place += step
        if near is not None:
            base, other = near
            holder = etree.Element(_RUN)
            if base.look is not None:
                holder.append(copy.deepcopy(base.look))
            self.merge.child(holder, holder.find(_RPR), other.look, token.look)
            out.given = holder.find(_RPR) if holder.find(_RPR) is not None else etree.Element(_RPR)
            out.joined = (canonical(out.given, "docx"),)

    @staticmethod
    def unseen(mine: dict, olds: list, news: list, matched: set[Token], written: list, done: dict) -> None:
        """Put in *written* the file's tokens the editor does not show, each after the one before it."""
        for old in olds:
            anchor, cut = None, False
            for token in mine[old]:
                if token in matched:
                    if token in done:
                        anchor, cut = done[token], False
                    else:
                        cut = True
                    continue
                if token.element.tag in _NOISE and cut:
                    continue
                kept = replace(token, source=token, joined=token.run)
                if anchor is None:
                    at, home = 0, news[0]
                else:
                    at = next(index for index, (_, one) in enumerate(written) if one is anchor)
                    at, home = at + 1, written[at][0]
                written.insert(at, (home, kept))
                anchor = kept

    # Runs

    def fill(self, paragraph: Element, row: list[Token], had: list[Token] | None) -> None:
        """Write the tokens *row* as the content of *paragraph*, which held *had*."""
        if had is not None and len(had) == len(row) and all(
                new.source is old and new.given is None and new.element is old.element and new.wraps == old.wraps
                for new, old in zip(row, had)):
            return
        properties = paragraph.find(_PPR)
        wrappers = {id(wrap): copy.deepcopy(wrap) for token in row for wrap in token.wraps}
        paragraph[:] = [] if properties is None else [properties]
        opened: list[tuple[object, Element]] = []
        run = text = None
        texts: dict[Element, bool] = {}
        held = joined = None
        for token in row:
            keys = [self.wrap_id(wrap) for wrap in token.wraps]
            depth = 0
            while depth < min(len(keys), len(opened)) and opened[depth][0] == keys[depth]:
                depth += 1
            if depth < len(opened) or depth < len(keys):
                del opened[depth:]
                for wrap, key in zip(token.wraps[depth:], keys[depth:]):
                    shell = self.shell(wrappers[id(wrap)], wrap)
                    (opened[-1][1] if opened else paragraph).append(shell)
                    opened.append((key, _core(shell)))
                run = None
            parent = opened[-1][1] if opened else paragraph
            if token.run is None:
                parent.append(copy.deepcopy(token.element))
                run = None
                continue
            if run is None or token.joined is not joined and token.joined != joined:
                run = etree.SubElement(parent, _RUN)
                if token.source is not None or token.given is None:
                    for name, value in token.run.attrib.items():
                        run.set(name, value)
                look = token.given if token.given is not None else token.look
                if look is not None and (len(look) or token.given is None):
                    run.append(copy.deepcopy(look))
                joined, text = token.joined, None
            if token.key[0] != "c":
                run.append(copy.deepcopy(token.element))
                text = None
                continue
            tag = _DEL_TEXT if token.deleted else _T
            if text is None or text.tag != tag or token.source is not None and held is not None and held is not token.element:
                text = etree.SubElement(run, tag)
                text.text = ""
                held = None
            if token.source is not None:
                held = token.element
            text.text += token.key[1]
            texts[text] = texts.get(text) or token.source is not None and token.element.get(_XML_SPACE) is not None
        for text, spaced in texts.items():
            if spaced or text.text != text.text.strip():
                text.set(_XML_SPACE, "preserve")

    def wrap_id(self, wrap: Element) -> object:
        """What tells one link or tracked change from the next; the editor cuts one of its own at each run."""
        return self.wrap_key(wrap) if wrap.tag in _REVISIONS and wrap not in self.of.values() and wrap.getroottree().getroot() \
            not in self.o.roots.values() else id(wrap)

    def shell(self, made: Element, wrap: Element) -> Element:
        """A link, tracked change or control with nothing in it yet."""
        core = _core(made)
        core[:] = [kid for kid in core if kid.tag in (_w("smartTagPr"), _w("customXmlPr"))]
        made.tail = None
        if wrap.getroottree().getroot() in self.o.roots.values():
            return made
        return self.new_shell(made)

    def new_shell(self, made: Element) -> Element:
        for one in list(made.iter(etree.Element)):
            _ordered(one)
            self.numbers_given(one)
            for name, value in one.attrib.items():
                if value.startswith("\ufdd0"):
                    one.set(name, self.given(one, name, value[1:]))
        return made

    # Comments and the other parts

    def comments(self) -> None:
        """What the owner did to the comments in the file: written, changed, resolved, deleted."""
        name, threads = "word/comments.xml", "word/commentsExtended.xml"
        old, new = ({one.get(_ID): one for one in side.all(name, "comment")} for side in (self.n0, self.n1))
        was, now = (_threads(side.root(threads)) for side in (self.n0, self.n1))
        paragraph: dict[str, str] = {}  # the file's paragraph id of n1's
        mine = {one.get(_ID): one for one in self.o.all(name, "comment")}
        for theirs, one in new.items():
            before = old.get(theirs)
            there = mine.get(self.comment_ids.get(theirs, "")) if before is not None else None
            last = _last_id(one)
            if there is not None:
                if last and _last_id(there):
                    paragraph[last] = _last_id(there)
                if _text(before) != _text(one):
                    self.changed.add(name)
                    for block in kids(there):
                        there.remove(block)
                    self.wording(there, one, paragraph.get(last))
                continue
            if theirs not in self.wrote:
                if before is not None:
                    continue
                # An answer, or one whose place the text does not name.
                self.comment(theirs)
            root = self.related(name, f"{_OFFICE}comments", f"{_ML}comments+xml", _w("comments"))
            made = etree.SubElement(root, _w("comment"))
            made.set(_ID, self.wrote[theirs])
            for key in ("author", "date", "initials"):
                if one.get(_w(key)):
                    made.set(_w(key), one.get(_w(key)))
            paragraph[last] = self.para_id()
            self.wording(made, one, paragraph[last])
        for theirs, one in old.items():
            if theirs not in new and (there := mine.get(self.comment_ids.get(theirs, ""))) is not None:
                there.getparent().remove(there)
                self.changed.add(name)
                self.unthread(_last_id(there))
        for theirs, entry in now.items():
            if theirs in was and was[theirs] == entry or theirs not in paragraph or theirs not in was and entry == ("0", None):
                continue
            self.thread(paragraph[theirs], entry[0], paragraph.get(entry[1]))

    def para_id(self) -> str:
        used = {one.get(_PARA_ID) for root in self.o.roots.values() if root is not None for one in root.iter(_P)}
        number = 0x5A000000
        while f"{number:08X}" in used | self.para_ids:
            number += 1
        self.para_ids.add(f"{number:08X}")
        return f"{number:08X}"

    def wording(self, made: Element, one: Element, last: str | None) -> None:
        """The text of n1's comment *one* in *made*, plain: the editor sets its own font on each."""
        texts = ["".join(text.text or "" for text in paragraph.iter(_T)) for paragraph in one.iter(_P)] or [""]
        for index, words in enumerate(texts):
            paragraph = etree.SubElement(made, _P)
            if index == len(texts) - 1:
                paragraph.set(_PARA_ID, last or self.para_id())
            text = etree.SubElement(etree.SubElement(paragraph, _RUN), _T)
            text.text = words
            if words != words.strip():
                text.set(_XML_SPACE, "preserve")

    def thread(self, paragraph: str, done: str, parent: str | None) -> None:
        name = "word/commentsExtended.xml"
        root = self.o.root(name)
        entry = next((one for one in kids(root) if one.get(f"{{{_W15}}}paraId") == paragraph), None)
        if entry is None:
            if root is None:
                root = etree.Element(f"{{{_W15}}}commentsEx", nsmap={"w15": _W15})
                self.add(name, root, f"{_ML}commentsExtended+xml")
                rels = f"{posixpath.dirname(self.o.main)}/_rels/{posixpath.basename(self.o.main)}.rels"
                links = self.o.root(rels)
                ids = {one.get("Id") for one in kids(links)}
                rid = next(f"rId{number}" for number in range(1, len(ids) + 2) if f"rId{number}" not in ids)
                etree.SubElement(links, f"{_RELS}Relationship", Id=rid, Target="commentsExtended.xml",
                                 Type="http://schemas.microsoft.com/office/2011/relationships/commentsExtended")
                self.changed.add(rels)
            entry = etree.SubElement(root, f"{{{_W15}}}commentEx")
            entry.set(f"{{{_W15}}}paraId", paragraph)
        if parent is not None:
            entry.set(f"{{{_W15}}}paraIdParent", parent)
        entry.set(f"{{{_W15}}}done", done)
        self.changed.add(name)

    def unthread(self, paragraph: str | None) -> None:
        name = "word/commentsExtended.xml"
        for entry in kids(self.o.root(name)):
            if paragraph and entry.get(f"{{{_W15}}}paraId") == paragraph:
                entry.getparent().remove(entry)
                self.changed.add(name)

    def rest(self) -> None:
        """The owner's changes to the other parts, which the splice writes or refuses by their name."""
        known = {name for story in self.stories for name in story[1:]} | {"word/commentsExtended.xml", "word/comments.xml"}
        for name in self.n0.parts:
            if name in known or name == "word/numbering.xml" or _OWN.fullmatch(name) or re.fullmatch(r"word/(header|footer)\d*\.xml", name):
                continue
            before, after = self.n0.root(name), self.n1.root(name)
            if after is None or self.n0.parts[name] == self.n1.parts[name] or name not in self.o.parts:
                continue
            if name == "word/styles.xml":
                self.restyled(before, after)
            elif self.clean(before) != self.clean(after):
                self.merge.inside(self.o.root(name), before, after)
                self.changed.add(name)

    def restyled(self, before: Element, after: Element) -> None:
        was, now, mine = ({one.get(_w("styleId")): one for one in root.findall(_w("style"))} for root in (
            before, after, self.o.root("word/styles.xml")))
        for theirs, style in now.items():
            there = mine.get(self.style_ids.get(theirs, ""))
            if there is not None and theirs in was and self.clean(was[theirs]) != self.clean(style):
                ids = there.get(_w("styleId"))
                self.merge.inside(there, was[theirs], style)
                there.set(_w("styleId"), ids)
                self.changed.add("word/styles.xml")

    # What the editor does not show

    def lost(self) -> list[str]:
        out: list[str] = []
        shown = {element for element in self.of.values()}
        for part, _, _ in self.stories:
            if part == "word/comments.xml":
                out += ["a comment"] * (len(kids(self.o.root(part))) > len(self.comment_ids))
                continue
            for block in self.o.root(part).iter(_P, _TBL):
                if block not in shown and not any(parent.tag in _DRAWN for parent in block.iterancestors()) and (_text(block).strip() or _pictures(block)):
                    out.append(f"“{_text(block).strip()[:40]}”" if _text(block).strip() else "a picture")
        for theirs, mine in list(self.of.items()):
            if theirs.tag != _P or mine.tag != _P:
                continue
            a, b = list(tokens(mine)), list(tokens(theirs))
            partner: dict[Token, Token] = {}
            self.match(a, b, partner)
            held = set(partner.values())
            words = "".join(token.key[1] for token in a if token not in held and token.key[0] == "c").strip()
            if words:
                out.append(f"“{words[:40]}”")
            for token in a:
                if token not in held and token.element.tag in _DRAWN | {_w("sym"), _w("ruby")} | set(_NOTES):
                    out.append("a picture or drawing" if token.element.tag in _DRAWN else local(token.element))
            if any(token.element.tag in _DRAWN for token in a):
                for drawing in (token for token in b if token in partner and token.element.tag in _DRAWN):
                    if len(_pictures(partner[drawing].element)) and not _pictures(drawing.element):
                        out.append("a picture")
        return list(dict.fromkeys(out))


def _matched(a: list[Element], b: list[Element]) -> list[tuple[int, int]]:
    """The comments of *a* and *b* that are the same: by author, time and words, then by less."""
    out, left_a, left_b = [], list(range(len(a))), list(range(len(b)))
    for key in (lambda one: (one.get(_w("author")), one.get(_w("date")), _text(one)),
                lambda one: (one.get(_w("author")), one.get(_w("date"))), lambda one: (one.get(_w("author")), _text(one))):
        places: dict[tuple, list[int]] = {}
        for i in left_a:
            places.setdefault(key(a[i]), []).append(i)
        for j in list(left_b):
            if places.get(key(b[j])):
                i = places[key(b[j])].pop(0)
                out.append((i, j))
                left_a.remove(i)
                left_b.remove(j)
    return out


def _pictures(element: Element) -> list[Element]:
    return [one for one in element.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip",
                                        "{urn:schemas-microsoft-com:vml}imagedata")]


def _bare(element: Element) -> Element:
    out = copy.deepcopy(element)
    out.tail = None
    return out


def _mark(token: Token) -> tuple:
    element = token.element
    return element.tag, element.get(_w("name")) or element.get(_ID)


def _marks(before: list[Token], after: list[Token], source: dict[Token, Token]) -> dict[Token, Token]:
    """The marks of n0 that stand elsewhere in n1's text."""
    used = set(source.values())
    left = {_mark(token): token for token in before if token not in used and token.element.tag in _MARKS}
    return {token: left[_mark(token)] for token in after if token not in source and token.element.tag in _MARKS and _mark(token) in left}


def _core(wrap: Element) -> Element:
    held = wrap.find(_INSIDE[wrap.tag]) if wrap.tag in _INSIDE else None
    return wrap if held is None else held


def _text(element: Element) -> str:
    """The text of a block, but not that of the text boxes in it."""
    out, stack = [], [element]
    while stack:
        node = stack.pop()
        if node.tag in (_T, _DEL_TEXT):
            out.append(node.text or "")
        elif node.tag not in _DRAWN:
            stack += reversed(kids(node))
    return "".join(out)


def _blocks(holder: Element) -> list[Element]:
    return [kid for kid in holder if kid.tag in _BLOCKS]


def _through(holder: Element, tag: str) -> list[Element]:
    out = []
    for kid in kids(holder):
        if kid.tag == tag:
            out.append(kid)
        elif kid.tag in (_SDT, _w("customXml")):
            out += _through(_core(kid), tag)
    return out


def _rows(table: Element) -> list[Element]:
    return _through(table, _TR)


def _cells(row: Element) -> list[Element]:
    return _through(row, _TC)


def _ids(block: Element) -> list[str]:
    """The ids of the paragraphs of a block."""
    if block.tag == _P:
        return [block.get(_PARA_ID)] if block.get(_PARA_ID) else []
    return [one.get(_PARA_ID) for one in block.iter(_P) if one.get(_PARA_ID)]


def _threads(root: Element | None) -> dict[str, tuple[str, str | None]]:
    return {one.get(f"{{{_W15}}}paraId"): (one.get(f"{{{_W15}}}done", "0"), one.get(f"{{{_W15}}}paraIdParent")) for one in kids(root)}


def _last_id(comment: Element) -> str | None:
    paragraphs = comment.findall(_P)
    return paragraphs[-1].get(_PARA_ID) if paragraphs else None


def _key(element: Element) -> tuple:
    return element.tag, element.get(_w("type")) if local(element) in ("headerReference", "footerReference", "tblStylePr") else (
        element.get(_w("ilvl")) if element.tag == _w("lvl") else None)


def _rank(parent: Element, kid: Element) -> int:
    order = _ORDER.get(local(parent), {})
    return order.get(kid.tag, len(order))


def _ordered(element: Element) -> None:
    """The children of a list of properties put in the schema's order, which the editor does not keep."""
    order = _ORDER.get(local(element)) if element.tag.startswith(f"{{{W}}}") else None
    if order is None or local(element) in ("tbl", "tr", "tc", "sdt"):
        return
    listed = sorted(kids(element), key=lambda kid: order.get(kid.tag, len(order)))
    if listed != kids(element):
        element[:] = listed


def _unmerged(made: Element, element: Element) -> None:
    """Take out of *made*, a copy of the table or row *element*, the merge the editor begins in each cell of a
    new row though no cell goes on with it."""
    rows = [made] if made.tag == _TR else _rows(made)
    below = element.getnext() if made.tag == _TR else None
    for row, after in zip(rows, [*rows[1:], below]):
        goes_on = [cell.find(f"{_w('tcPr')}/{_w('vMerge')}") for cell in _cells(after)] if after is not None and after.tag == _TR else []
        if any(merge is not None and merge.get(_VAL) != "restart" for merge in goes_on):
            continue
        for cell in _cells(row):
            merge = cell.find(f"{_w('tcPr')}/{_w('vMerge')}")
            if merge is not None and merge.get(_VAL) == "restart":
                merge.getparent().remove(merge)


def _tidy(root: Element) -> None:
    """Take out what the editor writes that says nothing."""
    for one in list(root.iter(etree.Element))[::-1]:
        for name in ("beforeAutospacing", "afterAutospacing"):
            if one.get(_w(name)) == "0":
                del one.attrib[_w(name)]
        if one.tag == _w("br") and one.get(_w("type")) == "page":
            one.attrib.pop(_w("clear"), None)
        for name in [name for name in one.attrib if name == "oouserid" or name.startswith(_w("rsid"))]:
            del one.attrib[name]
        empty = one.tag in _EMPTY and not len(one) and not one.attrib or one.tag == _RUN and all(kid.tag == _RPR for kid in one) \
            or one.tag in (_w("ins"), _w("del")) and not len(one) and one.getparent() is not None and one.getparent().tag == _P \
            or one.tag == _w("isLgl") and one.get(_VAL) == "false" or one.tag == _w("highlight") and one.get(_VAL) == "none" \
            or one.tag == _w("shd") and one.get(_VAL) == "nil" and one.getparent() is not None and one.getparent().tag == _PPR
        if empty and one is not root:
            one.getparent().remove(one)


def _picture(choice: Element) -> Element | None:
    """The drawing of a plain picture that the editor writes in two versions, for Word of before 2010 too."""
    drawing = choice.find(f"{_MC}Choice/{_w('drawing')}")
    data = None if drawing is None else next(drawing.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}graphicData"), None)
    return drawing if data is not None and data.get("uri", "").endswith("/picture") else None


def _follows(place: Element, last: Element) -> bool:
    """Whether *place* stands after *last* in the file."""
    if place.getparent() is last.getparent():
        return place.getparent().index(place) > last.getparent().index(last)
    chain = [place, *place.iterancestors()]
    for one in (last, *last.iterancestors()):
        parent = one.getparent()
        found = next((other for other in chain if other.getparent() is parent), None)
        if parent is not None and found is not None:
            return parent.index(found) > parent.index(one)
    return True


def _after(holder: Element, last: Element, made: Element) -> None:
    if made.getparent() is not None:
        _taken(made)
    parent = last.getparent()
    parent.insert(parent.index(last) + 1, made)


def _taken(element: Element) -> None:
    parent = element.getparent()
    if parent is not None:
        parent.remove(element)
