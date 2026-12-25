"""A received PowerPoint file imported: a page per slide, drawn by the editors bundle or, without
it, in words. The drawings come from a file someone else made, so what may stand in the page's
markup is tested on decks and on painter's folders made to break out of it."""
from __future__ import annotations

import hashlib
import io
import json
import re
from pathlib import Path

import pytest

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

import yaml  # noqa: E402
from lxml import etree, html as lxml_html  # noqa: E402

from html_mcp_web.config import ArtifactConfig, load_config  # noqa: E402
from html_mcp_web.native import editors, projection  # noqa: E402
from html_mcp_web.native.revisions import Revisions  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from html_mcp_web.received.pptx_import import import_pptx  # noqa: E402
from html_mcp_web.received.slide_svg import safe_slide  # noqa: E402
from tests.html_chrome import launch, needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received_pptx import korean_pptx, parts_of, picture, rels_of, zipped  # noqa: E402
from tests.test_browser import available_port, wait_until  # noqa: E402

TITLES = ["지역혁신 연구사업 보고", "추진 계획", "자동 맞춤", "예산 표", "묶음 도형", "분기별 매출", "현장 사진", "추진 절차",
          "차례로 나타나기", "소개 영상", "Slide 11", "수식과 도형"]
SLIDE = "ppt/slides/slide{}.xml".format
TYPES = "[Content_Types].xml"
SVG = 'xmlns="http://www.w3.org/2000/svg"'
FOLDER = "artifacts/보고"


def _build(folder: Path) -> None:
    from html_mcp_web.document import build

    build(folder / "content.html", folder / "document.html",
          Path(__file__).parents[1] / "templates" / "neutral-document")


def imported(tmp_path: Path, data: bytes, name: str = "보고.pptx", built: bool = False) -> tuple[Path, dict]:
    result = import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, name,
                         then=(lambda made: _build(tmp_path / made["folder"])) if built else None)
    return tmp_path / result["folder"], result


def pages_of(markup: str) -> list:
    return lxml_html.document_fromstring(markup.encode("utf-8")).xpath('//section[contains(@class, "page")]')


def under(page):
    """The words of what stands under *page*, "" for nothing."""
    after = page.getnext()
    return after.text_content() if after is not None and after.get("class") == "script-block" else ""


def no_editors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(editors, "installed", lambda: None)


@needs_editors
@pytest.mark.parametrize("name", ["content.html", "document.html"])
def test_a_deck_is_imported_with_a_page_per_slide(tmp_path: Path, name: str) -> None:
    data = korean_pptx()
    folder, result = imported(tmp_path, data, built=True)
    assert (folder / "received.pptx").read_bytes() == (folder / "document.pptx").read_bytes() == data
    assert yaml.safe_load((tmp_path / ".html-mcp-web.yaml").read_text("utf-8"))["artifacts"]["보고"] == {
        "layout": "document", "main": f"{FOLDER}/document.html", "template": "neutral-document",
        "content": f"{FOLDER}/content.html", "received": f"{FOLDER}/received.pptx"}
    markup = (folder / name).read_text("utf-8")
    pages = pages_of(markup)
    assert [page.get("data-title") for page in pages] == TITLES
    assert all("data-received" in page.attrib for page in pages)  # the layout check judges no sender's slide
    for page, title in zip(pages, TITLES):
        assert page.xpath("./svg/@viewbox | ./svg/@viewBox") == ["0 0 9144000 6858000"]
        assert title in page.text_content() or title.startswith("Slide ")
    assert under(pages[1]) == "발표자 메모: 예산 표를 먼저 설명한다" and under(pages[0]) == ""
    assert Revisions(tmp_path, "보고", "pptx").current().number == 1
    # Each picture and each face is a file of the artifact's media folder.
    named = set(re.findall(r'href="(artifacts/[^"]+)"', markup))
    assert named == {f"{FOLDER}/media/{file.name}" for file in (folder / "media").glob("*.jpg")} and len(named) == 3
    faces = re.findall(r'font-family: "(pptx-f[\d-]+)"; src: url\("[^"]*/media/([0-9a-f]{16}\.woff2)"\)', markup)
    assert {face for face, _ in faces} == set(re.findall(r'font-family="(pptx-f[\d-]+),', markup))
    assert {file for _, file in faces} == {file.name for file in (folder / "media").glob("*.woff2")}
    if name == "document.html":
        assert "width: 254mm; height: 190.5mm" in markup


