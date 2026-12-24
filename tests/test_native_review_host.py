"""The review of a received file through the editors' headless hosts: its tracked changes and its
comments listed with the blocks `read` names, changes proposed and decided and comments written in
one batch, and a picture replaced in the Word editor.

The hosts' own exports are read back here. What html-mcp writes of them is the splicer's: the tests
marked `needs_marks` save through it, and are skipped while it does not take marks and comments yet."""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from PIL import Image  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402

from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.native.host import HostRefused, HostRunner  # noqa: E402
from html_mcp_web.project_server import SharedProjectServer  # noqa: E402
from html_mcp_web.received import registry  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.save import splice_package  # noqa: E402
from tests.html_chrome import launch, needs_browser  # noqa: E402
from tests.native import BUNDLE, NODE, needs_editors  # noqa: E402
from tests.received import (  # noqa: E402
    WORD_DECLARATION, WORD_NAMESPACES, entries, hangul_sample, word_docx, word_sample, zip_report)
from tests.test_browser import available_port  # noqa: E402
from tests.test_native_apps import Held, held  # noqa: E402, F401
from tests.test_native_host import received, rewritten  # noqa: E402

MAIN = "word/document.xml"
needs_marks = pytest.mark.skipif(not hasattr(registry, "merge_comments"),
                                 reason="the splicer that writes marks and comments (native-review) required")
KIM = 'w:author="김검토" w:date="2026-12-20T09:00:00Z"'
LEE = 'w:author="이작성" w:date="2026-12-21T09:00:00Z"'
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WORD_PARTS = "application/vnd.openxmlformats-officedocument.wordprocessingml."


def r(text: str, tag: str = "w:t") -> str:
    return f'<w:r><{tag} xml:space="preserve">{text}</{tag}></w:r>'


def p(body: str, props: str = "") -> str:
    return f"<w:p>{props and f'<w:pPr>{props}</w:pPr>'}{body}</w:p>"


def ins(number: int, text: str, who: str = KIM) -> str:
    return f'<w:ins w:id="{number}" {who}>{r(text)}</w:ins>'


def gone(number: int, text: str, who: str = KIM) -> str:
    return f'<w:del w:id="{number}" {who}>{r(text, "w:delText")}</w:del>'


def commented(number: int, text: str) -> str:
    return (f'<w:commentRangeStart w:id="{number}"/>{r(text)}<w:commentRangeEnd w:id="{number}"/>'
            f'<w:r><w:commentReference w:id="{number}"/></w:r>')


def move(kind: str, number: int, text: str) -> str:
    return (f'<w:move{kind}RangeStart w:id="{number}" w:name="move1" {KIM}/><w:move{kind} w:id="{number + 1}" {KIM}>'
            f'{r(text)}</w:move{kind}><w:move{kind}RangeEnd w:id="{number}"/>')


def cell(text: str) -> str:
    return f'<w:tc><w:tcPr><w:tcW w:w="4500" w:type="dxa"/></w:tcPr>{p(text)}</w:tc>'


TABLE = ('<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/></w:tblPr><w:tblGrid><w:gridCol w:w="4500"/><w:gridCol w:w="4500"/>'
         f'</w:tblGrid><w:tr>{cell(r("항목"))}{cell(r("금액"))}</w:tr><w:tr><w:trPr><w:ins w:id="113" {KIM}/></w:trPr>'
         f'{cell(ins(114, "새 행"))}{cell(ins(115, "100"))}</w:tr></w:tbl>')
REVIEWED = [
    p(r("검토가 없는 첫 문단이다.")),
    p(r("사업의 목표는 ") + gone(101, "연구") + ins(102, "산학 연구") + r(" 기반을 넓히는 것이다.")),
    p(r("예산은 ") + ins(103, "모두 ", LEE) + r("삼억 원이다.")),
    p(gone(105, "지워질 문단이다."), f'<w:rPr><w:del w:id="104" {KIM}/></w:rPr>'),
    p(ins(107, "새로 들어온 문단이다."), f'<w:rPr><w:ins w:id="106" {KIM}/></w:rPr>'),
    p(r("서식이 ") + f'<w:r><w:rPr><w:b/><w:rPrChange w:id="108" {KIM}><w:rPr/></w:rPrChange></w:rPr><w:t>굵게</w:t></w:r>'
      + r(" 바뀐 글이다.")),
    p(move("From", 109, "옮긴 문장이다.") + r("옮기기 앞 자리.")),
    p(r("옮긴 뒤 자리. ") + move("To", 111, "옮긴 문장이다.")),
    p(r("이 문단의 ") + commented(1, "성과 지표") + r("를 다시 본다.")),
    p(commented(3, "끝난 의견이 달린 문단이다.")),
    TABLE,
    p(r("마지막 문단이다."))]


def with_parts(data: bytes, parts: dict[str, tuple[str, str]], types: dict[str, str]) -> bytes:
    """*data* with *parts* ({name: (relationship type, XML)}) added beside the main document."""
    data = rewritten(data, "[Content_Types].xml", lambda text: text.replace("</Types>", "".join(
        f'<Override PartName="/word/{name}" ContentType="{types[name]}"/>' for name in parts) + "</Types>"))
    data = rewritten(data, "word/_rels/document.xml.rels", lambda text: text.replace("</Relationships>", "".join(
        f'<Relationship Id="rId9{number}" Type="{kind}" Target="{name}"/>' for number, (name, (kind, _)) in enumerate(parts.items()))
        + "</Relationships>"))
    out = io.BytesIO(data)
    with zipfile.ZipFile(out, "a") as archive:
        for name, (_, xml) in parts.items():
            archive.writestr(f"word/{name}", WORD_DECLARATION + xml)
    return out.getvalue()


