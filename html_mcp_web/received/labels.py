"""The list labels (numbers and bullets) a received file's paragraphs show on the page.

A label is for the page only: the diff leaves it out and the export keeps the received
numbering, so it may be approximate where Word or Hangul number in ways the HTML cannot see
(w:numRestart, w:lvlRestart, w:isLgl, hp:newNum, a list continued across sections). Each
factory reads its definitions once and returns a function the importer calls for each paragraph
in document order, which steps the counts and gives the label, None when the paragraph shows
none. Every lookup is cached per definition or per style, so a hostile file of many paragraphs,
long or cyclic style chains or out-of-range levels costs no more than its tags.
"""
from __future__ import annotations

import copy
import re
from typing import Callable

from lxml import etree

from html_mcp_web.received.package import HWPX_CONTENT, Package

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HH = "http://www.hancom.co.kr/hwpml/2011/head"

#: Word's levels are 0 to 8, Hangul's 0 to 9 (paraHead levels 1 to 10).
WORD_LEVELS = 9
HANGUL_LEVELS = 10
#: The largest start a level takes (Word's own limit); a count past it only grows by paragraphs.
_MAX_START = 32767
#: Beyond this a repeated letter (27 is AA) is written as a decimal, so no label grows long.
_MAX_LETTER = 26 * 30
_GANADA = "가나다라마바사아자차카타파하"
_CHOSUNG = "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ"
_ROMAN = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
          (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))
_WORD_PLACE = re.compile(r"%([1-9])")
#: ^1 to ^10, and ^N (or ^n): the counts of levels 1 to L, each followed by a dot.
_HANGUL_PLACE = re.compile(r"\^(10|[1-9]|[Nn])")
#: A level's text is cut here when its level is read, and a label here when it is written:
#: Word's own lvlText holds at most 32 characters and Hancom's paraHead a few.
_MAX_LEVEL_TEXT = 64
_MAX_LABEL = 256
#: The place of ^N among a level's pieces.
_ALL = -1
#: Symbol-font characters (private use) shown as the symbol Hancom's text save writes for them,
#: as python-hwpx's exporter shows them; any other private-use character is shown as •.
_SYMBOLS = {
    "\uf046": "\u261e", "\uf06c": "\u25cf", "\uf06e": "\u25a0", "\uf06f": "\u25a1", "\uf075": "\u25c6",
    "\uf076": "\u2605", "\uf077": "\u25c6", "\uf09f": "\u25cf", "\uf0a1": "\u25cb", "\uf0a4": "\u25cb",
    "\uf0a7": "\u25a0", "\uf0ab": "\u2605", "\uf0fc": "\u25cf", "\uf0fe": "\u25a1",
}
#: The Symbol font's own characters a Word bullet uses, where they differ from Wingdings'.
_SYMBOL_FONT = {"\uf0a7": "\u2663", "\uf0a8": "\u2666", "\uf0a9": "\u2665", "\uf0aa": "\u2660"}
_PRIVATE = re.compile("[\uf000-\uf0ff]")


class Counter:
    """The numbers counted so far, per definition and level."""

    def __init__(self) -> None:
        self.values: dict[str, list[int | None]] = {}

    def next(self, definition: str, level: int, start: int, above: list[int] | None = None) -> list[int]:
        """Step *level* of *definition* (to *start* when it was not counted since a level above
        stepped) and give the numbers of levels 0 to *level*. A level above never counted is 0,
        as Word shows 0.1 for a Heading 2 before any Heading 1; given *above* (the starts of the
        levels above), it counts at its start and keeps it, as Hancom counts."""
        values = self.values.setdefault(definition, [])
        if len(values) <= level:
            values.extend([None] * (level + 1 - len(values)))
        if above is not None:
            for at in range(level):
                if values[at] is None:
                    values[at] = above[at]
        current = values[level]
        values[level] = start if current is None else current + 1
        del values[level + 1:]
        return [0 if value is None else value for value in values]


def _roman(value: int) -> str:
    out = []
    for amount, letters in _ROMAN:
        count, value = divmod(value, amount)
        out.append(letters * count)
    return "".join(out)


