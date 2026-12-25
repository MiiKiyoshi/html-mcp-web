"""The review of a received file edited in place, through its routes, with the editors' host and the real
worker: the owner's decisions on tracked changes and on the proposals held beside a Hangul file, the
comments written in the owner's name, and the copy for sending, which carries the threads."""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import uuid
import zipfile
from pathlib import Path
from urllib.parse import unquote

import pytest
from aiohttp.test_utils import TestClient, TestServer

pytest.importorskip("hwpx")

from html_mcp_web.comments import WRITER, DomPosition, TextAnchor  # noqa: E402
from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.native.host import HostRunner  # noqa: E402
from html_mcp_web.native.review import Review  # noqa: E402
from html_mcp_web.native.revisions import alias_folder  # noqa: E402
from html_mcp_web.received import hwpx_tracking, worker  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.server import HtmlReviewServer  # noqa: E402
from html_mcp_web.shared import accounts  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import BUNDLE, NODE, needs_editors  # noqa: E402
from tests.received import _zip, entries, hangul_sample, review_docx, tracked_hwpx, word_docx  # noqa: E402
from tests.test_mcp_server import available_port  # noqa: E402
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


@contextlib.contextmanager
def writing_as(account: str):
    """What is written in the comments, as the server writes it for a request of *account*'s."""
    token = WRITER.set(account)
    try:
        yield
    finally:
        WRITER.reset(token)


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
        import_file(tmp_path, config, data, f"Letter.{fmt}", port=available_port())
        server = HtmlReviewServer(load_config(config))
        app = server.create_app()
        app.on_startup.clear()
        app.on_cleanup.clear()
        client = TestClient(TestServer(app, port=server.config.port))  # where its own browser looks for it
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
async def test_a_change_that_cannot_be_decided_stays_and_is_named(opened) -> None:
    formatted = with_part(tracked_hwpx(), "Contents/header.xml", (
        '<hh:trackChange type="Insert" date="2026-12-20T09:03:00Z"', '<hh:trackChange type="CharShape" date="2026-12-20T09:03:00Z"'))
    hangul = await opened(formatted, "hwpx")
    assert [change["decidable"] for change in (await hangul.get("review"))["changes"]] == [True, True, False]
    said = (await hangul.decide(["k1", "k3"], status=400))["refused"]
    assert "덧붙인 말" in said and "k3" in said and "only in Hangul" in said, said
    assert hangul.bytes == formatted and hangul.number == 1
    answer = await hangul.decide("all")
    assert answer["revision"] == 2 and answer["stayed"] == 1 and "덧붙인 말" in answer["notes"][-1]
    assert [(change["before"], change["after"]) for change in (await hangul.get("review"))["changes"]] == [("", " 덧붙인 말")] \
        or [change["decidable"] for change in (await hangul.get("review"))["changes"]] == [False]
    said = (await hangul.decide("all", status=400))["refused"]
    assert "none of the 1" in said and "덧붙인 말" in said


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
    answer = await odd.decide("all")
    assert answer["revision"] == 2 and answer["stayed"] == 2
    assert "표시만 있는 글" in answer["notes"][-1] and "Lee" in answer["notes"][-1]
    marks = main_part(before)[main_part(before).index('<w:p><w:r><w:rPr><w:ins w:id="60"'):]
    assert marks in main_part(odd.bytes) and 'w:id="1"' not in main_part(odd.bytes)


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
    assert "none of the 2" in said and "표시만 있는 글" in said and odd.number == 1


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


def struck_memo() -> bytes:
    """The tracked sample with a memo among the words struck out in it."""
    memo = ('<hp:ctrl><hp:fieldBegin id="77" type="MEMO" name="" editable="1" dirty="1"><hp:parameters cnt="1" name="">'
            '<hp:stringParam name="Author">이작성</hp:stringParam></hp:parameters><hp:subList><hp:p id="10" paraPrIDRef="0" '
            'styleIDRef="0"><hp:run charPrIDRef="0"><hp:t>금액은?</hp:t></hp:run></hp:p></hp:subList></hp:fieldBegin></hp:ctrl>')
    return with_part(tracked_hwpx(), "Contents/section0.xml", (
        "지운말<hp:deleteEnd", f'지</hp:t>{memo}<hp:t>운</hp:t><hp:ctrl><hp:fieldEnd beginIDRef="77"/></hp:ctrl><hp:t>말<hp:deleteEnd'))


