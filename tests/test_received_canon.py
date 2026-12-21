"""Canonical forms: what two versions of a received part are compared by, so that an editor's
ids, line caches and run grouping are no change and a changed character is one."""
import copy
import io
import time
import zipfile

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.canon import RENUMBERED, canonical, fmt_of, items, same  # noqa: E402
from html_mcp_web.received.docx_import import W, W14  # noqa: E402
from html_mcp_web.received.hwpx_import import HP  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from tests.received import hard_docx, hard_hwpx  # noqa: E402

XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def word(inner: str):
    return etree.fromstring(f'<w:p xmlns:w="{W}" xmlns:w14="{W14}">{inner}</w:p>')


def hangul(inner: str, id: int = 1):
    return etree.fromstring(f'<hp:p xmlns:hp="{HP}" id="{id}" paraPrIDRef="0" styleIDRef="0">{inner}</hp:p>')


LINESEG = '<hp:linesegarray><hp:lineseg textpos="0" vertpos="0" vertsize="1000"/></hp:linesegarray>'
SEC_PR = '<hp:secPr id="" textDirection="HORIZONTAL"/>'
COL_PR = '<hp:ctrl><hp:colPr id="" type="NEWSPAPER" colCount="1"/></hp:ctrl>'
HEADER = ('<hp:ctrl><hp:header id="1" applyPageType="BOTH"><hp:subList><hp:p id="20" paraPrIDRef="0">'
          '<hp:run charPrIDRef="0"><hp:t>머리말 글</hp:t></hp:run></hp:p></hp:subList></hp:header></hp:ctrl>')


def test_renumbered_attributes_are_clark_names():
    assert RENUMBERED == {"docx": (f"{{{W14}}}paraId", f"{{{W14}}}textId"), "hwpx": (f"{{{HP}}}p@id",)}


def test_docx_ids_and_rsids_do_not_count():
    a = word('<w:r><w:t>가나</w:t></w:r>')
    b = word('<w:r w:rsidRPr="00AB12CD"><w:t>가나</w:t></w:r>')
    b.set(f"{{{W14}}}paraId", "1A2B3C4D")
    b.set(f"{{{W14}}}textId", "77EE88FF")
    b.set(f"{{{W}}}rsidR", "00112233")
    assert same(a, b, "docx")
    b.find(f"{{{W}}}r/{{{W}}}t").text = "가다"
    assert not same(a, b, "docx")


def test_docx_space_preserve_counts_only_where_it_matters():
    def t(inner: str):
        return word(f"<w:r>{inner}</w:r>")

    assert same(t('<w:t xml:space="preserve">a b</w:t>'), t("<w:t>a b</w:t>"), "docx")
    assert not same(t('<w:t xml:space="preserve"> a</w:t>'), t("<w:t>a</w:t>"), "docx")
    assert same(t('<w:t xml:space="preserve">\n</w:t>'), t("<w:t/>"), "docx")
    assert same(t('<w:t xml:space="preserve"> &#13; </w:t>'), t("<w:t/>"), "docx")  # a CR parsed from XML
    # Only XML's whitespace: a no-break or full-width space is text a reader sees, beside a line
    # break too, and keeps its edge without xml:space.
    assert not same(t('<w:t xml:space="preserve">\u3000\n</w:t>'), t("<w:t/>"), "docx")
    assert not same(t('<w:t xml:space="preserve">\u00a0\n</w:t>'), t("<w:t/>"), "docx")
    assert same(t('<w:t xml:space="preserve">\u3000가\u00a0</w:t>'), t("<w:t>\u3000가\u00a0</w:t>"), "docx")
    # A lone space between two words is text: emptying its run or deleting the run is an edit.
    assert not same(t('<w:t xml:space="preserve"> </w:t>'), t("<w:t/>"), "docx")
    assert not same(t('<w:t xml:space="preserve">\t</w:t>'), t("<w:t/>"), "docx")
    spaced = word('<w:r><w:t>가</w:t></w:r><w:r><w:t xml:space="preserve"> </w:t></w:r><w:r><w:t>나</w:t></w:r>')
    emptied = word('<w:r><w:t>가</w:t></w:r><w:r><w:t/></w:r><w:r><w:t>나</w:t></w:r>')
    deleted = word('<w:r><w:t>가</w:t></w:r><w:r><w:t>나</w:t></w:r>')
    assert not same(spaced, emptied, "docx")
    assert not same(spaced, deleted, "docx")
    assert same(t('<w:t xml:space="preserve">\r\n </w:t>'), t("<w:t/>"), "docx")


