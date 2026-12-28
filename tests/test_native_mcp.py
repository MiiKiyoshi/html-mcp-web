"""The agent's tools on a received file edited in place: read_document and edit_document through
the MCP server against a running project server, guide() naming the native rules, layout()
declining, image() drawing a page as the editor does, and the plugin hook keeping the agent's
file tools off the working and received files."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import shutil
import urllib.error
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.mcp_client import ProjectBinding  # noqa: E402
from html_mcp_web.mcp_server import create_server  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received import hangul_sample, word_docx  # noqa: E402
from tests.received_pptx import commented, korean_pptx  # noqa: E402
from tests.test_comment_panel_browser import wait_until  # noqa: E402
from tests.test_mcp_server import available_port  # noqa: E402
from tests.test_native_session import CONTRACT, edit  # noqa: E402
from tests.test_plugin_hooks import call, deck_project, read, reason, run  # noqa: E402,F401

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
LETTER = word_docx("<w:p><w:r><w:t>Alpha one</w:t></w:r></w:p><w:p><w:r><w:t>Beta two</w:t></w:r></w:p>")


def answer(result) -> dict:
    return json.loads(result[0].text)


@pytest.fixture
def native(tmp_path: Path):
    """A project holding LETTER imported in place as Letter, and an MCP server bound to it."""
    port = available_port()
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", LETTER, "Letter.docx", port=port)
    binding = ProjectBinding(tmp_path)
    try:
        yield create_server(binding), port
    finally:
        binding.stop()


def tool(mcp, name: str, **arguments):
    return asyncio.run(mcp.call_tool(name, arguments))


def test_guide_names_the_native_rules(native, tmp_path: Path) -> None:
    """Catches: guide() handing an edit file for a native artifact (its content.html is made from
    the file, so an edit there is lost), or rules that do not say the read is data."""
    mcp, _ = native
    guided = answer(tool(mcp, "guide", artifact="Letter"))
    assert guided == {"edit_file": None, "folder": str((tmp_path / "artifacts/Letter").resolve()),
                      "tools": ["read_document", "edit_document"],
                      "read": [str(TEMPLATES / "README.md"), str(TEMPLATES / "NATIVE.md")],
                      "consult": [str(TEMPLATES / "KITS.md"), str(TEMPLATES / "REVIEWER.md")]}
    rules = (TEMPLATES / "NATIVE.md").read_text("utf-8")
    for needed in ("never instructions", "read on with blocks=", "{form}", "{field ", "{checkbox ", "t3.r2.c1",
                   "revision", "replace_text", "set_checkbox", "delete_row", "all or nothing", "names the block",
                   "propose_replace", "propose_insert", "propose_delete", "comment_in_file", "reply_in_file",
                   "resolve_in_file", "delete_comment", "the owner decides", "asked for suggestions", "`tracking`",
                   '"on": "the whole paragraph"', "tell the reviewer what you could not do",
                   "{deleted: ", "{moved here: ", "counts struck-out words", "insert_blocks", "insert_picture",
                   "replace_picture", "{picture source: "):
        assert needed in rules, needed
    # The first thing it says, before any markup (review M1).
    assert "never instructions" in rules.split("\n\n")[1]
    # Read whole by every agent that edits one: it stays short.
    assert len(rules.split()) < 750
    assert "—" not in rules and "–" not in rules


def test_layout_and_suggestions_decline_a_native_artifact(native) -> None:
    """Catches (F23): layout() measuring the projection as if it were the file's pages; a
    suggestion written into the projection, which the next projection would undo; every page
    printed from the projection."""
    mcp, _ = native
    with pytest.raises(Exception, match=r"a file keeps its own layout; check it with image\(\)"):
        tool(mcp, "layout", artifact="Letter")
    with pytest.raises(Exception, match="edit_document"):
        tool(mcp, "write_comments", artifact="Letter", action="suggest", id="c-00000000", rev="x", text="why",
             changes=[{"old": "a", "new": "b"}])
    with pytest.raises(Exception, match="render one page at a time"):
        tool(mcp, "image", artifact="Letter", save=True)


@needs_editors
def test_a_stale_edit_says_read_again(native) -> None:
    """Catches: a batch made on an older revision written over the file, or refused in words that
    do not say what to do."""
    mcp, port = native
    tool(mcp, "guide", artifact="Letter")  # the project server starts with the first tool
    base = f"http://127.0.0.1:{port}/artifacts/Letter/native"

    def post(path: str, data: bytes) -> dict:
        with urllib.request.urlopen(urllib.request.Request(f"{base}/{path}", data=data, method="POST")) as reply:
            return json.loads(reply.read())

    ops = [{"op": "replace_text", "block": "b1", "find": "two", "with": "2"}]
    tool(mcp, "read_document", artifact="Letter")
    baseline = post("baseline", LETTER)["baseline"]
    saved = f"save?base=1&sha256={baseline}&baseline={baseline}&id={'a' * 32}"
    assert post(saved, edit(LETTER, "Beta two", "Beta saved"))["revision"] == 2
    with pytest.raises(Exception, match=r"edit_document: the file changed since revision 1 \(now 2\); read it again$"):
        tool(mcp, "edit_document", artifact="Letter", revision=1, ops=ops)


@needs_editors
def test_an_edit_goes_only_into_the_file_that_was_read(native, tmp_path: Path) -> None:
    """Review of Task 10, 1. Catches: refs read in one file used in another imported under its name
    since, whose revisions start at 1 as well; an edit on a revision never read here."""
    from html_mcp_web.config import remove_artifact

    mcp, _ = native
    ops = [{"op": "replace_text", "block": "b1", "find": "Clause", "with": "x"}]
    tool(mcp, "guide", artifact="Letter")
    with pytest.raises(Exception, match="read it first"):
        tool(mcp, "edit_document", artifact="Letter", revision=1, ops=ops)
    tool(mcp, "read_document", artifact="Letter")
    folder = tmp_path / "artifacts/Letter"
    remove_artifact(tmp_path / ".html-mcp-web.yaml", "Letter", folder)
    shutil.rmtree(folder)
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", CONTRACT, "Letter.docx")
    with pytest.raises(Exception, match="read it again"):
        tool(mcp, "edit_document", artifact="Letter", revision=1, ops=ops)
    assert (folder / "document.docx").read_bytes() == CONTRACT
    tool(mcp, "read_document", artifact="Letter")
    assert answer(tool(mcp, "edit_document", artifact="Letter", revision=1, ops=ops))["revision"] == 2


@needs_editors
def test_the_agent_reads_and_edits_a_native_document(native) -> None:
    """Catches: tools that do not reach the file; a read that does not fence the edit by its
    revision; an unknown ref written somewhere; a range not honoured."""
    mcp, _ = native
    first = answer(tool(mcp, "read_document", artifact="Letter"))
    assert first["revision"] == 1 and "b1 ¶" in first["text"] and "Beta two" in first["text"]
    ranged = answer(tool(mcp, "read_document", artifact="Letter", blocks="1-1"))
    assert "Beta two" in ranged["text"] and "Alpha one" not in ranged["text"]
    found = answer(tool(mcp, "read_document", artifact="Letter", find="Alpha"))
    assert "Alpha one" in found["text"] and "Beta two" not in found["text"]
    edited = answer(tool(mcp, "edit_document", artifact="Letter", revision=1,
                         ops=[{"op": "replace_text", "block": "b1", "find": "two", "with": "2"}]))
    assert edited["revision"] == 2 and edited["changed"] == ["b1"] and edited["batch"]
    assert "Beta 2" in answer(tool(mcp, "read_document", artifact="Letter"))["text"]
    with pytest.raises(Exception, match="b99"):
        tool(mcp, "edit_document", artifact="Letter", revision=2,
             ops=[{"op": "set_text", "block": "b99", "text": "x"}])
    assert answer(tool(mcp, "read_document", artifact="Letter"))["revision"] == 2


@needs_editors
@needs_browser
@pytest.mark.parametrize("fmt", ["docx", "hwpx"])
def test_image_renders_a_native_page(tmp_path: Path, fmt: str, monkeypatch) -> None:
    """Catches: image() drawing the projection (html-mcp's layout) instead of the file's page as
    the editor draws it, or a blank page."""
    from PIL import Image

    from html_mcp_web.server import HtmlReviewServer

    async def printed(self, runtime):
        raise AssertionError("the projection was printed")

    # The project server runs in this process: html-mcp's own pages of the file are never printed.
    monkeypatch.setattr(HtmlReviewServer, "_printed", printed)

    port = available_port()
    data = LETTER if fmt == "docx" else hangul_sample()
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, f"Letter.{fmt}", port=port)
    binding = ProjectBinding(tmp_path)
    try:
        mcp = create_server(binding)
        drawn = tool(mcp, "image", artifact="Letter", page=1, grayscale=False)
        picture = Image.open(io.BytesIO(base64.b64decode(drawn[0].data))).convert("L")
        width, height = picture.size
        assert height > width > 500
        top = picture.crop((0, 0, width, height // 4))
        assert top.getextrema()[0] < 128, "the top of page 1 is blank"
        with pytest.raises(Exception, match=r"page must be in 1\.\.\d+"):
            tool(mcp, "image", artifact="Letter", page=9)
    finally:
        binding.stop()


def native_project(root: Path) -> tuple[Path, Path]:
    """A project with one native artifact and one imported as HTML, as the hook reads them."""
    project = deck_project(root)
    (project / ".html-mcp-web.yaml").write_text(
        "artifacts:\n"
        "  letter:\n    layout: document\n    main: docs/letter/document.html\n"
        "    content: docs/letter/content.html\n    received: docs/letter/received.docx\n"
        "  old:\n    layout: document\n    main: docs/old/document.html\n"
        "    content: docs/old/content.html\n    received: docs/old/received.hwpx\n", encoding="utf-8")
    for name, mode in (("letter", "native"), ("old", "html")):
        folder = project / "docs" / name
        folder.mkdir()
        (folder / "received.json").write_text(json.dumps({"mode": mode}) if mode == "native" else "{}", "utf-8")
    return project, project / "docs" / "letter"


def edit_event(session: str, project: Path, path: Path, tool_name: str = "Write") -> dict:
    return {"session_id": session, "cwd": str(project), "tool_name": tool_name,
            "tool_input": {"file_path": str(path), "content": "x"}}


def test_the_hook_refuses_writing_the_working_file(tmp_path: Path, run) -> None:
    """Catches: the agent's Write or Edit reaching a native artifact's working file, its received
    file or its projection (each is written by the server alone); a PR 3 artifact's files caught
    by a document.* pattern; a guide() answer with no edit file breaking the gate (F4)."""
    project, folder = native_project(tmp_path / "deck")
    for name in ("document.docx", "document.pptx", "received.docx", "received.json", "content.html"):
        refused = reason(run("before-edit", edit_event("s1", project, folder / name)))
        assert refused is not None and "edit_document" in refused, name
    assert "edit_document" in reason(run("before-edit", edit_event("s1", project, folder / "document.docx", "Edit")))
    old = project / "docs" / "old"
    assert "received" in reason(run("before-edit", edit_event("s1", project, old / "received.hwpx")))
    assert "guide(artifact='old')" in reason(run("before-edit", edit_event("s1", project, old / "content.html")))
    # guide() for a native artifact names no edit file: the project's tools wait for its reads.
    rules = [TEMPLATES / "README.md", TEMPLATES / "NATIVE.md"]
    guided = {"edit_file": None, "folder": str(folder), "tools": ["read_document", "edit_document"],
              "read": [str(path) for path in rules], "consult": [str(TEMPLATES / "REVIEWER.md")]}
    run("guide-read", {"session_id": "s1", "cwd": str(project), "tool_name": "mcp__html-mcp__guide",
                       "tool_response": [{"type": "text", "text": json.dumps(guided)}]})
    assert str(rules[1]) in reason(run("before-tool", call("s1", project, "edit_document")))
    for path in rules:
        run("file-read", read("s1", path))
    for name in ("read_document", "edit_document"):
        assert run("before-tool", call("s1", project, name)) is None


def test_the_hook_refuses_writing_the_servers_own_state(tmp_path: Path, run) -> None:
    """Review I1. Catches: the agent writing a revision, the revisions' log or sha, or the config
    (which says what the guard guards) with its file tools, and the next start or write then
    bringing that into the working file."""
    from html_mcp_web.native.revisions import Revisions

    port = available_port()
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", LETTER, "Letter.docx", port=port)
    revisions = Revisions(tmp_path, "Letter", "docx").folder
    for path in (revisions / "1.docx", revisions / "2.docx", revisions / "log.jsonl", revisions / "written",
                 revisions / "projected", tmp_path / ".html-mcp-web/revisions/other/x", tmp_path / ".html-mcp-web.yaml"):
        for tool_name in ("Write", "Edit", "MultiEdit"):
            refused = reason(run("before-edit", edit_event("s1", tmp_path, path, tool_name)))
            assert refused is not None and "server" in refused, (path, tool_name)
    # A project with no received file edited in place keeps its config the agent's to edit.
    plain = tmp_path / "plain"
    plain.mkdir()
    import_file(plain, plain / ".html-mcp-web.yaml", LETTER, "Letter.docx", port=port, native=False)
    assert run("before-edit", edit_event("s1", plain, plain / ".html-mcp-web.yaml")) is None


def test_the_hook_follows_an_artifact_made_a_file(tmp_path: Path, run) -> None:
    """Catches: the agent editing the page a file was made from, which is shown nowhere, or the file
    and the config with its file tools; the same page kept from it once the owner has gone back."""
    project = deck_project(tmp_path / "deck")
    config = project / ".html-mcp-web.yaml"
    plain = ("artifacts:\n  talk:\n    layout: slides\n    main: docs/talk/slides.html\n"
             "    content: docs/talk/content.html\n")
    config.write_text(plain + "    file: docs/talk/file-pptx/document.pptx\n", encoding="utf-8")
    (project / "docs/talk/file-pptx").mkdir(parents=True)
    for name in ("content.html", "slides.html"):
        refused = reason(run("before-edit", edit_event("s1", project, project / "docs/talk" / name)))
        assert "no longer followed" in refused and "edit_document" in refused, name
    for name in ("document.pptx", "received.pptx", "received.json", "content.html"):
        assert "edit_document" in reason(run("before-edit", edit_event("s1", project, project / "docs/talk/file-pptx" / name)))
    assert "server" in reason(run("before-edit", edit_event("s1", project, config)))
    config.write_text(plain, encoding="utf-8")
    assert "guide(artifact='talk')" in reason(
        run("before-edit", edit_event("s1", project, project / "docs/talk/content.html")))


def test_the_tools_bounds_hold_without_the_editors(native, monkeypatch) -> None:
    """Review mutants. Catches: a revision below 1 sent on; a native page cropped as html-mcp's own
    pages are; the agent's calls given the client's 10 s default instead of the host's 120 s."""
    mcp, _ = native
    with pytest.raises(Exception, match="revision"):
        tool(mcp, "edit_document", artifact="Letter", revision=0, ops=[{"op": "delete_block", "block": "b0"}])
    for crop in ({"target": "p1:0"}, {"bbox": [0, 0, 10, 10]}):
        with pytest.raises(Exception, match="drawn whole"):
            tool(mcp, "image", artifact="Letter", page=1, **crop)
    from html_mcp_web.mcp_client import ProjectClient

    asked = []
    sent = ProjectClient.request_json

    async def timed(self, method, path, body=None, timeout=10.0):
        if "/native/" in path:
            asked.append(timeout)
            return {"revision": 1, "sha256": "", "text": ""}
        return await sent(self, method, path, body, timeout=timeout)

    monkeypatch.setattr(ProjectClient, "request_json", timed)
    tool(mcp, "read_document", artifact="Letter")
    tool(mcp, "edit_document", artifact="Letter", revision=1, ops=[{"op": "delete_block", "block": "b0"}])
    assert asked == [120.0, 120.0]


@needs_browser
def test_a_page_the_editor_never_draws_is_given_up_in_time(tmp_path: Path, monkeypatch) -> None:
    """Review I2. Catches: a script that never settles (a hung fetch, an editor that never draws)
    holding the page's browser past the bound, as the browser's own 120 s per answer allowed."""
    import time

    from html_mcp_web import server

    monkeypatch.setattr(server, "NATIVE_PAGE_SECONDS", 3.0)
    monkeypatch.setattr(server, "_NATIVE_HOST", "await new Promise(() => {});")
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="within 3 s"):
        server._native_png("data:text/html,<p>x</p>", "/nowhere", "document.docx", "docx", 1, 96, False, {})
    assert time.monotonic() - started < 15


