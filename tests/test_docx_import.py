"""Importing a received Word file into the imported-HTML vocabulary.

Every document here is checked by `imported`: its HTML reads back with read_content, compares
as no change with itself, and an oracle written apart from the importer resolves each address
to the element it names, finds every received paragraph, table, row and cell exactly once and
every paragraph child after w:pPr in exactly one item, and each field at its w:sdt or at the
runs from its fldChar begin to its end.
Each test names the mutation of docx_import.py it catches.
"""
from __future__ import annotations

import hashlib
import html
import io
import random
import re
import time
import zipfile
from collections import Counter

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402
from PIL import Image  # noqa: E402

from html_mcp_web.received.address import element_at, parse_address  # noqa: E402
from html_mcp_web.received.diff import compare  # noqa: E402
from html_mcp_web.received.docx_import import Imported, import_docx  # noqa: E402
from html_mcp_web.received.markup import (  # noqa: E402
    Field, Locked, Marks, Para, Piece, Tab, TableBlock, Text, read_content)
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from tests.received import DATE, entries, word_docx  # noqa: E402

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MAIN = "word/document.xml"
IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
HYPERLINK = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
HEADER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/header"
FOOTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer"
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
PIC = 'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
LETTER = ('<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" '
          'w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>')


def png(size=(2, 2), kind="PNG") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, kind)
    return buffer.getvalue()


def emf() -> bytes:
    """The header of an EMF file: record type 1, size 108, the " EMF" signature at 40."""
    data = bytearray(108)
    data[0:4] = (1).to_bytes(4, "little")
    data[4:8] = (108).to_bytes(4, "little")
    data[40:44] = b" EMF"
    return bytes(data)


def hashed(data: bytes, extension: str) -> str:
    return f"{hashlib.sha256(data).hexdigest()[:16]}.{extension}"


def with_entries(data: bytes, extra: dict[str, bytes]) -> bytes:
    """*data* with the entries *extra* written after its own."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for info, payload in entries(data).values():
            archive.writestr(info, payload)
        for name, payload in extra.items():
            info = zipfile.ZipInfo(name, DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, payload)
    return buffer.getvalue()


def word_part(root: str, inner: str) -> bytes:
    from tests.received import WORD_DECLARATION, WORD_NAMESPACES
    return f"{WORD_DECLARATION}<{root} {WORD_NAMESPACES}>{inner}</{root}>".encode()


def rel(rid: str, kind: str, target: str, external: bool = False) -> str:
    mode = ' TargetMode="External"' if external else ""
    return f'<Relationship Id="{rid}" Type="{kind}" Target="{target}"{mode}/>'


def inline_picture(rid: str, cx: int = 914400, cy: int = 457200, attribute: str = "r:embed") -> str:
    return (
        '<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="1" name="Picture 1"/>'
        f'<a:graphic {A}><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:pic {PIC}><pic:nvPicPr><pic:cNvPr id="1" name="a.png"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip {attribute}="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        '<pic:spPr/></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')


#: A text box as Word writes it: the wps shape in mc:Choice, the VML one in mc:Fallback, each
#: holding a paragraph of its own that the page must not show as a block.
TEXT_BOX = (
    '<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing>'
    '<wp:anchor distT="0" distB="0" distL="114300" distR="114300" simplePos="0" relativeHeight="1" behindDoc="0" '
    'locked="0" layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/><wp:extent cx="914400" cy="457200"/>'
    f'<wp:docPr id="2" name="Text Box 2"/><a:graphic {A}>'
    '<a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"><wps:wsp><wps:txbx>'
    '<w:txbxContent><w:p><w:r><w:t>In the box</w:t></w:r></w:p></w:txbxContent></wps:txbx></wps:wsp>'
    '</a:graphicData></a:graphic></wp:anchor></w:drawing></mc:Choice><mc:Fallback><w:pict><v:shape>'
    '<v:textbox><w:txbxContent><w:p><w:r><w:t>In the box</w:t></w:r></w:p></w:txbxContent></v:textbox>'
    '</v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r>')


def page_html(result: Imported) -> str:
    return f'<!doctype html><html><head><title>t</title></head><body data-page="{result.page}" data-look="{result.look}">\n{result.html}\n</body></html>'


def imported(data: bytes, media_dir: str = "media") -> tuple[Package, Imported]:
    """The import of *data*, after the checks every import must pass: it reads back, compares as
    no change with itself, and the oracle finds each address where it points and each received
    block once."""
    package = Package.open(data)
    result = import_docx(package, "Letter", media_dir=media_dir)
    document = page_html(result)
    diff = compare(document, document)
    assert (diff.changes, diff.errors, diff.locked_errors, diff.locked_edited) == ([], [], [], set())
    oracle(package, read_content(document))
    covered(package, result)
    return package, result


# The oracle: written apart from the importer, over the read-back model and lxml's own walk.

def local(element) -> str:
    return etree.QName(element).localname


def resolve(package: Package, src: str):
    address = parse_address(src, package.main)
    element = element_at(package.xml(address.part), address.path)
    if address.last is None:
        return [element]
    parent = element.getparent()
    siblings = [child for child in parent if isinstance(child.tag, str)]
    return siblings[address.path[-1]:address.last + 1]


def run_text(run) -> str:
    out = []
    for child in run:
        name = local(child) if isinstance(child.tag, str) else ""
        if name == "t":
            out.append(re.sub(r"[\x00-\x08\x0a-\x1f]", " ", child.text or ""))
        elif name == "tab":
            out.append("\t")
        elif name in ("br", "cr"):
            out.append("\n")
    return "".join(out)


def oracle(package: Package, content) -> None:
    seen: list[str] = []

    def blocks(items):
        for block in items:
            seen.append(block.src)
            if isinstance(block, Locked):
                continue
            if isinstance(block, TableBlock):
                assert [local(e) for e in resolve(package, block.src)] == ["tbl"]
                for row in block.rows:
                    seen.append(row.src)
                    assert [local(e) for e in resolve(package, row.src)] == ["tr"]
                    for cell in row.cells:
                        seen.append(cell.src)
                        assert [local(e) for e in resolve(package, cell.src)] == ["tc"]
                        blocks(cell.blocks)
                continue
            assert [local(e) for e in resolve(package, block.src)] == ["p"]
            texts: dict[str, list[str]] = {}
            for item in block.items:
                if isinstance(item, Locked):
                    seen.append(item.src)
                    assert item.src.startswith(block.src + "/")
                    resolve(package, item.src)
                elif isinstance(item, Field):
                    seen.append(item.src)
                    assert item.src.startswith(block.src + "/")
                    form_field_or_control(package, item.src)
                elif isinstance(item, Piece):
                    assert item.run is not None and item.run.startswith(block.src + "/")
                    piece = item.item
                    texts.setdefault(item.run, []).append(
                        piece.text if isinstance(piece, Text) else "\t" if isinstance(piece, Tab) else "\n")
            for run, parts in texts.items():
                runs = resolve(package, run)
                assert {local(r) for r in runs} == {"r"}
                properties = {etree.tostring(r.find(f"{{{W}}}rPr"), method="c14n", exclusive=True)
                              if r.find(f"{{{W}}}rPr") is not None else b"" for r in runs}
                assert len(properties) == 1, f"run group {run} joins runs that look different"
                assert "".join(parts) == "".join(run_text(r) for r in runs)

    for story in (content.header, content.body, content.footer):
        if story is None:
            continue
        if story.src is not None:
            seen.append(story.src)
            assert local(resolve(package, story.src)[0]) in ("hdr", "ftr")
        blocks(story.blocks)
    assert len(seen) == len(set(seen)), "an address is written twice"

    # Every received paragraph, table, row and cell once, found by lxml's own walk of each story.
    # A cell continuing a vertical merge may be left out, with what it holds; the merge tests
    # say which.
    hidden = {"txbxContent", "AlternateContent", "pict", "drawing", "object"}
    roots = [package.xml(MAIN).find(f"{{{W}}}body")] + [
        resolve(package, story.src)[0] for story in (content.header, content.footer) if story is not None]
    expected, optional = set(), set()
    for root in roots:
        for element in root.iter(f"{{{W}}}p", f"{{{W}}}tbl", f"{{{W}}}tr", f"{{{W}}}tc"):
            if {local(a) for a in element.iterancestors()} & hidden:
                continue
            if any(continued(a) for a in [element, *element.iterancestors()]):
                optional.add(element)
            else:
                expected.add(element)
    found = set()
    for src in seen:
        address = parse_address(src, package.main)
        if address.last is None and address.path:
            element = element_at(package.xml(address.part), address.path)
            if local(element) in ("p", "tbl", "tr", "tc"):
                found.add(element)
    assert expected <= found <= expected | optional


def covered(package: Package, result: Imported) -> None:
    """Each paragraph's items, read from the HTML in order (empty spans too), cover its element
    children after w:pPr once each, without a gap or overlap."""
    for src, attributes, inner in re.findall(r'<p data-src="([^"]*)"([^>]*)>(.*?)</p>', result.html):
        if "data-locked" in attributes:
            continue  # a paragraph locked whole is compared whole and covers itself
        src = html.unescape(src)
        paragraph = resolve(package, src)[0]
        children = [child for child in paragraph if isinstance(child.tag, str)]
        expected = [index for index, child in enumerate(children) if local(child) != "pPr"]
        seen_indices = []
        for value in re.findall(r'data-(?:run|src)="([^"]*)"', inner):
            address = parse_address(html.unescape(value), package.main)
            parent = parse_address(src, package.main)
            assert (address.part, address.path[:-1]) == (parent.part, parent.path), value
            seen_indices.extend(range(address.path[-1], (address.last or address.path[-1]) + 1))
        assert seen_indices == expected, f"paragraph {src} covers {seen_indices}, not {expected}"


def form_field_or_control(package: Package, src: str) -> None:
    """A field's address names an inline w:sdt, or the runs from the one whose fldChar begin holds
    w:ffData to the one holding its end."""
    elements = resolve(package, src)
    if len(elements) == 1:
        assert local(elements[0]) == "sdt" and local(elements[0].getparent()) == "p", src
        return
    begin = elements[0].find(f"{{{W}}}fldChar")
    end = elements[-1].find(f"{{{W}}}fldChar")
    assert {local(e) for e in elements} == {"r"}, src
    assert begin.get(f"{{{W}}}fldCharType") == "begin" and begin.find(f"{{{W}}}ffData") is not None, src
    assert end.get(f"{{{W}}}fldCharType") == "end", src


def continued(element) -> bool:
    """A cell that continues a vertical merge (its paragraphs are not shown)."""
    if local(element) != "tc":
        return False
    merge = element.find(f"{{{W}}}tcPr/{{{W}}}vMerge")
    return merge is not None and merge.get(f"{{{W}}}val") in (None, "continue")


def paragraphs(result: Imported) -> list[str]:
    return re.findall(r"<p [^>]*>.*?</p>", result.html)


# The brief's tests.

STRONG = ('<w:style w:type="character" w:styleId="Strong"><w:name w:val="Strong"/><w:basedOn w:val="Emphasis"/>'
          '<w:rPr><w:b/></w:rPr></w:style>'
          '<w:style w:type="character" w:styleId="Emphasis"><w:name w:val="Emphasis"/></w:style>')


def test_paragraphs_and_runs_carry_their_addresses_and_look():
    """Catches: run addresses counted without w:pPr, a character style's marks left out, w:sz
    read as points, w:jc ignored."""
    body = ('<w:p w:rsidR="00A1"><w:pPr><w:jc w:val="center"/></w:pPr>'
            '<w:r><w:t xml:space="preserve">Plain </w:t></w:r>'
            '<w:r><w:rPr><w:rStyle w:val="Strong"/></w:rPr><w:t>Bold</w:t></w:r>'
            '<w:r><w:rPr><w:color w:val="FF0000"/><w:sz w:val="28"/></w:rPr><w:t>Red</w:t></w:r></w:p>')
    _, result = imported(word_docx(body, styles=STRONG))
    assert paragraphs(result) == [
        '<p data-src="/0/0" style="text-align: center"><span data-run="/0/0/1">Plain </span>'
        '<span data-run="/0/0/2" style="font-weight: 700">Bold</span>'
        '<span data-run="/0/0/3" style="color: #FF0000; font-size: 14pt">Red</span></p>']


def test_runs_word_split_are_one_span():
    """Review Focus. Catches: runs grouped by w:rsidR, a group that takes a run of another look,
    a group carried across a proofing mark."""
    runs = "".join(f'<w:r w:rsidR="00A1B2C{i:X}"><w:rPr><w:rFonts w:hint="eastAsia"/><w:lang w:val="en-GB"/></w:rPr>'
                   f'<w:t xml:space="preserve">word{i} </w:t></w:r>' for i in range(12))
    bold = '<w:r><w:rPr><w:b/><w:rFonts w:hint="eastAsia"/></w:rPr><w:t>bold</w:t></w:r>'
    tail = ('<w:proofErr w:type="spellStart"/><w:r><w:t>Teh</w:t></w:r><w:proofErr w:type="spellEnd"/>'
            '<w:r><w:t xml:space="preserve"> end</w:t></w:r>')
    body = f'<w:p w:rsidR="00A1" w:rsidRDefault="00A1"><w:pPr><w:rPr><w:b/></w:rPr></w:pPr>{runs}{bold}{tail}</w:p>'
    _, result = imported(word_docx(body))
    text = "".join(f"word{i} " for i in range(12))
    assert paragraphs(result) == [
        f'<p data-src="/0/0"><span data-run="/0/0/1-12">{text}</span>'
        '<span data-run="/0/0/13" style="font-weight: 700">bold</span>'
        '<span data-src="/0/0/14" data-locked="mark"></span><span data-run="/0/0/15">Teh</span>'
        '<span data-src="/0/0/16" data-locked="mark"></span><span data-run="/0/0/17"> end</span></p>']


def test_tabs_breaks_and_escaped_text():
    """Review Focus. Catches: text written unescaped, a tab or break dropped, a carriage return
    or line feed in w:t written as a break, a page break taken for a line break."""
    body = ('<w:p><w:r><w:t xml:space="preserve">a&lt;b &amp; "c"</w:t><w:tab/><w:t>d</w:t><w:br/>'
            '<w:t>e&#13;f&#10;</w:t><w:br w:type="textWrapping"/><w:cr/><w:t>g</w:t><w:lastRenderedPageBreak/></w:r>'
            '<w:r><w:br w:type="page"/></w:r></w:p>')
    package, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-run="/0/0/0">a&lt;b &amp; "c"<span data-tab></span>d<br>e f <br><br>g</span>'
        '<span data-src="/0/0/1" data-locked="page break"></span></p>']
    # The page shows a space; the received XML keeps its carriage return.
    assert "e\rf" in "".join(package.xml(MAIN).itertext())


def test_marks_and_locked_objects_keep_their_place():
    """Catches: a mark dropped or moved, a field shown as its instruction or split into runs, a
    picture written without its bytes or at the wrong size, an EMF given a src, an anchored text
    box's paragraph shown as a block, the media folder not the one passed."""
    picture, metafile = png(), emf()
    body = (
        '<w:p><w:pPr><w:spacing w:after="0"/></w:pPr>'
        '<w:bookmarkStart w:id="0" w:name="here"/><w:r><w:t>Text</w:t></w:r><w:bookmarkEnd w:id="0"/>'
        '<w:commentRangeStart w:id="1"/><w:r><w:t xml:space="preserve"> commented</w:t></w:r>'
        '<w:commentRangeEnd w:id="1"/><w:r><w:commentReference w:id="1"/></w:r>'
        '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="1"/></w:r>'
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>3</w:t></w:r>'
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        '<w:hyperlink r:id="rId12" w:history="1"><w:r><w:t>site</w:t></w:r></w:hyperlink>'
        + inline_picture("rId10") + TEXT_BOX + inline_picture("rId11", 635000, 635000)
        + '<w:r><w:footnoteReference w:id="2"/></w:r>'
        '<m:oMath><m:r><m:t>x=1</m:t></m:r></m:oMath></w:p>')
    rels = (rel("rId10", IMAGE, "media/image1.png") + rel("rId11", IMAGE, "media/image2.emf")
            + rel("rId12", HYPERLINK, "https://example.com/", external=True))
    _, result = imported(word_docx(body, media={"image1.png": picture, "image2.emf": metafile}, rels=rels),
                         media_dir="letter/media")
    name = hashed(picture, "png")
    assert paragraphs(result) == [
        '<p data-src="/0/0">'
        '<span data-src="/0/0/1" data-locked="bookmark"></span><span data-run="/0/0/2">Text</span>'
        '<span data-src="/0/0/3" data-locked="bookmark"></span>'
        '<span data-src="/0/0/4" data-locked="comment"></span><span data-run="/0/0/5"> commented</span>'
        '<span data-src="/0/0/6" data-locked="comment"></span><span data-src="/0/0/7" data-locked="comment"></span>'
        '<span data-src="/0/0/8" data-locked="footnote">1</span>'
        '<span data-src="/0/0/9-13" data-locked="field">3</span>'
        '<span data-src="/0/0/14" data-locked="link">site</span>'
        f'<img data-src="/0/0/15" data-locked="picture" src="letter/media/{name}" style="width: 72pt; height: 36pt">'
        '<span data-src="/0/0/16" data-locked="text box">In the box</span>'
        '<span data-src="/0/0/17" data-locked="picture">picture (EMF)</span>'
        '<span data-src="/0/0/18" data-locked="footnote">2</span>'
        '<span data-src="/0/0/19" data-locked="equation"></span></p>']
    assert result.media == {name: picture}
    assert result.report[0] == ("1 paragraph, 1 picture; locked: 2 bookmarks, 3 comments, 2 footnotes, 1 field, "
                                "1 link, 1 text box, 1 picture, 1 equation")


