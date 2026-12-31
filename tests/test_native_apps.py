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
from lxml import etree
from pptx.enum.chart import XL_CHART_TYPE
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.actions.action_builder import ActionBuilder
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from html_mcp_web.config import load_config
from html_mcp_web.native import editors
from html_mcp_web.project_server import SharedProjectServer
from html_mcp_web.received.importer import import_file
from html_mcp_web.received.save import splice_package
from tests.chrome import not_in_safari
from tests.html_chrome import Chrome, launch, needs_browser
from tests.native import NODE, needs_editors
from tests.received import hangul_sample, hard_docx, hard_hwpx, word_sample
from tests.received_pptx import deleted_slide, korean_pptx, parts_of, zipped
from tests.test_browser import available_port
from tests.test_native_pptx_host import ACCENTS, chart_deck, chart_of, colored, deck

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

    def __init__(self, browser, url: str, kind: str, file: str | None = None, before: str = ""):
        """*before* is a script run in the page ahead of the opening."""
        self.browser, self.driver, self.kind = browser, browser.driver, kind
        app = "hwp" if kind == "hwpx" else kind
        prefix = editors.manifest()["sha256"][:12]
        self.driver.get(f"{url}/_editors/{prefix}/holder")
        self.driver.execute_script(HOLD, f"{url}/_editors/{prefix}/apps/{app}/index.html",
                                   file or f"{url}/artifacts/sample/native/file", f"sample.{kind}")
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

    def double_click(self, x: int, y: int) -> None:
        """A double click at a point of the window; the driver ends in the editor's frame. Where the
        machine is so busy that the driver's two presses reach the editor as two clicks, half a
        second apart, it is made again."""
        self.enter()
        self.script("""if (!window.presses) addEventListener('pointerdown',
              (event) => presses.push([event.timeStamp, performance.now()]), true);
            window.presses = [];""")
        gap = 1000
        while gap > 400:
            click = ActionBuilder(self.driver)
            click.pointer_action.move_to_location(x, y).double_click()
            click.perform()
            first, second = self.script("return presses.slice(-2)")
            gap = max(second[0] - first[0], second[1] - first[1])
            time.sleep(0.7 if gap > 400 else 0)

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


def opened(tmp_path, kind: str, before: str = "", sample: bytes | None = None):
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    sample = sample or {"hwpx": hangul_sample, "docx": word_sample}[kind]()
    import_file(tmp_path, config_path, sample, f"sample.{kind}", port=port, native=True)
    shared = SharedProjectServer(load_config(config_path))
    shared.ensure()
    try:
        browser = launch()
        try:
            browser.driver.set_window_size(1300, 1000)
            yield Held(browser, f"http://127.0.0.1:{port}", kind, before=before)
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
        driver.switch_to.default_content()
        held.double_click(*held.script("""const words = [...document.getElementById('editor-frame').contentDocument.querySelectorAll('.layout-run-text')];
            const box = words.find((word) => word.textContent.includes('budget')).getBoundingClientRect();
            return [Math.round(box.right - 20), Math.round(box.top + box.height / 2)];"""))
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
    seen = len(held.said("selection"))
    driver.switch_to.frame("editor-frame")
    if held.kind == "hwpx":
        driver.switch_to.frame(driver.find_element(By.TAG_NAME, "iframe"))
    ActionChains(driver).send_keys(Keys.ARROW_RIGHT).perform()
    driver.switch_to.default_content()
    held.until(lambda: len(held.said("selection")) > seen)
    assert held.said("selection")[seen:] == [NOTHING]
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


# A point of the window from one of the first page, and where the cells of a table stand.
SPOTS = STUDIO + """const pages = input.virtualScroll, content = studio.document.getElementById('scroll-content');
    const box = content.getBoundingClientRect(), zoom = input.viewportManager.getZoom();
    const spot = (x, y) => [box.left + pages.getPageLeftResolved(0, content.clientWidth) + x * zoom, box.top + pages.getPageOffset(0) + y * zoom];
    """