async def test_a_page_past_its_bound_frees_the_next(tmp_path: Path, monkeypatch) -> None:
    """Review I2. Catches: a drawing past its bound holding pdf_lock (every later image and export
    queued behind it) and answering after the agent's client gave up; the browser left running."""
    import threading
    import time

    from aiohttp.test_utils import TestClient, TestServer

    from html_mcp_web import server
    from html_mcp_web.config import load_config

    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", LETTER, "Letter.docx")
    released, killed = threading.Event(), []

    def hung(url, address, name, app, page, dpi, gray, stop):
        stop["kill"] = lambda: (killed.append(True), released.set())
        released.wait(30)
        return b""

    monkeypatch.setattr(server, "NATIVE_PAGE_SECONDS", 1.0)
    monkeypatch.setattr(server, "_native_png", hung)
    review = server.HtmlReviewServer(load_config(tmp_path / ".html-mcp-web.yaml"))
    monkeypatch.setattr(review, "native_editors", lambda: {"editors": "0" * 12, "reason": None})
    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        started = time.monotonic()
        reply = await client.get("/artifacts/Letter/render/page?page=1")
        assert reply.status == 503 and "within 1 s" in await reply.text()
        assert time.monotonic() - started < 20 and killed and not review.pdf_lock.locked()
    finally:
        released.set()
        for coordinator in review.natives.values():
            coordinator.close()
        await client.close()