def cell(text: str, properties: str = "") -> str:
    return f"<w:tc><w:tcPr><w:tcW w:w=\"2000\" w:type=\"dxa\"/>{properties}</w:tcPr><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>"


def table(rows: list[str], columns: int = 3) -> str:
    grid = "".join('<w:gridCol w:w="2000"/>' for _ in range(columns))
    return (f'<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="0" w:type="auto"/></w:tblPr>'
            f'<w:tblGrid>{grid}</w:tblGrid>' + "".join(f"<w:tr>{row}</w:tr>" for row in rows) + "</w:tbl>")


def shape(result: Imported, index: int = 0):
    """Each row of the body's table *index* as (src, [(cell src, colspan, rowspan, text)])."""
    content = read_content(page_html(result))
    tables = [block for block in content.body.blocks if isinstance(block, TableBlock)]
    return [(row.src, [(c.src, c.span[0], c.span[1], " ".join(b.text for b in c.blocks if isinstance(b, Para)))
                       for c in row.cells]) for row in tables[index].rows]


def test_tables_keep_merges():
    """Catches: gridSpan ignored, a rowspan not counted, a continuation cell written, a nested
    table flattened into its cell's paragraphs."""
    nested = table([cell("n1") + cell("n2")], 2)
    rows = [cell("A1", '<w:gridSpan w:val="2"/>') + cell("C1"),
            cell("A2", '<w:vMerge w:val="restart"/>') + cell("B2") + cell("C2"),
            cell("", "<w:vMerge/>") + cell("B3")
            + f'<w:tc><w:tcPr><w:tcW w:w="2000" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>C3</w:t></w:r></w:p>{nested}<w:p/></w:tc>']
    _, result = imported(word_docx(table(rows) + "<w:p/>"))
    assert shape(result) == [
        ("/0/0/2", [("/0/0/2/0", 2, 1, "A1"), ("/0/0/2/1", 1, 1, "C1")]),
        ("/0/0/3", [("/0/0/3/0", 1, 2, "A2"), ("/0/0/3/1", 1, 1, "B2"), ("/0/0/3/2", 1, 1, "C2")]),
        ("/0/0/4", [("/0/0/4/1", 1, 1, "B3"), ("/0/0/4/2", 1, 1, "C3 ")])]
    assert ('<td data-src="/0/0/4/2"><p data-src="/0/0/4/2/1"><span data-run="/0/0/4/2/1/0">C3</span></p>\n'
            '<table data-src="/0/0/4/2/2">') in result.html
    assert result.report[0] == "11 paragraphs, 2 tables of 9 cells"


def test_merges_follow_the_grid_column():
    """Catches: rowspan counted by cell index rather than grid column (gridBefore and gridSpan
    shift a cell's column), a continuation in another column taken as this one's, gridBefore
    written as a cell."""
    rows = [cell("A1") + cell("B1", '<w:vMerge w:val="restart"/>') + cell("C1"),
            '<w:trPr><w:gridBefore w:val="1"/></w:trPr>' + cell("", "<w:vMerge/>") + cell("C2"),
            cell("A3", '<w:gridSpan w:val="2"/>') + cell("C3", "<w:vMerge/>"),
            '<w:trPr><w:gridAfter w:val="1"/></w:trPr>' + cell("A4") + cell("", '<w:vMerge w:val="continue"/>')]
    _, result = imported(word_docx(table(rows)))
    assert shape(result) == [
        ("/0/0/2", [("/0/0/2/0", 1, 1, "A1"), ("/0/0/2/1", 1, 2, "B1"), ("/0/0/2/2", 1, 1, "C1")]),
        ("/0/0/3", [("/0/0/3/2", 1, 1, "C2")]),
        # C3's continuation has no restart above it in its column: Word shows it as a cell.
        ("/0/0/4", [("/0/0/4/0", 2, 1, "A3"), ("/0/0/4/1", 1, 1, "C3")]),
        # A4's neighbour continues nothing: B3 lies under A3's span, which is not merged down.
        ("/0/0/5", [("/0/0/5/1", 1, 1, "A4"), ("/0/0/5/2", 1, 1, "")])]


def test_tracked_changes_show_as_locked_marks():
    """Catches: an insertion's runs shown as plain spans, a deletion's w:delText left out, a
    tracked change split into its runs, a deletion given the insertion's kind (the page strikes
    the deletion kind through)."""
    body = ('<w:p><w:r><w:t xml:space="preserve">Kept </w:t></w:r>'
            '<w:ins w:id="1" w:author="Kim" w:date="2026-12-01T00:00:00Z"><w:r><w:t>added</w:t></w:r>'
            '<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve"> bold</w:t></w:r></w:ins>'
            '<w:del w:id="2" w:author="Kim"><w:r><w:delText>gone</w:delText></w:r></w:del>'
            '<w:moveFrom w:id="3" w:author="Kim"><w:r><w:delText>from</w:delText></w:r></w:moveFrom>'
            '<w:moveTo w:id="4" w:author="Kim"><w:r><w:t>to</w:t></w:r></w:moveTo></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-run="/0/0/0">Kept </span>'
        '<span data-src="/0/0/1" data-locked="tracked insertion">added bold</span>'
        '<span data-src="/0/0/2" data-locked="tracked deletion">gone</span>'
        '<span data-src="/0/0/3" data-locked="tracked deletion">from</span>'
        '<span data-src="/0/0/4" data-locked="tracked insertion">to</span></p>']
    assert result.report[0] == "1 paragraph; locked: 2 tracked insertions, 2 tracked deletions"


def test_page_header_and_footer_come_from_the_first_section():
    """Catches: the page read from the body's section when a paragraph's comes first, twips
    converted wrongly, the header part's addresses written as the main part's, a first-page
    header shown or left out of the report."""
    first = ('<w:sectPr><w:headerReference w:type="first" r:id="rId20"/>'
             '<w:headerReference w:type="default" r:id="rId3"/><w:footerReference w:type="default" r:id="rId4"/>'
             '<w:footerReference w:type="even" r:id="rId21"/><w:pgSz w:w="12240" w:h="15840"/>'
             '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" '
             'w:gutter="0"/><w:titlePg/></w:sectPr>')
    second = ('<w:sectPr><w:headerReference w:type="default" r:id="rId22"/><w:pgSz w:w="11906" w:h="16838"/>'
              '<w:pgMar w:top="1701" w:right="1440" w:bottom="1440" w:left="1440" w:header="851" w:footer="992" '
              'w:gutter="0"/></w:sectPr>')
    body = (f'<w:p><w:pPr>{first}</w:pPr><w:r><w:t>Letter page</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>A4 page</w:t></w:r></w:p>')
    rels = (rel("rId20", HEADER, "header2.xml") + rel("rId21", FOOTER, "footer2.xml")
            + rel("rId22", HEADER, "header3.xml"))
    data = word_docx(body, header='<w:p><w:r><w:t>Head &amp; title</w:t></w:r></w:p>',
                     footer='<w:p><w:pPr><w:jc w:val="right"/></w:pPr><w:r><w:t>Foot</w:t></w:r></w:p>',
                     rels=rels, section=second)
    data = with_entries(data, {
        "word/header2.xml": word_part("w:hdr", "<w:p><w:r><w:t>First page only</w:t></w:r></w:p>"),
        "word/footer2.xml": word_part("w:ftr", "<w:p><w:r><w:t>Even footer</w:t></w:r></w:p>"),
        "word/header3.xml": word_part("w:hdr", "<w:p><w:r><w:t>Second section</w:t></w:r></w:p>")})
    _, result = imported(data)
    assert result.page == "215.9 279.4 25.4 25.4 25.4 25.4 12.7 12.7"
    assert result.html.startswith(
        '<header data-src="word/header1.xml#/"><p data-src="word/header1.xml#/0">'
        '<span data-run="word/header1.xml#/0/0">Head &amp; title</span></p></header>\n')
    assert result.html.endswith(
        '<footer data-src="word/footer1.xml#/"><p data-src="word/footer1.xml#/0" style="text-align: right">'
        '<span data-run="word/footer1.xml#/0/1">Foot</span></p></footer>')
    assert "First page only" not in result.html and "Second section" not in result.html
    assert result.report == ["4 paragraphs", "kept as received and not shown: 2 headers, 1 footer"]


def test_a4_from_the_body_section():
    """Catches: the page rounded so that A4 does not read as 210 by 297 mm, no page when the
    first section is the body's."""
    _, result = imported(word_docx("<w:p/>"))
    assert result.page == "210 297 30 25.4 25.4 25.4 15 17.5"


def test_nothing_outside_the_media_folder_is_written():
    """Catches: the media name taken from the zip or relationship name, the extension taken
    from the name instead of the bytes, the same picture written twice. A zip entry named
    ../x.png never reaches the importer: Package refuses it."""
    picture, photo = png(), png((3, 3), "JPEG")
    body = ('<w:p>' + inline_picture("rId10") + inline_picture("rId11") + inline_picture("rId12") + '</w:p>')
    rels = (rel("rId10", IMAGE, "../../x.png") + rel("rId11", IMAGE, "media/evil&quot;&lt;b.png")
            + rel("rId12", IMAGE, "media/photo.png"))
    data = with_entries(word_docx(body, media={'evil"<b.png': picture, "photo.png": photo}, rels=rels),
                        {"x.png": picture})
    _, result = imported(data)
    name, jpeg = hashed(picture, "png"), hashed(photo, "jpg")
    assert re.findall(r' src="([^"]*)"', result.html) == [f"media/{name}", f"media/{name}", f"media/{jpeg}"]
    assert result.media == {name: picture, jpeg: photo}
    hostile = with_entries(word_docx("<w:p/>"), {"../x.png": picture})
    with pytest.raises(ReceivedFileError, match="unsafe ZIP member path"):
        Package.open(hostile)


# More shapes Word writes, and odd ones.

