"""Importing a received Hangul file into the imported-HTML vocabulary.

Every document here is checked by `imported`: its HTML reads back with read_content, compares
as no change with itself, and an oracle written apart from the importer walks the sections with
lxml, finds every received paragraph, table, row and cell exactly once (a paragraph holding
only a table may be left out), resolves each address to the element it names, and accounts for
every run child and every mark inside hp:t: as text of the run's span, as a locked item, a
field or a checkbox at its own address, or inside a 누름틀 whose value is the text it holds.
Each test names the mutation of hwpx_import.py it catches.
"""
from __future__ import annotations

import hashlib
import html
import io
import random
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402
from PIL import Image  # noqa: E402

from html_mcp_web.received.address import element_at, parse_address  # noqa: E402
from html_mcp_web.received.diff import compare  # noqa: E402
from html_mcp_web.received.importing import Imported  # noqa: E402
from html_mcp_web.received.hwpx_import import import_hwpx  # noqa: E402
from html_mcp_web.received.markup import (  # noqa: E402
    Field, Locked, Para, Piece, Tab, TableBlock, Text, locked_text, read_content)
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from tests.received import HEADER, SECT_PR, _char_pr, assert_peak_under, hangul_hwpx  # noqa: E402

HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
ROOT = str(Path(__file__).resolve().parent.parent)
COLPR = ('<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/>'
         '</hp:ctrl>')
LINESEG = ('<hp:linesegarray><hp:lineseg textpos="0" vertpos="0" vertsize="1000" textheight="1000" baseline="850" '
           'spacing="600" horzpos="0" horzsize="42520" flags="393216"/></hp:linesegarray>')
SUBLIST = ('<hp:subList id="" textDirection="HORIZONTAL" lineWrap="BREAK" vertAlign="TOP" linkListIDRef="0" '
           'linkListNextIDRef="0" textWidth="0" textHeight="0" hasTextRef="0" hasNumRef="0">')
PAGE_NUMBER = ('<hp:ctrl><hp:autoNum num="1" numType="PAGE"><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" '
               'suffixChar="" supscript="0"/></hp:autoNum></hp:ctrl>')
TRACKED = ("insertBegin", "insertEnd", "deleteBegin", "deleteEnd")


def p(*runs: str, para: str = "0", extra: str = LINESEG) -> str:
    return (f'<hp:p id="0" paraPrIDRef="{para}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
            f'{"".join(runs)}{extra}</hp:p>')


def r(inner: str = "", char: str = "0") -> str:
    return f'<hp:run charPrIDRef="{char}">{inner}</hp:run>'


def t(text: str) -> str:
    return f"<hp:t>{text}</hp:t>"


def story(tag: str, page_type: str, paragraphs: str) -> str:
    return f'<hp:ctrl><hp:{tag} id="1" applyPageType="{page_type}">{SUBLIST}{paragraphs}</hp:subList></hp:{tag}></hp:ctrl>'


def cell(col: int, row: int, inner: str, colspan: int = 1, rowspan: int = 1) -> str:
    return ('<hp:tc name="" header="0" hasMargin="0" protect="0" editable="0" dirty="0" borderFillIDRef="1">'
            f'{SUBLIST}{inner}</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/>'
            f'<hp:cellSpan colSpan="{colspan}" rowSpan="{rowspan}"/><hp:cellSz width="1000" height="1000"/>'
            '<hp:cellMargin left="510" right="510" top="141" bottom="141"/></hp:tc>')


def tbl(rows: list[str], columns: int) -> str:
    """A table as Hangul writes it: hp:sz, hp:pos, hp:outMargin and hp:inMargin, then the rows (at 4 on)."""
    return (f'<hp:tbl id="1" zOrder="0" numberingType="TABLE" textWrap="TOP_AND_BOTTOM" textFlow="BOTH_SIDES" lock="0" '
            f'dropcapstyle="None" pageBreak="CELL" repeatHeader="1" rowCnt="{len(rows)}" colCnt="{columns}" '
            'cellSpacing="0" borderFillIDRef="1" noAdjust="0"><hp:sz width="42520" widthRelTo="ABSOLUTE" height="2000" '
            'heightRelTo="ABSOLUTE" protect="0"/><hp:pos treatAsChar="0" affectLSpacing="0" flowWithText="1" '
            'allowOverlap="0" holdAnchorAndSO="0" vertRelTo="PARA" horzRelTo="COLUMN" vertAlign="TOP" horzAlign="LEFT" '
            'vertOffset="0" horzOffset="0"/><hp:outMargin left="283" right="283" top="283" bottom="283"/>'
            '<hp:inMargin left="510" right="510" top="141" bottom="141"/>'
            + "".join(f"<hp:tr>{row}</hp:tr>" for row in rows) + "</hp:tbl>")


def click_here(id: str, name: str, direction: str = "", dirty: str = "0", editable: str = "1") -> str:
    return (f'<hp:ctrl><hp:fieldBegin id="{id}" type="CLICK_HERE" name="{name}" editable="{editable}" dirty="{dirty}" zorder="-1" '
            f'fieldid="627272811"><hp:parameters cnt="3" name=""><hp:integerParam name="Prop">9</hp:integerParam>'
            f'<hp:stringParam name="Command">Clickhere:set:0:Direction:wstring:0:</hp:stringParam>'
            f'<hp:stringParam name="Direction">{direction}</hp:stringParam></hp:parameters></hp:fieldBegin></hp:ctrl>')


def field_begin(id: str, kind: str = "HYPERLINK") -> str:
    return (f'<hp:ctrl><hp:fieldBegin id="{id}" type="{kind}" name="" editable="0" dirty="0" zorder="-1" fieldid="1">'
            '<hp:parameters cnt="1" name=""><hp:stringParam name="Command">x</hp:stringParam></hp:parameters>'
            '</hp:fieldBegin></hp:ctrl>')


def memo(id: str, text: str) -> str:
    """A memo as Hancom keeps it: its text in the fieldBegin's own hp:subList."""
    return (f'<hp:ctrl><hp:fieldBegin id="{id}" type="MEMO" name="" editable="0" dirty="0" zorder="-1" fieldid="2">'
            '<hp:parameters cnt="1" name=""><hp:stringParam name="Author">검토자</hp:stringParam></hp:parameters>'
            f'{SUBLIST}{p(r(t(text)))}</hp:subList></hp:fieldBegin></hp:ctrl>')


def footnote(text: str = "각주 글") -> str:
    return (f'<hp:ctrl><hp:footNote number="1" suffixChar="41" instId="1">{SUBLIST}' + p(r(PAGE_NUMBER + t(text)))
            + "</hp:subList></hp:footNote></hp:ctrl>")


def field_end(id: str) -> str:
    return f'<hp:ctrl><hp:fieldEnd beginIDRef="{id}" fieldid="627272811"/></hp:ctrl>'


def pic(item: str = "image1", width: int = 7200, height: int = 3600, caption: str = "") -> str:
    return (f'<hp:pic id="5" zOrder="1" numberingType="PICTURE" textWrap="TOP_AND_BOTTOM" textFlow="BOTH_SIDES" lock="0" '
            f'dropcapstyle="None" href="" groupLevel="0" instid="5" reverse="0"><hp:offset x="0" y="0"/>'
            f'<hp:orgSz width="{width}" height="{height}"/><hp:curSz width="{width}" height="{height}"/>'
            '<hp:flip horizontal="0" vertical="0"/><hp:rotationInfo angle="0" centerX="0" centerY="0" rotateimage="1"/>'
            '<hp:renderingInfo><hc:transMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/>'
            '<hc:scaMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/><hc:rotMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/>'
            f'</hp:renderingInfo><hp:imgRect><hc:pt0 x="0" y="0"/><hc:pt1 x="{width}" y="0"/>'
            f'<hc:pt2 x="{width}" y="{height}"/><hc:pt3 x="0" y="{height}"/></hp:imgRect>'
            f'<hp:imgClip left="0" right="{width}" top="0" bottom="{height}"/><hp:inMargin left="0" right="0" top="0" bottom="0"/>'
            f'<hp:imgDim dimwidth="{width}" dimheight="{height}"/>'
            f'<hc:img binaryItemIDRef="{item}" bright="0" contrast="0" effect="REAL_PIC" alpha="0"/>'
            '<hp:sz width="7200" widthRelTo="ABSOLUTE" height="3600" heightRelTo="ABSOLUTE" protect="0"/>'
            '<hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" '
            'vertRelTo="PARA" horzRelTo="COLUMN" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
            + (f'<hp:caption side="BOTTOM" fullSz="0" width="8504" gap="850" lastWidth="7200">{SUBLIST}{caption}'
               '</hp:subList></hp:caption>' if caption else "") + "</hp:pic>")


def png(size=(2, 2), kind="PNG") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, kind)
    return buffer.getvalue()


def hashed(data: bytes, extension: str) -> str:
    return f"{hashlib.sha256(data).hexdigest()[:16]}.{extension}"


def page_html(result: Imported) -> str:
    return f'<!doctype html><html><head><title>t</title></head><body data-page="{result.page}" data-look="{result.look}">\n{result.html}\n</body></html>'


def imported(data: bytes, media_dir: str = "media") -> tuple[Package, Imported]:
    """The import of *data*, after the checks every import must pass: it reads back, compares as
    no change with itself, and the oracle finds each address where it points and each received
    block once."""
    package = Package.open(data)
    result = import_hwpx(package, "t", media_dir=media_dir)
    document = page_html(result)
    diff = compare(document, document)
    assert (diff.changes, diff.errors, diff.locked_errors, diff.locked_edited) == ([], [], [], set())
    oracle(package, read_content(document), result)
    return package, result


# The oracle: written apart from the importer, over the read-back model and lxml's own walk.

def local(element) -> str:
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


def kids(element) -> list:
    return [child for child in element if isinstance(child.tag, str)]


def resolve(package: Package, src: str) -> list:
    address = parse_address(src, package.main)
    element = element_at(package.xml(address.part), address.path)
    if address.last is None:
        return [element]
    siblings = kids(element.getparent())
    return siblings[address.path[-1]:address.last + 1]


