"""A received Word or Hangul file in its own editor on the review page, in a browser: opening,
typing and the save after a pause, the agent's batches while the editor is open, saves that are
refused, late, unanswered or in clash, leaving the file with something typed, and that nothing
the editors do reaches outside the review server."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import shutil
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import pytest

pytest.importorskip("hwpx")

from html_mcp_web import page_token  # noqa: E402
from html_mcp_web.config import load_config, remove_artifact  # noqa: E402
from html_mcp_web.native import editors  # noqa: E402
from html_mcp_web.project_server import SharedProjectServer  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from tests.chrome import ALT, KIND, MOD, not_in_safari  # noqa: E402
from tests.html_chrome import launch, needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received import (  # noqa: E402
    RELATIONSHIPS, changed_blocks, entries, hangul_hwpx, hangul_sample, word_docx, word_sample)
from tests.received import zip_report  # noqa: E402
from tests.test_comment_panel_browser import available_port, wait_until  # noqa: E402
from tests.test_native_apps import REACT, SCROLLED, STUDIO  # noqa: E402
from tests.test_native_session import CONTRACT  # noqa: E402

pytestmark = [needs_browser, needs_editors]
FORMATS = ["hwpx", "docx"]
SAMPLE = {"hwpx": hangul_sample, "docx": word_sample}
MAIN = {"hwpx": "Contents/section0.xml", "docx": "word/document.xml"}
#: The body paragraph the tests type into, by its place in the main part and by its words.
SECOND = {"hwpx": (1, "본문 첫째 문단입니다"), "docx": (1, "Dear")}
#: Another paragraph: words the agent replaces and the block's ref.
OTHER = {"hwpx": ("마지막", "b8"), "docx": ("budget", "b2")}

# What the tests read in the page: the editor's innermost window, the studio's in Hangul.
INNER = """
  const inner = (() => { let win = document.querySelector('#native-frame').contentWindow;
    while (win.frames.length > 0) win = win.frames[0]; return win; })();"""
# A place to click in the paragraph holding the words given, in the page's own coordinates: found by
# its text in Word. The studio draws on a canvas, 794 pixels wide at full size, and the sample's
# lines stand 21 pixels apart from the title's at 139.
PLACE = INNER + """
  const [words, line, across] = arguments;
  let box;
  if (line === null) {
    const node = [...inner.document.querySelectorAll('.docx-pages *')]
      .filter((element) => element.textContent.includes(words)).pop();
    if (!node) return null;
    box = node.getBoundingClientRect();
    box = {x: box.left + 60, y: box.top + box.height / 2};
  } else {
    const canvas = inner.document.querySelector('canvas.document-page-canvas');
    if (!canvas) return null;
    const drawn = canvas.getBoundingClientRect();
    const scale = drawn.width / 794;
    box = {x: drawn.left + across * scale, y: drawn.top + (139 + 21.4 * line) * scale};
  }
  for (let win = inner; win !== window; win = win.parent) {
    const frame = win.frameElement.getBoundingClientRect();
    box.x += frame.left; box.y += frame.top;
  }
  return box;"""
STATUS = "return document.querySelector('#native-status').textContent"
BAND = """const band = document.querySelector('#native-band'); return band.hidden ? '' : band.querySelector('p').textContent"""
HELD = "return document.querySelector('#native-hold').hidden ? '' : document.querySelector('#native-hold-words').textContent"
SAVES = "return window.calls.filter((call) => call === 'save').length"
# Whether each window of the editor lets the reader leave it without asking.
LEAVES = """const windows = (win) => [win, ...Array.from({length: win.frames.length}, (_, at) => windows(win.frames[at])).flat()];
  return windows(document.querySelector('#native-frame').contentWindow).map((win) => {
    const event = win.document.createEvent('BeforeUnloadEvent');
    event.initEvent('beforeunload', false, true);
    return win.dispatchEvent(event); });"""
#: What the band says besides of a refused save.
#: What the page says before its reader types in a file with struck-out words.
STRUCK = "Struck-out words are not shown here. Decide a paragraph's changes before typing in it."
COPY = ". A copy of the file with your changes is kept under Versions"
LOADS = "return window.calls.filter((call) => call === 'file').length"
# The page's own fetch, wrapped so a test can stop what it names: 'hold' keeps the answer back until
# release(), and 'fail' has no answer come though the server had the request.
WRAP = """
  const real = window.fetch.bind(window);
  window.stop = null;
  window.waiting = [];
  window.calls = [];
  window.fetch = async (url, options) => {
    window.calls.push(String(url).split('?')[0].split('/native/')[1]);
    const how = window.stop !== null && String(url).includes(window.stop.path) ? window.stop.how : null;
    const answer = await real(url, options);
    if (how === 'fail') throw new TypeError('Failed to fetch');
    if (how === 'hold') await new Promise((go, stop) => {
      window.waiting.push(go);
      options?.signal?.addEventListener('abort', () => stop(options.signal.reason));
    });
    return answer;
  };
  window.release = () => { window.stop = null; window.waiting.splice(0).forEach((go) => go()); };"""


class Page:
    """The review page of a project of received files, each imported in place."""

    def __init__(self, browser, base: str, shared: SharedProjectServer, root: Path):
        self.browser, self.base, self.shared, self.root = browser, base, shared, root

    def run(self, script: str, *args):
        return self.browser.execute_script(script, script_args=list(args), sandbox=None)

    def coordinator(self, alias: str = "Letter"):
        return self.shared.review.natives[alias]

    def file(self, alias: str = "Letter") -> bytes:
        coordinator = self.coordinator(alias)

        async def read() -> bytes:
            async with coordinator.lock:
                data = coordinator.document.read_bytes()
                assert data == coordinator.revisions.bytes(coordinator.revisions.current().number)
                return data
        return self.on_server(read())

    def revision(self, alias: str = "Letter") -> int:
        return self.coordinator(alias).revisions.current().number

    def text(self, alias: str = "Letter") -> str:
        """The words of the file's body, without what splits them."""
        xml = entries(self.file(alias))[MAIN[self.coordinator(alias).fmt]][1].decode("utf-8")
        return re.sub(r"<[^>]+>", "", xml)

    def on_server(self, work):
        """What the coroutine *work* answers, run on the server's loop."""
        return asyncio.run_coroutine_threadsafe(work, self.shared.loop).result(60)

    def status(self) -> str:
        return self.run(STATUS)

    def opened(self) -> None:
        # The first load of the studio's WebAssembly takes seconds on a busy machine.
        wait_until(lambda: (self.status(), self.run(HELD)) == ("Saved", ""), 60)

    @contextmanager
    def reloading(self):
        """Wait, after the block, until the editor has loaded the file once more."""
        loads = self.run(LOADS)
        yield
        wait_until(lambda: self.run(LOADS) > loads, 30)
        self.opened()

    def saved(self, words: str, alias: str = "Letter") -> None:
        """Wait until the file holds *words* and the page says so."""
        wait_until(lambda: words in self.text(alias) and self.status() == "Saved", 30)

    def click(self, fmt: str, words: str | None = None, line: float = 1, across: int = 200) -> None:
        place = wait_until(lambda: self.run(PLACE, words or SECOND[fmt][1], line if fmt == "hwpx" else None, across))
        self.browser.actions("pointer", "mouse", {"pointerType": "mouse"}) \
            .pointer_move(place["x"], place["y"]).pause(50).pointer_down().pause(50).pointer_up().perform()
        time.sleep(0.3)

    def type(self, text: str) -> None:
        """Hangul as an input method composes it, a syllable from its letters, in Chrome; in Safari,
        whose driver has no input method, and for other letters, the keys."""
        keys = self.browser.actions("key", "keyboard")
        for letter in text:
            if KIND == "chrome" and "가" <= letter <= "힣":
                first, middle = divmod((ord(letter) - 0xAC00) // 28, 21)
                steps = ["ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"[first], chr(0xAC00 + (first * 21 + middle) * 28), letter]
                for step in steps:
                    self.browser.driver.execute_cdp_cmd("Input.imeSetComposition", {
                        "text": step, "selectionStart": len(step), "selectionEnd": len(step)})
                self.browser.driver.execute_cdp_cmd("Input.insertText", {"text": letter})
            else:
                keys.key_down(letter).key_up(letter).pause(15).perform()

    def press(self, selector: str) -> None:
        self.browser.find_element("css selector", selector).click()

    def button(self, where: str, words: str) -> None:
        self.run("""const [where, words] = arguments;
          [...document.querySelectorAll(`${where} button`)].find((button) => button.textContent === words).click();""",
                 where, words)


@contextmanager
def received(root: Path, *files: tuple[str, bytes], opened: bool = True, address: str = "/", config=None,
             native: bool = True, told: bool = True, **browser):
    """The project's page with *files* in it; unless *told* is false, its reader has closed the notice of
    struck-out words, which the Word sample has."""
    port = available_port()
    config_path = root / ".html-mcp-web.yaml"
    for name, data in files:
        import_file(root, config_path, data, name, port=port, native=native)
    if config is not None:
        config_path.write_text(config_path.read_text("utf-8") + config, "utf-8")
    shared = SharedProjectServer(load_config(config_path))
    window = None
    try:
        shared.ensure()
        window = launch(**browser)
        window.set_window_rect(width=1500, height=1000)
        page = Page(window, f"http://127.0.0.1:{port}", shared, root)
        if told:
            window.navigate(page.base + "/static/shared/look-early.js")
            for name, _ in files:
                page.run("localStorage.setItem(arguments[0], arguments[1])", f"htmlMcpNativeTold:{Path(name).stem}", STRUCK)
            if KIND == "chrome":
                until = time.monotonic() + 2
                while not window.console_errors() and time.monotonic() < until:  # that address has no icon
                    time.sleep(0.02)
        window.navigate(page.base + address)
        if opened:
            page.opened()
        page.run(WRAP)
        yield page
    except BaseException:
        if window is not None and "PYTEST_CURRENT_TEST" in __import__("os").environ:
            window.keep_failure(root / "failure")
        raise
    finally:
        if window is not None:
            window.quit()
        shared.stop()


@pytest.fixture(params=FORMATS)
def fmt(request) -> str:
    return request.param


def letter(fmt: str) -> tuple[str, bytes]:
    return f"Letter.{fmt}", SAMPLE[fmt]()


def agent(page: Page, fmt: str, find: str, block: str, put: str) -> dict:
    return batch(page, [{"op": "replace_text", "block": block, "find": find, "with": put}])


def batch(page: Page, ops: list[dict], alias: str = "Letter") -> dict:
    """A batch of the agent's by the route its tool calls."""
    request = urllib.request.Request(
        f"{page.base}/artifacts/{quote(alias)}/native/edit", method="POST", headers={"Content-Type": "application/json"},
        data=json.dumps({"revision": page.revision(alias), "ops": ops}).encode("utf-8"))
    with urllib.request.urlopen(request, timeout=90) as reply:
        return json.loads(reply.read())


def refuse(page: Page, message: str):
    """Every save of a change refused with *message*, until the function answered is called."""
    coordinator = page.coordinator()
    real = coordinator.child

    async def child(job: dict) -> dict:
        changed = job["do"] == "splice" and Path(job["n0"]).read_bytes() != Path(job["n1"]).read_bytes()
        return {"refused": message} if changed else await real(job)

    coordinator.child = child

    def allow() -> None:
        coordinator.child = real
    return allow


def opens(tmp_path: Path, fmt: str) -> None:
    """Catches: an editor that never gets the file; one opened under the artifact's page, or with
    the page's own tools beside it; a server not told that an editor is open, whose agent then does
    not wait for what is typed."""
    with received(tmp_path, letter(fmt)) as page:
        assert page.run("""const top = document.elementFromPoint(400, 500);
          return [top.id, document.querySelector('.native-view.active').textContent,
                  getComputedStyle(document.querySelector('#area-btn')).display]""") == ["native-frame", "Edit", "none"]
        if fmt == "docx":
            assert "Letterhead text" in page.run(INNER + "return inner.document.body.innerText")
        else:
            # The studio draws the page on a canvas: its header stands at the top margin.
            assert wait_until(lambda: page.run(INNER + """
              const canvas = inner.document.querySelector('canvas.document-page-canvas');
              const scale = canvas.width / 794;
              const area = canvas.getContext('2d')?.getImageData(105 * scale, 70 * scale, 80 * scale, 25 * scale).data;
              return area !== undefined && area.some((value, at) => at % 4 === 0 && value < 120 && area[at + 3] > 0);"""))
        assert page.coordinator().editor_open()
        assert page.revision() == 1 and page.file() == SAMPLE[fmt]()
        page.browser.assert_quiet_console()


def test_a_received_hangul_file_opens_in_the_editor(tmp_path: Path) -> None:
    opens(tmp_path, "hwpx")


def typing(tmp_path: Path, fmt: str) -> None:
    """Catches: typing that is not saved, or saved past the paragraph typed in; a bar that says Saved
    before it is; a save that sets off another (an editor whose own export counts as a change)."""
    data = SAMPLE[fmt]()
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.type("햔귤")
        wait_until(lambda: page.status() == "Saving…", 5)
        page.saved("햔귤")
        at = SECOND[fmt][0]
        report = zip_report(data, page.file())
        assert report["changed"] == [MAIN[fmt]] and not report["added"] and not report["removed"]
        assert changed_blocks(data, page.file(), MAIN[fmt], fmt) == [at]
        assert "햔귤" in page.text()
        assert (page.coordinator().received).read_bytes() == data
        saves, revision = page.run(SAVES), page.revision()
        time.sleep(4)
        assert (page.run(SAVES), page.revision(), page.status()) == (saves, revision, "Saved")
        # The studio's own warning would hold the reader on a page with everything saved.
        assert page.run(LEAVES).count(False) == 0


def test_typing_is_saved_after_a_pause(tmp_path: Path) -> None:
    typing(tmp_path, "hwpx")


def test_the_same_for_word(tmp_path: Path) -> None:
    for name, check in (("opens", opens), ("typing", typing)):
        (tmp_path / name).mkdir()
        check(tmp_path / name, "docx")


def test_the_frame_loaded_again_gets_the_file(tmp_path: Path, fmt: str) -> None:
    """The browser's own Reload frame. Catches: the document the new editor starts with, or none,
    written over the file; typing that goes with the old one without a word to the reader."""
    reload = "setTimeout(() => document.querySelector('#native-frame').contentWindow.location.reload())"
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.type("햔")
        page.saved("햔")
        time.sleep(1)
        before = page.file()
        with page.reloading():
            page.run(reload)
        assert page.file() == before and page.run(BAND) == ""
        page.click(fmt)
        page.type("귤")
        page.saved("귤")
        assert "햔" in page.text()

        page.run("window.stop = {path: 'native/save', how: 'fail'}")
        page.coordinator().child = None  # the save reaches the server, and fails there
        page.type("갹")
        wait_until(lambda: page.status() == "Not saved", 20)
        before = page.file()
        # The browser asks the reader first (its driver would answer the dialog by itself).
        assert page.run(LEAVES) == [False] * len(page.run(LEAVES))
        with page.reloading():
            page.run(reload)
        assert page.run(BAND) == "The editor started again. What was typed since the last save is not in the file"
        assert page.file() == before and page.status() == "Saved"


def test_the_editors_own_open_and_new_keys_do_nothing(tmp_path: Path, fmt: str) -> None:
    """Catches: another document put in the editor by a key, and saved over the file."""
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.run(INNER + """window.passed = [];
          inner.addEventListener('keydown', (event) => window.passed.push(event.code), true);""")
        keys = page.browser.actions("key", "keyboard")
        keys.key_down(MOD).key_down("o").key_up("o").key_up(MOD).perform()
        keys.key_down(ALT).key_down("n").key_up("n").key_up(ALT).perform()
        page.type("햔")
        page.saved("햔")
        assert not {"KeyO", "KeyN"} & set(page.run("return window.passed"))
        assert changed_blocks(SAMPLE[fmt](), page.file(), MAIN[fmt], fmt) == [SECOND[fmt][0]]


def test_ctrl_s_and_leaving_the_frame_save_at_once(tmp_path: Path, fmt: str) -> None:
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.type("갹")
        page.browser.actions("key", "keyboard").key_down(MOD).key_down("s").key_up("s").key_up(MOD).perform()
        # Sooner than the pause in typing would have.
        wait_until(lambda: page.revision() == 2, 20)
        page.saved("갹")
        page.type("냑")
        wait_until(lambda: page.status() == "Saving…", 5)
        page.press("#native-switch [data-native-view=edit]")
        wait_until(lambda: "갹냑" in page.text(), 20)


def test_an_agent_batch_reloads_the_editor(tmp_path: Path, fmt: str) -> None:
    """Catches: a batch that runs without what was just typed, or is not shown in the editor; keys
    that go on into the document while the agent edits it; an Undo that leaves other bytes."""
    find, block = OTHER[fmt]
    with received(tmp_path, letter(fmt)) as page:
        page.run("""window.held = [];
          new MutationObserver(() => { const hold = document.querySelector('#native-hold');
            window.held.push(hold.hidden ? '' : hold.textContent); })
            .observe(document.querySelector('#native-hold'), {attributes: true, childList: true, subtree: true});
          window.sent = [];
          const post = document.querySelector('#native-frame').contentWindow;
          post.addEventListener('message', (event) => window.sent.push([event.data.type, event.data.blocks]));""")
        page.click(fmt)
        page.type("햔")
        with page.reloading():
            answer = agent(page, fmt, find, block, "새낱말")
        assert answer["revision"] == 3, answer  # the typed word went first
        assert page.run("return document.querySelector('#native-batch').hidden") is False
        assert "The agent is editing…" in page.run("return window.held") and page.run("return window.held.at(-1)") == ""
        typed = page.file()
        assert "햔" in page.text() and "새낱말" in page.text()
        assert page.run("return document.querySelector('#native-batch p').textContent") == (
            "The agent changed 1 paragraph.")
        assert ["highlight", [block]] in page.run("return window.sent")
        if fmt == "docx":
            assert "새낱말" in page.run(INNER + "return inner.document.body.innerText")
        before = page.coordinator().revisions.bytes(2)
        with page.reloading():
            page.button("#native-batch", "Undo")
        assert page.revision() == 4
        assert page.file() == before != typed
        assert page.run("return document.querySelector('#native-batch').hidden")
        # The editor holds the file it was given: a word typed now lands on it.
        page.click(fmt)
        page.type("귤")
        page.saved("귤")
        assert "귤" in page.text() and "새낱말" not in page.text()


def test_the_keys_rest_while_the_agent_edits(tmp_path: Path, fmt: str) -> None:
    """Catches: keys that still reach a field focused inside the frame while it is locked, as inert
    alone lets them, and are dropped by the load that follows; a lock that outlives its socket."""
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.type("갹")
        page.saved("갹")
        page.on_server(page.coordinator().broadcast({"type": "native-lock", "alias": "Letter"}))
        wait_until(lambda: page.run(HELD) == "The agent is editing…")
        page.type("냑")
        time.sleep(2.5)
        assert page.revision() == 2 and "냑" not in page.text()
        page.on_server(page.coordinator().broadcast({"type": "native-unlock", "alias": "Letter"}))
        wait_until(lambda: page.run(HELD) == "")
        # The caret is where it was, once the editor has let its field have the focus.
        wait_until(lambda: page.run(INNER + "return inner.document.activeElement !== inner.document.body"))
        page.type("댝")
        wait_until(lambda: "갹댝" in page.text(), 20)

        page.on_server(page.coordinator().broadcast({"type": "native-lock", "alias": "Letter"}))
        wait_until(lambda: page.run(HELD) == "The agent is editing…")

        async def cut() -> None:
            for socket in list(page.shared.review.websockets):
                await socket.close()
        page.on_server(cut())
        wait_until(lambda: page.run(HELD) == "")
        # And the server is told of the open editor again.
        wait_until(lambda: page.coordinator().editor_open(), 20)


def test_a_refused_save_says_why_and_keeps_the_file(tmp_path: Path, fmt: str) -> None:
    """Catches: a refusal shown as markup (it quotes the document), or not shown; what was typed gone
    without the reader's word; Undo last change or Reload file that leaves the bar at Not saved."""
    data = SAMPLE[fmt]()
    with received(tmp_path, letter(fmt)) as page:
        message = "b1 ('<img src=x onerror=\"window.ran=1\">'): the editor changed the section settings; nothing was saved"
        allow = refuse(page, message)
        page.click(fmt)
        page.type("햔")
        wait_until(lambda: page.run(BAND) == f"Not saved: {message}{COPY}", 20)
        assert page.status() == "Not saved"
        kept = list(page.coordinator().conflicts.iterdir())
        assert len(kept) == 1 and "햔" in entries(kept[0].read_bytes())[MAIN[fmt]][1].decode("utf-8")
        assert page.run("return [document.querySelectorAll('#native-band img').length, window.ran ?? null]") == [0, None]
        assert page.file() == data
        # A page left now would lose it: the browser is asked to warn.
        assert page.run("return window.dispatchEvent(new Event('beforeunload', {cancelable: true}))") is False
        page.button("#native-band", "Undo last change")
        # Undone, the editor holds the file as it was, and there is nothing to write.
        wait_until(lambda: (page.status(), page.run(BAND)) == ("Saved", ""), 20)
        assert page.file() == data and page.revision() == 1
        assert not list(page.coordinator().conflicts.iterdir())

        page.type("귤")
        wait_until(lambda: page.run(BAND).startswith("Not saved"), 20)
        allow()
        with page.reloading():
            page.button("#native-band", "Reload file")
        # The editor holds the words no more: the copy does, and is told of as any other.
        wait_until(lambda: page.run(BAND).startswith("A version of this file with changes that are not in it is kept"))
        page.button("#native-band", "Dismiss")
        wait_until(lambda: page.run(BAND) == "")
        assert page.file() == data and page.revision() == 1
        page.click(fmt)
        page.type("냑")
        page.saved("냑")
        assert "냑" in page.text() and "귤냑" not in page.text() and "냑귤" not in page.text()


def test_an_agents_batch_leaves_a_refused_save_in_the_editor(tmp_path: Path) -> None:
    """Catches: the editor loaded again after the agent's batch over words that could not be saved,
    which would then be nowhere."""
    with received(tmp_path, letter("docx")) as page:
        coordinator = page.coordinator()
        real = coordinator._save

        async def refused(*save):
            from html_mcp_web.received.package import ReceivedFileError

            raise ReceivedFileError("b1: not this")
        coordinator._save = refused
        page.click("docx")
        page.type("햔")
        wait_until(lambda: page.run(BAND) == f"Not saved: b1: not this{COPY}", 20)
        agent(page, "docx", *OTHER["docx"], "outlay")
        wait_until(lambda: page.run(HELD) == "", 20)
        time.sleep(1)
        shown = page.run(INNER + "return inner.document.body.innerText")
        assert "햔" in shown and "outlay" not in shown and page.run(BAND) == f"Not saved: b1: not this{COPY}"
        # Once it can be saved, both are in the file, and the editor shows both.
        coordinator._save = real
        page.click("docx")
        page.type("귤")
        wait_until(lambda: all(word in page.text() for word in ("햔", "귤", "outlay")), 30)
        wait_until(lambda: "outlay" in page.run(INNER + "return inner.document.body.innerText"), 30)


def test_typing_during_a_save_goes_into_the_next(tmp_path: Path, fmt: str) -> None:
    """Catches: a key pressed while a save is on its way counted as saved by it."""
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.run("window.stop = {path: 'native/save', how: 'hold'}")
        page.type("햔")
        wait_until(lambda: page.run("return window.waiting.length") == 1, 60)
        page.type("귤")
        time.sleep(1)
        assert page.status() == "Saving…" and "햔귤" not in page.text()
        page.run("window.release()")
        page.saved("햔귤")
        assert page.revision() == 3


def test_a_save_without_an_answer_is_not_called_saved(tmp_path: Path, fmt: str) -> None:
    """A save the server wrote, whose answer never came. Catches: a bar left at Saved, or at Saving
    for good; the save sent again kept as a clash with itself; what was typed since left out."""
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.run("window.stop = {path: 'native/save', how: 'fail'}")
        page.type("햔")
        wait_until(lambda: page.status() == "Not saved", 20)
        assert page.run(BAND) == "Not saved: the server did not answer; it is tried again"
        assert page.revision() == 2
        page.type("귤")
        page.run("window.stop = null")
        page.saved("햔귤")
        assert page.run(BAND) == "" and page.revision() == 3
        assert not page.coordinator().conflicts.exists()


def test_a_server_that_forgot_the_editor_is_told_what_it_showed(tmp_path: Path, fmt: str) -> None:
    """A server started again has none of its editors' outputs. Catches: the page sending what it
    holds now, from which no change would be seen and the typing dropped."""
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.type("햔")
        page.saved("햔")
        # Saved is said before the last output is put there, and Windows lets no file go that is being written.
        wait_until(lambda: not list(page.coordinator().cache.glob("*.tmp")))
        for kept in page.coordinator().cache.iterdir():
            kept.unlink()
        page.type("귤")
        page.saved("햔귤")


@pytest.mark.parametrize("same", [False, True], ids=["elsewhere", "the-agents-paragraph"])
def test_typing_during_a_save_that_met_the_agents_edit(tmp_path: Path, fmt: str, same: bool) -> None:
    """The page did not hear of the agent's batch, and its next save is written onto it; more is
    typed before the answer comes. Catches: that typing dropped as the editor is loaded again, or
    written over the agent's paragraph. Typed into the agent's own paragraph, it is kept as a
    conflict copy, the file stays the agent's, and the page offers the copy."""
    find, block = OTHER[fmt]
    with received(tmp_path, letter(fmt)) as page:
        coordinator = page.coordinator()
        tell = coordinator.broadcast

        async def nobody(message: dict) -> None:
            pass
        coordinator.broadcast = nobody
        agent(page, fmt, find, block, "새낱말")
        page.run("window.stop = {path: 'native/save', how: 'hold'}")
        page.click(fmt)
        page.type("햔")
        wait_until(lambda: page.run("return window.waiting.length") == 1, 60)
        assert page.revision() == 3
        if same:
            page.click(fmt, {"hwpx": None, "docx": "A centred paragraph"}[fmt], 19)
        page.type("귤")
        time.sleep(1)
        page.run("window.release()")
        if same:
            wait_until(lambda: page.run(BAND).startswith("Not saved: someone changed this paragraph meanwhile."), 30)
            page.opened()
            assert page.revision() == 3 and "귤" not in page.text()
            assert "햔" in page.text() and "새낱말" in page.text()
            copies = list(coordinator.conflicts.iterdir())
            assert len(copies) == 1 and "귤" in entries(copies[0].read_bytes())[MAIN[fmt]][1].decode("utf-8")
            href = page.run("return document.querySelector('#native-band a').getAttribute('href')")
            with urllib.request.urlopen(f"{page.base}/{href}") as reply:
                assert reply.read() == copies[0].read_bytes()
        else:
            wait_until(lambda: "햔귤" in page.text(), 30)
            page.opened()
            assert "새낱말" in page.text() and page.run(BAND) == "" and not coordinator.conflicts.exists()
        # The editor holds the file again.
        coordinator.broadcast = tell
        page.click(fmt)
        page.type("댝")
        page.saved("댝")
        assert "새낱말" in page.text()


def test_another_artifact_is_shown_once_the_typing_is_saved(tmp_path: Path, fmt: str) -> None:
    """Catches: what was typed in the last second and a half lost with the editor as another tab is
    chosen; an editor left open for the server; words that cannot be saved dropped unasked."""
    with received(tmp_path, letter(fmt), ("Other.docx", word_docx("<w:p><w:r><w:t>Other file</w:t></w:r></w:p>")),
                  address="/?artifact=Letter") as page:
        shown = "return document.querySelector('.artifact-tab.active').dataset.alias"
        page.click(fmt)
        page.type("햔")
        page.press(".artifact-tab[data-alias=Other]")
        wait_until(lambda: page.run(shown) == "Other", 30)
        assert "햔" in page.text()
        page.opened()
        wait_until(lambda: page.coordinator("Other").editor_open() and not page.coordinator("Letter").editor_open(), 30)
        page.press(".artifact-tab[data-alias=Letter]")
        wait_until(lambda: page.run(shown) == "Letter", 30)
        page.opened()
        assert page.file("Other") == (page.root / "artifacts/Other/received.docx").read_bytes()

        # Chosen again before the save was answered, the file stays, and can be typed in.
        page.run("window.stop = {path: 'native/save', how: 'hold'}")
        page.click(fmt)
        page.type("갹")
        page.press(".artifact-tab[data-alias=Other]")
        wait_until(lambda: page.run("return window.waiting.length") == 1, 60)
        assert page.run(HELD) == "Saving…"
        page.press(".artifact-tab[data-alias=Letter]")
        page.run("window.release()")
        page.saved("갹")
        wait_until(lambda: page.run(HELD) == "")
        assert page.run(shown) == "Letter"

        refuse(page, "b1: not this")
        page.click(fmt)
        page.type("귤")
        page.run("window.asked = []; window.confirm = (words) => { window.asked.push(words); return window.asked.length > 1; };")
        page.press(".artifact-tab[data-alias=Other]")
        wait_until(lambda: page.run("return window.asked.length") == 1, 30)
        assert page.run("return window.asked[0]") == (
            f"Your last changes to Letter are not in the file: b1: not this{COPY}. Go on without them?")
        assert page.run(shown) == "Letter" and page.run(HELD) == ""
        page.press(".artifact-tab[data-alias=Other]")
        wait_until(lambda: page.run(shown) == "Other", 30)


@not_in_safari("a window taken out of sight is not brought back by its driver")
def test_a_page_put_out_of_sight_saves(tmp_path: Path, fmt: str) -> None:
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.type("햔")
        # Hidden at once, before the pause is over; a hidden page's own timers slow down.
        page.run("""Object.defineProperty(document, 'visibilityState', {get: () => 'hidden', configurable: true});
          document.dispatchEvent(new Event('visibilitychange'));""")
        wait_until(lambda: page.revision() == 2, 20)
        assert "햔" in page.text()


def test_the_view_switch_and_export(tmp_path: Path, fmt: str) -> None:
    """Catches: a Read view behind the file; a choice not kept; an export without what was just
    typed, or of other bytes than the file's."""
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.type("햔귤")
        page.press("#native-switch [data-native-view=read]")
        words = """const doc = document.querySelector('#artifact-frame').contentDocument;
          return document.elementFromPoint(400, 500).id === 'artifact-frame' && doc.body.innerText.includes('햔귤')"""
        wait_until(lambda: page.run(words), 40)
        page.browser.refresh()
        wait_until(lambda: page.run("return document.querySelector('.native-view.active')?.dataset.nativeView") == "read")
        assert page.run("return document.querySelector('#native-frame').getAttribute('src')") is None
        page.press("#native-switch [data-native-view=edit]")
        page.opened()
        page.run("""window.blobs = []; const make = URL.createObjectURL;
          URL.createObjectURL = (blob) => { window.blobs.push(blob); return make.call(URL, blob); };
          HTMLAnchorElement.prototype.click = function () {};""")
        page.click(fmt)
        page.type("냑")
        page.run(f"document.querySelector('#download-{fmt}-btn').click()")
        wait_until(lambda: page.run("return window.blobs.length") == 1, 30)
        exported = page.run("""return window.blobs[0].arrayBuffer().then((data) =>
          btoa(Array.from(new Uint8Array(data), (byte) => String.fromCharCode(byte)).join('')))""")
        assert base64.b64decode(exported) == page.file() and "냑" in page.text()


def test_versions_restore_an_old_revision(tmp_path: Path, fmt: str) -> None:
    """Catches: other bytes than that revision's; the restore not a revision of its own; the editor
    left on what was restored over, whose next save would bring that back."""
    with received(tmp_path, letter(fmt)) as page:
        kept = {}
        for number, word in enumerate(("햔", "귤", "닭"), 2):
            page.click(fmt)
            page.type(word)
            page.saved(word)
            assert page.revision() == number
            kept[number] = page.file()
        page.press("#more-btn")
        page.press("#native-versions-btn")
        rows = "return [...document.querySelectorAll('#native-versions-list li')].map((row) => row.textContent)"
        listed = wait_until(lambda: page.run(rows))
        assert [row.split(".")[0] for row in listed] == ["4", "3", "2", "1"]
        assert "Edited on the page" in listed[0] and listed[0].endswith("Now") and "As received" in listed[3]
        with page.reloading():
            page.run("""[...document.querySelectorAll('#native-versions-list li')].find((row) => row.textContent.startsWith('2.'))
              .querySelector('button').click()""")
        assert page.file() == kept[2] and page.revision() == 5
        assert not page.run("return document.querySelector('#native-versions').open")
        page.click(fmt)
        page.type("쑥")
        page.saved("쑥")
        assert "햔" in page.text() and "귤" not in page.text() and "닭" not in page.text()


EDIT = "#native-switch [data-native-view=edit]"
SHOWN = "return document.querySelector('#native-switch .active')?.textContent"
LOADING = "return sessionStorage.getItem('html-mcp-native-loading:Letter')"


@pytest.mark.parametrize("fmt", FORMATS)
def test_an_editor_nobody_asked_for_is_let_go_out_of_sight(tmp_path: Path, fmt: str) -> None:
    """The editor started behind a page being read goes once the page has been out of sight for a
    while, as in a window put away, and is there again for the reader who comes back. One with the
    file open stays. Catches: some 300 MB held by every document nobody looks at."""
    started = "return document.querySelector('#native-frame').hasAttribute('src')"
    sight = "document.documentElement.style.display = arguments[0]"
    with received(tmp_path, letter(fmt)) as page:
        page.press("#native-switch [data-native-view=read]")
        wait_until(lambda: page.run(SHOWN) == "Read")
        page.browser.refresh()
        wait_until(lambda: page.run(started), 30)
        page.run("""const wait = window.setTimeout;
          window.setTimeout = (work, ms, ...rest) => wait(work, ms === 60000 ? 300 : ms, ...rest);""")
        time.sleep(4)  # the editor has started: one still starting is left to
        page.run(sight, "none")
        wait_until(lambda: not page.run(started), 10)
        page.run(sight, "")
        wait_until(lambda: page.run(started), 10)
        page.press(EDIT)
        page.opened()
        page.run(sight, "none")
        time.sleep(1.5)
        page.run(sight, "")
        page.opened()
        page.click(fmt)
        page.type("햔")
        wait_until(lambda: page.revision() == 2, 30)
        assert "햔" in page.text()


@not_in_safari("its driver plays no finger")
def test_a_touch_device_starts_in_read(tmp_path: Path, fmt: str) -> None:
    """Catches: the editors' many megabytes loaded on a tablet before they are asked for, even when
    its reader chose Edit there before; the project told again, while the editor loads or once it is
    open, taken for a new start or for a crash."""
    started = "return document.querySelector('#native-frame').hasAttribute('src')"
    with received(tmp_path, letter(fmt), opened=False, touch=True) as page:
        for _ in range(2):
            wait_until(lambda: page.run(SHOWN) == "Read")
            words = "return document.querySelector('#artifact-frame').contentDocument?.body?.innerText ?? ''"
            wait_until(lambda: SECOND[fmt][1] in page.run(words), 30)
            assert not page.run(started) and page.run(BAND) == ""
            page.press(EDIT)
            wait_until(lambda: page.run(started))
            for _ in range(2):
                page.on_server(page.shared.review.broadcast({"type": "state", **page.shared.review.project_state()}))
                page.opened()
                time.sleep(.5)
                assert page.run(SHOWN) == "Edit" and page.run(started) and page.run(BAND) == ""
            page.browser.navigate(page.base)


def test_a_crash_while_loading_falls_back_to_read(tmp_path: Path) -> None:
    """Catches: an editor that takes the page down with it started again by the page's own reload,
    without end; the mark left, so Edit is never had again."""
    with received(tmp_path, letter("docx")) as page:
        assert page.run(LOADING) is None
        page.run("sessionStorage.setItem('html-mcp-native-loading:Letter', '1')")
        page.browser.navigate(page.base)
        wait_until(lambda: page.run(BAND) == "The editor stopped while loading on this device; the file is shown "
                                             "read only. Try Edit again, or edit on a computer.")
        assert page.run(SHOWN) == "Read" and page.run(LOADING) is None
        page.press(EDIT)
        page.opened()
        assert page.run(BAND) == ""


@not_in_safari("its driver runs no script ahead of the page's")
def test_a_page_left_while_the_editor_loads_did_not_crash(tmp_path: Path) -> None:
    """Catches: a reader who reloads the page as the editor starts told that it stopped; a start not
    marked at all, before the editor is there to be given the file."""
    with received(tmp_path, letter("docx")) as page:
        page.browser.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": """
          if (window === top && sessionStorage.getItem('left') === null) {
            const look = setInterval(() => {
              const frame = document.querySelector('#native-frame');
              if (sessionStorage.getItem('html-mcp-native-loading:Letter') === null || !frame?.hasAttribute('src')) return;
              clearInterval(look);
              sessionStorage.setItem('left', document.querySelector('#native-status').textContent);
              location.reload();
            }, 5);
          }"""})
        page.browser.navigate(page.base)
        assert wait_until(lambda: page.run("return sessionStorage.getItem('left')")) == "Opening…"
        page.opened()
        assert page.run(SHOWN) == "Edit" and page.run(BAND) == "" and page.run(LOADING) is None


def test_edit_as_file_converts_a_pr3_artifact(tmp_path: Path, fmt: str) -> None:
    """Catches: the edits made in the page lost with the conversion; it made without the reader's
    word, or without saying that there is no way back; the page left on the HTML."""
    old = OTHER[fmt][0]
    with received(tmp_path, letter(fmt), opened=False, native=False) as page:
        content = page.root / "artifacts/Letter/content.html"
        content.write_text(content.read_text("utf-8").replace(old, "새낱말"), "utf-8")
        assert "새낱말" in content.read_text("utf-8")
        offered = "return !document.querySelector('#edit-as-file-btn').hidden"
        wait_until(lambda: page.run("return document.querySelector('#artifact-frame').contentDocument?.body?.innerText ?? ''"), 60)
        page.press("#more-btn")
        assert page.run(offered) and page.run("return document.querySelector('#native-switch').hidden")
        page.run("window.asked = []; window.confirm = (words) => { window.asked.push(words); return false; }")
        page.press("#edit-as-file-btn")
        [asked] = page.run("return window.asked")
        assert "cannot be undone" in asked and f"the {'Word' if fmt == 'docx' else 'Hangul'} file" in asked
        time.sleep(1)
        assert not (page.root / f"artifacts/Letter/document.{fmt}").exists()

        page.run("""window.confirm = () => true; window.real = window.fetch;
          window.fetch = async () => new Response('{"refused": "b1: <b>not</b> this", "error": "b1: <b>not</b> this"}', {status: 400})""")
        page.press("#edit-as-file-btn")
        wait_until(lambda: page.run("return document.querySelector('#export-notes').textContent") == "b1: <b>not</b> this")
        page.run("window.fetch = window.real")
        page.press("#edit-as-file-btn")
        wait_until(lambda: page.run("return !document.querySelector('#native-switch').hidden"), 60)
        page.opened()
        assert page.run(SHOWN) == "Edit" and page.revision() == 1
        assert "새낱말" in page.text() and old not in page.text()
        if fmt == "docx":
            assert "새낱말" in page.run(INNER + "return inner.document.body.innerText")
        assert page.run("return document.querySelector('#more-menu').hidden")
        page.press("#more-btn")
        assert not page.run(offered)


def linked_picture() -> bytes:
    """A Word file whose one picture is a link to another host."""
    return word_docx(
        '<w:p><w:r><w:t>Before the picture</w:t></w:r></w:p><w:p><w:r><w:t>Dear reader of the letter</w:t></w:r></w:p>'
        '<w:p><w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="914400" cy="457200"/>'
        '<wp:docPr id="1" name="far"/><a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:nvPicPr><pic:cNvPr id="1" name="far"/><pic:cNvPicPr/></pic:nvPicPr>'
        '<pic:blipFill><a:blip r:link="rId10"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="914400" cy="457200"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>'
        '</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>',
        rels=f'<Relationship Id="rId10" Type="{RELATIONSHIPS}/image" Target="http://far.example/picture.png" '
             'TargetMode="External"/>')


def outside(page: Page) -> list[str]:
    """The addresses off the server the browser was asked for since this was last asked, sent or
    not: a request the editors' policy stops is one the editors made."""
    asked = []
    for entry in page.browser.driver.get_log("performance"):
        message = json.loads(entry["message"])["message"]
        if message["method"] == "Network.requestWillBeSent":
            url = message["params"]["request"]["url"]
            if not url.startswith((page.base + "/", "data:", "blob:", "about:")):
                asked.append(url)
    # What the policy refuses is in the console, and may reach no request event.
    return asked + [line for line in page.browser.console_errors() if "Content Security Policy" in line]


@not_in_safari("its driver gives no log of the network")
@pytest.mark.parametrize("name", ["Letter.hwpx", "Letter.docx", "Linked.docx"])
def test_the_editors_make_no_request_outside_the_server(tmp_path: Path, monkeypatch, name: str) -> None:
    """The guard, at run time, of the rule that nothing leaves the review server."""
    from tests import html_chrome

    start = html_chrome.Chrome.start

    def logged(self, options, environment):
        options.set_capability("goog:loggingPrefs", {"performance": "ALL", "browser": "ALL"})
        return start(self, options, environment)
    monkeypatch.setattr(html_chrome.Chrome, "start", logged)
    alias, fmt = name.split(".")
    data = linked_picture() if alias == "Linked" else SAMPLE[fmt]()
    with received(tmp_path, (name, data)) as page:
        page.click(fmt)
        page.type("햔귤")
        page.saved("햔귤", alias)
        time.sleep(1)
        assert outside(page) == []
        # The log does see one, from the page and from the editor's frame, which its policy stops.
        page.run("fetch('http://outside.invalid/page').catch(() => {})")
        page.run(INNER + "inner.fetch('http://outside.invalid/editor').catch(() => {})")
        seen = []
        wait_until(lambda: seen.extend(outside(page)) or (
            any("outside.invalid/page" in line for line in seen) and any("outside.invalid/editor" in line for line in seen)))


def test_the_editors_address_never_carries_the_page_token(tmp_path: Path, monkeypatch, fmt: str) -> None:
    """The Word editor's bug report quotes its frame's address. Catches: the page's token in it, in
    the referrer, or anywhere an editor's own script reads."""
    monkeypatch.setattr("html_mcp_web.config.USER_CONFIG_DIR", tmp_path / "config")
    token = page_token.ensure_token()
    (tmp_path / "project").mkdir()
    with received(tmp_path / "project", letter(fmt), address=f"/?token={token}", config="page_token: true\n") as page:
        seen = page.run("""const windows = (win) => [win, ...Array.from({length: win.frames.length}, (_, at) => windows(win.frames[at])).flat()];
          return windows(document.querySelector('#native-frame').contentWindow)
            .map((win) => [win.location.href, win.document.referrer, win.document.cookie, win.name]);""")
        assert len(seen) == (2 if fmt == "hwpx" else 1) and "/_editors/" in seen[0][0]
        assert token not in json.dumps(seen) and "token" not in json.dumps(seen)
        assert token not in page.run("return location.href + document.cookie")


@pytest.mark.parametrize("missing", ["bundle", "node"])
def test_without_the_editors_the_file_is_read(tmp_path: Path, monkeypatch, missing: str) -> None:
    """Catches: an empty pane where the editors or Node are not installed; a page that does not say
    what to do; Edit that stays dead once they are."""
    installed, node = editors.installed, editors.node
    monkeypatch.setattr(editors, "installed" if missing == "bundle" else "node", lambda *args: None)
    with received(tmp_path, letter("docx"), opened=False) as page:
        words = {"bundle": "the editors are not installed; run html-mcp-web editors fetch",
                 "node": "Node 20.16 or later was not found; install it, or name it as node: in the config"}[missing]
        wait_until(lambda: page.run(BAND) == f"This file is shown read only: {words}")
        read = """const frame = document.querySelector('#artifact-frame');
          return document.elementFromPoint(400, 500) === frame && frame.contentDocument.body.innerText.includes('Dear reader')"""
        wait_until(lambda: page.run(read), 30)
        # The band stands above the page, not over it.
        assert page.run("""return document.querySelector('#artifact-frame').getBoundingClientRect().top
          >= document.querySelector('#native-band').getBoundingClientRect().bottom - 1""")
        assert not page.coordinator().editor_open()
        monkeypatch.setattr(editors, "installed", installed)
        monkeypatch.setattr(editors, "node", node)
        page.press("#native-switch [data-native-view=edit]")
        page.opened()
        assert page.run(BAND) == ""


@pytest.mark.parametrize("width", [390, 820, 1500], ids=["phone", "ipad", "desktop"])
def test_the_bars_fit_the_screen(tmp_path: Path, width: int) -> None:
    """Catches: the switch, the save's state, the band or the batch's bar past the screen's edge, or
    a band whose buttons cannot be reached."""
    with received(tmp_path, letter("docx")) as page:
        page.browser.set_window_rect(width=width, height=900)
        refuse(page, "b1 ('" + "Dear reader " * 6 + "'): the editor changed a drawing; nothing was saved")
        page.run("""document.querySelector('.layout').classList.add('sidebar-collapsed')""")
        page.on_server(page.coordinator().broadcast({
            "type": "native-revision", "alias": "Letter", "revision": 1, "by": "agent", "batch": "x",
            "blocks": ["b1", "b2", "t3.r1.c1"], "notes": ["word/document.xml rewritten, every other part kept as received", "a note about the edit"]}))
        wait_until(lambda: page.run("return !document.querySelector('#native-batch').hidden"))
        page.click("docx")
        page.type("a")
        wait_until(lambda: page.run(BAND) != "", 20)
        assert page.run("return document.querySelector('#native-batch p').textContent") == (
            "The agent changed 2 paragraphs and 1 table. a note about the edit")
        over = page.run("""return [...document.querySelectorAll('#native-switch, #native-status, #native-band *, #native-batch *')]
          .filter((part) => { const box = part.getBoundingClientRect();
            return box.width === 0 || box.left < -1 || box.right > innerWidth + 1 || box.bottom > innerHeight + 1; })
          .map((part) => part.outerHTML.slice(0, 80))""")
        assert over == []


@not_in_safari("its driver plays no finger")
@pytest.mark.parametrize("width", [375, 820], ids=["phone", "ipad"])
def test_the_files_bar_fits_a_touch_screen(tmp_path: Path, width: int) -> None:
    """On a touch screen the page's view tabs stand in the bar too. Catches: its last buttons, or the
    save's state, past the screen's edge."""
    with received(tmp_path, letter("docx"), opened=False, touch=True) as page:
        page.browser.set_window_rect(width=width, height=900)
        assert page.run("return innerWidth") == width
        over = """return [...document.querySelectorAll('.workspace-toolbar button, #native-status')]
          .filter((part) => { const box = part.getBoundingClientRect();
            return getComputedStyle(part).display !== 'none' && box.width > 0 && (box.left < 0 || box.right > innerWidth); })
          .map((part) => `${part.id || part.textContent} ${part.getBoundingClientRect().right}`)"""
        wait_until(lambda: page.run(SHOWN) == "Read")
        time.sleep(1)
        assert page.run(over) == []
        page.press(EDIT)
        page.opened()
        refuse(page, "b1: not this")
        page.click("docx")
        page.type("a")
        wait_until(lambda: page.status() == "Not saved", 20)
        assert page.run(over) == []
        page.run("document.querySelector('#native-status').textContent = 'Not in the file'")  # the longest
        assert page.run(over) == []


def test_the_agents_blocks_are_marked_for_a_moment(tmp_path: Path, fmt: str) -> None:
    find, block = OTHER[fmt]
    count = {"hwpx": "document.querySelector('#native-frame').contentDocument.querySelector('iframe')?.contentDocument"
                     "?.querySelectorAll('.html-mcp-marks > div').length ?? 0",
             "docx": "((w) => [...w.document.querySelectorAll('*')].filter((one) => w.getComputedStyle(one)"
                     ".backgroundColor.startsWith('rgba(255, 196, 0')).length)(document.querySelector('#native-frame').contentWindow)"}[fmt]
    with received(tmp_path, letter(fmt)) as page:
        # Watched in the page: on a slow machine the marks may be gone again before this hears of them.
        page.run(f"window.marked = []; setInterval(() => {{ window.marked.push({count}); }}, 100)")
        time.sleep(1)
        assert set(page.run("return window.marked")) == {0}
        with page.reloading():
            agent(page, fmt, find, block, "새낱말")
        wait_until(lambda: (seen := page.run("return window.marked")) and max(seen) > 0 and seen[-1] == 0, 30)


# From the review of Task 10: ways to a wrong file with "Saved" showing.

def unheard(page: Page):
    """The server's word to the pages stopped, until the function returned is called."""
    coordinator = page.coordinator()
    tell = coordinator.broadcast

    async def nobody(message: dict) -> None:
        pass
    coordinator.broadcast = nobody

    def hear() -> None:
        coordinator.broadcast = tell
    return hear


#: The paragraph a new one is typed after: its words and its line, as click() takes them.
LAST = {"docx": ("Closing paragraph", 1), "hwpx": (None, 19)}
#: The agent's words elsewhere, away from that paragraph.
FIRST = {"docx": OTHER["docx"], "hwpx": ("예산", "b2")}


def new_paragraph(page: Page, fmt: str, words: str) -> None:
    page.click(fmt, *LAST[fmt])
    keys = page.browser.actions("key", "keyboard")
    for key in ("\ue010", "\ue007"):  # End, Enter
        keys.key_down(key).key_up(key).pause(30)
    keys.perform()
    page.type(words)


def test_a_rebased_save_sent_again_writes_its_paragraph_once(tmp_path: Path, fmt: str) -> None:
    """Catches: a save written onto the agent's edit, its answer lost, written once more when it is
    sent again; or told as a conflict with itself; the editor left without the agent's words."""
    with received(tmp_path, letter(fmt)) as page:
        unheard(page)
        agent(page, fmt, *FIRST[fmt], "새낱말")
        page.run("window.stop = {path: 'native/save', how: 'fail'}")
        new_paragraph(page, fmt, "귤")
        wait_until(lambda: page.status() == "Not saved", 20)
        assert page.text().count("귤") == 1
        with page.reloading():
            page.run("window.stop = null")
        time.sleep(2)
        assert page.text().count("귤") == 1 and "새낱말" in page.text()
        assert (page.status(), page.run(BAND)) == ("Saved", "")
        assert not page.coordinator().conflicts.exists()


def test_typing_after_a_lost_cache_writes_a_rebased_paragraph_once(tmp_path: Path, fmt: str) -> None:
    """Catches: the save after a rebased one counted from the output before that one, once the
    server lost what the rebased one stood on: its paragraph twice in the file."""
    with received(tmp_path, letter(fmt)) as page:
        unheard(page)
        agent(page, fmt, *FIRST[fmt], "새낱말")
        # The file is not loaded again after the rebased save: its answer waits while more is typed.
        page.run("window.stop = {path: 'native/save', how: 'hold'}")
        new_paragraph(page, fmt, "귤")
        wait_until(lambda: "귤" in page.text() and page.run("return window.waiting.length") == 1, 60)
        page.type("햔")
        time.sleep(1)
        shutil.rmtree(page.coordinator().cache)
        with page.reloading():
            page.run("window.release()")
        assert page.text().count("귤") == 1 and page.text().count("귤햔") == 1 and "새낱말" in page.text()
        assert (page.status(), page.run(BAND)) == ("Saved", "")
        assert not page.coordinator().conflicts.exists()


def replace_file(page: Page, data: bytes) -> None:
    """Letter removed and another file imported under its name, within one look of the watcher."""
    async def replaced() -> None:
        config = page.root / ".html-mcp-web.yaml"
        remove_artifact(config, "Letter", page.root / "artifacts/Letter")
        shutil.rmtree(page.root / "artifacts/Letter")
        import_file(page.root, config, data, "Letter.docx")
    page.on_server(replaced())


OLD = word_docx("".join(f"<w:p><w:r><w:t>{words}</w:t></w:r></w:p>" for words in ("Old title", "Dear old reader", "Bye")))
OTHER_FILE = ("Other.docx", word_docx("<w:p><w:r><w:t>Other file</w:t></w:r></w:p>"))


@pytest.mark.parametrize("told", [True, False], ids=["told", "not told"])
def test_another_file_of_the_same_name_is_never_written_into(tmp_path: Path, told: bool) -> None:
    """Catches: the editor left on a file that was removed, since the new one's revisions start at
    1 too; its words saved into the new file; and, when the page was not told, the owner's version
    dropped in silence."""
    with received(tmp_path, OTHER_FILE, ("Letter.docx", OLD), address="/?artifact=Letter") as page:
        before = page.coordinator()
        page.click("docx", "Dear old reader")
        if not told:
            # The page is asleep, and hears of nothing.
            page.on_server(deafen(page.shared.review))
        replace_file(page, CONTRACT)
        wait_until(lambda: page.shared.review.natives.get("Letter") not in (None, before), 30)
        if told:
            wait_until(lambda: "Clause 1" in page.run(INNER + "return inner.document.body.innerText"), 30)
            assert page.run(BAND) == ""
        else:
            page.type("zq")
            wait_until(lambda: page.run(BAND).startswith("Not saved: this file was replaced by another"), 30)
            wait_until(lambda: "Clause 1" in page.run(INNER + "return inner.document.body.innerText"), 30)
            copies = list(page.coordinator().conflicts.iterdir())
            assert len(copies) == 1 and "zq" in entries(copies[0].read_bytes())[MAIN["docx"]][1].decode("utf-8")
        page.opened()
        assert page.file() == CONTRACT
        page.click("docx", "Clause 1")
        page.type("9")
        wait_until(lambda: "9" in page.text() and page.status() == "Saved", 30)
        assert "Clause 2: sign" in page.text()


def test_a_version_of_the_file_before_is_not_restored(tmp_path: Path) -> None:
    """Catches: a version chosen in the list of a file that was replaced since, restored as the
    new file's version of that number."""
    with received(tmp_path, OTHER_FILE, ("Letter.docx", OLD), address="/?artifact=Letter") as page:
        page.click("docx", "Dear old reader")
        page.type("9")
        page.saved("9")
        page.press("#more-btn")
        page.press("#native-versions-btn")
        wait_until(lambda: page.run("return document.querySelectorAll('#native-versions-list button').length") == 1)
        page.on_server(deafen(page.shared.review))
        before = page.coordinator()
        replace_file(page, CONTRACT)
        wait_until(lambda: page.shared.review.natives.get("Letter") not in (None, before), 30)
        page.run("document.querySelector('#native-versions-list button').click()")
        wait_until(lambda: "another file" in page.run("return document.querySelector('#native-versions-note').textContent"), 30)
        assert page.file() == CONTRACT and page.revision() == 1


def test_a_document_opened_inside_the_editor_is_never_saved_over_the_file(tmp_path: Path) -> None:
    """The Word editor made to hold another document without the page's knowing, as a File, Open of its
    own would. Catches: that document written over the file at the next key; no way back to the file."""
    with received(tmp_path, ("Letter.docx", OLD)) as page:
        page.run("""const bytes = Uint8Array.from(atob(arguments[0]), (byte) => byte.charCodeAt(0));
          document.querySelector('#native-frame').contentWindow.postMessage(
            {type: 'load', bytes, revision: 1, name: 'Contract.docx'}, location.origin);""",
                 base64.b64encode(CONTRACT).decode())
        wait_until(lambda: "Clause 1" in page.run(INNER + "return inner.document.body.innerText"), 20)
        page.click("docx", "Clause 1")
        page.type("9")
        wait_until(lambda: page.run(BAND).startswith("Not saved: another document was opened in the editor"), 30)
        assert page.status() == "Not saved" and page.file() == OLD and page.revision() == 1
        with page.reloading():
            page.button("#native-band", "Reload file")
        page.click("docx", "Dear old reader")
        page.type("9")
        page.saved("9")
        assert "Old title" in page.text() and "Clause" not in page.text()
        wait_until(lambda: page.run(BAND).startswith("A version of this file with changes that are not in it is kept"))


CLASH = "Not saved: someone changed this paragraph meanwhile. Your version is kept"
KEPT = "return [...document.querySelectorAll('#native-copies-list li')].map((line) => line.textContent)"


def clash(page: Page, fmt: str, words: str, find: str | None = None, put: str = "새낱말") -> None:
    """*words* typed into the agent's paragraph, of whose edit the page has not heard."""
    hear = unheard(page)
    agent(page, fmt, find or OTHER[fmt][0], OTHER[fmt][1], put)
    page.click(fmt, {"hwpx": None, "docx": "A centred paragraph"}[fmt], 19)
    page.type(words)
    hear()


def copies_open(page: Page) -> None:
    page.press("#more-btn")
    page.press("#native-versions-btn")
    wait_until(lambda: page.run("return document.querySelector('#native-versions').open"))


def test_a_conflict_copy_is_announced_until_it_is_seen_to(tmp_path: Path, fmt: str) -> None:
    """Review of Task 10, 4. Catches: the only copy of someone's words, made by a save just before
    the page loaded itself again, never told of; one told of in a tab alone, or forgotten when
    another artifact is shown; one that is dismissed told of again; one with no way to it later."""
    with received(tmp_path, OTHER_FILE, letter(fmt), address="/?artifact=Letter") as page:
        clash(page, fmt, "귤")
        # A newer server's description: the page saves, meets the agent's edit, and loads itself again.
        page.on_server(page.shared.review.broadcast(
            {"type": "state", **page.shared.review.project_state(), "static": "newer"}))
        wait_until(lambda: page.run("return window.calls === undefined"), 30)
        page.opened()
        assert "귤" not in page.text() and "새낱말" in page.text()
        told = wait_until(lambda: page.run(BAND))
        assert told.startswith("A version of this file with changes that are not in it is kept"), told

        # In another tab too, until it is dismissed in either.
        first = page.browser.driver.current_window_handle
        page.browser.driver.switch_to.new_window("tab")
        page.browser.navigate(page.base + "/?artifact=Letter")
        second = page.browser.driver.current_window_handle
        wait_until(lambda: page.run(BAND) == told, 60)
        page.press(".artifact-tab[data-alias=Other]")
        wait_until(lambda: page.run(BAND) == "", 30)
        page.press(".artifact-tab[data-alias=Letter]")
        wait_until(lambda: page.run(BAND) == told, 30)
        page.button("#native-band", "Dismiss")
        wait_until(lambda: page.run(BAND) == "")
        page.browser.driver.switch_to.window(first)
        wait_until(lambda: page.run(BAND) == "")
        page.browser.driver.switch_to.window(second)
        page.browser.driver.close()
        page.browser.driver.switch_to.window(first)
        page.browser.navigate(page.base + "/?artifact=Letter")
        page.opened()
        time.sleep(1)
        assert page.run(BAND) == ""

        # It is still among the versions, and goes only when the reader says so.
        copies_open(page)
        assert len(wait_until(lambda: page.run(KEPT))) == 1
        name = next(page.coordinator().conflicts.iterdir()).name
        href = page.run("return document.querySelector('#native-copies-list a').getAttribute('href')")
        with urllib.request.urlopen(f"{page.base}/{href}") as reply:
            assert "귤" in entries(reply.read())[MAIN[fmt]][1].decode("utf-8")
        page.run("window.asked = []; window.confirm = (words) => { window.asked.push(words); return window.asked.length > 1; };")
        page.button("#native-copies-list", "Delete")
        assert name in page.run("return window.asked[0]") and len(page.run(KEPT)) == 1
        page.button("#native-copies-list", "Delete")
        wait_until(lambda: page.run(KEPT) == [])
        assert list(page.coordinator().conflicts.iterdir()) == []


def test_two_conflict_copies_are_told_of_one_after_the_other(tmp_path: Path) -> None:
    """Catches: a second copy hidden behind the first; a downloaded one told of again; the words of
    the clash itself, as it happens, lost to the general ones."""
    with received(tmp_path, letter("docx")) as page:
        for number, edit in enumerate((("귤",), ("닭", "새낱말", "outlay")), 1):
            with page.reloading():
                clash(page, "docx", *edit)
            assert len(page.coordinator().kept()) == number and page.run(BAND) == CLASH
        offered = "return document.querySelector('#native-band a')?.download"
        newest, first = (copy["name"] for copy in page.coordinator().kept())
        wait_until(lambda: page.run(offered) == newest)
        page.run("document.querySelector('#native-band a').click()")
        wait_until(lambda: page.run(offered) == first)
        page.button("#native-band", "Dismiss")
        wait_until(lambda: page.run(BAND) == "")
        copies_open(page)
        assert len(wait_until(lambda: page.run(KEPT))) == 2


# The editors' own handles, found in my frame as the bundle's tests find them in theirs.
HANDLES = {kind: text.replace("editor-frame", "native-frame") for kind, text in (("hwpx", STUDIO), ("docx", REACT))}


def lines(fmt: str, *words: str) -> bytes:
    """A file of these paragraphs alone."""
    if fmt == "docx":
        return word_docx("".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in words))
    return hangul_hwpx("".join(
        '<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
        f'<hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p>' for text in words))


