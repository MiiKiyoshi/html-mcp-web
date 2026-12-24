"""The edit classes: what an editor's change may write into a received part (copied from n1,
rewritten in the file's own form, or refused naming the block and what changed).

The parts are built in Word's and Hangul's shapes; n0 is the part as eigenpal or rhwp writes it
back, n1 is n0 with the edit as that editor writes it (seen in their real exports)."""
import copy
import re

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.docx_import import W, W14  # noqa: E402
from html_mcp_web.received.graft import graft  # noqa: E402
from html_mcp_web.received.hwpx_import import HP  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.rules import DocxRules, HwpxRules  # noqa: E402
from tests.received import SECT_PR  # noqa: E402
from tests.test_received_graft import (  # noqa: E402
    DOCX_MAIN, FIELD_BEGIN, FIELD_END, FIRST, SECTION, as_bytes, as_rhwp_writes, as_word_editor_writes, block_bytes,
    hangul_p, hangul_part, hangul_run, tree, word_p, word_part)

WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def edited(data: bytes, change) -> bytes:
    """*data* (an editor's output) with *change* applied to its tree."""
    root = tree(data)
    change(root)
    return as_bytes(root)


def docx(o: bytes, n1_change, n0: bytes | None = None) -> bytes:
    n0 = as_word_editor_writes(o) if n0 is None else n0
    return graft(o, n0, edited(n0, n1_change), DOCX_MAIN, "docx", "editor", rules=DocxRules()).data


def hwpx(o: bytes, n1_change, n0: bytes | None = None) -> bytes:
    n0 = as_rhwp_writes(o) if n0 is None else n0
    return graft(o, n0, edited(n0, n1_change), SECTION, "hwpx", "editor", rules=HwpxRules()).data


def first(root, name: str, ns: str = W):
    return next(root.iter(f"{{{ns}}}{name}"))


def set_text(root, old: str, new: str) -> None:
    next(t for t in root.iter(f"{{{W}}}t", f"{{{HP}}}t") if t.text == old).text = new


def test_rules_refuse_section_settings_by_name():
    o = word_part([word_p("Title", "1A000001"),
                   "<w:p w14:paraId='1A000002'><w:pPr><w:sectPr><w:pgSz w:w='11906' w:h='16838'/></w:sectPr></w:pPr>"
                   "<w:r><w:t>Intro text</w:t></w:r></w:p>",
                   word_p("Body", "1A000003")])

    def landscape(root):
        size = first(root, "pgSz")
        size.set(f"{{{W}}}w", "16838")
        size.set(f"{{{W}}}h", "11906")

    with pytest.raises(ReceivedFileError, match=r"^b1 \('Intro text'\): the editor changed the section settings, which "
                                                r"html-mcp cannot write into the file yet; nothing was saved$"):
        docx(o, landscape)
    # The body's own section, after the last paragraph.
    with pytest.raises(ReceivedFileError, match="the editor changed the section settings"):
        docx(o, lambda root: list(root.iter(f"{{{W}}}pgSz"))[-1].set(f"{{{W}}}w", "16838"))
    # Hangul: the page settings in the title paragraph's hp:secPr.
    o = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>본문</hp:t>"))])
    with pytest.raises(ReceivedFileError, match=r"^b0 \('공문 제목'\): the editor changed the page setup, "):
        hwpx(o, lambda root: first(root, "pagePr", HP).set("landscape", "NARROWLY"))


CONTROL_BOX = (
    "<w:p w14:paraId='1A000002'><w:r><w:t xml:space='preserve'>동의: </w:t></w:r>"
    "<w:sdt><w:sdtPr><w:alias w:val='동의'/><w14:checkbox><w14:checked w14:val='0'/>"
    "<w14:checkedState w14:val='2612' w14:font='MS Gothic'/><w14:uncheckedState w14:val='2610' w14:font='MS Gothic'/>"
    "</w14:checkbox></w:sdtPr><w:sdtContent><w:r><w:rPr><w:rFonts w:ascii='MS Gothic' w:hAnsi='MS Gothic'/></w:rPr>"
    "<w:t>☐</w:t></w:r></w:sdtContent></w:sdt></w:p>")
LEGACY_BOX = (
    "<w:p w14:paraId='1A000003'><w:r><w:fldChar w:fldCharType='begin'><w:ffData><w:name w:val='Check'/><w:enabled/>"
    "<w:calcOnExit w:val='0'/><w:checkBox><w:sizeAuto/><w:default w:val='0'/></w:checkBox></w:ffData></w:fldChar></w:r>"
    "<w:r><w:instrText xml:space='preserve'> FORMCHECKBOX </w:instrText></w:r>"
    "<w:r><w:fldChar w:fldCharType='end'/></w:r></w:p>")


def tick_as_eigenpal(root):
    """eigenpal's ticked content-control box: the flag set, the glyph a w:sym and an East Asian font."""
    first(root, "checked", W14).set(f"{{{W14}}}val", "1")
    glyph = next(t for t in root.iter(f"{{{W}}}t") if t.text == "☐")
    run = glyph.getparent()
    run.find(f"{{{W}}}rPr/{{{W}}}rFonts").set(f"{{{W}}}eastAsia", "MS Gothic")
    run.remove(glyph)
    etree.SubElement(run, f"{{{W}}}sym", {f"{{{W}}}char": "2612", f"{{{W}}}font": "MS Gothic"})


def legacy_box(checked: str):
    """eigenpal's setLegacyCheckbox: any w:checked taken out and w:checked w:val appended."""
    def change(root):
        box = first(root, "checkBox")
        for old in box.findall(f"{{{W}}}checked"):
            box.remove(old)
        etree.SubElement(box, f"{{{W}}}checked", {f"{{{W}}}val": checked})
    return change


def test_a_checkbox_is_written_in_the_files_own_form():
    o = word_part([word_p("Dear reader", "1A000001"), CONTROL_BOX, LEGACY_BOX])
    out = docx(o, tick_as_eigenpal)
    box = etree.tostring(first(tree(out), "sdt"), encoding="unicode")
    assert '<w14:checked w14:val="1"/>' in box and "<w:t>☒</w:t>" in box
    assert "w:sym" not in box and "eastAsia" not in box  # the run keeps the file's look
    assert [a == b for a, b in zip(block_bytes(out), block_bytes(o))] == [True, False, True, True]

    # A legacy form field: eigenpal appends w:checked, which is the box's own form; unticked again
    # by the next save, PR 3's writer sets its value.
    ticked = docx(o, legacy_box("1"))
    assert b"<w:sizeAuto/><w:default w:val='0'/><w:checked w:val=\"1\"/></w:checkBox>" in ticked
    n0 = edited(as_word_editor_writes(o), legacy_box("1"))
    unticked = graft(ticked, n0, edited(n0, legacy_box("0")), DOCX_MAIN, "docx", "editor", rules=DocxRules()).data
    assert b"<w:default w:val='0'/><w:checked w:val=\"0\"/></w:checkBox>" in unticked

    # The next save of the same editor session: its previous output draws the box with w:sym where
    # the file has w:t now. Unticked, the box goes back to the file's glyph; text typed beside it
    # leaves the box as the file has it.
    ticked = edited(as_word_editor_writes(o), tick_as_eigenpal)

    def untick(root):
        first(root, "checked", W14).set(f"{{{W14}}}val", "0")
        first(root, "sym").set(f"{{{W}}}char", "2610")

    for change, glyph, flag in ((untick, "☐", "0"), (lambda root: set_text(root, "동의: ", "동의함: "), "☒", "1")):
        again = graft(out, ticked, edited(ticked, change), DOCX_MAIN, "docx", "editor", rules=DocxRules()).data
        box = etree.tostring(first(tree(again), "sdt"), encoding="unicode")
        assert f'<w14:checked w14:val="{flag}"/>' in box and f"<w:t>{glyph}</w:t>" in box and "w:sym" not in box
    assert "동의함: " in "".join(tree(again).itertext())
    # Text typed into the box's run is refused, not dropped.
    with pytest.raises(ReceivedFileError, match=r"b1 \('동의: ☐'\): the editor changed a check box, "):
        docx(o, lambda root: set_text(root, "☐", "☐ yes"))
    # Anything else changed in a box is refused, naming it.
    with pytest.raises(ReceivedFileError, match=r"b1 \('동의: ☐'\): the editor changed a check box, "):
        docx(o, lambda root: first(root, "checkedState", W14).set(f"{{{W14}}}val", "2611"))


CHECK_BTN = ("<hp:checkBtn caption='동의' value='UNCHECKED' name='agree' groupName='' tabStop='1' editable='1'>"
             "<hp:formCharPr charPrIDRef='0' followContext='0' autoSz='0' wordWrap='0'/></hp:checkBtn>")


def test_a_hangul_checkbox_is_written_by_its_value_alone():
    o = hangul_part([FIRST, hangul_p(2, hangul_run(CHECK_BTN + "<hp:t> 동의합니다</hp:t>"))])

    def as_rhwp_fills_it(root):  # rhwp fills a check box out on export, in n0 and n1 alike
        first(root, "checkBtn", HP).set("radioGroupName", "")
        etree.SubElement(first(root, "checkBtn", HP), f"{{{HP}}}sz", {"width": "1000", "height": "1000"})

    n0 = edited(as_rhwp_writes(o), as_rhwp_fills_it)
    out = hwpx(o, lambda root: first(root, "checkBtn", HP).set("value", "CHECKED"), n0)
    written = first(tree(out), "checkBtn", HP)
    assert written.get("value") == "CHECKED" and written.get("radioGroupName") is None
    assert written.find(f"{{{HP}}}sz") is None
    with pytest.raises(ReceivedFileError, match=r"b1 \(' 동의합니다'\): the editor changed a check box, "):
        hwpx(o, lambda root: first(root, "checkBtn", HP).set("caption", "거부"), n0)


