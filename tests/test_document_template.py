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

    return project / import_file(project, project / ".html-mcp-web.yaml", data, name, native=False)["folder"]


def word_paragraphs(*inner: str) -> str:
    return "".join(f"<w:p>{runs}</w:p>" for runs in inner)


def word_text(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'


def build_import(folder: Path) -> Path:
    """Build the imported document in *folder* with the neutral skin; return the built file."""
    output = folder / "document.html"
    importlib.import_module("html_mcp_web.document.build").build(folder / "content.html", output, SKIN)
    return output


def open_built(document: Path, script: str):
    browser = launch()
    try:
        browser.set_window_rect(width=1200, height=900)
        browser.navigate(document.as_uri())
        for _ in range(50):
            if browser.execute_script("return document.fonts.status === 'loaded'"):
                break
            time.sleep(0.2)
        return browser.execute_script(script)
    finally:
        browser.quit()


@needs_browser
def test_a_received_page_size_sets_the_page(tmp_path: Path) -> None:
    """A Word file on Letter sets the page, its margins and distances, the flow's width and the
    printed sheet, and its header and footer, left as received, are marked received on every
    page. Mutations caught: the page rule losing to the skeleton's `main.pages section.page`
    (written as `section.page`), the body, header, footer or flow left at A4's, no @page rule,
    the header and footer left out of the received marking."""
    from tests.received import word_docx

    data = word_docx(word_paragraphs(*(word_text(f"{index} {SENTENCE * 4}") for index in range(12))),
                     section=LETTER_SECTION, header=word_paragraphs(word_text("Running head")),
                     footer=word_paragraphs(word_text("Page foot")))
    document = build_import(import_into(tmp_path, data, "letter.docx"))
    result = open_built(document, """
const pages = Array.from(document.querySelectorAll('main.pages > section.page'));
const sheet = pages[0].getBoundingClientRect();
const at = (selector) => {
  const box = pages[0].querySelector(selector).getBoundingClientRect();
  return [box.left - sheet.left, box.top - sheet.top, box.width, box.height];
};
const running = Array.from(document.querySelectorAll('.page-header p, .page-footer p'));
return {style: document.querySelector('style[data-page]')?.textContent ?? null, pages: pages.length,
        page: [pages[0].offsetWidth, pages[0].offsetHeight], body: at('.page-body'), header: at('.page-header'),
        footer: sheet.bottom - pages[0].querySelector('.page-footer').getBoundingClientRect().bottom,
        flow: getComputedStyle(document.querySelector('#report-flow')).width,
        running: running.length, unmarked: running.filter((p) => !p.hasAttribute('data-received')).length};""")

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
    assert result["footer"] == pytest.approx(48, abs=0.5)
    assert result["flow"] == "624px"
    assert result["pages"] > 1 and result["running"] == 2 * result["pages"] and result["unmarked"] == 0, result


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
        parse_document_content(content, imported=True)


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


@pytest.mark.parametrize("attribute", ["data-page", "data-look"])
def test_a_page_setting_is_an_imports_alone(tmp_path: Path, attribute: str) -> None:
    """data-page and data-look describe a received file's sheet and defaults; a document
    written for html-mcp is set on A4 and exports on A4, so either on its body stops the build.
    Mutation caught: the attribute read whatever the content is."""
    from html_mcp_web.template_content import parse_document_content

    content = tmp_path / "content.html"
    content.write_text(f'<!doctype html>\n<title>Memo</title>\n<body {attribute}="x">\n<p>Text.</p>\n</body>\n',
                       encoding="utf-8")
    with pytest.raises(ValueError, match=f"body {attribute} is an imported document's own"):
        parse_document_content(content)


@pytest.mark.parametrize("page", ["215.9 279.4 25.4 100 25.4 115.9 12.7 12.7", "215.9 279.4 140 25.4 139.4 25.4 5 5"])
def test_a_page_with_no_text_area_stops_the_build(tmp_path: Path, page: str) -> None:
    """Margins that leave no width or no height for text are refused, never written as a
    negative width the browser drops for A4's. Mutation caught: the room check left out or
    made strict (a text area of exactly zero accepted)."""
    from html_mcp_web.template_content import parse_document_content

    content = tmp_path / "content.html"
    content.write_text(f'<!doctype html>\n<title>Letter</title>\n<body data-page="{page}">\n<p>Text.</p>\n</body>\n',
                       encoding="utf-8")
    with pytest.raises(ValueError, match="the page leaves no room for text"):
        parse_document_content(content, imported=True)


NUMBERING = ('<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
             '<w:lvlText w:val="%1."/></w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>')


def refused_import(tmp_path: Path) -> Path:
    """An import holding a numbered paragraph, a field, a tracked insertion and a plain one."""
    from tests.received import word_docx

    body = ('<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>'
            + word_text("Numbered") + "</w:p>"
            + "<w:p>" + word_text("Name: ") + '<w:sdt><w:sdtPr><w:tag w:val="name"/></w:sdtPr><w:sdtContent>'
            + word_text("Kim") + "</w:sdtContent></w:sdt></w:p>"
            + "<w:p>" + word_text("Holds ") + '<w:ins w:id="1" w:author="Kim"><w:r><w:t>added</w:t></w:r></w:ins></w:p>'
            + word_paragraphs(word_text("Plain one."), word_text("Plain two.")))
    return import_into(tmp_path, word_docx(body, numbering=NUMBERING), "memo.docx")


def edit_content(folder: Path, old: str, new: str) -> None:
    content = folder / "content.html"
    text = content.read_text(encoding="utf-8")
    assert old in text, old
    content.write_text(text.replace(old, new, 1), encoding="utf-8")


@pytest.mark.parametrize(("change", "message"), [
    (lambda folder: edit_content(folder, "<span data-label>1.</span>", ""), "list label \"1.\" was removed"),
    (lambda folder: edit_content(folder, 'data-page="210 297', 'data-page="211 297'), "the page setting changed"),
    (lambda folder: edit_content(folder, 'data-field="text" data-name="name">Kim', 'data-locked="field">Kim'),
     "became a locked item"),
    (lambda folder: edit_content(folder, 'data-locked="tracked insertion">added', 'data-field="text">added'),
     "became a field"),
    (lambda folder: edit_content(folder, "</body>", "</body>\nloose"), "text outside the body"),
    (lambda folder: edit_content(folder, "Plain one.", "Plain&#1;one."), "control character \\(U\\+0001\\)"),
    (lambda folder: edit_content(folder, "Plain one.", "Plain\x01one."), "control character \\(U\\+0001\\)"),
    # A new-document mistake in an import is reported as the import's: compare reads first.
    (lambda folder: edit_content(folder, "</body>", '<section data-title="Part"><p>x</p></section>\n</body>'),
     "a new section cannot be added to an imported document"),
    (lambda folder: edit_content(folder, "</body>", "<hr>\n</body>"), "a new hr cannot be added to an imported document"),
    (lambda folder: (folder / "received.json").write_text("{", encoding="utf-8"), "is missing or damaged"),
    (lambda folder: (folder / "received.docx").write_bytes((folder / "received.docx").read_bytes() + b"\0"),
     "received.docx changed since it was imported"),
])
def test_each_refusal_stops_the_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change, message) -> None:
    """Every class of change the export cannot write stops the build with its own message, and
    nothing is written: a label, the page, a field or locked item swapped, text outside the
    body, a control character written or referenced, a block a new document may hold, a
    damaged record and a received file replaced since the import. Mutations caught: the
    received file not checked against its sha256, parse_document_content's new-document
    advice given before compare's."""
    engine = importlib.import_module("html_mcp_web.document.build")
    monkeypatch.setattr(engine, "set_pages", lambda document: document.read_text(encoding="utf-8"))
    folder = refused_import(tmp_path)
    change(folder)
    output = folder / "document.html"

    with pytest.raises(ValueError, match=message):
        engine.build(folder / "content.html", output, SKIN)
    assert not output.exists()


