"""The agent's slides written as html, pictures and frames in a deck made from a kit's page
(html_mcp_web/native/slides.py, received/pptx_compose.py), through the coordinator of a running server: the
template builds them, Chrome exports them and the editors' host does the rest of the batch."""
from __future__ import annotations

import asyncio
import io
import re
from functools import lru_cache
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from lxml import etree  # noqa: E402
from PIL import Image  # noqa: E402

from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.native.session import make  # noqa: E402
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from html_mcp_web.received.pptx_save import reachable  # noqa: E402
from html_mcp_web.server import HtmlReviewServer  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received_pptx import (  # noqa: E402
    OFFICE, changed_parts, commented, element, korean_pptx, led_to, parts_of, picture, rels_of, slides_of, tag, zipped,
)
from tests.test_mcp_server import available_port  # noqa: E402

pytestmark = [needs_browser, needs_editors]

TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "neutral-slides"
DRAWING = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 100"><rect width="400" height="100" fill="#0a7"/>'
           '<text x="20" y="60" font-size="30">A drawing</text></svg>')
CONTENT = """<!doctype html><html><head><meta charset="utf-8"><title>Sharding the test suite</title></head>
<body data-author="Build team" data-meta="Weekly sync|22 September 2026">
<section data-title="First page"><p class="lead">What was slow<cite>smith</cite>.</p><p>Alpha one</p>
<aside class="script"><p>Say the first thing.</p></aside></section>
<section data-title="Second page"><p class="lead">What changed.</p><p>Beta two</p><img src="figure.svg" style="width:400px">
<aside class="script"><p>Say the second thing.</p></aside></section>
<section data-title="Third page"><p class="lead">What is left.</p><p>Gamma three</p></section>
<section data-title="Backup" data-appendix><p class="lead">In reserve.</p><p>Delta four</p></section>
<ol class="references"><li id="smith">A. Smith, Tests in shards, 2020.</li><li id="jones">B. Jones, Runners, 2021.</li></ol>
</body></html>
"""
CONFIG = """artifacts:
  Talk:
    layout: slides
    main: talk/slides.html
    content: talk/content.html
    template: neutral-slides
    file: talk/file-pptx/document.pptx
port: {port}
"""
NEW = """<section data-title="New page"><p class="lead">Two sources<cite>jones, smith</cite>.</p><p>Epsilon five</p>
<aside class="script"><p>Say the new thing.</p></aside></section>"""


@lru_cache
def exported(content: str) -> bytes:
    """The deck the pptx export makes of *content*, as Edit makes the artifact's file."""
    import tempfile

    from html_mcp_web.pptx_export import export_pptx
    from html_mcp_web.slides import build

    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        (folder / "figure.svg").write_text(DRAWING, "utf-8")
        (folder / "content.html").write_text(content, "utf-8")
        build(folder / "content.html", folder / "slides.html", TEMPLATE)
        export_pptx((folder / "slides.html").as_uri(), folder / "out.pptx", folder, TEMPLATE)
        return (folder / "out.pptx").read_bytes()


class Talk:
    """The project of the deck, served, and its coordinator."""

    async def start(self, root: Path, data: bytes, config: str = CONFIG, watch=lambda app: None) -> None:
        self.root, port = root, available_port()
        (root / "talk").mkdir()
        (root / "talk/content.html").write_text(CONTENT, "utf-8")
        (root / "talk/slides.html").write_text("<html><body><section class='page'></section></body></html>", "utf-8")
        (root / "figure.svg").write_text(DRAWING, "utf-8")
        (root / "photo.png").write_bytes(picture((200, 30, 30), "PNG", (300, 100)))
        make(root, "Talk", root / "talk/file-pptx", "pptx", data)
        (root / ".html-mcp-web.yaml").write_text(config.format(port=port), "utf-8")
        self.server = HtmlReviewServer(load_config(root / ".html-mcp-web.yaml"))
        app = self.server.create_app()
        app.on_startup.clear()
        app.on_cleanup.clear()
        self.asked = watch(app)
        self.client = TestClient(TestServer(app, port=port))
        await self.client.start_server()
        self.of = self.server.natives["Talk"]

    async def stop(self) -> None:
        self.of.close()
        await self.client.close()

    @property
    def data(self) -> bytes:
        return self.of.revisions.bytes(self.of.revisions.current().number)

    async def edit(self, *ops: dict) -> dict:
        return await self.of.agent_edit(self.of.revisions.current().number, list(ops))

    async def lines(self) -> str:
        return (await self.of.read(None, None))["text"]

    async def owner(self, change) -> dict:
        """The owner's *change* of the parts as their editor writes them, autosaved."""
        n0 = await self.written(self.data)
        baseline = await self.of.baseline(n0)
        parts = parts_of(n0)
        change(parts)
        return await self.of.save(zipped(parts), self.of.revisions.current().number, baseline)

    async def written(self, data: bytes) -> bytes:
        """The deck *data* as the editor writes it, nothing edited."""
        (self.root / "in.pptx").write_bytes(data)
        return (await self.of.host.baseline(self.root / "in.pptx", "pptx", self.root / "out.pptx")).read_bytes()


@pytest.fixture
async def talk(tmp_path: Path):
    one = Talk()
    await one.start(tmp_path, await asyncio.to_thread(exported, CONTENT))
    yield one
    await one.stop()


def titles(data: bytes) -> list[str]:
    """Each slide's title and its page number, as a program shows the field."""
    file, out = Package.open(data), []
    for at, slide in enumerate(file.sections, 1):
        root = file.xml(slide)
        for field in root.iterfind(f".//{tag('a:fld')}[@type='slidenum']/{tag('a:t')}"):
            field.text = str(at)
        texts = ["".join(one.itertext(tag("a:t"))) for one in root.iter(tag("a:p"))]
        number = next((text for text in texts if re.fullmatch(r"A?\d+ / A?\d+", text)), "")
        out.append(f"{next(text for text in texts if text)} | {number}")
    return out


