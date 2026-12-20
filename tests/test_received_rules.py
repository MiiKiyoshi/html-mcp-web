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
                                                r"changed hp:cellSpan, "):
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
    with pytest.raises(ReceivedFileError, match=r"b0 \('Title'\): the editor changed w:bookmarkStart, "):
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
    with pytest.raises(ReceivedFileError, match="the editor changed w:listItem"):
        docx(o, lambda root: first(root, "listItem").set(f"{{{W}}}value", "z"))


def test_a_new_paragraph_with_a_drawing_or_a_control_is_refused():
    o = word_part([word_p("Title", "1A000001")])

    def add(xml: str):
        def change(root):
            body = root[0]
            body.insert(1, etree.fromstring(f"<w:p xmlns:w='{W}' xmlns:wp='{WP}'>{xml}</w:p>"))
        return change

    assert b"New text" in docx(o, add("<w:r><w:t>New text</w:t></w:r>"))
    with pytest.raises(ReceivedFileError, match="the editor changed a drawing"):
        docx(o, add("<w:r><w:drawing><wp:inline/></w:drawing></w:r>"))
    hangul = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>본문</hp:t>"))])
    with pytest.raises(ReceivedFileError, match=r"b1 \('본문'\): the editor changed hp:ctrl, "):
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


def test_a_copy_carries_no_note_comment_tracked_change_or_field_the_editor_made():
    o = word_part([word_p("Title", "1A000001"), PICTURE])

    def new_paragraph(xml: str):
        def change(root):
            root[0].insert(1, etree.fromstring(f"<w:p xmlns:w='{W}' xmlns:r='{R_NS}'>{xml}</w:p>"))
        return change

    for xml, what in (("<w:r><w:footnoteReference w:id='99'/></w:r>", "a note reference"),
                      ("<w:r><w:commentReference w:id='7'/></w:r>", "a comment"),
                      ("<w:ins w:id='5' w:author='x'><w:r><w:t>new</w:t></w:r></w:ins>", "a tracked change"),
                      ("<w:fldSimple w:instr='INCLUDETEXT \"http://x\"'><w:r><w:t>x</w:t></w:r></w:fldSimple>",
                       "a field"),
                      ("<w:subDoc r:id='rId9'/>", "a subdocument")):
        with pytest.raises(ReceivedFileError, match=f"the editor changed {what}, "):
            docx(o, new_paragraph(xml))
    assert b"plain new" in docx(o, new_paragraph("<w:r><w:t>plain new</w:t></w:r>"))

    # Written whole (the editor dropped the paragraph's proofing marks): a tracked change or a
    # drawing it gains is refused; one it had is copied with the typed text.
    n0 = without_proofing(o)
    with pytest.raises(ReceivedFileError, match=r"b1 \('A picture: '\): the editor changed a tracked change, "):
        docx(o, lambda root: list(root.iter(f"{{{W}}}p"))[1].append(etree.fromstring(
            f"<w:del xmlns:w='{W}' w:id='6' w:author='x'><w:r><w:delText>gone</w:delText></w:r></w:del>")), n0)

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

    with pytest.raises(ReceivedFileError, match="the editor changed a footnote, "):
        hwpx(hangul, new_note)
    with pytest.raises(ReceivedFileError, match="the editor changed a check box, "):
        box = hangul_part([FIRST, hangul_p(2, hangul_run(CHECK_BTN))])
        hwpx(box, lambda root: first(root, "checkBtn", HP).attrib.pop("value"))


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
                      ("<w:del w:id='8' w:author='x'><w:r><w:delText>gone</w:delText></w:r></w:del>",
                       "a tracked change"),
                      ("<w:commentRangeStart w:id='4'/>", "a comment"),
                      (INCLUDE_PICTURE, "a field")):
        with pytest.raises(ReceivedFileError, match=rf"b1 \('Review: inserted by Kim'\): the editor changed {what}, "):
            docx(o, into_kim(xml), whole)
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
    with pytest.raises(ReceivedFileError, match="the editor changed a field, "):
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

    with pytest.raises(ReceivedFileError, match="the editor changed a memo, "):
        hwpx(hangul, new_memo)
