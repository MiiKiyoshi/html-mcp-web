"""Suggestions on a deck edited as a file: a batch of edit_document's operations on a comment thread, the
file untouched until the reviewer applies it."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from html_mcp_web.mcp_client import ProjectBinding  # noqa: E402
from html_mcp_web.mcp_server import create_server  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received_pptx import korean_pptx  # noqa: E402
from tests.test_comment_panel_browser import wait_until  # noqa: E402
from tests.test_mcp_server import available_port  # noqa: E402
from tests.test_native_browser import received  # noqa: E402
from tests.test_native_mcp import LETTER, answer, asked, tool  # noqa: E402
from tests.test_native_pptx_browser import Deck, words_of  # noqa: E402

pytestmark = needs_editors
OPS = [{"op": "set_cell", "cell": "s4.sh1.r3.c0", "text": "장비"},
       {"op": "replace_text", "block": "s1.sh0.p0", "find": "보고", "with": "계획"},
       {"op": "move_slide", "slide": "s6", "after": "s2"}]
CHANGES = [{"old": "장비비", "new": "장비"}, {"old": "보고", "new": "계획"}, {"old": "", "new": "Move slide: slide 6, after slide 2"}]


@pytest.fixture
def deck(tmp_path: Path):
    """An agent's tools on a deck and a letter, the deck read, and a function that opens a thread on it."""
    port = available_port()
    for data, name in ((korean_pptx(), "Deck.pptx"), (LETTER, "Letter.docx")):
        import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, name, port=port)
    binding = ProjectBinding(tmp_path)
    mcp = create_server(binding)

    def thread(artifact: str = "Deck") -> dict:
        tool(mcp, "guide", artifact=artifact)
        status, said = asked(f"http://127.0.0.1:{port}/artifacts/{artifact}/comments",
                             {"text": "Shorter words, please", "anchor": {"kind": "artifact"}})
        assert status in (200, 201), said
        listed = answer(tool(mcp, "read_comments", artifact=artifact, new=True))["comments"]
        return next(one for one in listed if one["id"] == json.loads(said)["id"])
    try:
        yield mcp, f"http://127.0.0.1:{port}/artifacts/Deck", thread
    finally:
        binding.stop()


def suggest(mcp, thread: dict, ops: list[dict], revision: int, artifact: str = "Deck") -> dict:
    answer(tool(mcp, "write_comments", artifact=artifact, action="suggest", id=thread["id"], rev=thread["rev"],
                text="Shorter", ops=ops, revision=revision))
    return answer(tool(mcp, "read_comments", artifact=artifact, ids=[thread["id"]]))["comments"][0]


def press(base: str, thread: dict, which: str) -> tuple[int, dict]:
    updated = json.loads(asked(f"{base}/comments/{thread['id']}")[1])["updated"]
    status, said = asked(f"{base}/comments/{thread['id']}/{which}-suggestion", {"updated": updated})
    return status, json.loads(said)


def test_a_suggestion_changes_the_deck_once_applied(deck, tmp_path: Path) -> None:
    """Catches: a suggestion written at once; one shown without the text it replaces; its operations written
    otherwise than edit_document writes them, or in more than one step of Undo."""
    mcp, base, open_thread = deck
    revision = answer(tool(mcp, "read_document", artifact="Deck"))["revision"]
    file = tmp_path / "artifacts/Deck/document.pptx"
    before = file.read_bytes()
    thread = suggest(mcp, open_thread(), OPS, revision)
    assert thread["suggestion"] == CHANGES and file.read_bytes() == before
    status, said = press(base, thread, "apply")
    assert status == 200 and "suggestion" not in said
    assert (said["thread"][-1]["text"], said["thread"][-1]["edits"]) == ("Applied suggestion.", ["artifacts/Deck/document.pptx"])
    read = answer(tool(mcp, "read_document", artifact="Deck"))
    # The table's slide is the fifth, now that the sixth stands before it.
    assert read["revision"] == revision + 1 and "계획" in read["text"].splitlines()[1] and "s5.sh1.r3.c0 ¶ 장비\n" in read["text"]
    batch = json.loads(asked(f"{base}/native/revisions")[1])["revisions"][0]["batch"]
    assert asked(f"{base}/native/undo", {"batch": batch})[0] == 200
    assert answer(tool(mcp, "read_document", artifact="Deck"))["text"].count("장비비") == 1


def test_a_suggestion_is_refused_where_the_deck_changed_since(deck) -> None:
    """Catches: a suggestion written over what the reviewer changed after it, or lost with the refusal; one
    refused for a change of another box; its references read in the deck as it is now."""
    mcp, base, open_thread = deck
    first, second = open_thread(), open_thread()
    answer(tool(mcp, "read_document", artifact="Deck"))
    thread = suggest(mcp, first, OPS[:1], 1)
    other = suggest(mcp, second, [{"op": "set_text", "block": "s4.sh0.p0", "text": "새 제목"}], 1)
    answer(tool(mcp, "edit_document", artifact="Deck", revision=1, ops=[
        {"op": "set_cell", "cell": "s4.sh1.r3.c0", "text": "차량"}, {"op": "delete_slide", "slide": "s2"}]))
    status, said = press(base, thread, "apply")
    assert status == 409 and "예산 표" in said["error"] and "changed since" in said["error"], said
    assert answer(tool(mcp, "read_comments", artifact="Deck", ids=[thread["id"]]))["comments"][0]["suggestion"] == CHANGES[:1]
    assert press(base, other, "apply")[0] == 200
    text = answer(tool(mcp, "read_document", artifact="Deck"))["text"]
    assert "차량" in text and "s3.sh0.p0 ¶ [title] 새 제목" in text
    status, said = press(base, thread, "reject")
    assert status == 200 and said["thread"][-1]["text"] == "Rejected suggestion.\n− 장비비\n+ 장비"