def hangul_table(rows: list[list], width: str = "42520", height: str = "2000") -> str:
    """A Hangul table of *rows*, each cell its text (or run content when it starts with "<") or
    (that, columns it spans)."""
    lines = []
    for row, line in enumerate(rows):
        cells, col = [], 0
        for cell in line:
            text, span = cell if isinstance(cell, tuple) else (cell, 1)
            inner = text if text.startswith("<") else f"<hp:t>{text}</hp:t>"
            cells.append(
                f"<hp:tc name='' header='0' borderFillIDRef='1'><hp:subList id='' textDirection='HORIZONTAL'>"
                f"{hangul_p(100 + 10 * row + col, hangul_run(inner))}</hp:subList>"
                f"<hp:cellAddr colAddr='{col}' rowAddr='{row}'/><hp:cellSpan colSpan='{span}' rowSpan='1'/>"
                f"<hp:cellSz width='{14173 * span}' height='1000'/></hp:tc>")
            col += span
        lines.append("<hp:tr>" + "".join(cells) + "</hp:tr>")
    return hangul_run(f"<hp:tbl id='1' rowCnt='{len(rows)}' colCnt='3'>"
                      f"<hp:sz width='{width}' widthRelTo='ABSOLUTE' height='{height}'/>{''.join(lines)}</hp:tbl>")


def table_of(data: bytes) -> tuple[dict, dict, list]:
    """A Hangul table's attributes, its hp:sz and, row by row, each cell's text, address and span."""
    table = first(tree(data), "tbl", HP)
    rows = [[("".join(t.text or "" for t in cell.iter(f"{{{HP}}}t")), dict(cell.find(f"{{{HP}}}cellAddr").attrib),
              dict(cell.find(f"{{{HP}}}cellSpan").attrib), dict(cell.find(f"{{{HP}}}cellSz").attrib))
             for cell in row.findall(f"{{{HP}}}tc")] for row in table.findall(f"{{{HP}}}tr")]
    return dict(table.attrib), dict(table.find(f"{{{HP}}}sz").attrib), rows


def holding(rows: list[list], **size) -> bytes:
    return hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>표:</hp:t>") + hangul_table(rows, **size))])


def test_a_hangul_table_with_a_new_row_keeps_its_width():
    rows = [["이름", "김철수", "나이"], [("가로로 합친 칸", 2), "41"], ["주소", "서울", "끝"]]
    o = holding(rows)
    n0 = as_rhwp_writes(o)
    added = as_rhwp_writes(holding([*rows, ["", "", ""]], width="3000", height="17928"))
    out = graft(o, n0, added, SECTION, "hwpx", "editor", rules=HwpxRules()).data
    table, size, cells = table_of(out)
    assert (size["width"], size["height"], table["rowCnt"]) == ("42520", "17928", "4")
    assert b'width="42520"' in out and b'height="17928"' in out and b'rowCnt="4"' in out
    assert cells == table_of(added)[2]

    # A row inserted in the middle: rhwp renumbers the rows after it, so graft pairs rows by place
    # and each is written from n1 cell by cell: the merged row's cells, spans and addresses move.
    middle = as_rhwp_writes(holding([rows[0], ["새", "줄", "칸"], *rows[1:]], width="3000", height="4000"))
    out = graft(o, n0, middle, SECTION, "hwpx", "editor", rules=HwpxRules()).data
    table, size, cells = table_of(out)
    assert (size["width"], size["height"], table["rowCnt"]) == ("42520", "4000", "4")
    assert cells == table_of(middle)[2]
    assert [[cell[1]["rowAddr"] for cell in line] for line in cells] == [["0"] * 3, ["1"] * 3, ["2"] * 2, ["3"] * 3]
    # A cell typed into: the height rhwp recomputes is taken, the width stays.
    out = hwpx(o, lambda root: (set_text(root, "서울", "부산"), first(root, "sz", HP).set("height", "16646")))
    assert table_of(out)[1]["height"] == "16646" and table_of(out)[1]["width"] == "42520"
    # A deleted row holding a picture: refused like any deleted picture.
    pictured = edited(o, lambda root: list(root.iter(f"{{{HP}}}run"))[-1].append(etree.fromstring(
        f"<hp:pic xmlns:hp='{HP}' id='5'><hp:sz width='7200' height='3600'/></hp:pic>")))

    def delete_last_row(root):
        table = first(root, "tbl", HP)
        table.remove(table.findall(f"{{{HP}}}tr")[-1])
        table.set("rowCnt", "2")

    with pytest.raises(ReceivedFileError, match="the editor changed a picture"):
        hwpx(pictured, delete_last_row)
    assert table_of(hwpx(o, delete_last_row))[0]["rowCnt"] == "2"
    # Cells merged in a table whose rows stay: refused.
    with pytest.raises(ReceivedFileError, match=r"t1 \('표:이름김철수나이가로로 합친 칸41주소서울끝'\): the editor "
                                                r"changed the table's layout, "):
        hwpx(o, lambda root: first(root, "cellSpan", HP).set("colSpan", "2"))


BOOKMARKED = ("<w:p w14:paraId='1A000002'><w:r><w:t xml:space='preserve'>Before </w:t></w:r>"
              "<w:proofErr w:type='spellStart'/><w:bookmarkStart w:id='0' w:name='mark'/><w:r><w:t>mark</w:t></w:r>"
              "<w:bookmarkEnd w:id='0'/><w:proofErr w:type='spellEnd'/>"
              "<w:r><w:fldChar w:fldCharType='begin'/></w:r>"
              "<w:r><w:instrText xml:space='preserve'> PAGE </w:instrText></w:r>"
              "<w:r><w:fldChar w:fldCharType='separate'/></w:r><w:r><w:t>1</w:t></w:r>"
              "<w:r><w:fldChar w:fldCharType='end'/></w:r></w:p>")
PICTURE = ("<w:p w14:paraId='1A000003'><w:proofErr w:type='spellStart'/>"
           "<w:r><w:t xml:space='preserve'>A picture: </w:t></w:r>"
           "<w:r><w:drawing><wp:inline distT='0' distB='0' distL='0' distR='0'><wp:extent cx='914400' cy='457200'/>"
           "<wp:docPr id='1' name='Picture 1'/></wp:inline></w:drawing></w:r></w:p>")


def without_proofing(data: bytes) -> bytes:
    """*data* as an editor writes it that drops w:proofErr, so the paragraphs holding one are
    written whole."""
    def drop(root):
        for mark in list(root.iter(f"{{{W}}}proofErr")):
            mark.getparent().remove(mark)
    return edited(as_word_editor_writes(data), drop)


def test_a_paragraph_is_judged_with_what_it_holds():
    o = word_part([word_p("Title", "1A000001"), BOOKMARKED, PICTURE])
    n0 = without_proofing(o)
    # Written whole (the editor dropped the paragraph's proofing marks): the bookmark and the field
    # go with the typed text.
    out = docx(o, lambda root: set_text(root, "Before ", "Ahead "), n0)
    written = tree(out)[0][1]
    assert "".join(written.itertext()).startswith("Ahead mark PAGE 1")
    assert written.find(f"{{{W}}}bookmarkStart") is not None and written.find(f"{{{W}}}proofErr") is None
    # A changed drawing refuses, at its own write point or inside a paragraph written whole.
    with pytest.raises(ReceivedFileError, match=r"b2 \('A picture: '\): the editor changed a drawing, "):
        docx(o, lambda root: first(root, "extent", WP).set("cx", "1828800"))
    with pytest.raises(ReceivedFileError, match=r"b2 \('A picture: '\): the editor changed a drawing, "):
        docx(o, lambda root: first(root, "extent", WP).set("cx", "1828800"), n0)
    # Text typed beside an unchanged drawing in a paragraph written whole is copied.
    out = docx(o, lambda root: set_text(root, "A picture: ", "The picture: "), n0)
    assert b"The picture: " in out and b"cx='914400'" not in out and b'cx="914400"' in out
    # An element neither copied nor rewritten is refused by its name.
    def bookmark(root):
        etree.SubElement(first(root, "p"), f"{{{W}}}bookmarkStart", {f"{{{W}}}id": "5", f"{{{W}}}name": "new"})
    with pytest.raises(ReceivedFileError, match=r"b0 \('Title'\): the editor changed a bookmark, "):
        docx(o, bookmark)


HANGUL_PICTURE = (
    "<hp:t>그림: </hp:t><hp:pic id='5' zOrder='1' numberingType='PICTURE'><hp:offset x='0' y='0'/>"
    "<hp:orgSz width='7200' height='3600'/><hc:img binaryItemIDRef='image1' bright='0' contrast='0'/>"
    "<hp:sz width='7200' widthRelTo='ABSOLUTE' height='3600' heightRelTo='ABSOLUTE' protect='0'/></hp:pic>")


def test_a_paragraph_rhwp_redraws_a_picture_in_is_still_formatted():
    o = hangul_part([FIRST, hangul_p(2, hangul_run(HANGUL_PICTURE))])

    def as_rhwp_draws_it(root):  # every export adds these to a picture
        picture = first(root, "pic", HP)
        etree.SubElement(picture, f"{{{HP}}}effects")
        etree.SubElement(picture, f"{{{HP}}}outMargin", {"left": "0", "right": "0", "top": "0", "bottom": "0"})

    n0 = edited(as_rhwp_writes(o), as_rhwp_draws_it)
    out = hwpx(o, lambda root: list(root.iter(f"{{{HP}}}p"))[-1].set("paraPrIDRef", "1"), n0)
    assert list(tree(out).iter(f"{{{HP}}}p"))[-1].get("paraPrIDRef") == "1"
    assert first(tree(out), "pic", HP).find(f"{{{HP}}}effects") is None
    with pytest.raises(ReceivedFileError, match="the editor changed a picture"):
        hwpx(o, lambda root: first(root, "orgSz", HP).set("width", "9000"), n0)


