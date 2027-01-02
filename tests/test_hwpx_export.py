import io
import math
import os
import sys
import types
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest

hwpx = pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.document.model import (  # noqa: E402
    Border, Cell, DocumentModel, ListItem, PageBreak, PageSetup, Paragraph, Picture, Run, Table, read_document)
from html_mcp_web.hwpx_export import (  # noqa: E402
    COLUMN_FLOOR_EXTRA, FACES, border_mm, image_format, normalized_table, page_margins, write_hwpx)
from tests.documents import (  # noqa: E402
    DOCUMENT_BODY, build_document, call, read_built, save_png, serve_project)
from tests.html_chrome import needs_browser  # noqa: E402

HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HH = "http://www.hancom.co.kr/hwpml/2011/head"
HC = "http://www.hancom.co.kr/hwpml/2011/core"
ALL_SCRIPTS = ("hangul", "latin", "hanja", "japanese", "other", "symbol", "user")
URL = "https://example.com/a?b=1&c=2"


@dataclass
class Written:
    """A written hwpx: its path, the lxml roots of its header and first section, its zip's
    entry names and the writer's report."""

    path: Path
    header: etree._Element
    section: etree._Element
    names: list[str]
    report: dict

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
            for script in ALL_SCRIPTS}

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
    result = write_hwpx(model, path)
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
                       etree.fromstring(archive.read("Contents/section0.xml")), archive.namelist(), result)


def P(text: str) -> Paragraph:
    return Paragraph([Run(text)])


def run_of(w: Written, p, text: str):
    """The hp:run of p whose text is ``text``."""
    return next(run for run in p.findall(f"{{{HP}}}run") if w.text(run) == text)


def test_every_paragraph_with_text_breaks_korean_between_words(tmp_path):
    """Hangul reads breakNonLatinWord="BREAK_WORD" as the word (어절) unit of its line break
    setting and "KEEP_WORD" as the character unit, the reverse of what the names say (python-hwpx's
    hwp5 conversion maps the binary 어절 bit to BREAK_WORD). Body text, headings, list items,
    table cells, header and footer all take the word unit."""
    item = ListItem(Paragraph([Run("항목")]), list_id=1, level=0, ordered=True, format="decimal")
    w = written(tmp_path, DocumentModel(
        blocks=[Paragraph([Run("제목")], heading=1), P("본문"), item,
                Table(widths=[100], rows=1, cells=[Cell(0, 0, [P("칸")])])],
        header=[P("머리말")], footer=[P("꼬리말")]))
    texted = [p for p in w.section.iter(f"{{{HP}}}p") if w.text(p) and not p.getparent().tag.endswith("run")]
    assert len(texted) >= 6
    assert {w.para_pr(p).find(f"{{{HH}}}breakSetting").get("breakNonLatinWord") for p in texted} == {"BREAK_WORD"}


def test_the_outline_numbering_adds_no_text_offset_to_a_heading(tmp_path):
    """A heading has no number, and Hangul would still set its text off by the number's 50 %
    gap: the outline numbering's levels all have textOffset 0, so headings stand at the margin."""
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("Head")], heading=1), P("Text")]))
    outline = w.section.find(f".//{{{HP}}}secPr").get("outlineShapeIDRef")
    heads = w.numbering(outline).findall(f"{{{HH}}}paraHead")
    assert len(heads) == 10
    assert {(head.text, head.get("textOffset")) for head in heads} == {(None, "0")}


def test_code_names_a_monospace_substitute_for_a_machine_without_consolas(tmp_path):
    """Hangul for Mac has no Consolas and drew code in the proportional 함초롬돋움: the font names
    Courier New, which macOS has, as its hh:substFont. The other Latin faces name none."""
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("code", face="mono"), Run("a", face="sans"),
                                                            Run("b")])]))
    fonts = {font.get("face"): font.find(f"{{{HH}}}substFont")
             for font in w.header.find(f".//{{{HH}}}fontface[@lang='LATIN']")}
    assert (fonts["Consolas"].get("face"), fonts["Consolas"].get("type")) == ("Courier New", "TTF")
    assert fonts["Arial"] is None and fonts["Times New Roman"] is None
    # The code run still points at Consolas.
    run = run_of(w, w.body()[0], "code")
    assert w.faces(w.char_pr(run))["latin"] == "Consolas"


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
    assert w.faces(char_pr) == {"latin": "Arial", **{s: "함초롬돋움" for s in ALL_SCRIPTS if s != "latin"}}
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
    assert para_pr.find(f"{{{HH}}}breakSetting").get("breakNonLatinWord") == "BREAK_WORD"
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
        "latin": latin, **{s: other for s in ALL_SCRIPTS if s != "latin"}}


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


def test_an_export_the_check_refuses_leaves_no_folder_it_made(tmp_path, monkeypatch):
    import html_mcp_web.hwpx_export as hwpx_export
    from html_mcp_web.server import _written_whole

    export = _written_whole(hwpx_export.export_hwpx)
    monkeypatch.setattr(hwpx_export, "read_document", lambda url, project: DocumentModel(blocks=[P("Text")]))
    monkeypatch.setattr(hwpx, "validate_editor_open_safety", lambda data: types.SimpleNamespace(
        blocking_package_errors=("broken",), reopen_ok=False, reopen_error=None))
    with pytest.raises(ValueError, match="^the hwpx failed Hangul's open check:"):
        export("unused", tmp_path / "export" / "deep" / "memo.hwpx", tmp_path)
    assert list(tmp_path.iterdir()) == []
    # A folder that was there before the export stays, with what it holds.
    (tmp_path / "export").mkdir()
    with pytest.raises(ValueError):
        export("unused", tmp_path / "export" / "memo.hwpx", tmp_path)
    assert (tmp_path / "export").is_dir() and list((tmp_path / "export").iterdir()) == []


def test_a_name_as_long_as_a_file_name_may_be_is_written(tmp_path):
    """An alias of 80 Hangul characters makes a 245-byte file name; the file written beside it
    first must not be longer than a file name may be."""
    from html_mcp_web.server import _written_whole

    path = tmp_path / ("가" * 80 + ".hwpx")
    write = _written_whole(lambda url, out, project: write_hwpx(DocumentModel(blocks=[P("Text")]), out))
    write("unused", path, tmp_path)
    assert path.is_file() and [entry.name for entry in tmp_path.iterdir()] == [path.name]


def test_a_file_python_hwpx_finds_wrong_is_not_written(tmp_path, monkeypatch):
    monkeypatch.setattr(hwpx.HwpxDocument, "validate", lambda self: types.SimpleNamespace(issues=("bad",)))
    path = tmp_path / "out.hwpx"
    with pytest.raises(ValueError, match="^the hwpx failed validation:"):
        write_hwpx(DocumentModel(blocks=[P("Text")]), path)
    assert not path.exists()


def test_a_failed_write_leaves_no_partial_file(tmp_path, monkeypatch):
    def fail(src, dst):
        raise OSError("disk full")

    from html_mcp_web.server import _written_whole

    def write(url, out, project):
        return write_hwpx(DocumentModel(blocks=[P("Text")]), out)

    path = tmp_path / "out.hwpx"
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        _written_whole(write)("unused", path, tmp_path)
    assert list(tmp_path.iterdir()) == []
    path.write_bytes(b"old")
    with pytest.raises(OSError, match="disk full"):
        _written_whole(write)("unused", path, tmp_path)
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == b"old"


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


@needs_browser
def test_two_sublists_in_one_item_each_restart_their_numbering(tmp_path):
    """The second <ol> of an item is a list of its own: Hangul's numbering of the first would
    count on (다, 라), so each sub-list has a numbering and starts at its own start, while the
    outer list counts on through both."""
    _, model = read_built(tmp_path, """
<ol>
<li>one
<ol style="list-style-type: hangul"><li>a</li><li>b</li></ol>
<ol style="list-style-type: hangul"><li>c</li><li>d</li></ol>
</li>
<li>two</li>
</ol>
<p>interruption</p>
<ol start="3"><li>three</li></ol>""")
    w = written(tmp_path, model)
    one, a, b, c, d, two, _, three = w.body()
    assert w.heading(a)[1] == w.heading(b)[1] != w.heading(c)[1] == w.heading(d)[1]
    assert w.heading(one)[1] == w.heading(two)[1] not in {w.heading(a)[1], w.heading(c)[1]}
    assert w.head(w.heading(a)[1], 2).get("start") == w.head(w.heading(c)[1], 2).get("start") == "1"
    assert w.head(w.heading(three)[1], 1).get("start") == "3"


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


def tables(w: Written) -> list:
    return list(w.section.iter(f"{{{HP}}}tbl"))


def grid(tbl) -> dict[tuple[int, int], etree._Element]:
    """The hp:tc of a table by the row and column it starts at."""
    def at(tc):
        address = tc.find(f"{{{HP}}}cellAddr")
        return int(address.get("rowAddr")), int(address.get("colAddr"))
    return {at(tc): tc for tc in tbl.iter(f"{{{HP}}}tc")}


def holder(tbl):
    """The hp:p whose run holds a table."""
    return tbl.getparent().getparent()


def border_fill(w: Written, element):
    return w.header.find(f".//{{{HH}}}borderFill[@id='{element.get('borderFillIDRef')}']")


