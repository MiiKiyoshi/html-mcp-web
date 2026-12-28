"""A received PowerPoint file in its editor on the review page, in a browser: the owner's typing and
dragging and the agent's batches in one file, a save the server refuses, comments on a slide's words
and in the file, a slide deleted and brought back, and a deck of tens of megabytes."""
from __future__ import annotations

import base64
import io
import random
import time
from pathlib import Path

import pytest

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from lxml import etree  # noqa: E402

from tests.chrome import MOD, SHIFT, not_in_safari  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_editors  # noqa: E402
from tests.received_pptx import commented, korean_pptx, parts_of, picture, shape, tag  # noqa: E402
from tests.test_comment_panel_browser import wait_until  # noqa: E402
from tests.test_native_browser import BAND, HELD, INNER, Page, batch, received  # noqa: E402
from tests.test_native_comments_browser import SELECTED, keys  # noqa: E402
from tests.test_native_pptx_host import with_svg  # noqa: E402

pytestmark = [needs_browser, needs_editors]
END, UP = "\ue010", "\ue013"
SLIDE = "ppt/slides/slide{}.xml".format
SHOWN = INNER + "return inner.document.querySelector('.pptx-surface__slide')?.textContent ?? ''"
# The middle of the smallest piece of the slide's text holding the words, on the page's screen.
WORDS = INNER + """const [words] = arguments;
  const piece = [...inner.document.querySelectorAll('.pptx-surface__slide :is(text, tspan)')]
    .filter((one) => one.textContent.includes(words)).at(-1);
  if (!piece) return null;
  const [box, frame] = [piece, inner.frameElement].map((one) => one.getBoundingClientRect());
  return {x: frame.left + box.left + box.width / 2, y: frame.top + box.top + box.height / 2};"""
# The same of what a selector finds on the slide.
PART = INNER + """const part = inner.document.querySelector(arguments[0]);
  if (!part) return null;
  part.scrollIntoView({block: 'nearest'});
  const [box, frame] = [part, inner.frameElement].map((one) => one.getBoundingClientRect());
  return {x: frame.left + box.left + box.width / 2, y: frame.top + box.top + box.height / 2};"""


class Deck:
    """The page with the deck open in its editor."""

    def __init__(self, page: Page):
        self.page = page

    def press_at(self, place: dict, times: int = 1) -> None:
        pointer = self.page.browser.actions("pointer", "mouse", {"pointerType": "mouse"}).pointer_move(place["x"], place["y"])
        for _ in range(times):
            pointer = pointer.pause(40).pointer_down().pause(40).pointer_up()
        pointer.perform()
        time.sleep(0.3)

    def slides(self) -> int:
        return self.page.run(INNER + "return inner.document.querySelectorAll('.pptx-rail__item').length")

    def turn_to(self, number: int, words: str) -> None:
        def turned() -> bool:
            # The list moves under the pointer while its small slides are still being drawn.
            place = self.page.run(PART, f".pptx-rail__item[data-index='{number - 1}']")
            if place is not None:
                self.press_at(place)
            return words in self.page.run(SHOWN)
        wait_until(turned)

    def write_after(self, words: str) -> None:
        """The caret at the end of the line that holds *words*."""
        self.press_at(wait_until(lambda: self.page.run(WORDS, words)), 2)
        keys(self.page, END)

    def parts(self) -> dict[str, bytes]:
        return parts_of(self.page.file("Deck"))

    def saved(self, revision: int) -> None:
        wait_until(lambda: self.page.revision("Deck") >= revision and self.page.status() == "Saved" and not self.page.run(HELD), 40)


def differing(before: dict[str, bytes], after: dict[str, bytes]) -> set[str]:
    return {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}


def words_of(part: bytes) -> str:
    return "".join(etree.fromstring(part).itertext(tag("a:t")))