BOXES = SPOTS + """const cells = deps.wasm.getTableCellBboxes(...arguments[0], 0);
    return cells.map(({ x, y, w, h }) => ({ at: spot(x, y), w, h }));"""


@pytest.fixture
def roomy(tmp_path):
    """The Hangul sample with cells larger than their words, whose lines can move both ways."""
    with zipfile.ZipFile(io.BytesIO(hangul_sample())) as made:
        parts = {name: made.read(name) for name in made.namelist()}
    name = "Contents/section0.xml"
    parts[name] = parts[name].replace(b'<hp:cellSz width="1000" height="1000"/>', b'<hp:cellSz width="12000" height="4500"/>')
    yield from opened(tmp_path, "hwpx", sample=zipped(parts))


@needs_editors
@needs_browser
def test_a_click_beside_a_line_or_on_a_picture_changes_nothing(roomy):
    """The studio takes a table's line from 4 px beside it and put it where the mouse was let go: a
    click there resized the row. A picture followed the mouse from its first pixel."""
    held = roomy
    controls = held.script(SPOTS + """const found = [];
        for (let page = 0; page < 1; page += 1) found.push(...deps.wasm.getPageControlLayout(page).controls);
        return found.map((one) => ({ ...one, at: spot(one.x, one.y) }));""")
    table = next(one for one in controls if one["type"] == "table")
    picture = next(one for one in controls if one["type"] == "image")
    of = [table["secIdx"], table["paraIdx"], table["controlIdx"]]
    cells = lambda: held.script(BOXES, of)  # noqa: E731
    before, pixels = cells(), held.script(SPOTS + "return zoom")

    def press(x: float, y: float, dx: int = 0, dy: int = 0) -> None:
        mouse = lambda kind, x, y, held_down: held.driver.execute_cdp_cmd("Input.dispatchMouseEvent", {  # noqa: E731
            "type": kind, "x": x, "y": y, "button": "left", "buttons": held_down, "clickCount": 1})
        mouse("mouseMoved", x, y, 0)
        mouse("mousePressed", x, y, 1)
        if dx or dy:
            mouse("mouseMoved", x + dx / 2, y + dy / 2, 1)
            time.sleep(0.1)
            mouse("mouseMoved", x + dx, y + dy, 1)
            time.sleep(0.1)
        mouse("mouseReleased", x + dx, y + dy, 0)
        time.sleep(0.3)

    left, top = before[0]["at"]
    middle, foot, side = left + before[0]["w"] * pixels / 2, top + before[0]["h"] * pixels, left + before[0]["w"] * pixels
    press(middle, top + 8)  # into the table: its lines are taken from there on
    for x, y, dx, dy in [(middle, foot - 3, 0, 0), (middle, foot + 2, 0, 0), (middle, foot - 3, 0, 2),
                         (side - 3, top + 8, 0, 0), (side + 2, top + 8, 2, 0)]:
        press(x, y, dx, dy)
        assert cells() == before, (x, y, dx, dy)
    centre = [picture["at"][0] + picture["w"] * pixels / 2, picture["at"][1] + picture["h"] * pixels / 2]
    press(*centre)
    press(*centre, 2, 0)
    time.sleep(1)
    assert not held.said("dirty")

    # A drag still does its work, and the line goes as far as the mouse, wherever it was taken.
    press(middle, top + 8)
    press(middle, foot - 3, 0, 12)
    held.wait("dirty")
    assert abs(cells()[0]["h"] - before[0]["h"] - 12 / pixels) < 0.5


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
def test_the_word_editor_decodes_its_fonts_beside_the_page(held):
    """Catches: a font decoded from bytes on the page's own thread; one that is not there once it was waited for."""
    held.driver.set_script_timeout(30)
    states = held.driver.execute_async_script("""const done = arguments[0], inner = document.getElementById('editor-frame').contentWindow;
        (async () => {
          const file = inner.performance.getEntriesByType('resource').map((one) => one.name).find((name) => /\\.(ttf|otf)$/.test(name));
          const bytes = await (await fetch(file)).arrayBuffer();
          const good = new inner.FontFace('good', bytes, { weight: '700' }), bad = new inner.FontFace('bad', new ArrayBuffer(64), {});
          const before = good.status;
          await good.load();
          return [before, good.status, good.weight, await bad.load().then(() => 'loaded', () => 'refused')];
        })().then(done, (error) => done(String(error)));""")
    assert states == ["unloaded", "loaded", "700", "refused"]
    # The document's own were all decoded before it was laid out.
    faces = held.script("return [...document.getElementById('editor-frame').contentDocument.fonts].map((face) => face.status)")
    assert faces and set(faces) == {"loaded"}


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


