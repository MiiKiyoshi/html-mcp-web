"""The HTML an imported document is written in, and its reading back.

Both importers write through the writers here and both exporters read through read_content, so
this is the one place the vocabulary is defined:

- <p data-src="A" style="..."> a paragraph; style holds only text-align, margin-left,
  text-indent, margin-top (space before), padding-bottom (space after, which adds to the next
  paragraph's space before as the received file's does) and line-height (a ratio of the size,
  or a length in pt for an exact or at-least line).
- <span data-run="A" style="..."> a run or a group of runs (A may end /i-j); style holds only
  font-weight, font-style, text-decoration (underline, line-through or both), color, font-size,
  vertical-align and background-color (a highlight or shading). Inside it,
  text, <br> (a line break) and <span data-tab></span> (a tab); b, strong, i, em, u, sup, sub
  and a span holding only style may wrap text the agent restyles. As the browser draws them, a
  wrapper's text-decoration adds its lines to the run's and its background-color covers the
  run's: neither takes the run's off.
- <span data-src="A" data-locked="KIND">shown text</span> a locked item (its text may hold the
  tab span, <br> and <img src style> pictures), <p data-src="A"
  data-locked="KIND"> a paragraph locked whole and <img data-src="A" data-locked="picture"> a
  picture: each is compared whole and never written from the HTML.
- <span data-src="A" data-field="text" ...>value</span> a fill-in field and <input
  type="checkbox" data-src="A" data-field="checkbox" ...> a checkbox.
- <span data-label>1.</span> a list label for the page only, first in its paragraph and holding
  text; left out of the canonical form (the diff refuses a received label changed or removed, and
  a label on a new paragraph whose clone source has none).
- <table>, <tr>, <td> holding blocks, <header> and <footer> holding paragraphs, each with
  data-src (in the Read view of a Hangul file edited in place also data-cols, data-cell and
  data-char, how its tables and letters look: hwpx_tables.py); <body data-page="W H T R B L HD FT"> in mm and data-look="FAMILY SIZE PITCH BEFORE AFTER
  ALIGN", the document's defaults: a run with no font-size has its SIZE, a paragraph with no
  text-align or margin-top its ALIGN and BEFORE.

Text is read exactly as written, entity references decoded, except for whitespace that holds a
newline: it reads as one space inside a paragraph and is dropped at a block's start and end and
between blocks, as the page shows it, so an agent's rewrapped source changes nothing (a real
line break is <br>). Anything else the reader does not know raises ReceivedFileError: what it
skipped would be lost on export. This module imports no lxml.
"""
from __future__ import annotations

import html
import json
import re
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Callable

from html_mcp_web.received.package import ReceivedFileError, shown
from html_mcp_web.template_content import VOID_ELEMENTS, ContentParser, Element, read_look

TAB = "<span data-tab></span>"
PARAGRAPH_STYLE = ("text-align", "margin-left", "text-indent", "margin-top", "padding-bottom", "line-height")
RUN_STYLE = ("font-weight", "font-style", "text-decoration", "color", "font-size", "vertical-align", "background-color")
#: Whitespace holding a newline, with the spaces and tabs around it.
_SOFT = re.compile(r"[ \t\r]*\n[ \t\r\n]*")
_BLANK = re.compile(r"[ \t\r\n]*")
_SOFT_START = re.compile(r"^[ \t\r]*\n[ \t\r\n]*")
_SOFT_END = re.compile(r"[ \t\r]*\n[ \t\r\n]*$")
#: C0 control characters other than tab: the page shows none of them as the export would write
#: them. C1 characters (U+007F to U+009F) are legal XML and Word files written in cp1252 hold them.
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f]")
#: What the writers turn into a space, so that whatever the import writes reads back.
_UNWRITABLE = re.compile(r"[\x00-\x08\x0b-\x1f]")
_SIZE = re.compile(r"(\d{1,4}(?:\.\d{1,4})?)pt")
_COLOR = re.compile(r"#([0-9A-Fa-f]{6})")
_HEAD = {"title", "meta", "link", "style", "script", "base", "noscript", "template"}
_NEW_BLOCK = "a new {tag} cannot be added to an imported document; add paragraphs or rows"


def _number(value: float) -> str:
    return format(round(value, 2), "g")


