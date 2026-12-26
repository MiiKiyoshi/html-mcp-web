"""New blocks and pictures put into a Word or Hangul file edited in place, without the editors or a
browser: the fragment is the kit's exporter's, written from a DocumentModel made here, and the places
are those the host would answer."""
from __future__ import annotations

import io
import re
import zipfile

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.document.model import (  # noqa: E402
    Border, Cell, DocumentModel, ListItem, Paragraph, Picture, Run, Table)
from html_mcp_web.docx_export import write_docx  # noqa: E402
from html_mcp_web.hwpx_export import write_hwpx  # noqa: E402
from html_mcp_web.received import insert as inserting  # noqa: E402
from html_mcp_web.received.canon import canonical  # noqa: E402
from html_mcp_web.received.docx_import import W  # noqa: E402
from html_mcp_web.received.hwpx_import import HC, HH, HP  # noqa: E402
from html_mcp_web.received.insert import MARK, frame, insert, named  # noqa: E402
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from tests.documents import read_built  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.received import entries, hangul_sample, hard_docx, hard_hwpx, sample_png, word_docx, word_sample  # noqa: E402

FORMATS = ("docx", "hwpx")
MAIN = {"hwpx": "Contents/section0.xml", "docx": "word/document.xml"}
PNG = sample_png()
OTHER = PNG[:-12] + b"\x00\x00\x00\x04tEXta\x00bc" + (__import__("zlib").crc32(b"tEXta\x00bc")).to_bytes(4, "big") + PNG[-12:]


def text(words: str, **looks) -> Paragraph:
    return Paragraph([Run(words, **looks)], space_before=6, line_height=16.5)


def heading(words: str, level: int = 2) -> Paragraph:
    return Paragraph([Run(words, bold=True, face="sans", size=14)], heading=level, space_before=12, line_height=18)


def item(words: str, list_id: int = 1, ordered: bool = False) -> ListItem:
    return ListItem(Paragraph([Run(words)], indent_left=18, first_line=-18, line_height=16.5), list_id, 0, ordered,
                    "decimal" if ordered else "disc")


def table(*words: str) -> Table:
    line = Border(.5, "000000")
    borders = {"top": line, "right": line, "bottom": line, "left": line}
    return Table([100] * len(words), 1, [Cell(0, column, [Paragraph([Run(word, size=10)])], borders=borders)
                                         for column, word in enumerate(words)], space_before=6)


def figure(data: bytes = PNG, caption: str | None = "Figure 1") -> list[Paragraph]:
    blocks = [Paragraph([Run(picture=Picture(data, 100, 50))], align="center", space_before=6)]
    return blocks + ([Paragraph([Run(caption, size=10)], align="center", caption=True, space_before=6, line_height=15)]
                     if caption else [])


def written(fmt: str, blocks: list, tmp_path) -> bytes:
    path = tmp_path / f"written.{fmt}"
    (write_docx if fmt == "docx" else write_hwpx)(DocumentModel(list(blocks)), path)
    return path.read_bytes()


def fragment(fmt: str, groups: list[list], tmp_path) -> bytes:
    """The file native/rendering.py makes of the blocks of each operation."""
    blocks = [block for number, group in enumerate(groups) for block in (text(f"{MARK}{number}"), *group)]
    return written(fmt, [*blocks, text(f"{MARK}{len(groups)}"), Paragraph([])], tmp_path)


def held(data: bytes) -> int:
    return len(blocks_of(data))


def blocks_of(data: bytes) -> list[etree._Element]:
    package = Package.open(data)
    if package.format == "docx":
        return inserting._word_blocks(package.xml(MAIN["docx"]).find(f"{{{W}}}body"))
    return [block for name in package.sections for block in package.xml(name).findall(f"{{{HP}}}p")]


def words(data: bytes) -> list[str]:
    return ["".join("".join(node.itertext()) for node in block.xpath(".//w:t | hp:run/hp:t", namespaces={"w": W, "hp": HP}))
            for block in blocks_of(data)]


def put(data: bytes, groups: list[list], places: list[int], tmp_path, *, made: bool, ops: list[dict] | None = None):
    fmt = Package.open(data).format
    ops = ops or [{"op": "insert_blocks"} for _ in groups]
    return insert(data, fragment(fmt, groups, tmp_path), ops, held(data),
                  [{"op": number, "at": at} for number, at in enumerate(places)], made)


EVERYTHING = [heading("Added heading"), Paragraph([Run("plain "), Run("bold", bold=True), Run(" and "),
              Run("a link", link="https://example.com/", color="0000FF", underline=True)], space_before=6, line_height=16.5),
              item("dot"), item("first", 2, True), item("second", 2, True), table("x", "y"), *figure()]


