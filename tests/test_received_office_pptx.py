"""What ONLYOFFICE saves of a deck, put on the file as received (received/office_pptx.py)."""
from __future__ import annotations

import copy
import re

import pytest
from lxml import etree

from html_mcp_web.received import office
from html_mcp_web.received.package import ReceivedFileError
from html_mcp_web.received.pptx_save import splice_pptx
from tests.furnished import furnished_pptx
from tests.office_writer import A, P, as_office_deck
from tests.received_pptx import (
    added_slide, copied_slide, deleted_slide, korean_pptx, led_to, moved_slide, parts_of, rels_of, slides_of, zipped)

R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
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


def test_what_the_editor_leaves_out_and_renames_stays_in_the_file() -> None:
    """Slides named by their order, no embedded font, printer settings, thumbnail or comments of the present
    kind, and the slide's number written in its field."""
    data = furnished_pptx()
    parts = parts_of(data)
    order = slides_of(parts)
    names = {name: f"ppt/slides/slide{index + 1}.xml" for index, name in enumerate(order)}
    names |= {rels_of(old): rels_of(new) for old, new in names.items()}
    left_out = re.compile(r".*(fntdata|printerSettings\d|thumbnail|authors|modernComment).*")

    def output(edit):
        made = parts_of(as_office_deck(parts, edit))
        links = made["ppt/_rels/presentation.xml.rels"].decode()
        made["ppt/_rels/presentation.xml.rels"] = re.sub(r"slides/slide\d+\.xml", lambda found: names[f"ppt/{found[0]}"][4:], links).encode()
        return zipped({names.get(name, name): part for name, part in made.items() if not left_out.fullmatch(name)})

    def numbered(pages):
        for index, name in enumerate(order):
            for field in pages[name].iter(f"{{{A}}}fld"):
                field.find(f"{{{A}}}t").text = str(index + 1)

    def typed(pages):
        numbered(pages)
        first_text(pages["ppt/slides/slide2.xml"], "예산 검토").text = "예산 검토함"

    after = splice_pptx(data, data, office.as_the_file(data, output(numbered), output(typed)), mode="editor", pristine=data).data
    now = parts_of(after)
    assert list(now) == list(parts) and [name for name in parts if now[name] != parts[name]] == ["ppt/slides/slide2.xml"]
    assert "예산 검토함" in now["ppt/slides/slide2.xml"].decode()


def test_comments_go_with_their_slide_and_no_new_one_is_dropped() -> None:
    def commented(parts, slide: str, *said: str):
        name = "ppt/comments/comment1.xml"
        rels = parts[rels_of(slide)].replace(b"</Relationships>", (
            '<Relationship Id="rId98" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" '
            'Target="../comments/comment1.xml"/></Relationships>').encode())
        listed = "".join(f'<p:cm authorId="1" dt="2026-12-01T00:00:00Z" idx="{at}"><p:text>{one}</p:text></p:cm>' for at, one in enumerate(said))
        return {**parts, rels_of(slide): rels, name: f'<p:cmLst xmlns:p="{P}">{listed}</p:cmLst>'.encode()}

    slide = "ppt/slides/slide5.xml"
    before = as_office_deck(commented(PARTS, slide, "one"))
    assert slides_of(parts_of(saved(parts=deleted_slide(PARTS, slide), before=before))) == [one for one in slides_of(PARTS) if one != slide]
    with pytest.raises(ReceivedFileError, match="a comment put in"):
        saved(parts=commented(PARTS, slide, "one", "two"), before=before)


@pytest.mark.parametrize("name", ["ppt/slides/slide2.xml", "ppt/slides/slide9.xml"])
def test_a_copy_changed_before_the_save_is_the_files_slide_with_that_change(name: str) -> None:
    """Slide 2 has notes, a link and pictures, slide 9 animations: none of it is made anew."""
    parts, copy = copied_slide(PARTS, name)

    def typed(pages):
        next(one for one in pages[copy].iter(f"{{{A}}}t") if (one.text or "").strip()).text += " 새 글"

    after = parts_of(saved(typed, parts))
    order = slides_of(after)
    made = order[order.index(name) + 1]
    assert after[name] == PARTS[name] and made not in PARTS
    words = lambda xml: re.sub(r"<[^>]+>", "", xml.decode()).strip()  # noqa: E731
    assert words(after[made]).replace(" 새 글", "") == words(PARTS[name]) and " 새 글" in words(after[made])
    shapes = lambda xml: re.findall(r'<p:cNvPr id="\d+" name="[^"]*"', xml.decode())  # noqa: E731
    assert shapes(after[made]) == shapes(PARTS[name])
    assert (b"<p:timing" in after[made]) == (b"<p:timing" in PARTS[name])
    kinds = lambda xml: sorted(re.findall(r'relationships/(\w+)"', xml.decode()))  # noqa: E731
    assert kinds(after[rels_of(made)]) == kinds(PARTS[rels_of(name)])


