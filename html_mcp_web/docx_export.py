"""Write a document's page model as an editable docx with python-docx.

The page model (html_mcp_web/document/model.py) holds what the built page draws; this
module sets it one block for one on python-docx's default template:
  - Paragraph          -> a paragraph; a heading takes "Heading N", a caption "Caption"
  - ListItem           -> a "List Paragraph" numbered through one definition per list_id,
                          so a list cut by other blocks keeps counting, and one for each
                          list nested in it, which takes its own format and starts again
  - Table              -> a table with the page's column widths, merges, borders, fills
                          and heading rows repeated on each page
  - PageBreak          -> a page break; the file declares Word 2013's compatibility mode
  - header and footer  -> the section's header and footer, a "PAGE" field as Word's field
Every run states each of its marks and its faces, East Asian included, so a style of the
template never shows through. Elements python-docx has no API for are placed by hand at
their position in the schema's sequence, since Word refuses a file whose properties come
out of order.
"""
import io
import itertools
import re
from pathlib import Path
from typing import Any

from .document.model import Border, Cell, DocumentModel, ListItem, PageBreak, Paragraph, Run, Table, read_document

# (w:ascii and w:hAnsi, w:eastAsia) by a run's face.
FACES = {"serif": ("Times New Roman", "Batang"), "sans": ("Arial", "Malgun Gothic"),
         "mono": ("Consolas", "Malgun Gothic")}
# Word's number format by CSS list-style-type; an unknown ordered type is decimal.
NUMBER_FORMATS = {"decimal": "decimal", "decimal-leading-zero": "decimalZero", "lower-alpha": "lowerLetter",
                  "lower-latin": "lowerLetter", "upper-alpha": "upperLetter", "upper-latin": "upperLetter",
                  "lower-roman": "lowerRoman", "upper-roman": "upperRoman", "hangul": "ganada",
                  "hangul-consonant": "chosung"}
# A bullet's marker by CSS list-style-type; a quoted string type is its trimmed text.
BULLETS = {"disc": "•", "circle": "◦", "square": "▪"}
ALIGNS = {"left": "LEFT", "center": "CENTER", "right": "RIGHT", "justify": "JUSTIFY"}
TABLE_ALIGNS = {"left": "LEFT", "center": "CENTER", "right": "RIGHT"}

# What XML 1.0 forbids, and a carriage return: lxml refuses the first, and a run's line
# breaks come as "\n" alone.
FORBIDDEN = re.compile("[\x00-\x08\x0b-\x1f\ud800-\udfff\ufffe\uffff]")
HEX = re.compile("[0-9A-Fa-f]{6}")
# The circled digits 1 to 20, which the page reader writes for a callout.
CIRCLED = re.compile("[\u2460-\u2473]")

# The schema's order after an element placed by hand: it goes before the first of these.
AFTER_LANG = ("w:eastAsianLayout", "w:specVanish", "w:oMath")
AFTER_CONTEXTUAL_SPACING = ("w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection",
                            "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId",
                            "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange")
CELL_VALIGNS = {"middle": "center", "bottom": "bottom"}
AFTER_TC_BORDERS = ("w:shd", "w:noWrap", "w:tcMar", "w:textDirection", "w:tcFitText", "w:vAlign",
                    "w:hideMark", "w:headers", "w:cellIns", "w:cellDel", "w:cellMerge", "w:tcPrChange")
AFTER_TBL_CELL_MAR = ("w:tblLook", "w:tblCaption", "w:tblDescription", "w:tblPrChange")
AFTER_TBL_HEADER = ("w:tblCellSpacing", "w:jc", "w:hidden", "w:ins", "w:del", "w:trPrChange")
AFTER_PARAGRAPH_MARK = ("w:sectPr", "w:pPrChange")
AFTER_NUM = ("w:numIdMacAtCleanup",)
AFTER_ABSTRACT_NUM = ("w:num",) + AFTER_NUM


def _clean(text: str) -> str:
    return FORBIDDEN.sub("", text)


def _mm(value: float):
    from docx.shared import Twips
    return Twips(round(value / 25.4 * 1440))


def _pt(value: float):
    from docx.shared import Twips
    return Twips(round(value * 20))


def _hex(color: str, what: str) -> str:
    if not HEX.fullmatch(color):
        raise ValueError(f'{what} colour "{color}" is not six hex digits')
    return color.upper()


def _faces(face: str) -> tuple[str, str]:
    if face not in FACES:
        raise ValueError(f'a run set in "{face}" has no Word face; the export knows {", ".join(FACES)}')
    return FACES[face]


