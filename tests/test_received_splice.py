"""Splicing changed elements into a received part, every other element keeping its bytes.

Each test names the mutation of the splicer it catches.
"""
import copy
import random

import pytest

hwpx = pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received import splice  # noqa: E402
from html_mcp_web.received.address import element_at  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.splice import PartEdit, Span, element_spans  # noqa: E402
from tests.received import SECT_PR, entries, hangul_hwpx, word_docx  # noqa: E402

PART = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\r\n<a xmlns:p="u"><p:b x="1>2"/><c>가나</c><d/></a>'.encode()
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def canonical(element) -> bytes:
    return etree.tostring(element, method="c14n2")


def reparsed(data: bytes):
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))


def test_spans_cover_each_element_by_bytes():
    """Catches: character offsets taken for byte offsets, and a start tag cut at the ">" inside a quoted value."""
    spans = element_spans(PART)
    pieces = {path: PART[span.start:span.end] for path, span in spans.items()}
    assert pieces[(0,)] == b'<p:b x="1>2"/>'
    assert pieces[(1,)] == "<c>가나</c>".encode() and len("가나".encode()) == 6
    assert pieces[(2,)] == b"<d/>"
    assert spans[(0,)].tag_end == spans[(0,)].end
    assert PART[spans[(1,)].start:spans[(1,)].tag_end] == b"<c>"
    assert PART[spans[()].start:spans[()].end] == PART[PART.index(b"<a"):]


def test_an_untouched_edit_returns_the_bytes():
    """Catches: a part written back by serialising the parsed tree."""
    document = entries(word_docx('<w:p w:rsidR="00A1B2C3"><w:r><w:t xml:space="preserve">가 &amp; 나 </w:t></w:r></w:p>'))[
        "word/document.xml"][1]
    for data in (PART, document):
        assert PartEdit(data, "x").to_bytes() == data


def test_a_changed_element_is_the_only_bytes_that_move():
    """Catches: other elements requoted, their character references or <e></e> forms rewritten, and the
    changed element written in ASCII with character references (C3)."""
    data = ("<?xml version='1.0' encoding='UTF-8'?>\r\n"
            "<a xmlns:p='u'><p:b x='1&gt;2' y=\"q\">&#160;x</p:b><c k='v'>가나</c><e></e></a>").encode()
    edit = PartEdit(data, "x")
    c = element_at(edit.root, (1,))
    c.text = "다라"
    edit.changed(c)
    out = edit.to_bytes()
    span = element_spans(data)[(1,)]
    assert out[:span.start] == data[:span.start]
    assert out.endswith(data[span.end:])
    assert out[span.start:len(out) - (len(data) - span.end)] == "<c k=\"v\">다라</c>".encode()
    assert "다라".encode() in out and b"&#" not in out[span.start:span.start + 20]
    assert b"<p:b x='1&gt;2' y=\"q\">&#160;x</p:b>" in out and b"<e></e>" in out


def test_added_removed_and_retagged_elements():
    """Catches: an addition put after the previous sibling's tail being skipped, a removal that leaves the
    element, and a retag that rewrites the whole element."""
    data = "<a xmlns:p='u'><p:b x='1'>t<i k='1'></i>&#160;</p:b><c>가나</c><d/><e/></a>".encode()
    edit = PartEdit(data, "x")
    b, c, d, _ = edit.root
    first, second = etree.Element("{u}n"), etree.Element("m")
    c.addnext(first)
    first.addnext(second)
    edit.added(first)
    edit.added(second)
    edit.remove(d)
    b.set("y", "2")
    edit.retagged(b)
    out = edit.to_bytes()
    assert out == "<a xmlns:p='u'><p:b x=\"1\" y=\"2\">t<i k='1'></i>&#160;</p:b><c>가나</c><p:n/><m/><e/></a>".encode()
    assert canonical(reparsed(out)) == canonical(edit.root)