@pytest.mark.parametrize("fmt", FORMATS)
def test_blocks_in_a_file_the_kit_made_are_as_its_whole_export_has_them(fmt, tmp_path):
    before = [heading("One"), text("Body one."), heading("Two"), text("Body two.")]
    data = written(fmt, before, tmp_path)
    out, kinds = put(data, [EVERYTHING], [2], tmp_path, made=True)
    whole = written(fmt, [*before[:2], *EVERYTHING, *before[2:]], tmp_path)
    assert words(out) == words(whole)
    assert kinds == [(2, ["b"] * 5 + ["t"] + ["b"] * 2)]
    assert seen(out) == seen(whole)


def seen(data: bytes) -> list[str]:
    """Each paragraph's look with its references followed, so that two files can be told alike."""
    package = Package.open(data)
    fmt, root = package.format, package.xml(MAIN[Package.open(data).format])
    if fmt == "docx":
        shown = [canonical(block, "docx").decode() for block in blocks_of(data)]
        return [re.sub(r'(w14?:\w*(paraId|textId|rsid)\w*|r:(id|embed)|(?<=docPr )id|name)="[^"]*"|<w:numId [^>]*>', "", one)
                for one in shown]
    header = package.xml("Contents/header.xml")

    def entry(kind: str, ref: str) -> str:
        found = next(one for one in header.iter(f"{{{HH}}}{kind}") if one.get("id") == ref)
        kept = etree.fromstring(etree.tostring(found))
        kept.attrib.pop("id")
        for node in kept.iter(etree.Element):
            if node.get("borderFillIDRef"):
                node.set("borderFillIDRef", entry("borderFill", node.get("borderFillIDRef")))
            if node.tag == f"{{{HH}}}heading":
                node.attrib.pop("idRef")
            if node.tag == f"{{{HH}}}fontRef":
                for name in node.attrib:
                    fonts = next(one for one in header.iter(f"{{{HH}}}fontface") if one.get("lang").lower() == name)
                    node.set(name, next(one.get("face") for one in fonts if one.get("id") == node.get(name)))
        return etree.tostring(kept, method="c14n2").decode()

    return [f"{entry('paraPr', p.get('paraPrIDRef'))} " + " ".join(entry("charPr", run.get("charPrIDRef")) + "".join(
        run.itertext(f"{{{HP}}}t")) for run in p.findall(f"{{{HP}}}run")
        if len(run) and run.find(f"{{{HP}}}secPr") is None) for p in root.iter(f"{{{HP}}}p")]


@pytest.mark.parametrize("fmt", FORMATS)
def test_only_the_parts_the_blocks_need_change_and_every_other_block_stays_byte_for_byte(fmt, tmp_path):
    data = {"docx": word_sample, "hwpx": hangul_sample}[fmt]()
    blocks = [text("New words."), table("x"), *figure()]
    out, kinds = put(data, [blocks], [1], tmp_path, made=False)
    was, now = entries(data), entries(out)
    changed = {name for name in was if name in now and was[name][1] != now[name][1]}
    assert set(was) <= set(now)
    assert changed <= ({"word/document.xml", "word/_rels/document.xml.rels", "[Content_Types].xml"} if fmt == "docx"
                       else {MAIN["hwpx"], "Contents/header.xml", "Contents/content.hpf"})
    raw, after = was[MAIN[fmt]][1], now[MAIN[fmt]][1]
    start = next(at for at in range(len(raw)) if raw[at] != after[at])
    end = len(raw) - start
    assert after.endswith(raw[-end:])  # the received bytes, with one stretch put in
    count = len(kinds[0][1])
    assert words(out)[:1] + words(out)[1 + count:] == words(data)


@pytest.mark.parametrize("fmt", FORMATS)
def test_several_places_and_the_start(fmt, tmp_path):
    data = written(fmt, [text("a"), text("b"), text("c")], tmp_path)
    out, kinds = put(data, [[text("top"), text("top 2")], [text("middle")], [text("last")]], [0, 1, 3], tmp_path, made=True)
    assert kinds == [(0, ["b", "b"]), (1, ["b"]), (3, ["b"])]
    assert words(out) == ["top", "top 2", "a", "middle", "b", "c", "last"]


def test_the_refs_of_a_batch_count_the_new_blocks():
    assert named(["b0", "t2", "h0.p0"], [(0, ["b", "b"]), (2, ["t"])]) == ["b0", "b1", "b2", "t4", "t5", "h0.p0"]


