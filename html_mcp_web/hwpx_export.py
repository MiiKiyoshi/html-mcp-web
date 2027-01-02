"""Write a document's page model as an hwpx Hangul opens, with python-hwpx.

The page model (html_mcp_web/document/model.py) holds what the built page draws; this
module sets it one block for one on python-hwpx's new document:
  - Paragraph          -> a paragraph; a heading takes "개요 N" with the outline's numbers
                          blanked, a caption "캡션", any other "바탕글"
  - ListItem           -> its paragraph, numbered by an hh:numbering for each definition
                          list_definitions groups the items into, or given an hh:bullet
  - Table              -> a table with the page's column widths, merges, borders, fills and head
                          rows, set in its line as a character, or flowing across pages when it may
                          be taller than half a page
  - PageBreak          -> the next block's paragraph starts a new page
  - header and footer  -> the section's header and footer, on every page, in "머리말"
  - a "PAGE" field     -> Hangul's own page number (hp:autoNum), in the header, the footer or the body
  - a link             -> a Hangul hyperlink field around the link's runs
  - a picture          -> a picture set in its line as a character at the size the page draws it,
                          scaled down to fit its line and the page's body; math and drawings come
                          as pictures; one Hangul cannot show is left out, and the report says so
Every run states its marks and its faces for all seven of Hangul's scripts, so a style of the
template never shows through. Nothing is written unless the file passes python-hwpx's own
validation and Hangul's open check.
"""
import collections
import contextlib
import dataclasses
import io
import itertools
import math
import threading
import unicodedata
import warnings
from pathlib import Path
from typing import Any

from .document.model import (
    DocumentModel, ListItem, PageBreak, PageSetup, Paragraph, Picture, Run, Table, read_document,
)
from .document.writing import base_run, bullet_label, check_hex, clean, level_source, list_definitions, text_run

# (the Latin face, the face of the other six scripts) by a run's face.
FACES = {"serif": ("Times New Roman", "함초롬바탕"), "sans": ("Arial", "함초롬돋움"),
         "mono": ("Consolas", "함초롬돋움")}
# The face Hangul draws a Latin face in where it has none, which Hangul for Mac lacks for Consolas.
SUBSTITUTES = {"Consolas": "Courier New"}
ALIGNS = {"left": "LEFT", "center": "CENTER", "right": "RIGHT", "justify": "JUSTIFY"}
# The line widths in mm Hangul offers; python-hwpx refuses any other.
BORDER_WIDTHS = (0.1, 0.12, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.7, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0)
CELL_VALIGNS = {"top": "TOP", "middle": "CENTER", "bottom": "BOTTOM"}
TABLE_ALIGNS = {"left": "LEFT", "center": "CENTER", "right": "RIGHT"}
# Hangul draws a table column at least its cells' side margins and this wide (HWPUNIT), as
# python-hwpx's COLUMN_FLOOR_EXTRA says; a test holds the two equal.
COLUMN_FLOOR_EXTRA = 283
HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
# The images that go into the hwpx as they are, by their first bytes, as python-hwpx tells them.
IMAGE_HEADS = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF87a", "gif"), (b"GIF89a", "gif"),
               (b"BM", "bmp"))
# The formats a browser draws, and TIFF, which Pillow decodes in-process, each read only as far
# as its header until the export decodes it: Pillow would hand an EPS or a PDF to Ghostscript,
# which a page's file can keep running forever, and decodes an ICO's whole picture as it opens
# it, before its size can be checked.
READ_FORMATS = ("PNG", "JPEG", "GIF", "BMP", "WEBP", "AVIF", "TIFF")
# The most pixels the export decodes to convert an image, well below Pillow's own limit against
# decompression bombs; an image passed as it is is not decoded and has no limit.
MAX_PIXELS = 40_000_000
NOT_AN_IMAGE = "not an image Hangul can show"
TOO_LARGE = f"larger than {MAX_PIXELS // 1_000_000} million pixels"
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


def _style(block: Paragraph) -> str:
    """The Hangul style a paragraph takes."""
    return f"개요 {block.heading}" if block.heading else "캡션" if block.caption else "바탕글"


def _numbered(item: ListItem) -> bool:
    """Whether Hangul numbers ``item``: an ordered item the page draws a marker for."""
    return item.ordered and item.format != "none"


