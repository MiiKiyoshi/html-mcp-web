import io
import math
import os
import re
import zipfile
from pathlib import Path

import pytest

docx = pytest.importorskip("docx")

from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.shared import Pt, RGBColor  # noqa: E402

from html_mcp_web.docx_export import write_docx  # noqa: E402
from html_mcp_web.document.model import (  # noqa: E402
    Border, Cell, DocumentModel, ListItem, PageBreak, PageSetup, Paragraph, Picture, Run, Table, read_document,
)
from tests.documents import (  # noqa: E402
    DOCUMENT_BODY, build_document, call, png_bytes, read_built, save_png, serve_project,
)
from tests.html_chrome import needs_browser  # noqa: E402


def written(tmp_path: Path, model: DocumentModel):
    out = tmp_path / "out.docx"
    write_docx(model, out)
    return docx.Document(str(out))


def test_the_page_is_a4_with_word_margins(tmp_path):
    document = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("Text")])]))
    sectPr = document.sections[0]._sectPr
    size = sectPr.find(qn("w:pgSz"))
    assert size.get(qn("w:w")) == "11906"
    assert size.get(qn("w:h")) == "16838"
    margins = sectPr.find(qn("w:pgMar"))
    for side in ("top", "right", "bottom", "left"):
        assert margins.get(qn(f"w:{side}")) == "1440"
    assert margins.get(qn("w:header")) == "720"
    assert margins.get(qn("w:footer")) == "720"


def test_headings_and_captions_take_word_styles_and_the_page_look(tmp_path):
    document = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("Head", bold=True, size=14)], heading=2),
        Paragraph([Run("Body text")], align="justify", line_height=16.5, space_before=6),
        Paragraph([Run("Caption text", size=9)], caption=True),
    ]))
    head, body, caption = document.paragraphs
    assert head.style.name == "Heading 2"
    run = head.runs[0]
    assert run.font.size == Pt(14)
    assert run.font.bold is True
    assert run.font.color.rgb == RGBColor(0, 0, 0)
    assert caption.style.name == "Caption"
    assert body.alignment == WD_ALIGN_PARAGRAPH.JUSTIFY
    spacing = body._p.pPr.find(qn("w:spacing"))
    assert spacing.get(qn("w:line")) == "330"
    assert spacing.get(qn("w:lineRule")) == "atLeast"
    assert spacing.get(qn("w:before")) == "120"
    assert spacing.get(qn("w:after")) == "0"


def test_runs_keep_their_marks(tmp_path):
    url = "https://example.com/a?b=1&c=2"
    document = written(tmp_path, DocumentModel(blocks=[Paragraph([
        Run("bold", bold=True), Run("italic", italic=True), Run("under", underline=True),
        Run("up", sup=True), Run("down", sub=True), Run("small red", size=10.5, color="C00000"),
        Run("link", link=url),
    ])]))
    paragraph = document.paragraphs[0]
    runs = {run.text: run for run in paragraph.runs}
    assert runs["bold"].bold is True and runs["italic"].bold is False
    assert runs["italic"].italic is True and runs["bold"].italic is False
    assert runs["under"].underline is True and runs["bold"].underline is False
    assert runs["up"].font.superscript is True
    assert runs["down"].font.subscript is True
    assert runs["small red"].font.size == Pt(10.5)
    assert runs["small red"].font.color.rgb == RGBColor(0xC0, 0, 0)
    links = paragraph._p.findall(qn("w:hyperlink"))
    assert len(links) == 1
    assert "".join(t.text for t in links[0].iter(qn("w:t"))) == "link"
    rel = document.part.rels[links[0].get(qn("r:id"))]
    assert rel.is_external
    assert rel.target_ref == url


def test_a_link_inside_the_document_is_written_as_plain_runs(tmp_path):
    """A link to a place in the page has no file for Word to open: its runs keep the page's
    look and stand outside any hyperlink."""
    document = written(tmp_path, DocumentModel(blocks=[Paragraph([
        Run("see "), Run("below", link="#later", color="0000EE", underline=True)])]))
    paragraph = document.paragraphs[0]
    assert paragraph._p.findall(qn("w:hyperlink")) == []
    assert paragraph.text == "see below"
    below = paragraph.runs[-1]
    assert below.underline is True and below.font.color.rgb == RGBColor(0, 0, 0xEE)
    assert not any(rel.reltype.endswith("/hyperlink") for rel in document.part.rels.values())


def test_every_run_names_its_east_asian_face(tmp_path):
    serif = Paragraph([Run("serif 한글")])
    document = written(tmp_path, DocumentModel(
        blocks=[
            serif,
            Paragraph([Run("sans", face="sans")]),
            Table(widths=[100], rows=1, cells=[Cell(0, 0, [Paragraph([Run("cell")])])]),
            ListItem(Paragraph([Run("item")]), list_id=1, level=0, ordered=False, format="disc"),
        ],
        footer=[Paragraph([Run("foot")])],
        lang="ko",
    ))
    serif_runs = [document.paragraphs[0].runs[0], document.tables[0].cell(0, 0).paragraphs[0].runs[0],
                  document.paragraphs[-1].runs[0], document.sections[0].footer.paragraphs[0].runs[0]]
    assert [run.text for run in serif_runs] == ["serif 한글", "cell", "item", "foot"]
    for run in serif_runs:
        fonts = run._r.rPr.rFonts
        assert fonts.get(qn("w:ascii")) == "Times New Roman"
        assert fonts.get(qn("w:eastAsia")) == "Batang"
    fonts = document.paragraphs[1].runs[0]._r.rPr.rFonts
    assert fonts.get(qn("w:ascii")) == "Arial"
    assert fonts.get(qn("w:eastAsia")) == "Malgun Gothic"
    lang = document.styles["Normal"].element.rPr.find(qn("w:lang"))
    assert lang.get(qn("w:eastAsia")) == "ko-KR"


def _abstract_level(document, num_id: str, level: int):
    numbering = document.part.numbering_part.element
    num = next(n for n in numbering.findall(qn("w:num")) if n.get(qn("w:numId")) == num_id)
    abstract_id = num.find(qn("w:abstractNumId")).get(qn("w:val"))
    abstract = next(a for a in numbering.findall(qn("w:abstractNum"))
                    if a.get(qn("w:abstractNumId")) == abstract_id)
    lvl = next(lv for lv in abstract.findall(qn("w:lvl")) if lv.get(qn("w:ilvl")) == str(level))
    return {name: lvl.find(qn(f"w:{name}")).get(qn("w:val")) for name in ("start", "numFmt", "lvlText")}


def _num_id(paragraph) -> str:
    return paragraph._p.pPr.find(qn("w:numPr")).find(qn("w:numId")).get(qn("w:val"))