def sides(w: Written, element) -> dict[str, tuple[str, str, str]]:
    fill = border_fill(w, element)
    return {side: (line.get("type"), line.get("width"), line.get("color"))
            for side in ("top", "right", "bottom", "left") for line in [fill.find(f"{{{HH}}}{side}Border")]}


def span(tc) -> tuple[str, str]:
    cell_span = tc.find(f"{{{HP}}}cellSpan")
    return cell_span.get("rowSpan"), cell_span.get("colSpan")


def valign(tc) -> str:
    return tc.find(f"{{{HP}}}subList").get("vertAlign")


def table_of(rows: int, **table) -> Table:
    return Table(widths=[144, 144], rows=rows, cells=[Cell(r, c, [P(f"{r}.{c}")]) for r in range(rows)
                                                      for c in range(2)], **table)


def test_tables_keep_merges_widths_borders_and_head(tmp_path):
    table = Table(widths=[72, 144, 144], rows=3, header_rows=2, cells=[
        Cell(0, 0, [P("corner")], rowspan=2, fill="EEEEEE", valign="middle"),
        Cell(0, 1, [P("head")], colspan=2),
        Cell(1, 1, [P("b")]), Cell(1, 2, [P("c")]),
        Cell(2, 0, [P("d")]), Cell(2, 1, [P("e")]), Cell(2, 2, [P("f")], valign="bottom")])
    w = written(tmp_path, DocumentModel(blocks=[P("before"), table]))
    (tbl,) = tables(w)
    assert (tbl.get("rowCnt"), tbl.get("colCnt"), tbl.get("repeatHeader")) == ("3", "3", "1")
    cells = grid(tbl)
    assert {at: tc.find(f"{{{HP}}}cellSz").get("width") for at, tc in cells.items()} == {
        (0, 0): "7200", (0, 1): "28800", (1, 1): "14400", (1, 2): "14400",
        (2, 0): "7200", (2, 1): "14400", (2, 2): "14400"}
    assert (span(cells[0, 0]), span(cells[0, 1])) == (("2", "1"), ("1", "2"))
    assert {at: tc.get("header") for at, tc in cells.items()} == {
        (0, 0): "1", (0, 1): "1", (1, 1): "1", (1, 2): "1", (2, 0): "0", (2, 1): "0", (2, 2): "0"}
    assert (valign(cells[0, 0]), valign(cells[2, 2]), valign(cells[1, 1])) == ("CENTER", "BOTTOM", "TOP")
    assert {at: w.text(tc) for at, tc in cells.items()} == {
        (0, 0): "corner", (0, 1): "head", (1, 1): "b", (1, 2): "c", (2, 0): "d", (2, 1): "e", (2, 2): "f"}
    brush = border_fill(w, cells[0, 0]).find(f"{{{HC}}}fillBrush/{{{HC}}}winBrush")
    assert brush.get("faceColor") == "#EEEEEE"
    assert border_fill(w, cells[1, 1]).find(f"{{{HC}}}fillBrush") is None


def test_cell_borders_take_hangul_widths(tmp_path):
    assert (border_mm(1.0), border_mm(0.5), border_mm(0.75), border_mm(0), border_mm(100)) == (
        0.4, 0.2, 0.25, 0.1, 5.0)
    drawn = Cell(0, 0, [P("a")], borders={"top": Border(1.0, "000000"), "right": Border(0.5, "112233"),
                                          "bottom": Border(0.75, "000000"), "left": None})
    table = Table(widths=[72, 72], rows=2, cells=[drawn, Cell(0, 1, [P("b")]), Cell(1, 0, [])])
    w = written(tmp_path, DocumentModel(blocks=[P("before"), table]))
    (tbl,) = tables(w)
    cells = grid(tbl)
    assert sides(w, cells[0, 0]) == {"top": ("SOLID", "0.4 mm", "#000000"), "right": ("SOLID", "0.2 mm", "#112233"),
                                     "bottom": ("SOLID", "0.25 mm", "#000000"),
                                     "left": ("NONE", "0.1 mm", "#BFBFBF")}
    # The table, and (1, 1), which no cell of the model covers, draw no line.
    for element in (tbl, cells[1, 1]):
        assert {kind for kind, _, _ in sides(w, element).values()} == {"NONE"}
    # An empty cell and an uncovered one hold an empty line in the body's shapes.
    before = w.body()[0]
    text_run = run_of(w, before, "before")
    for at in ((1, 0), (1, 1)):
        (p,) = cells[at].findall(f"{{{HP}}}subList/{{{HP}}}p")
        assert p.get("paraPrIDRef") == before.get("paraPrIDRef")
        assert [run.get("charPrIDRef") for run in p.findall(f"{{{HP}}}run")] == [text_run.get("charPrIDRef")]


def test_a_table_sits_in_its_line_as_the_page_places_it(tmp_path):
    table = Table(widths=[72], rows=1, cells=[Cell(0, 0, [P("x")])], align="right", space_before=12,
                  cell_margins=(2, 5, 2.5, 5.5))
    w = written(tmp_path, DocumentModel(blocks=[P("before"), table]))
    (tbl,) = tables(w)
    assert tbl.find(f"{{{HP}}}pos").get("treatAsChar") == "1"
    para_pr = w.para_pr(holder(tbl))
    assert para_pr.find(f"{{{HH}}}align").get("horizontal") == "RIGHT"
    assert w.margin(para_pr, "prev") == 1200
    assert w.line_spacing(para_pr) == ("PERCENT", 100)
    in_margin = tbl.find(f"{{{HP}}}inMargin")
    assert {side: in_margin.get(side) for side in ("top", "right", "bottom", "left")} == {
        "top": "200", "right": "500", "bottom": "250", "left": "550"}

    model = DocumentModel(blocks=[P("before"), table_of(1), table_of(1)])
    w = written(tmp_path, model)
    before, first, second = w.body()
    assert [len(list(p.iter(f"{{{HP}}}tbl"))) for p in (first, second)] == [1, 1]
    assert write_hwpx(model, tmp_path / "count.hwpx")["tables"] == 2


def test_a_table_taller_than_a_page_flows_and_repeats_its_head(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        P("before"), table_of(80, header_rows=1, align="center"), P("between"), table_of(3)]))
    long, short = tables(w)
    assert (long.get("pageBreak"), long.get("repeatHeader")) == ("CELL", "1")
    position = long.find(f"{{{HP}}}pos")
    assert (position.get("treatAsChar"), position.get("horzAlign")) == ("0", "CENTER")
    assert long.get("rowCnt") == "80" and len(long.findall(f"{{{HP}}}tr")) == 80
    assert w.text(long).endswith("79.079.1")
    assert short.find(f"{{{HP}}}pos").get("treatAsChar") == "1"


def test_a_head_that_cannot_repeat_is_not_marked(tmp_path):
    """Hangul cannot split a table whose header run covers every row, or one whose header run
    and a first body row do not fit a page: it moved such a table whole to a page and lost its
    foot. Those tables repeat no head: no repeatHeader and no header cell marks. A head that
    does repeat keeps both."""
    def marks(table):
        w = written(tmp_path, DocumentModel(blocks=[P("before"), table]))
        (tbl,) = tables(w)
        assert tbl.get("pageBreak") == "CELL" and tbl.find(f"{{{HP}}}pos").get("treatAsChar") == "0"
        return tbl.get("repeatHeader"), {tc.get("header") for tc in grid(tbl).values()}

    assert marks(table_of(90, header_rows=90)) == ("0", {"0"})
    assert marks(table_of(90, header_rows=1)) == ("1", {"0", "1"})
    tall = [Cell(r, c, [Paragraph([Run("x")], line_height=300)]) for r in range(3) for c in range(2)]
    assert marks(Table(widths=[144, 144], rows=3, header_rows=2, cells=tall)) == ("0", {"0"})


def test_a_row_no_cell_starts_in_is_dropped_before_merging(tmp_path):
    table = Table(widths=[72, 72], rows=2, cells=[Cell(0, 0, [P("a")], rowspan=2), Cell(0, 1, [P("b")], rowspan=2)])
    w = written(tmp_path, DocumentModel(blocks=[P("before"), table]))
    (tbl,) = tables(w)
    assert tbl.get("rowCnt") == "1"
    cells = grid(tbl)
    assert [span(cells[0, c]) for c in range(2)] == [("1", "1"), ("1", "1")]
    assert [w.text(cells[0, c]) for c in range(2)] == ["a", "b"]

    normalized = normalized_table(Table(widths=[50, 50, 50], rows=2, cells=[
        Cell(0, 0, [], colspan=2), Cell(0, 2, []), Cell(1, 0, [], colspan=2), Cell(1, 2, [])]))
    assert normalized.widths == [100, 50]
    assert [(c.row, c.column, c.rowspan, c.colspan) for c in normalized.cells] == [
        (0, 0, 1, 1), (0, 1, 1, 1), (1, 0, 1, 1), (1, 1, 1, 1)]

    # A head row dropped lowers the head with it: two head rows that are one become one.
    head = Table(widths=[72, 72], rows=3, header_rows=2, cells=[
        Cell(0, 0, [P("h")], rowspan=2), Cell(0, 1, [P("i")], rowspan=2), Cell(2, 0, [P("x")]), Cell(2, 1, [P("y")])])
    assert (normalized_table(head).rows, normalized_table(head).header_rows) == (2, 1)
    w = written(tmp_path, DocumentModel(blocks=[P("before"), head]))
    (tbl,) = tables(w)
    assert (tbl.get("rowCnt"), tbl.get("repeatHeader")) == ("2", "1")
    assert {at: tc.get("header") for at, tc in grid(tbl).items()} == {
        (0, 0): "1", (0, 1): "1", (1, 0): "0", (1, 1): "0"}


