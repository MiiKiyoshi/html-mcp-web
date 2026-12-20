"""The reference tables an editor's save extends: Hangul's header, Word's styles, numbering,
relationships and content types; the parts it adds; and the check that every reference resolves.

The editor's outputs are made as the probes saw rhwp and eigenpal write them: rhwp writes every
character shape's shadeColor "none" as "#FFFFFFFF" and drops a paragraph shape's textDir, and an
editor numbers a new entry its own way (rhwp 7 here, where the file's next is 3)."""
import io
import re
import zipfile

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.docx_import import W  # noqa: E402
from html_mcp_web.received.graft import graft  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.registry import (  # noqa: E402
    merge_docx_tables, merge_header, new_parts, remap, unresolved)
from tests.received import (  # noqa: E402
    HANGUL_DECLARATION, HANGUL_NAMESPACES, HEADER, RELATIONSHIPS, WORD_DECLARATION, WORD_NAMESPACES, sample_png,
    word_docx)

HEADER_PART = "Contents/header.xml"
O_HEADER = (HANGUL_DECLARATION + HEADER).encode()
CHAR_PR_0 = re.search(r'<hh:charPr id="0".*?</hh:charPr>', HEADER).group(0)


def as_rhwp_writes_header(header: str) -> str:
    return header.replace('shadeColor="none"', 'shadeColor="#FFFFFFFF"').replace(' textDir="LTR"', "")


def with_char_pr(header: str, entry: str) -> str:
    count = len(re.findall(r"<hh:charPr ", header))
    return (header.replace(f'<hh:charProperties itemCnt="{count}">', f'<hh:charProperties itemCnt="{count + 1}">')
            .replace("</hh:charProperties>", entry + "</hh:charProperties>"))


def bold(entry: str, id: str) -> str:
    return entry.replace('id="0"', f'id="{id}"').replace("/><hh:underline", "/><hh:bold/><hh:underline")


def test_a_new_char_shape_is_appended_once():
    n0 = as_rhwp_writes_header(HANGUL_DECLARATION + HEADER)
    n1 = with_char_pr(n0, bold(as_rhwp_writes_header(CHAR_PR_0), "7"))  # rhwp numbers it 7
    out, maps = merge_header(O_HEADER, n0.encode(), n1.encode())
    assert maps == {"charPr": {"7": "3"}}
    # One entry appended: the file's charPr 0 (its shadeColor, not rhwp's) with hh:bold, id 3.
    assert out == O_HEADER.replace(b'<hh:charProperties itemCnt="3">', b'<hh:charProperties itemCnt="4">').replace(
        b"</hh:charProperties>", bold(CHAR_PR_0, "3").encode() + b"</hh:charProperties>")

    # The next save: the editor still calls that look 7, and centres a paragraph (a new paraPr).
    centred = re.sub(r'<hh:paraPr id="0".*?</hh:paraPr>',
                     lambda found: found.group(0) + found.group(0).replace('id="0"', 'id="1"').replace(
                         'horizontal="JUSTIFY"', 'horizontal="CENTER"'), n1)
    centred = centred.replace('<hh:paraProperties itemCnt="1">', '<hh:paraProperties itemCnt="2">')
    again, maps = merge_header(out, n1.encode(), centred.encode(), known=maps)
    assert maps == {"charPr": {"7": "3"}}
    assert again.count(b"<hh:charPr ") == 4 and b'<hh:charProperties itemCnt="4">' in again
    assert again.count(b"<hh:paraPr ") == 2 and b'<hh:paraProperties itemCnt="2">' in again
    assert b'<hh:paraPr id="1" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" ' \
           b'checked="0" textDir="LTR"><hh:align horizontal="CENTER"' in again  # the file's textDir kept
    # Without what the first save mapped, the editor's 7 is its own entry from before the edit: not
    # appended, and nothing maps a run's charPrIDRef 7 to the file's 3, which unresolved() reports.
    alone, unmapped = merge_header(out, n1.encode(), centred.encode())
    assert alone.count(b"<hh:charPr ") == 4 and "charPr" not in unmapped
    # Nothing new: the file itself.
    assert merge_header(out, n1.encode(), n1.encode(), known=maps)[0] is out


def test_a_changed_shape_or_header_setting_is_refused():
    n0 = as_rhwp_writes_header(HANGUL_DECLARATION + HEADER)
    with pytest.raises(ReceivedFileError, match=r"Contents/header.xml: the editor changed charPr 1, "):
        merge_header(O_HEADER, n0.encode(), n0.replace('<hh:charPr id="1" height="1000"',
                                                       '<hh:charPr id="1" height="1200"').encode())
    with pytest.raises(ReceivedFileError, match="the editor changed the document's fonts, styles or other settings"):
        merge_header(O_HEADER, n0.encode(), n0.replace('face="함초롬바탕"', 'face="바탕"', 1).encode())