def whole(data: bytes, before: bytes) -> None:
    """The guarantees of the package: names, ids and relationships of their own, and no part left behind."""
    parts, was, file = parts_of(data), parts_of(before), Package.open(data)
    assert len({name.lower() for name in file.names}) == len(file.names)
    assert set(parts) - reachable(parts, {""}) <= set(was) - reachable(was, {""}) | {"[Content_Types].xml"}
    deck = etree.fromstring(parts["ppt/presentation.xml"])
    slides = [entry.get("id") for entry in deck.iter(tag("p:sldId"))]
    assert len(set(slides)) == len(slides) == len(file.sections)
    for name in [name for name in parts if name.endswith(".rels")]:
        ids = [entry.get("Id") for entry in etree.fromstring(parts[name])]
        assert len(set(ids)) == len(ids), name
    for slide in [slide for slide in file.sections if parts[slide] != was.get(slide)]:
        ids = [one.get("id") for one in file.xml(slide).iter("{*}cNvPr")]
        assert len(set(ids)) == len(ids), slide


async def test_a_slide_of_html_goes_in_as_the_kit_makes_it(talk: Talk) -> None:
    """Catches: a page that calls itself 2 of 2 and its first reference 1; a second layout of the same name; the
    slides beside it written again."""
    before = talk.data
    answer = await talk.edit({"op": "insert_slides", "after": "s3", "html": NEW})
    assert titles(talk.data) == ["Sharding the test suite | 1 / 5", "First page | 2 / 5", "Second page | 3 / 5",
                                 "New page | 4 / 5", "Third page | 5 / 5", "Backup | A1 / A1"]
    assert answer["changed"] == ["s4"]
    whole(talk.data, before)
    parts, was = parts_of(talk.data), parts_of(before)
    changed = {name for name in was if parts.get(name) != was[name]}
    totals = {name for name in was if b"Page total" in was[name]}
    assert changed == {"[Content_Types].xml", "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels", *totals}
    assert all(parts[name] == was[name].replace(b"<a:t> / 4</a:t>", b"<a:t> / 5</a:t>") for name in totals)
    assert not [name for name in parts if "slideLayout" in name and name not in was]
    text = await talk.lines()
    # The deck gave Smith 1 already; Jones is new to it.
    assert "s4.sh2.p0 ¶ Two sources\\[2, 1\\]." in text
    assert "s4.sh4.p0 ¶ \\[1\\] A. Smith, Tests in shards, 2020.\ns4.sh5.p0 ¶ \\[2\\] B. Jones, Runners, 2021." in text
    assert "s4.n ¶ Say the new thing." in text and "s4 slide [body]" in text
    # Its ground is the layout's own.
    assert b"<p:bg>" not in parts[slides_of(parts)[3]]


async def test_a_new_slide_has_its_formulas_pictures_and_script(talk: Talk, monkeypatch) -> None:
    """Catches: a formula left as its source, a figure without its picture or its formula, or a script lost, because
    the browser may load the project's files alone."""
    from html_mcp_web.chrome import Page

    page = """<section data-title="Sums"><p>The sum $\\frac{a}{b}$ is small.</p><img src="figure.svg" style="width: 300px">
<figure><svg viewBox="0 0 400 100" width="400" height="100"><rect width="400" height="100" fill="#a07"/>
<foreignObject x="20" y="20" width="200" height="50"><div style="font-size: 16px">$x^2$</div></foreignObject></svg>
<figcaption>A square</figcaption></figure><aside class="script"><p>Say it slowly.</p></aside></section>"""
    made = []
    for kept in (True, False):
        with monkeypatch.context() as let:
            if not kept:
                let.setattr(Page, "keep_to", lambda *others: None)
            batch = (await talk.edit({"op": "insert_slides", "after": "s2", "html": page}))["batch"]
        parts, text = parts_of(talk.data), await talk.lines()
        slide = slides_of(parts)[2]
        held = {name: re.sub(rb"\{[0-9A-F-]{36}\}", b"", parts[name]) for name in reachable(parts, {slide}) if name.startswith("ppt/media/")}
        made.append((text, re.sub(rb"\{[0-9A-F-]{36}\}", b"", parts[slide]), sorted(held.values())))
        assert "s3.n ¶ Say it slowly." in text and "$" not in text.partition("s3 slide")[2].partition("s4 slide")[0]
        await talk.of.undo(batch)
    assert made[0] == made[1] and len(made[0][2]) >= 3


async def test_the_new_slides_stand_where_the_batch_puts_them(talk: Talk) -> None:
    """Catches: a ref after an inserted slide taken for another one; slides behind one anchor in another order; one put
    at the end of the talk counted as the appendix; the host's operations lost, or its refusal naming another."""
    first, second = (f'<section data-title="{name}"><p class="lead">Words.</p></section>' for name in ("One", "Two"))
    answer = await talk.edit(
        {"op": "insert_slides", "after": "s2", "html": first},
        {"op": "set_text", "block": "s3.sh0.p0", "text": "Second page, retitled"},
        {"op": "add_slide", "after": "s2"},
        {"op": "insert_slides", "after": "s2", "html": second},
        {"op": "delete_slide", "slide": "s1"},
        {"op": "insert_slides", "after": "s4", "html": second + first.replace("<section", "<section data-appendix")})
    text = await talk.lines()
    assert [line.split("**")[1] if "**" in line else "" for line in text.splitlines() if ".sh0.p0 " in line] == [
        "First page", "One", "", "Two", "Second page, retitled", "Third page", "Two", "One", "Backup"]
    assert [said.rpartition("| ")[2] for said in titles(talk.data)] == [
        *(f"{at} / 7" for at in range(1, 8)), "A1 / A2", "A1 / A1"]
    assert answer["changed"] == ["s2", "s3", "s4", "s5.sh0.p0", "s7", "s8"]
    with pytest.raises(ReceivedFileError, match=r"^op 2 \(set_text s1\.sh90\.p0\): there is no shape"):
        await talk.edit({"op": "insert_slides", "after": "s2", "html": first},
                        {"op": "set_text", "block": "s1.sh90.p0", "text": "x"})


