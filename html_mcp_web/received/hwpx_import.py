"""A received Hangul file read into the imported-HTML vocabulary of markup.py.

Each section of the spine is read in order. A paragraph, table, row and cell is written with
its address in the received XML. A run holding only text (with its tabs, line breaks and
no-break spaces) is a span, and consecutive such runs of one character shape are one; a run
holding anything else is one span with its controls as locked items in their places. A 누름틀
(CLICK_HERE field) whose end is in its paragraph with only text between is a fill-in field, an
hp:checkBtn a checkbox, and everything the export cannot write from the HTML (section settings,
other fields, notes, pictures, drawings, equations, form controls) a locked item showing what
it shows. A paragraph holding a tracked change is locked whole. A table stands as a block after
the paragraph holding it.

Hangul finds a character or paragraph shape by its place in the header's list, not its id, and
so does this reader. Nothing outside the zip is read: a picture's bytes come from the package
through the manifest, its file name is its hash and its format is sniffed from the bytes. Every
cost is bounded by the received file's tags: shapes, the manifest and pictures are resolved once
each, a 누름틀's end is found through one map per paragraph, and the HTML is refused past
importing.MAX_HTML_BYTES as it is written.
"""
from __future__ import annotations

import html
import re
from bisect import bisect_right
from collections import Counter

from html_mcp_web.received.address import Address, element_children, format_address
from html_mcp_web.received.importing import (
    ATTRIBUTE_CONTROL, HtmlBudget, Imported, checkbox_bytes, family, field_bytes, picture_file)
from html_mcp_web.received.labels import hwpx_labels
from html_mcp_web.received.markup import (
    Marks, checkbox_html, field_html, label_html, locked_parts_html, paragraph_html, picture_html, run_html,
    text_html)
from html_mcp_web.received.hwpx_tables import TableLooks
from html_mcp_web.received.package import HWPX_CONTENT, Package, ReceivedFileError, shown
from html_mcp_web.template_content import Look

HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HH = "http://www.hancom.co.kr/hwpml/2011/head"
HC = "http://www.hancom.co.kr/hwpml/2011/core"

P, RUN, T, TBL, TR, TC = (f"{{{HP}}}{name}" for name in ("p", "run", "t", "tbl", "tr", "tc"))
SUBLIST, CTRL, LINESEGS = f"{{{HP}}}subList", f"{{{HP}}}ctrl", f"{{{HP}}}linesegarray"

#: Children of hp:t a span shows as text.
_TEXT_MARKS = {f"{{{HP}}}tab": "\t", f"{{{HP}}}lineBreak": "\n", f"{{{HP}}}nbSpace": " "}
#: Other children of hp:t that show a character, as python-hwpx reads them.
_MARK_SHOWS = {"fwSpace": "　", "hyphen": "­"}
_TRACKED = {f"{{{HP}}}{name}" for name in ("insertBegin", "insertEnd", "deleteBegin", "deleteEnd")}
_DRAWINGS = {"rect", "ellipse", "line", "arc", "polygon", "curve", "connectLine", "container", "textart", "video"}
_FORMS = {"btn", "radioBtn", "comboBox", "listBox", "edit", "scrollBar"}
_RUN_KINDS = {"secPr": "section settings", "ole": "OLE object", "chart": "chart", "equation": "equation",
              **{name: "form control" for name in _FORMS}}
_CTRL_KINDS = {"colPr": "section settings", "footNote": "footnote", "endNote": "endnote", "autoNum": "field",
               "fieldBegin": "field", "fieldEnd": "field", "bookmark": "bookmark", "hiddenComment": "comment"}
#: What a locked item never shows: the stories shown or counted on their own, settings, a
#: field's parameters.
_UNSHOWN = {"header", "footer", "linesegarray", "secPr", "parameters", "fieldEnd", "hiddenComment"}
_ALIGN = {"JUSTIFY": "justify", "CENTER": "center", "RIGHT": "right", "DISTRIBUTE": "justify",
          "DISTRIBUTE_SPACE": "justify"}
#: The page of Hangul's new document (A4, its default margins), for a section that names none.
_PAGE_DEFAULTS = {"width": 59528, "height": 84189, "left": 8504, "right": 8504, "top": 5668, "bottom": 4252,
                  "header": 4252, "footer": 4252}
_MAX_HWPUNIT = 1_000_000  # about 3.5 m: larger is not a page
_MAX_INDENT = 158_400  # 22 inches, as the Word reader clamps
_MAX_SPAN = 9999
#: Distinct names of unknown block elements the report names; the rest are "other element".
_NAMED_UNKNOWN = 8


def import_hwpx(package: Package, title: str, media_dir: str = "media", looks: bool = False) -> Imported:
    """The received Hangul file *package* as imported HTML. *title* is the document's, written
    around the body by the caller; a picture's src is *media_dir*/<file name>, the path the page
    reads it from. *looks*: with how its tables look (hwpx_tables.py), for a page that is only read."""
    if package.format != "hwpx":
        raise ReceivedFileError("the received file is not a .hwpx file")
    return _Importer(package, media_dir, looks).run()