def parts_of(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def reserialised(data: bytes, change=None) -> bytes:
    """*data* as an editor writes an XML part back (double quotes), with *change* made."""
    root = etree.fromstring(data)
    if change is not None:
        change(root)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


RELS = "word/_rels/document.xml.rels"
DOCUMENT = "word/document.xml"
CUSTOM = f'<Relationship Id="rId11" Type="{RELATIONSHIPS}/customXml" Target="../customXml/item1.xml"/>'
PICTURE = ('<w:p><w:r><w:drawing><wp:inline><wp:extent cx="914400" cy="457200"/><wp:docPr id="1" name="Picture 1"/>'
           '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData>'
           '<a:blip r:embed="rId11"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>')


def editor_parts(o: dict[str, bytes]) -> dict[str, bytes]:
    """The file as an editor writes it back, without the relationship rId11 it does not keep."""
    n0 = {name: reserialised(data) if name.endswith((".xml", ".rels")) else data for name, data in o.items()}
    n0[RELS] = reserialised(o[RELS], lambda root: root.remove(root[-1]))
    return n0


def with_picture(n0: dict[str, bytes]) -> dict[str, bytes]:
    """The editor's output with a picture added: its part, rId11 (its next free id), a png
    content type and a paragraph showing it."""
    n1 = dict(n0)
    n1[RELS] = reserialised(n0[RELS], lambda root: root.append(etree.fromstring(
        f'<Relationship xmlns="http://schemas.openxmlformats.org/package/2006/relationships" Id="rId11" '
        f'Type="{RELATIONSHIPS}/image" Target="media/image2.png"/>')))
    n1["[Content_Types].xml"] = reserialised(n0["[Content_Types].xml"], lambda root: root.insert(0, etree.fromstring(
        '<Default xmlns="http://schemas.openxmlformats.org/package/2006/content-types" Extension="png" '
        'ContentType="image/png"/>')))
    n1[DOCUMENT] = n0[DOCUMENT].replace(b"<w:sectPr", PICTURE.encode() + b"<w:sectPr", 1)
    n1["word/media/image2.png"] = sample_png()
    return n1


def test_docx_relationships_are_appended_without_clashing():
    o = parts_of(word_docx('<w:p><w:r><w:t>Dear reader</w:t></w:r></w:p>', rels=CUSTOM))
    n0 = editor_parts(o)
    n1 = with_picture(n0)
    changed, maps = merge_docx_tables(o, n0, n1)
    assert maps == {"rId:word/document.xml": {"rId11": "rId12"}}
    assert set(changed) == {RELS, "[Content_Types].xml"}
    assert changed[RELS] == o[RELS].replace(
        b"</Relationships>", f'<Relationship Id="rId12" Type="{RELATIONSHIPS}/image" '
                             'Target="media/image2.png"/></Relationships>'.encode())
    assert b'<Default Extension="png" ContentType="image/png"/></Types>' in changed["[Content_Types].xml"]
    assert new_parts(list(o), list(n0), n1) == {"word/media/image2.png": sample_png()}

    # The grafted picture refers to rId12: the editor's outputs are remapped before the graft.
    ids = {"rId": maps["rId:word/document.xml"]}
    trees = [etree.fromstring(n0[DOCUMENT]), etree.fromstring(n1[DOCUMENT])]
    for root in trees:
        remap(root, ids, "docx")
    out = graft(o[DOCUMENT], *(etree.tostring(root) for root in trees), DOCUMENT, "docx", "editor").data
    assert b'r:embed="rId12"' in out and b"rId11" not in out

    # The next save: the editor still calls the picture rId11, which is the file's rId12 now.
    o2 = {**o, **changed, "word/media/image2.png": sample_png()}
    n2 = {**n1, DOCUMENT: n1[DOCUMENT].replace(b"Dear reader", b"Dear readers")}
    assert merge_docx_tables(o2, n1, n2, known=maps) == ({}, maps)
    # Without that map the editor's rId11 is a relationship the file numbers otherwise: refused.
    with pytest.raises(ReceivedFileError, match="relationship rId11, which the editor numbered as the file does not"):
        merge_docx_tables(o2, n1, {**n2, RELS: n2[RELS].replace(b"</Relationships>", b"<Relationship Id='rId13' "
                                                                 b"Type='x' Target='y'/></Relationships>")})


STYLES = ('<w:style w:type="paragraph" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
          '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>')
NUMBERING = ('<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl></w:abstractNum>'
             '<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="roman"/></w:lvl></w:abstractNum>'
             '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num><w:num w:numId="2"><w:abstractNumId w:val="1"/>'
             '</w:num>')


def test_styles_and_numbering_are_appended_with_ids_the_file_has_free():
    o = parts_of(word_docx('<w:p><w:r><w:t>Dear reader</w:t></w:r></w:p>', styles=STYLES, numbering=NUMBERING))
    n0 = {name: reserialised(data) if name.endswith((".xml", ".rels")) else data for name, data in o.items()}

    def drop(name: str, pattern: str):  # an editor that does not keep an entry the file has
        return reserialised(n0[name], lambda root: root.remove(root.xpath(pattern, namespaces={"w": W})[0]))

    n0["word/styles.xml"] = drop("word/styles.xml", "w:style[@w:styleId='Heading2']")
    n0["word/numbering.xml"] = drop("word/numbering.xml", "w:num[@w:numId='2']")
    n0["word/numbering.xml"] = drop("word/numbering.xml", "w:abstractNum[@w:abstractNumId='1']")
    n1 = dict(n0)
    n1["word/styles.xml"] = n0["word/styles.xml"].replace(b"</w:styles>", (
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="Heading 2"/><w:basedOn w:val="Normal"/>'
        '<w:pPr><w:numPr><w:numId w:val="2"/></w:numPr></w:pPr></w:style>'
        '<w:style w:type="character" w:styleId="Strong"><w:name w:val="Strong"/></w:style></w:styles>').encode())
    n1["word/numbering.xml"] = n0["word/numbering.xml"].replace(b"<w:num ", (
        '<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>'
        '<w:num ').encode(), 1).replace(b"</w:numbering>",
                                        b'<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num></w:numbering>')
    changed, maps = merge_docx_tables(o, n0, n1)
    assert maps == {"styleId": {"Heading2": "Heading2-2"}, "numId": {"2": "3"}, "abstractNumId": {"1": "2"}}
    styles = etree.fromstring(changed["word/styles.xml"])
    assert [style.get(f"{{{W}}}styleId") for style in styles] == ["Normal", "Heading2", "Heading2-2", "Strong"]
    assert styles[2].find(f".//{{{W}}}numId").get(f"{{{W}}}val") == "3"
    numbering = etree.fromstring(changed["word/numbering.xml"])
    assert [(etree.QName(kid).localname, kid.get(f"{{{W}}}abstractNumId") or kid.get(f"{{{W}}}numId"))
            for kid in numbering] == [("abstractNum", "0"), ("abstractNum", "1"), ("abstractNum", "2"), ("num", "1"),
                                      ("num", "2"), ("num", "3")]
    assert numbering[-1].find(f"{{{W}}}abstractNumId").get(f"{{{W}}}val") == "2"
    assert unresolved({**o, **changed}, "docx") == []
    with pytest.raises(ReceivedFileError, match=r"word/styles.xml: the editor changed style Normal, "):
        merge_docx_tables(o, n0, {**n1, "word/styles.xml": n1["word/styles.xml"].replace(
            b'w:val="Normal"/></w:style>', b'w:val="Plain"/></w:style>', 1)})


def test_unresolved_references_refuse():
    section = (f'{HANGUL_DECLARATION}<hs:sec {HANGUL_NAMESPACES}><hp:p id="1" paraPrIDRef="0" styleIDRef="0">'
               '<hp:run charPrIDRef="9"><hp:t>본문</hp:t></hp:run><hp:run charPrIDRef="2"><hp:t>끝</hp:t></hp:run>'
               '</hp:p></hs:sec>').encode()
    parts = {HEADER_PART: O_HEADER, "Contents/section0.xml": section}
    assert unresolved(parts, "hwpx") == ["Contents/section0.xml charPrIDRef=9"]
    assert unresolved({**parts, "Contents/section0.xml": section.replace(b'"9"', b'"1"')}, "hwpx") == []

    body = (f'{WORD_DECLARATION}<w:document {WORD_NAMESPACES}><w:body><w:p><w:pPr><w:pStyle w:val="Missing"/>'
            '<w:numPr><w:numId w:val="0"/></w:numPr></w:pPr><w:r><w:rPr><w:rStyle w:val="Normal"/></w:rPr>'
            '<w:object><o:OLEObject r:id="rId99"/></w:object></w:r></w:p></w:body></w:document>').encode()
    o = parts_of(word_docx("", styles=STYLES))
    assert unresolved({**o, DOCUMENT: body}, "docx") == ["word/document.xml w:pStyle=Missing",
                                                          "word/document.xml r:id=rId99"]


def test_new_parts_are_only_what_the_owner_added():
    n1 = {"mimetype": b"", "Contents/section0.xml": b"", "BinData/image2.png": b"png", "Preview/PrvImage.png": b"x",
          "META-INF/rhwp-byte-alpha": b"y"}
    assert new_parts(["mimetype", "Contents/section0.xml"], ["mimetype", "Contents/section0.xml"], n1) == {
        "BinData/image2.png": b"png"}
    with pytest.raises(ReceivedFileError, match="the editor added BinData/image2.png, a part the file already has"):
        new_parts(["BinData/image2.png"], ["mimetype"], n1)


def test_a_derived_shape_drops_what_the_editor_took_off():
    # The file's charPr 1 is bold, underlined and 12 pt; the editor's new look is that without bold.
    header = HEADER.replace('<hh:charPr id="1" height="1000"', '<hh:charPr id="1" height="1200"').replace(
        '<hh:bold/><hh:underline type="NONE"', '<hh:bold/><hh:underline type="BOTTOM"')
    n0 = as_rhwp_writes_header(HANGUL_DECLARATION + header)
    shape_1 = re.search(r'<hh:charPr id="1".*?</hh:charPr>', n0).group(0)
    n1 = with_char_pr(n0, shape_1.replace('id="1"', 'id="3"').replace("<hh:bold/>", ""))
    out, maps = merge_header((HANGUL_DECLARATION + header).encode(), n0.encode(), n1.encode())
    new = re.search(rb'<hh:charPr id="3".*?</hh:charPr>', out).group(0)
    assert b"<hh:bold/>" not in new and b'height="1200"' in new and b'type="BOTTOM"' in new
    assert b'shadeColor="none"' in new and maps == {}
    # An itemCnt past any count is not a crash: the list's length is written.
    huge = (HANGUL_DECLARATION + HEADER).replace('<hh:charProperties itemCnt="3">',
                                                 f'<hh:charProperties itemCnt="{"9" * 5000}">')
    n0 = as_rhwp_writes_header(HANGUL_DECLARATION + HEADER)
    out, _ = merge_header(huge.encode(), n0.encode(), with_char_pr(n0, bold(CHAR_PR_0, "7")).encode())
    assert b'<hh:charProperties itemCnt="4">' in out


def test_a_header_parts_relationships_have_their_own_map():
    footer = '<w:p><w:r><w:t>Footer</w:t></w:r></w:p>'
    o = parts_of(word_docx('<w:p><w:r><w:t>Dear reader</w:t></w:r></w:p>', header=footer, footer=footer,
                           media={"a.png": sample_png()}))
    header_rels = "word/_rels/header1.xml.rels"
    o[header_rels] = (f'{WORD_DECLARATION}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                      f'relationships"><Relationship Id="rId1" Type="{RELATIONSHIPS}/image" Target="media/a.png"/>'
                      '</Relationships>').encode()
    n0 = {**o, header_rels: reserialised(o[header_rels], lambda root: root.remove(root[0]))}
    n1 = {**n0, header_rels: reserialised(n0[header_rels], lambda root: root.append(etree.fromstring(
        f'<Relationship xmlns="http://schemas.openxmlformats.org/package/2006/relationships" Id="rId1" '
        f'Type="{RELATIONSHIPS}/image" Target="media/b.png"/>'))), "word/media/b.png": sample_png()}
    changed, maps = merge_docx_tables(o, n0, n1)
    assert maps == {"rId:word/header1.xml": {"rId1": "rId2"}}
    assert b'Id="rId2"' in changed[header_rels] and RELS not in changed


def numbering_part(o: dict[str, bytes]) -> dict[str, bytes]:
    """The editor's output after the owner's first list item in a file without numbering."""
    n1 = dict(o)
    n1["word/numbering.xml"] = (f"{WORD_DECLARATION}<w:numbering {WORD_NAMESPACES}>{NUMBERING}</w:numbering>").encode()
    n1[RELS] = reserialised(o[RELS], lambda root: root.append(etree.fromstring(
        f'<Relationship xmlns="http://schemas.openxmlformats.org/package/2006/relationships" Id="rId9" '
        f'Type="{RELATIONSHIPS}/numbering" Target="numbering.xml"/>')))
    n1["[Content_Types].xml"] = reserialised(o["[Content_Types].xml"], lambda root: root.append(etree.fromstring(
        '<Override xmlns="http://schemas.openxmlformats.org/package/2006/content-types" PartName="/word/numbering.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>')))
    n1[DOCUMENT] = o[DOCUMENT].replace(b"<w:p>", b'<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/>'
                                                 b"</w:numPr></w:pPr>", 1)
    return n1


def test_the_package_takes_only_parts_and_relationships_a_save_makes():
    o = parts_of(word_docx('<w:p><w:r><w:t>Dear reader</w:t></w:r></w:p>'))
    # A first list item in a file without numbering: a new part, its relationship and content type.
    n1 = numbering_part(o)
    changed, maps = merge_docx_tables(o, o, n1)
    added = new_parts(list(o), list(o), n1)
    assert list(added) == ["word/numbering.xml"] and maps == {}
    assert b'Target="numbering.xml"' in changed[RELS]
    assert b'PartName="/word/numbering.xml"' in changed["[Content_Types].xml"]
    assert unresolved({**o, **changed, **added, DOCUMENT: n1[DOCUMENT]}, "docx") == []

    def adding(relationship: str, extra: dict | None = None) -> dict[str, bytes]:
        return {**o, RELS: o[RELS].replace(b"</Relationships>", relationship.encode() + b"</Relationships>"),
                **(extra or {})}

    for relationship, refused in (
            (f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/attachedTemplate" Target="file:///x.dotm" '
             'TargetMode="External"/>', "a kind \\(attachedTemplate\\) html-mcp does not add"),
            (f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/subDocument" Target="x.docx"/>',
             "a kind \\(subDocument\\)"),
            (f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/hyperlink" Target="\\\\server\\share" '
             'TargetMode="External"/>', "an outside address"),
            (f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/image" Target="../../../../etc/passwd"/>',
             "names no part"),
            (f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/image" Target="media/missing.png"/>', "names no part")):
        with pytest.raises(ReceivedFileError, match=f"word/_rels/document.xml.rels: the editor changed relationship "
                                                    f"rId9 to .*{refused}"):
            merge_docx_tables(o, o, adding(relationship))
    linked = adding(f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/hyperlink" Target="https://example.com/a" '
                    'TargetMode="External"/>')
    assert b"https://example.com/a" in merge_docx_tables(o, o, linked)[0][RELS]

    for name, refused in (("../evil.xml", "not a plain path"), ("/abs.xml", "not a plain path"),
                          ("word/../../x.png", "not a plain path"), ("Word/Document.xml", "already has"),
                          ("[content_types].xml", "already has"), ("word/vbaProject.bin", "a macro or program"),
                          ("word/media/run.exe", "a macro or program")):
        with pytest.raises(ReceivedFileError, match=f"the editor added .*, .*{refused}"):
            new_parts(list(o), list(o), {**o, name: b"x"})
    with pytest.raises(ReceivedFileError, match="the editor added word/media/image9.webp with no content type"):
        merge_docx_tables(o, o, {**o, "word/media/image9.webp": b"x"})


def test_an_entry_the_editor_had_before_the_edit_is_not_appended():
    o = parts_of(word_docx('<w:p><w:r><w:t>Dear reader</w:t></w:r></w:p>', styles=STYLES))
    n0 = {**o, "word/styles.xml": o["word/styles.xml"].replace(
        b"</w:styles>", b'<w:style w:type="table" w:default="1" w:styleId="TableNormal"/></w:styles>')}
    n1 = {**n0, "word/styles.xml": n0["word/styles.xml"].replace(
        b"</w:styles>", b'<w:style w:type="character" w:styleId="Strong"/></w:styles>')}
    changed, _ = merge_docx_tables(o, n0, n1)
    assert b"Strong" in changed["word/styles.xml"] and b"TableNormal" not in changed["word/styles.xml"]


def test_a_relationship_names_a_part_of_its_own_kind_and_no_outside_image():
    footer = '<w:p><w:r><w:t>Footer</w:t></w:r></w:p>'
    o = parts_of(word_docx('<w:p><w:r><w:t>Dear reader</w:t></w:r></w:p>', header=footer))

    def adding(relationship: str) -> dict[str, bytes]:
        return {**o, RELS: o[RELS].replace(b"</Relationships>", relationship.encode() + b"</Relationships>")}

    with pytest.raises(ReceivedFileError, match=r"relationship rId9 to document.xml, which is not a header"):
        merge_docx_tables(o, o, adding(f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/header" '
                                       'Target="document.xml"/>'))
    with pytest.raises(ReceivedFileError, match=r"relationship rId9 to http://example.com/a.png, an outside address"):
        merge_docx_tables(o, o, adding(f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/image" '
                                       'Target="http://example.com/a.png" TargetMode="External"/>'))
    header = adding(f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/header" Target="header1.xml"/>')
    assert b'Id="rId9"' in merge_docx_tables(o, o, header)[0][RELS]