def test_an_accepted_deletion_names_its_memo(tmp_path: Path) -> None:
    """The worker's decide, on words struck out with a memo among them."""
    data = struck_memo()
    file, ids, out = tmp_path / "file.hwpx", tmp_path / "ids.json", tmp_path / "out.hwpx"
    file.write_bytes(data)
    ids.write_text("[1]")
    answer = worker.run({"do": "decide", "file": str(file), "ids": str(ids), "accept": True, "out": str(out)})
    assert answer == {"result": {"notes": ["went with the deleted words: the memo '금액은?' by 이작성"]}}
    assert "MEMO" not in section(out.read_bytes())


# An agent's plain edit beside tracked changes


@needs_editors
@pytest.mark.parametrize("op", [
    {"op": "set_text", "block": "b1", "text": "사업의 목표는 새 연구다."},
    {"op": "replace_text", "block": "b1", "find": "산학 연구", "with": "공동 연구"},
    {"op": "delete_block", "block": "b3"}, {"op": "set_cell", "cell": "t10.r1.c0", "text": "줄"}],
    ids=lambda op: op["op"])
async def test_an_agents_edit_never_decides_a_tracked_change(opened, tmp_path: Path, op: dict) -> None:
    """Catches: struck-out words back in the text, and the owner's open changes gone, by a plain edit."""
    data = review_docx()
    word = await opened(data)
    said = (await word.edit(op, status=400))["refused"]
    assert "tracked" in said and "propose" in said, said
    assert word.bytes == data and word.number == 1
    # In the same paragraph, beside the marks, an edit goes through and leaves them.
    await word.edit({"op": "replace_text", "block": "b1", "find": "사업", "with": "과제"})
    was, now = (await listed(data, "docx", tmp_path), await word.get("review"))
    assert [(one["id"], one["before"], one["after"]) for one in now["changes"]] == [
        (one["id"], one["before"], one["after"]) for one in was["changes"]]
    assert "과제" in main_part(word.bytes)


@needs_editors
@needs_browser
async def test_new_blocks_in_a_file_with_tracked_changes(opened) -> None:
    """Catches: new blocks put beside a paragraph's tracked end, which would be decided with it; a Hangul file's
    changes gone, or new blocks taken for proposals; an operation without a name answered as a fault."""
    new = {"op": "insert_blocks", "after": "b0", "html": "<p>New <b>words</b></p>"}
    data = word_docx("<w:p><w:r><w:t>Alpha</w:t></w:r></w:p>"
                     '<w:p><w:pPr><w:rPr><w:ins w:id="1" w:author="Kim" w:date="2026-12-20T09:00:00Z"/></w:rPr></w:pPr>'
                     '<w:ins w:id="2" w:author="Kim" w:date="2026-12-20T09:00:00Z"><w:r><w:t>Beta</w:t></w:r></w:ins></w:p>'
                     "<w:p><w:r><w:t>Gamma</w:t></w:r></w:p>")
    word = await opened(data)
    assert (await word.post("read"))["text"].splitlines()[1].endswith("{inserted: ¶}")
    assert "end of b1 is a tracked change" in (await word.edit({**new, "after": "b1"}, status=400))["refused"]
    assert "op 2: it names no operation" in (await word.edit(new, {"foo": 1}, status=400))["refused"]
    assert word.bytes == data
    assert (await word.edit(new))["changed"] == ["b1"]
    assert [one["after"] for one in (await word.get("review"))["changes"]] != []


@needs_editors
@needs_browser
async def test_new_blocks_in_a_hangul_file_leave_its_tracked_changes(opened) -> None:
    hangul = await opened(tracked_hwpx(), "hwpx")
    was = (await hangul.get("review"))["changes"]
    new = {"op": "insert_blocks", "after": "b0", "html": "<p>New words</p>"}
    said = await hangul.edit(new, {"op": "propose_insert", "block": "b2", "text": "x"}, status=400)
    assert "a batch of their own" in said["refused"]
    assert (await hangul.edit(new))["changed"] == ["b1"]
    now = (await hangul.get("review"))["changes"]
    assert len(was) == 3 and [(one["before"], one["after"]) for one in now] == [(one["before"], one["after"]) for one in was]


