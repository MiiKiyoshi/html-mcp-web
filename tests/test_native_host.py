"""The editors' headless hosts in Node: a received file read as numbered blocks, edited by batches
of operations, all or nothing, exported before and after for the splice, and a quote located; and
the runner that starts one host at a time and stops one that runs too long.

Each edit is spliced into the received file as a save of the agent's would be, then read back
through the host, and measured as the spike measured: the parts that changed, the changed lines
and the top-level blocks that differ (tests/received.py's zip_report and changed_blocks)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.native.host import HostFailed, HostRefused, HostRunner, host_ref  # noqa: E402
from html_mcp_web.received.canon import canonical  # noqa: E402
from html_mcp_web.received.docx_import import W  # noqa: E402
from html_mcp_web.received.save import Rewrite, splice_package  # noqa: E402
from tests.native import BUNDLE, NODE, needs_editors  # noqa: E402
from tests.received import (  # noqa: E402
    _sample_p, _sample_run, changed_blocks, entries, hangul_hwpx, hangul_sample, hard_docx, hard_hwpx, word_docx,
    word_sample, zip_report)

MAIN = {"hwpx": "Contents/section0.xml", "docx": "word/document.xml"}
SAMPLE = {"hwpx": hangul_sample, "docx": word_sample}


@pytest.fixture
def runner() -> HostRunner:
    return HostRunner(NODE, BUNDLE)


def received(tmp_path: Path, data: bytes, fmt: str) -> Path:
    path = tmp_path / f"received.{fmt}"
    path.write_bytes(data)
    return path


async def edited(runner: HostRunner, tmp_path: Path, data: bytes, fmt: str, ops: list[dict]) -> tuple[dict, bytes]:
    """The host's answer to *ops* on *data*, and *data* with the edit spliced in as an agent batch is."""
    answer = await runner.edit(received(tmp_path, data, fmt), fmt, ops, tmp_path)
    spliced = splice_package(data, answer["n0"].read_bytes(), answer["n1"].read_bytes(), mode="editor",
                             rewrites=[Rewrite(**rewrite) for rewrite in answer["rewrites"]])
    return answer, spliced.data


async def text_of(runner: HostRunner, tmp_path: Path, data: bytes, fmt: str, **asked) -> str:
    path = tmp_path / f"read.{fmt}"
    path.write_bytes(data)
    return (await runner.read(path, fmt, asked.get("find"), asked.get("blocks")))["text"]


