"""An editor's save of a PowerPoint deck spliced into the received file: only the elements that
changed are written, what the editor drops on its own is never lost, and what a save cannot write
is refused by name.

The edits are written here as trees that say what @pptx-editor.dev/core 0.9.1 wrote for each (the
line counts are its own); the editor itself runs in the host's tests."""
import copy
import difflib
import posixpath
from collections import Counter

import pytest

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.graft import SpliceConflict  # noqa: E402
from html_mcp_web.received.package import NOT_RECEIVABLE, Package, ReceivedFileError, sniff  # noqa: E402
from html_mcp_web.received.pptx_save import check_written_pptx, splice_pptx  # noqa: E402
from tests.received import hard_docx, hard_hwpx  # noqa: E402
from tests.received_pptx import (  # noqa: E402
    OFFICE, as_editor_writes, element, korean_pptx, libreoffice_form, parts_of, picture, saved, shape, tag, typed,
    zipped)

THEME, DECK, TYPES = "ppt/theme/theme1.xml", "ppt/presentation.xml", "[Content_Types].xml"


def slide(number: int) -> str:
    return f"ppt/slides/slide{number}.xml"


def rels(number: int) -> str:
    return f"ppt/slides/_rels/slide{number}.xml.rels"


def lines(before: bytes, after: bytes) -> int:
    """How many lines a diff of the two parts has, one element or text to a line."""
    a, b = (data.decode().replace("><", ">\n<").splitlines() for data in (before, after))
    return sum(line[:1] in "+-" and line[:3] not in ("+++", "---")
               for line in difflib.unified_diff(a, b, n=0, lineterm=""))


def changed(before: bytes, after: bytes) -> dict[str, int]:
    """The parts that differ, with the lines each differs by, 0 for one added."""
    a, b = parts_of(before), parts_of(after)
    assert [name for name in b if name in a] == list(a), "a part is gone or moved"
    return {name: lines(a[name], b[name]) if name in a else 0 for name in b if a.get(name) != b[name]}


def edit(deck: bytes, *edits, **more) -> bytes:
    """*deck* with the editor's save of *edits* spliced in."""
    parts = as_editor_writes(deck)
    return splice_pptx(deck, zipped(parts), saved(parts, *edits, **more), mode="editor").data


def refusal(deck: bytes, *edits, **more) -> str:
    with pytest.raises(ReceivedFileError) as raised:
        edit(deck, *edits, **more)
    assert "nothing was saved" in str(raised.value)
    return str(raised.value)


def linked(number: str, kind: str, target: str, outside: bool = False):
    """An edit of a .rels part that adds a relationship, or gives the id *number* to this one."""
    def change(root):
        for old in [entry for entry in root if entry.get("Id") == number]:
            root.remove(old)
        entry = etree.SubElement(root, f"{{{etree.QName(root).namespace}}}Relationship", Id=number,
                                 Type=f"{OFFICE}/{kind}", Target=target)
        if outside:
            entry.set("TargetMode", "External")
    return change


def unlinked(number: str):
    def change(root):
        root.remove(next(entry for entry in root if entry.get("Id") == number))
    return change


def gone(number: int):
    def change(root):
        found = shape(root, number)
        found.getparent().remove(found)
    return change


def new_picture(link: str, number: int = 50):
    return lambda root: root.find(f".//{tag('p:spTree')}").append(element(
        f'<p:pic><p:nvPicPr><p:cNvPr id="{number}" name="Picture"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill>'
        f'<a:blip r:embed="{link}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="0" y="0"/>'
        '<a:ext cx="9" cy="9"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'))


# What a save writes


def test_one_word_changes_one_text():
    out = edit(korean_pptx(), (slide(2), typed("추진 계획을", "올해 계획을")))
    assert changed(korean_pptx(), out) == {slide(2): 2}
    assert parts_of(out)[slide(2)] == parts_of(korean_pptx())[slide(2)].replace("추진 계획을".encode(),
                                                                             "올해 계획을".encode())


def test_notes_are_written_too():
    notes = "ppt/notesSlides/notesSlide1.xml"
    assert changed(korean_pptx(), edit(korean_pptx(), (notes, typed("먼저", "나중에")))) == {notes: 2}


def fitted(root, number: int, scale: str | None):
    settings = shape(root, number).find(f".//{tag('a:bodyPr')}")
    for old in settings.findall(tag("a:normAutofit")):
        settings.remove(old)
    if scale is not None:
        settings.append(element(f'<a:normAutofit fontScale="{scale}"/>'))


def height(root, number: int, value: int):
    shape(root, number).find(f".//{tag('a:ext')}[@cy]").set("cy", str(value))


def test_fit_values_follow_only_the_edited_shape():
    def typed_in_the_title(root):
        typed("자동 맞춤", "맞춤")(root)
        fitted(root, 2, "90000")
        fitted(root, 3, "47500")
        height(root, 4, 640080)

    out = edit(korean_pptx(), (slide(3), typed_in_the_title))
    assert changed(korean_pptx(), out) == {slide(3): 6}
    before, after = (etree.fromstring(parts_of(data)[slide(3)]) for data in (korean_pptx(), out))
    for number in (3, 4):
        assert etree.tostring(shape(before, number)) == etree.tostring(shape(after, number))

    # The editor's outputs keep the values the file did not take. A later edit writes the last.
    parts = as_editor_writes(korean_pptx())
    first = saved(parts, (slide(3), typed_in_the_title))

    def later(root):
        typed_in_the_title(root)
        typed("높이가", "키가")(root)
        fitted(root, 3, "45000")

    again = splice_pptx(out, first, saved(parts, (slide(3), later)), mode="editor").data
    after = etree.fromstring(parts_of(again)[slide(3)])
    assert shape(after, 4).find(f".//{tag('a:ext')}[@cy]").get("cy") == "640080"
    assert shape(after, 3).find(f".//{tag('a:normAutofit')}").get("fontScale") == "55000"
    assert changed(out, again) == {slide(3): 4}


def test_a_tables_frame_follows_its_table():
    assert changed(korean_pptx(), edit(korean_pptx(), (slide(4), lambda root: height(root, 3, 1)))) == {}

    def typed_in_a_cell(root):
        typed("장비비", "장비비와 운송비")(root)
        height(root, 3, 2834640)
    assert changed(korean_pptx(), edit(korean_pptx(), (slide(4), typed_in_a_cell))) == {slide(4): 4}