def test_the_reader_is_put_back_where_they_were(tmp_path: Path, fmt: str) -> None:
    """Catches: the file loaded again after an agent's edit shown from its top, or at the place that
    was so many pixels down, which the paragraphs put in above have moved."""
    top = SCROLLED[fmt].replace("editor-frame", "native-frame")
    with received(tmp_path, (f"Letter.{fmt}", lines(fmt, *(f"Paragraph {n}" for n in range(200))))) as page:
        page.run("""window.places = [];
          window.addEventListener('message', (event) => { if (event.data?.type === 'viewing') window.places.push(event.data); });
          document.querySelector('#native-frame').contentWindow.addEventListener('message', (event) => {
            if (event.data?.type === 'view') window.view = event.data; });""")
        page.run(top.replace("return ", "").rstrip(";") + " = 2600;" if fmt == "docx"
                 else top.replace("return input.container.scrollTop", "input.container.scrollTop = 2600"))
        wait_until(lambda: page.run("return window.places.length"), 10)
        time.sleep(1)
        place = page.run("return window.places.at(-1)")
        was = page.run(top)
        assert was > 2000 and place["block"] != "b0"
        with page.reloading():
            batch(page, [{"op": "insert_paragraph", "after": "b0", "text": "New words from the agent"}] * 8)
        # The bar with the agent's Undo makes the editor a little lower, which may move it by a line.
        last = page.run("return window.view")
        assert abs(int(last["text"].split()[1]) - int(place["text"].split()[1])) <= 1
        page.run("window.places = []")
        wait_until(lambda: page.run(top) > was + 40, 10)
        time.sleep(1)
        page.run(top.replace("return ", "").rstrip(";") + " += 1;" if fmt == "docx"
                 else top.replace("return input.container.scrollTop", "input.container.scrollTop += 1"))
        now = wait_until(lambda: page.run("return window.places.at(-1)"), 10)
        assert now["text"] == last["text"] and abs(now["top"] - last["top"]) <= 3, (last, now)