def test_a_deck_is_edited_by_both(tmp_path: Path) -> None:
    """Catches: a deck its own editor never gets; the agent's batch without what was just typed, or not
    shown; keys after it that go nowhere, though the caret's text box is as it was."""
    data = korean_pptx()
    with received(tmp_path, ("Deck.pptx", data)) as page:
        deck = Deck(page)
        assert "지역혁신 연구사업 보고" in page.run(SHOWN) and page.revision("Deck") == 1
        deck.write_after("지역혁신")
        page.type(" 햔귤")
        with page.reloading():
            answer = batch(page, [{"op": "set_cell", "cell": "s4.sh1.r3.c0", "text": "장비"}], "Deck")
        assert answer["revision"] == 3, answer  # the typed words went first
        assert page.run("return document.querySelector('#native-batch p').textContent") == "The agent changed slide 4."
        after = deck.parts()
        assert differing(parts_of(data), after) == {SLIDE(1), SLIDE(4)}
        assert "지역혁신 연구사업 보고 햔귤" in words_of(after[SLIDE(1)]) and "장비" in words_of(after[SLIDE(4)])
        assert "햔귤" in page.run(SHOWN)
        # The owner goes on where they were, without a click.
        wait_until(lambda: page.run(INNER + "return inner.document.hasFocus() && inner.document.activeElement !== inner.document.body"), 5)
        page.type("갹")
        deck.saved(4)
        assert "지역혁신 연구사업 보고 햔귤갹" in words_of(deck.parts()[SLIDE(1)])
        deck.turn_to(4, "예산 표")
        assert "장비비" not in page.run(SHOWN) and "장비" in page.run(SHOWN)
        assert page.run(BAND) == ""
        page.browser.assert_quiet_console()


def test_keys_after_the_agents_edit_go_only_where_they_were_meant(tmp_path: Path) -> None:
    """Catches: letters typed on in a text box the agent has rewritten, or in a reply beside the editor,
    written into the deck where the opened file put the focus."""
    with received(tmp_path, ("Deck.pptx", korean_pptx())) as page:
        deck = Deck(page)
        deck.write_after("지역혁신")
        with page.reloading():
            batch(page, [{"op": "set_text", "block": "s1.sh0.p0", "text": "새 제목"}], "Deck")
        page.type("가")
        time.sleep(3)
        assert page.revision("Deck") == 2 and page.status() == "Saved"
        deck.write_after("연구개발팀")
        page.run("""const box = document.createElement('textarea'); box.id = 'reply';
          box.style.cssText = 'position:fixed;right:20px;bottom:60px;z-index:99';
          document.body.append(box)""")
        page.press("#reply")
        page.type("on")
        with page.reloading():
            batch(page, [{"op": "set_cell", "cell": "s4.sh1.r3.c0", "text": "장비"}], "Deck")
        page.browser.actions("key", "keyboard").key_down("e").key_up("e").perform()
        time.sleep(3)
        assert page.run("return [document.activeElement.id, document.querySelector('#reply').value]") == ["reply", "one"]
        assert page.revision("Deck") == 3


def test_typing_goes_on_in_a_box_whose_number_another_slide_has(tmp_path: Path) -> None:
    """Shapes are numbered anew on each slide. Catches: the caret looked for on the first slide that has
    the number, and lost after the agent's edit."""
    with received(tmp_path, ("Deck.pptx", korean_pptx())) as page:
        deck = Deck(page)
        deck.turn_to(2, "추진 계획")
        deck.write_after("검토한다")
        page.type("갹")
        deck.saved(2)
        with page.reloading():
            batch(page, [{"op": "set_cell", "cell": "s4.sh1.r3.c0", "text": "장비"}], "Deck")
        assert "추진 계획" in page.run(SHOWN)
        wait_until(lambda: page.run(INNER + "return inner.document.hasFocus() && inner.document.activeElement !== inner.document.body"), 5)
        page.type("댝")
        deck.saved(4)
        assert "검토한다갹댝" in words_of(deck.parts()[SLIDE(2)])


def test_the_keys_rest_while_the_agent_edits_a_deck(tmp_path: Path) -> None:
    """Catches: keys that still reach the caret's text box while the agent edits, or go without a word
    over the slide that says why."""
    with received(tmp_path, ("Deck.pptx", korean_pptx())) as page:
        deck = Deck(page)
        deck.write_after("지역혁신")
        page.type("갹")
        deck.saved(2)
        page.on_server(page.coordinator("Deck").broadcast({"type": "native-lock", "alias": "Deck"}))
        wait_until(lambda: page.run(HELD) == "The agent is editing…")
        assert page.run("return document.querySelector('#native-hold').checkVisibility()")
        page.type("냑")
        time.sleep(2.5)
        assert page.revision("Deck") == 2 and "냑" not in page.run(SHOWN)
        page.on_server(page.coordinator("Deck").broadcast({"type": "native-unlock", "alias": "Deck"}))
        wait_until(lambda: page.run(HELD) == "")
        wait_until(lambda: page.run(INNER + "return inner.document.activeElement !== inner.document.body"))
        page.type("댝")
        deck.saved(3)
        assert "보고갹댝" in words_of(deck.parts()[SLIDE(1)])


