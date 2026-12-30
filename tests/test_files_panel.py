"""The page's file panel on a project: the files the page watches, pictures and PDFs listed,
opened and added, renamed, moved and deleted into the trash, while the files the configuration
names keep their names and places, and the page answers only its own pages."""

from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from html_mcp_web.config import ArtifactConfig, Config
from html_mcp_web.server import HtmlReviewServer
from tests.test_server import _symlink

DECK = "<!doctype html><html><head><title>Deck</title></head><body><p>Words.</p></body></html>"
CONTENT = ('<!doctype html><meta charset="utf-8"><title>Deck</title>'
           '<body data-author="A" data-meta="B"><section data-title="One"><p>Words.</p></section></body>')


def project(root: Path) -> None:
    """A project of two artifacts in *root*, one built from its content by a template, with a
    figure, a reference PDF and files that are none of the page's."""
    (root / "talk" / "figures").mkdir(parents=True)
    (root / "talk" / "content.html").write_text(CONTENT, encoding="utf-8")
    # As the template built it.
    (root / "talk" / "slides.html").write_text(DECK, encoding="utf-8")
    (root / "talk" / "figures" / "plot.png").write_bytes(b"png")
    (root / "notes").mkdir()
    (root / "notes" / "page.html").write_text(DECK, encoding="utf-8")
    (root / "references").mkdir()
    (root / "references" / "survey.pdf").write_bytes(b"%PDF-1.4\n")
    (root / "plot.py").write_text("print(1)\n", encoding="utf-8")
    (root / "CLAUDE.md").write_text("Rules.\n", encoding="utf-8")
    (root / ".html-mcp-web.yaml").write_text("artifacts: {}\n", encoding="utf-8")


async def served(config_path: Path) -> TestClient:
    """The project's page, its watch patterns the pages alone, as a configuration may trim them."""
    review = HtmlReviewServer(Config(
        artifacts={"talk": ArtifactConfig(layout="slides", main="talk/slides.html", template="neutral-slides",
                                          content="talk/content.html"),
                   "notes": ArtifactConfig(layout="report", main="notes/page.html")},
        watch=["*.html"], config_path=config_path,
    ))
    app = review.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.fixture
async def files(tmp_path: Path):
    project(tmp_path)
    client = await served(tmp_path / ".html-mcp-web.yaml")
    yield client, tmp_path
    await client.close()


async def listing(client, folder: str = "") -> dict:
    """What the panel lists with every folder open, each folder followed by what it holds."""
    response = await client.get("/files", params={"dir": folder} if folder else {})
    assert response.status == 200
    data = await response.json()
    entries = []
    for entry in data["entries"]:
        entries += [entry, *((await listing(client, entry["path"]))["entries"] if entry["dir"] else [])]
    return {**data, "entries": entries}


async def test_the_panel_lists_the_watched_files_pictures_and_pdfs_and_marks_the_artifacts_files(files) -> None:
    """The pages the watch patterns name, and pictures and PDFs whatever they name, are listed.
    An artifact's files are marked as the page's to open: its edit file in the Source, and the
    file a template builds in the Preview."""
    client, root = files
    (root / ".html-mcp-web" / "kept.html").write_text(DECK, encoding="utf-8")
    data = await listing(client)
    entries = {entry["path"]: entry for entry in data["entries"]}
    assert set(entries) == {"notes", "notes/page.html", "references", "references/survey.pdf", "talk",
                            "talk/content.html", "talk/figures", "talk/figures/plot.png", "talk/slides.html"}
    assert [path for path, entry in entries.items() if entry.get("source")] == [
        "notes/page.html", "talk/content.html", "talk/slides.html"]
    assert data["trash"] == ".html-mcp-web/trash" and data["rename_off"] is None


async def test_a_picture_and_a_pdf_open_in_the_page_and_a_page_of_html_is_downloaded(files) -> None:
    client, _ = files
    for path, kind in (("talk/figures/plot.png", "image/png"), ("references/survey.pdf", "application/pdf")):
        response = await client.get("/files/raw", params={"path": path})
        assert response.status == 200 and response.headers["Content-Type"] == kind
        assert response.headers["Content-Disposition"].startswith("inline")
    # Shown in the page, a page of HTML would run as the review page's own.
    response = await client.get("/files/raw", params={"path": "notes/page.html"})
    assert response.headers["Content-Disposition"].startswith("attachment")
    for path in ("plot.py", "CLAUDE.md", ".html-mcp-web.yaml"):
        assert (await client.get("/files/raw", params={"path": path})).status == 403