def text_of(t_element) -> str:
    """An hp:t's text as a span shows it: tabs, line breaks and no-break spaces in place, any
    other mark left out (it is a locked item), a line feed in the text a space."""
    def clean(value):
        return (value or "").replace("\r", " ").replace("\n", " ")

    out = [clean(t_element.text)]
    for child in t_element:
        out.append({"tab": "\t", "lineBreak": "\n", "nbSpace": "\u00a0"}.get(local(child), ""))
        out.append(clean(child.tail))
    return "".join(out)


def only(ctrl, name: str):
    inner = kids(ctrl) if local(ctrl) == "ctrl" else []
    return inner[0] if len(inner) == 1 and local(inner[0]) == name else None


def story_ctrl(ctrl) -> bool:
    inner = kids(ctrl)
    return local(ctrl) == "ctrl" and bool(inner) and all(local(child) in ("header", "footer") for child in inner)


def table_only(paragraph) -> bool:
    """A paragraph holding tables and nothing shown besides them."""
    if paragraph.get("pageBreak") == "1" or paragraph.get("columnBreak") == "1":
        return False
    tables = 0
    for child in kids(paragraph):
        if local(child) == "linesegarray":
            continue
        if local(child) != "run":
            return False
        for inner in kids(child):
            if local(inner) == "tbl":
                tables += 1
            elif local(inner) == "t" and not text_of(inner) and not kids(inner):
                continue
            elif not story_ctrl(inner):
                return False
    return tables > 0


def spanned(value) -> int:
    try:
        return min(9999, max(1, int(value)))
    except (TypeError, ValueError):
        return 1


def rewritten(data: bytes, name: str, change) -> bytes:
    """*data* with the entry *name* holding change(its bytes), every entry kept in order."""
    import zipfile

    from tests.received import entries

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for entry, (info, payload) in entries(data).items():
            archive.writestr(info, change(payload) if entry == name else payload)
    return buffer.getvalue()


def note_numbers(package: Package) -> dict:
    """Each footnote's and endnote's number in document order, restarted where a section's
    numbering is ON_SECTION, from its newNum."""
    numbers, counters = {}, {"footNote": 0, "endNote": 0}
    for at, part in enumerate(package.sections):
        root = package.xml(part)
        section = next(root.iter(f"{{{HP}}}secPr"), None)
        for kind in counters:
            numbering = section.find(f"{{{HP}}}{kind}Pr/{{{HP}}}numbering") if section is not None else None
            if numbering is not None and (at == 0 or numbering.get("type") == "ON_SECTION"):
                counters[kind] = int(numbering.get("newNum", "1")) - 1
        for note in root.iter(f"{{{HP}}}footNote", f"{{{HP}}}endNote"):
            counters[local(note)] += 1
            numbers[note] = str(counters[local(note)])
    return numbers


def shows(element, numbers: dict, tables: bool = True) -> str:
    """What a locked item over *element* shows, read with lxml: text, a note's number, an
    automatic number, a script, a caption or textart's text, a memo's text; never a header,
    settings, a field's parameters or a hidden comment. Line breaks and tabs read as spaces."""
    name = local(element)
    if name in ("header", "footer", "linesegarray", "secPr", "parameters", "fieldEnd", "hiddenComment") or (
            not tables and name == "tbl"):
        return ""
    if name == "t":
        out = [(element.text or "")]
        for child in element:
            out.append({"tab": " ", "lineBreak": " ", "nbSpace": "\u00a0", "fwSpace": "\u3000",
                        "hyphen": "\u00ad"}.get(local(child), ""))
            out.append(child.tail or "")
        return "".join(out).replace("\r", " ").replace("\n", " ")
    if name in ("fwSpace", "hyphen"):
        return {"fwSpace": "\u3000", "hyphen": "\u00ad"}[name]
    if name in ("footNote", "endNote"):
        return numbers[element]
    if name == "autoNum":
        return element.get("num", "")
    if name == "script":
        return element.text or ""
    if name in ("btn", "radioBtn", "checkBtn"):
        return element.get("caption", "")
    if name == "fieldBegin" and element.get("type") != "MEMO":
        return ""
    own = element.get("text", "") if name == "textart" else ""
    if name == "pic":
        children = [child for child in kids(element) if local(child) == "caption"]
    else:
        children = kids(element)
    return own + "".join(shows(child, numbers, tables) for child in children)


def same_text(actual: str, expected: str) -> bool:
    """Locked text against the lxml read, pictures' labels left out and spaces folded (the
    importer puts a line break between paragraphs where the read joins them)."""
    actual = re.sub(r"picture \([^)]*\)", "", actual)
    return re.sub(r"\s+", "", actual) == re.sub(r"\s+", "", expected)


def oracle(package: Package, content, result: Imported) -> None:
    numbers = note_numbers(package)
    blocks_seen: list[str] = []
    items_seen: list[str] = []
    inners = {html.unescape(src): inner for src, inner in
              re.findall(r'<p data-src="([^"]*)"(?: style="[^"]*")?>(.*?)</p>', result.html)}

    def paragraph(para: Para) -> None:
        element = resolve(package, para.src)[0]
        assert local(element) == "p", para.src
        address = parse_address(para.src, package.main)
        slots = [(run, child) for run in kids(element) if local(run) == "run" for child in kids(run)]
        consumed: set = set()
        texts: dict[str, list[str]] = {}
        own: set[str] = set()
        for item in para.items:
            if isinstance(item, (Locked, Field)):
                items_seen.append(item.src)
                own.add(item.src)
                found = parse_address(item.src, package.main)
                assert found.part == address.part and found.path[:len(address.path)] == address.path, item.src
                assert len(found.path) - len(address.path) in (1, 2, 3) or (
                    isinstance(item, Locked) and item.src == para.src
                    and (element.get("pageBreak") == "1" or element.get("columnBreak") == "1")), item.src
                target = resolve(package, item.src)[0]
            if isinstance(item, Locked) and item.src != para.src:
                begin = only(target, "fieldBegin")
                if begin is not None and begin.get("type") == "CLICK_HERE":
                    at = next(k for k, (_, child) in enumerate(slots) if child is target)
                    end = next((k for k in range(at + 1, len(slots))
                                if only(slots[k][1], "fieldEnd") is not None
                                and only(slots[k][1], "fieldEnd").get("beginIDRef") == begin.get("id")), None)
                    whole = end is not None and all(
                        local(child) == "t" and all(local(m) == "nbSpace" for m in kids(child))
                        for _, child in slots[at + 1:end])
                    if whole and begin.get("editable") == "0":
                        consumed.update(id(child) for _, child in slots[at + 1:end + 1])
                        expected = "".join(text_of(child) for _, child in slots[at + 1:end])
                    else:
                        expected = begin.get("name", "")
                elif local(target) == "tbl":
                    expected = ""  # a table's place; the table is its own block
                else:
                    expected = shows(target, numbers)
                assert same_text(locked_text(item), expected), (item.src, locked_text(item), expected)
            if isinstance(item, Field) and item.kind == "text":
                begin = only(target, "fieldBegin")
                assert begin is not None and begin.get("type") == "CLICK_HERE", item.src
                at = next(k for k, (_, child) in enumerate(slots) if child is target)
                end = next(k for k in range(at + 1, len(slots))
                           if only(slots[k][1], "fieldEnd") is not None
                           and only(slots[k][1], "fieldEnd").get("beginIDRef") == begin.get("id"))
                between = [child for _, child in slots[at + 1:end]]
                assert all(local(child) == "t" for child in between), item.src
                direction = begin.find(f".//{{{HP}}}stringParam[@name='Direction']")
                prompt = direction.text or "" if direction is not None else ""
                text = "".join(text_of(child) for child in between)
                # Between an empty field's begin and end Hancom saves its 안내문 (dirty="0").
                assert item.value == ("" if begin.get("dirty") != "1" and text == prompt else text)
                assert item.name == begin.get("name", "")
                assert item.placeholder == prompt
                consumed.update(id(child) for _, child in slots[at + 1:end + 1])
            elif isinstance(item, Field):
                assert local(target) == "checkBtn", item.src
                assert item.value == (target.get("value") == "CHECKED")
                assert item.name == (target.get("caption") or target.get("name") or "")
            elif isinstance(item, Piece):
                assert item.run is not None and item.run.startswith(para.src + "/")
                piece = item.item
                texts.setdefault(item.run, []).append(
                    piece.text if isinstance(piece, Text) else "\t" if isinstance(piece, Tab) else "\n")
        for run, parts in texts.items():
            runs = resolve(package, run)
            assert {local(element) for element in runs} == {"run"}, run
            assert len({element.get("charPrIDRef") for element in runs}) == 1, f"{run} joins runs that look different"
            expected = "".join(text_of(child) for element in runs for child in kids(element)
                               if local(child) == "t" and id(child) not in consumed)
            assert "".join(parts) == expected, run
        # Every run child and mark is shown somewhere, and a paragraph's break.
        if element.get("pageBreak") == "1" or element.get("columnBreak") == "1":
            assert para.src in own, f"{para.src}'s break is not shown"
        for index, child in enumerate(kids(element)):
            if local(child) == "linesegarray":
                continue
            if local(child) != "run":
                assert f"{para.src}/{index}" in own, f"{para.src}/{index} is not shown"
                continue
            for k, inner in enumerate(kids(child)):
                src = f"{para.src}/{index}/{k}"
                if id(inner) in consumed or story_ctrl(inner):
                    continue
                if local(inner) == "t":
                    for m, mark in enumerate(kids(inner)):
                        if local(mark) not in ("tab", "lineBreak", "nbSpace"):
                            assert f"{src}/{m}" in own, f"{src}/{m} is not shown"
                else:
                    assert src in own, f"{src} is not shown"
        # Each run with something unconsumed is in exactly one span; a run all consumed in none.
        named: list[int] = []
        for value in re.findall(r'data-run="([^"]*)"', inners[para.src]):
            found = parse_address(html.unescape(value), package.main)
            assert found.path[:-1] == address.path, value
            named.extend(range(found.path[-1], (found.last or found.path[-1]) + 1))
        wanted = [index for index, child in enumerate(kids(element)) if local(child) == "run"
                  and (not kids(child) or any(id(inner) not in consumed for inner in kids(child)))]
        assert named == wanted, f"{para.src} names runs {named}, not {wanted}"

    def blocks(items) -> None:
        for block in items:
            blocks_seen.append(block.src)
            if isinstance(block, Locked):
                element = resolve(package, block.src)[0]
                assert local(element) == "p" and block.kind == "tracked change"
                assert same_text(locked_text(block), shows(element, numbers, tables=False)), block.src
                assert any(local(mark) in TRACKED for run in kids(element) if local(run) == "run"
                           for child in kids(run) if local(child) == "t" for mark in kids(child))
            elif isinstance(block, TableBlock):
                assert [local(e) for e in resolve(package, block.src)] == ["tbl"]
                for row in block.rows:
                    blocks_seen.append(row.src)
                    assert [local(e) for e in resolve(package, row.src)] == ["tr"]
                    for one in row.cells:
                        blocks_seen.append(one.src)
                        element = resolve(package, one.src)[0]
                        assert local(element) == "tc"
                        span = element.find(f"{{{HP}}}cellSpan")
                        assert one.span == tuple(
                            spanned(span.get(name) if span is not None else None) for name in ("colSpan", "rowSpan"))
                        blocks(one.blocks)
            else:
                paragraph(block)

    stories = []
    for name in ("header", "footer"):
        found = getattr(content, name)
        if found is not None:
            element = resolve(package, found.src)[0]
            assert local(element) == name and element.get("applyPageType") in ("BOTH", "ODD")
            blocks_seen.append(found.src)
            stories.append(element)
        if found is not None:
            blocks(found.blocks)
    blocks(content.body.blocks)
    assert len(blocks_seen) == len(set(blocks_seen)), "a block address is written twice"
    assert len(items_seen) == len(set(items_seen)), "an item address is written twice"

    # Every received paragraph, table, row and cell once, by lxml's own walk.
    expected, optional = set(), set()

    def walk_paragraph(element) -> None:
        (optional if table_only(element) else expected).add(element)
        for run in kids(element):
            for inner in kids(run) if local(run) == "run" else []:
                if local(inner) == "tbl":
                    expected.add(inner)
                    for row in kids(inner):
                        if local(row) == "tr":
                            expected.add(row)
                            for one in kids(row):
                                if local(one) == "tc":
                                    expected.add(one)
                                    for sub in kids(one):
                                        if local(sub) == "subList":
                                            for inner_p in kids(sub):
                                                if local(inner_p) == "p":
                                                    walk_paragraph(inner_p)

    for part in package.sections:
        for element in kids(package.xml(part)):
            if local(element) == "p":
                walk_paragraph(element)
    for element in stories:
        for sub in kids(element):
            for inner_p in kids(sub) if local(sub) == "subList" else []:
                walk_paragraph(inner_p)
    found = set()
    for src in blocks_seen:
        address = parse_address(src, package.main)
        element = element_at(package.xml(address.part), address.path)
        if local(element) in ("p", "tbl", "tr", "tc"):
            found.add(element)
    assert expected <= found <= expected | optional


