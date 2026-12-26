"""Edit and Read on a deck or document made of the page's own HTML, in a browser, with the real export:
Read is the page as it always was until the first Edit is confirmed, and writes nothing afterwards."""
from __future__ import annotations

import hashlib
import json
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.project_server import SharedProjectServer  # noqa: E402
from tests.html_chrome import launch, needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.test_comment_panel_browser import available_port, wait_until  # noqa: E402
from tests.test_native_browser import SAVES, WRAP, Page, batch, entries  # noqa: E402
from tests.test_native_mcp import asked  # noqa: E402
from tests.test_native_pptx_browser import Deck  # noqa: E402

pytestmark = [needs_browser, needs_editors]
SLIDES = """<!doctype html>
<meta charset="utf-8">
<title>Spring plan</title>
<body data-author="A team" data-meta="Weekly sync">
<section data-title="The first slide"><p class="lead">Alpha words stand here.</p></section>
<section data-title="The second slide"><p class="lead">Beta words stand here.</p></section>
</body>
"""
MEMO = """<!doctype html>
<meta charset="utf-8">
<title>Room booking</title>
<body>
<h1>Room booking</h1>
<p>Alpha words stand here.</p>
<ol><li>Book the large room by noon.</li><li>Bring the long cable along.</li></ol>
<p>Beta words stand here.</p>
</body>
"""
#: What the page asked of the network that only an editor or the making of a file needs: anything of the
#: editors' own address, and any route of a file but the one that says whether one can be made.
ASKED = r"""return performance.getEntriesByType('resource').map((one) => one.name)
  .filter((name) => /_editors|\/native\/(?!made)/.test(name))"""
DIALOG = "return document.querySelector('#native-first').open"
CHOICES = "return [...document.querySelectorAll('.native-first-choice')].map((one) => one.textContent)"
SHOWN = "return document.querySelector('.native-view.active')?.textContent ?? null"
SWITCH = "return document.querySelector('#native-switch').getBoundingClientRect().width > 0"
READ = "return document.querySelector('#artifact-frame').contentDocument?.body?.innerText ?? ''"


class Made(Page):
    def choose(self, words: str) -> None:
        self.button("#native-switch", words)

    def choices(self) -> list[str]:
        return wait_until(lambda: self.run(CHOICES))

    def confirm(self, choice: str = "Edit") -> None:
        assert choice in self.choices()
        self.button("#native-first", choice)
        wait_until(lambda: not self.run(DIALOG), 100)
        self.opened()

    def first_edit(self, choice: str = "Edit") -> None:
        self.choose("Edit")
        self.confirm(choice)

    def reads(self, words: str) -> None:
        wait_until(lambda: words in self.run(READ), 60)

    def files(self) -> dict[str, str]:
        return {path.relative_to(self.root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in self.root.rglob("*") if path.is_file() and path.suffix != ".lock"}  # locked on Windows

    def again(self) -> None:
        self.browser.navigate(self.base + "/")
        self.run(WRAP)


@contextmanager
def project(root: Path, layout: str = "slides", **browser):
    template = {"slides": "neutral-slides", "document": "neutral-document", "report": "neutral-report"}[layout]
    folder = root / "artifacts" / "Talk"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "content.html").write_text(MEMO if layout == "document" else SLIDES, "utf-8")
    port = available_port()
    (root / ".html-mcp-web.yaml").write_text(
        f"artifacts:\n  Talk:\n    layout: {layout}\n    main: artifacts/Talk/page.html\n    template: {template}\n"
        f"    content: artifacts/Talk/content.html\nport: {port}\n", "utf-8")
    shared = SharedProjectServer(load_config(root / ".html-mcp-web.yaml"))
    window = None
    try:
        shared.ensure()
        window = launch(**browser)
        if not browser:
            window.set_window_rect(width=1500, height=1000)
        page = Made(window, f"http://127.0.0.1:{port}", shared, root)
        page.again()
        page.reads("Alpha words")
        yield page
    except BaseException:
        if window is not None:
            window.keep_failure(root / "failure")
        raise
    finally:
        if window is not None:
            window.quit()
        shared.stop()


