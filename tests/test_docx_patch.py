"""Exporting an imported Word file: only what the owner changed is written, at the smallest
element, and every other byte stays as received.

Each test imports a Word-shaped file with import_file, edits the content's text as an agent
would and exports. The checks are written apart from the patcher: zip entries are compared
field by field, a changed part's bytes around the edited element are compared with the
received bytes at their offsets (element_spans finds the element), and the exported file is
imported again and compared with the edited content without its addresses. Each test names
the mutation of docx_patch.py or export.py it catches.
"""
from __future__ import annotations

import io
import random
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.address import element_at, parse_address  # noqa: E402
from html_mcp_web.received.docx_import import import_docx  # noqa: E402
from html_mcp_web.received.docx_patch import RPR_ORDER  # noqa: E402
from html_mcp_web.received.export import export_received  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.markup import Locked, Para, Piece, TableBlock, Text, read_content  # noqa: E402
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from html_mcp_web.received.splice import element_spans  # noqa: E402
from tests.received import assert_peak_under, entries, word_docx  # noqa: E402

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
MAIN = "word/document.xml"
INFO = ("filename", "compress_type", "date_time", "external_attr", "flag_bits", "extra")


# Setting up, editing and exporting.

def received_folder(tmp_path: Path, data: bytes) -> Path:
    project = tmp_path / "project"
    project.mkdir(parents=True)
    result = import_file(project, project / ".html-mcp-web.yaml", data, "letter.docx", native=False)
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


def exported(folder: Path, name: str = "out.docx") -> tuple[bytes, dict]:
    out = folder.parent / name
    result = export_received(folder, folder / "content.html", out)
    return out.read_bytes(), result


def part(data: bytes, name: str = MAIN) -> bytes:
    return entries(data)[name][1]


def kept_entries(received: bytes, out: bytes, changed: set[str]) -> None:
    """Every entry keeps its ZipInfo fields and place; an entry not in *changed* keeps its bytes."""
    before, after = entries(received), entries(out)
    assert list(before) == list(after)
    for name, (info, payload) in before.items():
        new_info, new_payload = after[name]
        assert [getattr(info, field) for field in INFO] == [getattr(new_info, field) for field in INFO], name
        if name not in changed:
            assert new_payload == payload, name


def around(received: bytes, out: bytes, start: int, end: int) -> bytes:
    """What the export wrote in place of received[start:end], after checking that every byte
    before and after it is as received."""
    assert out[:start] == received[:start]
    assert out.endswith(received[end:])
    return out[start:len(out) - (len(received) - end)]


def span(data: bytes, path: tuple[int, ...]):
    return element_spans(data, {path})[path]


def path_of(src: str) -> tuple[int, ...]:
    return parse_address(src, MAIN).path


def without(data: bytes, path: tuple[int, ...]) -> bytes:
    """The part as canonical XML with the element at *path* removed."""
    root = etree.fromstring(data)
    element = element_at(root, path)
    element.getparent().remove(element)
    return etree.tostring(root, method="c14n2")


# The round-trip oracle: a content read back without addresses.

ADDRESS = re.compile(r' data-(?:src|run)="[^"]*"')


def shape(html_text: str):
    """The content without its addresses: each paragraph's style, whether it shows a label, and
    its pieces with adjacent text of one look merged; locked items without their addresses;
    fields by kind, value, name and choices (a filled placeholder control shows none)."""
    content = read_content(html_text)

    def paragraph(para: Para):
        items: list = []
        for item in para.items:
            if isinstance(item, Piece):
                text = item.item.text if isinstance(item.item, Text) else ""
                kind = type(item.item).__name__
                if items and kind == "Text" and items[-1][0] == "Text" and items[-1][2] == item.marks:
                    items[-1] = ("Text", items[-1][1] + text, item.marks)
                else:
                    items.append((kind, text, item.marks))
            elif isinstance(item, Locked):
                items.append(("locked", item.kind, ADDRESS.sub("", item.html)))
            else:
                items.append(("field", item.kind, item.value, item.name, item.choices))
        return ("p", para.style, bool(para.label), items)

    def blocks(found):
        out = []
        for block in found:
            if isinstance(block, Para):
                out.append(paragraph(block))
            elif isinstance(block, TableBlock):
                out.append(("table", [[(cell.span, blocks(cell.blocks)) for cell in row.cells] for row in block.rows]))
            else:
                out.append(("locked", block.kind, ADDRESS.sub("", block.html)))
        return out

    stories = [content.header, content.body, content.footer]
    return content.look, content.page, [None if story is None else blocks(story.blocks) for story in stories]


def reimported(data: bytes) -> str:
    result = import_docx(Package.open(data), "t")
    return (f'<!doctype html><html><head><title>t</title></head><body data-page="{result.page}" '
            f'data-look="{result.look}">\n{result.html}\n</body></html>')


def round_trips(folder: Path, out: bytes) -> None:
    assert shape(reimported(out)) == shape(content_of(folder))


# Fixtures in the shapes Word writes.

def table(rows: list[list[str]], properties: str = "") -> str:
    grid = "".join('<w:gridCol w:w="4000"/>' for _ in rows[0])
    body = "".join(
        '<w:tr w:rsidR="00AA0001">' + "".join(
            f'<w:tc><w:tcPr><w:tcW w:w="4000" w:type="dxa"/>{properties if k == 0 else ""}</w:tcPr>'
            f'<w:p w14:paraId="5{n}{k}00000"><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>'
            for k, text in enumerate(row)) + "</w:tr>"
        for n, row in enumerate(rows))
    return (f'<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/></w:tblPr><w:tblGrid>{grid}</w:tblGrid>'
            f"{body}</w:tbl>")


CELLS = (f'<w:p><w:r><w:t>Before the table</w:t></w:r></w:p>{table([["Name", "Kim"], ["Age", "41"]])}'
         '<w:p><w:r><w:t>After the table</w:t></w:r></w:p>')


