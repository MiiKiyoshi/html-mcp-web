"""Received files for the tests, written in the shapes Word and Hangul write them.

word_docx and hangul_hwpx write each part as a string and the zip with zipfile, never with
python-docx or python-hwpx: each part starts with the XML declaration the program writes and
holds its root on one line, and the entries come in the program's order. Every entry is dated
1980-01-01, so the same arguments give the same bytes.
"""
import io
import re
import zipfile

DATE = (1980, 1, 1, 0, 0, 0)

WORD_DECLARATION = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
WORD_NAMESPACES = (
    'xmlns:wpc="http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:o="urn:schemas-microsoft-com:office:office" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:v="urn:schemas-microsoft-com:vml" '
    'xmlns:wp14="http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:w10="urn:schemas-microsoft-com:office:word" '
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" '
    'xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml" '
    'xmlns:wpg="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup" '
    'xmlns:wpi="http://schemas.microsoft.com/office/word/2010/wordprocessingInk" '
    'xmlns:wne="http://schemas.microsoft.com/office/word/2006/wordml" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'mc:Ignorable="w14 w15 wp14"'
)
#: The section Word writes at the end of a new A4 document's body.
DEFAULT_SECT = (
    '<w:sectPr w:rsidR="00C35F2B"><w:pgSz w:w="11906" w:h="16838"/>'
    '<w:pgMar w:top="1701" w:right="1440" w:bottom="1440" w:left="1440" w:header="851" w:footer="992" w:gutter="0"/>'
    '<w:cols w:space="425"/><w:docGrid w:linePitch="360"/></w:sectPr>'
)
RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MEDIA_TYPES = {
    "png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg", "gif": "image/gif", "bmp": "image/bmp",
    "webp": "image/webp", "emf": "image/x-emf", "wmf": "image/x-wmf", "tif": "image/tiff", "tiff": "image/tiff",
}
WORD_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml"


