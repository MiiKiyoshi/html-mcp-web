"""Slides added, copied, moved and deleted by the editor, spliced into the received deck. The
editor's outputs are made with received_pptx's copied_slide, deleted_slide, ..., which write what
@pptx-editor.dev/core 0.9.1 wrote for the same operations."""
import io
import re
from functools import lru_cache

import pytest

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from lxml import etree  # noqa: E402
from pptx import Presentation  # noqa: E402

from html_mcp_web.received.graft import SpliceConflict  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.pptx_save import reachable, splice_pptx  # noqa: E402
from html_mcp_web.received.save import Rewrite, check_written, splice_package  # noqa: E402
from tests.received_pptx import (  # noqa: E402
    DECK, DECK_RELS, NAMESPACES, OFFICE, TYPES, added_slide, as_editor_writes, changed_parts, copied_slide,
    deleted_slide, element, korean_pptx, led_to, libreoffice_form, moved_slide, parts_of, picture, rels_of, shape,
    slides_of, tag, typed, zipped)

P14 = NAMESPACES["p14"]
SECTIONS = "{521415D9-36F7-43E2-AB2F-B90AF26B5E84}"


def slide(number: int) -> str:
    return f"ppt/slides/slide{number}.xml"


def texts(data: bytes) -> list[list[str]]:
    """The words of each slide in order, as python-pptx reads them, its notes last."""
    out = []
    for page in Presentation(io.BytesIO(data)).slides:
        words = [text.text for text in page._element.iter(tag("a:t"))]
        out.append(words + ([page.notes_slide.notes_text_frame.text] if page.has_notes_slide else []))
    return out


def splice(deck: bytes, n0: dict, n1: dict, **more):
    return splice_package(deck, zipped(n0), zipped(n1), mode="editor", **more)


def resolves(data: bytes) -> None:
    """Every part has a content type, every relationship a part, and every reference a relationship."""
    parts = parts_of(data)
    kinds = etree.fromstring(parts[TYPES])
    listed = {entry.get("PartName")[1:] for entry in kinds if entry.get("PartName")}
    endings = {entry.get("Extension").lower() for entry in kinds if entry.get("Extension")}
    assert listed <= set(parts)
    assert all(name in listed or name.rpartition(".")[2].lower() in endings for name in parts if name != TYPES)
    for name in parts:
        if name.endswith(".rels") or not name.endswith(".xml"):
            continue
        assert set(led_to(parts, name).values()) <= set(parts), name
        ids = {entry.get("Id") for entry in etree.fromstring(parts[rels_of(name)])} if rels_of(name) in parts else set()
        used = {value for node in etree.fromstring(parts[name]).iter(etree.Element)
                for key, value in node.attrib.items() if key.startswith(f"{{{OFFICE}}}") and value}
        assert used <= ids, name
    numbers = [entry.get("id") for entry in etree.fromstring(parts[DECK]).find(tag("p:sldIdLst"))]
    assert len(set(numbers)) == len(numbers)


OPERATIONS = {
    "add": lambda parts: added_slide(parts, 3, "새 쪽")[0],
    "duplicate with notes": lambda parts: copied_slide(parts, slide(2))[0],
    "duplicate with a chart": lambda parts: copied_slide(parts, slide(6))[0],
    "duplicate with SmartArt": lambda parts: copied_slide(parts, slide(8))[0],
    "duplicate with pictures": lambda parts: copied_slide(parts, slide(7))[0],
    "duplicate with an animation": lambda parts: copied_slide(parts, slide(9))[0],
    "duplicate with a video": lambda parts: copied_slide(parts, slide(10))[0],
    "move": lambda parts: moved_slide(parts, slide(2), 5),
    "move to the front": lambda parts: moved_slide(parts, slide(12), 0),
    "delete with notes": lambda parts: deleted_slide(parts, slide(2)),
    "delete with a chart": lambda parts: deleted_slide(parts, slide(6)),
    "delete with SmartArt": lambda parts: deleted_slide(parts, slide(8)),
    "delete with pictures": lambda parts: deleted_slide(parts, slide(7)),
    "copy and delete the original": lambda parts: deleted_slide(copied_slide(parts, slide(6))[0], slide(6)),
    "copy pictures and delete the original": lambda parts: deleted_slide(copied_slide(parts, slide(7))[0], slide(7)),
}