def test_a_choice_of_fitting_is_the_owners_and_is_written():
    def none(root):
        settings = shape(root, 3).find(f".//{tag('a:bodyPr')}")
        settings.remove(settings[0])
        settings.append(element("<a:noAutofit/>"))
    after = etree.fromstring(parts_of(edit(korean_pptx(), (slide(3), none)))[slide(3)])
    assert [kid.tag for kid in shape(after, 3).find(f".//{tag('a:bodyPr')}")] == [tag("a:noAutofit")]


def placed(number: int, **values):
    def change(root):
        for place in shape(root, number).iter(tag("a:off"), tag("a:ext")):
            for name, value in values.items():
                if name in place.attrib:
                    place.set(name, str(value))
    return change


def filled(root):
    shape(root, 4).find(f".//{tag('a:prstGeom')}").addnext(
        element('<a:solidFill><a:srgbClr val="FF0000"/></a:solidFill>'))


def outlined(root):
    shape(root, 4).find(f".//{tag('a:noFill')}").addnext(
        element('<a:ln><a:solidFill><a:srgbClr val="0000FF"/></a:solidFill></a:ln>'))


def to_front(number: int):
    def change(root):
        found = shape(root, number)
        found.getparent().append(found)
    return change


def new_box(root):
    root.find(f".//{tag('p:spTree')}").append(element(
        '<p:sp><p:nvSpPr><p:cNvPr id="5" name="TextBox 4"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm>'
        '<a:off x="635000" y="635000"/><a:ext cx="2540000" cy="508000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/>'
        '</a:prstGeom><a:noFill/></p:spPr><p:txBody><a:bodyPr wrap="square" rtlCol="0"><a:spAutoFit/></a:bodyPr>'
        '<a:lstStyle/><a:p><a:r><a:rPr lang="en-US" dirty="0"/><a:t>새 상자</a:t></a:r>'
        '<a:endParaRPr lang="en-US" dirty="0"/></a:p></p:txBody></p:sp>'))


@pytest.mark.parametrize("number, change, count", [
    pytest.param(4, placed(3, x=508000), 2, id="move"),
    pytest.param(3, placed(4, cx=3810000, cy=1143000), 2, id="resize"),
    pytest.param(5, filled, 3, id="fill"),
    pytest.param(3, outlined, 5, id="line colour"),
    pytest.param(3, to_front(3), 56, id="bring to front"),
    pytest.param(3, new_box, 30, id="new text box"),
])
def test_an_object_edit_writes_what_the_editor_wrote(number, change, count):
    out = edit(korean_pptx(), (slide(number), change))
    assert changed(korean_pptx(), out) == {slide(number): count}
    wanted = etree.fromstring(parts_of(korean_pptx())[slide(number)])
    change(wanted)
    assert (etree.tostring(etree.fromstring(parts_of(out)[slide(number)]), method="c14n", exclusive=True)
            == etree.tostring(wanted, method="c14n", exclusive=True))


def without_the_animated_text(root):
    gone(3)(root)
    root.remove(root.find(tag("p:timing")))


def test_deleting_an_animated_text_takes_its_animation():
    out = edit(korean_pptx(), (slide(9), without_the_animated_text))
    assert changed(korean_pptx(), out) == {slide(9): 157}
    root = etree.fromstring(parts_of(out)[slide(9)])
    there = {node.get("id") for node in root.iter(tag("p:cNvPr"))}
    assert not [node for node in root.iter(tag("p:spTgt")) if node.get("spid") not in there]
    assert "an animation" in refusal(korean_pptx(), (slide(9), gone(3)))  # left aimed at nothing


def test_another_shapes_animation_is_not_taken():
    assert "slide 9: the editor changed an animation" in refusal(
        korean_pptx(), (slide(9), lambda root: root.remove(root.find(tag("p:timing")))))

    def with_the_title(root):
        typed("차례로", "하나씩")(root)
        root.remove(root.find(tag("p:timing")))
    assert "an animation" in refusal(korean_pptx(), (slide(9), with_the_title))


def test_a_paragraph_added_moves_the_animations_after_it():
    def enter(root):
        first = shape(root, 3).find(f".//{tag('a:p')}")
        first.addnext(element("<a:p><a:r><a:t>사이</a:t></a:r></a:p>"))
        for mark in root.iter(tag("p:pRg")):
            if mark.get("st") == "1":
                mark.set("st", "2")
                mark.set("end", "2")
    root = etree.fromstring(parts_of(edit(korean_pptx(), (slide(9), enter)))[slide(9)])
    assert [mark.get("st") for mark in root.iter(tag("p:pRg"))] == ["0", "2"]
    assert [text.text for text in shape(root, 3).iter(tag("a:t"))] == ["첫째 항목", "사이", "둘째 항목"]


def test_a_deck_saved_by_libreoffice_keeps_its_own_spacing():
    deck = libreoffice_form(korean_pptx())
    assert b">        <" in parts_of(deck)[slide(2)] and b">        <" not in as_editor_writes(deck)[slide(2)]
    out = edit(deck, (slide(2), typed("추진 계획을", "올해 계획을")))
    assert parts_of(out)[slide(2)] == parts_of(deck)[slide(2)].replace("추진 계획을".encode(), "올해 계획을".encode())
    assert changed(deck, out) == {slide(2): 2}


# What is refused, by name


def test_an_equation_box_changed_only_where_programs_without_equations_look_is_refused():
    def other(root):
        choice, fallback = root.find(f".//{tag('mc:AlternateContent')}")
        next(fallback.iter(tag("a:t"))).text = "둘레는"
    message = refusal(korean_pptx(), (slide(12), other))
    assert message.startswith("slide 12 ('수식 상자'): the editor changed an equation box")


def test_an_equation_box_may_be_deleted_or_put_in_front():
    out = edit(korean_pptx(), (slide(12), lambda root: root.find(f".//{tag('p:spTree')}").remove(
        root.find(f".//{tag('mc:AlternateContent')}"))))
    assert b"AlternateContent" not in parts_of(out)[slide(12)]

    def front(root):
        tree = root.find(f".//{tag('p:spTree')}")
        tree.append(tree.find(tag("mc:AlternateContent")))
    root = etree.fromstring(parts_of(edit(korean_pptx(), (slide(12), front)))[slide(12)])
    box = root.find(f".//{tag('p:spTree')}")[-1]
    assert box.tag == tag("mc:AlternateContent") and box[0].nsmap[box[0].get("Requires")]


