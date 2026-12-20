"""List labels (numbering and bullets) a received file's paragraphs show on the page.

Every document here goes through the import tests' `imported`, so it reads back with
read_content and compares as no change with itself. Each test names the mutation of labels.py,
docx_import.py, hwpx_import.py or markup.label_html it catches.
"""
from __future__ import annotations

import re
import time

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.received.diff import compare  # noqa: E402
from html_mcp_web.received.docx_import import import_docx  # noqa: E402
from html_mcp_web.received.hwpx_import import import_hwpx  # noqa: E402
from html_mcp_web.received.labels import Counter, number_text  # noqa: E402
from html_mcp_web.received.markup import Para, TableBlock, label_html, read_content  # noqa: E402
from html_mcp_web.received.package import Package, ReceivedFileError  # noqa: E402
from tests.received import HEADER, SECT_PR, hangul_hwpx, word_docx  # noqa: E402
from tests.test_docx_import import imported as word_imported  # noqa: E402
from tests.test_docx_import import page_html  # noqa: E402
from tests.test_hwpx_import import COLPR, cell, p, r, t, tbl  # noqa: E402
from tests.test_hwpx_import import imported as hangul_imported  # noqa: E402


@pytest.mark.parametrize("format, expected", [
    ("decimal", ["1", "3", "14"]),
    ("decimalZero", ["01", "03", "14"]),
    ("upperRoman", ["I", "III", "XIV"]),
    ("lowerRoman", ["i", "iii", "xiv"]),
    ("upperLetter", ["A", "C", "N"]),
    ("lowerLetter", ["a", "c", "n"]),
    ("ganada", ["가", "다", "하"]),
    ("chosung", ["ㄱ", "ㄷ", "ㅎ"]),
    ("decimalEnclosedCircle", ["①", "③", "⑭"]),
    ("none", ["", "", ""]),
    ("DIGIT", ["1", "3", "14"]),
    ("CIRCLED_DIGIT", ["①", "③", "⑭"]),
    ("ROMAN_CAPITAL", ["I", "III", "XIV"]),
    ("ROMAN_SMALL", ["i", "iii", "xiv"]),
    ("LATIN_CAPITAL", ["A", "C", "N"]),
    ("LATIN_SMALL", ["a", "c", "n"]),
    ("HANGUL_SYLLABLE", ["가", "다", "하"]),
    ("HANGUL_JAMO", ["ㄱ", "ㄷ", "ㅎ"]),
    ("CIRCLED_HANGUL_SYLLABLE", ["㉮", "㉰", "㉻"]),
    ("bogus", ["1", "3", "14"]),
])
def test_number_formats(format, expected):
    """Catches: a format table entry wrong or missing (a missing one falls back to decimal)."""
    assert [number_text(value, format) for value in (1, 3, 14)] == expected


def test_number_formats_past_their_range_and_hostile_values():
    """Catches: ① to ⑳ run past ⑳, a letter or Roman number built for a huge value, or 0 and a
    negative value indexing backwards."""
    assert number_text(21, "decimalEnclosedCircle") == "21" and number_text(20, "CIRCLED_DIGIT") == "⑳"
    assert number_text(15, "ganada") == "가" and number_text(27, "upperLetter") == "AA"
    for format in ("upperRoman", "upperLetter", "ganada", "chosung", "CIRCLED_HANGUL_SYLLABLE", "decimalEnclosedCircle"):
        assert number_text(0, format) == "0" and number_text(-3, format) == "-3"
        assert len(number_text(10 ** 9, format)) <= 10
    assert number_text(4000, "upperRoman") == "4000"


def test_counter_steps_and_resets_deeper_levels():
    """Catches: a level not counted per definition, a deeper level kept when a level above steps,
    the start ignored, or a level above that was never counted given a value of its own."""
    counter = Counter()
    assert counter.next("a", 0, 1) == [1]
    assert counter.next("a", 1, 1) == [1, 1]
    assert counter.next("a", 1, 1) == [1, 2]
    assert counter.next("b", 0, 5) == [5]
    assert counter.next("a", 0, 1) == [2]
    assert counter.next("a", 1, 1) == [2, 1]
    # A level above that was never counted shows 0, as Word shows 0.1 for a first Heading 2.
    assert counter.next("c", 1, 1) == [0, 1]


