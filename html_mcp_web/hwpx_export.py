"""Write a document's page model as an hwpx Hangul opens, with python-hwpx.

The page model (html_mcp_web/document/model.py) holds what the built page draws; this
module sets it one block for one on python-hwpx's new document:
  - Paragraph          -> a paragraph; a heading takes "개요 N" with the outline's numbers
                          blanked, a caption "캡션", any other "바탕글"
  - ListItem           -> its paragraph, numbered by an hh:numbering for each definition
                          list_definitions groups the items into, or given an hh:bullet
  - PageBreak          -> the next block's paragraph starts a new page
  - a link             -> a Hangul hyperlink field around the link's runs
Every run states its marks and its faces for all seven of Hangul's scripts, so a style of the
template never shows through. Nothing is written unless the file passes python-hwpx's own
validation and Hangul's open check.
"""
import dataclasses
import itertools
import os
import uuid
from pathlib import Path
from typing import Any

from .document.model import DocumentModel, ListItem, PageBreak, PageSetup, Paragraph, Run, Table
from .document.writing import base_run, bullet_label, check_hex, clean, level_source, list_definitions, text_run

# (the Latin face, the face of the other six scripts) by a run's face.
FACES = {"serif": ("Times New Roman", "함초롬바탕"), "sans": ("Arial", "함초롬돋움"),
         "mono": ("Consolas", "함초롬돋움")}
ALIGNS = {"left": "LEFT", "center": "CENTER", "right": "RIGHT", "justify": "JUSTIFY"}
HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
# Hangul's number format by an ordered list's CSS list-style-type; any other numbers in digits.
NUMBER_FORMATS = {"decimal": "DIGIT", "decimal-leading-zero": "DIGIT", "lower-alpha": "LATIN_SMALL",
                  "lower-latin": "LATIN_SMALL", "upper-alpha": "LATIN_CAPITAL", "upper-latin": "LATIN_CAPITAL",
                  "lower-roman": "ROMAN_SMALL", "upper-roman": "ROMAN_CAPITAL", "hangul": "HANGUL_SYLLABLE",
                  "hangul-consonant": "HANGUL_JAMO"}
# Hangul's scripts besides Latin, which take a face's second name.
SCRIPTS = ("hangul", "hanja", "japanese", "other", "symbol", "user")


def _mm(value: float) -> int:
    """A length in mm as HWPUNIT."""
    return round(value / 25.4 * 7200)


def _pt(value: float) -> int:
    """A length in points as HWPUNIT."""
    return round(value * 100)


def _numbered(item: ListItem) -> bool:
    """Whether Hangul numbers ``item``: an ordered item the page draws a marker for."""
    return item.ordered and item.format != "none"


def page_margins(page: PageSetup) -> dict[str, int]:
    """The page's margins in HWPUNIT. Hangul starts the body at top + header (python-hwpx
    layout/pages.py:_page), so the page's top margin is cut at the header's distance from the
    edge: the space above it is Hangul's top, the rest its header area. Likewise at the foot."""
    top, header = (page.header, page.top - page.header) if page.header <= page.top else (page.top, 0)
    bottom, footer = (page.footer, page.bottom - page.footer) if page.footer <= page.bottom else (page.bottom, 0)
    return {"left": _mm(page.left), "right": _mm(page.right), "top": _mm(top), "bottom": _mm(bottom),
            "header": _mm(header), "footer": _mm(footer)}


