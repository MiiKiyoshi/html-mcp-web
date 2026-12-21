"""Exporting an imported Hangul file: only what the owner changed is written, at the smallest
element, and every other byte stays as received.

Each test imports a Hangul-shaped file (tests.received.hangul_hwpx: python-hwpx's skeleton head
and hand-written sections) with import_file, edits the content's text as an agent would and
exports. The checks are written apart from the patcher: zip entries are compared field by field,
a changed part's bytes outside the edited elements are compared with the received bytes
(element_spans finds the elements), and the exported file is imported again and compared with
the edited content without its addresses. Each test names the mutation of hwpx_patch.py or
export.py it catches.
"""
from __future__ import annotations

import io
import random
import re
import subprocess
import sys
import types
import warnings
import zipfile
from pathlib import Path

import pytest

hwpx = pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.address import element_at, parse_address, path_of  # noqa: E402
from html_mcp_web.received.export import export_received  # noqa: E402
from html_mcp_web.received.hwpx_import import import_hwpx  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from html_mcp_web.received.splice import element_spans  # noqa: E402
from tests.received import (  # noqa: E402
    HEADER, SECT_PR, _as_office_writes, _char_pr, assert_peak_under, entries, hangul_hwpx)
from tests.test_docx_patch import ADDRESS, kept_entries, shape  # noqa: E402
from tests.test_hwpx_import import (  # noqa: E402
    COLPR, LINESEG, cell, click_here, field_end, r, story, struck_char_pr, t, tbl)

HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HH = "http://www.hancom.co.kr/hwpml/2011/head"
MAIN = "Contents/section0.xml"
HEAD = "Contents/header.xml"


def p(*runs: str, id: int = 0, para: str = "0", extra: str = LINESEG, page_break: str = "0") -> str:
    return (f'<hp:p id="{id}" paraPrIDRef="{para}" styleIDRef="0" pageBreak="{page_break}" columnBreak="0" '
            f'merged="0">{"".join(runs)}{extra}</hp:p>')


#: The first paragraph as Hangul writes it: the section settings and columns in a run of their
#: own, then the text.
def first(*runs: str, **keywords) -> str:
    return p(r(SECT_PR + COLPR), *runs, **keywords)


# Setting up, editing and exporting.

def received_folder(tmp_path: Path, data: bytes, name: str = "letter.hwpx", **keywords) -> Path:
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    result = import_file(project, project / ".html-mcp-web.yaml", data, name, native=False, **keywords)
    return project / result["folder"]


def content_of(folder: Path) -> str:
    return (folder / "content.html").read_text("utf-8")


def edited(folder: Path, *pairs: tuple[str, str]) -> None:
    """Replace each old string, found exactly once, in the content file."""
    text = content_of(folder)
    for old, new in pairs:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    (folder / "content.html").write_text(text, "utf-8")


def exported(folder: Path, name: str = "out.hwpx") -> tuple[bytes, dict]:
    out = folder.parent / name
    result = export_received(folder, folder / "content.html", out)
    return out.read_bytes(), result


def part(data: bytes, name: str = MAIN) -> bytes:
    return entries(data)[name][1]


def path(src: str) -> tuple[int, ...]:
    return parse_address(src, MAIN).path


def spans(data: bytes, *paths: tuple[int, ...]):
    found = element_spans(data, set(paths))
    return [found[at] for at in paths]


def outside(received: bytes, out: bytes, ranges: list[tuple[int, int]]) -> list[bytes]:
    """What the export wrote in place of each received[start:end], after checking that every
    byte outside the ranges is as received and in its place."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):  # touching ranges are one: what goes between them is not told apart
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    ranges = merged
    gaps = [received[:ranges[0][0]]] + [received[end:start] for (_, end), (start, _) in zip(ranges, ranges[1:])] \
        + [received[ranges[-1][1]:]]
    assert out.startswith(gaps[0]) and out.endswith(gaps[-1])
    written, at = [], len(gaps[0])
    for gap in gaps[1:-1]:
        found = out.find(gap, at)
        assert found >= 0, gap[:200]
        written.append(out[at:found])
        at = found + len(gap)
    written.append(out[at:len(out) - len(gaps[-1])])
    return written


def lineseg_of(data: bytes, paragraph: tuple[int, ...]) -> tuple[int, ...]:
    root = etree.fromstring(data)
    found = element_at(root, paragraph).find(f"{{{HP}}}linesegarray")
    return path_of(found)


def reimported(data: bytes) -> str:
    result = import_hwpx(Package.open(data), "t")
    return (f'<!doctype html><html><head><title>t</title></head><body data-page="{result.page}" '
            f'data-look="{result.look}">\n{result.html}\n</body></html>')


def round_trips(folder: Path, out: bytes) -> None:
    assert shape(reimported(out)) == shape(content_of(folder))


def opens_in_hangul(out: bytes) -> None:
    report = hwpx.validate_editor_open_safety(out)
    assert not report.blocking_package_errors and report.reopen_ok, report


def deflated_otherwise(data: bytes) -> bytes:
    """The zip with every deflated entry deflated at level 1, as Hangul's own deflate differs
    from Python's default; mimetype stays first and stored."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(buffer, "w") as archive:
        for info in source.infolist():
            archive.writestr(info, source.read(info), compresslevel=1)
    return _as_office_writes(buffer.getvalue())


def table(rows: list[list[str]]) -> str:
    return tbl(["".join(cell(k, n, p(r(t(text)))) for k, text in enumerate(row)) for n, row in enumerate(rows)],
               len(rows[0]))


CELLS = (first(r(t("Before the table")), id=1)
         + p(r(table([["Name", "Kim"], ["Age", "41"]])), id=2)
         + p(r(t("After the table")), id=3))


def test_an_unchanged_import_exports_the_received_bytes(tmp_path):
    """Catches: an unchanged export patched, rezipped or put through the Hangul check's rewrite
    instead of written as received (the file is deflated otherwise than Python deflates)."""
    data = deflated_otherwise(hangul_hwpx(CELLS))
    folder = received_folder(tmp_path, data)
    out, result = exported(folder)
    assert out == data
    assert (result["changes"], result["parts"], result["format"]) == ([], [], "hwpx")


def test_one_changed_cell_moves_only_its_paragraph(tmp_path):
    """Catches: the whole part (or the table, row or cell) rewritten for one word; an untouched
    entry rezipped with other ZipInfo or reordered, or mimetype no longer first and stored; the
    cell's paragraph keeping its stale line cache, or the paragraph holding the table keeping
    the cache of a line as tall as the table was."""
    data = deflated_otherwise(hangul_hwpx(CELLS))
    folder = received_folder(tmp_path, data)
    edited(folder, ('<span data-run="/1/0/0/4/1/0/0/0">Kim</span>', '<span data-run="/1/0/0/4/1/0/0/0">Lee</span>'))
    out, result = exported(folder)
    kept_entries(data, out, {MAIN})
    infos = list(entries(out).values())
    assert infos[0][0].filename == "mimetype" and infos[0][0].compress_type == zipfile.ZIP_STORED
    assert result["parts"] == [MAIN]
    received_part, out_part = part(data), part(out)
    cell_paragraph = path("/1/0/0/4/1/0/0")
    run, own_cache, holder_cache = spans(received_part, (*cell_paragraph, 0), lineseg_of(received_part, cell_paragraph),
                                         lineseg_of(received_part, path("/1")))
    written = outside(received_part, out_part, [(run.start, run.end), (own_cache.start, own_cache.end),
                                                (holder_cache.start, holder_cache.end)])
    assert written == [b'<hp:run charPrIDRef="0"><hp:t>Lee</hp:t></hp:run>', b""]
    assert "Lee" in reimported(out) and "Kim" not in reimported(out)
    round_trips(folder, out)
    opens_in_hangul(out)
    assert result["notes"] == ["1 paragraph changed; Contents/section0.xml rewritten, every other part kept as "
                               "received"]


#: A run holding a no-break space as written and a single-quoted attribute: a serialiser would
#: write both otherwise.
ODD_RUN = "<hp:run charPrIDRef='0'><hp:t>a&#160;b </hp:t></hp:run>"


def test_an_edited_paragraph_drops_only_its_line_cache(tmp_path):
    """Review Focus. Catches: the edited paragraph keeping its hp:linesegarray (Hangul draws
    the new text into the stale line slots); another paragraph's cache dropped; a run of the
    edited paragraph that the edit did not reach rewritten (&#160; and the single quotes would
    change)."""
    data = hangul_hwpx(first(r(t("First paragraph")), id=1) + p(ODD_RUN, r(t("second words"), char="1"), id=2))
    folder = received_folder(tmp_path, data)
    edited(folder, (">second words<", ">other words<"))
    out, _ = exported(folder)
    received_part, out_part = part(data), part(out)
    edited_run, cache = spans(received_part, (1, 1), lineseg_of(received_part, (1,)))
    written = outside(received_part, out_part, [(edited_run.start, edited_run.end), (cache.start, cache.end)])
    assert written == [b'<hp:run charPrIDRef="1"><hp:t>other words</hp:t></hp:run>']
    assert ODD_RUN.encode() in out_part
    assert out_part.count(b"<hp:linesegarray>") == 1
    round_trips(folder, out)
    opens_in_hangul(out)