@pytest.mark.parametrize("form", [lambda deck: deck, libreoffice_form], ids=["powerpoint", "libreoffice"])
@pytest.mark.parametrize("name", OPERATIONS)
def test_each_slide_operation_reopens(name, form):
    deck = form(korean_pptx())
    n0 = as_editor_writes(deck)
    n1 = OPERATIONS[name](n0)
    out = splice(deck, n0, n1)
    assert texts(out.data) == texts(zipped(n1)) and slides_of(n1) != slides_of(n0)
    resolves(out.data)
    before, after = parts_of(deck), parts_of(out.data)
    assert set(after) == set(n1) and slides_of(after) == slides_of(n1)
    listing = {DECK, DECK_RELS, TYPES}
    assert {part for part in before if part in after and before[part] != after[part]} <= listing
    assert out.added == [part for part in after if part not in before]
    # Only lines about the slide change in the lists.
    for part in listing:
        a, b = (set(re.findall(rb"<[^>]*>", side[part])) for side in (before, after))
        assert len(a ^ b) <= 14, part
    if name == "move":
        assert [part for part in before if before[part] != after[part]] == [DECK]


def test_a_copy_is_not_a_change_to_the_original():
    """One save copies a slide and changes the copy and the original apart."""
    n0 = as_editor_writes(korean_pptx())
    n1, new = copied_slide(n0, slide(2))
    n1 = changed_parts(n1, (new, typed("추진 계획", "사본")), (slide(2), typed("추진 계획", "원본")))
    out = splice(korean_pptx(), n0, n1)
    assert [texts(out.data)[at][0] for at in (1, 2)] == ["원본", "사본"]
    # Later saves of the same session find the new slide in the file.
    later = changed_parts(n1, (new, typed("사본", "둘째 사본")))
    again = splice(out.data, n1, later)
    assert again.parts == [new] and texts(again.data)[2][0] == "둘째 사본"
    last = splice(again.data, later, deleted_slide(later, new))
    assert last.data != korean_pptx() and texts(last.data)[1][0] == "원본" and new not in parts_of(last.data)


def test_a_picture_put_on_a_new_slide_is_added():
    n0 = as_editor_writes(korean_pptx())
    n1, new = added_slide(n0, 1, "그림 쪽")
    image = picture((1, 2, 3), "PNG")

    def pictured(root):
        root.find(f".//{tag('p:spTree')}").append(element(
            '<p:pic><p:nvPicPr><p:cNvPr id="5" name="Picture 4"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill>'
            '<a:blip r:embed="rId2"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:prstGeom prst="rect">'
            '<a:avLst/></a:prstGeom></p:spPr></p:pic>'))

    def linked(root):
        etree.SubElement(root, root[0].tag, Id="rId2", Type=f"{OFFICE}/image", Target="../media/image9.png")
    n1 = {**changed_parts(n1, (new, pictured), (rels_of(new), linked)), "ppt/media/image9.png": image}
    out = splice(korean_pptx(), n0, n1)
    resolves(out.data)
    assert parts_of(out.data)["ppt/media/image9.png"] == image
    with pytest.raises(ReceivedFileError, match="the editor added ppt/media/image9.png"):
        splice(korean_pptx(), n0, {**n1, "ppt/media/image9.png": b"MZ no picture"})


# What goes and what stays


def test_deleting_a_slide_keeps_what_another_slide_uses():
    """The file decides: the picture stays, whether the editor kept it or not."""
    deck = splice(korean_pptx(), as_editor_writes(korean_pptx()),
                  copied_slide(as_editor_writes(korean_pptx()), slide(7))[0]).data
    n0 = as_editor_writes(deck)
    images = [name for name in led_to(n0, slide(7)).values() if name.startswith("ppt/media/")]
    n1 = deleted_slide(n0, slide(7))
    assert images and set(images) <= set(n1)
    for after in (n1, {name: data for name, data in n1.items() if name not in images}):
        out = splice(deck, n0, after)
        resolves(out.data)
        assert all(parts_of(out.data)[name] == n0[name] for name in images)
    last = deleted_slide(n1, slide(13))
    assert not set(images) & set(parts_of(splice(splice(deck, n0, n1).data, n1, last).data))


