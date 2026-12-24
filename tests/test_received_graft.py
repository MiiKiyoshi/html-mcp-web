"""The three-tree graft: an editor's edit is written into a received part at the smallest elements
its output before the edit (n0) and after it (n1) disagree on, every other byte staying as received.

The parts are built in Word's and Hangul's shapes; n0 is the received part as an editor writes it
back (double quotes, new paragraph ids, rhwp's run grouping and dropped attributes), n1 is n0 with
the edit."""
import copy
import re
import time

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.canon import same  # noqa: E402
from html_mcp_web.received.docx_import import W, W14  # noqa: E402
from html_mcp_web.received.graft import Placed, SpliceConflict, graft  # noqa: E402
from html_mcp_web.received.hwpx_import import HP  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.splice import element_spans  # noqa: E402
from tests.received import HANGUL_DECLARATION, HANGUL_NAMESPACES, SECT_PR, WORD_DECLARATION, WORD_NAMESPACES  # noqa: E402

DOCX_MAIN = "word/document.xml"
SECTION = "Contents/section0.xml"
LINESEG = ("<hp:linesegarray><hp:lineseg textpos='0' vertpos='0' vertsize='1000' textheight='1000' "
           "baseline='850' spacing='600' horzpos='0' horzsize='42520' flags='393216'/></hp:linesegarray>")


def single_quoted(xml: str) -> str:
    """Attribute values written with single quotes, as some writers do, so a re-serialisation
    by lxml (double quotes) differs from the received bytes everywhere."""
    return re.sub(r'="([^"]*)"', r"='\1'", xml)


def word_part(paragraphs: list[str]) -> bytes:
    body = "".join(paragraphs) + "<w:sectPr><w:pgSz w:w='11906' w:h='16838'/></w:sectPr>"
    return (WORD_DECLARATION + single_quoted(f'<w:document {WORD_NAMESPACES}><w:body>') + body
            + "</w:body></w:document>").encode()


def word_p(text: str, para_id: str, bold: bool = False) -> str:
    look = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return (f"<w:p w14:paraId='{para_id}' w14:textId='77777777' w:rsidR='00AA0001'>"
            f"<w:r>{look}<w:t xml:space='preserve'>{text}</w:t></w:r></w:p>")


def hangul_part(paragraphs: list[str]) -> bytes:
    return (HANGUL_DECLARATION + f"<hs:sec {HANGUL_NAMESPACES}>" + "".join(paragraphs) + "</hs:sec>").encode()


def hangul_p(id: int, runs: str, lineseg: bool = True) -> str:
    return (f"<hp:p id='{id}' paraPrIDRef='0' styleIDRef='0' pageBreak='0' columnBreak='0' merged='0'>"
            f"{runs}{LINESEG if lineseg else ''}</hp:p>")


def hangul_run(inner: str, char: str = "0") -> str:
    return f"<hp:run charPrIDRef='{char}'>{inner}</hp:run>"


FIELD_BEGIN = ("<hp:ctrl><hp:fieldBegin id='7' type='CLICK_HERE' name='성명' editable='1' dirty='0' zorder='-1' "
               "fieldid='627272811'><hp:parameters cnt='1' name=''><hp:stringParam name='Direction'>이름을 쓰세요"
               "</hp:stringParam></hp:parameters></hp:fieldBegin></hp:ctrl>")
FIELD_END = "<hp:ctrl><hp:fieldEnd beginIDRef='7' fieldid='627272811'/></hp:ctrl>"
FIRST = hangul_p(1, hangul_run(SECT_PR + "<hp:t>공문 제목</hp:t>"))


def hangul_sample() -> bytes:
    return hangul_part([
        FIRST,
        hangul_p(2, hangul_run("<hp:t>본문 첫째 문단입니다. </hp:t>") + hangul_run("<hp:t>굵은</hp:t>", "1")
                 + hangul_run("<hp:t> 글자</hp:t>")),
        hangul_p(3, hangul_run("<hp:t>성명: </hp:t>" + FIELD_BEGIN + "<hp:t>이름을 쓰세요</hp:t>" + FIELD_END
                               + "<hp:t> (인)</hp:t>")),
        hangul_p(4, hangul_run("<hp:t>마지막 문단</hp:t>")),
    ])


def tree(data: bytes):
    return etree.fromstring(data)


