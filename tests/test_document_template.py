import importlib
import re
import time
from pathlib import Path

import pytest

from tests.documents import build_document
from tests.html_chrome import launch, needs_browser


REPO = Path(__file__).resolve().parents[1]
SKIN = REPO / "templates" / "neutral-document"

SENTENCE = ("The runner builds every change the queue holds and keeps the logs of the last few, "
            "and the team reads them when a build fails, so a broken change is found the same day. ")


def run_in_document(tmp_path: Path, html: str, script: str) -> dict:
    """Build html with the neutral document template, open it in Chrome once its fonts are
    in, and return what script returns."""
    document = build_document(tmp_path, html)
    browser = launch()
    try:
        browser.set_window_rect(width=1200, height=900)
        browser.navigate(document.as_uri())
        for _ in range(50):
            if browser.execute_script("return document.fonts.status === 'loaded'"):
                break
            time.sleep(0.2)
        time.sleep(0.5)
        return browser.execute_script(script)
    finally:
        browser.quit()


# What runs past the foot of a column, unless it stands there alone.
OVERFLOW = """
const overflow = [];
for (const column of document.querySelectorAll('.column')) {
  const foot = column.getBoundingClientRect().bottom + 0.5;
  for (const child of column.children) {
    if (child.getBoundingClientRect().bottom > foot && column.children.length > 1) overflow.push(child.textContent.slice(0, 30));
  }
}
"""
# The data-block numbers of the column children, page by page.
ORDER = """
const order = Array.from(document.querySelectorAll('main.pages > section.page')).flatMap((page) =>
  Array.from(page.querySelectorAll('.column > *'), (child) => Number(child.dataset.block)));
"""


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


def test_math_heads_captions_and_gaps_keep_the_documents_measures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Inline math keeps the line pitch the pour counts on, a displayed equation stands
    centred without KaTeX's own margin, heads, captions, cells and the running parts are
    set at 1.3, and a table or figure stands as far from its neighbours as a paragraph."""
    engine = importlib.import_module("html_mcp_web.document.build")
    monkeypatch.setattr(engine, "set_pages", lambda document: document.read_text(encoding="utf-8"))
    content = tmp_path / "content.html"
    content.write_text("<!doctype html>\n<title>Memo</title>\n<body>\n<p>Text with $x$.</p>\n</body>\n", encoding="utf-8")
    output = tmp_path / "document.html"

    engine.build(content, output, SKIN)

    built = output.read_text(encoding="utf-8")
    for rule in ("main.pages .katex:not(.katex-display .katex) { line-height: 0; }",
                 "main.pages .katex:not(.katex-display .katex) .vlist-t { line-height: 1.2; }",
                 ".eq, .katex-display { margin: 6pt 0; text-align: center; }",
                 ".eq .katex-display { margin: 0; }",
                 "h1, h2, h3, h4, h5, h6, figcaption, caption, th, td, .page-header, .page-footer { line-height: 1.3; }",
                 ":is(p, ul, ol, div, pre, table, figure) + :is(p, ul, ol, div, pre, table, figure) { margin-top: 6pt; }"):
        assert rule in built, rule


@needs_browser
def test_a_document_pours_one_column_on_a4_with_word_margins(tmp_path: Path) -> None:
    """Every page holds one column inside Word's default margins, nothing runs past its foot,
    and a paragraph cut at a foot goes on at the head of the next page with not a letter
    lost or doubled."""
    paragraphs = [f"{index} {SENTENCE * 4}" for index in range(40)]
    paragraphs[7] = f"7 {SENTENCE * 2}<b>{SENTENCE}</b>{SENTENCE}"
    html = "<!doctype html>\n<title>Runner</title>\n<body>\n" + "\n".join(f"<p>{text}</p>" for text in paragraphs) + "\n</body>\n"
    result = run_in_document(tmp_path, html, OVERFLOW + """