def test_a_deleted_slide_names_what_went_with_it():
    n0 = as_editor_writes(korean_pptx())
    said = {number: splice(korean_pptx(), n0, deleted_slide(n0, slide(number))).notes[1:] for number in (2, 4, 6, 9)}
    assert said == {2: ["slide 2 ('추진 계획'): deleted, and with it its notes"], 4: [],
                    6: ["slide 6 ('분기별 매출'): deleted, and with it a chart"],
                    9: ["slide 9 ('차례로 나타나기'): deleted, and with it its animations"]}


def test_a_slide_with_what_the_editor_dropped_may_be_deleted_but_not_copied():
    n0 = as_editor_writes(korean_pptx())
    less = changed_parts(n0, (slide(2), lambda root: [link.getparent().remove(link)
                                                      for link in list(root.iter(tag("a:hlinkClick")))]))
    out = splice(korean_pptx(), less, deleted_slide(less, slide(2)))
    assert slide(2) not in parts_of(out.data)
    assert out.notes[1:] == ["slide 2 ('추진 계획'): deleted, and with it its notes and something the editor does not show "
                             "(a:hlinkClick)"]
    copy, new = copied_slide(less, slide(2))
    for after in (copy, changed_parts(copy, (new, typed("추진 계획", "사본")))):
        with pytest.raises(ReceivedFileError, match="the copy of slide 2: the file holds a:hlinkClick"):
            splice(korean_pptx(), less, after)
    assert len(texts(splice(korean_pptx(), less, copied_slide(less, slide(4))[0]).data)) == 13
    assert len(texts(splice(korean_pptx(), less, added_slide(less, 2)[0]).data)) == 13


def test_a_part_taken_without_its_slide_is_refused():
    n0 = as_editor_writes(korean_pptx())
    chart = next(name for name in led_to(n0, slide(6)).values() if name.startswith("ppt/charts/"))
    without = {name: data for name, data in n0.items() if name != chart}
    with pytest.raises(ReceivedFileError, match=f"the editor took {chart}"):
        splice(korean_pptx(), n0, without)
    with pytest.raises(ReceivedFileError, match=f"the editor took {chart}"):
        splice(korean_pptx(), n0, {name: data for name, data in deleted_slide(n0, slide(2)).items() if name != chart})


def test_a_new_workbook_from_nowhere_is_refused():
    n0 = as_editor_writes(korean_pptx())
    n1, _ = copied_slide(n0, slide(6))
    workbook = next(name for name in n1 if name.startswith("ppt/embeddings/") and name not in n0)
    data = n1[workbook]
    with pytest.raises(ReceivedFileError, match=f"the editor added {workbook}, which is no copy"):
        splice(korean_pptx(), n0, {**n1, workbook: data[:-1] + bytes([data[-1] ^ 1])})


def leading_to(kind: str, where: str, outside: bool = False):
    def change(root):
        entry = etree.SubElement(root, root[0].tag, Id="rId77", Type=f"{OFFICE}/{kind}", Target=where)
        if outside:
            entry.set("TargetMode", "External")
    return change


@pytest.mark.parametrize("kind, where, outside, data, said", [
    ("vbaProject", "../vbaProject.bin", False, b"x", "vbaProject.bin"),
    ("oleObject", "../embeddings/oleObject1.bin", False, b"x", "no copy"),
    ("tags", "../tags/tag1.xml", False, b"<x/>", "a kind the deck does not have"),
    ("hyperlink", "file:///c:/x", True, None, "an outside address a save cannot add"),
    ("slide", "slide99.xml", False, None, "naming nothing"),
])
def test_a_new_slide_brings_nothing_strange(kind, where, outside, data, said):
    n0 = as_editor_writes(korean_pptx())
    n1, new = added_slide(n0, 1)
    n1 = changed_parts(n1, (rels_of(new), leading_to(kind, where, outside)))
    if data is not None:
        n1[f"ppt/{where[3:]}"] = data
    with pytest.raises(ReceivedFileError, match=said):
        splice(korean_pptx(), n0, n1)


def test_a_slide_part_the_list_does_not_name_is_refused():
    n0 = as_editor_writes(korean_pptx())
    with pytest.raises(ReceivedFileError, match="the editor added ppt/slides/slide13.xml"):
        splice(korean_pptx(), n0, {**n0, slide(13): n0[slide(4)]})