@dataclass(frozen=True)
class Marks:
    """How a run of text looks, as far as the export can write it back."""

    bold: bool = False
    italic: bool = False
    underline: bool = False
    color: str = "000000"
    size: float = 10.0
    script: str | None = None
    strike: bool = False
    # The ground behind the text (a highlight or shading) as RRGGBB, None when there is none.
    highlight: str | None = None

    def css(self, size: float = 10.0) -> str:
        """The run's style: each property whose value is not the default, in RUN_STYLE order;
        *size* is the document's own (its data-look), which a run of that size leaves out."""
        parts = []
        if self.bold:
            parts.append("font-weight: 700")
        if self.italic:
            parts.append("font-style: italic")
        lines = [name for name, on in (("underline", self.underline), ("line-through", self.strike)) if on]
        if lines:
            parts.append(f"text-decoration: {' '.join(lines)}")
        if self.color != "000000":
            parts.append(f"color: #{self.color}")
        if self.size != size:
            parts.append(f"font-size: {_number(self.size)}pt")
        if self.script:
            parts.append(f"vertical-align: {self.script}")
        if self.highlight is not None:
            parts.append(f"background-color: #{self.highlight}")
        return "; ".join(parts)

    @staticmethod
    def from_css(style: str, base: Marks) -> Marks:
        """*base* with the properties of *style* set; any property or value the export cannot
        write raises ReceivedFileError. text-decoration adds its lines to *base*'s, as the
        browser draws a line of the run around it through the text inside."""
        marks = base
        for name, value in _declarations(style):
            lowered = value.lower()
            if name == "font-weight" and lowered in ("700", "bold", "400", "normal"):
                marks = replace(marks, bold=lowered in ("700", "bold"))
            elif name == "font-style" and lowered in ("italic", "normal"):
                marks = replace(marks, italic=lowered == "italic")
            elif name == "text-decoration" and _lines(lowered) is not None:
                lines = _lines(lowered)
                marks = replace(marks, underline=marks.underline or "underline" in lines,
                                strike=marks.strike or "line-through" in lines)
            elif name == "color" and _COLOR.fullmatch(value):
                marks = replace(marks, color=value[1:].upper())
            elif name == "font-size" and _SIZE.fullmatch(lowered):
                marks = replace(marks, size=float(lowered[:-2]))
            elif name == "vertical-align" and lowered in ("super", "sub", "baseline"):
                marks = replace(marks, script=None if lowered == "baseline" else lowered)
            elif name == "background-color" and _COLOR.fullmatch(value):
                marks = replace(marks, highlight=value[1:].upper())
            elif name in RUN_STYLE:
                raise ReceivedFileError(
                    f'style "{shown(style, 80)}": {name}: {shown(value, 40)} cannot be written back; use '
                    "font-weight 700 or 400, font-style italic or normal, text-decoration underline, line-through, "
                    "both or none, color #RRGGBB, font-size in pt, vertical-align super, sub or baseline and "
                    "background-color #RRGGBB")
            else:
                raise ReceivedFileError(
                    f'style "{shown(style, 80)}": {shown(name, 40)} cannot be written back; a run of an imported '
                    "document takes only font-weight, font-style, text-decoration, color, font-size, "
                    "vertical-align and background-color")
        return marks


def _lines(value: str) -> set[str] | None:
    """The lines a text-decoration value names: none, or underline and line-through each at most
    once in either order; None for any other value."""
    if value == "none":
        return set()
    words = value.split()
    if words and len(set(words)) == len(words) and set(words) <= {"underline", "line-through"}:
        return set(words)
    return None


def _declarations(style: str) -> list[tuple[str, str]]:
    found = []
    for declaration in style.split(";"):
        if _BLANK.fullmatch(declaration):
            continue
        name, colon, value = declaration.partition(":")
        if not colon:
            raise ReceivedFileError(f'style "{shown(style, 80)}" is not a list of property: value')
        found.append((name.strip(" \t\r\n").lower(), value.strip(" \t\r\n")))
    return found


def _attribute(name: str, value: str) -> str:
    return f' {name}="{html.escape(value, quote=True)}"'


# Writers: every received string is escaped.

def text_html(text: str) -> str:
    """Received text as HTML: a tab as the tab span, a line feed as <br>, any other C0 control
    character as a space."""
    lines = []
    for line in _UNWRITABLE.sub(" ", text).split("\n"):
        lines.append(TAB.join(html.escape(part, quote=False) for part in line.split("\t")))
    return "<br>".join(lines)


def run_html(src: str, marks: Marks, inner: str, size: float = 10.0, more: str = "") -> str:
    """A run; *size* is the document's own, which its data-look names; *more*: attributes besides, as written."""
    css = marks.css(size)
    return f'<span{_attribute("data-run", src)}{more}{_attribute("style", css) if css else ""}>{inner}</span>'


