import os
from pathlib import Path

import pytest

from html_mcp_web.template_content import parse_template_content

REPO = Path(__file__).resolve().parents[1]
# The template shims import the engine from this checkout, whichever package is installed.
BUILD_ENV = {**os.environ, "PYTHONPATH": str(REPO)}



def test_nested_section_markup_stays_inside_page_body(tmp_path: Path) -> None:
    content_file = tmp_path / "content.html"
    content_file.write_text('''<!doctype html>
<title>Nested content</title>
<body data-author="Researcher" data-meta="Lab|Date">
  <aside class="script"><p>Cover script.</p></aside>
  <section data-title="Page">
    <div><section class="card"><p>Nested section.</p></section></div>
    <aside class="script"><p>Page script.</p></aside>
  </section>
</body>
''', encoding="utf-8")

    content = parse_template_content(content_file)

    assert content.author == "Researcher"
    assert content.metadata == ["Lab", "Date"]
    assert content.cover_script_html == "<p>Cover script.</p>"
    assert content.sections[0].title == "Page"
    assert '<section class="card"><p>Nested section.</p></section>' in content.sections[0].body_html
    assert "Page script" not in content.sections[0].body_html
    assert content.sections[0].script_html == "<p>Page script.</p>"


def test_a_row_starting_under_a_spanned_cell_marks_its_column(tmp_path: Path) -> None:
    """The first column is aligned by :first-child, so a row whose first column is
    spanned from above names its first cell's real column for the style to use. Rows in
    the header count their own spans, and a span stops at its row group."""
    content = tmp_path / "content.html"
    content.write_text('''<title>T</title><body data-author="A" data-meta="B">
<section data-title="Table"><table>
<thead><tr><th rowspan="2">Design</th><th rowspan="2">STA</th><th colspan="2">Time</th></tr>
<tr><th>init</th><th>sum</th></tr></thead>
<tbody><tr><td rowspan="2">aes</td><td>custom</td><td>31</td><td>818</td></tr>
<tr><td>OpenSTA</td><td>22</td><td>1510</td></tr>
<tr><td colspan="2">all</td><td>53</td><td>2328</td></tr></tbody>
</table></section></body>''', encoding="utf-8")
    body = parse_template_content(content).sections[0].body_html
    assert '<tr><th>init</th>' not in body and '<tr><th data-column="3">init</th>' in body
    assert '<tr><td data-column="2">OpenSTA</td>' in body
    assert '<tr><td rowspan="2">aes</td>' in body and '<tr><td colspan="2">all</td>' in body
    assert body.count("data-column") == 2
    content.write_text(content.read_text(encoding="utf-8").replace('rowspan="2">aes', 'rowspan="two">aes'),
                       encoding="utf-8")
    with pytest.raises(ValueError, match='rowspan is a whole number, not "two"'):
        parse_template_content(content)


def test_page_kinds_carry_their_own_attributes(tmp_path: Path) -> None:
    content_file = tmp_path / "content.html"
    content_file.write_text('''<!doctype html>
<title>Deck</title>
<body data-author="Researcher" data-meta="Lab" data-sub="Second cover line">
  <section data-layout="contents" data-title="Contents"><ol><li>One</li></ol></section>
  <section data-layout="divider" data-no="01"><p class="label">Part</p></section>
  <section data-title="Body"><p>Text.</p></section>
</body>
''', encoding="utf-8")

    content = parse_template_content(content_file)

    assert content.subtitle == "Second cover line"
    assert [section.layout for section in content.sections] == ["contents", "divider", "body"]
    assert content.sections[1].title == ""
    assert content.sections[1].attributes["data-no"] == "01"
    assert content.sections[2].layout == "body"


def test_only_a_numbered_divider_marks_its_capsule(tmp_path: Path) -> None:
    import subprocess
    import sys

    content_file = tmp_path / "content.html"
    content_file.write_text('''<!doctype html>
<title>Deck</title>
<body data-author="Researcher" data-meta="Lab">
  <section data-layout="divider" data-no="01"><p class="label">Numbered</p></section>
  <section data-layout="divider"><p class="label">Plain</p></section>
</body>
''', encoding="utf-8")
    template = Path(__file__).resolve().parent.parent / "templates" / "neutral-slides"
    output = tmp_path / "slides.html"
    subprocess.run(
        [sys.executable, str(template / "build.py"), str(content_file), str(output)],
        check=True, capture_output=True, env=BUILD_ENV,
    )

    built = output.read_text(encoding="utf-8")
    # The skin reserves room for the number only on a numbered capsule, so a plain one
    # centres its label between equal sides.
    assert '<div class="cap numbered"><span class="no">01</span>' in built
    assert '<div class="cap">\n<p class="label">Plain</p>' in built


def test_a_titled_page_still_requires_its_title(tmp_path: Path) -> None:
    content_file = tmp_path / "content.html"
    content_file.write_text(
        '<title>Deck</title><body data-author="R" data-meta="Lab"><section><p>Text.</p></section></body>',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="data-title"):
        parse_template_content(content_file)


def test_shipped_slide_template_builds_every_page_kind(tmp_path: Path) -> None:
    import subprocess
    import sys

    template = Path(__file__).resolve().parent.parent / "templates" / "neutral-slides"
    output = tmp_path / "slides.html"
    subprocess.run(
        [sys.executable, str(template / "build.py"), str(template / "content.html"), str(output)],
        check=True, capture_output=True, env=BUILD_ENV,
    )

    built = output.read_text(encoding="utf-8")
    assert '<div class="sub">' in built
    assert 'class="page contents"' in built
    assert 'class="page divider"' in built
    # The opening summary stays under the title; the blocks that share the remaining
    # height sit inside .rest.
    body = built.split('<div class="body" data-layout-guard>')[1].split("</div>\n      <footer")[0]
    assert body.index('<p class="lead">') < body.index('<div class="rest">')
    assert '<div class="grid3">' in body.split('<div class="rest">')[1]
    assert built.count("data-layout-guard") == len(
        parse_template_content(template / "content.html").sections
    )
    # No math in the sample deck, so the KaTeX bundle stays out and the file stays small.
    # The skeleton names .katex-display to size display equations, so the bundle's own
    # markers are what tell it apart from that one selector.
    assert "renderMathInElement" not in built
    assert "KaTeX_Main" not in built
    # No wrapped svg label either, so the wrap script stays out too.
    assert "getSubStringLength" not in built
    assert output.stat().st_size < 100_000


