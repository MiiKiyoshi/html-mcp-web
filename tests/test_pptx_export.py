import re
import shutil
from pathlib import Path

import pytest

pptx = pytest.importorskip("pptx")

from html_mcp_web.pptx_export import export_pptx  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
NEUTRAL = REPO / "templates" / "neutral-slides"

CONTENT = '''<!doctype html>
<meta charset="utf-8">
<title>Export Deck</title>
<body data-author="Export Author" data-meta="Lab|Today" data-sub="Subtitle line">
<section data-layout="contents" data-title="Contents"><ol><li>Numbers</li></ol>
  <aside class="script"><p>What to say over the contents.</p></aside></section>
<section data-title="Numbers">
  <p class="lead">Lead sentence with <b>bold</b> and <code>code</code>.</p>
  <ul class="notes"><li>First point<ul><li>Nested point</li></ul></li><li>Second point</li></ul>
  <ol><li>Step one</li><li>Step two</li></ol>
  <table><thead>
      <tr><th rowspan="2">Name</th><th colspan="2" style="border-left:1px solid #888">Group</th></tr>
      <tr><th style="border-left:1px solid #888">Value</th><th><span style="display:block">Share</span><span style="display:block">(%)</span></th></tr></thead>
    <tbody><tr><td>alpha</td><td style="border-left:1px solid #888">1</td><td>10%</td></tr>
      <tr><td>beta</td><td style="border-left:1px solid #888">2</td><td>20%</td></tr></tbody></table>
  <div class="card"><h3>Card title</h3><p>Card body text.</p></div>
  <p>Math stays a picture: $x^2$</p>
  <img src="fig/box.png" alt="">
</section>
</body>
'''


def deck(tmp_path: Path) -> Path:
    from html_mcp_web.slides import build
    from PIL import Image

    (tmp_path / "fig").mkdir()
    Image.new("RGB", (120, 60), "#3366aa").save(tmp_path / "fig" / "box.png")
    content = tmp_path / "content.html"
    content.write_text(CONTENT, encoding="utf-8")
    output = tmp_path / "slides.html"
    build(content, output, NEUTRAL)
    return output


def _background(owner) -> bytes | None:
    """The picture a slide or a layout has as its own background."""
    from pptx.oxml.ns import qn

    background = owner._element.find(qn("p:cSld")).find(qn("p:bg"))
    if background is None:
        return None
    return owner.part.related_part(background.find(f".//{qn('a:blip')}").get(qn("r:embed"))).blob


def shapes_by_kind(slide) -> dict[str, list]:
    kinds: dict[str, list] = {}
    for shape in slide.shapes:
        kinds.setdefault(str(shape.shape_type).split(" ")[0], []).append(shape)
    return kinds


@needs_browser
def test_export_bakes_chrome_into_layouts_and_keeps_body_editable(tmp_path: Path) -> None:
    from pptx.enum.shapes import PP_PLACEHOLDER

    html = deck(tmp_path)
    out = tmp_path / "out" / "deck.pptx"
    result = export_pptx(html.as_uri(), out, tmp_path, None)
    assert result["path"] == str(out)
    assert result["slides"] == 3
    prs = pptx.Presentation(str(out))
    assert (prs.slide_width, prs.slide_height) == (12192000, 6858000)
    # A full-bleed page (cover, contents) has its ground and art in its layout's locked background,
    # which the mouse cannot grab, with its words overlaid as editable text boxes, and on a contents
    # page its rings and rule as shapes. Its page number is the slide-number placeholder.
    from pptx.oxml.ns import qn as _qn
    assert [slide.slide_layout.name for slide in prs.slides] == ["cover", "contents", "body"]
    for slide in prs.slides:
        assert slide._element.find(_qn("p:cSld")).find(_qn("p:bg")) is None
        assert _background(slide.slide_layout) is not None
    assert set(shapes_by_kind(prs.slides[0])) == {"TEXT_BOX", "PLACEHOLDER"}
    assert set(shapes_by_kind(prs.slides[1])) == {"TEXT_BOX", "AUTO_SHAPE", "PLACEHOLDER"}
    cover_texts = [s.text_frame.text for s in prs.slides[0].shapes]
    assert "Export Deck" in cover_texts and "Export Author" in cover_texts
    body = prs.slides[2]
    # The chrome (title bar, footer, corner logos) is in the layout's locked background; only
    # the body's own blocks stay editable over it.
    kinds = shapes_by_kind(body)
    texts = [shape.text_frame.text for shape in kinds["TEXT_BOX"]]
    # The bar's title stays editable, as the slide's title placeholder.
    assert body.shapes.title.text == "Numbers"
    # The page number comes back too, its number as the slide-number field so it follows
    # the slide when slides move, and the total as text that can be corrected.
    number = next(shape for shape in kinds["PLACEHOLDER"] if shape.text_frame.text == "3 / 3")
    assert number.name == "Page total" and number.placeholder_format.type == PP_PLACEHOLDER.SLIDE_NUMBER
    paragraph = number.text_frame.paragraphs[0]._p
    field = paragraph.find(_qn("a:fld"))
    assert field is not None and field.get("type") == "slidenum" and field.find(_qn("a:t")).text == "3"
    assert [run.text for run in number.text_frame.paragraphs[0].runs] == [" / 3"]
    # The cover's number is the same field.
    cover_number = next(s for s in prs.slides[0].shapes if s.text_frame.text == "1 / 3")
    assert cover_number.text_frame.paragraphs[0]._p.find(_qn("a:fld")).get("type") == "slidenum"
    lead = next(shape for shape in kinds["TEXT_BOX"] if shape.text_frame.text.startswith("Lead sentence"))
    runs = lead.text_frame.paragraphs[0].runs
    assert [run.text for run in runs] == ["Lead sentence with ", "bold", " and ", "code", "."]
    assert runs[1].font.bold is True
    assert runs[3].font.name == "Consolas"
    assert runs[0].font.name == "Arial"
    bullets = next(shape for shape in kinds["TEXT_BOX"] if shape.text_frame.text.startswith("First point"))
    assert [p.text for p in bullets.text_frame.paragraphs] == ["First point", "Nested point", "Second point"]
    steps = next(shape for shape in kinds["TEXT_BOX"] if shape.text_frame.text.startswith("Step one"))
    assert "buAutoNum" in steps.text_frame.paragraphs[0]._p.xml
    assert len(kinds["TABLE"]) == 1
    table = kinds["TABLE"][0].table
    assert table.cell(0, 0).text == "Name" and table.cell(3, 1).text == "2"
    # A header that spans covers the columns it names. Laying the cells out by their place in
    # the row instead put "Group" over one column and left the rest of the header row empty,
    # and the row under it started one column too far left.
    assert table.cell(0, 0).span_height == 2   # "Name" reaches down past the second header row
    assert table.cell(0, 1).span_width == 2    # and "Group" reaches across both of its columns
    # A header written as two block spans keeps its two lines, not one run of both words.
    assert table.cell(1, 1).text == "Value" and table.cell(1, 2).text == "Share\v(%)"
    # A head cell carries the weight the page draws it in: bold under this skin.
    assert all(run.font.bold for run in table.cell(0, 0).text_frame.paragraphs[0].runs)
    # A cell as tall as the two rows it spans is not the height of the row it starts in. Taking
    # it for one stretched the table past where the page ends it, over the block underneath.
    card_title = next(shape for shape in kinds["TEXT_BOX"] if shape.text_frame.text == "Card title")
    assert kinds["TABLE"][0].top + kinds["TABLE"][0].height <= card_title.top
    # The table carries no style-drawn grid; only the per-cell borders from the DOM show.
    from pptx.oxml.ns import qn
    # A line runs the whole width or height of the table, so every slot along it says the same
    # thing. The slots a spanning cell covers said nothing at all, and a reader that draws the
    # grid slot by slot rather than the spanning cell left the line in pieces.
    def drawn(row, col, tag):
        properties = table.cell(row, col)._tc.find(qn("a:tcPr"))
        line = properties.find(qn(tag)) if properties is not None else None
        return line is not None and line.find(qn("a:solidFill")) is not None

    assert all(drawn(1, col, "a:lnB") for col in range(3))   # the rule under the header
    assert all(drawn(row, 1, "a:lnL") for row in range(4))   # the rule between the two groups
    assert kinds["TABLE"][0]._element.xpath(".//a:tableStyleId")[0].text == "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"
    # Borders come before the fill in tcPr; PowerPoint drops borders placed after it.
    header_cell = table.cell(0, 0)._tc
    tc_pr = header_cell.find(qn("a:tcPr"))
    order = [child.tag for child in tc_pr]
    fill_index = next(i for i, tag in enumerate(order) if tag.endswith("}noFill") or tag.endswith("}solidFill"))
    assert order.index(qn("a:lnB")) < fill_index
    assert tc_pr.find(qn("a:lnB")).find(qn("a:solidFill")) is not None  # a visible line, not noFill
    # The <code> chip's background becomes a run highlight, and the header's letter-spacing
    # becomes run tracking (spc).
    body_xml = body._element.xml
    assert "a:highlight" in body_xml
    assert re.search(r'spc="\d+"', body_xml)
    assert 'kern="0"' in body_xml  # kerning on, so Latin reads as tight as on the page
    # The card is a panel (its accent rule) followed by its own text; math and the image are pictures.
    assert "Card title" in texts and "Card body text." in texts
    assert len(kinds["PICTURE"]) == 2
    assert kinds["AUTO_SHAPE"]  # the card's accent rule; the chrome bars are baked, not shapes
    # The editable title did not drag its bar back out as a grabbable shape: every panel on
    # the slide belongs to the body, none spans the page width at the top or bottom edge.
    for panel in kinds["AUTO_SHAPE"]:
        spans_page = panel.width >= prs.slide_width - 9525
        assert not spans_page, "a full-width bar came back as a shape"