def _half_points(size: float) -> int:
    """A size in Word's half points: the page's size to the nearest half point."""
    return round(size * 2)


def _element(tag: str, **attrs: str):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    element = OxmlElement(tag)
    for name, value in attrs.items():
        element.set(qn(f"w:{name}"), value)
    return element


def _set_marks(run, model: Run) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    ascii_face, east_asian_face = _faces(model.face)
    font = run.font
    font.name = ascii_face
    font.bold = model.bold
    font.italic = model.italic
    font.underline = model.underline
    font.color.rgb = RGBColor.from_string(_hex(model.color, "a run's"))
    font.size = Pt(_half_points(model.size) / 2)
    rPr = run._r.get_or_add_rPr()
    rPr.rFonts.set(qn("w:eastAsia"), east_asian_face)
    rPr.get_or_add_vertAlign().set(
        qn("w:val"), "superscript" if model.sup else "subscript" if model.sub else "baseline")


def _mark(model: Run):
    """A w:rPr with a run's faces, colour and size, for a paragraph mark or a list label;
    without one they fall back to the template's Calibri 11 pt."""
    ascii_face, east_asian_face = _faces(model.face)
    rPr = _element("w:rPr")
    rPr.append(_element("w:rFonts", ascii=ascii_face, hAnsi=ascii_face, eastAsia=east_asian_face))
    rPr.append(_element("w:color", val=_hex(model.color, "a run's")))
    rPr.append(_element("w:sz", val=str(_half_points(model.size))))
    return rPr


def _text_run(runs: list[Run], base: Run) -> Run:
    """The run whose marks a paragraph mark or a list label takes: the first, past a callout
    opening the paragraph, which is in its ring's colour; ``base`` when there is none."""
    return next((run for run in runs if not CIRCLED.fullmatch(run.text)), runs[0] if runs else base)


def _add_run(paragraph, container, model: Run, counts: dict[str, int]) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt

    def new_run():
        run = paragraph.add_run()
        _set_marks(run, model)
        container.append(run._r)
        return run

    if model.field:
        # A complex field: its code, then the result the page shows until Word updates it.
        new_run()._r.append(_element("w:fldChar", fldCharType="begin"))
        code = _element("w:instrText")
        code.set(qn("xml:space"), "preserve")
        code.text = f" {model.field} "
        new_run()._r.append(code)
        new_run()._r.append(_element("w:fldChar", fldCharType="separate"))
        new_run().text = _clean(model.text)
        new_run()._r.append(_element("w:fldChar", fldCharType="end"))
        return
    run = new_run()
    run.text = _clean(model.text)
    if model.picture is not None:
        picture = model.picture
        run.add_picture(io.BytesIO(picture.data), width=Pt(picture.width), height=Pt(picture.height))
        counts["pictures"] += 1