def paragraph_html(src: str, style: dict[str, str], inner: str) -> str:
    unknown = set(style) - set(PARAGRAPH_STYLE)
    if unknown:
        raise ValueError(f"a received paragraph's style takes only {', '.join(PARAGRAPH_STYLE)}, not {sorted(unknown)}")
    css = "; ".join(f"{name}: {style[name]}" for name in PARAGRAPH_STYLE if name in style)
    return f'<p{_attribute("data-src", src)}{_attribute("style", css) if css else ""}>{inner}</p>'


def locked_html(src: str, kind: str, shown_text: str) -> str:
    attributes = _attribute("data-src", src) + _attribute("data-locked", kind)
    return f"<span{attributes}>{html.escape(_CONTROL.sub(' ', shown_text), quote=False)}</span>"


def _picture_style(width: float, height: float) -> str:
    return f"width: {_number(width)}pt; height: {_number(height)}pt"


def picture_html(src: str, file: str, width: float, height: float) -> str:
    return (f'<img{_attribute("data-src", src)} data-locked="picture"{_attribute("src", file)}'
            f'{_attribute("style", _picture_style(width, height))}>')


def locked_parts_html(src: str, kind: str, parts: list[str | tuple[str, float, float]]) -> str:
    """A locked item showing received text as a run shows it (tabs as the tab span, line feeds as
    <br>) and pictures, each (file, width, height), in their places."""
    inner = "".join(
        text_html(part) if isinstance(part, str)
        else f'<img{_attribute("src", part[0])}{_attribute("style", _picture_style(part[1], part[2]))}>'
        for part in parts)
    return f'<span{_attribute("data-src", src)}{_attribute("data-locked", kind)}>{inner}</span>'


def field_html(src: str, value: str, name: str = "", placeholder: str = "", choices: list[str] | None = None) -> str:
    attributes = _attribute("data-src", src) + ' data-field="text"'
    if name:
        attributes += _attribute("data-name", name)
    if placeholder:
        attributes += _attribute("data-placeholder", placeholder)
    if choices is not None:
        attributes += _attribute("data-choices", json.dumps(choices, ensure_ascii=False))
    return f"<span{attributes}>{html.escape(_CONTROL.sub(' ', value), quote=False)}</span>"


def checkbox_html(src: str, checked: bool, name: str = "", caption: str = "") -> str:
    return (f'<input type="checkbox"{_attribute("data-src", src)} data-field="checkbox"'
            f'{_attribute("data-name", name) if name else ""}{_attribute("data-caption", caption) if caption else ""}'
            f'{" checked" if checked else ""}>')


def label_html(text: str) -> str:
    return f"<span data-label>{html.escape(_CONTROL.sub(' ', text), quote=False)}</span>"


# The reading model.

@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Tab:
    pass


@dataclass(frozen=True)
class Break:
    pass


@dataclass(frozen=True)
class Piece:
    """Text, a tab or a break in its look; *run* is the enclosing data-run, None outside every run."""

    item: Text | Tab | Break
    marks: Marks
    run: str | None


@dataclass(frozen=True)
class Locked:
    """A locked item or paragraph; *html* is its canonical form, compared whole."""

    src: str
    kind: str
    html: str


@dataclass(frozen=True)
class Field:
    """A fill-in field (kind "text", value a str) or a checkbox (kind "checkbox", value a bool)."""

    src: str
    kind: str
    value: str | bool
    choices: list[str] | None
    name: str = ""
    placeholder: str = ""
    # A Hangul check button's caption, which Hangul draws beside its box.
    caption: str = ""


@dataclass
class Para:
    src: str | None
    style: str
    items: list[Piece | Locked | Field]
    text: str
    canonical: str
    # The list label shown before the paragraph, "" when there is none; never in canonical.
    label: str = ""


@dataclass
class Cell:
    src: str | None
    span: tuple[int, int]
    blocks: list[Para | TableBlock | Locked]
    canonical: str


@dataclass
class Row:
    src: str | None
    cells: list[Cell]
    canonical: str


@dataclass
class TableBlock:
    src: str
    rows: list[Row]
    canonical: str


@dataclass
class Story:
    src: str | None
    blocks: list[Para | TableBlock | Locked]


@dataclass
class Content:
    title: str
    page: str
    # The body's data-look as written, "" when there is none.
    look: str
    body: Story
    header: Story | None
    footer: Story | None


def block_text(block: Para | TableBlock | Locked | Row | Cell) -> str:
    if isinstance(block, Para):
        return block.text
    if isinstance(block, Locked):
        return locked_text(block)
    if isinstance(block, TableBlock):
        return " ".join(block_text(row) for row in block.rows)
    if isinstance(block, Row):
        return " ".join(block_text(cell) for cell in block.cells)
    return " ".join(block_text(inner) for inner in block.blocks)


