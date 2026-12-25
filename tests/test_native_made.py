"""A deck or document made of the page's own HTML edited as a file from its first Edit on: the file made
beside the page, one line of the config that names it, everything that reads the artifact following
the file, and the way back. The export itself is stood in for here (tests/test_native_made_browser.py
runs it); the worker, the projection and its build are the real ones."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import uuid
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from html_mcp_web import config as config_module  # noqa: E402
from html_mcp_web.config import Config, find_alias, load_config, with_file  # noqa: E402
from html_mcp_web.native import revisions as revisions_module  # noqa: E402
from html_mcp_web.native.revisions import Revisions  # noqa: E402
from html_mcp_web.server import ArtifactRuntime, HtmlReviewServer  # noqa: E402
from html_mcp_web.shared import accounts  # noqa: E402
from tests.received import hangul_sample  # noqa: E402
from tests.received_pptx import korean_pptx  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.test_native_session import LETTER, edit, main_part  # noqa: E402

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Talk</title></head>
<body><main class="pages"><section class="page"><p>Alpha one</p></section></main></body></html>
"""
CONFIG = """# the owner's own words
artifacts:
  Talk:
    layout: slides
    main: artifacts/Talk/slides.html  # the deck
  Memo:
    layout: document
    main: artifacts/Memo/memo.html

  Paper:
    layout: report
    main: artifacts/Paper/paper.html
watch: ['*.html', '*.png']
port: 8765
"""
FILES = {"pptx": korean_pptx, "docx": lambda: LETTER, "hwpx": hangul_sample}


class Project:
    def __init__(self, root: Path):
        self.root, self.exports = root, []

    async def start(self) -> None:
        self.server = server = HtmlReviewServer(load_config(self.root / ".html-mcp-web.yaml"))
        server.native_editors = lambda: {"editors": "0123456789ab", "reason": None}

        async def export(runtime, fmt, out):
            self.exports.append((runtime.alias, fmt))
            await asyncio.sleep(0.05)
            out.write_bytes(FILES[fmt]())
            return {"notes": []}
        server.export_page = export
        self.told: list[dict] = []
        broadcast = server.broadcast

        async def heard(message):
            self.told.append(message)
            await broadcast(message)
        server.broadcast = heard
        app = server.create_app()
        app.on_startup.clear()
        app.on_cleanup.clear()
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def stop(self) -> None:
        for coordinator in [*self.server.natives.values(), *self.server.natives_left.values()]:
            coordinator.close()
        await self.client.close()

    async def again(self) -> None:
        await self.stop()
        await self.start()

    async def edit(self, alias: str = "Talk", **body):
        reply = await self.client.post(f"/artifacts/{alias}/native/convert", json=body)
        return reply.status, await reply.json() if reply.content_type == "application/json" else await reply.text()

    async def back(self, alias: str = "Talk"):
        reply = await self.client.post(f"/artifacts/{alias}/native/back")
        assert reply.status == 200, await reply.text()

    def state(self, alias: str = "Talk") -> dict:
        return self.server.project_state()["artifacts"][alias]

    def page(self, alias: str = "Talk") -> Path:
        return self.root / "artifacts" / alias / {"Talk": "slides", "Memo": "memo", "Paper": "paper"}[alias]

    @property
    def config(self) -> str:
        return (self.root / ".html-mcp-web.yaml").read_text("utf-8")


@pytest.fixture
async def project(tmp_path: Path):
    lay_out(tmp_path)
    made = Project(tmp_path)
    await made.start()
    yield made
    await made.stop()


def lay_out(root: Path) -> None:
    (root / ".html-mcp-web.yaml").write_text(CONFIG, "utf-8")
    for alias, name in (("Talk", "slides"), ("Memo", "memo"), ("Paper", "paper")):
        (root / "artifacts" / alias).mkdir(parents=True)
        (root / "artifacts" / alias / f"{name}.html").write_text(PAGE, "utf-8")


# ----- The config -----