def test_a_head_row_a_cell_crosses_is_not_repeated(tmp_path):
    def heads(header_rows: int):
        table = Table(widths=[72, 72], rows=3, header_rows=header_rows, cells=[
            Cell(0, 0, [P("tall")], rowspan=2), Cell(0, 1, [P("h")]), Cell(1, 1, [P("x")]),
            Cell(2, 0, [P("y")]), Cell(2, 1, [P("z")])])
        (tbl,) = tables(written(tmp_path, DocumentModel(blocks=[P("before"), table])))
        return tbl.get("repeatHeader"), sorted(at for at, tc in grid(tbl).items() if tc.get("header") == "1")

    assert heads(1) == ("0", [])
    assert heads(2) == ("1", [(0, 0), (0, 1), (1, 1)])


@pytest.mark.parametrize("cells, message", [
    ([Cell(0, 0, [], colspan=2), Cell(0, 1, [])], "two cells of a table both take row 0, column 1"),
    ([Cell(0, 0, [], rowspan=2), Cell(1, 0, [])], "two cells of a table both take row 1, column 0"),
    ([Cell(0, 0, []), Cell(0, 0, [])], "two cells of a table both take row 0, column 0"),
    ([Cell(1, 0, [], rowspan=2)], "a cell reaches past the table's grid"),
    ([Cell(0, 1, [], colspan=2)], "a cell reaches past the table's grid"),
])
def test_cells_that_overlap_are_refused(tmp_path, cells, message):
    with pytest.raises(ValueError, match=message):
        write_hwpx(DocumentModel(blocks=[Table(widths=[72, 72], rows=2, cells=cells)]), tmp_path / "out.hwpx")
    assert not (tmp_path / "out.hwpx").exists()


def test_a_document_opening_with_a_table_puts_it_in_the_first_paragraph(tmp_path):
    """Hangul does not hide an empty first line (hideFirstEmptyLine is not honoured), so the
    table stands in the paragraph that holds the section settings, as Hangul writes it, and no
    empty line comes before it. The header and footer, which that paragraph holds, stay."""
    w = written(tmp_path, DocumentModel(blocks=[table_of(1), P("after")], header=[P("Head")], footer=[P("Foot")]))
    first, after = w.body()
    (tbl,) = tables(w)
    assert holder(tbl) is first
    assert first.find(f".//{{{HP}}}secPr") is not None
    assert w.text(after) == "after"
    assert w.text(story(w, "header")) == "Head" and w.text(story(w, "footer")) == "Foot"
    assert w.section.find(f".//{{{HP}}}visibility").get("hideFirstEmptyLine") == "0"
    # The paragraph takes the table's line shape: no gap above it and its alignment.
    assert w.margin(w.para_pr(first), "prev") == 0
    # Tables after other blocks stand in their own paragraphs, and a break before one is kept.
    w = written(tmp_path, DocumentModel(blocks=[P("first"), table_of(1)]))
    assert [holder(tbl) is p for tbl in tables(w) for p in w.body()] == [False, True]


def test_a_page_break_before_a_table_moves_the_table(tmp_path):
    for table in (table_of(1), table_of(80)):
        w = written(tmp_path, DocumentModel(blocks=[P("one"), PageBreak(), table]))
        (tbl,) = tables(w)
        assert [p.get("pageBreak") for p in w.body()] == ["0", "1"]
        assert holder(tbl).get("pageBreak") == "1"
        assert tbl.find(f"{{{HP}}}pos").get("treatAsChar") == ("0" if table.rows == 80 else "1")


def test_lists_in_a_cell_are_paragraphs_with_their_markers(tmp_path):
    table = Table(widths=[144], rows=1, cells=[Cell(0, 0, [P("1. a"), P("2. b")])])
    w = written(tmp_path, DocumentModel(blocks=[P("before"), table]))
    (tbl,) = tables(w)
    paragraphs = tbl.findall(f".//{{{HP}}}subList/{{{HP}}}p")
    assert [w.text(p) for p in paragraphs] == ["1. a", "2. b"]
    assert {heading.get("type") for p in paragraphs for heading in w.para_pr(p).iter(f"{{{HH}}}heading")} == {"NONE"}


def test_a_column_narrower_than_hangul_draws_is_widened_from_the_widest(tmp_path):
    """Hangul draws a column no narrower than its cells' side margins and 283; a narrower one is
    widened to that, taken from the widest columns, so the table keeps its width."""
    def widths(table: Table) -> tuple:
        (tbl,) = tables(written(tmp_path, DocumentModel(blocks=[P("before"), table])))
        cells = grid(tbl)
        in_margin = tbl.find(f"{{{HP}}}inMargin")
        return (int(tbl.find(f"{{{HP}}}sz").get("width")),
                [int(cells[0, c].find(f"{{{HP}}}cellSz").get("width")) for c in range(len(table.widths))],
                {side: int(in_margin.get(side)) for side in ("left", "right", "top", "bottom")})

    def row(*w: float, padding=(4, 9, 4, 9)) -> Table:
        return Table(widths=list(w), rows=1, cells=[Cell(0, c, [P(str(c))]) for c in range(len(w))],
                     cell_margins=padding)

    padding = {"left": 900, "right": 900, "top": 400, "bottom": 400}
    assert widths(row(200, 15)) == (21500, [21500 - 2083, 2083], padding)
    total, (a, b, narrow), kept = widths(row(100, 100, 5))
    assert (total, sorted((a, b)), narrow, kept) == (20500, [9208, 9209], 2083, padding)
    # Two columns of 10 pt cannot both hold 9 pt of padding each side: the padding goes down
    # until they fit, and the widths stay.
    total, columns, lowered = widths(row(10, 10))
    assert (total, columns) == (2000, [1000, 1000])
    assert (lowered["top"], lowered["bottom"]) == (400, 400)
    assert 0 < lowered["left"] == lowered["right"] and lowered["left"] + lowered["right"] + 283 <= 1000


def inline(tbl) -> bool:
    return tbl.find(f"{{{HP}}}pos").get("treatAsChar") == "1"


WORDS = " ".join(["several"] * 60)


@pytest.mark.parametrize("table", [
    # Taller than the page only through their line spacing, their mixed shapes or their padding.
    Table(widths=[451], rows=30, cells=[Cell(r, 0, [Paragraph([Run(f"row {r}")], line_height=30)])
                                        for r in range(30)], cell_margins=(4, 5, 4, 5)),
    Table(widths=[451], rows=30, cells=[Cell(r, 0, [Paragraph([Run("Bold:", bold=True), Run(" " + WORDS)])])
                                        for r in range(30)]),
    table_of(50),
])
def test_a_table_the_writer_finds_tall_flows(tmp_path, table):
    (tbl,) = tables(written(tmp_path, DocumentModel(blocks=[P("before"), table])))
    assert not inline(tbl)
    assert tbl.get("pageBreak") == "CELL"


def test_a_short_table_stays_in_its_line(tmp_path):
    (tbl,) = tables(written(tmp_path, DocumentModel(blocks=[P("before"), table_of(5)])))
    assert inline(tbl)


@pytest.mark.parametrize("align, horizontal", [("left", "LEFT"), ("right", "RIGHT")])
def test_a_flowing_table_keeps_its_alignment(tmp_path, align, horizontal):
    (tbl,) = tables(written(tmp_path, DocumentModel(blocks=[P("before"), table_of(80, align=align)])))
    position = tbl.find(f"{{{HP}}}pos")
    assert (position.get("treatAsChar"), position.get("horzAlign")) == ("0", horizontal)


def test_a_link_in_a_cell_is_a_hyperlink_field(tmp_path):
    table = Table(widths=[144], rows=1, cells=[Cell(0, 0, [
        Paragraph([Run("x", link=URL), Run(" y\tz")]), Paragraph([Run("see "), Run("there", link=URL)])])])
    w = written(tmp_path, DocumentModel(blocks=[P("before"), table]))
    (tbl,) = tables(w)
    first, second = tbl.findall(f".//{{{HP}}}subList/{{{HP}}}p")
    assert [[w.text(run) for run in field] for field in _field_runs(w, first) + _field_runs(w, second)] == [
        ["x"], ["there"]]
    (begin, _) = tbl.iter(f"{{{HP}}}fieldBegin")
    assert begin.find(f"{{{HP}}}parameters/{{{HP}}}stringParam[@name='Path']").text == URL
    assert (w.text(first), w.text(second)) == ("x yz", "see there")
    assert first.find(f".//{{{HP}}}tab") is not None


def test_the_column_floor_is_python_hwpxs():
    from hwpx.oxml.table_sizes import COLUMN_FLOOR_EXTRA as python_hwpx

    assert COLUMN_FLOOR_EXTRA == python_hwpx


