"""The review of a received file edited in place, through its routes, with the editors' host and the real
worker: the owner's decisions on tracked changes and on the proposals held beside a Hangul file, the
comments written in the owner's name, and the copy for sending, which carries the threads."""
from __future__ import annotations

import asyncio
import io
import json
import uuid
import zipfile
from pathlib import Path
from urllib.parse import unquote

import pytest
from aiohttp.test_utils import TestClient, TestServer

pytest.importorskip("hwpx")

from html_mcp_web.comments import DomPosition, TextAnchor  # noqa: E402
from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.native.host import HostRunner  # noqa: E402
from html_mcp_web.native.review import Review  # noqa: E402
from html_mcp_web.native.revisions import alias_folder  # noqa: E402
from html_mcp_web.received import hwpx_tracking, worker  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.server import HtmlReviewServer  # noqa: E402
from html_mcp_web.shared import accounts  # noqa: E402
from tests.native import BUNDLE, NODE, needs_editors  # noqa: E402
from tests.received import _zip, entries, hangul_sample, review_docx, tracked_hwpx, word_docx  # noqa: E402
from tests.test_native_session import edit, main_part, sha  # noqa: E402

BASE = "/artifacts/Letter/native"
KIM = 'w:author="Kim" w:date="2026-12-20T09:01:00Z"'
LEE = 'w:author="Lee" w:date="2026-12-20T09:02:00Z"'
OWNER = accounts.name_of(accounts.owner())


def with_part(data: bytes, name: str, *edits: tuple[str, str]) -> bytes:
    """*data* with each (old, new) made once in its part *name*."""
    parts = []
    for part, (info, payload) in entries(data).items():
        for old, new in edits if part == name else ():
            assert payload.count(old.encode()) >= 1, old
            payload = payload.replace(old.encode(), new.encode(), 1)
        parts.append((part, payload, info.compress_type))
    return _zip(parts)


def section(data: bytes) -> str:
    return zipfile.ZipFile(io.BytesIO(data)).read("Contents/section0.xml").decode()


class Opened:
    """A received file imported as Letter, served."""

    def __init__(self, client: TestClient, server: HtmlReviewServer):
        self.client, self.server = client, server
        self.coordinator = server.natives["Letter"]
        self.events: list[dict] = []
        server.websockets.add(self)

    async def send_str(self, text: str) -> None:
        """A review page's socket."""
        self.events.append(json.loads(text))

    async def close(self, **reason) -> None:
        """The server closes its pages' sockets as it stops."""

    @property
    def bytes(self) -> bytes:
        return self.coordinator.document.read_bytes()

    @property
    def number(self) -> int:
        return self.coordinator.revisions.current().number

    async def get(self, path: str, status: int = 200) -> dict:
        reply = await self.client.get(f"{BASE}/{path}")
        assert reply.status == status, await reply.text()
        return await reply.json()

    async def post(self, path: str, status: int = 200, **body) -> dict:
        reply = await self.client.post(f"{BASE}/{path}", json=body)
        assert reply.status == status, await reply.text()
        # A body that is not as the route takes it is answered in plain words.
        return await reply.json() if reply.content_type == "application/json" else {"error": await reply.text()}

    async def edit(self, *ops: dict, status: int = 200, **more) -> dict:
        return await self.post("edit", status, revision=self.number, ops=list(ops), **more)

    async def decide(self, ids, accept: bool = True, status: int = 200, revision: int | None = None) -> dict:
        return await self.post("review/decide", status, revision=revision or self.number, ids=ids, accept=accept)

    async def copy(self, **which) -> tuple[bytes, dict[str, str]]:
        """The copy for sending, and what it leaves out, by id."""
        reply = await self.client.post(f"{BASE}/review/copy", json=which)
        assert reply.status == 200, await reply.text()
        assert "attachment" in reply.headers["Content-Disposition"]
        return await reply.read(), dict(json.loads(unquote(reply.headers["X-Left-Out"])))

    def thread(self, quote: str, *said: tuple[str, str], prefix: str = "", suffix: str = "") -> str:
        store, spot = self.server.artifacts["Letter"].store, DomPosition([0], 0)
        (author, text), *more = said
        comment = store.add(TextAnchor(quote, prefix, suffix, spot, spot, "x"), text, author)
        for author, text in more:
            store.reply(comment.id, text, author)
        return comment.id


