"""The imported HTML's vocabulary and the diff that decides what an export writes back.

The diff must never call an edit the owner made "unchanged" (it would be lost on export) and
should not call a block nobody touched "changed" (a needless rewrite). Each test names the
mutation of markup.py or diff.py it catches.
"""
from __future__ import annotations

import random
import re
import subprocess
import sys
from dataclasses import dataclass, field, replace

import pytest

from html_mcp_web.received.diff import Change, Diff, compare
from html_mcp_web.received.markup import (
    Break, Field, Locked, Marks, Para, Piece, Tab, TableBlock, Text, checkbox_html, field_html, label_html,
    locked_html, paragraph_html, picture_html, read_content, run_html, text_html)
from html_mcp_web.received.package import ReceivedFileError

HEAD = '<!doctype html>\n<html><head><meta charset="utf-8"><title>Letter</title></head>\n'
PAGE = '<body data-lang="en" data-page="210 297 25.4 25.4 25.4 25.4 12.7 12.7">\n'
HEADER = ('<header data-src="word/header1.xml#/"><p data-src="word/header1.xml#/0">'
          '<span data-run="word/header1.xml#/0/1">Header &amp; title</span></p></header>\n')
P1 = ('<p data-src="/0/0" style="text-align: center"><span data-label>1.</span>'
      '<span data-run="/0/0/1" style="font-weight: 700">First paragraph</span>'
      '<span data-src="/0/0/2" data-locked="bookmark"></span>'
      '<span data-run="/0/0/3">, plain tail</span><span data-src="/0/0/4" data-locked="footnote">1</span></p>\n')
P2 = '<p data-src="/0/1"><span data-run="/0/1/0-2">The second paragraph has a few words</span></p>\n'
P3 = '<p data-src="/0/2" style="margin-top: 6pt"><span data-run="/0/2/1">Third &lt;one&gt;</span></p>\n'
ROW1 = ('<tr data-src="/0/3/2">'
        '<td data-src="/0/3/2/0"><p data-src="/0/3/2/0/1"><span data-run="/0/3/2/0/1/1">Name: </span>'
        '<span data-src="/0/3/2/0/1/2" data-field="text" data-name="name" data-placeholder="Your name">Kim</span>'
        '</p></td>'
        '<td data-src="/0/3/2/1"><p data-src="/0/3/2/1/1"><input type="checkbox" data-src="/0/3/2/1/1/1" '
        'data-field="checkbox" data-name="agree" checked><span data-run="/0/3/2/1/1/2"> I agree</span></p></td></tr>\n')
ROW2 = ('<tr data-src="/0/3/3">'
        '<td data-src="/0/3/3/0"><p data-src="/0/3/3/0/1"><span data-run="/0/3/3/0/1/1">A2</span></p></td>'
        '<td data-src="/0/3/3/1"><p data-src="/0/3/3/1/1"><span data-run="/0/3/3/1/1/1">B2</span></p></td></tr>\n')
TABLE = f'<table data-src="/0/3">\n{ROW1}{ROW2}</table>\n'
P4 = '<p data-src="/0/4" data-locked="tracked change">Old <s>text</s> kept</p>\n'
TAIL = '</body></html>\n'


def document(*, header: str = HEADER, p1: str = P1, p2: str = P2, p3: str = P3, table: str = TABLE,
             p4: str = P4) -> str:
    return HEAD + PAGE + header + p1 + p2 + p3 + table + p4 + TAIL


IMPORTED = document()
BLOCKS = {"word/header1.xml#/", "word/header1.xml#/0", "/0/0", "/0/1", "/0/2", "/0/3", "/0/3/2", "/0/3/3",
          "/0/3/2/0", "/0/3/2/1", "/0/3/3/0", "/0/3/3/1", "/0/3/2/0/1", "/0/3/2/1/1", "/0/3/3/0/1", "/0/3/3/1/1",
          "/0/4"}


def rewrapped(paragraph: str) -> str:
    """The paragraph over three indented source lines, broken after <p …>, before </p> and at one
    space already in its text, as an agent's editor rewraps it (C7)."""
    start = paragraph.index(">") + 1
    end = paragraph.rindex("</p>")
    inner = re.sub(r"(?<=[A-Za-z]) (?=[A-Za-z])", "\n        ", paragraph[start:end], count=1)
    return "  " + paragraph[:start] + "\n      " + inner + "\n  " + paragraph[end:]


def test_nothing_changed_is_no_change():
    """Catches: a diff that reports blocks nobody touched, and a reader that reads a rewrapped
    line's newline and indent as text."""
    assert compare(IMPORTED, IMPORTED) == Diff([], BLOCKS, set(), [], [])
    content = document(p1=rewrapped(P1), p2=rewrapped(P2), p3=rewrapped(P3))
    assert content.count("\n") > IMPORTED.count("\n") + 8
    assert compare(content, IMPORTED) == Diff([], BLOCKS, set(), [], [])
    inside = document(p1=P1.replace('"footnote">1<', '"footnote">\n          1\n        <'),
                      table=TABLE.replace(">Kim<", ">\n          Kim\n        <"),
                      p4=P4.replace(">Old ", ">\n      Old ").replace("</p>", "\n    </p>"))
    assert compare(inside, IMPORTED) == Diff([], BLOCKS, set(), [], [])


def test_a_changed_run_changes_its_paragraph_only():
    """Catches: unchanged computed for the whole document instead of per block, and a change
    reported for the paragraph's container as well."""
    diff = compare(document(p2=P2.replace("few", "handful of")), IMPORTED)
    assert diff.changes == [Change("changed", "paragraph", "/0/1", None, "The second paragraph has a handful of words")]
    assert diff.unchanged == BLOCKS - {"/0/1"}
    assert diff.errors == [] and diff.locked_errors == [] and diff.locked_edited == set()


def test_new_and_deleted_paragraphs_and_rows():
    """Catches: a copy taken as a second claim on its address (Review Focus), an anchor taken
    from a deleted block, and a new row compared with a received one."""
    new = '<p style="text-align: center">A new line</p>\n'
    new_row = '<tr><td><p>A3</p></td><td><p>B3</p></td></tr>\n'
    table = TABLE.replace("</table>", new_row + "</table>")
    diff = compare(document(p1=P1 + new, p2="", p3=P3 + P3, table=table), IMPORTED)
    assert diff.errors == []
    assert diff.changes == [
        Change("added", "paragraph", "/0/0", "/0/0", "A new line"),
        Change("deleted", "paragraph", "/0/1", None, "The second paragraph has a few words"),
        Change("added", "paragraph", "/0/2", "/0/2", "Third <one>"),
        Change("added", "row", "/0/3/3", "/0/3/3", "A3 B3", "/0/3"),
    ]
    assert "/0/2" in diff.unchanged and "/0/0" in diff.unchanged
    assert diff.unchanged == BLOCKS - {"/0/1", "/0/3"}