def recoloured(root):
    root.find(f".//{tag('a:accent1')}/{tag('a:srgbClr')}").set("val", "123456")


def test_a_changed_theme_or_slide_size_is_refused():
    assert THEME in refusal(korean_pptx(), (THEME, recoloured))
    assert DECK in refusal(korean_pptx(), (DECK, lambda root: root.find(tag("p:sldSz")).set("cx", "12192000")))


@pytest.mark.parametrize("name, old, new", [("ppt/diagrams/data1.xml", "심사", "평가"),
                                            ("ppt/diagrams/drawing1.xml", "심사", "평가"),
                                            ("ppt/charts/chart1.xml", "국내", "해외 외")])
def test_smartart_or_a_chart_changed_inside_is_refused(name, old, new):
    parts = as_editor_writes(korean_pptx())
    after = {**parts, name: parts[name].replace(old.encode(), new.encode())}
    assert after[name] != parts[name]
    with pytest.raises(ReceivedFileError, match=f"the editor changed {name}"):
        splice_pptx(korean_pptx(), zipped(parts), zipped(after), mode="editor")


def test_a_relationship_alone_does_not_give_smartart_another_part():
    frame = etree.fromstring(parts_of(korean_pptx())[slide(8)]).find(f".//{tag('dgm:relIds')}")
    style, colours = frame.get(tag("r:qs")), frame.get(tag("r:cs"))

    def swapped(root):
        for entry in root:
            entry.set("Id", {style: colours, colours: style}.get(entry.get("Id"), entry.get("Id")))
    assert "the editor changed a SmartArt drawing" in refusal(korean_pptx(), (rels(8), swapped))


def chart_link(root):
    root.find(f".//{tag('a:graphicData')}")[0].set(tag("r:id"), "rId1")


def second(root, number: int):
    again = copy.deepcopy(shape(root, number))
    again.find(f"*/{tag('p:cNvPr')}").set("id", "9")
    shape(root, number).addnext(again)


def without_the_field(root):
    field = root.find(f".//{tag('a:fld')}")
    field.getparent().remove(field)


@pytest.mark.parametrize("number, change, said", [
    pytest.param(6, chart_link, "a chart", id="chart"),
    pytest.param(8, lambda root: root.find(f".//{tag('dgm:relIds')}").set(tag("r:dm"), "rId1"), "a SmartArt drawing",
                 id="smartart"),
    pytest.param(1, without_the_field, "a field", id="field"),
    pytest.param(3, lambda root: root.set("show", "0"), "the slide's settings", id="hidden"),
    pytest.param(9, lambda root: root.remove(root.find(tag("mc:AlternateContent"))), "the slide's transition",
                 id="transition"),
    pytest.param(3, lambda root: root[0].insert(0, element("<p:bg><p:bgPr><a:noFill/><a:effectLst/></p:bgPr></p:bg>")),
                 "the slide's background", id="background"),
    pytest.param(7, lambda root: shape(root, 3).find(f".//{tag('p:ph')}").set("idx", "9"), "a shape's settings",
                 id="placeholder"),
    pytest.param(6, lambda root: second(root, 3), "a chart", id="new chart"),
])
def test_what_a_save_does_not_write_is_refused_by_name(number, change, said):
    message = refusal(korean_pptx(), (slide(number), change))
    assert message.startswith(f"slide {number}") and f"the editor changed {said}" in message


def with_object() -> bytes:
    """The deck with an embedded workbook on slide 6, number 8."""
    parts = parts_of(korean_pptx())
    parts[slide(6)] = parts[slide(6)].replace(b"</p:spTree>", (
        '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="8" name="개체 7"/><p:cNvGraphicFramePr/><p:nvPr/>'
        '</p:nvGraphicFramePr><p:xfrm><a:off x="1" y="1"/><a:ext cx="9" cy="9"/></p:xfrm><a:graphic>'
        '<a:graphicData uri="http://schemas.openxmlformats.org/presentationml/2006/ole">'
        '<p:oleObj spid="_x0000_s8" progId="Excel.Sheet.12"/>'
        '</a:graphicData></a:graphic></p:graphicFrame></p:spTree>').encode())
    return zipped(parts)


def test_an_embedded_object_is_not_changed_inside():
    deck = with_object()
    assert "('개체 7'): the editor changed an embedded object" in refusal(
        deck, (slide(6), lambda root: shape(root, 8).find(f".//{tag('p:oleObj')}").set("progId", "x")))
    assert changed(deck, edit(deck, (slide(6), placed(8, x=5)))) == {slide(6): 2}


def notes_of(deck: bytes, *edits, **more) -> list[str]:
    """What the save of *edits* says besides the parts it wrote."""
    parts = as_editor_writes(deck)
    return splice_pptx(deck, zipped(parts), saved(parts, *edits, **more), mode="editor").notes[1:]


def test_a_deleted_shape_names_what_went_with_it():
    assert notes_of(with_object(), (slide(6), gone(8))) == [
        "slide 6 ('개체 7'): deleted, and with it an embedded object"]
    assert notes_of(korean_pptx(), (slide(9), without_the_animated_text)) == [
        "slide 9 ('Content Placeholder 2'): deleted, and with it its animation"]
    assert notes_of(korean_pptx(), (slide(3), gone(4))) == []
    # What the editor dropped by itself, and a shape in a group it does not show.
    parts = as_editor_writes(korean_pptx())
    dropped = slide(2), dropping(3, "a:hlinkClick")
    out = splice_pptx(korean_pptx(), saved(parts, dropped), saved(parts, dropped, (slide(2), gone(3))), mode="editor")
    assert out.notes[1:] == ["slide 2 ('Content Placeholder 2'): deleted, and with it something the editor does not "
                             "show (a:hlinkClick)"]
    assert b"hlinkClick" not in parts_of(out.data)[slide(2)]


def group_and_inner() -> tuple[int, int]:
    """The numbers of slide 5's group and of its first shape."""
    group = etree.fromstring(parts_of(korean_pptx())[slide(5)]).find(f".//{tag('p:grpSp')}")
    return tuple(int(node.find(f"*/{tag('p:cNvPr')}").get("id")) for node in (group, group.find(tag("p:sp"))))