@pytest.fixture
async def opened(tmp_path: Path):
    """Imports a file's bytes and serves it."""
    clients = []

    async def open_(data: bytes, fmt: str = "docx") -> Opened:
        config = tmp_path / ".html-mcp-web.yaml"
        import_file(tmp_path, config, data, f"Letter.{fmt}")
        server = HtmlReviewServer(load_config(config))
        app = server.create_app()
        app.on_startup.clear()
        app.on_cleanup.clear()
        client = TestClient(TestServer(app))
        await client.start_server()
        clients.append((client, server))
        return Opened(client, server)

    yield open_
    for client, server in clients:
        for coordinator in server.natives.values():
            coordinator.close()
        await client.close()


async def listed(data: bytes, fmt: str, tmp_path: Path) -> dict:
    """What the host lists in *data*."""
    file = tmp_path / f"listed.{fmt}"
    file.write_bytes(data)
    return await HostRunner(NODE, BUNDLE).review(file, fmt)


# Decisions


@needs_editors
async def test_deciding_flushes_the_owners_typing_first(opened) -> None:
    """Catches: a decision that loses what the owner typed since the last save, or that the save the
    decision itself asks for makes stale."""
    word = await opened(review_docx())
    c, o = word.coordinator, word.bytes
    baseline = await c.baseline(o)
    c.editor_open = lambda: True
    tell = c.broadcast

    async def page(message: dict) -> None:
        await tell(message)
        if message["type"] == "native-flush":
            typed = edit(o, "마지막 문단이다.", "마지막 문단을 고쳤다.")
            asyncio.ensure_future(c.save(typed, 1, baseline, message["token"], save_id=uuid.uuid4().hex, sha256=sha(o)))

    c.broadcast = page
    c.flush_seconds = 30
    answer = await word.decide(["k0"], revision=1)
    assert answer["revision"] == 3 and [revision.by for revision in c.revisions.list()] == ["owner", "owner", "import"]
    text = main_part(word.bytes)
    assert "마지막 문단을 고쳤다." in text and "산학 연구" in text and '<w:delText xml:space="preserve">연구<' not in text
    kinds = [event["type"] for event in word.events]
    # The page says whose work the editor waits for.
    assert next(event for event in word.events if event["type"] == "native-lock")["by"] == "owner"
    assert kinds.index("native-lock") < kinds.index("native-revision") < kinds.index("native-unlock")


@needs_editors
async def test_a_stale_decision_is_refused(opened) -> None:
    word = await opened(review_docx())
    await word.edit({"op": "replace_text", "block": "b0", "find": "첫 문단", "with": "처음 문단"})
    before = word.bytes
    answer = await word.decide(["k0"], revision=1, status=409)
    assert answer["stale"] == 2 and word.bytes == before and word.number == 2


@needs_editors
@pytest.mark.parametrize("accept", [True, False], ids=["accept", "reject"])
async def test_accept_all_in_word(opened, tmp_path: Path, accept: bool) -> None:
    data = review_docx()
    word = await opened(data)
    answer = await word.decide("all", accept)
    assert answer["revision"] == 2 and word.number == 2 and answer["batch"]
    text = main_part(word.bytes)
    assert ("산학 연구" in text) is accept and ("지워질 문단이다." in text) is not accept
    assert (await listed(word.bytes, "docx", tmp_path))["changes"] == [] == (await word.get("review"))["changes"]
    # Versions names it the owner's, and Undo brings the marks back.
    assert word.coordinator.revisions.current().by == "owner"
    await word.post("undo", batch=answer["batch"])
    assert main_part(word.bytes) == main_part(data)
    assert {"type": "native-review", "alias": "Letter", "revision": 3} in word.events