def test_an_edit_the_editor_tells_of_late_is_saved_before_the_file_is_opened_again(tmp_path: Path) -> None:
    """Catches: the agent's version put over words the editor had taken, but told of only once the
    page had asked for that version."""
    with received(tmp_path, letter("hwpx")) as page:
        page.run("window.stop = {path: 'native/file', how: 'hold'}")
        agent(page, "hwpx", *OTHER["hwpx"], "새낱말")
        wait_until(lambda: page.run("return window.waiting.length"), 30)
        page.run(HANDLES["hwpx"] + "deps.wasm.insertText(0, 1, 0, '햔'); deps.eventBus.emit('document-changed')")
        time.sleep(1)  # the studio is looked at every 300 ms
        page.run("window.stop = null; release()")
        page.saved("햔")
        page.opened()
        assert "새낱말" in page.text() and page.run(BAND) == ""


def test_an_editor_with_another_document_in_it_saves_nothing(tmp_path: Path, fmt: str) -> None:
    """Catches: the editor's word that it holds another document taken for a passing fault: the
    message gone at the next key, or that document saved; no way back to the file."""
    other = lines(fmt, *(f"Another document's paragraph {n}" for n in range(30)))
    way = {"hwpx": "deps.loadDocument(bytes, 'other.hwpx')", "docx": "editor.getEditor().load(bytes)"}[fmt]
    with received(tmp_path, letter(fmt)) as page:
        before = page.file()
        page.run(INNER + HANDLES[fmt] + "const bytes = new inner.Uint8Array(arguments[0]);" + way, list(other))
        if fmt == "hwpx":
            # What opens a document this way in the studio asks for the computer's fonts.
            wait_until(lambda: page.run(INNER + """const button = [...inner.document.querySelectorAll('button')]
              .find((one) => one.textContent === '대체 글꼴로 보기'); button?.click(); return Boolean(button)"""), 30)
        time.sleep(2)
        page.browser.actions("pointer", "mouse", {"pointerType": "mouse"}).pointer_move(500, 600) \
            .pointer_down().pointer_up().perform()
        page.type("햔")
        wait_until(lambda: "another document" in page.run(BAND), 30)
        page.type("귤")
        time.sleep(3)
        assert "another document" in page.run(BAND) and page.status() == "Not saved"
        assert page.file() == before and page.revision() == 1
        with page.reloading():
            page.button("#native-band", "Reload file")
        page.click(fmt)
        page.type("닭")
        page.saved("닭")
        assert page.run(BAND) == "" and changed_blocks(SAMPLE[fmt](), page.file(), MAIN[fmt], fmt) == [SECOND[fmt][0]]