def test_form_values_are_written_as_pr3_writes_them():
    field = ("<hp:t>성명: </hp:t><hp:ctrl><hp:fieldBegin id='7' type='CLICK_HERE' name='성명' editable='1' dirty='0' "
             "fieldid='1'/></hp:ctrl><hp:t>이름을 쓰세요</hp:t><hp:ctrl><hp:fieldEnd beginIDRef='7' fieldid='1'/></hp:ctrl>")
    o = hangul_part([FIRST, hangul_p(2, hangul_run(field))])

    def fill(root):
        set_text(root, "이름을 쓰세요", "홍길동")
        first(root, "fieldBegin", HP).set("dirty", "1")

    out = tree(hwpx(o, fill))
    assert first(out, "fieldBegin", HP).get("dirty") == "1" and "홍길동" in "".join(out.itertext())
    with pytest.raises(ReceivedFileError, match="the editor changed a field's settings"):
        hwpx(o, lambda root: first(root, "fieldBegin", HP).set("name", "이름"))
    # Written whole (the file's paragraph has a blank run the editor does not keep), the filled
    # field's dirty flag goes with it, and another change to the field is still refused.
    blank = hangul_part([FIRST, hangul_p(2, hangul_run(field) + "<hp:run charPrIDRef='0'/>")])
    n0 = edited(as_rhwp_writes(blank), lambda root: list(root.iter(f"{{{HP}}}run"))[-1].getparent().remove(
        list(root.iter(f"{{{HP}}}run"))[-1]))
    out = tree(hwpx(blank, fill, n0))
    assert first(out, "fieldBegin", HP).get("dirty") == "1" and "홍길동" in "".join(out.itertext())
    with pytest.raises(ReceivedFileError, match="the editor changed a field, "):
        hwpx(blank, lambda root: (fill(root), first(root, "fieldBegin", HP).set("name", "이름")), n0)

    controls = (
        "<w:p w14:paraId='1A000002'><w:sdt><w:sdtPr><w:tag w:val='이름'/><w:placeholder><w:docPart w:val='X'/>"
        "</w:placeholder><w:showingPlcHdr/></w:sdtPr><w:sdtContent><w:r><w:rPr><w:rStyle w:val='PlaceholderText'/>"
        "<w:i/></w:rPr><w:t>이름을 입력하세요</w:t></w:r></w:sdtContent></w:sdt>"
        "<w:sdt><w:sdtPr><w:alias w:val='반'/><w:dropDownList w:lastValue='b'>"
        "<w:listItem w:displayText='가' w:value='a'/>"
        "<w:listItem w:displayText='나' w:value='b'/></w:dropDownList></w:sdtPr><w:sdtContent><w:r><w:t>나</w:t></w:r>"
        "</w:sdtContent></w:sdt></w:p>")
    o = word_part([word_p("Title", "1A000001"), controls])

    def fill_controls(root):  # as eigenpal fills a placeholder control, and PR 3 a drop-down
        first(root, "showingPlcHdr").getparent().remove(first(root, "showingPlcHdr"))
        first(root, "rStyle").getparent().remove(first(root, "rStyle"))
        set_text(root, "이름을 입력하세요", "이영희")
        first(root, "dropDownList").set(f"{{{W}}}lastValue", "a")
        set_text(root, "나", "가")

    out = tree(docx(o, fill_controls))
    assert out.find(f".//{{{W}}}showingPlcHdr") is None and out.find(f".//{{{W}}}rStyle") is None
    assert first(out, "dropDownList").get(f"{{{W}}}lastValue") == "a"
    assert "이영희" in "".join(out.itertext()) and "가" in "".join(out.itertext())
    with pytest.raises(ReceivedFileError, match="the editor changed a drop-down list's choices, "):
        docx(o, lambda root: first(root, "listItem").set(f"{{{W}}}value", "z"))


def test_a_new_paragraph_with_a_drawing_or_a_control_is_refused():
    o = word_part([word_p("Title", "1A000001")])

    def add(xml: str):
        def change(root):
            body = root[0]
            body.insert(1, etree.fromstring(f"<w:p xmlns:w='{W}' xmlns:wp='{WP}'>{xml}</w:p>"))
        return change

    assert b"New text" in docx(o, add("<w:r><w:t>New text</w:t></w:r>"))
    with pytest.raises(ReceivedFileError, match=r"^b0 \('Title'\): the editor put a drawing after it, "):
        docx(o, add("<w:r><w:drawing><wp:inline/></w:drawing></w:r>"))
    hangul = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>본문</hp:t>"))])
    with pytest.raises(ReceivedFileError, match=r"^b1 \('본문'\): the editor changed a footnote, "):
        hwpx(hangul, lambda root: list(root.iter(f"{{{HP}}}run"))[-1].append(etree.fromstring(
            f"<hp:ctrl xmlns:hp='{HP}'><hp:footNote number='1'/></hp:ctrl>")))


def test_a_middle_row_is_added_or_removed_whatever_the_rows_after_it_hold():
    form = [["이름", "김철수", "나이"],
            ["<hp:t>성명: </hp:t>" + FIELD_BEGIN + "<hp:t>이름을 쓰세요</hp:t>" + FIELD_END, HANGUL_PICTURE, "끝"]]
    o = holding(form)
    n0 = as_rhwp_writes(o)
    rows_of = lambda data: re.findall(rb"<hp:tr>.*?</hp:tr>", data)  # noqa: E731
    for changed in ([form[0], ["새", "줄", "칸"], form[1]], [form[1]]):
        n1 = as_rhwp_writes(holding(changed, width="3000", height="4000"))
        out = graft(o, n0, n1, SECTION, "hwpx", "editor", rules=HwpxRules()).data
        table, size, cells = table_of(out)
        assert (size["width"], table["rowCnt"]) == ("42520", str(len(changed)))
        texts = [[cell[0] for cell in line] for line in cells]
        assert texts == [[cell[0] for cell in line] for line in table_of(n1)[2]]
        assert [{cell[1]["rowAddr"] for cell in line} for line in cells] == [{str(row)} for row in range(len(changed))]
        # The form row keeps the file's bytes (its 누름틀 keeps zorder) but for its row number.
        place = len(changed) - 1
        assert rows_of(out)[place] == re.sub(rb"<hp:cellAddr colAddr='(\d)' rowAddr='1'/>",
                                             rb'<hp:cellAddr colAddr="\1" rowAddr="%d"/>' % place, rows_of(o)[1])
        if place:
            assert rows_of(out)[0] == rows_of(o)[0]


def test_what_the_editor_dropped_from_the_file_is_not_lost_with_a_paragraph_written_whole():
    o = word_part([word_p("Title", "1A000001"), PICTURE,
                   "<w:p w14:paraId='1A000004'><w:commentRangeStart w:id='3'/><w:r><w:t>Noted</w:t></w:r>"
                   "<w:commentRangeEnd w:id='3'/></w:p>"])

    def dropping(name: str):  # an editor that does not keep the file's element *name*
        def drop(root):
            for element in list(root.iter(f"{{{W}}}{name}")):
                element.getparent().remove(element)
        return edited(as_word_editor_writes(o), drop)

    with pytest.raises(ReceivedFileError, match=r"b1 \('A picture: '\): the editor changed a drawing, "):
        docx(o, lambda root: set_text(root, "A picture: ", "The picture: "), dropping("drawing"))
    with pytest.raises(ReceivedFileError, match=r"b2 \('Noted'\): the editor changed a comment, "):
        docx(o, lambda root: set_text(root, "Noted", "Noted twice"), dropping("commentRangeStart"))
    hangul = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>개체: </hp:t><hp:ole id='4' objectType='EMBEDDED'/>"))])
    n0 = edited(as_rhwp_writes(hangul), lambda root: first(root, "ole", HP).getparent().remove(first(root, "ole", HP)))
    with pytest.raises(ReceivedFileError, match=r"b1 \('개체: '\): the editor changed an OLE object, "):
        hwpx(hangul, lambda root: set_text(root, "개체: ", "새 개체: "), n0)


def test_a_copy_carries_review_marks_but_no_note_or_field_the_editor_made():
    o = word_part([word_p("Title", "1A000001"), PICTURE])

    def new_paragraph(xml: str):
        def change(root):
            root[0].insert(1, etree.fromstring(f"<w:p xmlns:w='{W}' xmlns:r='{R_NS}'>{xml}</w:p>"))
        return change

    for xml, what in (("<w:r><w:footnoteReference w:id='99'/></w:r>", "a note reference"),
                      ("<w:fldSimple w:instr='INCLUDETEXT \"http://x\"'><w:r><w:t>x</w:t></w:r></w:fldSimple>",
                       "a field"),
                      ("<w:subDoc r:id='rId9'/>", "a subdocument")):
        with pytest.raises(ReceivedFileError, match=rf"^b0 \('Title'\): the editor put {what} after it, "):
            docx(o, new_paragraph(xml))
    for name, xml in (("t", "<w:r><w:t>plain new</w:t></w:r>"), ("commentReference", "<w:r><w:commentReference w:id='7'/></w:r>"),
                      ("ins", "<w:ins w:id='5' w:author='x'><w:r><w:t>new</w:t></w:r></w:ins>")):
        assert first(tree(docx(o, new_paragraph(xml)))[0][1], name) is not None

    # Written whole (the editor dropped the paragraph's proofing marks): a drawing it gains is
    # refused, a tracked change is written; what it had is copied with the typed text.
    n0 = without_proofing(o)
    out = docx(o, lambda root: list(root.iter(f"{{{W}}}p"))[1].append(etree.fromstring(
        f"<w:del xmlns:w='{W}' w:id='6' w:author='x'><w:r><w:delText>gone</w:delText></w:r></w:del>")), n0)
    assert b'<w:del w:id="6" w:author="x">' in out and b"drawing" in out

    def second_drawing(root):
        paragraph = list(root.iter(f"{{{W}}}p"))[1]
        paragraph.append(copy.deepcopy(first(root, "drawing").getparent()))

    with pytest.raises(ReceivedFileError, match=r"b1 \('A picture: '\): the editor changed a drawing, "):
        docx(o, second_drawing, n0)
    noted = word_part([word_p("Title", "1A000001"),
                       "<w:p w14:paraId='1A000002'><w:proofErr w:type='spellStart'/><w:r><w:t>Body</w:t></w:r>"
                       "<w:r><w:footnoteReference w:id='1'/></w:r></w:p>"])
    out = docx(noted, lambda root: set_text(root, "Body", "Body text"), without_proofing(noted))
    assert b"Body text" in out and b"<w:footnoteReference w:id=\"1\"/>" in out

    hangul = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>본문</hp:t>"))])

    def new_note(root):
        root.append(etree.fromstring(
            f"<hp:p xmlns:hp='{HP}' id='9' paraPrIDRef='0' styleIDRef='0'><hp:run charPrIDRef='0'><hp:ctrl>"
            "<hp:footNote number='2'/></hp:ctrl><hp:t>주</hp:t></hp:run></hp:p>"))

    with pytest.raises(ReceivedFileError, match=r"^b1 \('본문'\): the editor put a footnote after it, "):
        hwpx(hangul, new_note)
    with pytest.raises(ReceivedFileError, match="the editor changed a check box, "):
        box = hangul_part([FIRST, hangul_p(2, hangul_run(CHECK_BTN))])
        hwpx(box, lambda root: first(root, "checkBtn", HP).attrib.pop("value"))