def char_properties(data: bytes) -> tuple[bytes, bytes, bytes]:
    """header.xml as (before hh:charProperties, hh:charProperties, after it)."""
    head = part(data, HEAD)
    start, end = head.index(b"<hh:charProperties"), head.index(b"</hh:charProperties>") + len(b"</hh:charProperties>")
    return head[:start], head[start:end], head[end:]


def charprs(data: bytes) -> list:
    return etree.fromstring(part(data, HEAD)).findall(f".//{{{HH}}}charProperties/{{{HH}}}charPr")


def test_a_new_look_appends_one_character_shape(tmp_path):
    """Review Focus. Catches: a new character shape not appended, or appended without its
    place being the run's charPrIDRef; itemCnt left as it was; header.xml rewritten beyond
    hh:charProperties; a second bold word appending a second equal shape. (The fixture's charPr
    1 is the bold twin of charPr 0, so the word bolded here is in a run of charPr 2, red.)"""
    data = hangul_hwpx(first(r(t("one two three"), char="2"), id=1))
    folder = received_folder(tmp_path, data)
    edited(folder, (">one two three<", "><b>one</b> two three<"))
    out, result = exported(folder)
    assert result["parts"] == [HEAD, MAIN]
    before, holder, after = char_properties(data)
    new_before, new_holder, new_after = char_properties(out)
    assert (new_before, new_after) == (before, after)
    assert holder.startswith(b'<hh:charProperties itemCnt="3">') and holder.endswith(b"</hh:charProperties>")
    assert new_holder.startswith(b'<hh:charProperties itemCnt="4">' + holder[31:-20] + b'<hh:charPr id="3" ')
    shapes = charprs(out)
    assert [shape.get("id") for shape in shapes] == ["0", "1", "2", "3"]
    assert shapes[3].find(f"{{{HH}}}bold") is not None and shapes[3].get("textColor") == "#FF0000"
    assert b'<hp:run charPrIDRef="3"><hp:t>one</hp:t></hp:run><hp:run charPrIDRef="2"><hp:t> two three</hp:t>' \
        in part(out)
    round_trips(folder, out)
    opens_in_hangul(out)

    # A second bold word in another export of the same content uses the shape appended once.
    edited(folder, ("</b> two three<", "</b> <b>two</b> three<"))
    out, _ = exported(folder, "two.hwpx")
    assert [shape.get("id") for shape in charprs(out)] == ["0", "1", "2", "3"]
    assert part(out).count(b'charPrIDRef="3"') == 2
    round_trips(folder, out)


def test_a_bold_twin_in_the_header_is_used(tmp_path):
    """Catches: making a charPr-0 run bold appending a definition where charPr 1 already is
    charPr 0 with hh:bold; header.xml listed as rewritten for nothing."""
    data = hangul_hwpx(first(r(t("plain words")), id=1))
    folder = received_folder(tmp_path, data)
    edited(folder, (">plain words<", "><b>plain words</b><"))
    out, result = exported(folder)
    assert result["parts"] == [MAIN]
    assert part(out, HEAD) == part(data, HEAD)
    assert b'<hp:run charPrIDRef="1"><hp:t>plain words</hp:t></hp:run>' in part(out)
    round_trips(folder, out)


def test_a_new_shape_takes_the_next_free_id_and_the_next_place(tmp_path):
    """Ruling (progress line 9). Catches: a new character shape numbered by the count of
    definitions when the ids are not 0 to n-1, which would collide with an existing id; the run
    pointing at the new id rather than at its place, which is how Hangul finds a shape."""
    header = HEADER.replace(_char_pr(2, "#FF0000", False), _char_pr(7, "#FF0000", False))
    data = hangul_hwpx(first(r(t("plain words")), id=1), header=header)
    folder = received_folder(tmp_path, data)
    edited(folder, (">plain words<", '><span style="color: #3366FF">plain words</span><'))
    out, _ = exported(folder)
    shapes = charprs(out)
    assert [shape.get("id") for shape in shapes] == ["0", "1", "7", "8"]
    assert shapes[3].get("textColor") == "#3366FF"
    assert b'<hp:run charPrIDRef="3"><hp:t>plain words</hp:t></hp:run>' in part(out)
    round_trips(folder, out)


def test_the_section_settings_stay_in_the_first_paragraph(tmp_path):
    """Catches: editing the first paragraph's text moving hp:secPr or the hp:colPr control out
    of its first run, or rewriting that run; deleting the first paragraph, or putting a new
    paragraph before it, written instead of refused."""
    header = story("header", "BOTH", p(r(t("머리말")), id=9))
    data = hangul_hwpx(p(r(SECT_PR + COLPR + header + t("Title")), r(t(" rest")), id=1) + p(r(t("Body")), id=2))
    folder = received_folder(tmp_path, data)
    edited(folder, ("Title</span>", "New title</span>"))
    out, _ = exported(folder)
    received_part, out_part = part(data), part(out)
    settings = received_part[received_part.index(b"<hp:secPr"):received_part.index(b"</hp:subList></hp:header>")]
    assert out_part.index(settings) == received_part.index(settings)
    root = etree.fromstring(out_part)
    run = root.find(f"{{{HP}}}p/{{{HP}}}run")
    assert [etree.QName(child).localname for child in run] == ["secPr", "ctrl", "ctrl"]
    round_trips(folder, out)
    opens_in_hangul(out)

    original = content_of(folder)
    first_paragraph = re.search(r'<p data-src="/0">.*?</p>', original).group()
    (folder / "content.html").write_text(original.replace(first_paragraph, ""), "utf-8")
    with pytest.raises(ReceivedFileError, match=r'paragraph /0 "Title rest": its locked section settings /0/0/0 was '
                                                "removed"):
        exported(folder, "deleted.hwpx")
    (folder / "content.html").write_text(original.replace(first_paragraph, "<p>Before</p>" + first_paragraph),
                                         "utf-8")
    with pytest.raises(ReceivedFileError, match=r'the new paragraph "Before" cannot stand before paragraph /0, '
                                                "which holds the section settings"):
        exported(folder, "before.hwpx")
    assert not (folder.parent / "deleted.hwpx").exists() and not (folder.parent / "before.hwpx").exists()


def numbered_header() -> str:
    """HEADER with paragraph shape 1: centred and numbered by numbering 1 at its first level."""
    start = HEADER.index('<hh:paraPr id="0"')
    end = HEADER.index("</hh:paraPr>") + len("</hh:paraPr>")
    plain = HEADER[start:end]
    numbered = (plain.replace('id="0"', 'id="1"', 1).replace('horizontal="JUSTIFY"', 'horizontal="CENTER"')
                .replace('<hh:heading type="NONE" idRef="0" level="0"/>', '<hh:heading type="NUMBER" idRef="1" level="0"/>'))
    return HEADER.replace('<hh:paraProperties itemCnt="1">', '<hh:paraProperties itemCnt="2">').replace(
        plain, plain + numbered)


def opening(html: str, src: str) -> str:
    return re.search(f'<p data-src="{src}"[^>]*>', html).group()


def test_new_paragraphs_take_fresh_ids(tmp_path):
    """Catches: a new paragraph keeping its clone's id (Hangul's ids must not repeat in a part)
    or taking an id other than the lowest free one; a clone keeping pageBreak="1", its controls
    or its line cache; a plain paragraph added after a numbered one keeping the numbering (its
    paragraph shape copied with hh:heading NONE and appended, itemCnt raised); a new
    paragraph's neighbours or the paragraph after it rewritten."""
    data = hangul_hwpx(first(r(t("One")), id=0) + p(r(t("Two")), id=1, page_break="1") + p(r(t("Three")), id=3)
                       + p(r(t("Item")), id=5, para="1"), header=numbered_header())
    folder = received_folder(tmp_path, data)
    html = content_of(folder)
    two, item = re.search(r'<p data-src="/1".*?</p>', html).group(), re.search(r'<p data-src="/3".*?</p>', html).group()
    assert "<span data-label>1.</span>" in item
    plain_style = opening(html, "/3").replace(' data-src="/3"', "")
    edited(folder, (two, two + "<p>New A</p>"), ("Three</span></p>", "Three</span></p><p>New B</p>"),
           (item, item + plain_style + "Plain</p>"))
    out, result = exported(folder)
    assert result["parts"] == [HEAD, MAIN]
    received_part, out_part = part(data), part(out)
    after_two, after_three, after_item = (span.end for span in spans(received_part, (1,), (2,), (3,)))
    written = outside(received_part, out_part, [(after_two, after_two), (after_three, after_three),
                                                (after_item, after_item)])
    assert written == [
        b'<hp:p id="2" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
        b'<hp:run charPrIDRef="0"><hp:t>New A</hp:t></hp:run></hp:p>',
        b'<hp:p id="4" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
        b'<hp:run charPrIDRef="0"><hp:t>New B</hp:t></hp:run></hp:p>',
        b'<hp:p id="6" paraPrIDRef="2" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
        b'<hp:run charPrIDRef="0"><hp:t>Plain</hp:t></hp:run></hp:p>']
    head = etree.fromstring(part(out, HEAD)).find(f".//{{{HH}}}paraProperties")
    assert head.get("itemCnt") == "3"
    added = head.findall(f"{{{HH}}}paraPr")[2]
    assert added.get("id") == "2" and added.find(f"{{{HH}}}heading").get("type") == "NONE"
    assert added.find(f"{{{HH}}}align").get("horizontal") == "CENTER"
    round_trips(folder, out)
    opens_in_hangul(out)