def body_of(result: Imported) -> list[str]:
    return [line for line in result.html.split("\n") if not line.startswith(("<header", "<footer"))]


def fields(result: Imported) -> list:
    content = read_content(page_html(result))
    out = []

    def walk(blocks):
        for block in blocks:
            if isinstance(block, Para):
                out.extend(item for item in block.items if isinstance(item, Field))
            elif isinstance(block, TableBlock):
                for row in block.rows:
                    for one in row.cells:
                        walk(one.blocks)

    walk(content.body.blocks)
    return out


def locked_kinds(result: Imported) -> list[str]:
    return re.findall(r'data-locked="([^"]*)"', result.html)


# The brief's tests.

def test_the_first_paragraph_keeps_its_section_settings_locked():
    """Catches: hp:secPr or the column control shown as text or left out, a run holding controls
    split into spans, the page read in the wrong unit or without the header and footer areas."""
    _, result = imported(hangul_hwpx(p(r(SECT_PR + COLPR + t("제목")))))
    assert result.html == (
        '<p data-src="/0"><span data-run="/0/0">'
        '<span data-src="/0/0/0" data-locked="section settings"></span>'
        '<span data-src="/0/0/1" data-locked="section settings"></span>제목</span></p>')
    assert result.page == "210.0 297.0 35.0 30.0 30.0 30.0 20.0 15.0"
    assert result.report == ["1 paragraph; locked: 2 section settings"]


def header_with(definitions: str, count: int) -> str:
    start, end = HEADER.index('<hh:charProperties'), HEADER.index('</hh:charProperties>')
    return HEADER[:start] + f'<hh:charProperties itemCnt="{count}">' + definitions + HEADER[end:]


def test_runs_take_their_look_from_the_place_their_id_names():
    """Catches: a charPr found by its id attribute instead of its place, a look outside the
    vocabulary (italic, underline, size, superscript) left out, runs of one charPrIDRef not
    grouped or runs of two grouped."""
    fancy = (_char_pr(9, "#0000FF", False).replace("<hh:underline type=\"NONE\"", "<hh:italic/><hh:underline type=\"BOTTOM\"")
             .replace('height="1000"', 'height="1400"').replace("<hh:outline", "<hh:supscript/><hh:outline"))
    header = header_with(_char_pr(2, "#FF0000", False) + _char_pr(0, "#000000", False) + _char_pr(1, "#000000", True)
                         + fancy, 4)
    body = p(r(t("빨강"), "0"), r(t("도"), "0"), r(t("보통"), "1"), r(t("굵게"), "2"), r(t("x"), "3"), r(t("?"), "7"),
             para="0")
    _, result = imported(hangul_hwpx(body, header=header))
    assert result.html == (
        '<p data-src="/0"><span data-run="/0/0-1" style="color: #FF0000">빨강도</span>'
        '<span data-run="/0/2">보통</span><span data-run="/0/3" style="font-weight: 700">굵게</span>'
        '<span data-run="/0/4" style="font-style: italic; text-decoration: underline; color: #0000FF; font-size: 14pt; '
        'vertical-align: super">x</span><span data-run="/0/5">?</span></p>')


def struck_char_pr(id: int, strike: str = "SOLID", shade: str = "#FFFF00") -> str:
    """A charPr as Hangul writes a struck and shaded one."""
    return (_char_pr(id, "#000000", False).replace('shadeColor="none"', f'shadeColor="{shade}"')
            .replace('<hh:strikeout shape="NONE"', f'<hh:strikeout shape="{strike}"'))


def test_struck_and_shaded_runs_show_as_hangul_draws_them():
    """Task 14b. Catches: hh:strikeout read as plain text, or its NONE shape read as struck; a
    shape of the 3D family (Hangul 9.1 writes shape="3D" on every unstruck character shape) or
    an unknown one read as struck, or a wave strike read as none (only python-hwpx's line shapes
    strike); the shadeColor not drawn as the run's ground, or its "none" drawn as one."""
    header = header_with(_char_pr(0, "#000000", False) + struck_char_pr(1) + struck_char_pr(2, "DOT", "none")
                         + struck_char_pr(3, "NONE", "#D9E2F3") + struck_char_pr(4, "3D", "none")
                         + struck_char_pr(5, "WAVE", "none") + struck_char_pr(6, "THICKREV3D", "none")
                         + struck_char_pr(7, "ODD", "none"), 8)
    _, result = imported(hangul_hwpx(p(r(t("보통"), "0"), r(t("취소"), "1"), r(t("점선"), "2"), r(t("음영"), "3"),
                                       r(t("입체"), "4"), r(t("물결"), "5"), r(t("두꺼운"), "6"), r(t("모름"), "7")),
                                     header=header))
    assert result.html == (
        '<p data-src="/0"><span data-run="/0/0">보통</span>'
        '<span data-run="/0/1" style="text-decoration: line-through; background-color: #FFFF00">취소</span>'
        '<span data-run="/0/2" style="text-decoration: line-through">점선</span>'
        '<span data-run="/0/3" style="background-color: #D9E2F3">음영</span><span data-run="/0/4">입체</span>'
        '<span data-run="/0/5" style="text-decoration: line-through">물결</span><span data-run="/0/6">두꺼운</span>'
        '<span data-run="/0/7">모름</span></p>')


def test_text_controls_and_escapes():
    """Catches: hp:t read without its children's tails, a line break, tab or no-break space lost
    or made a locked item, text not escaped, a fixed-width space dropped or shown as text the
    export could write."""
    text = 'a&lt;b &amp; "c"<hp:lineBreak/>d<hp:tab width="4000" leader="0" type="1"/>e<hp:nbSpace/>f'
    _, result = imported(hangul_hwpx(p(r(t(text))) + p(r(t(text + "<hp:fwSpace/>g")))))
    shown = 'a&lt;b &amp; "c"<br>d<span data-tab></span>e\u00a0f'
    assert body_of(result) == [
        f'<p data-src="/0"><span data-run="/0/0">{shown}</span></p>',
        f'<p data-src="/1"><span data-run="/1/0">{shown}'
        '<span data-src="/1/0/0/3" data-locked="mark">\u3000</span>g</span></p>']


def test_tables_stand_after_their_paragraph():
    """Catches: a paragraph holding only a table written as an empty block, cells placed in
    written order instead of by hp:cellAddr, spans left out, a paragraph with text beside a
    table losing the table's place."""
    rows = [cell(2, 0, p(r(t("다")))) + cell(0, 0, p(r(t("가"))), rowspan=2) + cell(1, 0, p(r(t("나")))),
            cell(1, 1, p(r(t("라")))) + cell(2, 1, p(r(t("마"))))]
    grid = tbl(rows, 3)
    _, result = imported(hangul_hwpx(p(r(grid + "<hp:t/>")) + p(r(t("표 1") + grid))))
    assert result.html.startswith('<table data-src="/0/0/0"><tr data-src="/0/0/0/4">')
    first = result.html[:result.html.index("</table>")]
    assert re.findall(r'<td data-src="([^"]*)"([^>]*)>', first) == [
        ("/0/0/0/4/1", ' rowspan="2"'), ("/0/0/0/4/2", ""), ("/0/0/0/4/0", ""), ("/0/0/0/5/0", ""), ("/0/0/0/5/1", "")]
    lines = [line for line in result.html.split("\n") if line.startswith(("<p data-src=\"/1\"", "<table data-src=\"/1"))]
    assert lines[0] == ('<p data-src="/1"><span data-run="/1/0">표 1'
                        '<span data-src="/1/0/1" data-locked="table"></span></span></p>')
    assert lines[1].startswith('<table data-src="/1/0/1"><tr data-src="/1/0/1/4"><td data-src="/1/0/1/4/1" rowspan="2">'
                               '<p data-src="/1/0/1/4/1/0/0">')
    assert result.report == ["11 paragraphs, 2 tables of 10 cells; locked: 1 table"]


