"""The page around ONLYOFFICE's editors (static/office) in a frame, as the review page holds it: the same
contract as the present editors' (test_native_apps.py), whose tests run here too where they fit both."""
from __future__ import annotations

import asyncio
import io
import re
import time
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from selenium.webdriver import ActionChains  # noqa: E402
from selenium.webdriver.common.actions.action_builder import ActionBuilder  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402
from selenium.webdriver.common.keys import Keys  # noqa: E402

import tests.test_native_apps as present  # noqa: E402
from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.native.host import HostRunner  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.project_server import SharedProjectServer  # noqa: E402
from tests.html_chrome import launch, needs_browser  # noqa: E402
from tests.native import BUNDLE, NODE, OFFICE, needs_office  # noqa: E402
from tests.received import hard_docx, review_docx, word_docx, word_sample  # noqa: E402
from tests.received_pptx import deleted_slide, korean_pptx, parts_of, zipped  # noqa: E402
from tests.test_browser import available_port  # noqa: E402
from tests.test_native_review_browser import with_settings  # noqa: E402
from tests.test_native_apps import (  # noqa: E402,F401
    NOTHING, Held, test_an_edit_is_told_and_a_plain_save_is_not_one,
    test_finding_viewing_and_marking_leave_the_document_as_it_was)

REPO = Path(__file__).resolve().parents[1]
pytestmark = [needs_office, needs_browser]
#: The editor's window (win), its interface (api) and its document (logic).
INNER = """const seek = (w) => w.document.getElementById('editor_sdk') ? w
      : [...w.document.querySelectorAll('iframe')].map((one) => seek(one.contentWindow)).find(Boolean);
    const win = seek(document.getElementById('editor-frame').contentWindow);
    const api = win.editor || win.Asc.editor, logic = api.WordControl.m_oLogicDocument;"""


class HeldOffice(Held):
    """ONLYOFFICE in a frame of the page's own, with a file open in it."""

    def __init__(self, browser, url: str, kind: str, file: str | None = None):
        self.browser, self.driver, self.kind = browser, browser.driver, kind
        self.driver.get(f"{url}/_editors/{OFFICE}/holder")
        self.driver.execute_script(present.HOLD, f"{url}/_editors/{OFFICE}/apps/{kind}/",
                                   file or f"{url}/artifacts/sample/native/file", f"sample.{kind}")
        self.wait("ready", seconds=60)
        self.driver.execute_script("load(1)")
        self.wait("loaded", seconds=60)
        self.baseline = self.wait("baseline", seconds=60)["baseline"]

    def inner(self, code: str, *arguments):
        return self.script(INNER + code, *arguments)

    def chosen(self) -> str:
        return (self.inner("return logic.GetSelectedText(false)") or "").strip()

    def undoable(self) -> bool:
        return self.inner("return win.AscCommon.History.Can_Undo()")

    def enter(self) -> None:
        self.driver.switch_to.default_content()
        frame = "editor-frame"
        while True:
            self.driver.switch_to.frame(frame)
            inside = [one for one in self.driver.find_elements(By.TAG_NAME, "iframe") if one.is_displayed()]
            if self.driver.find_elements(By.ID, "editor_sdk") or not inside:
                return
            frame = inside[0]

    def place_of_text(self) -> list[int]:
        """A point of the window in the words of block b2: the caret's, once they are found."""
        words = self.chosen()
        if not words:
            self.tell("find", quote="budget", prefix="", suffix="", block="b2")
            self.until(self.chosen)
        return self.inner("""const { End } = logic.GetSelectionBounds();
            const at = logic.DrawingDocument.ConvertCoordsToCursorWR(End.X, End.Y + End.H / 2, End.Page);
            const box = win.document.getElementById('editor_sdk').getBoundingClientRect();
            return [Math.round(box.left + at.X - 8), Math.round(box.top + at.Y)];""")

    def inner_focus(self) -> None:
        """The keyboard to the document, the driver being in the editor's frame."""
        self.driver.execute_script("window.top.document.getElementById('editor-frame').focus(); document.getElementById('area_id').focus()")

    def saved(self) -> dict[str, bytes]:
        with zipfile.ZipFile(io.BytesIO(self.flush().encode("latin-1"))) as archive:
            return {name: archive.read(name) for name in archive.namelist()}


