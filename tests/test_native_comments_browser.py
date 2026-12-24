"""Comments on the words of a received Word or Hangul file while its editor shows: words chosen in
the editor become a comment on the same words of the page Read shows, a comment opens at its words
in the editor, and the agent is called and answered as on any artifact."""
from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.mcp_contract import agent_anchor  # noqa: E402
from tests.chrome import SHIFT  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received import entries, hangul_sample, hard_docx, hard_hwpx, word_docx  # noqa: E402
from tests.test_comment_panel_browser import wait_until  # noqa: E402
from tests.test_native_browser import (  # noqa: E402
    BAND, FORMATS, HANDLES, INNER, MAIN, Page, batch, letter, received)
from tests.test_received_save import parts_of, zipped  # noqa: E402

pytestmark = [needs_browser, needs_editors]
END, LEFT, HOME, DOWN, RIGHT = "\ue010", "\ue012", "\ue011", "\ue015", "\ue014"
#: The words the tests choose: how many characters stand after them in their line, the line's words
#: and number to click it by, the words, and the block's ref.
CHOSEN = {"hwpx": (0, None, 2, "예산 검토", "b2"), "docx": (1, "A centred paragraph", 2, "budget", "b2")}
SELECTED = "return !document.querySelector('#native-selection').classList.contains('hidden')"


@pytest.fixture(params=FORMATS)
def fmt(request) -> str:
    return request.param


def keys(page: Page, *pressed: str, held: str | None = None) -> None:
    actions = page.browser.actions("key", "keyboard")
    if held:
        actions.key_down(held)
    for key in pressed:
        actions.key_down(key).key_up(key).pause(15)
    if held:
        actions.key_up(held)
    actions.perform()


def choose(page: Page, fmt: str) -> str:
    """Select the words in the editor by the keys."""
    after, line, number, words, _ = CHOSEN[fmt]
    page.run("""if (window.chosen === undefined) window.addEventListener('message', (event) => {
      if (event.data?.type === 'selection') window.chosen = event.data.quote; });
      window.chosen = null;""")
    time.sleep(0.6)  # apart from a click before, or the two are a double click
    page.click(fmt, line, number)
    keys(page, END, *[LEFT] * after)
    keys(page, *[LEFT] * len(words), held=SHIFT)
    wait_until(lambda: page.run("return window.chosen") == words and page.run(SELECTED))
    return words


def comment(page: Page, text: str = "Is this right?") -> dict:
    """The comment made by the button beside the words now chosen."""
    page.press("#native-comment-btn")
    wait_until(lambda: page.run("return document.querySelector('#compose-dialog')?.open === true"), 40)
    page.run("const box = document.querySelector('#compose-text'); box.value = arguments[0];"
             "box.dispatchEvent(new Event('input', {bubbles: true}))", text)
    page.run("document.querySelector('#compose-form').requestSubmit()")
    made = wait_until(lambda: next((made for made in stored(page) if made["thread"][0]["text"] == text), None))
    wait_until(lambda: made["id"] in page.run("return document.querySelector('#comments-list').textContent")
               and not page.run("return document.querySelector('#compose-dialog').open"))
    return made


def stored(page: Page) -> list[dict]:
    with urllib.request.urlopen(f"{page.base}/artifacts/Letter/comments") as reply:
        said = json.loads(reply.read())
    return said["comments"] if isinstance(said, dict) else said