def test_math_deck_carries_katex_offline(tmp_path: Path) -> None:
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<title>Math</title>
<body data-author="R" data-meta="Lab">
<section data-title="Formula"><p>Ratio $\\frac{a}{b}$ and $$\\sum_i x_i$$</p></section>
</body>
''', encoding="utf-8")
    output = tmp_path / "slides.html"
    build(content, output, Path(__file__).resolve().parent.parent / "templates" / "neutral-slides")

    built = output.read_text(encoding="utf-8")
    assert "renderMathInElement(document.body" in built
    # Every font the stylesheet names is embedded; nothing points outside the file.
    assert built.count("data:font/woff2;base64,") == 20
    assert "url(fonts/" not in built
    assert "https://" not in built.split("<style>", 1)[1].split("</style>", 1)[0]
    # The renderer runs at the end of the body, so it has finished before load fires
    # and a print snapshot sees rendered math.
    assert built.index("renderMathInElement") > built.index("</main>")


def test_a_formula_in_a_figure_goes_in_a_foreign_object(tmp_path: Path) -> None:
    """The renderer puts HTML in place of a formula and an svg <text> draws none, so a
    formula there vanished. It stops the build, naming the formula, and a lone dollar in
    a label is no formula. A formula in a <foreignObject> builds, lifted into a layer
    over the svg in the viewBox's units, with an unfilled rect keeping its place."""
    from html_mcp_web.slides.build import build

    content = tmp_path / "content.html"
    deck = ('<title>Deck</title><body data-author="R" data-meta="Lab"><section data-title="Figure">'
            '<svg viewBox="10 0 300 100"><text x="14" y="20">{label}</text>'
            '<foreignObject x="14" y="40" width="200" height="40"><div>$C_{{tot}}$</div></foreignObject>'
            '</svg></section></body>')
    skin = REPO / "templates" / "neutral-slides"
    content.write_text(deck.format(label="cost in $ per unit"), encoding="utf-8")
    build(content, tmp_path / "slides.html", skin)
    built = (tmp_path / "slides.html").read_text(encoding="utf-8")
    pages = built.split('<main class="pages">')[1].split("</main>")[0]
    assert "foreignobject" not in pages.lower() and "renderMathInElement" in built
    assert ('<rect x="14" y="40" width="200" height="40" fill="none" data-html-slot></rect></svg>'
            '<div class="svg-html-layer" data-viewbox="300 100" style="width: 300px; height: 100px">'
            '<div class="svg-html-box" style="left: 4px; top: 40px; width: 200px; height: 40px">'
            '<div>$C_{tot}$</div></div></div></div>') in built
    assert '<div class="svg-html"><svg viewbox="10 0 300 100">' in built and "svg-html-layer\")" in built
    content.write_text(deck.format(label=r"total $C = \sum C_i$"), encoding="utf-8")
    with pytest.raises(ValueError, match=r'the formula "\$C = \\sum C_i\$" in an svg <text> is not drawn'):
        build(content, tmp_path / "slides.html", skin)
    # The layer needs the viewBox's units and the svg's own placement of them.
    figure = deck.format(label="plain")
    for wrong, message in ((figure.replace(' viewBox="10 0 300 100"', ""), "needs a viewBox"),
                           (figure.replace("<foreignObject", "<g><foreignObject").replace("</foreignObject>", "</foreignObject></g>"),
                            "directly in its <svg>"),
                           (figure.replace("<svg", "<p><svg").replace("</svg>", "</svg></p>"), "outside a <p>"),
                           (figure.replace('height="40"', 'height="forty"'), 'number for height, not "forty"')):
        content.write_text(wrong, encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            build(content, tmp_path / "slides.html", skin)


def test_a_generic_family_is_set_in_the_face_the_layout_embeds(tmp_path: Path) -> None:
    """A figure label written in monospace is drawn in the embedded code face, which every
    browser has, and an HTML label's style likewise. A list takes the face of its first
    generic family, and matplotlib's list of named faces takes sans-serif. A deck, which
    embeds no serif, stops on serif."""
    from html_mcp_web.report.build import build as report
    from html_mcp_web.slides.build import build as deck

    content = tmp_path / "content.html"
    page = ('<title>Faces</title><body data-author="R" data-meta="Lab"><section data-title="Figure">'
            '<svg viewBox="0 0 300 100"><g font-family="{family}"><text x="10" y="20">Question:</text></g>'
            '<foreignObject x="10" y="40" width="200" height="40"><div style="font-size: 8px; font-family: {family}">Answer:</div>'
            '</foreignObject></svg></section></body>')
    content.write_text(page.format(family="monospace"), encoding="utf-8")
    report(content, tmp_path / "report.html", REPO / "templates" / "neutral-report")
    built = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert '<g style="font-family: var(--mono)">' in built
    assert '<div style="font-size: 8px; font-family: var(--mono)">' in built
    assert 'font-family: "Deck Mono"' in built
    for family, var in (("Courier New, monospace", "--mono"), ("'DejaVu Sans', 'Bitstream Vera Sans', sans-serif", "--sans"),
                        ("STIXGeneral", "--sans"), ("Georgia, serif, monospace", "--serif")):
        content.write_text(page.format(family=family), encoding="utf-8")
        report(content, tmp_path / "report.html", REPO / "templates" / "neutral-report")
        assert f'<g style="font-family: var({var})">' in (tmp_path / "report.html").read_text(encoding="utf-8")
    content.write_text(page.format(family="serif"), encoding="utf-8")
    with pytest.raises(ValueError, match="faces it embeds"):
        deck(content, tmp_path / "out.html", REPO / "templates" / "neutral-slides")


def test_a_centred_label_is_one_line_of_plain_text(tmp_path: Path) -> None:
    """data-center measures a label as one run in its own font, so the build stops on one
    holding markup, broken into lines or written on another element. A foreignObject's
    data-center goes with its HTML into the layer, and only a document that centres
    carries the script."""
    from html_mcp_web.slides.build import build

    content = tmp_path / "content.html"
    deck = ('<title>Deck</title><body data-author="R" data-meta="Lab"><section data-title="Figure">'
            '<svg viewBox="0 0 300 100"><circle cx="20" cy="20" r="10"/>{label}'
            '<foreignObject x="14" y="40" width="200" height="40" data-center="y"><div>$x$</div></foreignObject>'
            '</svg></section></body>')
    skin = REPO / "templates" / "neutral-slides"
    content.write_text(deck.format(label='<text x="20" y="20" data-center>+</text>'), encoding="utf-8")
    build(content, tmp_path / "slides.html", skin)
    built = (tmp_path / "slides.html").read_text(encoding="utf-8")
    assert '<div class="svg-html-box" style="left: 14px; top: 40px; width: 200px; height: 40px" data-center="y">' in built
    assert "const centerText" in built
    for label, message in (('<text x="20" y="20" data-center><tspan>+</tspan></text>', "holds markup"),
                           ('<text x="20" y="20" data-center data-wrap="40">a b</text>', "is one line"),
                           ('<text x="20" y="20" data-center="middle">+</text>', 'data-center="middle"'),
                           ('<rect x="0" y="0" width="5" height="5" data-center/>', "on a <rect>")):
        content.write_text(deck.format(label=label), encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            build(content, tmp_path / "slides.html", skin)
    content.write_text(deck.format(label='<text x="20" y="20">+</text>').replace(' data-center="y"', ""), encoding="utf-8")
    build(content, tmp_path / "slides.html", skin)
    assert "const centerText" not in (tmp_path / "slides.html").read_text(encoding="utf-8")


def test_skin_fonts_are_embedded_like_katex_fonts(tmp_path: Path) -> None:
    from html_mcp_web.slides import build

    skin = tmp_path / "skin"
    (skin / "fonts").mkdir(parents=True)
    # Any bytes will do for the embedding rule; the browser is not asked to read them here.
    (skin / "fonts" / "Body-Regular.woff2").write_bytes(b"wOF2fake-regular")
    (skin / "fonts" / "Body-Bold.woff2").write_bytes(b"wOF2fake-bold")
    (skin / "skin.css").write_text('''