@needs_editors
@pytest.mark.parametrize("accept", [True, False], ids=["accept", "reject"])
async def test_accept_all_in_hangul(opened, accept: bool) -> None:
    data = tracked_hwpx()
    hangul = await opened(data, "hwpx")
    review = await hangul.get("review")
    assert [(change["id"], change["kind"], change["block"], change["before"], change["after"], change["author"])
            for change in review["changes"]] == [
        ("k1", "delete", "b1", "지운말", "", "김검토"), ("k2", "insert", "b1", "", "넣은말", "김검토"),
        ("k3", "insert", "b1", "", " 덧붙인 말", "김검토")]
    answer = await hangul.decide("all", accept)
    assert answer["revision"] == 2 and answer["changed"] == ["b1"]
    assert hwpx_tracking.changes(hangul.bytes) == []
    assert ("넣은말" in section(hangul.bytes)) is accept and ("지운말" in section(hangul.bytes)) is not accept
    await hangul.post("undo", batch=answer["batch"])
    assert hwpx_tracking.changes(hangul.bytes) == hwpx_tracking.changes(data)
    assert section(hangul.bytes) == section(data)


@needs_editors
@pytest.mark.parametrize("data", [review_docx(), tracked_hwpx()], ids=["docx", "hwpx"])
async def test_the_read_page_builds_once_changes_are_decided(opened, data: bytes) -> None:
    """Catches: the page Read shows, made from the file as it is now, held against the file as it was
    received, by which a struck-out word that went for good stopped every build after it."""
    from html_mcp_web.document.build import _received_diff

    file = await opened(data, "hwpx" if data[:200].find(b"hwp") >= 0 else "docx")
    content = file.coordinator.folder / "content.html"
    before = content.read_text("utf-8")
    await file.decide("all")
    await file.post("project")
    assert content.read_text("utf-8") != before
    diff = _received_diff(content)
    # All of it is the file's own, which the checks of the page leave alone.
    assert not diff.errors and not diff.locked_edited and len(diff.unchanged) > 8


@needs_editors
async def test_a_save_is_not_undone_as_a_batch(opened) -> None:
    """Catches: the owner's own save, whose batch is the page's name for it, undone as a decision is."""
    word = await opened(review_docx())
    o, name = word.bytes, uuid.uuid4().hex
    baseline = await word.coordinator.baseline(o)
    await word.coordinator.save(edit(o, "마지막 문단이다.", "끝이다."), 1, baseline, save_id=name, sha256=sha(o))
    await word.post("undo", 400, batch=name)
    assert word.number == 2


@needs_editors
async def test_a_change_that_cannot_be_decided_refuses_accept_all_by_name(opened) -> None:
    formatted = with_part(tracked_hwpx(), "Contents/header.xml", (
        '<hh:trackChange type="Insert" date="2026-12-20T09:03:00Z"', '<hh:trackChange type="CharShape" date="2026-12-20T09:03:00Z"'))
    hangul = await opened(formatted, "hwpx")
    assert [change["decidable"] for change in (await hangul.get("review"))["changes"]] == [True, True, False]
    for ids in ("all", ["k1", "k3"]):
        said = (await hangul.decide(ids, status=400))["refused"]
        assert "덧붙인 말" in said and "k3" in said, said
    assert hangul.bytes == formatted and hangul.number == 1
    assert (await hangul.decide(["k1", "k2"]))["revision"] == 2


UNNAMED = (f'<w:p><w:r><w:rPr><w:ins w:id="60" {KIM}/></w:rPr><w:t>표시만 있는 글</w:t></w:r></w:p>'
           f'<w:p><w:customXmlInsRangeStart w:id="61" {LEE}/><w:r><w:t>글</w:t></w:r><w:customXmlInsRangeEnd w:id="61"/></w:p>')


@needs_editors
async def test_marks_the_editor_does_not_name_are_counted_and_named(opened) -> None:
    """Catches: tracked changes the editor does not list left out in silence, of the list and of "all"."""
    odd = await opened(word_docx(f'<w:p><w:r><w:t>앞 </w:t></w:r><w:ins w:id="1" {KIM}><w:r><w:t>더함</w:t></w:r></w:ins></w:p>'
                                 + UNNAMED))
    before = odd.bytes
    review = await odd.get("review")
    assert [change["id"] for change in review["changes"]] == ["k0"]
    assert [(mark["kind"], mark["author"], mark["text"]) for mark in review["unnamed"]] == [
        ("insert", "Kim", "표시만 있는 글"), ("insert", "Lee", "")]
    said = (await odd.decide("all", status=400))["refused"]
    assert "2 of the 3" in said and "표시만 있는 글" in said and "Lee" in said
    assert odd.bytes == before and odd.number == 1
    assert (await odd.decide(["k0"]))["revision"] == 2


