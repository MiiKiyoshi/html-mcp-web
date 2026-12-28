"""What an editor's change may write into a slide or a notes page of a received .pptx.

A slide is judged shape by shape, not at the graft's write points: a shape keeps its number
(p:cNvPr id) between the file and the editor's two outputs, so each change has a shape to name.
PptxRules has three steps, two before the graft and one after it:

- fit(o, n0, n1): the values an editor computes to fit a text or a table (a:normAutofit with its
  fontScale and lnSpcReduction, the height of a box that grows with its text and of a table's
  frame) change only with that text or table, or with the size of a box whose text shrinks.
  Elsewhere n0 and n1 take the file's value, so the graft sees no change there, and a note says
  so: PowerPoint takes both heights from the text and the rows, whatever the file says. Turning
  the fitting itself on or off is the owner's choice, and is written.
- judge(n0, n1): refuse a change a save does not copy. Copied: text and its formatting, tables,
  place, size, turn, geometry, fills, lines, order, name and alternative text, shapes, groups,
  pictures, tables and connectors that are new, any shape deleted, and the animations a deleted
  shape or an edited text takes along. Refused: anything changed in an
  mc:AlternateContent (but an equation box whose versions agree, pptx_equations.py), a chart, SmartArt, ink or an embedded object, a new one
  of these, a field taken out of a text that stays, any other animation, and the slide's own
  settings, background and transition.
- kept(o, n0, n1, written), in both modes: the written part holds everything the file held but
  what n0 to n1 took away, and nothing n1 did not bring. What an editor drops on its own is in
  neither n0 nor n1, so a piece written from n1 would lose it silently: elements, attributes and
  texts are counted for each shape on its own, and any loss or gain the edit does not explain
  refuses the save, as does a shape in another group than it was put in. A shape deleted whole
  takes with it what the editor does not show, and a note names that, its animations and an
  embedded object. A group taken apart is no deleted shape.
"""
from __future__ import annotations

import copy
from collections import Counter
from collections.abc import Callable, Iterable

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.pptx_equations import followed, settled, versions
from html_mcp_web.received.package import ReceivedFileError, shown
from html_mcp_web.received.wording import Said, say

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_MATH = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_CREATION = "{http://schemas.microsoft.com/office/drawing/2014/main}creationId"
_DECORATIVE = "{http://schemas.microsoft.com/office/drawing/2017/decorative}decorative"


def _a(name: str) -> str:
    return f"{{{A}}}{name}"


def _p(name: str) -> str:
    return f"{{{P}}}{name}"


_SP, _FRAME, _GROUP, _INK, _TREE, _TIMING = (_p(name) for name in (
    "sp", "graphicFrame", "grpSp", "contentPart", "spTree", "timing"))
_ALTERNATE, _CHOICE = f"{{{_MC}}}AlternateContent", f"{{{_MC}}}Choice"
_SHAPES = frozenset((_SP, _FRAME, _GROUP, _INK, _p("pic"), _p("cxnSp"), _ALTERNATE))
_C_NV_PR, _TX_BODY, _BODY_PR, _TBL = _p("cNvPr"), _p("txBody"), _a("bodyPr"), _a("tbl")
_NORMAL, _GROWS = _a("normAutofit"), _a("spAutoFit")
_EMBEDDED = (_p("oleObj"), _p("control"))
#: What a shape holds that a save copies whole.
_COPIED = frozenset((_p("spPr"), _p("grpSpPr"), _p("style"), _TX_BODY, _p("blipFill"), _p("xfrm")))
#: What a frame that is not a table shows, by the end of its a:graphicData uri.
_FRAMES = {"/chart": "a chart", "/diagram": "a SmartArt drawing"}
#: The parts of a slide besides its shapes and animations, as a refusal calls them.
_SETTINGS = {_p("bg"): "the slide's background", _p("transition"): "the slide's transition",
             _ALTERNATE: "the slide's transition", _p("clrMapOvr"): "the slide's colours",
             _p("controls"): "an embedded object"}

Key = tuple[str, str, int]


def _kids(element: etree._Element) -> list[etree._Element]:
    return [kid for kid in element if isinstance(kid.tag, str)]


def _same(a: etree._Element | None, b: etree._Element | None) -> bool:
    if a is None or b is None:
        return a is b
    return canonical(a, "opc") == canonical(b, "opc")


