"""insert_blocks, insert_picture and replace_picture in a Word or Hangul file edited in place, from the
agent's batch to the revision and its Undo: the page drawn by Chrome, the place found by the editors'
host and the file written by the worker, each the real one."""
from __future__ import annotations

import asyncio
import io
import re
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from lxml import etree
from PIL import Image

docx = pytest.importorskip("docx")
hwpx = pytest.importorskip("hwpx")

from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.native.blocks import Kit  # noqa: E402
from html_mcp_web.native.host import HostRefused, HostRunner  # noqa: E402
from html_mcp_web.native.revisions import Revisions  # noqa: E402
from html_mcp_web.native.session import Coordinator  # noqa: E402
from html_mcp_web.received import worker  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.docx_import import W  # noqa: E402
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from html_mcp_web.document.model import Cell, Table  # noqa: E402
from html_mcp_web.server import HtmlReviewServer  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import BUNDLE, NODE, needs_editors  # noqa: E402
from tests.received import hangul_sample, sample_png, tracked_hwpx, word_docx, word_sample  # noqa: E402
from tests.test_mcp_server import available_port  # noqa: E402
from tests.test_received_insert import MAIN, OTHER, figure, table, text, words, written  # noqa: E402

FORMATS = ("docx", "hwpx")
pytestmark = [needs_editors, needs_browser]


def opened(tmp_path: Path, data: bytes, fmt: str, made: bool = True) -> Coordinator:
    folder = tmp_path / import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, f"Letter.{fmt}")["folder"]
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures/a.png").write_bytes(OTHER)

    async def broadcast(message: dict) -> None:
        pass

    async def child(job: dict) -> dict:
        return await asyncio.get_running_loop().run_in_executor(None, worker.run, job)

    async def draw(ops: list[dict], then: bytes) -> bytes:
        """The server's own, which serves the page the browser reads."""
        config = load_config(tmp_path / ".html-mcp-web.yaml")
        server = HtmlReviewServer(replace(config, port=available_port()))
        app = server.create_app()
        app.on_startup.clear()
        app.on_cleanup.clear()
        async with TestClient(TestServer(app, port=server.config.port)):
            try:
                return await Kit(server, "Letter", folder, fmt, made).draw(ops, then)
            finally:
                for native in server.natives.values():
                    native.close()

    return Coordinator("Letter", folder, fmt, Revisions(tmp_path, "Letter", fmt), HostRunner(NODE, BUNDLE), child, broadcast,
                       kit=SimpleNamespace(made=made, draw=draw))


def bytes_of(coordinator: Coordinator) -> bytes:
    return coordinator.revisions.bytes(coordinator.revisions.current().number)


@pytest.mark.parametrize("fmt", FORMATS)
async def test_a_batch_puts_blocks_in_tells_their_refs_and_is_undone_to_the_byte(fmt, tmp_path):
    """Catches: places counted before the batch's other edits, refs that name other blocks than the
    reader's, a source not read back, an Undo that leaves parts of the blocks behind."""
    data = written(fmt, [text("Alpha"), text("Beta"), text("Gamma"), text("Delta")], tmp_path)
    coordinator = opened(tmp_path, data, fmt)
    before = bytes_of(coordinator)
    answer = await coordinator.agent_edit(1, [
        {"op": "insert_paragraph", "after": "b0", "text": "Alpha and a half"},
        {"op": "delete_block", "block": "b1"},
        {"op": "insert_blocks", "after": "b2", "html": "<h2>New part</h2>\n<ul><li>one</li><li>two</li></ul>\n"
                                                      "<table><tr><th>x</th></tr><tr><td>1</td></tr></table>"},
        {"op": "insert_picture", "after": "b2", "path": "figures/a.png", "width": 40, "caption": "A caption",
         "source": "figma 12:34 {x}", "alt": "a dot"},
        {"op": "insert_blocks", "after": "start", "html": "<p>Top</p>"},
    ])
    out = bytes_of(coordinator)
    expected = ["Top", "Alpha", "Alpha and a half", "Gamma", "New part", "one", "two", "x1" if fmt == "docx" else "", "",
                "A caption", "Delta"]
    assert words(out) == expected
    assert answer["changed"] == ["b0", "b2", "b4", "b5", "b6", "t7", "b8", "b9"]
    read = (await coordinator.read(None, None))["text"]
    assert re.search(r"\bb8\b.*\{picture source: figma 12:34 \\?\{x\\?\}\}", read), read
    undone = await coordinator.undo(answer["batch"])
    assert undone["revision"] == 3 and bytes_of(coordinator) == before