def test_click_here_fields_and_checkboxes():
    """Catches: a 누름틀's value, name or Direction lost, its text also shown as a span, an empty
    one dropped, a checkbox's state or caption misread."""
    box = ('<hp:checkBtn caption="동의" value="CHECKED" name="agree" foreColor="#000000" backColor="#FFFFFF" '
           'groupName="" tabStop="1" editable="1" tabOrder="1" enabled="1" borderTypeIDRef="0" drawFrame="1" '
           'printable="1" command="" triState="0" backStyle="TRANSPARENT"><hp:formCharPr charPrIDRef="0" '
           'followContext="0" autoSz="0" wordWrap="0"/></hp:checkBtn>')
    body = p(r(t("성명: ") + click_here("1", "성명") + t("홍길동") + field_end("1")),
             r(click_here("2", "이름칸", "이름") + field_end("2") + box),
             r(field_end("3") + click_here("3", "뒤") + t("값") + field_end("3")))
    _, result = imported(hangul_hwpx(body))
    assert [(f.src, f.kind, f.value, f.name, f.placeholder) for f in fields(result)] == [
        ("/0/0/1", "text", "홍길동", "성명", ""), ("/0/1/0", "text", "", "이름칸", "이름"),
        ("/0/1/2", "checkbox", True, "동의", ""), ("/0/2/1", "text", "값", "뒤", "")]
    assert "홍길동</span></span>" in result.html and result.html.count("홍길동") == 1


def test_a_tracked_change_locks_its_paragraph():
    """Catches: a paragraph with a Hangul tracked change left editable (its deleted text sits in
    the same hp:t), its text lost, a change inside a table's cell locking the paragraph holding
    the table."""
    change = t('보존<hp:insertBegin Id="1" TcId="1" paraend="0"/>새 글<hp:insertEnd Id="1" TcId="1" paraend="0"/>'
               '<hp:deleteBegin Id="2" TcId="2" paraend="0"/>지운 글<hp:deleteEnd Id="2" TcId="2" paraend="0"/>')
    inner = tbl([cell(0, 0, p(r(change)))], 1)
    _, result = imported(hangul_hwpx(p(r(change)) + p(r(t("표") + inner))))
    lines = body_of(result)
    assert lines[0] == '<p data-src="/0" data-locked="tracked change">보존새 글지운 글</p>'
    assert lines[1].startswith('<p data-src="/1"><span data-run="/1/0">표')
    assert '<p data-src="/1/0/1/4/0/0/0" data-locked="tracked change">보존새 글지운 글</p>' in lines[2]


def test_pictures_are_extracted():
    """Catches: a picture's bytes named after the zip, its size not read from hp:curSz, the media
    folder prefix not passed through, the same picture written twice."""
    image = png()
    body = p(r(t("앞") + pic() + pic()))
    _, result = imported(hangul_hwpx(body, media={"image1.png": image}), media_dir="artifacts/a/media")
    name = hashed(image, "png")
    assert result.html == (
        '<p data-src="/0"><span data-run="/0/0">앞'
        f'<img data-src="/0/0/1" data-locked="picture" src="artifacts/a/media/{name}" style="width: 72pt; height: 36pt">'
        f'<img data-src="/0/0/2" data-locked="picture" src="artifacts/a/media/{name}" style="width: 72pt; height: 36pt">'
        '</span></p>')
    assert result.media == {name: image}
    assert result.report[0] == "1 paragraph, 2 pictures"


def test_a_picture_with_no_current_size_takes_its_size_then_its_original_size():
    """Catches: a picture whose hp:curSz is 0 by 0 (python-hwpx's .hwp conversion writes every
    picture so) drawn at 0 x 0 and gone from the page; one with neither curSz nor sz drawn so
    when its hp:orgSz is known."""
    image = png()
    zero = pic().replace('<hp:curSz width="7200" height="3600"/>', '<hp:curSz width="0" height="0"/>') \
        .replace('<hp:sz width="7200"', '<hp:sz width="5669"').replace('height="3600" heightRelTo', 'height="2835" heightRelTo')
    bare = pic(width=4000, height=2000).replace('<hp:curSz width="4000" height="2000"/>', "") \
        .replace('<hp:sz width="7200" widthRelTo="ABSOLUTE" height="3600" heightRelTo="ABSOLUTE" protect="0"/>', "")
    _, result = imported(hangul_hwpx(p(r(zero + bare)), media={"image1.png": image}))
    sizes = re.findall(r'style="([^"]*)"', result.html)
    assert sizes == ["width: 56.69pt; height: 28.35pt", "width: 40pt; height: 20pt"]


def test_header_and_footer_come_from_the_first_section():
    """Catches: a header shown from a later section or an EVEN one, its control shown in the body,
    the page number not shown, the stories not counted when left out."""
    head = story("header", "BOTH", p(r(t("머리 ") + PAGE_NUMBER)))
    even = story("footer", "EVEN", p(r(t("짝수 꼬리"))))
    later = story("header", "BOTH", p(r(t("둘째 구역"))))
    _, result = imported(hangul_hwpx(p(r(SECT_PR + COLPR + head + even + t("본문"))),
                                     sections=[p(r(SECT_PR + later + t("둘째")))]))
    assert result.html.split("\n")[0] == (
        '<header data-src="/0/0/2/0"><p data-src="/0/0/2/0/0/0">'
        '<span data-run="/0/0/2/0/0/0/0">머리 <span data-src="/0/0/2/0/0/0/0/1" data-locked="field">1</span></span>'
        '</p></header>')
    assert "<footer" not in result.html and "짝수" not in result.html and "둘째 구역" not in result.html
    assert '<p data-src="Contents/section1.xml#/0">' in result.html
    assert result.report[-1] == "kept as received and not shown: 1 header, 1 footer"


def test_landscape_pages_turn():
    """Catches: NARROWLY read as portrait, the swap applied to the margins."""
    turned = SECT_PR.replace('landscape="WIDELY"', 'landscape="NARROWLY"')
    _, result = imported(hangul_hwpx(p(r(turned + t("x")))))
    assert result.page == "297.0 210.0 35.0 30.0 30.0 30.0 20.0 15.0"


# More shapes Hangul writes, and odd ones.

def test_a_footer_of_odd_pages_stands_in_for_both():
    """Catches: only BOTH looked for, so a document whose footer is ODD shows none; an ODD
    header written before a BOTH one shown in its place."""
    odd = story("footer", "ODD", p(r(t("홀수"))))
    heads = story("header", "ODD", p(r(t("홀수 머리")))) + story("header", "BOTH", p(r(t("양쪽 머리"))))
    _, result = imported(hangul_hwpx(p(r(SECT_PR + odd + heads + t("본문")))))
    assert "양쪽 머리" in result.html.split("\n")[0] and "홀수 머리" not in result.html
    assert result.html.endswith('<footer data-src="/0/0/1/0"><p data-src="/0/0/1/0/0/0">'
                                '<span data-run="/0/0/1/0/0/0/0">홀수</span></p></footer>')


def test_other_fields_are_empty_items_around_editable_text():
    """Catches: a hyperlink's or memo's text locked, a field's begin or end shown as text, a
    field end with no begin dropping the text after it."""
    body = p(r(field_begin("7") + t("링크 글") + field_end("7") + t(" 뒤")), r(field_end("99") + t("남은 글")))
    _, result = imported(hangul_hwpx(body))
    assert result.html == (
        '<p data-src="/0"><span data-run="/0/0"><span data-src="/0/0/0" data-locked="field">'
        '</span>링크 글<span data-src="/0/0/2" data-locked="field"></span> 뒤</span><span data-run="/0/1">'
        '<span data-src="/0/1/0" data-locked="field"></span>남은 글</span></p>')


def test_a_click_here_field_across_runs_keeps_the_runs_around_it():
    """Catches: a 누름틀 whose text is in a run of its own (another look) losing that text, the run
    after its end dropped, the runs inside it shown again."""
    body = p(r(t("앞") + click_here("1", "이름")), r(t("가"), "1"), r(t("나"), "1"), r(field_end("1") + t("뒤")))
    _, result = imported(hangul_hwpx(body))
    assert result.html == (
        '<p data-src="/0"><span data-run="/0/0">앞'
        '<span data-src="/0/0/1" data-field="text" data-name="이름">가나</span></span>'
        '<span data-run="/0/3">뒤</span></p>')


@pytest.mark.parametrize("body", [
    p(r(click_here("1", "a") + t("넘어가는"))) + p(r(t("값") + field_end("1") + t("뒤"))),
    p(r(click_here("1", "a") + t("끝 없는") + t("더"))) + p(r(t("다음 문단"))),
    p(r(click_here("1", "a") + t("그림") + pic("none") + t("뒤") + field_end("1"))),
    p(r(field_end("1") + t("앞") + click_here("1", "a") + t("값"))),
    p(r(click_here("1", "a") + t("<hp:fwSpace/>") + field_end("1"))),
], ids=["end in the next paragraph", "no end", "a picture inside", "end before begin", "a mark inside"])
def test_a_click_here_field_the_export_cannot_fill_is_locked(body):
    """Catches: a 누름틀 whose end is elsewhere or whose content is not plain text made a fill-in
    field (the export would replace what it holds), or the text after it blanked."""
    _, result = imported(hangul_hwpx(body))
    assert [f for f in fields(result) if f.kind == "text"] == []
    assert re.search(r'data-src="/0/0/\d+" data-locked="field">a</span>', result.html), "the begin shows its name"
    for word in ("넘어가는", "값", "뒤", "끝 없는", "더", "다음 문단", "그림", "앞"):
        if word in body:
            assert word in result.html