@font-face { font-family: "Body"; font-weight: 400; src: url(fonts/Body-Regular.woff2) format("woff2"); }
@font-face { font-family: "Body"; font-weight: 700; src: url("fonts/Body-Bold.woff2") format("woff2"), url(fonts/Body-Bold.ttf) format("truetype"); }
:root { --font: "Body", sans-serif; }
''', encoding="utf-8")
    content = tmp_path / "content.html"
    content.write_text(
        '<title>Deck</title><body data-author="R" data-meta="Lab"><section data-title="A"><p>Text.</p></section></body>',
        encoding="utf-8",
    )
    output = tmp_path / "slides.html"
    build(content, output, skin)

    built = output.read_text(encoding="utf-8")
    assert built.count("data:font/woff2;base64,") == 2
    assert "url(fonts/" not in built and 'url("fonts/' not in built
    assert "truetype" not in built


def test_shared_metadata_is_required(tmp_path: Path) -> None:
    content_file = tmp_path / "content.html"
    content_file.write_text(
        '<title>Missing metadata</title><body><section data-title="Page"></section></body>',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="data-author and data-meta"):
        parse_template_content(content_file)


def test_the_body_chooses_plain_tables_or_leaves_them_to_the_skin(tmp_path: Path) -> None:
    """data-tables names how every table of the document is drawn. "plain" is the one look it
    names, so a misspelt value stops the build instead of leaving the skin's look in place."""
    content_file = tmp_path / "content.html"
    page = '<title>T</title><body data-author="A" data-meta="B"{}><section data-title="P"></section></body>'
    for attribute, tables in (("", ""), (' data-tables="plain"', "plain")):
        content_file.write_text(page.format(attribute), encoding="utf-8")
        assert parse_template_content(content_file).tables == tables
    content_file.write_text(page.format(' data-tables="paper"'), encoding="utf-8")
    with pytest.raises(ValueError, match='data-tables is "plain" or left out, not "paper"'):
        parse_template_content(content_file)


@pytest.mark.parametrize("opening", ["", '<p class="lead">Opening.</p>'])
def test_takeaway_is_outside_the_spread_and_uses_skin_lead_style(tmp_path: Path, opening: str) -> None:
    from html_mcp_web.slides import build
    from lxml import html

    content = tmp_path / "content.html"
    content.write_text(f'''<title>Deck</title><body data-author="R" data-meta="Date">
