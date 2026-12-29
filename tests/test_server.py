import asyncio
import json
import os
import re
import time
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from html_mcp_web.config import ArtifactConfig, Config, artifact_address
from html_mcp_web.server import HtmlReviewServer
from html_mcp_web.shared.calls import Calls
from html_mcp_web.space import maximal_free_regions


@pytest.fixture
async def client(tmp_path: Path):
    (tmp_path / "artifact.html").write_text(
        "<!doctype html><html><head><title>Artifact</title></head><body><p>Selected sentence.</p></body></html>",
        encoding="utf-8",
    )
    config = Config(
        artifacts={"slides": ArtifactConfig(layout="slides", main="artifact.html")},
        watch=["*.html"],
        config_path=tmp_path / ".html-mcp-web.yaml",
    )
    review = HtmlReviewServer(config)
    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    test_client = TestClient(TestServer(app))
    await test_client.start_server()
    yield test_client, review
    await test_client.close()


async def test_the_page_has_the_project_logo_as_its_icon(client):
    """The page names its icon, so a browser tab shows the logo and asks for no /favicon.ico
    that is not there."""
    tc, server = client
    page = await (await tc.get("/")).text()
    assert f'<link rel="icon" type="image/png" href="static/{server.static_tag()}/favicon.png">' in page
    icon = await tc.get(f"/static/{server.static_tag()}/favicon.png")
    assert icon.status == 200 and icon.content_type == "image/png"
    assert (await icon.read()).startswith(b"\x89PNG\r\n\x1a\n")


def _symlink(link: Path, target: Path, **kwargs) -> None:
    """Make a symlink; on Windows without the privilege to, skip the test."""
    try:
        link.symlink_to(target, **kwargs)
    except OSError as error:
        if os.name == "nt":
            pytest.skip(f"symlinks need a privilege on Windows: {error}")
        raise


def text_anchor(digest: str) -> dict:
    return {
        "kind": "text",
        "quote": "Selected sentence.",
        "prefix": "",
        "suffix": "",
        "start": {"path": [1, 0, 0], "offset": 0},
        "end": {"path": [1, 0, 0], "offset": 18},
        "artifact_digest": digest,
    }


def space_snapshot() -> list[dict]:
    return [{
        "number": 1,
        "bbox": [0, 0, 1280, 720],
        "children": ["p1:0"],
        "nodes": {
            "p1:0": {
                "kind": "group",
                "element": "div.panel",
                "bbox": [100, 100, 400, 300],
                "padding": [20, 20, 20, 20],
                "children": ["p1:0.0"],
                "lines": [],
                "overflow": False,
            },
            "p1:0.0": {
                "kind": "text",
                "element": "p",
                "bbox": [120, 120, 200, 80],
                "padding": [0, 0, 0, 0],
                "children": [],
                "lines": [[120, 120, 180, 20], [120, 150, 100, 20]],
                "overflow": False,
            },
        },
    }]


def server_check(review, artifact: str = "slides", **report) -> dict:
    """A report from the server's own layout check: it carries the running check's token,
    and the fonts and images had arrived when it measured."""
    runtime = review.artifacts[artifact]
    runtime.check_token = "token-of-the-running-check"
    return {"revision": runtime.revision, "static": review.static_tag(), "check": runtime.check_token,
            "settled": True, "errors": [], "warnings": [], "space": space_snapshot(), **report}


def test_maximal_free_regions_never_returns_zero_area() -> None:
    regions = maximal_free_regions(
        [0, 0, 100, 100],
        [[0, 0, 100, 50], [0, 50, 50, 50]],
        clearance=0,
        min_width=0,
        min_height=0,
    )
    assert regions == [[50, 50, 50, 50]]


async def test_artifact_injects_project_base(client) -> None:
    test_client, _ = client
    response = await test_client.get("/artifacts/slides/artifact")
    assert response.status == 200
    text = await response.text()
    assert '<html data-html-mcp-layout="slides">' in text
    assert '<base href="../../project/">' in text
    # A hard reload does not revalidate the iframe document, so the link carries the mtime
    assert re.search(r'<link rel="stylesheet" href="../static/artifact\.css\?v=\d+">', text)
    assert '@page { size: 13.333in 7.5in; margin: 0; }' in text


async def test_review_page_loads_large_embedded_data_by_address(client) -> None:
    import base64

    test_client, review = client
    font = base64.b64encode(bytes(range(256)) * 8).decode("ascii")
    image = base64.b64encode(b"\x89PNG" + bytes(2000)).decode("ascii")
    icon = base64.b64encode(b"\x89PNG small").decode("ascii")
    (review.project_dir / "artifact.html").write_text(
        "<!doctype html><html><head><style>@font-face { font-family: Deck; "
        f"src: url(data:font/woff2;base64,{font}); }}</style></head><body>"
        f'<img src="data:image/png;base64,{image}"><img src="data:image/png;base64,{image}">'
        f'<img src="data:image/png;base64,{icon}">'
        f'<script>const kept = "data:image/png;base64,{image}";</script></body></html>',
        encoding="utf-8")

    # The pptx export and the printer read the document as written.
    written = await (await test_client.get("/artifacts/slides/artifact")).text()
    assert written.count(f"data:image/png;base64,{image}") == 3

    shared = await (await test_client.get("/artifacts/slides/artifact?v=1&shared=1")).text()
    addresses = re.findall(r"/artifacts/slides/asset/[0-9a-f]{40}", shared)
    # The repeated image is one address, the font another. A small icon and script text stay.
    assert len(addresses) == 3 and len(set(addresses)) == 2
    assert f"data:image/png;base64,{icon}" in shared
    assert f'const kept = "data:image/png;base64,{image}";' in shared
    image_address = re.search(r'<img src="\.\.(/artifacts/slides/asset/[0-9a-f]{40})"', shared).group(1)
    response = await test_client.get(image_address)
    assert response.status == 200 and response.content_type == "image/png"
    assert await response.read() == base64.b64decode(image)
    assert "immutable" in response.headers["Cache-Control"]
    assert (await test_client.get("/artifacts/slides/asset/" + "0" * 40)).status == 404


async def test_a_compressed_file_is_named_by_its_ending_whatever_the_system_says(client, monkeypatch) -> None:
    """Windows' registry often has .js as text/plain, and a browser runs no module sent as that."""
    import mimetypes

    mimetypes.init()
    monkeypatch.setitem(mimetypes.types_map, ".js", "text/plain")
    monkeypatch.setitem(mimetypes.types_map, ".css", "application/x-css")
    test_client, _review = client
    for name, kinds in (("viewer.js", ("text/javascript", "application/javascript")), ("style.css", ("text/css",))):
        reply = await test_client.get(f"/static/{name}", headers={"Accept-Encoding": "gzip"})
        assert reply.headers["Content-Encoding"] == "gzip" and reply.content_type in kinds, reply.headers