def test_new_elements_take_the_parts_prefixes():
    """Catches: a new element written with a namespace declaration of its own."""
    edit = PartEdit(PART, "x")
    parent = element_at(edit.root, (1,))
    edit.added(etree.SubElement(parent, "{u}n"))
    out = edit.to_bytes()
    assert "<c>가나<p:n/></c>".encode() in out
    assert out.count(b"xmlns") == 1


def test_the_check_refuses_a_splice_that_lost_the_edit(monkeypatch):
    """Catches: a splice trusted without comparing it with the edited tree."""
    edit = PartEdit(PART, "x")
    c = element_at(edit.root, (1,))
    c.text = "다라"
    edit.changed(c)
    real = splice.element_spans

    def shifted(data, *wanted):
        spans = real(data, *wanted)
        if data is PART:
            span = spans[(1,)]
            spans[(1,)] = Span(span.start + 1, span.tag_end, span.end)
        return spans

    monkeypatch.setattr(splice, "element_spans", shifted)
    with pytest.raises(ReceivedFileError, match="differs from the edit"):
        edit.to_bytes()


def test_a_tree_edited_without_being_told_is_refused():
    """Catches: to_bytes returning the received bytes when nothing was recorded, losing the edit."""
    edit = PartEdit(PART, "x")
    element_at(edit.root, (1,)).text = "다라"
    with pytest.raises(ReceivedFileError, match="the patched part x differs from the edit; nothing was written"):
        edit.to_bytes()


@pytest.mark.parametrize("declaration", [
    '<?xml version="1.0" encoding="ISO-8859-1"?>', "<?xml version='1.0' encoding='windows-949'?>"])
def test_a_part_not_in_utf8_is_refused(declaration):
    """Catches: UTF-8 bytes spliced into a part in another encoding (C3)."""
    with pytest.raises(ReceivedFileError, match="is not UTF-8"):
        PartEdit(f"{declaration}<a><b/></a>".encode(), "word/document.xml")


def test_a_part_labelled_utf8_splices():
    """Catches: expat reading the bytes in the encoding the declaration names, which it does not know as
    "utf8", and failing with an ExpatError instead of splicing."""
    data = '<?xml version="1.0" encoding="utf8"?><a><b>가</b><c/></a>'.encode()
    edit = PartEdit(data, "x")
    assert edit.to_bytes() == data
    edit.root[1].set("k", "나")
    edit.retagged(edit.root[1])
    assert edit.to_bytes() == '<?xml version="1.0" encoding="utf8"?><a><b>가</b><c k="나"/></a>'.encode()


def test_mutated_parts_fail_only_as_received_file_errors():
    """Catches: a part lxml reads but expat or the tag scan cannot escaping as another exception."""
    rng = random.Random(7)
    checked = 0
    originals = [PART, entries(hangul_hwpx(""))["Contents/section0.xml"][1]] + [built(rng)[0] for _ in range(20)]
    for original in originals:
        for _ in range(40):
            mutated = bytearray(original)
            for _ in range(rng.randint(1, 4)):
                mutated[rng.randrange(len(mutated))] = rng.choice(b"<>/'\"=&;!?- \r\n\x80\xeaxa")
            try:
                edit = PartEdit(bytes(mutated), "x")
            except ReceivedFileError:
                continue
            checked += 1
            try:
                assert edit.to_bytes() == bytes(mutated)
            except ReceivedFileError:
                pass
    assert checked > 50


def test_received_text_held_by_an_added_element_survives_its_removal():
    """Catches: a removed neighbour's tail lost from the tree and the bytes alike when the added element
    holding it is removed in turn (C4)."""
    data = "<hp:t xmlns:hp='u'>가<b/>나<x/>다<d/>라</hp:t>".encode()
    edit = PartEdit(data, "x")
    b, x, d = edit.root
    new = etree.Element("n")
    x.addprevious(new)
    edit.added(new)
    edit.remove(x)
    assert new.tail == "다"
    edit.remove(new)
    assert b.tail == "나다"
    out = edit.to_bytes()
    assert out == "<hp:t xmlns:hp='u'>가<b/>나다<d/>라</hp:t>".encode()

    edit = PartEdit(data, "x")
    b, x, d = edit.root
    first, second = etree.Element("f"), etree.Element("s")
    x.addprevious(first)
    edit.added(first)
    x.addprevious(second)
    edit.added(second)
    edit.remove(x)
    edit.remove(d)
    edit.remove(second)
    assert first.tail == "다라"
    assert edit.to_bytes() == "<hp:t xmlns:hp='u'>가<b/>나<f/>다라</hp:t>".encode()