def test_linked_missing_and_unknown_pictures_are_named_boxes(monkeypatch):
    """Catches: a linked picture fetched or read from the zip under its external name, a missing
    target raising, a TIFF or WMF given a src."""
    import socket
    import urllib.request

    def refused(*_, **__):
        raise AssertionError("the import reached the network")

    monkeypatch.setattr(socket, "create_connection", refused)
    monkeypatch.setattr(urllib.request, "urlopen", refused)
    tiff = png(kind="TIFF")
    wmf = bytes.fromhex("d7cdc69a") + bytes(40)
    body = ('<w:p>' + inline_picture("rId10", attribute="r:link") + inline_picture("rId11")
            + inline_picture("rId12") + inline_picture("rId13") + inline_picture("rId99") + inline_picture("rId14")
            + '</w:p>')
    rels = (rel("rId10", IMAGE, "https://example.com/a.png", external=True) + rel("rId11", IMAGE, "media/a.png")
            + rel("rId14", IMAGE, "media/a.png", external=True)
            + rel("rId12", IMAGE, "media/b.png") + rel("rId13", IMAGE, "media/gone.png"))
    _, result = imported(word_docx(body, media={"a.png": tiff, "b.png": wmf}, rels=rels))
    assert re.findall(r'data-locked="picture">([^<]*)<', result.html) == [
        "picture (linked)", "picture (TIFF)", "picture (WMF)", "picture (missing)", "picture (missing)",
        "picture (linked)"]
    assert result.media == {} and " src=" not in result.html


def test_marks_come_from_defaults_styles_and_the_run():
    """Catches: docDefaults ignored, the basedOn chain read leaf only, the default paragraph
    style left out, a toggle turned off by w:val read as on, w:color auto written, w:u none
    read as underline, vertAlign ignored, a basedOn cycle looping, a comment in w:rPr raising."""
    styles = (
        '<w:docDefaults><w:rPrDefault><w:rPr><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr></w:rPrDefault>'
        '<w:pPrDefault><w:pPr><w:spacing w:after="160"/></w:pPr></w:pPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
        '<w:rPr><w:color w:val="333333"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Base"><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="both"/></w:pPr>'
        '<w:rPr><w:i/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Quote"><w:basedOn w:val="Base"/>'
        '<w:pPr><w:ind w:left="720" w:hanging="360"/><w:spacing w:before="240"/></w:pPr><w:rPr><w:sz w:val="24"/>'
        '</w:rPr></w:style>'
        '<w:style w:type="character" w:styleId="Loop1"><w:basedOn w:val="Loop2"/><w:rPr><w:u w:val="single"/></w:rPr></w:style>'
        '<w:style w:type="character" w:styleId="Loop2"><w:basedOn w:val="Loop1"/><w:rPr><w:b/></w:rPr></w:style>')
    body = ('<w:p><w:r><w:rPr><!-- a comment --></w:rPr><w:t>normal</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:pStyle w:val="Quote"/><w:ind w:firstLine="180"/></w:pPr>'
            '<w:r><w:t>quote</w:t></w:r>'
            '<w:r><w:rPr><w:i w:val="0"/><w:color w:val="auto"/></w:rPr><w:t>upright</w:t></w:r>'
            '<w:r><w:rPr><w:rStyle w:val="Loop1"/><w:u w:val="none"/><w:vertAlign w:val="superscript"/></w:rPr>'
            '<w:t>loop</w:t></w:r>'
            '<w:r><w:rPr><w:b w:val="false"/><w:i w:val="off"/><w:sz w:val="7"/><w:color w:val="00ff00"/>'
            '<w:vertAlign w:val="subscript"/></w:rPr><w:t>small</w:t></w:r></w:p>')
    _, result = imported(word_docx(body, styles=styles))
    # docDefaults' 11pt is the document's size, in its look, which a run of that size leaves out.
    assert result.look == "serif 11 1.15 0 8 left"
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-run="/0/0/0" style="color: #333333">normal</span></p>',
        '<p data-src="/0/1" style="text-align: justify; margin-left: 36pt; text-indent: 9pt; margin-top: 12pt">'
        '<span data-run="/0/1/1" style="font-style: italic; color: #333333; font-size: 12pt">quote</span>'
        '<span data-run="/0/1/2" style="font-size: 12pt">upright</span>'
        '<span data-run="/0/1/3" style="font-weight: 700; font-style: italic; color: #333333; font-size: 12pt; '
        'vertical-align: super">loop</span>'
        '<span data-run="/0/1/4" style="color: #00FF00; font-size: 3.5pt; vertical-align: sub">small</span></p>']


def test_struck_highlighted_and_hidden_runs_show_as_word_draws_them():
    """Task 14b. Catches: w:strike or w:dstrike read as plain text; a strike turned off by w:val
    or by its twin left on; w:highlight or a w:shd fill not drawn as the run's ground; the
    highlight not winning over the shading, or w:highlight none not letting the shading through;
    a w:vanish or w:specVanish run (its own, or its character style's) shown as visible text
    instead of a locked hidden-text item showing nothing; a hidden run grouped with a visible one
    of the same look."""
    styles = ('<w:style w:type="character" w:styleId="Gone"><w:name w:val="Gone"/><w:rPr><w:vanish/></w:rPr>'
              '</w:style>'
              '<w:style w:type="character" w:styleId="Struck"><w:name w:val="Struck"/><w:rPr><w:dstrike/></w:rPr>'
              '</w:style>')
    body = ('<w:p><w:r><w:rPr><w:strike/></w:rPr><w:t>one</w:t></w:r>'
            '<w:r><w:rPr><w:rStyle w:val="Struck"/></w:rPr><w:t>two</w:t></w:r>'
            '<w:r><w:rPr><w:rStyle w:val="Struck"/><w:dstrike w:val="0"/></w:rPr><w:t>three</w:t></w:r>'
            '<w:r><w:rPr><w:highlight w:val="yellow"/></w:rPr><w:t>four</w:t></w:r>'
            '<w:r><w:rPr><w:shd w:val="clear" w:color="auto" w:fill="D9E2F3"/></w:rPr><w:t>five</w:t></w:r>'
            '<w:r><w:rPr><w:highlight w:val="green"/><w:shd w:val="clear" w:color="auto" w:fill="D9E2F3"/></w:rPr>'
            '<w:t>six</w:t></w:r>'
            '<w:r><w:rPr><w:highlight w:val="none"/><w:shd w:val="clear" w:color="auto" w:fill="D9E2F3"/></w:rPr>'
            '<w:t>seven</w:t></w:r>'
            '<w:r><w:rPr><w:shd w:val="clear" w:color="auto" w:fill="auto"/></w:rPr><w:t>eight</w:t></w:r>'
            '<w:r><w:rPr><w:strike/><w:u w:val="single"/></w:rPr><w:t>nine</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>shown</w:t></w:r><w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden</w:t></w:r>'
            '<w:r><w:rPr><w:vanish/></w:rPr><w:t>more</w:t></w:r>'
            '<w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t> back</w:t></w:r>'
            '<w:r><w:rPr><w:rStyle w:val="Gone"/></w:rPr><w:t>styled</w:t></w:r>'
            '<w:r><w:rPr><w:specVanish/></w:rPr><w:t>special</w:t></w:r><w:r><w:t> end</w:t></w:r></w:p>')
    _, result = imported(word_docx(body, styles=styles))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-run="/0/0/0" style="text-decoration: line-through">one</span>'
        '<span data-run="/0/0/1" style="text-decoration: line-through">two</span>'
        '<span data-run="/0/0/2">three</span>'
        '<span data-run="/0/0/3" style="background-color: #FFFF00">four</span>'
        '<span data-run="/0/0/4" style="background-color: #D9E2F3">five</span>'
        '<span data-run="/0/0/5" style="background-color: #00FF00">six</span>'
        '<span data-run="/0/0/6" style="background-color: #D9E2F3">seven</span>'
        '<span data-run="/0/0/7">eight</span>'
        '<span data-run="/0/0/8" style="text-decoration: underline line-through">nine</span></p>',
        '<p data-src="/0/1"><span data-run="/0/1/0">shown</span>'
        '<span data-src="/0/1/1" data-locked="hidden text"></span>'
        '<span data-src="/0/1/2" data-locked="hidden text"></span>'
        '<span data-run="/0/1/3"> back</span>'
        '<span data-src="/0/1/4" data-locked="hidden text"></span>'
        '<span data-src="/0/1/5" data-locked="hidden text"></span>'
        '<span data-run="/0/1/6"> end</span></p>']
    assert "4 hidden texts" in result.report[0]


def test_hidden_text_inside_locked_items_and_hidden_marks_show_as_word_draws_them():
    """Task 14b fix round. Catches: a hidden run inside a hyperlink or a tracked insertion shown
    inside the locked item; a paragraph whose mark Word hides shown as a paragraph of its own and
    editable, though Word draws it joined to the next (both are locked as one joined pair, and a
    hidden mark in a cell joins nothing after the table)."""
    body = ('<w:p><w:hyperlink w:anchor="x"><w:r><w:t>link</w:t></w:r><w:r><w:rPr><w:vanish/></w:rPr>'
            '<w:t>HID</w:t></w:r></w:hyperlink><w:ins w:id="1" w:author="A"><w:r><w:t>ins</w:t></w:r>'
            '<w:r><w:rPr><w:vanish/></w:rPr><w:t>HID</w:t></w:r></w:ins></w:p>'
            '<w:p><w:pPr><w:rPr><w:vanish/></w:rPr></w:pPr><w:r><w:t>first half</w:t></w:r></w:p>'
            '<w:p><w:r><w:t> second half</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>free</w:t></w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0" data-locked="link">link</span>'
        '<span data-src="/0/0/1" data-locked="tracked insertion">ins</span></p>',
        '<p data-src="/0/1" data-locked="joined paragraph">first half</p>',
        '<p data-src="/0/2" data-locked="joined paragraph"> second half</p>',
        '<p data-src="/0/3"><span data-run="/0/3/0">free</span></p>']


def test_a_hidden_mark_with_no_paragraph_after_it_locks_nothing():
    """Task 14b fix round 2. Catches: a paragraph whose mark Word hides locked as a joined
    paragraph though nothing follows it to join (before a table, a cell's only paragraph, the
    last of the body), which would keep an ordinary paragraph from being edited."""
    hidden = '<w:p><w:pPr><w:rPr><w:vanish/></w:rPr></w:pPr><w:r><w:t>{}</w:t></w:r></w:p>'
    cell = ('<w:tbl><w:tblGrid><w:gridCol w:w="4000"/></w:tblGrid><w:tr><w:tc>' + hidden.format("cell")
            + '</w:tc></w:tr></w:tbl>')
    _, result = imported(word_docx(hidden.format("before") + cell + hidden.format("last")))
    assert "data-locked" not in result.html
    assert result.html.count("<span data-run=") == 3


def test_toggles_set_in_two_style_levels_turn_off_and_patterns_blend():
    """Task 14b fix round. Catches: strike, bold or italic set in both the paragraph style and the
    character style read as on, where Word toggles it off (ECMA-376 17.7.3), or set twice in one
    style chain read as off; a pctN w:shd drawn as its fill alone instead of its colour blended
    over the fill at N percent (auto colour black, auto fill white)."""
    styles = ('<w:style w:type="paragraph" w:styleId="Base"><w:rPr><w:strike/><w:b/></w:rPr></w:style>'
              '<w:style w:type="paragraph" w:styleId="Struck"><w:basedOn w:val="Base"/><w:rPr><w:strike/></w:rPr>'
              '</w:style>'
              '<w:style w:type="character" w:styleId="Also"><w:rPr><w:strike/><w:b/><w:i/></w:rPr></w:style>')
    body = ('<w:p><w:pPr><w:pStyle w:val="Struck"/></w:pPr><w:r><w:t>style</w:t></w:r>'
            '<w:r><w:rPr><w:rStyle w:val="Also"/></w:rPr><w:t>both</w:t></w:r>'
            '<w:r><w:rPr><w:rStyle w:val="Also"/><w:strike/></w:rPr><w:t>direct</w:t></w:r></w:p>'
            '<w:p><w:r><w:rPr><w:shd w:val="pct25" w:color="FF0000" w:fill="FFFFFF"/></w:rPr><w:t>pink</w:t></w:r>'
            '<w:r><w:rPr><w:shd w:val="pct50" w:color="auto" w:fill="auto"/></w:rPr><w:t>grey</w:t></w:r>'
            '<w:r><w:rPr><w:shd w:val="horzStripe" w:color="FF0000" w:fill="00FF00"/></w:rPr><w:t>striped</w:t>'
            '</w:r></w:p>')
    _, result = imported(word_docx(body, styles=styles))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-run="/0/0/1" style="font-weight: 700; text-decoration: line-through">style'
        '</span><span data-run="/0/0/2" style="font-style: italic">both</span>'
        '<span data-run="/0/0/3" style="font-style: italic; text-decoration: line-through">direct</span></p>',
        '<p data-src="/0/1"><span data-run="/0/1/0" style="background-color: #FFBFBF">pink</span>'
        '<span data-run="/0/1/1" style="background-color: #808080">grey</span>'
        '<span data-run="/0/1/2" style="background-color: #00FF00">striped</span></p>']


def test_values_out_of_range_still_read_back():
    """Catches: a huge w:sz, a gridSpan past four digits, a colour that is not hex or twips that
    are not numbers written as they are, so that read_content refuses the import's own HTML."""
    body = ('<w:p><w:pPr><w:ind w:left="1in" w:hanging="x"/><w:spacing w:before="99999999"/></w:pPr>'
            '<w:r><w:rPr><w:sz w:val="99999"/><w:color w:val="red"/></w:rPr><w:t>big</w:t></w:r>'
            '<w:r><w:rPr><w:sz w:val="14pt"/><w:color w:val="12345"/></w:rPr><w:t>odd</w:t></w:r></w:p>'
            + table([cell("wide", '<w:gridSpan w:val="123456"/>'), cell("x", '<w:gridSpan w:val="-2"/>')], 2))
    _, result = imported(word_docx(body, section='<w:sectPr><w:pgSz w:w="abc" w:h="-15840"/></w:sectPr>'))
    assert 'style="font-size: 1638pt"' in result.html
    assert 'colspan="9999"' in result.html
    assert result.page == "215.9 279.4 25.4 25.4 25.4 25.4 12.7 12.7"


