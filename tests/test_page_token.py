"""The page token, for a machine other people log in to: the page answers only a browser that
opened its link, and the programs on this machine that send the token, the headless Chrome the
server checks and prints with among them."""

import asyncio
import os
import shlex
import socket
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from html_mcp_web import chrome, page_token
from html_mcp_web import config as config_module
from html_mcp_web.config import ArtifactConfig, Config, load_config
from html_mcp_web.project_server import SharedProjectServer
from html_mcp_web.server import HtmlReviewServer
from tests.html_chrome import CHECK_MARGIN, LAYOUT_CHECK_SECONDS, READY_SEEN, launch, needs_browser

SLIDES = """<!doctype html>
<html><head><meta charset="utf-8"><title>Slides</title></head><body>
<main class="pages"><section class="page"><h1>First</h1><p>One sentence.</p></section></main>
</body></html>
"""


def available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def status(port: int, path: str, sent: dict[str, str] | None = None) -> int:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=sent or {})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    """A home of the test's own, where the token is made and read, for this process and the
    programs it starts."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", folder / ".config" / "html-mcp-web")
    return folder


@pytest.fixture
def own_token(tmp_path: Path, monkeypatch) -> Path:
    """A token file of the test's own, for a test whose programs all run in this process. The
    home stays as it is, where the browser the test drives keeps what it keeps."""
    path = tmp_path / "config" / "page-token"
    monkeypatch.setattr(page_token, "token_path", lambda: path)
    return path


def project(tmp_path: Path, on: bool = True, port: int | None = None) -> Path:
    (tmp_path / "slides.html").write_text(SLIDES, encoding="utf-8")
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {"slides": {"layout": "slides", "main": "slides.html"}},
        "watch": ["*.html"], "port": port or available_port(), "page_token": on,
    }, sort_keys=False), encoding="utf-8")
    return config_path


@pytest.fixture
async def locked(tmp_path: Path, home: Path):
    (tmp_path / "slides.html").write_text(SLIDES, encoding="utf-8")
    review = HtmlReviewServer(Config(artifacts={"slides": ArtifactConfig(layout="slides", main="slides.html")},
                                     watch=["*.html"], page_token=True,
                                     config_path=tmp_path / ".html-mcp-web.yaml"))
    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        yield client, review
    finally:
        await client.close()


def test_the_token_is_the_reviewers_own_and_readable_by_them_alone(home: Path) -> None:
    assert page_token.read_token() is None and page_token.headers() == {}
    old = os.umask(0)
    try:
        token = page_token.ensure_token()
    finally:
        os.umask(old)
    path = home / ".config" / "html-mcp-web" / "page-token"
    assert os.name == "nt" or stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert page_token.ensure_token() == token and len(token) >= 40
    assert page_token.headers() == {page_token.HEADER: token}
    assert page_token.link(8765, True) == f"http://localhost:8765/?token={token}"
    assert page_token.link(8765, False) == "http://localhost:8765/"


def test_the_token_is_kept_in_the_folder_of_the_users_guidelines(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", tmp_path / "user")
    token = page_token.ensure_token()
    assert (tmp_path / "user" / "page-token").read_text(encoding="utf-8").strip() == token

def test_the_token_is_kept_where_os_has_no_fchmod(home: Path, monkeypatch) -> None:
    """Windows has os.fchmod only from Python 3.13 on. Without it the page token is still made."""
    monkeypatch.delattr(os, "fchmod", raising=False)
    token = page_token.ensure_token()
    assert token and page_token.read_token() == token
    assert str(home) in str(page_token.token_path())


def test_the_config_takes_the_switch_off_by_default() -> None:
    artifacts = {"slides": {"layout": "slides", "main": "slides.html"}}
    assert Config.from_dict({"artifacts": artifacts}).page_token is False
    assert "page_token" not in Config.from_dict({"artifacts": artifacts}).to_dict()
    on = Config.from_dict({"artifacts": artifacts, "page_token": True})
    assert on.page_token is True and on.to_dict()["page_token"] is True
    with pytest.raises(ValueError, match="page_token must be true or false"):
        Config.from_dict({"artifacts": artifacts, "page_token": "yes"})


async def test_the_page_answers_only_with_its_token(locked) -> None:
    client, review = locked
    assert (await client.get("/state")).status == 403
    assert (await client.get("/?token=wrong")).status == 403
    token = page_token.read_token()
    # Its link sets the cookie and goes on to the same page, the token left out of the address.
    opened = await client.get(f"/state?token={token}&x=1", allow_redirects=False)
    assert opened.status == 303 and opened.headers["Location"] == "/state?x=1"
    cookie = opened.headers["Set-Cookie"]
    assert f"{page_token.COOKIE}={token}" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert (await client.get("/state")).status == 200
    client.session.cookie_jar.clear()
    assert (await client.get("/state", headers={page_token.HEADER: token})).status == 200
    # The token in the address opens a page with GET alone, and a change sent so is refused.
    assert (await client.post(f"/review-request?token={token}")).status == 403
    assert (await client.post("/review-request", headers={page_token.HEADER: token})).status == 200
    # Turned off, the page answers as before.
    review.config.page_token = False
    assert (await client.get("/state")).status == 200


async def test_the_waiter_sends_the_token_from_its_file(locked) -> None:
    """The waiter reads the token from its file at each call: a command line on this machine
    is anyone's to read, and the waiter's does not hold it."""
    from html_mcp_web.shared import waiter
    from html_mcp_web.shared.listening import LISTENER
    from html_mcp_web.tool import TOOL

    client, review = locked
    token = page_token.ensure_token()
    listen = await client.post(f"/wait-review/listen?listener={LISTENER}", headers=page_token.headers())
    assert listen.status == 200
    command = shlex.split(waiter.command(TOOL, client.server.port, LISTENER))
    assert token not in " ".join(command)
    run = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE, env=dict(os.environ))
    try:
        await client.post("/review-request", headers=page_token.headers())
        line = await asyncio.wait_for(run.stdout.readline(), 20)
        assert line.decode().startswith("[review] reviewer called (press #1)")
    finally:
        run.kill()
        await run.wait()


def test_the_cli_sets_the_switch_and_prints_the_link(tmp_path: Path, home: Path) -> None:
    command = [sys.executable, "-m", "html_mcp_web.cli"]
    run = lambda *args: subprocess.run([*command, *args], cwd=tmp_path, env=dict(os.environ),
                                       capture_output=True, text=True)
    assert run("init", "--name", "talk", "--layout", "slides", "--main", "talk/slides.html",
               "--port", "8790").returncode == 0
    assert run("link").stdout.strip() == "http://localhost:8790/"
    assert run("config", "page_token").stdout.strip() == "False"
    assert run("config", "page_token", "yes").returncode == 1
    assert run("config", "page_token", "true").returncode == 0
    assert load_config(tmp_path / ".html-mcp-web.yaml").page_token is True
    assert run("link").stdout.strip() == f"http://localhost:8790/?token={page_token.read_token()}"
    assert run("config", "page_token", "false").returncode == 0
    assert "page_token" not in (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8")


def test_the_agent_finds_its_page_running_when_the_page_asks_for_the_token(tmp_path: Path, home: Path) -> None:
    """The agent's tools look for the page already serving the project by asking it which config
    it serves. Turned away, they would take the port for free and fail to serve on it."""
    config = load_config(project(tmp_path))
    shared = SharedProjectServer(config)
    try:
        shared.ensure()
        assert status(config.port, "/state") == 403
        assert SharedProjectServer(config)._remote_identity() == str(config.config_path)
    finally:
        shared.stop()


async def test_the_render_commands_server_asks_for_the_token_too(tmp_path: Path, home: Path) -> None:
    """html-mcp-web render serves the project to its browser on a port of its own while it
    prints. With page_token on, another account on the machine is turned away there as well."""
    from html_mcp_web.png_export import print_app

    config = load_config(project(tmp_path))
    client = TestClient(TestServer(print_app(config)))
    await client.start_server()
    try:
        assert (await client.get("/artifacts/slides/artifact?print=1")).status == 403
        assert (await client.get("/artifacts/slides/artifact?print=1", headers=page_token.headers())).status == 200
    finally:
        await client.close()


@needs_browser
def test_the_servers_chrome_carries_the_token_and_no_command_line_holds_it(tmp_path: Path, own_token: Path,
                                                                           monkeypatch) -> None:
    """The layout check, an export and html-mcp-web render each open the page in a headless
    Chrome, which takes the token as a cookie over its DevTools protocol, never on its command
    line, which any account on the machine can read."""
    import pymupdf

    from html_mcp_web import png_export

    started: list[list[str]] = []
    start = chrome.start
    monkeypatch.setattr(chrome, "start", lambda folder, *arguments: (
        started.append(chrome.command(folder, *arguments)), start(folder, *arguments))[1])
    printed: list[bytes] = []
    print_pdf = png_export.print_artifact_pdf
    monkeypatch.setattr(png_export, "print_artifact_pdf", lambda *arguments: (
        printed.append(print_pdf(*arguments)), printed[-1])[1])
    text = lambda pdf: "".join(page.get_text() for page in pymupdf.open(stream=pdf, filetype="pdf"))
    config = load_config(project(tmp_path))
    shared = SharedProjectServer(config)
    try:
        shared.ensure()
        token = page_token.read_token()
        assert token is not None
        sent = page_token.headers()
        assert status(config.port, "/artifacts/slides/download/pdf") == 403
        # The print holds the artifact's text, which a print of a refused request lacks.
        request = urllib.request.Request(f"http://127.0.0.1:{config.port}/artifacts/slides/download/pdf", headers=sent)
        with urllib.request.urlopen(request, timeout=120) as response:
            assert "One sentence." in text(response.read())
        # The layout check opens the review page, which loads the artifact, its files and the
        # state with the cookie, measures, and posts what it measured.
        request = urllib.request.Request(f"http://127.0.0.1:{config.port}/artifacts/slides/layout", headers=sent)
        with urllib.request.urlopen(request, timeout=LAYOUT_CHECK_SECONDS + CHECK_MARGIN) as response:
            layout = yaml.safe_load(response.read().decode("utf-8"))
        assert layout["errors"] == [] and "unchecked" not in layout
    finally:
        shared.stop()
    assert png_export.export(config, ["slides"], tmp_path / "pages", 36, True) == 0
    assert (tmp_path / "pages" / "p1.png").is_file() and "One sentence." in text(printed[-1])
    assert len(started) >= 3 and all(token not in " ".join(command) for command in started)


@needs_browser
def test_a_page_with_its_token_on_opens_from_its_link_and_then_from_its_plain_address(
        tmp_path: Path, own_token: Path) -> None:
    """With page_token on, a browser opens the page once from its link. The token leaves the
    address bar, and the cookie the browser keeps carries the page's requests, its artifact and
    its live connection, so the plain address, as a bookmark holds it, opens the page from then on."""
    port = available_port()
    config = load_config(project(tmp_path, port=port))
    shared = SharedProjectServer(config)
    browser = None
    ready = lambda: browser.execute_script('return document.querySelector("#artifact-status")?.textContent === "ready"')
    try:
        shared.ensure()
        browser = launch()
        browser.navigate(f"http://localhost:{port}/")
        assert "opens from its link" in browser.execute_script("return document.body.textContent")
        browser.navigate(page_token.link(port, True))
        assert browser.execute_script("return location.href") == f"http://localhost:{port}/"
        wait_for(ready, LAYOUT_CHECK_SECONDS + CHECK_MARGIN, lambda: browser.execute_script(READY_SEEN))
        wait_for(lambda: len(shared.review.websockets) == 1, 15)
        browser.navigate(f"http://localhost:{port}/")
        wait_for(ready, 30, lambda: browser.execute_script(READY_SEEN))
    finally:
        if browser is not None:
            browser.quit()
        shared.stop()


def wait_for(check, timeout: float, seen=None) -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError(f"condition was not met{f'; seen: {seen()}' if seen is not None else ''}")