def test_a_selection_in_the_editor_becomes_a_comment(tmp_path: Path, fmt: str) -> None:
    """Catches: a comment on other words than those chosen, or on the page as it was before what was
    just typed; one whose place Read does not find, or Read makes another anchor for."""
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt, CHOSEN[fmt][1], CHOSEN[fmt][2])
        keys(page, HOME)
        page.type("햔")
        words = choose(page, fmt)
        made = comment(page)
        assert made["anchor"]["kind"] == "text" and made["anchor"]["quote"] == words
        assert "햔" in made["anchor"]["prefix"] and "햔" in page.text()
        assert not page.run(SELECTED)

        page.press("#native-switch [data-native-view=read]")
        mark = """const doc = document.querySelector('#artifact-frame').contentDocument;
          const mark = doc.querySelector('.html-mcp-highlight');
          if (!mark || document.querySelector('#native-switch .active').textContent !== 'Read') return null;
          const box = mark.getBoundingClientRect();
          return doc.elementsFromPoint(box.left + 3, box.top + 3).map((part) => part.closest('p')?.textContent).find(Boolean)"""
        assert words in wait_until(lambda: page.run(mark))
        assert page.run("return document.querySelectorAll('#comments-list .stale').length") == 0
        # The same words selected in Read give the same anchor. The watcher counts the page poured
        # for a revision as a change of its own a moment later, which would take the selection away.
        time.sleep(1.5)
        page.run("""const doc = document.querySelector('#artifact-frame').contentDocument;
          const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
          const [first, last] = [arguments[0].split(' ')[0], arguments[0].split(' ').pop()];
          const nodes = []; while (walker.nextNode()) nodes.push(walker.currentNode);
          const start = nodes.find((node) => node.nodeValue.includes(first));
          const end = nodes.slice(nodes.indexOf(start)).find((node) => node.nodeValue.includes(last));
          doc.defaultView.getSelection().setBaseAndExtent(start, start.nodeValue.indexOf(first),
            end, end.nodeValue.indexOf(last) + last.length);""", words)
        wait_until(lambda: page.run("return !document.querySelector('#selection-menu').classList.contains('hidden')"))
        page.press("#selection-comment-btn")
        wait_until(lambda: page.run("return document.querySelector('#compose-dialog').open"))
        page.run("""const box = document.querySelector('#compose-text'); box.value = 'From Read';
          box.dispatchEvent(new Event('input', {bubbles: true}));
          document.querySelector('#compose-form').requestSubmit()""")
        read = wait_until(lambda: next((one for one in stored(page) if one["thread"][0]["text"] == "From Read"), None))
        # Edit's comment has the block it was chosen in besides, which Read's has no need of.
        assert {**read["anchor"], "block": CHOSEN[fmt][4]} == made["anchor"]


def test_a_repeated_word_is_commented_on_where_it_was_chosen(tmp_path: Path) -> None:
    """Catches: the first of two like words taken for the one chosen."""
    line = "<w:p><w:r><w:t>{}</w:t></w:r></w:p>".format
    data = word_docx("".join(map(line, ("The total", "One between", "The total", "Closing words"))))
    with received(tmp_path, ("Letter.docx", data)) as page:
        page.click("docx", "Closing words")
        keys(page, "\ue013", END)
        keys(page, *[LEFT] * 5, held=SHIFT)
        wait_until(lambda: page.run(SELECTED))
        anchor = comment(page)["anchor"]
        assert anchor["quote"] == "total" and anchor["prefix"].split() == "The total One between The".split()


@pytest.mark.parametrize("data", [hard_hwpx, hard_docx], ids=FORMATS)
def test_opening_a_comment_shows_its_words_in_the_editor(tmp_path: Path, data) -> None:
    """A report of many pages. Catches: an editor left where it was; the keys taken from the list."""
    fmt = "hwpx" if data is hard_hwpx else "docx"
    with received(tmp_path, (f"Letter.{fmt}", data())) as page:
        # A comment written in Read, near the end.
        page.press("#native-switch [data-native-view=read]")
        words, number = wait_until(lambda: page.run("""const doc = document.querySelector('#artifact-frame').contentDocument;
          const lines = [...doc.querySelectorAll('.page-body p[data-block]')].filter((line) => line.textContent.trim().length > 20
            && !line.closest('table'));
          const line = lines[lines.length - 3];
          const walker = doc.createTreeWalker(line, NodeFilter.SHOW_TEXT);
          const nodes = []; while (walker.nextNode()) if (!walker.currentNode.parentElement.closest('[data-label]')) nodes.push(walker.currentNode);
          line.scrollIntoView();
          doc.defaultView.getSelection().setBaseAndExtent(nodes[0], 0, nodes.at(-1), nodes.at(-1).nodeValue.length);
          return [line.textContent, line.dataset.block]"""), 60)
        wait_until(lambda: page.run("return !document.querySelector('#selection-menu').classList.contains('hidden')"))
        page.press("#selection-comment-btn")
        page.run("""const box = document.querySelector('#compose-text'); box.value = 'Look here';
          document.querySelector('#compose-form').requestSubmit()""")
        wait_until(lambda: stored(page))
        page.press("#native-switch [data-native-view=edit]")
        page.opened()
        top = INNER + """return Math.max(...[...inner.document.querySelectorAll('*')].map((part) => part.scrollTop))"""
        assert page.run(top) == 0
        page.run("window.sent = []; document.querySelector('#native-frame').contentWindow"
                 ".addEventListener('message', (event) => window.sent.push(event.data));")
        page.run("document.querySelector('#comments-list .cmt .cmt-head').click()")
        wait_until(lambda: page.run(top) > 3000, 30)
        shown = [sent for sent in page.run("return window.sent") if sent["type"] == "view"]
        # The report says the same in many paragraphs: the one the comment is on is shown.
        assert [sent["block"] for sent in shown] == [f"b{number}"], words
        assert page.run("return document.activeElement.id") == "comments-list"
        assert page.run(BAND) == ""