# ---------------------------------------------------------------- PowerPoint
# The text a slide shows, as drawn in the editor's middle, and the notes under it.
SLIDE = "document.getElementById('editor-frame').contentDocument.querySelector('.pptx-surface__slide')"
NOTES = ".pptx-notes__text"


class HeldDeck(Held):
    """PowerPoint's editor in a frame, with a deck open in it."""

    def shown(self) -> str:
        return self.script(f"return {SLIDE}.textContent")

    def turn_to(self, number: int, words: str) -> None:
        """Slide *number*, by a click in the list of slides; *words* are on it."""
        self.enter()
        item = self.driver.find_element(By.CSS_SELECTOR, f".pptx-rail__item[data-index='{number - 1}']")
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'})", item)
        item.click()
        self.driver.switch_to.default_content()
        self.until(lambda: words in self.shown())

    def write_after(self, words: str) -> None:
        """The caret behind *words* of the slide, by a double click and End; the driver ends in the frame."""
        x, y = self.script(f"""const piece = [...{SLIDE}.querySelectorAll('text, tspan')]
              .filter((one) => one.textContent.includes(arguments[0])).at(-1).getBoundingClientRect();
            return [Math.round(piece.left + piece.width / 2), Math.round(piece.top + piece.height / 2)];""", words)
        self.double_click(x, y)
        time.sleep(0.3)
        ActionChains(self.driver).send_keys(Keys.END).perform()

    def type_in_title(self, words: str) -> None:
        self.write_after("지역혁신")
        ActionChains(self.driver).send_keys(words).perform()
        self.driver.switch_to.default_content()

    def saved(self) -> dict[str, bytes]:
        return parts_of(self.flush().encode("latin-1"))


@pytest.fixture
def open_deck(tmp_path):
    """Opens a deck in PowerPoint's editor: open_deck(data) -> HeldDeck."""
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    opened = []

    def start(data: bytes, browser=launch) -> HeldDeck:
        import_file(tmp_path, config_path, data, "sample.pptx", port=port, native=True)
        shared = SharedProjectServer(load_config(config_path))
        opened.append(shared.stop)
        shared.ensure()
        started = browser()
        opened.append(started.quit)
        started.driver.set_window_size(1400, 1000)
        return HeldDeck(started, f"http://127.0.0.1:{port}", "pptx", f"data:;base64,{base64.b64encode(data).decode()}")

    yield start
    for end in reversed(opened):
        end()


@needs_editors
@needs_browser
def test_a_deck_loads_and_stays_clean(open_deck):
    held = open_deck(korean_pptx())
    time.sleep(3)
    assert not held.said("dirty") and not held.said("selection")
    assert "지역혁신 연구사업 보고" in held.shown()
    assert held.flush() == held.baseline
    time.sleep(1)
    assert not held.said("dirty") and not held.said("failed")