def narrow_docx() -> bytes:
    from tests.received import word_docx

    return word_docx(word_paragraphs(word_text("Text.")), section=LETTER_SECTION.replace('w:left="1440"', 'w:left="11000"'))


def narrow_hwpx() -> bytes:
    from tests.received import SECT_PR, hangul_hwpx

    section = SECT_PR.replace('left="8504"', 'left="60000"')
    return hangul_hwpx('<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
                       f'<hp:run charPrIDRef="0">{section}<hp:t>글.</hp:t></hp:run></hp:p>')


@pytest.mark.parametrize(("make", "name"), [(narrow_docx, "narrow.docx"), (narrow_hwpx, "narrow.hwpx")])
def test_a_page_with_no_text_area_is_refused_by_an_import(tmp_path: Path, make, name: str) -> None:
    """A received Word or Hangul file whose margins leave no width for text is refused before
    the import writes anything. Mutation caught: the import writing a page the build then
    refuses."""
    from html_mcp_web.received.package import ReceivedFileError

    with pytest.raises(ReceivedFileError, match=f"{name}: the page leaves no room for text"):
        import_into(tmp_path, make(), name)
    assert not (tmp_path / "artifacts").exists()


@needs_browser
def test_the_received_vocabulary_has_its_look(tmp_path: Path) -> None:
    """Read from the built page's computed style: a locked item stands in a dashed grey box with
    grey text, a tracked deletion is struck through and an insertion is not, a picture keeps
    its size and takes no border, a field has its yellow ground and an empty one shows its
    placeholder, a tab is 2em wide and a label stands 0.5em before its text, a struck highlighted
    run is drawn struck on its ground and a hidden run (Task 14b) draws nothing, not even the
    locked box. Mutations caught: any rule of received.css dropped or given another value,
    :not(img) dropped."""
    from tests.documents import png_bytes
    from tests.received import word_docx

    image = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
    picture = ('<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="1828800" '
               'cy="914400"/><wp:docPr id="1" name="Picture 1"/><a:graphic '
               'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData '
               'uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic '
               'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:nvPicPr><pic:cNvPr id="1" '
               'name="a.png"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="rId10"/><a:stretch>'
               '<a:fillRect/></a:stretch></pic:blipFill><pic:spPr/></pic:pic></a:graphicData></a:graphic>'
               "</wp:inline></w:drawing></w:r>")
    body = ('<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>' + word_text("Item")
            + "</w:p><w:p>" + word_text("Before ")
            + '<w:ins w:id="1" w:author="Kim"><w:r><w:t>added</w:t></w:r></w:ins>'
            + '<w:del w:id="2" w:author="Kim"><w:r><w:delText>gone</w:delText></w:r></w:del>'
            + '<w:r><w:tab/><w:t>after</w:t></w:r></w:p><w:p>'
            + '<w:sdt><w:sdtPr><w:tag w:val="t"/></w:sdtPr><w:sdtContent>' + word_text("filled")
            + '</w:sdtContent></w:sdt><w:sdt><w:sdtPr><w:tag w:val="n"/><w:placeholder><w:docPart w:val="X"/>'
            + "</w:placeholder><w:showingPlcHdr/></w:sdtPr><w:sdtContent>" + word_text("Type a name")
            + f"</w:sdtContent></w:sdt></w:p><w:p>{picture}</w:p>"
            + '<w:p><w:r><w:rPr><w:strike/><w:highlight w:val="yellow"/></w:rPr><w:t>struck</w:t></w:r>'
            + '<w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden</w:t></w:r></w:p>')
    data = word_docx(body, numbering=NUMBERING, media={"image1.png": png_bytes()},
                     rels=f'<Relationship Id="rId10" Type="{image}" Target="media/image1.png"/>')
    document = build_import(import_into(tmp_path, data, "look.docx"))
    look = open_built(document, """
const one = (selector) => getComputedStyle(document.querySelector(selector));
const kind = (name) => one(`.column [data-locked="${name}"]`);
const size = parseFloat(one('.column p').fontSize);
const picture = document.querySelector('.column img[data-locked="picture"]');
const empty = document.querySelector('.column [data-field][data-placeholder]');
return {
  deletion: [kind('tracked deletion').textDecorationLine, kind('tracked deletion').borderTopStyle,
             kind('tracked deletion').borderTopColor, kind('tracked deletion').color],
  insertion: [kind('tracked insertion').textDecorationLine, kind('tracked insertion').borderTopWidth],
  picture: [picture.offsetWidth, picture.offsetHeight, getComputedStyle(picture).borderTopStyle],
  field: one('.column [data-field]').backgroundColor,
  placeholder: [getComputedStyle(empty, '::before').content, getComputedStyle(empty, '::before').color],
  tab: [one('.column [data-tab]').display, parseFloat(one('.column [data-tab]').width) / size],
  label: parseFloat(one('.column [data-label]').marginRight) / size,
  struck: [one('.column [data-run][style*="line-through"]').textDecorationLine,
           one('.column [data-run][style*="line-through"]').backgroundColor],
  hidden: [kind('hidden text').display,
           document.querySelector('.column [data-locked="hidden text"]').getBoundingClientRect().width],
};""")

    assert look["deletion"] == ["line-through", "dashed", "rgb(153, 153, 153)", "rgb(102, 102, 102)"]
    assert look["insertion"] == ["none", "1px"]
    assert look["picture"] == [192, 96, "none"]
    assert look["field"] == "rgb(255, 246, 194)"
    assert look["placeholder"] == ['"Type a name"', "rgb(136, 136, 136)"]
    assert look["tab"] == ["inline-block", pytest.approx(2, abs=0.01)]
    assert look["label"] == pytest.approx(0.5, abs=0.01)
    assert look["struck"] == ["line-through", "rgb(255, 255, 0)"]
    assert look["hidden"] == ["none", 0]


