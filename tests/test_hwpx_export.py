import os
import types
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest

hwpx = pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.document.model import DocumentModel, ListItem, PageBreak, PageSetup, Paragraph, Run  # noqa: E402
from html_mcp_web.hwpx_export import FACES, page_margins, write_hwpx  # noqa: E402

HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HH = "http://www.hancom.co.kr/hwpml/2011/head"
HC = "http://www.hancom.co.kr/hwpml/2011/core"
SCRIPTS = ("hangul", "latin", "hanja", "japanese", "other", "symbol", "user")
URL = "https://example.com/a?b=1&c=2"


@dataclass
class Written:
    """A written hwpx: its path, the lxml roots of its header and first section, and its
    zip's entry names."""

    path: Path
    header: etree._Element
    section: etree._Element
    names: list[str]

    def body(self) -> list:
        return self.section.findall(f"{{{HP}}}p")

    def text(self, p) -> str:
        return "".join("".join(t.itertext()) for t in p.iter(f"{{{HP}}}t"))

    def char_pr(self, run):
        return self.header.find(f".//{{{HH}}}charPr[@id='{run.get('charPrIDRef')}']")

    def para_pr(self, p):
        return self.header.find(f".//{{{HH}}}paraPr[@id='{p.get('paraPrIDRef')}']")

    def style_name(self, p) -> str:
        return self.header.find(f".//{{{HH}}}style[@id='{p.get('styleIDRef')}']").get("name")

    def faces(self, char_pr) -> dict[str, str]:
        refs = char_pr.find(f"{{{HH}}}fontRef")
        return {script: self.header.find(
            f".//{{{HH}}}fontface[@lang='{script.upper()}']/{{{HH}}}font[@id='{refs.get(script)}']").get("face")
            for script in SCRIPTS}

    def margin(self, para_pr, side: str) -> int:
        return int(para_pr.find(f"{{{HP}}}switch/{{{HP}}}case/{{{HH}}}margin/{{{HC}}}{side}").get("value"))

    def line_spacing(self, para_pr) -> tuple[str, int]:
        spacing = para_pr.find(f"{{{HP}}}switch/{{{HP}}}case/{{{HH}}}lineSpacing")
        return spacing.get("type"), int(spacing.get("value"))

    def heading(self, p) -> tuple[str, str, str]:
        """The type, idRef and level of p's paragraph shape's hh:heading."""
        heading = self.para_pr(p).find(f"{{{HH}}}heading")
        return heading.get("type"), heading.get("idRef"), heading.get("level")

    def numbering(self, numbering_id: str):
        return self.header.find(f".//{{{HH}}}numbering[@id='{numbering_id}']")

    def head(self, numbering_id: str, level: int):
        """The hh:paraHead of Hangul's level ``level`` (1 to 10) in a numbering."""
        return self.numbering(numbering_id).find(f"{{{HH}}}paraHead[@level='{level}']")


def written(tmp_path: Path, model: DocumentModel) -> Written:
    path = tmp_path / "out.hwpx"
    write_hwpx(model, path)
    report = hwpx.validate_editor_open_safety(path.read_bytes())
    assert not report.blocking_package_errors
    assert report.reopen_ok
    document = hwpx.HwpxDocument.open(path)
    try:
        assert document.validate().issues == ()
    finally:
        document.close()
    with zipfile.ZipFile(path) as archive:
        return Written(path, etree.fromstring(archive.read("Contents/header.xml")),
                       etree.fromstring(archive.read("Contents/section0.xml")), archive.namelist())


def P(text: str) -> Paragraph:
    return Paragraph([Run(text)])


def run_of(w: Written, p, text: str):
    """The hp:run of p whose text is ``text``."""
    return next(run for run in p.findall(f"{{{HP}}}run") if w.text(run) == text)


def test_the_page_is_a4_with_its_header_and_footer_areas(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[P("Text")]))
    page = w.section.find(f".//{{{HP}}}pagePr")
    assert (page.get("width"), page.get("height")) == ("59528", "84189")
    margin = page.find(f"{{{HP}}}margin")
    assert {side: margin.get(side) for side in ("left", "right", "top", "header", "bottom", "footer")} == {
        "left": "7200", "right": "7200", "top": "3600", "header": "3600", "bottom": "3600", "footer": "3600"}
    margins = page_margins(PageSetup(top=20, header=25))
    assert (margins["top"], margins["header"]) == (5669, 0)