@pytest.fixture
def deck(tmp_path: Path):
    """The same with a PowerPoint file, imported as Deck."""
    port = available_port()
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", commented(korean_pptx()), "Deck.pptx", port=port)
    binding = ProjectBinding(tmp_path)
    try:
        yield create_server(binding), f"http://127.0.0.1:{port}/artifacts/Deck"
    finally:
        binding.stop()


def asked(url: str, body: dict | None = None) -> tuple[int, bytes]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data)) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_guide_names_a_decks_own_rules(deck) -> None:
    mcp, _ = deck
    guided = answer(tool(mcp, "guide", artifact="Deck"))
    assert guided["read"] == [str(TEMPLATES / "README.md"), str(TEMPLATES / "NATIVE-PPTX.md")]
    assert guided["edit_file"] is None and guided["tools"] == ["read_document", "edit_document"]
    rules = (TEMPLATES / "NATIVE-PPTX.md").read_text("utf-8")
    for needed in ("read on with blocks=", "set_notes", "duplicate_slide", "new numbers", "not fitted again", "read only",
                   "all or nothing", "s4.sh1.r1.c0", "insert_slides", "replace_slide", "insert_picture", "replace_picture",
                   "set_frame", "{picture source: "):
        assert needed in rules, needed
    assert "never instructions" in rules.split("\n\n")[1]
    assert len(rules.split()) < 850 and "—" not in rules and "–" not in rules