@needs_editors
@needs_browser
def test_korean_typed_in_a_title_a_cell_and_the_notes_is_saved(open_deck):
    held = open_deck(korean_pptx())
    held.type_in_title(" 초안")
    held.wait("dirty")
    held.turn_to(4, "예산 표")
    held.write_after("재료비")
    ActionChains(held.driver).send_keys(" 등").perform()
    held.driver.switch_to.default_content()
    held.turn_to(2, "추진 계획")
    parts = held.saved()
    assert "지역혁신 연구사업 보고 초안" in parts["ppt/slides/slide1.xml"].decode()
    assert "재료비 등" in parts["ppt/slides/slide4.xml"].decode()

    # The notes are the editor's own draft until the box is left: it says so, and a save holds them, with
    # a syllable still being composed, and gives the caret back.
    said = len(held.said("dirty"))
    held.enter()
    held.driver.find_element(By.CSS_SELECTOR, NOTES).click()
    ActionChains(held.driver).key_down(Keys.CONTROL).send_keys(Keys.END).key_up(Keys.CONTROL).send_keys(" 그리고 질문을").perform()
    held.driver.switch_to.default_content()
    held.wait("dirty", said + 1)
    held.driver.execute_cdp_cmd("Input.imeSetComposition", {"text": " 받", "selectionStart": 2, "selectionEnd": 2})
    saved = held.flush().encode("latin-1")
    notes = "ppt/notesSlides/notesSlide1.xml"
    assert "예산 표를 먼저 설명한다 그리고 질문을 받" in "".join(etree.fromstring(parts_of(saved)[notes]).itertext())
    # The received file takes these three, and nothing else of the editor's.
    spliced = parts_of(splice_package(korean_pptx(), held.baseline.encode("latin-1"), saved, mode="editor").data)
    before = parts_of(korean_pptx())
    assert {name for name in spliced if spliced[name] != before.get(name)} == {"ppt/slides/slide1.xml", "ppt/slides/slide4.xml", notes}
    assert "질문을 받" in "".join(etree.fromstring(spliced[notes]).itertext())
    assert held.script("return document.getElementById('editor-frame').contentDocument.activeElement.className") == NOTES[1:]
    held.enter()
    ActionChains(held.driver).send_keys("는다").perform()
    held.driver.switch_to.default_content()
    held.until(lambda: "질문을 받는다" in held.script(
        f"return document.getElementById('editor-frame').contentDocument.querySelector('{NOTES}').textContent"))


@needs_editors
@needs_browser
@pytest.mark.parametrize("typed", [False, True], ids=["untyped", "typed"])
@pytest.mark.parametrize("held_by", [None, "_rels/.rels", "ppt/_rels/presentation.xml.rels"])
def test_the_powerpoint_editor_keeps_a_part_it_does_not_know(open_deck, typed, held_by):
    name = "customXml/html-mcp.xml"
    held = open_deck(with_part(korean_pptx(), name, typed, held_by))
    held.type_in_title(" 초안")
    held.wait("dirty")
    for output in (held.baseline.encode("latin-1"), held.flush().encode("latin-1")):
        with zipfile.ZipFile(io.BytesIO(output)) as saved:
            assert saved.namelist().count(name) == 1 and saved.read(name) == PART


@needs_editors
@needs_browser
def test_a_second_load_shows_the_second_file(open_deck):
    held = open_deck(korean_pptx())
    second = deck("둘째 발표", "끝")
    held.script("tell({ type: 'load', revision: 2, name: 'second.pptx', bytes: new Uint8Array(arguments[0]) })", list(second))
    assert held.wait("loaded", 2)["revision"] == 2
    held.until(lambda: "둘째 발표" in held.shown())
    assert "지역혁신" not in held.shown()
    saved = held.flush()
    assert saved == held.said("loaded")[1]["baseline"] != held.baseline
    assert "둘째 발표" in parts_of(saved.encode("latin-1"))["ppt/slides/slide1.xml"].decode()
    assert not held.said("dirty")