@pytest.mark.parametrize("css, word", [("hangul", "ganada"), ("hangul-consonant", "chosung")])
def test_lists_number_through_their_own_definitions(tmp_path, css, word):
    def item(text, list_id, level, ordered, fmt, start=1):
        return ListItem(Paragraph([Run(text)], indent_left=36, first_line=-18),
                        list_id=list_id, level=level, ordered=ordered, format=fmt, start=start)

    document = written(tmp_path, DocumentModel(blocks=[
        item("one", 7, 0, True, "decimal", 3),
        item("one a", 7, 1, True, css),
        Paragraph([Run("between")]),
        item("two", 7, 0, True, "decimal", 3),
        item("dot", 9, 0, False, "disc"),
        item("dot two", 9, 0, False, "disc"),
    ]))
    paragraphs = {p.text: p for p in document.paragraphs}
    seven = {_num_id(paragraphs[t]) for t in ("one", "two")}
    nine = {_num_id(paragraphs[t]) for t in ("dot", "dot two")}
    assert len(seven) == 1 and len(nine) == 1 and seven != nine
    (seven_id,), (nine_id,) = seven, nine
    assert _abstract_level(document, seven_id, 0) == {"start": "3", "numFmt": "decimal", "lvlText": "%1."}
    level_one = _abstract_level(document, _num_id(paragraphs["one a"]), 1)
    assert (level_one["numFmt"], level_one["lvlText"]) == (word, "%2.")
    level_bullet = _abstract_level(document, nine_id, 0)
    assert (level_bullet["numFmt"], level_bullet["lvlText"]) == ("bullet", "•")
    ind = paragraphs["one"]._p.pPr.find(qn("w:ind"))
    assert ind.get(qn("w:left")) == "720"
    assert ind.get(qn("w:hanging")) == "360"


def _abstract_id(document, num_id: str) -> str:
    numbering = document.part.numbering_part.element
    num = next(n for n in numbering.findall(qn("w:num")) if n.get(qn("w:numId")) == num_id)
    return num.find(qn("w:abstractNumId")).get(qn("w:val"))


def test_each_nested_list_takes_its_own_format_and_starts_again(tmp_path):
    """Bullets under the first item and numbered steps under the second are two lists of
    their own in Word, each starting at its own first number, while the top list counts on
    through them."""
    def item(text, level, ordered, fmt):
        return ListItem(Paragraph([Run(text)]), list_id=4, level=level, ordered=ordered, format=fmt)

    document = written(tmp_path, DocumentModel(blocks=[
        item("first", 0, True, "decimal"),
        item("point", 1, False, "disc"),
        item("point two", 1, False, "disc"),
        item("second", 0, True, "decimal"),
        item("step", 1, True, "lower-alpha"),
        item("step two", 1, True, "lower-alpha"),
        item("third", 0, True, "decimal"),
    ]))
    ids = {p.text: _num_id(p) for p in document.paragraphs}
    assert ids["first"] == ids["second"] == ids["third"]
    assert ids["point"] == ids["point two"] and ids["step"] == ids["step two"]
    assert len({ids["first"], ids["point"], ids["step"]}) == 3
    # Each nested list counts in a definition of its own, so the top list's count goes on.
    assert len({_abstract_id(document, ids[t]) for t in ("first", "point", "step")}) == 3
    assert _abstract_level(document, ids["point"], 1) == {"start": "1", "numFmt": "bullet", "lvlText": "•"}
    assert _abstract_level(document, ids["step"], 1) == {"start": "1", "numFmt": "lowerLetter", "lvlText": "%2."}
    assert _abstract_level(document, ids["first"], 0) == {"start": "1", "numFmt": "decimal", "lvlText": "%1."}


def test_tables_keep_merges_widths_borders_and_head(tmp_path):
    rule = Border(1.0, "000000")
    cells = [
        Cell(0, 0, [Paragraph([Run("tall")])], rowspan=2,
             borders={"top": rule, "right": None, "bottom": None, "left": None}, fill="EEEEEE", valign="middle"),
        Cell(0, 1, [Paragraph([Run("wide")])], colspan=2),
        Cell(1, 1, [Paragraph([Run("b1")])]),
        Cell(1, 2, [Paragraph([Run("b2")])]),
        Cell(2, 0, [Paragraph([Run("c0")])]),
        Cell(2, 1, [Paragraph([Run("c1")])]),
        Cell(2, 2, [Paragraph([Run("c2")])]),
    ]
    document = written(tmp_path, DocumentModel(blocks=[
        Table(widths=[72, 144, 144], rows=3, cells=cells, header_rows=1)]))
    table = document.tables[0]
    grid = table._tbl.tblGrid.findall(qn("w:gridCol"))
    assert [g.get(qn("w:w")) for g in grid] == ["1440", "2880", "2880"]
    assert table.cell(0, 0)._tc is table.cell(1, 0)._tc
    assert table.cell(0, 1)._tc is table.cell(0, 2)._tc
    tcPr = table.cell(0, 0)._tc.tcPr
    borders = tcPr.find(qn("w:tcBorders"))
    top = borders.find(qn("w:top"))
    assert (top.get(qn("w:val")), top.get(qn("w:sz")), top.get(qn("w:color"))) == ("single", "8", "000000")
    assert borders.find(qn("w:right")).get(qn("w:val")) == "nil"
    assert tcPr.find(qn("w:shd")).get(qn("w:fill")) == "EEEEEE"
    # The tall cell's text stands in its middle, and a cell set at the top states nothing.
    assert [element.tag for element in tcPr][-2:] == [qn("w:shd"), qn("w:vAlign")]
    assert tcPr.find(qn("w:vAlign")).get(qn("w:val")) == "center"
    assert table.cell(2, 0)._tc.tcPr.find(qn("w:vAlign")) is None
    assert table.rows[0]._tr.trPr.find(qn("w:tblHeader")) is not None
    assert table.rows[1]._tr.trPr is None or table.rows[1]._tr.trPr.find(qn("w:tblHeader")) is None
    texts = [[table.cell(r, c).text for c in range(3)] for r in range(3)]
    assert texts == [["tall", "wide", "wide"], ["tall", "b1", "b2"], ["c0", "c1", "c2"]]


def test_pictures_are_embedded_at_their_drawn_size(tmp_path):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (30, 15), (200, 30, 30)).save(buffer, format="PNG")
    document = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run(picture=Picture(buffer.getvalue(), 72, 36))], align="center")]))
    shape = document.inline_shapes[0]
    assert shape.width == Pt(72)
    assert shape.height == Pt(36)


def image(fmt: str, size=(30, 15)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, 200).save(buffer, format=fmt)
    return buffer.getvalue()


def embedded(document) -> list[tuple[str, bytes]]:
    """The content type and bytes of each picture the body shows, in order."""
    part = document.part
    return [(part.related_parts[blip.get(qn("r:embed"))].content_type, part.related_parts[blip.get(qn("r:embed"))].blob)
            for blip in part.element.iter(qn("a:blip"))]


def test_a_webp_picture_is_embedded_as_png(tmp_path):
    from PIL import Image

    out = tmp_path / "out.docx"
    report = write_docx(DocumentModel(blocks=[Paragraph([Run(picture=Picture(image("WEBP"), 30, 15))])]), out)
    ((content_type, data),) = embedded(docx.Document(str(out)))
    assert content_type == "image/png"
    with Image.open(io.BytesIO(data)) as picture:
        assert (picture.format, picture.size) == ("PNG", (30, 15))
    assert report["pictures"] == 1
    assert "notes" not in report


def cmyk_jpeg() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("CMYK", (30, 15), (0, 50, 100, 0)).save(buffer, format="JPEG")
    return buffer.getvalue()


def turned_jpeg() -> bytes:
    from PIL import Image

    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = io.BytesIO()
    Image.new("RGB", (30, 15), 200).save(buffer, format="JPEG", exif=exif.tobytes())
    return buffer.getvalue()


@pytest.mark.parametrize("make", [lambda: image("JPEG"), cmyk_jpeg, turned_jpeg, lambda: image("GIF"),
                                  lambda: image("BMP"), lambda: image("TIFF")],
                         ids=["jpeg", "cmyk-jpeg", "turned-jpeg", "gif", "bmp", "tiff"])
def test_every_picture_the_hwpx_export_keeps_reaches_word(tmp_path, make):
    out = tmp_path / "out.docx"
    report = write_docx(DocumentModel(blocks=[Paragraph([Run(picture=Picture(make(), 30, 15))])]), out)
    assert report["pictures"] == 1 and "notes" not in report
    assert len(embedded(docx.Document(str(out)))) == 1


