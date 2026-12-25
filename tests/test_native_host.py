"""The editors' headless hosts in Node: a received file read as numbered blocks, edited by batches
of operations, all or nothing, exported before and after for the splice, and a quote located; and
the runner that starts one host at a time and stops one that runs too long.

Each edit is spliced into the received file as a save of the agent's would be, then read back
through the host, and measured as the spike measured: the parts that changed, the changed lines
and the top-level blocks that differ (tests/received.py's zip_report and changed_blocks)."""
from __future__ import annotations

import asyncio
import io
import os
import re
import sys
import zipfile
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
    HEADER, _form_field, _sample_p, _sample_run, changed_blocks, entries, hangul_hwpx, hangul_sample, hard_docx,
    hard_hwpx, word_docx, word_sample, zip_report)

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


def rewritten(data: bytes, part: str, change) -> bytes:
    """*data* with its part *part* changed by *change* (text to text), every other entry as it was."""
    source, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for info in source.infolist():
            payload = source.read(info.filename)
            archive.writestr(info, change(payload.decode("utf-8")).encode("utf-8") if info.filename == part else payload)
    return out.getvalue()


def moved_into_cells() -> bytes:
    """The Hangul sample with its 성명 run in cell r2.c1 and its picture run in r2.c2 (their cells'
    text, 서울 and 끝, where those runs were)."""
    def move(section: str) -> str:
        prompt = re.search(r"<hp:run charPrIDRef='0'><hp:t>성명: </hp:t>.*?</hp:run>", section, re.S).group(0)
        picture = re.search(r'<hp:run charPrIDRef="0"><hp:t>그림: </hp:t><hp:pic.*?</hp:pic></hp:run>', section, re.S).group(0)
        seoul, end = '<hp:run charPrIDRef="0"><hp:t>서울</hp:t></hp:run>', '<hp:run charPrIDRef="0"><hp:t>끝</hp:t></hp:run>'
        return (section.replace(prompt, "@1@").replace(picture, "@2@").replace(seoul, prompt).replace(end, picture)
                .replace("@1@", seoul).replace("@2@", end))
    return rewritten(hangul_sample(), MAIN["hwpx"], move)


REF = re.compile(r"^(?:[bt]\d+(?:\.r\d+\.c\d+\.p\d+)?|[hf]\d+\.p\d+)$")


