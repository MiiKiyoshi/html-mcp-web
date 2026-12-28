"""The html of a batch runs nothing and loads the project's files alone (html_mcp_web/native/markup.py), and the
browser that draws it asks for nothing else, whatever the html got past that (chrome.Page.keep_to)."""
from __future__ import annotations

import asyncio
import http.server
import re
import threading
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from html_mcp_web.chrome import Page  # noqa: E402
from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.native import markup  # noqa: E402
from html_mcp_web.native.blocks import Kit  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from html_mcp_web.server import HtmlReviewServer  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received import word_sample  # noqa: E402
from tests.received_pptx import picture  # noqa: E402
from tests.test_browser import wait_until  # noqa: E402
from tests.test_mcp_server import available_port  # noqa: E402
from tests.test_native_slides import CONTENT, Talk, exported  # noqa: E402

DRAWN = '<figure><svg viewBox="0 0 400 300" width="400" height="300">{}</svg></figure>'


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "figures").mkdir(parents=True)
    (root / ".html-mcp-web").mkdir()
    for file in (root / "figures/a.png", root / "figures/a b.png", root / ".html-mcp-web/kept.png", tmp_path / "secret.png"):
        file.write_bytes(picture((0, 0, 0), "PNG", (30, 20)))
    (root / "link.png").symlink_to(tmp_path / "secret.png")
    return root


@pytest.mark.parametrize("held, named", [
    ("<script>1</script>", "<script>"),
    (DRAWN.format('<SCRIPT href="x"/>'), "<script>"),
    ('<iframe src="figures/a.png"></iframe>', "<iframe>"),
    (DRAWN.format('<foreignObject><iframe src="file:///etc/hosts"></iframe></foreignObject>'), "<iframe>"),
    ('<object data="figures/a.png"></object>', "<object>"),
    ('<embed src="figures/a.png">', "<embed>"),
    ('<base href="http://a.test/"><p>x</p>', "<base>"),
    ('<meta http-equiv="refresh" content="0;url=http://a.test/">', "<meta>"),
    ('<link rel="stylesheet" href="figures/a.css">', "<link>"),
    (DRAWN.format('<image href="#a"><set attributeName="href" to="http://a.test/"/></image>'), "<set>"),
    ('<img src="figures/a.png" onload="1">', "onload on <img>"),
    ('<p OnClick=1>x</p>', "onclick on <p>"),
    ('<section data-title="&lt;script&gt;1&lt;/script&gt;"><p>x</p></section>', "<script>"),
    ('<section data-layout="divider" data-no="&lt;b onclick=1&gt;1&lt;/b&gt;"><p>x</p></section>', "onclick on <b>"),
    ('<img src="http://a.test/a.png">', "http://a.test/a.png"),
    ('<img src="//a.test/a.png">', "//a.test/a.png"),
    ('<img src="\\\\a.test/a.png">', "a.test/a.png"),
    ('<img src=" ht&#9;tp://a.test/a.png">', "a.test/a.png"),
    ('<img src="&#102;ile:///etc/hosts">', "file:///etc/hosts"),
    ('<img src="/state">', "/state"),
    ('<img src="../secret.png">', "../secret.png"),
    ('<img src="%2e%2e/secret.png">', "secret.png"),
    ('<img src="link.png">', "link.png"),
    ('<img src=".html-mcp-web/kept.png">', "kept.png"),
    ('<img src="figures/none.png">', "none.png"),
    ('<img src="figures/a.png" srcset="http://a.test/a.png 2x">', "<img srcset>"),
    ('<video poster="http://a.test/a.png"></video>', "<video poster>"),
    ('<table background="http://a.test/a.png"><tr><td>1</td></tr></table>', "<table background>"),
    (DRAWN.format('<image xlink:href="file:///etc/a.png"/>'), "<image xlink:href>"),
    (DRAWN.format('<use href="http://a.test/a.svg#a"/>'), "<use href>"),
    (DRAWN.format('<filter id="f"><feImage href="http://a.test/a.png"/></filter>'), "<feimage href>"),
    (DRAWN.format('<rect fill="url(http://a.test/a.svg#a)"/>'), "<rect fill>"),
    ('<p style="background: url(http://a.test/a.png)">x</p>', "<p style>"),
    ("<p style=\"background: URL( 'file:///etc/a.png' )\">x</p>", "<p style>"),
    ('<p style="background: u\\72 l(http://a.test/a.png)">x</p>', "<p style>"),
    ('<p style="background: image-set(&quot;http://a.test/a.png&quot; 1x)">x</p>', "image-set"),
    ('<style>@import "http://a.test/a.css";</style><p>x</p>', "@import"),
    (DRAWN.format("<style>&#64;import 'http://a.test/a.css';</style>"), "@import"),
    ("<style>p { background: url(http://a.test/a.png) }</style><p>x</p>", "<style>"),
    ('<p style="background: u\\72\r\nl(http://a.test/a.png)">x</p>', "<p style>"),
    ('<style>@\\69\r\nmport "http://a.test/a.css";</style><p>x</p>', "@import"),
    ("<style>p { background: url(\"figures/a.png'/../../../state\") }</style><p>x</p>", "<style>"),
    ("<style>p { background: url(\"figures/a.png\\\"/../../../state\") }</style><p>x</p>", "<style>"),
    ("<style>p { background: url('\"/../../link.png') }</style><p>x</p>", "<style>"),
])
def test_html_that_runs_or_loads_something_is_refused(project: Path, held: str, named: str) -> None:
    with pytest.raises(ReceivedFileError, match=f"^op 2: .*{named}.*nothing was written$" if "\\" not in named else named):
        markup.still(held, "op 2", project)