def test_a_removed_element_keeps_no_received_text():
    """Catches: a received tail copied onto the node before instead of moved, so the element put back
    writes the received text twice, which the canonical check cannot see."""
    edit = PartEdit(b"<a><b>1</b>T<c/></a>", "x")
    b = edit.root[0]
    edit.remove(b)
    assert b.tail is None
    edit.root.append(b)
    edit.added(b)
    assert edit.to_bytes() == b"<a>T<c/><b>1</b></a>"

    edit = PartEdit(b"<a><b/>T<c/>U<d/></a>", "x")
    b, c, d = edit.root
    new = etree.Element("n")
    new.tail = "own"
    c.addprevious(new)
    edit.added(new)
    edit.remove(c)
    assert new.tail == "ownU"
    edit.remove(new)
    assert new.tail == "own" and b.tail == "TU"
    edit.root.append(new)
    edit.added(new)
    assert edit.to_bytes() == b"<a><b/>TU<d/><n/>own</a>"


def test_received_text_moved_twice_through_received_neighbours():
    """Catches: only the removed element itself counted as the source of the text in its tail, so a
    neighbour's tail moved onto it earlier is written twice (C4)."""
    data = b"<a>\n  <b/>\n  <c/>\n  <d/>\n</a>"
    edit = PartEdit(data, "x")
    b, c, d = edit.root
    edit.remove(d)
    new = etree.Element("x")
    c.addprevious(new)
    edit.added(new)
    edit.remove(c)
    out = edit.to_bytes()
    assert out == b"<a>\n  <b/>\n  <x/>\n  \n</a>"
    assert canonical(reparsed(out)) == canonical(edit.root)


def test_changed_and_retagged_take_only_elements():
    """Catches: a comment or processing instruction named as changed being ignored until the export
    fails with no reason given."""
    edit = PartEdit(b"<a><!--k--><?p x?><b/></a>", "x")
    comment, instruction, _ = edit.root
    with pytest.raises(TypeError, match="takes an element, not a comment or processing instruction"):
        edit.changed(comment)
    with pytest.raises(TypeError, match="takes an element"):
        edit.retagged(instruction)


def test_an_indented_part_keeps_its_whitespace():
    """Catches: additions put right after the previous sibling's span (before its tail), and removals that
    leave the element's tail in the bytes but not in the tree (C4)."""
    data = b"<a>\n  <b/>\n  <c/>\n  <d/>\n</a>"
    edit = PartEdit(data, "x")
    b, c, d = edit.root
    middle, first = etree.Element("m"), etree.Element("f")
    b.addnext(middle)
    edit.added(middle)
    edit.root.insert(0, first)
    edit.added(first)
    edit.remove(d)
    out = edit.to_bytes()
    assert out == b"<a>\n  <f/><b/>\n  <m/><c/>\n  \n</a>"
    assert canonical(reparsed(out)) == canonical(edit.root)


@pytest.mark.parametrize("order", ["add then remove", "remove then add"])
def test_an_element_replaced_in_an_indented_part(order):
    """Catches: a removed neighbour's tail written twice or lost when an added element takes its place."""
    data = b"<a>\n  <b/>\n  <c/>\n  <d/>\n</a>"
    edit = PartEdit(data, "x")
    b, c, d = edit.root
    new = etree.Element("n")
    new.tail = "\n  "
    if order == "add then remove":
        c.addprevious(new)
        edit.added(new)
        edit.remove(c)
    else:
        edit.remove(c)
        b.addnext(new)
        edit.added(new)
    out = edit.to_bytes()
    assert canonical(reparsed(out)) == canonical(edit.root)
    assert out.startswith(b"<a>\n  <b/>\n  ") and out.endswith(b"<d/>\n</a>")
    assert b"<c/>" not in out and b"<n/>" in out


