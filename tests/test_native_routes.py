"""The routes of a received file edited in place, through aiohttp's test client on the review server,
whose worker runs each splice, check and projection in a process of its own; and the editors' pages
served offline under /_editors/<prefix>/."""
from __future__ import annotations

import hashlib
import time
import uuid
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

pytest.importorskip("hwpx")

from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.native import editors  # noqa: E402
from html_mcp_web.native.revisions import Revisions  # noqa: E402
from html_mcp_web.project_server import SharedProjectServer  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.record import read_record  # noqa: E402
from html_mcp_web.server import EDITORS_CSP, FILE_TYPES, HtmlReviewServer  # noqa: E402
from tests import chrome  # noqa: E402
from tests.html_chrome import launch, needs_browser  # noqa: E402
from tests.native import BUNDLE, needs_editors  # noqa: E402
from tests.test_browser import available_port  # noqa: E402
from tests.test_native_session import LETTER, edit, main_part  # noqa: E402

BASE = "/artifacts/Letter"


def save_at(base: int, stood: bytes, baseline: str) -> str:
    """The address the page posts a save to: made on revision *base*, whose bytes are *stood*."""
    return (f"{BASE}/native/save?base={base}&sha256={hashlib.sha256(stood).hexdigest()}"
            f"&baseline={baseline}&id={uuid.uuid4().hex}")


async def serve(tmp_path: Path, native: bool = True):
    config_path = tmp_path / ".html-mcp-web.yaml"
    import_file(tmp_path, config_path, LETTER, "Letter.docx", native=native)
    server = HtmlReviewServer(load_config(config_path))
    app = server.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    client = TestClient(TestServer(app))
    await client.start_server()
    return client, server


@pytest.fixture
async def served(tmp_path: Path):
    client, server = await serve(tmp_path)
    yield client, server
    for coordinator in server.natives.values():
        coordinator.close()
    await client.close()


async def test_an_unknown_baseline_is_asked_for(served, tmp_path: Path) -> None:
    """Catches: a save with an unknown baseline spliced against a guess; the file served from
    anywhere but the current revision; a state without the revision or the editors' answer."""
    client, server = served
    folder = tmp_path / "artifacts/Letter"
    reply = await client.get(f"{BASE}/native/file")
    o = await reply.read()
    assert reply.status == 200 and o == LETTER and reply.headers["X-Revision"] == "1"
    assert reply.headers["X-Sha256"] == hashlib.sha256(LETTER).hexdigest()
    n1 = edit(o, "Beta two", "Beta 2")
    baseline = hashlib.sha256(o).hexdigest()
    reply = await client.post(save_at(1, LETTER, baseline), data=n1)
    assert reply.status == 409 and (await reply.json())["need"] == "baseline"
    reply = await client.post(f"{BASE}/native/baseline", data=o)
    assert await reply.json() == {"baseline": baseline}
    reply = await client.post(save_at(1, LETTER, baseline), data=n1)
    answer = await reply.json()
    assert reply.status == 200 and answer["revision"] == 2 and answer["blocks"] == ["b1"], answer
    reply = await client.get(f"{BASE}/native/file")
    assert reply.headers["X-Revision"] == "2" and "Beta 2" in main_part(await reply.read())
    assert (folder / "received.docx").read_bytes() == LETTER

    state = await (await client.get(f"{BASE}/native/state")).json()
    assert state["revision"] == 2 and state["format"] == "docx" and set(state) >= {"editors", "reason", "disk"}
    assert (state["editors"] is None) == (state["reason"] is not None)
    native = server.project_state()["artifacts"]["Letter"]["native"]
    assert native["revision"] == 2 and native["editors"] == state["editors"]
    assert native["sha256"] == state["sha256"] == answer["sha256"] == server.natives["Letter"].revisions.current().sha256
    listed = await (await client.get(f"{BASE}/native/revisions")).json()
    assert listed["current"] == 2 and [revision["by"] for revision in listed["revisions"]] == ["owner", "import"]

    whole = save_at(1, LETTER, baseline)
    for cut in (whole.replace("base=1", "base=x"), whole.replace("base=1&", ""), whole.replace("base=1", "base=0"),
                whole.split("&id=")[0], whole[:-1], whole.replace("sha256=", "sha="), whole.replace("sha256=", "sha256=g")):
        assert (await client.post(cut, data=n1)).status == 400, cut
    reply = await client.post(save_at(9, n1, hashlib.sha256(n1).hexdigest()), data=n1)
    answer = await reply.json()
    assert reply.status == 409 and answer["replaced"] and "another file" in answer["message"], answer

    # The projection runs at once when the page asks.
    assert "Beta 2" not in (folder / "content.html").read_text("utf-8")
    assert (await client.post(f"{BASE}/native/project")).status == 200
    assert "Beta 2" in (folder / "content.html").read_text("utf-8")