def test_a_new_first_block_takes_its_format_from_the_block_after_it():
    """C9: catches a first block with nothing to clone from, and a header story whose own address is lost."""
    header = HEADER.replace('<p data-src', '<p>Above</p><p data-src')
    diff = compare(document(header=header), IMPORTED)
    assert diff.changes == [Change("added", "paragraph", "word/header1.xml#/0", None, "Above", "word/header1.xml#/")]
    assert "word/header1.xml#/" not in diff.unchanged
    first = compare(document(p1='<p style="text-align: center">Top</p>' + P1), IMPORTED)
    assert first.changes == [Change("added", "paragraph", "/0/0", None, "Top")]
    alone = compare(document(header='<header data-src="word/header1.xml#/"><p>Only</p></header>'), IMPORTED)
    assert alone.errors and "the header word/header1.xml#/" in alone.errors[0]


def test_field_and_checkbox_values_are_changes_of_their_own():
    """Catches: a field's value compared as paragraph text (the paragraph would be rewritten
    whole), and a checkbox's state not compared at all (a silent loss)."""
    table = TABLE.replace(">Kim<", ">Lee<").replace(" checked>", ">")
    diff = compare(document(table=table), IMPORTED)
    assert diff.changes == [Change("changed", "field", "/0/3/2/0/1/2", None, "Lee"),
                            Change("changed", "checkbox", "/0/3/2/1/1/1", None, "unchecked")]
    assert not [change for change in diff.changes if change.what == "paragraph"]
    assert diff.errors == []
    assert diff.unchanged == BLOCKS - {"/0/3", "/0/3/2", "/0/3/2/0", "/0/3/2/1", "/0/3/2/0/1", "/0/3/2/1/1"}


def test_a_locked_paragraph_is_kept_whole():
    """Catches: a locked paragraph never compared (its edit would be lost), deleted as an
    ordinary paragraph, or copied as one."""
    edited = compare(document(p4=P4.replace("kept", "changed")), IMPORTED)
    assert (edited.changes, edited.errors, edited.locked_edited) == ([], [], {"/0/4"})
    assert len(edited.locked_errors) == 1 and "locked tracked change /0/4" in edited.locked_errors[0]
    assert "/0/4" not in edited.unchanged
    assert "/0/4 \"Old text kept\" was removed" in errors(document(p4=""))
    assert "/0/4 \"Old text kept\" is repeated" in errors(document(p4=P4 + P4))


def test_a_copy_away_from_its_original_is_cloned_from_its_own_address():
    """Catches: a copy cloned from the block before it instead of the paragraph it copies."""
    diff = compare(document(p3=P3 + P2), IMPORTED)
    assert diff.errors == []
    assert diff.changes == [Change("added", "paragraph", "/0/1", "/0/2", "The second paragraph has a few words")]


def test_a_paragraph_turned_locked_is_an_error_and_not_a_deletion():
    """Catches: a block changing kind let through, and a stray deletion reported beside the error."""
    diff = compare(document(p3='<p data-src="/0/2" data-locked="mark">Third</p>\n'), IMPORTED)
    assert any("is no longer a paragraph" in message for message in diff.errors)
    assert [change for change in diff.changes if change.kind == "deleted"] == []


def test_an_edited_locked_item_is_marked_and_does_not_stop_the_build():
    """C8: catches an edited locked item missed (the export would drop the edit silently) or
    stopping the build, where the layout check must mark it."""
    diff = compare(document(p1=P1.replace('"footnote">1<', '"footnote">2<')), IMPORTED)
    assert diff.errors == [] and diff.changes == []
    assert diff.locked_edited == {"/0/0/4"}
    assert len(diff.locked_errors) == 1
    assert "/0/0/4" in diff.locked_errors[0] and "paragraph /0/0" in diff.locked_errors[0]
    assert "/0/0" not in diff.unchanged


def new_row(*cells: str) -> str:
    row = "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>\n"
    return document(table=TABLE.replace("</table>", row + "</table>"))



def errors(content: str) -> str:
    try:
        return "\n".join(compare(content, IMPORTED).errors)
    except ReceivedFileError as error:
        return str(error)