@pytest.mark.parametrize("layout", ["slides", "document"])
def test_read_is_the_page_until_the_first_edit_is_confirmed(tmp_path: Path, layout: str) -> None:
    """Catches: an editor's asset, or the making of a file, asked for by opening the page or by pressing
    Edit; a question that, cancelled, leaves a file, a choice or another view behind."""
    with project(tmp_path, layout) as page:
        assert page.run(SHOWN) == "Read" and page.run(ASKED) == []
        time.sleep(1)
        before, kept = page.files(), page.run("return JSON.stringify(localStorage)")
        page.choose("Edit")
        assert page.choices() == (["Edit"] if layout == "slides" else ["Word", "Hangul"])
        page.press("#native-first-actions button[value=close]")
        wait_until(lambda: not page.run(DIALOG))
        time.sleep(1)
        assert page.files() == before and page.run("return JSON.stringify(localStorage)") == kept
        assert page.run(SHOWN) == "Read" and page.run(ASKED) == []
        # The page's own tools stand as they did.
        assert page.run("return getComputedStyle(document.querySelector('#area-btn')).display") != "none"
        page.browser.assert_quiet_console()
        # Confirmed, the same look at the network has both.
        page.first_edit("Edit" if layout == "slides" else "Word")
        asked = page.run(ASKED)
        assert any("/native/convert" in one for one in asked) and any("/_editors" in one for one in asked)


def test_a_paper_has_no_edit(tmp_path: Path) -> None:
    with project(tmp_path, "report") as page:
        assert not page.run(SWITCH)


def test_a_deck_edited_read_and_gone_back_from(tmp_path: Path) -> None:
    """Catches: a deck that opens in Edit on the next visit without the reader's choice; a choice of
    Edit forgotten; Read that saves; a way back that loses the page or the file."""
    with project(tmp_path) as page:
        html = {name: sha for name, sha in page.files().items() if name.startswith("artifacts/")}
        # A choice kept in the browser from before there was a file opens nothing.
        page.run("localStorage.setItem('htmlMcpNativeView:Talk', 'edit')")
        page.again()
        page.reads("Alpha words")
        assert page.run(SHOWN) == "Read" and page.run(ASKED) == []
        page.first_edit()
        assert page.run(SHOWN) == "Edit" and page.revision("Talk") == 1
        assert {name: sha for name, sha in page.files().items() if name in html} == html

        page.choose("Read")
        page.reads("Beta words")
        saves, revision = page.run(SAVES), page.revision("Talk")
        page.browser.find_element("css selector", "#artifact-frame").click()
        page.type("xyz")
        time.sleep(3)
        assert (page.run(SAVES), page.revision("Talk")) == (saves, revision)
        page.again()
        page.reads("Alpha words")
        assert page.run(SHOWN) == "Read"
        page.choose("Edit")
        page.opened()
        page.again()
        page.opened()
        assert page.run(SHOWN) == "Edit"

        page.run("window.confirm = () => true")
        page.press("#more-btn")
        page.press("#native-versions-btn")
        wait_until(lambda: "The page the file was made from" in page.run(
            "return document.querySelector('#native-versions-list').textContent"))
        page.button("#native-versions-list", "Go back")
        wait_until(lambda: "file:" not in (tmp_path / ".html-mcp-web.yaml").read_text("utf-8"), 30)
        wait_until(lambda: page.run(SHOWN) == "Read")
        page.reads("Alpha words")
        assert {name: sha for name, sha in page.files().items() if name in html} == html
        page.choose("Edit")
        assert page.choices() == ["Open the kept PowerPoint file", "PowerPoint from the page"]