def _zip(parts: list[tuple[str, bytes, int]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload, method in parts:
            info = zipfile.ZipInfo(name, DATE)
            info.compress_type = method
            archive.writestr(info, payload)
    return _as_office_writes(buffer.getvalue())


def _as_office_writes(data: bytes) -> bytes:
    """The zip with every entry's ZipInfo as Word and pandoc write it, which zipfile cannot:
    no file attributes (external_attr 0) and the UTF-8 name flag (0x800) set, in the local
    header and in the central directory."""
    out = bytearray(data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        at = archive.start_dir
        for info in archive.infolist():
            assert out[at:at + 4] == b"PK\x01\x02" and out[info.header_offset:info.header_offset + 4] == b"PK\x03\x04"
            for flags in (at + 8, info.header_offset + 6):
                out[flags:flags + 2] = (int.from_bytes(out[flags:flags + 2], "little") | 0x800).to_bytes(2, "little")
            out[at + 38:at + 42] = bytes(4)
            at += 46 + sum(int.from_bytes(out[at + k:at + k + 2], "little") for k in (28, 30, 32))
    return bytes(out)


def word_docx(body: str, *, styles: str = "", numbering: str = "", header: str | None = None,
              footer: str | None = None, media: dict[str, bytes] = {}, rels: str = "",
              section: str = DEFAULT_SECT) -> bytes:
    """A .docx as Word writes it: *body* and *section* inside w:body; *styles* and *numbering*
    inside their roots; *header* and *footer* inside word/header1.xml and word/footer1.xml, given
    default references in the section when it names none; *media* under word/media/; *rels* are
    more Relationship elements for word/document.xml (rId1 to rId4 are taken)."""
    def word(root: str, inner: str) -> bytes:
        return f"{WORD_DECLARATION}<{root} {WORD_NAMESPACES}>{inner}</{root}>".encode()

    references = ""
    if header is not None and "w:headerReference" not in section:
        references += '<w:headerReference w:type="default" r:id="rId3"/>'
    if footer is not None and "w:footerReference" not in section:
        references += '<w:footerReference w:type="default" r:id="rId4"/>'
    if references:
        cut = section.index(">") + 1
        section = section[:cut] + references + section[cut:]

    defaults = "".join(
        f'<Default Extension="{extension}" ContentType="{MEDIA_TYPES.get(extension, "application/octet-stream")}"/>'
        for extension in sorted({name.rsplit(".", 1)[-1].lower() for name in media}))
    overrides = [("/word/document.xml", f"{WORD_MAIN}.document.main+xml"),
                 ("/word/styles.xml", f"{WORD_MAIN}.styles+xml")]
    document_rels = [("rId1", "styles", "styles.xml")]
    if numbering:
        overrides.append(("/word/numbering.xml", f"{WORD_MAIN}.numbering+xml"))
        document_rels.append(("rId2", "numbering", "numbering.xml"))
    if header is not None:
        overrides.append(("/word/header1.xml", f"{WORD_MAIN}.header+xml"))
        document_rels.append(("rId3", "header", "header1.xml"))
    if footer is not None:
        overrides.append(("/word/footer1.xml", f"{WORD_MAIN}.footer+xml"))
        document_rels.append(("rId4", "footer", "footer1.xml"))
    overrides += [("/docProps/core.xml", "application/vnd.openxmlformats-package.core-properties+xml"),
                  ("/docProps/app.xml", "application/vnd.openxmlformats-officedocument.extended-properties+xml")]
    content_types = (
        f'{WORD_DECLARATION}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">{defaults}'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(f'<Override PartName="{name}" ContentType="{kind}"/>' for name, kind in overrides)
        + "</Types>")
    package_rels = (
        f'{WORD_DECLARATION}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        f'<Relationship Id="rId1" Type="{RELATIONSHIPS}/officeDocument" Target="word/document.xml"/>'
        "</Relationships>")
    document_rels_xml = (
        f'{WORD_DECLARATION}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(f'<Relationship Id="{rid}" Type="{RELATIONSHIPS}/{kind}" Target="{target}"/>'
                  for rid, kind, target in document_rels)
        + rels + "</Relationships>")
    core = (
        f'{WORD_DECLARATION}<cp:coreProperties '
        'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        '<dc:title></dc:title><dc:creator>tester</dc:creator><cp:lastModifiedBy>tester</cp:lastModifiedBy>'
        '<cp:revision>1</cp:revision>'
        '<dcterms:created xsi:type="dcterms:W3CDTF">2026-12-01T00:00:00Z</dcterms:created>'
        '<dcterms:modified xsi:type="dcterms:W3CDTF">2026-12-01T00:00:00Z</dcterms:modified>'
        "</cp:coreProperties>")
    app = (
        f'{WORD_DECLARATION}<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        "<Template>Normal.dotm</Template><TotalTime>0</TotalTime><Pages>1</Pages>"
        "<Application>Microsoft Office Word</Application><DocSecurity>0</DocSecurity></Properties>")

    deflated = zipfile.ZIP_DEFLATED
    parts = [("[Content_Types].xml", content_types.encode(), deflated),
             ("_rels/.rels", package_rels.encode(), deflated),
             ("word/document.xml", word("w:document", f"<w:body>{body}{section}</w:body>"), deflated),
             ("word/_rels/document.xml.rels", document_rels_xml.encode(), deflated)]
    parts += [(f"word/media/{name}", payload, deflated) for name, payload in media.items()]
    parts.append(("word/styles.xml", word("w:styles", styles), deflated))
    if numbering:
        parts.append(("word/numbering.xml", word("w:numbering", numbering), deflated))
    if header is not None:
        parts.append(("word/header1.xml", word("w:hdr", header), deflated))
    if footer is not None:
        parts.append(("word/footer1.xml", word("w:ftr", footer), deflated))
    parts += [("docProps/core.xml", core.encode(), deflated), ("docProps/app.xml", app.encode(), deflated)]
    return _zip(parts)


HANGUL_DECLARATION = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
HANGUL_NAMESPACES = (
    'xmlns:ha="http://www.hancom.co.kr/hwpml/2011/app" '
    'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
    'xmlns:hp10="http://www.hancom.co.kr/hwpml/2016/paragraph" '
    'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
    'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core" '
    'xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" '
    'xmlns:hhs="http://www.hancom.co.kr/hwpml/2011/history" '
    'xmlns:hm="http://www.hancom.co.kr/hwpml/2011/master-page" '
    'xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf" '
    'xmlns:dc="http://purl.org/dc/elements/1.1/" '
    'xmlns:opf="http://www.idpf.org/2007/opf/" '
    'xmlns:ooxmlchart="http://www.hancom.co.kr/hwpml/2016/ooxmlchart" '
    'xmlns:hwpunitchar="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar" '
    'xmlns:epub="http://www.idpf.org/2007/ops" '
    'xmlns:config="urn:oasis:names:tc:opendocument:xmlns:config:1.0"'
)
_SCRIPTS = ("HANGUL", "LATIN", "HANJA", "JAPANESE", "OTHER", "SYMBOL", "USER")
_EACH = " ".join(f'{script.lower()}="{{0}}"' for script in _SCRIPTS)


def _char_pr(id: int, color: str, bold: bool) -> str:
    return (
        f'<hh:charPr id="{id}" height="1000" textColor="{color}" shadeColor="none" useFontSpace="0" useKerning="0" '
        'symMark="NONE" borderFillIDRef="2">'
        f'<hh:fontRef {_EACH.format(0)}/><hh:ratio {_EACH.format(100)}/><hh:spacing {_EACH.format(0)}/>'
        f'<hh:relSz {_EACH.format(100)}/><hh:offset {_EACH.format(0)}/>'
        + ("<hh:bold/>" if bold else "")
        + '<hh:underline type="NONE" shape="SOLID" color="#000000"/><hh:strikeout shape="NONE" color="#000000"/>'
        '<hh:outline type="NONE"/><hh:shadow type="NONE" color="#C0C0C0" offsetX="10" offsetY="10"/></hh:charPr>')


def _border_fill(id: int, brush: str) -> str:
    return (
        f'<hh:borderFill id="{id}" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0">'
        '<hh:slash type="NONE" Crooked="0" isCounter="0"/><hh:backSlash type="NONE" Crooked="0" isCounter="0"/>'
        '<hh:leftBorder type="NONE" width="0.1 mm" color="#000000"/><hh:rightBorder type="NONE" width="0.1 mm" color="#000000"/>'
        '<hh:topBorder type="NONE" width="0.1 mm" color="#000000"/><hh:bottomBorder type="NONE" width="0.1 mm" color="#000000"/>'
        f'<hh:diagonal type="SOLID" width="0.1 mm" color="#000000"/>{brush}</hh:borderFill>')


_PARA_MARGIN = (
    '<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/><hc:right value="0" unit="HWPUNIT"/>'
    '<hc:prev value="0" unit="HWPUNIT"/><hc:next value="0" unit="HWPUNIT"/></hh:margin>'
    '<hh:lineSpacing type="PERCENT" value="160" unit="HWPUNIT"/>')
_NUMBER_FORMATS = ("DIGIT", "HANGUL_SYLLABLE", "DIGIT", "HANGUL_SYLLABLE", "DIGIT", "HANGUL_SYLLABLE",
                   "CIRCLED_DIGIT", "CIRCLED_HANGUL_SYLLABLE", "HANGUL_JAMO", "ROMAN_SMALL")
_NUMBER_TEXTS = ("^1.", "^2.", "^3)", "^4)", "(^5)", "(^6)", "^7", "^8", "", "")

#: The head python-hwpx's skeleton carries, trimmed to one font face, the three character
#: shapes (0 plain 10 pt, 1 bold, 2 red), one paragraph shape, the style 바탕글 and one
#: numbering, on one line in Hangul's attribute order.
HEADER = (
    f'<hh:head {HANGUL_NAMESPACES} version="1.5" secCnt="1">'
    '<hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1" equation="1"/><hh:refList>'
    '<hh:fontfaces itemCnt="7">'
    + "".join(
        f'<hh:fontface lang="{script}" fontCnt="1"><hh:font id="0" face="함초롬바탕" type="TTF" isEmbedded="0">'
        '<hh:typeInfo familyType="FCAT_GOTHIC" weight="6" proportion="4" contrast="0" strokeVariation="1" armStyle="1" '
        'letterform="1" midline="1" xHeight="1"/></hh:font></hh:fontface>' for script in _SCRIPTS)
    + '</hh:fontfaces><hh:borderFills itemCnt="2">'
    + _border_fill(1, "")
    + _border_fill(2, '<hc:fillBrush><hc:winBrush faceColor="none" hatchColor="#999999" alpha="0"/></hc:fillBrush>')
    + '</hh:borderFills><hh:charProperties itemCnt="3">'
    + _char_pr(0, "#000000", False) + _char_pr(1, "#000000", True) + _char_pr(2, "#FF0000", False)
    + '</hh:charProperties><hh:tabProperties itemCnt="1"><hh:tabPr id="0" autoTabLeft="0" autoTabRight="0"/></hh:tabProperties>'
    '<hh:numberings itemCnt="1"><hh:numbering id="1" start="0">'
    + "".join(
        f'<hh:paraHead start="1" level="{level}" align="LEFT" useInstWidth="1" autoIndent="1" widthAdjust="0" '
        f'textOffsetType="PERCENT" textOffset="50" numFormat="{number_format}" charPrIDRef="4294967295" '
        f'checkable="{1 if level in (7, 8, 10) else 0}"' + (f">{text}</hh:paraHead>" if text else "/>")
        for level, (number_format, text) in enumerate(zip(_NUMBER_FORMATS, _NUMBER_TEXTS), start=1))
    + '</hh:numbering></hh:numberings><hh:paraProperties itemCnt="1">'
    '<hh:paraPr id="0" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" checked="0" textDir="LTR">'
    '<hh:align horizontal="JUSTIFY" vertical="BASELINE"/><hh:heading type="NONE" idRef="0" level="0"/>'
    '<hh:breakSetting breakLatinWord="KEEP_WORD" breakNonLatinWord="BREAK_WORD" widowOrphan="0" keepWithNext="0" '
    'keepLines="0" pageBreakBefore="0" lineWrap="BREAK"/><hh:autoSpacing eAsianEng="0" eAsianNum="0"/>'
    f'<hp:switch><hp:case hp:required-namespace="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar">{_PARA_MARGIN}</hp:case>'
    f'<hp:default>{_PARA_MARGIN}</hp:default></hp:switch>'
    '<hh:border borderFillIDRef="2" offsetLeft="0" offsetRight="0" offsetTop="0" offsetBottom="0" connect="0" ignoreMargin="0"/>'
    '</hh:paraPr></hh:paraProperties><hh:styles itemCnt="1">'
    '<hh:style id="0" type="PARA" name="바탕글" engName="Normal" paraPrIDRef="0" charPrIDRef="0" nextStyleIDRef="0" '
    'langID="1042" lockForm="0"/></hh:styles></hh:refList>'
    '<hh:compatibleDocument targetProgram="HWP201X"><hh:layoutCompatibility/></hh:compatibleDocument>'
    '<hh:docOption><hh:linkinfo path="" pageInherit="0" footnoteInherit="0"/></hh:docOption>'
    '<hh:trackchageConfig flags="56"/></hh:head>'
)

_NOTE_SHAPE = (
    '<hp:noteSpacing betweenNotes="{between}" belowLine="567" aboveLine="850"/>'
    '<hp:numbering type="CONTINUOUS" newNum="1"/><hp:placement place="{place}" beneathText="0"/>')
#: The section settings Hangul puts in the first run of a section, on A4 with Hangul's
#: default margins; the run holds it before its hp:ctrl with the hp:colPr.
SECT_PR = (
    '<hp:secPr id="" textDirection="HORIZONTAL" spaceColumns="1134" tabStop="8000" tabStopVal="4000" '
    'tabStopUnit="HWPUNIT" outlineShapeIDRef="1" memoShapeIDRef="0" textVerticalWidthHead="0" masterPageCnt="0">'
    '<hp:grid lineGrid="0" charGrid="0" wonggojiFormat="0"/>'
    '<hp:startNum pageStartsOn="BOTH" page="0" pic="0" tbl="0" equation="0"/>'
    '<hp:visibility hideFirstHeader="0" hideFirstFooter="0" hideFirstMasterPage="0" border="SHOW_ALL" fill="SHOW_ALL" '
    'hideFirstPageNum="0" hideFirstEmptyLine="0" showLineNumber="0"/>'
    '<hp:lineNumberShape restartType="0" countBy="0" distance="0" startNumber="0"/>'
    '<hp:pagePr landscape="WIDELY" width="59528" height="84189" gutterType="LEFT_ONLY">'
    '<hp:margin header="4252" footer="4252" gutter="0" left="8504" right="8504" top="5668" bottom="4252"/></hp:pagePr>'
    '<hp:footNotePr><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/>'
    '<hp:noteLine length="-1" type="SOLID" width="0.12 mm" color="#000000"/>'
    + _NOTE_SHAPE.format(between=283, place="EACH_COLUMN") + '</hp:footNotePr>'
    '<hp:endNotePr><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/>'
    '<hp:noteLine length="14692344" type="SOLID" width="0.12 mm" color="#000000"/>'
    + _NOTE_SHAPE.format(between=0, place="END_OF_DOCUMENT") + '</hp:endNotePr>'
    + "".join(
        f'<hp:pageBorderFill type="{side}" borderFillIDRef="1" textBorder="PAPER" headerInside="0" footerInside="0" '
        'fillArea="PAPER"><hp:offset left="1417" right="1417" top="1417" bottom="1417"/></hp:pageBorderFill>'
        for side in ("BOTH", "EVEN", "ODD"))
    + "</hp:secPr>"
)
_PKG = "http://www.hancom.co.kr/hwpml/2016/meta/pkg#"


def hangul_hwpx(section: str, *, header: str = HEADER, media: dict[str, bytes] = {},
                sections: list[str] | None = None) -> bytes:
    """An .hwpx as Hangul writes it: *section* inside Contents/section0.xml's hs:sec, each of
    *sections* in section1.xml on, *header* as Contents/header.xml and *media* under BinData/."""
    bodies = [section, *(sections or [])]
    names = [f"Contents/section{index}.xml" for index in range(len(bodies))]
    header = header.replace('secCnt="1"', f'secCnt="{len(bodies)}"', 1)

    def part(text: str) -> bytes:
        return f"{HANGUL_DECLARATION}{text}".encode()

    version = (
        '<hv:HCFVersion xmlns:hv="http://www.hancom.co.kr/hwpml/2011/version" tagetApplication="WORDPROCESSOR" '
        'major="5" minor="1" micro="1" buildNumber="0" os="1" xmlVersion="1.5" application="Hancom Office Hangul" '
        'appVersion="13, 0, 0, 1408 WIN32LEWindows_10"/>')
    settings = (
        '<ha:HWPApplicationSetting xmlns:ha="http://www.hancom.co.kr/hwpml/2011/app" '
        'xmlns:config="urn:oasis:names:tc:opendocument:xmlns:config:1.0">'
        '<ha:CaretPosition listIDRef="0" paraIDRef="0" pos="0"/></ha:HWPApplicationSetting>')
    described = ["Contents/header.xml", *names]
    rdf = (
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        + "".join(
            f'<rdf:Description rdf:about=""><ns0:hasPart xmlns:ns0="{_PKG}" rdf:resource="{name}"/></rdf:Description>'
            f'<rdf:Description rdf:about="{name}"><rdf:type rdf:resource="{_PKG}'
            f'{"HeaderFile" if name.endswith("header.xml") else "SectionFile"}"/></rdf:Description>'
            for name in described)
        + f'<rdf:Description rdf:about=""><rdf:type rdf:resource="{_PKG}Document"/></rdf:Description></rdf:RDF>')
    items = (
        '<opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>'
        + "".join(f'<opf:item id="section{index}" href="{name}" media-type="application/xml"/>'
                  for index, name in enumerate(names))
        + "".join(f'<opf:item id="{name.rsplit(".", 1)[0]}" href="BinData/{name}" '
                  f'media-type="{MEDIA_TYPES.get(name.rsplit(".", 1)[-1].lower(), "application/octet-stream")}" '
                  'isEmbeded="1"/>' for name in media)
        + '<opf:item id="settings" href="settings.xml" media-type="application/xml"/>')
    spine = '<opf:itemref idref="header" linear="yes"/>' + "".join(
        f'<opf:itemref idref="section{index}" linear="yes"/>' for index in range(len(bodies)))
    content = (
        f'<opf:package {HANGUL_NAMESPACES} version="" unique-identifier="" id="">'
        '<opf:metadata><opf:title/><opf:language>ko</opf:language>'
        '<opf:meta name="creator" content="text">tester</opf:meta>'
        '<opf:meta name="CreatedDate" content="text">2026-12-01T00:00:00Z</opf:meta></opf:metadata>'
        f'<opf:manifest>{items}</opf:manifest><opf:spine>{spine}</opf:spine></opf:package>')
    container = (
        '<ocf:container xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf"><ocf:rootfiles>'
        '<ocf:rootfile full-path="Contents/content.hpf" media-type="application/hwpml-package+xml"/>'
        '<ocf:rootfile full-path="Preview/PrvText.txt" media-type="text/plain"/>'
        '<ocf:rootfile full-path="META-INF/container.rdf" media-type="application/rdf+xml"/>'
        "</ocf:rootfiles></ocf:container>")
    manifest = '<odf:manifest xmlns:odf="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>'

    deflated, stored = zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED
    parts = [("mimetype", b"application/hwp+zip", stored),
             ("version.xml", part(version), deflated),
             ("Contents/header.xml", part(header), deflated)]
    parts += [(name, part(f"<hs:sec {HANGUL_NAMESPACES}>{body}</hs:sec>"), deflated)
              for name, body in zip(names, bodies)]
    parts += [("Preview/PrvText.txt", b"\r\n", deflated),
              ("settings.xml", part(settings), deflated),
              ("META-INF/container.rdf", part(rdf), deflated),
              ("Contents/content.hpf", part(content), deflated),
              ("META-INF/container.xml", part(container), deflated),
              ("META-INF/manifest.xml", part(manifest), deflated)]
    parts += [(f"BinData/{name}", payload, stored) for name, payload in media.items()]
    return _zip(parts)


def peak_mib() -> int:
    """This process's peak resident memory in MiB, or -1 where it cannot be read. Linux gives it as
    VmHWM, which starts again at exec; ru_maxrss there counts the parent's memory before exec too,
    so a probe started by a large pytest worker would report the worker's. Without /proc it is
    ru_maxrss, in bytes on macOS (in KiB elsewhere), and Windows has no resource module."""
    try:
        with open("/proc/self/status", encoding="ascii", errors="replace") as status:
            for line in status:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    try:
        import resource
    except ImportError:
        return -1
    import sys

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // (1024 * 1024 if sys.platform == "darwin" else 1024)


def assert_peak_under(peak: str, bound: int, message: str) -> None:
    """The probe's peak (peak_mib, printed) under *bound* MiB; the check skipped where the peak
    cannot be read. Called after the probe's other checks, which run on every system."""
    import pytest

    if int(peak) < 0:
        pytest.skip("Windows has no ru_maxrss: the peak memory is checked on Linux and macOS")
    assert int(peak) < bound, message


def entries(data: bytes) -> dict[str, tuple[zipfile.ZipInfo, bytes]]:
    """Each entry of a zip by name: its ZipInfo and its uncompressed bytes."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {info.filename: (info, archive.read(info)) for info in archive.infolist()}


def zip_report(a: bytes, b: bytes) -> dict:
    """How the zip *b* differs from *a*, part by part, as the editor spike's diffzip.py measured
    it: the names whose bytes are the same and those that changed (in *a*'s order), those *b*
    added and *a*'s it lacks, the changed lines of each changed part (the bytes split at "><",
    diffed without context; None for a part that is not UTF-8), and whether the names both hold
    come in the same order."""
    import difflib

    def lines(data: bytes) -> list[str] | None:
        try:
            return data.decode("utf-8").replace("><", ">\n<").splitlines()
        except UnicodeDecodeError:
            return None

    before, after = entries(a), entries(b)
    same = [name for name in before if name in after and before[name][1] == after[name][1]]
    changed = [name for name in before if name in after and before[name][1] != after[name][1]]
    counted = {}
    for name in changed:
        old, new = lines(before[name][1]), lines(after[name][1])
        counted[name] = None if old is None or new is None else sum(
            1 for line in difflib.unified_diff(old, new, n=0, lineterm="")
            if line[:1] in "+-" and not line.startswith(("+++", "---")))
    return {"same": same, "changed": changed, "added": [name for name in after if name not in before],
            "removed": [name for name in before if name not in after], "lines": counted,
            "order_kept": [name for name in before if name in after] == [name for name in after if name in before]}


def changed_blocks(a: bytes, b: bytes, part: str, fmt: str) -> list[int]:
    """The top-level blocks of *part* (w:body's children in Word, the section's in Hangul) that
    differ between the zips *a* and *b*, compared by canon.canonical as the spike's blockdiff.py
    compared them: the blocks are aligned, and each block of an unequal range counts once (the
    longer side's length), numbered from the range's start in *b*."""
    import difflib

    from lxml import etree

    from html_mcp_web.received.canon import canonical
    from html_mcp_web.received.docx_import import W

    def blocks(data: bytes) -> list[bytes]:
        root = etree.fromstring(entries(data)[part][1])
        holder = root.find(f"{{{W}}}body") if fmt == "docx" else root
        return [canonical(block, fmt) for block in holder if isinstance(block.tag, str)]

    matcher = difflib.SequenceMatcher(None, blocks(a), blocks(b), autojunk=False)
    return [j1 + k for op, i1, i2, j1, j2 in matcher.get_opcodes() if op != "equal"
            for k in range(max(i2 - i1, j2 - j1))]


# The received files the native editors are probed and tested on, part for part the files the
# owner checked: word_sample and hangul_sample are the received files of PR 3's Word and Hangul
# samples, and hard_docx and hard_hwpx the editor spike's 23-page Korean report (3-level
# numbering, a 91-row table spanning pages with a repeated header, a horizontal and a vertical
# merge, a header, and a PAGE field in the footer).

def sample_png() -> bytes:
    """A 60 x 30 red PNG, chunk by chunk, with the filters an image library picks for it."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    width, height = 60, 30
    first = b"\x01" + bytes((200, 30, 30)) + bytes(3 * width - 3)
    rows = first + (b"\x02" + bytes(3 * width)) * (height - 1)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


_SAMPLE_STYLES = (
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
    '<w:basedOn w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Numbered"><w:name w:val="Numbered"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:numPr><w:numId w:val="2"/></w:numPr></w:pPr></w:style>')
_SAMPLE_NUMBERING = (
    '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
    '<w:lvlText w:val="%1."/><w:lvlJc w:val="left"/></w:lvl></w:abstractNum>'
    '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num><w:num w:numId="2"><w:abstractNumId w:val="0"/></w:num>')
_LISTED = '<w:pPr><w:pStyle w:val="ListParagraph"/><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>'
_KIM = 'w:author="Kim" w:date="2026-12-01T00:00:00Z"'


def _form_field(name: str, kind: str, data: str, result: str = "") -> str:
    """A legacy form field: its begin with *data* in w:ffData, its instruction, and *result*
    between separate and end when it has one."""
    begin = (f'<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="{name}"/><w:enabled/>'
             f'<w:calcOnExit w:val="0"/>{data}</w:ffData></w:fldChar></w:r>'
             f'<w:r><w:instrText xml:space="preserve"> {kind} </w:instrText></w:r>')
    if result:
        begin += f'<w:r><w:fldChar w:fldCharType="separate"/></w:r>{result}'
    return begin + '<w:r><w:fldChar w:fldCharType="end"/></w:r>'


def _merged_cell(text: str, para_id: str, merge: str = "") -> str:
    return (f'<w:tc><w:tcPr><w:tcW w:w="4000" w:type="dxa"/>{merge}</w:tcPr>'
            f'<w:p w14:paraId="{para_id}"><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>')


def word_sample() -> bytes:
    """PR 3's Word sample: a letter with a bold word, a centred and two numbered paragraphs, a
    bookmark, Kim's tracked insertion and deletion, struck and highlighted words, content controls
    (text 성명, drop-down 반, date 날짜, check box 동의, placeholder 이름), legacy form fields
    (FORMTEXT Year, FORMCHECKBOX Check, FORMDROPDOWN Pick), a table whose cell C spans two rows,
    a picture, a header 'Letterhead text' and a footer 'Footer note'."""
    controls = (
        '<w:r><w:t xml:space="preserve">Name: </w:t></w:r>'
        '<w:sdt><w:sdtPr><w:alias w:val="성명"/><w:text/></w:sdtPr><w:sdtContent>'
        '<w:r><w:rPr><w:b/></w:rPr><w:t>홍길동</w:t></w:r></w:sdtContent></w:sdt>'
        '<w:r><w:t xml:space="preserve"> Class: </w:t></w:r>'
        '<w:sdt><w:sdtPr><w:alias w:val="반"/><w:dropDownList w:lastValue="b">'
        '<w:listItem w:displayText="가" w:value="a"/><w:listItem w:displayText="나" w:value="b"/>'
        '<w:listItem w:displayText="다" w:value="c"/></w:dropDownList></w:sdtPr>'
        '<w:sdtContent><w:r><w:t>나</w:t></w:r></w:sdtContent></w:sdt>'
        '<w:sdt><w:sdtPr><w:alias w:val="날짜"/><w:date w:fullDate="2026-12-01T00:00:00Z">'
        '<w:dateFormat w:val="yyyy년 M월 d일"/><w:lid w:val="ko-KR"/></w:date></w:sdtPr>'
        '<w:sdtContent><w:r><w:t>2026년 12월 1일</w:t></w:r></w:sdtContent></w:sdt>'
        '<w:sdt><w:sdtPr><w:alias w:val="동의"/><w14:checkbox><w14:checked w14:val="0"/>'
        '<w14:checkedState w14:val="2612" w14:font="MS Gothic"/><w14:uncheckedState w14:val="2610" w14:font="MS Gothic"/>'
        '</w14:checkbox></w:sdtPr><w:sdtContent><w:r><w:rPr><w:rFonts w:ascii="MS Gothic" w:hAnsi="MS Gothic"/></w:rPr>'
        '<w:t>☐</w:t></w:r></w:sdtContent></w:sdt>'
        '<w:sdt><w:sdtPr><w:tag w:val="이름"/><w:placeholder><w:docPart w:val="X"/></w:placeholder><w:showingPlcHdr/>'
        '</w:sdtPr><w:sdtContent><w:r><w:rPr><w:rStyle w:val="PlaceholderText"/><w:i/></w:rPr>'
        '<w:t>이름을 입력하세요</w:t></w:r></w:sdtContent></w:sdt>')
    fields = (
        _form_field("Year", "FORMTEXT", '<w:textInput><w:maxLength w:val="4"/></w:textInput>',
                    '<w:r><w:rPr><w:noProof/></w:rPr><w:t>2026</w:t></w:r>')
        + '<w:r><w:t xml:space="preserve"> </w:t></w:r>'
        + _form_field("Check", "FORMCHECKBOX", '<w:checkBox><w:sizeAuto/><w:default w:val="0"/></w:checkBox>')
        + _form_field("Pick", "FORMDROPDOWN",
                      '<w:ddList><w:listEntry w:val="가"/><w:listEntry w:val="나"/><w:listEntry w:val="다"/></w:ddList>')
        + '<w:r><w:t xml:space="preserve"> kept</w:t></w:r>')
    row = '<w:tr w:rsidR="00AA0001">{}</w:tr>'.format
    table = (
        '<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/></w:tblPr>'
        '<w:tblGrid><w:gridCol w:w="4000"/><w:gridCol w:w="4000"/></w:tblGrid>'
        + row(_merged_cell("A", "50000000") + _merged_cell("B", "50100000"))
        + row(_merged_cell("C", "51000000", '<w:vMerge w:val="restart"/>') + _merged_cell("D", "51100000"))
        + row(_merged_cell("", "52000000", "<w:vMerge/>") + _merged_cell("F", "52100000"))
        + "</w:tbl>")
    picture = (
        '<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="914400" cy="457200"/>'
        '<wp:docPr id="1" name="Picture 1"/><a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:nvPicPr><pic:cNvPr id="1" name="a.png"/><pic:cNvPicPr/></pic:nvPicPr>'
        '<pic:blipFill><a:blip r:embed="rId10"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr/></pic:pic>'
        '</a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')
    body = (
        '<w:p><w:r><w:t>Quarterly letter</w:t></w:r></w:p>'
        '<w:p><w:r><w:t xml:space="preserve">Dear reader, this paragraph has a </w:t></w:r>'
        '<w:r><w:rPr><w:b/></w:rPr><w:t>bold</w:t></w:r>'
        '<w:r><w:t xml:space="preserve"> word and a plain ending.</w:t></w:r></w:p>'
        '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:t>A centred paragraph about the budget.</w:t></w:r></w:p>'
        f'<w:p>{_LISTED}<w:r><w:t>First numbered item</w:t></w:r></w:p>'
        f'<w:p>{_LISTED}<w:r><w:t>Second numbered item</w:t></w:r></w:p>'
        '<w:p><w:r><w:t xml:space="preserve">Before </w:t></w:r><w:bookmarkStart w:id="0" w:name="mark"/>'
        '<w:r><w:t>bookmarked text</w:t></w:r><w:bookmarkEnd w:id="0"/>'
        '<w:r><w:t xml:space="preserve"> after.</w:t></w:r></w:p>'
        '<w:p><w:r><w:t xml:space="preserve">Review: </w:t></w:r>'
        f'<w:ins w:id="1" {_KIM}><w:r><w:t>inserted by Kim</w:t></w:r></w:ins>'
        f'<w:del w:id="2" {_KIM}><w:r><w:delText xml:space="preserve"> deleted by Kim</w:delText></w:r></w:del></w:p>'
        '<w:p><w:r><w:rPr><w:strike/></w:rPr><w:t>struck words</w:t></w:r><w:r><w:t xml:space="preserve"> and </w:t></w:r>'
        '<w:r><w:rPr><w:highlight w:val="yellow"/></w:rPr><w:t>highlighted words</w:t></w:r></w:p>'
        f'<w:p>{controls}</w:p><w:p>{fields}</w:p>'
        '<w:p><w:r><w:t>Table with a merged cell:</w:t></w:r></w:p>'
        + table
        + f'<w:p><w:r><w:t xml:space="preserve">A picture: </w:t></w:r>{picture}</w:p>'
        '<w:p><w:r><w:t>Closing paragraph of the letter.</w:t></w:r></w:p>')
    return word_docx(
        body, styles=_SAMPLE_STYLES, numbering=_SAMPLE_NUMBERING,
        header="<w:p><w:r><w:t>Letterhead text</w:t></w:r></w:p>",
        footer='<w:p><w:pPr><w:jc w:val="right"/></w:pPr><w:r><w:t>Footer note</w:t></w:r></w:p>',
        media={"a.png": sample_png()},
        rels=f'<Relationship Id="rId10" Type="{RELATIONSHIPS}/image" Target="media/a.png"/>')


#: The line cache Hangul writes for a one-line paragraph on A4.
_LINESEG = (
    '<hp:linesegarray><hp:lineseg textpos="0" vertpos="0" vertsize="1000" textheight="1000" baseline="850" '
    'spacing="600" horzpos="0" horzsize="42520" flags="393216"/></hp:linesegarray>')
_SUB_LIST = (
    '<hp:subList id="" textDirection="HORIZONTAL" lineWrap="BREAK" vertAlign="TOP" linkListIDRef="0" '
    'linkListNextIDRef="0" textWidth="0" textHeight="0" hasTextRef="0" hasNumRef="0">')


def _sample_p(id: int, runs: str) -> str:
    return (f'<hp:p id="{id}" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
            f'{runs}{_LINESEG}</hp:p>')


def _sample_run(inner: str, char: str = "0") -> str:
    return f'<hp:run charPrIDRef="{char}">{inner}</hp:run>'


def _sample_cell(text: str, id: int, col: int, row: int, span: int = 1) -> str:
    return ('<hp:tc name="" header="0" hasMargin="0" protect="0" editable="0" dirty="0" borderFillIDRef="1">'
            + _SUB_LIST + _sample_p(id, _sample_run(f"<hp:t>{text}</hp:t>")) + '</hp:subList>'
            f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{span}" rowSpan="1"/>'
            '<hp:cellSz width="1000" height="1000"/><hp:cellMargin left="510" right="510" top="141" bottom="141"/></hp:tc>')


def hangul_sample() -> bytes:
    """PR 3's Hangul sample: a title paragraph holding the section settings, a header '머리말 글'
    and a footer '꼬리말 글'; a paragraph with a bold word; '둘째 문단: 예산 검토'; the empty
    누름틀 성명 showing its guide '이름을 쓰세요'; the check box 동의; a 3 x 3 table whose second
    row has a cell spanning two columns and whose last row reads 주소, 서울, 끝; a picture; a
    paragraph with footnote 1; and '마지막 문단입니다.'."""
    title = _sample_run(
        SECT_PR + '<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/></hp:ctrl>'
        f'<hp:ctrl><hp:header id="1" applyPageType="BOTH">{_SUB_LIST}'
        + _sample_p(20, _sample_run("<hp:t>머리말 글</hp:t>")) + '</hp:subList></hp:header></hp:ctrl>'
        f'<hp:ctrl><hp:footer id="1" applyPageType="BOTH">{_SUB_LIST}'
        + _sample_p(21, _sample_run("<hp:t>꼬리말 글</hp:t>")) + '</hp:subList></hp:footer></hp:ctrl>'
        "<hp:t>공문 제목</hp:t>")
    # The 누름틀 run is written with single quotes, as PR 3's tests write it.
    prompt = (
        "<hp:run charPrIDRef='0'><hp:t>성명: </hp:t><hp:ctrl><hp:fieldBegin id=\"7\" type=\"CLICK_HERE\" name=\"성명\" "
        'editable="1" dirty="0" zorder="-1" fieldid="627272811"><hp:parameters cnt="3" name="">'
        '<hp:integerParam name="Prop">9</hp:integerParam>'
        '<hp:stringParam name="Command">Clickhere:set:0:Direction:wstring:0:</hp:stringParam>'
        '<hp:stringParam name="Direction">이름을 쓰세요</hp:stringParam></hp:parameters></hp:fieldBegin></hp:ctrl>'
        '<hp:t>이름을 쓰세요</hp:t><hp:ctrl><hp:fieldEnd beginIDRef="7" fieldid="627272811"/></hp:ctrl>'
        "<hp:t> (인)</hp:t></hp:run>")
    box = _sample_run(
        '<hp:checkBtn caption="동의" value="UNCHECKED" name="agree" foreColor="#000000" backColor="#FFFFFF" '
        'groupName="" tabStop="1" editable="1" tabOrder="1" enabled="1" borderTypeIDRef="0" drawFrame="1" '
        'printable="1" command="" triState="0" backStyle="TRANSPARENT">'
        '<hp:formCharPr charPrIDRef="0" followContext="0" autoSz="0" wordWrap="0"/></hp:checkBtn><hp:t> 동의합니다</hp:t>')
    rows = [[("이름", 100, 0, 1), ("김철수", 101, 1, 1), ("나이", 102, 2, 1)],
            [("가로로 합친 칸", 150, 0, 2), ("41", 151, 2, 1)],
            [("주소", 120, 0, 1), ("서울", 121, 1, 1), ("끝", 122, 2, 1)]]
    table = _sample_run(
        '<hp:tbl id="1" zOrder="0" numberingType="TABLE" textWrap="TOP_AND_BOTTOM" textFlow="BOTH_SIDES" lock="0" '
        'dropcapstyle="None" pageBreak="CELL" repeatHeader="1" rowCnt="3" colCnt="3" cellSpacing="0" borderFillIDRef="1" '
        'noAdjust="0"><hp:sz width="42520" widthRelTo="ABSOLUTE" height="2000" heightRelTo="ABSOLUTE" protect="0"/>'
        '<hp:pos treatAsChar="0" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" '
        'vertRelTo="PARA" horzRelTo="COLUMN" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
        '<hp:outMargin left="283" right="283" top="283" bottom="283"/><hp:inMargin left="510" right="510" top="141" bottom="141"/>'
        + "".join("<hp:tr>" + "".join(_sample_cell(text, id, col, number, span) for text, id, col, span in cells) + "</hp:tr>"
                  for number, cells in enumerate(rows))
        + "</hp:tbl>")
    identity = 'e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"'
    picture = _sample_run(
        '<hp:t>그림: </hp:t><hp:pic id="5" zOrder="1" numberingType="PICTURE" textWrap="TOP_AND_BOTTOM" '
        'textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" href="" groupLevel="0" instid="5" reverse="0">'
        '<hp:offset x="0" y="0"/><hp:orgSz width="7200" height="3600"/><hp:curSz width="7200" height="3600"/>'
        '<hp:flip horizontal="0" vertical="0"/><hp:rotationInfo angle="0" centerX="0" centerY="0" rotateimage="1"/>'
        f'<hp:renderingInfo><hc:transMatrix {identity}/><hc:scaMatrix {identity}/><hc:rotMatrix {identity}/></hp:renderingInfo>'
        '<hp:imgRect><hc:pt0 x="0" y="0"/><hc:pt1 x="7200" y="0"/><hc:pt2 x="7200" y="3600"/><hc:pt3 x="0" y="3600"/></hp:imgRect>'
        '<hp:imgClip left="0" right="7200" top="0" bottom="3600"/><hp:inMargin left="0" right="0" top="0" bottom="0"/>'
        '<hp:imgDim dimwidth="7200" dimheight="3600"/>'
        '<hc:img binaryItemIDRef="image1" bright="0" contrast="0" effect="REAL_PIC" alpha="0"/>'
        '<hp:sz width="7200" widthRelTo="ABSOLUTE" height="3600" heightRelTo="ABSOLUTE" protect="0"/>'
        '<hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" vertRelTo="PARA" '
        'horzRelTo="COLUMN" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/></hp:pic>')
    note = _sample_run(
        '<hp:t>각주가 있는 문단</hp:t><hp:ctrl><hp:footNote number="1" suffixChar="41" instId="1">' + _SUB_LIST
        + _sample_p(0, _sample_run(
            '<hp:ctrl><hp:autoNum num="1" numType="PAGE"><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" '
            'suffixChar="" supscript="0"/></hp:autoNum></hp:ctrl><hp:t>각주 글</hp:t>'))
        + "</hp:subList></hp:footNote></hp:ctrl>")
    section = (
        _sample_p(1, title)
        + _sample_p(2, _sample_run("<hp:t>본문 첫째 문단입니다. </hp:t>") + _sample_run("<hp:t>굵은</hp:t>", "1")
                    + _sample_run("<hp:t> 글자가 섞여 있습니다.</hp:t>"))
        + _sample_p(3, _sample_run("<hp:t>둘째 문단: 예산 검토</hp:t>"))
        + _sample_p(4, prompt) + _sample_p(5, box) + _sample_p(6, table) + _sample_p(7, picture) + _sample_p(8, note)
        + _sample_p(9, _sample_run("<hp:t>마지막 문단입니다.</hp:t>")))
    return hangul_hwpx(section, media={"image1.png": sample_png()})


def tracked_hwpx(hide: int = 0) -> bytes:
    """hangul_sample() with three tracked changes in its second paragraph, in the marks Hangul's
    format has for them: '지운말' struck out (not shown at all when *hide* is 1), '넣은말' put in
    its place and ' 덧붙인 말' added at the end."""
    changes = "".join(f'<hh:trackChange type="{kind}" date="2026-12-20T09:0{id}:00Z" authorID="1" '
                      f'hide="{hidden}" id="{id}"/>'
                      for id, kind, hidden in ((1, "Delete", hide), (2, "Insert", 0), (3, "Insert", 0)))
    lists = (f'<hh:trackChanges itemCnt="3">{changes}</hh:trackChanges><hh:trackChangeAuthors itemCnt="1">'
             '<hh:trackChangeAuthor name="김검토" mark="1" color="#FF0000" id="1"/></hh:trackChangeAuthors></hh:refList>')
    edits = {"Contents/header.xml": [("</hh:refList>", lists)], "Contents/section0.xml": [
        ("본문 첫째", '본문 <hp:deleteBegin Id="1" TcId="1"/>지운말<hp:deleteEnd Id="1" TcId="1"/>'
                      '<hp:insertBegin Id="2" TcId="2"/>넣은말<hp:insertEnd Id="2" TcId="2"/>첫째'),
        ("섞여 있습니다.", '섞여 있습니다.<hp:insertBegin Id="3" TcId="3"/> 덧붙인 말<hp:insertEnd Id="3" TcId="3"/>')]}
    parts = []
    for name, (info, data) in entries(hangul_sample()).items():
        for old, text in edits.get(name, ()):
            data = data.replace(old.encode(), text.encode(), 1)
        parts.append((name, data, info.compress_type))
    return _zip(parts)


def _escaped(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_REPORT_TITLE = "2026년도 지역혁신 연구사업 추진 실적 보고"
_REPORT_HEADER = "지역혁신 연구사업 실적 보고서"
_REPORT_TABLE = "표 1. 세부 과제별 예산 집행 현황 (여러 쪽에 걸침)"
_REPORT_HEADS = ["사업 개요", "추진 경과", "예산 집행 현황", "성과 지표", "향후 계획", "건의 사항"]
_REPORT_COLUMNS = ["구분", "과제명", "집행액(천원)", "비고"]
_REPORT_SENTENCE = ("본 사업은 지역 연구 기반을 강화하고 산학 협력 성과를 높이기 위하여 추진하며, "
                    "세부 과제별 예산 집행 현황과 향후 계획을 다음과 같이 보고합니다. ")


def _report_rows(rows: int = 90):
    """Each of the table's body rows: its number, task, amount and remark."""
    for i in range(1, rows + 1):
        yield i, f"세부 과제 {i}: 연구 장비 구축", f"{i * 1250:,}", "정상 집행" if i % 3 else "이월"


def _report_outline():
    """The report's body after its title, as (kind, text): kind is "head", "item", "sub",
    "text", "table title" or "table"."""
    for number, head in enumerate(_REPORT_HEADS):
        yield "head", head
        for item in range(3):
            yield "item", f"세부 항목 {item + 1}"
            for sub in range(2):
                yield "sub", f"하위 내용 {sub + 1}: " + _REPORT_SENTENCE * 2
            for _ in range(5):
                yield "text", _REPORT_SENTENCE * 4
        if number == 2:
            yield "table title", _REPORT_TABLE
            yield "table", ""


def hard_docx() -> bytes:
    """The spike's hard Word file: a 23-page Korean report (gen/make_samples.py)."""
    def paragraph(text: str, level: int | None = None, style: str | None = None, bold: bool = False) -> str:
        properties = ""
        if style or level is not None:
            properties = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "")
            if level is not None:
                properties += f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="1"/></w:numPr>'
            properties += "</w:pPr>"
        look = "<w:rPr><w:b/></w:rPr>" if bold else ""
        return f'<w:p>{properties}<w:r>{look}<w:t xml:space="preserve">{_escaped(text)}</w:t></w:r></w:p>'

    def cell(text: str, width: int, extra: str = "") -> str:
        return (f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{extra}</w:tcPr>'
                f'<w:p><w:r><w:t xml:space="preserve">{_escaped(text)}</w:t></w:r></w:p></w:tc>')

    widths = [1800, 3000, 2200, 2000]
    borders = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
                      for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    table = [f'<w:tbl><w:tblPr><w:tblW w:w="9000" w:type="dxa"/><w:tblBorders>{borders}</w:tblBorders></w:tblPr>'
             "<w:tblGrid>" + "".join(f'<w:gridCol w:w="{width}"/>' for width in widths) + "</w:tblGrid>",
             "<w:tr><w:trPr><w:tblHeader/></w:trPr>"
             + "".join(cell(text, width) for text, width in zip(_REPORT_COLUMNS, widths)) + "</w:tr>"]
    for i, task, amount, remark in _report_rows():
        if i == 5:  # a horizontal merge
            table.append("<w:tr>" + cell("5", widths[0]) + cell("가로 병합 칸 (과제명+집행액)", 5200, '<w:gridSpan w:val="2"/>')
                         + cell("병합", widths[3]) + "</w:tr>")
            continue
        first = cell(str(i), widths[0])
        if i in (10, 11, 12):  # a vertical merge in the first column
            first = cell("세로 병합" if i == 10 else "", widths[0],
                         '<w:vMerge w:val="restart"/>' if i == 10 else "<w:vMerge/>")
        table.append("<w:tr>" + first + cell(task, widths[1]) + cell(amount, widths[2]) + cell(remark, widths[3]) + "</w:tr>")
    table.append("</w:tbl>")

    shapes = {"head": {"level": 0, "style": "1"}, "item": {"level": 1}, "sub": {"level": 2}, "text": {},
              "table title": {"bold": True}}
    body = [paragraph(_REPORT_TITLE, style="Title")]
    body += ["".join(table) if kind == "table" else paragraph(text, **shapes[kind]) for kind, text in _report_outline()]
    numbering = (
        '<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="multilevel"/>'
        '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/><w:lvlJc w:val="left"/>'
        '<w:pPr><w:ind w:left="400" w:hanging="400"/></w:pPr></w:lvl>'
        '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="ganada"/><w:lvlText w:val="%2."/><w:lvlJc w:val="left"/>'
        '<w:pPr><w:ind w:left="800" w:hanging="400"/></w:pPr></w:lvl>'
        '<w:lvl w:ilvl="2"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1.%2.%3)"/><w:lvlJc w:val="left"/>'
        '<w:pPr><w:ind w:left="1200" w:hanging="500"/></w:pPr></w:lvl>'
        '</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>')
    styles = (
        '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Malgun Gothic" w:eastAsia="Malgun Gothic" '
        'w:hAnsi="Malgun Gothic"/><w:sz w:val="22"/><w:lang w:val="en-US" w:eastAsia="ko-KR"/></w:rPr></w:rPrDefault>'
        '<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="300" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="a"><w:name w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="1"><w:name w:val="heading 1"/><w:basedOn w:val="a"/>'
        '<w:pPr><w:keepNext/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="a"/>'
        '<w:pPr><w:jc w:val="center"/></w:pPr><w:rPr><w:b/><w:sz w:val="44"/></w:rPr></w:style>')
    footer = ('<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:t xml:space="preserve">- </w:t></w:r>'
              '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
              '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
              '<w:r><w:t xml:space="preserve"> -</w:t></w:r></w:p>')
    return word_docx("".join(body), styles=styles, numbering=numbering,
                     header=f"<w:p><w:r><w:t>{_REPORT_HEADER}</w:t></w:r></w:p>", footer=footer)


def hard_hwpx() -> bytes:
    """The spike's hard Hangul file: the same report (gen/make_samples.py), its paragraphs
    numbered from 1001 in the order they are written and with no line caches."""
    import itertools

    ids = itertools.count(1001)

    def paragraph(text: str, para: int = 0, char: int = 0) -> str:
        return (f'<hp:p id="{next(ids)}" paraPrIDRef="{para}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
                f'<hp:run charPrIDRef="{char}"><hp:t>{_escaped(text)}</hp:t></hp:run></hp:p>')

    def cell(text: str, col: int, row: int, width: int, colspan: int = 1, rowspan: int = 1) -> str:
        return ('<hp:tc name="" header="0" hasMargin="0" protect="0" editable="0" dirty="0" borderFillIDRef="3">'
                '<hp:subList id="" textDirection="HORIZONTAL" lineWrap="BREAK" vertAlign="CENTER" linkListIDRef="0" '
                'linkListNextIDRef="0" textWidth="0" textHeight="0" hasTextRef="0" hasNumRef="0">'
                + paragraph(text) + '</hp:subList>'
                f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="{colspan}" rowSpan="{rowspan}"/>'
                f'<hp:cellSz width="{width}" height="1500"/><hp:cellMargin left="510" right="510" top="141" bottom="141"/></hp:tc>')

    def table() -> str:
        widths = [7000, 16000, 10000, 9520]
        rows = ["<hp:tr>" + "".join(cell(text, col, 0, width) for col, (text, width) in
                                    enumerate(zip(_REPORT_COLUMNS, widths))) + "</hp:tr>"]
        for i, task, amount, remark in _report_rows():
            if i == 5:
                cells = [cell("5", 0, i, widths[0]), cell("가로 병합 칸 (과제명+집행액)", 1, i, widths[1] + widths[2], colspan=2),
                         cell("병합", 3, i, widths[3])]
            else:
                cells = []
                if i == 10:
                    cells.append(cell("세로 병합", 0, i, widths[0], rowspan=3))
                elif i not in (11, 12):
                    cells.append(cell(str(i), 0, i, widths[0]))
                cells += [cell(task, 1, i, widths[1]), cell(amount, 2, i, widths[2]), cell(remark, 3, i, widths[3])]
            rows.append("<hp:tr>" + "".join(cells) + "</hp:tr>")
        return (f'<hp:p id="{next(ids)}" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
                '<hp:run charPrIDRef="0"><hp:tbl id="7" zOrder="0" numberingType="TABLE" textWrap="TOP_AND_BOTTOM" '
                'textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" pageBreak="CELL" repeatHeader="1" '
                f'rowCnt="{len(rows)}" colCnt="4" cellSpacing="0" borderFillIDRef="3" noAdjust="0">'
                '<hp:sz width="42520" widthRelTo="ABSOLUTE" height="0" heightRelTo="ABSOLUTE" protect="0"/>'
                '<hp:pos treatAsChar="0" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" '
                'vertRelTo="PARA" horzRelTo="COLUMN" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
                '<hp:outMargin left="283" right="283" top="283" bottom="283"/>'
                '<hp:inMargin left="510" right="510" top="141" bottom="141"/>'
                + "".join(rows) + "</hp:tbl></hp:run></hp:p>")

    # The head with a solid cell border (borderFill 3) and paragraph shapes 1 to 3 on the
    # outline levels 1 to 3 of numbering 1.
    head = HEADER
    solid = _border_fill(3, "").replace('type="NONE" width="0.1 mm"', 'type="SOLID" width="0.12 mm"')
    head = head.replace('<hh:borderFills itemCnt="2">', '<hh:borderFills itemCnt="3">').replace(
        "</hh:borderFills>", solid + "</hh:borderFills>")
    plain = head[head.index('<hh:paraPr id="0"'):head.index("</hh:paraProperties>")]
    levels = "".join(
        plain.replace('<hh:paraPr id="0"', f'<hh:paraPr id="{level}"')
        .replace('<hh:heading type="NONE" idRef="0" level="0"/>', f'<hh:heading type="NUMBER" idRef="1" level="{level - 1}"/>')
        .replace('<hc:left value="0" unit="HWPUNIT"/>', f'<hc:left value="{level * 1500}" unit="HWPUNIT"/>')
        for level in (1, 2, 3))
    head = head.replace('<hh:paraProperties itemCnt="1">', '<hh:paraProperties itemCnt="4">').replace(
        "</hh:paraProperties>", levels + "</hh:paraProperties>")

    story = paragraph(_REPORT_HEADER)
    body = [
        '<hp:p id="1" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0"><hp:run charPrIDRef="1">'
        + SECT_PR + '<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/></hp:ctrl>'
        f'<hp:ctrl><hp:header id="1" applyPageType="BOTH">{_SUB_LIST}{story}</hp:subList></hp:header></hp:ctrl>'
        f"<hp:t>{_REPORT_TITLE}</hp:t></hp:run></hp:p>"]
    shapes = {"head": (1, 1), "item": (2, 0), "sub": (3, 0), "text": (0, 0), "table title": (0, 1)}
    body += [table() if kind == "table" else paragraph(text, *shapes[kind]) for kind, text in _report_outline()]
    return hangul_hwpx("".join(body), header=head)


#: What Word adds beside comments.xml, by part name: its root element, relationship type and content type.
_COMMENT_PARTS = {
    "comments": ("w:comments", f"{RELATIONSHIPS}/comments"),
    "commentsExtended": ("w15:commentsEx", "http://schemas.microsoft.com/office/2011/relationships/commentsExtended"),
    "commentsIds": ("w16cid:commentsIds", "http://schemas.microsoft.com/office/2016/09/relationships/commentsIds"),
    "people": ("w15:people", "http://schemas.microsoft.com/office/2011/relationships/people")}
_CHOI, _LEE = 'w:author="최검토" w:date="2026-12-20T09:00:00Z"', 'w:author="이작성" w:date="2026-12-21T09:00:00Z"'


def review_docx() -> bytes:
    """A Word file under review, as Word writes one: 최검토's and 이작성's tracked changes (a
    replacement, an insertion, a deleted and an inserted paragraph, a format change, a move, an
    inserted table row), three comments (2 answers 1; 3 is resolved) with Word's id and people
    parts, and a bookmark, a page field and a picture beside them."""
    def run(text: str, tag: str = "w:t") -> str:
        return f'<w:r><w:rPr><w:rFonts w:hint="eastAsia"/></w:rPr><{tag} xml:space="preserve">{text}</{tag}></w:r>'

    def paragraph(number: int, inner: str, settings: str = "") -> str:
        return (f'<w:p w14:paraId="{number:08X}" w14:textId="77777777" w:rsidR="00A1B2C3" w:rsidRDefault="00A1B2C3">'
                f"{settings}{inner}</w:p>")

    def mark(kind: str, id: int, inner: str = "", who: str = _CHOI, name: str = "") -> str:
        named = f' w:name="{name}"' if name else ""
        return f'<w:{kind} w:id="{id}"{named} {who}>{inner}</w:{kind}>' if inner else f'<w:{kind} w:id="{id}"{named} {who}/>'

    def broken(kind: str, id: int) -> str:  # the paragraph mark, inserted or deleted
        return f"<w:pPr><w:rPr>{mark(kind, id)}</w:rPr></w:pPr>"

    def commented(ids: tuple[int, ...], inner: str) -> str:
        return ("".join(f'<w:commentRangeStart w:id="{id}"/>' for id in ids) + inner + "".join(
            f'<w:commentRangeEnd w:id="{id}"/><w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr>'
            f'<w:commentReference w:id="{id}"/></w:r>' for id in ids))

    def cell(number: int, inner: str) -> str:
        return f'<w:tc><w:tcPr><w:tcW w:w="4500" w:type="dxa"/></w:tcPr>{paragraph(number, inner)}</w:tc>'

    def field(kind: str) -> str:
        return f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>'

    picture = re.search(r"<w:r><w:drawing>.*?</w:drawing></w:r>", entries(word_sample())["word/document.xml"][1].decode())
    body = "".join((
        paragraph(0x20, run("검토가 없는 첫 문단이다.")),
        paragraph(0x21, run("사업의 목표는 ") + mark("del", 101, run("연구", "w:delText")) + mark("ins", 102, run("산학 연구"))
                  + run(" 기반을 넓히는 것이다.")),
        paragraph(0x22, run("예산은 ") + mark("ins", 103, run("모두 "), _LEE) + run("삼억 원이다.")),
        paragraph(0x23, mark("del", 105, run("지워질 문단이다.", "w:delText")), broken("del", 104)),
        paragraph(0x24, mark("ins", 107, run("새로 들어온 문단이다.")), broken("ins", 106)),
        paragraph(0x25, run("서식이 ") + f'<w:r><w:rPr><w:b/>{mark("rPrChange", 108, "<w:rPr/>")}</w:rPr><w:t>굵게</w:t></w:r>'
                  + run(" 바뀐 글이다.")),
        paragraph(0x26, mark("moveFromRangeStart", 109, name="move1") + mark("moveFrom", 110, run("옮긴 문장이다."))
                  + '<w:moveFromRangeEnd w:id="109"/>' + run("옮기기 앞 자리.")),
        paragraph(0x27, run("옮긴 뒤 자리. ") + mark("moveToRangeStart", 111, name="move1")
                  + mark("moveTo", 112, run("옮긴 문장이다.")) + '<w:moveToRangeEnd w:id="111"/>'),
        paragraph(0x28, run("이 문단의 ") + commented((1, 2), run("성과 지표")) + run("를 다시 본다.")),
        paragraph(0x29, commented((3,), run("끝난 의견이 달린 문단이다."))),
        '<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/></w:tblPr><w:tblGrid><w:gridCol w:w="4500"/><w:gridCol w:w="4500"/>'
        "</w:tblGrid><w:tr>", cell(0x2A, run("항목")), cell(0x2B, run("금액")), f'</w:tr><w:tr><w:trPr>{mark("ins", 113)}</w:trPr>',
        cell(0x2C, mark("ins", 114, run("새 행"))), cell(0x2D, mark("ins", 115, run("100"))), "</w:tr></w:tbl>",
        paragraph(0x2E, run("책갈피는 ") + '<w:bookmarkStart w:id="0" w:name="here"/>' + run("여기") + '<w:bookmarkEnd w:id="0"/>'
                  + run(", 쪽은 ") + field("begin") + '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
                  + field("separate") + run("1") + field("end") + run(", 그림은 ") + picture.group(0) + run("이다.")),
        paragraph(0x2F, run("마지막 문단이다."))))
    base = word_docx(
        body, numbering=_SAMPLE_NUMBERING, styles=_SAMPLE_STYLES + '<w:style w:type="character" w:styleId="CommentReference">'
        '<w:name w:val="annotation reference"/></w:style><w:style w:type="paragraph" w:styleId="CommentText">'
        '<w:name w:val="annotation text"/></w:style>', media={"a.png": sample_png()},
        rels=f'<Relationship Id="rId10" Type="{RELATIONSHIPS}/image" Target="media/a.png"/>' + "".join(
            f'<Relationship Id="rId{20 + index}" Type="{kind}" Target="{name}.xml"/>'
            for index, (name, (_, kind)) in enumerate(_COMMENT_PARTS.items())))
    comments = "".join(
        f'<w:comment w:id="{id}" w:author="{who}" w:date="2026-12-20T10:0{id}:00Z" w:initials="{who[0]}">'
        f'<w:p w14:paraId="{0x50 + id:08X}" w14:textId="77777777"><w:pPr><w:pStyle w:val="CommentText"/></w:pPr>'
        '<w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr><w:annotationRef/></w:r>'
        f"<w:r><w:t>{text}</w:t></w:r></w:p></w:comment>"
        for id, who, text in ((1, "최검토", "지표를 숫자로 써 주세요"), (2, "이작성", "네, 고치겠습니다"),
                              (3, "최검토", "확인했습니다")))
    inner = {
        "comments": comments,
        "commentsExtended": '<w15:commentEx w15:paraId="00000051" w15:done="0"/>'
                            '<w15:commentEx w15:paraId="00000052" w15:paraIdParent="00000051" w15:done="0"/>'
                            '<w15:commentEx w15:paraId="00000053" w15:done="1"/>',
        "commentsIds": "".join(f'<w16cid:commentId w16cid:paraId="{0x50 + id:08X}" w16cid:durableId="2A00000{id}"/>'
                               for id in (1, 2, 3)),
        "people": '<w15:person w15:author="최검토"><w15:presenceInfo w15:providerId="None" w15:userId="최검토"/></w15:person>'}
    parts = []
    for name, (info, data) in entries(base).items():
        if name == "[Content_Types].xml":
            data = data.replace(b"</Types>", "".join(
                f'<Override PartName="/word/{part}.xml" ContentType="{WORD_MAIN}.{part}+xml"/>' for part in _COMMENT_PARTS)
                .encode() + b"</Types>")
        parts.append((name, data, info.compress_type))
    for name, (root, _) in _COMMENT_PARTS.items():
        namespaces = f'{WORD_NAMESPACES} xmlns:w16cid="http://schemas.microsoft.com/office/word/2016/wordml/cid"'
        parts.append((f"word/{name}.xml", f"{WORD_DECLARATION}<{root} {namespaces}>{inner[name]}</{root}>".encode(),
                      zipfile.ZIP_DEFLATED))
    return _zip(parts)


def old_comments_docx() -> bytes:
    """review_docx() as a Word before 2013 leaves it: comments.xml alone, its paragraphs without ids."""
    parts = []
    for name, (info, data) in entries(review_docx()).items():
        if name in ("word/commentsExtended.xml", "word/commentsIds.xml", "word/people.xml"):
            continue
        if name == "[Content_Types].xml":
            data = re.sub(rb'<Override PartName="/word/(commentsExtended|commentsIds|people)\.xml"[^>]*/>', b"", data)
        elif name == "word/_rels/document.xml.rels":
            data = re.sub(rb'<Relationship [^>]*Target="(commentsExtended|commentsIds|people)\.xml"/>', b"", data)
        elif name == "word/comments.xml":
            data = re.sub(rb' w14:(paraId|textId)="[0-9A-F]+"', b"", data)
        parts.append((name, data, info.compress_type))
    return _zip(parts)


def field_change_docx() -> bytes:
    """A Word paragraph whose inserted words hold a page field."""
    def run(inner: str) -> str:
        return f"<w:r>{inner}</w:r>"

    field = "".join((run('<w:fldChar w:fldCharType="begin"/>'), run('<w:instrText xml:space="preserve"> PAGE </w:instrText>'),
                     run('<w:fldChar w:fldCharType="separate"/>'), run("<w:t>1</w:t>"), run('<w:fldChar w:fldCharType="end"/>')))
    words = run('<w:t xml:space="preserve"> number </w:t>')
    return word_docx(f'<w:p w14:paraId="00000020">{run("<w:t>See page</w:t>")}<w:ins w:id="1" {_CHOI}>{words}{field}</w:ins>'
                     f'{run("<w:t>.</w:t>")}</w:p>')