@needs_editors
async def test_the_splice_refuses_what_the_host_lets_through(opened, tmp_path: Path) -> None:
    """The second wall: the host's answer with the marks of a paragraph gone."""
    data = review_docx()
    word = await opened(data)
    host = word.coordinator.host

    async def careless(path, fmt, ops, workdir, author="Agent") -> dict:
        n0, n1 = Path(workdir) / "n0.docx", Path(workdir) / "n1.docx"
        n0.write_bytes(data)
        n1.write_bytes(edit(data, "모두 ", ""))
        return {"applied": 1, "rewrites": [], "blocks": ["b2"], "n0": n0, "n1": n1}

    word.coordinator.host = type("Careless", (), {"edit": staticmethod(careless)})()
    said = (await word.edit({"op": "set_text", "block": "b2", "text": "x"}, status=400))["refused"]
    assert "only the owner decides" in said and word.bytes == data
    word.coordinator.host = host


@needs_editors
async def test_the_request_does_not_choose_a_comments_author(opened) -> None:
    word = await opened(review_docx())
    for by in (None, "owner"):
        for field, value in (("author", "Kim"), ("replies", [{"author": "Kim", "text": "네"}])):
            said = await word.edit({"op": "comment_in_file", "block": "b0", "find": "첫", "text": "왜죠?", field: value},
                                   status=400, **({"by": by} if by else {}))
            assert field in said["refused"]
    assert word.number == 1


@needs_editors
async def test_a_visitor_writes_and_deletes_only_as_themselves(opened, monkeypatch) -> None:
    """Catches: a visitor of a shared page deleting the owner's or a colleague's comment, writing in the
    agent's or the owner's name, or taking back what the owner did."""
    word = await opened(review_docx())
    decided = await word.decide(["k0"])
    mine = await word.edit({"op": "comment_in_file", "block": "b0", "find": "첫", "text": "내 말"}, by="owner")

    def visiting(request) -> bool:
        request["account"] = "visitor"
        return False

    async def refused(path: str, **body) -> None:
        before = word.bytes
        reply = await word.client.post(f"{BASE}/{path}", json=body)
        assert reply.status == 403 and word.bytes == before, await reply.text()

    monkeypatch.setattr(accounts, "is_owner", visiting)
    for batch in (decided["batch"], mine["batch"]):
        await refused("undo", batch=batch)
    for comment in (await word.get("review"))["comments"]:
        for by in ({"by": "owner"}, {}):
            await refused("edit", revision=word.number, ops=[{"op": "delete_comment", "comment": comment["id"]}], **by)
    # Their own is signed with their account whatever the request says, and is theirs to take away.
    for by in ({"by": "owner"}, {}):
        made = await word.edit({"op": "comment_in_file", "block": "b0", "find": "문단", "text": "방문"}, **by)
        written = next(comment for comment in (await word.get("review"))["comments"] if comment["text"] == "방문")
        assert written["author"] == "visitor"
        if by:
            await word.edit({"op": "delete_comment", "comment": written["id"]})
        else:
            await word.post("undo", batch=made["batch"])
        assert not any(comment["text"] == "방문" for comment in (await word.get("review"))["comments"])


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
                           {"op": "propose_insert", "block": "b4", "text": " (안)"})
    assert answer["proposed"] == ["p1", "p2", "p3"] and answer["revision"] == 1 and answer["batch"] is None
    assert hangul.bytes == data and hangul.number == 1
    assert (hangul_state(tmp_path)).is_file()
    assert hangul.events[-1] == {"type": "native-review", "alias": "Letter", "revision": 1}
    held = (await hangul.get("review"))["changes"]
    assert [(one["id"], one["held"], one["kind"], one["block"], one["before"], one["after"], one["author"], one["decidable"])
            for one in held] == [("p1", True, "replace", "b2", "예산", "비용", "Agent", True),
                                 ("p2", True, "delete", "b8", "마지막 ", "", "Agent", True),
                                 ("p3", True, "insert", "b4", "", " (안)", "Agent", True)]
    # Accepted, it edits its one block, wherever that stands by now.
    await hangul.edit({"op": "insert_paragraph", "after": "b0", "text": "새 문단"})
    assert [one["block"] for one in (await hangul.get("review"))["changes"]] == ["b3", "b9", "b5"]
    answer = await hangul.decide(["p1"])
    assert answer["revision"] == 3 and answer["changed"] == ["b3"] and hangul.coordinator.revisions.current().by == "owner"
    assert "둘째 문단: 비용 검토" in section(hangul.bytes)
    # Rejected, it goes, and the file stays.
    before = hangul.bytes
    answer = await hangul.decide(["p2"], False)
    assert answer["revision"] == 3 and answer["batch"] is None and hangul.bytes == before
    assert [one["id"] for one in (await hangul.get("review"))["changes"]] == ["p3"]
    # A paragraph that changed since refuses, by name.
    await hangul.edit({"op": "replace_text", "block": "b5", "find": "동의합니다", "with": "찬성합니다"})
    review = await hangul.get("review")
    assert [(one["id"], one["block"], one["decidable"]) for one in review["changes"]] == [("p3", None, False)]
    before = hangul.bytes
    for ids in (["p3"], "all"):  # nothing else is there to accept
        said = (await hangul.decide(ids, status=400))["refused"]
        assert "p3" in said and "(안)" in said and "changed since" in said, said
    assert hangul.bytes == before
    assert "p9" in (await hangul.decide(["p9"], status=400))["refused"]
    await hangul.decide("all", False)
    assert (await hangul.get("review"))["changes"] == []
    # An id is not given twice.
    assert (await propose(hangul, {"op": "propose_insert", "block": "b1", "text": "."}))["proposed"] == ["p4"]