def test_rows_are_added_and_deleted_with_their_addresses(tmp_path):
    """Catches: a new row whose cells keep the copied row's addresses or text, or later rows'
    hp:cellAddr rowAddr and the table's rowCnt left as they were (Hangul reads the table by
    them); a row added under a cell whose rowSpan crosses the place, or a crossed row deleted,
    written instead of refused; the paragraph holding the table keeping its line cache."""
    data = hangul_hwpx(first(r(t("Table:")), id=1) + p(r(table([["a", "b"], ["c", "d"], ["e", "f"]])), id=2))
    folder = received_folder(tmp_path, data)
    original = content_of(folder)
    row = re.search(r'<tr data-src="/1/0/0/4">.*?</tr>', original).group()
    copy = "<tr><td><p>x</p></td><td><p>y</p></td></tr>"
    edited(folder, (row, row + copy))
    out, result = exported(folder)
    root = etree.fromstring(part(out))
    table_element = root.find(f".//{{{HP}}}tbl")
    assert table_element.get("rowCnt") == "4"
    addresses = [[(tc.find(f"{{{HP}}}cellAddr").get("colAddr"), tc.find(f"{{{HP}}}cellAddr").get("rowAddr"))
                  for tc in tr] for tr in table_element.findall(f"{{{HP}}}tr")]
    assert addresses == [[("0", str(n)), ("1", str(n))] for n in range(4)]
    texts = ["".join(tc.itertext()) for tr in table_element.findall(f"{{{HP}}}tr") for tc in tr]
    assert texts == ["a", "b", "x", "y", "c", "d", "e", "f"]
    new_row = table_element.findall(f"{{{HP}}}tr")[1]
    assert [paragraph.get("id") for paragraph in new_row.iter(f"{{{HP}}}p")] == ["3", "4"]
    assert next(new_row.iter(f"{{{HP}}}linesegarray"), None) is None
    assert root.find(f"{{{HP}}}p[2]/{{{HP}}}linesegarray") is None
    assert root.find(f"{{{HP}}}p[1]/{{{HP}}}linesegarray") is not None
    round_trips(folder, out)
    opens_in_hangul(out)

    (folder / "content.html").write_text(original.replace(
        re.search(r'<tr data-src="/1/0/0/5">.*?</tr>', original).group(), ""), "utf-8")
    out, result = exported(folder, "deleted.hwpx")
    table_element = etree.fromstring(part(out)).find(f".//{{{HP}}}tbl")
    assert table_element.get("rowCnt") == "2"
    assert [[tc.find(f"{{{HP}}}cellAddr").get("rowAddr") for tc in tr]
            for tr in table_element.findall(f"{{{HP}}}tr")] == [["0", "0"], ["1", "1"]]
    assert result["notes"][0].startswith("1 row deleted;")
    round_trips(folder, out)

    merged = tbl([cell(0, 0, p(r(t("tall"))), rowspan=2) + cell(1, 0, p(r(t("b")))),
                  cell(1, 1, p(r(t("d")))), cell(0, 2, p(r(t("e")))) + cell(1, 2, p(r(t("f"))))], 2)
    folder = received_folder(tmp_path / "merged", hangul_hwpx(first(r(t("Table:")), id=1) + p(r(merged), id=2)))
    original = content_of(folder)
    rows = [re.search(f'<tr data-src="/1/0/0/{n}">.*?</tr>', original).group() for n in (4, 5, 6)]
    # A copy of the last row (it keeps its addresses, so it is cloned from that row) under the first.
    (folder / "content.html").write_text(original.replace(rows[0], rows[0] + rows[2]), "utf-8")
    with pytest.raises(ReceivedFileError, match=r'^the new row "e f" cannot go after row /1/0/0/4: cell /1/0/0/4/0 '
                                                "spans rows across that place"):
        exported(folder, "x.hwpx")
    (folder / "content.html").write_text(original.replace(rows[2], rows[2] + rows[0]), "utf-8")
    with pytest.raises(ReceivedFileError, match=r'^the new row "tall b" cannot be cloned from row /1/0/0/4: cell '
                                                "/1/0/0/4/0 spans rows"):
        exported(folder, "x.hwpx")
    (folder / "content.html").write_text(original.replace(rows[1], ""), "utf-8")
    with pytest.raises(ReceivedFileError, match=r'^row /1/0/0/5 "d" cannot be deleted: cell /1/0/0/4/0 spans rows '
                                                "across it"):
        exported(folder, "x.hwpx")
    assert not (folder.parent / "x.hwpx").exists()


BOX = ('<hp:checkBtn caption="동의" value="UNCHECKED" name="agree" foreColor="#000000" backColor="#FFFFFF" '
       'groupName="" tabStop="1" editable="1" tabOrder="1" enabled="1" borderTypeIDRef="0" drawFrame="1" '
       'printable="1" command="" triState="0" backStyle="TRANSPARENT"><hp:formCharPr charPrIDRef="0" '
       'followContext="0" autoSz="0" wordWrap="0"/></hp:checkBtn>')


def test_click_here_fields_and_checkboxes_write_only_their_value(tmp_path):
    """Catches: a field written by rewriting its paragraph's other runs; an empty 누름틀's
    prompt kept beside the value, or its begin left without dirty="1" (Hangul would show the
    prompt again); the filled paragraph keeping its line cache; a value whose own run's look is
    lost; a checkbox written by more than its value attribute."""
    prompt = ("<hp:run charPrIDRef='0'><hp:t>성명: </hp:t>" + click_here("7", "성명", "이름을 쓰세요")
              + t("이름을 쓰세요") + field_end("7") + t(" (인)") + "</hp:run>")
    spread = r(t("주소: ") + click_here("8", "주소")) + r(t("서울"), char="2") + r(field_end("8") + t(" 끝"))
    data = hangul_hwpx(first(r(t("Form")), id=1) + p(prompt, id=2) + p(spread, id=3)
                       + p(r(BOX + t(" 동의합니다")), r(t(" other"), char="1"), id=4))
    folder = received_folder(tmp_path, data)
    html = content_of(folder)
    assert 'data-name="성명" data-placeholder="이름을 쓰세요"></span>' in html
    edited(folder, ('data-placeholder="이름을 쓰세요"></span>', 'data-placeholder="이름을 쓰세요">홍길동</span>'),
           ('data-name="주소">서울</span>', 'data-name="주소">부산&#160;시</span>'),
           ('data-caption="동의">', 'data-caption="동의" checked>'))
    out, result = exported(folder)
    assert result["parts"] == [MAIN]
    received_part, out_part = part(data), part(out)
    begin, prompt_text, cache, spread_field, spread_begin, spread_end, spread_cache, box = spans(
        received_part, (1, 0, 1, 0), (1, 0, 2), lineseg_of(received_part, (1,)), (2, 0, 1, 0), (2, 0, 1), (2, 2, 0),
        lineseg_of(received_part, (2,)), (3, 0, 0))
    written = outside(received_part, out_part, [
        (begin.start, begin.tag_end), (prompt_text.start, prompt_text.end), (cache.start, cache.end),
        (spread_field.start, spread_field.tag_end), (spread_begin.end, spread_end.start),
        (spread_cache.start, spread_cache.end), (box.start, box.tag_end)])
    assert written[0] == begin_tag(received_part, begin).replace(b'dirty="0"', b'dirty="1"')
    assert written[1:3] == ["<hp:t>홍길동</hp:t>".encode(), b""]
    assert written[3] == begin_tag(received_part, spread_field).replace(b'dirty="0"', b'dirty="1"')
    assert written[4] == ('</hp:run><hp:run charPrIDRef="2"><hp:t>부산<hp:nbSpace/>시</hp:t></hp:run>'
                          '<hp:run charPrIDRef="0">').encode()
    assert written[5] == b""
    assert written[6] == begin_tag(received_part, box).replace(b'value="UNCHECKED"', b'value="CHECKED"')
    assert b"<hp:linesegarray>" in out_part[out_part.index(b'<hp:p id="4"'):]
    assert result["notes"] == ["2 fields filled, 1 checkbox set; Contents/section0.xml rewritten, every other part "
                               "kept as received"]
    round_trips(folder, out)
    opens_in_hangul(out)

    (folder / "content.html").write_text(html.replace('data-name="주소">서울</span>', 'data-name="주소">a\tb</span>'),
                                         "utf-8")
    with pytest.raises(ReceivedFileError, match=r'field /2/0/1 "a\\x09b".*a 누름틀 holds no tab'):
        exported(folder, "tab.hwpx")


def begin_tag(data: bytes, found) -> bytes:
    return data[found.start:found.tag_end]


def test_a_hwp_import_exports_as_hwpx(tmp_path):
    """Catches: an .hwp import refused at export or written as .hwp; the converted file's edit
    lost."""
    document = hwpx.HwpxDocument.new()
    document.add_paragraph("Hello from hwp")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # python-hwpx's own notes on writing .hwp, not the code under test
        received = document.to_bytes(format="hwp")
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # the import and the export warn of nothing
        folder = received_folder(tmp_path, received, "공문.hwp", accept_loss=True)
    assert (folder / "received.hwpx").exists()
    edited(folder, ("Hello from hwp", "Hello from hwpx"))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out, result = exported(folder)
    assert result["format"] == "hwpx" and out[:2] == b"PK"
    assert entries(out)["mimetype"][1] == b"application/hwp+zip"
    opens_in_hangul(out)
    round_trips(folder, out)