def unescaped(text: str) -> str:
    """What the markup's escapes stand for (markup.mjs escape)."""
    named = {"n": "\n", "r": "\r", "t": "\t", "v": "\v", "f": "\f"}
    return re.sub(r"\\(?:u\{([0-9A-F]+)\}|(.))",
                  lambda found: chr(int(found.group(1), 16)) if found.group(1) else named.get(found.group(2), found.group(2)),
                  text)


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
    ("hwpx", {"op": "replace_text", "block": "b1", "find": "니다", "with": "어요", "nth": 2}, 1,
     "b1 ¶ [바탕글] 본문 첫째 문단입니다. **굵은** 글자가 섞여 있습어요."),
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
    ("docx", {"op": "replace_text", "block": "b1", "find": "a ", "with": "the ", "nth": 2}, 1,
     "b1 ¶ [Normal] Dear reader, this paragraph has a **bold** word and the plain ending."),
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
                         ids=[f"{fmt}-{op['op']}-{op.get('name', '')}-{op.get('value', '')}-{op.get('nth', '')}" for fmt, op, _, _ in OPERATIONS])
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
    # A picture between two words: text across it is refused, as is the whole paragraph's.
    between = received(tmp_path, rewritten(hangul_sample(), MAIN["hwpx"],
                                           lambda section: section.replace("</hp:pic>", "</hp:pic><hp:t> 뒤</hp:t>", 1)), "hwpx")
    for op in ({"op": "replace_text", "block": "b6", "find": ":  뒤", "with": "X"}, {"op": "set_text", "block": "b6", "text": "X"}):
        with pytest.raises(HostRefused, match=r"op 1 \(\w+ b6\): the text runs through an object in b6"):
            await runner.edit(between, "hwpx", [op], tmp_path)
    word = received(tmp_path, word_sample(), "docx")
    for op, message in (
            ({"op": "replace_text", "block": "b8", "find": "Name: 홍", "with": "X"}, r"op 1 \(replace_text b8\): .*성명"),
            ({"op": "replace_text", "block": "b9", "find": "2026 ", "with": "X"}, r"op 1 \(replace_text b9\): .*field Year"),
            ({"op": "set_field", "name": "Check", "value": "x"}, r"op 1 \(set_field Check\): Check is a check box; use set_checkbox"),
            ({"op": "set_field", "name": "Pick", "value": "나"}, r"op 1 \(set_field Pick\): Pick is a legacy drop-down"),
            ({"op": "set_text", "block": "b12", "text": "no picture"},
             r"op 1 \(set_text b12\): the text runs through a field or a picture in b12")):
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
@pytest.mark.parametrize("fmt", ["hwpx", "docx"])
async def test_the_places_of_new_blocks_and_pictures_are_those_of_the_edited_file(runner, tmp_path, fmt):
    """Catches: places counted in the file as read, or with the blocks still to be put in; several after one
    block, or at the start, put in backwards; a picture named in a block the batch deleted."""
    picture, end, blocks = {"hwpx": ("b6", "b8", 9), "docx": ("b12", "b13", 14)}[fmt]
    ops = [{"op": "insert_blocks", "after": end, "html": "<p>one</p>\n<p>two</p>"},
           {"op": "insert_picture", "after": end, "path": "a.png", "width": 40.5, "source": "made here"},
           {"op": "insert_blocks", "after": "start", "html": "<p>x</p>"},
           {"op": "insert_blocks", "after": "start", "html": "<p>y</p>"},
           {"op": "insert_paragraph", "after": "b0", "text": "typed"},
           {"op": "delete_block", "block": "b2"},
           {"op": "insert_blocks", "after": "b0", "html": "<p>z</p>"},
           {"op": "replace_picture", "block": picture, "path": "a.png"}]
    data = SAMPLE[fmt]()
    answer = await runner.edit(received(tmp_path, data, fmt), fmt, ops, tmp_path)
    places = {place["op"]: place["at"] for place in answer["places"]["places"]}
    assert answer["places"]["held"] == blocks  # one in, one out
    assert places == {0: blocks, 1: blocks, 2: 0, 3: 0, 4 + 2: 2, 7: int(picture[1:])}
    assert [place["op"] for place in answer["places"]["places"]][:3] == [2, 3, 6]  # in the file's order
    gone = await runner.edit(received(tmp_path, data, fmt), fmt, [ops[-1], {"op": "delete_block", "block": picture}], tmp_path)
    assert gone["places"]["places"] == []


@needs_editors
@pytest.mark.parametrize("fmt", ["hwpx", "docx"])
@pytest.mark.parametrize("op, said", [
    ({"op": "insert_blocks", "after": "b0", "html": " "}, "'html'"),
    ({"op": "insert_blocks", "after": "h0.p0", "html": "<p>x</p>"}, "after a block of the body"),
    ({"op": "insert_blocks", "after": "b99", "html": "<p>x</p>"}, "b99"),
    ({"op": "insert_picture", "after": "b0", "path": "a.png"}, "needs 'width'"),
    ({"op": "insert_picture", "after": "b0", "path": "a.png", "width": 0}, "width"),
    ({"op": "replace_picture", "block": "h0.p0", "path": "a.png"}, "header or footer"),
])
async def test_new_blocks_and_pictures_are_refused_where_they_cannot_go(runner, tmp_path, fmt, op, said):
    with pytest.raises(HostRefused, match=said):
        await runner.edit(received(tmp_path, SAMPLE[fmt](), fmt), fmt, [op], tmp_path)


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
        {"op": "set_cell", "cell": "t5.r2.c1", "text": "부산"},
        {"op": "delete_row", "table": "t5", "row": 1}])
    lines = (await text_of(runner, tmp_path, out, "hwpx")).splitlines()
    assert "t5 table 3x3" in lines and "t5.r1.c1.p0 ¶ 줄" in lines and "t5.r2.c1.p0 ¶ 부산" in lines
    assert not any("가로로 합친 칸" in line for line in lines)