@pytest.mark.parametrize("content, message", [
    (document(p1=P2, p2=P1), "the body: paragraph /0/[01] \"[^\"]*\" moved; an imported document keeps its blocks in "
     "their received order: delete it and write it again where it belongs"),
    (document(p1=P1.replace('<span data-src="/0/0/2" data-locked="bookmark"></span>', "")),
     'paragraph /0/0 "First paragraph, plain tail1": its locked bookmark /0/0/2 was removed'),
    (document(p1=P1 + P1), "locked bookmark /0/0/2 .*is repeated"),
    (document(p1=P1.replace('<span data-src="/0/0/4" data-locked="footnote">1</span>', ""),
              p2=P2.replace("</p>", '<span data-src="/0/0/4" data-locked="footnote">1</span></p>')),
     'paragraph /0/0 "First paragraph, plain tail1": its locked footnote /0/0/4 "1" moved out of the paragraph'),
    (document(p1=P1.replace('<span data-src="/0/0/2" data-locked="bookmark"></span>', "").replace(
        "</p>", '<span data-src="/0/0/2" data-locked="bookmark"></span></p>')),
     "its locked footnote /0/0/4 \"1\" moved; an imported document keeps its locked items and fields in their "
     "received order"),
    (document(p1=P1.replace("text-align: center", "text-align: right")),
     'the body: paragraph /0/0 "First paragraph, plain tail1": its alignment, indent or spacing changed; '
     "an imported paragraph keeps the received paragraph's format"),
    (document(p1='<p>Left</p>' + P1), "takes its format from paragraph /0/0"),
    (document(table=TABLE.replace(ROW2, re.sub(r'<td data-src="/0/3/3/1">.*?</td>', "", ROW2))),
     'table /0/3: row /0/3/3 "A2 B2": its cells changed shape; an imported table keeps its columns and merges'),
    (document(table=TABLE.replace(ROW2, "") + TABLE), "table /0/3 .*cannot be added"),
    (document(p3=P3 + "<ul><li>x</li></ul>"),
     "a new ul cannot be added to an imported document; add paragraphs or rows"),
    (document(p2=P2.replace('<span data-run="/0/1/0-2">', '<span data-run="/0/1/0-2" style="font-family: Arial">')),
     'paragraph /0/1 "The second paragraph has a few words": .*font-family'),
    (document(p2=P2.replace("few", '<a href="https://example.com">few</a>')),
     'paragraph /0/1 "The second paragraph has a few words": <a> is not part of an imported document'),
    (document(table=TABLE.replace(">Kim<", "><b>Kim</b><")), "paragraph /0/3/2/0/1 .*<b> inside a field"),
    (document(table=TABLE.replace('data-name="name"', 'data-name="surname"')), "field /0/3/2/0/1/2 .*name"),
    (document(p2=P2 + "Loose text"), "text outside a paragraph"),
    (document(p2=P2.replace('<p data-src="/0/1">', '<p data-src="/0/1" class="lead">')), "paragraph /0/1 .*class"),
    (document(p2=P2.replace("few", '<b title="t">few</b>')), "paragraph /0/1 .*title"),
    (document(p2=P2.replace("</span>", '</span><span data-locked="mark">x</span>')), "paragraph /0/1 .*data-src"),
    (document(p1=P1 + P2.replace("/0/1", "/0/3/3/0/1")),
     "is a copy of a block received in another place; remove its data-src"),
    (document(header=""), "the header word/header1.xml#/ was removed"),
    (document(header=HEADER.replace('<header data-src="word/header1.xml#/"', '<header data-src="word/header2.xml#/"')),
     "the header word/header2.xml#/ is not the received header word/header1.xml#/"),
    (document(p1=P1.replace("<span data-label>1.</span>", "<span data-label>2.</span>")),
     'paragraph /0/0 "First paragraph, plain tail1": its list label "2." is not the received "1."'),
    (document(p2=P2.replace("words</span>", "</span><span data-label>words</span>")),
     "paragraph /0/1 .*a list label .* stands only first in its paragraph"),
    (document(p2=P2.replace('<span data-run="/0/1/0-2">The', '<span data-run="/0/1/0-2"><span data-label>x</span>The')),
     "stands only first in its paragraph"),
    (document(p1=P1.replace("<span data-label>1.</span>", "<span data-label>1.<b>x</b></span>")),
     "a list label holds text only"),
    (new_row(P4, "<p>B3</p>"), "the new row .*locked tracked change /0/4 .*cannot stand in a new row"),
    (new_row(TABLE, "<p>B3</p>"), "the new row .*table /0/3 .*cannot stand in a new row"),
    (new_row('<p data-src="/9/9">A3</p>', "<p>B3</p>"), 'paragraph /9/9 "A3" cannot stand in a new row'),
    (new_row('<p data-src="/0/1">A3</p>', "<p>B3</p>"), 'paragraph /0/1 "A3" cannot stand in a new row'),
    (new_row('<p style="text-align: right">A3</p>', "<p>B3</p>"),
     'the new row "A3 B3": the new paragraph "A3" takes its format from paragraph /0/3/3/0/1'),
    (new_row("<p>A3</p>", "<p>B3</p>").replace("<td><p>A3</p></td><td><p>B3</p></td>",
                                               '<td colspan="2"><p>A3</p></td>'),
     "the new row \"A3\" \\(cloned from row /0/3/3\\): its cells changed shape"),
    (document(table=TABLE.replace('<td data-src="/0/3/3/0">', '<td data-src="/0/3/3/9">')),
     'table /0/3: cell /0/3/3/9 "A2" moved'),
    (IMPORTED.replace("210 297", "216 279"), 'the page setting changed .*restore data-page="210 297'),
    (IMPORTED + "<body><p>x</p></body>", "a second <body>"),
    (IMPORTED.replace("</body></html>", "</body><p>x</p></html>"), "<p> stands outside the body"),
    (IMPORTED.replace("</head>", "<p>x</p></head>"), "<p> stands in the head"),
    (IMPORTED.replace("</body></html>", "</body>loose</html>"), "text outside the body"),
    (document(p3=P3.replace("Third", "Th&#13;ird")), "paragraph /0/2 .*control character \\(U\\+000D\\)"),
    (document(p3=P3.replace("Third", "Th&#10;ird")), "control character \\(U\\+000A\\)"),
    (document(p3=P3.replace("Third", "Th\x01ird")), "control character \\(U\\+0001\\)"),
    # A reference to a control character the page draws but html.unescape drops (Task 10).
    (document(p3=P3.replace("Third", "Th&#1;ird")), "control character \\(U\\+0001\\)"),
    (document(p3=P3.replace("Third", "Th&#x1;ird")), "control character \\(U\\+0001\\)"),
    (document(p3=P3.replace("Third", "Th&#1 ird")), "control character \\(U\\+0001\\)"),
    (document(p3=P3.replace("Third", "Th&#11;ird")), "control character \\(U\\+000B\\)"),
    (document(p3=P3.replace('data-run="/0/2/1"', 'data-run="/0/1/9"')), "run /0/1/9 is not a run of this paragraph"),
    (document(p3=P3 + '<p><span data-run="/0/2/1">New</span></p>'), "run /0/2/1 stands in a new paragraph"),
    (document(p2=P2.replace("</p>", "")), "closing tag|unclosed"),
    (document(table=TABLE.replace('data-field="text" data-name="name" data-placeholder="Your name">Kim',
                                  'data-locked="field">Kim')),
     'paragraph /0/3/2/0/1 "Name: Kim": its field /0/3/2/0/1/2 "Kim" became a locked item'),
    (document(p1=P1.replace('data-locked="bookmark"></span>', 'data-field="text"></span>')),
     'paragraph /0/0 "First paragraph, plain tail1": its locked bookmark /0/0/2 became a field'),
    (document(table=TABLE.replace('<input type="checkbox" data-src="/0/3/2/1/1/1" data-field="checkbox" '
                                  'data-name="agree" checked>',
                                  '<span data-src="/0/3/2/1/1/1" data-locked="mark"></span>')),
     "its checkbox /0/3/2/1/1/1 became a locked item"),
])
def test_what_cannot_be_written_back_is_an_error(content, message):
    """Catches: any edit the export cannot write being let through (a silent loss), and a
    reader that drops what it does not know instead of refusing it."""
    assert re.search(message, errors(content)), errors(content)