WORD_DEFAULTS = ('<w:docDefaults><w:rPrDefault><w:rPr><w:sz w:val="20"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
                 '<w:spacing w:after="160" w:line="259" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>')
LOOK_STYLE = """
const look = (element) => {
  const style = getComputedStyle(element);
  return [style.fontFamily.split(',')[0], style.fontSize, style.lineHeight, style.paddingBottom, style.textAlign];
};
const parts = (selector) => Array.from(document.querySelectorAll(selector), look);
return {body: parts('.column > p[data-block="0"]'), edited: parts('.column > p[data-block="1"]'),
        cell: parts('.column td p'), cellBox: parts('.column td'), header: parts('.page-header p'),
        serif: getComputedStyle(document.documentElement).getPropertyValue('--serif').split(',')[0].trim()};"""


@needs_browser
@pytest.mark.parametrize(("half_points", "look", "size", "line"), [
    # 10pt is 13.33px and 1.24 x 13.33px is 16.53px; 11pt, which a table's 10pt would hide not.
    ("20", "serif 10 1.24 0 8 left", "13.3333px", "16.5333px"),
    ("22", "serif 11 1.24 0 8 left", "14.6667px", "18.1867px"),
])
def test_a_received_document_is_drawn_in_its_own_defaults(tmp_path: Path, half_points: str, look: str, size: str,
                                                         line: str) -> None:
    """Read from the built page's computed style: a Word file whose defaults are 10pt, Word's
    1.08 lines and 8pt after draws its paragraphs, its cells and its header in them, left
    aligned and in the serif face; a paragraph the agent edited keeps the same look as its
    received neighbour. Mutations caught: the look scoped to [data-received], the skeleton's
    11pt, 16.5pt pitch, justification, 10pt tables or 9pt sans header kept."""
    from tests.received import word_docx

    body = (word_paragraphs(word_text(SENTENCE), word_text("Edited " + SENTENCE))
            + "<w:tbl><w:tr><w:tc>" + word_paragraphs(word_text("Cell")) + "</w:tc></w:tr></w:tbl>")
    styles = WORD_DEFAULTS.replace('<w:sz w:val="20"/>', f'<w:sz w:val="{half_points}"/>')
    folder = import_into(tmp_path, word_docx(body, styles=styles, header=word_paragraphs(word_text("Head"))),
                         "memo.docx")
    assert f'data-look="{look}"' in (folder / "content.html").read_text(encoding="utf-8")
    edit_content(folder, "Edited The", "Edited, the")
    found = open_built(build_import(folder), LOOK_STYLE)

    # 8pt after is 10.67px.
    expected = [found["serif"], size, line, "10.6667px", "left"]
    assert found["body"] == [expected] and found["edited"] == [expected], found
    assert found["cell"] == [expected], found
    assert found["cellBox"][0][1:3] == [size, line], found
    assert found["header"] and all(look[:3] == expected[:3] for look in found["header"]), found


