"""A received Word file read into the imported-HTML vocabulary of markup.py.

Each paragraph, table, row and cell is written with its address in the received XML, each run
or group of equal-looking runs (Word splits a sentence by editing session) as a span showing
its look, a content control or legacy form field the export can fill as a fill-in field or a
checkbox, and everything the export cannot write from the HTML (bookmarks, comments, other
fields, notes, tracked changes, drawings, equations, and a run Word hides, which shows nothing)
as a locked item in its place. The walk follows element children and threads each one's path,
so an address is where the element is, and a paragraph inside a text box or a cell continuing a
vertical merge is never shown as a block.

Nothing outside the zip is read: a picture's bytes come from the package, its file name is its
hash and its format is sniffed from the bytes; a linked picture is only named. Every cost is
bounded by the received file's tags: relationships, style chains and pictures are resolved once,
and the HTML is refused past importing.MAX_HTML_BYTES as it is written.
"""
from __future__ import annotations

import html
import json
import re
from collections import Counter
from dataclasses import replace

from html_mcp_web.received.address import Address, element_children, format_address
from html_mcp_web.received.importing import (
    ATTRIBUTE_CONTROL, HtmlBudget, Imported, checkbox_bytes, family, field_bytes, picture_file)
from html_mcp_web.received.labels import docx_labels
from html_mcp_web.received.markup import (
    Marks, checkbox_html, field_html, label_html, locked_parts_html, paragraph_html, picture_html, run_html,
    text_html)
from html_mcp_web.received.package import Package, ReceivedFileError, shown
from html_mcp_web.template_content import Look

#: Hangul, kana and CJK ideographs.
_EAST_ASIAN = re.compile("[ᄀ-ᇿ\u3040-\u30ff㄰-㆏\u3400-\u4dbf\u4e00-\u9fff가-힣\uf900-\ufaff]")
_TAG = re.compile(r"<[^>]*>")

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
CHART = "http://schemas.openxmlformats.org/drawingml/2006/chart"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
W15 = "http://schemas.microsoft.com/office/word/2012/wordml"

#: Run children a plain run may hold (w:br only without a type or as textWrapping).
_PLAIN = {f"{{{W}}}{name}" for name in ("rPr", "t", "tab", "br", "cr", "lastRenderedPageBreak")}
#: Paragraph children that are empty locked items, by kind.
_MARKERS = {"bookmarkStart": "bookmark", "bookmarkEnd": "bookmark", "commentRangeStart": "comment",
            "commentRangeEnd": "comment", "proofErr": "mark", "permStart": "mark", "permEnd": "mark"}
#: Paragraph children that are locked items showing their text, by kind.
_SHOWING = {"hyperlink": "link", "fldSimple": "field", "ins": "tracked insertion", "del": "tracked deletion",
            "moveFrom": "tracked deletion", "moveTo": "tracked insertion", "smartTag": "mark", "customXml": "mark"}
#: Block-level elements that hold no block and are kept as received without being shown.
_NOT_BLOCKS = {f"{{{W}}}{name}" for name in (
    "bookmarkStart", "bookmarkEnd", "commentRangeStart", "commentRangeEnd", "proofErr", "permStart", "permEnd",
    "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd", "customXmlInsRangeStart",
    "customXmlInsRangeEnd", "customXmlDelRangeStart", "customXmlDelRangeEnd", "customXmlMoveFromRangeStart",
    "customXmlMoveFromRangeEnd", "customXmlMoveToRangeStart", "customXmlMoveToRangeEnd")}
#: Children of a block container that are its own settings.
_SETTINGS = {f"{{{W}}}{name}" for name in ("sectPr", "tcPr", "sdtPr", "sdtEndPr", "tblPr", "tblGrid", "trPr",
                                            "tblPrEx")}
#: Distinct names of unknown block elements the report names; the rest are "other element".
_NAMED_UNKNOWN = 8
_ALIGN = {"center": "center", "right": "right", "end": "right", "both": "justify", "distribute": "justify"}
#: Word's page when a section names none: Letter, one-inch margins, half-inch header and footer.
_PAGE_DEFAULTS = {"w": 12240, "h": 15840, "top": 1440, "right": 1440, "bottom": 1440, "left": 1440,
                  "header": 720, "footer": 720}
_MAX_TWIPS = 31680  # 22 inches, Word's largest page side
_MAX_SPAN = 9999
#: A content control's w:sdtPr children that are its settings, not its kind; any other child is
#: a kind of control the export cannot fill, and the control is locked.
_CONTROL_SETTINGS = {f"{{{W}}}{name}" for name in (
    "rPr", "alias", "tag", "id", "lock", "placeholder", "temporary", "showingPlcHdr", "label", "tabIndex")} | {
    f"{{{W15}}}{name}" for name in ("color", "appearance", "webExtensionLinked", "webExtensionCreated")}
#: A data-bound control: Word refills it from its custom XML part when the file opens, so what
#: the export writes into its content would be lost.
_BINDINGS = (f"{{{W}}}dataBinding", f"{{{W15}}}dataBinding")
#: w:lock values that keep the owner from editing a control's content.
_CONTENT_LOCKS = ("contentLocked", "sdtContentLocked")
#: FORMTEXT types whose result Word computes.
_COMPUTED = ("calculated", "currentDate", "currentTime")
#: Kinds of content control that are fill-in fields; w:richText is the kind a control with no
#: kind element has, written out.
_TEXT_CONTROLS = {f"{{{W}}}{name}" for name in ("text", "date", "comboBox", "dropDownList", "richText")}
#: What a fill-in control's content or a form field's result may hold besides plain runs: the
#: export replaces them with one run, and a spelling mark is the only thing that may go.
_FIELD_EXTRAS = {f"{{{W}}}proofErr"}
def import_docx(package: Package, title: str, media_dir: str = "media") -> Imported:
    """The received Word file *package* as imported HTML. *title* is the document's, written
    around the body by the caller; a picture's src is *media_dir*/<file name>, the path the
    page reads it from."""
    return _Importer(package, media_dir).run()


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


def _number(value: float) -> str:
    return format(round(value, 2), "g")


def _pt(twips: int) -> str:
    return f"{_number(max(-_MAX_TWIPS, min(_MAX_TWIPS, twips)) / 20)}pt"


def _on(element) -> bool:
    """A toggle property: on unless its w:val is 0, false or off."""
    return element.get(f"{{{W}}}val", "true").strip().lower() not in ("0", "false", "off")


def _plural(count: int, word: str) -> str:
    if count == 1:
        return f"1 {word}"
    return f"{count} {word}es" if word.endswith(("x", "s", "ch")) else f"{count} {word}s"


