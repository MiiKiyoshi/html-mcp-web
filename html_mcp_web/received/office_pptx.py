"""office.as_the_file for a PowerPoint file.

A slide of n0 is the file's in the same place, a shape the file's in the same place of the same kind. ONLYOFFICE
gives each shape on a slide a number of its own at opening, which it keeps while the file is open, so n0's and
n1's are paired by it, and a slide of n1 is n0's with the same shapes: its part is named by its place. A text has
nothing to name its paragraphs by, so it is read as one row of tokens (characters, breaks, fields, the ends of
its paragraphs), and what n0 and n1 share of it is the file's own.
"""
from __future__ import annotations

import copy
import hashlib
import posixpath
import re
from dataclasses import dataclass, replace

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.office import OFFICE, Merge, Side, Writer, alike, kids, local, pairs, refuse, rels_of
from html_mcp_web.received.package import PPTX_MAIN
from html_mcp_web.received.pptx_equations import equation_in, settle, versions

Element = etree._Element
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R = f"{{{OFFICE[:-1]}}}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_CHART = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_ALTERNATE = f"{_MC}AlternateContent"
_SHAPES = frozenset((*(f"{_P}{name}" for name in ("sp", "pic", "graphicFrame", "grpSp", "cxnSp", "contentPart")), _ALTERNATE))
_GROUP, _TREE = f"{_P}grpSp", f"{_P}spTree"
#: What a slide's copy has of its own; pictures and the layout are shared.
_OWN = ("notesSlide", "chart", "package", "diagramData", "diagramLayout", "diagramQuickStyle", "diagramColors", "diagramDrawing",
        "oleObject", "chartUserShapes", "chartStyle", "chartColorStyle")
_FILLS = "noFill solidFill gradFill blipFill pattFill grpFill"
_EFFECTS = "effectLst effectDag"
_COLORS = "scrgbClr srgbClr hslClr sysClr schemeClr prstClr"
#: The children of each list of properties in the schema's order; those in one tuple stand for each other.
_ORDER = {name: {f"{_A}{kid}": rank for rank, group in enumerate(order) for kid in group.split()} for name, order in {
    "spPr": ("xfrm", "custGeom prstGeom", _FILLS, "ln", _EFFECTS, "scene3d", "sp3d", "extLst"),
    "grpSpPr": ("xfrm", _FILLS, _EFFECTS, "scene3d", "extLst"),
    "ln": (_FILLS, "prstDash custDash", "round bevel miter", "headEnd", "tailEnd", "extLst"),
    "rPr": ("ln", _FILLS, _EFFECTS, "highlight", "uLnTx uLn", "uFillTx uFill", "latin", "ea", "cs", "sym", "hlinkClick",
            "hlinkMouseOver", "rtl", "extLst"),
    "pPr": ("lnSpc", "spcBef", "spcAft", "buClrTx buClr", "buSzTx buSzPct buSzPts", "buFontTx buFont",
            "buNone buAutoNum buChar buBlip", "tabLst", "defRPr", "extLst"),
    "bodyPr": ("prstTxWarp", "noAutofit normAutofit spAutoFit", "scene3d", "sp3d flatTx", "extLst"),
    "tcPr": ("lnL", "lnR", "lnT", "lnB", "lnTlToBr", "lnBlToTr", "cell3D", _FILLS, "headers", "extLst"),
    "tblPr": (_FILLS, _EFFECTS, "tableStyle tableStyleId", "extLst"),
    "blipFill": ("blip", "srcRect", "tile stretch"),
    "solidFill": (_COLORS,), "lnSpc": ("spcPct spcPts",), "spcBef": ("spcPct spcPts",), "spcAft": ("spcPct spcPts",),
}.items()}
_ORDER["endParaRPr"] = _ORDER["defRPr"] = _ORDER["rPr"]
for _name in ("lnL", "lnR", "lnT", "lnB"):
    _ORDER[_name] = _ORDER["ln"]
#: The places of a shape's number besides the shape itself.
_SVG = "{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip"
_AIMS = {f"{_A}stCxn": "id", f"{_A}endCxn": "id", **{f"{_P}{name}": "spid" for name in (
    "spTgt", "bldP", "bldDgm", "bldGraphic", "bldOleChart")}}
#: What a text's box is without a setting.
_BODY = {"numCol": "1", "spcCol": "0", "rtlCol": "0", "vertOverflow": "overflow", "horzOverflow": "overflow", "vert": "horz",
         "wrap": "square", "lIns": "91440", "rIns": "91440", "tIns": "45720", "bIns": "45720", "anchor": "t", "anchorCtr": "0",
         "forceAA": "0", "fromWordArt": "0", "compatLnSpc": "0", "upright": "0", "rot": "0"}
#: What a page takes its settings from.
_ABOVE = frozenset(f"{OFFICE}{name}" for name in ("slideLayout", "slideMaster", "notesMaster"))
#: The parts the editor writes for itself at each save, and those told by others here.
_ITS_OWN = re.compile(r"(docProps/.*|\[Content_Types\]\.xml|(.*/)?_rels/.*|ppt/(presProps|viewProps|tableStyles)\.xml"
                      r"|ppt/(media|embeddings|slides|notesSlides|comments|printerSettings|fonts)/.*|ppt/commentAuthors\.xml|ppt/presentation\.xml|customXml/.*)")


@dataclass(eq=False)
class Token:
    """A character, break, field or paragraph's end of a text, with the look (a:rPr) it has."""

    key: tuple
    element: Element
    look: Element | None = None
    joined: object = None
    source: "Token | None" = None


def told(o: bytes, n0: bytes, n1: bytes, seen: tuple[bytes, bytes] | None = None) -> bytes:
    return _Told(o, n0, n1, seen).run()


def lost(o: bytes, n0: bytes) -> list[str]:
    return _Told(o, n0, n0, None).lost()