def test_call_agent_reaches_the_agent(tmp_path: Path, fmt: str) -> None:
    """Catches: a press on an artifact edited in place lost, or a thread the agent does not get."""
    from html_mcp_web.mcp_client import ProjectBinding
    from html_mcp_web.mcp_server import create_server

    with received(tmp_path, letter(fmt)) as page:
        words = choose(page, fmt)
        made = comment(page)
        page.press("#call-agent-btn")
        wait_until(lambda: page.shared.review.review.queued)
        binding = ProjectBinding(tmp_path)
        try:
            reply = asyncio.run(create_server(binding).call_tool("read_comments", {"artifact": "Letter", "new": True}))
        finally:
            binding.stop()
        given = json.loads(reply[0].text)["comments"]
        assert [one["id"] for one in given] == [made["id"]] and words in json.dumps(given, ensure_ascii=False)


#: A cell to click, by its words in Word and its place on the Hangul canvas, the cell the agent sets,
#: and the widths the received file gives the table.
CELLS = {"hwpx": ((None, 5.2, 148), "t5.r2.c1", '<hp:sz width="42520"'),
         "docx": (("D",), "t11.r2.c1", '<w:gridCol w:w="4000"/><w:gridCol w:w="4000"/>')}


@pytest.mark.parametrize("fmt", ["docx", "hwpx"])
def test_typing_in_a_cell_survives_an_agent_batch_on_the_table(tmp_path: Path, fmt: str) -> None:
    """Hangul composed into a cell, and the agent's set_cell on another before the pause is over.
    Catches: either lost; the table given the widths the editor counts."""
    place, cell, widths = CELLS[fmt]
    with received(tmp_path, letter(fmt)) as page:
        page.click(fmt, *place)
        page.type("햔귤")
        if fmt == "docx":  # the studio draws on a canvas
            wait_until(lambda: "햔귤" in page.run(INNER + "return inner.document.body.innerText"), 5)
        with page.reloading():
            batch(page, [{"op": "set_cell", "cell": cell, "text": "새낱말"}])
        assert "햔귤" in page.text() and "새낱말" in page.text()
        xml = entries(page.file())[MAIN[fmt]][1].decode("utf-8")
        assert widths in xml
        table = xml[xml.index("<hp:tbl" if fmt == "hwpx" else "<w:tbl>"):]
        assert "햔귤" in table and "새낱말" in table


@pytest.mark.parametrize("fmt, line, quote", [
    ("docx", "Name: 홍길동", "Name: 홍길동 Class: 나2026년 12월 1일"), ("hwpx", "성명:", "성명:")])
def test_a_line_with_a_field_is_commented_on(tmp_path: Path, fmt: str, line: str, quote: str) -> None:
    """Catches: no comment to be made on words with a checkbox or a field's hint among them, which the
    page draws where the editor has a character."""
    with received(tmp_path, letter(fmt)) as page:
        page.run("""window.addEventListener('message', (event) => {
          if (event.data?.type === 'selection') window.chosen = event.data.quote; });""")
        # In Word, End takes the paragraph's mark too, and Down goes from there past the next line.
        page.click(fmt, "A centred paragraph" if fmt == "docx" else None)
        for _ in range(12):
            keys(page, HOME)
            keys(page, END, held=SHIFT)
            time.sleep(0.4)
            if (page.run("return window.chosen") or "").startswith(line):
                break
            keys(page, DOWN)
        made = comment(page)["anchor"]
        assert " ".join(made["quote"].split()) == quote