def test_a_file_belongs_to_slides_or_a_document() -> None:
    def config(**entry) -> Config:
        return Config.from_dict({"artifacts": {"x": {"layout": "slides", "main": "a/m.html", **entry}}})

    entry = config(file="a/file-pptx/document.pptx").artifacts["x"]
    assert entry.to_dict() == {"layout": "slides", "main": "a/m.html", "file": "a/file-pptx/document.pptx"}
    assert (entry.served().main, entry.served().content, entry.served().received) == (
        "a/file-pptx/document.html", "a/file-pptx/content.html", "a/file-pptx/received.pptx")
    assert config().artifacts["x"].served() == config().artifacts["x"]
    for bad in ({"file": "a/f/document.docx"}, {"file": "a/f/talk.pptx"}, {"layout": "report", "file": "a/f/document.docx"},
                {"file": "a/document.pptx"}, {"layout": "document", "file": "a/f/document.pptx"}):
        with pytest.raises(ValueError, match="artifact 'x' file"):
            config(**bad)


def test_the_config_takes_the_line_and_gives_it_back() -> None:
    """Catches: comments, order or another entry's bytes changed; a line put in another entry."""
    for alias, after in (("Talk", "    main: artifacts/Talk/slides.html  # the deck\n"),
                         ("Memo", "    main: artifacts/Memo/memo.html\n")):
        for text in (CONFIG, CONFIG.replace("\n", "\r\n")):
            line = after.replace("\n", text[text.index("\n") - 1:text.index("\n") + 1].lstrip("s"))
            given = with_file(text, alias, "f/document.pptx")
            assert given == text.replace(line, line + line.replace(line.strip(), "file: f/document.pptx"))
            assert with_file(given, alias, None) == text
    flow = "artifacts: {Talk: {layout: slides, main: a/m.html}}\n"
    assert "file: f/document.pptx" in with_file(flow, "Talk", "f/document.pptx")
    with pytest.raises(ValueError, match="holds comments"):
        with_file("# mine\n" + flow, "Talk", "f/document.pptx")


# ----- The first Edit -----


async def test_the_first_edit_makes_the_file_and_the_artifact_stays_itself(project, tmp_path: Path) -> None:
    """Catches: a deck that becomes a document, loses its guideline or its comments, or whose HTML is
    touched; another artifact's revision moved by the files written."""
    page, others = project.page().with_suffix(".html"), project.state("Memo")["revision"]
    reply = await project.client.post("/artifacts/Talk/comments", json={
        "anchor": {"kind": "artifact"}, "text": "Shorter", "artifact_revision": project.state()["revision"]})
    assert reply.status in (200, 201), await reply.text()
    before = project.state()
    status, made = await project.edit()
    assert (status, made["revision"], made["format"]) == (200, 1, "pptx")
    after = project.state()
    for key in ("layout", "guideline", "comment_counts", "template"):
        assert after.get(key) == before.get(key), key
    assert after["comment_counts"]["open"] == 1
    assert after["native"]["made"] is True and after["native"]["revision"] == 1 and after["received"] == "pptx"
    assert after["main_file"] == "artifacts/Talk/file-pptx/document.html" and after["artifact_digest"]
    assert page.read_text("utf-8") == PAGE
    assert project.config == with_file(CONFIG, "Talk", "artifacts/Talk/file-pptx/document.pptx")
    folder = page.parent / "file-pptx"
    assert (folder / "document.pptx").read_bytes() == (folder / "received.pptx").read_bytes() == korean_pptx()
    # The page shown is the file's, in the deck's own layout.
    shown = await (await project.client.get("/artifacts/Talk/artifact")).text()
    assert 'data-html-mcp-layout="slides"' in shown and "data-slide" in shown and "Alpha one" not in shown
    for written in folder.rglob("*"):
        await project.server.on_project_change(str(written))
    assert project.state("Memo")["revision"] == others
    await project.again()
    assert project.state()["native"]["revision"] == 1