class Styles:
    """The styles part: docDefaults and the style chains, for the marks and paragraph format a
    run or paragraph shows. Each style's chain is resolved once, per paragraph style (and run
    style) id."""

    def __init__(self, root) -> None:
        self.styles: dict[tuple[str, str], object] = {}
        self.default_paragraph: str | None = None
        self.run_defaults = None
        self.paragraph_defaults = None
        self.values: dict[tuple[str | None, bytes], dict] = {}
        self.run_bases: dict[tuple[str | None, str | None], dict] = {}
        self.singles: dict[str | None, float] = {}
        self.outlines: dict[str | None, int | None] = {}
        self.paragraph_bases: dict[str | None, tuple] = {}
        # The default face's single line as a ratio of its size; look() reads the face.
        self.single = 1.15
        if root is None:
            return
        defaults = root.find(f"{{{W}}}docDefaults")
        if defaults is not None:
            self.run_defaults = defaults.find(f"{{{W}}}rPrDefault/{{{W}}}rPr")
            self.paragraph_defaults = defaults.find(f"{{{W}}}pPrDefault/{{{W}}}pPr")
        for style in root.iter(f"{{{W}}}style"):
            kind, style_id = style.get(f"{{{W}}}type", "paragraph"), style.get(f"{{{W}}}styleId")
            if style_id is None:
                continue
            self.styles.setdefault((kind, style_id), style)
            if kind == "paragraph" and _on_default(style) and self.default_paragraph is None:
                self.default_paragraph = style_id

    def chain(self, kind: str, style_id: str | None) -> list:
        """The style and those it is based on, the root first; a cycle stops where it repeats.
        Walked once per style: run_marks and paragraph_css keep what it resolves to."""
        found, seen, at = [], set(), style_id
        while at is not None and at not in seen and len(found) < 64:
            seen.add(at)
            style = self.styles.get((kind, at))
            if style is None:
                break
            found.append(style)
            based = style.find(f"{{{W}}}basedOn")
            at = based.get(f"{{{W}}}val") if based is not None else None
        return list(reversed(found))

    def paragraph_style_id(self, paragraph) -> str | None:
        style = paragraph.find(f"{{{W}}}pPr/{{{W}}}pStyle")
        return style.get(f"{{{W}}}val") if style is not None else self.default_paragraph

    def run_values(self, paragraph_style: str | None, run, key: bytes) -> dict:
        """What a run (or a paragraph's mark, given its w:pPr) of *paragraph_style* shows: its
        style chains, then its own w:rPr, whose canonical bytes are *key*."""
        if (paragraph_style, key) in self.values:
            return self.values[paragraph_style, key]
        own = run.find(f"{{{W}}}rPr")
        run_style = own.find(f"{{{W}}}rStyle") if own is not None else None
        character = run_style.get(f"{{{W}}}val") if run_style is not None else None
        values = dict(self.run_base(paragraph_style, character))
        if own is not None:
            _apply_run(own, values)
        self.values[paragraph_style, key] = values
        return values

    def run_marks(self, paragraph_style: str | None, run, key: bytes) -> Marks:
        return marks_of(self.run_values(paragraph_style, run, key))

    def outline(self, paragraph, style_id: str | None) -> bool:
        """Whether the paragraph is a heading: an outline level 0 to 8 (w:outlineLvl), its own
        or its style chain's, the last that sets one winning."""
        if style_id not in self.outlines:
            self.outlines[style_id] = _outline_level([style.find(f"{{{W}}}pPr")
                                                      for style in self.chain("paragraph", style_id)], None)
        level = _outline_level([paragraph.find(f"{{{W}}}pPr")], self.outlines[style_id])
        return level is not None and 0 <= level <= 8

    def mark_hidden(self, paragraph) -> bool:
        """Whether Word hides the paragraph's mark (its w:pPr/w:rPr or its style), joining the
        next paragraph to it; the import and the export ask this one question."""
        holder = paragraph.find(f"{{{W}}}pPr")
        holder = paragraph if holder is None else holder
        return self.hidden(self.paragraph_style_id(paragraph), holder, rpr_key(holder))

    def hidden(self, paragraph_style: str | None, run, key: bytes) -> bool:
        """Whether Word hides the run (w:vanish or w:specVanish)."""
        values = self.run_values(paragraph_style, run, key)
        return values["vanish"] or values["specVanish"]

    def run_base(self, paragraph_style: str | None, character: str | None) -> dict:
        """The marks a run of *character* style in a paragraph of *paragraph_style* has before its
        own properties."""
        if (paragraph_style, character) not in self.run_bases:
            values = dict(_RUN_VALUES)
            levels = [[self.run_defaults], [style.find(f"{{{W}}}rPr")
                                            for style in self.chain("paragraph", paragraph_style)]]
            if character is not None:
                levels.append([style.find(f"{{{W}}}rPr") for style in self.chain("character", character)])
            # A toggle property (ECMA-376 17.7.3) set on at two levels (defaults, the paragraph
            # style, the character style) toggles back off; within one level's chain the last
            # setting wins, as every other property does across all of them.
            toggles = dict.fromkeys(_TOGGLES, False)
            for level in levels:
                own = dict.fromkeys(_TOGGLES, False)
                for layer in level:
                    if layer is not None:
                        scratch = {**values, **own}
                        _apply_run(layer, scratch)
                        own = {name: scratch[name] for name in _TOGGLES}
                        values.update({name: value for name, value in scratch.items() if name not in _TOGGLES})
                toggles = {name: toggles[name] != own[name] for name in _TOGGLES}
            values.update(toggles)
            self.run_bases[paragraph_style, character] = values
        return self.run_bases[paragraph_style, character]

    def paragraph_base(self, style_id: str | None) -> tuple:
        """(align, left, indent, before, after, line, rule) of a paragraph of *style_id* before
        its own properties: docDefaults, then the style's chain."""
        if style_id not in self.paragraph_bases:
            state = ("left", 0, 0, 0, 0, 240, "auto")
            for layer in [self.paragraph_defaults] + [style.find(f"{{{W}}}pPr")
                                                      for style in self.chain("paragraph", style_id)]:
                state = _apply_paragraph(layer, state)
            self.paragraph_bases[style_id] = state
        return self.paragraph_bases[style_id]

    def faces(self, style_id: str | None = None) -> tuple[str, str | None]:
        """A paragraph style's Latin face and its named East Asian face, if any (the default
        paragraph's when *style_id* is None): the last w:rFonts of docDefaults and the style's
        chain. Office's theme faces (Calibri, Aptos) read as "theme sans"; no face is Word's
        Times New Roman."""
        latin, east = "Times New Roman", None
        chain = self.chain("paragraph", self.default_paragraph if style_id is None else style_id)
        for layer in [self.run_defaults] + [style.find(f"{{{W}}}rPr") for style in chain]:
            rfonts = layer.find(f"{{{W}}}rFonts") if layer is not None else None
            if rfonts is None:
                continue
            named = rfonts.get(f"{{{W}}}ascii") or rfonts.get(f"{{{W}}}hAnsi")
            if named:
                latin = named
            elif rfonts.get(f"{{{W}}}asciiTheme") or rfonts.get(f"{{{W}}}hAnsiTheme"):
                latin = "theme sans"
            east = rfonts.get(f"{{{W}}}eastAsia") or east
        return latin, east

    def single_line(self, style_id: str | None) -> float:
        """The single line of a paragraph style's own face."""
        if style_id not in self.singles:
            self.singles[style_id] = _single_line(self.faces(style_id)[0])
        return self.singles[style_id]

    def line_height(self, line: int, rule: str, size: float, single: float | None = None) -> float:
        """A line as a ratio of the size: Word's auto line is a multiple of the face's own single
        line (*single*, the default face's when None); an exact or at-least line a length over
        the size."""
        return line / 240 * (self.single if single is None else single) if rule == "auto" else line / 20 / size

    def paragraph_css(self, paragraph, style_id: str | None) -> dict[str, str]:
        """The paragraph's format where it differs from the document's defaults (its look)."""
        align, left, indent, before, after, line, rule = _apply_paragraph(paragraph.find(f"{{{W}}}pPr"),
                                                                          self.paragraph_base(style_id))
        default_align, _, _, default_before, default_after, *default_line = self.paragraph_base(self.default_paragraph)
        css = {}
        if align != default_align:
            css["text-align"] = align
        if left:
            css["margin-left"] = _pt(left)
        if indent:
            css["text-indent"] = _pt(indent)
        if before != default_before:
            css["margin-top"] = _pt(before)
        if after != default_after:
            css["padding-bottom"] = _pt(after)
        # An auto line is drawn on the paragraph's own face, which may not be the default's.
        if [line, rule] != default_line or (rule == "auto" and self.single_line(style_id) != self.single):
            # An at-least line is a ratio of the paragraph's size, so a larger run grows it as Word does.
            css["line-height"] = (_pt(line) if rule == "exact" else _number(min(10.0, max(0.01, self.line_height(
                line, rule, max(1.0, self.run_base(style_id, None)["size"]), self.single_line(style_id))))))
        return css

    def look(self) -> Look:
        """The document's defaults: docDefaults, then the default paragraph style's chain."""
        latin, east = self.faces()
        # The Latin face sets the single line; a named East Asian face (바탕 in a Korean file),
        # the face most of such a page is set in, decides the family.
        self.single = _single_line(latin)
        size = self.run_base(self.default_paragraph, None)["size"]
        align, _, _, before, after, line, rule = self.paragraph_base(self.default_paragraph)
        return Look(family(east or latin), size, round(min(10.0, max(0.01, self.line_height(line, rule, size))), 2),
                    min(1584.0, max(0, before) / 20), min(1584.0, max(0, after) / 20), align)