def test_a_deleted_group_takes_a_shape_the_editor_does_not_show_but_ungrouping_loses_none():
    group, inner = group_and_inner()
    parts, unseen = as_editor_writes(korean_pptx()), (slide(5), gone(inner))
    n0 = saved(parts, unseen)
    out = splice_pptx(korean_pptx(), n0, saved(parts, unseen, (slide(5), gone(group))), mode="editor")
    assert "which the editor does not show" in out.notes[1] and "기획" not in parts_of(out.data)[slide(5)].decode()

    def ungrouped(root):
        found = shape(root, group)
        for kid in [kid for kid in found if kid.tag not in (tag("p:nvGrpSpPr"), tag("p:grpSpPr"))]:
            found.addprevious(kid)
        found.getparent().remove(found)
    with pytest.raises(ReceivedFileError, match="nothing was saved"):  # the graft would put it into another group
        splice_pptx(korean_pptx(), n0, saved(parts, unseen, (slide(5), ungrouped)), mode="editor")
    whole = etree.fromstring(parts_of(edit(korean_pptx(), (slide(5), ungrouped)))[slide(5)])
    assert shape(whole, inner).getparent().tag == tag("p:spTree")


def test_a_deleted_picture_or_chart_is_said_to_stay_inside():
    link = shape(etree.fromstring(parts_of(korean_pptx())[slide(7)]), 3).find(f".//{tag('a:blip')}").get(tag("r:embed"))
    image = target(korean_pptx(), 7, link)
    assert notes_of(korean_pptx(), (slide(7), gone(3)), (rels(7), unlinked(link)), take=[image]) == [
        "slide 7: a picture deleted there can no longer be seen, but its data stays inside the file"]
    assert notes_of(korean_pptx(), (slide(6), gone(3))) == [
        "slide 6: a chart deleted there can no longer be seen, but its data stays inside the file"]


@pytest.mark.parametrize("number, change, said", [
    pytest.param(3, lambda root: height(root, 4, 999999),
                 "slide 3 ('TextBox 3'): its height stays as the file has it, because PowerPoint fits the height of "
                 "this box to its text", id="growing box"),
    pytest.param(4, lambda root: height(root, 3, 999999),
                 "slide 4 ('Table 2'): its height stays as the file has it, because PowerPoint takes it from the rows",
                 id="table"),
    pytest.param(3, lambda root: fitted(root, 3, "40000"),
                 "slide 3 ('Content Placeholder 2'): the text size worked out to fit the box stays as the file has it, "
                 "because its text did not change", id="text size"),
])
def test_what_a_save_leaves_out_is_said(number, change, said):
    parts = as_editor_writes(korean_pptx())
    n0, n1 = zipped(parts), saved(parts, (slide(number), change))
    out = splice_pptx(korean_pptx(), n0, n1, mode="editor")
    assert out.data == korean_pptx() and out.notes == ["nothing changed: the file is kept as it was", said]
    # Said once: the editor keeps its value in both its outputs from then on.
    later = splice_pptx(korean_pptx(), n1, saved(parts, (slide(number), change), (slide(number), placed(2, x=5))),
                        mode="editor")
    assert later.notes[1:] == []


def test_fitting_turned_on_or_off_is_written():
    def settings(data):
        return shape(etree.fromstring(parts_of(data)[slide(9)]), 3).find(f".//{tag('a:bodyPr')}")
    on = edit(korean_pptx(), (slide(9), lambda root: fitted(root, 3, "90000")))
    assert settings(on).find(tag("a:normAutofit")).get("fontScale") == "90000"
    parts = as_editor_writes(on)
    off = splice_pptx(on, zipped(parts), saved(parts, (slide(9), lambda root: fitted(root, 3, None))), mode="editor")
    assert len(settings(off.data)) == 0 and off.notes[1:] == []


def test_the_text_size_of_a_box_made_smaller_is_written():
    def smaller(root):
        shape(root, 3).find(tag("p:spPr")).append(element(
            '<a:xfrm><a:off x="1" y="1"/><a:ext cx="3000000" cy="3000000"/></a:xfrm>'))
        fitted(root, 3, "30000")
    out = parts_of(edit(korean_pptx(), (slide(3), smaller)))[slide(3)]
    assert b'fontScale="30000"' in out


@pytest.mark.parametrize("name", ["ppt/tags/tag1.xml", "ppt/comments/modernComment_1.xml", "ppt/slides/slide13.xml",
                                  "ppt/vbaProject.bin", "ppt/embeddings/oleObject1.bin"])
def test_a_part_that_is_no_picture_is_not_added(name):
    assert f"the editor added {name}" in refusal(korean_pptx(), add=[(name, b"<x/>")])


def test_a_part_taken_or_a_slides_layout_changed_is_refused():
    chart = "ppt/charts/chart1.xml"
    if chart not in parts_of(korean_pptx()):
        chart = next(name for name in parts_of(korean_pptx()) if name.startswith("ppt/charts/chart"))
    assert f"the editor took {chart}" in refusal(korean_pptx(), take=[chart])
    layout = next(entry.get("Id") for entry in etree.fromstring(parts_of(korean_pptx())[rels(3)]))
    other = linked(layout, "slideLayout", "../slideLayouts/slideLayout7.xml")
    assert rels(3) in refusal(korean_pptx(), (rels(3), other))


# Nothing is lost


def held(root) -> Counter:
    """Each element by its tag, and each id and link."""
    out = Counter(node.tag for node in root.iter(etree.Element))
    for node in root.iter(etree.Element):
        for name, value in node.attrib.items():
            if name in ("id", "spid", "uri", "idx") or name.startswith(f"{{{OFFICE}}}"):
                out[(node.tag, name, value)] += 1
    return out


def texts(root) -> list:
    return [text for text in root.iter(tag("a:t"))
            if not any(above.tag in (tag("a:fld"), tag("mc:AlternateContent")) for above in text.iterancestors())]


@pytest.mark.timeout(300)
@pytest.mark.parametrize("form", [lambda deck: deck, libreoffice_form], ids=["powerpoint", "libreoffice"])
def test_an_edit_of_any_text_keeps_every_element_and_id(form):
    deck = form(korean_pptx())
    parts, received = as_editor_writes(deck), parts_of(deck)
    n0, count = zipped(parts), 0
    for name in received:
        if not name.startswith(("ppt/slides/slide", "ppt/notesSlides/notesSlide")):
            continue
        before = etree.fromstring(received[name])
        for index in range(len(texts(before))):
            def change(root):
                texts(root)[index].text += " 한글"
            out = parts_of(splice_pptx(deck, n0, saved(parts, (name, change)), mode="editor").data)
            after = etree.fromstring(out[name])
            assert held(after) == held(before), (name, index)
            assert [text.text for text in texts(after)] == [
                (text.text or "") + (" 한글" if place == index else "") for place, text in enumerate(texts(before))]
            assert [part for part in received if out[part] != received[part]] == [name]
            count += 1
    assert count > 60