def as_bytes(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def as_word_editor_writes(data: bytes, first: int = 0x50000000) -> bytes:
    """*data* as eigenpal writes it back: double quotes, a new w14:paraId on every paragraph."""
    root = tree(data)
    for index, p in enumerate(root.iter(f"{{{W}}}p")):
        p.set(f"{{{W14}}}paraId", f"{first + index:08X}")
    return as_bytes(root)


def as_rhwp_writes(data: bytes, split: bool = True) -> bytes:
    """*data* as rhwp writes it back: double quotes, every hp:p renumbered from 0, line caches
    dropped, fieldBegin@zorder dropped, an empty run written as a run holding an empty hp:t, and
    with *split* every run holding a control split into a run per control and a run per text."""
    root = tree(data)
    for index, p in enumerate(root.iter(f"{{{HP}}}p")):
        p.set("id", str(index))
        for cache in p.findall(f"{{{HP}}}linesegarray"):
            p.remove(cache)
    for begin in root.iter(f"{{{HP}}}fieldBegin"):
        begin.attrib.pop("zorder", None)
    for run in list(root.iter(f"{{{HP}}}run")):
        if not len(run):
            etree.SubElement(run, f"{{{HP}}}t")
        if split and run.find(f"{{{HP}}}ctrl") is not None:
            parent, at = run.getparent(), run.getparent().index(run)
            for offset, item in enumerate(list(run)):
                piece = etree.Element(f"{{{HP}}}run", dict(run.attrib))
                piece.append(item)
                parent.insert(at + 1 + offset, piece)
            parent.remove(run)
    return as_bytes(root)


def as_n1_reads(paragraph):
    """A copy of a written Hangul paragraph without the fieldBegin@zorder rhwp drops, to compare
    with n1."""
    paragraph = copy.deepcopy(paragraph)
    for begin in paragraph.iter(f"{{{HP}}}fieldBegin"):
        begin.attrib.pop("zorder", None)
    return paragraph


def outside(a: bytes, b: bytes, path: tuple[int, ...]) -> tuple[bytes, bytes]:
    """The bytes of *a* and *b* outside the element at *path* in each."""
    span_a, span_b = element_spans(a, {path})[path], element_spans(b, {path})[path]
    return a[:span_a.start] + a[span_a.end:], b[:span_b.start] + b[span_b.end:]


def block_bytes(data: bytes) -> list[bytes]:
    """The bytes of each top-level block of a Hangul section or a Word body."""
    root = tree(data)
    depth = (0,) if root.tag == f"{{{W}}}document" else ()
    body = root[0] if depth else root
    paths = {(*depth, index) for index in range(len(body))}
    spans = element_spans(data, paths)
    return [data[spans[path].start:spans[path].end] for path in sorted(paths)]


def replace_text(data: bytes, old: str, new: str) -> bytes:
    """*data* (an editor's output) with the text *old* of one w:t or hp:t made *new*."""
    root = tree(data)
    found = [t for t in root.iter(f"{{{W}}}t", f"{{{HP}}}t") if t.text == old]
    assert len(found) == 1, (old, len(found))
    found[0].text = new
    return as_bytes(root)


def test_equal_outputs_keep_the_file():
    o = word_part([word_p("Dear reader", "1A000001")])
    n = as_word_editor_writes(o)
    result = graft(o, n, n, DOCX_MAIN, "docx", "editor")
    assert result.data is o
    assert result.placed == []
    assert result.new_refs == {}
    reserialised = as_word_editor_writes(o).replace(b'"', b"'")  # equal canonically, not by bytes
    assert graft(o, n, reserialised, DOCX_MAIN, "docx", "editor").data is o


def test_one_changed_run_moves_only_its_text():
    o = word_part([word_p("Dear reader,", "1A000001"), word_p("The budget is short.", "1A000002"),
                   word_p("Kind regards", "1A000003")])
    n0 = as_word_editor_writes(o)
    n1 = as_word_editor_writes(replace_text(n0, "The budget is short.", "The budget is long."), 0x60000000)
    result = graft(o, n0, n1, DOCX_MAIN, "docx", "editor")
    t = (0, 1, 0, 0)  # w:body, the second w:p, its w:r, its w:t
    before, after = outside(o, result.data, t)
    assert before == after
    assert b"'1A000002'" in result.data and b"50000001" not in result.data and b"60000001" not in result.data
    assert result.placed == [Placed("changed", t, f"{{{W}}}t", "The budget is long.")]
    assert same(tree(result.data), tree(n1), "docx")


def test_a_deleted_lone_space_is_written():
    o = word_part(["<w:p w14:paraId='1A000001'><w:r><w:t>가</w:t></w:r><w:r><w:t xml:space='preserve'> </w:t></w:r>"
                   "<w:r><w:t>나</w:t></w:r></w:p>"])
    n0 = as_word_editor_writes(o)
    n1 = n0.replace(b'<w:t xml:space="preserve"> </w:t>', b"<w:t/>")
    result = graft(o, n0, n1, DOCX_MAIN, "docx", "editor")
    assert [t.text for t in tree(result.data).iter(f"{{{W}}}t")] == ["가", None, "나"]
    assert result.placed == [Placed("changed", (0, 0, 1, 0), f"{{{W}}}t", "")]


def test_added_and_removed_paragraphs():
    texts = ["one", "two", "three", "four", "five"]
    o = word_part([word_p(text, f"1A00000{index}") for index, text in enumerate(texts)])
    n0 = as_word_editor_writes(o)
    edited = tree(n0)
    body = edited[0]
    added = copy.deepcopy(body[0])
    added.set(f"{{{W14}}}paraId", "1A000003")  # an editor's id that the file already uses
    added.find(f".//{{{W}}}t").text = "two and a half"
    body.insert(2, added)
    body.remove(body[4])  # "four"
    n1 = as_bytes(edited)

    result = graft(o, n0, n1, DOCX_MAIN, "docx", "editor")
    out = tree(result.data)
    assert [p.findtext(f".//{{{W}}}t") for p in out[0].iter(f"{{{W}}}p")] == [
        "one", "two", "two and a half", "three", "five"]
    received, written = block_bytes(o), block_bytes(result.data)
    assert [written[0], written[1], written[3], written[4], written[5]] == [
        received[0], received[1], received[2], received[4], received[5]]
    ids = [p.get(f"{{{W14}}}paraId") for p in out[0].iter(f"{{{W}}}p")]
    assert len(set(ids)) == len(ids)
    assert ids[2] not in [p.get(f"{{{W14}}}paraId") for p in tree(o)[0].iter(f"{{{W}}}p")]
    assert int(ids[2], 16) < 0x80000000 and len(ids[2]) == 8
    assert [(placed.kind, placed.path) for placed in result.placed] == [("added", (0, 2)), ("removed", (0, 3))]
    assert same(out, tree(n1), "docx")


def test_attributes_merge_three_ways():
    o = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>성명: </hp:t>" + FIELD_BEGIN + "<hp:t>홍길동</hp:t>"
                                                   + FIELD_END))])
    n0 = as_rhwp_writes(o, split=False)
    n1 = n0.replace(b'dirty="0"', b'dirty="1"')
    result = graft(o, n0, n1, SECTION, "hwpx", "editor")
    begin = tree(result.data).find(f".//{{{HP}}}fieldBegin")
    assert (begin.get("zorder"), begin.get("dirty")) == ("-1", "1")
    assert re.search(rb'<hp:fieldBegin [^>]*dirty="1" zorder="-1"', result.data)
    assert Placed("retagged", (1, 0, 1, 0), f"{{{HP}}}fieldBegin", "") in result.placed
    assert block_bytes(result.data)[0] == block_bytes(o)[0]