async def test_a_late_clash_is_kept_and_offered(served, tmp_path: Path) -> None:
    client, server = served
    coordinator = server.natives["Letter"]
    coordinator.host = None
    o = LETTER
    baseline = (await (await client.post(f"{BASE}/native/baseline", data=o)).json())["baseline"]
    first = edit(o, "Alpha one", "Alpha first")
    assert (await client.post(save_at(1, LETTER, baseline), data=first)).status == 200
    clash = edit(o, "Alpha one", "Alpha late")
    reply = await client.post(save_at(1, LETTER, baseline), data=clash)
    answer = await reply.json()
    assert reply.status == 409 and answer["conflict"].startswith("Letter-") and answer["message"]
    kept = await client.get(f"{BASE}/native/conflicts/{answer['conflict']}")
    assert kept.status == 200 and await kept.read() == clash
    assert "attachment" in kept.headers["Content-Disposition"]
    listed = await (await client.get(f"{BASE}/native/conflicts")).json()
    assert [(copy["name"], copy["size"]) for copy in listed["copies"]] == [(answer["conflict"], len(clash))]
    assert listed["copies"][0]["at"].endswith("Z")
    for name in ("Other-20260101-000000.docx", "..%2Freceived.docx", "Letter-1.docx"):
        assert (await client.get(f"{BASE}/native/conflicts/{name}")).status == 404
        assert (await client.delete(f"{BASE}/native/conflicts/{name}")).status == 404
    assert (await client.delete(f"{BASE}/native/conflicts/{answer['conflict']}")).status == 200
    assert (await (await client.get(f"{BASE}/native/conflicts")).json())["copies"] == []
    assert (tmp_path / "artifacts/Letter/received.docx").exists()
    assert (await client.get(f"{BASE}/native/file")).headers["X-Revision"] == "2"
    # Without the editors the agent's routes answer why, and write nothing.
    reply = await client.post(f"{BASE}/native/edit", json={"revision": 2, "ops": []})
    assert reply.status == 503 and "editors" in (await reply.json())["error"]
    reply = await client.post(f"{BASE}/native/edit", json={"revision": 1, "ops": []})
    assert reply.status == 409 and (await reply.json())["stale"] == 2
    assert (await client.post(f"{BASE}/native/edit", json={"revision": 2, "ops": "x"})).status == 400
    # Review M2: at most 200 operations, by any route.
    reply = await client.post(f"{BASE}/native/edit", json={"revision": 2, "ops": [{"op": "delete_block"}] * 201})
    assert reply.status == 400 and "200" in await reply.text()
    assert (await client.post(f"{BASE}/native/restore", json={"revision": 1})).status == 200
    assert (await client.get(f"{BASE}/native/file")).headers["X-Revision"] == "3"
    reply = await client.post(f"{BASE}/native/undo", json={"batch": "none"})
    assert reply.status == 400 and "no batch" in (await reply.json())["refused"]