DEJAVU = Path("/usr/share/fonts/truetype/dejavu")


@needs_browser
@pytest.mark.skipif(not (DEJAVU / "DejaVuSans.ttf").is_file(), reason="a static TrueType face is required")
def test_export_embeds_the_skin_face(tmp_path: Path) -> None:
    import json
    import re
    import zipfile

    pytest.importorskip("fontTools")
    html = deck(tmp_path)
    skin = tmp_path / "skin"
    (skin / "fonts").mkdir(parents=True)
    shutil.copy(DEJAVU / "DejaVuSans.ttf", skin / "fonts" / "Sans.ttf")
    shutil.copy(DEJAVU / "DejaVuSans-Bold.ttf", skin / "fonts" / "Sans-Bold.ttf")
    (skin / "skin.css").write_text("", encoding="utf-8")
    (skin / "skin.json").write_text(json.dumps({"pptx": {"fonts": {
        "family": "DejaVu Sans", "regular": "fonts/Sans.ttf", "bold": "fonts/Sans-Bold.ttf"}}}), encoding="utf-8")
    out = tmp_path / "deck.pptx"
    result = export_pptx(html.as_uri(), out, tmp_path, skin)
    assert result["font"] == "DejaVu Sans" and result["embedded_faces"] == ["bold", "regular"]
    with zipfile.ZipFile(out) as archive:
        names = archive.namelist()
        assert "ppt/fonts/font1.fntdata" in names and "ppt/fonts/font2.fntdata" in names
        assert archive.read("ppt/fonts/font1.fntdata")[8:12] == b"\x02\x00\x02\x00"  # EOT 0x00020002
        presentation = archive.read("ppt/presentation.xml").decode("utf-8")
        assert 'Extension="fntdata"' in archive.read("[Content_Types].xml").decode("utf-8")
        assert 'embedTrueTypeFonts="1"' in re.search(r"<p:presentation\b[^>]*>", presentation).group(0)
        assert re.search(r'<p:embeddedFont><p:font typeface="DejaVu Sans"[^>]*/><p:regular r:id="rId\d+"/><p:bold r:id="rId\d+"/></p:embeddedFont>', presentation)
    prs = pptx.Presentation(str(out))  # the archive still opens as a presentation
    lead = next(shape for shape in prs.slides[2].shapes if shape.has_text_frame and shape.text_frame.text.startswith("Lead"))
    assert lead.text_frame.paragraphs[0].runs[0].font.name == "DejaVu Sans"


@needs_browser
def test_export_route_writes_inside_the_project(tmp_path: Path) -> None:
    import io
    import json
    import socket
    import urllib.error
    import urllib.request

    import yaml

    from html_mcp_web.config import load_config
    from html_mcp_web.project_server import SharedProjectServer

    deck(tmp_path)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = int(listener.getsockname()[1])
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "port": port,
    }, sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    try:
        shared.ensure()
        base = f"http://127.0.0.1:{port}/artifacts/slides/export/pptx"

        def post(payload: dict) -> dict:
            request = urllib.request.Request(base, data=json.dumps(payload).encode("utf-8"),
                                             headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(request, timeout=120) as response:
                return json.loads(response.read().decode("utf-8"))

        result = post({"out": "export/deck.pptx"})
        assert result["path"] == str(tmp_path / "export" / "deck.pptx")
        assert (tmp_path / "export" / "deck.pptx").is_file()
        assert [page["screenshot"] for page in result["pages"]] == [True, True, True]
        # The route reads the artifact the way the screen does. Reading it the way the
        # printer does would have taken the speaker scripts out of it, and the notes with
        # them: this test is the one that says the export sees them.
        assert [page["notes"] for page in result["pages"]] == [0, 1, 0]
        contents = pptx.Presentation(str(tmp_path / "export" / "deck.pptx")).slides[1]
        assert contents.notes_slide.notes_text_frame.text == "What to say over the contents."
        with pytest.raises(urllib.error.HTTPError) as error:
            post({"out": "../outside.pptx"})
        assert error.value.code == 400
        # The topbar button fetches this: the deck is built and sent, and no copy stays in the project.
        before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/artifacts/slides/download/pptx", timeout=120) as response:
            assert response.headers["Content-Disposition"] == 'attachment; filename="slides.pptx"'
            body = response.read()
        assert len(pptx.Presentation(io.BytesIO(body)).slides) == 3
        assert sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*")) == before
    finally:
        shared.stop()


@needs_browser
def test_each_page_screenshots_its_own_element(tmp_path: Path) -> None:
    """Marks restart on every page; a document-wide lookup once shot page 1's math into page 2."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Two Math Pages</title>
<body data-author="A" data-meta="B">
<section data-title="First"><p>Short $a$</p></section>
<section data-title="Second"><p>A much longer paragraph carrying $b^2 + c^2$ so its picture is wider than the first</p></section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    prs = pptx.Presentation(str(out))
    first = shapes_by_kind(prs.slides[1])["PICTURE"][0]
    second = shapes_by_kind(prs.slides[2])["PICTURE"][0]
    assert first.image.blob != second.image.blob
    # Both blocks span the body width; the picture is the block shot at 3x.
    assert first.image.size[0] == second.image.size[0] == round(first.width / 9525 * 3)


@needs_browser
def test_an_svg_file_in_an_img_is_exported_like_an_inline_svg(tmp_path: Path) -> None:
    """A deck's figure drawn as <img src="fig/step.svg"> failed the whole export: the file's
    bytes went to python-pptx as a picture, and an svg is no image it can identify. It
    takes the inline svg's path now, a screenshot for the frame and the file as the vector."""
    import zipfile
    from html_mcp_web.slides import build
    (tmp_path / "fig").mkdir()
    (tmp_path / "fig" / "step.svg").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100">'
        '<rect x="10" y="10" width="180" height="80" fill="none" stroke="#333"/>'
        '<text x="20" y="60" font-size="20">step</text></svg>\n', encoding="utf-8")
    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Figure</title>