async def test_a_slide_is_replaced_in_its_place(talk: Talk) -> None:
    """Catches: the script written on the page lost with the slide; parts of the old slide left in the file, or a
    picture another slide shows taken out with it; the appendix counted anew."""
    before = talk.data
    page = '<section data-title="Rewritten"><p class="lead">New words.</p></section>'
    answer = await talk.edit({"op": "replace_slide", "slide": "s3", "html": page})
    assert answer["changed"] == ["s3"]
    assert titles(talk.data)[2:] == ["Rewritten | 3 / 4", "Third page | 4 / 4", "Backup | A1 / A1"]
    assert "s3.n ¶ Say the second thing." in await talk.lines()
    whole(talk.data, before)
    parts, was = parts_of(talk.data), parts_of(before)
    assert parts["ppt/presentation.xml"] == was["ppt/presentation.xml"]
    assert not [name for name in parts if name.endswith(".svg")] and slides_of(was)[2] not in parts
    await talk.edit({"op": "replace_slide", "slide": "s5", "html": NEW})
    assert titles(talk.data)[4] == "New page | A1 / A1" and "s5.n ¶ Say the new thing." in await talk.lines()
    whole(talk.data, before)


def tied(data: bytes) -> bytes:
    """*data* with a shape on slide 2 and its notes that jump to slide 3, a custom show of slides 2 and 3, and two
    sections, slides 1 to 3 and the rest."""
    parts = parts_of(data)
    slides = slides_of(parts)
    notes = next(name for name in led_to(parts, slides[1]).values() if "notesSlide" in name)

    def jumping(root) -> None:
        next(root.iter(tag("p:cNvPr"))).append(element('<a:hlinkClick r:id="rId90" action="ppaction://hlinksldjump"/>'))

    def linked(root) -> None:
        etree.SubElement(root, root[0].tag, Id="rId90", Type=f"{OFFICE}/slide", Target=f"../slides/{slides[2].rpartition('/')[2]}")

    def listed(root) -> None:
        ids = [(entry.get("id"), entry.get(tag("r:id"))) for entry in root.find(tag("p:sldIdLst"))]
        root.find(tag("p:defaultTextStyle")).addprevious(element(
            '<p:custShowLst><p:custShow name="Short" id="0"><p:sldLst>' + "".join(f'<p:sld r:id="{rid}"/>' for _, rid in ids[1:3])
            + "</p:sldLst></p:custShow></p:custShowLst>"))
        held = ["".join(f'<p14:sldId id="{number}"/>' for number, _ in part) for part in (ids[:3], ids[3:])]
        ends = root.find(tag("p:extLst"))
        (etree.SubElement(root, tag("p:extLst")) if ends is None else ends).append(element(
            f'<p:ext uri="{{521415D9-36F7-43E2-AB2F-B90AF26B5E84}}"><p14:sectionLst>' + "".join(
                f'<p14:section name="{name}" id="{{{name}}}"><p14:sldIdLst>{ids}</p14:sldIdLst></p14:section>'
                for name, ids in zip("12", held)) + "</p14:sectionLst></p:ext>"))
    return zipped(changed_parts(parts, (slides[1], jumping), (notes, jumping), (rels_of(slides[1]), linked),
                                (rels_of(notes), linked), ("ppt/presentation.xml", listed)))


def jumps(data: bytes) -> list[int]:
    """The numbers of the slides that slide 2, its notes and the custom show lead to."""
    parts = parts_of(data)
    slides = slides_of(parts)

    def led(part: str, name: str) -> list[int]:
        return [slides.index(led_to(parts, part)[one.get(tag("r:id"))]) + 1 for one in etree.fromstring(parts[part]).iter(tag(name))]

    notes = next(name for name in led_to(parts, slides[1]).values() if "notesSlide" in name)
    return [*led(slides[1], "a:hlinkClick"), *led(notes, "a:hlinkClick"), *led("ppt/presentation.xml", "p:sld")]


def shared(data: bytes) -> list[list[int]]:
    """The numbers of the slides in each section."""
    root = etree.fromstring(parts_of(data)["ppt/presentation.xml"])
    ids = [entry.get("id") for entry in root.find(tag("p:sldIdLst"))]
    return [[ids.index(one.get("id")) + 1 for one in section.iter(tag("p14:sldId"))] for section in root.iter(tag("p14:section"))]


async def test_what_led_to_a_replaced_slide_leads_to_the_new_one(tmp_path: Path) -> None:
    """Catches: the old slide kept in the file by a link on another slide or in its notes, which goes on leading to it;
    the link of the notes a slide keeps turned to the slide itself; an undo that leaves the links on the new slide."""
    before = tied(await asyncio.to_thread(exported, CONTENT))
    state = [3, 3, 2, 3], [[1, 2, 3], [4, 5]]
    assert (jumps(before), shared(before)) == state
    page = '<section data-title="Rewritten"><p class="lead">New words.</p></section>'
    talk = Talk()
    await talk.start(tmp_path, before)

    def typed(at: int, was: bytes, now: bytes):
        def change(parts) -> None:
            slide = slides_of(parts)[at]
            assert was in parts[slide]
            parts[slide] = parts[slide].replace(was, now)
        return change

    try:
        batch = (await talk.edit({"op": "replace_slide", "slide": "s3", "html": page}))["batch"]
        whole(talk.data, before)
        assert (jumps(talk.data), shared(talk.data)) == state and slides_of(parts_of(before))[2] not in parts_of(talk.data)
        assert titles(talk.data)[2] == "Rewritten | 3 / 4" and "s3.n ¶ Say the second thing." in await talk.lines()

        await talk.owner(typed(3, b"Gamma three", b"Gamma typed"))
        await talk.of.undo(batch)
        assert (jumps(talk.data), shared(talk.data)) == state and titles(talk.data)[2] == "Second page | 3 / 4"
        assert slides_of(parts_of(talk.data)) == slides_of(parts_of(before)) and "Gamma typed" in await talk.lines()
        assert parts_of(talk.data).keys() == parts_of(before).keys()

        # Put onto what the owner typed meanwhile on the slide that has the link.
        async def flush(message: dict) -> None:
            if message["type"] == "native-flush":
                await talk.owner(typed(1, b"Alpha one", b"Alpha typed"))

        talk.of.broadcast, told = flush, talk.of.broadcast
        await talk.edit({"op": "replace_slide", "slide": "s3", "html": page})
        talk.of.broadcast = told
        whole(talk.data, before)
        assert (jumps(talk.data), shared(talk.data)) == state and slides_of(parts_of(before))[2] not in parts_of(talk.data)
        assert "Alpha typed" in await talk.lines()

        await talk.edit({"op": "replace_slide", "slide": "s2", "html": page})
        parts = parts_of(talk.data)
        slides = slides_of(parts)
        notes = next(name for name in led_to(parts, slides[1]).values() if "notesSlide" in name)
        assert sorted(name for name in led_to(parts, notes).values() if "/slides/" in name) == sorted(slides[1:3])
    finally:
        await talk.stop()


