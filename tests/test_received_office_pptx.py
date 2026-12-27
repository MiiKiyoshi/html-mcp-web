"""What ONLYOFFICE saves of a deck, put on the file as received (received/office_pptx.py)."""
from __future__ import annotations

import pytest
from lxml import etree

from html_mcp_web.received import office
from html_mcp_web.received.package import ReceivedFileError
from html_mcp_web.received.pptx_save import splice_pptx
from tests.office_writer import A, P, as_office_deck
from tests.received_pptx import added_slide, copied_slide, deleted_slide, korean_pptx, moved_slide, parts_of, slides_of

DECK = korean_pptx()
PARTS = parts_of(DECK)


def saved(edit=lambda pages: None, parts: dict[str, bytes] = PARTS, seen=None, data: bytes = DECK, before: bytes | None = None) -> bytes:
    before = before or as_office_deck(PARTS)
    told = office.as_the_file(data, before, as_office_deck(parts, edit), seen)
    return splice_pptx(data, data, told, mode="editor", pristine=DECK).data


def changed(after: bytes) -> list[str]:
    now = parts_of(after)
    return [name for name in dict.fromkeys([*PARTS, *now]) if PARTS.get(name) != now.get(name)]


def shape(root, name: str):
    return next(one.getparent().getparent() for one in root.iter(f"{{{P}}}cNvPr") if one.get("name") == name)


def first_text(root, words: str):
    return next(one for one in root.iter(f"{{{A}}}t") if words in (one.text or ""))


def test_a_deck_the_owner_did_not_touch_stays_as_received() -> None:
    assert office.as_the_file(DECK, as_office_deck(PARTS), as_office_deck(PARTS)) == DECK
    assert office.missing(DECK, as_office_deck(PARTS)) == []


def test_typing_changes_the_words_alone() -> None:
    slide = "ppt/slides/slide2.xml"

    def typed(pages):
        first_text(pages[slide], "추진 계획을").text += " 새 글"

    after = saved(typed)
    assert changed(after) == [slide]
    assert parts_of(after)[slide].decode().replace(" 새 글", "") == PARTS[slide].decode()


def test_a_shape_deleted_takes_its_animation_along() -> None:
    slide = "ppt/slides/slide9.xml"

    def deleted(pages):
        root = pages[slide]
        one = shape(root, "Content Placeholder 2")
        one.getparent().remove(one)
        root.remove(root.find(f"{{{P}}}timing"))

    after = parts_of(saved(deleted))[slide]
    assert b"Content Placeholder 2" not in after and b"<p:timing" not in after


def test_a_shape_deleted_and_back_is_the_files_own() -> None:
    slide = "ppt/slides/slide9.xml"
    first = as_office_deck(PARTS)

    def deleted(pages):
        root = pages[slide]
        one = shape(root, "Content Placeholder 2")
        one.getparent().remove(one)
        root.remove(root.find(f"{{{P}}}timing"))

    without = saved(deleted)
    back = saved(data=without, before=as_office_deck(PARTS, deleted), seen=(DECK, first))
    assert parts_of(back)[slide] == PARTS[slide]


@pytest.mark.parametrize("change", ["copied", "moved", "deleted", "added"])
def test_slides_come_go_and_move(change: str) -> None:
    if change == "copied":
        parts, slide = copied_slide(PARTS, "ppt/slides/slide6.xml")
    elif change == "moved":
        parts = moved_slide(PARTS, "ppt/slides/slide2.xml", 4)
    elif change == "deleted":
        parts = deleted_slide(PARTS, "ppt/slides/slide2.xml")
    else:
        parts, slide = added_slide(PARTS, 3, "새 슬라이드")

    def other_numbers(pages):  # a new slide's shapes have numbers of their own
        if change in ("copied", "added"):
            for one in pages[slide].iter(f"{{{P}}}cNvPr"):
                if int(one.get("id")) > 1000:
                    one.set("id", str(int(one.get("id")) + 5_000_000))

    after = parts_of(saved(other_numbers, parts))
    now, meant = (["".join(etree.fromstring(side[name]).itertext(f"{{{A}}}t")) for name in slides_of(side)]
                  for side in (after, parts))
    assert now == meant
    assert [name for name in slides_of(PARTS) if after.get(name, PARTS[name]) != PARTS[name]] == []


def test_a_shape_brought_to_the_front_is_the_last() -> None:
    page = "ppt/slides/slide2.xml"

    def front(pages):
        tree = pages[page].find(f"{{{P}}}cSld/{{{P}}}spTree")
        tree.append(tree.find(f"{{{P}}}sp"))

    names = lambda root: [one.get("name") for one in root.iter(f"{{{P}}}cNvPr")][1:]  # noqa: E731
    before = names(etree.fromstring(PARTS[page]))
    after = saved(front)
    assert changed(after) == [page] and names(etree.fromstring(parts_of(after)[page])) == [*before[1:], before[0]]


@pytest.mark.parametrize("name, old, new, said", [
    ("ppt/slideMasters/slideMaster1.xml", b'type="title"', b'type="body"', "the slide master"),
    ("ppt/theme/theme1.xml", b"<a:clrScheme name=", b"<a:clrScheme x=", "the colours or fonts of the theme"),
    ("ppt/slides/_rels/slide2.xml.rels", b"slideLayout2.xml", b"slideLayout1.xml", "another layout"),
    ("ppt/comments/comment1.xml", b"", b"<x/>", "a comment put in with the editor"),
])
def test_what_a_save_does_not_write_is_refused_by_its_name(name: str, old: bytes, new: bytes, said: str) -> None:
    assert old in PARTS.get(name, b"")
    with pytest.raises(ReceivedFileError, match=said):
        saved(parts={**PARTS, name: PARTS.get(name, b"").replace(old, new, 1)})


def test_another_deck_in_the_files_place_is_refused() -> None:
    def other(pages):
        for root in pages.values():
            for one in root.iter(f"{{{P}}}cNvPr"):
                one.set("id", str(int(one.get("id")) + 7_000_000))

    with pytest.raises(ReceivedFileError, match="another document"):
        saved(other)


def test_shapes_and_words_the_editor_does_not_show_are_named() -> None:
    def poorer(pages):
        one = shape(pages["ppt/slides/slide7.xml"], "Picture 4")
        one.getparent().remove(one)
        first_text(pages["ppt/slides/slide2.xml"], "추진 계획을").text = ""

    lost = office.missing(DECK, as_office_deck(PARTS, poorer))
    assert "Picture 4" in lost and len(lost) == 2