@needs_browser
def test_a_received_hangul_document_is_drawn_in_its_own_defaults(tmp_path: Path) -> None:
    """A Hangul file whose 바탕글 is 10pt at 160% and justified draws its text so. Mutation
    caught: Hangul's percent read as Word's multiple of a single line."""
    from tests.received import SECT_PR, hangul_hwpx

    column = '<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/></hp:ctrl>'
    text = "위원회는 매달 첫 월요일에 모여 지난 회의록을 읽고 나서 새 안건을 다룬다. " * 3
    data = hangul_hwpx("".join(
        '<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
        f'<hp:run charPrIDRef="0">{inner}<hp:t>{text}</hp:t></hp:run></hp:p>' for inner in (SECT_PR + column, "")))
    found = open_built(build_import(import_into(tmp_path, data, "양식.hwpx")), LOOK_STYLE)

    assert found["body"] == [[found["serif"], "13.3333px", "21.3333px", "0px", "justify"]], found


@needs_browser
def test_received_gaps_add_as_in_word(tmp_path: Path) -> None:
    """In an import a paragraph's space after (padding-bottom) and the next one's space before
    (margin-top) add, as Word adds them: 8pt after and 6pt before stand 14pt apart on every page,
    the pour stretching none of them to fill a column's foot; a column's last block takes no
    space after; a cell's paragraph has the same spacing. (The pour stretches no gap in a
    one-column document already: report/build.py returns before spreading.) Mutations caught:
    space after as a margin (the gap collapses to 8pt), the last block's padding kept, the
    spacing left off cell paragraphs."""
    from tests.received import word_docx

    styles = ('<w:docDefaults><w:pPrDefault><w:pPr><w:spacing w:before="120" w:after="160"/></w:pPr></w:pPrDefault>'
              '</w:docDefaults>')
    body = (word_paragraphs(*(word_text(f"{index} {SENTENCE * (1 + index % 4)}") for index in range(16)))
            + "<w:tbl><w:tr><w:tc>" + word_paragraphs(word_text("Cell")) + "</w:tc></w:tr></w:tbl>")
    found = open_built(build_import(import_into(tmp_path, word_docx(body, styles=styles), "gaps.docx")), """
const gaps = [];
for (const column of document.querySelectorAll('.column')) {
  const blocks = Array.from(column.children);
  for (let at = 1; at < blocks.length; at += 1) {
    if (blocks[at].tagName !== 'P' || blocks[at - 1].tagName !== 'P') continue;
    const above = blocks[at - 1].getBoundingClientRect().bottom - parseFloat(getComputedStyle(blocks[at - 1]).paddingBottom);
    gaps.push(Math.round((blocks[at].getBoundingClientRect().top - above) * 100) / 100);
  }
}
const cell = getComputedStyle(document.querySelector('.column td p'));
return {pages: document.querySelectorAll('main.pages > section.page').length, gaps: [...new Set(gaps)],
        last: Array.from(document.querySelectorAll('.column'), (column) => getComputedStyle(column.lastElementChild).paddingBottom),
        cell: [cell.marginTop, cell.paddingBottom]};""")

    assert found["pages"] > 1, found
    # 14pt is 18.67px.
    assert found["gaps"] == [pytest.approx(18.67, abs=0.02)], found
    assert set(found["last"]) == {"0px"}, found
    assert found["cell"] == ["8px", "10.6667px"], found