class _Told(Writer):
    def __init__(self, o: bytes, n0: bytes, n1: bytes, seen: tuple[bytes, bytes] | None):
        before = Side(n0, "the editor's output before the edit", "pptx")
        super().__init__(o, Side(o, "the file", "pptx"), before,
                         None if n1 is n0 else Side(n1, "the editor's output after the edit", "pptx"))
        self.seen = None if seen is None or seen == (o, n0) else _Told(*seen, seen[1], None)
        self.merge = Merge(self.clean, _key, _rank, self.new)
        self.cleaned: dict[Element, bytes] = {}
        self.of: dict[Element, Element] = {}  # the file's shape for n0's
        self.numbers: dict[str, str] = {}  # the numbers given to new shapes of the page being written
        self.pages: dict[str, str] = {}  # the file's page for n0's
        self.stays: dict[str, str] = {}  # n0's slide for n1's
        self.back: set[str] = set()  # the slides that were deleted and are again
        self.same_layout = self.furniture()
        if len(self.o.slides) != len(before.slides):
            raise refuse("the editor reads another number of slides than the file has")
        self.pair()

    # What stands for what

    def pair(self) -> None:
        for mine, theirs in zip(self.o.slides, self.n0.slides):
            for page, other in ((mine, theirs), (self.notes(self.o, mine), self.notes(self.n0, theirs))):
                if page is not None and other is not None:
                    self.pages[other] = page
                    self.trees(_tree(self.o.root(page)), _tree(self.n0.root(other)))
        if self.n1 is self.n0:
            self.meant(self.n0, {page: {} for page in self.n0.slides})
            return
        tops = {slide: _ids(self.n0.root(slide)) for slide in self.n0.slides}
        left = set(self.n0.slides)
        new = []
        for slide in self.n1.slides:
            ids = _ids(self.n1.root(slide))
            found = max(left, key=lambda one: len(tops[one] & ids), default=None)
            if found is not None and tops[found] & ids:
                self.stays[slide] = found
                left.discard(found)
            else:
                new.append(slide)
        for slide in new:  # one that was emptied, and is as before
            first = self.first(self.n1.root(slide))
            was = None if first is None else next((one for one in left if self.pages.get(one) == self.seen.page_of(first)), None)
            if was is not None:
                self.stays[slide] = was
                left.discard(was)
        new = [slide for slide in new if slide not in self.stays]
        if any(tops.values()) and not self.stays and not (len(self.n0.slides) == len(self.n1.slides) == 1 and self.emptied(*left, *new)):
            raise refuse("nothing of this file is left in the editor, or another document was opened there in its place")
        empty = [slide for slide in self.n0.slides if slide in left and not tops[slide]]
        bare = [slide for slide in new if not _ids(self.n1.root(slide))]
        for i, j in alike(empty, bare, lambda one: one, lambda one: 0):
            self.stays[bare[j]] = empty[i]
        order = [("was", slide) for slide in self.n0.slides], [("was", self.stays[slide]) if slide in self.stays else ("new", slide)
                                                               for slide in self.n1.slides]
        for i, j in alike(*order, lambda one: one, lambda one: 0):
            if order[1][j][0] == "new" and order[0][i][1] not in self.stays.values() and self.emptied(order[0][i][1], order[1][j][1]):
                self.stays[order[1][j][1]] = order[0][i][1]
        for slide, was in list(self.stays.items()):
            notes, before = self.notes(self.n1, slide), self.notes(self.n0, was)
            if notes is not None and before is not None:
                self.stays[notes] = before
        self.meant(self.n0, {})
        self.meant(self.n1, self.stays)

    def emptied(self, was: str, slide: str) -> bool:
        """Whether n1's *slide* is n0's *was* with all on it deleted: the editor puts its empty boxes there anew. With
        something drawn on it since, the notes or comments it still has tell it from a new one."""
        shapes, said = _shapes(_tree(self.n1.root(slide))), self.noted(self.n1, slide)
        kept = said and said == self.noted(self.n0, was) or self.comments(self.n1, slide)
        return bool(shapes) and self.same_layout.get(self.layout(self.n0, was)) == self.same_layout.get(self.layout(self.n1, slide)) \
            and self.comments(self.n0, was) == self.comments(self.n1, slide) and bool(kept or (
                all(shape.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph") is not None for shape in shapes)
                and not any(self.drawn(self.n0.root(other)) == self.drawn(self.n1.root(slide)) for other in self.n0.slides)))

    @staticmethod
    def notes(side: Side, slide: str) -> str | None:
        return next((target for kind, outside, target in side.links(slide).values()
                     if kind == f"{OFFICE}notesSlide" and target in side.parts), None)

    @staticmethod
    def comments(side: Side, slide: str) -> list[tuple]:
        """What the comments on *slide* say, by whom and when: the editor counts them and their parts anew."""
        root = side.root("ppt/commentAuthors.xml")
        names = {author.get("id"): author.get("name") for author in kids(root)}
        return [(names.get(one.get("authorId")), one.get("dt"), "".join(one.itertext()))
                for kind, _, part in side.links(slide).values() if kind == f"{OFFICE}comments"
                for one in kids(side.root(part))]

    @staticmethod
    def layout(side: Side, slide: str) -> str | None:
        return next((target for kind, _, target in side.links(slide).values() if kind == f"{OFFICE}slideLayout"), None)

    def trees(self, mine: Element, theirs: Element) -> None:
        self.of[theirs] = mine
        a, b = _shapes(mine), _shapes(theirs)
        for i, j in alike(a, b, lambda one: (_plain(one).tag, _name(one)), lambda one: _plain(one).tag):
            self.of[b[j]] = a[i]
            if b[j].tag == _GROUP:
                self.trees(_plain(a[i]), b[j])

    def furniture(self) -> dict[str, str]:
        """The file's master or layout of each of n0's and n1's."""
        def listed(side: Side) -> list[str]:
            out = []
            for tag, holder in (("sldMasterIdLst", side.main), ("notesMasterIdLst", side.main)):
                links = side.links(holder)
                for entry in kids(side.root(holder).find(f"{_P}{tag}")):
                    master = links[entry.get(f"{_R}id")][2]
                    out.append(master)
                    leads = side.links(master)
                    out += [leads[one.get(f"{_R}id")][2] for one in kids(side.root(master).find(f"{_P}sldLayoutIdLst"))
                            if one.get(f"{_R}id") in leads]
            return out
        mine = listed(self.o)
        found = {}
        for side in (self.n0, self.n1):
            theirs = listed(side)
            for i, j in alike(mine, theirs, *(lambda one, name=name: (one.split("/")[1], name(one)) for name in (
                    lambda one: _titled((self.o if one in mine else side).root(one)), lambda one: 0))):
                found[theirs[j]] = mine[i]
        return found

    def meant(self, side: Side, stays: dict[str, str]) -> None:
        """Write in the pages of *side* each relationship as what it leads to, and each shape's number as the
        file's; one of a new shape begins with "\ufdd0"."""
        for page in [name for name in side.parts if re.fullmatch(r"ppt/(slides|notesSlides)/[^/]+\.xml", name)]:
            root, was = side.root(page), page if side is self.n0 else stays.get(page)
            numbers = {}
            for shape in _every(root):
                before = shape if side is self.n0 else None
                mine = self.of.get(before)
                if mine is not None:
                    numbers.setdefault(_number(shape), _number(mine))
            if side is not self.n0:
                first = self.first(root)
                numbers = {} if first is None else dict(self.seen.given_numbers[self.seen.named_of(first)])
                numbers |= self.given_numbers.get(was, {})
            elif side is self.n0:
                self.given_numbers[page] = numbers
            for one in root.iter(f"{_A}bodyPr"):
                if "compatLnSpc" in one.attrib and "fromWordArt" in one.attrib:
                    # Written with every setting there is once the editor fitted the text.
                    for name in [name for name, value in _BODY.items() if one.get(name) == value and name not in self.apart(side, page)]:
                        del one.attrib[name]
            for one in root.iter(etree.Element):
                if one.tag in _AIMS:
                    value = one.get(_AIMS[one.tag])
                    if value:
                        one.set(_AIMS[one.tag], numbers.get(value, f"\ufdd0{value}"))
                for name in [name for name in one.attrib if name.startswith(_R)]:
                    if one.get(name):
                        kind, what = side.meaning(page, one.get(name))
                        if kind in _OWN and what in side.parts:  # a copy of a chart is the same chart
                            what = f"{what}#{hashlib.sha256(self.said(side, what)).hexdigest()}"
                        one.set(name, f"\ufdd0{kind} {what}")

    def apart(self, side: Side, page: str) -> set[str]:
        """The settings of a text's box that the layout or master of *page* gives some box other than they are without."""
        found = {name for one in (() if side.root(page) is None else side.root(page).iter(f"{_A}bodyPr"))
                 for name, value in one.attrib.items() if value != _BODY.get(name)} if "Layout" in page or "Master" in page else set()
        return found.union(*(self.apart(side, part) for kind, _, part in side.links(page).values()
                             if kind in _ABOVE and not ("Master" in page)))

    @property
    def given_numbers(self) -> dict[str, dict[str, str]]:
        return self.__dict__.setdefault("_numbers", {})

    # Comparing and writing

    def clean(self, element: Element) -> bytes:
        if element not in self.cleaned:
            bare = _tidied(element)
            for one in list(bare.iter(etree.Element)):
                if local(one) == "cNvPr":
                    one.attrib.pop("id", None)
                for name, value in one.attrib.items():
                    if name.startswith(_R) and "#" in value and value[1:].partition(" ")[0] in _OWN:
                        one.set(name, value.partition("#")[2])
                if one.tag == f"{_A}fld":
                    one.attrib.pop("id", None)
                    if one.get("type") == "slidenum":
                        for text in one.iter(f"{_A}t"):
                            text.text = ""
                if one.tag == f"{_A}ext" and "creationId" in (local(one[0]) if len(one) and isinstance(one[0].tag, str) else ""):
                    one[:] = []
            self.cleaned[element] = b"" if _empty(bare) else canonical(bare, "opc")
        return self.cleaned[element]

    def new(self, element: Element) -> Element | None:
        """A copy of n1's *element* as the file writes it, or None for one that says nothing."""
        out = _tidied(element)
        if _empty(out):
            return None
        for one in out.iter(etree.Element):
            if local(one) == "cNvPr" and one.getparent() is not None and one.getparent().getparent() is not None \
                    and one.getparent().getparent().tag != _TREE:
                one.set("id", self.number(one.get("id")))
            for name, value in one.attrib.items():
                if value.startswith("\ufdd0"):
                    if name.startswith(_R):
                        kind, _, what = value[1:].partition(" ")
                        one.set(name, self.link(kind, what.partition("#")[0] if kind in _OWN else what))
                    else:
                        one.set(name, self.numbers.get(value[1:], value[1:]))
        etree.cleanup_namespaces(out)
        return out

    def number(self, theirs: str) -> str:
        """The number of a shape new on the page."""
        if theirs not in self.numbers:
            taken = [int(_number(shape)) for shape in _every(self.o.root(self.part)) if _number(shape).isdigit()]
            self.numbers[theirs] = str(max([1, *taken, *map(int, self.numbers.values())]) + 1)
        return self.numbers[theirs]

    def linked(self, kind: str, what: str) -> str:
        if kind == "slide":  # a link to a slide of the deck, by n1's part or n0's
            return self.slide_of.get(what) or self.pages.get(what) or what
        if kind == "slideLayout" and what in self.same_layout:
            return self.same_layout[what]
        return super().linked(kind, what)

    # The edit

    def run(self) -> bytes:
        self.slide_of = {slide: self.pages[was] for slide, was in self.stays.items() if was in self.pages}
        self.rest()
        if self.uneven(self.n1) > self.uneven(self.n0):
            raise refuse("the editor left a row of a table with fewer or more cells than the table has columns, as it does when a "
                         "column is deleted that merged cells reach over; undo that, or do it in PowerPoint")
        for slide in self.n1.slides:
            if slide not in self.stays:
                continue
            was = self.stays[slide]
            layouts = [self.same_layout.get(self.layout(side, page)) for side, page in ((self.n0, was), (self.n1, slide))]
            if layouts[0] != layouts[1]:
                raise refuse("the editor gave a slide another layout, which cannot be written into the file yet; undo it to save the rest")
            self.page(self.pages[was], was, slide)
            notes, before = self.notes(self.n1, slide), self.notes(self.n0, was)
            if notes is None or before is None:
                if notes is not None and _words(self.n1.root(notes)):
                    raise refuse("speaker notes for a slide that has no notes page cannot be written into the file yet; "
                                 "undo them, or write them in PowerPoint")
            elif before in self.pages:
                self.page(self.pages[before], before, notes)
            elif _words(self.n0.root(before)) != _words(self.n1.root(notes)):
                raise refuse("speaker notes for a slide that has no notes page cannot be written into the file yet; undo "
                             "them, or write them in PowerPoint")
        order = []
        for slide in self.n1.slides:
            if slide not in self.stays:
                self.slide_of[slide] = self.bring(slide)
            order.append(self.slide_of[slide])
        gone = [slide for slide in self.o.slides if slide not in order]
        if order != self.o.slides:
            self.listed(order, gone)
        if not self.changed and not self.written:
            return self.data
        return self.package(self.unreached(gone))

    @staticmethod
    def uneven(side: Side) -> int:
        """How many rows of tables have not a cell for each column; PowerPoint takes such a file for a broken one."""
        return sum(len(row.findall(f"{_A}tc")) != len(table.findall(f"{_A}tblGrid/{_A}gridCol"))
                   for slide in side.slides for table in side.root(slide).iter(f"{_A}tbl") for row in table.findall(f"{_A}tr"))

    def page(self, part: str, was: str, now: str) -> None:
        old, new = self.n0.root(was), self.n1.root(now)
        if self.n0.parts[was] == self.n1.parts[now] or self.clean(old) == self.clean(new) and _numbers(old) == _numbers(new):
            return
        mine = self.o.root(part)
        self.changed.add(part)
        if (first := self.first(new)) is not None and self.seen.clean(first) == self.clean(new) and _numbers(first) == _numbers(new):
            self.o.roots[part] = copy.deepcopy(self.seen.o.root(self.seen.page_of(first)))
            return
        self.told(part, mine, old, new)

    def told(self, part: str, mine: Element, old: Element, new: Element) -> None:
        """The change from the page *old* to *new* done on the file's page *part*, whose root is *mine*."""
        self.part, self.numbers, self.old = part, {}, old
        self.attributes(mine, old, new)
        sheets = [side.find(f"{_P}cSld") for side in (mine, old, new)]
        self.merge.child(sheets[0], *(sheet.find(f"{_P}bg") for sheet in sheets))
        if sheets[0].find(f"{_P}bg") is not None:
            sheets[0].insert(0, sheets[0].find(f"{_P}bg"))
        self.container(_tree(mine), _tree(old), _tree(new))
        for find in (lambda side: side.find(f"{_P}clrMapOvr"), _transition):
            self.replaced(mine, find(mine), find(old), find(new))
        self.timing(*(side.find(f"{_P}timing") for side in (mine, old, new)), mine)

    def first(self, page: Element) -> Element | None:
        """The slide as the editor opened it that *page* of n1 is, or None."""
        if self.seen is None or not (ids := _ids(page)):
            return None
        return next((root for name, root in self.seen.n0.roots.items() if name in self.seen.pages and _ids(root) & ids), None)

    def named_of(self, root: Element) -> str:
        return next(name for name, one in self.n0.roots.items() if one is root)

    def page_of(self, root: Element) -> str:
        return self.pages[self.named_of(root)]

    def replaced(self, parent: Element, mine: Element | None, old: Element | None, new: Element | None) -> None:
        """A setting taken whole."""
        if self.merge.same(old, new):
            return
        made = None if new is None else self.new(new)
        if mine is not None and made is not None:
            parent.replace(mine, made)
        elif mine is not None:
            parent.remove(mine)
        elif made is not None:
            at = next((index for index, kid in enumerate(parent) if kid.tag in (f"{_P}timing", f"{_P}extLst")), len(parent))
            parent.insert(at, made)

    @staticmethod
    def attributes(mine: Element, old: Element, new: Element) -> None:
        for name in {*old.attrib, *new.attrib}:
            if old.get(name) != new.get(name):
                if new.get(name) is None:
                    mine.attrib.pop(name, None)
                else:
                    mine.set(name, new.get(name))

    def container(self, mine: Element, old: Element, new: Element) -> None:
        """The shapes of a slide or a group."""
        page_new = new.getroottree().getroot()
        inside = {_number(shape): shape for shape in reversed(_shapes(old))}
        elsewhere = {_number(shape): shape for shape in reversed(_every(self.old))}
        now = {_number(shape) for shape in _every(page_new)}
        last: Element | None = None
        for shape in _shapes(new):
            was = inside.get(_number(shape)) if _number(shape) in inside else elsewhere.get(_number(shape))
            if was is not None and (was not in self.of or _plain(was).tag != _plain(shape).tag or was in self.placed):
                was = None
            if was is None:
                place = self.again(shape)
                if place is None:
                    if shape.tag == _GROUP:
                        place = self.group(shape)
                    else:
                        place = self.new(shape)
            else:
                self.placed.add(was)
                place = self.of[was]
                if self.clean(was) != self.clean(shape) or shape.tag == _GROUP and _numbers(was) != _numbers(shape):
                    back = self.again(shape)
                    if back is not None:
                        place.getparent().replace(place, back)
                        self.of[was] = place = back
                    else:
                        self.shape(place, was, shape)
                        place = self.of[was]
            if place.getparent() is not mine or last is not None and mine.index(place) < mine.index(last):
                if last is None:
                    first = next((index for index, kid in enumerate(mine) if kid.tag in _SHAPES), None)
                    end = next((index for index, kid in enumerate(mine) if kid.tag == f"{_P}extLst"), len(mine))
                    mine.insert(end if first is None else first, place)
                else:
                    mine.insert(mine.index(last) + 1, place)
            last = place
        for number, was in inside.items():
            if number not in now and was in self.of and self.of[was].getparent() is mine:
                mine.remove(self.of[was])

    @property
    def placed(self) -> set[Element]:
        return self.__dict__.setdefault("_placed", set())

    def group(self, shape: Element) -> Element:
        """A new group, of shapes the page has and new ones."""
        shell = copy.deepcopy(shape)
        for kid in _shapes(shell):
            shell.remove(kid)
        made = self.new(shell)
        self.container(made, shell, shape)
        return made

    def again(self, shape: Element) -> Element | None:
        """The file's own shape for one that is again as the editor opened it, or None."""
        if self.seen is None:
            return None
        for page in self.seen.n0.slides:
            for was in _shapes(_tree(self.seen.n0.root(page))):
                if _number(was) == _number(shape) and was in self.seen.of and self.seen.clean(was) == self.clean(shape):
                    back = self.seen.of[was]
                    if back.getroottree().getroot() is self.seen.o.root(self.part) and _number(back) not in {
                            _number(one) for one in _every(self.o.root(self.part))} - {_number(self.of[one]) for one in self.of if _number(one) == _number(was)}:
                        return copy.deepcopy(back)
        return None

    def shape(self, place: Element, was: Element, shape: Element) -> None:
        if shape.tag != _ALTERNATE and (boxes := versions(place)):
            before = copy.deepcopy(boxes[0])
            self.shape(boxes[0], was, shape)
            if equation_in(boxes[0]):
                settle(place, before)
            else:  # without its equation it is a shape as any other
                place.getparent().replace(place, boxes[0])
                boxes[0].tail = None
                self.of[was] = boxes[0]
            return
        if place.tag == _ALTERNATE and shape.tag != _ALTERNATE:
            for version in kids(place):
                if _shapes(version):
                    self.shape(_shapes(version)[0], was, shape)
            return
        for kid in dict.fromkeys(one.tag for one in (*was, *shape) if isinstance(one.tag, str)):
            mine, old, new = (side.find(kid) for side in (place, was, shape))
            if kid in _SHAPES or self.merge.same(old, new):
                continue
            if kid == f"{_P}txBody" and None not in (mine, old, new):
                self.text(mine, old, new)
            elif kid == f"{_A}graphic":
                tables = [side.find(f"{_A}graphicData/{_A}tbl") for side in (mine, old, new)]
                if None in tables:
                    self.replaced(place, mine, old, new)
                else:
                    self.table(*tables)
            elif mine is None and new is not None:
                made = self.new(new)
                if made is not None:
                    order = [one.tag for one in shape]
                    before = set(order[order.index(kid) + 1:])
                    at = next((index for index, one in enumerate(place) if one.tag in before), len(place))
                    place.insert(at, made)
            else:
                self.merge.child(place, mine, old, new)
        if shape.tag == _GROUP:
            self.container(place, was, shape)

    # Tables

    def table(self, mine: Element, old: Element, new: Element) -> None:
        self.merge.child(mine, *(side.find(f"{_A}tblPr") for side in (mine, old, new)))
        grids = [side.find(f"{_A}tblGrid") for side in (mine, old, new)]
        rows = [side.findall(f"{_A}tr") for side in (mine, old, new)]
        if len(rows[0]) != len(rows[1]) or len(grids[0]) != len(grids[1]):
            raise refuse("the editor reads a table otherwise than the file has it")
        same_rows = {j: i for i, j in alike(rows[1], rows[2], self.clean, _words, lambda row: 0)}
        width = [len(grid) for grid in grids]
        if width[1] == width[2]:
            columns = {j: j for j in range(width[2])}
        else:
            texts = [[tuple(_words(row[at]) if at < len(row) else "" for row in side) for at in range(count)]
                     for side, count in ((rows[1], width[1]), (rows[2], width[2]))]
            both = [[tuple(text for at, text in enumerate(column) if at in keep) for column in side] for side, keep in (
                (texts[0], set(same_rows.values())), (texts[1], set(same_rows)))]
            columns = {j: i for i, j in alike(*both, lambda column: column, lambda column: column[:1])}
        made = [grids[0][columns[at]] if at in columns else self.new(column) for at, column in enumerate(grids[2])]
        for at, column in enumerate(grids[2]):
            if at in columns:
                self.attributes(made[at], grids[1][columns[at]], column)
        grids[0][:] = made
        written = []
        for at, row in enumerate(rows[2]):
            if at not in same_rows:
                written.append(self.new(row))
                continue
            place, was = rows[0][same_rows[at]], rows[1][same_rows[at]]
            self.attributes(place, was, row)
            cells = [side.findall(f"{_A}tc") for side in (place, was, row)]
            row_now = []
            for index, cell in enumerate(cells[2]):
                if index not in columns:
                    row_now.append(self.new(cell))
                    continue
                here, before = cells[0][columns[index]], cells[1][columns[index]]
                self.attributes(here, before, cell)
                body = [side.find(f"{_A}txBody") for side in (here, before, cell)]
                if self.clean(body[1]) != self.clean(body[2]):
                    self.text(*body)
                settings = [side.find(f"{_A}tcPr") for side in (here, before, cell)]
                if settings[0] is None and not self.merge.same(*settings[1:]):
                    settings[0] = etree.SubElement(here, f"{_A}tcPr")
                self.merge.child(here, *settings)
                row_now.append(here)
            place[:] = [*row_now, *(kid for kid in place if kid.tag != f"{_A}tc")]
            written.append(place)
        first = mine.index(rows[0][0]) if rows[0] else len(mine)
        for row in rows[0]:
            mine.remove(row)
        for offset, row in enumerate(written):
            mine.insert(first + offset, row)

    # Texts

    def text(self, mine: Element, old: Element, new: Element) -> None:
        """The change from *old* to *new* done on the file's text *mine*."""
        for name in ("bodyPr", "lstStyle"):
            self.merge.child(mine, *(side.find(f"{_A}{name}") for side in (mine, old, new)))
        have, before, after = (list(_tokens(side)) for side in (mine, old, new))
        partner = {before[j]: have[i] for i, j in pairs([token.key for token in have], [token.key for token in before])}
        source = {after[j]: before[i] for i, j in pairs([token.key for token in before], [token.key for token in after])}
        out: dict[Token, Token] = {}
        written = []
        for at, token in enumerate(after):
            base = partner.get(source.get(token))
            if base is not None:
                made = self.kept(base, source[token], token)
                out[base] = made
            elif token in source and self.says(source[token]) == self.says(token):
                continue  # the editor's own
            else:
                made = self.fresh(at, after, source, partner)
            written.append(made)
        matched, anchor, cut = set(partner.values()), None, False
        for token in have:  # what the editor does not show stays where it stands
            if token in matched:
                cut = token not in out
                anchor = out.get(token, anchor)
            elif cut:
                raise refuse("something the editor does not show would go with the deleted text")
            else:
                kept = replace(token, source=token)
                written.insert(0 if anchor is None else written.index(anchor) + 1, kept)
                anchor = kept
        if not written or written[-1].key != ("p",):
            raise refuse("the editor's text does not end")
        ends = [paragraph for paragraph in mine if paragraph.tag == f"{_A}p"]
        for paragraph in ends:
            mine.remove(paragraph)
        for paragraph in _paragraphs(written):
            mine.append(paragraph)

    def says(self, token: Token) -> tuple:
        look = b"" if token.look is None else self.clean(token.look)
        if token.key == ("p",):
            return look, *(b"" if part is None else self.clean(part) for part in (token.element.find(f"{_A}pPr"),))
        return look, b"" if token.key[0] == "c" else self.clean(token.element)

    def kept(self, base: Token, old: Token, token: Token) -> Token:
        """The file's token *base* with what the owner changed between *old* and *token*."""
        out = replace(base, source=base)
        a, b = self.says(old), self.says(token)
        if a[0] != b[0]:
            out.look = self.looked(base.look, old.look, token.look, token.key == ("p",))
            out.joined = (b"" if out.look is None else canonical(out.look, "opc"),)
        if a[1] != b[1]:
            if token.key == ("p",):
                out.element = self.ended(base, old, token)
            else:
                out.element = self.new(token.element)
        return out

    def looked(self, mine: Element | None, old: Element | None, new: Element | None, end: bool = False) -> Element | None:
        holder = etree.Element(f"{_A}r")
        if mine is not None:
            holder.append(copy.deepcopy(mine))
        if mine is None and new is not None:
            made = self.new(new)
            was = None if old is None else self.new(old)
            if made is not None and was is not None:  # only what changed, not all the editor says there
                look = etree.SubElement(holder, new.tag)
                self.merge.inside(look, old, new)
            elif made is not None:
                holder.append(made)
        else:
            self.merge.child(holder, holder[0] if len(holder) else None, old, new)
        return holder[0] if len(holder) and (len(holder[0]) or holder[0].attrib) else None

    def ended(self, base: Token, old: Token, token: Token) -> Element:
        """A paragraph's settings, changed as the owner did."""
        out = etree.Element(f"{_A}p")
        settings = [side.element.find(f"{_A}pPr") for side in (base, old, token)]
        if settings[0] is not None:
            out.append(copy.deepcopy(settings[0]))
        elif not self.merge.same(*settings[1:]):
            etree.SubElement(out, f"{_A}pPr")
        self.merge.child(out, out.find(f"{_A}pPr"), *settings[1:])
        return out

    def fresh(self, at: int, after: list[Token], source: dict, partner: dict) -> Token:
        """A token the owner put in, in the look of the file's nearest where the editor gave it that one."""
        token = after[at]
        kind = token.key == ("p",)
        near = None
        for step in ((1, -1) if kind else (-1, 1)):
            place = at + step
            while 0 <= place < len(after) and (kind or after[place].key[0] in ("c", "o")):
                other = after[place]
                base = partner.get(source.get(other))
                if base is not None and (other.key == ("p",)) == kind and (kind or other.key[0] == "c"):
                    near = near or (base, other)
                    if self.says(other)[0] == self.says(token)[0] and (not kind or self.says(other) == self.says(token)):
                        near = base, other
                        step = 0
                    break
                place += step
            if step == 0:
                break
        out = replace(token, source=None)
        if near is None:
            out.look = None if token.look is None else self.new(token.look)
            if kind:
                out.element = etree.Element(f"{_A}p")
                settings = token.element.find(f"{_A}pPr")
                if settings is not None and (made := self.new(settings)) is not None:
                    out.element.append(made)
        else:
            base, was = near[0], source[near[1]]  # as it was before the edit, which may have changed that one too
            out.look = base.look if self.merge.same(was.look, token.look) else self.looked(base.look, was.look, token.look)
            if kind:
                out.element = self.ended(base, was, token)
        out.joined = (b"" if out.look is None else canonical(out.look, "opc"),)
        if near is not None and out.look is near[0].look:
            out.joined = near[0].joined
        if token.key[0] == "o":
            out.element = self.new(token.element)
        return out

    # Animations

    def timing(self, mine: Element | None, old: Element | None, new: Element | None, page: Element) -> None:
        """The animations a deleted shape takes along, and the paragraphs the others aim at."""
        if self.merge.same(old, new):
            return
        if None in (mine, old):
            raise refuse("the editor changed an animation, which cannot be written into the file yet")
        def aims(timing):
            return [] if timing is None else [one for one in timing.iter(*_AIMS) if one.get("spid")]
        def key(one):
            return one.tag, one.get("spid"), one.get("grpId"), one.get("build"), next(
                (up.get("presetID") for up in one.iterancestors() if up.get("presetID")), None)
        sides = [aims(side) for side in (mine, old, new)]
        if [key(one)[:2] for one in sides[0]] != [key(one)[:2] for one in sides[1]]:
            raise refuse("the editor reads the slide's animations otherwise than the file has them")
        same = {i: j for i, j in alike(sides[1], sides[2], lambda one: (key(one), self.clean(one)), key)}
        if len(same) != len(sides[2]):
            raise refuse("the editor added an animation, which cannot be written into the file yet")
        for index, one in enumerate(sides[0]):
            if index in same:
                ranges = [side.find(f"{_P}txEl/{_P}pRg") for side in (one, sides[1][index], sides[2][same[index]])]
                if None not in ranges:
                    self.attributes(*ranges)
                continue
            step = next((up for up in one.iterancestors(f"{_P}par") if up.find(f"{_P}cTn") is not None
                         and up.find(f"{_P}cTn").get("presetID")), one if one.tag != f"{_P}spTgt" else one.getparent().getparent())
            while step.getparent() is not None and step is not mine:
                parent = step.getparent()
                parent.remove(step)
                if len(parent) or parent is mine:
                    break
                step = parent if parent.tag != f"{_P}childTnLst" else parent.getparent().getparent()
        if not aims(mine):
            page.remove(mine)

    # Slides that come, go or move

    def bring(self, slide: str) -> str:
        """A new slide of n1 put in the file: a copy of the file's where it is one, else the editor's; its part."""
        root = self.n1.root(slide)
        self.vector(root)
        first = self.first(root)
        if first is not None and self.seen.page_of(first) not in self.o.parts:  # deleted, and back
            return self.returned(self.seen.page_of(first), first, slide, root)
        said = self.noted(self.n1, slide)
        twin = next((self.slide_of.get(other) for other in self.n1.slides if other in self.slide_of and other != slide
                     and self.noted(self.n1, other) == said and self.same_drawn(self.n1.root(other), root)), None)
        if twin is None and _ids(root):
            twin = next((self.pages[other] for other in self.n0.slides if self.noted(self.n0, other) == said
                         and self.same_drawn(self.n0.root(other), root)), None)
        notes = self.notes(self.n1, slide)
        if twin is not None:
            return self.copied(twin)
        if (source := self.like(slide)) is not None:
            return self.varied(slide, source)
        part = self.named("ppt/slides/slide1.xml")
        self.add(part, etree.Element(f"{_P}sld"), "application/vnd.openxmlformats-officedocument.presentationml.slide+xml")
        self.part, self.numbers = part, {}
        layout = next((target for kind, _, target in self.n1.links(slide).values() if kind == f"{OFFICE}slideLayout"), None)
        if layout not in self.same_layout:
            raise refuse("the editor put in a slide with a layout the file does not have")
        self.led(part, f"{OFFICE}slideLayout", self.same_layout[layout])
        changing = _transition(root)
        if changing is not None and not _noted(changing):
            root = copy.deepcopy(root)
            root.remove(_transition(root))
        self.o.roots[part] = self.new(root)
        if notes is not None and _words(self.n1.root(notes)):
            raise refuse("speaker notes for a new slide cannot be written into the file yet; undo them, or write them in PowerPoint")
        return part

    def noted(self, side: Side, slide: str) -> str:
        """The speaker notes of *slide*."""
        notes = self.notes(side, slide)
        return "" if notes is None else _words(side.root(notes))

    def vector(self, root: Element) -> None:
        """Give the pictures of *root* the drawing in SVG they were copied without."""
        kept = {}
        for side in (self.n0, self.n1):
            for page in side.slides:
                for drawing in side.root(page).iter(_SVG):
                    extensions = drawing.getparent().getparent()
                    kept.setdefault(extensions.getparent().get(f"{_R}embed"), extensions)
        for blip in root.iter(f"{_A}blip"):
            if blip.get(f"{_R}embed") in kept and blip.find(f"{_A}extLst") is None:
                blip.append(copy.deepcopy(kept[blip.get(f"{_R}embed")]))

    def like(self, slide: str) -> str | None:
        """The slide of n1 that the new *slide* was copied from and changed since: one on the same layout
        with the same notes or at least half of the shapes that hold something."""
        def shapes(page):
            return [self.clean(shape) for shape in _shapes(_tree(self.n1.root(page)))
                    if _words(shape) or shape.tag not in (f"{_P}sp", f"{_P}cxnSp")]
        mine, said, found = shapes(slide), self.noted(self.n1, slide), {}
        for other in self.slide_of:
            if other != slide and self.layout(self.n1, other) == self.layout(self.n1, slide):
                found[other] = self.noted(self.n1, other) == said, len(pairs(shapes(other), mine))
        best = max(found, key=found.get, default=None)
        return best if best is not None and (found[best][0] and said or found[best][1] * 2 >= max(len(mine), 1)) else None

    def varied(self, slide: str, source: str) -> str:
        """A copy of the file's slide that n1's *source* is, with what makes n1's *slide* another; its part."""
        part = self.copied(self.slide_of[source])
        self.differing(part, source, slide)
        notes, before, now = self.notes(self.o, part), self.notes(self.n1, source), self.notes(self.n1, slide)
        if self.noted(self.n1, source) != self.noted(self.n1, slide):
            if None in (notes, before, now):
                raise refuse("speaker notes for a new slide cannot be written into the file yet; undo them, or write them in PowerPoint")
            self.differing(notes, before, now)
        return part

    def differing(self, part: str, source: str, page: str) -> None:
        """What makes n1's *page* another than its *source* done on the file's *part*, a copy of that one's."""
        old, new, mine = self.n1.root(source), copy.deepcopy(self.n1.root(page)), self.o.root(part)
        self.trees(_tree(mine), _tree(old))
        a, b = _every(old), _every(new)
        same = {_number(b[j]): _number(a[i]) for i, j in alike(a, b, self.clean, lambda one: (_plain(one).tag, _name(one)))}
        numbers = self.given_numbers[self.stays[source]] if source in self.stays else {}
        for one in new.iter(etree.Element):
            if local(one) == "cNvPr" and one.get("id") in same:
                one.set("id", same[one.get("id")])
            aim = one.get(_AIMS[one.tag]) if one.tag in _AIMS else None
            if aim and aim[1:] in same:
                one.set(_AIMS[one.tag], numbers.get(same[aim[1:]], f"\ufdd0{same[aim[1:]]}"))
        self.changed.add(part)
        self.told(part, mine, old, new)

    def returned(self, part: str, first: Element, slide: str, root: Element) -> str:
        """The slide *part* the file had when the editor opened it, with what only it had, put back."""
        self.back.add(part)
        source, pending, back = self.seen.o, [part], []
        types = {entry.get("PartName"): entry.get("ContentType") for entry in kids(source.root("[Content_Types].xml"))}
        while pending:
            name = pending.pop()
            back.append(name)
            pending += [target for _, outside, target in source.links(name).values() if not outside
                        and target in source.parts and target not in self.o.parts and target not in (*back, *pending)]
            if rels_of(name) in source.parts:
                back.append(rels_of(name))
        for name in back:
            self.o.parts[name] = self.written[name] = source.parts[name]
            self.o.roots.pop(name, None)
            if f"/{name}" in types:
                self.typed(part=name, content=types[f"/{name}"])
        # What was changed on it before it was deleted, or is since it is back, is done on it as on one that stayed.
        name = self.seen.named_of(first)
        if self.seen.same_layout.get(self.layout(self.seen.n0, name)) != self.same_layout.get(self.layout(self.n1, slide)):
            raise refuse("a deleted slide came back with another layout; undo that or do it again")
        notes, before = self.notes(self.n1, slide), self.notes(self.seen.n0, name)
        for page, old, new in ((part, first, root), (self.seen.pages.get(before), before and self.seen.n0.root(before),
                                                     notes and self.n1.root(notes))):
            if page is None or new is None:
                if new is not None and _words(new):
                    raise refuse("speaker notes for a slide that has no notes page cannot be written into the file yet; "
                                 "undo them, or write them in PowerPoint")
            elif self.seen.clean(old) != self.clean(new) or _numbers(old) != _numbers(new):
                self.changed.add(page)
                self.trees(_tree(self.o.root(page)), _tree(old))
                self.told(page, self.o.root(page), old, new)
        return part

    def drawn(self, root: Element) -> bytes:
        """What a slide shows: a copy of a chart has lost its name and lock."""
        bare = copy.deepcopy(root)
        for frame in list(bare.iter(f"{_P}nvGraphicFramePr")):
            for one in frame:
                one.attrib.pop("name", None)
                one.attrib.pop("descr", None)
                if one.tag == f"{_P}cNvGraphicFramePr":
                    one[:] = []
        return self.clean(bare)

    def same_drawn(self, root: Element, copied: Element) -> bool:
        """Whether the slide *copied* shows what *root* does, and no alternative text given to a chart since."""
        texts = ([frame.find(f"{_P}cNvPr").get("descr") for frame in side.iter(f"{_P}nvGraphicFramePr")] for side in (root, copied))
        return self.drawn(root) == self.drawn(copied) and all(now in (None, "", was) for was, now in zip(*texts))

    def copied(self, part: str) -> str:
        """A copy of the file's slide *part* with its own notes, charts and drawings; its part."""
        names, pending = {part: self.named(part)}, [part]
        types = {entry.get("PartName"): entry.get("ContentType") for entry in kids(self.o.root("[Content_Types].xml"))}
        while pending:
            for kind, outside, target in self.o.links(pending.pop()).values():
                if not outside and kind.rpartition("/")[2] in _OWN and target in self.o.parts and target not in names:
                    names[target] = self.named(target, set(names.values()))
                    pending.append(target)
        for old, new in names.items():
            if old in self.changed:
                self.o.roots[new] = copy.deepcopy(self.o.root(old))
                self.changed.add(new)
            else:
                self.written[new] = self.o.parts[old]
            self.o.parts[new] = self.o.parts[old]
            if f"/{old}" in types:
                self.typed(part=new, content=types[f"/{old}"])
            links = self.o.root(rels_of(old))
            if links is not None:
                links = self.o.roots[rels_of(new)] = copy.deepcopy(links)
                self.changed.add(rels_of(new))
                for entry in kids(links):
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(old), entry.get("Target", "")))
                    if entry.get("TargetMode") != "External" and target in names:
                        entry.set("Target", posixpath.relpath(names[target], posixpath.dirname(new)))
        return names[part]

    def named(self, like: str, taken: set[str] = frozenset()) -> str:
        """A free part name beside *like*."""
        stem, ending = re.fullmatch(r"(.*?)\d*(\.[^./]+)", like).groups()
        held = {name.lower() for name in (*self.o.parts, *taken)}
        return next(name for number in range(1, 10**6) if (name := f"{stem}{number}{ending}").lower() not in held)

    def listed(self, order: list[str], gone: list[str]) -> None:
        """The slide list, the sections and the shows of the deck, with its slides in *order*."""
        root = self.o.root(PPTX_MAIN)
        self.changed.add(PPTX_MAIN)
        links = {target: rid for rid, (kind, _, target) in self.o.links(PPTX_MAIN).items() if kind == f"{OFFICE}slide"}
        slides = root.find(f"{_P}sldIdLst")
        if slides is None:
            slides = etree.Element(f"{_P}sldIdLst")
            root.insert(next((index for index, kid in enumerate(root) if kid.tag in (f"{_P}sldSz", f"{_P}notesSz")), len(root)), slides)
        entries = {entry.get(f"{_R}id"): entry for entry in kids(slides)}
        number = max([255, *(int(entry.get("id")) for entry in entries.values())])
        listed = []
        for slide in order:
            if slide in links and links[slide] in entries:
                listed.append(entries[links[slide]])
                continue
            number += 1
            entry = etree.Element(f"{_P}sldId", id=str(number))
            entry.set(f"{_R}id", self.led(PPTX_MAIN, f"{OFFICE}slide", slide))
            listed.append(entry)
        dropped = {links[slide] for slide in gone if slide in links}
        slides[:] = listed
        for entry in list(root.iter(f"{_P}sld")):
            if entry.get(f"{_R}id") in dropped:
                entry.getparent().remove(entry)
        homes = self.shown_again(root, dict(zip(order, listed))) if self.seen is not None else {}
        self.sections(root, [entry.get("id") for entry in listed], homes)
        rels = self.o.root(rels_of(PPTX_MAIN))
        for entry in kids(rels):
            if entry.get("Id") in dropped:
                rels.remove(entry)
                self.changed.add(rels_of(PPTX_MAIN))

    def shown_again(self, root: Element, now: dict[str, Element]) -> dict[str, str]:
        """Put the slides that are back into the custom shows they were in; the section each was in, by its number *now*.
        With the slides as they were at first, that is all of them."""
        was = self.seen.o.root(PPTX_MAIN)
        slides = {rid: target for rid, (_, _, target) in self.seen.o.links(PPTX_MAIN).items()}
        numbers = {entry.get("id"): slides[entry.get(f"{_R}id")] for entry in was.iter(f"{_P}sldId")}
        back = set(now) if list(now) == list(numbers.values()) else self.back
        shows = {show.get("id"): show.find(f"{_P}sldLst") for show in root.iter(f"{_P}custShow")}
        for show in was.iter(f"{_P}custShow"):
            named = [slides.get(one.get(f"{_R}id")) for one in show.iter(f"{_P}sld")]
            if shows.get(show.get("id")) is not None and not back.isdisjoint(named):
                shows[show.get("id")][:] = [etree.Element(f"{_P}sld", {f"{_R}id": now[slide].get(f"{_R}id")})
                                            for slide in named if slide in now]
        return {now[slide].get("id"): section.get("id") for section in was.iter(etree.Element) if local(section) == "section"
                for one in section.iter(etree.Element) if (slide := numbers.get(one.get("id"))) in back and slide in now}

    @staticmethod
    def sections(root: Element, order: list[str], back: dict[str, str]) -> None:
        holders = [one for one in root.iter(etree.Element) if local(one) == "section" and one.getparent() is not None]
        if not holders:
            return
        lists = [next(one for one in section if local(one) == "sldIdLst") for section in holders]
        home = {entry.get("id"): index for index, one in enumerate(lists) for entry in one}
        was = [id for one in lists for id in (entry.get("id") for entry in one)]
        steady = {was[i] for i, _ in pairs(was, order)}
        places = {section.get("id"): index for index, section in enumerate(holders)}
        home.update({id: places[section] for id, section in back.items() if section in places})
        placed: list[list[str]] = [[] for _ in lists]
        at = 0
        for index, id in enumerate(order):
            until = next((home[other] for other in order[index:] if other in steady), len(lists))
            if (id in steady or id in back and id in home and home[id] <= until) and home[id] >= at:
                at = home[id]
            placed[at].append(id)
        tag = next((entry.tag for one in lists for entry in one), None)
        for one, ids in zip(lists, placed):
            if [entry.get("id") for entry in one] != ids:
                one[:] = [etree.Element(tag, id=id) for id in ids]

    def unreached(self, gone: list[str]) -> set[str]:
        """The parts only the slides *gone* led to, with their relationships and types."""
        if not gone:
            return set()
        from html_mcp_web.received.pptx_save import reachable
        from html_mcp_web.received.office import xml

        parts = {**self.o.parts, **self.written}
        for name in self.changed:
            parts[name] = xml(self.o.root(name))
        roots = {"_rels/.rels"}
        kept = reachable(parts, {PPTX_MAIN})
        out = {part for part in reachable(self.o.parts, set(gone)) - kept if not part.startswith("ppt/media/")}
        out |= {rels_of(part) for part in out if rels_of(part) in parts}
        types = self.o.root("[Content_Types].xml")
        for entry in kids(types):
            if (entry.get("PartName") or "/")[1:] in out:
                types.remove(entry)
                self.changed.add("[Content_Types].xml")
        return out - roots

    def said(self, side: Side, name: str) -> bytes:
        """What a part besides the slides says."""
        if not name.endswith(".xml"):
            return side.parts[name]
        root = copy.deepcopy(side.root(name))
        if name == PPTX_MAIN:
            for one in list(root.iter(etree.Element)):
                if local(one) in ("sldIdLst", "extLst", "custShowLst", "defaultTextStyle") and one.getparent() is not None:
                    one.getparent().remove(one)
                one.attrib.pop(f"{_R}id", None)
        for one in root.iter(f"{_CHART}spPr"):  # its place on the slide, once more
            for place in one.findall(f"{_A}xfrm"):
                one.remove(place)
        for one in root.findall(f"{_CHART}externalData"):  # not written for a copy
            root.remove(one)
        axes: dict[str, str] = {}
        for one in root.iter(f"{_CHART}axId", f"{_CHART}crossAx"):
            one.set("val", axes.setdefault(one.get("val"), str(len(axes))))
        return self.clean(root)

    def rest(self) -> None:
        """Refuse what the owner changed outside the slides, which a save does not write."""
        sides = [self.n0] if self.seen is None else [self.n0, self.seen.n0]  # one that is back from before
        known = {comment for side in sides for slide in side.slides for comment in self.comments(side, slide)}
        # One that is gone stays in the file: the editor drops those of a slide it moves.
        if not known.issuperset(comment for slide in self.n1.slides for comment in self.comments(self.n1, slide)):
            raise refuse("a comment put in or changed with the editor cannot be written into the file; undo it, and use the page's comments")
        for name in (*(name for name in self.n0.parts if not _ITS_OWN.fullmatch(name)), PPTX_MAIN):
            if not name.endswith(".xml") or name not in self.n1.parts or self.n0.parts[name] == self.n1.parts[name]:
                continue
            if self.said(self.n0, name) != self.said(self.n1, name):
                what = {"charts": "a chart", "slideMasters": "the slide master", "slideLayouts": "a slide layout",
                        "diagrams": "a SmartArt drawing", "theme": "the colours or fonts of the theme"}.get(
                            name.split("/")[1], "the presentation's settings")
                raise refuse(f"the editor changed {what}, which cannot be written into the file yet; undo it to save the rest")

    # What the editor does not show

    def lost(self) -> list[str]:
        out: list[str] = []
        shown = set(self.of.values())
        for part in self.pages.values():
            for shape in _every(self.o.root(part)):
                if shape in shown or any(parent.tag == _ALTERNATE for parent in shape.iterancestors()):
                    continue
                if part in self.o.slides:
                    out.append(_name(shape) or "a shape")
        for theirs, mine in self.of.items():
            mine = _plain(mine)
            if theirs.tag == mine.tag and theirs.tag != _GROUP and _words(mine).split() != _words(theirs).split() \
                    and mine.tag != _TREE:
                out.append(f"“{_words(mine).strip()[:40]}”")
        return list(dict.fromkeys(out))