@pytest.mark.parametrize("fmt", FORMATS)
async def test_an_undo_after_a_later_save_takes_the_blocks_alone(fmt, tmp_path):
    data = written(fmt, [text("Alpha"), text("Beta"), text("Gamma")], tmp_path)
    coordinator = opened(tmp_path, data, fmt)
    answer = await coordinator.agent_edit(1, [{"op": "insert_blocks", "after": "b0", "html":
        "<p>New <a href='https://example.com/'>link</a></p><ul><li>dot</li></ul><table><tr><td>1</td></tr></table>"
        "<figure><img src='figures/a.png'></figure>"}])
    later = await coordinator.agent_edit(2, [{"op": "replace_text", "block": "b6", "find": "Gamma", "with": "Gamma 3"}])
    assert later["changed"] == ["b6"]
    await coordinator.undo(answer["batch"])
    assert words(bytes_of(coordinator)) == ["Alpha", "Beta", "Gamma 3"]


@pytest.mark.parametrize("fmt", FORMATS)
async def test_a_batch_put_onto_a_file_that_moved_meanwhile(fmt, tmp_path):
    """Catches: numberings, bullets, tabs or pictures of new blocks refused or lost when the owner's
    typing, saved first, made the batch go onto a later revision."""
    data = written(fmt, [text("Alpha"), text("Beta"), text("Gamma")], tmp_path)
    coordinator = opened(tmp_path, data, fmt)
    _typing(coordinator, fmt, "Gamma", "Gamma typed")
    answer = await coordinator.agent_edit(1, [{"op": "insert_blocks", "after": "b0", "html":
        "<p>New <a href='https://example.com/'>link</a></p><ul><li>dot</li></ul><ol><li>one</li></ol>"
        "<table><tr><td>1</td></tr></table><figure><img src='figures/a.png'></figure>"}])
    await coordinator.typing
    assert answer["revision"] == 3
    out = bytes_of(coordinator)
    assert words(out)[:4] == ["Alpha", "New link", "dot", "one"] and words(out)[-1] == "Gamma typed"


async def test_the_owners_save_goes_first_while_the_blocks_are_drawn(tmp_path):
    """Catches: the editor locked, and the owner's save held, while the page of the new blocks is drawn."""
    data = written("docx", [text("Alpha"), text("Beta"), text("Gamma")], tmp_path)
    coordinator = opened(tmp_path, data, "docx")
    drawing, go, draw = asyncio.Event(), asyncio.Event(), coordinator.kit.draw

    async def waits(ops: list[dict], then: bytes) -> bytes:
        drawing.set()
        await go.wait()
        return await draw(ops, then)

    coordinator.kit.draw = waits
    batch = asyncio.ensure_future(coordinator.agent_edit(1, [{"op": "insert_blocks", "after": "b0", "html": "<p>New</p>"}]))
    await asyncio.wait_for(drawing.wait(), 30)
    first = bytes_of(coordinator)
    await asyncio.wait_for(coordinator.save(_retyped(first, "docx", "Gamma", "Gamma typed"), 1, await coordinator.baseline(first)), 30)
    go.set()
    assert (await batch)["revision"] == 3
    assert words(bytes_of(coordinator)) == ["Alpha", "New", "Beta", "Gamma typed"]


def _typing(coordinator: Coordinator, fmt: str, old: str, new: str) -> None:
    """An editor open on *coordinator*'s file, whose typing (*old* now *new*) is saved when a batch asks."""
    first = bytes_of(coordinator)
    after = _retyped(first, fmt, old, new)
    coordinator.flush_seconds, coordinator.editor_open = 5, lambda: True

    async def save():
        while not coordinator._flushes:
            await asyncio.sleep(0.01)
        await coordinator.save(after, 1, await coordinator.baseline(first))
        for flushed in coordinator._flushes.values():
            flushed.set()

    coordinator.typing = asyncio.ensure_future(save())


def _retyped(data: bytes, fmt: str, old: str, new: str) -> bytes:
    source, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for info in source.infolist():
            payload = source.read(info.filename)
            archive.writestr(info, payload.replace(f">{old}<".encode(), f">{new}<".encode()) if info.filename == MAIN[fmt] else payload)
    return out.getvalue()