async def test_what_the_browser_has_is_not_sent_again_and_text_is_sent_compressed(client) -> None:
    """A review page on a phone's line fetched every figure and module again at each reload."""
    test_client, review = client
    (review.project_dir / "figure.png").write_bytes(b"\x89PNG" + bytes(5000))
    (review.project_dir / "artifact.html").write_text(
        "<!doctype html><html><head></head><body>" + "<p>Bread rises.</p>" * 500 + "</body></html>", encoding="utf-8")
    deck = "/artifacts/slides/artifact?v=1&shared=1"
    for address in ("/project/figure.png", deck):
        first = await test_client.get(address)
        assert first.status == 200 and first.headers["Cache-Control"] == "no-cache"
        kept = {"If-None-Match": first.headers["ETag"]}
        assert (await test_client.get(address, headers=kept)).status == 304
        # A change is sent.
        path = review.project_dir / ("figure.png" if address.endswith("png") else "artifact.html")
        path.write_bytes(path.read_bytes() + b"<!-- more -->")
        assert (await test_client.get(address, headers=kept)).status == 200

    text = await test_client.get(deck, headers={"Accept-Encoding": "gzip"})
    assert text.headers["Content-Encoding"] == "gzip" and "Bread rises." in await text.text()
    module = await test_client.get("/static/viewer.js", headers={"Accept-Encoding": "gzip"})
    assert module.headers["Content-Encoding"] == "gzip" and "createDeck" in await module.text()
    unchanged = await test_client.get("/static/viewer.js", headers={"Accept-Encoding": "gzip", "If-None-Match": module.headers["ETag"]})
    assert unchanged.status == 304 and await unchanged.read() == b""
    picture = await test_client.get("/project/figure.png", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in picture.headers

    # A module named under the tag it was changed at is kept; under any other tag, or in a folder
    # the tag does not count, it is asked about.
    tag = review.static_tag()
    async def kept_for(name: str) -> str:
        reply = await test_client.get(f"/static/{name}")
        assert reply.status == 200
        return reply.headers["Cache-Control"]
    newest = int(tag[1:])
    if time.time() - newest > 6:
        assert "immutable" in await kept_for(f"{tag}/viewer.js") and "immutable" in await kept_for(f"{tag}/page/zoom.js")
    assert await kept_for("v1/viewer.js") == await kept_for("viewer.js") == "no-cache"
    assert await kept_for(f"{tag}/katex/katex.min.js") == "no-cache"


async def test_viewer_shell_includes_pages_and_comments_tabs(client) -> None:
    test_client, _ = client
    response = await test_client.get("/")
    assert response.status == 200
    text = await response.text()
    assert 'data-tab="pages"' in text
    assert 'id="pages-list"' in text
    assert 'data-tab="comments"' in text
    assert 'id="fullscreen-btn"' in text
    assert 'id="presentation-controls"' in text
    assert 'id="artifact-status"' in text
    assert 'id="artifact-comment-btn"' in text
    assert 'data-view="source"' in text
    assert 'id="source-editor"' in text
    assert 'id="split-grip"' in text
    assert '"static/' in text and '/ace/ace.js' in text
    assert f'<meta name="html-mcp-home" content="{Path.home()}">' in text
    assert 'id="reload-btn"' not in text


def test_absolute_artifact_path_stays_absolute_outside_the_ui(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    main = home / "artifact.html"
    main.write_text("<!doctype html><p>absolute artifact</p>", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))   # the home folder on Windows
    config = Config(
        artifacts={"slides": ArtifactConfig(layout="slides", main=str(main))},
        config_path=home / ".html-mcp-web.yaml",
    )

    review = HtmlReviewServer(config)
    artifact = review.project_state()["artifacts"]["slides"]

    assert config.to_dict()["artifacts"]["slides"]["main"] == str(main)
    assert artifact["main_file"] == str(main)
    assert review.artifacts["slides"].main_file == main
    assert "absolute artifact" in review._artifact_html(review.artifacts["slides"])


async def test_source_edit_and_exact_comment_use_the_artifact_edit_file(client) -> None:
    test_client, review = client
    opened = await (await test_client.get("/artifacts/slides/source")).json()
    assert opened["path"] == "artifact.html"
    start = opened["text"].index("Selected")
    end = start + len("Selected")

    created_response = await test_client.post("/artifacts/slides/comments", json={
        "anchor": {
            "kind": "source",
            "file": "artifact.html",
            "quote": "ignored client quote",
            "line_start": 1,
            "line_end": 1,
            "column_start": start,
            "column_end": end,
        },
        "source_revision": opened["revision"],
        "text": "Comment on these characters",
    })
    assert created_response.status == 201
    created = await created_response.json()
    assert created["anchor"]["quote"] == "Selected"
    assert created["anchor"]["prefix"].endswith("<p>")

    changed = opened["text"].replace("<p>Selected", "<p>Before</p>\n<p>Selected")
    saved = await test_client.put("/artifacts/slides/source", json={
        "text": changed,
        "revision": opened["revision"],
    })
    assert saved.status == 200
    moved = await (await test_client.get(f"/artifacts/slides/comments/{created['id']}")).json()
    assert moved["anchor"]["line_start"] == 2
    assert moved["anchor"]["quote"] == "Selected"
    assert moved["anchor"]["stale"] is False and "stale" not in moved

    conflict = await test_client.put("/artifacts/slides/source", json={
        "text": "discarded",
        "revision": opened["revision"],
    })
    assert conflict.status == 409

    # Selected characters no longer found make the comment stale, which the page reads on it.
    await test_client.put("/artifacts/slides/source", json={
        "text": changed.replace("Selected", "Chosen"), "revision": (await saved.json())["revision"]})
    lost = await (await test_client.get(f"/artifacts/slides/comments/{created['id']}")).json()
    assert lost["anchor"]["stale"] is True and lost["stale"] is True


async def test_source_comment_rejects_a_stale_revision(client) -> None:
    test_client, _ = client
    response = await test_client.post("/artifacts/slides/comments", json={
        "anchor": {
            "kind": "source", "file": "artifact.html", "quote": "Selected",
            "line_start": 1, "line_end": 1, "column_start": 50, "column_end": 58,
        },
        "source_revision": "old",
        "text": "Too late",
    })
    assert response.status == 409


async def test_templated_artifact_source_opens_the_content_file(tmp_path: Path) -> None:
    content = tmp_path / "content.html"
    content.write_text(
        '<!doctype html><meta charset="utf-8"><title>Deck</title>'
        '<body data-author="A" data-meta="B"><section data-title="One">'
        '<p>Small editable source.</p></section></body>',
        encoding="utf-8",
    )
    review = HtmlReviewServer(Config(
        artifacts={"slides": ArtifactConfig(
            layout="slides", main="slides.html",
            template="neutral-slides", content="content.html",
        )},
        config_path=tmp_path / ".html-mcp-web.yaml",
    ))
    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    test_client = TestClient(TestServer(app))
    await test_client.start_server()
    try:
        state = await (await test_client.get("/state")).json()
        assert state["artifacts"]["slides"]["edit_file"] == "content.html"
        source = await (await test_client.get("/artifacts/slides/source")).json()
        assert source["path"] == "content.html"
        assert source["text"] == content.read_text(encoding="utf-8")
    finally:
        await test_client.close()


def test_report_artifact_uses_portrait_a4_print_page(tmp_path: Path) -> None:
    report = tmp_path / "report.html"
    report.write_text("<!doctype html><html><head></head><body><main class=\"pages\"><section class=\"page\"></section></main></body></html>", encoding="utf-8")
    review = HtmlReviewServer(Config(
        artifacts={"report": ArtifactConfig(layout="report", main="report.html")},
        config_path=tmp_path / ".html-mcp-web.yaml",
    ))
    artifact = review._artifact_html(review.artifacts["report"])
    assert '<html data-html-mcp-layout="report">' in artifact
    assert '@page { size: A4 portrait; margin: 0; }' in artifact


def test_document_artifact_uses_portrait_a4_print_page(tmp_path: Path) -> None:
    memo = tmp_path / "memo.html"
    memo.write_text("<!doctype html><html><head></head><body><main class=\"pages\"><section class=\"page\"></section></main></body></html>", encoding="utf-8")
    review = HtmlReviewServer(Config(
        artifacts={"memo": ArtifactConfig(layout="document", main="memo.html")},
        config_path=tmp_path / ".html-mcp-web.yaml",
    ))
    artifact = review._artifact_html(review.artifacts["memo"])
    assert '<html data-html-mcp-layout="document">' in artifact
    assert '@page { size: A4 portrait; margin: 0; }' in artifact
    from html_mcp_web.pdf_export import PRINT_PAGE_INCHES
    assert PRINT_PAGE_INCHES["document"] == PRINT_PAGE_INCHES["report"]


async def test_state_includes_layout_and_pending_check(client) -> None:
    test_client, review = client
    state = await (await test_client.get("/state")).json()
    assert state["config_path"] == str(review.config.config_path)
    assert state["artifacts"]["slides"]["layout"] == "slides"
    assert state["artifacts"]["slides"]["layout_check"] == {
        "checked_revision": None, "errors": [], "warnings": [], "room": {}}


async def test_layout_result_is_accepted_when_the_deck_measures_past_a_megabyte(client) -> None:
    """The measurement grows with the deck. At aiohttp's default ceiling of 1MB a deck of
    a couple of dozen pages stopped being checked at all, and the page said only that it
    had not been checked yet."""
    test_client, review = client
    pages = []
    for number in range(1, 61):
        nodes = {
            f"p{number}:0.{index}": {
                "kind": "text", "element": "p", "bbox": [40, 40 + index, 900, 24],
                "padding": [0, 0, 0, 0], "children": [], "overflow": False,
                "lines": [[40, 40 + index, 880, 22]],
            }
            for index in range(120)
        }
        nodes[f"p{number}:0"] = {
            "kind": "group", "element": "div.body", "bbox": [0, 0, 1280, 720],
            "padding": [0, 0, 0, 0], "children": list(nodes), "lines": [], "overflow": False,
        }
        pages.append({"number": number, "bbox": [0, 0, 1280, 720],
                      "children": [f"p{number}:0"], "nodes": nodes})
    payload = server_check(review, space=pages)
    assert len(json.dumps(payload)) > 1024 * 1024
    response = await test_client.post("/artifacts/slides/layout", json=payload)
    assert response.status == 200
    state = await response.json()
    assert state["layout_check"]["checked_revision"] == review.artifacts["slides"].revision


async def test_layout_result_tracks_current_revision(client) -> None:
    test_client, review = client
    response = await test_client.post(
        "/artifacts/slides/layout", json=server_check(review, errors=["page 1 exceeds the slides height"]))
    assert response.status == 200
    state = await response.json()
    assert state["layout_check"]["checked_revision"] == review.artifacts["slides"].revision
    assert state["layout_check"]["errors"] == ["page 1 exceeds the slides height"]
    # The error is about fit, so the page's free rectangles come with it.
    assert [region["bbox"] for region in state["layout_check"]["room"]["1"]]
    assert state["space_revision"] == review.artifacts["slides"].revision
    stale = await test_client.post(
        "/artifacts/slides/layout", json=server_check(review, revision=review.artifacts["slides"].revision - 1))
    assert stale.status == 409


async def test_space_measurement_is_revision_scoped_and_drills_into_one_block(client) -> None:
    test_client, review = client
    revision = review.artifacts["slides"].revision
    posted = await test_client.post("/artifacts/slides/layout", json=server_check(review))
    assert posted.status == 200

    page = await (await test_client.get(
        f"/artifacts/slides/space?revision={revision}&page=1&clearance=10&min_width=80&min_height=80"
    )).json()
    assert page["target"] is None
    assert page["children"] == [{
        "ref": "p1:0",
        "kind": "group",
        "element": "div.panel",
        "bbox": [100.0, 100.0, 400.0, 300.0],
    }]
    assert [0.0, 0.0, 90.0, 720.0] in page["free_regions"]
    assert [510.0, 0.0, 770.0, 720.0] in page["free_regions"]

    block = await (await test_client.get(
        f"/artifacts/slides/space?revision={revision}&page=1&clearance=0&target=p1%3A0"
    )).json()
    assert block["content_bbox"] == [120.0, 120.0, 200.0, 80.0]
    assert block["edge_space"] == {"top": 20.0, "right": 180.0, "bottom": 200.0, "left": 20.0}
    assert block["children"][0]["ref"] == "p1:0.0"

    stale = await test_client.get(
        f"/artifacts/slides/space?revision={revision + 1}&page=1&clearance=0"
    )
    assert stale.status == 409

    # Left out, the revision means the current one; the reading is the same measurement.
    bare = await (await test_client.get("/artifacts/slides/space?page=1&clearance=0&target=p1%3A0")).json()
    assert bare["revision"] == revision
    assert bare["content_bbox"] == [120.0, 120.0, 200.0, 80.0]


async def test_comment_and_agent_reply_round_trip(client) -> None:
    test_client, review = client
    socket = await test_client.ws_connect("/ws")
    state_message = await socket.receive_json()
    assert state_message["type"] == "state"
    await socket.send_json({"type": "active_artifact", "artifact": "slides"})
    await asyncio.sleep(0.01)
    assert review.has_review_ui("slides")

    response = await test_client.post(
        "/artifacts/slides/comments",
        json={"anchor": text_anchor(review.artifacts["slides"].digest()), "text": "Check this"},
    )
    assert response.status == 201
    comment = await response.json()
    event = await socket.receive_json()
    assert event["type"] == "comment_added"
    fetched = await (await test_client.get(f"/artifacts/slides/comments/{comment['id']}")).json()
    assert fetched["id"] == comment["id"]
    state = await (await test_client.get("/state")).json()
    assert state["artifacts"]["slides"]["comment_counts"] == {
        "open": 1,
        "resolved": 0,
        "archived": 0,
    }

    reply = await test_client.post(
        f"/artifacts/slides/comments/{comment['id']}/reply",
        json={"author": "agent", "text": "Checked", "edits": ["artifact.html"]},
    )
    assert reply.status == 200
    saved = await reply.json()
    assert saved["thread"][-1]["author"] == "agent"
    assert saved["thread"][-1]["edits"] == ["artifact.html"]
    await socket.close()


class StandInViewer:
    """A page's socket that the server only counts, and closes as it stops."""

    async def close(self, code: int | None = None) -> bool:
        return True


async def test_headless_check_runs_while_a_different_artifact_is_reviewed(client, monkeypatch) -> None:
    """A viewer on one tab cannot leave every other artifact unchecked forever."""
    test_client, review = client
    other_viewer = StandInViewer()
    review.websockets.add(other_viewer)
    review.websocket_artifacts[other_viewer] = "other"
    scheduled: list[str] = []

    async def checked(runtime, host):
        scheduled.append(runtime.alias)

    monkeypatch.setattr(review, "_ensure_layout_checked", checked)
    await test_client.get("/state")
    await asyncio.sleep(0)
    assert scheduled == ["slides"]


async def test_the_servers_own_check_answers_while_a_review_page_is_open(client, monkeypatch) -> None:
    """A review page does not measure for the record, so layout() runs the server's own
    check whether a page is open or not, and opens it with the token the record requires."""
    from html_mcp_web import chrome

    test_client, review = client
    idle_viewer = StandInViewer()
    review.websockets.add(idle_viewer)
    review.websocket_artifacts[idle_viewer] = "slides"
    runtime = review.artifacts["slides"]
    launched: list[tuple[str, str]] = []

    class Headless:
        pid = 0

        def poll(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

    def headless_browser(folder, *arguments):
        # Stands in for the headless page, which measures and posts at once.
        command = chrome.command(folder, *arguments)
        launched.append((command[0], command[-1]))
        runtime.layout_revision = runtime.space_revision = runtime.revision
        runtime.layout_errors = []
        return Headless()

    monkeypatch.setattr(chrome, "binary", lambda: "/opt/chrome/chrome")
    monkeypatch.setattr(chrome, "end", lambda pid, folder: None)
    monkeypatch.setattr(chrome, "start", headless_browser)
    state = await (await test_client.get("/artifacts/slides/layout")).json()
    assert [program for program, _ in launched] == ["/opt/chrome/chrome"]
    assert "?artifact=slides&check=" in launched[0][1]
    assert state["errors"] == [] and "unchecked" not in state


async def test_layout_says_at_once_when_nothing_can_check(client, monkeypatch) -> None:
    from html_mcp_web import chrome

    test_client, review = client
    monkeypatch.setattr(chrome, "binary", lambda: None)
    state = await (await test_client.get("/artifacts/slides/layout")).json()
    assert state["errors"] is None
    assert "Chrome or Edge is not installed" in state["unchecked"]
    # The review page learns it too, and says "unchecked" rather than "checking" forever.
    assert (await (await test_client.get("/state")).json())["layout_checker"] is False


async def test_only_the_servers_own_settled_check_is_recorded(client) -> None:
    """Browsers measure a few pixels apart. The same content overflowed at one pixel ratio
    and fitted at another, and whichever page reported decided what layout() said. Only
    the server's own check, which carries its token, is recorded, and only once its fonts
    and images had arrived. Review pages are told the result."""
    test_client, review = client
    socket = await test_client.ws_connect("/ws")
    assert (await socket.receive_json())["type"] == "state"

    # A review page measuring for itself carries no token.
    other_browser = server_check(review, check=None, errors=["page 1 content overflows its content area (height by 3px)"])
    refused = await test_client.post("/artifacts/slides/layout", json=other_browser)
    assert refused.status == 409
    assert "server's own check" in await refused.text()

    # The check's first measurement, taken before its fonts arrived, is not kept.
    early = await test_client.post("/artifacts/slides/layout", json=server_check(
        review, settled=False, errors=["page 1 content overflows its content area (height by 40px)"]))
    assert early.status == 200
    assert (await early.json())["layout_check"]["checked_revision"] is None

    kept = await test_client.post("/artifacts/slides/layout", json=server_check(review))
    assert (await kept.json())["layout_check"]["checked_revision"] == review.artifacts["slides"].revision
    told = await socket.receive_json()
    assert told["type"] == "layout_checked"
    assert told["artifacts"]["slides"]["layout_check"]["checked_revision"] == review.artifacts["slides"].revision
    await socket.close()


async def test_editing_a_thread_entry_rewrites_it_in_place(client) -> None:
    test_client, review = client
    response = await test_client.post(
        "/artifacts/slides/comments",
        json={"anchor": text_anchor(review.artifacts["slides"].digest()), "text": "Chek this"},
    )
    comment = await response.json()
    await test_client.post(
        f"/artifacts/slides/comments/{comment['id']}/reply",
        json={"author": "agent", "text": "Checked"},
    )

    edited = await test_client.post(
        f"/artifacts/slides/comments/{comment['id']}/edit",
        json={"index": 0, "text": "Check this"},
    )
    assert edited.status == 200
    saved = await edited.json()
    assert [entry["text"] for entry in saved["thread"]] == ["Check this", "Checked"]
    assert saved["thread"][0]["at"] == comment["thread"][0]["at"]

    foreign = await test_client.post(
        f"/artifacts/slides/comments/{comment['id']}/edit",
        json={"index": 1, "text": "not mine"},
    )
    assert foreign.status == 400
    missing = await test_client.post(
        f"/artifacts/slides/comments/{comment['id']}/edit",
        json={"index": 7, "text": "nowhere"},
    )
    assert missing.status == 400
    empty = await test_client.post(
        f"/artifacts/slides/comments/{comment['id']}/edit",
        json={"index": 0, "text": "   "},
    )
    assert empty.status == 400


async def test_an_edit_reported_on_an_untouched_anchor_is_noted(client) -> None:
    """An agent reports its edit in a reply with the files it touched. Where the quoted
    text is still in the artifact unchanged, the reply comes back with a note: normal when
    the fix landed elsewhere (a heading anchored over the body it asked about), and the
    one hint that the edit went to the wrong place when it was not. A reply that reports
    no edit claims nothing."""
    test_client, review = client
    digest = review.artifacts["slides"].digest()
    untouched = await (await test_client.post(
        "/artifacts/slides/comments",
        json={"anchor": text_anchor(digest), "text": "Reword this"},
    )).json()
    whole = await (await test_client.post(
        "/artifacts/slides/comments",
        json={"anchor": {"kind": "artifact"}, "text": "General note"},
    )).json()

    reported = await (await test_client.post("/artifacts/slides/comments/update", json={
        "comment_ids": [untouched["id"], whole["id"]],
        "message": "done",
        "edited_files": ["artifact.html"],
    })).json()
    assert untouched["id"] in reported["note"]
    assert whole["id"] not in reported["note"]

    plain = await (await test_client.post("/artifacts/slides/comments/update", json={
        "comment_ids": [untouched["id"]],
        "message": "will look",
    })).json()
    assert "note" not in plain

    # Once the quoted sentence is actually gone, the same report says nothing.
    (review.project_dir / "artifact.html").write_text(
        "<!doctype html><html><head><title>Artifact</title></head><body><p>Rewritten line.</p></body></html>",
        encoding="utf-8",
    )
    edited = await (await test_client.post(
        "/artifacts/slides/comments",
        json={"anchor": text_anchor(digest), "text": "Reword this too"},
    )).json()
    quiet = await (await test_client.post("/artifacts/slides/comments/update", json={
        "comment_ids": [edited["id"]],
        "message": "done",
        "edited_files": ["artifact.html"],
    })).json()
    assert "note" not in quiet

    # A quote that survives inside a bigger phrase is not an untouched spot. The old text
    # rewritten as a superset still contains the quote, and the report noted a sentence
    # that had just been changed; the stored context around it is what tells the two apart.
    (review.project_dir / "artifact.html").write_text(
        "<!doctype html><html><head><title>Artifact</title></head><body><p>Plain sentence here.</p></body></html>",
        encoding="utf-8",
    )
    grown_anchor = {
        "kind": "text", "quote": "sentence", "prefix": "Plain ", "suffix": " here.",
        "start": {"path": [1, 0, 0], "offset": 6}, "end": {"path": [1, 0, 0], "offset": 14},
        "artifact_digest": review.artifacts["slides"].digest(),
    }
    grown = await (await test_client.post(
        "/artifacts/slides/comments",
        json={"anchor": grown_anchor, "text": "Wrap this in a sum"},
    )).json()
    (review.project_dir / "artifact.html").write_text(
        "<!doctype html><html><head><title>Artifact</title></head><body><p>Plain longer sentence here.</p></body></html>",
        encoding="utf-8",
    )
    reworded = await (await test_client.post("/artifacts/slides/comments/update", json={
        "comment_ids": [grown["id"]],
        "message": "wrapped",
        "edited_files": ["artifact.html"],
    })).json()
    assert "note" not in reworded

async def test_a_status_change_says_nothing_and_a_reply_needs_words(client) -> None:
    """Resolving and reopening add no entry: the status is the news. A reply is only its
    text, so that one needs some."""
    test_client, review = client
    base = "/artifacts/slides/comments"
    comment = await (await test_client.post(
        base, json={"anchor": text_anchor(review.artifacts["slides"].digest()), "text": "Look again"})).json()
    for status in ("resolved", "open"):
        assert (await test_client.post(f"{base}/status", json={"ids": [comment["id"]], "status": status})).status == 200
    reopened = await (await test_client.get(f"{base}/{comment['id']}")).json()
    assert reopened["status"] == "open" and len(reopened["thread"]) == 1

    empty_reply = await test_client.post(f"{base}/{comment['id']}/reply", json={"text": "   "})
    assert empty_reply.status == 400 and await empty_reply.json() == {"error": "thread text must not be empty"}


async def test_an_archived_thread_is_listed_apart_and_only_by_the_reviewer(client) -> None:
    """The reviewer archives a thread from the page; an agent cannot. The list, its counts,
    the threads and the agent's draft all name the status archived, and none says
    anything else for it."""
    test_client, review = client
    digest = review.artifacts["slides"].digest()
    base = "/artifacts/slides/comments"
    answers: list[str] = []

    async def read(response) -> dict:
        answers.append(await response.text())
        return json.loads(answers[-1])

    comment = await read(await test_client.post(base, json={"anchor": text_anchor(digest), "text": "Keep"}))
    other = await read(await test_client.post(base, json={"anchor": text_anchor(digest), "text": "Work"}))

    refused = await test_client.post(f"{base}/update", json={"comment_ids": [comment["id"]], "status": "archived"})
    assert refused.status == 400 and "an agent does not change a thread's status" in (await refused.json())["error"]
    assert (await test_client.post(f"{base}/{comment['id']}/reference", json={})).status == 404

    assert (await test_client.post(f"{base}/status", json={"ids": [comment["id"]], "status": "archived"})).status == 200
    kept = await read(await test_client.get(f"{base}/{comment['id']}"))
    assert kept["status"] == "archived" and kept["resolved"] is None and len(kept["thread"]) == 1
    listed = await read(await test_client.get(f"{base}?status=archived"))
    assert [entry["id"] for entry in listed["comments"]] == [comment["id"]]
    listed = await read(await test_client.get(f"{base}?status=open"))
    assert [entry["id"] for entry in listed["comments"]] == [other["id"]]
    every = await read(await test_client.get(base))
    assert sorted(entry["status"] for entry in every["comments"]) == ["archived", "open"]
    old_name = await test_client.get(f"{base}?status=reference")
    assert old_name.status == 400 and await old_name.json() == {"error": "status must be open, resolved or archived"}
    state = await read(await test_client.get("/state"))
    assert state["artifacts"]["slides"]["comment_counts"] == {"open": 1, "resolved": 0, "archived": 1}

    replied = await read(await test_client.post(
        f"{base}/{comment['id']}/reply", json={"text": "Still true", "author": "agent"}))
    assert replied["status"] == "archived"
    batch = await read(await test_client.post(f"{base}/update", json={"comment_ids": [comment["id"]], "message": "Noted"}))
    assert [entry["status"] for entry in batch["updated"]] == ["archived"]
    draft = await read(await test_client.post(f"{base}/export", json={"comment_ids": [comment["id"]]}))
    answers.append(Path(draft["path"]).read_text(encoding="utf-8"))
    assert f"## {comment['id']} (archived)" in answers[-1]
    assert not [answer for answer in answers if "reference" in answer]

    assert (await test_client.post(f"{base}/status", json={"ids": [comment["id"]], "status": "open"})).status == 200
    reopened = await read(await test_client.get(f"{base}/{comment['id']}"))
    assert reopened["status"] == "open" and len(reopened["thread"]) == 3


async def test_picked_comments_change_status_in_one_call(client) -> None:
    """The review page gives the picked comments one status in one call. A status change
    adds no entry, the page hears of it in one notice, and an id not found changes nothing.
    An undo resolves a comment again at the moment it was resolved at before."""
    test_client, _ = client
    base = "/artifacts/slides/comments"
    ids = [(await (await test_client.post(base, json={"anchor": {"kind": "artifact"}, "text": text})).json())["id"]
           for text in ("a", "b", "c")]
    socket = await test_client.ws_connect("/ws")
    assert (await socket.receive_json())["type"] == "state"
    for status in ("resolved", "archived", "open"):
        response = await test_client.post(f"{base}/status", json={"ids": ids[:2], "status": status})
        assert response.status == 200 and await response.json() == {"ids": ids[:2], "status": status}
        assert await socket.receive_json() == {"type": "comments_updated", "artifact": "slides", "comment_ids": ids[:2]}
        stored = {c["id"]: c for c in (await (await test_client.get(base)).json())["comments"]}
        assert [stored[cid]["status"] for cid in ids] == [status, status, "open"]
        assert [len(stored[cid]["thread"]) for cid in ids] == [1, 1, 1]  # a status change adds no entry
    response = await test_client.post(f"{base}/status", json={"ids": [ids[0], "c-00000000"], "status": "resolved"})
    assert response.status == 404 and "c-00000000" in (await response.json())["error"]
    assert (await (await test_client.get(f"{base}/{ids[0]}")).json())["status"] == "open"
    response = await test_client.post(f"{base}/status", json={"ids": ids, "status": "reference"})
    assert response.status == 400 and await response.json() == {"error": "status must be open, resolved or archived"}
    # An undo resolves a comment again at the moment it was resolved at before.
    earlier = "2026-11-13T09:49:00+00:00"
    response = await test_client.post(f"{base}/status", json={"ids": ids[:1], "status": "resolved",
                                                               "resolved": {ids[0]: earlier}})
    assert response.status == 200 and (await (await test_client.get(f"{base}/{ids[0]}")).json())["resolved"] == earlier
    for wrong in ({ids[1]: earlier}, {ids[0]: "yesterday"}, [earlier]):
        response = await test_client.post(f"{base}/status", json={"ids": ids[:1], "status": "resolved", "resolved": wrong})
        assert response.status == 400
    response = await test_client.post(f"{base}/status", json={"ids": ids[:1], "status": "open", "resolved": {ids[0]: earlier}})
    assert response.status == 400
    await socket.close()


async def test_the_reviewer_deletes_their_own_messages(client) -> None:
    """The reviewer deletes a message they wrote, and a thread's first message goes with
    its thread. What the agent wrote stays. A thread waits for the agent while the reviewer
    has written in it after the agent's last entry."""
    test_client, _ = client
    base = "/artifacts/slides/comments"
    comment = await (await test_client.post(base, json={"anchor": {"kind": "artifact"}, "text": "Ask"})).json()
    assert comment["awaits_agent"] is True
    cid = comment["id"]
    answered = await (await test_client.post(f"{base}/{cid}/reply", json={"author": "agent", "text": "Answer"})).json()
    assert "awaits_agent" not in answered
    for text in ("More", "Never mind."):
        await test_client.post(f"{base}/{cid}/reply", json={"text": text})
    socket = await test_client.ws_connect("/ws")
    assert (await socket.receive_json())["type"] == "state"

    def delete(index: int):
        return test_client.post(f"{base}/{cid}/delete-entry", json={"index": index})

    response = await delete(3)
    assert response.status == 200
    kept = await response.json()
    assert [entry["text"] for entry in kept["thread"]] == ["Ask", "Answer", "More"] and kept["awaits_agent"] is True
    assert (await socket.receive_json()) == {"type": "comment_updated", "artifact": "slides", "comment": kept}
    response = await delete(1)
    assert response.status == 409 and await response.json() == {"error": "you can only delete your own messages"}
    assert "awaits_agent" not in await (await delete(2)).json()
    await socket.receive_json()
    assert (await delete(2)).status == 404
    assert (await test_client.post(f"{base}/{cid}/delete-entry", json={})).status == 400
    assert (await test_client.post(f"{base}/c-00000000/delete-entry", json={"index": 0})).status == 404
    response = await delete(0)
    assert response.status == 200 and await response.json() == {"deleted": cid}
    assert (await socket.receive_json()) == {"type": "comment_deleted", "artifact": "slides", "comment_id": cid}
    assert (await test_client.get(f"{base}/{cid}")).status == 404
    await socket.close()


async def test_a_suggestion_rejected_or_applied_leaves_a_record_that_asks_nothing(client) -> None:
    """The reviewer turns down the agent's suggestion: it leaves the thread, and the record
    left in its place holds the pieces it proposed. A record of a suggestion rejected or
    applied is marked, leaves the thread waiting for nothing, and is neither rewritten nor
    deleted. A card read before the thread changed, and one with nothing to reject, are
    refused. The store marks each record as one."""
    test_client, review = client
    base = "/artifacts/slides/comments"
    cid = (await (await test_client.post(base, json={"anchor": {"kind": "artifact"}, "text": "Shorter?"})).json())["id"]

    async def stamp() -> str:
        return (await (await test_client.get(f"{base}/{cid}")).json())["updated"]

    async def suggest(old: str, new: str) -> dict:
        response = await test_client.post(f"{base}/{cid}/suggest", json={
            "updated": await stamp(), "text": "Like this.", "changes": [{"old": old, "new": new}]})
        assert response.status == 200
        return await response.json()

    async def reject(updated: str, comment_id: str = cid) -> tuple[int, dict]:
        response = await test_client.post(f"{base}/{comment_id}/reject-suggestion", json={"updated": updated})
        return response.status, await response.json()

    proposed = await suggest("Selected sentence", "Chosen sentence")
    assert "awaits_agent" not in proposed
    assert (await reject(proposed["created"]))[0] == 409
    assert (await reject(proposed["updated"], "c-00000000"))[0] == 404
    response = await test_client.post(f"{base}/{cid}/reject-suggestion", json={})
    assert response.status == 400 and await response.json() == {"error": "updated stamp is required"}
    status, told = await reject(proposed["updated"])
    assert status == 200 and "suggestion" not in told and "awaits_agent" not in told
    assert told["thread"][-1] == {**told["thread"][-1], "author": "human", "rejected": True,
                                  "text": "Rejected suggestion.\n− Selected sentence\n+ Chosen sentence"}
    assert await reject(told["updated"]) == (409, {"error": "the comment carries no suggestion"})

    await suggest("Selected sentence", "Chosen sentence")
    applied = await (await test_client.post(f"{base}/{cid}/apply-suggestion", json={"updated": await stamp()})).json()
    assert applied["thread"][-1] == {**applied["thread"][-1], "author": "human", "applied": True,
                                     "text": "Applied suggestion.", "edits": ["artifact.html"]}
    assert "awaits_agent" not in applied
    assert "Chosen sentence." in (review.project_dir / "artifact.html").read_text(encoding="utf-8")

    for index in (2, 4):
        edited = await test_client.post(f"{base}/{cid}/edit", json={"index": index, "text": "Never mind."})
        assert edited.status == 400 and "records what was done" in await edited.text()
        deleted = await test_client.post(f"{base}/{cid}/delete-entry", json={"index": index})
        assert deleted.status == 409
    stored = json.loads(review.artifacts["slides"].store.path.read_text(encoding="utf-8"))
    assert [set(entry) for entry in stored["comments"][0]["thread"][2:]] == [
        {"id", "author", "at", "text", "rejected"}, {"id", "author", "at", "text"},
        {"id", "author", "at", "text", "edits", "applied"}]
    # Why, the reviewer says in a reply, which asks the agent as any reply does.
    replied = await (await test_client.post(f"{base}/{cid}/reply", json={"text": "Too curt."})).json()
    assert replied["awaits_agent"] is True


async def test_replying_never_reports_the_anchor(client) -> None:
    test_client, review = client
    comment = await (await test_client.post(
        "/artifacts/slides/comments",
        json={"anchor": text_anchor(review.artifacts["slides"].digest()), "text": "Question"},
    )).json()

    payload = await (await test_client.post("/artifacts/slides/comments/update", json={
        "comment_ids": [comment["id"]],
        "message": "Answering without touching the text",
    })).json()

    assert "warning" not in payload


def test_build_reports_what_it_wrote_and_leaves_no_staging_file(tmp_path: Path, capsys) -> None:
    """The watcher's rebuild and a by-hand one run concurrently, and a plain write let one
    build's report stat the other's just-truncated file: '0KB' over a file that was
    complete a moment later. The size reported is the size written."""
    from html_mcp_web.slides.build import build

    skin = Path(__file__).resolve().parent.parent / "templates" / "neutral-slides"
    content = tmp_path / "content.html"
    content.write_text(
        "<!doctype html><meta charset=\"utf-8\"><title>Deck</title>"
        "<body data-author=\"Author\" data-meta=\"Lab|Today\">"
        "<section data-title=\"One\"><p>Only page.</p></section></body>",
        encoding="utf-8",
    )
    out = tmp_path / "slides.html"
    build(content, out, skin)
    reported = capsys.readouterr().out
    kilobytes = int(re.search(r"(\d+)KB", reported).group(1))
    assert kilobytes == out.stat().st_size // 1024 > 0
    assert list(tmp_path.glob("*.building")) == []


def test_template_build_uses_common_build_entrypoint(tmp_path: Path) -> None:
    template = tmp_path / "template"
    template.mkdir()
    builder = template / "build.py"
    builder.write_text(
        "from pathlib import Path\nimport sys\nPath(sys.argv[2]).write_text(Path(sys.argv[1]).read_text())\n",
        encoding="utf-8",
    )
    content = tmp_path / "content.html"
    content.write_text("<p>artifact</p>", encoding="utf-8")
    (tmp_path / "artifact.html").write_text("<p>old</p>", encoding="utf-8")
    config = Config(
        artifacts={"report": ArtifactConfig(
            layout="report", main="artifact.html", template="test", content="content.html")},
        config_path=tmp_path / ".html-mcp-web.yaml",
    )
    review = HtmlReviewServer(config)
    review.artifacts["report"].template_dir = template

    review.artifacts["report"].build()

    assert review.artifacts["report"].build_error is None
    assert (tmp_path / "artifact.html").read_text(encoding="utf-8") == "<p>artifact</p>"


async def test_an_artifact_is_served_and_kept_under_its_alias(tmp_path: Path) -> None:
    """Its address carries the alias as one path segment, and its comments and exports are
    files named after it, a slash written %2F. A name that is neither its alias nor the path
    of its file is answered with the aliases."""
    alias = "Draft 2/3 (초안)"
    (tmp_path / "artifact.html").write_text(
        "<!doctype html><html><head><title>Artifact</title></head><body><p>Selected sentence.</p></body></html>",
        encoding="utf-8")
    review = HtmlReviewServer(Config(artifacts={alias: ArtifactConfig(layout="slides", main="artifact.html")},
                                     watch=["*.html"], config_path=tmp_path / ".html-mcp-web.yaml"))
    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    test_client = TestClient(TestServer(app))
    await test_client.start_server()
    try:
        base = artifact_address(alias)
        assert base == "/artifacts/Draft%202%2F3%20%28%EC%B4%88%EC%95%88%29"
        assert (await test_client.get(f"{base}/artifact")).status == 200
        added = await test_client.post(f"{base}/comments", json={"anchor": {"kind": "artifact"}, "text": "Tighten this."})
        assert added.status == 201
        assert (tmp_path / ".html-mcp-web" / "comments" / "Draft 2%2F3 (초안).json").is_file()
        assert review.default_pptx_path(review.artifacts[alias]) == tmp_path / "export" / "Draft 2%2F3 (초안).pptx"
        # The path of its file names it too.
        assert (await (await test_client.get("/artifacts/artifact.html/alias")).json()) == {"alias": alias}
        missing = await test_client.get("/artifacts/slides/comments")
        assert missing.status == 404
        assert await missing.json() == {"error": "unknown artifact: slides. The artifacts are 'Draft 2/3 (초안)'"}
    finally:
        await test_client.close()


async def test_control_data_is_not_served(client, tmp_path: Path) -> None:
    """The comments and the configuration stay with the server, however the path names them:
    macOS and Windows take a name in any case of its letters for the same file, and Windows a
    backslash for a slash."""
    test_client, _ = client
    (tmp_path / ".html-mcp-web.yaml").write_text("artifacts: {}\n", encoding="utf-8")
    hidden = next((tmp_path / ".html-mcp-web").rglob("*.json")).relative_to(tmp_path).as_posix()
    for path in (hidden, hidden.upper(), hidden.replace("/", "%5C"), ".html-mcp-web.yaml", ".HTML-MCP-WEB.YAML"):
        response = await test_client.get(f"/project/{path}")
        assert response.status == 404, path
    assert (await test_client.get("/project/artifact.html")).status == 200


async def test_config_change_adds_artifact_and_invalid_config_keeps_current_state(tmp_path: Path) -> None:
    (tmp_path / "paper").mkdir()
    for name in ("slides.html", "slides-v2.html", "paper/report.html"):
        (tmp_path / name).write_text(
            '<!doctype html><html><body><main class="pages"><section class="page"></section></main></body></html>',
            encoding="utf-8",
        )
    config_path = tmp_path / ".html-mcp-web.yaml"
    initial = {
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "port": 8765,
    }
    config_path.write_text(yaml.safe_dump(initial, sort_keys=False), encoding="utf-8")
    review = HtmlReviewServer(Config.from_dict(initial, config_path=config_path))
    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    test_client = TestClient(TestServer(app))
    await test_client.start_server()
    try:
        updated = {
            "artifacts": {
                **initial["artifacts"],
                "report": {"layout": "report", "main": "paper/report.html"},
            },
            "port": 8765,
        }
        config_path.write_text(yaml.safe_dump(updated, sort_keys=False), encoding="utf-8")
        await review.on_project_change(str(config_path))
        state = review.project_state()
        assert list(state["artifacts"]) == ["slides", "report"]
        assert state["artifacts"]["slides"]["revision"] == 1

        updated["artifacts"]["slides"]["main"] = "slides-v2.html"
        config_path.write_text(yaml.safe_dump(updated, sort_keys=False), encoding="utf-8")
        await review.on_project_change(str(config_path))
        changed = review.project_state()
        assert changed["artifacts"]["slides"]["main_file"] == "slides-v2.html"
        assert changed["artifacts"]["slides"]["revision"] == 2

        config_path.write_text("artifacts: {}\nport: 8765\n", encoding="utf-8")
        await review.on_project_change(str(config_path))
        current = await (await test_client.get("/state")).json()
        assert list(current["artifacts"]) == ["slides", "report"]

        config_path.write_text("artifacts: [\n", encoding="utf-8")
        await review.on_project_change(str(config_path))
        malformed = await (await test_client.get("/state")).json()
        assert list(malformed["artifacts"]) == ["slides", "report"]
    finally:
        await test_client.close()


async def test_artifact_content_change_does_not_invalidate_sibling(tmp_path: Path) -> None:
    (tmp_path / "paper").mkdir()
    for name in ("slides.html", "paper/report.html", "paper/content.html"):
        (tmp_path / name).write_text("<p>artifact</p>", encoding="utf-8")
    config = Config.from_dict({"artifacts": {
        "slides": {"layout": "slides", "main": "slides.html"},
        "report": {
            "layout": "report", "main": "paper/report.html",
            "template": "neutral-report", "content": "paper/content.html",
        },
    }}, config_path=tmp_path / ".html-mcp-web.yaml")
    review = HtmlReviewServer(config)
    review.artifacts["report"].build = lambda: None

    # A watcher event follows a change on disk; a file that reads as it was noted has
    # been taken already, by the state read, and is not taken twice.
    (tmp_path / "paper" / "content.html").write_text("<p>artifact, edited</p>", encoding="utf-8")
    await review.on_project_change(str(tmp_path / "paper" / "content.html"))

    assert review.artifacts["slides"].revision == 1
    assert review.artifacts["report"].revision == 2

    review.generated_paths.add((tmp_path / "paper" / "report.html").resolve())
    await review.on_project_change(str(tmp_path / "paper" / "report.html"))
    assert review.artifacts["report"].revision == 2


def test_a_templated_artifact_names_its_missing_content(tmp_path: Path) -> None:
    """Right after init the content file may not exist yet; an error that named the built
    main file sent the reader looking for a build that had nothing to build from."""
    config = Config.from_dict({"artifacts": {
        "report": {
            "layout": "report", "main": "report.html",
            "template": "neutral-report", "content": "report-content.html",
        },
    }}, config_path=tmp_path / ".html-mcp-web.yaml")
    review = HtmlReviewServer(config)
    error = review.project_state()["artifacts"]["report"]["error"]
    assert error.startswith("content file not found: ")
    assert "report-content.html" in error
    assert "builds" in error and "report.html" in error


def test_fit_errors_report_where_the_page_still_has_room():
    """The block that spills is not always the block to change: a column 10px over may sit
    beside 400px going spare, and an error that names only the spill hides that."""
    from html_mcp_web.server import room_for_errors

    def column(name: str, bbox: list[float]) -> dict:
        return {"kind": "group", "element": name, "bbox": bbox, "padding": [0, 0, 0, 0],
                "children": [], "lines": [], "overflow": False}

    pages = [{
        "number": 1,
        "bbox": [0, 0, 1200, 600],
        "children": ["p1:0", "p1:1"],
        "nodes": {
            "p1:0": column("div.left", [0, 0, 622, 600]),
            "p1:1": column("div.right", [658, 0, 542, 200]),
        },
    }]
    room = room_for_errors(["page 1 content overflows its content area (height by 10px)"], pages)
    assert list(room) == ["1"]
    first = room["1"][0]
    assert first["below"] == "p1:1"          # the short column, which is where the room is
    assert first["bbox"][0] >= 600           # to the right of the column that spilled
    assert first["bbox"][3] >= 300           # and tall enough to take what was going to be cut

    # A page nobody complained about is not measured, and neither is an error of another kind.
    assert room_for_errors(["page 1 two labels print over each other"], pages) == {}


def test_a_formula_counts_as_one_obstacle_when_room_is_measured():
    """The free-region search costs more the more boxes it is given, and a rendered formula
    is hundreds of little spans. Counting each of them put 719 boxes on one page and the
    search held the server for minutes with every other request waiting behind it."""
    from html_mcp_web.server import content_area, leaf_boxes, room_for_errors

    spans = {
        f"p1:0.1.{index}": {"kind": "text", "element": "span.mord.mathnormal",
                            "bbox": [60 + index, 200, 8, 18], "padding": [0, 0, 0, 0],
                            "children": [], "lines": [], "overflow": False}
        for index in range(300)
    }
    nodes = dict(spans)
    nodes["p1:0.1"] = {"kind": "group", "element": "span.katex", "bbox": [60, 200, 400, 24],
                       "padding": [0, 0, 0, 0], "children": list(spans), "lines": [], "overflow": False}
    nodes["p1:0.0"] = {"kind": "text", "element": "p", "bbox": [40, 60, 1200, 30],
                       "padding": [0, 0, 0, 0], "children": [], "lines": [], "overflow": False}
    nodes["p1:0"] = {"kind": "group", "element": "div.body", "bbox": [40, 40, 1200, 600],
                     "padding": [0, 0, 0, 0], "children": ["p1:0.0", "p1:0.1"],
                     "lines": [], "overflow": False}
    page = {"number": 1, "bbox": [0, 0, 1280, 720], "children": ["p1:0"], "nodes": nodes}

    scope_ref, _ = content_area(page)
    boxes = leaf_boxes(page, scope_ref)
    assert [ref for ref, _ in boxes] == ["p1:0.1", "p1:0.0"]  # the formula whole, not its spans

    room = room_for_errors(["page 1 content overflows its content area (height by 4px)"], [page])
    assert room["1"]  # and the room under them is still reported


def started_watcher(root: Path, roots: list[Path]):
    """A watcher started against a stand-in observer, with the paths it asked to watch."""
    import html_mcp_web.watcher as module
    from html_mcp_web.watcher import Watcher

    scheduled: list[tuple[str, bool]] = []

    class FakeObserver:
        def schedule(self, handler, path, recursive):
            scheduled.append((Path(path).name, recursive))

        def start(self):
            pass

    async def on_change(path):
        pass

    watcher = Watcher(root, ["*.html"], [], on_change, roots)
    original = module.Observer
    module.Observer = FakeObserver
    try:
        watcher.start(asyncio.new_event_loop())
    finally:
        module.Observer = original
    return watcher, scheduled


def test_watcher_schedules_only_the_artifact_roots(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "baselines" / "run1").mkdir(parents=True)
    (tmp_path / ".html-mcp-web").mkdir()
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    # A tree that holds no artifact, and a link that resolves outside the project, are
    # neither scheduled nor walked: the root is watched flat, the artifact directory alone
    # recursively.
    _symlink(tmp_path / "engine", outside)
    watcher, scheduled = started_watcher(tmp_path, [tmp_path / "docs"])
    assert scheduled == [(tmp_path.name, False), ("docs", True)]


def test_watcher_names_the_costly_directories_when_the_limit_is_used_up(tmp_path):
    """errno ENOSPC on an inotify watch reads as no space left on device, which sends the
    reader to look at the disk. The message says what is actually spent and by what."""
    import errno
    import html_mcp_web.watcher as module
    from html_mcp_web.watcher import Watcher

    for index in range(4):
        (tmp_path / "baselines" / f"run{index}").mkdir(parents=True)
    (tmp_path / "docs").mkdir()

    class FullObserver:
        def schedule(self, handler, path, recursive):
            if recursive:
                raise OSError(errno.ENOSPC, "No space left on device")

        def start(self):
            pass

        def stop(self):
            pass

    async def on_change(path):
        pass

    watcher = Watcher(tmp_path, ["*.html"], [], on_change, [tmp_path / "baselines", tmp_path / "docs"])
    original = module.Observer
    module.Observer = FullObserver
    try:
        with pytest.raises(RuntimeError) as failure:
            watcher.start(asyncio.new_event_loop())
    finally:
        module.Observer = original
    message = str(failure.value)
    assert "inotify watch limit is used up" in message
    assert "baselines 5" in message  # the tree that costs the most, counted
    assert "artifact directories" in message and "max_user_watches" in message
    assert watcher.observer is None  # the partly scheduled observer was dropped


def test_watcher_reports_deletions_and_both_ends_of_a_rename(tmp_path):
    """A deleted or renamed-away artifact is a change to it: unreported, the layout
    measured from the old file stayed on offer as current."""
    from watchdog.events import FileDeletedEvent, FileMovedEvent

    watcher, _ = started_watcher(tmp_path, [tmp_path])
    seen: list[str] = []
    watcher.handler._schedule = lambda path: seen.append(Path(path).name)

    watcher.handler.on_deleted(FileDeletedEvent(str(tmp_path / "slides.html")))
    assert seen == ["slides.html"]

    watcher.handler.on_moved(FileMovedEvent(str(tmp_path / "old.html"), str(tmp_path / "new.html")))
    assert seen == ["slides.html", "old.html", "new.html"]


def test_the_pdf_reader_leaves_out_the_page_analysis():
    """Catches: numpy and onnxruntime, with threads for every core, in each server that drew one page."""
    code = ("import sys; from html_mcp_web.server import pdf_reader; pdf = pdf_reader().open(); pdf.new_page().get_pixmap(); "
            "print([name for name in ('numpy', 'onnxruntime', 'pymupdf.layout', 'pymupdf4llm') if name in sys.modules])")
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert ran.stdout.strip() == "[]", ran.stdout + ran.stderr


def test_watcher_follows_an_artifact_root_created_after_it_started(tmp_path):
    """The project root is watched flat, so an artifact directory made later (by a build,
    say) gets its watch only when it appears."""
    from watchdog.events import DirCreatedEvent

    (tmp_path / "docs").mkdir()
    watcher, scheduled = started_watcher(tmp_path, [tmp_path / "docs", tmp_path / "figs"])
    assert scheduled == [(tmp_path.name, False), ("docs", True)]

    (tmp_path / "figs").mkdir()
    watcher.handler.on_created(DirCreatedEvent(str(tmp_path / "figs")))
    assert scheduled[-1] == ("figs", True)

    # A directory that holds no artifact stays out, however it arrives.
    (tmp_path / "baselines").mkdir()
    watcher.handler.on_created(DirCreatedEvent(str(tmp_path / "baselines")))
    # A directory deeper in the tree is already covered by its parent's recursive watch.
    (tmp_path / "docs" / "figures").mkdir()
    watcher.handler.on_created(DirCreatedEvent(str(tmp_path / "docs" / "figures")))
    assert scheduled[-1] == ("figs", True)


async def test_render_page_crops_to_a_target_block(client, monkeypatch) -> None:
    """A one-line fix in one block is confirmed with that block's picture, not the whole
    page's: the target ref crops the render to the block plus a small margin."""
    import io

    import pymupdf
    from PIL import Image

    test_client, review = client
    posted = await test_client.post("/artifacts/slides/layout", json=server_check(review))
    assert posted.status == 200

    # A real one-page PDF at the slide deck's print size, standing in for Chrome's.
    with pymupdf.open() as made:
        made.new_page(width=960, height=540)
        pdf = made.tobytes()

    async def printed(runtime):
        return pdf

    monkeypatch.setattr(review, "_pdf", printed)

    # p1:0 is [100, 100, 400, 300] page pixels; with the 8px margin and at 96 dpi the
    # rendered pixels come back one to one with page pixels.
    part = await test_client.get("/artifacts/slides/render/page?page=1&dpi=96&target=p1%3A0")
    assert part.status == 200
    width, height = Image.open(io.BytesIO(await part.read())).size
    assert abs(width - 416) <= 1 and abs(height - 316) <= 1

    whole = await test_client.get("/artifacts/slides/render/page?page=1&dpi=96")
    assert Image.open(io.BytesIO(await whole.read())).size[0] >= 1279

    # A box in page pixels, as an area comment holds it, crops the same way as the block.
    boxed = await test_client.get("/artifacts/slides/render/page?page=1&dpi=96&bbox=100,100,500,400")
    assert boxed.status == 200
    width, height = Image.open(io.BytesIO(await boxed.read())).size
    assert abs(width - 416) <= 1 and abs(height - 316) <= 1
    for query in ("bbox=400,100,100,300", "bbox=1,2,3", "bbox=100,100,400,300&target=p1%3A0"):
        assert (await test_client.get(f"/artifacts/slides/render/page?page=1&dpi=96&{query}")).status == 400

    # The ref names the page it lives on; asking for it on another page is a mistake,
    # an unknown ref is not found, and without a fresh measurement the place is unknown.
    assert (await test_client.get("/artifacts/slides/render/page?page=2&dpi=96&target=p1%3A0")).status == 400
    assert (await test_client.get("/artifacts/slides/render/page?page=1&dpi=96&target=p1%3A9")).status == 404
    # A measurement of an earlier revision never places the target: the server checks the
    # current one first, and when that check does not finish the target is refused.
    async def unfinished(runtime, host) -> None:
        pass

    monkeypatch.setattr(review, "_ensure_layout_checked", unfinished)
    review.artifacts["slides"].revision += 1
    stale = await test_client.get("/artifacts/slides/render/page?page=1&dpi=96&target=p1%3A0")
    assert stale.status == 409


async def test_layout_names_semicolons_in_the_floorplan(client, monkeypatch) -> None:
    """The planning record beside the edit file is prose as much as the deck is. Its
    semicolons are named with the layout answer, and code, fenced blocks, and math are
    left out. With no record there, nothing is said about one."""
    test_client, review = client

    async def unfinished(runtime, host) -> None:
        pass

    monkeypatch.setattr(review, "_ensure_layout_checked", unfinished)
    monkeypatch.setattr(review.config, "guideline", "neutral-slides")
    assert "floorplan" not in await (await test_client.get("/artifacts/slides/layout")).json()
    (review.project_dir / "slides.FLOORPLAN.md").write_text(
        "# Plan\n"
        "Page 1 shows the flow; it ends at the result.\n"
        "Inline `a; b` is code.\n"
        "Math $x; y$ and $$p; q$$ are notation.\n"
        "```\n"
        "x; y\n"
        "```\n"
        "A second line; with prose.\n", encoding="utf-8")
    answer = await (await test_client.get("/artifacts/slides/layout")).json()
    assert answer["floorplan"] == ("slides.FLOORPLAN.md uses a semicolon on lines 2, 8. "
                                   "Write separate statements instead")
    # Without the neutral guideline, whose rule this is, the record is not read.
    monkeypatch.setattr(review.config, "guideline", None)
    assert "floorplan" not in await (await test_client.get("/artifacts/slides/layout")).json()


async def test_a_render_keeps_pdf_library_messages_off_stdout(client, monkeypatch, capfd) -> None:
    """PyMuPDF writes its messages to stdout by default, and this server runs inside the MCP
    server's process, whose stdout carries JSON-RPC: a newer release's notice about the old
    `fitz` name, printed there, broke the client's reading of the stream."""
    import sys

    import pymupdf

    test_client, review = client
    with pymupdf.open() as made:
        made.new_page(width=960, height=540)
        pdf = made.tobytes()

    async def printed(runtime):
        return pdf

    monkeypatch.setattr(review, "_pdf", printed)
    pymupdf.set_messages(stream=sys.stdout)
    assert (await test_client.get("/artifacts/slides/render/page?page=1&dpi=96")).status == 200
    pymupdf.message("a library notice")
    out, err = capfd.readouterr()
    assert "a library notice" not in out and "a library notice" in err


async def test_a_saved_render_is_not_an_edit(client, monkeypatch) -> None:
    """A page rendered for the reader and saved into the project matched the watched
    "*.png", and every artifact's revision moved, which threw away its layout check. The
    server saves the render itself and knows the file as its own."""
    import pymupdf

    test_client, review = client
    with pymupdf.open() as made:
        made.new_page(width=960, height=540)
        pdf = made.tobytes()

    async def printed(runtime):
        return pdf

    monkeypatch.setattr(review, "_pdf", printed)
    runtime = review.artifacts["slides"]
    revision = runtime.revision
    saved = await (await test_client.get(
        "/artifacts/slides/render/page?page=1&dpi=96&save=html/review_png/p1.png")).json()
    out = Path(saved["path"])
    assert out == review.project_dir / "html" / "review_png" / "p1.png"
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    await review.on_project_change(str(out))
    assert runtime.revision == revision

    # A picture the server did not save, or one changed since, is still an edit.
    out.write_bytes(out.read_bytes() + b"changed")
    await review.on_project_change(str(out))
    assert runtime.revision == revision + 1

    outside = await test_client.get("/artifacts/slides/render/page?page=1&dpi=96&save=../escape.png")
    assert outside.status == 400


async def test_one_broken_artifact_does_not_take_the_server_down(tmp_path: Path) -> None:
    """A main file can be missing mid-session (the reviewer renaming it, a build not run
    yet). That is the artifact's own problem: it is reported on the artifact, and the
    server comes up serving every healthy one instead of refusing to start."""
    (tmp_path / "good.html").write_text(
        "<!doctype html><html><head><title>Good</title></head><body><p>Fine.</p></body></html>",
        encoding="utf-8",
    )
    config = Config(
        artifacts={
            "good": ArtifactConfig(layout="slides", main="good.html"),
            "gone": ArtifactConfig(layout="slides", main="renamed-away.html"),
        },
        watch=["*.html"],
        config_path=tmp_path / ".html-mcp-web.yaml",
    )
    review = HtmlReviewServer(config)
    state = review.project_state()
    assert state["artifacts"]["gone"]["error"] == (
        f"HTML artifact not found: {tmp_path / 'renamed-away.html'}")
    assert state["artifacts"]["gone"]["artifact_digest"] is None
    assert state["artifacts"]["good"]["artifact_digest"]
    assert "error" not in state["artifacts"]["good"]

    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    test_client = TestClient(TestServer(app))
    await test_client.start_server()
    try:
        assert (await test_client.get("/artifacts/good/artifact")).status == 200
        missing = await test_client.get("/artifacts/gone/artifact")
        assert missing.status == 404
        assert "renamed-away.html" in await missing.text()
        # The error reaches the agent through layout(), at once: dropped there, a missing
        # artifact looked exactly like a healthy unchecked one.
        gone = await (await test_client.get("/artifacts/gone/layout")).json()
        assert "not found" in gone["error"] and gone["errors"] is None

        # Deleting a main is a change to its artifact: without the watcher reporting it,
        # the layout measured from the deleted file stayed on offer as current.
        posted = await test_client.post("/artifacts/good/layout", json=server_check(review, "good"))
        assert posted.status == 200
        (tmp_path / "good.html").unlink()
        await review.on_project_change(str(tmp_path / "good.html"))
        gone_now = review.project_state()["artifacts"]["good"]
        assert "not found" in gone_now["error"]
        assert gone_now["layout_check"]["checked_revision"] is None
        assert gone_now["space_revision"] is None
    finally:
        await test_client.close()


async def test_the_reviewer_closes_a_batch_and_an_agent_cannot(client) -> None:
    """The agent answers and leaves the thread open so its reasoning stays readable; the
    reviewer closes what they have read, from the page. Closing is the reviewer's act: an
    agent that closed its own work hid the reasoning it is judged by, and a rule that only
    the instructions carried was read by some sessions and not others. The agent's batch
    takes no status and no other writer, and the routes that set one thread's status are
    gone."""
    test_client, review = client
    digest = review.artifacts["slides"].digest()
    base = "/artifacts/slides/comments"
    ids = []
    for number in range(2):
        made = await (await test_client.post(base, json={"anchor": text_anchor(digest), "text": f"Look at {number}"})).json()
        ids.append(made["id"])

    for body in ({"comment_ids": ids, "status": "resolved"}, {"comment_ids": ids, "status": "open"},
                 {"comment_ids": ids, "message": "read, all fine", "author": "human"}):
        refused = await test_client.post(f"{base}/update", json=body)
        assert refused.status == 400 and "error" in await refused.json()
    for action in ("resolve", "reopen", "reference"):
        assert (await test_client.post(f"{base}/{ids[0]}/{action}", json={"summary": "", "text": ""})).status == 404
    assert [(await (await test_client.get(f"{base}/{cid}")).json())["status"] for cid in ids] == ["open", "open"]

    closed = await test_client.post(f"{base}/status", json={"ids": ids, "status": "resolved"})
    assert closed.status == 200
    threads = [await (await test_client.get(f"{base}/{cid}")).json() for cid in ids]
    assert [thread["status"] for thread in threads] == ["resolved", "resolved"]
    assert [len(thread["thread"]) for thread in threads] == [1, 1]


async def test_call_button_wakes_a_parked_waiter_and_keeps_an_early_press(client) -> None:
    """The reviewer's press is an interrupt, not a message the agent must be listening for.
    The server keeps the press count and the consumption watermark, so a press made while
    nobody waits answers the next wait at once (the first design froze the watermark into
    each waiter's script, and a press made before the arming was frozen out with it). The
    watermark moves only on the waiter's ack: consuming on the way out lost the wake-up
    whenever the response died on the wire, so until the ack lands the press is offered
    again, and only after it does a restarted waiter park."""
    test_client, review = client
    wait = f"/wait-review?listener=one&pid={os.getpid()}"

    # Presses with nobody parked are kept, and coalesce into the next wait.
    reply = await (await test_client.post("/review-request")).json()
    assert reply == {"calls": 1, "delivered": False}
    reply = await (await test_client.post("/review-request")).json()
    assert reply == {"calls": 2, "delivered": False}
    early = await test_client.get(wait)
    assert early.status == 200
    assert early.headers["X-Press"] == "2"
    line = await early.text()
    assert line.startswith("[review] reviewer called (press #2)")
    assert "read_comments(new=True)" in line
    # The line counts threads with words for the agent it has not answered: a count of open
    # threads sent an agent to read one it had already answered.
    assert "no new comments" in line
    asked = await (await test_client.post(
        "/artifacts/slides/comments",
        json={"anchor": {"kind": "artifact"}, "text": "Is this right?"},
    )).json()
    assert "new comments: 1 on 'slides'" in review._review_line()
    await test_client.post("/artifacts/slides/comments/update", json={
        "comment_ids": [asked["id"]], "message": "Yes, checked.",
    })
    assert "no new comments" in review._review_line()

    # Not acked yet (the line may never have reached the harness), so it is offered again.
    again = await test_client.get(wait)
    assert again.status == 200
    assert again.headers["X-Press"] == "2"

    # Acked means consumed: the same waiter restarted parks rather than replaying, so
    # running the script in a loop is safe.
    acked = await (await test_client.post("/wait-review/ack?upto=2")).json()
    assert acked == {"calls": 2, "consumed": 2}
    review.review.POLL_TIMEOUT = 0.05
    assert (await test_client.get(wait)).status == 204
    review.review.POLL_TIMEOUT = Calls.POLL_TIMEOUT

    # A parked waiter is released by the press.
    parked = asyncio.ensure_future(test_client.get(wait))
    for _ in range(50):
        if review.review.waiters == 1:
            break
        await asyncio.sleep(0.02)
    assert review.review.waiters == 1
    reply = await (await test_client.post("/review-request")).json()
    assert reply == {"calls": 3, "delivered": True}
    released = await parked
    assert released.status == 200
    assert (await released.text()).startswith("[review] reviewer called (press #3)")
    assert review.review.waiters == 0

    # An ack from a script that outlived a server restart clamps to what exists and a
    # stale repeat never moves the watermark back.
    over = await (await test_client.post("/wait-review/ack?upto=9")).json()
    assert over == {"calls": 3, "consumed": 3}
    stale = await (await test_client.post("/wait-review/ack?upto=1")).json()
    assert stale == {"calls": 3, "consumed": 3}
    review.review.POLL_TIMEOUT = 0.05
    assert (await test_client.get(wait)).status == 204


async def test_presses_survive_a_server_restart(client, tmp_path: Path) -> None:
    """The reviewer pressed, the listener restarted, and a stateless waiter that reattached
    quickly parked against fresh zeroes forever: the counters persist, so the press is
    still on offer to the next server."""
    test_client, review = client
    await test_client.post("/review-request")
    reborn = HtmlReviewServer(review.config)
    assert (reborn.review.calls, reborn.review.consumed) == (1, 0)
    reborn.review.POLL_TIMEOUT = 0.05
    app = reborn.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    second_client = TestClient(TestServer(app))
    await second_client.start_server()
    try:
        offered = await second_client.get(f"/wait-review?listener=one&pid={os.getpid()}")
        assert offered.status == 200
        assert offered.headers["X-Press"] == "1"
        await second_client.post("/wait-review/ack?upto=1")
        third = HtmlReviewServer(review.config)
        assert (third.review.calls, third.review.consumed) == (1, 1)
    finally:
        await second_client.close()


async def test_presses_go_to_one_listener(client) -> None:
    """Two sessions answering one press would edit the same threads, so a press goes to
    one waiter: the one asked to listen last, or else the one that listened first. A
    waiter whose place is taken hears so once, with no press to ack."""
    test_client, review = client
    pid = os.getpid()

    # A waiter with no listener named before it is the one.
    parked = asyncio.ensure_future(test_client.get(f"/wait-review?listener=one&pid={pid}"))
    for _ in range(50):
        if review.review.waiters == 1:
            break
        await asyncio.sleep(0.02)
    assert review.review.listener == "one"
    # A session starting up leaves the presses to a waiter that runs.
    refused = await test_client.post("/wait-review/listen?listener=two&if_free=1")
    assert await refused.json() == {"listening": False}
    # A session asked to listen takes them, and the parked waiter hears it at once.
    taken = await test_client.post("/wait-review/listen?listener=two")
    assert await taken.json() == {"listening": True}
    moved = await parked
    assert moved.headers["X-Moved"] == "1" and "X-Press" not in moved.headers
    assert (await moved.text()).startswith("[moved] another session took over listening")

    await test_client.post("/review-request")
    offered = await test_client.get(f"/wait-review?listener=two&pid={pid}")
    assert offered.headers["X-Press"] == "1"
    assert (await test_client.get(f"/wait-review?listener=one&pid={pid}")).headers["X-Moved"] == "1"
    await test_client.post("/wait-review/ack?upto=1")

    # A listener whose waiter has ended leaves the presses to the next session that starts.
    ended = await asyncio.create_subprocess_exec("true")
    await ended.wait()
    review.review.POLL_TIMEOUT = 0.05
    assert (await test_client.get(f"/wait-review?listener=two&pid={ended.pid}")).status == 204
    started = await test_client.post("/wait-review/listen?listener=three&if_free=1")
    assert await started.json() == {"listening": True}
    # One that was just named has a while to start its waiter before it counts as ended.
    early = await test_client.post("/wait-review/listen?listener=four&if_free=1")
    assert await early.json() == {"listening": False}
    review.review.LISTENER_START = 0
    late = await test_client.post("/wait-review/listen?listener=four&if_free=1")
    assert await late.json() == {"listening": True}


async def test_a_waiter_its_own_session_replaced_hears_that_this_session_listens_on(client, monkeypatch) -> None:
    """html-mcp started again in a session listens with a new waiter. The waiter the session
    ran before hears that its own session took the presses, and one in another session
    hears that another did."""
    from html_mcp_web.shared import plugin_monitor

    test_client, review = client
    pid = os.getpid()
    monkeypatch.setattr(plugin_monitor, "session_of", lambda waiter: {pid: 111}.get(waiter))
    await test_client.post("/wait-review/listen?listener=one&session=111")
    parked = asyncio.ensure_future(test_client.get(f"/wait-review?listener=one&pid={pid}"))
    for _ in range(50):
        if review.review.waiters == 1:
            break
        await asyncio.sleep(0.02)
    await test_client.post("/wait-review/listen?listener=two&session=111")
    moved = await parked
    assert moved.headers["X-Moved"] == "1"
    assert await moved.text() == "[moved] this session listens for Call agent with a newer waiter, so this one ends"
    await test_client.post("/wait-review/listen?listener=three&session=222")
    taken = await test_client.get(f"/wait-review?listener=two&pid={pid}")
    assert (await taken.text()).startswith("[moved] another session took over listening")


async def test_an_agent_the_configuration_names_waits_in_a_lane_of_its_own(client) -> None:
    """A press for an agent named under agents goes to that agent's waiter with the model and
    effort picked from those listed, and a press for the listening session never reaches it,
    nor it that session's. The page's state names each lane."""
    test_client, review = client
    review.review.POLL_TIMEOUT = 0.05
    assert (await test_client.get("/wait-review?agent=second&listener=-&pid=1")).status == 404
    assert (await test_client.post("/review-request", json={"agent": "second"})).status == 404
    review.config.agents = {"second": {"clients": ["second"], "models": ["small", "large"], "efforts": ["low", "high"]},
                            "third": {"clients": ["third"], "models": [], "efforts": []}}
    assert (await test_client.get("/wait-review?agent=second&listener=-&pid=1")).status == 204
    press = await test_client.post("/review-request", json={"agent": "second", "model": "large", "effort": "high"})
    assert press.status == 200 and (await press.json())["calls"] == 1
    assert review.review.calls == 0
    told = await test_client.get("/wait-review?agent=second&listener=-&pid=1")
    assert told.headers["X-Press"] == "1"
    assert (await told.text()).endswith("[model=large effort=high]")
    # Offered again until acknowledged, then not.
    assert (await test_client.get("/wait-review?agent=second&listener=-&pid=1")).status == 200
    await test_client.post("/wait-review/ack?upto=1&agent=second")
    assert (await test_client.get("/wait-review?agent=second&listener=-&pid=1")).status == 204
    # The listening session's press stays in its own lane, and so does another agent's.
    await test_client.post("/review-request")
    await test_client.post("/review-request", json={"agent": "third"})
    assert (review.review.calls, review.review.lanes["second"].calls, review.review.lanes["third"].calls) == (1, 1, 1)
    assert (await test_client.get("/wait-review?agent=second&listener=-&pid=1")).status == 204
    # An agent that lists no model or effort is told none.
    assert (await (await test_client.get("/wait-review?agent=third&listener=-&pid=1")).text()).endswith("read_comments(new=True)")
    # A model the configuration does not list is refused, and one left out is the first listed.
    refused = await test_client.post("/review-request", json={"agent": "second", "model": "rm -rf", "effort": "high"})
    assert refused.status == 400 and review.review.lanes["second"].calls == 1
    await test_client.post("/review-request", json={"agent": "second"})
    assert review.review.lanes["second"].choice == {"model": "small", "effort": "low"}
    # The page is told of every lane, with whether a press waits for its waiter and what a press
    # for it picks from.
    assert review.project_state()["review"]["lanes"]["second"] == {
        "waiters": 0, "queued": True, "calls": 2, "models": ["small", "large"], "efforts": ["low", "high"]}
    # Kept across a restart, as the listening session's are.
    lane = HtmlReviewServer(review.config).review.lane("second")
    assert (lane.calls, lane.consumed, lane.choice) == (2, 1, {"model": "small", "effort": "low"})


async def test_the_shell_names_its_assets_under_a_tag_that_moves(client) -> None:
    """A reader on Safari reloaded the page for a day and kept the sidebar they had. The
    shell is never stored, and it names every asset under a tag taken from the newest of
    them, so a file that changed is a URL the browser has never seen. The tag sits in the
    path, since a module's relative imports drop a query and would stay on the old copy."""
    test_client, review = client
    response = await test_client.get("/")
    text = await response.text()
    assert response.headers["Cache-Control"] == "no-store"
    newest = max(int(path.stat().st_mtime) for folder in (review.static_dir, review.static_dir / "shared",
                                                          review.static_dir / "page")
                 for path in folder.iterdir() if path.is_file())
    assert f'src="static/v{newest}/viewer.js"' in text
    assert f'href="static/v{newest}/style.css"' in text
    # The files the review pages share are named under the same tag.
    assert f'href="static/v{newest}/shared/look.css"' in text and f'src="static/v{newest}/shared/look-early.js"' in text
    assert f'href="static/v{newest}/shared/comment-panel.css"' in text
    assert '"static/viewer.js"' not in text and '"static/style.css"' not in text
    # The tag names a moment, not a directory: under it the files themselves are served.
    tagged = await test_client.get(f"/static/v{newest}/shared/comment-panel.js")
    assert tagged.status == 200
    assert await tagged.text() == (review.static_dir / "shared" / "comment-panel.js").read_text(encoding="utf-8")
    assert (await test_client.get(f"/static/v{newest}/nothing.js")).status == 404


async def test_a_change_the_watcher_missed_is_still_found(client) -> None:
    """The watcher is how a change is normally noticed, and its thread can stop delivering
    without saying so. Everything downstream then describes the file as it was, and the
    layout check reports a clean pass on content the server has never read. Reading the
    state asks the files themselves, so a stopped watcher makes an update late rather than
    invisible."""
    test_client, review = client
    runtime = review.artifacts["slides"]
    before = (await (await test_client.get("/state")).json())["artifacts"]["slides"]
    assert before["revision"] == runtime.revision

    # A layout result arrives for that revision: without the check below, this is what an
    # agent would go on reading after the artifact had changed underneath it.
    runtime.layout_revision = runtime.revision
    runtime.layout_errors = []
    state = (await (await test_client.get("/state")).json())["artifacts"]["slides"]
    assert state["layout_check"]["checked_revision"] == before["revision"]
    assert state["layout_check"]["errors"] == []

    # The file is rewritten with nothing to deliver the news.
    runtime.main_file.write_text(
        "<!doctype html><html><head><title>Artifact</title></head>"
        "<body><p>A different sentence.</p></body></html>", encoding="utf-8")
    after = (await (await test_client.get("/state")).json())["artifacts"]["slides"]
    assert after["revision"] == before["revision"] + 1, after
    # The old result does not carry over to the new revision, so nothing reads as checked.
    assert after["layout_check"]["checked_revision"] != after["revision"]
    assert after["artifact_digest"] != before["artifact_digest"]

    # Reading again with the file untouched changes nothing: the state settles.
    settled = (await (await test_client.get("/state")).json())["artifacts"]["slides"]
    assert settled["revision"] == after["revision"]


async def test_a_layout_result_from_other_code_than_the_server_serves_is_refused(client) -> None:
    """A review page left open across a restart keeps the modules it loaded and goes on
    checking with them, and the server runs no check of its own while a page is
    connected. Its results were recorded against new revisions, made with rules from
    before the restart. A result names the code that made it, and only the served code
    counts; the page itself reloads on the first state it sees from other code."""
    test_client, review = client
    served = (await (await test_client.get("/state")).json())["static"]
    assert served == review.static_tag()
    # The page is stamped with the tag it was built with, which is what it compares.
    page = await (await test_client.get("/")).text()
    assert f'<meta name="html-mcp-static" content="{served}">' in page

    from_before = await test_client.post("/artifacts/slides/layout", json=server_check(review, static="v1"))
    assert from_before.status == 409
    assert "Reload the review page" in await from_before.text()
    state = (await (await test_client.get("/state")).json())["artifacts"]["slides"]
    assert state["layout_check"]["checked_revision"] != state["revision"]

    # Without saying what code made it, a result is not read at all.
    unsigned = await test_client.post("/artifacts/slides/layout", json={
        "revision": review.artifacts["slides"].revision, "errors": [], "space": space_snapshot(),
    })
    assert unsigned.status == 400


async def test_an_agent_rewrites_its_own_entries_through_the_batch_update(client) -> None:
    test_client, review = client
    digest = review.artifacts["slides"].digest()
    comment = await (await test_client.post(
        "/artifacts/slides/comments", json={"anchor": text_anchor(digest), "text": "Check"})).json()
    replied = await (await test_client.post("/artifacts/slides/comments/update", json={
        "comment_ids": [comment["id"]], "message": "first answer"})).json()
    stored = await (await test_client.get(f"/artifacts/slides/comments/{comment['id']}")).json()
    human, agent = stored["thread"]
    assert human["id"].startswith("e-") and agent["author"] == "agent"
    stamp = stored["updated"]
    assert stamp == replied["updated"][0]["updated"]
    other = await (await test_client.post(
        "/artifacts/slides/comments", json={"anchor": text_anchor(digest), "text": "Other"})).json()

    refused = await test_client.post("/artifacts/slides/comments/update", json={
        "entry_edits": [{"comment": comment["id"], "entry": human["id"], "updated": stamp, "text": "x"}]})
    assert refused.status == 400, await refused.text()
    assert "written by human" in await refused.text()
    refused = await test_client.post("/artifacts/slides/comments/update", json={
        "entry_edits": [{"comment": comment["id"], "entry": agent["id"], "updated": "stale", "text": "x"}]})
    assert refused.status == 400 and "stale" in await refused.text()
    refused = await test_client.post("/artifacts/slides/comments/update", json={
        "entry_edits": [{"comment": other["id"], "entry": agent["id"], "updated": other["updated"], "text": "x"}]})
    assert refused.status == 404          # right entry, wrong thread
    refused = await test_client.post("/artifacts/slides/comments/update", json={
        "entry_edits": [{"comment": comment["id"], "entry": agent["id"], "updated": stamp, "text": "x"}],
        "author": "human"})
    assert refused.status == 400

    rewritten = await (await test_client.post("/artifacts/slides/comments/update", json={
        "entry_edits": [{"comment": comment["id"], "entry": agent["id"], "updated": stamp, "text": "better answer"}]})).json()
    assert [entry["id"] for entry in rewritten["updated"]] == [comment["id"]]
    stored = await (await test_client.get(f"/artifacts/slides/comments/{comment['id']}")).json()
    assert stored["thread"][1]["text"] == "better answer" and stored["thread"][1]["at"] == agent["at"]
    assert "updated_at" in stored["thread"][1] and stored["updated"] != replied["updated"][0]["updated"]


async def test_a_result_from_older_checker_code_is_checked_again(client, monkeypatch) -> None:
    from html_mcp_web import chrome

    test_client, review = client
    monkeypatch.setattr(chrome, "binary", lambda: None)
    posted = await test_client.post(
        "/artifacts/slides/layout", json=server_check(review, errors=["page 1 exceeds the slides height"]))
    assert posted.status == 200
    state = await (await test_client.get("/artifacts/slides/layout")).json()
    assert state["errors"] == ["page 1 exceeds the slides height"]
    # The served page code, which is the checker, changes under an unedited revision: the
    # result made with the old rules is dropped, and the revision is unchecked until the
    # check runs again.
    monkeypatch.setattr(review, "static_tag", lambda: "v-newer-checker")
    state = await (await test_client.get("/artifacts/slides/layout")).json()
    assert state["errors"] is None and "unchecked" in state


async def test_check_profiles_and_browsers_do_not_outlive_their_check(client, tmp_path, monkeypatch) -> None:
    import os
    import tempfile
    import time

    _, review = client
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    stale = tmp_path / "html_mcp_check_stale"
    stale.mkdir()
    (stale / "prefs.js").write_text("user_pref", encoding="utf-8")
    old = time.time() - 2 * review.STALE_PROFILE_SECONDS
    os.utime(stale, (old, old))
    fresh = tmp_path / "html_mcp_check_fresh"
    fresh.mkdir()
    # A start removes what a server killed mid-check left, and leaves a running check's.
    await review.sweep_check_profiles(None)
    assert not stale.exists() and fresh.exists()
    # A server that stops mid-check ends the browser and removes its profile.
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    review.check_runs.add((process, str(fresh)))
    await review.stop_checks(None)
    assert process.poll() is not None and not fresh.exists() and not review.check_runs


async def test_a_write_that_lands_while_its_content_builds_is_built_in_turn(tmp_path: Path) -> None:
    """Three scripts wrote one content file within seconds. The last write landed while
    the build of the one before it ran, and the files were noted after the build, last
    write included, so the watcher's report of that write read as taken and was dropped.
    The content is noted as the build read it, and the late write builds in its turn."""
    content, main = tmp_path / "content.html", tmp_path / "slides.html"
    content.write_text("<p>first</p>", encoding="utf-8")
    main.write_text("<p>first</p>", encoding="utf-8")
    config = Config.from_dict({"artifacts": {"slides": {
        "layout": "slides", "main": "slides.html",
        "template": "neutral-slides", "content": "content.html"}}}, config_path=tmp_path / ".html-mcp-web.yaml")
    review = HtmlReviewServer(config)
    runtime = review.artifacts["slides"]
    builds = []

    def build() -> None:
        read = content.read_text(encoding="utf-8")
        builds.append(read)
        if len(builds) == 1:
            content.write_text("<p>third, written while the second builds</p>", encoding="utf-8")
        main.write_text(read, encoding="utf-8")
        runtime.build_error = None

    runtime.build = build
    content.write_text("<p>second</p>", encoding="utf-8")
    await review.on_project_change(str(content))
    await review.on_project_change(str(main))
    await review.on_project_change(str(content))
    assert builds == ["<p>second</p>", "<p>third, written while the second builds</p>"]
    assert main.read_text(encoding="utf-8") == "<p>third, written while the second builds</p>"


async def test_the_page_is_told_what_is_newer_and_updates_the_install(client, monkeypatch):
    """GET /update names what runs, what is on disk and how many commits the clone's upstream
    has that it lacks, which is not asked when the config says so. POST /update runs the update
    once, and its failure comes back in words."""
    from html_mcp_web.shared.update import UpdateError

    test_client, server = client
    update = server.update
    asked = []

    async def ahead():
        asked.append(True)
        return None, 3

    monkeypatch.setattr(update, "news", ahead)
    monkeypatch.setattr(update, "way", lambda: "checkout")
    told = await (await test_client.get("/update")).json()
    assert told == {"version": update.version, "on_disk": update.on_disk(), "latest": None, "ahead": 3,
                    "self_update": True, "restarts": False}
    assert told["version"].startswith(f"{__import__('html_mcp_web').__version__}+")
    server.config.update_check = False
    monkeypatch.setattr(update, "way", lambda: None)
    told = await (await test_client.get("/update")).json()
    assert (told["ahead"], told["self_update"], len(asked)) == (None, False, 1)

    async def updated():
        return "0.1.0+abc1234"

    monkeypatch.setattr(update, "run", updated)
    # Another site's page cannot start one: its POST needs no leave, and carries its origin.
    refused = await test_client.post("/update", headers={"Origin": "https://elsewhere.example"})
    assert refused.status == 403 and await refused.text() == "html-mcp-web answers only its own pages"
    done = await test_client.post("/update", headers={"Origin": f"http://{test_client.host}:{test_client.port}"})
    assert done.status == 200 and await done.json() == {"on_disk": "0.1.0+abc1234"}

    async def failed():
        raise UpdateError("fatal: Not possible to fast-forward, aborting.")

    monkeypatch.setattr(update, "run", failed)
    done = await test_client.post("/update")
    assert done.status == 500 and (await done.json())["error"] == "fatal: Not possible to fast-forward, aborting."


async def test_server_serves_nfd_korean_files_from_nfc_config_and_routes(tmp_path: Path) -> None:
    """An NFD folder and file from macOS match an NFC config and both NFC and NFD route URLs,
    opening and editing the real NFD file on disk without renaming it."""
    import unicodedata
    from urllib.parse import quote

    from html_mcp_web.config import load_config

    nfc_alias = unicodedata.normalize("NFC", "발표")
    nfd_alias = unicodedata.normalize("NFD", "발표")
    nfc_page = unicodedata.normalize("NFC", "슬라이드.html")
    nfd_page = unicodedata.normalize("NFD", "슬라이드.html")
    nfc_img = unicodedata.normalize("NFC", "그림.png")
    nfd_img = unicodedata.normalize("NFD", "그림.png")

    real_dir = tmp_path / "artifacts" / nfd_alias
    real_dir.mkdir(parents=True)
    real_page = real_dir / nfd_page
    real_page.write_text("<!doctype html><html><body><p>Hello</p></body></html>", encoding="utf-8")
    (real_dir / nfd_img).write_bytes(b"\x89PNG\r\n\x1a\npng")

    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {
            nfc_alias: {"layout": "slides", "main": f"artifacts/{nfc_alias}/{nfc_page}"},
        },
    }, sort_keys=False, allow_unicode=True), encoding="utf-8")

    review = HtmlReviewServer(load_config(config_path))
    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    tc = TestClient(TestServer(app))
    await tc.start_server()
    try:
        state = await (await tc.get("/state")).json()
        art = state["artifacts"][nfc_alias]
        assert art["artifact_digest"] is not None and "error" not in art

        for alias in (nfc_alias, nfd_alias):
            reply = await tc.get(f"{artifact_address(alias)}/artifact")
            assert reply.status == 200 and "<p>Hello</p>" in await reply.text()

        resolved = await (await tc.get(f"{artifact_address(nfd_alias)}/alias")).json()
        assert resolved == {"alias": nfc_alias}

        # /project/ serves an NFD asset when asked by its NFC path or NFD path.
        for path in (f"artifacts/{nfc_alias}/{nfc_img}", f"artifacts/{nfd_alias}/{nfd_img}"):
            asset = await tc.get(f"/project/{quote(path)}")
            assert asset.status == 200 and await asset.read() == b"\x89PNG\r\n\x1a\npng"

        # Editing source through the NFD alias writes the real NFD file on disk.
        src = await (await tc.get(f"{artifact_address(nfd_alias)}/source")).json()
        saved = await tc.put(f"{artifact_address(nfd_alias)}/source", json={
            "text": "<!doctype html><html><body><p>Updated</p></body></html>",
            "revision": src["revision"],
        })
        assert saved.status == 200
        assert "<p>Updated</p>" in real_page.read_text(encoding="utf-8")

        # Comments created via NFD alias are read via NFC alias.
        added = await tc.post(f"{artifact_address(nfd_alias)}/comments",
                              json={"anchor": {"kind": "artifact"}, "text": "check"})
        assert added.status == 201
        listed = await (await tc.get(f"{artifact_address(nfc_alias)}/comments")).json()
        assert len(listed["comments"]) == 1 and listed["comments"][0]["thread"][0]["text"] == "check"

        # On-disk names stay NFD; no NFC copies or renames.
        assert os.listdir(tmp_path / "artifacts") == [nfd_alias]
        assert sorted(os.listdir(real_dir)) == sorted([nfd_page, nfd_img])
    finally:
        await tc.close()