@needs_editors
@pytest.mark.parametrize("cell", ["t11.r1.c1", "t11.r2.c1"])
@pytest.mark.parametrize("turned", [False, True])
async def test_a_row_put_in_beside_a_merged_cell_and_a_cell_set(runner, tmp_path, cell, turned):
    """Catches: a batch refused for w:vMerge, the row it put in taken for the row whose cell it set."""
    ops = [{"op": "set_cell", "cell": cell, "text": "Set"},
           {"op": "insert_row", "table": "t11", "after": 0, "cells": ["New A", "New B"]}]
    o = word_sample()
    answer, out = await edited(runner, tmp_path, o, "docx", ops[::-1] if turned else ops)
    lines = (await text_of(runner, tmp_path, out, "docx")).splitlines()
    rows = [line.split(" ¶", 1)[1].strip() for line in lines if line.startswith("t11.r")]
    assert rows == ["A", "B", "New A", "New B", "C", *(["Set", "", "F"] if cell == "t11.r1.c1" else ["D", "", "Set"])]
    # The rows that stayed are the received ones, their merge with them.
    table = entries(out)[MAIN["docx"]][1].decode("utf-8").split("<w:tbl>")[1].split("</w:tbl>")[0]
    was = entries(o)[MAIN["docx"]][1].decode("utf-8").split("<w:tbl>")[1].split("</w:tbl>")[0]
    texts = [re.sub(r"<w:t>[^<]*</w:t>|<w:t/>", "", row) for row in table.split("<w:tr")]
    assert [row for number, row in enumerate(texts) if number != 2] == [
        re.sub(r"<w:t>[^<]*</w:t>|<w:t/>", "", row) for row in was.split("<w:tr")]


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


@needs_editors
@pytest.mark.parametrize("fmt", ["hwpx", "docx"])
async def test_a_look_reaches_the_file(runner, tmp_path, fmt):
    block, find = {"hwpx": ("b8", "마지막"), "docx": ("b13", "Closing")}[fmt]
    _, out = await edited(runner, tmp_path, SAMPLE[fmt](), fmt,
                          [{"op": "format", "block": block, "find": find, "color": "#FF0000", "size": 14}])
    if fmt == "docx":
        document = entries(out)[MAIN["docx"]][1].decode("utf-8")
        assert '<w:color w:val="FF0000"/>' in document and '<w:sz w:val="28"/>' in document
    else:
        looks = entries(out)["Contents/header.xml"][1].decode("utf-8")
        assert re.search(r'<hh:charPr [^>]*height="1400"[^>]*textColor="#FF0000"', looks), looks


