"""The editors' pages: their protocol code (editors/apps/protocol.js) and their words
(editors/host/words.mjs), run in Node without the bundle; and the pages themselves as the bundle has
them, held in a frame by a page that speaks the protocol to them, in a browser."""
import base64
import io
import json
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.actions.action_builder import ActionBuilder
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from html_mcp_web.config import load_config
from html_mcp_web.native import editors
from html_mcp_web.project_server import SharedProjectServer
from html_mcp_web.received.importer import import_file
from tests.html_chrome import launch, needs_browser
from tests.native import NODE, needs_editors
from tests.received import hangul_sample, hard_docx, hard_hwpx, word_sample
from tests.test_browser import available_port

EDITORS = Path(__file__).resolve().parent.parent / "editors"
PROTOCOL = EDITORS / "apps" / "protocol.js"

# The page is a parent window that records what it is sent; the editor's version moves when the
# script says the owner typed.
SCRIPT = """
const sent = [];
globalThis.window = { location: { origin: 'http://127.0.0.1' },
  parent: { postMessage: (message) => sent.push(message.type) } };
const { saveFrom } = await import('./protocol.mjs');
let version = 4;
const typeDuringExport = %s;
const base = await saveFrom(async () => {
  await new Promise((resolve) => setTimeout(resolve, 10));
  if (typeDuringExport) version += 1; // a keystroke lands while the editor exports
  return new Uint8Array([1, 2, 3]);
}, async () => version, 7);
console.log(JSON.stringify({ sent, base, version }));
"""


