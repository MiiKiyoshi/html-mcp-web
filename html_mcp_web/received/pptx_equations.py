"""An equation box of a slide. PowerPoint keeps it twice in one mc:AlternateContent: the shape with its
equation, and for programs that know no equations a shape without, mostly a picture of the whole box.

Only the first is ever edited, and settle() brings the other after it: a box that was only moved takes its
place along; one that changed otherwise is made anew as a box of words, the equation written in a line
(x^2), since a picture of the old words would be wrong. PowerPoint draws its picture again when it saves.
"""
from __future__ import annotations

import copy

from lxml import etree

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_BOX, _XFRM = f"{{{P}}}sp", f"{{{P}}}spPr/{{{A}}}xfrm"
_SHAPES = {f"{{{P}}}{name}" for name in ("sp", "grpSp", "pic", "cxnSp", "graphicFrame", "contentPart")}
RUN, BREAK, FIELD, LOOK = (f"{{{A}}}{name}" for name in ("r", "br", "fld", "rPr"))
#: The character an equation is in the host's count of a text.
ATOM = "\ufffc"


def equation_in(element: etree._Element) -> bool:
    return next(element.iter(f"{{{M}}}oMath"), None) is not None


def versions(shape: etree._Element) -> list[etree._Element]:
    """The shapes that are one equation box, the one with the equation first; none for any other shape."""
    if shape.tag != f"{{{_MC}}}AlternateContent":
        return []
    each = [[kid for kid in branch if kid.tag in _SHAPES] for branch in shape if isinstance(branch.tag, str)]
    found = [one for branch in each for one in branch]
    first = [one for one in found if one.tag == _BOX and equation_in(one)]
    if len(first) != 1 or any(len(branch) > 1 for branch in each):
        return []
    return [first[0], *(one for one in found if one is not first[0])]


def settle(box: etree._Element, before: etree._Element) -> None:
    """Bring the versions of *box* without the equation after the one with it, which was *before*."""
    first, *others = versions(box)
    moved = _elsewhere(before) == _elsewhere(first)
    for other in others:
        old, new, looks = other.find(_XFRM), first.find(_XFRM), other.find(f"{{{P}}}spPr")
        if moved and new is not None and looks is not None:
            if old is not None:
                looks.remove(old)
            looks.insert(0, _alone(new))
        elif not moved or _place(before) != _place(first):
            other.getparent().replace(other, _in_words(first))


def followed(was: etree._Element, now: etree._Element) -> etree._Element | None:
    """The equation box *was* with the first version of *now*, and the others brought after it; None for others."""
    if not versions(was) or not versions(now):
        return None
    due = _alone(was)
    first = versions(due)[0]
    first.getparent().replace(first, _alone(versions(now)[0]))
    settle(due, versions(was)[0])
    return due


def settled(was: etree._Element, now: etree._Element) -> bool:
    """Whether *now* is the equation box *was* after a change that settle() followed."""
    due = followed(was, now)
    return due is not None and _said(due) == _said(now)


def _alone(element: etree._Element) -> etree._Element:
    made = copy.deepcopy(element)
    made.tail = None
    return made


def _said(element: etree._Element) -> bytes:
    bare = _alone(element)
    for one in bare.iter():
        if len(one) and not (one.text or "").strip():
            one.text = None
        if not (one.tail or "").strip():
            one.tail = None
    return etree.tostring(bare, method="c14n", exclusive=True)


def _place(shape: etree._Element) -> bytes | None:
    found = shape.find(_XFRM)
    return None if found is None else _said(found)


def _elsewhere(shape: etree._Element) -> bytes:
    """*shape* but for where it stands."""
    bare = _alone(shape)
    if (found := bare.find(_XFRM)) is not None:
        found.getparent().remove(found)
    return _said(bare)


def pieces(paragraph: etree._Element) -> list[tuple[etree._Element, str]]:
    """What stands in *paragraph* and its text as the host counts it: \\v for a line break, ATOM for an equation."""
    out = []
    for kid in paragraph:
        if kid.tag in (RUN, FIELD):
            out.append((kid, kid.findtext(f"{{{A}}}t") or ""))
        elif kid.tag == BREAK:
            out.append((kid, "\v"))
        elif isinstance(kid.tag, str) and equation_in(kid):
            out.append((kid, ATOM))
    return out


def _in_words(shape: etree._Element) -> etree._Element:
    """A copy of *shape* with each equation written in a line."""
    made = _alone(shape)
    for paragraph in made.iter(f"{{{A}}}p"):
        beside = next((run.find(LOOK) for run in paragraph.findall(RUN)), None)
        for piece, said in pieces(paragraph):
            if said != ATOM:
                continue
            look = next(piece.iter(LOOK), beside)
            run = etree.Element(RUN)
            if look is not None:
                run.append(_alone(look))
            etree.SubElement(run, f"{{{A}}}t").text = " ".join(filter(None, map(in_line, piece.iter(f"{{{M}}}oMath"))))
            paragraph.replace(piece, run)
    return made


def in_line(element: etree._Element | None) -> str:
    """An equation, or a part of it, in a line of letters, as PowerPoint's own linear form writes the common ones."""
    if element is None or not isinstance(element.tag, str):
        return ""

    def part(name: str) -> str:
        return in_line(element.find(f"{{{M}}}{name}"))

    def held(name: str) -> str:
        said = part(name)
        return said if len(said) < 2 or said.isdigit() or said.isalpha() else f"({said})"

    def sign(name: str, usual: str) -> str:
        found = element.find(f"*/{{{M}}}{name}")
        return usual if found is None else found.get(f"{{{M}}}val", "")

    low, high = (said and mark + said for mark, said in (("_", held("sub")), ("^", held("sup"))))
    match etree.QName(element).localname:
        case "t":
            return element.text or ""
        case "f":
            return f"{held('num')}/{held('den')}"
        case "sSup" | "sSub" | "sSubSup":
            return f"{held('e')}{low}{high}"
        case "sPre":
            return f"{low}{high}{held('e')}"
        case "rad":
            return f"{part('deg')}√{held('e')}"
        case "nary":
            return f"{sign('chr', '∫')}{low}{high} {part('e')}"
        case "limLow" | "limUpp":
            return f"{part('e')}{'_' if element.tag.endswith('Low') else '^'}{held('lim')}"
        case "acc":
            return part("e") + sign("chr", "\u0302")
        case "bar":
            return part("e") + ("\u0305" if sign("pos", "bot") == "top" else "\u0332")
        case "func":
            return f"{part('fName')} {part('e')}"
        case "d":
            return sign("begChr", "(") + sign("sepChr", "|").join(map(in_line, element.findall(f"{{{M}}}e"))) + sign("endChr", ")")
        case "m" | "eqArr":
            rows = element.findall(f"{{{M}}}mr") or element.findall(f"{{{M}}}e")
            return "; ".join(", ".join(map(in_line, row.findall(f"{{{M}}}e"))) or in_line(row) for row in rows)
    return "".join(map(in_line, element))