async def cells(hangul: Opened, **texts: str) -> None:
    """Writes cells of hangul_sample()'s table by their row and column (r0c1="70")."""
    await hangul.edit(*({"op": "set_cell", "cell": f"t5.{name[:2]}.{name[2:]}", "text": text} for name, text in texts.items()))


async def standing(hangul: Opened) -> dict[str, tuple[str | None, bool]]:
    return {one["id"]: (one["block"], one["decidable"]) for one in (await hangul.get("review"))["changes"]}


@needs_editors
@pytest.mark.parametrize(("start", "old", "new", "then"), [
    ({"r0c0": "30", "r0c1": "70"}, "30", "35", {"r0c0": "70", "r0c1": "30"}),
    ({"r0c0": "-", "r0c1": "-"}, "-", "100", {"r0c0": "5", "r0c2": "-"}),
    ({"r0c0": "30"}, "30", "35", {"r0c1": "김영희"})], ids=["swapped", "as-many", "its-row"])
async def test_a_held_proposal_never_lands_in_another_cell(opened, start, old, new, then) -> None:
    """Catches: a proposal for one cell made in the cell that came to read the same."""
    hangul = await opened(hangul_sample(), "hwpx")
    await cells(hangul, **start)
    await propose(hangul, {"op": "propose_replace", "block": "t5.r0.c0.p0", "find": old, "with": new})
    assert await standing(hangul) == {"p1": ("t5.r0.c0.p0", True)}
    number = hangul.number
    await cells(hangul, **then)
    before = hangul.bytes
    one, = (await hangul.get("review"))["changes"]
    assert (one["block"], one["decidable"]) == (None, False) and one["why"]
    for ids in (["p1"], "all"):
        said = (await hangul.decide(ids, status=400))["refused"]
        assert "p1" in said and one["why"] in said, said
    # The copy for sending goes by the same rule.
    copy, left = await hangul.copy(proposals=True)
    assert left == {"p1": one["why"]} and hwpx_tracking.changes(copy) == []
    assert hangul.bytes == before
    # Once the row reads as it did, it stands again; and it can always be rejected.
    await hangul.post("restore", revision=number)
    assert await standing(hangul) == {"p1": ("t5.r0.c0.p0", True)}
    await cells(hangul, **then)
    await hangul.decide(["p1"], False)
    assert await standing(hangul) == {}