#: What an editor might drop on loading: the slide, the shape it is in, and the element, or with an
#: @ the attribute of every such element there.
DROPPED = {
    "link": (2, 3, "a:hlinkClick"), "creation id": (2, 3, "a:extLst"), "field": (1, 20, "a:fld"),
    "end mark": (2, 3, "a:endParaRPr"), "line break": (2, 3, "a:br"), "bullet": (2, 3, "a:buAutoNum"),
    "outline": (12, 32, "a:ln"), "video": (10, 3, "a:videoFile"),
    "cell look": (4, 3, "a:tcPr"), "table style": (4, 3, "a:tableStyleId"), "crop": (7, 5, "a:srcRect"),
    "language": (2, 3, "a:rPr@altLang"),
}


def dropping(number: int, name: str):
    def change(root):
        path, _, attribute = name.partition("@")
        if attribute:
            for found in shape(root, number).iter(tag(path)):
                found.attrib.pop(attribute, None)
            return
        found = shape(root, number).find(f".//{tag(path)}")
        found.getparent().remove(found)
    return change


def typed_in(number: int):
    def change(root):
        text = shape(root, number).find(f".//{tag('a:t')}")
        text.text += " 한글"
    return change


def restyled(number: int):
    def change(root):
        run = shape(root, number).find(f".//{tag('a:r')}")
        if run.find(tag("a:rPr")) is None:
            run.insert(0, element("<a:rPr/>"))
        run.find(tag("a:rPr")).set("i", "1")
    return change


def paragraphs_joined(number: int):
    """Every run of the shape in its first paragraph, the others gone, as setText leaves them."""
    def change(root):
        body = shape(root, number).find(tag("p:txBody"))
        first, *rest = body.findall(tag("a:p"))
        for paragraph in rest:
            for run in paragraph.findall(tag("a:r")):
                first.append(copy.deepcopy(run))
            body.remove(paragraph)
    return change


def row_added(number: int):
    def change(root):
        row = shape(root, number).find(f".//{tag('a:tr')}")
        row.addnext(copy.deepcopy(row))
    return change


def first_row_gone(number: int):
    def change(root):
        row = shape(root, number).find(f".//{tag('a:tr')}")
        row.getparent().remove(row)
    return change


#: What an act needs in the shape.
NEEDS = {typed_in: "a:t", restyled: "a:r", paragraphs_joined: "p:txBody", row_added: "a:tr", first_row_gone: "a:tr"}


@pytest.mark.parametrize("act, what", [
    (act, what) for act in (typed_in, restyled, to_front, gone, paragraphs_joined, row_added, first_row_gone)
    for what, (number, inside, _) in DROPPED.items()
    if act not in NEEDS or shape(etree.fromstring(parts_of(korean_pptx())[slide(number)]), inside).find(
        f".//{tag(NEEDS[act])}") is not None])
def test_what_the_editor_drops_is_kept_or_the_save_is_refused(what, act):
    """n0 and n1 both lack an element the file has, so no comparison of the two shows it."""
    number, inside, name = DROPPED[what]
    deck, dropped = korean_pptx(), dropping(inside, name)
    parts = as_editor_writes(deck)
    n0 = saved(parts, (slide(number), dropped))
    n1 = saved(parts, (slide(number), dropped), (slide(number), act(inside)))
    mark = f" {name.partition('@')[2]}=" if "@" in name else f"<{name}"
    held_by = lambda data: parts_of(data)[slide(number)].count(mark.encode())  # noqa: E731
    try:
        out = splice_pptx(deck, n0, n1, mode="editor").data
    except ReceivedFileError as error:
        assert "would lose" in str(error)
        assert act not in (typed_in, restyled, gone), "typing beside it loses nothing, and a deleted shape goes whole"
        return
    if act is gone:  # everything in the shape goes, and nothing beside it
        whole = etree.fromstring(parts_of(deck)[slide(number)])
        gone(inside)(whole)
        assert held_by(out) == etree.tostring(whole).count(mark.encode())
        return
    assert n0 == n1 or out != deck
    assert held_by(n0) < held_by(deck)
    assert held_by(out) - held_by(deck) == held_by(n1) - held_by(n0)


def test_a_shape_the_editor_does_not_show_stays_beside_an_edit():
    parts = as_editor_writes(korean_pptx())
    n0 = saved(parts, (slide(5), gone(4)))
    n1 = saved(parts, (slide(5), gone(4)), (slide(5), typed("개발", "연구")))
    out = splice_pptx(korean_pptx(), n0, n1, mode="editor").data
    assert changed(korean_pptx(), out) == {slide(5): 2}
    # A new shape may not take the number of the one the editor does not know of.
    taken = saved(parts, (slide(5), gone(4)), (slide(5), new_box),
                  (slide(5), lambda root: root.find(f".//{tag('p:spTree')}")[-1][0][0].set("id", "4")))
    with pytest.raises(ReceivedFileError, match="slide 5: the editor gave a shape the number 4"):
        splice_pptx(korean_pptx(), n0, taken, mode="editor")


# Pictures and links


def target(data: bytes, number: int, link: str) -> str:
    entry = next(entry for entry in etree.fromstring(parts_of(data)[rels(number)]) if entry.get("Id") == link)
    return (entry.get("Target") if entry.get("TargetMode") == "External"
            else posixpath.normpath(posixpath.join("ppt/slides", entry.get("Target"))))


def test_a_deleted_picture_leaves_its_image_in_the_file():
    link = shape(etree.fromstring(parts_of(korean_pptx())[slide(7)]), 3).find(f".//{tag('a:blip')}").get(tag("r:embed"))
    image = target(korean_pptx(), 7, link)
    out = edit(korean_pptx(), (slide(7), gone(3)), (rels(7), unlinked(link)), take=[image])
    assert changed(korean_pptx(), out) == {slide(7): 19}
    assert image in parts_of(out)