def test_a_picture_word_cannot_show_is_left_out_with_a_note(tmp_path):
    broken = image("PNG")[:40]
    out = tmp_path / "out.docx"
    report = write_docx(DocumentModel(blocks=[
        Paragraph([Run("a"), Run(picture=Picture(broken, 30, 15)), Run("b")]),
        Paragraph([Run(picture=Picture(b"not an image", 30, 15))]),
        Paragraph([Run("see "), Run(picture=Picture(broken, 30, 15), link="https://example.com/")]),
        Paragraph([Run(picture=Picture(image("PNG"), 30, 15))]),
    ]), out)
    document = docx.Document(str(out))
    around, alone, linked, shown = document.paragraphs
    assert around.text == "ab"
    assert alone.text == "" and alone.runs == []
    assert linked._p.findall(qn("w:hyperlink")) == []
    assert len(document.inline_shapes) == 1 and len(list(shown._p.iter(qn("a:blip")))) == 1
    assert report["pictures"] == 1
    assert report["notes"] == ["3 pictures were left out: not an image Word can show"]


BODY = (210 - 2 * 25.4) * 72 / 25.4
BODY_HEIGHT = (297 - 2 * 25.4) * 72 / 25.4


def test_a_picture_larger_than_the_page_is_scaled_to_its_text_width_and_body(tmp_path):
    """A picture keeps its shape and fits the width of its lines and the page's body less its
    line, as in the hwpx export."""
    wide = Run(picture=Picture(image("PNG"), 2000, 1000))
    tall = Run(picture=Picture(image("PNG"), 300, 3000))
    document = written(tmp_path, DocumentModel(blocks=[
        Paragraph([wide]), Paragraph([wide], indent_left=36),
        ListItem(Paragraph([wide], indent_left=36, first_line=-18), list_id=1, level=0, ordered=True,
                 format="decimal"),
        Paragraph([tall])]))
    sizes = [(shape.width, shape.height) for shape in document.inline_shapes]

    def fitted(width: float, height: float, line: float, room: float) -> tuple[int, int]:
        width, height = width * 100, height * 100
        most_width, most_height = math.floor(line * 100), math.floor(room * 100)
        if width > most_width:
            width, height = most_width, round(height * most_width / width)
        if height > most_height:
            width, height = round(width * most_height / height), most_height
        return Pt(width / 100), Pt(height / 100)

    # The line takes a fifth of its characters' size (11 pt) more than the picture.
    assert sizes == [fitted(2000, 1000, BODY, BODY_HEIGHT - 2.2), fitted(2000, 1000, BODY - 36, BODY_HEIGHT - 2.2),
                     fitted(2000, 1000, BODY - 36, BODY_HEIGHT - 2.2), fitted(300, 3000, BODY, BODY_HEIGHT - 2.2)]
    for width, height in sizes:
        assert width <= Pt(BODY) and height <= Pt(BODY_HEIGHT)
    assert sizes[0][0] / sizes[0][1] == pytest.approx(2, rel=1e-3)


@pytest.mark.parametrize("margins, side", [((0, 9, 0, 9), 9), (None, 5.4)])
def test_a_picture_wider_than_its_cell_is_scaled_to_fit(tmp_path, margins, side):
    """Without margins of its own a cell has the template's 108 twips each side."""
    table = Table(widths=[144], rows=1, cell_margins=margins,
                  cells=[Cell(0, 0, [Paragraph([Run(picture=Picture(image("PNG"), 300, 150))])])])
    document = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("before")]), table]))
    (shape,) = document.inline_shapes
    width = math.floor((144 - 2 * side) * 100)
    assert (shape.width, shape.height) == (Pt(width / 100), Pt(round(width / 2) / 100))


@pytest.mark.parametrize("header, area", [
    # The header stands 12.7 mm from the edge and the body 25.4 mm: an area of 36 pt, less the
    # fifth of its characters' size (11 pt) its line takes beyond the picture.
    (12.7, 36 - 2.2),
    # An area under a line would shrink a logo to nothing; it fits the body as a body picture does.
    (25.0, BODY_HEIGHT - 2.2)])
def test_a_header_or_footer_picture_fits_its_area(tmp_path, header, area):
    out = tmp_path / "out.docx"
    logo = [Paragraph([Run(picture=Picture(image("PNG"), 2000, 1000))])]
    write_docx(DocumentModel(blocks=[Paragraph([Run("body")])], header=logo, footer=logo,
                             page=PageSetup(header=header, footer=header)), out)
    section = docx.Document(str(out)).sections[0]
    for story in (section.header, section.footer):
        (extent,) = story.part.element.iter(qn("wp:extent"))
        width, height = math.floor(BODY * 100), round(100000 * math.floor(BODY * 100) / 200000)
        if height > math.floor(area * 100):
            width, height = round(width * math.floor(area * 100) / height), math.floor(area * 100)
        assert (int(extent.get("cx")), int(extent.get("cy"))) == (Pt(width / 100), Pt(height / 100))


def test_a_picture_taller_than_its_cell_fits_the_body_less_its_padding_and_borders(tmp_path):
    table = Table(widths=[400], rows=1, cell_margins=(4, 9, 4, 9), cells=[
        Cell(0, 0, [Paragraph([Run(picture=Picture(image("PNG"), 300, 3000))])],
             borders={"top": Border(1, "000000"), "bottom": Border(1, "000000")})])
    document = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("before")]), table]))
    (shape,) = document.inline_shapes
    room = math.floor((BODY_HEIGHT - 8 - 2 - 2.2) * 100)
    assert (shape.width, shape.height) == (Pt(round(30000 * room / 300000) / 100), Pt(room / 100))


def tall_png() -> bytes:
    return image("PNG", size=(300, 700))


def page_count(document: Path) -> int:
    return len(re.findall(r'<section class="page[" ]', document.read_text(encoding="utf-8")))


@needs_browser
def test_a_document_in_a_subfolder_lays_out_its_pictures_from_the_project_folder(tmp_path):
    """The build reads an image's path from the project folder, as the page does: a picture
    700 px tall written as memo/fig/tall.png takes its height in the pages of a document in
    memo/, built by hand or by the server, as in one at the project's root."""
    import time

    (tmp_path / "memo" / "fig").mkdir(parents=True)
    (tmp_path / "memo" / "fig" / "tall.png").write_bytes(tall_png())
    paragraphs = "".join(f"<p>Paragraph {n} of the memo, long enough to take a line.</p>\n" for n in range(40))
    body = (f"<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n<body data-lang=\"en\">\n"
            f"<h1>Memo</h1>\n<figure><img src=\"memo/fig/tall.png\" alt=\"A tall box\"></figure>\n"
            f"{paragraphs}</body>\n")
    (tmp_path / "root").mkdir()
    root = build_document(tmp_path / "root", body.replace("memo/fig/", "../memo/fig/"))
    (tmp_path / ".html-mcp-web.yaml").write_text("artifacts: {}\n", encoding="utf-8")
    by_hand = build_document(tmp_path / "memo", body)
    assert page_count(root) == page_count(by_hand) == 3
    (tmp_path / "memo" / "content.html").write_text(body, encoding="utf-8")
    shared, port = serve_project(tmp_path, {"memo": {"layout": "document", "main": "memo/built.html",
                                                     "template": "neutral-document", "content": "memo/content.html"}})
    try:
        built = tmp_path / "memo" / "built.html"
        for _ in range(300):
            if built.is_file():
                break
            time.sleep(0.2)
        assert page_count(built) == 3
        # The built page names no base of its own; the page the server serves sets it.
        assert "<base" not in built.read_text(encoding="utf-8")
    finally:
        shared.stop()