def test_notes_equations_shapes_and_controls_are_locked_showing_what_they_show():
    """Catches: a footnote's text shown in the body or its number lost, an equation without its
    script, a text box's text dropped, an unknown control dropped, a ctrl holding two controls
    losing the second."""
    note = (f'<hp:ctrl><hp:footNote number="1" suffixChar="41" instId="1">{SUBLIST}'
            + p(r(PAGE_NUMBER + t("각주 글"))) + "</hp:subList></hp:footNote></hp:ctrl>")
    end_note = (f'<hp:ctrl><hp:endNote number="1" suffixChar="41" instId="2">{SUBLIST}'
                + p(r(t("미주 글"))) + "</hp:subList></hp:endNote></hp:ctrl>")
    equation = ('<hp:equation id="3" zOrder="0" numberingType="EQUATION" version="Equation Version 60" baseLine="85" '
                'textColor="#000000" baseUnit="1000" lineMode="CHAR" font="HYhwpEQ"><hp:sz width="1" height="1"/>'
                '<hp:script>a over b</hp:script></hp:equation>')
    box = (f'<hp:rect id="4" zOrder="2" ratio="0"><hp:drawText lastWidth="100" name="" editable="0">{SUBLIST}'
           + p(r(t("상자 글"))) + "</hp:subList></hp:drawText></hp:rect>")
    shape = '<hp:ellipse id="5" zOrder="3"/>'
    two = '<hp:ctrl><hp:bookmark name="b"/><hp:indexmark><hp:firstKey>x</hp:firstKey></hp:indexmark></hp:ctrl>'
    odd = '<hp:ctrl><hp:newNum num="1" numType="PAGE"/></hp:ctrl><hp:ole id="6"/><hp:btn caption="누름"/><hp:zzz/>'
    body = p(r(t("본문") + note + end_note + equation + box + shape + two + odd))
    _, result = imported(hangul_hwpx(body))
    assert result.html == (
        '<p data-src="/0"><span data-run="/0/0">본문'
        '<span data-src="/0/0/1" data-locked="footnote">1</span><span data-src="/0/0/2" data-locked="endnote">1</span>'
        '<span data-src="/0/0/3" data-locked="equation">a over b</span>'
        '<span data-src="/0/0/4" data-locked="text box">상자 글</span><span data-src="/0/0/5" data-locked="drawing"></span>'
        '<span data-src="/0/0/6" data-locked="bookmark"></span><span data-src="/0/0/7" data-locked="mark"></span>'
        '<span data-src="/0/0/8" data-locked="OLE object"></span><span data-src="/0/0/9" data-locked="form control">누름'
        '</span><span data-src="/0/0/10" data-locked="mark"></span></span></p>')
    assert "각주 글" not in result.html and "미주 글" not in result.html


def test_paragraph_children_other_than_runs_are_locked():
    """Catches: an element beside the runs (not the line cache) dropped silently."""
    body = p(r(t("a")), '<hp:unknown><hp:t>b</hp:t></hp:unknown>')
    _, result = imported(hangul_hwpx(body))
    assert '<span data-src="/0/1" data-locked="mark">b</span>' in result.html


def test_nested_tables_and_cells_out_of_order():
    """Catches: a table in a cell left out or written outside its cell, cells written in file
    order instead of hp:cellAddr's, a cell with a repeated or missing address dropped."""
    inner = tbl([cell(0, 0, p(r(t("안")))) + cell(1, 0, p(r(t("쪽"))))], 2)
    outer = tbl([cell(1, 0, p(r(t("둘")))) + cell(0, 0, p(r(t("하나")) + r(inner))),
                 cell(0, 1, p(r(t("셋"))), colspan=2) + cell(0, 1, p(r(t("같은 자리")))),
                 '<hp:tc><hp:subList>' + p(r(t("주소 없음"))) + "</hp:subList></hp:tc>"], 2)
    _, result = imported(hangul_hwpx(p(r(outer))))
    assert result.html.startswith('<table data-src="/0/0/0"><tr data-src="/0/0/0/4"><td data-src="/0/0/0/4/1">'
                                  '<p data-src="/0/0/0/4/1/0/0">')
    assert '<table data-src="/0/0/0/4/1/0/0/1/0">' in result.html
    for word in ("안", "쪽", "셋", "같은 자리", "주소 없음"):
        assert word in result.html
    assert '<td data-src="/0/0/0/5/0" colspan="2">' in result.html


def test_many_sections_keep_their_order_and_part():
    """Catches: only the first section read, a later section's addresses written as the main
    part's."""
    _, result = imported(hangul_hwpx(p(r(SECT_PR + t("하나"))), sections=[p(r(t("둘"))), p(r(t("셋")))]))
    assert re.findall(r'<p data-src="([^"]*)"', result.html) == [
        "/0", "Contents/section1.xml#/0", "Contents/section2.xml#/0"]


PARA_SHAPES = (
    '<hh:paraPr id="1" tabPrIDRef="0" condense="0"><hh:align horizontal="CENTER" vertical="BASELINE"/>'
    '<hp:switch><hp:case hp:required-namespace="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar"><hh:margin>'
    '<hc:intent value="-1000" unit="HWPUNIT"/><hc:left value="2000" unit="HWPUNIT"/><hc:right value="0" unit="HWPUNIT"/>'
    '<hc:prev value="500" unit="HWPUNIT"/><hc:next value="0" unit="HWPUNIT"/></hh:margin></hp:case><hp:default>'
    '<hh:margin><hc:intent value="-2000" unit="HWPUNIT"/><hc:left value="4000" unit="HWPUNIT"/></hh:margin>'
    '</hp:default></hp:switch></hh:paraPr>'
    '<hh:paraPr id="2"><hh:align horizontal="LEFT"/><hh:margin><hc:intent value="1000" unit="HWPUNIT"/>'
    '<hc:left value="40" unit="CHAR"/></hh:margin></hh:paraPr>'
    '<hh:paraPr id="3"><hh:align horizontal="DISTRIBUTE"/></hh:paraPr>')


def test_paragraph_shapes_by_place_with_hanging_indents():
    """Catches: the hp:default branch read (doubled values), a hanging indent pulling the first
    line out past the margin, a CHAR margin read as HWPUNIT, LEFT left unwritten in a justified
    document (the page would justify it), a place no shape holds given a format of its own."""
    start, end = HEADER.index("<hh:paraProperties"), HEADER.index("</hh:paraProperties>")
    shapes = HEADER[start:end].replace('itemCnt="1"', 'itemCnt="4"') + PARA_SHAPES
    header = HEADER[:start] + shapes + HEADER[end:]
    body = p(r(t("a")), para="1") + p(r(t("b")), para="2") + p(r(t("c")), para="3") + p(r(t("d")), para="9")
    _, result = imported(hangul_hwpx(body, header=header))
    assert re.findall(r'<p data-src="[^"]*"( style="[^"]*")?>', result.html) == [
        ' style="text-align: center; margin-left: 30pt; text-indent: -10pt; margin-top: 5pt"',
        ' style="text-align: left; margin-left: 2pt; text-indent: 10pt"', '', ""]


def test_old_files_keep_their_margins_doubled():
    """Catches: a margin outside hp:switch read as HWPUNIT in a file whose version.xml gives an
    xmlVersion before 1.31, where Hancom reads it doubled."""
    start, end = HEADER.index("<hh:paraProperties"), HEADER.index("</hh:paraProperties>")
    shapes = HEADER[start:end].replace('itemCnt="1"', 'itemCnt="2"') + (
        '<hh:paraPr id="1"><hh:margin><hc:left value="2000" unit="HWPUNIT"/></hh:margin></hh:paraPr>')
    data = hangul_hwpx(p(r(t("a")), para="1"), header=HEADER[:start] + shapes + HEADER[end:])
    _, new = imported(data)
    _, old = imported(rewritten(data, "version.xml", lambda b: b.replace(b'xmlVersion="1.5"', b'xmlVersion="1.2"')))
    assert 'margin-left: 20pt' in new.html and 'margin-left: 10pt' in old.html


def test_missing_linked_and_unknown_pictures_are_named_boxes():
    """Catches: a picture whose item is missing, linked or not a format a browser shows given a
    src, a caption's text dropped, a picture's bytes read twice."""
    tiff = png(kind="TIFF")
    body = p(r(pic("image1") + pic("gone") + pic("linked") + pic("image2", caption=p(r(t("그림 1"))))))
    data = hangul_hwpx(body, media={"image1.tif": tiff, "image2.png": png()})
    data = rewritten(data, "Contents/content.hpf", lambda b: b.replace(
        b'<opf:item id="settings"',
        b'<opf:item id="linked" href="C:/x/a.png" media-type="image/png" isEmbeded="0"/><opf:item id="settings"'))
    _, result = imported(data)
    assert re.findall(r'data-locked="picture">([^<]+)<', result.html) == [
        "picture (TIFF)", "picture (missing)", "picture (linked)"]
    assert re.search(r'<span data-src="/0/0/3" data-locked="picture"><img src="media/[0-9a-f]{16}\.png" '
                     r'style="width: 72pt; height: 36pt">그림 1</span>', result.html)
    assert list(result.media) == [hashed(png(), "png")]


def test_odd_values_still_read_back():
    """Catches: a charPr id that is negative or not a number indexing from the end, a height or
    colour the reader refuses, a span past what the reader takes, a page value that is not a
    number."""
    header = header_with(_char_pr(0, "red", False).replace('height="1000"', 'height="99999999"')
                         + _char_pr(1, "#12345", True).replace('height="1000"', 'height="0"'), 2)
    grid = tbl([cell(0, 0, p(r(t("넓은"))), colspan=99999, rowspan=0)], 1)
    section = SECT_PR.replace('width="59528"', 'width="abc"')
    body = p(r(section + t("a"), "0"), r(t("b"), "1"), r(t("c"), "-1"), r(t("d"), "x"), r(grid))
    _, result = imported(hangul_hwpx(body, header=header))
    # The default shape (place 0) is 4096pt, the document's size, which its runs leave out;
    # a run naming no shape is Hangul's 10pt.
    assert result.look.startswith("serif 4096 ")
    assert '<span data-run="/0/0">' in result.html
    assert 'data-locked="section settings"></span>a</span>' in result.html
    assert '<span data-run="/0/1" style="font-weight: 700; font-size: 1pt">b</span>' in result.html
    assert ('<span data-run="/0/2" style="font-size: 10pt">c</span>'
            '<span data-run="/0/3" style="font-size: 10pt">d</span>') in result.html
    assert 'colspan="9999"' in result.html and "rowspan" not in result.html
    assert result.page.startswith("210.0 297.0")