def test_containers_and_markers_between_blocks():
    """Catches: a block content control's or custom XML's paragraphs left out or given the
    container's address, an XML comment between paragraphs counted in an address, a body-level
    bookmark shown as a block, a paragraph-level section shown."""
    body = ('<w:bookmarkStart w:id="5" w:name="top"/>'
            '<w:p><w:r><w:t>one</w:t></w:r></w:p><!-- a comment Word does not write -->'
            '<w:sdt><w:sdtPr><w:alias w:val="block"/></w:sdtPr><w:sdtEndPr/><w:sdtContent>'
            '<w:p><w:r><w:t>in control</w:t></w:r></w:p>'
            '<w:customXml w:element="item"><w:p><w:r><w:t>in custom</w:t></w:r></w:p></w:customXml>'
            f'{table([cell("cell")], 1)}</w:sdtContent></w:sdt>'
            '<w:bookmarkEnd w:id="5"/>'
            '<w:p><w:pPr><w:sectPr><w:pgSz w:w="12240" w:h="15840"/></w:sectPr></w:pPr></w:p>'
            '<w:altChunk r:id="rId30"/>')
    _, result = imported(word_docx(body))
    srcs = re.findall(r'<(?:p|table) data-src="([^"]*)"', result.html)
    assert srcs == ["/0/1", "/0/2/2/0", "/0/2/2/1/0", "/0/2/2/2", "/0/2/2/2/2/0/1", "/0/4"]
    assert result.report == ["5 paragraphs, 1 table of 1 cell",
                             "kept as received and not shown: 2 bookmarks, 1 altChunk"]


def test_a_field_across_paragraphs_is_locked_in_each():
    """Catches: a field whose end lies in a later paragraph left open (the rest of the story
    locked) or closed at the paragraph's end (its other paragraphs shown as editable runs),
    nested fields closing the outer one."""
    begin = '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
    separate = '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
    end = '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    body = (f'<w:p><w:r><w:t xml:space="preserve">Before </w:t></w:r>{begin}'
            '<w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" </w:instrText></w:r>'
            f'{separate}<w:hyperlink w:anchor="_Toc1"><w:r><w:t>Intro</w:t></w:r></w:hyperlink></w:p>'
            f'<w:p><w:r><w:t xml:space="preserve">Body </w:t></w:r>{begin}'
            f'<w:r><w:instrText>PAGEREF _Toc1</w:instrText></w:r>{separate}<w:r><w:t>2</w:t></w:r>{end}</w:p>'
            f'<w:p>{end}<w:r><w:t xml:space="preserve"> after</w:t></w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-run="/0/0/0">Before </span>'
        '<span data-src="/0/0/1-4" data-locked="field">Intro</span></p>',
        '<p data-src="/0/1"><span data-src="/0/1/0-5" data-locked="field">Body 2</span></p>',
        '<p data-src="/0/2"><span data-src="/0/2/0" data-locked="field"></span>'
        '<span data-run="/0/2/1"> after</span></p>']


def test_odd_runs_and_paragraph_children_are_locked():
    """Catches: a run holding a symbol, a column break, a soft hyphen or a stray field end shown
    as editable text, a smart tag's runs shown as spans, a run with a custom footnote mark
    numbered. (The tagged content control here is a fill-in field since Task 6.)"""
    body = ('<w:p><w:r><w:sym w:font="Wingdings" w:char="F0FC"/></w:r><w:r><w:br w:type="column"/></w:r>'
            '<w:r><w:t>co</w:t><w:softHyphen/><w:t>op</w:t></w:r>'
            '<w:smartTag w:uri="urn:x" w:element="place"><w:r><w:t>Seoul</w:t></w:r></w:smartTag>'
            '<w:sdt><w:sdtPr><w:tag w:val="t"/></w:sdtPr><w:sdtContent><w:r><w:t>control</w:t></w:r></w:sdtContent></w:sdt>'
            '<w:fldSimple w:instr=" DATE "><w:r><w:t>2026-12-19</w:t></w:r></w:fldSimple>'
            '<w:r><w:footnoteReference w:customMarkFollows="1" w:id="3"/><w:t>*</w:t></w:r>'
            '<w:r><w:endnoteReference w:id="4"/></w:r><w:r><w:object><v:shape/></w:object></w:r>'
            '<w:r><w:pict><v:rect/></w:pict></w:r><w:permStart w:id="1" w:edGrp="everyone"/><w:permEnd w:id="1"/>'
            '<w:dir w:val="rtl"><w:r><w:t>abc</w:t></w:r></w:dir><m:oMathPara><m:oMath/></m:oMathPara></w:p>')
    _, result = imported(word_docx(body))
    kinds = re.findall(r'data-locked="([^"]*)">([^<]*)<', result.html)
    assert '<span data-src="/0/0/4" data-field="text" data-name="t">control</span>' in result.html
    assert kinds == [("mark", ""), ("mark", ""), ("mark", "co\u00adop"), ("mark", "Seoul"),
                     ("field", "2026-12-19"), ("footnote", "*"), ("endnote", "1"), ("OLE object", ""),
                     ("drawing", ""), ("mark", ""), ("mark", ""), ("mark", "abc"), ("equation", "")]
    assert "data-run" not in result.html


def test_locked_items_show_what_a_run_shows():
    """Important 3. Catches: a locked run or field result showing only its w:t text (a no-break
    hyphen, tab, line break or a symbol's own character dropped), a page break shown as a line,
    a run of text and a picture losing either, a picture inside a link or an insertion not shown
    or not counted, a text box's text shown twice (mc:Choice and mc:Fallback) or not at all."""
    picture = png()
    phone = ('<w:r><w:rPr><w:noProof/></w:rPr><w:t>010</w:t><w:noBreakHyphen/><w:t>1234</w:t><w:tab/>'
             '<w:t>a</w:t><w:br/><w:t>b</w:t><w:cr/><w:sym w:font="Segoe UI Symbol" w:char="2605"/>'
             '<w:br w:type="page"/></w:r>')
    field = ('<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>REF x</w:instrText></w:r>'
             '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>e</w:t><w:noBreakHyphen/><w:t>mail</w:t>'
             '<w:tab/><w:t>x</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>')
    figure = '<w:r><w:t xml:space="preserve">Figure: </w:t>' + inline_picture("rId10")[5:-6] + '<w:t>.</w:t></w:r>'
    link = '<w:hyperlink r:id="rId11">' + inline_picture("rId10") + '</w:hyperlink>'
    inserted = ('<w:ins w:id="1" w:author="A">' + inline_picture("rId10") + TEXT_BOX
                + '<w:r><w:t>new</w:t></w:r></w:ins>')
    body = f"<w:p>{phone}{field}{figure}{link}{inserted}{TEXT_BOX}</w:p>"
    rels = rel("rId10", IMAGE, "media/a.png") + rel("rId11", HYPERLINK, "https://example.com/", external=True)
    _, result = imported(word_docx(body, media={"a.png": picture}, rels=rels))
    img = f'<img src="media/{hashed(picture, "png")}" style="width: 72pt; height: 36pt">'
    assert paragraphs(result) == [
        '<p data-src="/0/0">'
        '<span data-src="/0/0/0" data-locked="mark">010\u20111234<span data-tab></span>a<br>b<br>\u2605</span>'
        '<span data-src="/0/0/1-5" data-locked="field">e\u2011mail<span data-tab></span>x</span>'
        f'<span data-src="/0/0/6" data-locked="picture">Figure: {img}.</span>'
        f'<span data-src="/0/0/7" data-locked="link">{img}</span>'
        f'<span data-src="/0/0/8" data-locked="tracked insertion">{img}<br>In the boxnew</span>'
        '<span data-src="/0/0/9" data-locked="text box">In the box</span></p>']
    assert result.report[0] == ("1 paragraph, 3 pictures; locked: 1 mark, 1 field, 1 picture, 1 link, "
                                "1 tracked insertion, 1 text box")


def test_a_strict_open_xml_file_is_refused_with_a_message():
    """Catches: a document in another namespace imported as empty."""
    strict = entries(word_docx("<w:p/>"))
    document = strict[MAIN][1].replace(b"http://schemas.openxmlformats.org/wordprocessingml/2006/main",
                                       b"http://purl.oclc.org/ooxml/wordprocessingml/main")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, (info, payload) in strict.items():
            archive.writestr(info, document if name == MAIN else payload)
    with pytest.raises(ReceivedFileError, match="w:body"):
        import_docx(Package.open(buffer.getvalue()), "x")


def test_a_field_ending_inside_a_tracked_change_or_link_closes():
    """Catches: fldChar counted only in direct runs, so a field whose end (or begin) lies in a
    w:ins or w:hyperlink locks the rest of the story."""
    body = ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>PAGE</w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>3</w:t></w:r>'
            '<w:ins w:id="1" w:author="A"><w:r><w:fldChar w:fldCharType="end"/></w:r></w:ins>'
            '<w:r><w:t>after</w:t></w:r></w:p>'
            '<w:p><w:hyperlink w:anchor="x"><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            '<w:r><w:instrText>REF x</w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            '<w:r><w:t>ref</w:t></w:r></w:hyperlink><w:r><w:fldChar w:fldCharType="end"/></w:r>'
            '<w:r><w:t xml:space="preserve"> tail</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>next</w:t></w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0-4" data-locked="field">3</span>'
        '<span data-run="/0/0/5">after</span></p>',
        '<p data-src="/0/1"><span data-src="/0/1/0-1" data-locked="field">ref</span>'
        '<span data-run="/0/1/2"> tail</span></p>',
        '<p data-src="/0/2"><span data-run="/0/2/0">next</span></p>']


@pytest.mark.parametrize("target, extra", [
    ('Target="https://example.com/h.xml" TargetMode="External"', {}),
    ('Target="header9.xml"', {}),
    ('Target="document.xml"', {}),
    ('Target="styles.xml"', {}),
    ('Target="head%23er.xml"', {"word/head#er.xml": word_part("w:hdr", "<w:p/>")}),
    ('Target="head#er.xml"', {"word/head#er.xml": word_part("w:hdr", "<w:p/>")}),
], ids=["external", "missing", "main part", "not a header", "escaped hash", "hash"])
def test_a_default_header_that_cannot_be_shown_is_left_out(target, extra):
    """Catches: an external, missing or main part followed as the header, a part of another kind
    imported as one, a part name holding "#" written into addresses parse_address cannot read."""
    section = ('<w:sectPr><w:headerReference w:type="default" r:id="rId40"/>'
               '<w:pgSz w:w="11906" w:h="16838"/></w:sectPr>')
    rels = f'<Relationship Id="rId40" Type="{HEADER}" {target}/>'
    _, result = imported(with_entries(word_docx("<w:p/>", rels=rels, section=section), extra))
    assert "<header" not in result.html
    assert result.html == '<p data-src="/0/0"></p>'


def test_each_shown_format_keeps_its_bytes(monkeypatch):
    """Catches: GIF, BMP or WebP not shown, a phone's multi-picture JPEG (Pillow's MPO) shown as
    an unknown format, a picture read and hashed again for each reference to it."""
    base = Image.new("RGB", (4, 4), (10, 20, 30))
    pictures = {}
    for kind in ("GIF", "BMP", "WEBP"):
        buffer = io.BytesIO()
        base.save(buffer, kind)
        pictures[kind] = buffer.getvalue()
    buffer = io.BytesIO()
    base.save(buffer, "MPO", save_all=True, append_images=[Image.new("RGB", (4, 4))])
    pictures["MPO"] = buffer.getvalue()
    names = {"GIF": "a.gif", "BMP": "b.bmp", "WEBP": "c.webp", "MPO": "d.jpg"}
    body = "<w:p>" + "".join(inline_picture(f"rId{10 + i}") for i in range(5)) + "</w:p>"
    rels = "".join(rel(f"rId{10 + i}", IMAGE, f"media/{names[kind]}") for i, kind in enumerate(names))
    rels += rel("rId14", IMAGE, "media/a.gif")
    reads = Counter()
    read = Package.read
    monkeypatch.setattr(Package, "read", lambda self, name, **kw: reads.update([name]) or read(self, name, **kw))
    _, result = imported(word_docx(body, media={names[kind]: data for kind, data in pictures.items()}, rels=rels))
    assert {name: count for name, count in reads.items() if "media" in name} == {
        f"word/media/{name}": 1 for name in names.values()}
    expected = [hashed(pictures[kind], extension) for kind, extension in
                (("GIF", "gif"), ("BMP", "bmp"), ("WEBP", "webp"), ("MPO", "jpg"), ("GIF", "gif"))]
    assert re.findall(r' src="media/([^"]*)"', result.html) == expected
    assert result.media == {name: pictures[kind] for name, kind in zip(expected, ("GIF", "BMP", "WEBP", "MPO"))}
    assert result.report[0] == "1 paragraph, 5 pictures"


def test_unknown_block_names_in_the_report_are_few_and_escaped():
    """Catches: every distinct unknown element named in the report, a received name written
    there unescaped (XML names may hold U+200C, a format character)."""
    odd = '<x:a\u200cb xmlns:x="urn:x"/>' + "".join(f"<w:odd{i}/>" for i in range(10))
    _, result = imported(word_docx("<w:p/>" + odd))
    assert result.report[1] == ("kept as received and not shown: 1 a\\u200cb, "
                                + ", ".join(f"1 odd{i}" for i in range(7)) + ", 3 other elements")