def test_an_element_added_before_a_comment_fails_closed():
    """Catches: an addition whose place among comments the splice cannot reproduce being written anyway."""
    data = b"<a><b/><!--k--><c/></a>"
    edit = PartEdit(data, "x")
    b = edit.root[0]
    new = etree.Element("n")
    b.addnext(new)
    edit.added(new)
    with pytest.raises(ReceivedFileError, match="differs from the edit"):
        edit.to_bytes()


def test_a_self_closing_element_that_gains_a_child_is_written_whole():
    """Catches: a child spliced into an element written <x/>, which has no place for it (C5)."""
    data = b'<a><w:p xmlns:w="u" w:rsidR="00A1B2C3" w:rsidRDefault="00A1B2C3"/><d/></a>'
    edit = PartEdit(data, "x")
    paragraph = edit.root[0]
    edit.added(etree.SubElement(paragraph, "{u}r"))
    out = edit.to_bytes()
    assert out == b'<a><w:p xmlns:w="u" w:rsidR="00A1B2C3" w:rsidRDefault="00A1B2C3"><w:r/></w:p><d/></a>'


@pytest.mark.parametrize("received, expected", [
    (b"<a><e k='1'></e><f/></a>", b'<a><e k="2"/><f/></a>'),
    (b"<a><hp:cellAddr xmlns:hp='u' colAddr='0' rowAddr='1'/><f/></a>",
     b'<a><hp:cellAddr xmlns:hp="u" colAddr="0" rowAddr="2"/><f/></a>'),
])
def test_a_retag_that_changes_the_self_closing_form_is_written_whole(received, expected):
    """Catches: a self-closing start tag spliced over <e ...> so that </e> is left without its start (C5)."""
    edit = PartEdit(received, "x")
    element = edit.root[0]
    element.set("k" if "k" in element.attrib else "rowAddr", "2")
    edit.retagged(element)
    assert edit.to_bytes() == expected


def test_edits_inside_a_changed_or_removed_element_are_dropped():
    """Catches: an inner edit written on top of the outer one that already carries it."""
    data = "<a><p><r>가</r><s/></p><q><r/></q><z/></a>".encode()
    edit = PartEdit(data, "x")
    p, q, _ = edit.root
    p[0].text = "나"
    edit.changed(p[0])
    edit.remove(p[1])
    p.set("k", "v")
    edit.changed(p)
    q[0].set("k", "v")
    edit.retagged(q[0])
    edit.remove(q)
    assert edit.to_bytes() == '<a><p k="v"><r>나</r></p><z/></a>'.encode()


# The property: for any part and any edits, every byte outside the edited places is the received
# byte, and the result is the edited tree as canonical XML. Parts are built from fragments so
# the test knows each element's span without asking element_spans.

NAMESPACES = {
    "w": W, "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph", "hc": "http://www.hancom.co.kr/hwpml/2011/core",
}
TAGS = ["w:p", "w:r", "w:t", "hp:run", "hp:t", "hc:pt", "item"]
VALUES = ["1", "a>b", "&amp;x", "가", "&#160;", "x&lt;y", "say \"hi\"", "it's"]
TEXTS = ["가나", "a &amp; b", "&#160;", "x&lt;y&gt;", "<![CDATA[c<d]]>", "<!--note-->", "<?pi data?>",
         "\r\n  ", "\n\t", "&#xD55C;", "plain"]