def locked_text(locked: Locked) -> str:
    """The locked item's text, a tab span or <br> in it read as a space."""
    spaced = re.sub(r"<span data-tab[^>]*></span>|<br\b[^>]*>", " ", locked.html)
    return html.unescape(re.sub(r"<[^>]*>", "", spaced))


def label(what: str, src: str | None, text: str) -> str:
    """A block named for a message: its address and the first 40 characters of its text."""
    quoted = f'"{shown(text[:40], 200)}"'
    return f"{what} {src} {quoted}" if src is not None else f"the new {what} {quoted}"


# Reading.

class _Decoded(str):
    """Text decoded from a character or entity reference: never whitespace to normalise."""


class _Comment(str):
    pass


class _Parser(ContentParser):
    def handle_entityref(self, name: str) -> None:
        self.stack[-1].children.append(_Decoded(html.unescape(f"&{name};")))

    def handle_charref(self, name: str) -> None:
        self.stack[-1].children.append(_Decoded(_reference(name)))

    def handle_comment(self, data: str) -> None:
        self.stack[-1].children.append(_Comment(data))


def _reference(name: str) -> str:
    """A numeric reference as the page draws it. html.unescape maps 0 and 0x80 to 0x9F as a
    browser does but drops a control character or a noncharacter the browser keeps, so those
    are read as written, and the reader then refuses a control character as it refuses one
    written out."""
    decoded = html.unescape(f"&#{name};")
    if decoded:
        return decoded
    try:
        return chr(int(name[1:], 16) if name[:1] in "xX" else int(name))
    except (ValueError, OverflowError):
        return "\ufffd"


def _soft(text: str) -> str:
    return text if isinstance(text, _Decoded) else _SOFT.sub(" ", text)


def _no_control(text: str) -> str:
    match = _CONTROL.search(text)
    if match:
        raise ReceivedFileError(f"a control character (U+{ord(match.group()):04X}) cannot be written back; write <br> "
                                "for a line break and leave other control characters out")
    return text


def _texts(element: Element, trim: bool) -> list[str | Element]:
    """The element's children without comments, text read as the page shows it (newline whitespace
    as one space, dropped at the element's start and end when *trim*); a control character raises."""
    children = [child for child in element.children if not isinstance(child, _Comment)]
    found: list[str | Element] = []
    for at, child in enumerate(children):
        if isinstance(child, str):
            if not isinstance(child, _Decoded):
                text = str(child)
                if trim and at == 0:
                    text = _SOFT_START.sub("", text)
                if trim and at == len(children) - 1:
                    text = _SOFT_END.sub("", text)
                child = _SOFT.sub(" ", text)
            found.append(_no_control(str(child)))
        else:
            found.append(child)
    return found


def _plain(element: Element) -> str:
    """The element's text for a message, labels and comments left out."""
    parts = []
    for child in element.children:
        if isinstance(child, _Comment):
            continue
        if isinstance(child, str):
            parts.append(_soft(child))
        elif "data-label" not in child.attributes:
            parts.append(_plain(child))
    return "".join(parts).strip(" ")


def _canonical(element: Element, trim: bool = False) -> str:
    """The element written with its attributes sorted, style declarations normalised, text
    escaped, comments and labels dropped and newline whitespace read as one space (dropped at
    its start and end when *trim*)."""
    attributes = ""
    for name in sorted(element.attributes):
        value = element.attributes[name]
        if name == "style":
            value = "; ".join(f"{key}: {val}" for key, val in _declarations(value))
        attributes += _attribute(name, value)
    if element.tag in VOID_ELEMENTS:
        return f"<{element.tag}{attributes}>"
    inner = []
    for child in _texts(element, trim):
        if isinstance(child, str):
            inner.append(html.escape(child, quote=False))
        elif "data-label" not in child.attributes:
            inner.append(_canonical(child))
    return f"<{element.tag}{attributes}>{''.join(inner)}</{element.tag}>"


def _where(where: str | Callable[[], str]) -> str:
    """A message's place, built only when a message needs it."""
    return where() if callable(where) else where


def _check_attributes(element: Element, allowed: set[str], where: str | Callable[[], str]) -> None:
    unknown = sorted(set(element.attributes) - allowed)
    if unknown:
        raise ReceivedFileError(f"{_where(where)}: <{element.tag}> carries {', '.join(unknown)}, which an imported "
                                "document cannot write back")