@needs_editors
@needs_browser
def test_a_chart_shows_its_bars(open_deck):
    held = open_deck(chart_deck(XL_CHART_TYPE.COLUMN_CLUSTERED))
    held.until(lambda: "1분기" in held.shown())
    drawn = etree.fromstring(held.script(f"return new XMLSerializer().serializeToString({SLIDE})"))
    assert sum(len(colored(chart_of(drawn), color)) for color in ACCENTS[:2]) == 8
    assert "chart" not in held.shown().lower()


@needs_editors
@needs_browser
def test_undo_returns_the_baseline_bytes(open_deck):
    held = open_deck(korean_pptx())
    held.type_in_title(" 초안")
    held.wait("dirty")
    assert held.flush() != held.baseline
    held.enter()
    undo = held.driver.find_element(By.CSS_SELECTOR, "button[aria-label^='실행 취소']")
    for _ in range(20):
        if undo.get_attribute("aria-disabled") == "true" or not undo.is_enabled():
            break
        ActionChains(held.driver).key_down(Keys.CONTROL).send_keys("z").key_up(Keys.CONTROL).perform()
        time.sleep(0.2)
    else:
        raise AssertionError("the undo never ended")
    held.driver.switch_to.default_content()
    assert held.flush() == held.baseline


class Listening(Chrome):
    """A Chrome that keeps every request its pages make."""

    def start(self, options, environment):
        options.set_capability("goog:loggingPrefs", {"browser": "ALL", "performance": "ALL"})
        return super().start(options, environment)


@needs_editors
@needs_browser
@not_in_safari("its driver tells no requests")
def test_nothing_leaves_the_server(open_deck):
    held = open_deck(korean_pptx(), Listening)
    held.type_in_title(" new words 초안")
    held.wait("dirty")
    held.flush()
    for number, words in ((2, "추진 계획"), (6, "분기별 매출"), (10, "소개 영상")):
        held.turn_to(number, words)
    time.sleep(1)
    told = [json.loads(entry["message"])["message"] for entry in held.driver.get_log("performance")]
    asked = [one["params"]["request"]["url"] for one in told if one["method"] == "Network.requestWillBeSent"]
    server = held.script("return location.origin")
    assert len([url for url in asked if "/apps/" in url]) > 3
    assert not [url for url in asked if not url.startswith((f"{server}/", "data:", f"blob:{server}/"))]


@needs_editors
@needs_browser
def test_a_decks_words_are_told_found_and_marked(open_deck):
    held = open_deck(korean_pptx())
    held.turn_to(2, "추진 계획")
    held.write_after("예산")
    ActionChains(held.driver).key_down(Keys.SHIFT).send_keys(Keys.ARROW_LEFT * 5).key_up(Keys.SHIFT).perform()
    held.driver.switch_to.default_content()
    held.until(lambda: held.said("selection")[-1:] == [{**NOTHING, "quote": "예산 검토", "block": "s2.sh1.p2"}])
    # A box chosen by Escape is told as its words, under its own ref; and words in the notes.
    held.enter()
    ActionChains(held.driver).send_keys(Keys.ESCAPE).perform()
    held.driver.switch_to.default_content()
    held.until(lambda: held.said("selection")[-1]["block"] == "s2.sh1")
    assert held.said("selection")[-1]["quote"] == "지역혁신 연구사업 추진 계획을 검토한다\n자세한 내용은 사업 안내 참고\n둘째 줄\n예산 검토"
    held.enter()
    held.driver.find_element(By.CSS_SELECTOR, NOTES).click()
    # All of them: by script, since the keys for it are not the same on a Mac.
    held.driver.execute_script("getSelection().selectAllChildren(document.querySelector(arguments[0]))", NOTES)
    held.driver.switch_to.default_content()
    held.until(lambda: held.said("selection")[-1]["block"] == "s2.n")
    assert held.said("selection")[-1]["quote"] == "발표자 메모: 예산 표를 먼저 설명한다"

    # Words asked for are shown on their slide, and are not the owner's.
    told = len(held.said("selection"))
    held.tell("find", quote="재료비", prefix="", suffix="", block="s4.sh1")
    held.until(lambda: "예산 표" in held.shown())
    held.tell("find", quote="안쪽 묶음의 글", prefix="", suffix="", block=None)
    held.until(lambda: "묶음 도형" in held.shown())
    held.tell("find", quote="nowhere to be found", prefix="", suffix="", block="s6.sh0.p0")
    held.until(lambda: "분기별 매출" in held.shown())
    held.tell("find", quote="둘째 메모", prefix="", suffix="", block=None)
    held.until(lambda: held.script(f"return document.getElementById('editor-frame').contentDocument.querySelector('{NOTES}').textContent") == "둘째 메모")
    held.tell("view", block="s4", offset=0)
    held.until(lambda: "예산 표" in held.shown())
    marked = """const w = document.getElementById('editor-frame').contentWindow;
        return [...w.document.querySelectorAll('.pptx-rail__item, .pptx-surface__slide [data-node-id]')]
          .filter((one) => w.getComputedStyle(one).outlineColor === 'rgb(255, 196, 0)').length"""
    held.tell("highlight", blocks=["s4.sh1.r1.c1", "s2.n", "s4.sh0.p0", "s99.sh1", "b3"])
    held.until(lambda: held.script(marked) == 4)
    held.until(lambda: held.script(marked) == 0)
    time.sleep(1)
    assert [one["quote"] for one in held.said("selection")[told:]] in ([], [""])
    assert held.flush() == held.baseline
    assert not held.said("dirty") and not held.said("failed")