def test_the_section_settings_of_a_hangul_file_stay_in_its_first_paragraph(tmp_path):
    for data, made in ((written("hwpx", [text("a"), text("b")], tmp_path), True), (hard_hwpx(), False)):
        out, _ = put(data, [[text("top")]], [0], tmp_path, made=made)
        holders = [number for number, block in enumerate(blocks_of(out)) if block.find(f"{{{HP}}}run/{{{HP}}}secPr") is not None]
        assert holders == [0]
        assert words(out) == ["top", *words(data)]


@pytest.mark.parametrize("fmt", FORMATS)
def test_ids_are_unique_and_every_reference_is_there(fmt, tmp_path):
    data = written(fmt, [text("a"), *EVERYTHING], tmp_path)
    again = [ListItem(one.paragraph, one.list_id + 2, one.level, one.ordered, one.format) if isinstance(one, ListItem) else one
             for one in EVERYTHING]
    out, _ = put(data, [EVERYTHING, again], [1, 2], tmp_path, made=True)
    package = Package.open(out)
    if fmt == "docx":
        root = package.xml(MAIN["docx"])
        ids = [node.get("id") for node in root.iter("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr")]
        links = package.relationships(MAIN["docx"])
        used = {value for node in root.iter(etree.Element) for name, value in node.attrib.items() if "relationships}" in name}
        assert used <= set(links) and all(away or target in package.names for _, target, away in links.values())
        numbering = package.xml("word/numbering.xml")
        numbers = [one.get(f"{{{W}}}numId") for one in numbering.iter(f"{{{W}}}num")]
        assert len(set(numbers)) == len(numbers)
        used = [node.get(f"{{{W}}}val") for node in root.iter(f"{{{W}}}numId")]
        assert set(used) <= set(numbers) and len(set(used)) == 6  # each list counts on its own
    else:
        root, header = package.xml(MAIN["hwpx"]), package.xml("Contents/header.xml")
        ids = [node.get("id") for node in root.iter(f"{{{HP}}}tbl", f"{{{HP}}}pic", f"{{{HP}}}fieldBegin")]
        begun = {node.get("id") for node in root.iter(f"{{{HP}}}fieldBegin")}
        assert {node.get("beginIDRef") for node in root.iter(f"{{{HP}}}fieldEnd")} == begun and len(begun) == 3
        assert {node.get("binaryItemIDRef") for node in root.iter(f"{{{HC}}}img")} <= set(package.manifest())
        for holder in header.iter(etree.Element):
            if holder.get("itemCnt"):
                assert int(holder.get("itemCnt")) == len(holder), holder.tag
    assert len(set(ids)) == len(ids)
    assert len([name for name in package.names if name.endswith(".png") and "Preview" not in name]) == 1  # one image, once


# A received file's own formats


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_received_files_headings_and_body_text_take_its_own_formats(fmt, tmp_path):
    data = {"docx": hard_docx, "hwpx": hard_hwpx}[fmt]()
    tall = {"docx": 30, "hwpx": 30}[fmt]
    out, _ = put(data, [[text("Some new body words.")]], [tall], tmp_path, made=False)
    new = blocks_of(out)[tall]
    if fmt == "docx":
        def look(block):
            return [canonical(one, "docx") if one is not None and (one.attrib or len(one)) else b"" for one in (
                block.find(f"{{{W}}}pPr/{{{W}}}pStyle"), block.find(f"{{{W}}}r/{{{W}}}rPr"))]
        assert look(new) in [look(block) for block in blocks_of(data)]
    else:
        assert (new.get("paraPrIDRef"), new[0].get("charPrIDRef")) in {
            (block.get("paraPrIDRef"), run.get("charPrIDRef")) for block in blocks_of(data) for run in block.findall(f"{{{HP}}}run")}


def test_a_word_heading_takes_the_format_of_the_files_own_heading(tmp_path):
    data = word_docx('<w:p><w:pPr><w:pStyle w:val="Heading1"/><w:spacing w:before="480"/></w:pPr><w:r><w:rPr><w:color w:val="112233"/>'
                     '</w:rPr><w:t>Own heading</w:t></w:r></w:p><w:p><w:r><w:rPr><w:sz w:val="26"/></w:rPr><w:t>Own body</w:t></w:r></w:p>',
                     styles='<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/>'
                            '</w:pPr></w:style>')
    out, _ = put(data, [[heading("New", 1), Paragraph([Run("x "), Run("b", bold=True)], space_before=6, line_height=16.5)]], [2],
                 tmp_path, made=False)
    head, body = blocks_of(out)[2:4]
    assert head.find(f"{{{W}}}pPr/{{{W}}}spacing").get(f"{{{W}}}before") == "480"
    assert head.find(f"{{{W}}}r/{{{W}}}rPr/{{{W}}}color").get(f"{{{W}}}val") == "112233"
    assert head.find(f"{{{W}}}r/{{{W}}}rPr/{{{W}}}sz") is None and head.find(f"{{{W}}}r/{{{W}}}rPr/{{{W}}}rFonts") is None
    looks = [[etree.QName(kid).localname for kid in run.find(f"{{{W}}}rPr")] for run in body.findall(f"{{{W}}}r")]
    assert looks == [["sz"], ["b", "sz"]]