# The parts of a page

def _tree(root: Element) -> Element:
    return root.find(f"{_P}cSld/{_TREE}")


def _shapes(holder: Element) -> list[Element]:
    return [kid for kid in holder if kid.tag in _SHAPES]


def _plain(shape: Element) -> Element:
    """The shape in an mc:AlternateContent, or the shape."""
    if shape.tag != _ALTERNATE:
        return shape
    return next((one for version in kids(shape) for one in _shapes(version)), shape)


def _every(root: Element) -> list[Element]:
    """The shapes of a page, those in groups too."""
    out, stack = [], [] if _tree(root) is None else _shapes(_tree(root))[::-1]
    while stack:
        shape = stack.pop()
        out.append(shape)
        if _plain(shape).tag == _GROUP:
            stack += _shapes(_plain(shape))[::-1]
    return out


def _settings(shape: Element) -> Element | None:
    return next((one.find(f"{_P}cNvPr") for one in kids(_plain(shape)) if local(one).startswith("nv") and one.find(f"{_P}cNvPr") is not None), None)


def _number(shape: Element) -> str:
    settings = _settings(shape)
    return "" if settings is None else settings.get("id", "")


def _name(shape: Element) -> str:
    settings = _settings(shape)
    return "" if settings is None else settings.get("name", "")