<body data-author="A" data-meta="B">
<section data-title="Step"><img src="fig/step.svg" style="width: 400px"></section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    result = export_pptx(html.as_uri(), out, tmp_path, None)
    step = next(p for p in result["pages"] if p["title"] == "Step")
    assert step["vector_svgs"] == 1
    with zipfile.ZipFile(out) as archive:
        assert any(n.endswith(".svg") for n in archive.namelist())
        assert "svgBlip" in archive.read("ppt/slides/slide2.xml").decode("utf-8")


@needs_browser
def test_inline_svg_is_embedded_as_vector_math_stays_raster(tmp_path: Path) -> None:
    import re
    import zipfile

    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Vector</title>
<body data-author="A" data-meta="B">
<section data-title="Diagram">
  <svg viewBox="0 0 200 100" xmlns="http://www.w3.org/2000/svg"><rect x="10" y="10" width="180" height="80" fill="none" stroke="#333"/></svg>
</section>
<section data-title="Formula"><p>Only math here: $x^2 + y^2$</p></section>
<section data-title="Figure formula">
  <svg viewBox="0 0 200 100" xmlns="http://www.w3.org/2000/svg"><rect x="10" y="10" width="180" height="80" fill="none" stroke="#333"/>
  <foreignObject x="20" y="30" width="160" height="40"><div>$x^2$</div></foreignObject></svg>
</section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    result = export_pptx(html.as_uri(), out, tmp_path, None)
    diagram = next(p for p in result["pages"] if p["title"] == "Diagram")
    formula = next(p for p in result["pages"] if p["title"] == "Formula")
    # A formula written in a figure's foreignObject is lifted over the svg, so the figure
    # still goes in as a vector and the formula as a picture of its own.
    figure = next(p for p in result["pages"] if p["title"] == "Figure formula")
    assert diagram["vector_svgs"] == 1 and formula["vector_svgs"] == 0 and figure["vector_svgs"] == 1
    with zipfile.ZipFile(out) as archive:
        svg_parts = [n for n in archive.namelist() if n.endswith(".svg")]
        assert len(svg_parts) == 2
        # The embedded svg's viewBox aspect is normalized to the picture frame so PowerPoint,
        # which fills the frame, does not stretch the drawing.
        diagram_rels = archive.read("ppt/slides/_rels/slide2.xml.rels").decode("utf-8")
        svg_name = re.search(r'Target="\.\./media/([^"]+\.svg)"', diagram_rels).group(1)
        svg_text = archive.read(f"ppt/media/{svg_name}").decode("utf-8")
        vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', svg_text).group(1).split()]
        pic = next(sh for sh in pptx.Presentation(str(out)).slides[1].shapes if sh.shape_type is not None and "PICTURE" in str(sh.shape_type))
        assert abs(vb[2] / vb[3] - pic.width / pic.height) < 0.01
        # The deck font is named on the svg root so PowerPoint keeps the browser's metrics
        # for the labels instead of substituting a wider face.
        assert re.search(r'<svg[^>]*font-family="[^"]+"', svg_text)
        assert "image/svg+xml" in archive.read("[Content_Types].xml").decode("utf-8")
        # The diagram slide's blip carries an svgBlip pointing at the svg part; math does not.
        diagram_xml = archive.read("ppt/slides/slide2.xml").decode("utf-8")
        formula_xml = archive.read("ppt/slides/slide3.xml").decode("utf-8")
        assert "svgBlip" in diagram_xml and "svgBlip" not in formula_xml
        svg_rid = re.search(r'svgBlip[^>]*r:embed="(rId\d+)"', diagram_xml).group(1)
        rels = archive.read("ppt/slides/_rels/slide2.xml.rels").decode("utf-8")
        target = re.search(rf'Id="{svg_rid}"[^>]*Target="([^"]+)"', rels).group(1)
        assert target.endswith(".svg")
        # both slides still carry a raster fallback picture
        assert "<p:pic>" in diagram_xml and "<p:pic>" in formula_xml
    pptx.Presentation(str(out))  # the package still opens


@needs_browser
def test_inline_flow_images_each_become_a_picture(tmp_path: Path) -> None:
    """A row of <img> in inline flow (no block wrapper) reads as a text-only leaf; each image
    must still export as its own picture instead of being dropped with the empty text."""
    from html_mcp_web.slides import build
    from PIL import Image

    (tmp_path / "fig").mkdir()
    for name in ("a", "b", "c", "d"):
        Image.new("RGB", (80, 80), "#3366aa").save(tmp_path / "fig" / f"{name}.png")
    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Inline Images</title>
<body data-author="A" data-meta="B">
<section data-title="Row">
  <div><img src="fig/a.png" style="width:20%"><img src="fig/b.png" style="width:20%"><img src="fig/c.png" style="width:20%"><img src="fig/d.png" style="width:20%"></div>
</section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    prs = pptx.Presentation(str(out))
    assert len(shapes_by_kind(prs.slides[1]).get("PICTURE", [])) == 4


@needs_browser
def test_the_page_is_carried_over_as_it_is_laid_out(tmp_path: Path) -> None:
    """Four things the export used to lose: the line breaks of a code block, the gap under
    a bullet, the proportions of a picture fitted in a box of another shape, and a drawing
    whose only fault was sitting inline, which came out as a line of its own labels."""
    from html_mcp_web.slides import build
    from PIL import Image

    (tmp_path / "fig").mkdir()
    Image.new("RGB", (120, 60), "#3366aa").save(tmp_path / "fig" / "wide.png")
    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Fidelity</title>
<body data-author="A" data-meta="B">
<section data-title="Carried Over">
  <pre><code>first (line) {
  second : 50;
  third  : 90;
}</code></pre>
  <ul class="notes"><li>one</li><li>two</li><li>three</li></ul>
  <img src="fig/wide.png" style="width:300px;height:100px;object-fit:contain">
  <div><svg viewBox="0 0 200 100" width="200" height="100"><rect x="5" y="5" width="190" height="90" fill="none" stroke="#333"/><text x="10" y="60" font-size="12">axis label</text></svg></div>
  <p>step <span style="display:inline-block;min-width:1.25em;height:1.25em;text-align:center;border-radius:50%;background:#243943;color:#fff;font-size:13px">2</span> then <code>chip</code></p>
  <table class="fill"><tr><td><mark data-hl="2">marked</mark></td><td><span style="background:#f6dfc9">painted</span></td></tr></table>
  <div class="table-fit"><table><tr><td>12</td><td>aes_cipher_top</td></tr></table></div>