@needs_editors
async def test_read_lists_blocks_with_refs(runner, tmp_path):
    hangul = await runner.read(received(tmp_path, hangul_sample(), "hwpx"), "hwpx", None, None)
    lines = hangul["text"].splitlines()
    assert hangul["refs"] == 9
    for line in ("h0.p0 ¶ 머리말 글", "b0 ¶ [바탕글] 공문 제목", "b1 ¶ [바탕글] 본문 첫째 문단입니다. **굵은** 글자가 섞여 있습니다.",
                 "b2 ¶ [바탕글] 둘째 문단: 예산 검토", "b3 ¶ [바탕글] 성명: {field 성명: } (인)",
                 "b4 ¶ [바탕글] {checkbox 동의: off} 동의합니다", "t5 table 3x3", "t5.r0.c0.p0 ¶ 이름",
                 "t5.r1.c0.p0 ¶ 가로로 합친 칸", "t5.r1.c2.p0 ¶ 41", "t5.r2.c1.p0 ¶ 서울", "b6 ¶ [바탕글] 그림: {picture}",
                 "b7 ¶ [바탕글] 각주가 있는 문단{footnote}", "b8 ¶ [바탕글] 마지막 문단입니다.", "f0.p0 ¶ 꼬리말 글"):
        assert line in lines, line
    assert lines.index("t5 table 3x3") < lines.index("t5.r0.c0.p0 ¶ 이름") < lines.index("b6 ¶ [바탕글] 그림: {picture}")
    found = await runner.read(received(tmp_path, hangul_sample(), "hwpx"), "hwpx", "서울", None)
    assert found["text"].splitlines() == ["t5.r2.c1.p0 ¶ 서울"]
    ranged = await runner.read(received(tmp_path, hangul_sample(), "hwpx"), "hwpx", None, "2-3")
    assert [line.split(" ")[0] for line in ranged["text"].splitlines()] == ["b2", "b3"]
    assert (await runner.read(received(tmp_path, hangul_sample(), "hwpx"), "hwpx", "없는 말", None))["text"] == ""

    word = (await runner.read(received(tmp_path, word_sample(), "docx"), "docx", None, None))
    lines = word["text"].splitlines()
    assert word["refs"] == 14
    for line in ("h0.p0 ¶ Letterhead text", "b0 ¶ [Normal] Quarterly letter",
                 "b1 ¶ [Normal] Dear reader, this paragraph has a **bold** word and a plain ending.",
                 "b3 ¶ [List Paragraph] First numbered item", "t11 table 3x2", "t11.r1.c1.p0 ¶ D",
                 "b12 ¶ [Normal] A picture: {picture}", "b13 ¶ [Normal] Closing paragraph of the letter.",
                 "f0.p0 ¶ Footer note"):
        assert line in lines, line
    controls = next(line for line in lines if line.startswith("b8 "))
    for piece in ("{field 성명: 홍길동}", "{field 반: 나}", "{checkbox 동의: off}", "{field 이름: }"):
        assert piece in controls, controls
    fields = next(line for line in lines if line.startswith("b9 "))
    assert fields == "b9 ¶ [Normal] {field Year: 2026} {checkbox Check: off}{field Pick: 가} kept", fields
    assert (await runner.read(received(tmp_path, word_sample(), "docx"), "docx", "D", None))["text"].splitlines() == [
        "b1 ¶ [Normal] Dear reader, this paragraph has a **bold** word and a plain ending.", "t11.r1.c1.p0 ¶ D"]


# Each operation, the top-level block it changes in the received file, and a line the file reads
# with after the splice. A docx check box is a content control (동의) or a legacy field (Check).
OPERATIONS = [
    ("hwpx", {"op": "replace_text", "block": "b2", "find": "검토", "with": "재검토"}, 2, "b2 ¶ [바탕글] 둘째 문단: 예산 재검토"),
    ("hwpx", {"op": "set_text", "block": "b8", "text": "끝 문단."}, 8, "b8 ¶ [바탕글] 끝 문단."),
    ("hwpx", {"op": "insert_paragraph", "after": "b1", "text": "새 문단"}, 2, "b2 ¶ [바탕글] 새 문단"),
    ("hwpx", {"op": "delete_block", "block": "b8"}, 8, None),
    ("hwpx", {"op": "set_cell", "cell": "t5.r2.c1", "text": "부산"}, 5, "t5.r2.c1.p0 ¶ 부산"),
    ("hwpx", {"op": "insert_row", "table": "t5", "after": 2, "cells": ["가", "나", "다"]}, 5, "t5.r3.c1.p0 ¶ 나"),
    ("hwpx", {"op": "delete_row", "table": "t5", "row": 2}, 5, "t5 table 2x3"),
    ("hwpx", {"op": "set_field", "name": "성명", "value": "홍길동"}, 3, "b3 ¶ [바탕글] 성명: {field 성명: 홍길동} (인)"),
    ("hwpx", {"op": "set_checkbox", "name": "동의", "checked": True}, 4, "b4 ¶ [바탕글] {checkbox 동의: on} 동의합니다"),
    ("hwpx", {"op": "format", "block": "b8", "find": "마지막", "bold": True}, 8, "b8 ¶ [바탕글] **마지막** 문단입니다."),
    ("docx", {"op": "replace_text", "block": "b1", "find": "plain", "with": "changed"}, 1,
     "b1 ¶ [Normal] Dear reader, this paragraph has a **bold** word and a changed ending."),
    ("docx", {"op": "set_text", "block": "b13", "text": "The end."}, 13, "b13 ¶ [Normal] The end."),
    ("docx", {"op": "insert_paragraph", "after": "b1", "text": "New paragraph."}, 2, "b2 ¶ [Normal] New paragraph."),
    ("docx", {"op": "delete_block", "block": "b13"}, 13, None),
    ("docx", {"op": "set_cell", "cell": "t11.r1.c1", "text": "D edited"}, 11, "t11.r1.c1.p0 ¶ D edited"),
    ("docx", {"op": "insert_row", "table": "t11", "after": 0, "cells": ["X", "Y"]}, 11, "t11.r1.c1.p0 ¶ Y"),
    ("docx", {"op": "delete_row", "table": "t11", "row": 0}, 11, "t11 table 2x2"),
    ("docx", {"op": "set_field", "name": "성명", "value": "이영희"}, 8, "{field 성명: 이영희}"),
    ("docx", {"op": "set_field", "name": "Year", "value": "2027"}, 9, "{field Year: 2027}"),
    ("docx", {"op": "set_field", "name": "반", "value": "다"}, 8, "{field 반: 다}"),
    ("docx", {"op": "set_checkbox", "name": "동의", "checked": True}, 8, "{checkbox 동의: on}"),
    ("docx", {"op": "set_checkbox", "name": "Check", "checked": True}, 9, "{checkbox Check: on}"),
    ("docx", {"op": "format", "block": "b13", "find": "Closing", "bold": True}, 13,
     "b13 ¶ [Normal] **Closing** paragraph of the letter."),
]