@pytest.mark.parametrize("fmt", FORMATS)
def test_text_beside_a_picture_in_its_line_is_body_text_and_a_table_keeps_its_gap(fmt, tmp_path):
    data = {"docx": word_sample, "hwpx": hangul_sample}[fmt]()
    line = Paragraph([Run("with "), Run(picture=Picture(PNG, 10, 10)), Run(" in it")], space_before=6, line_height=16.5)
    out, _ = put(data, [[text("plain"), line, table("x"), text("under")]], [2], tmp_path, made=False)
    plain, beside, held_table, under = blocks_of(out)[2:6]
    if fmt == "docx":
        assert canonical(plain.find(f"{{{W}}}pPr"), "docx") == canonical(beside.find(f"{{{W}}}pPr"), "docx")
        assert under.find(f"{{{W}}}pPr/{{{W}}}spacing").get(f"{{{W}}}before") == "120"
    else:
        assert plain.get("paraPrIDRef") == beside.get("paraPrIDRef") == under.get("paraPrIDRef")
        shape = next(one for one in Package.open(out).xml("Contents/header.xml").iter(f"{{{HH}}}paraPr")
                     if one.get("id") == held_table.get("paraPrIDRef"))
        assert [node.get("value") for node in shape.iter(f"{{{HC}}}next")] == ["600", "1200"]


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_heading_of_a_level_the_file_has_not_is_refused(fmt, tmp_path):
    data = {"docx": lambda: word_docx("<w:p><w:r><w:t>words</w:t></w:r></w:p>"), "hwpx": hard_hwpx}[fmt]()
    with pytest.raises(ReceivedFileError, match="no heading of level 6 .*nothing was written"):
        put(data, [[heading("New", 6)]], [1], tmp_path, made=False)


# Pictures


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_picture_is_replaced_in_place_and_the_old_one_goes(fmt, tmp_path):
    data = written(fmt, [text("a"), *figure(), text("b")], tmp_path)
    op = {"op": "replace_picture", "block": "b1", "path": "x.png", "source": "figma 12:3", "alt": "a square"}
    out, kinds = put(data, [figure(OTHER, None)], [1], tmp_path, made=True, ops=[op])
    assert kinds == [] and words(out) == words(data)
    package = Package.open(out)
    pictures = [name for name in package.names if name.endswith(".png") and "Preview" not in name]
    assert [package.read(name) for name in pictures] == [OTHER]
    main = package.read(MAIN[fmt]).decode()
    assert "source: figma 12:3" in main and "a square" in main


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_linked_picture_says_where_it_is_made(fmt, tmp_path):
    """Catches: the link of a page's figure lost in the file made of it, or an old link beside a new picture."""
    from html_mcp_web.received.insert import pictures

    def linked(source, data=PNG):
        return Paragraph([Run(picture=Picture(data, 50, 50, source))])

    data = written(fmt, [text("a"), linked("figma 1:2"), linked(None)], tmp_path)
    assert list(pictures(data))[:1] == [("b1", ["figma 1:2"])] and [None] in dict(pictures(data)).values()
    for theirs, op, said in (("figma 3:4", {}, "figma 3:4"), (None, {}, "figma 1:2"), ("figma 3:4", {"source": "x"}, "x")):
        op = {"op": "replace_picture", "block": "b1", "path": "x.png", **op}
        out, _ = put(data, [[linked(theirs, OTHER)]], [1], tmp_path, made=True, ops=[op])
        assert dict(pictures(out))["b1"] == [said]