</section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slide = pptx.Presentation(str(out)).slides[1]
    kinds = shapes_by_kind(slide)

    listing = next(shape for shape in kinds["TEXT_BOX"] if shape.text_frame.text.startswith("first (line)"))
    assert listing.text_frame.text.count("\v") == 3  # four lines, so three breaks
    assert "  second : 50;" in listing.text_frame.text  # and the indentation with them

    bullets = next(shape for shape in kinds["TEXT_BOX"] if shape.text_frame.text.startswith("one"))
    gaps = [para.space_before for para in bullets.text_frame.paragraphs]
    assert gaps[0].pt == 0
    assert all(gap.pt > 0 for gap in gaps[1:])  # ul.notes spaces its items with margin-bottom

    # The image is 2:1 in a 3:1 box, so the page draws it 200x100 and leaves a band at each
    # side; the picture carries the drawn size, not the box.
    picture = next(shape for shape in kinds["PICTURE"]
                   if shape.image.blob[:4] == b"\x89PNG" and shape.image.size == (120, 60))
    assert round(picture.width / 9525) == 200 and round(picture.height / 9525) == 100

    drawing = [shape for shape in kinds["PICTURE"] if shape.image.size != (120, 60)]
    assert drawing, "the inline svg is a picture of its own"
    assert not any("axis label" in shape.text_frame.text for shape in kinds["TEXT_BOX"])

    # A numbered marker is a disc with a pale digit on it. A run carries no shape, and a
    # highlight is a rectangle that some readers carry past a line break, so the character
    # that means this is used: it sits in the line and cannot drift from it.
    from pptx.oxml.ns import qn
    line = next(shape for shape in kinds["TEXT_BOX"] if shape.text_frame.text.startswith("step"))
    runs = line.text_frame.paragraphs[0].runs
    badge = next(run for run in runs if run.text == "\u2777")  # the disc for 2
    assert str(badge.font.color.rgb) == "243943"
    assert badge._r.find(qn("a:rPr")).find(qn("a:highlight")) is None
    chip = next(run for run in runs if run.text == "chip")
    assert chip._r.find(qn("a:rPr")).find(qn("a:highlight")) is not None  # a code chip still is one

    # Any inline background is the run's highlight in the page's colour, a role mark or a
    # span painted in place alike, in a table cell as in a line of text.
    table = kinds["TABLE"][0].table
    for cell, colour in ((table.cell(0, 0), "FBDCC3"), (table.cell(0, 1), "F6DFC9")):
        highlight = cell.text_frame.paragraphs[0].runs[0]._r.find(qn("a:rPr")).find(qn("a:highlight"))
        assert highlight is not None and highlight.find(qn("a:srgbClr")).get("val") == colour

    # A table set to its contents leaves a one-line cell no room past its words, and
    # PowerPoint, setting them a little wider, broke "12" into "1" over "2". Such a cell
    # lends its words part of its side padding; a cell with room keeps all of it.
    loose = table.cell(0, 0)
    for cell in (kinds["TABLE"][1].table.cell(0, 0), kinds["TABLE"][1].table.cell(0, 1)):
        assert cell.margin_left + cell.margin_right < loose.margin_left + loose.margin_right


@needs_browser
def test_a_footnote_box_reaches_into_the_room_at_its_right(tmp_path: Path) -> None:
    """A footnote is as wide as its words in the html, and PowerPoint, setting the same face a
    little wider, would break its last word onto a line of its own. Its box reaches 24px into
    the room at its right, the body's margin or the gap between the columns of two, and a
    footnote in the left column stays clear of the right column's words."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8"><title>Footnote width</title>
<body data-author="A" data-meta="B">
<section data-title="Bread"><div class="two">
<div><p>Rest the dough.<sup class="fn">*</sup></p><p class="footnote"><sup class="fn">*</sup> For an hour.</p></div>
<div><p>Bake it hot.<sup class="fn">†</sup></p><p class="footnote"><sup class="fn">†</sup> As hot as the oven goes.</p></div>
</div></section></body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slide = pptx.Presentation(str(out)).slides[1]
    right = {shape.text[0]: (shape.left + shape.width) / 9525 for shape in slide.shapes
             if shape.has_text_frame and shape.text[:1] in "*†"}
    # The body ends 1244px from the slide's left.
    column = next(shape.left / 9525 for shape in slide.shapes if shape.has_text_frame and shape.text.startswith("Bake"))
    assert abs(right["†"] - (1244 + 24)) < 1, right
    assert abs(right["*"] - (column - 6)) < 1, (right, column)


@needs_browser
def test_several_footnotes_are_a_text_box_each_from_one_left_edge(tmp_path: Path) -> None:
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8"><title>Footnotes</title>
<body data-author="A" data-meta="B">
<section data-title="Bread"><p>Rest the dough.<sup class="fn">*</sup> Bake it.<sup class="fn">†</sup></p>
<p class="footnote"><sup class="fn">*</sup> For an hour, or two in a cold kitchen.</p>
<p class="footnote"><sup class="fn">†</sup> Hot.</p></section></body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slide = pptx.Presentation(str(out)).slides[1]
    first, second = sorted((shape for shape in slide.shapes if shape.has_text_frame and shape.text[:1] in ("*", "†")),
                           key=lambda shape: shape.top)
    assert first.text.startswith("* For an hour") and second.text == "† Hot."
    assert first.left == second.left and second.top > first.top


@needs_browser
def test_a_caption_keeps_its_middle_under_its_picture(tmp_path: Path) -> None:
    """A text box is 6px wider than its words' box, room for PowerPoint's wider letters. A
    centred caption takes that room half on each side and keeps its middle under its picture."""
    from PIL import Image

    from html_mcp_web.slides import build

    Image.new("RGB", (400, 300), "#c96").save(tmp_path / "loaf.png")
    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8"><title>Caption</title>
<body data-author="A" data-meta="B">
<section data-title="Bread"><div class="two"><figure><img src="loaf.png" alt="" style="max-height: 300px">
<figcaption>The loaf after an hour.</figcaption></figure><p>Bake it hot.</p></div></section></body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slide = pptx.Presentation(str(out)).slides[1]
    middle = lambda shape: (shape.left + shape.width / 2) / 9525  # noqa: E731
    picture = next(shape for shape in slide.shapes if shape.shape_type == 13 and shape.width < 500 * 9525)
    caption = next(shape for shape in slide.shapes if shape.has_text_frame and shape.text.startswith("The loaf"))
    assert caption.text_frame.paragraphs[0].alignment == 2
    assert abs(middle(caption) - middle(picture)) < 1, (middle(caption), middle(picture))


@needs_browser
def test_takeaway_pptx_textbox_uses_the_body_width(tmp_path: Path) -> None:
    """PowerPoint text metrics differ slightly, so a tight takeaway box wraps a line that
    fits in HTML. The exported box keeps the body's available width as breathing room."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8"><title>Takeaway width</title>
<body data-author="A" data-meta="B">
<section data-title="Result"><p>Evidence.</p>
<p class="takeaway">A concluding line stays on one line after PowerPoint lays it out.</p>
</section></body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slide = pptx.Presentation(str(out)).slides[1]
    takeaway = next(shape for shape in slide.shapes
                    if shape.has_text_frame and shape.text.startswith("A concluding line"))
    assert takeaway.width / 9525 > 1100