@pytest.mark.parametrize(("op", "answered"), [({"op": "delete_slide", "slide": "s4"}, 409),
                                              ({"op": "move_slide", "slide": "s4", "after": "s1"}, 200)])
def test_a_suggestion_on_a_whole_slide_keeps_what_was_written_on_it_since(deck, op: dict, answered: int) -> None:
    """Catches: words written on a slide after its deletion was suggested gone with it, or the slide moved as
    it was before them."""
    mcp, base, open_thread = deck
    answer(tool(mcp, "read_document", artifact="Deck"))
    thread = suggest(mcp, open_thread(), [op], 1)
    answer(tool(mcp, "edit_document", artifact="Deck", revision=1, ops=[
        {"op": "set_cell", "cell": "s4.sh1.r3.c0", "text": "차량"}]))
    status, said = press(base, thread, "apply")
    text = answer(tool(mcp, "read_document", artifact="Deck"))["text"]
    assert status == answered, said
    assert "차량" in text and "장비비" not in text


def test_a_suggestion_that_cannot_be_written_is_told_to_the_agent(deck) -> None:
    """Catches: a suggestion kept that only Apply finds impossible, made on a revision that has passed, or
    put on a Word file, which holds proposals of its own."""
    mcp, _, open_thread = deck
    thread = open_thread()
    answer(tool(mcp, "read_document", artifact="Deck"))
    with pytest.raises(Exception, match="equation"):
        suggest(mcp, thread, [{"op": "set_text", "block": "s12.sh1.p0", "text": "x"}], 1)
    with pytest.raises(Exception, match="takes no 'author'"):
        suggest(mcp, thread, [{**OPS[0], "author": "x"}], 1)
    with pytest.raises(Exception, match="read_document has not given revision 9"):
        suggest(mcp, thread, OPS, 9)
    answer(tool(mcp, "edit_document", artifact="Deck", revision=1, ops=OPS[:1]))
    with pytest.raises(Exception, match="read it again"):
        suggest(mcp, thread, OPS[:1], 1)
    letter = open_thread("Letter")
    revision = answer(tool(mcp, "read_document", artifact="Letter"))["revision"]
    with pytest.raises(Exception, match="edit_document"):
        suggest(mcp, letter, [{"op": "set_text", "block": "p1", "text": "x"}], revision, "Letter")


@needs_browser
def test_the_reviewer_applies_a_suggestion_on_the_card(tmp_path: Path) -> None:
    """Catches: a line that replaces nothing shown as a pair; the words being typed lost to Apply; a refusal
    that does not say why."""
    from html_mcp_web.comments import ArtifactAnchor

    with received(tmp_path, ("Deck.pptx", korean_pptx())) as page:
        store = page.shared.review.artifacts["Deck"].store

        def suggested(ops: list[dict]) -> str:
            comment = store.add(ArtifactAnchor(), "Shorter words, please", "human")
            status, said = asked(f"{page.base}/artifacts/Deck/comments/{comment.id}/suggest", {
                "updated": comment.updated, "text": "Shorter", "ops": ops, "revision": page.revision("Deck")})
            assert status == 200, said
            wait_until(lambda: page.run("return document.querySelector(arguments[0]) !== null", card(comment.id)))
            return comment.id

        def card(id: str) -> str:
            return f'[data-comment-id="{id}"] .cmt-suggestion'

        shown = """return [...document.querySelectorAll(arguments[0] + ' :is(.sugg-old, .sugg-new)')]
          .filter((one) => one.getClientRects().length).map((one) => one.innerText.replace(/\\s+/g, ' ').trim())"""
        id = suggested(OPS)
        assert page.run(shown, card(id)) == ["− 장비비", "+ 장비", "− 보고", "+ 계획", "Move slide: slide 6, after slide 2"]
        late = suggested([{"op": "set_text", "block": "s1.sh0.p0", "text": "새 제목"}])
        deck = Deck(page)
        deck.write_after("지역혁신")
        page.type(" 햔귤")
        time.sleep(0.2)
        # What was just typed goes first, and the suggestion is on the same words.
        page.press(card(late) + " .sugg-apply")
        wait_until(lambda: "The file has changed since this was suggested" in (page.run(
            "return document.querySelector(arguments[0])?.innerText ?? ''", card(late))), 60)
        assert "햔귤" in words_of(deck.parts()["ppt/slides/slide1.xml"])
        page.press(card(late) + " .sugg-reject")
        wait_until(lambda: page.run("return document.querySelector(arguments[0]) === null", card(late)))