def _children(element: Element, where: str) -> list[Element]:
    """The element children of a block container; whitespace between them is dropped and any
    other text refused."""
    found = []
    for child in element.children:
        if isinstance(child, _Comment):
            continue
        if isinstance(child, str):
            if isinstance(child, _Decoded) or not _BLANK.fullmatch(child):
                raise ReceivedFileError(f'{where}: text outside a paragraph, "{shown(child.strip(), 40)}"; '
                                        "write it in a <p>")
            continue
        found.append(child)
    return found


# Entries of a paragraph before its pieces are merged: ("text", str), ("soft",), ("tab",),
# ("break",), each with marks and run, or an item.
_RESTYLE = {"b": {"bold": True}, "strong": {"bold": True}, "i": {"italic": True}, "em": {"italic": True},
            "u": {"underline": True}, "sup": {"script": "super"}, "sub": {"script": "sub"}}


#: The size of a run with no font-size: the document's own, from its body's data-look, while
#: read_content reads it.
_BASE_SIZE: ContextVar[float] = ContextVar("_BASE_SIZE", default=10.0)


class _ParagraphReader:
    def __init__(self, element: Element, src: str | None) -> None:
        self.element = element
        self.src = src
        self.entries: list = []
        self.label: str | None = None

    @cached_property
    def where(self) -> str:
        """The paragraph's label, built only when a message needs it."""
        return label("paragraph", self.src, _plain(self.element))

    def place(self) -> str:
        return self.where

    def fail(self, message: str) -> ReceivedFileError:
        return ReceivedFileError(f"{self.where}: {message}")

    def read(self) -> list[Piece | Locked | Field]:
        try:
            self.inline(self.element, Marks(size=_BASE_SIZE.get()), None, top=True)
        except ReceivedFileError as error:
            if str(error).startswith(self.where):
                raise
            raise self.fail(str(error)) from None
        entries = self.entries
        while entries and entries[0][0] == "soft":
            entries = entries[1:]
        while entries and entries[-1][0] == "soft":
            entries = entries[:-1]
        items: list[Piece | Locked | Field] = []
        for entry in entries:
            if entry[0] in ("text", "soft"):
                text = entry[1] if entry[0] == "text" else " "
                marks, run = entry[-2], entry[-1]
                last = items[-1] if items else None
                if (isinstance(last, Piece) and isinstance(last.item, Text) and last.marks == marks
                        and last.run == run):
                    items[-1] = Piece(Text(last.item.text + text), marks, run)
                elif text:
                    items.append(Piece(Text(text), marks, run))
            elif entry[0] == "tab":
                items.append(Piece(Tab(), entry[1], entry[2]))
            elif entry[0] == "break":
                items.append(Piece(Break(), entry[1], entry[2]))
            else:
                items.append(entry[1])
        return items

    def text(self, data: str, marks: Marks, run: str | None) -> None:
        if isinstance(data, _Decoded):
            self.entries.append(("text", _no_control(str(data)), marks, run))
            return
        position = 0
        for match in _SOFT.finditer(data):
            if match.start() > position:
                self.entries.append(("text", _no_control(data[position:match.start()]), marks, run))
            self.entries.append(("soft", marks, run))
            position = match.end()
        if position < len(data):
            self.entries.append(("text", _no_control(data[position:]), marks, run))

    def inline(self, element: Element, marks: Marks, run: str | None, top: bool = False) -> None:
        for child in element.children:
            if isinstance(child, _Comment):
                continue
            if isinstance(child, str):
                self.text(child, marks, run)
                continue
            if "data-label" in child.attributes and child.tag == "span":
                self.list_label(child, top)
                continue
            self.element_item(child, marks, run)

    def list_label(self, child: Element, top: bool) -> None:
        """A list label: the paragraph's first child, holding text only."""
        _check_attributes(child, {"data-label"}, self.place)
        if not top or self.label is not None or any(entry[0] != "soft" for entry in self.entries):
            raise self.fail("a list label (<span data-label>) stands only first in its paragraph")
        texts = _texts(child, trim=True)
        if any(not isinstance(text, str) for text in texts):
            raise self.fail("a list label holds text only")
        self.label = "".join(texts)

    def element_item(self, child: Element, marks: Marks, run: str | None) -> None:
        tag, attributes = child.tag, child.attributes
        if tag == "br":
            _check_attributes(child, set(), self.place)
            self.entries.append(("break", marks, run))
        elif tag in _RESTYLE:
            _check_attributes(child, set(), self.place)
            self.inline(child, replace(marks, **_RESTYLE[tag]), run)
        elif tag == "img":
            self.locked(child, {"data-src", "data-locked", "src", "style"})
        elif tag == "input":
            self.checkbox(child)
        elif tag != "span":
            raise self.fail(f"<{tag}> is not part of an imported document's HTML; write text, <br>, <b>, <i>, <u>, "
                            "<sup>, <sub> or a span with a style")
        elif "data-tab" in attributes:
            _check_attributes(child, {"data-tab"}, self.place)
            if any(not isinstance(inner, _Comment) for inner in child.children):
                raise self.fail("a tab span holds nothing; write the text after it")
            self.entries.append(("tab", marks, run))
        elif "data-run" in attributes:
            _check_attributes(child, {"data-run", "style", "data-char"}, self.place)
            if run is not None:
                raise self.fail(f"run {attributes['data-run']} stands inside run {run}; a run holds no run")
            if self.src is None:
                raise self.fail(f"run {shown(attributes['data-run'])} stands in a new paragraph; write a new "
                                "paragraph's text without data-run")
            if not attributes["data-run"].startswith(self.src + "/"):
                raise self.fail(f"run {shown(attributes['data-run'])} is not a run of this paragraph; write the text "
                                "without data-run")
            self.inline(child, Marks.from_css(attributes.get("style", ""), marks), attributes["data-run"])
        elif "data-locked" in attributes:
            self.locked(child, {"data-src", "data-locked"})
        elif "data-field" in attributes:
            self.field(child)
        else:
            _check_attributes(child, {"style"}, self.place)
            self.inline(child, Marks.from_css(attributes.get("style", ""), marks), run)

    def locked(self, child: Element, allowed: set[str]) -> None:
        if "data-src" not in child.attributes or "data-locked" not in child.attributes:
            raise self.fail(f"a locked item without data-src or data-locked (<{child.tag}>) cannot be added to an "
                            "imported document")
        _check_attributes(child, allowed, self.place)
        attributes = child.attributes
        self.entries.append(("item", Locked(attributes["data-src"], attributes["data-locked"],
                                            _canonical(child, trim=True))))

    def field(self, child: Element) -> None:
        attributes = child.attributes
        if attributes.get("data-field") != "text" or "data-src" not in attributes:
            raise self.fail("a field is a span with data-src and data-field=\"text\"; a new field cannot be added")
        _check_attributes(child, {"data-src", "data-field", "data-name", "data-placeholder", "data-choices"},
                          self.place)
        value = []
        for inner in _texts(child, trim=True):
            if not isinstance(inner, str):
                raise self.fail(f"<{inner.tag}> inside a field; a field holds text only")
            value.append(inner)
        choices = None
        if "data-choices" in attributes:
            try:
                choices = json.loads(attributes["data-choices"])
            except ValueError:
                choices = None
            if not isinstance(choices, list) or not all(isinstance(choice, str) for choice in choices):
                raise self.fail(f"field {attributes['data-src']}: data-choices is not a JSON list of strings")
        self.entries.append(("item", Field(attributes["data-src"], "text", "".join(value), choices,
                                           attributes.get("data-name", ""), attributes.get("data-placeholder", ""))))

    def checkbox(self, child: Element) -> None:
        attributes = child.attributes
        if (attributes.get("type") != "checkbox" or attributes.get("data-field") != "checkbox"
                or "data-src" not in attributes):
            raise self.fail("an <input> is a checkbox with data-src and data-field=\"checkbox\"; a new one cannot be "
                            "added")
        _check_attributes(child, {"type", "data-src", "data-field", "data-name", "data-caption", "checked"},
                          self.place)
        self.entries.append(("item", Field(attributes["data-src"], "checkbox", "checked" in attributes, None,
                                           attributes.get("data-name", ""), caption=attributes.get("data-caption", ""))))


