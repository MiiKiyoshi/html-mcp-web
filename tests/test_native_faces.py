"""The Read page of a file made from a page keeps the page's look (native/faces.py): the deck's own faces,
and in a document every line where it stood."""
from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest

pytest.importorskip("hwpx")
pytest.importorskip("pptx")
pytest.importorskip("fontTools")

from fontTools.ttLib import TTFont  # noqa: E402

from html_mcp_web.native.projection import write_projection  # noqa: E402
from html_mcp_web.pptx_export import export_pptx  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.test_comment_panel_browser import wait_until  # noqa: E402
from tests.test_native_made_browser import project  # noqa: E402

DEJAVU = Path("/usr/share/fonts/truetype/dejavu")
MEMO = """<!doctype html>
<html>
<meta charset="utf-8">
<title>Room booking</title>
<body data-lang="ko">
<header><p>The rooms of the house</p></header>
<h1>Room booking</h1>
<p>Alpha words stand here, and enough of them follow that the paragraph is set in more than one line of
the page, with the last word of each line where the face of the page puts it and no other face would.</p>
<h2>What to do</h2>
<ol><li>Book the large room by noon.<ol><li>Ask at the desk for the key of the large room, which is kept in
the drawer under the window, and sign for it.</li></ol></li><li>Bring the long cable along.</li></ol>
<ul><li>A lamp, asked for with <code>lamp --two</code></li></ul>
<p>방을 예약하는 방법을 적습니다. 열쇠는 창문 아래 서랍에 있고, 가져갈 때 이름을 적습니다.</p>
<hr class="page-break">
<h2>After the break</h2>
<table><tr><th>Room</th><th>Seats</th></tr><tr><td>Large</td><td>40</td></tr></table>
<p>Beta words stand here.</p>
<footer><p>Page <span class="page-number"></span></p></footer>
</body>
</html>
"""
#: Each letter of every page's text but a table's: its page, itself, family, left and top.
LETTERS = r"""const doc = document.querySelector('#artifact-frame').contentDocument, letters = [];
doc.querySelectorAll('section.page').forEach((page, number) => {
  const own = page.getBoundingClientRect(), nodes = doc.createTreeWalker(page, NodeFilter.SHOW_TEXT);
  for (let node = nodes.nextNode(); node; node = nodes.nextNode()) {
    if (node.parentElement.closest('[data-label], table, script, style')) continue;
    for (const letter of node.data.matchAll(/\S/gu)) {
      const range = doc.createRange(); range.setStart(node, letter.index); range.setEnd(node, letter.index + letter[0].length);
      const box = range.getBoundingClientRect();
      letters.push([number + 1, letter[0], getComputedStyle(node.parentElement).fontFamily.split(',')[0],
                  box.left - own.left, box.top - own.top]);
    }
  }
});
return letters"""

FACES_IN = """const doc = document.querySelector('#artifact-frame').contentDocument;
return doc.readyState === 'complete' && doc.fonts.status === 'loaded'"""


@needs_browser
@needs_editors
@pytest.mark.parametrize(("choice", "lang"), [("Word", "ko"), ("Hangul", "ko"), ("Word", "en"), ("Hangul", "en")])
def test_a_documents_lines_stay_where_they_stood(tmp_path: Path, choice: str, lang: str, monkeypatch) -> None:
    """Catches: the whole document in one family, whose widths break the lines elsewhere; a small line as
    high as the text's; a list's text moved by its label, out of the margin; a page break or a page's
    number that the page no longer follows; an English page set as a Korean one for the Korean in it."""
    monkeypatch.setattr("tests.test_native_made_browser.MEMO", MEMO.replace('data-lang="ko"', f'data-lang="{lang}"'))
    with project(tmp_path, "document") as page:
        wait_until(lambda: page.run(FACES_IN))
        before = page.run(LETTERS)
        assert before[0][0] == 1 and before[-1][0] == 2 and any(letter[1] == "2" for letter in before)
        page.first_edit(choice)
        page.choose("Read")
        wait_until(lambda: page.run("return document.querySelector('#artifact-frame').contentDocument"
                                    "?.querySelector('[data-src]') !== null"), 60)
        wait_until(lambda: page.run(FACES_IN))
        after = page.run(LETTERS)
        assert [letter[:3] for letter in after] == [letter[:3] for letter in before]
        # Code stood in a chip of its own, and Hangul sets a table without the space before it.
        moved = [(old[1], new[3] - old[3], new[4] - old[4]) for old, new in zip(before, after) if "Mono" not in old[2]
                 if abs(new[3] - old[3]) > 1.5 or abs(new[4] - old[4]) > (9 if old[0] == 2 else 1.5)]
        assert moved == [], moved


