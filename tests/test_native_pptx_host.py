"""The PowerPoint host in Node: a deck read as slides, shapes, cells and notes, edited by batches of
operations, all or nothing, and drawn as one SVG a slide without a browser, its charts too.

Each edit is spliced into the received file as a save of the agent's would be. The charts are
measured in the SVG: bars, points and slices against the values the chart's part keeps, by the
drawing's own axis labels."""
from __future__ import annotations

import io
import json
import math
import re
from pathlib import Path

import pytest

pytest.importorskip("pptx")

from lxml import etree  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.chart.data import BubbleChartData, CategoryChartData, XyChartData  # noqa: E402
from pptx.enum.chart import XL_CHART_TYPE as KIND  # noqa: E402
from pptx.util import Inches  # noqa: E402

from html_mcp_web.native.host import HostRefused, HostRunner  # noqa: E402
from html_mcp_web.received.save import splice_package  # noqa: E402
from tests.native import BUNDLE, NODE, needs_editors  # noqa: E402
from tests.received_pptx import (  # noqa: E402
    DECK, DECK_RELS, TYPES, commented, korean_pptx, led_to, libreoffice_form, parts_of, rels_of, shape, slides_of, tag, zipped)

CORE = "@pptx-editor.dev/core"
SLIDE = "ppt/slides/slide{}.xml".format
CHART = "ppt/charts/chart1.xml"


def _packages() -> dict:
    return json.loads((Path(BUNDLE) / "bundle.json").read_text("utf-8"))["packages"] if BUNDLE else {}


pytestmark = [needs_editors,
              pytest.mark.skipif(CORE not in _packages(), reason="the bundle has no PowerPoint editor yet")]


@pytest.fixture
def runner() -> HostRunner:
    return HostRunner(NODE, BUNDLE)


def received(tmp_path: Path, data: bytes) -> Path:
    path = tmp_path / "received.pptx"
    path.write_bytes(data)
    return path


async def lines_of(runner: HostRunner, tmp_path: Path, data: bytes, **asked) -> list[str]:
    answer = await runner.read(received(tmp_path, data), "pptx", asked.get("find"), asked.get("blocks"))
    return answer["text"].splitlines()


async def edited(runner: HostRunner, tmp_path: Path, data: bytes, *ops: dict) -> tuple[dict, dict[str, bytes], bytes]:
    """The host's answer to *ops* on *data*, the parts after the splice, and the spliced file."""
    answer = await runner.edit(received(tmp_path, data), "pptx", list(ops), tmp_path)
    assert answer["rewrites"] == []
    spliced = splice_package(data, answer["n0"].read_bytes(), answer["n1"].read_bytes(), mode="editor").data
    return answer, parts_of(spliced), spliced


async def refused(runner: HostRunner, tmp_path: Path, data: bytes, *ops: dict) -> str:
    """Why the host refuses *ops*, which leaves nothing written."""
    with pytest.raises(HostRefused) as why:
        await runner.edit(received(tmp_path, data), "pptx", list(ops), tmp_path)
    assert not (tmp_path / "n0.pptx").exists() and not (tmp_path / "n1.pptx").exists()
    return str(why.value)


def with_part(data: bytes, part: str, change) -> bytes:
    """*data* with *part* changed by *change* (text to text), which has to change it."""
    parts = parts_of(data)
    old = parts[part].decode("utf-8")
    parts[part] = change(old).encode("utf-8")
    assert parts[part] != old.encode("utf-8")
    return zipped(parts)


def deck(*texts: str) -> bytes:
    """A deck of blank slides, each with one box of the text given."""
    made = Presentation()
    for text in texts:
        slide = made.slides.add_slide(made.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1)).text_frame.text = text
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


# ---------------------------------------------------------------- reading

async def test_read_lists_slides_shapes_cells_and_notes(runner, tmp_path):
    lines = await lines_of(runner, tmp_path, korean_pptx())
    assert [line for line in lines if re.match(r"s\d+ slide", line)] == [
        "s1 slide [Title Slide]", "s2 slide [Title and Content]", "s3 slide [Title and Content]",
        "s4 slide [Title Only]", "s5 slide [Title Only]", "s6 slide [Title Only]",
        "s7 slide [Picture with Caption]", "s8 slide [Title Only]",
        "s9 slide [Title and Content]", "s10 slide [Title Only]", "s11 slide [Two Content]", "s12 slide [Title Only]"]
    for line in ("s1.sh2.p0 ¶ [sldNum] 쪽 {field slidenum: 1}", "s2.sh1.p0 ¶ [obj] 지역혁신 **연구사업** 추진 계획을 검토한다",
                 "s2.sh1.p1 ¶ [obj] 자세한 내용은 사업 안내 참고\\v둘째 줄", "s2.n ¶ 발표자 메모: 예산 표를 먼저 설명한다",
                 "s4.sh1 table 5x4", "s4.sh1.r3.c1 ¶ 360", "s5.sh1 group", "s5.sh1.3.0.p0 ¶ 안쪽 묶음의 글", "s6.sh1 {chart}",
                 "s7.sh1 {picture}", "s8.sh1 {smartart}", "s10.sh1 {video}", "s12.sh1.p0 ¶ 넓이는 {equation}"):
        assert line in lines, line
    # The cell a merge hides has no line, and the refs are each line's own.
    assert not any(line.startswith("s4.sh1.r2.c0") for line in lines)
    refs = [line.split(" ")[0] for line in lines]
    assert len(refs) == len(set(refs))
    assert await lines_of(runner, tmp_path, libreoffice_form(korean_pptx())) == lines
    assert await lines_of(runner, tmp_path, korean_pptx(), find="인건비") == ["s4.sh1.r1.c0 ¶ 인건비\\r재료비"]