# Word.

def numbering_level(ilvl: int, fmt: str, text: str, start: int = 1, font: str = "", style: str = "") -> str:
    fonts = f'<w:rPr><w:rFonts w:ascii="{font}" w:hAnsi="{font}" w:hint="default"/></w:rPr>' if font else ""
    pstyle = f'<w:pStyle w:val="{style}"/>' if style else ""
    return (f'<w:lvl w:ilvl="{ilvl}" w:tplc="04090019"><w:start w:val="{start}"/>{pstyle}<w:numFmt w:val="{fmt}"/>'
            f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{400 * (ilvl + 1)}" '
            f'w:hanging="400"/></w:pPr>{fonts}</w:lvl>')


def abstract(id: int, levels: str) -> str:
    return (f'<w:abstractNum w:abstractNumId="{id}" w15:restartNumberingAfterBreak="0">'
            f'<w:nsid w:val="1A2B3C{id:02d}"/><w:multiLevelType w:val="hybridMultilevel"/>{levels}</w:abstractNum>')


def num(id: int, abstract_id: int, override: str = "") -> str:
    return f'<w:num w:numId="{id}"><w:abstractNumId w:val="{abstract_id}"/>{override}</w:num>'


def numbered(text: str, num_id: int | None = None, ilvl: int | None = None, style: str = "") -> str:
    props = ""
    if num_id is not None:
        props = "<w:numPr>" + (f'<w:ilvl w:val="{ilvl}"/>' if ilvl is not None else "") + f'<w:numId w:val="{num_id}"/></w:numPr>'
    pstyle = f'<w:pStyle w:val="{style}"/>' if style else ""
    ppr = f"<w:pPr>{pstyle}{props}</w:pPr>" if pstyle or props else ""
    return f'<w:p w:rsidR="00A1">{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>'


def labels(content_html: str) -> list[tuple[str, str]]:
    """Each paragraph's (label, text), tables' cells in order."""
    found = []

    def walk(blocks):
        for block in blocks:
            if isinstance(block, Para):
                found.append((block.label, block.text))
            elif isinstance(block, TableBlock):
                for row in block.rows:
                    for each in row.cells:
                        walk(each.blocks)

    walk(read_content(content_html).body.blocks)
    return found


WORD_NUMBERING = (
    abstract(0, numbering_level(0, "decimal", "%1.") + numbering_level(1, "ganada", "%2)"))
    + abstract(1, numbering_level(0, "bullet", "", font="Symbol") + numbering_level(1, "bullet", "o", font="Courier New"))
    + abstract(2, numbering_level(0, "decimal", "%1.") + numbering_level(1, "lowerRoman", "%1.%2"))
    + num(1, 0) + num(2, 1)
    + num(3, 0, '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="5"/></w:lvlOverride>')
    + num(4, 2) + num(5, 404))


def test_word_list_labels():
    """Catches: the counter not stepped or not reset (labels 1. 가) 나) 2. 가)), the level's
    format, lvlText or start ignored, w:startOverride ignored, a Symbol bullet shown as its
    private-use character, a label on a paragraph without numbering, numId 0 or a num that names
    no definition, and %1 in a deeper level not taking level 1's format."""
    body = (numbered("one", 1, 0) + numbered("a", 1, 1) + numbered("b", 1, 1) + numbered("two", 1, 0)
            + numbered("c", 1, 1) + numbered("plain") + numbered("five", 3, 0) + numbered("six", 3, 0)
            + numbered("dot", 2, 0) + numbered("circle", 2, 1) + numbered("none", 0, 0)
            + numbered("missing", 5, 0) + numbered("x", 4, 0) + numbered("y", 4, 1) + numbered("z", 4, 1))
    _, result = word_imported(word_docx(body, numbering=WORD_NUMBERING))
    assert labels(page_html(result)) == [
        ("1.", "one"), ("가)", "a"), ("나)", "b"), ("2.", "two"), ("가)", "c"), ("", "plain"),
        ("5.", "five"), ("6.", "six"), ("•", "dot"), ("o", "circle"), ("", "none"), ("", "missing"),
        ("1.", "x"), ("1.i", "y"), ("1.ii", "z")]
    assert result.html.count("data-label") == 12
    assert '<p data-src="/0/0"><span data-label>1.</span><span data-run="/0/0/1">one</span></p>' in result.html