@needs_editors
async def test_a_held_proposal_in_the_text_goes_by_its_neighbours(opened) -> None:
    hangul = await opened(hangul_sample(), "hwpx")
    await propose(hangul, {"op": "propose_replace", "block": "b2", "find": "예산", "with": "비용"},
                  {"op": "propose_insert", "block": "b8", "text": " 끝."}, {"op": "propose_insert", "block": "h0.p0", "text": "!"})
    # Far off, the file may change.
    await hangul.edit({"op": "insert_paragraph", "after": "b0", "text": "새 문단"})
    assert await standing(hangul) == {"p1": ("b3", True), "p2": ("b9", True), "p3": ("h0.p0", True)}
    # Another paragraph comes to read as p1's did, which reads otherwise by then.
    await hangul.edit({"op": "set_text", "block": "b3", "text": "셋째"}, {"op": "set_text", "block": "b1", "text": "둘째 문단: 예산 검토"})
    assert await standing(hangul) == {"p1": (None, False), "p2": ("b9", True), "p3": ("h0.p0", True)}


@needs_editors
async def test_deciding_one_proposal_leaves_the_others_standing(opened) -> None:
    """Catches: the second of two on one word lost when the first is accepted, or when that is undone."""
    hangul = await opened(hangul_sample(), "hwpx")
    await hangul.edit({"op": "set_text", "block": "b2", "text": "예산과 예산과 예산"})
    await propose(hangul, {"op": "propose_replace", "block": "b2", "find": "예산", "with": "비용", "nth": 1},
                  {"op": "propose_replace", "block": "b2", "find": "예산", "with": "돈", "nth": 3},
                  {"op": "propose_replace", "block": "b3", "find": "성명", "with": "이름"})
    answer = await hangul.decide(["p1"])
    assert await standing(hangul) == {"p2": ("b2", True), "p3": ("b3", True)}
    await hangul.post("undo", batch=answer["batch"])
    assert await standing(hangul) == {"p2": ("b2", True), "p3": ("b3", True)}
    await hangul.decide(["p2"])
    assert "예산과 예산과 돈" in section(hangul.bytes)
    assert await standing(hangul) == {"p3": ("b3", True)}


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
async def test_the_copy_for_sending_holds_the_owners_words_alone(opened, tmp_path: Path, fmt: str) -> None:
    """Catches: what the agent and a colleague wrote to the owner sent along with the owner's comments."""
    data, quote, prefix = (word_docx("<w:p><w:r><w:t>Alpha one two one</w:t></w:r></w:p><w:p><w:r><w:t>Beta two</w:t></w:r></w:p>"),
                           "one", "Alpha one two ") if fmt == "docx" else (hangul_sample(), "예산", "둘째 문단: ")
    one = await opened(data, fmt)
    suffix = "" if fmt == "docx" else " 검토"
    here = one.thread(quote, ("human", "왜\n이 값인가요?"), ("agent", "표에서 왔습니다"), ("human", "좋습니다"),
                      prefix=prefix, suffix=suffix)
    with writing_as("Lee"):
        one.server.artifacts["Letter"].store.reply(here, "저는 반대입니다", "human")
    theirs = one.thread("Beta" if fmt == "docx" else "본문", ("agent", "여기를 봐 주세요"), ("human", "네"),
                        suffix=" two" if fmt == "docx" else " 첫째 문단입니다.")
    lost = one.thread("이 글은 파일에 없다", ("human", "어디로 갔나요?"))
    closed = one.thread("two" if fmt == "docx" else "검토", ("human", "끝난 의견"))
    one.server.artifacts["Letter"].store.update_many([closed], "human", "", status="resolved")

    def said(comments: list[dict]) -> list:
        return [(comment["author"], comment["text"], comment["quote"], [(reply["author"], reply["text"]) for reply in comment["replies"]])
                for comment in comments]

    copy, left = await one.copy(threads=True)
    assert said((await listed(copy, fmt, tmp_path))["comments"]) == [(OWNER, "왜 이 값인가요?", quote, [(OWNER, "좋습니다")])]
    assert set(left) == {lost, theirs} and "somebody" in left[theirs]
    everything = b"".join(payload for _, payload in entries(copy).values()).decode("utf-8", "replace")
    assert not any(word in everything for word in ("표에서 왔습니다", "반대입니다", "여기를 봐", "Lee"))
    copy, left = await one.copy(threads=True, answers=True)
    first, second = sorted(said((await listed(copy, fmt, tmp_path))["comments"]), key=lambda comment: comment[2] != quote)
    assert first == (OWNER, "왜 이 값인가요?", quote, [("Agent", "표에서 왔습니다"), (OWNER, "좋습니다"), ("Lee", "저는 반대입니다")])
    assert second[:2] == ("Agent", "여기를 봐 주세요") and second[3] == [(OWNER, "네")]
    if fmt == "docx":
        assert main_part(copy).index("commentRangeStart") > 0 and list(left) == [lost]
    assert one.bytes == data and one.number == 1 and not any(event["type"] == "native-revision" for event in one.events)
    assert await one.copy() == (data, {})