@pytest.mark.parametrize("held", [
    '<p>See <a href="https://a.test/?a=1&amp;b=2">it</a> &amp; <a href="mailto:a@a.test">me</a></p>',
    '<img src="figures/a.png" alt="A &quot;dot&quot;" style="width: 40mm"><img src="figures/a.png?v=2"><img src="figures/a%20b.png">',
    '<img src="data:image/png;base64,AAAA">',
    DRAWN.format('<defs><linearGradient id="g"></linearGradient></defs><rect fill="url(#g)"></rect><use href="#g"></use>'
                 '<image href="figures/a.png"></image>').lower(),
    "<style>table > tbody td::before { content: '\\2014'; background: url('figures/a.png') }</style><table><tr><td>1</td></tr></table>",
    '<p title="How url(x) works" aria-label="url(x)">x</p><img src="figures/a.png" alt="Why @import is slow">',
    '<section data-title="Why @import and url(x) are slow"><p>x</p></section>',
    '<section data-title="A &lt;em&gt;b&lt;/em&gt; &amp; c"><p>$x^2$</p><aside class="script"><p>Say it.</p></aside></section>',
])
def test_what_the_kits_take_stays_as_it_is(project: Path, held: str) -> None:
    assert markup.still(held, "op 1", project) == held


def test_a_formula_in_a_figure_stays(project: Path) -> None:
    held = DRAWN.format('<foreignObject x="1"><div>$x^2$</div></foreignObject>').lower()
    assert markup.still(held, "op 1", project) == held


@pytest.mark.parametrize("held, kept", [
    ("<p>a<!-- b --!><img src=x onerror=1> --></p>", "<p>a</p>"),
    ("<p>1 < 2</p>", "<p>1 &lt; 2</p>"),
    ("<p><<![CDATA[]]>script>1</p>", "<p>&lt;script>1</p>"),
])
def test_what_a_browser_would_read_otherwise_is_not_left(project: Path, held: str, kept: str) -> None:
    """Catches: a tag that is a comment, or no tag at all, for the check and one for the browser."""
    try:
        assert markup.still(held, "op 1", project) == kept
    except ReceivedFileError:  # another Python ends the comment where the browser does
        assert "--!>" in held


# The browser, with the check of the html taken away

#: What loads, by the name it is asked for. {there} is another server, {here} the page's own.
LOADS = ('<p style="background: url({there}/css)">Words</p><style>@import "{there}/import"; @font-face {{ font-family: q; '
         'src: url({there}/font) }} p {{ font-family: q }}</style>'
         '<figure><svg viewBox="0 0 400 300" width="400" height="300"><rect width="400" height="300" fill="#fff"/>'
         '<image href="{there}/image" width="90" height="90"/><image href="{secret}" width="400" height="300"/>'
         '<image href="{here}/state?image" width="9" height="9"/><use href="{here}/state?use#a"/><filter id="f"><feImage href="{there}/feimage"/></filter><rect width="9" height="9" filter="url(#f)"/>'
         '<foreignObject width="400" height="300"><iframe src="{secret}" width="400" height="300"></iframe>'
         '<iframe src="{there}/iframe"></iframe><object data="{there}/object"></object></foreignObject></svg><figcaption>Words</figcaption></figure>')
