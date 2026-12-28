"""The browser html-mcp-web's tests drive: the one the review tools share (tests/chrome.py), with
what this tool's tests alone need.

Chrome is the one the package finds (html_mcp_web/chrome.py), which may be Chromium or Edge. It
starts with the package's own flags and one that makes a key's scroll land at once, and it sets
the generic font families in the faces the tests were written with (tests/fonts.py), as every
Chrome the package starts for a test does (tests/conftest.py). Safari's driver opens no file
from a test's temporary folder, so a file is served to it from its folder over HTTP.

Run by the CI as python -m tests.html_chrome before the tests."""

from __future__ import annotations

import contextlib
import functools
import http.server
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import url2pathname

import psutil
import pytest
from selenium import webdriver

from html_mcp_web.chrome import binary
from html_mcp_web.server import HtmlReviewServer
from tests import chrome
from tests.fonts import FONTS

CHROME = binary()
EDGE = CHROME is not None and Path(CHROME).stem.lower() in ("msedge", "microsoft-edge", "microsoft-edge-stable")
if chrome.KIND == "chrome":
    needs_browser = pytest.mark.skipif(CHROME is None, reason="Chrome or Edge is required")
else:
    needs_browser = chrome.needs_browser

# A test that waits for the outcome of the server's layout check waits as long as the server
# allows a check, and CHECK_MARGIN beyond it for what comes before and after the check itself:
# the page loading and asking for it, and the outcome reaching the page or the state.
LAYOUT_CHECK_SECONDS = HtmlReviewServer.LAYOUT_CHECK_SECONDS
CHECK_MARGIN = 15.0
# How long a closing Chrome's driver is waited for, for each of its answers.
CLOSE_SECONDS = 15.0
# Whether the page says "ready" and the artifact on screen is there to be used. The word is the
# server's layout check alone, which can end before the artifact's document has come: a pinch on
# the frame still empty zoomed the window, and a page looked for in it was not there.
READY = """
  return document.querySelector("#artifact-status")?.textContent === "ready"
    && document.querySelector("#artifact-frame")?.contentDocument?.documentElement?.dataset.htmlMcpRevision !== undefined;
"""
# What a test waiting for READY reports when it does not come: the status the page shows, the
# revision of the document set up, and each artifact's layout check and error as the server has them.
READY_SEEN = """
  const status = document.querySelector("#artifact-status")?.textContent;
  const setUp = document.querySelector("#artifact-frame")?.contentDocument?.documentElement?.dataset.htmlMcpRevision ?? null;
  return fetch("/state").then((reply) => reply.json()).then((state) => JSON.stringify({status, setUp,
    artifacts: Object.fromEntries(Object.entries(state.artifacts).map(([alias, artifact]) =>
      [alias, {error: artifact.error, checked: artifact.layout_check.checked_revision, revision: artifact.revision,
               errors: artifact.layout_check.errors, warnings: artifact.layout_check.warnings}]))}).slice(0, 3000));
"""


def needs_full_screen() -> None:
    """Skip a test that enters full screen in a Safari that refuses it. Safari on a Mac draws a
    page's full screen with WebKit's GPU process, and with none running refuses it at once, the
    page's request failing with an InvalidStateError. Most GitHub macOS runners give Safari no
    GPU process, so the refusal is the runner's: there a slide show in full screen goes
    unchecked in Safari, and Chrome and a Mac with a GPU still check it."""
    if chrome.KIND != "safari":
        return
    # The process whose whole command is the GPU process's program, and not one that names it.
    found = subprocess.run(["pgrep", "-f", r"^[^ ]*/com\.apple\.WebKit\.GPU$"], capture_output=True, text=True)
    if found.returncode not in (0, 1):
        raise RuntimeError(f"pgrep failed: {found.stderr}")
    if found.returncode == 1:
        pytest.skip("Safari: no WebKit GPU process runs here, and Safari refuses full screen without one")