@needs_editors
async def test_a_mark_the_list_misses_still_stops_all(opened, monkeypatch) -> None:
    """Catches: "all" sent to the host as the ids listed, by which it no longer looks for marks left over."""
    listing = Review._list

    async def short(self, revision) -> dict:
        return {**await listing(self, revision), "unnamed": []}

    monkeypatch.setattr(Review, "_list", short)
    odd = await opened(word_docx(f'<w:p><w:ins w:id="1" {KIM}><w:r><w:t>더함</w:t></w:r></w:ins></w:p>' + UNNAMED))
    said = (await odd.decide("all", status=400))["refused"]
    assert "does not name" in said and odd.number == 1


@needs_editors
async def test_only_marks_the_editor_does_not_name(opened) -> None:
    odd = await opened(word_docx(UNNAMED))
    said = (await odd.decide("all", status=400))["refused"]
    assert "2 of the 2" in said and "표시만 있는 글" in said and odd.number == 1


@needs_editors
async def test_the_ids_that_have_to_go_along_reach_the_answer(opened) -> None:
    """Catches: a refusal that names no change the owner could take along, or names the host's own operation."""
    nested = (f'<w:ins w:id="8" {KIM}><w:r><w:t xml:space="preserve">넣은 </w:t></w:r><w:del w:id="9" {LEE}><w:r>'
              '<w:delText>말</w:delText></w:r></w:del></w:ins>')
    word = await opened(word_docx(f'<w:p><w:r><w:t xml:space="preserve">앞 </w:t></w:r>{nested}</w:p>'))
    answer = await word.decide(["k0"], False, status=400)
    assert answer["together"] == ["k1"] and "k1 would be decided along with it" in answer["refused"]
    assert "op 1" not in answer["refused"] and word.number == 1
    assert (await word.decide(["k0", *answer["together"]], False))["revision"] == 2
    assert (await word.decide(["k9"], status=400))["refused"].startswith("there is no change k9")
    await word.post("review/decide", 400, revision=2, ids=[], accept=True)
    await word.post("review/decide", 400, revision=2, ids="k0", accept=True)
    await word.post("review/decide", 400, revision=2, ids=["k0"], accept="yes")


@needs_editors
async def test_changes_that_may_have_to_go_along_are_named(opened) -> None:
    """A deletion inside an inserted Hangul word: the refusal does not say which it is, so the answer names
    those of the paragraph and leaves "together" empty."""
    data = with_part(tracked_hwpx(), "Contents/section0.xml", (
        "넣은말<hp:insertEnd", '넣<hp:deleteBegin Id="1" TcId="1"/>은<hp:deleteEnd Id="1" TcId="1"/>말<hp:insertEnd'),
        ('<hp:deleteBegin Id="1" TcId="1"/>지운말<hp:deleteEnd Id="1" TcId="1"/>', ""))
    hangul = await opened(data, "hwpx")
    answer = await hangul.decide(["k2"], False, status=400)
    assert "k1, k3" in answer["refused"] and answer["together"] == [] and hangul.bytes == data
    assert (await hangul.decide(["k2", "k1"], False))["revision"] == 2


FIELD = "".join(f"<w:r>{inner}</w:r>" for inner in (
    '<w:fldChar w:fldCharType="begin"/>', '<w:instrText xml:space="preserve"> PAGE </w:instrText>',
    '<w:fldChar w:fldCharType="separate"/>', "<w:t>1</w:t>", '<w:fldChar w:fldCharType="end"/>'))


@needs_editors
async def test_reject_all_that_carries_a_field_back_says_what_works(opened) -> None:
    """The shape of the file Task 2.2 found: rejected together, joined paragraphs carry a field back, which a
    save refuses; one at a time from the last, they go through."""
    word = await opened(word_docx(
        '<w:p w14:paraId="00000001"><w:r><w:t>First.</w:t></w:r></w:p>'
        f'<w:p w14:paraId="00000002"><w:pPr><w:rPr><w:ins w:id="1" {LEE}/></w:rPr></w:pPr></w:p>'
        f'<w:p w14:paraId="00000003"><w:ins w:id="2" {KIM}><w:r><w:t xml:space="preserve">Two </w:t></w:r></w:ins>{FIELD}</w:p>'
        '<w:p w14:paraId="00000004"><w:r><w:t>End.</w:t></w:r></w:p>'))
    before = word.bytes
    said = (await word.decide("all", False, status=400))["refused"]
    assert "a field" in said and "one at a time, from the last to the first" in said and word.bytes == before
    for left in ("k1", "k0"):
        assert (await word.get("review"))["changes"][-1]["id"] == left
        await word.decide([left], False)
    assert (await word.get("review"))["changes"] == []