@needs_editors
@pytest.mark.parametrize("fmt, op, block, reads", OPERATIONS,
                         ids=[f"{fmt}-{op['op']}-{op.get('name', '')}-{op.get('value', '')}" for fmt, op, _, _ in OPERATIONS])
async def test_each_operation_changes_only_its_block(runner, tmp_path, fmt, op, block, reads):
    o = SAMPLE[fmt]()
    before = await text_of(runner, tmp_path, o, fmt)
    answer, out = await edited(runner, tmp_path, o, fmt, [op])
    assert answer["applied"] == 1
    report = zip_report(o, out)
    looks = {"hwpx": {"Contents/header.xml"}, "docx": set()}[fmt] if op["op"] == "format" else set()
    assert MAIN[fmt] in report["changed"] and set(report["changed"]) <= {MAIN[fmt]} | looks, report
    assert not report["added"] and not report["removed"]
    assert changed_blocks(o, out, MAIN[fmt], fmt) == [block]
    after = await text_of(runner, tmp_path, out, fmt)
    assert after != before
    if reads is None:
        assert len(after.splitlines()) < len(before.splitlines())
    else:
        assert any(reads in line for line in after.splitlines()), after


@needs_editors
@pytest.mark.parametrize("fmt", ["hwpx", "docx"])
async def test_a_batch_is_all_or_nothing(runner, tmp_path, fmt):
    first = {"hwpx": {"op": "replace_text", "block": "b2", "find": "검토", "with": "재검토"},
             "docx": {"op": "replace_text", "block": "b1", "find": "plain", "with": "changed"}}[fmt]
    second = {"op": "set_text", "block": {"hwpx": "b8", "docx": "b13"}[fmt], "text": "다른 글"}
    with pytest.raises(HostRefused, match=r"^op 3 \(replace_text b999\): there is no block b999"):
        await runner.edit(received(tmp_path, SAMPLE[fmt](), fmt), fmt,
                          [first, second, {"op": "replace_text", "block": "b999", "find": "a", "with": "b"}], tmp_path)
    assert not (tmp_path / f"n1.{fmt}").exists() and not (tmp_path / f"n0.{fmt}").exists()
    path = received(tmp_path, SAMPLE[fmt](), fmt)
    for ops, message in (
            ([{"op": "replace_text", "block": "b2", "find": "없는 말", "with": "x"}],
             r"op 1 \(replace_text b2\): '없는 말' is not in the block"),
            ([first, {"op": "shout", "block": "b1"}], r"op 2: there is no operation 'shout'"),
            ([{**first, "colour": "red"}], r"op 1 \(replace_text b\d\): it takes no 'colour'"),
            ([{"op": "set_text", "block": "b2"}], r"op 1 \(set_text b2\): it needs 'text'"),
            ([{"op": "set_text", "block": "b2", "text": "two\nlines"}], r"op 1 \(set_text b2\): 'text' holds a line break"),
            ([first] * 201, r"a batch holds at most 200 operations, not 201"),
            ([{"op": "set_field", "name": "없는 칸", "value": "x"}], r"op 1 \(set_field 없는 칸\): there is no field '없는 칸'")):
        with pytest.raises(HostRefused, match=message):
            await runner.edit(path, fmt, ops, tmp_path)
        assert not (tmp_path / f"n1.{fmt}").exists()