@pytest.mark.parametrize("failure", [{"blocking_package_errors": ("broken",)},
                                     {"reopen_ok": False, "reopen_error": "ValueError: broken"}])
def test_a_file_the_check_refuses_is_not_written(tmp_path, monkeypatch, failure):
    """Catches: the Hangul open check skipped for an edited Hangul file, or the file written
    before it ran; a check that reads only one of its two failures (a blocking package error,
    or the document not opening again). The received file passes the stand-in check, so the
    failure is the export's own."""
    received = hangul_hwpx(first(r(t("Text")), id=1))
    folder = received_folder(tmp_path, received)
    edited(folder, (">Text<", ">Other<"))
    clean = {"blocking_package_errors": (), "reopen_ok": True, "reopen_error": None}
    monkeypatch.setattr(hwpx, "validate_editor_open_safety", lambda data: types.SimpleNamespace(
        **{**clean, **({} if data == received else failure)}))
    with pytest.raises(ReceivedFileError, match="^the hwpx failed Hangul's open check:"):
        exported(folder)
    assert not (folder.parent / "out.hwpx").exists()


def test_an_error_the_received_file_already_has_does_not_refuse_its_edit(tmp_path):
    """Catches: the open check refusing every edit of a received file python-hwpx already
    flags (here a line cache without textpos, which Hangul opened), so such a file could never
    be exported edited; an error the export adds still refuses (the test above)."""
    flagged = LINESEG.replace('textpos="0" ', "")
    received = hangul_hwpx(first(r(t("Text")), id=1) + p(r(t("Other")), id=2, extra=flagged))
    report = hwpx.validate_editor_open_safety(received)
    assert any("textpos" in issue.message for issue in report.blocking_package_errors)
    folder = received_folder(tmp_path, received)
    edited(folder, (">Text<", ">New text<"))
    out, _ = exported(folder)
    round_trips(folder, out)


def test_text_inside_another_authors_tracked_change_is_refused(tmp_path):
    """The Hangul form of the Word export's Important: a tracked insertion running from one
    paragraph into a later one holds the paragraphs between, which show no mark. Catches: such
    a paragraph rewritten, or a paragraph added inside the range, so the agent's text would be
    accepted or rejected as the other author's."""
    begin = t('보존<hp:insertBegin Id="1" TcId="1" paraend="1"/>새 글')
    end = t('끝<hp:insertEnd Id="1" TcId="1" paraend="0"/>뒤')
    data = hangul_hwpx(first(r(t("Before")), id=1) + p(r(begin), id=2) + p(r(t("inside")), id=3)
                       + p(r(end), id=4) + p(r(t("after")), id=5))
    folder = received_folder(tmp_path, data)
    original = content_of(folder)
    edited(folder, (">inside<", ">changed<"), (">after<", ">later<"))
    with pytest.raises(ReceivedFileError) as refused:
        exported(folder)
    assert str(refused.value) == ('paragraph /2 "inside" lies inside another author\'s tracked change; accept or '
                                  "reject it in Hangul first")
    inside = re.search(r'<p data-src="/2".*?</p>', original).group()
    (folder / "content.html").write_text(original.replace(inside, inside + "<p>new</p>"), "utf-8")
    with pytest.raises(ReceivedFileError, match=r'the new paragraph "new" lies inside another author\'s tracked'):
        exported(folder)
    after = re.search(r'<p data-src="/4".*?</p>', original).group()
    (folder / "content.html").write_text(original.replace(after, after + "<p>new</p>"), "utf-8")
    out, _ = exported(folder)
    round_trips(folder, out)


BOOKMARK = '<hp:ctrl><hp:bookmark name="here"/></hp:ctrl>'
MIDDLE = t("left ") + BOOKMARK + t(" mid ") + BOOKMARK.replace("here", "there") + t(" right")


def test_a_run_keeps_its_controls_and_untouched_text(tmp_path):
    """Review Focus. Catches: a run holding a control (here a bookmark between two stretches of
    text) rewritten whole or moved when the text on one side of the control changes, so the
    control's bytes change; the other stretch's hp:t rewritten; text typed after the run
    written inside it instead of in a run of its own; a run group the edit did not reach (the
    no-break space and single quotes) rewritten."""
    data = hangul_hwpx(first(r(t("left ") + BOOKMARK + t(" right")), ODD_RUN, id=1))
    folder = received_folder(tmp_path, data)
    html = content_of(folder)
    assert '<span data-run="/0/1">left <span data-src="/0/1/1" data-locked="bookmark"></span> right</span>' in html
    edited(folder, ("> right</span>", "> right side</span><b>!</b>"))
    out, _ = exported(folder)
    received_part, out_part = part(data), part(out)
    right, cache = spans(received_part, (0, 1, 2), lineseg_of(received_part, (0,)))
    written = outside(received_part, out_part, [(right.start, right.end), (right.end, right.end + len(b"</hp:run>")),
                                                (cache.start, cache.end)])
    assert written == [b"</hp:run><hp:run charPrIDRef=\"0\"><hp:t> right side</hp:t></hp:run>"
                       b"<hp:run charPrIDRef=\"1\"><hp:t>!</hp:t></hp:run>", b""]
    assert (received_part[:right.start] + b"</hp:run>").replace(b"<hp:t> right</hp:t>", b"") in out_part
    round_trips(folder, out)

    # Text between two controls of one run is written into that run, in its look.
    folder = received_folder(tmp_path / "middle", hangul_hwpx(first(r(MIDDLE), id=1)))
    edited(folder, ("> mid <", "> mid, <"))
    out, _ = exported(folder)
    assert (BOOKMARK + "<hp:t> mid, </hp:t>" + BOOKMARK.replace("here", "there")).encode() in part(out)
    round_trips(folder, out)


def test_a_new_paragraph_in_a_cell_and_one_after_a_table(tmp_path):
    """Catches: a paragraph added to a cell put outside its hp:subList, the cell's last
    paragraph deleted, a new paragraph after a table put inside the paragraph holding it or
    between that paragraph and its table."""
    data = hangul_hwpx(CELLS)
    folder = received_folder(tmp_path, data)
    original = content_of(folder)
    kim = re.search(r'<p data-src="/1/0/0/4/1/0/0">.*?</p>', original).group()
    edited(folder, (kim, kim + "<p>Park</p>"), ("</table>", "</table><p>Under the table</p>"))
    out, _ = exported(folder)
    root = etree.fromstring(part(out))
    sublist = root.find(f".//{{{HP}}}tc[2]/{{{HP}}}subList")
    assert ["".join(paragraph.itertext()) for paragraph in sublist] == ["Kim", "Park"]
    assert ["".join(paragraph.itertext()) for paragraph in root.findall(f"{{{HP}}}p")][2:] == [
        "Under the table", "After the table"]
    round_trips(folder, out)
    opens_in_hangul(out)

    (folder / "content.html").write_text(original.replace(kim, ""), "utf-8")
    with pytest.raises(ReceivedFileError, match=r'^paragraph /1/0/0/4/1/0/0 "Kim" cannot be deleted: it is the last '
                                                r"paragraph of cell /1/0/0/4/1"):
        exported(folder, "x.hwpx")


SHOWN_TABLE = first(r(t("Before")), id=1) + p(r(t("text beside ") + table([["a"]])), id=2)