@needs_browser
def test_a_paragraphs_own_spacing_is_drawn(tmp_path: Path) -> None:
    """Read from the built page's computed style: in a file of Word's defaults (11pt Calibri,
    1.08 lines, 8pt after) a "No Spacing" paragraph draws no space after on Calibri's single
    line, a double-spaced one with 24pt after draws both, and an exact 15pt line draws 15pt.
    Mutation caught: a paragraph's own space after or line spacing not drawn."""
    from tests.received import word_docx

    styles = ('<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:asciiTheme="minorHAnsi" w:hAnsiTheme="minorHAnsi"/>'
              '<w:sz w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
              '<w:spacing w:after="160" w:line="259" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
              '<w:style w:type="paragraph" w:styleId="NoSpacing"><w:name w:val="No Spacing"/>'
              '<w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr></w:style>')
    body = ('<w:p><w:pPr><w:pStyle w:val="NoSpacing"/></w:pPr>' + word_text("No spacing.") + "</w:p>"
            '<w:p><w:pPr><w:spacing w:after="480" w:line="480" w:lineRule="auto"/></w:pPr>' + word_text("Double.")
            + '</w:p><w:p><w:pPr><w:spacing w:line="300" w:lineRule="exact"/></w:pPr>' + word_text("Exact.") + "</w:p>"
            + word_paragraphs(word_text("Plain.")))
    found = open_built(build_import(import_into(tmp_path, word_docx(body, styles=styles), "spacing.docx")), """
return Array.from(document.querySelectorAll('.column > p'), (p) => {
  const style = getComputedStyle(p);
  return [p.textContent.trim(), style.paddingBottom, style.lineHeight];
});""")

    # 11pt is 14.67px: 1.22 x 14.67 = 17.89px, 2.44 x 14.67 = 35.79px, 1.32 x 14.67 = 19.36px.
    assert found == [["No spacing.", "0px", "17.8933px"], ["Double.", "32px", "35.7867px"],
                     ["Exact.", "10.6667px", "20px"], ["Plain.", "0px", "19.36px"]], found