def test_headings_take_outline_styles_without_numbers(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("Head", bold=True, size=14, face="sans")], heading=2)]))
    (p,) = w.body()
    assert w.style_name(p) == "개요 2"
    para_pr = w.para_pr(p)
    heading = para_pr.find(f"{{{HH}}}heading")
    assert (heading.get("type"), heading.get("level")) == ("OUTLINE", "1")
    assert para_pr.find(f"{{{HH}}}breakSetting").get("keepWithNext") == "1"
    char_pr = w.char_pr(run_of(w, p, "Head"))
    assert char_pr.get("height") == "1400"
    assert char_pr.find(f"{{{HH}}}bold") is not None
    assert w.faces(char_pr) == {"latin": "Arial", **{s: "함초롬돋움" for s in SCRIPTS if s != "latin"}}
    outline = w.section.find(f".//{{{HP}}}secPr").get("outlineShapeIDRef")
    heads = w.header.findall(f".//{{{HH}}}numbering[@id='{outline}']/{{{HH}}}paraHead")
    assert len(heads) == 10
    assert all((head.text or "") == "" for head in heads)


def test_a_paragraph_keeps_its_alignment_spacing_and_line_height(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("Body text")], align="justify", line_height=16.5, space_before=6),
        Paragraph([Run("Free lines")]),
        Paragraph([Run("Caption text", size=9)], caption=True),
    ]))
    body, free, caption = w.body()
    para_pr = w.para_pr(body)
    assert para_pr.find(f"{{{HH}}}align").get("horizontal") == "JUSTIFY"
    assert w.line_spacing(para_pr) == ("AT_LEAST", 1650)
    assert (w.margin(para_pr, "prev"), w.margin(para_pr, "next")) == (600, 0)
    assert para_pr.find(f"{{{HH}}}breakSetting").get("breakNonLatinWord") == "KEEP_WORD"
    assert w.line_spacing(w.para_pr(free)) == ("PERCENT", 120)
    assert w.style_name(free) == "바탕글"
    assert w.style_name(caption) == "캡션"


def test_indents_hang_as_hangul_hangs_them(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("hanging")], indent_left=36, first_line=-18, indent_right=9),
        Paragraph([Run("first line")], indent_left=0, first_line=11),
    ]))
    hanging, first = (w.para_pr(p) for p in w.body())
    assert [w.margin(hanging, side) for side in ("left", "intent", "right")] == [1800, -1800, 900]
    assert [w.margin(first, side) for side in ("left", "intent")] == [0, 1100]


def test_runs_keep_their_marks(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([
        Run("bold", bold=True), Run("italic", italic=True), Run("under", underline=True),
        Run("up", sup=True), Run("down", sub=True), Run("small red", size=10.5, color="C00000"),
        Run("red under", underline=True, color="C00000"),
    ])]))
    (p,) = w.body()
    shapes = {text: w.char_pr(run_of(w, p, text))
              for text in ("bold", "italic", "under", "up", "down", "small red", "red under")}

    def has(text: str, mark: str) -> bool:
        return shapes[text].find(f"{{{HH}}}{mark}") is not None

    def underline(text: str) -> tuple[str, str]:
        mark = shapes[text].find(f"{{{HH}}}underline")
        return mark.get("type"), mark.get("color")

    assert has("bold", "bold") and not has("italic", "bold")
    assert has("italic", "italic") and not has("bold", "italic")
    assert underline("under")[0] != "NONE" and underline("bold")[0] == "NONE"
    assert has("up", "supscript") and not has("bold", "supscript")
    assert has("down", "subscript") and not has("bold", "subscript")
    assert shapes["small red"].get("height") == "1050"
    assert shapes["small red"].get("textColor") == "#C00000"
    assert underline("small red")[0] == "NONE"
    assert shapes["red under"].get("textColor") == "#C00000"
    assert underline("red under")[0] != "NONE" and underline("red under")[1] == "#C00000"


@pytest.mark.parametrize("face", sorted(FACES))
def test_every_run_names_its_faces(tmp_path, face):
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("글자 text", face=face)])]))
    (p,) = w.body()
    latin, other = FACES[face]
    assert w.faces(w.char_pr(run_of(w, p, "글자 text"))) == {
        "latin": latin, **{s: other for s in SCRIPTS if s != "latin"}}