def test_a_suggestion_is_applied_from_read(tmp_path: Path) -> None:
    """Catches: a made deck whose reader has to go into Edit to apply what the agent suggests, or whose page
    shows the old words after it; one more than a step of Undo."""
    with project(tmp_path) as page:
        page.first_edit()
        page.choose("Read")
        page.reads("Beta words")
        base = page.base + "/artifacts/Talk"
        read = json.loads(asked(f"{base}/native/read", {})[1])
        block = next(line.split()[0] for line in read["text"].splitlines() if "Beta words" in line)
        comment = json.loads(asked(f"{base}/comments", {"text": "Say it otherwise", "anchor": {"kind": "artifact"}})[1])
        status, said = asked(f"{base}/comments/{comment['id']}/suggest", {
            "updated": comment["updated"], "text": "Otherwise", "revision": read["revision"],
            "ops": [{"op": "replace_text", "block": block, "find": "Beta", "with": "Gamma"}]})
        assert status == 200, said
        wait_until(lambda: page.run("return document.querySelector('.sugg-apply') !== null"))
        assert "Gamma" not in page.run(READ)
        page.press(".sugg-apply")
        page.reads("Gamma words stand here.")
        assert page.run(SHOWN) == "Read" and page.revision("Talk") == read["revision"] + 1
        wait_until(lambda: page.run("return document.querySelector('.sugg-apply') === null"))
        batch = json.loads(asked(f"{base}/native/revisions")[1])["revisions"][0]["batch"]
        assert asked(f"{base}/native/undo", {"batch": batch})[0] == 200
        page.reads("Beta words stand here.")


BAND = "return document.querySelector('#native-band').hidden ? '' : document.querySelector('#native-band').innerText"


def test_a_file_that_cannot_be_opened_is_told_and_its_page_there_to_go_back_to(tmp_path: Path) -> None:
    """Catches: a page generated from a file nobody can open, shown with no word of it and no way on; the next
    Edit moving what is left of the file without a word of where."""
    with project(tmp_path) as page:
        page.first_edit()
        folder, kept = tmp_path / "artifacts/Talk/file-pptx", tmp_path / ".html-mcp-web/revisions"
        away = [path.rename(tmp_path / f"away{number}") for number, path in enumerate((folder / "received.json", kept))]
        (folder / "received.pptx").rename(tmp_path / "away2")
        config = tmp_path / ".html-mcp-web.yaml"
        config.write_text(config.read_text("utf-8") + "watch: ['*.html']\n", "utf-8")
        said = wait_until(lambda: "cannot be opened" in told(page) and told(page), 30)
        assert "artifacts/Talk/file-pptx/document.pptx" in said and "Nothing of it is removed" in said
        assert not page.run(SWITCH)
        # Still away: said again. Put back: opened.
        page.button("#native-band", "Try again")
        time.sleep(1)
        assert "cannot be opened" in told(page)
        page.button("#native-band", "Go back to the page")
        wait_until(lambda: "file:" not in config.read_text("utf-8"), 30)
        wait_until(lambda: page.run(SWITCH) and told(page) == "")
        page.reads("Alpha words")
        page.choose("Edit")
        page.choices()
        words = page.run("return document.querySelector('#native-first-words').innerText")
        assert "The PowerPoint file from before cannot be opened" in words and "artifacts/Talk/file-pptx-kept-1" in words
        page.confirm("Edit")
        assert (tmp_path / "artifacts/Talk/file-pptx-kept-1/document.pptx").is_file() and len(away) == 2


def told(page: Made) -> str:
    return page.run(BAND)


def test_a_page_being_read_stays_in_read_when_another_makes_the_file(tmp_path: Path) -> None:
    with project(tmp_path, "document") as page:
        driver = page.browser.driver
        first = driver.current_window_handle
        driver.switch_to.new_window("tab")
        page.again()
        page.reads("Alpha words")
        page.first_edit("Word")
        assert page.coordinator("Talk").fmt == "docx"
        driver.switch_to.window(first)
        wait_until(lambda: not page.run("return document.querySelector('#native-switch').classList.contains('native-offer')"))
        page.reads("Alpha words")
        assert page.run(SHOWN) == "Read"