async def test_the_files_the_configuration_names_keep_their_names_and_places(files) -> None:
    client, root = files
    for path in ("talk/slides.html", "talk/content.html", "talk", "notes/page.html"):
        response = await client.post("/files/delete", json={"path": path})
        assert response.status == 409
        assert "so it is not deleted" in await response.text()
    response = await client.post("/files/delete", json={"path": "talk"})
    assert await response.text() == ("talk holds talk/slides.html, the file the artifact talk shows, "
                                     "so it is not deleted")
    response = await client.post("/files/rename", json={"from": "talk", "to": "talks/autumn"})
    assert response.status == 409
    assert await response.text() == ("talk/slides.html is the file the artifact talk shows, and .html-mcp-web.yaml "
                                     "names it there, so it is not moved or renamed")
    response = await client.post("/files/rename", json={"from": "talk/content.html", "to": "talk/old.html"})
    assert response.status == 409 and "the content the artifact talk is built from" in await response.text()
    assert (root / "talk" / "slides.html").is_file() and (root / "talk" / "content.html").is_file()


async def test_other_files_are_added_renamed_moved_and_deleted_into_the_trash(files) -> None:
    client, root = files
    form = aiohttp.FormData()
    form.add_field("dir", "talk/figures")
    for name, data in (("chart.svg", b"<svg/>"), ("make.py", b"print(1)")):
        form.add_field("path", name)
        form.add_field("file", data, filename=name)
    response = await client.post("/files/upload", data=form)
    assert await response.json() == {"saved": ["talk/figures/chart.svg"], "skipped": ["talk/figures/make.py"]}
    assert not (root / "talk" / "figures" / "make.py").exists()
    response = await client.post("/files/rename", json={"from": "talk/figures/plot.png", "to": "notes/plot.png"})
    assert response.status == 200 and (root / "notes" / "plot.png").is_file()
    response = await client.post("/files/new", json={"path": "references/reading", "dir": True})
    assert response.status == 200 and (root / "references" / "reading").is_dir()
    response = await client.post("/files/delete", json={"path": "references/survey.pdf"})
    kept = root / (await response.json())["trash"]
    assert kept.read_bytes() == b"%PDF-1.4\n" and kept.is_relative_to(root / ".html-mcp-web" / "trash")
    # What is in the trash is none of the project's files.
    assert "references/survey.pdf" not in {entry["path"] for entry in (await listing(client))["entries"]}


async def test_the_page_answers_only_its_own_pages_at_localhost(files) -> None:
    """Another site open in the browser cannot act through the page: what its page sends
    carries its origin and is turned away, and so is a request addressed by another name, as
    from a site that points its name at this machine. The page's own requests, at any of this
    machine's names, and a tool's, with no origin, are answered."""
    client, root = files
    port = client.server.port
    for headers in ({"Origin": "https://example.com"}, {"Origin": "null"}, {"Host": f"example.com:{port}"}):
        response = await client.post("/files/delete", json={"path": "talk/figures/plot.png"}, headers=headers)
        assert response.status == 403
    assert (root / "talk" / "figures" / "plot.png").is_file()
    assert (await client.get("/state", headers={"Host": f"localhost:{port}",
                                                "Origin": f"http://localhost:{port}"})).status == 200
    response = await client.post("/files/delete", json={"path": "talk/figures/plot.png"},
                                 headers={"Origin": f"http://127.0.0.1:{port}"})
    assert response.status == 200 and not (root / "talk" / "figures" / "plot.png").exists()


async def test_a_project_opened_through_a_link_keeps_its_named_files(tmp_path: Path) -> None:
    """A project reached through a link to its folder names its files as the configuration
    writes them, so they keep their names and places there too."""
    project(tmp_path / "real")
    _symlink(tmp_path / "linked", tmp_path / "real", target_is_directory=True)
    client = await served(tmp_path / "linked" / ".html-mcp-web.yaml")
    try:
        response = await client.post("/files/delete", json={"path": "talk/content.html"})
        assert response.status == 409
        entries = {entry["path"]: entry for entry in (await listing(client))["entries"]}
        assert entries["talk/content.html"]["source"] is True
    finally:
        await client.close()