def test_a_slide_size_changed_with_a_slide_is_refused():
    n0 = as_editor_writes(korean_pptx())
    n1 = changed_parts(deleted_slide(n0, slide(2)), (DECK, lambda root: root.find(tag("p:sldSz")).set("cx", "1")))
    with pytest.raises(ReceivedFileError, match=f"the editor changed {DECK}"):
        splice(korean_pptx(), n0, n1)


def test_reachable_follows_relationships_from_where_it_starts():
    parts = parts_of(korean_pptx())
    chart = next(name for name in led_to(parts, slide(6)).values() if name.startswith("ppt/charts/"))
    assert {chart, rels_of(chart), *led_to(parts, chart).values()} <= reachable(parts, {slide(6)})
    assert reachable(parts, {chart}) == {chart, rels_of(chart), *led_to(parts, chart).values()}
    assert reachable(parts, {""}) | {TYPES} == set(parts)
    assert reachable(parts, {"ppt/none.xml"}) == set()


# Links between slides, custom shows, sections and comments


@lru_cache(maxsize=1)
def tied_pptx() -> bytes:
    """The deck with a shape on slide 5 that jumps to slide 2, a custom show of slides 1 and 2, two
    sections (slides 1 to 3, 4 to 12) and a comment on slide 4."""
    parts = parts_of(korean_pptx())
    main = "application/vnd.openxmlformats-officedocument.presentationml."

    def jumping(root):
        shape(root, 4).find(f".//{tag('p:cNvPr')}").append(element(
            '<a:hlinkClick r:id="rId9" action="ppaction://hlinksldjump"/>'))

    def linked(number, kind, where):
        return lambda root: etree.SubElement(root, root[0].tag, Id=number, Type=f"{OFFICE}/{kind}", Target=where)

    def shown(root):
        ids = [(entry.get("id"), entry.get(tag("r:id"))) for entry in root.find(tag("p:sldIdLst"))]
        root.find(tag("p:defaultTextStyle")).addprevious(element(
            '<p:custShowLst><p:custShow name="짧은 쇼" id="0"><p:sldLst>'
            + "".join(f'<p:sld r:id="{rid}"/>' for _, rid in ids[:2]) + '</p:sldLst></p:custShow></p:custShowLst>'))
        listed = ["".join(f'<p14:sldId id="{number}"/>' for number, _ in part) for part in (ids[:3], ids[3:])]
        extensions = root.find(tag("p:extLst"))
        if extensions is None:
            extensions = etree.SubElement(root, tag("p:extLst"))
        extensions.append(element(
            f'<p:ext uri="{SECTIONS}"><p14:sectionLst><p14:section name="앞" id="{{1}}"><p14:sldIdLst>{listed[0]}'
            f'</p14:sldIdLst></p14:section><p14:section name="뒤" id="{{2}}"><p14:sldIdLst>{listed[1]}</p14:sldIdLst>'
            '</p14:section></p14:sectionLst></p:ext>'))

    def commented(root):
        for name, kind in (("comments/comment1", "comments"), ("commentAuthors", "commentAuthors")):
            etree.SubElement(root, f"{{{etree.QName(root).namespace}}}Override", PartName=f"/ppt/{name}.xml",
                             ContentType=f"{main}{kind}+xml")
    parts["ppt/comments/comment1.xml"] = etree.tostring(element(
        '<p:cmLst><p:cm authorId="1" idx="1"><p:pos x="1" y="1"/><p:text>확인</p:text></p:cm></p:cmLst>'))
    parts["ppt/commentAuthors.xml"] = etree.tostring(element(
        '<p:cmAuthorLst><p:cmAuthor id="1" name="A" initials="A" lastIdx="1" clrIdx="0"/></p:cmAuthorLst>'))
    return zipped(changed_parts(
        parts, (slide(5), jumping), (rels_of(slide(5)), linked("rId9", "slide", "slide2.xml")), (DECK, shown),
        (rels_of(slide(4)), linked("rId9", "comments", "../comments/comment1.xml")),
        (DECK_RELS, linked("rId99", "commentAuthors", "commentAuthors.xml")), (TYPES, commented)))