def _outline_level(layers: list, level: int | None) -> int | None:
    """The outline level the last of *layers* (w:pPr) to set one gives, else *level*."""
    for layer in layers:
        found = layer.find(f"{{{W}}}outlineLvl") if layer is not None else None
        if found is not None:
            level = _integer(found.get(f"{{{W}}}val"))
    return level


def _single_line(face: str) -> float:
    """A face's own single line as a ratio of its size, ascent, descent and gap: Calibri's
    (and Office's theme sans, Calibri before 2023) 1.22, Cambria's 1.17, Times New Roman's,
    Arial's and any other's 1.15."""
    name = face.lower()
    return 1.22 if "calibri" in name or name == "theme sans" else 1.17 if "cambria" in name else 1.15


def _apply_paragraph(layer, state: tuple) -> tuple:
    """(align, left, indent, before, after, line, rule) with the w:jc, w:ind and w:spacing of
    *layer* set."""
    if layer is None:
        return state
    align, left, indent, before, after, line, rule = state
    jc = layer.find(f"{{{W}}}jc")
    if jc is not None:
        align = _ALIGN.get(jc.get(f"{{{W}}}val", ""), "left")
    ind = layer.find(f"{{{W}}}ind")
    if ind is not None:
        value = _integer(ind.get(f"{{{W}}}left", ind.get(f"{{{W}}}start")))
        left = value if value is not None else left
        first, hanging = _integer(ind.get(f"{{{W}}}firstLine")), _integer(ind.get(f"{{{W}}}hanging"))
        if hanging is not None:
            indent = -hanging
        elif first is not None:
            indent = first
    spacing = layer.find(f"{{{W}}}spacing")
    if spacing is not None:
        before = _value(spacing, "before", before)
        after = _value(spacing, "after", after)
        line = _value(spacing, "line", line) or line
        if spacing.get(f"{{{W}}}lineRule") in ("auto", "exact", "atLeast"):
            rule = spacing.get(f"{{{W}}}lineRule")
    return align, left, indent, before, after, line, rule


def _value(element, name: str, value: int) -> int:
    """The w:*name* attribute of *element* as an integer within Word's 22 inches, else *value*."""
    found = _integer(element.get(f"{{{W}}}{name}"))
    return value if found is None else max(-_MAX_TWIPS, min(_MAX_TWIPS, found))


def _on_default(style) -> bool:
    return style.get(f"{{{W}}}default", "0").strip().lower() in ("1", "true", "on")


#: What a run shows before any layer: Marks' fields, and the toggles and grounds marks_of reads.
_RUN_VALUES = {"bold": False, "italic": False, "underline": False, "color": "000000", "size": 10.0, "script": None,
               "strike": False, "dstrike": False, "highlight": None, "shading": None, "vanish": False,
               "specVanish": False}
#: Toggle properties, which style levels toggle rather than set.
_TOGGLES = ("bold", "italic", "strike", "dstrike", "vanish", "specVanish")
#: Word's highlight colours (ST_HighlightColor) as RRGGBB.
HIGHLIGHTS = {"black": "000000", "blue": "0000FF", "cyan": "00FFFF", "green": "00FF00", "magenta": "FF00FF",
              "red": "FF0000", "yellow": "FFFF00", "white": "FFFFFF", "darkBlue": "000080", "darkCyan": "008080",
              "darkGreen": "008000", "darkMagenta": "800080", "darkRed": "800000", "darkYellow": "808000",
              "darkGray": "808080", "lightGray": "C0C0C0"}


def marks_of(values: dict) -> Marks:
    """The marks a run of resolved *values* shows: struck by either strike, its ground the
    highlight, else the shading."""
    return Marks(bold=values["bold"], italic=values["italic"], underline=values["underline"], color=values["color"],
                 size=values["size"], script=values["script"], strike=values["strike"] or values["dstrike"],
                 highlight=values["highlight"] or values["shading"])


def _hex(value: str | None) -> str | None:
    if value is not None and len(value) == 6 and all(c in "0123456789abcdefABCDEF" for c in value):
        return value.upper()
    return None


def _shading(shd, pattern: str) -> str | None:
    """The ground a w:shd draws: a clear pattern its fill, a solid one its pattern colour, a
    pctN pattern the pattern colour (auto is black) blended over the fill (auto is white) at N
    percent, any other pattern its fill; nil is none."""
    fill, color = _hex(shd.get(f"{{{W}}}fill")), _hex(shd.get(f"{{{W}}}color"))
    if pattern == "nil":
        return None
    if pattern == "solid":
        return color
    percent = _integer(pattern[3:]) if pattern.startswith("pct") else None
    if percent is None or not 0 < percent < 100:
        return fill
    over, under = color or "000000", fill or "FFFFFF"
    channels = [(int(under[at:at + 2], 16), int(over[at:at + 2], 16)) for at in (0, 2, 4)]
    return "".join(f"{round((low * (100 - percent) + high * percent) / 100):02X}" for low, high in channels)