@needs_editors
async def test_a_decision_out_of_time_leaves_the_file_as_it_was(opened) -> None:
    word = await opened(review_docx())
    before = word.bytes
    await word.get("review")
    word.coordinator.host.seconds = 0.05
    said = (await word.decide(["k0"], status=503))["error"]
    assert "0.05 s" in said and "nothing was decided" in said and "one at a time or in smaller groups" in said
    assert word.bytes == before and word.number == 1
    assert word.events[-1]["type"] == "native-unlock"


# Comments


@needs_editors
@pytest.mark.parametrize(("data", "fmt", "block", "quote"), [
    (review_docx(), "docx", "b0", "첫 문단"), (hangul_sample(), "hwpx", "b2", "예산")], ids=["docx", "hwpx"])
async def test_what_the_owner_writes_carries_the_owners_name(opened, data: bytes, fmt: str, block: str, quote: str) -> None:
    """Catches: the owner's comment signed as the agent's; words of the file changed in the owner's name."""
    async def mine() -> dict:
        return next(comment for comment in (await one.get("review"))["comments"] if comment["text"] == "왜죠?")

    one = await opened(data, fmt)
    await one.edit({"op": "comment_in_file", "block": block, "find": quote, "text": "왜죠?"}, by="owner")
    assert one.coordinator.revisions.current().by == "owner"
    comment = await mine()
    assert (comment["author"], comment["quote"], comment["block"]) == (OWNER, quote, block)
    await one.edit({"op": "reply_in_file", "comment": comment["id"], "text": "고치겠습니다"})
    assert [(reply["author"], reply["text"]) for reply in (await mine())["replies"]] == [("Agent", "고치겠습니다")]
    before = one.bytes
    said = await one.edit({"op": "replace_text", "block": block, "find": quote, "with": "x"}, by="owner", status=400)
    assert "comments" in said["refused"] and one.bytes == before
    await one.edit(by="somebody", status=400)


@needs_editors
async def test_memos_that_go_with_hangul_words_are_named(opened) -> None:
    """Catches: a memo lost with the words the agent, the owner's editor or an accepted deletion took, in
    silence; a memo deleted by itself named as if it were lost."""
    hangul = await opened(hangul_sample(), "hwpx")
    memo = {"op": "comment_in_file", "block": "b2", "find": "예산", "text": "금액은?"}
    await hangul.edit(memo)
    answer = await hangul.edit({"op": "delete_block", "block": "b2"})
    assert "went with the deleted words: the memo '금액은?' by Agent" in answer["notes"]
    assert any("금액은?" in note for event in hangul.events for note in event.get("notes", []))
    await hangul.post("restore", revision=2)
    answer = await hangul.edit({"op": "delete_comment", "comment": "m0"})
    assert not any("went with" in note for note in answer["notes"]) and "MEMO" not in section(hangul.bytes)


def test_an_accepted_deletion_names_its_memo(tmp_path: Path) -> None:
    """The worker's decide, on words struck out with a memo among them."""
    memo = ('<hp:ctrl><hp:fieldBegin id="77" type="MEMO" name="" editable="1" dirty="1"><hp:parameters cnt="1" name="">'
            '<hp:stringParam name="Author">이작성</hp:stringParam></hp:parameters><hp:subList><hp:p id="10" paraPrIDRef="0" '
            'styleIDRef="0"><hp:run charPrIDRef="0"><hp:t>금액은?</hp:t></hp:run></hp:p></hp:subList></hp:fieldBegin></hp:ctrl>')
    data = with_part(tracked_hwpx(), "Contents/section0.xml", (
        "지운말<hp:deleteEnd", f'지</hp:t>{memo}<hp:t>운</hp:t><hp:ctrl><hp:fieldEnd beginIDRef="77"/></hp:ctrl><hp:t>말<hp:deleteEnd'))
    file, ids, out = tmp_path / "file.hwpx", tmp_path / "ids.json", tmp_path / "out.hwpx"
    file.write_bytes(data)
    ids.write_text("[1]")
    answer = worker.run({"do": "decide", "file": str(file), "ids": str(ids), "accept": True, "out": str(out)})
    assert answer == {"result": {"notes": ["went with the deleted words: the memo '금액은?' by 이작성"]}}
    assert "MEMO" not in section(out.read_bytes())