def test_a_new_picture_is_added_with_its_type():
    png = picture((1, 2, 3), "PNG")
    png_type = lambda root: root.insert(0, root.makeelement(  # noqa: E731
        f"{{{etree.QName(root).namespace}}}Default", {"Extension": "png", "ContentType": "image/png"}))
    out = edit(korean_pptx(), (slide(3), new_picture("rId2")), (rels(3), linked("rId2", "image", "../media/image1.png")),
               (TYPES, png_type), add=[("ppt/media/image1.png", png)])
    assert set(changed(korean_pptx(), out)) == {slide(3), rels(3), TYPES, "ppt/media/image1.png"}
    assert changed(korean_pptx(), out)[TYPES] == 1
    assert parts_of(out)[target(out, 3, "rId2")] == png


@pytest.mark.parametrize("kind, called, name", [("PNG", "jpeg", "image1.png"), ("JPEG", "png", "image1.jpeg")])
def test_a_new_picture_is_named_by_its_bytes(kind, called, name):
    """The editor names one by what its file was called."""
    data = picture((1, 2, 3), kind)
    out = edit(korean_pptx(), (slide(3), new_picture("rId2")),
               (rels(3), linked("rId2", "image", f"../media/image1.{called}")), add=[(f"ppt/media/image1.{called}", data)])
    parts = parts_of(out)
    assert {part: held for part, held in parts.items() if held == data} == {f"ppt/media/{name}": data}
    assert f'Target="../media/{name}"'.encode() in parts[rels(3)]


def test_a_link_and_a_name_used_again_do_not_show_the_old_picture():
    """The editor forgets a picture deleted from its package, and gives its relationship's id and
    its part's name to the next one; the file keeps both for the old picture."""
    deck = korean_pptx()
    link = shape(etree.fromstring(parts_of(deck)[slide(7)]), 3).find(f".//{tag('a:blip')}").get(tag("r:embed"))
    image, new = target(deck, 7, link), picture((9, 200, 9))
    parts = as_editor_writes(deck)
    without = saved(parts, (slide(7), gone(3)), (rels(7), unlinked(link)), take=[image])
    then = saved(parts, (slide(7), gone(3)), (slide(7), new_picture(link)), take=[image], add=[(image, new)])
    in_two = splice_pptx(edit(deck, (slide(7), gone(3)), (rels(7), unlinked(link)), take=[image]), without, then,
                         mode="editor").data
    in_one = splice_pptx(deck, zipped(parts), then, mode="editor").data
    # Only the bytes under the name differ: neither the slide nor its relationships.
    replaced = splice_pptx(deck, zipped(parts), zipped({**parts, image: new}), mode="editor").data
    for out, number in ((in_two, 50), (in_one, 50), (replaced, 3)):
        shown = shape(etree.fromstring(parts_of(out)[slide(7)]), number).find(f".//{tag('a:blip')}").get(tag("r:embed"))
        assert parts_of(out)[target(out, 7, shown)] == new
        assert parts_of(out)[image] == parts_of(deck)[image]
        assert target(out, 7, link) == image
    # The next save finds the new picture under the file's names again.
    more = saved(parts_of(then), (slide(7), typed("전경", "안쪽")))
    assert changed(in_two, splice_pptx(in_two, then, more, mode="editor").data) == {slide(7): 2}


def test_a_picture_of_a_layout_is_not_replaced():
    parts = parts_of(korean_pptx())
    layout = "ppt/slideLayouts/_rels/slideLayout1.xml.rels"
    root = etree.fromstring(parts[layout])
    linked("rId9", "image", "../media/image1.jpg")(root)
    parts[layout] = etree.tostring(root)
    deck = zipped(parts)
    after = {**as_editor_writes(deck), "ppt/media/image1.jpg": picture((0, 0, 0))}
    with pytest.raises(ReceivedFileError, match="the editor changed ppt/media/image1.jpg"):
        splice_pptx(deck, zipped(as_editor_writes(deck)), zipped(after), mode="editor")


@pytest.mark.parametrize("kind, where, outside, said", [
    ("hyperlink", "javascript:alert(1)", True, "an outside address a save cannot add"),
    ("hyperlink", "file:///c:/x", True, "an outside address a save cannot add"),
    ("image", "https://example.com/x.png", True, "an outside address a save cannot add"),
    ("oleObject", "../embeddings/x.bin", False, "a link of a kind a save cannot add"),
    ("image", "../media/none.png", False, "names no part"),
    ("image", "../theme/theme1.xml", False, "is not a picture"),
])
def test_a_link_to_anything_else_is_refused(kind, where, outside, said):
    message = refusal(korean_pptx(), (slide(3), new_picture("rId7")), (rels(3), linked("rId7", kind, where, outside)))
    assert said in message


def linked_text(link: str):
    def change(root):
        run = shape(root, 2).find(f".//{tag('a:r')}")
        run.insert(0, element(f'<a:rPr lang="ko-KR"><a:hlinkClick r:id="{link}"/></a:rPr>'))
    return change


def test_a_link_is_written_and_one_the_file_has_is_used_again():
    to = lambda number, address: (rels(number), linked("rId9", "hyperlink", address, True))  # noqa: E731
    out = edit(korean_pptx(), (slide(9), linked_text("rId9")), to(9, "https://example.com/x"))
    assert changed(korean_pptx(), out) == {slide(9): 3, rels(9): 1}
    assert target(out, 9, "rId9") == "https://example.com/x"
    out = edit(korean_pptx(), (slide(2), linked_text("rId9")), to(2, "https://example.org/plan"))
    assert list(changed(korean_pptx(), out)) == [slide(2)]
    assert "naming nothing" in refusal(korean_pptx(), (slide(2), linked_text("rId99")))


# Undo, and a file changed since


def test_undoing_a_word_gives_the_received_bytes():
    deck = libreoffice_form(korean_pptx())
    parts = as_editor_writes(deck)
    n0, n1 = zipped(parts), saved(parts, (slide(2), typed("추진 계획을", "올해 계획을")))
    out = splice_pptx(deck, n0, n1, mode="editor", pristine=deck).data
    assert out != deck
    assert splice_pptx(out, n1, n0, mode="editor", pristine=deck).data == deck
    assert splice_pptx(out, out, deck, mode="file", pristine=deck).data == deck


def test_undo_in_the_file_keeps_later_edits_or_names_the_conflict():
    deck = korean_pptx()
    first = edit(deck, (slide(3), typed("자동", "수동")), (slide(5), gone(4)))
    second = edit(first, (slide(3), typed("높이가", "키가")))
    out = splice_pptx(second, first, deck, mode="file", pristine=deck).data
    assert changed(deck, out) == {slide(3): 2}
    third = edit(first, (slide(3), typed("수동", "반자동")))
    with pytest.raises(SpliceConflict) as conflict:
        splice_pptx(third, first, deck, mode="file", pristine=deck)
    assert (conflict.value.ref, conflict.value.text) == ("s3", "반자동 맞춤")