def test_a_row_put_where_a_row_of_another_layout_went_is_a_delete_and_an_insert():
    # The agent inserts a row below the first and deletes the merged row after it in one batch:
    # the row count stays 3 and the two rows meet in one unequal range. They are a delete and an
    # insert, not one row whose cells were merged or split.
    rows = [["이름", "김철수", "나이"], [("가로로 합친 칸", 2), "41"], ["주소", "서울", "끝"]]
    o = holding(rows)
    n0 = as_rhwp_writes(o)
    swapped = as_rhwp_writes(holding([rows[0], ["새", "줄", "칸"], rows[2]]))
    out = graft(o, n0, swapped, SECTION, "hwpx", "editor", rules=HwpxRules()).data
    assert [[cell[0] for cell in line] for line in table_of(out)[2]] == [["이름", "김철수", "나이"], ["새", "줄", "칸"],
                                                                         ["주소", "서울", "끝"]]
    # A row whose cells are merged or split in place keeps its text: still refused.
    for changed in ([rows[0], [("가로로 합친 칸41", 3)], rows[2]], [rows[0], ["가로로 합친 칸", "", "41"], rows[2]]):
        with pytest.raises(ReceivedFileError, match="the table's layout"):
            graft(o, n0, as_rhwp_writes(holding(changed)), SECTION, "hwpx", "editor", rules=HwpxRules())


def test_a_row_added_inside_a_vertical_merge_widens_it():
    def merged(rows: list[list]):
        """*rows* with the first column one cell spanning every row."""
        def change(root):
            table = first(root, "tbl", HP)
            for row in table.findall(f"{{{HP}}}tr")[1:]:
                row.remove(row.find(f"{{{HP}}}tc"))
            first(root, "cellSpan", HP).set("rowSpan", str(len(rows)))
        return edited(holding(rows), change)

    o = merged([["가", "나", "다"], ["", "마", "바"]])
    n1 = as_rhwp_writes(merged([["가", "나", "다"], ["", "새", "줄"], ["", "마", "바"]]))
    out = graft(o, as_rhwp_writes(o), n1, SECTION, "hwpx", "editor", rules=HwpxRules()).data
    table, _, cells = table_of(out)
    assert table["rowCnt"] == "3" and cells[0][0][2]["rowSpan"] == "3"
    assert [[cell[0] for cell in line] for line in cells] == [["가", "나", "다"], ["새", "줄"], ["마", "바"]]
    assert [{cell[1]["rowAddr"] for cell in line} for line in cells] == [{"0"}, {"1"}, {"2"}]


KIM = ("<w:p w14:paraId='1A000002'><w:proofErr w:type='spellStart'/><w:r><w:t xml:space='preserve'>Review: </w:t></w:r>"
       "<w:ins w:id='1' w:author='Kim' w:date='2026-12-01T00:00:00Z'><w:r><w:t>inserted by Kim</w:t></w:r></w:ins>"
       "</w:p>")
INCLUDE_PICTURE = ("<w:r><w:fldChar w:fldCharType='begin'/></w:r>"
                   "<w:r><w:instrText xml:space='preserve'> INCLUDEPICTURE \"http://example.com/a.png\" \\d "
                   "</w:instrText></w:r><w:r><w:fldChar w:fldCharType='separate'/></w:r>"
                   "<w:r><w:fldChar w:fldCharType='end'/></w:r>")


def test_guarded_content_is_refused_however_deep_it_is_put():
    o = word_part([word_p("Title", "1A000001"), KIM])

    def into_kim(xml: str):
        def change(root):
            insertion = first(root, "ins")
            for run in etree.fromstring(f"<w:x xmlns:w='{W}'>{xml}</w:x>"):
                insertion.append(run)
        return change

    whole = without_proofing(o)  # the paragraph is written whole
    for xml, what in (("<w:r><w:footnoteReference w:id='99'/></w:r>", "a note reference"),
                      (INCLUDE_PICTURE, "a field")):
        with pytest.raises(ReceivedFileError, match=rf"b1 \('Review: inserted by Kim'\): the editor changed {what}, "):
            docx(o, into_kim(xml), whole)
    # Another change or a comment's mark put inside Kim's insertion is written, in either way.
    for n0 in (None, whole):
        for xml in ("<w:del w:id='8' w:author='x'><w:r><w:delText>gone</w:delText></w:r></w:del>",
                    "<w:commentRangeStart w:id='4'/>"):
            kid = etree.fromstring(f"<w:x xmlns:w='{W}'>{xml}</w:x>")[0]
            assert first(first(tree(docx(o, into_kim(xml), n0)), "ins"), etree.QName(kid).localname) is not None
    # Item by item (the paragraph keeps its proofing marks), a complex field's runs put inside
    # Kim's insertion are refused too.
    with pytest.raises(ReceivedFileError, match="the editor changed a field, "):
        docx(o, into_kim(INCLUDE_PICTURE))
    # Text typed inside Kim's insertion is copied, in either way.
    for n0 in (None, whole):
        out = docx(o, lambda root: set_text(root, "inserted by Kim", "inserted by Kim and me"), n0)
        assert b"inserted by Kim and me" in out

    # An existing field's instruction changed in a paragraph written whole is refused.
    paged = word_part([word_p("Title", "1A000001"), BOOKMARKED])

    def fetch(root):
        first(root, "instrText").text = ' INCLUDEPICTURE "http://example.com/a.png" '

    with pytest.raises(ReceivedFileError, match=r"b1 \('Before mark1'\): the editor changed a field, "):
        docx(paged, fetch, without_proofing(paged))
    # A new paragraph holding a complex field (Word would fetch the address) is refused.
    with pytest.raises(ReceivedFileError, match="the editor put a field after it, "):
        docx(o, lambda root: root[0].insert(1, etree.fromstring(f"<w:p xmlns:w='{W}'>{INCLUDE_PICTURE}</w:p>")))


def test_a_deleted_paragraph_takes_its_note_comment_or_field_with_it():
    noted = word_part([word_p("Title", "1A000001"),
                       "<w:p w14:paraId='1A000002'><w:commentRangeStart w:id='3'/><w:r><w:t>Body</w:t></w:r>"
                       "<w:r><w:footnoteReference w:id='1'/></w:r><w:commentRangeEnd w:id='3'/>" + INCLUDE_PICTURE
                       + "</w:p>", KIM])

    def delete_second(root):
        root[0].remove(root[0][1])

    out = tree(docx(noted, delete_second))
    assert out.find(f".//{{{W}}}footnoteReference") is None and "Body" not in "".join(out.itertext())
    hangul = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>주석</hp:t><hp:ctrl><hp:footNote number='1'/></hp:ctrl>")),
                          hangul_p(3, hangul_run("<hp:t>끝</hp:t>"))])
    out = tree(hwpx(hangul, lambda root: root.remove(root[1])))
    assert out.find(f".//{{{HP}}}footNote") is None and "끝" in "".join(out.itertext())


def test_a_new_hangul_memo_is_refused():
    hangul = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>본문</hp:t>"))])

    def new_memo(root):
        root.append(etree.fromstring(
            f"<hp:p xmlns:hp='{HP}' id='9' paraPrIDRef='0' styleIDRef='0'><hp:run charPrIDRef='0'><hp:ctrl>"
            "<hp:hiddenComment><hp:subList/></hp:hiddenComment></hp:ctrl><hp:t>메모</hp:t></hp:run></hp:p>"))

    with pytest.raises(ReceivedFileError, match=r"^b1 \('본문'\): the editor put a memo after it, "):
        hwpx(hangul, new_memo)


# Task 3b: the everyday edits. Each n1 below is written the way eigenpal 2.46.0 or rhwp 0.9.2
# wrote it in a real headless save of PR 3's samples (setHyperlink, insertTable,
# insertInlinePicture, splitParagraph; applyCharFormat fontName, insertPicture, splitParagraph).

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
#: eigenpal's inline picture, as insertInlinePicture writes it.
NEW_PICTURE = (
    f"<w:drawing xmlns:w='{W}' xmlns:a='{A_NS}' xmlns:pic='{PIC_NS}' xmlns:r='{R_NS}' xmlns:wp='{WP}'>"
    "<wp:inline distB='0' distL='0' distR='0' distT='0'><wp:extent cx='571500' cy='285750'/>"
    "<wp:docPr id='{id}' name=''/>"
    "<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect='1'/></wp:cNvGraphicFramePr><a:graphic>"
    f"<a:graphicData uri='{PIC_NS}'><pic:pic><pic:nvPicPr><pic:cNvPr descr='' id='0' name=''/><pic:cNvPicPr/>"
    "</pic:nvPicPr><pic:blipFill><a:blip r:embed='rId11'/><a:srcRect/><a:stretch><a:fillRect/></a:stretch>"
    "</pic:blipFill>"
    "<pic:spPr><a:xfrm><a:off x='0' y='0'/><a:ext cx='571500' cy='285750'/></a:xfrm><a:prstGeom prst='rect'><a:avLst/>"
    "</a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>")
#: eigenpal's new table, as insertTable writes it (one row of two empty cells).
NEW_TABLE = (
    f"<w:tbl xmlns:w='{W}' xmlns:w14='{W14}'><w:tblPr><w:tblW w:type='auto' w:w='0'/><w:tblBorders>"
    "<w:top w:color='auto' w:space='0' w:sz='4' w:val='single'/><w:insideV w:color='auto' w:space='0' w:sz='4' "
    "w:val='single'/></w:tblBorders><w:tblLook w:firstColumn='1' w:firstRow='1' w:val='04A0'/></w:tblPr><w:tblGrid>"
    "<w:gridCol w:w='4680'/><w:gridCol w:w='4680'/></w:tblGrid><w:tr><w:tc><w:tcPr><w:tcW w:type='dxa' w:w='4680'/>"
    "</w:tcPr><w:p w14:paraId='31412855' w14:textId='31412855'/></w:tc><w:tc><w:tcPr><w:tcW w:type='dxa' w:w='4680'/>"
    "</w:tcPr><w:p w14:paraId='304126C2' w14:textId='304126C2'/></w:tc></w:tr></w:tbl>")
WORD_PICTURE = (  # the file's own picture, docPr 1
    "<w:p w14:paraId='1A000004'><w:r><w:t xml:space='preserve'>A picture: </w:t></w:r><w:r><w:drawing><wp:inline>"
    "<wp:extent cx='914400' cy='457200'/><wp:docPr id='1' name='Picture 1'/></wp:inline></w:drawing></w:r></w:p>")