def built(rng: random.Random) -> tuple[bytes, dict[tuple[int, ...], Span]]:
    """A part in the shapes Word and Hangul write and some they do not, with each element's span."""
    out = bytearray()
    spans: dict[tuple[int, ...], Span] = {}
    if rng.random() < 0.3:
        out += b"\xef\xbb\xbf"
    out += rng.choice(['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n',
                       '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>', "<?xml version='1.0'?>\n", ""]).encode()
    if rng.random() < 0.3:
        out += rng.choice(["<!-- before -->\n", "<?mso-application progid=\"Word.Document\"?>"]).encode()

    def attributes() -> str:
        names = rng.sample(["a", "w:val", "hp:id", "xml:space"], rng.randint(0, 3))
        written = ""
        for name in names:
            value = "preserve" if name == "xml:space" else rng.choice(VALUES)
            quote = "'" if '"' in value else "\"" if "'" in value else rng.choice("'\"")
            written += f"{rng.choice([' ', chr(10), '  '])}{name}{rng.choice(['=', ' = '])}{quote}{value}{quote}"
        return written

    def element(path: tuple[int, ...], depth: int, root: bool = False) -> None:
        tag = "w:document" if root else rng.choice(TAGS)
        start = len(out)
        declarations = "".join(f' xmlns:{prefix}="{uri}"' for prefix, uri in NAMESPACES.items()) + ' xmlns="urn:d"'
        out.extend(f"<{tag}{declarations if root else ''}{attributes()}".encode())
        if not root and (depth > 3 or rng.random() < 0.25):
            out.extend(rng.choice(["/>", " />"]).encode())
            spans[path] = Span(start, len(out), len(out))
            return
        out.extend(b">")
        tag_end = len(out)
        count = rng.randint(1, 4) if root else rng.randint(0, 3)
        for index in range(count):
            if rng.random() < 0.5:
                out.extend(rng.choice(TEXTS).encode())
            element(path + (index,), depth + 1)
        if rng.random() < 0.5:
            out.extend(rng.choice(TEXTS).encode())
        out.extend(f"</{tag}{rng.choice(['', ' '])}>".encode())
        spans[path] = Span(start, tag_end, len(out))

    element((), 0, root=True)
    if rng.random() < 0.3:
        out += b"\r\n<!-- after -->"
    return bytes(out), spans


def next_markup(data: bytes, position: int) -> int:
    while data.startswith(b"<![CDATA[", index := data.index(b"<", position)):
        position = data.index(b"]]>", index) + 3
    return index


def element_paths(root) -> dict:
    paths = {root: ()}
    for element in root.iter(etree.Element):
        children = [child for child in element if isinstance(child.tag, str)]
        for index, child in enumerate(children):
            paths[child] = paths[element] + (index,)
    return paths