def test_line_breaks_and_tabs_stay_in_the_text(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("a\nb\tc")])]))
    (p,) = w.body()
    (t,) = [t for t in p.iter(f"{{{HP}}}t") if len(t) or t.text]
    assert t.find(f"{{{HP}}}lineBreak") is not None
    assert t.find(f"{{{HP}}}tab") is not None
    assert w.text(p) == "abc"


def test_characters_xml_forbids_are_left_out(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("a\x01b\ud800c")])]))
    (p,) = w.body()
    assert w.text(p) == "abc"


def test_page_breaks_start_the_next_block_on_a_new_page(tmp_path):
    def breaks(blocks) -> list[tuple[str, str]]:
        w = written(tmp_path, DocumentModel(blocks=blocks))
        return [(w.text(p), p.get("pageBreak")) for p in w.body()]

    assert breaks([P("one"), PageBreak(), P("two")]) == [("one", "0"), ("two", "1")]
    assert breaks([P("one"), PageBreak(), PageBreak(), P("two")]) == [("one", "0"), ("", "1"), ("two", "1")]
    assert breaks([P("one"), PageBreak()]) == [("one", "0")]
    assert breaks([PageBreak(), P("two")]) == [("", "0"), ("two", "1")]


def _field_runs(w: Written, p) -> list[list]:
    """The runs between each hp:fieldBegin's run and its hp:fieldEnd's run."""
    runs = p.findall(f"{{{HP}}}run")
    fields, inside = [], None
    for run in runs:
        if run.find(f"{{{HP}}}ctrl/{{{HP}}}fieldBegin") is not None:
            inside = []
        elif run.find(f"{{{HP}}}ctrl/{{{HP}}}fieldEnd") is not None:
            fields.append(inside)
            inside = None
        elif inside is not None:
            inside.append(run)
    return fields


def test_links_are_hangul_hyperlink_fields(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("링크", link=URL, underline=True, color="0563C1")]),
        Paragraph([Run("see "), Run("one", link=URL), Run("two", link=URL, bold=True), Run(" after")]),
        Paragraph([Run("see "), Run("below", link="#part", underline=True, color="0563C1")]),
        Paragraph([Run("tab\tin a link", link=URL)]),
    ]))
    single, double, inside, tab = w.body()
    (begin,) = single.iter(f"{{{HP}}}fieldBegin")
    assert begin.get("type") == "HYPERLINK"
    assert begin.find(f"{{{HP}}}parameters/{{{HP}}}stringParam[@name='Path']").text == URL
    ((run,),) = _field_runs(w, single)
    assert w.text(run) == "링크"
    char_pr = w.char_pr(run)
    assert char_pr.get("textColor") == "#0563C1"
    assert char_pr.find(f"{{{HH}}}underline").get("color") == "#0563C1"
    (field,) = _field_runs(w, double)
    assert [w.text(run) for run in field] == ["one", "two"]
    assert w.char_pr(field[1]).find(f"{{{HH}}}bold") is not None
    assert w.char_pr(field[0]).find(f"{{{HH}}}bold") is None
    assert w.text(double) == "see onetwo after"
    assert list(inside.iter(f"{{{HP}}}fieldBegin")) == []
    assert w.text(inside) == "see below"
    ((run,),) = _field_runs(w, tab)
    assert run.find(f"{{{HP}}}t/{{{HP}}}tab") is not None
    assert w.text(run) == "tabin a link"


def test_an_empty_link_is_written_as_plain_runs(tmp_path):
    """href="" has no target for Hangul to open, nor has one that clean() empties or that is
    only spaces; the runs stay plain, as a link inside the page does."""
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("see "), Run("here", link="", underline=True), Run(" and there", link="\x01"),
                   Run(" and", link=" "), Run(" below", link=" #part")])]))
    (p,) = w.body()
    assert list(p.iter(f"{{{HP}}}fieldBegin")) == []
    assert w.text(p) == "see here and there and below"


def _holds_something(run) -> bool:
    return any(child.tag != f"{{{HP}}}t" or len(child) or child.text for child in run)