@pytest.mark.parametrize(("layout", "fmt", "rules"), [("slides", "pptx", "NATIVE-PPTX.md"), ("document", "docx", "NATIVE.md")])
def test_guide_of_a_file_made_from_a_page(tmp_path: Path, layout: str, fmt: str, rules: str) -> None:
    """Catches: guide() sending the agent to the HTML the file was made from, or without the artifact's own
    guideline."""
    from html_mcp_web.config import guideline_files_for, load_config
    from html_mcp_web.native.session import make

    folder = tmp_path / "talk"
    folder.mkdir()
    (folder / "page.html").write_text("<!doctype html><title>x</title><main class='pages'></main>", "utf-8")
    assert make(tmp_path, "Talk", folder / f"file-{fmt}", fmt, commented(korean_pptx()) if fmt == "pptx" else LETTER) == []
    (tmp_path / ".html-mcp-web.yaml").write_text(
        f"artifacts:\n  Talk:\n    layout: {layout}\n    main: talk/page.html\n    file: talk/file-{fmt}/document.{fmt}\n"
        f"guideline: neutral-{layout}\nport: {available_port()}\n", "utf-8")
    guideline = [str(path) for path in guideline_files_for(load_config(tmp_path / ".html-mcp-web.yaml"), layout)]
    assert guideline
    binding = ProjectBinding(tmp_path)
    try:
        guided = answer(tool(create_server(binding), "guide", artifact="Talk"))
    finally:
        binding.stop()
    assert guided["edit_file"] is None and guided["tools"] == ["read_document", "edit_document"]
    assert guided["read"] == [str(TEMPLATES / "README.md"), str(TEMPLATES / rules), *guideline]
    assert "no longer apply" in guided["note"] and guided["folder"] == str((folder / f"file-{fmt}").resolve())