@pytest.mark.skipif(NODE is None, reason="Node 20.16 or later required")
@pytest.mark.parametrize("typed", [True, False], ids=["typed-during-export", "quiet"])
def test_a_keystroke_during_a_save_is_marked_dirty_after_it(tmp_path, typed):
    shutil.copyfile(PROTOCOL, tmp_path / "protocol.mjs")
    (tmp_path / "check.mjs").write_text(SCRIPT % ("true" if typed else "false"), encoding="utf-8")
    done = subprocess.run([NODE, "check.mjs"], cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    # The save is clean up to the version read before the export, so the editor's next look at
    # its version (the Hangul page's watch, or this dirty) still sees the keystroke as unsaved.
    assert answer["base"] == 4
    assert answer["sent"] == (["save", "dirty"] if typed else ["save"])


def in_words(expression: str):
    """*expression* over the exports of words.mjs (place, quoted, shown), run in Node."""
    script = f"import * as words from {json.dumps((EDITORS / 'host' / 'words.mjs').as_uri())};" \
             f"const {{ place, quoted, shown }} = words; console.log(JSON.stringify({expression}))"
    done = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


CELLS = ("[{ref:'b0',text:'Costs'},{ref:'t1.r0.c0.p0',text:'Paper'},{ref:'t1.r0.c1.p0',text:'100'},"
         "{ref:'t1.r1.c0.p0',text:'Ink'},{ref:'t1.r1.c1.p0',text:'100'},{ref:'b2',text:'Total 100 won'}]")


@pytest.mark.skipif(NODE is None, reason="Node 20.16 or later required")
def test_a_quote_carries_what_tells_it_from_the_same_words_elsewhere():
    at = "{number: %d, offset: %d}"
    # The words around it, in its own paragraph alone: a page shows other things between paragraphs.
    assert in_words(f"quoted({CELLS}, {at % (5, 6)}, {at % (5, 9)})") == {
        "quote": "100", "prefix": "Total ", "suffix": " won", "block": "b2"}
    # A cell has none; its words stand in the table twice, so its neighbours tell which it is.
    second = in_words(f"quoted({CELLS}, {at % (4, 0)}, {at % (4, 3)})")
    assert second == {"quote": "100", "prefix": "Costs\nPaper\n100\nInk\n", "suffix": "\nTotal 100 won", "block": "t1.r1.c1.p0"}
    # Words there once need no neighbours, and several paragraphs are parted by line ends.
    assert in_words(f"quoted({CELLS}, {at % (0, 0)}, {at % (1, 5)})") == {
        "quote": "Costs\nPaper", "prefix": "", "suffix": "", "block": "b0"}
    # The context ends at an object whose words are not known, and never splits a character in two.
    seal = "[{ref:'b0',text:'one \ufffc two three'},{ref:'b1',text:'\\u{1f600}'.repeat(40) + 'x'}]"
    assert in_words(f"quoted({seal}, {at % (0, 10)}, {at % (0, 15)})")["prefix"] == " two "
    assert in_words(f"quoted({seal}, {at % (1, 80)}, {at % (1, 81)})")["prefix"] == "\U0001f600" * 32
    # Each quote is found where it was taken.
    found = in_words(f"place({CELLS}, {json.dumps(second['quote'])}, {json.dumps(second['prefix'])}, {json.dumps(second['suffix'])})")
    assert found == {"start": {"number": 4, "offset": 0}, "end": {"number": 4, "offset": 3}}


@pytest.mark.skipif(NODE is None, reason="Node 20.16 or later required")
def test_a_quote_is_found_only_in_the_block_named():
    where = "{start: null, ...place(%s, '100', '', '', %s)}.start"
    assert in_words(where % (CELLS, "null"))["number"] == 2
    assert in_words(where % (CELLS, "'t1.r1.c1.p0'"))["number"] == 4
    assert in_words(where % (CELLS, "'t1'"))["number"] == 2 and in_words(where % (CELLS, "'b2'"))["number"] == 5
    assert in_words(where % (CELLS, "'b0'")) is None


# The page that holds an editor: a blank page of the same server, with the editor in a frame and what
# it is sent kept in `said`, the bytes among it as latin-1 text.
HOLD = """
window.said = [];
const text = (bytes) => Array.from(bytes, (byte) => String.fromCharCode(byte)).join('');
addEventListener('message', ({ data }) => {
  const kept = { ...data };
  for (const key of ['bytes', 'baseline']) if (kept[key]) kept[key] = text(kept[key]);
  said.push(kept);
});
const frame = document.createElement('iframe');
frame.id = 'editor-frame';
frame.style.cssText = 'position:fixed;inset:0;border:0;width:100%;height:100%';
frame.src = arguments[0];
document.body.replaceChildren(frame);
window.tell = (message) => frame.contentWindow.postMessage(message, location.origin);
window.load = async (revision) => tell({ type: 'load', revision, name: arguments[2],
  bytes: new Uint8Array(await (await fetch(arguments[1])).arrayBuffer()) });
"""
STUDIO = "const studio = document.getElementById('editor-frame').contentDocument.querySelector('iframe').contentWindow;" \
         "const deps = studio.rhwpStudio.plugins.deps; const input = deps.getInputHandler();"
# The Word editor's own instance, which its scroll container's React tree holds.
REACT = """const view = document.getElementById('editor-frame').contentDocument.querySelector('.docx-editor__scroll-container');
    let node = view[Object.keys(view).find((key) => key.startsWith('__reactFiber'))], editor = null;
    for (; node && !editor; node = node.return) {
      const ref = node.ref ?? node.memoizedProps?.ref;
      if (typeof ref?.current?.load === 'function') editor = ref.current;
    }
"""
SCROLLED = {"hwpx": STUDIO + "return input.container.scrollTop",
            "docx": "return document.getElementById('editor-frame').contentDocument.querySelector('.docx-editor__scroll-container').scrollTop"}
MARKS = {"hwpx": "return document.getElementById('editor-frame').contentDocument.querySelector('iframe').contentDocument"
                 ".querySelectorAll('.html-mcp-marks > div').length",
         "docx": "const w = document.getElementById('editor-frame').contentWindow; return [...w.document.querySelectorAll('*')]"
                 ".filter((one) => w.getComputedStyle(one).backgroundColor.startsWith('rgba(255, 196, 0')).length"}


class Held:
    """An editor's page in a frame, with the sample of its format open in it."""

    def __init__(self, browser, url: str, kind: str, before: str = ""):
        """*before* is a script run in the page ahead of the opening."""
        self.driver, self.kind = browser.driver, kind
        app = "hwp" if kind == "hwpx" else "docx"
        prefix = editors.manifest()["sha256"][:12]
        self.driver.get(f"{url}/_editors/{prefix}/holder")
        self.driver.execute_script(HOLD, f"{url}/_editors/{prefix}/apps/{app}/index.html",
                                   f"{url}/artifacts/sample/native/file", f"sample.{kind}")
        self.wait("ready")
        self.driver.execute_script(before + "load(1)")
        self.baseline = self.wait("loaded")["baseline"]

    def said(self, kind: str | None = None) -> list[dict]:
        said = self.driver.execute_script("return said")
        return [message for message in said if kind is None or message["type"] == kind]

    def wait(self, kind: str, count: int = 1, seconds: float = 30) -> dict:
        deadline = time.monotonic() + seconds
        while len(self.said(kind)) < count:
            assert time.monotonic() < deadline, f"no {kind}: {[message['type'] for message in self.said()]}"
            failed = self.said("failed")
            assert kind == "failed" or not failed, failed
            time.sleep(0.1)
        return self.said(kind)[count - 1]

    def tell(self, kind: str, **fields) -> None:
        self.driver.execute_script("tell(arguments[0])", {"type": kind, **fields})

    def script(self, code: str, *arguments):
        return self.driver.execute_script(code, *arguments)

    def flush(self) -> str:
        before = len(self.said("save"))
        self.tell("flush")
        return self.wait("save", before + 1)["bytes"]

    def until(self, what, seconds: float = 15) -> None:
        """Wait until *what()* holds."""
        deadline = time.monotonic() + seconds
        while not what():
            assert time.monotonic() < deadline, self.said()
            time.sleep(0.1)

    def chosen(self) -> str:
        """The words selected in the editor now, as the editor itself has them."""
        if self.kind == "docx":
            return self.script("return document.getElementById('editor-frame').contentWindow.getSelection().toString()")
        return self.script(STUDIO + """
            const chosen = input.getSelection();
            if (!chosen) return '';
            const { start, end } = chosen;
            return start.cellIndex === undefined ? deps.wasm.getTextRange(start.sectionIndex, start.paragraphIndex, start.charOffset, end.charOffset - start.charOffset)
              : deps.wasm.getTextInCell(start.sectionIndex, start.parentParaIndex, start.controlIndex, start.cellIndex, start.cellParaIndex, start.charOffset, end.charOffset - start.charOffset);""")

    def enter(self) -> None:
        """The driver into the frame the editor itself runs in."""
        self.driver.switch_to.default_content()
        self.driver.switch_to.frame("editor-frame")
        if self.kind == "hwpx":
            self.driver.switch_to.frame(self.driver.find_element(By.TAG_NAME, "iframe"))

    def place_of_text(self) -> list[int]:
        """A point of the window in the words of block b2."""
        if self.kind == "docx":
            return self.script("""const lines = [...document.getElementById('editor-frame').contentDocument.querySelectorAll('.docx-line')];
                const box = lines.find((line) => line.textContent.includes('budget')).getBoundingClientRect();
                return [Math.round(box.left + box.width / 2), Math.round(box.top + box.height / 2)];""")
        return self.script(STUDIO + """const rect = deps.wasm.getCursorRect(0, 2, 12), pages = input.virtualScroll;
            const content = studio.document.getElementById('scroll-content'), box = content.getBoundingClientRect();
            return [Math.round(box.left + pages.getPageLeftResolved(0, content.clientWidth) + rect.x + 2),
              Math.round(box.top + pages.getPageOffset(0) + rect.y + rect.height / 2)];""")

    def type_in_text(self) -> None:
        """The keyboard to the text, by a click in block b2; the driver ends in the editor's frame."""
        self.driver.switch_to.default_content()
        x, y = self.place_of_text()
        self.enter()
        click = ActionBuilder(self.driver)
        click.pointer_action.move_to_location(x, y).click()
        click.perform()
        time.sleep(0.5)

    def drop(self, path: Path, x: int, y: int) -> None:
        """A file dragged from the desktop and let go at a point of the window."""
        data = {"items": [], "files": [str(path)], "dragOperationsMask": 1}
        for step in ("dragEnter", "dragOver", "drop"):
            self.driver.execute_cdp_cmd("Input.dispatchDragEvent", {"type": step, "x": x, "y": y, "data": data})
        time.sleep(0.5)

    def undoable(self) -> bool:
        if self.kind == "hwpx":
            return self.script(STUDIO + "return input.canUndo()")
        return self.script("return !document.getElementById('editor-frame').contentDocument"
                           ".querySelector('button[aria-label^=Undo]').disabled")


#: Every font of the Word editor comes this much later than asked for, as on a slow machine.
LATE_FONTS = """const inner = document.getElementById('editor-frame').contentWindow, fetched = inner.fetch;
    window.fonts = [];
    inner.fetch = async (...asked) => {
      const font = /\\.(ttf|otf|woff2?)$/.test(String(asked[0]?.url ?? asked[0]));
      if (font) await new Promise((resolve) => setTimeout(resolve, 1500));
      const answer = await fetched.apply(inner, asked);
      if (font) window.fonts.push(performance.now());
      return answer;
    };
    """


@pytest.fixture(params=["hwpx", "docx"])
def held(tmp_path, request):
    yield from opened(tmp_path, request.param)


def opened(tmp_path, kind: str, before: str = ""):
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    sample = {"hwpx": hangul_sample, "docx": word_sample}[kind]()
    import_file(tmp_path, config_path, sample, f"sample.{kind}", port=port, native=True)
    shared = SharedProjectServer(load_config(config_path))
    shared.ensure()
    try:
        browser = launch()
        try:
            browser.driver.set_window_size(1300, 1000)
            yield Held(browser, f"http://127.0.0.1:{port}", kind, before)
        finally:
            browser.quit()
    finally:
        shared.stop()


NOTHING = {"type": "selection", "quote": "", "prefix": "", "suffix": "", "block": None, "exact": True}


@needs_editors
@needs_browser
def test_the_words_the_owner_selects_are_told_with_their_block(held):
    driver = held.driver
    driver.switch_to.frame("editor-frame")
    if held.kind == "docx":
        def chosen() -> bool:
            word = driver.find_element(By.XPATH, "//*[contains(@class, 'layout-run-text')][contains(., 'budget')]")
            try:
                ActionChains(driver).move_to_element_with_offset(word, word.size["width"] / 2 - 20, 0).double_click().perform()
            except StaleElementReferenceException:  # the page was drawn once more meanwhile
                return False
            return True
        held.until(chosen)
        told = {"quote": "budget", "prefix": "A centred paragraph about the ", "suffix": ".", "block": "b2"}
    else:
        driver.switch_to.default_content()
        x, y = held.script(STUDIO + """const rect = deps.wasm.getCursorRect(0, 2, 12), pages = input.virtualScroll;
            const content = studio.document.getElementById('scroll-content'), box = content.getBoundingClientRect();
            return [box.left + pages.getPageLeftResolved(0, content.clientWidth) + rect.x + 2,
              box.top + pages.getPageOffset(0) + rect.y + rect.height / 2];""")
        driver.switch_to.frame("editor-frame")
        driver.switch_to.frame(driver.find_element(By.TAG_NAME, "iframe"))
        click = ActionBuilder(driver)
        click.pointer_action.move_to_location(int(x), int(y)).click()
        click.perform()
        time.sleep(0.5)
        ActionChains(driver).key_down(Keys.SHIFT).send_keys(Keys.ARROW_LEFT * 5).key_up(Keys.SHIFT).perform()
        told = {"quote": "예산 검토", "prefix": "둘째 문단: ", "suffix": "", "block": "b2"}
    driver.switch_to.default_content()
    held.until(lambda: held.said("selection")[-1:] == [{**NOTHING, **told}])
    # What the page asks to be found and is not there takes nothing from the owner's words.
    seen = len(held.said("selection"))
    held.tell("find", quote="nowhere to be found", prefix="", suffix="", block="b1")
    time.sleep(1)
    assert len(held.said("selection")) == seen

    # And when it goes away, once.
    driver.switch_to.frame("editor-frame")
    if held.kind == "hwpx":
        driver.switch_to.frame(driver.find_element(By.TAG_NAME, "iframe"))
    ActionChains(driver).send_keys(Keys.ARROW_RIGHT).perform()
    driver.switch_to.default_content()
    held.until(lambda: held.said("selection")[-1] == NOTHING)
    assert held.said("selection").count(NOTHING) == 1
    assert not held.said("dirty")


# What the studio's own cursor can hold and a test cannot reach by the keyboard in a few keys: a script
# that sets it, and what the page is told.
CELL = "parentParaIndex: 5, controlIndex: 0, cellParaIndex: 0"
HANGUL_SELECTIONS = {
    "a word of a cell": (f"""const at = (charOffset) => ({{ sectionIndex: 0, paragraphIndex: 5, {CELL}, cellIndex: 6, charOffset }});
        input.cursor.moveTo(at(0)); input.cursor.setAnchor(); input.cursor.moveTo(at(1));""",
                         {"quote": "서", "suffix": "울", "block": "t5.r2.c1.p0"}),
    "two paragraphs": ("""input.cursor.selectRange({ sectionIndex: 0, paragraphIndex: 1, charOffset: 21 },
        { sectionIndex: 0, paragraphIndex: 2, charOffset: 2 });""", {"block": "b1", "suffix": " 문단: 예산 검토"}),
    "the header": ("""input.cursor.enterHeaderFooterMode(true, 0, 0, 0); input.cursor.setHfAnchor();
        input.cursor.setHfCursorPosition(0, 3);""", {"quote": "머리말", "suffix": " 글", "block": "h0.p0"}),
    "a footnote": ("""input.cursor.enterFootnoteMode(0, 7, 0, 0, 0); input.cursor.setFnAnchor();
        input.cursor.setFnCursorPosition(0, 5);""", {"quote": "각주가 있는 문단", "block": "b7", "exact": False}),
}


@needs_editors
@needs_browser
@pytest.mark.parametrize("held", ["hwpx"], indirect=True)
def test_the_studios_own_kinds_of_selection_are_told(held):
    """Words in a cell and in a header are had exactly; where the studio's selection is not in the
    text read_document shows (a footnote), the paragraph's text is told and `exact` is false."""
    for name, (code, told) in HANGUL_SELECTIONS.items():
        seen = len(held.said("selection"))
        held.script(STUDIO + code)
        time.sleep(0.8)
        said = held.said("selection")[seen:]
        assert said, name
        assert {key: said[-1][key] for key in told} == told, (name, said)
        assert said[-1]["exact"] is told.get("exact", True), name
        held.script(STUDIO + "input.cursor.exitHeaderFooterMode(); input.cursor.exitFootnoteMode(); input.cursor.clearSelection();")
        time.sleep(0.8)
        assert held.said("selection")[-1] == NOTHING, name
    assert not held.said("dirty")


FINDS = {"hwpx": [({"quote": "문단", "prefix": "각주가 있는 ", "suffix": ""}, "문단", "b7"),
                  ({"quote": "문단", "prefix": "", "suffix": "", "block": "b8"}, "문단", "b8"),
                  ({"quote": "서울", "prefix": "", "suffix": "", "block": "t5.r2.c1.p0"}, "서울", "t5.r2.c1.p0")],
         "docx": [({"quote": "numbered item", "prefix": "Second ", "suffix": ""}, "numbered item", "b4"),
                  ({"quote": "numbered  item", "prefix": "", "suffix": "", "block": "b3"}, "numbered item", "b3"),
                  ({"quote": "F", "prefix": "", "suffix": "", "block": "t11"}, "F", "t11.r2.c1.p0")]}
BLOCKS = {"hwpx": ["b1", "t5", "h0.p0", "f0.p0"], "docx": ["b1", "t11", "h0.p0", "f0.p0"]}


@needs_editors
@needs_browser
def test_finding_viewing_and_marking_leave_the_document_as_it_was(held):
    for fields, words, _ in FINDS[held.kind]:
        held.tell("find", **{"block": None, **fields})
        held.until(lambda: held.chosen() == words)
    # The page asked for these: they are not told as the owner's selection.
    assert not held.said("selection")
    header = {"hwpx": "머리말", "docx": "Letterhead"}[held.kind]
    held.tell("find", quote=header, prefix="", suffix="", block="h0.p0")
    held.until(lambda: held.script(MARKS[held.kind]) >= 1)
    held.tell("find", quote="nowhere to be found", prefix="", suffix="", block=BLOCKS[held.kind][0])
    held.tell("view", block="b7", offset=2)
    held.tell("view", block="b999", offset=0)
    held.tell("highlight", blocks=[*BLOCKS[held.kind], "b999"])
    held.until(lambda: held.script(MARKS[held.kind]) >= 4)
    held.until(lambda: held.script(MARKS[held.kind]) == 0)
    assert held.flush() == held.baseline
    time.sleep(1)
    assert not held.said("dirty") and not held.said("failed") and not held.undoable()


@needs_editors
@needs_browser
def test_an_edit_is_told_and_a_plain_save_is_not_one(held):
    assert held.flush() == held.baseline and held.flush() == held.baseline
    time.sleep(1.5)
    assert not held.said("dirty")
    held.tell("find", quote={"hwpx": "예산", "docx": "budget"}[held.kind], prefix="", suffix="", block="b2")
    held.until(lambda: held.chosen())
    held.driver.switch_to.frame("editor-frame")
    if held.kind == "hwpx":
        held.driver.switch_to.frame(held.driver.find_element(By.TAG_NAME, "iframe"))
    else:  # finding words does not take the keyboard in the Word editor
        held.type_in_text()
    ActionChains(held.driver).send_keys("X").perform()
    held.driver.switch_to.default_content()
    held.wait("dirty")
    assert held.flush() != held.baseline
    assert held.undoable()


@needs_editors
@needs_browser
@pytest.mark.parametrize("held", ["hwpx"], indirect=True)
def test_an_edit_the_studio_calls_only_a_change_is_told(held):
    """Moving a picture, a table's borders and several dialogs announce their edit with
    `document-changed` alone, as a redraw does: the first must be saved, the second is no edit."""
    held.script(STUDIO + "deps.eventBus.emit('document-changed')")
    time.sleep(1.5)
    assert not held.said("dirty")
    held.script(STUDIO + "deps.wasm.insertText(0, 2, 0, 'X'); deps.eventBus.emit('document-changed')")
    held.wait("dirty")


# Everything a page can use to ask for a file or give one, kept in `asked` instead of done.
ASKED = """
window.asked = [];
const inner = document.getElementById('editor-frame').contentWindow;
for (const win of [inner, ...Array.from({ length: inner.frames.length }, (_, at) => inner.frames[at])]) {
  win.HTMLInputElement.prototype.click = function click() { asked.push(`input ${this.type} ${this.accept}`); };
  win.HTMLAnchorElement.prototype.click = function click() { asked.push(`link ${this.download}`); };
  win.addEventListener('keydown', (event) => { // what the browser would do itself, told once every listener has had the key
    if ((event.ctrlKey || event.metaKey) && event.code.startsWith('Key')) setTimeout(() => {
      if (!event.defaultPrevented) asked.push(`the browser's ${event.code}`);
    });
  }, true);
  for (const name of ['showOpenFilePicker', 'showSaveFilePicker', 'open', 'print', 'alert']) win[name] = () => { asked.push(name); };
}
"""
# The menus as the owner reads them: each menu of the bar opened by a click, and its rows.
MENUS = {"hwpx": ("#menu-bar .menu-title", ".menu-item.open .md-item, .menu-item.active .md-item"),
         "docx": ("[role=menubar] > * > [role=menuitem]", "[role=menu] [role^=menuitem]")}
PICTURE = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


@needs_editors
@needs_browser
def test_no_menu_or_key_opens_saves_or_prints_a_document(held):
    held.script(ASKED)
    titles, rows = MENUS[held.kind]
    held.enter()
    read = {}
    for title in held.driver.find_elements(By.CSS_SELECTOR, titles):
        title.click()
        time.sleep(0.4)
        read[title.text] = [row.text for row in held.driver.find_elements(By.CSS_SELECTOR, rows) if row.is_displayed()]
        ActionChains(held.driver).send_keys(Keys.ESCAPE).perform()
        time.sleep(0.2)
    file = read[{"hwpx": "파일", "docx": "File"}[held.kind]]
    assert file and "Help" not in read, read
    words = {"hwpx": ("새로 만들기", "새 문서", "열기", "저장", "다른 이름", "최근", "비교", "내보내기", "인쇄"), "docx": ("New", "Open", "Save", "Recent", "Report", "Export", "Print")}[held.kind]
    if held.kind == "docx":  # rows of packages this bundle does not have, greyed for good
        assert not [row for inside in read.values() for row in inside if "pro" in row.split() or "not available" in row], read
        assert "Paragraph…" in read["Format"] and "Show bookmarks" in read["Review"], read
    assert not [row for name, inside in read.items() for row in inside if row.startswith(words)], read
    held.type_in_text()
    pressed = [(Keys.CONTROL, "o"), (Keys.CONTROL, "s"), (Keys.CONTROL, Keys.SHIFT, "s"), (Keys.CONTROL, "p"), (Keys.META, "p")]
    if held.kind == "hwpx":  # New; in the Word editor it is a letter to type
        pressed.append((Keys.ALT, "n"))
    for keys in pressed:
        chain = ActionChains(held.driver)
        for key in keys[:-1]:
            chain.key_down(key)
        chain.send_keys(keys[-1])
        for key in keys[:-1]:
            chain.key_up(key)
        chain.perform()
        time.sleep(0.3)
    if held.kind == "hwpx":  # its command palette
        ActionChains(held.driver).key_down(Keys.CONTROL).send_keys("/").key_up(Keys.CONTROL).perform()
        time.sleep(0.5)
        listed = held.driver.find_element(By.CSS_SELECTOR, ".cp-overlay").text
        assert "편집 용지" in listed, listed
        assert not [row for row in listed.splitlines() if row.startswith(("새 문서", "열기", "저장", "문서 비교", "다른 이름", "인쇄", "PDF", "HTML"))], listed
        ActionChains(held.driver).send_keys(Keys.ESCAPE).perform()
    held.driver.switch_to.default_content()
    assert held.script("return asked") == []
    assert held.flush() == held.baseline and not held.said("dirty")


@needs_editors
@needs_browser
def test_a_document_dropped_or_pasted_is_not_opened_and_a_picture_is_put_in(held, tmp_path):
    held.script(ASKED)
    other = tmp_path / f"other.{held.kind}"
    other.write_bytes({"hwpx": hard_hwpx, "docx": hard_docx}[held.kind]())
    picture = tmp_path / "dot.png"
    picture.write_bytes(PICTURE)
    text = held.place_of_text()
    held.drop(other, *text)
    held.drop(other, 60, 12)  # and beside the text, on the menus
    held.script("""const inner = document.getElementById('editor-frame').contentWindow;
        const win = inner.frames.length ? inner.frames[0] : inner;
        const data = new win.DataTransfer();
        data.items.add(new win.File([new Uint8Array(arguments[0])], arguments[1]));
        const at = win.document.activeElement ?? win.document.body;
        at.dispatchEvent(new win.ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));""",
                list(other.read_bytes()), other.name)
    # The input the editors open a file through: gone from the studio, and idle in the Word editor.
    held.enter()
    inputs = [one for one in held.driver.find_elements(By.CSS_SELECTOR, "input[type=file]")
              if "docx" in one.get_attribute("accept") or "hwp" in one.get_attribute("accept")]
    assert len(inputs) == {"hwpx": 0, "docx": 1}[held.kind]
    for one in inputs:
        one.send_keys(str(other))
    held.driver.switch_to.default_content()
    time.sleep(3)
    assert held.flush() == held.baseline
    assert not held.said("dirty") and not held.said("failed")

    held.drop(picture, *text)
    if held.kind == "hwpx":  # the studio asks first
        held.enter()
        held.until(lambda: held.driver.find_elements(By.CSS_SELECTOR, ".modal-overlay .dialog-btn-primary"))
        held.driver.find_element(By.CSS_SELECTOR, ".modal-overlay .dialog-btn-primary").click()
        held.driver.switch_to.default_content()
    held.wait("dirty")
    assert len(held.flush()) > len(held.baseline)


@needs_editors
@needs_browser
def test_a_document_the_page_did_not_send_is_never_saved(held):
    """The second line of defence: whatever opened it, the editor answers `flush` with an error."""
    other = list({"hwpx": hard_hwpx, "docx": hard_docx}[held.kind]())
    if held.kind == "hwpx":
        ways = [(STUDIO + "deps.loadDocument(new Uint8Array(arguments[0]), 'other.hwpx')", other),
                (STUDIO + "deps.loadDocument(new Uint8Array(arguments[0]), 'sample.hwpx')", list(held.baseline.encode("latin-1"))),
                (STUDIO + "deps.createBlankDocument()", None)]
    else:
        load = REACT + "editor.getEditor().load(new view.ownerDocument.defaultView.Uint8Array(arguments[0]))"
        ways = [(load, other), (load, list(held.baseline.encode("latin-1"))), (load, [])]  # no bytes: a blank one
    for revision, (way, data) in enumerate(ways, 2):
        held.script(way, data)
        time.sleep(2)
        held.tell("flush")
        held.until(lambda: [said for said in held.said("failed") if "another document" in said["message"]])
        held.tell("flush")
        time.sleep(1)
        assert not held.said("save")
        # The page's own load puts it right.
        held.script("said.length = 0; load(arguments[0])", revision)
        assert held.wait("loaded")["revision"] == revision
        assert held.flush() == held.wait("loaded")["baseline"]
        held.script("said.length = 0")


PART = b'<open xmlns="urn:html-mcp">0123456789abcdef</open>'


def with_part(data: bytes, name: str, typed: bool, held_by: str | None) -> bytes:
    """*data*, a .docx, with a part no Word knows: *typed* in [Content_Types].xml, and named by a
    relationship in the part *held_by*."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            inside = source.read(item)
            if typed and item.filename == "[Content_Types].xml":
                inside = inside.replace(b"</Types>", f'<Override PartName="/{name}" ContentType="application/xml"/></Types>'.encode())
            if item.filename == held_by:
                inside = inside.replace(b"</Relationships>", f'<Relationship Id="rIdOpen" Type="urn:html-mcp:open" Target="/{name}"/></Relationships>'.encode())
            target.writestr(item, inside)
        target.writestr(name, PART)
    return out.getvalue()


@needs_editors
@needs_browser
@pytest.mark.parametrize("held", ["docx"], indirect=True)
def test_the_word_editor_keeps_a_part_it_does_not_know(held):
    """The server marks the file it gives the editor with such a part, and takes no output without it."""
    forms = [("customXml/html-mcp.xml", False, None), ("customXml/html-mcp.xml", True, None),
             ("customXml/html-mcp.xml", True, "_rels/.rels"), ("customXml/html-mcp.xml", True, "word/_rels/document.xml.rels")]
    for form in forms:
        held.script("said.length = 0; tell({ type: 'load', revision: 1, name: 'sample.docx', bytes: new Uint8Array(arguments[0]) })",
                    list(with_part(word_sample(), *form)))
        outputs = [held.wait("loaded")["baseline"]]
        held.type_in_text()
        ActionChains(held.driver).send_keys("X").perform()
        held.driver.switch_to.default_content()
        held.wait("dirty")
        outputs.append(held.flush())
        assert outputs[0] != outputs[1]
        for output in outputs:
            with zipfile.ZipFile(io.BytesIO(output.encode("latin-1"))) as saved:
                assert saved.namelist().count(form[0]) == 1, (form, saved.namelist())
                assert saved.read(form[0]) == PART, form


@needs_editors
@needs_browser
@pytest.mark.parametrize("held", ["docx"], indirect=True)
def test_the_word_editor_shows_the_files_name(held):
    held.enter()
    assert held.driver.find_elements(By.XPATH, "//*[normalize-space(text())='sample.docx']")
    assert not held.driver.find_elements(By.XPATH, "//*[normalize-space(text())='Untitled']")
    assert not held.driver.find_elements(By.CSS_SELECTOR, "input[aria-label*='ocument name']")


@needs_editors
@needs_browser
def test_the_reader_is_put_back_where_they_were(held):
    held.driver.set_window_size(1300, 460)
    block, words = {"hwpx": ("b7", "문단"), "docx": (None, "Closing")}[held.kind]
    held.tell("find", quote=words, prefix="", suffix="", block=block)
    held.until(lambda: held.chosen() == words)
    held.until(lambda: held.script(SCROLLED[held.kind]) > 0)

    def looked() -> tuple:
        held.flush()
        return held.script(SCROLLED[held.kind]), (held.said("viewing") or [None])[-1]

    # The words are scrolled to over a few frames, and a font that comes late moves the lines once more:
    # on a slow machine either may still be to come. No place is told until a page is drawn.
    held.until(lambda: held.script("return document.fonts.status") == "loaded")
    seen = None
    while seen != (seen := looked()) or seen[1] is None:
        time.sleep(.5)
    before, was = seen
    assert was["block"] and was["text"] and was["caret"]["block"], was

    held.script("said.length = 0; load(2)")
    held.wait("loaded")
    held.until(lambda: held.script(SCROLLED[held.kind]) == 0)
    held.tell("view", **{key: value for key, value in was.items() if key != "type"})
    if held.kind == "hwpx":
        held.until(lambda: abs(held.script(SCROLLED[held.kind]) - before) <= 2)
    else:  # a font that comes late moves the lines, and the scroll with them: the line is what is held
        held.until(lambda: held.script(SCROLLED[held.kind]) > 0)
    time.sleep(1.5)  # and there it stays, with nothing said to have changed
    if held.kind == "hwpx":
        assert abs(held.script(SCROLLED[held.kind]) - before) <= 2
    assert not held.said("dirty") and not held.said("failed") and not held.undoable()
    assert not held.said("selection")
    seen = len(held.said("viewing"))
    assert held.flush() == held.wait("loaded")["baseline"]
    # Each save is preceded by the place the reader is at.
    assert [message["type"] for message in held.said()][-2:] == ["viewing", "save"]
    now = held.said("viewing")[seen]
    assert now["caret"] == was["caret"] and now["block"] == was["block"], (now, was)
    assert abs(now["top"] - was["top"]) <= 2, (now["top"], was["top"], held.script(SCROLLED[held.kind]), before)


@needs_editors
@needs_browser
@pytest.mark.parametrize("held", ["docx"], indirect=True)
def test_lines_that_move_after_the_reader_was_put_back_are_followed(held):
    """Catches: a page drawn, or a font come, some frames after the scroll, the reader left elsewhere;
    a reader who scrolls on pulled back."""
    held.driver.set_window_size(1300, 460)
    held.tell("find", quote="Closing", prefix="", suffix="", block=None)
    held.until(lambda: held.chosen() == "Closing")
    held.flush()
    was = held.said("viewing")[-1]
    held.script("said.length = 0; load(2)")
    held.wait("loaded")
    push = """const inner = document.getElementById('editor-frame').contentWindow, above = inner.document.createElement('div'); above.style.cssText = 'flex:none;height:90px'; above.className = 'pushed';
      const scroller = inner.document.querySelector('.docx-editor__scroll-container');
      scroller.style.overflowAnchor = 'none';"""
    held.script(push + """tell(arguments[0]);
      let frames = 0;
      const later = () => { if (++frames < 12) inner.requestAnimationFrame(later); else scroller.prepend(above); };
      inner.requestAnimationFrame(later);""", {"type": "view", **{key: value for key, value in was.items() if key != "type"}})
    held.until(lambda: held.script("return document.getElementById('editor-frame').contentDocument.querySelector('.pushed') !== null"))
    time.sleep(1)
    held.flush()
    now = held.said("viewing")[-1]
    assert (now["block"], now["offset"]) == (was["block"], was["offset"]) and abs(now["top"] - was["top"]) <= 2, (now, was)

    # The reader's own scroll ends it.
    held.tell("view", **{key: value for key, value in was.items() if key != "type"})
    held.script(push + """setTimeout(() => {
        scroller.dispatchEvent(new inner.WheelEvent('wheel', { deltaY: -60, bubbles: true }));
        scroller.scrollTop -= 60;
        window.there = scroller.scrollTop; }, 100)""")
    time.sleep(1)
    assert held.script(SCROLLED["docx"]) == held.script("return there")


@pytest.fixture
def held_with_late_fonts(tmp_path):
    yield from opened(tmp_path, "docx", LATE_FONTS)


@needs_editors
@needs_browser
def test_the_reader_stays_where_they_were_when_the_fonts_come_late(held_with_late_fonts):
    """Catches: the place let go while the text stands in stand-in fonts, and the lines then moved
    from under the reader by the fonts themselves."""
    held = held_with_late_fonts
    held.driver.set_window_size(1300, 460)
    line = """const inner = document.getElementById('editor-frame').contentWindow;
      const lines = [...inner.document.querySelectorAll('.docx-line')];
      const line = lines.find((one) => one.textContent.includes('Closing')).getBoundingClientRect();
      return [line.top - inner.document.querySelector('.docx-editor__scroll-container').getBoundingClientRect().top,
        line.top - lines[0].getBoundingClientRect().top];"""
    held.tell("view", block="b13", offset=0, text="Closing paragraph of the letter.", top=40)
    held.until(lambda: abs(held.script(line)[0] - 40) <= 2)
    below = held.script(line)[1]
    held.until(lambda: abs(held.script(line)[1] - below) > 5, 30)  # laid out anew: the lines above it grew
    held.until(lambda: held.script("return performance.now() - window.fonts.at(-1)") > 2500, 30)
    assert abs(held.script(line)[0] - 40) <= 2


@needs_editors
@needs_browser
def test_a_place_is_known_by_its_words_when_the_blocks_moved(held):
    """An agent's edit above it gives a block another ref: the caret follows its paragraph's text,
    and is not put anywhere when that text is gone."""

    def caret(words: str, block: str | None = None) -> dict:
        """The caret the editor tells of after *words* were found."""
        held.tell("find", quote=words, prefix="", suffix="", block=block)
        held.until(lambda: held.chosen() == words)
        held.flush()
        return held.said("viewing")[-1]["caret"]

    def back(**fields) -> bool:
        """What the editor answers when it is asked for the caret *fields*."""
        seen = len(held.said("viewed"))
        held.tell("view", block="b1", text=fields["text"], top=40, caret=fields)
        return held.wait("viewed", seen + 1)["caret"]

    texts = {"hwpx": ("b2", "둘째 문단: 예산 검토"), "docx": ("b4", "Second numbered item")}[held.kind]
    was = caret(texts[1])
    assert (was["block"], was["text"]) == texts
    caret("서울" if held.kind == "hwpx" else "budget")
    # Two paragraphs more stood above it then.
    moved = {**was, "block": "b1", "offset": 3, "before": {"count": was["before"]["count"] + 2, "hash": 1}}
    assert back(**moved) is True
    held.flush()
    assert held.said("viewing")[-1]["caret"] == {**was, "offset": 3}
    assert back(**{**moved, "text": "gone", "offset": 1}) is False
    held.flush()
    assert held.said("viewing")[-1]["caret"]["block"] == texts[0]
    # In a cell too, and what is typed next stands there.
    cell = {"hwpx": ("t5.r2.c1.p0", "서울"), "docx": ("t11.r2.c1.p0", "F")}[held.kind]
    was = caret(cell[1], cell[0])
    assert was["block"] == cell[0]
    caret(texts[1])
    held.script("said.splice(0)")
    assert back(**{**was, "offset": 1}) is True
    time.sleep(1)
    assert not held.said("dirty") and not held.said("selection")
    held.script(STUDIO + "input.focus()" if held.kind == "hwpx" else REACT + "editor.focus()")
    held.enter()
    ActionChains(held.driver).send_keys("X").perform()
    held.driver.switch_to.default_content()
    held.wait("dirty")
    held.flush()
    assert held.said("viewing")[-1]["caret"] == {**was, "text": cell[1][:1] + "X" + cell[1][1:], "offset": 2}


@pytest.mark.skipif(NODE is None, reason="Node 20.16 or later required")
def test_a_paragraph_is_never_taken_for_another_of_the_same_text():
    """Catches: the caret of an empty cell put into the one beside it, whose place it has after the
    agent took a row out above, and what is typed next written there."""
    script = """
      const { sure, told } = await import(process.argv[1]);
      const lines = (...texts) => texts.map((text) => ({ text }));
      const was = lines("Title", "", "", "Total", "", "End");
      const find = (now, number) => sure(now, { text: was[number].text, ...told(was, number) });
      console.log(JSON.stringify([
        find(was, 2), find(lines("Other title", "", "", "Total", "", "End"), 2), find(lines("Title", "", "", "Sum", "", "End"), 2),
        find(lines("New", "Title", "", "", "Total", "", "End"), 2), find(lines("Title", "", "Total", "", "End"), 2),
        find(lines("Other", "", "", "Sum", "", "End"), 2), find(lines("Other", "", "Total", "The end"), 3),
        find(lines("Other", "", "Sum"), 3)]));"""
    told = subprocess.run([NODE, "--input-type=module", "-e", script, (EDITORS / "host/words.mjs").as_uri()],
                          capture_output=True, encoding="utf-8", timeout=60)
    # Where the paragraphs on neither side are as they were, only a text that stands once is known.
    assert told.returncode == 0 and json.loads(told.stdout) == [2, 2, 2, 3, 1, -1, 2, -1], told