def test_text_is_escaped_and_read_back():
    """Catches: received text written unescaped, a tab or a line break read back as text, and
    entity references read literally."""
    written = text_html('a<b & "c"\td\ne')
    assert written == 'a&lt;b &amp; "c"<span data-tab></span>d<br>e'
    content = HEAD + PAGE + paragraph_html("/0/0", {}, run_html("/0/0/0", Marks(), written)) + TAIL
    para = read_content(content).body.blocks[0]
    assert [piece.item for piece in para.items] == [Text('a<b & "c"'), Tab(), Text("d"), Break(), Text("e")]
    assert {piece.run for piece in para.items} == {"/0/0/0"}
    assert para.text == 'a<b & "c"\td\ne'
    referenced = read_content(HEAD + PAGE + '<p data-src="/0/0">a&#9;  b&#x20;\n c</p>' + TAIL).body.blocks[0]
    assert referenced.items == [Piece(Text("a\t  b  c"), Marks(), None)]
    locked = read_content(HEAD + PAGE + '<p data-src="/0/0"><span data-src="/0/0/1" data-locked="mark">a&#9;b\n c'
                          '</span></p>' + TAIL).body.blocks[0].items[0]
    assert locked.html == '<span data-locked="mark" data-src="/0/0/1">a\tb c</span>'


def test_the_writers_escape_every_received_string():
    """Catches: an attribute written without quote escaping, so a received name breaks out of it."""
    marks = Marks(bold=True, italic=True, underline=True, color="FF0000", size=14.5, script="super")
    assert marks.css() == ("font-weight: 700; font-style: italic; text-decoration: underline; color: #FF0000; "
                           "font-size: 14.5pt; vertical-align: super")
    assert Marks().css() == ""
    assert run_html('/0/0/1-12', marks, "x").startswith('<span data-run="/0/0/1-12" style="font-weight: 700;')
    assert paragraph_html("/0/1", {"margin-top": "6pt", "text-align": "center"}, "") == (
        '<p data-src="/0/1" style="text-align: center; margin-top: 6pt"></p>')
    assert locked_html("/0/1/2", "comment", '<x> & "y"') == (
        '<span data-src="/0/1/2" data-locked="comment">&lt;x&gt; &amp; "y"</span>')
    assert picture_html("/0/1/3", "art/media/ab.png", 120, 80.25) == (
        '<img data-src="/0/1/3" data-locked="picture" src="art/media/ab.png" style="width: 120pt; height: 80.25pt">')
    assert field_html("/0/2", 'a"b', name='n"m', placeholder="<p>", choices=['가"', "나"]) == (
        '<span data-src="/0/2" data-field="text" data-name="n&quot;m" data-placeholder="&lt;p&gt;" '
        'data-choices="[&quot;가\\&quot;&quot;, &quot;나&quot;]">a"b</span>')
    assert checkbox_html("/0/3", True, 'x"') == (
        '<input type="checkbox" data-src="/0/3" data-field="checkbox" data-name="x&quot;" checked>')
    assert checkbox_html("/0/3", False) == '<input type="checkbox" data-src="/0/3" data-field="checkbox">'
    assert label_html("<1>") == "<span data-label>&lt;1&gt;</span>"
    inner = (field_html("/0/2", 'a"b', name='n"m', placeholder="<p>", choices=['가"', "나"])
             + checkbox_html("/0/3", True, 'x"'))
    items = read_content(HEAD + PAGE + paragraph_html("/0/0", {}, inner) + TAIL).body.blocks[0].items
    assert items == [Field("/0/2", "text", 'a"b', ['가"', "나"], 'n"m', "<p>"),
                     Field("/0/3", "checkbox", True, None, 'x"', "")]


def test_marks_read_from_css_and_restyling_tags():
    """Catches: a style property the export cannot write let through, and <b>, <i>, <u>, <sup>
    or a style-only span inside a run not read as a change of look."""
    base = Marks(size=11)
    assert Marks.from_css("COLOR: #ff0000 ; font-weight:700;", base) == Marks(bold=True, color="FF0000", size=11)
    assert Marks.from_css("font-weight: 400; vertical-align: sub", Marks(bold=True)) == Marks(script="sub")
    for style in ("font-family: Arial", "color: red", "font-size: 12px", "background: red"):
        with pytest.raises(ReceivedFileError):
            Marks.from_css(style, base)
    inner = ('<span data-run="/0/0/1" style="font-size: 11pt">a<b>b</b><i>c</i><u>d</u><sup>e</sup>'
             '<span style="color: #00FF00">f</span><strong><em>g</em></strong></span>')
    items = read_content(HEAD + PAGE + paragraph_html("/0/0", {}, inner) + TAIL).body.blocks[0].items
    looks = [(piece.item.text, piece.marks) for piece in items]
    assert looks == [("a", base), ("b", replace(base, bold=True)), ("c", replace(base, italic=True)),
                     ("d", replace(base, underline=True)), ("e", replace(base, script="super")),
                     ("f", replace(base, color="00FF00")), ("g", replace(base, bold=True, italic=True))]


def test_strike_and_highlight_are_drawn_marks():
    """Task 14b. Catches: a struck or highlighted run written without its line or ground, so the
    page shows plain text the file strikes; underline and strike written as two text-decoration
    declarations (the browser keeps the last); background-color put before an existing property,
    moving every received run's style; a nested span's text-decoration: none or underline taking
    off a line the browser still draws from the run around it; a background-color the export
    cannot write let through; a change of strike or highlight not seen by the diff."""
    assert Marks(strike=True).css() == "text-decoration: line-through"
    assert Marks(bold=True, underline=True, strike=True, highlight="FFFF00", script="sub").css() == (
        "font-weight: 700; text-decoration: underline line-through; vertical-align: sub; background-color: #FFFF00")
    base = Marks(size=11)
    assert Marks.from_css("text-decoration: line-through underline; background-color: #ffff00", base) == replace(
        base, underline=True, strike=True, highlight="FFFF00")
    assert Marks.from_css("text-decoration: none", Marks(strike=True, underline=True)) == Marks(strike=True,
                                                                                               underline=True)
    assert Marks.from_css("text-decoration: underline", Marks(strike=True)) == Marks(strike=True, underline=True)
    assert Marks.from_css("background-color: #00FF00", Marks(highlight="FFFF00")) == Marks(highlight="00FF00")
    for style in ("background-color: transparent", "background-color: yellow", "text-decoration: overline",
                  "text-decoration: underline underline"):
        with pytest.raises(ReceivedFileError):
            Marks.from_css(style, base)
    inner = ('<span data-run="/0/0/1" style="text-decoration: line-through; background-color: #FFFF00">a'
             '<span style="text-decoration: none">b</span><u>c</u></span>')
    looks = [(piece.item.text, piece.marks) for piece in
             read_content(HEAD + PAGE + paragraph_html("/0/0", {}, inner) + TAIL).body.blocks[0].items]
    struck = Marks(strike=True, highlight="FFFF00")
    assert looks == [("ab", struck), ("c", replace(struck, underline=True))]
    struck_p3 = P3.replace('<span data-run="/0/2/1">', '<span data-run="/0/2/1" style="text-decoration: line-through">')
    lit_p3 = P3.replace('<span data-run="/0/2/1">', '<span data-run="/0/2/1" style="background-color: #00FFFF">')
    for edited in (struck_p3, lit_p3):
        assert compare(document(p3=edited), IMPORTED).changes == [
            Change("changed", "paragraph", "/0/2", None, "Third <one>")]
        assert compare(document(p3=edited), document(p3=edited)).changes == []