@needs_browser
@needs_editors
@pytest.mark.skipif(not (DEJAVU / "DejaVuSans.ttf").is_file(), reason="a static TrueType face is required")
def test_a_deck_is_read_in_the_face_it_carries(tmp_path: Path) -> None:
    """Catches: a made deck drawn in the editors' own faces, or its notes in the document template's; and a
    received deck, which keeps the drawing it had, drawn otherwise."""
    from tests.test_pptx_export import deck

    html, skin = deck(tmp_path), tmp_path / "skin"
    (skin / "fonts").mkdir(parents=True)
    shutil.copy(DEJAVU / "DejaVuSans.ttf", skin / "fonts")
    shutil.copy(DEJAVU / "DejaVuSans-Bold.ttf", skin / "fonts")
    (skin / "skin.css").write_text("", "utf-8")
    (skin / "skin.json").write_text(json.dumps({"pptx": {"fonts": {
        "family": "DejaVu Sans", "regular": "fonts/DejaVuSans.ttf", "bold": "fonts/DejaVuSans-Bold.ttf"}}}), "utf-8")
    export_pptx(html.as_uri(), tmp_path / "deck.pptx", tmp_path, skin)
    data = (tmp_path / "deck.pptx").read_bytes()

    def faces(made: bool) -> tuple[set[str], str]:
        folder = tmp_path / f"made-{made}"
        folder.mkdir()
        assert write_projection(folder, data, "Deck", made=made) is not None
        names = {TTFont(io.BytesIO(file.read_bytes()))["name"].getDebugName(4) for file in (folder / "media").glob("*.woff2")}
        return names, (folder / "content.html").read_text("utf-8")

    names, content = faces(True)
    assert {"DejaVu Sans", "DejaVu Sans Bold"} <= names and '--sans-face: "deck-notes"' in content
    assert "height: 164px; word-break: keep-all" in content
    names, content = faces(False)
    assert not any((name or "").startswith("DejaVu") for name in names) and "deck-notes" not in content


@needs_browser
@needs_editors
@pytest.mark.timeout(300)  # two projects, each opened in the editor
@pytest.mark.parametrize("choice", ["Word", "Hangul"])
def test_blocks_the_agent_puts_in_are_read_in_the_pages_look(tmp_path: Path, choice: str, monkeypatch) -> None:
    """Catches: new blocks drawn in another face, or their lines broken elsewhere, than in a page that had
    them from the start; the look of the rest gone with them."""
    from tests.test_native_browser import batch

    start, end = MEMO.index("<h2>What to do"), MEMO.index("<hr class")
    figure = '<figure><img src="{}bars.svg" style="width: 60mm"><figcaption>Two bars</figcaption></figure>\n'
    letters = {}
    for name, memo in (("whole", MEMO[:end] + figure.format("") + MEMO[end:]), ("put", MEMO[:start] + MEMO[end:])):
        monkeypatch.setattr("tests.test_native_made_browser.MEMO", memo)
        root = tmp_path / name
        (root / "artifacts/Talk").mkdir(parents=True)
        for place in (root, root / "artifacts/Talk"):
            (place / "bars.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 40">'
                                            '<rect width="80" height="40" fill="#0a7"/></svg>', "utf-8")
        with project(root, "document") as page:
            page.first_edit(choice)
            if name == "put":
                with page.reloading():
                    batch(page, [{"op": "insert_blocks", "after": "b1", "html": MEMO[start:end] + figure.format("")}], "Talk")
            page.choose("Read")
            wait_until(lambda: page.run("return document.querySelector('#artifact-frame').contentDocument"
                                        "?.querySelector('[data-src] img, img[data-src], img') !== null"), 60)
            wait_until(lambda: page.run(FACES_IN))
            letters[name] = page.run(LETTERS)
    assert [one[:3] for one in letters["put"]] == [one[:3] for one in letters["whole"]]
    moved = [(old, new) for old, new in zip(letters["whole"], letters["put"])
             if abs(new[3] - old[3]) > 1.5 or abs(new[4] - old[4]) > 1.5]
    assert moved == [], moved[:5]