def sections(data: bytes) -> list[tuple[str, list[str]]]:
    root = etree.fromstring(parts_of(data)[DECK])
    names = {entry.get("id"): part for entry, part in zip(root.find(tag("p:sldIdLst")), slides_of(parts_of(data)))}
    return [(section.get("name"), [names[item.get("id")] for item in section.iter(f"{{{P14}}}sldId")])
            for section in root.iter(f"{{{P14}}}section")]


def test_a_deleted_slide_leaves_no_link_or_show_to_it():
    deck = tied_pptx()
    n0 = as_editor_writes(deck)
    out = splice(deck, n0, deleted_slide(n0, slide(2)))
    resolves(out.data)
    parts = parts_of(out.data)
    assert b"hlinksldjump" not in parts[slide(5)] and b"slide2.xml" not in parts[rels_of(slide(5))]
    assert len(list(etree.fromstring(parts[DECK]).iter(tag("p:sld")))) == 1
    assert sections(out.data) == [("앞", [slide(1), slide(3)]), ("뒤", [slide(number) for number in range(4, 13)])]
    # An editor that left the link behind would leave it naming nothing.
    left = {**deleted_slide(n0, slide(2)), slide(5): n0[slide(5)], rels_of(slide(5)): n0[rels_of(slide(5))]}
    with pytest.raises(ReceivedFileError, match="naming nothing"):
        splice(deck, n0, left)


def test_a_new_slide_joins_its_section_and_a_copied_comment_is_kept():
    deck = tied_pptx()
    n0 = as_editor_writes(deck)
    n1, new = copied_slide(n0, slide(3))
    assert sections(splice(deck, n0, n1).data)[0] == ("앞", [slide(1), slide(2), slide(3), new])
    n1, _ = copied_slide(n0, slide(4))
    authors = "ppt/commentAuthors.xml"
    n1 = changed_parts(n1, (authors, lambda root: root[0].set("lastIdx", "2")))
    out = splice(deck, n0, n1)
    resolves(out.data)
    assert out.added.count("ppt/comments/comment2.xml") == 1 and b'lastIdx="2"' in parts_of(out.data)[authors]
    with pytest.raises(ReceivedFileError, match=f"the editor changed {authors}"):
        splice(deck, n0, changed_parts(n1, (authors, lambda root: root[0].set("name", "B"))))


def test_sections_are_named_added_and_taken_away():
    deck = tied_pptx()
    n0 = as_editor_writes(deck)

    def renamed(root):
        next(root.iter(f"{{{P14}}}section")).set("name", "머리")
    out = splice(deck, n0, changed_parts(n0, (DECK, renamed)))
    assert sections(out.data)[0][0] == "머리" and out.parts == [DECK]

    def none(root):
        root.remove(root.find(tag("p:extLst")))
    bare = splice(deck, n0, changed_parts(n0, (DECK, none))).data
    assert sections(bare) == [] and b"extLst" not in parts_of(bare)[DECK]
    again = splice(bare, as_editor_writes(bare), n0).data
    assert sections(again) == sections(deck)


# Undo


def in_file(o: bytes, n0: bytes, n1: bytes, **more):
    return splice_package(o, n0, n1, mode="file", **more)


@pytest.mark.parametrize("number", [2, 6, 7, 8])
def test_undoing_a_deleted_slide(number):
    deck = tied_pptx()
    n0 = as_editor_writes(deck)
    n1 = deleted_slide(n0, slide(number))
    first = splice(deck, n0, n1).data
    assert in_file(first, first, deck, pristine=deck).data == deck
    # With a later edit elsewhere, the slide and its parts come back byte for byte and the edit stays.
    second = splice(first, n1, changed_parts(n1, (slide(4), typed("예산 표", "예산")))).data
    out = in_file(second, first, deck, pristine=deck).data
    resolves(out)
    parts, received = parts_of(out), parts_of(deck)
    assert slides_of(parts) == slides_of(received) and sections(out) == sections(deck)
    assert {name for name in received if parts[name] != received[name]} <= {slide(4), DECK, DECK_RELS, TYPES}
    assert set(parts) == set(received) and b"\xec\x98\x88\xec\x82\xb0</a:t>" in parts[slide(4)]