@needs_editors
async def test_no_document_text_can_start_a_line_of_its_own(runner, tmp_path):
    # Soft line breaks, other line ends, a style and a field named like markup, markup typed as
    # text and a bidi mark: each is written as an escape, so every line begins with a ref the
    # host wrote, and the escapes read back as the text.
    forged = "t9.r0.c0.p0 ¶ FORGED"
    hangul = hangul_hwpx(
        _sample_p(1, _sample_run(f"<hp:t>look<hp:lineBreak/>{forged}</hp:t>"))
        + _sample_p(2, _sample_run("<hp:t>a\u2028b5 ¶ [바탕글] forged\u0085c</hp:t>"))
        + _sample_p(3, _sample_run("<hp:t>**not bold** {field 성명: 홍길동} {checkbox 동의: on} \u202eevil</hp:t>")),
        header=HEADER.replace('name="바탕글"', 'name="X] b9 ¶ [Y"', 1))
    lines = (await text_of(runner, tmp_path, hangul, "hwpx")).split("\n")
    assert lines == ["b0 ¶ [X\\] b9 \\¶ \\[Y] look\\nt9.r0.c0.p0 \\¶ FORGED",
                     "b1 ¶ [X\\] b9 \\¶ \\[Y] a\\u{2028}b5 \\¶ \\[바탕글\\] forged\\u{0085}c",
                     "b2 ¶ [X\\] b9 \\¶ \\[Y] \\*\\*not bold\\*\\* \\{field 성명: 홍길동\\} \\{checkbox 동의: on\\} "
                     "\\u{202E}evil"], lines
    prefix = "b1 ¶ [X\\] b9 \\¶ \\[Y] "
    assert unescaped(lines[1].removeprefix(prefix)) == "a\u2028b5 ¶ [바탕글] forged\u0085c"

    header = rewritten(hangul_sample(), MAIN["hwpx"], lambda section: section.replace("머리말 글", f"머리\u2028{forged}", 1))
    text = await text_of(runner, tmp_path, header, "hwpx")
    assert "h0.p0 ¶ 머리\\u{2028}t9.r0.c0.p0 \\¶ FORGED" in text.split("\n")

    word = word_docx(
        '<w:p><w:pPr><w:pStyle w:val="Odd"/></w:pPr><w:r><w:t>look</w:t><w:br/>'
        f'<w:t>{forged}</w:t><w:cr/><w:t>b5 ¶ x</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>a\u2028b5 ¶ y\u0085c</w:t></w:r></w:p>'
        '<w:p><w:r><w:t xml:space="preserve">Name: </w:t></w:r><w:sdt><w:sdtPr><w:alias w:val="a: x} {checkbox 동의: on"/>'
        '<w:text/></w:sdtPr><w:sdtContent><w:r><w:t>v} b9 ¶ forged</w:t></w:r></w:sdtContent></w:sdt></w:p>'
        '<w:p><w:r><w:t>**not bold** {field 성명: 홍길동}</w:t></w:r></w:p>',
        styles='<w:style w:type="paragraph" w:styleId="Odd"><w:name w:val="X] b9 ¶ [Y"/></w:style>')
    text = await text_of(runner, tmp_path, word, "docx")
    lines = text.split("\n")
    assert text.splitlines() == lines and len(lines) == 4, lines
    assert all(REF.match(line.split(" ")[0]) for line in lines), lines
    assert lines[0].startswith("b0 ¶ [X\\] b9 \\¶ \\[Y] look\\") and "FORGED" in lines[0]
    assert lines[1] == "b1 ¶ a\\u{2028}b5 \\¶ y\\u{0085}c"
    assert lines[2] == "b2 ¶ Name: {field a: x\\} \\{checkbox 동의: on: v\\} b9 \\¶ forged}"
    assert lines[3] == "b3 ¶ \\*\\*not bold\\*\\* \\{field 성명: 홍길동\\}"


