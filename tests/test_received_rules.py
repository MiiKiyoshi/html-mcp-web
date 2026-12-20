"""The edit classes: what an editor's change may write into a received part (copied from n1,
rewritten in the file's own form, or refused naming the block and what changed).

The parts are built in Word's and Hangul's shapes; n0 is the part as eigenpal or rhwp writes it
back, n1 is n0 with the edit as that editor writes it (seen in their real exports)."""
import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.docx_import import W, W14  # noqa: E402
from html_mcp_web.received.graft import graft  # noqa: E402
from html_mcp_web.received.hwpx_import import HP  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.rules import DocxRules, HwpxRules  # noqa: E402
from tests.test_received_graft import (  # noqa: E402
    DOCX_MAIN, FIRST, SECTION, as_bytes, as_rhwp_writes, as_word_editor_writes, block_bytes, hangul_p, hangul_part,
    hangul_run, tree, word_p, word_part)

WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"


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
    """A Hangul table of *rows*, each cell its text or (text, columns it spans)."""
    lines = []
    for row, line in enumerate(rows):
        cells, col = [], 0
        for cell in line:
            text, span = cell if isinstance(cell, tuple) else (cell, 1)
            cells.append(
                f"<hp:tc name='' header='0' borderFillIDRef='1'><hp:subList id='' textDirection='HORIZONTAL'>"
                f"{hangul_p(100 + 10 * row + col, hangul_run(f'<hp:t>{text}</hp:t>'))}</hp:subList>"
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