async def test_the_text_of_a_deck_forges_no_line_and_no_ref(runner, tmp_path):
    forged = "x&#10;s9 slide [가짜]&#13;s1.sh0.p0 ¶ {chart} **b** \\ &#x2028;s1.n ¶ ]"
    data = with_part(korean_pptx(), SLIDE(9), lambda xml: xml.replace("첫째 항목", forged))
    data = with_part(data, SLIDE(1), lambda xml: xml.replace('type="slidenum"', 'type="a: 1} {chart}&#10;s2 slide"'))
    data = with_part(data, SLIDE(1), lambda xml: xml.replace('type="subTitle"', 'type="x] ¶&#10;s7.n ¶ [y"'))
    layout = led_to(parts_of(data), SLIDE(9))["rId1"]
    data = with_part(data, layout, lambda xml: xml.replace('name="Title and Content"', 'name="Blank]&#10;s3 slide [x"'))
    whole, plain = await lines_of(runner, tmp_path, data), await lines_of(runner, tmp_path, korean_pptx())
    assert [line.split(" ")[0] for line in whole] == [line.split(" ")[0] for line in plain]
    changed = [new for new, old in zip(whole, plain, strict=True) if new != old]
    assert [line.split(" ")[0] for line in changed] == [
        "s1.sh1.p0", "s1.sh1.p1", "s1.sh2.p0", "s2", "s3", "s9", "s9.sh1.p0"]
    assert " {chart}" not in "".join(changed) and "\u2028" not in "".join(changed)
    said = await refused(runner, tmp_path, data, {"op": "add_slide", "after": "s1", "layout": "없음"})
    assert len(said.splitlines()) == 1 and "[Blank\\]\\ns3 slide \\[x]" in said, said


async def test_read_and_edit_agree_on_refs_in_nested_groups(runner, tmp_path):
    before = await lines_of(runner, tmp_path, korean_pptx())
    ref = next(line for line in before if line.endswith("안쪽 묶음의 글")).split(" ")[0]
    assert ref == "s5.sh1.3.0.p0"
    answer, _, data = await edited(runner, tmp_path, korean_pptx(),
                                   {"op": "replace_text", "block": ref, "find": "안쪽", "with": "속"})
    assert answer["blocks"] == [ref]
    after = await lines_of(runner, tmp_path, data)
    assert [(old, new) for old, new in zip(before, after, strict=True) if old != new] == [
        ("s5.sh1.3.0.p0 ¶ 안쪽 묶음의 글", "s5.sh1.3.0.p0 ¶ 속 묶음의 글")]


# ---------------------------------------------------------------- editing

LISTED = {TYPES, DECK, DECK_RELS}
NEW = {SLIDE(13), rels_of(SLIDE(13))}
# Each operation, the parts it changes, adds and takes away, and a line the file reads with after it.
OPERATIONS = {
    "replace_text": ({"block": "s2.sh1.p1", "find": "안내", "with": "소개"}, {SLIDE(2)}, set(), set(),
                     "s2.sh1.p1 ¶ [obj] 자세한 내용은 사업 소개 참고\\v둘째 줄"),
    "set_text": ({"block": "s7.sh2.p0", "text": "새 설명"}, {SLIDE(7)}, set(), set(), "s7.sh2.p0 ¶ [body] 새 설명"),
    "set_cell": ({"cell": "s4.sh1.r3.c1", "text": "400"}, {SLIDE(4)}, set(), set(), "s4.sh1.r3.c1 ¶ 400"),
    "insert_row": ({"table": "s4.sh1", "after": 3, "cells": ["여비", "1", "2", "3"]}, {SLIDE(4)}, set(), set(),
                   "s4.sh1.r4.c0 ¶ 여비"),
    "delete_row": ({"table": "s4.sh1", "row": 3}, {SLIDE(4)}, set(), set(), "s4.sh1.r3.c0 ¶ 합계"),
    "set_notes": ({"slide": "s2", "text": "첫 줄\n둘째 줄"}, {"ppt/notesSlides/notesSlide1.xml"}, set(), set(),
                  "s2.n ¶ 첫 줄\\n둘째 줄"),
    "add_slide": ({"after": "s2", "layout": "Title Only"}, LISTED, NEW, set(), "s3 slide [Title Only]"),
    "duplicate_slide": ({"slide": "s2"}, LISTED,
                        NEW | {"ppt/notesSlides/notesSlide3.xml", rels_of("ppt/notesSlides/notesSlide3.xml")}, set(),
                        "s3.n ¶ 발표자 메모: 예산 표를 먼저 설명한다"),
    "move_slide": ({"slide": "s9", "after": "s1"}, {DECK}, set(), set(), "s2.sh0.p0 ¶ [title] 차례로 나타나기"),
    "delete_slide": ({"slide": "s6"}, LISTED, set(),
                     {SLIDE(6), rels_of(SLIDE(6)), CHART, rels_of(CHART), "ppt/embeddings/Microsoft_Excel_Sheet1.xlsx"},
                     "s6.sh0.p0 ¶ [title] 현장 사진"),
}


@pytest.mark.parametrize("form", [bytes, libreoffice_form])
@pytest.mark.parametrize("op", OPERATIONS)
async def test_each_operation_changes_only_its_part(runner, tmp_path, op, form):
    fields, changed, added, gone, line = OPERATIONS[op]
    data = form(korean_pptx())
    before = parts_of(data)
    _, after, spliced = await edited(runner, tmp_path, data, {"op": op, **fields})
    assert {name for name in before if name in after and before[name] != after[name]} == changed
    assert set(after) - set(before) == added
    assert set(before) - set(after) == gone
    lines = await lines_of(runner, tmp_path, spliced)
    assert line in lines, [one for one in lines if one.split(" ")[0] == line.split(" ")[0]]
    Presentation(io.BytesIO(spliced))


