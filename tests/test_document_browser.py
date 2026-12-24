import re
import time
import urllib.parse
from pathlib import Path

import pytest
import yaml

from html_mcp_web.config import load_config
from html_mcp_web.project_server import SharedProjectServer
from tests.html_chrome import CHECK_MARGIN, LAYOUT_CHECK_SECONDS, launch, needs_browser
from tests.test_browser import available_port, get_json, wait_until

REPO = Path(__file__).resolve().parents[1]


@needs_browser
def test_a_document_page_is_checked_on_its_one_column(tmp_path: Path) -> None:
    """A document's one column is judged as a report's columns are: a head left at the foot
    without two lines of its text is a fault, and so is a justified line that opens a word
    space past two thirds of the text's size. A column that ends short is no fault, and a
    table taller than its content area overflows it."""
    words = "Every column of the paper carries text that runs on to the next column, "
    paper = (
        '<!doctype html><html><head><meta charset="utf-8"><title>Heads</title></head><body>'
        '<main class="pages">'
        '<section class="page" style="width: 700px; height: 400px; font: 12px serif">'
        '<div class="column" data-layout-guard style="width: 300px; height: 380px">'
        f'<p style="text-align: justify; word-spacing: 14px">{words * 3}</p>'
        '<h4>Lonely head</h4></div></section>'
        '<section class="page" style="width: 700px; height: 400px; font: 12px serif">'
        '<div class="column" data-layout-guard style="width: 300px; height: 380px">'
        '<table style="height: 1200px"><tr><td>Tall</td></tr></table></div></section>'
        "</main></body></html>"
    )
    (tmp_path / "paper.html").write_text(paper, encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"paper": {"layout": "document", "main": "paper.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()

        def checked():
            artifact = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["paper"]
            return artifact if artifact["layout_check"]["checked_revision"] == artifact["revision"] else None

        check = wait_until(checked, timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)["layout_check"]
        errors, warnings = check["errors"], check["warnings"]
        heads = [error for error in errors if "stands at the foot" in error]
        spaces = [error for error in errors if "opens a word space" in error]
        overflows = [error for error in errors if error.startswith("page 2 content overflows its content area (height")]
        assert len(heads) == 1 and 'head "Lonely head" stands at the foot of the page without two lines of its text' in heads[0], errors
        assert len(spaces) == 1, errors
        assert len(overflows) == 1, errors
        assert not [warning for warning in warnings if "above the foot of the text area" in warning], warnings
    finally:
        shared.stop()


@needs_browser
def test_the_menu_offers_the_export_of_each_kind(tmp_path: Path) -> None:
    """Export DOCX and Export HWPX are in the menu of a document and Export PPTX in that of
    slides, each hidden on the other kind; the download keeps the Hangul name its header carries."""
    from tests.documents import build_document
    from tests.html_chrome import READY_SEEN, launch
    from tests.test_browser import slides_html

    (tmp_path / "memo").mkdir()
    (tmp_path / "talk").mkdir()
    build_document(tmp_path / "memo", '<!doctype html>\n<meta charset="utf-8">\n<title>Memo</title>\n'
                                      '<body data-lang="en">\n<p>Text.</p>\n</body>\n')
    (tmp_path / "talk" / "talk.html").write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"memo": {"layout": "document", "main": "memo/document.html"},
                      "talk": {"layout": "slides", "main": "talk/talk.html"}},
        "watch": ["**/*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#artifact-status")?.textContent === "ready"'),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))

        def hidden():
            return browser.execute_script(
                'return ["#download-docx-btn", "#download-hwpx-btn", "#download-pptx-btn"]'
                '.map((id) => document.querySelector(id)?.hidden)')

        for name, expected in (("memo", [False, False, True]), ("talk", [True, True, False])):
            browser.execute_script(
                '[...document.querySelectorAll(".artifact-tab")].find((tab) => tab.textContent === arguments[0]).click()',
                [name])
            wait_until(lambda: hidden() == expected)
        button = browser.execute_script('return document.querySelector("#download-docx-btn").outerHTML')
        assert 'data-label="Export DOCX"' in button and 'role="menuitem"' in button
        button = browser.execute_script('return document.querySelector("#download-hwpx-btn").outerHTML')
        assert 'data-label="Export HWPX"' in button and 'role="menuitem"' in button
        header = "attachment; filename=\"document.docx\"; filename*=UTF-8''%EB%B3%B4%EA%B3%A0%EC%84%9C.docx"
        names = browser.execute_script(
            'const { downloadName } = await import("/static/page/export.js");'
            'return [downloadName(arguments[0], "docx"), downloadName(\'attachment; filename="memo.docx"\', "docx"),'
            ' downloadName("", "docx")]', [header])
        assert names == ["보고서.docx", "memo.docx", "docx.docx"]
        header = "attachment; filename=\"document.hwpx\"; filename*=UTF-8''%EB%B3%B4%EA%B3%A0%EC%84%9C.hwpx"
        name = browser.execute_script(
            'const { downloadName } = await import("/static/page/export.js");'
            'return downloadName(arguments[0], "hwpx")', [header])
        assert name == "보고서.hwpx"
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_the_menu_names_the_pictures_an_export_left_out(tmp_path: Path) -> None:
    """After Export HWPX the menu stays open and shows what the export left out, in its box at
    a wide and at a narrow window, and a later export that leaves nothing out clears it."""
    hwpx = pytest.importorskip("hwpx")  # noqa: F841
    from tests.documents import build_document
    from tests.html_chrome import READY_SEEN, launch

    # The picture's document stands in the project folder, as a relative <img> is read from it.
    (tmp_path / "plain").mkdir()
    (tmp_path / "box.eps").write_bytes(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 30 15\n")
    build_document(tmp_path, '<!doctype html>\n<meta charset="utf-8">\n<title>Memo</title>\n'
                            '<body data-lang="en">\n<p>Text.</p>\n'
                            '<figure><img src="box.eps" alt="box"></figure>\n</body>\n')
    build_document(tmp_path / "plain", '<!doctype html>\n<meta charset="utf-8">\n<title>Plain</title>\n'
                                       '<body data-lang="en">\n<p>Text.</p>\n</body>\n')
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"memo": {"layout": "document", "main": "document.html"},
                      "plain": {"layout": "document", "main": "plain/document.html"}},
        "watch": ["**/*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    note = "1 picture was left out: not an image Hangul can show"
    try:
        shared.ensure()
        browser = launch()
        browser.navigate(f"http://127.0.0.1:{port}")
        browser.set_window_rect(width=1400, height=900)
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#artifact-status")?.textContent === "ready"'),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))

        def state():
            return browser.execute_script(
                'const n = document.querySelector("#export-notes");'
                'const box = n.getBoundingClientRect();'
                'return {open: document.querySelector("#more-btn").getAttribute("aria-expanded"),'
                ' menu: !document.querySelector("#more-menu").hidden, text: n.textContent,'
                ' shown: box.height > 0, fits: n.scrollWidth <= n.clientWidth,'
                ' inside: box.left >= 0 && box.right <= innerWidth,'
                ' idle: !document.querySelector("#download-hwpx-btn").disabled}')

        def export(name):
            browser.execute_script(
                '[...document.querySelectorAll(".artifact-tab")].find((tab) => tab.textContent === arguments[0]).click()',
                [name])
            wait_until(lambda: browser.execute_script(
                'const tab = document.querySelector(".artifact-tab.active");'
                'return tab?.textContent === arguments[0] && !document.querySelector("#download-hwpx-btn").hidden',
                [name]))
            if not state()["menu"]:
                browser.execute_script('document.querySelector("#more-btn").click()')
            browser.execute_script('document.querySelector("#download-hwpx-btn").click()')

        # With the menu open and before any export, the status region is in the accessibility
        # tree, empty, with no height.
        browser.execute_script('document.querySelector("#more-btn").click()')
        empty = browser.execute_script(
            'const n = document.querySelector("#export-notes"); const box = n.getBoundingClientRect();'
            'return {display: getComputedStyle(n).display, height: box.height, rects: n.getClientRects().length}')
        assert empty["display"] != "none" and empty["height"] == 0 and empty["rects"] > 0, empty
        nodes = browser.driver.execute_cdp_cmd("Accessibility.getFullAXTree", {})["nodes"]
        assert [node for node in nodes if node.get("role", {}).get("value") == "status"
                and not node.get("ignored")], nodes
        for width in (1400, 360):
            browser.set_window_rect(width=width, height=900)
            export("memo")
            seen = wait_until(lambda: state() if state()["text"] else None,
                              timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
            assert seen["text"] == note and seen["shown"] and seen["fits"] and seen["inside"], seen
            assert seen["open"] == "true" and seen["menu"], seen
            wait_until(lambda: state()["idle"])
            assert browser.execute_script("return document.activeElement.id") == "download-hwpx-btn"
            # The export that leaves nothing out is finished once its button is idle again.
            export("plain")
            wait_until(lambda: state()["idle"] and not state()["text"])
            assert not state()["shown"]
        # A click outside the menu still closes it.
        browser.execute_script('document.body.click()')
        assert state()["open"] == "false" and not state()["menu"]
        # A header with a Hangul note is read whole, and a malformed one is ignored.
        notes = browser.execute_script(
            'const { exportNotes } = await import("/static/page/export.js");'
            'return [exportNotes(encodeURIComponent(JSON.stringify(["그림 1개를 뺐습니다"]))),'
            ' exportNotes("%E0%A4%A"), exportNotes("not json"), exportNotes("[1]"), exportNotes(null)]')
        assert notes == [["그림 1개를 뺐습니다"], [], [], ["1"], []]
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_export_pdf_closes_the_menu_as_before_and_a_tabbed_focus_is_kept(tmp_path: Path) -> None:
    """Only the document exports keep the menu open and return the focus: Export PDF of a deck
    closes the menu once the file is saved, and a reviewer who moved the focus during a document
    export keeps it where it is."""
    pytest.importorskip("hwpx")
    from tests.documents import build_document
    from tests.html_chrome import READY_SEEN, launch
    from tests.test_browser import slides_html

    (tmp_path / "talk").mkdir()
    (tmp_path / "talk" / "talk.html").write_text(slides_html(), encoding="utf-8")
    build_document(tmp_path, '<!doctype html>\n<meta charset="utf-8">\n<title>Memo</title>\n'
                            '<body data-lang="en">\n<p>Text.</p>\n</body>\n')
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"memo": {"layout": "document", "main": "document.html"},
                      "talk": {"layout": "slides", "main": "talk/talk.html"}},
        "watch": ["**/*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#artifact-status")?.textContent === "ready"'),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))

        def choose(name, button):
            browser.execute_script(
                '[...document.querySelectorAll(".artifact-tab")].find((tab) => tab.textContent === arguments[0]).click()',
                [name])
            wait_until(lambda: browser.execute_script(
                'const tab = document.querySelector(".artifact-tab.active");'
                'return tab?.textContent === arguments[0] && !document.querySelector(arguments[1]).hidden',
                [name, button]))
            if browser.execute_script('return document.querySelector("#more-menu").hidden'):
                browser.execute_script('document.querySelector("#more-btn").click()')

        def facts():
            return browser.execute_script(
                'return {open: document.querySelector("#more-btn").getAttribute("aria-expanded"),'
                ' active: document.activeElement.id,'
                ' idle: !document.querySelector(".download-btn.busy")}')

        choose("talk", "#download-pdf-btn")
        browser.execute_script('document.querySelector("#download-pdf-btn").click()')
        closed = wait_until(lambda: facts() if facts()["open"] == "false" else None,
                            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        assert closed["active"] != "download-pdf-btn", closed

        choose("memo", "#download-hwpx-btn")
        browser.execute_script('document.querySelector("#download-hwpx-btn").click();'
                               'document.querySelector("#artifact-comment-btn").focus()')
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#download-hwpx-btn").disabled'),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        kept = facts()
        assert kept["open"] == "true" and kept["active"] == "artifact-comment-btn", kept
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


def checked_document(tmp_path: Path, page: str, layout: str = "document", guideline: str | None = None) -> dict:
    """The layout check of *page*, served as the artifact "paper" in *layout*, under *guideline*."""
    (tmp_path / "paper.html").write_text(page, encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"paper": {"layout": layout, "main": "paper.html"}},
        "watch": ["*.html"],
        "port": port,
        **({"guideline": guideline} if guideline else {}),
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()

        def checked():
            artifact = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["paper"]
            return artifact if artifact["layout_check"]["checked_revision"] == artifact["revision"] else None

        return wait_until(checked, timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)["layout_check"]
    finally:
        shared.stop()


def one_column(*pages: str) -> str:
    return ('<!doctype html><html><head><meta charset="utf-8"><title>Received</title></head><body>'
            '<main class="pages">'
            + "".join('<section class="page" style="width: 700px; height: 900px; font: 12px serif">'
                      f'<div class="column" data-layout-guard style="width: 300px; height: 880px">{blocks}</div>'
                      "</section>" for blocks in pages)
            + "</main></body></html>")


@needs_browser
def test_the_layout_check_judges_only_what_the_agent_changed(tmp_path: Path) -> None:
    """A received block is laid out as the sender set it, and the check says nothing of it: a
    received paragraph that wastes its last line and a received list item that opens a word
    space pass, while the agent's new paragraph with the same faults is reported. Mutations
    caught: findings not dropped for [data-received], an element only matched rather than
    looked up through its ancestors (the list item lies inside the received list)."""
    words = "Every column of the paper carries text that runs on to the next column, "
    spaced = 'style="text-align: justify; word-spacing: 14px"'
    check = checked_document(tmp_path, one_column(
        f'<p data-src="/0/0" data-received>{words * 2}<br>ok.</p>'
        f"<p>{words * 2}<br>fine.</p>"
        f'<ol data-src="/0/2" data-received><li {spaced}>{words * 3}</li></ol>'
        f"<p {spaced}>{words * 3}</p>"))

    errors = check["errors"]
    tails = [error for error in errors if "wastes its last line" in error]
    assert len([error for error in tails if '"fine."' in error]) == 1, errors
    spaces = [error for error in errors if "opens a word space" in error]
    assert spaces and all(error.startswith('page 1 p "') for error in spaces), errors
    assert not [error for error in errors if '"ok."' in error or " li " in error], errors


@needs_browser
def test_in_a_changed_paragraph_the_line_checks_judge_only_the_agents_text(tmp_path: Path) -> None:
    """In a received paragraph the agent changed, a word space opened in a run left as received
    and a last line holding only received text are the sender's, and pass; the same word
    space in text the agent typed, or a short last line the agent typed, is reported.
    Mutations caught: the word space or last line judged on the whole changed paragraph."""
    words = "Every column of the paper carries text that runs on to the next column, "
    justify = 'style="text-align: justify"'
    spaced = 'style="word-spacing: 14px"'
    check = checked_document(tmp_path, one_column(
        f'<p data-src="/0/0">Typed. <span data-run="/0/0/0" data-received>{words * 2}<br>ok.</span></p>'
        f'<p data-src="/0/1"><span data-run="/0/1/0" data-received>{words * 2}</span><br>fine.</p>'
        f'<p data-src="/0/2" {justify}><span data-run="/0/2/0" data-received {spaced}>{words * 3}</span>Typed.</p>'
        f'<p data-src="/0/3" {justify}><span {spaced}>{words * 3}</span></p>'))

    errors = check["errors"]
    tails = [error for error in errors if "wastes its last line" in error]
    assert len(tails) == 1 and '"fine."' in tails[0], errors
    spaces = [error for error in errors if "opens a word space" in error]
    assert len(spaces) == 1 and spaces[0].endswith("[p1:0.3]"), errors


@needs_browser
def test_an_edit_inside_a_locked_box_fails_the_layout_check(tmp_path: Path) -> None:
    """An edited locked item is an error naming its page, kind and text, once however many
    pages its block runs over, even inside a paragraph otherwise left as received; a locked
    item left alone is none. Mutations caught: the error dropped with the received
    paragraph's findings, an error per part of a cut block, every locked item reported."""
    edited = '<span data-src="/0/0/1" data-locked="tracked insertion" data-locked-edited>{}</span>'
    check = checked_document(tmp_path, one_column(
        f'<p data-src="/0/0" data-received>Holds {edited.format("added more")} and '
        '<span data-src="/0/0/2" data-locked="comment">a note</span>.</p>',
        f'<p data-src="/0/0" data-received class="cont">{edited.format("text")} ends.</p>'))

    errors = check["errors"]
    locked = [error for error in errors if "was edited" in error]
    assert len(locked) == 1, errors
    assert locked[0].startswith('page 1 locked tracked insertion "added more" was edited; undo the edit: '
                                "the export keeps it as received"), errors


LETTER_SECTION = ('<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" '
                  'w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>')
RECEIVED_TEXT = ("The committee meets on the first Monday of each month and reads the minutes of the last "
                 "meeting before it takes up new business, so every member knows what was decided. ")


# Word's own defaults for a new document: 11pt, 1.08 lines, 8pt after each paragraph.
WORD_DEFAULTS = ('<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:asciiTheme="minorHAnsi" w:hAnsiTheme="minorHAnsi"/>'
                 '<w:sz w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
                 '<w:spacing w:after="160" w:line="259" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>')


def letter_docx(first: str = "") -> bytes:
    """Twelve paragraphs on US Letter in Word's defaults, the sixth longer than a page so a
    paragraph is cut wherever the lines fall, the first ending in *first*."""
    from tests.received import word_docx

    return word_docx("".join(f'<w:p><w:r><w:t xml:space="preserve">{index} {RECEIVED_TEXT * (30 if index == 5 else 2 + index % 3)}</w:t></w:r>'
                             f'{first if index == 0 else ""}</w:p>' for index in range(12)), section=LETTER_SECTION,
                     styles=WORD_DEFAULTS)


def build_and_check(tmp_path: Path, data: bytes, name: str, edit=lambda content: content,
                    guideline: str | None = None):
    """Import *data* as *name* through import_file, pass its content through *edit*, build it and
    serve it through the import's own config, under *guideline* when given. Returns the
    artifact's state once its layout check is done, the server and the alias; the caller stops
    the server."""
    from html_mcp_web.document.build import build
    from html_mcp_web.received.importer import import_file

    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    result = import_file(tmp_path, config_path, data, name, port=port, native=False)
    if guideline is not None:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config["guideline"] = guideline
        config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    folder = tmp_path / result["folder"]
    content = folder / "content.html"
    content.write_text(edit(content.read_text(encoding="utf-8")), encoding="utf-8")
    build(content, folder / "document.html", REPO / "templates" / "neutral-document")
    shared = SharedProjectServer(load_config(config_path))
    alias = result["alias"]
    try:
        shared.ensure()

        def checked():
            artifact = get_json(f"http://127.0.0.1:{port}/state")["artifacts"][alias]
            return artifact if artifact["layout_check"]["checked_revision"] == artifact["revision"] else None

        return wait_until(checked, timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN), shared, port, alias
    except BaseException:
        shared.stop()
        raise


def a4_hwpx() -> bytes:
    from tests.received import SECT_PR, hangul_hwpx

    column = ('<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/>'
              "</hp:ctrl>")
    text = "위원회는 매달 첫 월요일에 모여 지난 회의록을 읽고 나서 새 안건을 다루므로, 모든 위원이 무엇이 정해졌는지 안다. "
    # Paragraphs of one to twelve sentences, so one is cut at a page's foot.
    paragraphs = [f"{SECT_PR}{column}<hp:t>{text * 3}</hp:t>"] + [f"<hp:t>{index} {text * (1 + index)}</hp:t>"
                                                                   for index in range(1, 12)]
    return hangul_hwpx("".join(
        '<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
        f'<hp:run charPrIDRef="0">{inner}</hp:run></hp:p>' for inner in paragraphs))


@needs_browser
@pytest.mark.parametrize(("name", "make", "page", "body"), [
    # US Letter, one-inch margins: 215.9 x 279.4mm, the text 25.4mm in.
    ("letter.docx", letter_docx, (816.0, 1056.0), (96.0, 96.0)),
    # Hangul's A4: the text 30mm from the left and 35mm (margin and header) from the top.
    ("양식.hwpx", a4_hwpx, (793.7, 1122.5), (113.4, 132.3)),
])
def test_a_received_document_is_drawn_on_its_page(tmp_path: Path, name: str, make, page: tuple, body: tuple) -> None:
    """A docx and an hwpx imported through import_file build, are drawn on the review page at
    their received size, and pass the layout check with no finding when nothing was edited:
    every part the pour made of a received block, a cut paragraph's later part included, is
    marked received. Mutations caught: the page variables of artifact.css left at A4 (a Letter
    page drawn 210mm wide), the pour dropping data-received from a cut block's parts."""
    artifact, shared, port, alias = build_and_check(tmp_path, make(), name)
    browser = None
    try:
        assert artifact.get("build_error") is None, artifact["build_error"]
        assert (artifact["layout_check"]["errors"], artifact["layout_check"]["warnings"]) == ([], []), artifact
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(f"http://127.0.0.1:{port}/artifacts/{urllib.parse.quote(alias)}/artifact")
        wait_until(lambda: browser.execute_script("return document.querySelectorAll('main.pages > section.page').length > 1"))
        drawn = browser.execute_script("""
const pages = Array.from(document.querySelectorAll('main.pages > section.page'));
const body = pages[0].querySelector('.page-body');
const parts = Array.from(document.querySelectorAll('.column > *'));
return {pages: pages.map((page) => [page.offsetWidth, page.offsetHeight]), body: [body.offsetLeft, body.offsetTop],
        unmarked: parts.filter((part) => !part.hasAttribute('data-received')).map((part) => part.outerHTML.slice(0, 80)),
        continued: parts.filter((part) => part.classList.contains('cont')).length};""")
        assert all(size == [pytest.approx(page[0], abs=1), pytest.approx(page[1], abs=1)] for size in drawn["pages"]), drawn
        assert drawn["body"] == [pytest.approx(body[0], abs=1), pytest.approx(body[1], abs=1)], drawn
        assert drawn["unmarked"] == [] and drawn["continued"] > 0, drawn
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_built_import_reports_its_edited_locked_item(tmp_path: Path) -> None:
    """An imported docx whose tracked insertion the agent edited still builds (the export, not
    the build, refuses it), and its layout check names the edit once; the rest of the page,
    left as received, gives no finding. Mutations caught: locked_errors stopping the build,
    data-locked-edited not set or not reported, received blocks judged."""
    inserted = '<w:ins w:id="1" w:author="Kim"><w:r><w:t>added</w:t></w:r></w:ins>'
    artifact, shared, _, _ = build_and_check(tmp_path, letter_docx(inserted), "letter.docx",
                                             lambda content: content.replace(">added<", ">added more<", 1))
    try:
        assert artifact.get("build_error") is None, artifact["build_error"]
        errors = artifact["layout_check"]["errors"]
        assert len(errors) == 1, errors
        assert errors[0].startswith('page 1 locked tracked insertion "added more" was edited; undo the edit: '
                                    "the export keeps it as received"), errors
    finally:
        shared.stop()


# A one-pixel PNG, drawn at whatever size its style gives it.
DOT = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"


def word_picture(inches: float) -> str:
    """A run holding an inline picture *inches* wide and one inch tall, its part rId10."""
    return ('<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{round(inches * 914400)}" cy="914400"/><wp:docPr id="1" name="Picture 1"/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:nvPicPr>'
            '<pic:cNvPr id="1" name="a.png"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="rId10"/>'
            '<a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr/></pic:pic></a:graphicData></a:graphic>'
            "</wp:inline></w:drawing></w:r>")


@needs_browser
def test_a_received_picture_wider_than_its_text_is_no_fault(tmp_path: Path) -> None:
    """A received picture wider than the text area stands into the margin, as the sender's
    file draws it, and neither the agent nor the owner can shrink it: an unedited import
    holding a 7in picture on a page whose text is 6.5in wide reports nothing. Mutation
    caught: the content-area overflow judged on received content."""
    from tests.documents import png_bytes
    from tests.received import word_docx

    data = word_docx(f"<w:p>{word_picture(7)}</w:p><w:p><w:r><w:t>After the picture.</w:t></w:r></w:p>",
                     section=LETTER_SECTION, media={"image1.png": png_bytes()},
                     rels=f'<Relationship Id="rId10" Type="{IMAGE}" Target="media/image1.png"/>')
    artifact, shared, _, _ = build_and_check(tmp_path, data, "wide.docx")
    try:
        assert artifact.get("build_error") is None, artifact["build_error"]
        assert artifact["layout_check"]["errors"] == [], artifact["layout_check"]
    finally:
        shared.stop()


@needs_browser
def test_overflow_is_judged_on_what_the_agent_added(tmp_path: Path) -> None:
    """Overflow is dropped only when everything that crosses the edge is received or a
    received picture left as it was: a received paragraph's wide picture, and a locked picture
    in a paragraph the agent edited, pass; a picture in a paragraph the agent added, text that
    runs out of an added paragraph (no element crosses, only its text), and an edited locked
    picture are reported. An agent cannot add a received picture (compare refuses a
    locked item in a new paragraph), so the added one is a plain img on a written page.
    Mutations caught: the finding dropped whenever anything received crosses, an edited
    locked picture exempted, no crossing element counted as all received."""
    wide = f'style="width: 400px; height: 40px" src="{DOT}"'
    check = checked_document(tmp_path, one_column(
        f'<p data-src="/0/0" data-received><img data-src="/0/0/0" data-locked="picture" {wide}></p>',
        f'<p data-src="/0/1">Edited. <img data-src="/0/1/0" data-locked="picture" {wide}></p>',
        f'<p data-src="/0/2" data-received><img data-src="/0/2/0" data-locked="picture" {wide}></p>'
        f"<p>Added. <img {wide}></p>",
        f'<p data-src="/0/3"><img data-src="/0/3/0" data-locked="picture" data-locked-edited {wide}></p>',
        '<p style="white-space: nowrap">An added line of text that runs far past the edge of its column.</p>'))

    overflows = [error for error in check["errors"] if "overflows its content area" in error]
    assert [error.split(" content")[0] for error in overflows] == ["page 3", "page 4", "page 5"], check["errors"]


@needs_browser
def test_the_semicolon_and_stretched_text_findings_count_only_the_agents_text(tmp_path: Path) -> None:
    """The two findings that gather a page's places into one message leave received text out
    before they count: a received semicolon ahead of the agent's one does not hide it or add
    to its count, and the same for text stretched by a transform. Mutations caught: either
    list left unfiltered (the count reads 2 and the quote the received text), or filtered
    whole by its first place."""
    stretched = "transform: scaleX(1.5); transform-origin: 0 0"
    check = checked_document(tmp_path, one_column(
        '<p data-src="/0/0" data-received>Received; first.</p><p>Added; second.</p>'
        f'<div data-src="/0/1" data-received style="{stretched}">received words</div>'
        f'<div style="{stretched}">added words</div>'), guideline="neutral-document")

    errors = check["errors"]
    semicolons = [error for error in errors if "semicolon" in error]
    assert len(semicolons) == 1 and 'uses 1 semicolon, first in "Added; second."' in semicolons[0], errors
    transformed = [error for error in errors if "stretched by a CSS transform" in error]
    assert len(transformed) == 1 and "text in 1 place" in transformed[0], errors


@needs_browser
@pytest.mark.parametrize("typed", ["", "Bring two copies; sign both. "])
def test_a_filled_field_leaves_the_senders_sentences_out_of_the_writing_checks(tmp_path: Path, typed: str) -> None:
    """In a received paragraph the agent changed, the writing checks judge only what the edit
    wrote: filling a field beside the sender's two semicolons reports nothing, while a
    semicolon sentence the agent typed there is still reported, counted alone. Mutation
    caught: a changed received paragraph judged whole (the build marking only unchanged
    blocks), or a filled field judged as received."""
    from tests.received import word_docx

    data = word_docx('<w:p><w:r><w:t xml:space="preserve">Applicants must sign below; the office keeps one copy; '
                     'name: </w:t></w:r><w:sdt><w:sdtPr><w:tag w:val="name"/></w:sdtPr><w:sdtContent><w:r><w:t>'
                     '</w:t></w:r></w:sdtContent></w:sdt></w:p>')

    def fill(content: str) -> str:
        filled = re.sub(r'(data-field="text" data-name="name">)(</span>)', r"\1Kim Minji\2", content)
        assert filled != content, content
        return filled.replace("</p>", f"{typed}</p>", 1) if typed else filled

    artifact, shared, _, _ = build_and_check(tmp_path, data, "form.docx", fill, guideline="neutral-document")
    try:
        assert artifact.get("build_error") is None, artifact["build_error"]
        semicolons = [error for error in artifact["layout_check"]["errors"] if "semicolon" in error]
        if typed:
            assert len(semicolons) == 1 and 'uses 1 semicolon, first in "Bring two copies; sign both."' in semicolons[0], semicolons
        else:
            assert semicolons == [], semicolons
    finally:
        shared.stop()


@needs_browser
@pytest.mark.parametrize("filled", [True, False])
def test_a_filled_field_inside_a_received_run_is_judged(tmp_path: Path, filled: bool) -> None:
    """A Hangul 누름틀 stands inside its run's span: a value the agent filled there is its own
    text and is judged though the run around it is the sender's, while a field left as
    received (marked so by the build) is not. Mutation caught: the received run's mark taken
    for the field inside it."""
    mark = "" if filled else " data-received"
    check = checked_document(tmp_path, one_column(
        '<p data-src="/0/0"><span data-run="/0/0/0" data-received>Name: '
        f'<span data-src="/0/0/0/1" data-field="text"{mark}>Kim; Lee</span> signs.</span>Typed.</p>'),
        guideline="neutral-document")
    semicolons = [error for error in check["errors"] if "semicolon" in error]
    if filled:
        assert len(semicolons) == 1 and 'uses 1 semicolon, first in "Kim; Lee"' in semicolons[0], check["errors"]
    else:
        assert semicolons == [], check["errors"]


@needs_browser
def test_a_warning_on_received_content_is_dropped(tmp_path: Path) -> None:
    """addWarning leaves received content alone as addError does. The one warning a page can
    give, a report column ending above the foot, is driven on a written report page whose
    first column is marked received: only the second is reported. Mutation caught: no filter
    in addWarning."""
    column = '<div class="column" data-layout-guard style="height: 380px"{}><p>Short.</p></div>'
    page = ('<!doctype html><html><head><meta charset="utf-8"><title>Report</title></head><body>'
            '<main class="pages">'
            '<section class="page" style="width: 700px; height: 400px; font: 12px serif">'
            '<div class="columns" style="display: grid; grid-template-columns: 300px 300px; gap: 20px">'
            + column.format(' data-received') + column.format("") + "</div></section>"
            '<section class="page" style="width: 700px; height: 400px; font: 12px serif">'
            '<div class="columns"><div class="column" data-layout-guard style="height: 380px"><p>End.</p></div></div>'
            "</section></main></body></html>")
    check = checked_document(tmp_path, page, layout="report")

    short = [warning for warning in check["warnings"] if "above the foot of the text area" in warning]
    assert len(short) == 1 and short[0].startswith("page 1 column 2 ends"), check["warnings"]


def served_page(tmp_path: Path, imports: tuple = ()):
    """A project with a new document memo and each (data, name) of *imports* imported, served,
    and a browser on its page once it is ready. Returns the server, the browser and the port;
    the caller quits and stops them."""
    from tests.documents import build_document
    from tests.html_chrome import READY_SEEN
    from html_mcp_web.received.importer import import_file

    (tmp_path / "memo").mkdir()
    build_document(tmp_path / "memo", '<!doctype html>\n<meta charset="utf-8">\n<title>Memo</title>\n'
                                      '<body data-lang="en">\n<p>Text.</p>\n</body>\n')
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"memo": {"layout": "document", "main": "memo/document.html"}},
        "watch": ["**/*.html"], "port": port}, sort_keys=False), encoding="utf-8")
    for data, name in imports:
        import_file(tmp_path, config_path, data, name, port=port, native=False)
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(f"http://127.0.0.1:{port}/?artifact=memo")
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#artifact-status")?.textContent === "ready"'),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        return shared, browser, port
    except BaseException:
        if browser is not None:
            browser.quit()
        shared.stop()
        raise