def _unspaced(element: etree._Element) -> etree._Element:
    """*element* without the white space a program puts between elements, taken out in place."""
    for node in element.iter(etree.Element):
        if len(node):
            for owner, slot in ((node, "text"), *((kid, "tail") for kid in node)):
                if not (getattr(owner, slot) or "").strip(" \t\r\n"):
                    setattr(owner, slot, None)
    return element


def _plain(element: etree._Element) -> bytes:
    """*element* as canonical XML without the white space a program puts between elements."""
    bare = copy.deepcopy(element)
    bare.tail = None
    return canonical(_unspaced(bare), "opc")


def _number(shape: etree._Element) -> str:
    named = next(shape.iter(_C_NV_PR), None)
    return "" if named is None else named.get("id", "")


def _name(shape: etree._Element) -> str:
    named = next(shape.iter(_C_NV_PR), None)
    return "" if named is None else named.get("name", "")


def _keyed(elements) -> dict[Key, etree._Element]:
    """*elements* by tag and shape number, the ones that share both told apart by their order."""
    seen: Counter = Counter()
    out = {}
    for element in elements:
        key = element.tag, _number(element)
        out[(*key, seen[key])] = element
        seen[key] += 1
    return out


def _shapes(root: etree._Element) -> dict[Key, etree._Element]:
    """Every shape of the slide, those in groups included, in document order. An
    mc:AlternateContent is one shape, what it holds is not listed."""
    found = []
    stack = [tree for tree in root.iterfind(f"{_p('cSld')}/{_TREE}")]
    while stack:
        node = stack.pop()
        if node.tag in _SHAPES:
            found.append(node)
        if node.tag in (_GROUP, _TREE):
            stack += reversed([kid for kid in _kids(node) if kid.tag in _SHAPES])
    return _keyed(found)


def _own(element: etree._Element) -> etree._Element:
    """A copy of a shape, or of the slide's root, without the shapes it holds, which are judged
    by themselves."""
    bare = copy.deepcopy(element)
    bare.tail = None
    if bare.tag == _GROUP:
        holders = [bare]
    elif bare.tag in _SHAPES:
        return bare
    else:
        holders = bare.findall(f"{_p('cSld')}/{_TREE}")
    for holder in holders:
        for kid in [kid for kid in _kids(holder) if kid.tag in _SHAPES]:
            holder.remove(kid)
    return bare


def _timings(root: etree._Element) -> list[etree._Element]:
    """The animations of a slide: its p:timing, or the mc:AlternateContent that holds it twice."""
    return [kid for kid in _kids(root) if kid.tag == _TIMING
            or kid.tag == _ALTERNATE and next(kid.iter(_TIMING), None) is not None]


def _table(frame: etree._Element) -> etree._Element | None:
    return frame.find(f"{_a('graphic')}/{_a('graphicData')}/{_TBL}")


def _what(shape: etree._Element) -> str:
    """What the owner calls a shape a save does not change inside."""
    if next(shape.iter(*_EMBEDDED), None) is not None:
        return say("an embedded object")
    if next(shape.iter(_INK), None) is not None:
        return say("an ink drawing")
    if next(shape.iter(f"{{{_MATH}}}oMath"), None) is not None:
        return say("an equation box")
    data = next(shape.iter(_a("graphicData")), None)
    uri = "" if data is None else data.get("uri", "")
    for ending, name in _FRAMES.items():
        if uri.endswith(ending):
            return say(name)
    if shape.tag == _FRAME:
        return say("an embedded object")
    return say("a two-version drawing")


def _rest(shape: etree._Element) -> etree._Element:
    """What a save does not copy: the shape without what it does."""
    bare = copy.deepcopy(shape)
    for kid in _kids(bare):
        if kid.tag in _COPIED or kid.tag == _a("graphic"):
            bare.remove(kid)
    for named in bare.iterfind(f"*/{_C_NV_PR}"):
        for attribute in ("name", "descr", "title", "hidden"):
            named.attrib.pop(attribute, None)
        for kid in _kids(named):
            if kid.tag in (_a("hlinkClick"), _a("hlinkHover")):
                named.remove(kid)
        for extensions in named.findall(_a("extLst")):
            for extension in [found for found in extensions if found.find(_DECORATIVE) is not None]:
                extensions.remove(extension)
            if not len(extensions):
                named.remove(extensions)
    for joined in bare.findall(f"*/{_p('cNvCxnSpPr')}"):  # the shapes a connector is tied to
        for kid in _kids(joined):
            if kid.tag in (_a("stCxn"), _a("endCxn")):
                joined.remove(kid)
    return bare