async def test_a_batch_names_everything_as_the_file_was_read(runner, tmp_path):
    answer, after, data = await edited(
        runner, tmp_path, korean_pptx(),
        {"op": "delete_slide", "slide": "s1"}, {"op": "move_slide", "slide": "s9", "after": "s0"},
        {"op": "add_slide", "after": "s2", "layout": "Blank"},
        {"op": "add_slide", "after": "s2", "layout": "Title Only"},
        {"op": "delete_row", "table": "s4.sh1", "row": 0}, {"op": "set_cell", "cell": "s4.sh1.r3.c1", "text": "바뀜"},
        {"op": "set_text", "block": "s12.sh2.p0", "text": "세모"})
    lines = await lines_of(runner, tmp_path, data)
    assert [line for line in lines if " slide [" in line][:5] == [
        "s1 slide [Title and Content]", "s2 slide [Title and Content]", "s3 slide [Blank]", "s4 slide [Title Only]",
        "s5 slide [Title and Content]"]
    assert "s1.sh1.p0 ¶ [obj] 첫째 항목" in lines and "s6.sh1.r2.c1 ¶ 바뀜" in lines and "s13.sh2.p0 ¶ 세모" in lines
    assert {"s1", "s3", "s4", "s6.sh1", "s13.sh2.p0"} <= set(answer["blocks"])
    assert len(slides_of(after)) == 13


async def test_a_slide_the_batch_deleted_is_not_written(runner, tmp_path):
    said = await refused(runner, tmp_path, korean_pptx(), {"op": "delete_slide", "slide": "s2"},
                         {"op": "set_text", "block": "s2.sh0.p0", "text": "x"})
    assert "op 1 deleted slide s2" in said


@pytest.mark.parametrize("op, ref, why", [
    ({"op": "set_cell", "cell": "s4.sh1.r2.c0", "text": "x"}, "s4.sh1.r2.c0", "a merge hides the cell"),
    ({"op": "replace_text", "block": "s12.sh1.p0", "find": "넓이", "with": "x"}, "s12.sh1.p0", "equation box"),
    ({"op": "replace_text", "block": "s1.sh2.p0", "find": "쪽 1", "with": "x"}, "s1.sh2.p0", "the field slidenum"),
    ({"op": "set_notes", "slide": "s3", "text": "x"}, "s3", "has no notes"),
    ({"op": "add_slide", "after": "s3", "layout": "없음"}, "s3", "no layout '없음'"),
    ({"op": "set_text", "block": "s6.sh1", "text": "x"}, "s6.sh1", "holds no text"),
    ({"op": "set_text", "block": "s3.sh1.p0", "text": "x\ny"}, "s3.sh1.p0", "line break"),
    ({"op": "insert_paragraph", "after": "s3.sh1.p0", "text": "x"}, "", "insert_paragraph"),
])
async def test_what_cannot_be_written_is_refused_by_name(runner, tmp_path, op, ref, why):
    said = await refused(runner, tmp_path, korean_pptx(), {"op": "set_text", "block": "s9.sh0.p0", "text": "먼저"}, op)
    assert op["op"] in said and ref in said and why in said, said


# The table's rows 1 and 2 share the merged cell in column 0; row 4 has one across columns 1 and 2.
@pytest.mark.parametrize("ops, first", [
    ([("delete_row", 1)], ["구분", "인건비재료비", "장비비", "합계"]),
    ([("delete_row", 2)], ["구분", "인건비재료비", "장비비", "합계"]),
    ([("delete_row", 2), ("delete_row", 1)], ["구분", "장비비", "합계"]),
    ([("insert_row", 1, "")], ["구분", "인건비재료비", None, None, "장비비", "합계"]),
    ([("insert_row", 1, ""), ("delete_row", 1)], ["구분", "인건비재료비", None, "장비비", "합계"]),
    ([("insert_row", 0, "새")], ["구분", "새", "인건비재료비", None, "장비비", "합계"]),
])
async def test_a_row_across_a_merge_leaves_the_table_whole(runner, tmp_path, ops, first):
    batch = [{"op": op, "table": "s4.sh1", "after": row, "cells": [*text, "1", "2", "3"]} if text
             else {"op": op, "table": "s4.sh1", "row": row} for op, row, *text in ops]
    _, after, _ = await edited(runner, tmp_path, korean_pptx(), *batch)
    rows = [row.findall(tag("a:tc")) for row in etree.fromstring(after[SLIDE(4)]).iter(tag("a:tr"))]
    spans = {(y + down, x + right): (y, x) for y, row in enumerate(rows) for x, cell in enumerate(row)
             for down in range(int(cell.get("rowSpan", 1))) for right in range(int(cell.get("gridSpan", 1)))
             if down or right}
    hidden = {(y, x) for y, row in enumerate(rows) for x, cell in enumerate(row)
              if cell.get("vMerge") or cell.get("hMerge")}
    assert set(spans) == hidden
    assert [None if (y, 0) in hidden else "".join(row[0].itertext()) for y, row in enumerate(rows)] == first
    assert not any("".join(rows[y][x].itertext()) for y, x in hidden)


async def test_a_quote_is_located_and_a_baseline_changes_nothing(runner, tmp_path):
    path = received(tmp_path, korean_pptx())
    found = await runner.locate(path, "pptx", "묶음의", "안쪽 ", " 글")
    assert (found["ref"], found["sec"], found["offset"]) == ("s5.sh1.3.0.p0", 4, 3)
    assert (await runner.locate(path, "pptx", "360", "", ""))["ref"].startswith("s4.sh1.r")
    assert await runner.locate(path, "pptx", "없는 말", "", "") is None
    base = (await runner.baseline(path, "pptx", tmp_path / "base.pptx")).read_bytes()
    assert await lines_of(runner, tmp_path, base) == await lines_of(runner, tmp_path, korean_pptx())
    assert splice_package(korean_pptx(), base, base, mode="editor").data == korean_pptx()