class LeftOut(ValueError):
    """A picture the export leaves out; ``reason`` says why."""

    def __init__(self, reason: str):
        super().__init__(f"a picture of the document is {reason}")
        self.reason = reason


def _jpeg_whole(data: bytes) -> bool:
    """Whether a JPEG's markers run from its start to its end marker (EOI): each segment skipped
    by its length, and the coded data after a scan's header up to the next marker that is
    neither a stuffed byte nor a restart. Stray bytes before a marker are passed over, as libjpeg
    passes them. Nothing is decoded; a thumbnail inside a segment does not count, nor anything
    after the end (a phone's video)."""
    at = 2
    while True:
        at = data.find(b"\xff", at)
        if at < 0 or at + 1 >= len(data):
            return False
        marker = data[at + 1]
        if marker == 0xD9:
            return True
        if marker == 0xFF:
            at += 1
            continue
        if 0xD0 <= marker <= 0xD7 or marker in (0x00, 0x01):
            at += 2
            continue
        if at + 4 > len(data):
            return False
        at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
        if marker == 0xDA:
            while True:
                at = data.find(b"\xff", at)
                if at < 0 or at + 1 >= len(data):
                    return False
                if data[at + 1] != 0 and not 0xD0 <= data[at + 1] <= 0xD7:
                    break
                at += 2


def _gif_whole(data: bytes) -> bool:
    """Whether a GIF's blocks run from its header to its trailer (";"): the colour tables skipped
    by the sizes their flags give, and each extension's and picture's data by its sub-blocks'
    lengths up to the empty one. Bytes after the trailer do not matter."""
    def tables(flags: int) -> int:
        return 3 << ((flags & 7) + 1) if flags & 0x80 else 0

    if len(data) < 13:
        return False
    at = 13 + tables(data[10])
    while at < len(data):
        block = data[at]
        if block == 0x3B:
            return True
        if block == 0x21:
            at += 2
        elif block == 0x2C:
            if at + 10 > len(data):
                return False
            at += 10 + tables(data[at + 9]) + 1
        else:
            return False
        while at < len(data) and data[at]:
            at += 1 + data[at]
        at += 1
    return False


# Pillow's limit is one setting for the whole process.
_LIMIT = threading.Lock()


@contextlib.contextmanager
def _without_pillows_limit():
    """Pillow's own limit on pixels lifted while a picture's header is read: its JPEG reader
    stops there since 13.1, at 179 million pixels, and a 200 MP phone photo has more. What is
    decoded after is held to MAX_PIXELS."""
    from PIL import Image

    with _LIMIT:
        limit, Image.MAX_IMAGE_PIXELS = Image.MAX_IMAGE_PIXELS, None
        try:
            yield
        finally:
            Image.MAX_IMAGE_PIXELS = limit


def _passed_whole(data: bytes, name: str) -> bool:
    """Whether an image passed as it is holds all its bytes, checked without decoding its pixels:
    a PNG by Pillow's verify (its chunks and their checksums to IEND), a JPEG by its markers to
    its EOI, a GIF by its blocks to its trailer (";") and a BMP by its length against its header's file size.
    Each format's own Pillow reader takes the header, without Pillow's limit on pixels, which
    are not decoded here."""
    from PIL import BmpImagePlugin, GifImagePlugin, JpegImagePlugin, PngImagePlugin

    readers = {"png": PngImagePlugin.PngImageFile, "jpg": JpegImagePlugin.JpegImageFile,
               "gif": GifImagePlugin.GifImageFile, "bmp": BmpImagePlugin.BmpImageFile}
    with _without_pillows_limit():
        image = readers[name](io.BytesIO(data))
    with image:
        if name == "png":
            image.verify()
            return True
    if name == "jpg":
        return _jpeg_whole(data)
    if name == "gif":
        return _gif_whole(data)
    return len(data) >= int.from_bytes(data[2:6], "little")


