"""The review page behind a proxy that shows it under a path of its own (path_proxy.py), as one that
puts several pages behind one address does."""
from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest
import yaml

from html_mcp_web.config import DEFAULT_WATCH, load_config
from html_mcp_web.project_server import SharedProjectServer
from tests.html_chrome import launch, needs_browser
from tests.native import needs_editors
from tests.path_proxy import Proxy
from tests.test_comment_panel_browser import available_port, wait_until

STATIC = Path(__file__).resolve().parent.parent / "html_mcp_web" / "static"
DOT = b"\x89PNG\r\n\x1a\n" + base64.b64decode(
    "AAAADUlIRFIAAAABAAAAAQgGAAAAHxXEiQAAAA1JREFUeNpjZGD4XwAAAoIBgPqhFz0AAAAASUVORK5CYII=")
# The modules the page's head names, and those it loaded, without the scripts that are no modules.
MODULES = r"""const classic = [...document.querySelectorAll("script[src]:not([type=module])")].map((script) => script.src);
  return [[...document.querySelectorAll("link[rel=modulepreload]")].map((link) => link.href),
          performance.getEntriesByType("resource").map((entry) => entry.name)
            .filter((url) => /\.m?js$/.test(url) && !classic.includes(url))].map((urls) => urls.sort());"""


def test_the_page_names_no_address_from_the_top() -> None:
    """Every address the page's own files name is from where the page or the file is."""
    named = re.compile(r"""(?:fetch|URL|WebSocket|Worker|import|post|call|fetchJson)\(\s*["'`]/|from\s+["']/|(?:src|href|action|base|source)\s*[=:]\s*["'`]/"""
                       r"""|url\(["']?/""")
    files = [*(STATIC / name for name in ("index.html", "viewer.js", "style.css", "artifact.css", "manifest.webmanifest")),
             *(file for folder in ("page", "shared", "office") for file in (STATIC / folder).iterdir() if file.suffix in (".js", ".css"))]
    found = {file.name: named.findall(file.read_text(encoding="utf-8")) for file in files}
    # comment-api.js puts its addresses after the base the page names.
    assert {name: at for name, at in found.items() if at and name != "comment-api.js"} == {}
    assert '": "/' not in (STATIC / "manifest.webmanifest").read_text(encoding="utf-8")


@needs_browser
def test_a_deck_works_under_a_path(tmp_path: Path) -> None:
    """The deck with its styles, its pictures, one from the project and one the server serves by
    address, its source, and the socket all come through the path. The page's head names each module
    the page loads, so none waits for the one that imports it, and each is loaded once."""
    shared_picture = base64.b64encode(DOT + bytes(2000)).decode("ascii")
    (tmp_path / "loaf.png").write_bytes(DOT)
    (tmp_path / "slides.html").write_text(
        '<!doctype html><html><head><title>Bread</title></head><body><section class="slide" id="rise"><h1>Rise times</h1>'
        f'<img src="loaf.png" width="40" height="40"><img src="data:image/png;base64,{shared_picture}" width="40" height="40">'
        "</section></body></html>", encoding="utf-8")
    port = available_port()
    config = tmp_path / ".html-mcp-web.yaml"
    config.write_text(yaml.safe_dump({"artifacts": {"Rise Times": {"layout": "slides", "main": "slides.html"}},
                                      "watch": list(DEFAULT_WATCH), "port": port}), encoding="utf-8")
    with under_a_path(config) as (browser, proxy):
        run = browser.execute_script
        frame = "[...document.querySelectorAll('iframe')].find((frame) => frame.contentDocument?.querySelector('#rise'))"
        wait_until(lambda: run(f"return {frame} !== undefined"))
        pictures = wait_until(lambda: run(f"""const pictures = [...{frame}.contentDocument.images];
          return pictures.length === 2 && pictures.every((picture) => picture.complete) && pictures.map((picture) => picture.naturalWidth);"""))
        assert pictures == [1, 1]
        named, loaded = run(MODULES)
        assert named == loaded and len(named) == len(set(named)) > 1
        # The review's own style sheet sizes the page.
        wait_until(lambda: run(f"return {frame}.contentDocument.querySelector('link[href*=\"artifact.css\"]').sheet !== null"))
        run("""document.querySelector('[data-view="source"]').click()""")
        wait_until(lambda: any("/ace/mode-html.js" in path for path in proxy.passed))
        # A change to the file is told on the socket, and the page takes it.
        (tmp_path / "slides.html").write_text((tmp_path / "slides.html").read_text(encoding="utf-8").replace("Rise times", "Proof times"), encoding="utf-8")
        run("""document.querySelector('[data-view="preview"]').click()""")
        wait_until(lambda: run(f"return {frame}?.contentDocument.querySelector('h1').textContent") == "Proof times")
        assert "/ws" in proxy.passed and any("/asset/" in path for path in proxy.passed)


@needs_browser
@needs_editors
@pytest.mark.parametrize("name", ["Letter.docx", "Letter.hwpx"])
def test_a_received_file_opens_in_its_editor_under_a_path(tmp_path: Path, name: str) -> None:
    """The editor's own page and what it loads, and the file it shows, come through the path."""
    pytest.importorskip("hwpx")
    from html_mcp_web.received.importer import import_file
    from tests.received import hangul_sample, word_sample

    port = available_port()
    config = tmp_path / ".html-mcp-web.yaml"
    import_file(tmp_path, config, (word_sample if name.endswith(".docx") else hangul_sample)(), name, port=port, native=True)
    with under_a_path(config) as (browser, proxy):
        wait_until(lambda: any(path.startswith("/_editors/") for path in proxy.passed), 60)
        # The Hangul editor draws in a frame of its own frame.
        wait_until(lambda: browser.execute_script("""const page = document.querySelector('#native-frame')?.contentDocument;
          return [page, page?.querySelector('iframe')?.contentDocument].some((held) => held?.querySelector('canvas, [contenteditable]') != null);"""), 60)
        assert any("/native/file" in path for path in proxy.passed)


class under_a_path:
    """The page of *config* in a browser that has it under a path, with nothing asked for elsewhere
    and no error said by the end."""

    def __init__(self, config: Path) -> None:
        self.shared, self.browser, self.proxy = SharedProjectServer(load_config(config)), None, None

    def __enter__(self):
        try:
            self.shared.ensure()
            self.proxy = Proxy(self.shared.port)
            self.browser = launch()
            self.browser.set_window_rect(width=1400, height=900)
            self.browser.navigate(self.proxy.address)
        except BaseException:
            self.end()
            raise
        return self.browser, self.proxy

    def __exit__(self, kind, *_) -> None:
        try:
            if kind is None:
                assert [path for path in self.proxy.elsewhere if path != "/favicon.ico"] == []
                self.browser.assert_quiet_console()
        finally:
            self.end()

    def end(self) -> None:
        if self.browser is not None:
            self.browser.quit()
        if self.proxy is not None:
            self.proxy.stop()
        self.shared.stop()