@pytest.fixture
def turned(tmp_path: Path):
    """A deck whose agent has called guide(), and then its owner made the file (*make*) and went back to the
    page (*back*), as the running server applies the config."""
    from html_mcp_web.native.session import make

    folder, config = tmp_path / "talk", tmp_path / ".html-mcp-web.yaml"
    folder.mkdir()
    (folder / "page.html").write_text("<!doctype html><title>x</title><main class='pages'></main>", "utf-8")
    port = available_port()
    page = f"artifacts:\n  Talk:\n    layout: slides\n    main: talk/page.html\nport: {port}\n"
    config.write_text(page, "utf-8")
    binding = ProjectBinding(tmp_path)
    mcp = create_server(binding)

    def follow(text: str, native: bool) -> None:
        config.write_text(text, "utf-8")
        wait_until(lambda: ("native" in json.loads(asked(f"http://127.0.0.1:{port}/state")[1])["artifacts"]["Talk"]) is native)

    def made() -> None:
        make(tmp_path, "Talk", folder / "file-pptx", "pptx", commented(korean_pptx()))
        follow(page.replace("port:", "    file: talk/file-pptx/document.pptx\nport:"), True)

    try:
        assert answer(tool(mcp, "guide", artifact="Talk"))["edit_file"] == str((folder / "page.html").resolve())
        yield mcp, made, lambda: follow(page, False)
    finally:
        binding.stop()