def test_a_typed_field_paragraph_keeps_its_ids_and_dropped_attributes():
    o = hangul_sample()
    n0 = as_rhwp_writes(o)
    n1 = replace_text(n0, "이름을 쓰세요", "이름을 쓰세요.")
    n1 = n1.replace(b'<hp:p id="2"', b'<hp:p id="20"')  # renumbered again, as after an insert above
    assert len(tree(n0)[2].findall(f"{{{HP}}}run")) == 5  # rhwp's grouping: the one run split
    result = graft(o, n0, n1, SECTION, "hwpx", "editor")
    received, written = block_bytes(o), block_bytes(result.data)
    assert [written[0], written[1], written[3]] == [received[0], received[1], received[3]]
    paragraph = tree(result.data)[2]
    assert paragraph.get("id") == "3"
    assert paragraph.find(f".//{{{HP}}}fieldBegin").get("zorder") == "-1"
    assert paragraph.find(f"{{{HP}}}linesegarray") is None
    assert len(paragraph.findall(f"{{{HP}}}run")) == 1  # o's run, not rhwp's three
    assert same(as_n1_reads(paragraph), tree(n1)[2], "hwpx")
    assert {(placed.kind, placed.tag) for placed in result.placed} == {
        ("changed", f"{{{HP}}}t"), ("removed", f"{{{HP}}}linesegarray")}


def test_a_word_in_a_new_shape_goes_into_a_run_of_that_shape():
    o = hangul_sample()
    n0 = as_rhwp_writes(o, split=False)
    root = tree(n0)
    run = root[3].find(f"{{{HP}}}run")  # 마지막 문단, made 마지막 **새** 문단
    run.find(f"{{{HP}}}t").text = "마지막 "
    bold = etree.SubElement(root[3], f"{{{HP}}}run", charPrIDRef="1")
    etree.SubElement(bold, f"{{{HP}}}t").text = "새"
    plain = etree.SubElement(root[3], f"{{{HP}}}run", charPrIDRef="0")
    etree.SubElement(plain, f"{{{HP}}}t").text = " 문단"
    # and a bold word before the 누름틀 of the field paragraph, which splits its one run
    field = root[2].find(f"{{{HP}}}run")
    field.find(f"{{{HP}}}t").text = "성명"
    after = etree.Element(f"{{{HP}}}run", charPrIDRef="0")
    for item in list(field)[1:]:
        after.append(item)
    tag = etree.Element(f"{{{HP}}}run", charPrIDRef="1")
    etree.SubElement(tag, f"{{{HP}}}t").text = "(필수): "
    root[2].insert(1, tag)
    root[2].insert(2, after)
    # and a bold "!" after 굵은, an item of its neighbour's look, which joins that run
    etree.SubElement(root[1][1], f"{{{HP}}}t").text = "!"
    n1 = as_bytes(root)

    result = graft(o, n0, n1, SECTION, "hwpx", "editor")
    out = tree(result.data)
    assert same(as_n1_reads(out[2]), tree(n1)[2], "hwpx") and same(out[3], tree(n1)[3], "hwpx")
    assert [run.get("charPrIDRef") for run in out[3].findall(f"{{{HP}}}run")] == ["0", "1", "0"]
    assert [run.get("charPrIDRef") for run in out[2].findall(f"{{{HP}}}run")] == ["0", "1", "0"]
    assert out[2].find(f".//{{{HP}}}fieldBegin").get("zorder") == "-1"
    assert (out[2].get("id"), out[3].get("id")) == ("3", "4")
    assert block_bytes(result.data)[0] == block_bytes(o)[0]
    assert same(out[1], tree(n1)[1], "hwpx") and len(out[1].findall(f"{{{HP}}}run")) == 3
    assert result.new_refs == {"charPrIDRef": {"0", "1"}}