@pytest.mark.parametrize(("body", "edit", "message"), [
    (first(r(t("a<hp:fwSpace/>b")), id=1), ("a<span", "c<span"),
     r'^paragraph /0 "a　b": its text beside /0/1/0/0 shares an hp:t with that mark and cannot be rewritten'),
    (first(r(MIDDLE), id=1), ("> mid <", "> <b>mid</b> <"),
     r'^paragraph /0 "left  mid  right": text between two controls of run /0/1 takes that run\'s look'),
    (first(r(t("x")), id=1) + p(r(t("y") + story("footer", "BOTH", p(r(t("foot")), id=9))), id=2),
     ("REGEX", r'<p data-src="/1">.*?</p>', ""),
     r'^paragraph /1 "y" cannot be deleted: it holds the section\'s header or footer'),
    (SHOWN_TABLE, ("REGEX", r"<table.*?</table>", ""),
     r"^table /1/0/1 \"a\" cannot be deleted: paragraph /1 shows it as a locked item beside its text"),
    (SHOWN_TABLE, ("REGEX", r'(<p data-src="/1">.*?</p>)', r"\1<p>between</p>"),
     r'^the new paragraph "between" cannot stand after /1: the paragraph holding it holds a table after it'),
    (first(r(t("words"), char="9"), id=1), (">words<", "><b>words</b><"),
     r'^paragraph /0 "words": "words" cannot take its look: the received run\'s character shape is not in the header'),
    (first(r(t("words")), id=1), ('<span data-run="/0/1">words</span>', '<span data-run="/0/7">words</span>'),
     r'^paragraph /0 "words": run /0/7 is not a run of the received paragraph'),
    (first(r(t("words")), id=1), (">words<", '><span style="font-size: 0.5pt">words</span><'),
     r"^paragraph /0 \"words\": font-size 0.5pt cannot be written back"),
    (first(r(t("a<hp:fwSpace/>b")), id=1),
     ('<span data-run="/0/1">a<span data-src="/0/1/0/0" data-locked="mark">　</span>b</span>',
      '<span data-run="/0/1">a</span>Z<span data-run="/0/1"><span data-src="/0/1/0/0" data-locked="mark">　</span>'
      'b</span>'),
     r'^paragraph /0 "a　b": new text cannot stand inside the hp:t of a mark'),
    (first(r(t("Before")), id=1) + p(r(table([["a"], ["b"]])), id=2),
     ("REGEX", r"<tr .*</tr>", ""), r'^table /1/0/0 "a b": its last row cannot be deleted; delete the table instead'),
    (first(r(t("x") + story("header", "BOTH", p(r(t("head")), id=9))), id=1),
     ("REGEX", r'(<header data-src="[^"]*">).*?(</header>)', r"\1\2"),
     r'^paragraph /0/1/1/0/0/0 "head" cannot be deleted: it is the last paragraph of the story /0/1/1/0'),
    (first(r(t("Before")), id=1) + p(r(table([["x"]]).replace(p(r(t("x"))), p(r(table([["inner"]]))))), id=2),
     ("REGEX", r'<table data-src="/1/0/0/4/0/0/0/0/0">.*?</table>', ""),
     r'^table /1/0/0/4/0/0/0/0/0 "inner" cannot be deleted with the paragraph holding it: that is the last '
     "paragraph of its cell"),
])
def test_what_cannot_be_written_back_fails_and_writes_nothing(tmp_path, body, edit, message):
    """Catches: each refusal missing, so Hangul gets a file where a mark's text was rewritten
    around it, an agent's look inside a run's controls, a section without its footer, a table
    gone from a paragraph that still shows it, or a paragraph between another and the table it
    holds."""
    folder = received_folder(tmp_path, hangul_hwpx(body))
    if edit[0] == "REGEX":
        (folder / "content.html").write_text(re.sub(edit[1], edit[2], content_of(folder), count=1, flags=re.S),
                                             "utf-8")
    else:
        edited(folder, edit)
    with pytest.raises(ReceivedFileError, match=message):
        exported(folder)
    assert not (folder.parent / "out.hwpx").exists()


def test_every_refused_block_is_named(tmp_path):
    """Catches: the export stopping at the first block it refuses, so the agent fixes one and
    meets the next."""
    body = (first(r(t("a<hp:fwSpace/>b")), id=1) + p(r(MIDDLE), id=2)
            + p(r(t("y") + story("footer", "BOTH", p(r(t("foot")), id=9))), id=3))
    folder = received_folder(tmp_path, hangul_hwpx(body))
    html = content_of(folder).replace("a<span", "c<span").replace("> mid <", "> <b>mid</b> <")
    (folder / "content.html").write_text(re.sub(r'<p data-src="/2">.*?</p>', "", html, flags=re.S), "utf-8")
    with pytest.raises(ReceivedFileError) as refused:
        exported(folder)
    lines = str(refused.value).splitlines()
    assert [line.split(" ", 2)[1] for line in lines] == ["/0", "/1", "/2"], lines


# The central promise over seeded edits.

PROMPT = ("<hp:run charPrIDRef='0'><hp:t>성명: </hp:t>" + click_here("7", "성명", "이름을 쓰세요") + t("이름을 쓰세요")
          + field_end("7") + t(" (인)") + "</hp:run>")
SPREAD = r(t("주소: ") + click_here("8", "주소")) + r(t("서울"), char="2") + r(field_end("8") + t(" 끝"))
BASE = (
    p(r(SECT_PR + COLPR + story("header", "BOTH", p(r(t("머리말 글")), id=20) + p(r(t("둘째 줄"), char="1"), id=21))),
      r(t("제목 Title")), r(t(" bold"), char="1"), id=1)
    + p(*[r(t(f"w{n} ")) for n in range(6)], ODD_RUN, r(t("tail words"), char="2"), id=2)
    + p(r(MIDDLE), r(t(" after the run")), id=3)
    + p(PROMPT, id=4)
    + p(SPREAD, id=5)
    + p(r(BOX + t(" 동의합니다")), r(t(" other words"), char="1"), id=6)
    + p(r(table([["Name", "Kim"], ["Age", "41"], ["Town", "Seoul"]])), id=7)
    + p(r(t("tab<hp:tab/>and<hp:lineBreak/>break<hp:nbSpace/>space")), id=8)
    + p(r(t("last body words")), id=9)
    + p(r(t("struck shaded words"), char="3"), id=10))
#: The head with a fourth, struck and shaded character shape, which BASE's last paragraph is in.
SEEDED_HEADER = (HEADER.replace('<hh:charProperties itemCnt="3">', '<hh:charProperties itemCnt="4">')
                 .replace("</hh:charProperties>", struck_char_pr(3) + "</hh:charProperties>"))
SECOND = first(r(t("둘째 구역")), id=1) + p(r(t("second section words"), char="2"), id=2)
#: Text a seeded edit writes: Latin, Hangul, escaped markup characters and a no-break space.
WORDS = ["new", "words", "한글", "&lt;tag&gt;", "&amp;", "&quot;q&quot;", "a&#160;b", "x"]
KINDS = ("text", "restyle", "add paragraph", "delete paragraph", "add row", "delete row", "fill field", "tick")
PARAGRAPH = r'<p data-src="((?:Contents/section1\.xml#)?/\d+)"([^>]*)>(.*?)</p>'


def seeded_edit(html: str, rng: random.Random, kind: str) -> tuple[str, tuple[str, str, str]]:
    """One edit of *kind*: the new content and what it reaches, as (part, address, how): how is
    "run" (a run group or run and its paragraph's line caches), "field" (a 누름틀 from its begin
    to its end, and the caches), "tag" (an element's start tag), "after" (the empty place after a
    paragraph), "element" (a paragraph), "add row" or "delete row" (the table from the row on and
    its start tag, and the caches)."""
    def words() -> str:
        return " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 3)))

    if kind in ("text", "restyle"):
        found = list(re.finditer(r'<span data-run="([^"]+)"((?: style="[^"]*")?)>([^<]{2,})</span>', html))
        if kind == "text":
            # Text after a control or field inside a run's span, which the run keeps.
            found += list(re.finditer(r'data-(?:locked|field)="[^"]*"[^>]*>[^<]*</span>([^<]{2,})(?=<)', html))
        found = rng.choice(found)
        if found.re.groups == 1:
            run = re.findall(r'<span data-run="([^"]+)"', html[:found.start()])[-1]
            new = found.group()[:found.start(1) - found.start()] + words()
            return html[:found.start()] + new + html[found.end():], (parse_address(run, MAIN).part, run, "run")
        text = found.group(3)
        if kind == "text":
            new = words()
        else:
            cut = rng.randint(1, len(text) - 1)
            tag = rng.choice(["b", "i", "u", "sup", 'span style="color: #3366FF"', 'span style="font-size: 15pt"',
                              'span style="text-decoration: line-through"', 'span style="background-color: #FFFF00"'])
            new = f"{text[:cut]}<{tag}>{text[cut:]}</{tag.split()[0]}>"
            if "&" in text:  # an entity cut in two is no longer one
                new = f"<{tag}>{text}</{tag.split()[0]}>"
        where = (parse_address(found.group(1), MAIN).part, found.group(1), "run")
        return html.replace(found.group(), f'<span data-run="{found.group(1)}"{found.group(2)}>{new}</span>'), where
    if kind in ("add paragraph", "delete paragraph"):
        paragraphs = [found for found in re.finditer(PARAGRAPH, html)
                      if kind == "add paragraph" or not re.search("data-locked|data-field", found.group(3))]
        found = rng.choice(paragraphs)
        where = (parse_address(found.group(1), MAIN).part, found.group(1), "element" if kind[0] == "d" else "after")
        if kind == "delete paragraph":
            return html.replace(found.group(), ""), where
        return html.replace(found.group(), f"{found.group()}<p{found.group(2)}>{words()}</p>"), where
    if kind in ("add row", "delete row"):
        found = rng.choice(list(re.finditer(r'<tr data-src="([^"]+)">(.*?)</tr>', html)))
        if kind == "delete row":
            return html.replace(found.group(), ""), (MAIN, found.group(1), kind)
        copy = ADDRESS.sub("", re.sub(r'<p data-src="[^"]*"([^>]*)>.*?</p>', lambda m: f"<p{m.group(1)}>{words()}</p>",
                                      found.group()))
        return html.replace(found.group(), found.group() + copy), (MAIN, found.group(1), kind)
    if kind == "fill field":
        found = rng.choice(list(re.finditer(r'<span data-src="([^"]+)" data-field="text"([^>]*)>([^<]*)</span>', html)))
        new = found.group().replace(f">{found.group(3)}</span>", f">{words()}</span>")
        return html.replace(found.group(), new), (MAIN, found.group(1), "field")
    found = rng.choice(list(re.finditer(r'<input type="checkbox" data-src="([^"]+)"[^>]*>', html)))
    new = found.group().replace(" checked>", ">") if " checked>" in found.group() else found.group()[:-1] + " checked>"
    return html.replace(found.group(), new), (MAIN, found.group(1), "tag")


def caches(root, paragraph) -> list:
    """The line caches an edit of *paragraph*'s text drops: its own and those of the paragraphs
    holding its cell."""
    found = []
    while paragraph is not None:
        found += paragraph.findall(f"{{{HP}}}linesegarray")
        box = paragraph.getparent().getparent()
        paragraph = next(box.iterancestors(f"{{{HP}}}p"), None) if box is not None and box.tag == f"{{{HP}}}tc" \
            else None
    return found