@pytest.mark.parametrize("fmt", FORMATS)
async def test_a_picture_replaced_twice_and_undone(fmt, tmp_path):
    data = written(fmt, [text("Alpha"), *figure(), text("Beta"), table("x")], tmp_path)
    coordinator = opened(tmp_path, data, fmt)
    before = bytes_of(coordinator)
    (tmp_path / "figures/b.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 90 30">'
                                            '<rect width="90" height="30" fill="red"/></svg>')
    answer = await coordinator.agent_edit(1, [{"op": "replace_picture", "block": "b1", "path": "figures/b.svg",
                                               "source": "drawings/b"}])
    assert answer["changed"] == ["b1"]
    assert "{picture source: drawings/b}" in (await coordinator.read(None, None))["text"]
    second = await coordinator.agent_edit(2, [{"op": "replace_picture", "block": "b1", "path": "figures/a.png"}])
    assert "{picture source: drawings/b}" in (await coordinator.read(None, None))["text"]
    await coordinator.undo(second["batch"])
    await coordinator.undo(answer["batch"])
    assert words(bytes_of(coordinator)) == words(before)
    assert _pictures(bytes_of(coordinator)) == _pictures(before)


@pytest.mark.parametrize("fmt", FORMATS)
async def test_a_new_picture_is_set_in_the_pages_own_type(fmt, tmp_path):
    """Catches: the words of a drawing that names no font, as an export of a figure for the page does, set in the
    browser's own serif in place of the page's."""
    coordinator = opened(tmp_path, written(fmt, [text("Alpha"), table("x")], tmp_path), fmt)
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" data-figma="Figma 1:2" viewBox="0 0 400 100"{}>'
           '<text x="9" y="70" font-size="60">Figure Wiq</text></svg>')
    (tmp_path / "figures/plain.svg").write_text('<?xml version="1.0"?>\n' + svg.format(' width="400" height="100"'))
    before = _pictures(bytes_of(coordinator))
    await coordinator.agent_edit(1, [{"op": "insert_picture", "after": "b0", "path": "figures/plain.svg", "width": 80}])
    drawn = svg.format(' style="width: 80mm"')
    await coordinator.agent_edit(2, [{"op": "insert_blocks", "after": "b0", "html": f"<figure>{drawn}</figure>"}])
    (image, inline) = (Image.open(io.BytesIO(one)).convert("L") for one in _pictures(bytes_of(coordinator)) - before)
    assert image.size == inline.size
    # The words end where they do in one drawn on the page, to a pixel or two.
    ends = [one.point(lambda value: value < 128 and 255).getbbox() for one in (image, inline)]
    assert max(abs(one - other) for one, other in zip(*ends)) <= 2, ends
    assert (await coordinator.read(None, None))["text"].count("{picture source: Figma 1:2}") == 2


def _pictures(data: bytes) -> set[bytes]:
    archive = zipfile.ZipFile(io.BytesIO(data))
    return {archive.read(name) for name in archive.namelist() if "media/" in name or name.startswith("BinData/")}


@pytest.mark.parametrize("fmt, data", [("docx", word_sample()), ("hwpx", hangul_sample())])
async def test_a_received_file_takes_blocks_between_its_own(fmt, data, tmp_path):
    coordinator = opened(tmp_path, data, fmt, made=False)
    had = words(bytes_of(coordinator))
    answer = await coordinator.agent_edit(1, [{"op": "insert_blocks", "after": "b1", "html": "<p>New <b>bold</b></p><p>More</p>"}])
    out = bytes_of(coordinator)
    assert words(out) == [*had[:2], "New bold", "More", *had[2:]]
    assert answer["changed"] == ["b2", "b3"]
    await coordinator.undo(answer["batch"])
    assert bytes_of(coordinator) == coordinator.revisions.bytes(1)