def test_a_dragged_box_is_saved(tmp_path: Path) -> None:
    data = korean_pptx()
    with received(tmp_path, ("Deck.pptx", data)) as page:
        deck = Deck(page)
        deck.turn_to(7, "현장 사진")
        start = wait_until(lambda: page.run(PART, ".pptx-surface__slide [data-kind=picture]"))
        pointer = page.browser.actions("pointer", "mouse", {"pointerType": "mouse"}).pointer_move(start["x"], start["y"]).pointer_down()
        for step in (10, 30, 60, 80):
            pointer = pointer.pause(40).pointer_move(start["x"] + step, start["y"] + step // 2)
        pointer.pause(100).pointer_up().perform()
        deck.saved(2)
        before, after = parts_of(data), deck.parts()
        assert differing(before, after) == {SLIDE(7)}

        def places(part: bytes) -> dict:
            root = etree.fromstring(part)
            return {one.get("id"): etree.tostring(shape(root, int(one.get("id"))).find(f".//{tag('a:off')}"))
                    for one in root.iter(tag("p:cNvPr"))
                    if one.get("id") != "1" and shape(root, int(one.get("id"))).find(f".//{tag('a:off')}") is not None}
        was, now = places(before[SLIDE(7)]), places(after[SLIDE(7)])
        # The picture stood where its layout puts it, and has a place of its own now.
        assert sum(was.get(number) != now[number] for number in now) == 1


def test_words_beside_an_equation_are_saved(tmp_path: Path) -> None:
    data = korean_pptx()
    with received(tmp_path, ("Deck.pptx", data)) as page:
        deck = Deck(page)
        deck.turn_to(12, "넓이는")
        deck.write_after("넓이는")
        page.type("가")
        deck.saved(2)
        assert differing(parts_of(data), deck.parts()) == {SLIDE(12)}
        # In the version with the equation and in the one for programs that show none.
        assert deck.parts()[SLIDE(12)].decode().count("<a:t>가</a:t>") == 2


@not_in_safari("its engine sends no cut or paste for an object chosen as a whole")
def test_a_refused_edit_says_why(tmp_path: Path) -> None:
    data = korean_pptx()
    with received(tmp_path, ("Deck.pptx", data)) as page:
        deck = Deck(page)
        deck.turn_to(6, "분기별 매출")
        deck.press_at(wait_until(lambda: page.run(PART, ".pptx-surface__slide [data-kind=chart]")))
        for key in "xv":
            keys(page, key, held=MOD)
            time.sleep(0.4)
        wait_until(lambda: page.status() == "Not saved", 30)
        assert page.run(BAND).startswith("Not saved: the editor holds a chart pasted into the deck"), page.run(BAND)
        kept, revision = page.file("Deck"), page.revision("Deck")
        with page.reloading():
            page.button("#native-band", "Reload file")
        assert page.run(BAND).startswith("A version of this file with changes that are not in it is kept")
        page.button("#native-band", "Dismiss")
        assert page.file("Deck") == kept
        deck.turn_to(12, "넓이는")
        deck.write_after("삼각형")
        page.type("나")
        deck.saved(revision + 1)
        assert differing(parts_of(kept), deck.parts()) == {SLIDE(12)}


@not_in_safari("its engine sends no cut or paste for an object chosen as a whole")
def test_a_chart_put_back_by_the_clipboard_is_said_and_undone(tmp_path: Path) -> None:
    """The server writes no new chart, so every save after one is refused until it is undone. Undo last
    change needs no field with the caret in it: the chart was chosen as a whole. It takes back the paste
    alone. Catches: a Ctrl+Z after it, for the cut, that goes nowhere, as the bar's button had the focus."""
    data = korean_pptx()
    with received(tmp_path, ("Deck.pptx", data)) as page:
        deck = Deck(page)
        deck.turn_to(6, "분기별 매출")
        deck.press_at(wait_until(lambda: page.run(PART, ".pptx-surface__slide [data-kind=chart]")))
        for key in "xv":
            keys(page, key, held=MOD)
            time.sleep(0.4)
        wait_until(lambda: page.status() == "Not saved", 30)
        assert page.run(BAND).startswith("Not saved: the editor holds a chart pasted into the deck"), page.run(BAND)
        assert "Undo the paste, and the cut if there was one" in page.run(BAND)
        page.press("#native-band button:nth-of-type(1)")
        deck.saved(2)
        assert not page.run(PART, ".pptx-surface__slide [data-kind=chart]")
        keys(page, "z", held=MOD)
        wait_until(lambda: not differing(parts_of(data), deck.parts()), 20)
        deck.saved(3)
        assert page.run(BAND) == "" and page.run(PART, ".pptx-surface__slide [data-kind=chart]")


# Pictures let go on the slide, as a clipboard with files, or a shape of another deck.
PASTED = INNER + """const [type, held, clip] = arguments;
  const data = new inner.DataTransfer();
  if (clip) data.setData(clip, held);
  else data.items.add(new inner.File([Uint8Array.from(atob(held), (one) => one.charCodeAt(0))], 'a', {type}));
  inner.document.querySelector('.pptx-surface__input')
    .dispatchEvent(new inner.ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));"""
SHAPES = "application/x-pptx-editor+json"
PICTURES = INNER + "return inner.document.querySelectorAll('.pptx-surface__slide [data-kind=picture]').length"
ONLY = "여기서는 32MB까지의 PNG, JPEG, GIF 그림만 넣을 수 있습니다."


@not_in_safari("its engine makes no clipboard with files for a page's event")
def test_a_picture_goes_by_what_it_is_and_no_other_stops_a_save(tmp_path: Path) -> None:
    """Review of PR 3, 2. Catches: a PNG whose file is called a JPEG, or a WebP called a PNG, taken by the editor
    and refused by the server, with every save after it."""
    from PIL import Image

    webp = io.BytesIO()
    Image.new("RGB", (30, 20), (9, 99, 9)).save(webp, "WEBP")
    with received(tmp_path, ("Deck.pptx", korean_pptx())) as page:
        deck = Deck(page)
        deck.turn_to(7, "현장 사진")
        had = page.run(PICTURES)

        def paste(type: str, data: bytes) -> None:
            page.run(PASTED, type, base64.b64encode(data).decode())
        paste("image/png", webp.getvalue())
        wait_until(lambda: ONLY in page.run(INNER + "return inner.document.body.innerText"), 10)
        assert page.run(PICTURES) == had and page.revision("Deck") == 1
        paste("image/jpeg", picture((9, 9, 99), "PNG"))
        wait_until(lambda: page.run(PICTURES) == had + 1, 10)
        deck.saved(2)
        new = {name: data for name, data in deck.parts().items() if name not in parts_of(korean_pptx())}
        assert [name.rpartition(".")[2] for name in new] == ["png"]
        assert page.run(BAND) == ""


@not_in_safari("its engine sends no copy for an object chosen as a whole")
def test_a_shape_with_a_picture_the_save_cannot_write_is_not_pasted(tmp_path: Path) -> None:
    """Review of PR 3, 2: from another deck, copied in its editor. Catches: an SVG that comes in with a shape."""
    svg, _ = with_svg(korean_pptx(), False)
    with received(tmp_path, ("Other.pptx", svg), ("Deck.pptx", korean_pptx()), address="/?artifact=Other") as page:
        deck = Deck(page)
        deck.turn_to(7, "현장 사진")
        deck.press_at(wait_until(lambda: page.run(PART, ".pptx-surface__slide [data-kind=picture]")))
        page.run(INNER + """const [type] = arguments;
          inner.document.addEventListener('copy', (e) => { inner.copied = e.clipboardData.getData(type); });""", SHAPES)
        keys(page, "c", held=MOD)
        copied = wait_until(lambda: page.run(INNER + "return inner.copied"))
        page.browser.navigate(page.base + "/?artifact=Deck")
        page.opened()
        deck.turn_to(1, "연구개발팀")
        had = page.run(PICTURES)
        page.run(PASTED, "", copied, SHAPES)
        wait_until(lambda: ONLY in page.run(INNER + "return inner.document.body.innerText"), 10)
        assert page.run(PICTURES) == had
        deck.write_after("지역혁신")
        page.type("갹")
        wait_until(lambda: "갹" in words_of(deck.parts()[SLIDE(1)]), 40)
        assert page.run(BAND) == "" and not [name for name in deck.parts() if name.endswith(".svg")]


def test_a_comment_on_a_slide_opens_at_its_slide(tmp_path: Path) -> None:
    """The word stands on slide 2 as well. Catches: the comment kept on the first of the two."""
    with received(tmp_path, ("Deck.pptx", korean_pptx())) as page:
        deck = Deck(page)
        with page.reloading():
            batch(page, [{"op": "set_text", "block": "s2.sh1.p2", "text": "개발"}], "Deck")
        deck.turn_to(5, "묶음 도형")
        deck.press_at(wait_until(lambda: page.run(WORDS, "개발")), 2)
        if not page.run(SELECTED):  # the first double click chose the group
            deck.press_at(wait_until(lambda: page.run(WORDS, "개발")), 2)
        wait_until(lambda: page.run(SELECTED))
        made = comment_on(page, "맞나요?")
        assert made["anchor"]["quote"] == "개발" and made["anchor"]["block"].startswith("s5.sh1.1")
        assert "기획" in made["anchor"]["prefix"] and "exact" not in made["anchor"]
        deck.turn_to(1, "연구개발팀")
        page.run("document.querySelector('#comments-list .cmt .cmt-head').click()")
        wait_until(lambda: "묶음 도형" in page.run(SHOWN), 40)
        assert page.run(BAND) == ""


def test_a_comment_across_two_points_of_a_list_keeps_its_words(tmp_path: Path) -> None:
    """Catches: the second point's mark, a text of its own on the page, taken for one of the words."""
    with received(tmp_path, ("Deck.pptx", korean_pptx())) as page:
        deck = Deck(page)
        deck.turn_to(2, "추진 계획")
        deck.write_after("자세한")
        wait_until(lambda: not page.run(SELECTED))  # the word the double click chose
        keys(page, UP, held=SHIFT)
        wait_until(lambda: page.run(SELECTED))
        anchor = comment_on(page, "맞나요?")["anchor"]
        # A box of slide 1 has the same number in its file as this one.
        assert anchor["block"].startswith("s2.sh1."), anchor
        assert "검토한다" in anchor["quote"] and "자세한" in anchor["quote"] and "exact" not in anchor, anchor


def comment_on(page: Page, text: str) -> dict:
    """The comment made by the button beside the words now chosen."""
    page.press("#native-comment-btn")
    wait_until(lambda: page.run("return document.querySelector('#compose-dialog')?.open === true"), 40)
    page.run("""const box = document.querySelector('#compose-text'); box.value = arguments[0];
      box.dispatchEvent(new Event('input', {bubbles: true}));
      document.querySelector('#compose-form').requestSubmit()""", text)
    stored = "const {comments} = await (await fetch('/artifacts/Deck/comments')).json(); return comments[0] ?? null"
    return wait_until(lambda: page.run(f"return (async () => {{ {stored} }})()"))


def test_the_comments_in_a_deck_are_listed_to_be_read(tmp_path: Path) -> None:
    """PowerPoint tracks no changes, and nothing here writes its comments: the panel offers neither."""
    with received(tmp_path, ("Deck.pptx", commented(korean_pptx()))) as page:
        count = "const bar = document.querySelector('#native-review-btn'); return bar.hidden ? '' : bar.innerText"
        wait_until(lambda: page.run(count).split() == ["File", "comments", "1"], 40)
        page.press("#native-review-btn")
        said = page.run("return document.querySelector('#tab-changes').innerText")
        for words in ("Slide 2: 지역혁신", "이 말이 맞나요?", "네, 맞습니다", "Slide 5", "장 전체", "김 검토"):
            assert words in said, words
        assert page.run("""return [...document.querySelectorAll('#tab-changes button')]
          .filter((one) => one.checkVisibility()).map((one) => one.textContent)""") == []
        page.run("[...document.querySelectorAll('#tab-changes .clickable')].find((one) => one.textContent === 'Slide 5').click()")
        wait_until(lambda: "묶음 도형" in page.run(SHOWN))
        page.press("#native-switch [data-native-view=read]")
        wait_until(lambda: page.run("return document.querySelector('.native-view.active').textContent") == "Read")
        page.run("document.querySelector('#tab-changes .clickable').click()")
        wait_until(lambda: page.run("""const frame = document.querySelector('#artifact-frame');
          const box = frame.contentDocument.querySelector('[data-slide="2"]')?.getBoundingClientRect();
          return Boolean(box) && box.top < frame.clientHeight / 2 && box.bottom > frame.clientHeight / 2"""), 20)
        # A copy for sending takes the page's comments along, which a deck cannot hold; Export PPTX is there.
        page.press("#more-btn")
        assert page.run("""return ['#native-copy-btn', '#download-pptx-btn', '#download-docx-btn', '#native-versions-btn']
          .map((one) => document.querySelector(one).checkVisibility())""") == [False, True, False, True]


def test_deleting_a_slide_and_undoing_it(tmp_path: Path) -> None:
    data = korean_pptx()
    with received(tmp_path, ("Deck.pptx", data)) as page:
        deck = Deck(page)
        deck.turn_to(7, "현장 사진")
        assert deck.slides() == 12
        with page.reloading():
            batch(page, [{"op": "delete_slide", "slide": "s6"}], "Deck")
        wait_until(lambda: deck.slides() == 11)
        # The reader stays on the slide they were on, which has another number now.
        assert "현장 사진" in page.run(SHOWN)
        said = page.run("return document.querySelector('#native-batch p').textContent")
        assert said == "The agent changed the file. slide 6 ('분기별 매출'): deleted, and with it a chart"
        with page.reloading():
            page.button("#native-batch", "Undo")
        wait_until(lambda: deck.slides() == 12)
        assert page.file("Deck") == data and "현장 사진" in page.run(SHOWN)


def test_two_pages_of_a_deck_keep_what_both_wrote(tmp_path: Path) -> None:
    with received(tmp_path, ("Deck.pptx", korean_pptx())) as page:
        deck, driver = Deck(page), page.browser.driver
        first = driver.current_window_handle
        driver.switch_to.new_window("tab")
        page.browser.navigate(page.base + "/")
        page.opened()
        deck.turn_to(4, "예산 표")
        deck.write_after("장비비")
        page.type("둘")
        deck.saved(2)
        driver.switch_to.window(first)
        deck.saved(2)
        deck.write_after("지역혁신")
        page.type("하나")
        deck.saved(3)
        after = deck.parts()
        assert "장비비둘" in words_of(after[SLIDE(4)]) and "보고하나" in words_of(after[SLIDE(1)])
        assert page.run(BAND) == ""


def big_deck() -> bytes:
    """60 slides, 45 of them with a picture of its own, 27 MB in all."""
    from PIL import Image
    from pptx import Presentation
    from pptx.util import Inches

    made, noise = Presentation(), random.Random(7)
    for number in range(1, 61):
        slide = made.slides.add_slide(made.slide_layouts[5])
        slide.shapes.title.text = f"장면 {number}"
        if number % 4:
            picture = io.BytesIO()
            Image.frombytes("RGB", (500, 400), noise.randbytes(600_000)).save(picture, "PNG", compress_level=0)
            slide.shapes.add_picture(picture, Inches(1), Inches(2), Inches(5))
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def test_a_big_deck_saves_whole(tmp_path: Path) -> None:
    """Catches: a deck past a limit on the way; each word sent at once, all of the file with it; versions
    gone without a word, as 500 MB hold few of them."""
    data = big_deck()
    assert len(data) > 25_000_000
    with received(tmp_path, ("Deck.pptx", data)) as page:
        deck = Deck(page)
        deck.write_after("장면")
        page.type("햔")
        wait_until(lambda: page.status() == "Saving…", 10)
        started = time.monotonic()
        deck.saved(2)
        print(f"saved {time.monotonic() - started:.1f} s after the word")
        assert differing(parts_of(data), deck.parts()) == {SLIDE(1)}
        page.press("#more-btn")
        page.press("#native-versions-btn")
        words = wait_until(lambda: page.run("return document.querySelector('#native-versions-room').innerText"))
        assert words == f"The last {500 * 2**20 // len(page.file('Deck'))} or so versions of a file this size are kept, 500 MB in all."