def test_a_paragraph_holding_a_table_and_a_header_control_is_left_out():
    """Catches: the header's control counted as content, so an empty paragraph is written."""
    head = story("header", "BOTH", p(r(t("머리"))))
    _, result = imported(hangul_hwpx(p(r(head + tbl([cell(0, 0, p(r(t("칸"))))], 1)))))
    assert body_of(result)[0].startswith('<table data-src="/0/0/1">')


def test_unknown_section_children_are_counted():
    """Catches: an element of the section that is not a paragraph dropped without a word."""
    _, result = imported(hangul_hwpx(p(r(t("a"))) + "<hp:odd/>"))
    assert result.report[-1] == "kept as received and not shown: 1 odd"


def test_a_file_that_is_not_hwpx_is_refused():
    from tests.received import word_docx

    with pytest.raises(ReceivedFileError, match="not a .hwpx"):
        import_hwpx(Package.open(word_docx("<w:p/>")), "t")


# Fix round 1.

def test_an_empty_click_here_field_shows_its_prompt_as_its_placeholder():
    """Important 2. Catches: the 안내문 Hancom saves between an empty 누름틀's begin and end
    (dirty="0") read as the field's value, so the field looks filled with its own prompt; a filled
    field (dirty="1") whose text happens to equal the prompt emptied."""
    body = p(r(click_here("3", "성명", "이름을 쓰세요") + t("이름을 쓰세요") + field_end("3")),
             r(click_here("4", "주소", "주소") + t("주소") + field_end("4"), "1"),
             r(click_here("5", "전화", "번호", dirty="1") + t("번호") + field_end("5")))
    _, result = imported(hangul_hwpx(body))
    assert [(f.value, f.name, f.placeholder) for f in fields(result)] == [
        ("", "성명", "이름을 쓰세요"), ("", "주소", "주소"), ("번호", "전화", "번호")]


def test_a_memo_is_a_locked_comment_showing_its_text():
    """Important 3. Catches: a memo's text, kept in its fieldBegin's hp:subList, dropped from the
    page and the report as an empty field."""
    _, result = imported(hangul_hwpx(p(r(memo("5", "REVIEWER SAYS FIX THIS") + t("anchored text") + field_end("5")))))
    assert result.html == (
        '<p data-src="/0"><span data-run="/0/0">'
        '<span data-src="/0/0/0" data-locked="comment">REVIEWER SAYS FIX THIS</span>anchored text'
        '<span data-src="/0/0/2" data-locked="comment"></span></span></p>')
    assert result.report == ["1 paragraph; locked: 2 comments"]


def test_aliased_picture_items_are_read_and_sniffed_once(monkeypatch):
    """Important 1. Catches: the picture cache keyed by manifest id, so each of many ids naming
    one BinData entry reads, sniffs and hashes it again (2,000 aliases of one 16 MiB photo: 22 s
    from 32 KB)."""
    from html_mcp_web.received import importing

    calls = []
    original = importing.image_format
    monkeypatch.setattr(importing, "image_format", lambda data: calls.append(1) or original(data))
    items = "".join(f'<opf:item id="a{i}" href="BinData/image1.png" media-type="image/png" isEmbeded="1"/>'
                    for i in range(50)).encode()
    data = rewritten(hangul_hwpx(p(r("".join(pic(f"a{i}") for i in range(50)))), media={"image1.png": png()}),
                     "Contents/content.hpf", lambda b: b.replace(b'<opf:item id="settings"', items + b'<opf:item id="settings"'))
    _, result = imported(data)
    assert result.report[0] == "1 paragraph, 50 pictures" and len(calls) == 1


def test_a_click_here_field_the_owner_cannot_edit_is_locked_whole():
    """Minor 2. Catches: a 누름틀 with editable="0" (not fillable in a protected form) made a
    fill-in field, or its text shown again as an editable span."""
    body = p(r(t("앞") + click_here("1", "잠금", editable="0") + t("고정 값") + field_end("1") + t("뒤")))
    _, result = imported(hangul_hwpx(body))
    assert fields(result) == []
    assert result.html == (
        '<p data-src="/0"><span data-run="/0/0">앞'
        '<span data-src="/0/0/1" data-locked="field">고정 값</span>뒤</span></p>')


def test_paragraph_breaks_textart_and_hidden_comments_are_items():
    """Minors 3, 4, 5. Catches: a paragraph's pageBreak or columnBreak neither shown nor kept as an
    item, textart's text (an attribute) dropped, a hidden comment's text shown on the page."""
    broken = ('<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="1" columnBreak="0" merged="0">'
              + r(t("새 쪽")) + "</hp:p>"
              '<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="1" merged="0">'
              + r(t("새 단")) + "</hp:p>")
    art = '<hp:textart id="9" zOrder="0" text="BIG TITLE"><hp:sz width="1" height="1"/></hp:textart>'
    hidden = f'<hp:ctrl><hp:hiddenComment>{SUBLIST}{p(r(t("secret")))}</hp:subList></hp:hiddenComment></hp:ctrl>'
    _, result = imported(hangul_hwpx(p(r(t("a"))) + broken + p(r(art + hidden + t("b")))))
    lines = body_of(result)
    assert lines[1] == ('<p data-src="/1"><span data-src="/1" data-locked="page break"></span>'
                        '<span data-run="/1/0">새 쪽</span></p>')
    assert lines[2].startswith('<p data-src="/2"><span data-src="/2" data-locked="mark">')
    assert ('<span data-src="/3/0/0" data-locked="drawing">BIG TITLE</span>'
            '<span data-src="/3/0/1" data-locked="comment"></span>b') in lines[3]
    assert "secret" not in result.html


def test_a_tracked_change_paragraph_shows_its_break():
    """Catches: a page or column break on a paragraph locked whole for its tracked change shown
    nowhere, while an ordinary paragraph's break is an item at its address."""
    from html_mcp_web.received.diff import compare
    from html_mcp_web.received.importer import _content

    change = t('보존<hp:insertBegin Id="1" TcId="1" paraend="0"/>새 글<hp:insertEnd Id="1" TcId="1" paraend="0"/>')
    body = "".join(f'<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="{page}" columnBreak="{column}" '
                   f'merged="0">{r(change)}</hp:p>' for page, column in (("1", "0"), ("0", "1")))
    _, result = imported(hangul_hwpx(body))
    lines = body_of(result)
    assert lines[0] == ('<p data-src="/0" data-locked="tracked change"><span data-src="/0" data-locked="page break">'
                        '</span>보존새 글</p>')
    assert lines[1] == ('<p data-src="/1" data-locked="tracked change"><span data-src="/1" data-locked="mark">'
                        '</span>보존새 글</p>')
    content = _content("t", result)
    diff = compare(content, content)
    assert (diff.changes, diff.errors) == ([], [])


def test_notes_are_numbered_in_document_order_restarting_where_a_section_says():
    """Minor 7. Catches: notes numbered in the order items are written (a note in a table anchored
    early in a paragraph numbered after a later one), a section that restarts its numbering
    continuing, a ctrl holding a field and a footnote losing the footnote."""
    restart = SECT_PR.replace('<hp:numbering type="CONTINUOUS" newNum="1"/>', '<hp:numbering type="ON_SECTION" newNum="1"/>', 1)
    grid = tbl([cell(0, 0, p(r(t("칸") + footnote())))], 1)
    both = ('<hp:ctrl><hp:fieldBegin id="8" type="HYPERLINK" name="" editable="0" dirty="0" zorder="-1" fieldid="1"/>'
            f'<hp:footNote number="1" suffixChar="41" instId="3">{SUBLIST}{p(r(t("c")))}</hp:subList></hp:footNote></hp:ctrl>')
    body = p(r(SECT_PR + t("x")), r(grid), r(t("뒤") + footnote() + both))
    _, result = imported(hangul_hwpx(body, sections=[p(r(restart + t("둘째") + footnote()))]))
    assert re.findall(r'data-locked="(footnote|field)">(\d)<', result.html) == [
        ("footnote", "2"), ("field", "3"), ("footnote", "1"), ("footnote", "1")]


# Seeded documents.

TEXTS = ["가나다", "a &amp; b", " 앞뒤 공백 ", "&lt;x&gt;", "", "tab<hp:tab/>in", "줄<hp:lineBreak/>바꿈",
         "띄<hp:nbSpace/>움", "성<hp:fwSpace/>명", "하<hp:hyphen/>이픈", "<hp:markpenBegin color=\"#FFFF00\"/>형광<hp:markpenEnd/>"]


def random_run(rng: random.Random, counter: list[int]) -> str:
    inner = []
    for _ in range(rng.randint(0, 3)):
        roll = rng.random()
        if roll < 0.55:
            inner.append(t(rng.choice(TEXTS)))
        elif roll < 0.65:
            counter[0] += 1
            inner.append(click_here(str(counter[0]), "f") + t(rng.choice(["값", ""])) + field_end(str(counter[0])))
        elif roll < 0.72:
            counter[0] += 1
            inner.append(field_begin(str(counter[0])) + t("링크") + field_end(str(counter[0])))
        elif roll < 0.78:
            inner.append(click_here("999", "x"))
        elif roll < 0.84:
            inner.append(field_end(str(rng.randint(1, 5))))
        elif roll < 0.9:
            inner.append(pic())
        elif roll < 0.95:
            inner.append('<hp:checkBtn caption="c" value="UNCHECKED"/>')
        else:
            inner.append(PAGE_NUMBER)
    return r("".join(inner), rng.choice(["0", "0", "1", "2", "3", "4"]))


def random_paragraph(rng: random.Random, counter: list[int], depth: int) -> str:
    runs = [random_run(rng, counter) for _ in range(rng.randint(0, 4))]
    if depth < 2 and rng.random() < 0.2:
        runs.append(r(random_table(rng, counter, depth + 1) + rng.choice(["", "<hp:t/>", t("옆")])))
    if rng.random() < 0.05:
        runs.append(r(t('a<hp:insertBegin Id="1"/>b<hp:insertEnd Id="1"/>')))
    return p(*runs, para=rng.choice(["0", "0", "5"]))


