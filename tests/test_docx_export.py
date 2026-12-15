import io
from pathlib import Path

import pytest

docx = pytest.importorskip("docx")

from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.shared import Pt, RGBColor  # noqa: E402

from html_mcp_web.docx_export import write_docx  # noqa: E402
from html_mcp_web.document.model import (  # noqa: E402
    Border, Cell, DocumentModel, ListItem, PageBreak, Paragraph, Picture, Run, Table,
)


def written(tmp_path: Path, model: DocumentModel):
    out = tmp_path / "out.docx"
    write_docx(model, out)
    return docx.Document(str(out))


def body_paragraphs(document):
    return [p for p in document.paragraphs if p.text]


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
    seven = {_num_id(paragraphs[t]) for t in ("one", "one a", "two")}
    nine = {_num_id(paragraphs[t]) for t in ("dot", "dot two")}
    assert len(seven) == 1 and len(nine) == 1 and seven != nine
    (seven_id,), (nine_id,) = seven, nine
    assert _abstract_level(document, seven_id, 0) == {"start": "3", "numFmt": "decimal", "lvlText": "%1."}
    level_one = _abstract_level(document, seven_id, 1)
    assert (level_one["numFmt"], level_one["lvlText"]) == (word, "%2.")
    level_bullet = _abstract_level(document, nine_id, 0)
    assert (level_bullet["numFmt"], level_bullet["lvlText"]) == ("bullet", "•")
    ind = paragraphs["one"]._p.pPr.find(qn("w:ind"))
    assert ind.get(qn("w:left")) == "720"
    assert ind.get(qn("w:hanging")) == "360"


def test_tables_keep_merges_widths_borders_and_head(tmp_path):
    rule = Border(1.0, "000000")
    cells = [
        Cell(0, 0, [Paragraph([Run("tall")])], rowspan=2,
             borders={"top": rule, "right": None, "bottom": None, "left": None}, fill="EEEEEE"),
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


def test_an_empty_document_still_opens(tmp_path):
    document = written(tmp_path, DocumentModel(blocks=[]))
    assert len(document.paragraphs) >= 1


def test_characters_xml_forbids_are_left_out(tmp_path):
    document = written(tmp_path, DocumentModel(
        blocks=[Paragraph([Run("a\x00b\x0bc\x1fd￾", link="https://example.com/\x01x")]),
                Paragraph([Run("line\nnext\ttab")])],
        title="T\x07itle",
    ))
    assert document.paragraphs[0].text == "abcd"
    assert document.paragraphs[1].text == "line\nnext\ttab"
    link = document.paragraphs[0]._p.find(qn("w:hyperlink"))
    assert document.part.rels[link.get(qn("r:id"))].target_ref == "https://example.com/x"
    assert document.core_properties.title == "Title"