def _paragraph_style(style: str, where: str | Callable[[], str]) -> str:
    declarations = dict(_declarations(style))
    unknown = sorted(set(declarations) - set(PARAGRAPH_STYLE))
    if unknown:
        raise ReceivedFileError(f"{_where(where)}: its style holds {', '.join(unknown)}; an imported paragraph takes only "
                                f"{', '.join(PARAGRAPH_STYLE)}")
    return "; ".join(f"{name}: {declarations[name]}" for name in PARAGRAPH_STYLE if name in declarations)


def _items_canonical(items: list[Piece | Locked | Field], masked: bool = False) -> str:
    """The items written in the vocabulary, one span per run of pieces of one look; *masked*
    writes a locked item or field as its address alone."""
    out = []
    for item in items:
        if isinstance(item, Locked):
            out.append(f'<locked src="{html.escape(item.src)}">' if masked else item.html)
        elif isinstance(item, Field):
            if masked:
                out.append(f'<field src="{html.escape(item.src)}">')
            elif item.kind == "checkbox":
                out.append(checkbox_html(item.src, bool(item.value), item.name, item.caption))
            else:
                out.append(field_html(item.src, str(item.value), item.name, item.placeholder, item.choices))
        else:
            piece = item.item
            inner = text_html(piece.text) if isinstance(piece, Text) else TAB if isinstance(piece, Tab) else "<br>"
            css = item.marks.css()
            run = _attribute("data-run", item.run) if item.run is not None else ""
            out.append(f'<span{run}{_attribute("style", css)}>{inner}</span>')
    return "".join(out)