def test_comments_are_never_compared_and_labels_are_kept():
    """Catches: a comment taken for text, and a received list label removed without a word (the
    export keeps the received numbering, so the page would lose a label the file still has)."""
    commented = document(p1=P1.replace("First", "First<!-- note -->"))
    assert compare(commented, IMPORTED) == Diff([], BLOCKS, set(), [], [])
    removed = compare(document(p1=P1.replace("<span data-label>1.</span>", "")), IMPORTED)
    assert removed.errors == ['the body: paragraph /0/0 "First paragraph, plain tail1": its list label "1." was removed; '
                              "the export keeps the received numbering: restore <span data-label>1.</span>"]


def test_a_new_paragraph_takes_a_label_only_from_a_labelled_source():
    """Catches: a label on a new paragraph the export will not number."""
    labelled = compare(document(p1=P1 + '<p style="text-align: center"><span data-label>2.</span>New</p>'), IMPORTED)
    assert labelled.errors == [] and labelled.changes == [Change("added", "paragraph", "/0/0", "/0/0", "New")]
    bare = errors(document(p2=P2 + "<p><span data-label>2.</span>New</p>"))
    assert 'the new paragraph "New": its list label "2." has no numbering to come from: paragraph /0/1' in bare


def test_received_control_characters_are_written_so_they_read_back():
    """Catches: a writer that passes a control character the reader refuses, so the import of a
    file holding one could not be read back; C1 characters are legal XML and stay."""
    for text in ("a\x85b", "\x7f", "a\rb", "a\x0bb", "\x01"):
        inner = (run_html("/0/0/1", Marks(), text_html(text)) + locked_html("/0/0/2", "mark", text)
                 + field_html("/0/0/3", text))
        items = read_content(HEAD + PAGE + paragraph_html("/0/0", {}, inner) + TAIL).body.blocks[0].items
        shown_text = "".join(" " if 0 < ord(c) < 32 else c for c in text)
        assert items[0].item == Text(shown_text) and items[2].value == shown_text, repr(text)
        assert items[1].html == f'<span data-locked="mark" data-src="/0/0/2">{shown_text}</span>'


def test_the_vocabulary_reads_into_the_model():
    content = read_content(IMPORTED)
    assert (content.title, content.page) == ("Letter", "210 297 25.4 25.4 25.4 25.4 12.7 12.7")
    assert content.header.src == "word/header1.xml#/" and content.footer is None
    assert content.body.src is None
    first, _, _, table, locked = content.body.blocks
    assert isinstance(first, Para) and first.style == "text-align: center"
    assert [type(item) for item in first.items] == [Piece, Locked, Piece, Locked]
    assert first.items[3] == Locked("/0/0/4", "footnote", '<span data-locked="footnote" data-src="/0/0/4">1</span>')
    assert isinstance(table, TableBlock) and [cell.span for cell in table.rows[0].cells] == [(1, 1), (1, 1)]
    assert locked == Locked("/0/4", "tracked change",
                            '<p data-locked="tracked change" data-src="/0/4">Old <s>text</s> kept</p>')
    assert first.label == "1."


def test_diff_and_markup_load_without_lxml():
    """C21: a base install, which has no lxml, builds an imported document's page."""
    code = ('import sys; sys.modules["lxml"] = None; sys.modules["hwpx"] = None; '
            'from html_mcp_web.received.diff import compare; '
            'print(compare("<body><p data-src=\\"/0\\">a</p></body>", '
            '"<body><p data-src=\\"/0\\">b</p></body>").changes[0].kind)')
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "changed"


# Generated documents: both directions of the diff over many shapes.

TOKENS = ["a", "word", "가나", " ", "  ", "<", "&", '"', "\u00a0", "\t", "\n", "<br>", "&amp;", "x y", " lead", "end "]
LOOKS = [Marks(), Marks(bold=True), Marks(italic=True, color="1F4E79"), Marks(underline=True, size=14.5),
         Marks(script="super", size=11), Marks(strike=True, underline=True, highlight="D9E2F3"), Marks(strike=True)]
STYLES = [{}, {"text-align": "center"}, {"margin-left": "18pt", "text-indent": "-18pt"}, {"margin-top": "6pt"}]


@dataclass
class GRun:
    src: str
    marks: Marks
    text: str
    wrap: str = ""  # a restyling tag around part of the text, written by an agent


@dataclass
class GLocked:
    src: str
    kind: str
    shown: str


@dataclass
class GField:
    src: str
    value: str
    name: str


@dataclass
class GBox:
    src: str
    checked: bool


@dataclass
class GPara:
    src: str | None
    style: dict
    items: list
    label: str = ""


@dataclass
class GCell:
    src: str | None
    blocks: list


@dataclass
class GRow:
    src: str | None
    cells: list


@dataclass
class GTable:
    src: str
    rows: list


@dataclass
class GDoc:
    header: GCell
    body: list = field(default_factory=list)


def g_text(rng: random.Random) -> str:
    return "".join(rng.choice(TOKENS) for _ in range(rng.randint(1, 5)))


def g_para(rng: random.Random, src: str, anchored: bool = True) -> GPara:
    items = []
    for index in range(rng.randint(1, 4)):
        roll = rng.random()
        if anchored and roll < 0.12:
            items.append(GLocked(f"{src}/{index}", rng.choice(["bookmark", "footnote", "picture", "comment"]),
                                 rng.choice(["", "1", "note <b>"])))
        elif anchored and roll < 0.2:
            items.append(GField(f"{src}/{index}", rng.choice(["", "Kim", "가 & 나"]), rng.choice(["", "name"])))
        elif anchored and roll < 0.25:
            items.append(GBox(f"{src}/{index}", rng.random() < 0.5))
        else:
            last = f"-{index + rng.randint(1, 3)}" if rng.random() < 0.2 else ""
            items.append(GRun(f"{src}/{index}{last}", rng.choice(LOOKS), g_text(rng)))
    return GPara(src, dict(rng.choice(STYLES)), items, rng.choice(["", "", "1.", "가)"]))