def test_hwpx_ids_and_line_caches_do_not_count():
    a = hangul(f'<hp:run charPrIDRef="0"><hp:t>본문</hp:t></hp:run>{LINESEG}', id=7)
    b = hangul('<hp:run charPrIDRef="0"><hp:t>본문</hp:t></hp:run>', id=2147483650)
    assert same(a, b, "hwpx")
    b.find(f"{{{HP}}}run/{{{HP}}}t").text = "분문"
    assert not same(a, b, "hwpx")


def test_hwpx_run_grouping_of_controls_does_not_count():
    together = hangul(f'<hp:run charPrIDRef="0">{SEC_PR}{COL_PR}{HEADER}</hp:run>'
                      '<hp:run charPrIDRef="0"><hp:t>공문 제목</hp:t></hp:run>')
    split = hangul(f'<hp:run charPrIDRef="0">{SEC_PR}{COL_PR}</hp:run>'
                   f'<hp:run charPrIDRef="1">{HEADER}</hp:run><hp:run charPrIDRef="0"><hp:t>공문 제목</hp:t></hp:run>')
    assert same(together, split, "hwpx")
    assert not same(hangul('<hp:run charPrIDRef="0"><hp:t>제목</hp:t></hp:run>'),
                    hangul('<hp:run charPrIDRef="1"><hp:t>제목</hp:t></hp:run>'), "hwpx")


PAGE_NUMBER = ('<hp:ctrl><hp:autoNum num="1" numType="PAGE"><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" '
               'suffixChar="" supscript="0"/></hp:autoNum></hp:ctrl>')
FOOTNOTE = ('<hp:ctrl><hp:footNote number="1" suffixChar="41" instId="1"><hp:subList><hp:p id="30" paraPrIDRef="0">'
            '<hp:run charPrIDRef="0"><hp:t>각주 글</hp:t></hp:run></hp:p></hp:subList></hp:footNote></hp:ctrl>')


@pytest.mark.parametrize("control", [PAGE_NUMBER, FOOTNOTE, FOOTNOTE.replace("footNote", "endNote")],
                         ids=["page number", "footnote", "endnote"])
def test_hwpx_controls_that_draw_keep_their_shape(control):
    """A page number or a note mark is drawn in its run's character shape: making it bold is an edit."""
    plain = hangul(f'<hp:run charPrIDRef="0"><hp:t>쪽 </hp:t></hp:run><hp:run charPrIDRef="0">{control}</hp:run>')
    bold = hangul(f'<hp:run charPrIDRef="0"><hp:t>쪽 </hp:t></hp:run><hp:run charPrIDRef="5">{control}</hp:run>')
    assert not same(plain, bold, "hwpx")
    assert same(plain, hangul(f'<hp:run charPrIDRef="0"><hp:t>쪽 </hp:t>{control}</hp:run>'), "hwpx")


def test_hwpx_a_blank_lines_shape_counts():
    """An empty paragraph's height comes from its run's character shape; rhwp writes the empty
    run Hangul writes as a run holding an empty hp:t."""
    assert not same(hangul('<hp:run charPrIDRef="0"/>'), hangul('<hp:run charPrIDRef="5"/>'), "hwpx")
    assert same(hangul('<hp:run charPrIDRef="5"/>'), hangul('<hp:run charPrIDRef="5"><hp:t/></hp:run>'), "hwpx")
    assert not same(hangul('<hp:run charPrIDRef="0"/>'), hangul('<hp:run charPrIDRef="5"><hp:t/></hp:run>'), "hwpx")
    assert not same(hangul('<hp:run charPrIDRef="0"/>'), hangul(""), "hwpx")
    # A blank line holding only a section's settings keeps its shape; beside text an empty run draws nothing.
    settings = f'<hp:run charPrIDRef="0">{SEC_PR}</hp:run>'
    assert not same(hangul(settings + '<hp:run charPrIDRef="0"/>'),
                    hangul(settings + '<hp:run charPrIDRef="5"><hp:t/></hp:run>'), "hwpx")
    assert same(hangul('<hp:run charPrIDRef="0"><hp:t>가</hp:t></hp:run><hp:run charPrIDRef="5"/>'),
                hangul('<hp:run charPrIDRef="0"><hp:t>가</hp:t><hp:t/></hp:run>'), "hwpx")