def test_undoing_a_new_slide_takes_it_away_unless_it_was_typed_in():
    deck = korean_pptx()
    n0 = as_editor_writes(deck)
    n1, new = copied_slide(n0, slide(6))
    first = splice(deck, n0, n1).data
    second = splice(first, n1, changed_parts(n1, (slide(4), typed("예산 표", "예산")))).data
    out = in_file(second, first, deck, pristine=deck).data
    assert set(parts_of(out)) == set(parts_of(deck)) and slides_of(parts_of(out)) == slides_of(parts_of(deck))
    third = splice(first, n1, changed_parts(n1, (new, typed("분기별", "연간")))).data
    with pytest.raises(SpliceConflict) as conflict:
        in_file(third, first, deck, pristine=deck)
    assert (conflict.value.ref, conflict.value.text) == ("s7", "연간 매출")


def test_undoing_a_move_keeps_a_later_slide_and_two_moves_conflict():
    deck = korean_pptx()
    n0 = as_editor_writes(deck)
    n1 = moved_slide(n0, slide(2), 5)
    first = splice(deck, n0, n1).data
    n2, new = added_slide(n1, 3, "나중 쪽")
    second = splice(first, n1, n2).data
    order = slides_of(parts_of(in_file(second, first, deck).data))
    assert [name for name in order if name != new] == slides_of(n0)
    assert order[order.index(new) - 1] == slides_of(n2)[2]
    third = splice(first, n1, moved_slide(n1, slide(9), 0)).data
    with pytest.raises(SpliceConflict):
        in_file(third, first, deck)


def test_a_slide_undone_after_its_numbers_were_given_again_gets_new_ones():
    """The editor gives the p:sldId and the rId of a deleted last slide to the next new one."""
    deck = korean_pptx()
    n0 = as_editor_writes(deck)
    n1 = deleted_slide(n0, slide(12))
    first = splice(deck, n0, n1).data
    n2, new = added_slide(n1, 2, "새 쪽")
    n2 = {**{name: data for name, data in n2.items() if not name.startswith(new[:-4])}}
    n2.pop(rels_of(new))
    n2 |= {slide(13): added_slide(n1, 2, "새 쪽")[0][new], rels_of(slide(13)): n1[rels_of(slide(1))]}
    n2 = {name: data.replace(b"slides/slide12.xml", b"slides/slide13.xml") if name in (DECK_RELS, TYPES) else data
          for name, data in n2.items()}
    second = splice(first, n1, n2).data
    out = in_file(second, first, deck, pristine=deck).data
    resolves(out)
    assert len(slides_of(parts_of(out))) == 13 and texts(out)[-1] == texts(deck)[-1]


@pytest.mark.parametrize("number", range(1, 13))
def test_a_slide_deleted_and_brought_back_in_the_editor_is_the_received_one(number):
    """Ctrl+Z after the autosave: the chart, SmartArt, video link, comment, jump and custom show that went with
    the slide come back in the received bytes."""
    deck = tied_pptx()
    n0 = as_editor_writes(deck)
    n1 = deleted_slide(n0, slide(number))
    out = splice(splice(deck, n0, n1, pristine=deck).data, n1, n0, pristine=deck)
    assert out.data == deck, out.notes


def test_a_slide_brought_back_and_typed_in_keeps_what_the_file_held():
    deck = korean_pptx()
    n0 = as_editor_writes(deck)
    n1 = deleted_slide(n0, slide(6))
    out = splice(splice(deck, n0, n1).data, n1, changed_parts(n0, (slide(6), typed("분기별", "연간"))), pristine=deck)
    resolves(out.data)
    assert texts(out.data)[5][0] == "연간 매출" and "ppt/charts/chart1.xml" in out.added
    assert not any("came back" in note for note in out.notes)
    # A chart that is no longer the one the file had is a new chart.
    other = changed_parts(n0, ("ppt/charts/chart1.xml", lambda root: root.append(root[0])))
    with pytest.raises(ReceivedFileError, match="the editor added ppt/charts/chart1.xml"):
        splice(splice(deck, n0, n1).data, n1, other, pristine=deck)