def g_doc(rng: random.Random) -> GDoc:
    header = GCell("word/header1.xml#/", [g_para(rng, f"word/header1.xml#/{i}") for i in range(rng.randint(1, 2))])
    doc = GDoc(header)
    for index in range(rng.randint(1, 6)):
        src = f"/0/{index}"
        if index and rng.random() < 0.3:
            columns = rng.randint(1, 3)
            rows = [GRow(f"{src}/{r}", [GCell(f"{src}/{r}/{c}", [g_para(rng, f"{src}/{r}/{c}/{p}")
                                                                 for p in range(rng.randint(1, 2))])
                                        for c in range(columns)]) for r in range(rng.randint(1, 3))]
            doc.body.append(GTable(src, rows))
        else:
            doc.body.append(g_para(rng, src))
    return doc


def r_item(item, rng: random.Random | None) -> str:
    if isinstance(item, GLocked):
        if item.kind == "picture":
            return picture_html(item.src, "a/media/p.png", 120, 80.5)
        return locked_html(item.src, item.kind, item.shown)
    if isinstance(item, GField):
        return field_html(item.src, item.value, item.name)
    if isinstance(item, GBox):
        return checkbox_html(item.src, item.checked)
    text = text_html(item.text)
    if item.wrap:
        text = f"<{item.wrap}>{text}</{item.wrap}>"
    if rng is not None:
        if item.marks.bold and rng.random() < 0.3:
            text = f"<b>{text}</b>"  # bold already: no change
        if rng.random() < 0.3:
            text = re.sub(r"(?<=[^ \t\n\r\u00a0<>]) (?=[^ \t\n\r\u00a0<>])", "\n          ", text)
        if rng.random() < 0.2:
            text = text.replace("&amp;", "&#38;").replace("&lt;", "&#x3C;").replace("\u00a0", "&nbsp;")
            text = text.replace("가", "&#xAC00;")
    if item.src is None:
        css = item.marks.css()
        return f'<span style="{css}">{text}</span>' if css else text
    html = run_html(item.src, item.marks, text)
    if rng is not None and rng.random() < 0.2:
        html = html.replace("font-weight: 700", "FONT-WEIGHT:700").replace("#1F4E79", "#1f4e79")
    return html


def reversed_attributes(match: re.Match) -> str:
    return f"<{match[1]} " + " ".join(reversed(re.findall(r'[\w-]+(?:="[^"]*")?', match[2]))) + ">"


def r_para(para: GPara, rng: random.Random | None) -> str:
    inner = label_html(para.label) if para.label else ""
    parts = [r_item(item, rng) for item in para.items]
    if rng is not None and len(parts) > 1 and rng.random() < 0.2:
        parts.insert(rng.randint(1, len(parts) - 1), "<!-- an agent's note -->")
    html = paragraph_html(para.src, para.style, inner + "".join(parts)) if para.src is not None else (
        paragraph_html("", para.style, inner + "".join(parts)).replace(' data-src=""', ""))
    if rng is not None:
        if rng.random() < 0.3:
            html = re.sub(r"<(\w+) ([^<>]*?)>", reversed_attributes, html)
        if rng.random() < 0.3:
            start = html.index(">") + 1
            html = html[:start] + "\n      " + html[start:-4] + "\n    </p>"
        if rng.random() < 0.2:
            html = html.replace("text-align: center", "TEXT-ALIGN:center")
    return html


def r_block(block, rng) -> str:
    if isinstance(block, GPara):
        return r_para(block, rng)
    rows = "".join(r_row(row, rng) for row in block.rows)
    gap = "\n  " if rng is not None and rng.random() < 0.5 else ""
    return f'<table data-src="{block.src}">{gap}{rows}</table>'


def r_row(row: GRow, rng) -> str:
    gap = "\n  " if rng is not None and rng.random() < 0.5 else ""
    cells = "".join((f'<td data-src="{cell.src}">' if cell.src else "<td>") + gap
                    + gap.join(r_block(b, rng) for b in cell.blocks) + gap + "</td>" for cell in row.cells)
    return (f'<tr data-src="{row.src}">' if row.src else "<tr>") + cells + "</tr>"


def render(doc: GDoc, rng: random.Random | None = None) -> str:
    """The document as the import writes it (*rng* None), or as an agent may write it back with
    nothing changed: rewrapped, attributes reordered, references for letters, labels dropped."""
    sep = "\n" if rng is None else rng.choice(["\n", "\n\n    ", "\n<!-- c -->\n"])
    header = f'<header data-src="{doc.header.src}">' + "".join(r_para(p, rng) for p in doc.header.blocks) + "</header>"
    return HEAD + PAGE + header + sep + sep.join(r_block(b, rng) for b in doc.body) + sep + TAIL


def blocks_of(doc: GDoc) -> set[str]:
    found = {doc.header.src} | {p.src for p in doc.header.blocks}

    def walk(blocks):
        for block in blocks:
            found.add(block.src)
            if isinstance(block, GTable):
                for row in block.rows:
                    found.add(row.src)
                    for cell in row.cells:
                        found.add(cell.src)
                        walk(cell.blocks)
    walk(doc.body)
    return found


def containers(doc: GDoc):
    """Every list of blocks with its container's address and the addresses of the blocks around it."""
    found = [(doc.header.blocks, doc.header.src, {doc.header.src})]

    def walk(blocks, key, outer):
        found.append((blocks, key, outer))
        for block in blocks:
            if isinstance(block, GTable):
                for row in block.rows:
                    for cell in row.cells:
                        walk(cell.blocks, cell.src, outer | {block.src, row.src, cell.src})
    walk(doc.body, None, set())
    return found


def tables(doc: GDoc):
    found = []

    def walk(blocks, outer):
        for block in blocks:
            if isinstance(block, GTable):
                found.append((block, outer | {block.src}))
                for row in block.rows:
                    for cell in row.cells:
                        walk(cell.blocks, outer | {block.src, row.src, cell.src})
    walk(doc.body, set())
    return found


def anchored(block) -> bool:
    if isinstance(block, GPara):
        return any(not isinstance(item, GRun) for item in block.items)
    return any(anchored(b) for row in block.rows for cell in row.cells for b in cell.blocks)


def para_text(para: GPara) -> str:
    return "".join(item.text if isinstance(item, GRun) else item.value if isinstance(item, GField)
                   else "" if isinstance(item, GBox) or item.kind == "picture" else item.shown
                   for item in para.items)