def reach(data: bytes, address: str, how: str) -> list[tuple[int, int]]:
    """The byte ranges of *data* an edit of *how* at *address* may change."""
    found = parse_address(address, MAIN)
    root = etree.fromstring(data)
    element = element_at(root, found.path)
    last = element_at(root, (*found.path[:-1], found.last)) if found.last is not None else element
    paths = {"start": found.path, "last": path_of(last)}
    paragraph = next(element.iterancestors(f"{{{HP}}}p"), None) if how != "element" else element
    if how in ("add row", "delete row"):
        paths["table"] = path_of(element.getparent())
    if how == "field":
        ends = [end for end in paragraph.iter(f"{{{HP}}}fieldEnd")
                if end.get("beginIDRef") == element[0].get("id")]
        paths["last"] = path_of(ends[0].getparent())
    held = caches(root, paragraph) if how in ("run", "field") else caches(root, paragraph)[1:] \
        if how != "add row" and how != "delete row" else caches(root, next(element.iterancestors(f"{{{HP}}}p")))
    for n, cache in enumerate(held if how not in ("tag", "after", "element") else []):
        paths[f"cache{n}"] = path_of(cache)
    spans = element_spans(data, set(paths.values()))
    at = {name: spans[value] for name, value in paths.items()}
    ranges = [(at[name].start, at[name].end) for name in at if name.startswith("cache")]
    if how in ("run", "field", "element"):
        ranges.append((at["start"].start, at["last"].end))
    elif how == "tag":
        ranges.append((at["start"].start, at["start"].tag_end))
    elif how == "after":
        ranges.append((at["start"].end, at["start"].end))
    else:
        table = at["table"]
        ranges += [(table.start, table.tag_end), (at["start"].end if how == "add row" else at["start"].start, table.end)]
    return ranges


def check_reach(data: bytes, out: bytes, result: dict, part_name: str, address: str, how: str) -> None:
    assert part_name in result["parts"] and set(result["parts"]) <= {part_name, HEAD}, result["parts"]
    kept_entries(data, out, set(result["parts"]))
    outside(part(data, part_name), part(out, part_name), reach(part(data, part_name), address, how))
    if HEAD in result["parts"]:
        before, _, after = char_properties(data)
        new_before, _, new_after = char_properties(out)
        assert (new_before, new_after) == (before, after)


def test_each_single_edit_changes_only_what_it_reaches(tmp_path):
    """The central promise, over 96 seeded single edits (text in a run group or beside a
    control, a restyle, a paragraph or row added or deleted, a 누름틀 filled, a checkbox ticked)
    on a Hangul file holding the Review Focus shapes, a header story and a second section: each
    untouched entry keeps its ZipInfo, bytes and place; the changed part keeps every byte outside
    the run, field, start tag, paragraph or row the edit reaches and the line caches it drops;
    header.xml changes inside hh:charProperties only; and the export imports again as the edited
    content. Catches: any edit writing more than it reaches (a neighbouring run or control, the
    paragraph, a neighbour's cache, the part); an insertion at the wrong place; an edit the
    export loses or writes otherwise than the page shows it; an edit refused that should be
    written (every seed must be accepted)."""
    data = hangul_hwpx(BASE, sections=[SECOND], header=SEEDED_HEADER)
    folder = received_folder(tmp_path, data)
    original = content_of(folder)
    accepted = {kind: 0 for kind in KINDS}
    for seed in range(96):
        rng = random.Random(seed)
        kind = KINDS[seed % len(KINDS)]
        html, (part_name, address, how) = seeded_edit(original, rng, kind)
        (folder / "content.html").write_text(html, "utf-8")
        out, result = exported(folder, f"out{seed}.hwpx")
        assert shape(reimported(out)) == shape(html), (seed, kind)
        accepted[kind] += 1
        if not result["parts"]:  # a restyle to the look the text has
            assert out == data
            continue
        check_reach(data, out, result, part_name, address, how)
    assert accepted == {kind: 12 for kind in KINDS}


def test_several_edits_at_once_change_only_what_they_reach(tmp_path):
    """48 seeds of two to four edits of any kinds in one export (so a text edit and a fill in one
    paragraph, or a deletion and an addition at one anchor, meet). Every export imports again as
    the edited content, with every part it does not name kept as received and Hangul's open
    check passed. Catches: edits that are right alone and wrong together (an insertion against a
    removed anchor, a field and its paragraph's runs rewritten over each other, a line cache
    removed twice, rows added and deleted in one table numbered twice)."""
    data = hangul_hwpx(BASE, sections=[SECOND], header=SEEDED_HEADER)
    folder = received_folder(tmp_path, data)
    original = content_of(folder)
    accepted, refused = 0, []
    for seed in range(48):
        rng = random.Random(1000 + seed)
        html = original
        for _ in range(rng.randint(2, 4)):
            try:
                html = seeded_edit(html, rng, rng.choice(KINDS))[0]
            except IndexError:  # nothing of that kind is left to edit
                continue
        (folder / "content.html").write_text(html, "utf-8")
        try:
            out, result = exported(folder, f"out{seed}.hwpx")
        except ReceivedFileError as error:
            refused.append(str(error))
            continue
        kept_entries(data, out, set(result["parts"]))
        assert shape(reimported(out)) == shape(html), seed
        accepted += 1
    assert (accepted, refused) == (48, [])


COST = """
import sys, time, tempfile
from pathlib import Path
sys.path.insert(0, {root!r})
from tests.received import SECT_PR, hangul_hwpx, peak_mib
from html_mcp_web.received.importer import import_file
from html_mcp_web.received.export import export_received
import hwpx
open_check, checking = [0.0], hwpx.validate_editor_open_safety
def timed(*args, **keywords):
    started = time.perf_counter()
    try:
        return checking(*args, **keywords)
    finally:
        open_check[0] += time.perf_counter() - started
hwpx.validate_editor_open_safety = timed
paragraphs = {paragraphs}
cache = ('<hp:linesegarray><hp:lineseg textpos="0" vertpos="0" vertsize="1000" textheight="1000" baseline="850" '
         'spacing="600" horzpos="0" horzsize="42520" flags="393216"/></hp:linesegarray>')
body = ('<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0"><hp:run '
        'charPrIDRef="0">' + SECT_PR + '</hp:run>' + cache + '</hp:p>' + "".join(
            '<hp:p id="{{0}}" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
            '<hp:run charPrIDRef="1"><hp:t>Paragraph {{0}} has </hp:t></hp:run><hp:run charPrIDRef="0">'
            '<hp:t>some words</hp:t></hp:run>{{1}}</hp:p>'.format(n + 1, cache) for n in range(paragraphs)))
data = hangul_hwpx(body)
tags = body.count("<")
del body
with tempfile.TemporaryDirectory(dir={cache_dir!r}) as project:
    project = Path(project)
    folder = project / import_file(project, project / "c.yaml", data, "big.hwpx", native=False)["folder"]
    content = (folder / "content.html").read_text("utf-8")
    target = '<span data-run="/{{0}}/1">some words</span>'.format(paragraphs // 2)
    assert content.count(target) == 1
    (folder / "content.html").write_text(content.replace(target, target.replace("some", "other")), "utf-8")
    del content
    started = time.perf_counter()
    result = export_received(folder, folder / "content.html", project / "out.hwpx")
    seconds = time.perf_counter() - started
print(len(data), tags, round(seconds, 1), round(open_check[0], 1), peak_mib())
print(result["notes"][0])
"""


@pytest.mark.timeout(600)
def test_a_large_document_with_one_word_changed_exports_in_bounded_time_and_memory(tmp_path):
    """Hostile cost. Catches: an export whose cost for one change grows faster than the
    document (the whole part rewritten, a tree kept twice, a scan per paragraph, a header
    canonicalised per run). 50,000 paragraphs with line caches (about 650,000 tags) with one
    word changed: the export (comparison, patch, splice check, rezip, read-back, Hangul's open
    check) runs in a fresh process so its peak RSS is its own. Measured alone: 40,000
    paragraphs 29.5 s and 773 MiB (17.6 s and 670 MiB without the open check), 80,000
    paragraphs 68.9 s and 1,484 MiB."""
    root = str(Path(__file__).resolve().parent.parent)
    done = subprocess.run([sys.executable, "-c", COST.format(root=root, cache_dir=str(tmp_path), paragraphs=50_000)],
                          capture_output=True, text=True, timeout=900, cwd=root)
    assert done.returncode == 0, done.stderr[-3000:]
    sizes, notes = done.stdout.strip().splitlines()
    _, tags, seconds, open_check, peak_mib = sizes.split()
    assert int(tags) > 600_000
    assert notes == "1 paragraph changed; Contents/section0.xml rewritten, every other part kept as received"
    spent = f"{seconds} s ({open_check} s of it Hangul's open check), peak {peak_mib} MiB"
    # The open check is python-hwpx's, which every Hangul export runs, and is bounded apart: on a
    # macOS runner busy with a full shard it took 214 s of 256 (16 s of 36 alone on Linux), the
    # export's own work 42 s.
    assert float(seconds) - float(open_check) < 90, spent
    assert float(open_check) < 360, spent
    assert_peak_under(peak_mib, 1300, spent)