async def test_the_comments_in_a_deck_are_listed(runner, tmp_path):
    listed = await runner.review(received(tmp_path, commented(korean_pptx())), "pptx")
    first, whole = listed["comments"]
    assert listed["changes"] == [] and listed["tracking"] is False
    assert {**first, "replies": len(first["replies"])} == {
        "id": "m0", "author": "김 검토", "date": "2026-12-01T09:00:00.000", "text": "이 말이 맞나요?", "resolved": False,
        "block": "s2.sh1", "quote": "지역혁신", "replies": 1}
    assert first["replies"][0] == {"id": "m1", "author": "이 담당", "date": "2026-12-02T09:00:00.000", "text": "네, 맞습니다"}
    assert (whole["id"], whole["block"], whole["quote"], whole["resolved"], whole["replies"]) == ("m2", "s5", "", True, [])
    assert (await runner.review(received(tmp_path, korean_pptx()), "pptx"))["comments"] == []


async def test_the_only_slide_and_the_only_row_stay(runner, tmp_path):
    assert "only slide" in await refused(runner, tmp_path, deck("하나"), {"op": "delete_slide", "slide": "s1"})
    both = [{"op": "delete_slide", "slide": "s1"}, {"op": "delete_slide", "slide": "s2"}]
    assert "only slide" in await refused(runner, tmp_path, deck("하나", "둘"), *both)
    rows = [{"op": "delete_row", "table": "s4.sh1", "row": row} for row in range(5)]
    assert "only row" in await refused(runner, tmp_path, korean_pptx(), *rows)


async def test_first_notes_are_refused_with_a_notes_master_too(runner, tmp_path):
    """The editor would add a notes page, a part the save does not take for a slide the file has."""
    parts = parts_of(korean_pptx())
    link = next(id for id, part in led_to(parts, DECK).items() if part.startswith("ppt/notesMasters/"))
    data = with_part(korean_pptx(), DECK, lambda xml: xml.replace(
        "</p:sldMasterIdLst>",
        f'</p:sldMasterIdLst><p:notesMasterIdLst><p:notesMasterId r:id="{link}"/></p:notesMasterIdLst>'))
    said = await refused(runner, tmp_path, data, {"op": "set_notes", "slide": "s3", "text": "새 메모"})
    assert "op 1 (set_notes s3)" in said and "PowerPoint" in said
    answer, after, _ = await edited(runner, tmp_path, data, {"op": "set_notes", "slide": "s2", "text": ""})
    assert answer["blocks"] == ["s2.n"] and set(after) == set(parts)


async def test_set_text_keeps_the_animation_and_the_link_beside_it(runner, tmp_path):
    linked = ('<a:r><a:rPr lang="ko-KR"><a:hlinkClick xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
              'relationships" r:id="rId1" action="ppaction://noaction"/></a:rPr>')
    data = with_part(korean_pptx(), SLIDE(9), lambda xml: re.sub(
        r"<a:r>(?:<a:rPr[^>]*/>)?(?=<a:t>둘째 항목)", linked, xml))
    _, after, _ = await edited(runner, tmp_path, data, {"op": "set_text", "block": "s9.sh1.p0", "text": "새 첫째"})
    old, new = (part.decode("utf-8") for part in (parts_of(data)[SLIDE(9)], after[SLIDE(9)]))
    timing = re.compile(r"<p:timing.*</p:timing>", re.S)
    assert timing.search(old).group(0) == timing.search(new).group(0)
    body = shape(etree.fromstring(after[SLIDE(9)]), 3)
    first, second = body.iter(tag("a:p"))
    assert "".join(first.itertext()) == "새 첫째" and "".join(second.itertext()) == "둘째 항목"
    assert first.find(f".//{tag('a:hlinkClick')}") is None and second.find(f".//{tag('a:hlinkClick')}") is not None


async def test_new_text_keeps_the_look_of_the_words_it_replaces(runner, tmp_path):
    _, after, _ = await edited(runner, tmp_path, korean_pptx(),
                               {"op": "replace_text", "block": "s2.sh1.p0", "find": "연구사업", "with": "산업"},
                               {"op": "replace_text", "block": "s2.sh1.p1", "find": "사업 안내", "with": "소개"})
    runs = {"".join(run.itertext()): run for run in etree.fromstring(after[SLIDE(2)]).iter(tag("a:r"))}
    assert runs["산업"].find(tag("a:rPr")).get("b") == "1"
    assert runs["산업"].find(f".//{tag('a:srgbClr')}").get("val") == "C00000"
    assert runs["소개"].find(f".//{tag('a:hlinkClick')}") is not None


# ---------------------------------------------------------------- slides drawn

async def painted(runner: HostRunner, tmp_path: Path, data: bytes) -> tuple[dict, list[etree._Element]]:
    """The painter's answer for *data*, and its slides' roots."""
    out = tmp_path / "painted"
    job = {"do": "paint", "file": str(received(tmp_path, data)), "format": "pptx", "out": str(out)}
    answer = (await runner.run(job))["result"]
    assert json.loads((out / "paint.json").read_text("utf-8")) == answer
    assert {file.name for file in out.iterdir()} == {"paint.json", *(slide["file"] for slide in answer["slides"])}
    return answer, [etree.fromstring((out / slide["file"]).read_bytes()) for slide in answer["slides"]]


def words_in(root: etree._Element) -> str:
    return "".join("".join(text.itertext()) for text in root.iter("{http://www.w3.org/2000/svg}text"))


def addresses(root: etree._Element) -> set[str]:
    """What the SVG *root* would load or lead to."""
    named = {value for node in root.iter(etree.Element) for name, value in node.attrib.items()
             if etree.QName(name).localname in ("href", "src")}
    return named | set(re.findall(r"url\(([^)]*)\)", etree.tostring(root, encoding="unicode")))