@pytest.mark.parametrize("ops", [
    [{"op": "insert_slides", "after": "s2", "html": NEW}],
    [{"op": "insert_slides", "after": "s2", "html": '<section data-layout="divider"><h2>Part</h2></section>'}],
    [{"op": "replace_slide", "slide": "s3", "html": NEW}],
    [{"op": "insert_picture", "slide": "s4", "path": "figure.svg", "frame": {"x": 40, "y": 300, "w": 400, "h": 100}}],
    [{"op": "replace_picture", "block": "s3.sh4", "path": "photo.png"}],
])
async def test_undo_takes_it_back_and_what_the_owner_typed_stays(talk: Talk, ops: list[dict]) -> None:
    """At once, and after the owner has typed elsewhere. Then the same batch made while the owner's typing was on its way,
    which goes first and has the batch put onto it."""
    first, count = talk.data, len(slides_of(parts_of(talk.data)))
    batch = (await talk.edit(*ops))["batch"]
    await talk.of.undo(batch)
    assert talk.data == first

    def typed(parts) -> None:
        slide = slides_of(parts)[1]
        assert b"Alpha one" in parts[slide]
        parts[slide] = parts[slide].replace(b"Alpha one", b"Alpha typed")

    batch = (await talk.edit(*ops))["batch"]
    made = await talk.lines()
    await talk.owner(typed)
    assert await talk.lines() == made.replace("Alpha one", "Alpha typed")
    await talk.of.undo(batch)
    parts = parts_of(talk.data)
    assert (await talk.lines()).replace("typed", "one") == (await talk.of.host.read(
        write(talk.root / "first.pptx", first), "pptx", None, None))["text"]
    assert len(slides_of(parts)) == count and b"Alpha typed" in parts[slides_of(parts)[1]]

    talk.of.revisions.append(first, "restore", None, [])
    base, saved = talk.of.revisions.current(), []

    async def flush(message: dict) -> None:
        if message["type"] == "native-flush":
            saved.append(await talk.owner(typed))

    talk.of.broadcast = flush
    await talk.of.agent_edit(base.number, ops)
    assert saved[0]["revision"] == base.number + 1 == talk.of.revisions.current().number - 1
    assert await talk.lines() == made.replace("Alpha one", "Alpha typed")
    whole(talk.data, first)


@pytest.mark.parametrize("op", [{"op": "insert_slides", "after": "s2", "html": NEW},
                                {"op": "insert_picture", "slide": "s4", "path": "figure.svg", "frame": {"x": 40, "y": 300, "w": 400, "h": 100}}])
async def test_the_owner_waits_for_nothing_while_the_new_is_drawn(talk: Talk, op: dict) -> None:
    """Catches: the editor locked, and the owner's save held, while the batch waits for somebody's export; what is drawn
    written over what the owner typed meanwhile."""
    def typed(parts) -> None:
        slide = slides_of(parts)[1]
        parts[slide] = parts[slide].replace(b"Alpha one", b"Alpha typed")

    told, shown = [], talk.of.broadcast

    async def broadcast(message: dict) -> None:
        told.append(message["type"])
        await shown(message)

    talk.of.broadcast = broadcast
    async with talk.server.pdf_lock:
        batch = asyncio.ensure_future(talk.edit(op))
        done, _ = await asyncio.wait({batch}, timeout=3)
        assert not done and "native-lock" not in told and "native-flush" not in told
        saved = await asyncio.wait_for(talk.owner(typed), 10)
    answer = await batch
    assert (saved["revision"], answer["revision"]) == (2, 3) and told.count("native-lock") == told.count("native-unlock") == 1
    assert "Alpha typed" in await talk.lines()
    whole(talk.data, talk.of.revisions.bytes(1))