@needs_browser
def test_a_pages_figures_keep_their_links_in_word_and_hangul(tmp_path):
    """Catches: the link lost on the way from the page, or taken for one by a figure that has none."""
    from html_mcp_web.received.insert import pictures

    svg = ('<svg xmlns="http://www.w3.org/2000/svg" {} width="80" height="40" viewBox="0 0 80 40">'
           '<rect width="80" height="40" fill="#0a7"/></svg>').format
    (tmp_path / "plot.svg").write_text("<!-- a plot -->" + svg('data-datadeck="~/iv.datadeck#g1"'), "utf-8")
    link = "https://www.figma.com/design/k?node-id=1-2&amp;t=a"
    linked = svg(f'data-figma="{link}"')
    _, model = read_built(tmp_path, f"<figure>{linked}</figure>\n<figure>{svg('')}</figure>\n"
                                    '<figure><img src="plot.svg" alt=""></figure>')
    for fmt in FORMATS:
        assert [source for _, held in pictures(written(fmt, model.blocks, tmp_path)) for source in held] == [
            "https://www.figma.com/design/k?node-id=1-2&t=a", None, "~/iv.datadeck#g1"]


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_replaced_picture_still_shown_elsewhere_stays(fmt, tmp_path):
    data = written(fmt, [text("a"), *figure(), *figure(), text("b")], tmp_path)
    op = {"op": "replace_picture", "block": "b1", "path": "x.png"}
    out, _ = put(data, [figure(OTHER, None)], [1], tmp_path, made=True, ops=[op])
    package = Package.open(out)
    assert {package.read(name) for name in package.names if name.endswith(".png") and "Preview" not in name} == {PNG, OTHER}


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_paragraph_without_exactly_one_picture_is_refused(fmt, tmp_path):
    two = Paragraph([Run(picture=Picture(PNG, 50, 50)), Run(picture=Picture(PNG, 50, 50))])
    data = written(fmt, [text("a"), two], tmp_path)
    for at, said in ((0, "holds no picture"), (1, "holds 2 pictures")):
        with pytest.raises(ReceivedFileError, match=said):
            put(data, [figure(OTHER, None)], [at], tmp_path, made=True, ops=[{"op": "replace_picture", "block": f"b{at}"}])


# Places


def test_two_tables_never_touch_in_word_and_one_never_ends_it(tmp_path):
    data = written("docx", [text("a"), table("x"), text("b")], tmp_path)
    out, _ = put(data, [[table("y")]], [2], tmp_path, made=True)
    assert [etree.QName(block).localname for block in blocks_of(out)] == ["p", "tbl", "p", "tbl", "p"]
    out, _ = put(data, [[table("y")]], [3], tmp_path, made=True)
    assert [etree.QName(block).localname for block in blocks_of(out)] == ["p", "tbl", "p", "tbl", "p"]


@pytest.mark.parametrize("fmt", FORMATS)
def test_two_operations_at_one_place_stand_in_their_order(fmt, tmp_path):
    data = written(fmt, [text("a"), text("b")], tmp_path)
    out, _ = put(data, [[text("1")], [text("2"), table("3")], [table("4"), text("5")], [text("6")]], [0, 0, 1, 1], tmp_path, made=True)
    assert [one for one in words(out) if one] == ["1", "2", *(["3"] if fmt == "docx" else []), "a", *(
        ["4"] if fmt == "docx" else []), "5", "6", "b"]
    if fmt == "hwpx":
        assert blocks_of(out)[0].find(f"{{{HP}}}run/{{{HP}}}secPr") is not None


def test_the_page_of_a_place_is_the_page_of_what_comes_after_it():
    """Catches: blocks drawn for the section the anchor ends, when they go in the next one; more columns."""
    def section(width: int, columns: str = "") -> str:
        return (f'<w:sectPr><w:pgSz w:w="{width}" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" '
                f'w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>{columns}</w:sectPr>')
    data = word_docx(f"<w:p><w:r><w:t>a</w:t></w:r></w:p><w:p><w:pPr>{section(11906)}</w:pPr></w:p><w:p><w:r><w:t>b</w:t></w:r></w:p>",
                     section=section(16838, '<w:cols w:num="2" w:space="720"/>'))
    widths = {after: [float(value) for value in frame(data, after).split()] for after in ("start", "b0", "b1", "b2")}
    assert [round(widths[after][0]) for after in ("start", "b0", "b1", "b2")] == [210, 210, 297, 297]
    page = widths["b2"]
    assert page[0] - page[3] - page[5] == pytest.approx((297 - 50.8 - 12.7) / 2, abs=.2)


def test_a_count_that_differs_from_the_hosts_is_refused(tmp_path):
    data = written("docx", [text("a")], tmp_path)
    with pytest.raises(ReceivedFileError, match="cannot be told apart"):
        insert(data, fragment("docx", [[text("x")]], tmp_path), [{"op": "insert_blocks"}], 5, [{"op": 0, "at": 1}], True)
