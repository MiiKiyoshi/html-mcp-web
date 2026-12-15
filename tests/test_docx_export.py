import io
import zipfile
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
        blocks=[Paragraph([Run("a\x00b\x0bc\x1fd\ufffe\uffff", link="https://example.com/\x01x")]),
                Paragraph([Run("line\nnext\ttab")])],
        title="T\x07itle",
    ))
    assert document.paragraphs[0].text == "abcd"
    assert document.paragraphs[1].text == "line\nnext\ttab"
    link = document.paragraphs[0]._p.find(qn("w:hyperlink"))
    assert document.part.rels[link.get(qn("r:id"))].target_ref == "https://example.com/x"
    assert document.core_properties.title == "Title"


def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (30, 15), (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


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
        return Paragraph([Run(picture=Picture(_png(), 36, 18))])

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
    assert kinds == ["tbl", "p", "tbl"]