STYLES = (
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="ListNumber"><w:name w:val="List Number"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="ListNumber2"><w:basedOn w:val="ListNumber"/>'
    '<w:pPr><w:numPr><w:ilvl w:val="1"/></w:numPr></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading2"><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:numPr><w:numId w:val="6"/></w:numPr></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Loop1"><w:basedOn w:val="Loop2"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Loop2"><w:basedOn w:val="Loop1"/></w:style>')


def test_word_labels_come_from_the_style_chain():
    """Catches: a style's w:numPr not read, its basedOn chain not followed (ListNumber2 takes
    numId from ListNumber and its own ilvl), the level a style names by w:pStyle not used when
    the style gives no ilvl, a direct numId 0 not removing the style's numbering, and a basedOn
    cycle hanging."""
    numbering = WORD_NUMBERING + abstract(6, numbering_level(0, "decimal", "%1.") + numbering_level(
        1, "upperLetter", "%1.%2", style="Heading2")) + num(6, 6)
    body = (numbered("one", style="ListNumber") + numbered("sub", style="ListNumber2")
            + numbered("off", 0, style="ListNumber") + numbered("two", style="ListNumber")
            + numbered("head", style="Heading2") + numbered("loop", style="Loop1"))
    _, result = word_imported(word_docx(body, styles=STYLES, numbering=numbering))
    assert labels(page_html(result)) == [
        ("1.", "one"), ("가)", "sub"), ("", "off"), ("2.", "two"), ("0.A", "head"), ("", "loop")]


def test_word_labels_skip_locked_paragraphs_but_count_them_and_reach_cells():
    """Catches: a label written inside a paragraph locked whole (a data-bound control's), the
    counter not stepped for it (the next label would be 2., not 3.), and paragraphs in a table
    cell left unlabelled."""
    bound = ('<w:sdt><w:sdtPr><w:dataBinding w:xpath="/a" w:storeItemID="{1}"/></w:sdtPr><w:sdtContent>'
             f'{numbered("bound", 1, 0)}</w:sdtContent></w:sdt>')
    table = ('<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/></w:tblPr><w:tblGrid><w:gridCol w:w="4000"/></w:tblGrid>'
             f'<w:tr><w:tc><w:tcPr><w:tcW w:w="4000" w:type="dxa"/></w:tcPr>{numbered("four", 1, 0)}</w:tc></w:tr></w:tbl>')
    body = numbered("one", 1, 0) + bound + numbered("three", 1, 0) + table
    _, result = word_imported(word_docx(body, numbering=WORD_NUMBERING))
    assert '<p data-src="/0/1/1/0" data-locked="field">bound</p>' in result.html
    assert labels(page_html(result)) == [("1.", "one"), ("3.", "three"), ("4.", "four")]


def test_labels_left_as_written_compare_as_unchanged():
    """Catches: the label entering a paragraph's canonical form or its text, so an untouched
    numbered paragraph is called changed (a needless rewrite on export), here with the labels
    rewrapped over indented lines and another paragraph edited."""
    body = numbered("one", 1, 0) + numbered("a", 1, 1) + numbered("plain")
    _, result = word_imported(word_docx(body, numbering=WORD_NUMBERING))
    document = page_html(result)
    rewrapped = document.replace("<span data-label>1.</span>", "<span data-label>\n    1.\n  </span>")
    edited = rewrapped.replace(">plain<", ">plain, edited<")
    assert rewrapped != document and edited != rewrapped
    diff = compare(edited, document)
    assert diff.errors == [] and [(c.kind, c.src) for c in diff.changes] == [("changed", "/0/2")]
    assert {"/0/0", "/0/1"} <= diff.unchanged