def test_a_touch_device_reads_a_made_file(tmp_path: Path) -> None:
    with project(tmp_path, touch=True) as page:
        assert page.run(SHOWN) == "Read" and page.run(ASKED) == []
        page.first_edit()
        page.again()
        page.reads("Alpha words")
        assert page.run(SHOWN) == "Read"


def test_what_is_typed_in_the_source_is_in_the_file(tmp_path: Path) -> None:
    """Catches: an unsaved Source left behind by a file made from the page on disk."""
    with project(tmp_path) as page:
        page.press('[data-view="split"]')
        editor = "const editor = window.ace?.edit('source-editor');"
        wait_until(lambda: page.run(editor + "return editor?.getValue().includes('Alpha words') ?? false"))
        page.run(editor + "editor.find('Alpha words'); editor.insert('Gamma words');")
        page.first_edit()
        assert "Gamma words" in (tmp_path / "artifacts/Talk/content.html").read_text("utf-8")
        page.choose("Read")
        page.reads("Gamma words")


#: A selection of one element of the page, made as a reader's, and the button that comments on it.
SELECT = """const doc = document.querySelector('#artifact-frame').contentDocument;
  const range = doc.createRange();
  range.selectNodeContents([...doc.querySelectorAll('section.page li, section.page p')]
    .find((one) => one.textContent.includes(arguments[0])));
  const {createAnchors} = await import(new URL('page/anchors.js', document.querySelector('script[src*="viewer.js"]').src));
  return createAnchors({digest: () => 'before'}).captureTextAnchor(range);"""


def test_comments_find_their_words_in_the_file(tmp_path: Path) -> None:
    """Catches: a comment on a list's item lost to the number the file's page writes before the next one; one
    whose words are gone dropped from the list, or marked at some other place."""
    with project(tmp_path, "document") as page:
        driver = page.browser.driver
        script = "const done = arguments[arguments.length - 1]; (async () => {" + SELECT + "})().then(done);"
        item = driver.execute_async_script(script, "long cable")
        gone = {**item, "quote": "Words of a figure", "prefix": "", "suffix": ""}
        for anchor, text in ((item, "Which cable?"), (gone, "Which figure?")):
            page.run("""const [path, body] = arguments;
              return window.fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body});""",
                     "/artifacts/Talk/comments", json.dumps({"anchor": anchor, "text": text}))
        wait_until(lambda: len(page.run("return [...document.querySelectorAll('.cmt')].map((one) => one.id)")) == 2)
        page.first_edit("Word")
        page.choose("Read")
        page.reads("long cable")
        marks = """const doc = document.querySelector('#artifact-frame').contentDocument;
          return ['.html-mcp-highlight', '.html-mcp-lost'].map((one) => new Set(
            [...doc.querySelectorAll(one)].map((mark) => mark.dataset.commentId)).size)"""
        wait_until(lambda: page.run(marks) == [1, 0], 30)
        cards = page.run("return document.querySelector('#comments-list').textContent")
        assert "Which cable?" in cards and "STALEtextWhich figure?" in cards


def edit(page: Made, ops: list[dict]) -> dict:
    with page.reloading():
        return batch(page, ops, "Talk")


def lines_of(page: Made) -> str:
    return json.loads(asked(f"{page.base}/artifacts/Talk/native/read", {})[1])["text"]