def _place(shape: etree._Element) -> tuple | None:
    """Where the shape stands, and its width; its height may follow its text."""
    xfrm = next((found for path in (f"{_p('spPr')}/{_a('xfrm')}", f"{_p('grpSpPr')}/{_a('xfrm')}", _p("xfrm"))
                 if (found := shape.find(path)) is not None), None)
    if xfrm is None or xfrm.find(_a("off")) is None or xfrm.find(_a("ext")) is None:
        return None
    return tuple(sorted(xfrm.find(_a("off")).attrib.items())), xfrm.find(_a("ext")).get("cx")


def _holds(shape: etree._Element) -> list[str]:
    """What tells a shape from another of its kind: its words, the picture or chart it shows, the
    numbers of the shapes in a group."""
    if shape.tag == _GROUP:
        return [_number(kid) for kid in _kids(shape) if kid.tag in _SHAPES]
    return [*("".join(text.itertext()) for text in shape.iter(_a("t")) if (text.text or "").strip()),
            *(value for node in shape.iter(etree.Element) for name, value in node.attrib.items()
              if name.startswith(f"{{{_OFFICE}}}") and node.tag not in (_a("hlinkClick"), _a("hlinkHover")))]


def _marked(shape: etree._Element) -> str | None:
    """The id PowerPoint gives a shape when it is made, and never again."""
    named = next(shape.iter(_C_NV_PR), None)
    mark = None if named is None else next(named.iter(_CREATION), None)
    return None if mark is None else mark.get("id")


def same_one(was: etree._Element, now: etree._Element) -> bool:
    """Whether two shapes with one number, in a revision and the next, are certainly one shape. The
    number says little: in one save the editor gives that of a deleted shape to a new one, and
    names it by its number."""
    a, b = _own(was), _own(now)
    if _same(a, b):
        return True
    if was.tag in (_ALTERNATE, _INK) or not _same(_rest(a), _rest(b)):
        return False
    holder, name = next(a.iter(_p("ph")), None), _name(a)
    if _marked(a) or holder is not None or name and name == _name(b) and not name.endswith(_numbered(a)):
        return True  # _rest is the same, so the mark and the placeholder are

    def look(shape, words):
        """The shape without its place and the fit of its text, and without its *words*."""
        bare = copy.deepcopy(shape)
        for node in [*bare.iter(_a("xfrm"), _p("xfrm")), *(() if words else bare.iter(_a("p")))]:
            node.getparent().remove(node)
        for fit in bare.iter(_NORMAL):
            fit.attrib.clear()
        return bare

    holds = _holds(was), _holds(now)
    if _place(a) is not None and _place(a) == _place(b):
        return bool(set(holds[0]) & set(holds[1])) or _same(look(a, False), look(b, False))
    return bool(holds[0]) and _same(look(a, True), look(b, True))


def _replaced(was: etree._Element, now: etree._Element) -> bool:
    """Whether the editor deleted *was* and gave its number to the new shape *now* in one save: what
    a save does not copy differs, and nothing says that they are one shape."""
    a, b = _own(was), _own(now)
    if was.tag in (_ALTERNATE, _INK, _GROUP):
        return False
    if _same(_rest(a), _rest(b)) and (was.tag != _FRAME or (_table(a) is None) == (_table(b) is None)):
        return False
    held = [next(shape.iter(_p("ph")), None) for shape in (a, b)]
    return not (_marked(a) and _marked(a) == _marked(b) or held[0] is not None and _same(*held)
                or _place(a) is not None and _place(a) == _place(b) or set(_holds(was)) & set(_holds(now))
                or _name(a) and _name(a) == _name(b) and not _name(a).endswith(_numbered(a)))


def _numbered(shape: etree._Element) -> str:
    """The end of the name a program gives the shape: one less than its number."""
    number = _number(shape)
    return f" {int(number) - 1}" if number.isascii() and number.isdigit() else ""


def reordered(before: list, after: list) -> list:
    """What *after* has on another side of something else than *before* does, of what both have."""
    now = {item: at for at, item in enumerate(after)}
    was = [item for item in before if item in now]
    return [item for at, item in enumerate(was) if any(now[other] > now[item] for other in was[:at])
            or any(now[other] < now[item] for other in was[at + 1:])]