def test_a_label_reads_back_whatever_it_holds():
    """Catches: label_html writing a control character read_content refuses (a line feed in
    w:lvlText, or one Hangul's paraHead holds), or a label left unescaped."""
    assert label_html("a\nb\x01<&>") == "<span data-label>a b &lt;&amp;&gt;</span>"
    numbering = abstract(0, numbering_level(0, "decimal", "&lt;%1&amp;&#10;&#9;>")) + num(1, 0)
    _, result = word_imported(word_docx(numbered("one", 1, 0), numbering=numbering))
    assert labels(page_html(result)) == [("<1& \t>", "one")]


def timed(function, *args):
    started = time.perf_counter()
    result = function(*args)
    return result, time.perf_counter() - started


def test_hostile_numbering_imports_in_reasonable_time():
    """Catches: the style chain or the numbering resolved per paragraph (20,000 paragraphs on a
    64-deep basedOn chain ending in a cycle, over 5,000 definitions), a level of 10**9 or a start
    of 10**30 sizing a list or a string, and a cyclic numStyleLink hanging."""
    styles = "".join(
        f'<w:style w:type="paragraph" w:styleId="S{i}"><w:basedOn w:val="S{(i + 1) % 64}"/>'
        + ('<w:pPr><w:numPr><w:numId w:val="4999"/></w:numPr></w:pPr>' if i == 40 else "") + "</w:style>"
        for i in range(64))
    styles += ('<w:style w:type="numbering" w:styleId="L1"><w:pPr><w:numPr><w:numId w:val="5001"/></w:numPr></w:pPr></w:style>')
    definitions = "".join(abstract(i, numbering_level(0, "upperLetter", "%1.", start=10 ** 30)) for i in range(5000))
    definitions += (f'<w:abstractNum w:abstractNumId="5001"><w:numStyleLink w:val="L1"/></w:abstractNum>'
                    + "".join(num(i, i) for i in range(5000)) + num(5001, 5001))
    count = 20000
    body = "".join(numbered("x", style="S0") for _ in range(count))
    body += numbered("deep", 1, 10 ** 9) + numbered("linked", 5001, 0)
    package = Package.open(word_docx(body, styles=styles, numbering=definitions))
    result, seconds = timed(import_docx, package, "t")
    assert result.report[0] == f"{count + 2} paragraphs"
    assert result.html.count("data-label") == count
    assert seconds < 10, seconds


def test_a_label_is_counted_before_it_is_written(monkeypatch):
    """Catches: the label's HTML left out of the 64 MiB count: under a limit 1,000 bytes above the
    HTML of 2,000 unnumbered paragraphs, the same paragraphs numbered (a 64-character label each)
    are refused; the limit is read at each call."""
    from html_mcp_web.received import importing

    numbering = abstract(0, numbering_level(0, "decimal", "%1" + "x" * 62)) + num(1, 0)
    plain = word_docx("".join(numbered("one") for _ in range(2000)), numbering=numbering)
    size = len(import_docx(Package.open(plain), "t").html.encode())
    monkeypatch.setattr(importing, "MAX_HTML_BYTES", size + 1000)
    import_docx(Package.open(plain), "t")
    data = word_docx("".join(numbered("one", 1, 0) for _ in range(2000)), numbering=numbering)
    with pytest.raises(ReceivedFileError, match=r"passes 0 MiB at /0/\d+"):
        import_docx(Package.open(data), "t")


# Hangul.