@pytest.mark.parametrize(("choice", "linked"), [("Edit", False), ("Edit", True), ("Word", True), ("Hangul", True)])
def test_a_pictures_source_stays_when_the_editor_saves(tmp_path: Path, choice: str, linked: bool) -> None:
    """Catches: where a picture is made, or its text for those who cannot see it, gone with the first save of an
    editor that writes the file its own way."""
    with project(tmp_path, "slides" if choice == "Edit" else "document") as page:
        link = ' data-figma="Figma 12:34"' if linked else ""
        (tmp_path / "bars.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg"{link} viewBox="0 0 80 40">'
                                           '<rect width="80" height="40" fill="#0a7"/></svg>', "utf-8")
        page.first_edit(choice)
        picture = {"op": "insert_picture", "path": "bars.svg", "alt": "Two bars", **({} if linked else {"source": "Figma 12:34"})}
        if choice == "Edit":
            edit(page, [{**picture, "slide": "s3", "frame": {"x": 900, "y": 400, "w": 200, "h": 100}}])
            deck = Deck(page)
            deck.turn_to(3, "Beta words")
            deck.write_after("Beta words")
        else:
            edit(page, [{**picture, "after": "b1", "width": 40}])
            fmt = {"Word": "docx", "Hangul": "hwpx"}[choice]
            page.click(fmt, "Alpha words", line=0)
        assert "{picture source: Figma 12:34}" in lines_of(page)
        revision = page.revision("Talk")
        page.type("qzj")
        wait_until(lambda: "qzj" in lines_of(page) and page.status() == "Saved", 40)
        assert page.revision("Talk") > revision
        assert "{picture source: Figma 12:34}" in lines_of(page)
        parts = entries(page.file("Talk"))
        assert any(b"Two bars" in data for name, (_, data) in parts.items() if name.endswith(".xml"))


def test_new_slides_and_pictures_are_suggested_and_applied_as_one(tmp_path: Path) -> None:
    """Catches: a suggestion that takes only the operations the editors have; html shown as its source, or over
    several lines; new slides applied in more than one step of Undo, or impossible ones kept until Apply."""
    with project(tmp_path) as page:
        (tmp_path / "bars.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 40">'
                                           '<rect width="80" height="40"/></svg>', "utf-8")
        page.first_edit()
        before, was = page.file("Talk"), lines_of(page)
        shape = next(line.split(".p")[0] for line in was.splitlines() if "Beta words" in line)
        base = page.base + "/artifacts/Talk"
        comment = json.loads(asked(f"{base}/comments", {"text": "Show the rest", "anchor": {"kind": "artifact"}})[1])

        def suggest(ops: list[dict]) -> tuple[int, str]:
            updated = json.loads(asked(f"{base}/comments/{comment['id']}")[1])["updated"]
            return asked(f"{base}/comments/{comment['id']}/suggest", {
                "updated": updated, "text": "As slides", "revision": page.revision("Talk"), "ops": ops})

        new = '<section data-title="{}">\n<p class="lead">{} words &amp; more.</p>\n</section>'
        status, said = suggest([{"op": "insert_slides", "after": "s2", "html": "<p>no section</p>"}])
        assert status == 409 and b"outside a section" in said
        status, said = suggest([
            {"op": "insert_slides", "after": "s3", "html": new.format("The third", "Gamma")},
            {"op": "replace_slide", "slide": "s2", "html": new.format("Another first", "Delta")},
            {"op": "insert_picture", "slide": "s3", "path": "bars.svg", "frame": {"x": 900, "y": 400, "w": 200, "h": 100},
             "source": "Figma 1:2"},
            {"op": "set_frame", "block": shape, "x": 80}])
        assert status == 200, said
        assert page.file("Talk") == before
        assert [(one["old"], one["new"]) for one in json.loads(said)["suggestion"]["changes"]] == [
            ("", "Insert slides: after slide 3, “The third: Gamma words & more.”"),
            ("", "Replace slide: slide 2, “Another first: Delta words & more.”"),
            ("", "Insert picture: slide 3, path bars.svg, frame x 900 y 400 w 200 h 100, source Figma 1:2"),
            ("", f"Set frame: block {shape}, x 80")]
        revision = page.revision("Talk")
        wait_until(lambda: page.run("return document.querySelector('.sugg-apply') !== null"))
        page.press(".sugg-apply")
        wait_until(lambda: page.revision("Talk") == revision + 1, 60)
        now = lines_of(page)
        assert "Gamma words" in now and "Delta words" in now and "Alpha words" not in now
        assert "{picture source: Figma 1:2}" in now
        made = json.loads(asked(f"{base}/native/revisions")[1])["revisions"][0]["batch"]
        assert asked(f"{base}/native/undo", {"batch": made})[0] == 200
        assert lines_of(page) == was
