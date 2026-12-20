"""A review page shared with other accounts of this machine (share in the configuration):
the page answers its owner and the accounts named, each comment names the account that
wrote it, and what acts as the owner elsewhere stays the owner's."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import yaml
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from html_mcp_web.config import load_config
from html_mcp_web.server import HtmlReviewServer
from html_mcp_web.shared import accounts

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="sharing needs Linux")

OWNER, MATE, STRANGER = getattr(os, "getuid", lambda: 0)(), 5001, 5002
NAMES = {OWNER: "boss", MATE: "mate", STRANGER: "stranger"}
SLIDES = "<!doctype html><html><body><section><h1>One</h1><p>Words.</p></section></body></html>\n"
COMMENT = {"anchor": {"kind": "artifact"}, "text": "Say more."}
BASE = "/artifacts/slides"


@pytest.fixture
def who(monkeypatch):
    """The account each request comes from, as the test sets it."""
    looking = {"uid": OWNER}
    monkeypatch.setattr(accounts, "peer_uid", lambda peer, proc_net=None, sockname=None: looking["uid"])
    monkeypatch.setattr(accounts, "name_of", lambda uid: NAMES.get(uid, str(uid)))
    def uid_of(name: str) -> int:
        uids = {v: k for k, v in NAMES.items()}
        if name not in uids:
            raise ValueError(f"no account {name} on this machine")
        return uids[name]

    monkeypatch.setattr(accounts, "uid_of", uid_of)
    return looking


def project(tmp_path: Path, extra: str = "share: [mate]\n") -> Path:
    (tmp_path / "slides.html").write_text(SLIDES, encoding="utf-8")
    config = tmp_path / ".html-mcp-web.yaml"
    config.write_text("artifacts:\n  slides:\n    layout: slides\n    main: slides.html\nwatch: ['*.html']\n" + extra,
                      encoding="utf-8", newline="")
    return config


async def started(config: Path):
    server = HtmlReviewServer(load_config(config))
    app = server.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    client = TestClient(TestServer(app))
    await client.start_server()
    return client, server


@pytest.fixture
async def shared(tmp_path: Path, who):
    client, server = await started(project(tmp_path))
    try:
        yield client, server, tmp_path
    finally:
        await client.close()


async def closes(ws) -> None:
    while (await ws.receive()).type not in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING):
        pass


def writers(comment: dict) -> list:
    return [entry.get("account") for entry in comment["thread"]]


def test_share_lists_accounts_of_this_machine(tmp_path: Path, who) -> None:
    assert load_config(project(tmp_path, "share: [mate]\n")).share == ["mate"]
    assert load_config(project(tmp_path, "")).share is None
    assert load_config(project(tmp_path, "share: []\n")).share == []
    with pytest.raises(ValueError, match="no account nobody-here"):
        load_config(project(tmp_path, "share: [nobody-here]\n"))


async def test_without_share_any_account_is_answered(tmp_path: Path, who) -> None:
    client, _ = await started(project(tmp_path, ""))
    try:
        who["uid"] = STRANGER
        assert (await client.get(f"{BASE}/comments")).status == 200
        told = await (await client.get("/account")).json()
        assert (told["account"], told["owner"], told["owner_view"], told["sharing"]) == (None, "boss", True, False)
    finally:
        await client.close()


async def test_a_teammate_reads_and_comments_under_their_name(shared, who) -> None:
    client, _, _ = shared
    who["uid"] = MATE
    made = await (await client.post(f"{BASE}/comments", json=COMMENT)).json()
    who["uid"] = OWNER
    replied = await (await client.post(f"{BASE}/comments/{made['id']}/reply", json={"text": "Agreed."})).json()
    assert writers(replied) == ["mate", "boss"]
    who["uid"] = MATE
    told = await (await client.get("/account")).json()
    assert (told["account"], told["owner_view"], told["sharing"]) == ("mate", False, True)


@pytest.mark.parametrize("path", ["/", "/ws", f"{BASE}/comments", "/state", "/account"])
async def test_an_account_not_shared_with_gets_403_everywhere(shared, who, path) -> None:
    client, _, _ = shared
    who["uid"] = STRANGER
    assert (await client.get(path)).status == 403


@pytest.mark.parametrize(("method", "path"), [("post", "/update"), ("get", "/share/accounts"), ("head", "/share/accounts"),
                                              ("post", "/share"), ("post", "/import")])
async def test_what_acts_as_the_owner_is_the_owners_alone(shared, who, method, path) -> None:
    client, _, _ = shared
    who["uid"] = MATE
    assert (await getattr(client, method)(path, json={"accounts": ["mate"]})).status == 403


async def test_only_its_writer_rewrites_or_deletes_an_entry(shared, who) -> None:
    client, _, _ = shared
    who["uid"] = OWNER
    made = await (await client.post(f"{BASE}/comments", json=COMMENT)).json()
    await client.post(f"{BASE}/comments/{made['id']}/reply", json={"text": "One more thing."})
    who["uid"] = MATE
    assert (await client.post(f"{BASE}/comments/{made['id']}/edit", json={"index": 1, "text": "Changed."})).status == 403
    assert (await client.post(f"{BASE}/comments/{made['id']}/delete-entry", json={"index": 1})).status == 403
    assert (await client.delete(f"{BASE}/comments/{made['id']}")).status == 403
    await client.post(f"{BASE}/comments/{made['id']}/reply", json={"text": "Mine."})
    assert (await client.post(f"{BASE}/comments/{made['id']}/edit", json={"index": 2, "text": "Mine, better."})).status == 200
    mine = await (await client.post(f"{BASE}/comments", json=COMMENT)).json()
    assert (await client.delete(f"{BASE}/comments/{mine['id']}")).status in (200, 204)


async def test_the_press_line_names_a_teammate_who_pressed(shared, who) -> None:
    client, server, _ = shared
    who["uid"] = MATE
    press = (await (await client.post("/review-request")).json())["calls"]
    assert server._review_line(press).endswith(" -- pressed by mate")
    who["uid"] = OWNER
    press = (await (await client.post("/review-request")).json())["calls"]
    assert "pressed by" not in server._review_line(press)


async def test_removal_from_share_closes_the_open_page(shared, who) -> None:
    client, server, folder = shared
    who["uid"] = MATE
    ws = await client.ws_connect("/ws")
    await ws.receive_json()
    project(folder, "share: []\n")
    await server.apply_config()
    await closes(ws)
    assert (await client.get(f"{BASE}/comments")).status == 403


async def test_sharing_turned_on_closes_the_pages_opened_before(tmp_path: Path, who) -> None:
    config = project(tmp_path, "")
    client, server = await started(config)
    try:
        who["uid"] = STRANGER
        ws = await client.ws_connect("/ws")
        await ws.receive_json()
        project(tmp_path, "share: [mate]\n")
        await server.apply_config()
        await closes(ws)
    finally:
        await client.close()


async def test_the_page_token_is_not_asked_for_on_a_shared_page(tmp_path: Path, who, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home"))
    client, _ = await started(project(tmp_path, "share: [mate]\npage_token: true\n"))
    try:
        who["uid"] = MATE
        assert (await client.get(f"{BASE}/comments")).status == 200
    finally:
        await client.close()


async def test_the_owner_shares_from_the_page_keeping_the_rest_of_the_configuration(shared, who, monkeypatch) -> None:
    client, _, folder = shared
    config = folder / ".html-mcp-web.yaml"
    config.write_text("# my slides\n" + config.read_text(encoding="utf-8"), encoding="utf-8", newline="")
    monkeypatch.setattr(accounts, "people", lambda owner, shared, proc=None: [
        {"name": "mate", "online": True, "tools": False, "shared": True}])
    who["uid"] = OWNER
    assert (await (await client.get("/share/accounts")).json())[0]["name"] == "mate"
    answer = await client.post("/share", json={"accounts": ["mate", "stranger"]})
    assert answer.status == 200 and (await answer.json())["share"] == ["mate", "stranger"]
    assert config.read_text(encoding="utf-8").startswith("# my slides\n")
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["share"] == ["mate", "stranger"]
    assert (await client.post("/share", json={})).status == 400
    who["uid"] = STRANGER
    assert (await client.get(f"{BASE}/comments")).status == 200


def test_the_agent_reads_who_wrote_each_entry() -> None:
    from html_mcp_web.comments import ThreadEntry

    assert ThreadEntry(author="human", at="2026-12-11T10:00:00+00:00", text="Why?", account="mate").to_dict()["account"] == "mate"
    assert "account" not in ThreadEntry(author="agent", at="2026-12-11T10:00:00+00:00", text="Because.").to_dict()


def test_config_shares_the_page_from_the_command_line(tmp_path: Path, monkeypatch, capsys) -> None:
    import getpass

    from html_mcp_web.cli import main

    project(tmp_path, "")
    monkeypatch.chdir(tmp_path)
    me = getpass.getuser()
    assert main(["config", "share", me]) == 0
    assert yaml.safe_load((tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8"))["share"] == [me]
    with pytest.raises(ValueError, match="no account no-such-account-here"):
        main(["config", "share", "no-such-account-here"])