def frame(para: Para) -> str:
    """The paragraph as the diff compares it for a paragraph change: its style and items, each
    locked item and field by its address alone (they are compared on their own)."""
    return f"{para.style}|{_items_canonical(para.items, masked=True)}"


def _para(element: Element, where: str) -> Para:
    src = element.attributes.get("data-src")
    def place() -> str:
        return f"{where}: {label('paragraph', src, _plain(element))}"

    _check_attributes(element, {"data-src", "style"}, place)
    style = _paragraph_style(element.attributes.get("style", ""), place)
    reader = _ParagraphReader(element, src)
    items = reader.read()
    text = "".join(
        (item.item.text if isinstance(item.item, Text) else "\t" if isinstance(item.item, Tab) else "\n")
        if isinstance(item, Piece) else locked_text(item) if isinstance(item, Locked)
        else item.value if item.kind == "text" else "" for item in items)
    head = (_attribute("data-src", src) if src is not None else "") + _attribute("style", style)
    return Para(src, style, items, text, f"<p{head}>{_items_canonical(items)}</p>", reader.label or "")


def _locked_block(element: Element, where: str) -> Locked:
    src = element.attributes.get("data-src")
    if src is None:
        raise ReceivedFileError(f"{where}: {_NEW_BLOCK.format(tag='locked paragraph')}")
    _check_attributes(element, {"data-src", "data-locked", "style"}, f"{where}: paragraph {src}")
    return Locked(src, element.attributes["data-locked"], _canonical(element, trim=True))


def _blocks(element: Element, where: str) -> list[Para | TableBlock | Locked]:
    blocks: list[Para | TableBlock | Locked] = []
    for child in _children(element, where):
        if child.tag == "p":
            blocks.append(_locked_block(child, where) if "data-locked" in child.attributes else _para(child, where))
        elif child.tag == "table" and "data-src" in child.attributes:
            blocks.append(_table(child, where))
        elif "data-src" not in child.attributes:
            raise ReceivedFileError(f"{where}: {_NEW_BLOCK.format(tag=child.tag)}")
        else:
            raise ReceivedFileError(f"{where}: <{child.tag} data-src=\"{shown(child.attributes['data-src'])}\"> is not "
                                    "part of an imported document's HTML")
    return blocks


def _rows(element: Element, where: str) -> list[Element]:
    rows = []
    for child in _children(element, where):
        if child.tag in ("tbody", "thead", "tfoot") and not child.attributes:
            rows.extend(_rows(child, where))
        elif child.tag == "tr":
            rows.append(child)
        else:
            raise ReceivedFileError(f"{where}: {_NEW_BLOCK.format(tag=child.tag)}" if "data-src" not in child.attributes
                                    else f"{where}: <{child.tag}> is not part of an imported table")
    return rows


def _span(value: str, where: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,3}", value):
        raise ReceivedFileError(f'{where}: "{shown(value, 20)}" is not a column or row count')
    return int(value)


def _table(element: Element, where: str) -> TableBlock:
    src = element.attributes["data-src"]
    _check_attributes(element, {"data-src", "data-cols"}, f"{where}: table {src}")
    table_where = f"table {src}"
    rows = []
    for tr in _rows(element, table_where):
        row_src = tr.attributes.get("data-src")
        _check_attributes(tr, {"data-src"}, table_where)
        cells = []
        for td in _children(tr, f"row {row_src}" if row_src else table_where):
            cell_src = td.attributes.get("data-src")
            if td.tag != "td" or (cell_src is None and row_src is not None):
                raise ReceivedFileError(f"{table_where}: {_NEW_BLOCK.format(tag=td.tag)}")
            cell_where = f"cell {cell_src}" if cell_src else f"a new cell of {table_where}"
            _check_attributes(td, {"data-src", "colspan", "rowspan", "data-cell"}, cell_where)
            span = (_span(td.attributes.get("colspan", "1"), cell_where),
                    _span(td.attributes.get("rowspan", "1"), cell_where))
            blocks = _blocks(td, cell_where)
            head = (_attribute("data-src", cell_src) if cell_src else "") + f' colspan="{span[0]}" rowspan="{span[1]}"'
            inner = "".join(block.html if isinstance(block, Locked) else block.canonical for block in blocks)
            cells.append(Cell(cell_src, span, blocks, f"<td{head}>{inner}</td>"))
        head = _attribute("data-src", row_src) if row_src else ""
        rows.append(Row(row_src, cells, f"<tr{head}>{''.join(cell.canonical for cell in cells)}</tr>"))
    inner = "".join(row.canonical for row in rows)
    return TableBlock(src, rows, f'<table{_attribute("data-src", src)}>{inner}</table>')