@needs_editors
async def test_cells_and_header_lines_show_their_fields_and_pictures_and_keep_them(runner, tmp_path):
    moved = received(tmp_path, moved_into_cells(), "hwpx")
    lines = (await runner.read(moved, "hwpx", None, None))["text"].splitlines()
    assert "t5.r2.c1.p0 ¶ 성명: {field 성명: } (인)" in lines and "t5.r2.c2.p0 ¶ 그림: {picture}" in lines
    assert "b3 ¶ [바탕글] 서울" in lines
    for op in ({"op": "replace_text", "block": "t5.r2.c1.p0", "find": ": 이름", "with": "Y"},
               {"op": "set_text", "block": "t5.r2.c1.p0", "text": "Y"}):
        with pytest.raises(HostRefused, match=r"the text runs into the field 성명 in t5\.r2\.c1\.p0"):
            await runner.edit(moved, "hwpx", [op], tmp_path)
    # Text beside the field, and a cell's whole text before its picture: both kept.
    _, out = await edited(runner, tmp_path, moved_into_cells(), "hwpx",
                          [{"op": "replace_text", "block": "t5.r2.c1.p0", "find": "성명", "with": "이름"},
                           {"op": "set_text", "block": "t5.r2.c2.p0", "text": "Y"}])
    lines = (await text_of(runner, tmp_path, out, "hwpx")).splitlines()
    assert "t5.r2.c1.p0 ¶ 이름: {field 성명: } (인)" in lines and "t5.r2.c2.p0 ¶ Y{picture}" in lines

    pictured = received(tmp_path, rewritten(hangul_sample(), MAIN["hwpx"], lambda section: section.replace(
        "<hp:t>머리말 글</hp:t>", "<hp:t>머리</hp:t>" + re.search(r"<hp:pic.*?</hp:pic>", section, re.S).group(0)
        + "<hp:t>말 글</hp:t>", 1)), "hwpx")
    assert "h0.p0 ¶ 머리{picture}말 글" in (await runner.read(pictured, "hwpx", None, None))["text"].splitlines()
    with pytest.raises(HostRefused, match=r"op 1 \(replace_text h0\.p0\): the text runs through an object in h0\.p0"):
        await runner.edit(pictured, "hwpx", [{"op": "replace_text", "block": "h0.p0", "find": "리말", "with": "X"}], tmp_path)


@needs_editors
async def test_word_forms_are_read_from_the_files_live_xml(runner, tmp_path):
    # A form field's data inside a comment is no field; a box written <w:ffData > is still one.
    commented = word_docx('<w:p><w:r><w:t xml:space="preserve">Year: </w:t></w:r><!-- <w:r><w:fldChar w:fldCharType="begin">'
                          '<w:ffData><w:name w:val="Year"/><w:textInput/></w:ffData></w:fldChar></w:r>'
                          '<w:r><w:fldChar w:fldCharType="separate"/></w:r> --><w:r><w:t>2026</w:t></w:r>'
                          '<!-- <w:r><w:fldChar w:fldCharType="end"/></w:r> --></w:p>')
    path = received(tmp_path, commented, "docx")
    assert (await runner.read(path, "docx", None, None))["text"] == "b0 ¶ Year: 2026"
    with pytest.raises(HostRefused, match=r"op 1 \(set_field Year\): there is no field 'Year'"):
        await runner.edit(path, "docx", [{"op": "set_field", "name": "Year", "value": "1999"}], tmp_path)
    box = (_form_field("Refuse", "FORMCHECKBOX", '<w:checkBox><w:sizeAuto/><w:default w:val="0"/></w:checkBox>')
           .replace("<w:ffData>", "<w:ffData >"))
    fake = _form_field("Fake", "FORMCHECKBOX", '<w:checkBox><w:sizeAuto/><w:default w:val="1"/></w:checkBox>')
    # The first paragraph's box has no form data: Word's own list of boxes by document order would
    # give it the second paragraph's name; it reads unnamed, and the second keeps its own.
    bare = ('<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> FORMCHECKBOX </w:instrText>'
            '</w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>')
    steered = word_docx(f'<w:p>{bare}<w:r><w:t xml:space="preserve"> first</w:t></w:r></w:p>'
                        f'<w:p><!-- {fake} -->{box}<w:r><w:t xml:space="preserve"> refuse</w:t></w:r></w:p>')
    lines = (await text_of(runner, tmp_path, steered, "docx")).splitlines()
    assert lines[1] == "b1 ¶ {checkbox Refuse: off} refuse" and "Refuse" not in lines[0] and "Fake" not in lines[0], lines