async def test_what_reads_the_artifact_follows_the_file(project, tmp_path: Path) -> None:
    await project.edit()
    client = project.client
    reply = await client.get("/artifacts/Talk/download/pptx")
    assert await reply.read() == korean_pptx()
    reply = await client.get("/artifacts/Talk/layout")
    assert reply.status == 400 and "check it with image()" in await reply.text()
    source = await (await client.get("/artifacts/Talk/source")).json()
    reply = await client.put("/artifacts/Talk/source", json={"text": "x", "revision": source["revision"]})
    assert reply.status == 400 and "edit_document" in await reply.text()
    for name in ("slides.html", "file-pptx/document.pptx", "file-pptx/received.pptx"):
        reply = await client.post("/artifacts/Talk/export/pptx", json={"out": f"artifacts/Talk/{name}"})
        assert reply.status == 400 and "overwrite" in await reply.text(), name
    # Named by the page's old path too, and neither moved in the file panel.
    assert find_alias(project.server.config, "artifacts/Talk/slides.html") == "Talk"
    assert {"artifacts/Talk/slides.html", "artifacts/Talk/file-pptx/document.pptx"} <= set(project.server.named_files())


async def test_a_suggestion_on_the_page_waits_for_the_page(project) -> None:
    """Catches: a change proposed before the file was made applied to the HTML nobody sees, and said to be."""
    client, base, page = project.client, "/artifacts/Talk/comments", project.page().with_suffix(".html")
    made = await (await client.post(base, json={"anchor": {"kind": "artifact"}, "text": "Shorter"})).json()
    reply = await client.post(f"{base}/{made['id']}/suggest", json={
        "updated": made["updated"], "text": "So", "changes": [{"old": "Alpha one", "new": "Alpha"}]})
    asked = await reply.json()
    assert reply.status == 200 and asked["suggestion"], asked
    await project.edit()
    reply = await client.post(f"{base}/{made['id']}/apply-suggestion", json={"updated": asked["updated"]})
    assert reply.status == 400 and "edit_document" in await reply.text()
    assert page.read_text("utf-8") == PAGE
    kept = await (await client.get(f"{base}/{made['id']}")).json()
    assert kept["suggestion"] == asked["suggestion"] and kept["status"] == "open"
    await project.back()
    reply = await client.post(f"{base}/{made['id']}/apply-suggestion", json={"updated": asked["updated"]})
    assert reply.status == 200 and "<p>Alpha</p>" in page.read_text("utf-8")


@pytest.mark.parametrize(("said", "given"), [
    (' lang="ko"', "ko"), (' lang="ko-KR"', "ko"), (" lang='KO-kr'", "ko"), (' lang="en-US"', "en"), (' lang="ja"', "ko"),
    (' lang=""', "ko"), ("", "ko")])
async def test_a_page_of_any_language_is_made_a_file(project, said: str, given: str) -> None:
    """Catches: a page whose language is not exactly ko or en, whose Korean deck could not be made a file."""
    page = project.page().with_suffix(".html")
    page.write_text(PAGE.replace("<html>", f"<html{said}>"), "utf-8")
    status, answer = await project.edit()
    assert status == 200, answer
    assert f'data-lang="{given}"' in (page.parent / "file-pptx/content.html").read_text("utf-8")


def test_a_file_without_hangul_keeps_its_pages_language() -> None:
    from html_mcp_web.received.importer import _content
    from html_mcp_web.received.importing import Imported

    def lang(text: str, page: str | None) -> str:
        return re.search('data-lang="(.*?)"', _content("x", Imported(text, {}, "", [], ""), page))[1]
    assert (lang("Alpha", "ko"), lang("알파", "en"), lang("Alpha", None), lang("알파", None)) == ("ko", "en", "en", "ko")


