from pathlib import Path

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