async def deafen(server) -> None:
    """The server's messages to every page stopped."""
    async def nobody(message: dict) -> None:
        pass
    server.broadcast = nobody
    for coordinator in server.natives.values():
        coordinator.broadcast = nobody


def newer_code(page: Page) -> None:
    """The page told that the server serves other code than it runs."""
    page.on_server(page.shared.review.broadcast({"type": "state", **page.shared.review.project_state(), "static": "newer"}))


def test_newer_code_waits_for_a_refused_save(tmp_path: Path, fmt: str) -> None:
    """Review 1b, 1. Catches: the page loaded again for the server's newer code over words that could
    not be saved, which an iPad does without asking; a page that never takes the newer code after."""
    with received(tmp_path, letter(fmt)) as page:
        allow = refuse(page, "b1: not this")
        page.run("window.here = 1")
        page.click(fmt)
        page.type("햔")
        wait_until(lambda: page.status() == "Not saved", 20)
        # What the page asks before it goes cannot hold it here, as on an iPad.
        page.run("""window.addEventListener('beforeunload', (event) => event.stopImmediatePropagation(), true);
          BeforeUnloadEvent.prototype.preventDefault = () => {};
          Object.defineProperty(BeforeUnloadEvent.prototype, 'returnValue', {set() {}, configurable: true});""")
        newer_code(page)
        wait_until(lambda: page.run(BAND) == (
            f"Not saved: b1: not this{COPY}. A newer version of this page waits until this is saved"), 20)
        time.sleep(2)
        assert page.run("return window.here") == 1 and page.status() == "Not saved"
        allow()
        page.type("귤")
        wait_until(lambda: page.run("return window.here ?? null") is None, 30)
        page.opened()
        assert "햔귤" in page.text() and page.run(BAND) == ""
        assert not list(page.coordinator().conflicts.iterdir())