@pytest.mark.parametrize("fmt", ["docx", "hwpx"])
def test_an_undone_edit_writes_the_received_bytes_back(fmt):
    if fmt == "docx":
        received = word_part([word_p("Dear reader,", "1A000001"), word_p("The budget is short.", "1A000002")])
        part, n0 = DOCX_MAIN, as_word_editor_writes(received)
        n1 = replace_text(n0, "The budget is short.", "The budget is very short.")
    else:
        received = hangul_sample()
        part, n0 = SECTION, as_rhwp_writes(received)
        n1 = replace_text(n0, "마지막 문단", "마지막 둘째 문단")
    o1 = graft(received, n0, n1, part, fmt, "editor").data
    assert o1 != received
    undone = tree(n0)  # the editor's output after Ctrl+Z, written again
    n0_reserialised = etree.tostring(undone, encoding="UTF-8", xml_declaration=True)
    assert graft(o1, n1, n0_reserialised, part, fmt, "editor", pristine=received).data == received
    # without the received bytes the undo is still the received text, in the editor's spelling
    assert same(tree(graft(o1, n1, n0_reserialised, part, fmt, "editor").data), tree(received), fmt)


def test_file_mode_refuses_a_place_changed_since():
    texts = ["Dear reader,", "The budget is short.", "Kind regards"]
    before = word_part([word_p(text, f"1A00000{index}") for index, text in enumerate(texts)])  # rev k-1
    batch = replace_text(before, "The budget is short.", "The budget is long.")  # rev k, an agent batch
    same_place = replace_text(batch, "The budget is long.", "The budget is long, and late.")
    with pytest.raises(SpliceConflict, match=r"b1 \('The budget is long, and late.'\): changed since"):
        graft(same_place, batch, before, DOCX_MAIN, "docx", "file")
    assert issubclass(SpliceConflict, ReceivedFileError)

    elsewhere = replace_text(batch, "Kind regards", "Best regards")
    undone = graft(elsewhere, batch, before, DOCX_MAIN, "docx", "file").data
    assert [t.text for t in tree(undone).iter(f"{{{W}}}t")] == ["Dear reader,", "The budget is short.", "Best regards"]
    assert block_bytes(undone)[2] == block_bytes(elsewhere)[2]

    # the same paragraph changed by both refuses, even where the owner changed only its alignment
    two_runs = word_part(["<w:p w14:paraId='1A000001'><w:pPr><w:jc w:val='left'/></w:pPr><w:r><w:t>Total:</w:t>"
                          "</w:r><w:r><w:t xml:space='preserve'> 3</w:t></w:r></w:p>"])
    taken = replace_text(two_runs, " 3", " 4")
    both = taken.replace(b'w:val="left"', b'w:val="center"')
    with pytest.raises(SpliceConflict, match=r"b0 \('Total: 4'\): changed since"):
        graft(both, taken, two_runs, DOCX_MAIN, "docx", "file")

    # a paragraph the owner added since moves nothing: the undo still lands on its paragraph
    root = tree(elsewhere)
    root[0].insert(0, etree.fromstring(f'<w:p xmlns:w="{W}"><w:r><w:t>Re: budget</w:t></w:r></w:p>'))
    grown = as_bytes(root)
    undone = graft(grown, batch, before, DOCX_MAIN, "docx", "file").data
    assert [t.text for t in tree(undone).iter(f"{{{W}}}t")] == [
        "Re: budget", "Dear reader,", "The budget is short.", "Best regards"]


def test_rules_are_asked_before_each_write():
    o = word_part([word_p("Dear reader,", "1A000001"), word_p("The budget is short.", "1A000002")])
    n0 = as_word_editor_writes(o)
    n1 = replace_text(n0, "The budget is short.", "The budget is long.")

    class Asked:
        def __init__(self, answer):
            self.answer, self.asked, self.rewritten = answer, [], []

        def decide(self, o, n0, n1, part):
            self.asked.append((o.tag, n0.tag, n1.tag, part))
            return self.answer

        def rewrite(self, edit, o, n1):
            self.rewritten.append(o.tag)
            o.text = n1.text.upper()
            edit.changed(o)

        def what(self, o, n0, n1):
            return "its text"

    copying = Asked("copy")
    assert graft(o, n0, n1, DOCX_MAIN, "docx", "editor", rules=copying).data == graft(
        o, n0, n1, DOCX_MAIN, "docx", "editor").data
    assert copying.asked == [(f"{{{W}}}t",) * 3 + (DOCX_MAIN,)]
    rewriting = Asked("rewrite")
    assert b"THE BUDGET IS LONG." in graft(o, n0, n1, DOCX_MAIN, "docx", "editor", rules=rewriting).data
    assert rewriting.rewritten == [f"{{{W}}}t"]
    with pytest.raises(ReceivedFileError, match=r"b1 \('The budget is short.'\): the editor changed its text, "):
        graft(o, n0, n1, DOCX_MAIN, "docx", "editor", rules=Asked("refuse"))


def texts_of(data: bytes) -> list[str]:
    return ["".join(t.text or "" for t in p.iter(f"{{{W}}}t")) for p in tree(data)[0] if p.tag == f"{{{W}}}p"]