class Chrome(chrome.Chrome):
    """A Chrome window on the review page. *user_agent* has it say it is another browser, and
    *fullscreen* False takes its full screen away, as an iPhone's Safari has none for a page."""

    def __init__(self, downloads: Path | None = None, touch: bool = False, user_agent: str | None = None,
                 fullscreen: bool = True):
        super().__init__(downloads, touch)
        if downloads is None:
            # A test that names no folder reads no file it downloads: Chrome would leave it in the
            # Downloads folder of whoever runs the tests.
            self.driver.execute_cdp_cmd("Browser.setDownloadBehavior", {"behavior": "deny"})
        if user_agent is not None:
            self.user_agent(user_agent)
        if not fullscreen:
            self.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
                "source": 'Object.defineProperty(Document.prototype, "fullscreenEnabled", {get: () => false});'})

    def options(self) -> webdriver.ChromeOptions:
        options = webdriver.EdgeOptions() if EDGE else webdriver.ChromeOptions()
        options.binary_location = CHROME
        # A key's scroll lands at once, as a test reads it: a smooth one went on past a scroll the
        # page made after it. The rest are the package's own (html_mcp_web/chrome.py).
        for flag in ("--disable-smooth-scrolling", "--password-store=basic", "--use-mock-keychain",
                     "--disable-component-update", "--disable-background-networking"):
            options.add_argument(flag)
        options.add_experimental_option("prefs", {f"webkit.webprefs.fonts.{generic}.Zyyy": family
                                                  for generic, family in FONTS.items()})
        return options

    def start(self, options: webdriver.ChromeOptions, environment: dict[str, str]):
        # On Windows selenium has its driver inherit every handle that may be inherited just then,
        # unless told not to. The server under test runs its first build at that moment: a driver
        # that held the build's output too kept the server waiting for the output's end for as
        # long as the browser was open, and the browser waited for the server.
        alone = {"close_fds": True}
        if EDGE:
            return webdriver.Edge(options=options, service=webdriver.EdgeService(env=environment, popen_kw=alone))
        return webdriver.Chrome(options=options, service=webdriver.ChromeService(env=environment, popen_kw=alone))

    def end(self) -> None:
        """Close Chrome as the review tools do, but wait for each answer of its driver no longer
        than CLOSE_SECONDS: on a GitHub Mac, Chrome now and then never answered its Close after a
        download, and the test failed at its time limit with everything it checks already checked.
        A Chrome that is still there after its driver has ended is stopped."""
        self.driver.command_executor.client_config.timeout = CLOSE_SECONDS
        super().end()
        for pid in self.ending["running"]:
            with contextlib.suppress(psutil.Error):
                psutil.Process(pid).kill()

    def out_of_sight(self, hidden: bool) -> None:
        """Take the page out of sight, as a tab behind another is, or bring it back. Every tab
        of a headless Chrome stays in sight, so its window is minimized instead."""
        window = self.driver.execute_cdp_cmd("Browser.getWindowForTarget", {})["windowId"]
        self.driver.execute_cdp_cmd("Browser.setWindowBounds", {
            "windowId": window, "bounds": {"windowState": "minimized" if hidden else "normal"}})


class QuietFiles(http.server.SimpleHTTPRequestHandler):
    """A folder's files for Safari, with no line printed for each request."""

    def log_message(self, format: str, *args) -> None:
        pass


class Safari(chrome.Safari):
    """A Safari window on the review page, which opens a file of a test's temporary folder over
    HTTP."""

    def __init__(self, downloads: Path | None = None, touch: bool = False, user_agent: str | None = None,
                 fullscreen: bool = True):
        assert user_agent is None and fullscreen, "a test that needs these is marked not_in_safari"
        self.files: http.server.ThreadingHTTPServer | None = None
        super().__init__(downloads, touch)

    def quit(self) -> None:
        super().quit()
        self._serve(None)

    def _serve(self, folder: Path | None) -> None:
        """Serve *folder* over HTTP on a port of its own, or with None nothing."""
        if self.files is not None:
            self.files.shutdown()
            self.files.server_close()
            self.files = None
        if folder is not None:
            self.files = http.server.ThreadingHTTPServer(
                ("127.0.0.1", 0), functools.partial(QuietFiles, directory=str(folder)))
            self.files.folder = folder
            threading.Thread(target=self.files.serve_forever, daemon=True).start()

    def _reachable(self, url: str) -> str:
        """The address Safari opens for *url*. Its driver loads no file from outside
        Safari's sandbox, which a test's temporary folder is, and shows an error page
        instead: a file is served from its own folder, with what lies beside it, which a
        page refers to as it would beside the file."""
        if urlsplit(url).scheme != "file":
            return url
        page = Path(url2pathname(urlsplit(url).path))
        if self.files is None or self.files.folder != page.parent:
            self._serve(page.parent)
        return f"http://127.0.0.1:{self.files.server_address[1]}/{quote(page.name)}"

    def navigate(self, url: str) -> None:
        super().navigate(self._reachable(url))

    def out_of_sight(self, hidden: bool) -> None:
        pytest.skip("Safari: a window taken out of sight is not brought back by its driver")


def launch(downloads: Path | None = None, touch: bool = False, user_agent: str | None = None,
           fullscreen: bool = True) -> Chrome:
    return (Safari if chrome.KIND == "safari" else Chrome)(downloads, touch, user_agent, fullscreen)


if __name__ == "__main__":
    # Run by the CI before the tests: on a runner without Chrome every browser test would be
    # skipped and the job would pass.
    from html_mcp_web.chrome import chrome as package_chrome

    if CHROME is None:
        sys.exit("No Chrome or Edge found: every browser test would be skipped.")
    started = time.monotonic()
    with package_chrome() as page:
        page.navigate("data:text/html,<!doctype html><p>Chrome</p>")
        page.screenshot([0, 0, 100, 40])
        version = page.call("Browser.getVersion")["product"]
    print(f"{version}, {CHROME}: started, drew a page and ended in {time.monotonic() - started:.1f} s")
