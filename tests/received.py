"""Received files for the tests, written in the shapes Word and Hangul write them.

word_docx and hangul_hwpx write each part as a string and the zip with zipfile, never with
python-docx or python-hwpx: each part starts with the XML declaration the program writes and
holds its root on one line, and the entries come in the program's order. Every entry is dated
1980-01-01, so the same arguments give the same bytes.
"""
import io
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
    """This process's peak resident memory in MiB, or -1 where it cannot be read: ru_maxrss is
    in KiB on Linux and in bytes on macOS, and Windows has no resource module."""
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