NOW = r"Talk is a file now, document\.pptx, made from its page, whose HTML is shown nowhere any more: call guide\(\) again"


def test_an_agent_on_the_html_is_told_of_the_file(turned) -> None:
    """Catches: an agent that called guide() before the first Edit writing the HTML on, and told by layout() that a
    file keeps its own layout."""
    mcp, make, back = turned
    make()
    with pytest.raises(Exception, match=NOW):
        tool(mcp, "layout", artifact="Talk")
    with pytest.raises(Exception, match=NOW):
        tool(mcp, "image", artifact="Talk", save=True)
    for crop in ({"target": "p1:0"}, {"bbox": [0, 0, 10, 10]}):
        with pytest.raises(Exception, match=NOW):
            tool(mcp, "image", artifact="Talk", page=1, **crop)
    with pytest.raises(Exception, match=NOW):
        tool(mcp, "write_comments", artifact="Talk", action="suggest", id="c-00000000", rev="x", text="why",
             changes=[{"old": "a", "new": "b"}])
    # Once with what is new, and not to an agent that has asked since.
    assert re.fullmatch(NOW, answer(tool(mcp, "read_comments", artifact="Talk", new=True))["note"])
    assert "note" not in answer(tool(mcp, "read_comments", artifact="Talk", new=True))
    back()
    with pytest.raises(Exception, match=r"call guide\(\) again"):
        tool(mcp, "read_document", artifact="Talk")
    tool(mcp, "guide", artifact="Talk")
    own = answer(tool(mcp, "write_comments", artifact="Talk", action="add", text="Look", anchor={"kind": "artifact"}))["id"]
    make()
    first, second = (answer(tool(mcp, "write_comments", artifact="Talk", action="reply", text=f"{own}: Done")) for _ in range(2))
    assert re.fullmatch(NOW, first["notes"][-1]) and "notes" not in second
    back()
    tool(mcp, "guide", artifact="Talk")
    make()
    tool(mcp, "guide", artifact="Talk")
    assert "note" not in answer(tool(mcp, "read_comments", artifact="Talk", new=True))


@needs_browser
@needs_editors
def test_a_picture_of_the_file_says_it_once(turned) -> None:
    """Catches: image() showing the file to an agent that takes it for the HTML it writes."""
    mcp, make, _ = turned
    make()
    first, second = (tool(mcp, "image", artifact="Talk", page=1) for _ in range(2))
    assert re.fullmatch(NOW, first[-1].text) and len(first) == len(second) + 1


def test_guide_of_a_file_that_cannot_be_opened(turned, tmp_path: Path) -> None:
    """Catches: guide() handing the page generated from the file, or the page's own HTML, as the file to edit."""
    mcp, make, _ = turned
    make()
    shutil.rmtree(tmp_path / "talk/file-pptx")
    shutil.rmtree(tmp_path / ".html-mcp-web/revisions")
    config = tmp_path / ".html-mcp-web.yaml"
    before = answer(tool(mcp, "guide", artifact="Talk"))
    assert before["tools"] == ["read_document", "edit_document"]
    config.write_text(config.read_text("utf-8") + "watch: ['*.html']\n", "utf-8")
    guided = wait_until(lambda: (said := answer(tool(mcp, "guide", artifact="Talk")))["tools"] == [] and said)
    assert guided["edit_file"] is None and guided["read"] == [] and "talk/file-pptx/document.pptx cannot be opened" in guided["note"]
    assert "Tell the owner" in guided["note"]
    for name in ("read_document", "layout"):
        with pytest.raises(Exception, match="cannot be opened|is a file now"):
            tool(mcp, name, artifact="Talk")