def _numbers(holder: Element) -> list[str]:
    return [one.get("id") for one in holder.iter(f"{_P}cNvPr")]


def _ids(root: Element) -> set[str]:
    return {_number(shape) for shape in _every(root)}


def _titled(root: Element) -> str:
    return root.find(f"{_P}cSld").get("name", "")


def _words(element: Element) -> str:
    """The text of a shape or page but its page number."""
    return "".join(text.text or "" for text in element.iter(f"{_A}t")
                   if text.getparent().tag != f"{_A}fld" or text.getparent().get("type") != "slidenum")


def _transition(root: Element) -> Element | None:
    return next((kid for kid in kids(root) if kid.tag in (f"{_P}transition", _ALTERNATE)), None)


def _noted(transition: Element) -> bool:
    """Whether a transition does something: the editor writes an empty one in every slide."""
    return any(len(one) or one.get("advTm") or one.get("advClick") in ("0", "false") for one in transition.iter(f"{_P}transition"))


def _tokens(body: Element):
    for paragraph in body.findall(f"{_A}p"):
        for one in kids(paragraph):
            if one.tag == f"{_A}r":
                text = one.find(f"{_A}t")
                for char in (text.text or "") if text is not None else "":
                    if char == "\n":  # a break to the editor
                        line = etree.Element(f"{_A}br")
                        line.extend([copy.deepcopy(look) for look in one.findall(f"{_A}rPr")])
                        yield Token(("o", "br", None), line, None, line)
                    else:
                        yield Token(("c", char), one, one.find(f"{_A}rPr"), one)
            elif one.tag in (f"{_A}br", f"{_A}fld"):
                yield Token(("o", local(one), one.get("type")), one, None, one)
            elif one.tag not in (f"{_A}pPr", f"{_A}endParaRPr"):
                yield Token(("o", "math"), one, None, one)
        yield Token(("p",), paragraph, paragraph.find(f"{_A}endParaRPr"), paragraph)