def test_a_slide_that_comes_back_without_what_the_editor_does_not_show_says_so():
    deck = korean_pptx()
    n0 = as_editor_writes(deck)

    def dropped(root):
        found = shape(root, 5)
        found.getparent().remove(found)
    n0 = changed_parts(n0, (slide(5), dropped))
    n1 = deleted_slide(n0, slide(5))
    out = splice(splice(deck, n0, n1).data, n1, n0, pristine=deck)
    assert out.notes[-1] == ("slide 5: came back without the shape 'Rounded Rectangle 4', which the editor does not "
                             "show, which the file held there before")


def test_a_new_slide_with_the_name_of_a_deleted_one_does_not_come_back():
    """The editor names a slide after a reload as the last one it deleted, and its title as that one's."""
    deck = korean_pptx()
    n0 = as_editor_writes(deck)
    file = splice(deck, n0, deleted_slide(n0, slide(12)), pristine=deck).data
    n1 = as_editor_writes(file)
    n2, new = added_slide(n1, 11)
    held = zipped(changed_parts({**n0, new: n2[new]}, (new, lambda root: shape(root, 2).find(
        f".//{tag('a:p')}").append(element("<a:r><a:t>먼저 있던 제목</a:t></a:r>")))))
    out = splice(file, n1, n2, pristine=held)
    assert new == slide(12) and not any("came back" in note for note in out.notes)


def test_a_picture_of_a_deleted_slide_put_on_another_stays_in_the_file():
    deck = korean_pptx()
    n0 = as_editor_writes(deck)
    links = led_to(n0, slide(7))
    rid, media = next((rid, part) for rid, part in links.items() if part.startswith("ppt/media/"))

    def pictured(root):
        root.find(f".//{tag('p:spTree')}").append(element(
            '<p:pic><p:nvPicPr><p:cNvPr id="50" name="Picture"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill>'
            '<a:blip r:embed="rId2"/></p:blipFill><p:spPr/></p:pic>'))

    def linked(root):
        etree.SubElement(root, root[0].tag, Id="rId2", Type=f"{OFFICE}/image", Target=f"../media/{media[10:]}")
    n1 = {**deleted_slide(n0, slide(7)), media: n0[media]}
    n1 = changed_parts(n1, (slide(3), pictured), (rels_of(slide(3)), linked))
    out = splice(deck, n0, n1)
    resolves(out.data)
    parts = parts_of(out.data)
    assert parts[led_to(parts, slide(3))["rId2"]] == n0[media] and slide(7) not in parts


@pytest.mark.parametrize("number, what", [(3, "cy"), (7, "embed")])
def test_a_slide_whose_values_the_file_gives_otherwise_can_be_copied(number, what):
    """The height of a box that grows stays the file's, and a picture's relationship has the file's number:
    the editor's form of the slide differs there, and lost nothing."""
    deck = korean_pptx()
    n0 = as_editor_writes(deck)

    def taller(root):
        shape(root, 4).find(f".//{tag('a:ext')}").set("cy", "2540000")

    def numbered(old, new):
        def change(root):
            for node in root.iter(etree.Element):
                for key in ("Id", tag("r:embed")):
                    if node.get(key) == old:
                        node.set(key, new)
        return change
    if what == "cy":
        n1 = changed_parts(n0, (slide(3), taller))
        file = splice(deck, n0, n1).data
    else:
        rid = next(rid for rid, part in led_to(n0, slide(7)).items() if part.startswith("ppt/media/"))
        n1 = changed_parts(n0, (slide(7), numbered(rid, "rId40")), (rels_of(slide(7)), numbered(rid, "rId40")))
        file = deck
    n2, new = copied_slide(n1, slide(number))
    out = splice(file, n1, n2)
    resolves(out.data)
    assert new in out.added


def in_section(parts: dict, name: str, to: int, section: int) -> dict:
    """The slide *name* moved to the place *to* and into the section numbered *section*."""
    number = next(entry.get("id") for entry, part in zip(etree.fromstring(parts[DECK]).find(tag("p:sldIdLst")),
                                                         slides_of(parts)) if part == name)
    out = moved_slide(parts, name, to)
    order = {entry.get("id"): at for at, entry in enumerate(etree.fromstring(out[DECK]).find(tag("p:sldIdLst")))}

    def change(root):
        item = next(item for item in root.iter(f"{{{P14}}}sldId") if item.get("id") == number)
        listed = list(root.iter(f"{{{P14}}}section"))[section].find(f"{{{P14}}}sldIdLst")
        listed.append(item)
        listed[:] = sorted(listed, key=lambda item: order[item.get("id")])
    return changed_parts(out, (DECK, change))