def test_no_paragraph_keeps_a_stray_empty_run(tmp_path):
    body = Run("one", size=12, face="sans", color="333333")
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([body]), Paragraph([Run("x", link=URL), Run("y")]), PageBreak(),
        Paragraph([Run("Head", bold=True)], heading=1), Paragraph([Run("cap")], caption=True),
        Paragraph([Run("a"), Run("\x02"), Run("", link=URL), Run("\x03", link=URL), Run("b")]),
    ]))
    first, *rest = w.body()
    assert list(rest[-1].iter(f"{{{HP}}}fieldBegin")) == []
    assert w.text(rest[-1]) == "ab"
    runs = first.findall(f"{{{HP}}}run")
    assert runs[0].find(f"{{{HP}}}secPr") is not None
    assert all(_holds_something(run) for run in runs[1:])
    assert all(_holds_something(run) for p in rest for run in p.findall(f"{{{HP}}}run"))

    for blocks in ([Paragraph([body]), Paragraph([])], [PageBreak(), Paragraph([body])],
                   [Paragraph([body]), Paragraph([Run("\x02", size=20)])]):
        w = written(tmp_path, DocumentModel(blocks=blocks))
        empty = w.body()[1] if isinstance(blocks[0], Paragraph) else w.body()[0]
        (run,) = [run for run in empty.findall(f"{{{HP}}}run") if run.find(f"{{{HP}}}secPr") is None]
        assert not _holds_something(run)
        char_pr = w.char_pr(run)
        assert (char_pr.get("height"), char_pr.get("textColor")) == ("1200", "#333333")
        assert w.faces(char_pr)["latin"] == "Arial"

    w = written(tmp_path, DocumentModel(blocks=[P("one")]))
    (p,) = w.body()
    assert p.find(f".//{{{HP}}}secPr") is not None


def test_hangul_lays_the_text_out_itself(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("Head")], heading=1), P("one"), PageBreak(), P("two")]))
    assert list(w.section.iter(f"{{{HP}}}linesegarray")) == []


def test_an_empty_document_still_opens(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[]))
    assert len(w.body()) >= 1
    (run,) = [run for run in w.body()[0].findall(f"{{{HP}}}run") if run.find(f"{{{HP}}}secPr") is None]
    char_pr = w.char_pr(run)
    assert char_pr.get("height") == "1100"
    assert w.faces(char_pr)["latin"] == "Times New Roman"


def test_the_title_is_the_documents_title(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[P("Text")], title="Memo"))
    with zipfile.ZipFile(w.path) as archive:
        assert "<opf:title>Memo</opf:title>" in archive.read("Contents/content.hpf").decode()


@pytest.mark.parametrize("paragraph, message", [
    (Paragraph([Run("x", color="red")]), "is not six hex digits"),
    (Paragraph([Run("x", face="cursive")]), "has no Hangul face"),
    (Paragraph([Run("x")], align="distribute"), "has no Hangul alignment"),
])
def test_bad_colours_faces_and_alignments_are_refused(tmp_path, paragraph, message):
    path = tmp_path / "out.hwpx"
    with pytest.raises(ValueError, match=message):
        write_hwpx(DocumentModel(blocks=[paragraph]), path)
    assert not path.exists()


def test_a_file_the_check_refuses_is_not_written(tmp_path, monkeypatch):
    monkeypatch.setattr(hwpx, "validate_editor_open_safety", lambda data: types.SimpleNamespace(
        blocking_package_errors=("broken",), reopen_ok=False, reopen_error=None))
    path = tmp_path / "out.hwpx"
    with pytest.raises(ValueError, match="^the hwpx failed Hangul's open check:"):
        write_hwpx(DocumentModel(blocks=[P("Text")]), path)
    assert not path.exists()


def test_a_file_python_hwpx_finds_wrong_is_not_written(tmp_path, monkeypatch):
    monkeypatch.setattr(hwpx.HwpxDocument, "validate", lambda self: types.SimpleNamespace(issues=("bad",)))
    path = tmp_path / "out.hwpx"
    with pytest.raises(ValueError, match="^the hwpx failed validation:"):
        write_hwpx(DocumentModel(blocks=[P("Text")]), path)
    assert not path.exists()


