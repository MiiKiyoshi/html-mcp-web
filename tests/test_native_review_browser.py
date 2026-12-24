"""The Changes panel of a received Word or Hangul file on the review page, in a browser: the file's tracked
changes, the agent's proposals and the comments in the file listed, decided, answered and undone there,
beside what the owner is typing, and the copy for sending."""
from __future__ import annotations

import io
import json
import re
import time
import urllib.request
import zipfile
from functools import partial
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.shared import accounts  # noqa: E402
from tests.chrome import KIND, not_in_safari  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received import hangul_sample, review_docx, tracked_hwpx, word_docx  # noqa: E402
from tests.test_comment_panel_browser import wait_until  # noqa: E402
from tests.test_native_browser import (  # noqa: E402
    BAND, COPY, EDIT, HELD, INNER, SHOWN, STRUCK, WRAP, Page, batch, refuse)
from tests.test_native_browser import received as opened_as_told  # noqa: E402
from tests.test_native_review import KIM, LEE, with_part  # noqa: E402
from tests.test_received_save import parts_of as received_parts  # noqa: E402

pytestmark = [needs_browser, needs_editors]
received = partial(opened_as_told, told=False)
OWNER = accounts.name_of(accounts.owner())
REVIEWED = {"docx": review_docx, "hwpx": tracked_hwpx}
#: A paragraph without a change: words to click it by in Word, its line in the Hangul sample.
FREE = {"docx": ("마지막 문단이다", 0), "hwpx": (None, 2)}

COUNT = """const button = document.querySelector('#native-review-btn');
  return button.hidden ? 0 : Number(button.querySelector('.tab-count').textContent)"""
# Each change listed: its words, struck out and new, and its buttons.
ROWS = """return [...document.querySelectorAll('.native-change')].map((row) => ({
  before: row.querySelector('del')?.textContent ?? '', after: row.querySelector('ins')?.textContent ?? '',
  text: row.textContent, buttons: [...row.querySelectorAll('button')].map((button) => button.textContent)}))"""
SAID = "return document.querySelector('#native-review-said').textContent"
IDLE = """return document.querySelector('#native-review-btn') !== null
  && !document.querySelector('#tab-changes').classList.contains('busy')"""
COMMENTS = """return [...document.querySelectorAll('.native-file-comment')].map((row) => ({
  quote: row.querySelector('blockquote')?.textContent ?? '',
  said: [...row.querySelectorAll('.native-said')].map((entry) => entry.textContent),
  buttons: [...row.querySelectorAll('button')].map((button) => button.textContent)}))"""


@pytest.fixture(params=["docx", "hwpx"])
def fmt(request) -> str:
    return request.param


def listed(page: Page, count: int) -> list[dict]:
    """The panel opened from the bar, once it lists *count* changes."""
    wait_until(lambda: page.run(COUNT) == count, 60)
    page.press("#native-review-btn")
    assert page.run("return document.querySelector('#tab-changes').getBoundingClientRect().height > 100")
    return page.run(ROWS)


def on_row(page: Page, words: str, button: str) -> None:
    """The real mouse on a button of the change that shows *words*: it takes the focus from the editor."""
    place = page.run("""const [words, name] = arguments;
      const row = [...document.querySelectorAll('.native-change, .native-file-comment')].find((row) => row.textContent.includes(words));
      const button = [...row.querySelectorAll('button')].find((button) => button.textContent === name);
      button.scrollIntoView({block: 'nearest'});
      const box = button.getBoundingClientRect(); return {x: box.left + box.width / 2, y: box.top + box.height / 2};""", words, button)
    page.browser.actions("pointer", "mouse", {"pointerType": "mouse"}) \
        .pointer_move(place["x"], place["y"]).pointer_down().pointer_up().perform()


def decided(page: Page, count: int) -> None:
    """Wait until the panel lists *count* changes and nothing is on its way."""
    wait_until(lambda: len(page.run(ROWS)) == count and page.run(IDLE), 60)


def in_editor(page: Page, fmt: str) -> str:
    """The words the editor holds: Word's pages, the Hangul studio's second paragraph."""
    if fmt == "docx":
        return page.run(INNER + "return inner.document.querySelector('.docx-pages')?.textContent ?? ''")
    return page.run(INNER + """try { return inner.rhwpStudio.plugins.deps.wasm.borrowDocumentHandle().getTextRange(0, 1, 0, 200); }
      catch { return ''; }""")


def xml(page: Page, fmt: str, alias: str = "Letter") -> str:
    name = "word/document.xml" if fmt == "docx" else "Contents/section0.xml"
    return zipfile.ZipFile(io.BytesIO(page.file(alias))).read(name).decode()


def review(page: Page) -> dict:
    with urllib.request.urlopen(f"{page.base}/artifacts/Letter/native/review", timeout=90) as reply:
        return json.loads(reply.read())


def asks(page: Page, answer: bool = True) -> None:
    page.run("window.asked = []; window.confirm = (words) => { window.asked.push(words); return arguments[0]; }"
             .replace("arguments[0]", str(answer).lower()))