async def test_what_cannot_be_written_is_refused_and_writes_nothing(tmp_path):
    data = word_docx("<w:p><w:r><w:t>Alpha</w:t></w:r></w:p>")
    coordinator = opened(tmp_path, data, "docx", made=False)
    outside = tmp_path.parent / "outside.png"
    outside.write_bytes(sample_png())
    for op, said in (
            ({"op": "insert_blocks", "after": "b0", "html": "<p>x"}, "unclosed tag: p"),
            ({"op": "insert_blocks", "after": "b0", "html": "<section><p>x</p></section>"}, "could not be built.*without section"),
            ({"op": "insert_blocks", "after": "b0", "html": "<footer>x</footer>"}, "no page, header or footer"),
            ({"op": "insert_blocks", "after": "b0", "html": "<h3>x</h3>"}, "no heading of level 3"),
            ({"op": "insert_blocks", "after": "b9", "html": "<p>x</p>"}, "b9"),
            ({"op": "insert_picture", "after": "b0", "path": "../outside.png", "width": 20}, "not a file inside the project"),
            ({"op": "insert_picture", "after": "b0", "path": "figures/a.webp", "width": 20}, "svg, png, jpg or gif"),
            ({"op": "insert_picture", "after": "b0", "path": "figures/a.png"}, "width"),
            ({"op": "replace_picture", "block": "b0", "path": "figures/a.png"}, "holds no picture")):
        with pytest.raises((ReceivedFileError, HostRefused), match=said):
            await coordinator.agent_edit(1, [{"op": "replace_text", "block": "b0", "find": "Alpha", "with": "A"}, op])
    assert coordinator.revisions.current().number == 1


async def test_a_word_file_that_tracks_its_changes_takes_no_new_blocks(tmp_path):
    data = word_docx("<w:p><w:r><w:t>Alpha</w:t></w:r></w:p>")
    source, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    assert "word/settings.xml" not in source.namelist()
    main = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(out, "w") as archive:
        for info in source.infolist():
            payload = source.read(info.filename)
            if info.filename == "[Content_Types].xml":
                payload = payload.replace(b"</Types>", b'<Override PartName="/word/settings.xml" ContentType="application/vnd.'
                                          b'openxmlformats-officedocument.wordprocessingml.settings+xml"/></Types>')
            if info.filename == "word/_rels/document.xml.rels":
                payload = payload.replace(b"</Relationships>", b'<Relationship Id="rId77" Type="http://schemas.openxmlformats.org/'
                                          b'officeDocument/2006/relationships/settings" Target="settings.xml"/></Relationships>')
            archive.writestr(info, payload)
        archive.writestr("word/settings.xml", f'<w:settings xmlns:w="{main}"><w:trackRevisions/></w:settings>')
    coordinator = opened(tmp_path, out.getvalue(), "docx", made=False)
    for op in ({"op": "insert_blocks", "after": "b0", "html": "<p>x</p>"},
               {"op": "insert_picture", "after": "b0", "path": "figures/a.png", "width": 20}):
        with pytest.raises((ReceivedFileError, HostRefused), match="tracks its changes"):
            await coordinator.agent_edit(1, [op])


@pytest.mark.parametrize("fmt", FORMATS)
async def test_the_source_stays_when_the_owner_types_beside_the_picture(fmt, tmp_path):
    """Catches: a source kept where the editor's own export of the paragraph drops it."""
    data = written(fmt, [text("Alpha"), text("Beta")], tmp_path)
    coordinator = opened(tmp_path, data, fmt)
    await coordinator.agent_edit(1, [{"op": "insert_picture", "after": "b0", "path": "figures/a.png", "width": 30,
                                      "source": "figma 1:2", "alt": "a dot"}])
    n0 = (await coordinator.host.baseline(coordinator.document, fmt, tmp_path / "n0")).read_bytes()
    archive = zipfile.ZipFile(io.BytesIO(n0))
    root = etree.fromstring(archive.read(MAIN[fmt]))
    space = {"docx": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
             "hwpx": "http://www.hancom.co.kr/hwpml/2011/paragraph"}[fmt]
    run = next(root.iter(f"{{{space}}}{'drawing' if fmt == 'docx' else 'pic'}")).getparent()
    typed = etree.Element(f"{{{space}}}{'r' if fmt == 'docx' else 'run'}", dict(run.attrib))
    etree.SubElement(typed, f"{{{space}}}t").text = "typed"
    run.addnext(typed)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for info in archive.infolist():
            target.writestr(info, etree.tostring(root) if info.filename == MAIN[fmt] else archive.read(info.filename))
    await coordinator.save(out.getvalue(), 2, await coordinator.baseline(n0))
    main = zipfile.ZipFile(io.BytesIO(bytes_of(coordinator))).read(MAIN[fmt]).decode()
    assert "typed" in main and "a dot" in main
    assert "{picture source: figma 1:2}typed" in (await coordinator.read(None, None))["text"]


