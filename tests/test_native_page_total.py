"""The M of a deck's page numbers "N / M", plain text in the shape "Page total", through the writes
that change how many slides there are: an owner's save, an agent's batch, a late save, an undo."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from lxml import etree

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from tests.received_pptx import (  # noqa: E402
    _box, added_slide, changed_parts, copied_slide, deleted_slide, element, korean_pptx, moved_slide, parts_of,
    slides_of, tag, typed, zipped)
from tests.test_native_session import current_bytes  # noqa: E402
from tests.test_native_session_pptx import FIFTH, Deck, on  # noqa: E402

LAYOUT = "ppt/slideLayouts/slideLayout2.xml"


def numbered(data: bytes, total: int, appendix: int = 0) -> bytes:
    """The deck with "N / total" on every slide before its last *appendix* ones, and on a layout."""
    def footer(root) -> None:
        field = '<a:fld id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}" type="slidenum"><a:rPr lang="en-US"/><a:t>7</a:t></a:fld>'
        root.find(f".//{tag('p:spTree')}").append(element(
            '<p:sp><p:nvSpPr><p:cNvPr id="900" name="Page total"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/>'
            f'<p:txBody><a:bodyPr/><a:p>{field}<a:r><a:rPr lang="en-US"/><a:t> / {total}</a:t></a:r></a:p></p:txBody></p:sp>'))
    parts = parts_of(data)
    slides = slides_of(parts)
    return zipped(changed_parts(parts, *((name, footer) for name in [*slides[:len(slides) - appendix], LAYOUT])))


def totals(data: bytes) -> dict[str, str]:
    return {name: found[1] for name, part in parts_of(data).items()
            if (found := re.search(rb'name="Page total".*?<a:t>( / \d+)</a:t>', part, re.S))}


def says(deck: Deck) -> set[str]:
    return {said.decode() for said in totals(current_bytes(deck.of)).values()}


async def test_a_save_that_changes_the_number_of_slides_changes_the_total(tmp_path: Path) -> None:
    """Catches: "3 / 12" in a deck of 13; a total changed on some slides and not on others, or not on the
    layout the next slide is made from; anything else in those slides written again."""
    data = numbered(korean_pptx(), 12)
    deck = Deck(tmp_path, data)
    await deck.owner(lambda parts: added_slide(parts, 3, "new")[0])
    now = current_bytes(deck.of)
    assert says(deck) == {" / 13"} and LAYOUT in totals(now)
    before, after = parts_of(data), parts_of(now)
    for name in totals(data):
        assert after[name] == before[name].replace(b"<a:t> / 12</a:t>", b"<a:t> / 13</a:t>")
    await deck.owner(lambda parts: deleted_slide(parts, slides_of(parts)[5]),
                     lambda parts: deleted_slide(parts, slides_of(parts)[5]))
    assert says(deck) == {" / 11"}


async def test_a_batch_that_copies_a_slide_changes_the_total_and_its_undo_takes_it_back(tmp_path: Path) -> None:
    deck = Deck(tmp_path, numbered(korean_pptx(), 12))
    first = current_bytes(deck.of)
    batch = await deck.agent(lambda parts: copied_slide(parts, slides_of(parts)[1])[0])
    assert says(deck) == {" / 13"}
    await deck.of.undo(batch)
    assert current_bytes(deck.of) == first


async def test_an_undo_after_another_slide_was_added_is_no_conflict(tmp_path: Path) -> None:
    """Catches: the totals written on every slide taken for edits made since."""
    deck = Deck(tmp_path, numbered(korean_pptx(), 12))
    batch = await deck.agent(lambda parts: added_slide(parts, 2, "the agent's")[0])
    await deck.owner(lambda parts: added_slide(parts, 9, "the owner's")[0])
    assert says(deck) == {" / 14"}
    await deck.of.undo(batch)
    assert says(deck) == {" / 13"}
    assert "the owner's".encode() in b"".join(parts_of(current_bytes(deck.of)).values())


async def test_a_late_save_over_a_change_of_the_count_is_written(tmp_path: Path) -> None:
    """The editor of a sleeping tab still says 12. Catches: its save refused, or its old total written back."""
    deck = Deck(tmp_path, numbered(korean_pptx(), 12))
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(lambda parts: added_slide(parts, 2, "the agent's")[0])
    deck.parts, deck.base, deck.key = asleep
    answer = await deck.owner(on(FIFTH, typed("기획", "계획과 준비")))
    assert answer["rebased"] and says(deck) == {" / 13"}
    assert "계획과 준비".encode() in parts_of(current_bytes(deck.of))[FIFTH]


async def test_a_save_after_the_count_changed_keeps_the_total(tmp_path: Path) -> None:
    """The editor goes on showing the total it opened the file with. Catches: that one saved again."""
    deck = Deck(tmp_path, numbered(korean_pptx(), 12))
    await deck.owner(lambda parts: added_slide(parts, 3, "new")[0])
    await deck.owner(lambda parts: added_slide(parts, 3, "newer")[0])
    assert says(deck) == {" / 14"}


async def test_the_total_counts_the_slides_before_the_appendix(tmp_path: Path) -> None:
    """Catches: a deck of ten slides and two of an appendix told it has thirteen."""
    deck = Deck(tmp_path, numbered(korean_pptx(), 10, appendix=2))
    await deck.owner(lambda parts: added_slide(parts, 3, "in the talk")[0])
    assert says(deck) == {" / 11"}
    await deck.owner(lambda parts: added_slide(parts, 12, "in the appendix")[0])
    assert says(deck) == {" / 11"}
    await deck.owner(lambda parts: moved_slide(parts, slides_of(parts)[0], 12))
    assert says(deck) == {" / 10"}


@pytest.mark.parametrize("how", ["no shape", "no change of the count"])
async def test_a_deck_with_nothing_to_count_is_written_as_before(tmp_path: Path, monkeypatch, how: str) -> None:
    """Catches: a deck without the shape, or a save that leaves the slides as they are, written again."""
    from html_mcp_web.received import page_total

    data = korean_pptx() if how == "no shape" else numbered(korean_pptx(), 50)
    after = zipped(added_slide(parts_of(data), 3)[0]) if how == "no shape" else data
    monkeypatch.setattr(page_total, "with_total", lambda *given: pytest.fail("written"))
    assert page_total.recounted(data, after) == (after, None)


FIRST = "ppt/slideLayouts/slideLayout1.xml"


def footed(data: bytes, total: int, appendix: int = 0) -> bytes:
    """numbered(), the shape the slide number of its page, as the layout of the first slide has it too."""
    def placed(root) -> None:
        for shape in [one for one in root.iter(tag("p:sp")) if one.find(f".//{tag('p:ph')}[@type='sldNum']") is not None]:
            shape.getparent().remove(shape)
        root.find(f".//{tag('p:spTree')}").append(etree.fromstring(shape_of_number))

    parts = {name: part.replace(b'name="Page total"/><p:cNvSpPr/><p:nvPr/>',
                                b'name="Page total"/><p:cNvSpPr/><p:nvPr><p:ph type="sldNum" sz="quarter" idx="12"/></p:nvPr>')
             for name, part in parts_of(numbered(data, total, appendix)).items()}
    slide = etree.fromstring(parts[slides_of(parts)[0]])
    shape_of_number = etree.tostring(next(one for one in slide.iter(tag("p:sp"))
                                          if one.find(f".//{tag('p:cNvPr')}").get("name") == "Page total"))
    return zipped(changed_parts(parts, (FIRST, placed)))


def shows(deck: Deck) -> list[str]:
    """What each slide's page number says, in the slides' order."""
    parts = parts_of(current_bytes(deck.of))
    found = [re.search(rb'type="slidenum".*?<a:t>([^<]*)</a:t>.*?<a:t>( / \d+)</a:t>', parts[name], re.S)
             for name in slides_of(parts)]
    return [b"".join(one.groups()).decode() if one else "" for one in found]


@pytest.mark.parametrize("whose", ["owner", "agent"])
async def test_a_new_slide_gets_the_page_number_its_layout_has(tmp_path: Path, whose: str) -> None:
    """The editor and the agent's host make a slide with its layout's boxes but the number. Catches: a page without
    a number between numbered ones; a number on a slide that has one, or on one of the appendix."""
    deck = Deck(tmp_path, footed(korean_pptx(), 10, appendix=2))
    add = getattr(deck, whose)
    await add(lambda parts: added_slide(parts, 3, "in the talk")[0])
    assert shows(deck)[3] == "4 / 11" and [bool(said) for said in shows(deck)] == [True] * 11 + [False] * 2
    deck.load()
    await add(lambda parts: added_slide(parts, 12, "in the appendix")[0])
    assert [bool(said) for said in shows(deck)] == [True] * 11 + [False] * 3
    deck.load()
    await add(lambda parts: copied_slide(parts, slides_of(parts)[1])[0])
    assert all(said.endswith(" / 12") for said in shows(deck)[:12])
    assert parts_of(current_bytes(deck.of))[slides_of(parts_of(current_bytes(deck.of)))[2]].count(b"Page total") == 1


async def test_the_editor_goes_on_with_a_slide_whose_number_it_lacks(tmp_path: Path) -> None:
    """The open editor made the slide and never saw its number. Catches: its next save, a new box or a copy of
    the slide refused, or the number lost; two shapes of one id; a number the owner deletes coming back."""
    deck = Deck(tmp_path, footed(korean_pptx(), 12))
    made: list[str] = []

    def new(parts):
        parts, name = added_slide(parts, 3, "the owner's")
        made.append(name)
        return parts

    def boxed(root) -> None:
        tree = root.find(f".//{tag('p:spTree')}")
        number = max(int(one.get("id")) for one in root.iter(tag("p:cNvPr"))) + 1
        tree.append(element(_box(number, f"TextBox {number}", "0 0 900000 400000", "<a:bodyPr/><a:p/>")))

    await deck.owner(new)
    await deck.owner(on(made[0], typed("the owner's", "typed on")))
    await deck.owner(on(made[0], boxed))
    await deck.owner(on(made[0], boxed))
    page = parts_of(current_bytes(deck.of))[made[0]]
    ids = re.findall(rb'cNvPr id="(\d+)"', page)
    assert b"typed on" in page and len(set(ids)) == len(ids) and shows(deck)[3] == "4 / 13"
    await deck.owner(lambda parts: copied_slide(parts, made[0])[0])
    assert shows(deck)[3:5] == ["4 / 14", "5 / 14"]

    def unnumbered(root) -> None:
        shape = next(one for one in root.iter(tag("p:sp")) if one.find(f".//{tag('p:cNvPr')}").get("name") == "Page total")
        shape.getparent().remove(shape)

    deck.load()
    await deck.owner(on(made[0], unnumbered))
    await deck.owner(on(made[0], typed("typed on", "and on")))
    assert shows(deck)[3:5] == ["", "5 / 14"]


@pytest.mark.parametrize("shown", [False, True])
async def test_a_deck_of_powerpoint_s_shows_it_where_its_other_slides_do(tmp_path: Path, shown: bool) -> None:
    """Most layouts have a place for the number, and PowerPoint puts it on the slides when asked to."""
    def hidden(root) -> None:
        for shape in [one for one in root.iter(tag("p:sp")) if one.find(f".//{tag('p:ph')}[@type='sldNum']") is not None]:
            shape.getparent().remove(shape)

    parts = parts_of(korean_pptx())
    assert b"sldNum" in parts[slides_of(parts)[0]]
    if not shown:
        parts = changed_parts(parts, *((slide, hidden) for slide in slides_of(parts)))
    deck = Deck(tmp_path, zipped(parts))
    await deck.owner(lambda parts: added_slide(parts, 3, "new")[0])
    parts = parts_of(current_bytes(deck.of))
    assert (b">4</a:t></a:fld>" in parts[slides_of(parts)[3]]) == shown
