"""The panes arranged in Settings on the HTML review page: on a wide screen in landscape the Layout
picture draws Files, Preview, Source and Comments as boxes in columns, a box moved there lays the
page's panes out the same way in every view, and Reset gives back the page's own layout. Any other
screen keeps the page's own layout. The artifact's bar goes with the Preview, the deck's pages are
fitted to the Preview wherever it stands, and the slide show still covers the window."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import tests.test_files_browser as files_browser
from tests import chrome
from tests.chrome import not_in_safari
from tests.html_chrome import launch, needs_browser, needs_full_screen
from tests.test_comment_panel_browser import wait_until
from tests.test_files_browser import BOXES, listed, press, project_page

# The picture of the panes in Settings as the reader sees it: its boxes column by column from
# the left, each column's from the top, the box the keys are on, and whether the picture shows.
PICTURE = '''const boxes = [...document.querySelectorAll("#layout-arrange .arrange-box")].map((box) => {
  const r = box.getBoundingClientRect();
  return {pane: box.dataset.pane, left: Math.round(r.left), top: Math.round(r.top)};
}).sort((a, b) => a.left - b.left || a.top - b.top);
const columns = [];
for (const box of boxes) {
  const column = columns.find((other) => other.left === box.left);
  if (column) column.panes.push(box.pane);
  else columns.push({left: box.left, panes: [box.pane]});
}
return {columns: columns.map((column) => column.panes), focus: document.activeElement.dataset.pane ?? null,
  picture: document.querySelector("#layout-arrange").getClientRects().length > 0};'''
# The panes on the page as [left, top, width, height], those that show, by name, with the
# artifact's bar.
PANES = '''const out = {};
for (const [name, selector] of [["files", "#files-panel"], ["bar", ".workspace-toolbar"], ["preview", "#artifact-pane"],
                                ["source", "#source-pane"], ["comments", "#sidebar"]]) {
  const r = document.querySelector(selector).getBoundingClientRect();
  if (r.width > 0 && r.height > 0) out[name] = [r.left, r.top, r.width, r.height].map(Math.round);
}
return out;'''
# What an arrangement writes on the page: the layout's class and grid, the grips it adds, and
# the grid areas on the panes, which the page's own layout leaves to its stylesheet.
TRACES = '''const layout = document.querySelector(".layout");
return {arranged: layout.classList.contains("arranged"),
  grid: [layout.style.gridTemplateColumns, layout.style.gridTemplateRows, layout.style.gridTemplateAreas],
  grips: document.querySelectorAll(".arranged-grip").length,
  areas: [...document.querySelectorAll("#files-panel, #sidebar, #workspace > *")].map((pane) => pane.style.gridArea)};'''
NO_TRACES = {"arranged": False, "grid": ["", "", ""], "grips": 0, "areas": [""] * 6}
# The deck's first page fitted to the Preview: inside the frame's window, as far from its left
# edge as from its right, in a document the page has set up. One whose stylesheet has not come yet
# lies between two equal margins too, and none of the page's tools work in it.
PAGE_FITS = '''const frame = document.querySelector("#artifact-frame");
const page = frame.contentDocument?.querySelector("section.page");
if (!page || frame.contentDocument.documentElement.dataset.htmlMcpRevision === undefined) return false;
const box = page.getBoundingClientRect();
const right = frame.contentWindow.innerWidth - box.right;
return box.width > 100 && box.left >= 0 && right >= -1 && Math.abs(box.left - right) <= 2;'''
# Each box of the layout picture: its pane, whether its name starts inside it, and how a name
# too long for it ends.
NAMES_IN_BOXES = '''return [...document.querySelectorAll("#layout-arrange .arrange-box")].map((box) => {
  const range = document.createRange();
  range.selectNodeContents(box);
  const label = box.querySelector("span") ?? box;
  return [box.dataset.pane, range.getBoundingClientRect().left >= box.getBoundingClientRect().left + 1,
    getComputedStyle(label).textOverflow];
});'''
START = [["files"], ["preview"], ["source"], ["comments"]]


def assert_quiet_console(browser) -> None:
    """No error in the page's console. Safari's driver gives no console to read."""
    if chrome.KIND != "safari":
        assert browser.console_errors() == []


def open_settings(browser) -> None:
    """Settings open, with the accounts it lists. The page asks for those as it is loaded, and the
    dialog, held in the middle of the window, grows and moves up when they come."""
    browser.execute_script('document.querySelector("#settings-btn").click()')
    wait_until(lambda: browser.execute_script('''return fetch("/account").then((answer) => answer.json()).then(({can_share}) =>
      document.querySelector("#settings-dialog").open
        && (!can_share || document.querySelector("#share-place .share-people")?.childElementCount > 0));'''))


def close_settings(browser) -> None:
    browser.execute_script('document.querySelector("#settings-dialog").close()')


def show_split(browser) -> None:
    browser.execute_script('document.querySelector("[data-view=split]").click()')
    wait_until(lambda: "source" in browser.execute_script(PANES))


def open_files(browser) -> None:
    browser.execute_script('document.querySelector("#files-btn").click()')
    wait_until(lambda: listed(browser, "talk/slides.html"))


def press_on_box(browser, pane: str, key: str) -> None:
    """*key* pressed on the picture's box of *pane*, focused first. A box takes the focus only
    once Settings shows the picture, which a window just widened shows a frame later."""
    wait_until(lambda: browser.execute_script('''const box = document.querySelector(
        `#layout-arrange [data-pane="${arguments[0]}"]`);
      box.focus();
      return document.activeElement === box;''', script_args=[pane]))
    press(browser, key)


def comments_under_source(browser) -> dict:
    """The comment panel put under the Source by the keys in the picture, and the panes once the
    page has laid them out so."""
    open_settings(browser)
    press_on_box(browser, "comments", "ArrowLeft")
    wait_until(lambda: browser.execute_script(PICTURE)["columns"] == [["files"], ["preview"], ["source", "comments"]])
    close_settings(browser)
    return wait_until(lambda: (lambda now: now if now["comments"][1] > now["source"][1] else False)(
        browser.execute_script(PANES)))


@needs_browser
def test_a_box_moved_in_the_layout_picture_arranges_the_panes_and_stays_after_a_reload(tmp_path: Path) -> None:
    """On a wide screen Settings draws the panes as boxes in columns, as Split lays them out. The
    Comments box dragged onto the lower half of the Source box stacks the comment panel under the
    Source on the page, with the artifact's bar over the Preview and the deck's page fitted to it.
    The grip between the Preview and the Source shares their room by a drag, the deck's page
    fitted again once it ends, and the grip between the Source and the comment panel by the keys.
    The arrangement and its shares stay after a reload, and the comment panel's own button and
    the Files button still take their panes away and bring them back."""
    with project_page(tmp_path) as browser:
        show_split(browser)
        open_settings(browser)
        picture = wait_until(lambda: (lambda now: now if len(now["columns"]) == 4 else False)(
            browser.execute_script(PICTURE)))
        assert picture["columns"] == START and picture["picture"] is True

        boxes = browser.execute_script('''const box = (pane) => document.querySelector(
            `#layout-arrange [data-pane="${pane}"]`).getBoundingClientRect();
          const from = box("comments"), to = box("source");
          return [from.x + from.width / 2, from.y + from.height / 2, to.x + to.width / 2, to.y + to.height * 0.8];''')
        browser.actions("pointer", "mouse", {"pointerType": "mouse"}) \
            .pointer_move(boxes[0], boxes[1]).pause(50).pointer_down().pause(50) \
            .pointer_move(boxes[2], boxes[3], duration=300).pause(50).pointer_up().perform()
        picture = wait_until(lambda: (lambda now: now if len(now["columns"]) == 3 else False)(
            browser.execute_script(PICTURE)))
        assert picture["columns"] == [["files"], ["preview"], ["source", "comments"]]
        close_settings(browser)

        panes = wait_until(lambda: (lambda now: now if "comments" in now and now["comments"][1] > now["source"][1]
                                    else False)(browser.execute_script(PANES)))
        assert set(panes) == {"bar", "preview", "source", "comments"}
        assert panes["preview"][0] == 0 and panes["source"][0] > panes["preview"][2]
        bar, preview = panes["bar"], panes["preview"]
        assert [bar[0], bar[2], bar[1] + bar[3]] == [preview[0], preview[2], preview[1]]
        assert panes["comments"][0] == panes["source"][0] and panes["comments"][2] == panes["source"][2]
        assert panes["comments"][1] > panes["source"][1] + panes["source"][3]
        assert browser.execute_script(TRACES)["arranged"] is True
        wait_until(lambda: browser.execute_script(PAGE_FITS))
        browser.refresh()
        wait_until(lambda: browser.execute_script(PANES) == panes)

        # The grip between the Preview and the Source dragged 100px to the left, over the artifact.
        grip = browser.execute_script('const r = document.querySelector(\'.arranged-grip[aria-orientation="vertical"]\')'
                                      '.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2];')
        browser.actions("pointer", "mouse", {"pointerType": "mouse"}) \
            .pointer_move(grip[0], grip[1]).pointer_down() \
            .pointer_move(grip[0] - 100, grip[1], duration=300).pause(50).pointer_up().perform()
        panes = wait_until(lambda: (lambda now: now if abs(now["preview"][2] - (panes["preview"][2] - 100)) <= 2 else False)(
            browser.execute_script(PANES)))
        assert panes["source"][2] == panes["comments"][2] > panes["preview"][2]
        wait_until(lambda: browser.execute_script(PAGE_FITS))
        browser.refresh()
        wait_until(lambda: browser.execute_script(PANES) == panes)

        # The grip between the Source and the comment panel moves up by a key.
        browser.execute_script('document.querySelector(\'.arranged-grip[aria-orientation="horizontal"]\').dispatchEvent('
                               'new KeyboardEvent("keydown", {key: "ArrowUp", bubbles: true, cancelable: true}))')
        moved = wait_until(lambda: (lambda now: now if now["source"][3] < panes["source"][3] - 20 else False)(
            browser.execute_script(PANES)))
        assert moved["comments"][3] > panes["comments"][3] + 20
        browser.refresh()
        wait_until(lambda: browser.execute_script(PANES) == moved)

        # The comment panel's button and the Files button take their panes away and bring them back.
        browser.execute_script('document.querySelector("#sidebar-toggle-btn").click()')
        hidden = wait_until(lambda: (lambda now: now if "comments" not in now else False)(browser.execute_script(PANES)))
        assert hidden["source"][1] + hidden["source"][3] == hidden["preview"][1] + hidden["preview"][3]
        browser.execute_script('document.querySelector("#sidebar-toggle-btn").click()')
        wait_until(lambda: browser.execute_script(PANES) == moved)
        open_files(browser)
        opened = browser.execute_script(PANES)
        assert opened["files"][0] == 0 and opened["preview"][0] > opened["files"][2]
        assert opened["bar"][0] == opened["preview"][0] and opened["comments"][0] == opened["source"][0]
        wait_until(lambda: browser.execute_script(PAGE_FITS))
        assert_quiet_console(browser)


@needs_browser
def test_reset_gives_back_the_pages_own_layout_and_the_panels_kept_widths(tmp_path: Path) -> None:
    """A box moved in the picture lays the panes out anew: the panels take a column's share
    instead of their kept widths, and the grips between the columns stand in for their edges.
    Reset forgets the arrangement: the page is laid out as one never arranged, each panel as wide
    as it was kept and the Files panel's edge back, the Reset button off and the picture as Split
    lays the panes out, and so after a reload."""
    with project_page(tmp_path) as browser:
        browser.execute_script('localStorage.setItem("htmlMcpSidebarWidth", "500")')
        browser.refresh()
        show_split(browser)
        open_files(browser)
        own = wait_until(lambda: (lambda now: now if now["sidebar"][1] == 500 and now["files"][1] == 240 else False)(
            browser.execute_script(BOXES)))
        own_panes = browser.execute_script(PANES)
        edges = 'return ["#files-width-grip", "#sidebar-width-grip"].map((id) => document.querySelector(id).getClientRects().length > 0)'
        assert browser.execute_script(edges) == [True, True]

        open_settings(browser)
        assert browser.execute_script('return document.querySelector("#arrange-reset-btn").disabled') is True
        close_settings(browser)
        arranged = comments_under_source(browser)
        assert arranged["comments"][2] != 500 and arranged["files"][2] != 240
        assert browser.execute_script(edges) == [False, False]
        assert browser.execute_script(TRACES)["grips"] == 3

        open_settings(browser)
        browser.execute_script('document.querySelector("#arrange-reset-btn").click()')
        wait_until(lambda: browser.execute_script(BOXES) == own)
        assert browser.execute_script(PANES) == own_panes
        assert browser.execute_script(TRACES) == NO_TRACES
        assert browser.execute_script(edges) == [True, True]
        assert browser.execute_script('return [document.querySelector("#arrange-reset-btn").disabled,'
                                      ' localStorage.getItem("htmlMcpArrangement")]') == [True, None]
        assert browser.execute_script(PICTURE)["columns"] == START
        close_settings(browser)

        browser.refresh()
        wait_until(lambda: listed(browser, "talk/slides.html"))
        wait_until(lambda: browser.execute_script(BOXES) == own)
        assert browser.execute_script(TRACES) == NO_TRACES
        assert_quiet_console(browser)


@needs_browser
def test_a_narrow_or_upright_window_lays_the_page_out_as_before_and_a_wide_one_brings_the_arrangement_back(
        tmp_path: Path) -> None:
    """The arrangement applies only on a wide screen in landscape, where the Files panel is a
    column. Narrowed to 900px, upright at 960px wide, or on a phone, a page with a kept
    arrangement is laid out as one never arranged, with the Files panel over the artifact, and
    nothing of the arrangement is left on it. Wide again, the arrangement comes back."""
    with project_page(tmp_path) as browser:
        show_split(browser)
        open_files(browser)

        # The page never arranged, narrow, upright and on a phone: the comment panel beside the
        # workspace and Split's panes stacked, then the comment panel under the workspace and the
        # panes side by side, then both under each other, and the Files panel over the workspace
        # each time.
        sizes = {(900, 700): lambda boxes, panes: boxes["sidebar"][0] == boxes["workspace"][1]
                 and panes["source"][1] > panes["preview"][1],
                 (960, 1000): lambda boxes, panes: boxes["sidebar"][0] == 0
                 and panes["source"][0] > panes["preview"][0],
                 (500, 900): lambda boxes, panes: boxes["sidebar"][0] == 0
                 and panes["source"][1] > panes["preview"][1]}
        own = {}
        for (width, height), laid_out in sizes.items():
            browser.set_window_rect(width=width, height=height)
            # A narrow screen closes the Files panel once a file is chosen; it is open here.
            if not browser.execute_script(BOXES)["open"]:
                open_files(browser)
            own[width, height] = wait_until(lambda: (lambda now: now if laid_out(*now) else False)(
                (browser.execute_script(BOXES), browser.execute_script(PANES))))
            boxes = own[width, height][0]
            assert boxes["position"] == "absolute" and boxes["files"][0] == boxes["workspace"][0]

        browser.set_window_rect(width=1500, height=1000)
        arranged = comments_under_source(browser)
        traces = browser.execute_script(TRACES)
        assert traces["arranged"] is True and traces["grips"] == 3

        for (width, height), laid_out in own.items():
            browser.set_window_rect(width=width, height=height)
            wait_until(lambda: (browser.execute_script(BOXES), browser.execute_script(PANES)) == laid_out)
            assert browser.execute_script(TRACES) == NO_TRACES
            wait_until(lambda: browser.execute_script(PAGE_FITS))
            browser.set_window_rect(width=1500, height=1000)
            wait_until(lambda: browser.execute_script(PANES) == arranged)
            assert browser.execute_script(TRACES) == traces
            wait_until(lambda: browser.execute_script(PAGE_FITS))
        assert_quiet_console(browser)


@needs_browser
def test_the_layout_picture_is_in_settings_on_a_wide_screen(tmp_path: Path) -> None:
    """On a wide screen Settings starts with the picture of the panes, as wide as the form, every
    pane's name whole and Reset off while there is nothing to reset. A column too narrow for its
    pane's name ends the name in an ellipsis. Upright, the picture leaves Settings, and comes back
    in landscape."""
    with project_page(tmp_path) as browser:
        open_settings(browser)
        picture = wait_until(lambda: (lambda now: now if now["columns"] else False)(browser.execute_script(PICTURE)))
        assert picture["columns"] == START and picture["picture"] is True
        assert browser.execute_script('return [...document.querySelectorAll("#settings-form h4")]'
                                      '.filter((h) => h.getClientRects().length).map((h) => h.textContent)') \
            == ["Layout", "Theme", "Text size of the top bar, panels and dialogs", "Send a comment with",
                "Shortcut letters on a comment's buttons", "Editor cursor position"] \
            + ["Share"] * sys.platform.startswith("linux")
        assert "The arrow keys move a focused box between columns and up or down its stack." in \
            browser.execute_script('return document.querySelector("#layout-hint").textContent')
        assert browser.execute_script('''
          const frame = document.querySelector("#layout-arrange").getBoundingClientRect();
          const hint = document.querySelector("#layout-hint").getBoundingClientRect();
          return [Math.round(frame.left - hint.left), Math.round(frame.right - hint.right)];''') == [0, 0]
        assert browser.execute_script(NAMES_IN_BOXES) == [
            [pane, True, "ellipsis"] for pane in ("files", "preview", "source", "comments")]
        assert browser.execute_script('return document.querySelector("#arrange-reset-btn").disabled') is True

        browser.set_window_rect(width=960, height=1000)
        wait_until(lambda: browser.execute_script(PICTURE)["picture"] is False)
        assert browser.execute_script(TRACES) == NO_TRACES
        browser.set_window_rect(width=1500, height=1000)
        wait_until(lambda: browser.execute_script(PICTURE)["picture"] is True)

        # A column narrowed below its pane's name ends the name in an ellipsis.
        browser.execute_script('localStorage.setItem("htmlMcpArrangement", JSON.stringify(arguments[0]))', script_args=[[
            {"panes": ["files"], "width": 0.14, "heights": [1]},
            {"panes": ["preview"], "width": 0.4, "heights": [1]},
            {"panes": ["source"], "width": 0.4, "heights": [1]},
            {"panes": ["comments"], "width": 0.06, "heights": [1]}]])
        browser.refresh()
        open_settings(browser)
        wait_until(lambda: browser.execute_script(PICTURE)["picture"] is True)
        assert browser.execute_script('const name = document.querySelector(\'#layout-arrange [data-pane="comments"] span\');'
                                      ' return name.scrollWidth > name.clientWidth')
        assert browser.execute_script(NAMES_IN_BOXES)[-1] == ["comments", True, "ellipsis"]
        assert browser.execute_script('return document.querySelector("#arrange-reset-btn").disabled') is False
        assert_quiet_console(browser)


@needs_browser
def test_the_arrow_keys_move_a_focused_box_in_the_layout_picture(tmp_path: Path) -> None:
    """Up and down move the focused box within its stack, left and right to the bottom of the
    next column, or at the edge into a column of its own, and the box keeps the keys. A key that
    cannot move the box keeps nothing, and the page stays as it was."""
    with project_page(tmp_path) as browser:
        open_settings(browser)
        wait_until(lambda: browser.execute_script(PICTURE)["columns"] == START)

        press_on_box(browser, "preview", "ArrowUp")
        press_on_box(browser, "files", "ArrowLeft")
        press_on_box(browser, "comments", "ArrowRight")
        assert browser.execute_script(PICTURE)["columns"] == START
        assert browser.execute_script('return localStorage.getItem("htmlMcpArrangement")') is None
        assert browser.execute_script(TRACES) == NO_TRACES

        steps = [
            ("comments", "ArrowLeft", [["files"], ["preview"], ["source", "comments"]]),
            ("comments", "ArrowUp", [["files"], ["preview"], ["comments", "source"]]),
            ("comments", "ArrowUp", [["files"], ["preview"], ["comments", "source"]]),
            ("comments", "ArrowDown", [["files"], ["preview"], ["source", "comments"]]),
            ("comments", "ArrowRight", [["files"], ["preview"], ["source"], ["comments"]]),
            ("comments", "ArrowRight", [["files"], ["preview"], ["source"], ["comments"]]),
            ("source", "ArrowLeft", [["files"], ["preview", "source"], ["comments"]]),
            ("source", "ArrowLeft", [["files", "source"], ["preview"], ["comments"]]),
            ("source", "ArrowLeft", [["source"], ["files"], ["preview"], ["comments"]]),
        ]
        for pane, key, columns in steps:
            if browser.execute_script(PICTURE)["focus"] == pane:
                press(browser, key)
            else:
                press_on_box(browser, pane, key)
            assert browser.execute_script(PICTURE) == {"columns": columns, "focus": pane, "picture": True}
        assert browser.execute_script('return document.activeElement.getAttribute("aria-label")') == "Source, column 1 of 4"
        assert browser.execute_script(TRACES)["arranged"] is True
        assert_quiet_console(browser)


@needs_browser
@pytest.mark.parametrize("full_screen", [True, False], ids=["full-screen", "over-the-page"])
def test_the_slide_show_of_an_arranged_page_covers_the_window_and_gives_the_panes_back(
        tmp_path: Path, monkeypatch, full_screen: bool) -> None:
    """The artifact's pane is a cell of the arranged grid, with the artifact's bar above it. In
    the slide show it covers the whole window all the same, in full screen and, where the browser
    has none, over the page, and Exit puts it back in its cell with the deck fitted again."""
    if full_screen:
        needs_full_screen()
    else:
        monkeypatch.setattr(files_browser, "launch", lambda: launch(fullscreen=False))
    with project_page(tmp_path) as browser:
        show_split(browser)
        arranged = comments_under_source(browser)
        wait_until(lambda: browser.execute_script(PAGE_FITS))
        shown = """
          const pane = document.querySelector("#artifact-pane").getBoundingClientRect();
          const doc = document.querySelector("#artifact-frame").contentDocument.documentElement;
          return {show: doc.hasAttribute("data-html-mcp-presentation"),
                  covers: pane.left === 0 && pane.top === 0 && pane.width === innerWidth
                    && pane.height === innerHeight};
        """
        # Full screen is granted to a press of the reader's, which a script's click is not.
        browser.find_element("css selector", "#fullscreen-btn").click()
        wait_until(lambda: browser.execute_script(shown) == {"show": True, "covers": True})
        if full_screen:
            browser.execute_script('document.exitFullscreen()')
        else:
            browser.execute_script('document.querySelector("#presentation-exit-btn").click()')
        wait_until(lambda: browser.execute_script(shown) == {"show": False, "covers": False})
        wait_until(lambda: browser.execute_script(PANES) == arranged)
        wait_until(lambda: browser.execute_script(PAGE_FITS))
        assert_quiet_console(browser)


@needs_browser
@not_in_safari("its pointer cannot be made a finger")
def test_on_a_touch_screen_the_view_tabs_stay_in_the_top_bar_while_the_panes_are_arranged(tmp_path: Path,
                                                                                          monkeypatch) -> None:
    """On a touch screen the view tabs sit in the artifact's bar, which goes away in the Source.
    While the panes are arranged the bar goes with the Preview, so the tabs stay in the top bar,
    the Source keeps them in reach, and Reset puts them back in the artifact's bar."""
    monkeypatch.setattr(files_browser, "launch", lambda: launch(touch=True))
    where = 'return document.querySelector(".view-tabs").parentElement.className'
    with project_page(tmp_path) as browser:
        assert browser.execute_script('return matchMedia("(pointer: coarse)").matches') is True
        assert browser.execute_script(where) == "workspace-toolbar"
        show_split(browser)
        comments_under_source(browser)
        assert browser.execute_script(where) == "topbar"
        browser.execute_script('document.querySelector("[data-view=source]").click()')
        panes = wait_until(lambda: (lambda now: now if "preview" not in now else False)(browser.execute_script(PANES)))
        assert "bar" not in panes and panes["source"][0] == 0
        assert browser.execute_script('return document.querySelector("[data-view=preview]").getClientRects().length') > 0
        browser.execute_script('document.querySelector("[data-view=preview]").click()')
        wait_until(lambda: "preview" in browser.execute_script(PANES))
        open_settings(browser)
        browser.execute_script('document.querySelector("#arrange-reset-btn").click()')
        close_settings(browser)
        wait_until(lambda: browser.execute_script(where) == "workspace-toolbar")
        assert_quiet_console(browser)