def test_file_mode_places_an_insert_by_content_not_by_position():
    before = word_part([word_p(text, f"1A00000{index}") for index, text in enumerate("HABCD")])  # rev k-1
    root = tree(before)
    root[0].remove(root[0][2])
    batch = as_bytes(root)  # rev k: an agent batch deleted B
    root = tree(batch)
    root[0].remove(root[0][0])
    root[0].insert(3, etree.fromstring(f'<w:p xmlns:w="{W}"><w:r><w:t>E</w:t></w:r></w:p>'))
    current = as_bytes(root)  # the owner then deleted H and added E: as many paragraphs as rev k
    assert texts_of(current) == ["A", "C", "D", "E"]
    assert texts_of(graft(current, batch, before, DOCX_MAIN, "docx", "file").data) == ["A", "B", "C", "D", "E"]

    # a late save from an editor whose base is rev k, inserting X after A, is rebased onto the file
    root = tree(batch)
    root[0].insert(2, etree.fromstring(f'<w:p xmlns:w="{W}"><w:r><w:t>X</w:t></w:r></w:p>'))
    saved = as_bytes(root)
    assert texts_of(graft(current, batch, saved, DOCX_MAIN, "docx", "file").data) == ["A", "X", "C", "D", "E"]

    # after a paragraph changed since, the unchanged paragraph after the insert gives its place
    root = tree(current)
    root[0][0].find(f".//{{{W}}}t").text = "A edited"
    edited = as_bytes(root)
    assert texts_of(graft(edited, batch, saved, DOCX_MAIN, "docx", "file").data) == ["A edited", "X", "C", "D", "E"]


def paragraph(text: str):
    return etree.fromstring(f'<w:p xmlns:w="{W}"><w:r><w:t>{text}</w:t></w:r></w:p>')


def edited_texts(data: bytes, *changes: tuple[str, str]) -> bytes:
    for old, new in changes:
        data = replace_text(data, old, new)
    return data


def test_file_mode_places_an_insert_beside_whichever_neighbour_is_unchanged():
    # Undo of an agent's deletion after the owner fixed a typo in the paragraph before it.
    before = word_part([word_p(text, f"1A00000{index}") for index, text in enumerate(["Intro, typo", "Body", "End"])])
    root = tree(before)
    root[0].remove(root[0][1])
    batch = as_bytes(root)
    fixed = edited_texts(batch, ("Intro, typo", "Intro, typo fixed"))
    assert texts_of(graft(fixed, batch, before, DOCX_MAIN, "docx", "file").data) == ["Intro, typo fixed", "Body", "End"]

    # A late save that pressed Enter after a paragraph the agent edited meanwhile.
    base = word_part([word_p("Intro", "1A000001"), word_p("Body", "1A000002")])
    agent = edited_texts(base, ("Intro", "Intro by the agent"))
    root = tree(base)
    root[0].insert(1, paragraph("New"))
    late = as_bytes(root)
    assert texts_of(graft(agent, base, late, DOCX_MAIN, "docx", "file").data) == ["Intro by the agent", "New", "Body"]

    # Both neighbours changed since: the place is not known, refused.
    both = edited_texts(agent, ("Body", "Body by the agent"))
    with pytest.raises(SpliceConflict, match="changed since"):
        graft(both, base, late, DOCX_MAIN, "docx", "file")

    # The neighbours disagree: the owner added a paragraph between them since.
    root = tree(base)
    root[0].insert(1, paragraph("Owner's"))
    crowded = as_bytes(root)
    with pytest.raises(SpliceConflict, match="changed since"):
        graft(crowded, base, late, DOCX_MAIN, "docx", "file")


def test_file_mode_places_an_insert_at_the_start_only_before_n0s_first_child():
    base = word_part([word_p(text, f"1A00000{index}") for index, text in enumerate("ABC")])
    root = tree(base)
    root[0].insert(0, paragraph("X"))
    late = as_bytes(root)  # a late save that typed X at the top
    root = tree(base)
    root[0].insert(0, paragraph("Y"))
    topped = as_bytes(root)  # the agent added Y at the top meanwhile
    assert texts_of(graft(topped, base, late, DOCX_MAIN, "docx", "file").data) == ["Y", "X", "A", "B", "C"]
    first_edited = edited_texts(base, ("A", "A by the agent"))
    with pytest.raises(SpliceConflict, match="changed since"):
        graft(first_edited, base, late, DOCX_MAIN, "docx", "file")


def test_editor_mode_inserts_after_the_last_child_the_file_has():
    o = word_part([word_p("A", "1A000001"), word_p("B", "1A000002")])
    root = tree(as_word_editor_writes(o))
    root[0].insert(1, etree.fromstring(f'<w:bookmarkEnd xmlns:w="{W}" w:id="0"/>'))  # an editor's own
    n0 = as_bytes(root)
    root[0].insert(2, paragraph("X"))
    n1 = as_bytes(root)
    out = graft(o, n0, n1, DOCX_MAIN, "docx", "editor").data
    assert texts_of(out) == ["A", "X", "B"] and b"bookmarkEnd" not in out

    o = hangul_part([FIRST, hangul_p(2, hangul_table([["서울", "1"], ["대전", "2"]]))])
    root = tree(as_rhwp_writes(o))
    table = root[1].find(f".//{{{HP}}}tbl")
    table.insert(1, etree.Element(f"{{{HP}}}inMargin", left="510", right="510", top="141", bottom="141"))
    n0 = as_bytes(root)
    row = copy.deepcopy(table.find(f"{{{HP}}}tr"))
    for t in row.iter(f"{{{HP}}}t"):
        t.text = "새 줄"
    table.insert(2, row)
    table.set("rowCnt", "3")
    n1 = as_bytes(root)
    out = tree(graft(o, n0, n1, SECTION, "hwpx", "editor").data).find(f".//{{{HP}}}tbl")
    assert [etree.QName(kid).localname for kid in out] == ["sz", "tr", "tr", "tr"]
    assert [t.text for t in out.iter(f"{{{HP}}}t")] == ["새 줄", "새 줄", "서울", "1", "대전", "2"]