def link_on(word: str, target: dict):
    """eigenpal's setHyperlink on *word* of a run: the run split, the word in a w:hyperlink holding a
    run styled Hyperlink, with *target* (r:id or w:anchor) and w:history."""
    def change(root):
        t = next(t for t in root.iter(f"{{{W}}}t") if word in (t.text or ""))
        run = t.getparent()
        before, after = t.text.split(word, 1)
        t.text = before
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        link = etree.Element(f"{{{W}}}hyperlink", {**target, f"{{{W}}}history": "1"})
        inner = etree.SubElement(link, f"{{{W}}}r")
        etree.SubElement(etree.SubElement(inner, f"{{{W}}}rPr"), f"{{{W}}}rStyle", {f"{{{W}}}val": "Hyperlink"})
        etree.SubElement(inner, f"{{{W}}}t").text = word
        tail = etree.Element(f"{{{W}}}r")
        etree.SubElement(tail, f"{{{W}}}t").text = after
        run.addnext(link)
        link.addnext(tail)
    return change


def test_a_hyperlink_is_made_on_existing_text_to_an_address_or_a_bookmark():
    o = word_part([word_p("Quarterly letter", "1A000001"), word_p("A centred paragraph about the budget.", "1A000002"),
                   "<w:p w14:paraId='1A000003'><w:bookmarkStart w:id='0' w:name='mark'/><w:r><w:t>Closing</w:t></w:r>"
                   "<w:bookmarkEnd w:id='0'/></w:p>"])
    out = docx(o, link_on("budget", {f"{{{R_NS}}}id": "rId11"}))
    link = first(tree(out), "hyperlink")
    assert link.get(f"{{{R_NS}}}id") == "rId11" and "".join(link.itertext()) == "budget"
    assert [a == b for a, b in zip(block_bytes(out), block_bytes(o))] == [True, False, True, True]
    assert b"#mark" not in out and "w:anchor" in etree.tostring(first(tree(docx(
        o, link_on("Quarterly", {f"{{{W}}}anchor": "mark"}))), "hyperlink")).decode()
    # Unlinked again on the next save: the w:hyperlink goes and its text stays.
    linked = as_word_editor_writes(out)
    unlinked = edited(linked, lambda root: first(root, "hyperlink").getparent().replace(
        first(root, "hyperlink"), first(root, "hyperlink")[0]))
    again = graft(out, linked, unlinked, DOCX_MAIN, "docx", "editor", rules=DocxRules()).data
    assert b"hyperlink" not in again and b"budget" in again
    # A link of settings a save does not write (a frame to open it in) is refused by name, with the
    # paragraph's text as the file had it before the run was split.
    with pytest.raises(ReceivedFileError, match=r"^b1 \('A centred paragraph about the budget.'\): the editor changed "
                                                r"a hyperlink's settings, "):
        docx(o, link_on("budget", {f"{{{R_NS}}}id": "rId11", f"{{{W}}}tgtFrame": "_blank"}))
    with pytest.raises(ReceivedFileError, match="the editor changed a hyperlink's settings, "):
        docx(o, link_on("budget", {}))


def test_symbols_and_hyphens_are_typed_and_deleted():
    o = word_part([word_p("Title", "1A000001"),
                   "<w:p w14:paraId='1A000002'><w:r><w:t xml:space='preserve'>Symbol line </w:t></w:r>"
                   "<w:r><w:sym w:font='Wingdings' w:char='F0FC'/></w:r>"
                   "<w:r><w:t xml:space='preserve'> done</w:t></w:r></w:p>",
                   "<w:p w14:paraId='1A000003'><w:r><w:t>Hyphen line co</w:t><w:noBreakHyphen/>"
                   "<w:t>operate and re</w:t>"
                   "<w:softHyphen/><w:t>use</w:t></w:r></w:p>"])

    def drop(tag):
        def change(root):
            mark = first(root, tag)
            mark.getparent().remove(mark)
        return change

    assert b"w:sym" not in docx(o, drop("sym"))
    assert b"noBreakHyphen" not in docx(o, drop("noBreakHyphen"))
    assert b"softHyphen" not in docx(o, drop("softHyphen"))
    changed = docx(o, lambda root: first(root, "sym").set(f"{{{W}}}char", "F0FB"))
    assert b'w:char="F0FB"' in changed and b"'F0FC'" not in changed
    added = docx(o, lambda root: first(root, "t").getparent().append(etree.Element(f"{{{W}}}noBreakHyphen")))
    assert b"<w:noBreakHyphen/></w:r></w:p>" in block_bytes(added)[0]


def test_a_new_table_is_copied_with_its_grid_rows_and_cells():
    o = word_part([word_p("Title", "1A000001"), word_p("Closing paragraph", "1A000002")])
    out = docx(o, lambda root: root[0].insert(1, etree.fromstring(NEW_TABLE)))
    table = first(tree(out), "tbl")
    assert len(table.findall(f"{{{W}}}tblGrid/{{{W}}}gridCol")) == 2 and len(table.findall(f".//{{{W}}}tc")) == 2
    assert [a == b for a, b in zip(block_bytes(out), block_bytes(o))] == [True, False, False]
    assert block_bytes(out)[2] == block_bytes(o)[1]
    # Taken out again by the next save.
    n0 = as_word_editor_writes(out)
    untabled = edited(n0, lambda root: root[0].remove(first(root, "tbl")))
    assert b"w:tbl" not in graft(out, n0, untabled, DOCX_MAIN, "docx", "editor", rules=DocxRules()).data
    # A new table holding what a save does not write is refused, naming the block it goes after.
    holding_box = NEW_TABLE.replace("<w:p w14:paraId='304126C2' w14:textId='304126C2'/>",
                                    "<w:p><w:r><w:drawing><wp:anchor/></w:drawing></w:r></w:p>")
    with pytest.raises(ReceivedFileError, match=r"^b0 \('Title'\): the editor put a drawing after it, "):
        docx(o, lambda root: root[0].insert(1, etree.fromstring(holding_box.replace(
            "<w:tbl ", f"<w:tbl xmlns:wp='{WP}' "))))
    # Before the first block, the next one is named.
    with pytest.raises(ReceivedFileError, match=r"^b0 \('Title'\): the editor put a drawing before it, "):
        docx(o, lambda root: root[0].insert(0, etree.fromstring(holding_box.replace(
            "<w:tbl ", f"<w:tbl xmlns:wp='{WP}' "))))


def picture_after(word: str, id: str = "2"):
    """eigenpal's insertInlinePicture after *word*: the run's text split around a new w:drawing."""
    def change(root):
        t = next(t for t in root.iter(f"{{{W}}}t") if (t.text or "").startswith(word))
        rest = etree.SubElement(t.getparent(), f"{{{W}}}t")
        rest.text, t.text = t.text[len(word):], word
        rest.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        rest.addprevious(etree.fromstring(NEW_PICTURE.replace("{id}", id)))
    return change


def test_a_new_picture_is_copied_under_a_drawing_id_the_part_does_not_use():
    o = word_part([word_p("Title", "1A000001"), WORD_PICTURE, word_p("Closing paragraph of the letter.", "1A000002")])
    inserted = docx(o, picture_after("Closing"))
    ids = [element.get("id") for element in tree(inserted).iter(f"{{{WP}}}docPr")]
    assert ids == ["1", "2"] and len(list(tree(inserted).iter(f"{{{PIC_NS}}}pic"))) == 1
    # An id the file's own picture has is given the next free one.
    assert [element.get("id") for element in tree(docx(o, picture_after("Closing", "1"))).iter(f"{{{WP}}}docPr")] == [
        "1", "2"]
    # A picture inserted in one paragraph and the file's picture in another written whole in the
    # same save: the file's keeps its id, which the paragraph written whole gives up and takes back.
    both = word_part([word_p("Title", "1A000001"), WORD_PICTURE.replace(
        "<w:r><w:t xml:space='preserve'>A picture", "<w:proofErr w:type='spellStart'/><w:r><w:t xml:space='preserve'>"
        "A picture"), word_p("Closing paragraph of the letter.", "1A000002")])
    out = docx(both, lambda root: (set_text(root, "A picture: ", "A small picture: "), picture_after("Closing")(root)),
               without_proofing(both))
    assert [element.get("id") for element in tree(out).iter(f"{{{WP}}}docPr")] == ["1", "2"]
    # In a paragraph written whole (the editor dropped its proofing mark), and in a new paragraph.
    proofed = word_part([word_p("Title", "1A000001"), WORD_PICTURE.replace(
        "<w:r><w:t xml:space='preserve'>A picture",
        "<w:proofErr w:type='spellStart'/><w:r><w:t xml:space='preserve'>A picture")])
    out = docx(proofed, picture_after("A picture"), without_proofing(proofed))
    assert [element.get("id") for element in tree(out).iter(f"{{{WP}}}docPr")] == ["2", "1"]
    assert b"proofErr" not in out
    new = docx(o, lambda root: root[0].insert(1, etree.fromstring(
        f"<w:p xmlns:w='{W}'><w:r>{NEW_PICTURE.replace('{id}', '1')}</w:r></w:p>")))
    assert [element.get("id") for element in tree(new).iter(f"{{{WP}}}docPr")] == ["2", "1"]
    # A picture deleted is refused, as since Task 3 (a deleted row holding a picture): the one just
    # inserted as well, since the file it is now in cannot tell it from its own.
    n0 = as_word_editor_writes(inserted)
    with pytest.raises(ReceivedFileError, match=r"^b2 \('Closing paragraph of the letter.'\): the editor changed a "
                                                r"drawing, "):
        graft(inserted, n0, edited(n0, lambda root: [d.getparent().remove(d) for d in list(root.iter(
            f"{{{W}}}drawing"))[1:]]), DOCX_MAIN, "docx", "editor", rules=DocxRules())
    with pytest.raises(ReceivedFileError, match=r"^b1 \('A picture: '\): the editor changed a drawing, "):
        graft(inserted, n0, edited(n0, lambda root: first(root, "drawing").getparent().remove(first(root, "drawing"))),
              DOCX_MAIN, "docx", "editor", rules=DocxRules())
    # A picture linked from outside, one with a link on it, a floating one, or other content is
    # refused; so is a change to the file's own picture.
    for wrong in (NEW_PICTURE.replace("r:embed='rId11'", "r:link='rId11'"),
                  NEW_PICTURE.replace("<wp:docPr id='{id}' name=''/>", "<wp:docPr id='{id}' name=''><a:hlinkClick "
                                      "r:id='rId12'/></wp:docPr>"),
                  NEW_PICTURE.replace("wp:inline", "wp:anchor"),
                  NEW_PICTURE.replace("<pic:cNvPicPr/>", "<pic:cNvPicPr/><w:p/>")):
        def put(root, wrong=wrong):
            picture_after("Closing")(root)
            drawing = list(root.iter(f"{{{W}}}drawing"))[-1]
            drawing.getparent().replace(drawing, etree.fromstring(wrong.replace("{id}", "2")))
        with pytest.raises(ReceivedFileError, match=r"^b2 \('Closing paragraph of the letter.'\): the editor changed "
                                                    r"a drawing, "):
            docx(o, put)
    with pytest.raises(ReceivedFileError, match=r"^b1 \('A picture: '\): the editor changed a drawing, "):
        docx(o, lambda root: first(root, "extent", WP).set("cx", "1"))