@needs_browser
def test_the_menu_offers_only_the_received_format(tmp_path: Path) -> None:
    """An imported Word file offers Export DOCX alone, an imported Hangul file Export HWPX alone,
    and a new document both. Mutation caught: the buttons shown by layout alone."""
    pytest.importorskip("hwpx")
    from tests.received import word_docx

    letter = word_docx('<w:p><w:r><w:t>One</w:t></w:r></w:p>')
    shared, browser, _ = served_page(tmp_path, ((letter, "letter.docx"), (a4_hwpx(), "양식.hwpx")))
    try:
        def hidden():
            return browser.execute_script(
                'return ["#download-docx-btn", "#download-hwpx-btn"].map((id) => document.querySelector(id).hidden)')

        for name, expected in (("letter", [False, True]), ("양식", [True, False]), ("memo", [False, False])):
            browser.execute_script(
                '[...document.querySelectorAll(".artifact-tab")].find((tab) => tab.textContent === arguments[0]).click()',
                [name])
            wait_until(lambda: hidden() == expected, timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=hidden)
    finally:
        browser.quit()
        shared.stop()


@needs_browser
def test_the_import_button_is_in_the_menu(tmp_path: Path, monkeypatch) -> None:
    """Import in the menu, the owner's alone: a damaged file's reason is shown under the menu,
    an .hwp asks before it is taken, an import whose build failed says so there, and an import
    opens the new artifact. Mutations caught: the button drawn for a teammate; an .hwp imported
    without asking; the 400's message dropped; a build error left unshown."""
    import base64

    hwpx = pytest.importorskip("hwpx")
    from tests.received import word_docx

    shared, browser, port = served_page(tmp_path)
    try:
        button = browser.execute_script('return document.querySelector("#import-btn").outerHTML')
        assert button == ('<button id="import-btn" class="download-btn" type="button" role="menuitem" '
                          'data-label="Import DOCX, HWPX, HWP or PPTX" title="Make an artifact from a received '
                          'Word, Hangul or PowerPoint file">Import DOCX, HWPX, HWP or PPTX</button>')
        picker = browser.execute_script(
            'const input = document.querySelector("#import-file");'
            'return {type: input.type, accept: input.accept, hidden: input.hidden,'
            ' inMenu: !!input.closest("#more-menu"), inMore: !!input.closest(".more")}')
        assert picker == {"type": "file", "accept": ".docx,.hwpx,.hwp,.pptx", "hidden": True, "inMenu": False,
                          "inMore": True}

        def menu_shows_import(owner: bool) -> bool:
            return browser.execute_script(
                # The page's own instance of the module, under the tag its code is served at.
                'const tag = document.querySelector(\'meta[name="html-mcp-static"]\').content;'
                'const { viewer } = await import(`/static/${tag}/shared/share.js`);'
                'viewer.ownerView = arguments[0];'
                'const menu = document.querySelector("#more-menu");'
                'if (!menu.hidden) document.querySelector("#more-btn").click();'
                'document.querySelector("#more-btn").click();'
                'return !document.querySelector("#import-btn").hidden', [owner])

        assert menu_shows_import(False) is False
        assert menu_shows_import(True) is True

        def pick(data: bytes, name: str, accept: bool) -> None:
            browser.execute_script(
                'window.asked = []; window.confirm = (text) => { window.asked.push(text); return arguments[2]; };'
                'const bytes = Uint8Array.from(atob(arguments[0]), (c) => c.charCodeAt(0));'
                'const input = document.querySelector("#import-file");'
                'const files = new DataTransfer(); files.items.add(new File([bytes], arguments[1]));'
                'input.files = files.files; input.dispatchEvent(new Event("change"));',
                [base64.b64encode(data).decode("ascii"), name, accept])

        def notes():
            return browser.execute_script('return document.querySelector("#export-notes").textContent')

        pick(b"PK\x03\x04 not a zip", "bad.docx", True)
        assert wait_until(notes) == "not a .docx, .hwpx, .pptx or .hwp file"
        assert "bad" not in get_json(f"http://127.0.0.1:{port}/state")["artifacts"]

        plain = hwpx.HwpxDocument.new().to_bytes(format="hwp")
        pick(plain, "양식.hwp", False)
        asked = wait_until(lambda: browser.execute_script("return window.asked.length && window.asked[0]"))
        assert asked.startswith("The .hwp file is converted to .hwpx and comes back as .hwpx."), asked
        time.sleep(1)
        assert "양식" not in get_json(f"http://127.0.0.1:{port}/state")["artifacts"]

        from html_mcp_web.server import ArtifactRuntime

        with monkeypatch.context() as patched:
            patched.setattr(ArtifactRuntime, "BUILD_SECONDS", 0.01)
            pick(word_docx('<w:p><w:r><w:t>Slow</w:t></w:r></w:p>'), "slow.docx", True)
            assert wait_until(notes) == ("slow was imported, but it did not build: "
                                         "the build took longer than 0.01 s and was stopped")
        assert browser.execute_script("return location.search") == "?artifact=memo"

        pick(word_docx('<w:p><w:r><w:t>One</w:t></w:r></w:p>'), "letter.docx", True)
        wait_until(lambda: browser.execute_script("return location.search") == "?artifact=letter",
                   timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        wait_until(lambda: browser.execute_script(
            'return document.querySelector(".artifact-tab.active")?.textContent') == "letter",
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
    finally:
        browser.quit()
        shared.stop()