@pytest.fixture
def opened(tmp_path):
    """Opens a file in ONLYOFFICE: opened(data, kind) -> HeldOffice."""
    ends = []

    def start(data: bytes, kind: str) -> HeldOffice:
        port, config_path = available_port(), tmp_path / ".html-mcp-web.yaml"
        import_file(tmp_path, config_path, data, f"sample.{kind}", port=port, native=True)
        shared = SharedProjectServer(load_config(config_path))
        ends.append(shared.stop)
        shared.ensure()
        browser = launch()
        ends.append(browser.quit)
        browser.driver.set_window_size(1300, 1000)
        return HeldOffice(browser, f"http://127.0.0.1:{port}", kind)

    yield start
    for end in reversed(ends):
        end()


@pytest.fixture
def held(opened, monkeypatch) -> HeldOffice:
    monkeypatch.setitem(present.MARKS, "docx", INNER + "return win.document.querySelectorAll('.html-mcp-marks > div').length")
    monkeypatch.setitem(present.SCROLLED, "docx", INNER + "return api.WordControl.m_dScrollY")
    return opened(word_sample(), "docx")


def test_the_pages_copies_are_the_editors_own() -> None:
    for name, own in (("protocol.js", "apps/protocol.js"), ("selection.js", "apps/selection.js"), ("words.js", "host/words.mjs")):
        assert (REPO / "html_mcp_web/static/office" / name).read_bytes() == (REPO / "editors" / own).read_bytes(), name


def test_the_words_the_owner_selects_are_told_with_their_block(held) -> None:
    x, y = held.place_of_text()
    held.tell("find", quote="Quarterly", prefix="", suffix="", block=None)
    held.until(lambda: held.chosen() == "Quarterly")
    time.sleep(1)
    assert not held.said("selection")  # the page asked for it
    held.enter()
    click = ActionBuilder(held.driver)
    click.pointer_action.move_to_location(x, y).double_click()
    click.perform()
    held.driver.switch_to.default_content()
    told = {"quote": "budget", "prefix": "A centred paragraph about the ", "suffix": ".", "block": "b2"}
    held.until(lambda: held.said("selection")[-1:] == [{**NOTHING, **told}])
    seen = len(held.said("selection"))
    held.tell("find", quote="nowhere to be found", prefix="", suffix="", block="b1")
    time.sleep(1)
    assert len(held.said("selection")) == seen
    held.enter()
    ActionChains(held.driver).send_keys(Keys.ARROW_RIGHT).perform()
    held.driver.switch_to.default_content()
    held.until(lambda: held.said("selection")[-1] == NOTHING)
    assert held.said("selection").count(NOTHING) == 1 and not held.said("dirty")


NESTED = ("<w:p><w:r><w:t>first</w:t></w:r></w:p>{table}<w:sdt><w:sdtPr/><w:sdtContent><w:p><w:r><w:t>held</w:t></w:r></w:p>"
          "{table}</w:sdtContent></w:sdt><w:p><w:r><w:t>one</w:t><w:tab/><w:t>two</w:t><w:br/><w:t>three</w:t></w:r></w:p>")
CELL = "<w:tc><w:tcPr><w:tcW w:w='2000' w:type='dxa'/></w:tcPr>{}<w:p><w:r><w:t>{}</w:t></w:r></w:p></w:tc>"
TABLE = "<w:tbl><w:tblPr/><w:tblGrid><w:gridCol w:w='2000'/><w:gridCol w:w='2000'/></w:tblGrid><w:tr>{}{}</w:tr></w:tbl>"
FILES = {"word": ("docx", word_sample), "changes": ("docx", review_docx), "deck": ("pptx", korean_pptx),
         "nested": ("docx", lambda: word_docx(NESTED.format(table=TABLE.format(
             CELL.format("", "a"), CELL.format(TABLE.format(CELL.format("", "in"), CELL.format("", "side")), "after")))))}