<section data-title="Result">{opening}<div><p>Evidence.</p></div>
<p id="conclusion" class="takeaway"><strong>Result</strong> &amp; meaning.</p>
<!-- A source note after the last block. --></section></body>''', encoding="utf-8")
    output = tmp_path / "slides.html"
    build(content, output, REPO / "templates" / "neutral-slides")
    body = html.fromstring(output.read_text(encoding="utf-8")).find('.//div[@class="body"]')
    closing = body[-1]
    assert closing.tag == "p" and closing.attrib["id"] == "conclusion"
    assert closing.attrib["class"] == "lead takeaway"
    assert closing.text_content() == "Result & meaning."
    rest = body.find('div[@class="rest"]')
    assert not rest.xpath('.//*[@id="conclusion"]')
    assert "Evidence." in rest.text_content()


def test_a_footnote_mark_may_stand_anywhere_on_its_page(tmp_path: Path) -> None:
    """A mark counts wherever it stands on its page: one in the lead finds its footnote at the
    foot of the body and one in a column finds its own, written with an entity, at the foot of
    the column, while one in the takeaway without a footnote stops the build."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(
        '<title>Deck</title><body data-author="R" data-meta="Date">'
        '<section data-title="Bread"><p class="lead">Which loaf rose most?<sup class="fn">*</sup></p>'
        '<div class="two"><div><p>Proof it twice.<sup class="fn">&dagger;</sup></p>'
        '<p class="footnote"><sup class="fn">†</sup> Once in the bowl, once in the tin.</p></div>'
        '<div><p>Bake it hot.</p></div></div>'
        '<p class="footnote"><sup class="fn">*</sup> By height, at the middle.</p>'
        '<p class="takeaway">Proof longer.<sup class="fn">‡</sup></p></section></body>', encoding="utf-8")
    with pytest.raises(ValueError, match='the mark ‡ has no footnote on the page "Bread"'):
        build(content, tmp_path / "slides.html", REPO / "templates" / "neutral-slides")
    content.write_text(content.read_text(encoding="utf-8").replace(
        '<p class="takeaway">Proof longer.<sup class="fn">‡</sup></p>', '<p class="takeaway">Proof longer.</p>'),
        encoding="utf-8")
    build(content, tmp_path / "slides.html", REPO / "templates" / "neutral-slides")
    built = (tmp_path / "slides.html").read_text(encoding="utf-8")
    assert built.count('class="footnote"') == 2


@pytest.mark.parametrize(("content_html", "message"), [
    ('<p>Rest it.<sup class="fn">*</sup></p>', 'the mark \\* has no footnote on the page "Bread"'),
    ('<p>Rest it.</p><p class="footnote"><sup class="fn">*</sup> An hour.</p>',
     'the footnote \\* marks nothing on the page "Bread"'),
    ('<p>Rest it.<sup class="fn">*</sup></p><p class="footnote"><sup class="fn">*</sup> An hour.</p><p>Bake it.</p>',
     "a p.footnote stands outside any card, among the last blocks of the body or of a column of two"),
    ('<p>Rest it.<sup class="fn">*</sup></p><p class="footnote"><sup class="fn">*</sup> An hour.</p><p>Bake it.<sup class="fn">**</sup></p>'
     '<p class="footnote"><sup class="fn">**</sup> Hot.</p>', "a p.footnote stands outside any card, among the last blocks of the body or of a column of two"),
    ('<div class="two"><div class="card"><p>Rest it.<sup class="fn">*</sup></p><p class="footnote"><sup class="fn">*</sup> An hour.</p></div>'
     '<div><p>Bake it.</p></div></div>', "a p.footnote stands outside any card, among the last blocks of the body or of a column of two"),
    ('<p>Rest it.<sup class="fn">*</sup> Bake it.<sup class="fn">**</sup></p><p class="footnote"><sup class="fn">*</sup> An hour.</p>'
     '<p class="footnote"><sup class="fn">†</sup> Hot.</p>',
     'the mark \\*\\* has no footnote and the footnote † marks nothing on the page "Bread"'),
    ('<div class="card"><p>Rest it.<sup class="fn">*</sup></p><p class="footnote"><sup class="fn">*</sup> An hour.</p></div>',
     "a p.footnote stands outside any card, among the last blocks of the body or of a column of two"),
    ('<p>Rest it.<sup class="fn">*</sup></p><p class="footnote">* An hour.</p>',
     'a p.footnote opens with its mark, as <sup class="fn">'),
    ('<div class="two"><div><p>Rest it.<sup class="fn">*</sup></p><p class="footnote"><sup class="fn">*</sup> An hour.</p></div>'
     '<div><p>Bake it.</p><p class="footnote"><sup class="fn">*</sup> Hot.</p></div></div>',
     "two footnotes share a mark"),
])
def test_a_footnote_and_its_mark_go_together(tmp_path: Path, content_html: str, message: str) -> None:
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(f'<title>Deck</title><body data-author="R" data-meta="Date">'
                       f'<section data-title="Bread">{content_html}</section></body>', encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        build(content, tmp_path / "slides.html", REPO / "templates" / "neutral-slides")


@pytest.mark.parametrize("section", [
    '<section data-title="Bread"><p>Rest it.</p><aside class="script"><p>See <sup class="fn">*</sup>.</p></aside></section>',
    '<section data-layout="divider" data-no="01"><p class="label">Bread<sup class="fn">*</sup></p></section>',
])
def test_a_footnote_belongs_to_the_content_of_a_body_page(tmp_path: Path, section: str) -> None:
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(f'<title>Deck</title><body data-author="R" data-meta="Date">{section}</body>', encoding="utf-8")
    with pytest.raises(ValueError, match="a footnote and its mark belong in the content of a body page"):
        build(content, tmp_path / "slides.html", REPO / "templates" / "neutral-slides")


@pytest.mark.parametrize(("content_html", "message"), [
    ('<p>Rest it.</p><figcaption>The dough.</figcaption>', "a figcaption stands in a figure, under its picture"),
    ('<figure><figcaption>The dough.</figcaption><img src="dough.png" alt=""></figure>',
     "a figure holds one img or svg and then its figcaption"),
    ('<figure><img src="dough.png" alt=""></figure>', "a figure holds one img or svg and then its figcaption"),
    ('<figure><img src="dough.png" alt=""><img src="loaf.png" alt=""><figcaption>Both.</figcaption></figure>',
     "a figure holds one img or svg and then its figcaption"),
    ('<figure><table><tr><td>1</td></tr></table><figcaption>Weights.</figcaption></figure>',
     "a figure holds one img or svg and then its figcaption"),
])
def test_a_figure_holds_one_picture_and_its_caption(tmp_path: Path, content_html: str, message: str) -> None:
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(f'<title>Deck</title><body data-author="R" data-meta="Date">'
                       f'<section data-title="Bread">{content_html}</section></body>', encoding="utf-8")
    with pytest.raises(ValueError, match=f'{message}, on the page "Bread"'):
        build(content, tmp_path / "slides.html", REPO / "templates" / "neutral-slides")


@pytest.mark.parametrize("content_html", [
    '<p class="takeaway">Conclusion.</p><p>Later body.</p>',
    '<p class="takeaway">One.</p><p class="takeaway">Two.</p>',
    '<div class="takeaway">Conclusion.</div>',
])
def test_takeaway_requires_one_final_paragraph(tmp_path: Path, content_html: str) -> None:
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(f'<title>Deck</title><body data-author="R" data-meta="Date">'
                       f'<section data-title="Result">{content_html}</section></body>', encoding="utf-8")
    with pytest.raises(ValueError, match="one final p.takeaway"):
        build(content, tmp_path / "slides.html", REPO / "templates" / "neutral-slides")


def test_a_deck_with_a_wrapped_label_carries_the_wrap_script(tmp_path: Path) -> None:
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<title>Wrap</title>
<body data-author="R" data-meta="Lab">
<section data-title="Figure"><svg viewBox="0 0 200 100"><text x="4" y="20" data-wrap="190">a label</text></svg></section>
</body>
''', encoding="utf-8")
    output = tmp_path / "slides.html"
    build(content, output, Path(__file__).resolve().parent.parent / "templates" / "neutral-slides")

    built = output.read_text(encoding="utf-8")
    # The breaker and the script that drives it run at the end of the body, like the math
    # renderer, so the lines are in place before load fires.
    assert built.index("texLineBreak_lib") > built.index("</main>")
    assert built.index("texLineBreak_hyphens_en-us") > built.index("</main>")

    # A label given a box instead of a width brings them along the same way.
    content.write_text(content.read_text(encoding="utf-8").replace('data-wrap="190"', 'data-fit="190x40"'),
                       encoding="utf-8")
    build(content, output, Path(__file__).resolve().parent.parent / "templates" / "neutral-slides")
    assert "texLineBreak_lib" in output.read_text(encoding="utf-8")


def test_an_appendix_is_counted_apart_from_the_deck(tmp_path: Path) -> None:
    """An appendix is opened when a question calls for it, so the pages the audience is
    told to expect stop before it. Its own pages carry a count of their own, since a page
    numbered past the total reads as a mistake."""
    from html_mcp_web.slides import build

    def deck(marker: str) -> str:
        content = tmp_path / "content.html"
        content.write_text(f'''<!doctype html>
<title>Counted</title>
<body data-author="R" data-meta="Lab">
<section data-title="First"><p>One.</p></section>
<section data-title="Second"><p>Two.</p></section>
<section data-layout="divider" data-no="A"{marker}><p class="label">Appendix</p></section>
<section data-title="Held back"><p>Only if asked.</p></section>
</body>
''', encoding="utf-8")
        output = tmp_path / "slides.html"
        build(content, output, Path(__file__).resolve().parent.parent / "templates" / "neutral-slides")
        return output.read_text(encoding="utf-8")

    import re
    marked = re.findall(r'<span class="pageno">([^<]*)</span>', deck(' data-appendix'))
    # Cover and two pages are what the audience is shown; the divider opens the appendix.
    assert marked == ["1 / 3", "2 / 3", "3 / 3", "A1 / A2", "A2 / A2"], marked

    # The same deck without the marker counts the whole of itself: a divider parts one
    # chapter from the next as often as it opens an appendix, so it changes nothing by
    # itself.
    plain = re.findall(r'<span class="pageno">([^<]*)</span>', deck(""))
    assert plain == ["1 / 5", "2 / 5", "3 / 5", "4 / 5", "5 / 5"], plain