@needs_browser
def test_reference_lines_reach_the_slide_edge(tmp_path: Path) -> None:
    """A reference line set as wide as its words wrapped its last word under PowerPoint's
    wider letters, so each line's box keeps its left edge and reaches the slide's right edge."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8"><title>Reference width</title>
<body data-author="A" data-meta="B">
<ol class="references">
  <li id="elmore">W. C. Elmore, "The transient response of damped linear networks," 1948.</li>
  <li id="obrien">P. R. O'Brien and T. L. Savarino, 1989.</li>
</ol>
<section data-title="Result"><p>Load <cite>obrien</cite> and moment <cite>elmore</cite>.</p></section></body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slide = pptx.Presentation(str(out)).slides[1]
    lines = [shape for shape in slide.shapes if shape.has_text_frame and shape.text.startswith("[")]
    assert [shape.text[:3] for shape in lines] == ["[1]", "[2]"]
    assert len({shape.left for shape in lines}) == 1
    for shape in lines:
        assert abs((shape.left + shape.width) / 9525 - 1280) < 1


@needs_browser
def test_a_wrapped_svg_label_keeps_its_lines_in_the_vector(tmp_path: Path) -> None:
    """The deck breaks a data-wrap label into lines when it opens; the export serializes
    the drawing as it stands, so the vector carries the lines and their spacing."""
    import zipfile

    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Wrapped</title>
<body data-author="A" data-meta="B">
<section data-title="Diagram">
  <svg viewBox="0 0 300 120" xmlns="http://www.w3.org/2000/svg"><rect x="10" y="10" width="220" height="100" fill="none" stroke="#333"/><text x="22" y="30" font-size="13.5" data-wrap="196" data-align="justify">a sentence long enough to need several lines inside a narrow card, so that its lines can be counted</text></svg>
</section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    result = export_pptx(html.as_uri(), out, tmp_path, None)
    assert next(p for p in result["pages"] if p["title"] == "Diagram")["vector_svgs"] == 1
    with zipfile.ZipFile(out) as archive:
        svg_text = archive.read(next(n for n in archive.namelist() if n.endswith(".svg"))).decode("utf-8")
    lines = re.findall(r"<tspan[^>]*>([^<]*)</tspan>", svg_text)
    assert len(lines) >= 3, svg_text
    # A word the breaking split across two lines keeps its hyphen on the first of them, so
    # the sentence comes back by dropping that hyphen rather than adding a space.
    read_back = "".join(line[:-1] if line.endswith("-") else line + " " for line in lines).strip()
    assert read_back == ("a sentence long enough to need several lines inside a narrow card, "
                         "so that its lines can be counted")
    assert svg_text.count('word-spacing="') == len(lines) - 1, svg_text


@needs_browser
def test_a_speaker_script_becomes_the_slide_notes(tmp_path: Path) -> None:
    """A script is hidden in the slide show and left out of print, so without this the
    pptx would be the one copy of the deck that has lost it. PowerPoint shows a slide's
    notes to the speaker while the deck is being presented, and each paragraph of the
    script is a paragraph there."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Spoken</title>
<body data-author="A" data-meta="B">
<aside class="script"><p>Good morning.</p><p>The cover line.</p></aside>
<section data-title="First">
  <p>What the page shows.</p>
  <aside class="script"><p>What to say first.</p><p>Then the second thing.</p></aside>
</section>
<section data-title="Silent"><p>No script on this one.</p></section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    result = export_pptx(html.as_uri(), out, tmp_path, None)

    assert [page["notes"] for page in result["pages"]] == [2, 2, 0]
    slides = pptx.Presentation(str(out)).slides
    cover, first, silent = slides[0], slides[1], slides[2]
    assert [p.text for p in cover.notes_slide.notes_text_frame.paragraphs] == [
        "Good morning.", "The cover line."]
    assert [p.text for p in first.notes_slide.notes_text_frame.paragraphs] == [
        "What to say first.", "Then the second thing."]
    # A slide with no script has nothing written on its notes, and no notes slide made
    # for it either.
    assert not silent.has_notes_slide
    # The script stays out of the slide itself: it is spoken, not shown.
    shown = " ".join(shape.text_frame.text for shape in first.shapes if shape.has_text_frame)
    assert "What to say first" not in shown


RINGED = """
.contents li { display: flex; align-items: center; padding-left: 0; }
.contents li::before { position: static; flex: none; display: flex; align-items: center; justify-content: center;
  width: 56px; height: 56px; margin-right: 20px; border: 2px solid #fff; border-radius: 50%;
  background: #335; color: #fff; }
.divider .cap .no { position: absolute; display: flex; align-items: center; justify-content: center; width: 80px; height: 80px;
  left: -40px; top: 50%; transform: translateY(-50%); border: 3px solid #fff; border-radius: 50%; background: #335; }
"""


@needs_browser
@pytest.mark.parametrize("ringed", [False, True])
def test_contents_and_divider_pages_come_over_as_text_and_shapes(tmp_path: Path, ringed: bool) -> None:
    """On contents and divider pages only plain text came back as text: a contents number,
    drawn by the skin with ::before, and a divider number drawn in a ring stayed in the
    picture, with the rings, the sub-item bars and every contents item. Now each piece of text
    is a text box where it was drawn, each ring, bar, rule and capsule is a shape that can be
    moved, a ring carries its number in its middle, and the picture under them keeps none of
    it. The same holds for a skin that draws the numbers as filled rings laid out by flex, as
    the neutral skin does not."""
    import io

    from html_mcp_web.slides import build
    from PIL import Image
    from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.oxml.ns import qn

    skin = NEUTRAL
    if ringed:
        skin = tmp_path / "ringed"
        shutil.copytree(NEUTRAL, skin)
        (skin / "skin.css").write_text((NEUTRAL / "skin.css").read_text(encoding="utf-8") + RINGED, encoding="utf-8")
    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Sections</title>