def _turned(data: bytes, name: str) -> tuple[bytes, str]:
    """``data``, a PNG or a JPEG, as it is when it carries no EXIF orientation or orientation 1,
    else turned by it and written again in its format, with its colour profile and without the
    tag: Hangul ignores the tag and would stretch the stored pixels into the frame the page
    drew. A JPEG of more than MAX_PIXELS is decoded at a reduced scale (1/2, 1/4 or 1/8) so that
    what is decoded stays under the limit. A PNG over it is embedded as it is, since its tag can
    come after its pixels."""
    from PIL import ImageOps, JpegImagePlugin, PngImagePlugin

    # The format's own reader, as _passed_whole uses.
    reader = PngImagePlugin.PngImageFile if name == "png" else JpegImagePlugin.JpegImageFile
    try:
        with _without_pillows_limit():
            image = reader(io.BytesIO(data))
        with image:
            big = image.width * image.height > MAX_PIXELS
            if big and name == "png":
                return data, name
            if image.getexif().get(0x0112, 1) not in range(2, 9):
                return data, name
            if big:
                width, height = image.size
                for scale in (2, 4, 8):
                    if (width // scale) * (height // scale) <= MAX_PIXELS:
                        image.draft(image.mode, (width // scale, height // scale))
                        break
                else:
                    # No reduced scale fits: refused before any pixel is decoded.
                    raise LeftOut(TOO_LARGE)
                # The draft sets the size the decode will have.
                if image.width * image.height > MAX_PIXELS:
                    raise LeftOut(TOO_LARGE)
            image.load()
            out = io.BytesIO()
            ImageOps.exif_transpose(image).save(out, format="PNG" if name == "png" else "JPEG", quality=95,
                                                icc_profile=image.info.get("icc_profile"))
            return out.getvalue(), name
    except LeftOut:
        raise
    except Exception as error:
        raise LeftOut(NOT_AN_IMAGE) from error


def image_format(data: bytes) -> tuple[bytes, str]:
    """``data`` as an image Hangul shows, with its format: PNG, JPEG, GIF and BMP as they are once
    found whole, any other image of READ_FORMATS as PNG, turned as its EXIF orientation says, as
    the browser draws it. An image converted is read whole, so a cut-off one is refused too, and
    one of more than MAX_PIXELS is refused before it is read."""
    from PIL import Image, ImageOps

    for head, name in IMAGE_HEADS:
        if data.startswith(head):
            try:
                whole = _passed_whole(data, name)
            except Exception as error:
                raise LeftOut(NOT_AN_IMAGE) from error
            if not whole:
                raise LeftOut(NOT_AN_IMAGE)
            return _turned(data, name) if name in ("jpg", "png") else (data, name)
    Image.init()
    try:
        # MAX_PIXELS decides, so Pillow's warning, which comes as an error where warnings are
        # made errors, does not.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data), formats=[name for name in READ_FORMATS if name in Image.OPEN])
    except Image.DecompressionBombError as error:
        raise LeftOut(TOO_LARGE) from error
    except Exception as error:
        raise LeftOut(NOT_AN_IMAGE) from error
    with image:
        if image.width * image.height > MAX_PIXELS:
            raise LeftOut(TOO_LARGE)
        try:
            image.load()
            try:
                turned = ImageOps.exif_transpose(image)
            except Exception:
                # EXIF Pillow cannot read turns nothing, as the browser draws it.
                turned = image
            png = io.BytesIO()
            try:
                turned.save(png, format="PNG")
            except OSError:
                # A mode PNG does not hold (CMYK, floats) is drawn in RGBA.
                png = io.BytesIO()
                turned.convert("RGBA").save(png, format="PNG")
            return png.getvalue(), "png"
        except Exception as error:
            raise LeftOut(NOT_AN_IMAGE) from error


def _picture_size(picture: Picture, room: tuple[float, float]) -> tuple[int, int]:
    """The size in HWPUNIT of ``picture`` as the page draws it, scaled down, its shape kept, to
    fit ``room`` (width, height) points when it is wider or taller."""
    width, height = _pt(picture.width), _pt(picture.height)
    most_width, most_height = (math.floor(side * 100) for side in room)
    if width > most_width:
        width, height = most_width, round(height * most_width / width)
    if height > most_height:
        width, height = round(width * most_height / height), most_height
    return width, height


def _line_width(block: Paragraph, width: float) -> float:
    """The width in points of ``block``'s lines in a column ``width`` points wide."""
    return max(width - block.indent_left - block.indent_right, 1)


def _picture_room(block: Paragraph, width: float, height: float) -> tuple[float, float]:
    """The width and height in points a picture of ``block`` fits in a column ``width`` points
    wide and ``height`` high: its narrowest line, the first when that is indented; and the column
    less the space before and what Hangul's line takes beyond the picture, a fifth of its
    characters' size at 120 % (python-hwpx layout/_page_measure.py:_object_pitch)."""
    line = max([run.size for run in block.runs], default=0) * 0.2
    return (max(_line_width(block, width) - max(block.first_line, 0), 1),
            max(height - block.space_before - line, 1))


def _cell_frame(cell, margins) -> float:
    """The height in points of a cell's top and bottom margins and borders, of its ``margins``
    (left, right, top, bottom) in points."""
    return margins[2] + margins[3] + sum(border.width for side in ("top", "bottom")
                                         for border in [cell.borders.get(side)] if border)


def border_mm(points: float) -> float:
    """The line width Hangul offers nearest to a border of ``points`` points, the thinner of two
    as near."""
    mm = points * 25.4 / 72
    return min(BORDER_WIDTHS, key=lambda width: (abs(width - mm), width))


def normalized_table(table: Table) -> Table:
    """``table`` without the grid rows and columns in which no cell starts. python-hwpx removes
    those when it merges, as Hangul does, so the grid is made to agree first: a removed column's
    width goes to the column before it (to the first column kept, when it is a leading one), a span
    crossing a removed row or column shrinks by one, and a removed head row lowers the head."""
    covered = set()
    for cell in table.cells:
        if not (0 <= cell.row and cell.row + cell.rowspan <= table.rows
                and 0 <= cell.column and cell.column + cell.colspan <= len(table.widths)):
            raise ValueError("a cell reaches past the table's grid")
        for row in range(cell.row, cell.row + cell.rowspan):
            for column in range(cell.column, cell.column + cell.colspan):
                if (row, column) in covered:
                    raise ValueError(f"two cells of a table both take row {row}, column {column}")
                covered.add((row, column))
    rows = sorted({cell.row for cell in table.cells})
    columns = sorted({cell.column for cell in table.cells})
    widths = [0.0] * len(columns)
    for column, width in enumerate(table.widths if columns else []):
        widths[max(sum(kept <= column for kept in columns) - 1, 0)] += width

    def kept(lines: list[int], start: int, count: int) -> int:
        return sum(start <= line < start + count for line in lines)

    cells = [dataclasses.replace(cell, row=rows.index(cell.row), column=columns.index(cell.column),
                                 rowspan=kept(rows, cell.row, cell.rowspan),
                                 colspan=kept(columns, cell.column, cell.colspan)) for cell in table.cells]
    return dataclasses.replace(table, widths=widths, rows=len(rows), cells=cells,
                               header_rows=kept(rows, 0, table.header_rows))


def _fitted_widths(widths: list[int], floor: int) -> list[int]:
    """``widths`` (HWPUNIT) with every column at least ``floor``: what a narrow column gains, the
    widest columns give, never below ``floor``, so the total stays when it can hold them all."""
    total = max(sum(widths), floor * len(widths))
    widths = [max(width, floor) for width in widths]
    excess = sum(widths) - total
    while excess > 0:
        top = max(widths)
        widest = [index for index, width in enumerate(widths) if width == top]
        below = max([width for width in widths if width < top] + [floor])
        cut = min(excess, (top - below) * len(widest))
        for order, index in enumerate(widest):
            widths[index] -= cut // len(widest) + (order < cut % len(widest))
        excess -= cut
    return widths


def _paragraph_height(block: Paragraph, width: float, base: Run, height: float) -> float:
    """About how tall, in points, Hangul draws ``block`` at ``width`` points, its pictures fitted
    to a column ``height`` points high: its space before and its lines at the pitch the writer
    sets, the text wrapped at an average advance of 0.55 em, a full em for a wide (CJK)
    character, a picture as wide and tall as it is written, and a new line at each line break."""
    runs = [run for run in block.runs if clean(run.text) or run.picture is not None] or [base]
    fit = _picture_room(block, width, height)
    width = _line_width(block, width)
    pitch = max([block.line_height or 0] + [_picture_size(run.picture, fit)[1] / 100 if run.picture
                                            else run.size * 1.2 for run in runs])
    lines = [0.0]
    for run in runs:
        if run.picture is not None:
            lines[-1] += _picture_size(run.picture, fit)[0] / 100
        for char in clean(run.text):
            if char == "\n":
                lines.append(0.0)
            else:
                lines[-1] += run.size * (1.0 if unicodedata.east_asian_width(char) in "WF" else 0.55)
    return block.space_before + pitch * sum(max(1, math.ceil(line / width)) for line in lines)


def _row_heights(model: Table, widths: list[float], margins, base: Run, body: float) -> list[float]:
    """About how tall, in points, Hangul draws each row of ``model`` with its columns ``widths``
    points wide and its cells' ``margins`` (left, right, top, bottom) in points on a page whose
    body is ``body`` points high: each row as tall as its tallest cell, a cell spanning rows
    shared out over them."""
    left, right = margins[:2]
    rows = [0.0] * model.rows
    for cell in model.cells:
        width = sum(widths[cell.column:cell.column + cell.colspan]) - left - right
        frame = _cell_frame(cell, margins)
        height = frame + sum(_paragraph_height(block, width, base, body - frame)
                             for block in cell.paragraphs or [Paragraph([])])
        for row in range(cell.row, cell.row + cell.rowspan):
            rows[row] = max(rows[row], height / cell.rowspan)
    return rows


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

    def __init__(self, doc, base: Run, width: float, height: float):
        self.doc = doc
        # The page's body in points.
        self.width = width
        self.height = height
        self.run_shapes: dict[tuple, str] = {}
        self.paragraph_shapes: dict[tuple, str] = {}
        # The binary item of each picture's bytes, or the LeftOut saying why Hangul cannot show
        # them; the item of each image's bytes as stored; the pictures written; and how many
        # are left out for each reason.
        self.images: dict[bytes, Any] = {}
        self.stored: dict[bytes, Any] = {}
        self.pictures = 0
        self.left_out: collections.Counter[str] = collections.Counter()
        # The body's face, colour and size, for a paragraph that has no runs of its own.
        self.base_run = base
        self.base = self.run_shape(base)

    def run_shape(self, run: Run) -> str:
        if run.face not in FACES:
            raise ValueError(f'a run set in "{run.face}" has no Hangul face; the export knows {", ".join(FACES)}')
        color = "#" + check_hex(run.color, "a run's")
        key = (run.bold, run.italic, run.underline, color, run.size, run.face, run.sup, run.sub)
        if key not in self.run_shapes:
            latin, other = FACES[run.face]
            if latin in SUBSTITUTES:
                self.doc.styles.ensure_font(latin, lang="LATIN", subst_face=SUBSTITUTES[latin], subst_type="TTF")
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
        # Hangul's word (어절) unit is breakNonLatinWord="BREAK_WORD"; "KEEP_WORD" is its character unit.
        key = (style, block.align, tuple(margins.values()), spacing, keep, tab_pr,
               tuple(heading.values()) if heading else None)
        if key not in self.paragraph_shapes:
            self.paragraph_shapes[key] = self.doc.styles.ensure_paragraph_format(
                base_para_pr_id_ref=self.doc.styles.resolve(style).para_pr_id_ref,
                alignment=ALIGNS[block.align], margins=margins, line_spacing=LineSpacing(*spacing),
                break_setting={"break_non_latin_word": "BREAK_WORD", "keep_with_next": keep},
                tab_pr_id_ref=tab_pr, heading=heading)
        return self.paragraph_shapes[key]

    def add(self, block: Paragraph, tab_pr: str | None = None, heading: dict[str, str] | None = None,
            fit: tuple[float, float] | None = None):
        """A new body paragraph holding ``block``, whose pictures fit ``fit`` (width, height)
        points, by default its own room on the page. Only a paragraph made with its run takes the
        line holding the section settings when it is the first."""
        style = _style(block)
        paragraph = self.doc.add_paragraph("", style=style,
                                           para_pr_id_ref=self.paragraph_shape(block, style, tab_pr, heading))
        self.fill(paragraph, block.runs, _picture_room(block, self.width, self.height) if fit is None else fit)
        return paragraph

    def add_table(self, model: Table):
        """A table in a paragraph of its own; None for a table with no cells. It is set in its
        line as a character, unless it may be taller than half the page's body: then it flows
        across pages, split between rows and, inside a row, between its lines, since Hangul cuts
        off a table set as a character that is taller than the page."""
        from hwpx.objects import CellMargins, LineSpacing, LineSpacingType

        if model.align not in TABLE_ALIGNS:
            raise ValueError(f'a table aligned "{model.align}" has no Hangul alignment; the export '
                             f'knows {", ".join(TABLE_ALIGNS)}')
        model = normalized_table(model)
        if not model.cells:
            return None
        # The line holding the table is as tall as the table and stands where the page puts it.
        key = ("table", model.align, model.space_before)
        if key not in self.paragraph_shapes:
            self.paragraph_shapes[key] = self.doc.styles.ensure_paragraph_format(
                base_para_pr_id_ref=self.doc.styles.resolve("바탕글").para_pr_id_ref,
                alignment=TABLE_ALIGNS[model.align],
                margins={"left": 0, "right": 0, "intent": 0, "prev": _pt(model.space_before), "next": 0},
                line_spacing=LineSpacing(LineSpacingType.PERCENT, 100))
        margins = None
        if model.cell_margins is not None:
            top, right, bottom, left = (_pt(value) for value in model.cell_margins)
            margins = CellMargins(left=left, right=right, top=top, bottom=bottom)
        # The table and every grid position the model leaves empty draw no line.
        none = self.doc.styles.ensure_border_fill(sides=dict.fromkeys(("top", "right", "bottom", "left")))
        widths = [_pt(width) for width in model.widths]
        table = self.doc.add_table(model.rows, len(widths), width=max(sum(widths), COLUMN_FLOOR_EXTRA * len(widths)),
                                   treat_as_char=True, page_split="CELL", border_fill_id_ref=none,
                                   para_pr_id_ref=self.paragraph_shapes[key], char_pr_id_ref=self.base,
                                   in_margins=margins)
        # Hangul draws a column no narrower than its cells' side margins and 283. A narrower one
        # is widened from the widest; when all of them cannot be, the side margins come down.
        inner = table.in_margins
        side_margins = inner.left + inner.right
        if side_margins and (side_margins + COLUMN_FLOOR_EXTRA) * len(widths) > sum(widths):
            room = max(sum(widths) // len(widths) - COLUMN_FLOOR_EXTRA, 0)
            table.set_in_margins(left=inner.left * room // side_margins, right=inner.right * room // side_margins)
            inner = table.in_margins
        widths = _fitted_widths(widths, inner.left + inner.right + COLUMN_FLOOR_EXTRA)
        for column, width in enumerate(widths):
            table.set_column_width(column, width)
        padding = (inner.left / 100, inner.right / 100, inner.top / 100, inner.bottom / 100)
        for cell in model.cells:
            if cell.rowspan > 1 or cell.colspan > 1:
                table.merge_cells(cell.row, cell.column, cell.row + cell.rowspan - 1,
                                  cell.column + cell.colspan - 1)
        covered = set()
        for cell in model.cells:
            sides = {side: None if border is None else {"type": "SOLID", "width_mm": border_mm(border.width),
                                                        "color": "#" + check_hex(border.color, "a border's")}
                     for side in ("top", "right", "bottom", "left") for border in [cell.borders.get(side)]}
            fill = "#" + check_hex(cell.fill, "a cell's fill") if cell.fill else None
            table.set_cell_border_fill(cell.row, cell.column,
                                       self.doc.styles.ensure_border_fill(sides=sides, fill_color=fill))
            target = table.cell(cell.row, cell.column)
            target.vertical_alignment = CELL_VALIGNS[cell.valign]
            # A cell without any paragraph holds an empty line in the body's shape.
            self.fill_paragraphs(target, cell.paragraphs or [Paragraph([])], (
                (sum(widths[cell.column:cell.column + cell.colspan]) - inner.left - inner.right) / 100,
                self.height - _cell_frame(cell, padding)))
            covered.update((row, column) for row in range(cell.row, cell.row + cell.rowspan)
                           for column in range(cell.column, cell.column + cell.colspan))
        for row in range(model.rows):
            for column in range(len(model.widths)):
                if (row, column) not in covered:
                    self.fill_paragraphs(table.cell(row, column), [Paragraph([])],
                                         ((widths[column] - inner.left - inner.right) / 100, self.height))
        # The head is the rows above the lowest line under a head row that no cell crosses.
        head = model.header_rows
        while head and any(cell.row < head < cell.row + cell.rowspan for cell in model.cells):
            head -= 1
        rows = _row_heights(model, [width / 100 for width in widths], padding, self.base_run, self.height)
        # Hangul cannot split a table whose head covers every row, or whose head and first body
        # row do not fit a page: it moves the table whole and cuts off its foot. Such a head is
        # not repeated, and its rows are not marked.
        if head and (head >= model.rows or sum(rows[:head + 1]) > self.height):
            head = 0
        if head:
            table.set_header_rows(head)
        if model.space_before + sum(rows) > self.height / 2:
            table.treat_as_char = False
        return table

    def fill_paragraphs(self, holder, paragraphs: list[Paragraph], room: tuple[float, float],
                        style: str | None = None) -> None:
        """``paragraphs`` set as body paragraphs are into a cell, a header or a footer python-hwpx
        made, whose first paragraph it already holds; each in its own style, or in ``style``
        when given, its pictures fitted to ``room`` (width, height) points as one paragraph
        alone would take them."""
        for index, block in enumerate(paragraphs):
            name = style or _style(block)
            shape = self.paragraph_shape(block, name)
            if index == 0:
                paragraph = holder.paragraphs[0]
                paragraph.style_id_ref = self.doc.styles.resolve(name).id
                paragraph.para_pr_id_ref = shape
            else:
                paragraph = holder.add_paragraph("", style=name, para_pr_id_ref=shape)
            self.fill(paragraph, block.runs, _picture_room(block, *room))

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
        # The text, and a picture in it, starts after the head, where the page starts it.
        return self.add(dataclasses.replace(block, indent_left=block.indent_left + block.first_line, first_line=0),
                        heading=heading, fit=_picture_room(block, self.width, self.height))

    def image(self, data: bytes):
        """The binary item showing ``data``, embedded once for the same bytes as stored, so an
        image converted to the bytes of another shares its item; the LeftOut saying why when
        Hangul cannot show it."""
        if data not in self.images:
            try:
                shown, name = image_format(data)
            except LeftOut as refused:
                self.images[data] = refused
            else:
                if shown not in self.stored:
                    self.stored[shown] = self.doc.media.add_image(shown, name)
                self.images[data] = self.stored[shown]
        return self.images[data]

    def fill(self, paragraph, runs: list[Run], fit: tuple[float, float]) -> None:
        """Write ``runs`` into a paragraph python-hwpx made, its pictures fitted to ``fit``
        (width, height) points. python-hwpx starts every paragraph it makes (in the body, a
        cell, a header or a footer) with an empty run in 바탕글's shape: that run goes once a run
        is written, and in a paragraph left without one it takes the body's shape, so an empty
        line is as tall as the text around it."""
        empty = [run for run in paragraph.runs if run.text == "" and run.is_plain_text]
        # A run with no text once cleaned is not written, nor a link holding only such runs; a
        # picture Hangul cannot show is left out, and the report counts it.
        kept = []
        for run in runs:
            shown = None if run.picture is None else self.image(run.picture.data)
            if isinstance(shown, LeftOut):
                self.left_out[shown.reason] += 1
            elif clean(run.text) or run.picture is not None or run.field:
                kept.append(run)
        runs = kept
        for link, group in itertools.groupby(runs, key=lambda run: clean(run.link or "").strip()):
            # A link to a place in the page, or one with no address, has no file for Hangul to
            # open; its runs stay plain.
            if link and not link.startswith("#"):
                self.add_link(paragraph, link, list(group), fit)
            else:
                for run in group:
                    self.add_run(paragraph, run, fit)
        if runs:
            for run in empty:
                run.remove()
        elif empty:
            for run in empty:
                run.char_pr_id_ref = self.base
        else:
            paragraph.add_run("", char_pr_id_ref=self.base)

    def add_run(self, paragraph, run: Run, fit: tuple[float, float]):
        """The hp:run element written at the end of ``paragraph`` for ``run``: its text, its
        picture set in the line as a character, fitted to ``fit`` (width, height) points, or for a
        field Hangul's own number, which Hangul counts itself, in place of the text the page shows."""
        if run.field:
            element = paragraph.add_run("", char_pr_id_ref=self.run_shape(run)).element
            paragraph.add_auto_number(run.field)
            if element.find(f"{{{HP}}}ctrl/{{{HP}}}autoNum") is None:
                raise RuntimeError("python-hwpx no longer writes an automatic number into the run just made")
            return element
        if run.picture is not None:
            picture_width, picture_height = _picture_size(run.picture, fit)
            picture = paragraph.add_picture(self.image(run.picture.data), width=picture_width, height=picture_height,
                                            treat_as_char=True, char_pr_id_ref=self.run_shape(run))
            self.pictures += 1
            if run.picture.source:
                from .received.insert import tell

                tell(picture.element, None, clean(run.picture.source))
            return picture.element.getparent()
        # python-hwpx writes "\n" and "\t" as hp:lineBreak and hp:tab.
        return paragraph.add_run(clean(run.text), char_pr_id_ref=self.run_shape(run)).element

    def add_link(self, paragraph, url: str, runs: list[Run], fit: tuple[float, float]) -> None:
        """One hyperlink field around ``runs``. python-hwpx writes a link's own text straight
        into its hp:t, where a line break or a tab would be lost, so the field is made empty, the
        runs are written as any other and moved in before its end, and its empty text run goes."""
        shape = self.run_shape(runs[0])
        paragraph.add_hyperlink(url, "", char_pr_id_ref=shape, field_char_pr_id_ref=shape)
        *_, text, end = paragraph.runs
        if end.element.find(f"{{{HP}}}ctrl/{{{HP}}}fieldEnd") is None:
            raise RuntimeError("python-hwpx no longer ends a hyperlink with a run holding its hp:fieldEnd")
        for run in runs:
            end.element.addprevious(self.add_run(paragraph, run, fit))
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
        edges = page_margins(page)
        doc.page.set_margins(**edges)
        # Headings carry only the numbers the page wrote into their text, and no room for one.
        doc.styles.ensure_outline_styles()
        outline = doc.sections[0].properties.outline_shape_id_ref
        for level in range(1, 11):
            doc.styles.set_numbering_level(outline, level, text="", text_offset=0)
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

        # The page's body in points, which the page's margins bound.
        body = (page.height - page.top - page.bottom) * 72 / 25.4
        writer = _Writer(doc, base_run(blocks), (page.width - page.left - page.right) * 72 / 25.4, body)
        paragraphs = 0
        tables = []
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
                table = writer.add_table(block)
                if table is None:
                    continue
                if not started:
                    # Hangul ignores hideFirstEmptyLine, so the table stands in the paragraph
                    # that holds the section settings, as Hangul writes it, not after an empty one.
                    line = table.paragraph.element
                    first = line.getparent().find(f"{{{HP}}}p")
                    first.append(table.element.getparent())
                    for name in ("paraPrIDRef", "styleIDRef"):
                        first.set(name, line.get(name))
                    line.getparent().remove(line)
                tables.append((table, block))
                paragraph = table.paragraph
            elif isinstance(block, ListItem):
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
        # Made once the page is set, so each area is the body's width and its own height. A
        # picture fits that height, unless it leaves less than a line of the story's own text: then a
        # logo would shrink to nothing, so it fits the body's height as a body picture does. A page
        # number is an hp:autoNum in its run; doc.page.set_page_number would add a second control.
        for story, area, make in ((model.header, edges["header"] / 100, doc.page.set_header),
                                  (model.footer, edges["footer"] / 100, doc.page.set_footer)):
            if story:
                line = max((run.size for paragraph in story for run in paragraph.runs), default=Run().size) * 1.2
                height = area if area >= line else writer.height
                writer.fill_paragraphs(make(text=""), story, (writer.width, height), style="머리말")
        # python-hwpx's own check flows any table the writer's estimate kept in its line and that
        # its lower bound still finds taller than the page; a flowing table takes its alignment
        # from its own position, not its line's.
        doc.tables.fix_page_overflow()
        for table, block in tables:
            table.alignment = TABLE_ALIGNS[block.align]

        issues = doc.validate().issues
        if issues:
            raise ValueError(f"the hwpx failed validation: {issues}")
        data = doc.to_bytes()
    # Looked up at call time, so a test can stand in for it.
    report = hwpx.validate_editor_open_safety(data)
    if report.blocking_package_errors or not report.reopen_ok:
        raise ValueError(f"the hwpx failed Hangul's open check: "
                         f"{report.blocking_package_errors or report.reopen_error}")
    out_path.write_bytes(data)
    result = {"path": str(out_path), "paragraphs": paragraphs, "lists": lists, "tables": len(tables),
              "pictures": writer.pictures}
    if writer.left_out:
        result["notes"] = [f"{count} {'picture was' if count == 1 else 'pictures were'} left out: {reason}"
                           for reason, count in writer.left_out.items()]
    return result


def export_hwpx(html_url: str, out_path: Path, project_dir: Path) -> dict[str, Any]:
    """The built document at *html_url* written as an hwpx at *out_path*. A page that cannot
    be read, or a file that fails the check, raises before anything is written. The server
    writes beside the target and moves the file over it (``_written_whole``), for hwpx and
    docx alike."""
    model = read_document(html_url, project_dir)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    return write_hwpx(model, out_path)