def deflated_as_word(data: bytes) -> bytes:
    """The zip with every entry deflated at level 1: its compressed bytes differ from what
    Python's default deflate writes, as Word's own deflate does."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(buffer, "w") as archive:
        for info in source.infolist():
            archive.writestr(info, source.read(info), compresslevel=1)
    return buffer.getvalue()


def test_an_unchanged_import_exports_the_received_bytes(tmp_path):
    """Catches: an unchanged export patched or rezipped instead of written as received (the
    file is deflated otherwise than Python deflates, as Word's is)."""
    data = deflated_as_word(word_docx(CELLS))
    folder = received_folder(tmp_path, data)
    out, result = exported(folder)
    assert out == data
    assert (result["changes"], result["parts"]) == ([], [])
    assert result["format"] == "docx"


def test_one_changed_cell_moves_only_its_paragraph(tmp_path):
    """Catches: the whole part (or the table, row or cell) rewritten for one word; an untouched
    entry rezipped with other ZipInfo or reordered; the cell's paragraph rewritten wrongly."""
    data = word_docx(CELLS)
    folder = received_folder(tmp_path, data)
    edited(folder, ('<span data-run="/0/1/2/1/1/0">Kim</span>', '<span data-run="/0/1/2/1/1/0">Lee</span>'))
    out, result = exported(folder)
    kept_entries(data, out, {MAIN})
    assert result["parts"] == [MAIN]
    received_part, out_part = part(data), part(out)
    where = span(received_part, path_of("/0/1/2/1/1"))
    written = around(received_part, out_part, where.start, where.end)
    assert written == b'<w:p w14:paraId="50100000"><w:r><w:t xml:space="preserve">Lee</w:t></w:r></w:p>'
    assert without(received_part, path_of("/0/1/2/1/1")) == without(out_part, path_of("/0/1/2/1/1"))
    Package.open(out).xml(MAIN)
    assert "Lee" in reimported(out) and "Kim" not in reimported(out)
    round_trips(folder, out)
    assert result["notes"] == ["1 paragraph changed; word/document.xml rewritten, every other part kept as received"]


RUN = ('<w:r w:rsidR="00A1{n:02X}"><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/><w:lang w:val="en-US"/>'
       '</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>')
TWELVE = "".join(
    RUN.format(n=n, text=f"w{n} ") if n != 5 else
    "<w:r w:rsidR='00B2'><w:rPr><w:rFonts w:ascii=\"Calibri\" w:hAnsi=\"Calibri\"/><w:lang w:val=\"en-US\"/></w:rPr>"
    "<w:t xml:space='preserve'>a&#160;b </w:t></w:r>" for n in range(12))
BOLD_RPR = '<w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/><w:b/><w:lang w:val="ko-KR"/></w:rPr>'


def test_runs_keep_their_xml_unless_edited(tmp_path):
    """Review Focus. Catches: an edit in one span rewriting the paragraph's other runs (here 12
    runs Word split by editing session, one holding &#160; and a single-quoted attribute that
    a serialiser would rewrite); the rewritten run losing its received rFonts or lang, or
    keeping its w:rsidR."""
    data = word_docx(f'<w:p>{TWELVE}<w:r w:rsidR="00C3">{BOLD_RPR}<w:t>bold words</w:t></w:r></w:p>')
    folder = received_folder(tmp_path, data)
    assert '<span data-run="/0/0/0-11">' in content_of(folder)
    edited(folder, (">bold words<", ">bold text<"))
    out, _ = exported(folder)
    received_part, out_part = part(data), part(out)
    runs = element_spans(received_part, {(0, 0, k) for k in range(13)})
    group = received_part[runs[(0, 0, 0)].start:runs[(0, 0, 11)].end]
    assert b"a&#160;b" in group and b"'00B2'" in group
    written = around(received_part, out_part, runs[(0, 0, 0)].start, runs[(0, 0, 12)].end)
    assert written == group + f'<w:r>{BOLD_RPR}<w:t xml:space="preserve">bold text</w:t></w:r>'.encode()
    round_trips(folder, out)


RESTYLE = (
    '<w:p><w:r><w:t>make this bold</w:t></w:r>'
    '<w:r><w:rPr><w:color w:val="FF0000" w:themeColor="accent2"/></w:rPr><w:t xml:space="preserve"> red</w:t></w:r>'
    '<w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/><w:color w:val="00FF00" w:themeColor="accent6"/>'
    '<w:sz w:val="24"/><w:szCs w:val="24"/><w:lang w:val="en-US"/></w:rPr><w:t xml:space="preserve"> styled</w:t>'
    '</w:r></w:p>')


def rpr_names(run) -> list[str]:
    rpr = run.find(f"{{{W}}}rPr")
    return [] if rpr is None else [etree.QName(child).localname for child in rpr]


def test_restyled_text_sets_only_what_differs(tmp_path):
    """Catches: a restyled word written as one run with the whole span's look; marks the
    received run already shows written again; w:color keeping a theme colour that wins over its
    value; w:szCs left at the old size; a new property appended after w:lang instead of in
    RPR_ORDER."""
    data = word_docx(RESTYLE)
    folder = received_folder(tmp_path, data)
    html = content_of(folder)
    assert '<span data-run="/0/0/1" style="color: #FF0000"> red</span>' in html
    edited(folder, (">make this bold<", ">make <b>this</b> bold<"),
           ('style="color: #FF0000"> red', 'style="color: #0000FF"> red'),
           ('style="color: #00FF00; font-size: 12pt"> styled',
            'style="color: #00FF00; font-size: 14pt; font-weight: 700; text-decoration: underline; '
            'vertical-align: super"> styled'))
    out, _ = exported(folder)
    paragraph = etree.fromstring(part(out))[0][0]
    runs = paragraph.findall(f"{{{W}}}r")
    assert ["".join(run.itertext()) for run in runs] == ["make ", "this", " bold", " red", " styled"]
    assert [rpr_names(run) for run in runs[:3]] == [[], ["b"], []]
    assert rpr_names(runs[3]) == ["color"]
    assert runs[3].find(f"{{{W}}}rPr/{{{W}}}color").attrib == {f"{{{W}}}val": "0000FF"}
    assert rpr_names(runs[4]) == ["rFonts", "b", "color", "sz", "szCs", "u", "vertAlign", "lang"]
    assert rpr_names(runs[4]) == sorted(rpr_names(runs[4]), key=RPR_ORDER.index)
    values = {name: runs[4].find(f"{{{W}}}rPr/{{{W}}}{name}").get(f"{{{W}}}val") for name in ("sz", "szCs", "u",
                                                                                            "vertAlign")}
    assert values == {"sz": "28", "szCs": "28", "u": "single", "vertAlign": "superscript"}
    assert runs[4].find(f"{{{W}}}rPr/{{{W}}}color").attrib == {f"{{{W}}}val": "00FF00", f"{{{W}}}themeColor": "accent6"}
    round_trips(folder, out)


#: A run in a face, caps, struck and highlighted at 14pt; a paragraph whose second run is hidden;
#: a paragraph whose style hides its run but whose mark is shown (a hidden mark would join it to
#: the next paragraph, both then locked).
STRUCK_RUN = ('<w:r><w:rPr><w:rFonts w:ascii="Georgia" w:hAnsi="Georgia"/><w:caps/><w:strike/><w:shadow/>'
              '<w:sz w:val="28"/><w:highlight w:val="yellow"/><w:lang w:val="en-GB"/></w:rPr><w:t>old</w:t></w:r>')
HIDDEN_RUN = '<w:r><w:rPr><w:vanish/></w:rPr><w:t>secret</w:t></w:r>'
HIDING_STYLES = ('<w:style w:type="paragraph" w:styleId="Hiding"><w:name w:val="Hiding"/><w:rPr><w:vanish/></w:rPr>'
                 '</w:style>')
STRUCK = (f'<w:p>{STRUCK_RUN}</w:p><w:p><w:pPr><w:rPr><w:caps/></w:rPr></w:pPr>'
          f'<w:r><w:t>Hello</w:t></w:r>{HIDDEN_RUN}</w:p>'
          '<w:p><w:pPr><w:pStyle w:val="Hiding"/><w:rPr><w:vanish w:val="0"/></w:rPr></w:pPr>'
          '<w:r><w:t>gone</w:t></w:r></w:p>')


def run_texts(paragraph) -> list[str]:
    return ["".join(run.itertext()) for run in paragraph.findall(f"{{{W}}}r")]


def test_a_struck_run_imports_struck_and_round_trips(tmp_path):
    """Task 14b. Catches: a struck or highlighted run imported as plain text, so the page and
    Word disagree; text edited inside it written without its own w:strike and w:highlight."""
    data = word_docx(STRUCK, styles=HIDING_STYLES)
    folder = received_folder(tmp_path, data)
    assert ('<span data-run="/0/0/0" style="text-decoration: line-through; font-size: 14pt; '
            'background-color: #FFFF00">old</span>') in content_of(folder)
    edited(folder, (">old<", ">older<"))
    out, _ = exported(folder)
    run = etree.fromstring(part(out))[0][0].find(f"{{{W}}}r")
    assert rpr_names(run) == [
        "rFonts", "caps", "strike", "shadow", "sz", "highlight", "lang"]
    round_trips(folder, out)


def test_typed_text_takes_only_the_undrawn_format_that_changes_nothing_shown(tmp_path):
    """Task 14b. Catches: text typed beside a struck, caps, shadowed or highlighted run copying
    its w:strike, w:caps, w:shadow or w:highlight, so Word strikes, capitalises or highlights
    what the page shows plain; text typed beside a hidden run copying w:vanish from it, so Word
    hides it; the face and language not carried (the new text would change face in Word); the
    hidden run rewritten or dropped when its paragraph is."""
    data = word_docx(STRUCK, styles=HIDING_STYLES)
    folder = received_folder(tmp_path, data)
    edited(folder, (">old</span>", ">old</span> typed"),
           ('<span data-src="/0/1/2" data-locked="hidden text"></span>',
            '<span data-src="/0/1/2" data-locked="hidden text"></span> after'))
    out, _ = exported(folder)
    body = etree.fromstring(part(out))[0]
    first, second = body[0], body[1]
    assert run_texts(first) == ["old", " typed"]
    typed = first.findall(f"{{{W}}}r")[1]
    assert rpr_names(typed) == ["rFonts", "sz", "lang"]
    assert typed.find(f"{{{W}}}rPr/{{{W}}}sz").get(f"{{{W}}}val") == "20"
    assert run_texts(second) == ["Hello", "secret", " after"]
    assert rpr_names(second.findall(f"{{{W}}}r")[2]) == []
    assert HIDDEN_RUN.encode() in part(out)
    received_part = part(data)  # every byte outside the two edited paragraphs is as received
    around(received_part, part(out), span(received_part, (0, 0)).start, span(received_part, (0, 1)).end)
    round_trips(folder, out)


def test_new_paragraphs_take_no_strike_caps_highlight_or_hiding(tmp_path):
    """Task 14b. Catches: a paragraph added after a struck one cloning its run's w:strike, w:caps,
    w:shadow or w:highlight; one added after a paragraph whose mark is in caps cloning the mark's
    w:caps; one added after a paragraph whose style hides its text taking that hiding for its
    text and its mark (the copied w:vanish off is dropped with the rest of the mark, and an
    explicit w:vanish off is written back against the style)."""
    data = word_docx(STRUCK, styles=HIDING_STYLES)
    folder = received_folder(tmp_path, data)
    edited(folder, (">old</span></p>", ">old</span></p><p>Added</p>"),
           ('data-locked="hidden text"></span></p>\n<p data-src="/0/2">',
            'data-locked="hidden text"></span></p><p>Joined</p>\n<p data-src="/0/2">'),
           ('<span data-src="/0/2/1" data-locked="hidden text"></span></p>',
            '<span data-src="/0/2/1" data-locked="hidden text"></span></p><p>Added after</p>'))
    out, _ = exported(folder)
    body = etree.fromstring(part(out))[0]
    added, joined, after = body[1], body[3], body[5]
    assert run_texts(added) == ["Added"] and run_texts(after) == ["Added after"]
    assert run_texts(joined) == ["Joined"] and joined.find(f"{{{W}}}pPr") is not None
    assert joined.find(f"{{{W}}}pPr/{{{W}}}rPr") is None and rpr_names(joined.find(f"{{{W}}}r")) == []
    assert rpr_names(added.find(f"{{{W}}}r")) == ["rFonts", "sz", "lang"]
    assert rpr_names(after.find(f"{{{W}}}r")) == ["vanish"]
    assert after.find(f"{{{W}}}r/{{{W}}}rPr/{{{W}}}vanish").get(f"{{{W}}}val") == "0"
    mark = after.find(f"{{{W}}}pPr/{{{W}}}rPr")
    assert [etree.QName(child).localname for child in mark] == ["vanish"]
    assert mark[0].get(f"{{{W}}}val") == "0"
    round_trips(folder, out)


STRIKES = ('<w:p><w:r><w:t>plain</w:t></w:r>'
           '<w:r><w:rPr><w:strike/><w:highlight w:val="yellow"/></w:rPr><w:t xml:space="preserve"> marked</w:t></w:r>'
           '<w:r><w:rPr><w:shd w:val="clear" w:color="auto" w:fill="D9E2F3" w:themeFill="accent1"/></w:rPr>'
           '<w:t xml:space="preserve"> shaded</w:t></w:r>'
           '<w:r><w:rPr><w:lang w:val="en-US"/></w:rPr><w:t xml:space="preserve"> tinted</w:t></w:r>'
           '<w:r><w:rPr><w:dstrike/></w:rPr><w:t xml:space="preserve"> double</w:t></w:r>'
           '<w:r><w:rPr><w:highlight w:val="red"/></w:rPr><w:t xml:space="preserve"> cyan</w:t></w:r></w:p>')


def test_restyling_adds_and_removes_strike_and_highlight(tmp_path):
    """Task 14b. Catches: line-through or background-color dropped on export; a highlight in a
    colour w:highlight has not written as w:highlight instead of w:shd; a w:shd keeping its theme
    fill, which wins over the new fill; a highlight taken off as a w:shd under the surviving
    w:highlight; w:dstrike left on when the strike is taken off; a property put out of
    RPR_ORDER."""
    data = word_docx(STRIKES)
    folder = received_folder(tmp_path, data)
    edited(folder, ('<span data-run="/0/0/0">plain', '<span data-run="/0/0/0" style="text-decoration: '
                                                    'line-through; background-color: #FFFF00">plain'),
           (' style="text-decoration: line-through; background-color: #FFFF00"> marked', "> marked"),
           (' style="background-color: #D9E2F3"> shaded', "> shaded"),
           ('<span data-run="/0/0/3">', '<span data-run="/0/0/3" style="background-color: #3366FF">'),
           (' style="text-decoration: line-through"> double', "> double"),
           (' style="background-color: #FF0000"> cyan', ' style="background-color: #00FFFF"> cyan'))
    out, _ = exported(folder)
    runs = etree.fromstring(part(out))[0][0].findall(f"{{{W}}}r")
    assert ["".join(run.itertext()) for run in runs] == ["plain", " marked", " shaded", " tinted", " double", " cyan"]

    def values(run) -> list[tuple[str, dict]]:
        return [(etree.QName(child).localname, {etree.QName(name).localname: value for name, value in child.items()})
                for child in run.find(f"{{{W}}}rPr")]

    assert values(runs[0]) == [("strike", {}), ("highlight", {"val": "yellow"})]
    assert values(runs[1]) == [("strike", {"val": "0"}), ("highlight", {"val": "none"})]
    assert values(runs[2]) == [("shd", {"val": "clear", "color": "auto", "fill": "auto"})]
    assert values(runs[3]) == [("shd", {"val": "clear", "color": "auto", "fill": "3366FF"}), ("lang", {"val": "en-US"})]
    assert values(runs[4]) == [("dstrike", {"val": "0"})]
    assert values(runs[5]) == [("highlight", {"val": "cyan"})]
    round_trips(folder, out)


FIELD_VALUES = (
    '<w:p><w:sdt><w:sdtPr><w:tag w:val="hid"/></w:sdtPr><w:sdtContent><w:r><w:rPr><w:vanish/></w:rPr>'
    '<w:t>secret</w:t></w:r></w:sdtContent></w:sdt></w:p>'
    '<w:p><w:sdt><w:sdtPr><w:tag w:val="lined"/></w:sdtPr><w:sdtContent><w:r><w:rPr><w:b/><w:strike/>'
    '<w:highlight w:val="yellow"/><w:lang w:val="en-GB"/></w:rPr><w:t>old</w:t></w:r></w:sdtContent></w:sdt></w:p>'
    '<w:p><w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="form"/><w:textInput/></w:ffData>'
    '</w:fldChar></w:r><w:r><w:instrText xml:space="preserve"> FORMTEXT </w:instrText></w:r>'
    '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:rPr><w:caps/><w:vanish/></w:rPr><w:t>result</w:t></w:r>'
    '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')


def test_a_field_fill_takes_no_hiding_strike_caps_or_ground_from_the_value_it_replaces(tmp_path):
    """Task 14b fix round. Catches: a fill of a content control or a FORMTEXT field written with a
    copy of the old value run's whole w:rPr, so Word hides, strikes, capitalises or highlights
    the value the page shows plain in its field; the form's own bold and language lost."""
    data = word_docx(FIELD_VALUES)
    folder = received_folder(tmp_path, data)
    edited(folder, ('data-name="hid">secret<', 'data-name="hid">filled<'),
           ('data-name="lined">old<', 'data-name="lined">new<'),
           ('data-name="form">result<', 'data-name="form">typed<'))
    out, _ = exported(folder)
    runs = {"".join(run.itertext()): run for run in etree.fromstring(part(out)).iter(f"{{{W}}}r")}
    assert rpr_names(runs["filled"]) == []
    assert rpr_names(runs["new"]) == ["b", "lang"]
    assert rpr_names(runs["typed"]) == []
    round_trips(folder, out)


def test_typed_text_takes_no_baseline_move_or_east_asian_layout_and_keeps_a_styles_face(tmp_path):
    """Task 14b fix round. Catches: text typed beside a run raised by w:position or set two lines
    in one or sideways by w:eastAsianLayout copying them (the page draws it on the baseline and
    flat); text typed beside a run whose face comes from its character style losing that face
    when w:rStyle is dropped, or the run's own face attributes losing to the style's."""
    styles = ('<w:style w:type="character" w:styleId="Code"><w:name w:val="Code"/><w:rPr>'
              '<w:rFonts w:ascii="Courier New" w:hAnsi="Courier New"/><w:caps/></w:rPr></w:style>')
    body = ('<w:p><w:r><w:rPr><w:rFonts w:ascii="Georgia"/><w:position w:val="12"/>'
            '<w:eastAsianLayout w:id="1" w:combine="1"/></w:rPr><w:t>raised</w:t></w:r></w:p>'
            '<w:p><w:r><w:rPr><w:rStyle w:val="Code"/><w:rFonts w:hAnsi="Consolas"/></w:rPr><w:t>code</w:t></w:r></w:p>')
    folder = received_folder(tmp_path, word_docx(body, styles=styles))
    edited(folder, (">raised</span>", ">raised</span> typed"), (">code</span>", ">code</span> more"))
    out, _ = exported(folder)
    runs = {"".join(run.itertext()): run for run in etree.fromstring(part(out)).iter(f"{{{W}}}r")}
    assert rpr_names(runs[" typed"]) == ["rFonts"]
    assert rpr_names(runs[" more"]) == ["rFonts"]
    fonts = runs[" more"].find(f"{{{W}}}rPr/{{{W}}}rFonts")
    assert {etree.QName(name).localname: value for name, value in fonts.items()} == {
        "ascii": "Courier New", "hAnsi": "Consolas"}
    round_trips(folder, out)


JOINED = ('<w:p><w:pPr><w:rPr><w:vanish/></w:rPr></w:pPr><w:r><w:t>first half</w:t></w:r></w:p>'
          '<w:p><w:r><w:t xml:space="preserve"> second half</w:t></w:r></w:p>'
          '<w:p><w:r><w:t>free</w:t></w:r></w:p>')


def test_nothing_goes_between_the_paragraphs_word_joins(tmp_path):
    """Task 14b fix round 2. Catches: a paragraph put between two paragraphs Word draws as one
    (the first's mark hidden) written, so Word joins the new text to the first half while the
    page shows three paragraphs; the refusal not naming both halves; a paragraph after the last
    half refused; one after a hidden mark that joins nothing yet written (Word would join it)."""
    data = word_docx(JOINED)
    folder = received_folder(tmp_path, data)
    pair = '<p data-src="/0/1" data-locked="joined paragraph"> second half</p>'
    edited(folder, (pair, "<p>inserted</p>" + pair))
    with pytest.raises(ReceivedFileError, match=r"between paragraphs /0/0 and /0/1, which Word draws as one"):
        exported(folder)
    assert not (folder.parent / "out.docx").exists()
    edited(folder, ("<p>inserted</p>" + pair, pair + "<p>after</p>"))
    out, _ = exported(folder)
    assert run_texts(etree.fromstring(part(out))[0][2]) == ["after"]
    round_trips(folder, out)

    # A hidden mark with nothing after it to join: the paragraph is editable, but a new one after
    # it would be drawn on its line.
    folder = received_folder(tmp_path / "last", word_docx(JOINED.split("</w:p>")[0] + "</w:p>"))
    edited(folder, ("first half</span></p>", "first half</span></p><p>more</p>"))
    with pytest.raises(ReceivedFileError, match=r"cannot stand after paragraph /0/0: its paragraph mark is hidden, "
                       r"so Word would draw the new paragraph on its line; put it before paragraph /0/0"):
        exported(folder)


def test_a_word_comes_off_its_runs_strike_and_underline_as_a_sibling_span(tmp_path):
    """Task 14b. A nested span cannot take a run's line off (the browser still draws it), so one
    word loses it as a second span of the same data-run without the declaration. Catches: that
    split refused, or the word written with the run's w:strike or w:u still on."""
    data = word_docx('<w:p><w:r><w:rPr><w:strike/><w:u w:val="single"/></w:rPr><w:t>keep this</w:t></w:r></w:p>')
    folder = received_folder(tmp_path, data)
    whole = '<span data-run="/0/0/0" style="text-decoration: underline line-through">keep this</span>'
    edited(folder, (whole, whole.replace("keep this", "keep ") + '<span data-run="/0/0/0">this</span>'))
    out, _ = exported(folder)
    runs = etree.fromstring(part(out))[0][0].findall(f"{{{W}}}r")
    assert run_texts(etree.fromstring(part(out))[0][0]) == ["keep ", "this"]
    assert [(etree.QName(child).localname, child.get(f"{{{W}}}val")) for child in runs[1].find(f"{{{W}}}rPr")] == [
        ("strike", "0"), ("u", "none")]
    round_trips(folder, out)


def test_a_new_row_takes_no_strike_caps_or_hiding_from_the_row_it_copies(tmp_path):
    """Task 14b. Catches: a row added after one whose cell holds a struck, caps, highlighted run
    and a paragraph mark in caps copying them into the new cell's text or mark."""
    cell = ('<w:p><w:pPr><w:rPr><w:caps/></w:rPr></w:pPr><w:r><w:rPr><w:caps/><w:strike/>'
            '<w:highlight w:val="yellow"/><w:lang w:val="en-GB"/></w:rPr><w:t>struck</w:t></w:r></w:p>')
    data = word_docx(table([["a", "b"]]).replace('<w:p w14:paraId="50000000"><w:r><w:t>a</w:t></w:r></w:p>', cell))
    folder = received_folder(tmp_path, data)
    row = re.search(r'<tr data-src="[^"]*">.*?</tr>', content_of(folder)).group()
    edited(folder, (row, row + "<tr><td><p>new</p></td><td><p>cell</p></td></tr>"))
    out, _ = exported(folder)
    new = etree.fromstring(part(out))[0][0].findall(f"{{{W}}}tr")[1]
    paragraph = new.find(f"{{{W}}}tc/{{{W}}}p")
    assert run_texts(paragraph) == ["new"]
    assert rpr_names(paragraph.find(f"{{{W}}}r")) == ["lang"]
    assert paragraph.find(f"{{{W}}}pPr/{{{W}}}rPr") is None
    round_trips(folder, out)


MARKS = (
    '<w:p><w:r><w:t xml:space="preserve">Before </w:t></w:r><w:bookmarkStart w:id="0" w:name="mark"/>'
    '<w:r><w:t>marked</w:t></w:r><w:bookmarkEnd w:id="0"/><w:r><w:t xml:space="preserve"> and </w:t></w:r>'
    '<w:commentRangeStart w:id="1"/><w:r><w:t>noted</w:t></w:r><w:commentRangeEnd w:id="1"/>'
    '<w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr><w:commentReference w:id="1"/></w:r>'
    '<w:r><w:t xml:space="preserve"> page </w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
    '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
    '<w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
    '<w:r><w:t xml:space="preserve"> after</w:t></w:r></w:p>')
MARK_XML = ['<w:bookmarkStart w:id="0" w:name="mark"/>', '<w:bookmarkEnd w:id="0"/>', '<w:commentRangeStart w:id="1"/>',
            '<w:commentRangeEnd w:id="1"/>',
            '<w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr><w:commentReference w:id="1"/></w:r>',
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText>'
            '</w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>']


def test_marks_keep_their_place_in_an_edited_paragraph(tmp_path):
    """Review Focus. Catches: a mark dropped, rewritten or moved when the text around it is
    rewritten (new runs appended at the paragraph's end, or inserted after the wrong
    element); a removed bookmark written back without it instead of refused by name."""
    data = word_docx(MARKS)
    folder = received_folder(tmp_path, data)
    edited(folder, (">Before <", ">Ahead <"), (">marked<", ">tagged<"), ("> after<", "> later<"))
    out, _ = exported(folder)
    text = part(out).decode()
    places = [text.index(xml) for xml in MARK_XML]
    assert places == sorted(places)
    assert re.search(r"Ahead </w:t></w:r><w:bookmarkStart[^>]*/><w:r><w:t xml:space=\"preserve\">tagged</w:t>"
                     r"</w:r><w:bookmarkEnd", text)
    assert text.index(MARK_XML[-1]) < text.index("> later<")
    round_trips(folder, out)

    folder = received_folder(tmp_path / "again", data)
    edited(folder, ('<span data-src="/0/0/1" data-locked="bookmark"></span>', ""))
    with pytest.raises(ReceivedFileError, match=r'paragraph /0/0 "Before marked and noted page 1 after".*bookmark'):
        exported(folder)
    assert not (folder.parent / "out.docx").exists()


def test_moved_text_is_written_where_the_page_shows_it(tmp_path):
    """Catches: a span the agent moved kept at its received place because its text is
    unchanged, so the file reads "first second" around the bookmark while the page shows
    "second first"; a received run kept for both copies of a span the agent repeats (the copy
    after the bookmark keeps the received run, the one before it is new)."""
    data = word_docx('<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>first</w:t></w:r><w:bookmarkStart w:id="0" w:name="m"/>'
                     '<w:r><w:rPr><w:i/></w:rPr><w:t>second</w:t></w:r><w:bookmarkEnd w:id="0"/></w:p>')
    folder = received_folder(tmp_path, data)
    html = content_of(folder)
    first = '<span data-run="/0/0/0" style="font-weight: 700">first</span>'
    second = '<span data-run="/0/0/2" style="font-style: italic">second</span>'
    edited(folder, (first + '<span data-src="/0/0/1" data-locked="bookmark"></span>' + second,
                    second + '<span data-src="/0/0/1" data-locked="bookmark"></span>' + first + second))
    assert second in html
    out, _ = exported(folder)
    paragraph = etree.fromstring(part(out))[0][0]
    assert [etree.QName(child).localname + ":" + "".join(child.itertext()) for child in paragraph] == [
        "r:second", "bookmarkStart:", "r:first", "r:second", "bookmarkEnd:"]
    received_second = b'<w:r><w:rPr><w:i/></w:rPr><w:t>second</w:t></w:r><w:bookmarkEnd'
    assert received_second in part(out)
    round_trips(folder, out)


BOUND = ('<w:sdt><w:sdtPr><w:dataBinding w:xpath="/a" w:storeItemID="{1}"/></w:sdtPr><w:sdtContent>'
         '<w:p><w:r><w:t>Bound one</w:t></w:r></w:p><w:p><w:r><w:t>Bound two</w:t></w:r></w:p></w:sdtContent></w:sdt>'
         '<w:bookmarkStart w:id="9" w:name="b"/><w:p><w:r><w:t>Free</w:t></w:r></w:p><w:bookmarkEnd w:id="9"/>'
         '<w:altChunk r:id="rId20"/><w:p><w:r><w:t>Last</w:t></w:r></w:p>')


def test_a_new_paragraph_never_goes_inside_a_control_word_fills(tmp_path):
    """Task 6 carry. Catches: a new paragraph anchored on the last paragraph of a data-bound
    control written inside the control, where Word replaces it from its custom XML; one placed
    between two of its paragraphs written there instead of refused; a body-level bookmark or
    w:altChunk next to an edited or deleted paragraph lost."""
    data = word_docx(BOUND)
    folder = received_folder(tmp_path, data)
    edited(folder, ('Bound two</p>', 'Bound two</p><p>After the control</p>'),
           ('<p data-src="/0/2"><span data-run="/0/2/0">Free</span></p>',
            '<p data-src="/0/2"><span data-run="/0/2/0">Freed</span></p>'),
           ('<p data-src="/0/5"><span data-run="/0/5/0">Last</span></p>', ""))
    out, _ = exported(folder)
    body = etree.fromstring(part(out))[0]
    assert [etree.QName(child).localname + ":" + "".join(child.itertext()) for child in body][:6] == [
        "sdt:Bound oneBound two", "p:After the control", "bookmarkStart:", "p:Freed", "bookmarkEnd:", "altChunk:"]
    round_trips(folder, out)

    folder = received_folder(tmp_path / "again", data)
    edited(folder, ('Bound one</p>', 'Bound one</p><p>Inside the control</p>'))
    with pytest.raises(ReceivedFileError, match=r'the new paragraph "Inside the control" cannot stand after /0/0/1/0'):
        exported(folder)


NUMBERING = (
    '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
    '<w:lvlText w:val="%1."/><w:lvlJc w:val="left"/></w:lvl></w:abstractNum>'
    '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
    '<w:num w:numId="2"><w:abstractNumId w:val="0"/></w:num>')
LIST_STYLES = (
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
    '<w:basedOn w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Numbered"><w:name w:val="Numbered"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:numPr><w:numId w:val="2"/></w:numPr></w:pPr></w:style>')
SECTION = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1701" w:right="1440" w:bottom="1440" '
           'w:left="1440" w:header="851" w:footer="992" w:gutter="0"/></w:sectPr>')