def replaced(data: bytes, name: str, change) -> bytes:
    """*data* with the entry *name* holding change(its bytes)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for entry, (info, payload) in entries(data).items():
            archive.writestr(info, change(payload) if entry == name else payload)
    return buffer.getvalue()


def timed(function, *args):
    started = time.perf_counter()
    result = function(*args)
    return result, time.perf_counter() - started


def test_many_pictures_read_the_relationships_once():
    """Critical. Catches: the relationships rebuilt for each picture (3,000 pictures over 3,000
    relationships took about 19 s that way; this machine is shared, so the bound is loose)."""
    count = 3000
    body = "<w:p>" + inline_picture("rId10") * count + "</w:p>"
    rels = "".join(rel(f"rId{10 + i}", IMAGE, "media/a.png") for i in range(count))
    package = Package.open(word_docx(body, media={"a.png": png()}, rels=rels))
    result, seconds = timed(import_docx, package, "t")
    assert result.report[0] == f"1 paragraph, {count} pictures"
    assert seconds < 4, seconds


def test_long_style_chains_are_resolved_once():
    """Important 2. Catches: the basedOn chain walked for each paragraph or each new run look
    (64-deep chains over 20,000 paragraphs, each run a colour of its own)."""
    styles = "".join(
        f'<w:style w:type="paragraph" w:styleId="P{i}">' + (f'<w:basedOn w:val="P{i - 1}"/>' if i else "")
        + f'<w:pPr><w:ind w:left="{i}"/></w:pPr><w:rPr><w:sz w:val="{20 + i}"/></w:rPr></w:style>'
        f'<w:style w:type="character" w:styleId="C{i}">' + (f'<w:basedOn w:val="C{i - 1}"/>' if i else "")
        + '<w:rPr><w:i/></w:rPr></w:style>' for i in range(64))
    count = 20000
    body = "".join(f'<w:p><w:pPr><w:pStyle w:val="P63"/></w:pPr><w:r><w:rPr><w:rStyle w:val="C63"/>'
                   f'<w:color w:val="{i:06X}"/></w:rPr><w:t>x</w:t></w:r></w:p>' for i in range(count))
    package = Package.open(word_docx(body, styles=styles))
    result, seconds = timed(import_docx, package, "t")
    assert result.report[0] == f"{count} paragraphs"
    assert 'style="margin-left: 3.15pt"' in result.html and "font-style: italic; color: #004E1F; font-size: 41.5pt" in result.html
    assert seconds < 6, seconds


def nested(paragraphs: int, depth: int = 250) -> bytes:
    return word_docx('<w:customXml w:element="x">' * depth + "<w:p/>" * paragraphs + "</w:customXml>" * depth)


def test_html_past_its_limit_is_refused_as_it_is_written(monkeypatch):
    """Important 5. Catches: a bound checked only after all of the HTML is built: under a small
    limit the import stops at the paragraph that passes it and names its address."""
    from html_mcp_web.received import docx_import, importing

    monkeypatch.setattr(importing, "MAX_HTML_BYTES", 100_000)
    calls = []
    original = docx_import._Importer.paragraph
    monkeypatch.setattr(docx_import._Importer, "paragraph", lambda self, *args: calls.append(1) or original(self, *args))
    with pytest.raises(ReceivedFileError, match=r"passes 0 MiB at /0/0/0/0/.*nested too deep"):
        import_docx(Package.open(nested(10_000)), "t")
    assert len(calls) < 300


def test_a_small_file_of_deep_blocks_is_refused_in_reasonable_time():
    """Important 5. Catches: no bound on the HTML. Addresses repeat their whole path, so 140,000
    empty paragraphs 250 levels deep (under 20 KB zipped) write over 64 MiB; the import refuses
    them. The time bound is loose for a shared machine."""
    data = nested(140_000)
    assert len(data) < 20_000
    started = time.perf_counter()
    with pytest.raises(ReceivedFileError, match="passes 64 MiB"):
        import_docx(Package.open(data), "t")
    assert time.perf_counter() - started < 30


PROBE = """
import resource, sys, time
sys.path.insert(0, {root!r})
from tests.received import word_docx
from html_mcp_web.received.package import Package, ReceivedFileError
from html_mcp_web.received.docx_import import import_docx
depth, markers = 250, 400_000
data = word_docx('<w:customXml w:element="x">' * depth + "<w:p>" + '<w:proofErr w:type="gramStart"/>' * markers
                 + "</w:p>" + "</w:customXml>" * depth)
package = Package.open(data)
started = time.perf_counter()
try:
    import_docx(package, "t")
    outcome = "imported"
except ReceivedFileError as error:
    outcome = str(error)
print(len(data), round(time.perf_counter() - started, 1), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
print(outcome)
"""


def test_one_deep_paragraph_is_refused_before_its_html_is_built():
    """Important 5. Catches: the HTML counted per finished paragraph, so one paragraph of 400,000
    markers 250 levels deep (34 KB zipped) builds about 850 MiB before the 64 MiB refusal. Run in
    a fresh process so its peak RSS is its own."""
    import subprocess
    import sys
    from pathlib import Path

    root = str(Path(__file__).resolve().parent.parent)
    done = subprocess.run([sys.executable, "-c", PROBE.format(root=root)], capture_output=True, text=True,
                          timeout=300, cwd=root)
    assert done.returncode == 0, done.stderr[-2000:]
    sizes, outcome = done.stdout.strip().splitlines()
    zipped, seconds, peak_mib = sizes.split()
    assert int(zipped) < 50_000
    assert "passes 64 MiB" in outcome
    assert int(peak_mib) < 450, f"peak {peak_mib} MiB in {seconds} s"


EXPANDING = """
import resource, sys, time
sys.path.insert(0, {root!r})
from tests.received import word_docx
from html_mcp_web.received.package import Package, ReceivedFileError
from html_mcp_web.received.docx_import import import_docx
text = {text!r} * 9_000_000
body = {body!r}.replace("TEXTS", "".join("<w:{tag} xml:space=\\"preserve\\">" + text + "</w:{tag}>" for _ in range(6)))
data = word_docx(body)
del text, body
package = Package.open(data)
started = time.perf_counter()
try:
    import_docx(package, "t")
    outcome = "imported"
except ReceivedFileError as error:
    outcome = str(error)
print(len(data), round(time.perf_counter() - started, 1), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
print(outcome)
"""


@pytest.mark.parametrize("text, body, tag", [
    ("\t", "<w:p><w:r>TEXTS</w:r></w:p>", "t"),
    (">", "<w:p><w:r>TEXTS</w:r></w:p>", "t"),
    ("\t", '<w:p><w:del w:id="1" w:author="A"><w:r>TEXTS</w:r></w:del></w:p>', "delText"),
], ids=["tabs in a run", "literal > in a run", "tabs in a deletion"])
def test_text_that_expands_is_refused_before_its_html_is_built(text, body, tag):
    """Important 5. Catches: a run's or locked item's HTML built whole before it is counted. A
    literal tab is written as a 22-byte tab span and a literal > as &gt;, so six w:t of 9 M
    tabs (54 KB zipped) built about 2.5 GiB before the 64 MiB refusal. Fresh process: its peak
    RSS is its own."""
    import subprocess
    import sys
    from pathlib import Path

    root = str(Path(__file__).resolve().parent.parent)
    probe = EXPANDING.format(root=root, text=text, body=body, tag=tag)
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=300, cwd=root)
    assert done.returncode == 0, done.stderr[-2000:]
    sizes, outcome = done.stdout.strip().splitlines()
    zipped, seconds, peak_mib = sizes.split()
    assert int(zipped) < 300_000
    assert "passes 64 MiB" in outcome
    assert int(peak_mib) < 450, f"peak {peak_mib} MiB in {seconds} s"


def test_the_size_check_counts_what_the_writer_writes():
    """Catches: the pre-check's cost of a text differing from the bytes text_html writes, so a
    text passes the check and still expands past the limit (or a fitting one is refused)."""
    from html_mcp_web.received.importing import html_bytes as _html_bytes
    from html_mcp_web.received.markup import text_html

    rng = random.Random(5)
    alphabet = ["\t", "\n", "\r", "<", ">", "&", '"', "'", "a", " ", "\u00a0", "가", "\U0001F600", "\x01", "\x7f"]
    for _ in range(300):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        assert _html_bytes(text) == len(text_html(text).encode("utf-8")), repr(text)


def test_locked_text_reads_tabs_and_breaks_as_spaces():
    """Minor. Catches: a tab span or <br> inside a locked item dropped from its text, so a
    message about an edited deletion reads "gonexy"."""
    body = ('<w:p><w:del w:id="1" w:author="A"><w:r><w:delText>gone</w:delText><w:tab/><w:delText>x</w:delText>'
            '<w:br/><w:delText>y</w:delText></w:r></w:del></w:p>')
    _, result = imported(word_docx(body))
    document = page_html(result)
    assert read_content(document).body.blocks[0].text == "gone x y"
    edited = document.replace(">gone<", ">went<")
    diff = compare(edited, document)
    assert any('"gone x y"' in error or '"went x y"' in error for error in diff.locked_errors), diff.locked_errors


def test_text_before_a_field_in_the_same_link_is_shown():
    """Minor. Catches: a field's item showing only text after its separate, so "see page " in
    the hyperlink that holds the field's begin is lost from the page."""
    body = ('<w:p><w:hyperlink w:anchor="x"><w:r><w:t xml:space="preserve">see page </w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>PAGEREF x</w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>3</w:t></w:r></w:hyperlink>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t xml:space="preserve"> on</w:t></w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0-1" data-locked="field">see page 3</span>'
        '<span data-run="/0/0/2"> on</span></p>']


def test_an_unclosed_field_is_shown_as_its_runs():
    """Important 4. Catches: a field begin with no end locking (and blanking) the rest of its
    story, an outer begin left open by a nested field taken as closed, the rerun counting notes,
    pictures or paragraphs twice, the report not naming it."""
    begin = '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
    body = (f'<w:p><w:r><w:t xml:space="preserve">Before </w:t></w:r>{begin}'
            '<w:r><w:instrText>PAGE</w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            '<w:r><w:t>x</w:t></w:r></w:p>'
            f'<w:p>{begin}<w:r><w:instrText>REF y</w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            '<w:r><w:t>y</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
            '<w:r><w:footnoteReference w:id="1"/></w:r><w:r><w:t>second</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>third</w:t></w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-run="/0/0/0">Before </span><span data-src="/0/0/1" data-locked="mark"></span>'
        '<span data-src="/0/0/2" data-locked="mark"></span><span data-src="/0/0/3" data-locked="mark"></span>'
        '<span data-run="/0/0/4">x</span></p>',
        '<p data-src="/0/1"><span data-src="/0/1/0-4" data-locked="field">y</span>'
        '<span data-src="/0/1/5" data-locked="footnote">1</span><span data-run="/0/1/6">second</span></p>',
        '<p data-src="/0/2"><span data-run="/0/2/0">third</span></p>']
    assert result.report == ["3 paragraphs; locked: 3 marks, 1 field, 1 footnote",
                             "1 unclosed field (a field begin with no end), shown as its runs"]


def test_a_note_inside_a_field_counts_once():
    """Catches: the note numbers a field's range counts undone after it, so the next note shows
    the same number."""
    body = ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>REF n</w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:footnoteReference w:id="1"/></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0-4" data-locked="field">1</span>'
        '<span data-src="/0/0/5" data-locked="footnote">2</span></p>']


def test_a_second_body_is_refused():
    """Catches: a document with two w:body imported from the first, the second dropped unseen."""
    data = replaced(word_docx("<w:p/>"), MAIN, lambda xml: xml.replace(b"</w:body>", b"</w:body><w:body><w:p/></w:body>"))
    with pytest.raises(ReceivedFileError, match="second w:body"):
        import_docx(Package.open(data), "t")


def test_a_section_in_a_cell_or_text_box_is_not_the_first():
    """Catches: the first section searched through every descendant, so a w:sectPr in a cell's
    or a text box's paragraph sets the page."""
    box = TEXT_BOX.replace("<w:p><w:r><w:t>In the box", f"<w:p><w:pPr>{LETTER}</w:pPr><w:r><w:t>In the box", 1)
    cell_with_section = f'<w:tc><w:p><w:pPr>{LETTER}</w:pPr><w:r><w:t>x</w:t></w:r></w:p></w:tc>'
    body = f"<w:p>{box}</w:p>" + table([cell_with_section], 1) + "<w:p/>"
    _, result = imported(word_docx(body))
    assert result.page == "210 297 30 25.4 25.4 25.4 15 17.5"


def test_markers_between_rows_and_cells_are_counted():
    """Catches: a bookmark or unknown element between rows or cells dropped from the report."""
    rows = [cell("a") + '<w:bookmarkEnd w:id="1"/>' + cell("b"), cell("c") + cell("d")]
    body = table(rows, 2).replace("<w:tr>", '<w:bookmarkStart w:id="1" w:name="r"/><w:tr>', 1)
    _, result = imported(word_docx(body + "<w:p/>"))
    assert result.report == ["5 paragraphs, 1 table of 4 cells", "kept as received and not shown: 2 bookmarks"]


# Seeded documents: every one must pass `imported`'s checks.

RPRS = ["", "<w:rPr><w:b/></w:rPr>", '<w:rPr><w:color w:val="C00000"/><w:sz w:val="28"/></w:rPr>',
        '<w:rPr><w:i/><w:lang w:val="ko-KR"/></w:rPr>', "<w:rPr/>",
        '<w:rPr><w:caps/><w:strike/><w:highlight w:val="yellow"/></w:rPr>', "<w:rPr><w:vanish/></w:rPr>"]
TEXTS = ["plain", 'a&lt;b &amp; "c"', " lead", "trail ", "가나다", " nbsp", "x&#13;y", ""]
MARKERS = ['<w:bookmarkStart w:id="9" w:name="b"/>', '<w:bookmarkEnd w:id="9"/>', '<w:proofErr w:type="gramStart"/>',
           '<w:commentRangeStart w:id="2"/>', '<w:r><w:commentReference w:id="2"/></w:r>',
           '<w:r><w:footnoteReference w:id="1"/></w:r>', '<w:r><w:br w:type="page"/></w:r>',
           '<w:ins w:id="7" w:author="A"><w:r><w:t>ins</w:t></w:r></w:ins>',
           '<w:hyperlink w:anchor="x"><w:r><w:t>link</w:t></w:r></w:hyperlink>']
#: Fields as Word writes them, some of which fall back to a locked item.
FIELDS = ['<w:sdt><w:sdtPr><w:alias w:val="n"/><w:text/></w:sdtPr><w:sdtContent><w:r><w:t>v</w:t></w:r>'
          '<w:proofErr w:type="spellStart"/><w:r><w:rPr><w:b/></w:rPr><w:t>w</w:t></w:r></w:sdtContent></w:sdt>',
          '<w:sdt><w:sdtPr><w14:checkbox><w14:checked w14:val="1"/></w14:checkbox></w:sdtPr>'
          '<w:sdtContent><w:r><w:t>\u2612</w:t></w:r></w:sdtContent></w:sdt>',
          '<w:sdt><w:sdtPr><w:docPartObj><w:docPartGallery w:val="x"/></w:docPartObj></w:sdtPr>'
          '<w:sdtContent><w:r><w:t>part</w:t></w:r></w:sdtContent></w:sdt>',
          '<w:sdt><w:sdtPr/><w:sdtContent><w:sdt><w:sdtPr><w:text/></w:sdtPr><w:sdtContent><w:r><w:t>in</w:t>'
          '</w:r></w:sdtContent></w:sdt></w:sdtContent></w:sdt>',
          '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="T"/><w:textInput/></w:ffData></w:fldChar>'
          '</w:r><w:r><w:instrText> FORMTEXT </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
          '<w:r><w:t>typed</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>',
          '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:checkBox><w:sizeAuto/><w:default w:val="1"/>'
          '</w:checkBox></w:ffData></w:fldChar></w:r><w:r><w:instrText> FORMCHECKBOX </w:instrText></w:r>'
          '<w:r><w:fldChar w:fldCharType="end"/></w:r>',
          '<w:hyperlink w:anchor="x"><w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:textInput/></w:ffData>'
          '</w:fldChar></w:r><w:r><w:instrText> FORMTEXT </w:instrText></w:r><w:r><w:fldChar '
          'w:fldCharType="separate"/></w:r><w:r><w:t>in link</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
          '</w:hyperlink>']


def random_run(rng: random.Random) -> str:
    rid = f' w:rsidR="00{rng.randrange(16 ** 6):06X}"' if rng.random() < 0.5 else ""
    inner = "".join(rng.choice([f'<w:t xml:space="preserve">{rng.choice(TEXTS)}</w:t>',
                                "<w:tab/>", "<w:br/>", "<w:lastRenderedPageBreak/>"]) for _ in range(rng.randint(0, 3)))
    return f"<w:r{rid}>{rng.choice(RPRS)}{inner}</w:r>"


def random_paragraph(rng: random.Random) -> str:
    items = []
    for _ in range(rng.randint(0, 8)):
        roll = rng.random()
        if roll < 0.6:
            items.append(random_run(rng))
        elif roll < 0.8:
            items.append(rng.choice(MARKERS))
        elif roll < 0.9:
            items.append(rng.choice(FIELDS))
        else:
            items.append('<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>PAGE</w:instrText></w:r>'
                         '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>4</w:t></w:r>'
                         '<w:r><w:fldChar w:fldCharType="end"/></w:r>')
    ppr = rng.choice(["", '<w:pPr><w:jc w:val="center"/></w:pPr>', '<w:pPr><w:ind w:left="360"/></w:pPr>'])
    return f"<w:p>{ppr}{''.join(items)}</w:p>"


def random_table(rng: random.Random, depth: int) -> str:
    columns = rng.randint(1, 4)
    rows, merged = [], [False] * columns
    for _ in range(rng.randint(1, 4)):
        cells, column = [], 0
        while column < columns:
            span = rng.randint(1, columns - column)
            merge = ""
            if span == 1 and rng.random() < 0.3:
                merge = '<w:vMerge w:val="restart"/>' if not merged[column] or rng.random() < 0.5 else "<w:vMerge/>"
                merged[column] = True
            properties = (f'<w:gridSpan w:val="{span}"/>' if span > 1 else "") + merge
            inner = "".join(random_paragraph(rng) for _ in range(rng.randint(1, 2)))
            if depth < 1 and rng.random() < 0.15:
                inner += random_table(rng, depth + 1) + "<w:p/>"
            cells.append(f"<w:tc><w:tcPr>{properties}</w:tcPr>{inner}</w:tc>")
            column += span
        rows.append("".join(cells))
    return table(rows, columns)


@pytest.mark.parametrize("seed", range(60))
def test_seeded_documents_import_and_read_back(seed):
    """Catches, over mixed runs, marks, fields, content controls, form fields and merged tables:
    an address off by one, a block written twice or left out, a group of unequal runs, text or a
    field that does not read back."""
    rng = random.Random(seed)
    blocks = [random_table(rng, 0) if rng.random() < 0.25 else random_paragraph(rng) for _ in range(rng.randint(1, 8))]
    header = random_paragraph(rng) if rng.random() < 0.5 else None
    imported(word_docx("".join(blocks), header=header, section=LETTER if rng.random() < 0.5 else
                       '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>'))


def test_marks_match_the_vocabulary_defaults():
    """Catches: a document with no styles part or no docDefaults given a size other than Marks'
    10 pt default, so every span carries font-size."""
    assert Marks().size == 10.0
    _, result = imported(word_docx("<w:p><w:r><w:t>x</w:t></w:r></w:p>"))
    assert paragraphs(result) == ['<p data-src="/0/0"><span data-run="/0/0/0">x</span></p>']


# Task 6: content controls, legacy form fields and checkboxes.

def control(properties: str, content: str) -> str:
    return f"<w:sdt><w:sdtPr>{properties}</w:sdtPr><w:sdtContent>{content}</w:sdtContent></w:sdt>"


def form_field(data: str, instruction: str, result: str | None = None) -> str:
    """A legacy form field as Word writes it: the begin run holding w:ffData, the instruction,
    a separate and the result runs when there is a result, and the end run."""
    runs = (f'<w:r><w:fldChar w:fldCharType="begin"><w:ffData>{data}</w:ffData></w:fldChar></w:r>'
            f'<w:r><w:instrText xml:space="preserve"> {instruction} </w:instrText></w:r>')
    if result is not None:
        runs += f'<w:r><w:fldChar w:fldCharType="separate"/></w:r>{result}'
    return runs + '<w:r><w:fldChar w:fldCharType="end"/></w:r>'


def fields(result: Imported) -> list:
    return [item for block in read_content(page_html(result)).body.blocks if isinstance(block, Para)
            for item in block.items if isinstance(item, Field)]


CHECKBOX_STATES = ('<w14:checkedState w14:val="2612" w14:font="MS Gothic"/>'
                   '<w14:uncheckedState w14:val="2610" w14:font="MS Gothic"/>')


def test_content_controls_become_fields():
    """Catches: a content control locked as a mark; its value read from one run only (a control
    spanning runs); data-name not from w:alias first, then w:tag; a placeholder shown as the
    value; a dropdown's choices missing or taken from w:value instead of the shown text; a
    checkbox control's state read from its glyph or not at all."""
    name = control('<w:alias w:val="성명"/><w:tag w:val="name"/><w:id w:val="1"/><w:text/>',
                   '<w:r><w:t>홍</w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>길동</w:t></w:r>')
    placeholder = control('<w:tag w:val="이름"/><w:placeholder><w:docPart w:val="X"/></w:placeholder><w:showingPlcHdr/>',
                          '<w:r><w:rPr><w:rStyle w:val="PlaceholderText"/></w:rPr><w:t>이름을 입력하세요</w:t></w:r>')
    dropdown = control('<w:alias w:val="반"/><w:dropDownList><w:listItem w:displayText="가" w:value="a"/>'
                       '<w:listItem w:displayText="나" w:value="b"/><w:listItem w:displayText="다" w:value="c"/>'
                       '</w:dropDownList>', '<w:r><w:t>나</w:t></w:r>')
    checkbox = control(f'<w:alias w:val="동의"/><w14:checkbox><w14:checked w14:val="1"/>{CHECKBOX_STATES}</w14:checkbox>',
                       '<w:r><w:rPr><w:rFonts w:ascii="MS Gothic" w:hAnsi="MS Gothic"/></w:rPr><w:t>☐</w:t></w:r>')
    body = f'<w:p><w:r><w:t xml:space="preserve">성명: </w:t></w:r>{name}{placeholder}{dropdown}{checkbox}</w:p>'
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-run="/0/0/0">성명: </span>'
        '<span data-src="/0/0/1" data-field="text" data-name="성명">홍길동</span>'
        '<span data-src="/0/0/2" data-field="text" data-name="이름" data-placeholder="이름을 입력하세요"></span>'
        '<span data-src="/0/0/3" data-field="text" data-name="반" '
        'data-choices="[&quot;가&quot;, &quot;나&quot;, &quot;다&quot;]">나</span>'
        '<input type="checkbox" data-src="/0/0/4" data-field="checkbox" data-name="동의" checked></p>']
    assert [(f.kind, f.value, f.name, f.placeholder, f.choices) for f in fields(result)] == [
        ("text", "홍길동", "성명", "", None), ("text", "", "이름", "이름을 입력하세요", None),
        ("text", "나", "반", "", ["가", "나", "다"]), ("checkbox", True, "동의", "", None)]