def random_table(rng: random.Random, counter: list[int], depth: int) -> str:
    columns, count = rng.randint(1, 3), rng.randint(1, 3)
    rows = []
    covered: set[tuple[int, int]] = set()
    for row in range(count):
        cells = []
        for column in range(columns):
            if (column, row) in covered:
                continue
            rowspan = rng.randint(1, count - row) if rng.random() < 0.3 else 1
            for below in range(row, row + rowspan):
                covered.add((column, below))
            inner = "".join(random_paragraph(rng, counter, depth) for _ in range(rng.randint(1, 2)))
            cells.append(cell(column, row, inner, rowspan=rowspan))
        rng.shuffle(cells)
        rows.append("".join(cells))
    return tbl(rows, columns)


#: The head of the seeded documents: Hangul's three shapes, a struck and shaded one, and one
#: with the 3D strikeout shape Hangul 9.1 writes on unstruck text.
SEEDED_HEADER = header_with(_char_pr(0, "#000000", False) + _char_pr(1, "#000000", True) + _char_pr(2, "#FF0000", False)
                            + struck_char_pr(3, "SOLID", "#D9E2F3") + struck_char_pr(4, "3D", "none"), 5)


@pytest.mark.parametrize("seed", range(60))
def test_seeded_documents_import_and_read_back(seed):
    """Catches, over mixed runs, marks, fields, pictures, checkboxes, merged and nested tables and
    tracked changes: an address off by one, a block written twice or left out, a group of unequal
    runs, text or a field that does not read back, a run child shown nowhere."""
    rng = random.Random(seed)
    counter = [0]
    body = p(r(SECT_PR + COLPR + t("첫")))
    body += "".join(random_paragraph(rng, counter, 0) for _ in range(rng.randint(1, 8)))
    sections = [random_paragraph(rng, counter, 0)] if rng.random() < 0.3 else None
    imported(hangul_hwpx(body, sections=sections, media={"image1.png": png()}, header=SEEDED_HEADER))


# Costs: hostile shapes, with loose time bounds for a shared machine.

def timed(function, *args, **kwargs):
    started = time.perf_counter()
    result = function(*args, **kwargs)
    return result, time.perf_counter() - started


def test_many_pictures_read_the_manifest_once():
    """Catches: the manifest or the picture's bytes read again for each picture (4,000 pictures
    of 4,000 items: about 10 s that way)."""
    count = 4000
    media = {f"image{i}.png": png() for i in range(count)}
    body = p(r("".join(pic(f"image{i}") for i in range(count))))
    package = Package.open(hangul_hwpx(body, media=media))
    result, seconds = timed(import_hwpx, package, "t")
    assert result.report[0] == f"1 paragraph, {count} pictures"
    assert len(result.media) == 1
    assert seconds < 6, seconds


def test_a_picture_used_many_times_is_read_and_sniffed_once(monkeypatch):
    """Catches: a picture's bytes read, sniffed and hashed again at each place it is shown (a
    large photo in every row of a form)."""
    from html_mcp_web.received import importing

    calls = []
    original = importing.image_format
    monkeypatch.setattr(importing, "image_format", lambda data: calls.append(1) or original(data))
    _, result = imported(hangul_hwpx(p(r(pic() * 300)), media={"image1.png": png()}))
    assert result.report[0] == "1 paragraph, 300 pictures" and len(calls) == 1


def test_fields_and_checkboxes_are_refused_before_their_html_is_built(monkeypatch):
    """Catches: a 누름틀's or checkbox's HTML built before its size is checked (a placeholder of
    millions of quotes is six times its size in HTML)."""
    from html_mcp_web.received import hwpx_import, importing

    def built(*_, **__):
        raise AssertionError("built before it was counted")

    monkeypatch.setattr(hwpx_import, "field_html", built)
    monkeypatch.setattr(hwpx_import, "checkbox_html", built)
    monkeypatch.setattr(importing, "MAX_HTML_BYTES", 300)
    for body in (p(r(click_here("1", "a", '"' * 400) + field_end("1"))),
                 p(r(f'<hp:checkBtn caption="{"n" * 400}" value="CHECKED"/>'))):
        with pytest.raises(ReceivedFileError, match="passes 0 MiB at /0/0/0;"):
            import_hwpx(Package.open(hangul_hwpx(body)), "t")


@pytest.mark.parametrize("looks", [False, True])
@pytest.mark.parametrize("seed", range(10))
def test_the_size_count_is_the_html_written(seed, looks):
    """Catches: a span's, item's or paragraph's HTML written without being counted, so the limit
    is passed by what goes uncounted. Only the line feeds between blocks are not counted."""
    from html_mcp_web.received.hwpx_import import _Importer

    rng = random.Random(seed)
    counter = [0]
    body = "".join(random_paragraph(rng, counter, 2) for _ in range(rng.randint(1, 10)))
    importer = _Importer(Package.open(hangul_hwpx(body, media={"image1.png": png()})), "media", looks)
    result = importer.run()
    assert len(result.html.encode()) - importer.written == result.html.count("\n")


def test_many_runs_of_many_looks_are_resolved_once():
    """Catches: a charPr or paraPr looked up by scanning the header for each run or paragraph
    (5,000 definitions over 20,000 paragraphs)."""
    count = 5000
    header = header_with("".join(_char_pr(i, f"#{i:06X}", i % 2 == 1) for i in range(count)), count)
    body = "".join(p(r(t("x"), str(i % count))) for i in range(20000))
    package = Package.open(hangul_hwpx(body, header=header))
    result, seconds = timed(import_hwpx, package, "t")
    assert result.report[0] == "20000 paragraphs"
    assert seconds < 8, seconds


def nested_tables(depth: int, paragraphs: int) -> bytes:
    inner = '<hp:p><hp:run charPrIDRef="0"><hp:t>x</hp:t></hp:run></hp:p>' * paragraphs
    for _ in range(depth):
        inner = p(r(tbl([cell(0, 0, inner)], 1)))
    return hangul_hwpx(inner)


def test_html_past_its_limit_is_refused_as_it_is_written(monkeypatch):
    """Catches: a bound checked only after all of the HTML is built: under a small limit the
    import stops near the paragraph that passes it and names its address."""
    from html_mcp_web.received import hwpx_import, importing

    monkeypatch.setattr(importing, "MAX_HTML_BYTES", 50_000)
    calls = []
    original = hwpx_import._Importer.paragraph
    monkeypatch.setattr(hwpx_import._Importer, "paragraph", lambda self, *a: calls.append(1) or original(self, *a))
    with pytest.raises(ReceivedFileError, match=r"passes 0 MiB at /0/0/0/4/0/0/0/0/0/4/0/0.*nested too deep"):
        import_hwpx(Package.open(nested_tables(30, 20_000)), "t")
    assert len(calls) < 2000


def test_deep_tables_are_refused_in_reasonable_time():
    """Catches: no bound on the HTML: addresses repeat their whole path, so 30 tables deep (the
    XML depth guard allows about 40) with 100,000 paragraphs inside write past 64 MiB."""
    data = nested_tables(30, 100_000)
    assert len(data) < 200_000
    started = time.perf_counter()
    with pytest.raises(ReceivedFileError, match="passes 64 MiB"):
        import_hwpx(Package.open(data), "t")
    assert time.perf_counter() - started < 60


def test_fields_and_checkboxes_are_counted_before_they_write(monkeypatch):
    """Catches: a 누름틀 or checkbox written without the size check, so the import passes its
    limit there without naming it."""
    from html_mcp_web.received import importing

    long_name = "n" * 400
    for body, src in ((p(r(click_here("1", long_name) + t("v") + field_end("1"))), "/0/0/0"),
                      (p(r(f'<hp:checkBtn caption="{long_name}" value="CHECKED"/>')), "/0/0/0")):
        monkeypatch.setattr(importing, "MAX_HTML_BYTES", 300)
        with pytest.raises(ReceivedFileError, match=f"passes 0 MiB at {src};"):
            import_hwpx(Package.open(hangul_hwpx(body)), "t")
        monkeypatch.setattr(importing, "MAX_HTML_BYTES", 64 * 1024 * 1024)
        imported(hangul_hwpx(body))


EXPANDING = """
import sys, time
sys.path.insert(0, {root!r})
from tests.received import hangul_hwpx, peak_mib
from html_mcp_web.received.package import Package, ReceivedFileError
from html_mcp_web.received.hwpx_import import import_hwpx
text = {text!r} * 9_000_000
body = {body!r}.replace("TEXT", text)
data = hangul_hwpx(body)
del text, body
package = Package.open(data)
started = time.perf_counter()
try:
    import_hwpx(package, "t")
    outcome = "imported"
except ReceivedFileError as error:
    outcome = str(error)
print(len(data), round(time.perf_counter() - started, 1), peak_mib())
print(outcome)
"""

_RUN6 = '<hp:p id="0" paraPrIDRef="0" styleIDRef="0"><hp:run charPrIDRef="0">' + "<hp:t>TEXT</hp:t>" * 6


@pytest.mark.parametrize("text, body", [
    ("\t", _RUN6 + "</hp:run></hp:p>"),
    (">", _RUN6 + "</hp:run></hp:p>"),
    ("\t", _RUN6 + "<hp:fwSpace/></hp:run></hp:p>"),
    ("\t", '<hp:p id="0"><hp:run charPrIDRef="0">' + '<hp:t>TEXT<hp:insertBegin Id="1"/></hp:t>' * 6
     + "</hp:run></hp:p>"),
    ("\t", '<hp:p id="0"><hp:run charPrIDRef="0">' + "<hp:equation><hp:script>TEXT</hp:script></hp:equation>" * 6
     + "</hp:run></hp:p>"),
], ids=["tabs in a run", "literal > in a run", "tabs beside a mark", "tabs in a tracked change", "tabs in equations"])
def test_text_that_expands_is_refused_before_its_html_is_built(text, body):
    """Catches: a span's or locked item's HTML built whole before it is counted. A literal tab is
    written as a 22-byte tab span and a > as &gt;, so six hp:t of 9 M tabs (about 60 KB zipped)
    would build about 2.5 GiB before the 64 MiB refusal. Fresh process: its peak RSS is its own."""
    probe = EXPANDING.format(root=ROOT, text=text, body=body)
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=300, cwd=ROOT)
    assert done.returncode == 0, done.stderr[-2000:]
    sizes, outcome = done.stdout.strip().splitlines()
    zipped, seconds, peak_mib = sizes.split()
    assert int(zipped) < 300_000
    assert "passes 64 MiB" in outcome, outcome
    assert_peak_under(peak_mib, 500, f"peak {peak_mib} MiB in {seconds} s")