# Proposals held beside a Hangul file


def hangul_state(project: Path) -> Path:
    return project / ".html-mcp-web/proposals" / f"{alias_folder('Letter')}.json"


async def propose(hangul: Opened, *ops: dict, status: int = 200) -> dict:
    return await hangul.edit(*ops, status=status)


@needs_editors
async def test_a_hangul_proposal_waits_beside_the_file(opened, tmp_path: Path) -> None:
    data = hangul_sample()
    hangul = await opened(data, "hwpx")
    answer = await propose(hangul, {"op": "propose_replace", "block": "b2", "find": "예산", "with": "비용"},
                           {"op": "propose_delete", "block": "b8", "find": "마지막 "},
                           {"op": "propose_insert", "block": "b0", "text": " (안)"})
    assert answer["proposed"] == ["p1", "p2", "p3"] and answer["revision"] == 1 and answer["batch"] is None
    assert hangul.bytes == data and hangul.number == 1
    assert (hangul_state(tmp_path)).is_file()
    assert hangul.events[-1] == {"type": "native-review", "alias": "Letter", "revision": 1}
    held = (await hangul.get("review"))["changes"]
    assert [(one["id"], one["held"], one["kind"], one["block"], one["before"], one["after"], one["author"], one["decidable"])
            for one in held] == [("p1", True, "replace", "b2", "예산", "비용", "Agent", True),
                                 ("p2", True, "delete", "b8", "마지막 ", "", "Agent", True),
                                 ("p3", True, "insert", "b0", "", " (안)", "Agent", True)]
    # Accepted, it edits its one block, wherever that stands by now.
    await hangul.edit({"op": "insert_paragraph", "after": "b0", "text": "새 문단"})
    assert [one["block"] for one in (await hangul.get("review"))["changes"]] == ["b3", "b9", "b0"]
    answer = await hangul.decide(["p1"])
    assert answer["revision"] == 3 and answer["changed"] == ["b3"] and hangul.coordinator.revisions.current().by == "owner"
    assert "둘째 문단: 비용 검토" in section(hangul.bytes)
    # Rejected, it goes, and the file stays.
    before = hangul.bytes
    answer = await hangul.decide(["p2"], False)
    assert answer["revision"] == 3 and answer["batch"] is None and hangul.bytes == before
    assert [one["id"] for one in (await hangul.get("review"))["changes"]] == ["p3"]
    # A paragraph that changed since refuses, by name.
    await hangul.edit({"op": "set_text", "block": "b0", "text": "다른 제목"})
    review = await hangul.get("review")
    assert [(one["id"], one["block"], one["decidable"]) for one in review["changes"]] == [("p3", None, False)]
    before = hangul.bytes
    for ids in (["p3"], "all"):
        said = (await hangul.decide(ids, status=400))["refused"]
        assert "p3" in said and "(안)" in said and "changed since" in said, said
    assert hangul.bytes == before
    assert "p9" in (await hangul.decide(["p9"], status=400))["refused"]
    await hangul.decide("all", False)
    assert (await hangul.get("review"))["changes"] == []
    # An id is not given twice.
    assert (await propose(hangul, {"op": "propose_insert", "block": "b1", "text": "."}))["proposed"] == ["p4"]


@needs_editors
async def test_proposals_are_accepted_together_with_the_files_own_changes(opened) -> None:
    """Catches: two proposals of one paragraph where the first one accepted makes the second refuse; an
    nth counted after another proposal's words came in; an empty paragraph; twins."""
    hangul = await opened(tracked_hwpx(), "hwpx")
    await propose(hangul, {"op": "propose_replace", "block": "b2", "find": "문단", "with": "단락 문단"},
                  {"op": "propose_replace", "block": "b2", "find": "검토", "with": "심의"},
                  {"op": "propose_insert", "block": "b2", "text": " 하나"}, {"op": "propose_insert", "block": "b2", "text": " 둘"})
    await hangul.decide(["p1"])
    assert "둘째 단락 문단: 예산 검토" in section(hangul.bytes)
    answer = await hangul.decide("all")
    assert "둘째 단락 문단: 예산 심의 하나 둘" in section(hangul.bytes) and answer["revision"] == 3
    assert set(answer["changed"]) == {"b1", "b2"}
    assert hwpx_tracking.changes(hangul.bytes) == [] and (await hangul.get("review"))["changes"] == []