NEIGHBOURS = (
    '<w:p w14:paraId="0A0A0A0A" w14:textId="0B0B0B0B" w:rsidR="00D1"><w:pPr><w:pStyle w:val="ListParagraph"/>'
    '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>First item</w:t></w:r></w:p>'
    f'<w:p><w:pPr>{SECTION}</w:pPr><w:r><w:t>End of section</w:t></w:r></w:p>'
    '<w:p><w:r><w:rPr><w:i/></w:rPr><w:t>Copied</w:t></w:r></w:p>'
    '<w:p><w:pPr><w:pStyle w:val="Numbered"/></w:pPr><w:r><w:t>Styled item</w:t></w:r></w:p>'
    + table([["A", "B"], ["C", "D"]], '<w:shd w:val="clear" w:fill="EEEEEE"/>'))


def opening(html: str, src: str) -> str:
    """A received paragraph's start tag without its address, for a new paragraph in its format."""
    found = re.search(f'<p data-src="{re.escape(src)}"([^>]*)>', html)
    return f"<p{found.group(1)}>"


def paragraph_with(root, text: str):
    return next(p for p in root.iter(f"{{{W}}}p") if "".join(p.itertext()) == text)


def test_new_paragraphs_and_rows_copy_their_neighbours(tmp_path):
    """Catches: a new list item without its clone's w:numPr; a new plain paragraph after a list
    item keeping the numbering the page does not show (Task 4 ruling), including numbering that
    comes from the paragraph style (written as numId 0); w14:paraId or w:sectPr copied; a
    repeated address written as a claim on the first paragraph instead of a second one; a new
    row without the received row's trPr and tcPr."""
    data = word_docx(NEIGHBOURS, styles=LIST_STYLES, numbering=NUMBERING)
    folder = received_folder(tmp_path, data)
    html = content_of(folder)
    first, copied = opening(html, "/0/0"), re.search(r'<p data-src="/0/2".*?</p>', html).group()
    edited(folder,
           ("First item</span></p>", f"First item</span></p>{first}<span data-label>2.</span>Second item</p>"
                                     f"{first}Plain after the list</p>"),
           ("End of section</span></p>", f"End of section</span></p>{opening(html, '/0/1')}After the section</p>"),
           (copied, copied + copied),
           ("Styled item</span></p>", f"Styled item</span></p>{opening(html, '/0/3')}Not numbered</p>"),
           ('</span></p></td></tr>\n<tr data-src="/0/4/3">',
            '</span></p></td></tr>\n<tr><td><p>E</p></td><td><p>F</p></td></tr><tr data-src="/0/4/3">'))
    out, result = exported(folder)
    root = etree.fromstring(part(out))
    received_root = etree.fromstring(part(data))

    def c14n(element) -> bytes:
        return etree.tostring(element, method="c14n", exclusive=True)

    item = paragraph_with(root, "Second item")
    assert item.find(f"{{{W}}}pPr/{{{W}}}numPr") is not None
    assert c14n(item.find(f"{{{W}}}pPr")) == c14n(paragraph_with(received_root, "First item").find(f"{{{W}}}pPr"))
    assert {f"{{{W14}}}paraId", f"{{{W14}}}textId"}.isdisjoint(item.attrib)
    assert item.get(f"{{{W}}}rsidR") == "00D1"
    assert paragraph_with(root, "Plain after the list").find(f"{{{W}}}pPr/{{{W}}}numPr") is None
    assert paragraph_with(root, "After the section").find(f".//{{{W}}}sectPr") is None
    copies = [p for p in root.iter(f"{{{W}}}p") if "".join(p.itertext()) == "Copied"]
    assert len(copies) == 2 and c14n(copies[0]) == c14n(copies[1])
    numbered = paragraph_with(root, "Not numbered").find(f"{{{W}}}pPr/{{{W}}}numPr")
    assert [(etree.QName(child).localname, child.get(f"{{{W}}}val")) for child in numbered] == [("numId", "0")]
    rows = root.findall(f".//{{{W}}}tr")
    assert ["".join(row.itertext()) for row in rows] == ["AB", "EF", "CD"]
    for new, above in zip(rows[1].findall(f"{{{W}}}tc"), rows[0].findall(f"{{{W}}}tc")):
        assert c14n(new.find(f"{{{W}}}tcPr")) == c14n(above.find(f"{{{W}}}tcPr"))
    assert rows[1].attrib == rows[0].attrib
    assert [p.get(f"{{{W14}}}paraId") for p in rows[1].iter(f"{{{W}}}p")] == [None, None]
    round_trips(folder, out)
    assert result["notes"][0].startswith("5 paragraphs added; 1 row added; ")