def touched(n0: etree._Element, n1: etree._Element) -> set[str]:
    """The numbers of n0's shapes the change from *n0* to *n1* is about: those that differ or go,
    the groups shapes are put in or taken from, and those a changed connector or animation names."""
    before, after = _shapes(n0), _shapes(n1)
    groups = _groups(before), _groups(after)
    out = {key[1] for key in before if key not in after}
    for key, shape in after.items():
        if key not in before or not _same(_own(before[key]), _own(shape)):
            out.add(key[1])
            out.update(end.get("id", "") for end in _own(shape).iter(_a("stCxn"), _a("endCxn")))
        if key not in before or groups[0][key] != groups[1][key]:
            out.update(group[1] for group in (groups[0].get(key), groups[1][key]) if group is not None)
    if [canonical(timing, "opc") for timing in _timings(n0)] != [canonical(timing, "opc") for timing in _timings(n1)]:
        out.update(number for root in (n0, n1) for number, _ in _targets(root))
    return out & {key[1] for key in before}


class Earlier:
    """The page as *earlier* versions of the file had it, newest first, and as *n1* has it now, each
    relationship id in them given as what it names."""

    def __init__(self, pages: Iterable[etree._Element], n1: etree._Element):
        self.pages, self.n1 = [_unspaced(page) for page in pages], _unspaced(n1)

    def shapes(self, rules: PptxRules) -> set[Key]:
        """The shapes n1 has as an earlier page had them, but for what a save copies."""
        def passes(was, now) -> bool:
            if _same(_own(was), _own(now)):
                return True
            try:
                rules.changed(_own(was), _own(now))
            except ReceivedFileError:
                return False
            return True

        now, found = _shapes(self.n1), [_shapes(page) for page in self.pages]
        return {key for key, shape in now.items() if any(key in had and passes(had[key], shape) for had in found)}