def review_docx(body: list[str] = REVIEWED, *, author: str = "김검토", text: str = "지표를 숫자로 써 주세요", settings: str = "", **more) -> bytes:
    """A Word file under review: each kind of tracked change, a comment with a reply, a resolved comment.
    *author* wrote the first comment, *text* is what it says; *settings* go into word/settings.xml."""
    def comment(number: int, who: str, words: str) -> str:
        return (f'<w:comment w:id="{number}" w:author="{who}" w:date="2026-12-20T10:0{number}:00Z" w:initials="{who[0]}">'
                f'<w:p w14:paraId="0000005{number}" w14:textId="77777777">{r(words)}</w:p></w:comment>')
    comments = comment(1, author, text) + comment(2, "이작성", "네, 고치겠습니다") + comment(3, "김검토", "확인했습니다")
    threads = ('<w15:commentEx w15:paraId="00000051" w15:done="0"/><w15:commentEx w15:paraId="00000052" w15:paraIdParent="00000051" '
               'w15:done="0"/><w15:commentEx w15:paraId="00000053" w15:done="1"/>')
    parts = {"comments.xml": (f"{OFFICE}/comments", f"<w:comments {WORD_NAMESPACES}>{comments}</w:comments>"),
             "commentsExtended.xml": ("http://schemas.microsoft.com/office/2011/relationships/commentsExtended",
                                      f"<w15:commentsEx {WORD_NAMESPACES}>{threads}</w15:commentsEx>")}
    if settings:
        parts["settings.xml"] = (f"{OFFICE}/settings", f"<w:settings {WORD_NAMESPACES}>{settings}</w:settings>")
    # The reply stands on the words of the comment it answers.
    main = "".join(body).replace('<w:commentRangeStart w:id="1"/>', '<w:commentRangeStart w:id="1"/><w:commentRangeStart w:id="2"/>').replace(
        '<w:r><w:commentReference w:id="1"/></w:r>', '<w:r><w:commentReference w:id="1"/></w:r><w:commentRangeEnd w:id="2"/>'
        '<w:r><w:commentReference w:id="2"/></w:r>')
    return with_parts(word_docx(main, **more), parts, {name: f"{WORD_PARTS}{name.removesuffix('.xml')}+xml" for name in parts})


@pytest.fixture
def runner() -> HostRunner:
    return HostRunner(NODE, BUNDLE)


async def review(runner: HostRunner, tmp_path: Path, data: bytes, fmt: str = "docx") -> dict:
    return await runner._result({"do": "review", "file": str(received(tmp_path, data, fmt)), "format": fmt})


async def exported(runner: HostRunner, tmp_path: Path, data: bytes, ops: list[dict], fmt: str = "docx", **job) -> bytes:
    """What the editor writes after *ops* on *data* (n1)."""
    path = received(tmp_path, data, fmt)
    await runner._result({"do": "edit", "file": str(path), "format": fmt, "ops": ops, "n0": str(tmp_path / "n0"),
                          "n1": str(tmp_path / "n1"), **job})
    return (tmp_path / "n1").read_bytes()


async def refused(runner: HostRunner, tmp_path: Path, data: bytes, ops: list[dict], fmt: str = "docx") -> str:
    """Why the host refuses *ops*, having written nothing."""
    for name in ("n0", "n1"):
        (tmp_path / name).unlink(missing_ok=True)
    with pytest.raises(HostRefused) as info:
        await exported(runner, tmp_path, data, ops, fmt)
    assert not list(tmp_path.glob("n[01]*"))
    return str(info.value)


def main_of(data: bytes) -> str:
    return entries(data)[MAIN][1].decode()


def marks(data: bytes) -> list[str]:
    """The tracked changes the main document's XML holds: each tag with its w:id, sorted."""
    return sorted(f"{tag}{number}" for tag, number in re.findall(
        r'<w:(ins|del|moveFrom|moveTo|rPrChange)\b[^>]*?w:id="(\d+)"', main_of(data)))


def shape(change: dict) -> tuple:
    return change["kind"], change["block"], change["before"], change["after"]


CHANGES = [
    ("replace", "b1", "연구", "산학 연구"), ("insert", "b2", "", "모두 "), ("delete", "b3", "지워질 문단이다.", ""),
    ("insert", "b4", "", "새로 들어온 문단이다."), ("format", "b5", "굵게", "굵게"), ("move", "b6", "옮긴 문장이다.", "옮긴 문장이다."),
    ("insert", "t10.r1.c0.p0", "", "새 행 | 100")]


@needs_editors
async def test_review_lists_changes_and_comments_with_their_blocks(runner, tmp_path):
    data = review_docx()
    listed = await review(runner, tmp_path, data)
    assert [shape(change) for change in listed["changes"]] == CHANGES
    assert [change["id"] for change in listed["changes"]] == [f"k{number}" for number in range(len(CHANGES))]
    assert {change["author"] for change in listed["changes"]} == {"김검토", "이작성"}
    assert listed["changes"][1]["author"] == "이작성" and listed["changes"][1]["date"] == "2026-12-21T09:00:00Z"
    assert all(change["decidable"] for change in listed["changes"]) and listed["tracking"] is False
    # The refs are those of the lines `read` gives.
    lines = (await runner.read(received(tmp_path, data, "docx"), "docx", None, None))["text"].splitlines()
    read = {line.split()[0]: line for line in lines}
    for change in listed["changes"]:
        assert (change["after"] or change["before"]).split(" | ")[0].strip() in read[change["block"]]
    first, resolved = listed["comments"]
    assert first == {"id": "m0", "author": "김검토", "date": "2026-12-20T10:01:00Z", "text": "지표를 숫자로 써 주세요", "resolved": False,
                     "block": "b8", "quote": "성과 지표",
                     "replies": [{"id": "m1", "author": "이작성", "date": "2026-12-20T10:02:00Z", "text": "네, 고치겠습니다"}]}
    assert (resolved["id"], resolved["resolved"], resolved["block"], resolved["replies"]) == ("m2", True, "b9", [])


@needs_editors
async def test_review_reads_headers_and_notes_and_whether_tracking_is_on(runner, tmp_path):
    data = review_docx(settings="<w:trackRevisions/>", header=p(r("머리") + ins(120, " 새 머리")))
    listed = await review(runner, tmp_path, data)
    assert listed["tracking"] is True
    assert shape(listed["changes"][0]) == ("insert", "h0.p0", "", " 새 머리")
    assert [shape(change) for change in listed["changes"][1:]] == CHANGES
    assert not re.search(r"<w:ins\b", entries(await exported(runner, tmp_path, data, [
        {"op": "decide_changes", "changes": "all", "accept": True}]))["word/header1.xml"][1].decode())
    off = await review(runner, tmp_path, review_docx(settings='<w:trackRevisions w:val="0"/>'))
    assert off["tracking"] is False
    note = with_parts(word_docx(p(r("본문") + '<w:r><w:footnoteReference w:id="2"/></w:r>')), {"footnotes.xml": (
        f"{OFFICE}/footnotes", f'<w:footnotes {WORD_NAMESPACES}><w:footnote w:id="2">{p(r("각주") + ins(3, " 새 각주"))}'
        "</w:footnote></w:footnotes>")}, {"footnotes.xml": f"{WORD_PARTS}footnotes+xml"})
    assert [shape(change) for change in (await review(runner, tmp_path, note))["changes"]] == [("insert", None, "", " 새 각주")]