def test_a_deck_without_the_editors_still_gives_its_text(tmp_path: Path, monkeypatch) -> None:
    no_editors(monkeypatch)
    parts = parts_of(korean_pptx())
    parts[SLIDE(3)] = re.sub(rb"<p:sld ", b'<p:sld show="0" ', parts[SLIDE(3)], count=1)
    folder, result = imported(tmp_path, zipped(parts), built=True)
    for name in ("content.html", "document.html"):
        pages = pages_of((folder / name).read_text("utf-8"))
        assert [page.get("data-title") for page in pages] == TITLES
        assert all("html-mcp-web editors fetch" in page.text_content() for page in pages)
        for number, said in ((1, "2026년 4분기"), (2, "자세한 내용은 사업 안내 참고"), (4, "1,080"), (5, "안쪽 묶음의 글"),
                             (7, "사진 설명: 실험실 전경"), (12, "삼각형")):
            assert said in pages[number - 1].text_content()
        assert under(pages[1]) == "발표자 메모: 예산 표를 먼저 설명한다"
        assert under(pages[2]) == "Hidden in the slide show"
    assert any("html-mcp-web editors fetch" in line for line in result["report"])
    package = Package.open(korean_pptx())
    assert import_pptx(package, "보고", None, "media").media == {}


@needs_browser
@needs_editors
def test_words_on_a_slide_take_a_comment(tmp_path: Path) -> None:
    """The quote runs over two lines and over the edges of faces (2021년), and is found by its words
    in a projection where the slide stands elsewhere and holds one more box."""
    from html_mcp_web.project_server import SharedProjectServer

    said = " ".join(f"AI기반 {year}년 계획을" for year in range(2021, 2033))
    parts = parts_of(korean_pptx())
    parts[SLIDE(9)] = parts[SLIDE(9)].replace("둘째 항목".encode(), said.encode())
    folder, _ = imported(tmp_path, zipped(parts), built=True)
    port = available_port()
    config = tmp_path / ".html-mcp-web.yaml"
    config.write_text(config.read_text("utf-8").replace("port: 8765", f"port: {port}"), "utf-8")
    assert f"port: {port}" in config.read_text("utf-8")
    anchors = """
      const tag = document.querySelector('meta[name="html-mcp-static"]').content;
      const { createAnchors } = await import(`/static/${tag}/page/anchors.js`);
      const anchors = createAnchors({ digest: () => arguments[0] });
      const doc = document.querySelector("#artifact-frame").contentDocument;
      const page = doc.querySelector('section.page[data-slide="9"]');
    """
    shared = SharedProjectServer(load_config(config))
    browser = None
    try:
        shared.ensure()
        browser = launch()

        def shown(slides: int) -> None:
            browser.navigate(f"http://127.0.0.1:{port}")
            wait_until(lambda: browser.execute_script(
                'const doc = document.querySelector("#artifact-frame")?.contentDocument;'
                'return doc?.readyState === "complete" && doc.fonts.status === "loaded"'
                ' && doc.querySelectorAll("section.page").length === arguments[0]', [slides]))

        shown(12)
        quoted = browser.execute_script(anchors + r"""
          const spans = [...page.querySelectorAll("tspan")].filter((one) => one.closest("text").textContent.includes("AI기반"));
          const first = spans.find((one) => /20\d\d/.test(one.textContent));
          const line = first.getAttribute("y");
          const last = spans.find((one) => one.getAttribute("y") !== line && /20\d\d/.test(one.textContent));
          const at = (one) => one.textContent.indexOf("20");
          const range = doc.createRange();
          range.setStart(first.firstChild, at(first)); range.setEnd(last.firstChild, at(last) + 4);
          return { anchor: anchors.captureTextAnchor(range), text: range.toString() };""", ["before"])
        # The faces are under the folder's name, Korean here, and load from there.
        assert set(browser.execute_script(anchors + """
          return [...doc.fonts].filter((face) => face.family.includes("pptx-f")).map((face) => face.status);""", [""])) <= {
              "loaded", "unloaded"}
        assert quoted["text"].startswith("2021년 계획을 AI기반 2022년") and quoted["text"] in said
        # The slide's number and its boxes change: the path of the anchor leads nowhere now.
        box = parts[SLIDE(9)].index(b"<p:sp>")
        parts[SLIDE(9)] = parts[SLIDE(9)][:box] + re.search(rb"<p:sp>.*?</p:sp>", parts[SLIDE(3)], re.S).group() + parts[SLIDE(9)][box:]
        projection.write_projection(folder, zipped(parts), "보고", media_dir=f"{FOLDER}/media")
        _build(folder)
        shown(12)
        found = browser.execute_script(anchors + """
          const range = anchors.resolveAnchor(arguments[1]);
          return range === null ? null : { text: range.toString(), inside: page.contains(range.commonAncestorContainer) };""",
                                       ["after", quoted["anchor"]])
        assert found == {"text": quoted["text"], "inside": True}
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