@needs_editors
async def test_an_operation_does_not_cut_through_a_field_or_the_section_settings(runner, tmp_path):
    path = received(tmp_path, hangul_sample(), "hwpx")
    for op, message in (
            ({"op": "replace_text", "block": "b3", "find": ": 이름", "with": "X"}, r"op 1 \(replace_text b3\): .*field 성명"),
            ({"op": "set_text", "block": "b3", "text": "X"}, r"op 1 \(set_text b3\): .*field 성명"),
            ({"op": "delete_block", "block": "b0"}, r"op 1 \(delete_block b0\): .*section"),
            ({"op": "set_text", "block": "t5", "text": "X"}, r"op 1 \(set_text t5\): .*table")):
        with pytest.raises(HostRefused, match=message):
            await runner.edit(path, "hwpx", [op], tmp_path)
    word = received(tmp_path, word_sample(), "docx")
    for op, message in (
            ({"op": "replace_text", "block": "b8", "find": "Name: 홍", "with": "X"}, r"op 1 \(replace_text b8\): .*성명"),
            ({"op": "replace_text", "block": "b9", "find": "2026 ", "with": "X"}, r"op 1 \(replace_text b9\): .*field Year"),
            ({"op": "set_field", "name": "Check", "value": "x"}, r"op 1 \(set_field Check\): Check is a check box; use set_checkbox"),
            ({"op": "set_field", "name": "Pick", "value": "나"}, r"op 1 \(set_field Pick\): Pick is a legacy drop-down")):
        with pytest.raises(HostRefused, match=message):
            await runner.edit(word, "docx", [op], tmp_path)


@needs_editors
@pytest.mark.parametrize("fmt", ["hwpx", "docx"])
async def test_read_and_edit_agree_on_refs_after_an_insert(runner, tmp_path, fmt):
    o = SAMPLE[fmt]()
    second = {"hwpx": "b2 ¶ [바탕글] 둘째 문단: 예산 검토", "docx": "b2 ¶ [Normal] A centred paragraph about the budget."}[fmt]
    assert second in (await text_of(runner, tmp_path, o, fmt)).splitlines()
    answer, out = await edited(runner, tmp_path, o, fmt, [{"op": "insert_paragraph", "after": "b1", "text": "Inserted."}])
    assert answer["blocks"] == ["b2"]
    lines = (await text_of(runner, tmp_path, out, fmt)).splitlines()
    assert second.replace("b2 ", "b3 ", 1) in lines and second not in lines
    # A batch names every block as the file was read: after the insert, b2 is still the old b2.
    answer, out = await edited(runner, tmp_path, o, fmt, [
        {"op": "insert_paragraph", "after": "b1", "text": "Inserted."},
        {"op": "replace_text", "block": "b2", "find": "검토" if fmt == "hwpx" else "budget", "with": "X"}])
    assert answer["blocks"] == ["b2", "b3"]
    assert any(line.startswith("b3 ") and line.endswith(("예산 X", "about the X.")) for line in
               (await text_of(runner, tmp_path, out, fmt)).splitlines())
    with pytest.raises(HostRefused, match=r"op 2 \(set_text b2\): op 1 deleted it"):
        await runner.edit(received(tmp_path, o, fmt), fmt, [{"op": "delete_block", "block": "b2"},
                                                             {"op": "set_text", "block": "b2", "text": "x"}], tmp_path)


