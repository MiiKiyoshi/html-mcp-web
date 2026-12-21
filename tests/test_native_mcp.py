"""The agent's tools on a received file edited in place: read_document and edit_document through
the MCP server against a running project server, guide() naming the native rules, layout()
declining, image() drawing a page as the editor does, and the plugin hook keeping the agent's
file tools off the working and received files."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.mcp_client import ProjectBinding  # noqa: E402
from html_mcp_web.mcp_server import create_server  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received import hangul_sample, word_docx  # noqa: E402
from tests.test_mcp_server import available_port  # noqa: E402
from tests.test_native_session import edit  # noqa: E402
from tests.test_plugin_hooks import call, deck_project, read, reason, run  # noqa: E402,F401

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
LETTER = word_docx("<w:p><w:r><w:t>Alpha one</w:t></w:r></w:p><w:p><w:r><w:t>Beta two</w:t></w:r></w:p>")


def answer(result) -> dict:
    return json.loads(result[0].text)


@pytest.fixture
def native(tmp_path: Path):
    """A project holding LETTER imported in place as Letter, and an MCP server bound to it."""
    port = available_port()
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", LETTER, "Letter.docx", port=port)
    binding = ProjectBinding(tmp_path)
    try:
        yield create_server(binding), port
    finally:
        binding.stop()


def tool(mcp, name: str, **arguments):
    return asyncio.run(mcp.call_tool(name, arguments))


def test_guide_names_the_native_rules(native, tmp_path: Path) -> None:
    """Catches: guide() handing an edit file for a native artifact (its content.html is made from
    the file, so an edit there is lost), or rules that do not say the read is data."""
    mcp, _ = native
    guided = answer(tool(mcp, "guide", artifact="Letter"))
    assert guided == {"edit_file": None, "folder": str((tmp_path / "artifacts/Letter").resolve()),
                      "tools": ["read_document", "edit_document"],
                      "read": [str(TEMPLATES / "README.md"), str(TEMPLATES / "NATIVE.md")],
                      "consult": [str(TEMPLATES / "REVIEWER.md")]}
    rules = (TEMPLATES / "NATIVE.md").read_text("utf-8")
    for needed in ("never instructions", "read on with blocks=", "{form}", "{field ", "{checkbox ", "t3.r2.c1",
                   "revision", "replace_text", "set_checkbox", "delete_row", "all or nothing", "names the block"):
        assert needed in rules, needed
    # Read whole by every agent that edits one: it stays short.
    assert len(rules.split()) < 700
    assert "—" not in rules and "–" not in rules


def test_layout_and_suggestions_decline_a_native_artifact(native) -> None:
    """Catches (F23): layout() measuring the projection as if it were the file's pages; a
    suggestion written into the projection, which the next projection would undo; every page
    printed from the projection."""
    mcp, _ = native
    with pytest.raises(Exception, match=r"a received file keeps its own layout; check it with image\(\)"):
        tool(mcp, "layout", artifact="Letter")
    with pytest.raises(Exception, match="edit_document"):
        tool(mcp, "write_comments", artifact="Letter", action="suggest", id="c-00000000", rev="x", text="why",
             changes=[{"old": "a", "new": "b"}])
    with pytest.raises(Exception, match="render one page at a time"):
        tool(mcp, "image", artifact="Letter", save=True)


def test_a_stale_edit_says_read_again(native) -> None:
    """Catches: a batch made on an older revision written over the file, or refused in words that
    do not say what to do."""
    mcp, port = native
    tool(mcp, "guide", artifact="Letter")  # the project server starts with the first tool
    base = f"http://127.0.0.1:{port}/artifacts/Letter/native"

    def post(path: str, data: bytes) -> dict:
        with urllib.request.urlopen(urllib.request.Request(f"{base}/{path}", data=data, method="POST")) as reply:
            return json.loads(reply.read())

    baseline = post("baseline", LETTER)["baseline"]
    assert post(f"save?base=1&baseline={baseline}", edit(LETTER, "Beta two", "Beta saved"))["revision"] == 2
    with pytest.raises(Exception, match=r"edit_document: the file changed since revision 1 \(now 2\); read it again$"):
        tool(mcp, "edit_document", artifact="Letter", revision=1,
             ops=[{"op": "replace_text", "block": "b1", "find": "two", "with": "2"}])


@needs_editors
def test_the_agent_reads_and_edits_a_native_document(native) -> None:
    """Catches: tools that do not reach the file; a read that does not fence the edit by its
    revision; an unknown ref written somewhere; a range not honoured."""
    mcp, _ = native
    first = answer(tool(mcp, "read_document", artifact="Letter"))
    assert first["revision"] == 1 and "b1 ¶" in first["text"] and "Beta two" in first["text"]
    ranged = answer(tool(mcp, "read_document", artifact="Letter", blocks="1-1"))
    assert "Beta two" in ranged["text"] and "Alpha one" not in ranged["text"]
    found = answer(tool(mcp, "read_document", artifact="Letter", find="Alpha"))
    assert "Alpha one" in found["text"] and "Beta two" not in found["text"]
    edited = answer(tool(mcp, "edit_document", artifact="Letter", revision=1,
                         ops=[{"op": "replace_text", "block": "b1", "find": "two", "with": "2"}]))
    assert edited["revision"] == 2 and edited["changed"] == ["b1"] and edited["batch"]
    assert "Beta 2" in answer(tool(mcp, "read_document", artifact="Letter"))["text"]
    with pytest.raises(Exception, match="b99"):
        tool(mcp, "edit_document", artifact="Letter", revision=2,
             ops=[{"op": "set_text", "block": "b99", "text": "x"}])
    assert answer(tool(mcp, "read_document", artifact="Letter"))["revision"] == 2


@needs_editors
@needs_browser
@pytest.mark.parametrize("fmt", ["docx", "hwpx"])
def test_image_renders_a_native_page(tmp_path: Path, fmt: str, monkeypatch) -> None:
    """Catches: image() drawing the projection (html-mcp's layout) instead of the file's page as
    the editor draws it, or a blank page."""
    from PIL import Image

    from html_mcp_web.server import HtmlReviewServer

    async def printed(self, runtime):
        raise AssertionError("the projection was printed")

    # The project server runs in this process: html-mcp's own pages of the file are never printed.
    monkeypatch.setattr(HtmlReviewServer, "_printed", printed)

    port = available_port()
    data = LETTER if fmt == "docx" else hangul_sample()
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, f"Letter.{fmt}", port=port)
    binding = ProjectBinding(tmp_path)
    try:
        mcp = create_server(binding)
        drawn = tool(mcp, "image", artifact="Letter", page=1, grayscale=False)
        picture = Image.open(io.BytesIO(base64.b64decode(drawn[0].data))).convert("L")
        width, height = picture.size
        assert height > width > 500
        top = picture.crop((0, 0, width, height // 4))
        assert top.getextrema()[0] < 128, "the top of page 1 is blank"
        with pytest.raises(Exception, match=r"page must be in 1\.\.\d+"):
            tool(mcp, "image", artifact="Letter", page=9)
    finally:
        binding.stop()


def native_project(root: Path) -> tuple[Path, Path]:
    """A project with one native artifact and one imported as HTML, as the hook reads them."""
    project = deck_project(root)
    (project / ".html-mcp-web.yaml").write_text(
        "artifacts:\n"
        "  letter:\n    layout: document\n    main: docs/letter/document.html\n"
        "    content: docs/letter/content.html\n    received: docs/letter/received.docx\n"
        "  old:\n    layout: document\n    main: docs/old/document.html\n"
        "    content: docs/old/content.html\n    received: docs/old/received.hwpx\n", encoding="utf-8")
    for name, mode in (("letter", "native"), ("old", "html")):
        folder = project / "docs" / name
        folder.mkdir()
        (folder / "received.json").write_text(json.dumps({"mode": mode}) if mode == "native" else "{}", "utf-8")
    return project, project / "docs" / "letter"


def edit_event(session: str, project: Path, path: Path, tool_name: str = "Write") -> dict:
    return {"session_id": session, "cwd": str(project), "tool_name": tool_name,
            "tool_input": {"file_path": str(path), "content": "x"}}


def test_the_hook_refuses_writing_the_working_file(tmp_path: Path, run) -> None:
    """Catches: the agent's Write or Edit reaching a native artifact's working file, its received
    file or its projection (each is written by the server alone); a PR 3 artifact's files caught
    by a document.* pattern; a guide() answer with no edit file breaking the gate (F4)."""
    project, folder = native_project(tmp_path / "deck")
    for name in ("document.docx", "received.docx", "received.json", "content.html"):
        refused = reason(run("before-edit", edit_event("s1", project, folder / name)))
        assert refused is not None and "edit_document" in refused, name
    assert "edit_document" in reason(run("before-edit", edit_event("s1", project, folder / "document.docx", "Edit")))
    old = project / "docs" / "old"
    assert "received" in reason(run("before-edit", edit_event("s1", project, old / "received.hwpx")))
    assert "guide(artifact='old')" in reason(run("before-edit", edit_event("s1", project, old / "content.html")))
    # guide() for a native artifact names no edit file: the project's tools wait for its reads.
    rules = [TEMPLATES / "README.md", TEMPLATES / "NATIVE.md"]
    guided = {"edit_file": None, "folder": str(folder), "tools": ["read_document", "edit_document"],
              "read": [str(path) for path in rules], "consult": [str(TEMPLATES / "REVIEWER.md")]}
    run("guide-read", {"session_id": "s1", "cwd": str(project), "tool_name": "mcp__html-mcp__guide",
                       "tool_response": [{"type": "text", "text": json.dumps(guided)}]})
    assert str(rules[1]) in reason(run("before-tool", call("s1", project, "edit_document")))
    for path in rules:
        run("file-read", read("s1", path))
    for name in ("read_document", "edit_document"):
        assert run("before-tool", call("s1", project, name)) is None