def markup_faults(markup: str) -> list[str]:
    """What the page's markup holds that runs, or names a place outside the artifact's media/."""
    root = lxml_html.document_fromstring(markup.encode("utf-8"))
    faults = []
    for node in root.iter(etree.Element):
        if node.tag.lower() in ("script", "foreignobject", "iframe", "object", "embed", "a", "link", "set", "animate",
                                "animatetransform", "base", "form"):
            faults.append(f"<{node.tag}>")
        for name, value in node.attrib.items():
            if name.lower().startswith("on") or "javascript:" in value.lower():
                faults.append(f"{node.tag} {name}")
            if name.lower() in ("href", "xlink:href", "src") and not re.fullmatch(rf"#s\d+-[\w-]+|{FOLDER}/media/[0-9a-f]{{16}}\.\w+", value):
                faults.append(f"{node.tag} {name}={value}")
            faults += [f"{node.tag} {name}: {to}" for to in re.findall(r"url\(([^)]*)\)", value) if not re.fullmatch(r"#s\d+-[\w-]+", to)]
        if node.tag == "style":
            faults += [to for to in re.findall(r"url\(([^)]*)\)|@import", node.text or "")
                       if not re.fullmatch(r'"artifacts/[%\w]+/media/[0-9a-f]{16}\.woff2"|data:font/woff2;base64,[\w+/=]+', to)]
    return faults


EVIL = "&quot;&gt;&lt;/svg&gt;&lt;script&gt;alert(1)&lt;/script&gt;&lt;g onload=&quot;x()"


@pytest.mark.parametrize("drawn", [pytest.param(True, marks=needs_editors), False])
def test_svg_from_a_file_carries_no_script_or_outside_link(tmp_path: Path, monkeypatch, drawn: bool) -> None:
    if not drawn:
        no_editors(monkeypatch)
    parts = parts_of(korean_pptx())
    for number in (2, 7):
        parts[SLIDE(number)] = re.sub(
            rb'(<p:cNvPr id="\d+" name=")[^"]*"(?: descr="[^"]*")?',
            lambda found: found.group(1) + f'{EVIL}" descr="{EVIL}" title="javascript:x()"'.encode(), parts[SLIDE(number)])
    # In the words too: a title, a text and the notes.
    parts[SLIDE(2)] = parts[SLIDE(2)].replace("추진 계획</a:t>".encode(), EVIL.encode() + b"</a:t>", 1)
    parts[SLIDE(2)] = parts[SLIDE(2)].replace("예산 검토".encode(), EVIL.encode())
    notes = next(name for name in parts if "notesSlides/notesSlide" in name and "발표자 메모".encode() in parts[name])
    parts[notes] = parts[notes].replace("발표자 메모".encode(), EVIL.encode())
    parts[rels_of(SLIDE(2))] = parts[rels_of(SLIDE(2))].replace(b"https://example.org/plan", b"javascript:alert(3)")
    folder, _ = imported(tmp_path, zipped(parts), built=True)
    for name in ("content.html", "document.html"):
        markup = (folder / name).read_text("utf-8")
        assert markup_faults(markup) == []
        assert "<script>alert(1)</script>" in pages_of(markup)[1].text_content()  # as words
    assert "example.org" not in (folder / "content.html").read_text("utf-8")
    assert not [file for file in (folder / "media").glob("*") if file.suffix not in (".jpg", ".woff2")]