def test_an_empty_run_typed_into_takes_its_look_and_a_cleared_paragraph_keeps_a_run(tmp_path):
    """Catches: text typed into an empty received run (shown as an empty span) written in another
    look, or beside the empty run left behind; a paragraph whose text is all deleted left without
    an hp:run, which Hangul writes even for an empty paragraph."""
    data = hangul_hwpx(first(r(t("Text")), r("", char="2"), id=1) + p(r(t("gone")), id=2))
    folder = received_folder(tmp_path, data)
    edited(folder, ('<span data-run="/0/2" style="color: #FF0000"></span>',
                    '<span data-run="/0/2" style="color: #FF0000">red</span>'), ('<span data-run="/1/0">gone</span>', ""))
    out, _ = exported(folder)
    out_part = part(out)
    assert b'<hp:run charPrIDRef="0"><hp:t>Text</hp:t></hp:run><hp:run charPrIDRef="2"><hp:t>red</hp:t></hp:run>' \
        in out_part
    assert b'<hp:run charPrIDRef="2"></hp:run>' not in out_part
    assert b'<hp:p id="2" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">' \
           b'<hp:run charPrIDRef="0"><hp:t/></hp:run></hp:p>' in out_part
    round_trips(folder, out)
    opens_in_hangul(out)


def test_a_deleted_table_goes_with_its_paragraph_only_when_that_holds_nothing_else(tmp_path):
    """Catches: a deleted table's paragraph left empty behind it (the page would gain an empty
    paragraph), or removed with another table it holds; the paragraph that stays keeping the
    cache of a line as tall as the table; a table deleted from a paragraph that also holds the
    section's footer, which would stay as an empty paragraph the page does not show."""
    data = hangul_hwpx(first(r(t("Before")), id=1) + p(r(table([["a"]])), id=2)
                       + p(r(table([["b"]]) + table([["c"]])), id=3)
                       + p(r(story("footer", "BOTH", p(r(t("foot")), id=9)) + table([["d"]])), id=4)
                       + p(r(t("After")), id=5))
    folder = received_folder(tmp_path, data)
    original = content_of(folder)
    tables = {text: re.search(f'<table data-src="[^"]*">(?:(?!</table>).)*>{text}<.*?</table>', original).group()
              for text in "abcd"}
    edited(folder, (tables["a"], ""), (tables["b"], ""))
    out, result = exported(folder)
    received_part, out_part = part(data), part(out)
    holder, table_b, cache = spans(received_part, (1,), (2, 0, 0), lineseg_of(received_part, (2,)))
    assert outside(received_part, out_part, [(holder.start, holder.end), (table_b.start, table_b.end),
                                             (cache.start, cache.end)]) == [b"", b"", b""]
    assert result["notes"][0].startswith("2 tables deleted;")
    round_trips(folder, out)
    opens_in_hangul(out)

    (folder / "content.html").write_text(original.replace(tables["d"], ""), "utf-8")
    with pytest.raises(ReceivedFileError, match=r'^table /3/0/1 "d" cannot be deleted: paragraph /3 holding it holds '
                                                "what the page does not show"):
        exported(folder, "x.hwpx")


BEGIN = t('x<hp:insertBegin Id="1" TcId="1" paraend="0"/>y')
END = t('z<hp:insertEnd Id="1" TcId="1" paraend="0"/>w')


def tables_of(folder: Path) -> dict[str, str]:
    html = content_of(folder)
    return {text: re.search(f'<table data-src="[^"]*">(?:(?!</table>).)*?>{text}</span>.*?</table>', html).group()
            for text in re.findall(r'<table data-src="[^"]*">.*?<span data-run="[^"]*">([^<]*)</span>', html)}


def test_a_table_inside_another_authors_tracked_change_is_not_deleted(tmp_path):
    """The Word export's Important in Hangul form. Catches: a table inside a tracked insertion
    that opens in the paragraph holding it deleted untracked (the paragraph holds a second
    table, so it is not removed with it), so accepting the insertion no longer gives the table
    the other author inserted; a tracked holder paragraph named as holding a header, footer or
    control; a table before the range in the same paragraph refused."""
    inside = hangul_hwpx(first(r(t("Before")), id=1) + p(r(BEGIN), r(table([["a"]])), r(table([["b"]])), r(END), id=2))
    folder = received_folder(tmp_path / "inside", inside)
    edited(folder, (tables_of(folder)["a"], ""))
    with pytest.raises(ReceivedFileError, match=r'^table /1/1/0 "a" lies inside another author\'s tracked change; '
                                                "accept or reject it in Hangul first$"):
        exported(folder)

    before = hangul_hwpx(first(r(t("Before")), id=1) + p(r(table([["a"]])), r(BEGIN), r(table([["b"]])), r(END), id=2))
    folder = received_folder(tmp_path / "before", before)
    original, tables = content_of(folder), tables_of(folder)
    edited(folder, (tables["a"], ""))
    out, _ = exported(folder)
    round_trips(folder, out)
    (folder / "content.html").write_text(original.replace(tables["b"], ""), "utf-8")
    with pytest.raises(ReceivedFileError, match=r'^table /1/2/0 "b" lies inside another author\'s tracked change'):
        exported(folder, "b.hwpx")

    alone = hangul_hwpx(first(r(t("Before")), id=1) + p(r(table([["a"]])), r(BEGIN), r(END), id=2))
    folder = received_folder(tmp_path / "alone", alone)
    edited(folder, (tables_of(folder)["a"], ""))
    with pytest.raises(ReceivedFileError, match=r'^table /1/0/0 "a" cannot be deleted: paragraph /1 holding it holds '
                                                "another author's tracked change"):
        exported(folder)


@pytest.mark.parametrize(("size", "height"), [("9.3", "930"), ("8.2", "820"), ("16.4", "1640"), ("10.25", "1025")])
def test_a_size_in_tenths_or_hundredths_of_a_point_is_written(tmp_path, size, height):
    """Catches: pt × 100 compared exactly, so 9.3pt (930.0000000000001 in binary) and 34 other
    one-decimal sizes up to 30pt are refused as not a hundredth of a point; a height written
    that char_marks does not read back as the size asked for."""
    folder = received_folder(tmp_path, hangul_hwpx(first(r(t("words")), id=1)))
    edited(folder, (">words<", f'><span style="font-size: {size}pt">words</span><'))
    out, _ = exported(folder)
    assert charprs(out)[3].get("height") == height
    round_trips(folder, out)


def test_recoloured_underlined_text_takes_its_line_in_the_new_colour(tmp_path):
    """Catches: a colour change on underlined text leaving the underline in the old colour, so
    Hangul draws a red line under blue text while the page draws it blue."""
    underlined = _char_pr(2, "#FF0000", False).replace('<hh:underline type="NONE" shape="SOLID" color="#000000"/>',
                                                       '<hh:underline type="BOTTOM" shape="SOLID" color="#FF0000"/>')
    header = HEADER.replace(_char_pr(2, "#FF0000", False), underlined)
    folder = received_folder(tmp_path, hangul_hwpx(first(r(t("words"), char="2"), id=1), header=header))
    edited(folder, ('style="text-decoration: underline; color: #FF0000">words<',
                    'style="text-decoration: underline; color: #3366FF">words<'))
    out, _ = exported(folder)
    new = charprs(out)[3]
    assert new.get("textColor") == "#3366FF"
    assert new.find(f"{{{HH}}}underline").attrib == {"type": "BOTTOM", "shape": "SOLID", "color": "#3366FF"}
    round_trips(folder, out)


def test_typed_text_takes_no_strike_shade_or_effect_from_its_neighbour(tmp_path):
    """Task 14b. Catches: text typed beside a struck, shaded, embossed and outlined run copying
    its hh:strikeout, shadeColor, hh:emboss, hh:outline, hh:shadow or symMark, so Hangul strikes,
    shades or embosses what the page shows plain; (fix round) its hh:offset, which raises the
    text off the baseline the page draws it on, or its borderFillIDRef, a character border or
    background the page does not draw; the stripped copy appended again when the header already
    holds that shape (charPr 0 here)."""
    fancy = (struck_char_pr(2).replace('symMark="NONE"', 'symMark="DOT_ABOVE"')
             .replace('borderFillIDRef="2"', 'borderFillIDRef="1"')
             .replace('<hh:offset hangul="0"', '<hh:offset hangul="20"')
             .replace('<hh:outline type="NONE"/>', '<hh:outline type="SOLID"/>')
             .replace('<hh:shadow type="NONE"', '<hh:shadow type="DROP"')
             .replace("</hh:charPr>", "<hh:emboss/></hh:charPr>"))
    header = HEADER.replace(_char_pr(2, "#FF0000", False), fancy)
    data = hangul_hwpx(first(r(t("struck"), char="2"), id=1), header=header)
    folder = received_folder(tmp_path, data)
    assert ('<span data-run="/0/1" style="text-decoration: line-through; background-color: #FFFF00">struck</span>'
            in content_of(folder))
    edited(folder, (">struck</span>", ">struck</span> typed"))
    out, result = exported(folder)
    assert result["parts"] == [MAIN]
    assert b'<hp:run charPrIDRef="2"><hp:t>struck</hp:t></hp:run><hp:run charPrIDRef="0"><hp:t> typed</hp:t>' \
        in part(out)
    round_trips(folder, out)