@needs_editors
@pytest.mark.parametrize("fmt, last", [("hwpx", 8), ("docx", 13)])
async def test_a_paragraph_goes_after_the_last_block(runner, tmp_path, fmt, last):
    o = SAMPLE[fmt]()
    answer, out = await edited(runner, tmp_path, o, fmt, [{"op": "insert_paragraph", "after": f"b{last}", "text": "Appended."}])
    assert answer["blocks"] == [f"b{last + 1}"]
    assert changed_blocks(o, out, MAIN[fmt], fmt) == [last + 1]
    assert (await text_of(runner, tmp_path, out, fmt)).splitlines()[-2].startswith(f"b{last + 1} ¶ [")


@needs_editors
async def test_a_word_check_box_reads_its_state_from_the_file(runner, tmp_path):
    # A box drawn in Wingdings: its glyph says nothing a reader of text can tell; w14:checked does.
    box = ('<w:p><w:sdt><w:sdtPr><w:alias w:val="{name}"/><w14:checkbox><w14:checked w14:val="{on}"/>'
           '<w14:checkedState w14:val="00FE" w14:font="Wingdings"/><w14:uncheckedState w14:val="006F" w14:font="Wingdings"/>'
           '</w14:checkbox></w:sdtPr><w:sdtContent><w:r><w:rPr><w:rFonts w:ascii="Wingdings" w:hAnsi="Wingdings"/></w:rPr>'
           '<w:t>{glyph}</w:t></w:r></w:sdtContent></w:sdt></w:p>')
    data = word_docx(box.format(name="yes", on="1", glyph="\u00fe") + box.format(name="no", on="0", glyph="o"))
    lines = (await text_of(runner, tmp_path, data, "docx")).splitlines()
    assert lines == ["b0 ¶ {checkbox yes: on}", "b1 ¶ {checkbox no: off}"], lines


@needs_editors
async def test_rows_named_in_one_batch_are_the_rows_as_read(runner, tmp_path):
    o = hangul_sample()
    answer, out = await edited(runner, tmp_path, o, "hwpx", [
        {"op": "insert_row", "table": "t5", "after": 0, "cells": ["새", "줄", "칸"]},
        {"op": "insert_row", "table": "t5", "after": 2, "cells": ["끝행"]},
        {"op": "set_cell", "cell": "t5.r2.c1", "text": "부산"},
        {"op": "delete_row", "table": "t5", "row": 1}])
    # (The splice takes a middle row in or out only when the table's row count changes, so the
    # batch adds two rows and takes one away.)
    lines = (await text_of(runner, tmp_path, out, "hwpx")).splitlines()
    assert "t5 table 4x3" in lines and "t5.r1.c1.p0 ¶ 줄" in lines and "t5.r2.c1.p0 ¶ 부산" in lines
    assert "t5.r3.c0.p0 ¶ 끝행" in lines
    assert not any("가로로 합친 칸" in line for line in lines)


@needs_editors
@pytest.mark.parametrize("fmt", ["hwpx", "docx"])
async def test_a_header_line_is_edited_in_place(runner, tmp_path, fmt):
    o = SAMPLE[fmt]()
    find, part = {"hwpx": ("머리말", MAIN["hwpx"]), "docx": ("Letterhead", "word/header1.xml")}[fmt]
    answer, out = await edited(runner, tmp_path, o, fmt, [{"op": "replace_text", "block": "h0.p0", "find": find,
                                                           "with": "Heading"}])
    assert answer["blocks"] == ["h0.p0"]
    assert zip_report(o, out)["changed"] == [part]
    assert any(line.startswith("h0.p0 ¶ Heading") for line in (await text_of(runner, tmp_path, out, fmt)).splitlines())