def test_hwpx_text_of_another_character_style_is_not_joined():
    def p(*runs: str):
        return hangul("".join(f'<hp:run charPrIDRef="0">{run}</hp:run>' for run in runs))

    plain, styled = "<hp:t>가</hp:t>", '<hp:t charStyleIDRef="9">나</hp:t>'
    for first, second, joined in ((plain, styled, "<hp:t>가나</hp:t>"),
                                  (styled, plain, '<hp:t charStyleIDRef="9">나가</hp:t>')):
        assert not same(p(first + second), p(joined), "hwpx")  # in one run
        assert not same(p(first, second), p(joined), "hwpx")  # across two runs of one shape


def test_hwpx_joining_is_linear_in_the_paragraph():
    """8,000 runs of one shape in one paragraph: joined pairwise through lxml's text the canon
    takes seconds; built once it takes a few hundredths."""
    runs = "".join(f'<hp:run charPrIDRef="0"><hp:t>가나다라마바사아자{i % 10}</hp:t></hp:run>' for i in range(8000))
    a, b = hangul(runs), hangul(runs)
    start = time.perf_counter()
    assert same(a, b, "hwpx")
    assert time.perf_counter() - start < 1.0, "joining 8,000 runs of one paragraph took longer than 1 s"


def test_a_relative_namespace_is_refused_as_a_received_file_error():
    element = etree.fromstring('<a xmlns:x="u"><x:b/></a>')
    for fmt in ("docx", "hwpx", "opc"):
        with pytest.raises(ReceivedFileError, match="namespace"):
            canonical(element, fmt)


def test_hwpx_adjacent_text_under_one_shape_reads_as_one():
    whole = hangul('<hp:run charPrIDRef="0"><hp:t>가<hp:tab/>나다</hp:t></hp:run>')
    split = hangul('<hp:run charPrIDRef="0"><hp:t>가<hp:tab/>나</hp:t></hp:run>'
                   '<hp:run charPrIDRef="0"><hp:t>다</hp:t></hp:run>')
    assert same(whole, split, "hwpx")
    assert not same(whole, hangul('<hp:run charPrIDRef="0"><hp:t>가나<hp:tab/>다</hp:t></hp:run>'), "hwpx")
    # Text either side of a control stays two items.
    around = hangul(f'<hp:run charPrIDRef="0"><hp:t>가</hp:t>{COL_PR}<hp:t>나</hp:t></hp:run>')
    assert not same(around, hangul(f'<hp:run charPrIDRef="0"><hp:t>가나</hp:t>{COL_PR}</hp:run>'), "hwpx")


def test_items_are_the_paragraphs_own_elements_in_order():
    p = hangul(f'<hp:run charPrIDRef="3">{SEC_PR}<hp:t>가</hp:t></hp:run><hp:run charPrIDRef="4"><hp:t>나</hp:t></hp:run>'
               f'{LINESEG}')
    before = etree.tostring(p)
    listed = items(p, "hwpx")
    assert [(shape, etree.QName(item).localname) for shape, item in listed] == [(None, "secPr"), ("3", "t"), ("4", "t")]
    assert listed[1][1] is p[0][1]
    canonical(p, "hwpx")
    assert etree.tostring(p) == before


def test_word_items_are_run_children_in_their_runs_look():
    p = word('<w:pPr><w:jc w:val="center"/></w:pPr><w:r w:rsidR="00AA"><w:rPr><w:b/></w:rPr><w:t>가</w:t><w:tab/></w:r>'
             '<w:bookmarkStart w:id="0" w:name="a"/><w:r><w:t>나</w:t></w:r>')
    listed = items(p, "docx")
    bold = canonical(p[1][0], "docx").decode()
    assert [(shape, etree.QName(item).localname) for shape, item in listed] == [
        (None, "pPr"), (bold, "t"), (bold, "tab"), (None, "bookmarkStart"), ("", "t")]
    assert listed[1][1] is p[1][1]