def test_a_replacement_is_one_row_and_one_click(tmp_path: Path) -> None:
    """Catches: a deletion and its insertion decided one without the other; a row left after its decision."""
    with received(tmp_path, ("Letter.docx", review_docx())) as page:
        rows = listed(page, 7)
        assert [(row["before"], row["after"]) for row in rows].count(("연구", "산학 연구")) == 1
        assert not any("산학" in row["text"] and row["before"] != "연구" for row in rows)
        on_row(page, "산학 연구", "Accept")
        decided(page, 6)
        assert not any("산학" in row["text"] for row in page.run(ROWS)) and page.run(COUNT) == 6
        page.opened()
        assert "산학 연구 기반" in in_editor(page, "docx")
        assert not {'w:id="101"', 'w:id="102"'} & set(re.findall(r'w:id="\d+"', xml(page, "docx")))
        assert "산학 연구" in page.text() and page.revision() == 2
        page.browser.assert_quiet_console()


def test_typing_then_accepting_keeps_both(tmp_path: Path, fmt: str) -> None:
    """Catches: a syllable still being composed, or typed since the last save, lost to the decision; a
    decision on another change, as the save made the ids of the list those of an older revision."""
    with received(tmp_path, (f"Letter.{fmt}", REVIEWED[fmt]())) as page:
        count = len(listed(page, 7 if fmt == "docx" else 3))
        page.click(fmt, *FREE[fmt])
        page.type("햔")
        if KIND == "chrome":
            page.browser.driver.execute_cdp_cmd("Input.imeSetComposition", {"text": "귤", "selectionStart": 1, "selectionEnd": 1})
        else:
            page.type("귤")
        words = "산학 연구" if fmt == "docx" else "넣은말"
        on_row(page, words, "Accept")
        decided(page, count - 1)
        page.opened()
        if fmt == "docx":
            assert "햔귤" in in_editor(page, fmt)
        assert "햔귤" in page.text() and words in page.text()
        assert not any(words in (change["after"]) for change in review(page)["changes"])
        assert page.run(BAND) == STRUCK


def test_the_same_panel_for_hangul(tmp_path: Path) -> None:
    with received(tmp_path, ("Letter.hwpx", tracked_hwpx())) as page:
        rows = listed(page, 3)
        assert [(row["before"], row["after"]) for row in rows] == [("지운말", ""), ("", "넣은말"), ("", " 덧붙인 말")]
        assert all(row["buttons"] == ["Accept", "Reject"] and "김검토" in row["text"] for row in rows)
        assert "지운말" not in in_editor(page, "hwpx")
        with page.reloading():
            on_row(page, "지운말", "Reject")
        decided(page, 2)
        wait_until(lambda: "지운말" in in_editor(page, "hwpx"), 20)
        assert "deleteBegin" not in xml(page, "hwpx") and "지운말" in page.text()


def test_an_agent_proposal_appears_without_a_reload(tmp_path: Path, fmt: str) -> None:
    """Catches: a proposal the owner sees only after a reload; one made outside the file taken for the
    file's own; what was being answered lost as the list changes."""
    data, block, find = (review_docx(), "b0", "첫 문단") if fmt == "docx" else (tracked_hwpx(), "b2", "예산")
    with received(tmp_path, (f"Letter.{fmt}", data)) as page:
        count = len(listed(page, 7 if fmt == "docx" else 3))
        batch(page, [{"op": "propose_replace", "block": block, "find": find, "with": "새낱말"}])
        wait_until(lambda: page.run(COUNT) == count + 1, 30)
        [row] = [row for row in page.run(ROWS) if row["after"] == "새낱말"]
        assert row["before"] == find and "Agent" in row["text"]
        assert ("not in the file" in row["text"]) is (fmt == "hwpx")
        on_row(page, "새낱말", "Accept")
        decided(page, count)
        assert "새낱말" in page.text() and find not in page.text()