@needs_editors
async def test_a_comment_and_a_proposal_on_one_paragraph_both_go_into_the_copy(opened, tmp_path: Path) -> None:
    """Catches: the comments, written first, taken for a change of the paragraph a proposal waits for."""
    hangul = await opened(hangul_sample(), "hwpx")
    hangul.thread("예산", ("human", "맞나요?"), prefix="둘째 문단: ", suffix=" 검토")
    await hangul.edit({"op": "propose_replace", "block": "b2", "find": "검토", "with": "새낱말"})
    copy, left = await hangul.copy(threads=True, proposals=True)
    there = await listed(copy, "hwpx", tmp_path)
    assert left == {} and [comment["text"] for comment in there["comments"]] == ["맞나요?"]
    assert "새낱말" in entries(copy)["Contents/section0.xml"][1].decode()


@needs_editors
@pytest.mark.parametrize("by", ["agent", "owner"])
async def test_a_comment_goes_on_words_in_a_tracked_change(opened, by: str) -> None:
    """Catches: a comment refused as if it decided the change it stands on, or one that does decide it."""
    word = await opened(review_docx(), "docx")
    before = (await word.get("review"))["changes"]
    await word.edit({"op": "comment_in_file", "block": "b1", "find": "산학", "text": "왜요?"}, **({"by": "owner"} if by == "owner" else {}))
    now = await word.get("review")
    assert now["changes"] == before and ("왜요?", "산학") in [(one["text"], one["quote"]) for one in now["comments"]]


@needs_editors
async def test_a_long_first_comment_keeps_its_answers_in_the_copy(opened, tmp_path: Path) -> None:
    """Catches: "not in it" said of a thread that is, because the host's list cuts a long comment."""
    word = await opened(word_docx("<w:p><w:r><w:t>Alpha one</w:t></w:r></w:p>"))
    word.thread("one", ("human", "긴 말 " * 700), ("human", "답"), prefix="Alpha ")
    copy, left = await word.copy(threads=True)
    comment, = (await listed(copy, "docx", tmp_path))["comments"]
    assert left == {} and [reply["text"] for reply in comment["replies"]] == ["답"]


@needs_editors
@pytest.mark.parametrize(("text", "quote", "prefix", "suffix", "at"), [
    ("Price 45 won|Page 30", "30", "Price ", " won Page 30", None),  # the words are gone, others read the same
    ("Page 30|Price 30 won", "30", "Price ", " won", ("b1", 1)),
    ("Price 30 won|Price 30 won", "30", "Price ", " won", None),  # nothing tells the two apart
    ("Alpha one two one", "one", "Alpha one two ", "", ("b0", 2)),
    ("In all the total is 30 dollars", "30", "In all the total is ", " won", ("b0", 1)),  # edited on one side
    ("a 30 b", "30", "Price ", " b", None),
    ("the whole of a long sentence stays", "whole of a long sentence", "In a ", " ends", ("b0", 1)),
    ("30", "30", "", "", ("b0", 1)),
    ("30|text", "30", "a table's other cell ", "more of another row", None)])