const pages = Array.from(document.querySelectorAll('main.pages > section.page'));
const texts = {};
for (const part of document.querySelectorAll('.column > [data-block]')) {
  const copy = part.cloneNode(true);
  copy.querySelectorAll('.pour-hyphen').forEach((hyphen) => hyphen.remove());
  texts[part.dataset.block] = (texts[part.dataset.block] ?? '') + copy.textContent;
}
return {
  columns: pages.map((page) => page.querySelectorAll('.column').length),
  boxes: pages.map((page) => {
    const sheet = page.getBoundingClientRect();
    const box = page.querySelector('.column').getBoundingClientRect();
    return [box.left - sheet.left, box.top - sheet.top, box.width, box.height];
  }),
  overflow,
  split: document.querySelectorAll('p.split').length,
  texts,
};""")

    assert len(result["columns"]) >= 3
    assert all(count == 1 for count in result["columns"])
    for left, top, width, height in result["boxes"]:
        assert left == pytest.approx(96, abs=0.5)
        assert top == pytest.approx(96, abs=0.5)
        assert width == pytest.approx(601.70, abs=0.5)
        assert height == pytest.approx(930.52, abs=0.5)
    assert result["overflow"] == []
    assert result["split"] > 0
    collapse = lambda text: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()
    assert {key: collapse(text) for key, text in result["texts"].items()} == {
        str(index): collapse(text) for index, text in enumerate(paragraphs)}


@needs_browser
def test_blocks_keep_the_order_of_the_content(tmp_path: Path) -> None:
    """A figure stands where the content puts it, whatever its height: the blocks read page
    by page in the content's order. Heads, captions and cells are set at their own line
    height, and still nothing runs past the foot of a column."""
    rows = "".join(f"<tr><td>Runner {n}</td><td>{SENTENCE}</td></tr>" for n in range(4))
    blocks = [f"<p>{index} {SENTENCE * 3}</p>" for index in range(8)]
    blocks[1:1] = ["<h2>Why a second runner</h2>"]
    blocks[4:4] = ['<figure><svg viewBox="0 0 400 500" width="400" height="500"><rect width="400" height="500" fill="#ccc"/></svg>'
                   "<figcaption>The queue over a week.</figcaption></figure>"]
    blocks[6:6] = ["<h3>What it costs</h3>", f"<table><tr><th>Runner</th><th>Use</th></tr>{rows}</table>"]
    blocks += ["<h2>What follows</h2>"] + [f"<p>{index} {SENTENCE * 3}</p>" for index in range(8, 20)]
    html = "<!doctype html>\n<title>Runner</title>\n<body>\n" + "\n".join(blocks) + "\n</body>\n"
    result = run_in_document(tmp_path, html, OVERFLOW + ORDER + "return {order, overflow};")

    assert result["order"] == sorted(result["order"])
    assert set(result["order"]) == set(range(len(blocks)))
    assert result["overflow"] == []


@needs_browser
def test_a_page_break_starts_the_next_page(tmp_path: Path) -> None:
    """The block after a page break opens the next page, and the break ends its own."""
    html = (f"<!doctype html>\n<title>Runner</title>\n<body>\n<p>{SENTENCE}</p>\n<hr class=\"page-break\">\n"
            f"<p>{SENTENCE * 2}</p>\n</body>\n")
    result = run_in_document(tmp_path, html, """
const columns = Array.from(document.querySelectorAll('main.pages > section.page .column'));
return columns.map((column) => Array.from(column.children, (child) => child.tagName + (child.className ? '.' + child.className : '')));""")

    assert len(result) == 2
    assert result[0][-1] == "HR.page-break"
    assert result[1][0] == "P"


@needs_browser
def test_every_page_repeats_the_header_and_numbers_its_footer(tmp_path: Path) -> None:
    """The header stands on every page, and the footer gives each page its number. The text
    still starts at the page's top margin."""
    paragraphs = "\n".join(f"<p>{index} {SENTENCE * 4}</p>" for index in range(30))
    html = ("<!doctype html>\n<title>Runner</title>\n<body>\n<header><p>Request for a build runner</p></header>\n"
            f'<footer><p>Page <span class="page-number"></span></p></footer>\n{paragraphs}\n</body>\n')
    result = run_in_document(tmp_path, html, """
const pages = Array.from(document.querySelectorAll('main.pages > section.page'));
return {
  headers: pages.map((page) => page.querySelector(':scope > .page-header')?.textContent.trim() ?? null),
  numbers: pages.map((page) => page.querySelector(':scope > .page-footer .page-number')?.textContent ?? null),
  tops: pages.map((page) => page.querySelector('.column').getBoundingClientRect().top - page.getBoundingClientRect().top),
};""")

    assert len(result["numbers"]) >= 2
    assert result["numbers"] == [str(number) for number in range(1, len(result["numbers"]) + 1)]
    assert result["headers"] == ["Request for a build runner"] * len(result["numbers"])
    assert result["tops"] == [pytest.approx(96, abs=0.5)] * len(result["numbers"])


