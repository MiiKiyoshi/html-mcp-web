"""What the page sends and fetches of a received file with large pictures, in a browser: only what
changed goes to the server, nobody waits for it, and the browser keeps the pictures (static/page/thin.js)."""
from __future__ import annotations

import base64
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from html_mcp_web.native.routes import NativeRoutes  # noqa: E402
from html_mcp_web.native.session import Coordinator  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received import hangul_sample, word_sample  # noqa: E402
from tests.received_pptx import korean_pptx, parts_of, zipped  # noqa: E402
from tests.test_comment_panel_browser import wait_until  # noqa: E402
from tests.test_native_browser import HELD, received  # noqa: E402
from tests.test_native_pptx_browser import SHOWN, Deck  # noqa: E402
from tests.test_native_pptx_host import with_svg  # noqa: E402

pytestmark = [needs_browser, needs_editors]
DRAWING = "ppt/media/drawing.svg"
PICTURE = "word/media/a.png"
HANGUL_PICTURE = "BinData/image1.png"


def large(fmt: str) -> tuple[str, bytes, str]:
    """A file with a picture of 600 KB, its name and the picture's part."""
    noise = base64.b64encode(os.urandom(450_000))
    if fmt == "pptx":
        parts, part = parts_of(with_svg(korean_pptx(), copy=True)[0]), DRAWING
        parts[part] = parts[part].replace(b"</svg>", b"<desc>" + noise + b"</desc></svg>")
    else:
        parts, part = (parts_of(word_sample()), PICTURE) if fmt == "docx" else (parts_of(hangul_sample()), HANGUL_PICTURE)
        parts[part] += noise  # after the picture's end, where a reader stops
    return f"Letter.{fmt}", zipped(parts), part


class Typing:
    """The first line of the file open in *page*, typed into."""

    def __init__(self, page, fmt: str):
        self.page, self.fmt, self.deck = page, fmt, Deck(page)

    def type(self, word: str) -> None:
        if self.fmt == "pptx":
            self.deck.write_after("지역혁신")
        else:
            self.page.click(self.fmt)
        self.page.type(word)

    def saved(self, revision: int) -> None:
        wait_until(lambda: self.page.revision() >= revision and self.page.status() == "Saved", 40)

    def parts(self) -> dict[str, bytes]:
        return parts_of(self.page.file())


@pytest.fixture
def bodies(monkeypatch) -> list[tuple[str, int]]:
    """The size of each output the page sent, by what it was."""
    seen: list[tuple[str, int]] = []
    for name in ("whole_output", "whole_save", "baseline"):
        def spied(self, body, *rest, real=getattr(Coordinator, name), name=name):
            seen.append((name, len(body)))
            return real(self, body, *rest)
        monkeypatch.setattr(Coordinator, name, spied)
    return seen


@pytest.mark.parametrize("fmt", ["docx", "hwpx", "pptx"])
def test_only_what_changed_is_sent(tmp_path: Path, bodies, fmt: str) -> None:
    """Catches: the pictures sent back as the file opens and at each save; a save the server cannot put
    together, its cache gone, not written, or written without the picture."""
    name, data, part = large(fmt)
    with received(tmp_path, (name, data)) as page:
        typing = Typing(page, fmt)
        wait_until(lambda: len(bodies) == 2, 20)
        typing.type("햔")
        typing.saved(2)
        assert [kind for kind, _ in bodies] == ["whole_output", "baseline", "whole_save"]
        assert all(size < 150_000 for kind, size in bodies if kind != "baseline"), bodies
        after = typing.parts()
        assert after[part] == parts_of(data)[part] and any("햔" in value.decode("utf-8", "ignore") for value in after.values())

        for path in page.coordinator().cache.iterdir():
            path.unlink()
        typing.type("귤")
        typing.saved(3)
        after = typing.parts()
        assert after[part] == parts_of(data)[part] and any("귤" in value.decode("utf-8", "ignore") for value in after.values())