@pytest.mark.parametrize("fmt", FORMATS)
async def test_a_picture_in_a_cell_beside_a_merged_one_is_replaced(fmt, tmp_path):
    """Catches: a cell found by another count than the ref's, a row deleted before it still counted."""
    cells = [Cell(0, 0, [text("wide")], colspan=2), Cell(0, 2, [text("end")]),
             Cell(1, 0, [text("one")], colspan=2), Cell(1, 2, [text("above"), figure()[0]])]
    data = written(fmt, [text("Alpha"), Table([60, 60, 90], 2, cells), text("Beta")], tmp_path)
    coordinator = opened(tmp_path, data, fmt)
    lines = (await coordinator.read(None, None))["text"].splitlines()
    ref = next(line for line in lines if "{picture}" in line).split(" ")[0]
    assert ref.startswith("t1.r1.")
    await coordinator.agent_edit(1, [{"op": "delete_row", "table": "t1", "row": 0},
                                     {"op": "replace_picture", "block": ref, "path": "figures/a.png", "source": "here"}])
    lines = (await coordinator.read(None, None))["text"].splitlines()
    assert f"{ref.replace('.r1.', '.r0.')} ¶ {{picture source: here}}" in lines
    assert _pictures(bytes_of(coordinator)) == {OTHER}


def _whole(data: bytes, fmt: str) -> None:
    """Every picture shown is in the file, which opens."""
    package = Package.open(data)
    root = package.xml(MAIN[fmt])
    if fmt == "docx":
        links = package.relationships(MAIN[fmt])
        used = {value for node in root.iter(etree.Element) for name, value in node.attrib.items() if "relationships}" in name}
        assert all(links[rid][2] or links[rid][1] in package.names for rid in used)
        docx.Document(io.BytesIO(data))
    else:
        items = package.manifest()
        assert all(items[node.get("binaryItemIDRef")] in package.names for node in root.iter("{*}img"))
        assert not hwpx.validate_editor_open_safety(data).blocking_package_errors
        with hwpx.HwpxDocument.open(data) as document:
            assert not document.validate().issues


def _emf(data: bytes, fmt: str) -> bytes:
    """*data* with its png a picture of a kind a save does not add."""
    source, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for info in source.infolist():
            payload = source.read(info.filename)
            if info.filename.endswith(".png") and "Preview" not in info.filename:
                payload, info.filename = b"\1\0\0\0" + payload, info.filename[:-3] + "emf"
            elif info.filename.endswith((".xml", ".rels", ".hpf")):
                payload = re.sub(rb'((?:image\d+|BIN\d+)\.)png', rb"\1emf", payload).replace(
                    b'"image/png"', b'"image/x-emf"').replace(b'Extension="png"', b'Extension="emf"')
            archive.writestr(info, payload)
    return out.getvalue()


@pytest.mark.parametrize("kind", ["png", "emf"])
@pytest.mark.parametrize("fmt", FORMATS)
async def test_a_replaced_picture_comes_back_by_an_undo_after_a_later_edit(fmt, kind, tmp_path):
    """Catches: the old picture's part gone for good once another revision follows."""
    data = written(fmt, [text("Alpha"), *figure(), text("Beta")], tmp_path)
    data = _emf(data, fmt) if kind == "emf" else data
    coordinator = opened(tmp_path, data, fmt)
    before = _pictures(bytes_of(coordinator))
    answer = await coordinator.agent_edit(1, [{"op": "replace_picture", "block": "b1", "path": "figures/a.png"}])
    await coordinator.agent_edit(2, [{"op": "replace_text", "block": "b3", "find": "Beta", "with": "Beta 2"}])
    _whole(bytes_of(coordinator), fmt)
    await coordinator.undo(answer["batch"])
    out = bytes_of(coordinator)
    assert words(out)[-1] == "Beta 2"
    _whole(out, fmt)
    assert before <= _pictures(out)
    package = Package.open(out)
    shown = ({package.relationships(MAIN[fmt])[node.get(name)][1] for node in package.xml(MAIN[fmt]).iter("{*}blip")
              for name in node.attrib if name.endswith("}embed")} if fmt == "docx" else
             {package.manifest()[node.get("binaryItemIDRef")] for node in package.xml(MAIN[fmt]).iter("{*}img")})
    assert {package.read(name) for name in shown} == before