def _fill(paragraph, model: Paragraph, counts: dict[str, int], base: Run) -> None:
    """Set one paragraph; ``base`` gives the mark of a paragraph without runs."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml.ns import qn

    if model.heading:
        paragraph.style = f"Heading {model.heading}"
    elif model.caption:
        paragraph.style = "Caption"
    if model.align not in ALIGNS:
        raise ValueError(f'a paragraph aligned "{model.align}" has no Word alignment; the export '
                         f'knows {", ".join(ALIGNS)}')
    form = paragraph.paragraph_format
    form.alignment = getattr(WD_ALIGN_PARAGRAPH, ALIGNS[model.align])
    form.left_indent = _pt(model.indent_left)
    form.right_indent = _pt(model.indent_right)
    form.first_line_indent = _pt(model.first_line)
    form.space_before = _pt(model.space_before)
    form.space_after = _pt(0)
    if model.line_height is not None:
        # The rule first: given a length under any other rule, python-docx makes it exact.
        form.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
        form.line_spacing = _pt(model.line_height)
    p = paragraph._p
    p.pPr.insert_element_before(_mark(_text_run(model.runs, base)), *AFTER_PARAGRAPH_MARK)
    for link, runs in itertools.groupby(model.runs, key=lambda run: run.link):
        container = p
        # A link to a place in the page has no file for Word to open; its runs stay plain.
        if link is not None and not link.startswith("#"):
            r_id = paragraph.part.relate_to(_clean(link), RT.HYPERLINK, is_external=True)
            container = _element("w:hyperlink")
            container.set(qn("r:id"), r_id)
            p.append(container)
        for run in runs:
            _add_run(paragraph, container, run, counts)


def _border(side: str, border: Border | None):
    if border is None:
        return _element(f"w:{side}", val="nil")
    # Word draws a cell border from 1/4 to 12 points, in eighths of a point.
    size = min(max(round(border.width * 8), 2), 96)
    return _element(f"w:{side}", val="single", sz=str(size), space="0",
                    color=_hex(border.color, "a border's"))


def _dress_cell(tc, cell: Cell, top: bool, bottom: bool) -> None:
    """Borders and fill on one w:tc of the cell; a cell spanning rows has one per row, and
    only the first draws its top and only the last its bottom."""
    tcPr = tc.get_or_add_tcPr()
    borders = _element("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        drawn = (side != "top" or top) and (side != "bottom" or bottom)
        borders.append(_border(side, cell.borders.get(side) if drawn else None))
    tcPr.insert_element_before(borders, *AFTER_TC_BORDERS)
    if cell.fill:
        shading = _element("w:shd", val="clear", color="auto", fill=_hex(cell.fill, "a cell's fill"))
        tcPr.insert_element_before(shading, *AFTER_TC_BORDERS[1:])
    # A head cell spanning two rows stood at the top in Word and in the middle on the page.
    if cell.valign != "top":
        tcPr.insert_element_before(_element("w:vAlign", val=CELL_VALIGNS[cell.valign]), *AFTER_TC_BORDERS[6:])


def _add_table(document, model: Table, counts: dict[str, int], base: Run) -> None:
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph as WordParagraph

    if model.align not in TABLE_ALIGNS:
        raise ValueError(f'a table aligned "{model.align}" has no Word alignment; the export '
                         f'knows {", ".join(TABLE_ALIGNS)}')
    covered = set()
    for cell in model.cells:
        for row in range(cell.row, cell.row + cell.rowspan):
            for column in range(cell.column, cell.column + cell.colspan):
                if (row, column) in covered:
                    raise ValueError(f"two cells of a table both take row {row}, column {column}")
                covered.add((row, column))
    table = document.add_table(rows=model.rows, cols=len(model.widths))
    table.alignment = getattr(WD_TABLE_ALIGNMENT, TABLE_ALIGNS[model.align])
    table.autofit = False
    if model.cell_margins is not None:
        # The space inside every cell, which Word otherwise sets at 108 twips left and right.
        margins = _element("w:tblCellMar")
        top, right, bottom, left = model.cell_margins
        for side, value in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
            margins.append(_element(f"w:{side}", w=str(_pt(value).twips), type="dxa"))
        table._tbl.tblPr.insert_element_before(margins, *AFTER_TBL_CELL_MAR)
    width = table._tbl.tblPr.find(qn("w:tblW"))
    width.set(qn("w:type"), "dxa")
    width.set(qn("w:w"), str(sum(_pt(w).twips for w in model.widths)))
    for column, w in zip(table.columns, model.widths):
        column.width = _pt(w)
        for cell in column.cells:
            cell.width = _pt(w)
    # Merged before they are filled: python-docx joins the text of merged cells.
    for cell in model.cells:
        if cell.rowspan > 1 or cell.colspan > 1:
            table.cell(cell.row, cell.column).merge(
                table.cell(cell.row + cell.rowspan - 1, cell.column + cell.colspan - 1))
    for cell in model.cells:
        target = table.cell(cell.row, cell.column)
        for index, paragraph in enumerate(cell.paragraphs):
            _fill(target.paragraphs[0] if index == 0 else target.add_paragraph(), paragraph, counts, base)
        last = cell.row + cell.rowspan - 1
        for row in range(cell.row, last + 1):
            tc = table._tbl.tr_lst[row].tc_at_grid_offset(cell.column)
            _dress_cell(tc, cell, top=row == cell.row, bottom=row == last)
    # A cell without paragraphs, one the model leaves out, and the lower rows of a cell
    # spanning rows still hold a paragraph; it is set as an empty one, not the template's.
    for p in list(table._tbl.iter(qn("w:p"))):
        if p.pPr is None:
            _fill(WordParagraph(p, table), Paragraph([]), counts, base)
    for row in table.rows[:model.header_rows]:
        row._tr.get_or_add_trPr().insert_element_before(_element("w:tblHeader"), *AFTER_TBL_HEADER)
    counts["tables"] += 1


def _level(level: int, item: ListItem, start: int):
    """One w:lvl, its children in the schema's order: start, numFmt, lvlText, lvlJc, rPr;
    the label takes the face, colour and size of its item's text."""
    if item.format == "none":
        # An item the page draws no marker for, as one numbered by a callout, has no label in
        # Word either, and nothing after it: a dot or a number came out before the item's own.
        number_format, text = "none", ""
    elif item.ordered:
        number_format = NUMBER_FORMATS.get(item.format, "decimal")
        text = f"%{level + 1}."
    else:
        number_format = "bullet"
        kind = item.format.strip()
        if len(kind) >= 2 and kind[0] == kind[-1] and kind[0] in "\"'":
            text = _clean(kind[1:-1].strip())
        else:
            text = BULLETS.get(kind, "•")
    lvl = _element("w:lvl", ilvl=str(level))
    lvl.append(_element("w:start", val=str(start)))
    lvl.append(_element("w:numFmt", val=number_format))
    if number_format == "none":
        lvl.append(_element("w:suff", val="nothing"))
    lvl.append(_element("w:lvlText", val=text))
    lvl.append(_element("w:lvlJc", val="left"))
    lvl.append(_mark(_text_run(item.paragraph.runs, Run())))
    return lvl


