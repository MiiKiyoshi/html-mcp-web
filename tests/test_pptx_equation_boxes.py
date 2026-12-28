"""Moving an equation box and changing the words beside its equation (received/pptx_compose.py, native/slides.py)."""
from __future__ import annotations

import io

import pytest

pytest.importorskip("pptx")

from lxml import etree  # noqa: E402

from html_mcp_web.native import own  # noqa: E402
from html_mcp_web.native.slides import _Plan  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.pptx_compose import compose  # noqa: E402
from html_mcp_web.received.pptx_equations import in_line, versions  # noqa: E402
from tests.received_pptx import korean_pptx, parts_of, picture, rels_of, tag, zipped  # noqa: E402

SLIDE = "ppt/slides/slide12.xml"
IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
SQUARED = "<m:sSup><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup>"


def deck(fallback: str = "picture", equation: str = "<m:r><m:t>μm</m:t></m:r>", behind: str = " 이하") -> bytes:
    """The Korean deck with an equation box as PowerPoint writes it: the *fallback* a picture of the box, words or nothing."""
    parts = parts_of(korean_pptx())
    root = etree.fromstring(parts[SLIDE])
    box = root.find(f".//{tag('mc:AlternateContent')}")
    choice, other = box
    paragraph = choice.find(f".//{tag('a:p')}")
    paragraph.find(f"{tag('a:r')}/{tag('a:t')}").text = "두께는 5 "
    paragraph.find(f".//{{*}}oMath")[:] = list(etree.fromstring(
        f'<x xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">{equation}</x>'))
    paragraph.append(etree.fromstring(
        f'<a:r xmlns:a="{etree.QName(paragraph).namespace}"><a:rPr lang="ko-KR" b="1"/><a:t>{behind}</a:t></a:r>'))
    if fallback == "nothing":
        other[:] = []
    if fallback == "picture":
        rels = etree.fromstring(parts[rels_of(SLIDE)])
        etree.SubElement(rels, rels[0].tag, Id="rId77", Type=IMAGE, Target="../media/equation.png")
        parts[rels_of(SLIDE)], parts["ppt/media/equation.png"] = etree.tostring(rels), picture((1, 2, 3), "PNG", (40, 5))
        types = etree.fromstring(parts["[Content_Types].xml"])
        if not types.findall("{*}Default[@Extension='png']"):
            types.insert(0, types.makeelement(f"{{{etree.QName(types).namespace}}}Default", Extension="png", ContentType="image/png"))
        parts["[Content_Types].xml"] = etree.tostring(types)
        settings = other[0].find(tag("p:spPr"))
        settings.append(etree.fromstring(
            f'<a:blipFill xmlns:a="{etree.QName(paragraph).namespace}" xmlns:r="{IMAGE.rpartition("/")[0]}">'
            '<a:blip r:embed="rId77"/><a:stretch><a:fillRect/></a:stretch></a:blipFill>'))
        for text in other.iter(tag("a:t")):
            text.text = " "
    parts[SLIDE] = etree.tostring(root)
    return zipped(parts)


def edit(data: bytes, *ops: dict) -> tuple[bytes, list]:
    mine = own.unknown_to_host(list(ops), "pptx", data)
    assert len(mine) == len(ops)
    labels = [f"op {at}" for at in range(1, len(ops) + 1)]
    plan = _Plan(data, data, [{**op, "equation": True} if op["op"] != "set_frame" else op for op in ops], labels)
    out, refs, _ = compose(data, plan.job(), None)
    return out, [ref for _, ref in refs]


def boxes(data: bytes) -> list[etree._Element]:
    return versions(etree.fromstring(parts_of(data)[SLIDE]).find(f".//{tag('mc:AlternateContent')}"))


def words(shape: etree._Element) -> str:
    return "".join(one.text or "" for one in shape.iter("{*}t"))


def place(shape: etree._Element) -> list[str]:
    xfrm = shape.find(f"{tag('p:spPr')}/{tag('a:xfrm')}")
    return [xfrm[0].get("x"), xfrm[0].get("y"), xfrm[1].get("cx"), xfrm[1].get("cy")]


def replaced(find: str, new: str, **more) -> dict:
    return {"op": "replace_text", "block": "s12.sh1.p0", "find": find, "with": new, **more}


@pytest.mark.parametrize("fallback", ["picture", "words", "nothing"])
@pytest.mark.parametrize("equation", ["<m:r><m:t>μm</m:t></m:r>", SQUARED])
def test_the_box_is_moved_in_both_versions(fallback: str, equation: str) -> None:
    data = deck(fallback, equation)
    out, refs = edit(data, {"op": "set_frame", "block": "s12.sh1", "x": 100, "w": 200})
    was = place(boxes(data)[0])
    assert refs == [".sh1"] and len(boxes(out)) == (1 if fallback == "nothing" else 2)
    for shape in boxes(out):
        x, y, width, height = place(shape)
        assert (y, height) == (was[1], was[3]) and int(width) == 2 * int(x) != int(was[2])
    before, after = parts_of(data), parts_of(out)
    assert [name for name in before if before[name] != after.get(name)] == [SLIDE] and before.keys() == after.keys()
    assert [words(shape) for shape in boxes(out)] == [words(shape) for shape in boxes(data)]