def test_a_refused_save_outlives_its_page(tmp_path: Path, fmt: str) -> None:
    """Review 1b, 1. The tab closed or loaded again, which an iPad does not ask about. Catches: the
    words nowhere; the reader not told where they are."""
    with received(tmp_path, letter(fmt)) as page:
        refuse(page, "b1: not this")
        page.click(fmt)
        page.type("햔")
        wait_until(lambda: page.status() == "Not saved", 20)
        page.browser.navigate("about:blank")
        page.browser.navigate(page.base)
        wait_until(lambda: page.run(BAND).startswith("A version of this file with changes that are not in it is kept"), 30)
        kept = list(page.coordinator().conflicts.iterdir())
        assert len(kept) == 1 and "햔" in entries(kept[0].read_bytes())[MAIN[fmt]][1].decode("utf-8")


def test_a_file_that_could_not_be_written_is_not_called_saved(tmp_path: Path, monkeypatch) -> None:
    """Review 1b, 2. The working file held open by Word on Windows. Catches: a bar that says Saved while
    document.docx has the old words, in Edit, in Read and after the page is loaded again; the message
    left after the file has them."""
    from html_mcp_web.native import session

    real, held = session.write_atomically, []

    def write(path, data, *given, **named):
        if held and Path(path).name == "document.docx":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, data, *given, **named)
    monkeypatch.setattr(session, "write_atomically", write)
    monkeypatch.setattr(session, "AGAIN_SECONDS", 0.2)
    monkeypatch.setattr(session, "AGAIN_MOST_SECONDS", 1.0)
    with received(tmp_path, letter("docx")) as page:
        held.append(True)
        page.click("docx")
        page.type("햔")
        words = ("Version 2 is kept, but document.docx could not be written (Permission denied). "
                 "Close it in other programs; it is tried again")
        wait_until(lambda: (page.status(), page.run(BAND)) == ("Not in the file", words), 20)
        assert page.revision() == 2 and page.coordinator().document.read_bytes() == word_sample()
        page.press("#native-switch [data-native-view=read]")
        time.sleep(1)
        assert page.run(BAND) == words
        page.browser.navigate(page.base)
        wait_until(lambda: page.run(BAND) == words, 60)
        held.clear()
        wait_until(lambda: page.run(BAND) == "", 20)
        assert "햔" in page.text()
        page.press("#native-switch [data-native-view=edit]")
        page.opened()