def para_pr(id: int, heading: str) -> str:
    return (f'<hh:paraPr id="{id}" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" '
            f'checked="0" textDir="LTR"><hh:align horizontal="JUSTIFY" vertical="BASELINE"/>{heading}</hh:paraPr>')


def para_head(level: int, fmt: str, text: str, start: int = 1) -> str:
    return (f'<hh:paraHead start="{start}" level="{level}" align="LEFT" useInstWidth="1" autoIndent="1" widthAdjust="0" '
            f'textOffsetType="PERCENT" textOffset="50" numFormat="{fmt}" charPrIDRef="4294967295" checkable="0">'
            f'{text}</hh:paraHead>')


#: Two numberings (id 1: ^1. DIGIT and ^2. HANGUL_SYLLABLE; id 2: an outline ^1) ROMAN_CAPITAL
#: and ^1.^2 LATIN_SMALL), a bullet ● (id 1), and paragraph shapes 0 to 6: none, NUMBER levels
#: 0 and 1, OUTLINE levels 0 and 1, BULLET, NUMBER level 12.
HANGUL_HEADER = HEADER[:HEADER.index("<hh:numberings")] + (
    '<hh:numberings itemCnt="2"><hh:numbering id="1" start="0">' + para_head(1, "DIGIT", "^1.")
    + para_head(2, "HANGUL_SYLLABLE", "^2.") + '</hh:numbering><hh:numbering id="2" start="0">'
    + para_head(1, "ROMAN_CAPITAL", "^1)") + para_head(2, "LATIN_SMALL", "^1.^2") + "</hh:numbering></hh:numberings>"
    '<hh:bullets itemCnt="1"><hh:bullet id="1" char="●" useImage="0">'
    '<hh:paraHead level="0" align="LEFT" useInstWidth="0" autoIndent="1" widthAdjust="0" textOffsetType="PERCENT" '
    'textOffset="50" numFormat="DIGIT" charPrIDRef="4294967295" checkable="0"/></hh:bullet></hh:bullets>'
    '<hh:paraProperties itemCnt="7">'
    + para_pr(0, '<hh:heading type="NONE" idRef="0" level="0"/>')
    + para_pr(1, '<hh:heading type="NUMBER" idRef="1" level="0"/>')
    + para_pr(2, '<hh:heading type="NUMBER" idRef="1" level="1"/>')
    + para_pr(3, '<hh:heading type="OUTLINE" idRef="0" level="0"/>')
    + para_pr(4, '<hh:heading type="OUTLINE" idRef="0" level="1"/>')
    + para_pr(5, '<hh:heading type="BULLET" idRef="1" level="0"/>')
    + para_pr(6, '<hh:heading type="NUMBER" idRef="1" level="12"/>')
    + "</hh:paraProperties>" + HEADER[HEADER.index("<hh:styles"):])
OUTLINE_SECT = SECT_PR.replace('outlineShapeIDRef="1"', 'outlineShapeIDRef="2"')


def test_hangul_list_labels():
    """Catches: the numbering's level not taken from hh:heading's level + 1, ^1 and ^2 not
    replaced in their own level's format (1. 가. 나. 2. 가.), OUTLINE taking the heading's idRef
    instead of the section's outlineShapeIDRef, a bullet's char not shown, a label on a paragraph
    whose heading is NONE, and a level the numbering does not hold labelled."""
    section = (p(r(OUTLINE_SECT + COLPR + t("first")), para="1") + p(r(t("a")), para="2") + p(r(t("b")), para="2")
               + p(r(t("second")), para="1") + p(r(t("c")), para="2") + p(r(t("plain")))
               + p(r(t("chapter")), para="3") + p(r(t("part")), para="4") + p(r(t("dot")), para="5")
               + p(r(t("deep")), para="6"))
    _, result = hangul_imported(hangul_hwpx(section, header=HANGUL_HEADER))
    assert labels(page_html(result)) == [
        ("1.", "first"), ("가.", "a"), ("나.", "b"), ("2.", "second"), ("가.", "c"), ("", "plain"),
        ("I)", "chapter"), ("I.a", "part"), ("●", "dot"), ("", "deep")]