@pytest.mark.parametrize("fallback", ["picture", "words", "nothing"])
def test_words_beside_a_unit_change_in_both_versions(fallback: str) -> None:
    data = deck(fallback)
    out, refs = edit(data, replaced("5 ", "10 "), replaced("이하", "이상"))
    assert refs == [".sh1.p0"] * 2
    shapes = boxes(out)
    assert {words(shape) for shape in shapes} == {"두께는 10 μm 이상"} and len(shapes) == (1 if fallback == "nothing" else 2)
    assert shapes[0].find(".//{*}oMath") is not None and all(shape.find(".//{*}oMath") is None for shape in shapes[1:])
    for shape in shapes:
        assert [run.find(tag("a:rPr")).get("b") for run in shape.iter(tag("a:r"))][-1] == "1"
        assert place(shape) == place(boxes(data)[0])
    # The picture of the old words went with them.
    assert b"equation.png" not in b"".join(parts_of(out).values()) and "ppt/media/equation.png" not in parts_of(out)


def test_the_equation_of_the_other_version_is_written_in_a_line() -> None:
    first, second = boxes(edit(deck(equation=SQUARED), replaced("5", "6"))[0])
    assert first.find(".//{*}sSup") is not None and words(second) == "두께는 6 x^2 이하" and second.find(".//{*}blip") is None


@pytest.mark.parametrize("equation, line", [
    ("<m:f><m:num><m:r><m:t>a+b</m:t></m:r></m:num><m:den><m:r><m:t>c</m:t></m:r></m:den></m:f>", "(a+b)/c"),
    ("<m:sSubSup><m:e><m:r><m:t>C</m:t></m:r></m:e><m:sub><m:r><m:t>gs</m:t></m:r></m:sub><m:sup><m:r><m:t>-1</m:t></m:r></m:sup></m:sSubSup>",
     "C_gs^(-1)"),
    ("<m:rad><m:radPr/><m:deg/><m:e><m:r><m:t>2x</m:t></m:r></m:e></m:rad>", "√(2x)"),
    ('<m:d><m:dPr><m:begChr m:val="["/><m:endChr m:val="]"/></m:dPr><m:e><m:r><m:t>x</m:t></m:r></m:e></m:d>', "[x]"),
    ('<m:nary><m:naryPr><m:chr m:val="∑"/></m:naryPr><m:sub><m:r><m:t>i=1</m:t></m:r></m:sub><m:sup><m:r><m:t>n</m:t></m:r></m:sup>'
     "<m:e><m:r><m:t>x</m:t></m:r></m:e></m:nary>", "∑_(i=1)^n x"),
])
def test_an_equation_in_a_line(equation: str, line: str) -> None:
    root = etree.fromstring(f'<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">{equation}</m:oMath>')
    assert in_line(root) == line


@pytest.mark.parametrize("op, why", [
    ({"op": "set_text", "block": "s12.sh1.p0", "text": "x"}, "runs through an equation"),
    (replaced("5 \ufffc 이하", "x"), "runs through an equation"),
    (replaced("없는 말", "x"), "'없는 말' is not in the block"),
    (replaced("5", "x", nth=2), "is not in the block 2 times"),
    ({**replaced("5", "x"), "block": "s12.sh1"}, "name a paragraph of the shape, as s12.sh1.p0"),
    ({**replaced("5", "x"), "block": "s12.sh1.p4"}, "there is no paragraph s12.sh1.p4"),
])
def test_what_would_take_the_equation_is_refused(op: dict, why: str) -> None:
    with pytest.raises(ReceivedFileError, match=why):
        edit(deck(), op)


def test_moved_and_reworded_in_one_batch() -> None:
    frame = {"op": "set_frame", "block": "s12.sh1", "x": 10}
    for ops in ([frame, replaced("5", "6")], [replaced("5", "6"), frame]):
        out, _ = edit(deck(), *ops)
        assert [(words(shape), place(shape)[0]) for shape in boxes(out)] == [("두께는 6 μm 이하", place(boxes(out)[0])[0])] * 2
        assert int(place(boxes(out)[0])[0]) != 900000