@pytest.mark.parametrize("name", FILES)
def test_the_blocks_are_numbered_as_the_agents_host_numbers_them(opened, tmp_path, name: str) -> None:
    kind, sample = FILES[name]
    path = tmp_path / f"asked.{kind}"
    path.write_bytes(sample())
    read = asyncio.run(HostRunner(NODE, BUNDLE).read(path, kind, None, None))["text"]
    host = [match.groups() for match in re.finditer(r"^(\S+) ¶ ?(?:\[[^\]]*\])? ?(.*)$", read, re.M)]
    held = opened(sample(), kind)
    own = held.driver.execute_async_script(INNER + """const done = arguments[arguments.length - 1];
        const page = document.getElementById('editor-frame').contentWindow;
        const load = new page.Function('name', 'return import(new URL(name, location.href).href)');
        Promise.all([load(`../${arguments[0]}.js`), load('../text.js')]).then(([{ paragraphsOf }, { textOf }]) => done(
          Array.from(paragraphsOf(logic), (one) => (Array.isArray(one) ? [one[0], textOf(one[1]).text] : [one.ref, one.text]))));""", kind)
    assert [ref for ref, _ in own] == [ref for ref, _ in host]
    plain = lambda text: re.sub(r"\\[trv]|\s", "", text)  # noqa: E731
    differ = [(ref, text, theirs) for (ref, text), (_, theirs) in zip(own, host)
              if not re.search(r"[{*¶]", theirs) and plain(text) != plain(theirs)]
    assert differ == []


def fields(message: dict) -> dict:
    return {key: value for key, value in message.items() if key != "type"}


def test_the_reader_is_put_back_where_they_were(held) -> None:
    held.driver.set_window_size(1300, 460)
    held.tell("find", quote="Closing", prefix="", suffix="", block=None)
    held.until(lambda: held.chosen() == "Closing")
    time.sleep(1.5)
    held.flush()
    was = held.said("viewing")[-1]
    assert was["caret"]["block"] == "b13" and was["block"] and was["text"], was

    held.script("said.length = 0; load(2)")
    held.wait("baseline")
    held.tell("view", **fields(was))
    assert held.wait("viewed")["caret"] is True
    time.sleep(1.5)
    assert held.flush() == held.wait("baseline")["baseline"]
    # Each save is preceded by the place the reader is at.
    assert [message["type"] for message in held.said()][-2:] == ["viewing", "save"]
    now = held.said("viewing")[-1]
    assert now["caret"] == was["caret"] and now["block"] == was["block"], (now, was)
    assert abs(now["top"] - was["top"]) <= 2
    assert not held.said("dirty") and not held.said("selection") and not held.undoable()


def test_a_place_is_known_by_its_words_when_the_blocks_moved(held) -> None:
    """An agent's edit above it gives a block another ref: the caret follows its paragraph's text, and is
    not put anywhere when that text is gone. In a cell too, and what is typed next stands there."""

    def caret(words: str, block: str) -> dict:
        held.tell("find", quote=words, prefix="", suffix="", block=block)
        held.until(lambda: words in held.chosen())  # it gives a list's number too
        held.flush()
        return held.said("viewing")[-1]["caret"]

    def back(**place) -> bool:
        seen = len(held.said("viewed"))
        held.tell("view", block="b1", text=place["text"], top=40, caret=place)
        return held.wait("viewed", seen + 1)["caret"]

    was = caret("Second numbered item", "b4")
    assert (was["block"], was["text"]) == ("b4", "Second numbered item")
    caret("budget", "b2")
    moved = {**was, "block": "b1", "offset": 3, "before": {"count": was["before"]["count"] + 2, "hash": 1}}
    assert back(**moved) is True
    held.flush()
    assert held.said("viewing")[-1]["caret"] == {**was, "offset": 3}
    assert back(**{**moved, "text": "gone", "offset": 1}) is False
    was = caret("F", "t11.r2.c1.p0")
    caret("budget", "b2")
    held.script("said.splice(0)")
    assert back(**{**was, "offset": 1}) is True
    held.enter()
    held.inner_focus()
    ActionChains(held.driver).send_keys("X").perform()
    held.driver.switch_to.default_content()
    held.wait("dirty")
    held.flush()
    assert held.said("viewing")[-1]["caret"] == {**was, "text": "FX", "offset": 2}