def test_two_builds_of_one_document_at_once_each_pour_their_own_file(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """The review server and the command line can build one artifact at the same time: a build
    that runs while another is setting its pages leaves the other's pour file alone. Mutation
    caught: one fixed pour file name per main file, which the inner build removed under the
    outer one (FileNotFoundError)."""
    engine = importlib.import_module("html_mcp_web.document.build")
    content = tmp_path / "content.html"
    content.write_text('<!doctype html>\n<meta charset="utf-8">\n<title>Memo</title>\n'
                       '<body data-lang="en">\n<p>Text.</p>\n</body>\n', encoding="utf-8")
    output = tmp_path / "document.html"
    calls = []

    def set_pages(document: Path) -> str:
        calls.append(document)
        if len(calls) == 1:
            engine.build(content, output, SKIN)
        return document.read_text(encoding="utf-8")

    monkeypatch.setattr(engine, "set_pages", set_pages)
    engine.build(content, output, SKIN)
    assert len(calls) == 2 and calls[0] != calls[1]
    assert "Text." in output.read_text(encoding="utf-8")
    assert not list(tmp_path.glob(".*pour*"))


def test_a_hangul_check_buttons_caption_is_drawn_beside_its_box(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """Final review Minor 5. Catches: a Hangul checkBtn's caption kept only as data-name and
    never drawn, so "□ 예 □ 아니오" made of check buttons showed two bare boxes; the caption is
    the sender's and changes nothing the agent may edit (a changed one stops the build)."""
    pytest.importorskip("hwpx")
    engine = importlib.import_module("html_mcp_web.document.build")
    monkeypatch.setattr(engine, "set_pages", lambda document: document.read_text(encoding="utf-8"))
    from tests.received import SECT_PR, hangul_hwpx
    from tests.test_hwpx_import import COLPR, p, r, t

    boxes = "".join(f'<hp:checkBtn caption="{caption}" value="UNCHECKED" name="b{n}"/>'
                    for n, caption in enumerate(("예", "아니오")))
    folder = import_into(tmp_path, hangul_hwpx(p(r(SECT_PR + COLPR + t("동의 여부: ") + boxes))), "동의서.hwpx")
    content = folder / "content.html"
    text = content.read_text(encoding="utf-8")
    assert re.findall(r'<input [^>]*data-caption="([^"]*)"', text) == ["예", "아니오"]
    content.write_text(text.replace('data-caption="예">', 'data-caption="예" checked>', 1), encoding="utf-8")
    engine.build(content, folder / "document.html", SKIN)
    built = (folder / "document.html").read_text(encoding="utf-8")
    assert re.findall(r'<span class="checkbox-caption" data-received>([^<]*)</span>', built) == ["예", "아니오"]

    content.write_text(text.replace('data-caption="예"', 'data-caption="네"'), encoding="utf-8")
    with pytest.raises(ValueError, match="changed its name, caption, placeholder or choices"):
        engine.build(content, folder / "document.html", SKIN)


def hangul_table(rows: list[tuple[int, str]]) -> str:
    """A Hangul table of one column after another, each row (height, cells as (col, text, rowspan))."""
    from tests.test_hwpx_import import p, sized, tbl, r

    return p(r(tbl(["".join(sized(col, number, text, 14400, height // rowspan, rowspan=rowspan) for col, text, rowspan in cells)
                    for number, (height, cells) in enumerate(rows)], 2)))


def hangul_read_view(folder: Path, data: bytes) -> Path:
    from html_mcp_web.received.importer import import_file

    return build_import(folder / import_file(folder, folder / ".html-mcp-web.yaml", data, "form.hwpx")["folder"])


@needs_browser
def test_a_received_table_goes_on_over_the_page(tmp_path: Path) -> None:
    """The Read view of a Hangul file cuts a table between two rows, keeps its columns on both
    pages and goes on with the cell that spans the cut. Mutations caught: the table left whole,
    running over the page's foot; the rest without its columns; a row or a word lost or doubled;
    a cell over the cut left out, which moves the rest of its row one column left; a Hangul word
    given a hyphen where it breaks."""
    pytest.importorskip("hwpx")
    from tests.received import hangul_hwpx

    rows = [(7200, [(0, "긴낱말을좁은칸에넣으면두줄로나뉘고붙임표는없다" if number == 0 else f"왼{number}", 1), (1, f"오{number}", 1)]) for number in range(8)]
    rows += [(7200, [(0, "걸침", 4), (1, "오8", 1)])] + [(7200, [(1, f"오{number}", 1)]) for number in range(9, 14)][:3]
    rows += [(7200, [(0, f"왼{number}", 1), (1, f"오{number}", 1)]) for number in range(12, 16)]
    result = open_built(hangul_read_view(tmp_path, hangul_hwpx(hangul_table(rows))), """
return Array.from(document.querySelectorAll('main.pages > section.page')).map((page) => {
  const foot = page.querySelector('.page-body').getBoundingClientRect().bottom + 1;
  return Array.from(page.querySelectorAll('table')).map((table) => ({
    inside: table.getBoundingClientRect().bottom <= foot,
    columns: table.querySelectorAll('col').length,
    hyphens: table.querySelectorAll('.ln.h').length,
    rows: Array.from(table.rows, (row) => Array.from(row.cells, (cell) => [cell.textContent.trim(), cell.rowSpan,
      Math.round((cell.getBoundingClientRect().left - table.getBoundingClientRect().left) / table.getBoundingClientRect().width * 2)])),
  }));
}).filter((tables) => tables.length > 0);""")
    assert len(result) == 2 and all(len(tables) == 1 for tables in result)
    tables = [tables[0] for tables in result]
    assert all(table["inside"] and table["columns"] == 2 and table["hyphens"] == 0 for table in tables)
    cells = [cell for table in tables for row in table["rows"] for cell in row]
    assert [text for text, _, at in cells if at == 1] == [f"오{number}" for number in range(16)]
    assert [text for text, _, at in cells if at == 0 and text] == [
        "긴낱말을좁은칸에넣으면두줄로나뉘고붙임표는없다", *(f"왼{number}" for number in range(1, 8)), "걸침", *(f"왼{number}" for number in range(12, 16))]
    before, after = tables[0]["rows"][-1], tables[1]["rows"][0]
    spans = [cell[1] for table in tables for row in table["rows"] for cell in row if cell[0] == "걸침" or cell[0] == ""]
    assert sum(spans) == 4 and before and after[0][2] == 0


@needs_browser
def test_a_cut_leaves_a_merged_cell_room_for_its_words(tmp_path: Path) -> None:
    """Tables with a head of merged cells, met by the page's foot at different heights. Mutations
    caught: a cut inside the head, whose words then run past the foot; an empty paragraph with no
    line of its own."""
    pytest.importorskip("hwpx")
    from tests.received import hangul_hwpx
    from tests.test_hwpx_import import p, r, sized, t, tbl

    words = "연구 개발비 외의 지원금 " * 5
    head = [sized(0, 0, words, 5000, 400, rowspan=4) + sized(1, 0, "가", 20000, 400)]
    head += [sized(1, row, "나", 20000, 400) for row in (1, 2, 3)]
    rows = head + [sized(0, row, "다", 5000, 1500) + sized(1, row, "라", 20000, 1500) for row in (4, 5)]
    part = p(r(tbl(rows, 2))) + p(r()) * 3 + p(r(t("사이 글")))
    result = open_built(hangul_read_view(tmp_path, hangul_hwpx(part * 14)), """
const pages = Array.from(document.querySelectorAll('main.pages > section.page'));
return {
  past: pages.map((page) => Math.max(...Array.from(page.querySelectorAll('td, td > p'), (part) => part.getBoundingClientRect().bottom))
    - page.querySelector('.page-body').getBoundingClientRect().bottom).filter((over) => over > 1),
  empty: Math.min(...Array.from(document.querySelectorAll('.column > p[data-src]'), (line) => line.getBoundingClientRect().height)),
  pages: pages.length,
  heads: Array.from(document.querySelectorAll('td')).filter((cell) => cell.textContent.includes('지원금')).length,
};""")
    assert result["pages"] > 3 and result["heads"] == 14
    assert result["past"] == [] and result["empty"] > 10