@needs_editors
@pytest.mark.parametrize("accept", [True, False], ids=["accept", "reject"])
async def test_a_replacement_is_decided_as_one(runner, tmp_path, accept):
    data = review_docx()
    decided = await exported(runner, tmp_path, data, [{"op": "decide_changes", "changes": ["k0"], "accept": accept}])
    assert set(marks(data)) - set(marks(decided)) == {"del101", "ins102"}
    left = await review(runner, tmp_path, decided)
    assert [shape(change) for change in left["changes"]] == CHANGES[1:]
    text = (await runner.read(received(tmp_path, decided, "docx"), "docx", None, "1"))["text"]
    assert text == f"b1 ¶ 사업의 목표는 {'산학 연구' if accept else '연구'} 기반을 넓히는 것이다."


@needs_editors
@pytest.mark.parametrize("accept", [True, False], ids=["accept", "reject"])
async def test_all_changes_are_decided_and_later_operations_find_their_blocks(runner, tmp_path, accept):
    data = review_docx()
    path = received(tmp_path, data, "docx")
    answer = await runner.edit(path, "docx", [
        {"op": "decide_changes", "changes": "all", "accept": accept},
        {"op": "replace_text", "block": "b11", "find": "마지막", "with": "맨 끝"},
        {"op": "set_cell", "cell": "t10.r0.c1", "text": "값"},
        {"op": "insert_paragraph", "after": "b11", "text": "덧붙인 문단"}], tmp_path)
    decided = answer["n1"].read_bytes()
    assert marks(decided) == [] and (await review(runner, tmp_path, decided))["changes"] == []
    lines = (await runner.read(received(tmp_path, decided, "docx"), "docx", None, None))["text"].splitlines()
    assert ("지워질" in "".join(lines)) is not accept and ("새로 들어온" in "".join(lines)) is accept
    assert ("새 행" in "".join(lines)) is accept
    named = {ref: line for ref, line in ((line.split()[0], line) for line in lines)}
    assert named["b10"] == "b10 ¶ 맨 끝 문단이다." and named["b11"] == "b11 ¶ 덧붙인 문단" and named["t9.r0.c1.p0"].endswith("값")
    assert {"b10", "b11", "t9"} <= set(answer["blocks"]) and "b0" not in answer["blocks"]


@needs_editors
async def test_a_block_a_decision_took_is_gone_for_the_operations_after_it(runner, tmp_path):
    said = await refused(runner, tmp_path, review_docx(), [
        {"op": "decide_changes", "changes": ["k2"], "accept": True}, {"op": "set_text", "block": "b3", "text": "x"}])
    assert said == "op 2 (set_text b3): op 1 deleted it"


@needs_editors
@pytest.mark.parametrize("accept", [True, False], ids=["accept", "reject"])
async def test_each_change_is_decided_alone_and_leaves_the_others(runner, tmp_path, accept):
    # The editor gives other changes new names after some decisions (a row's); each is still found.
    data = review_docx()
    for number in range(len(CHANGES)):
        rest = [f"k{other}" for other in range(len(CHANGES)) if other != number]
        one = await exported(runner, tmp_path, data, [{"op": "decide_changes", "changes": [f"k{number}"], "accept": accept}])
        left = (await review(runner, tmp_path, one))["changes"]
        assert [(change["kind"], change["before"], change["after"]) for change in left] == [
            (kind, before, after) for other, (kind, _, before, after) in enumerate(CHANGES) if other != number]
        both = await exported(runner, tmp_path, data, [{"op": "decide_changes", "changes": [f"k{number}"], "accept": accept},
                                                       {"op": "decide_changes", "changes": rest, "accept": not accept}])
        words = main_of(both)
        assert marks(both) == [] and ("산학 연구" in words) is (accept if number == 0 else not accept)
        assert ("새 행" in words) is (accept if number == 6 else not accept)


@needs_editors
async def test_changes_are_decided_before_the_file_is_edited(runner, tmp_path):
    said = await refused(runner, tmp_path, review_docx(), [
        {"op": "delete_block", "block": "b0"}, {"op": "decide_changes", "changes": ["k2"], "accept": True}])
    assert said == "op 2 (decide_changes k2): decide changes before the other operations of the batch"


@needs_editors
async def test_a_change_id_of_another_revision_is_refused(runner, tmp_path):
    data = review_docx()
    for wanted in (["k99"], ["k0", "k99"]):
        said = await refused(runner, tmp_path, data, [{"op": "decide_changes", "changes": wanted, "accept": True}])
        assert said == f"op 1 (decide_changes {', '.join(wanted)}): there is no change k99 in this file"
    said = await refused(runner, tmp_path, data, [{"op": "reply_in_file", "comment": "m9", "text": "x"}])
    assert said == "op 1 (reply_in_file m9): there is no comment m9 in this file"
    twice = [{"op": "decide_changes", "changes": ["k1"], "accept": True}] * 2
    assert await refused(runner, tmp_path, data, twice) == "op 2 (decide_changes k1): op 1 decided k1"
    for wrong in ([], ["b1"], "k1", None):
        assert "op 1 (decide_changes" in await refused(runner, tmp_path, data, [{"op": "decide_changes", "changes": wrong, "accept": True}])


@needs_editors
async def test_a_change_the_editor_cannot_decide_is_marked_and_refused_whole(runner, tmp_path):
    locked = (f'<w:sdt><w:sdtPr><w:lock w:val="contentLocked"/></w:sdtPr><w:sdtContent>{p(r("잠긴 글 ") + gone(7, "지움"))}'
              "</w:sdtContent></w:sdt>")
    data = word_docx(p(r("앞 ") + ins(6, "더함")) + locked + p(r("끝")))
    listed = (await review(runner, tmp_path, data))["changes"]
    assert [(change["id"], change["decidable"]) for change in listed] == [("k0", True), ("k1", False)]
    # Beside a tracked row too, whose decision gives other changes new names.
    kept = await review(runner, tmp_path, word_docx("".join(REVIEWED[:5]) + locked + "".join(REVIEWED[5:])))
    assert [change["decidable"] for change in kept["changes"]] == [True] * 4 + [False] + [True] * 3
    for wanted in ("all", ["k0", "k1"]):
        said = await refused(runner, tmp_path, data, [{"op": "decide_changes", "changes": wanted, "accept": True}])
        assert said.startswith("op 1 (decide_changes") and "k1 cannot be decided" in said