async def test_a_comment_goes_into_the_copy_only_where_its_place_is_certain(opened, tmp_path, text, quote, prefix, suffix, at) -> None:
    word = await opened(word_docx("".join(f"<w:p><w:r><w:t>{one}</w:t></w:r></w:p>" for one in text.split("|"))))
    id = word.thread(quote, ("human", "?"), prefix=prefix, suffix=suffix)
    copy, left = await word.copy(threads=True)
    comments = (await listed(copy, "docx", tmp_path))["comments"]
    if at is None:
        assert comments == [] and list(left) == [id] and "not certain" in left[id]
    else:
        assert left == {} and [(comment["block"], comment["quote"]) for comment in comments] == [(at[0], quote)]
        before = main_part(copy).split("<w:body>")[1].split("<w:commentRangeStart")[0]
        assert before.split("<w:p>")[-1].count(quote) == at[1] - 1


@needs_editors
async def test_the_copy_leaves_behind_what_the_text_no_longer_says(opened) -> None:
    """Catches: the preview and pictures of the file as it was, sent with the file as it is."""
    from tests.received import sample_png

    parts = [(name, "공문 제목\r\n둘째 문단: 예산 검토".encode() if name == "Preview/PrvText.txt" else payload, info.compress_type)
             for name, (info, payload) in entries(hangul_sample()).items()] + [("Preview/PrvImage.png", sample_png(), 0)]
    hangul = await opened(_zip(parts), "hwpx")
    await hangul.edit({"op": "replace_text", "block": "b2", "find": "예산", "with": "비용"})
    before = hangul.bytes
    copy, _ = await hangul.copy()
    said = entries(copy)
    assert "Preview/PrvImage.png" not in said
    assert "예산" not in said["Preview/PrvText.txt"][1].decode() and "비용 검토" in said["Preview/PrvText.txt"][1].decode()
    assert hangul.bytes == before and "예산" in entries(before)["Preview/PrvText.txt"][1].decode()


@needs_editors
async def test_a_copy_names_all_it_leaves_out(opened) -> None:
    """Catches: a header too long to be read, and the download lost with it; a thread left out unnamed; a
    host started for each of them."""
    data = tracked_hwpx()
    hangul = await opened(data, "hwpx")
    marked = hangul.thread("첫째 문단", ("human", "여기요"), prefix="공문 제목 본문 넣은말", suffix="입니다. 굵은")
    lost = [hangul.thread(f"없는 글 {number}", ("human", "?")) for number in range(60)]
    copy, left = await hangul.copy(threads=True, proposals=True)
    assert copy == data and set(left) == {marked, *lost} and left[marked] == "its paragraph holds tracked changes"


@needs_editors
async def test_a_memo_deleted_by_a_decision_is_named_when_typing_was_saved_before_it(opened) -> None:
    """Review of PR 3, 6. A decision's notes have no summary in front. Catches: the memo's taken for one
    and dropped, as the decision is brought onto the typing the editor gave up for it."""
    one = await opened(struck_memo(), "hwpx")
    office, tell = one.coordinator, one.coordinator.broadcast
    office.editor_open, office.flush_seconds = lambda: True, 30

    async def page(message: dict) -> None:
        await tell(message)
        if message["type"] == "native-flush":
            async def own() -> None:
                async with office.lock:
                    now = office.revisions.current()
                    typed = with_part(one.bytes, "Contents/section0.xml", ("마지막 문단입니다.", "마지막 문단입니다. 덧붙임"))
                    await office._written(typed, "owner", None, [], now)
                office._flushes[message["token"]].set()
            asyncio.ensure_future(own())
    office.broadcast = page
    answer = await one.post("review/decide", revision=1, ids=["k1"], accept=True)
    assert answer["revision"] == 3 and "덧붙임" in section(one.bytes) and "MEMO" not in section(one.bytes)
    assert "went with the deleted words: the memo '금액은?' by 이작성" in answer["notes"]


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
    cut = hangul.thread("지막 문단", ("human", "맞나요?"), prefix="각주가 있는 문단 마", suffix="입니다.")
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