async def test_a_native_artifact_exports_its_working_file_and_refuses_html_writes(served, tmp_path: Path) -> None:
    """Catches (F10, F23): an export of a native artifact made from its projection; an export over
    the working or the received file; the projection edited through the source pane or a
    suggestion, which the next projection would silently undo."""
    client, server = served
    coordinator = server.natives["Letter"]
    o = LETTER
    baseline = (await (await client.post(f"{BASE}/native/baseline", data=o)).json())["baseline"]
    saved = edit(o, "Gamma three", "Gamma saved")
    assert (await client.post(save_at(1, LETTER, baseline), data=saved)).status == 200
    current = coordinator.revisions.bytes(2)
    reply = await client.get(f"{BASE}/download/docx")
    assert reply.status == 200 and await reply.read() == current
    assert (await client.get(f"{BASE}/download/hwpx")).status == 400
    reply = await client.post(f"{BASE}/export/docx", json={"out": "export/letter.docx"})
    assert reply.status == 200 and (tmp_path / "export/letter.docx").read_bytes() == current
    for out in ("artifacts/Letter/document.docx", "artifacts/Letter/received.docx", "Artifacts/Letter/Document.DOCX"):
        assert (await client.post(f"{BASE}/export/docx", json={"out": out})).status == 400, out
    assert (tmp_path / "artifacts/Letter/received.docx").read_bytes() == LETTER

    source = await (await client.get(f"{BASE}/source")).json()
    reply = await client.put(f"{BASE}/source", json={"text": "<p>x</p>", "revision": source["revision"]})
    assert reply.status == 400 and "edit_document" in await reply.text()
    reply = await client.post(f"{BASE}/comments/c1/apply-suggestion", json={"updated": "x"})
    assert reply.status == 400 and "edit_document" in await reply.text()

    # A PR 3 artifact's routes are as before: it has no native routes.
    assert (await client.get("/artifacts/nothing/native/file")).status == 404


async def test_a_native_artifact_whose_files_cannot_be_read_is_still_not_edited_as_html(tmp_path: Path) -> None:
    """Catches: a native record whose revisions cannot be read falling back to PR 3's export of its
    projection, or to an editable content file."""
    config_path = tmp_path / ".html-mcp-web.yaml"
    import_file(tmp_path, config_path, LETTER, "Letter.docx")
    # The working file gone and the revision that would bring it back changed on disk.
    Revisions(tmp_path, "Letter", "docx").path(1).write_bytes(b"changed")
    (tmp_path / "artifacts/Letter/document.docx").unlink()
    server = HtmlReviewServer(load_config(config_path))
    app = server.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        assert "Letter" not in server.natives and "Letter" in server.native_records
        assert (await client.get(f"{BASE}/download/docx")).status == 503
        source = await (await client.get(f"{BASE}/source")).json()
        reply = await client.put(f"{BASE}/source", json={"text": "<p>x</p>", "revision": source["revision"]})
        assert reply.status == 400 and "edit_document" in await reply.text()
        assert (await client.get(f"{BASE}/native/file")).status == 404
    finally:
        await client.close()


async def test_a_file_copied_over_document_becomes_a_revision(served, tmp_path: Path) -> None:
    """Catches (F22): the working file not watched (no config names a .docx), or a damaged copy
    served; the coordinator's own write taken for a copy; the watcher waiting on the coordinator's
    lock (it judges the file in a task of its own)."""
    client, server = served
    document = tmp_path / "artifacts/Letter/document.docx"
    assert "artifacts/Letter/document.docx" in server.watcher.watch_patterns
    o = LETTER
    baseline = (await (await client.post(f"{BASE}/native/baseline", data=o)).json())["baseline"]
    saved = edit(o, "Beta two", "Beta saved")
    assert (await client.post(save_at(1, LETTER, baseline), data=saved)).status == 200
    await server.on_project_change(str(document))
    await server.natives["Letter"]._disk_task
    assert server.natives["Letter"].revisions.current().number == 2

    copied = edit(saved, "Gamma three", "Gamma copied")
    document.write_bytes(copied)
    await server.on_project_change(str(document))
    await server.natives["Letter"]._disk_task
    reply = await client.get(f"{BASE}/native/file")
    assert reply.headers["X-Revision"] == "3" and await reply.read() == copied

    document.write_bytes(copied[:-40])
    await server.on_project_change(str(document))
    await server.natives["Letter"]._disk_task
    reply = await client.get(f"{BASE}/native/file")
    assert reply.headers["X-Revision"] == "3" and await reply.read() == copied
    state = await (await client.get(f"{BASE}/native/state")).json()
    assert "document.docx" in state["disk"]