def test_restyling_adds_and_removes_strike_and_shade(tmp_path):
    """Task 14b. Catches: line-through or background-color dropped on export; a strike line
    drawn in another colour than the text, or left in the old colour when struck text is
    recoloured, while the page draws it in the text's; a strike or shade taken off left on; the
    text's own shape losing its effects (outline) when only a mark changes."""
    struck = struck_char_pr(2).replace('<hh:outline type="NONE"/>', '<hh:outline type="SOLID"/>')
    header = HEADER.replace(_char_pr(2, "#FF0000", False), struck)
    data = hangul_hwpx(first(r(t("plain"), char="0"), r(t(" struck"), char="2"), r(t(" again"), char="0"),
                             r(t(" recoloured"), char="2"), id=1), header=header)
    folder = received_folder(tmp_path, data)
    struck = ' style="text-decoration: line-through; background-color: #FFFF00">'
    edited(folder, ('<span data-run="/0/1">plain', '<span data-run="/0/1" style="text-decoration: line-through; '
                                                  'color: #3366FF; background-color: #FFFF00">plain'),
           (struck + " struck", "> struck"),
           (struck + " recoloured", ' style="text-decoration: line-through; color: #3366FF; '
                                    'background-color: #FFFF00"> recoloured'))
    out, _ = exported(folder)
    shapes = charprs(out)
    assert [shape.get("id") for shape in shapes] == ["0", "1", "2", "3", "4", "5"]
    added, cleared, recoloured = shapes[3], shapes[4], shapes[5]
    assert recoloured.find(f"{{{HH}}}strikeout").attrib == {"shape": "SOLID", "color": "#3366FF"}
    assert recoloured.find(f"{{{HH}}}outline").get("type") == "SOLID"
    assert added.find(f"{{{HH}}}strikeout").attrib == {"shape": "SOLID", "color": "#3366FF"}
    assert (added.get("shadeColor"), added.get("textColor")) == ("#FFFF00", "#3366FF")
    assert cleared.find(f"{{{HH}}}strikeout").get("shape") == "NONE" and cleared.get("shadeColor") == "none"
    assert cleared.find(f"{{{HH}}}outline").get("type") == "SOLID"
    assert b'<hp:run charPrIDRef="3"><hp:t>plain</hp:t></hp:run><hp:run charPrIDRef="4"><hp:t> struck</hp:t>' \
        in part(out)
    round_trips(folder, out)
    opens_in_hangul(out)


def test_a_word_comes_off_its_runs_strike_as_a_sibling_span(tmp_path):
    """Task 14b. Catches: one word taken off a struck, underlined run's lines (a second span of
    the same data-run without the declaration) refused, or written in the run's shape."""
    lined = struck_char_pr(2, shade="none").replace('<hh:underline type="NONE"', '<hh:underline type="BOTTOM"')
    header = HEADER.replace(_char_pr(2, "#FF0000", False), lined)
    folder = received_folder(tmp_path, hangul_hwpx(first(r(t("keep this"), char="2"), id=1), header=header))
    whole = '<span data-run="/0/1" style="text-decoration: underline line-through">keep this</span>'
    edited(folder, (whole, whole.replace("keep this", "keep ") + '<span data-run="/0/1">this</span>'))
    out, _ = exported(folder)
    assert b'<hp:run charPrIDRef="2"><hp:t>keep </hp:t></hp:run><hp:run charPrIDRef="0"><hp:t>this</hp:t>' \
        in part(out)
    round_trips(folder, out)


def test_a_new_empty_paragraph_takes_no_strike_shade_or_effect(tmp_path):
    """Task 14b. Catches: an empty paragraph added after a struck, shaded, outlined one taking that
    run's shape whole for its empty run, so text the owner types there in Hangul is struck."""
    fancy = struck_char_pr(2).replace('<hh:outline type="NONE"/>', '<hh:outline type="SOLID"/>')
    header = HEADER.replace(_char_pr(2, "#FF0000", False), fancy)
    data = hangul_hwpx(first(r(t("title")), id=1) + p(r(t("struck"), char="2"), id=2), header=header)
    folder = received_folder(tmp_path, data)
    edited(folder, (">struck</span></p>", ">struck</span></p><p></p>"))
    out, _ = exported(folder)
    added = etree.fromstring(part(out))[2]
    assert [run.get("charPrIDRef") for run in added.findall(f"{{{HP}}}run")] == ["0"]
    round_trips(folder, out)


ZONES = '<hp:cellzoneList><hp:cellzone startRowAddr="1" startColAddr="0" endRowAddr="2" endColAddr="1" ' \
        'borderFillIDRef="1"/></hp:cellzoneList>'


def test_cell_zones_follow_their_rows(tmp_path):
    """Catches: a cell zone (hp:cellzone) left on its old rows when a row goes in before it or
    inside it, so Hangul draws its borders on other cells; a zone whose rows are all deleted
    written with addresses no row has."""
    zoned = table([["a", "b"], ["c", "d"], ["e", "f"], ["g", "h"]]).replace("<hp:tr>", ZONES + "<hp:tr>", 1)
    folder = received_folder(tmp_path, hangul_hwpx(first(r(t("Table:")), id=1) + p(r(zoned), id=2)))
    original = content_of(folder)
    rows = re.findall(r'<tr data-src="[^"]*">.*?</tr>', original)
    new = "<tr><td><p>x</p></td><td><p>y</p></td></tr>"
    (folder / "content.html").write_text(original.replace(rows[0], rows[0] + new).replace(rows[1], rows[1] + new),
                                         "utf-8")
    out, _ = exported(folder)
    zone = etree.fromstring(part(out)).find(f".//{{{HP}}}cellzone")
    assert (zone.get("startRowAddr"), zone.get("endRowAddr")) == ("2", "4")
    round_trips(folder, out)
    opens_in_hangul(out)

    (folder / "content.html").write_text(original.replace(rows[1], "").replace(rows[2], ""), "utf-8")
    with pytest.raises(ReceivedFileError, match=r"^table /1/0/0: every row of its cell zone over rows 1 to 2 was "
                                                "deleted"):
        exported(folder, "x.hwpx")


@pytest.mark.parametrize(("had", "has"), [
    ({"blocking_package_errors": ("lineseg",)}, {"blocking_package_errors": ("lineseg", "lineseg")}),
    ({"reopen_ok": False, "reopen_error": "ValueError: one"}, {"reopen_ok": False, "reopen_error": "ValueError: two"}),
])
def test_an_error_the_export_adds_is_refused_beside_one_the_received_file_has(tmp_path, monkeypatch, had, has):
    """Catches: the received file's errors compared as a set, so a second error of a kind it
    already has (python-hwpx's messages often name no place: one more line cache without
    textpos crashes Hancom) passes; a reopen failure accepted because the received file also
    failed to reopen, for another reason."""
    received = hangul_hwpx(first(r(t("Text")), id=1))
    folder = received_folder(tmp_path, received)
    edited(folder, (">Text<", ">Other<"))
    clean = {"blocking_package_errors": (), "reopen_ok": True, "reopen_error": None}
    monkeypatch.setattr(hwpx, "validate_editor_open_safety", lambda data: types.SimpleNamespace(
        **{**clean, **(had if data == received else has)}))
    with pytest.raises(ReceivedFileError, match="^the hwpx failed Hangul's open check:"):
        exported(folder)
    assert not (folder.parent / "out.hwpx").exists()


def test_a_changed_data_run_is_named_as_the_agents_change(tmp_path):
    """Task 14 deferred minor. Catches: a data-run changed to an address the paragraph does not
    hold refused as the import's fault ("import the file again"), not as an edit to undo."""
    folder = received_folder(tmp_path, hangul_hwpx(p(r(SECT_PR + COLPR + t("하나")))))
    content = (folder / "content.html").read_text("utf-8")
    run = re.search(r'data-run="(/0/0)"', content).group(1)
    edited(folder, (f'data-run="{run}"', 'data-run="/0/9"'))
    with pytest.raises(ReceivedFileError, match=r"run /0/9 is not a run of the received paragraph; write its text "
                                                r"without data-run"):
        exported(folder)


def test_a_new_paragraph_after_an_outline_paragraph_is_written_as_body_text(tmp_path):
    """Final review Minor 4. Catches: a new paragraph right after a Hangul 개요 paragraph cloned
    from it, so the file gained an outline heading drawn plain: it takes the next body
    paragraph's paraPrIDRef."""
    from tests.test_hwpx_import import para_after

    shapes = para_after(1, "PERCENT", 160).replace('<hh:heading type="NONE"', '<hh:heading type="OUTLINE"')
    header = (HEADER.replace('<hh:paraProperties itemCnt="1">', '<hh:paraProperties itemCnt="2">')
              .replace("</hh:paraPr></hh:paraProperties>", "</hh:paraPr>" + shapes + "</hh:paraProperties>"))
    folder = received_folder(tmp_path, hangul_hwpx(first(r(t("머리"))) + p(r(t("제목")), para="1") + p(r(t("본문"))),
                                                   header=header))
    edited(folder, ("제목</span></p>", "제목</span></p><p>더한 글</p>"))
    out, _ = exported(folder)
    paragraphs = etree.fromstring(part(out)).findall(f"{{{HP}}}p")
    added = next(paragraph for paragraph in paragraphs if "더한 글" in "".join(paragraph.itertext()))
    assert added.get("paraPrIDRef") == "0"
    round_trips(folder, out)