@needs_browser
def test_a_document_in_a_subfolder_exports_its_pictures_to_word_and_hangul(tmp_path):
    """Image paths are read from the project folder, as the review page reads them (its base is
    /project/). A WebP comes as a PNG and a broken picture is left out, each export saying so."""
    import json
    import urllib.error
    import urllib.parse

    from html_mcp_web.hwpx_export import NOT_AN_IMAGE

    (tmp_path / "memo" / "fig").mkdir(parents=True)
    save_png(tmp_path / "memo" / "fig" / "a.png")
    (tmp_path / "memo" / "fig" / "b.webp").write_bytes(image("WEBP"))
    (tmp_path / "memo" / "fig" / "c.png").write_bytes(image("PNG")[:40])
    pictures = "".join(f'<figure><img src="memo/fig/{name}" alt="Box {name}"></figure>\n'
                       for name in ("a.png", "b.webp", "c.png"))
    build_document(tmp_path / "memo", f"<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n"
                                      f"<body data-lang=\"en\">\n<h1>Memo</h1>\n{pictures}</body>\n")
    (tmp_path / "beside" / "fig").mkdir(parents=True)
    save_png(tmp_path / "beside" / "fig" / "a.png")
    build_document(tmp_path / "beside", "<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n"
                                        "<body data-lang=\"en\">\n<h1>Memo</h1>\n"
                                        "<figure><img src=\"fig/a.png\" alt=\"A box\"></figure>\n</body>\n")
    shared, port = serve_project(tmp_path, {"memo": {"layout": "document", "main": "memo/document.html"},
                                            "beside": {"layout": "document", "main": "beside/document.html"}})
    try:
        base = f"http://127.0.0.1:{port}/artifacts"
        with call(f"{base}/memo/export/docx", {}) as response:
            report = json.loads(response.read().decode("utf-8"))
        assert report["pictures"] == 2
        assert report["notes"] == ["1 picture was left out: not an image Word can show"]
        assert [content_type for content_type, _ in embedded(docx.Document(report["path"]))] == [
            "image/png", "image/png"]
        with call(f"{base}/memo/download/hwpx") as response:
            notes = json.loads(urllib.parse.unquote(response.headers["X-Export-Notes"]))
        assert notes == [f"1 picture was left out: {NOT_AN_IMAGE}"]
        with call(f"{base}/memo/download/docx") as response:
            notes = json.loads(urllib.parse.unquote(response.headers["X-Export-Notes"]))
        assert notes == ["1 picture was left out: not an image Word can show"]
        # A path written from the document's own folder is not in the project folder, where the
        # page looks for it too and draws nothing; the error says where paths are read from.
        for kind in ("docx", "hwpx"):
            with pytest.raises(urllib.error.HTTPError) as error:
                call(f"{base}/beside/export/{kind}", {})
            assert error.value.code == 503
            assert "read from the project folder" in error.value.read().decode("utf-8")
    finally:
        shared.stop()


def test_header_and_footer_carry_a_page_field(tmp_path):
    document = written(tmp_path, DocumentModel(
        blocks=[Paragraph([Run("Body")])],
        header=[Paragraph([Run("Running head")])],
        footer=[Paragraph([Run("1", field="PAGE")], align="center")],
    ))
    section = document.sections[0]
    assert section.header.paragraphs[0].text == "Running head"
    p = section.footer.paragraphs[0]._p
    kinds = [c.get(qn("w:fldCharType")) for c in p.iter(qn("w:fldChar"))]
    assert kinds[0] == "begin" and kinds[-1] == "end"
    assert [t.text.strip() for t in p.iter(qn("w:instrText"))] == ["PAGE"]


def test_a_page_break_is_a_word_page_break(tmp_path):
    document = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("before")]), PageBreak(), Paragraph([Run("after")])]))
    body = document.element.body
    order = []
    for p in body.iter(qn("w:p")):
        if any(br.get(qn("w:type")) == "page" for br in p.iter(qn("w:br"))):
            order.append("break")
        text = "".join(t.text for t in p.iter(qn("w:t")))
        if text:
            order.append(text)
    assert order == ["before", "break", "after"]


def test_a_page_break_at_the_end_adds_no_empty_page(tmp_path):
    for blocks in ([Paragraph([Run("before")]), PageBreak()], [PageBreak(), PageBreak()]):
        document = written(tmp_path, DocumentModel(blocks=blocks))
        body = document.element.body
        assert not [br for br in body.iter(qn("w:br")) if br.get(qn("w:type")) == "page"]
        assert len(document.paragraphs) >= 1


def test_the_file_declares_word_2013_compatibility(tmp_path):
    """Compatibility mode 15, as Word 2013 and later write a new file: in python-docx's own 14
    the mark of a page break's paragraph went to the next page, an empty line at its top."""
    out = tmp_path / "out.docx"
    write_docx(DocumentModel(blocks=[Paragraph([Run("before")]), PageBreak(), Paragraph([Run("after")])]), out)
    with zipfile.ZipFile(out) as package:
        settings = package.read("word/settings.xml").decode("utf-8")
    modes = re.findall(r'<w:compatSetting w:name="compatibilityMode"[^>]*w:val="(\d+)"', settings)
    assert modes == ["15"]


def test_an_empty_document_still_opens(tmp_path):
    document = written(tmp_path, DocumentModel(blocks=[]))
    assert len(document.paragraphs) >= 1


def test_characters_xml_forbids_are_left_out(tmp_path):
    document = written(tmp_path, DocumentModel(
        blocks=[Paragraph([Run("a\x00b\x0bc\x1fd\ufffe\uffff", link="https://example.com/\x01x")]),
                Paragraph([Run("line\nnext\ttab")])],
        title="T\x07itle",
    ))
    assert document.paragraphs[0].text == "abcd"
    assert document.paragraphs[1].text == "line\nnext\ttab"
    link = document.paragraphs[0]._p.find(qn("w:hyperlink"))
    assert document.part.rels[link.get(qn("r:id"))].target_ref == "https://example.com/x"
    assert document.core_properties.title == "Title"


def _marks(rPr) -> tuple:
    fonts = rPr.find(qn("w:rFonts"))
    return (fonts.get(qn("w:ascii")), fonts.get(qn("w:eastAsia")), rPr.find(qn("w:sz")).get(qn("w:val")))


def test_list_labels_and_paragraph_marks_take_the_first_runs_marks(tmp_path):
    document = written(tmp_path, DocumentModel(blocks=[
        ListItem(Paragraph([Run("small item", size=9)]), list_id=1, level=0, ordered=True,
                 format="decimal")]))
    paragraph = document.paragraphs[0]
    numbering = document.part.numbering_part.element
    lvl = numbering.findall(qn("w:abstractNum"))[-1].find(qn("w:lvl"))
    assert _marks(lvl.find(qn("w:rPr"))) == ("Times New Roman", "Batang", "18")
    assert _marks(paragraph._p.pPr.find(qn("w:rPr"))) == ("Times New Roman", "Batang", "18")