async def test_a_pr3_artifact_converts_once(tmp_path: Path) -> None:
    """Catches: a convert that drops the owner's pending HTML edit, leaves the record html, makes
    no revision 1, or runs twice."""
    client, server = await serve(tmp_path, native=False)
    try:
        folder = tmp_path / "artifacts/Letter"
        assert "Letter" not in server.natives and "native" not in server.project_state()["artifacts"]["Letter"]
        assert (await client.post(f"{BASE}/native/project")).status == 404
        content = folder / "content.html"
        content.write_text(content.read_text("utf-8").replace(">Beta two<", ">Beta edited<"), "utf-8")
        from html_mcp_web.shared import accounts

        owner = accounts.is_owner
        accounts.is_owner = lambda request: False
        try:
            # One way, for good: a teammate on a shared page cannot make it.
            assert (await client.post(f"{BASE}/native/convert")).status == 403
        finally:
            accounts.is_owner = owner
        # Without the editors it would be a file nobody can edit here, for good.
        server.native_editors = lambda: {"editors": None, "reason": "the editors are not installed"}
        reply = await client.post(f"{BASE}/native/convert")
        assert reply.status == 400 and "the editors are not installed" in await reply.text()
        assert read_record(folder).mode != "native" and not (folder / "document.docx").exists()
        server.native_editors = lambda: {"editors": "0123456789ab"}
        told = []
        broadcast = server.broadcast

        async def heard(message):
            told.append(message)
            await broadcast(message)
        server.broadcast = heard
        reply = await client.post(f"{BASE}/native/convert")
        assert reply.status == 200, await reply.text()
        # Every page open on it leaves the HTML, which is made from the file from now on.
        [state] = [message for message in told if message["type"] == "state"]
        assert state["artifacts"]["Letter"]["native"]["revision"] == 1
        assert (await reply.json())["revision"] == 1
        assert "Beta edited" in main_part((folder / "document.docx").read_bytes())
        assert read_record(folder).mode == "native" and (folder / "received.docx").read_bytes() == LETTER
        revisions = Revisions(tmp_path, "Letter", "docx")
        assert [(revision.number, revision.by) for revision in revisions.list()] == [(1, "import")]
        assert revisions.bytes(1) == (folder / "document.docx").read_bytes()
        assert "Letter" in server.natives
        assert "artifacts/Letter/document.docx" in server.watcher.watch_patterns
        reply = await client.post(f"{BASE}/native/convert")
        assert reply.status == 400 and "already" in await reply.text()
        reply = await client.get(f"{BASE}/download/docx")
        assert await reply.read() == revisions.bytes(1)
    finally:
        for coordinator in server.natives.values():
            coordinator.close()
        await client.close()


async def test_a_convert_does_not_drop_an_edit_made_meanwhile(tmp_path: Path) -> None:
    """The export takes seconds on a large file. Catches: the agent's edit of the HTML in that time in
    neither the file nor the HTML made from it from then on, with no way back."""
    client, server = await serve(tmp_path, native=False)
    server.native_editors = lambda: {"editors": "0123456789ab"}
    folder = tmp_path / "artifacts/Letter"
    content = folder / "content.html"
    child = server.native_child

    async def edited_meanwhile(job):
        answer = await child(job)
        content.write_text(content.read_text("utf-8").replace(">Beta two<", ">Beta late<"), "utf-8")
        return answer
    server.native_child = edited_meanwhile
    try:
        reply = await client.post(f"{BASE}/native/convert")
        assert reply.status == 400 and "changed while" in await reply.text()
        assert read_record(folder).mode != "native" and "Beta late" in content.read_text("utf-8")
        server.native_child = child
        assert (await client.post(f"{BASE}/native/convert")).status == 200
        assert "Beta late" in main_part((folder / "document.docx").read_bytes())
    finally:
        for coordinator in server.natives.values():
            coordinator.close()
        await client.close()