@needs_editors
async def test_a_long_batch_goes_to_the_host_whole(runner, tmp_path):
    # 200 operations of 2,000 characters: more than one argument may hold on Linux (128 KiB) and
    # than a whole command line on Windows (32,767 characters), so the job goes on stdin.
    text = "가나다라마바사아자차" * 200
    answer = await runner.edit(received(tmp_path, word_sample(), "docx"), "docx",
                               [{"op": "insert_paragraph", "after": "b13", "text": text}] * 200, tmp_path)
    assert answer["applied"] == 200
    assert entries(answer["n1"].read_bytes())[MAIN["docx"]][1].decode("utf-8").count(text) == 200


@needs_editors
@pytest.mark.parametrize("fmt", ["hwpx", "docx"])
async def test_the_baseline_is_the_edits_no_edit_export(runner, tmp_path, fmt):
    o = SAMPLE[fmt]()
    path = received(tmp_path, o, fmt)
    out = await runner.baseline(path, fmt, tmp_path / f"baseline.{fmt}")
    answer = await runner.edit(path, fmt, [], tmp_path)
    assert answer["applied"] == 0 and answer["blocks"] == []
    assert out.read_bytes() == answer["n0"].read_bytes() == answer["n1"].read_bytes()
    assert splice_package(o, out.read_bytes(), out.read_bytes(), mode="editor").data is o


@needs_editors
async def test_a_quote_is_located_by_its_context(runner, tmp_path):
    hangul = received(tmp_path, hangul_sample(), "hwpx")
    assert await runner.locate(hangul, "hwpx", "예산 검토", "둘째 문단: ", "") == {"ref": "b2", "sec": 0, "para": 2,
                                                                                "offset": 7}
    assert await runner.locate(hangul, "hwpx", "서울", "주소", "끝") == {"ref": "t5.r2.c1.p0", "sec": 0, "para": 5,
                                                                    "offset": 0}
    assert await runner.locate(hangul, "hwpx", "없는 말", "", "") is None
    word = received(tmp_path, word_sample(), "docx")
    assert await runner.locate(word, "docx", "Kim", "deleted by ", "") == {"ref": "b6", "sec": 0, "para": 6,
                                                                          "offset": 35}
    assert await runner.locate(word, "docx", "Kim", "inserted by ", " deleted") == {"ref": "b6", "sec": 0,
                                                                                    "para": 6, "offset": 20}


# The spike's measures on real exports (preflight F3): one word changes one part and one block,
# in at most this many changed lines of the main part.
ONE_WORD = [
    ("hwpx", hangul_sample, "b2", "검토", "재검토", 2, 8),
    ("hwpx", hard_hwpx, "b0", "보고", "보고서", 0, 2),
    ("docx", word_sample, "b1", "plain", "changed", 1, 2),
    ("docx", hard_docx, "b0", "보고", "보고서", 0, 2),
]


@needs_editors
@pytest.mark.xdist_group("hard")
@pytest.mark.parametrize("fmt, make, block, find, with_, index, lines", ONE_WORD,
                         ids=["hangul", "hard.hwpx", "word", "hard.docx"])
async def test_one_word_changes_one_part_and_one_block(runner, tmp_path, fmt, make, block, find, with_, index,
                                                       lines):
    o = make()
    _, out = await edited(runner, tmp_path, o, fmt, [{"op": "replace_text", "block": block, "find": find, "with": with_}])
    report = zip_report(o, out)
    assert report["changed"] == [MAIN[fmt]] and report["order_kept"], report
    assert report["lines"][MAIN[fmt]] <= lines
    assert changed_blocks(o, out, MAIN[fmt], fmt) == [index]