@needs_browser
@needs_editors
@pytest.mark.parametrize("lang", ["ko-KR", "ja"])
@pytest.mark.parametrize("fmt", ["pptx", "docx", "hwpx"])
async def test_a_page_of_any_language_takes_the_kits_html(tmp_path: Path, monkeypatch, lang: str, fmt: str) -> None:
    """Catches: new slides and blocks refused in a file whose page names a language the kits do not know: they are
    built on the page's own data-lang, as it was given."""
    from tests import test_native_blocks as blocks
    from tests import test_native_slides as slides
    from tests.test_received_insert import text, written

    if fmt == "pptx":
        said = slides.CONTENT.replace("<body", f'<body data-lang="{lang}"', 1)
        monkeypatch.setattr(slides, "CONTENT", said)
        talk = slides.Talk()
        await talk.start(tmp_path, await asyncio.to_thread(slides.exported, said))
        try:
            await talk.edit({"op": "insert_slides", "after": "s2", "html": '<section data-title="둘째"><p>새 문장</p></section>'})
            assert "새 문장" in await talk.lines()
        finally:
            await talk.stop()
        return
    coordinator = blocks.opened(tmp_path, written(fmt, [text("Alpha")], tmp_path), fmt)
    page = coordinator.folder / "content.html"
    page.write_text(re.sub('data-lang="[^"]*"', f'data-lang="{lang}"', page.read_text("utf-8")), "utf-8")
    await coordinator.agent_edit(1, [{"op": "insert_blocks", "after": "b0", "html": "<h2>둘째</h2><p>새 문장</p>"}])
    assert "새 문장" in (await coordinator.read(None, None))["text"]


async def test_a_document_is_made_word_or_hangul_and_a_paper_neither(project) -> None:
    status, why = await project.edit("Memo")
    assert status == 400 and "docx or hwpx" in why
    assert (await project.edit("Memo", format="docx"))[0] == 200
    assert project.state("Memo")["received"] == "docx" and project.state("Memo")["layout"] == "document"
    status, why = await project.edit("Paper")
    assert status == 400 and "a paper has no" in why
    assert (await (await project.client.get("/artifacts/Paper/native/made")).json())["formats"] == []


async def test_only_the_owner_makes_the_file_and_not_without_editors(project, monkeypatch) -> None:
    monkeypatch.setattr(accounts, "is_owner", lambda request: False)
    assert (await project.edit())[0] == 403
    assert (await project.client.post("/artifacts/Talk/native/back")).status == 403
    monkeypatch.undo()
    project.server.native_editors = lambda: {"editors": None, "reason": "the editors are not installed"}
    status, why = await project.edit()
    assert status == 400 and "the editors are not installed" in why
    assert project.config == CONFIG and project.exports == []


async def test_asking_writes_nothing(project, tmp_path: Path) -> None:
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    told = await (await project.client.get("/artifacts/Talk/native/made")).json()
    assert told["formats"] == ["pptx"] and told["kept"] == []
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("formats", [("docx", "hwpx"), ("hwpx", "docx")])
async def test_edit_pressed_twice_makes_one_file(project, formats: tuple[str, str]) -> None:
    first, second = await asyncio.gather(*(project.edit("Memo", format=fmt) for fmt in formats))
    assert first[0] == second[0] == 200 and first[1]["format"] == second[1]["format"], (first, second)
    assert len(project.exports) == 1
    assert [one["type"] for one in project.told].count("config_reloaded") == 1


@pytest.mark.parametrize("when", ["the export", "the projection", "the build"])
async def test_an_edit_of_the_page_meanwhile_is_not_lost(project, monkeypatch, when: str) -> None:
    """Catches: the agent's edit of the HTML, written while the file is made, in neither what is shown
    nor a refusal."""
    page, late = project.page().with_suffix(".html"), PAGE.replace("Alpha one", "Alpha late")
    server = project.server
    if when == "the export":
        real = server.export_page

        async def slow(*given):
            answer = await real(*given)
            page.write_text(late, "utf-8")
            return answer
        monkeypatch.setattr(server, "export_page", slow)
    elif when == "the projection":
        child = server.native_child

        async def projected(job):
            answer = await child(job)
            if job["do"] == "project":
                page.write_text(late, "utf-8")
            return answer
        server.native_child = projected
    else:
        build = server.build_made

        async def built(*given):
            await build(*given)
            page.write_text(late, "utf-8")
        monkeypatch.setattr(server, "build_made", built)
    status, why = await project.edit()
    assert status == 400 and "changed while" in why
    assert project.config == CONFIG and "native" not in project.state()
    assert page.read_text("utf-8") == late