def test_words_over_several_runs_and_a_line_break_keep_the_first_ones_look() -> None:
    data = deck(behind="굵게\u200a")
    parts = parts_of(data)
    root = etree.fromstring(parts[SLIDE])
    paragraph = boxes(data) and root.find(f".//{tag('mc:Choice')}//{tag('a:p')}")
    a = etree.QName(paragraph).namespace
    for run in (f'<a:br xmlns:a="{a}"/>', f'<a:r xmlns:a="{a}"><a:rPr i="1"/><a:t>기울임</a:t></a:r>'):
        paragraph.append(etree.fromstring(run))
    data = zipped({**parts, SLIDE: etree.tostring(root)})
    out, _ = edit(data, replaced("게\u200a\v기울", "은\v새 말"))
    runs = [(etree.QName(one).localname, (one.find(tag("a:rPr")).attrib if one.find(tag("a:rPr")) is not None else {}), one.findtext(tag("a:t")))
            for one in boxes(out)[0].find(f".//{tag('a:p')}") if one.tag in (tag("a:r"), tag("a:br"))]
    assert [(kind, dict(look).get("b"), dict(look).get("i"), text) for kind, look, text in runs[1:]] == [
        ("r", "1", None, "굵"), ("r", "1", None, "은"), ("br", "1", None, None), ("r", "1", None, "새 말"), ("r", None, "1", "임")]


def test_the_deck_opens_and_other_shapes_go_to_the_host() -> None:
    from pptx import Presentation

    data = deck()
    assert len(Presentation(io.BytesIO(edit(data, replaced("5", "6"))[0])).slides) == len(Presentation(io.BytesIO(data)).slides)
    ops = [{"op": "set_text", "block": "s12.sh0.p0", "text": "x"}, {"op": "set_text", "block": "s2.sh0.p0", "text": "x"},
           {"op": "set_text", "block": "s99.sh0.p0", "text": "x"}, {"op": "set_text", "block": "s12.sh77.p0", "text": "x"},
           {"op": "set_text", "block": 3}, {"op": 4}, replaced("5", "6")]
    assert list(own.unknown_to_host(ops, "pptx", data)) == [6]


@pytest.mark.parametrize("fallback", ["picture", "words", "nothing"])
@pytest.mark.parametrize("equation", ["<m:r><m:t>μm</m:t></m:r>", SQUARED])
def test_a_save_of_the_page_writes_both_versions(fallback: str, equation: str) -> None:
    """What ONLYOFFICE saves shows the box once, with its equation. Catches: the save refused, and so every later one."""
    from html_mcp_web.received import office
    from html_mcp_web.received.pptx_save import splice_pptx
    from tests.office_writer import as_office_deck

    data = deck(fallback, equation)
    root = etree.fromstring(parts_of(data)[SLIDE])
    both = root.find(f".//{tag('mc:AlternateContent')}")
    both.getparent().replace(both, versions(both)[0])
    shown = {**parts_of(data), SLIDE: etree.tostring(root)}

    def saved(change) -> bytes:
        def on(pages):
            change(next(one for one in pages[SLIDE].iter(tag("p:sp")) if one[0][0].get("name") == "수식 상자"))
        told = office.as_the_file(data, as_office_deck(shown), as_office_deck(shown, on))
        return splice_pptx(data, data, told, mode="editor", pristine=data).data

    def moved(box):
        box.find(f"{tag('p:spPr')}/{tag('a:xfrm')}")[0].set("x", "123456")

    def typed(box):
        next(box.iter(tag("a:t"))).text = "높이는 5 "

    out = saved(moved)
    assert {place(box)[0] for box in boxes(out)} == {"123456"} and [words(box) for box in boxes(out)] == [words(box) for box in boxes(data)]
    first, *others = boxes(saved(typed))
    assert words(first).startswith("높이는 5 ") and (first.find(".//{*}sSup") is not None) == (equation == SQUARED)
    assert [words(box) for box in others] == ["높이는 5 " + ("x^2" if equation == SQUARED else "μm") + " 이하"] * (fallback != "nothing")


class Page:
    """The deck open in ONLYOFFICE, whose outputs show the box once, saved again and again."""

    def __init__(self, data: bytes):
        root = etree.fromstring(parts_of(data)[SLIDE])
        both = root.find(f".//{tag('mc:AlternateContent')}")
        both.getparent().replace(both, versions(both)[0])
        self.shown = {**parts_of(data), SLIDE: etree.tostring(root)}
        self.opened = self.file, self.output = data, self.told()
        self.before: list[bytes] = []
        self.notes: list[str] = []

    def told(self, *changes) -> bytes:
        from tests.office_writer import as_office_deck

        def on(pages):
            for change in changes:
                change(next(one for one in pages[SLIDE].iter(tag("p:sp")) if one[0][0].get("name") == "수식 상자"))
        return as_office_deck(self.shown, on)

    def save(self, *changes) -> list[str]:
        """What each version of the box says once the page is as opened but for *changes*."""
        from html_mcp_web.received import office
        from html_mcp_web.received.pptx_save import splice_pptx

        output = self.told(*changes)
        done = splice_pptx(self.file, self.file, office.as_the_file(self.file, self.output, output, self.opened), mode="editor",
                           pristine=self.opened[0], earlier=self.before[::-1])
        self.before.append(self.file)
        self.file, self.output, self.notes = done.data, output, done.notes
        both = etree.fromstring(parts_of(self.file)[SLIDE]).find(f".//{tag('mc:AlternateContent')}")
        return [words(one) for one in versions(both)] if both is not None else []