@needs_editors
async def test_seven_hangul_edits_and_a_check_box_stay_within_pr3s_blocks(runner, tmp_path):
    # PR 3's Hangul sample edits, as its export writes them in 6 blocks: here 5 (2, 3, 4, 5, 8).
    o = hangul_sample()
    _, out = await edited(runner, tmp_path, o, "hwpx", [
        {"op": "replace_text", "block": "b2", "find": "예산 검토", "with": "예산 재검토"},
        {"op": "set_cell", "cell": "t5.r2.c1", "text": "부산"},
        {"op": "replace_text", "block": "t5.r0.c1.p0", "find": "김철수", "with": "김영희"},
        {"op": "set_field", "name": "성명", "value": "홍길동"},
        {"op": "insert_row", "table": "t5", "after": 2, "cells": ["전화", "010", ""]},
        {"op": "format", "block": "b8", "find": "마지막", "bold": True},
        {"op": "format", "block": "b8", "find": "문단", "italic": True},
        {"op": "set_checkbox", "name": "동의", "checked": True}])
    assert set(zip_report(o, out)["changed"]) <= {MAIN["hwpx"], "Contents/header.xml"}
    blocks = changed_blocks(o, out, MAIN["hwpx"], "hwpx")
    assert set(blocks) <= {2, 3, 4, 5, 8} and len(blocks) <= 6
    text = await text_of(runner, tmp_path, out, "hwpx")
    for piece in ("예산 재검토", "t5.r2.c1.p0 ¶ 부산", "김영희", "{field 성명: 홍길동}", "t5.r3.c0.p0 ¶ 전화",
                  "**마지막**", "*문단*", "{checkbox 동의: on}"):
        assert piece in text, piece


@needs_editors
async def test_the_word_cell_edit_changes_only_that_cell(runner, tmp_path):
    o = word_sample()
    _, out = await edited(runner, tmp_path, o, "docx", [{"op": "set_cell", "cell": "t11.r1.c1", "text": "D edited"}])
    assert changed_blocks(o, out, MAIN["docx"], "docx") == [11]

    def cells(data: bytes) -> list[bytes]:
        body = etree.fromstring(entries(data)[MAIN["docx"]][1]).find(f"{{{W}}}body")
        return [canonical(cell, "docx") for cell in body.iter(f"{{{W}}}tc")]

    differ = [number for number, (a, b) in enumerate(zip(cells(o), cells(out))) if a != b]
    assert differ == [3]
    lines = (await text_of(runner, tmp_path, out, "docx")).splitlines()
    assert "t11.r1.c1.p0 ¶ D edited" in lines
    assert "b1 ¶ [Normal] Dear reader, this paragraph has a **bold** word and a plain ending." in lines


@needs_editors
async def test_the_hosts_refs_and_the_splices_agree(runner, tmp_path):
    # A block past a section boundary, and past a block-level content control: the splice names
    # it within its part, the host across the file, and host_ref turns one into the other.
    two = hangul_hwpx(_sample_p(1, _sample_run("<hp:t>가</hp:t>")) + _sample_p(2, _sample_run("<hp:t>나</hp:t>")),
                      sections=[_sample_p(3, _sample_run("<hp:t>다</hp:t>")) + _sample_p(4, _sample_run("<hp:t>라</hp:t>"))])
    answer, out = await edited(runner, tmp_path, two, "hwpx", [{"op": "set_text", "block": "b3", "text": "마"}])
    assert answer["blocks"] == ["b3"]
    assert changed_blocks(two, out, "Contents/section1.xml", "hwpx") == [1]
    assert host_ref(two, "hwpx", "Contents/section1.xml", "b1") == "b3"
    word = word_docx('<w:p><w:r><w:t>a</w:t></w:r></w:p><w:sdt><w:sdtPr><w:alias w:val="group"/></w:sdtPr><w:sdtContent>'
                     '<w:p><w:r><w:t>b</w:t></w:r></w:p><w:p><w:r><w:t>c</w:t></w:r></w:p></w:sdtContent></w:sdt>'
                     '<w:p><w:r><w:t>d</w:t></w:r></w:p>')
    answer, out = await edited(runner, tmp_path, word, "docx", [{"op": "set_text", "block": "b3", "text": "e"}])
    assert answer["blocks"] == ["b3"]
    assert changed_blocks(word, out, MAIN["docx"], "docx") == [2]
    assert host_ref(word, "docx", MAIN["docx"], "b2") == "b3"