RHWP_PICTURE = (  # rhwp's insertPicture
    f"<hp:pic xmlns:hp='{HP}' xmlns:hc='http://www.hancom.co.kr/hwpml/2011/core' id='0' zOrder='1' "
    "numberingType='PICTURE' textWrap='SQUARE' textFlow='BOTH_SIDES' lock='0' dropcapstyle='None' href='' "
    "groupLevel='0' "
    "instid='0' reverse='0'><hp:offset x='0' y='0'/><hp:orgSz width='7200' height='3600'/><hp:curSz width='7200' "
    "height='3600'/><hp:flip horizontal='0' vertical='0'/><hp:rotationInfo angle='0' centerX='0' centerY='0' "
    "rotateimage='0'/><hp:renderingInfo><hc:transMatrix e1='1' e2='0' e3='0' e4='0' e5='1' e6='0'/>"
    "<hc:scaMatrix e1='1' e2='0' e3='0' e4='0' e5='1' e6='0'/><hc:rotMatrix e1='1' e2='0' e3='0' e4='0' e5='1' e6='0'/>"
    "</hp:renderingInfo>"
    "<hp:imgRect><hc:pt0 x='0' y='0'/><hc:pt1 x='7200' y='0'/><hc:pt2 x='7200' y='3600'/><hc:pt3 x='0' y='3600'/>"
    "</hp:imgRect><hp:imgClip left='0' right='4500' top='0' bottom='2250'/><hp:inMargin left='0' right='0' top='0' "
    "bottom='0'/><hp:imgDim dimwidth='4500' dimheight='2250'/><hc:img binaryItemIDRef='image2' bright='0' contrast='0' "
    "effect='REAL_PIC' alpha='0'/><hp:effects></hp:effects><hp:sz width='7200' widthRelTo='ABSOLUTE' height='3600' "
    "heightRelTo='ABSOLUTE' protect='0'/><hp:pos treatAsChar='0' affectLSpacing='0' flowWithText='0' allowOverlap='0' "
    "holdAnchorAndSO='0' vertRelTo='PAPER' horzRelTo='PAPER' vertAlign='TOP' horzAlign='LEFT' vertOffset='0' "
    "horzOffset='0'/><hp:outMargin left='0' right='0' top='0' bottom='0'/></hp:pic>")


def test_a_new_hangul_picture_is_copied_under_ids_the_part_does_not_use():
    o = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>마지막 문단입니다.</hp:t>")),
                     hangul_p(3, hangul_run("<hp:t>그림: </hp:t><hp:pic id='0' instid='0' zOrder='1'><hp:sz width='1'/>"
                                            "</hp:pic>"))])

    def put(picture: str):
        def change(root):
            t = next(t for t in root.iter(f"{{{HP}}}t") if t.text == "마지막 문단입니다.")
            rest = etree.SubElement(t.getparent(), f"{{{HP}}}t")
            t.text, rest.text = "마지막", " 문단입니다."
            rest.addprevious(etree.fromstring(picture))
        return change

    out = hwpx(o, put(RHWP_PICTURE))
    pictures = list(tree(out).iter(f"{{{HP}}}pic"))
    assert [(pic.get("id"), pic.get("instid")) for pic in pictures] == [("1", "1"), ("0", "0")]
    assert first(tree(out), "img", "http://www.hancom.co.kr/hwpml/2011/core").get("binaryItemIDRef") == "image2"
    # A new paragraph holding one; its deletion refused, as a deleted picture is.
    out = hwpx(o, lambda root: root.insert(2, etree.fromstring(
        f"<hp:p xmlns:hp='{HP}' id='20' paraPrIDRef='0'><hp:run charPrIDRef='0'>{RHWP_PICTURE}</hp:run></hp:p>")))
    assert len(list(tree(out).iter(f"{{{HP}}}pic"))) == 2
    n0 = as_rhwp_writes(out)
    with pytest.raises(ReceivedFileError, match=r"^b2 \(''\): the editor changed a picture, "):
        graft(out, n0, edited(n0, lambda root: root.remove(root[2])), SECTION, "hwpx", "editor", rules=HwpxRules())
    # A picture with a link on it, or a caption, is refused; so is a change to the file's picture.
    for wrong in (RHWP_PICTURE.replace("href=''", "href='http://example.com'"),
                  RHWP_PICTURE.replace("<hp:effects></hp:effects>", "<hp:caption/>")):
        with pytest.raises(ReceivedFileError, match=r"^b1 \('마지막 문단입니다.'\): the editor changed a picture, "):
            hwpx(o, put(wrong))
    with pytest.raises(ReceivedFileError, match=r"^b2 \('그림: '\): the editor changed a picture, "):
        hwpx(o, lambda root: first(root, "sz", HP).set("width", "2"))


def test_a_tab_whose_width_alone_changed_is_copied():
    """rhwp 0.9.2 never changed a tab's width alone in a headless save (typing before and after a
    tab, a long line, reflowLinesegs, renderPageSvg); Hangul works a tab's width out from where
    the line puts the next text, so an editor that does write it is copied. n1 is built."""
    o = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>이름<hp:tab width='4000' leader='0' type='1'/>값</hp:t>"))])
    out = hwpx(o, lambda root: first(root, "tab", HP).set("width", "5200"))
    assert b'width="5200"' in out and b"<hp:t>\xec\x9d\xb4\xeb\xa6\x84" in out
    with pytest.raises(ReceivedFileError, match=r"^b1 \('이름값'\): the editor changed a tab, "):
        hwpx(o, lambda root: first(root, "tab", HP).set("leader", "3"))


#: Enter pressed before a field, a note reference or a comment moves it into the new paragraph.
PAGE_FIELD = ("<w:r><w:fldChar w:fldCharType='begin'/></w:r><w:r><w:instrText xml:space='preserve'> PAGE </w:instrText>"
              "</w:r><w:r><w:fldChar w:fldCharType='separate'/></w:r><w:r><w:t>1</w:t></w:r>"
              "<w:r><w:fldChar w:fldCharType='end'/></w:r>")


def split_after(text: str, where: int):
    """Enter pressed after the first *where* characters of the w:t or hp:t reading *text*: the
    paragraph is cut there, what follows going to a new paragraph after it (as both editors do)."""
    def change(root):
        t = next(t for t in root.iter(f"{{{W}}}t", f"{{{HP}}}t") if t.text == text)
        p = next(node for node in t.iterancestors() if node.tag in (f"{{{W}}}p", f"{{{HP}}}p"))
        run = t.getparent()
        new_p = etree.Element(p.tag, {key: value for key, value in p.attrib.items() if key == "paraPrIDRef"})
        new_run = etree.SubElement(new_p, run.tag, dict(run.attrib))
        rest = etree.SubElement(new_run, t.tag)
        t.text, rest.text = text[:where], text[where:]
        moving = list(t.itersiblings())
        for node in moving:
            new_run.append(node)
        for later in list(run.itersiblings()):
            new_p.append(later)
        p.addnext(new_p)
    return change


def test_enter_moves_a_field_into_the_new_paragraph_with_the_files_attributes():
    o = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>성명: </hp:t>" + FIELD_BEGIN + "<hp:t>이름을 쓰세요</hp:t>"
                                                   + FIELD_END + "<hp:t> (인)</hp:t>")),
                     hangul_p(3, hangul_run("<hp:t>마지막</hp:t>"))])
    for where in (0, 2, 4):  # Enter at the start, inside "성명: ", and just before the field
        out = hwpx(o, split_after("성명: ", where))
        begin = first(tree(out), "fieldBegin", HP)
        assert begin.get("zorder") == "-1"  # rhwp drops it; the file's is kept
        texts = ["".join(t.text or "" for t in p.iter(f"{{{HP}}}t")) for p in tree(out)[1:]]
        assert texts[0] == "성명: "[:where] and texts[1] == "성명: "[where:] + "이름을 쓰세요 (인)"
    # Inside the field and after it, rhwp keeps the field where it is (truncating it inside).
    after = hwpx(o, split_after(" (인)", 1))
    assert [len(list(p.iter(f"{{{HP}}}fieldBegin"))) for p in tree(after)[1:]] == [1, 0, 0]


def test_enter_before_a_field_and_typing_in_the_next_paragraph_go_in_one_save():
    """The field's paragraph pairs with the part holding the field and the check box paragraph
    with itself (rhwp splitParagraph, then insertText in the box's paragraph): by position the
    box's paragraph would pair with the new one and lose its box."""
    o = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>성명: </hp:t>" + FIELD_BEGIN + "<hp:t>이름을 쓰세요</hp:t>"
                                                   + FIELD_END + "<hp:t> (인)</hp:t>")),
                     hangul_p(3, hangul_run(CHECK_BTN + "<hp:t> 동의합니다</hp:t>"))])

    def both(root):
        split_after("성명: ", 4)(root)
        set_text(root, " 동의합니다", " 꼭 동의합니다")

    out = hwpx(o, both)
    paragraphs = list(tree(out))
    assert [p.get("id") for p in paragraphs] == ["1", "4", "2", "3"]  # the field's and the box's are the file's
    assert first(paragraphs[2], "fieldBegin", HP).get("zorder") == "-1"
    assert b" \xea\xbc\xad \xeb\x8f\x99\xec\x9d\x98\xed\x95\xa9\xeb\x8b\x88\xeb\x8b\xa4" in out and b"checkBtn" in out