def edited(rng: random.Random, data: bytes, spans: dict, part: str) -> None:
    """Make random edits through PartEdit and check the property on its output. The places the
    edits may touch are counted generously: a whole element for a change, a retag or a removal
    (with its tail), a point for an addition and the whole parent when it was written <x/>."""
    edit = PartEdit(data, part)
    old = element_paths(edit.root)
    touched: list[tuple[int, int]] = []
    anchors: dict = {}
    retagged: list = []

    def attached() -> list:
        return list(edit.root.iter(etree.Element))

    for _ in range(rng.randint(1, 5)):
        action = rng.choice(["change", "retag", "add", "add", "remove"])
        elements = attached()
        element = rng.choice(elements)
        if action == "change":
            if rng.random() < 0.5:
                element.text = rng.choice(["다라", "x & y <z>", "", "\r\n"])
            else:
                element.set(f"{{{W}}}val", rng.choice(["new", "가>나"]))
            edit.changed(element)
            if element in old:
                touched.append((spans[old[element]].start, spans[old[element]].end))
        elif action == "retag":
            element.set("k", rng.choice(["1>2", "다"]))
            edit.retagged(element)
            if element in old:
                retagged.append(element)
        elif action == "add":
            new = (copy.deepcopy(rng.choice(elements[1:])) if len(elements) > 1 and rng.random() < 0.4
                   else etree.Element(f"{{{rng.choice(list(NAMESPACES.values()))}}}new"))
            children = [child for child in element if isinstance(child.tag, str)]
            if children and rng.random() < 0.6:
                sibling = rng.choice(children)
                sibling.addprevious(new)
                anchor = anchors[sibling] if sibling in anchors else spans[old[sibling]].start if sibling in old else None
            else:
                element.append(new)
                span = spans[old[element]] if element in old else None
                anchor = None if span is None else (
                    (span.start, span.end) if span.tag_end == span.end else data.rindex(b"<", 0, span.end))
            edit.added(new)
            anchors[new] = anchor
            if isinstance(anchor, tuple):
                touched.append(anchor)
            elif anchor is not None:
                touched.append((anchor, anchor))
        elif element is not edit.root:
            if element in old:
                span = spans[old[element]]
                touched.append((span.start, next_markup(data, span.end)))
            edit.remove(element)

    for element in retagged:
        # A retag touches the start tag alone unless the element is, or becomes, written <x/>.
        span = spans[old[element]]
        self_closing = len(element) == 0 and element.text is None
        attached = element.getroottree().getroot() is edit.root
        if attached and span.tag_end != span.end and not self_closing:
            touched.append((span.start, span.tag_end))
        else:
            touched.append((span.start, span.end))

    out = edit.to_bytes()
    assert canonical(reparsed(out)) == canonical(edit.root)
    segments, kept = [], 0
    for start, end in sorted(touched) + [(len(data), len(data))]:
        if kept < start:
            segments.append(data[kept:start])
        kept = max(kept, end)
    # The bytes outside the touched places come back whole and in order: the first at the start,
    # the last at the end.
    if not touched:
        assert out == data
        return
    first_kept, last_kept = min(touched)[0] > 0, max(end for _, end in touched) < len(data)
    cursor = 0
    for index, segment in enumerate(segments):
        if index == 0 and first_kept:
            assert out.startswith(segment), (data, out)
            found = 0
        elif index == len(segments) - 1 and last_kept:
            assert out.endswith(segment) and len(out) - len(segment) >= cursor, (data, out)
            found = len(out) - len(segment)
        else:
            found = out.find(segment, cursor)
            assert found != -1, (data, out, segment)
        cursor = found + len(segment)
    root_start = spans[()].start
    assert out[:root_start] == data[:root_start]
    assert out[len(out) - (len(data) - spans[()].end):] == data[spans[()].end:]


def test_spans_of_built_parts_match_their_construction():
    """Catches: element_spans disagreeing with the bytes on BOMs, CRLF, CDATA, comments, PIs, entities,
    odd quoting, "/ >" forms or end tags written "</x >"."""
    rng = random.Random(20261219)
    for _ in range(300):
        data, spans = built(rng)
        PartEdit(data, "x")
        assert element_spans(data) == spans


def test_random_edits_keep_every_other_byte():
    """Catches: any splice that rewrites bytes outside the edits, misorders them, or writes a part that
    is not the edited tree."""
    rng = random.Random(1219)
    for _ in range(400):
        data, spans = built(rng)
        edited(rng, data, spans, "x")


def test_random_edits_of_word_and_hangul_parts_keep_every_other_byte():
    """Catches: the same on the parts Word and Hangul write, with their long namespace lists."""
    paragraph = ('<w:p w:rsidR="00A1B2C3" w:rsidRDefault="00A1B2C3"><w:pPr><w:jc w:val="center"/></w:pPr>'
                 '<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">가나 &amp; 다 </w:t></w:r></w:p>'
                 '<w:p w:rsidR="00A1B2C3" w:rsidRDefault="00A1B2C3"/>')
    hangul = ('<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
              f'<hp:run charPrIDRef="0">{SECT_PR}</hp:run><hp:run charPrIDRef="0"><hp:t>가나</hp:t></hp:run></hp:p>')
    parts = [("word/document.xml", entries(word_docx(paragraph * 3))["word/document.xml"][1]),
             ("Contents/section0.xml", entries(hangul_hwpx(hangul * 2))["Contents/section0.xml"][1])]
    rng = random.Random(2026)
    for _ in range(100):
        for part, data in parts:
            edited(rng, data, element_spans(data), part)