def test_a_callout_opening_an_item_leaves_its_label_the_items_colour(tmp_path):
    """The label and the paragraph mark take the marks of the item's text, past the circled
    digit of a callout that opens it, which is in the ring's colour."""
    document = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("\u2461", color="6D928D"), Run(" Boil the water", color="333333")]),
        ListItem(Paragraph([Run("\u2461", color="6D928D"), Run(" Boil the water", color="333333")]),
                 list_id=1, level=0, ordered=True, format="decimal"),
        PageBreak(), Paragraph([Run("after", color="333333")])]))
    numbering = document.part.numbering_part.element
    lvl = numbering.findall(qn("w:abstractNum"))[-1].find(qn("w:lvl"))
    marks = [lvl.find(qn("w:rPr"))] + [p._p.pPr.find(qn("w:rPr")) for p in document.paragraphs]
    assert [rPr.find(qn("w:color")).get(qn("w:val")) for rPr in marks] == ["333333"] * 5


def _template_spacing(document) -> list[str]:
    """Every w:p of the body and its tables that is not set as the page sets it."""
    found = []
    for p in document.element.body.iter(qn("w:p")):
        pPr = p.find(qn("w:pPr"))
        spacing = None if pPr is None else pPr.find(qn("w:spacing"))
        if spacing is None or spacing.get(qn("w:after")) == "200" or pPr.find(qn("w:rPr")) is None:
            found.append("".join(t.text for t in p.iter(qn("w:t"))) or "(empty)")
    return found


def test_every_paragraph_is_set_without_the_templates_spacing(tmp_path):
    cells = [Cell(0, 0, [Paragraph([Run("tall")])], rowspan=2), Cell(0, 1, []),
             Cell(1, 1, [Paragraph([Run("b")])])]
    # (2, 0) and (2, 1) are left out of the model.
    document = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("before")]), PageBreak(), Paragraph([Run("after")]),
        Table(widths=[72, 72], rows=3, cells=cells)]))
    assert _template_spacing(document) == []
    assert any(br.get(qn("w:type")) == "page" for br in document.element.body.iter(qn("w:br")))
    empty = written(tmp_path, DocumentModel(blocks=[]))
    assert _template_spacing(empty) == []


@pytest.mark.parametrize("cells", [
    [Cell(0, 0, [], colspan=2), Cell(0, 1, [])],
    [Cell(0, 0, [], rowspan=2), Cell(1, 0, [])],
    [Cell(0, 0, []), Cell(0, 0, [])],
])
def test_cells_that_overlap_are_refused(tmp_path, cells):
    with pytest.raises(ValueError):
        written(tmp_path, DocumentModel(blocks=[Table(widths=[72, 72], rows=2, cells=cells)]))


@pytest.mark.parametrize("cell", [
    Cell(0, 0, [], borders={"top": Border(1.0, "#000000"), "right": None, "bottom": None, "left": None}),
    Cell(0, 0, [], fill="red"),
])
def test_border_and_fill_colours_must_be_six_hex_digits(tmp_path, cell):
    with pytest.raises(ValueError):
        written(tmp_path, DocumentModel(blocks=[Table(widths=[72], rows=1, cells=[cell])]))


def test_sizes_round_to_the_half_point(tmp_path):
    document = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("a", size=10.3), Run("b", size=10.2)])]))
    assert [run.font.size for run in document.paragraphs[0].runs] == [Pt(10.5), Pt(10)]


def test_a_list_deeper_than_word_is_refused(tmp_path):
    with pytest.raises(ValueError):
        written(tmp_path, DocumentModel(blocks=[
            ListItem(Paragraph([Run("deep")]), list_id=1, level=9, ordered=False, format="disc")]))


def test_picture_ids_are_unique_across_header_body_and_footer(tmp_path):
    def picture():
        return Paragraph([Run(picture=Picture(png_bytes(), 36, 18))])

    out = tmp_path / "out.docx"
    write_docx(DocumentModel(blocks=[picture(), picture()], header=[picture()], footer=[picture()]), out)
    ids = []
    with zipfile.ZipFile(out) as archive:
        for name in archive.namelist():
            if name.startswith("word/") and name.endswith(".xml"):
                xml = archive.read(name).decode()
                ids += [chunk.split('id="')[1].split('"')[0] for chunk in xml.split("<wp:docPr ")[1:]]
    assert len(ids) == 4
    assert len(set(ids)) == 4


def test_adjacent_tables_are_kept_apart(tmp_path):
    def table():
        return Table(widths=[72], rows=1, cells=[Cell(0, 0, [Paragraph([Run("x")])])])

    document = written(tmp_path, DocumentModel(blocks=[table(), table()]))
    kinds = [child.tag.split("}")[1] for child in document.element.body if not child.tag.endswith("sectPr")]
    assert kinds == ["tbl", "p", "tbl", "p"]


def test_a_body_ending_in_a_table_ends_in_an_empty_paragraph(tmp_path):
    """Word keeps a paragraph after a table that ends the body; it is set as an empty one."""
    document = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("text")]), Table(widths=[72], rows=1, cells=[Cell(0, 0, [Paragraph([Run("x")])])])]))
    body = [child for child in document.element.body if not child.tag.endswith("sectPr")]
    assert [child.tag.split("}")[1] for child in body] == ["p", "tbl", "p"]
    assert "".join(t.text for t in body[-1].iter(qn("w:t"))) == ""
    assert _template_spacing(document) == []


SENTENCE = ("The runner builds every change the queue holds and keeps the logs of the last few, "
            "and the team reads them when a build fails, so a broken change is found the same day. ")


@needs_browser
def test_the_built_page_reads_back_as_its_blocks(tmp_path):
    png = save_png(tmp_path / "fig" / "box.png")
    document, model = read_built(tmp_path, """
<header><p>머리말</p></header>
<footer><p>쪽 <span class="page-number"></span></p></footer>
<h1>제목</h1>
<p>이 문단은 <b>굵게</b> 쓴 말과 <a href="https://example.com/">링크</a>와 수식 $x^2$를 담는다.</p>
<ol><li>하나</li><li>둘<ol><li>둘의 하나</li><li>둘의 둘</li></ol></li><li>셋</li></ol>
<figure><img src="fig/box.png" alt="상자"><figcaption>상자 그림.</figcaption></figure>
<table>
<thead><tr><th>가</th><th>나</th><th>다</th></tr></thead>
<tbody><tr><td rowspan="2">1</td><td colspan="2">2</td></tr><tr><td>3</td><td>4</td></tr></tbody>
</table>
<hr class="page-break">
<p>마지막 문단.</p>""", lang="ko")

    blocks = model.blocks
    assert [type(block).__name__ for block in blocks] == (
        ["Paragraph", "Paragraph"] + ["ListItem"] * 5 + ["Paragraph", "Paragraph", "Table", "PageBreak", "Paragraph"])
    assert blocks[0].heading == 1
    runs = blocks[1].runs
    bold = [run for run in runs if run.bold]
    assert [run.text for run in bold] == ["굵게"]
    assert [run.link for run in runs if run.text == "링크"] == ["https://example.com/"]
    math = [run for run in runs if run.picture is not None]
    assert len(math) == 1 and math[0].picture.data.startswith(b"\x89PNG")

    items = blocks[2:7]
    assert [item.level for item in items] == [0, 0, 1, 1, 0]
    assert len({item.list_id for item in items}) == 1
    assert {item.level: item.format for item in items} == {0: "decimal", 1: "hangul"}

    figure, caption = blocks[7], blocks[8]
    assert figure.align == "center"
    assert [run.picture.data for run in figure.runs] == [png.read_bytes()]
    assert caption.caption is True

    table = blocks[9]
    assert table.header_rows == 1
    assert {(cell.row, cell.column): (cell.rowspan, cell.colspan) for cell in table.cells} == {
        (0, 0): (1, 1), (0, 1): (1, 1), (0, 2): (1, 1),
        (1, 0): (2, 1), (1, 1): (1, 2), (2, 1): (1, 1), (2, 2): (1, 1)}
    # A cell keeps where the page sets its text from top to bottom: the cell spanning two rows
    # stood at the top in Word and in the middle on the page.
    assert {cell.valign for cell in table.cells} == {"middle"}
    drawn = float(re.search(r'<table[^>]*style="width: ([\d.]+)px', document.read_text(encoding="utf-8")).group(1))
    assert sum(table.widths) == pytest.approx(drawn * 0.75, abs=1)

    assert isinstance(blocks[-2], PageBreak)
    assert "".join(run.text for run in blocks[-1].runs) == "마지막 문단."
    assert any(run.field == "PAGE" for paragraph in model.footer for run in paragraph.runs)
    for name, value in vars(PageSetup()).items():
        assert getattr(model.page, name) == pytest.approx(value, abs=0.1), name