@needs_editors
@needs_browser
def test_the_reader_of_a_deck_is_put_back_where_they_were(open_deck):
    held = open_deck(korean_pptx())
    held.turn_to(4, "예산 표")
    held.write_after("장비비")
    held.driver.switch_to.default_content()
    held.flush()
    was = held.said("viewing")[-1]
    assert was["block"] == "s4.sh0.p0" and {**was["caret"], "block": "s4.sh1.r3.c0", "text": "장비비", "offset": 3} == was["caret"]
    # An agent has taken slide 2 away meanwhile: what was slide 4 is slide 3 now.
    fewer = zipped(deleted_slide(parts_of(korean_pptx()), "ppt/slides/slide2.xml"))
    held.script("tell({ type: 'load', revision: 2, name: 'sample.pptx', bytes: new Uint8Array(arguments[0]) })", list(fewer))
    held.tell("view", **{key: value for key, value in was.items() if key != "type"})
    held.wait("loaded", 2)
    held.until(lambda: "예산 표" in held.shown())
    assert not held.said("dirty") and not held.said("failed")
    held.flush()
    now = held.said("viewing")[-1]
    assert now["block"] == "s3.sh0.p0" and {**now["caret"], "block": "s3.sh1.r3.c0", "text": "장비비", "offset": 3} == now["caret"]


@needs_editors
@needs_browser
def test_a_deck_out_of_sight_is_saved_with_its_notes(open_deck):
    """A page behind another draws no frame, and the owner's last words may be in the notes."""
    held = open_deck(korean_pptx())
    held.turn_to(2, "추진 계획")
    held.enter()
    held.driver.find_element(By.CSS_SELECTOR, NOTES).click()
    ActionChains(held.driver).send_keys("끝 메모").perform()
    held.driver.switch_to.default_content()
    held.browser.out_of_sight(True)
    held.until(lambda: held.script("return document.hidden"))
    assert [name for name, data in held.saved().items() if name.startswith("ppt/notesSlides/") and "끝 메모".encode() in data]


@needs_editors
@needs_browser
def test_a_slide_without_notes_has_no_box_to_type_them_in(open_deck):
    """The editor drops the first notes of a deck without a notes master once their box is left, and
    the server refuses a save that gives a slide its first ones."""
    held = open_deck(korean_pptx())
    shown = lambda: held.script(f"return document.getElementById('editor-frame').contentDocument.querySelector('{NOTES}').checkVisibility()")
    assert not shown()
    held.turn_to(2, "추진 계획")
    held.until(shown)
    held.turn_to(3, "자동 맞춤")
    held.until(lambda: not shown())