async def test_a_page_that_does_not_build_is_not_made_a_file(project, tmp_path: Path) -> None:
    project.page().with_suffix(".html").unlink()
    status, why = await project.edit()
    assert status == 400 and "not built" in why and project.config == CONFIG and project.exports == []


async def test_a_change_of_the_kept_page_is_told_and_not_shown(project) -> None:
    await project.edit()
    revision = project.state()["revision"]
    page = project.page().with_suffix(".html")
    page.write_text(PAGE.replace("Alpha", "Omega"), "utf-8")
    await project.server.on_project_change(str(page))
    assert project.told[-1] == {"type": "native-page-changed", "alias": "Talk", "path": "artifacts/Talk/slides.html"}
    assert project.state()["revision"] == revision


# ----- Going back, and editing again -----


async def test_going_back_shows_the_page_and_keeps_the_file(project, tmp_path: Path) -> None:
    await project.edit("Memo", format="docx")
    coordinator = project.server.natives["Memo"]
    coordinator.document.write_bytes(changed := edit(LETTER, "Alpha one", "Alpha edited"))
    await coordinator.disk_changed()
    await project.back("Memo")
    assert project.config == CONFIG and "native" not in project.state("Memo")
    assert "Alpha one" in await (await project.client.get("/artifacts/Memo/artifact")).text()
    assert (await (await project.client.get("/artifacts/Memo/native/made")).json())["kept"] == ["docx"]
    folder = tmp_path / "artifacts/Memo/file-docx"
    assert (folder / "document.docx").read_bytes() == changed
    # Opened as it was left, over a restart too.
    await project.again()
    exports = len(project.exports)
    status, answer = await project.edit("Memo", format="docx", again=True)
    assert (status, answer["revision"], len(project.exports)) == (200, 2, exports)
    assert project.server.natives["Memo"].document.read_bytes() == changed
    # Made from the page again: one version more, the others kept.
    await project.back("Memo")
    status, answer = await project.edit("Memo", format="docx")
    assert (status, answer["revision"]) == (200, 3)
    kept = Revisions(tmp_path, "Memo", "docx", made=True)
    assert [one.by for one in kept.list()] == ["import", "disk", "import"] and kept.bytes(2) == changed
    assert (folder / "document.docx").read_bytes() == LETTER


@pytest.mark.parametrize("fails", ["the projection", "the build", "the page changed", "the config changed"])
async def test_a_failed_from_the_page_leaves_the_kept_file_as_it_was(project, monkeypatch, fails: str) -> None:
    """Catches: "Open the kept file" opening the export a failed "from the page" left on top of it."""
    await project.edit("Memo", format="docx")
    coordinator = project.server.natives["Memo"]
    coordinator.document.write_bytes(changed := edit(LETTER, "Alpha one", "Alpha edited"))
    await coordinator.disk_changed()
    await project.back("Memo")
    # Another export than the first, so the two are told apart.
    monkeypatch.setitem(FILES, "docx", lambda: edit(LETTER, "Alpha one", "Alpha again"))
    await project.again()
    server, page = project.server, project.page("Memo").with_suffix(".html")
    config = project.root / ".html-mcp-web.yaml"
    with monkeypatch.context() as patch:
        if fails == "the projection":
            child = server.native_child

            async def failing(job):
                return {"failed": "it did not finish"} if job["do"] == "project" else await child(job)
            patch.setattr(server, "native_child", failing)
        else:
            build = server.build_made

            async def built(*given):
                if fails == "the build":
                    raise ValueError("the page of the file could not be built")
                await build(*given)
                if fails == "the config changed":
                    config.write_text(CONFIG.replace("8765", "8766"), "utf-8")
                else:
                    page.write_text(PAGE.replace("Alpha one", "Alpha late"), "utf-8")
            patch.setattr(server, "build_made", built)
        status, why = await project.edit("Memo", format="docx")
    assert status in (400, 503), why
    config.write_text(project.config.replace("8766", "8765"), "utf-8")
    kept = Revisions(project.root, "Memo", "docx", made=True)
    assert project.config == CONFIG and [one.number for one in kept.list()] == [2, 1] and kept.bytes(2) == changed
    assert coordinator.document.read_bytes() == changed
    status, answer = await project.edit("Memo", format="docx", again=True)
    assert (status, answer["revision"]) == (200, 2) and coordinator.document.read_bytes() == changed
    shown = await (await project.client.get("/artifacts/Memo/artifact")).text()
    assert "Alpha edited" in shown and "Alpha again" not in shown