def test_hangul_labels_stand_first_skip_tracked_paragraphs_and_reach_cells():
    """Catches: the label written after the page break item (read_content refuses a label that is
    not first), a label inside a paragraph locked whole for a tracked change, the counter not
    stepped for it, and paragraphs in a table cell left unlabelled."""
    tracked = ('<hp:p id="0" paraPrIDRef="1" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
               '<hp:run charPrIDRef="0"><hp:t>x<hp:insertBegin Id="1" TcId="1" paraend="0"/>y'
               '<hp:insertEnd Id="1" TcId="1" paraend="0"/></hp:t></hp:run></hp:p>')
    broken = p(r(t("broken")), para="1").replace('pageBreak="0"', 'pageBreak="1"', 1)
    table = p(r(tbl([cell(0, 0, p(r(t("in cell")), para="1"))], 1)))
    section = p(r(SECT_PR + COLPR + t("first")), para="1") + tracked + broken + table
    _, result = hangul_imported(hangul_hwpx(section, header=HANGUL_HEADER))
    assert labels(page_html(result)) == [("1.", "first"), ("3.", "broken"), ("4.", "in cell")]
    assert re.search(r'<p data-src="[^"]*" data-locked="tracked change">xy</p>', result.html)
    assert '<span data-label>3.</span><span data-src="' in result.html


def test_hangul_hostile_numbering_imports_in_reasonable_time():
    """Catches: the paragraph shape's heading or the numbering looked up by a scan per paragraph
    (20,000 numbered paragraphs over 5,000 numberings), and a start of 10**30 or a level of
    10**9 sizing a string or a list."""
    numberings = "".join(f'<hh:numbering id="{i}" start="0">' + para_head(1, "LATIN_CAPITAL", "^1.", start=10 ** 30)
                         + "</hh:numbering>" for i in range(1, 5001))
    header = HANGUL_HEADER.replace('<hh:numberings itemCnt="2">', f'<hh:numberings itemCnt="5002">{numberings}', 1)
    header = header.replace('<hh:heading type="NUMBER" idRef="1" level="12"/>',
                            '<hh:heading type="NUMBER" idRef="4999" level="1000000000"/>')
    count = 20000
    section = p(r(SECT_PR + COLPR + t("x")), para="1") + "".join(p(r(t("x")), para="1") for _ in range(count))
    section += p(r(t("deep")), para="6")
    package = Package.open(hangul_hwpx(section, header=header))
    result, seconds = timed(import_hwpx, package, "t")
    assert result.html.count("data-label") == count + 1 and "deep</span></p>" in result.html
    assert seconds < 10, seconds


def test_a_hangul_label_is_counted_before_it_is_written(monkeypatch):
    """Catches: the Hangul label's HTML left out of the 64 MiB count, as the Word test above."""
    from html_mcp_web.received import importing

    header = HANGUL_HEADER.replace(">^1.</hh:paraHead>", ">^1." + "x" * 62 + "</hh:paraHead>", 1)
    first = p(r(SECT_PR + COLPR + t("x")))
    plain = hangul_hwpx(first + p(r(t("x"))) * 2000, header=header)
    size = len(import_hwpx(Package.open(plain), "t").html.encode())
    monkeypatch.setattr(importing, "MAX_HTML_BYTES", size + 1000)
    import_hwpx(Package.open(plain), "t")
    with pytest.raises(ReceivedFileError, match=r"passes 0 MiB at /\d+;"):
        import_hwpx(Package.open(hangul_hwpx(first + p(r(t("x")), para="1") * 2000, header=header)), "t")


# Fix round 1.

def label_texts(result) -> list[str]:
    return [label for label, _ in labels(page_html(result)) if label]