def test_a_guarded_element_enters_a_new_paragraph_only_when_it_leaves_the_one_before():
    """Two fields on one line, Enter between them: the second moves into the new paragraph, which
    takes it from the paragraph before; a field that left no paragraph may not."""
    second = FIELD_BEGIN.replace("id='7'", "id='8'").replace("성명", "주소") + "<hp:t>주소</hp:t>" + FIELD_END.replace(
        "beginIDRef='7'", "beginIDRef='8'")
    o = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>성명: </hp:t>" + FIELD_BEGIN + "<hp:t>이름</hp:t>" + FIELD_END
                                                   + "<hp:t>, </hp:t>" + second)),
                     hangul_p(3, hangul_run("<hp:t>마지막</hp:t>"))])
    out = hwpx(o, split_after(", ", 1))
    paragraphs = tree(out)[1:3]
    assert [[begin.get("name") for begin in p.iter(f"{{{HP}}}fieldBegin")] for p in paragraphs] == [["성명"], ["주소"]]
    assert [begin.get("zorder") for begin in tree(out).iter(f"{{{HP}}}fieldBegin")] == ["-1", "-1"]
    # A field in a new paragraph that left none, or a different one from the field that left.
    with pytest.raises(ReceivedFileError, match=r"^b2 \('마지막'\): the editor put a field after it, "):
        hwpx(o, lambda root: root.append(copy.deepcopy(root[2])) or [
            root[3].insert(0, etree.fromstring(f"<hp:run xmlns:hp='{HP}' charPrIDRef='0'>{FIELD_BEGIN}</hp:run>"))])

    def other_field(root):
        split_after(", ", 1)(root)
        next(begin for begin in root.iter(f"{{{HP}}}fieldBegin") if begin.get("name") == "주소").set("name", "전화")

    with pytest.raises(ReceivedFileError, match="the editor put a field after it, "):
        hwpx(o, other_field)


def test_enter_in_a_word_line_with_a_field_a_note_or_a_comment_is_written():
    """eigenpal's splitParagraph: before a complex field, a note reference or a comment (the
    paragraph's shape pairs it with the part holding them), between a comment's start and end
    (its end and reference move: taken from the paragraph before), and inside a field's result,
    as Word splits it (the field's separate and end move)."""
    lines = {"field": f"<w:r><w:t xml:space='preserve'>Page line </w:t></w:r>{PAGE_FIELD}"
                      "<w:r><w:t xml:space='preserve'> after end</w:t></w:r>",
             "note": "<w:r><w:t xml:space='preserve'>Note line </w:t></w:r><w:r><w:footnoteReference w:id='1'/></w:r>"
                     "<w:r><w:t xml:space='preserve'> after end</w:t></w:r>",
             "comment": "<w:r><w:t xml:space='preserve'>Comment line </w:t></w:r><w:commentRangeStart w:id='0'/>"
                        "<w:r><w:t>commented</w:t></w:r><w:commentRangeEnd w:id='0'/>"
                        "<w:r><w:commentReference w:id='0'/></w:r>"
                        "<w:r><w:t xml:space='preserve'> after end</w:t></w:r>"}
    for name, line in lines.items():
        o = word_part([word_p("Title", "1A000001"), f"<w:p w14:paraId='1A000002'>{line}</w:p>",
                       word_p("Closing", "1A000003")])
        head = {"field": "Page line ", "note": "Note line ", "comment": "Comment line "}[name]
        for text, where in ((head, 5), (" after end", 6)):
            out = docx(o, split_after(text, where))
            assert len(tree(out)[0]) == 5, (name, text)
            def guarded(root):
                return sorted(etree.QName(node).localname for node in root[0].iter() if node.tag in {*DocxRules.guarded, *DocxRules.review})
            assert guarded(tree(out)) == guarded(tree(o))
        if name == "comment":
            out = docx(o, split_after("commented", 4))
            parts = [[etree.QName(node).localname for node in p.iter() if node.tag in {*DocxRules.guarded, *DocxRules.review}]
                     for p in tree(out)[0][1:3]]
            assert parts == [["commentRangeStart"], ["commentRangeEnd", "commentReference"]]
    # Inside the field's result "12": its separate and end move into the new paragraph.
    o = word_part([word_p("Title", "1A000001"),
                   f"<w:p w14:paraId='1A000002'>{PAGE_FIELD.replace('<w:t>1</w:t>', '<w:t>12</w:t>')}</w:p>"])
    out = docx(o, split_after("12", 1))
    assert [[node.get(f"{{{W}}}fldCharType") for node in p.iter(f"{{{W}}}fldChar")] for p in tree(out)[0][1:3]] == [
        ["begin", "separate"], ["end"]]


def test_enter_moves_a_field_out_of_a_paragraph_written_whole_and_in_a_cell():
    o = word_part([word_p("Title", "1A000001"),
                   "<w:p w14:paraId='1A000002'><w:proofErr w:type='spellStart'/><w:r><w:t>A </w:t></w:r>"
                   "<w:commentRangeStart w:id='0'/><w:r><w:t>commented</w:t></w:r><w:commentRangeEnd w:id='0'/>"
                   "<w:r><w:commentReference w:id='0'/></w:r></w:p>"])
    out = docx(o, split_after("commented", 4), without_proofing(o))
    assert [[etree.QName(node).localname for node in p.iter() if node.tag in {*DocxRules.guarded, *DocxRules.review}]
            for p in tree(out)[0][1:3]] == [["commentRangeStart"], ["commentRangeEnd", "commentReference"]]
    second = FIELD_BEGIN.replace("id='7'", "id='8'") + "<hp:t>B</hp:t>" + FIELD_END.replace("'7'", "'8'")
    cell = (FIELD_BEGIN + "<hp:t>A</hp:t>" + FIELD_END + "<hp:t>, </hp:t>" + second)
    o = holding([[cell, "x", "y"]])
    out = hwpx(o, split_after(", ", 1))
    cells = list(tree(out).iter(f"{{{HP}}}subList"))
    assert [len(list(p.iter(f"{{{HP}}}fieldBegin"))) for p in cells[0]] == [1, 1]


def test_a_check_box_in_a_paragraph_written_whole_keeps_the_files_glyph():
    o = word_part([word_p("Dear reader", "1A000001"), CONTROL_BOX.replace(
        "<w:r><w:t xml:space='preserve'>동의: ", "<w:proofErr w:type='spellStart'/><w:r><w:t xml:space='preserve'>동의: ")])
    n0 = without_proofing(o)
    out = docx(o, lambda root: (tick_as_eigenpal(root), set_text(root, "동의: ", "동의함: ")), n0)
    box = etree.tostring(first(tree(out), "sdt"), encoding="unicode")
    assert '<w14:checked w14:val="1"/>' in box and "<w:t>☒</w:t>" in box and "w:sym" not in box
    assert "eastAsia" not in box and "동의함: " in etree.tostring(tree(out), encoding="unicode")


def test_a_box_written_whole_holds_its_glyph_alone_and_a_link_is_made_in_a_paragraph_written_whole():
    o = word_part([word_p("Dear reader", "1A000001"), CONTROL_BOX.replace(
        "<w:r><w:t xml:space='preserve'>동의: ", "<w:proofErr w:type='spellStart'/><w:r><w:t xml:space='preserve'>동의: ")])
    n0 = without_proofing(o)
    with pytest.raises(ReceivedFileError, match=r"^b1 \('동의: ☐'\): the editor changed a check box, "):
        docx(o, lambda root: (set_text(root, "동의: ", "동의함: "), set_text(root, "☐", "☐ yes")), n0)
    out = docx(o, link_on("동의", {f"{{{R_NS}}}id": "rId11"}), n0)
    assert b"proofErr" not in out and b'<w:hyperlink xmlns:r=' not in out and b'r:id="rId11"' in out


def test_a_form_fields_choices_are_compared_in_a_paragraph_written_whole():
    drop_down = ("<w:p w14:paraId='1A000002'><w:proofErr w:type='spellStart'/><w:r><w:fldChar w:fldCharType='begin'>"
                 "<w:ffData><w:name w:val='Pick'/><w:ddList><w:listEntry w:val='가'/><w:listEntry w:val='나'/></w:ddList>"
                 "</w:ffData></w:fldChar></w:r>"
                 "<w:r><w:instrText xml:space='preserve'> FORMDROPDOWN </w:instrText></w:r>"
                 "<w:r><w:fldChar w:fldCharType='end'/></w:r><w:r><w:t> kept</w:t></w:r></w:p>")
    o = word_part([word_p("Title", "1A000001"), drop_down, LEGACY_BOX.replace(
        "<w:r><w:fldChar", "<w:proofErr w:type='spellStart'/><w:r><w:fldChar", 1)])
    n0 = without_proofing(o)
    with pytest.raises(ReceivedFileError, match=r"^b1 \(' kept'\): the editor changed a field, "):
        docx(o, lambda root: first(root, "listEntry").set(f"{{{W}}}val", "다"), n0)
    assert b" also kept" in docx(o, lambda root: set_text(root, " kept", " also kept"), n0)
    ticked = docx(o, lambda root: legacy_box("1")(root) or etree.SubElement(
        list(root.iter(f"{{{W}}}r"))[-1], f"{{{W}}}t").__setattr__("text", "!"), n0)
    assert b'<w:checked w:val="1"/>' in ticked


def test_a_refusal_names_the_block_as_the_file_has_it():
    """The block's text is read before anything is written, and is the paragraph's own (not the
    header, footer or note a Hangul paragraph holds); an insert earlier in the save does not move
    the ref."""
    header = ("<hp:ctrl><hp:header id='1'><hp:subList><hp:p id='9'><hp:run charPrIDRef='0'><hp:t>머리말 글</hp:t>"
              "</hp:run></hp:p></hp:subList></hp:header></hp:ctrl>")
    o = hangul_part([hangul_p(1, hangul_run(SECT_PR + header + "<hp:t>공문 제목</hp:t>")),
                     hangul_p(2, hangul_run("<hp:t>본문</hp:t>")), hangul_p(3, hangul_run(CHECK_BTN))])

    def both(root):
        root.insert(1, etree.fromstring(f"<hp:p xmlns:hp='{HP}' id='30' paraPrIDRef='0'><hp:run charPrIDRef='0'>"
                                        "<hp:t>새 문단</hp:t></hp:run></hp:p>"))
        first(root, "checkBtn", HP).set("caption", "거부")

    with pytest.raises(ReceivedFileError, match=r"^b2 \(''\): the editor changed a check box, "):
        hwpx(o, both)
    with pytest.raises(ReceivedFileError, match=r"^b0 \('공문 제목'\): the editor changed the page setup, "):
        hwpx(o, lambda root: first(root, "pagePr", HP).set("landscape", "NARROWLY"))


# Task 3b fix round (task-3b-review.md)