def test_a_table_of_no_width_still_opens(tmp_path):
    table = Table(widths=[0, 0], rows=1, cells=[Cell(0, 0, [P("a")]), Cell(0, 1, [P("b")])])
    (tbl,) = tables(written(tmp_path, DocumentModel(blocks=[P("before"), table])))
    widths = [int(tc.find(f"{{{HP}}}cellSz").get("width")) for tc in grid(tbl).values()]
    assert widths == [283, 283]


def image(fmt: str, size=(30, 15), mode="RGB") -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new(mode, size, 200).save(buffer, format=fmt)
    return buffer.getvalue()


def pictures(element) -> list:
    return list(element.iter(f"{{{HP}}}pic"))


def size(pic) -> tuple[int, int]:
    current = pic.find(f"{{{HP}}}curSz")
    return int(current.get("width")), int(current.get("height"))


def bin_data(w: Written) -> dict[str, bytes]:
    with zipfile.ZipFile(w.path) as archive:
        return {name: archive.read(name) for name in w.names if name.startswith("BinData/")}


def item_ref(pic) -> str:
    return pic.find(f"{{{HC}}}img").get("binaryItemIDRef")


def test_pictures_are_embedded_at_their_drawn_size(tmp_path):
    png = image("PNG")
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run(picture=Picture(png, 72, 36))], align="center")]))
    (p,) = w.body()
    (pic,) = pictures(p)
    assert pic.find(f"{{{HP}}}pos").get("treatAsChar") == "1"
    assert size(pic) == (7200, 3600)
    assert w.para_pr(p).find(f"{{{HH}}}align").get("horizontal") == "CENTER"
    ((name, data),) = bin_data(w).items()
    assert name.endswith(".png") and data == png
    assert w.report["pictures"] == 1
    assert "notes" not in w.report


def test_inline_math_sits_in_its_line(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("앞 "), Run(picture=Picture(image("PNG"), 20, 10)), Run(" 뒤")])]))
    (p,) = w.body()
    runs = [run for run in p.findall(f"{{{HP}}}run") if run.find(f"{{{HP}}}secPr") is None]
    assert [("pic" if run.find(f"{{{HP}}}pic") is not None else w.text(run)) for run in runs] == ["앞 ", "pic", " 뒤"]


def test_the_same_picture_is_embedded_once(tmp_path):
    png = image("PNG")
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run(picture=Picture(png, 30, 15))]),
                                                Paragraph([Run(picture=Picture(png, 60, 30))])]))
    (name,) = bin_data(w)
    first, second = pictures(w.section)
    assert item_ref(first) == item_ref(second) == Path(name).stem
    assert w.report["pictures"] == 2


def test_pictures_keep_their_format_or_become_png(tmp_path):
    from PIL import Image

    def entry(data: bytes) -> tuple[str, bytes]:
        w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run(picture=Picture(data, 30, 15))])]))
        ((name, stored),) = bin_data(w).items()
        return Path(name).suffix, stored

    jpeg, gif, bmp = image("JPEG"), image("GIF"), image("BMP")
    assert entry(jpeg) == (".jpg", jpeg)
    assert entry(gif) == (".gif", gif)
    assert entry(bmp) == (".bmp", bmp)
    for converted in (image("WEBP"), image("TIFF", mode="CMYK"), image("TIFF", mode="I")):
        suffix, stored = entry(converted)
        assert suffix == ".png"
        with Image.open(io.BytesIO(stored)) as picture:
            assert (picture.format, picture.size) == ("PNG", (30, 15))
    for broken in (b"not an image", image("PNG")[:40]):
        with pytest.raises(ValueError, match="not an image Hangul can show"):
            image_format(broken)


def test_a_picture_in_a_cell_is_embedded(tmp_path):
    table = Table(widths=[144], rows=1, cells=[Cell(0, 0, [Paragraph([Run(picture=Picture(image("PNG"), 72, 36))])])])
    (tbl,) = tables(written(tmp_path, DocumentModel(blocks=[P("before"), table])))
    (tc,) = grid(tbl).values()
    (pic,) = pictures(tc)
    assert size(pic) == (7200, 3600)


BODY = (210 - 2 * 25.4) * 72 / 25.4


def test_a_picture_wider_than_the_page_is_scaled_to_its_line(tmp_path):
    wide = Run(picture=Picture(image("PNG"), 1000, 500))
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([wide]), Paragraph([wide], indent_left=36), Paragraph([wide], first_line=20),
        # A numbered item's text, and a picture in it, starts after its number, 36 pt in.
        ListItem(Paragraph([wide], indent_left=36, first_line=-18), list_id=1, level=0, ordered=True,
                 format="decimal")]))

    def fitted(line: float) -> tuple[int, int]:
        return math.floor(line * 100), round(50000 * math.floor(line * 100) / 100000)

    assert [size(pic) for pic in pictures(w.section)] == [
        fitted(BODY), fitted(BODY - 36), fitted(BODY - 20), fitted(BODY - 36)]


def test_a_picture_wider_than_its_cell_is_scaled_to_fit(tmp_path):
    table = Table(widths=[144], rows=1, cell_margins=(0, 9, 0, 9),
                  cells=[Cell(0, 0, [Paragraph([Run(picture=Picture(image("PNG"), 300, 150))])])])
    (tbl,) = tables(written(tmp_path, DocumentModel(blocks=[P("before"), table])))
    (pic,) = pictures(tbl)
    assert size(pic) == (12600, 6300)


@pytest.mark.parametrize("width, height, rows, flows", [
    # Ten rows of pictures 100 pt tall are taller than half the page's body.
    (50, 100, 10, True),
    # A picture 1500 pt tall but far wider than its cell is drawn 63 pt tall.
    (3000, 1500, 1, False),
])
def test_pictures_in_cells_count_in_a_tables_height(tmp_path, width, height, rows, flows):
    picture = Picture(image("PNG"), width, height)
    table = Table(widths=[144], rows=rows, cell_margins=(0, 9, 0, 9),
                  cells=[Cell(row, 0, [Paragraph([Run(picture=picture)])]) for row in range(rows)])
    (tbl,) = tables(written(tmp_path, DocumentModel(blocks=[P("before"), table])))
    assert inline(tbl) is not flows


def test_a_picture_in_a_link_stays_in_its_run(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("see "), Run(picture=Picture(image("PNG"), 30, 15), link=URL)])]))
    (p,) = w.body()
    ((run,),) = _field_runs(w, p)
    assert run.find(f"{{{HP}}}pic") is not None


def test_a_picture_hangul_cannot_show_is_left_out_with_a_note(tmp_path):
    broken = image("PNG")[:40]
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("a"), Run(picture=Picture(broken, 30, 15)), Run("b")]),
        Paragraph([Run(picture=Picture(b"not an image", 30, 15))]),
        Paragraph([Run("see "), Run(picture=Picture(broken, 30, 15), link=URL)]),
        Paragraph([Run(picture=Picture(image("PNG"), 30, 15))]),
    ]))
    around, alone, linked, shown = w.body()
    assert w.text(around) == "ab"
    assert [run for run in alone.findall(f"{{{HP}}}run") if _holds_something(run)] == []
    assert list(linked.iter(f"{{{HP}}}fieldBegin")) == []
    assert pictures(w.section) == pictures(shown) and len(bin_data(w)) == 1
    assert w.report["pictures"] == 1
    assert w.report["notes"] == ["3 pictures were left out: not an image Hangul can show"]


EPS = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 30 15\n{} loop\n"


def test_only_images_a_browser_draws_are_read(tmp_path, monkeypatch):
    """An EPS would be drawn by Ghostscript, which a page can make run forever."""
    from PIL import EpsImagePlugin

    runs = []

    def ghostscript(*args, **kwargs):
        runs.append(args)
        raise OSError("Ghostscript ran")

    monkeypatch.setattr(EpsImagePlugin, "Ghostscript", ghostscript)
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("a"), Run(picture=Picture(EPS, 30, 15))])]))
    assert runs == []
    assert w.report["notes"] == ["1 picture was left out: not an image Hangul can show"]


def tiff_header(width: int, height: int) -> bytes:
    """A grey TIFF's header and directory for an image of ``width`` × ``height``, with no pixels:
    Pillow reads its size when it opens it and decodes nothing."""
    import struct

    entries = [(256, 4, width), (257, 4, height), (258, 3, 8), (259, 3, 1), (262, 3, 1), (273, 4, 0),
               (277, 3, 1), (278, 4, height), (279, 4, width * height)]
    directory = struct.pack("<H", len(entries)) + b"".join(
        struct.pack("<HHI", tag, kind, 1) + (struct.pack("<HH", value, 0) if kind == 3 else struct.pack("<I", value))
        for tag, kind, value in entries) + struct.pack("<I", 0)
    return b"II*\x00" + struct.pack("<I", 8) + directory


# Images to convert: over the export's 40 million pixels; over Pillow's warning limit; over its
# error limit.
GIANTS = [tiff_header(7000, 7000), tiff_header(10000, 10000), tiff_header(20000, 20000)]


@pytest.mark.parametrize("data", GIANTS, ids=["over-40-million", "over-pillow-warning", "over-pillow-error"])
def test_a_picture_too_large_is_refused_as_too_large(data):
    import warnings

    with pytest.raises(ValueError, match="larger than 40 million pixels"):
        image_format(data)
    # A warning made an error still says the picture is too large.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match="larger than 40 million pixels"):
            image_format(data)