def test_legacy_form_fields_become_fields():
    """Catches: a FORMTEXT locked or valued from its instruction; a FORMCHECKBOX read from
    w:default when w:checked says otherwise; a FORMDROPDOWN valued by its first entry or its
    index; data-name not from w:name; the address not starting at the begin run or not ending
    at the end run; w:maxLength unreachable from the address."""
    text = form_field('<w:name w:val="Text1"/><w:enabled/><w:calcOnExit w:val="0"/>'
                      '<w:textInput><w:maxLength w:val="4"/></w:textInput>', "FORMTEXT",
                      '<w:r><w:rPr><w:noProof/></w:rPr><w:t>2026</w:t></w:r>')
    checkbox = form_field('<w:name w:val="Check1"/><w:enabled/><w:calcOnExit w:val="0"/>'
                          '<w:checkBox><w:sizeAuto/><w:default w:val="1"/><w:checked w:val="0"/></w:checkBox>',
                          "FORMCHECKBOX")
    dropdown = form_field('<w:name w:val="Dropdown1"/><w:enabled/><w:calcOnExit w:val="0"/><w:ddList>'
                          '<w:result w:val="1"/><w:listEntry w:val="가"/><w:listEntry w:val="나"/>'
                          '<w:listEntry w:val="다"/></w:ddList>', "FORMDROPDOWN")
    body = (f'<w:p><w:bookmarkStart w:id="0" w:name="Text1"/>{text}<w:bookmarkEnd w:id="0"/>'
            f'<w:r><w:t xml:space="preserve"> </w:t></w:r>{checkbox}{dropdown}</w:p>')
    package, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0" data-locked="bookmark"></span>'
        '<span data-src="/0/0/1-5" data-field="text" data-name="Text1">2026</span>'
        '<span data-src="/0/0/6" data-locked="bookmark"></span><span data-run="/0/0/7"> </span>'
        '<input type="checkbox" data-src="/0/0/8-10" data-field="checkbox" data-name="Check1">'
        '<span data-src="/0/0/11-13" data-field="text" data-name="Dropdown1" '
        'data-choices="[&quot;가&quot;, &quot;나&quot;, &quot;다&quot;]">나</span></p>']
    begin = resolve(package, "/0/0/1-5")[0]
    assert begin.find(f"{{{W}}}fldChar/{{{W}}}ffData/{{{W}}}textInput/{{{W}}}maxLength").get(f"{{{W}}}val") == "4"


@pytest.mark.parametrize("box, checked", [
    ('<w:sizeAuto/><w:default w:val="1"/>', True),
    ('<w:sizeAuto/><w:default w:val="0"/>', False),
    ("<w:sizeAuto/>", False),
    ('<w:sizeAuto/><w:default w:val="0"/><w:checked/>', True),
    ('<w:sizeAuto/><w:default w:val="1"/><w:checked w:val="false"/>', False),
    ('<w:sizeAuto/><w:default w:val="0"/><w:checked w:val="off"/>', False),
    ('<w:sizeAuto/><w:default w:val="off"/>', False),
    ('<w:sizeAuto/><w:default w:val="0"/><w:checked w:val="on"/>', True),
])
def test_a_form_checkbox_is_checked_by_checked_else_default(box, checked):
    """Catches: w:checked with no value read as unchecked; an on/off value read other than as
    _on reads it (fix round 1: "off" is off); w:default ignored when w:checked is absent."""
    _, result = imported(word_docx(f"<w:p>{form_field(f'<w:checkBox>{box}</w:checkBox>', 'FORMCHECKBOX')}</w:p>"))
    assert [(f.kind, f.value) for f in fields(result)] == [("checkbox", checked)]


@pytest.mark.parametrize("checked, value", [('w14:val="1"', True), ('w14:val="true"', True), ('w14:val="0"', False),
                                            ('w14:val="false"', False), ("", False), ('w14:val="on"', False)])
def test_a_checkbox_control_is_checked_by_one_or_true(checked, value):
    """Catches: a checkbox control's w14:checked read as on when 0, false or absent."""
    properties = f"<w14:checkbox>{f'<w14:checked {checked}/>' if checked else ''}{CHECKBOX_STATES}</w14:checkbox>"
    _, result = imported(word_docx(f'<w:p>{control(properties, "<w:r><w:t>x</w:t></w:r>")}</w:p>'))
    assert [(f.kind, f.value, f.name) for f in fields(result)] == [("checkbox", value, "")]


def test_a_block_content_control_is_a_container():
    """Catches: a block w:sdt read as a field or locked, or its paragraphs' addresses not going
    through w:sdtContent."""
    body = control('<w:alias w:val="block"/><w:text/>', '<w:p><w:r><w:t>one</w:t></w:r></w:p>'
                   '<w:p><w:r><w:t>two</w:t></w:r></w:p>') + "<w:p/>"
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0/1/0"><span data-run="/0/0/1/0/0">one</span></p>',
        '<p data-src="/0/0/1/1"><span data-run="/0/0/1/1/0">two</span></p>', '<p data-src="/0/1"></p>']
    assert fields(result) == []