<body data-author="A" data-meta="B">
<section data-layout="contents" data-title="Contents"><ol start="2"><li>Alpha</li><li>Beta<ul><li>One</li><li>Two</li></ul></li></ol></section>
<section data-layout="divider" data-no="3"><p class="label">Section name</p></section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, skin)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slides = pptx.Presentation(str(out)).slides
    px = 9525

    def texts(slide):
        return {shape.text_frame.text: shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text}

    def plain_shapes(slide):
        return [shape for shape in slide.shapes
                if shape.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE and not shape.text_frame.text]

    def marks_left(slide, shape, margin: float) -> int:
        """Pixels under the shape that stand out from the colour most of it shows, its edges
        left out by margin. A number's text box reaches near the ring drawn around it."""
        picture = Image.open(io.BytesIO(_background(slide) or _background(slide.slide_layout))).convert("L")
        scale = picture.width / 1280
        left, top = shape.left / px * scale, shape.top / px * scale
        width, height = shape.width / px * scale, shape.height / px * scale
        region = picture.crop((int(left + width * margin), int(top + height * margin),
                               int(left + width * (1 - margin)), int(top + height * (1 - margin))))
        values = sorted(region.getdata())
        middle = values[len(values) // 2]
        return sum(1 for value in values if abs(value - middle) > 60)

    contents = texts(slides[1])
    # The counter starts where the list's start attribute says, as the page draws it.
    assert {"Contents", "02", "Alpha", "03", "Beta", "One", "Two"} <= set(contents), list(contents)
    assert "buAutoNum" not in slides[1]._element.xml   # the skin's numbers, not PowerPoint's
    for number, label in (("02", "Alpha"), ("03", "Beta")):
        ring, words = contents[number], contents[label]
        # The ring is a circle holding its number in its middle, so the two move together.
        assert ring.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE and ring.auto_shape_type == MSO_SHAPE.OVAL
        assert ring.text_frame.vertical_anchor == MSO_ANCHOR.MIDDLE
        assert ring.text_frame.paragraphs[0].alignment == PP_ALIGN.CENTER
        assert abs(ring.width - ring.height) <= px
        assert abs((ring.top + ring.height / 2) - (words.top + words.height / 2)) < 4 * px
        assert ring.left + ring.width <= words.left
        assert marks_left(slides[1], ring, 0) == 0 and marks_left(slides[1], words, 0.15) == 0
    # Each sub-item's bar is a shape just left of its words, and so is the rule under the title.
    shapes = plain_shapes(slides[1])
    for label in ("One", "Two"):
        words = contents[label]
        bar = next(shape for shape in shapes if shape.height < 4 * px
                   and words.top <= shape.top + shape.height / 2 <= words.top + words.height
                   and shape.left + shape.width <= words.left + 2 * px)
        assert marks_left(slides[1], bar, 0) == 0
    assert any(abs(shape.width - 72 * px) <= px and abs(shape.height - 5 * px) <= px for shape in shapes)
    divider = texts(slides[2])
    assert {"3", "Section name"} <= set(divider), list(divider)
    if ringed:
        assert divider["3"].auto_shape_type == MSO_SHAPE.OVAL
        assert divider["3"].text_frame.paragraphs[0].alignment == PP_ALIGN.CENTER
    # The line under the number and its name is a shape of its own, as long as the pair. A
    # text box runs a few pixels past its last letter, so the line may end short of it.
    if not ringed:
        number, name = divider["3"], divider["Section name"]
        assert any(shape.height <= 2 * px and shape.left <= number.left + px
                   and shape.left + shape.width >= name.left + name.width - 10 * px
                   and shape.top >= name.top + name.height for shape in plain_shapes(slides[2]))
    assert marks_left(slides[2], divider["3"], 0.15) == 0 and marks_left(slides[2], divider["Section name"], 0.15) == 0


@needs_browser
def test_an_appendix_number_is_editable_text_not_a_field(tmp_path: Path) -> None:
    """A slide-number field counts the slide's place in the whole deck, so it cannot say
    A1; an appendix label comes back as plain text to correct by hand, while the pages
    before it keep the field."""
    from html_mcp_web.slides import build
    from pptx.oxml.ns import qn

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Numbered</title>
<body data-author="A" data-meta="B">
<section data-title="Main"><p>The talk.</p></section>
<section data-title="Backup" data-appendix><p>Opened on a question.</p></section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slides = pptx.Presentation(str(out)).slides

    main = next(s for s in slides[1].shapes if s.has_text_frame and s.text_frame.text == "2 / 2")
    assert main.text_frame.paragraphs[0]._p.find(qn("a:fld")).get("type") == "slidenum"
    backup = next(s for s in slides[2].shapes if s.has_text_frame and s.text_frame.text == "A1 / A1")
    assert backup.text_frame.paragraphs[0]._p.find(qn("a:fld")) is None


@needs_browser
def test_plain_tables_keep_their_regular_head_in_the_export(tmp_path: Path) -> None:
    """The export set every head cell bold whatever the page drew, so a document with
    data-tables="plain" showed a regular head on the page and a bold one in PowerPoint. A head
    cell now takes its weight and colour from the page, as every other run does."""
    from html_mcp_web.slides import build

    content = tmp_path / "content.html"
    content.write_text(CONTENT.replace('data-sub="Subtitle line"', 'data-sub="Subtitle line" data-tables="plain"'),
                       encoding="utf-8")
    (tmp_path / "fig").mkdir()
    from PIL import Image
    Image.new("RGB", (120, 60), "#3366aa").save(tmp_path / "fig" / "box.png")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "out" / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    prs = pptx.Presentation(str(out))
    table = next(shape for slide in prs.slides for shape in slide.shapes if shape.has_table).table
    head = table.cell(0, 0).text_frame.paragraphs[0].runs
    body = table.cell(2, 0).text_frame.paragraphs[0].runs
    assert head and not any(run.font.bold for run in head)
    assert {str(run.font.color.rgb) for run in head} == {str(run.font.color.rgb) for run in body}


@needs_browser
def test_list_markers_and_the_closing_page_export_as_drawn(tmp_path: Path) -> None:
    """Every bullet list took PowerPoint's dot, circle and square by its depth, whatever the
    page drew, so an outline's square markers and its unmarked sub-items came out as dots and
    circles. A marker follows the item's list-style: square stays square and none stays none.
    A closing page, drawn as the cover, is exported as the cover is."""
    from html_mcp_web.slides import build
    from pptx.oxml.ns import qn

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Talk</title>
<body data-author="Presenter" data-meta="Lab|Day">
<section data-layout="outline" data-title="Outline" data-current="Method">
  <ul><li>Background</li><li>Method<ul><li>Model</li></ul></li><li>Results</li></ul></section>
<section data-title="Points"><ul><li>One<ul><li>Under one</li></ul></li></ul><ol><li>First</li></ol></section>
<section data-layout="closing"><p class="label">Questions?</p></section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "out" / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slides = list(pptx.Presentation(str(out)).slides)

    def markers(slide, first):
        frame = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text.startswith(first)).text_frame
        found = []
        for paragraph in frame.paragraphs:
            properties = paragraph._p.find(qn("a:pPr"))
            char = properties.find(qn("a:buChar"))
            found.append(char.get("char") if char is not None
                         else "none" if properties.find(qn("a:buNone")) is not None
                         else properties.find(qn("a:buAutoNum")).get("type"))
        return found

    assert markers(slides[1], "Background") == ["▪", "▪", "none", "▪"]
    # A part's gap of 30px comes after its sub-items, as on the page, and the sub-list's 6px
    # stands between the part and its first sub-item. Each line starts where the page starts
    # it, and a marker is an Arial glyph hanging in room that grows with the part's type: the
    # deck's CJK face drew the square full width, over the part's first letter.
    outline = next(s for s in slides[1].shapes if s.has_text_frame and s.text_frame.text.startswith("Background"))
    lines = outline.text_frame.paragraphs
    gaps = [round(line.space_before.pt / 0.75) if line.space_before is not None else 0 for line in lines]
    assert gaps[1:] == [30, 6, 30], gaps
    starts = [round(int(line._p.find(qn("a:pPr")).get("marL")) / 9525) for line in lines]
    assert starts == [34, 34, 36, 34], starts
    first = lines[0]._p.find(qn("a:pPr"))
    assert first.find(qn("a:buFont")).get("typeface") == "Arial"
    assert round(-int(first.get("indent")) / 9525) == round(0.82 * 30)
    assert markers(slides[2], "One") == ["•", "◦"]
    assert markers(slides[2], "First") == ["arabicPeriod"]
    # A number takes the room the page gives it, past the 14px that set "1." against its word,
    # and no more than the list's own indent.
    number = next(s for s in slides[2].shapes if s.has_text_frame and s.text_frame.text.startswith("First"))
    properties = number.text_frame.paragraphs[0]._p.find(qn("a:pPr"))
    assert 14 < -int(properties.get("indent")) / 9525 <= int(properties.get("marL")) / 9525, properties.attrib
    closing = [shape.text_frame.text for shape in slides[3].shapes if shape.has_text_frame]
    assert "Questions?" in closing and "Presenter" in closing, closing