def test_pictures_too_large_are_left_out_with_their_own_note(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run(picture=Picture(data, 30, 15)) for data in GIANTS] + [Run(picture=Picture(b"x", 30, 15))])]))
    assert pictures(w.section) == []
    assert w.report["notes"] == ["3 pictures were left out: larger than 40 million pixels",
                                 "1 picture was left out: not an image Hangul can show"]


def _halves(fmt: str, orientation: int | None, mode: str = "RGB") -> bytes:
    """A 30 x 15 picture, left half dark and right half light, with an EXIF orientation."""
    from PIL import Image

    picture = Image.new(mode, (30, 15), 30 if mode in ("L", "CMYK") else (30, 30, 30))
    picture.paste(230 if mode in ("L", "CMYK") else (230, 230, 230), (15, 0, 30, 15))
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    buffer = io.BytesIO()
    kind = {"jpg": "JPEG", "png": "PNG"}[fmt]
    picture.save(buffer, format=kind, **({"exif": exif.tobytes()} if orientation else {}))
    return buffer.getvalue()


@pytest.mark.parametrize("fmt", ["jpg", "png"])
def test_a_picture_with_an_exif_orientation_is_turned_before_it_is_embedded(fmt):
    """Hangul ignores EXIF orientation and would stretch the stored pixels into the frame the page
    drew, so a picture that carries one is turned by it and re-encoded without the tag, in the
    same format; one without it, or with orientation 1, is embedded as it is."""
    from PIL import Image

    for plain in (_halves(fmt, None), _halves(fmt, 1)):
        assert image_format(plain) == (plain, fmt)
    data, name = image_format(_halves(fmt, 6))
    assert name == fmt
    with Image.open(io.BytesIO(data)) as turned:
        assert turned.size == (15, 30) and turned.getexif().get(0x0112) is None
        top, bottom = turned.convert("L").getpixel((7, 2)), turned.convert("L").getpixel((7, 27))
    # Orientation 6 shows the stored picture turned a quarter clockwise: its left half is on top.
    assert top < 100 < 160 < bottom


def test_a_cmyk_jpeg_with_an_orientation_stays_cmyk_when_turned():
    from PIL import Image

    data, name = image_format(_halves("jpg", 6, mode="CMYK"))
    with Image.open(io.BytesIO(data)) as turned:
        assert (name, turned.mode, turned.size) == ("jpg", "CMYK", (15, 30))


@pytest.mark.parametrize("fmt, mode", [("jpg", "RGB"), ("jpg", "CMYK"), ("png", "RGB")])
def test_a_turned_picture_keeps_its_colour_profile(fmt, mode):
    """Writing the pixels again must not drop the ICC profile: a Display P3 photo or a CMYK one
    with its own profile would change colour."""
    from PIL import Image, ImageCms

    profile = (ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes() if mode == "RGB"
               else b"not-a-real-cmyk-profile" * 200)
    exif = Image.Exif()
    exif[0x0112] = 8
    buffer = io.BytesIO()
    Image.new(mode, (30, 15), 100 if mode == "CMYK" else (30, 60, 90)).save(
        buffer, format="JPEG" if fmt == "jpg" else "PNG", exif=exif.tobytes(), icc_profile=profile)
    data, _ = image_format(buffer.getvalue())
    with Image.open(io.BytesIO(data)) as turned:
        assert turned.size == (15, 30) and turned.info.get("icc_profile") == profile


def test_an_oriented_photo_over_the_pixel_limit_is_turned_from_a_reduced_decode():
    """A 48 MP phone photo carries orientation 6; it is kept, drawn at a reduced scale so the
    decode stays under MAX_PIXELS, and turned."""
    from PIL import Image

    photo = Image.new("L", (8000, 6000), 40)
    photo.paste(220, (4000, 0, 8000, 6000))
    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = io.BytesIO()
    photo.save(buffer, format="JPEG", exif=exif.tobytes())
    data, name = image_format(buffer.getvalue())
    with Image.open(io.BytesIO(data)) as turned:
        assert name == "jpg" and turned.getexif().get(0x0112) is None
        assert turned.width < turned.height and turned.width * turned.height <= 40_000_000
        # The aspect is kept (6000 : 8000), and the stored left half is on top.
        assert abs(turned.width / turned.height - 0.75) < 0.01
        assert turned.getpixel((turned.width // 2, 5)) < 100 < 160 < turned.getpixel((turned.width // 2, turned.height - 5))


def test_the_frame_and_the_embedded_pixels_of_a_turned_picture_agree(tmp_path):
    from PIL import Image

    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run(picture=Picture(_halves("jpg", 6), 15, 30))])]))
    (data,) = bin_data(w).values()
    with Image.open(io.BytesIO(data)) as embedded:
        assert embedded.size == (15, 30)
    (pic,) = pictures(w.section)
    assert size(pic) == (1500, 3000)
    assert (pic.find(f"{{{HP}}}orgSz").get("width"), pic.find(f"{{{HP}}}orgSz").get("height")) == ("1500", "3000")


def _jpeg_claiming(width: int, height: int, orientation: int = 6) -> bytes:
    """A 64 x 64 JPEG whose header claims ``width`` x ``height`` pixels."""
    from PIL import Image

    exif = Image.Exif()
    exif[0x0112] = orientation
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64)).save(buffer, "JPEG", exif=exif.tobytes())
    data = bytearray(buffer.getvalue())
    at = data.find(b"\xff\xc0")
    data[at + 5:at + 9] = height.to_bytes(2, "big") + width.to_bytes(2, "big")
    return bytes(data)


def test_an_oriented_jpeg_too_big_for_any_reduced_decode_is_never_loaded(monkeypatch):
    """A header that claims 60000 x 60000 pixels with orientation 6 fits no reduced scale: the
    picture is refused with the size note before a pixel is decoded (the decode would take ten
    gigabytes). The same on every system: no call of load() is allowed."""
    from PIL import JpegImagePlugin

    def load(self):
        raise AssertionError("the picture was decoded")

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", load)
    with pytest.raises(ValueError, match="larger than 40 million pixels"):
        image_format(_jpeg_claiming(60000, 60000))


@pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_AS is Linux's")
def test_an_oriented_jpeg_too_big_for_any_reduced_decode_stays_small_in_memory():
    """The same picture, in a process whose memory is capped at 2 GB, stays under 300 MB."""
    import subprocess
    import textwrap

    script = textwrap.dedent("""
        import io, resource, sys
        resource.setrlimit(resource.RLIMIT_AS, (2 * 1024 ** 3, 2 * 1024 ** 3))
        from PIL import Image
        from html_mcp_web.hwpx_export import LeftOut, image_format
        from tests.received import peak_mib
        exif = Image.Exif()
        exif[0x0112] = 6
        buffer = io.BytesIO()
        Image.new("RGB", (64, 64)).save(buffer, "JPEG", exif=exif.tobytes())
        data = bytearray(buffer.getvalue())
        at = data.find(b"\\xff\\xc0")
        data[at + 5:at + 9] = (60000).to_bytes(2, "big") * 2
        try:
            image_format(bytes(data))
            print("kept")
        except LeftOut as error:
            print(error.reason, peak_mib())
    """)
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                            cwd=Path(__file__).resolve().parents[1])
    reason, megabytes = result.stdout.rsplit(" ", 1)
    assert (reason, int(megabytes) < 300) == ("larger than 40 million pixels", True), result


def test_a_picture_over_the_pixel_limit_without_a_tag_is_embedded_as_it_is():
    from PIL import Image

    plain = io.BytesIO()
    Image.new("L", (7000, 6000)).save(plain, format="JPEG")  # 42 million pixels
    assert image_format(plain.getvalue()) == (plain.getvalue(), "jpg")


def test_pillows_own_limit_leaves_out_no_photo():
    """A 200 MP phone photo is over Pillow's limit, at which its JPEG reader stops since 13.1, and
    was left out as no image. It is kept, and one with a tag turned from a reduced decode. The
    limit, the whole process's, stands again after."""
    from PIL import Image

    limit = Image.MAX_IMAGE_PIXELS
    plain = _jpeg_claiming(16320, 12240, orientation=1)
    assert image_format(plain) == (plain, "jpg")
    photo = io.BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("L", (16320, 12240), 40).save(photo, format="JPEG", exif=exif.tobytes())
    data, name = image_format(photo.getvalue())
    with Image.open(io.BytesIO(data)) as turned:
        assert (name, turned.size) == ("jpg", (6120 // 2, 8160 // 2))
    assert Image.MAX_IMAGE_PIXELS == limit is not None


def test_a_converted_picture_shares_the_bytes_it_became(tmp_path):
    webp = image("WEBP")
    png, _ = image_format(webp)
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run(picture=Picture(png, 30, 15))]),
                                                Paragraph([Run(picture=Picture(webp, 30, 15))])]))
    assert len(bin_data(w)) == 1
    assert len({item_ref(pic) for pic in pictures(w.section)}) == 1