def test_no_key_opens_saves_or_prints_a_document(held) -> None:
    held.script(present.ASKED)
    held.type_in_text()
    for keys in ((Keys.CONTROL, "o"), (Keys.CONTROL, "s"), (Keys.CONTROL, Keys.SHIFT, "s"), (Keys.CONTROL, "p"), (Keys.META, "p")):
        chain = ActionChains(held.driver)
        for key in keys[:-1]:
            chain.key_down(key)
        chain.send_keys(keys[-1])
        for key in keys[:-1]:
            chain.key_up(key)
        chain.perform()
        time.sleep(0.3)
    held.driver.switch_to.default_content()
    assert held.script("return asked") == []
    assert held.flush() == held.baseline and not held.said("dirty")


def test_a_document_dropped_is_not_opened_and_a_picture_is_put_in(held, tmp_path) -> None:
    held.script(present.ASKED)
    other = tmp_path / "other.docx"
    other.write_bytes(hard_docx())
    picture = tmp_path / "dot.png"
    picture.write_bytes(present.PICTURE)
    text = held.place_of_text()
    held.drop(other, *text)
    held.drop(other, 60, 12)  # and beside the text, on the menus
    time.sleep(2)
    assert held.flush() == held.baseline
    assert not held.said("dirty") and not held.said("failed")
    held.drop(picture, *text)
    held.wait("dirty")
    assert len([name for name in held.saved() if name.startswith("word/media/")]) == 2


def test_a_document_the_page_did_not_send_is_never_saved(held) -> None:
    """Whatever opened it, the editor answers `flush` with an error, until the page's own load."""
    held.script("""const page = document.getElementById('editor-frame').contentWindow;
        new page.Function('message', 'document.querySelector("iframe").contentWindow.postMessage(message, location.origin)')(
          { id: 'x', type: 'document:open-buffer', payload: { fileName: 'other.docx', buffer: new Uint8Array(arguments[0]).buffer } });""", list(hard_docx()))
    time.sleep(6)
    held.tell("flush")
    held.until(lambda: [said for said in held.said("failed") if "another document" in said["message"]])
    assert not held.said("save")
    held.script("said.length = 0; load(2)")
    assert held.wait("loaded", seconds=60)["revision"] == 2
    assert held.flush() == held.wait("baseline")["baseline"]


def test_a_file_that_cannot_be_opened_is_said_to_have_failed(held) -> None:
    held.script("said.length = 0; tell({ type: 'load', revision: 2, name: 'sample.docx', bytes: new Uint8Array(3000).fill(65) })")
    assert "ONLYOFFICE" in held.wait("failed", seconds=60)["message"]
    assert not held.said("loaded")
    held.script("said.length = 0; load(3)")
    assert held.wait("loaded", seconds=60)["revision"] == 3


def test_a_locked_editor_takes_no_keys(held) -> None:
    held.type_in_text()
    held.driver.switch_to.default_content()
    held.tell("lock")
    time.sleep(0.5)
    ActionChains(held.driver).send_keys("X").perform()
    time.sleep(1)
    assert not held.said("dirty")
    held.tell("unlock")
    held.type_in_text()
    ActionChains(held.driver).send_keys("X").perform()
    held.driver.switch_to.default_content()
    held.wait("dirty")


@pytest.mark.parametrize("sample, kind, command", [(word_sample, "docx", "asc_AddFootnote"), (korean_pptx, "pptx", "asc_HideSlides")])
def test_a_change_the_server_cannot_write_is_not_begun(opened, sample, kind: str, command: str) -> None:
    held = opened(sample(), kind)
    held.inner(f"api.{command}(true)")
    assert "cannot be saved here" in held.script("return document.getElementById('editor-frame').contentDocument.querySelector('.said').textContent")
    time.sleep(0.6)
    assert held.flush() == held.baseline and not held.said("dirty")


def test_changes_are_tracked_where_the_document_says_so(opened) -> None:
    held = opened(with_settings(word_docx("<w:p><w:r><w:t>The budget of the year</w:t></w:r></w:p>"), "<w:trackRevisions/>"), "docx")
    assert held.wait("loaded")["tracking"] is True
    held.tell("find", quote="budget", prefix="", suffix="", block="b0")
    held.until(held.chosen)
    held.type_in_text()
    ActionChains(held.driver).send_keys("X").perform()
    held.driver.switch_to.default_content()
    held.wait("dirty")
    assert b"<w:ins " in held.saved()["word/document.xml"]