RUNS = ('<p>Words</p><figure><svg viewBox="0 0 40 30" width="40" height="30" onload="new Image().src = \'{there}/img\'; fetch(\'{there}/fetch\', {{mode: \'no-cors\'}}); fetch(\'{here}/state?fetch\', {{mode: \'no-cors\'}}); '
        "navigator.sendBeacon('{there}/beacon'); fetch('{here}/artifacts/{alias}/native/edit', {{method: 'POST', mode: 'no-cors', body: '1'}}); "
        "try {{ new WebSocket('{there}/socket'.replace('http', 'ws')) }} catch (e) {{}} "
        "try {{ new SharedWorker(URL.createObjectURL(new Blob(['fetch(\\'{there}/worker\\', {{mode: \\'no-cors\\'}})']))) }} catch (e) {{}} "
        "const i = document.createElement('iframe'); i.src = '{there}/frame'; document.body.append(i);\">"
        '<rect width="40" height="30"/></svg><figcaption>Words</figcaption></figure>')


@pytest.fixture
def elsewhere():
    """Another server on this machine: its address, and the paths it was asked for under that. A program
    that asks each port of the machine what runs there does not know the address."""
    asked: list[str] = []
    name = f"/{uuid.uuid4().hex}/"

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith(name):
                asked.append(self.path[len(name):])
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *said) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}{name[:-1]}", asked
    server.shutdown()


def watched(app: web.Application) -> list[str]:
    """What the review server *app* is asked for beside pages, pictures and styles, from here on. A program that
    asks each port of the machine what runs there, which unlike a browser gives no name, is turned away: asked
    for its state, the server opens a browser of its own to check the layout."""
    asked: list[str] = []

    @web.middleware
    async def note(request: web.Request, handler) -> web.StreamResponse:
        if "User-Agent" not in request.headers:
            raise web.HTTPNotFound()
        if not request.path.startswith(("/project/", "/static/")) and "piece" not in request.query:
            asked.append(f"{request.method} {request.path_qs}")
        return await handler(request)

    app.middlewares.insert(0, note)
    return asked


def shown(data: bytes) -> set[tuple[int, int, int]]:
    """The colours the pictures of a file show."""
    import io

    from PIL import Image

    package = Package.open(data)
    return {colour for name in package.names if name.lower().endswith((".png", ".jpg"))
            for _, colour in Image.open(io.BytesIO(package.read(name))).convert("RGB").getcolors(2**24)}