class PptxRules:
    """The rules for one slide or notes page, called *where* in a refusal ("slide 3")."""

    def __init__(self, where: str):
        self.where = where
        self.copies: Callable[[], Earlier] | None = None  # the file's other slides, as an Earlier
        self.notes: list[str] = []  # what the owner did that is not written, or took more along

    def at(self, shape: etree._Element | None) -> str:
        name = "" if shape is None else _name(shape)
        return say("block", ref=self.where, text=shown(name[:40])) if name else self.where

    def refused(self, shape: etree._Element | None, what: str) -> ReceivedFileError:
        return ReceivedFileError(say("changed", where=self.at(shape), what=what))

    # The values an editor computes

    def fit(self, o: etree._Element, n0: etree._Element, n1: etree._Element) -> None:
        """Take out of *n0* and *n1*, in place, the fit values that did not change with a text or
        a table. A value kept back in an earlier save stays in the editor's outputs, so *n0* takes
        the file's value also where the text did change: then n1's is written over it."""
        # An equation box that differs only in its version without the equation is left to be refused.
        shown = _shapes(n1)
        boxes = [(was, now) for key, was in _shapes(n0).items() if (now := shown.get(key)) is not None and versions(was)
                 and versions(now) and (settled(was, now) or not _same(versions(was)[0], versions(now)[0]))]
        mine, before, after = (_keyed(root.iter(_SP, _FRAME)) for root in (o, n0, n1))
        for key, was in before.items():
            now, file = after.get(key), mine.get(key)
            if now is None:
                continue
            if was.tag == _SP:
                edited = _text(was) != _text(now)
                grows = all(shape.find(f"{_TX_BODY}/{_BODY_PR}/{_GROWS}") is not None for shape in (was, now))
                path = f"{_p('spPr')}/{_a('xfrm')}"
                sizes = [shape.find(f"{path}/{_a('ext')}") for shape in (was, now)]
                if self.shrink(file, was, now, edited or not _same(*sizes)):
                    self.notes.append(say("kept text size", where=self.at(now)))
            else:
                edited = not _same(_table(was), _table(now))
                grows = _table(was) is not None and _table(now) is not None
                path = _p("xfrm")
            if grows:
                places = [None if shape is None else shape.find(path) for shape in (file, was, now)]
                if self.height(*places, edited):
                    self.notes.append(say("kept height" if was.tag == _SP else "kept table height",
                                          where=self.at(now)))
        # The other version of an equation box goes by the one whose values are now taken out.
        for was, now in boxes:
            due = followed(was, now)
            due.tail = now.tail
            now.getparent().replace(now, due)

    @staticmethod
    def shrink(file, was, now, edited: bool) -> bool:
        """The values of a:normAutofit, where n0 and n1 both have it: whether n1's was left out.
        One that comes or goes is the owner's choice of fitting."""
        file, was, now = (None if shape is None else shape.find(f"{_TX_BODY}/{_BODY_PR}/{_NORMAL}")
                          for shape in (file, was, now))
        if was is None:
            return False
        value = dict((was if file is None else file).attrib)
        left_out = now is not None and not edited and dict(now.attrib) not in (dict(was.attrib), value)
        for target in (was, *([now] if now is not None and not edited else ())):
            target.attrib.clear()
            target.attrib.update(value)
        return left_out

    @staticmethod
    def height(file, was, now, edited: bool) -> bool:
        """The height in the a:xfrm or p:xfrm of a box that grows with its text, or of a table:
        whether n1's was left out."""
        file_size, was_size, now_size = (None if xfrm is None else xfrm.find(_a("ext")) for xfrm in (file, was, now))
        if was_size is None or now_size is None:
            return False
        value = (was_size if file_size is None else file_size).get("cy", "")
        left_out = False
        if not edited:
            moved = copy.deepcopy(now)
            moved.find(_a("ext")).set("cy", was_size.get("cy", ""))
            if now_size.get("cy") == was_size.get("cy") or _same(moved, was):
                left_out = now_size.get("cy") not in (was_size.get("cy"), value)
                now_size.set("cy", value)
        was_size.set("cy", value)
        return left_out

    # What a save does not copy

    def judge(self, n0: etree._Element, n1: etree._Element, earlier: Earlier | None = None) -> None:
        """Refuse what a save from *n0* to *n1* does not copy, but what an *earlier* version of the
        page held: an owner may take a deletion back."""
        if not n0.tag == n1.tag or n0.tag not in (_p("sld"), _p("notes")):
            raise self.refused(None, say("the slide's settings"))
        self.settings(n0, n1)
        before, after = _shapes(n0), _shapes(n1)
        touched = set()
        for key, shape in before.items():
            now = after.get(key)
            if now is not None and _replaced(shape, now):
                self.new(key, now, None)
                touched.add(key[1])
            elif now is None:
                touched.update(named.get("id") for named in _own(shape).iter(_C_NV_PR))
            elif not _same(was_own := _own(shape), now_own := _own(now)):
                self.changed(was_own, now_own)
                if not _same(*((versions(one) or [one])[0].find(_TX_BODY) for one in (shape, now))):
                    touched.add(key[1])
        for key, shape in after.items():
            if key not in before:
                self.new(key, shape, earlier)
                touched.add(key[1])
        self.animations(n0, n1, touched, earlier)

    def new(self, key: Key, shape: etree._Element, earlier: Earlier | None) -> None:
        """Refuse a new *shape* of a kind a save does not add, unless it comes back, or is the one of the
        slide this one is a copy of."""
        strange = next(_own(shape).iter(_ALTERNATE, _INK, *_EMBEDDED), None)
        if strange is None and (shape.tag != _FRAME or _table(shape) is not None):
            return
        if earlier is None or key not in earlier.shapes(self) and (
                self.copies is None or key not in self.copies().shapes(self)):
            raise self.refused(shape, _what(shape))

    def settings(self, n0: etree._Element, n1: etree._Element) -> None:
        """The slide but its shapes and animations, which no save changes."""
        def listed(root):
            out = [(root, dict(root.attrib))]
            for kid in _kids(root):
                if kid.tag == _p("cSld"):
                    out.append((kid, dict(kid.attrib)))
                    for inner in _kids(kid):
                        bare = inner if inner.tag != _TREE else _own(root).find(f"{_p('cSld')}/{_TREE}")
                        out.append((inner, canonical(bare, "opc")))
                elif kid not in _timings(root):
                    out.append((kid, canonical(kid, "opc")))
            return out

        before, after = listed(n0), listed(n1)
        for side, other in ((before, after), (after, before)):
            for element, value in side:
                if (element.tag, value) not in [(node.tag, theirs) for node, theirs in other]:
                    raise self.refused(None, say(_SETTINGS.get(element.tag, "the slide's settings")))

    def changed(self, was: etree._Element, now: etree._Element) -> None:
        """Judge a shape n0 and n1 both have, and which differs."""
        if settled(was, now):
            was, now = versions(was)[0], versions(now)[0]
        if was.tag in (_ALTERNATE, _INK):
            raise self.refused(was, _what(was))
        if was.tag == _FRAME:
            data = [shape.find(_a("graphic")) for shape in (was, now)]
            if not _same(*data) and (_table(was) is None or _table(now) is None):
                raise self.refused(was, _what(was))

        if not _same(_rest(was), _rest(now)):
            raise self.refused(was, say("a shape's settings"))
        held = [Counter(canonical(node, "opc") for node in shape.iter(_ALTERNATE, *_EMBEDDED)) for shape in (was, now)]
        if held[0] != held[1]:
            raise self.refused(was, _what(was if held[0] else now))
        fields = [Counter((field.get("id"), field.get("type")) for field in shape.iter(_a("fld")))
                  for shape in (was, now)]
        if fields[0] - fields[1]:
            raise self.refused(was, say("a field"))

    def came_back(self, n0: etree._Element, earlier: Earlier | None) -> None:
        """Say what a shape that comes back lacks of what the file held in it."""
        before, now = _shapes(n0), _shapes(earlier.n1) if earlier else {}
        was = _shapes(earlier.pages[0]) if earlier and earlier.pages else {}
        for key in now:
            if key in before or key not in was or not set(_holds(was[key])) & set(_holds(now[key])):
                continue  # a new shape may have the number of one deleted before
            if what := _less(_count(was[key]), _count(now[key])):
                self.notes.append(say("came back without", where=self.at(now[key]), what=listed(what)))

    def animations(self, n0: etree._Element, n1: etree._Element, touched: set[str],
                   earlier: Earlier | None) -> None:
        """Only the shapes *touched* (deleted, new, or whose text changed) may lose animations or have
        them aimed at other paragraphs; every other effect stays, in its order, and none is new but
        those an *earlier* version of the page had for them."""
        before, after = _timings(n0), _timings(n1)
        if len(before) == len(after) and all(_same(*pair) for pair in zip(before, after)):
            return

        def effects(timings, whose):
            return [effect for timing in timings for effect in effects_of(timing, whose)]

        def effects_of(timing, whose):
            """Each target of an effect: its shape, and what is done to it, without the numbers
            an editor gives the steps again, and for a touched shape without its paragraphs."""
            out = []
            for target in timing.iter(_p("spTgt"), _p("bldP"), _p("bldDgm"), _p("bldGraphic"), _p("bldOleChart")):
                number = target.get("spid", "")
                if (number in touched) != whose:
                    continue
                steps, node = [], target
                while node is not None and node is not timing:
                    kept = {name: value for name, value in node.attrib.items() if name not in ("id", "nodeType")}
                    steps.append((node.tag, tuple(sorted(kept.items()))))
                    node = node.getparent()
                act = target.getparent()
                while act.getparent() is not timing and act.tag in (_p("tgtEl"), _p("cBhvr")):
                    act = act.getparent()
                act = copy.deepcopy(act if target.tag == _p("spTgt") else target)
                act.tail = None
                for step in act.iter(_p("cTn")):
                    step.attrib.pop("id", None)
                if whose:
                    for range_ in list(act.iter(_p("txEl"))):
                        range_.getparent().remove(range_)
                out.append((number, tuple(steps), _plain(act)))
            return out

        new = Counter(effects(after, True)) - Counter(effects(before, True))
        if not touched or effects(before, False) != effects(after, False) or new and not any(
                new <= Counter(effects(_timings(root), True)) for root in (earlier.pages if earlier else ())):
            raise self.refused(None, say("an animation"))

    # What the written part must hold

    def kept(self, o: etree._Element, n0: etree._Element, n1: etree._Element, written: etree._Element,
             ordered: bool = True) -> None:
        """Refuse a written part that lost or gained what the edit does not explain (see the
        module). *ordered*: the shapes stand as n1 has them; in file mode the file may hold later
        ones, and the graft finds the place itself."""
        sides = o, n0, n1, written
        shapes = [_shapes(root) for root in sides]
        numbers = [Counter(key[1] for key in side) for side in shapes]
        for number, count in numbers[3].items():
            if count > 1 and count > numbers[0][number]:
                raise ReceivedFileError(say("shape id taken", where=self.where, id=number))
        deleted = _deleted(*shapes[:3]) if ordered else set()
        replaced = {key for key in shapes[1] if ordered and key in shapes[2] and key in shapes[0]
                    and _replaced(shapes[1][key], shapes[2][key])}
        for key in deleted:
            if key in shapes[3]:
                raise ReceivedFileError(say("would differ", where=self.at(shapes[0][key])))
        for key in dict.fromkeys([None, *(key for side in shapes for key in side)]):
            if key in deleted:
                continue
            elements = [root if key is None else side.get(key) for root, side in zip(sides, shapes)]
            owns = [None if element is None else _own(element) for element in elements]
            counts = [Counter() if element is None else _count(element) for element in elements]
            named = next((element for element in elements if element is not None and key is not None), None)
            file, before, after, out = counts
            lost = (file - out) - (before - after)
            if lost and key not in replaced:  # what the deleted shape held goes with it
                raise ReceivedFileError(say("would lose", where=self.at(named), tag=_said(next(iter(lost)))))
            if (out - file) - (after - before):
                raise ReceivedFileError(say("would differ", where=self.at(named)))
            plain = [None if own is None else _plain(own) for own in owns]
            if (plain[0] == plain[1] or key in replaced) and plain[3] != plain[2]:
                raise ReceivedFileError(say("would differ", where=self.at(named)))
        if ordered and [key for key in shapes[3] if key in shapes[2]] != list(shapes[2]):
            raise ReceivedFileError(say("would differ", where=self.where))
        groups = [_groups(side) for side in shapes]
        for key, group in groups[3].items():
            meant = [side[key] for side in (groups[2], groups[0]) if key in side]
            if group not in (meant[:1] if ordered else meant):
                raise ReceivedFileError(say("would differ", where=self.at(shapes[3][key])))
        gone = {target for target, _ in _targets(written)} - set(numbers[3])
        if gone - ({target for target, _ in _targets(o)} - set(numbers[0])):
            raise self.refused(None, say("an animation"))
        moving = Counter(target for target, _ in _targets(o)) - Counter(target for target, _ in _targets(written))
        for key in shapes[0]:
            shape = shapes[0][key]
            if key in deleted | replaced and not any(
                    above in shapes[0].values() for above in shape.iterancestors(_GROUP)):
                inside = {named.get("id") for named in shape.iter(_C_NV_PR)}
                unseen = [other for other in shapes[0] if other in deleted and other not in shapes[1]
                          and shape in shapes[0][other].iterancestors()]
                hidden = Counter()
                for other in [key, *(other for other in deleted if shape in shapes[0][other].iterancestors())]:
                    if other in shapes[1]:
                        hidden += _count(shapes[0][other]) - _count(shapes[1][other])
                with_it = [*([say("its animation")] if inside & set(moving) else []), *held_by(shape),
                           *(say("a shape", text=_name(shapes[0][other])[:40]) for other in unseen),
                           *_not_shown(hidden)]
                if with_it:
                    self.notes.append(say("deleted with", where=self.at(shape), what=listed(with_it)))