def test_words_the_editor_cannot_name_are_commented_on_by_their_paragraph(tmp_path: Path) -> None:
    """Words chosen in a footnote, which the editor does not name. Catches: no comment to be made there;
    one that does not say it is on the paragraph, to the reader or to the agent."""
    with received(tmp_path, letter("hwpx")) as page:
        page.run(HANDLES["hwpx"] + """input.cursor.enterFootnoteMode(0, 7, 0, 0, 0); input.cursor.setFnAnchor();
          input.cursor.setFnCursorPosition(0, 5);""")
        wait_until(lambda: page.run(SELECTED))
        page.press("#native-comment-btn")
        wait_until(lambda: page.run("return document.querySelector('#compose-dialog')?.open === true"), 40)
        assert page.run("return document.querySelector('#compose-dialog').textContent").count(
            "The paragraph: 각주가 있는 문단") == 1
        page.run("document.querySelector('#compose-text').value = 'Is this right?';"
                 "document.querySelector('#compose-form').requestSubmit()")
        made = wait_until(lambda: stored(page))[0]["anchor"]
        assert made["quote"].startswith("각주가 있는 문단") and made["block"] == "b7" and made["exact"] is False
        assert "paragraph" in wait_until(lambda: page.run("return document.querySelector('#comments-list .cmt')?.textContent"))
        assert agent_anchor(made)["on"] == "the whole paragraph"


def test_a_comment_whose_words_are_gone_opens_at_its_paragraph(tmp_path: Path, fmt: str) -> None:
    """Catches: nothing shown for a comment whose words were changed since, though its paragraph is
    there; the reader not told that the words are gone."""
    with received(tmp_path, letter(fmt)) as page:
        words = choose(page, fmt)
        made = comment(page)
        block = CHOSEN[fmt][4]
        assert made["anchor"]["block"] == block and "exact" not in made["anchor"]
        assert "block" not in agent_anchor(made["anchor"])  # a ref of one revision, which moves
        with page.reloading():
            batch(page, [{"op": "replace_text", "block": block, "find": words, "with": "새낱말"}])
        page.run("window.sent = []; document.querySelector('#native-frame').contentWindow"
                 ".addEventListener('message', (event) => window.sent.push(event.data));")
        page.run("document.querySelector('#comments-list .cmt .cmt-head').click()")
        wait_until(lambda: page.run(BAND) == "The words of this comment are not in the file any more. "
                                             "The paragraph now at their place is shown.", 30)
        assert [sent["block"] for sent in page.run("return window.sent") if sent["type"] == "view"] == [block]


def test_a_word_gone_from_its_place_is_not_shown_elsewhere(tmp_path: Path) -> None:
    """Review 1b, 4. Catches: a comment whose word the agent took out opened at the same word in another
    paragraph, with nothing said, where Read shows it as gone."""
    line = "<w:p><w:r><w:t>{}</w:t></w:r></w:p>".format
    data = word_docx("".join(map(line, ("Opening words", "Please check the budget", "One between",
                                        "Last year the budget was cut", "Closing words"))))
    with received(tmp_path, ("Letter.docx", data)) as page:
        page.click("docx", "Please check")
        keys(page, END)
        keys(page, *[LEFT] * 6, held=SHIFT)
        wait_until(lambda: page.run(SELECTED))
        made = comment(page)["anchor"]
        assert (made["quote"], made["block"]) == ("budget", "b1")
        with page.reloading():
            batch(page, [{"op": "replace_text", "block": "b1", "find": "Please check the budget", "with": "Nothing to do"}])
        page.run("window.sent = []; document.querySelector('#native-frame').contentWindow"
                 ".addEventListener('message', (event) => window.sent.push(event.data));")
        page.run("document.querySelector('#comments-list .cmt .cmt-head').click()")
        wait_until(lambda: page.run(BAND) == "The words of this comment are not in the file any more. "
                                             "The paragraph now at their place is shown.", 30)
        assert [sent["block"] for sent in page.run("return window.sent") if sent["type"] == "view"] == ["b1"]