HOSTILE = f'''<svg {SVG} xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:x="http://www.w3.org/1999/xhtml"
 viewBox="0 0 9 9" onload="a()" width="9">
<!-- c --><?xml-stylesheet href="https://outside.example/a.css"?>
<script>a()</script><style>@import "https://outside.example/a.css"</style><title>&lt;script&gt;</title><desc>d</desc>
<foreignObject><x:script>a()</x:script><x:iframe src="javascript:a()"/></foreignObject><x:script>a()</x:script>
<a xlink:href="javascript:a()" href="javascript:a()"><rect width="1"/></a>
<animate attributeName="href" to="javascript:a()"/><set attributeName="onload" to="a()"/>
<animateTransform/><animateMotion/><handler/><metadata/><switch/><symbol id="s1-sy"/><marker/><textPath href="#s1-a"/>
<g id="s1--a" id2="x" class="page" tabindex="0" data-x="y" x:onload="a()" onclick="a()"/>
<g id="report-flow"/><g id="s2--other"/>
<image href="https://outside.example/a.png"/><image href="data:image/svg+xml,a"/><image href="media/p9.png"/>
<image href="javascript:a()"/><image xlink:href="media/p1.png"/><image href="media/p1.png" width="4" onerror="a()"/>
<use href="https://outside.example/a.svg#a"/><use href="#report-flow"/><use href="#s2--other"/><use xlink:href="#s1--a"/>
<use href="#s1--a"/>
<rect fill="url(https://outside.example/a)" stroke="url(#s2--other)" filter="url('#s1--a')" mask="url(#s1--a) url(x)"
 width="1" height="1;x" style="background:url(https://outside.example/a);fill:\\75rl(x);white-space:pre;behavior:url(x)"/>
<rect fill="URL(#s1--a)" clip-path="url(#s1--a)" transform="translate(1 1) url(x)"
 style="visibility:var(--x,url(x));mix-blend-mode:multiply;isolation:isolate/**/"/>
<text font-family="x&quot;;}}, url(x)" style="white-space:pre">&lt;script&gt;a()&lt;/script&gt;<tspan
 font-family="pptx-f1-1, sans-serif">글</tspan><script>b()</script> tail</text>
</svg>'''


def test_only_what_is_known_of_an_svg_is_written() -> None:
    drawn = safe_slide(HOSTILE.encode("utf-8"), 1, {"media/p1.png": "artifacts/a/media/0123.png"})
    assert re.sub(r">\n", ">", drawn.svg) == (
        '<svg viewBox="0 0 9 9" width="9"><g id="s1--a"></g><g></g><g></g>'
        '<image width="4" href="artifacts/a/media/0123.png"></image><use href="#s1--a"></use>'
        '<rect width="1" style="white-space:pre"></rect>'
        '<rect clip-path="url(#s1--a)" style="mix-blend-mode:multiply"></rect>'
        '<text font-family="sans-serif" style="white-space:pre">&lt;script&gt;a()&lt;/script&gt;'
        '<tspan font-family="pptx-f1-1, sans-serif">글</tspan> tail</text></svg>')
    assert drawn.faces == {"pptx-f1-1": {"글"}}


@pytest.mark.parametrize("data", [
    f'<!DOCTYPE svg [<!ENTITY e "a">]><svg {SVG}>&e;</svg>',
    f'<!DOCTYPE svg [<!ENTITY e SYSTEM "file:///etc/passwd">]><svg {SVG}><text>&e;</text></svg>',
    '<html xmlns="http://www.w3.org/1999/xhtml"><script/></html>', "<svg/>", "not xml"])
def test_a_drawing_that_is_no_plain_svg_is_refused(data: str) -> None:
    with pytest.raises(ReceivedFileError):
        safe_slide(data.encode("utf-8"), 1, {})