@pytest.mark.parametrize("way", ["back", "back and again", "made again", "unreadable", "out of the config"])
async def test_what_is_drawn_for_a_file_no_longer_edited_is_refused(talk: Talk, way: str) -> None:
    """Catches: a batch written into the file after the owner went back to the page or had the file made from it again
    while it was drawn, or once the file could not be read; one refused though the file is edited as it was."""
    config, record = talk.root / ".html-mcp-web.yaml", talk.root / "talk/file-pptx/received.json"
    talk.server.native_editors = lambda: {"editors": "0123456789ab", "reason": None}

    async def asked(what: str, **body) -> None:
        reply = await talk.client.post(f"/artifacts/Talk/native/{what}", json=body)
        assert reply.status == 200, await reply.text()

    async def page_again(runtime, fmt, out) -> dict:
        out.write_bytes(exported(CONTENT))
        return {}

    talk.server.export_page = page_again
    async with talk.server.pdf_lock:
        batch = asyncio.ensure_future(talk.edit({"op": "insert_slides", "after": "s2", "html": NEW}))
        assert not (await asyncio.wait({batch}, timeout=3))[0]
        if way.startswith("back") or way == "made again":
            await asked("back")
        if way == "back and again":
            await asked("convert", format="pptx", again=True)
        if way == "made again":
            await asked("convert", format="pptx")
        if way == "unreadable":
            (talk.root / "talk/file-pptx/received.pptx").write_bytes(b"")
            for path in talk.of.revisions.folder.glob("*.pptx"):
                path.write_bytes(b"")
            record.write_text("{", "utf-8")
            await talk.server.apply_config()
            assert "Talk" not in talk.server.natives
        if way == "out of the config":
            config.write_text(f"artifacts:\n  Other: {{layout: slides, main: talk/slides.html}}\nport: {talk.server.config.port}\n", "utf-8")
            await talk.server.apply_config()
    files = {path: path.read_bytes() for path in (talk.root / "talk/file-pptx").glob("document.*")}
    versions = sorted(path.name for path in talk.of.revisions.folder.glob("*.pptx"))
    if way == "back and again":
        assert (await batch)["revision"] == 2 and "Epsilon five" in await talk.lines()
        return
    with pytest.raises(ReceivedFileError, match="made from its page again" if way == "made again" else "not edited here any more"):
        await batch
    assert {path: path.read_bytes() for path in files} == files
    assert sorted(path.name for path in talk.of.revisions.folder.glob("*.pptx")) == versions


async def test_a_conflict_with_the_owner_is_refused(talk: Talk) -> None:
    """Catches: the words the owner typed on a slide gone with the slide that replaces it."""
    def typed(parts) -> None:
        slide = slides_of(parts)[2]
        parts[slide] = parts[slide].replace(b"Beta two", b"Beta typed")

    async def flush(message: dict) -> None:
        if message["type"] == "native-flush":
            await talk.owner(typed)

    talk.of.broadcast = flush
    with pytest.raises(ReceivedFileError, match="the agent's batch was not written"):
        await talk.edit({"op": "replace_slide", "slide": "s3", "html": NEW})
    assert "Beta typed" in await talk.lines()


async def test_a_picture_goes_in_and_says_where_it_is_made(talk: Talk) -> None:
    """Catches: a picture stretched to its frame; a drawing without the picture other programs show; a source or
    words the next read does not give; the old picture left in the file, or one still shown taken out."""
    before = talk.data
    answer = await talk.edit(
        {"op": "insert_picture", "slide": "s4", "path": "figure.svg", "frame": {"x": 40, "y": 300, "w": 400, "h": 300},
         "source": "Figma 12:34 [draft]", "alt": "Bars"},
        {"op": "insert_picture", "slide": "s4", "path": "photo.png", "frame": {"x": 500, "y": 300, "w": 300, "h": 300}})
    shapes = max(int(one) for one in re.findall(r"s4\.sh(\d+)", await talk.lines()))
    assert answer["changed"] == [f"s4.sh{shapes - 1}", f"s4.sh{shapes}"]
    assert f"s4.sh{shapes - 1} {{picture source: Figma 12:34 \\[draft\\]}}" in await talk.lines()
    whole(talk.data, before)
    from pptx import Presentation

    drawing, photo = list(Presentation(io.BytesIO(talk.data)).slides[3].shapes)[-2:]
    px = [[round(value / 9525) for value in (one.left, one.top, one.width, one.height)] for one in (drawing, photo)]
    assert px == [[40, 400, 400, 100], [500, 400, 300, 100]]
    assert drawing._element.nvPicPr.cNvPr.get("descr") == "Bars" and b"svgBlip" in etree.tostring(drawing._element)
    fallback = Image.open(io.BytesIO(drawing.image.blob)).convert("RGBA")
    assert fallback.size == (3840, 960) and fallback.getpixel((3800, 10)) == (0, 170, 119, 255)

    # The drawing is on s3 as well, from the export; the one of s4 is another file of the same picture.
    media = {name for name in parts_of(talk.data) if "media/" in name}
    await talk.edit({"op": "replace_picture", "block": f"s4.sh{shapes - 1}", "path": "photo.png"})
    drawing = list(Presentation(io.BytesIO(talk.data)).slides[3].shapes)[-2]
    assert [round(value / 9525) for value in (drawing.left, drawing.top, drawing.width, drawing.height)] == [40, 400, 400, 133]
    assert "Figma 12:34" in await talk.lines() and drawing._element.nvPicPr.cNvPr.get("descr") == "Bars"
    after = {name for name in parts_of(talk.data) if "media/" in name}
    assert after < media and len(media - after) == 2 and media - after <= media - set(parts_of(before))
    whole(talk.data, before)


async def test_a_figures_own_link_says_where_it_is_made(tmp_path: Path) -> None:
    """Catches: a deck made of a page whose figures are linked that says {picture}, a new export's link not told, or
    the link gone with a picture that has none."""
    one, first, second = Talk(), "https://www.figma.com/design/k?node-id=1-2&t=a", "https://www.figma.com/design/k?node-id=3-4"
    linked = DRAWING.replace("<svg ", '<svg data-figma="{}" ')
    content = CONTENT.replace('<img src="figure.svg" style="width:400px">',
                              linked.format(first.replace("&", "&amp;")).replace("<svg ", '<svg style="width:400px" '))
    await one.start(tmp_path, await asyncio.to_thread(exported, content))
    try:
        ref = re.search(r"(s3\.sh\d+) \{picture source: (.*)\}", await one.lines())
        assert ref[2] == first.replace("_", "\\_")
        for name, svg in (("new", linked.format(second)), ("plot", linked.replace("figma", "datadeck").format("~/iv.datadeck#g1"))):
            (tmp_path / f"{name}.svg").write_text(svg, "utf-8")
        frame = {"x": 40, "y": 300, "w": 200, "h": 50}
        for op, said in (({"path": "photo.png"}, first), ({"path": "new.svg"}, second), ({"path": "figure.svg"}, second),
                         ({"path": "plot.svg"}, "~/iv.datadeck#g1"), ({"path": "new.svg", "source": "by hand"}, "by hand")):
            await one.edit({"op": "replace_picture", "block": ref[1], **op})
            assert f"{ref[1]} {{picture source: {said}}}" in await one.lines()
        await one.edit({"op": "insert_picture", "slide": "s4", "path": "new.svg", "frame": frame},
                       {"op": "duplicate_slide", "slide": "s3"})
        assert [f"{{picture source: {said}}}" in await one.lines() for said in (second, "by hand")] == [True, True]
        assert (await one.lines()).count("{picture source: by hand}") == 2
    finally:
        await one.stop()