async def test_a_save_on_its_way_when_somebody_goes_back_is_in_the_file(project, tmp_path: Path) -> None:
    """Catches: what another tab had typed answered 404, and nowhere."""
    await project.edit("Memo", format="docx")
    base = "/artifacts/Memo/native"
    opened = await (await project.client.get(f"{base}/file")).read()
    baseline = (await (await project.client.post(f"{base}/baseline", data=opened)).json())["baseline"]
    await project.back("Memo")
    typed = edit(opened, "Beta two", "Beta typed")
    reply = await project.client.post(
        f"{base}/save?base=1&sha256={hashlib.sha256(LETTER).hexdigest()}&baseline={baseline}&id={uuid.uuid4().hex}", data=typed)
    assert reply.status == 200, await reply.text()
    assert "Beta typed" in main_part((tmp_path / "artifacts/Memo/file-docx/document.docx").read_bytes())
    assert (await project.client.get(f"{base}/file")).status == 404
    status, answer = await project.edit("Memo", format="docx", again=True)
    assert (status, answer["revision"]) == (200, 2)


# ----- Cut short -----


class Killed(BaseException):
    pass


async def test_cut_short_at_any_step_the_artifact_is_whole(tmp_path: Path, monkeypatch) -> None:
    """Catches: a config that names a file not all there, or a page touched, when the server is killed
    while the file is made; a leftover the next Edit trips over. The worker's answers and the build are
    stood in for, for the time some thirty steps take."""
    async def child(job: dict) -> dict:
        if job["do"] == "project":
            (Path(job["folder"]) / "content.html").write_text(PAGE, "utf-8")
        return {"result": {}}

    def build(self) -> None:
        self.build_error = None
        self.main_file.write_text(PAGE, "utf-8")
    monkeypatch.setattr(HtmlReviewServer, "native_child", staticmethod(child))
    monkeypatch.setattr(ArtifactRuntime, "build", build)
    template = tmp_path / "template"
    template.mkdir()
    lay_out(template)
    at, done = 0, False
    while not done:
        root = tmp_path / f"p{at}"
        shutil.copytree(template, root)
        project, steps = Project(root), 0

        def step(name: str) -> None:
            nonlocal steps
            steps += 1
            if steps > at:
                raise Killed

        def write_config(path: Path, data: bytes, *given) -> None:
            step("config")
            real_write(path, data, *given)
            step("config written")
        real_write = config_module.write_bytes_atomically
        await project.start()
        with monkeypatch.context() as patch:
            patch.setattr(revisions_module, "_step", step)
            patch.setattr("html_mcp_web.server.write_bytes_atomically", write_config)
            task = asyncio.ensure_future(convert(project))
            try:
                await task
                done = True
            except Killed:
                pass
        await project.stop()
        await project.start()
        assert project.page().with_suffix(".html").read_text("utf-8") == PAGE
        if project.config == CONFIG:
            assert "native" not in project.state() and project.state()["main_file"] == "artifacts/Talk/slides.html"
            status, answer = await project.edit()
            assert status == 200, answer
        # A file that was whole but not yet followed is kept, and made anew over it.
        assert project.state()["native"]["revision"] in (1, 2), at
        assert (root / "artifacts/Talk/file-pptx/document.pptx").read_bytes() == korean_pptx()
        assert project.state()["artifact_digest"] and "error" not in project.state()
        await project.stop()
        shutil.rmtree(root)
        at += 1
    assert at > 20


async def convert(project: Project) -> None:
    """The first Edit without the HTTP server between, which would answer a kill as a failure."""
    from html_mcp_web.native.routes import NativeRoutes

    class Request:
        match_info = {"alias": "Talk"}

        async def read(self) -> bytes:
            return json.dumps({}).encode()
    await NativeRoutes(project.server)._make(Request())