@needs_browser
def test_a_paragraph_and_a_list_cut_by_a_page_come_back_whole(tmp_path):
    items = "".join(f"<li>Item {index} of the list.</li>" for index in range(60))
    text = SENTENCE * 30
    # A second paragraph breaks only at its soft hyphens, so its cut falls inside a word.
    word = "&shy;".join(["build", "run", "ner", "queue", "log"]) + "&shy;"
    document, model = read_built(tmp_path, f"<ol>{items}</ol>\n<p>{text}</p>\n<p>{word * 260}</p>")

    built = document.read_text(encoding="utf-8")
    for block in range(3):
        assert built.count(f'data-block="{block}"') >= 2
    assert 'class="pour-hyphen"' in built
    paragraphs = [block for block in model.blocks if isinstance(block, Paragraph)]
    assert len(paragraphs) == 2
    joined = ["".join(run.text for run in paragraph.runs) for paragraph in paragraphs]
    assert joined == [re.sub(r"\s+", " ", text).strip(), (word * 260).replace("&shy;", "")]
    assert not any("\u2010" in part for part in joined)
    listed = [block for block in model.blocks if isinstance(block, ListItem)]
    assert len(listed) == 60 and len({item.list_id for item in listed}) == 1

    out = tmp_path / "out.docx"
    write_docx(model, out)
    numbered = [p for p in docx.Document(str(out)).paragraphs if p._p.pPr is not None and p._p.pPr.numPr is not None]
    assert len(numbered) == 60
    assert len({_num_id(p) for p in numbered}) == 1


@needs_browser
def test_a_block_of_the_report_title_class_reaches_the_model(tmp_path):
    _, model = read_built(tmp_path, '<div class="title-block"><p>Title block text.</p></div>\n<p>After it.</p>')
    assert ["".join(run.text for run in block.runs) for block in model.blocks] == ["Title block text.", "After it."]


@needs_browser
def test_a_callout_becomes_the_circled_digit_of_its_number(tmp_path):
    """Word has no ring around a run: a callout is the circled digit of its number, in the
    ring's colour and the size of the text around it, as the PowerPoint export writes it."""
    _, model = read_built(tmp_path, '<p>Boil <span class="callout">2</span> the water, then <span class="callout">12</span>.</p>')
    runs = model.blocks[0].runs
    assert "".join(run.text for run in runs) == "Boil \u2461 the water, then \u246b."
    callouts = [run for run in runs if run.text in ("\u2461", "\u246b")]
    # The components' --callout, their accent, which the document's skeleton keeps.
    assert [(run.color, run.size, run.bold) for run in callouts] == [("6D928D", 11, False)] * 2
    document = written(tmp_path, model)
    assert document.paragraphs[0].text == "Boil \u2461 the water, then \u246b."


@needs_browser
def test_the_grid_leaves_a_column_boundary_its_own_rule(tmp_path):
    """The cell grid is set as lightly as a plain th or td, so sep's 1px rule still wins."""
    _, model = read_built(tmp_path, '<table><tr><td>1</td><td class="sep">2</td></tr></table>')
    table = next(block for block in model.blocks if isinstance(block, Table))
    lefts = {cell.column: cell.borders["left"].width for cell in table.cells}
    assert lefts == {0: pytest.approx(0.5, abs=0.01), 1: pytest.approx(0.75, abs=0.01)}


@needs_browser
def test_a_table_taller_than_a_page_keeps_every_row(tmp_path):
    rows = "".join(f"<tr><td>{index}</td><td>Row {index}</td></tr>" for index in range(80))
    _, model = read_built(tmp_path, f"<table>{rows}</table>")
    tables = [block for block in model.blocks if isinstance(block, Table)]
    assert len(tables) == 1 and tables[0].rows == 80


@needs_browser
@pytest.mark.parametrize("where, alt", [("outside", "A box"), ("missing", "A box"), ("missing svg", "A box"),
                                        ("missing svg", ""), ("outside svg", "")])
def test_an_image_outside_the_project_or_missing_stops_the_read(tmp_path, where, alt):
    """An svg image is shot as drawn, and is still a file the project must hold, drawn or
    not: one without alt text draws nothing when it is missing."""
    if where.startswith("outside"):
        name = f"{tmp_path.name}-outside.{'svg' if 'svg' in where else 'png'}"
        if "svg" in where:
            (tmp_path.parent / name).write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
        else:
            save_png(tmp_path.parent / name)
        src = f"../{name}"
    else:
        src = "fig/missing.svg" if where == "missing svg" else "fig/missing.png"
    with pytest.raises(FileNotFoundError, match=re.escape(repr(src))):
        read_built(tmp_path, f'<figure><img src="{src}" alt="{alt}"></figure>')


@needs_browser
def test_a_tables_caption_stands_on_its_side_of_the_table(tmp_path):
    """A caption above its table is measured before it, one below after its last row, and
    what follows stands under the caption."""
    _, model = read_built(tmp_path, """<p>Above.</p>
<table><caption>Top caption.</caption><tr><td>1</td></tr></table>
<p>Between.</p>
<table><caption style="caption-side: bottom">Bottom caption.</caption><tr><td>2</td></tr></table>
<p>Below.</p>""")
    kinds = [(type(block).__name__, getattr(block, "caption", None)) for block in model.blocks]
    assert kinds == [("Paragraph", False), ("Paragraph", True), ("Table", None), ("Paragraph", False),
                     ("Table", None), ("Paragraph", True), ("Paragraph", False)]
    _, top, first, between, second, bottom, below = model.blocks
    assert top.space_before == pytest.approx(6, abs=0.5)
    assert first.space_before == pytest.approx(0, abs=0.5)
    assert between.space_before == pytest.approx(6, abs=0.5)
    assert second.space_before == pytest.approx(6, abs=0.5)
    assert bottom.space_before == pytest.approx(0, abs=0.5)
    assert below.space_before == pytest.approx(6, abs=0.5)


@needs_browser
def test_text_beside_blocks_is_measured_by_its_line_boxes(tmp_path):
    _, model = read_built(tmp_path, "<p>Above.</p>\n<div>Loose text<p>Block.</p>Tail text</div>")
    _, loose, block, tail = model.blocks
    assert [loose.space_before, block.space_before, tail.space_before] == pytest.approx([6, 0, 0], abs=0.3)