@pytest.mark.parametrize("who", ["the agent", "the page"])
async def test_a_convert_does_not_drop_an_edit_made_at_its_end(tmp_path: Path, monkeypatch, who: str) -> None:
    """Review 1b, 10. Catches: an edit of the HTML made after the export was compared, while the
    file, its revision and the record are written, or a save of the page's Source on its way
    then: answered as saved, in no file, and written over by the page made from the file."""
    import asyncio
    import json

    from html_mcp_web.native import session

    client, server = await serve(tmp_path, native=False)
    server.native_editors = lambda: {"editors": "0123456789ab"}
    folder = tmp_path / "artifacts/Letter"
    content = folder / "content.html"
    before = content.read_text("utf-8")
    late = before.replace(">Beta two<", ">Beta late<")
    writes = session.convert

    def edited_at_the_end(*given):
        writes(*given)
        content.write_text(late, "utf-8")
    go = asyncio.Event()

    async def body():
        said = json.dumps({"text": late, "revision": hashlib.sha256(before.encode("utf-8")).hexdigest()}).encode("utf-8")
        yield said[:20]
        await go.wait()
        yield said[20:]
    try:
        if who == "the agent":
            monkeypatch.setattr(session, "convert", edited_at_the_end)
            reply = await client.post(f"{BASE}/native/convert")
            assert reply.status == 400 and "changed while" in await reply.text()
            assert read_record(folder).mode != "native" and content.read_text("utf-8") == late
            assert not (folder / "document.docx").exists() and "Letter" not in server.natives
            monkeypatch.setattr(session, "convert", writes)
            assert (await client.post(f"{BASE}/native/convert")).status == 200
            assert "Beta late" in main_part((folder / "document.docx").read_bytes())
            return
        saving = asyncio.ensure_future(client.put(f"{BASE}/source", data=body(), headers={"Content-Type": "application/json"}))
        await asyncio.sleep(0.3)
        assert (await client.post(f"{BASE}/native/convert")).status == 200
        go.set()
        reply = await saving
        assert reply.status == 400 and "edited in place" in await reply.text()
        assert content.read_text("utf-8") == before
    finally:
        for coordinator in server.natives.values():
            coordinator.close()
        await client.close()


async def test_a_refused_save_names_its_copy(served, tmp_path: Path) -> None:
    client, server = served
    baseline = (await (await client.post(f"{BASE}/native/baseline", data=LETTER)).json())["baseline"]
    child = server.natives["Letter"].child

    async def refusing(job):
        return {"refused": "a drawing"} if job["do"] == "splice" else await child(job)
    server.natives["Letter"].child = refusing
    n1 = edit(LETTER, "Beta two", "Beta 2")
    session = "a" * 32
    assert (await client.post(save_at(1, LETTER, baseline) + "&session=x", data=n1)).status == 400
    reply = await client.post(f"{save_at(1, LETTER, baseline)}&session={session}", data=n1)
    said = await reply.json()
    assert reply.status == 400 and said["refused"] == "a drawing"
    assert await (await client.get(f"{BASE}/native/conflicts/{said['kept']}")).read() == n1
    server.natives["Letter"].child = child
    reply = await client.post(f"{save_at(1, LETTER, baseline)}&session={session}", data=n1)
    assert reply.status == 200 and (await reply.json())["behind"] is None
    assert (await (await client.get(f"{BASE}/native/conflicts")).json())["copies"] == []