def painted_folder(tmp_path: Path, **answer) -> tuple[Package, Path]:
    """A deck of one slide with a picture, and a painter's folder for it that says *answer*."""
    from pptx import Presentation

    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[6]).shapes.add_picture(io.BytesIO(picture((1, 2, 3))), 0, 0)
    out = io.BytesIO()
    deck.save(out)
    folder = tmp_path / "painted"
    folder.mkdir()
    (folder / "slide-1.svg").write_text(
        f'<svg {SVG} viewBox="0 0 9 9"><image href="media/p1.jpg"/><text font-family="pptx-f1-1, sans-serif">a</text></svg>', "utf-8")
    said = {"slides": [{"file": "slide-1.svg", "charts": []}], "fonts": [], "pictures": {}, "undrawn": [], **answer}
    (folder / "paint.json").write_text(json.dumps(said), "utf-8")
    return Package.open(out.getvalue()), folder


def test_a_painters_folder_names_nothing_outside_the_deck_and_the_bundle(tmp_path: Path, monkeypatch) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (tmp_path / "secret.ttf").write_bytes(b"secret")
    monkeypatch.setattr(editors, "installed", lambda: bundle)
    package, folder = painted_folder(
        tmp_path, fonts=[{"id": "pptx-f1-1", "file": name} for name in ("../secret.ttf", str(tmp_path / "secret.ttf"))])
    made = import_pptx(package, "a", folder, "media")
    assert (made.media, made.style) == ({}, "") and "<image" not in made.html
    for slides in ([{"file": "../slide-1.svg", "charts": []}], [], [{"charts": []}], None):
        (folder / "paint.json").write_text(json.dumps(
            {"slides": slides, "fonts": [], "pictures": {}, "undrawn": []}), "utf-8")
        with pytest.raises(ReceivedFileError):
            import_pptx(package, "a", folder, "media")
    (folder / "paint.json").write_text(json.dumps(
        {"slides": [{"file": "slide-1.svg", "charts": []}], "fonts": [], "pictures": {"media/p1.jpg": "../../secret.ttf"},
         "undrawn": []}), "utf-8")
    with pytest.raises(ReceivedFileError, match="missing from the received file"):
        import_pptx(package, "a", folder, "media")


def test_a_picture_is_kept_by_what_its_bytes_are(tmp_path: Path) -> None:
    """An SVG, or a page, under a picture's name is written nowhere: opened by its address it could run."""
    svg = f'<svg {SVG}><script>alert(1)</script></svg>'.encode()
    package, folder = painted_folder(tmp_path)
    part = next(name for name in package.names if name.startswith("ppt/media/"))
    (folder / "paint.json").write_text(json.dumps(
        {"slides": [{"file": "slide-1.svg", "charts": []}], "fonts": [], "pictures": {"media/p1.jpg": part}, "undrawn": []}),
        "utf-8")
    made = import_pptx(package, "a", folder, "media")
    assert list(made.media) == [hashlib.sha256(package.read(part)).hexdigest()[:16] + ".jpg"] and "<image" in made.html
    for data in (svg, b"<!doctype html><script>alert(1)</script>"):
        package = Package.open(zipped({**parts_of(package.data), part: data}))
        made = import_pptx(package, "a", folder, "media")
        assert made.media == {} and "<image" not in made.html
        assert f"not drawn: {part}, a picture no browser shows safely" in made.report