@pytest.mark.parametrize("ends", ["answered", "failed", "started again"])
def test_the_reader_types_before_the_output_is_kept(tmp_path: Path, monkeypatch, ends: str) -> None:
    """Catches: the page held until the server has the editor's output; a save counted from nothing, or
    not made at all, while that is on its way or after it failed; the words lost when the frame is loaded
    again meanwhile."""
    going, asked = threading.Event(), []
    real = Coordinator.whole_output

    def slow(self, *args):
        asked.append(args[1])
        if len(asked) == 1:
            going.wait(30)
            if ends == "failed":
                raise RuntimeError("the disk is full")
        return real(self, *args)

    monkeypatch.setattr(Coordinator, "whole_output", slow)
    name, data, part = large("pptx")
    try:
        with received(tmp_path, (name, data)) as page:  # which waits until nothing is over the editor
            typing = Typing(page, "pptx")
            wait_until(lambda: asked)
            typing.type("햔")
            time.sleep(3)
            assert page.revision() == 1 and page.status() == "Saving…" and page.run(HELD) == ""
            if ends == "started again":
                page.run("document.querySelector('#native-frame').contentWindow.location.reload()")
                time.sleep(2)
            going.set()
            typing.saved(2)
            assert "햔".encode() in typing.parts()["ppt/slides/slide1.xml"]
            assert ends == "started again" or (len(asked) == 1) == (ends == "answered")  # it may fail again meanwhile
    finally:
        going.set()


def test_the_browser_keeps_the_pictures(tmp_path: Path, monkeypatch) -> None:
    """Catches: tens of MB fetched again at each reload, or after each edit of the agent's."""
    fetched = []
    real = NativeRoutes.part

    async def part(self, request):
        if "check=" not in request.headers.get("Referer", ""):  # the server's own browser looks at the page too
            fetched.append(request.match_info["sha"])
        return await real(self, request)

    monkeypatch.setattr(NativeRoutes, "part", part)
    name, data, _ = large("pptx")
    with received(tmp_path, (name, data)) as page:
        assert len(fetched) == 1
        typing = Typing(page, "pptx")
        typing.type("햔")
        typing.saved(2)
        page.browser.navigate(page.base)
        page.opened()
        assert len(fetched) == 1 and "햔" in page.run(SHOWN)


def test_the_layout_checks_own_browser_opens_no_editor(tmp_path: Path) -> None:
    """Catches: the file opened a second time, in the browser the server checks the layout of its page with,
    and that editor counted among those an agent's edit waits for."""
    with received(tmp_path, ("Deck.pptx", korean_pptx()), opened=False) as page:
        page.browser.navigate(f"{page.base}/?artifact=Deck&check=another")
        # The socket opens last, and tells the server which artifact the page shows.
        wait_until(lambda: "Deck" in page.shared.review.websocket_artifacts.values(), 30)
        assert page.run("return document.querySelector('#native-frame').contentWindow.location.href") == "about:blank"
        wait_until(lambda: page.run(
            "return document.querySelector('#artifact-frame').contentDocument.querySelector('main.pages') !== null"), 30)


def test_the_editor_opens_in_a_page_of_another_address(tmp_path: Path) -> None:
    """Catches: the review page held by a dashboard of another address, and the browser keeping the editor
    out: "Opening the file…" for three minutes, and then the file shown read only."""
    class Around(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(f'<!doctype html><iframe src="{around.held}" style="width:1300px;height:800px"></iframe>'.encode())

        def log_message(self, *args):
            pass

    around = HTTPServer(("127.0.0.1", 0), Around)
    threading.Thread(target=around.serve_forever, daemon=True).start()
    try:
        with received(tmp_path, ("Deck.pptx", korean_pptx()), opened=False) as page:
            around.held = page.base
            page.browser.navigate(f"http://localhost:{around.server_port}/")
            page.browser.driver.switch_to.frame(0)
            wait_until(lambda: "지역혁신" in (page.run("""return document.querySelector('#native-frame')?.contentDocument
              ?.querySelector('.pptx-surface__slide')?.textContent ?? ''""")), 30)
    finally:
        around.shutdown()
        around.server_close()