async def test_server_refuses_duplicate_normalized_names_on_disk(tmp_path: Path) -> None:
    """When two files on disk differ only in Unicode normalisation, routes refuse them as
    duplicates (409) instead of serving either one."""
    import unicodedata
    from urllib.parse import quote

    from html_mcp_web.config import load_config

    nfc_alias = unicodedata.normalize("NFC", "발표")
    nfd_alias = unicodedata.normalize("NFD", "발표")
    nfc_page = unicodedata.normalize("NFC", "슬라이드.html")
    nfd_page = unicodedata.normalize("NFD", "슬라이드.html")
    nfc_img = unicodedata.normalize("NFC", "그림.png")
    nfd_img = unicodedata.normalize("NFD", "그림.png")

    real_dir = tmp_path / "artifacts" / nfd_alias
    real_dir.mkdir(parents=True)
    (real_dir / nfd_page).write_text("<!doctype html><html><body><p>NFD</p></body></html>", encoding="utf-8")

    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {
            nfc_alias: {"layout": "slides", "main": f"artifacts/{nfc_alias}/{nfc_page}"},
        },
    }, sort_keys=False, allow_unicode=True), encoding="utf-8")

    review = HtmlReviewServer(load_config(config_path))
    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    tc = TestClient(TestServer(app))
    await tc.start_server()
    try:
        (real_dir / nfc_page).write_text("<!doctype html><html><body><p>NFC</p></body></html>", encoding="utf-8")
        (real_dir / nfd_img).write_bytes(b"nfd")
        (real_dir / nfc_img).write_bytes(b"nfc")
        if len(os.listdir(real_dir)) < 4:
            pytest.skip("filesystem normalises NFC and NFD into one entry")

        assert (await tc.get(f"{artifact_address(nfc_alias)}/artifact")).status == 409
        assert (await tc.get(f"/project/{quote(f'artifacts/{nfc_alias}/{nfc_img}')}")).status == 409
    finally:
        await tc.close()