MERGED = table([["A", "B"], ["C", "D"], ["", "F"]])
MERGED = (MERGED.replace('<w:tr w:rsidR="00AA0001"><w:tc><w:tcPr><w:tcW w:w="4000" w:type="dxa"/></w:tcPr>'
                         '<w:p w14:paraId="51000000"><w:r><w:t>C',
                         '<w:tr w:rsidR="00AA0001"><w:tc><w:tcPr><w:tcW w:w="4000" w:type="dxa"/>'
                         '<w:vMerge w:val="restart"/></w:tcPr><w:p w14:paraId="51000000"><w:r><w:t>C')
          .replace('<w:tcPr><w:tcW w:w="4000" w:type="dxa"/></w:tcPr><w:p w14:paraId="52000000"><w:r><w:t></w:t>',
                   '<w:tcPr><w:tcW w:w="4000" w:type="dxa"/><w:vMerge/></w:tcPr><w:p w14:paraId="52000000"><w:r>'
                   '<w:t></w:t>'))
FORM_TEXT = ('<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="Year"/><w:enabled/>'
             '<w:calcOnExit w:val="0"/><w:textInput><w:maxLength w:val="4"/></w:textInput></w:ffData></w:fldChar></w:r>'
             '<w:r><w:instrText xml:space="preserve"> FORMTEXT </w:instrText></w:r>'
             '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:rPr><w:noProof/></w:rPr><w:t>2026</w:t></w:r>'
             '<w:r><w:fldChar w:fldCharType="end"/></w:r>')