def test_a_move_to_another_section_is_undone_or_saved_late_beside_a_new_slide():
    deck = tied_pptx()
    n0 = as_editor_writes(deck)
    n1 = in_section(n0, slide(2), 5, 1)
    moved = splice(deck, n0, n1).data
    n2, new = added_slide(n1, 9, "나중 쪽")
    out = in_file(splice(moved, n1, n2).data, moved, deck, pristine=deck).data
    resolves(out)
    rest = [slide(number) for number in range(4, 13)]
    assert sections(out) == [("앞", [slide(1), slide(2), slide(3)]), ("뒤", [*rest[:6], new, *rest[6:]])]
    # The owner's move, saved after the agent added a slide.
    late = in_file(splice(deck, n0, added_slide(n0, 9, "나중 쪽")[0]).data, deck, moved, pristine=deck).data
    assert sections(late) == sections(splice(moved, n1, n2).data)
    assert slides_of(parts_of(late)) == slides_of(n2)


def test_a_move_meets_another_section_list():
    """The file moved the same slide elsewhere, or took the sections away."""
    deck = tied_pptx()
    n0 = as_editor_writes(deck)
    moved = splice(deck, n0, in_section(n0, slide(2), 5, 1)).data

    def none(root):
        root.remove(root.find(tag("p:extLst")))
    last = in_section(n0, slide(3), 2, 1)
    for theirs in (in_section(n0, slide(2), 8, 1), changed_parts(n0, (DECK, none))):
        with pytest.raises(SpliceConflict):
            in_file(splice(deck, n0, theirs).data, deck, moved)
    # Another slide put into the other section stays there.
    both = in_file(splice(deck, n0, last).data, deck, splice(deck, n0, in_section(n0, slide(1), 2, 1)).data)
    assert sections(both.data)[0] == ("앞", [slide(2)])


def test_a_layout_undone_is_refused_not_skipped():
    deck = korean_pptx()

    def other_layout(root):
        entry = next(entry for entry in root if entry.get("Type").endswith("/slideLayout"))
        entry.set("Target", "../slideLayouts/slideLayout7.xml")
    n0 = zipped(changed_parts(parts_of(deck), (rels_of(slide(4)), other_layout)))
    later = splice(n0, as_editor_writes(n0), moved_slide(as_editor_writes(n0), slide(2), 5)).data
    with pytest.raises(ReceivedFileError, match=f"the editor changed {re.escape(rels_of(slide(4)))}"):
        in_file(later, n0, deck)


@pytest.mark.parametrize("number", [6, 12])
def test_a_slide_undone_after_its_name_was_given_again_is_a_conflict(number):
    """After a reload the editor names a new slide like the deleted last one. The slide that comes
    back is another, so the undo must not pass for done."""
    deck = korean_pptx()
    n0 = as_editor_writes(deck)
    n1 = n0
    for last in range(12, number - 1, -1):
        n1 = deleted_slide(n1, slide(last))
    first = splice(deck, n0, n1).data
    n2, new = added_slide(n1, 2, "새 쪽")
    assert new == slide(number)
    second = splice(first, n1, n2).data
    with pytest.raises(SpliceConflict) as conflict:
        in_file(second, first, deck, pristine=deck)
    assert (conflict.value.ref, conflict.value.text) == ("s3", "새 쪽")
    # The new slide taken away again, the old ones come back.
    third = splice(second, n2, deleted_slide(n2, new)).data
    assert slides_of(parts_of(in_file(third, first, deck).data)) == slides_of(n0)


# The dispatch


def test_the_package_splice_takes_a_deck():
    n0 = as_editor_writes(korean_pptx())
    out = splice(korean_pptx(), n0, changed_parts(n0, (slide(4), typed("예산 표", "예산"))))
    assert out.parts == [slide(4)]
    check_written(out.data, korean_pptx(), "pptx")
    with pytest.raises(ValueError, match="no rewrites"):
        splice(korean_pptx(), n0, n0, rewrites=[Rewrite("checkbox", name="x", checked=True)])