def copy_loses(o: etree._Element, n0: etree._Element, new: etree._Element) -> str | None:
    """What *new*, a slide the editor made, lacks because it is a copy of *n0*, the editor's form of
    the file's slide *o*, from which the editor dropped something; None when *new* is no copy of it
    or nothing was dropped. It is a copy when a shape of both has the same words or is the same. A
    value worked out to fit a text or a table (PptxRules.fit) is not dropped. *n0* is changed."""
    file, before, copied = _shapes(o), _shapes(n0), _shapes(new)

    def words(shape):
        return [text.text for text in shape.iter(_a("t")) if (text.text or "").strip()]

    both = [key for key in before if key in copied]
    if not any(set(words(before[key])) & set(words(copied[key])) or _same(before[key], copied[key]) for key in both):
        return None
    PptxRules("").fit(o, n0, copy.deepcopy(n0))
    for key, shape in file.items():
        if key not in before:
            return _said(("element", None, shape.tag))
        if key in copied and (lost := _count(shape) - _count(before[key])):
            return _said(next(iter(lost)))
    lost = _count(o) - _count(n0)
    return _said(next(iter(lost))) if lost else None


def unseen(o: etree._Element, n0: etree._Element) -> list[Said]:
    """What the file's slide *o* holds that the editor, whose form of it is *n0*, does not show."""
    file, before = _shapes(o), _shapes(n0)
    hidden = _count(o) - _count(n0)
    for key in file:
        if key in before:
            hidden += _count(file[key]) - _count(before[key])
    return [*(say("a shape", text=_name(shape)[:40]) for key, shape in file.items() if key not in before),
            *_not_shown(hidden)]