@pytest.mark.parametrize("count", [400, 600, 2_000])
@pytest.mark.parametrize("mode", ["editor", "file"])
def test_far_apart_edits_write_only_themselves_in_a_long_part(count, mode):
    o = word_part([f"<w:p><w:r><w:t>문단 {index}</w:t></w:r></w:p>" for index in range(count)])
    n0 = as_word_editor_writes(o) if mode == "editor" else o
    root = tree(n0)
    root[0].insert(10, paragraph("새 문단"))
    root[0][count - 4].find(f".//{{{W}}}t").text += " 고침"
    n1 = as_bytes(root)
    result = graft(o, n0, n1, DOCX_MAIN, "docx", mode)
    assert [placed.kind for placed in result.placed] == ["added", "changed"]
    assert same(tree(result.data), tree(n1), "docx")


def test_file_mode_refuses_to_take_back_what_changed_since():
    before = word_part([word_p("A", "1A000001"), word_p("B", "1A000002")])
    root = tree(before)
    root[0].insert(1, etree.fromstring(f'<w:p xmlns:w="{W}"><w:r><w:t>X</w:t></w:r></w:p>'))
    batch = as_bytes(root)  # the agent added X
    edited = replace_text(batch, "X", "X edited by the owner")
    with pytest.raises(SpliceConflict, match=r"b1 \('X edited by the owner'\): changed since"):
        graft(edited, batch, before, DOCX_MAIN, "docx", "file")

    table = ("<w:tbl><w:tblPr><w:jc w:val='left'/></w:tblPr><w:tblGrid><w:gridCol w:w='4000'/></w:tblGrid>"
             "<w:tr><w:tc><w:p><w:r><w:t>cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl>")
    before = word_part([word_p("A", "1A000001"), table])
    batch = before.replace(b"w:val='left'", b"w:val='center'")
    moved = batch.replace(b"w:val='center'", b"w:val='right'")
    with pytest.raises(SpliceConflict, match=r"t1 \('cell'\): changed since"):
        graft(moved, batch, before, DOCX_MAIN, "docx", "file")


def hangul_table(cells: list[list[str]]) -> str:
    rows = "".join(
        "<hp:tr>" + "".join(
            f"<hp:tc name='' header='0' borderFillIDRef='1'><hp:subList id='' textDirection='HORIZONTAL'>"
            f"{hangul_p(100 + 10 * row + col, hangul_run(f'<hp:t>{text}</hp:t>'))}</hp:subList>"
            f"<hp:cellAddr colAddr='{col}' rowAddr='{row}'/></hp:tc>" for col, text in enumerate(line)) + "</hp:tr>"
        for row, line in enumerate(cells))
    return hangul_run(f"<hp:tbl id='1' rowCnt='{len(cells)}' colCnt='{len(cells[0])}'>"
                      f"<hp:sz width='42520' height='2000'/>{rows}</hp:tbl>")


@pytest.mark.parametrize("fmt", ["docx", "hwpx"])
def test_file_mode_takes_back_one_table_cell_beside_another_changed_since(fmt):
    cells = [["서울", "1"], ["대전", "2"]]
    if fmt == "docx":
        rows = "".join("<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>" for text in line)
                       + "</w:tr>" for line in cells)
        before = word_part([word_p("표", "1A000001"), f"<w:tbl><w:tblGrid/>{rows}</w:tbl>"])
        part = DOCX_MAIN
    else:
        before = hangul_part([FIRST, hangul_p(2, hangul_table(cells))])
        part = SECTION
    batch = replace_text(before, "서울", "부산")  # the agent changed the first cell
    current = replace_text(batch, "2", "3")  # then the owner changed another cell of the table
    undone = graft(current, batch, before, part, fmt, "file").data
    cell_texts = [t.text for t in tree(undone).iter(f"{{{W}}}t", f"{{{HP}}}t")]
    assert [text for text in cell_texts if text in ("서울", "부산", "1", "대전", "2", "3")] == ["서울", "1", "대전", "3"]
    if fmt == "hwpx":
        holder = tree(undone)[1]
        cells_p = list(holder.iter(f"{{{HP}}}p"))[1:]
        caches = [p.find(f"{{{HP}}}linesegarray") is not None for p in [holder, *cells_p]]
        assert caches == [False, False, True, True, True]  # the cell taken back and its table's paragraph
        assert block_bytes(undone)[0] == block_bytes(current)[0]


