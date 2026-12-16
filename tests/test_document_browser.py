from pathlib import Path

import pytest
import yaml

from html_mcp_web.config import load_config
from html_mcp_web.project_server import SharedProjectServer
from tests.html_chrome import CHECK_MARGIN, LAYOUT_CHECK_SECONDS, needs_browser
from tests.test_browser import available_port, get_json, wait_until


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