def _define_lists(document, blocks) -> tuple[dict[int, int], int]:
    """A w:abstractNum and a w:num for each list_id, which its top items share, and one for
    each list nested in it: a sub-list takes its own format and starts at its own first
    number, and the top list's count goes on through it. A sub-list opens where an item
    steps down from a shallower one, or where an item's kind differs from the sub-list's.
    Returns the numId of each ListItem by its index in blocks, and the number of lists."""
    from docx.oxml.ns import qn

    items: dict[int, list[tuple[int, ListItem]]] = {}
    for index, block in enumerate(blocks):
        if isinstance(block, ListItem):
            if not 0 <= block.level <= 8:
                raise ValueError(f"a list item at level {block.level}; Word numbers levels 0 to 8")
            items.setdefault(block.list_id, []).append((index, block))
    if not items:
        return {}, 0
    numbering = document.part.numbering_part.element
    taken = [int(a.get(qn("w:abstractNumId"))) for a in numbering.findall(qn("w:abstractNum"))]
    next_abstract = itertools.count(max(taken, default=-1) + 1)

    def define(seen: dict[int, ListItem], starts: dict[int, int]) -> int:
        abstract_id = next(next_abstract)
        abstract = _element("w:abstractNum", abstractNumId=str(abstract_id))
        abstract.append(_element("w:multiLevelType", val="multilevel"))
        # Word defines nine levels, so a level the page never reached still numbers when an
        # item is moved down in Word; it is set as the nearest shallower level the page drew.
        for level in range(9):
            shallower = [k for k in seen if k <= level]
            item = seen[max(shallower)] if shallower else seen[min(seen)]
            abstract.append(_level(level, item, starts.get(level, 1)))
        numbering.insert_element_before(abstract, *AFTER_ABSTRACT_NUM)
        return numbering.add_num(abstract_id).numId

    num_ids = {}
    for listed in items.values():
        seen: dict[int, ListItem] = {}
        for _, item in listed:
            seen.setdefault(item.level, item)
        top = define(seen, {level: item.start for level, item in seen.items()})
        # The sub-list open at each level, by its numId and first item.
        open_lists: dict[int, tuple[int, ListItem]] = {}
        for index, item in listed:
            for level in [k for k in open_lists if k > item.level]:
                del open_lists[level]
            # A top item of another kind than the list's first, such as one numbered by a
            # callout in a list of dots, takes a definition of its own, and the items after it
            # count on in the list's.
            first = seen[min(seen)]
            if item.level == min(seen) and (item.ordered, item.format) == (first.ordered, first.format):
                num_ids[index] = top
                continue
            current = open_lists.get(item.level)
            if current is None or (current[1].ordered, current[1].format) != (item.ordered, item.format):
                current = (define({**seen, item.level: item}, {item.level: item.start}), item)
                open_lists[item.level] = current
            num_ids[index] = current[0]
    return num_ids, len(items)


def _number(paragraph, num_id: int, level: int) -> None:
    pPr = paragraph._p.get_or_add_pPr()
    numPr = pPr.get_or_add_numPr()
    numPr.get_or_add_ilvl().val = level
    numPr.get_or_add_numId().val = num_id
    # List Paragraph drops the space between its own paragraphs; the page's space stays.
    pPr.insert_element_before(_element("w:contextualSpacing", val="0"), *AFTER_CONTEXTUAL_SPACING)


def _fill_story(story, paragraphs: list[Paragraph], counts: dict[str, int], base: Run) -> None:
    story.is_linked_to_previous = False
    for index, paragraph in enumerate(paragraphs):
        _fill(story.paragraphs[0] if index == 0 else story.add_paragraph(), paragraph, counts, base)