DROPDOWN = ('<w:sdt><w:sdtPr><w:alias w:val="반"/><w:dropDownList w:lastValue="b">'
            '<w:listItem w:displayText="가" w:value="a"/><w:listItem w:displayText="나" w:value="b"/>'
            '<w:listItem w:displayText="다" w:value="c"/></w:dropDownList></w:sdtPr>'
            '<w:sdtContent><w:r><w:t>나</w:t></w:r></w:sdtContent></w:sdt>')


BOUND_CELL = ('<w:tbl><w:tblPr/><w:tblGrid><w:gridCol w:w="4000"/></w:tblGrid><w:tr><w:tc><w:tcPr/>'
              '<w:sdt><w:sdtPr><w:dataBinding w:xpath="/a" w:storeItemID="{1}"/></w:sdtPr><w:sdtContent>'
              '<w:p><w:r><w:t>Bound</w:t></w:r></w:p></w:sdtContent></w:sdt><w:p/></w:tc></w:tr></w:tbl>'
              '<w:p><w:r><w:t>After</w:t></w:r></w:p>')


def test_a_deleted_table_goes_whole_and_nothing_else_moves(tmp_path):
    """Catches: a deleted table left in place, removed with a neighbour, or its paragraphs left
    behind."""
    data = word_docx(CELLS)
    folder = received_folder(tmp_path, data)
    edited(folder, (re.search(r'<table data-src="/0/1">.*?</table>', content_of(folder), re.S).group(), ""))
    out, result = exported(folder)
    where = span(part(data), (0, 1))
    assert around(part(data), part(out), where.start, where.end) == b""
    assert result["notes"][0].startswith("1 table deleted; ")
    round_trips(folder, out)


def field_value(html: str, src: str, value: str) -> tuple[str, str]:
    """The edit setting the fill-in field at *src* to *value*."""
    found = re.search(f'(<span data-src="{re.escape(src)}" data-field="text"[^>]*>)([^<]*)</span>', html)
    return found.group(), f"{found.group(1)}{value}</span>"


@pytest.mark.parametrize("body, edit, message", [
    (f'<w:p><w:pPr>{SECTION}</w:pPr><w:r><w:t>Chapter one ends</w:t></w:r></w:p><w:p><w:r><w:t>Two</w:t></w:r></w:p>',
     lambda html: (re.search(r'<p data-src="/0/0".*?</p>', html).group(), ""),
     r'paragraph /0/0 "Chapter one ends" cannot be deleted: it holds'),
    (table([["Only", "Other"]]).replace('<w:p w14:paraId="50000000"><w:r><w:t>Only</w:t></w:r></w:p>',
                                         '<w:sdt><w:sdtPr/><w:sdtContent><w:p w14:paraId="50000000"><w:r><w:t>Only'
                                         '</w:t></w:r></w:p></w:sdtContent></w:sdt>'),
     lambda html: ('<p data-src="/0/0/2/0/1/1/0"><span data-run="/0/0/2/0/1/1/0/0">Only</span></p>', ""),
     r'paragraph /0/0/2/0/1/1/0 "Only" cannot be deleted: it is the last paragraph of cell /0/0/2/0'),
    (table([["Only", "Other"]]),
     lambda html: ('<p data-src="/0/0/2/0/1"><span data-run="/0/0/2/0/1/0">Only</span></p>', ""),
     r'paragraph /0/0/2/0/1 "Only" cannot be deleted: it is the last paragraph of cell /0/0/2/0'),
    (MERGED,
     lambda html: ('</tr>\n<tr data-src="/0/0/4">', "</tr>\n" + re.search(r'<tr data-src="/0/0/2">.*?</tr>', html)
                   .group() + '<tr data-src="/0/0/4">'),
     r'the new row "A B" cannot go after row /0/0/3: a vertical merge crosses that place'),
    (f"<w:p>{FORM_TEXT}</w:p>", lambda html: field_value(html, "/0/0/0-4", "20261"),
     r'paragraph /0/0 "2026": its field /0/0/0-4 "20261" is longer than its 4 characters'),
    (f"<w:p>{DROPDOWN}</w:p>", lambda html: field_value(html, "/0/0/0", "라"),
     r'paragraph /0/0 "나": its field /0/0/0 "라" is not one of its choices'),
    ("<w:p><w:r><w:t>Text</w:t></w:r></w:p>", None, "received.docx changed since it was imported"),
    (f"<w:p><w:r><w:t xml:space=\"preserve\">Page </w:t></w:r>{MARK_XML[-1]}</w:p>",
     lambda html: ('data-locked="field">1</span>', 'data-locked="field">2</span>'),
     r'paragraph /0/0 "Page 1": its locked field /0/0/1-5 "1" was edited; undo the edit'),
    (MERGED, lambda html: (re.search(r'<tr data-src="/0/0/3">.*?</tr>', html).group(), ""),
     r'row /0/0/3 "C D" cannot be deleted: a vertical merge in its cells reaches another row'),
    (table([["Only"]]), lambda html: (re.search(r'<tr data-src="/0/0/2">.*?</tr>', html).group(), ""),
     r'table /0/0 "Only": its last row cannot be deleted; delete the table instead'),
    (BOUND_CELL, lambda html: (re.search(r'<table data-src="/0/0">.*?</table>', html, re.S).group(), ""),
     r'table /0/0 "Bound " cannot be deleted: it holds locked field /0/0/2/0/1/1/0'),
], ids=["section break", "a cell's last paragraph in a control", "a cell's only paragraph", "a row under a merge",
        "past maxLength", "outside the list", "received file changed", "a locked item edited", "a row a merge crosses", "a table's last row",
        "a table holding a locked paragraph"])
def test_what_cannot_be_written_back_fails_and_writes_nothing(tmp_path, body, edit, message):
    """Catches: each refusal missing, so Word gets a file without its section settings, a cell
    without a paragraph, a broken vertical merge, a form field longer than it allows or a
    dropdown showing no item of its list; a changed received file patched anyway; anything
    written before the refusal; an edited locked item (the diff's locked_errors) exported; a row
    deleted out of a vertical merge; a table left without rows; a table deleted with a locked
    paragraph in a cell, which the diff does not see."""
    folder = received_folder(tmp_path, word_docx(body))
    if edit is None:
        edited(folder, (">Text<", ">Test<"))
        (folder / "received.docx").write_bytes((folder / "received.docx").read_bytes() + b"\0")
    else:
        edited(folder, edit(content_of(folder)))
    with pytest.raises(ReceivedFileError, match=message):
        exported(folder)
    assert not (folder.parent / "out.docx").exists()