class _Writer:
    """Sets the model's paragraphs into a python-hwpx document, making each character and
    paragraph shape once."""

    def __init__(self, doc, base: Run):
        self.doc = doc
        self.run_shapes: dict[tuple, str] = {}
        self.paragraph_shapes: dict[tuple, str] = {}
        # The body's face, colour and size, for a paragraph that has no runs of its own.
        self.base = self.run_shape(base)

    def run_shape(self, run: Run) -> str:
        if run.face not in FACES:
            raise ValueError(f'a run set in "{run.face}" has no Hangul face; the export knows {", ".join(FACES)}')
        color = "#" + check_hex(run.color, "a run's")
        key = (run.bold, run.italic, run.underline, color, run.size, run.face, run.sup, run.sub)
        if key not in self.run_shapes:
            latin, other = FACES[run.face]
            self.run_shapes[key] = self.doc.styles.ensure_run(
                bold=run.bold, italic=run.italic, underline=run.underline, color=color,
                size=round(run.size * 2) / 2, script="sup" if run.sup else "sub" if run.sub else None,
                # Given alone, an underline colour turns the underline on.
                underline_color=color if run.underline else None,
                font_by_lang={"latin": latin, **dict.fromkeys(SCRIPTS, other)})
        return self.run_shapes[key]

    def paragraph_shape(self, block: Paragraph, style: str, tab_pr: str | None = None,
                        heading: dict[str, str] | None = None) -> str:
        from hwpx.objects import LineSpacing, LineSpacingType

        if block.align not in ALIGNS:
            raise ValueError(f'a paragraph aligned "{block.align}" has no Hangul alignment; the export '
                             f'knows {", ".join(ALIGNS)}')
        # Hangul's negative indent narrows the lines after the first and leaves the first at the
        # left margin, so a hanging paragraph's margin is where its first line starts.
        margins = {"left": _pt(block.indent_left + min(block.first_line, 0)), "right": _pt(block.indent_right),
                   "intent": _pt(block.first_line), "prev": _pt(block.space_before), "next": 0}
        spacing = (LineSpacingType.PERCENT, 120) if block.line_height is None else (
            LineSpacingType.AT_LEAST, _pt(block.line_height))
        keep = bool(block.heading)
        key = (style, block.align, tuple(margins.values()), spacing, keep, tab_pr,
               tuple(heading.values()) if heading else None)
        if key not in self.paragraph_shapes:
            self.paragraph_shapes[key] = self.doc.styles.ensure_paragraph_format(
                base_para_pr_id_ref=self.doc.styles.resolve(style).para_pr_id_ref,
                alignment=ALIGNS[block.align], margins=margins, line_spacing=LineSpacing(*spacing),
                break_setting={"break_non_latin_word": "KEEP_WORD", "keep_with_next": keep},
                tab_pr_id_ref=tab_pr, heading=heading)
        return self.paragraph_shapes[key]

    def add(self, block: Paragraph, tab_pr: str | None = None, heading: dict[str, str] | None = None):
        """A new body paragraph holding ``block``. Only a paragraph made with its run takes the
        line holding the section settings when it is the first."""
        style = f"개요 {block.heading}" if block.heading else "캡션" if block.caption else "바탕글"
        paragraph = self.doc.add_paragraph("", style=style,
                                           para_pr_id_ref=self.paragraph_shape(block, style, tab_pr, heading))
        self.fill(paragraph, block.runs)
        return paragraph

    def add_item(self, item: ListItem, numbering):
        """A list item's paragraph under its head: Hangul draws the number or bullet where the
        page drew its marker and indents the text after it itself (the head's autoIndent). An
        item with no head hangs, and Hangul's automatic tab takes the tab after its marker to
        the hanging indent: one numbered by a callout, whose ring and tab open its runs, and a
        bullet whose marker is more than the one character an hh:bullet draws, written before
        its text in the text's shape."""
        block = item.paragraph
        if _numbered(item):
            heading = {"type": "NUMBER", "idRef": numbering.id, "level": str(item.level)}
        else:
            label = "" if item.format == "none" else bullet_label(item.format)
            if len(label) != 1:
                if label:
                    marker = dataclasses.replace(text_run(block.runs, Run()), text=label + "\t", link=None,
                                                 field=None, picture=None)
                    block = dataclasses.replace(block, runs=[marker, *block.runs])
                return self.add(block, tab_pr=self.doc.styles.ensure_tab_definition(auto_tab_left=True))
            heading = {"type": "BULLET", "idRef": self.doc.styles.ensure_bullet(label), "level": str(item.level)}
        return self.add(dataclasses.replace(block, indent_left=block.indent_left + block.first_line, first_line=0),
                        heading=heading)

    def fill(self, paragraph, runs: list[Run]) -> None:
        """Write ``runs`` into a paragraph python-hwpx made. It starts every paragraph it makes
        (in the body, a cell, a header or a footer) with an empty run in 바탕글's shape: that run
        goes once a run is written, and in a paragraph left without one it takes the body's
        shape, so an empty line is as tall as the text around it."""
        empty = [run for run in paragraph.runs if run.text == "" and run.is_plain_text]
        # A run with no text once cleaned is not written, nor a link holding only such runs.
        runs = [run for run in runs if clean(run.text) or run.picture is not None]
        for link, group in itertools.groupby(runs, key=lambda run: clean(run.link or "").strip()):
            # A link to a place in the page, or one with no address, has no file for Hangul to
            # open; its runs stay plain.
            if link and not link.startswith("#"):
                self.add_link(paragraph, link, list(group))
            else:
                for run in group:
                    self.add_run(paragraph, run)
        if runs:
            for run in empty:
                run.remove()
        elif empty:
            for run in empty:
                run.char_pr_id_ref = self.base
        else:
            paragraph.add_run("", char_pr_id_ref=self.base)

    def add_run(self, paragraph, run: Run):
        if run.picture is not None:
            raise NotImplementedError("the hwpx export does not write pictures yet")
        # python-hwpx writes "\n" and "\t" as hp:lineBreak and hp:tab.
        return paragraph.add_run(clean(run.text), char_pr_id_ref=self.run_shape(run))

    def add_link(self, paragraph, url: str, runs: list[Run]) -> None:
        """One hyperlink field around ``runs``. python-hwpx writes a link's own text straight
        into its hp:t, where a line break or a tab would be lost, so the field is made empty, the
        runs are written as any other and moved in before its end, and its empty text run goes."""
        shape = self.run_shape(runs[0])
        paragraph.add_hyperlink(url, "", char_pr_id_ref=shape, field_char_pr_id_ref=shape)
        *_, text, end = paragraph.runs
        if end.element.find(f"{{{HP}}}ctrl/{{{HP}}}fieldEnd") is None:
            raise RuntimeError("python-hwpx no longer ends a hyperlink with a run holding its hp:fieldEnd")
        for run in runs:
            end.element.addprevious(self.add_run(paragraph, run).element)
        text.remove()