@pytest.mark.parametrize("properties", [
    '<w:docPartObj><w:docPartGallery w:val="Page Numbers (Bottom of Page)"/><w:docPartUnique/></w:docPartObj>',
    "<w:picture/>", "<w:citation/>", "<w:bibliography/>", "<w:group/>", "<w15:repeatingSection/>",
    "<w:equation/>", '<w:docPartList><w:docPartGallery w:val="x"/></w:docPartList>',
    '<w:text/><w:unknownProperty/>',
    '<w:text/><w:dataBinding w:xpath="/a/b" w:storeItemID="{00000000-0000-0000-0000-000000000001}"/>',
    '<w15:dataBinding w:xpath="/a/b" w:storeItemID="{00000000-0000-0000-0000-000000000001}"/>',
    f'<w14:checkbox>{CHECKBOX_STATES}</w14:checkbox><w:dataBinding w:xpath="/a" w:storeItemID="{{1}}"/>',
    '<w:lock w:val="contentLocked"/><w:text/>', '<w:lock w:val="sdtContentLocked"/>',
    f'<w:lock w:val="contentLocked"/><w14:checkbox>{CHECKBOX_STATES}</w14:checkbox>',
])
def test_an_unknown_control_is_locked(properties):
    """Catches: a control of a kind the export cannot fill (the brief's list, and any type
    element it does not name) shown as a field or its runs shown as editable spans; a data-bound
    control made a field (Word reloads it from its custom XML, so the fill would be lost); a
    control whose content the author locked made a field."""
    body = f'<w:p>{control(properties, "<w:r><w:t>page 3</w:t></w:r>")}</w:p>'
    _, result = imported(word_docx(body))
    assert paragraphs(result) == ['<p data-src="/0/0"><span data-src="/0/0/0" data-locked="field">page 3</span></p>']


def test_nested_and_odd_controls_fall_back_to_a_locked_field():
    """Catches: a control holding another control, a link, a picture, a complex field or a
    bookmark made a field (the export replaces a field's content runs with one run, so what
    they hold would be lost), the inner control shown a second time, a proofErr inside a text
    control or an explicit w:richText stopping it from being a field."""
    inner = control('<w:alias w:val="in"/><w:text/>', '<w:r><w:t>inner</w:t></w:r>')
    nested = control('<w:alias w:val="out"/>', f'<w:r><w:t xml:space="preserve">a </w:t></w:r>{inner}')
    nested_box = control("<w:group/>", control(f"<w14:checkbox>{CHECKBOX_STATES}</w14:checkbox>",
                                               "<w:r><w:t>☐</w:t></w:r>"))
    link = control("<w:text/>", '<w:hyperlink w:anchor="x"><w:r><w:t>link</w:t></w:r></w:hyperlink>')
    page = control("", '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>PAGE</w:instrText></w:r>'
                       '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>4</w:t></w:r>'
                       '<w:r><w:fldChar w:fldCharType="end"/></w:r>')
    marked = control("<w:text/>", '<w:bookmarkStart w:id="1" w:name="b"/><w:r><w:t>kept</w:t></w:r>'
                                  '<w:bookmarkEnd w:id="1"/>')
    spelled = control("<w:richText/>", '<w:proofErr w:type="spellStart"/><w:r><w:t>speling</w:t></w:r>'
                                       '<w:proofErr w:type="spellEnd"/>')
    empty = control('<w:tag w:val="empty"/>', "")
    states = f"<w14:checkbox>{CHECKBOX_STATES}</w14:checkbox>"
    agree = control(states, '<w:r><w:t>\u2610</w:t></w:r><w:r><w:t xml:space="preserve"> I agree</w:t></w:r>')
    noted = control(states, '<w:r><w:t>\u2610</w:t><w:footnoteReference w:id="1"/></w:r>')
    two = control(states, "<w:r><w:t>\u2610\u2610</w:t></w:r>")
    bare = control(states, "")
    unlocked = control('<w:lock w:val="sdtLocked"/><w:showingPlcHdr w:val="0"/><w:text/>', "<w:r><w:t>kept</w:t></w:r>")
    body = f"<w:p>{nested}{nested_box}{link}{page}{marked}{spelled}{empty}{agree}{noted}{two}{bare}{unlocked}</w:p>"
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0" data-locked="field">a inner</span>'
        '<span data-src="/0/0/1" data-locked="field">☐</span>'
        '<span data-src="/0/0/2" data-locked="field">link</span>'
        '<span data-src="/0/0/3" data-locked="field">4</span>'
        '<span data-src="/0/0/4" data-locked="field">kept</span>'
        '<span data-src="/0/0/5" data-field="text">speling</span>'
        '<span data-src="/0/0/6" data-field="text" data-name="empty"></span>'
        '<span data-src="/0/0/7" data-locked="field">\u2610 I agree</span>'
        '<span data-src="/0/0/8" data-locked="field">\u26101</span>'
        '<span data-src="/0/0/9" data-locked="field">\u2610\u2610</span>'
        '<span data-src="/0/0/10" data-locked="field"></span>'
        '<span data-src="/0/0/11" data-field="text">kept</span></p>']


def test_a_combo_box_is_free_text():
    """Catches: a combo box given data-choices, so an export that holds a value to its choices
    refuses the free text a combo box takes."""
    combo = control('<w:comboBox><w:listItem w:displayText="가" w:value="a"/></w:comboBox>', "<w:r><w:t>free</w:t></w:r>")
    _, result = imported(word_docx(f"<w:p>{combo}</w:p>"))
    assert [(f.kind, f.value, f.choices) for f in fields(result)] == [("text", "free", None)]


def test_a_bound_or_placeholder_block_control_has_its_paragraphs_locked():
    """Catches: a block control that is data-bound (Word reloads it) or showing its placeholder
    (Word keeps treating the text as the prompt) imported as editable paragraphs, a table inside
    one left editable, and a placeholder flag turned off still locking."""
    bound = control('<w:dataBinding w:xpath="/a" w:storeItemID="{1}"/>', '<w:p><w:r><w:t>bound</w:t></w:r></w:p>'
                    + table([cell("in table")], 1))
    prompt = control("<w:showingPlcHdr/>", '<w:p><w:r><w:t>Click here</w:t></w:r><w:r><w:footnoteReference '
                                          'w:id="1"/></w:r></w:p>')
    shown_off = control('<w:showingPlcHdr w:val="0"/>', "<w:p><w:r><w:t>typed</w:t></w:r></w:p>")
    _, result = imported(word_docx(bound + prompt + shown_off + "<w:p/>"))
    assert re.findall(r"<p [^>]*>.*?</p>", result.html) == [
        '<p data-src="/0/0/1/0" data-locked="field">bound</p>',
        '<p data-src="/0/0/1/1/2/0/1" data-locked="field">in table</p>',
        '<p data-src="/0/1/1/0" data-locked="field">Click here1</p>',
        '<p data-src="/0/2/1/0"><span data-run="/0/2/1/0/0">typed</span></p>', '<p data-src="/0/3"></p>']


def test_a_form_field_inside_a_link_or_tracked_change_stays_in_it():
    """Catches: a form field inside a w:hyperlink or w:ins made a field of its own (it would be
    a second item over the same runs, or an address inside a locked item), or its result lost
    from the locked item's text."""
    text = form_field('<w:name w:val="T"/><w:textInput/>', "FORMTEXT", "<w:r><w:t>2026</w:t></w:r>")
    box = form_field('<w:checkBox><w:sizeAuto/><w:default w:val="1"/></w:checkBox>', "FORMCHECKBOX")
    body = (f'<w:p><w:hyperlink w:anchor="x"><w:r><w:t xml:space="preserve">see </w:t></w:r>{text}</w:hyperlink>'
            f'<w:ins w:id="1" w:author="A">{box}<w:r><w:t>new</w:t></w:r></w:ins></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0" data-locked="link">see 2026</span>'
        '<span data-src="/0/0/1" data-locked="tracked insertion">new</span></p>']
    assert fields(result) == []


def test_a_form_field_begun_in_a_link_and_ended_outside_is_a_locked_field():
    """Catches: a form field whose begin lies inside a link made a field from the link's
    address (the export would replace runs that are not its result)."""
    begin = '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:textInput/></w:ffData></w:fldChar></w:r>'
    body = (f'<w:p><w:hyperlink w:anchor="x">{begin}<w:r><w:instrText> FORMTEXT </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>x</w:t></w:r></w:hyperlink>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t>after</w:t></w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0-1" data-locked="field">x</span>'
        '<span data-run="/0/0/2">after</span></p>']


def test_an_unclosed_form_field_is_shown_as_its_runs():
    """Catches: a form field begin with no end made a field (or locking the rest of its story),
    the report not naming it."""
    begin = '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="T"/><w:textInput/></w:ffData></w:fldChar></w:r>'
    body = (f'<w:p>{begin}<w:r><w:instrText> FORMTEXT </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>typed</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>next</w:t></w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0" data-locked="mark"></span>'
        '<span data-src="/0/0/1" data-locked="mark"></span><span data-src="/0/0/2" data-locked="mark"></span>'
        '<span data-run="/0/0/3">typed</span></p>',
        '<p data-src="/0/1"><span data-run="/0/1/0">next</span></p>']
    assert result.report[-1] == "1 unclosed field (a field begin with no end), shown as its runs"
    assert fields(result) == []


@pytest.mark.parametrize("data, instruction, result", [
    ("<w:textInput/>", "FORMTEXT", '<w:r><w:t>a</w:t></w:r><w:r><w:footnoteReference w:id="1"/></w:r>'),
    ("<w:textInput/>", "FORMTEXT", '<w:r><w:t>a</w:t></w:r><w:bookmarkStart w:id="1" w:name="b"/>'),
    ("<w:textInput/>", "FORMTEXT", None),
    ('<w:ddList><w:result w:val="3"/><w:listEntry w:val="가"/></w:ddList>', "FORMDROPDOWN", None),
    ('<w:ddList><w:result w:val="x"/><w:listEntry w:val="가"/></w:ddList>', "FORMDROPDOWN", None),
    ("<w:ddList/>", "FORMDROPDOWN", None),
    ("<w:name w:val='n'/>", "FORMTEXT", "<w:r><w:t>a</w:t></w:r>"),
    ('<w:textInput><w:type w:val="calculated"/></w:textInput>', "FORMTEXT", "<w:r><w:t>3</w:t></w:r>"),
    ('<w:textInput><w:type w:val="currentDate"/></w:textInput>', "FORMTEXT", "<w:r><w:t>d</w:t></w:r>"),
    ('<w:textInput><w:type w:val="currentTime"/></w:textInput>', "FORMTEXT", "<w:r><w:t>t</w:t></w:r>"),
    ('<w:enabled w:val="0"/><w:textInput/>', "FORMTEXT", "<w:r><w:t>a</w:t></w:r>"),
    ('<w:enabled w:val="false"/><w:checkBox><w:sizeAuto/></w:checkBox>', "FORMCHECKBOX", None),
    ("<w:checkBox><w:sizeAuto/></w:checkBox>", "FORMCHECKBOX", "<w:r><w:t>shown</w:t></w:r>"),
    ('<w:ddList><w:listEntry w:val="가"/></w:ddList>', "FORMDROPDOWN", "<w:r><w:t>가</w:t></w:r>"),
], ids=["a footnote in the result", "a bookmark in the result", "no result", "an entry past the list",
        "an entry not a number", "no entries", "no kind", "calculated", "current date", "current time",
        "a disabled text", "a disabled checkbox", "a checkbox with a result", "a dropdown with a result"])
def test_a_form_field_the_export_cannot_fill_is_a_locked_field(data, instruction, result):
    """Catches: a form field made a field when its result holds what one run cannot write, a
    FORMTEXT with no result, a dropdown whose w:result names no entry (raising, or valued by an
    entry it does not name), a field Word computes (calculated, current date or time) or the
    author disabled, and a checkbox or dropdown holding result runs the page would not show."""
    _, imported_result = imported(word_docx(f"<w:p>{form_field(data, instruction, result)}</w:p>"))
    assert fields(imported_result) == []
    assert re.findall(r'data-locked="([^"]*)"', imported_result.html) == ["field"]


def test_a_form_field_across_paragraphs_is_locked_in_each():
    """Catches: a form field whose end lies in the next paragraph made a field of the first
    paragraph's runs."""
    begin = '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:textInput/></w:ffData></w:fldChar></w:r>'
    body = (f'<w:p>{begin}<w:r><w:instrText> FORMTEXT </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/>'
            '</w:r><w:r><w:t>a</w:t></w:r></w:p><w:p><w:r><w:t>b</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/>'
            '</w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == ['<p data-src="/0/0"><span data-src="/0/0/0-3" data-locked="field">a</span></p>',
                                  '<p data-src="/0/1"><span data-src="/0/1/0-1" data-locked="field">b</span></p>']


def test_a_form_field_inside_a_field_from_an_earlier_paragraph_stays_in_it():
    """Catches: a form field read as a field while a field begun in an earlier paragraph is still
    open (it is part of that field's locked result, and the outer end would be left unmatched)."""
    text = form_field("<w:textInput/>", "FORMTEXT", "<w:r><w:t>inner</w:t></w:r>")
    body = ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>IF 1 = 1 "</w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r></w:p>'
            f'<w:p>{text}<w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t>after</w:t></w:r></w:p>')
    _, result = imported(word_docx(body))
    assert paragraphs(result) == [
        '<p data-src="/0/0"><span data-src="/0/0/0-2" data-locked="field"></span></p>',
        '<p data-src="/0/1"><span data-src="/0/1/0-5" data-locked="field">inner</span>'
        '<span data-run="/0/1/6">after</span></p>']
    assert fields(result) == []


def test_field_attributes_read_back_whatever_they_hold():
    """Catches: a name, placeholder or choice holding quotes, <, & or a line break written so the
    page does not read it back, or read back as a control character the reader refuses."""
    odd = "a&quot;b&apos;c&lt;d&amp;e&#10;f&#9;g"
    dropdown = control(f'<w:alias w:val="{odd}"/><w:dropDownList><w:listItem w:displayText="{odd}" w:value="1"/>'
                       '<w:listItem w:value="only value"/></w:dropDownList>', "<w:r><w:t>x</w:t><w:br/><w:t>y</w:t></w:r>")
    placeholder = control("<w:showingPlcHdr/>", '<w:r><w:t>line</w:t><w:br/><w:t xml:space="preserve">&lt;two&gt;\t</w:t></w:r>')
    ddlist = form_field(f'<w:name w:val="{odd}"/><w:ddList><w:listEntry w:val="{odd}"/></w:ddList>', "FORMDROPDOWN")
    _, result = imported(word_docx(f"<w:p>{dropdown}{placeholder}{ddlist}</w:p>"))
    shown_odd = 'a"b\'c<d&e f\tg'
    assert [(f.value, f.name, f.placeholder, f.choices) for f in fields(result)] == [
        ("x y", shown_odd, "", [shown_odd, "only value"]), ("", "", "line <two>\t", None),
        (shown_odd, shown_odd, "", [shown_odd])]


