import hashlib
import http.server
import json
import os
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml
from selenium.webdriver.common.keys import Keys

from html_mcp_web.config import load_config
from html_mcp_web.kits import CENTER
from html_mcp_web.project_server import SharedProjectServer
from html_mcp_web.server import HtmlReviewServer
from tests import chrome
from tests.chrome import MOD, MOD_ALT, not_in_safari
from tests.html_chrome import (CHECK_MARGIN, LAYOUT_CHECK_SECONDS, READY, READY_SEEN, launch, needs_browser,
                                needs_full_screen)


def available_port() -> int:
    import socket

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def slides_html(text: str = "Selected sentence.") -> str:
    return f'''<!doctype html>
<html><head><meta charset="utf-8"><title>Slides</title></head><body>
<main class="pages">
  <!-- The guard is taller than what it holds, so a subscript nudged below the last line by a
       face of another size does not count as content past it on any host. -->
  <section class="page"><div data-layout-guard style="height: 600px"><h1>First</h1><p id="target">{text}</p>
    <!-- Three lines: the first two live inside a bold run whose subscript dips below the
         baseline. Counting only bare text nodes, or letting the dip glue lines together,
         both undercount. -->
    <p id="subscript" style="width: 300px; font-size: 18px; line-height: 1.2"><b>Optimization History (H<span style="position: relative; top: 14px; font-size: 12px">k−1</span>) is the first line here</b> and only the tail is bare text</p>
    <!-- One line shaped like inline KaTeX: a superscript arrives before the body text, a
         3px vlist row sits just under it, and a big operator's lower limit reaches only
         partway into the text band. Each of these once started a phantom second line. -->
    <p id="mathlike" style="width: 700px; font-size: 18px; line-height: 1.4">node (n<span style="position: relative; top: -9px; font-size: 12px">s</span><span style="position: relative; top: 8px; font-size: 12px">k</span><span style="display: inline-block; width: 10px; height: 3px; vertical-align: -14px"></span>) (5) and <span style="font-size: 26px">&int;</span><span style="position: relative; top: 12px; font-size: 12px">0</span> stays on one line</p>
  </div></section>
  <div class="script-block"><div class="script-text"><p>Speaker script for the first page.</p></div></div>
  <section class="page"><div data-layout-guard><h1>Second</h1><p>Second page.</p></div>
    <table id="metrics" style="width: 400px"><tr><td style="width: 200px">Used<br>Value</td><td style="width: 200px"></td></tr></table>
    <table id="wrapped" style="width: 120px; table-layout: fixed"><tr><td>Automatic wrapping is detected here</td></tr></table>
    <svg id="chart" width="200" height="100" viewBox="0 0 200 100"><rect x="10" y="8" width="180" height="50"/><text x="12" y="88">label</text></svg>
    <!-- Drawn at twice its viewBox, the way a deck's figures are: a Range inside svg text
         reports the whole element once the viewBox scales, and reports it in user units. -->
    <svg id="scaled-chart" width="224" height="60" viewBox="0 0 112 30">
      <text id="svg-words" x="1" y="9" font-size="9">many words in this label</text>
      <text id="svg-lines" x="1" y="18" font-size="7"><tspan id="svg-l1" x="1" dy="0">first svg line</tspan><tspan id="svg-l2" x="1" dy="8">second svg line</tspan></text></svg>
    <table id="hidden" style="width: 420px"><tr><td>alpha</td><td style="display:none">ghost</td><td>beta has much longer content</td></tr></table>
  </section>
</main>
</body></html>'''


def report_html() -> str:
    pages = "".join(
        f'<section class="page"><div data-layout-guard><h1>Report {number}</h1></div></section>'
        for number in range(1, 4)
    )
    return f'<!doctype html><html><head><title>Report</title></head><body><main class="pages">{pages}</main></body></html>'


def problem_html() -> str:
    return '''<!doctype html>
<html><head><meta charset="utf-8"><title>Problems</title></head><body>
<main class="pages"><section class="page">
  <!-- A title too long for its fixed-height bar wraps to a second line, spills above and
       below the bar, and runs under the logo in the bar's corner. -->
  <header data-layout-bar style="display: flex; align-items: center; position: relative; width: 600px; height: 40px">
    <h2 style="flex: 1; margin: 0; font-size: 24px">A page title long enough to wrap onto a second line in this bar</h2>
    <img id="bar-logo" alt="" style="position: absolute; right: 0; top: 4px; width: 120px; height: 32px"
      src="data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACwAAAAAAQABAAACAkQBADs=">
  </header>
  <!-- A logo drawn over the page corner, with the first paragraph below running under it. -->
  <div data-layout-keepout style="position: absolute; left: 0; top: 44px"><img id="corner-logo" alt=""
    style="display: block; width: 60px; height: 24px"
    src="data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACwAAAAAAQABAAACAkQBADs="></div>
  <div data-layout-guard style="width: 900px; height: 180px; overflow: hidden">
    <!-- The formula carries the shape KaTeX emits: a MathML copy holding the TeX source,
         hidden the way KaTeX hides it, beside the glyphs the reader sees. -->
    <p style="font-size: 20px; width: 600px"><span class="katex"><span class="katex-mathml"
      style="position:absolute;clip:rect(1px,1px,1px,1px);width:1px;height:1px;overflow:hidden"
      >\\overline{x}</span><span class="katex-html">x&#8254;</span></span> A deliberately long first line for the layout checker.<br>x</p>
    <!-- A code block's lines are its content as written, so a short last line there is
         no tail to fix. -->
    <pre style="font-size: 20px; width: 600px; white-space: pre-wrap; margin: 0">A verbatim line copied from a log file, kept as written.
x</pre>
    <div><div style="height: 50px">first sibling</div><div style="height: 50px; margin-top: -20px">second sibling</div></div>
    <!-- Borderline cases: both verdicts flip when measured geometry is read at the
         pane's zoom instead of in page pixels. -->
    <!-- The shape runs past the viewBox bottom, which no box-model measurement sees. -->
    <svg id="cut" viewBox="0 -14 400 60" width="400" height="60"><rect x="10" y="0" width="380" height="56"/></svg>
    <!-- A box drawn against the left edge loses the outer half of its border there. The
         one beside it keeps half its stroke width inside the edge, which is enough. -->
    <svg id="edge-border" viewBox="0 0 400 60" width="400" height="60">
      <rect x="0" y="10" width="150" height="40" fill="none" stroke="#333" stroke-width="2"/>
      <rect x="200" y="10" width="199" height="40" fill="none" stroke="#333" stroke-width="2"/>
    </svg>
    <!-- Declares a box twice the width of what it draws, so half the strip is held idle. -->
    <svg id="idle" viewBox="0 0 800 80" width="800" height="80"><rect x="10" y="10" width="380" height="60"/></svg>
    <!-- The drawing fills its viewBox, but the element box is a different shape, so the
         rendering keeps the viewBox's proportions and leaves a band at each side. Nothing
         inside the viewBox is idle, which is why measuring the viewBox alone misses it. -->
    <svg id="banded" viewBox="0 0 100 200" width="400" height="100"><rect x="0" y="0" width="100" height="200"/></svg>
    <!-- One label grew into the next one's place; the pair below it is merely adjacent. -->
    <svg id="collide" viewBox="0 0 800 120" width="800" height="120">
      <text x="20" y="30" font-size="16">after routing with a commercial tool</text>
      <text x="180" y="30" font-size="16">extracted from the real path</text>
      <text x="20" y="70" font-size="16">first line of a stacked pair</text>
      <text x="20" y="88" font-size="16">second line of a stacked pair</text>
      <rect x="0" y="100" width="800" height="18" fill="none" stroke="#333"/>
      <text x="20" y="114" font-size="14">a label inside a box is normal</text>
    </svg>
    <!-- Labels on boxes: the first runs past its box's right side, the second is centred
         in a translated group and runs past both sides, the third fits, and the fourth
         sits on no box at all. -->
    <svg id="boxed" viewBox="0 0 400 160" width="400" height="160">
      <rect x="10" y="10" width="120" height="30" fill="none" stroke="#333"/>
      <text x="14" y="30" font-size="14">a sentence far too long for the box it sits in</text>
      <g transform="translate(200, 100)">
        <rect x="0" y="10" width="60" height="30" fill="none" stroke="#333"/>
        <text x="30" y="30" font-size="12" text-anchor="middle">centred and wider than its box</text>
      </g>
      <rect x="10" y="60" width="200" height="30" fill="none" stroke="#333"/>
      <text x="14" y="80" font-size="14">fits</text>
      <text x="14" y="155" font-size="14">a label on no box is left alone even if long</text>
    </svg>
    <!-- Labels on shapes: the first stands on its baseline at its circle's middle, the
         second is centred by data-center, and the third is a caption alone in a panel. -->
    <svg id="ondot" viewBox="0 0 300 120" width="300" height="120">
      <circle cx="30" cy="30" r="12" fill="none" stroke="#333"/>
      <text x="30" y="30" font-size="16" text-anchor="middle">+</text>
      <circle cx="90" cy="30" r="12" fill="none" stroke="#333"/>
      <text x="90" y="30" font-size="16" data-center>+</text>
      <rect x="150" y="2" width="140" height="116" fill="none" stroke="#333"/>
      <text x="220" y="110" font-size="12" text-anchor="middle">caption</text>
    </svg>
    <!-- Labels set off their box's middle on purpose: the first of two lines, the second
         with a subscript, and words beside an icon. -->
    <svg id="beside" viewBox="0 0 300 40" width="300" height="40">
      <rect x="2" y="2" width="130" height="36" fill="none" stroke="#333"/>
      <text x="67" y="17" font-size="11" text-anchor="middle">driver D</text>
      <text x="67" y="32" font-size="11" text-anchor="middle">C<tspan dy="3" font-size="9">D</tspan></text>
      <rect x="150" y="2" width="140" height="30" fill="none" stroke="#333"/>
      <path d="M156,10 L170,10 L170,24" fill="none" stroke="#333"/>
      <text x="235" y="21" font-size="12" text-anchor="middle">beside an icon</text>
    </svg>
    <!-- An arrow whose tip stops at the first letter of its label, and one that stops at
         a circle with a sign in it, which the circle's border keeps apart. -->
    <svg id="touch" viewBox="0 0 300 60" width="300" height="60">
      <defs><marker id="touch-head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,0 L10,5 L0,10 z"/></marker></defs>
      <line x1="10" y1="20" x2="100" y2="20" stroke="#333" marker-end="url(#touch-head)"/>
      <text x="100" y="24" font-size="12">label</text>
      <line x1="10" y1="45" x2="188" y2="45" stroke="#333" marker-end="url(#touch-head)"/>
      <circle cx="200" cy="45" r="12" fill="#fff" stroke="#333"/>
      <text x="200" y="45" font-size="16" data-center>+</text>
    </svg>
    <!-- A marker parked outside the viewBox is painted where the line references it, and
         a box whose border sits half a stroke inside the edge keeps all of it. Neither is a
         cut drawing. -->
    <svg id="quiet" viewBox="0 0 400 60" width="400" height="60">
      <defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="4" refY="4" orient="auto">
        <path d="M0,0 L8,4 L0,8 z"/></marker></defs>
      <line x1="20" y1="30" x2="380" y2="30" stroke="#333" stroke-width="3" marker-end="url(#arrow)"/>
      <rect x="1" y="1" width="120" height="58" fill="none" stroke="#333" stroke-width="2"/>
    </svg>
    <!-- A return arrow enters the first box on its right side, where the box's output
         leaves, while its other sides are free. Two forward inputs enter the box below on
         one side, a normal fan-in. The last arrow runs over a label just before its box. -->
    <svg id="arrows" viewBox="0 0 460 210" width="460" height="210">
      <defs><marker id="head" markerWidth="10" markerHeight="10" refX="9" refY="5" orient="auto">
        <path d="M0,0 L10,5 L0,10 z"/></marker></defs>
      <rect x="10" y="10" width="100" height="60" fill="#fff" stroke="#333"/>
      <rect x="170" y="10" width="100" height="60" fill="#fff" stroke="#333"/>
      <path d="M110,40 L168,40" fill="none" stroke="#333" stroke-width="2" marker-end="url(#head)"/>
      <path d="M220,70 L220,100 L130,100 L130,55 L112,55" fill="none" stroke="#333" stroke-width="2" marker-end="url(#head)"/>
      <rect x="10" y="120" width="60" height="30" fill="#fff" stroke="#333"/>
      <rect x="10" y="165" width="60" height="30" fill="#fff" stroke="#333"/>
      <rect x="150" y="130" width="100" height="60" fill="#fff" stroke="#333"/>
      <path d="M70,135 L100,135 L100,150 L148,150" fill="none" stroke="#333" stroke-width="2" marker-end="url(#head)"/>
      <path d="M70,180 L100,180 L100,170 L148,170" fill="none" stroke="#333" stroke-width="2" marker-end="url(#head)"/>
      <rect x="380" y="20" width="60" height="40" fill="#fff" stroke="#333"/>
      <text x="345" y="44" font-size="12">note</text>
      <path d="M300,40 L378,40" fill="none" stroke="#333" stroke-width="2" marker-end="url(#head)"/>
    </svg>
    <!-- Two boxes side by side joined both ways on parallel lanes, the forward one above
         and the return below, between the same two sides: a loop's usual drawing. -->
    <svg id="lanes" viewBox="0 0 400 100" width="400" height="100">
      <defs><marker id="lane-head" markerWidth="10" markerHeight="10" refX="9" refY="5" orient="auto">
        <path d="M0,0 L10,5 L0,10 z"/></marker></defs>
      <rect x="20" y="20" width="120" height="60" fill="#fff" stroke="#333"/>
      <rect x="260" y="20" width="120" height="60" fill="#fff" stroke="#333"/>
      <path d="M140,40 L258,40" fill="none" stroke="#333" stroke-width="2" marker-end="url(#lane-head)"/>
      <path d="M260,60 L142,60" fill="none" stroke="#333" stroke-width="2" marker-end="url(#lane-head)"/>
    </svg>
    <!-- An output leaves its box by the right side in a 15-unit stub and turns down past
         the box's bottom side, which it could have left by directly. Below, a branch splits
         two units above the second of two stacked boxes and enters it from the left, which
         is normal. -->
    <svg id="detours" viewBox="0 0 620 200" width="620" height="200">
      <defs><marker id="tip" markerWidth="10" markerHeight="10" refX="9" refY="5" orient="auto">
        <path d="M0,0 L10,5 L0,10 z"/></marker></defs>
      <rect x="10" y="10" width="100" height="40" fill="#fff" stroke="#333"/>
      <path d="M110,30 L125,30 L125,80 L300,80" fill="none" stroke="#333" stroke-width="1.5" marker-end="url(#tip)"/>
      <rect x="130" y="100" width="100" height="24" fill="#fff" stroke="#333"/>
      <rect x="130" y="128" width="100" height="24" fill="#fff" stroke="#333"/>
      <path d="M110,126 L110,140 L128,140" fill="none" stroke="#333" stroke-width="1.5" marker-end="url(#tip)"/>
      <!-- An input rises from below its box and turns into the left side through an
           18-unit stub, where entering the bottom side straight up is simpler. -->
      <rect x="300" y="100" width="100" height="40" fill="#fff" stroke="#333"/>
      <path d="M250,190 L280,190 L280,120 L298,120" fill="none" stroke="#333" stroke-width="1.5" marker-end="url(#tip)"/>
      <!-- A step from one box's right side to the left side of a box above and to its right,
           turning in the gap between them, which is normal. -->
      <rect x="420" y="120" width="50" height="40" fill="#fff" stroke="#333"/>
      <rect x="500" y="40" width="100" height="40" fill="#fff" stroke="#333"/>
      <path d="M470,140 L485,140 L485,60 L498,60" fill="none" stroke="#333" stroke-width="1.5" marker-end="url(#tip)"/>
    </svg>
    <p id="ordinary" style="font-size: 20px; width: 900px">This second paragraph wraps onto
      two lines as well, and its final line carries a perfectly ordinary amount of text.</p>
    <!-- One line tall, but the box set low at the end sits too far under the text for the
         rects to group as one line. Nothing here wastes a line: the block is one line. -->
    <p id="dipped" style="font-size: 15px; line-height: 1.55; width: 900px">A line that ends
      with a small box set low<span style="position: relative; top: 19px; font-size: 12px">k</span></p>
    <div id="near-pair"><div style="height: 40px">third sibling</div>
      <div id="near-second" style="height: 40px; margin-top: -6px">fourth sibling</div></div>
    <div style="height: 300px">overflow</div>
  </div>
</section></main>
</body></html>'''.replace("</body>", f"<script>{CENTER.read_text(encoding='utf-8')}</script></body>")


def wait_until(check, timeout: float = 15.0, seen=None):
    """Wait for check() to answer truly, and give its answer. When it does not in time, the
    failure says its last answer, and what seen() then gives when a seen is passed."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = check()
            if last:
                return last
        except Exception as error:
            last = error
        time.sleep(0.1)
    if seen is not None:
        try:
            last = f"{last}; seen: {seen()}"
        except Exception as error:
            last = f"{last}; seen: {error!r}"
    raise AssertionError(f"condition was not met: {last}")


def get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


def post_json(url: str, payload: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


@needs_browser
def test_browser_review_contract(tmp_path: Path) -> None:
    slides = tmp_path / "slides.html"
    report = tmp_path / "paper" / "report.html"
    report.parent.mkdir()
    slides.write_text(slides_html(), encoding="utf-8")
    report.write_text(report_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {
            "slides": {"layout": "slides", "main": "slides.html"},
            "report": {"layout": "report", "main": "paper/report.html"},
        },
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")

    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        base = f"http://127.0.0.1:{port}"
        browser.navigate(base)

        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        assert browser.execute_script('''
          const button = document.querySelector("#call-agent-btn");
          return [button.classList.contains("agent-offline"), button.disabled,
            button.getAttribute("aria-label"), button.title, getComputedStyle(button).color];
        ''') == [True, False, "Queue call for agent",
                 f"No agent is listening. The call will be queued until one connects ({MOD_ALT}+Enter)", "rgb(180, 74, 67)"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiter = pool.submit(lambda: urllib.request.urlopen(
                f"{base}/wait-review?listener=one&pid={os.getpid()}", timeout=10).read())
            wait_until(lambda: browser.execute_script('''
              const button = document.querySelector("#call-agent-btn");
              return button.classList.contains("agent-ready")
                && button.getAttribute("aria-label") === "Call agent"
                && button.title === `Call the agent (${arguments[0]}+Enter)`
                && getComputedStyle(button).color === "rgb(79, 119, 88)";
            ''', script_args=[MOD_ALT]))
            browser.execute_script('document.querySelector("#call-agent-btn").click()')
            wait_until(lambda: browser.execute_script(
                'return document.querySelector("#call-agent-word").textContent === "Called"'))
            assert waiter.result(timeout=10).startswith(b"[review]")
        wait_until(lambda: browser.execute_script('''
          const button = document.querySelector("#call-agent-btn");
          return button.classList.contains("agent-offline") && !button.disabled;
        '''))
        # Ctrl+Alt+Enter presses the bell.
        browser.execute_script('document.body.dispatchEvent(new KeyboardEvent("keydown",'
                               ' {key: "Enter", ctrlKey: true, altKey: true, bubbles: true}))')
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#call-agent-word").textContent === "Queued"'))
        state = get_json(f"{base}/state")
        slides_state = state["artifacts"]["slides"]
        assert slides_state["layout_check"] == {
            "checked_revision": slides_state["revision"],
            "errors": [],
            "warnings": [],
            "room": {},  # nothing to answer, so no page is measured for room
        }
        assert slides_state["space_revision"] == slides_state["revision"]
        measured_page = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=1&clearance=12"
        )
        target_block = next(child for child in measured_page["children"] if child["element"] == "p#target")
        assert target_block["bbox"][2] > 0
        measured_text = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=1&clearance=0"
            f"&target={target_block['ref']}"
        )
        assert measured_text["kind"] == "text"
        assert measured_text["text"]["line_count"] == 1
        subscript_block = next(child for child in measured_page["children"] if child["element"] == "p#subscript")
        measured_subscript = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=1&clearance=0"
            f"&target={subscript_block['ref']}"
        )
        assert measured_subscript["text"]["line_count"] == 3
        mathlike_block = next(child for child in measured_page["children"] if child["element"] == "p#mathlike")
        measured_mathlike = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=1&clearance=0"
            f"&target={mathlike_block['ref']}"
        )
        assert measured_mathlike["text"]["line_count"] == 1
        assert measured_text["content_bbox"] is not None
        measured_second_page = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=2&clearance=0"
        )
        table_block = next(
            child for child in measured_second_page["children"] if child["element"] == "table#metrics"
        )
        measured_table = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=2&clearance=0"
            f"&target={table_block['ref']}"
        )
        assert [(cell["row"], cell["column"]) for cell in measured_table["children"]] == [(1, 1), (1, 2)]
        width_constraints = measured_table["width_constraints"]
        assert width_constraints["current_width"] == pytest.approx(400, abs=1)
        assert width_constraints["min_no_wrap_width"] < width_constraints["current_width"]
        assert width_constraints["reducible_width"] > 0
        assert width_constraints["allowed_width_range"] == [
            width_constraints["min_no_wrap_width"],
            width_constraints["current_width"],
        ]
        assert width_constraints["wrapped_cells"] == []
        assert {cell["ref"] for cell in width_constraints["constraint_cells"]}.issubset(
            {cell["ref"] for cell in measured_table["children"]}
        )
        empty_cell = measured_table["children"][1]
        measured_empty_cell = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=2&clearance=0"
            f"&target={empty_cell['ref']}"
        )
        assert measured_empty_cell["content_bbox"] is None
        assert measured_empty_cell["unused_ratio"] == 1.0

        wrapped_table = next(
            child for child in measured_second_page["children"] if child["element"] == "table#wrapped"
        )
        measured_wrapped_table = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=2&clearance=0"
            f"&target={wrapped_table['ref']}"
        )
        wrapped_constraints = measured_wrapped_table["width_constraints"]
        assert wrapped_constraints["min_no_wrap_width"] > wrapped_constraints["current_width"]
        assert wrapped_constraints["reducible_width"] == 0
        assert wrapped_constraints["required_expansion"] > 0
        assert wrapped_constraints["allowed_width_range"] is None
        assert wrapped_constraints["wrapped_cells"] == [measured_wrapped_table["children"][0]["ref"]]

        svg_block = next(
            child for child in measured_second_page["children"] if child["element"] == "svg#chart"
        )
        assert svg_block["kind"] == "object"
        measured_svg = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=2&clearance=0"
            f"&target={svg_block['ref']}"
        )
        assert measured_svg["children"] == []
        # The drawing occupies a corner of its box, so the rest reads as free space.
        assert measured_svg["content_bbox"] != measured_svg["bbox"]
        assert 0.0 < measured_svg["unused_ratio"] < 1.0
        assert measured_svg["edge_space"]["right"] > 0
        assert measured_svg["edge_space"]["bottom"] > 0

        hidden_table = next(
            child for child in measured_second_page["children"] if child["element"] == "table#hidden"
        )
        measured_hidden_table = get_json(
            f"{base}/artifacts/slides/space?revision={slides_state['revision']}&page=2&clearance=0"
            f"&target={hidden_table['ref']}"
        )
        assert [(cell["row"], cell["column"]) for cell in measured_hidden_table["children"]] == [(1, 1), (1, 3)]
        hidden_constraints = measured_hidden_table["width_constraints"]
        assert hidden_constraints["wrapped_cells"] == []
        assert hidden_constraints["allowed_width_range"] == [
            hidden_constraints["min_no_wrap_width"],
            hidden_constraints["current_width"],
        ]
        column_widths = {
            cell["column"]: cell["min_no_wrap_width"] for cell in hidden_constraints["constraint_cells"]
        }
        assert column_widths[3] > 100

        # Enter in the compose text posts the comment.
        browser.set_window_rect(x=0, y=0, width=1500, height=1000)
        browser.find_element("css selector", "#more-btn").click()
        browser.find_element("css selector", "#artifact-comment-btn").click()
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#compose-dialog").open === true'))
        assert browser.execute_script('return document.querySelector("#more-menu").hidden') is True
        wait_until(lambda: browser.execute_script('''
          return document.activeElement === document.querySelector("#compose-text");
        '''))
        text_area = browser.find_element("css selector", "#compose-text")
        # Shift with enter writes a line.
        text_area.send_keys("Posted with")
        text_area.send_keys(Keys.SHIFT + Keys.ENTER)
        text_area.send_keys("the keyboard")
        assert browser.execute_script(
            'return document.querySelector("#compose-dialog").open === true')
        assert browser.execute_script(
            'return document.querySelector("#compose-text").value') == "Posted with\nthe keyboard"
        # Enter sends, so the hand never leaves the keyboard.
        text_area.send_keys(Keys.ENTER)
        keyboard_comment = wait_until(lambda: next(
            (comment for comment in get_json(f"{base}/artifacts/slides/comments")["comments"]
             if comment["thread"][0]["text"] == "Posted with\nthe keyboard"), None))
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#compose-dialog").open === false'))
        # A reply is sent the same way: shift with enter writes a line, enter sends. Done on
        # the comment this block deletes, so the counts asserted later are untouched.
        card = f"[data-comment-id=\"{keyboard_comment['id']}\"]"
        wait_until(lambda: browser.execute_script(
            f'return document.querySelector(\'{card}\') !== null'))
        browser.execute_script(f'''
          document.querySelector(\'{card} .cmt-head\').click();
          const buttons = document.querySelector(\'{card}\').querySelectorAll("button");
          Array.from(buttons).find((button) => button.textContent === "Reply").click();
          document.querySelector(\'{card} .cmt-form-input\').focus();
        ''')
        reply_box = browser.find_element("css selector", f"{card} .cmt-form-input")
        reply_box.send_keys("Read it")
        reply_box.send_keys(Keys.SHIFT + Keys.ENTER)
        reply_box.send_keys("and fixed it")
        assert browser.execute_script(
            f'return document.querySelector(\'{card} .cmt-form-input\').value;'
        ) == "Read it\nand fixed it"
        # An Enter that ends a word an input method is still composing sends once composing ends.
        composing = browser.execute_script(f'''
          const box = document.querySelector(\'{card} .cmt-form-input\');
          const event = new KeyboardEvent("keydown", {{key: "Enter", isComposing: true, bubbles: true, cancelable: true}});
          box.dispatchEvent(event);
          return [event.defaultPrevented, box.isConnected];
        ''')
        assert composing == [False, True]
        browser.execute_script(f'''
          document.querySelector(\'{card} .cmt-form-input\')
            .dispatchEvent(new CompositionEvent("compositionend", {{data: "가"}}));
        ''')
        wait_until(lambda: any(
            entry["text"] == "Read it\nand fixed it"
            for entry in get_json(
                f"{base}/artifacts/slides/comments/{keyboard_comment['id']}")["thread"]))

        # The rest of the run expects the sidebar to hold only the anchored comment below.
        delete = urllib.request.Request(
            f"{base}/artifacts/slides/comments/{keyboard_comment['id']}", method="DELETE")
        with urllib.request.urlopen(delete, timeout=3):
            pass
        wait_until(lambda: browser.execute_script(
            'return document.querySelectorAll("[data-comment-id]").length === 0'))

        # The Scripts button hides and shows the speaker-script blocks, and the choice
        # survives a reload of the artifact.
        script_visible = ('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const block = doc.querySelector("main.pages > .script-block");
          return block !== null && doc.defaultView.getComputedStyle(block).display !== "none";
        ''')
        wait_until(lambda: browser.execute_script('return !document.querySelector("#scripts-btn").disabled'))
        assert browser.execute_script(script_visible)
        browser.find_element("css selector", "#scripts-btn").click()
        wait_until(lambda: not browser.execute_script(script_visible))
        browser.execute_script('document.querySelector("#artifact-frame").contentWindow.location.reload();')
        time.sleep(1.5)
        wait_until(lambda: not browser.execute_script(script_visible))
        browser.find_element("css selector", "#scripts-btn").click()
        wait_until(lambda: browser.execute_script(script_visible))

        # Where the button that starts a comment came out: against the words it belongs to,
        # and against the pane that has to hold all of it.
        measure_selection_button = '''
          const pane = document.querySelector("#artifact-pane").getBoundingClientRect();
          const frame = document.querySelector("#artifact-frame").getBoundingClientRect();
          const words = document.querySelector("#artifact-frame").contentWindow
            .getSelection().getRangeAt(0).getBoundingClientRect();
          const button = document.querySelector("#selection-menu").getBoundingClientRect();
          return {fromLeft: button.left - (frame.left + words.left),
                  belowWords: button.top - (frame.top + words.bottom),
                  wouldOverflow: frame.top + words.bottom + 8 + button.height > pane.bottom - 8,
                  inside: button.left >= pane.left && button.right <= pane.right
                          && button.top >= pane.top && button.bottom <= pane.bottom,
                  pane: [pane.left, pane.top, pane.right, pane.bottom],
                  button: [button.left, button.top, button.right, button.bottom],
                  words: [frame.left + words.left, frame.top + words.top, frame.left + words.right,
                          frame.top + words.bottom],
                  pageScrolled: [document.scrollingElement.scrollLeft, document.scrollingElement.scrollTop]};
        '''

        # A phone holds a word to select it and sends no mouseup, so the selection alone
        # has to bring the button out; the words were highlighted and nothing appeared.
        browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const words = doc.querySelector("#target").firstChild;
          const selection = view.getSelection();
          selection.removeAllRanges();
          const range = doc.createRange();
          range.setStart(words, 0);
          range.setEnd(words, 8);
          selection.addRange(range);          // no mouseup follows, as on a touch screen
        ''')
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        # It comes out under the words, against their left edge, where the hand that made the
        # selection already is.
        placed = browser.execute_script(measure_selection_button)
        assert abs(placed["fromLeft"]) <= 2, placed
        assert 0 <= placed["belowWords"] <= 12, placed
        assert placed["inside"], placed

        # At the bottom edge the same placement would hang the button off the pane, so it
        # goes above the words instead and stays whole. The words are selected once the scroll to
        # them has been told of, which takes the button away.
        browser.driver.execute_async_script('''
          const done = arguments[0];
          const view = document.querySelector("#artifact-frame").contentWindow;
          view.getSelection().removeAllRanges();
          view.document.querySelector("#hidden td").scrollIntoView({block: "end"});
          requestAnimationFrame(() => requestAnimationFrame(done));
        ''')
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#selection-menu").classList.contains("hidden")'))
        browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const cell = doc.querySelector("#hidden td").firstChild;
          const selection = view.getSelection();
          const range = doc.createRange();
          range.setStart(cell, 0);
          range.setEnd(cell, 5);
          selection.addRange(range);
          doc.dispatchEvent(new view.MouseEvent("mouseup", {bubbles: true}));
        ''')
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        edge = browser.execute_script(measure_selection_button)
        assert edge["wouldOverflow"], edge  # the words really are at the bottom of the pane
        assert edge["inside"], edge         # and the whole button is still on it
        assert edge["belowWords"] < 0, edge  # because it went above them

        browser.execute_script(
            'document.querySelector("#artifact-frame").contentWindow.getSelection().removeAllRanges();')

        # A drag across a formula can leave a browser in cell selection, one range per cell,
        # because KaTeX draws stacked parts as an inline table. The button used to want
        # exactly one range and stayed hidden; the reader had selected something either way.
        # A browser that holds one range at a time, as Chrome does, keeps the first.
        split_selection = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const words = doc.querySelector("#target").firstChild;
          const selection = view.getSelection();
          selection.removeAllRanges();
          for (const [from, to] of [[0, 3], [5, 8]]) {
            const piece = doc.createRange();
            piece.setStart(words, from);
            piece.setEnd(words, to);
            selection.addRange(piece);
          }
          doc.dispatchEvent(new view.MouseEvent("mouseup", {bubbles: true}));
          return selection.rangeCount;
        ''')
        assert split_selection in (1, 2)
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))

        # Released on the edge between two inline boxes, which a rendered formula is full
        # of, the drag leaves the element as the boundary and the offset counting its
        # children. The reader sees the selection highlighted either way.
        element_boundary = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const line = doc.querySelector("#subscript");
          const selection = view.getSelection();
          selection.removeAllRanges();
          const range = doc.createRange();
          range.setStart(line, 0);           // the element, not a text node
          range.setEnd(line.lastChild, 4);
          selection.addRange(range);
          doc.dispatchEvent(new view.MouseEvent("mouseup", {bubbles: true}));
          const found = selection.getRangeAt(0);
          return {start: found.startContainer.nodeName, quote: selection.toString().slice(0, 20)};
        ''')
        assert element_boundary["start"] == "P"  # an element boundary, as the drag leaves it
        assert element_boundary["quote"].strip()
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        browser.execute_script(
            'document.querySelector("#artifact-frame").contentWindow.getSelection().removeAllRanges();')

        # The context stored around a selection keeps blocks apart: the cell "Used" carries
        # the heading before it in its prefix, and without the break they read as one word.
        browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const cell = doc.querySelector("#metrics td").firstChild;
          const selection = view.getSelection();
          selection.removeAllRanges();
          const range = doc.createRange();
          range.setStart(cell, 0);
          range.setEnd(cell, 4);
          selection.addRange(range);
          doc.dispatchEvent(new view.MouseEvent("mouseup", {bubbles: true}));
        ''')
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        browser.find_element("css selector", "#selection-comment-btn").click()
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#compose-dialog").open === true'))
        browser.find_element("css selector", "#compose-text").send_keys("Separator check")
        browser.find_element("css selector", "#compose-submit").click()
        separated = wait_until(lambda: next(
            (comment for comment in get_json(f"{base}/artifacts/slides/comments")["comments"]
             if comment["thread"][0]["text"] == "Separator check"), None))
        # The server keeps a comment before the page has its answer, and with the answer the
        # page closes the compose box and lets the selection go. Once the box is closed
        # nothing of the post is left to land on the words the next step selects.
        compose_closed = 'return document.querySelector("#compose-dialog").open === false'
        wait_until(lambda: browser.execute_script(compose_closed))
        stored = get_json(f"{base}/artifacts/slides/comments/{separated['id']}")
        assert stored["anchor"]["quote"] == "Used"
        assert "\n" in stored["anchor"]["prefix"]
        assert stored["anchor"]["prefix"].split("\n")[-1] == ""  # the cell starts its own block
        delete = urllib.request.Request(
            f"{base}/artifacts/slides/comments/{separated['id']}", method="DELETE")
        with urllib.request.urlopen(delete, timeout=3):
            pass
        wait_until(lambda: browser.execute_script(
            'return document.querySelectorAll(".cmt").length === 0'))

        # A DOM range and a JavaScript string both count UTF-16 units.  Its boundary can
        # therefore sit before, between, or after the two units of an astral-plane
        # character.  The second such character also puts the 120-unit context cutoff at
        # those same three positions.  Exercise the browser payload and the UTF-8 comment
        # store together: neither the selected quote nor its context may contain half a
        # surrogate pair.
        boundary_cases = [
            ("before", 6, 118, "before", "𝜃" + "x" * 118),
            ("inside", 7, 119, "before𝜃", "x" * 119),
            ("after", 8, 118, "before𝜃", "x" * 118 + "𝜃"),
        ]
        for label, selection_end, filler_length, expected_quote, expected_suffix in boundary_cases:
            browser.execute_script('''
              const frame = document.querySelector("#artifact-frame");
              const doc = frame.contentDocument;
              const view = frame.contentWindow;
              const paragraph = doc.createElement("p");
              paragraph.id = "unicode-boundary";
              paragraph.textContent = "before𝜃" + "x".repeat(arguments[1]) + "𝜃tail";
              doc.querySelector("section.page [data-layout-guard]").prepend(paragraph);
              // A scroll hides the button, and the frame's scroll event can come some drawings
              // after the scroll: the words are selected once it has come, as a reader selects
              // them.
              const scrolled = new Promise((done) => view.addEventListener("scroll", done, {once: true}));
              const top = view.scrollY;
              paragraph.scrollIntoView({block: "center"});
              const heard = view.scrollY === top ? Promise.resolve() : scrolled;
              const end = arguments[0];
              return heard.then(() => new Promise((done) => view.requestAnimationFrame(() => view.requestAnimationFrame(() => {
                const range = doc.createRange();
                range.setStart(paragraph.firstChild, 0);
                range.setEnd(paragraph.firstChild, end);
                const selection = view.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
                doc.dispatchEvent(new view.MouseEvent("mouseup", {bubbles: true}));
                done(true);
              }))));
            ''', script_args=[selection_end, filler_length])
            wait_until(lambda: browser.execute_script(
                'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
            browser.execute_script('document.querySelector("#selection-comment-btn").click();')
            wait_until(lambda: browser.execute_script(
                'return document.querySelector("#compose-dialog").open === true'))
            comment_text = f"Unicode boundary {label}"
            browser.find_element("css selector", "#compose-text").send_keys(comment_text)
            browser.find_element("css selector", "#compose-submit").click()
            created = wait_until(lambda: next(
                (item for item in get_json(f"{base}/artifacts/slides/comments")["comments"]
                 if item["thread"][0]["text"] == comment_text), None))
            wait_until(lambda: browser.execute_script(compose_closed))
            assert created["anchor"]["quote"] == expected_quote
            assert created["anchor"]["suffix"] == expected_suffix
            json.dumps(created["anchor"], ensure_ascii=False).encode("utf-8")
            delete = urllib.request.Request(
                f"{base}/artifacts/slides/comments/{created['id']}", method="DELETE")
            with urllib.request.urlopen(delete, timeout=3):
                pass
            browser.execute_script('''
              document.querySelector("#artifact-frame").contentDocument
                .querySelector("#unicode-boundary")?.remove();
            ''')
            wait_until(lambda: browser.execute_script(
                'return document.querySelectorAll(".cmt").length === 0'))

        anchor = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const node = doc.querySelector("#target").firstChild;
          const path = [];
          for (let current = node; current !== doc.body; current = current.parentNode) {
            path.push(Array.prototype.indexOf.call(current.parentNode.childNodes, current));
          }
          path.reverse();
          return {path, text: node.nodeValue};
        ''')
        comment = post_json(f"{base}/artifacts/slides/comments", {
            "anchor": {
                "kind": "text",
                "quote": anchor["text"],
                "prefix": "",
                "suffix": "",
                "start": {"path": anchor["path"], "offset": 0},
                "end": {"path": anchor["path"], "offset": len(anchor["text"])},
                "artifact_digest": slides_state["artifact_digest"],
            },
            "text": "Keep this attached",
        })
        wait_until(lambda: browser.execute_script(
            'return document.querySelectorAll(".cmt").length === 1'))
        wait_until(lambda: browser.execute_script('''
          return document.querySelector("#artifact-frame").contentDocument
            .querySelectorAll(".html-mcp-highlight").length > 0;
        '''))
        # A page's own spacing between blocks, as a report's div + div sets it, does not
        # move the marks laid over its letters: the layer and its marks are divs too.
        shift = browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const style = doc.createElement("style");
          style.textContent = "* + div { margin-top: 20px; }";
          doc.head.appendChild(style);
          const range = doc.createRange();
          range.selectNodeContents(doc.querySelector("#target"));
          const letters = range.getClientRects()[0];
          const mark = doc.querySelector(".html-mcp-highlight").getBoundingClientRect();
          style.remove();
          return [mark.left - letters.left, mark.top - letters.top];
        ''')
        assert all(abs(value) <= 1 for value in shift), shift

        browser.execute_script(f'''
          document.querySelector("[data-comment-id=\\"{comment["id"]}\\"] .cmt-head").click();
          const card = document.querySelector("[data-comment-id=\\"{comment["id"]}\\"]");
          Array.from(card.querySelectorAll("button")).find((button) => button.textContent === "Reply").click();
          const input = document.querySelector("[data-comment-id=\\"{comment["id"]}\\"] .cmt-form-input");
          input.value = "Preserved draft";
          input.dispatchEvent(new Event("input", {{bubbles: true}}));
          input.focus();
        ''')

        slides.write_text(slides_html("Before Selected sentence. After"), encoding="utf-8")
        wait_until(lambda: get_json(f"{base}/state")["artifacts"]["slides"]["revision"] > slides_state["revision"])
        wait_until(lambda: browser.execute_script('''
          return document.querySelector("#artifact-frame").contentDocument
            .querySelectorAll(".html-mcp-highlight").length > 0;
        '''))
        assert not browser.execute_script(
            f'return document.querySelector("[data-comment-id=\\"{comment["id"]}\\"] .stale") !== null')
        assert browser.execute_script(f'''
          const input = document.querySelector("[data-comment-id=\\"{comment["id"]}\\"] .cmt-form-input");
          return input?.value === "Preserved draft" && document.activeElement === input;
        ''')

        slides.write_text(problem_html(), encoding="utf-8")
        changed_revision = wait_until(
            lambda: get_json(f"{base}/state")["artifacts"]["slides"]["revision"] > slides_state["revision"] + 1
            and get_json(f"{base}/state")["artifacts"]["slides"]["revision"])
        errors = wait_until(lambda: (
            get_json(f"{base}/state")["artifacts"]["slides"]["layout_check"]["errors"]
            if get_json(f"{base}/state")["artifacts"]["slides"]["layout_check"]["checked_revision"] == changed_revision
            else None
        ), timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        assert any("overflows its content area" in error for error in errors)
        assert any(re.search(r"title bar text overflows its bar by \d+px", error) for error in errors)
        assert any("title bar text overlaps <img#bar-logo>" in error for error in errors)
        assert any("runs into the corner <img#corner-logo>" in error for error in errors)
        # The page that spills is measured for room, so the answer to an overflow can be a
        # move rather than a cut.
        assert "1" in get_json(f"{base}/state")["artifacts"]["slides"]["layout_check"]["room"]
        # The block is named by what the slide shows. KaTeX's hidden MathML copy holds the
        # TeX source, and taking it along named a bullet after markup its writer cannot find.
        tail_error = next(error for error in errors if "wastes its last line" in error)
        assert "overline" not in tail_error
        assert "A deliberately long" in tail_error
        # The error itself says which block and by how much, so the fix needs no
        # drill-down first and no second round to learn the amount.
        assert re.search(r"on a \d+px tail", tail_error)
        # The words on that line are in it too, the ones the fix has to bring back up.
        assert 'tail "x"' in tail_error
        assert re.search(r"\[p1:\d+(\.\d+)*\]$", tail_error)
        assert not any("A verbatim line" in error for error in errors)
        cut_error = next(error for error in errors if "svg#cut>" in error)
        assert re.search(r"\[p1:\d+(\.\d+)*\]$", cut_error)
        assert any("overlaps its sibling" in error for error in errors)
        assert any("div#near-second" in error for error in errors)
        assert not any("This second paragraph" in error for error in errors)
        assert not any("p#dipped" in error or "A line that ends" in error for error in errors)
        assert any("svg#cut> draws outside its viewBox and is cut off (bottom by 10)" in error
                   for error in errors)
        # The border against the left edge is cut, the one half a stroke inside is not, and the
        # geometry fits, so this is the only report for that svg.
        edge = [error for error in errors if "svg#edge-border>" in error]
        assert len(edge) == 1 and "cuts off the border of 1 shape at its viewBox edge" in edge[0], edge
        assert "<rect> at (0,10) cut at the left)" in edge[0] and "right" not in edge[0], edge
        assert not any("svg#quiet" in error for error in errors)
        # A return arrow that crowds a busy side while another side is free is reported with
        # its box and the connection beside it. A fan-in of forward inputs is not.
        returns = [error for error in errors if "return arrow" in error]
        assert len(returns) == 1
        assert "(220,70)→(112,55) enters the box at (10,10) on its right side beside (110,40)→(168,40)" in returns[0]
        assert "left and top and bottom sides are clear" in returns[0]
        # Its partner on a parallel lane between the same two sides is no crowding.
        assert not any("svg#lanes" in error for error in errors)
        heads = [error for error in errors if "svg#arrows" in error and "arrowhead of" in error]
        assert len(heads) == 1 and 'runs over the label "note"' in heads[0]
        # A stub and a turn past another side of the same box is reported with the side to
        # use. A branch that splits just above stacked boxes is not, nor is a step between
        # facing sides of two boxes that turns in the gap between them.
        detours = [error for error in errors if "svg#detours" in error and "connector (" in error]
        assert len(detours) == 2
        assert any("connector (110,30)→(300,80) leaves the box at (10,10) by its right side, turns after "
                   "15 units and passes its bottom side. Leave by the bottom side" in error for error in detours)
        # The side defaults give way to a simpler route: an input may enter the bottom.
        assert any("connector (250,190)→(298,120) enters the box at (300,100) by its left side after turning "
                   "18 units short of it from beyond its bottom side. Enter by the bottom side" in error
                   for error in detours)
        assert any("svg#idle> reserves space it does not draw in (right 51%" in error
                   for error in errors)
        banded = next(error for error in errors if "svg#banded" in error)
        assert "reserves space it does not draw in" in banded
        assert "left 44%" in banded and "right 44%" in banded
        assert not any("svg#cut> reserves" in error for error in errors)
        collisions = [error for error in errors if "prints two labels over each other" in error]
        assert len(collisions) == 1
        assert "after routing with a commercia" in collisions[0]
        assert "extracted from the real path" in collisions[0]
        # A label on a box stays inside it. The check names the label and the side, by
        # how much; a group's translate counts, and a label on no box is left alone.
        boxed = [error for error in errors if "svg#boxed>" in error and "runs past its box" in error]
        assert len(boxed) == 2, boxed
        assert any('"a sentence far too long for th" runs past its box (right by' in error for error in boxed)
        assert any('"centred and wider than its box" runs past its box (left by' in error
                   and "right by" in error for error in boxed)
        assert not any("fits" in error or "left alone" in error for error in boxed)
        # A label set on a shape stands with its letters' middle at the shape's middle.
        off = [error for error in errors if "svg#ondot>" in error]
        assert len(off) == 1 and "stands off the middle of its shape by 0.0px across and -" in off[0], off
        assert not any("svg#beside>" in error and "middle of its shape" in error for error in errors), errors
        # An arrowhead stopped at a label's first letter is an error, and one stopped at the
        # circle a sign sits in is not. The gap is what the ink of that letter leaves before
        # it, which the server's Chrome measures. A test that drives Chrome reads it here as the
        # check reads it, in this system's font; another browser sets a letter its own way, and
        # there the gap reported is only short of what the message asks to leave.
        touch = [error for error in errors if "svg#touch>" in error]
        assert len(touch) == 1, touch
        stops = re.search(r'stops (\d+\.\d)px from the label "label"\. Leave (\d+\.\d)px or more', touch[0])
        assert stops and float(stops[1]) < float(stops[2]), touch
        if chrome.KIND == "chrome":
            # The errors are the server's, which can have them before the page has the document.
            wait_until(lambda: browser.execute_script(
                'return document.querySelector("#artifact-frame").contentDocument?.querySelector("#touch text") != null'))
            gap = browser.execute_script("""
              const doc = document.querySelector("#artifact-frame").contentDocument;
              const text = doc.querySelector("#touch text");
              const style = doc.defaultView.getComputedStyle(text);
              const ruler = doc.createElement("canvas").getContext("2d");
              ruler.font = `${style.fontStyle} ${style.fontWeight} ${parseFloat(style.fontSize) * 100}px ${style.fontFamily}`;
              return (text.getStartPositionOfChar(0).x - ruler.measureText("l").actualBoundingBoxLeft / 100 - 100).toFixed(1);
            """)
            assert stops[1] == gap, (gap, touch)

        # The page is zoomed to fit the pane, so a narrower window must not change
        # which layout problems are reported.
        wide_scale = browser.execute_script(
            'return document.querySelector("#artifact-frame").contentDocument'
            '.documentElement.style.getPropertyValue("--html-mcp-page-scale");')
        browser.set_window_rect(x=0, y=0, width=700, height=900)
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#artifact-frame").contentDocument'
            '.documentElement.style.getPropertyValue("--html-mcp-page-scale");') != wide_scale)
        # The artifact tabs stay the same buttons while the server's state comes in, as it does
        # below: a press is a click only when it starts and ends on one button.
        browser.execute_script('window.heldTab = document.querySelector(".artifact-tab:nth-child(2)");')
        slides.write_text(problem_html(), encoding="utf-8")
        narrow_revision = wait_until(
            lambda: get_json(f"{base}/state")["artifacts"]["slides"]["revision"] > changed_revision
            and get_json(f"{base}/state")["artifacts"]["slides"]["revision"])
        narrow_errors = wait_until(lambda: (
            get_json(f"{base}/state")["artifacts"]["slides"]["layout_check"]["errors"]
            if get_json(f"{base}/state")["artifacts"]["slides"]["layout_check"]["checked_revision"] == narrow_revision
            else None
        ), timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        # Zoomed text wraps at slightly different line heights, so the overflow amount
        # moves by a few pixels; the set of reported problems is what must hold.
        def without_amounts(messages: list[str]) -> list[str]:
            return sorted(re.sub(r"\d+px", "Npx", message) for message in messages)

        assert without_amounts(narrow_errors) == without_amounts(errors)
        assert any("div#near-second" in error for error in narrow_errors)
        assert not any("This second paragraph" in error for error in narrow_errors)
        browser.set_window_rect(x=0, y=0, width=1400, height=1000)
        wait_until(lambda: browser.execute_script(
            f'return document.querySelector("[data-comment-id=\\"{comment["id"]}\\"] .stale") !== null'))

        # The browser's tab names the artifact shown, and its tab's title holds its kind and its file.
        assert browser.execute_script('return document.title') == "slides"
        assert browser.execute_script('return window.heldTab.isConnected && window.heldTab.textContent') == "report"
        # The tabs are drawn again as the server's state comes in, and a tab found just before
        # one such drawing is gone when it is clicked: the click goes to the tab drawn since.
        wait_until(lambda: browser.find_element("css selector", '.artifact-tab:nth-child(2)').click() or True)
        wait_until(lambda: browser.execute_script(
            'return document.querySelector(".artifact-tab.active").dataset.alias === "report"'
            ' && document.querySelector(".artifact-tab.active").title === "report\\nPaper: A4, two columns like a journal,'
            ' exports PDF\\npaper/report.html"'))
        assert browser.execute_script('return document.title') == "report"
        assert browser.execute_script('return new URLSearchParams(location.search).get("artifact")') == "report"
        # The PDF button is busy while the server prints and takes no second press, so
        # pressing it again before the file arrives downloads one copy.
        browser.execute_script('''
          const stub = document.createElement("script");
          stub.textContent = 'HTMLAnchorElement.prototype.click = function () { document.body.dataset.downloads = (document.body.dataset.downloads || "") + this.download + " "; };';
          document.head.appendChild(stub);
          const button = document.querySelector("#download-pdf-btn");
          button.click();
          button.click();
          return true;
        ''')
        assert browser.execute_script(
            'const b = document.querySelector("#download-pdf-btn"); return [b.disabled, b.textContent];') == [True, "Export PDF…"]
        wait_until(lambda: browser.execute_script('return !document.querySelector("#download-pdf-btn").disabled'), timeout=120)
        assert browser.execute_script('return [document.body.dataset.downloads, document.querySelector("#download-pdf-btn").textContent]') == ["report.pdf ", "Export PDF"]
        browser.find_element("css selector", '.artifact-tab:nth-child(1)').click()
        wait_until(lambda: browser.execute_script(
            'return document.querySelectorAll("[data-comment-id]").length === 1'))

        browser.execute_script(f'''
          const card = Array.from(document.querySelectorAll("[data-comment-id]"))
            .find((node) => node.dataset.commentId === "{comment["id"]}");
          if (card.querySelector(".thread-entry") === null) card.querySelector(".cmt-head").click();
        ''')
        wait_until(lambda: browser.execute_script(
            f'return document.querySelector("[data-comment-id=\\"{comment["id"]}\\"] .cmt-edit") !== null'))
        browser.execute_script(f'''
          const findCard = () => Array.from(document.querySelectorAll("[data-comment-id]"))
            .find((node) => node.dataset.commentId === "{comment["id"]}");
          findCard().querySelector(".cmt-edit").click();
          // The click re-renders the card, so the editor is looked up on the new node.
          const card = findCard();
          const input = card.querySelector(".entry-edit-input");
          input.value = "Edited in the browser";
          input.dispatchEvent(new Event("input", {{bubbles: true}}));
          Array.from(card.querySelectorAll("button")).find((button) => button.textContent === "Save").click();
        ''')
        wait_until(lambda: get_json(f"{base}/artifacts/slides/comments/{comment['id']}")
                   ["thread"][0]["text"] == "Edited in the browser")
        assert len(get_json(f"{base}/artifacts/slides/comments/{comment['id']}")["thread"]) == 1
        browser.execute_script(f'''
          const findCard = () => Array.from(document.querySelectorAll("[data-comment-id]"))
            .find((node) => node.dataset.commentId === "{comment["id"]}");
          const resolveButton = (card) => Array.from(card.querySelectorAll("button"))
            .find((button) => button.textContent === "Resolve");
          let card = findCard();
          if (resolveButton(card) === undefined) {{
            card.querySelector(".cmt-head").click();
            card = findCard();
          }}
          resolveButton(card).click();
        ''')
        wait_until(lambda: get_json(f"{base}/artifacts/slides/comments/{comment['id']}")["status"] == "resolved")
        assert len(get_json(f"{base}/artifacts/slides/comments/{comment['id']}")["thread"]) == 1


        # The tab shows the artifact's alias, which may hold spaces, a slash and any script.
        renamed = "Draft 2/3 (초안)"
        config_path.write_text(yaml.safe_dump({
            "artifacts": {
                "slides": {"layout": "slides", "main": "slides.html"},
                renamed: {"layout": "report", "main": "paper/report.html"},
            },
            "watch": ["*.html"],
            "port": port,
        }, sort_keys=False, allow_unicode=True), encoding="utf-8")
        wait_until(lambda: browser.execute_script('''
          return Array.from(document.querySelectorAll(".artifact-tab"))
            .map((tab) => tab.textContent).join("|") === "slides|Draft 2/3 (초안)";
        '''))
        browser.find_element("css selector", '.artifact-tab:nth-child(2)').click()
        wait_until(lambda: browser.execute_script('return document.title') == renamed)

        # The reviewer picks comments and closes what was picked, which is how a batch the
        # agent answered and deliberately left open is signed off. Each button counts what
        # it will touch, and what was not picked is left alone.
        browser.find_element("css selector", '.artifact-tab:nth-child(1)').click()
        wait_until(lambda: browser.execute_script('return document.title') == "slides")
        for note in ("First of the batch", "Second of the batch", "Third of the batch"):
            post_json(f"{base}/artifacts/slides/comments",
                      {"anchor": {"kind": "artifact"}, "text": note})
        still_open = get_json(f"{base}/artifacts/slides/comments?status=open")["comments"]
        assert len(still_open) == 3
        wait_until(lambda: browser.execute_script(
            'return document.querySelectorAll("#comments-list .comment-pick").length === 3'))

        def label(button):
            # The buttons are icons; the words live in aria-label.
            return browser.execute_script(
                f'return document.querySelector("{button}").getAttribute("aria-label");')

        def enabled(button):
            return browser.execute_script(f'return !document.querySelector("{button}").disabled;')

        # Nothing picked, nothing to press: the buttons stay in place, greyed out, so the
        # row keeps one shape rather than shifting as they come and go.
        assert not enabled("#resolve-picked-btn") and label("#resolve-picked-btn") == "Resolve"
        assert not enabled("#archive-picked-btn") and label("#archive-picked-btn") == "Archive"
        assert enabled("#pick-all-btn") and enabled("#fold-all-btn")

        def pick(comment_id):
            browser.execute_script(f'''
              document.querySelector(\'[data-comment-id="{comment_id}"] .comment-pick\').click();
            ''')

        # The status select keeps its width when the count buttons come and go: grown to
        # fill the row, it stretched and shrank every time and the row jumped.
        select_width = 'return document.querySelector("#comment-filter").getBoundingClientRect().width;'
        steady = browser.execute_script(select_width)
        pick(still_open[0]["id"])
        pick(still_open[1]["id"])
        assert label("#resolve-picked-btn") == "Resolve 2" and enabled("#resolve-picked-btn")
        assert browser.execute_script(select_width) == steady
        # One of them is put back, so the count follows.
        pick(still_open[1]["id"])
        assert label("#resolve-picked-btn") == "Resolve 1"
        pick(still_open[1]["id"])

        # One button opens every card in the view or closes every one, by what they are.
        opened = ('return Array.from(document.querySelectorAll(".cmt"))'
                  '.map((card) => card.querySelector(".cmt-thread") !== null);')
        assert label("#fold-all-btn") == "Expand all"
        browser.find_element("css selector", "#fold-all-btn").click()
        assert browser.execute_script(opened) == [True, True, True]
        assert label("#fold-all-btn") == "Collapse all"
        browser.execute_script("""
          document.querySelectorAll(".cmt")[0].querySelector(".cmt-head").click();
        """)
        assert browser.execute_script(opened) == [False, True, True]
        assert label("#fold-all-btn") == "Expand all"       # not every card is open now
        browser.find_element("css selector", "#fold-all-btn").click()
        assert browser.execute_script(opened) == [True, True, True]
        browser.find_element("css selector", "#fold-all-btn").click()
        assert browser.execute_script(opened) == [False, False, False]
        assert label("#fold-all-btn") == "Expand all"

        browser.find_element("css selector", "#resolve-picked-btn").click()
        wait_until(lambda: len(
            get_json(f"{base}/artifacts/slides/comments?status=open")["comments"]) == 1)
        left = get_json(f"{base}/artifacts/slides/comments?status=open")["comments"]
        assert left[0]["id"] == still_open[2]["id"]        # the one nobody picked
        closed = get_json(f"{base}/artifacts/slides/comments/{still_open[0]['id']}")
        assert closed["status"] == "resolved"
        assert closed["thread"][-1]["author"] == "human"   # the reviewer closed it, not the agent

        # The page lets go of the ones it resolved once the server's answer to it has come.
        wait_until(lambda: label("#resolve-picked-btn") == "Resolve")
        # Select all takes the view, and in the resolved view the picked ones reopen.
        browser.execute_script('''
          const filter = document.querySelector("#comment-filter");
          filter.value = "resolved";
          filter.dispatchEvent(new Event("change", {bubbles: true}));
        ''')
        resolved = get_json(f"{base}/artifacts/slides/comments?status=resolved")["comments"]
        wait_until(lambda: browser.execute_script(
            'return document.querySelectorAll("#comments-list .comment-pick").length') == len(resolved))
        assert label("#pick-all-btn") == "Select all"
        browser.find_element("css selector", "#pick-all-btn").click()
        # One button resolves or reopens: with only closed comments picked, it reopens them.
        wait_until(lambda: label("#resolve-picked-btn") == f"Reopen {len(resolved)}")
        assert enabled("#resolve-picked-btn")
        assert label("#pick-all-btn") == "Clear selection"           # pressed again it lets go
        browser.find_element("css selector", "#resolve-picked-btn").click()
        wait_until(lambda: len(
            get_json(f"{base}/artifacts/slides/comments?status=open")["comments"])
            == 1 + len(resolved))
        reopened = get_json(f"{base}/artifacts/slides/comments/{still_open[0]['id']}")
        assert reopened["status"] == "open"
        assert reopened["thread"][-1]["author"] == "human"
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_short_column_spreads_over_the_height_of_the_tall_one(tmp_path: Path) -> None:
    """Beside a 350px figure, a stack of two cards 120px tall sat in a clump at the top of
    its column and left the rest empty; the row's height is now shared, and the column
    spreads its blocks over it the way the body spreads its own. A card or a code block that
    is a column on its own was stretched to the figure's height too, its rule or background
    running far below its words: it keeps its own height at the row's middle. A notes list
    took no share of the room as one block, so its items stayed packed while the room collected
    around it: the room goes first between its items, up to one line each, in a column and in
    the body, and a box with no room leaves them as they were."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Two</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Two"><div class="two">'
        '<div style="height: 350px; background: #eee"></div>'
        '<div><div class="card" style="height: 40px">first</div>'
        '<div class="card" style="height: 40px">second</div></div>'
        '</div></section>\n'
        '<section data-title="Lone"><div class="two" id="lone-card">'
        '<div style="height: 350px; background: #eee"></div>'
        '<div class="card"><h3>Card</h3><p>One line.</p></div>'
        '</div><div class="two" id="lone-code">'
        '<div style="height: 350px; background: #eee"></div>'
        '<pre><code>one line</code></pre>'
        '</div></section>\n'
        '<section data-title="Notes"><div class="two">'
        '<div><h3>Heading</h3><ul class="notes" id="column-notes"><li>one</li><li>two</li><li>three</li></ul></div>'
        '<div style="height: 400px; background: #eee"></div>'
        '</div></section>\n'
        '<section data-title="Reading"><div style="height: 240px; background: #eee"></div>'
        '<ul class="notes" id="body-notes"><li>first reading</li><li>second reading</li></ul></section>\n'
        '<section data-title="Full"><div class="two">'
        '<div><ul class="notes" id="full-notes"><li>one</li><li>two</li></ul><div style="height: 380px"></div></div>'
        '<div style="height: 400px; background: #eee"></div>'
        '</div></section>\n'
        '<section data-title="Near"><div class="two">'
        '<div><h3>Heading</h3><ul class="notes" id="near-notes"><li>one</li><li>two</li><li>three</li></ul></div>'
        '<div id="near-tall" style="height: 40px; background: #eee"></div>'
        '</div></section>\n'
        '<section data-title="Math notes"><ul class="notes" id="math-notes">'
        '<li id="math-item">$x_t = y_t - y_{t-1}$<br>$z_t = x_t - x_0$<br>$w_t = z_t + x_t$</li>'
        '<li id="plain-item">plain words that run on</li></ul></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return !!document.querySelector('.two .card')"))
        boxes = browser.execute_script("""
const row = document.querySelector('.two');
const [tall, stack] = row.children;
const cards = stack.querySelectorAll('.card');
const box = (el) => el.getBoundingClientRect();
return {tall: [box(tall).top, box(tall).bottom], column: [box(stack).top, box(stack).bottom],
        first: [box(cards[0]).top, box(cards[0]).bottom], second: [box(cards[1]).top, box(cards[1]).bottom]};
""")
        # The short column is as tall as the figure beside it...
        assert abs(boxes["column"][1] - boxes["tall"][1]) < 2, boxes
        # ...and its two cards are spread over that height, the gaps around them alike.
        gaps = [boxes["first"][0] - boxes["column"][0],
                boxes["second"][0] - boxes["first"][1],
                boxes["column"][1] - boxes["second"][1]]
        assert min(gaps) > 60, (gaps, boxes)
        assert max(gaps) - min(gaps) < 2, (gaps, boxes)
        for row in ("lone-card", "lone-code"):
            tall, lone = browser.execute_script(f"""
const [tall, lone] = document.getElementById('{row}').children;
return [tall, lone].map((el) => {{ const box = el.getBoundingClientRect(); return [box.top, box.bottom]; }});
""")
            assert lone[1] - lone[0] < 150, (row, tall, lone)
            assert abs((lone[0] + lone[1]) / 2 - (tall[0] + tall[1]) / 2) < 2, (row, tall, lone)
        # Each gap between items is the list's 3px plus at most one line of the list's type.
        for notes, spread in (("column-notes", True), ("body-notes", True), ("full-notes", False)):
            gaps, line = browser.execute_script(f"""
const list = document.getElementById('{notes}');
const items = Array.from(list.children).map((item) => item.getBoundingClientRect());
return [items.slice(1).map((item, at) => item.top - items[at].bottom), parseFloat(getComputedStyle(list).lineHeight)];
""")
            if spread:
                assert all(abs(gap - (3 + line)) < 1 for gap in gaps), (notes, gaps, line)
            else:
                assert all(abs(gap - 3) < 1 for gap in gaps), (notes, gaps, line)
        # The room between items is whole pixels below the column's height, and a gap that would
        # move by less than half a pixel stays: two columns spreading notes side by side took
        # turns filling the half pixel a rounded height gave them, and the items moved every frame.
        def near(height: float | None) -> dict:
            if height is not None:
                # Measured some drawn frames later, however long a busy machine takes to draw them:
                # the items move as the browser tells of the new height, which it does when it draws.
                browser.driver.execute_async_script("""const [height, done] = arguments;
document.getElementById('near-tall').style.height = `${height}px`;
let frames = 6;
const next = () => { if (frames-- > 0) requestAnimationFrame(next); else done(); };
next();""", height)
            return browser.execute_script("""
const list = document.getElementById('near-notes');
const items = Array.from(list.children).map((item) => item.getBoundingClientRect());
return {gaps: items.slice(1).map((item, at) => item.top - items[at].bottom),
        column: list.parentElement.getBoundingClientRect().height,
        bottom: list.parentElement.getBoundingClientRect().bottom - items[items.length - 1].bottom};
""")
        natural = near(None)
        assert all(abs(gap - 3) < 0.01 for gap in natural["gaps"]), natural
        filled = near(natural["column"] + 4)
        assert all(abs(gap - 5) < 0.01 for gap in filled["gaps"]), (natural, filled)
        assert filled["bottom"] >= -0.01, filled
        assert near(natural["column"] + 4.4)["gaps"] == filled["gaps"]
        assert all(abs(gap - 8) < 0.01 for gap in near(natural["column"] + 10)["gaps"]), natural
        # A column whose height is no whole number of pixels spreads alike: one 155.08px tall
        # was read as 155px, and its notes got a pixel less than the room they had.
        browser.execute_script("document.querySelector('#near-notes').previousElementSibling.style.height = '21.4px'")
        natural = near(40)
        assert all(abs(gap - 3) < 0.01 for gap in natural["gaps"]), natural
        filled = near(natural["column"] + 4)
        assert all(abs(gap - 5) < 0.01 for gap in filled["gaps"]), (natural, filled)
        # Inline math is drawn larger than the text, and lines of it in one item touched: an
        # item holding math leaves the lines of math apart, and a plain item keeps its pitch.
        wait_until(lambda: browser.execute_script("return !!document.querySelector('#math-item .katex')"))
        lines = browser.execute_script("""
const item = document.getElementById('math-item');
const boxes = Array.from(item.querySelectorAll('.katex')).map((math) => math.getBoundingClientRect());
const size = (id) => parseFloat(getComputedStyle(document.getElementById(id)).fontSize);
const pitch = (id) => parseFloat(getComputedStyle(document.getElementById(id)).lineHeight);
return {gaps: boxes.slice(1).map((box, at) => box.top - boxes[at].bottom),
        math: pitch('math-item') / size('math-item'), plain: pitch('plain-item') / size('plain-item')};
""")
        assert len(lines["gaps"]) == 2 and min(lines["gaps"]) >= 3, lines
        assert abs(lines["plain"] - 1.55) < 0.01 and lines["math"] > lines["plain"], lines
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_footnote_stands_at_the_bottom_right_of_its_column_or_body(tmp_path: Path) -> None:
    """A footnote, the last block of a column of two or of the body, stands at that box's
    bottom right, and the box spreads its other blocks as it did without one: the same room
    above the first block, between the blocks and above the footnote. A notes list in the box
    still takes the room first, up to a line between its items, from what is left above the
    footnote."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Footnotes</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Column"><div class="two">'
        '<div id="column"><h3>Dough</h3><p>Rest it.<sup class="fn">*</sup></p>'
        '<p class="footnote" id="column-note"><sup class="fn">*</sup> For an hour.</p></div>'
        '<div style="height: 420px; background: #eee"></div>'
        '</div></section>\n'
        '<section data-title="Body"><ul class="notes" id="body-notes"><li>Weigh it.<sup class="fn">*</sup></li>'
        '<li>Fold it.</li><li>Shape it.</li></ul>'
        '<p class="footnote" id="body-note"><sup class="fn">*</sup> Cups vary between kitchens.</p></section>\n'
        '<section data-title="Tight"><div id="filler" style="height: 100px"></div>'
        '<ul class="notes" id="tight-notes"><li>Weigh it.<sup class="fn">*</sup></li><li>Fold it.</li><li>Shape it.</li></ul>'
        '<p class="footnote" id="tight-note"><sup class="fn">*</sup> Cups vary between kitchens.</p></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return !!document.querySelector('#body-note')"))
        placed = browser.execute_script("""
const box = (el) => el.getBoundingClientRect();
const place = (note) => {
  const holder = box(note.parentElement), own = box(note);
  return [Math.round(holder.right - own.right), Math.round(holder.bottom - own.bottom)];
};
const column = document.getElementById('column');
const [heading, words, note] = Array.from(column.children).map(box);
const list = document.getElementById('body-notes');
const items = Array.from(list.children).map(box);
return {column: place(document.getElementById('column-note')), body: place(document.getElementById('body-note')),
        gaps: [heading.top - box(column).top, words.top - heading.bottom, note.top - words.bottom],
        items: items.slice(1).map((item, at) => item.top - items[at].bottom),
        line: parseFloat(getComputedStyle(list).lineHeight)};
""")
        assert placed["column"] == [0, 0] and placed["body"] == [0, 0], placed
        # The heading and the words keep their own margins, which the room is added to.
        margins = browser.execute_script("""
const [heading, words, note] = document.getElementById('column').children;
const m = (el, side) => parseFloat(getComputedStyle(el)[side]);
return [m(heading, 'marginTop'), m(heading, 'marginBottom') + m(words, 'marginTop'), m(words, 'marginBottom') + m(note, 'marginTop')];
""")
        room = [gap - margin for gap, margin in zip(placed["gaps"], margins)]
        assert min(room) > 60 and max(room) - min(room) < 2, (placed, margins)
        assert all(abs(gap - (3 + placed["line"])) < 1 for gap in placed["items"]), placed
        # With less than a line of room above the footnote, the items share that room and no
        # more, and the footnote stays at the body's foot.
        browser.execute_script('''
const filler = document.getElementById('filler'), rest = filler.parentElement;
const list = document.getElementById('tight-notes'), note = document.getElementById('tight-note');
const items = Array.from(list.children);
const packed = items.reduce((sum, item) => sum + item.getBoundingClientRect().height + 3, 0)
  + parseFloat(getComputedStyle(list).marginTop) + note.getBoundingClientRect().height + parseFloat(getComputedStyle(note).marginTop);
filler.style.height = `${rest.clientHeight - packed - 8}px`;
''')
        # The list is spread again when the resize is observed, which a slow runner took more
        # than a fixed wait to do: the gaps are awaited.
        def tight() -> dict:
            return browser.execute_script('''
const rest = document.getElementById('filler').parentElement;
const items = Array.from(document.getElementById('tight-notes').children).map((item) => item.getBoundingClientRect());
return {gaps: items.slice(1).map((item, at) => item.top - items[at].bottom), over: rest.scrollHeight - rest.clientHeight,
        below: rest.getBoundingClientRect().bottom - document.getElementById('tight-note').getBoundingClientRect().bottom};
''')
        wait_until(lambda: all(abs(gap - 7) < 1 for gap in tight()["gaps"]), seen=tight)
        settled = tight()
        assert settled["over"] <= 0 and abs(settled["below"]) < 1, settled
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_several_footnotes_stand_a_line_each_from_one_left_edge(tmp_path: Path) -> None:
    """Footnotes that follow one another at the end of the body stand together at its bottom right,
    outside the card their marks are in and above the takeaway, in the references' small type. Those
    of a column stand so at the column's foot."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Footnotes</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Body"><div class="two"><div class="card" id="card"><ul><li>Rest it.<sup class="fn">*</sup></li>'
        '<li>Bake it.<sup class="fn">**</sup></li></ul></div><div><p>Weigh it.</p></div></div>\n'
        '<p class="footnote"><sup class="fn">*</sup> For an hour, or two in a cold kitchen.</p>\n'
        '<p class="footnote"><sup class="fn">**</sup> Hot.</p>\n'
        '<p class="takeaway">Time follows the dough.</p></section>\n'
        '<section data-title="Column"><div class="two"><div id="column"><p>Rest it.<sup class="fn">*</sup> Bake it.<sup class="fn">†</sup></p>'
        '<p class="footnote"><sup class="fn">*</sup> For an hour.</p><p class="footnote"><sup class="fn">†</sup> As hot as the oven goes.</p>'
        '</div><div style="height: 420px; background: #eee"></div></div></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded' && !!document.getElementById('column')"))
        body, column = browser.execute_script("""
const box = (el) => { const r = el.getBoundingClientRect(); return {left: r.left, right: r.right, top: r.top, bottom: r.bottom}; };
return [document.getElementById('card').closest('.rest'), document.getElementById('column')].map((holder) => ({
  holder: box(holder), notes: Array.from(holder.querySelectorAll('.footnote')).map(box),
  sizes: Array.from(holder.querySelectorAll('.footnote')).map((note) => getComputedStyle(note).fontSize),
  card: box(document.getElementById('card')), takeaway: box(document.querySelector('.takeaway'))}));
""")
        for place in (body, column):
            first, second = place["notes"]
            assert place["sizes"] == ["11px", "11px"], place
            assert first["left"] == second["left"] and abs(second["top"] - first["bottom"]) < 1, place
            assert abs(place["holder"]["right"] - first["right"]) < 1 and abs(place["holder"]["bottom"] - second["bottom"]) < 1, place
            assert first["bottom"] - first["top"] < 20, place
        assert body["card"]["bottom"] <= body["notes"][0]["top"], body
        assert body["notes"][1]["bottom"] <= body["takeaway"]["top"], body
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_column_with_a_figure_keeps_its_bullets_under_it(tmp_path: Path) -> None:
    """Two columns of two, each a panel label, a drawing and the bullets that read it, spread
    their blocks over the row's height like a stack of cards: the shorter one put room above
    its drawing and between the drawing and its bullets, and the two drawings started at
    different heights. A column holding a picture, a drawing or a table stacks from the top,
    and a footnote in it alone goes to the column's foot."""
    from html_mcp_web.slides import build

    def drawing(height: int, name: str) -> str:
        return (f'<svg id="{name}" viewBox="0 0 300 {height}" width="300"><rect x="5" y="5" width="290" '
                f'height="{height - 10}" fill="none" stroke="#888"/></svg>')

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Columns</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Panels"><div class="two">'
        f'<div id="left"><p>(a) Rising</p>{drawing(300, "left-drawing")}<ul><li>Doubles in an hour.</li></ul></div>'
        f'<div id="right"><p>(b) Baking</p>{drawing(240, "right-drawing")}<ul><li>Browns at the edges.</li>'
        '<li>Sounds hollow when tapped.</li></ul></div>'
        '</div></section>\n'
        '<section data-title="Footnote"><div class="two">'
        f'<div id="noted">{drawing(200, "noted-drawing")}<ul><li>Rests for an hour.<sup class="fn">*</sup></li></ul>'
        '<p class="footnote" id="noted-note"><sup class="fn">*</sup> Longer in a cold kitchen.</p></div>'
        '<div style="height: 420px; background: #eee"></div>'
        '</div></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded' && !!document.getElementById('noted-note')"))
        seen = browser.execute_script("""
const box = (el) => el.getBoundingClientRect();
const column = (id) => {
  const holder = document.getElementById(id);
  const svg = holder.querySelector('svg'), list = holder.querySelector('ul');
  const gap = (upper, lower) => box(lower).top - box(upper).bottom
    - parseFloat(getComputedStyle(upper).marginBottom) - parseFloat(getComputedStyle(lower).marginTop);
  return {top: box(svg).top, label: holder.firstElementChild === svg ? 0 : gap(holder.firstElementChild, svg),
          under: gap(svg, list)};
};
const noted = document.getElementById('noted'), note = document.getElementById('noted-note');
return {left: column('left'), right: column('right'), noted: column('noted'),
        foot: box(noted).bottom - box(note).bottom,
        column: box(noted).height, figure: box(noted.querySelector('svg')).height};
""")
        assert abs(seen["left"]["top"] - seen["right"]["top"]) < 0.5, seen
        for name in ("left", "right", "noted"):
            assert abs(seen[name]["label"]) < 0.5 and abs(seen[name]["under"]) < 0.5, (name, seen)
        assert seen["column"] > seen["figure"] + 150 and abs(seen["foot"]) < 1, seen
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_caption_stands_under_its_picture_centred_in_small_type(tmp_path: Path) -> None:
    """A figure's caption stands under its picture, its words centred on the picture's middle
    and set smaller than the body's text: under an image in the body, under a drawing in a
    column's div, and under a drawing whose formula the builder lifted, alone in a column of
    two. Its words are the content's own, with no number or label added."""
    from PIL import Image

    from html_mcp_web.slides import build

    Image.new("RGB", (400, 300), "#c96").save(tmp_path / "loaf.png")
    drawing = '<svg viewBox="0 0 400 200" style="max-height: 200px"><rect width="400" height="200" fill="#ddd"/>'
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Captions</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Body"><figure><img src="loaf.png" alt="" style="max-height: 300px">'
        '<figcaption>Fig. 4(a) The loaf after an hour.</figcaption></figure></section>\n'
        '<section data-title="Column"><div class="two"><div><p>Bake it hot.</p><figure>' + drawing + '</svg>'
        '<figcaption>The oven from the door to the back wall, with the stone on the lowest shelf.</figcaption>'
        '</figure></div><div><p>Rest it.</p></div></div></section>\n'
        '<section data-title="Lifted"><div class="two"><p>Proof it.</p><figure>' + drawing +
        '<foreignObject x="100" y="70" width="200" height="60"><div style="font-size: 18px">$t_p = 2t_f$</div>'
        '</foreignObject></svg><figcaption>Proof time against fold time.</figcaption></figure></div></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return document.querySelectorAll('figcaption').length === 3"))
        placed = browser.execute_script("""
return Array.from(document.querySelectorAll('figure')).map((figure) => {
  const picture = figure.querySelector('img, svg').getBoundingClientRect();
  const caption = figure.querySelector('figcaption');
  const words = document.createRange();
  words.selectNodeContents(caption);
  const lines = words.getBoundingClientRect();
  const body = getComputedStyle(figure.closest('.body').querySelector('p') || figure);
  return {picture: [picture.left + picture.width / 2, picture.width], words: lines.left + lines.width / 2,
          gap: caption.getBoundingClientRect().top - picture.bottom, text: caption.textContent,
          size: parseFloat(getComputedStyle(caption).fontSize), body: parseFloat(body.fontSize)};
});
""")
        assert [figure["text"] for figure in placed] == [
            "Fig. 4(a) The loaf after an hour.",
            "The oven from the door to the back wall, with the stone on the lowest shelf.",
            "Proof time against fold time."], placed
        for figure in placed:
            assert figure["picture"][1] > 100 and abs(figure["words"] - figure["picture"][0]) < 1, placed
            assert 0 <= figure["gap"] < 12 and figure["size"] < 16, placed
        assert placed[1]["body"] > 18, placed
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_korean_deck_breaks_lines_only_between_words(tmp_path: Path) -> None:
    """A Korean list item wrapped inside a word and left one syllable on its last line;
    content declared Korean breaks its body text only at the spaces between words."""
    from html_mcp_web.slides import build

    skin = Path(__file__).resolve().parents[1] / "templates" / "neutral-slides"
    sentence = "그래프의 시작점과 끝점을 나타내는 상수와 노드를 이어 주는 조건부 간선의 목록을 차례대로 적은 문장"
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Korean</title>\n'
        '<body data-author="A" data-meta="B" data-lang="ko">\n'
        f'<section data-title="Korean"><ul style="width: 300px"><li id="ko">{sentence}</li></ul></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, skin)

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return !!document.querySelector('#ko')"))
        # Where each line starts, read from the position of every character.
        starts = browser.execute_script("""
const node = document.querySelector('#ko').firstChild;
const range = document.createRange();
let top = null;
const starts = [];
for (let index = 0; index < node.length; index++) {
  range.setStart(node, index);
  range.setEnd(node, index + 1);
  const rect = range.getClientRects()[0];
  if (!rect) continue;
  if (top !== null && rect.top > top + 4) starts.push(index);
  top = rect.top;
}
return starts;
""")
        assert len(starts) >= 2, starts
        # Every line after the first begins a word: the character before it is a space.
        assert all(sentence[index - 1] == " " or sentence[index] == " " for index in starts), (
            [sentence[index - 3:index + 3] for index in starts])
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_contents_with_sub_items_take_two_columns_only_when_one_overflows(tmp_path: Path) -> None:
    """Three sections with a few sub-items each were set in two columns as two and one,
    the third beside the first and the lower half of the page empty. A list with sub-items
    now stays in one column while it fits there and takes two when it does not."""
    from html_mcp_web.slides import build

    subs = lambda count: "<ul>" + "".join(f"<li>Part {n}</li>" for n in range(count)) + "</ul>"
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Contents</title>\n'
        '<body data-author="A" data-meta="B">\n'
        f'<section data-layout="contents" data-title="Short"><ol><li>One{subs(3)}</li>'
        f'<li>Two{subs(1)}</li><li>Three{subs(3)}</li></ol></section>\n'
        '<section data-layout="contents" data-title="Long"><ol>'
        + "".join(f"<li>Item {n}{subs(6)}</li>" for n in range(6)) + '</ol></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    assert html.read_text(encoding="utf-8").count("data-contents-fit") == 3  # two areas and the script

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded'"))
        pages = browser.execute_script("""
return Array.from(document.querySelectorAll("section.page.contents")).map((page) => {
  const area = page.querySelector(".wide");
  return {columns: area.classList.contains("columns") && page.classList.contains("columns"),
          overflow: area.scrollHeight - area.clientHeight,
          lefts: Array.from(new Set(Array.from(area.querySelectorAll("ol > li:not(li li)"))
            .map((li) => Math.round(li.getBoundingClientRect().left))))};
});
""")
        short, long = pages
        assert not short["columns"] and short["overflow"] <= 1 and len(short["lefts"]) == 1, short
        assert long["columns"] and long["overflow"] <= 1 and len(long["lefts"]) == 2, long
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_contents_lists_columns_start_level_with_nothing_drawn_over_their_edges(tmp_path: Path) -> None:
    """In Safari the gap under a column's last item went on into the next column, whose first
    item stood that much lower, and the foot of a g in that last item was drawn at the next
    column's head. The columns now start level, where the list starts in one column, and each
    has room of its own over its first number and under its last line."""
    from html_mcp_web.slides import build

    subs = "<ul><li>Folding</li><li>Glazing</li></ul>"
    listed = lambda part: "<ol>" + "".join(f"<li>Item {n} gyp{part}</li>" for n in range(7)) + "</ol>"
    pages = [("1", "1", ""), ("2", "1", ""), ("3", "1", ""), ("1", "0.7", ""), ("2", "0.7", ""), ("1", "0.5", subs), ("2", "0.5", subs)]
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Contents</title>\n<body data-author="A" data-meta="B">\n'
        + "".join(f'<section data-layout="contents" data-title="Bread" data-columns="{columns}" data-scale="{scale}">{listed(part)}</section>\n'
                  for columns, scale, part in pages) + "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded'"))
        drawn = browser.execute_script("""
return Array.from(document.querySelectorAll("section.page.contents")).map((page) => {
  const scale = page.getBoundingClientRect().width / page.offsetWidth;
  const at = (y) => (y - page.getBoundingClientRect().top) / scale;
  const list = page.querySelector("ol"), columns = new Map();
  for (const item of list.children) {
    const words = document.createRange();
    words.selectNodeContents(item);
    const box = item.getBoundingClientRect(), left = Math.round(box.left);
    const drawnAt = box.height / item.offsetHeight * parseFloat(getComputedStyle(item).paddingTop);
    columns.set(left, [columns.get(left)?.[0] ?? at(box.top + drawnAt), at(words.getBoundingClientRect().bottom)]);
  }
  const edges = list.getBoundingClientRect();
  return {columns: Array.from(columns.values()), top: at(edges.top), bottom: at(edges.bottom)};
});
""")
        for (count, scale, part), page in zip(pages, drawn):
            assert len(page["columns"]) == int(count), page
            start = next(one for (columns, *rest), one in zip(pages, drawn) if columns == "1" and rest == [scale, part])
            assert all(abs(top - start["columns"][0][0]) < 0.6 for top, _ in page["columns"]), (count, scale, page, start)
            if count != "1":
                assert all(top - page["top"] > 5 * float(scale) and page["bottom"] - bottom > 4 * float(scale)
                           for top, bottom in page["columns"]), (count, scale, page)
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_html_lifted_from_a_figure_stays_on_its_place_in_the_drawing(tmp_path: Path) -> None:
    """Safari drew the HTML in a figure's foreignObject away from its place on a scaled
    page. The builder lifts it into a layer over the svg, and the deck's script maps the
    layer to the viewBox: a box sits where its foreignObject would, in a figure drawn at
    half its viewBox and on a page the window scales down. The layer lets the pointer
    through to the drawing's labels, which a reader selects to comment on."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Lifted</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Figure"><svg viewBox="0 0 600 200" width="300" height="100">'
        '<rect x="0" y="0" width="600" height="200" fill="#eee"/>'
        '<text id="label" x="400" y="150" font-size="30">label</text>'
        '<foreignObject x="100" y="50" width="200" height="40"><div>box</div></foreignObject>'
        '</svg></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return !!document.querySelector('.svg-html-box')"))
        measure = """
const page = document.querySelectorAll("section.page")[1];
if (arguments[0] !== 1) { page.style.transform = `scale(${arguments[0]})`; page.style.transformOrigin = "0 0"; }
const svg = document.querySelector(".svg-html > svg").getBoundingClientRect();
const box = document.querySelector(".svg-html-box").getBoundingClientRect();
const s = svg.width / 600;
return [box.left - (svg.left + 100 * s), box.top - (svg.top + 50 * s), box.width - 200 * s, box.height - 40 * s, s];
"""
        for scale in (1, 0.8):
            *offsets, drawn = browser.execute_script(measure, script_args=[scale])
            assert abs(drawn - 0.5 * scale) < 0.001, drawn
            assert all(abs(value) < 0.5 for value in offsets), (scale, offsets)
        reached = browser.execute_script('''
document.getElementById("label").scrollIntoView({block: "center"});
const at = (el) => { const r = el.getBoundingClientRect();
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return hit && (hit.id || hit.textContent); };
return [at(document.getElementById("label")), at(document.querySelector(".svg-html-box > div"))];
''')
        assert reached == ["label", "box"], reached
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_decks_table_is_as_wide_as_its_contents(tmp_path: Path) -> None:
    """A table filled its container, so a small table on its own page stretched to the body's
    width and its columns stood far apart. It keeps the width its contents need and stands in
    the middle of its place, in the body, in a column of two and in a card, which is then as
    wide as the table. Its head starts and its units end where it does, whether they share a
    box with the table alone or with other content. A key longer than the table keeps its one
    line and runs past the table's left edge, and past the right one too once it meets the edge
    of the place, where wrapped it pushed a page's last line off the page. Columns given shares in percent keep the shares and every line whole. table.fill
    takes the whole width, and so does a table with a fixed layout of its own. In a
    div.table-fit a longer key wraps to the table's width, as it did."""
    from html_mcp_web.slides import build

    rows = "".join(f"<tr><td>Loaf {n}</td><td>{n}.5</td><td>{n}.25</td></tr>" for n in range(1, 4))
    head = "<tr><th>Name</th><th>Proof</th><th>Bake</th></tr>"
    table = f"<table class='dense tight'>{head}{rows}</table>"
    labels = "<p class='table-head'>Loaves</p><p class='units'>hours</p>"
    key = "<p class='units'>Proof: from the last fold to the oven · Bake: until the crust is brown</p>"
    longest = key.replace("</p>", " · <b>bold</b>: the shortest of each row of the comparison</p>")
    shares = ("<table><colgroup><col style='width:50%'><col style='width:25%'><col style='width:25%'></colgroup>"
              "<tr><th>Name</th><th>Proof</th><th>Bake</th></tr>"
              "<tr><td>Rye</td><td>overnight in the cold</td><td>until brown</td></tr></table>")
    pages = {
        "plain": table, "card": f"<div class='card'>{table}</div>", "boxed": f"<div>{labels}{table}</div>",
        "mixed": f"{labels}{table}<p>Every loaf rests under a cloth.</p>",
        "keyed": f"{key}{table}<p>Every loaf rests under a cloth.</p>",
        "longest": f"{longest}{table}<p>Every loaf rests under a cloth.</p>",
        "column": f"<div class='two'><div>{labels}{table}<p>Rest.</p></div><div><p>Fold.</p></div></div>",
        "shares": shares, "fill": f"<div>{labels}{table.replace('dense', 'fill dense')}</div>",
        "fixed": table.replace("<table", "<table style='table-layout: fixed'"),
        "wrapped": f"<div class='table-fit'>{key}{table}</div>",
    }
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Fit</title>\n<body data-author="A" data-meta="B">\n'
        + "".join(f'<section data-title="{name}">{body}</section>\n' for name, body in pages.items())
        + "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded'"))
        seen = browser.execute_script("""
          return Object.fromEntries(Array.from(document.querySelectorAll("section.page")).slice(1).map((page) => {
            const span = (element) => {
              if (element === null) return null;
              const box = element.getBoundingClientRect();
              return [box.left, box.right];
            };
            const text = (element) => {
              if (element === null) return null;
              const words = document.createRange();
              words.selectNodeContents(element);
              const box = words.getBoundingClientRect();
              return [box.left, box.right, Math.round(box.height / parseFloat(getComputedStyle(element).lineHeight))];
            };
            const table = page.querySelector("table");
            return [page.querySelector("h2").textContent, {
              table: span(table), place: span(page.querySelector(".two > div") ?? page.querySelector(".rest")),
              card: span(page.querySelector(".card")), head: text(page.querySelector(".table-head")),
              units: text(page.querySelector(".units")),
              lines: Math.max(...Array.from(table.querySelectorAll("td"), (cell) => {
                const words = document.createRange();
                words.selectNodeContents(cell);
                return words.getClientRects().length;
              }))}];
          }));
        """)
        width = lambda span: span[1] - span[0]
        for name, page in seen.items():
            left, right = page["table"][0] - page["place"][0], page["place"][1] - page["table"][1]
            if name in ("fill", "fixed"):
                assert abs(left) < 1 and abs(right) < 1, (name, page)
            else:
                assert width(page["table"]) < 0.8 * width(page["place"]), (name, page)
                assert name == "card" or abs(left - right) < 2, (name, page)
            assert page["lines"] == 1, (name, page)
        # A card adds its own rule and padding and nothing more.
        assert width(seen["card"]["card"]) - width(seen["card"]["table"]) < 40, seen["card"]
        for name in ("boxed", "mixed", "column", "fill"):
            page = seen[name]
            assert abs(page["head"][0] - page["table"][0]) < 1.5 and abs(page["units"][1] - page["table"][1]) < 1.5, (name, page)
        long, longest, wrapped = seen["keyed"], seen["longest"], seen["wrapped"]
        assert long["units"][2] == 1 and long["units"][0] < long["table"][0] - 20, long
        assert abs(long["units"][1] - long["table"][1]) < 1.5, long
        assert longest["units"][2] == 1 and abs(longest["units"][0] - longest["place"][0]) < 1.5, longest
        assert wrapped["units"][2] > 1 and abs(wrapped["units"][1] - wrapped["table"][1]) < 8, wrapped
        assert abs(width(wrapped["table"]) - width(seen["plain"]["table"])) < 1, wrapped
        name, proof = browser.execute_script("""
          return Array.from(document.querySelectorAll("col")).slice(0, 2).map((col, at) =>
            col.closest("table").rows[1].cells[at].getBoundingClientRect().width);""")
        assert abs(name - 2 * proof) < 2, (name, proof)
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_document_with_plain_tables_draws_them_as_a_paper_does_over_its_skin(tmp_path: Path) -> None:
    """A skin draws a table's head, units and heading in its own colours and weights, and the
    content could only take that look or restyle the page by hand. data-tables="plain" on the
    body sets the head, its rule, the foot's rule, the units and the heading in the text's
    colour, leaves no cell bold but what the content marks, keeps pos and neg in their
    colours, and gives a th starting a body row a row's light line, over a skin that sets all
    of these itself. Without the attribute the skin's look stays."""
    from html_mcp_web.slides import build

    skin = tmp_path / "skin"
    skin.mkdir()
    (skin / "skin.css").write_text(
        "th { color: #7a1fa2; font-weight: 700; }\n.units { color: #2a9d8f; }\n"
        ".table-head { color: #e76f51; }\ntd.pos, td .neg { font-weight: 800; }\n", encoding="utf-8")
    table = ('<div><p class="table-head" id="head">Runs</p><p class="units" id="units">Time: ms</p>'
             '<table class="num"><thead><tr><th id="th">Run</th><th>Time</th></tr></thead>'
             '<tbody><tr><th id="row">first</th><td class="pos" id="pos">1.0</td></tr>'
             '<tr><td id="cell">second</td><td><strong class="neg" id="marked">2.0</strong></td></tr></tbody>'
             '<tfoot><tr><td id="foot">mean</td><td>1.5</td></tr></tfoot></table></div>')
    seen = {}
    browser = None
    try:
        browser = launch()
        for name, attribute in (("plain", ' data-tables="plain"'), ("skin", "")):
            content = tmp_path / f"{name}.content.html"
            content.write_text(
                '<!doctype html>\n<meta charset="utf-8">\n<title>Tables</title>\n'
                f'<body data-author="A" data-meta="B"{attribute}>\n'
                f'<section data-title="Results">{table}</section>\n</body>\n', encoding="utf-8")
            html = tmp_path / f"{name}.html"
            build(content, html, skin)
            browser.navigate(html.as_uri())
            wait_until(lambda: browser.execute_script("return !!document.getElementById('foot')"))
            seen[name] = browser.execute_script("""
              const style = (id) => getComputedStyle(document.getElementById(id));
              const pick = (id, ...names) => Object.fromEntries(names.map((n) => [n, style(id)[n]]));
              return {ink: getComputedStyle(document.body).color, good: style("pos").getPropertyValue("--good"),
                      th: pick("th", "color", "fontWeight", "borderBottomColor", "borderBottomWidth"),
                      row: pick("row", "color", "fontWeight", "borderBottomColor", "borderBottomWidth"),
                      cell: pick("cell", "borderBottomColor", "borderBottomWidth"),
                      foot: pick("foot", "fontWeight", "borderTopColor"),
                      head: pick("head", "color", "fontWeight"), units: pick("units", "color"),
                      pos: pick("pos", "color", "fontWeight"), marked: pick("marked", "fontWeight")};
            """)
    finally:
        if browser is not None:
            browser.quit()
    plain, skinned = seen["plain"], seen["skin"]
    ink = plain["ink"]
    assert plain["th"]["color"] == plain["row"]["color"] == plain["head"]["color"] == plain["units"]["color"] == ink, plain
    assert plain["th"]["fontWeight"] == plain["row"]["fontWeight"] == plain["foot"]["fontWeight"] == "400", plain
    assert plain["th"]["borderBottomColor"] == plain["foot"]["borderTopColor"] == ink, plain
    assert plain["th"]["borderBottomWidth"] == "2px", plain
    assert (plain["row"]["borderBottomColor"], plain["row"]["borderBottomWidth"]) == \
        (plain["cell"]["borderBottomColor"], plain["cell"]["borderBottomWidth"]), plain
    assert plain["pos"]["fontWeight"] == "400" and plain["pos"]["color"] != ink, plain
    assert int(plain["marked"]["fontWeight"]) >= 700, plain
    assert plain["head"]["fontWeight"] == "700", plain
    assert skinned["th"]["color"] == "rgb(122, 31, 162)" and skinned["th"]["fontWeight"] == "700", skinned
    assert skinned["units"]["color"] == "rgb(42, 157, 143)", skinned
    assert skinned["head"]["color"] == "rgb(231, 111, 81)", skinned
    assert skinned["pos"]["fontWeight"] == "800", skinned


@needs_browser
def test_an_outline_page_draws_its_parts_and_a_closing_page_draws_the_cover(tmp_path: Path) -> None:
    """An outline page sets each part large and bold after a square marker, its sub-items
    smaller, unmarked and in the text's colour, and the part about to begin in the colour the
    skin gives --outline-current. A closing page is laid out as the cover: its band, author
    and meta lines stand where the cover's do."""
    from html_mcp_web.slides import build

    skin = tmp_path / "skin"
    skin.mkdir()
    (skin / "skin.css").write_text(":root { --outline-current: #1f6fb2; }\n", encoding="utf-8")
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Talk</title>\n<body data-author="Presenter" data-meta="Lab|Day">\n'
        '<section data-layout="outline" data-title="Outline" data-current="Method"><ul><li>Background</li>'
        '<li>Method<ul><li>Model</li></ul></li><li>Results</li></ul></section>\n'
        '<section data-layout="closing"></section>\n</body>\n', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, skin)
    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return !!document.querySelector('.closing')"))
        seen = browser.execute_script("""
          const style = (el) => getComputedStyle(el);
          const items = [...document.querySelectorAll(".outline > li")];
          const sub = document.querySelector(".outline ul li");
          const box = (page, selector) => {
            const origin = page.getBoundingClientRect(), r = page.querySelector(selector).getBoundingClientRect();
            return [r.left - origin.left, r.top - origin.top, r.width, r.height].map(Math.round);
          };
          const [cover, closing] = document.querySelectorAll(".cover");
          return {ink: style(document.body).color,
                  items: items.map((li) => [style(li).color, style(li).fontWeight, style(li).fontSize, style(li).listStyleType]),
                  sub: [style(sub).color, style(sub).fontSize, style(sub).listStyleType],
                  cover: [".band", ".band h1", ".who", ".aff"].map((s) => box(cover, s)),
                  closing: [".band", ".band h1", ".who", ".aff"].map((s) => box(closing, s)),
                  heading: closing.querySelector("h1").textContent};
        """)
    finally:
        if browser is not None:
            browser.quit()
    ink, blue = seen["ink"], "rgb(31, 111, 178)"
    assert [item[0] for item in seen["items"]] == [ink, blue, ink], seen
    assert all(item[1:] == ["700", "30px", "square"] for item in seen["items"]), seen
    assert seen["sub"] == [ink, "21px", "none"], seen
    assert seen["heading"] == "Thank you!"
    # The heading stands where the cover's title does, its width its own words'.
    assert seen["closing"][0] == seen["cover"][0] and seen["closing"][2:] == seen["cover"][2:], seen
    assert seen["closing"][1][:2] == seen["cover"][1][:2], seen


@needs_browser
def test_a_highlight_fits_its_letters_in_text_and_in_a_figure(tmp_path: Path) -> None:
    """Spans of a file's lines were coloured in a figure by rectangles drawn under svg text,
    each sized from a letter count and a guessed letter width, and the guess missed the face
    the reader saw. A mark coloured by its role is drawn by the browser on the letters
    themselves, in text and in a figure's lifted HTML alike, from tokens a skin may restate.
    The lifted lines answer to the label rules: past the sides of the box they sit on, or
    over a label, they are reported, and lines that fit are not."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Highlights</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Highlights">'
        '<p id="prose">A <mark data-hl="2">value</mark> and a <mark>name</mark> in text.</p>'
        '<p class="hl-legend"><mark data-hl="1">name</mark> <mark data-hl="2">value</mark></p>'
        '<svg viewBox="0 0 900 300" width="900" height="300">'
        '<rect x="10" y="10" width="420" height="120" fill="none" stroke="#999"/>'
        '<foreignObject x="20" y="40" width="400" height="40"><pre id="fits" style="margin: 0">'
        '<mark data-hl="3">key</mark> item <mark data-hl="4">0.5</mark></pre></foreignObject>'
        '<rect x="450" y="10" width="200" height="120" fill="none" stroke="#999"/>'
        '<foreignObject x="460" y="40" width="430" height="40"><div style="white-space: nowrap; font-size: 20px">'
        '<mark data-hl="5">a long line running well past its box</mark></div></foreignObject>'
        '<text x="40" y="230" font-size="20">covered</text>'
        '<foreignObject x="30" y="205" width="300" height="40"><div style="font-size: 20px">'
        '<mark data-hl="1">words over the label</mark></div></foreignObject>'
        '<foreignObject x="460" y="140" width="430" height="70"><div style="font-size: 21px">'
        '<p style="margin: 0">$t = a + b$</p><p style="margin: 0">proof gap $= \\mathrm{LCM}(4, 3)$ gently</p></div></foreignObject>'
        '<text x="470" y="208" font-size="13">resting pitch between loaves</text>'
        '</svg></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return !!document.querySelector('.svg-html-box #fits')"))
        seen = browser.execute_script("""
const root = getComputedStyle(document.documentElement);
const token = (n) => { const probe = document.createElement("i");
  probe.style.color = root.getPropertyValue(`--hl-${n}`); document.body.appendChild(probe);
  const value = getComputedStyle(probe).color; probe.remove(); return value; };
const paint = (mark) => getComputedStyle(mark).backgroundColor;
const prose = document.getElementById("prose");
const [valued, bare] = prose.querySelectorAll("mark");
const lifted = document.querySelector("#fits mark");
const range = document.createRange();
range.selectNodeContents(lifted.firstChild);
const letters = range.getBoundingClientRect();
const box = lifted.getBoundingClientRect();
return {
  valued: paint(valued) === token(2), bare: paint(bare) === token(1),
  ink: getComputedStyle(valued).color === getComputedStyle(prose).color,
  lifted: paint(lifted) === token(3),
  fit: [box.left - letters.left, box.right - letters.right],
  legend: Array.from(document.querySelectorAll(".hl-legend mark")).map(paint).join() === [token(1), token(2)].join(),
};
""")
        assert seen["valued"] and seen["bare"] and seen["ink"] and seen["lifted"] and seen["legend"], seen
        assert all(abs(edge) < 0.5 for edge in seen["fit"]), seen
    finally:
        if browser is not None:
            browser.quit()

    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()

        def checked():
            artifact = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["slides"]
            done = artifact["layout_check"]["checked_revision"] == artifact["revision"]
            return artifact["layout_check"]["errors"] if done else None

        errors = wait_until(checked, timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        lifted = [error for error in errors if " HTML " in error]
        assert any('"a long line running well past' in error and "runs past its box (right by" in error
                   for error in lifted), errors
        assert any('"words over the label" prints over label "covered"' in error for error in lifted), errors
        # The descenders of a 21px line ran through the upper part of a 13px label under it, less
        # than half the label's height, and the line's room was read in place of its letters.
        assert any('prints over label "resting pitch between loaves"' in error for error in lifted), errors
        assert not any("key item" in error for error in lifted), errors
    finally:
        shared.stop()


@needs_browser
def test_takeaway_keeps_lead_typography_and_body_geometry_across_skins(tmp_path: Path) -> None:
    """A final takeaway uses the lead's face while the body keeps its opening and spread.

    The same content is built with two skins so this checks the shared engine contract,
    rather than one skin's cascade. The second page also exercises the no-lead branch.
    """
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8"><title>Takeaway</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="With lead">'
        '<p class="lead">Opening result.</p>'
        '<div class="middle" style="height: 30px">middle one</div>'
        '<div class="middle" style="height: 30px">middle two</div>'
        '<div class="middle" style="height: 30px">middle three</div>'
        '<p class="takeaway">The decision is ready.</p>'
        '</section>\n'
        '<section data-title="Without lead">'
        '<div class="middle" style="height: 30px">middle one</div>'
        '<div class="middle" style="height: 30px">middle two</div>'
        '<p class="takeaway">The decision still holds.</p>'
        '</section>\n'
        '</body>\n', encoding="utf-8")

    skins = []
    for name, font, size, width in (
        ("skin-a", '"Courier New", monospace', "23px", "1000px"),
        ("skin-b", 'Georgia, serif', "27px", "1050px"),
    ):
        skin = tmp_path / name
        skin.mkdir()
        (skin / "skin.css").write_text(
            f":root {{ --font: {font}; }}\n.lead {{ font-family: {font}; font-size: {size}; max-width: {width}; }}\n",
            encoding="utf-8")
        skins.append((name, skin))

    browser = None
    try:
        browser = launch()
        rendered = {}
        for name, skin in skins:
            html = tmp_path / f"{name}.html"
            build(content, html, skin)
            browser.navigate(html.as_uri())
            wait_until(lambda: browser.execute_script("return !!document.querySelector('.body')"))
            page = browser.find_element("css selector", "section.page:nth-of-type(2)")
            page.screenshot(str(tmp_path / f"{name}.png"))
            rendered[name] = browser.execute_script("""
const pages = document.querySelectorAll('section.page');
const read = (page) => {
  const body = page.querySelector('.body');
  const bodyStyle = getComputedStyle(body);
  const lead = page.querySelector('.body > p.lead:not(.takeaway)');
  const takeaway = page.querySelector('.body > p.takeaway');
  const middle = [...page.querySelectorAll('.body > .rest > .middle')];
  const box = (el) => { const r = el.getBoundingClientRect();
    return {top: r.top, bottom: r.bottom, left: r.left, right: r.right}; };
  const textBox = (el) => {
    const range = document.createRange(); range.selectNodeContents(el);
    return box(range);
  };
  return {body: box(body), bodyContentWidth: body.clientWidth - parseFloat(bodyStyle.paddingLeft)
            - parseFloat(bodyStyle.paddingRight),
          lead: lead && box(lead), takeaway: box(takeaway),
          takeawayText: textBox(takeaway),
          middle: middle.map(box), leadStyle: lead && {
            font: getComputedStyle(lead).fontFamily,
            size: getComputedStyle(lead).fontSize,
            align: getComputedStyle(lead).textAlign},
          takeawayStyle: {font: getComputedStyle(takeaway).fontFamily,
                          size: getComputedStyle(takeaway).fontSize,
                          align: getComputedStyle(takeaway).textAlign},
          scroll: [body.scrollWidth, body.clientWidth, body.scrollHeight, body.clientHeight]};
};
return {withLead: read(pages[1]), withoutLead: read(pages[2])};
""")

            for page in rendered[name].values():
                assert page["scroll"][0] <= page["scroll"][1]
                assert page["scroll"][2] <= page["scroll"][3]
                for child in ([page["lead"]] if page["lead"] else []) + [page["takeaway"]] + page["middle"]:
                    assert page["body"]["left"] - 1 <= child["left"] <= child["right"] <= page["body"]["right"] + 1
                    assert page["body"]["top"] - 1 <= child["top"] <= child["bottom"] <= page["body"]["bottom"] + 1

            with_lead = rendered[name]["withLead"]
            assert {key: with_lead["leadStyle"][key] for key in ("font", "size")} == {
                key: with_lead["takeawayStyle"][key] for key in ("font", "size")}
            assert with_lead["leadStyle"]["align"] == "start"
            assert with_lead["takeawayStyle"]["align"] == "center"
            assert abs((with_lead["takeaway"]["left"] + with_lead["takeaway"]["right"])
                       / 2 - (with_lead["body"]["left"] + with_lead["body"]["right"]) / 2) < 1
            assert abs((with_lead["takeawayText"]["left"] + with_lead["takeawayText"]["right"])
                       / 2 - (with_lead["body"]["left"] + with_lead["body"]["right"]) / 2) < 1
            assert abs((with_lead["takeaway"]["right"] - with_lead["takeaway"]["left"])
                       - with_lead["bodyContentWidth"]) < 1
            assert with_lead["lead"]["top"] < with_lead["body"]["top"] + 40
            assert with_lead["takeaway"]["bottom"] > with_lead["body"]["bottom"] - 45
            gaps = ([with_lead["middle"][0]["top"] - with_lead["lead"]["bottom"]]
                    + [b["top"] - a["bottom"] for a, b in zip(with_lead["middle"], with_lead["middle"][1:])]
                    + [with_lead["takeaway"]["top"] - with_lead["middle"][-1]["bottom"]])
            assert min(gaps) > 35, gaps
            assert max(gaps[1:-1]) - min(gaps[1:-1]) < 4, gaps
            assert abs(gaps[0] - gaps[-1]) < 20, gaps
            assert rendered[name]["withoutLead"]["lead"] is None
            assert rendered[name]["withoutLead"]["takeaway"]["bottom"] > rendered[name]["withoutLead"]["body"]["bottom"] - 45

        assert rendered["skin-a"]["withLead"]["leadStyle"] != rendered["skin-b"]["withLead"]["leadStyle"]
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_display_math_matches_its_paragraph(tmp_path: Path) -> None:
    """KaTeX enlarges maths to 1.21em. That suits inline maths in a line of text, but a
    display equation standing alone then overpowers the body, so it takes the paragraph's
    size. KaTeX's own stylesheet is written after the skeleton, so the rule only holds if
    the skeleton's selector outweighs it."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Math</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Math"><p>Inline $a^2$ here.</p><p>$$b^2 + c^2$$</p></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script(
            "return !!document.querySelector('.katex-display > .katex')"))
        sizes = browser.execute_script("""
const page = document.querySelectorAll('section.page')[1];
const size = (el) => parseFloat(getComputedStyle(el).fontSize);
return {paragraph: size(page.querySelector('p')),
        inline: size(page.querySelector('p .katex')),
        display: size(page.querySelector('.katex-display > .katex')),
        spacing: getComputedStyle(page.querySelector('p')).letterSpacing};
""")
        assert abs(sizes["display"] - sizes["paragraph"]) < 0.5
        assert sizes["inline"] > sizes["paragraph"] + 1  # inline keeps KaTeX's enlargement
        # A paragraph carries a hundredth of a pixel between its letters. That is what
        # keeps Safari off the measuring path that opens a gap before an inline box set at
        # another size, which a paragraph with maths in it is.
        assert sizes["spacing"] == "0.01px", sizes
    finally:
        if browser is not None:
            browser.quit()


def test_source_beside_comment_selects_the_words_in_the_editor_in_split(tmp_path: Path) -> None:
    """Source beside Comment selects the words in the edit file, and → Preview in the editor
    marks source words on the page. Either turns the view to Split."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    select = '''
      const frame = document.querySelector("#artifact-frame");
      const words = frame.contentDocument.querySelector("#target").firstChild;
      const selection = frame.contentWindow.getSelection();
      selection.removeAllRanges();
      const range = frame.contentDocument.createRange();
      range.setStart(words, 0);
      range.setEnd(words, 8);
      selection.addRange(range);
    '''
    shown = 'return !document.querySelector("#selection-menu").classList.contains("hidden")'
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        # Pressed in the Preview alone, Source turns the view to Split and selects the words.
        browser.execute_script(select)
        wait_until(lambda: browser.execute_script(shown))
        browser.find_element("css selector", "#selection-source-btn").click()
        wait_until(lambda: browser.execute_script(
            'return document.querySelector(".layout").classList.contains("view-split")'))
        row = next(index for index, line in enumerate(slides.read_text(encoding="utf-8").split("\n"))
                   if "Selected sentence." in line)
        picked = wait_until(lambda: browser.execute_script('''
          const editor = (window.wrappedJSObject || window).ace.edit("source-editor");
          const text = editor.getSelectedText();
          return text ? {text, row: editor.getSelectionRange().start.row} : false;
        '''))
        assert picked == {"text": "Selected", "row": row}

        # And back: → Preview on words selected in the editor alone turns the view to Split
        # and marks them on the page.
        browser.find_element("css selector", '[data-view="source"]').click()
        wait_until(lambda: browser.execute_script(
            'return document.querySelector(".layout").classList.contains("view-source")'))
        column = slides.read_text(encoding="utf-8").split("\n")[row].index("sentence.")
        browser.execute_script(f'''
          const page = window.wrappedJSObject || window;
          const editor = page.ace.edit("source-editor");
          const Range = page.ace.require("ace/range").Range;
          editor.selection.setRange(new Range({row}, {column}, {row}, {column + 8}));
          editor.focus();
        ''')
        # Its keys, Ctrl+Alt+P, do what the button does.
        browser.actions("key", "keyboard").key_down(MOD).key_down("\ue00a") \
            .key_down("p").key_up("p").key_up("\ue00a").key_up(MOD).perform()
        marked = wait_until(lambda: browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const mark = doc.querySelector(".html-mcp-shown");
          if (!mark) return false;
          const words = doc.createRange();
          const text = doc.querySelector("#target").firstChild;
          words.setStart(text, 9);
          words.setEnd(text, 17);
          const want = words.getBoundingClientRect();
          const got = mark.getBoundingClientRect();
          return [got.left - want.left, got.right - want.right, got.top - want.top];
        '''))
        assert all(abs(value) < 2 for value in marked), marked
        assert browser.execute_script('return document.querySelector(".layout").classList.contains("view-split")')
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


def test_source_and_page_find_a_formula_by_the_tex_katex_keeps(tmp_path: Path) -> None:
    """A formula the page draws with KaTeX is found in the source by the TeX KaTeX keeps in
    its annotation, and TeX selected in the source marks the drawn formula."""
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Math</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Delay">\n<p>The delay $R_d C$ grows while $R_d$ shrinks.</p>\n</section>\n'
        '</body>\n', encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html",
                                 "template": "neutral-slides", "content": "content.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        browser.find_element("css selector", '[data-view="split"]').click()
        wait_until(lambda: browser.execute_script(
            'const page = window.wrappedJSObject || window;'
            'return page.ace && page.ace.edit("source-editor").getValue().includes("R_d C")'))
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#artifact-frame").contentDocument.querySelectorAll(".katex").length === 2'))
        browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const formula = frame.contentDocument.querySelector(".katex .katex-html");
          const selection = frame.contentWindow.getSelection();
          selection.removeAllRanges();
          const range = frame.contentDocument.createRange();
          range.selectNodeContents(formula);
          selection.addRange(range);
        ''')
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        browser.find_element("css selector", "#selection-source-btn").click()
        picked = wait_until(lambda: browser.execute_script(
            'return (window.wrappedJSObject || window).ace.edit("source-editor").getSelectedText() || false'))
        assert picked == "R_d C"

        line = content.read_text(encoding="utf-8").split("\n").index(
            "<p>The delay $R_d C$ grows while $R_d$ shrinks.</p>")
        column = "<p>The delay $R_d C$ grows while $R_d$ shrinks.</p>".index("$R_d$") + 1
        browser.execute_script(f'''
          const page = window.wrappedJSObject || window;
          const editor = page.ace.edit("source-editor");
          const Range = page.ace.require("ace/range").Range;
          editor.selection.setRange(new Range({line}, {column}, {line}, {column + 3}));
          document.querySelector("#source-page-btn").click();
        ''')
        marked = wait_until(lambda: browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const mark = doc.querySelector(".html-mcp-shown");
          if (!mark) return false;
          const want = doc.querySelectorAll(".katex")[1].getBoundingClientRect();
          const got = mark.getBoundingClientRect();
          return [got.left - want.left, got.right - want.right];
        '''))
        assert all(abs(value) < 2 for value in marked), marked
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


def test_a_drag_over_a_formula_selects_the_letters_it_went_over(tmp_path: Path) -> None:
    """KaTeX lays a formula out in inline tables whose cells lie over its letters. A drag over
    the words under a brace in a figure's formula selected nothing, and one from the words
    beside an inline formula into it selected a block of cells. A drag within a formula selects
    the letters it went over, and whole what it cuts through; one between a formula and the words
    beside it takes the formula whole. Source shows the formula's TeX for any of its letters, and
    a comment is marked by one box over its letters, not by each of KaTeX's boxes and those of its
    hidden copy. A press that does not move selects nothing."""
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Math</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Oven">\n'
        '<svg viewBox="0 0 1000 160" width="1000">\n'
        '<foreignObject x="0" y="0" width="1000" height="120"><div style="font-size: 24px; text-align: center">'
        '$t + \\underbrace{\\boxed{a\\,\\mathrm{TOP} + b\\,\\mathrm{BASE}}}_{\\text{bake cost, the crust from oven heat}}$'
        '</div></foreignObject>\n</svg>\n'
        '<p id="words">Bake it at $T_{oven} = 220$ for a while.</p>\n'
        '<p id="lines" style="text-align: center">$$\\begin{gathered} t_{\\mathrm{bake}}(h) = k\\, H + t_0 \\\\[4pt] '
        'k = \\min_{a,\\, b}\\; \\frac{p_a + 0.5\\,(b + q)}{w} \\end{gathered}$$</p>\n</section>\n'
        '</body>\n', encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html",
                                 "template": "neutral-slides", "content": "content.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}"
        browser = launch()
        browser.set_window_rect(width=1400, height=1000)
        browser.navigate(base)
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#artifact-frame").contentDocument.querySelectorAll(".katex").length === 3'))

        def edges(formula: int, word: str) -> tuple[list[float], list[float]]:
            """The screen points just inside the left and the right edge of the first *word* that the
            page's *formula*th formula draws, or of a word of the text around them with -1."""
            return browser.execute_script('''
              const [formula, word] = arguments;
              const frame = document.querySelector("#artifact-frame");
              const doc = frame.contentDocument;
              const root = formula < 0 ? doc.getElementById("words") : doc.querySelectorAll(".katex-html")[formula];
              doc.querySelector("#words").scrollIntoView({block: "center"});
              const outer = frame.getBoundingClientRect();
              const walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT);
              const nodes = [];
              for (let node = walker.nextNode(); node; node = walker.nextNode()) nodes.push(node);
              // A letter by itself before the same one inside a word.
              const node = nodes.find((one) => one.nodeValue === word) ?? nodes.find((one) => one.nodeValue.includes(word));
              const range = doc.createRange();
              range.setStart(node, node.nodeValue.indexOf(word));
              range.setEnd(node, node.nodeValue.indexOf(word) + word.length);
              const box = range.getBoundingClientRect();
              const y = outer.top + box.top + box.height / 2;
              return [[outer.left + box.left + 1, y], [outer.left + box.right - 1, y]];
            ''', script_args=[formula, word])

        def drag(start, end) -> dict:
            browser.execute_script('document.querySelector("#artifact-frame").contentWindow.getSelection().removeAllRanges()')
            browser.actions("pointer", "mouse", {"pointerType": "mouse"}) \
                .pointer_move(round(start[0]), round(start[1])).pointer_down() \
                .pointer_move(round(end[0]), round(end[1]), duration=300).pointer_up().perform()
            time.sleep(0.3)
            return browser.execute_script('''
              const doc = document.querySelector("#artifact-frame").contentDocument;
              const selection = doc.defaultView.getSelection();
              if (selection.rangeCount === 0 || selection.isCollapsed) return {collapsed: true};
              const range = selection.getRangeAt(0);
              const whole = [...doc.querySelectorAll(".katex")].map((formula) => range.comparePoint(formula, 0) === 0
                && range.comparePoint(formula, formula.childNodes.length) === 0);
              return {whole, text: range.toString().replace(/\\u200b/g, "").replace(/\\s+/g, " "),
                      menu: !document.querySelector("#selection-menu").classList.contains("hidden")};
            ''')

        FIGURE, INLINE, LINES = 0, 1, 2
        crust, oven = edges(FIGURE, "crust")[0], edges(FIGURE, "oven")[1]
        for start, end in ((crust, oven), (oven, crust)):
            assert drag(start, end) == {"whole": [False] * 3, "text": "crust from oven", "menu": True}
        into = drag(edges(-1, "Bake")[0], edges(INLINE, "220")[1])
        assert into["whole"] == [False, True, False] and into["text"].startswith("Bake it at") and into["menu"], into
        browser.execute_script('document.querySelector("#artifact-frame").contentWindow.getSelection().removeAllRanges()')
        browser.actions("pointer", "mouse", {"pointerType": "mouse"}) \
            .pointer_move(round(oven[0]), round(oven[1])).pointer_down().pointer_up().perform()
        time.sleep(0.3)
        assert browser.execute_script(
            'return document.querySelector("#artifact-frame").contentWindow.getSelection().isCollapsed')

        # Two lines: t_bake(h) = k H + t_0, and k = min over a, b of a fraction.
        k, tall = edges(LINES, "k"), edges(LINES, "H")
        for start, end, text in (
                (k[0], k[1], "k"), (k[1], k[0], "k"), (k[0], tall[1], "kH"),
                # A script from outside it, and part of a fraction's half from inside.
                (tall[0], edges(LINES, "0")[1], "H+t0"),
                (edges(LINES, "0.5")[0], edges(LINES, "q")[1], "0.5(b+q")):
            assert drag(start, end) == {"whole": [False] * 3, "text": text, "menu": True}
        # From outside a fraction into it, all of it, and from one line into the other, both.
        fraction = drag(edges(LINES, "n")[0], edges(LINES, "0.5")[1])
        assert fraction["whole"] == [False] * 3 and set("minab,pw0.5(+q)") == set(fraction["text"].replace(" ", "")), fraction
        assert drag(tall[0], edges(LINES, "n")[0])["whole"] == [False, False, True]

        def comment(text: str) -> tuple[list[dict], dict]:
            """What is selected, commented on; the marks the comment has then, and its number, on screen."""
            browser.find_element("css selector", "#selection-comment-btn").click()
            wait_until(lambda: browser.execute_script('return document.querySelector("#compose-dialog").open === true'))
            browser.find_element("css selector", "#compose-text").send_keys(text)
            browser.find_element("css selector", "#compose-submit").click()
            wait_until(lambda: browser.execute_script('return document.querySelector("#compose-dialog").open === false'))
            made = wait_until(lambda: next((one for one in get_json(f"{base}/artifacts/slides/comments")["comments"]
                                            if one["thread"][0]["text"] == text), None))
            return wait_until(lambda: browser.execute_script('''
              const frame = document.querySelector("#artifact-frame");
              const outer = frame.getBoundingClientRect();
              const on = (element) => {
                const box = element.getBoundingClientRect();
                return {left: outer.left + box.left, right: outer.left + box.right, top: outer.top + box.top, bottom: outer.top + box.bottom};
              };
              const marks = [...frame.contentDocument.querySelectorAll(".html-mcp-highlight")]
                .filter((mark) => mark.dataset.commentId === arguments[0]);
              return marks.length > 0 && [marks.map(on), on(marks.at(-1).nextElementSibling)];
            ''', script_args=[made["id"]]))

        k = edges(LINES, "k")
        drag(k[0], k[1])
        [mark], number = comment("Which one is this?")
        assert abs(mark["left"] - k[0][0]) < 3 and abs(mark["right"] - k[1][0]) < 3, (mark, k)
        assert mark["top"] < k[0][1] < mark["bottom"], (mark, k)
        # Its number hides no letter: left of it stands the =, so it is above.
        assert number["bottom"] <= mark["top"] + 1 and abs(number["left"] - mark["left"]) < 2, (number, mark)
        drag(edges(LINES, "H")[0], edges(LINES, "n")[0])
        [mark], number = comment("Both lines.")
        # All of the formula's letters and nothing beside them: its hidden copy reaches far to the right.
        drawn = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const outer = frame.getBoundingClientRect();
          const base = frame.contentDocument.querySelector("#lines .katex-html .base").getBoundingClientRect();
          return {left: outer.left + base.left, right: outer.left + base.right,
                  top: outer.top + base.top, bottom: outer.top + base.bottom};
        ''')
        assert abs(mark["left"] - drawn["left"]) < 4 and abs(mark["right"] - drawn["right"]) < 4, (mark, drawn)
        assert abs(mark["top"] - drawn["top"]) < 12 and abs(mark["bottom"] - drawn["bottom"]) < 12, (mark, drawn)
        # Where nothing stands left of the words, the number does.
        assert number["right"] <= mark["left"], (number, mark)

        drag(edges(FIGURE, "crust")[0], edges(FIGURE, "oven")[1])
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        browser.find_element("css selector", "#selection-source-btn").click()
        picked = wait_until(lambda: browser.execute_script(
            'return (window.wrappedJSObject || window).ace?.edit("source-editor").getSelectedText() || false'))
        assert picked == "t + \\underbrace{\\boxed{a\\,\\mathrm{TOP} + b\\,\\mathrm{BASE}}}_{\\text{bake cost, the crust from oven heat}}"
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


def test_the_area_button_draws_a_box_to_comment_on(tmp_path: Path) -> None:
    """With the box tool on, a drag on a page draws a box even where it starts on text. The box is
    stored in page pixels, drawn back on its page, and cropped by the render as image(bbox)
    asks, and the button comes up again once it is drawn."""
    import struct

    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}"
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(base)
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        page = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const page = frame.contentDocument.querySelector("main.pages > section.page");
          const outer = frame.getBoundingClientRect();
          const rect = page.getBoundingClientRect();
          return [outer.left + rect.left, outer.top + rect.top, rect.width / page.offsetWidth];
        ''')

        def at(x, y):
            return int(page[0] + x * page[2]), int(page[1] + y * page[2])

        browser.find_element("css selector", "#area-btn").click()
        assert browser.execute_script(
            'return document.querySelector("#area-btn").getAttribute("aria-pressed")') == "true"
        start, end = at(30, 40), at(430, 240)   # from the heading's words into empty page
        browser.actions("pointer", "mouse", {"pointerType": "mouse"}) \
            .pointer_move(*start).pointer_down() \
            .pointer_move(end[0], end[1], duration=300).pointer_up().perform()
        wait_until(lambda: browser.execute_script('return document.querySelector("#compose-dialog").open'))
        assert browser.execute_script(
            'return document.querySelector("#compose-anchor").textContent') == "A box on page 1: First"
        assert browser.execute_script('''
          return document.querySelector("#area-btn").getAttribute("aria-pressed") === "false"
            && !document.querySelector("#artifact-frame").contentDocument.documentElement
                 .classList.contains("html-mcp-area-mode")
            && document.querySelector("#artifact-frame").contentWindow.getSelection().isCollapsed;
        ''')
        browser.execute_script('''
          document.querySelector("#compose-text").value = "this box";
          document.querySelector("#compose-form").requestSubmit();
        ''')
        comments = wait_until(lambda: get_json(f"{base}/artifacts/slides/comments")["comments"] or False)
        anchor = comments[0]["anchor"]
        assert (anchor["kind"], anchor["number"], anchor["title"]) == ("area", 1, "First")
        assert all(abs(got - want) <= 2 / page[2] for got, want in zip(anchor["bbox"], (30, 40, 430, 240))), anchor

        drawn = wait_until(lambda: browser.execute_script(f'''
          const mark = document.querySelector("#artifact-frame").contentDocument
            .querySelector('.html-mcp-area[data-comment-id="{comments[0]["id"]}"]');
          return mark && [mark.offsetLeft, mark.offsetTop, mark.offsetWidth, mark.offsetHeight];
        '''))
        x1, y1, x2, y2 = anchor["bbox"]
        assert drawn == [round(x1), round(y1), round(x2 - x1), round(y2 - y1)]

        with urllib.request.urlopen(
                f"{base}/artifacts/slides/render/page?page=1&dpi=72&bbox={x1},{y1},{x2},{y2}", timeout=60) as response:
            png = response.read()
        width, height = struct.unpack(">II", png[16:24])
        # Page pixels are 0.75 points, and the crop keeps 8 pixels around the box.
        assert abs(width - (x2 - x1 + 16) * 0.75) <= 2 and abs(height - (y2 - y1 + 16) * 0.75) <= 2
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_the_top_bar_starts_with_the_folder_and_the_file_and_every_tab_keeps_its_words_in_the_middle(
        tmp_path: Path) -> None:
    """The top bar starts with the folder button and the artifacts' tabs, the page's subject, with
    no name of the tool and no line between them, and the status after them. The view tabs, the artifacts' tabs, the sidebar's tabs and Help's tabs each have as much
    room above their words as below them, the line under the tab shown included."""
    for name, html in (("slides", slides_html()), ("report", report_html())):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.html").write_text(html, encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides/slides.html"},
                      "report": {"layout": "report", "main": "report/report.html"}},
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
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        assert browser.execute_script('return document.querySelector(".topbar h1")') is None
        assert browser.execute_script('return [...document.querySelector(".topbar").children].slice(0, 3)'
                                      '.map((child) => child.id || child.className)') == [
            "files-btn", "artifact-switch", "artifact-meta"]
        # No line parts the tabs from the folder button before them, and no file name stands in
        # the bar: it was the same for every deck.
        assert browser.execute_script(
            'return getComputedStyle(document.querySelector("#artifact-switch")).borderLeftWidth') == "0px"
        assert browser.execute_script('return document.querySelector("#main-file")') is None
        # Each tab carries its kind, drawn before its name, which stays the tab's whole text.
        assert browser.execute_script(
            'return [...document.querySelectorAll(".artifact-tab")].map((tab) => [tab.textContent, tab.dataset.kind,'
            ' getComputedStyle(tab, "::before").width]);') == [["slides", "slides", "13px"], ["report", "paper", "10px"]]
        browser.execute_script('document.querySelector("#help-btn").click()')
        wait_until(lambda: browser.execute_script('return document.querySelector("#help-dialog")?.open === true'))
        tabs = browser.execute_script('''
          return [...document.querySelectorAll(".view-tab, .artifact-tab, .tab-btn, #help-tabs [role=tab]")].map((tab) => {
            const s = getComputedStyle(tab), px = (name) => parseFloat(s[name]);
            return [tab.className || tab.id, px("borderTopWidth") + px("paddingTop") - px("borderBottomWidth") - px("paddingBottom")];
          });''')
        kinds = {name.split()[0] if not name.startswith("help-tab-") else "help" for name, _ in tabs}
        assert {"view-tab", "artifact-tab", "tab-btn", "help"} <= kinds
        assert [tab for tab in tabs if tab[1]] == []
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_the_top_bar_is_one_row_at_every_width_and_the_artifacts_tabs_scroll(tmp_path: Path) -> None:
    """With five artifacts the top bar is one row at every width and every text size, no part of
    it under another, as high as on a wide screen, and on a phone as high as a phone's bar: it
    fits its width, the page does not scroll sideways, the buttons at its end stay, and the
    artifacts' tabs keep the room of a tab and scroll sideways to the rest with no scrollbar
    under them. A bar with too little room even so takes its steps in their order, and a wide
    screen takes none. The open tab stays in the row as it narrows, from its start when it is
    wider than the row, a wheel turns the row, and the row stays where it was turned when the
    page draws its tabs again."""
    names = ["weekly-progress-slides", "report", "method-overview", "results", "appendix"]
    for name in names:
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.html").write_text(report_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {name: {"layout": "report", "main": f"{name}/{name}.html"} for name in names},
        "watch": ["**/*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")

    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1500, height=900)
        browser.navigate(f"http://127.0.0.1:{port}")
        script = browser.execute_script
        wait_until(lambda: script(READY),
                   timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(READY_SEEN))
        wait_until(lambda: script('return document.querySelectorAll(".artifact-tab").length') == len(names))
        bar = '''return (async () => {
          await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
          const bar = document.querySelector(".topbar");
          const tabs = document.querySelector("#artifact-tabs");
          const shown = (selector) => bar.querySelector(selector).getBoundingClientRect().width > 0;
          // One row: each part starts above where every other ends, and the tabs have no
          // scrollbar's room under them, which a system that draws scrollbars would give them.
          const parts = [...bar.children].map((part) => part.getBoundingClientRect()).filter((box) => box.width > 0 && box.height > 0);
          return {fits: bar.scrollWidth <= bar.clientWidth && document.documentElement.scrollWidth <= innerWidth,
                  row: Math.max(...parts.map((box) => box.top)) < Math.min(...parts.map((box) => box.bottom)),
                  bare: tabs.offsetHeight - tabs.clientHeight < 1, height: bar.getBoundingClientRect().height,
                  opens: tabs.querySelector(".active").getBoundingClientRect().left >= tabs.getBoundingClientRect().left - 1,
                  steps: [...bar.classList].filter((name) => name !== "topbar"),
                  kept: ["#files-btn", "#fullscreen-btn", "#more-btn", "#sidebar-toggle-btn"].every(shown),
                  tabs: tabs.clientWidth, reach: tabs.scrollWidth, phone: matchMedia("(max-width: 560px)").matches,
                  current: document.querySelector("#artifact-current-btn").getBoundingClientRect().width};
        })();'''
        order = ["no-meta", "icons", "tight", "tabs-cut"]
        sizes = script('return [...document.querySelectorAll("[data-text-choice]")].map((button) => button.dataset.textChoice)')
        assert len(sizes) >= 5
        for size in sizes:
            script(f'document.querySelector(\'[data-text-choice="{size}"]\').click()')
            # A wide screen's bar, and a phone's, which has a form of its own.
            for widest, widths in ((1500, (1100, 950, 705, 561)), (560, (480, 360))):
                browser.set_window_rect(width=widest, height=900)
                high = script(bar)["height"]
                for width in (widest, *widths):
                    browser.set_window_rect(width=width, height=900)
                    now = script(bar)
                    assert now["fits"] and now["kept"] and now["row"] and now["bare"] and now["opens"], (width, size, now)
                    assert abs(now["height"] - high) < 1, (width, size, now, high)
                    # On a phone one button names the artifact shown in place of the row.
                    if now["phone"]:
                        assert now["tabs"] == 0 and now["current"] >= 48, (width, size, now)
                    else:
                        assert now["tabs"] >= 72 and now["reach"] >= now["tabs"] and now["current"] == 0, (
                            width, size, now)
                    if width == 705:
                        cut = now
                    assert now["steps"] == order[:len(now["steps"])], (width, size, now)
        # The tabs past the row's end are reached by scrolling it sideways.
        assert cut["reach"] > cut["tabs"]
        steps = now["steps"]
        script('document.querySelector(\'[data-text-choice="100"]\').click()')
        browser.set_window_rect(width=1500, height=900)
        assert script(bar)["steps"] == []
        # At the largest size a phone's width in a window with a mouse, whose view tabs are in
        # the bar, takes steps, as many as the fonts of the system need.
        assert steps and steps == order[:len(steps)]
        # The last artifact's tab, open, stays in the row as the window narrows.
        script('[...document.querySelectorAll(".artifact-tab")].at(-1).click()')
        wait_until(lambda: script('return document.querySelector(".artifact-tab.active")?.textContent') == names[-1])
        browser.set_window_rect(width=705, height=900)
        wait_until(lambda: script('''
          const row = document.querySelector("#artifact-tabs").getBoundingClientRect();
          const open = document.querySelector(".artifact-tab.active").getBoundingClientRect();
          return open.left >= row.left - 1 && open.right <= row.right + 1;
        '''))
        # A wheel that goes up and down turns the row, which shows no scrollbar to drag.
        turned = script('''
          const row = document.querySelector("#artifact-tabs");
          const before = row.scrollLeft;
          const wheel = new WheelEvent("wheel", {deltaY: -60, bubbles: true, cancelable: true});
          row.dispatchEvent(wheel);
          return [before - row.scrollLeft, wheel.defaultPrevented];
        ''')
        assert turned == [60, True], turned
        # With Ctrl held a wheel is the artifact's zoom, as a trackpad's pinch is: the row leaves
        # it to the page.
        zoom = script('''
          const row = document.querySelector("#artifact-tabs");
          const before = row.scrollLeft;
          const wheel = new WheelEvent("wheel", {deltaY: -60, ctrlKey: true, cancelable: true});
          row.dispatchEvent(wheel);
          return [before - row.scrollLeft, wheel.defaultPrevented];
        ''')
        assert zoom == [0, False], zoom
        # The open artifact's file changes, and the page draws its tabs again before it shows the
        # new page: the row stays.
        at = script('return document.querySelector("#artifact-tabs").scrollLeft')
        (tmp_path / names[-1] / f"{names[-1]}.html").write_text(
            report_html().replace("</main>", '<section class="page"><h1>More</h1></section></main>'), encoding="utf-8")
        wait_until(lambda: script(
            'return document.querySelector("#artifact-frame").contentDocument.querySelectorAll("section.page").length') == 4)
        assert script('return document.querySelector("#artifact-tabs").scrollLeft') == at
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_narrow_screen_puts_the_comments_under_the_artifact(tmp_path: Path) -> None:
    """Side by side, a phone left the artifact 150px of a 450px screen and pushed the row of
    controls past the right edge, the control that hides the comments among them. A phone is
    long rather than wide, so the comments belong under the artifact."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")

    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=420, height=800)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        measured = browser.execute_script('''
          const pane = document.querySelector("#artifact-pane").getBoundingClientRect();
          const toggle = document.querySelector("#sidebar-toggle-btn").getBoundingClientRect();
          const bar = document.querySelector(".topbar");
          return {width: window.innerWidth, height: window.innerHeight,
                  paneWidth: pane.width, paneBottom: pane.bottom,
                  toggleRight: toggle.right, barOverflow: bar.scrollWidth - bar.clientWidth,
                  collapsed: document.querySelector(".layout").classList.contains("sidebar-collapsed")};
        ''')
        assert measured["paneWidth"] >= measured["width"] - 2   # the artifact has the screen
        assert measured["toggleRight"] <= measured["width"]     # and the control is reachable
        assert measured["barOverflow"] <= 1                     # nothing runs off the row
        assert measured["collapsed"]                            # comments wait to be asked for

        browser.find_element("css selector", "#sidebar-toggle-btn").click()
        opened = browser.execute_script('''
          const pane = document.querySelector("#artifact-pane").getBoundingClientRect();
          const side = document.querySelector("#sidebar").getBoundingClientRect();
          return {paneWidth: pane.width, paneBottom: pane.bottom,
                  sideTop: side.top, sideWidth: side.width, sideHeight: side.height};
        ''')
        assert opened["sideHeight"] > 50                        # the comments are on screen
        assert opened["sideTop"] >= opened["paneBottom"] - 2    # under the artifact, not over it
        assert opened["paneWidth"] >= measured["width"] - 2     # which keeps the whole width

        # The bar along the top of the comments is drawn as the split's is: a thin band with
        # a 3px bar centred in it, not a thick strip of its own.
        drawn = browser.execute_script('''
          const grip = document.querySelector("#sidebar-grip");
          const bar = getComputedStyle(grip, "::before");
          return {band: grip.getBoundingClientRect().height, barWidth: bar.width, barHeight: bar.height};
        ''')
        assert drawn["band"] <= 12, drawn
        assert (drawn["barWidth"], drawn["barHeight"]) == ("32px", "3px"), drawn

        # The bar along the top of the comments drags the split, so either side can be given
        # the screen without the other going away.
        box = browser.execute_script(
            'const r = document.querySelector("#sidebar-grip").getBoundingClientRect();'
            'return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};')
        drag = browser.actions("pointer", "mouse", {"pointerType": "mouse"})
        drag.pointer_move(box["x"], box["y"]).pointer_down()
        for step in range(1, 5):
            drag.pointer_move(box["x"], box["y"] - 30 * step, duration=30)
        drag.pointer_up().perform()
        dragged = browser.execute_script('''
          const pane = document.querySelector("#artifact-pane").getBoundingClientRect();
          const side = document.querySelector("#sidebar").getBoundingClientRect();
          return {paneHeight: pane.height, sideHeight: side.height};
        ''')
        assert dragged["sideHeight"] > opened["sideHeight"] + 40   # dragged up, so it grew
        assert dragged["paneHeight"] > 80                          # and the artifact is still there
        # The height is written once the drag ends, not on every move it passes through.
        kept = browser.execute_script(
            'return {stored: Number(localStorage.getItem("htmlMcpPanelHeight")),'
            ' height: document.querySelector("#sidebar").getBoundingClientRect().height};')
        assert abs(kept["stored"] - kept["height"]) <= 2

        # The tab row sits right under the bar and the drag moves the panel's edge out from
        # under the finger, so the tap that ends a drag was landing on a tab.
        browser.execute_script('''
          document.body.dataset.tabClicks = "0";
          for (const tab of document.querySelectorAll(".tab-btn")) {
            tab.addEventListener("click", () => {
              document.body.dataset.tabClicks = String(Number(document.body.dataset.tabClicks) + 1);
            });
          }
        ''')
        before = browser.execute_script(
            'return document.querySelector(".tab-btn.active").dataset.tab;')
        box = browser.execute_script(
            'const r = document.querySelector("#sidebar-grip").getBoundingClientRect();'
            'return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};')
        drag = browser.actions("pointer", "mouse", {"pointerType": "mouse"})
        drag.pointer_move(box["x"], box["y"]).pointer_down()
        for step in range(1, 4):
            drag.pointer_move(box["x"], box["y"] + 12 * step, duration=30)
        drag.pointer_up().perform()
        # The click a finger leaves where the drag ended is swallowed once.
        browser.execute_script('document.querySelector(".tab-btn[data-tab=\\"pages\\"]").click();')
        assert browser.execute_script("return document.body.dataset.tabClicks") == "0"
        assert browser.execute_script(
            'return document.querySelector(".tab-btn.active").dataset.tab;') == before
        # Only that one: the next press is the reader's, and it goes through.
        time.sleep(0.5)
        browser.execute_script('document.querySelector(".tab-btn[data-tab=\\"pages\\"]").click();')
        assert browser.execute_script("return document.body.dataset.tabClicks") == "1"
        assert browser.execute_script(
            'return document.querySelector(".tab-btn.active").dataset.tab;') == "pages"
        browser.execute_script(f'document.querySelector(\'.tab-btn[data-tab="{before}"]\').click();')

        # The whole band answers a touch, its top edge included, not only the bar drawn in it.
        band = browser.execute_script('''
          const grip = document.querySelector("#sidebar-grip");
          const box = grip.getBoundingClientRect();
          const near = document.elementFromPoint(box.left + box.width / 2, box.top + 1);
          return {grabbedNearTop: near === grip};
        ''')
        assert band["grabbedNearTop"], band

        # The keys move the bar as the split's do, and the height they reach is kept.
        keyed = browser.execute_script('''
          const grip = document.querySelector("#sidebar-grip");
          const before = document.querySelector("#sidebar").getBoundingClientRect().height;
          grip.focus();
          grip.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowUp", bubbles: true}));
          const after = document.querySelector("#sidebar").getBoundingClientRect().height;
          return {before, after, stored: Number(localStorage.getItem("htmlMcpPanelHeight"))};
        ''')
        assert keyed["after"] > keyed["before"] + 20, keyed
        assert abs(keyed["stored"] - keyed["after"]) <= 2, keyed

        # A tablet held upright has width to spare and still reads better with the comments
        # below, so the split follows the shape of the screen rather than its width.
        browser.set_window_rect(width=820, height=1200)
        wait_until(lambda: browser.execute_script("return window.innerWidth > 700"))
        upright = browser.execute_script('''
          const pane = document.querySelector("#artifact-pane").getBoundingClientRect();
          const side = document.querySelector("#sidebar").getBoundingClientRect();
          return {width: window.innerWidth, paneWidth: pane.width, paneBottom: pane.bottom,
                  sideTop: side.top, sideWidth: side.width};
        ''')
        assert upright["paneWidth"] >= upright["width"] - 2
        assert upright["sideTop"] >= upright["paneBottom"] - 2

        # Upright, the split stacks its panes above the comments, and the comments' bar
        # changes the height those panes share: the split's own bar was carried up the
        # screen with it. It stays where it was, and the ratio that keeps it there is what
        # the split remembers.
        browser.execute_script('document.querySelector(".view-tab[data-view=split]").click()')
        wait_until(lambda: browser.execute_script(
            'return getComputedStyle(document.querySelector("#split-grip")).display') != "none")
        split_center = '''
          const r = document.querySelector("#split-grip").getBoundingClientRect();
          return r.top + r.height / 2;'''
        split_ratio = 'return document.querySelector("#split-grip").getAttribute("aria-valuenow")'
        held = browser.execute_script(split_center)
        ratio_before = browser.execute_script(split_ratio)
        side_before = browser.execute_script(
            'return document.querySelector("#sidebar").getBoundingClientRect().height')
        box = browser.execute_script(
            'const r = document.querySelector("#sidebar-grip").getBoundingClientRect();'
            'return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};')
        drag = browser.actions("pointer", "mouse", {"pointerType": "mouse"})
        drag.pointer_move(box["x"], box["y"]).pointer_down()
        for step in range(1, 5):
            drag.pointer_move(box["x"], box["y"] - 40 * step, duration=30)
        drag.pointer_up().perform()
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#sidebar").getBoundingClientRect().height') > side_before + 120)
        assert abs(browser.execute_script(split_center) - held) <= 2
        ratio_after = browser.execute_script(split_ratio)
        assert ratio_after != ratio_before
        stored = browser.execute_script('return Number(localStorage.getItem("htmlMcpSplitRatio"))')
        assert round(stored * 100) == int(ratio_after)
        # The two bars are drawn alike, in bands of the same thickness.
        bars = browser.execute_script('''
          const split = getComputedStyle(document.querySelector("#split-grip"), "::after");
          const grip = document.querySelector("#sidebar-grip");
          const side = getComputedStyle(grip, "::before");
          return {split: [split.width, split.height], side: [side.width, side.height],
                  splitBand: document.querySelector("#split-grip").getBoundingClientRect().height,
                  band: grip.getBoundingClientRect().height};
        ''')
        assert bars["split"] == bars["side"] == ["32px", "3px"], bars
        assert abs(bars["band"] - bars["splitBand"]) <= 1, bars
        browser.execute_script('document.querySelector(".view-tab[data-view=preview]").click()')

        # A phone that enlarges text on its own doubled the labels inside the drawings while
        # the drawings kept their size, which put the numbers off the wires they name. The
        # page is drawn at one size and asks to keep it, down to the text in an svg: none,
        # which Chrome gives as 100%, the size as set. A browser that knows no such property,
        # as Safari on a Mac, never enlarges text on its own, so there is nothing to keep.
        adjust = browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const label = doc.querySelector("svg#chart text");
          const read = (el) => getComputedStyle(el).getPropertyValue("-webkit-text-size-adjust");
          return {root: read(doc.documentElement), label: label ? read(label) : null,
                  adjusts: CSS.supports("-webkit-text-size-adjust", "none") || CSS.supports("text-size-adjust", "none")};
        ''')
        kept = ("none", "100%") if adjust["adjusts"] else ("",)
        assert adjust["root"] in kept, adjust
        assert adjust["label"] in kept, adjust
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_slide_previews_open_from_the_first_button_and_lead_to_a_page(tmp_path: Path) -> None:
    """Scrolling a long deck to one page was slow. The first button of the workspace bar,
    with Fit right after it, opens a column of slide previews at the pane's left that
    scrolls on its own, and the deck moves over to make room. A click on a preview goes to
    that page and marks it. The same button folds the column away."""
    pages = "".join(
        f'<section class="page"><div data-layout-guard><h1>Page {number}</h1></div></section>'
        for number in range(1, 16))
    (tmp_path / "slides.html").write_text(
        f'<!doctype html><html><head><title>Long</title></head><body>'
        f'<main class="pages">{pages}</main></body></html>', encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")

    shared = SharedProjectServer(load_config(config_path))
    browser = None
    geometry = '''
      const pane = document.querySelector("#artifact-pane");
      const frame = document.querySelector("#artifact-frame").getBoundingClientRect();
      const thumbs = document.querySelector("#thumbs-frame").contentDocument;
      return {open: pane.classList.contains("thumbs-open"),
              shown: getComputedStyle(document.querySelector("#thumbs-pane")).display !== "none",
              frameLeft: frame.left - pane.getBoundingClientRect().left,
              previews: thumbs ? thumbs.querySelectorAll("main.pages > section.page").length : 0,
              scaled: thumbs ? thumbs.documentElement.style.getPropertyValue("--html-mcp-page-scale") !== "" : false,
              scrolls: thumbs ? thumbs.documentElement.scrollHeight > thumbs.documentElement.clientHeight : false};
    '''
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        order = browser.execute_script(
            'return Array.from(document.querySelector(".workspace-toolbar").children).map((child) => child.id || child.className)')
        # The switch of a received file's views (native-switch) is hidden here.
        assert order == ["thumbs-btn", "native-switch", "area-btn", "zoom-reset-btn", "fit-column-btn", "scripts-btn",
                         "search-btn"], order
        closed = browser.execute_script(geometry)
        assert not closed["open"] and not closed["shown"] and abs(closed["frameLeft"]) <= 1, closed

        browser.find_element("css selector", "#thumbs-btn").click()
        # The column takes clicks once its frame has loaded and its previews are set up, which
        # scales them: its pages are in the frame before that.
        opened = wait_until(lambda: (lambda now: now if now["previews"] == 15 and now["scaled"] else None)(
            browser.execute_script(geometry)))
        assert opened["open"] and opened["shown"] and abs(opened["frameLeft"] - 200) <= 1, opened
        assert opened["scrolls"], opened
        # WebKit on a Mac scrolls neither frame under the wheel with none or contain up and down.
        # Safari tells the two directions right only one by one.
        overscroll = browser.execute_script('''
          return ["#artifact-frame", "#thumbs-frame"].map((id) => {
            const doc = document.querySelector(id).contentDocument;
            const style = getComputedStyle(doc.documentElement);
            return [style.overscrollBehaviorX, style.overscrollBehaviorY];
          });
        ''')
        assert overscroll == [["none", "auto"], ["none", "auto"]], overscroll

        browser.execute_script('''
          const thumbs = document.querySelector("#thumbs-frame").contentDocument;
          thumbs.querySelectorAll("main.pages > section.page")[11]
            .dispatchEvent(new MouseEvent("click", {bubbles: true}));
        ''')
        wait_until(lambda: browser.execute_script('''
          const win = document.querySelector("#artifact-frame").contentWindow;
          const page = win.document.querySelectorAll("main.pages > section.page")[11];
          const thumbs = document.querySelector("#thumbs-frame").contentDocument;
          return Math.abs(page.getBoundingClientRect().top) < 30
            && thumbs.querySelectorAll("main.pages > section.page")[11].classList.contains("html-mcp-thumb-current");
        '''))

        # Read upward: the marked preview stays inside the column rather than at its top
        # edge, so the previews of the two pages just above it are wholly in sight.
        browser.execute_script('''
          const win = document.querySelector("#artifact-frame").contentWindow;
          const page = win.document.querySelectorAll("main.pages > section.page")[5];
          win.scrollTo(0, win.scrollY + page.getBoundingClientRect().top);
        ''')
        placed = wait_until(lambda: browser.execute_script('''
          const thumbs = document.querySelector("#thumbs-frame");
          const pages = thumbs.contentDocument.querySelectorAll("main.pages > section.page");
          if (!pages[5].classList.contains("html-mcp-thumb-current")) return null;
          return {twoAbove: pages[3].getBoundingClientRect().top,
                  marked: pages[5].getBoundingClientRect().top};
        '''))
        assert placed["twoAbove"] >= -1 and placed["marked"] > 0, placed

        # With the column focused, the arrow keys step the deck: two quick presses go two
        # pages on, not one, an up arrow comes back one, and Home goes to the first page.
        at_page = '''
          const index = arguments[0];
          const win = document.querySelector("#artifact-frame").contentWindow;
          const page = win.document.querySelectorAll("main.pages > section.page")[index];
          const thumbs = document.querySelector("#thumbs-frame").contentDocument;
          return Math.abs(page.getBoundingClientRect().top) < 30
            && thumbs.querySelectorAll("main.pages > section.page")[index].classList.contains("html-mcp-thumb-current");
        '''
        press = '''
          const thumbs = document.querySelector("#thumbs-frame").contentDocument;
          for (const key of arguments[0]) {
            thumbs.dispatchEvent(new thumbs.defaultView.KeyboardEvent("keydown", {key, bubbles: true, cancelable: true}));
          }
        '''
        browser.execute_script(press, script_args=[["ArrowDown", "ArrowDown"]])
        wait_until(lambda: browser.execute_script(at_page, script_args=[7]))
        browser.execute_script(press, script_args=[["ArrowUp"]])
        wait_until(lambda: browser.execute_script(at_page, script_args=[6]))
        browser.execute_script(press, script_args=[["Home"]])
        wait_until(lambda: browser.execute_script(at_page, script_args=[0]))

        browser.find_element("css selector", "#thumbs-btn").click()
        folded = browser.execute_script(geometry)
        assert not folded["open"] and not folded["shown"] and abs(folded["frameLeft"]) <= 1, folded
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_hiding_the_comments_keeps_the_page_being_read(tmp_path: Path) -> None:
    """Hiding the comments widens the artifact, and every page is drawn larger. Left at the
    same scroll position, the window showed page 9 where the reader had been on page 12,
    and showing the comments again went back to 12."""
    pages = "".join(
        f'<section class="page"><div data-layout-guard><h1>Page {number}</h1></div></section>'
        for number in range(1, 16))
    (tmp_path / "slides.html").write_text(
        f'<!doctype html><html><head><title>Long</title></head><body>'
        f'<main class="pages">{pages}</main></body></html>', encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")

    shared = SharedProjectServer(load_config(config_path))
    browser = None
    # The page at the top of the artifact, and how far down it the top falls.
    reading = '''
      const frame = document.querySelector("#artifact-frame");
      const win = frame.contentWindow;
      const pages = Array.from(win.document.querySelectorAll("main.pages > section.page"));
      const index = pages.findIndex((page) => page.getBoundingClientRect().bottom > 0);
      const box = pages[index].getBoundingClientRect();
      return {page: index + 1, down: -box.top / box.height, width: frame.clientWidth};
    '''
    try:
        shared.ensure()
        # Narrower than a page with the comments hidden too, so the page is drawn smaller
        # in both states and each toggle changes its size.
        browser = launch()
        browser.set_window_rect(width=1000, height=800)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        browser.execute_script('''
          const win = document.querySelector("#artifact-frame").contentWindow;
          const page = win.document.querySelectorAll("main.pages > section.page")[11];
          const box = page.getBoundingClientRect();
          win.scrollTo(0, win.scrollY + box.top + box.height * 0.3);
        ''')
        before = wait_until(lambda: browser.execute_script(reading))
        assert before["page"] == 12, before
        # The list marks the page being read once the frame has drawn the scroll, which takes it
        # off the first page.
        current = wait_until(lambda: (lambda page: page if page != "1" else None)(browser.execute_script(
            'return document.querySelector("#pages-list .page-nav-row.active button").dataset.page')))

        browser.find_element("css selector", "#sidebar-toggle-btn").click()
        hidden = wait_until(lambda: (lambda now: now if now["width"] > before["width"] + 100 else None)(
            browser.execute_script(reading)))
        time.sleep(0.5)
        hidden = browser.execute_script(reading)
        assert hidden["page"] == 12, (before, hidden)
        assert abs(hidden["down"] - before["down"]) < 0.05, (before, hidden)

        browser.find_element("css selector", "#sidebar-toggle-btn").click()
        wait_until(lambda: browser.execute_script(reading)["width"] < hidden["width"] - 100)
        time.sleep(0.5)
        shown = browser.execute_script(reading)
        assert shown["page"] == 12, (before, hidden, shown)
        assert abs(shown["down"] - before["down"]) < 0.05, (before, hidden, shown)
        # The page the comments list marks as the one being read is the same one again.
        assert browser.execute_script('return document.querySelector("#pages-list .page-nav-row.active button").dataset.page') == current
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_layout_problem_leads_to_its_element(tmp_path: Path) -> None:
    """A layout error in the Problems tab scrolls to the element behind it. The review page
    no longer measures, so it had no element of its own for an error and went only to the
    page. The server's check names the element by its ref, and the ref leads back to it."""
    (tmp_path / "slides.html").write_text(problem_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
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
            'return document.querySelector("#artifact-status")?.textContent === "layout error"'), timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        browser.execute_script('document.querySelector(\'[data-tab="problems"]\').click()')
        # A message whose ref goes below the page's first level, so the page alone is not it.
        shown = browser.execute_script('''
          const item = Array.from(document.querySelectorAll("#problems-list .problem.clickable"))
            .find((problem) => /\\[p1:\\d+\\.[\\d.]+\\]$/.test(problem.textContent));
          if (!item) return null;
          const ref = item.textContent.match(/\\[p(\\d+):([\\d.]+)\\]$/);
          const doc = document.querySelector("#artifact-frame").contentDocument;
          let element = doc.querySelectorAll("body > main.pages > section.page")[Number(ref[1]) - 1];
          for (const index of ref[2].split(".")) element = element.children[Number(index)];
          item.click();
          return {text: item.textContent, width: element.style.outlineWidth, kind: element.style.outlineStyle};
        ''')
        assert shown is not None
        assert (shown["width"], shown["kind"]) == ("3px", "solid"), shown
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_svg_text_moved_in_a_way_some_browsers_ignore_is_reported(tmp_path: Path) -> None:
    """Text placed with baseline-shift is drawn moved by Chrome, which this check and the PDF
    use, and on the baseline by a browser that ignores it, so a reader can see it where the
    check did not measure it. Placement not every browser honours is reported, and dy, which
    every browser draws alike, is not. Neither is a dominant-baseline on the text element."""
    import urllib.request

    (tmp_path / "slides.html").write_text('''<!doctype html>
<html><head><meta charset="utf-8"><title>Shift</title></head><body><main class="pages">
  <section class="page"><div data-layout-guard>
    <svg id="shifted" viewBox="0 0 400 100" width="400" height="100">
      <text x="10" y="40" font-size="20">t<tspan baseline-shift="sub">0</tspan> and t<tspan style="baseline-shift: sub">1</tspan></text>
      <text x="10" y="80" font-size="20" dominant-baseline="middle">centred</text>
      <text x="200" y="80" font-size="20">a<tspan dy="4">2</tspan><tspan dy="-4"> </tspan></text>
    </svg>
  </div></section>
</main></body></html>''', encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout", timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
            errors = json.loads(response.read())["errors"]
        moved = [error for error in errors if " places " in error]
        assert moved == ["page 1 <svg#shifted> places 2 text runs with baseline-shift, which not every browser "
                         "honours, so a reader may see them where this check and the PDF do not. Move them with "
                         "dy instead, and set a "
                         "subscript or superscript as KaTeX math in a <foreignObject> [p1:0.0]"], errors
    finally:
        shared.stop()


@needs_browser
def test_an_arrowhead_that_leaves_too_little_line_is_reported(tmp_path: Path) -> None:
    """A routed arrow ended with 9 units of line after its last bend under a head about
    11 units long, and the head sat over the corner. A drop from a bus was a straight
    10-unit line under a 7-unit head, so 3 units of line showed and the head seemed to
    touch the bus it left from. A head is reported when the straight stretch it sits on,
    back to the last bend or to where the line begins, leaves less than half the head's
    length, or two stroke widths, of line visible. A long last stretch, a short straight
    arrow whose line still shows, and a small head drawn in user units are not."""
    import urllib.request

    (tmp_path / "slides.html").write_text('''<!doctype html>
<html><head><meta charset="utf-8"><title>Arrows</title></head><body><main class="pages">
  <section class="page"><div data-layout-guard>
    <svg id="flow" viewBox="0 0 300 140" width="300" height="140">
      <defs>
        <marker id="big" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
          <path d="M0,0 L7,3.5 L0,7 z"/></marker>
        <marker id="small" markerWidth="6" markerHeight="6" refX="6" refY="3" orient="auto"
                markerUnits="userSpaceOnUse"><path d="M0,0 L6,3 L0,6 z"/></marker>
        <marker id="seven" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7"
                markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z"/></marker>
      </defs>
      <path id="covered" d="M10,10 L100,10 L100,19" stroke="#333" stroke-width="1.8" fill="none" marker-end="url(#big)"/>
      <path id="clear" d="M10,40 L100,40 L100,80" stroke="#333" stroke-width="1.8" fill="none" marker-end="url(#big)"/>
      <path id="drop" d="M150,10 L150,20" stroke="#333" stroke-width="1.5" fill="none" marker-end="url(#seven)"/>
      <path id="shaft" d="M200,10 L200,31" stroke="#333" stroke-width="2" fill="none" marker-end="url(#big)"/>
      <path id="userspace" d="M150,40 L240,40 L240,50" stroke="#333" stroke-width="1.8" fill="none" marker-end="url(#small)"/>
    </svg>
  </div></section>
</main></body></html>''', encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout", timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
            errors = json.loads(response.read())["errors"]
        covered = [error for error in errors if "arrowhead" in error]
        assert covered == ["page 1 <svg#flow> <path#covered> ends with a 9-unit line after its last bend under "
                           "a 10.8-unit arrowhead, so the head covers the bend. Shorten the head or move the "
                           "bend back [p1:0.0.1]",
                           "page 1 <svg#flow> <path#drop> is a 10-unit straight line under a 7-unit arrowhead, "
                           "so only 3 units of line show behind the head. Shorten the head or lengthen the line "
                           "[p1:0.0.3]"], errors
    finally:
        shared.stop()


@needs_browser
def test_a_box_that_runs_past_the_box_it_is_drawn_in_is_reported(tmp_path: Path) -> None:
    """A step box drawn inside an execution box ended 2 units below it once the outer box
    was shortened, and the check said nothing. That box is reported. Boxes that cross or
    meet an edge on purpose are not: a box near the edge of the front outline in a stack
    of equal offset outlines, which crosses the outlines behind, a tag set half over a
    corner, a header band as wide as its box, the parts of a scaled icon inside a box,
    and two boxes side by side."""
    import urllib.request

    (tmp_path / "slides.html").write_text('''<!doctype html>
<html><head><meta charset="utf-8"><title>Boxes</title></head><body><main class="pages">
  <section class="page"><div data-layout-guard>
    <svg id="boxes" viewBox="0 0 400 280" width="400" height="280">
      <rect id="exec" x="10" y="10" width="180" height="78" fill="#fff" stroke="#000"/>
      <rect id="step" x="18" y="44" width="164" height="46" fill="#fff" stroke="#888"/>
      <rect x="212" y="22" width="120" height="80" fill="#fff" stroke="#000"/>
      <rect x="206" y="16" width="120" height="80" fill="#fff" stroke="#000"/>
      <rect x="200" y="10" width="120" height="80" fill="#fff" stroke="#000"/>
      <rect id="staged" x="204" y="40" width="100" height="30" fill="#eee" stroke="#888"/>
      <rect x="10" y="120" width="180" height="60" fill="#fff" stroke="#000"/>
      <rect id="tag" x="165" y="112" width="40" height="20" fill="#fd0" stroke="#000"/>
      <rect x="210" y="120" width="120" height="60" fill="#fff" stroke="#000"/>
      <rect id="band" x="210" y="120" width="120" height="18" fill="#ccd" stroke="#000"/>
      <rect x="10" y="200" width="180" height="60" fill="#fff" stroke="#000"/>
      <g transform="translate(20,205) scale(0.4)">
        <rect x="0" y="0" width="100" height="100" fill="#ccc"/>
        <rect x="20" y="20" width="60" height="20" fill="#fff"/>
      </g>
      <rect x="210" y="200" width="60" height="60" fill="#fff" stroke="#000"/>
      <rect x="270" y="200" width="60" height="60" fill="#fff" stroke="#000"/>
    </svg>
  </div></section>
</main></body></html>''', encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout", timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
            errors = json.loads(response.read())["errors"]
        past = [error for error in errors if "runs past the box it is drawn in" in error]
        assert past == ["page 1 <svg#boxes> <rect#step> runs past the box it is drawn in (bottom by 2). "
                        "Fit it inside or grow the box [p1:0.0.1]"], errors
    finally:
        shared.stop()


@needs_browser
def test_semicolons_and_stretching_are_reported_and_normal_cases_are_not(tmp_path: Path) -> None:
    """Rules a machine can check are checked rather than left to the guideline: semicolons
    in what the reader sees, empty spacing paragraphs in a script, a picture drawn in
    another shape than its source, and letters stretched unevenly. Each defect is set
    beside a normal case that looks like it and must pass: code and math, a contained
    picture, a stretch that a transform undoes, shapes stretched with their drawing, and
    a rotation. Everything is measured by the server's own check, through layout()."""
    import urllib.request

    picture = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAACgAAAAeCAIAAADRv8uKAAAALklEQVR4nO3NMQEAMAgAoLlKdjKcKa3g5wMFiKx+F/7JKhaLxWKxWCwWi8XilQGZvAF/1NUbBwAAAABJRU5ErkJggg=="
    (tmp_path / "slides.html").write_text(f'''<!doctype html>
<html><head><meta charset="utf-8"><title>Checks</title></head><body><main class="pages">
  <section class="page"><div data-layout-guard>
    <p id="prose">Alpha; beta. Gamma&#59; delta.</p>
    <p><code>x; y</code> and <span class="katex">a; b</span></p>
    <img id="filled" src="{picture}" style="width: 200px; height: 50px">
    <img id="contained" src="{picture}" style="width: 200px; height: 50px; object-fit: contain">
    <div style="transform: scale(2, 1); transform-origin: 0 0; width: 100px"><img id="widened" src="{picture}" style="width: 40px; height: 30px; object-fit: contain"></div>
    <div style="transform: scale(0.5, 1); transform-origin: 0 0"><img id="undone" src="{picture}" style="width: 80px; height: 30px"></div>
    <svg id="squashed" width="200" height="50" viewBox="0 0 100 50" preserveAspectRatio="none"><text x="5" y="30">label</text></svg>
    <svg id="shapes" width="200" height="50" viewBox="0 0 100 50" preserveAspectRatio="none"><rect x="0" y="0" width="100" height="50"/></svg>
    <svg id="turned" width="100" height="50" viewBox="0 0 100 50"><text x="5" y="30" transform="rotate(20 50 25)">turned</text></svg>
    <div id="wide" style="transform: scaleX(1.5); transform-origin: 0 0">stretched words</div>
    <div style="transform: rotate(5deg)">turned words</div>
    <p style="display: none">Hidden; text.</p>
    <svg width="10" height="10"><defs><text>Unused; label</text></defs></svg>
    <img src="{picture}" style="display: none; width: 200px; height: 50px">
    <div style="transform: scaleX(1.5); visibility: hidden">hidden words</div>
  </div></section>
  <div class="script-block" style="display: none"><div class="script-text"><p>[top] Script; with a semicolon.</p><p>&nbsp;</p><p> </p><p><br></p></div></div>
</main></body></html>''', encoding="utf-8")
    stretched = [
        "page 1 <img#filled> is drawn stretched, one axis 3.00 times the other. Keep its source proportions [p1:0.2]",
        "page 1 <img#widened> is drawn stretched, one axis 2.00 times the other. Keep its source proportions [p1:0.4.0]",
        "page 1 <svg#squashed> draws 1 text run stretched, one axis 2.00 times the other. Scale the drawing evenly where it holds text [p1:0.6]",
        "page 1 text in 1 place is drawn stretched by a CSS transform, one axis 1.50 times the other. Scale text evenly [p1:0.9]",
    ]
    neutral_only = [
        'page 1 text uses 2 semicolons, first in "Alpha; beta. Gamma; delta.". Write separate statements instead [p1:0.0]',
        "page 1 script has 3 empty spacing paragraphs. Remove them",
        'page 1 script uses 1 semicolon, first in "[top] Script; with a semicolon.". Write separate statements instead',
    ]
    # The punctuation and spacing rules are the neutral guideline's, and hold only under it.
    # Stretching is a defect of the rendering whatever the guideline. Hidden page content is
    # not counted, and a script is, shown or not.
    for guideline, expected in (("neutral-slides", stretched + neutral_only), (None, stretched)):
        port = available_port()
        config_path = tmp_path / ".html-mcp-web.yaml"
        config_path.write_text(yaml.safe_dump({
            "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
            "watch": ["*.html"],
            "port": port,
            **({"guideline": guideline} if guideline else {}),
        }, sort_keys=False), encoding="utf-8")
        shared = SharedProjectServer(load_config(config_path))
        try:
            shared.ensure()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout", timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
                errors = json.loads(response.read())["errors"]
            checked = [error for error in errors if "semicolon" in error or "stretched" in error or "spacing" in error]
            assert sorted(checked) == sorted(expected), (guideline, errors)
        finally:
            shared.stop()


@needs_browser
def test_layout_reports_the_words_a_guideline_bans(tmp_path: Path, monkeypatch) -> None:
    """The words in a guideline's banned-words.yaml are errors wherever a reader sees them,
    each with its page, the words around it and what to write instead. They are found across
    bold, a set line and a label's lines, in any case, and not in code, math, hidden text or
    an element marked data-allow-banned. A script is read only when the list asks. A list
    saved anew, and the config's switch, count from the next answer on without an edit."""
    import urllib.request

    user = tmp_path / "user"
    monkeypatch.setattr("html_mcp_web.config.USER_CONFIG_DIR", user)
    bakery = user / "guidelines" / "bakery"
    bakery.mkdir(parents=True)
    (bakery / "GUIDELINE.md").write_text("# Bakery\n", encoding="utf-8")
    banned = bakery / "banned-words.yaml"
    words = "words:\n  - pattern: 부풀(린|려)\n    use: 발효\n  - pattern: \\byummy\\b\n"
    banned.write_text(words, encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    (project / "slides.html").write_text('''<!doctype html>
<html><head><meta charset="utf-8"><title>Bread</title></head><body><main class="pages">
  <section class="page"><div>
    <p>한 시간 부<b>풀린</b> 반죽을 다시 부풀린 뒤 굽는다.</p>
    <p><code>yummy</code> and <span class="katex">yummy</span> and yum<code>x</code>my and yummyish</p>
    <p data-allow-banned>"Yummy", said the baker.</p>
    <p style="display: none">yummy</p>
    <svg width="200" height="60"><text x="5" y="20"><tspan x="5">Last column</tspan><tspan x="5" dy="20">Yummy</tspan></text></svg>
  </div></section>
  <div class="script-block" style="display: none"><div class="script-text"><p>A yummy loaf.</p></div></div>
  <section class="page"><p><span class="ln" style="display: block">반죽을 부</span><span class="ln" style="display: block">풀려 둔다.</span></p></section>
</main></body></html>''', encoding="utf-8")
    port = available_port()
    config_path = project / ".html-mcp-web.yaml"

    def configure(**more) -> None:
        config_path.write_text(yaml.safe_dump({
            "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
            "watch": ["*.html"], "port": port, "guideline": "bakery", **more}, sort_keys=False), encoding="utf-8")

    def answer() -> dict:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout",
                                    timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
            return json.loads(response.read())

    def found() -> list[str]:
        return [error for error in answer()["errors"] if "banned-words.yaml" in error]

    on_pages = [
        'page 1 text uses "부풀린" 2 times, first in "한 시간 부풀린 반죽을 다시 부풀린 뒤 굽는다.". '
        'Write "발효" instead (banned-words.yaml of bakery) [p1:0.0]',
        'page 1 text uses "Yummy" in "Last column Yummy". Word it another way (banned-words.yaml of bakery) [p1:0.4.0]',
        'page 2 text uses "부풀려" in "반죽을 부풀려 둔다.". Write "발효" instead (banned-words.yaml of bakery) [p2:0]',
    ]
    configure()
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        first = answer()
        assert [error for error in first["errors"] if "banned-words.yaml" in error] == on_pages
        browser = launch()
        browser.navigate(f"http://127.0.0.1:{port}")
        listed = wait_until(lambda: browser.execute_script('''
          return Array.from(document.querySelectorAll("#problems-list .problem"))
            .filter((problem) => problem.textContent.includes("banned-words.yaml"))
            .map((problem) => problem.querySelector(".problem-kind").textContent)'''), timeout=30)
        assert listed == ["wording"] * 3
        banned.write_text("scripts: true\n" + words, encoding="utf-8")
        assert found() == ['page 1 script uses "yummy" in "A yummy loaf.". '
                           "Word it another way (banned-words.yaml of bakery)", *on_pages]
        banned.write_text("words:\n  - pattern: (loaf\n  - pattern: x*\n", encoding="utf-8")
        unusable = found()
        assert len(unusable) == 2 and unusable[0].startswith(
            'banned-words.yaml of bakery: the pattern "(loaf" is not a regular expression: ')
        assert unusable[1] == 'banned-words.yaml of bakery: the pattern "x*" also matches no text at all'
        banned.write_text(words, encoding="utf-8")
        assert found() == on_pages
        configure(banned_words=False)
        deadline = time.monotonic() + 30
        while found() and time.monotonic() < deadline:
            time.sleep(0.2)
        last = answer()
        assert [error for error in last["errors"] if "banned-words.yaml" in error] == []
        assert last["revision"] == first["revision"]
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_panel_stretched_far_past_its_content_is_reported_under_the_neutral_guideline(tmp_path: Path) -> None:
    """Grid and flex rows stretch their items to the row's height by default, so a boxed
    panel beside a taller one drew its border far past its content and the check passed it.
    Normal cases that look alike must pass: a panel a third empty, a column with no box,
    cells of a table drawn as a grid, a panel with a height of its own, a centered row, and
    a stripe holding nothing."""
    import urllib.request

    (tmp_path / "slides.html").write_text('''<!doctype html>
<html><head><meta charset="utf-8"><title>Panels</title>
<style>.panel { border: 1px solid #888; padding: 10px } .arrow { display: flex; align-items: center; justify-content: center }</style>
</head><body><main class="pages">
  <section class="page"><div data-layout-guard>
    <div style="display: grid; grid-template-columns: 1fr 26px 1.6fr 26px 1fr; align-items: stretch">
      <div id="a" class="panel"><div style="height: 80px"></div></div><div class="arrow">&rarr;</div>
      <div class="panel"><div style="height: 300px"></div></div><div class="arrow">&rarr;</div>
      <div id="c" class="panel"><div style="height: 120px"></div></div>
    </div>
    <div style="display: flex; gap: 20px">
      <div id="flexed" class="panel"><div style="height: 60px"></div></div><div style="height: 200px"></div>
    </div>
  </div></section>
  <section class="page"><div data-layout-guard>
    <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 24px">
      <div class="panel"><div style="height: 200px"></div></div><div class="panel"><div style="height: 300px"></div></div>
    </div>
    <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 36px">
      <div style="display: flex; flex-direction: column; justify-content: space-evenly"><p>short</p></div><div style="height: 300px"></div>
    </div>
  </div></section>
  <section class="page"><div data-layout-guard>
    <div style="display: grid; grid-template-columns: 120px 1fr">
      <div style="background: #eee"><div style="height: 20px"></div></div><div style="background: #f6f6f6"><div style="height: 200px"></div></div>
    </div>
    <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 24px">
      <div class="panel" style="height: 60px"><div style="height: 40px"></div></div><div style="height: 200px"></div>
    </div>
    <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 24px; align-items: center">
      <div class="panel"><div style="height: 40px"></div></div><div style="height: 200px"></div>
    </div>
    <div style="display: flex; gap: 10px"><div style="width: 4px; background: #888"></div><div style="height: 200px"></div></div>
  </div></section>
</main></body></html>''', encoding="utf-8")
    reported = [
        "page 1 <div#a.panel> is stretched from its own 102px to its row's 322px. "
        "Let it keep its own height, centered in the row [p1:0.0.0]",
        "page 1 <div#c.panel> is stretched from its own 142px to its row's 322px. "
        "Let it keep its own height, centered in the row [p1:0.0.4]",
        "page 1 <div#flexed.panel> is stretched from its own 82px to its row's 200px. "
        "Let it keep its own height, centered in the row [p1:0.1.0]",
    ]
    # Panel heights are a rule of the neutral guideline, not a defect of the rendering.
    for guideline, expected in (("neutral-slides", reported), (None, [])):
        port = available_port()
        config_path = tmp_path / ".html-mcp-web.yaml"
        config_path.write_text(yaml.safe_dump({
            "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
            "watch": ["*.html"],
            "port": port,
            **({"guideline": guideline} if guideline else {}),
        }, sort_keys=False), encoding="utf-8")
        shared = SharedProjectServer(load_config(config_path))
        try:
            shared.ensure()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout", timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
                errors = json.loads(response.read())["errors"]
            checked = [error for error in errors if "its own height" in error]
            assert sorted(checked) == sorted(expected), (guideline, errors)
        finally:
            shared.stop()


@needs_browser
def test_a_table_column_saying_the_same_in_every_row_is_reported_under_the_neutral_guideline(tmp_path: Path) -> None:
    """A results table carried a condition column that said the same words in every row, and
    the check passed it. A column covered by one cell spanning every row says the same too.
    Normal cases that look alike must pass: a column of one number, a footer row, a table of
    two rows, and one member of a compared set whose mark varies in the others."""
    import urllib.request

    (tmp_path / "slides.html").write_text('''<!doctype html>
<html><head><meta charset="utf-8"><title>Tables</title></head><body><main class="pages">
  <section class="page"><div data-layout-guard>
    <table id="results">
      <thead><tr><th>Method</th><th>Condition</th><th>Error</th><th>Runtime</th><th>Run 2</th></tr></thead>
      <tbody>
        <tr><td>A</td><td>No correction</td><td>1.2</td><td>1.0</td><td>-</td></tr>
        <tr><td>B</td><td>No correction</td><td>0.8</td><td>1.0</td><td>-</td></tr>
        <tr><td>C</td><td>No correction</td><td>0.5</td><td>1.0</td><td>-</td></tr>
        <tr><td>D</td><td>No correction</td><td>0.3</td><td>1.0</td><td>-</td></tr>
      </tbody>
      <tfoot><tr><td>Mean</td><td>All</td><td>0.7</td><td>1.0</td><td>-</td></tr></tfoot>
    </table>
  </div></section>
  <section class="page"><div data-layout-guard>
    <table id="grouped">
      <tr><th>Group</th><th>Item</th><th>Value</th></tr>
      <tr><td rowspan="3">Baseline</td><td>x</td><td>3</td></tr>
      <tr><td>y</td><td>4</td></tr>
      <tr><td>z</td><td>5</td></tr>
    </table>
    <table id="short">
      <tr><th>Item</th><th>Condition</th></tr>
      <tr><td>x</td><td>Same</td></tr>
      <tr><td>y</td><td>Same</td></tr>
    </table>
    <table id="judges">
      <tr><th>Field</th><th>Judge 1</th><th>Judge 2</th><th>Judge 3</th></tr>
      <tr><td>first</td><td>&#x2717;</td><td>&#x2717;</td><td>&#x2713;</td></tr>
      <tr><td>second</td><td>&#x2717;</td><td>&#x2713;</td><td>&#x2713;</td></tr>
      <tr><td>others</td><td>&#x2713;</td><td>&#x2713;</td><td>&#x2713;</td></tr>
    </table>
  </div></section>
</main></body></html>''', encoding="utf-8")
    reported = [
        'page 1 <table#results> column "Condition" holds "No correction" in all 4 rows. State it once in '
        "the line above the table and drop the column [p1:0.0.1.0.1]",
        'page 2 <table#grouped> column "Group" holds "Baseline" in all 3 rows. State it once in '
        "the line above the table and drop the column [p2:0.0.0.1.0]",
    ]
    # Repetition down a column is a rule of the neutral guideline, not a defect of the rendering.
    for guideline, expected in (("neutral-slides", reported), (None, [])):
        port = available_port()
        config_path = tmp_path / ".html-mcp-web.yaml"
        config_path.write_text(yaml.safe_dump({
            "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
            "watch": ["*.html"],
            "port": port,
            **({"guideline": guideline} if guideline else {}),
        }, sort_keys=False), encoding="utf-8")
        shared = SharedProjectServer(load_config(config_path))
        try:
            shared.ensure()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout", timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
                errors = json.loads(response.read())["errors"]
            checked = [error for error in errors if "drop the column" in error]
            assert sorted(checked) == sorted(expected), (guideline, errors)
        finally:
            shared.stop()


@needs_browser
def test_a_callout_holds_its_number_in_the_middle_of_its_ring_in_text_and_in_a_figure(tmp_path: Path) -> None:
    """A number in a ring ties a bullet to a place in a figure. Set by a line height, its
    digits sat low in a Korean face, whose ascent stands above its letters. span.callout holds
    them in the middle of the ring by their own height and raises the ring to the middle of the
    capitals around it, and text.callout in a figure is set in a ring of the same proportions
    and colour. The layout check takes the digits' ink against the ring and reports a callout
    whose spacing was restyled."""
    import urllib.request
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Callouts</title>\n'
        '<body data-author="A" data-meta="B" data-lang="ko">\n<section data-title="표시">'
        '<svg viewBox="0 0 160 100" width="160"><rect x="10" y="20" width="130" height="70" fill="none" stroke="#888"/>'
        '<text class="callout" x="140" y="20">1</text></svg>'
        '<ul><li id="item"><span class="callout">1</span> 재료를 씻습니다</li>'
        '<li><span class="callout">12</span> 물을 끓입니다</li></ul></section>\n'
        '<section data-title="고친 링"><p><span class="callout" style="text-box: none">2</span> 줄 높이로 세운 숫자</p></section>\n'
        '</body>\n', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    built = html.read_text(encoding="utf-8")
    assert '<g class="callout"><circle cx="140" cy="20" r="11.9" stroke-width="1.26"></circle>' in built, built

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        # The ring's bold face is fetched when it is first drawn or asked for, and a canvas asked
        # before it arrives measures a fallback face's letters.
        browser.execute_script("""window.ringFaces = false;
          const style = getComputedStyle(document.querySelector("span.callout span"));
          document.fonts.load(`${style.fontWeight} ${style.fontSize} ${style.fontFamily}`, "0123456789")
            .then(() => { window.ringFaces = true; });""")
        wait_until(lambda: browser.execute_script("return window.ringFaces"))
        seen = browser.execute_script("""
          const ruler = document.createElement("canvas").getContext("2d");
          const ink = (element, text) => {
            const style = getComputedStyle(element);
            ruler.font = `${style.fontStyle} ${style.fontWeight} ${parseFloat(style.fontSize) * 100}px ${style.fontFamily}`;
            return ruler.measureText(text);
          };
          const rings = [...document.querySelectorAll("li span.callout")].map((ring) => {
            // A Korean document sets the digits in a span of their language.
            const digits = document.createTreeWalker(ring, 4).nextNode(), box = ring.getBoundingClientRect();
            const probe = document.createElement("span");
            probe.style.cssText = "display: inline-block; width: 0; height: 0";
            digits.before(probe);
            const baseline = probe.getBoundingClientRect().bottom;
            probe.remove();
            const m = ink(digits.parentElement, digits.nodeValue);
            const middle = baseline + (m.actualBoundingBoxDescent - m.actualBoundingBoxAscent) / 200;
            return {off: middle - (box.top + box.bottom) / 2, width: box.width, height: box.height,
                    colour: getComputedStyle(ring).borderTopColor, digits: getComputedStyle(ring).color};
          });
          const item = document.getElementById("item");
          const words = document.createRange();
          words.setStart(item.lastChild, 1); words.setEnd(item.lastChild, 3);
          const capitals = ink(item, "H");
          const line = words.getClientRects()[0];
          const probe = document.createElement("span");
          probe.style.cssText = "display: inline-block; width: 0; height: 0";
          item.lastChild.before(probe);
          const baseline = probe.getBoundingClientRect().bottom;
          probe.remove();
          const ring = item.querySelector(".callout").getBoundingClientRect();
          const circle = document.querySelector("g.callout circle");
          return {rings, raise: (ring.top + ring.bottom) / 2 - (baseline - capitals.actualBoundingBoxAscent / 200),
                  accent: getComputedStyle(document.body).getPropertyValue("--accent").trim(),
                  stroke: getComputedStyle(circle).stroke, figureDigits: getComputedStyle(circle.nextElementSibling).fill};
        """)
    finally:
        if browser is not None:
            browser.quit()
    for ring in seen["rings"]:
        assert abs(ring["off"]) <= 0.5, seen
        assert abs(ring["width"] - ring["height"]) < 0.01 and ring["colour"] == ring["digits"] == seen["stroke"] == seen["figureDigits"], seen
    # The ring's middle stands at the middle of the capitals beside it.
    assert abs(seen["raise"]) <= 0.75, seen

    # A report's line is shorter than the ring, and a line holding one keeps the others' pitch.
    from html_mcp_web.report import build as build_report
    words = "재료를 씻어 물에 넣고 Pot 뚜껑을 덮은 뒤 약한 불로 끓입니다. " * 5
    report_content = tmp_path / "report.content.html"
    report_content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Callouts</title>\n<body data-author="A" data-meta="B" data-lang="ko">\n'
        f'<section data-title="Method"><p id="ringed">{words}<span class="callout">1</span> {words}</p></section>\n'
        '</body>\n', encoding="utf-8")
    report = tmp_path / "report.html"
    build_report(report_content, report, Path(__file__).resolve().parents[1] / "templates" / "neutral-report")
    browser = None
    try:
        browser = launch()
        browser.navigate(report.as_uri())
        wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded' && !!document.getElementById('ringed')"))
        # The same paragraph with the ring flattened to nothing, at its width, wraps the same.
        heights = browser.execute_script("""
          const paragraph = document.getElementById("ringed");
          const drawn = paragraph.getBoundingClientRect().height;
          paragraph.querySelector(".callout").style.cssText = "height: 0; padding: 0; border-width: 0; overflow: hidden";
          return [drawn, paragraph.getBoundingClientRect().height];""")
    finally:
        if browser is not None:
            browser.quit()
    assert abs(heights[0] - heights[1]) < 0.5, heights

    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({"artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
                                           "watch": ["*.html"], "port": port}, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout",
                                    timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
            errors = json.loads(response.read())["errors"]
    finally:
        shared.stop()
    # The figure's ring sits on its box's corner to point at it, and is not a label run past it.
    assert errors == [error for error in errors if error.startswith('page 3 callout "2" stands off the middle of its ring by ')] \
        and len(errors) == 1, errors


@needs_browser
def test_a_list_item_numbered_by_a_callout_hangs_its_lines_after_the_ring(tmp_path: Path) -> None:
    """A list of items each opening with a callout is numbered by the rings: the items draw no
    dot, the rings stand where the text around the list starts, and a wrapped line or one after
    a br starts under the words after the ring, not under the ring. It holds in a deck and in a
    report and a document, which set each line in a span of its own, and there a line a br
    ends is not spread to the column's width."""
    from html_mcp_web.document.build import build as build_document
    from html_mcp_web.report import build as build_report
    from html_mcp_web.slides import build as build_deck

    words = "재료를 씻어 물에 넣고 냄비 뚜껑을 덮은 뒤 약한 불로 오래 끓이면 국물이 맑게 우러납니다. " * 4
    items = (f'<p>앞 문단입니다.</p><ul><li id="long"><span class="callout">1</span> {words}</li>'
             '<li id="broken"><span class="callout">2</span> 첫 줄<br>→ 둘째 줄</li></ul>')
    root = Path(__file__).resolve().parents[1] / "templates"
    built = {}
    for kind, build, body, skin in (
            ("deck", build_deck, f'<section data-title="목록">{items}</section>', "neutral-slides"),
            ("report", build_report, f'<section data-title="목록">{items}</section>', "neutral-report"),
            ("document", build_document, items, "neutral-document")):
        content = tmp_path / f"{kind}.content.html"
        head = '<body data-lang="ko">' if kind == "document" else '<body data-author="A" data-meta="B" data-lang="ko">'
        content.write_text(f'<!doctype html>\n<meta charset="utf-8">\n<title>목록</title>\n{head}\n{body}\n</body>\n', encoding="utf-8")
        built[kind] = tmp_path / f"{kind}.html"
        build(content, built[kind], root / skin)
    assert '<li id="long" data-callout><span class="callout"><span lang="en">1</span></span>재료를' in (tmp_path / "deck.html").read_text(encoding="utf-8")

    browser = None
    try:
        browser = launch()
        for kind, html in built.items():
            browser.navigate(html.as_uri())
            wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded' && !!document.getElementById('broken')"))
            seen = browser.execute_script("""
              const starts = (li) => {
                // The letters' boxes: a report sets each line in a block as wide as the column.
                const boxes = [];
                const walker = document.createTreeWalker(li, 4);
                while (walker.nextNode()) {
                  const range = document.createRange(); range.selectNodeContents(walker.currentNode);
                  boxes.push(...range.getClientRects());
                }
                const lines = [];
                for (const box of boxes) {
                  if (box.width < 1) continue;
                  const line = lines.find((other) => Math.abs(other.top - box.top) < 4);
                  if (line) { line.left = Math.min(line.left, box.left); line.right = Math.max(line.right, box.right); }
                  else lines.push({top: box.top, left: box.left, right: box.right});
                }
                return lines.sort((a, b) => a.top - b.top);
              };
              const words = (li) => {
                const ring = li.querySelector('.callout');
                const walker = document.createTreeWalker(li, 4);
                while (walker.nextNode()) if (!ring.contains(walker.currentNode) && walker.currentNode.data.trim()) break;
                const range = document.createRange(); range.setStart(walker.currentNode, 0); range.setEnd(walker.currentNode, 1);
                return range.getBoundingClientRect().left;
              };
              const long = document.getElementById('long'), broken = document.getElementById('broken');
              return {before: long.parentElement.getBoundingClientRect().left, pad: getComputedStyle(long.parentElement).paddingLeft,
                      ring: long.querySelector('.callout').getBoundingClientRect().left, marker: getComputedStyle(long).listStyleType,
                      words: words(long), long: starts(long).map((line) => line.left),
                      broken: starts(broken).map((line) => [line.left, line.right]), column: long.getBoundingClientRect().right};
            """)
            assert seen["marker"] == "none", (kind, seen)
            assert seen["pad"] == "0px" and abs(seen["ring"] - seen["before"]) < 0.5, (kind, seen)
            assert len(seen["long"]) >= 2 and all(abs(left - seen["words"]) < 0.5 for left in seen["long"][1:]), (kind, seen)
            assert abs(seen["broken"][1][0] - seen["words"]) < 0.5, (kind, seen)
            # The line before the br ends where its words do, well short of the column.
            assert seen["broken"][0][1] < seen["column"] - 100, (kind, seen)
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_deck_list_hangs_lines_after_a_label_or_an_arrow_and_spaces_its_items(tmp_path: Path) -> None:
    """In a deck, an item opening with a label sets its later lines, wrapped or after a br,
    under the words after the label, and a line opening with an arrow its wrapped lines under
    the words after the arrow. The marker stands beside the item's first line, and items
    stand further apart than the lines of one item."""
    from html_mcp_web.slides import build

    words = "반죽을 냉장고에서 하룻밤 천천히 발효시키고 아침에 한 번 접어 공기를 빼고 다시 둥글게 모양을 잡습니다 " * 2
    content = tmp_path / "content.html"
    content.write_text('<!doctype html>\n<meta charset="utf-8">\n<title>빵</title>\n<body data-author="A" data-meta="B" data-lang="ko">\n'
                       f'<section data-title="반죽"><ul><li id="label">발효: {words}<br>둘째 줄</li>'
                       f'<li id="arrow">굽기<br>&rarr; {words}</li></ul></section>\n</body>\n', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded' && !!document.getElementById('arrow')"))
        seen = browser.execute_script("""
          const lines = (element) => {
            const found = [];
            const walker = document.createTreeWalker(element, 4);
            while (walker.nextNode()) {
              const range = document.createRange(); range.selectNodeContents(walker.currentNode);
              for (const box of range.getClientRects()) {
                if (box.width < 1) continue;
                const line = found.find((other) => Math.abs(other.top - box.top) < 4);
                if (line) line.left = Math.min(line.left, box.left);
                else found.push({top: box.top, left: box.left, bottom: box.bottom});
              }
            }
            return found.sort((a, b) => a.top - b.top);
          };
          const label = document.getElementById('label'), arrow = document.getElementById('arrow');
          const text = (li) => [...li.querySelectorAll('.hang-text')].pop().getBoundingClientRect().left;
          return {label: lines(label), labelText: text(label), arrow: lines(arrow), arrowText: text(arrow),
                  start: label.getBoundingClientRect().left, marker: getComputedStyle(label).listStyleType};
        """)
        assert seen["marker"] != "none", seen
        assert len(seen["label"]) >= 3 and abs(seen["label"][0]["left"] - seen["start"]) < 0.5, seen
        assert seen["labelText"] > seen["start"] + 20, seen
        assert all(abs(line["left"] - seen["labelText"]) < 0.5 for line in seen["label"][1:]), seen
        assert len(seen["arrow"]) >= 3 and abs(seen["arrow"][1]["left"] - seen["start"]) < 0.5, seen
        assert all(abs(line["left"] - seen["arrowText"]) < 0.5 for line in seen["arrow"][2:]), seen
        pitch = seen["label"][1]["top"] - seen["label"][0]["top"]
        assert seen["arrow"][0]["top"] - seen["label"][-1]["top"] > pitch + 4, seen
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_the_labels_of_a_deck_list_take_one_room_unless_they_differ_too_much(tmp_path: Path) -> None:
    """The words after the labels of one list start at one place, so the lines after them do
    not step right with each longer label. When the widest label is more than four em wider
    than the narrowest, each keeps its own room and an item's arrow line starts one em in from
    its first letter, so no gap opens after the short labels."""
    from html_mcp_web.slides import build

    def items(labels: list[str]) -> str:
        return "".join(f"<li>{label}: 반죽을 접습니다<br>&rarr; 공기가 빠집니다</li>" for label in labels)

    content = tmp_path / "content.html"
    content.write_text('<!doctype html>\n<meta charset="utf-8">\n<title>빵</title>\n<body data-author="A" data-meta="B" data-lang="ko">\n'
                       f'<section data-title="반죽"><ul id="near">{items(["틀", "반죽", "2차 발효"])}</ul>'
                       f'<ul id="far">{items(["틀", "냉장고에서 하룻밤 저온 발효"])}</ul></section>\n</body>\n', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded' && !!document.getElementById('far')"))
        seen = browser.execute_script("""
          const em = parseFloat(getComputedStyle(document.getElementById('near')).fontSize);
          const of = (id) => [...document.getElementById(id).children].map((li) => ({
            start: li.getBoundingClientRect().left,
            text: li.querySelector('.hang-text').getBoundingClientRect().left,
            arrow: li.querySelector('.hang-text > .hang').getBoundingClientRect().left,
            label: li.querySelector('.hang-label').getBoundingClientRect().width}));
          return {em, near: of('near'), far: of('far')};
        """)
        near, far, em = seen["near"], seen["far"], seen["em"]
        assert max(item["text"] for item in near) - min(item["text"] for item in near) < 0.5, seen
        assert max(item["arrow"] for item in near) - min(item["arrow"] for item in near) < 0.5, seen
        assert near[0]["text"] > near[0]["start"] + 3 * em, seen
        assert far[1]["label"] > far[0]["label"] + 4 * em, seen
        assert far[0]["text"] < far[1]["text"] - 4 * em, seen
        assert all(abs(item["arrow"] - item["start"] - em) < 0.5 for item in far), seen
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_figure_narrower_than_its_column_stands_in_its_middle(tmp_path: Path) -> None:
    """A tall page in the wider column of two sat against the column's left edge, with a third
    of the column empty beside it, and the layout check passed it. A figure set directly in
    the body or in a column of two, alone or in the column's div, stands in the middle of
    it, an image in the div no longer stretched past the page. One set against a side by
    its own wrapper is reported, unless something else is drawn in the space beside it."""
    import urllib.request
    from PIL import Image
    from html_mcp_web.slides import build

    Image.new("RGB", (363, 484), (200, 210, 230)).save(tmp_path / "page.png")
    drawing = '<svg viewBox="0 0 200 120" width="200"><rect x="5" y="5" width="190" height="110" fill="none" stroke="#888"/></svg>'
    named = drawing.replace("<svg", '<svg id="drawing"')
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Figures</title>\n<body data-author="A" data-meta="B">\n'
        '<section data-title="Alone"><div class="two"><img id="alone" src="page.png" alt="A page"><ul><li>One</li></ul></div></section>\n'
        '<section data-title="In a div"><div class="two"><div><img id="wrapped" src="page.png" alt="A page"></div>'
        f'<div><ul><li>One</li></ul></div></div></section>\n'
        f'<section data-title="Drawing"><div class="two">{named}<ul><li>One</li></ul></div></section>\n'
        '<section data-title="Own wrapper"><div class="two"><div><div><img id="left" src="page.png" alt="A page"></div></div>'
        '<div><ul><li>One</li></ul></div></div></section>\n'
        f'<section data-title="Side by side"><div class="two"><div><div style="display: flex; gap: 20px">{drawing}{drawing}</div></div>'
        '<div><ul><li>One</li></ul></div></div></section>\n'
        '</body>\n', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return [...document.images].every((image) => image.complete)"))
        sides = browser.execute_script("""
          return ["alone", "wrapped", "drawing"].map((id) => {
            const figure = document.getElementById(id), grid = figure.closest(".two"), box = figure.getBoundingClientRect();
            const track = parseFloat(getComputedStyle(grid).gridTemplateColumns.split(" ")[0]);
            const left = grid.getBoundingClientRect().left;
            return [box.left - left, left + track - box.right, box.height];
          });""")
    finally:
        if browser is not None:
            browser.quit()
    for before, after, height in sides:
        assert abs(before - after) < 1 and before > 100, sides
    assert sides[1][2] == 484, sides

    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({"artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
                                           "watch": ["*.html"], "port": port}, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout",
                                    timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
            errors = json.loads(response.read())["errors"]
    finally:
        shared.stop()
    columns = [error for error in errors if "of its column" in error]
    assert len(columns) == 1 and columns[0].startswith(
        "page 5 <img#left> stands against the left of its column with 257px empty on its right."), errors


@needs_browser
def test_a_bullet_citing_a_visual_from_another_column_is_reported_under_the_neutral_guideline(tmp_path: Path) -> None:
    """Bullets that read a table's numbers were placed under an equation in the next column,
    and the check passed them. Normal cases that look alike must pass: the table's own list
    directly below it, a bullet sharing one two-digit count with it, a figure's list directly
    below the figure, a bullet sharing only round axis marks with a sketch, and a bullet
    comparing two visuals side by side from a list below both."""
    import urllib.request

    (tmp_path / "slides.html").write_text('''<!doctype html>
<html><head><meta charset="utf-8"><title>Columns</title>
<style>.two { display: grid; grid-template-columns: 1fr 1fr; gap: 24px }</style></head><body><main class="pages">
  <section class="page"><div data-layout-guard>
    <div class="two">
      <div>
        <p>Cost = power + delay</p>
        <ul id="beside"><li>Small design 27 ps, large design 2,773 ps</li><li>Runs on 16 threads</li></ul>
      </div>
      <div>
        <table id="costs"><tr><th>Design</th><th>TNS</th></tr><tr><td>small</td><td>27</td></tr>
          <tr><td>large</td><td>2,773</td></tr><tr><td>threads</td><td>16</td></tr></table>
        <ul id="own"><li>Large design 2,773 ps against 27 ps</li></ul>
      </div>
    </div>
  </div></section>
  <section class="page"><div data-layout-guard>
    <svg id="plot" width="300" height="100" viewBox="0 0 300 100"><text x="10" y="50">0.875</text><text x="100" y="50">1.204</text></svg>
    <ul id="read"><li>Rises from 0.875 to 1.204</li></ul>
    <div class="two">
      <svg id="sketch" width="200" height="60" viewBox="0 0 200 60"><text x="5" y="20">10%</text><text x="5" y="40">50%</text><text x="5" y="58">90%</text></svg>
      <p>Thresholds are set at 10%, 50% and 90%.</p>
    </div>
    <ul><li>The 10% and 90% marks bound the slope</li></ul>
    <div class="two">
      <table id="left"><tr><td>run a</td><td>3.25</td></tr></table>
      <table id="right"><tr><td>run b</td><td>4.75</td></tr></table>
    </div>
    <ul><li>Run b takes 4.75 s against 3.25 s for run a</li></ul>
  </div></section>
</main></body></html>''', encoding="utf-8")
    reported = [
        'page 1 li "Small design 27 ps, large desi…" cites values of <table#costs> but is not in the list '
        "directly below it. Put the bullet in a list directly below that visual, in the same column (neutral-slides 6.7, neutral-report 5.8) [p1:0.0.0.1.0]",
    ]
    # Where an interpretation goes is a rule of the neutral guideline, not a defect of the rendering.
    for guideline, expected in (("neutral-slides", reported), (None, [])):
        port = available_port()
        config_path = tmp_path / ".html-mcp-web.yaml"
        config_path.write_text(yaml.safe_dump({
            "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
            "watch": ["*.html"],
            "port": port,
            **({"guideline": guideline} if guideline else {}),
        }, sort_keys=False), encoding="utf-8")
        shared = SharedProjectServer(load_config(config_path))
        try:
            shared.ensure()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/layout", timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
                errors = json.loads(response.read())["errors"]
            checked = [error for error in errors if "cites values of" in error]
            assert sorted(checked) == sorted(expected), (guideline, errors)
        finally:
            shared.stop()


@needs_browser
def test_a_pdf_export_drives_a_browser_of_its_own() -> None:
    """Two projects printing at once each have a server of their own, and nothing but the
    port keeps their exports apart: an export that drove whatever browser held a known port
    would fail, or save a page of the other project's deck. Each export's browser listens on
    a port of its own choosing, and something on DevTools' usual port does not reach it."""
    import socket
    import threading

    import pymupdf

    from html_mcp_web.pdf_export import print_artifact_pdf

    holder = socket.socket()
    try:
        holder.bind(("127.0.0.1", 9222))
    except OSError:
        pytest.skip("port 9222 is already in use")
    holder.listen()

    # Something else on the usual port, as another export's browser would be: it takes the
    # connection and says nothing.
    def answer_nothing() -> None:
        while True:
            try:
                connection, _ = holder.accept()
            except OSError:
                return
            connection.close()

    threading.Thread(target=answer_nothing, daemon=True).start()
    try:
        pdf = print_artifact_pdf("data:text/html,<p>the page this export was asked for</p>", "slides")
    finally:
        holder.close()
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert "the page this export was asked for" in doc[0].get_text()


@needs_browser
def test_space_is_measured_with_no_review_ui_open(tmp_path: Path) -> None:
    """A headless session has nobody's browser on the page, and every measurement 409'd
    until someone opened the UI. The server runs the check itself: the same page scripts,
    in a browser of its own."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}"
        state = get_json(f"{base}/state")["artifacts"]["slides"]
        assert state["layout_check"]["checked_revision"] is None   # nobody has looked yet
        with urllib.request.urlopen(f"{base}/artifacts/slides/space?page=1&clearance=0",
                                    timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as reply:
            measured = json.loads(reply.read().decode("utf-8"))
        assert measured["revision"] == state["revision"]
        assert measured["children"]                    # the page's blocks were measured
        checked = get_json(f"{base}/state")["artifacts"]["slides"]["layout_check"]
        assert checked["checked_revision"] == state["revision"]   # the check really ran
        assert checked["errors"] == []                            # and this deck is clean
    finally:
        shared.stop()


@needs_browser
def test_a_built_deck_keeps_its_page_size_when_opened_as_a_file(tmp_path: Path) -> None:
    """Nothing in the file stated the page size: the viewer imposed it. Opened on its own
    a page was a plain block, taking the window's width while its height stayed with its
    content, so the slide came out stretched sideways. The deck now carries its size, and
    a window too narrow for it shrinks the page whole rather than squashing it."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html><meta charset="utf-8"><title>Deck</title>'
        '<body data-author="A" data-meta="B">'
        '<section data-title="One"><p>Only page.</p></section></body>', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script(
            "return !!document.querySelector('section.page')"))
        measure = """
const box = document.querySelector('section.page').getBoundingClientRect();
return [Math.round(box.width), Math.round(box.height)];
"""
        assert browser.execute_script(measure) == [1280, 720]

        # Narrower than the page: the whole slide shrinks, keeping its shape.
        browser.set_window_rect(width=900, height=900)
        narrow = wait_until(lambda: (
            browser.execute_script(measure)
            if browser.execute_script(measure)[0] < 1280 else None))
        assert narrow[0] <= 900
        assert abs(narrow[0] / narrow[1] - 1280 / 720) < 0.01
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_body_image_keeps_its_proportions(tmp_path: Path) -> None:
    """The body is a column flex box, and its default stretch handed an image with no
    stated width the whole column while max-height cut only the height: a 4:3 figure came
    out at 4:1. An image wider than the column is held inside it instead."""
    from PIL import Image

    from html_mcp_web.slides import build

    (tmp_path / "fig").mkdir()
    Image.new("RGB", (400, 300), "#3366aa").save(tmp_path / "fig" / "small.png")
    Image.new("RGB", (2400, 600), "#aa3333").save(tmp_path / "fig" / "huge.png")
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html><meta charset="utf-8"><title>Deck</title>'
        '<body data-author="A" data-meta="B">'
        '<section data-title="Figures"><p class="lead">Two figures.</p>'
        '<img id="small" src="fig/small.png" style="max-height:300px">'
        '<img id="huge" src="fig/huge.png" style="max-height:300px"></section></body>',
        encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.set_window_rect(width=1500, height=1000)
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script(
            "const i = document.querySelector('#small'); return i !== null && i.complete"))
        measured = browser.execute_script("""
const read = (id) => {
  const image = document.querySelector(id);
  const box = image.getBoundingClientRect();
  return {drawn: [Math.round(box.width), Math.round(box.height)],
          source: image.naturalWidth / image.naturalHeight,
          shown: box.width / box.height,
          column: Math.round(image.parentElement.getBoundingClientRect().width)};
};
return {small: read('#small'), huge: read('#huge')};
""")
        for name in ("small", "huge"):
            one = measured[name]
            assert abs(one["shown"] - one["source"]) < 0.02, name   # proportions survive
            assert one["drawn"][0] <= one["column"], name           # and stay in the column
        assert measured["small"]["drawn"] == [400, 300]             # small enough to sit as it is
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_selection_inside_an_svg_is_marked_where_its_letters_are(tmp_path: Path) -> None:
    """A Range inside an svg does not report the characters it holds: nine letters of a
    label gave the whole element's box, and a selection starting mid-label gave an empty
    rect. The highlight then covered the whole label and the comment button sat away from
    what was grabbed, which is what a finger on a pad hits every time."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1400, height=1000)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        wait_until(lambda: browser.execute_script(
            'const d = document.querySelector("#artifact-frame").contentDocument;'
            'return d !== null && d.querySelector("#svg-words") !== null'))

        # Grab five letters from the middle of the label, the way a long press does.
        measured = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const label = doc.querySelector("#svg-words");
          const selection = view.getSelection();
          selection.removeAllRanges();
          const range = doc.createRange();
          range.setStart(label.firstChild, 5);
          range.setEnd(label.firstChild, 10);
          selection.addRange(range);
          doc.dispatchEvent(new view.MouseEvent("mouseup", {bubbles: true}));
          const ctm = label.getScreenCTM();
          const first = label.getExtentOfChar(5);
          const last = label.getExtentOfChar(9);
          const at = (x, y) => [ctm.a * x + ctm.c * y + ctm.e, ctm.b * x + ctm.d * y + ctm.f];
          const topLeft = at(first.x, first.y);
          const bottomRight = at(last.x + last.width, last.y + last.height);
          const whole = label.getBoundingClientRect();
          return {letters: [topLeft[0], topLeft[1], bottomRight[0] - topLeft[0], bottomRight[1] - topLeft[1]],
                  whole: [whole.left, whole.top, whole.width, whole.height],
                  frame: (() => { const r = frame.getBoundingClientRect(); return [r.left, r.top]; })()};
        ''')
        letters = measured["letters"]
        assert letters[2] < measured["whole"][2] / 2   # the grab is a fraction of the label

        # The highlight covers those letters, not the label.
        wait_until(lambda: browser.execute_script(
            'const d = document.querySelector("#artifact-frame").contentDocument;'
            'return d.querySelectorAll(".html-mcp-highlight").length === 0'))
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        browser.execute_script('document.querySelector("#selection-comment-btn").click()')
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#compose-dialog").open === true'))
        browser.find_element("css selector", "#compose-text").send_keys("Inside the svg")
        browser.execute_script('document.querySelector("#compose-submit").click()')
        wait_until(lambda: browser.execute_script(
            'const d = document.querySelector("#artifact-frame").contentDocument;'
            'return d.querySelectorAll(".html-mcp-highlight").length > 0'))
        mark = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const box = frame.contentDocument.querySelector(".html-mcp-highlight").getBoundingClientRect();
          const r = frame.getBoundingClientRect();
          return [box.left - r.left, box.top - r.top, box.width, box.height];
        ''')
        letters_in_frame = [letters[0] - measured["frame"][0], letters[1] - measured["frame"][1],
                            letters[2], letters[3]]
        for drawn, truth in zip(mark, letters_in_frame):
            assert abs(drawn - truth) <= 3, (mark, letters_in_frame)

        # A long press hands over element containers, and dragging a handle crosses tspans:
        # neither is one text node, and both used to fall back to the misplaced native box.
        # The button then lines up with the selection's left edge, under its lower line.
        spanned = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const first = doc.querySelector("#svg-l1"), second = doc.querySelector("#svg-l2");
          // In the pane's middle, wherever the faces this host has leave the drawing, and
          // back where it was once these lines are measured.
          const scrolled = [doc.scrollingElement.scrollTop, document.querySelector("#artifact-pane").scrollTop];
          doc.querySelector("#svg-lines").scrollIntoView({block: "center"});
          const selection = view.getSelection();
          selection.removeAllRanges();
          const range = doc.createRange();
          range.setStart(first.firstChild, 6);
          range.setEnd(second.firstChild, 6);
          selection.addRange(range);
          doc.dispatchEvent(new view.MouseEvent("mouseup", {bubbles: true}));
          const owner = doc.querySelector("#svg-lines");
          const ctm = owner.getScreenCTM();
          const at = (x, y) => [ctm.a * x + ctm.c * y + ctm.e, ctm.b * x + ctm.d * y + ctm.f];
          const spot = (index) => owner.getExtentOfChar(index);
          const secondStart = "first svg line".length;
          const upper = spot(6);                                  // where the grab begins
          const lower = spot(secondStart);                        // "second svg line"[0]
          const lastIncluded = spot(secondStart + 5);
          const width = (fromIndex, toIndex) => {
            const a = spot(fromIndex), b = spot(toIndex - 1);
            return at(b.x + b.width, b.y)[0] - at(a.x, a.y)[0];
          };
          return {frame: (() => { const r = frame.getBoundingClientRect(); return [r.left, r.top]; })(),
                  leftEdge: at(lower.x, lower.y)[0],
                  top: at(upper.x, upper.y)[1],
                  bottom: at(lastIncluded.x, lastIncluded.y + lastIncluded.height)[1],
                  upperWidth: width(6, secondStart),
                  lowerWidth: width(secondStart, secondStart + 6), scrolled};
        ''')
        # The button from the selection before is still up, so the wait is for this one's place.
        def placed_now():
            box = browser.execute_script(
                'const b = document.querySelector("#selection-menu").getBoundingClientRect();'
                'return [b.left, b.top];')
            return box if abs(box[0] - (spanned["frame"][0] + spanned["leftEdge"])) <= 3 else None
        placed = wait_until(placed_now)
        # Left-aligned with the letters the grab covers, which for this shape the native
        # rects cannot say: they name nodes, not characters.
        assert abs(placed[0] - (spanned["frame"][0] + spanned["leftEdge"])) <= 3, (placed, spanned)
        # At the selection: under it, or above it when the pane's bottom is too near,
        # which near the foot of a page it is.
        assert spanned["frame"][1] + spanned["top"] - 45 <= placed[1] \
            <= spanned["frame"][1] + spanned["bottom"] + 12, (placed, spanned)

        # The highlight is one band per line, each as wide as the letters it covers: the
        # native rects for this shape name whole nodes, and their widths gave the label
        # away as the fallback.
        browser.execute_script('document.querySelector("#selection-comment-btn").click()')
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#compose-dialog").open === true'))
        browser.find_element("css selector", "#compose-text").send_keys("Across the lines")
        browser.execute_script('document.querySelector("#compose-submit").click()')
        wait_until(lambda: browser.execute_script(
            'const d = document.querySelector("#artifact-frame").contentDocument;'
            'return d.querySelectorAll(\'.html-mcp-highlight[data-comment-id]\').length >= 3'))
        bands = browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const marks = Array.from(doc.querySelectorAll(".html-mcp-highlight"))
            .map((mark) => mark.getBoundingClientRect())
            .filter((box) => box.top > arguments[0]);
          return marks.sort((a, b) => a.top - b.top).map((box) => box.width);
        ''', script_args=[spanned["top"] - 10])
        assert len(bands) == 2, bands
        assert abs(bands[0] - spanned["upperWidth"]) <= 3, (bands, spanned)
        assert abs(bands[1] - spanned["lowerWidth"]) <= 3, (bands, spanned)
        browser.execute_script('''
          const [inside, pane] = arguments[0];
          document.querySelector("#artifact-frame").contentDocument.scrollingElement.scrollTop = inside;
          document.querySelector("#artifact-pane").scrollTop = pane;
        ''', script_args=[spanned["scrolled"]])

        # Chromium hands a character's extent back divided by the scale the page is drawn
        # at, while the screen matrix carries that scale; a label on a page drawn at 0.76 was
        # boxed 155px to the right and 67px down. Played here by dividing the extents the
        # same way, in the page's own realm, where the viewer reads them.
        browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const script = doc.createElement("script");
          script.textContent = `
            const real = SVGTextContentElement.prototype.getExtentOfChar;
            SVGTextContentElement.prototype.getExtentOfChar = function (index) {
              const box = real.call(this, index);
              const skewed = this.ownerSVGElement.createSVGRect();
              skewed.x = box.x / 0.7; skewed.y = box.y / 0.7;
              skewed.width = box.width / 0.7; skewed.height = box.height / 0.7;
              return skewed;
            };
          `;
          doc.body.appendChild(script);
          script.remove();
          document.querySelector("#artifact-frame").contentWindow.dispatchEvent(new Event("resize"));
        ''')
        time.sleep(0.4)
        redrawn = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const box = frame.contentDocument.querySelector(".html-mcp-highlight").getBoundingClientRect();
          const r = frame.getBoundingClientRect();
          return [box.left - r.left, box.top - r.top, box.width, box.height];
        ''')
        for drawn, truth in zip(redrawn, letters_in_frame):
            assert abs(drawn - truth) <= 3, (redrawn, letters_in_frame)

        # Safari's screen matrix leaves out the CSS scale the page is drawn at, so a box
        # built through it landed further off the more the page was zoomed, and the
        # comment button wandered with every pinch. Played by handing back a matrix that
        # disagrees with the text's own box on screen; the two boxes then map the letters.
        browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const script = doc.createElement("script");
          script.textContent = `
            const realCtm = SVGGraphicsElement.prototype.getScreenCTM;
            SVGGraphicsElement.prototype.getScreenCTM = function () {
              const ctm = realCtm.call(this);
              if (ctm === null) return null;
              const off = this.ownerSVGElement.createSVGMatrix();
              off.a = ctm.a / 0.7; off.d = ctm.d / 0.7; off.b = ctm.b; off.c = ctm.c;
              off.e = ctm.e - 40; off.f = ctm.f - 25;
              return off;
            };
          `;
          doc.body.appendChild(script);
          script.remove();
          document.querySelector("#artifact-frame").contentWindow.dispatchEvent(new Event("resize"));
        ''')
        time.sleep(0.4)
        remapped = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const box = frame.contentDocument.querySelector(".html-mcp-highlight").getBoundingClientRect();
          const r = frame.getBoundingClientRect();
          return [box.left - r.left, box.top - r.top, box.width, box.height];
        ''')
        for drawn, truth in zip(remapped, letters_in_frame):
            assert abs(drawn - truth) <= 3, (remapped, letters_in_frame)
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_opening_the_last_comment_shows_the_whole_card(tmp_path: Path) -> None:
    """A card opened at the foot of the list unfolded below the fold, and the reader had to
    scroll after every open to read what they had just asked for."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}"
        # Enough comments to fill the list, the last one wordy enough to unfold past its foot,
        # and a wordy one in the middle anchored to the page's text, so it has a badge. That
        # one is taller than half the list in any face the list is set in: the face a Mac sets
        # it in is narrower, and forty sentences there came out under half.
        digest = get_json(f"{base}/state")["artifacts"]["slides"]["artifact_digest"]
        for number in range(8):
            if number == 3:
                badged = post_json(f"{base}/artifacts/slides/comments", {
                    "anchor": {
                        "kind": "text", "quote": "Selected sentence.", "prefix": "", "suffix": "",
                        "start": {"path": [1, 1, 0, 1, 0], "offset": 0},
                        "end": {"path": [1, 1, 0, 1, 0], "offset": len("Selected sentence.")},
                        "artifact_digest": digest,
                    },
                    "text": "3: " + ("A long one. " * 60),
                })
                continue
            body = "A short note." if number < 7 else ("A long one. " * 40)
            post_json(f"{base}/artifacts/slides/comments",
                      {"anchor": {"kind": "artifact"}, "text": f"{number}: {body}"})
        browser = launch()
        # A viewport of 700, where the wordy card in the middle is taller than half the list.
        browser.set_window_rect(width=1400, height=700)
        browser.navigate(base)
        wait_until(lambda: browser.execute_script(
            'return document.querySelectorAll(".cmt").length === 8'))

        # Scroll to the foot and open the card sitting there.
        browser.execute_script(
            'const l = document.querySelector("#comments-list"); l.scrollTop = l.scrollHeight;')
        time.sleep(0.3)
        browser.execute_script("""
          const list = document.querySelector("#comments-list");
          const cards = Array.from(list.querySelectorAll(".cmt"));
          cards[cards.length - 1].querySelector(".cmt-head").click();
        """)
        time.sleep(0.4)
        shown = browser.execute_script("""
          const list = document.querySelector("#comments-list");
          const cards = Array.from(list.querySelectorAll(".cmt"));
          const card = cards[cards.length - 1];
          const listBox = list.getBoundingClientRect();
          const cardBox = card.getBoundingClientRect();
          return {expanded: card.textContent.includes("A long one."),
                  overhang: cardBox.bottom - listBox.bottom,
                  above: listBox.top - cardBox.top,
                  cardHeight: cardBox.height, listHeight: listBox.height};
        """)
        assert shown["expanded"]
        assert shown["overhang"] <= 2, shown      # nothing of it is left below the fold
        assert shown["above"] <= 2, shown         # and it did not scroll past the top

        # Opened from its badge on the page, a tall card in the middle of the list lands
        # the same way: whole, its foot at the box's foot. Centred, a card taller than half
        # the box was cut off below and the reader scrolled after every open.
        browser.execute_script("""
          const list = document.querySelector("#comments-list");
          const cards = Array.from(list.querySelectorAll(".cmt"));
          cards[cards.length - 1].querySelector(".cmt-head").click();
          list.scrollTop = 0;
        """)
        time.sleep(0.3)
        wait_until(lambda: browser.execute_script("""
          return document.querySelector("#artifact-frame").contentDocument
            .querySelectorAll(".html-mcp-highlight-badge").length > 0;
        """))

        browser.execute_script("""
          const layout = document.querySelector(".layout");
          layout.classList.add("sidebar-collapsed");
          localStorage.setItem("htmlMcpSidebarCollapsed", "1");
          const doc = document.querySelector("#artifact-frame").contentDocument;
          doc.querySelector(".html-mcp-highlight-badge").click();
        """)
        time.sleep(0.6)
        from_badge = browser.execute_script("""
          const list = document.querySelector("#comments-list");
          const card = list.querySelector(arguments[0]);
          const listBox = list.getBoundingClientRect();
          const cardBox = card.getBoundingClientRect();
          return {expanded: card.querySelector(".cmt-thread") !== null,
                  sidebarOpen: !document.querySelector(".layout").classList.contains("sidebar-collapsed"),
                  overhang: cardBox.bottom - listBox.bottom, above: listBox.top - cardBox.top,
                  tall: cardBox.height > listBox.height / 2};
        """, script_args=[f'[data-comment-id="{badged["id"]}"]'])
        assert from_badge["tall"], from_badge          # the case where centring falls short
        assert from_badge["expanded"], from_badge
        assert from_badge["sidebarOpen"], from_badge
        assert from_badge["overhang"] <= 2, from_badge
        assert from_badge["above"] <= 2, from_badge
        browser.execute_script("""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          doc.querySelector(".html-mcp-highlight-badge").click();
        """)
        wait_until(lambda: browser.execute_script(
            'return document.querySelector(".layout").classList.contains("sidebar-collapsed")'))
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_full_screen_shows_a_deck_as_a_slide_show_and_a_report_as_its_page(tmp_path: Path) -> None:
    """Full screen starts a deck's slide show on the first page, with the marks of comments
    hidden from the audience, and a turn of the wheel over the slide goes to the next page. A
    report in full screen stays its page, which scrolls."""
    slides = tmp_path / "slides.html"
    report = tmp_path / "paper" / "report.html"
    report.parent.mkdir()
    slides.write_text(slides_html(), encoding="utf-8")
    report.write_text(report_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {
            "slides": {"layout": "slides", "main": "slides.html"},
            "report": {"layout": "report", "main": "paper/report.html"},
        },
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        base = f"http://127.0.0.1:{port}"
        browser.navigate(base)
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        anchor = browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const node = doc.querySelector("#target").firstChild;
          const path = [];
          for (let current = node; current !== doc.body; current = current.parentNode) {
            path.push(Array.prototype.indexOf.call(current.parentNode.childNodes, current));
          }
          path.reverse();
          return {path, text: node.nodeValue};
        ''')
        post_json(f"{base}/artifacts/slides/comments", {
            "anchor": {
                "kind": "text",
                "quote": anchor["text"],
                "prefix": "",
                "suffix": "",
                "start": {"path": anchor["path"], "offset": 0},
                "end": {"path": anchor["path"], "offset": len(anchor["text"])},
                "artifact_digest": get_json(f"{base}/state")["artifacts"]["slides"]["artifact_digest"],
            },
            "text": "Marked words",
        })
        wait_until(lambda: browser.execute_script('''
          return document.querySelector("#artifact-frame").contentDocument
            .querySelectorAll(".html-mcp-highlight").length > 0;
        '''))

        needs_full_screen()
        browser.find_element("css selector", "#fullscreen-btn").click()
        wait_until(lambda: browser.execute_script('return document.fullscreenElement !== null'))
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#presentation-page").textContent === "1 / 2"'))
        assert browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const layer = frame.contentDocument.querySelector(".html-mcp-highlight-layer");
          return layer !== null && frame.contentWindow.getComputedStyle(layer).display === "none";
        ''')
        browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          frame.contentDocument.dispatchEvent(new frame.contentWindow.WheelEvent("wheel", {
            deltaY: 20, bubbles: true, cancelable: true
          }));
        ''')
        wait_until(lambda: browser.execute_script(
            'return document.querySelector("#presentation-page").textContent === "2 / 2"'))
        browser.execute_script('document.exitFullscreen(); return true;')
        wait_until(lambda: browser.execute_script('return document.fullscreenElement === null'))

        # Each artifact has a frame of its own, and #artifact-frame names the one shown: the report
        # is scrolled once the frame shown holds it.
        wait_until(lambda: browser.find_element("css selector", '.artifact-tab:nth-child(2)').click() or True)
        wait_until(lambda: browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          return document.title === "report"
            && doc?.title === "Report" && doc.readyState === "complete";
        '''))
        browser.find_element("css selector", "#fullscreen-btn").click()
        wait_until(lambda: browser.execute_script('return document.fullscreenElement !== null'))
        assert browser.execute_script('''
          const root = document.querySelector("#artifact-frame").contentDocument.documentElement;
          return !root.hasAttribute("data-html-mcp-presentation");
        ''')
        browser.execute_script('document.querySelector("#artifact-frame").contentWindow.scrollTo(0, 1000)')
        assert wait_until(lambda: browser.execute_script(
            'return document.querySelector("#artifact-frame").contentWindow.scrollY > 0'))
        browser.execute_script('document.exitFullscreen(); return true;')
        wait_until(lambda: browser.execute_script('return document.fullscreenElement === null'))
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("a page's full screen cannot be taken away")
def test_without_full_screen_the_show_lies_over_the_page(tmp_path: Path) -> None:
    """Safari on an iPhone gives a page no full screen, and Full screen stayed greyed out
    there. Where the browser has none, the pane lies over the whole page in the slide show,
    and Exit or Escape takes it back."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch(fullscreen=False)
        browser.set_window_rect(width=900, height=700)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        assert browser.execute_script("return document.fullscreenEnabled") is False
        shown = """
          const pane = document.querySelector("#artifact-pane").getBoundingClientRect();
          const doc = document.querySelector("#artifact-frame").contentDocument.documentElement;
          return {show: doc.hasAttribute("data-html-mcp-presentation"),
                  covers: pane.left === 0 && pane.top === 0 && pane.width === innerWidth
                    && pane.height === innerHeight,
                  exit: getComputedStyle(document.querySelector("#presentation-controls")).display};
        """
        browser.execute_script('document.querySelector("#fullscreen-btn").click()')
        wait_until(lambda: browser.execute_script(shown) == {"show": True, "covers": True, "exit": "flex"})
        browser.execute_script('document.querySelector("#presentation-exit-btn").click()')
        wait_until(lambda: browser.execute_script(shown)["show"] is False)
        assert browser.execute_script(shown)["covers"] is False
        browser.execute_script('document.querySelector("#fullscreen-btn").click()')
        wait_until(lambda: browser.execute_script(shown)["show"] is True)
        browser.execute_script('document.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape", bubbles: true}))')
        wait_until(lambda: browser.execute_script(shown)["show"] is False)
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()

@needs_browser
@not_in_safari("its pointer cannot be made a finger")
def test_two_fingers_in_the_slide_show_carry_nothing(tmp_path: Path) -> None:
    """In the slide show the stylesheet fits the page and centres it. Two fingers there
    carried the holder of the pages after them all the same, and on a tablet the slide was
    left where they had dragged it, at its right size and cut off at the screen's edge.
    Two fingers are still taken from the browser, and carry nothing."""
    slides = tmp_path / "slides.html"
    # Pages wider than the screen, so that the show scales them down and the box they are
    # laid out in would overflow the cell that centres them.
    slides.write_text(slides_html().replace(
        "<html>", '<html style="--html-mcp-page-width: 2000px; --html-mcp-page-height: 1125px">', 1),
        encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch(touch=True)
        browser.set_window_rect(width=900, height=1200)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        browser.find_element("css selector", "#fullscreen-btn").click()
        wait_until(lambda: browser.execute_script("""
          return document.querySelector("#artifact-frame").contentDocument.documentElement
            .hasAttribute("data-html-mcp-presentation");
        """))

        # The page is drawn in the middle of the screen, and the box it is laid out in is
        # the size it is drawn at: Safari puts a box larger than the cell at the cell's
        # corner rather than its centre, and the slide sat pushed off the screen's far edge.
        placed = browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const win = frame.contentWindow;
          const page = doc.querySelector("section.page.html-mcp-current-page");
          const style = win.getComputedStyle(page);
          const box = page.getBoundingClientRect();
          const cell = page.parentElement.getBoundingClientRect();
          const laidOut = {
            left: page.offsetLeft - parseFloat(style.marginLeft),
            width: page.offsetWidth + parseFloat(style.marginLeft) + parseFloat(style.marginRight),
            top: page.offsetTop - parseFloat(style.marginTop),
            height: page.offsetHeight + parseFloat(style.marginTop) + parseFloat(style.marginBottom),
          };
          return {
            centred: Math.abs(box.left + box.width / 2 - cell.width / 2) < 1
              && Math.abs(box.top + box.height / 2 - cell.height / 2) < 1,
            fits: laidOut.left >= -0.5 && laidOut.top >= -0.5
              && laidOut.left + laidOut.width <= cell.width + 0.5
              && laidOut.top + laidOut.height <= cell.height + 0.5,
          };
        """)
        assert placed == {"centred": True, "fits": True}, placed
        result = browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const target = doc.querySelector("section.page.html-mcp-current-page");
          const holder = doc.querySelector("main.pages");
          const before = target.getBoundingClientRect();
          const touch = (id, x, y) => new view.Touch({identifier: id, target, clientX: x, clientY: y});
          const send = (type, touches) => {
            const event = new view.TouchEvent(type, {
              touches, targetTouches: touches, changedTouches: touches,
              bubbles: true, cancelable: true});
            target.dispatchEvent(event);
            return event.defaultPrevented;
          };
          const taken = send("touchstart", [touch(1, 300, 400), touch(2, 400, 400)]);
          send("touchmove", [touch(1, 250, 350), touch(2, 450, 450)]);
          const carried = holder.style.transform;
          send("touchend", []);
          const after = target.getBoundingClientRect();
          return {taken, carried, settled: holder.style.transform,
                  moved: Math.abs(after.left - before.left) + Math.abs(after.top - before.top)};
        """)
        assert result["taken"] is True, result
        assert result["carried"] == "", result
        assert result["settled"] == "", result
        assert result["moved"] < 1, result
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


def test_a_sideways_wheel_stays_in_the_artifact(tmp_path: Path) -> None:
    """Safari starts its swipe back on the first wheel event of a gesture that is mostly
    sideways when nothing under the pointer scrolls that way, and a deck fitted to its
    width never does: two fingers that set off a little sideways left the artifact for
    the page before. A sideways wheel nothing can follow is taken; one that something
    under the pointer can follow, and an upright one, are left to the browser."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=900, height=1200)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))

        taken = browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const page = doc.querySelector("section.page");
          const send = (target, win, deltaX, deltaY) => {
            const event = new win.WheelEvent("wheel", {deltaX, deltaY, bubbles: true, cancelable: true});
            target.dispatchEvent(event);
            return event.defaultPrevented;
          };
          const wrapper = doc.createElement("div");
          wrapper.style.cssText = "width: 200px; overflow-x: auto";
          wrapper.innerHTML = '<div style="width: 600px; height: 10px"></div>';
          page.appendChild(wrapper);
          wrapper.scrollLeft = 100;
          const result = {
            back: send(page, view, -40, 3),
            forward: send(page, view, 40, 3),
            upright: send(page, view, 3, 40),
            inside: send(wrapper.firstChild, view, -40, 3),
            onward: send(wrapper.firstChild, view, 40, 3),
            viewer: send(document.querySelector("#sidebar"), window, -40, 3),
          };
          wrapper.scrollLeft = 0;
          result.atStart = send(wrapper.firstChild, view, -40, 3);
          wrapper.remove();
          return result;
        """)
        assert taken == {"back": True, "forward": True, "upright": False, "inside": False,
                         "onward": False, "viewer": True, "atStart": True}, taken
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_two_fingers_move_a_zoomed_deck_both_ways_at_once(tmp_path: Path) -> None:
    """Safari scrolls a deck along the way two fingers on a Mac's trackpad set off alone, down or
    across, until they lift, and passes the event on with both parts of the movement. A deck
    zoomed wider than its pane takes each movement whole and scrolls itself both ways by it. A
    deck that fits its width, a mouse's notch and a box inside the deck that scrolls on its own
    are left to the browser."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=900, height=1200)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        send = """
          const view = document.querySelector("#artifact-frame").contentWindow;
          window.sendWheel = (target, deltaX, deltaY, ctrlKey = false) => {
            const event = new view.WheelEvent("wheel", {deltaX, deltaY, ctrlKey, bubbles: true, cancelable: true,
                                                         clientX: 200, clientY: 200});
            target.dispatchEvent(event);
            return event.defaultPrevented;
          };
          window.deckView = view;
        """
        browser.execute_script(send)
        fitted = browser.execute_script("""
          const page = deckView.document.querySelector("section.page");
          deckView.scrollTo(0, 100);
          const taken = sendWheel(page, 8, 12);
          return [taken, deckView.scrollX, deckView.scrollY];
        """)
        assert fitted == [False, 0, 100], fitted
        browser.execute_script("""
          const page = deckView.document.querySelector("section.page");
          for (let step = 0; step < 8; step++) sendWheel(page, 0, -10, true);
        """)
        wait_until(lambda: browser.execute_script(
            "const root = deckView.document.documentElement;"
            "return root.scrollWidth > root.clientWidth + 100 && !deckView.document.querySelector('main.pages').style.transform"))
        browser.execute_script(send)
        moved = browser.execute_script("""
          const doc = deckView.document;
          const page = doc.querySelector("section.page");
          deckView.scrollTo(50, 200);
          const result = {taken: sendWheel(page, 12, 8), at: [deckView.scrollX, deckView.scrollY]};
          result.notch = sendWheel(page, 0, 100);
          const wrapper = doc.createElement("div");
          wrapper.style.cssText = "width: 200px; overflow-x: auto";
          wrapper.innerHTML = '<div style="width: 600px; height: 10px"></div>';
          page.appendChild(wrapper);
          result.inside = sendWheel(wrapper.firstChild, 12, 8);
          wrapper.remove();
          return result;
        """)
        assert moved == {"taken": True, "at": [62, 208], "notch": False, "inside": False}, moved
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("its pointer cannot be made a finger")
def test_on_a_touch_phone_the_artifact_button_and_fit_column_keep_their_bars_thin(tmp_path: Path) -> None:
    """On a phone with a finger, the button naming the artifact shown and Fit column are as tall
    as the buttons beside them, and the rows in the list of artifacts have a finger's height. At a
    finger's height the artifact button doubled the top bar."""
    for name in ("bread", "crust"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "deck.html").write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {name: {"layout": "slides", "main": f"{name}/deck.html"} for name in ("bread", "crust")},
        "watch": ["*/*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch(touch=True)
        browser.set_window_rect(width=390, height=844)
        browser.navigate(f"http://127.0.0.1:{port}/")
        script = browser.execute_script
        wait_until(lambda: script(READY),
                   timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(READY_SEEN))
        heights = '''
          const tall = (selector) => document.querySelector(selector).getBoundingClientRect().height;
          return {finger: matchMedia("(pointer: coarse)").matches, bar: tall(".topbar"),
                  current: tall("#artifact-current-btn"), files: tall("#files-btn"),
                  fitColumn: tall("#fit-column-btn"), fit: tall("#zoom-reset-btn")};'''
        script('for (const id of ["#fit-column-btn", "#zoom-reset-btn"]) document.querySelector(id).classList.remove("hidden")')
        seen = script(heights)
        script('document.querySelector("#artifact-current-btn").style.fontFamily = "serif"')
        assert script(heights)["current"] == seen["current"], (seen, script(heights))
        script('document.querySelector("#artifact-current-btn").style.fontFamily = ""')
        assert seen["finger"] and abs(seen["current"] - seen["files"]) < .1 and seen["fitColumn"] == seen["fit"], seen
        assert seen["bar"] < 34, seen
        # The button that shows and hides the side panel, with its pages, comments and problems,
        # has the title tex-mcp-web's has, as it did before it said Comments alone.
        assert script('const toggle = document.querySelector("#sidebar-toggle-btn");'
                      ' return [toggle.title, toggle.querySelector("svg") !== null]') == ["Toggle sidebar (\\)", True]
        # It is pressed often, so it is wider than the buttons beside it, and as tall, its icon in
        # the middle as theirs are: a text mark sat low in a phone's font.
        sizes = script('return ["#sidebar-toggle-btn", "#fullscreen-btn"].map((id) => {'
                       ' const box = document.querySelector(id).getBoundingClientRect();'
                       ' const icon = document.querySelector(id + " svg").getBoundingClientRect();'
                       ' return [box.width, box.height, icon.top + icon.height / 2 - (box.top + box.height / 2)]; })')
        assert sizes[0][0] >= 2 * sizes[1][0] and sizes[0][1] == sizes[1][1], sizes
        assert abs(sizes[0][2]) < 0.5 and abs(sizes[1][2]) < 0.5, sizes
        # A finger on the bar just above or below it presses it too.
        assert script('const toggle = document.querySelector("#sidebar-toggle-btn").getBoundingClientRect();'
                      ' const bar = document.querySelector(".topbar").getBoundingClientRect();'
                      ' return [bar.top + 1, bar.bottom - 1].map((y) =>'
                      ' document.elementFromPoint(toggle.left + toggle.width / 2, y)?.id)') == ["sidebar-toggle-btn"] * 2
        browser.find_element("css selector", "#artifact-current-btn").click()
        wait_until(lambda: script('return !document.querySelector("#artifact-list").hidden'))
        rows = script('return [...document.querySelectorAll("#artifact-list .artifact-item")]'
                      '.map((item) => item.getBoundingClientRect().height)')
        assert len(rows) == 2 and min(rows) >= 44, rows
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_deck_is_set_up_while_its_pictures_are_still_on_their_way(tmp_path: Path, monkeypatch) -> None:
    """A deck is drawn at its size, on the theme's ground, with its scripts' button and two fingers
    for its own zoom, as its pages arrive. Set up at the frame's load event, it waited for every
    picture: on a phone's line that took 20 seconds, and two fingers zoomed the whole window."""
    import asyncio

    png = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360"
                        "00000000050001a5f645400000000049454e44ae426082")
    (tmp_path / "late.png").write_bytes(png)
    (tmp_path / "slides.html").write_text(slides_html().replace(
        "<p>Second page.</p>", '<p>Second page.</p><img id="late" src="late.png" width="40" height="40">'), encoding="utf-8")
    held = {"pictures": True}
    served = HtmlReviewServer.project_file

    async def late(self, request):
        while held["pictures"] and request.path.endswith("late.png"):
            await asyncio.sleep(0.05)
        return await served(self, request)

    monkeypatch.setattr(HtmlReviewServer, "project_file", late)
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=600, height=844)
        browser.navigate(f"http://127.0.0.1:{port}/")
        state = '''
          const frame = document.querySelector("#artifact-frame"), doc = frame?.contentDocument;
          const page = doc?.querySelector("section.page");
          if (!page) return null;
          const pinch = new frame.contentWindow.Event("gesturestart", {bubbles: true, cancelable: true});
          page.dispatchEvent(pinch);
          page.dispatchEvent(new frame.contentWindow.Event("gestureend", {bubbles: true, cancelable: true}));
          return {loading: doc.readyState !== "complete", fits: page.getBoundingClientRect().width <= innerWidth,
                  themed: doc.documentElement.dataset.htmlMcpTheme === document.documentElement.dataset.theme,
                  pinch: pinch.defaultPrevented, scripts: !document.querySelector("#scripts-btn").hidden,
                  commented: doc.documentElement.dataset.htmlMcpRevision !== undefined};'''
        ready = {"fits": True, "themed": True, "pinch": True, "scripts": True, "commented": True}
        wait_until(lambda: browser.execute_script(state) == {"loading": True, **ready},
                   seen=lambda: browser.execute_script(state))
        # Left again before it is set up, the page keeps the place it was to go back to, and not
        # the top the deck still stands at.
        assert browser.execute_script('''
          const root = document.querySelector("#artifact-frame").contentDocument.documentElement;
          const revision = root.dataset.htmlMcpRevision, place = '{"artifact":"slides","page":1,"y":30}';
          delete root.dataset.htmlMcpRevision;
          sessionStorage.setItem("htmlMcpReadingPlace", place);
          window.dispatchEvent(new Event("pagehide"));
          const kept = sessionStorage.getItem("htmlMcpReadingPlace") === place;
          root.dataset.htmlMcpRevision = revision;
          sessionStorage.removeItem("htmlMcpReadingPlace");
          return kept;''')
        held["pictures"] = False
        wait_until(lambda: browser.execute_script(state) == {"loading": False, **ready},
                   seen=lambda: browser.execute_script(state))
    finally:
        held["pictures"] = False
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("its pointer cannot be made a finger")
def test_a_finger_on_the_panels_tabs_drags_the_panel_and_a_tap_chooses_a_tab(tmp_path: Path) -> None:
    """On a phone the bar over the panel's tabs is 11 px high and a finger lands on the tabs
    instead, where swiping up moved nothing. The tabs drag the panel as the bar does, and a tap
    on one still chooses it."""
    (tmp_path / "slides.html").write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["slides.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch(touch=True)
        browser.set_window_rect(width=390, height=844)
        browser.navigate(f"http://127.0.0.1:{port}/")
        script = browser.execute_script
        wait_until(lambda: script(READY),
                   timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(READY_SEEN))
        if script('return document.querySelector("#sidebar").getBoundingClientRect().height') == 0:
            browser.find_element("css selector", "#sidebar-toggle-btn").click()
        panel = '''
          const tab = document.querySelector('.tab-btn[data-tab="problems"]').getBoundingClientRect();
          return {height: document.querySelector("#sidebar").getBoundingClientRect().height,
                  tab: document.querySelector(".tab-btn.active").dataset.tab,
                  x: tab.left + tab.width / 2, y: tab.top + tab.height / 2};'''

        def swipe(by: float, start: dict | None = None) -> None:
            at = start or script(panel)
            def touch(kind: str, points: list[dict]) -> None:
                browser.driver.execute_cdp_cmd("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
            touch("touchStart", [{"x": at["x"], "y": at["y"]}])
            for step in range(1, 11):
                touch("touchMove", [{"x": at["x"] + 2, "y": at["y"] + by * step / 10}])
                time.sleep(0.02)
            touch("touchEnd", [])

        before = wait_until(lambda: (lambda now: now if now["height"] > 0 else None)(script(panel)))
        assert before["tab"] == "comments", before
        for by in (-150, 100):
            start = script(panel)["height"]
            swipe(by)
            wait_until(lambda: abs(script(panel)["height"] - (start - by)) <= 1, seen=lambda: (start, by, script(panel)))
            assert script(panel)["tab"] == "comments"
        time.sleep(0.5)     # the quiet after a drag, in which the panel takes no click
        settled = script(panel)["height"]
        swipe(-3)
        wait_until(lambda: script(panel)["tab"] == "problems", seen=lambda: script(panel))
        assert script(panel)["height"] == settled

        # A finger a little over the bar, on the artifact's last pixels, takes the bar, and its
        # edge moves by as much as the finger.
        bar = script('const bar = document.querySelector("#sidebar-grip").getBoundingClientRect();'
                     ' return {x: bar.left + bar.width / 2, y: bar.top - 8};')
        swipe(60, bar)
        wait_until(lambda: abs(script(panel)["height"] - (settled - 60)) <= 1, seen=lambda: (settled, script(panel)))

        # In another page's frame, a finger pulled down where nothing scrolls stays in the frame:
        # passed on, it is the browser's pull to refresh, which reloaded the page.
        holder = tmp_path / "holder.html"
        holder.write_text('<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">'
                          '<body style="margin:0;height:3000px"><iframe style="display:block;width:100%;height:844px;'
                          f'border:0" src="http://127.0.0.1:{port}/"></iframe>', encoding="utf-8")
        browser.navigate(holder.as_uri())
        driver = browser.driver
        driver.switch_to.frame(driver.find_element("css selector", "iframe"))
        wait_until(lambda: script(READY),
                   timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(READY_SEEN))
        if script('return document.querySelector("#sidebar").getBoundingClientRect().height') == 0:
            script('document.querySelector("#sidebar-toggle-btn").click()')
        artifact = script('const box = document.querySelector("#artifact-frame").getBoundingClientRect();'
                          ' return {x: 100, y: box.top + 30};')
        problems = script('const box = document.querySelector("#sidebar").getBoundingClientRect();'
                          ' return {x: 100, y: box.bottom - 120};')
        driver.switch_to.default_content()
        script("scrollTo(0, 40)")
        for start in (artifact, problems):
            swipe(80, {"x": start["x"], "y": start["y"] - 40})
            time.sleep(0.3)
            assert script("return scrollY") == 40, start
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("its pointer cannot be made a finger")
def test_a_page_the_browser_zoomed_comes_back_under_two_fingers_on_the_artifact(tmp_path: Path) -> None:
    """Two fingers on the artifact zoom the artifact while the browser shows the page at its own
    size, and give the page back to its own size while the browser shows it zoomed in: alone, and
    in a frame of another site's page, which tells the review page its zoom. Pinched in over the
    bar until the artifact filled the screen, the page stayed so, since every pinch over the
    artifact went to the artifact or to nothing."""
    import http.server
    import threading

    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    # A page of another site with a bar above the frame, telling the frame its zoom.
    holder = (f'<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">'
              f'<body style="margin:0"><div style="height:60px"></div>'
              f'<iframe id="framed" src="http://127.0.0.1:{port}/"'
              f' style="display:block;width:100%;height:calc(100vh - 60px);border:0"></iframe><script>'
              f'const framed = document.querySelector("#framed");'
              f'const tell = () => framed.contentWindow.postMessage({{pageZoom: visualViewport.scale}}, "*");'
              f'visualViewport.addEventListener("resize", tell); framed.addEventListener("load", tell);'
              f'</script>').encode()

    class Holder(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(holder)

        def log_message(self, format: str, *args) -> None:
            pass

    outer = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Holder)
    threading.Thread(target=outer.serve_forever, daemon=True).start()
    browser = None
    try:
        shared.ensure()
        browser = launch(touch=True)
        browser.set_window_rect(width=500, height=900)
        driver = browser.driver

        def pinch(x: float, y: float, start: float, end: float) -> None:
            """Two fingers either side of (x, y) in the window as shown, from *start* apart from
            the middle to *end*."""
            def touch(kind: str, half: float | None) -> None:
                points = [] if half is None else [{"x": x - half, "y": y, "id": 0}, {"x": x + half, "y": y, "id": 1}]
                driver.execute_cdp_cmd("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
            driver.execute_cdp_cmd("Input.dispatchTouchEvent", {
                "type": "touchStart", "touchPoints": [{"x": x - start, "y": y, "id": 0}]})
            touch("touchStart", start)
            for step in range(1, 21):
                touch("touchMove", start + (end - start) * step / 20)
                time.sleep(0.02)
            touch("touchEnd", None)

        page_zoom = 'return visualViewport.scale'
        for place, url, above in (("alone", f"http://127.0.0.1:{port}/", 0),
                                  ("framed", f"http://localhost:{outer.server_address[1]}/", 60)):
            browser.navigate(url)
            if above:
                wait_until(lambda: driver.find_elements("css selector", "#framed"))
                driver.switch_to.frame(driver.find_element("css selector", "#framed"))
            wait_until(lambda: browser.execute_script(READY),
                timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
            bar = browser.execute_script(
                'const box = document.querySelector(".topbar").getBoundingClientRect();'
                'return {x: box.left + box.width / 2, y: box.top + box.height / 2};')
            artifact = browser.execute_script(
                'const box = document.querySelector("#artifact-frame").getBoundingClientRect();'
                'return {x: box.left + box.width / 2, y: box.top + box.height / 2};')
            reset_shown = 'return !document.querySelector("#zoom-reset-btn").classList.contains("hidden")'
            assert not browser.execute_script(reset_shown), place
            driver.switch_to.default_content()

            # At the page's own size, two fingers on the artifact zoom the artifact alone.
            pinch(artifact["x"], above + artifact["y"], 40, 120)
            if above:
                driver.switch_to.frame(driver.find_element("css selector", "#framed"))
            wait_until(lambda: browser.execute_script(reset_shown))
            driver.switch_to.default_content()
            assert driver.execute_script(page_zoom) == 1, place

            # Over the bar the browser zooms the whole page, and the artifact then fills the
            # bottom of the window.
            pinch(bar["x"], above + bar["y"], 20, 120)
            assert wait_until(lambda: driver.execute_script(page_zoom) > 2, seen=lambda: (place, driver.execute_script(page_zoom)))
            under = driver.execute_script(
                "return document.elementFromPoint(visualViewport.offsetLeft + 250 / visualViewport.scale,"
                " visualViewport.offsetTop + 800 / visualViewport.scale).id")
            assert under == ("framed" if above else "artifact-frame"), (place, under)

            # Two fingers closing there give the page back its own size.
            pinch(250, 800, 150, 20)
            assert wait_until(lambda: driver.execute_script(page_zoom) < 1.01,
                              seen=lambda: (place, driver.execute_script(page_zoom)))
    finally:
        if browser is not None:
            browser.quit()
        outer.shutdown()
        shared.stop()


@needs_browser
@not_in_safari("a trackpad's pinch cannot be made there")
def test_a_trackpads_pinch_never_magnifies_the_window_and_always_shrinks_it_back(tmp_path: Path, monkeypatch) -> None:
    """A trackpad's pinch that landed before the artifact had come, or on the slide previews,
    magnified the whole window, and every pinch over the artifact then went to the artifact's own
    zoom, so the bar and the comments stayed out of the window. Such a pinch does nothing, and one
    over the artifact brings back a window magnified in some other way."""
    import asyncio

    (tmp_path / "slides.html").write_text(slides_html(), encoding="utf-8")
    held = {"artifact": True}
    served = HtmlReviewServer.artifact

    async def late(self, request):
        while held["artifact"]:
            await asyncio.sleep(0.05)
        return await served(self, request)

    monkeypatch.setattr(HtmlReviewServer, "artifact", late)
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1300, height=900)
        driver = browser.driver
        scale = lambda: driver.execute_script("return visualViewport.scale")

        def pinch(place: str, by: float) -> None:
            x, y = driver.execute_script(
                "const box = document.querySelector(arguments[0]).getBoundingClientRect();"
                "return [box.left + box.width / 2, box.top + 150].map((at) => at / visualViewport.scale);", place)
            driver.execute_cdp_cmd("Input.synthesizePinchGesture", {
                "x": x, "y": y, "scaleFactor": by, "relativeSpeed": 800, "gestureSourceType": "mouse"})

        browser.navigate(f"http://127.0.0.1:{port}/")
        wait_until(lambda: driver.execute_script('return document.querySelector("#artifact-frame").dataset.artifact'))
        pinch("#artifact-frame", 2)
        assert scale() == 1, "before the artifact has come"
        held["artifact"] = False
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))

        driver.execute_script('document.querySelector("#thumbs-btn").click()')
        previews = 'return document.querySelector("#thumbs-frame").contentDocument.querySelectorAll("section.page").length'
        wait_until(lambda: driver.execute_script(previews) > 0)
        pinch("#thumbs-frame", 2)
        assert scale() == 1, "over the slide previews"
        # Safari takes the whole of a pinch whose start is not refused.
        refused = """
            const documents = [document, ...["#thumbs-frame", "#artifact-frame"].map((frame) => document.querySelector(frame).contentDocument)];
            return documents.map((doc) => {
              const refused = !doc.documentElement.dispatchEvent(new Event("gesturestart", { bubbles: true, cancelable: true }));
              doc.documentElement.dispatchEvent(new Event("gestureend", { bubbles: true, cancelable: true }));
              return refused;
            });"""
        assert driver.execute_script(refused) == [True, True, True]

        zoomed = 'return !document.querySelector("#zoom-reset-btn").classList.contains("hidden")'
        for place in ("#artifact-frame", ".topbar"):
            driver.execute_cdp_cmd("Emulation.setPageScaleFactor", {"pageScaleFactor": 2})
            wait_until(lambda: scale() == 2, seen=scale)
            assert driver.execute_script(refused) == [False, False, False]
            pinch(place, 0.3)
            wait_until(lambda: scale() == 1, seen=lambda: (place, scale()))
            assert not driver.execute_script(zoomed), place
            # A pinch that comes as a wheel ends 150 ms after its last step.
            time.sleep(0.3)
        pinch("#artifact-frame", 2)
        wait_until(lambda: driver.execute_script(zoomed))
        assert scale() == 1
    finally:
        held["artifact"] = False
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("its pointer cannot be made a finger")
def test_pinching_the_artifact_leaves_the_comments_alone(tmp_path: Path) -> None:
    """Two fingers on the artifact zoom the artifact alone, and what they zoom is the size
    the pages are laid out at, not a transform laid over them: a transform creates no
    scrollable room, so zoomed in the left never came back and the first page lost its
    top. Every edge stays reachable, and the comments keep their size."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    # Scrollbars that take no layout room, as a phone's do: a scrollbar that takes layout room
    # widens the holder when it goes away, and the page is centred in a wider holder than it
    # was drawn in. The tests' Chrome draws none.
    browser = None
    try:
        shared.ensure()
        browser = launch(touch=True)
        browser.set_window_rect(width=900, height=1200)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))

        measure = """
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const win = frame.contentWindow;
          const page = doc.querySelector("section.page");
          return {width: page.getBoundingClientRect().width,
                  scale: Number(doc.documentElement.style.getPropertyValue("--html-mcp-page-scale")),
                  scrollWidth: doc.documentElement.scrollWidth,
                  viewport: win.innerWidth,
                  tabs: document.querySelector(".sidebar-tabs").getBoundingClientRect().height,
                  topbar: document.querySelector(".topbar").getBoundingClientRect().height,
                  resetShown: !document.querySelector("#zoom-reset-btn").classList.contains("hidden")};
        """
        before = browser.execute_script(measure)
        assert not before["resetShown"]

        # Two fingers are the artifact's zoom, taken from the browser at the touch that
        # starts it: told only at the first move, Safari has begun a zoom of its own and
        # moves the window under the settled layout. One finger is left alone, because it
        # may be a reader holding a word.
        taken = browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const target = doc.querySelector("section.page");
          const touch = (id, x, y) => new view.Touch({identifier: id, target, clientX: x, clientY: y});
          const send = (type, touches) => {
            const event = new view.TouchEvent(type, {
              touches, targetTouches: touches, changedTouches: touches,
              bubbles: true, cancelable: true});
            target.dispatchEvent(event);
            return event.defaultPrevented;
          };
          const two = send("touchstart", [touch(1, 300, 400), touch(2, 400, 400)]);
          send("touchend", []);
          const one = send("touchstart", [touch(3, 300, 400)]);
          send("touchend", []);
          const gesture = new view.Event("gesturestart", {bubbles: true, cancelable: true});
          target.dispatchEvent(gesture);
          return {two, one, gesture: gesture.defaultPrevented};
        """)
        assert taken == {"two": True, "one": False, "gesture": True}, taken

        # A page already zoomed, as a phone leaves it after a small field took the cursor,
        # keeps two fingers for the browser until they lift, on the artifact and the chrome
        # alike: taken, nothing could bring the page back.
        left = browser.execute_script("""
          const page = window.wrappedJSObject || window;
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const target = doc.querySelector("section.page");
          const touch = (id, x, y) => new view.Touch({identifier: id, target, clientX: x, clientY: y});
          const send = (type, touches) => {
            const event = new view.TouchEvent(type, {
              touches, targetTouches: touches, changedTouches: touches,
              bubbles: true, cancelable: true});
            target.dispatchEvent(event);
            return event.defaultPrevented;
          };
          const gesture = (where, type) => {
            const event = new (where === document ? Event : view.Event)(type, {bubbles: true, cancelable: true});
            where.dispatchEvent(event);
            return event.defaultPrevented;
          };
          Object.defineProperty(page.visualViewport, "scale", {value: 2, configurable: true});
          const zoomed = {
            touch: send("touchstart", [touch(1, 300, 400), touch(2, 400, 400)]),
            artifactGesture: gesture(target, "gesturestart"),
            chromeGesture: gesture(document, "gesturestart"),
          };
          send("touchend", []);
          gesture(target, "gestureend");
          gesture(document, "gestureend");
          delete page.visualViewport.scale;
          const back = send("touchstart", [touch(1, 300, 400), touch(2, 400, 400)]);
          send("touchend", []);
          return {zoomed, back};
        """)
        assert left == {"zoomed": {"touch": False, "artifactGesture": False, "chromeGesture": False},
                        "back": True}, left

        # A selection with its comment button placed by it, so the gesture has something
        # that would otherwise stay put while the deck under it moved.
        browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const words = doc.querySelector("#mathlike");
          const range = doc.createRange();
          range.setStart(words.firstChild, 0);
          range.setEnd(words.firstChild, 6);
          view.getSelection().removeAllRanges();
          view.getSelection().addRange(range);
          doc.dispatchEvent(new view.MouseEvent("mouseup", {bubbles: true}));
        """)
        button_hidden = ('return document.querySelector("#selection-menu")'
                         '.classList.contains("hidden");')
        wait_until(lambda: not browser.execute_script(button_hidden))

        # The point between the fingers, in the coordinates of the page it lies on.
        held = browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const page = frame.contentDocument.elementFromPoint(350, 400).closest("section.page");
          const box = page.getBoundingClientRect();
          const ratio = box.width / page.offsetWidth;
          return {index: Array.from(page.parentElement.children).indexOf(page),
                  x: (350 - box.left) / ratio, y: (400 - box.top) / ratio};
        """)
        fingers = """
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const target = doc.querySelector("section.page");
          const touch = (id, x, y) => new view.Touch({identifier: id, target, clientX: x, clientY: y});
          const send = (type, touches) => target.dispatchEvent(new view.TouchEvent(type, {
            touches, targetTouches: touches, changedTouches: touches,
            bubbles: true, cancelable: true}));
        """
        browser.execute_script(fingers + """
          send("touchstart", [touch(1, 300, 400), touch(2, 400, 400)]);
          for (let step = 1; step <= 6; step += 1) {
            send("touchmove", [touch(1, 300 - step * 20, 400), touch(2, 400 + step * 20, 400)]);
          }
        """)
        # While the fingers are down nothing is laid out again: the pages keep the scale
        # they started at and the holder is carried by one transform. Laying the deck out
        # on every touchmove is what a phone could not finish between two frames.
        carried = browser.execute_script("""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          return {scale: Number(doc.documentElement.style.getPropertyValue("--html-mcp-page-scale")),
                  transform: doc.querySelector("main.pages").style.transform};
        """)
        assert carried["scale"] == before["scale"], carried
        assert carried["transform"].startswith("translate("), carried
        assert browser.execute_script(button_hidden)     # not left beside the old place
        # Where the carried holder shows the page is where the settled layout puts it, so
        # nothing moves when the fingers lift.
        page_box = """
          const box = document.querySelector("#artifact-frame").contentDocument
            .querySelector("section.page").getBoundingClientRect();
          return {left: box.left, top: box.top, width: box.width};
        """
        shown = browser.execute_script(page_box)
        browser.execute_script(fingers + 'send("touchend", []);')
        time.sleep(0.4)
        settled = browser.execute_script(page_box)
        for side in ("left", "top", "width"):
            assert abs(shown[side] - settled[side]) < 2, (shown, settled)
        after = browser.execute_script(measure)
        wait_until(lambda: not browser.execute_script(button_hidden))   # placed again
        assert after["width"] > before["width"] * 1.4, after   # the deck grew
        assert after["tabs"] == before["tabs"]                 # the comments did not
        assert after["topbar"] == before["topbar"]             # nor the controls
        assert after["resetShown"]                             # and there is a way back
        # Grown by its own size, the document has somewhere to scroll: a transform would
        # have left the overflow outside every scroll range.
        assert after["scrollWidth"] > after["viewport"], after
        # What sat between the fingers is under them still, at the new size, and the
        # transform that carried the holder is gone with the gesture.
        placed = browser.execute_script("""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const page = doc.querySelector("main.pages").children[%d];
          const box = page.getBoundingClientRect();
          const ratio = box.width / page.offsetWidth;
          return {x: box.left + %r * ratio, y: box.top + %r * ratio,
                  transform: doc.querySelector("main.pages").style.transform};
        """ % (held["index"], held["x"], held["y"]))
        assert abs(placed["x"] - 350) < 2 and abs(placed["y"] - 400) < 2, placed
        assert placed["transform"] == "", placed

        # A scroll the browser makes on its own in the moment after the fingers lift is
        # put back (Safari's scroll anchoring moved the deck by the zoom's displacement a
        # frame after it settled, and cannot be turned off there); the reader's own next
        # touch is not.
        settled = browser.execute_script(fingers + """
          send("touchstart", [touch(1, 300, 400), touch(2, 400, 400)]);
          for (let step = 1; step <= 3; step += 1) {
            send("touchmove", [touch(1, 300 - step * 10, 400), touch(2, 400 + step * 10, 400)]);
          }
          send("touchend", []);
          const settled = [view.scrollX, view.scrollY];
          view.scrollBy(300, 300);
          return settled;
        """)
        # Read once the deck has drawn two frames: a scroll's event comes with the next frame,
        # which a runner slow to draw gave later than the 0.3 s this test once waited.
        two_frames = """
          const win = document.querySelector("#artifact-frame").contentWindow;
          return new Promise((done) => win.requestAnimationFrame(() => win.requestAnimationFrame(
            () => done([win.scrollX, win.scrollY]))));
        """
        stray = browser.execute_script(two_frames)
        assert stray == settled, (stray, settled)
        settled = browser.execute_script(fingers + """
          send("touchstart", [touch(1, 300, 400), touch(2, 400, 400)]);
          for (let step = 1; step <= 2; step += 1) {
            send("touchmove", [touch(1, 300 + step * 5, 400), touch(2, 400 - step * 5, 400)]);
          }
          send("touchend", []);
          const settled = [view.scrollX, view.scrollY];
          // One finger is the browser's: the move is not taken from it, nothing of ours
          // scrolls, and the scroll the browser then makes is the reader's own.
          send("touchstart", [touch(3, 300, 400)]);
          const move = new view.TouchEvent("touchmove", {
            touches: [touch(3, 260, 360)], targetTouches: [touch(3, 260, 360)],
            changedTouches: [touch(3, 260, 360)], bubbles: true, cancelable: true});
          target.dispatchEvent(move);
          const taken = move.defaultPrevented;
          const untouched = [view.scrollX, view.scrollY];
          view.scrollBy(40, 40);            // what the browser's own pan would do
          send("touchend", []);
          return {settled, taken, untouched};
        """)
        panned = browser.execute_script(two_frames)
        assert settled["taken"] is False, settled
        assert settled["untouched"] == settled["settled"], settled
        assert panned == [settled["settled"][0] + 40, settled["settled"][1] + 40], (panned, settled)

        # Zooming out past the fit, the layout has no room to keep the page under the
        # fingers: it sits centred, at the top. The carried holder is held there too, so
        # the deck does not jump there when the fingers lift. And while the fingers move
        # the scroll position stays put: the shrunk holder must not shrink the document
        # under the browser's own clamp.
        scroll_of = """
          const win = document.querySelector("#artifact-frame").contentWindow;
          return [win.scrollX, win.scrollY];
        """
        scrolled = browser.execute_script(scroll_of)
        assert scrolled[0] > 0 and scrolled[1] > 0, scrolled
        browser.execute_script(fingers + """
          send("touchstart", [touch(1, 200, 400), touch(2, 500, 400)]);
          for (let step = 1; step <= 6; step += 1) {
            send("touchmove", [touch(1, 200 + step * 22, 400), touch(2, 500 - step * 22, 400)]);
          }
        """)
        assert browser.execute_script(scroll_of) == scrolled
        shown = browser.execute_script(page_box)
        browser.execute_script(fingers + 'send("touchend", []);')
        time.sleep(0.4)
        settled = browser.execute_script(page_box)
        for side in ("left", "top", "width"):
            assert abs(shown[side] - settled[side]) < 2, (shown, settled)
        assert settled["width"] < before["width"], (settled, before)   # below the fit
        assert settled["left"] > 0 and settled["top"] > 0, settled      # centred, at the top

        # Both ends are reachable: the left edge, and the top of the first page.
        edges = browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const win = frame.contentWindow;
          const page = frame.contentDocument.querySelector("section.page");
          win.scrollTo(0, 0);
          const box = page.getBoundingClientRect();
          return {left: box.left, top: box.top};
        """)
        assert edges["left"] >= -1, edges
        assert edges["top"] >= -1, edges

        # Fit keeps the reader's place: what sat at the middle of the window sits there
        # still at the fitted size. Laid out again with the scroll left as it was, the deck
        # showed some other part of itself the moment the button was pressed.
        middle = browser.execute_script("""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const view = doc.documentElement;
          const x = view.clientWidth / 2, y = view.clientHeight / 2;
          // The page under the middle, or the nearest one when the middle is in a gap.
          const pages = Array.from(doc.querySelectorAll("main.pages > section.page"));
          const away = (p) => { const b = p.getBoundingClientRect(); return Math.max(b.top - y, y - b.bottom, 0); };
          const page = pages.reduce((best, p) => away(p) < away(best) ? p : best, pages[0]);
          const box = page.getBoundingClientRect();
          const ratio = box.width / page.offsetWidth;
          return {index: Array.from(page.parentElement.children).indexOf(page),
                  x: (x - box.left) / ratio, y: (y - box.top) / ratio};
        """)
        browser.find_element("css selector", "#zoom-reset-btn").click()
        time.sleep(0.3)
        back = browser.execute_script(measure)
        assert abs(back["width"] - before["width"]) < 2
        assert not back["resetShown"]
        kept = browser.execute_script("""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const view = doc.documentElement;
          const page = doc.querySelector("main.pages").children[arguments[0]];
          const box = page.getBoundingClientRect();
          const ratio = box.width / page.offsetWidth;
          return {dy: box.top + arguments[2] * ratio - view.clientHeight / 2};
        """, script_args=[middle["index"], middle["x"], middle["y"]])
        assert abs(kept["dy"]) < 2, kept
        # The sections below address points on the first page from the top of the deck.
        browser.execute_script('document.querySelector("#artifact-frame").contentWindow.scrollTo(0, 0);')

        # A trackpad pinch and a modifier-held wheel take the same path: ctrl is what a
        # trackpad pinch carries and what Windows and Linux zoom with, command what a Mac
        # zooms with. The pointer is the fixed point, as the point between two fingers is.
        wheel = """
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const target = doc.elementFromPoint(arguments[0], arguments[1]);
          for (let step = 0; step < arguments[3]; step += 1) {
            target.dispatchEvent(new view.WheelEvent("wheel", {
              clientX: arguments[0], clientY: arguments[1], deltaY: arguments[2],
              ctrlKey: arguments[4] === "ctrl", metaKey: arguments[4] === "meta",
              bubbles: true, cancelable: true}));
          }
        """
        for key in ("ctrl", "meta"):
            held = browser.execute_script("""
              const page = document.querySelector("#artifact-frame").contentDocument
                .elementFromPoint(350, 300).closest("section.page");
              const box = page.getBoundingClientRect();
              const ratio = box.width / page.offsetWidth;
              return {index: Array.from(page.parentElement.children).indexOf(page),
                      x: (350 - box.left) / ratio, y: (300 - box.top) / ratio};
            """)
            browser.execute_script(wheel, script_args=[350, 300, -100, 4, key])
            # Mid-gesture the deck is carried, not laid out again.
            carried = browser.execute_script("""
              const doc = document.querySelector("#artifact-frame").contentDocument;
              return {scale: Number(doc.documentElement.style.getPropertyValue("--html-mcp-page-scale")),
                      transform: doc.querySelector("main.pages").style.transform};
            """)
            assert carried["scale"] == before["scale"], carried
            assert carried["transform"].startswith("translate("), carried
            time.sleep(0.5)          # the wheel has no lift, so the steps stopping ends it
            zoomed = browser.execute_script(measure)
            assert zoomed["width"] > before["width"] * 1.2, (key, zoomed)
            assert zoomed["resetShown"]
            # What sat under the pointer is under it still.
            placed = browser.execute_script("""
              const doc = document.querySelector("#artifact-frame").contentDocument;
              const page = doc.querySelector("main.pages").children[arguments[0]];
              const box = page.getBoundingClientRect();
              const ratio = box.width / page.offsetWidth;
              return {x: box.left + arguments[1] * ratio, y: box.top + arguments[2] * ratio,
                      transform: doc.querySelector("main.pages").style.transform};
            """, script_args=[held["index"], held["x"], held["y"]])
            assert abs(placed["x"] - 350) < 2 and abs(placed["y"] - 300) < 2, (key, placed)
            assert placed["transform"] == "", placed
            browser.find_element("css selector", "#zoom-reset-btn").click()
            time.sleep(0.3)

        # A trackpad's many small steps carry the size as far as the fingers travel, at
        # the rate a browser zooms its own pages by; a mouse's one large step per notch,
        # where that rate would multiply the size by e, has a step of its own.
        zoom_now = ('return Number(document.querySelector("#artifact-frame").contentDocument'
                    '.documentElement.style.getPropertyValue("--html-mcp-zoom"));')
        for delta, mode, expected in [(-10, 0, 2.718 ** 0.1), (-100, 0, 1.25), (-3, 1, 1.25)]:
            browser.execute_script("""
              const frame = document.querySelector("#artifact-frame");
              const doc = frame.contentDocument;
              const view = frame.contentWindow;
              doc.elementFromPoint(350, 300).dispatchEvent(new view.WheelEvent("wheel", {
                clientX: 350, clientY: 300, deltaY: arguments[0], deltaMode: arguments[1],
                ctrlKey: true, bubbles: true, cancelable: true}));
            """, script_args=[delta, mode])
            time.sleep(0.5)
            grew = browser.execute_script(zoom_now)
            assert abs(grew - expected) < 0.01, (delta, mode, grew, expected)
            browser.find_element("css selector", "#zoom-reset-btn").click()
            time.sleep(0.3)

        # Fingers drift on a trackpad, so the fixed point is read on every step, not kept
        # from the first: what the gesture started on follows the pointer where it goes.
        held = browser.execute_script("""
          const page = document.querySelector("#artifact-frame").contentDocument
            .elementFromPoint(350, 300).closest("section.page");
          const box = page.getBoundingClientRect();
          const ratio = box.width / page.offsetWidth;
          return {index: Array.from(page.parentElement.children).indexOf(page),
                  x: (350 - box.left) / ratio, y: (300 - box.top) / ratio};
        """)
        browser.execute_script(wheel, script_args=[350, 300, -100, 3, "ctrl"])
        browser.execute_script(wheel, script_args=[250, 340, -100, 1, "ctrl"])
        time.sleep(0.5)
        drifted = browser.execute_script("""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const page = doc.querySelector("main.pages").children[arguments[0]];
          const box = page.getBoundingClientRect();
          const ratio = box.width / page.offsetWidth;
          return {x: box.left + arguments[1] * ratio, y: box.top + arguments[2] * ratio};
        """, script_args=[held["index"], held["x"], held["y"]])
        assert abs(drifted["x"] - 250) < 2 and abs(drifted["y"] - 340) < 2, drifted
        browser.find_element("css selector", "#zoom-reset-btn").click()
        time.sleep(0.3)

        # Without the modifier a wheel is a wheel: it scrolls, and the deck keeps its size.
        rolled = browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const view = frame.contentWindow;
          const doc = frame.contentDocument;
          doc.elementFromPoint(350, 300).dispatchEvent(new view.WheelEvent("wheel", {
            clientX: 350, clientY: 300, deltaY: -100, bubbles: true, cancelable: true}));
          return doc.querySelector("main.pages").style.transform;
        """)
        time.sleep(0.4)
        assert rolled == ""
        plain = browser.execute_script(measure)
        assert abs(plain["width"] - before["width"]) < 2, plain
        assert not plain["resetShown"]

        # Over the comments the same pinch zooms the artifact, about its middle, and is
        # taken from the browser, whose own zoom would have grown the comments with it.
        over_comments = browser.execute_script("""
          const sidebar = document.querySelector("#sidebar");
          const event = new WheelEvent("wheel", {clientX: 20, clientY: 300, deltaY: -100,
            ctrlKey: true, bubbles: true, cancelable: true});
          sidebar.dispatchEvent(event);
          return event.defaultPrevented;
        """)
        assert over_comments is True
        time.sleep(0.5)
        beside = browser.execute_script(measure)
        assert beside["width"] > before["width"] * 1.2, beside
        assert beside["tabs"] == before["tabs"]
        browser.find_element("css selector", "#zoom-reset-btn").click()
        time.sleep(0.3)
        plain_over_comments = browser.execute_script("""
          const sidebar = document.querySelector("#sidebar");
          const event = new WheelEvent("wheel", {clientX: 20, clientY: 300, deltaY: -100,
            bubbles: true, cancelable: true});
          sidebar.dispatchEvent(event);
          return event.defaultPrevented;
        """)
        assert plain_over_comments is False

        # Safari sends a trackpad pinch as a gesture of its own, with the scale since it
        # began, and no wheel: the gesture drives the same zoom and is taken from the
        # browser. Played in the page's own realm, where the viewer reads its fields.
        def play_gesture(in_frame, selector, steps):
            return browser.execute_script("""
              const doc = arguments[0]
                ? document.querySelector("#artifact-frame").contentDocument : document;
              const script = doc.createElement("script");
              script.textContent = `(() => {
                const prevented = [];
                for (const [type, scale] of ${JSON.stringify(arguments[2])}) {
                  const event = new Event(type, {bubbles: true, cancelable: true});
                  event.scale = scale; event.clientX = 350; event.clientY = 300;
                  document.querySelector(${JSON.stringify(arguments[1])}).dispatchEvent(event);
                  prevented.push(event.defaultPrevented);
                }
                document.body.dataset.gesturePrevented = prevented.join(",");
              })();`;
              doc.body.appendChild(script);
              script.remove();
              return doc.body.dataset.gesturePrevented;
            """, script_args=[in_frame, selector, steps])

        prevented = play_gesture(True, "section.page",
                                 [["gesturestart", 1], ["gesturechange", 1.5], ["gesturechange", 2]])
        assert prevented == "true,true,true", prevented
        during = browser.execute_script("""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          return {transform: doc.querySelector("main.pages").style.transform,
                  zoom: doc.documentElement.style.getPropertyValue("--html-mcp-zoom")};
        """)
        assert during["transform"].startswith("translate(") and during["zoom"] == "1", during
        play_gesture(True, "section.page", [["gestureend", 2]])
        time.sleep(0.4)
        ended = browser.execute_script(zoom_now)
        assert abs(ended - 2) < 0.01, ended
        browser.find_element("css selector", "#zoom-reset-btn").click()
        time.sleep(0.3)

        # Over the comments the gesture zooms the artifact about its middle, as the wheel does.
        prevented = play_gesture(False, "#sidebar",
                                 [["gesturestart", 1], ["gesturechange", 1.5], ["gestureend", 1.5]])
        assert prevented == "true,true,true", prevented
        time.sleep(0.4)
        beside = browser.execute_script(zoom_now)
        assert abs(beside - 1.5) < 0.01, beside
        browser.find_element("css selector", "#zoom-reset-btn").click()
        time.sleep(0.3)
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("its pointer cannot be made a finger")
def test_the_artifact_stays_selectable_under_the_zoom(tmp_path: Path) -> None:
    """A long press starts with one finger landing and staying. Answering every touch to
    own the zoom gesture cancelled that touchstart, and a press that catches no words can
    start no comment: a finger that has not moved is still the reader's."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch(touch=True)
        browser.set_window_rect(width=900, height=1200)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))

        # A long press is a finger that lands and stays, with the small wobble a hand
        # always has. If anything cancels those the browser never offers a selection, and
        # the whole path from a finger to a comment is gone. A finger that travels is the
        # browser's as well: it scrolls the document itself, with its own smoothness and
        # momentum, and a pan of ours on top of it stuttered and doubled the distance.
        gestures = browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const words = doc.querySelector("#target");
          const box = words.getBoundingClientRect();
          const at = (x, y) => new view.Touch({identifier: 7, target: words,
            clientX: box.left + x, clientY: box.top + y});
          const fire = (type, touch) => {
            const event = new view.TouchEvent(type, {
              touches: touch ? [touch] : [], targetTouches: touch ? [touch] : [],
              changedTouches: [touch ?? at(20, 5)], bubbles: true, cancelable: true});
            words.dispatchEvent(event);
            return event.defaultPrevented;
          };
          const held = [fire("touchstart", at(20, 5)), fire("touchmove", at(23, 6))];
          const panned = fire("touchmove", at(120, 5));
          fire("touchend", null);
          return {held, panned};
        ''')
        assert gestures["held"] == [False, False], gestures
        assert gestures["panned"] is False, gestures

        # A press that lands on a word and settles: the selection stands and the button
        # comes out, which is the whole path from a finger to a comment.
        browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const words = doc.querySelector("#target");
          const box = words.getBoundingClientRect();
          const touch = new view.Touch({identifier: 3, target: words,
            clientX: box.left + 20, clientY: box.top + box.height / 2});
          const send = (type, touches) => words.dispatchEvent(new view.TouchEvent(type, {
            touches, targetTouches: touches, changedTouches: touches,
            bubbles: true, cancelable: true}));
          send("touchstart", [touch]);
          const selection = view.getSelection();
          selection.removeAllRanges();
          const range = doc.createRange();
          range.setStart(words.firstChild, 0);
          range.setEnd(words.firstChild, 8);
          selection.addRange(range);
          send("touchend", []);
        """)
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        assert browser.execute_script(
            'return document.querySelector("#artifact-frame").contentWindow'
            '.getSelection().toString().length') == 8
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_fitted_page_sits_evenly_on_a_phone(tmp_path: Path) -> None:
    """The fit took the window's width less a guessed margin, and on a phone the guess was
    8px where the stylesheet spends 48: the page came out 40px too wide, hung off the
    right and kept its margin only on the left. The width is measured now."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=390, height=844)      # a phone, in CSS pixels
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        sides = wait_until(lambda: browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const win = frame.contentWindow;
          const page = frame.contentDocument.querySelector("section.page");
          if (page === null) return null;
          const box = page.getBoundingClientRect();
          return {left: box.left, right: win.innerWidth - box.right, width: box.width};
        """))
        assert sides["right"] >= -1, sides                  # nothing hangs off the edge
        assert abs(sides["left"] - sides["right"]) <= 2, sides   # and it sits evenly
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_phone_gives_an_opened_comment_the_room_it_needs(tmp_path: Path) -> None:
    """Under the artifact the comments get a slice of the screen, and a thread opened there
    is usually taller than the slice: scrolling cannot show what does not fit, so the
    reader was left scrolling after every open. The panel takes the room instead."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}"
        post_json(f"{base}/artifacts/slides/comments",
                  {"anchor": {"kind": "artifact"}, "text": "A wordy one. " * 60})
        browser = launch()
        browser.set_window_rect(width=390, height=844)      # a phone: comments under the deck
        browser.navigate(base)
        wait_until(lambda: browser.execute_script(
            'return document.querySelectorAll(".cmt").length === 1'))
        browser.find_element("css selector", "#sidebar-toggle-btn").click()
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector(".layout").classList.contains("sidebar-collapsed")'))

        before = browser.execute_script(
            'return document.querySelector("#sidebar").getBoundingClientRect().height;')
        browser.execute_script('document.querySelector(".cmt-head").click();')
        time.sleep(0.4)
        shown = browser.execute_script("""
          const list = document.querySelector("#comments-list");
          const card = document.querySelector(".cmt");
          const listBox = list.getBoundingClientRect();
          const cardBox = card.getBoundingClientRect();
          return {overhang: cardBox.bottom - listBox.bottom,
                  panel: document.querySelector("#sidebar").getBoundingClientRect().height,
                  pane: document.querySelector("#artifact-pane").getBoundingClientRect().height};
        """)
        assert shown["panel"] > before + 20, shown     # the panel took the room it needed
        assert shown["overhang"] <= 2, shown           # and the whole card shows
        assert shown["pane"] > 80, shown               # the artifact is still there
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("its pointer cannot be made a finger")
def test_a_touch_screen_keeps_the_two_buttons_in_their_corners(tmp_path: Path) -> None:
    """A phone answers a long press with a bar of its own drawn over the words, so a
    comment button placed by the selection sits under it however it is placed. The comment
    action keeps the preview's top right, while Fit stays in the workspace toolbar above it."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    # A coarse pointer is what a finger is; the media query keys off it.
    browser = None
    try:
        shared.ensure()
        browser = launch(touch=True)
        browser.set_window_rect(width=900, height=1200)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        assert browser.execute_script(
            'return window.matchMedia("(pointer: coarse)").matches') is True

        # Select words low on the page: placed by the selection the button would be there,
        # which is exactly where the phone's own bar is.
        browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const words = doc.querySelector("#mathlike");
          const selection = view.getSelection();
          selection.removeAllRanges();
          const range = doc.createRange();
          range.setStart(words.firstChild, 0);
          range.setEnd(words.firstChild, 6);
          selection.addRange(range);
          doc.dispatchEvent(new view.MouseEvent("mouseup", {bubbles: true}));
        """)
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
        placed = browser.execute_script("""
          const pane = document.querySelector("#artifact-pane").getBoundingClientRect();
          const menu = document.querySelector("#selection-menu").getBoundingClientRect();
          const button = document.querySelector("#selection-comment-btn").getBoundingClientRect();
          const words = (() => {
            const frame = document.querySelector("#artifact-frame");
            const box = frame.contentWindow.getSelection().getRangeAt(0).getBoundingClientRect();
            return frame.getBoundingClientRect().top + box.top;
          })();
          const source = document.querySelector("#selection-source-btn").getBoundingClientRect();
          return {fromTop: menu.top - pane.top, menuFromRight: pane.right - menu.right,
                  commentBeforeSource: button.right <= source.left, selectionTop: words - pane.top};
        """)
        assert placed["selectionTop"] > 150, placed      # the words are well down the page
        assert placed["fromTop"] <= 12, placed           # the menu is not
        # Comment then Source, the menu holding the right corner.
        assert placed["menuFromRight"] <= 14 and placed["commentBeforeSource"], placed

        # Fit belongs to the workspace controls, outside the artifact where selections live.
        reset = browser.execute_script("""
          const pane = document.querySelector("#artifact-pane").getBoundingClientRect();
          const toolbar = document.querySelector(".workspace-toolbar").getBoundingClientRect();
          const fit = document.querySelector("#zoom-reset-btn");
          fit.classList.remove("hidden");   // it shows itself only while the artifact is zoomed
          const box = fit.getBoundingClientRect();
          return {insideToolbar: box.top >= toolbar.top && box.bottom <= toolbar.bottom,
                  abovePane: box.bottom <= pane.top};
        """)
        assert reset == {"insideToolbar": True, "abovePane": True}
        # The comments' status list draws its choice in the row's type, and the list itself
        # lies clear over it.
        assert browser.execute_script('''
          const name = getComputedStyle(document.querySelector("#comment-filter-name"));
          const list = getComputedStyle(document.querySelector("#comment-filter"));
          return [name.display, parseFloat(name.fontSize) < 14, list.opacity];
        ''') == ["block", True, "0"]
        # The view tabs sit in that bar by the thumbs button, and Source keeps the bar, with
        # no Fit, which sizes the artifact.
        assert browser.execute_script(
            'return document.querySelector("#thumbs-btn").nextElementSibling.classList.contains("view-tabs")')
        browser.execute_script('document.querySelector("[data-view=source]").click()')
        wait_until(lambda: browser.execute_script('''
          const bar = document.querySelector(".workspace-toolbar").getBoundingClientRect();
          return document.querySelector(".layout").classList.contains("view-source") && bar.height > 0
            && getComputedStyle(document.querySelector("#zoom-reset-btn")).display === "none";
        '''))
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("its pointer cannot be made a finger")
def test_a_selection_the_browser_took_over_still_brings_the_button(tmp_path: Path) -> None:
    """Holding a word hands the touch over to the browser's own selection, and the sequence
    that started it ends as a cancel: no release arrives. The button has to come from the
    selection itself, or it waits until the next pan or pinch to appear."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch(touch=True)
        browser.set_window_rect(width=900, height=1200)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))

        # A finger lands on the word and the browser makes the selection under it.
        browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const words = doc.querySelector("#mathlike");
          words.dispatchEvent(new view.PointerEvent("pointerdown", {bubbles: true, pointerType: "touch"}));
          const selection = view.getSelection();
          selection.removeAllRanges();
          const range = doc.createRange();
          range.setStart(words.firstChild, 0);
          range.setEnd(words.firstChild, 6);
          selection.addRange(range);
        """)
        time.sleep(0.4)   # long enough that a settled selection would have shown the button
        # The browser owns the touch now, so it ends the sequence rather than releasing it.
        browser.execute_script("""
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          const view = frame.contentWindow;
          const words = doc.querySelector("#mathlike");
          words.dispatchEvent(new view.PointerEvent("pointercancel", {bubbles: true, pointerType: "touch"}));
          words.dispatchEvent(new view.TouchEvent("touchcancel", {bubbles: true}));
        """)
        wait_until(lambda: browser.execute_script(
            'return !document.querySelector("#selection-menu").classList.contains("hidden")'))
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_long_svg_label_wraps_to_its_width(tmp_path: Path) -> None:
    """A label written as one sentence with data-wrap comes out as lines that fit the
    width, in the deck itself: left ragged, centred on x, justified through the spaces of
    every line but the last, balanced to even lengths. Wrapped, it stays inside the rect
    it sits on, and its lines are no collision. A label that needs more lines than
    data-max-lines allows is reported by the layout check with both counts. A bracketed
    run such as a citation stays whole on one line at every width."""
    from html_mcp_web.slides import build

    sentence = ("a sentence long enough to need several lines inside a narrow card, "
                "so that each way of breaking it can be told from the others")
    bracketed = "the load [12, 15, 18] and the moment [3, 4] set the delay"
    bracket_widths = range(96, 156, 10)
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Wrap</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Wrap">'
        '<svg id="wrapped" viewBox="0 0 1000 400" width="1000" height="400">'
        '<rect x="1" y="1" width="219" height="199" fill="none" stroke="#333"/>'
        f'<text id="left" x="12" y="30" font-size="13.5" data-wrap="196">{sentence}</text>'
        f'<text id="justify" x="262" y="30" font-size="13.5" data-wrap="196" data-align="justify">{sentence}</text>'
        f'<text id="center" x="610" y="30" font-size="13.5" data-wrap="196" data-align="center">{sentence}</text>'
        f'<text id="balance" x="762" y="30" font-size="13.5" data-wrap="196" data-align="balance">{sentence}</text>'
        f'<text id="capped" x="12" y="300" font-size="13.5" data-wrap="196" data-max-lines="2">{sentence}</text>'
        '<text id="hyphen" x="520" y="300" font-size="13.5" data-wrap="120" data-align="justify">'
        'the intermediate representation carries the leakage optimisation</text>'
        '</svg>'
        '<svg id="brackets" viewBox="0 0 1000 120" width="1000" height="120">'
        + "".join(f'<text id="bracket{width}" x="{10 + index * 165}" y="20" font-size="13.5" '
                  f'data-wrap="{width}">{bracketed}</text>' for index, width in enumerate(bracket_widths))
        + '</svg></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script(
            f'return document.querySelectorAll("text[data-lines]").length === {6 + len(bracket_widths)}'))

        def read_back(lines):
            # A word broken across lines keeps its hyphen on the first of them, so the
            # sentence comes back by dropping that hyphen instead of adding a space.
            words = [line["text"] for line in lines]
            return "".join(word[:-1] if word.endswith("-") else word + " " for word in words).strip()

        seen = browser.execute_script("""
// A line's width is where its letters are set, from its first one's start to its last one's
// end: Safari's getComputedTextLength() leaves out the word-spacing it draws a justified line
// with, so a line it drew 196px wide read 166px.
const setWidth = (line) => {
  const count = line.getNumberOfChars();
  return count ? line.getEndPositionOfChar(count - 1).x - line.getStartPositionOfChar(0).x : 0;
};
const lines = (id) => Array.from(document.querySelectorAll(`#${id} tspan`)).map((line) => ({
  x: line.getAttribute("x"), dy: Number(line.getAttribute("dy")), width: setWidth(line),
  spacing: line.getAttribute("word-spacing"), text: line.textContent}));
// Where the letters are set, from the first one's start to the furthest end: the box of their
// ink is the font's, and a Mac's system face draws an "a" a little left of where it is set.
const span = (id) => {
  const text = document.getElementById(id);
  const at = Array.from({length: text.getNumberOfChars()}, (_, index) => index);
  return [Math.min(...at.map((index) => text.getStartPositionOfChar(index).x)),
          Math.max(...at.map((index) => text.getEndPositionOfChar(index).x))];
};
return {left: lines("left"), justify: lines("justify"), center: lines("center"), balance: lines("balance"),
        hyphen: lines("hyphen"), brackets: arguments[0].map(lines),
        anchor: getComputedStyle(document.getElementById("center")).textAnchor,
        centerSpan: span("center"), leftSpan: span("left"),
        capped: document.getElementById("capped").dataset.lines};
""", script_args=[[f"bracket{width}" for width in bracket_widths]])
        left = seen["left"]
        assert len(left) >= 3, left
        # Every line fits the width, starts at x, and steps down by the line height; the
        # words, read back in order, are the sentence.
        for lines in (left, seen["justify"], seen["balance"]):
            assert all(line["width"] <= 196.5 for line in lines), lines
            assert read_back(lines) == sentence
            assert [line["x"] for line in lines] == [lines[0]["x"]] * len(lines)
            assert lines[0]["dy"] == 0 and all(abs(line["dy"] - 1.35 * 13.5) < 0.01 for line in lines[1:])
        assert seen["leftSpan"][0] >= 12 and seen["leftSpan"][1] <= 208.5, seen["leftSpan"]
        assert all(line["spacing"] is None for line in left)
        # Justify: every line but the last is widened to the full width through its spaces.
        justify = seen["justify"]
        assert all(abs(line["width"] - 196) < 1 and line["spacing"] is not None for line in justify[:-1]), justify
        assert justify[-1]["spacing"] is None
        # Center: the anchor is the middle, so the block sits around x.
        assert seen["anchor"] == "middle"
        assert all(line["x"] == "610" for line in seen["center"])
        assert abs((seen["centerSpan"][0] + seen["centerSpan"][1]) / 2 - 610) < 1, seen["centerSpan"]
        # Balance: as many lines as left, their lengths closer together.
        balance = seen["balance"]
        spread = lambda lines: max(line["width"] for line in lines) - min(line["width"] for line in lines)
        assert len(balance) == len(left)
        assert spread(balance) < spread(left), (balance, left)
        # No line is a stub: every line of balance, and every line of justify but the
        # last, holds at least six tenths of their mean, a justified line's widened
        # spaces taken out again.
        natural = lambda line: line["width"] - float(line["spacing"] or 0) * line["text"].count(" ")
        for lines in (balance, justify[:-1]):
            widths = [natural(line) for line in lines]
            assert min(widths) >= 0.6 * sum(widths) / len(widths), lines
        assert seen["capped"] == str(len(left))
        # TeX's algorithm breaks a word at a hyphenation point when that spares the lines
        # around it: in a column this narrow, without it a line of two words would have to
        # open its spaces several times their width.
        hyphen = seen["hyphen"]
        assert any(line["text"].endswith("-") for line in hyphen), hyphen
        assert read_back(hyphen) == "the intermediate representation carries the leakage optimisation"
        assert all(line["width"] <= 120.5 for line in hyphen), hyphen
        # A bracketed run is never broken across lines or hyphenated inside.
        for width, lines in zip(bracket_widths, seen["brackets"], strict=True):
            assert len(lines) >= 2 and read_back(lines) == bracketed, (width, lines)
            assert all(line["text"].count("[") == line["text"].count("]") for line in lines), (width, lines)

        # The review server's layout check: the wrapped label on the rect is inside it, its
        # lines are no collision, and the capped label is reported with both counts.
        state = wait_until(lambda: (
            get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["slides"]
            if get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["slides"]["layout_check"]["checked_revision"]
            == get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["slides"]["revision"] else None),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        errors = [error for error in state["layout_check"]["errors"] if "svg#wrapped" in error]
        assert len(errors) == 1, state["layout_check"]["errors"]
        assert re.search(
            rf'^page 2 <svg#wrapped> label "a sentence long enough to need" needs {len(left)} lines, box allows 2 ',
            errors[0]), errors
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_the_resolved_and_mixed_views_lead_with_the_latest(tmp_path: Path) -> None:
    """The open view keeps the order the comments were written in, the order the page they
    sit on reads in. The resolved view leads with the comment closed last, the one the
    reader has just closed. The mixed view leads with the comment written last, which is
    not the one touched last: closing a comment touches it."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")

    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}/artifacts/slides"
        written = []
        for word in ("first", "second", "third"):
            written.append(post_json(f"{base}/comments", {"anchor": {"kind": "artifact"}, "text": word})["id"])
        # The first is resolved last of all, so it is the comment closed most recently
        # while being the one written first. That tells the orders apart: by when it was
        # closed it leads the resolved view, and by when it was written it trails the mixed.
        post_json(f"{base}/comments/status", {"ids": [written[1]], "status": "resolved"})
        post_json(f"{base}/comments/status", {"ids": [written[0]], "status": "resolved"})

        browser = launch()
        browser.navigate(f"http://127.0.0.1:{port}")

        def shown(status, count):
            # The view is asked for and then waited for by its size, since the cards of the
            # view before it stand until the new ones arrive.
            browser.execute_script(f"""
              const filter = document.querySelector("#comment-filter");
              filter.value = "{status}";
              filter.dispatchEvent(new Event("change", {{bubbles: true}}));
            """)
            return wait_until(lambda: browser.execute_script(
                'const ids = Array.from(document.querySelectorAll("[data-comment-id]"))'
                '  .map((card) => card.dataset.commentId);'
                f'return ids.length === {count} ? ids : null;'))

        # Written first, second, third; resolved second, then first.
        assert shown("open", 1) == [written[2]]
        assert shown("resolved", 2) == [written[0], written[1]]
        # The third was written last and never touched again, so it leads the mixed view
        # over two comments that were resolved after it was written.
        assert shown("all", 3) == [written[2], written[1], written[0]]
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_archived_threads_have_their_own_view_and_picked_archive_action(tmp_path: Path) -> None:
    """Archive is the third visible status: its view lists kept threads apart, and the
    archive-box action moves only picked threads there."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")

    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}/artifacts/slides"
        kept = post_json(f"{base}/comments", {"anchor": {"kind": "artifact"}, "text": "keep me"})["id"]
        working = post_json(f"{base}/comments", {"anchor": {"kind": "artifact"}, "text": "work on me"})["id"]
        untouched = post_json(f"{base}/comments", {"anchor": {"kind": "artifact"}, "text": "leave me"})["id"]
        post_json(f"{base}/comments/status", {"ids": [kept], "status": "archived"})

        browser = launch()
        browser.navigate(f"http://127.0.0.1:{port}")

        def shown(status, expected):
            # The view is asked for and then waited for by its content: the cards of the
            # view before it stand until the new ones arrive, and both views may hold one.
            browser.execute_script(f"""
              const filter = document.querySelector("#comment-filter");
              filter.value = "{status}";
              filter.dispatchEvent(new Event("change", {{bubbles: true}}));
            """)
            return wait_until(lambda: browser.execute_script(
                'const ids = Array.from(document.querySelectorAll("[data-comment-id]"))'
                '  .map((card) => card.dataset.commentId);'
                f'return JSON.stringify([...ids].sort()) === {json.dumps(json.dumps(sorted(expected), separators=(",", ":")))} ? ids : null;'))

        options = browser.execute_script(
            'return Array.from(document.querySelectorAll("#comment-filter option")).map((o) => o.value);')
        assert options == ["open", "unanswered", "archived", "resolved", "all"]
        labels = browser.execute_script(
            'return Array.from(document.querySelectorAll("#comment-filter option")).map((o) => o.textContent);')
        assert labels == ["open", "unanswered", "archived", "resolved", "all"]
        assert shown("open", [working, untouched]) == [working, untouched]
        assert shown("archived", [kept]) == [kept]
        browser.execute_script(f'document.querySelector("[data-comment-id=\'{kept}\'] .cmt-head").click();')
        wait_until(lambda: browser.execute_script(
            f'const card = document.querySelector("[data-comment-id=\'{kept}\']");'
            'return card.querySelector(".cmt-actions") ? true : null;'))
        assert browser.execute_script(
            f'const card = document.querySelector("[data-comment-id=\'{kept}\']");'
            'return [card.querySelector(".cmt-status").textContent,'
            '  Array.from(card.querySelectorAll(".cmt-actions button")).map((b) => b.textContent)];'
        ) == ["[archived]", ["Reply", "Reopen", "Resolve", "Delete"]]

        # An open card calls the action Archive, and the archive-box button moves only the
        # picked thread while leaving the other open thread alone.
        assert shown("open", [working, untouched]) == [working, untouched]
        browser.execute_script(f'document.querySelector("[data-comment-id=\'{working}\'] .cmt-head").click();')
        assert wait_until(lambda: browser.execute_script(
            f'const card = document.querySelector("[data-comment-id=\'{working}\']");'
            'return Array.from(card.querySelectorAll(".cmt-actions button"))'
            '  .map((b) => b.textContent).includes("Archive") || null;'))
        browser.execute_script(
            f'document.querySelector("[data-comment-id=\'{working}\'] .comment-pick").click();')
        assert browser.execute_script(
            'const button = document.querySelector("#archive-picked-btn");'
            'return [button.disabled, button.getAttribute("aria-label"), button.title];'
        ) == [False, "Archive 1", "Archive the selected comments"]
        browser.find_element("css selector", "#archive-picked-btn").click()
        wait_until(lambda: get_json(f"{base}/comments/{working}")["status"] == "archived" or None)
        wait_until(lambda: browser.execute_script(
            f'return document.querySelectorAll("[data-comment-id]").length === 1'
            f' && document.querySelector("[data-comment-id=\'{untouched}\']") ? true : null;'))
        assert get_json(f"{base}/comments/{untouched}")["status"] == "open"
        assert set(shown("archived", [working, kept])) == {working, kept}
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@pytest.mark.skipif(not Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf").is_file(),
                    reason="a wide face to arrive late is needed")
def test_a_label_is_broken_again_when_its_face_arrives_late(tmp_path: Path) -> None:
    """A reviewer saw a label broken with a narrower face's widths while the deck's face
    was drawn, so its first line ran past the drawing's edge: no break ran after that face
    arrived. Here the face arrives after the page has loaded and after fonts.ready, and the
    label is broken again with the face it is now drawn in, every line inside its width."""
    import base64

    from html_mcp_web.slides import build

    sentence = "one two three four five six seven eight nine ten eleven twelve"
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Late</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Late">'
        '<svg viewBox="0 0 1000 400" width="1000" height="400">'
        f'<text id="late" x="12" y="30" font-size="16" data-wrap="160">{sentence}</text>'
        '</svg></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    # The deck's face, as a skin names it, comes after the page has loaded.
    html.write_text(html.read_text(encoding="utf-8").replace(
        "</head>", "<style>:root { --font: 'Late Face', 'DejaVu Serif'; }</style></head>", 1), encoding="utf-8")
    face = base64.b64encode(Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf").read_bytes()).decode()

    browser = None
    lines = """return Array.from(document.querySelectorAll("#late tspan"))
                .map((line) => [line.textContent, line.getComputedTextLength()]);"""
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script(
            'return document.fonts.status === "loaded" && document.getElementById("late").dataset.lines'))
        before = browser.execute_script(lines)
        assert all(width <= 160.5 for _, width in before), before
        # The wide face arrives now, long after the page and fonts.ready.
        browser.execute_script(f"""
          const face = new FontFace("Late Face", "url(data:font/ttf;base64,{face})");
          document.fonts.add(face);
          face.load();
        """)
        wait_until(lambda: browser.execute_script(
            'return Array.from(document.fonts).some((f) => f.family.includes("Late Face") && f.status === "loaded")'))
        after = wait_until(lambda: (lambda now: now if len(now) > len(before) else None)(browser.execute_script(lines)))
        assert all(width <= 160.5 for _, width in after), after
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_label_given_a_box_takes_the_size_the_box_holds(tmp_path: Path) -> None:
    """data-fit names a box, and the deck chooses the size as well: the largest in the
    range whose lines stay inside the box's height and read tight. Cards of a row then
    fill their boxes whatever their sentences are, instead of a short one gaping between
    the words at one fixed size. A label no size sets tight is drawn at the largest size
    the box holds and reported as loose; one the box holds at no size is drawn at the
    smallest and reported as not fitting."""
    from html_mcp_web.slides import build

    # One line in any face at the largest size, so whether its spaces open past the
    # doubling never turns on where a host's face breaks it.
    short = "a few words"
    long_words = ("a card whose sentence keeps going for long enough to want four or five "
                  "lines of its own inside the very same box")
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Fit</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Fit">'
        '<svg id="fitted" viewBox="0 0 1000 300" width="1000" height="300">'
        f'<text id="short" x="10" y="30" data-fit="188x80" data-align="justify" data-fit-range="9 15">{short}</text>'
        f'<text id="long" x="260" y="30" data-fit="188x80" data-align="justify" data-fit-range="9 15">{long_words}</text>'
        '<text id="loose" x="510" y="30" data-fit="188x80" data-align="justify" data-fit-range="9 15"'
        f' data-fit-stretch="1.02">{long_words}</text>'
        '<text id="cramped" x="760" y="30" data-fit="100x40" data-align="justify"'
        f' data-fit-range="12 14">{long_words}</text>'
        '</svg></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script(
            'return document.querySelectorAll("text[data-fit-size]").length === 4'))
        seen = browser.execute_script("""
const naturalSpace = (text) => {
  // A space inside a justified line has already been widened, so the natural one is
  // measured on a label of its own at the same size.
  const probe = document.createElementNS("http://www.w3.org/2000/svg", "text");
  probe.setAttribute("x", "-1000");
  probe.setAttribute("y", "-1000");
  probe.style.fontSize = getComputedStyle(text).fontSize;
  probe.textContent = "a a";
  text.ownerSVGElement.appendChild(probe);
  const width = probe.getSubStringLength(1, 1);
  probe.remove();
  return width;
};
const read = (id) => {
  const text = document.getElementById(id);
  const space = naturalSpace(text);
  const lines = Array.from(text.children).map((line) => ({
    added: Number(line.getAttribute("word-spacing") || 0) / space,
    width: line.getComputedTextLength(),
  }));
  return {size: Number(text.dataset.fitSize), fits: text.dataset.fits || "yes", lines};
};
return {short: read("short"), long: read("long"), loose: read("loose"), cramped: read("cramped")};
""")
        for name in ("short", "long", "loose"):
            card = seen[name]
            assert 9 <= card["size"] <= 15, (name, card)
            # The lines stay inside the box, and no line runs past its width.
            assert len(card["lines"]) * 1.35 * card["size"] <= 80.001, (name, card)
            assert all(line["width"] <= 188.5 for line in card["lines"]), (name, card)
        # The shorter sentence takes the larger size: each card fills the box it was given.
        assert seen["short"]["size"] > seen["long"]["size"], seen
        # The stretch is reported, not chosen for, so it moves the word but not the size:
        # the same sentence under a stretch nothing can meet is set at the same size.
        assert seen["loose"]["size"] == seen["long"]["size"], seen
        # What the words mean: a label that says nothing keeps every space inside the
        # doubling it is allowed by default, and one that says loose has a line past the
        # stretch it was given.
        assert seen["short"]["fits"] == "yes", seen["short"]
        assert all(line["added"] <= 1 for line in seen["short"]["lines"][:-1]), seen["short"]
        assert seen["loose"]["fits"] == "loose", seen["loose"]
        assert any(line["added"] > 0.02 for line in seen["loose"]["lines"][:-1]), seen["loose"]
        assert seen["cramped"]["fits"] == "no", seen["cramped"]
        # A box that holds the sentence at no size in the range keeps the smallest.
        assert seen["cramped"]["size"] == 12, seen
        assert len(seen["cramped"]["lines"]) * 1.35 * 12 > 40, seen["cramped"]

        state = wait_until(lambda: (
            get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["slides"]
            if get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["slides"]["layout_check"]["checked_revision"]
            == get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["slides"]["revision"] else None),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        errors = [error for error in state["layout_check"]["errors"] if "svg#fitted" in error]
        assert any(f'is loose in 188x80 at {seen["loose"]["size"]}px' in error for error in errors), errors
        assert any("does not fit 100x40 at 12px" in error for error in errors), errors
        assert not any(f'"{short}"' in error for error in errors), errors
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_comment_whose_text_is_gone_keeps_its_place(tmp_path: Path) -> None:
    """Editing away the sentence a comment quotes leaves the comment with nothing to sit
    on, and it says so. It still knows where it was written, though: the page draws a
    dashed mark around the block it was written in, and opening the card goes there."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html("A sentence to be rewritten."), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}"
        browser = launch()
        browser.navigate(base)
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        anchor = wait_until(lambda: browser.execute_script("""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const node = doc.querySelector("#target")?.firstChild;
          if (!node) return null;
          const path = [];
          for (let current = node; current !== doc.body; current = current.parentNode) {
            path.push(Array.prototype.indexOf.call(current.parentNode.childNodes, current));
          }
          path.reverse();
          return {path, text: node.nodeValue};
        """))
        digest = get_json(f"{base}/state")["artifacts"]["slides"]["artifact_digest"]
        comment = post_json(f"{base}/artifacts/slides/comments", {
            "anchor": {"kind": "text", "quote": anchor["text"], "prefix": "", "suffix": "",
                       "start": {"path": anchor["path"], "offset": 0},
                       "end": {"path": anchor["path"], "offset": len(anchor["text"])},
                       "artifact_digest": digest},
            "text": "About this sentence",
        })
        wait_until(lambda: browser.execute_script("""
          return document.querySelector("#artifact-frame").contentDocument
            .querySelectorAll(".html-mcp-highlight").length > 0;
        """))

        # The sentence is rewritten, so the comment has nothing left to sit on.
        slides.write_text(slides_html("Something else entirely now."), encoding="utf-8")
        wait_until(lambda: browser.execute_script(
            'return !!document.querySelector(".stale")'))
        marks = wait_until(lambda: browser.execute_script(f"""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const lost = doc.querySelector('.html-mcp-lost[data-comment-id="{comment["id"]}"]');
          if (lost === null) return null;
          const box = lost.getBoundingClientRect();
          return {{highlights: doc.querySelectorAll(".html-mcp-highlight").length,
                   width: Math.round(box.width), height: Math.round(box.height),
                   badge: doc.querySelector(".html-mcp-highlight-badge.lost")?.textContent}};
        """))
        # Nothing is drawn over the text any more, and the mark stands where it was written.
        assert marks["highlights"] == 0, marks
        assert marks["width"] > 0 and marks["height"] > 0, marks
        assert marks["badge"] == "1", marks
        assert browser.execute_script(
            'return document.querySelector(".stale").title.length > 0')

        # Opening the card goes to the mark: it is in view afterwards, and it was not before.
        browser.execute_script("""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          doc.defaultView.scrollTo(0, doc.body.scrollHeight);
        """)
        time.sleep(0.3)
        before = browser.execute_script(f"""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const box = doc.querySelector('.html-mcp-lost[data-comment-id="{comment["id"]}"]').getBoundingClientRect();
          return box.bottom > 0 && box.top < doc.defaultView.innerHeight;
        """)
        browser.execute_script(
            f"""document.querySelector('[data-comment-id="{comment["id"]}"] .cmt-head').click();""")
        seen = wait_until(lambda: browser.execute_script(f"""
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const box = doc.querySelector('.html-mcp-lost[data-comment-id="{comment["id"]}"]').getBoundingClientRect();
          return (box.bottom > 0 && box.top < doc.defaultView.innerHeight) ? true : null;
        """))
        assert before is False, "the mark was already in view, so the jump proves nothing"
        assert seen is True
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_svg_labels_are_laid_out_in_the_drawings_own_units(tmp_path: Path) -> None:
    """Chrome shapes an svg label's letters at the size they will appear on screen, and
    reads that size again only when the label's own style changes. A page drawn at another
    scale changes the page's transform, not the label's style, so the letters stayed at the
    old scale while the boxes around them moved. Geometric precision lays the letters out
    in the drawing's own units instead, and the deck asks for it on every svg label."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Scale</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Drawing">'
        '<svg id="drawn" viewBox="0 0 400 120" width="400" height="120">'
        '<rect x="10" y="10" width="200" height="40" fill="none" stroke="#333"/>'
        '<text id="label" x="14" y="36" font-size="14">a label on a box</text>'
        '</svg></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script('return !!document.getElementById("label")'))
        assert browser.execute_script(
            'return getComputedStyle(document.getElementById("label")).textRendering'
        ).lower() == "geometricprecision"
        # The letters keep their place in the drawing when the page is drawn larger: the
        # label's width in the drawing's own units is the same at both scales.
        widths = browser.execute_script("""
          const label = document.getElementById("label");
          const page = document.querySelector("section.page");
          const seen = [];
          for (const scale of [1, 2.5]) {
            page.style.transform = `scale(${scale})`;
            page.getBoundingClientRect();
            seen.push(Math.round(label.getComputedTextLength() * 100) / 100);
          }
          page.style.transform = "";
          return seen;
        """)
        assert widths[0] == widths[1], widths
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_short_last_line_is_a_fault_on_a_slide_and_a_page(tmp_path: Path) -> None:
    """A block whose last line holds a few words wastes a line the page needed, on a slide
    and in a report's columns alike. A report paragraph cut at the foot of a column is
    judged by the part that ends it in the next column, with the lines before it."""
    page = (
        '<!doctype html><html><head><meta charset="utf-8"><title>Tail</title></head><body>'
        '<main class="pages"><section class="page" style="width: 700px; height: 400px">'
        '<div data-layout-guard style="width: 600px; height: 380px; font: 16px sans-serif">'
        "<p>A paragraph whose last line holds two characters and nothing else, so that a slide "
        "counts the line as wasted while a page reads it as the end of a paragraph:<br>ok.</p>"
        "</div></section></main></body></html>"
    )
    long = "A paragraph that runs on past the foot of its column and into the next one, " * 3
    paper = (
        '<!doctype html><html><head><meta charset="utf-8"><title>Tail</title></head><body>'
        '<main class="pages"><section class="page" style="width: 700px; height: 400px">'
        '<div class="columns" style="display: grid; grid-template-columns: 300px 300px; gap: 20px; font: 16px sans-serif">'
        f'<div class="column" data-layout-guard style="height: 380px"><p>{long}<br>ok.</p>'
        f'<p class="split" style="text-align: justify; text-align-last: justify">{long}</p></div>'
        '<div class="column" data-layout-guard style="height: 380px"><p class="cont">its end.</p>'
        f'<p>{long}and its last line is long enough to stand.</p></div>'
        "</div></section></main></body></html>"
    )
    (tmp_path / "deck.html").write_text(page, encoding="utf-8")
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "paper.html").write_text(paper, encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {
            "deck": {"layout": "slides", "main": "deck.html"},
            "paper": {"layout": "report", "main": "paper/paper.html"},
        },
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()

        def checked():
            state = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]
            done = {name: artifact for name, artifact in state.items()
                    if artifact["layout_check"]["checked_revision"] == artifact["revision"]}
            return done if len(done) == 2 else None

        # With no review page open, the server runs the check itself, one artifact at a time.
        seen = wait_until(checked, timeout=2 * LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        tails = {name: [error for error in artifact["layout_check"]["errors"] if "wastes its last line" in error]
                 for name, artifact in seen.items()}
        assert len(tails["deck"]) == 1, seen["deck"]["layout_check"]["errors"]
        assert len(tails["paper"]) == 2, seen["paper"]["layout_check"]["errors"]
        assert '"ok."' in tails["paper"][0] and '"its end."' in tails["paper"][1], tails["paper"]
    finally:
        shared.stop()


@needs_browser
def test_a_report_head_keeps_its_text_and_a_word_space_stays_narrow(tmp_path: Path) -> None:
    """In a report, a head left at a column's foot without two lines of its text is a
    fault, and so is a justified line that opens a word space past two thirds of the
    text's size, named with the line it opens. A head followed by its text is not."""
    words = "Every column of the paper carries text that runs on to the next column, "
    paper = (
        '<!doctype html><html><head><meta charset="utf-8"><title>Heads</title></head><body>'
        '<main class="pages"><section class="page" style="width: 700px; height: 400px">'
        '<div class="columns" style="display: grid; grid-template-columns: 300px 300px; gap: 20px; font: 12px serif">'
        f'<div class="column" data-layout-guard style="height: 380px"><h3>Kept head</h3><p>{words * 3}</p>'
        '<h2>Lonely head</h2></div>'
        '<div class="column" data-layout-guard style="height: 380px">'
        f'<p style="text-align: justify; word-spacing: 14px">{words * 3}</p></div>'
        "</div></section></main></body></html>"
    )
    (tmp_path / "paper.html").write_text(paper, encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"paper": {"layout": "report", "main": "paper.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()

        def checked():
            artifact = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["paper"]
            return artifact if artifact["layout_check"]["checked_revision"] == artifact["revision"] else None

        errors = wait_until(checked, timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)["layout_check"]["errors"]
        heads = [error for error in errors if "stands at the foot" in error]
        spaces = [error for error in errors if "opens a word space" in error]
        assert len(heads) == 1 and '"Lonely head"' in heads[0], errors
        assert len(spaces) == 1 and '"Every column of the pape' in spaces[0] and "on the line" in spaces[0], errors
    finally:
        shared.stop()


@needs_browser
def test_a_page_left_open_across_a_code_change_reloads_itself(tmp_path: Path, monkeypatch) -> None:
    """A page keeps the modules it loaded however the server changes under it, and the
    server runs no check of its own while a page is connected. So a page left open across
    a restart on newer code went on checking a deck with the rules from before. The page
    is stamped with the tag of the code it was built with, every state carries the tag
    being served, and the page reloads on the first state that names another."""
    from html_mcp_web.server import HtmlReviewServer

    # Newer code is played by the tag alone: touching a static file would hand every other
    # review page served from this checkout, in tests running beside this one, a reload.
    served = {"tag": None}
    real_tag = HtmlReviewServer.static_tag
    monkeypatch.setattr(HtmlReviewServer, "static_tag", lambda self: served["tag"] or real_tag(self))

    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        stamped = browser.execute_script(
            'return document.querySelector(\'meta[name="html-mcp-static"]\').content')
        assert stamped == get_json(f"http://127.0.0.1:{port}/state")["static"]
        browser.execute_script('document.body.dataset.sameLoad = "yes";')
        # The reader is partway down the deck. The reload once put them back at the top.
        frame_window = 'document.querySelector("#artifact-frame")?.contentWindow'
        browser.execute_script(f'{frame_window}.scrollTo(0, 400);')
        read_at = wait_until(lambda: browser.execute_script(
            f'const win = {frame_window}; return win && win.scrollY > 300 ? win.scrollY : null;'))

        # The code moves on: the server serves another tag than the page's. A change to the
        # deck then reaches the page as a state carrying the new tag.
        served["tag"] = f"v{int(stamped[1:]) + 1}"
        assert get_json(f"http://127.0.0.1:{port}/state")["static"] != stamped
        slides.write_text(slides_html("Another sentence."), encoding="utf-8")
        reloaded = wait_until(lambda: browser.execute_script(
            'const meta = document.querySelector(\'meta[name="html-mcp-static"]\');'
            'return meta && document.body.dataset.sameLoad !== "yes" ? meta.content : null;'))
        assert reloaded == get_json(f"http://127.0.0.1:{port}/state")["static"]
        assert reloaded != stamped
        # The reloaded page shows the deck where the reader left it.
        restored = wait_until(lambda: browser.execute_script(
            f'const win = {frame_window}; return win && win.scrollY > 0 ? win.scrollY : null;'))
        assert abs(restored - read_at) <= 2

        # The reader's own refresh keeps the place too.
        browser.execute_script('document.body.dataset.sameLoad = "yes";')
        browser.refresh()
        wait_until(lambda: browser.execute_script(
            'return document.body.dataset.sameLoad !== "yes"'
            ' && document.querySelector("#artifact-status")?.textContent === "ready"'),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        refreshed = wait_until(lambda: browser.execute_script(
            f'const win = {frame_window}; return win && win.scrollY > 0 ? win.scrollY : null;'))
        assert abs(refreshed - read_at) <= 2

        # A page sent out of sight keeps the place too when it comes back reloaded with
        # nothing saved on the way out, as a tab the browser discarded to free memory does:
        # the discarded page runs no pagehide.
        browser.out_of_sight(True)
        wait_until(lambda: browser.execute_script('return document.visibilityState === "hidden"'))
        browser.execute_script('Storage.prototype.setItem = () => {};'
                               'document.body.dataset.sameLoad = "yes";')
        browser.refresh()
        browser.out_of_sight(False)
        wait_until(lambda: browser.execute_script(
            'return document.body.dataset.sameLoad !== "yes"'
            ' && document.querySelector("#artifact-status")?.textContent === "ready"'),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        returned = wait_until(lambda: browser.execute_script(
            f'const win = {frame_window}; return win && win.scrollY > 0 ? win.scrollY : null;'))
        assert abs(returned - read_at) <= 2
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_an_edit_replaces_the_deck_with_no_blank_and_no_jump(tmp_path: Path) -> None:
    """Each edit loaded the new revision into the frame on screen, so the deck went blank
    while the document loaded and then showed its first page until the scroll was put back.
    The revision now loads in a frame under the one on screen, which stays in view until the
    new document is set up at the reader's place. Every frame drawn during the edit shows a
    loaded deck at the reader's place, and afterwards one frame holds the new revision."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        # The preview column is open too, and the drawn place of its first preview is held, read
        # once its document has loaded as the samples below require: read before, on a loaded
        # runner, it was a place the column then left.
        deck_scale = ('return document.querySelector("#artifact-frame").contentDocument'
                      '.documentElement.style.getPropertyValue("--html-mcp-page-scale");')
        wide_scale = browser.execute_script(deck_scale)
        browser.execute_script('document.querySelector("#thumbs-btn").click();')
        previews_at = wait_until(lambda: browser.execute_script(
            'const doc = document.querySelector("#thumbs-frame").contentDocument;'
            'const page = doc?.readyState === "complete" && doc.fonts.status === "loaded"'
            ' ? doc.querySelector("section.page") : null;'
            'return page ? page.getBoundingClientRect().top + 0.001 : null;'))
        # The reader's place is taken once the deck is drawn at the width the column leaves it,
        # which its frame's resize sets. A runner slow to draw delivered the resize after the
        # scroll below, and the deck, kept at the place on its page, scrolled to another offset.
        wait_until(lambda: browser.execute_script(deck_scale) != wide_scale)
        # The reader is halfway along the distance the deck scrolls, which the viewport sets:
        # with the column open the deck is about 1120px tall, and a fixed 400px lay past its
        # end in a 1000px viewport.
        frame_window = 'document.querySelector("#artifact-frame")?.contentWindow'
        browser.execute_script(f'const win = {frame_window};'
                               ' win.scrollTo(0, (win.document.scrollingElement.scrollHeight - win.innerHeight) / 2);')
        read_at = wait_until(lambda: browser.execute_script(
            f'const win = {frame_window}; return win && win.scrollY > 0 ? win.scrollY : null;'))
        # Every animation frame of the review page records, for the deck and for the column,
        # the frame on top: whether it shows a loaded deck, and where, and whether the deck is
        # the edited one.
        browser.execute_script("""
          window.drawn = [];
          window.sampling = true;
          const z = (frame) => Number(getComputedStyle(frame).zIndex) || 0;
          const onTop = (frames) => frames.slice()
            .sort((a, b) => z(b) - z(a) || frames.indexOf(b) - frames.indexOf(a))[0];
          const shows = (doc) => doc !== null && doc.URL !== "about:blank" && doc.readyState === "complete"
            && doc.querySelector("section.page") !== null;
          const tick = () => {
            const deck = onTop(Array.from(document.querySelectorAll(".artifact-frame")));
            const column = onTop(Array.from(document.querySelectorAll("#thumbs-pane iframe")));
            window.drawn.push({loaded: shows(deck.contentDocument), y: deck.contentWindow.scrollY,
                               edited: deck.contentDocument?.querySelector("#target")?.textContent === "Edited sentence.",
                               previews: shows(column.contentDocument),
                               previewY: shows(column.contentDocument)
                                 ? column.contentDocument.querySelector("section.page").getBoundingClientRect().top : null});
            if (window.sampling) requestAnimationFrame(tick);
          };
          requestAnimationFrame(tick);
        """, sandbox=None)
        wait_until(lambda: browser.execute_script("return window.drawn.length > 0;", sandbox=None))
        built = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["slides"]["revision"]
        slides.write_text(slides_html("Edited sentence."), encoding="utf-8")
        wait_until(lambda: browser.execute_script(
            'const frame = document.querySelector("#artifact-frame");'
            'return document.querySelectorAll(".artifact-frame").length === 1'
            ' && frame.contentDocument.querySelector("#target")?.textContent === "Edited sentence."'
            ' && window.drawn.some((sample) => sample.edited);', sandbox=None))
        assert get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["slides"]["revision"] != built
        drawn = browser.execute_script("window.sampling = false; return window.drawn;", sandbox=None)
        # The samples run from a frame drawn before the edit to one drawn after it, so every
        # frame drawn while it was set up is among them, however few a slow runner drew.
        assert not drawn[0]["edited"] and drawn[-1]["edited"], drawn
        assert all(sample["loaded"] and abs(sample["y"] - read_at) <= 2 for sample in drawn), [
            sample for sample in drawn if not sample["loaded"] or abs(sample["y"] - read_at) > 2]
        assert all(sample["previews"] and abs(sample["previewY"] - previews_at) <= 2 for sample in drawn), [
            sample for sample in drawn if not sample["previews"] or abs(sample["previewY"] - previews_at) > 2]
        assert browser.execute_script('return document.querySelectorAll("#thumbs-pane iframe").length') == 1
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_an_edit_changes_only_its_page_and_sets_it_up(tmp_path: Path) -> None:
    """Each edit loaded the whole deck again, in the deck and in the column, and parsing and
    setting up every page held the review page, scrolling included, for seconds. The pages
    an edit changed are now put in place of the old ones in the documents on screen, and set
    up by the deck's own scripts: the formula is drawn and the label broken into lines on the
    new page, the reader stays where they were, and a comment on another page keeps its
    highlight. A change outside the pages loads the document whole."""
    from html_mcp_web.slides import build

    def content(text: str, title: str = "Deck") -> str:
        return (
            f'<!doctype html>\n<meta charset="utf-8">\n<title>{title}</title>\n'
            '<body data-author="A" data-meta="B">\n'
            '<section data-title="First"><p>First page.</p></section>\n'
            f'<section data-title="Second"><p id="target">{text}</p><p>Area $x^2$ grows.</p>'
            '<svg width="300" height="120" viewBox="0 0 300 120"><text id="label" x="4" y="20" font-size="14"'
            ' data-wrap="120">a sentence long enough to take several lines</text></svg></section>\n'
            '<section data-title="Third"><p id="noted">Third page words.</p></section>\n'
            "</body>\n")

    skin = Path(__file__).resolve().parents[1] / "templates" / "neutral-slides"
    source = tmp_path / "content.html"
    slides = tmp_path / "slides.html"
    source.write_text(content("Before"), encoding="utf-8")
    build(source, slides, skin)
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}"
        browser = launch()
        browser.navigate(base)
        wait_until(lambda: browser.execute_script(
            'const doc = document.querySelector("#artifact-frame")?.contentDocument;'
            'return doc?.readyState === "complete" && !!doc.querySelector("#target");'))
        browser.execute_script('document.querySelector("#thumbs-btn").click();')
        wait_until(lambda: browser.execute_script(
            'const doc = document.querySelector("#thumbs-frame").contentDocument;'
            'return doc?.readyState === "complete" && !!doc.querySelector("#target");'))
        # A comment on the third page's words.
        anchor = browser.execute_script('''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const node = doc.querySelector("#noted").firstChild;
          const path = [];
          for (let current = node; current !== doc.body; current = current.parentNode) {
            path.push(Array.prototype.indexOf.call(current.parentNode.childNodes, current));
          }
          path.reverse();
          return {path, text: node.nodeValue};
        ''')
        post_json(f"{base}/artifacts/slides/comments", {
            "anchor": {
                "kind": "text", "quote": anchor["text"], "prefix": "", "suffix": "",
                "start": {"path": anchor["path"], "offset": 0},
                "end": {"path": anchor["path"], "offset": len(anchor["text"])},
                "artifact_digest": get_json(f"{base}/state")["artifacts"]["slides"]["artifact_digest"],
            },
            "text": "On the third page",
        })
        frame = 'document.querySelector("#artifact-frame")'
        wait_until(lambda: browser.execute_script(
            f'return {frame}.contentDocument.querySelectorAll(".html-mcp-highlight").length > 0;'))
        # The reader is on the third page, below the one the edit changes.
        browser.execute_script(f'{frame}.contentDocument.querySelector("#noted").closest("section")'
                               '.scrollIntoView({block: "start"});')
        read_at = wait_until(lambda: browser.execute_script(
            f'const win = {frame}.contentWindow; return win.scrollY > 300 ? win.scrollY : null;'))
        browser.execute_script(f'''
          const doc = {frame}.contentDocument;
          window.keptDeck = doc;
          window.keptColumn = document.querySelector("#thumbs-frame").contentDocument;
          window.oldSecond = doc.querySelector("#target").closest("section");
          window.oldThird = doc.querySelector("#noted").closest("section");
        ''', sandbox=None)

        source.write_text(content("After"), encoding="utf-8")
        build(source, slides, skin)
        wait_until(lambda: browser.execute_script(
            f'return {frame}.contentDocument.querySelector("#target").textContent === "After"'
            ' && document.querySelector("#thumbs-frame").contentDocument.querySelector("#target").textContent === "After";'))
        kept = browser.execute_script(f'''
          const doc = {frame}.contentDocument;
          const second = doc.querySelector("#target").closest("section");
          return {{deck: doc === window.keptDeck,
                  column: document.querySelector("#thumbs-frame").contentDocument === window.keptColumn,
                  secondNew: !window.oldSecond.isConnected && second !== window.oldSecond,
                  thirdKept: window.oldThird.isConnected,
                  math: second.querySelectorAll(".katex").length,
                  lines: second.querySelectorAll("#label tspan").length,
                  frames: document.querySelectorAll(".artifact-frame, #thumbs-pane iframe").length}};
        ''', sandbox=None)
        assert kept == {"deck": True, "column": True, "secondNew": True, "thirdKept": True,
                        "math": kept["math"], "lines": kept["lines"], "frames": 2}, kept
        assert kept["math"] > 0 and kept["lines"] > 1, kept
        assert abs(browser.execute_script(f'return {frame}.contentWindow.scrollY;') - read_at) <= 2
        wait_until(lambda: browser.execute_script(
            f'return {frame}.contentDocument.querySelectorAll(".html-mcp-highlight").length > 0;'))

        # A new title is outside the pages: the document is loaded whole.
        source.write_text(content("Again", title="Renamed"), encoding="utf-8")
        build(source, slides, skin)
        wait_until(lambda: browser.execute_script(
            f'return {frame}.contentDocument.querySelector("#target")?.textContent === "Again"'
            f' && {frame}.contentDocument !== window.keptDeck'
            ' && document.querySelectorAll(".artifact-frame").length === 1;', sandbox=None))
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_find_marks_the_words_in_the_deck_and_steps_through_them(tmp_path: Path) -> None:
    """Find in the artifact opens with Ctrl+F while the deck has the focus, marks every match
    over its letters without touching the document's text, counts from the place being read,
    steps to matches on other pages and back around, follows an edit, and clears on Escape."""
    from html_mcp_web.slides import build

    def content(extra: str = "") -> str:
        pages = "\n".join(
            f'<section data-title="Page {n}"><p>Page {n} holds the word needle once.</p>'
            f'<ul><li>needle{" " + extra if n == 2 else ""}</li><li>thread</li></ul></section>'
            for n in range(1, 5))
        return ('<!doctype html>\n<meta charset="utf-8">\n<title>Find</title>\n'
                f'<body data-author="A" data-meta="B">\n{pages}\n</body>\n')

    skin = Path(__file__).resolve().parents[1] / "templates" / "neutral-slides"
    source = tmp_path / "content.html"
    slides = tmp_path / "slides.html"
    source.write_text(content(), encoding="utf-8")
    build(source, slides, skin)
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    state = '''
      const frame = document.querySelector("#artifact-frame");
      const doc = frame.contentDocument;
      const current = doc.querySelector(".html-mcp-search-mark.current");
      const pages = Array.from(doc.querySelectorAll("body > main.pages > section.page"));
      const box = current?.getBoundingClientRect();
      return {open: !document.querySelector("#search-bar").classList.contains("hidden"),
              count: document.querySelector("#search-count").textContent,
              marks: doc.querySelectorAll(".html-mcp-search-mark").length,
              page: current ? pages.indexOf(current.closest("section.page")) : null,
              inView: box ? box.top >= 0 && box.bottom <= frame.contentWindow.innerHeight : null,
              y: frame.contentWindow.scrollY,
              text: doc.querySelector("main.pages").textContent.includes("needle")};
    '''
    press = '''
      const [target, key, shift] = arguments;
      const node = target === "deck" ? document.querySelector("#artifact-frame").contentDocument.body
                                     : document.querySelector("#search-input");
      const View = node.ownerDocument.defaultView;
      node.dispatchEvent(new View.KeyboardEvent("keydown", {key, ctrlKey: key === "f", shiftKey: shift,
                                                            bubbles: true, cancelable: true}));
    '''
    try:
        shared.ensure()
        browser = launch()
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(
            'const doc = document.querySelector("#artifact-frame")?.contentDocument;'
            'return doc?.readyState === "complete" && !!doc.querySelector("section.page");'))
        text_before = browser.execute_script(
            'return document.querySelector("#artifact-frame").contentDocument.querySelector("main.pages").innerHTML;')
        # Ctrl+F in the deck opens the bar with the field focused.
        browser.execute_script(press, script_args=["deck", "f", False], sandbox=None)
        assert browser.execute_script('return document.activeElement?.id;') == "search-input"
        browser.execute_script('''
          const input = document.querySelector("#search-input");
          input.value = "NEEDLE";
          input.dispatchEvent(new Event("input", {bubbles: true}));
        ''', sandbox=None)
        # Two matches a page, on four pages: case is ignored, and the count starts at the
        # first match from the top of the window, on the first body page.
        first = wait_until(lambda: (lambda got: got if got["count"] == "1/8" else None)(
            browser.execute_script(state)))
        assert first["marks"] == 8 and first["page"] == 1 and first["inView"], first
        # The marks are drawn over the text: the document's own words are unchanged.
        assert browser.execute_script(
            'return document.querySelector("#artifact-frame").contentDocument.querySelector("main.pages")'
            '.innerHTML.replace(/<div class="html-mcp-search-layer".*?<\\/div><\\/div>/gs, "");') \
            .count("needle") == text_before.count("needle")
        # Enter steps on to the next pages, and the deck scrolls to keep the match in view.
        for _ in range(4):
            browser.execute_script(press, script_args=["input", "Enter", False], sandbox=None)
        stepped = browser.execute_script(state)
        assert stepped["count"] == "5/8" and stepped["page"] == 3 and stepped["inView"], stepped
        assert stepped["y"] > first["y"], (first, stepped)
        # Shift+Enter from the first match goes around to the last.
        for _ in range(5):
            browser.execute_script(press, script_args=["input", "Enter", True], sandbox=None)
        around = browser.execute_script(state)
        assert around["count"] == "8/8" and around["page"] == 4 and around["inView"], around
        # An edit while the bar is open is searched again.
        source.write_text(content("needle again"), encoding="utf-8")
        build(source, slides, skin)
        wait_until(lambda: browser.execute_script(state)["count"].endswith("/9"))
        assert browser.execute_script(state)["marks"] == 9
        # Escape closes the bar and clears the marks.
        browser.execute_script(press, script_args=["input", "Escape", False], sandbox=None)
        closed = browser.execute_script(state)
        assert not closed["open"] and closed["marks"] == 0, closed
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_tab_comes_back_to_where_it_was_left(tmp_path: Path) -> None:
    """The artifact tabs sat over one frame, and a switch loaded the next document into
    it: the whole deck fetched and parsed again, fonts and all, the layout check run
    over it again, and the reader's place lost, which is what a tab is for keeping. Each
    artifact now keeps a frame of its own, so a switch back is the document the reader
    left, scrolled and zoomed as it was; a tab never visited opens at the top at the
    natural size."""
    (tmp_path / "first.html").write_text(slides_html("First deck."), encoding="utf-8")
    (tmp_path / "second").mkdir()
    (tmp_path / "second" / "second.html").write_text(slides_html("Second deck."), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {
            "first": {"layout": "slides", "main": "first.html"},
            "second": {"layout": "slides", "main": "second/second.html"},
        },
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1000, height=700)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))

        def shown():
            return browser.execute_script('''
              const frame = document.querySelector("#artifact-frame");
              const root = frame.contentDocument.documentElement;
              return {tab: document.querySelector(".artifact-tab.active").textContent.trim(),
                      title: frame.contentDocument.querySelector("#target")?.textContent ?? null,
                      y: Math.round(frame.contentWindow.scrollY),
                      zoom: Number(root.style.getPropertyValue("--html-mcp-zoom") || 1)};
            ''')

        def switch_to(index, title):
            browser.execute_script(f'document.querySelectorAll(".artifact-tab")[{index}].click();')

            def loaded():
                seen = shown()
                return seen if seen["title"] == title else None

            wait_until(loaded)
            time.sleep(0.4)
            return shown()

        first = switch_to(0, "First deck.")
        assert first["y"] == 0 and abs(first["zoom"] - 1) < 0.01, first

        # The reader scrolls down the first deck and zooms in on it.
        browser.execute_script('''
          const frame = document.querySelector("#artifact-frame");
          const doc = frame.contentDocument;
          frame.contentWindow.scrollTo(0, 500);
          doc.dispatchEvent(new frame.contentWindow.WheelEvent("wheel", {
            deltaY: -240, ctrlKey: true, bubbles: true, cancelable: true, clientX: 400, clientY: 300}));
        ''')
        def moved():
            seen = shown()
            return seen if seen["zoom"] > 1.05 and seen["y"] > 0 else None

        left = wait_until(moved)
        # A mark on the document itself: a reload would come back without it.
        browser.execute_script(
            'document.querySelector("#artifact-frame").contentDocument.body.dataset.kept = "yes";')

        # Away to the second, which opens at its own top at the natural size...
        second = switch_to(1, "Second deck.")
        assert second["y"] == 0 and abs(second["zoom"] - 1) < 0.01, second

        # ...and back to the first, which is where it was left.
        def returned():
            seen = switch_to(0, "First deck.")
            return seen if abs(seen["y"] - left["y"]) <= 2 else None

        back = wait_until(returned)
        assert abs(back["zoom"] - left["zoom"]) < 0.01, (left, back)
        assert browser.execute_script(
            'return document.querySelector("#artifact-frame").contentDocument.body.dataset.kept') == "yes"
        # The other frame is still there, painted underneath and inert, holding its own
        # document: hidden with visibility it came back blank in Safari until a scroll.
        assert browser.execute_script("""
          const frames = Array.from(document.querySelectorAll(".artifact-frame"));
          const active = frames.filter((frame) => frame.classList.contains("active"));
          const others = frames.filter((frame) => !frame.classList.contains("active"));
          return [frames.length, active.length, frames.filter((frame) => frame.id === "artifact-frame").length,
                  frames.every((frame) => getComputedStyle(frame).visibility === "visible"),
                  others.every((frame) => Number(getComputedStyle(frame).zIndex) < Number(getComputedStyle(active[0]).zIndex)),
                  others.every((frame) => frame.hasAttribute("inert")),
                  frames.every((frame) => getComputedStyle(frame).willChange === "transform")];
        """) == [2, 1, 1, True, True, True, True]

        # A deck rebuilt while the reader is on the other tab opens where it was left: an
        # edit made in the meantime loaded it from the top.
        switch_to(1, "Second deck.")
        built = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["first"]["revision"]
        (tmp_path / "first.html").write_text(slides_html("First deck, edited."), encoding="utf-8")
        wait_until(lambda: get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["first"]["revision"] != built)
        switch_to(0, "First deck, edited.")
        wait_until(lambda: abs(shown()["y"] - left["y"]) <= 2)
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_the_slide_previews_follow_a_tab_shown_again(tmp_path: Path) -> None:
    """The slide previews show the artifact the deck shows. They were brought to it only
    as its frame loaded, so a tab shown again, whose frame was kept, left the column on
    the other artifact's previews, and a click on one went to the page of that number in
    a different deck."""
    (tmp_path / "first.html").write_text(slides_html("First deck."), encoding="utf-8")
    (tmp_path / "second").mkdir()
    (tmp_path / "second" / "second.html").write_text(slides_html("Second deck."), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {
            "first": {"layout": "slides", "main": "first.html"},
            "second": {"layout": "slides", "main": "second/second.html"},
        },
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1000, height=700)
        browser.navigate(f"http://127.0.0.1:{port}?artifact=first")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        browser.find_element("css selector", "#thumbs-btn").click()

        def shown():
            return browser.execute_script('''
              const read = (selector) => document.querySelector(selector)?.contentDocument
                ?.querySelector("#target")?.textContent ?? null;
              return {deck: read("#artifact-frame"), previews: read("#thumbs-frame")};
            ''')

        def shows(title):
            def both():
                seen = shown()
                return seen if seen == {"deck": title, "previews": title} else None
            return both

        wait_until(shows("First deck."), seen=shown)
        browser.execute_script('document.querySelectorAll(".artifact-tab")[1].click();')
        wait_until(shows("Second deck."), seen=shown)
        # Back to the first, whose frame was kept: the column comes back to it too.
        browser.execute_script('document.querySelectorAll(".artifact-tab")[0].click();')
        wait_until(shows("First deck."), seen=shown)
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_a_review_page_shows_the_servers_check_and_measures_nothing_itself(tmp_path: Path) -> None:
    """Browsers measure a few pixels apart, and a review page on another pixel ratio turned
    the same content from overflowing to clean and back. The server's own check is the only
    one recorded, so a review page measures nothing: not on a resize, which once measured
    the whole deck on every frame of a drag, and not on a new revision. It shows the
    server's result for each revision instead."""
    slides = tmp_path / "slides.html"
    slides.write_text(slides_html(), encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1000, height=600)
        browser.navigate(f"http://127.0.0.1:{port}")
        wait_until(lambda: browser.execute_script(READY),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        base = f"http://127.0.0.1:{port}"
        first = get_json(f"{base}/state")["artifacts"]["slides"]
        assert first["layout_check"]["checked_revision"] == first["revision"]

        # Every posting of a layout result is counted, from the browser's own record of the
        # requests it made.
        browser.execute_script("""
          document.body.dataset.layoutPosts = "0";
          new PerformanceObserver((list) => {
            const posts = list.getEntries().filter((entry) => entry.name.endsWith("/layout")).length;
            document.body.dataset.layoutPosts = String(Number(document.body.dataset.layoutPosts) + posts);
          }).observe({type: "resource", buffered: false});
        """)
        posts = lambda: int(browser.execute_script("return document.body.dataset.layoutPosts"))

        def resize_about():
            # The window changes size a few times, which resizes the frame each time.
            for width in (900, 1000, 950, 1000):
                browser.set_window_rect(width=width, height=600)
                time.sleep(0.25)
            time.sleep(1.0)

        resize_about()
        assert posts() == 0

        # A new revision is checked by the server, and the page shows that check.
        slides.write_text(slides_html("Edited sentence."), encoding="utf-8")
        wait_until(lambda: get_json(f"{base}/state")["artifacts"]["slides"]["layout_check"]["checked_revision"]
                   == first["revision"] + 1, timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        wait_until(lambda: browser.execute_script('''
          return document.querySelector("#artifact-frame").dataset.revision === "%d"
            && document.querySelector("#artifact-status").textContent === "ready";
        ''' % (first["revision"] + 1)),
            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: browser.execute_script(READY_SEEN))
        resize_about()
        assert posts() == 0
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
def test_code_is_set_in_the_bundled_face_in_a_korean_document(tmp_path: Path) -> None:
    """Left to the system, code in a Korean document was drawn by one browser in a CJK face
    half an em wide per letter and by Chrome and Safari at 0.6 em, so the layout check passed
    code lines that ran out of their box on a reader's screen. The deck carries its code
    face, and a line of code measures 0.6 em a letter whatever the document's language."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html>\n<meta charset="utf-8">\n<title>Code</title>\n'
        '<body data-author="A" data-meta="B">\n'
        '<section data-title="Code"><pre id="code">' + "x" * 40 + '</pre></section>\n'
        "</body>\n", encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    assert 'font-family: "Deck Mono"' in html.read_text(encoding="utf-8")

    browser = None
    try:
        browser = launch()
        browser.navigate(html.as_uri())
        wait_until(lambda: browser.execute_script("return document.fonts.status === 'loaded'"))
        per_letter = browser.execute_script("""
document.documentElement.lang = "ko";
return document.fonts.ready.then(() => {
  const code = document.getElementById("code");
  const range = document.createRange();
  range.selectNodeContents(code);
  return range.getBoundingClientRect().width / 40 / parseFloat(getComputedStyle(code).fontSize);
});
""")
        assert abs(per_letter - 0.6) < 0.01, per_letter
    finally:
        if browser is not None:
            browser.quit()


@needs_browser
def test_a_report_saved_in_quick_succession_shows_what_a_reload_shows(tmp_path: Path) -> None:
    """A reviewer reported a report whose layout broke on the review page while its content
    was saved again and again, and came back whole on a reload. After saves a third of a
    second apart, each moving the line breaks of the first paragraph, the page shows the
    newest build, and every line, head and figure stands where a reload puts it."""
    sentence = "The router keeps the few blocks of keys it needs and attention reads only those. "
    content = tmp_path / "content.html"

    def write(extra: int) -> None:
        paragraphs = "\n".join(f"<p>{index} {sentence * 6}</p>" for index in range(1, 14))
        first = f"<p>Lead {'more words here ' * extra}{sentence * 4}</p>"
        content.write_text(
            '<!doctype html>\n<meta charset="utf-8">\n<title>Saves</title>\n'
            '<body data-author="A" data-meta="B">\n'
            f'<section data-title="Method">{first}\n{paragraphs}\n'
            '<figure><svg viewBox="0 0 240 120"><rect width="240" height="120" fill="#ccc"/></svg>'
            "<figcaption>A drawing.</figcaption></figure>\n"
            f"{paragraphs}</section>\n</body>\n", encoding="utf-8")

    write(0)
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"report": {"layout": "report", "main": "report.html",
                                 "template": "neutral-report", "content": "content.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    shown = """
const doc = document.querySelector("#artifact-frame")?.contentDocument;
if (!doc || !doc.querySelector("main.pages .page") || doc.fonts.status !== "loaded") return null;
const out = [];
for (const [index, page] of Array.from(doc.querySelectorAll("main.pages > *")).entries()) {
  const top = page.getBoundingClientRect();
  for (const node of page.querySelectorAll(".ln, h2, figure")) {
    const box = node.getBoundingClientRect();
    out.push([index, node.textContent.slice(0, 24), Math.round(box.left - top.left), Math.round(box.top - top.top),
              Math.round(box.width)]);
  }
}
return {served: doc.documentElement.dataset.htmlMcpServed, revision: doc.documentElement.dataset.htmlMcpRevision,
        frames: document.querySelectorAll("iframe.artifact-frame").length, out};
"""
    try:
        shared.ensure()
        report = tmp_path / "report.html"
        wait_until(report.is_file, timeout=120)
        browser = launch()
        browser.set_window_rect(width=1400, height=1000)
        browser.navigate(f"http://127.0.0.1:{port}/?artifact=report")
        wait_until(lambda: browser.execute_script("return (() => {" + shown + "})()"), timeout=60)
        for extra in range(1, 6):
            write(extra)
            time.sleep(0.3)

        def settled():
            # The build has read the last save, and the page has kept the document of that
            # revision for a few seconds, its only frame.
            state = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["report"]
            if state["build_error"] is not None or report.stat().st_mtime < content.stat().st_mtime:
                return None
            first = browser.execute_script("return (() => {" + shown + "})()")
            time.sleep(3)
            then = browser.execute_script("return (() => {" + shown + "})()")
            return then if (first is not None and first == then and then["frames"] == 1
                            and then["revision"] == str(state["revision"])) else None

        edited = wait_until(settled, timeout=120)
        browser.refresh()
        reloaded = wait_until(lambda: browser.execute_script("return (() => {" + shown + "})()"), timeout=60)
        time.sleep(1)
        reloaded = browser.execute_script("return (() => {" + shown + "})()")
        assert edited["served"] == reloaded["served"]
        assert len(edited["out"]) > 50 and edited["out"] == reloaded["out"]
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("Safari has no setting that repaints the pages of a site dark")
def test_a_browser_that_darkens_sites_leaves_the_pages_of_an_artifact_light(tmp_path: Path) -> None:
    """On a phone set to dark, a browser that gives every site a dark theme repaints a page
    that does not say which colour scheme it is made for: a white slide came out near black
    with light words, under its own coloured title bar. The served artifact says it is made
    for light alone, so its pages stay as they were drawn."""
    from io import BytesIO

    from PIL import Image

    from tests.html_chrome import Chrome

    class Darkening(Chrome):
        def options(self):
            options = super().options()
            options.add_argument("--blink-settings=forceDarkModeEnabled=true")
            return options

    slides = tmp_path / "slides.html"
    slides.write_text(
        '<!doctype html>\n<html><head><meta charset="utf-8"><title>Slides</title>'
        "<style>.page { background: #fff; color: #111; }</style></head><body>"
        '<main class="pages"><section class="page"><h1>First</h1></section></main></body></html>\n',
        encoding="utf-8")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"],
        "port": port,
    }, sort_keys=False), encoding="utf-8")

    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        # Samsung Internet reads the tag in the head alone, and darkens a page whose tag does
        # not name the dark scheme.
        sent = urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/artifact").read().decode("utf-8")
        assert '<head><meta name="color-scheme" content="light dark">' in sent
        browser = Darkening()
        # The browser darkens sites only while the system is dark.
        browser.prefer_scheme("dark")
        browser.navigate(f"http://127.0.0.1:{port}/artifacts/slides/artifact")
        wait_until(lambda: browser.execute_script("return !!document.querySelector('.page h1')"))
        x, y = browser.execute_script(
            "const box = document.querySelector('.page').getBoundingClientRect();"
            "return [Math.round(box.left + box.width / 2), Math.round(box.bottom - 20)];")
        shot = Image.open(BytesIO(browser.driver.get_screenshot_as_png())).convert("RGB")
        assert min(shot.getpixel((x, y))) > 240, shot.getpixel((x, y))
        # Naming both schemes in the tag does not turn the page's own words light.
        assert browser.execute_script("return getComputedStyle(document.querySelector('.page h1')).color") == "rgb(17, 17, 17)"
        assert browser.execute_script("return getComputedStyle(document.documentElement).colorScheme") == "light only"
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


def _project(tmp_path: Path, artifacts: dict[str, dict], port: int) -> Path:
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({"artifacts": artifacts, "watch": ["**/*.html"], "port": port},
                                          sort_keys=False, allow_unicode=True), encoding="utf-8")
    return config_path


@needs_browser
def test_many_artifacts_fade_at_the_cut_and_n_more_lists_them_all(tmp_path: Path) -> None:
    """Twenty artifacts: a row cut at its end fades out there, "N more" after it counts the tabs
    not wholly in view and lists every artifact with its kind, a search field narrowing the list
    once there are more than ten, and a choice in it shows that artifact, named in the address
    and the browser's tab. On a phone one button naming the artifact shown opens the same list
    in place of the row, and a project of one artifact shows no row at all."""
    kinds = ["document", "slides", "report"]
    names = [f"art-{number:02d}" for number in range(1, 21)]
    for name in names:
        (tmp_path / name).mkdir()
        (tmp_path / name / "main.html").write_text(report_html(), encoding="utf-8")
    port = available_port()
    config_path = _project(tmp_path, {name: {"layout": kinds[index % 3], "main": f"{name}/main.html"}
                                      for index, name in enumerate(names)}, port)
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1000, height=800)
        browser.navigate(f"http://127.0.0.1:{port}")
        script = browser.execute_script
        wait_until(lambda: script('return document.querySelector("#artifact-status")?.dataset.state === "ready"'),
                   timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(READY_SEEN))
        row = '''return (async () => {
          await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
          const tabs = document.querySelector("#artifact-tabs"), more = document.querySelector("#artifact-more-btn");
          const box = tabs.getBoundingClientRect();
          const out = [...tabs.children].filter((tab) => {
            const at = tab.getBoundingClientRect(); return at.left < box.left - 1 || at.right > box.right + 1; }).length;
          return {cut: [...tabs.classList].filter((name) => name.startsWith("cut-")), out,
                  more: more.hidden ? null : more.textContent, moreShown: more.getBoundingClientRect().width > 0,
                  mask: getComputedStyle(tabs).webkitMaskImage || getComputedStyle(tabs).maskImage};
        })();'''
        first = wait_until(lambda: (lambda now: now if now["more"] else None)(script(row)))
        assert first["cut"] == ["cut-end"] and first["out"] > 0 and first["moreShown"], first
        assert first["more"] == f'{first["out"]} more' and "gradient" in first["mask"], first
        # The list holds every artifact with its kind, and a search field past ten.
        script('document.querySelector("#artifact-more-btn").click()')
        listed = script('''
          return {shown: !document.querySelector("#artifact-list").hidden,
                  search: !document.querySelector("#artifact-search").hidden,
                  items: [...document.querySelectorAll("#artifact-list .artifact-item")].map((item) =>
                    [item.dataset.alias, item.querySelector(".artifact-item-kind").textContent]),
                  expanded: document.querySelector("#artifact-more-btn").getAttribute("aria-expanded")};''')
        assert listed["shown"] and listed["search"] and listed["expanded"] == "true", listed
        assert listed["items"][:3] == [["art-01", "Document"], ["art-02", "Slides"], ["art-03", "Paper"]], listed
        assert len(listed["items"]) == 20
        # Typed and picked with a real Enter: the list closes and stays closed. The choice gave the
        # focus back to "N more" within the key's press, which then took the key and opened the
        # list again over the page, its search emptied.
        field = browser.find_element("css selector", "#artifact-search")
        field.send_keys("art-17")
        wait_until(lambda: script('return [...document.querySelectorAll("#artifact-list .artifact-item")]'
                                  '.map((item) => item.dataset.alias)') == ["art-17"])
        field.send_keys(Keys.ENTER)
        wait_until(lambda: script('return document.querySelector(".artifact-tab.active")?.dataset.alias') == "art-17")
        time.sleep(0.5)
        assert script('return [document.querySelector("#artifact-list").hidden, document.title,'
                      ' new URLSearchParams(location.search).get("artifact"),'
                      ' document.querySelector("#artifact-more-btn").getAttribute("aria-expanded"),'
                      ' document.activeElement.id]') == [True, "art-17", "art-17", "false", "artifact-more-btn"]
        # The row turned to the tab chosen, so the edge before it is cut too.
        assert "cut-start" in wait_until(lambda: script(row))["cut"]

        # A phone: one button names the artifact shown, and opens the list in place of the row.
        browser.set_window_rect(width=390, height=844)
        phone = wait_until(lambda: (lambda now: now if now["row"] == 0 else None)(script('''
          const current = document.querySelector("#artifact-current-btn");
          return {row: document.querySelector("#artifact-tabs").getBoundingClientRect().width,
                  more: document.querySelector("#artifact-more-btn").getBoundingClientRect().width,
                  current: current.getBoundingClientRect().width, name: current.textContent, kind: current.dataset.kind,
                  label: current.getAttribute("aria-label")};''')))
        assert phone["more"] == 0 and phone["current"] > 40 and phone["name"] == "art-17", phone
        assert phone["kind"] == "slides" and phone["label"] == "Artifact art-17: list every artifact", phone
        browser.find_element("css selector", "#artifact-current-btn").click()
        wait_until(lambda: script('return !document.querySelector("#artifact-list").hidden'))
        script('[...document.querySelectorAll("#artifact-list .artifact-item")].find((item) =>'
               ' item.dataset.alias === "art-03").click()')
        wait_until(lambda: script('return document.querySelector("#artifact-current-name").textContent') == "art-03")
        assert script('return document.querySelector("#artifact-current-btn").dataset.kind') == "paper"

        # One artifact: no row, though its tab is there for the page to mark.
        browser.set_window_rect(width=1000, height=800)
        _project(tmp_path, {"art-03": {"layout": "report", "main": "art-03/main.html"}}, port)
        wait_until(lambda: script('return document.querySelectorAll(".artifact-tab").length') == 1)
        assert script('return [document.querySelector("#artifact-switch").getBoundingClientRect().width,'
                      ' document.querySelector(".artifact-tab.active")?.dataset.alias]') == [0, "art-03"]
        browser.assert_quiet_console()
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


class _HostPage(http.server.BaseHTTPRequestHandler):
    """A host page that frames the review page as labdeck does, named labdeck-light, sends its
    origin as the referrer, and keeps every message the frame posts to it."""
    frame = ""

    def do_GET(self) -> None:
        body = (f'<!doctype html><title>Host</title><body style="margin:0">'
                f'<script>window.told = []; addEventListener("message", (event) => '
                f'window.told.push({{origin: event.origin, data: event.data}}));</script>'
                f'<iframe name="labdeck-light" referrerpolicy="origin" src="{self.frame}"'
                f' style="width:100vw;height:100vh;border:0"></iframe></body>').encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        pass


@needs_browser
@not_in_safari("the test narrows the browser's own window through Chrome's DevTools protocol, which the frame reads")
def test_inside_labdecks_frame_the_tabs_are_a_second_row_and_the_host_is_told(tmp_path: Path) -> None:
    """In labdeck's frame, named labdeck-light or labdeck-dark, the page knows it is embedded:
    in a window wide enough for labdeck's own tabs its artifact tabs are a second row of small
    pills, still shown, the status keeps its dot without its word and Settings moves into the ⋯
    menu; narrower, where labdeck shows no tabs, the bar keeps its usual look. Each artifact the
    page shows, on load and on every switch, is posted to the host at its origin, and the frame's
    address names it. ?embedded=1 asks for the same outside a frame."""
    import threading

    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "main.html").write_text(report_html(), encoding="utf-8")
    port = available_port()
    config_path = _project(tmp_path, {"one": {"layout": "document", "main": "one/main.html"},
                                      "two": {"layout": "report", "main": "two/main.html"}}, port)
    host = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("Host", (_HostPage,), {
        "frame": f"http://localhost:{port}/?artifact=one"}))
    threading.Thread(target=host.serve_forever, daemon=True).start()
    host_origin = f"http://127.0.0.1:{host.server_address[1]}"
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(host_origin + "/")
        script = browser.execute_script
        wait_until(lambda: script('return window.told.length') >= 1)
        assert script('return window.told') == [
            {"origin": f"http://localhost:{port}", "data": {"type": "html-mcp-artifact", "alias": "one", "kind": "document"}}]
        browser.driver.switch_to.frame(browser.find_element("css selector", "iframe"))
        wait_until(lambda: script('return document.querySelector("#artifact-status")?.dataset.state === "ready"'),
                   timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(READY_SEEN))
        look = '''return (async () => {
          await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
          const tab = document.querySelector(".artifact-tab"), status = document.querySelector("#artifact-status");
          return {root: [...document.documentElement.classList].filter((name) => name.startsWith("embedded")),
                  tabs: tab.getBoundingClientRect().width > 0, radius: parseFloat(getComputedStyle(tab).borderTopLeftRadius),
                  height: tab.getBoundingClientRect().height, word: parseFloat(getComputedStyle(status).fontSize),
                  dot: getComputedStyle(status, "::before").width,
                  settings: document.querySelector("#settings-btn").getBoundingClientRect().width,
                  bar: document.querySelector(".topbar").getBoundingClientRect().height};
        })();'''
        wide = script(look)
        assert wide["root"] == ["embedded", "embedded-wide"] and wide["tabs"], wide
        assert wide["radius"] > 6 and wide["word"] == 0 and wide["dot"] == "8px" and wide["settings"] == 0, wide
        browser.find_element("css selector", '.artifact-tab:nth-child(2)').click()
        wait_until(lambda: script('return document.querySelector(".artifact-tab.active")?.dataset.alias') == "two")
        assert script('return new URLSearchParams(location.search).get("artifact")') == "two"
        browser.driver.switch_to.default_content()
        wait_until(lambda: script('return window.told.length') == 2)
        assert script('return window.told[1]') == {
            "origin": f"http://localhost:{port}", "data": {"type": "html-mcp-artifact", "alias": "two", "kind": "paper"}}
        # Narrower than labdeck's own tabs: the page's tabs keep their usual look. The frame reads
        # the browser window's width, which the viewport's emulation leaves alone, so the window
        # itself is narrowed.
        browser.driver.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})
        browser.driver.set_window_rect(width=760, height=900)
        browser.driver.switch_to.frame(browser.find_element("css selector", "iframe"))
        narrow = wait_until(lambda: (lambda now: now if now["root"] == ["embedded"] else None)(script(look)),
                            seen=lambda: script("return [outerWidth, innerWidth, top === window]"))
        assert narrow["radius"] == 0 and narrow["word"] > 0 and narrow["tabs"], narrow
        browser.driver.switch_to.default_content()

        # Opened by itself with ?embedded=1, it is embedded too, and tells no one.
        browser.driver.set_window_rect(width=1500, height=1000)
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(f"http://127.0.0.1:{port}/?embedded=1")
        wait_until(lambda: script('return document.querySelector(".artifact-tab.active") !== null'))
        assert script('return [...document.documentElement.classList].filter((name) => name.startsWith("embedded"))') == [
            "embedded", "embedded-wide"]
        browser.navigate(f"http://127.0.0.1:{port}/")
        wait_until(lambda: script('return document.querySelector(".artifact-tab.active") !== null'))
        assert script('return document.documentElement.classList.contains("embedded")') is False
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()
        host.shutdown()
        host.server_close()


@needs_browser
def test_fit_column_makes_a_papers_and_a_documents_text_readable_on_a_phone(tmp_path: Path, monkeypatch) -> None:
    """On a phone a paper's A4 page was drawn at 0.47 of its size, its 9 pt body text 5.65 px
    high, two columns side by side. Fit column zooms to one column of text, its words at a size
    that reads, and pressed again goes to the next column; Fit gives the page back. A document
    gets it too: its one column is wider, so its text grows less, to about 9 px from 6.9. A wide screen, and slides, do not offer it. The previews' button says pages, and
    a paper shows no speaker scripts' button."""
    from html_mcp_web.cli import main as cli

    monkeypatch.chdir(tmp_path)
    assert cli(["init", "--name", "paper", "--layout", "paper", "--main", "paper/report.html", "--template",
                "neutral-report", "--content", "paper/content.html"]) == 0
    config_path = tmp_path / ".html-mcp-web.yaml"
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    (tmp_path / "talk").mkdir()
    (tmp_path / "talk" / "slides.html").write_text(slides_html(), encoding="utf-8")
    (tmp_path / "memo").mkdir()
    port = available_port()
    data["artifacts"]["memo"] = {"layout": "document", "main": "memo/document.html", "template": "neutral-document",
                                 "content": "memo/content.html"}
    data["artifacts"]["talk"] = {"layout": "slides", "main": "talk/slides.html"}
    data["port"] = port
    (tmp_path / "memo" / "content.html").write_text(
        (Path(__file__).resolve().parents[1] / "html_mcp_web" / "document" / "starter.html").read_text(encoding="utf-8"),
        encoding="utf-8")
    config_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=390, height=844)
        browser.navigate(f"http://127.0.0.1:{port}/?artifact=paper")
        script = browser.execute_script
        wait_until(lambda: script('return document.querySelector("#artifact-status")?.dataset.state === "ready"'),
                   timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(READY_SEEN))
        text = '''
          const doc = document.querySelector("#artifact-frame").contentDocument;
          const view = doc.documentElement;
          const button = document.querySelector("#fit-column-btn");
          const columns = [...doc.querySelectorAll("section.page .page-body .column")].map((column) => {
            const box = column.getBoundingClientRect(); return {left: box.left, top: box.top, right: box.right}; });
          const p = doc.querySelector(".column p"), box = p.getBoundingClientRect();
          return {offered: !button.classList.contains("hidden") && button.getBoundingClientRect().width > 0,
                  px: parseFloat(getComputedStyle(p).fontSize) * box.width / p.offsetWidth, columns,
                  width: view.clientWidth, fit: !document.querySelector("#zoom-reset-btn").classList.contains("hidden"),
                  previews: document.querySelector("#thumbs-btn").title,
                  scripts: document.querySelector("#scripts-btn").getBoundingClientRect().width};'''
        before = wait_until(lambda: (lambda now: now if now["offered"] else None)(script(text)),
                            seen=lambda: script(text))
        assert before["px"] < 7 and not before["fit"], before
        assert before["previews"] == "Show or hide page previews" and before["scripts"] == 0, before
        browser.find_element("css selector", "#fit-column-btn").click()
        fitted = wait_until(lambda: (lambda now: now if now["fit"] else None)(script(text)))
        # One column fills the width, less a small margin on each side, its words 12 px or more.
        assert fitted["px"] >= 12, fitted
        shown = [column for column in fitted["columns"] if column["left"] > -1 and column["right"] < fitted["width"] + 1]
        assert len(shown) == 1 and abs(shown[0]["left"] - 8) <= 2 and abs(fitted["width"] - 8 - shown[0]["right"]) <= 2, fitted
        first = fitted["columns"].index(shown[0])
        # Again: the next column, from its top.
        browser.find_element("css selector", "#fit-column-btn").click()
        nexts = wait_until(lambda: (lambda now: now if abs(now["columns"][first + 1]["left"] - 8) <= 2 else None)(
            script(text)), seen=lambda: script(text))
        assert abs(nexts["columns"][first + 1]["top"] - 8) <= 2 and nexts["px"] >= 12, nexts
        # Fit gives the whole page back.
        browser.find_element("css selector", "#zoom-reset-btn").click()
        back = wait_until(lambda: (lambda now: now if not now["fit"] else None)(script(text)))
        # Within a scrollbar's share: Safari, showing scrollbars, fits the page back while the zoomed
        # page's scrollbar still takes 17 px of the pane.
        assert abs(back["px"] - before["px"]) < .06 * before["px"] and back["offered"], (before, back)

        # A document: its one column fits too.
        script('[...document.querySelectorAll(".artifact-tab")].find((tab) => tab.dataset.alias === "memo").click()')
        wait_until(lambda: script('return document.querySelector("#artifact-status")?.dataset.state === "ready"'
                                  ' && document.title === "memo"'), timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN)
        page = wait_until(lambda: (lambda now: now if now["offered"] else None)(script(text)))
        assert page["px"] < 8, page
        browser.find_element("css selector", "#fit-column-btn").click()
        memo = wait_until(lambda: (lambda now: now if now["fit"] else None)(script(text)))
        column = memo["columns"][0]
        assert abs(column["left"] - 8) <= 2 and abs(memo["width"] - 8 - column["right"]) <= 2, memo
        assert memo["px"] > 1.25 * page["px"] and memo["px"] >= 8.5, (page, memo)

        # Slides have no column to fit, and say slides.
        script('[...document.querySelectorAll(".artifact-tab")].find((tab) => tab.dataset.alias === "talk").click()')
        wait_until(lambda: script('return document.title') == "talk")
        assert wait_until(lambda: script('return document.querySelector("#thumbs-btn").title') == "Show or hide slide previews")
        wait_until(lambda: script('return document.querySelector("#fit-column-btn").classList.contains("hidden")'))
        # A wide screen draws a paper's page large enough to read: no Fit column.
        script('[...document.querySelectorAll(".artifact-tab")].find((tab) => tab.dataset.alias === "paper").click()')
        browser.set_window_rect(width=1500, height=900)
        wait_until(lambda: script('return document.title === "paper"'
                                  ' && document.querySelector("#fit-column-btn").classList.contains("hidden")'))
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@pytest.mark.parametrize("touch", [False, pytest.param(True, marks=not_in_safari("its pointer cannot be made a finger"))])
def test_a_save_that_does_not_build_says_so_above_the_page_and_is_not_ready(tmp_path: Path, touch: bool) -> None:
    """A document's content written as a paper's fails to build, and the page kept the last
    build with "ready" beside it, naming the error only in the Problems tab. The status says the
    build failed and a band above the page says so, with the builder's words. The band takes its
    own room and the artifact starts under it: drawn over the page, it hid the top of page 1 and,
    on a touch screen, the Comment button pinned to the pane's top corner, the moment a reader
    most needs it. A slide show and full screen leave it out. A content that builds again takes
    both away."""
    (tmp_path / "memo").mkdir()
    content = tmp_path / "memo" / "content.html"
    content.write_text('<!doctype html><meta charset="utf-8"><title>Memo</title><body><h1>Memo</h1>'
                       '<p>It builds.</p></body>', encoding="utf-8")
    port = available_port()
    config_path = _project(tmp_path, {"memo": {"layout": "document", "main": "memo/document.html",
                                               "template": "neutral-document", "content": "memo/content.html"}}, port)
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch(touch=touch)
        browser.set_window_rect(width=390 if touch else 1300, height=844 if touch else 900)
        browser.navigate(f"http://127.0.0.1:{port}")
        script = browser.execute_script
        wait_until(lambda: script('return document.querySelector("#artifact-status")?.dataset.state === "ready"'),
                   timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(READY_SEEN))
        band = '''const band = document.querySelector("#build-band"), status = document.querySelector("#artifact-status");
          const box = band.getBoundingClientRect(), frame = document.querySelector("#artifact-frame").getBoundingClientRect();
          return {band: !band.hidden && box.height > 0, error: band.querySelector("code").textContent,
                  state: status.dataset.state, word: status.textContent, red: status.classList.contains("error"),
                  bandBottom: box.bottom, frameTop: frame.top,
                  paneTop: document.querySelector("#artifact-pane").getBoundingClientRect().top};'''
        before = script(band)
        assert before["band"] is False and abs(before["frameTop"] - before["paneTop"]) < 1, before
        content.write_text('<!doctype html><meta charset="utf-8"><title>Memo</title><body>'
                           '<section data-title="Abstract"><p>Written as a paper.</p></section></body>', encoding="utf-8")
        failed = wait_until(lambda: (lambda now: now if now["band"] else None)(script(band)),
                            timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(band))
        assert failed["state"] == "build failed" and failed["word"] == "build failed" and failed["red"], failed
        assert "without section" in failed["error"], failed
        # The artifact starts where the band ends, under it rather than behind it.
        assert abs(failed["frameTop"] - failed["bandBottom"]) < 1, failed
        if touch:
            # The Comment button, pinned to the pane's top on a touch screen, is the topmost
            # element at its own middle, under the band.
            reach = script('''const menu = document.querySelector("#selection-menu");
              menu.classList.remove("hidden");
              const box = menu.getBoundingClientRect();
              const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
              const answer = {reached: menu.contains(hit), top: box.top,
                              bandBottom: document.querySelector("#build-band").getBoundingClientRect().bottom,
                              coarse: matchMedia("(pointer: coarse)").matches};
              menu.classList.add("hidden");
              return answer;''')
            assert reach["coarse"] and reach["reached"] and reach["top"] >= reach["bandBottom"], reach
        # A slide show, and the pane filling the page in place of full screen, show no band, and
        # the artifact takes the whole pane.
        for state in ("slide-show", "fills-page"):
            shown = script(f'''const pane = document.querySelector("#artifact-pane");
              pane.classList.add("{state}");
              const answer = [getComputedStyle(document.querySelector("#build-band")).display,
                              document.querySelector("#artifact-frame").getBoundingClientRect().top
                                - pane.getBoundingClientRect().top];
              pane.classList.remove("{state}");
              return answer;''')
            assert shown[0] == "none" and abs(shown[1]) < 1, (state, shown)
        content.write_text('<!doctype html><meta charset="utf-8"><title>Memo</title><body><h1>Memo</h1>'
                           '<p>It builds again.</p></body>', encoding="utf-8")
        after = wait_until(lambda: (lambda now: now if not now["band"] and now["state"] == "ready" else None)(
            script(band)), timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN, seen=lambda: script(band))
        assert abs(after["frameTop"] - after["paneTop"]) < 1, after
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


@needs_browser
@not_in_safari("the host is served from 127.0.0.2, which a Mac does not answer on")
def test_a_host_not_on_this_machine_is_told_nothing_unless_the_config_names_it(tmp_path: Path) -> None:
    """Any website can frame the page's port, and was told the alias and kind of the artifact
    shown. Only a host on this machine is told: localhost, a name under .localhost, 127.0.0.1 or
    [::1]. A host at another origin, here 127.0.0.2, which is not one of those, is told nothing,
    as posting to "*" would have told it, until frame_hosts in the config names its origin."""
    import threading

    (tmp_path / "one").mkdir()
    (tmp_path / "one" / "main.html").write_text(report_html(), encoding="utf-8")
    port = available_port()
    artifacts = {"one": {"layout": "document", "main": "one/main.html"}}
    config_path = _project(tmp_path, artifacts, port)
    try:
        host = http.server.ThreadingHTTPServer(("127.0.0.2", 0), type("Host", (_HostPage,), {
            "frame": f"http://localhost:{port}/?artifact=one"}))
    except OSError as error:
        pytest.skip(f"127.0.0.2 cannot be served here: {error}")
    threading.Thread(target=host.serve_forever, daemon=True).start()
    host_origin = f"http://127.0.0.2:{host.server_address[1]}"
    shared = SharedProjectServer(load_config(config_path))
    browser = None
    try:
        shared.ensure()
        browser = launch()
        browser.set_window_rect(width=1400, height=900)
        browser.navigate(host_origin + "/")
        script = browser.execute_script
        browser.driver.switch_to.frame(browser.find_element("css selector", "iframe"))
        wait_until(lambda: script('return document.querySelector(".artifact-tab.active") !== null'
                                  ' && document.documentElement.classList.contains("embedded")'))
        assert script('return location.ancestorOrigins[0]') == host_origin
        browser.driver.switch_to.default_content()
        time.sleep(1)
        assert script('return window.told') == []
        # Named in the config, the host is told.
        config_path.write_text(yaml.safe_dump({"artifacts": artifacts, "watch": ["**/*.html"], "port": port,
                                               "frame_hosts": [host_origin]}, sort_keys=False), encoding="utf-8")
        wait_until(lambda: script('return window.told.length') == 1)
        assert script('return window.told[0]') == {
            "origin": f"http://localhost:{port}", "data": {"type": "html-mcp-artifact", "alias": "one", "kind": "document"}}
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()
        host.shutdown()
        host.server_close()