def test_many_marks_in_one_paragraph_are_bounded():
    """Catches: a 누름틀's end looked for from each begin by a scan (quadratic over 20,000 begins
    with no end), or the paragraph's marks walked again per item."""
    body = p(r(click_here("1", "a") * 20000 + t("x" * 10) + field_end("2") * 20000))
    package = Package.open(hangul_hwpx(body))
    result, seconds = timed(import_hwpx, package, "t")
    assert locked_kinds(result).count("field") == 40000
    assert seconds < 8, seconds


_LEFT_MARGIN = ('<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/>'
                '<hc:right value="0" unit="HWPUNIT"/><hc:prev value="500" unit="HWPUNIT"/><hc:next value="0" unit="HWPUNIT"/>'
                '</hh:margin><hh:lineSpacing type="PERCENT" value="160" unit="HWPUNIT"/>')
PARA_LEFT = ('<hh:paraPr id="1" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" '
             'checked="0" textDir="LTR"><hh:align horizontal="LEFT" vertical="BASELINE"/>'
             '<hh:heading type="NONE" idRef="0" level="0"/>'
             f'<hp:switch><hp:case hp:required-namespace="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar">{_LEFT_MARGIN}'
             f'</hp:case><hp:default>{_LEFT_MARGIN}</hp:default></hp:switch></hh:paraPr>')


def test_the_documents_defaults_are_its_look():
    """The body's data-look holds the 바탕글 style's paragraph and character shapes: the face's
    family, size, line pitch (Hangul's percent of the size), space before and after and
    alignment; a paragraph writes only what differs, so a justified one writes nothing and a
    left one with space before writes both. Mutations caught: the look not read from the
    default shapes, text-align written when it is the default, LEFT read as no alignment."""
    left = (HEADER.replace('<hh:paraProperties itemCnt="1">', '<hh:paraProperties itemCnt="2">')
            .replace("</hh:paraPr></hh:paraProperties>", "</hh:paraPr>" + PARA_LEFT + "</hh:paraProperties>"))
    _, result = imported(hangul_hwpx(p(r(SECT_PR + COLPR + t("기본"))) + p(r(t("왼쪽")), para="1"), header=left))
    assert result.look == "serif 10 1.6 0 0 justify"
    assert re.findall(r"<p [^>]*>", result.html) == ['<p data-src="/0">',
                                                     '<p data-src="/1" '
                                                     'style="text-align: left; margin-top: 5pt">']


_AFTER_MARGIN = ('<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/>'
                 '<hc:right value="0" unit="HWPUNIT"/><hc:prev value="0" unit="HWPUNIT"/><hc:next value="800" unit="HWPUNIT"/>'
                 '</hh:margin><hh:lineSpacing type="{kind}" value="{value}" unit="HWPUNIT"/>')


def para_after(id: int, kind: str, value: int) -> str:
    margin = _AFTER_MARGIN.format(kind=kind, value=value)
    return (f'<hh:paraPr id="{id}" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" '
            'checked="0" textDir="LTR"><hh:align horizontal="JUSTIFY" vertical="BASELINE"/>'
            '<hh:heading type="NONE" idRef="0" level="0"/>'
            f'<hp:switch><hp:case hp:required-namespace="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar">{margin}'
            f'</hp:case><hp:default>{margin}</hp:default></hp:switch></hh:paraPr>')


def test_an_outline_paragraph_is_a_heading():
    """Final review Minor 4. Catches: a Hangul 개요 paragraph (its paraPr's heading OUTLINE) not
    named a heading, so a new paragraph after it was cloned from it and became one."""
    shapes = para_after(1, "PERCENT", 160).replace('<hh:heading type="NONE"', '<hh:heading type="OUTLINE"')
    header = (HEADER.replace('<hh:paraProperties itemCnt="1">', '<hh:paraProperties itemCnt="2">')
              .replace("</hh:paraPr></hh:paraProperties>", "</hh:paraPr>" + shapes + "</hh:paraProperties>"))
    _, result = imported(hangul_hwpx(p(r(SECT_PR + COLPR + t("본문"))) + p(r(t("제목")), para="1")
                                     + p(r(t("본문"))), header=header))
    assert result.headings == ["/1"]


def test_an_at_least_spacing_grows_with_a_larger_run():
    """Catches: a Hangul at-least spacing written as a fixed length, so a larger run overlapped
    the lines around it: it is a ratio of 바탕글's size."""
    shapes = para_after(1, "AT_LEAST", 1800)
    header = (HEADER.replace('<hh:paraProperties itemCnt="1">', '<hh:paraProperties itemCnt="2">')
              .replace("</hh:paraPr></hh:paraProperties>", "</hh:paraPr>" + shapes + "</hh:paraProperties>"))
    _, result = imported(hangul_hwpx(p(r(SECT_PR + COLPR + t("기본"))) + p(r(t("최소")), para="1"), header=header))
    assert re.findall(r"line-height: [^;\"]*", result.html) == ["line-height: 1.8"]


def test_a_paragraphs_own_spacing_is_written_where_it_differs():
    """A Hangul paragraph whose space after (next) or line spacing differs from 바탕글's writes
    them: a percent as a ratio, a fixed spacing in pt. Mutations caught: either never written,
    a fixed spacing written as a ratio."""
    shapes = para_after(1, "PERCENT", 130) + para_after(2, "FIXED", 1500)
    header = (HEADER.replace('<hh:paraProperties itemCnt="1">', '<hh:paraProperties itemCnt="3">')
              .replace("</hh:paraPr></hh:paraProperties>", "</hh:paraPr>" + shapes + "</hh:paraProperties>"))
    _, result = imported(hangul_hwpx(p(r(SECT_PR + COLPR + t("기본"))) + p(r(t("백삼십")), para="1")
                                     + p(r(t("고정")), para="2"), header=header))
    assert re.findall(r"<p [^>]*>", result.html) == [
        '<p data-src="/0">', '<p data-src="/1" style="padding-bottom: 8pt; line-height: 1.3">',
        '<p data-src="/2" style="padding-bottom: 8pt; line-height: 15pt">']


def sized(col: int, row: int, text: str, width: int, height: int = 1000, colspan: int = 1, rowspan: int = 1) -> str:
    return cell(col, row, p(r(t(text))), colspan, rowspan).replace('width="1000" height="1000"', f'width="{width}" height="{height}"')


def test_column_widths_come_from_the_cells():
    """Catches: a merged cell's width shared evenly though its columns are told by others, a merged
    cell left wrong by an edit believed over the cells of one column, a width of nothing or less."""
    from html_mcp_web.received.hwpx_tables import column_widths

    assert column_widths([(0, 1, 10), (1, 1, 20), (2, 1, 30)]) == [10, 20, 30]
    assert column_widths([(0, 2, 30), (2, 1, 30), (0, 1, 10), (1, 2, 50)]) == [10, 20, 30]
    assert column_widths([(0, 2, 30), (2, 1, 5)]) == [15, 15, 5]
    assert column_widths([(0, 1, 10), (1, 1, 10), (2, 1, 10), (0, 2, 10), (2, 1, 10)]) == [10, 10, 10]
    assert column_widths([(0, 2, 10), (0, 1, 20)]) is None
    assert column_widths([(0, 1, None)]) is None and column_widths([]) is None
    assert column_widths([(0, 10**6, 10)]) is None


def test_the_read_view_carries_how_tables_and_letters_look():
    """Catches: looks written for an import edited as HTML, a look the page's reader refuses or takes
    as a change, column widths, a cell's height, border, ground or margin left out, a cell over
    several rows held to its first row's height, letters set closer than they can be read."""
    header = (HEADER
              .replace('<hh:leftBorder type="NONE" width="0.1 mm" color="#000000"/>', '<hh:leftBorder type="SOLID" width="0.4 mm" color="#112233"/>', 1)
              .replace('faceColor="none"', 'faceColor="#D9D9D9"'))
    header = header.replace(_char_pr(1, "#000000", True), _char_pr(1, "#000000", True).replace(
        '<hh:spacing hangul="0"', '<hh:spacing hangul="-5"')).replace(_char_pr(2, "#FF0000", False), _char_pr(
            2, "#FF0000", False).replace('<hh:spacing hangul="0"', '<hh:spacing hangul="-40"'))
    shaded = sized(1, 0, "나", 14400).replace('borderFillIDRef="1"', 'borderFillIDRef="2"')
    grid = tbl([sized(0, 0, "가", 7200, 2835, rowspan=2) + shaded, sized(1, 1, "다", 14400, 2835)], 2)
    data = hangul_hwpx(p(r(t("좁게"), "1") + r(t("아주 좁게"), "2")) + p(r(grid)), header=header)
    package, plain = imported(data)
    looks = import_hwpx(package, "t", looks=True)
    assert not re.search("data-(cols|cell|char)", plain.html) and plain.style == ""
    assert 'data-cols="25.4 50.8"' in looks.html
    assert re.findall(r'data-char="([^"]*)"', looks.html) == ["-0.05", "-0.08"]
    rules = dict(re.findall(r'td\[data-cell="(\d+)"\] \{ (.*); \}', looks.style))
    first, second, third = (rules[number] for number in re.findall(r'data-cell="(\d+)"', looks.html))
    assert "border-left: 0.4mm solid #112233; background" not in first and "border-left: 0.4mm solid #112233" in first
    assert "height" not in first and "height: 10mm" in third and "background: #D9D9D9" in second
    assert first.startswith("padding: 0.5mm 1.8mm 0.5mm 1.8mm; vertical-align: top")
    assert compare(page_html(plain), page_html(looks)).changes == []