async def test_a_list_goes_into_a_word_file_that_has_no_numbering(tmp_path):
    data = word_docx("<w:p><w:r><w:t>Alpha</w:t></w:r></w:p><w:p><w:r><w:t>Beta</w:t></w:r></w:p>")
    assert "word/numbering.xml" not in Package.open(data).names
    coordinator = opened(tmp_path, data, "docx", made=False)
    answer = await coordinator.agent_edit(1, [{"op": "insert_blocks", "after": "b0", "html": "<ol><li>one</li><li>two</li></ol>"}])
    package = Package.open(bytes_of(coordinator))
    numbers = {node.get(f"{{{W}}}numId") for node in package.xml("word/numbering.xml").iter(f"{{{W}}}num")}
    assert {node.get(f"{{{W}}}val") for node in package.xml(MAIN["docx"]).iter(f"{{{W}}}numId")} == numbers == {"1"}
    _whole(bytes_of(coordinator), "docx")
    assert "one" in (await coordinator.read(None, None))["text"]
    await coordinator.agent_edit(2, [{"op": "replace_text", "block": "b3", "find": "Beta", "with": "Beta 2"}])
    await coordinator.undo(answer["batch"])
    assert words(bytes_of(coordinator)) == ["Alpha", "Beta 2"]
    _whole(bytes_of(coordinator), "docx")


async def test_a_received_hangul_file_without_bullets_through_a_rebase_and_a_later_undo(tmp_path):
    """Catches: a rebase that begins the file's list of bullets wrongly, or names shapes by other ids."""
    data = hangul_sample()
    assert b"<hh:bullets" not in Package.open(data).read("Contents/header.xml")
    coordinator = opened(tmp_path, data, "hwpx", made=False)
    had = words(data)
    _typing(coordinator, "hwpx", "둘째 문단: 예산 검토", "둘째 문단: 예산 확인")
    answer = await coordinator.agent_edit(1, [{"op": "insert_blocks", "after": "b0", "html":
        "<p>New <b>bold</b></p><ul><li>dot</li></ul><ol><li>one</li></ol><table><tr><td>1</td></tr></table>"
        "<figure><img src='figures/a.png'></figure>"}])
    await coordinator.typing
    assert answer["revision"] == 3
    out = bytes_of(coordinator)
    assert words(out)[:4] == [had[0], "New bold", "dot", "one"] and "둘째 문단: 예산 확인" in words(out)
    _whole(out, "hwpx")
    package = Package.open(out)
    header = package.xml("Contents/header.xml")
    shape = next(block for block in package.xml(MAIN["hwpx"]).findall("{*}p") if "dot" in "".join(block.itertext())).get("paraPrIDRef")
    heading = next(one for one in header.iter("{*}paraPr") if one.get("id") == shape).find("{*}heading")
    assert heading.get("type") == "BULLET"
    assert heading.get("idRef") in {one.get("id") for one in header.iter("{*}bullet")}
    await coordinator.undo(answer["batch"])
    assert words(bytes_of(coordinator)) == [word.replace("검토", "확인") if word.startswith("둘째") else word for word in had]
    _whole(bytes_of(coordinator), "hwpx")


async def test_blocks_in_a_hangul_file_with_tracked_changes(tmp_path):
    """Catches: a file whose editor sees it without its struck-out words refused, or its changes lost."""
    data = tracked_hwpx()
    coordinator = opened(tmp_path, data, "hwpx", made=False)
    had = words(data)
    await coordinator.agent_edit(1, [{"op": "insert_blocks", "after": "b0", "html": "<p>New</p>"}])
    out = bytes_of(coordinator)
    assert words(out) == [had[0], "New", *had[1:]]
    header = "Contents/header.xml"
    assert Package.open(out).read(header).count(b"<hh:trackChange ") == Package.open(data).read(header).count(b"<hh:trackChange ") > 0


async def test_blocks_go_deep_into_a_file_longer_than_one_read(tmp_path):
    """Catches: a block refused as not there because the host's reading stops at 200 KB."""
    data = word_docx("".join(f"<w:p><w:r><w:t>{number} {'word ' * 60}</w:t></w:r></w:p>" for number in range(900)))
    coordinator = opened(tmp_path, data, "docx", made=False)
    await coordinator.agent_edit(1, [{"op": "insert_blocks", "after": "b2", "html": "<p>Early</p>"},
                                     {"op": "insert_blocks", "after": "b890", "html": "<p>Late</p>"}])
    out = words(bytes_of(coordinator))
    assert (out[3], out[892]) == ("Early", "Late")