def test_a_converted_picture_turns_as_its_exif_says(tmp_path):
    from PIL import Image

    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = io.BytesIO()
    Image.new("RGB", (30, 15), 200).save(buffer, format="WEBP", exif=exif.tobytes())
    png, name = image_format(buffer.getvalue())
    with Image.open(io.BytesIO(png)) as picture:
        assert (name, picture.size) == ("png", (15, 30))


BODY_HEIGHT = (297 - 2 * 25.4) * 72 / 25.4


def test_a_picture_taller_than_the_page_is_scaled_to_its_body(tmp_path):
    def fitted(room: float) -> tuple[int, int]:
        return round(30000 * math.floor(room * 100) / 300000), math.floor(room * 100)

    tall = Run(picture=Picture(image("PNG"), 300, 3000))
    table = Table(widths=[400], rows=1, cell_margins=(4, 9, 4, 9), cells=[
        Cell(0, 0, [Paragraph([tall])], borders={"top": Border(1, "000000"), "bottom": Border(1, "000000")})])
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([tall]), Paragraph([tall], space_before=12), table]))
    # The line takes a fifth of its characters' size (11 pt) more than the picture.
    assert [size(pic) for pic in pictures(w.section)] == [
        fitted(BODY_HEIGHT - 2.2), fitted(BODY_HEIGHT - 12 - 2.2), fitted(BODY_HEIGHT - 8 - 2 - 2.2)]
    (tbl,) = tables(w)
    assert not inline(tbl)


def png_file(width: int, height: int) -> bytes:
    """A whole PNG, every chunk and its checksum to IEND, whose header says ``width`` × ``height``
    and whose data is a few compressed bytes: nothing reads its pixels."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b""))


def jpeg_sized(width: int, height: int) -> bytes:
    """A whole JPEG, from its start to its end marker, whose frame header says ``width`` ×
    ``height``."""
    data = bytearray(image("JPEG"))
    frame = data.index(b"\xff\xc0")
    data[frame + 5:frame + 9] = height.to_bytes(2, "big") + width.to_bytes(2, "big")
    return bytes(data)


# Kept as they are without reading their pixels, however many: a 48 million pixel JPEG, a 400
# million pixel PNG, and a JPEG with a phone's video after its end.
LARGE = [jpeg_sized(8000, 6000), png_file(20000, 20000), image("JPEG") + b"\x00\x00\x00\x18ftypmp42" + bytes(64)]


@pytest.mark.parametrize("data", LARGE, ids=["jpeg-48-million", "png-400-million", "jpeg-with-video"])
def test_a_whole_picture_passed_as_it_is_is_kept_at_any_size(tmp_path, data):
    assert image_format(data) == (data, "png" if data.startswith(b"\x89PNG") else "jpg")
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run(picture=Picture(data, 300, 225))])]))
    assert list(bin_data(w).values()) == [data]
    assert "notes" not in w.report


# Each format passed as it is, cut off: a PNG before its IEND, and inside its data; a JPEG before
# its end marker, and inside its scan; a GIF before its trailer; a BMP inside its pixels.
CUT = [image("PNG")[:-12], image("PNG")[:-20], image("JPEG")[:-2], image("JPEG")[:-40], image("GIF")[:-1],
       image("BMP")[:-10], png_file(20000, 20000)[:-12], jpeg_sized(8000, 6000)[:-2]]


@pytest.mark.parametrize("data", CUT, ids=["png-end", "png-data", "jpeg-end", "jpeg-scan", "gif-trailer",
                                           "bmp-pixels", "large-png", "large-jpeg"])
def test_a_cut_off_picture_passed_as_it_is_is_left_out(tmp_path, data):
    with pytest.raises(ValueError, match="not an image Hangul can show"):
        image_format(data)
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("a"), Run(picture=Picture(data, 30, 15))])]))
    assert w.report["notes"] == ["1 picture was left out: not an image Hangul can show"]


def test_an_icon_is_left_out_without_being_read(tmp_path, monkeypatch):
    """Pillow decodes an ICO's whole picture as it opens it, whatever size its directory says."""
    from PIL import IcoImagePlugin

    opened = []
    monkeypatch.setattr(IcoImagePlugin.IcoImageFile, "_open", lambda self: opened.append(self))
    w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("a"), Run(picture=Picture(image("ICO"), 16, 16))])]))
    assert opened == []
    assert w.report["notes"] == ["1 picture was left out: not an image Hangul can show"]


def test_a_picture_with_broken_exif_is_converted_as_it_is():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (30, 15), 200).save(buffer, format="WEBP", exif=b"Exif\x00\x00garbage")
    png, name = image_format(buffer.getvalue())
    with Image.open(io.BytesIO(png)) as picture:
        assert (name, picture.size) == ("png", (30, 15))


def jpegs() -> dict[str, bytes]:
    """JPEGs as cameras and editors write them: progressive, with restart markers, with a JPEG
    thumbnail inside a segment, and with stray bytes before a marker."""
    from PIL import Image

    noise = Image.effect_noise((120, 80), 60).convert("RGB")

    def jpeg(picture=noise, **options) -> bytes:
        buffer = io.BytesIO()
        picture.save(buffer, format="JPEG", **options)
        return buffer.getvalue()

    plain = jpeg()
    stray = plain.index(b"\xff\xdb")
    return {"progressive": jpeg(progressive=True), "restart": jpeg(restart_marker_rows=1),
            "thumbnail": jpeg(exif=b"Exif\x00\x00" + jpeg(noise.resize((30, 20)))),
            "stray-bytes": plain[:stray] + b"\x00\x00" + plain[stray:]}