@needs_browser
@needs_editors
@pytest.mark.parametrize("held", [LOADS, RUNS], ids=["loads", "runs"])
@pytest.mark.parametrize("fmt", ["docx", "pptx"])
@pytest.mark.parametrize("kept", [True, False], ids=["kept", "let"])
async def test_the_browser_asks_for_nothing_but_the_page(tmp_path: Path, elsewhere, monkeypatch, fmt: str, held: str, kept: bool) -> None:
    """Catches: a file of the owner's, or an answer of a server on this machine or of the review server itself, in what
    is drawn; the page built with the browser open to all, before the one that is read. Let load, each form does."""
    there, asked = elsewhere
    secret = tmp_path / "secret.png"
    secret.write_bytes(picture((255, 0, 255), "PNG", (400, 300)))
    monkeypatch.setattr(markup, "still", lambda text, *others: text)
    ran = {"img", "fetch", "beacon", "socket", "frame"}
    if not kept:
        monkeypatch.setattr(Page, "keep_to", lambda *others: None)
        navigate = Page.navigate

        def staying(page: Page, url: str) -> None:
            """A page's load does not wait for what its scripts ask for, and the browser is closed once
            it is drawn: here it stays until all of that was asked."""
            navigate(page, url)
            if page.execute_script("return document.querySelector('svg[onload]') !== null"):
                wait_until(lambda: ran <= set(asked) and "GET /state?fetch" in (talk.asked if fmt == "pptx" else own))

        monkeypatch.setattr(Page, "navigate", staying)
    (root := tmp_path / "project").mkdir()

    def filled(port: int, alias: str) -> str:
        return held.format(there=there, here=f"http://127.0.0.1:{port}", alias=alias, secret=secret.as_uri())

    # A slide's html comes in as anybody's on a shared page does, by the route.
    if fmt == "pptx":
        talk = Talk()
        await talk.start(root, await asyncio.to_thread(exported, CONTENT), watch=watched)
        try:
            html = f'<section data-title="A">{filled(talk.server.config.port, "Talk")}</section>'
            ops = [{"op": "insert_slides", "after": "s2", "html": html}]
            reply = await talk.client.post("/artifacts/Talk/native/edit", json={"revision": 1, "ops": ops})
            assert reply.status == 200, await reply.text()
            out, own = talk.data, talk.asked[1:]
            monkeypatch.undo()
            reply = await talk.client.post("/artifacts/Talk/native/edit", json={"revision": 2, "ops": ops})
            assert reply.status == 400 and "nothing was written" in await reply.text()
        finally:
            await talk.stop()
    else:
        folder = root / import_file(root, root / ".html-mcp-web.yaml", word_sample(), "Letter.docx")["folder"]
        server = HtmlReviewServer(replace(load_config(root / ".html-mcp-web.yaml"), port=available_port()))
        app = server.create_app()
        app.on_startup.clear()
        app.on_cleanup.clear()
        own = watched(app)
        async with TestClient(TestServer(app, port=server.config.port)):
            out = await Kit(server, "Letter", folder, "docx", False).draw(
                [{"op": "insert_blocks", "after": "start", "html": filled(server.config.port, "Letter")}], word_sample())
        for native in server.natives.values():
            native.close()
    if kept:
        assert asked == [] and own == [] and (255, 0, 255) not in shown(out)
    elif held == LOADS:
        assert {"css", "import", "font", "image", "feimage", "iframe", "object"} <= set(asked), asked
        assert {"GET /state?image", "GET /state?use"} <= set(own)
    else:
        assert ran <= set(asked), asked
        assert "GET /state?fetch" in own and any(one.startswith("POST") for one in own)


@needs_browser
@needs_editors
@pytest.mark.parametrize("fmt", ["docx", "pptx"])
async def test_an_svg_of_the_project_runs_and_loads_nothing(tmp_path: Path, elsewhere, monkeypatch, fmt: str) -> None:
    """Catches: an svg file, which is taken as it is, drawn otherwise than as an image, for the faces of the page: its
    scripts run and what it names fetched by the server's browser, or that browser sent to another page."""
    there, asked = elsewhere
    monkeypatch.setattr(Page, "keep_to", lambda *others: None)  # the image itself keeps to what is in it
    (tmp_path / "secret.png").write_bytes(picture((255, 0, 255), "PNG", (400, 300)))
    (root := tmp_path / "project").mkdir()
    ops = []
    for number, form in enumerate((LOADS, RUNS)):
        drawn = re.search(r"<svg.*</svg>", form.format(there=there, here=there, alias="a", secret=(tmp_path / "secret.png").as_uri()))[0]
        (root / f"{number}.svg").write_text(
            drawn.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1).replace("<iframe ", '<iframe xmlns="http://www.w3.org/1999/xhtml" ')
            .replace("</svg>", f'<style>@import "{there}/import";</style><script>fetch("{there}/script")</script><foreignObject width="9" height="9">'
                     f'<meta xmlns="http://www.w3.org/1999/xhtml" http-equiv="refresh" content="0;url={there}/refresh"/></foreignObject>'
                     '<text x="2" y="20">Words</text></svg>'), "utf-8")
        ops.append({"op": "insert_picture", "path": f"{number}.svg"})
    if fmt == "pptx":
        talk = Talk()
        await talk.start(root, await asyncio.to_thread(exported, CONTENT))
        try:
            await talk.edit(*({**op, "slide": "s2", "frame": {"x": 9, "y": 9, "w": 400, "h": 300}} for op in ops))
            out = talk.data
        finally:
            await talk.stop()
    else:
        folder = root / import_file(root, root / ".html-mcp-web.yaml", word_sample(), "Letter.docx")["folder"]
        server = HtmlReviewServer(replace(load_config(root / ".html-mcp-web.yaml"), port=available_port()))
        app = server.create_app()
        app.on_startup.clear()
        app.on_cleanup.clear()
        async with TestClient(TestServer(app, port=server.config.port)):
            out = await Kit(server, "Letter", folder, "docx", False).draw([{**op, "after": "start"} for op in ops], word_sample())
        for native in server.natives.values():
            native.close()
    assert asked == [] and (255, 0, 255) not in shown(out)