def test_the_editors_policy_names_every_directive() -> None:
    """Review I1. Catches: a directive left to fall back to a default-src that allows data: and
    blob: scripts, objects or frames on the review page's origin; base-uri or form-action unset."""
    policy = dict(part.strip().split(" ", 1) for part in EDITORS_CSP.split(";"))
    assert policy == {
        "default-src": "'self'", "script-src": "'self' 'wasm-unsafe-eval'", "style-src": "'self' 'unsafe-inline'",
        "img-src": "'self' data: blob:", "font-src": "'self' data: blob:", "connect-src": "'self' data: blob:",
        "object-src": "'none'", "frame-src": "'self'", "base-uri": "'none'", "form-action": "'self'"}


async def test_an_export_cannot_name_the_files_html_mcp_keeps(served, tmp_path: Path) -> None:
    """Review M4. Catches: an export written over the server's own folder or over another native
    artifact's working, received or record file."""
    client, server = served
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", LETTER, "Other.docx")
    await server.apply_config()
    for out in (".html-mcp-web/revisions/x.docx", ".HTML-MCP-WEB/conflicts/x.docx",
                "artifacts/Other/document.docx", "artifacts/Other/received.docx", "artifacts/Other/received.json"):
        reply = await client.post(f"{BASE}/export/docx", json={"out": out})
        assert reply.status == 400, (out, await reply.text())
    assert (tmp_path / "artifacts/Other/document.docx").read_bytes() == LETTER


@needs_editors
async def test_editors_are_served_offline_with_their_types(served, monkeypatch) -> None:
    """Catches (F16, Task 5): the editors' files served without their types, cached under a path
    that outlives a bundle, reachable outside the bundle's pages, framed by another site, or the
    studio sent to fetch a file it was not given."""
    client, server = served
    prefix = server.native_editors()["editors"]
    assert prefix == editors.manifest()["sha256"][:12]
    wasm = next((BUNDLE / "apps/hwp/studio/assets").glob("*.wasm"))
    reply = await client.get(f"/_editors/{prefix}/apps/hwp/studio/assets/{wasm.name}")
    assert reply.status == 200 and reply.headers["Content-Type"] == "application/wasm"
    assert await reply.read() == wasm.read_bytes()
    assert reply.headers["Cache-Control"] == "max-age=31536000, immutable"
    policies = {"Content-Security-Policy": EDITORS_CSP, "X-Content-Type-Options": "nosniff",
                "Cache-Control": "max-age=31536000, immutable"}
    font, script = (next((BUNDLE / "apps").rglob(f"*.{kind}")) for kind in ("ttf", "js"))
    for file, kind in ((wasm, "application/wasm"), (font, "font/ttf"), (script, FILE_TYPES.guess_type("a.js")[0])):
        packed = await client.get(f"/_editors/{prefix}/{file.relative_to(BUNDLE).as_posix()}", headers={"Accept-Encoding": "gzip"})
        assert (packed.headers["Content-Encoding"], packed.content_type) == ("gzip", kind)
        assert {name: packed.headers[name] for name in policies} == policies
        assert await packed.read() == file.read_bytes()
    # Compressed when the bundle was installed (editors.fetch), and so not again for each browser.
    monkeypatch.setattr("aiohttp.web.Response.enable_compression", lambda *_: pytest.fail("compressed anew"))
    if wasm.with_name(f"{wasm.name}.gz").is_file():
        packed = await client.get(f"/_editors/{prefix}/{wasm.relative_to(BUNDLE).as_posix()}", headers={"Accept-Encoding": "gzip"})
        assert packed.headers["Content-Encoding"] == "gzip" and await packed.read() == wasm.read_bytes()
    monkeypatch.undo()
    policy = reply.headers["Content-Security-Policy"]
    assert policy == EDITORS_CSP
    page = await client.get(f"/_editors/{prefix}/apps/hwp/")
    assert page.status == 200 and await page.read() == (BUNDLE / "apps/hwp/index.html").read_bytes()
    other = "f" * 12 if prefix != "f" * 12 else "e" * 12
    for path in (f"/_editors/{other}/apps/hwp/index.html", f"/_editors/{prefix}/apps/%2E%2E/bundle.json",
                 f"/_editors/{prefix}/apps/hwp/..%2F..%2Fbundle.json", f"/_editors/{prefix}/host/host.mjs",
                 f"/_editors/{prefix}/bundle.json", f"/_editors/{prefix}/apps/none.js",
                 f"/_editors/{prefix}/apps/hwp./index.html", f"/_editors/{prefix}/apps/hwp%20/index.html"):
        assert (await client.get(path)).status == 404, path
    reply = await client.get(f"/_editors/{prefix}/apps/hwp/studio/?url=http://elsewhere/x.hwp&renderer=canvas",
                             allow_redirects=False)
    assert reply.status == 303 and reply.headers["Location"] == f"/_editors/{prefix}/apps/hwp/studio/?renderer=canvas"