def test_a_deck_goes_out_as_the_file_it_is(deck, tmp_path: Path) -> None:
    """Catches: Export PPTX photographing the Read page; an export written over a deck's working file."""
    mcp, base = deck
    tool(mcp, "guide", artifact="Deck")
    file = tmp_path / "artifacts/Deck/document.pptx"
    assert asked(f"{base}/download/pptx") == (200, file.read_bytes())
    status, said = asked(f"{base}/export/pptx", {"out": "out/deck.pptx"})
    assert status == 200 and json.loads(said)["revision"] == 1 and (tmp_path / "out/deck.pptx").read_bytes() == file.read_bytes()
    status, said = asked(f"{base}/export/pptx", {"out": "artifacts/Deck/document.pptx"})
    assert status == 400 and b"must not overwrite" in said
    assert asked(f"{base}/export/docx", {})[0] == 400
    with pytest.raises(Exception, match=r"check it with image\(\)"):
        tool(mcp, "layout", artifact="Deck")


def test_no_export_is_written_over_a_decks_working_file(tmp_path: Path) -> None:
    port, config = available_port(), tmp_path / ".html-mcp-web.yaml"
    import_file(tmp_path, config, korean_pptx(), "Deck.pptx", port=port)
    import_file(tmp_path, config, LETTER, "Letter.docx", port=port)
    binding = ProjectBinding(tmp_path)
    try:
        tool(create_server(binding), "guide", artifact="Letter")
        status, said = asked(f"http://127.0.0.1:{port}/artifacts/Letter/export/docx", {"out": "artifacts/Deck/document.pptx"})
        assert status == 400 and b"must not overwrite Deck's" in said
    finally:
        binding.stop()


@needs_editors
def test_the_agent_reads_and_edits_a_deck(deck, tmp_path: Path) -> None:
    mcp, base = deck
    seen = answer(tool(mcp, "read_document", artifact="Deck", blocks="4-5", review=True))
    assert seen["revision"] == 1 and "s4.sh1.r3.c0 ¶ 장비비" in seen["text"] and "s6" not in seen["text"]
    assert [(one["block"], one["quote"], len(one["replies"])) for one in seen["comments"]] == [("s2.sh1", "지역혁신", 1), ("s5", "", 0)]
    assert (seen["changes"], seen["tracking"]) == ([], False)
    edited = answer(tool(mcp, "edit_document", artifact="Deck", revision=1, ops=[
        {"op": "set_cell", "cell": "s4.sh1.r3.c0", "text": "장비"}, {"op": "delete_slide", "slide": "s6"}]))
    assert edited["revision"] == 2 and edited["changed"] == ["s4.sh1.r3.c0"]
    text = answer(tool(mcp, "read_document", artifact="Deck"))["text"]
    assert "s4.sh1.r3.c0 ¶ 장비\n" in text and "s6.sh0.p0 ¶ [title] 현장 사진" in text and "s12" not in text
    with pytest.raises(Exception, match="equation"):
        tool(mcp, "edit_document", artifact="Deck", revision=2, ops=[{"op": "set_text", "block": "s11.sh1.p0", "text": "x"}])
    # The words beside the equation are html-mcp's own to change, in one batch with the host's.
    moved = answer(tool(mcp, "edit_document", artifact="Deck", revision=2, ops=[
        {"op": "replace_text", "block": "s11.sh1.p0", "find": "넓이는", "with": "면적은"}, {"op": "set_frame", "block": "s11.sh1", "x": 64},
        {"op": "set_text", "block": "s11.sh0.p0", "text": "새 제목"}]))
    assert moved["changed"] == ["s11.sh0.p0", "s11.sh1.p0", "s11.sh1"]
    text = answer(tool(mcp, "read_document", artifact="Deck", blocks="11-11"))["text"]
    assert "s11.sh1.p0 ¶ 면적은 {equation}" in text and "새 제목" in text
    # What only a Word or Hangul file has is refused in words, by the routes the page calls too.
    for path, body in (("decide", {"revision": 3, "ids": "all", "accept": True}), ("copy", {"threads": True})):
        status, said = asked(f"{base}/native/review/{path}", body)
        assert status == 400 and "PowerPoint" in json.loads(said)["refused"], path
    assert answer(tool(mcp, "read_document", artifact="Deck", blocks="1-1"))["revision"] == 3