@pytest.mark.parametrize("lang, words", [("en", "Figure Wiq"), ("ko", "그림의 글꼴 시험")])
async def test_a_new_picture_is_set_in_the_pages_own_type(lang: str, words: str, tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches: the words of a drawing that names no font, as an export of a figure for the page does, set in the
    browser's own serif, or Korean ones in what this computer has for them."""
    import shutil

    from html_mcp_web.kits import CJK_FACES
    from html_mcp_web.native.slides import Kit

    template, face = tmp_path / "template", CJK_FACES["ko"] / "NotoSansCJKkr-Regular.woff2"
    shutil.copytree(TEMPLATE, template)
    if lang == "en":
        # A large face, which takes a while to be read.
        (template / "fonts").mkdir()
        face = Path(shutil.copy(CJK_FACES["ko"] / "NotoSerifCJKkr-Bold.woff2", template / "fonts/face.woff2"))
        with (template / "skin.css").open("a", encoding="utf-8") as css:
            css.write('@font-face { font-family: "Kit Face"; src: url(fonts/face.woff2) format("woff2"); }\n'
                      ':root { --font: "Kit Face", monospace; }\n')
    content = tmp_path / "said.html"
    content.write_text(f'<body data-lang="{lang}"></body>', "utf-8")
    (tmp_path / "plain.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 100">'
                                        f'<text x="9" y="70" font-size="60">{words}</text></svg>', "utf-8")
    one = Talk()
    await one.start(tmp_path, await asyncio.to_thread(exported, CONTENT))
    monkeypatch.setattr(Kit, "_template", lambda self: template)
    monkeypatch.setattr(Kit, "content", lambda self: content)
    try:
        await one.edit({"op": "insert_picture", "slide": "s4", "path": "plain.svg", "frame": {"x": 40, "y": 300, "w": 500, "h": 100}})
        from pptx import Presentation

        shape = list(Presentation(io.BytesIO(one.data)).slides[3].shapes)[-1]
        ink = Image.open(io.BytesIO(shape.image.blob)).convert("RGBA").getbbox()
        # The ink ends a little inside what the letters take.
        assert 0 < 60 * width_in(face, words) - (ink[2] - ink[0]) / (3840 / 500) < 12
    finally:
        await one.stop()


def width_in(face: Path, words: str) -> float:
    """How wide *words* stand in *face*, in ems."""
    from fontTools.ttLib import TTFont

    font = TTFont(face)
    return sum(font["hmtx"][font.getBestCmap()[ord(one)]][0] for one in words) / font["head"].unitsPerEm


async def test_a_frame_is_set_in_the_pages_own_pixels(talk: Talk) -> None:
    from pptx import Presentation

    before = parts_of(talk.data)
    answer = await talk.edit({"op": "set_frame", "block": "s3.sh4", "x": 100, "w": 640.5})
    assert answer["changed"] == ["s3.sh4"]
    was, now = (Presentation(io.BytesIO(data)).slides[2].shapes[4] for data in (talk.of.revisions.bytes(1), talk.data))
    assert (now.left, now.width, now.top, now.height) == (100 * 9525, round(640.5 * 9525), was.top, was.height)
    slide = slides_of(before)[2]
    assert {name for name, data in parts_of(talk.data).items() if data != before[name]} == {slide}


@pytest.mark.parametrize("ops, why", [
    ([{"op": "insert_slides", "after": "s9", "html": NEW}], r"op 1 \(insert_slides s9\): there is no slide s9"),
    ([{"op": "insert_slides", "after": "s1"}], r"op 1 \(insert_slides s1\): it needs 'html'"),
    ([{"op": "insert_slides", "after": "s1", "html": "<p>x</p>"}], "<p> stands outside a section"),
    ([{"op": "replace_slide", "slide": "s2", "html": NEW + NEW}], "holds 2 sections, not one"),
    ([{"op": "insert_slides", "after": "s1", "html": "<section><p>x</p></section>"}],
     "could not be built: each .*requires data-title"),
    ([{"op": "insert_slides", "after": "s1", "html": NEW.replace("jones", "nobody")}], 'names "nobody"'),
    ([{"op": "insert_slides", "after": "s1", "html": NEW.replace("<p>Eps", '<img src="../x.png"><p>Eps')}], "not a file inside"),
    ([{"op": "replace_slide", "slide": "s2", "html": NEW}, {"op": "set_notes", "slide": "s2", "text": "x"}],
     r"op 2 \(set_notes s2\): op 1 replaces that slide"),
    ([{"op": "set_frame", "block": "s2.sh1", "x": 1}, {"op": "delete_slide", "slide": "s2"}], "op 2 deletes that slide"),
    ([{"op": "insert_picture", "slide": "s2", "path": "../x.png", "frame": {"x": 0, "y": 0, "w": 9, "h": 9}}], "inside the project"),
    ([{"op": "insert_picture", "slide": "s2", "path": "talk/content.html", "frame": {"x": 0, "y": 0, "w": 9, "h": 9}}],
     "is not an svg, png, jpg or gif"),
    ([{"op": "insert_picture", "slide": "s2", "path": "photo.png", "frame": {"x": 0, "y": 0, "w": 0, "h": 9}}], "'frame' cannot be"),
    ([{"op": "replace_picture", "block": "s2.sh1", "path": "photo.png"}], r"\(replace_picture s2.sh1\): it is not a picture"),
    ([{"op": "set_frame", "block": "s2.sh50", "x": 1}], "there is no shape s2.sh50"),
    ([{"op": "set_frame", "block": "s2.sh1"}], "it needs one of x, y, w, h"),
    ([{"op": "set_frame", "block": "s2.sh1", "x": "1"}], "'x' cannot be \"1\""),
])
async def test_what_cannot_be_written_is_refused_whole(talk: Talk, ops: list[dict], why: str) -> None:
    ops = [{"op": "set_text", "block": "s4.sh0.p0", "text": "Gone too"}, *ops] if "op 1" not in why and "op 2" not in why else ops
    with pytest.raises(ReceivedFileError, match=why):
        await talk.edit(*ops)
    assert talk.of.revisions.current().number == 1


async def test_a_received_deck_takes_pictures_and_frames_and_no_html(tmp_path: Path) -> None:
    """Of 4:3, with a master of its own, sections, comments and groups. Catches: a kit's page put into it; a picture placed
    as if the slide were a kit's; a box whose place is its layout's moved to a corner; a table's columns left as wide."""
    from pptx import Presentation

    talk, received = Talk(), commented(korean_pptx())
    config = re.sub(r"    (?:content|template|file): .*\n", "", CONFIG).replace("talk/slides.html", "talk/file-pptx/document.html").replace(
        "layout: slides", "layout: document\n    content: talk/file-pptx/content.html\n    template: neutral-document\n"
        "    received: talk/file-pptx/received.pptx")
    await talk.start(tmp_path, received, config)
    try:
        for op in ({"op": "insert_slides", "after": "s1"}, {"op": "replace_slide", "slide": "s2"}):
            with pytest.raises(ReceivedFileError, match="was not made from a kit's page"):
                await talk.edit({**op, "html": NEW})
        deck = Presentation(io.BytesIO(received))
        lines = await talk.lines()
        table = re.search(r"^(s\d+\.sh\d+) table", lines, re.M)[1]
        group = re.search(r"^(s\d+\.sh\d+) group", lines, re.M)[1]
        inside = re.search(rf"^{re.escape(group)}\.\d+", lines, re.M)[0]

        def shape(data: bytes, ref: str):
            slide, at = re.fullmatch(r"s(\d+)\.sh(\d+)", ref).groups()
            return Presentation(io.BytesIO(data)).slides[int(slide) - 1].shapes[int(at)]

        answer = await talk.edit(
            {"op": "insert_picture", "slide": "s2", "path": "figure.svg", "frame": {"x": 0, "y": 0, "w": 640, "h": 160}},
            {"op": "set_frame", "block": "s1.sh0", "y": 10}, {"op": "set_frame", "block": table, "w": 320, "h": 160},
            {"op": "set_frame", "block": group, "x": 64})
        whole(talk.data, received)
        half = deck.slide_width // 2
        assert abs(shape(talk.data, next(ref for ref in answer["changed"] if ref.startswith("s2."))).width - half) < 2
        was, now = shape(received, "s1.sh0"), shape(talk.data, "s1.sh0")
        assert (now.left, now.width, now.height) == (was.left, was.width, was.height) and now.top == round(deck.slide_width / 128)
        sized = shape(talk.data, table)
        assert abs(sum(column.width for column in sized.table.columns) - sized.width) < 9 and sized.width == round(half / 2)
        assert shape(talk.data, group).left == round(deck.slide_width / 20)
        with pytest.raises(ReceivedFileError, match="is in a group; name the group"):
            await talk.edit({"op": "set_frame", "block": inside, "x": 1})
        await talk.of.undo(answer["batch"])
        assert talk.data == received
    finally:
        await talk.stop()


async def test_the_editor_keeps_where_a_picture_is_made(talk: Talk) -> None:
    """Catches: a source lost, or an owner's save refused, once the editor has written the slide, or a copy of it."""
    await talk.edit({"op": "insert_picture", "slide": "s4", "path": "photo.png", "frame": {"x": 40, "y": 300, "w": 300, "h": 100},
                     "source": "figures/a.datadeck"})
    ref = re.search(r"s4\.(sh\d+) \{picture source: figures/a\.datadeck\}", await talk.lines())[1]

    def typed(parts) -> None:
        slide = slides_of(parts)[3]
        parts[slide] = parts[slide].replace(b"Gamma three", b"Gamma typed")

    await talk.owner(typed)
    await talk.edit({"op": "duplicate_slide", "slide": "s4"})
    text = await talk.lines()
    assert "Gamma typed" in text and all(f"{slide}.{ref} {{picture source: figures/a.datadeck}}" in text for slide in ("s4", "s5"))


async def test_a_layout_the_deck_lacks_comes_with_the_slide(talk: Talk) -> None:
    """Catches: a divider put on the layout of a body page; two layouts of a kind after a second one."""
    before = talk.data
    page = '<section data-layout="divider"><h2>Part</h2></section>'
    await talk.edit({"op": "insert_slides", "after": "s2", "html": page})
    await talk.edit({"op": "insert_slides", "after": "s4", "html": page})
    whole(talk.data, before)
    kinds = [re.search(rb'<p:cSld name="([^"]*)"', data)[1].decode() for name, data in parts_of(talk.data).items()
             if re.fullmatch(r"ppt/slideLayouts/[^/]+\.xml", name)]
    assert sorted(kinds) == ["body", "cover", "divider"]
    assert [line for line in (await talk.lines()).splitlines() if "slide [divider]" in line] == ["s3 slide [divider]", "s5 slide [divider]"]


async def test_the_first_notes_of_a_deck_come_with_a_slide(tmp_path: Path) -> None:
    """A deck whose page had no scripts has no notes master either. Catches: the slide's notes lost, or the undo of the
    slide refused once the owner has typed."""
    data = await asyncio.to_thread(exported, re.sub(r"\n<aside.*?</aside>", "", CONTENT, flags=re.S))
    assert not [name for name in parts_of(data) if "notes" in name]
    talk = Talk()
    await talk.start(tmp_path, data)
    try:
        batch = (await talk.edit({"op": "insert_slides", "after": "s2", "html": NEW}))["batch"]
        assert "s3.n ¶ Say the new thing." in await talk.lines()
        whole(talk.data, data)

        def typed(parts) -> None:
            slide = slides_of(parts)[1]
            parts[slide] = parts[slide].replace(b"Alpha one", b"Alpha typed")

        await talk.owner(typed)
        await talk.of.undo(batch)
        text = await talk.lines()
        assert "Alpha typed" in text and "new thing" not in text and len(slides_of(parts_of(talk.data))) == 5
    finally:
        await talk.stop()


async def test_a_slide_whose_ground_the_layout_does_not_show_keeps_its_own(tmp_path: Path) -> None:
    """Catches: a slide put on the look of a layout the owner has changed since."""
    parts = parts_of(await asyncio.to_thread(exported, CONTENT))
    body = next(name for name, data in parts.items() if re.fullmatch(r"ppt/slideLayouts/[^/]+\.xml", name) and b'<p:cSld name="body"' in data)
    rid = re.search(rb'<p:bg>.*?r:embed="([^"]+)"', parts[body], re.S)[1].decode()
    rels = etree.fromstring(parts[body.replace("slideLayouts/", "slideLayouts/_rels/") + ".rels"])
    ground = "ppt/media/" + next(one.get("Target") for one in rels if one.get("Id") == rid).rpartition("/")[2]
    kits, parts[ground] = parts[ground], picture((200, 30, 30), "PNG", (1280, 720))
    talk = Talk()
    await talk.start(tmp_path, zipped(parts))
    try:
        await talk.edit({"op": "insert_slides", "after": "s2", "html": NEW})
        whole(talk.data, zipped(parts))
        from html_mcp_web.pptx_export import _same_ground
        from pptx import Presentation

        slide, now = Presentation(io.BytesIO(talk.data)).slides[2], parts_of(talk.data)
        own = re.search(rb'<p:bg>.*?r:embed="([^"]+)"', now[slides_of(now)[2]], re.S)[1].decode()
        assert _same_ground(slide.part.related_part(own).blob, kits) and now[ground] == parts[ground]
    finally:
        await talk.stop()


@pytest.mark.parametrize("kind", ["absolute", "link"])
async def test_a_picture_from_outside_the_project_is_refused(talk: Talk, tmp_path_factory, kind: str) -> None:
    """Catches: a file of the machine put into a deck by its whole path, or through a link in the project."""
    outside = tmp_path_factory.mktemp("elsewhere") / "secret.png"
    outside.write_bytes(picture((0, 0, 0), "PNG", (30, 30)))
    (talk.root / "link.png").symlink_to(outside)
    path = {"absolute": str(outside), "link": "link.png"}[kind]
    for op in ({"op": "insert_picture", "slide": "s2", "path": path, "frame": {"x": 0, "y": 0, "w": 9, "h": 9}},
               {"op": "replace_picture", "block": "s3.sh4", "path": path},
               {"op": "insert_slides", "after": "s2", "html": f'<section data-title="A"><p>x</p><img src="{path}"></section>'}):
        with pytest.raises(ReceivedFileError, match="inside the project"):
            await talk.edit(op)
    assert talk.of.revisions.current().number == 1


def write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


async def test_a_slide_is_replaced_in_the_batch_that_puts_others_in(talk: Talk) -> None:
    """Catches: the place of new slides looked for by a slide the batch has replaced by then."""
    before = talk.data
    await talk.edit({"op": "insert_slides", "after": "s2", "html": NEW},
                    {"op": "replace_slide", "slide": "s2", "html": NEW.replace("New page", "Another first")})
    assert [title.split(" | ")[0] for title in titles(talk.data)][1:5] == ["Another first", "New page", "Second page", "Third page"]
    whole(talk.data, before)


async def test_a_slide_deleted_while_its_replacement_is_drawn_stays_deleted(talk: Talk) -> None:
    async with talk.server.pdf_lock:
        batch = asyncio.ensure_future(talk.edit({"op": "replace_slide", "slide": "s3", "html": NEW}))
        assert not (await asyncio.wait({batch}, timeout=3))[0]
        await talk.edit({"op": "delete_slide", "slide": "s3"})
    deleted = talk.data
    with pytest.raises(ReceivedFileError, match="s3 was deleted meanwhile.*nothing was written"):
        await batch
    assert talk.data == deleted


async def test_a_suggestion_does_not_act_on_a_deck_made_from_the_page_again(talk: Talk) -> None:
    """Catches: the slide that has the old one's place, name and number in the new export moved for it."""
    first = '<section data-title="First page">'
    added = CONTENT.replace(first, f'<section data-title="Added"><p>Words.</p></section>{first}')
    await talk.of.remake(await asyncio.to_thread(exported, added), lambda: None, lambda: asyncio.sleep(0))
    made = talk.data
    with pytest.raises(ReceivedFileError, match="nothing was|not written"):
        await talk.of.agent_edit(1, [{"op": "move_slide", "slide": "s3", "after": "s1"}], late=True)
    assert talk.data == made


async def test_suggested_slides_go_into_a_deck_changed_since(talk: Talk) -> None:
    """Catches: a late batch of new slides that takes back what was written meanwhile, or is refused for it; one
    that replaces a slide whose words were changed since written over them."""
    asked = [{"op": "insert_slides", "after": "s2", "html": NEW}]
    over = [{"op": "replace_slide", "slide": "s3", "html": NEW}]
    beta = next(line.split()[0] for line in (await talk.lines()).splitlines() if "Beta two" in line)
    await talk.edit({"op": "replace_text", "block": beta, "find": "Beta", "with": "Second"})
    before = talk.data
    await talk.of.agent_edit(1, asked, late=True)
    text = await talk.lines()
    assert "Epsilon five" in text and "Second two" in text and "Beta two" not in text
    whole(talk.data, before)
    now = talk.data
    with pytest.raises(ReceivedFileError):
        await talk.of.agent_edit(1, over, late=True)
    assert talk.data == now