@needs_editors
async def test_the_agent_reads_and_edits_through_the_routes(served, tmp_path: Path) -> None:
    """The real host: a read, a batch, a stale batch and a refused one, through the routes."""
    client, server = served
    read = await (await client.post(f"{BASE}/native/read", json={"find": "Beta"})).json()
    assert read["revision"] == 1 and "Beta two" in read["text"] and "Alpha" not in read["text"]
    reply = await client.post(f"{BASE}/native/edit", json={
        "revision": 1, "ops": [{"op": "replace_text", "block": "b1", "find": "two", "with": "2"}]})
    answer = await reply.json()
    assert reply.status == 200 and answer["revision"] == 2 and answer["changed"] == ["b1"] and answer["batch"], answer
    assert "Beta 2" in main_part((tmp_path / "artifacts/Letter/document.docx").read_bytes())
    reply = await client.post(f"{BASE}/native/edit", json={"revision": 1, "ops": []})
    assert reply.status == 409 and (await reply.json())["stale"] == 2
    reply = await client.post(f"{BASE}/native/edit", json={
        "revision": 2, "ops": [{"op": "replace_text", "block": "b1", "find": "absent", "with": "x"}]})
    assert reply.status == 400 and (await reply.json())["refused"]
    located = await (await client.post(f"{BASE}/native/locate", json={"quote": "Gamma"})).json()
    assert located["revision"] == 2 and located["at"]["ref"] == "b2"
    reply = await client.post(f"{BASE}/native/undo", json={"batch": answer["batch"]})
    assert reply.status == 200 and (await reply.json())["revision"] == 3
    assert main_part((tmp_path / "artifacts/Letter/document.docx").read_bytes()) == main_part(LETTER)


@needs_editors
@needs_browser
def test_the_editors_pages_run_under_their_policy(tmp_path: Path) -> None:
    """Catches: a policy that blanks the editors' own pages (both carry a <style>, and the studio
    sets styles as it draws), which no request through the test client can see."""
    if chrome.KIND != "chrome":
        pytest.skip("Chrome's log names a refused style")
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    import_file(tmp_path, config_path, LETTER, "Letter.docx", port=port)
    shared = SharedProjectServer(load_config(config_path))
    shared.ensure()
    browser = launch()
    try:
        prefix = editors.manifest()["sha256"][:12]
        for app, ran in (("docx", "Word editor"), ("hwp", "WASM")):
            browser.driver.get(f"http://127.0.0.1:{port}/_editors/{prefix}/apps/{app}/")
            seen: list[str] = []
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not any(ran in line for line in seen + [browser.driver.title]):
                seen += [entry["message"] for entry in browser.driver.get_log("browser")]
                time.sleep(0.2)
            time.sleep(1)
            seen += [entry["message"] for entry in browser.driver.get_log("browser")]
            assert any(ran in line for line in seen + [browser.driver.title]), (app, seen)
            assert not [line for line in seen if "Content Security Policy" in line], (app, seen)
    finally:
        browser.quit()
        shared.stop()