@pytest.mark.parametrize("seed", range(300))
def test_an_untouched_document_is_no_change_however_it_is_rewritten(seed):
    """No needless rewrite. Catches: whitespace without a newline dropped or a rewrap's newline
    kept as text, attribute order or quoting compared, entity references compared undecoded,
    run style property order or case compared, labels or comments compared."""
    rng = random.Random(seed)
    doc = g_doc(rng)
    imported = render(doc)
    diff = compare(render(doc, rng), imported)
    assert (diff.changes, diff.errors, diff.locked_edited, diff.locked_errors) == ([], [], set(), [])
    assert diff.unchanged == blocks_of(doc)


def mutate(doc: GDoc, rng: random.Random):
    """One edit an owner or agent makes, and what the diff must say about it: (name, expected
    changes, expected unchanged addresses or None, an error pattern or None, locked_edited)."""
    every = blocks_of(doc)
    places = [(blocks, key, outer) for blocks, key, outer in containers(doc)]
    paras = [(blocks, key, outer, i) for blocks, key, outer in places for i, b in enumerate(blocks)
             if isinstance(b, GPara)]
    blocks, key, outer, index = rng.choice(paras)
    para = blocks[index]
    chain = outer | {para.src}
    runs = [item for item in para.items if isinstance(item, GRun) and item.text.strip(" \t\n")]
    kind = rng.choice(["text", "look", "wrap", "add", "copy", "delete", "move", "row", "row copy", "row delete",
                       "locked", "field", "box", "style", "locked delete"])
    if kind == "text" and runs:
        run = rng.choice(runs)
        at = rng.randint(0, len(run.text))
        run.text = run.text[:at] + rng.choice(["Z", "\t", "\n", "&", "  "]) + run.text[at:]
        return kind, [Change("changed", "paragraph", para.src, None, para_text(para), key)], every - chain, None, set()
    if kind == "look" and runs:
        run = rng.choice(runs)
        others = [look for look in LOOKS + [replace(run.marks, color="00B050")] if look != run.marks]
        run.marks = rng.choice(others)
        return kind, [Change("changed", "paragraph", para.src, None, para_text(para), key)], every - chain, None, set()
    if kind == "wrap" and runs:
        run = rng.choice(runs)
        tags = {"b": "bold", "i": "italic", "u": "underline"}
        tag = rng.choice([t for t, mark in tags.items() if not getattr(run.marks, mark)] or ["sub"])
        if tag == "sub" and run.marks.script == "sub":
            return None
        run.wrap = tag
        return kind, [Change("changed", "paragraph", para.src, None, para_text(para), key)], every - chain, None, set()
    if kind == "add":
        at = rng.randint(0, len(blocks))
        anchor = blocks[at - 1].src if at else None
        before = [b for b in blocks[:at] if isinstance(b, GPara)]
        after = [b for b in blocks[at:] if isinstance(b, GPara)]
        source = (before[-1] if before else after[0])
        blocks.insert(at, GPara(None, dict(source.style), [GRun(None, Marks(), "New text")]))
        return kind, [Change("added", "paragraph", source.src, anchor, "New text", key)], every - outer, None, set()
    if kind == "copy" and not anchored(para):
        blocks.insert(index + 1, GPara(para.src, dict(para.style), list(para.items), para.label))
        change = Change("added", "paragraph", para.src, para.src, para_text(para), key)
        return kind, [change], every - outer, None, set()
    if kind == "delete" and not anchored(para):
        del blocks[index]
        return kind, [Change("deleted", "paragraph", para.src, None, para_text(para), key)], every - chain, None, set()
    if kind == "move" and len(blocks) > 1:
        at = rng.randrange(len(blocks) - 1)
        blocks[at], blocks[at + 1] = blocks[at + 1], blocks[at]
        return kind, None, None, " moved; ", set()
    found = tables(doc)
    if kind.startswith("row") and found:
        table, chain = rng.choice(found)
        at = rng.randrange(len(table.rows))
        row = table.rows[at]
        if kind == "row":
            place = rng.choice([at, at + 1])
            model = table.rows[place - 1] if place else row
            new = GRow(None, [GCell(None, [GPara(None, dict(cell.blocks[0].style), [GRun(None, Marks(), "N")])])
                              for cell in model.cells])
            table.rows.insert(place, new)
            anchor = table.rows[place - 1].src if place else None
            source = anchor or table.rows[place + 1].src
            text = " ".join("N" for _ in row.cells)
            return kind, [Change("added", "row", source, anchor, text, table.src)], every - chain, None, set()
        if kind == "row copy" and not anchored(GTable("", [row])):
            table.rows.insert(at + 1, row)
            return kind, [Change("added", "row", row.src, row.src, None, table.src)], every - chain, None, set()
        if kind == "row delete" and not anchored(GTable("", [row])):
            del table.rows[at]
            gone = blocks_of(GDoc(GCell("", []), [GTable(row.src, [row])]))
            return kind, [Change("deleted", "row", row.src, None, None, table.src)], every - chain - gone, None, set()
        return None
    items = [item for item in para.items if not isinstance(item, GRun)]
    if kind == "locked":
        locked = [item for item in items if isinstance(item, GLocked) and item.kind != "picture"]
        if not locked:
            return None
        item = rng.choice(locked)
        item.shown += "!"
        return kind, [], every - chain, None, {item.src}
    if kind == "field":
        fields = [item for item in items if isinstance(item, GField)]
        if not fields:
            return None
        item = rng.choice(fields)
        item.value += " filled"
        return kind, [Change("changed", "field", item.src, None, item.value)], every - chain, None, set()
    if kind == "box":
        boxes = [item for item in items if isinstance(item, GBox)]
        if not boxes:
            return None
        item = rng.choice(boxes)
        item.checked = not item.checked
        state = "checked" if item.checked else "unchecked"
        return kind, [Change("changed", "checkbox", item.src, None, state)], every - chain, None, set()
    if kind == "style":
        para.style = {"text-align": "right"} if para.style != {"text-align": "right"} else {}
        return kind, None, None, "its alignment, indent or spacing changed", set()
    if kind == "locked delete" and items:
        para.items.remove(rng.choice(items))
        return kind, None, None, "was removed", set()
    return None