def test_graft_refs_are_the_hosts_refs():
    # The splice names a block within its part; the host numbers a Hangul file's blocks across its
    # sections, and a Word body's paragraphs inside a block-level content control one by one.
    two = hangul_hwpx(_sample_p(1, _sample_run("<hp:t>a</hp:t>")) + _sample_p(2, _sample_run("<hp:t>b</hp:t>")),
                      sections=[_sample_p(3, _sample_run("<hp:t>c</hp:t>")) * 3])
    assert host_ref(two, "hwpx", "Contents/section0.xml", "b1") == "b1"
    assert host_ref(two, "hwpx", "Contents/section1.xml", "b2") == "b4"
    assert host_ref(two, "hwpx", "Contents/section1.xml", "t0") == "t2"
    word = word_docx('<w:p><w:r><w:t>a</w:t></w:r></w:p>'
                     '<w:sdt><w:sdtPr/><w:sdtContent><w:p/><w:tbl><w:tr><w:tc><w:p/></w:tc></w:tr></w:tbl>'
                     '</w:sdtContent></w:sdt><w:p/><w:tbl><w:tr><w:tc><w:p/></w:tc></w:tr></w:tbl>')
    assert [host_ref(word, "docx", "word/document.xml", ref) for ref in ("b0", "b1", "b2", "t3")] == [
        "b0", "b1", "b3", "t4"]
    assert host_ref(word, "docx", "word/header1.xml", "b0") is None


def stub(tmp_path: Path, source: str) -> Path:
    """A bundle whose host is *source*."""
    (tmp_path / "host").mkdir()
    (tmp_path / "host" / "host.mjs").write_text(source, "utf-8")
    return tmp_path


@pytest.mark.skipif(NODE is None, reason="Node 20.16 or later required")
async def test_a_hung_host_is_stopped(tmp_path):
    pid = tmp_path / "pid"
    bundle = stub(tmp_path, f"import fs from 'node:fs'; fs.writeFileSync({str(pid)!r}, String(process.pid));"
                            "setInterval(() => {}, 1000);")
    with pytest.raises(HostFailed, match="longer than 2 s"):
        await HostRunner(NODE, bundle, seconds=2).run({"do": "read"})
    # Windows' terminate is a hard kill; elsewhere check the host went (when it lived to say who it was).
    if sys.platform != "win32" and pid.exists():
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid.read_text()), 0)


@pytest.mark.skipif(NODE is None, reason="Node 20.16 or later required")
async def test_a_host_that_answers_nothing_fails(tmp_path):
    bundle = stub(tmp_path, "process.stdout.write('not json'); process.exitCode = 3;")
    with pytest.raises(HostFailed, match="ended with 3"):
        await HostRunner(NODE, bundle).run({"do": "read"})
    (bundle / "host" / "host.mjs").write_text(
        "let job = ''; process.stdin.on('data', (b) => { job += b; });"
        "process.stdin.on('end', () => process.stdout.write(JSON.stringify({failed: JSON.parse(job).do})));", "utf-8")
    with pytest.raises(HostFailed, match="^the editor's host failed: read$"):
        await HostRunner(NODE, bundle).read(tmp_path / "x.hwpx", "hwpx", None, None)