STATES = ('<w14:checkedState w14:val="2612" w14:font="MS Gothic"/>'
          '<w14:uncheckedState w14:val="2610" w14:font="MS Gothic"/>')
FIELDS = (
    '<w:p><w:r><w:t xml:space="preserve">Name: </w:t></w:r>'
    '<w:sdt><w:sdtPr><w:alias w:val="성명"/><w:text/></w:sdtPr><w:sdtContent><w:r><w:rPr><w:b/></w:rPr>'
    '<w:t>홍길동</w:t></w:r></w:sdtContent></w:sdt>'
    '<w:r><w:t xml:space="preserve"> Class: </w:t></w:r>' + DROPDOWN
    + '<w:sdt><w:sdtPr><w:alias w:val="날짜"/><w:date w:fullDate="2026-12-01T00:00:00Z"><w:dateFormat '
    'w:val="yyyy년 M월 d일"/><w:lid w:val="ko-KR"/></w:date></w:sdtPr><w:sdtContent><w:r><w:t>2026년 12월 1일</w:t>'
    '</w:r></w:sdtContent></w:sdt>'
    f'<w:sdt><w:sdtPr><w:alias w:val="동의"/><w14:checkbox><w14:checked w14:val="0"/>{STATES}</w14:checkbox>'
    '</w:sdtPr><w:sdtContent><w:r><w:rPr><w:rFonts w:ascii="MS Gothic" w:hAnsi="MS Gothic"/></w:rPr><w:t>☐</w:t>'
    '</w:r></w:sdtContent></w:sdt>'
    '<w:sdt><w:sdtPr><w:tag w:val="이름"/><w:placeholder><w:docPart w:val="X"/></w:placeholder><w:showingPlcHdr/>'
    '</w:sdtPr><w:sdtContent><w:r><w:rPr><w:rStyle w:val="PlaceholderText"/><w:i/></w:rPr><w:t>이름을 입력하세요</w:t>'
    '</w:r></w:sdtContent></w:sdt></w:p>'
    f'<w:p>{FORM_TEXT}<w:r><w:t xml:space="preserve"> </w:t></w:r>'
    '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="Check"/><w:enabled/><w:calcOnExit w:val="0"/>'
    '<w:checkBox><w:sizeAuto/><w:default w:val="0"/></w:checkBox></w:ffData></w:fldChar></w:r>'
    '<w:r><w:instrText xml:space="preserve"> FORMCHECKBOX </w:instrText></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
    '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="Pick"/><w:enabled/><w:calcOnExit w:val="0"/>'
    '<w:ddList><w:listEntry w:val="가"/><w:listEntry w:val="나"/><w:listEntry w:val="다"/></w:ddList></w:ffData>'
    '</w:fldChar></w:r><w:r><w:instrText xml:space="preserve"> FORMDROPDOWN </w:instrText></w:r>'
    '<w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t xml:space="preserve"> kept</w:t></w:r></w:p>')


def test_a_filled_placeholder_takes_the_controls_own_run_format(tmp_path):
    """Catches: a filled placeholder keeping the prompt run's look (italic, grey) instead of the
    control's w:sdtPr/w:rPr, which Word gives text typed into a shown placeholder; and a control
    whose placeholder is off (w:showingPlcHdr w:val="0") losing its own run's format."""
    data = word_docx('<w:p><w:sdt><w:sdtPr><w:rPr><w:b/></w:rPr><w:tag w:val="이름"/><w:showingPlcHdr/></w:sdtPr>'
                     '<w:sdtContent><w:r><w:rPr><w:rStyle w:val="PlaceholderText"/><w:i/></w:rPr>'
                     '<w:t>이름을 입력하세요</w:t></w:r></w:sdtContent></w:sdt>'
                     '<w:sdt><w:sdtPr><w:rPr><w:b/></w:rPr><w:tag w:val="부서"/><w:showingPlcHdr w:val="0"/></w:sdtPr>'
                     '<w:sdtContent><w:r><w:rPr><w:u w:val="single"/></w:rPr><w:t>개발</w:t></w:r></w:sdtContent></w:sdt></w:p>')
    folder = received_folder(tmp_path, data)
    html = content_of(folder)
    edited(folder, field_value(html, "/0/0/0", "이영희"), field_value(html, "/0/0/1", "연구"))
    out, _ = exported(folder)
    text = part(out).decode()
    assert '<w:sdtContent><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">이영희</w:t></w:r></w:sdtContent>' in text
    assert '<w:sdtContent><w:r><w:rPr><w:u w:val="single"/></w:rPr><w:t xml:space="preserve">연구</w:t></w:r></w:sdtContent>' in text
    assert "<w:i/>" not in text and "PlaceholderText" not in text


def test_fields_and_checkboxes_write_only_their_value(tmp_path):
    """Catches: a field written by rewriting its paragraph's other runs; a filled placeholder
    still showing as one (w:showingPlcHdr or the PlaceholderText style kept); a dropdown's
    w:lastValue or a date's w:fullDate left naming the old value; a checkbox control's glyph
    left as it was; a FORMCHECKBOX's new w:checked put before w:default (C11); a FORMDROPDOWN
    without w:result; a FORMTEXT keeping its old result runs."""
    data = word_docx(FIELDS)
    folder = received_folder(tmp_path, data)
    html = content_of(folder)
    edited(folder, field_value(html, "/0/0/1", "김철수"), field_value(html, "/0/0/3", "다"),
           field_value(html, "/0/0/4", "2026년 12월 25일"),
           ('data-src="/0/0/5" data-field="checkbox" data-name="동의">',
            'data-src="/0/0/5" data-field="checkbox" data-name="동의" checked>'),
           field_value(html, "/0/0/6", "이영희"), field_value(html, "/0/1/0-4", "2027"),
           ('data-src="/0/1/6-8" data-field="checkbox" data-name="Check">',
            'data-src="/0/1/6-8" data-field="checkbox" data-name="Check" checked>'),
           field_value(html, "/0/1/9-11", "다"))
    out, result = exported(folder)
    text = part(out).decode()
    for kept in ('<w:r><w:t xml:space="preserve">Name: </w:t></w:r><w:sdt>',
                 '</w:sdt><w:r><w:t xml:space="preserve"> Class: </w:t></w:r><w:sdt>',
                 '<w:r><w:t xml:space="preserve"> </w:t></w:r><w:r><w:fldChar w:fldCharType="begin">',
                 '<w:r><w:t xml:space="preserve"> kept</w:t></w:r></w:p>'):
        assert kept in text
    assert '<w:sdtContent><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">김철수</w:t></w:r></w:sdtContent>' in text
    assert '<w:dropDownList w:lastValue="c">' in text and ">다</w:t></w:r></w:sdtContent>" in text
    assert '<w:date w:fullDate="2026-12-25T00:00:00Z">' in text
    assert '<w14:checked w14:val="1"/>' in text and "<w:t>☒</w:t>" in text
    assert "showingPlcHdr" not in text and "PlaceholderText" not in text
    # The placeholder run's italic is the prompt's look: Word types into a shown placeholder with
    # the control's own w:sdtPr/w:rPr, which this control has none of.
    assert '<w:sdtContent><w:r><w:t xml:space="preserve">이영희</w:t></w:r></w:sdtContent>' in text
    assert ('<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:rPr><w:noProof/></w:rPr>'
            '<w:t xml:space="preserve">2027</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>') in text
    assert '<w:checkBox><w:sizeAuto/><w:default w:val="0"/><w:checked w:val="1"/></w:checkBox>' in text
    assert '<w:ddList><w:result w:val="2"/><w:listEntry w:val="가"/>' in text
    assert "2026</w:t>" not in text
    assert result["notes"][0].startswith("6 fields filled, 2 checkboxes set; ")
    round_trips(folder, out)


def test_text_typed_into_an_empty_run_takes_its_look(tmp_path):
    """Task 5 carry. Catches: text the agent types into a received empty run (shown as an empty
    span, which the reader drops) refused as naming no run, or written without the run's look;
    a literal tab in typed text written inside w:t instead of as w:tab."""
    data = word_docx('<w:p><w:r><w:rPr><w:b/></w:rPr></w:r></w:p><w:p><w:r><w:t>a</w:t></w:r></w:p>')
    folder = received_folder(tmp_path, data)
    edited(folder, ('<span data-run="/0/0/0" style="font-weight: 700"></span>',
                    '<span data-run="/0/0/0" style="font-weight: 700">typed</span>'), (">a<", ">a\tb<"))
    out, _ = exported(folder)
    text = part(out).decode()
    assert '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">typed</w:t></w:r></w:p>' in text
    assert '<w:t xml:space="preserve">a</w:t><w:tab/><w:t xml:space="preserve">b</w:t>' in text


REVISED = ('<w:p><w:r><w:rPr><w:i/><w:rPrChange w:id="7" w:author="A" w:date="2026-12-01T00:00:00Z"><w:rPr/>'
           '</w:rPrChange></w:rPr><w:t>revised words</w:t></w:r></w:p>')


def test_a_run_holding_a_tracked_format_change_keeps_its_look(tmp_path):
    """Review Important 1. Catches: a mark set on a copy of a w:rPr holding another author's
    w:rPrChange, which puts the agent's bold inside that author's revision (rejecting it in Word
    would drop the bold); a text-only change losing the revision."""
    data = word_docx(REVISED)
    folder = received_folder(tmp_path, data)
    edited(folder, (">revised words<", ">revised <b>words</b><"))
    with pytest.raises(ReceivedFileError, match=r'paragraph /0/0 "revised words": run /0/0/0: its look cannot change: '
                                                 r"its formatting is another author's tracked change"):
        exported(folder)
    assert not (folder.parent / "out.docx").exists()

    folder = received_folder(tmp_path / "again", data)
    edited(folder, (">revised words<", ">revised text<"))
    out, _ = exported(folder)
    rpr = re.search(rb"<w:rPr>.*?</w:rPrChange></w:rPr>", part(data)).group()
    assert rpr + b'<w:t xml:space="preserve">revised text</w:t>' in part(out)


