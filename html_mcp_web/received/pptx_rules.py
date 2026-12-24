"""What an editor's change may write into a slide or a notes page of a received .pptx.

A slide is judged shape by shape, not at the graft's write points: a shape keeps its number
(p:cNvPr id) between the file and the editor's two outputs, so each change has a shape to name.
PptxRules has three steps, two before the graft and one after it:

- fit(o, n0, n1): the values an editor computes to fit a text or a table (a:normAutofit with its
  fontScale and lnSpcReduction, the height of a box that grows with its text and of a table's
  frame) change only with that text or table. Elsewhere n0 and n1 take the file's value, so the
  graft sees no change there.
- judge(n0, n1): refuse a change a save does not copy. Copied: text and its formatting, tables,
  place, size, turn, geometry, fills, lines, order, name and alternative text, shapes, groups,
  pictures, tables and connectors that are new, any shape but an embedded object deleted, and the
  animations a deleted shape or an edited text takes along. Refused: anything changed in an
  mc:AlternateContent (an equation box), a chart, SmartArt, ink or an embedded object, a new one
  of these, a field taken out of a text that stays, any other animation, and the slide's own
  settings, background and transition.
- kept(o, n0, n1, written), in both modes: the written part holds everything the file held but
  what n0 to n1 took away, and nothing n1 did not bring. What an editor drops on its own is in
  neither n0 nor n1, so a piece written from n1 would lose it silently: elements, attributes and
  texts are counted for each shape on its own, and any loss or gain the edit does not explain
  refuses the save.
"""
from __future__ import annotations

import copy
from collections import Counter

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.package import ReceivedFileError, shown
from html_mcp_web.received.wording import say

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_MATH = "http://schemas.openxmlformats.org/officeDocument/2006/math"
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


def _plain(element: etree._Element) -> bytes:
    """*element* as canonical XML without the white space a program puts between elements."""
    bare = copy.deepcopy(element)
    bare.tail = None
    for node in bare.iter(etree.Element):
        if len(node):
            for owner, slot in ((node, "text"), *((kid, "tail") for kid in node)):
                if not (getattr(owner, slot) or "").strip(" \t\r\n"):
                    setattr(owner, slot, None)
    return canonical(bare, "opc")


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