def looked(number: int, look: str):
    """A fill or a line given to a shape, where the schema wants it."""
    def change(root):
        look_of = shape(root, number).find(tag("p:spPr"))
        for old in look_of.findall(element(look).tag):
            look_of.remove(old)
        line = look_of.find(tag("a:ln"))
        if look.startswith("<a:ln") or line is None:
            look_of.append(element(look))
        else:
            line.addprevious(element(look))
    return change


CHART = "http://schemas.openxmlformats.org/drawingml/2006/chart"
RED, BLUE = (f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>' for color in ("FF0000", "0000FF"))
LINE, THICK = f'<a:ln w="12700">{RED}</a:ln>', f'<a:ln w="38100">{BLUE}</a:ln>'


@pytest.mark.parametrize(("agent", "owner"), [(RED, BLUE), (LINE, THICK), (RED, LINE), (LINE, RED)],
                         ids=["two fills", "two lines", "a fill, then a line", "a line, then a fill"])
def test_two_looks_given_to_one_shape_are_a_conflict(agent, owner):
    """A shape takes one fill, then one line: a second one beside the first is a file PowerPoint repairs."""
    deck, number = korean_pptx(), 4
    now, own = (edit(deck, (slide(5), looked(number, look))) for look in (agent, owner))
    with pytest.raises(SpliceConflict) as conflict:
        splice_pptx(now, deck, own, mode="file", pristine=deck)
    assert conflict.value.ref == "s5"
    assert splice_pptx(now, now, deck, mode="file").data == deck


# What comes back, and what takes a number again


@pytest.mark.parametrize("number, of", [(6, 3), (8, 40), (9, 3), (10, 3), (12, 30)],
                         ids=["a chart", "SmartArt", "an animated text", "a video", "an equation box"])
def test_a_shape_deleted_and_brought_back_in_the_editor_is_the_received_one(number, of):
    """Ctrl+Z after the autosave."""
    deck = korean_pptx()
    parts = as_editor_writes(deck)

    def away(root):
        found = shape(root, of)
        while found.getparent().tag != tag("p:spTree"):
            found = found.getparent()
        found.getparent().remove(found)
    edits = [(slide(number), away)]
    if number == 9:
        edits.append((slide(9), lambda root: root.remove(root.find(tag("p:timing")))))
    n1 = saved(parts, *edits)
    out = splice_pptx(deck, zipped(parts), n1, mode="editor", pristine=deck).data
    assert out != deck and splice_pptx(out, n1, zipped(parts), mode="editor", pristine=deck).data == deck
    # Without a version that held it, it is new.
    if number != 10:
        with pytest.raises(ReceivedFileError, match="the editor changed"):
            splice_pptx(out, n1, zipped(parts), mode="editor")


def test_an_embedded_object_deleted_and_brought_back_is_the_received_one():
    """Its spid names a drawing of old, no target of an animation."""
    deck = with_object()
    n0 = zipped(as_editor_writes(deck))
    n1 = saved(parts_of(n0), (slide(6), gone(8)))
    out = splice_pptx(deck, n0, n1, mode="editor", pristine=deck).data
    assert splice_pptx(out, n1, n0, mode="editor", pristine=deck).data == deck


def test_white_space_a_program_put_in_the_file_does_not_keep_a_deletion_from_being_taken_back():
    parts = parts_of(korean_pptx())
    tidy = as_editor_writes(korean_pptx())
    parts.update({slide(number): parts[slide(number)].replace(b"><", b">\n  <") for number in (6, 9)})
    deck, n0 = zipped(parts), zipped(tidy)

    def still(root):
        gone(3)(root)
        root.remove(root.find(tag("p:timing")))
    n1 = saved(tidy, (slide(6), gone(3)), (slide(9), still))
    out = splice_pptx(deck, n0, n1, mode="editor", pristine=deck).data
    back = splice_pptx(out, n1, n0, mode="editor", pristine=deck).data
    root = etree.fromstring(parts_of(back)[slide(9)])
    assert target(back, 6, shape(etree.fromstring(parts_of(back)[slide(6)]), 3).find(
        f".//{{{CHART}}}chart").get(tag("r:id"))) == "ppt/charts/chart1.xml" and root.find(tag("p:timing")) is not None


def test_relationships_left_of_a_part_that_is_gone_do_no_harm():
    """The Open XML SDK leaves such a list."""
    parts = parts_of(korean_pptx())
    parts["ppt/slides/_rels/slide99.xml.rels"] = parts[rels(2)]
    deck = zipped(parts)
    out = splice_pptx(deck, zipped(as_editor_writes(deck)), saved(as_editor_writes(deck), (slide(6), gone(3))),
                      mode="editor")
    assert "a chart deleted there can no longer be seen" in out.notes[1]


def test_a_chart_brought_back_changed_is_refused():
    deck = korean_pptx()
    parts = as_editor_writes(deck)
    n1 = saved(parts, (slide(6), gone(3)))
    out = splice_pptx(deck, zipped(parts), n1, mode="editor", pristine=deck).data

    def other(root):
        shape(root, 3).find(f".//{tag('a:graphicData')}")[0].set("extra", "1")
    with pytest.raises(ReceivedFileError, match="the editor changed a chart"):
        splice_pptx(out, n1, saved(parts, (slide(6), other)), mode="editor", pristine=deck)
    # Moved in the same save, it is still the one.
    back = splice_pptx(out, n1, saved(parts, (slide(6), placed(3, x=5))), mode="editor", pristine=deck).data
    assert changed(deck, back) == {slide(6): 2}


def drawn(number: int):
    """The box the editor draws after the shape *number* is deleted, which gets its number."""
    def change(root):
        gone(number)(root)
        new_box(root)
        named = shape(root, 5).find(f".//{tag('p:cNvPr')}")
        named.set("id", str(number))
        named.set("name", f"TextBox {number - 1}")
    return change


@pytest.mark.parametrize("number, of, said", [
    (2, 3, []), (9, 3, ["slide 9 ('Content Placeholder 2'): deleted, and with it its animation"]),
    (10, 3, ["slide 10 ('Picture 2'): deleted, and with it a video or sound",
             "slide 10: a picture deleted there can no longer be seen, but its data stays inside the file"])])
def test_a_shape_deleted_and_another_drawn_with_its_number(number, of, said):
    def change(root):
        drawn(of)(root)
        if number == 9:
            root.remove(root.find(tag("p:timing")))
    deck = korean_pptx()
    parts = as_editor_writes(deck)
    n1 = saved(parts, (slide(number), change))
    out = splice_pptx(deck, zipped(parts), n1, mode="editor", pristine=deck)
    assert out.notes[1:] == said
    written, meant = (shape(etree.fromstring(parts_of(data)[slide(number)]), of) for data in (out.data, n1))
    assert etree.tostring(written, method="c14n", exclusive=True) == etree.tostring(meant, method="c14n",
                                                                                    exclusive=True)


def test_a_shape_changed_where_a_save_does_not_copy_is_still_refused():
    """The same shape at the same place with the same words is no new one."""
    def unlocked(root):
        shape(root, 3).find(f".//{tag('p:ph')}").set("idx", "7")
        typed("지역혁신 ", "지역 ")(root)
    assert "a shape's settings" in refusal(korean_pptx(), (slide(2), unlocked))


@pytest.mark.parametrize("within, kept", [("p:spPr", False), ("p:sp", True)])
def test_what_the_editor_does_not_show_does_not_pass_to_a_new_shape(within, kept):
    """It goes with the deleted shape, or the save is refused; it is never found on the new one."""
    def holder(root):
        found = shape(root, 3)
        return found if within == "p:sp" else found.find(tag(within))
    hidden = "p:extLst" if within == "p:sp" else "a:extLst"
    deck = saved(parts_of(korean_pptx()), (slide(2), lambda root: holder(root).append(
        element(f'<{hidden}><{hidden[0]}:ext uri="{{HIDDEN}}"/></{hidden}>'))))
    n0 = saved(as_editor_writes(deck), (slide(2), lambda root: holder(root).remove(holder(root).find(tag(hidden)))))
    n1 = saved(parts_of(n0), (slide(2), drawn(3)))
    if kept:  # the graft leaves it where it was, on the shape of that number
        with pytest.raises(ReceivedFileError, match="slide 2.*would not hold the edit"):
            splice_pptx(deck, n0, n1, mode="editor")
        return
    out = splice_pptx(deck, n0, n1, mode="editor")
    assert b"HIDDEN" not in parts_of(out.data)[slide(2)]
    assert "deleted, and with it something the editor does not show (a:extLst)" in out.notes[1]


def test_a_picture_that_another_slide_shows_is_not_said_to_be_unseen():
    deck = korean_pptx()
    parts = as_editor_writes(deck)
    link = target(deck, 7, "rId2")
    shown = saved(parts, (slide(3), new_picture("rId2")), (rels(3), linked("rId2", "image", f"/{link}")))
    twice = splice_pptx(deck, zipped(parts), shown, mode="editor").data
    without = saved(parts_of(shown), (slide(3), gone(50)))
    assert not any("no longer be seen" in note for note in
                   splice_pptx(twice, shown, without, mode="editor").notes)


def test_an_animation_kept_in_two_versions_goes_with_its_shape():
    def in_two(root):
        timing = root.find(tag("p:timing"))
        both = element('<mc:AlternateContent><mc:Choice Requires="p14"/><mc:Fallback/></mc:AlternateContent>')
        timing.addprevious(both)
        both[0].append(copy.deepcopy(timing))
        both[1].append(timing)
    deck = saved(parts_of(korean_pptx()), (slide(9), in_two))

    def deleted(root):
        gone(3)(root)
        root.remove(next(kid for kid in root if next(kid.iter(tag("p:timing")), None) is not None))
    parts = as_editor_writes(deck)
    out = splice_pptx(deck, zipped(parts), saved(parts, (slide(9), deleted)), mode="editor")
    assert out.notes[1:] == ["slide 9 ('Content Placeholder 2'): deleted, and with it its animation"]
    assert b"p:timing" not in parts_of(out.data)[slide(9)] and b"p:transition" in parts_of(out.data)[slide(9)]


def test_the_last_save_is_taken_back_whole():
    link = (slide(9), linked_text("rId9")), (rels(9), linked("rId9", "hyperlink", "https://example.com/x", True))
    out = edit(korean_pptx(), *link)
    back = splice_pptx(out, out, korean_pptx(), mode="file")
    assert back.data == korean_pptx() and back.parts == sorted([slide(9), rels(9)])


# The package


def test_a_deck_is_known_by_its_content():
    assert sniff(korean_pptx()) == "pptx"
    assert (sniff(hard_docx()), sniff(hard_hwpx())) == ("docx", "hwpx")
    package = Package.open(korean_pptx())
    assert (package.main, package.sections) == (DECK, [slide(number) for number in range(1, 13)])
    assert (f"{OFFICE}/hyperlink", "https://example.org/plan", True) in package.relationships(slide(2)).values()
    parts = parts_of(korean_pptx())
    macros = parts[TYPES].replace(b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                                  b"application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml")
    book = {TYPES: b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override '
                   b'PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                   b'spreadsheetml.sheet.main+xml"/></Types>', "xl/workbook.xml": b"<workbook/>"}
    for data, said in ((zipped(book), NOT_RECEIVABLE), (zipped({**parts, TYPES: macros}), "a .pptm file is not received")):
        with pytest.raises(ReceivedFileError, match=said):
            sniff(data)


def test_a_strict_deck_is_refused_by_what_it_is():
    strict = "http://purl.oclc.org/ooxml/"
    parts = {name: data.replace(b"http://schemas.openxmlformats.org/presentationml/2006/main",
                                f"{strict}presentationml/main".encode())
             .replace(b"http://schemas.openxmlformats.org/officeDocument/2006/relationships",
                      f"{strict}officeDocument/relationships".encode())
             if name.endswith((".xml", ".rels")) else data for name, data in parts_of(korean_pptx()).items()}
    with pytest.raises(ReceivedFileError, match="saved as a strict Open XML presentation"):
        Package.open(zipped(parts))


def test_a_deck_that_lost_a_slide_or_does_not_open_is_not_written():
    check_written_pptx(korean_pptx(), 12)
    with pytest.raises(ReceivedFileError, match="has 12 slides, not 11"):
        check_written_pptx(korean_pptx(), 11)
    parts = parts_of(korean_pptx())
    parts[DECK] = b"<x/>"
    with pytest.raises(ReceivedFileError, match="does not reopen in python-pptx"):
        check_written_pptx(zipped(parts), 12)