@pytest.mark.parametrize("typed", ['<i> more</i>', " more"], ids=["neighbour_same_look", "neighbour_plain"])
def test_new_text_beside_a_revised_run_is_no_part_of_the_revision(tmp_path, typed):
    """Review of fix round 1. Catches: text typed outside every run, which takes its w:rPr from
    the neighbouring run, written inside that run's w:rPrChange (another author's revision) or
    refused naming a run the agent never touched."""
    data = word_docx(REVISED)
    folder = received_folder(tmp_path, data)
    edited(folder, (">revised words</span>", f">revised words</span>{typed}"))
    out, _ = exported(folder)
    text = part(out).decode()
    assert text.count("w:rPrChange") == 2  # the received run's start and end tags only
    # Task 14b: typed text takes no drawn mark from its neighbour, so plain text needs no w:i off.
    italic = "<w:rPr><w:i/></w:rPr>" if "<i>" in typed else ""
    assert f'<w:r>{italic}<w:t xml:space="preserve"> more</w:t></w:r>' in text
    round_trips(folder, out)


@pytest.mark.parametrize("mixed", ["own_text_plus_after", "before_plus_own_text"])
def test_typed_text_beside_a_revised_runs_own_text_is_a_run_of_its_own(tmp_path, mixed):
    """Re-review of fix round 2. Catches: the revised run's own (edited) text and text typed
    beside it in the same look written as one run, so the typed text lands inside A's
    w:rPrChange, or A's own text loses its revision."""
    data = word_docx(REVISED)
    folder = received_folder(tmp_path, data)
    own = re.search(r'<span data-run="/0/0/0"[^>]*>revised words</span>', content_of(folder)).group()
    changed = own.replace("revised words", "revised text")
    edited(folder, (own, changed + "<i> more</i>" if mixed == "own_text_plus_after" else "<i>more </i>" + changed))
    out, _ = exported(folder)
    runs = etree.fromstring(part(out))[0][0].findall(f"{{{W}}}r")
    holding = ["".join(run.itertext()) for run in runs if run.find(f".//{{{W}}}rPrChange") is not None]
    assert part(out).count(b"<w:rPrChange") == 1 and holding == ["revised text"]
    assert sorted("".join(run.itertext()) for run in runs) == sorted(["revised text", " more" if mixed ==
                                                                       "own_text_plus_after" else "more "])
    round_trips(folder, out)


def test_rewritten_runs_keep_what_the_page_cannot_show(tmp_path):
    """Review Minors 2 and 3. Catches: a colour the agent takes off written as black
    (w:val="000000", which differs from Word's automatic colour on dark shading); a line break
    of a rewritten run losing its w:type and w:clear, or a w:cr turned into a w:br."""
    data = word_docx('<w:p><w:r><w:rPr><w:color w:val="FF0000"/></w:rPr><w:t>red</w:t>'
                     '<w:br w:type="textWrapping" w:clear="all"/><w:t>next</w:t><w:cr/><w:t>end</w:t></w:r></w:p>')
    folder = received_folder(tmp_path, data)
    edited(folder, ('<span data-run="/0/0/0" style="color: #FF0000">red<br>next<br>end</span>',
                    '<span data-run="/0/0/0">red<br>later<br>end</span>'))
    out, _ = exported(folder)
    assert ('<w:r><w:rPr><w:color w:val="auto"/></w:rPr><w:t xml:space="preserve">red</w:t>'
            '<w:br w:type="textWrapping" w:clear="all"/><w:t xml:space="preserve">later</w:t><w:cr/>'
            '<w:t xml:space="preserve">end</w:t></w:r>') in part(out).decode()
    round_trips(folder, out)


def test_every_refused_block_is_named(tmp_path):
    """Review Minor 5. Catches: the export stopping at the first block it refuses, so the agent
    fixes one and meets the next on each try."""
    data = word_docx(f'<w:p><w:pPr>{SECTION}</w:pPr><w:r><w:t>Chapter one ends</w:t></w:r></w:p>'
                     f'<w:p>{FORM_TEXT}</w:p><w:p>{DROPDOWN}</w:p>')
    folder = received_folder(tmp_path, data)
    html = content_of(folder)
    edited(folder, (re.search(r'<p data-src="/0/0".*?</p>', html).group(), ""),
           field_value(html, "/0/1/0-4", "20261"), field_value(html, "/0/2/0", "라"))
    with pytest.raises(ReceivedFileError) as refused:
        exported(folder)
    assert [line.split(" ")[1] for line in str(refused.value).splitlines()] == ["/0/0", "/0/1", "/0/2"]


def test_a_header_keeps_its_last_paragraph(tmp_path):
    """Review Minor 6. Catches: the last paragraph of a header deleted, leaving a w:hdr Word
    needs a paragraph in."""
    folder = received_folder(tmp_path, word_docx("<w:p><w:r><w:t>Body</w:t></w:r></w:p>", header=HEADER))
    found = re.search(r'<p data-src="word/header1.xml#/0".*?</p>', content_of(folder)).group()
    edited(folder, (found, ""))
    with pytest.raises(ReceivedFileError, match=r'paragraph word/header1.xml#/0 "Header text bold" cannot be deleted: '
                                                 r"it is the last paragraph of the header word/header1.xml#/"):
        exported(folder)


def test_received_text_survives_a_round_trip(tmp_path):
    """Review Focus. Catches: a paragraph the edit does not reach written again, so its &lt;,
    &amp;, quote, &#160; and tab come back re-escaped or as other characters."""
    data = word_docx('<w:p><w:r><w:t xml:space="preserve">a &lt; b &amp; c "d" e&#160;f</w:t><w:tab/><w:t>g</w:t>'
                     '</w:r></w:p><w:p><w:r><w:t>edit me</w:t></w:r></w:p>')
    folder = received_folder(tmp_path, data)
    edited(folder, (">edit me<", ">edited<"))
    out, _ = exported(folder)
    received_part, out_part = part(data), part(out)
    where = span(received_part, (0, 1))
    around(received_part, out_part, where.start, where.end)
    assert b'a &lt; b &amp; c "d" e&#160;f</w:t><w:tab/>' in out_part
    round_trips(folder, out)


# The property: each single edit on a Word-shaped file changes only what it reaches.

HEADER = '<w:p><w:r><w:t xml:space="preserve">Header text </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>bold</w:t></w:r></w:p>'
BASE = (
    f'<w:p w14:paraId="0C0C0C0C">{TWELVE}<w:r>{BOLD_RPR}<w:t>bold words</w:t></w:r></w:p>'
    + MARKS
    + '<w:p><w:pPr><w:pStyle w:val="ListParagraph"/><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
    '</w:pPr><w:r><w:t>One</w:t></w:r></w:p>'
    '<w:p><w:pPr><w:pStyle w:val="ListParagraph"/><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
    '</w:pPr><w:r><w:t>Two</w:t></w:r></w:p>'
    '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:t xml:space="preserve">a &lt; b &amp; "c"</w:t><w:tab/>'
    '<w:t>d&#160;e</w:t></w:r></w:p>'
    + FIELDS
    + table([["Name", "Kim"], ["Age", "41"], ["Town", "Seoul"]])
    + RESTYLE
    + '<w:p><w:r><w:rPr><w:caps/><w:strike/><w:highlight w:val="yellow"/></w:rPr><w:t>struck words</w:t></w:r>'
    '<w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden words</w:t></w:r><w:r><w:t xml:space="preserve"> shown words</w:t>'
    '</w:r></w:p>')
#: Text a seeded edit writes: Latin, Hangul, escaped markup characters and a no-break space.
WORDS = ["new", "words", "한글", "&lt;tag&gt;", "&amp;", "&quot;q&quot;", "a&#160;b", "x"]
KINDS = ("text", "restyle", "add paragraph", "delete paragraph", "add row", "delete row", "fill field", "tick")


def seeded_edit(html: str, rng: random.Random, kind: str) -> tuple[str, str, tuple[str, str, bool]]:
    """One edit of *kind*: the new content and where it reaches, as (part, address, insertion):
    the element or run range (a run group, a field's control or its runs from begin to end)
    whose span holds it, or with insertion the element it goes after."""
    def words() -> str:
        return " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 3)))

    if kind in ("text", "restyle"):
        spans = list(re.finditer(r'<span data-run="([^"]+)"((?: style="[^"]*")?)>([^<]{2,})</span>', html))
        found = rng.choice(spans)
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
        where = (parse_address(found.group(1), MAIN).part, found.group(1), False)
        return html.replace(found.group(), f'<span data-run="{found.group(1)}"{found.group(2)}>{new}</span>'), \
            "", where
    if kind in ("add paragraph", "delete paragraph"):
        paragraphs = [found for found in re.finditer(r'<p data-src="(/0/\d+)"([^>]*)>(.*?)</p>', html)
                      if kind == "add paragraph" or "data-locked" not in found.group(3)
                      and "data-field" not in found.group(3)]
        found = rng.choice(paragraphs)
        if kind == "delete paragraph":
            return html.replace(found.group(), ""), "", (MAIN, found.group(1), False)
        return (html.replace(found.group(), f"{found.group()}<p{found.group(2)}>{words()}</p>"), "",
                (MAIN, found.group(1), True))
    if kind in ("add row", "delete row"):
        rows = list(re.finditer(r'<tr data-src="([^"]+)">(.*?)</tr>', html))
        found = rng.choice(rows)
        if kind == "delete row":
            return html.replace(found.group(), ""), "", (MAIN, found.group(1), False)
        copy = ADDRESS.sub("", re.sub(r'<p data-src="[^"]*"([^>]*)>.*?</p>', lambda m: f"<p{m.group(1)}>{words()}</p>",
                                      found.group()))
        return html.replace(found.group(), found.group() + copy), "", (MAIN, found.group(1), True)
    if kind == "fill field":
        fields = list(re.finditer(r'<span data-src="([^"]+)" data-field="text"([^>]*)>([^<]*)</span>', html))
        found = rng.choice(fields)
        choices = re.search(r'data-choices="([^"]*)"', found.group(2))
        if choices:
            value = rng.choice([c for c in re.findall(r"&quot;([^&]*)&quot;", choices.group(1))])
        elif "날짜" in found.group(2):
            value = f"2027년 {rng.randint(1, 12)}월 {rng.randint(1, 28)}일"
        elif "Year" in found.group(2):
            value = str(rng.randint(1000, 9999))
        else:
            value = words()
        new = found.group().replace(f">{found.group(3)}</span>", f">{value}</span>")
    else:
        found = rng.choice(list(re.finditer(r'<input type="checkbox" data-src="([^"]+)"[^>]*>', html)))
        new = found.group().replace(" checked>", ">") if " checked>" in found.group() else found.group()[:-1] + " checked>"
    return html.replace(found.group(), new), "", (parse_address(found.group(1), MAIN).part, found.group(1), False)