def write_hwpx(model: DocumentModel, out_path: Path) -> dict[str, Any]:
    import hwpx

    page = model.page
    blocks = model.blocks
    for block in blocks:
        if isinstance(block, ListItem) and not 0 <= block.level <= 9:
            raise ValueError(f"a list item at level {block.level}; Hangul numbers levels 0 to 9")
    definitions, assigned, lists = list_definitions(blocks)
    # A break with nothing after it would leave Hangul an empty last page.
    end = len(blocks)
    while end and isinstance(blocks[end - 1], PageBreak):
        end -= 1
    with hwpx.HwpxDocument.new(inherit_style=False) as doc:
        # The page first: a header made later takes its width from it.
        doc.page.set_size(width=_mm(page.width), height=_mm(page.height))
        doc.page.set_margins(**page_margins(page))
        # Headings carry only the numbers the page wrote into their text.
        doc.styles.ensure_outline_styles()
        outline = doc.sections[0].properties.outline_shape_id_ref
        for level in range(1, 11):
            doc.styles.set_numbering_level(outline, level, text="")
        doc.parts.set_document_metadata(title=clean(model.title))

        # One numbering for each definition an ordered item numbers by: Hangul counts on through
        # the paragraphs of one numbering and starts each other at its own start.
        numbered = {assigned[index] for index, block in enumerate(blocks)
                    if isinstance(block, ListItem) and _numbered(block)}
        numberings = {}
        for index in sorted(numbered):
            definition = definitions[index]
            levels = []
            for level in range(10):
                source = level_source(definition, level)
                levels.append({"text": f"^{level + 1}.",
                               "number_format": NUMBER_FORMATS.get(source.format, "DIGIT") if source.ordered
                               else "DIGIT",
                               "start": definition.starts.get(level, 1)})
            numberings[index] = doc.styles.add_numbering(levels)

        writer = _Writer(doc, base_run(blocks))
        paragraphs = 0
        started = False
        pending = False
        for index, block in enumerate(blocks[:end]):
            if isinstance(block, PageBreak):
                # A break before anything, or a second break in a row, has an empty page to
                # start: an empty paragraph holds it.
                if pending or not started:
                    writer.add(Paragraph([])).page_break = pending
                    started = True
                pending = True
                continue
            if isinstance(block, Table):
                raise NotImplementedError("the hwpx export does not write tables yet")
            if isinstance(block, ListItem):
                paragraph = writer.add_item(block, numberings.get(assigned[index]))
            else:
                paragraph = writer.add(block)
            if pending:
                paragraph.page_break = True
            pending = False
            started = True
            paragraphs += isinstance(block, Paragraph)
        # An empty body still has its one line in the body's shape.
        if not started:
            writer.add(Paragraph([]))

        issues = doc.validate().issues
        if issues:
            raise ValueError(f"the hwpx failed validation: {issues}")
        data = doc.to_bytes()
    # Looked up at call time, so a test can stand in for it.
    report = hwpx.validate_editor_open_safety(data)
    if report.blocking_package_errors or not report.reopen_ok:
        raise ValueError(f"the hwpx failed Hangul's open check: "
                         f"{report.blocking_package_errors or report.reopen_error}")
    # Written beside the target and moved over it, so a failed write leaves no partial file.
    # open() rather than mkstemp, so the file takes the umask's mode as write_bytes gave it.
    temporary = out_path.with_name(f".{out_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "xb") as file:
            file.write(data)
        os.replace(temporary, out_path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return {"path": str(out_path), "paragraphs": paragraphs, "lists": lists, "tables": 0, "pictures": 0}