def test_opc_parts_compare_by_c14n_alone():
    assert fmt_of("[Content_Types].xml", "docx") == "opc"
    assert fmt_of("word/_rels/document.xml.rels", "docx") == "opc"
    assert fmt_of("word/document.xml", "docx") == "docx"
    assert fmt_of("Contents/section0.xml", "hwpx") == "hwpx"
    a = etree.fromstring('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId1" Target="a.xml" Type="t"/></Relationships>')
    b = etree.fromstring('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Type="t" Target="a.xml" Id="rId1"/></Relationships>')
    assert same(a, b, "opc")


def _part(data: bytes, name: str):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return etree.fromstring(archive.read(name))


def _as_rhwp_writes(section):
    """A copy of a Hangul section with rhwp's habits and the brief's case: every paragraph
    renumbered from 0 and given a line cache (rhwp), the first paragraph's text-free controls
    moved to a run of another character shape (the brief's case; rhwp's own export keeps their
    shape and only splits the run), and the second paragraph's text split across two runs of its
    shape."""
    out = copy.deepcopy(section)
    for number, p in enumerate(out.iter(f"{{{HP}}}p")):
        p.set("id", str(number))
        p.append(etree.fromstring(f'<hp:linesegarray xmlns:hp="{HP}"><hp:lineseg textpos="0"/></hp:linesegarray>'))
    first = out[0][0]
    controls = etree.SubElement(out[0], f"{{{HP}}}run", charPrIDRef="0")
    title = etree.SubElement(out[0], f"{{{HP}}}run", charPrIDRef=first.get("charPrIDRef"))
    for item in list(first):
        (title if item.tag == f"{{{HP}}}t" else controls).append(item)
    out[0].remove(first)
    out[0].insert(0, controls)
    second = out[1][0]
    tail = etree.Element(f"{{{HP}}}run", charPrIDRef=second.get("charPrIDRef"))
    second.addnext(tail)
    text = second[0].text
    second[0].text = text[:2]
    etree.SubElement(tail, f"{{{HP}}}t").text = text[2:]
    return out


def _as_eigenpal_writes(document):
    """A copy of a Word body as eigenpal exports it: every paragraph and row given a paraId and
    a textId, and xml:space dropped from each w:t without an edge space."""
    out = copy.deepcopy(document)
    for number, element in enumerate(e for e in out.iter() if e.tag in (f"{{{W}}}p", f"{{{W}}}tr")):
        element.set(f"{{{W14}}}paraId", f"{number:08X}")
        element.set(f"{{{W14}}}textId", "77777777")
    for t in out.iter(f"{{{W}}}t"):
        if t.text and t.text == t.text.strip(" \t\r\n"):
            t.attrib.pop(XML_SPACE, None)
    return out


def _changed_blocks(a, b, fmt: str) -> list[int]:
    assert len(a) == len(b)
    return [i for i, (x, y) in enumerate(zip(a, b)) if not same(x, y, fmt)]


def test_hard_files_survive_an_editors_rewrite():
    section = _part(hard_hwpx(), "Contents/section0.xml")
    rewritten = _as_rhwp_writes(section)
    assert etree.tostring(rewritten) != etree.tostring(section)
    assert _changed_blocks(section, rewritten, "hwpx") == []
    next(rewritten[40].iter(f"{{{HP}}}t")).text += "."
    assert _changed_blocks(section, rewritten, "hwpx") == [40]

    body = _part(hard_docx(), "word/document.xml")[0]
    rewritten = _as_eigenpal_writes(body)
    assert etree.tostring(rewritten) != etree.tostring(body)
    assert _changed_blocks(body, rewritten, "docx") == []
    table = next(i for i, block in enumerate(rewritten) if block.tag == f"{{{W}}}tbl")
    list(rewritten[table].iter(f"{{{W}}}t"))[-1].text += "."
    assert _changed_blocks(body, rewritten, "docx") == [table]

    for data, name, fmt in ((hard_hwpx(), "Contents/section0.xml", "hwpx"), (hard_docx(), "word/document.xml", "docx")):
        root = _part(data, name)
        start = time.perf_counter()
        canonical(root, fmt)
        assert time.perf_counter() - start < 5, f"canonical of {name} took longer than 5 s"