@needs_browser
def test_an_item_hanging_after_a_label_or_an_arrow_keeps_its_lines_in_powerpoint(tmp_path: Path) -> None:
    """PowerPoint starts every line of a paragraph but the first at one margin. An item whose
    later lines start after its label is one paragraph with that margin, its dot written as
    its first letters in Arial; a line opening with an arrow is a paragraph of its own, with
    no marker and no space above it, its later lines after the arrow."""
    from html_mcp_web.slides import build
    from pptx.oxml.ns import qn

    words = "leave the dough in the fridge overnight and fold it once in the morning before shaping " * 2
    content = tmp_path / "content.html"
    content.write_text(f'''<!doctype html>
<meta charset="utf-8">
<title>Talk</title>
<body data-author="Presenter" data-meta="Lab|Day">
<section data-title="Bread"><ul><li>Proof: {words}</li><li>Bake<br>&rarr; {words}</li><li>Shape it: round</li></ul></section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "out" / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    slide = list(pptx.Presentation(str(out)).slides)[1]
    proof, bake, arrow, shape = next(s for s in slide.shapes if s.has_text_frame and "Proof" in s.text_frame.text).text_frame.paragraphs
    first = proof._p.find(qn("a:pPr"))
    assert first.find(qn("a:buNone")) is not None
    assert [run.text for run in proof.runs[:2]] == ["•", " "] and proof.runs[2].text.startswith("Proof")
    assert all(run.font.name == "Arial" for run in proof.runs[:2])
    # The words after the label start further in than the label, which starts where Bake does.
    plain = bake._p.find(qn("a:pPr"))
    assert plain.find(qn("a:buChar")) is not None and bake.text == "Bake"
    room = -int(plain.get("indent"))
    assert int(first.get("marL")) + int(first.get("indent")) + room == pytest.approx(int(plain.get("marL")), abs=9525)
    assert int(first.get("marL")) > int(plain.get("marL")) + 20 * 9525
    after = arrow._p.find(qn("a:pPr"))
    assert after.find(qn("a:buNone")) is not None and arrow.text.startswith("→")
    assert int(after.get("marL")) + int(after.get("indent")) == pytest.approx(int(plain.get("marL")), abs=9525)
    assert int(after.get("indent")) < 0 and arrow.space_before.pt == 0
    # The labels of the list take the room of the wider one: the shorter goes on with spaces in
    # Arial as wide as the rest of that room, none larger than its text, which would make its
    # line taller, and both items' words start at one place.
    from itertools import takewhile
    pads = list(takewhile(lambda run: run.text.strip() == "", proof.runs[3:]))
    assert proof.runs[2].text.startswith("Proof") and pads and all(run.font.name == "Arial" for run in pads)
    assert all(run.font.size <= proof.runs[2].font.size for run in pads)
    assert int(first.get("marL")) == pytest.approx(int(shape._p.find(qn("a:pPr")).get("marL")), abs=9525)


def test_callouts_export_as_circled_numbers_in_the_rings_colour(tmp_path: Path) -> None:
    """A callout is a number in a ring of the skin's colour, in a bullet and in a figure.
    PowerPoint has no ring around a letter, so the number in text is the circled digit of the
    same number, as wide as the ring and in its colour. An item it opens is numbered by it:
    no marker, and a tab after the ring to where the item's later lines start. A figure travels as its own file, without the page's style sheet, so its
    ring carries the colours it is drawn in: without them it came out a black disc."""
    from html_mcp_web.slides import build
    from pptx.oxml.ns import qn
    from lxml import etree

    content = tmp_path / "content.html"
    content.write_text('''<!doctype html>
<meta charset="utf-8">
<title>Talk</title>
<body data-author="Presenter" data-meta="Lab|Day">
<section data-title="Steps"><svg viewBox="0 0 160 100" width="160"><rect x="10" y="20" width="130" height="70" fill="none" stroke="#888"/>
<text class="callout" x="140" y="20">12</text></svg>
<ul><li><span class="callout">1</span> Rinse the rice</li><li><span class="callout">12</span> Boil the water</li></ul></section>
</body>
''', encoding="utf-8")
    html = tmp_path / "slides.html"
    build(content, html, NEUTRAL)
    out = tmp_path / "out" / "deck.pptx"
    export_pptx(html.as_uri(), out, tmp_path, None)
    deck = pptx.Presentation(str(out))
    slide = list(deck.slides)[1]
    figure = next(part for part in deck.part.package.iter_parts() if str(part.partname).endswith(".svg"))
    drawn = etree.fromstring(figure.blob)
    circle = drawn.find(".//{http://www.w3.org/2000/svg}circle")
    number = drawn.find(".//{http://www.w3.org/2000/svg}g/{http://www.w3.org/2000/svg}text")
    stroke = re.fullmatch(r"rgb\((\d+), (\d+), (\d+)\)", circle.get("stroke") or "")
    assert stroke is not None and number.get("fill") == circle.get("stroke") and circle.get("fill"), etree.tostring(drawn)
    assert number.get("font-weight") == "bold" and number.text == "12"
    accent = "".join(f"{int(value):02X}" for value in stroke.groups())
    assert accent != "000000"

    items = next(s for s in slide.shapes if s.has_text_frame and "Rinse" in s.text_frame.text).text_frame.paragraphs
    for paragraph, glyph in zip(items, ("\u2460", "\u246b")):
        ring = paragraph.runs[0]
        # The item is numbered by its ring, which a tab follows to where its later lines start.
        assert ring.text == glyph + "\t", [run.text for run in paragraph.runs]
        properties = paragraph._p.find(qn("a:pPr"))
        assert properties.find(qn("a:buNone")) is not None and int(properties.get("indent")) == -int(properties.get("marL")) < 0
        assert str(ring.font.color.rgb) == accent
        # As wide as the ring, which is 1.7 times the ring's type: well above the words' size.
        assert ring.font.size.pt > paragraph.runs[1].font.size.pt * 1.2, (ring.font.size.pt, paragraph.runs[1].font.size.pt)


SECTIONED = '''<!doctype html>
<meta charset="utf-8">
<title>Sections</title>
<body data-author="A" data-meta="B">
<section data-layout="contents" data-title="Contents"><ol><li>Alpha</li></ol></section>
<section data-layout="divider" data-no="1"><p class="label">With a picture</p><img class="shot" src="fig/box.png" alt=""></section>
<section data-title="&lt;a href='https://example.com/'>First&lt;/a>"><p>One.</p></section>
<section data-layout="divider" data-no="2"><p class="label">Plain</p></section>
<section data-title="Second"><p>Two.</p></section>
<section data-layout="closing"></section>
<section data-title="Backup" data-appendix><p>Asked.</p></section>
</body>
'''


def sectioned(tmp_path: Path) -> Path:
    from html_mcp_web.slides import build
    from PIL import Image

    (tmp_path / "fig").mkdir()
    Image.new("RGB", (480, 270), "#3366aa").save(tmp_path / "fig" / "box.png")
    content = tmp_path / "content.html"
    content.write_text(SECTIONED, encoding="utf-8")
    build(content, tmp_path / "slides.html", NEUTRAL)
    out = tmp_path / "deck.pptx"
    export_pptx((tmp_path / "slides.html").as_uri(), out, tmp_path, None)
    return out


@needs_browser
def test_the_deck_has_one_named_layout_per_kind_of_page(tmp_path: Path) -> None:
    """With every ground baked into its own slide and python-pptx's layouts left as they came, a
    slide added later was a blank white page."""
    from pptx.enum.shapes import PP_PLACEHOLDER
    from pptx.oxml.ns import qn

    prs = pptx.Presentation(str(sectioned(tmp_path)))
    layouts = {layout.name: layout for layout in prs.slide_layouts}
    assert list(layouts) == ["cover", "contents", "divider", "body", "closing"]
    assert all(_background(layout) for layout in layouts.values())
    assert [slide.slide_layout.name for slide in prs.slides] == [
        "cover", "contents", "divider", "body", "divider", "body", "closing", "body"]
    # A divider with a picture of its own keeps it, and the layout does not take it.
    own = [number for number, slide in enumerate(prs.slides, 1) if _background(slide) is not None]
    assert own == [3]

    title, number = sorted(layouts["body"].placeholders, key=lambda shape: shape.placeholder_format.idx)
    assert title.placeholder_format.type == PP_PLACEHOLDER.TITLE and title.text_frame.text == ""
    assert number.placeholder_format.type == PP_PLACEHOLDER.SLIDE_NUMBER and number.name == "Page total"
    # An empty title typed into takes the bar title's look.
    body = prs.slides[3]
    drawn = body.shapes.title.text_frame.paragraphs[0].runs[0].font
    default = title._element.txBody.find(qn("a:lstStyle")).find(qn("a:lvl1pPr")).find(qn("a:defRPr"))
    assert int(default.get("sz")) == int(drawn.size.pt * 100)
    assert default.find(f"{qn('a:solidFill')}/{qn('a:srgbClr')}").get("val") == str(drawn.color.rgb)
    assert (title.left, title.top) == (body.shapes.title.left, body.shapes.title.top)

    # M counts the pages before the appendix; an appendix label stays a text box of its own.
    totals = [next((shape.text_frame.text for shape in slide.shapes if shape.name == "Page total"), None)
              for slide in prs.slides]
    assert totals == [f"{page} / 7" for page in range(1, 8)] + [None]
    assert any(shape.has_text_frame and shape.text_frame.text == "A1 / A1" and not shape.is_placeholder
               for shape in prs.slides[7].shapes)

    # A new slide of the body layout has the layout's ground and an empty title to type into.
    added = prs.slides.add_slide(layouts["body"])
    assert _background(added) is None and [shape.has_text_frame for shape in added.placeholders] == [True]
    assert added.shapes.title is not None


@needs_browser
def test_the_package_holds_nothing_loose(tmp_path: Path) -> None:
    """PowerPoint refuses a file with a relationship to nothing or a layout its master does not
    list, which python-pptx and LibreOffice open all the same."""
    import posixpath
    import zipfile

    from lxml import etree

    out = sectioned(tmp_path)
    with zipfile.ZipFile(out) as archive:
        names = archive.namelist()
        parts = {name: archive.read(name) for name in names}
    assert len(set(names)) == len(names)
    package = "{http://schemas.openxmlformats.org/package/2006/relationships}"
    types = etree.fromstring(parts["[Content_Types].xml"])
    defaults = {node.get("Extension").lower() for node in types if node.tag.endswith("}Default")}
    overrides = {node.get("PartName").lstrip("/") for node in types if node.tag.endswith("}Override")}
    assert overrides <= set(parts), overrides - set(parts)

    def relationships(part: str) -> dict[str, tuple[str, str]]:
        folder, _, name = part.rpartition("/")
        rels = posixpath.join(folder, "_rels", name + ".rels")
        if rels not in parts:
            return {}
        return {node.get("Id"): (node.get("Type").rsplit("/", 1)[1],
                                 posixpath.normpath(posixpath.join(folder, node.get("Target"))).lstrip("/"))
                for node in etree.fromstring(parts[rels]).iter(f"{package}Relationship")
                if node.get("TargetMode") != "External"}

    reached, waiting = set(), [""]
    while waiting:
        for _, target in relationships(waiting.pop()).values():
            assert target in parts, target
            if target not in reached:
                reached.add(target)
                waiting.append(target)
    loose = {name for name in parts if not name.endswith(".rels") and name != "[Content_Types].xml"}
    assert loose == reached, loose ^ reached
    assert all(name in overrides or name.rsplit(".", 1)[1].lower() in defaults for name in reached)

    ns = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
          "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
    master = "ppt/slideMasters/slideMaster1.xml"
    listed = etree.fromstring(parts[master]).findall("p:sldLayoutIdLst/p:sldLayoutId", ns)
    led = relationships(master)
    layouts = {name for name in parts if re.fullmatch(r"ppt/slideLayouts/slideLayout\d+\.xml", name)}
    assert sorted(led[node.get(f"{{{ns['r']}}}id")][1] for node in listed) == sorted(layouts)
    assert sorted(target for kind, target in led.values() if kind == "slideLayout") == sorted(layouts)
    ids = [node.get("id") for node in listed]
    ids += [node.get("id") for node in etree.fromstring(parts["ppt/presentation.xml"]).findall(
        "p:sldMasterIdLst/p:sldMasterId", ns)]
    assert len(set(ids)) == len(ids) and all(int(value) >= 2 ** 31 for value in ids)
    for name, data in parts.items():
        if name.endswith(".xml") and name != "[Content_Types].xml":
            named = {value for node in etree.fromstring(data).iter() for key, value in node.attrib.items()
                     if key.startswith(f"{{{ns['r']}}}")}
            every = relationships(name).keys() | {node.get("Id") for node in etree.fromstring(
                parts.get(posixpath.join(posixpath.dirname(name), "_rels", posixpath.basename(name) + ".rels"),
                          b"<none/>")).iter(f"{package}Relationship")}
            assert named - {""} <= every, (name, named - every)
    # A link's id has to name a link: the id a slide's title carries is some other part's elsewhere.
    for name, data in parts.items():
        if re.fullmatch(r"ppt/(slides|slideLayouts)/\w+\.xml", name):
            links = {node.get("Id"): node.get("Type").rsplit("/", 1)[1] for node in etree.fromstring(
                parts[posixpath.join(posixpath.dirname(name), "_rels", posixpath.basename(name) + ".rels")])}
            for node in etree.fromstring(data).iter("{http://schemas.openxmlformats.org/drawingml/2006/main}hlinkClick"):
                assert links[node.get(f"{{{ns['r']}}}id")] == "hyperlink", name
    for name in sorted(layouts):
        assert [target for _, target in relationships(name).values() if "slideMaster" in target] == [master]
    for name in parts:
        if re.fullmatch(r"ppt/(slides|slideLayouts)/\w+\.xml", name):
            shapes = [node.get("id") for node in etree.fromstring(parts[name]).iter(f"{{{ns['p']}}}cNvPr")]
            assert len(set(shapes)) == len(shapes), name
        if re.fullmatch(r"ppt/slides/\w+\.xml", name):
            assert [kind for kind, _ in relationships(name).values()].count("slideLayout") == 1