async def test_every_slide_is_painted_with_its_text(runner, tmp_path):
    answer, roots = await painted(runner, tmp_path, korean_pptx())
    assert [slide["file"] for slide in answer["slides"]] == [f"slide-{number}.svg" for number in range(1, 13)]
    assert (answer["width"], answer["height"]) == (9144000, 6858000)
    for number, said in ((1, "지역혁신 연구사업 보고"), (1, "쪽 1"), (2, "자세한 내용은 사업 안내 참고"), (3, "높이가 글에 맞는 상자"),
                         (4, "1,080"), (5, "안쪽 묶음의 글"), (6, "분기별 매출"), (7, "사진 설명: 실험실 전경"), (8, "심사"),
                         (9, "둘째 항목"), (10, "소개 영상"), (12, "삼각형")):
        assert re.sub(r"\s", "", said) in re.sub(r"\s", "", words_in(roots[number - 1])), (number, said)
    pictures = {address for root in roots for address in addresses(root) if not address.strip("\"'").startswith("#")}
    assert pictures == set(answer["pictures"]) and all(re.fullmatch(r"media/p\d+\.jpg", name) for name in pictures)
    assert set(answer["pictures"].values()) <= set(parts_of(korean_pptx()))
    faces = {name for root in roots for node in root.iter(etree.Element)
             for name in re.findall(r"pptx-f[\d-]+", node.get("font-family", ""))}
    assert faces == {font["id"] for font in answer["fonts"]}
    assert all((Path(BUNDLE) / font["file"]).is_file() for font in answer["fonts"])


async def test_a_picture_no_browser_shows_is_left_out_and_named(runner, tmp_path):
    parts = parts_of(korean_pptx())
    slide = rels_of(SLIDE(7))
    old = next(part for part in led_to(parts, SLIDE(7)).values() if part.startswith("ppt/media/"))
    new = "ppt/media/drawing.emf"
    parts[new] = parts[old]
    parts[slide] = parts[slide].replace(old.rpartition("/")[2].encode(), b"drawing.emf")
    parts[TYPES] = parts[TYPES].replace(
        b"<Default ", b'<Default Extension="emf" ContentType="image/x-emf"/><Default ', 1)
    answer, roots = await painted(runner, tmp_path, zipped(parts))
    assert answer["undrawn"] == [new] and new not in answer["pictures"].values()
    assert len({address for address in addresses(roots[6]) if address.startswith("media/")}) == 1


SVG_DRAWING = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><script>alert(1)</script>'
               b'<rect width="9" height="9" fill="red"/></svg>')


def with_svg(data: bytes, copy: bool) -> tuple[bytes, str]:
    """*data* whose picture on slide 7 is an SVG, as PowerPoint writes one, beside its *copy* in
    pixels, or as the picture itself; and the part of the picture in pixels."""
    parts = parts_of(data)
    slide, rels = SLIDE(7), rels_of(SLIDE(7))
    rid, pixels = next((rid, part) for rid, part in re.findall(rb'Id="([^"]+)"[^>]*Target="\.\./(media/[^"]+)"', parts[rels])
                       or [(rid, part) for part, rid in re.findall(rb'Target="\.\./(media/[^"]+)"[^>]*Id="([^"]+)"', parts[rels])])
    parts["ppt/media/drawing.svg"] = SVG_DRAWING
    parts[rels] = parts[rels].replace(b"</Relationships>", b'<Relationship Id="rIdSvg" Type="http://schemas.openxmlformats.org'
                                      b'/officeDocument/2006/relationships/image" Target="../media/drawing.svg"/></Relationships>')
    parts[TYPES] = parts[TYPES].replace(b"<Default ", b'<Default Extension="svg" ContentType="image/svg+xml"/><Default ', 1)
    blip = b'r:embed="' + rid + b'"'
    if copy:
        extension = (b'<a:extLst><a:ext uri="{96DAC541-7B7A-43D3-8B79-37D633B846F1}"><asvg:svgBlip xmlns:asvg='
                     b'"http://schemas.microsoft.com/office/drawing/2016/SVG/main" r:embed="rIdSvg"/></a:ext></a:extLst>')
        parts[slide], count = re.subn(rb"<a:blip ([^>]*" + re.escape(blip) + rb"[^>]*)/>",
                                      rb"<a:blip \1>" + extension + rb"</a:blip>", parts[slide], count=1)
    else:
        parts[slide], count = parts[slide].replace(blip, b'r:embed="rIdSvg"', 1), 1
    assert count == 1
    return zipped(parts), "ppt/" + pixels.decode()


async def test_a_picture_that_is_an_svg_is_never_named(runner, tmp_path):
    data, pixels = with_svg(korean_pptx(), copy=True)
    answer, _ = await painted(runner, tmp_path, data)
    assert pixels in answer["pictures"].values() and answer["undrawn"] == []
    assert not any(name.endswith(".svg") for pair in answer["pictures"].items() for name in pair)
    data, _ = with_svg(korean_pptx(), copy=False)
    (tmp_path / "bare").mkdir()
    answer, _ = await painted(runner, tmp_path / "bare", data)
    assert answer["undrawn"] == ["ppt/media/drawing.svg"]
    assert not any(name.endswith(".svg") for pair in answer["pictures"].items() for name in pair)


async def test_a_paragraph_is_one_text_whose_words_read_as_the_file_has_them(runner, tmp_path):
    parts = parts_of(korean_pptx())
    parts[SLIDE(9)] = parts[SLIDE(9)].replace("둘째 항목".encode(), ("AI기반 2026년 계획을 " * 12).strip().encode())
    _, roots = await painted(runner, tmp_path, zipped(parts))
    texts = ["".join(text.itertext()) for text in roots[8].iter("{http://www.w3.org/2000/svg}text")]
    assert ("AI기반 2026년 계획을 " * 12).strip() in texts
    lines = {span.get("y") for text in roots[8].iter("{http://www.w3.org/2000/svg}text")
             for span in text if "AI기반" in "".join(text.itertext())}
    assert len(lines) > 1  # it runs over several lines
    texts = ["".join(text.itertext()) for text in roots[1].iter("{http://www.w3.org/2000/svg}text")]
    assert "자세한 내용은 사업 안내 참고\n둘째 줄" in texts  # a line break of the file's
    assert "•" in texts  # a list's mark is no part of the words


