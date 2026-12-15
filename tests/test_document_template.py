import importlib
import re
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[1]
SKIN = REPO / "templates" / "neutral-document"


def test_the_flow_adds_no_text_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture[str]) -> None:
    """The builder pours the content's own blocks in the order it gives them, and writes
    nothing of its own among them: no number, no label, no title block, no heading."""
    engine = importlib.import_module("html_mcp_web.document.build")
    monkeypatch.setattr(engine, "set_pages", lambda document: document.read_text(encoding="utf-8"))
    content = tmp_path / "content.html"
    content.write_text("""<!doctype html>
<meta charset="utf-8">
<title>Memo</title>
<body>
<footer><p>Page <span class="page-number"></span></p></footer>
<h1>Memo</h1>
<p>The first paragraph.</p>
<p class="eq">$$a=b$$</p>
<ol><li>One</li><li>Two</li></ol>
<figure><img src="drawing.svg" alt="A drawing"><figcaption>A drawing.</figcaption></figure>
<figure><table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table></figure>
</body>
""", encoding="utf-8")
    output = tmp_path / "document.html"

    engine.build(content, output, SKIN)

    built = output.read_text(encoding="utf-8")
    assert 'id="report-flow" data-columns="1"' in built
    blocks = re.findall(r'<(\w+)[^>]*\bdata-block="(\d+)"', built)
    assert blocks == [("h1", "0"), ("p", "1"), ("p", "2"), ("ol", "3"), ("figure", "4"), ("figure", "5")]
    # The flow and the templates, which stand between the body's opening and the first
    # script: the head holds KaTeX's stylesheet, and the pour script names these classes.
    markup = built[built.index("<body"):built.index("<script")]
    for added in ("secno", "caption-label", "title-block", "eqno", "running-head", "References"):
        assert added not in markup, added
    footer = re.search(r'<template id="page-footer">(.*?)</template>', built, re.S)
    assert footer is not None and 'class="page-number"' in footer.group(1)
    assert '<template id="page-header"' not in built
    assert "6 blocks" in capsys.readouterr().out