def test_a_comment_in_the_file_is_answered(tmp_path: Path, fmt: str) -> None:
    """Catches: an answer signed as the agent's; one sent by the Enter that ends a syllable; a draft lost
    as the list is read again; the file's comments among the page's own."""
    data = review_docx() if fmt == "docx" else hangul_sample()
    with received(tmp_path, (f"Letter.{fmt}", data)) as page:
        if fmt == "hwpx":
            batch(page, [{"op": "comment_in_file", "block": "b2", "find": "예산", "text": "지표를 숫자로 써 주세요"}])
        wait_until(lambda: page.run("return !document.querySelector('#native-review-btn').hidden"), 60)
        page.press("#native-review-btn")
        wait_until(lambda: len(page.run(COMMENTS)) == (2 if fmt == "docx" else 1), 30)
        first = page.run(COMMENTS)[0]
        assert first["quote"] == ("성과 지표" if fmt == "docx" else "예산") and "지표를 숫자로" in first["said"][0]
        assert ("Resolve" in first["buttons"]) is (fmt == "docx")
        assert "지표를 숫자로" not in page.run("return document.querySelector('#comments-list').textContent")
        on_row(page, "지표를 숫자로", "Reply")
        page.type("고쳤어")
        # The list read again meanwhile, with another comment in it.
        other = {"op": "comment_in_file", "block": "b0" if fmt == "docx" else "b8", "find": "문단", "text": "<b>또</b> 하나"}
        batch(page, [other])
        wait_until(lambda: len(page.run(COMMENTS)) == (3 if fmt == "docx" else 2), 30)
        page.type("요")
        page.run("""document.activeElement.dispatchEvent(new KeyboardEvent('keydown',
          {key: 'Enter', isComposing: true, bubbles: true, cancelable: true}))""")
        page.browser.actions("key", "keyboard").key_down("\ue007").key_up("\ue007").perform()
        wait_until(lambda: any("고쳤어요" in said for row in page.run(COMMENTS) for said in row["said"]), 30)
        [comment] = [one for one in review(page)["comments"] if one["text"] == "지표를 숫자로 써 주세요"]
        assert (comment["replies"][-1]["author"], comment["replies"][-1]["text"]) == (OWNER, "고쳤어요")
        assert page.run("return document.querySelectorAll('#tab-changes textarea').length") == 0
        wait_until(lambda: page.run(IDLE) and "Answered." in page.run(SAID), 30)
        page.button("#native-review-said", "Undo")
        wait_until(lambda: page.run(IDLE) and "Taken back." in page.run(SAID), 60)
        assert not any("고쳤어요" in said for row in page.run(COMMENTS) for said in row["said"])
        assert len(page.run(COMMENTS)) == (3 if fmt == "docx" else 2)


@pytest.mark.parametrize("begun", ["before", "meanwhile"])
def test_an_answer_goes_on_while_the_editor_opens(tmp_path: Path, fmt: str, begun: str) -> None:
    """The first opening of the file, which the panel does not wait for. Catches: an editor that takes the
    focus as it opens, the next words of the answer written into the file."""
    data = review_docx() if fmt == "docx" else hangul_sample()
    with received(tmp_path, (f"Letter.{fmt}", data)) as page:
        if fmt == "hwpx":
            batch(page, [{"op": "comment_in_file", "block": "b2", "find": "예산", "text": "지표를 숫자로 써 주세요"}])
            page.opened()
        revision = page.revision()
        page.press('#native-switch [data-native-view="read"]')
        page.browser.navigate(page.base + "/")
        page.run(WRAP)
        wait_until(lambda: page.run(COUNT) > 0, 60)
        page.press("#native-review-btn")
        wait_until(lambda: page.run(COMMENTS), 30)
        page.run("window.stop = {path: 'native/file', how: 'hold'}")
        page.press('#native-switch [data-native-view="edit"]')
        wait_until(lambda: page.run("return window.waiting.length") == 1, 60)
        if begun == "before":
            on_row(page, "지표를 숫자로", "Reply")
            page.type("고쳤")
        else:  # as the editor is handed the file
            page.run("""document.querySelector('#native-frame').contentWindow.addEventListener('message', ({data}) => {
              if (data.type === 'load') [...document.querySelectorAll('.native-file-comment button')]
                .find((button) => button.textContent === 'Reply').click(); })""")
        page.run("window.release()")
        page.opened()
        time.sleep(1)
        page.browser.actions("key", "keyboard").key_down("o").key_up("o").key_down("k").key_up("k").perform()
        time.sleep(3)
        assert page.run("return document.querySelector('#tab-changes textarea').value") == ("고쳤ok" if begun == "before" else "ok")
        assert page.revision() == revision


def test_a_comment_in_a_word_file_is_resolved(tmp_path: Path) -> None:
    with received(tmp_path, ("Letter.docx", review_docx())) as page:
        listed(page, 7)
        wait_until(lambda: len(page.run(COMMENTS)) == 2)
        on_row(page, "지표를 숫자로", "Resolve")
        wait_until(lambda: page.run(COMMENTS)[0]["buttons"].count("Reopen") == 1 and page.run(IDLE), 30)
        assert [one["resolved"] for one in review(page)["comments"]] == [True, True]
        on_row(page, "끝난", "Reopen")
        wait_until(lambda: [one["resolved"] for one in review(page)["comments"]] == [True, False], 30)


def test_document_text_is_never_markup(tmp_path: Path) -> None:
    evil = '&lt;img src=x onerror="window.ran=1"&gt;'
    shown = '<img src=x onerror="window.ran=1">'
    data = with_part(review_docx(), "word/comments.xml", ("지표를 숫자로 써 주세요", evil))
    data = with_part(data, "word/document.xml", ("산학 연구", evil))
    # The author's name, wherever it stands.
    data = with_part(data, "word/document.xml", *[('w:author="이작성"', 'w:author="&lt;b&gt;이작성&lt;/b&gt;"')])
    with received(tmp_path, ("Letter.docx", data)) as page:
        rows = listed(page, 7)
        assert [row["after"] for row in rows if row["before"] == "연구"] == [shown]
        assert any("<b>이작성</b>" in row["text"] for row in rows)
        assert shown in page.run(COMMENTS)[0]["said"][0]
        assert page.run("return document.querySelectorAll('#tab-changes img, #tab-changes b b').length") == 0
        assert page.run("return window.ran ?? null") is None
        assert page.run("""return document.querySelector('#tab-changes').querySelectorAll('*').length > 20""")