async def test_a_deck_s_names_and_links_give_no_markup_and_no_address(runner, tmp_path):
    evil = "&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;&lt;g onload=&quot;x()"
    parts = parts_of(korean_pptx())
    for name in (SLIDE(2), SLIDE(7), CHART):
        parts[name] = re.sub(
            rb'(<p:cNvPr id="\d+" name=")[^"]*"(?: descr="[^"]*")?',
            lambda found: found.group(1) + f'{evil}" descr="{evil}" title="javascript:x()"'.encode(), parts[name])
        parts[name] = parts[name].replace("연구사업".encode(), "&lt;script&gt;".encode())
    parts[CHART] = parts[CHART].replace("국내".encode(), b"&lt;script&gt;alert(2)&lt;/script&gt;")
    parts[rels_of(SLIDE(2))] = parts[rels_of(SLIDE(2))].replace(b"https://example.org/plan", b"javascript:alert(3)")
    answer, roots = await painted(runner, tmp_path, zipped(parts))
    for root in roots:
        nodes = list(root.iter(etree.Element))
        assert not {etree.QName(node).localname for node in nodes} & {"script", "foreignObject", "a"}
        assert not [name for node in nodes for name in node.attrib if etree.QName(name).localname.startswith("on")]
        assert all(address.strip("\"'").startswith(("#", "media/p")) for address in addresses(root))
        assert "javascript:" not in etree.tostring(root, encoding="unicode")
    assert answer["slides"][5]["charts"] == [{"part": CHART, "drawn": True}]
    assert "<script>alert(2)</script>" in words_in(roots[5])


# ---------------------------------------------------------------- charts

ACCENTS = ["#4f81bd", "#c0504d", "#9bbb59"]


def chart_deck(kind: KIND) -> bytes:
    """A deck with one chart of *kind*, two series of four values (a pie one of three)."""
    if kind in (KIND.XY_SCATTER_LINES, KIND.BUBBLE):
        values = BubbleChartData() if kind == KIND.BUBBLE else XyChartData()
        for name, shift in (("가", 0), ("나", 1.5)):
            series = values.add_series(name)
            for x, y, size in ((1, 2, 10), (2.5, 5, 40), (4, 3.5, 20)):
                series.add_data_point(*(x + shift, y + shift, size)[:3 if kind == KIND.BUBBLE else 2])
    else:
        values = CategoryChartData()
        pie = kind in (KIND.PIE, KIND.DOUGHNUT)
        values.categories = ["인건비", "재료비", "장비비"] if pie else ["1분기", "2분기", "3분기", "4분기"]
        values.add_series("국내", (50, 30, 20) if pie else (12.5, 18, 22, 31))
        if not pie:
            values.add_series("해외", (8, 9.5, 14, 17))
    made = Presentation()
    slide = made.slides.add_slide(made.slide_layouts[6])
    slide.shapes.add_chart(kind, Inches(1), Inches(1), Inches(8), Inches(5), values)
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"


def kept(data: bytes, holder: str) -> list[list[float]]:
    """The numbers the chart's part keeps in each c:*holder*, a series at a time."""
    chart = parts_of(data)[next(name for name in parts_of(data) if re.fullmatch(r"ppt/charts/chart\w*\.xml", name))]
    return [[float(value.text) for value in one.iter(f"{C}v")] for one in etree.fromstring(chart).iter(f"{C}{holder}")]


class Drawn:
    """One element of a chart's drawing, in the slide's EMU: its path's points, its box and its words."""

    def __init__(self, node: etree._Element) -> None:
        svg = "{http://www.w3.org/2000/svg}"
        path = node.find(f".//{svg}path")
        a, b, c, d, e, f = (float(one) for one in re.findall(r"-?[\d.]+", path.getparent().get("transform"))[:6])
        self.ops, points = [], []
        for op, numbers in re.findall(r"([MLCZ])([^MLCZ]*)", path.get("d")):
            pairs = [float(one) for one in re.findall(r"-?[\d.]+(?:e-?\d+)?", numbers)]
            points += [(pairs[-2], pairs[-1])] if pairs else []
            self.ops.append(op)
        self.points = [(a * x + c * y + e, b * x + d * y + f) for x, y in points]
        xs, ys = zip(*self.points, strict=True)
        self.left, self.right, self.top, self.bottom = min(xs), max(xs), min(ys), max(ys)
        self.x, self.y = (self.left + self.right) / 2, (self.top + self.bottom) / 2
        self.fill, self.stroke = path.get("fill"), path.get("stroke")
        self.words = "".join("".join(text.itertext()) for text in node.iter(f"{svg}text"))


def chart_of(root: etree._Element) -> list[Drawn]:
    frame = next(node for node in root.iter(etree.Element) if node.get("data-kind") == "chart")
    return [Drawn(node) for node in frame if node.get("data-kind") == "shape"]


def axis(drawn: list[Drawn], place: str) -> object:
    """What a *place* ("x" or "y") of the drawing is worth by its axis labels, as a function."""
    labels = [one for one in drawn if re.fullmatch(r"-?[\d,.]+%?", one.words)]
    # The labels of an upright axis stand under one another, a level one's at one height.
    other = "x" if place == "y" else "y"
    rows = ([one for one in labels if abs(getattr(one, other) - getattr(each, other)) < 10000] for each in labels)
    row = max(rows, key=len)
    ends = [(getattr(one, place), float(one.words.replace(",", "").rstrip("%")) / (100 if "%" in one.words else 1))
            for one in (row[0], row[-1])]
    assert len(row) >= 3
    return lambda at: ends[0][1] + (at - ends[0][0]) * (ends[1][1] - ends[0][1]) / (ends[1][0] - ends[0][0])