@pytest.mark.parametrize("kind", ["progressive", "restart", "thumbnail", "stray-bytes"])
def test_jpegs_as_cameras_write_them_are_kept_whole_and_refused_cut(kind):
    data = jpegs()[kind]
    assert image_format(data) == (data, "jpg")
    for cut in (data[:-2], data[:len(data) // 2], data[:-300]):
        with pytest.raises(ValueError, match="not an image Hangul can show"):
            image_format(cut)


def test_a_gif_is_kept_with_bytes_after_its_trailer_and_refused_cut():
    gif = image("GIF")
    for tail in (b"\x00", b"\n"):
        assert image_format(gif + tail) == (gif + tail, "gif")
    # Cut inside its picture's data, the last byte left the trailer's value, it is still cut.
    cut = gif[:-3] + b";"
    for data in (gif[:-1], gif[:len(gif) // 2], cut):
        with pytest.raises(ValueError, match="not an image Hangul can show"):
            image_format(data)


def story(w: Written, kind: str):
    """The section's hp:header or hp:footer."""
    (element,) = w.section.iter(f"{{{HP}}}{kind}")
    return element


def page_number(run) -> str | None:
    """The numType of the hp:autoNum a run holds, or None."""
    number = run.find(f"{{{HP}}}ctrl/{{{HP}}}autoNum")
    return None if number is None else number.get("numType")


def test_header_and_footer_carry_a_page_number(tmp_path):
    w = written(tmp_path, DocumentModel(
        blocks=[P("Text")], header=[Paragraph([Run("머리말", size=9, face="sans")], align="right")],
        footer=[Paragraph([Run("쪽 ", size=9), Run("1", size=9, field="PAGE"), Run(" 끝", size=9)], align="center")]))
    header = story(w, "header")
    assert header.get("applyPageType") == "BOTH"
    assert w.text(header) == "머리말"
    (p,) = header.iter(f"{{{HP}}}p")
    assert w.style_name(p) == "머리말"
    assert w.para_pr(p).find(f"{{{HH}}}align").get("horizontal") == "RIGHT"
    assert header.find(f"{{{HP}}}subList").get("textHeight") == "3600"
    footer = story(w, "footer")
    assert footer.get("applyPageType") == "BOTH"
    (p,) = footer.iter(f"{{{HP}}}p")
    assert (w.style_name(p), w.para_pr(p).find(f"{{{HH}}}align").get("horizontal")) == ("머리말", "CENTER")
    first, number, last = p.findall(f"{{{HP}}}run")
    assert (w.text(first), w.text(number), w.text(last)) == ("쪽 ", "", " 끝")
    assert (page_number(first), page_number(number), page_number(last)) == (None, "PAGE", None)
    assert number.get("charPrIDRef") == first.get("charPrIDRef")
    assert list(w.section.iter(f"{{{HP}}}pageNum")) == []


def test_the_report_counts_the_body_paragraphs_beside_a_header_and_footer(tmp_path):
    import json

    w = written(tmp_path, DocumentModel(blocks=[P("One"), P("Two")], header=[P("Head")], footer=[P("Foot")]))
    assert w.report["paragraphs"] == 2
    json.dumps(w.report)


def test_a_page_number_alone_in_a_story_stays(tmp_path):
    """The run made for the number is never the empty run python-hwpx starts a paragraph with,
    which goes once a run is written."""
    w = written(tmp_path, DocumentModel(
        blocks=[P("Text")], header=[Paragraph([Run("", size=10, field="PAGE")])],
        footer=[Paragraph([Run("7", size=14, field="PAGE")], align="center"), Paragraph([Run("둘째")])]))
    (p,) = story(w, "header").iter(f"{{{HP}}}p")
    (run,) = p.findall(f"{{{HP}}}run")
    assert page_number(run) == "PAGE"
    assert w.char_pr(run).get("height") == "1000"
    first, second = story(w, "footer").iter(f"{{{HP}}}p")
    (run,) = first.findall(f"{{{HP}}}run")
    assert (page_number(run), w.text(run), w.char_pr(run).get("height")) == ("PAGE", "", "1400")
    assert (w.style_name(second), w.text(second)) == ("머리말", "둘째")
    assert all(_holds_something(run) for run in second.findall(f"{{{HP}}}run"))


def test_a_page_number_in_the_body_is_a_page_number_too(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[
        Paragraph([Run("", size=14, field="PAGE")]), Paragraph([Run("page "), Run("3", field="PAGE", bold=True)]),
        Paragraph([Run("see ", link=URL), Run("1", link=URL, field="PAGE")])]))
    alone, after, linked = w.body()
    (run,) = [run for run in alone.findall(f"{{{HP}}}run") if run.find(f"{{{HP}}}secPr") is None]
    assert page_number(run) == "PAGE"
    assert w.char_pr(run).get("height") == "1400"
    text, number = after.findall(f"{{{HP}}}run")
    assert (w.text(text), page_number(number), w.text(number)) == ("page ", "PAGE", "")
    assert w.char_pr(number).find(f"{{{HH}}}bold") is not None
    ((text, number),) = _field_runs(w, linked)
    assert (w.text(text), page_number(number), w.text(number)) == ("see ", "PAGE", "")
    assert list(w.section.iter(f"{{{HP}}}pageNum")) == []


def test_no_header_writes_none(tmp_path):
    w = written(tmp_path, DocumentModel(blocks=[P("Text")]))
    assert list(w.section.iter(f"{{{HP}}}header")) == []
    assert list(w.section.iter(f"{{{HP}}}footer")) == []


def test_a_picture_in_a_header_or_footer_fits_its_area(tmp_path):
    """A header's area is the page's top margin less the header's distance from the edge, and
    the same at the foot. A picture alone is scaled to it; several paragraphs of pictures can
    together be taller, as lines of text can."""
    tall = Run(picture=Picture(image("PNG"), 100, 100))
    wide = Run(picture=Picture(image("PNG"), 600, 10))
    w = written(tmp_path, DocumentModel(blocks=[P("Text")], page=PageSetup(bottom=30, footer=10),
                                        header=[Paragraph([tall]), Paragraph([wide])], footer=[Paragraph([tall])]))
    # The areas as written (HWPUNIT); the line takes a fifth of its characters' size (11 pt)
    # more than the picture.
    header = 3600 / 100 - 2.2
    footer = round(20 / 25.4 * 7200) / 100 - 2.2
    width = (210 - 2 * 25.4) * 72 / 25.4
    assert [size(pic) for pic in pictures(story(w, "header"))] == [
        (math.floor(header * 100),) * 2, (math.floor(width * 100), round(1000 * math.floor(width * 100) / 60000))]
    assert [size(pic) for pic in pictures(story(w, "footer"))] == [(math.floor(footer * 100),) * 2]
    assert story(w, "footer").find(f"{{{HP}}}subList").get("textHeight") == str(round(20 / 25.4 * 7200))
    assert w.report["pictures"] == 3


def test_a_picture_in_a_header_with_less_than_a_line_of_room_fits_the_body(tmp_path):
    """An area that leaves less than one line of the body's text (none at all, or 1.4 mm) would
    shrink a logo to nothing; its pictures fit the body's width and height instead."""
    logo = Run(picture=Picture(image("PNG"), 80, 40))
    wide = Run(picture=Picture(image("PNG"), 600, 10))
    w = written(tmp_path, DocumentModel(blocks=[P("Text")], page=PageSetup(top=10, header=20, bottom=10, footer=8.6),
                                        header=[Paragraph([logo])], footer=[Paragraph([logo]), Paragraph([wide])]))
    width = math.floor((210 - 2 * 25.4) * 72 / 25.4 * 100)
    assert [size(pic) for pic in pictures(story(w, "header"))] == [(8000, 4000)]
    assert [size(pic) for pic in pictures(story(w, "footer"))] == [(8000, 4000), (width, round(1000 * width / 60000))]


def test_a_header_picture_fits_its_area_whatever_size_the_body_text_is(tmp_path):
    """Whether the area leaves a line of room is judged by the header's own text size, not the
    body's: a 100 pt picture in a 36 pt area fits it (less its line gap) under a 32 pt first body paragraph too."""
    logo = Run(picture=Picture(image("PNG"), 100, 100))
    for body_size in (11, 32):
        w = written(tmp_path, DocumentModel(blocks=[Paragraph([Run("Text", size=body_size)])],
                                            header=[Paragraph([logo])]))
        assert [size(pic) for pic in pictures(story(w, "header"))] == [(3379, 3379)], body_size
    big = Run("Head", size=40)
    w = written(tmp_path, DocumentModel(blocks=[P("Text")], header=[Paragraph([big, logo])]))
    assert [size(pic) for pic in pictures(story(w, "header"))] != [(3379, 3379)]


def test_a_page_number_alone_in_a_cell_or_a_link_is_written(tmp_path):
    number = Run("", field="PAGE")
    w = written(tmp_path, DocumentModel(blocks=[
        Table(widths=[100], rows=1, cells=[Cell(0, 0, [Paragraph([number])])]),
        Paragraph([Run("", link=URL, field="PAGE")])]))
    (tbl,) = tables(w)
    (run,) = [run for run in tbl.iter(f"{{{HP}}}run") if page_number(run)]
    assert page_number(run) == "PAGE"
    linked = w.body()[-1]
    ((run,),) = _field_runs(w, linked)
    assert page_number(run) == "PAGE"
    assert len(list(linked.iter(f"{{{HP}}}autoNum"))) == 1
    assert len(list(w.section.iter(f"{{{HP}}}autoNum"))) == 2


@needs_browser
def test_export_hwpx_route_writes_inside_the_project(tmp_path):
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
        with call(f"{base}/memo/export/hwpx", {"out": "export/memo.hwpx"}) as response:
            result = json.loads(response.read().decode("utf-8"))
        assert result["path"] == str(tmp_path / "export" / "memo.hwpx")
        with zipfile.ZipFile(tmp_path / "export" / "memo.hwpx") as archive:
            section = etree.fromstring(archive.read("Contents/section0.xml"))
        margin = section.find(f".//{{{HP}}}pagePr/{{{HP}}}margin")
        assert (margin.get("left"), margin.get("header")) == ("7200", "3600")
        for url, payload in ((f"{base}/memo/export/hwpx", {"out": "../x.hwpx"}),
                             (f"{base}/talk/export/hwpx", {}), (f"{base}/memo/export/pptx", {})):
            with pytest.raises(urllib.error.HTTPError) as error:
                call(url, payload)
            assert error.value.code == 400
        assert not (tmp_path.parent / "x.hwpx").exists()
        before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))
        with call(f"{base}/memo/download/hwpx") as response:
            assert response.headers["Content-Disposition"] == (
                "attachment; filename=\"memo.hwpx\"; filename*=UTF-8''memo.hwpx")
            assert response.headers["Content-Type"] == "application/hwp+zip"
            document = hwpx.HwpxDocument.open(io.BytesIO(response.read()))
            try:
                assert document.paragraphs[0].text == "Memo"
            finally:
                document.close()
        with call(f"{base}/%EB%B3%B4%EA%B3%A0%EC%84%9C/download/hwpx") as response:
            assert response.headers["Content-Disposition"] == (
                "attachment; filename=\"document.hwpx\"; "
                "filename*=UTF-8''%EB%B3%B4%EA%B3%A0%EC%84%9C.hwpx")
        assert sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*")) == before
    finally:
        shared.stop()


def test_the_attachment_name_falls_back_by_its_extension():
    from html_mcp_web.server import _attachment

    assert _attachment("보고서.hwpx").startswith("attachment; filename=\"document.hwpx\"")


@needs_browser
def test_a_document_without_pages_fails_to_export_hwpx_and_writes_nothing(tmp_path):
    import urllib.error

    (tmp_path / "empty.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    shared, port = serve_project(tmp_path, {"empty": {"layout": "document", "main": "empty.html"}})
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            call(f"http://127.0.0.1:{port}/artifacts/empty/export/hwpx", {})
        assert error.value.code == 503
        assert error.value.read().decode("utf-8").startswith("hwpx export failed: the artifact has no section.page")
        assert not (tmp_path / "export").exists()
    finally:
        shared.stop()


@needs_browser
def test_a_download_carries_the_notes_in_a_header_only_when_there_are_any(tmp_path):
    import json
    from urllib.parse import unquote

    # The picture's document stands in the project folder, as a relative <img> is read from it.
    (tmp_path / "plain").mkdir()
    (tmp_path / "box.eps").write_bytes(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 30 15\n")
    build_document(tmp_path / "plain", "<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n"
                                       f"<body data-lang=\"en\">\n{DOCUMENT_BODY}</body>\n")
    build_document(tmp_path, "<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n"
                                 f"<body data-lang=\"en\">\n{DOCUMENT_BODY}"
                                 "<figure><img src=\"box.eps\" alt=\"box\"></figure>\n</body>\n")
    shared, port = serve_project(tmp_path, {
        "plain": {"layout": "document", "main": "plain/document.html"},
        "left": {"layout": "document", "main": "document.html"}})
    try:
        base = f"http://127.0.0.1:{port}/artifacts"
        with call(f"{base}/left/download/hwpx") as response:
            response.read()
            assert json.loads(unquote(response.headers["X-Export-Notes"])) == [
                "1 picture was left out: not an image Hangul can show"]
        with call(f"{base}/plain/download/hwpx") as response:
            response.read()
            assert response.headers["X-Export-Notes"] is None
    finally:
        shared.stop()


@needs_browser
def test_the_export_hwpx_route_reports_a_picture_left_out(tmp_path):
    import json

    (tmp_path / "box.eps").write_bytes(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 30 15\n")
    build_document(tmp_path, "<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n<body data-lang=\"en\">\n"
                             "<footer><p>Page <span class=\"page-number\"></span></p></footer>\n"
                             f"{DOCUMENT_BODY}<figure><img src=\"box.eps\" alt=\"box\"></figure>\n</body>\n")
    shared, port = serve_project(tmp_path, {"memo": {"layout": "document", "main": "document.html"}})
    try:
        with call(f"http://127.0.0.1:{port}/artifacts/memo/export/hwpx", {}) as response:
            result = json.loads(response.read().decode("utf-8"))
        assert result["path"] == str(tmp_path / "export" / "memo.hwpx")
        # The heading, the paragraph and the figure's own paragraph, whose picture is left out.
        assert result["paragraphs"] == 3
        assert result["notes"] == ["1 picture was left out: not an image Hangul can show"]
    finally:
        shared.stop()


@needs_browser
def test_an_export_route_refuses_a_bad_body_a_folder_or_a_path_outside_for_either_format(tmp_path):
    """docx and hwpx share one route helper: a body that is not a JSON object, an out that is
    not a string or names a folder, or a default export/ that a link sends outside the project,
    gives 400 for both; an empty body counts as {}."""
    import urllib.error
    import urllib.request

    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    build_document(project, f"<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n"
                            f"<body data-lang=\"en\">\n{DOCUMENT_BODY}</body>\n")
    (project / "export").symlink_to(outside, target_is_directory=True)
    (project / "folder").mkdir()
    shared, port = serve_project(project, {"memo": {"layout": "document", "main": "document.html"}})

    def post(url: str, data: bytes = b""):
        return urllib.request.urlopen(urllib.request.Request(url, method="POST", data=data), timeout=120)

    refused = [(b'{"out": ""}', "out must name a file, not a folder"),
               (b'{"out": "."}', "out must name a file, not a folder"),
               (b'{"out": "folder"}', "out must name a file, not a folder"),
               (b"{}", "out must stay inside the project directory"),
               (b"", "out must stay inside the project directory"),
               (b"[]", "the body must be a JSON object"),
               (b'"export/memo"', "the body must be a JSON object"),
               (b"not json", "the body must be a JSON object"),
               (b"\xff\xfe{", "the body must be a JSON object"),
               (b'{"out": null}', "out must be a path, as a string"),
               (b'{"out": 3}', "out must be a path, as a string"),
               (b'{"out": "a\\u0000b.docx"}', "out must be a path, as a string")]
    try:
        base = f"http://127.0.0.1:{port}/artifacts/memo/export"
        for kind in ("docx", "hwpx"):
            for data, text in refused:
                with pytest.raises(urllib.error.HTTPError) as error:
                    post(f"{base}/{kind}", data)
                assert (error.value.code, error.value.read().decode("utf-8")) == (400, text), (kind, data)
        assert list(outside.iterdir()) == []
        (project / "export").unlink()
        with post(f"{base}/hwpx") as response:
            assert response.status == 200
        assert (project / "export" / "memo.hwpx").is_file()
    finally:
        shared.stop()


def own_text(p) -> str:
    """The text of p's own runs; the first paragraph also holds the header's and the footer's,
    in the controls of its section run."""
    return "".join("".join(t.itertext()) for t in p.findall(f"{{{HP}}}run/{{{HP}}}t"))


def numbered(w: Written) -> list:
    """The body's paragraphs Hangul numbers."""
    return [p for p in w.body()
            if w.para_pr(p).find(f"{{{HH}}}heading") is not None and w.heading(p)[0] == "NUMBER"]


@needs_browser
def test_the_example_document_exports_to_hwpx(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "neutral-document" / "content.html"
    document = build_document(tmp_path, example.read_text(encoding="utf-8"))
    model = read_document(document.as_uri(), tmp_path)
    w = written(tmp_path, model)

    headings = [block for block in model.blocks if isinstance(block, Paragraph) and block.heading]
    assert headings
    outlined = [p for p in w.body() if w.style_name(p).startswith("개요")]
    assert [(w.style_name(p), own_text(p)) for p in outlined] == [
        (f"개요 {block.heading}", "".join(run.text for run in block.runs)) for block in headings]

    (tbl,) = tables(w)
    spans = {span(tc) for tc in grid(tbl).values()}
    assert {("2", "1"), ("1", "2")} <= spans

    items = [block for block in model.blocks if isinstance(block, ListItem) and block.ordered]
    listed = numbered(w)
    assert [w.heading(p)[2] for p in listed] == [str(item.level) for item in items]
    assert len({w.heading(p)[1] for p in listed}) == 2
    (nested,) = {w.heading(p)[1] for p in listed if w.heading(p)[2] == "1"}
    assert w.head(nested, 2).get("numFormat") == "LATIN_SMALL"

    assert len([p for p in w.body() if p.get("pageBreak") == "1"]) == 1
    assert "PAGE" in [page_number(run) for run in story(w, "footer").iter(f"{{{HP}}}run")]
    assert w.text(story(w, "header")) == "".join(run.text for p in model.header for run in p.runs)
    with zipfile.ZipFile(w.path) as archive:
        assert "<opf:title>Request for a second build runner</opf:title>" in archive.read(
            "Contents/content.hpf").decode()


@needs_browser
def test_a_korean_document_exports_to_hwpx(tmp_path):
    png = save_png(tmp_path / "fig" / "box.png")
    _, model = read_built(tmp_path, """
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
    w = written(tmp_path, model)
    body = w.body()

    title = body[0]
    assert w.style_name(title) == "개요 1"
    assert w.faces(w.char_pr(run_of(w, title, "제목"))) == {
        "latin": "Arial", **{s: "함초롬돋움" for s in ALL_SCRIPTS if s != "latin"}}

    (paragraph,) = [p for p in body if "수식" in w.text(p)]
    bold = w.char_pr(run_of(w, paragraph, "굵게"))
    assert bold.find(f"{{{HH}}}bold") is not None
    assert w.faces(bold)["hangul"] == "함초롬바탕"
    (begin,) = paragraph.iter(f"{{{HP}}}fieldBegin")
    assert begin.get("type") == "HYPERLINK"
    assert begin.find(f"{{{HP}}}parameters/{{{HP}}}stringParam[@name='Path']").text == "https://example.com/"
    ((link,),) = _field_runs(w, paragraph)
    assert w.text(link) == "링크"
    assert len(pictures(paragraph)) == 1

    (nested,) = {w.heading(p)[1] for p in numbered(w) if w.heading(p)[2] == "1"}
    assert w.head(nested, 2).get("numFormat") == "HANGUL_SYLLABLE"

    (name,) = [name for name, data in bin_data(w).items() if data == png.read_bytes()]
    (figure,) = [index for index, p in enumerate(body) if any(item_ref(pic) == Path(name).stem
                                                              for pic in pictures(p))]
    assert w.style_name(body[figure + 1]) == "캡션"

    (tbl,) = tables(w)
    cells = grid(tbl)
    assert (span(cells[1, 0]), span(cells[1, 1])) == (("2", "1"), ("1", "2"))

    assert (w.text(body[-1]), body[-1].get("pageBreak")) == ("마지막 문단.", "1")
    assert "PAGE" in [page_number(run) for run in story(w, "footer").iter(f"{{{HP}}}run")]


@needs_browser
def test_a_long_table_and_a_long_list_survive_the_pour_in_hangul(tmp_path):
    """The page pours the list across two pages (42 items, then 18 in an ol with start="43"),
    and the table, taller than a page, stands alone on its own page; read back, the list is one
    numbering and the table one table that flows in Hangul and repeats its head row."""
    items = "".join(f"<li>Item {index} of the list.</li>" for index in range(60))
    rows = "".join(f"<tr><td>{index}</td><td>Row {index}</td></tr>" for index in range(1, 80))
    head = "<thead><tr><th>#</th><th>Row</th></tr></thead>"
    _, model = read_built(tmp_path, f"<ol>{items}</ol>\n<table>{head}<tbody>{rows}</tbody></table>")
    w = written(tmp_path, model)

    listed = numbered(w)
    assert len(listed) == 60
    assert len({w.heading(p)[1] for p in listed}) == 1

    (tbl,) = tables(w)
    assert (tbl.get("rowCnt"), len(tbl.findall(f"{{{HP}}}tr"))) == ("80", 80)
    assert (tbl.get("pageBreak"), tbl.get("repeatHeader")) == ("CELL", "1")
    assert tbl.find(f"{{{HP}}}pos").get("treatAsChar") == "0"
    assert {at: tc.get("header") for at, tc in grid(tbl).items() if at[0] == 0} == {(0, 0): "1", (0, 1): "1"}