@needs_editors
async def test_a_decision_that_takes_another_change_along_is_refused(runner, tmp_path):
    # Kim added words that Lee struck out again: to reject the first is to take the second.
    nested = f'<w:ins w:id="8" {KIM}>{r("넣은 ")}{gone(9, "말", LEE)}</w:ins>'
    data = word_docx(p(r("앞 ") + nested + r(" 뒤")))
    assert [change["kind"] for change in (await review(runner, tmp_path, data))["changes"]] == ["insert", "delete"]
    said = await refused(runner, tmp_path, data, [{"op": "decide_changes", "changes": ["k0"], "accept": False}])
    assert "k1 would be decided along with it" in said
    both = await exported(runner, tmp_path, data, [{"op": "decide_changes", "changes": ["k0", "k1"], "accept": False}])
    assert marks(both) == []


def box(number: int, inner: str) -> str:
    """A floating text box holding *inner*, with the copy older programs read."""
    shape = ('<wps:wsp><wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1800000" cy="720000"/></a:xfrm>'
             f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></wps:spPr><wps:txbx><w:txbxContent>{inner}</w:txbxContent></wps:txbx><wps:bodyPr/></wps:wsp>')
    uri = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
    return (f'<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="1800000" cy="720000"/><wp:docPr id="{number}" name="box{number}"/><wp:cNvGraphicFramePr/>'
            f'<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData uri="{uri}">'
            f'{shape.replace("<wps:wsp>", f"""<wps:wsp xmlns:wps="{uri}">""")}</a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice>'
            f'<mc:Fallback><w:pict><v:shape id="s{number}" type="#_x0000_t202" style="width:100pt;height:50pt"><v:textbox><w:txbxContent>{inner}'
            '</w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r>')


@needs_editors
async def test_a_change_in_a_text_box_is_listed_and_left_to_word(runner, tmp_path):
    data = word_docx(p(r("앞 ") + ins(1, "본문 더함") + box(5, p(r("상자 ") + ins(2, "더함")))) + p(r("끝")))
    listed = (await review(runner, tmp_path, data))["changes"]
    assert [(*shape(change), change["decidable"]) for change in listed] == [
        ("insert", "b0", "", "본문 더함", True), ("insert", None, "", "더함", False)]
    said = await refused(runner, tmp_path, data, [{"op": "decide_changes", "changes": "all", "accept": True}])
    assert said == "op 1 (decide_changes all): k1 cannot be decided here, as it stands in a text box"
    decided = await exported(runner, tmp_path, data, [{"op": "decide_changes", "changes": ["k0"], "accept": True}])
    assert [shape(change) for change in (await review(runner, tmp_path, decided))["changes"]] == [("insert", None, "", "더함")]


@needs_editors
@pytest.mark.parametrize("unnamed", [
    f'<w:r><w:rPr><w:ins w:id="60" {KIM}/></w:rPr><w:t>글</w:t></w:r>',
    f'<w:customXmlInsRangeStart w:id="60" {KIM}/>{r("글")}<w:customXmlInsRangeEnd w:id="60"/>'], ids=["run", "customXml"])
async def test_a_change_the_editor_does_not_name_stops_a_decision_of_all(runner, tmp_path, unnamed):
    data = word_docx(p(r("앞 ") + ins(1, "더함")) + p(unnamed))
    assert len((await review(runner, tmp_path, data))["changes"]) == 1
    said = await refused(runner, tmp_path, data, [{"op": "decide_changes", "changes": "all", "accept": True}])
    assert said == "op 1 (decide_changes all): the file holds a tracked change the editor does not name; decide the others by their ids"
    one = await exported(runner, tmp_path, data, [{"op": "decide_changes", "changes": ["k0"], "accept": True}])
    assert (await review(runner, tmp_path, one))["changes"] == [] and 'w:id="60"' in main_of(one)


@needs_editors
async def test_proposals_are_tracked_changes_by_the_agent(runner, tmp_path):
    data = review_docx()
    proposed = await exported(runner, tmp_path, data, [
        {"op": "propose_replace", "block": "b0", "find": "검토", "with": "심사"},
        {"op": "propose_delete", "block": "b0", "find": "첫 "},
        {"op": "propose_insert", "block": "b11", "text": " 여기까지."},
        {"op": "propose_delete", "block": "t10.r0.c0.p0"}])
    mine = [change for change in (await review(runner, tmp_path, proposed))["changes"] if change["author"] == "Agent"]
    assert [shape(change) for change in mine] == [("replace", "b0", "검토", "심사"), ("delete", "b0", "첫 ", ""),
                                                  ("delete", "t10.r0.c0.p0", "항목", ""), ("insert", "b11", "", " 여기까지.")]
    assert all(change["decidable"] and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", change["date"]) for change in mine)
    # Words another change already covers stay that change's.
    said = await refused(runner, tmp_path, data, [{"op": "propose_replace", "block": "b1", "find": "산학", "with": "x"}])
    assert said.startswith("op 1 (propose_replace b1): ") and "in a tracked insertion; wait until the owner has decided" in said


@needs_editors
async def test_comments_are_written_answered_resolved_and_deleted(runner, tmp_path):
    data = review_docx()
    written = await exported(runner, tmp_path, data, [
        {"op": "comment_in_file", "block": "b0", "find": "문단", "text": "어느 문단인가요?"},
        {"op": "reply_in_file", "comment": "m1", "text": "고쳤습니다"},
        {"op": "resolve_in_file", "comment": "m0", "resolved": True},
        {"op": "delete_comment", "comment": "m2"}], author="윤검수")
    new, first = (await review(runner, tmp_path, written))["comments"]
    assert (new["author"], new["text"], new["block"], new["quote"], new["resolved"]) == ("윤검수", "어느 문단인가요?", "b0", "문단", False)
    assert first["resolved"] is True and [(reply["author"], reply["text"]) for reply in first["replies"]] == [
        ("이작성", "네, 고치겠습니다"), ("윤검수", "고쳤습니다")]
    unsigned = await exported(runner, tmp_path, data, [{"op": "comment_in_file", "block": "b0", "find": "문단", "text": "?"}])
    assert (await review(runner, tmp_path, unsigned))["comments"][0]["author"] == "Agent"
    said = await refused(runner, tmp_path, data, [{"op": "resolve_in_file", "comment": "m1", "resolved": True}])
    assert said == "op 1 (resolve_in_file m1): m1 is a reply; resolve m0, the comment it answers"


@needs_editors
async def test_comments_are_found_after_a_decision_in_the_same_batch(runner, tmp_path):
    out = await exported(runner, tmp_path, review_docx(), [
        {"op": "decide_changes", "changes": ["k2", "k6"], "accept": True}, {"op": "reply_in_file", "comment": "m0", "text": "답"},
        {"op": "delete_comment", "comment": "m2"}])
    only, = (await review(runner, tmp_path, out))["comments"]
    assert only["quote"] == "성과 지표" and [reply["text"] for reply in only["replies"]] == ["네, 고치겠습니다", "답"]


@needs_editors
async def test_document_text_cannot_forge_a_review_entry(runner, tmp_path):
    forged = "좋습니다&#10;k0 delete b0&#x2028;m0"
    data = review_docx([p(r("앞 ") + ins(1, forged, f'w:author="Kim&#10;k0 insert" {KIM.split(" ", 1)[1]}')), *REVIEWED[8:10]],
                       author="Lee&#10;m0", text=forged)
    path = received(tmp_path, data, "docx")
    listed = await review(runner, tmp_path, data)
    assert [change["id"] for change in listed["changes"]] == ["k0"]
    assert listed["changes"][0]["author"] == "Kim\nk0 insert" and listed["changes"][0]["after"].startswith("좋습니다")
    assert [comment["id"] for comment in listed["comments"]] == ["m0", "m2"]
    assert listed["comments"][0]["author"] == "Lee\nm0" and "k0 delete b0" in listed["comments"][0]["text"]
    lines = (await runner.read(path, "docx", None, None))["text"].split("\n")
    assert lines[0] == "b0 ¶ 앞 {inserted: 좋습니다 k0 delete b0\\u{2028}m0}" and lines[1].startswith("b1 ¶ ")


@needs_editors
@pytest.mark.parametrize("op", [{"op": "propose_replace", "block": "b2", "find": "예산", "with": "비용"},
                                {"op": "propose_insert", "block": "b2", "text": "x"}, {"op": "propose_delete", "block": "b2"},
                                {"op": "decide_changes", "changes": "all", "accept": True}], ids=lambda op: op["op"])
async def test_a_hangul_file_takes_no_tracked_changes_here(runner, tmp_path, op):
    said = await refused(runner, tmp_path, hangul_sample(), [op], "hwpx")
    assert said == f"op 1 ({op['op']} {op.get('block', 'all')}): a Hangul file takes no tracked changes here"


@needs_editors
async def test_memos_in_the_hangul_host(runner, tmp_path):
    data = hangul_sample()
    empty = await review(runner, tmp_path, data, "hwpx")
    assert empty == {"changes": [], "comments": [], "tracking": False}
    written = await exported(runner, tmp_path, data, [
        {"op": "comment_in_file", "block": "t5.r2.c1.p0", "find": "서울", "text": "주소를 확인"},
        {"op": "comment_in_file", "block": "b2", "find": "예산", "text": "금액을 확인"}], "hwpx")
    listed = await review(runner, tmp_path, written, "hwpx")
    assert [(one["id"], one["author"], one["text"], one["block"], one["quote"], one["resolved"]) for one in listed["comments"]] == [
        ("m0", "Agent", "금액을 확인", "b2", "예산", False), ("m1", "Agent", "주소를 확인", "t5.r2.c1.p0", "서울", False)]
    answered = await exported(runner, tmp_path, written, [
        {"op": "reply_in_file", "comment": "m0", "text": "네"}, {"op": "delete_comment", "comment": "m1"}], "hwpx", author="윤검수")
    left, = (await review(runner, tmp_path, answered, "hwpx"))["comments"]
    assert left["text"] == "금액을 확인" and [(one["author"], one["text"]) for one in left["replies"]] == [("윤검수", "네")]
    said = await refused(runner, tmp_path, written, [{"op": "comment_in_file", "block": "b2", "find": "예산 검토", "text": "x"}], "hwpx")
    assert said == "op 1 (comment_in_file b2): these words already carry a memo"
    said = await refused(runner, tmp_path, data, [{"op": "comment_in_file", "block": "h0.p0", "find": "머리말", "text": "x"}], "hwpx")
    assert said == "op 1 (comment_in_file h0.p0): Hangul puts no memo in a header or footer"
    said = await refused(runner, tmp_path, written, [{"op": "resolve_in_file", "comment": "m0", "resolved": True}], "hwpx")
    assert said == "op 1 (resolve_in_file m0): a Hangul memo cannot be resolved; answer or delete it"


def picture(kind: str) -> bytes:
    """A blue picture of *kind* (PNG, JPEG, GIF, BMP), unlike the sample's red one."""
    out = io.BytesIO()
    Image.new("RGB", (120, 60), "blue").save(out, kind)
    return out.getvalue()


def media(data: bytes) -> dict[str, bytes]:
    return {name: content for name, (_, content) in entries(data).items() if name.startswith("word/media/")}


@needs_editors
@needs_browser
@pytest.mark.parametrize("held", ["docx"], indirect=True)
def test_replacing_a_picture_in_the_editor(held, tmp_path):  # noqa: F811
    driver = held.driver
    assert held.said("loaded")[0]["tracking"] is False
    driver.switch_to.frame("editor-frame")
    button = driver.find_element(By.CSS_SELECTOR, "button.replace-picture")
    assert not button.is_displayed()
    shown, = [image for image in driver.find_elements(By.CSS_SELECTOR, ".docx-editor__scroll-container img") if image.size["width"] > 20]
    shown.click()
    held.until(button.is_displayed)
    chooser = driver.find_element(By.CSS_SELECTOR, "input.replace-picture")
    assert chooser.get_attribute("accept") == "image/png,image/jpeg,image/gif"
    # What it cannot take is said to the page, and changes nothing.
    (tmp_path / "wrong.png").write_bytes(b"no picture")
    (tmp_path / "other.bmp").write_bytes(picture("BMP"))
    for number, name in enumerate(["wrong.png", "other.bmp"], 1):
        chooser.send_keys(str(tmp_path / name))
        driver.switch_to.default_content()
        held.until(lambda: len(held.said("failed")) == number)
        assert held.said("failed")[-1]["message"].startswith("the picture was not replaced: ") and not held.said("dirty")
        driver.switch_to.frame("editor-frame")
    driver.switch_to.default_content()
    assert held.said("failed")[1]["message"].endswith("it takes a PNG, JPEG or GIF")
    driver.execute_script("said = said.filter((one) => one.type !== 'failed')")
    # The same button again, with a picture.
    (tmp_path / "new.jpg").write_bytes(picture("JPEG"))
    driver.switch_to.frame("editor-frame")
    chooser.send_keys(str(tmp_path / "new.jpg"))
    driver.switch_to.default_content()
    held.wait("dirty")
    before, after = (text.encode("latin-1") for text in (held.baseline, held.flush()))
    assert picture("JPEG") in media(after).values() and picture("JPEG") not in media(before).values()
    # Its size and its name are those of the picture it stands for.
    kept = r"<wp:extent[^>]*>|<wp:docPr[^>]*>"
    assert re.findall(kept, main_of(after)) == re.findall(kept, main_of(before)) != []
    if not needs_marks.args[0]:
        written = splice_package(word_sample(), before, after, mode="editor").data
        new = set(media(written)) - set(media(word_sample()))
        assert [media(written)[name] for name in new] == [picture("JPEG")]


@needs_editors
@needs_browser
def test_the_page_is_told_that_a_document_asks_for_tracking(tmp_path):
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    import_file(tmp_path, config_path, review_docx(settings="<w:trackRevisions/>"), "sample.docx", port=port, native=True)
    shared = SharedProjectServer(load_config(config_path))
    shared.ensure()
    try:
        browser = launch()
        try:
            assert Held(browser, f"http://127.0.0.1:{port}", "docx").said("loaded")[0]["tracking"] is True
        finally:
            browser.quit()
    finally:
        shared.stop()


async def saved(runner: HostRunner, tmp_path: Path, data: bytes, ops: list[dict], fmt: str) -> bytes:
    """*data* after *ops*, as html-mcp writes it."""
    answer = await runner.edit(received(tmp_path, data, fmt), fmt, ops, tmp_path)
    return splice_package(data, answer["n0"].read_bytes(), answer["n1"].read_bytes(), mode="editor").data


@needs_editors
@needs_marks
async def test_two_proposals_in_one_paragraph_go_through(runner, tmp_path):
    data = review_docx()
    written = await saved(runner, tmp_path, data, [
        {"op": "propose_replace", "block": "b0", "find": "검토", "with": "심사"},
        {"op": "propose_delete", "block": "b0", "find": "첫 "}], "docx")
    listed = (await review(runner, tmp_path, written))["changes"]
    assert [shape(change) for change in listed] == [("replace", "b0", "검토", "심사"), ("delete", "b0", "첫 ", ""), *CHANGES]
    assert zip_report(data, written)["changed"] == [MAIN]


@needs_editors
@needs_marks
async def test_memos_in_hangul(runner, tmp_path):
    data = await saved(runner, tmp_path, hangul_sample(), [
        {"op": "comment_in_file", "block": "b2", "find": "예산", "text": "금액을 확인"}], "hwpx")
    first, = (await review(runner, tmp_path, data, "hwpx"))["comments"]
    assert (first["author"], first["quote"], first["text"]) == ("Agent", "예산", "금액을 확인")
    answered = await saved(runner, tmp_path, data, [{"op": "reply_in_file", "comment": "m0", "text": "네"}], "hwpx")
    first, = (await review(runner, tmp_path, answered, "hwpx"))["comments"]
    assert [(reply["author"], reply["text"]) for reply in first["replies"]] == [("Agent", "네")]
    emptied = await saved(runner, tmp_path, answered, [{"op": "delete_comment", "comment": "m0"}], "hwpx")
    assert (await review(runner, tmp_path, emptied, "hwpx"))["comments"] == []


# What a plain edit may not touch, and what a change says it takes


MARKS = re.compile(r"<w:(?:ins|del|moveFrom|moveTo)\b.*?</w:(?:ins|del|moveFrom|moveTo)>", re.S)


def field(inner: str = "w:instrText", text: str = "w:t") -> str:
    return "".join(f"<w:r>{one}</w:r>" for one in (
        '<w:fldChar w:fldCharType="begin"/>', f'<{inner} xml:space="preserve"> PAGE </{inner}>', '<w:fldChar w:fldCharType="separate"/>',
        f"<{text}>7</{text}>", '<w:fldChar w:fldCharType="end"/>'))


def row(kind: str, number: int, cells: list[str], who: str = KIM) -> str:
    return f'<w:tr><w:trPr><w:{kind} w:id="{number}" {who}/></w:trPr>{"".join(map(cell, cells))}</w:tr>'


def table(*rows: str) -> str:
    return TABLE[:TABLE.index("<w:tr>")] + "".join(rows) + "</w:tbl>"


def noted(main: str, *notes: str) -> bytes:
    """A Word file whose main document is *main*, with footnotes 2, 3, … holding *notes*."""
    return with_parts(word_docx(main), {"footnotes.xml": (f"{OFFICE}/footnotes", f"<w:footnotes {WORD_NAMESPACES}>" + "".join(
        f'<w:footnote w:id="{number}">{note}</w:footnote>' for number, note in enumerate(notes, 2)) + "</w:footnotes>")},
        {"footnotes.xml": f"{WORD_PARTS}footnotes+xml"})


def note(number: int) -> str:
    return f'<w:r><w:footnoteReference w:id="{number}"/></w:r>'


def struck(number: int, runs: str, who: str = KIM, kind: str = "del") -> str:
    return f'<w:{kind} w:id="{number}" {who}>{runs}</w:{kind}>'


def moved(kind: str, number: int, name: str, inner: str) -> str:
    return (f'<w:move{kind}RangeStart w:id="{number}" w:name="{name}" {KIM}/>{inner}<w:move{kind}RangeEnd w:id="{number}"/>')


@needs_editors
@pytest.mark.parametrize("op", [
    {"op": "set_text", "block": "b1", "text": "사업의 목표는 연구산학 연구 기반을 더 넓히는 것이다."},
    {"op": "replace_text", "block": "b1", "find": "연구산학 연구 기반", "with": "연구산학 연구의 기반"},
    {"op": "replace_text", "block": "b1", "find": "는 연구", "with": "는 새 연구"},
    {"op": "format", "block": "b1", "bold": True},
    {"op": "set_text", "block": "b3", "text": "지워질 새 문단이다."},
    {"op": "insert_paragraph", "after": "b3", "text": "뒤에"},
    {"op": "insert_paragraph", "after": "b4", "text": "뒤에"},
    {"op": "delete_block", "block": "b1"},
    {"op": "delete_block", "block": "b3"},
    {"op": "replace_text", "block": "b4", "find": "새로", "with": "막"},
    {"op": "replace_text", "block": "b6", "find": "옮긴", "with": "둔"},
    {"op": "replace_text", "block": "b7", "find": "자리. 옮긴", "with": "자리에 옮긴"},
    {"op": "set_cell", "cell": "t10.r1.c1", "text": "200"},
    {"op": "delete_row", "table": "t10", "row": 1},
    {"op": "insert_row", "table": "t10", "after": 1, "cells": ["가", "나"]},
    {"op": "delete_block", "block": "t10"}], ids=lambda op: "-".join(str(value)[:12] for value in op.values()))
async def test_a_plain_edit_never_decides_a_tracked_change(runner, tmp_path, op):
    """Catches: an edit that takes struck-out words back into the text, or an insertion's mark off, in silence."""
    said = await refused(runner, tmp_path, review_docx(), [op])
    assert said.startswith("op 1 (") and "tracked" in said and "propose" in said and "owner has decided" in said


@needs_editors
@pytest.mark.parametrize("op", [
    {"op": "replace_text", "block": "b1", "find": "사업의 목표는 ", "with": "과제의 목표는 "},
    {"op": "replace_text", "block": "b1", "find": " 기반", "with": " 토대"},
    {"op": "replace_text", "block": "b2", "find": "예산은 ", "with": "비용은 "},
    {"op": "format", "block": "b1", "find": "넓히는", "bold": True},
    {"op": "replace_text", "block": "b6", "find": "옮기기 앞", "with": "옮기기 전"},
    {"op": "insert_paragraph", "after": "b1", "text": "뒤에"},
    {"op": "set_cell", "cell": "t10.r0.c1", "text": "값"},
    {"op": "insert_row", "table": "t10", "after": -1, "cells": ["가", "나"]}], ids=lambda op: "-".join(str(value)[:12] for value in op.values()))
async def test_an_edit_beside_a_tracked_change_leaves_it_as_it_is(runner, tmp_path, op):
    """Up to the very edge of a mark, and saved: every mark's words, author and place stay."""
    data = review_docx()
    path = received(tmp_path, data, "docx")
    answer = await runner.edit(path, "docx", [op], tmp_path)
    saved = splice_package(data, answer["n0"].read_bytes(), answer["n1"].read_bytes(), mode="agent").data
    assert MARKS.findall(main_of(saved)) == MARKS.findall(main_of(data)) and saved != data
    changes = (await review(runner, tmp_path, saved))["changes"]
    assert [(change["kind"], change["before"], change["after"]) for change in changes] == [
        (kind, before, after) for kind, _, before, after in CHANGES]


@needs_editors
async def test_a_paragraph_the_host_reads_otherwise_takes_no_plain_edit_beside_a_mark(runner, tmp_path):
    """The editor leaves an old drawing out of the text, so where the mark stands cannot be told for sure."""
    data = word_docx(p(r("앞 말 ") + "<w:r><w:pict><v:rect/></w:pict></w:r>" + r("가운데 ") + gone(1, "지움") + r(" 뒤")) + p(r("끝")))
    said = await refused(runner, tmp_path, data, [{"op": "replace_text", "block": "b0", "find": "뒤", "with": "다음"}])
    assert "tracked" in said and "b0" in said
    await exported(runner, tmp_path, data, [{"op": "replace_text", "block": "b1", "find": "끝", "with": "마지막"}])


@needs_editors
async def test_a_mark_in_a_header_or_made_by_the_batch_is_guarded_too(runner, tmp_path):
    data = word_docx(p(r("본문 글이다.")), header=p(r("머리 ") + gone(120, "옛 머리") + r(" 끝")))
    assert "tracked" in await refused(runner, tmp_path, data, [{"op": "replace_text", "block": "h0.p0", "find": "머리 옛", "with": "x"}])
    await exported(runner, tmp_path, data, [{"op": "replace_text", "block": "h0.p0", "find": "끝", "with": "마침"}])
    said = await refused(runner, tmp_path, data, [{"op": "propose_delete", "block": "b0", "find": "글이"},
                                                  {"op": "set_text", "block": "b0", "text": "본문"}])
    assert said.startswith("op 2 (set_text b0)") and "tracked" in said


@needs_editors
async def test_an_edit_that_moves_the_words_of_a_mark_leaves_them_guarded(runner, tmp_path):
    """Catches: the second operation of a batch judged by where the marks stood before the first."""
    control = ('<w:sdt><w:sdtPr><w:alias w:val="성명"/><w:tag w:val="성명"/><w:text/></w:sdtPr><w:sdtContent>' + r("홍길동") + "</w:sdtContent></w:sdt>")
    data = word_docx(p(control + r(" 앞글 ") + gone(1, "지움") + ins(2, "더함") + r(" 뒷글")))
    for first in ({"op": "set_field", "name": "성명", "value": "남궁민수아"}, {"op": "replace_text", "block": "b0", "find": "앞글", "with": "아주 긴 앞글"}):
        for words in ("더함", "지움"):
            said = await refused(runner, tmp_path, data, [first, {"op": "replace_text", "block": "b0", "find": words, "with": "x"}])
            assert said.startswith("op 2 (replace_text b0): ") and "tracked" in said and "owner has decided" in said


@needs_editors
async def test_read_marks_what_is_tracked_and_document_text_cannot_forge_it(runner, tmp_path):
    lines = (await runner.read(received(tmp_path, review_docx(), "docx"), "docx", None, None))["text"].splitlines()
    named = dict(line.split(" ¶ ", 1) for line in lines if " ¶ " in line)
    assert named["b1"] == "사업의 목표는 {deleted: 연구}{inserted: 산학 연구} 기반을 넓히는 것이다."
    assert named["b3"] == "{deleted: 지워질 문단이다.}{deleted: ¶}" and named["b4"] == "{inserted: 새로 들어온 문단이다.}{inserted: ¶}"
    assert named["b5"] == "서식이 **굵게** 바뀐 글이다."
    assert named["b6"] == "{moved away: 옮긴 문장이다.}옮기기 앞 자리." and named["b7"] == "옮긴 뒤 자리. {moved here: 옮긴 문장이다.}"
    assert named["t10.r1.c1.p0"] == "{inserted: 100}{inserted: ¶}"
    data = word_docx(p(r("{deleted: 가짜}") + gone(1, "진}짜 {inserted: ") + r(" ¶")) + p(ins(2, "겉 ") + struck(3, struck(
        4, r("속", "w:delText"), LEE) + r(" 끝"), kind="ins")) + p(struck(5, field("w:delInstrText", "w:delText")) + r(" 쪽")))
    lines = (await runner.read(received(tmp_path, data, "docx"), "docx", None, None))["text"].splitlines()
    assert lines == ["b0 ¶ \\{deleted: 가짜\\}{deleted: 진\\}짜 \\{inserted: } \\¶",
                     "b1 ¶ {inserted: 겉 }{deleted: 속}{inserted:  끝}", "b2 ¶ {deleted: {field field: 7}} 쪽"]


@needs_editors
async def test_a_change_names_the_objects_it_takes(runner, tmp_path):
    picture = re.search(r"<w:r><w:drawing>.*?</w:drawing></w:r>", entries(word_sample())[MAIN][1].decode())[0]
    data = word_docx(p(r("앞 ") + struck(1, picture) + ins(2, "캡션") + r(" 뒤")) + p(struck(3, field("w:delInstrText", "w:delText")) + r(" 쪽"))
                     + p(struck(4, r("그림 ") + picture, kind="ins")) + p(r("끝")), media={"a.png": b"x"},
                     rels=f'<Relationship Id="rId10" Type="{OFFICE}/image" Target="media/a.png"/>')
    listed = (await review(runner, tmp_path, data))["changes"]
    assert [(change["kind"], change["before"], change["after"]) for change in listed] == [
        ("replace", "[picture]", "캡션"), ("delete", "[field: 7]", ""), ("insert", "", "그림 [picture]")]
    assert all(change["decidable"] for change in listed)


@needs_editors
async def test_a_row_and_a_table_tell_the_words_of_all_their_cells(runner, tmp_path):
    plain = f"<w:tr>{cell(r('가'))}{cell(r('나'))}</w:tr>"
    data = word_docx(p(r("앞")) + table(plain, row("ins", 10, [ins(11, "C"), ins(12, "D")]), row("ins", 13, [ins(14, "E"), ins(15, "F")]),
                                       row("ins", 16, [r("G"), r("H")], LEE)) + p(r("사이"))
                     + table(row("del", 20, [gone(21, "A"), gone(22, "B")]), row("del", 23, [gone(24, ""), gone(25, "비" * 3000)])) + p(r("끝")))
    first, second, third = (await review(runner, tmp_path, data))["changes"]
    assert (first["kind"], first["block"], first["after"], first["of"]) == ("insert", "t1.r1.c0.p0", "C | D\nE | F", "2 rows")
    assert (second["author"], second["after"], second["of"]) == ("이작성", "G | H", "row")
    assert third["before"].startswith("A | B\n | 비비") and third["before"].endswith("비…") and third["of"] == "table"
    assert "of" not in (await review(runner, tmp_path, review_docx()))["changes"][0]


@needs_editors
async def test_what_only_word_can_decide_says_so_and_stays_out_of_the_way(runner, tmp_path):
    """Catches: a deleted footnote or a change in a text box listed as decidable, whose decision always fails."""
    data = noted(p(r("본문") + struck(1, note(2)) + r(" 뒤") + note(3)) + p(r("둘 ") + ins(5, "더함"))
                 + p(r("셋") + box(7, p(r("상자 ") + ins(8, "안")))),
                 p(struck(3, r("각주 말", "w:delText"))), p(r("다른 각주 ") + ins(4, "새 말")))
    listed = (await review(runner, tmp_path, data))["changes"]
    assert [(change["before"] or change["after"], change["decidable"], change.get("why")) for change in listed] == [
        ("[footnote]", False, "it takes a footnote along"), ("더함", True, None), ("안", False, "it stands in a text box"),
        ("각주 말", False, "its footnote goes with another change"), ("새 말", True, None)]
    free = [change["id"] for change in listed if change["decidable"]]
    decided = await exported(runner, tmp_path, data, [{"op": "decide_changes", "changes": free, "accept": True}])
    left = (await review(runner, tmp_path, decided))["changes"]
    assert [change["before"] or change["after"] for change in left] == ["[footnote]", "안", "각주 말"]


@needs_editors
async def test_the_places_of_a_move_are_paired_by_its_name(runner, tmp_path):
    """Text edited after it was moved: one move of three marks, decided whole or not at all."""
    old, new = moved("From", 50, "move1", struck(51, r("abc def"), kind="moveFrom")), moved("To", 52, "move1", (
        struck(53, r("abc"), kind="moveTo") + ins(54, "X") + struck(55, r(" def"), kind="moveTo")))
    data = word_docx(p(old + r("가")) + p(new) + p(r("끝")))
    listed = (await review(runner, tmp_path, data))["changes"]
    assert [(change["kind"], change["block"], change["to"], change["before"], change["after"], change["decidable"]) for change in listed
            if change["kind"] == "move"] == [("move", "b0", "b1", "abc def", "abc def", True)]
    assert [change["kind"] for change in listed] == ["move", "insert"]
    for accept in (True, False):
        words = re.sub("<[^>]*>", "", main_of(await exported(runner, tmp_path, data, [
            {"op": "decide_changes", "changes": ["k0", "k1"], "accept": accept}])))
        assert words.replace("X", "").count("abc def") == 1 and ("X" in words) is accept
    # Two moves of the same words are told apart; a half whose other is not found is left to Word.
    twice = word_docx(p(moved("From", 1, "a", struck(2, r("같은 말"), kind="moveFrom")) + r("하나"))
                      + p(moved("From", 3, "b", struck(4, r("같은 말"), kind="moveFrom")) + r("둘"))
                      + p(r("셋") + moved("To", 5, "b", struck(6, r("같은 말"), kind="moveTo")))
                      + p(r("넷") + moved("To", 7, "a", struck(8, r("같은 말"), kind="moveTo"))))
    assert [(change["block"], change["to"]) for change in (await review(runner, tmp_path, twice))["changes"]] == [("b0", "b3"), ("b1", "b2")]
    half, = (await review(runner, tmp_path, word_docx(p(old + r("가")) + p(r("끝")))))["changes"]
    assert (half["kind"], half["decidable"], half["why"]) == ("move", False, "the other place of the move is not found")


@needs_editors
@pytest.mark.parametrize(("data", "fmt", "block", "find"), [
    (word_docx(p(r("성과 지표를 본다."))), "docx", "b0", "성과 지표"), (hangul_sample(), "hwpx", "b2", "예산")], ids=["docx", "hwpx"])
async def test_a_comment_brings_its_answers_with_their_authors(runner, tmp_path, data, fmt, block, find):
    op = {"op": "comment_in_file", "block": block, "find": find, "text": "왜죠?", "author": "Kim",
          "replies": [{"author": "Agent", "text": "표에서 왔습니다"}, {"author": "Lee", "text": "네"}]}
    made = await exported(runner, tmp_path, data, [op], fmt)
    comment, = (await review(runner, tmp_path, made, fmt))["comments"]
    assert (comment["author"], comment["text"], comment["quote"]) == ("Kim", "왜죠?", find)
    assert [(reply["author"], reply["text"]) for reply in comment["replies"]] == [("Agent", "표에서 왔습니다"), ("Lee", "네")]
    for wrong in ([{"text": "x"}], [{"author": "a", "text": "b\nc"}], "x"):
        assert "'replies'" in await refused(runner, tmp_path, data, [{**op, "replies": wrong}], fmt)


@needs_editors
async def test_a_refusal_shows_where_it_cuts_words_short(runner, tmp_path):
    said = await refused(runner, tmp_path, word_docx(p(r("글"))), [{"op": "replace_text", "block": "b0", "find": "가" * 80, "with": "x"}])
    assert f"'{'가' * 60}…' is not in the block" in said