def test_typing_goes_on_after_the_agents_edit(tmp_path: Path, fmt: str) -> None:
    """Review 1b, 3. Catches: the words typed after the editor has the agent's edit dropped, or put
    elsewhere than where the caret was."""
    find, block = OTHER[fmt]
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.type("햔")
        page.saved("햔")
        with page.reloading():
            agent(page, fmt, find, block, "새낱말")
        wait_until(lambda: page.run(INNER + "return inner.document.hasFocus() && inner.document.activeElement !== inner.document.body"), 5)
        page.type("귤r")
        page.saved("햔귤r")
        assert "새낱말" in page.text()


def test_keys_meant_for_the_editor_never_work_the_comments(tmp_path: Path, fmt: str) -> None:
    """Review 1b, 3. Letters typed while the agent edits, and after its edit took the paragraph the
    caret was in. Catches: R resolving the comment whose card was opened last, A archiving it; the
    letters written at the file's start, whose editor takes the focus by itself with each file."""
    with received(tmp_path, letter(fmt)) as page:
        anchor = {"kind": "text", "quote": "nowhere", "prefix": "", "suffix": "", "start": {"path": [0], "offset": 0},
                  "end": {"path": [0], "offset": 0}, "artifact_digest": ""}
        page.run("""return fetch('/artifacts/Letter/comments', {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({anchor: arguments[0], text: 'Is this right?'})}).then((answer) => answer.text())""", anchor)
        wait_until(lambda: page.run("return document.querySelector('#comments-list .cmt') !== null"))
        card = "document.querySelector('#comments-list .cmt .cmt-head').click()"
        page.run(card)

        def cards() -> list:
            with urllib.request.urlopen(f"{page.base}/artifacts/Letter/comments") as reply:
                said = json.loads(reply.read())
            return [one["status"] for one in (said["comments"] if isinstance(said, dict) else said)]
        before = cards()
        page.click(fmt)
        page.type("갹")
        page.saved("갹")
        page.on_server(page.coordinator().broadcast({"type": "native-lock", "alias": "Letter"}))
        wait_until(lambda: page.run(HELD) == "The agent is editing…")
        keys = page.browser.actions("key", "keyboard")
        for letter_ in "rac":
            keys.key_down(letter_).key_up(letter_).pause(30)
        keys.perform()
        time.sleep(0.5)
        assert cards() == before and not page.run("return document.querySelector('dialog[open]') !== null")
        page.on_server(page.coordinator().broadcast({"type": "native-unlock", "alias": "Letter"}))
        wait_until(lambda: page.run(HELD) == "")
        # The focus goes to a button and back without a click, as a jump or a tab key takes it.
        page.run("""let at = document.activeElement;
          while (at.tagName === 'IFRAME' && at.contentDocument.activeElement) at = at.contentDocument.activeElement;
          document.querySelector('#native-switch button').focus();
          document.querySelector('#native-frame').contentWindow.focus();
          at.focus()""")
        # The caret's own paragraph is written anew.
        line = next(line for line in page.on_server(page.coordinator().read(None, None))["text"].splitlines() if "갹" in line)
        at, word = line.split()[0], re.search(r"[가-힣A-Za-z]*갹[가-힣A-Za-z]*", line)[0]
        with page.reloading():
            agent(page, fmt, word, at, "다른 말")
        revision = page.revision()
        keys = page.browser.actions("key", "keyboard")
        for letter_ in "rac":
            keys.key_down(letter_).key_up(letter_).pause(30)
        keys.perform()
        time.sleep(4)
        assert cards() == before and page.revision() == revision and "rac" not in page.text()
        assert not page.run("return document.querySelector('dialog[open]') !== null")
        # The reader goes elsewhere in the page, and the keys work the list again.
        page.press("#native-status")
        page.browser.actions("key", "keyboard").key_down("c").key_up("c").perform()
        wait_until(lambda: page.run("return document.querySelector('dialog[open]') !== null"))
        page.run("document.querySelector('dialog[open]').close()")
        # A click in the text takes the keys back.
        page.click(fmt)
        page.type("냑")
        page.saved("냑")