def test_field_writers_are_counted_before_they_write(monkeypatch):
    """Catches: a field or checkbox written without the size check, so the import passes its
    limit there without naming the field."""
    from html_mcp_web.received import importing

    name = control('<w:alias w:val="' + "n" * 400 + '"/>', "<w:r><w:t>v</w:t></w:r>")
    box = form_field('<w:name w:val="' + "n" * 400 + '"/><w:checkBox><w:sizeAuto/></w:checkBox>', "FORMCHECKBOX")
    for body, src in ((f"<w:p>{name}</w:p>", "/0/0/0"), (f"<w:p>{box}</w:p>", "/0/0/0-2")):
        monkeypatch.setattr(importing, "MAX_HTML_BYTES", 300)
        with pytest.raises(ReceivedFileError, match=f"passes 0 MiB at {src};"):
            import_docx(Package.open(word_docx(body)), "t")
        monkeypatch.setattr(importing, "MAX_HTML_BYTES", 64 * 1024 * 1024)
        imported(word_docx(body))


def test_form_fields_are_counted_as_they_are_written(monkeypatch):
    """Important 1. Catches: a form field's HTML not counted against the limit, so each field
    passes the check alone and any number of them write past it."""
    from html_mcp_web.received import importing

    one = form_field('<w:name w:val="' + "n" * 2000 + '"/><w:checkBox><w:sizeAuto/></w:checkBox>', "FORMCHECKBOX")
    single = len(import_docx(Package.open(word_docx(f"<w:p>{one}</w:p>")), "t").html.encode())
    monkeypatch.setattr(importing, "MAX_HTML_BYTES", single + 1000)
    import_docx(Package.open(word_docx(f"<w:p>{one}</w:p>")), "t")
    with pytest.raises(ReceivedFileError, match="passes 0 MiB at /0/0/3-5;"):
        import_docx(Package.open(word_docx(f"<w:p>{one}{one}</w:p>")), "t")


def test_the_field_size_check_counts_what_the_writers_write():
    """Catches: the pre-check's cost of a field or checkbox differing from the bytes field_html
    and checkbox_html write (quotes in attributes, JSON escapes in choices, a line feed in a
    value), so a field passes the check and still writes past the limit."""
    from html_mcp_web.received.importing import checkbox_bytes as _checkbox_bytes, field_bytes as _field_bytes
    from html_mcp_web.received.markup import checkbox_html, field_html

    rng = random.Random(6)
    alphabet = ["\t", "\n", "\r", "\b", "\f", "\x01", "\x1f", "<", ">", "&", '"', "'", "\\", "/", "a", " ", "가",
                "\U0001F600", "\x7f", " "]

    def text() -> str:
        return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))

    for _ in range(400):
        src, value, name, placeholder = text(), text(), text(), text()
        choices = None if rng.random() < 0.3 else [text() for _ in range(rng.randint(0, 4))]
        assert _field_bytes(src, value, name, placeholder, choices) == len(
            field_html(src, value, name, placeholder, choices).encode("utf-8")), (src, value, name, placeholder, choices)
        checked = rng.random() < 0.5
        assert _checkbox_bytes(src, checked, name) == len(checkbox_html(src, checked, name).encode("utf-8"))


QUOTED = """
import resource, sys, time
sys.path.insert(0, {root!r})
from tests.received import word_docx
from html_mcp_web.received.package import Package, ReceivedFileError
from html_mcp_web.received.docx_import import import_docx
quotes = '"' * 3_000_000
body = {body!r}.replace("QUOTES", quotes)
data = word_docx(body)
del quotes, body
package = Package.open(data)
started = time.perf_counter()
try:
    import_docx(package, "t")
    outcome = "imported"
except ReceivedFileError as error:
    outcome = str(error)
print(len(data), round(time.perf_counter() - started, 1), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
print(outcome)
"""


@pytest.mark.parametrize("body", [
    '<w:p><w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:ddList>' + "<w:listEntry w:val='QUOTES'/>" * 4 + '</w:ddList>'
    '</w:ffData></w:fldChar></w:r><w:r><w:instrText> FORMDROPDOWN </w:instrText></w:r>'
    '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>',
    '<w:p><w:sdt><w:sdtPr><w:showingPlcHdr/></w:sdtPr><w:sdtContent>' + '<w:r><w:t>QUOTES</w:t></w:r>' * 4
    + '</w:sdtContent></w:sdt></w:p>',
], ids=["dropdown entries of quotes", "a placeholder of quotes"])
def test_a_field_that_expands_is_refused_before_its_html_is_built(body):
    """Catches: a field's HTML built whole before it is counted. A quote in a choice is written
    as \\&quot; (7 bytes) and in a placeholder as &quot; (6), so four entries or runs of 3 M
    quotes (about 50 KB zipped) build over 64 MiB in one field before the refusal. Fresh process: its peak RSS is its own."""
    import subprocess
    import sys
    from pathlib import Path

    root = str(Path(__file__).resolve().parent.parent)
    done = subprocess.run([sys.executable, "-c", QUOTED.format(root=root, body=body)], capture_output=True, text=True,
                          timeout=300, cwd=root)
    assert done.returncode == 0, done.stderr[-2000:]
    sizes, outcome = done.stdout.strip().splitlines()
    zipped, seconds, peak_mib = sizes.split()
    assert int(zipped) < 300_000
    assert "passes 64 MiB" in outcome, outcome
    assert int(peak_mib) < 450, f"peak {peak_mib} MiB in {seconds} s"


DEFAULTS = ('<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:asciiTheme="minorHAnsi" w:hAnsiTheme="minorHAnsi"/>'
            '<w:sz w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
            '<w:spacing w:after="160" w:line="259" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>')
NORMAL = ('<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
          '<w:pPr><w:spacing w:before="120"/><w:jc w:val="both"/></w:pPr>'
          '<w:rPr><w:rFonts w:ascii="Batang" w:hAnsi="Batang"/></w:rPr></w:style>')


def test_the_documents_defaults_are_its_look():
    """The body's data-look holds the file's defaults (docDefaults, then the Normal style): the
    face's family, size, line pitch (Word's auto multiple of a 1.15 single line), space before
    and after and alignment; a paragraph or run writes only what differs from them, a left
    paragraph in a justified file and a 10pt run in an 11pt one included. Mutations caught: the
    Normal style left out of the defaults, a look written whatever the defaults, a paragraph's
    alignment or space before written only when truthy, the run size compared with 10pt."""
    run = lambda text, rpr="": f'<w:r>{rpr}<w:t xml:space="preserve">{text}</w:t></w:r>'
    body = ("<w:p>" + run("Default") + "</w:p>"
            + "<w:p>" + run("Small", '<w:rPr><w:sz w:val="20"/></w:rPr>') + "</w:p>"
            + '<w:p><w:pPr><w:jc w:val="left"/><w:spacing w:before="0"/></w:pPr>' + run("Left") + "</w:p>")
    _, plain = imported(word_docx(body, styles=DEFAULTS))
    # The theme's sans is Calibri, whose single line is 1.22 times its size: 1.08 x 1.22.
    assert plain.look == "sans 11 1.32 0 8 left"
    assert paragraphs(plain) == [
        '<p data-src="/0/0"><span data-run="/0/0/0">Default</span></p>',
        '<p data-src="/0/1"><span data-run="/0/1/0" style="font-size: 10pt">Small</span></p>',
        '<p data-src="/0/2"><span data-run="/0/2/1">Left</span></p>']
    _, normal = imported(word_docx(body, styles=DEFAULTS + NORMAL))
    assert normal.look == "serif 11 1.24 6 8 justify"
    assert paragraphs(normal)[2] == ('<p data-src="/0/2" style="text-align: left; margin-top: 0pt">'
                                     '<span data-run="/0/2/1">Left</span></p>')
    _, bare = imported(word_docx(body))
    assert bare.look == "serif 10 1.15 0 0 left"
    assert paragraphs(bare)[1] == '<p data-src="/0/1"><span data-run="/0/1/0">Small</span></p>'


SPACING_STYLES = (
    DEFAULTS
    + '<w:style w:type="paragraph" w:styleId="NoSpacing"><w:name w:val="No Spacing"/>'
      '<w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr></w:style>'
    + '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>'
      '<w:pPr><w:spacing w:before="240" w:after="0"/></w:pPr></w:style>')


def test_a_paragraphs_own_spacing_is_written_where_it_differs():
    """A paragraph whose space after or line spacing differs from the document's writes it:
    space after as padding-bottom (so it adds to the next paragraph's space before, as in
    Word), an auto line as a ratio of the size (the face's single line times Word's
    multiple), an exact line in pt. Mutations caught: space after or line spacing
    never written, written for every paragraph, an exact line written as a ratio."""
    run = '<w:r><w:t xml:space="preserve">{}</w:t></w:r>'
    body = ('<w:p><w:pPr><w:pStyle w:val="NoSpacing"/></w:pPr>' + run.format("No spacing") + "</w:p>"
            '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>' + run.format("Heading") + "</w:p>"
            '<w:p><w:pPr><w:spacing w:after="480" w:line="480" w:lineRule="auto"/></w:pPr>' + run.format("Double")
            + "</w:p>"
            '<w:p><w:pPr><w:spacing w:line="300" w:lineRule="exact"/></w:pPr>' + run.format("Exact") + "</w:p>"
            "<w:p>" + run.format("Plain") + "</w:p>")
    _, result = imported(word_docx(body, styles=SPACING_STYLES))
    assert result.look == "sans 11 1.32 0 8 left"
    assert re.findall(r"<p [^>]*>", result.html) == [
        '<p data-src="/0/0" style="padding-bottom: 0pt; line-height: 1.22">',
        '<p data-src="/0/1" style="margin-top: 12pt; padding-bottom: 0pt">',
        '<p data-src="/0/2" style="padding-bottom: 24pt; line-height: 2.44">',
        '<p data-src="/0/3" style="line-height: 15pt">',
        '<p data-src="/0/4">']


def test_an_auto_line_is_measured_on_the_paragraphs_own_face():
    """Catches: Word's auto line measured on the default face's single line for every
    paragraph, so a Cambria heading in a Calibri document took Calibri's 1.22."""
    styles = SPACING_STYLES + ('<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/>'
                               '<w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr>'
                               '<w:rPr><w:rFonts w:ascii="Cambria" w:hAnsi="Cambria"/></w:rPr></w:style>'
                               '<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/>'
                               '<w:rPr><w:rFonts w:ascii="Cambria" w:hAnsi="Cambria"/></w:rPr></w:style>')
    body = ('<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>Title</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:pStyle w:val="NoSpacing"/></w:pPr><w:r><w:t>Body</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:pStyle w:val="Quote"/></w:pPr><w:r><w:t>Quote</w:t></w:r></w:p>')
    _, result = imported(word_docx(body, styles=styles))
    # A Cambria paragraph with the document's spacing still takes Cambria's single line.
    assert re.findall(r"line-height: [^;\"]*", result.html) == ["line-height: 1.17", "line-height: 1.22",
                                                                 "line-height: 1.26"]


def test_an_at_least_line_grows_with_a_larger_run():
    """Catches: a Word at-least line written as a fixed length, so a larger run in the paragraph
    overlapped the lines around it where Word grows the line: it is a ratio of the paragraph's
    size, as an auto line is."""
    body = ('<w:p><w:pPr><w:spacing w:line="360" w:lineRule="atLeast"/></w:pPr><w:r><w:t>At least</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:spacing w:line="300" w:lineRule="exact"/></w:pPr><w:r><w:t>Exact</w:t></w:r></w:p>')
    _, result = imported(word_docx(body, styles=SPACING_STYLES))
    assert re.findall(r"line-height: [^;\"]*", result.html) == ["line-height: 1.64", "line-height: 15pt"]


@pytest.mark.parametrize(("fonts", "look"), [
    ('<w:rFonts w:ascii="Cambria" w:hAnsi="Cambria"/>', "serif 11 1.26 0 8 left"),
    ('<w:rFonts w:ascii="Arial" w:hAnsi="Arial"/>', "sans 11 1.24 0 8 left"),
    ('<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/>', "sans 11 1.32 0 8 left"),
    ('<w:rFonts w:asciiTheme="minorHAnsi" w:eastAsia="바탕" w:hAnsiTheme="minorHAnsi"/>', "serif 11 1.32 0 8 left"),
])
def test_the_face_sets_the_family_and_its_single_line(fonts: str, look: str):
    """Word's auto line is a multiple of the face's own single line: Calibri (and Office's
    theme sans) 1.22, Cambria 1.17, others 1.15. A named East Asian face (바탕) decides the
    family, so a Korean file whose Latin face is the theme's is drawn serif. Mutations caught:
    one single line for every face, w:eastAsia ignored."""
    styles = DEFAULTS.replace('<w:rFonts w:asciiTheme="minorHAnsi" w:hAnsiTheme="minorHAnsi"/>', fonts)
    _, result = imported(word_docx("<w:p><w:r><w:t>가 x</w:t></w:r></w:p>", styles=styles))
    assert result.look == look


def test_an_east_asian_face_sets_the_family_only_for_east_asian_text():
    """Catches: w:eastAsia read whatever the text, so an English file whose template names MS
    Mincho for East Asian text was drawn serif under its Calibri; Japanese text takes it."""
    fonts = '<w:rFonts w:ascii="Calibri" w:eastAsia="MS Mincho" w:hAnsi="Calibri"/>'
    styles = DEFAULTS.replace('<w:rFonts w:asciiTheme="minorHAnsi" w:hAnsiTheme="minorHAnsi"/>', fonts)
    looks = [imported(word_docx(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>", styles=styles))[1].look
             for text in ("An English letter", "日本語の手紙")]
    assert looks == ["sans 11 1.32 0 8 left", "serif 11 1.32 0 8 left"]
