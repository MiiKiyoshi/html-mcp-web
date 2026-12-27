"""How soon a received file is there to be read and written, in a browser: its page shows while the
editor starts, and the editor starts while the page is read (static/page/native-editor.js)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from aiohttp import web

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from html_mcp_web.native.routes import NativeRoutes  # noqa: E402
from html_mcp_web.server import HtmlReviewServer  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.test_comment_panel_browser import wait_until  # noqa: E402
from tests.received_pptx import korean_pptx  # noqa: E402
from tests.test_native_browser import HELD, letter, received  # noqa: E402

pytestmark = [needs_browser, needs_editors]
# What stands at the middle of the pane, the switch's choice, and whether the pane shows the file's page.
SEEN = """
  const box = document.querySelector('#artifact-pane').getBoundingClientRect();
  const at = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
  const frame = document.querySelector('#native-frame');
  return {at: at.id, view: document.querySelector('.native-view.active').dataset.nativeView,
    editor: getComputedStyle(frame).visibility, words: document.querySelector('.artifact-frame.active').contentDocument.body.innerText};
"""
WORDS = {"docx": "Dear", "hwpx": "본문 첫째 문단입니다", "pptx": "지역혁신"}


def sample(fmt: str) -> tuple[str, bytes]:
    return ("Letter.pptx", korean_pptx()) if fmt == "pptx" else letter(fmt)


@pytest.fixture
def held_back(monkeypatch):
    """The file kept from the editor until the event is set."""
    going, real = threading.Event(), NativeRoutes.file

    async def slow(self, request):
        import asyncio
        if request.query.get("for") == "editor":
            await asyncio.to_thread(going.wait, 60)
        return await real(self, request)

    monkeypatch.setattr(NativeRoutes, "file", slow)
    yield going
    going.set()


@pytest.mark.parametrize("fmt", ["docx", "hwpx", "pptx"])
def test_the_page_shows_until_the_editor_has_the_file(tmp_path: Path, held_back, fmt: str) -> None:
    """Catches: an empty cover while the editor starts, or its page left over the editor afterwards."""
    with received(tmp_path, sample(fmt), opened=False) as page:
        wait_until(lambda: page.run(HELD) and WORDS[fmt] in page.run(SEEN)["words"], 30)
        seen = page.run(SEEN)
        assert (seen["view"], seen["at"], seen["editor"]) == ("edit", "artifact-frame", "hidden"), seen
        held_back.set()
        page.opened()
        seen = page.run(SEEN)
        assert (seen["at"], seen["editor"]) == ("native-frame", "visible")
        # Opened again in the same editor, what is in it stays in view.
        held_back.clear()
        page.button("#native-switch", "Read")
        page.button("#native-switch", "Edit")
        assert page.run(SEEN)["editor"] == "visible"


def read_page(page) -> None:
    """The file's page, opened anew in Read, with its editor started behind it."""
    page.opened()
    page.button("#native-switch", "Read")
    page.browser.navigate(page.base + "/")
    wait_until(lambda: page.run("return document.querySelector('.native-view.active')?.dataset.nativeView") == "read", 20)


@pytest.mark.parametrize("fmt", ["docx", "hwpx", "pptx"])
def test_the_editor_starts_while_the_page_is_read(tmp_path: Path, fmt: str) -> None:
    """Catches: Edit starting the editor anew; a page being read that loses the focus to it or is told
    an editor is open; an editor that opens without being typed in."""
    with received(tmp_path, sample(fmt), opened=False) as page:
        read_page(page)
        page.run("""window.ready = 0;
          addEventListener('message', (event) => { if (event.data?.type === 'ready') window.ready += 1; });""")
        wait_until(lambda: page.run("return window.ready") == 1, 40)
        time.sleep(.5)
        seen = page.run(SEEN)
        assert (seen["view"], seen["at"], page.run(HELD), page.status()) == ("read", "artifact-frame", "", "")
        assert page.run("return document.activeElement.id") != "native-frame"
        page.run("document.querySelector('#native-frame').contentWindow.same = true")
        page.button("#native-switch", "Edit")
        page.opened()
        assert page.run("return [window.ready, document.querySelector('#native-frame').contentWindow.same]") == [1, True]
        if fmt == "hwpx":
            page.type("\ud594")
            page.saved("\ud594")