def test_the_agents_edit_leaves_the_focus_where_it_is(tmp_path: Path, fmt: str) -> None:
    """Catches: a reply being written in the list as the agent edits the file, its next words written at
    the file's start or taken for the list's keys."""
    find, block = OTHER[fmt]
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        page.run("""const box = document.createElement('textarea'); box.id = 'reply';
          box.style.cssText = 'position:fixed;right:20px;bottom:60px;z-index:99';
          document.body.append(box)""")
        page.press("#reply")
        page.type("on")
        with page.reloading():
            agent(page, fmt, find, block, "새낱말")
        page.browser.actions("key", "keyboard").key_down("e").key_up("e").perform()
        time.sleep(4)
        assert page.run("return [document.activeElement.id, document.querySelector('#reply').value]") == ["reply", "one"]
        assert page.revision() == 2


@pytest.mark.parametrize("begun", ["before", "meanwhile"])
def test_the_first_opening_leaves_the_focus_where_it_is(tmp_path: Path, fmt: str, begun: str) -> None:
    """Catches: a reply being written as the file is first opened, its next words written into the file."""
    with received(tmp_path, letter(fmt)) as page:
        page.press('#native-switch [data-native-view="read"]')
        page.browser.navigate(page.base + "/")
        page.run(WRAP)
        wait_until(lambda: page.run(SHOWN) == "Read")
        page.run("""const box = document.createElement('textarea'); box.id = 'reply';
          box.style.cssText = 'position:fixed;right:20px;bottom:60px;z-index:99';
          document.body.append(box); window.stop = {path: 'native/file', how: 'hold'}""")
        page.press(EDIT)
        wait_until(lambda: page.run("return window.waiting.length") == 1, 60)
        if begun == "before":
            page.press("#reply")
            page.type("on")
        else:  # as the editor is handed the file
            page.run("""document.querySelector('#native-frame').contentWindow.addEventListener('message',
              ({data}) => { if (data.type === 'load') document.querySelector('#reply').focus(); })""")
        page.run("window.release()")
        page.opened()
        time.sleep(1)
        page.browser.actions("key", "keyboard").key_down("e").key_up("e").perform()
        time.sleep(3)
        assert page.run("return document.querySelector('#reply').value") == ("one" if begun == "before" else "e")
        assert page.revision() == 1


def test_an_artifact_taken_out_while_typed_in_is_told_of(tmp_path: Path) -> None:
    """Review 1b, 6. Catches: the last words gone with the editor as the page goes to another
    artifact, without a word to the reader."""
    with received(tmp_path, letter("docx"), ("Other.docx", word_docx("<w:p><w:r><w:t>Other file</w:t></w:r></w:p>")),
                  address="/?artifact=Letter") as page:
        page.click("docx")
        page.run("window.stop = {path: 'native/save', how: 'hold'}")
        page.type("햔")
        remove_artifact(tmp_path / ".html-mcp-web.yaml", "Letter", tmp_path / "artifacts/Letter")
        said = "Letter is not in the project any more. What you typed last may not be in its file"
        wait_until(lambda: page.run(BAND) == said, 30)
        page.run("window.release()")
        page.opened()
        assert page.run("return document.querySelector('.artifact-tab.active').dataset.alias") == "Other"
        assert page.run(BAND) == said
        page.button("#native-band", "Dismiss")
        assert page.run(BAND) == ""


def test_typing_without_a_pause_is_saved_meanwhile(tmp_path: Path, fmt: str) -> None:
    """Review 1b, 7. Catches: nothing saved for as long as the reader types on."""
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt)
        # A slow machine may itself pause between two letters, and a save after that is a save too.
        page.run(INNER + """window.longest = 0; window.last = performance.now();
          window.typed = () => { window.longest = Math.max(window.longest, performance.now() - window.last);
            window.last = performance.now(); };
          inner.addEventListener('keydown', window.typed, true);""")
        started = time.monotonic()
        while page.revision() == 1:
            assert time.monotonic() - started < 40
            page.type("x")
            time.sleep(0.5)
        took = time.monotonic() - started
        assert took > 8 or page.run("window.typed(); return window.longest") > 1400, took
        page.type("y")
        page.saved("xy")