def _paragraphs(tokens: list[Token]) -> list[Element]:
    out, content = [], []
    run, joined = None, None
    for token in tokens:
        if token.key[0] == "c":
            if run is None or token.joined is not joined and token.joined != joined:
                run = etree.Element(f"{_A}r")
                if token.look is not None:
                    look = copy.deepcopy(token.look)
                    look.tag = f"{_A}rPr"
                    run.append(look)
                etree.SubElement(run, f"{_A}t").text = ""
                content.append(run)
                joined = token.joined
            run.find(f"{_A}t").text += token.key[1]
            continue
        run = None
        if token.key[0] == "o":
            content.append(copy.deepcopy(token.element))
            continue
        paragraph = etree.Element(f"{_A}p", dict(token.element.attrib))
        settings = token.element.find(f"{_A}pPr")
        if settings is not None:
            paragraph.append(copy.deepcopy(settings))
        paragraph.extend(content)
        if token.look is not None:
            look = copy.deepcopy(token.look)
            look.tag = f"{_A}endParaRPr"
            paragraph.append(look)
        out.append(paragraph)
        content = []
    return out


def _key(element: Element) -> object:
    order = _ORDER.get(local(element.getparent())) if element.getparent() is not None else None
    return order.get(element.tag, element.tag) if order else element.tag


def _rank(parent: Element, kid: Element) -> int:
    order = _ORDER.get(local(parent), {})
    return order.get(kid.tag, len(order))


def _empty(element: Element) -> bool:
    return local(element) in ("pPr", "rPr", "endParaRPr", "defRPr", "spPr", "lstStyle") and not len(element) and not element.attrib


def _tidied(element: Element) -> Element:
    """A copy of *element* without what the editor writes that says nothing."""
    out = copy.deepcopy(element)
    out.tail = None
    for one in list(out.iter(etree.Element))[::-1]:
        name = local(one)
        for key in ("bwMode",) if name != "xfrm" else ("rot", "flipH", "flipV"):
            if one.get(key) in ("auto", "0"):
                del one.attrib[key]
        if name == "hlinkClick" and one.get("tooltip") == "":
            del one.attrib["tooltip"]
        if one is not out and name in ("pPr", "rPr", "endParaRPr", "defRPr") and _empty(one):
            one.getparent().remove(one)
    return out