def reach(data: bytes, address: str, insertion: bool) -> tuple[int, int]:
    """The byte range of the element or run range *address* names; with *insertion* the empty
    range after it."""
    found = parse_address(address, MAIN)
    last = found.path if found.last is None else (*found.path[:-1], found.last)
    spans = element_spans(data, {found.path, last})
    return (spans[last].end, spans[last].end) if insertion else (spans[found.path].start, spans[last].end)


def test_each_single_edit_changes_only_what_it_reaches(tmp_path):
    """The central promise, over 96 seeded single edits (text in a run, a restyle, a paragraph
    or row added or deleted, a field filled, a checkbox ticked) on a Word file holding the
    Review Focus shapes and a header: each untouched entry keeps its ZipInfo, bytes and place,
    the changed part keeps every byte before and after the run group, field, paragraph or row
    the edit reaches, and the export imports again as the edited content. Catches: any edit
    writing more than it reaches (a neighbouring run of the paragraph, the paragraph, a
    neighbour, the part); an insertion at the wrong place; an
    edit the export loses or writes otherwise than the page shows it; an edit refused that
    should be written (every seed must be accepted)."""
    data = word_docx(BASE, styles=LIST_STYLES, numbering=NUMBERING, header=HEADER)
    folder = received_folder(tmp_path, data)
    original = content_of(folder)
    accepted = {kind: 0 for kind in KINDS}
    for seed in range(96):
        rng = random.Random(seed)
        kind = KINDS[seed % len(KINDS)]
        html, _, (part_name, address, insertion) = seeded_edit(original, rng, kind)
        (folder / "content.html").write_text(html, "utf-8")
        out, result = exported(folder, f"out{seed}.docx")
        assert shape(reimported(out)) == shape(html), (seed, kind)
        accepted[kind] += 1
        if not result["parts"]:  # a restyle to the look the text has, or a choice it holds
            assert out == data
            continue
        kept_entries(data, out, {part_name})
        assert result["parts"] == [part_name], (seed, kind)
        received_part, out_part = part(data, part_name), part(out, part_name)
        around(received_part, out_part, *reach(received_part, address, insertion))
    assert accepted == {kind: 12 for kind in KINDS}


def test_several_edits_at_once_change_only_what_they_reach(tmp_path):
    """48 seeds of two to four edits of any kinds in one export (so a rewrite and a fill in one
    paragraph, or a deletion and an addition at one anchor, meet). Every export imports again
    as the edited content, with every part it does not name kept as received. Catches: edits that are right alone and
    wrong together (an insertion against a removed anchor, a field and its paragraph's runs
    rewritten over each other, a deletion beside an addition losing either)."""
    data = word_docx(BASE, styles=LIST_STYLES, numbering=NUMBERING, header=HEADER)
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
            out, result = exported(folder, f"out{seed}.docx")
        except ReceivedFileError as error:
            assert re.search(r"/\d", str(error)), str(error)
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
from tests.received import peak_mib, word_docx
from html_mcp_web.received.importer import import_file
from html_mcp_web.received.export import export_received
paragraphs = {paragraphs}
body = "".join('<w:p w14:paraId="1{{0:07X}}"><w:pPr><w:jc w:val="left"/></w:pPr><w:r w:rsidR="00A1"><w:rPr><w:b/>'
               '</w:rPr><w:t xml:space="preserve">Paragraph {{0}} has </w:t></w:r><w:r><w:t>some words</w:t></w:r>'
               '</w:p>'.format(n) for n in range(paragraphs))
data = word_docx(body)
tags = body.count("<")
del body
with tempfile.TemporaryDirectory(dir={cache!r}) as project:
    project = Path(project)
    folder = project / import_file(project, project / "c.yaml", data, "big.docx", native=False)["folder"]
    content = (folder / "content.html").read_text("utf-8")
    target = '<span data-run="/0/{{0}}/2">some words</span>'.format(paragraphs // 2)
    assert content.count(target) == 1
    (folder / "content.html").write_text(content.replace(target, target.replace("some", "other")), "utf-8")
    del content
    started = time.perf_counter()
    result = export_received(folder, folder / "content.html", project / "out.docx")
    seconds = time.perf_counter() - started
print(len(data), tags, round(seconds, 1), peak_mib())
print(result["notes"][0])
"""


def test_a_large_document_with_one_word_changed_exports_in_bounded_time_and_memory(tmp_path):
    """Hostile cost. Catches: an export whose cost for one change grows faster than the
    document (the whole part rewritten, a tree kept twice, a scan per block). 40,000 paragraphs (about 640,000 tags, a 3 MB part) with
    one word changed: the export (comparison, patch, splice check, rezip, read-back) runs in a
    fresh process so its peak RSS is its own."""
    root = str(Path(__file__).resolve().parent.parent)
    done = subprocess.run([sys.executable, "-c", COST.format(root=root, cache=str(tmp_path), paragraphs=40_000)],
                          capture_output=True, text=True, timeout=600, cwd=root)
    assert done.returncode == 0, done.stderr[-3000:]
    sizes, notes = done.stdout.strip().splitlines()
    _, tags, seconds, peak_mib = sizes.split()
    assert int(tags) > 600_000
    assert notes == "1 paragraph changed; word/document.xml rewritten, every other part kept as received"
    assert float(seconds) < 60, f"{seconds} s, peak {peak_mib} MiB"
    assert_peak_under(peak_mib, 800, f"{seconds} s, peak {peak_mib} MiB")


def test_typed_text_beside_a_plain_rewritten_run_of_its_look_joins_that_run(tmp_path):
    """Task 11 deferred minor. Catches: text typed beside a run the agent rewrote, in the same
    look, written as a w:r of its own although the run holds nothing typed text may not take
    (no revision, caps or border); one that does hold such a property still gets a run of its
    own, so the typed text never takes it."""
    plain = '<w:p><w:r><w:rPr><w:sz w:val="20"/></w:rPr><w:t>plain words</w:t></w:r></w:p>'
    capped = '<w:p><w:r><w:rPr><w:caps/></w:rPr><w:t>capped words</w:t></w:r></w:p>'
    folder = received_folder(tmp_path, word_docx(plain + capped))
    for words in ("plain words", "capped words"):
        own = re.search(rf'<span data-run="[^"]*"[^>]*>{words}</span>', content_of(folder)).group()
        edited(folder, (own, own.replace(words, words.upper()[:1] + words[1:]) + " more"))
    out, _ = exported(folder)
    paragraphs = etree.fromstring(part(out))[0].findall(f"{{{W}}}p")
    texts = [["".join(run.itertext()) for run in paragraph.findall(f"{{{W}}}r")] for paragraph in paragraphs]
    assert texts == [["Plain words more"], ["Capped words", " more"]]
    round_trips(folder, out)


def test_a_changed_data_run_is_named_as_the_agents_change(tmp_path):
    """Task 14 deferred minor. Catches: a data-run changed to an address the paragraph does not
    hold refused as the import's fault ("import the file again"), not as an edit to undo."""
    folder = received_folder(tmp_path, word_docx("<w:p><w:r><w:t>One</w:t></w:r></w:p>"))
    edited(folder, ('data-run="/0/0/0"', 'data-run="/0/0/9"'))
    with pytest.raises(ReceivedFileError, match=r"run /0/0/9 is not a run of the received paragraph; write its text "
                                                r"without data-run"):
        exported(folder)


def test_a_new_paragraph_after_a_heading_is_written_as_body_text(tmp_path):
    """Final review Minor 4. Catches: a new paragraph right after a Word heading cloned from it,
    so the file gained a Heading 1 drawn plain, standing in the navigation pane and an updated
    table of contents: it takes the next body paragraph's format; a Hangul 개요 paragraph is a
    heading to the import too."""
    styles = ('<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>'
              '<w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/></w:rPr></w:style>')
    body = ('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Title</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:jc w:val="both"/></w:pPr><w:r><w:t>Body</w:t></w:r></w:p>')
    folder = received_folder(tmp_path, word_docx(body, styles=styles))
    from html_mcp_web.received.record import read_record

    assert read_record(folder).headings == ["/0/0"]
    body_style = re.search(r'<p data-src="/0/1"( style="[^"]*")?>', content_of(folder)).group(1) or ""
    edited(folder, ("Title</span></p>", f"Title</span></p><p{body_style}>Added</p>"))
    out, result = exported(folder)
    added = etree.fromstring(part(out))[0].findall(f"{{{W}}}p")[1]
    assert "".join(added.itertext()) == "Added"
    assert added.find(f"{{{W}}}pPr/{{{W}}}pStyle") is None and added.find(f"{{{W}}}pPr/{{{W}}}jc") is not None
    round_trips(folder, out)