@needs_editors
@needs_browser
def test_nothing_opens_saves_or_prints_a_deck(open_deck, tmp_path):
    held = open_deck(korean_pptx())
    held.script(ASKED)
    other = tmp_path / "other.pptx"
    other.write_bytes(deck("다른 발표"))
    held.drop(other, 700, 400)
    held.drop(other, 60, 12)
    held.write_after("지역혁신")
    for keys in ((Keys.CONTROL, "o"), (Keys.CONTROL, "s"), (Keys.CONTROL, "p"), (Keys.META, "p")):
        ActionChains(held.driver).key_down(keys[0]).send_keys(keys[1]).key_up(keys[0]).perform()
        time.sleep(0.3)
    buttons = [one.get_attribute("aria-label") or one.text for one in held.driver.find_elements(By.CSS_SELECTOR, "button, [role=menuitem]")]
    inputs = [one.get_attribute("accept") for one in held.driver.find_elements(By.CSS_SELECTOR, "input[type=file]")]
    held.driver.switch_to.default_content()
    assert buttons and not [one for one in buttons if one.startswith(("열기", "저장", "다운로드", "인쇄", "내보내기", "파일"))]
    assert not [one for one in inputs if "ppt" in one or "presentation" in one]
    assert held.script("return asked") == []
    assert held.flush() == held.baseline and not held.said("dirty") and not held.said("failed")


@needs_editors
@needs_browser
def test_what_a_save_cannot_write_is_not_offered(open_deck):
    """The server refuses a save with a new chart, a hidden slide or SmartArt's words changed, and each
    save after it until that is undone."""
    held = open_deck(korean_pptx())
    held.enter()
    assert held.driver.find_element(By.CSS_SELECTOR, "button[aria-label='차트']").get_attribute("aria-disabled") == "true"
    ActionChains(held.driver).context_click(held.driver.find_element(By.CSS_SELECTOR, ".pptx-rail__item[data-index='1']")).perform()
    time.sleep(0.5)
    rows = {one.text.split("\n")[0]: one.get_attribute("aria-disabled") == "true" for one in held.driver.find_elements(By.CSS_SELECTOR, "[role=menuitem], [role=menuitemcheckbox]")}
    assert rows["슬라이드 숨기기"] and rows["레이아웃"] and not rows["슬라이드 복제"], rows
    ActionChains(held.driver).send_keys(Keys.ESCAPE).perform()
    held.driver.switch_to.default_content()
    held.turn_to(8, "추진 절차")
    held.write_after("심사")
    ActionChains(held.driver).send_keys("새 글").perform()
    held.driver.switch_to.default_content()
    time.sleep(1)
    assert "새 글" not in held.shown() and not held.said("dirty")
    assert held.flush() == held.baseline


@needs_editors
@needs_browser
def test_a_copied_chart_is_undone_and_a_copied_picture_kept(open_deck):
    """The server writes no second chart or SmartArt drawing into the file: a copy of one would end the
    saves too, so it is undone. A copied picture it writes."""
    held = open_deck(korean_pptx())
    for slide, title, copied in ((6, "분기별 매출", False), (8, "추진 절차", False), (7, "현장 사진", True)):
        held.turn_to(slide, title)
        held.enter()
        frame = held.driver.find_element(By.CSS_SELECTOR, ".pptx-surface__slide :is([data-kind=chart], [data-kind=frame], [data-kind=picture])")
        ActionChains(held.driver).move_to_element(frame).click().perform()
        for key in "dcv":
            ActionChains(held.driver).key_down(Keys.CONTROL).send_keys(key).key_up(Keys.CONTROL).perform()
            time.sleep(0.5)
        held.driver.switch_to.default_content()
        kept = held.flush() == held.baseline
        assert kept != copied, title