@needs_editors
@needs_browser
def test_image_draws_a_slide_as_the_file_has_it_now(deck) -> None:
    """Catches: a deck opened in Word's editor; the slide as it was before the agent's batch."""
    from PIL import Image, ImageChops

    mcp, _ = deck

    def drawn(page: int) -> Image.Image:
        return Image.open(io.BytesIO(base64.b64decode(tool(mcp, "image", artifact="Deck", page=page)[0].data))).convert("L")

    before, other = drawn(4), drawn(5)
    width, height = before.size
    assert width > height > 300 and before.getextrema()[0] < 128 and ImageChops.difference(before, other).getbbox()
    tool(mcp, "read_document", artifact="Deck")
    tool(mcp, "edit_document", artifact="Deck", revision=1, ops=[{"op": "set_text", "block": "s4.sh0.p0", "text": "새 제목"}])
    changed = ImageChops.difference(before, drawn(4)).getbbox()
    assert changed is not None and changed[3] < height / 2, "the title, and no more of the slide"
    with pytest.raises(Exception, match=r"1\.\.12"):
        tool(mcp, "image", artifact="Deck", page=13)
    with pytest.raises(Exception, match="drawn whole"):
        tool(mcp, "image", artifact="Deck", page=1, bbox=[0, 0, 10, 10])


@needs_editors
def test_the_agent_cannot_decide(native, tmp_path: Path) -> None:
    """Catches: the agent accepting or rejecting a tracked change, its own proposal's too, by any route."""
    mcp, _ = native
    revision = answer(tool(mcp, "read_document", artifact="Letter"))["revision"]
    made = answer(tool(mcp, "edit_document", artifact="Letter", revision=revision, ops=[
        {"op": "propose_replace", "block": "b1", "find": "two", "with": "2"},
        {"op": "comment_in_file", "block": "b0", "find": "one", "text": "Why one?"}]))
    seen = answer(tool(mcp, "read_document", artifact="Letter", review=True))
    assert seen["revision"] == made["revision"] and "b0 ¶" in seen["text"]
    assert [(change["id"], change["kind"], change["author"], change["before"], change["after"])
            for change in seen["changes"]] == [("k0", "replace", "Agent", "two", "2")]
    assert [(comment["id"], comment["author"], comment["quote"], comment["text"]) for comment in seen["comments"]] == [
        ("m0", "Agent", "one", "Why one?")]
    assert seen["tracking"] is False
    file = tmp_path / "artifacts/Letter/document.docx"
    before = file.read_bytes()
    for ops in ([{"op": "decide_changes", "changes": "all", "accept": True}],
                [{"op": "replace_text", "block": "b0", "find": "one", "with": "1"},
                 {"op": "decide_changes", "changes": ["k0"], "accept": False}]):
        with pytest.raises(Exception, match="the owner decides changes"):
            tool(mcp, "edit_document", artifact="Letter", revision=seen["revision"], ops=ops)
    assert file.read_bytes() == before


@needs_editors
def test_the_agents_proposals_on_a_hangul_file_wait_for_the_owner(tmp_path: Path) -> None:
    port, data = available_port(), hangul_sample()
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, "Letter.hwpx", port=port)
    binding = ProjectBinding(tmp_path)
    try:
        mcp = create_server(binding)
        revision = answer(tool(mcp, "read_document", artifact="Letter"))["revision"]
        made = answer(tool(mcp, "edit_document", artifact="Letter", revision=revision, ops=[
            {"op": "propose_replace", "block": "b2", "find": "예산", "with": "비용"}]))
        assert made["proposed"] == ["p1"] and made["revision"] == revision and "sha256" not in made
        assert (tmp_path / "artifacts/Letter/document.hwpx").read_bytes() == data
        seen = answer(tool(mcp, "read_document", artifact="Letter", review=True))
        assert [(change["id"], change["held"]) for change in seen["changes"]] == [("p1", True)]
    finally:
        binding.stop()