def _apply_run(rpr, values: dict) -> None:
    for child in element_children(rpr):
        name = _local(child) if child.tag.startswith(f"{{{W}}}") else ""
        value = child.get(f"{{{W}}}val")
        if name == "b":
            values["bold"] = _on(child)
        elif name == "i":
            values["italic"] = _on(child)
        elif name in ("strike", "dstrike", "vanish", "specVanish"):
            values[name] = _on(child)
        elif name == "highlight":
            values["highlight"] = HIGHLIGHTS.get((value or "").strip())
        elif name == "shd":
            values["shading"] = _shading(child, (value or "").strip())
        elif name == "u":
            values["underline"] = (value or "single").strip().lower() != "none"
        elif name == "color" and value is not None:
            if value.strip().lower() == "auto":
                values["color"] = "000000"
            elif len(value) == 6 and all(c in "0123456789abcdefABCDEF" for c in value):
                values["color"] = value.upper()
        elif name == "sz":
            half_points = _integer(value)
            if half_points is not None:
                values["size"] = max(1, min(3276, half_points)) / 2
        elif name == "vertAlign":
            values["script"] = {"superscript": "super", "subscript": "sub"}.get(value or "")


def rpr_key(run) -> bytes:
    from lxml import etree

    rpr = run.find(f"{{{W}}}rPr")
    return b"" if rpr is None else etree.tostring(rpr, method="c14n", exclusive=True)


def _plain_child(child) -> bool:
    return child.tag in _PLAIN and not (child.tag == f"{{{W}}}br"
                                        and child.get(f"{{{W}}}type") not in (None, "textWrapping"))


def _plain(run) -> bool:
    return all(_plain_child(child) for child in element_children(run))


def prompting_or_bound(sdt) -> bool:
    """Whether a content control is data-bound or showing its placeholder."""
    properties = sdt.find(f"{{{W}}}sdtPr")
    if properties is None:
        return False
    showing = properties.find(f"{{{W}}}showingPlcHdr")
    return any(properties.find(tag) is not None for tag in _BINDINGS) or showing is not None and _on(showing)


def field_char(run, kind: str):
    """The w:fldChar of *kind* when *run* is a run holding it and nothing else but w:rPr."""
    if run.tag != f"{{{W}}}r":
        return None
    own = [child for child in element_children(run) if child.tag != f"{{{W}}}rPr"]
    if len(own) == 1 and own[0].tag == f"{{{W}}}fldChar" and own[0].get(f"{{{W}}}fldCharType") == kind:
        return own[0]
    return None


def _instruction(run) -> bool:
    """A run holding a field's instruction text and nothing else but w:rPr."""
    own = [child for child in element_children(run) if child.tag != f"{{{W}}}rPr"] if run.tag == f"{{{W}}}r" else []
    return bool(own) and all(child.tag == f"{{{W}}}instrText" for child in own)


def _run_text(run) -> str:
    """A plain run's text as the page shows it: a line feed or carriage return inside w:t is a
    space (the writers turn other C0 characters into one), w:tab a tab, w:br and w:cr a break."""
    out = []
    for child in element_children(run):
        name = _local(child)
        if name == "t":
            out.append((child.text or "").replace("\r", " ").replace("\n", " "))
        elif name == "tab":
            out.append("\t")
        elif name in ("br", "cr"):
            out.append("\n")
    return "".join(out)


#: What a locked item never shows: a text box's VML twin, field instructions, properties.
_UNSHOWN = {f"{{{MC}}}Fallback", f"{{{W}}}instrText", f"{{{W}}}delInstrText", f"{{{W}}}rPr", f"{{{W}}}pPr",
            f"{{{W}}}sectPr", f"{{{W}}}tblPr", f"{{{W}}}tcPr", f"{{{W}}}trPr"}


def _symbol(sym) -> str:
    """A w:sym's character when it is a character of its own, not one in a symbol font's private
    use area (U+E000 to U+F8FF), which only that font draws."""
    try:
        code = int(sym.get(f"{{{W}}}char", ""), 16)
    except ValueError:
        return ""
    if code < 0x20 or 0xD800 <= code <= 0xF8FF or code > 0x10FFFF:
        return ""
    return chr(code)


def _paragraph_next(children: list, index: int) -> bool:
    """Whether the next block after children[index] is a paragraph (looking into content
    controls and custom XML), which a hidden mark joins to it."""
    for child in children[index + 1:]:
        if child.tag == f"{{{W}}}p":
            return True
        if child.tag in (f"{{{W}}}sdt", f"{{{W}}}customXml"):
            inner = child.find(f"{{{W}}}sdtContent") if child.tag == f"{{{W}}}sdt" else child
            return inner is not None and _paragraph_next(element_children(inner), -1)
        if child.tag in _NOT_BLOCKS or child.tag in _SETTINGS:
            continue
        return False
    return False


def _drawing_kind(drawing) -> str:
    if drawing.find(f"{{{WP}}}inline") is not None and next(drawing.iter(f"{{{PIC}}}pic"), None) is not None:
        return "picture"
    if next(drawing.iter(f"{{{WPS}}}txbx"), None) is not None:
        return "text box"
    if next(drawing.iter(f"{{{CHART}}}chart"), None) is not None:
        return "chart"
    return "drawing"


def _run_kind(run) -> str:
    """The kind of a run that is not plain, from its first child a plain run would not hold."""
    for child in element_children(run):
        if _plain_child(child):
            continue
        name = _local(child) if child.tag.startswith(f"{{{W}}}") else ""
        if child.tag == f"{{{MC}}}AlternateContent":
            choice = child.find(f"{{{MC}}}Choice")
            inner = element_children(choice)[0] if choice is not None and element_children(choice) else None
            if inner is not None and inner.tag == f"{{{W}}}drawing":
                return _drawing_kind(inner)
            return "drawing" if inner is not None and inner.tag == f"{{{W}}}pict" else "mark"
        if name == "br":
            return "page break" if child.get(f"{{{W}}}type") == "page" else "mark"
        if name == "drawing":
            return _drawing_kind(child)
        return {"pict": "drawing", "object": "OLE object", "footnoteReference": "footnote",
                "endnoteReference": "endnote", "commentReference": "comment"}.get(name, "mark")
    return "mark"