def lacks(was: etree._Element, now: etree._Element) -> list[Said]:
    """What the slide *was* held that *now*, the same slide come back, lacks; nothing when *now*
    also holds something else, for then it was edited since, or no words or pictures of *was*, for
    then it is another slide that got its name."""
    PptxRules("").fit(was, copy.deepcopy(was), now)
    had, has = _shapes(was), _shapes(now)
    if not any(key in had and set(_holds(had[key])) & set(_holds(has[key])) for key in has):
        return []
    if has.keys() - had.keys() or any(_count(has[key]) - _count(had[key]) for key in has) or _count(now) - _count(was):
        return []
    return unseen(was, now)


def _less(was: Counter, now: Counter) -> list[Said]:
    return [] if now - was else _not_shown(was - now)


def _not_shown(hidden: Counter) -> list[Said]:
    """Items of _count as a note names them: the elements, or without one the attributes and texts."""
    items = [item for item in hidden if item[0] == "element"] or hidden
    return [say("not shown", tag=tag) for tag in dict.fromkeys(_said(item) for item in items)]


def listed(things: list[str]) -> Said:
    """*things*, phrases of say(), as one."""
    return Said(things[0] if len(things) == 1 else f"{', '.join(things[:-1])} and {things[-1]}")


def held_by(element: etree._Element) -> list[Said]:
    """What a shape or a slide holds that an owner who deletes it may not see: an embedded object,
    a video or a sound."""
    out = []
    if next(element.iter(*_EMBEDDED), None) is not None:
        out.append(say("an embedded object"))
    if next(element.iter(*(_a(name) for name in ("videoFile", "audioFile", "wavAudioFile", "quickTimeFile"))),
            None) is not None:
        out.append(say("a video or sound"))
    return out