@needs_browser
def test_the_box_tool_draws_on_a_page_of_the_arranged_preview(tmp_path: Path) -> None:
    """With the panes arranged and the Files panel open beside the Preview, the box tool in the
    artifact's bar still turns a drag on a page into a box to comment on, at the place dragged."""
    with project_page(tmp_path) as browser:
        show_split(browser)
        open_files(browser)
        comments_under_source(browser)
        wait_until(lambda: browser.execute_script(PAGE_FITS))
        page = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const page = frame.contentDocument.querySelector("main.pages > section.page");
          const outer = frame.getBoundingClientRect();
          const rect = page.getBoundingClientRect();
          return [outer.left + rect.left, outer.top + rect.top, rect.width / page.offsetWidth];
        ''')
        assert page[0] > browser.execute_script(PANES)["files"][2]

        def at(x, y):
            return int(page[0] + x * page[2]), int(page[1] + y * page[2])

        browser.find_element("css selector", "#area-btn").click()
        start, end = at(30, 40), at(430, 240)
        browser.actions("pointer", "mouse", {"pointerType": "mouse"}) \
            .pointer_move(*start).pointer_down() \
            .pointer_move(end[0], end[1], duration=300).pointer_up().perform()
        wait_until(lambda: browser.execute_script('return document.querySelector("#compose-dialog").open'))
        assert browser.execute_script(
            'return document.querySelector("#compose-anchor").textContent') == "A box on page 1: First"
        assert_quiet_console(browser)