def zeros() -> bytes:
    """A table of 14 rows and 4 columns, every cell "0", the first of its column 1 three rows high."""
    def cell(row: int, column: int) -> str:
        merge = "" if column != 1 or row > 2 else '<w:vMerge w:val="restart"/>' if row == 0 else "<w:vMerge/>"
        text = "" if merge == "<w:vMerge/>" else "<w:r><w:t>0</w:t></w:r>"
        return f'<w:tc><w:tcPr><w:tcW w:w="2000" w:type="dxa"/>{merge}</w:tcPr><w:p>{text}</w:p></w:tc>'
    column = '<w:gridCol w:w="2000"/>'
    rows = "".join(f"<w:tr>{''.join(cell(row, column) for column in range(4))}</w:tr>" for row in range(14))
    return word_docx("<w:p><w:r><w:t>Before</w:t></w:r></w:p><w:tbl><w:tblPr/><w:tblGrid>"
                     f"{column * 4}</w:tblGrid>{rows}</w:tbl>"
                     "<w:p><w:r><w:t>0, then 0</w:t></w:r></w:p>")


def nulls() -> bytes:
    """The Hangul sample, every cell of whose table with words has "0"; its second row starts with a merged cell."""
    data = hangul_sample()
    part = MAIN["hwpx"]
    text = entries(data)[part][1].decode("utf-8")
    start, end = text.index("<hp:tbl"), text.index("</hp:tbl>")
    table = re.sub(r"<hp:t>[^<]+</hp:t>", "<hp:t>0</hp:t>", text[start:end])
    return zipped({**parts_of(data), part: (text[:start] + table + text[end:]).encode("utf-8")})


@pytest.mark.parametrize("name, data, row, column, shown", [
    ("Letter.docx", zeros, 1, 2, 1), ("Letter.docx", zeros, 8, 2, 2), ("Letter.docx", zeros, 11, 3, 3),
    ("Letter.hwpx", nulls, 1, 2, 1), ("Letter.hwpx", nulls, 2, 1, 1)])
def test_a_comment_on_one_of_many_like_cells_is_on_that_cell(
        tmp_path: Path, name: str, data, row: int, column: int, shown: int) -> None:
    """Review 1b, 5. Catches: the comment on another cell of the same words, for the reader in Read and
    for the agent; a cell beside or under a merged one counted as the page's cells are (*shown*)."""
    fmt = name.rsplit(".", 1)[1]
    with received(tmp_path, (name, data())) as page:
        ref = f"t{'1' if fmt == 'docx' else '5'}.r{row}.c{column}.p0"
        page.run("""document.querySelector('#native-frame').contentWindow.postMessage(
          {type: 'find', quote: '0', prefix: '', suffix: '', block: arguments[0]}, location.origin)""", ref)
        time.sleep(0.5)
        page.run("document.querySelector('#native-frame').contentWindow.focus();"
                 + HANDLES[fmt] + {"docx": "editor.focus()", "hwpx": "input.focus()"}[fmt])
        keys(page, HOME)
        time.sleep(1)  # the editor tells of a selection that is another than the last it saw
        keys(page, RIGHT, held=SHIFT)
        wait_until(lambda: page.run(SELECTED))
        made = comment(page)["anchor"]
        assert (made["quote"], made["block"]) == ("0", ref) and "exact" not in made
        assert page.run("""let node = document.querySelector('#artifact-frame').contentDocument.body;
          for (const at of arguments[0]) node = node.childNodes[at];
          const cell = node.parentElement.closest('td'); return [cell.parentElement.rowIndex, cell.cellIndex]""",
                        made["start"]["path"]) == [row, shown]


def test_words_two_places_have_alike_are_commented_on_by_their_paragraph(tmp_path: Path) -> None:
    """Review 1b, 5. Catches: one of two places that nothing tells apart taken without a word."""
    text = "ab " * 60
    with received(tmp_path, ("Letter.docx", word_docx(f"<w:p><w:r><w:t>{text.strip()}</w:t></w:r></w:p>"))) as page:
        page.click("docx", "ab ab")
        keys(page, HOME)  # of the second line, which the middle of the paragraph is in
        keys(page, *[RIGHT] * 2, held=SHIFT)
        wait_until(lambda: page.run(SELECTED))
        made = comment(page)["anchor"]
        assert made["exact"] is False and made["block"] == "b0" and made["quote"].startswith("ab ab ab")