class PptxRules:
    """The rules for one slide or notes page, called *where* in a refusal ("slide 3")."""

    def __init__(self, where: str):
        self.where = where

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
        mine, before, after = (_keyed(root.iter(_SP, _FRAME)) for root in (o, n0, n1))
        for key, was in before.items():
            now, file = after.get(key), mine.get(key)
            if now is None:
                continue
            if was.tag == _SP:
                edited = _text(was) != _text(now)
                self.shrink(file, was, now, edited)
                grows = all(shape.find(f"{_TX_BODY}/{_BODY_PR}/{_GROWS}") is not None for shape in (was, now))
                path = f"{_p('spPr')}/{_a('xfrm')}"
            else:
                edited = not _same(_table(was), _table(now))
                grows = _table(was) is not None and _table(now) is not None
                path = _p("xfrm")
            if grows:
                self.height(*(None if shape is None else shape.find(path) for shape in (file, was, now)), edited)

    @staticmethod
    def shrink(file, was, now, edited: bool) -> None:
        """a:normAutofit, there or not. Another choice of the owner's (no fitting, a box that
        grows) is a change like any other."""
        def body(shape):
            found = None if shape is None else shape.find(f"{_TX_BODY}/{_BODY_PR}")
            return None if found is None or any(kid.tag in (_a("noAutofit"), _GROWS) for kid in found) else found

        def put(target, source):
            old, new = target.find(_NORMAL), copy.deepcopy(source.find(_NORMAL))
            at = target.index(old) if old is not None else None
            if old is not None:
                target.remove(old)
            if new is not None:
                new.tail = None
                if at is None:  # after a:prstTxWarp, the one element before it
                    at = 1 if target.find(_a("prstTxWarp")) is not None else 0
                target.insert(at, new)

        file, was, now = body(file), body(was), body(now)
        if was is None:
            return
        if now is not None and not edited:
            put(now, file if file is not None else was)
        if file is not None:
            put(was, file)

    @staticmethod
    def height(file, was, now, edited: bool) -> None:
        """The height in the a:xfrm or p:xfrm of a box that grows with its text, or of a table."""
        sizes = [None if xfrm is None else xfrm.find(_a("ext")) for xfrm in (file, was, now)]
        file_size, was_size, now_size = sizes
        if was_size is None or now_size is None:
            return
        value = was_size.get("cy") if file_size is None else file_size.get("cy")
        if not edited:
            moved = copy.deepcopy(now)
            moved.find(_a("ext")).set("cy", was_size.get("cy", ""))
            if now_size.get("cy") == was_size.get("cy") or _same(moved, was):
                now_size.set("cy", value or "")
        was_size.set("cy", value or "")

    # What a save does not copy

    def judge(self, n0: etree._Element, n1: etree._Element) -> None:
        if not n0.tag == n1.tag or n0.tag not in (_p("sld"), _p("notes")):
            raise self.refused(None, say("the slide's settings"))
        self.settings(n0, n1)
        before, after = _shapes(n0), _shapes(n1)
        touched = set()
        for key, shape in before.items():
            now = after.get(key)
            if now is None:
                if shape.tag != _GROUP and next(shape.iter(*_EMBEDDED), None) is not None:
                    raise self.refused(shape, say("an embedded object"))
                touched.update(named.get("id") for named in _own(shape).iter(_C_NV_PR))
            elif not _same(was_own := _own(shape), now_own := _own(now)):
                self.changed(was_own, now_own)
                if not _same(shape.find(_TX_BODY), now.find(_TX_BODY)):
                    touched.add(key[1])
        for key, shape in after.items():
            if key in before:
                continue
            strange = next(_own(shape).iter(_ALTERNATE, _INK, *_EMBEDDED), None)
            if strange is not None or shape.tag == _FRAME and _table(shape) is None:
                raise self.refused(shape, _what(shape))
        self.animations(n0, n1, touched)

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
                elif kid.tag != _TIMING:
                    out.append((kid, canonical(kid, "opc")))
            return out

        before, after = listed(n0), listed(n1)
        for side, other in ((before, after), (after, before)):
            for element, value in side:
                if (element.tag, value) not in [(node.tag, theirs) for node, theirs in other]:
                    raise self.refused(None, say(_SETTINGS.get(element.tag, "the slide's settings")))

    def changed(self, was: etree._Element, now: etree._Element) -> None:
        """Judge a shape n0 and n1 both have, and which differs."""
        if was.tag in (_ALTERNATE, _INK):
            raise self.refused(was, _what(was))
        if was.tag == _FRAME:
            data = [shape.find(_a("graphic")) for shape in (was, now)]
            if not _same(*data) and (_table(was) is None or _table(now) is None):
                raise self.refused(was, _what(was))

        def rest(shape):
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

        if not _same(rest(was), rest(now)):
            raise self.refused(was, say("a shape's settings"))
        held = [Counter(canonical(node, "opc") for node in shape.iter(_ALTERNATE, *_EMBEDDED)) for shape in (was, now)]
        if held[0] != held[1]:
            raise self.refused(was, _what(was if held[0] else now))
        fields = [Counter((field.get("id"), field.get("type")) for field in shape.iter(_a("fld")))
                  for shape in (was, now)]
        if fields[0] - fields[1]:
            raise self.refused(was, say("a field"))

    def animations(self, n0: etree._Element, n1: etree._Element, touched: set[str]) -> None:
        """Only the shapes *touched* (deleted, or whose text changed) may lose animations or have
        them aimed at other paragraphs; every other effect stays, in its order, and none is new."""
        before, after = n0.find(_TIMING), n1.find(_TIMING)
        if _same(before, after):
            return

        def effects(timing, whose):
            """Each target of an effect: its shape, and what is done to it, without the numbers
            an editor gives the steps again, and for a touched shape without its paragraphs."""
            out = []
            for target in timing.iter(_p("spTgt"), _p("bldP"), _p("bldDgm"), _p("bldGraphic"), _p("bldOleChart")) \
                    if timing is not None else ():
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
                out.append((number, tuple(steps), canonical(act, "opc")))
            return out

        if not touched or effects(before, False) != effects(after, False) \
                or Counter(effects(after, True)) - Counter(effects(before, True)):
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
        for key in dict.fromkeys([None, *(key for side in shapes for key in side)]):
            elements = [root if key is None else side.get(key) for root, side in zip(sides, shapes)]
            owns = [None if element is None else _own(element) for element in elements]
            counts = [Counter() if element is None else _count(element) for element in elements]
            named = next((element for element in elements if element is not None and key is not None), None)
            file, before, after, out = counts
            lost = (file - out) - (before - after)
            if lost:
                raise ReceivedFileError(say("would lose", where=self.at(named), tag=_said(next(iter(lost)))))
            if (out - file) - (after - before):
                raise ReceivedFileError(say("would differ", where=self.at(named)))
            plain = [None if own is None else _plain(own) for own in owns]
            if plain[0] == plain[1] and plain[3] != plain[2]:
                raise ReceivedFileError(say("would differ", where=self.at(named)))
        if ordered and [key for key in shapes[3] if key in shapes[2]] != list(shapes[2]):
            raise ReceivedFileError(say("would differ", where=self.where))
        gone = {target for target, _ in _targets(written)} - set(numbers[3])
        if gone - ({target for target, _ in _targets(o)} - set(numbers[0])):
            raise self.refused(None, say("an animation"))


def _text(shape: etree._Element) -> bytes:
    """A shape's text body without its a:normAutofit, which follows the text."""
    body = copy.deepcopy(shape.find(_TX_BODY))
    if body is None:
        return b""
    for found in body.findall(f"{_BODY_PR}/{_NORMAL}"):
        found.getparent().remove(found)
    return canonical(body, "opc")


def _targets(root: etree._Element) -> list[tuple[str, etree._Element]]:
    return [(node.get("spid", ""), node) for node in root.iter(etree.Element) if "spid" in node.attrib
            and etree.QName(node).namespace == P]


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