@pytest.mark.parametrize("asks_for", [True, False])
def test_the_tracking_notice(tmp_path: Path, asks_for: bool) -> None:
    """Catches: the notice on every file, or on none; one that comes back after its reader closed it;
    struck-out words, which the editor leaves out, taken along by what is typed with nothing said."""
    data = review_docx()
    if asks_for:
        data = with_settings(data, "<w:trackRevisions/>")
    words = STRUCK
    if asks_for:
        words = f"This file asks for tracked changes. What you type here is not tracked. {words}"
    with received(tmp_path, ("Letter.docx", data)) as page:
        listed(page, 7)
        assert page.run(BAND) == words
        assert words in page.run("return document.querySelector('#tab-changes').textContent")
        page.press("#native-switch [data-native-view=read]")
        wait_until(lambda: page.run(BAND) == "")  # nothing is typed there
        page.press(EDIT)
        wait_until(lambda: page.run(BAND) == words)
        page.button("#native-band", "Dismiss")
        page.browser.navigate(page.base)
        listed(page, 7)
        time.sleep(.5)
        assert page.run(BAND) == ""


def test_no_notice_where_nothing_is_struck_out(tmp_path: Path) -> None:
    line = ('<w:p><w:r><w:t>Alpha </w:t></w:r><w:ins w:id="7" w:author="A" w:date="2026-01-01T00:00:00Z">'
            "<w:r><w:t>put in</w:t></w:r></w:ins></w:p>")
    with received(tmp_path, ("Letter.docx", word_docx(line))) as page:
        listed(page, 1)
        assert page.run(BAND) == ""


def with_settings(data: bytes, setting: str) -> bytes:
    """*data* with a settings part that holds *setting*."""
    from tests.received import RELATIONSHIPS, WORD_DECLARATION, WORD_MAIN, WORD_NAMESPACES, _zip, entries

    parts = []
    for name, (info, payload) in entries(data).items():
        if name == "word/settings.xml":
            continue
        if name == "[Content_Types].xml" and b"settings.xml" not in payload:
            payload = payload.replace(b"</Types>", f'<Override PartName="/word/settings.xml" ContentType="{WORD_MAIN}.settings+xml"/></Types>'.encode())
        if name == "word/_rels/document.xml.rels" and b"settings.xml" not in payload:
            payload = payload.replace(b"</Relationships>", f'<Relationship Id="rId90" Type="{RELATIONSHIPS}/settings" Target="settings.xml"/></Relationships>'.encode())
        parts.append((name, payload, info.compress_type))
    parts.append(("word/settings.xml", f"{WORD_DECLARATION}<w:settings {WORD_NAMESPACES}>{setting}</w:settings>".encode(), zipfile.ZIP_DEFLATED))
    return _zip(parts)


def test_a_decision_is_undone_from_the_panel(tmp_path: Path, fmt: str) -> None:
    """The bar's Undo is for the agent's batches only."""
    data = REVIEWED[fmt]()
    with received(tmp_path, (f"Letter.{fmt}", data)) as page:
        count = len(listed(page, 7 if fmt == "docx" else 3))
        words = "산학 연구" if fmt == "docx" else "덧붙인"
        on_row(page, words, "Reject")
        decided(page, count - 1)
        assert words not in page.text()
        assert page.run("return document.querySelector('#native-batch').hidden")
        page.button("#native-review-said", "Undo")
        decided(page, count)
        assert words in page.text() and page.file() == data
        assert "Undo" not in page.run(SAID)


def test_changes_that_go_together_are_named_and_decided_together(tmp_path: Path) -> None:
    nested = (f'<w:ins w:id="8" {KIM}><w:r><w:t xml:space="preserve">넣은 </w:t></w:r><w:del w:id="9" {LEE}><w:r>'
              '<w:delText>빠진말</w:delText></w:r></w:del></w:ins>')
    data = word_docx(f'<w:p><w:r><w:t xml:space="preserve">앞 </w:t></w:r>{nested}</w:p>')
    with received(tmp_path, ("Letter.docx", data)) as page:
        listed(page, 2)
        on_row(page, "넣은", "Reject")
        wait_until(lambda: "빠진말" in page.run(SAID), 30)
        assert page.file() == data and "k1" not in page.run(SAID)
        page.button("#native-review-said", "Reject the 2 together")
        wait_until(lambda: page.revision() == 2 and page.run(IDLE), 30)
        assert review(page)["changes"] == [] and page.run(COUNT) == 0


def test_the_servers_words_show_where_no_change_can_be_named(tmp_path: Path) -> None:
    data = with_part(tracked_hwpx(), "Contents/section0.xml", (
        "넣은말<hp:insertEnd", '넣<hp:deleteBegin Id="1" TcId="1"/>은<hp:deleteEnd Id="1" TcId="1"/>말<hp:insertEnd'),
        ('<hp:deleteBegin Id="1" TcId="1"/>지운말<hp:deleteEnd Id="1" TcId="1"/>', ""))
    with received(tmp_path, ("Letter.hwpx", data)) as page:
        [row] = [row for row in listed(page, 3) if row["after"].startswith("넣")]
        on_row(page, row["after"], "Reject")
        wait_until(lambda: "k1, k3" in page.run(SAID), 30)
        # The numbers it names can be told in the list.
        texts = " ".join(row["text"] for row in page.run(ROWS))
        assert all(re.search(rf"k{number}(?!\d)", texts) for number in (1, 2, 3))
        assert page.file() == data