@needs_browser
def test_a_head_goes_on_with_its_text(tmp_path: Path) -> None:
    """A head with room for itself at a page's foot but not for two lines of its text goes
    on to the next page with the text: no column ends with a heading."""
    # One-line paragraphs stand 30px apart, so on one of these pages the h4 lands on the
    # last line.
    parts = []
    for count in range(26, 34):
        parts += [f"<p>Line {n}.</p>" for n in range(count)]
        parts += ["<h4>A head near the foot</h4>", f"<p>{SENTENCE * 3}</p>", '<hr class="page-break">']
    html = "<!doctype html>\n<title>Runner</title>\n<body>\n" + "\n".join(parts[:-1]) + "\n</body>\n"
    result = run_in_document(tmp_path, html, """
const columns = Array.from(document.querySelectorAll('main.pages > section.page .column'));
const moved = [];
columns.forEach((column, index) => {
  if (index === 0 || column.firstElementChild?.tagName !== 'H4') return;
  // The room the head left at the foot of the page before, against the height it takes.
  const before = columns[index - 1];
  const head = column.firstElementChild;
  const style = getComputedStyle(head);
  const room = before.getBoundingClientRect().bottom - before.lastElementChild.getBoundingClientRect().bottom;
  moved.push(room >= head.getBoundingClientRect().height + parseFloat(style.marginTop));
});
return {last: columns.map((column) => column.lastElementChild?.tagName), moved};""")

    assert not any(re.fullmatch(r"H[1-6]", tag or "") for tag in result["last"])
    assert any(result["moved"])


@needs_browser
def test_a_document_figure_prints_by_its_place_among_the_drawings(tmp_path: Path) -> None:
    """A document has no caption numbers: figure N is the Nth drawing in the built pages,
    a figure that holds a table, directly or nested, not counted. One that is not there
    is named."""
    import pymupdf

    from html_mcp_web.pdf_export import print_figure_pdf

    html = (
        "<!doctype html>\n<title>Runner</title>\n<body>\n"
        f"<p>{SENTENCE * 6}</p>\n"
        '<figure><svg viewBox="0 0 300 100" width="300" height="100"><rect width="300" height="100" fill="#ccc"/></svg></figure>\n'
        "<figure><table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table></figure>\n"
        '<figure><div><table><tr><td><svg width="50" height="50"></svg></td></tr></table></div></figure>\n'
        f"<p>{SENTENCE * 6}</p>\n"
        '<figure><svg viewBox="0 0 200 150" width="200" height="150"><rect width="200" height="150" fill="#ccc"/></svg></figure>\n'
        "</body>\n")
    document = build_document(tmp_path, html)
    with pymupdf.open(stream=print_figure_pdf(document.as_uri(), 2, labelled=False), filetype="pdf") as pdf:
        assert pdf.page_count == 1
        # Chrome rounds a sheet to its own paper units: 0.54 pt over at this height.
        assert abs(pdf[0].rect.width - 150) < 1 and abs(pdf[0].rect.height - 112.5) < 1, pdf[0].rect
    with pytest.raises(ValueError, match="no drawing 3"):
        print_figure_pdf(document.as_uri(), 3, labelled=False)