def _cycle(value: int, letters: str) -> str:
    return letters[(value - 1) % len(letters)]


def number_text(value: int, format: str) -> str:
    """*value* written in Word's or Hangul's number *format*; any other format, and a value a
    format cannot write (0, negative, past ⑳ or 3999), is decimal."""
    if format == "none":
        return ""
    if format == "decimalZero":
        return f"{value:02d}" if 0 <= value < 10 else str(value)
    if value <= 0:
        return str(value)
    if format in ("upperRoman", "lowerRoman", "ROMAN_CAPITAL", "ROMAN_SMALL"):
        if value >= 4000:
            return str(value)
        roman = _roman(value)
        return roman if format in ("upperRoman", "ROMAN_CAPITAL") else roman.lower()
    if format in ("upperLetter", "lowerLetter", "LATIN_CAPITAL", "LATIN_SMALL"):
        if value > _MAX_LETTER:
            return str(value)
        letter = chr(ord("A") + (value - 1) % 26) * ((value - 1) // 26 + 1)
        return letter if format in ("upperLetter", "LATIN_CAPITAL") else letter.lower()
    if format in ("ganada", "HANGUL_SYLLABLE"):
        return _cycle(value, _GANADA)
    if format in ("chosung", "HANGUL_JAMO"):
        return _cycle(value, _CHOSUNG)
    if format in ("decimalEnclosedCircle", "CIRCLED_DIGIT"):
        return chr(0x2460 + value - 1) if value <= 20 else str(value)
    if format == "CIRCLED_HANGUL_SYLLABLE":
        return chr(0x326E + (value - 1) % 14)
    return str(value)


def _local(element) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _symbol(text: str, font: str = "") -> str:
    """*text* with each symbol-font character as the symbol it shows in *font*: the Symbol
    font's own, else Wingdings' and Hancom's."""
    table = _SYMBOL_FONT if font.strip().casefold() == "symbol" else _SYMBOLS
    return _PRIVATE.sub(lambda match: table.get(match.group(0), "\u2022"), text)


def _pieces(text: str, pattern: re.Pattern) -> list[str | int]:
    """A level's text, cut at _MAX_LEVEL_TEXT, split once into literal text and places: a
    level's index from 0, or _ALL for ^N."""
    pieces: list[str | int] = []
    text, at = text[:_MAX_LEVEL_TEXT], 0
    for match in pattern.finditer(text):
        if match.start() > at:
            pieces.append(text[at:match.start()])
        found = match.group(1)
        pieces.append(_ALL if found in ("N", "n") else int(found) - 1)
        at = match.end()
    if at < len(text):
        pieces.append(text[at:])
    return pieces


def _written(pieces: list[str | int], number: Callable[[int], str]) -> str | None:
    """The label the pieces write, each place through *number*, cut at _MAX_LABEL."""
    text = "".join(piece if isinstance(piece, str) else number(piece) for piece in pieces)[:_MAX_LABEL]
    return text or None


def _integer(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


def _start(value: str | None, default: int) -> int:
    found = _integer(value)
    return default if found is None else max(0, min(_MAX_START, found))


# Word.

def _val(element, path: str) -> str | None:
    found = element.find(path)
    return found.get(f"{{{W}}}val") if found is not None else None


class _WordLevel:
    """One level of a Word list: its format, text and start."""

    def __init__(self, lvl) -> None:
        self.format = _val(lvl, f"{{{W}}}numFmt") or "decimal"
        text = _val(lvl, f"{{{W}}}lvlText") or ""
        fonts = lvl.find(f"{{{W}}}rPr/{{{W}}}rFonts")
        font = (fonts.get(f"{{{W}}}ascii") or fonts.get(f"{{{W}}}hAnsi") or "") if fonts is not None else ""
        self.bullet = _symbol(text[:_MAX_LEVEL_TEXT], font)
        self.pieces = _pieces(text, _WORD_PLACE)
        self.start = _start(_val(lvl, f"{{{W}}}start"), 0)
        self.style = _val(lvl, f"{{{W}}}pStyle")


def _word_levels(holder) -> dict[int, _WordLevel]:
    levels: dict[int, _WordLevel] = {}
    for lvl in holder.findall(f"{{{W}}}lvl"):
        at = _integer(lvl.get(f"{{{W}}}ilvl"))
        if at is not None and 0 <= at < WORD_LEVELS:
            levels.setdefault(at, _WordLevel(lvl))
    return levels


def _num_pr(style) -> tuple[str | None, int | None]:
    """The numId and ilvl a style's own w:numPr gives, None where it gives none."""
    props = style.find(f"{{{W}}}pPr/{{{W}}}numPr")
    if props is None:
        return None, None
    return _val(props, f"{{{W}}}numId"), _integer(_val(props, f"{{{W}}}ilvl"))


def _part(package: Package, kind: str) -> object | None:
    for rel_kind, target, external in package.relationships(package.main).values():
        if rel_kind.endswith(f"/{kind}") and not external and target in package.names:
            return package.xml(target)
    return None


def docx_labels(package: Package) -> Callable[[etree._Element], str | None]:
    """The label function of a received Word file: a paragraph's numPr (its own, else its
    style's chain) names a w:num, whose abstractNum (followed through w:numStyleLink) and level
    overrides give the level's numFmt, lvlText (%1 to %9 replaced by the counts of those levels
    in their own formats) and start. A bullet level shows its lvlText, a symbol-font private-use
    character as its symbol. Counts are kept per abstractNum, and per num for one that overrides a level."""
    styles_root = _part(package, "styles")
    numbering_root = _part(package, "numbering")
    styles: dict[str, object] = {}
    default_style = None
    if styles_root is not None:
        for style in styles_root.iter(f"{{{W}}}style"):
            style_id = style.get(f"{{{W}}}styleId")
            if style_id is None:
                continue
            kind = style.get(f"{{{W}}}type", "paragraph")
            if kind in ("paragraph", "numbering"):
                styles.setdefault(f"{kind}:{style_id}", style)
            if kind == "paragraph" and default_style is None and style.get(f"{{{W}}}default", "").lower() in ("1", "true", "on"):
                default_style = style_id
    abstracts: dict[str, object] = {}
    nums: dict[str, object] = {}
    if numbering_root is not None:
        for element in numbering_root:
            if element.tag == f"{{{W}}}abstractNum":
                abstracts.setdefault(element.get(f"{{{W}}}abstractNumId", ""), element)
            elif element.tag == f"{{{W}}}num":
                nums.setdefault(element.get(f"{{{W}}}numId", ""), element)

    # Each style's (numId, ilvl) as its basedOn chain gives them. A walk keeps the result of
    # every style it passes, so each style is read once however long the chain; a cycle stops
    # where it repeats.
    style_numbers: dict[str, tuple[str | None, int | None]] = {}

    def style_number(style_id: str) -> tuple[str | None, int | None]:
        if style_id in style_numbers:
            return style_numbers[style_id]
        path, seen, at, found = [], set(), style_id, (None, None)
        while at is not None:
            if at in style_numbers:
                found = style_numbers[at]
                break
            style = styles.get(f"paragraph:{at}")
            if at in seen or style is None:
                break
            seen.add(at)
            path.append((at, _num_pr(style)))
            at = _val(style, f"{{{W}}}basedOn")
        for at, (num_id, ilvl) in reversed(path):
            found = (found[0] if num_id is None else num_id, found[1] if ilvl is None else ilvl)
            style_numbers[at] = found
        return style_numbers.setdefault(style_id, found)

    # Each abstractNum's levels, followed through numStyleLink, resolved once.
    abstract_levels: dict[str, dict[int, _WordLevel] | None] = {}

    def levels_of(abstract_id: str) -> dict[int, _WordLevel] | None:
        if abstract_id in abstract_levels:
            return abstract_levels[abstract_id]
        abstract_levels[abstract_id] = None  # a numStyleLink cycle back here finds none
        found, seen, at = None, set(), abstract_id
        while at is not None and at not in seen and len(seen) < 64:
            seen.add(at)
            element = abstracts.get(at)
            if element is None:
                break
            link = _val(element, f"{{{W}}}numStyleLink")
            if link is None:
                found = _word_levels(element)
                break
            style = styles.get(f"numbering:{link}")
            num = nums.get(_val(style, f"{{{W}}}pPr/{{{W}}}numPr/{{{W}}}numId") or "") if style is not None else None
            at = _val(num, f"{{{W}}}abstractNumId") if num is not None else None
        abstract_levels[abstract_id] = found
        return found

    # Each num's (count key, levels by ilvl, the ilvl each paragraph style names), resolved once.
    resolved: dict[str, tuple[str, dict[int, _WordLevel], dict[str, int]] | None] = {}

    def num_of(num_id: str):
        if num_id in resolved:
            return resolved[num_id]
        found = None
        num = nums.get(num_id)
        abstract_id = _val(num, f"{{{W}}}abstractNumId") if num is not None else None
        base = levels_of(abstract_id) if abstract_id is not None else None
        if base is not None:
            levels, key = dict(base), f"abstract {abstract_id}"
            starts: dict[int, int] = {}
            for override in num.findall(f"{{{W}}}lvlOverride"):
                at = _integer(override.get(f"{{{W}}}ilvl"))
                if at is None or not 0 <= at < WORD_LEVELS:
                    continue
                key = f"num {num_id}"
                replaced = _word_levels(override).get(at)
                if replaced is not None:
                    levels[at] = replaced
                start = _val(override, f"{{{W}}}startOverride")
                if start is not None:
                    starts[at] = _start(start, 0)
            for at, start in starts.items():
                if at in levels:
                    levels[at] = copy.copy(levels[at])
                    levels[at].start = start
            by_style = {}
            for at in sorted(levels, reverse=True):
                if levels[at].style is not None:
                    by_style[levels[at].style] = at
            found = (key, levels, by_style)
        resolved[num_id] = found
        return found

    counter = Counter()

    def label(paragraph) -> str | None:
        style_id = _val(paragraph, f"{{{W}}}pPr/{{{W}}}pStyle") or default_style
        props = paragraph.find(f"{{{W}}}pPr/{{{W}}}numPr")
        num_id = _val(props, f"{{{W}}}numId") if props is not None else None
        ilvl = _integer(_val(props, f"{{{W}}}ilvl")) if props is not None else None
        if num_id is None or ilvl is None:
            from_style = style_number(style_id) if style_id is not None else (None, None)
            num_id = from_style[0] if num_id is None else num_id
            ilvl = from_style[1] if ilvl is None else ilvl
        if num_id is None or num_id.strip() == "0":
            return None
        found = num_of(num_id.strip())
        if found is None:
            return None
        key, levels, by_style = found
        if ilvl is None:
            ilvl = by_style.get(style_id, 0) if style_id is not None else 0
        level = levels.get(ilvl)
        if level is None:
            return None
        counts = counter.next(key, ilvl, level.start)
        if level.format == "bullet":
            return level.bullet or None

        def number(at: int) -> str:
            if at > ilvl:
                return ""
            shown = levels.get(at)
            return number_text(counts[at], shown.format if shown is not None else "decimal")

        return _written(level.pieces, number)

    return label


# Hangul.

def _hangul_head(package: Package):
    """The header part the manifest names first (its href from the root, else from Contents/),
    else Contents/header.xml, as hwpx_import finds it; None when there is none."""
    from hwpx.opc.relationships import is_header_part_name, normalize_part_name

    names = {normalize_part_name(name): name for name in package.names}
    for holder in package.xml(HWPX_CONTENT):
        if _local(holder) != "manifest":
            continue
        for item in holder:
            if _local(item) != "item" or item.get("id") is None:
                continue
            href = item.get("href", "").replace("\\", "/").strip()
            for candidate in (href, f"Contents/{href}"):
                try:
                    name = names.get(normalize_part_name(candidate))
                except ValueError:
                    name = None
                if name is not None:
                    if is_header_part_name(name):
                        return package.xml(name)
                    break
    return package.xml("Contents/header.xml") if "Contents/header.xml" in package.names else None


class _HangulHead:
    """One hh:paraHead: its format, text and start."""

    def __init__(self, head) -> None:
        self.format = head.get("numFormat", "DIGIT")
        self.pieces = _pieces(head.text or "", _HANGUL_PLACE)
        self.start = _start(head.get("start"), 1)


def hwpx_labels(package: Package) -> Callable[[etree._Element], str | None]:
    """The label function of a received Hangul file: a paragraph whose paraPr (by its place in
    the header's list, as Hangul finds it) has hh:heading NUMBER or OUTLINE takes the paraHead of
    its level (level + 1) in the numbering its idRef names (the section's outlineShapeIDRef for
    OUTLINE), its text with ^1 to ^10 replaced by those levels' counts in their own formats and
    ^N by the counts of levels 1 to L each followed by a dot, as python-hwpx's exporter writes
    them; a level above never counted counts at its start. BULLET shows the hh:bullet's char, a
    symbol-font one as its symbol. Numberings and bullets are found by id."""
    head = _hangul_head(package)
    numberings: dict[str, dict[int, _HangulHead]] = {}
    bullets: dict[str, str] = {}
    shapes: list = []
    if head is not None:
        for numbering in head.iter(f"{{{HH}}}numbering"):
            levels: dict[int, _HangulHead] = {}
            for para_head in numbering.findall(f"{{{HH}}}paraHead"):
                at = _integer(para_head.get("level"))
                if at is not None and 1 <= at <= HANGUL_LEVELS:
                    levels.setdefault(at - 1, _HangulHead(para_head))
            numberings.setdefault((numbering.get("id") or "").strip(), levels)
        for bullet in head.iter(f"{{{HH}}}bullet"):
            bullets.setdefault((bullet.get("id") or "").strip(), _symbol((bullet.get("char") or "")[:_MAX_LEVEL_TEXT]))
        holder = head.find(f"{{{HH}}}refList/{{{HH}}}paraProperties")
        if holder is None:
            holder = next(head.iter(f"{{{HH}}}paraProperties"), None)
        shapes = [child for child in holder if child.tag == f"{{{HH}}}paraPr"] if holder is not None else []

    # Each paragraph shape's heading as (type, idRef, level), by paraPrIDRef.
    headings: dict[str | None, tuple[str, str, int] | None] = {}

    def heading_of(ref: str | None) -> tuple[str, str, int] | None:
        if ref in headings:
            return headings[ref]
        found = None
        place = int(ref) if ref is not None and ref.isascii() and ref.isdigit() and len(ref) <= 9 else None
        if place is not None and place < len(shapes):
            heading = shapes[place].find(f"{{{HH}}}heading")
            level = _integer(heading.get("level")) if heading is not None else None
            if heading is not None and level is not None and 0 <= level < HANGUL_LEVELS:
                found = (heading.get("type", "NONE"), (heading.get("idRef") or "").strip(), level)
        headings[ref] = found
        return found

    # Each section root's outlineShapeIDRef.
    outlines: dict[object, str] = {}

    def outline_of(paragraph) -> str:
        root = paragraph.getroottree().getroot()
        if root not in outlines:
            section = next(root.iter(f"{{{HP}}}secPr"), None)
            outlines[root] = (section.get("outlineShapeIDRef") or "").strip() if section is not None else ""
        return outlines[root]

    counter = Counter()

    def label(paragraph) -> str | None:
        heading = heading_of(paragraph.get("paraPrIDRef"))
        if heading is None:
            return None
        kind, ref, level = heading
        if kind == "BULLET":
            return bullets.get(ref) or None
        if kind not in ("NUMBER", "OUTLINE"):
            return None
        numbering_id = outline_of(paragraph) if kind == "OUTLINE" else ref
        levels = numberings.get(numbering_id)
        shape = levels.get(level) if levels is not None else None
        if shape is None:
            return None
        starts = [levels[at].start if at in levels else 1 for at in range(HANGUL_LEVELS)]
        counts = counter.next(f"{kind} {numbering_id}", level, shape.start, starts[:level])

        def number(at: int) -> str:
            if at == _ALL:
                return "".join(f"{count}." for count in counts)
            shown = levels.get(at)
            value = counts[at] if at <= level else starts[at]
            return number_text(value, shown.format if shown is not None else "DIGIT")

        return _written(shape.pieces, number)

    return label