@not_in_safari("its driver has no input method")
def test_a_syllable_being_composed_is_not_cut_by_the_save(tmp_path: Path, fmt: str) -> None:
    """Review 1b, 7. Catches: the save of long typing made in the middle of a syllable, or put off until
    the next pause because of one."""
    with received(tmp_path, letter(fmt)) as page:
        page.run(INNER + """window.composing = false; window.flushes = [];
          inner.addEventListener('compositionstart', () => { window.composing = true; }, true);
          inner.addEventListener('compositionend', () => { window.composing = false; }, true);
          document.querySelector('#native-frame').contentWindow.addEventListener('message', (event) => {
            if (event.data.type === 'flush') window.flushes.push(window.composing); });""")

        def compose(step: str) -> None:
            page.browser.driver.execute_cdp_cmd("Input.imeSetComposition", {
                "text": step, "selectionStart": len(step), "selectionEnd": len(step)})
        page.click(fmt)
        for _ in range(3):
            compose("ㅎ")
            page.browser.driver.execute_cdp_cmd("Input.insertText", {"text": "한"})
        # One syllable for longer than a change may wait, its letters less than a pause apart.
        started = time.monotonic()
        while time.monotonic() - started < 14:
            for step in "하한":
                compose(step)
                time.sleep(0.5)
        assert page.run("return window.composing")
        assert page.run("return window.flushes") == []
        page.browser.driver.execute_cdp_cmd("Input.insertText", {"text": "글"})
        # At once, sooner than the pause in typing would have it.
        wait_until(lambda: page.run("return window.flushes").count(False) >= 1, 1.4)
        page.saved("한한한글")


#: The page's wait for a silent server made short.
IMPATIENT = """const later = window.setTimeout.bind(window);
  window.setTimeout = (call, wait, ...given) => later(call, wait === 20000 ? 700 : wait === 5000 ? 1000 : wait, ...given);"""


def test_a_server_that_does_not_send_the_file_is_asked_again(tmp_path: Path) -> None:
    """Review 1b, 8. Catches: the editor held for as long as the browser keeps the connection; another
    artifact that cannot be chosen meanwhile; a file that never opens after."""
    other = ("Other.docx", word_docx("<w:p><w:r><w:t>Other file</w:t></w:r></w:p>"))
    with received(tmp_path, letter("docx"), other, address="/?artifact=Letter") as page:
        shown = "return document.querySelector('.artifact-tab.active').dataset.alias"
        page.run(IMPATIENT)
        page.run("window.stop = {path: 'native/file', how: 'hold'}")
        agent(page, "docx", *OTHER["docx"], "outlay")
        wait_until(lambda: page.run(BAND) == "Not saved: the server did not answer; it is tried again", 20)
        # The editor can be typed in between two tries, and has the file once the server sends it.
        wait_until(lambda: page.run(HELD) == "", 5)
        page.run("window.release()")
        wait_until(lambda: "outlay" in page.run(INNER + "return inner.document.body.innerText"), 30)
        page.opened()
        assert page.run(BAND) == ""

        page.run("window.stop = {path: 'Other/native/file', how: 'hold'}")
        page.press(".artifact-tab[data-alias=Other]")
        wait_until(lambda: page.run(HELD) == "The server does not answer; it is tried again…", 60)
        page.press(".artifact-tab[data-alias=Letter]")
        wait_until(lambda: page.run(shown) == "Letter", 3)
        page.opened()
        assert page.run(BAND) == "" and "Dear" in page.run(INNER + "return inner.document.body.innerText")
        page.press(".artifact-tab[data-alias=Other]")
        wait_until(lambda: page.run(HELD) == "The server does not answer; it is tried again…", 60)
        page.run("window.release()")
        page.opened()
        assert page.run(shown) == "Other" and page.coordinator("Other").editor_open()
        assert "Other file" in page.run(INNER + "return inner.document.body.innerText")


# A clipboard with a file, or with HTML and its words, let go on the Hangul editor.
PASTED = HANDLES["hwpx"] + """const [type, held, html] = arguments;
  const data = new studio.DataTransfer();
  if (html) { data.setData('text/html', html); data.setData('text/plain', 'pasted as plain words'); }
  else data.items.add(new studio.File([Uint8Array.from(atob(held), (one) => one.charCodeAt(0))], 'a', {type}));
  input.focus();
  studio.document.activeElement.dispatchEvent(
    new studio.ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));"""
# The second paragraph, the pictures the document holds, how often Ctrl+Z works, and the words selected.
HELD_IN = HANDLES["hwpx"] + """const chosen = input.getSelection();
  return [deps.wasm.getTextRange(0, 1, 0, 200), JSON.parse(deps.wasm.borrowDocumentHandle().getBinDataList()).length,
    input.history.undoStack.length, chosen && [chosen.start.charOffset, chosen.end.charOffset]]"""
# What the editor said of a picture, once.
ONLY = "여기서는 32MB까지의 PNG, JPEG, GIF 그림만 넣을 수 있습니다. 다른 그림은 한글에서 넣어 주세요."
SAID = HANDLES["hwpx"] + """const found = [...studio.document.querySelectorAll('[role=status]')]
    .filter((one) => one.textContent === arguments[0]);
  found.forEach((one) => one.remove()); return found.length"""


def drawn(kind: str) -> bytes:
    """A small picture of *kind*."""
    from PIL import Image

    if kind == "SVG":
        return (b'<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20">'
                b'<rect width="30" height="20" fill="green"/></svg>')
    out = io.BytesIO()
    Image.new("RGB", (30, 20), (9, 99, 9)).save(out, kind)
    return out.getvalue()


def pictures(page: Page) -> dict[str, bytes]:
    """The pictures the file has and the sample had not, by name."""
    had = entries(hangul_sample())
    return {name: data for name, (_, data) in entries(page.file()).items() if name not in had}


@not_in_safari("its engine makes no clipboard with files for a page's event")
def test_a_picture_goes_into_a_hangul_file_by_what_it_is_and_no_other_stops_a_save(tmp_path: Path) -> None:
    """Catches: a WebP, BMP or SVG taken by the editor and refused by the server with every save after it;
    the words selected or just typed lost with the picture, or a step of Ctrl+Z left that takes back what
    never was; a PNG whose file was called a JPEG refused."""
    with received(tmp_path, letter("hwpx")) as page:
        page.click("hwpx")
        for type, kind in (("image/jpeg", "WEBP"), ("image/webp", "WEBP"), ("image/bmp", "BMP"),
                           ("image/svg+xml", "SVG")):
            page.type("귤")  # and at once, before the studio has laid the page out again
            page.run(HANDLES["hwpx"] + "deps.selectTextRange({section: 0, paragraph: 1, charOffset: 0, length: 5})")
            was = page.run(HELD_IN)
            assert was[3] == [0, 5]
            page.run(PASTED, type, base64.b64encode(drawn(kind)).decode(), "")
            wait_until(lambda: page.run(SAID, ONLY), 10)
            assert page.run(HELD_IN) == was, kind
            page.run(HANDLES["hwpx"] + "input.cursor.clearSelection()")
        wait_until(lambda: page.text().count("귤") == 4 and page.status() == "Saved", 30)
        assert pictures(page) == {} and page.run(BAND) == ""
        words = page.run(HELD_IN)[0]
        page.run(HANDLES["hwpx"] + "input.performUndo()")
        undone = page.run(HELD_IN)[0]
        assert undone.count("귤") < 4 and undone.replace("귤", "") == words.replace("귤", "")

        for type, count in (("image/jpeg", 1), ("image/png", 2)):
            page.run(PASTED, type, base64.b64encode(drawn("PNG")).decode(), "")
            wait_until(lambda: len(pictures(page)) == count and page.status() == "Saved", 30)
        assert {name.rpartition(".")[2] for name in pictures(page)} == {"png"}
        page.run(HANDLES["hwpx"] + "deps.wasm.insertText(0, 1, 0, '햔'); deps.eventBus.emit('document-mutated')")
        page.saved("햔")
        assert page.run(BAND) == "" and page.run(SAID, ONLY) == 0
        with page.reloading():
            agent(page, "hwpx", *OTHER["hwpx"], "새낱말")
        assert len(pictures(page)) == 2


@not_in_safari("its engine makes no clipboard with files for a page's event")
def test_a_picture_dropped_on_a_hangul_file_that_a_save_cannot_write_is_not_put_in(tmp_path: Path) -> None:
    with received(tmp_path, letter("hwpx")) as page:
        page.click("hwpx")
        was = page.run(HELD_IN)
        drop = HANDLES["hwpx"] + """const data = new studio.DataTransfer();
          data.items.add(new studio.File([Uint8Array.from(atob(arguments[0]), (one) => one.charCodeAt(0))], arguments[1]));
          const at = studio.document.querySelector('canvas.document-page-canvas').getBoundingClientRect();
          studio.document.getElementById('scroll-container').dispatchEvent(new studio.DragEvent('drop',
            {dataTransfer: data, clientX: at.left + at.width / 3, clientY: at.top + at.height / 6,
              bubbles: true, cancelable: true}));"""
        agree = HANDLES["hwpx"] + """const button = studio.document.querySelector('.dialog-btn-primary');
          button?.click(); return Boolean(button)"""
        page.run(drop, base64.b64encode(drawn("WEBP")).decode(), "a.webp")
        wait_until(lambda: page.run(agree), 10)
        wait_until(lambda: page.run(SAID, ONLY), 10)
        assert page.run(HELD_IN)[:3] == was[:3]
        page.run(drop, base64.b64encode(drawn("PNG")).decode(), "a.jpg")
        wait_until(lambda: page.run(agree), 10)
        wait_until(lambda: [name.rpartition(".")[2] for name in pictures(page)] == ["png"], 30)
        assert page.run(BAND) == ""


@not_in_safari("its engine makes no clipboard with files for a page's event")
def test_a_picture_pasted_with_words_into_a_hangul_file_is_judged_alike(tmp_path: Path) -> None:
    """Catches: a picture that comes in with HTML or with Hangul's own model of a document; the words of a
    refused paste put in without it, over the words selected."""
    def html(type: str, kind: str) -> str:
        return f'<p>붙인 말</p><p><img src="data:{type};base64,{base64.b64encode(drawn(kind)).decode()}"></p>'

    with received(tmp_path, letter("hwpx")) as page:
        page.click("hwpx")
        page.run(HANDLES["hwpx"] + "deps.selectTextRange({section: 0, paragraph: 1, charOffset: 0, length: 5})")
        was = page.run(HELD_IN)
        for type, kind in (("image/webp", "WEBP"), ("image/png", "SVG")):
            page.run(PASTED, "", "", html(type, kind))
            wait_until(lambda: page.run(SAID, ONLY), 10)
            assert page.run(HELD_IN) == was
        # No sample of the model Hangul copies is at hand: the engine's call is stood in for, its way is not.
        page.run(HANDLES["hwpx"] + """const bytes = Uint8Array.from(atob(arguments[0]), (one) => one.charCodeAt(0));
          deps.wasm.pasteHwpJson = (sec, para, at) => {
            deps.wasm.insertPicture(sec, para, at, '', bytes, 3000, 2000, 30, 20, 'jpg');
            return JSON.stringify({ok: true, paraIdx: para, charOffset: at}); };""",
                 base64.b64encode(drawn("WEBP")).decode())
        page.run(PASTED, "", "", '<p>붙인 말</p><!--[data-hwpjson]{"bo":[]}-->')
        wait_until(lambda: page.run(SAID, ONLY), 10)
        assert page.run(HELD_IN) == was
        page.run(PASTED, "", "", html("image/jpeg", "PNG"))
        page.saved("붙인 말")
        assert [name.rpartition(".")[2] for name in pictures(page)] == ["png"] and page.run(BAND) == ""