def typed(box: etree._Element) -> None:
    next(box.iter(tag("a:t"))).text = "높이는 5 "


def with_fit(kind: str, **values: str) -> bytes:
    parts = parts_of(deck())
    root = etree.fromstring(parts[SLIDE])
    etree.SubElement(versions(root.find(f".//{tag('mc:AlternateContent')}"))[0].find(f".//{tag('a:bodyPr')}"), tag(kind), **values)
    return zipped({**parts, SLIDE: etree.tostring(root)})


def test_what_was_typed_is_undone_after_a_save() -> None:
    page = Page(deck())
    assert page.save(typed) == ["높이는 5 μm 이하"] * 2
    assert not any("picture" in note for note in page.notes)  # the owner deleted none
    assert page.save() == ["두께는 5 μm 이하"] * 2
    assert page.save(typed) == ["높이는 5 μm 이하"] * 2


def test_a_size_the_editor_works_out_alone_is_no_change() -> None:
    def taller(box):
        box.find(f"{tag('p:spPr')}/{tag('a:xfrm')}")[1].set("cy", "510000")

    def smaller(box):
        box.find(f".//{tag('a:normAutofit')}").set("fontScale", "85000")

    page = Page(with_fit("a:spAutoFit"))
    assert page.save(taller) == ["두께는 5 μm 이하", " "] and {place(box)[3] for box in boxes(page.file)} == {"500000"}
    page = Page(with_fit("a:normAutofit", fontScale="92500"))
    assert page.save(smaller) == ["두께는 5 μm 이하", " "]


def test_the_equation_is_deleted_and_comes_back() -> None:
    def without(box):
        for one in list(box.iter("{*}m")):
            one.getparent().remove(one)

    page = Page(deck())
    assert page.save(without) == [] and "두께는 5  이하" in "".join(etree.fromstring(parts_of(page.file)[SLIDE]).itertext())
    assert page.save(without, typed) == []
    assert page.save()[0] == "두께는 5 μm 이하"


def test_a_field_of_the_box_is_not_lost() -> None:
    parts = parts_of(deck())
    root = etree.fromstring(parts[SLIDE])
    paragraph = versions(root.find(f".//{tag('mc:AlternateContent')}"))[0].find(f".//{tag('a:p')}")
    field = etree.SubElement(paragraph, tag("a:fld"), id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}", type="datetime1")
    etree.SubElement(field, tag("a:t")).text = "1/1"
    page = Page(zipped({**parts, SLIDE: etree.tostring(root)}))
    with pytest.raises(ReceivedFileError, match="a field"):
        page.save(lambda box: [one.getparent().remove(one) for one in list(box.iter(tag("a:fld")))])


def test_a_box_that_stands_where_its_layout_says_is_moved() -> None:
    from pptx import Presentation

    data = deck()
    layout = Presentation(io.BytesIO(data)).slides[11].slide_layout
    held = next(one for one in layout.placeholders if one.width)
    parts = parts_of(data)
    root = etree.fromstring(parts[SLIDE])
    for box in versions(root.find(f".//{tag('mc:AlternateContent')}")):
        looks = box.find(tag("p:spPr"))
        looks.remove(looks.find(tag("a:xfrm")))
        etree.SubElement(box.find(f"{tag('p:nvSpPr')}/{tag('p:nvPr')}"), tag("p:ph"), idx=str(held.placeholder_format.idx))
    moved = boxes(edit(zipped({**parts, SLIDE: etree.tostring(root)}), {"op": "set_frame", "block": "s12.sh1", "x": 0})[0])
    assert [place(box) for box in moved] == [["0", str(held.top), str(held.width), str(held.height)]] * 2
    assert moved[1].find(".//{*}blip") is not None


def test_a_slide_changed_beside_an_equation_is_not_copied_in_the_same_batch() -> None:
    from html_mcp_web.native import slides

    ops = [{**replaced("5", "6"), "equation": True}, {"op": "duplicate_slide", "slide": "s12"}]
    with pytest.raises(ReceivedFileError, match="op 2 copies that slide"):
        slides.check(ops, ["op 1", "op 2"])
    slides.check(ops[::-1], ["op 1", "op 2"])