def test_old_and_macro_formats_are_refused_with_what_to_do(tmp_path: Path) -> None:
    from hwpx.hwp5.cfb import build_compound_file

    old = build_compound_file([("PowerPoint Document", bytes(5000)), ("Current User", bytes(40))])
    parts = parts_of(korean_pptx())

    def of_type(kind: bytes) -> bytes:
        return zipped({**parts, TYPES: parts[TYPES].replace(
            b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml", kind)})

    macros = of_type(b"application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml")
    show = of_type(b"application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml")
    for data, name in ((old, "old.ppt"), (macros, "macros.pptm"), (show, "show.ppsx"), (old, "renamed.pptx")):
        with pytest.raises(ReceivedFileError, match=r"save it in PowerPoint as \.pptx"):
            import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, name)
    for name in ("a/x.ppt", "a/x.pptm"):
        with pytest.raises(ValueError, match=r"save it in PowerPoint as \.pptx"):
            ArtifactConfig.from_dict("a", {"layout": "document", "main": "a/document.html", "template": "neutral-document",
                                           "content": "a/content.html", "received": name})
    assert list(tmp_path.iterdir()) == []


@needs_editors
def test_a_deck_imported_without_the_editors_is_drawn_once_they_are_there(tmp_path: Path, monkeypatch) -> None:
    with monkeypatch.context() as without:
        no_editors(without)
        folder, _ = imported(tmp_path, korean_pptx())
    marked = (Revisions(tmp_path, "보고", "pptx").folder / "projected").read_text("utf-8")
    sha = hashlib.sha256(korean_pptx()).hexdigest()
    assert marked == sha and not projection.is_current(marked, sha, "pptx") and projection.is_current(marked, sha, "docx")
    drawn_by = projection.write_projection(folder, korean_pptx(), "보고", media_dir=f"{FOLDER}/media")
    marked = projection.marker(sha, drawn_by)
    assert projection.is_current(marked, sha, "pptx") and "<svg" in (folder / "content.html").read_text("utf-8")
    # Drawings are not given up for words because the editors are gone, nor for other editors' lack.
    no_editors(monkeypatch)
    assert projection.is_current(marked, sha, "pptx") and not projection.is_current(marked, "0" * 64, "pptx")


@needs_editors
async def test_a_saved_deck_is_drawn_again(tmp_path: Path) -> None:
    from tests.received_pptx import typed
    from tests.test_native_session_pptx import Deck, on

    deck = Deck(tmp_path)
    await deck.owner(on(SLIDE(1), typed("지역혁신 연구사업 보고", "고친 제목")))
    await deck.of.project_now()
    pages = pages_of((deck.of.folder / "content.html").read_text("utf-8"))
    assert pages[0].get("data-title") == "고친 제목" and "고친 제목" in pages[0].xpath("./svg")[0].text_content()
    current = deck.of.revisions.current()
    assert (deck.of.revisions.folder / "projected").read_text("utf-8") == f"{current.sha256} {editors.installed().name}"


@needs_editors
def test_faces_are_cut_once_and_old_ones_are_taken_away(tmp_path: Path, monkeypatch) -> None:
    from html_mcp_web.received import pptx_import

    folder, _ = imported(tmp_path, korean_pptx(), built=True)
    before = {file.name for file in (folder / "media").glob("*.woff2")}
    cut = []
    monkeypatch.setattr(pptx_import, "_cut", lambda source, text, real=pptx_import._cut: cut.append(text) or real(source, text))
    written = (folder / "content.html").stat().st_mtime_ns
    projection.write_projection(folder, korean_pptx(), "보고", media_dir=f"{FOLDER}/media")
    assert cut == [] and (folder / "content.html").stat().st_mtime_ns == written
    parts = parts_of(korean_pptx())
    parts[SLIDE(9)] = parts[SLIDE(9)].replace("둘째".encode(), "힣".encode())
    projection.write_projection(folder, zipped(parts), "보고", media_dir=f"{FOLDER}/media")
    assert len(cut) == 1 and "힣" in cut[0]
    now = {file.name for file in (folder / "media").glob("*.woff2")}
    assert before < now  # the page still shown names the old one
    _build(folder)
    projection.write_projection(folder, zipped(parts), "보고", media_dir=f"{FOLDER}/media")
    assert len({file.name for file in (folder / "media").glob("*.woff2")}) == len(before)


@needs_editors
def test_a_painter_that_fails_leaves_the_text_and_says_so(tmp_path: Path, monkeypatch) -> None:
    broken = tmp_path / "bundle"
    (broken / "host").mkdir(parents=True)
    (broken / "host" / "host.mjs").write_text('process.stdout.write(JSON.stringify({ failed: "a <b> fault" }));', "utf-8")
    monkeypatch.setattr(editors, "installed", lambda: broken)
    folder, result = imported(tmp_path, korean_pptx())
    pages = pages_of((folder / "content.html").read_text("utf-8"))
    assert len(pages) == 12 and all("The slides are not drawn: a <b> fault." in page.text_content() for page in pages)
    assert "The slides are not drawn: a <b> fault." in result["report"]