def _groups(shapes: dict[Key, etree._Element]) -> dict[Key, Key | None]:
    """The group each shape stands in, None for the slide itself."""
    keys = {id(element): key for key, element in shapes.items()}
    return {key: next((keys[id(above)] for above in shape.iterancestors(_GROUP)), None)
            for key, shape in shapes.items()}


def _deleted(file: dict[Key, etree._Element], before: dict[Key, etree._Element],
             after: dict[Key, etree._Element]) -> set[Key]:
    """The shapes of the file that n1 deletes whole: those n0 has and n1 has not, a group only when
    nothing that was in it is left, and the ones the editor does not show in such a group."""
    out: set[Key] = set()
    keys = {id(element): key for key, element in file.items()}
    known = {id(element): key for key, element in before.items()}
    for key, shape in file.items():
        if key in after:
            continue
        if key in before:
            if not any(known.get(id(inner)) in after for inner in before[key].iter(*_SHAPES)
                       if inner is not before[key]):
                out.add(key)
        elif any(keys.get(id(above)) in out for above in shape.iterancestors(_GROUP)):
            out.add(key)
    return out


def _text(shape: etree._Element) -> bytes:
    """A shape's text body without its a:normAutofit, which follows the text."""
    body = copy.deepcopy(shape.find(_TX_BODY))
    if body is None:
        return b""
    for found in body.findall(f"{_BODY_PR}/{_NORMAL}"):
        found.getparent().remove(found)
    return canonical(body, "opc")


def _targets(root: etree._Element) -> list[tuple[str, etree._Element]]:
    return [(node.get("spid", ""), node) for timing in _timings(root) for node in timing.iter(etree.Element)
            if "spid" in node.attrib and etree.QName(node).namespace == P]


def _count(element: etree._Element) -> Counter:
    """What a shape (or the slide besides its shapes) holds: each element with its parent's tag,
    each attribute with its value, each text. mc:Choice's Requires is counted by the namespaces
    its prefixes stand for, which a copy into another part may lose."""
    out: Counter = Counter()
    stack = [element]
    while stack:
        node = stack.pop()
        stack += [kid for kid in _kids(node) if node.tag not in (_GROUP, _TREE) or kid.tag not in _SHAPES]
        above = node.getparent()
        out[("element", None if above is None else above.tag, node.tag)] += 1
        for name, value in node.attrib.items():
            if node.tag == _CHOICE and name == "Requires":
                value = tuple(node.nsmap.get(prefix) for prefix in value.split())
            out[("attribute", node.tag, name, value)] += 1
        for text in (node.text, *(kid.tail for kid in node)):
            if text and (not len(node) or text.strip(" \t\r\n")):
                out[("text", node.tag, text)] += 1
    return out


def _said(item: tuple) -> str:
    """An item of _count as a refusal names it: the element, or the element and its attribute."""
    names = {A: "a:", P: "p:", _MC: "mc:"}

    def short(tag: str) -> str:
        name = etree.QName(tag)
        return names.get(name.namespace, "") + name.localname

    if item[0] == "attribute":
        return f"{short(item[1])} {short(item[2])}=\"{item[3]}\""
    return short(item[2] if item[0] == "element" else item[1])