def test_a_copied_picture_keeps_its_drawing_in_svg() -> None:
    """The editor writes the copy of a picture without the drawing in SVG the picture had."""
    svg = "http://schemas.microsoft.com/office/drawing/2016/SVG/main"
    slide = next(name for name in slides_of(PARTS) if b"<p:pic>" in PARTS[name] and b"<p:timing" not in PARTS[name])
    root = etree.fromstring(PARTS[slide])
    blip = next(root.iter(f"{{{P}}}pic")).find(f".//{{{A}}}blip")
    for old in blip:
        blip.remove(old)
    blip.append(etree.fromstring(f'<a:extLst xmlns:a="{A}"><a:ext uri="{{96DAC541-7B7A-43D3-8B79-37D633B846F1}}"><s:svgBlip xmlns:s="{svg}" '
                                 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:embed="rId97"/></a:ext></a:extLst>'))
    rels = PARTS[rels_of(slide)].replace(b"</Relationships>", (
        '<Relationship Id="rId97" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
        'Target="../media/drawn.svg"/></Relationships>').encode())
    types = PARTS["[Content_Types].xml"].replace(b"<Default ", b'<Default Extension="svg" ContentType="image/svg+xml"/><Default ', 1)
    parts = {**PARTS, slide: etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True), rels_of(slide): rels,
             "[Content_Types].xml": types, "ppt/media/drawn.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>"}
    data, (twice, copy) = zipped(parts), copied_slide(parts, slide)

    def bare(pages):
        for one in list(pages[copy].iter(f"{{{svg}}}svgBlip")):
            extensions = one.getparent().getparent()
            extensions.getparent().remove(extensions)

    after = parts_of(splice_pptx(data, data, office.as_the_file(data, as_office_deck(parts), as_office_deck(twice, bare)),
                                 mode="editor", pristine=data).data)
    order = slides_of(after)
    made = order[order.index(slide) + 1]
    assert after[slide] == parts[slide] and b"svgBlip" in after[made] and b"drawn.svg" in after[rels_of(made)]


def test_a_new_slide_is_no_copy_of_one_with_the_same_empty_boxes() -> None:
    """Slide 9 has animations and notes of its own, and an empty box as the new slide has."""
    first, animated = slides_of(PARTS)[0], "ppt/slides/slide9.xml"

    def boxed(parts, *slides):
        out = dict(parts)
        for name in slides:
            root = etree.fromstring(out[name])
            tree = root.find(f".//{{{P}}}spTree")
            tree.append(etree.fromstring(
                f'<p:sp xmlns:p="{P}" xmlns:a="{A}"><p:nvSpPr><p:cNvPr id="77" name="Empty"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
                '<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>'))
            out[name] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        return out

    parts = boxed(PARTS, first, animated)
    more, new = added_slide(parts, 1, "처음 쓰는 제목")
    more, data = boxed(more, new), zipped(parts)
    after = parts_of(splice_pptx(data, data, office.as_the_file(data, as_office_deck(parts), as_office_deck(more)), mode="editor", pristine=data).data)
    made = slides_of(after)[1]
    assert "처음 쓰는 제목" in after[made].decode() and b"<p:timing" not in after[made]
    layout = lambda some, name: re.search(r"slideLayout\d+\.xml", some[rels_of(name)].decode())[0]  # noqa: E731
    assert layout(after, made) == layout(more, new) and b"notesSlide" not in after[rels_of(made)]
    assert [name for name in parts if name.startswith("ppt/slides/") and after[name] != parts[name]] == []


def test_words_put_beside_others_whose_look_changes_too_take_the_new_one() -> None:
    slide = "ppt/slides/slide2.xml"

    def edited(pages):
        text = first_text(pages[slide], "추진 계획을")
        look = text.getparent().find(f"{{{A}}}rPr")
        if look is None:
            look = etree.Element(f"{{{A}}}rPr")
            text.getparent().insert(0, look)
        look.set("sz", "4100")
        text.text = f"새 {text.text}"

    after = etree.fromstring(parts_of(saved(edited))[slide])
    run = next(one for one in after.iter(f"{{{A}}}r") if "추진 계획을" in "".join(one.itertext()))
    assert "".join(run.itertext()).startswith("새 ") and run.find(f"{{{A}}}rPr").get("sz") == "4100"


def test_a_setting_of_a_box_is_kept_where_the_layout_says_another() -> None:
    slide = "ppt/slides/slide1.xml"
    fitted = {"vertOverflow": "overflow", "horzOverflow": "overflow", "vert": "horz", "wrap": "square", "lIns": "91440", "numCol": "1",
              "fromWordArt": "0", "anchor": "t", "compatLnSpc": "0"}  # the title's own is in the middle

    def on_top(pages):
        shape(pages[slide], "Title 1").find(f".//{{{A}}}bodyPr").attrib.update(fitted)

    after = etree.fromstring(parts_of(saved(on_top))[slide])
    assert dict(shape(after, "Title 1").find(f".//{{{A}}}bodyPr").attrib) == {"anchor": "t"}


def test_a_slide_emptied_and_filled_again_is_the_same_slide() -> None:
    slide = "ppt/slides/slide2.xml"
    first = as_office_deck(PARTS)

    def emptied(pages):  # its boxes are new ones
        tree = pages[slide].find(f"{{{P}}}cSld/{{{P}}}spTree")
        for number, one in enumerate(list(tree)[2:]):
            if one.find(f".//{{{P}}}ph") is None:
                tree.remove(one)
                continue
            one.find(f".//{{{P}}}cNvPr").set("id", str(77_000_000 + number))
            for text in one.iter(f"{{{A}}}t"):
                text.text = ""

    without = saved(emptied)
    assert slides_of(parts_of(without)) == slides_of(PARTS)
    assert parts_of(without)[rels_of(slide)] == PARTS[rels_of(slide)]
    back = saved(data=without, before=as_office_deck(PARTS, emptied), seen=(DECK, first))
    assert slides_of(parts_of(back)) == slides_of(PARTS) and parts_of(back)[slide] == PARTS[slide]


def test_a_slide_emptied_and_drawn_on_in_one_save_keeps_its_notes() -> None:
    slide = "ppt/slides/slide2.xml"

    def redrawn(pages):
        tree = pages[slide].find(f"{{{P}}}cSld/{{{P}}}spTree")
        del tree[2:]
        tree.append(etree.fromstring(
            f'<p:sp xmlns:p="{P}" xmlns:a="{A}"><p:nvSpPr><p:cNvPr id="77000001" name="Drawn"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr>'
            '<a:xfrm><a:off x="0" y="0"/><a:ext cx="900000" cy="900000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            "<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>Drawn</a:t></a:r></a:p></p:txBody></p:sp>"))

    after = parts_of(saved(redrawn))
    assert slides_of(after) == slides_of(PARTS) and after[rels_of(slide)].count(b"notesSlide") == PARTS[rels_of(slide)].count(b"notesSlide") > 0
    assert "Drawn" in after[slide].decode()


def test_a_slide_emptied_beside_another_empty_one_keeps_its_notes() -> None:
    slide = "ppt/slides/slide2.xml"

    def emptied(root, first):
        tree = root.find(f"{{{P}}}cSld/{{{P}}}spTree")
        for number, one in enumerate(list(tree)[2:]):
            if one.find(f".//{{{P}}}ph") is None:
                tree.remove(one)
                continue
            one.find(f".//{{{P}}}cNvPr").set("id", str(first + number))
            for text in one.iter(f"{{{A}}}t"):
                text.text = ""

    parts, twin = copied_slide(PARTS, slide)
    root = etree.fromstring(parts[twin])
    emptied(root, 40)
    parts = {**parts, twin: etree.tostring(root)}
    deck = zipped(parts)
    after = parts_of(office.as_the_file(deck, as_office_deck(parts), as_office_deck(parts, lambda pages: emptied(pages[slide], 77_000_000))))
    assert slides_of(after) == slides_of(parts) and after[rels_of(slide)] == parts[rels_of(slide)]


def test_comments_the_editor_dropped_and_shows_again_are_not_new() -> None:
    slide, name = "ppt/slides/slide5.xml", "ppt/comments/comment1.xml"
    rels = PARTS[rels_of(slide)].replace(b"</Relationships>", (
        '<Relationship Id="rId98" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" '
        'Target="../comments/comment1.xml"/></Relationships>').encode())
    whole = {**PARTS, rels_of(slide): rels, name: (f'<p:cmLst xmlns:p="{P}"><p:cm authorId="1" dt="2026-12-01T00:00:00Z" idx="1">'
                                                   "<p:text>one</p:text></p:cm></p:cmLst>").encode()}
    saved(parts=whole, seen=(DECK, as_office_deck(whole)))


def in_sections(data: bytes) -> bytes:
    """*data* with its slides in two sections, the second from its fourth slide on, and the fourth in a custom show."""
    parts = parts_of(data)
    entries = re.findall(rb'<p:sldId [^>]*?\bid="(\d+)"[^>]*?r:id="(\w+)"', parts["ppt/presentation.xml"])
    section = b"".join(
        b'<p14:section name="%s" id="{0000000%d-0000-0000-0000-000000000000}"><p14:sldIdLst>%s</p14:sldIdLst></p14:section>' % (
            name, at, b"".join(b'<p14:sldId id="%s"/>' % one for one, _ in some))
        for at, (name, some) in enumerate([(b"One", entries[:3]), (b"Two", entries[3:])]))
    show = b'<p:custShowLst><p:custShow name="Short" id="0"><p:sldLst><p:sld r:id="%s"/><p:sld r:id="%s"/></p:sldLst></p:custShow></p:custShowLst>' % (
        entries[1][1], entries[3][1])
    root = etree.fromstring(parts["ppt/presentation.xml"])
    space = f'xmlns:p="{P}" xmlns:r="{R}"'.encode()
    root.find(f"{{{P}}}notesSz").addnext(etree.fromstring(show.replace(b"<p:custShowLst", b"<p:custShowLst " + space, 1)))
    lists = root.find(f"{{{P}}}extLst")
    if lists is None:
        lists = etree.SubElement(root, f"{{{P}}}extLst")
    lists.append(etree.fromstring(
        b'<p:ext xmlns:p="%s" uri="{521415D9-36F7-43E2-AB2F-B90AF26B5E84}"><p14:sectionLst xmlns:p14='
        b'"http://schemas.microsoft.com/office/powerpoint/2010/main">%s</p14:sectionLst></p:ext>' % (P.encode(), section)))
    parts["ppt/presentation.xml"] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return zipped(parts)


@pytest.mark.parametrize("change", ["deleted", "moved"])
def test_a_slide_deleted_or_moved_and_back_is_in_its_section_and_its_custom_show(change: str) -> None:
    deck = in_sections(DECK)
    whole = parts_of(deck)
    slide = slides_of(whole)[3]
    changed = deleted_slide(whole, slide) if change == "deleted" else moved_slide(whole, slide, 1)
    first, without = as_office_deck(whole), as_office_deck(changed)
    gone = splice_pptx(deck, deck, office.as_the_file(deck, first, without), mode="editor", pristine=deck).data
    told = office.as_the_file(gone, without, first, (deck, first))
    back = parts_of(splice_pptx(gone, gone, told, mode="editor", pristine=deck).data)

    def places(parts):
        """The slides of each section and show."""
        root, links = etree.fromstring(parts["ppt/presentation.xml"]), led_to(parts, "ppt/presentation.xml")
        by_id = {one.get("id"): one.get(f"{{{R}}}id") for one in root.iter(f"{{{P}}}sldId")}
        return ([[links[by_id[one.get("id")]] for one in section.iter("{*}sldId")] for section in root.iter("{*}section")],
                [links[one.get(f"{{{R}}}id")] for one in root.iter(f"{{{P}}}sld")])

    assert places(back) == places(whole)
    assert sorted(led_to(back, "ppt/presentation.xml").values()) == sorted(led_to(whole, "ppt/presentation.xml").values())


def test_a_slide_changed_deleted_and_back_is_the_files_with_that_change() -> None:
    slide, first = "ppt/slides/slide9.xml", as_office_deck(PARTS)

    def typed(pages):
        first_text(pages[slide], "").text += " more"

    changed_first = saved(typed)
    without = as_office_deck(deleted_slide(PARTS, slide))
    gone = office.as_the_file(changed_first, as_office_deck(PARTS, typed), without, (DECK, first))
    back = parts_of(office.as_the_file(gone, without, as_office_deck(PARTS, typed), (DECK, first)))
    assert slides_of(back) == slides_of(PARTS)
    now, meant, was = (etree.tostring(etree.fromstring(side[slide]), method="c14n") for side in (back, parts_of(changed_first), PARTS))
    assert now == meant != was


@pytest.mark.parametrize("said", ["Other notes", "Notes of the copy"])
def test_a_copied_slide_has_the_notes_it_shows(said: str) -> None:
    def noting(parts, slide, words):
        notes = next(name for name in led_to(parts, slide).values() if "notesSlides/" in name)
        root = etree.fromstring(parts[notes])
        texts = [one for body in root.iter(f"{{{P}}}sp") if body.find(f".//{{{P}}}ph[@type='body']") is not None for one in body.iter(f"{{{A}}}t")]
        for one in texts:
            one.text = ""
        texts[0].text = words
        return {**parts, notes: etree.tostring(root)}

    slide = next(name for name in slides_of(PARTS) if any("notesSlides/" in one for one in led_to(PARTS, name).values()))
    base, twin = copied_slide(PARTS, slide)  # looks like the first, and has notes of its own
    base = noting(base, twin, "Other notes")
    now, copy = copied_slide(base, twin)

    def other_numbers(pages):
        for name in (copy, next(name for name in led_to(now, copy).values() if "notesSlides/" in name)):
            for one in pages[name].iter(f"{{{P}}}cNvPr"):
                if int(one.get("id")) > 1000:
                    one.set("id", str(int(one.get("id")) + 5_000_000))

    after = parts_of(office.as_the_file(zipped(base), as_office_deck(base), as_office_deck(noting(now, copy, said), other_numbers)))
    at = slides_of(after).index(slide)
    notes = [next(name for name in led_to(after, one).values() if "notesSlides/" in name) for one in slides_of(after)[at:at + 3]]
    assert len(set(notes)) == 3
    told = ["".join(etree.fromstring(after[one]).itertext(f"{{{A}}}t")) for one in notes]
    assert "Other notes" in told[1] and said in told[2] and "Other notes" not in told[0]


def test_words_typed_on_a_new_slide_with_the_templates_number_box_are_saved() -> None:
    slide = next(name for name in slides_of(PARTS) if b'type="sldNum"' in PARTS[name])

    def box(root):
        return next(one for one in root.iter(f"{{{P}}}sp") if one.find(f".//{{{P}}}ph[@type='sldNum']") is not None)

    def said(root, title):
        number = box(root)
        for one in [one for one in root.iter(f"{{{A}}}t") if number not in one.iterancestors()]:
            one.text, title = title, ""

    root = etree.fromstring(PARTS[slide])
    said(root, "")
    parts = {**PARTS, slide: etree.tostring(root)}
    deck = zipped(parts)

    def lacking(pages, title=""):  # the save of the new slide put the box on it, the editor has none
        said(pages[slide], title)
        box(pages[slide]).getparent().remove(box(pages[slide]))

    told = office.as_the_file(deck, as_office_deck(parts, lacking), as_office_deck(parts, lambda pages: lacking(pages, "New title")))
    after = parts_of(told)[slide].decode()
    assert "New title" in after and 'type="sldNum"' in after


def test_a_line_feed_in_the_text_is_not_doubled_by_a_new_look() -> None:
    slide = "ppt/slides/slide1.xml"
    deck = zipped({**PARTS, slide: PARTS[slide].replace(b"<a:r><a:t>", b"<a:r><a:t>One\ntwo</a:t></a:r><a:r><a:t>", 1)})
    parts = parts_of(deck)

    def as_shown(pages):  # the editor makes a break of it
        run = first_text(pages[slide], "One").getparent()
        rest, line = copy.deepcopy(run), etree.Element(f"{{{A}}}br")
        first_text(run, "One").text, first_text(rest, "two").text = "One", "two"
        run.addnext(line)
        line.addnext(rest)

    def slanted(pages):
        as_shown(pages)
        body = first_text(pages[slide], "One").getparent().getparent()
        for one in body.iter(f"{{{A}}}r", f"{{{A}}}br"):
            look = one.find(f"{{{A}}}rPr")
            if look is None:
                look = etree.Element(f"{{{A}}}rPr")
                one.insert(0, look)
            look.set("i", "1")

    after = parts_of(saved(slanted, parts, data=deck, before=as_office_deck(parts, as_shown)))[slide].decode()
    root = etree.fromstring(after.encode())
    paragraph = first_text(root, "One").getparent().getparent()
    assert len(paragraph.findall(f"{{{A}}}br")) == 1 and "\n" not in "".join(paragraph.itertext(f"{{{A}}}t"))


@pytest.mark.parametrize("said", ["", "<p:txBody><a:bodyPr/><a:p><a:r><a:t>Box %d</a:t></a:r></a:p></p:txBody>"])
def test_shapes_put_into_a_group_are_the_files_and_not_doubled(said: str) -> None:
    slide = "ppt/slides/slide2.xml"
    boxes = "".join(
        f'<p:sp><p:nvSpPr><p:cNvPr id="{at}" name="Box {at}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="{at}000" y="0"/>'
        f'<a:ext cx="900" cy="900"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>{said and said % at}</p:sp>'
        for at in (91, 92, 93))
    deck = zipped({**PARTS, slide: PARTS[slide].replace(b"</p:spTree>", boxes.encode() + b"</p:spTree>")})
    parts = parts_of(deck)
    group = (f'<p:grpSp xmlns:p="{P}" xmlns:a="{A}"><p:nvGrpSpPr><p:cNvPr id="77565096" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr>'
             '<a:xfrm><a:off x="91000" y="0"/><a:ext cx="1900" cy="900"/><a:chOff x="91000" y="0"/><a:chExt cx="1900" cy="900"/></a:xfrm></p:grpSpPr></p:grpSp>')

    def grouped(pages):
        tree = pages[slide].find(f".//{{{P}}}spTree")
        made = etree.fromstring(group)
        for name in ("Box 91", "Box 92"):
            made.append(shape(pages[slide], name))
        tree.append(made)

    tree = etree.fromstring(parts_of(saved(grouped, parts, data=deck, before=as_office_deck(parts)))[slide]).find(f".//{{{P}}}spTree")
    names = [one.get("name") for one in tree.iter(f"{{{P}}}cNvPr")]
    assert [names.count(f"Box {at}") for at in (91, 92, 93)] == [1, 1, 1]
    assert [one.get("id") for one in tree.find(f"{{{P}}}grpSp").iter(f"{{{P}}}cNvPr")][1:] == ["91", "92"]


def test_a_slide_with_all_on_it_grouped_is_the_same_slide() -> None:
    slide = "ppt/slides/slide10.xml"

    def grouped(pages):
        tree = pages[slide].find(f".//{{{P}}}spTree")
        made = etree.fromstring(f'<p:grpSp xmlns:p="{P}"><p:nvGrpSpPr><p:cNvPr id="77565096" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:grpSp>')
        made.extend(tree.findall(f"{{{P}}}sp") + tree.findall(f"{{{P}}}pic") + tree.findall(f"{{{P}}}graphicFrame"))
        tree.append(made)

    assert changed(saved(grouped)) == [slide]


def test_a_slide_moved_while_another_is_deleted_is_found_by_what_it_shows() -> None:
    """The editor names the slides' parts by their order, so that the last name is gone."""
    slides = slides_of(PARTS)
    told = parts_of(as_office_deck(moved_slide(deleted_slide(PARTS, slides[1]), slides[-1], 1)))
    last, free = (name.rpartition("/")[2] for name in (slides[-1], slides[1]))
    told = {name.replace(last, free): data.replace(f"/{last}".encode(), f"/{free}".encode()) for name, data in told.items()}
    after = parts_of(office.as_the_file(DECK, as_office_deck(PARTS), zipped(told)))
    assert slides_of(after) == [slides[0], slides[-1], *slides[2:-1]]


def test_a_table_the_editor_left_a_row_short_in_is_refused() -> None:
    """As it does when a column is deleted that merged cells reach over; PowerPoint takes the file for a broken one."""
    def short(pages):
        row = pages["ppt/slides/slide4.xml"].findall(f".//{{{A}}}tr")[-1]
        row.remove(row.findall(f"{{{A}}}tc")[-1])

    with pytest.raises(ReceivedFileError, match="fewer or more cells"):
        saved(short)


def test_an_alternative_text_given_to_a_shape_of_a_copied_slide_is_kept() -> None:
    slide = "ppt/slides/slide2.xml"
    now, twin = copied_slide(PARTS, slide)

    def described(pages):
        for one in pages[twin].iter(f"{{{P}}}cNvPr"):
            if int(one.get("id")) > 1000:
                one.set("id", str(int(one.get("id")) + 5_000_000))
        next(one for one in pages[twin].iter(f"{{{P}}}cNvPr") if one.get("name")).set("descr", "What it shows")

    after = parts_of(saved(described, now))
    made = slides_of(after)[slides_of(after).index(slide) + 1]
    assert b'descr="What it shows"' in after[made] and b'descr="What it shows"' not in after[slide]