@needs_browser
def test_a_displayed_equation_takes_no_margin_of_its_own(tmp_path: Path) -> None:
    """The paragraph holds the space around a displayed equation: KaTeX's own 1em margin on
    the display, which the build wraps in a span, adds nothing to it."""
    result = run_in_document(tmp_path, "<!doctype html>\n<title>Eq</title>\n<body>\n<p>Text.</p>\n"
                             "<p class=\"eq\">$$a=b$$</p>\n<p>After.</p>\n</body>\n", """
const display = document.querySelector('main.pages .katex-display');
const eq = display.closest('p');
const style = getComputedStyle(display);
return {margins: [style.marginTop, style.marginBottom],
        above: eq.getBoundingClientRect().top - eq.previousElementSibling.getBoundingClientRect().bottom,
        below: eq.nextElementSibling.getBoundingClientRect().top - eq.getBoundingClientRect().bottom};""")
    assert result["margins"] == ["0px", "0px"]
    assert result["above"] == pytest.approx(8, abs=0.5)
    assert result["below"] == pytest.approx(8, abs=0.5)


@needs_browser
def test_a_block_taller_than_a_page_at_the_end_adds_no_empty_page(tmp_path: Path) -> None:
    """A table taller than a page stands alone on its page, and with nothing after it the
    document ends there."""
    rows = "".join(f"<tr><td>{index}</td><td>Row {index}</td></tr>" for index in range(80))
    html = f"<!doctype html>\n<title>Runner</title>\n<body>\n<p>{SENTENCE}</p>\n<table>{rows}</table>\n</body>\n"
    result = run_in_document(tmp_path, html, """
return Array.from(document.querySelectorAll('main.pages > section.page .column'), (column) =>
  Array.from(column.children, (child) => child.tagName));""")

    assert result == [["P"], ["TABLE"]]


@needs_browser
def test_a_title_block_stays_in_the_documents_column(tmp_path: Path) -> None:
    """The report's title block is the report's: in a document a block of that class is
    one more block of the column, where the export reads it."""
    html = ("<!doctype html>\n<title>Runner</title>\n<body>\n"
            '<div class="title-block"><p>Title block text.</p></div>\n<p>After it.</p>\n</body>\n')
    result = run_in_document(tmp_path, html, """
return {top: Array.from(document.querySelectorAll('.page-top > *'), (child) => child.className),
        column: Array.from(document.querySelectorAll('.column > *'), (child) => child.textContent.trim())};""")

    assert result == {"top": [], "column": ["Title block text.", "After it."]}


# The borders of each cell, row by row: which sides draw a line.
CELL_BORDERS = """
return Array.from(document.querySelectorAll('main.pages table'), (table) => Array.from(table.rows, (row) =>
  Array.from(row.cells, (cell) => {
    const s = getComputedStyle(cell);
    return ['Top', 'Right', 'Bottom', 'Left'].filter((side) => s['border' + side + 'Style'] !== 'none'
      && parseFloat(s['border' + side + 'Width']) > 0).join(' ');
  })));"""


@needs_browser
@pytest.mark.parametrize("tables", ["", ' data-tables="plain"'])
def test_plain_tables_are_ruled_as_a_paper_rules_them(tmp_path: Path, tables: str) -> None:
    """A document draws every cell's grid; data-tables="plain" draws a paper's three rules
    instead, over the first row, under the head and under the last row."""
    html = (f"<!doctype html>\n<title>Runner</title>\n<body{tables}>\n<p>{SENTENCE}</p>\n"
            "<table><thead><tr><th>A</th><th>B</th></tr></thead>"
            "<tbody><tr><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr><tr><td>5</td><td>6</td></tr></tbody></table>\n"
            "<table><tr><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr></table>\n</body>\n")
    result = run_in_document(tmp_path, html, CELL_BORDERS)

    if not tables:
        assert all(sides == "Top Right Bottom Left" for table in result for row in table for sides in row)
        return
    headed, bare = result
    assert headed == [["Top Bottom"] * 2, [""] * 2, [""] * 2, ["Bottom"] * 2]
    assert bare == [["Top"] * 2, ["Bottom"] * 2]


# The page an import of a Word file in US Letter writes: 8.5 by 11 inches, one-inch margins,
# the header and the footer half an inch from the edges.
LETTER = "215.9 279.4 25.4 25.4 25.4 25.4 12.7 12.7"
LETTER_SECTION = ('<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" '
                  'w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>')
BAD_PAGE = "body data-page is eight lengths in mm: width height top right bottom left header footer"


def import_into(project: Path, data: bytes, name: str) -> Path:
    """Import *data*, received as *name*, into *project*, and return the artifact's folder."""
    from html_mcp_web.received.importer import import_file

    return project / import_file(project, project / ".html-mcp-web.yaml", data, name)["folder"]