@needs_browser
def test_the_examples_table_keeps_its_gap_and_its_cell_padding(tmp_path):
    from docx.text.paragraph import Paragraph as WordParagraph

    example = Path(__file__).resolve().parents[1] / "examples" / "neutral-document" / "document.html"
    model = read_document(example.as_uri(), example.parent)
    table = next(block for block in model.blocks if isinstance(block, Table))
    assert table.space_before == pytest.approx(6, abs=0.3)
    assert table.cell_margins == pytest.approx((2, 5, 2, 5), abs=0.01)
    out = tmp_path / "out.docx"
    write_docx(model, out)
    document = docx.Document(str(out))
    tbl = document.tables[0]._tbl
    assert WordParagraph(tbl.getprevious(), document._body).paragraph_format.space_after == Pt(6)
    margins = tbl.tblPr.find(qn("w:tblCellMar"))
    assert [(side.tag.split("}")[1], side.get(qn("w:w"))) for side in margins] == [
        ("top", "40"), ("left", "100"), ("bottom", "40"), ("right", "100")]


def test_a_tables_space_before_goes_under_what_stands_above_it(tmp_path):
    def table(space):
        return Table(widths=[72], rows=1, cells=[Cell(0, 0, [Paragraph([Run("x")])])], space_before=space)

    document = written(tmp_path, DocumentModel(blocks=[table(9), Paragraph([Run("text")]), table(6), table(4),
                                                       Paragraph([Run("end")]), table(0)]))
    body = [child.tag.split("}")[1] for child in document.element.body if not child.tag.endswith("sectPr")]
    assert body == ["p", "tbl", "p", "tbl", "p", "tbl", "p", "tbl", "p"]
    assert [p.paragraph_format.space_after for p in document.paragraphs] == [Pt(9), Pt(6), Pt(4), Pt(0), Pt(0)]


def test_cell_margins_are_written_in_twips(tmp_path):
    def table(margins):
        return Table(widths=[72], rows=1, cells=[Cell(0, 0, [])], cell_margins=margins)

    tblPr = written(tmp_path, DocumentModel(blocks=[table((2, 5, 2.5, 5.5))])).tables[0]._tbl.tblPr
    margins = tblPr.find(qn("w:tblCellMar"))
    assert [(side.tag.split("}")[1], side.get(qn("w:w")), side.get(qn("w:type"))) for side in margins] == [
        ("top", "40", "dxa"), ("left", "110", "dxa"), ("bottom", "50", "dxa"), ("right", "100", "dxa")]
    order = [child.tag.split("}")[1] for child in tblPr]
    assert order.index("tblCellMar") > order.index("tblLayout")
    assert written(tmp_path, DocumentModel(blocks=[table(None)])).tables[0]._tbl.tblPr.find(qn("w:tblCellMar")) is None


