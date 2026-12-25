"""The M of a deck's page numbers "N / M", plain text in the shape "Page total", through the writes
that change how many slides there are: an owner's save, an agent's batch, a late save, an undo."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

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