def word_paragraphs(*inner: str) -> str:
    return "".join(f"<w:p>{runs}</w:p>" for runs in inner)


def word_text(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'


@needs_browser
def test_a_received_page_size_sets_the_page(tmp_path: Path) -> None:
    """A Letter data-page sets the page, its margins and distances, the flow's width and the
    printed sheet. Mutations caught: the page rule losing to the skeleton's
    `main.pages section.page` (written as `section.page`), the margins or the flow left at A4's,
    no @page rule."""
    html = (f'<!doctype html>\n<title>Letter</title>\n<body data-page="{LETTER}">\n'
            f"<header><p>Running head</p></header>\n<p>{SENTENCE * 6}</p>\n</body>\n")
    result = run_in_document(tmp_path, html, """
const page = document.querySelector('main.pages > section.page');
const sheet = page.getBoundingClientRect();
const at = (selector) => {
  const box = document.querySelector(selector).getBoundingClientRect();
  return [box.left - sheet.left, box.top - sheet.top, box.width, box.height];
};
return {style: document.querySelector('style[data-page]')?.textContent ?? null,
        page: [page.offsetWidth, page.offsetHeight], body: at('.page-body'), header: at('.page-header')};""")

    style = result["style"]
    assert style is not None
    assert "main.pages section.page { width: 215.9mm; height: 279.4mm; }" in style
    assert "@page { size: 215.9mm 279.4mm; }" in style
    assert result["page"] == [pytest.approx(816, abs=1), pytest.approx(1056, abs=1)]
    left, top, width, height = result["body"]
    assert (left, top) == (pytest.approx(96, abs=0.5), pytest.approx(96, abs=0.5))
    # 215.9 - 2 x 25.4 = 165.1mm wide, 279.4 - 2 x 25.4 = 228.6mm tall.
    assert (width, height) == (pytest.approx(624.0, abs=0.5), pytest.approx(864.0, abs=0.5))
    assert result["header"][:3] == [pytest.approx(96, abs=0.5), pytest.approx(48, abs=0.5), pytest.approx(624.0, abs=0.5)]


@pytest.mark.parametrize("page", [
    "A4", "215.9 279.4 25.4 25.4 25.4 25.4 12.7", "215.9 279.4 25.4 25.4 25.4 25.4 12.7 12.7 1",
    "215.9mm 279.4 25.4 25.4 25.4 25.4 12.7 12.7", "-215.9 279.4 25.4 25.4 25.4 25.4 12.7 12.7",
    "2e2 279.4 25.4 25.4 25.4 25.4 12.7 12.7", "nan 279.4 25.4 25.4 25.4 25.4 12.7 12.7",
    "0 279.4 25.4 25.4 25.4 25.4 12.7 12.7", "215.9 0 25.4 25.4 25.4 25.4 12.7 12.7",
    "215.9 279.4 25.4 25.4 25.4 25.4 12.7 12.7;}",
])
def test_a_bad_page_value_stops_the_build(tmp_path: Path, page: str) -> None:
    """data-page is eight plain lengths in mm, the page's width and height above zero; anything
    else, which would be written into the page's style, stops the build. Mutations caught: a
    count other than eight accepted, a unit, sign, exponent or nan read as a number, a zero
    page accepted."""
    from html_mcp_web.template_content import parse_document_content

    content = tmp_path / "content.html"
    content.write_text(f'<!doctype html>\n<title>Letter</title>\n<body data-page="{page}">\n<p>Text.</p>\n</body>\n',
                       encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(BAD_PAGE)):
        parse_document_content(content)


def test_an_edit_that_cannot_be_written_back_stops_the_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two received paragraphs swapped: the build stops with the diff's message, so the agent
    learns it before the owner presses Export, and writes nothing. Mutation caught: the build
    not comparing an imported content with its record."""
    engine = importlib.import_module("html_mcp_web.document.build")
    monkeypatch.setattr(engine, "set_pages", lambda document: document.read_text(encoding="utf-8"))
    from tests.received import word_docx

    folder = import_into(tmp_path, word_docx(word_paragraphs(word_text("First"), word_text("Second"))), "memo.docx")
    content = folder / "content.html"
    lines = content.read_text(encoding="utf-8").split("\n")
    first, second = (index for index, line in enumerate(lines) if line.startswith("<p data-src"))
    lines[first], lines[second] = lines[second], lines[first]
    content.write_text("\n".join(lines), encoding="utf-8")
    output = folder / "document.html"

    with pytest.raises(ValueError, match="moved; an imported document keeps its blocks in their received order"):
        engine.build(content, output, SKIN)
    assert not output.exists()


def test_an_imported_document_marks_what_the_agent_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The build marks each block the agent left as received and each edited locked item, gives
    the vocabulary its look, and an edited locked item does not stop it. Mutations caught: every
    block marked received, the edited paragraph marked, locked_errors stopping the build,
    received.css left out or read for a new document."""
    engine = importlib.import_module("html_mcp_web.document.build")
    monkeypatch.setattr(engine, "set_pages", lambda document: document.read_text(encoding="utf-8"))
    from tests.received import word_docx

    inserted = '<w:ins w:id="1" w:author="Kim"><w:r><w:t>added</w:t></w:r></w:ins>'
    body = (word_paragraphs(word_text("Kept as received."), word_text("Edited by the agent."),
                            word_text("Holds ") + inserted)
            + "<w:tbl><w:tr><w:tc>" + word_paragraphs(word_text("Cell")) + "</w:tc></w:tr></w:tbl>")
    folder = import_into(tmp_path, word_docx(body), "memo.docx")
    content = folder / "content.html"
    source = content.read_text(encoding="utf-8")
    assert source.count("Edited by the agent.") == 1 and source.count(">added<") == 1
    content.write_text(source.replace("Edited by the agent.", "Edited, by the agent.")
                       .replace(">added<", ">added more<"), encoding="utf-8")
    output = folder / "document.html"

    engine.build(content, output, SKIN)

    built = output.read_text(encoding="utf-8")
    flow = built[built.index('id="report-flow"'):]
    marked = {src: tag for tag, src in re.findall(r'<(\w+) data-src="([^"]+)"[^>]*?\bdata-received\b', flow)}
    assert marked == {"/0/0": "p", "/0/3": "table", "/0/3/0": "tr", "/0/3/0/0": "td", "/0/3/0/0/0": "p"}, marked
    assert re.search(r'<span data-src="/0/2/1" data-locked="tracked insertion"[^>]*\bdata-locked-edited\b', flow)
    assert flow.count("data-locked-edited") == 1
    assert '[data-locked="tracked deletion"]' in built and "[data-label]" in built
    assert "<style data-page>" in built


@needs_browser
def test_new_documents_carry_none_of_it(tmp_path: Path) -> None:
    """A document written for html-mcp builds as before: no page style, no received marks, no
    received look, and its math drawn. Mutations caught: the page style or received.css written
    for every document, math=False passed for every document."""
    document = build_document(tmp_path, "<!doctype html>\n<title>Memo</title>\n<body>\n<h1>Memo</h1>\n"
                                        "<p>The area grows as $x^2$ does.</p>\n</body>\n")

    built = document.read_text(encoding="utf-8")
    assert "<style data-page>" not in built
    assert "data-received" not in built and "data-locked-edited" not in built
    assert "[data-locked" not in built
    assert 'class="katex' in built


@needs_browser
def test_received_dollars_stay_text(tmp_path: Path) -> None:
    """An imported document draws no math: a received paragraph holding two dollar signs is
    text, as the sender wrote it. Mutation caught: math=True kept for an imported document."""
    from tests.received import word_docx

    folder = import_into(tmp_path, word_docx(word_paragraphs(word_text("가격 $100, 할인 $20"))), "가격.docx")
    output = folder / "document.html"
    importlib.import_module("html_mcp_web.document.build").build(folder / "content.html", output, SKIN)

    browser = launch()
    try:
        browser.navigate(output.as_uri())
        result = browser.execute_script(
            "return {math: document.querySelectorAll('.katex').length,"
            " text: document.querySelector('.column').textContent.replace(/\\s+/g, ' ').trim()};")
    finally:
        browser.quit()
    assert result == {"math": 0, "text": "가격 $100, 할인 $20"}