def _find(element: Element, tag: str) -> Element | None:
    for child in element.children:
        if isinstance(child, Element):
            if child.tag == tag:
                return child
            found = _find(child, tag)
            if found is not None:
                return found
    return None


def _outside_body(root: Element) -> list[Element]:
    """The bodies of the document; an element or text outside the body and the head's own
    children raises, since the page would show what the export cannot write."""
    html_elements = [child for child in root.children if isinstance(child, Element) and child.tag == "html"]
    heads = [child for parent in [root] + html_elements for child in parent.children
             if isinstance(child, Element) and child.tag == "head"]
    for head in heads:
        for child in head.children:
            if isinstance(child, Element) and child.tag not in _HEAD:
                raise ReceivedFileError(f"<{child.tag}> stands in the head, where the page shows it in the body; an "
                                        "imported document's content is all in its <body>")
            if isinstance(child, str) and not isinstance(child, _Comment) and (
                    isinstance(child, _Decoded) or not _BLANK.fullmatch(child)):
                raise ReceivedFileError(f'text in the head, "{shown(child.strip(), 40)}"; an imported document\'s '
                                        "content is all in its <body>")
    for parent in [root] + html_elements:
        for child in parent.children:
            if isinstance(child, _Comment):
                continue
            if isinstance(child, str):
                if isinstance(child, _Decoded) or not _BLANK.fullmatch(child):
                    raise ReceivedFileError(f'text outside the body, "{shown(child.strip(), 40)}"; an imported '
                                            "document's content is all in its <body>")
            elif not (child.tag in ("head", "body") or child.tag == "html" and parent is root):
                raise ReceivedFileError(f"<{child.tag}> stands outside the body; an imported document's content is "
                                        "all in its <body>")
    return _all(root, "body")


def _all(element: Element, tag: str) -> list[Element]:
    found = []
    for child in element.children:
        if isinstance(child, Element):
            if child.tag == tag:
                found.append(child)
            found.extend(_all(child, tag))
    return found


def _story(element: Element) -> Story:
    src = element.attributes.get("data-src")
    if src is None:
        raise ReceivedFileError(_NEW_BLOCK.format(tag=element.tag))
    _check_attributes(element, {"data-src"}, f"the {element.tag} {src}")
    return Story(src, _blocks(element, f"the {element.tag} {src}"))


def read_content(html_text: str) -> Content:
    parser = _Parser()
    try:
        parser.feed(html_text)
        parser.close()
    except ReceivedFileError:
        raise
    except (ValueError, AssertionError) as error:
        raise ReceivedFileError(f"the content is not well-formed HTML: {shown(str(error), 120)}") from None
    bodies = _outside_body(parser.root)
    if len(bodies) != 1:
        raise ReceivedFileError("the content has no <body>" if not bodies else
                                "the content has a second <body>; an imported document has one")
    body = bodies[0]
    title_element = _find(parser.root, "title")
    title = "".join(str(child) for child in title_element.children if isinstance(child, str)
                    and not isinstance(child, _Comment)) if title_element is not None else ""
    look = body.attributes.get("data-look", "")
    if look:
        try:
            size = read_look(look).size
        except ValueError as error:
            raise ReceivedFileError(str(error)) from None
    else:
        size = 10.0
    token = _BASE_SIZE.set(size)
    try:
        return _content(title, body, look)
    finally:
        _BASE_SIZE.reset(token)


def _content(title: str, body: Element, look: str) -> Content:
    header = footer = None
    kept = Element("body", {})
    for child in body.children:
        if isinstance(child, Element) and child.tag in ("header", "footer"):
            if (header if child.tag == "header" else footer) is not None:
                raise ReceivedFileError(f"the body holds a second {child.tag}; an imported document has one")
            story = _story(child)
            if child.tag == "header":
                header = story
            else:
                footer = story
        else:
            kept.children.append(child)
    return Content(title, body.attributes.get("data-page", ""), look, Story(None, _blocks(kept, "the body")), header,
                   footer)