@needs_editors
async def test_a_proposal_that_could_not_be_made_is_refused_at_once(opened, tmp_path: Path) -> None:
    data = tracked_hwpx()
    hangul = await opened(data, "hwpx")
    for op, why in (({"op": "propose_replace", "block": "b2", "find": "없는 말", "with": "x"}, "없는 말"),
                    ({"op": "propose_replace", "block": "b99", "find": "a", "with": "x"}, "b99"),
                    ({"op": "propose_replace", "block": "b2", "find": "예산"}, "with"),
                    ({"op": "propose_replace", "block": "b2", "find": "예산", "with": "a\nb"}, "with"),
                    ({"op": "propose_insert", "block": "b2", "text": "x", "color": "red"}, "color"),
                    ({"op": "propose_insert", "block": "b6x", "text": "x"}, "b6x")):
        said = (await propose(hangul, op, status=400))["refused"]
        assert why in said and said.startswith(f"op 1 ({op['op']}"), said
    # Edits are written at once and proposals wait: a batch holds one or the other.
    said = await propose(hangul, {"op": "propose_replace", "block": "b2", "find": "예산", "with": "비용"},
                         {"op": "replace_text", "block": "b2", "find": "검토", "with": "심의"}, status=400)
    assert "batch of their own" in said["refused"]
    assert hangul.bytes == data and hangul.number == 1 and not (tmp_path / ".html-mcp-web/proposals").exists()


@needs_editors
async def test_proposals_of_another_file_of_the_name_are_none(opened, tmp_path: Path) -> None:
    hangul = await opened(hangul_sample(), "hwpx")
    await propose(hangul, {"op": "propose_replace", "block": "b2", "find": "예산", "with": "비용"})
    held = hangul_state(tmp_path)
    state = json.loads(held.read_text("utf-8"))
    state["imported"] = ["0" * 64, "2026-01-01T00:00:00Z"]
    held.write_text(json.dumps(state), "utf-8")
    assert (await hangul.get("review"))["changes"] == []


# The display copy


@needs_editors
async def test_the_editor_gets_the_display_copy_and_saves_keep_the_marks(opened, tmp_path: Path) -> None:
    data = tracked_hwpx()
    hangul = await opened(data, "hwpx")
    assert await (await hangul.client.get(f"{BASE}/file")).read() == data
    shown = await (await hangul.client.get(f"{BASE}/file?for=editor")).read()
    assert shown == await (await hangul.client.get(f"{BASE}/file?editor")).read() == hwpx_tracking.display(data) != data
    assert "지운말" not in (await hangul.post("read"))["text"]
    # A save made from that copy, in another paragraph.
    file = tmp_path / "shown.hwpx"
    file.write_bytes(shown)
    made = await hangul.coordinator.host.edit(
        file, "hwpx", [{"op": "replace_text", "block": "b2", "find": "예산", "with": "비용"}], tmp_path)
    c = hangul.coordinator
    baseline = await c.baseline(made["n0"].read_bytes())
    await c.save(made["n1"].read_bytes(), 1, baseline, save_id=uuid.uuid4().hex, sha256=sha(data))
    assert "비용" in section(hangul.bytes) and hwpx_tracking.changes(hangul.bytes) == hwpx_tracking.changes(data)
    header = zipfile.ZipFile(io.BytesIO(hangul.bytes)).read("Contents/header.xml")
    assert header == zipfile.ZipFile(io.BytesIO(data)).read("Contents/header.xml")


# The copy for sending