def test_a_failed_write_leaves_no_partial_file(tmp_path, monkeypatch):
    def fail(src, dst):
        raise OSError("disk full")

    path = tmp_path / "out.hwpx"
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        write_hwpx(DocumentModel(blocks=[P("Text")]), path)
    assert list(tmp_path.iterdir()) == []
    path.write_bytes(b"old")
    with pytest.raises(OSError, match="disk full"):
        write_hwpx(DocumentModel(blocks=[P("Text")]), path)
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == b"old"


def item(text: str, list_id: int, level: int, ordered: bool, fmt: str, start: int = 1, **paragraph) -> ListItem:
    return ListItem(Paragraph([Run(text)], **paragraph), list_id=list_id, level=level, ordered=ordered,
                    format=fmt, start=start)


@pytest.mark.parametrize("fmt, number_format", [
    ("hangul", "HANGUL_SYLLABLE"), ("hangul-consonant", "HANGUL_JAMO"), ("lower-roman", "ROMAN_SMALL"),
    ("upper-alpha", "LATIN_CAPITAL"), ("georgian", "DIGIT")])
def test_lists_number_through_their_own_definitions(tmp_path, fmt, number_format):
    model = DocumentModel(blocks=[
        item("one", 7, 0, True, "decimal", start=3), item("가", 7, 1, True, fmt), item("나", 7, 1, True, fmt),
        P("cut"), item("two", 7, 0, True, "decimal"), item("다시", 7, 1, True, fmt)])
    assert write_hwpx(model, tmp_path / "count.hwpx")["lists"] == 1
    w = written(tmp_path, model)
    one, ga, na, _, two, again = w.body()
    kind, x, level = w.heading(one)
    assert (kind, level) == ("NUMBER", "0")
    assert w.heading(two) == ("NUMBER", x, "0")
    _, y, _ = w.heading(ga)
    assert w.heading(ga) == w.heading(na) == ("NUMBER", y, "1")
    kind, z, level = w.heading(again)
    assert (kind, level) == ("NUMBER", "1")
    assert len({x, y, z}) == 3
    head = w.head(x, 1)
    assert (head.get("numFormat"), head.text, head.get("start")) == ("DIGIT", "^1.", "3")
    head = w.head(y, 2)
    assert (head.get("numFormat"), head.text, head.get("start")) == (number_format, "^2.", "1")
    assert all(len(w.numbering(n).findall(f"{{{HH}}}paraHead")) == 10 for n in (x, y, z))


def test_bullets_are_hangul_bullets(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        item("disc", 1, 0, False, "disc"), P("cut"), item("circle", 2, 0, False, "circle"),
        item("square", 3, 0, False, "square"), item("arrow", 4, 0, False, '"→ "'), P("cut"),
        item("disc again", 5, 0, False, "disc"),
        item("numbered", 6, 0, True, "decimal"), item("nested", 6, 1, False, "disc")]))
    disc, _, circle, square, arrow, _, disc_again, _, nested = w.body()

    def char(p) -> str:
        kind, bullet, _ = w.heading(p)
        assert kind == "BULLET"
        return w.header.find(f".//{{{HH}}}bullet[@id='{bullet}']").get("char")

    assert [char(p) for p in (disc, circle, square, arrow)] == ["•", "◦", "▪", "→"]
    assert w.heading(disc_again) == w.heading(disc)
    assert char(nested) == "•"
    assert w.heading(nested)[2] == "1"


def test_a_list_item_starts_where_the_page_draws_its_marker(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[item("x", 1, 0, True, "decimal", indent_left=36, first_line=-18)]))
    (p,) = w.body()
    para_pr = w.para_pr(p)
    assert [w.margin(para_pr, side) for side in ("left", "intent")] == [1800, 0]
    _, numbering, _ = w.heading(p)
    assert w.head(numbering, 1).get("autoIndent") == "1"


def test_an_item_numbered_by_a_callout_hangs_after_its_ring(tmp_path):
    callout = ListItem(Paragraph([Run("①\t", color="C00000"), Run("text")], indent_left=18, first_line=-18),
                       list_id=1, level=0, ordered=False, format="none")
    w = written(tmp_path, DocumentModel(blocks=[callout]))
    (p,) = w.body()
    para_pr = w.para_pr(p)
    assert w.heading(p)[0] == "NONE"
    assert [w.margin(para_pr, side) for side in ("left", "intent")] == [0, -1800]
    tab_pr = w.header.find(f".//{{{HH}}}tabPr[@id='{para_pr.get('tabPrIDRef')}']")
    assert tab_pr.get("autoTabLeft") == "1"