@needs_browser
def test_export_route_writes_inside_the_project(tmp_path):
    import json
    import shutil
    import urllib.error

    from tests.test_browser import slides_html

    for folder in ("memo", "보고서", "talk"):
        (tmp_path / folder).mkdir()
    build_document(tmp_path / "memo", f"<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n"
                                      f"<body data-lang=\"en\">\n{DOCUMENT_BODY}</body>\n")
    shutil.copy(tmp_path / "memo" / "document.html", tmp_path / "보고서" / "document.html")
    (tmp_path / "talk" / "talk.html").write_text(slides_html(), encoding="utf-8")
    shared, port = serve_project(tmp_path, {
        "memo": {"layout": "document", "main": "memo/document.html"},
        "보고서": {"layout": "document", "main": "보고서/document.html"},
        "talk": {"layout": "slides", "main": "talk/talk.html"}})
    try:
        base = f"http://127.0.0.1:{port}/artifacts"
        with call(f"{base}/memo/export/docx", {"out": "export/memo.docx"}) as response:
            result = json.loads(response.read().decode("utf-8"))
        assert result["path"] == str(tmp_path / "export" / "memo.docx")
        margins = docx.Document(str(tmp_path / "export" / "memo.docx")).sections[0]._sectPr.find(qn("w:pgMar"))
        assert (margins.get(qn("w:left")), margins.get(qn("w:top"))) == ("1440", "1440")
        for url, payload in ((f"{base}/memo/export/docx", {"out": "../x.docx"}),
                             (f"{base}/talk/export/docx", {}), (f"{base}/memo/export/pptx", {})):
            with pytest.raises(urllib.error.HTTPError) as error:
                call(url, payload)
            assert error.value.code == 400
        # An out naming the artifact's own main file is refused, for a new document and for slides.
        for url, payload in ((f"{base}/memo/export/docx", {"out": "memo/document.html"}),
                             (f"{base}/talk/export/pptx", {"out": "talk/talk.html"})):
            with pytest.raises(urllib.error.HTTPError) as error:
                call(url, payload)
            assert (error.value.code, error.value.read().decode("utf-8")) == (
                400, "out must not overwrite the artifact's own content or main file")
        assert (tmp_path / "talk" / "talk.html").read_text(encoding="utf-8") == slides_html()
        assert not (tmp_path.parent / "x.docx").exists()
        before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))
        with call(f"{base}/memo/download/docx") as response:
            assert response.headers["Content-Disposition"] == (
                "attachment; filename=\"memo.docx\"; filename*=UTF-8''memo.docx")
            assert response.headers["Content-Type"] == (
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
            assert docx.Document(io.BytesIO(response.read())).paragraphs[0].text == "Memo"
        with call(f"{base}/%EB%B3%B4%EA%B3%A0%EC%84%9C/download/docx") as response:
            assert response.headers["Content-Disposition"] == (
                "attachment; filename=\"document.docx\"; "
                "filename*=UTF-8''%EB%B3%B4%EA%B3%A0%EC%84%9C.docx")
        assert sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*")) == before
    finally:
        shared.stop()


def test_a_quote_or_backslash_in_an_ascii_name_keeps_the_header_whole():
    from html_mcp_web.server import _attachment

    assert _attachment('memo "draft" a\\b.docx') == (
        "attachment; filename=\"memo _draft_ a_b.docx\"; filename*=UTF-8''memo%20%22draft%22%20a%5Cb.docx")


@needs_browser
def test_a_document_without_pages_fails_to_export_and_writes_nothing(tmp_path):
    import urllib.error

    (tmp_path / "empty.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    shared, port = serve_project(tmp_path, {"empty": {"layout": "document", "main": "empty.html"}})
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            call(f"http://127.0.0.1:{port}/artifacts/empty/export/docx", {})
        assert error.value.code == 503
        assert error.value.read().decode("utf-8").startswith("docx export failed: the artifact has no section.page")
        assert not (tmp_path / "export").exists()
    finally:
        shared.stop()


@needs_browser
def test_a_reader_never_opens_a_half_written_docx(tmp_path):
    """The route writes the docx beside its target and moves it over it, so a reader opening
    the file while it is exported again finds the old file or the new one, whole."""
    import threading
    import time
    import urllib.error

    build_document(tmp_path, f"<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n"
                             f"<body data-lang=\"en\">\n{DOCUMENT_BODY}</body>\n")
    shared, port = serve_project(tmp_path, {"memo": {"layout": "document", "main": "document.html"}})
    url = f"http://127.0.0.1:{port}/artifacts/memo/export/docx"
    path = tmp_path / "export" / "memo.docx"
    broken = []
    reads = 0
    done = threading.Event()

    def read():
        nonlocal reads
        while not done.is_set():
            try:
                with zipfile.ZipFile(path) as package:
                    package.read("word/document.xml")
            except PermissionError:
                # Windows refuses to open a file while it is being replaced: not a half file.
                continue
            except (zipfile.BadZipFile, KeyError, EOFError, OSError) as error:
                broken.append(repr(error))
            reads += 1

    try:
        call(url, {}).close()
        reader = threading.Thread(target=read)
        reader.start()
        try:
            deadline = time.monotonic() + 4
            exported = 0
            while time.monotonic() < deadline:
                try:
                    call(url, {}).close()
                    exported += 1
                except urllib.error.HTTPError as error:
                    # Windows: the reader held the old file past the export's wait.
                    if error.code != 503 or "in use by another program" not in error.read().decode("utf-8"):
                        raise
        finally:
            done.set()
            reader.join()
        assert reads > 0 and exported > 0 and broken == []
        assert sorted(entry.name for entry in path.parent.iterdir()) == ["memo.docx"]
    finally:
        shared.stop()


def _writes_a_file(url, out, project_dir):
    out.write_bytes(b"new")
    return {"paragraphs": 1}


def test_a_file_held_open_for_a_moment_does_not_fail_the_export(tmp_path, monkeypatch):
    """On Windows a reader that holds the old file open (Word, Hangul) makes os.replace raise
    PermissionError; the export waits a moment for it. Simulated here on any system."""
    import html_mcp_web.server as server

    real, calls = os.replace, []

    def held_twice(source, target):
        calls.append(source)
        if len(calls) <= 2:
            raise PermissionError("sharing violation")
        real(source, target)

    monkeypatch.setattr(os, "replace", held_twice)
    target = tmp_path / "export" / "memo.docx"
    report = server._written_whole(_writes_a_file)("unused", target, tmp_path)
    assert len(calls) == 3 and report["path"] == str(target) and target.read_bytes() == b"new"
    assert [entry.name for entry in target.parent.iterdir()] == ["memo.docx"]


def test_a_file_that_stays_held_open_is_named_in_the_error_and_leaves_nothing(tmp_path, monkeypatch):
    import html_mcp_web.server as server

    def held(source, target):
        raise PermissionError("sharing violation")

    monkeypatch.setattr(os, "replace", held)
    monkeypatch.setattr(server, "REPLACE_SECONDS", 0.1, raising=False)
    target = tmp_path / "export" / "memo.docx"
    with pytest.raises(PermissionError, match=r"memo\.docx is in use by another program"):
        server._written_whole(_writes_a_file)("unused", target, tmp_path)
    assert list(tmp_path.rglob("*")) == []


@pytest.mark.parametrize("existing", [False, True])
def test_a_failed_docx_write_leaves_no_file_beside_it_and_no_folder_it_made(tmp_path, existing):
    from html_mcp_web.server import _written_whole

    def fails(url, out, project_dir):
        out.write_bytes(b"PK half a file")
        raise ValueError("the write failed")

    if existing:
        (tmp_path / "export").mkdir()
    with pytest.raises(ValueError, match="the write failed"):
        _written_whole(fails)("unused", tmp_path / "export" / "deep" / "memo.docx", tmp_path)
    assert sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*")) == (
        [Path("export")] if existing else [])


@needs_browser
def test_a_list_numbered_by_callouts_hangs_its_lines_after_the_ring_in_word(tmp_path):
    """An item opening with a callout is numbered by it: Word gives it no label of its own,
    the ring is followed by a tab to the hanging indent, where the item's later lines start,
    and a line a break ends is not spread to the full width. One such item in a list of dots
    takes its own definition, so it shows no dot."""
    from html_mcp_web.docx_export import write_docx

    _, model = read_built(tmp_path, """
<ul><li><span class="callout">1</span> 재료를 씻습니다<br>→ 물을 끓입니다</li><li><span class="callout">2</span> 불을 줄입니다</li></ul>
<ul><li>보통 항목</li><li><span class="callout">3</span> 번호 항목</li></ul>""", lang="ko")
    items = [block for block in model.blocks if isinstance(block, ListItem)]
    assert [item.format for item in items] == ["none", "none", "disc", "none"]
    first = items[0].paragraph
    assert first.runs[0].text == "①\t" and first.first_line == pytest.approx(-first.indent_left, abs=0.1)
    # In a list of dots, the item without one starts its ring where the dot's item starts its words.
    assert items[3].paragraph.indent_left + items[3].paragraph.first_line == pytest.approx(items[2].paragraph.indent_left, abs=0.1)

    out = tmp_path / "out.docx"
    write_docx(model, out)
    document = docx.Document(str(out))
    listed = [paragraph for paragraph in document.paragraphs if paragraph._p.pPr is not None
              and paragraph._p.pPr.find(qn("w:numPr")) is not None]
    assert _abstract_level(document, _num_id(listed[0]), 0) == {"start": "1", "numFmt": "none", "lvlText": ""}
    assert _abstract_level(document, _num_id(listed[2]), 0)["numFmt"] == "bullet"
    assert _abstract_level(document, _num_id(listed[3]), 0)["numFmt"] == "none"
    assert listed[0]._p.find(".//" + qn("w:tab")) is not None
    assert document.settings.element.find(qn("w:compat")).find(qn("w:doNotExpandShiftReturn")) is not None


@needs_browser
@pytest.mark.parametrize("kind", ["document", "report"])
def test_a_built_document_is_moved_into_place_whole(tmp_path, monkeypatch, kind):
    """A document or report is written beside its place and moved into it, as a deck is. Written
    in place, the file stood half written while the build went on, and the page's server, or a
    test reading the server's build, counted two pages of a document of three."""
    import importlib

    module = importlib.import_module(f"html_mcp_web.{kind}.build")
    content = tmp_path / "content.html"
    body = "<p>Knead the dough and let it rest.</p>"
    content.write_text("<!doctype html>\n<meta charset=\"utf-8\">\n<title>Bread</title>\n"
                       "<body data-lang=\"en\" data-author=\"A\" data-meta=\"B\">\n"
                       + (f'<section data-title="Dough">{body}</section>' if kind == "report" else body)
                       + "\n</body>\n", encoding="utf-8")
    out = tmp_path / "built.html"
    out.write_text("the last build, whole", encoding="utf-8")
    moved = []

    def replace(source, target):
        moved.append((Path(source), Path(target), out.read_text(encoding="utf-8")))
        os.replace(source, target)

    monkeypatch.setattr(module.shared_file, "replace", replace)
    module.build(content, out, Path(__file__).resolve().parents[1] / "templates" / f"neutral-{kind}")
    assert [(target, before) for _, target, before in moved] == [(out, "the last build, whole")]
    assert "Knead the dough" in out.read_text(encoding="utf-8")
    assert list(tmp_path.glob("*.building")) == []


@needs_browser
def test_a_picture_that_loads_late_still_takes_its_height_in_the_pages(tmp_path):
    """A picture written without its size is 0 px tall until it has loaded. The pour waited
    for the type alone, so when the type was ready first a 700 px picture was poured as
    nothing, and the same document came out of two pages or of three, as the macOS runners
    found. A picture that arrives two seconds late takes its height as one read at once does."""
    import http.server
    import threading
    import time

    picture = tall_png()

    class Late(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            time.sleep(2)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(picture)))
            self.end_headers()
            self.wfile.write(picture)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Late)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        paragraphs = "".join(f"<p>Paragraph {n} of the memo, long enough to take a line.</p>\n" for n in range(40))
        body = ("<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n<body data-lang=\"en\">\n<h1>Memo</h1>\n"
                f"<figure><img src=\"PICTURE\" alt=\"A tall box\"></figure>\n{paragraphs}</body>\n")
        (tmp_path / "now").mkdir()
        (tmp_path / "now" / "tall.png").write_bytes(picture)
        at_once = build_document(tmp_path / "now", body.replace("PICTURE", "tall.png"))
        (tmp_path / "late").mkdir()
        late = build_document(tmp_path / "late", body.replace("PICTURE", f"http://127.0.0.1:{server.server_address[1]}/tall.png"))
        assert page_count(late) == page_count(at_once) == 3
    finally:
        server.shutdown()