class _Importer(HtmlBudget):
    def __init__(self, package: Package, media_dir: str) -> None:
        self.package = package
        self.main = package.main
        self.media_dir = media_dir.rstrip("/")
        self.media: dict[str, bytes] = {}
        # Each picture's (file name, or None when not shown, and format) by its part in the zip.
        self.pictures: dict[str, tuple[str | None, str]] = {}
        self.relationship_cache: dict[str, dict[str, tuple[str, str, bool]]] = {}
        self.counts: Counter[str] = Counter()
        self.locked_kinds: Counter[str] = Counter()
        self.not_shown: Counter[str] = Counter()
        self.notes = {"footnote": 0, "endnote": 0}
        self.unknown_names: set[str] = set()
        # A complex field open across runs: its nesting depth, the begin fldChar of each level
        # and whether its outermost result has begun. A begin no end matches in its story is in
        # unclosed: it begins nothing (the elements are held, so lxml keeps their proxies).
        self.depth = 0
        self.open: list = []
        self.separated = False
        self.unclosed: set = set()
        # The style of the paragraph being read, for the runs it hides, and whether the last
        # paragraph's mark is hidden, which joins the next paragraph to it.
        self.paragraph_style: str | None = None
        self.headings: list[str] = []
        self.joining = False
        styles = None
        for kind, target, external in self.relationships(self.main).values():
            if kind.endswith("/styles") and not external and target in package.names:
                styles = package.xml(target)
                break
        self.styles = Styles(styles)
        self.look = self.styles.look()
        self.faces = self.styles.faces()
        self.labels = docx_labels(package)

    def relationships(self, part: str) -> dict[str, tuple[str, str, bool]]:
        if part not in self.relationship_cache:
            self.relationship_cache[part] = self.package.relationships(part)
        return self.relationship_cache[part]

    def address(self, part: str, path: tuple[int, ...], last: int | None = None) -> str:
        return format_address(Address(part, path, last), self.main)

    def run(self) -> Imported:
        document = self.package.xml(self.main)
        bodies = [(index, child) for index, child in enumerate(element_children(document))
                  if child.tag == f"{{{W}}}body"]
        if not bodies:
            raise ReceivedFileError(
                f"{shown(self.main)} holds no w:body of WordprocessingML; save the file in Word as a Word Document "
                "(.docx), not Strict Open XML")
        if len(bodies) > 1:
            raise ReceivedFileError(f"{shown(self.main)} holds a second w:body; a Word document has one")
        body_at, body = bodies[0]
        section = self.first_section(body)
        body_html = self.story(body, (body_at,), self.main)
        stories = {"header": None, "footer": None}
        shown_parts: set[str] = set()
        for name in ("header", "footer"):
            part = self.story_part(section, name)
            if part is not None:
                shown_parts.add(part)
                inner = self.story(self.package.xml(part), (), part)
                stories[name] = f'<{name} data-src="{html.escape(self.address(part, ()), quote=True)}">{inner}</{name}>'
        self.count_hidden_stories(body, shown_parts)
        parts = [stories["header"], body_html, stories["footer"]]
        latin, east = self.faces
        look = self.look
        # A named East Asian face decides the family only of a text in an East Asian script.
        if east and not _EAST_ASIAN.search(_TAG.sub("", body_html)):
            look = replace(look, family=family(latin))
        return Imported("\n".join(part for part in parts if part), self.media, self.page(section), self.report(),
                        str(look), self.headings)

    # Sections, page, header and footer.

    def first_section(self, body):
        """The w:sectPr of the first of the body's own paragraphs (through content controls and
        custom XML, never in a cell or a text box) that holds one, else the body's."""
        for paragraph, _ in self.flatten(body, (), f"{{{W}}}p", count=False):
            section = paragraph.find(f"{{{W}}}pPr/{{{W}}}sectPr")
            if section is not None:
                return section
        return body.find(f"{{{W}}}sectPr")

    def page(self, section) -> str:
        values = dict(_PAGE_DEFAULTS)
        if section is not None:
            for element, names in ((section.find(f"{{{W}}}pgSz"), ("w", "h")),
                                   (section.find(f"{{{W}}}pgMar"),
                                    ("top", "right", "bottom", "left", "header", "footer"))):
                if element is None:
                    continue
                for name in names:
                    value = _integer(element.get(f"{{{W}}}{name}"))
                    if value is None or abs(value) > _MAX_TWIPS or value == 0 and name in ("w", "h"):
                        continue
                    values[name] = abs(value)
        order = ("w", "h", "top", "right", "bottom", "left", "header", "footer")
        return " ".join(format(round(values[name] / 1440 * 25.4, 1), "g") for name in order)

    def references(self, section, name: str) -> list[tuple[str, str]]:
        """The section's header or footer references: (type, part), for parts the file holds
        whose names an address can carry (no "#")."""
        found = []
        relationships = self.relationships(self.main)
        for reference in section.findall(f"{{{W}}}{name}Reference") if section is not None else []:
            target = relationships.get(reference.get(f"{{{R}}}id", ""))
            if (target is None or target[2] or target[1] not in self.package.names or target[1] == self.main
                    or "#" in target[1]):
                continue
            found.append((reference.get(f"{{{W}}}type", "default"), target[1]))
        return found

    def story_part(self, section, name: str) -> str | None:
        """The section's default header or footer part, when it is one (w:hdr or w:ftr)."""
        for kind, part in self.references(section, name):
            if kind == "default":
                root = self.package.xml(part)
                if root.tag == f"{{{W}}}{'hdr' if name == 'header' else 'ftr'}":
                    return part
        return None

    def count_hidden_stories(self, body, shown_parts: set[str]) -> None:
        for name in ("header", "footer"):
            parts = {part for section in body.iter(f"{{{W}}}sectPr") for _, part in self.references(section, name)}
            if parts - shown_parts:  # a Counter entry only for what is there
                self.not_shown[name] += len(parts - shown_parts)

    # Blocks.

    def story(self, root, path: tuple[int, ...], part: str) -> str:
        """The story's blocks. When a field begun in it is still open at its end, the story is
        read again with that begin beginning nothing, and the report counts it."""
        before = (self.counts.copy(), self.locked_kinds.copy(), self.not_shown.copy(), dict(self.notes),
                  set(self.unknown_names), self.written)
        out = self.blocks_of(root, path, part)
        if self.open:
            self.unclosed.update(self.open)
            (self.counts, self.locked_kinds, self.not_shown, self.notes, self.unknown_names,
             self.written) = before
            self.counts["unclosed field"] += len(self.open)
            out = self.blocks_of(root, path, part)
        return out

    def blocks_of(self, root, path: tuple[int, ...], part: str) -> str:
        self.depth, self.open, self.separated, self.joining = 0, [], False, False
        return "\n".join(self.blocks(root, path, part))

    def skip(self, child) -> None:
        """A child of a block container that holds no block: counted for the report."""
        if child.tag in _SETTINGS:
            return
        if child.tag in _NOT_BLOCKS:
            self.not_shown[_MARKERS.get(_local(child), "mark")] += 1
            return
        name = shown(_local(child), 40)
        if name not in self.unknown_names and len(self.unknown_names) >= _NAMED_UNKNOWN:
            name = "other element"
        else:
            self.unknown_names.add(name)
        self.not_shown[name] += 1

    def blocks(self, container, path: tuple[int, ...], part: str, locked: bool = False) -> list[str]:
        """The container's blocks; with *locked* (inside a block control that is data-bound or
        showing its placeholder) every paragraph is locked whole."""
        out = []
        children = element_children(container)
        for index, child in enumerate(children):
            at = (*path, index)
            if child.tag == f"{{{W}}}p":
                # Joined to the next paragraph only when one follows in this container.
                joined, self.joining = self.joining, self.styles.mark_hidden(child) and _paragraph_next(children, index)
                if locked:
                    out.append(self.locked_paragraph(child, at, part))
                elif joined or self.joining:
                    # Word draws a paragraph whose mark it hides as one with the next: both are
                    # locked, so the page never splits or edits what Word shows as one.
                    out.append(self.locked_paragraph(child, at, part, "joined paragraph"))
                else:
                    out.append(self.paragraph(child, at, part))
            elif child.tag == f"{{{W}}}tbl":
                self.joining = False
                out.append(self.table(child, at, part, locked))
                self.joining = False
            elif child.tag == f"{{{W}}}sdt":
                inner_locked = locked or prompting_or_bound(child)
                for inner_index, inner in enumerate(element_children(child)):
                    if inner.tag == f"{{{W}}}sdtContent":
                        out.extend(self.blocks(inner, (*at, inner_index), part, inner_locked))
            elif child.tag == f"{{{W}}}customXml":
                out.extend(self.blocks(child, at, part, locked))
            else:
                self.skip(child)
        return out

    def table(self, table, path: tuple[int, ...], part: str, locked: bool = False) -> str:
        self.counts["table"] += 1
        rows = list(self.flatten(table, (), f"{{{W}}}tr"))
        # Each row's cells as [tc, path, grid column, span, merge], merge None, "restart" or "continue".
        grid: list[list[list]] = []
        for row, _ in rows:
            before = _integer(self.setting(row, "trPr", "gridBefore")) or 0
            column = max(0, min(_MAX_SPAN, before))
            cells = []
            for cell, cell_path in self.flatten(row, (), f"{{{W}}}tc"):
                span = max(1, min(_MAX_SPAN, _integer(self.setting(cell, "tcPr", "gridSpan")) or 1))
                merge_element = cell.find(f"{{{W}}}tcPr/{{{W}}}vMerge")
                merge = None
                if merge_element is not None:
                    merge = "restart" if merge_element.get(f"{{{W}}}val") == "restart" else "continue"
                cells.append([cell, cell_path, column, span, merge])
                column += span
            grid.append(cells)
        # A continuation is hidden when the row above has a restart or a hidden continuation
        # starting in the same grid column; the restart's rowspan counts them.
        hidden: set[tuple[int, int]] = set()
        rowspans: dict[tuple[int, int], int] = {}
        columns = [{cell[2]: k for k, cell in enumerate(cells)} for cells in grid]
        for row_index, cells in enumerate(grid):
            for cell_index, (_, _, column, _, merge) in enumerate(cells):
                if merge != "restart":
                    continue
                span, below = 1, row_index + 1
                while below < len(grid):
                    match = columns[below].get(column)
                    if match is None or grid[below][match][4] != "continue":
                        break
                    hidden.add((below, match))
                    span, below = span + 1, below + 1
                rowspans[row_index, cell_index] = min(span, _MAX_SPAN)
        out = []
        for row_index, ((row, row_path), cells) in enumerate(zip(rows, grid)):
            tds = []
            for cell_index, (cell, cell_path, _, span, _) in enumerate(cells):
                if (row_index, cell_index) in hidden:
                    continue
                self.counts["cell"] += 1
                at = (*path, *row_path, *cell_path)
                src = self.address(part, at)
                attributes = f' data-src="{html.escape(src, quote=True)}"'
                if span > 1:
                    attributes += f' colspan="{span}"'
                if rowspans.get((row_index, cell_index), 1) > 1:
                    attributes += f' rowspan="{rowspans[row_index, cell_index]}"'
                self.joining = False  # a cell's last mark joins nothing outside it
                tds.append(self.wrote(f"<td{attributes}>", src) + "\n".join(self.blocks(cell, at, part, locked)) + "</td>")
            src = self.address(part, (*path, *row_path))
            out.append(self.wrote(f'<tr data-src="{html.escape(src, quote=True)}">', src) + "".join(tds) + "</tr>")
        src = self.address(part, path)
        return self.wrote(f'<table data-src="{html.escape(src, quote=True)}">', src) + "\n".join(out) + "</table>"

    def flatten(self, container, path: tuple[int, ...], tag: str, count: bool = True):
        """The children of *container* with *tag* and their paths from it, through content
        controls and custom XML around them; with *count*, every other child is counted for
        the report."""
        for index, child in enumerate(element_children(container)):
            at = (*path, index)
            if child.tag == tag:
                yield child, at
            elif child.tag == f"{{{W}}}sdt":
                for inner_index, inner in enumerate(element_children(child)):
                    if inner.tag == f"{{{W}}}sdtContent":
                        yield from self.flatten(inner, (*at, inner_index), tag, count)
            elif child.tag == f"{{{W}}}customXml":
                yield from self.flatten(child, at, tag, count)
            elif count:
                self.skip(child)

    @staticmethod
    def setting(element, holder: str, name: str) -> str | None:
        found = element.find(f"{{{W}}}{holder}/{{{W}}}{name}")
        return found.get(f"{{{W}}}val") if found is not None else None

    # Paragraphs.

    def paragraph(self, paragraph, path: tuple[int, ...], part: str) -> str:
        self.counts["paragraph"] += 1
        style_id = self.paragraph_style = self.styles.paragraph_style_id(paragraph)
        children = element_children(paragraph)
        plain = [child.tag == f"{{{W}}}r" and _plain(child) for child in children]
        keys = [rpr_key(child) if is_plain else None for child, is_plain in zip(children, plain)]
        items: list[str] = []
        label = self.labels(paragraph)
        if label is not None:
            # A label is at most 256 characters, so it is built and then counted.
            items.append(self.wrote(label_html(label), self.address(part, path)))
        index = 0
        while index < len(children):
            child = children[index]
            form = None if self.depth else self.form_field(children, index, path, part)
            if child.tag == f"{{{W}}}pPr":
                index += 1
            elif form is not None:
                items.append(self.wrote(form[0], self.address(part, (*path, index), form[1])))
                index = form[1] + 1
            elif self.depth or self.opens_field(child):
                index = self.field(children, index, path, part, items)
            elif child.tag == f"{{{W}}}r" and self.styles.hidden(style_id, child, keys[index] if plain[index]
                                                                 else rpr_key(child)):
                # Word hides it: kept as received, showing nothing; its notes still number.
                for reference in child.iter(f"{{{W}}}footnoteReference", f"{{{W}}}endnoteReference"):
                    self.note(reference)
                src = self.address(part, (*path, index))
                items.append(self.wrote(self.locked(src, "hidden text", []), src))
                index += 1
            elif plain[index]:
                last = index
                # The same w:rPr in one paragraph: none of these runs is hidden.
                while last + 1 < len(children) and plain[last + 1] and keys[last + 1] == keys[index]:
                    last += 1
                text = "".join(_run_text(run) for run in children[index:last + 1])
                marks = self.styles.run_marks(style_id, child, keys[index])
                src = self.address(part, (*path, index), last if last > index else None)
                self.fits([text], src)
                items.append(self.wrote(run_html(src, marks, text_html(text), self.look.size), src))
                index = last + 1
            elif child.tag == f"{{{W}}}sdt":
                src = self.address(part, (*path, index))
                items.append(self.wrote(self.control(child, src, part), src))
                index += 1
            else:
                items.append(self.wrote(self.item(child, (*path, index), part), self.address(part, path)))
                index += 1
        src = self.address(part, path)
        if self.styles.outline(paragraph, style_id):
            self.headings.append(src)
        # The items were counted as they were written; the paragraph's own tags are counted here.
        css = self.styles.paragraph_css(paragraph, style_id)
        self.wrote(paragraph_html(src, css, ""), src)
        return paragraph_html(src, css, "".join(items))

    # Fill-in fields and checkboxes.

    def text_field(self, src: str, value: str, name: str = "", placeholder: str = "",
                   choices: list[str] | None = None) -> str:
        name, placeholder = ATTRIBUTE_CONTROL.sub(" ", name), ATTRIBUTE_CONTROL.sub(" ", placeholder)
        if choices is not None:
            choices = [ATTRIBUTE_CONTROL.sub(" ", choice) for choice in choices]
        self.fits_bytes(field_bytes(src, value, name, placeholder, choices), src)
        return field_html(src, value, name, placeholder, choices)

    def checkbox(self, src: str, checked: bool, name: str) -> str:
        name = ATTRIBUTE_CONTROL.sub(" ", name)
        self.fits_bytes(checkbox_bytes(src, checked, name), src)
        return checkbox_html(src, checked, name)

    def control(self, sdt, src: str, part: str) -> str:
        """An inline content control: a checkbox, a fill-in field of the text it shows when it
        holds only plain runs (and spelling marks), else locked whole as a field."""
        properties = sdt.find(f"{{{W}}}sdtPr")
        settings = element_children(properties) if properties is not None else []
        kinds = [child for child in settings if child.tag not in _CONTROL_SETTINGS]
        content = sdt.find(f"{{{W}}}sdtContent")
        inner = element_children(content) if content is not None else []
        name = ""
        for setting in ("alias", "tag"):
            found = properties.find(f"{{{W}}}{setting}") if properties is not None else None
            name = name or (found.get(f"{{{W}}}val", "") if found is not None else "")
        lock = properties.find(f"{{{W}}}lock") if properties is not None else None
        if lock is not None and lock.get(f"{{{W}}}val") in _CONTENT_LOCKS:
            kinds.append(lock)  # the author locked its content: not a field
        if (len(kinds) == 1 and kinds[0].tag == f"{{{W14}}}checkbox" and len(inner) == 1
                and inner[0].tag == f"{{{W}}}r" and _plain(inner[0]) and len(_run_text(inner[0])) == 1):
            checked = kinds[0].find(f"{{{W14}}}checked")
            return self.checkbox(src, checked is not None and checked.get(f"{{{W14}}}val") in ("1", "true"), name)
        if (len(kinds) <= 1 and all(kind.tag in _TEXT_CONTROLS for kind in kinds)
                and all(child.tag in _FIELD_EXTRAS or child.tag == f"{{{W}}}r" and _plain(child) for child in inner)):
            text = "".join(_run_text(child) for child in inner if child.tag == f"{{{W}}}r")
            showing = properties.find(f"{{{W}}}showingPlcHdr") if properties is not None else None
            choices = None
            if kinds and kinds[0].tag == f"{{{W}}}dropDownList":  # a combo box takes free text
                choices = [item.get(f"{{{W}}}displayText", item.get(f"{{{W}}}value", ""))
                           for item in kinds[0].findall(f"{{{W}}}listItem")]
            if showing is not None and _on(showing):
                return self.text_field(src, "", name, text, choices)
            return self.text_field(src, text, name, "", choices)
        return self.locked(src, "field", self.shown(sdt, part))

    def form_field(self, children: list, start: int, path: tuple[int, ...], part: str) -> tuple[str, int] | None:
        """A legacy form field whose begin is the run at *start*, as (its HTML, the index of the
        run holding its end), when its runs are the begin, instructions, a separate and plain
        result runs, and its end, all in this paragraph, and its w:ffData is one the export can
        fill; else None, and the field is read as any other."""
        begin = field_char(children[start], "begin")
        data = begin.find(f"{{{W}}}ffData") if begin is not None else None
        if data is None:
            return None
        separate = end = None
        for index in range(start + 1, len(children)):
            child = children[index]
            if field_char(child, "end") is not None:
                end = index
                break
            if separate is None and field_char(child, "separate") is not None:
                separate = index
            elif separate is None and _instruction(child):
                continue
            elif separate is None or not (child.tag in _FIELD_EXTRAS or child.tag == f"{{{W}}}r" and _plain(child)):
                return None
        kind = next((child for child in element_children(data)
                     if child.tag in (f"{{{W}}}textInput", f"{{{W}}}checkBox", f"{{{W}}}ddList")), None)
        enabled = data.find(f"{{{W}}}enabled")
        if end is None or kind is None or enabled is not None and not _on(enabled):
            return None
        found = data.find(f"{{{W}}}name")
        name = found.get(f"{{{W}}}val", "") if found is not None else ""
        src = self.address(part, (*path, start), end)
        if kind.tag == f"{{{W}}}textInput":
            computed = kind.find(f"{{{W}}}type")
            if separate is None or computed is not None and computed.get(f"{{{W}}}val") in _COMPUTED:
                return None
            text = "".join(_run_text(child) for child in children[separate + 1:end] if child.tag == f"{{{W}}}r")
            return self.text_field(src, text, name), end
        if separate is not None:
            return None  # a checkbox or dropdown shows no result; one holding result runs is odd
        if kind.tag == f"{{{W}}}checkBox":
            checked = kind.find(f"{{{W}}}checked")
            if checked is None:
                checked = kind.find(f"{{{W}}}default")
            return self.checkbox(src, checked is not None and _on(checked), name), end
        entries = [entry.get(f"{{{W}}}val", "") for entry in kind.findall(f"{{{W}}}listEntry")]
        result = kind.find(f"{{{W}}}result")
        chosen = 0 if result is None else _integer(result.get(f"{{{W}}}val"))
        if chosen is None or not 0 <= chosen < len(entries):
            return None
        return self.text_field(src, ATTRIBUTE_CONTROL.sub(" ", entries[chosen]), name, "", entries), end

    def locked_paragraph(self, paragraph, path: tuple[int, ...], part: str, kind: str = "field") -> str:
        """A paragraph locked whole as *kind*, showing what it holds; the fields begun or ended
        in it still step the story's field state."""
        self.counts["paragraph"] += 1
        src = self.address(part, path)
        self.paragraph_style = self.styles.paragraph_style_id(paragraph)
        self.labels(paragraph)  # shown in no locked paragraph, but counted so the next numbers hold
        for char in paragraph.iter(f"{{{W}}}fldChar"):
            self.field_char(char)
        span = self.locked(src, kind, self.shown(paragraph, part))
        # The same attributes and inner HTML as the locked item, on <p>.
        return self.wrote(f"<p{span[len('<span'):-len('</span>')]}</p>", src)

    def opens_field(self, element) -> bool:
        """Whether a complex field begun in *element* is still open at its end."""
        depth = 0
        for char in element.iter(f"{{{W}}}fldChar"):
            kind = char.get(f"{{{W}}}fldCharType")
            if kind == "begin" and char not in self.unclosed:
                depth += 1
            elif kind == "end":
                depth = max(0, depth - 1)
        return depth > 0

    def field_char(self, char) -> None:
        kind = char.get(f"{{{W}}}fldCharType")
        if kind == "begin" and char not in self.unclosed:
            self.depth += 1
            self.open.append(char)
            if self.depth == 1:
                self.separated = False
        elif kind == "separate" and self.depth == 1:
            self.separated = True
        elif kind == "end" and self.depth:
            self.depth -= 1
            self.open.pop()

    def field(self, children: list, start: int, path: tuple[int, ...], part: str, items: list[str]) -> int:
        """One locked field over the children from *start* to the one holding the field's end
        (or the paragraph's end, the field going on in the next paragraph), showing the result
        it holds here; returns the index after it."""
        index, parts = start, []
        while index < len(children):
            parts += self.shown(children[index], part, field=True)
            index += 1
            if not self.depth:
                break
        src = self.address(part, (*path, start), index - 1 if index - 1 > start else None)
        items.append(self.wrote(self.locked(src, "field", parts), src))
        if not self.depth:
            self.separated = False
        return index

    def shown(self, element, part: str, field: bool = False) -> list:
        """What a locked item shows, in order: its text as a run shows it (a no-break hyphen as
        U+2011, a soft hyphen as U+00AD, a symbol's own character), note numbers, and each
        inline picture as (file, width, height) or its label. A text box's text is read once,
        from mc:Choice. With *field*, fldChar steps the field and only the outer result shows."""
        out: list = []
        hidden = [False]

        def emit(value) -> None:
            # In a field's range, what lies outside every field (text before its begin in the
            # same hyperlink) shows, and of a field only its outermost result; a run Word hides
            # shows nothing.
            if not hidden[0] and (not field or self.separated or not self.depth):
                out.append(value)

        def walk(element) -> None:
            for child in element_children(element):
                tag = child.tag
                if tag in _UNSHOWN:
                    continue
                if tag == f"{{{W}}}r" and not hidden[0] and self.styles.hidden(self.paragraph_style, child,
                                                                               rpr_key(child)):
                    # Its fields still step and its notes still number, but it shows nothing.
                    hidden[0] = True
                    walk(child)
                    hidden[0] = False
                elif tag == f"{{{W}}}fldChar":
                    if field:
                        self.field_char(child)
                elif tag in (f"{{{W}}}t", f"{{{W}}}delText"):
                    emit((child.text or "").replace("\r", " ").replace("\n", " "))
                elif tag in (f"{{{W}}}tab", f"{{{W}}}ptab"):
                    emit("\t")
                elif tag == f"{{{W}}}cr" or tag == f"{{{W}}}br" and _plain_child(child):
                    emit("\n")
                elif tag == f"{{{W}}}br":
                    continue  # a page or column break shows as its locked kind, not as a line
                elif tag == f"{{{W}}}noBreakHyphen":
                    emit("‑")
                elif tag == f"{{{W}}}softHyphen":
                    emit("­")
                elif tag == f"{{{W}}}sym":
                    emit(_symbol(child))
                elif tag in (f"{{{W}}}footnoteReference", f"{{{W}}}endnoteReference"):
                    number = self.note(child)
                    emit(number)
                elif tag == f"{{{W}}}drawing" and _drawing_kind(child) == "picture":
                    if not hidden[0]:
                        emit(self.picture(child, part))
                else:
                    if tag == f"{{{W}}}p" and out and out[-1] != "\n":
                        emit("\n")
                    walk(child)

        walk(element)
        return [value for value in out if value != ""]

    def note(self, reference) -> str:
        """The number a footnote or endnote reference shows, counted in document order; a custom
        mark is the run's own text and counts nothing."""
        if reference.get(f"{{{W}}}customMarkFollows", "0").strip().lower() in ("1", "true", "on"):
            return ""
        kind = "footnote" if reference.tag == f"{{{W}}}footnoteReference" else "endnote"
        self.notes[kind] += 1
        return str(self.notes[kind])

    def locked(self, src: str, kind: str, parts: list) -> str:
        self.fits([part for part in parts if isinstance(part, str)], src)
        self.locked_kinds[kind] += 1
        return locked_parts_html(src, kind, parts)

    def item(self, child, path: tuple[int, ...], part: str) -> str:
        """A paragraph child that is not a plain run, as one locked item; a run that is one
        inline picture and nothing else is the picture itself."""
        src = self.address(part, path)
        name = _local(child) if child.tag.startswith(f"{{{W}}}") else ""
        if name in _MARKERS:
            return self.locked(src, _MARKERS[name], [])
        if child.tag in (f"{{{M}}}oMath", f"{{{M}}}oMathPara"):
            return self.locked(src, "equation", [])
        parts = self.shown(child, part)
        if child.tag != f"{{{W}}}r":
            return self.locked(src, _SHOWING.get(name, "mark"), parts)
        kind = _run_kind(child)
        if kind == "picture" and len(parts) == 1 and isinstance(parts[0], tuple):
            file, width, height = parts[0]
            return picture_html(src, file, width, height)
        return self.locked(src, kind, parts)

    def picture(self, drawing, part: str) -> tuple[str, float, float] | str:
        """An inline picture as (file, width, height) when the page can show it, else its label."""
        extent = drawing.find(f"{{{WP}}}inline/{{{WP}}}extent")
        width = height = 0.0
        if extent is not None:
            width = max(0, min(10 ** 9, _integer(extent.get("cx")) or 0)) / 12700
            height = max(0, min(10 ** 9, _integer(extent.get("cy")) or 0)) / 12700
        blip = next(drawing.iter(f"{{{A}}}blip"), None)
        embed = blip.get(f"{{{R}}}embed") if blip is not None else None
        linked = blip is not None and blip.get(f"{{{R}}}link") is not None
        target = self.relationships(part).get(embed or "")
        if target is not None and target[2]:
            linked = True
        elif target is not None and target[1] in self.package.names:
            key = target[1]
            if key not in self.pictures:
                data = self.package.read(target[1])
                name, found = picture_file(data)
                if name is not None:
                    self.media[name] = data
                self.pictures[key] = (name, found)
            name, found = self.pictures[key]
            if name is not None:
                self.counts["picture"] += 1
                return f"{self.media_dir}/{name}", width, height
            return f"picture ({found})"
        return "picture (linked)" if linked else "picture (missing)"

    # The report.

    def report(self) -> list[str]:
        shown_counts = [_plural(self.counts["paragraph"], "paragraph")]
        if self.counts["table"]:
            shown_counts.append(f"{_plural(self.counts['table'], 'table')} of {_plural(self.counts['cell'], 'cell')}")
        if self.counts["picture"]:
            shown_counts.append(_plural(self.counts["picture"], "picture"))
        line = ", ".join(shown_counts)
        if self.locked_kinds:
            line += "; locked: " + ", ".join(_plural(count, kind) for kind, count in self.locked_kinds.items())
        lines = [line]
        if self.not_shown:
            lines.append("kept as received and not shown: "
                         + ", ".join(_plural(count, kind) for kind, count in self.not_shown.items()))
        if self.counts["unclosed field"]:
            lines.append(f"{_plural(self.counts['unclosed field'], 'unclosed field')} (a field begin with no end), "
                         "shown as its runs")
        return lines