def test_a_long_level_text_is_read_once_per_level():
    """Catches: a level's text parsed again for each paragraph (a 400 KB lvlText or paraHead of
    %2 or ^2 over 100 paragraphs took about 6 s that way), and a level text not capped."""
    numbering = abstract(0, numbering_level(0, "decimal", "%2" * 200_000)) + num(1, 0)
    package = Package.open(word_docx("".join(numbered("x", 1, 0) for _ in range(100)), numbering=numbering))
    _, seconds = timed(import_docx, package, "t")
    header = HANGUL_HEADER.replace(">^1.</hh:paraHead>", ">" + "^2" * 200_000 + "</hh:paraHead>", 1)
    first = p(r(SECT_PR + COLPR + t("x")))
    package = Package.open(hangul_hwpx(first + p(r(t("x")), para="1") * 100, header=header))
    _, hangul_seconds = timed(import_hwpx, package, "t")
    assert seconds < 1 and hangul_seconds < 1, (seconds, hangul_seconds)


def test_a_label_stays_short_whatever_its_level_text_holds():
    """Catches: a label built from the whole level text before the budget sees it (an 8 MB
    lvlText of %1 in letters from 780 built a 120 MB label per paragraph), and a label not cut
    at 256 characters."""
    import tracemalloc

    numbering = abstract(0, numbering_level(0, "upperLetter", "%1" * 4_000_000, start=780)) + num(1, 0)
    package = Package.open(word_docx("".join(numbered("x", 1, 0) for _ in range(3)), numbering=numbering))
    tracemalloc.start()
    try:
        result = import_docx(package, "t")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    found = label_texts(result)
    assert len(found) == 3 and all(0 < len(label) <= 256 for label in found)
    assert peak < 80 * 1024 * 1024, peak
    numbering = abstract(0, numbering_level(0, "upperLetter", "%1" * 32, start=780)) + num(1, 0)
    _, result = word_imported(word_docx(numbered("x", 1, 0), numbering=numbering))
    assert label_texts(result) == ["Z" * 256]


def hancom_header(levels: list[tuple[str, str]]) -> str:
    """HANGUL_HEADER with numbering 1 holding *levels* (text, format) from level 1 on and the
    paragraph shapes 7 to 16 as NUMBER levels 0 to 9 of it."""
    heads = "".join(para_head(level, fmt, text) for level, (text, fmt) in enumerate(levels, start=1))
    header = HANGUL_HEADER.replace(
        para_head(1, "DIGIT", "^1.") + para_head(2, "HANGUL_SYLLABLE", "^2."), heads, 1)
    shapes = "".join(para_pr(7 + level, f'<hh:heading type="NUMBER" idRef="1" level="{level}"/>') for level in range(10))
    return header.replace('<hh:paraProperties itemCnt="7">', '<hh:paraProperties itemCnt="17">', 1).replace(
        "</hh:paraProperties>", shapes + "</hh:paraProperties>", 1)


def test_hangul_default_levels_and_caret_n():
    """Catches: ^8 (Hancom's default level 8) left as written, ^N and ^n not written as the counts
    of levels 1 to L each followed by a dot, as python-hwpx's exporter writes them, and an empty
    level labelled."""
    from hwpx.oxml.numbering_kinds import HANCOM_NUMBERING_LEVELS

    header = hancom_header([(text, fmt) for text, fmt, _ in HANCOM_NUMBERING_LEVELS])
    section = p(r(SECT_PR + COLPR + t("x0")), para="7") + "".join(
        p(r(t(f"x{level}")), para=str(7 + level)) for level in range(1, 9))
    _, result = hangul_imported(hangul_hwpx(section, header=header))
    assert label_texts(result) == ["1.", "가.", "1)", "가)", "(1)", "(가)", "①", "㉮"]
    header = hancom_header([("^1.", "DIGIT"), ("^N", "HANGUL_SYLLABLE"), ("^n)", "DIGIT")])
    section = (p(r(SECT_PR + COLPR + t("a")), para="7") + p(r(t("b")), para="8") + p(r(t("c")), para="8")
               + p(r(t("d")), para="9"))
    _, result = hangul_imported(hangul_hwpx(section, header=header))
    assert label_texts(result) == ["1.", "1.1.", "1.2.", "1.2.1.)"]