def test_a_section_names_a_page_kind_the_deck_draws(tmp_path: Path) -> None:
    """A misspelt data-layout drew a body page without a word, so the page kind the author
    meant was lost unseen. Only the kinds a deck draws are taken, and an outline page, which
    carries a title bar, needs its title as a body page does."""
    content_file = tmp_path / "content.html"
    page = '<title>T</title><body data-author="A" data-meta="B"><section {}></section></body>'
    content_file.write_text(page.format('data-layout="outlines" data-title="Outline"'), encoding="utf-8")
    with pytest.raises(ValueError, match='data-layout is one of body, closing, contents, divider, outline, not "outlines"'):
        parse_template_content(content_file)
    content_file.write_text(page.format('data-layout="outline"'), encoding="utf-8")
    with pytest.raises(ValueError, match="data-title"):
        parse_template_content(content_file)


def outline_deck(tmp_path: Path, sections: str) -> str:
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(f'''<!doctype html>
<title>Talk</title>
<body data-author="Presenter" data-meta="Lab|Day">
{sections}
</body>
''', encoding="utf-8")
    output = tmp_path / "slides.html"
    build(content, output, REPO / "templates" / "neutral-slides")
    return output.read_text(encoding="utf-8")


PARTS = ('<ul><li>Background</li><li>Method <b>A</b>\n<ul><li>Model</li><li>Training</li></ul></li>'
         '<li>Results</li></ul>')


def test_an_outline_page_repeats_the_parts_and_marks_the_one_about_to_begin(tmp_path: Path) -> None:
    """A talk that repeats one outline page before each part copied the list onto every one
    of them and marked the current part with a style of its own. The first outline page holds
    the list, a later one holds nothing and names the part about to begin, and the builder
    draws each with the list and that part marked. The name is the part's own text, without
    its sub-items, and one that matches no part stops the build with the parts it could be."""
    import re

    built = outline_deck(tmp_path, f'''<section data-layout="outline" data-title="Outline">{PARTS}</section>
<section data-title="Background"><p>Why.</p></section>
<section data-layout="outline" data-title="Outline" data-current=" Method   A "></section>
<section data-title="Method"><p>How.</p></section>
<section data-layout="outline" data-title="Outline" data-current="Results"></section>''')
    lists = re.findall(r'<ul class="outline">.*?</ul>\s*</div>', built, re.S)
    assert len(lists) == 3, built
    assert "current" not in lists[0]
    assert re.search(r'<li class="current">Method <b>A</b>\s*<ul><li>Model</li>', lists[1]), lists[1]
    assert lists[1].count("current") == 1
    assert '<li class="current">Results</li>' in lists[2] and lists[2].count("current") == 1
    assert built.count("<h2>Outline</h2>") == 3

    with pytest.raises(ValueError, match='"Methods" names none of the parts: "Background", "Method A", "Results"'):
        outline_deck(tmp_path, f'<section data-layout="outline" data-title="Outline" data-current="Methods">{PARTS}</section>')
    with pytest.raises(ValueError, match="the first outline page holds the ul of the parts"):
        outline_deck(tmp_path, '<section data-layout="outline" data-title="Outline" data-current="Method"></section>')
    with pytest.raises(ValueError, match="one ul of the parts"):
        outline_deck(tmp_path, f'<section data-layout="outline" data-title="Outline"><p>Parts</p>{PARTS}</section>')


def test_a_closing_page_is_drawn_as_the_cover_and_ends_the_talk(tmp_path: Path) -> None:
    """A talk ended on a divider holding "Thank you", which opens a numbered part and looks
    nothing like the cover the audience saw first. A closing page is the cover's layout with
    its line in the band and the body's author and meta lines under it, counted as the last
    page of the talk, before any appendix. A closing page that does not end the talk stops
    the build."""
    import re

    built = outline_deck(tmp_path, '''<section data-title="Results"><p>Done.</p></section>
<section data-layout="closing"></section>
<section data-layout="divider" data-appendix><p class="label">Appendix</p></section>
<section data-title="Held back"><p>Only if asked.</p></section>''')
    covers = re.findall(r'<section class="page cover( closing)?">(.*?)</section>', built, re.S)
    assert [kind for kind, _ in covers] == ["", " closing"], covers
    closing = covers[1][1]
    assert "<h1>Thank you!</h1>" in closing
    assert '<div class="who">Presenter</div>' in closing and "Lab<br>" in closing
    assert re.findall(r'<span class="pageno">([^<]*)</span>', built) == ["1 / 3", "2 / 3", "3 / 3", "A1 / A2", "A2 / A2"]

    said = outline_deck(tmp_path, '<section data-title="Results"><p>Done.</p></section>'
                                  '<section data-layout="closing"><p class="label">Questions?</p></section>')
    assert "<h1>Questions?</h1>" in said
    for sections in ('<section data-layout="closing"></section><section data-title="After"><p>More.</p></section>',
                     '<section data-layout="closing"></section><section data-layout="closing"></section>'):
        with pytest.raises(ValueError, match="one closing page, as the last page before any appendix"):
            outline_deck(tmp_path, sections)
    with pytest.raises(ValueError, match="nothing or one p.label"):
        outline_deck(tmp_path, '<section data-layout="closing"><p>Thanks</p></section>')


def test_contents_item_with_a_sub_list_wraps_its_own_text() -> None:
    from html_mcp_web.slides.build import contents_list

    built, columns = contents_list('''<ol>
  <li>Speed
    <ul><li>Direct Wire Model</li><li>Overall</li></ul>
  </li>
  <li><span class="venue">Venue</span>Name<ul><li>Part</li></ul></li>
  <li>Summary</li>
</ol>''', None)

    assert ('<li class="has-sub"><span class="entry">Speed\n    </span>'
            '<ul><li>Direct Wire Model</li><li>Overall</li></ul></li>') in built
    assert '<li class="has-sub"><span class="entry"><span class="venue">Venue</span>Name</span><ul>' in built
    # Sub-items under more than one outer item leave the column count to the page, which
    # may set two, so the text of an item without sub-items becomes one entry too.
    assert columns is None
    assert '<li><span class="entry">Summary</span></li>' in built
    with pytest.raises(ValueError, match="one ul of sub-items"):
        contents_list("<ol><li>Speed<ul><li>Part</li></ul>after</li></ol>", None)
    with pytest.raises(ValueError, match="one ul of sub-items"):
        contents_list("<ol><li>Speed<ol><li>Part</li></ol></li></ol>", None)