async def test_editors_installed_after_server_start_are_picked_up_and_cached(tmp_path: Path, monkeypatch) -> None:
    """A server started before `html-mcp-web editors fetch` re-checks while the bundle is missing,
    serves the editors and activates the coordinator's host once installed, and caches the found
    bundle without re-checking disk."""
    import json

    cache = tmp_path / "editors"
    monkeypatch.setenv("HTML_MCP_EDITORS_DIR", str(cache))
    monkeypatch.setattr(editors, "node", lambda config_node=None: "/fake/node")

    client, server = await serve(tmp_path)
    try:
        pinned = editors.manifest()
        prefix = pinned["sha256"][:12]

        # While missing: state reports missing, routes answer 503 / 404.
        before = await (await client.get(f"{BASE}/native/state")).json()
        assert before["editors"] is None and "editors fetch" in before["reason"]
        assert (await client.post(f"{BASE}/native/read", json={})).status == 503
        assert (await client.get(f"/_editors/{prefix}/apps/hwp/index.html")).status == 404
        assert (await client.get(f"{BASE}/render/page?page=1")).status == 503

        # Install the bundle while the server is already running.
        bundle_dir = cache / pinned["sha256"][:16]
        (bundle_dir / "apps" / "hwp").mkdir(parents=True)
        (bundle_dir / "bundle.json").write_text(
            json.dumps({"lock_sha256": pinned["lock_sha256"], "rhwp_commit": pinned["rhwp_commit"]}),
            encoding="utf-8",
        )
        (bundle_dir / "apps" / "hwp" / "index.html").write_bytes(b"<!doctype html><title>hwp</title>")

        calls = 0
        real_installed = editors.installed

        def counting_installed():
            nonlocal calls
            calls += 1
            return real_installed()

        monkeypatch.setattr(editors, "installed", counting_installed)

        # Picked up immediately without restarting the server.
        after = await (await client.get(f"{BASE}/native/state")).json()
        assert after == {**after, "editors": prefix, "reason": None}
        assert calls == 1

        # Found bundle stays cached across subsequent state, asset, and host lookups.
        assert server.project_state()["artifacts"]["Letter"]["native"]["editors"] == prefix
        page = await client.get(f"/_editors/{prefix}/apps/hwp/index.html")
        assert page.status == 200 and await page.read() == b"<!doctype html><title>hwp</title>"

        host = server.natives["Letter"].host
        assert host is not None and host.script == bundle_dir / "host" / "host.mjs"
        assert calls == 1

        # Fake a host read to confirm /native/read no longer answers 503.
        async def fake_read(file, fmt, find, blocks):
            return {"text": "b0: Alpha one"}

        monkeypatch.setattr(host, "read", fake_read)
        reply = await client.post(f"{BASE}/native/read", json={})
        assert reply.status == 200 and (await reply.json())["text"] == "b0: Alpha one"
        assert calls == 1
    finally:
        for coordinator in server.natives.values():
            coordinator.close()
        await client.close()


@needs_editors
async def test_real_editors_fetched_after_start_answer_read_without_restart(tmp_path: Path, monkeypatch) -> None:
    """End-to-end with the real bundle: a server started with no bundle answers 503, then answers
    200 on /native/read and /_editors/ once the bundle is present, without restarting."""
    empty = tmp_path / "empty-editors"
    monkeypatch.setenv("HTML_MCP_EDITORS_DIR", str(empty))

    client, server = await serve(tmp_path)
    try:
        assert (await client.post(f"{BASE}/native/read", json={})).status == 503

        monkeypatch.setenv("HTML_MCP_EDITORS_DIR", str(BUNDLE.parent))
        reply = await client.post(f"{BASE}/native/read", json={"find": "Beta"})
        assert reply.status == 200
        body = await reply.json()
        assert body["revision"] == 1 and "Beta two" in body["text"]

        prefix = server.native_editors()["editors"]
        page = await client.get(f"/_editors/{prefix}/apps/hwp/")
        assert page.status == 200
    finally:
        for coordinator in server.natives.values():
            coordinator.close()
        await client.close()