def colored(drawn: list[Drawn], color: str, how: str = "fill") -> list[Drawn]:
    return [one for one in drawn if getattr(one, how) == color and not one.words]


async def chart(runner: HostRunner, tmp_path: Path, data: bytes) -> list[Drawn]:
    answer, roots = await painted(runner, tmp_path, data)
    assert [one["drawn"] for slide in answer["slides"] for one in slide["charts"]] == [True]
    return chart_of(roots[0])


def angle(center: tuple[float, float], point: tuple[float, float]) -> float:
    """Degrees clockwise from the top."""
    return math.degrees(math.atan2(point[0] - center[0], center[1] - point[1])) % 360


@pytest.mark.parametrize("kind", [
    KIND.COLUMN_CLUSTERED, KIND.COLUMN_STACKED, KIND.COLUMN_STACKED_100, KIND.BAR_CLUSTERED, KIND.LINE_MARKERS,
    KIND.AREA_STACKED, KIND.PIE, KIND.DOUGHNUT, KIND.XY_SCATTER_LINES, KIND.BUBBLE], ids=lambda kind: kind.name)
async def test_charts_are_drawn_from_their_values(runner, tmp_path, kind):
    data = chart_deck(kind)
    drawn = await chart(runner, tmp_path, data)
    values = kept(data, "yVal" if kind in (KIND.XY_SCATTER_LINES, KIND.BUBBLE) else "val")
    near = pytest.approx
    if kind in (KIND.PIE, KIND.DOUGHNUT):
        slices, end = [colored(drawn, color)[0] for color in ACCENTS], 0.0
        # Where a slice's arc starts and ends. The first is half the pie, so its ends lie across the middle.
        ends = (lambda one: (1, -1)) if kind == KIND.PIE else (lambda one: (0, one.ops.index("L") - 1))
        arcs = [tuple(one.points[at] for at in ends(one)) for one in slices]
        middle = tuple(sum(places) / 2 for places in zip(*arcs[0], strict=True))
        for (first, last), value in zip(arcs, values[0], strict=True):
            for point, turned in ((first, end), (last, end + 360 * value / sum(values[0]))):
                assert math.cos(math.radians(angle(middle, point) - turned)) == near(1, abs=1e-5)
            end += 360 * value / sum(values[0])
        return
    if kind == KIND.BAR_CLUSTERED:
        worth = axis(drawn, "x")
        for series, color in zip(values, ACCENTS, strict=False):
            bars = colored(drawn, color)[:4]
            assert [worth(bar.right) for bar in bars] == near(series, abs=.1)
            assert [worth(bar.left) for bar in bars] == near([0] * 4, abs=.1)
            assert [bar.y for bar in bars] == sorted((bar.y for bar in bars), reverse=True)
        return
    worth = axis(drawn, "y")
    if kind in (KIND.COLUMN_CLUSTERED, KIND.COLUMN_STACKED, KIND.COLUMN_STACKED_100):
        below = [0.0] * 4
        for series, color in zip(values, ACCENTS, strict=False):
            if kind == KIND.COLUMN_STACKED_100:
                series = [value / (values[0][at] + values[1][at]) for at, value in enumerate(series)]
            bars = colored(drawn, color)[:4]
            assert [worth(bar.bottom) for bar in bars] == near(below, abs=.1)
            tops = [low + value for low, value in zip(below, series, strict=True)]
            assert [worth(bar.top) for bar in bars] == near(tops, abs=.003 if kind == KIND.COLUMN_STACKED_100 else .1)
            assert [bar.x for bar in bars] == sorted(bar.x for bar in bars)
            below = below if kind == KIND.COLUMN_CLUSTERED else tops
        names = [next(one for one in drawn if one.words == f"{quarter}분기") for quarter in range(1, 5)]
        bars = [colored(drawn, color)[:4] for color in ACCENTS[:2]]
        middles = [(one.left + two.right) / 2 for one, two in zip(*bars, strict=True)]
        assert middles == near([name.x for name in names], abs=20000)
    elif kind == KIND.AREA_STACKED:
        below = [0.0] * 4
        for series, color in zip(values, ACCENTS, strict=False):
            area = colored(drawn, color)[0]
            tops = [low + value for low, value in zip(below, series, strict=True)]
            assert [worth(y) for _, y in area.points] == near([*tops, *reversed(below)], abs=.1)
            below = tops
    elif kind == KIND.BUBBLE:
        across, sizes = axis(drawn, "x"), kept(data, "bubbleSize")
        for series, xs, size, color in zip(values, kept(data, "xVal"), sizes, ACCENTS, strict=False):
            bubbles = colored(drawn, color)[:3]
            assert [worth(one.y) for one in bubbles] == near(series, abs=.05)
            assert [across(one.x) for one in bubbles] == near(xs, abs=.05)
            widths = [one.right - one.left for one in bubbles]
            assert [(one / max(widths)) ** 2 for one in widths] == near([one / max(size) for one in size], abs=.01)
    else:
        for at, (series, color) in enumerate(zip(values, ACCENTS, strict=False)):
            line = next(one for one in colored(drawn, color, "stroke") if len(one.points) == len(series))
            assert [worth(y) for _, y in line.points] == near(series, abs=.1)
            if kind == KIND.XY_SCATTER_LINES:
                across = axis(drawn, "x")
                assert [across(x) for x, _ in line.points] == near(kept(data, "xVal")[at], abs=.05)