def test_the_outline_numbering_stays_blank_beside_lists(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("Head")], heading=1), item("one", 1, 0, True, "decimal")]))
    _, listed = w.body()
    outline = w.section.find(f".//{{{HP}}}secPr").get("outlineShapeIDRef")
    heads = w.numbering(outline).findall(f"{{{HH}}}paraHead")
    assert len(heads) == 10
    assert all((head.text or "") == "" for head in heads)
    kind, numbering, _ = w.heading(listed)
    assert kind == "NUMBER" and numbering != outline


def test_a_list_deeper_than_hangul_is_refused(tmp_path):
    path = tmp_path / "out.hwpx"
    with pytest.raises(ValueError, match="Hangul numbers levels 0 to 9"):
        write_hwpx(DocumentModel(blocks=[item("deep", 1, 10, True, "decimal")]), path)
    assert not path.exists()


def test_a_marker_longer_than_one_character_hangs_before_its_text(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        item("text", 1, 0, False, '"-- "', indent_left=18, first_line=-18),
        item("arrow", 2, 0, False, '"→ "', indent_left=18, first_line=-18)]))
    long, short = w.body()
    para_pr = w.para_pr(long)
    assert w.heading(long)[0] == "NONE"
    assert [w.margin(para_pr, side) for side in ("left", "intent")] == [0, -1800]
    tab_pr = w.header.find(f".//{{{HH}}}tabPr[@id='{para_pr.get('tabPrIDRef')}']")
    assert tab_pr.get("autoTabLeft") == "1"
    marker = run_of(w, long, "--")
    assert marker.find(f"{{{HP}}}t/{{{HP}}}tab") is not None
    assert w.text(long) == "--text"
    assert w.heading(short)[0] == "BULLET"
    assert w.text(short) == "arrow"


def test_an_empty_bullet_label_hangs_without_a_head(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[item("text", 1, 0, False, '""', indent_left=18, first_line=-18)]))
    (p,) = w.body()
    para_pr = w.para_pr(p)
    assert w.heading(p)[0] == "NONE"
    assert [w.margin(para_pr, side) for side in ("left", "intent")] == [0, -1800]
    assert w.header.find(f".//{{{HH}}}tabPr[@id='{para_pr.get('tabPrIDRef')}']").get("autoTabLeft") == "1"
    assert w.text(p) == "text"


def test_an_ordered_item_without_a_marker_has_no_head(tmp_path):
    def numberings(w: Written) -> int:
        return len(w.header.findall(f".//{{{HH}}}numbering"))

    plain = numberings(written(tmp_path, DocumentModel(blocks=[P("text")])))
    w = written(tmp_path, DocumentModel(blocks=[item("aside", 1, 0, True, "none")]))
    (p,) = w.body()
    assert w.heading(p)[0] == "NONE"
    assert numberings(w) == plain
    w = written(tmp_path, DocumentModel(blocks=[
        item("one", 1, 0, True, "decimal"), item("aside", 1, 0, True, "none"), item("two", 1, 0, True, "decimal")]))
    one, aside, two = w.body()
    kind, numbering, _ = w.heading(one)
    assert kind == "NUMBER"
    assert w.heading(two) == w.heading(one)
    assert w.heading(aside)[0] == "NONE"
    assert numberings(w) == plain + 1


def test_every_paragraph_shape_is_used(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        P("text"), Paragraph([Run("Head")], heading=1),
        item("one", 1, 0, True, "decimal", indent_left=36, first_line=-18),
        item("가", 1, 1, True, "hangul", indent_left=54, first_line=-18),
        item("dot", 1, 1, False, "disc", indent_left=54, first_line=-18), item("two", 1, 0, True, "decimal"),
        item("dash", 2, 0, False, '"-- "', indent_left=18, first_line=-18),
        ListItem(Paragraph([Run("①\t"), Run("callout")], indent_left=18, first_line=-18),
                 list_id=3, level=0, ordered=False, format="none")]))
    used = {element.get("paraPrIDRef") for root in (w.header, w.section)
            for element in root.iter() if element.get("paraPrIDRef") is not None}
    assert {para_pr.get("id") for para_pr in w.header.iter(f"{{{HH}}}paraPr")} <= used