def _local(element) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _integer(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


def _place(value: str | None) -> int | None:
    """A place in a header list named by an IDRef: a plain decimal, never a sign."""
    if value is None or not value.isascii() or not value.isdigit() or len(value) > 9:
        return None
    return int(value)


def _number(value: float) -> str:
    return format(round(value, 2), "g")


def _plural(count: int, word: str) -> str:
    if count == 1 or word.endswith("settings"):
        return f"{count} {word}"
    return f"{count} {word}es" if word.endswith(("x", "s", "ch")) else f"{count} {word}s"


def _clean(text: str | None) -> str:
    """Text of hp:t as the page shows it: a line feed or carriage return in it is a space."""
    return (text or "").replace("\r", " ").replace("\n", " ")


def _t_parts(t) -> list:
    """An hp:t's content in order: text (its tabs, line breaks and no-break spaces as
    characters) and each other child as (its place among the element children, the element)."""
    out = [_clean(t.text)]
    place = 0
    for child in t:
        if isinstance(child.tag, str):
            if child.tag in _TEXT_MARKS:
                out.append(_TEXT_MARKS[child.tag])
            else:
                out.append((place, child))
            place += 1
        out.append(_clean(child.tail))
    return [part for part in out if part != ""]


def plain_t(element) -> bool:
    return element.tag == T and all(child.tag in _TEXT_MARKS for child in element_children(element))


def pure_t(element) -> bool:
    """An hp:t a 누름틀's value can be written back as: text and no-break spaces only."""
    return element.tag == T and all(child.tag == f"{{{HP}}}nbSpace" for child in element_children(element))


def t_text(element) -> str:
    return "".join(part for part in _t_parts(element) if isinstance(part, str))


def ctrl_only(element, name: str):
    """The one child of an hp:ctrl when it is hp:<name>, else None."""
    if element.tag != CTRL:
        return None
    inner = element_children(element)
    return inner[0] if len(inner) == 1 and inner[0].tag == f"{{{HP}}}{name}" else None


def story_ctrl(element) -> bool:
    """An hp:ctrl holding only headers and footers: shown as the page's own, or counted."""
    inner = element_children(element) if element.tag == CTRL else []
    return bool(inner) and all(child.tag in (f"{{{HP}}}header", f"{{{HP}}}footer") for child in inner)


#: The line shapes that strike text: python-hwpx's _UNDERLINE_SHAPES (document_parts.py).
STRIKE_SHAPES = {"SOLID", "DASH", "DOT", "DASH_DOT", "DASH_DOT_DOT", "LONG_DASH", "CIRCLE", "DOUBLE_SLIM",
                 "SLIM_THICK", "THICK_SLIM", "SLIM_THICK_SLIM", "WAVE", "DOUBLEWAVE"}


def char_marks(shape) -> Marks:
    """How text in the character shape *shape* (an hh:charPr) looks; the export reads a shape it
    writes with the same function."""
    underline = shape.find(f"{{{HH}}}underline")
    strikeout = shape.find(f"{{{HH}}}strikeout")
    color = shape.get("textColor", "")
    shade = shape.get("shadeColor", "")
    height = _integer(shape.get("height"))
    script = ("super" if shape.find(f"{{{HH}}}supscript") is not None
              else "sub" if shape.find(f"{{{HH}}}subscript") is not None else None)
    return Marks(
        bold=shape.find(f"{{{HH}}}bold") is not None,
        italic=shape.find(f"{{{HH}}}italic") is not None,
        underline=underline is not None and underline.get("type", "NONE").upper() != "NONE",
        color=color[1:].upper() if re.fullmatch(r"#[0-9A-Fa-f]{6}", color) else "000000",
        size=10.0 if height is None else max(100, min(409_600, height)) / 100,
        script=script,
        # Struck when hh:strikeout has one of the line shapes python-hwpx writes for a strike
        # (Hangul 9.1 writes shape="3D" on unstruck text, so the 3D family and anything unknown
        # are none); the shade colour is the ground behind the text ("none" is no ground).
        strike=strikeout is not None and (strikeout.get("shape") or "").upper() in STRIKE_SHAPES,
        highlight=shade[1:].upper() if re.fullmatch(r"#[0-9A-Fa-f]{6}", shade) else None)


def _span(value: str | None) -> int:
    found = _integer(value)
    return 1 if found is None else max(1, min(_MAX_SPAN, found))


class _Importer(HtmlBudget):
    def __init__(self, package: Package, media_dir: str, looks: bool = False) -> None:
        from hwpx.opc.relationships import is_header_part_name, normalize_part_name

        self.package = package
        self.main = package.main
        self.media_dir = media_dir.rstrip("/")
        self.headings: list[str] = []
        self.media: dict[str, bytes] = {}
        self.counts: Counter[str] = Counter()
        self.locked_kinds: Counter[str] = Counter()
        self.not_shown: Counter[str] = Counter()
        self.unknown_names: set[str] = set()
        self.normalize = normalize_part_name
        self.names = {normalize_part_name(name): name for name in package.names}
        # The manifest, read once: each item's href and whether it is embedded.
        self.manifest: dict[str, tuple[str, str | None]] = {}
        # Each item's part in the package, None when it is not there.
        self.parts: dict[str, str | None] = {}
        header_part = None
        for holder in package.xml(HWPX_CONTENT):
            if _local(holder) != "manifest":
                continue
            for item in holder:
                if _local(item) != "item" or item.get("id") is None:
                    continue
                name = self.resolve(item.get("href", ""))
                if item.get("id") not in self.manifest:
                    self.manifest[item.get("id")] = (item.get("href", ""), item.get("isEmbeded"))
                    self.parts[item.get("id")] = name
                if header_part is None and name is not None and is_header_part_name(name):
                    header_part = name
        if header_part is None and "Contents/header.xml" in package.names:
            header_part = "Contents/header.xml"
        head = package.xml(header_part) if header_part is not None else None
        self.char_shapes = self.definitions(head, "charProperties", "charPr")
        self.para_shapes = self.definitions(head, "paraProperties", "paraPr")
        # The character size a margin in unit="CHAR" counts in: 바탕글's, the first style.
        self.char_height = 1000
        style = next(head.iter(f"{{{HH}}}style"), None) if head is not None else None
        place = _place(style.get("charPrIDRef")) if style is not None else None
        if place is not None and place < len(self.char_shapes):
            self.char_height = _integer(self.char_shapes[place].get("height")) or 1000
        # 바탕글's shapes are the document's defaults, its look.
        self.default_char = style.get("charPrIDRef") if style is not None else None
        self.default_para = style.get("paraPrIDRef") if style is not None else None
        self.fonts = {font.get("id"): font.get("face", "") for faces in self.definitions(head, "fontfaces", "fontface")
                      if faces.get("lang") == "HANGUL" for font in faces if _local(font) == "font"}
        # Hancom reads a margin outside hp:switch doubled in a file an older Hangul saved.
        self.doubled = False
        if "version.xml" in package.names:
            try:
                self.doubled = float(package.xml("version.xml").get("xmlVersion", "")) < 1.31
            except ValueError:
                self.doubled = False
        self.note_numbers = self.number_notes()
        # Each field begin's type by its section and id, so a memo's end is known as one.
        self.begin_types = {(part, begin.get("id")): begin.get("type") for part in package.sections
                            for begin in package.xml(part).iter(f"{{{HP}}}fieldBegin")}
        self.marks_cache: dict[str | None, Marks] = {}
        self.css_cache: dict[str | None, dict[str, str]] = {}
        self.look = self.read_look()
        # Each picture's (file name, or None when not shown, and its label) by its part, so
        # many manifest ids naming one entry read, sniff and hash it once.
        self.pictures: dict[str, tuple[str | None, str]] = {}
        self.labels = hwpx_labels(package)
        self.tables = TableLooks(self.definitions(head, "borderFills", "borderFill")) if looks else None

    def number_notes(self) -> dict:
        """Each footnote's and endnote's number, counted in document order: from its newNum in
        the first section and in a section whose numbering is ON_SECTION, on from the section
        before otherwise. (A page-by-page count and hp:newNum are not followed.)"""
        numbers: dict = {}
        counters = {"footNote": 0, "endNote": 0}
        for at, part in enumerate(self.package.sections):
            root = self.package.xml(part)
            section = next(root.iter(f"{{{HP}}}secPr"), None)
            for kind in counters:
                numbering = section.find(f"{{{HP}}}{kind}Pr/{{{HP}}}numbering") if section is not None else None
                start = _integer(numbering.get("newNum")) if numbering is not None else None
                if start is not None and (at == 0 or numbering.get("type") == "ON_SECTION"):
                    counters[kind] = max(0, min(10 ** 6, start)) - 1
            for note in root.iter(f"{{{HP}}}footNote", f"{{{HP}}}endNote"):
                kind = _local(note)
                counters[kind] += 1
                numbers[note] = str(counters[kind])
        return numbers

    @staticmethod
    def definitions(head, holder: str, name: str) -> list:
        """The header's definitions of *name* in *holder*, in place order."""
        if head is None:
            return []
        found = head.find(f"{{{HH}}}refList/{{{HH}}}{holder}")
        if found is None:
            found = next(head.iter(f"{{{HH}}}{holder}"), None)
        return [child for child in found if child.tag == f"{{{HH}}}{name}"] if found is not None else []

    def resolve(self, href: str) -> str | None:
        """A manifest href as a part the package holds (from the root, else from Contents/)."""
        for candidate in (href, f"Contents/{href}"):
            try:
                name = self.names.get(self.normalize(candidate.replace("\\", "/").strip()))
            except ValueError:
                name = None
            if name is not None:
                return name
        return None

    # Size.

    def address(self, part: str, path: tuple[int, ...], last: int | None = None) -> str:
        return format_address(Address(part, path, last), self.main)

    # The document.

    def run(self) -> Imported:
        body: list[str] = []
        for part in self.package.sections:
            body.extend(self.blocks(self.package.xml(part), (), part))
        first = self.package.xml(self.main)
        stories = {"header": None, "footer": None}
        for name in ("header", "footer"):
            found = self.story(first, name)
            total = sum(1 for part in self.package.sections for _ in self.package.xml(part).iter(f"{{{HP}}}{name}"))
            if found is not None:
                element, path = found
                src = self.address(self.main, path)
                inner = [block for index, sub in enumerate(element_children(element)) if sub.tag == SUBLIST
                         for block in self.blocks(sub, (*path, index), self.main)]
                stories[name] = self.wrote(f'<{name} data-src="{html.escape(src, quote=True)}">', src) + "\n".join(
                    inner) + f"</{name}>"
                total -= 1
            if total:
                self.not_shown[name] += total
        parts = [stories["header"], "\n".join(body), stories["footer"]]
        return Imported("\n".join(part for part in parts if part), self.media, self.page(first), self.report(),
                        str(self.look), self.headings, self.tables.style() if self.tables is not None else "")

    def story(self, root, name: str):
        """The first section's header or footer of BOTH pages, else of odd pages, as (element,
        path): Hangul keeps them in hp:ctrl in the section's paragraphs."""
        found: dict[str, tuple] = {}
        for p_index, paragraph in enumerate(element_children(root)):
            if paragraph.tag != P:
                continue
            for r_index, run in enumerate(element_children(paragraph)):
                if run.tag != RUN:
                    continue
                for c_index, ctrl in enumerate(element_children(run)):
                    if not story_ctrl(ctrl):
                        continue
                    for s_index, element in enumerate(element_children(ctrl)):
                        if element.tag == f"{{{HP}}}{name}":
                            found.setdefault(element.get("applyPageType", "BOTH"),
                                             (element, (p_index, r_index, c_index, s_index)))
        return found.get("BOTH") or found.get("ODD")

    def page(self, root) -> str:
        values = dict(_PAGE_DEFAULTS)
        section = None
        for paragraph in element_children(root):
            for run in element_children(paragraph) if paragraph.tag == P else []:
                section = run.find(f"{{{HP}}}secPr") if run.tag == RUN else None
                if section is not None:
                    break
            if section is not None:
                break
        landscape = False
        page = section.find(f"{{{HP}}}pagePr") if section is not None else None
        if page is not None:
            landscape = page.get("landscape") == "NARROWLY"
            for element, names in ((page, ("width", "height")),
                                   (page.find(f"{{{HP}}}margin"),
                                    ("left", "right", "top", "bottom", "header", "footer"))):
                if element is None:
                    continue
                for name in names:
                    value = _integer(element.get(name))
                    if value is None or not 0 <= value <= _MAX_HWPUNIT or value == 0 and name in ("width", "height"):
                        continue
                    values[name] = value
        width, height = values["width"], values["height"]
        if landscape:
            width, height = height, width
        order = (width, height, values["top"] + values["header"], values["right"], values["bottom"] + values["footer"],
                 values["left"], values["top"], values["bottom"])
        return " ".join(f"{value * 25.4 / 7200:.1f}" for value in order)

    # Looks, by place.

    def marks(self, ref: str | None) -> Marks:
        if ref in self.marks_cache:
            return self.marks_cache[ref]
        place = _place(ref)
        shape = self.char_shapes[place] if place is not None and place < len(self.char_shapes) else None
        marks = Marks() if shape is None else char_marks(shape)
        self.marks_cache[ref] = marks
        return marks

    def margin(self, element, name: str, halve: bool) -> int:
        value = element.find(f"{{{HC}}}{name}") if element is not None else None
        amount = _integer(value.get("value")) if value is not None else None
        if amount is None:
            return 0
        if value.get("unit") == "CHAR":
            amount = amount * self.char_height // 200
        return amount // 2 if halve else amount

    def para_shape(self, ref: str | None):
        place = _place(ref)
        return self.para_shapes[place] if place is not None and place < len(self.para_shapes) else None

    def shape_margin(self, shape) -> tuple:
        """The paragraph shape's hh:margin and whether to halve it: from hp:switch/hp:case
        (HWPUNIT) when present, else as written (doubled in an older file)."""
        margin, halve = None, False
        for switch in shape.findall(f"{{{HP}}}switch"):
            margin = switch.find(f"{{{HP}}}case/{{{HH}}}margin")
            if margin is not None:
                break
        if margin is None:
            margin, halve = shape.find(f"{{{HH}}}margin"), self.doubled
        if margin is None:
            margin, halve = shape.find(f"{{{HP}}}switch/{{{HP}}}default/{{{HH}}}margin"), True
        return margin, halve

    def line_spacing(self, shape) -> tuple[str, int] | None:
        """The paragraph shape's hh:lineSpacing beside the margin read: (type, value), None when
        it names none (Hangul's 160%)."""
        margin, _ = self.shape_margin(shape)
        spacing = margin.getparent().find(f"{{{HH}}}lineSpacing") if margin is not None else None
        value = _integer(spacing.get("value")) if spacing is not None else None
        if value is None or value <= 0:
            return None
        return spacing.get("type", "PERCENT"), min(value, 1_000_000)

    def paragraph_format(self, ref: str | None) -> dict[str, str]:
        """The paragraph shape at the place *ref* names: its alignment, space before and after,
        line spacing and, where not zero, its left margin and first-line indent. Hangul's
        percent is of the character size and is written as a ratio, as is an at-least spacing
        over 바탕글's size; a fixed spacing is a length, and a between-lines one a length added
        to the size."""
        shape = self.para_shape(ref)
        if shape is None:
            return {"text-align": "left", "margin-top": "0pt", "padding-bottom": "0pt", "line-height": "1.6"}
        align = shape.find(f"{{{HH}}}align")
        css = {"text-align": _ALIGN.get(align.get("horizontal", "") if align is not None else "", "left")}
        margin, halve = self.shape_margin(shape)
        intent = self.margin(margin, "intent", halve)
        left = self.margin(margin, "left", halve)
        before = self.margin(margin, "prev", halve)
        after = self.margin(margin, "next", halve)
        # A negative indent (내어쓰기) keeps the first line at the margin and indents the rest.
        left += max(0, -intent)
        for name, value in (("margin-left", left), ("text-indent", intent), ("margin-top", before),
                            ("padding-bottom", after)):
            if value or name in ("margin-top", "padding-bottom"):
                css[name] = f"{_number(max(-_MAX_INDENT, min(_MAX_INDENT, value)) / 100)}pt"
        spacing = self.line_spacing(shape)
        kind, value = spacing if spacing is not None else ("PERCENT", 160)
        size = self.marks(self.default_char).size
        # An at-least spacing is a ratio of the size, so a larger run grows it as Hangul does.
        css["line-height"] = (_number(min(10.0, value / 100)) if kind == "PERCENT"
                              else f"{_number(size + value / 100)}pt" if kind == "BETWEEN_LINES"
                              else _number(min(10.0, max(0.01, value / 100 / max(size, 1)))) if kind == "AT_LEAST"
                              else f"{_number(value / 100)}pt")
        return css

    def outline(self, ref: str | None) -> bool:
        """Whether the paragraph shape at *ref* makes a heading (개요, hh:heading OUTLINE)."""
        shape = self.para_shape(ref)
        heading = shape.find(f"{{{HH}}}heading") if shape is not None else None
        return heading is not None and heading.get("type") == "OUTLINE"

    def paragraph_css(self, ref: str | None) -> dict[str, str]:
        """The paragraph's format where it differs from the document's defaults (its look)."""
        if ref in self.css_cache:
            return self.css_cache[ref]
        default = self.paragraph_format(self.default_para)
        # A place no shape holds has the defaults.
        css = {} if self.para_shape(ref) is None else {
            name: value for name, value in self.paragraph_format(ref).items()
            if name not in ("text-align", "margin-top", "padding-bottom", "line-height") or value != default[name]}
        self.css_cache[ref] = css
        return css

    def read_look(self) -> Look:
        """The document's defaults: 바탕글's character and paragraph shapes."""
        marks = self.marks(self.default_char)
        place = _place(self.default_char)
        shape = self.char_shapes[place] if place is not None and place < len(self.char_shapes) else None
        font = shape.find(f"{{{HH}}}fontRef") if shape is not None else None
        face = self.fonts.get(font.get("hangul") if font is not None else None, "")
        pitch, before, after = 1.6, 0, 0
        paragraph = self.para_shape(self.default_para)
        if paragraph is not None:
            margin, halve = self.shape_margin(paragraph)
            before, after = self.margin(margin, "prev", halve), self.margin(margin, "next", halve)
            spacing = self.line_spacing(paragraph)
            if spacing is not None:
                kind, value = spacing
                pitch = (value / 100 if kind == "PERCENT" else (marks.size + value / 100) / marks.size
                         if kind == "BETWEEN_LINES" else value / 100 / marks.size)
        align = self.paragraph_format(self.default_para)["text-align"]
        return Look(family(face or "바탕"), marks.size, round(min(10.0, max(0.01, pitch)), 2),
                    min(1584.0, max(0, before) / 100), min(1584.0, max(0, after) / 100), align)

    # Blocks.

    def skip(self, child) -> None:
        """A child of a block container that is no paragraph: counted for the report."""
        name = shown(_local(child) or "comment", 40)
        if name not in self.unknown_names and len(self.unknown_names) >= _NAMED_UNKNOWN:
            name = "other element"
        else:
            self.unknown_names.add(name)
        self.not_shown[name] += 1

    def blocks(self, container, path: tuple[int, ...], part: str) -> list[str]:
        out = []
        for index, child in enumerate(element_children(container)):
            if child.tag == P:
                out.extend(self.paragraph(child, (*path, index), part))
            else:
                self.skip(child)
        return out

    def table(self, table, path: tuple[int, ...], part: str) -> str:
        self.counts["table"] += 1
        rows = []
        for row_index, row in enumerate(element_children(table)):
            if row.tag != TR:
                if _local(row) == "caption":
                    self.not_shown["caption"] += 1
                continue
            cells = []
            for cell_index, cell in enumerate(element_children(row)):
                if cell.tag != TC:
                    self.skip(cell)
                    continue
                address = cell.find(f"{{{HP}}}cellAddr")
                column = _integer(address.get("colAddr")) if address is not None else None
                cells.append((10 ** 9 if column is None else column, cell_index, cell))
            cells.sort(key=lambda found: found[:2])
            tds = []
            for _, cell_index, cell in cells:
                self.counts["cell"] += 1
                at = (*path, row_index, cell_index)
                src = self.address(part, at)
                spans = cell.find(f"{{{HP}}}cellSpan")
                colspan = _span(spans.get("colSpan") if spans is not None else None)
                rowspan = _span(spans.get("rowSpan") if spans is not None else None)
                attributes = f' data-src="{html.escape(src, quote=True)}"'
                if colspan > 1:
                    attributes += f' colspan="{colspan}"'
                if rowspan > 1:
                    attributes += f' rowspan="{rowspan}"'
                if self.tables is not None:
                    attributes += self.tables.cell(table, cell)
                inner = [block for index, sub in enumerate(element_children(cell)) if sub.tag == SUBLIST
                         for block in self.blocks(sub, (*at, index), part)]
                tds.append(self.wrote(f"<td{attributes}>", src) + "\n".join(inner) + "</td>")
            src = self.address(part, (*path, row_index))
            rows.append(self.wrote(f'<tr data-src="{html.escape(src, quote=True)}">', src) + "".join(tds) + "</tr>")
        src = self.address(part, path)
        columns = self.tables.columns(table) if self.tables is not None else ""
        return self.wrote(f'<table data-src="{html.escape(src, quote=True)}"{columns}>', src) + "\n".join(rows) + "</table>"

    # Paragraphs.

    def paragraph(self, paragraph, path: tuple[int, ...], part: str) -> list[str]:
        """The paragraph's HTML, then each table it holds as a block of its own. A paragraph
        holding tables and nothing else shown is left out, the tables' addresses passing
        through it."""
        children = element_children(paragraph)
        src = self.address(part, path)
        tables: list[tuple] = []
        out: list[str] = []
        # Counted for every paragraph so the next numbers hold; shown in no paragraph locked whole.
        label = self.labels(paragraph)
        tracked = any(mark.tag in _TRACKED for run in children if run.tag == RUN
                      for t in element_children(run) if t.tag == T for mark in element_children(t))
        # A page or column break before the paragraph is its own attribute: an item at the
        # paragraph's address, first in it (a column break is a mark, as in a Word file).
        kind = ("page break" if paragraph.get("pageBreak") == "1"
                else "mark" if paragraph.get("columnBreak") == "1" else None)
        if tracked:
            self.counts["paragraph"] += 1
            span = self.locked(src, "tracked change", self.shown(paragraph, tables=False))
            inner = span[len('<span'):-len('</span>')]
            if kind is not None:
                cut = inner.index(">") + 1
                inner = inner[:cut] + self.locked(src, kind, []) + inner[cut:]
            out.append(self.wrote(f"<p{inner}</p>", src))
            tables = [(item, (*path, r_index, c_index)) for r_index, run in enumerate(children) if run.tag == RUN
                      for c_index, item in enumerate(element_children(run)) if item.tag == TBL]
        else:
            items, substance = self.items(children, path, part, tables)
            if kind is not None:
                items.insert(0, self.wrote(self.locked(src, kind, []), src))
                substance = True
            if substance or not tables:
                if label is not None:  # at most 256 characters, so built and then counted
                    items.insert(0, self.wrote(label_html(label), src))
                self.counts["paragraph"] += 1
                if tables:
                    self.locked_kinds["table"] += len(tables)
                css = self.paragraph_css(paragraph.get("paraPrIDRef"))
                if self.outline(paragraph.get("paraPrIDRef")):
                    self.headings.append(src)
                self.wrote(paragraph_html(src, css, ""), src)
                out.append(paragraph_html(src, css, "".join(items)))
        out.extend(self.table(table, at, part) for table, at in tables)
        return out

    def items(self, children: list, path: tuple[int, ...], part: str, tables: list) -> tuple[list[str], bool]:
        """The paragraph's spans and locked items, and whether it shows anything but tables."""
        # Each run child, flat, to pair each 누름틀's begin with its end: valid when the end is
        # the first after it naming it and only text lies between. One map and one count of
        # what is not text, so many begins cost no more than one.
        slots: list = []
        run_slots: dict[int, list[int]] = {}
        for index, child in enumerate(children):
            if child.tag == RUN:
                run_slots[index] = []
                for element in element_children(child):
                    run_slots[index].append(len(slots))
                    slots.append(element)
        impure = [0]
        ends: dict[str | None, list[int]] = {}
        for at, element in enumerate(slots):
            impure.append(impure[-1] + (0 if pure_t(element) else 1))
            end = ctrl_only(element, "fieldEnd")
            if end is not None:
                ends.setdefault(end.get("beginIDRef"), []).append(at)
        fields: dict[int, int] = {}
        consumed: set[int] = set()
        for at, element in enumerate(slots):
            begin = ctrl_only(element, "fieldBegin")
            if begin is None or begin.get("type") != "CLICK_HERE" or at in consumed:
                continue
            found = ends.get(begin.get("id"), [])
            k = bisect_right(found, at)
            if k < len(found) and impure[found[k]] - impure[at + 1] == 0:
                fields[at] = found[k]
                consumed.update(range(at + 1, found[k] + 1))
        plain = {index: all(plain_t(slots[at]) and at not in consumed for at in run_slots[index])
                 for index in run_slots}

        items: list[str] = []
        substance = False
        index = 0
        while index < len(children):
            child = children[index]
            if child.tag == RUN:
                own = run_slots[index]
                if own and all(at in consumed for at in own):
                    index += 1  # inside a 누름틀: its text is the field's value
                    continue
                if plain[index]:
                    last = index
                    while (last + 1 < len(children) and children[last + 1].tag == RUN and plain[last + 1]
                           and children[last + 1].get("charPrIDRef") == child.get("charPrIDRef")):
                        last += 1
                    text = "".join(t_text(t) for run in children[index:last + 1] for t in element_children(run))
                    src = self.address(part, (*path, index), last if last > index else None)
                    self.fits([text], src)
                    items.append(self.wrote(run_html(src, self.marks(child.get("charPrIDRef")), text_html(text),
                                                     self.look.size, self.letters(child)), src))
                    substance = substance or bool(text)
                    index = last + 1
                    continue
                html_text, shows = self.run_span(child, (*path, index), part, slots, own, fields, consumed, tables)
                items.append(html_text)
                substance = substance or shows
            elif child.tag != LINESEGS:
                src = self.address(part, (*path, index))
                items.append(self.wrote(self.locked(src, "mark", self.shown(child)), src))
                substance = True
            index += 1
        return items, substance

    def letters(self, run) -> str:
        """How close the run's letters stand (hwpx_tables.py), "" in an import edited as HTML."""
        if self.tables is None:
            return ""
        ref = run.get("charPrIDRef")
        place = _place(ref)
        return self.tables.char(ref, self.char_shapes[place] if place is not None and place < len(self.char_shapes) else None)

    def run_span(self, run, path: tuple[int, ...], part: str, slots: list, own: list[int], fields: dict[int, int],
                 consumed: set[int], tables: list) -> tuple[str, bool]:
        """A run holding controls: one span of its look, its text in place and each control a
        locked item, field or checkbox at its own address."""
        src = self.address(part, path)
        inner: list[str] = []
        pending: list[str] = []
        shows = False

        def flush() -> None:
            nonlocal shows
            text = "".join(pending)
            pending.clear()
            if text:
                self.fits([text], src)
                inner.append(self.wrote(text_html(text), src))
                shows = True

        def add(item_html: str, at_src: str) -> None:
            nonlocal shows
            flush()
            inner.append(self.wrote(item_html, at_src))
            shows = True

        for k, (at, element) in enumerate(zip(own, (slots[at] for at in own))):
            if at in consumed:
                continue
            here = (*path, k)
            here_src = self.address(part, here)
            if element.tag == T:
                for piece in _t_parts(element):
                    if isinstance(piece, str):
                        pending.append(piece)
                        continue
                    place, mark = piece
                    mark_src = self.address(part, (*here, place))
                    name = _local(mark)
                    parts = [_MARK_SHOWS[name]] if name in _MARK_SHOWS else self.shown(mark)
                    add(self.locked(mark_src, "mark", parts), mark_src)
            elif at in fields:
                begin = ctrl_only(element, "fieldBegin")
                value = "".join(t_text(slots[between]) for between in range(at + 1, fields[at]))
                if begin.get("editable") == "0":
                    # Not fillable in a protected form, as Word's content-locked control.
                    add(self.locked(here_src, "field", [value]), here_src)
                    continue
                direction = next((param for param in begin.iter(f"{{{HP}}}stringParam")
                                  if param.get("name") == "Direction"), None)
                placeholder = _clean(direction.text) if direction is not None else ""
                if begin.get("dirty") != "1" and value == placeholder:
                    value = ""  # the 안내문 Hancom shows in an empty field, not a value
                add(self.text_field(here_src, value, begin.get("name", ""), placeholder), here_src)
            elif element.tag == TBL:
                # Counted as a locked item only when the paragraph is written (paragraph()).
                flush()
                inner.append(self.wrote(locked_parts_html(here_src, "table", []), here_src))
                tables.append((element, here))
            elif element.tag == CTRL:
                if story_ctrl(element):
                    continue
                add(self.locked(here_src, self.ctrl_kind(element, part), self.ctrl_parts(element)), here_src)
            elif element.tag == f"{{{HP}}}checkBtn":
                add(self.checkbox(here_src, element.get("value") == "CHECKED",
                                  element.get("caption") or element.get("name") or "", element.get("caption") or ""),
                    here_src)
            elif element.tag == f"{{{HP}}}pic":
                parts = self.shown(element)
                if len(parts) == 1 and isinstance(parts[0], tuple):
                    file, width, height = parts[0]
                    add(picture_html(here_src, file, width, height), here_src)
                else:
                    add(self.locked(here_src, "picture", parts), here_src)
            else:
                name = _local(element)
                if name in _DRAWINGS:
                    kind = "text box" if next(element.iter(f"{{{HP}}}drawText"), None) is not None else "drawing"
                else:
                    kind = _RUN_KINDS.get(name, "mark")
                add(self.locked(here_src, kind, self.shown(element)), here_src)
        flush()
        marks = self.marks(run.get("charPrIDRef"))
        more = self.letters(run)
        self.wrote(run_html(src, marks, "", self.look.size, more), src)
        return run_html(src, marks, "".join(inner), self.look.size, more), shows

    # Items.

    def ctrl_kind(self, ctrl, part: str) -> str:
        """A control's kind, from its first child: a memo's begin and end are comments."""
        kids = element_children(ctrl)
        first = kids[0] if kids else None
        name = _local(first) if first is not None else ""
        if name == "fieldBegin" and first.get("type") == "MEMO" or name == "fieldEnd" and self.begin_types.get(
                (part, first.get("beginIDRef"))) == "MEMO":
            return "comment"
        if self.tables is not None and name == "autoNum" and first.get("numType") == "PAGE":
            return "page number"
        return _CTRL_KINDS.get(name, "mark")

    def ctrl_parts(self, ctrl) -> list:
        """What a control shows: a 누름틀 the export cannot fill shows its name before the rest."""
        kids = element_children(ctrl)
        first = kids[0] if kids else None
        named = [] if first is None or first.tag != f"{{{HP}}}fieldBegin" or first.get("type") != "CLICK_HERE" else [
            _clean(first.get("name", ""))]
        return named + self.shown(ctrl)

    def locked(self, src: str, kind: str, parts: list) -> str:
        self.fits([part for part in parts if isinstance(part, str)], src)
        self.locked_kinds[kind] += 1
        return locked_parts_html(src, kind, parts)

    def text_field(self, src: str, value: str, name: str, placeholder: str) -> str:
        name, placeholder = ATTRIBUTE_CONTROL.sub(" ", name), ATTRIBUTE_CONTROL.sub(" ", placeholder)
        self.fits_bytes(field_bytes(src, value, name, placeholder), src)
        return field_html(src, value, name, placeholder)

    def checkbox(self, src: str, checked: bool, name: str, caption: str = "") -> str:
        name, caption = ATTRIBUTE_CONTROL.sub(" ", name), ATTRIBUTE_CONTROL.sub(" ", caption)
        self.fits_bytes(checkbox_bytes(src, checked, name, caption), src)
        return checkbox_html(src, checked, name, caption)

    def shown(self, element, tables: bool = True) -> list:
        """What a locked item shows, in order: its text as a span shows it (a fixed-width space
        as U+3000, a hyphen as U+00AD), a note's number, an automatic number, an equation's
        script, a button's caption and each picture as (file, width, height) or its label, a
        line break between its paragraphs. Without *tables*, a table in it is left to its block."""
        out: list = []
        paragraphs = [0]

        def visit(child) -> None:
            name = _local(child)
            if name in _UNSHOWN or not tables and child.tag == TBL:
                return
            if child.tag == T:
                for piece in _t_parts(child):
                    out.append(piece if isinstance(piece, str) else _MARK_SHOWS.get(_local(piece[1]), ""))
            elif child.tag == P:
                paragraphs[0] += 1
                if paragraphs[0] > 1:
                    out.append("\n")
                walk(child)
            elif name == "fieldBegin":
                if child.get("type") == "MEMO":
                    walk(child)  # a memo's text is its own hp:subList
            elif name in ("footNote", "endNote"):
                out.append(self.note_numbers.get(child, ""))
            elif name == "autoNum":
                out.append(_clean(child.get("num", "")))
            elif name == "script":
                out.append(_clean(child.text))
            elif name == "pic":
                out.append(self.picture(child))
                for caption in child.findall(f"{{{HP}}}caption"):
                    walk(caption)
            elif name in ("btn", "radioBtn", "checkBtn"):
                out.append(_clean(child.get("caption", "")))
            else:
                if name == "textart":
                    out.append(_clean(child.get("text", "")))
                walk(child)

        def walk(parent) -> None:
            for child in element_children(parent):
                visit(child)

        visit(element)
        return [value for value in out if value != ""]

    def picture(self, picture) -> tuple[str, float, float] | str:
        """A picture as (file, width, height) when the page can show it, else its label. The size
        is its hp:curSz, or where that is missing or 0 (python-hwpx's .hwp conversion writes 0)
        its hp:sz, then its hp:orgSz."""
        width = height = 0.0
        for tag in ("curSz", "sz", "orgSz"):
            size = picture.find(f"{{{HP}}}{tag}")
            if size is not None:
                width = max(0, min(10 ** 9, _integer(size.get("width")) or 0)) / 100
                height = max(0, min(10 ** 9, _integer(size.get("height")) or 0)) / 100
                if width and height:
                    break
        image = next(picture.iter(f"{{{HC}}}img"), None)
        ref = image.get("binaryItemIDRef") if image is not None else None
        item = self.manifest.get(ref) if ref is not None else None
        name = self.parts.get(ref) if item is not None else None
        if item is None:
            file, label = None, "missing"
        elif name is None:
            file, label = None, "linked" if item[1] == "0" else "missing"
        else:
            if name not in self.pictures:
                data = self.package.read(name)
                file, found = picture_file(data)
                if file is not None:
                    self.media[file] = data
                self.pictures[name] = (file, found)
            file, label = self.pictures[name]
        if file is None:
            return f"picture ({label})"
        self.counts["picture"] += 1
        return f"{self.media_dir}/{file}", width, height

    # The report.

    def report(self) -> list[str]:
        counts = [_plural(self.counts["paragraph"], "paragraph")]
        if self.counts["table"]:
            counts.append(f"{_plural(self.counts['table'], 'table')} of {_plural(self.counts['cell'], 'cell')}")
        if self.counts["picture"]:
            counts.append(_plural(self.counts["picture"], "picture"))
        line = ", ".join(counts)
        if self.locked_kinds:
            line += "; locked: " + ", ".join(_plural(count, kind) for kind, count in self.locked_kinds.items())
        lines = [line]
        if self.not_shown:
            lines.append("kept as received and not shown: "
                         + ", ".join(_plural(count, kind) for kind, count in self.not_shown.items()))
        return lines