async def test_a_chart_s_words_are_its_title_legend_axes_and_labels(runner, tmp_path):
    made = Presentation(io.BytesIO(chart_deck(KIND.COLUMN_CLUSTERED)))
    one = made.slides[0].shapes[0].chart
    one.has_title = one.has_legend = one.value_axis.has_title = True
    one.chart_title.text_frame.text, one.value_axis.axis_title.text_frame.text = "분기별 매출", "억 원"
    one.plots[0].has_data_labels = True
    one.plots[0].data_labels.number_format, one.plots[0].data_labels.number_format_is_linked = '#,##0.0"억"', False
    out = io.BytesIO()
    made.save(out)
    words = [one.words for one in await chart(runner, tmp_path, out.getvalue())]
    for said in ("분기별 매출", "억 원", "국내", "해외", "1분기", "4분기", "12.5억", "31.0억", "17.0억", "0", "30"):
        assert words.count(said) == 1, said


def _swap(old: str, new: str):
    return lambda xml: re.sub(old, new, xml, count=1, flags=re.S)


# What is not surely drawn as PowerPoint draws it: each a change of a chart that is drawn without it.
NOT_DRAWN = {
    "combination": (KIND.COLUMN_CLUSTERED, lambda xml: _swap(
        r"(<c:barChart>.*?</c:barChart>)", lambda found: found.group(1) + '<c:lineChart><c:grouping val="standard"/>'
        '<c:varyColors val="0"/>' + re.search(r"<c:ser>.*?</c:ser>", found.group(1), re.S).group(0)
        + "".join(re.findall(r"<c:axId [^>]*/>", found.group(1))) + "</c:lineChart>")(xml)),
    "secondary axis": (KIND.COLUMN_CLUSTERED, _swap(r"(<c:valAx>.*?</c:valAx>)", r"\1\1")),
    "log scale": (KIND.COLUMN_CLUSTERED, _swap(r"(<c:valAx>.*?)<c:scaling(?:/>|>.*?</c:scaling>)",
                                               r'\1<c:scaling><c:logBase val="10"/></c:scaling>')),
    "date axis": (KIND.LINE_MARKERS, lambda xml: xml.replace("c:catAx>", "c:dateAx>")),
    "trend line": (KIND.XY_SCATTER_LINES, _swap(
        r"<c:xVal>", '<c:trendline><c:trendlineType val="linear"/></c:trendline><c:xVal>')),
    "error bars": (KIND.COLUMN_CLUSTERED, _swap(
        r"<c:cat>", '<c:errBars><c:errBarType val="both"/></c:errBars><c:cat>')),
    "3D": (KIND.COLUMN_CLUSTERED, lambda xml: xml.replace("c:barChart>", "c:bar3DChart>")),
    "display units": (KIND.COLUMN_CLUSTERED, _swap(
        r"</c:valAx>", '<c:dispUnits><c:builtInUnit val="thousands"/></c:dispUnits></c:valAx>')),
    "an element not known": (KIND.PIE, _swap(r"<c:dPt>|<c:cat>", r"<c:newThing/>\g<0>")),
    "a number format not known": (KIND.COLUMN_CLUSTERED, _swap(
        r"(<c:valAx>.*?)(<c:majorTickMark)", r'\1<c:numFmt formatCode="# ?/?" sourceLinked="0"/>\2')),
    "a number format that rounds the axis": (KIND.COLUMN_CLUSTERED, lambda xml: re.sub(
        r"<c:v>([\d.]+)</c:v>", lambda found: f"<c:v>{float(found.group(1)) / 1000}</c:v>", xml).replace(
        "<c:formatCode>General<", "<c:formatCode>0.0<")),
    "a value that is an error": (KIND.COLUMN_CLUSTERED, _swap(r"<c:v>12.5</c:v>", "<c:v>#N/A</c:v>")),
    "a line that may be smooth": (KIND.LINE_MARKERS, lambda xml: xml.replace('<c:smooth val="0"/>', "")),
    "a smooth line": (KIND.LINE_MARKERS, _swap('<c:smooth val="0"/>', '<c:smooth val="1"/>')),
    "a 3D bubble": (KIND.BUBBLE, _swap(r'<c:bubble3D val="0"/>', '<c:bubble3D val="1"/>')),
    "a title without words": (KIND.COLUMN_CLUSTERED, _swap(
        r'<c:autoTitleDeleted val="[01]"/>', '<c:title><c:overlay val="0"/></c:title><c:autoTitleDeleted val="0"/>')),
    "a point out of its axis": (KIND.LINE_MARKERS, _swap(
        r"(<c:valAx>.*?)<c:scaling(?:/>|>.*?</c:scaling>)",
        r'\1<c:scaling><c:max val="20"/><c:min val="0"/></c:scaling>')),
}


@pytest.mark.parametrize("what", ["radar", *NOT_DRAWN])
async def test_a_chart_not_surely_known_stays_a_box(runner, tmp_path, what):
    if what == "radar":
        data = chart_deck(KIND.RADAR_FILLED)
    else:
        kind, change = NOT_DRAWN[what]
        whole = chart_deck(kind)
        part = next(name for name in parts_of(whole) if re.fullmatch(r"ppt/charts/chart\w*\.xml", name))
        assert (await painted(runner, tmp_path, whole))[0]["slides"][0]["charts"][0]["drawn"]
        data = with_part(whole, part, change)
        etree.fromstring(parts_of(data)[part])
    answer, roots = await painted(runner, tmp_path, data)
    assert [one["drawn"] for one in answer["slides"][0]["charts"]] == [False]
    assert words_in(roots[0]) == ""


async def test_the_chart_hook_is_still_there(runner, tmp_path):
    """The hook is marked internal in the pinned core: were it gone, the painter would not be asked."""
    lock = json.loads((Path(__file__).parents[1] / "editors" / "package-lock.json").read_text("utf-8"))["packages"]
    assert _packages()[CORE]["version"] == lock[f"node_modules/{CORE}"]["version"]
    assert "installDrawingRenderers" in (Path(BUNDLE) / "host" / "host.mjs").read_text("utf-8")
    answer, _ = await painted(runner, tmp_path, korean_pptx())
    assert [slide["charts"] for slide in answer["slides"] if slide["charts"]] == [[{"part": CHART, "drawn": True}]]