@needs_editors
async def test_a_long_read_stops_at_its_budget_and_says_where_to_go_on(runner, tmp_path):
    path = received(tmp_path, hangul_sample(), "hwpx")
    text = (await runner.read(path, "hwpx", None, None, limit=300))["text"]
    lines = text.split("\n")
    assert len("\n".join(lines[:-1]).encode("utf-8")) <= 300
    found = re.fullmatch(r"… the text stops here at 300 bytes: read on with blocks=(\d+)-8", lines[-1])
    assert found, lines[-1]
    following = (await runner.read(path, "hwpx", None, f"{found.group(1)}-8"))["text"].split("\n")
    assert following[0].startswith(f"{'t' if found.group(1) == '5' else 'b'}{found.group(1)} ")
    assert not any(line.startswith(following[0].split(" ")[0] + " ") for line in lines[:-1])
    with pytest.raises(HostRefused, match="blocks 8-3 runs backwards"):
        await runner.read(path, "hwpx", None, "8-3")


@needs_editors
@pytest.mark.xdist_group("hard")
@pytest.mark.timeout(700)
async def test_a_hundred_thousand_paragraphs_read_within_the_budget(tmp_path):
    many = hangul_hwpx("".join(_sample_p(index, _sample_run(f"<hp:t>문단 {index}</hp:t>")) for index in range(100_000)))
    answer = await HostRunner(NODE, BUNDLE, seconds=600).read(received(tmp_path, many, "hwpx"), "hwpx", None, None)
    lines = answer["text"].split("\n")
    assert answer["refs"] == 100_000
    assert len(answer["text"].encode("utf-8")) <= 200_000 + 200
    assert re.fullmatch(r"… the text stops here at 200000 bytes: read on with blocks=\d+-99999", lines[-1]), lines[-1]


@needs_editors
async def test_a_word_file_too_large_for_the_editor_is_refused_by_name(runner, tmp_path):
    large = word_docx("<w:p><w:r><w:t>x</w:t></w:r></w:p>" * 60_000)
    with pytest.raises(HostRefused, match="the Word editor cannot walk a file this large"):
        await runner.read(received(tmp_path, large, "docx"), "docx", None, None)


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
async def test_a_host_answering_too_much_is_stopped(tmp_path):
    bundle = stub(tmp_path, "process.stderr.write('e'.repeat(10 * 2 ** 20));"
                            "process.stdout.write('x'.repeat(6 * 2 ** 20));")
    with pytest.raises(HostFailed, match="answered more than 4 MiB"):
        await HostRunner(NODE, bundle).run({"do": "read"})
    (bundle / "host" / "host.mjs").write_text(
        "process.stderr.write('e'.repeat(10 * 2 ** 20)); process.stdout.write(JSON.stringify({result: 1}));", "utf-8")
    assert await HostRunner(NODE, bundle).run({"do": "read"}) == {"result": 1}


@pytest.mark.skipif(NODE is None, reason="Node 20.16 or later required")
async def test_one_host_runs_at_a_time(tmp_path):
    log = tmp_path / "log"
    bundle = stub(tmp_path, f"import fs from 'node:fs'; fs.appendFileSync({str(log)!r}, 'start ');"
                            f"setTimeout(() => {{ fs.appendFileSync({str(log)!r}, 'end '); process.stdout.write('{{}}'); }}, 300);")
    runner = HostRunner(NODE, bundle)
    await asyncio.gather(runner.run({"do": "read"}), runner.run({"do": "read"}))
    assert log.read_text().split() == ["start", "end", "start", "end"]


@pytest.mark.skipif(NODE is None, reason="Node 20.16 or later required")
async def test_a_host_that_answers_nothing_fails(tmp_path):
    bundle = stub(tmp_path, "process.stdout.write('not json'); process.exitCode = 3;")
    with pytest.raises(HostFailed, match="^the editor's host ended with 3$"):
        await HostRunner(NODE, bundle).run({"do": "read"})
    (bundle / "host" / "host.mjs").write_text(
        "let job = ''; process.stdin.on('data', (b) => { job += b; });"
        "process.stdin.on('end', () => process.stdout.write(JSON.stringify({failed: JSON.parse(job).do})));", "utf-8")
    with pytest.raises(HostFailed, match="^the editor's host failed: read$"):
        await HostRunner(NODE, bundle).read(tmp_path / "x.hwpx", "hwpx", None, None)