def test_new_refs_hold_what_an_item_in_a_new_run_refers_to():
    note = ("<hp:ctrl><hp:footNote number='1' instId='1'><hp:subList id='' textDirection='HORIZONTAL'>"
            "<hp:p id='90' paraPrIDRef='12' styleIDRef='0'><hp:run charPrIDRef='13'><hp:t>주석</hp:t></hp:run>"
            "</hp:p></hp:subList></hp:footNote></hp:ctrl>")
    o = hangul_part([FIRST, hangul_p(2, hangul_run("<hp:t>본문</hp:t>"))])
    n0 = as_rhwp_writes(o)
    n1 = n0.replace(b"<hp:t>\xeb\xb3\xb8\xeb\xac\xb8</hp:t></hp:run>",
                    b"<hp:t>\xeb\xb3\xb8\xeb\xac\xb8</hp:t></hp:run>"
                    + hangul_run(note, "7").replace("'", '"').encode())
    assert n1 != n0
    refs = graft(o, n0, n1, SECTION, "hwpx", "editor").new_refs
    assert refs == {"charPrIDRef": {"7", "13"}, "paraPrIDRef": {"12"}}

    o = word_part([word_p("Dear reader", "1A000001")])
    n0 = as_word_editor_writes(o)
    n1 = n0.replace(b"</w:r></w:p>", b'</w:r><w:r><w:rPr><w:i/></w:rPr><w:object><o:OLEObject r:id="rId9"/>'
                                     b"</w:object></w:r></w:p>")
    assert n1 != n0
    refs = graft(o, n0, n1, DOCX_MAIN, "docx", "editor").new_refs
    assert refs == {"r:id": {"rId9"}}


@pytest.mark.parametrize("empty_half", [False, True])
def test_aligning_ten_thousand_paragraphs_is_linear(empty_half):
    """Every paragraph with text edited (a select all and format), with or without identical empty
    paragraphs between them, which make difflib's cost grow with the product of the lengths."""
    count = 10_000
    texts = ["" if empty_half and index % 2 else f"문단 {index}" for index in range(count)]
    o = word_part([f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in texts])
    n0 = as_word_editor_writes(o)
    root = tree(n0)
    edited = [t for t in root[0].iter(f"{{{W}}}t") if t.text]
    for t in edited:
        t.text += "."
    n1 = as_bytes(root)
    started = time.process_time()
    result = graft(o, n0, n1, DOCX_MAIN, "docx", "editor")
    took = time.process_time() - started
    assert len(result.placed) == len(edited)
    # About 2.4 s here with every paragraph written (1.2 s with one), linear in the part, and up to 8 s
    # on GitHub's machines; the quadratic alignment took 18 s here.
    assert took < 12.0, f"{took:.1f} s"


def test_a_part_past_the_graft_limit_is_refused(monkeypatch):
    from html_mcp_web.received import graft as module

    o = word_part([word_p("Dear reader", "1A000001"), word_p("Kind regards", "1A000002")])
    n0 = as_word_editor_writes(o)
    n1 = replace_text(n0, "Dear reader", "Dear readers")
    monkeypatch.setattr(module, "MAX_GRAFT_TAGS", o.count(b"<") - 1)
    with pytest.raises(ReceivedFileError, match="too large"):
        graft(o, n0, n1, DOCX_MAIN, "docx", "editor")


def test_a_paragraph_moved_in_a_long_part_is_removed_and_added_alone():
    count = 600  # past the size difflib is given, so the unique paragraphs anchor the alignment
    o = word_part([f"<w:p><w:r><w:t>문단 {index}</w:t></w:r></w:p>" for index in range(count)])
    n0 = as_word_editor_writes(o)
    root = tree(n0)
    root[0].insert(count - 2, root[0][5])  # paragraph 5 moved to the end, before the last
    n1 = as_bytes(root)
    result = graft(o, n0, n1, DOCX_MAIN, "docx", "editor")
    assert sorted(placed.kind for placed in result.placed) == ["added", "removed"]
    assert same(tree(result.data), tree(n1), "docx")


def test_a_mark_put_back_between_two_texts_of_one_run_splits_the_run():
    """A comment's end between words the editor had joined into one run goes between them."""
    run = "<w:r><w:t xml:space='preserve'>one </w:t></w:r>"
    n0 = word_part([f"<w:p w14:paraId='1A000001'>{run}<w:r><w:t>three</w:t></w:r></w:p>"])
    n1 = word_part([f"<w:p w14:paraId='1A000001'>{run}<w:bookmarkStart w:id='1' w:name='b'/>"
                    "<w:r><w:t xml:space='preserve'>two </w:t></w:r><w:bookmarkEnd w:id='1'/><w:r><w:t>three</w:t></w:r></w:p>"])
    out = etree.fromstring(graft(n0, n0, n1, "word/document.xml", "docx", "file").data)
    kinds = [etree.QName(node).localname if node.tag != f"{{{W}}}t" else node.text for node in out.iter(
        f"{{{W}}}t", f"{{{W}}}bookmarkStart", f"{{{W}}}bookmarkEnd")]
    assert kinds == ["one ", "bookmarkStart", "two ", "bookmarkEnd", "three"]


# Property lists both sides added to


def held_by(holder: str, inner: str) -> bytes:
    """A Word part with *inner* in its one w:*holder*, inside what holds that."""
    paragraph = "<w:p><w:r><w:t>words</w:t></w:r></w:p>"
    lists = {name: f"<w:{name}>{inner if name == holder else ''}</w:{name}>" if name in (holder, "tblPr") else ""
             for name in ("tblPr", "trPr", "tcPr", "sdtPr", "sectPr")}
    return word_part([f'<w:tbl>{lists["tblPr"]}<w:tblGrid/><w:tr>{lists["trPr"]}<w:tc>{lists["tcPr"]}{paragraph}</w:tc>'
                      f'</w:tr></w:tbl><w:sdt>{lists["sdtPr"]}<w:sdtContent>{paragraph}</w:sdtContent></w:sdt>'
                      f'{lists["sectPr"]}'])