def test_a_new_table_carries_no_tracked_change_of_its_layout():
    o = word_part([word_p("Title", "1A000001"), word_p("Closing paragraph", "1A000002")])
    changes = {"tblPr": "<w:tblPrChange w:id='9' w:author='x'><w:tblPr/></w:tblPrChange>",
               "tblGrid": "<w:tblGridChange w:id='9'><w:tblGrid/></w:tblGridChange>",
               "tcPr": "<w:tcPrChange w:id='9' w:author='x'><w:tcPr/></w:tcPrChange>",
               "cell": "<w:cellIns w:id='9' w:author='x'/>"}
    for where, change in changes.items():
        table = (NEW_TABLE.replace("</w:tblPr>", change + "</w:tblPr>", 1) if where == "tblPr"
                 else NEW_TABLE.replace("</w:tblGrid>", change + "</w:tblGrid>", 1) if where == "tblGrid"
                 else NEW_TABLE.replace("</w:tcPr>", change + "</w:tcPr>", 1))
        with pytest.raises(ReceivedFileError, match=r"^b0 \('Title'\): the editor put a tracked change after it, "):
            docx(o, lambda root, table=table: root[0].insert(1, etree.fromstring(table)))
    for inner in ("<w:tblPrEx><w:tblPrExChange w:id='9' w:author='x'><w:tblPrEx/></w:tblPrExChange></w:tblPrEx>",
                  "<w:trPr><w:trPrChange w:id='9' w:author='x'><w:trPr/></w:trPrChange></w:trPr>"):
        table = NEW_TABLE.replace("<w:tr>", "<w:tr>" + inner, 1)
        with pytest.raises(ReceivedFileError, match="the editor put a tracked change after it, "):
            docx(o, lambda root, table=table: root[0].insert(1, etree.fromstring(table)))
    # A mark in a cell's text is a paragraph's, which a new table may hold.
    marked = NEW_TABLE.replace("<w:p w14:paraId='304126C2' w14:textId='304126C2'/>",
                               "<w:p><w:moveFromRangeStart w:id='9' w:name='m'/></w:p>")
    assert b"moveFromRangeStart" in docx(o, lambda root: root[0].insert(1, etree.fromstring(marked)))


def test_enter_does_not_take_a_content_control_with_a_field_it_moves():
    """A PAGE field inside a content control: Enter moves the field runs into the new paragraph
    and the control is gone. The control was not moved, so the save is refused."""
    o = word_part([word_p("Title", "1A000001"),
                   "<w:p w14:paraId='1A000002'><w:r><w:t xml:space='preserve'>Price </w:t></w:r><w:sdt><w:sdtPr>"
                   f"<w:alias w:val='Price'/></w:sdtPr><w:sdtContent>{PAGE_FIELD}</w:sdtContent></w:sdt></w:p>"])

    def enter(root):
        p = root[0][1]
        control = p.find(f"{{{W}}}sdt")
        p.remove(control)
        new = etree.SubElement(root[0], f"{{{W}}}p")
        for run in list(control.find(f"{{{W}}}sdtContent")):
            new.append(run)
        p.addnext(new)

    with pytest.raises(ReceivedFileError, match=r"^b1 \('Price 1'\): the editor changed a content control, "):
        docx(o, enter)


def test_a_field_moved_by_enter_keeps_its_settings():
    """A hyperlink field moved into the new paragraph with another target is refused, as it is in place."""
    link = ("<hp:ctrl><hp:fieldBegin id='8' type='HYPERLINK' name='' editable='0' dirty='0' fieldid='9'>"
            "<hp:parameters cnt='1' name=''><hp:stringParam name='Path'>https://example.com</hp:stringParam>"
            "</hp:parameters></hp:fieldBegin></hp:ctrl><hp:t>링크</hp:t>"
            "<hp:ctrl><hp:fieldEnd beginIDRef='8' fieldid='9'/></hp:ctrl>")
    o = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>성명: </hp:t>" + FIELD_BEGIN + "<hp:t>이름</hp:t>" + FIELD_END
                                                   + "<hp:t>, </hp:t>" + link)),
                     hangul_p(3, hangul_run("<hp:t>마지막</hp:t>"))])
    assert len(list(tree(hwpx(o, split_after(", ", 1))).iter(f"{{{HP}}}fieldBegin"))) == 2

    def retarget(root):
        split_after(", ", 1)(root)
        next(param for param in root.iter(f"{{{HP}}}stringParam") if param.get("name") == "Path").text = "file://x/y"

    with pytest.raises(ReceivedFileError, match="the editor put a field after it, "):
        hwpx(o, retarget)


def test_a_guarded_element_that_stays_cannot_also_enter_the_new_paragraph():
    o = word_part([word_p("Title", "1A000001"),
                   "<w:p w14:paraId='1A000002'><w:r><w:t xml:space='preserve'>Note line </w:t></w:r>"
                   "<w:r><w:footnoteReference w:id='1'/></w:r>"
                   "<w:r><w:t xml:space='preserve'> after end</w:t></w:r></w:p>"])

    def twice(root):
        split_after(" after end", 6)(root)
        new = root[0][2]
        new.insert(0, copy.deepcopy(next(root.iter(f"{{{W}}}footnoteReference")).getparent()))

    with pytest.raises(ReceivedFileError, match="the editor put a note reference after it, "):
        docx(o, twice)
    hangul = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>성명: </hp:t>" + FIELD_BEGIN + "<hp:t>이름</hp:t>"
                                                        + FIELD_END + "<hp:t> (인)</hp:t>"))])

    def copied_field(root):
        split_after(" (인)", 1)(root)
        root[2][0].insert(0, copy.deepcopy(next(root.iter(f"{{{HP}}}fieldBegin")).getparent()))

    with pytest.raises(ReceivedFileError, match="the editor put a field after it, "):
        hwpx(hangul, copied_field)


def test_a_moved_element_needs_the_files_own():
    """An element the editor holds and the file does not (made on load) cannot move into the file
    with Enter, nor leave a paragraph written whole."""
    o = word_part([word_p("Title", "1A000001"), word_p("Note line after end", "1A000002")])
    n0 = edited(as_word_editor_writes(o), lambda root: root[0][1].insert(1, etree.fromstring(
        f"<w:r xmlns:w='{W}'><w:footnoteReference w:id='1'/></w:r>")))
    with pytest.raises(ReceivedFileError, match="note reference"):
        docx(o, lambda root: (root[0][1].remove(root[0][1][1]), root[0][1].addnext(etree.fromstring(
            f"<w:p xmlns:w='{W}'><w:r><w:footnoteReference w:id='1'/></w:r></w:p>"))), n0)


def test_a_field_and_an_element_only_the_editor_holds_do_not_move_together():
    """The file's paragraph holds a field; the editor's holds that field and a note reference it
    made on load. Enter between them: the reference cannot enter the new paragraph, which the
    field's own paragraph does not hold in the file."""
    o = word_part([word_p("Title", "1A000001"),
                   f"<w:p w14:paraId='1A000002'><w:r><w:t>A</w:t></w:r>{PAGE_FIELD}<w:r><w:t>B</w:t></w:r></w:p>"])
    n0 = edited(as_word_editor_writes(o), lambda root: root[0][1].append(etree.fromstring(
        f"<w:r xmlns:w='{W}'><w:footnoteReference w:id='1'/></w:r>")))

    def enter(root):
        p = root[0][1]
        new = etree.Element(f"{{{W}}}p")
        for run in list(p)[-2:]:
            new.append(run)
        p.addnext(new)

    with pytest.raises(ReceivedFileError, match="the editor put a note reference after it, "):
        docx(o, enter, n0)


def test_a_picture_has_a_size_word_reads_and_a_link_shows_text():
    o = word_part([word_p("Title", "1A000001"), word_p("Closing paragraph of the letter.", "1A000002")])
    for extent in ("cx='-5' cy='285750'", "cx='571500' cy='99999999999999999'", "cx='a' cy='1'"):
        def put(root, extent=extent):
            picture_after("Closing")(root)
            size = list(root.iter(f"{{{WP}}}extent"))[-1]
            cx, cy = (part.split("=")[1].strip("'") for part in extent.split())
            size.set("cx", cx)
            size.set("cy", cy)
        with pytest.raises(ReceivedFileError, match="the editor changed a drawing, "):
            docx(o, put)
    with pytest.raises(ReceivedFileError, match="the editor changed a hyperlink's settings, "):
        docx(o, lambda root: root[0][1].append(etree.Element(f"{{{W}}}hyperlink", {f"{{{R_NS}}}id": "rId11"})))


def test_a_deleted_picture_is_judged_by_its_media():
    """With what each side's picture shows (the bytes its own link names), a picture deleted is
    written when the file's and the editor's show the same image, item by item and in a paragraph
    written whole; refused when they differ or one cannot be read (the save's resolver, in
    test_received_save, reads the package)."""
    o = word_part([word_p("Title", "1A000001"), WORD_PICTURE.replace(
        "<w:r><w:t xml:space='preserve'>A picture", "<w:proofErr w:type='spellStart'/><w:r><w:t xml:space='preserve'>"
        "A picture").replace("<wp:inline>", f"<wp:inline xmlns:a='{A_NS}' xmlns:pic='{PIC_NS}'>").replace(
        "</wp:inline>", f"<a:graphic><a:graphicData uri='{PIC_NS}'><pic:pic><pic:blipFill><a:blip xmlns:r='{R_NS}' "
        "r:embed='rId10'/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline>")])

    def rules(media):
        found = DocxRules()
        found.media = lambda side, drawing: media.get(side)
        return found

    def drop(root):
        drawing = first(root, "drawing")
        drawing.getparent().remove(drawing)

    for n0 in (as_word_editor_writes(o), without_proofing(o)):
        out = graft(o, n0, edited(n0, drop), DOCX_MAIN, "docx", "editor", rules=rules({"o": "a", "n0": "a"})).data
        assert b"<w:drawing" not in out
        for media in ({"o": "a", "n0": "b"}, {"o": None, "n0": "a"}, {"o": "a", "n0": None}):
            with pytest.raises(ReceivedFileError, match=r"^b1 \('A picture: '\): the editor changed a drawing, "):
                graft(o, n0, edited(n0, drop), DOCX_MAIN, "docx", "editor", rules=rules(media))
        with pytest.raises(ReceivedFileError, match="the editor changed a drawing, "):
            graft(o, n0, edited(n0, drop), DOCX_MAIN, "docx", "editor", rules=DocxRules())
