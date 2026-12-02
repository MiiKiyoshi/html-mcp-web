"""The file panel on the HTML review page, in Chrome and in Safari: the folder button opens the
project's files beside the artifact, the keys move through them, a picture and a PDF show over the
page, and an artifact's files open with their artifact, its edit file in the Source and the file a
template built in the Preview. On a narrow screen the panel lies over the artifact and goes once a
file is chosen."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import yaml

from html_mcp_web.config import DEFAULT_WATCH, load_config
from html_mcp_web.project_server import SharedProjectServer
from tests.html_chrome import launch, needs_browser
from tests.test_comment_panel_browser import DECK, available_port, wait_until
from tests.test_files_panel import CONTENT

# A picture of 2 by 2 pixels.
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000002000000020802000000fdd49a73000000164944415478"
                    "9c63f8cfc0f01f0c81346030303000002f1e03fd65bee4ed0000000049454e44ae426082")
BOXES = '''const box = (selector) => {
  const r = document.querySelector(selector).getBoundingClientRect();
  return [r.left, r.width].map(Math.round);
};
return {open: document.querySelector(".layout").classList.contains("files-open"),
  pressed: document.querySelector("#files-btn").getAttribute("aria-pressed"),
  files: box("#files-panel"), workspace: box("#workspace"), sidebar: box("#sidebar"),
  position: getComputedStyle(document.querySelector("#files-panel")).position};'''


def listed(browser, path: str) -> bool:
    return browser.execute_script('return document.querySelector(`#files-tree .files-entry[title="${arguments[0]}"]`)'
                                  ' !== null', script_args=[path])


def press(browser, key: str) -> None:
    """*key* pressed on what has the keys."""
    browser.execute_script('document.activeElement.dispatchEvent(new KeyboardEvent("keydown", '
                           '{key: arguments[0], bubbles: true, cancelable: true}))', script_args=[key])


def on_row(browser) -> str:
    return browser.execute_script('return document.activeElement.dataset.path')


@contextmanager
def project_page(root: Path, width: int = 1500, height: int = 1000):
    """The review page of a project of two decks, one with a figure beside it and the other built
    from its content by a template, and a folder of reference PDFs, with the folders open in the
    panel, at *width* by *height*."""
    (root / "talk").mkdir()
    (root / "talk" / "slides.html").write_text(DECK, encoding="utf-8")
    (root / "notes").mkdir()
    (root / "notes" / "content.html").write_text(CONTENT, encoding="utf-8")
    (root / "talk" / "plot.png").write_bytes(PNG)
    (root / "references").mkdir()
    (root / "references" / "survey.pdf").write_bytes(b"%PDF-1.4\n")
    port = available_port()
    config_path = root / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"talk": {"layout": "slides", "main": "talk/slides.html"},
                      "notes": {"layout": "slides", "main": "notes/slides.html", "template": "neutral-slides",
                                "content": "notes/content.html"}},
        "watch": list(DEFAULT_WATCH), "port": port}, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=width, height=height)
        base = f"http://127.0.0.1:{port}"
        browser.navigate(base)
        browser.execute_script('localStorage.setItem("htmlMcpFilesOpen", JSON.stringify(["talk", "notes", "references"]))')
        browser.refresh()
        wait_until(lambda: browser.execute_script('return document.querySelector(".artifact-tab.active") !== null'))
        yield browser
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_the_folder_button_opens_the_projects_files_and_a_file_opens_where_it_is_read(tmp_path: Path) -> None:
    """On a wide screen the folder button opens the project's files as a column at the left, and
    the artifact gives up the room while the comments keep theirs. The arrows move from row to
    row, Enter on a picture or a PDF shows it over the page, Enter on the other deck's content
    shows that deck in the Source, and the file its template built shows it in the Preview. The
    button closes the column."""
    with project_page(tmp_path) as browser:
        closed = browser.execute_script(BOXES)
        assert closed["open"] is False and closed["pressed"] == "false" and closed["files"][1] == 0
        browser.execute_script('document.querySelector("#files-btn").click()')
        wait_until(lambda: listed(browser, "references/survey.pdf"))
        opened = browser.execute_script(BOXES)
        assert opened["open"] is True and opened["pressed"] == "true"
        assert opened["files"] == [0, 240] and opened["workspace"][0] == 240
        assert opened["sidebar"] == closed["sidebar"]
        assert opened["workspace"][1] == closed["workspace"][1] - 240

        rows = browser.execute_script('return [...document.querySelectorAll("#files-tree [role=treeitem]")]'
                                      '.map((item) => item.dataset.path)')
        assert rows == ["notes", "notes/content.html", "notes/slides.html", "references", "references/survey.pdf",
                        "talk", "talk/plot.png", "talk/slides.html"]
        browser.execute_script('document.querySelector(\'[role=treeitem][data-path="talk/plot.png"]\').focus()')
        press(browser, "Enter")
        wait_until(lambda: browser.execute_script(
            'const image = document.querySelector(".files-preview img");'
            'return image !== null && image.complete && image.naturalWidth === 2'))
        browser.execute_script('document.querySelector(".files-preview-close").click()')
        assert browser.execute_script('return document.querySelector(".files-preview")') is None

        press(browser, "ArrowUp")
        press(browser, "ArrowUp")
        assert on_row(browser) == "references/survey.pdf"
        press(browser, "Enter")
        assert browser.execute_script('return document.querySelector(".files-preview iframe").getAttribute("src")') \
            == "/files/raw?path=references%2Fsurvey.pdf"
        browser.execute_script('document.querySelector(".files-preview-close").click()')

        browser.execute_script('document.querySelector(\'[role=treeitem][data-path="notes/content.html"]\').focus()')
        press(browser, "Enter")
        wait_until(lambda: browser.execute_script('return document.querySelector(".artifact-tab.active").textContent')
                   == "notes")
        wait_until(lambda: browser.execute_script('return document.querySelector(".layout").classList'
                                                  '.contains("view-source")'))
        wait_until(lambda: browser.execute_script('return document.querySelector("#source-file").textContent')
                   .endswith("content.html"))
        # The column stays open beside the Source on a wide screen.
        assert browser.execute_script(BOXES)["open"] is True
        press(browser, "ArrowDown")
        assert on_row(browser) == "notes/slides.html"
        press(browser, "Enter")
        wait_until(lambda: browser.execute_script('return document.querySelector(".layout").classList'
                                                  '.contains("view-preview")'))
        assert browser.execute_script('return document.querySelector(".artifact-tab.active").textContent') == "notes"

        browser.execute_script('document.querySelector("#files-btn").click()')
        again = browser.execute_script(BOXES)
        assert again["open"] is False and again["workspace"] == closed["workspace"]


@needs_browser
def test_on_a_narrow_screen_the_files_lie_over_the_artifact_and_go_once_a_file_is_chosen(tmp_path: Path) -> None:
    with project_page(tmp_path, width=600, height=900) as browser:
        before = browser.execute_script(BOXES)
        browser.execute_script('document.querySelector("#files-btn").click()')
        wait_until(lambda: listed(browser, "talk/plot.png"))
        opened = browser.execute_script(BOXES)
        assert opened["position"] == "absolute" and opened["workspace"] == before["workspace"]
        browser.execute_script('document.querySelector(\'.files-entry[title="talk/plot.png"]\').click()')
        wait_until(lambda: browser.execute_script('return document.querySelector(".files-preview img") !== null'))
        assert browser.execute_script(BOXES)["open"] is False
        assert browser.execute_script('return localStorage.getItem("htmlMcpFilesPanel")') == "0"