def write_docx(model: DocumentModel, out_path: Path) -> dict[str, Any]:
    import docx
    from docx.enum.text import WD_BREAK
    from docx.oxml.ns import qn

    document = docx.Document()
    section = document.sections[0]
    page = model.page
    section.page_width = _mm(page.width)
    section.page_height = _mm(page.height)
    section.top_margin = _mm(page.top)
    section.right_margin = _mm(page.right)
    section.bottom_margin = _mm(page.bottom)
    section.left_margin = _mm(page.left)
    section.header_distance = _mm(page.header)
    section.footer_distance = _mm(page.footer)
    # Word 2013's compatibility mode, which Word writes for a new file; the template has 14.
    for setting in document.settings.element.iter(qn("w:compatSetting")):
        if setting.get(qn("w:name")) == "compatibilityMode":
            setting.set(qn("w:val"), "15")
    # A justified line that a line break ends is set as a last line, as on the page: Word
    # spreads it to the full width unless told not to, and the two words before a br stood at
    # the two edges of the text.
    compat = document.settings.element.find(qn("w:compat"))
    if compat.find(qn("w:doNotExpandShiftReturn")) is None:
        compat.insert(0, _element("w:doNotExpandShiftReturn"))
    # Word's core properties hold at most 255 characters.
    document.core_properties.title = _clean(model.title)[:255]
    if model.lang.split("-")[0].lower() == "ko":
        rPr = document.styles["Normal"].element.get_or_add_rPr()
        rPr.insert_element_before(_element("w:lang", eastAsia="ko-KR"), *AFTER_LANG)

    # The body's face, colour and size, for a paragraph that has no runs of its own.
    first = next((_text_run(block.runs, Run()) for block in model.blocks if isinstance(block, Paragraph)
                  and block.runs and not block.heading and not block.caption), Run())
    base = Run(face=first.face, size=first.size, color=first.color)

    counts = {"paragraphs": 0, "tables": 0, "pictures": 0}
    num_ids, lists = _define_lists(document, model.blocks)
    previous = None
    last = None
    # A break with nothing after it would leave Word an empty last page.
    end = len(model.blocks)
    while end and isinstance(model.blocks[end - 1], PageBreak):
        end -= 1
    for index, block in enumerate(model.blocks[:end]):
        if isinstance(block, Table):
            # Word joins two tables that touch into one; and a table has no space before of its
            # own, so it stands under the paragraph above it, or under one set for it.
            if isinstance(previous, Table) or (previous is None and block.space_before > 0):
                last = document.add_paragraph()
                _fill(last, Paragraph([]), counts, base)
            if block.space_before > 0:
                form = last.paragraph_format
                form.space_after = max(form.space_after or 0, _pt(block.space_before))
            _add_table(document, block, counts, base)
        elif isinstance(block, PageBreak):
            # The break sits in a paragraph of its own, set like any empty one. In the
            # compatibility mode the file declares, 15, Word keeps that paragraph's mark on
            # the page before, so the next page starts clean (in 14 the mark went over, an
            # empty line at the top), and a table can follow the break, which a
            # pageBreakBefore could not carry.
            paragraph = last = document.add_paragraph()
            _fill(paragraph, Paragraph([]), counts, base)
            run = paragraph.add_run()
            _set_marks(run, base)
            run.add_break(WD_BREAK.PAGE)
        elif isinstance(block, ListItem):
            paragraph = last = document.add_paragraph(style="List Paragraph")
            _fill(paragraph, block.paragraph, counts, base)
            _number(paragraph, num_ids[index], block.level)
        else:
            last = document.add_paragraph()
            _fill(last, block, counts, base)
            counts["paragraphs"] += 1
        previous = block
    # Word keeps a paragraph after a table that ends the body, and a body needs one.
    if previous is None or isinstance(previous, Table):
        _fill(document.add_paragraph(), Paragraph([]), counts, base)
    if model.header:
        _fill_story(section.header, model.header, counts, base)
    if model.footer:
        _fill_story(section.footer, model.footer, counts, base)
    # python-docx numbers a picture's wp:docPr within its own part, so a header picture and
    # a body picture can share an id; Word wants them unique across the document.
    ids = itertools.count(1)
    for part in document.part.package.iter_parts():
        element = getattr(part, "_element", None)
        if element is not None:
            for docPr in element.iter(qn("wp:docPr")):
                docPr.set("id", str(next(ids)))

    document.save(str(out_path))
    return {"path": str(out_path), "paragraphs": counts["paragraphs"], "lists": lists,
            "tables": counts["tables"], "pictures": counts["pictures"]}


def export_docx(html_url: str, out_path: Path, project_dir: Path) -> dict[str, Any]:
    """The built document at *html_url* written as a docx at *out_path*. A page that cannot
    be read raises before anything is written."""
    model = read_document(html_url, project_dir)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    return write_docx(model, out_path)