SHADED = '<w:shd w:val="clear" w:fill="%s"/>'
TRACKED = '<w:%s w:id="7" w:author="Kim" w:date="2026-12-24T09:00:00Z"/>'


@pytest.mark.parametrize("holder, before, theirs, ours, written", [
    ("sdtPr", '<w:id w:val="5"/>%s', '<w:lock w:val="sdtLocked"/>', "<w:showingPlcHdr/>", "id lock showingPlcHdr"),
    ("sdtPr", '<w:id w:val="5"/>%s', "<w:showingPlcHdr/>", '<w:lock w:val="sdtLocked"/>', "id lock showingPlcHdr"),
    ("sdtPr", '%s<w:id w:val="5"/>', '<w:rPr><w:sz w:val="20"/></w:rPr>',
     '<w:rPr><w:b/><w:u w:val="single"/></w:rPr>', "rPr id b sz u"),
    ("sdtPr", '%s<w:id w:val="5"/>', "<w:rPr><w:b/></w:rPr>", "<w:rPr><w:b/></w:rPr>", "rPr id b"),
    ("sdtPr", '%s<w:id w:val="5"/>', '<w:rPr><w:b w:val="0"/></w:rPr>', "<w:rPr><w:b/></w:rPr>", None),
    ("sdtPr", '%s<w:id w:val="5"/>', "<w:rPr><w:i/></w:rPr>", "<w:rPr/>", "rPr id i"),
    ("trPr", "<w:cantSplit/>%s", TRACKED % "del", TRACKED % "ins", "cantSplit ins del"),
    ("trPr", "<w:cantSplit/>%s", TRACKED % "ins", TRACKED % "del", "cantSplit ins del"),
    ("tcPr", '<w:tcW w:w="5" w:type="dxa"/>%s', SHADED % "FF0000", SHADED % "0000FF", None),
    ("tcPr", '<w:tcW w:w="5" w:type="dxa"/>%s', SHADED % "FF0000", '<w:vAlign w:val="top"/>', None),
    ("tblPr", '<w:tblW w:w="0" w:type="auto"/>%s', SHADED % "FF0000", SHADED % "0000FF", None),
    ("sectPr", '<w:pgSz w:w="1" w:h="2"/>%s', '<w:cols w:num="2"/>', '<w:cols w:num="3"/>', None),
])
def test_a_property_both_sides_gave_is_written_once_and_in_order(holder, before, theirs, ours, written):
    """Catches: two of one property, or one before another that the schema has after it, which Word
    offers to repair; one side's value put over the other's."""
    o, n0, n1 = (held_by(holder, before % added) for added in (theirs, "", ours))
    if written is None:
        with pytest.raises(SpliceConflict, match="changed since"):
            graft(o, n0, n1, "word/document.xml", "docx", "file")
        return
    out = tree(graft(o, n0, n1, "word/document.xml", "docx", "file").data)
    found = next(out.iter(f"{{{W}}}{holder}"))
    names = [etree.QName(node).localname for node in [*found, *(kid for node in found for kid in node)]]
    assert names == written.split()


@pytest.mark.parametrize("holder", ["trPr", "tcPr", "sdtPr"])
def test_a_property_list_both_sides_made_is_one(holder):
    def part(inner):
        return held_by(holder, inner) if inner else held_by("none", "")

    look = "<w:rPr>%s</w:rPr>" if holder == "sdtPr" else "%s"
    out = graft(part(look % "<w:hidden/>"), part(""), part(look % "<w:hidden/>"), "word/document.xml", "docx", "file")
    assert len(list(tree(out.data).iter(f"{{{W}}}{holder}"))) == 1


@pytest.mark.parametrize("holder", ["trPr", "tcPr"])
def test_an_undo_to_an_empty_property_list_gives_its_bytes_back(holder):
    after = held_by(holder, "<w:hidden/>")
    before = after.replace(f"<w:{holder}><w:hidden/></w:{holder}>".encode(), f"<w:{holder}/>".encode())
    assert graft(after, after, before, "word/document.xml", "docx", "file").data == before


def test_a_hangul_cell_gets_no_second_margin():
    def cell(margin: str) -> bytes:
        return hangul_part([hangul_p(1, hangul_run(
            '<hp:tbl rowCnt="1" colCnt="1"><hp:tr><hp:tc><hp:subList>' + hangul_p(2, hangul_run("<hp:t>cell</hp:t>"))
            + f'</hp:subList><hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSz width="9" height="9"/>{margin}'
            "</hp:tc></hp:tr></hp:tbl>"))])

    wide, narrow = '<hp:cellMargin left="9"/>', '<hp:cellMargin left="1"/>'
    with pytest.raises(SpliceConflict, match="changed since"):
        graft(cell(wide), cell(""), cell(narrow), "Contents/section0.xml", "hwpx", "file")
    out = graft(cell(wide), cell(""), cell(wide), "Contents/section0.xml", "hwpx", "file")
    assert out.data.count(b"<hp:cellMargin") == 1