def test_contents_columns_are_left_to_the_page_unless_data_columns_names_a_count() -> None:
    from html_mcp_web.slides.build import contents_list

    nested = "<ol><li>One<ul><li>a</li></ul></li><li>Two</li></ol>"
    plain = "<ol><li>One</li><li>Two</li></ol>"
    assert contents_list(nested, None)[1] is None
    assert contents_list(nested, "1") == ('<ol><li class="has-sub"><span class="entry">One</span>'
                                          '<ul><li>a</li></ul></li><li>Two</li></ol>', 1)
    # One outer item has nothing to split, and a plain list stays whole unless asked.
    assert contents_list("<ol><li>One<ul><li>a</li><li>b</li></ul></li></ol>", None)[1] == 1
    assert contents_list(plain, None) == (plain, 1)
    assert contents_list(plain, "2") == ('<ol><li><span class="entry">One</span></li>'
                                         '<li><span class="entry">Two</span></li></ol>', 2)
    for wrong in ("two", "0", "10"):
        with pytest.raises(ValueError, match="data-columns"):
            contents_list(plain, wrong)


def test_a_contents_list_continued_on_another_page_starts_its_counter_where_it_left_off() -> None:
    from html_mcp_web.slides.build import contents_list

    assert contents_list('<ol start="3"><li>Speed</li></ol>', None)[0] == (
        '<ol start="3" style="counter-reset: item 2"><li>Speed</li></ol>')
    assert contents_list('<ol start="3" style="margin: 0;"><li>Speed</li></ol>', None)[0] == (
        '<ol start="3" style="margin: 0; counter-reset: item 2"><li>Speed</li></ol>')
    for wrong in ("0", "three", "-1"):
        with pytest.raises(ValueError, match="contents <ol start>"):
            contents_list(f'<ol start="{wrong}"><li>Speed</li></ol>', None)


def test_contents_data_scale_marks_the_area_and_takes_only_a_positive_number(tmp_path: Path) -> None:
    from html_mcp_web.slides.build import build

    skin = REPO / "templates" / "neutral-slides"
    content = tmp_path / "content.html"
    deck = '''<title>Deck</title><body data-author="R" data-meta="Lab">
<section data-layout="contents" data-scale="{}"><ol><li>One</li></ol></section></body>'''
    content.write_text(deck.format("0.8"), encoding="utf-8")
    build(content, tmp_path / "slides.html", skin)
    built = (tmp_path / "slides.html").read_text(encoding="utf-8")
    assert '<div class="wide scaled" data-layout-guard style="--contents-scale: 0.8">' in built
    # The scaled list sits in a wrapper that takes no height in the flow.
    assert '<div class="list"><ol>' in built
    content.write_text(deck.replace(' data-scale="{}"', ""), encoding="utf-8")
    build(content, tmp_path / "slides.html", skin)
    assert 'class="list"' not in (tmp_path / "slides.html").read_text(encoding="utf-8")
    for wrong in ("small", "0", "-1"):
        content.write_text(deck.format(wrong), encoding="utf-8")
        with pytest.raises(ValueError, match="data-scale"):
            build(content, tmp_path / "slides.html", skin)