def test_a_hangul_level_never_counted_counts_at_its_start():
    """Catches: a Hangul level above never counted shown as 0 (Word's rule), where Hancom and
    python-hwpx count it at its start and keep it: the next paragraph at that level is 2."""
    section = (p(r(OUTLINE_SECT + COLPR + t("part")), para="4") + p(r(t("chapter")), para="3")
               + p(r(t("part 2")), para="4"))
    _, result = hangul_imported(hangul_hwpx(section, header=HANGUL_HEADER))
    assert label_texts(result) == ["I.a", "II)", "II.a"]


def test_symbol_font_bullets_show_their_symbol():
    """Catches: a Hangul bullet written as its private-use character, and a known symbol-font
    bullet not shown as the symbol Hancom's text save writes (U+F09F as ●, U+F0A7 as ■; any other
    as •)."""
    for char, shown in (("", "●"), ("", "•")):
        header = HANGUL_HEADER.replace('char="●"', f'char="{char}"', 1)
        _, result = hangul_imported(hangul_hwpx(p(r(SECT_PR + COLPR + t("dot")), para="5"), header=header))
        assert label_texts(result) == [shown]
    numbering = abstract(0, numbering_level(0, "bullet", "", font="Wingdings")) + num(1, 0)
    _, result = word_imported(word_docx(numbered("x", 1, 0), numbering=numbering))
    assert label_texts(result) == ["■"]


def test_a_symbol_font_bullet_shows_the_symbol_fonts_own_character():
    """Catches: Wingdings' table read for a Word bullet in the Symbol font, so U+F0A7 (Symbol's
    club) showed ■ and U+F0FC ●; Symbol's usual bullet U+F0B7 stays •."""
    shown = []
    for char in ("\uf0a7", "\uf0fc", "\uf0b7"):
        numbering = abstract(0, numbering_level(0, "bullet", char, font="Symbol")) + num(1, 0)
        _, result = word_imported(word_docx(numbered("x", 1, 0), numbering=numbering))
        shown += label_texts(result)
    assert shown == ["\u2663", "\u2022", "\u2022"]


def test_each_style_is_read_once(monkeypatch):
    """Catches: the per-style numPr cache removed, so each paragraph walks its style chain again
    (20 styles on one chain, 2,000 paragraphs: the numPr is read once per style)."""
    from html_mcp_web.received import labels as module

    calls = []
    original = module._num_pr
    monkeypatch.setattr(module, "_num_pr", lambda style: calls.append(1) or original(style))
    styles = "".join(f'<w:style w:type="paragraph" w:styleId="D{i}">' + (f'<w:basedOn w:val="D{i + 1}"/>' if i < 19 else
                     '<w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>') + "</w:style>" for i in range(20))
    package = Package.open(word_docx(numbered("x", style="D0") * 2000, styles=styles, numbering=WORD_NUMBERING))
    result = import_docx(package, "t")
    assert result.html.count("data-label") == 2000 and len(calls) <= 20


def test_a_deep_style_chain_gives_its_numbering_whatever_the_order():
    """Catches: a cap on a non-cyclic chain (style D0 100 styles above its numbering got none),
    or a result that depends on which style of the chain a paragraph asked for first."""
    styles = "".join(f'<w:style w:type="paragraph" w:styleId="D{i}">' + (f'<w:basedOn w:val="D{i + 1}"/>' if i < 99 else
                     '<w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>') + "</w:style>" for i in range(100))
    for order in (["D0", "D60", "D99"], ["D99", "D60", "D0"], ["D60", "D0", "D99"]):
        body = "".join(numbered(style, style=style) for style in order)
        _, result = word_imported(word_docx(body, styles=styles, numbering=WORD_NUMBERING))
        assert labels(page_html(result)) == [("1.", order[0]), ("2.", order[1]), ("3.", order[2])]