def test_a_decks_words_are_told_found_and_marked(opened) -> None:
    held = opened(korean_pptx(), "pptx")
    on = lambda number: held.until(lambda: held.inner("return logic.CurPage") == number - 1)  # noqa: E731
    marks = "return win.document.querySelectorAll('.html-mcp-marks > *').length"

    # Words asked for are shown on their slide, and are not the owner's.
    for quote, block, slide, chosen in (("재료비", "s4.sh1", 4, "재료비"), ("안쪽 묶음의 글", None, 5, "안쪽 묶음의 글"),
                                        ("nowhere to be found", "s6.sh0.p0", 6, None), ("둘째 메모", None, 11, None),
                                        ("예산 검토", "s2", 2, "예산 검토")):
        held.tell("find", quote=quote, prefix="", suffix="", block=block)
        on(slide)
        if chosen:
            held.until(lambda: held.chosen() == chosen)
    held.tell("view", block="s4", offset=0)
    on(4)
    held.tell("highlight", blocks=["s4.sh1.r1.c1", "s4.sh0.p0", "s2.n", "s99.sh1", "b3"])
    held.until(lambda: held.inner(marks) == 4)
    held.until(lambda: held.inner(marks) == 0)
    assert [one["quote"] for one in held.said("selection")] in ([], [""])

    # The owner's own: a cell's words, a box alone as its words under its own ref, the notes.
    cell = """const cell = logic.Slides[3].cSld.spTree[1].graphicObject.Content[1].Content[0].Content;
        cell.Content[0].Document_SetThisElementCurrent(false); cell.SelectAll();"""
    box = """api.WordControl.GoToPage(1); const c = logic.GetCurrentController(); c.resetSelection();
        c.selectObject(logic.Slides[1].cSld.spTree[1], 1);"""
    notes = """logic.FocusOnNotes = true; const n = logic.Slides[1].notes.getBodyShape().getDocContent();
        n.Content[0].Document_SetThisElementCurrent(false); n.SelectAll();"""
    for code, block, quote in ((cell, "s4.sh1.r1.c0", "인건비\n재료비"), (box, "s2.sh1", "지역혁신 연구사업 추진 계획을 검토한다\n"
                               "자세한 내용은 사업 안내 참고\n둘째 줄\n예산 검토"), (notes, "s2.n", "발표자 메모: 예산 표를 먼저 설명한다")):
        held.inner(code)
        held.until(lambda: held.said("selection")[-1:] and held.said("selection")[-1]["block"] == block)
        assert held.said("selection")[-1]["quote"] == quote
    assert held.flush() == held.baseline
    assert not held.said("dirty") and not held.said("failed")


def test_the_reader_of_a_deck_is_put_back_where_they_were(opened) -> None:
    held = opened(korean_pptx(), "pptx")
    held.tell("find", quote="장비비", prefix="", suffix="", block="s4.sh1")
    held.until(lambda: held.chosen() == "장비비")
    held.flush()
    was = held.said("viewing")[-1]
    assert was["block"] == "s4.sh0.p0" and {**was["caret"], "block": "s4.sh1.r3.c0", "text": "장비비", "offset": 3} == was["caret"]
    # An agent has taken slide 2 away meanwhile: what was slide 4 is slide 3 now.
    fewer = zipped(deleted_slide(parts_of(korean_pptx()), "ppt/slides/slide2.xml"))
    held.script("said.length = 0; tell({ type: 'load', revision: 2, name: 'sample.pptx', bytes: new Uint8Array(arguments[0]) })", list(fewer))
    held.tell("view", **fields(was))
    held.wait("loaded", seconds=60)
    assert held.wait("viewed")["caret"] is True and held.inner("return logic.CurPage") == 2
    held.flush()
    now = held.said("viewing")[-1]
    assert now["block"] == "s3.sh0.p0" and {**now["caret"], "block": "s3.sh1.r3.c0", "text": "장비비", "offset": 3} == now["caret"]
    assert not held.said("dirty") and not held.said("failed")


def test_a_slide_without_notes_has_no_box_to_type_them_in(opened) -> None:
    held = opened(korean_pptx(), "pptx")
    shown = "return api.WordControl.IsSupportNotes"
    for slide, noted in ((3, False), (2, True), (1, False)):
        held.tell("view", block=f"s{slide}")
        held.until(lambda: held.inner(shown) is noted)