@pytest.mark.parametrize("seed", range(600))
def test_every_single_edit_is_reported_as_itself(seed):
    """No silent loss. Each generated edit must be reported, as exactly that block and class,
    and leave every other block unchanged. Catches: marks left out of the comparison (look,
    wrap), a real space or tab normalised away (text), a copy taken as the original or an
    anchor taken from a deleted block (add, copy), a missing block not reported (delete), an
    order check that misses a swap (move), rows not compared (row, row copy, row delete), a
    locked item's markup not compared (locked), a field or checkbox not compared (field, box),
    a paragraph's own format not compared (style), and a removed locked item let through."""
    rng = random.Random(10_000 + seed)
    doc = g_doc(rng)
    imported = render(doc)
    outcome = None
    while outcome is None:
        outcome = mutate(doc, rng)
    name, changes, unchanged, error, locked = outcome
    diff = compare(render(doc, rng), imported)
    if error is not None:
        assert any(error in message for message in diff.errors), (name, diff.errors)
        return
    assert diff.errors == [], (name, diff.errors)
    got = [replace(change, text=None) if expected.text is None else change
           for change, expected in zip(diff.changes, changes)]
    assert got == changes and len(diff.changes) == len(changes), (name, diff.changes)
    assert diff.locked_edited == locked and len(diff.locked_errors) == len(locked), name
    assert diff.unchanged == unchanged, (name, diff.unchanged ^ unchanged)


def test_a_reference_reads_as_the_page_draws_it():
    """A numeric reference html.unescape drops (DEL, a noncharacter) reads as the character the
    page draws, so the page and the export cannot disagree by an invisible character; one it
    maps (cp1252 for 0x80 to 0x9F, U+FFFD for 0) reads as mapped, as the page draws it too.
    Mutation caught: html.unescape kept for every reference."""
    for written, read in (("&#127;", "\x7f"), ("&#x7F;", "\x7f"), ("&#128;", "\u20ac"), ("&#0;", "\ufffd")):
        content = document(p3=P3.replace("Third", f"Th{written}ird"))
        diff = compare(content, IMPORTED)
        assert diff.errors == [], (written, diff.errors)
        assert [change.text for change in diff.changes] == [f"Th{read}ird <one>"], written


LOOK = '<body data-lang="en" data-page="210 297 25.4 25.4 25.4 25.4 12.7 12.7" data-look="sans 11 1.24 0 8 left">\n'
SMALL = '<p data-src="/0/1"><span data-run="/0/1/0-2" style="font-size: 10pt">The second paragraph has a few words</span></p>\n'


def test_a_run_with_no_size_has_the_documents_size():
    """Under data-look a run with no font-size is the document's size, not 10pt: removing a
    received 10pt run's size in an 11pt document is a change, and writing 11pt on a run with
    none is not. Mutation caught: the reader starting every run at 10pt whatever the look."""
    imported = document(p2=SMALL).replace(PAGE, LOOK)
    removed = compare(document().replace(PAGE, LOOK), imported)
    assert [(change.kind, change.src) for change in removed.changes] == [("changed", "/0/1")], removed
    same = document(p2=SMALL, p3=P3.replace('<span data-run="/0/2/1">', '<span data-run="/0/2/1" style="font-size: 11pt">'))
    assert compare(same.replace(PAGE, LOOK), imported).changes == []


@pytest.mark.parametrize(("look", "message"), [
    ('data-look="sans 12 1.24 0 8 left"', 'the page setting changed \\(body data-look="sans 12 1.24 0 8 left"\\)'),
    ("", 'the page setting changed \\(body data-look=""\\)'),
    ('data-look="sans 11 1.24 0 8 left;}"', "body data-look is the received defaults"),
    ('data-look="cursive 11 1.24 0 8 left"', "body data-look is the received defaults"),
])
def test_the_look_is_a_page_setting(look: str, message: str):
    """data-look is read like data-page: its grammar is checked, and a change to it is a page
    setting the export cannot write. Mutation caught: data-look not compared, or read unchecked."""
    imported = document().replace(PAGE, LOOK)
    content = document().replace(PAGE, LOOK.replace('data-look="sans 11 1.24 0 8 left"', look))
    assert re.search(message, errors_of(content, imported)), errors_of(content, imported)


def errors_of(content: str, imported: str) -> str:
    try:
        return "\n".join(compare(content, imported).errors)
    except ReceivedFileError as error:
        return str(error)


def test_a_paragraphs_label_is_built_only_for_a_message(monkeypatch):
    """Final review Minor 6. Catches: each paragraph's label (its plain text read again) built
    whether or not a message needs it, twice per paragraph, about a quarter of a large export's
    time; a refusal still names the paragraph."""
    from html_mcp_web.received import markup

    calls = []
    plain = markup._plain
    monkeypatch.setattr(markup, "_plain", lambda element: calls.append(1) or plain(element))
    paragraphs = "".join(f'<p data-src="/0/{n}"><span data-run="/0/{n}/0">Text {n}</span></p>' for n in range(50))
    page = f'<!doctype html><html><head><title>t</title></head><body data-lang="en">{paragraphs}</body></html>'
    assert len(read_content(page).body.blocks) == 50 and calls == []
    with pytest.raises(ReceivedFileError, match=r'paragraph /0/1 "Text 1": <span> carries class'):
        read_content(page.replace('<span data-run="/0/1/0">', '<span data-run="/0/1/0" class="x">'))


def test_a_new_paragraph_after_a_heading_takes_the_next_body_paragraphs_format():
    """Final review Minor 4. Catches: a new paragraph right after a heading cloned from the
    heading, so the file gains a heading (in Word's navigation pane and table of contents)
    drawn plain; with no paragraph but headings after it in its container it is refused."""
    after = compare(document(p1=P1 + "<p>New</p>"), IMPORTED, headings={"/0/0"})
    assert after.errors == [] and after.changes == [Change("added", "paragraph", "/0/1", "/0/0", "New")]
    skipped = compare(document(p1=P1 + '<p style="margin-top: 6pt">New</p>'), IMPORTED, headings={"/0/0", "/0/1"})
    assert skipped.errors == [] and skipped.changes == [Change("added", "paragraph", "/0/2", "/0/0", "New")]
    heading_style = compare(document(p1=P1 + '<p style="text-align: center">New</p>'), IMPORTED, headings={"/0/0"})
    assert "takes its format from paragraph /0/1" in "\n".join(heading_style.errors)
    last = compare(document(p3=P3 + '<p style="margin-top: 6pt">New</p>'), IMPORTED, headings={"/0/2"})
    assert last.errors == ['the body: the new paragraph "New" follows heading /0/2, and no paragraph after it in the '
                           "body is a body paragraph to take its format from; put it after a paragraph that is not a "
                           "heading"]
    # Without headings named, the paragraph before is the source, as before.
    assert compare(document(p1=P1 + '<p style="text-align: center">New</p>'), IMPORTED).errors == []