@needs_editors
@pytest.mark.parametrize("fmt", ["docx", "hwpx"])
async def test_the_copy_for_sending_holds_the_threads(opened, tmp_path: Path, fmt: str) -> None:
    data, quote = (word_docx("<w:p><w:r><w:t>Alpha one two one</w:t></w:r></w:p><w:p><w:r><w:t>Beta two</w:t></w:r></w:p>"),
                   "one") if fmt == "docx" else (hangul_sample(), "예산")
    one = await opened(data, fmt)
    here = one.thread(quote, ("human", "왜\n이 값인가요?"), ("agent", "표에서 왔습니다"), ("human", "좋습니다"),
                      prefix="two " if fmt == "docx" else "", suffix="")
    lost = one.thread("이 글은 파일에 없다", ("human", "어디로 갔나요?"))
    closed = one.thread("two" if fmt == "docx" else "검토", ("human", "끝난 의견"))
    one.server.artifacts["Letter"].store.update_many([closed], "human", "", status="resolved")
    copy, left = await one.copy(threads=True, proposals=False)
    comments = (await listed(copy, fmt, tmp_path))["comments"]
    assert [(comment["author"], comment["text"], comment["quote"], [(reply["author"], reply["text"]) for reply in comment["replies"]])
            for comment in comments] == [
        (OWNER, "왜 이 값인가요?", quote, [("Agent", "표에서 왔습니다"), (OWNER, "좋습니다")])]
    if fmt == "docx":
        assert main_part(copy).index("commentRangeStart") > main_part(copy).index("two")
    assert list(left) == [lost] and here not in left
    assert one.bytes == data and one.number == 1 and not any(event["type"] == "native-revision" for event in one.events)
    assert await one.copy(threads=False, proposals=False) == (data, {})


@needs_editors
async def test_a_copy_names_all_it_leaves_out(opened) -> None:
    """Catches: a header too long to be read, and the download lost with it; a thread left out unnamed."""
    data = tracked_hwpx()
    hangul = await opened(data, "hwpx")
    marked = hangul.thread("첫째 문단", ("human", "여기요"))
    lost = [hangul.thread(f"없는 글 {number}", ("human", "?")) for number in range(60)]
    copy, left = await hangul.copy(threads=True, proposals=True)
    assert copy == data and set(left) == {marked, *lost} and left[marked] == "its paragraph holds tracked changes"


def test_a_memo_that_cannot_be_named_does_not_cost_the_save(tmp_path: Path, monkeypatch) -> None:
    def broken(o: bytes, written: bytes) -> list[str]:
        raise ValueError("no such memo")

    monkeypatch.setattr("html_mcp_web.received.review.memos_gone", broken)
    file, out = tmp_path / "o.hwpx", tmp_path / "out.hwpx"
    file.write_bytes(hangul_sample())
    answer = worker.run({"do": "splice", "mode": "editor", "o": str(file), "n0": str(file), "n1": str(file), "pristine": None,
                         "rewrites": None, "known": None, "out": str(out)})
    assert "result" in answer and out.read_bytes() == hangul_sample()


@needs_editors
async def test_the_copy_for_sending_holds_the_proposals(opened, tmp_path: Path) -> None:
    data = hangul_sample()
    hangul = await opened(data, "hwpx")
    await propose(hangul, {"op": "propose_replace", "block": "b2", "find": "예산", "with": "비용"},
                  {"op": "propose_replace", "block": "b8", "find": "마지막", "with": "맨 끝"},
                  {"op": "propose_insert", "block": "b1", "text": " 끝."})
    cut = hangul.thread("지막 문단", ("human", "맞나요?"))
    copy, left = await hangul.copy(threads=True, proposals=True)
    # The memo cuts through p2's words, which cannot then be struck out.
    assert list(left) == ["p2"], left
    assert [(change.kind, change.text, change.author, change.paragraph) for change in hwpx_tracking.changes(copy)] == [
        ("insert", " 끝.", "Agent", 1), ("delete", "예산", "Agent", 2), ("insert", "비용", "Agent", 2)]
    assert [comment["text"] for comment in (await listed(copy, "hwpx", tmp_path))["comments"]] == ["맞나요?"]
    assert hangul.bytes == data and cut not in left
    assert [one["id"] for one in (await hangul.get("review"))["changes"]] == ["p1", "p2", "p3"]


@needs_editors
async def test_only_the_pages_owner_decides(opened, monkeypatch) -> None:
    word = await opened(review_docx())
    monkeypatch.setattr(accounts, "is_owner", lambda request: False)
    reply = await word.client.post(f"{BASE}/review/decide", json={"revision": 1, "ids": ["k0"], "accept": True})
    assert reply.status == 403 and word.number == 1