def test_typing_that_cannot_be_saved_decides_nothing(tmp_path: Path, fmt: str) -> None:
    """Catches: a decision made on a file that lacks what was typed; the typed words gone after it."""
    data = REVIEWED[fmt]()
    with received(tmp_path, (f"Letter.{fmt}", data)) as page:
        count = len(listed(page, 7 if fmt == "docx" else 3))
        allow = refuse(page, "b1: the editor changed a drawing; nothing was saved")
        page.click(fmt, *FREE[fmt])
        page.type("햔")
        on_row(page, "산학 연구" if fmt == "docx" else "넣은말", "Accept")
        wait_until(lambda: page.run(BAND) == f"Not saved: b1: the editor changed a drawing; nothing was saved{COPY}", 30)
        wait_until(lambda: "Nothing was done" in page.run(SAID) and page.run(IDLE), 30)
        assert page.file() == data and len(page.run(ROWS)) == count and page.run(HELD) == ""
        allow()
        on_row(page, "산학 연구" if fmt == "docx" else "넣은말", "Accept")
        decided(page, count - 1)
        assert "햔" in page.text()


def test_a_change_that_moved_is_not_guessed(tmp_path: Path) -> None:
    """The change is gone by the time its button is pressed. Catches: the change that has its number now
    decided in its place."""
    with received(tmp_path, ("Letter.docx", review_docx())) as page:
        listed(page, 7)
        # Decided elsewhere, which this page does not hear of.
        page.run("window.stop = {path: 'native/review', how: 'hold'}")
        first = review(page)
        request = urllib.request.Request(f"{page.base}/artifacts/Letter/native/review/decide", method="POST", data=json.dumps(
            {"revision": first["revision"], "ids": ["k0"], "accept": False}).encode(), headers={"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=60).read()
        before = page.file()
        on_row(page, "산학 연구", "Accept")
        time.sleep(1)
        # Each time anew: an answer still on its way at the first is held when it comes.
        wait_until(lambda: "nothing was done" in page.run("window.release(); " + SAID).lower(), 60)
        assert page.file() == before
        decided(page, 6)


def test_a_list_read_after_the_press_does_not_change_what_was_pressed(tmp_path: Path) -> None:
    """The list is read again between the press and the request, and another change has the number now.
    Catches: the old number sent with the new list's revision, which decides that other change."""
    with received(tmp_path, ("Letter.docx", review_docx())) as page:
        listed(page, 7)
        page.run("""const before = window.fetch;
          window.lists = [];
          window.fetch = async (url, options) => {
            const answer = await before(url, options);
            if (window.lists !== null && String(url).endsWith('native/review')) await new Promise((go) => window.lists.push(go));
            return answer;
          };
          window.stop = {path: 'for=editor', how: 'hold'};""")
        batch(page, [{"op": "propose_replace", "block": "b0", "find": "첫 문단", "with": "새낱말"}])
        wait_until(lambda: page.run("return window.lists.length === 1 && window.waiting.length === 1"), 60)
        # k0 in the list shown, where the file has the agent's proposal by that number now.
        on_row(page, "산학 연구", "Accept")
        page.run("window.lists.splice(0).forEach((go) => go()); window.lists = null")
        wait_until(lambda: len(page.run(ROWS)) == 8)
        page.run("window.release()")
        decided(page, 7)
        assert [change["after"] for change in review(page)["changes"]][0] == "새낱말"
        assert not any("산학" in row["text"] for row in page.run(ROWS))


def test_all_are_decided_after_a_question_and_with_their_progress(tmp_path: Path) -> None:
    with received(tmp_path, ("Letter.docx", review_docx())) as page:
        listed(page, 7)
        asks(page, False)
        page.button("#tab-changes", "Reject all")
        [asked] = page.run("return window.asked")
        assert "7 changes" in asked
        time.sleep(1)
        assert page.revision() == 1 and page.run(IDLE)
        asks(page)
        page.run("""window.lines = []; window.covers = [];
          new MutationObserver(() => window.lines.push(document.querySelector('#native-review-said').textContent))
            .observe(document.querySelector('#native-review-said'), {childList: true, subtree: true, characterData: true});
          new MutationObserver(() => window.covers.push(document.querySelector('#native-hold').textContent))
            .observe(document.querySelector('#native-hold'), {childList: true, subtree: true, attributes: true});""")
        page.button("#tab-changes", "Accept all")
        wait_until(lambda: page.revision() == 2 and page.run(IDLE), 60)
        assert any(line.startswith("Accepting 7 changes") for line in page.run("return window.lines"))
        # What the editor waits for is the owner's own doing, not the agent's.
        assert not any("agent" in words for words in page.run("return window.covers"))
        page.opened()
        assert not re.search(r"<w:(ins|del|moveFrom|moveTo|rPrChange)\b", xml(page, "docx"))
        assert "산학 연구" in page.text() and "지워질" not in page.text()
        # A few are not asked about: nothing is left here but the comments, which keep the way in.
        assert page.run(ROWS) == [] and page.run(COUNT) == 1
        page.button("#native-review-said", "Undo")
        decided(page, 7)


def test_all_leaves_what_cannot_be_decided_and_says_so(tmp_path: Path) -> None:
    formatted = with_part(tracked_hwpx(), "Contents/header.xml", (
        '<hh:trackChange type="Insert" date="2026-12-20T09:03:00Z"', '<hh:trackChange type="CharShape" date="2026-12-20T09:03:00Z"'))
    with received(tmp_path, ("Letter.hwpx", formatted)) as page:
        rows = listed(page, 3)
        assert rows[2]["buttons"] == [] and "only in Hangul" in rows[2]["text"]
        asks(page)
        page.button("#tab-changes", "Accept all")
        decided(page, 1)
        [asked] = page.run("return window.asked")
        assert "2" in asked and "1 of the 3" in asked
        assert "넣은말" in page.text() and "지운말" not in page.text()


def test_only_the_owner_sees_the_buttons(tmp_path: Path) -> None:
    with received(tmp_path, ("Letter.docx", review_docx())) as page:
        page.browser.driver.execute_async_script("""const done = arguments[0];
          import(performance.getEntriesByType('resource').find(({name}) => name.endsWith('/shared/share.js')).name)
            .then((share) => { share.viewer.ownerView = false; done(); });""")
        batch(page, [{"op": "propose_replace", "block": "b0", "find": "첫 문단", "with": "새낱말"}])
        rows = listed(page, 8)
        assert not any(row["buttons"] for row in rows)
        assert page.run("return [...document.querySelectorAll('#tab-changes button')].map((button) => button.textContent)").count("Reply") == 2


def test_a_click_shows_the_change_in_the_file(tmp_path: Path, fmt: str) -> None:
    with received(tmp_path, (f"Letter.{fmt}", REVIEWED[fmt]())) as page:
        listed(page, 7 if fmt == "docx" else 3)
        page.run("""window.sent = []; document.querySelector('#native-frame').contentWindow
          .addEventListener('message', (event) => window.sent.push([event.data.type, event.data.blocks ?? event.data.block]));""")
        page.run("""[...document.querySelectorAll('.native-change')].find((row) => row.textContent.includes(arguments[0]))
          .querySelector('.native-change-words').click()""", "산학 연구" if fmt == "docx" else "넣은말")
        wait_until(lambda: ["highlight", ["b1"]] in page.run("return window.sent"))
        assert ["view", "b1"] in page.run("return window.sent")


@not_in_safari("its driver plays no finger")
@pytest.mark.parametrize("width", [375, 820], ids=["phone", "ipad"])
def test_on_a_touch_device_the_panel_needs_no_editor(tmp_path: Path, fmt: str, width: int) -> None:
    """Catches: tens of megabytes loaded to accept a word; the page Read shows left as it was; a bar or a
    panel past the screen's edge."""
    words = "산학 연구" if fmt == "docx" else "덧붙인"
    with received(tmp_path, (f"Letter.{fmt}", REVIEWED[fmt]()), opened=False, touch=True) as page:
        page.browser.set_window_rect(width=width, height=800)
        count = len(listed(page, 7 if fmt == "docx" else 3))
        over = """return [...document.querySelectorAll('.workspace-toolbar *, #tab-changes *')].filter((part) => {
            const box = part.getBoundingClientRect();
            return box.width > 0 && (box.left < 0 || box.right > innerWidth + 1); })
          .map((part) => `${part.id || part.className || part.textContent} ${part.getBoundingClientRect().right}`)"""
        assert page.run(over) == [] and page.run(SHOWN) == "Read"
        # With the longest number the bar shows.
        page.run("document.querySelector('#native-review-btn .tab-count').textContent = '99+'")
        assert page.run(over) == []
        small = """return [...document.querySelectorAll('.native-change button')].filter((button) => button.getBoundingClientRect().height < 30).length"""
        assert page.run(small) == 0
        read = "return document.querySelector('#artifact-frame').contentDocument?.body?.innerText ?? ''"
        # The page of the file is as it was imported until then: with the inserted words in it.
        wait_until(lambda: words in page.run(read), 30)
        page.run("""[...document.querySelectorAll('.native-change')].find((row) => row.textContent.includes(arguments[0]))
          .querySelector('.native-change-words').click()""", words)
        # Its paragraph is marked, once, so that its words can still be read.
        wait_until(lambda: page.run("""const inner = document.querySelector('#artifact-frame').contentDocument;
          const [block] = [...inner.querySelectorAll('[data-block="1"]')].map((part) => part.getBoundingClientRect());
          const marks = [...inner.querySelectorAll('.html-mcp-shown')].map((mark) => mark.getBoundingClientRect());
          return inner.querySelector('[data-block="1"]').textContent.includes(arguments[0]) && marks.length === 1
            && Math.abs(marks[0].top - block.top) < 3 && Math.abs(marks[0].bottom - block.bottom) < 3""", words))
        page.run("""const row = [...document.querySelectorAll('.native-change')].find((row) => row.textContent.includes(arguments[0]));
          [...row.querySelectorAll('button')].find((button) => button.textContent === 'Reject').click();""", words)
        decided(page, count - 1)
        wait_until(lambda: words not in page.run(read), 30)
        assert not page.run("return document.querySelector('#native-frame').hasAttribute('src')")
        page.button("#native-review-said", "Undo")
        decided(page, count)
        assert words in page.text()


def test_the_panel_goes_with_its_file(tmp_path: Path) -> None:
    """Catches: one file's changes shown, or decided, on another; an empty tab left open."""
    with received(tmp_path, ("Letter.docx", review_docx()), ("Plain.docx", word_docx("<w:p><w:r><w:t>Plain words</w:t></w:r></w:p>"))) as page:
        listed(page, 7)
        page.run("[...document.querySelectorAll('.artifact-tab')].find((tab) => tab.textContent.includes('Plain')).click()")
        wait_until(lambda: "Plain words" in in_editor(page, "docx"), 60)
        wait_until(lambda: page.run(IDLE) and page.run(ROWS) == [] and page.run(COUNT) == 0, 30)
        wait_until(lambda: "no tracked changes" in page.run("return document.querySelector('#tab-changes').textContent"), 30)
        page.run("[...document.querySelectorAll('.artifact-tab')].find((tab) => tab.textContent.includes('Letter')).click()")
        wait_until(lambda: page.run(COUNT) == 7, 60)
        assert len(page.run(ROWS)) == 7


@not_in_safari("its driver gives no download")
def test_a_copy_for_sending_is_made_from_the_menu(tmp_path: Path, fmt: str) -> None:
    """Catches: a copy without what was just typed; threads left out in silence; the file itself changed."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (tmp_path / "project").mkdir()
    data = review_docx() if fmt == "docx" else hangul_sample()
    with received(tmp_path / "project", (f"Letter.{fmt}", data), downloads=downloads) as page:
        from html_mcp_web.comments import DomPosition, TextAnchor

        store, spot = page.shared.review.artifacts["Letter"].store, DomPosition([0], 0)
        words = ("첫 문단", "검토가 없는 ", "이다. 사업의") if fmt == "docx" else ("이름", "동의합니다", "김철수")
        asked = store.add(TextAnchor(*words, spot, spot, "x"), "끝이 맞나요?", "human")
        store.reply(asked.id, "네, 맞습니다", "agent")
        lost = store.add(TextAnchor("없는 말", "", "", spot, spot, "x"), "사라진 말", "human")
        if fmt == "hwpx":
            batch(page, [{"op": "propose_replace", "block": "b8", "find": "마지막", "with": "새낱말"}])
        page.click(fmt, *FREE[fmt])
        page.type("햔")
        page.press("#more-btn")
        page.press("#native-copy-btn")
        assert page.run("return document.querySelector('#native-copy').open")
        assert page.run("return !document.querySelector('#native-copy-proposals').closest('label').hidden") is (fmt == "hwpx")
        page.press("#native-copy-make")
        assert page.run("return document.querySelector('#native-copy-make').disabled")
        [made] = wait_until(lambda: list(downloads.glob(f"*.{fmt}")), 90)
        assert made.name == f"Letter.{fmt}"
        said = wait_until(lambda: page.run("return document.querySelector('#native-copy-said').textContent"))
        assert lost.id in said and "its place in the file is not certain" in said
        copy = zipfile.ZipFile(made)
        whole = "".join(copy.read(name).decode("utf-8", "replace") for name in copy.namelist() if name.endswith(".xml"))
        assert "끝이 맞나요?" in whole and "네, 맞습니다" not in whole and "사라진 말" not in whole and "햔" in whole
        assert ("새낱말" in whole) is (fmt == "hwpx")
        assert "햔" in page.text() and "끝이 맞나요?" not in xml(page, fmt)


def test_two_tabs_decide_one_file(tmp_path: Path) -> None:
    """Catches: a decision in one tab made without what is typed in the other; a list in the other that
    still offers what is decided; the number of a change taken from an older list."""
    with received(tmp_path, ("Letter.docx", review_docx())) as page:
        driver = page.browser.driver
        listed(page, 7)
        one, address = driver.current_window_handle, driver.current_url
        driver.switch_to.new_window("tab")
        other = driver.current_window_handle
        driver.get(address)
        page.opened()
        listed(page, 7)
        driver.switch_to.window(one)
        page.click("docx", *FREE["docx"])
        page.type("햔")
        driver.switch_to.window(other)
        on_row(page, "산학 연구", "Accept")
        decided(page, 6)
        # What is typed in the one tab reaches the other once it is saved, which may be after the decision.
        wait_until(lambda: "햔" in page.text() and "산학 연구" in page.text(), 60)
        driver.switch_to.window(one)
        decided(page, 6)
        assert not any("산학" in row["text"] for row in page.run(ROWS))
        on_row(page, "모두", "Reject")
        decided(page, 5)
        assert "예산은 삼억 원이다." in page.text() and "햔" in page.text()
        driver.switch_to.window(other)
        decided(page, 5)
        # Its own Undo takes back its own decision, and nothing done in the other tab.
        page.button("#native-review-said", "Undo")
        decided(page, 6)
        assert "연구산학 연구" in page.text() and "예산은 삼억 원이다." in page.text() and "햔" in page.text()


@pytest.mark.parametrize("typed", [False, True], ids=["nothing-before", "typed-before"])
def test_what_is_typed_while_a_decision_is_made_is_not_half_there(tmp_path: Path, fmt: str, typed: bool) -> None:
    """The editor is covered then. Catches: words shown in the editor that the file never gets; words typed just
    before the decision lost, or the decision lost for them."""
    # Another paragraph than the one typed in before.
    free = ("검토가 없는 첫", 0) if fmt == "docx" else FREE[fmt]
    with received(tmp_path, (f"Letter.{fmt}", REVIEWED[fmt]())) as page:
        count = len(listed(page, 7 if fmt == "docx" else 3))
        if typed:
            page.click(fmt, *FREE[fmt])
            page.type("햔")
        page.run("window.stop = {path: 'review/decide', how: 'hold'}")
        on_row(page, "산학 연구" if fmt == "docx" else "넣은말", "Accept")
        # The answer held is the decision's own; or, after a save, that the list is older than the file,
        # upon which the page reads it anew and asks again.
        wait_until(lambda: page.run(HELD) != "" and page.run("return window.waiting.length") == 1, 60)
        assert page.revision() == 2 and ("햔" in page.text()) is typed
        page.click(fmt, *free)
        page.type("웅")
        page.run("window.release()")
        decided(page, count - 1)
        page.opened()
        assert page.revision() == (3 if typed else 2) and ("햔" in page.text()) is typed
        assert "웅" not in page.text() and "웅" not in in_editor(page, fmt)
        page.click(fmt, *free)
        page.type("쿵")
        page.saved("쿵")


def test_a_row_a_picture_and_a_move_are_told_as_what_they_are(tmp_path: Path) -> None:
    """Catches: a deletion of a picture that reads as one of an empty line; a table told by its first cell;
    a move that does not say which place is which; a change with no button and no word of why."""
    parts = received_parts(review_docx())
    text = parts["word/document.xml"].decode()
    picture = re.search(r"<w:r><w:drawing>.*?</w:drawing></w:r>", text).group(0)
    note = f'<w:p><w:del w:id="301" {LEE}><w:r><w:footnoteReference w:id="1"/></w:r></w:del></w:p>'
    parts["word/document.xml"] = text.replace(picture, f'<w:del w:id="300" {LEE}>{picture}</w:del>').replace(
        "<w:tbl>", note + "<w:tbl>", 1).encode()
    from tests.received import _zip

    with received(tmp_path, ("Letter.docx", _zip([(name, data, 8) for name, data in parts.items()]))) as page:
        rows = {row["text"]: row for row in listed(page, 9)}
        [row] = [text for text in rows if "새 행" in text]
        assert "A table row: 새 행 | 100" in row
        assert any("[picture]" in text for text in rows)
        [stuck] = [row for text, row in rows.items() if "[footnote]" in text]
        assert stuck["buttons"] == [] and "only in Word, as it takes a footnote along" in stuck["text"]
        [move] = [text for text in rows if "Moved" in text]
        assert "Moved from here: 옮긴 문장이다." in move and "Moved to here" in move
        page.run("""window.sent = []; document.querySelector('#native-frame').contentWindow
          .addEventListener('message', (event) => window.sent.push([event.data.type, event.data.blocks ?? event.data.block]));
          [...document.querySelectorAll('.native-change .clickable')].find((one) => one.textContent === 'Moved to here').click();""")
        wait_until(lambda: ["highlight", ["b7"]] in page.run("return window.sent"))
        asks(page)
        page.button("#tab-changes", "Accept all")
        decided(page, 1)
        assert "1 stayed" in page.run(SAID)


def test_the_copy_dialog_says_whose_words_go_in(tmp_path: Path) -> None:
    from html_mcp_web.comments import DomPosition, TextAnchor

    with received(tmp_path, ("Letter.docx", review_docx())) as page:
        store, spot = page.shared.review.artifacts["Letter"].store, DomPosition([0], 0)
        done = [store.add(TextAnchor("첫 문단", "", "", spot, spot, "x"), "됐다", "human").id for _ in range(2)]
        store.update_many(done, "human", "", status="resolved")
        page.press("#more-btn")
        page.press("#native-copy-btn")
        said = "return document.querySelector('#native-copy').innerText"
        wait_until(lambda: "2 resolved comments are left out." in page.run(said))
        words = page.run(said)
        assert "What I wrote in this page's open comments" in words and "What the agent and other people wrote" in words
        boxes = "return ['threads', 'answers'].map((what) => document.querySelector(`#native-copy-${what}`).checked)"
        assert page.run(boxes) == [True, False]
        page.press("#native-copy-answers")
        page.run("document.querySelector('#native-copy').close()")
        page.press("#more-btn")
        page.press("#native-copy-btn")
        assert page.run(boxes) == [True, False]