@pytest.fixture
def slow_editor(monkeypatch):
    """The editor's own page kept back until the event is set."""
    going, real = threading.Event(), HtmlReviewServer.editors_file

    async def slow(self, request):
        import asyncio
        if request.path.endswith("/apps/docx/"):
            await asyncio.to_thread(going.wait, 60)
        return await real(self, request)

    monkeypatch.setattr(HtmlReviewServer, "editors_file", slow)
    yield going
    going.set()


def test_nothing_waits_for_an_editor_starting_behind_the_page(tmp_path: Path, monkeypatch, slow_editor) -> None:
    """Catches: Edit pressed meanwhile showing an empty editor that says nothing and takes keys; what is
    done in Read waiting for the editor; why the working file was not taken left untold."""
    refused, real = [False], NativeRoutes.state

    async def state(self, request):
        told = json.loads((await real(self, request)).body)
        return web.json_response({**told, **({"disk": "the working file was not taken"} if refused[0] else {})})

    monkeypatch.setattr(NativeRoutes, "state", state)
    slow_editor.set()
    with received(tmp_path, letter("docx"), opened=False) as page:
        page.opened()
        page.button("#native-switch", "Read")
        refused[0] = True
        page.browser.driver.execute_cdp_cmd("Network.clearBrowserCache", {})
        slow_editor.clear()
        page.browser.navigate(page.base + "/")
        wait_until(lambda: "/_editors/" in page.run("return document.querySelector('#native-frame')?.src ?? ''"), 20)
        page.run("""window.asked = []; const real = window.fetch;
          window.fetch = (...of) => { window.asked.push(String(of[0])); return real(...of); };
          document.querySelector('#download-docx-btn').click();""")
        wait_until(lambda: any("/download/" in url for url in page.run("return window.asked")), 3)
        assert "not taken" not in page.run("return document.body.innerText")
        page.button("#native-switch", "Edit")
        wait_until(lambda: page.run(HELD) == "Opening the file\u2026", 3)
        seen = page.run(SEEN)
        assert (seen["at"], seen["editor"], page.run("return document.querySelector('#native-frame').inert")) == (
            "artifact-frame", "hidden", True)
        slow_editor.set()
        page.opened()
        assert "the working file was not taken" in page.run("return document.body.innerText")


def test_an_editor_that_did_not_start_behind_the_page_starts_again(tmp_path: Path, monkeypatch) -> None:
    """Catches: a failure told to someone who only reads, or kept until Edit is asked for."""
    broken, real = [False], NativeRoutes.state

    async def state(self, request):
        if broken[0]:
            raise web.HTTPServiceUnavailable()
        return await real(self, request)

    monkeypatch.setattr(NativeRoutes, "state", state)
    with received(tmp_path, letter("docx"), opened=False) as page:
        page.opened()
        page.button("#native-switch", "Read")
        broken[0] = True
        page.browser.navigate(page.base + "/")
        time.sleep(5)
        assert page.run("return document.querySelector('#native-band').hidden") and page.run(HELD) == ""
        broken[0] = False
        page.browser.console_errors()
        page.button("#native-switch", "Edit")
        page.opened()


def test_the_hangul_editor_has_a_scrollbar_to_see(tmp_path: Path) -> None:
    """Catches: the browser's own bar, which a Mac hides at rest and draws faint on the grey beside the pages."""
    with received(tmp_path, letter("hwpx")) as page:
        drawn = page.run("""
          const studio = document.querySelector('#native-frame').contentDocument.querySelector('iframe').contentWindow;
          const box = studio.document.querySelector('#scroll-container');
          return [studio.getComputedStyle(box, '::-webkit-scrollbar').width,
            studio.getComputedStyle(box, '::-webkit-scrollbar-thumb').backgroundColor];""")
        assert drawn == ["14px", "rgb(122, 122, 122)"]