def test_citations_number_by_first_use_and_list_on_their_page(tmp_path: Path) -> None:
    from html_mcp_web.slides.build import build

    skin = REPO / "templates" / "neutral-slides"
    content = tmp_path / "content.html"
    deck = '''<title>Deck</title><body data-author="R" data-meta="Lab">
<ol class="references">
  <li id="elmore">W. C. Elmore, 1948.</li>
  <li id="obrien">P. R. O'Brien and T. L. Savarino, 1989.</li>
</ol>
<section data-title="One"><p>Effective load <cite>obrien</cite>.</p>{one}</section>
<section data-title="Two"><p>Moment <cite>elmore, obrien</cite>.</p></section>
</body>'''
    content.write_text(deck.format(one=""), encoding="utf-8")
    build(content, tmp_path / "slides.html", skin)
    built = (tmp_path / "slides.html").read_text(encoding="utf-8")
    one, two = built.split('<h2>Two</h2>')
    # Numbers follow the first citation in the deck, and each page lists only its own.
    assert 'Effective load <span class="cite">[1]</span>' in one
    assert '<p class="refs"><span>[1] P. R. O\'Brien and T. L. Savarino, 1989.</span></p>' in one
    assert 'Moment <span class="cite">[2, 1]</span>' in two
    assert ('<p class="refs"><span>[1] P. R. O\'Brien and T. L. Savarino, 1989.</span>'
            '<span>[2] W. C. Elmore, 1948.</span></p>') in two
    for wrong, message in (('<p><cite>missing</cite></p>', "does not define"),
                           ('<aside class="script"><p><cite>elmore</cite></p></aside>', "belongs in the content")):
        content.write_text(deck.format(one=wrong), encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            build(content, tmp_path / "slides.html", skin)
    content.write_text(deck.format(one="").replace(
        '<section data-title="Two">', '<section data-layout="contents"><ol><li><cite>elmore</cite></li></ol></section>'
        '<section data-title="Two">'), encoding="utf-8")
    with pytest.raises(ValueError, match="belongs in the content"):
        build(content, tmp_path / "slides.html", skin)


def test_a_citation_inside_an_svg_is_a_tspan_numbered_with_the_rest(tmp_path: Path) -> None:
    """An HTML span inside an svg <text> ends the drawing where the browser reads it, so a
    citation there becomes a tspan. It takes its number in document order with the
    citations around it and is listed on its page like them."""
    from html_mcp_web.slides.build import build

    content = tmp_path / "content.html"
    content.write_text('''<title>Deck</title><body data-author="R" data-meta="Lab">
<ol class="references">
  <li id="elmore">W. C. Elmore, 1948.</li>
  <li id="obrien">P. R. O'Brien and T. L. Savarino, 1989.</li>
</ol>
<section data-title="One"><svg viewBox="0 0 300 40"><text x="4" y="20" data-wrap="290">Shielding <cite>obrien, elmore</cite> holds</text><rect x="0" y="0" width="300" height="40"/></svg>
<p>Moment <cite>elmore</cite>.</p></section>
</body>''', encoding="utf-8")
    build(content, tmp_path / "slides.html", REPO / "templates" / "neutral-slides")
    built = (tmp_path / "slides.html").read_text(encoding="utf-8")
    assert '<text x="4" y="20" data-wrap="290">Shielding <tspan class="cite">[1, 2]</tspan> holds</text>' in built
    assert 'Moment <span class="cite">[2]</span>' in built
    assert ('<p class="refs"><span>[1] P. R. O\'Brien and T. L. Savarino, 1989.</span>'
            '<span>[2] W. C. Elmore, 1948.</span></p>') in built


def test_references_need_an_id_each_and_once(tmp_path: Path) -> None:
    content_file = tmp_path / "content.html"
    deck = '<title>Deck</title><body data-author="R" data-meta="Lab"><ol class="references">{}</ol><section data-title="P"><p>x</p></section></body>'
    content_file.write_text(deck.format('<li id="a">A</li>'), encoding="utf-8")
    assert parse_template_content(content_file).references == {"a": "A"}
    for wrong, message in (('<li>A</li>', "li with an id"), ('<li id="a">A</li><li id="a">B</li>', "defined twice")):
        content_file.write_text(deck.format(wrong), encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            parse_template_content(content_file)


def test_the_authoring_skeleton_keeps_its_lead_under_the_title(tmp_path: Path) -> None:
    from html_mcp_web.slides.build import build

    # The skeleton in the authoring guide carries a comment before its lead. Copied as it
    # is, the lead still stays with the title rather than joining the spread content.
    guide = (REPO / "templates" / "README.md").read_text(encoding="utf-8")
    skeleton = guide.split("```html\n", 1)[1].split("```", 1)[0]
    content = tmp_path / "content.html"
    content.write_text(skeleton, encoding="utf-8")
    build(content, tmp_path / "slides.html", REPO / "templates" / "neutral-slides")
    body = (tmp_path / "slides.html").read_text(encoding="utf-8").split('<div class="body" data-layout-guard>')[1]
    assert body.index('<p class="lead">Page introduction.</p>') < body.index('<div class="rest">')


def test_the_rows_of_th_at_the_top_become_the_head(tmp_path: Path) -> None:
    """Leading rows of th cells are the table's head with or without thead: they move into
    a thead, and a row holding a td, or a table already carrying a thead, is left alone."""
    content = tmp_path / "content.html"
    content.write_text('''<title>T</title><body data-author="A" data-meta="B">
<section data-title="Tables">
<table class="num"><tr><th></th><th colspan="2">Time</th></tr><tr><th>Design</th><th>a</th><th>b</th></tr>
<tr><th>aes</th><td>1</td><td>2</td></tr></table>
<table><tbody><tr><th>Name</th><th>Role</th></tr><tr><td>x</td><td>y</td></tr></tbody></table>
<table><thead><tr><th>H</th></tr></thead><tr><th>kept</th></tr><tr><td>z</td></tr></table>
</section></body>''', encoding="utf-8")
    body = parse_template_content(content).sections[0].body_html
    assert ('<table class="num"><thead><tr><th></th><th colspan="2">Time</th></tr>'
            '<tr><th>Design</th><th>a</th><th>b</th></tr></thead>\n<tr><th>aes</th>') in body
    assert '<table><thead><tr><th>Name</th><th>Role</th></tr></thead><tbody><tr><td>x</td>' in body
    assert '<thead><tr><th>H</th></tr></thead><tr><th>kept</th></tr>' in body


def test_english_words_in_a_korean_document_are_marked_english_and_parentheses_break() -> None:
    """A browser breaks a word by the language of its text, and spreads a justified Korean
    line around such a run but not inside it. Every run between spaces that is not Korean,
    a word, a number with its points or a bracket, entities included, is marked English in
    a Korean document, while math, code and a document in English are left as they are."""
    from html_mcp_web.kits import mark_text

    source = ('<p>수학 SFT loss에 $p_{\\theta}(x)$ 와 R&amp;D, <code>run_vg</code> 그리고 '
              'parameter-efficient fine-tuning을 <b>LoRA</b>로.</p>')
    assert mark_text(source, "ko") == (
        '<p>수학 <span lang="en">SFT</span> <span lang="en">loss</span>에 $p_{\\theta}(x)$ 와 '
        '<span lang="en">R&amp;D,</span> <code>run_vg</code> 그리고 <span lang="en">parameter-efficient</span> '
        '<span lang="en">fine-tuning</span>을 <b><span lang="en">LoRA</span></b>로<span lang="en">.</span></p>')
    assert mark_text(source, "en") == source
    # A parenthesis written against a word of two letters or more gives the line a place
    # to end, and one after a single letter, as in f(x), does not.
    assert mark_text("<p>여닫는 SGS-LoRA(Self-Gated)와 f(x), 결과(3)</p>", "ko") == (
        '<p>여닫는 <span lang="en">SGS-LoRA</span><wbr><span lang="en">(Self-Gated)</span>와 '
        '<span lang="en">f(x),</span> 결과<wbr><span lang="en">(3)</span></p>')
    # Words kept on one line get no such place: Chrome ends a line at a <wbr> even where
    # white-space forbids wrapping, and an nw span broke before its parenthesis.
    assert mark_text('<p>오븐(200도)과 <span class="nw">오븐(200도)을 <b>한번(1회)</b></span> '
                     '<span style="white-space: nowrap">결과(3)</span></p>', "ko") == (
        '<p>오븐<wbr><span lang="en">(200</span>도<span lang="en">)</span>과 <span class="nw">오븐<span lang="en">(200</span>도'
        '<span lang="en">)</span>을 <b>한번<span lang="en">(1</span>회<span lang="en">)</span></b></span> '
        '<span style="white-space: nowrap">결과<span lang="en">(3)</span></span></p>')


def test_a_korean_document_carries_its_own_hangul_faces() -> None:
    """A Korean document embeds the CJK serif and sans subset to the characters it uses,
    so every machine sets Hangul in the face the layout check measured. An English
    document carries none."""
    import base64
    import io
    import re

    from fontTools.ttLib import TTFont

    from html_mcp_web.kits import cjk_faces

    style = cjk_faces("<p>가나다 한글</p>", "ko")
    faces = re.findall(r'font-family: "(Kit (?:Serif|Sans) CJK)"; font-weight: (\d+); src: url\(data:font/woff2;base64,([^)]+)\)', style)
    assert [(family, weight) for family, weight, _ in faces] == [
        ("Kit Serif CJK", "400"), ("Kit Serif CJK", "700"), ("Kit Sans CJK", "400"), ("Kit Sans CJK", "700")]
    cmap = set(TTFont(io.BytesIO(base64.b64decode(faces[0][2]))).getBestCmap())
    assert {ord(c) for c in "가나다한글"} <= cmap and ord("라") not in cmap
    assert cjk_faces("<p>English</p>", "en") == ""


@pytest.mark.parametrize("ring, problem", [
    ('<span class="callout">21</span>', 'a callout holds a whole number from 1 to 20, not "21"'),
    ('<span class="callout">0</span>', 'a callout holds a whole number from 1 to 20, not "0"'),
    ('<span class="callout">A</span>', 'a callout holds a whole number from 1 to 20, not "A"'),
    ('<span class="callout"><b>3</b></span>', 'a callout holds a whole number from 1 to 20, not "3"'),
    ('<svg viewBox="0 0 40 40"><text class="callout" x="20">4</text></svg>',
     'the callout "4" in a figure needs x and y, the middle of its ring'),
])
def test_a_callout_holds_one_number_powerpoint_can_circle(tmp_path: Path, ring: str, problem: str) -> None:
    """PowerPoint carries a callout as one circled digit, and Unicode has those for 1 to 20, so
    the build stops for anything else rather than drawing a ring the export cannot keep. A
    figure's callout is placed by the middle of its ring."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('<!doctype html>\n<meta charset="utf-8">\n<title>Talk</title>\n'
                       f'<body data-author="A" data-meta="B">\n<section data-title="Steps"><p>{ring} Step</p></section>\n</body>\n',
                       encoding="utf-8")
    with pytest.raises(ValueError) as stopped:
        build(content, tmp_path / "slides.html", Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    assert str(stopped.value) == problem


def test_a_list_item_hangs_its_lines_after_a_label_or_an_arrow(tmp_path: Path) -> None:
    """An item opening with a label, a few words and a colon, sets its words after the label in
    a column of their own, with every line after a br in it; a line opening with an arrow sets
    its words after the arrow the same way. A row of definitions, a sentence holding a colon
    and an item numbered by a callout are left as they are."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('<!doctype html>\n<meta charset="utf-8">\n<title>Talk</title>\n<body data-author="A" data-meta="B">\n'
                       '<section data-title="Bread"><ul><li>Proof: leave the dough overnight<br>then shape it</li>'
                       '<li><strong>Bake</strong>: lid on for ten minutes<br>&rarr; lid off until brown</li>'
                       '<li>Shape the loaf<br>→ fold it twice</li><li>$r$: tin radius · $h$: tin height</li>'
                       '<li>The reason it rose too fast was simple: a warm kitchen</li>'
                       '<li><span class="callout">1</span> Rinse: the bowl</li><li>Rest<ul><li>Cool: on a rack</li></ul></li></ul></section>\n</body>\n',
                       encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    built = html.read_text(encoding="utf-8")

    def hang(label: str, words: str, kind: str = "hang") -> str:
        return f'<span class="{kind}"><span class="hang-label">{label}&nbsp;</span><span class="hang-text">{words}</span></span>'

    # A label's hang is marked as one, so the deck's script sets the labels of a list to one room.
    assert f'<li>{hang("Proof:", "leave the dough overnight<br>then shape it", "hang labelled")}</li>' in built
    assert f'<li>{hang("<strong>Bake</strong>:", "lid on for ten minutes" + hang("&rarr;", "lid off until brown"), "hang labelled")}</li>' in built
    assert f'<li>Shape the loaf{hang("→", "fold it twice")}</li>' in built
    assert "<li>$r$: tin radius · $h$: tin height</li>" in built
    assert "<li>The reason it rose too fast was simple: a warm kitchen</li>" in built
    assert '<li data-callout><span class="callout">1</span>Rinse: the bowl</li>' in built
    assert f'<li>Rest<ul><li>{hang("Cool:", "on a rack", "hang labelled")}</li></ul></li>' in built


def test_an_item_opening_with_a_callout_is_marked_numbered_by_it(tmp_path: Path) -> None:
    """The builder marks a list item that opens with a callout, drops the space written after
    the ring, whose own gap the item's hang is measured with, and marks a list whose every
    item is one. A callout later in an item's words leaves the item as it is."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('<!doctype html>\n<meta charset="utf-8">\n<title>Talk</title>\n<body data-author="A" data-meta="B">\n'
                       '<section data-title="Steps"><ul><li> <span class="callout">1</span> Rinse</li><li><span class="callout">2</span> Boil</li></ul>'
                       '<ol><li>Plain</li><li><span class="callout">3</span> Ringed</li><li>See <span class="callout">4</span></li></ol></section>\n</body>\n',
                       encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, Path(__file__).resolve().parents[1] / "templates" / "neutral-slides")
    built = html.read_text(encoding="utf-8")
    assert '<ul data-callouts><li data-callout> <span class="callout">1</span>Rinse</li><li data-callout><span class="callout">2</span>Boil</li></ul>' in built
    assert '<ol><li>Plain</li><li data-callout><span class="callout">3</span>Ringed</li><li>See <span class="callout">4</span></li></ol>' in built


def _locked_kinds() -> set[str]:
    """Every data-locked kind the two importers write, read from their source: the kind maps'
    values, the kind arguments of the calls that write a locked item and a writer's default,
    what a kind variable is set to and what a kind-naming function returns."""
    import ast

    maps = {"_MARKERS", "_SHOWING", "_RUN_KINDS", "_CTRL_KINDS"}
    writers = {"locked", "locked_parts_html", "locked_paragraph"}
    namers = {"_run_kind", "_drawing_kind", "ctrl_kind"}

    def results(node: ast.AST | None) -> set[str]:
        """The strings an expression can come to: a string, either branch of a conditional, a
        comprehension's value, a dict's values or default looked up with .get."""
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else set()
        if isinstance(node, ast.IfExp):
            return results(node.body) | results(node.orelse)
        if isinstance(node, ast.DictComp):  # a map unpacked into a kind map
            return results(node.value)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            found = results(node.args[1]) if len(node.args) > 1 else set()
            if isinstance(node.func.value, ast.Dict):
                found |= {value for item in node.func.value.values for value in results(item)}
            return found
        return set()

    kinds: set[str] = set()
    for name in ("docx_import.py", "hwpx_import.py"):
        tree = ast.parse((REPO / "html_mcp_web" / "received" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict) and any(
                    isinstance(target, ast.Name) and target.id in maps for target in node.targets):
                kinds |= {value for item in node.value.values for value in results(item)}
            elif isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "kind" for target in node.targets):
                kinds |= results(node.value)
            elif isinstance(node, ast.Call):
                func = node.func
                called = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
                if called in writers:
                    kinds |= {value for arg in node.args[1:] for value in results(arg)}
            elif isinstance(node, ast.FunctionDef) and node.name in writers:
                kinds |= {value for default in node.args.defaults for value in results(default)}
            elif isinstance(node, ast.FunctionDef) and node.name in namers:
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Return):
                        kinds |= results(inner.value)
    return kinds


def test_kits_12_6_names_every_run_style_and_locked_kind_of_an_import() -> None:
    """KITS 12.6 is what an agent reads to edit an imported document: it names every property a
    received run's style takes and every kind of locked item the importers write, so a property
    or kind added to the code without a line in 12.6 fails here."""
    from html_mcp_web.received.markup import RUN_STYLE

    kits = (REPO / "templates" / "KITS.md").read_text(encoding="utf-8")
    clause = kits.split("\n12.6 ", 1)[1].split("\n12.7 ", 1)[0]
    kinds = _locked_kinds()
    # The reading above finds the kinds the review named, so it cannot pass by finding none.
    assert {"page break", "table", "hidden text", "joined paragraph", "tracked insertion", "tracked deletion",
            "tracked change", "comment", "field", "mark", "form control", "picture"} <= kinds
    assert [name for name in RUN_STYLE if f"`{name}`" not in clause] == []
    assert sorted(kind for kind in kinds if f"`{kind}`" not in clause) == []
