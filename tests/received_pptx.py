"""Received PowerPoint files for the tests.

korean_pptx() is a deck of 12 slides with what is hard to keep: a field, split runs, a link, a
line break, text that shrinks and a box that grows, a table with merged cells, nested groups, a
chart, cropped pictures, SmartArt, a transition and an animation, a video link, empty
placeholders, notes, an equation in mc:AlternateContent, a custom shape and vertical text. It is
made with python-pptx and hand-written XML in PowerPoint's shape, and its parts begin as
PowerPoint's do. libreoffice_form() gives a deck as LibreOffice writes it.

An editor's save is made with saved(): @pptx-editor.dev/core 0.9.1 writes a deck PowerPoint made
back byte for byte when nothing was edited, and one LibreOffice made without the space between
elements (as_editor_writes).
"""
import io
import posixpath
import re
import zipfile
from functools import lru_cache

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.opc.constants import RELATIONSHIP_TYPE
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.util import Inches

DATE = (1980, 1, 1, 0, 0, 0)
DECLARATION = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
NAMESPACES = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "p14": "http://schemas.microsoft.com/office/powerpoint/2010/main",
    "a14": "http://schemas.microsoft.com/office/drawing/2010/main",
    "a16": "http://schemas.microsoft.com/office/drawing/2014/main",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "dgm": "http://schemas.openxmlformats.org/drawingml/2006/diagram",
    "dsp": "http://schemas.microsoft.com/office/drawing/2008/diagram",
}
OFFICE = NAMESPACES["r"]
_DECLARED = " ".join(f'xmlns:{prefix}="{uri}"' for prefix, uri in NAMESPACES.items())
LONG = "지역혁신 연구사업의 추진 계획과 예산 집행 현황을 검토하고 다음 분기의 과제를 정한다"


def tag(name: str) -> str:
    prefix, _, local = name.partition(":")
    return f"{{{NAMESPACES[prefix]}}}{local}"


def element(text: str) -> etree._Element:
    """The element *text* writes, with the prefixes of NAMESPACES."""
    return etree.fromstring(re.sub(r"^<([\w:]+)", rf"<\1 {_DECLARED}", text, count=1))


def picture(color: tuple[int, int, int], kind: str = "JPEG", size: tuple[int, int] = (64, 36)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, kind)
    return buffer.getvalue()


def parts_of(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def zipped(parts: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in parts.items():
            archive.writestr(zipfile.ZipInfo(name, DATE), payload, zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def _is_xml(name: str) -> bool:
    return name.endswith((".xml", ".rels"))


def _written(root: etree._Element) -> bytes:
    """*root* in UTF-8, without a declaration."""
    return etree.tostring(root, encoding="unicode").encode()


def _undeclared(data: bytes) -> bytes:
    return re.sub(rb"^<\?xml[^>]*\?>\s*", b"", data)


def _saved_by_powerpoint(presentation) -> bytes:
    """The deck with each part's declaration as PowerPoint writes it."""
    buffer = io.BytesIO()
    presentation.save(buffer)
    return zipped({name: DECLARATION + _undeclared(data) if _is_xml(name) else data
                   for name, data in parts_of(buffer.getvalue()).items()})


def _box(number: int, name: str, place: str, body: str, look: str = "", turn: str = "") -> str:
    x, y, width, height = place.split()
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{number}" name="{name}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr>'
            f'<a:xfrm{turn}><a:off x="{x}" y="{y}"/><a:ext cx="{width}" cy="{height}"/></a:xfrm>'
            f'{look or "<a:prstGeom prst=%srect%s><a:avLst/></a:prstGeom><a:noFill/>" % (chr(34), chr(34))}</p:spPr>'
            f'<p:txBody>{body}</p:txBody></p:sp>')


def _smartart(slide, words: list[str]) -> None:
    types, office = "application/vnd.openxmlformats-officedocument.drawingml.", f"{OFFICE}/"
    layouts = "urn:microsoft.com/office/officeart/2005/8"
    points = "".join(
        f'<dgm:pt modelId="{number}"><dgm:prSet phldrT="[텍스트]"/><dgm:spPr/><dgm:t><a:bodyPr/><a:lstStyle/><a:p><a:r>'
        f'<a:rPr lang="ko-KR" altLang="en-US"/><a:t>{word}</a:t></a:r></a:p></dgm:t></dgm:pt>'
        for number, word in enumerate(words, 1))
    joins = "".join(f'<dgm:cxn modelId="{100 + index}" srcId="0" destId="{index + 1}" srcOrd="{index}" destOrd="0"/>'
                    for index in range(len(words)))
    boxes = "".join(
        f'<dsp:sp modelId="{{{index:08X}-0000-4000-8000-000000000001}}"><dsp:nvSpPr><dsp:cNvPr id="0" name=""/>'
        f'<dsp:cNvSpPr/></dsp:nvSpPr><dsp:spPr><a:xfrm><a:off x="{index * 2700000}" y="600000"/>'
        '<a:ext cx="2300000" cy="1200000"/></a:xfrm><a:prstGeom prst="roundRect"><a:avLst/></a:prstGeom><a:solidFill>'
        '<a:schemeClr val="accent1"/></a:solidFill></dsp:spPr><dsp:style><a:lnRef idx="2"><a:schemeClr val="lt1"/>'
        '</a:lnRef><a:fillRef idx="1"><a:schemeClr val="accent1"/></a:fillRef><a:effectRef idx="0">'
        '<a:schemeClr val="accent1"/></a:effectRef><a:fontRef idx="minor"><a:schemeClr val="lt1"/></a:fontRef></dsp:style>'
        '<dsp:txBody><a:bodyPr anchor="ctr"/><a:lstStyle/><a:p><a:pPr algn="ctr"/><a:r>'
        f'<a:rPr lang="ko-KR" altLang="en-US" sz="2000"/><a:t>{word}</a:t></a:r></a:p></dsp:txBody></dsp:sp>'
        for index, word in enumerate(words))
    parts = [
        ("drawing1", "http://schemas.microsoft.com/office/2007/relationships/diagramDrawing",
         "application/vnd.ms-office.drawingml.diagramDrawing+xml",
         '<dsp:drawing><dsp:spTree><dsp:nvGrpSpPr><dsp:cNvPr id="0" name=""/><dsp:cNvGrpSpPr/></dsp:nvGrpSpPr>'
         f'<dsp:grpSpPr/>{boxes}</dsp:spTree></dsp:drawing>'),
        ("data1", f"{office}diagramData", f"{types}diagramData+xml",
         '<dgm:dataModel><dgm:ptLst><dgm:pt modelId="0" type="doc"><dgm:prSet '
         f'loTypeId="{layouts}/layout/process1" qsTypeId="{layouts}/quickstyle/simple1" '
         f'csTypeId="{layouts}/colors/accent1_2"/><dgm:spPr/><dgm:t><a:bodyPr/><a:lstStyle/><a:p>'
         f'<a:endParaRPr lang="ko-KR"/></a:p></dgm:t></dgm:pt>{points}</dgm:ptLst><dgm:cxnLst>{joins}</dgm:cxnLst>'
         '<dgm:bg/><dgm:whole/><dgm:extLst><a:ext uri="http://schemas.microsoft.com/office/drawing/2008/diagram">'
         '<dsp:dataModelExt relId="DRAWING" minVer="http://schemas.openxmlformats.org/drawingml/2006/diagram"/></a:ext>'
         '</dgm:extLst></dgm:dataModel>'),
        ("layout1", f"{office}diagramLayout", f"{types}diagramLayout+xml",
         f'<dgm:layoutDef uniqueId="{layouts}/layout/process1"><dgm:title val=""/><dgm:desc val=""/><dgm:catLst>'
         '<dgm:cat type="process" pri="1000"/></dgm:catLst><dgm:layoutNode name="Name0"><dgm:varLst><dgm:dir/>'
         '<dgm:resizeHandles val="exact"/></dgm:varLst><dgm:alg type="lin"/><dgm:shape><dgm:adjLst/></dgm:shape>'
         '<dgm:presOf/><dgm:constrLst/><dgm:ruleLst/></dgm:layoutNode></dgm:layoutDef>'),
        ("quickStyle1", f"{office}diagramQuickStyle", f"{types}diagramStyle+xml",
         f'<dgm:styleDef uniqueId="{layouts}/quickstyle/simple1"><dgm:title val=""/><dgm:desc val=""/><dgm:catLst>'
         '<dgm:cat type="simple" pri="10100"/></dgm:catLst></dgm:styleDef>'),
        ("colors1", f"{office}diagramColors", f"{types}diagramColors+xml",
         f'<dgm:colorsDef uniqueId="{layouts}/colors/accent1_2"><dgm:title val=""/><dgm:desc val=""/><dgm:catLst>'
         '<dgm:cat type="accent1" pri="11200"/></dgm:catLst></dgm:colorsDef>'),
    ]
    ids: dict[str, str] = {}
    for name, relationship, kind, body in parts:
        blob = _written(element(body.replace("DRAWING", ids.get("drawing1", ""))))
        ids[name] = slide.part.relate_to(Part(PackURI(f"/ppt/diagrams/{name}.xml"), kind, slide.part.package, blob),
                                         relationship)
    slide.shapes._spTree.append(element(
        '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="40" name="다이어그램 1"/><p:cNvGraphicFramePr/><p:nvPr/>'
        '</p:nvGraphicFramePr><p:xfrm><a:off x="600000" y="1700000"/><a:ext cx="7900000" cy="2600000"/></p:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/diagram">'
        f'<dgm:relIds r:dm="{ids["data1"]}" r:lo="{ids["layout1"]}" r:qs="{ids["quickStyle1"]}" r:cs="{ids["colors1"]}"/>'
        '</a:graphicData></a:graphic></p:graphicFrame>'))


def _appears(paragraph: int, step: int, shape: int) -> str:
    start = '<p:stCondLst><p:cond delay="0"/></p:stCondLst>'
    return (f'<p:par><p:cTn id="{step}" fill="hold"><p:stCondLst><p:cond delay="indefinite"/></p:stCondLst><p:childTnLst>'
            f'<p:par><p:cTn id="{step + 1}" fill="hold">{start}<p:childTnLst><p:par><p:cTn id="{step + 2}" presetID="1" '
            f'presetClass="entr" presetSubtype="0" fill="hold" grpId="0" nodeType="clickEffect">{start}<p:childTnLst>'
            f'<p:set><p:cBhvr><p:cTn id="{step + 3}" dur="1" fill="hold">{start}</p:cTn><p:tgtEl><p:spTgt spid="{shape}">'
            f'<p:txEl><p:pRg st="{paragraph}" end="{paragraph}"/></p:txEl></p:spTgt></p:tgtEl><p:attrNameLst>'
            '<p:attrName>style.visibility</p:attrName></p:attrNameLst></p:cBhvr><p:to><p:strVal val="visible"/></p:to>'
            '</p:set></p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:par>')


def _timing(effects: str, shape: int) -> str:
    def moves(name: str, event: str) -> str:
        return (f'<p:{name}><p:cond evt="{event}" delay="0"><p:tgtEl><p:sldTgt/></p:tgtEl></p:cond></p:{name}>')

    return ('<p:timing><p:tnLst><p:par><p:cTn id="1" dur="indefinite" restart="never" nodeType="tmRoot"><p:childTnLst>'
            '<p:seq concurrent="1" nextAc="seek"><p:cTn id="2" dur="indefinite" nodeType="mainSeq"><p:childTnLst>'
            f'{effects}</p:childTnLst></p:cTn>{moves("prevCondLst", "onPrev")}{moves("nextCondLst", "onNext")}</p:seq>'
            f'</p:childTnLst></p:cTn></p:par></p:tnLst><p:bldLst><p:bldP spid="{shape}" grpId="0" build="p"/></p:bldLst>'
            '</p:timing>')


@lru_cache(maxsize=1)
def korean_pptx() -> bytes:
    deck = Presentation()

    def add(layout: int, title: str | None = None):
        slide = deck.slides.add_slide(deck.slide_layouts[layout])
        if title:
            slide.shapes.title.text_frame.text = title
        return slide

    # 1: a slide number field beside its own words
    slide = add(0, "지역혁신 연구사업 보고")
    slide.placeholders[1].text_frame.text = "2026년 4분기\n연구개발팀"
    slide.shapes._spTree.append(element(
        '<p:sp><p:nvSpPr><p:cNvPr id="20" name="슬라이드 번호 개체 틀 3"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="sldNum" sz="quarter" idx="12"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/>'
        '<a:lstStyle/><a:p><a:r><a:rPr lang="ko-KR"/><a:t>쪽 </a:t></a:r>'
        '<a:fld id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}" type="slidenum"><a:rPr lang="ko-KR" altLang="en-US" '
        'smtClean="0"/><a:t>1</a:t></a:fld><a:endParaRPr lang="ko-KR" altLang="en-US" dirty="0"/></a:p></p:txBody></p:sp>'))

    # 2: split runs, a link, a line break, a numbered line, notes, a creation id
    slide = add(1, "추진 계획")
    body = slide.placeholders[1]._element
    text = body.find(tag("p:txBody"))
    for old in text.findall(tag("a:p")):
        text.remove(old)
    link = slide.part.relate_to("https://example.org/plan", RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    korean = 'lang="ko-KR" altLang="en-US"'
    for paragraph in (
            f'<a:p><a:r><a:rPr {korean} dirty="0" smtClean="0"/><a:t>지역혁신 </a:t></a:r><a:r><a:rPr {korean} b="1" '
            'dirty="0"><a:solidFill><a:srgbClr val="C00000"/></a:solidFill><a:latin typeface="맑은 고딕"/>'
            f'<a:ea typeface="맑은 고딕"/></a:rPr><a:t>연구사업</a:t></a:r><a:r><a:rPr {korean} dirty="0"/>'
            '<a:t> 추진 계획을 검토한다</a:t></a:r><a:endParaRPr lang="en-US" altLang="ko-KR" dirty="0"/></a:p>',
            '<a:p><a:pPr lvl="1"/><a:r><a:rPr lang="ko-KR" dirty="0"/><a:t>자세한 내용은 </a:t></a:r><a:r>'
            f'<a:rPr lang="ko-KR" dirty="0"><a:hlinkClick r:id="{link}"/></a:rPr><a:t>사업 안내</a:t></a:r><a:r>'
            '<a:rPr lang="ko-KR" dirty="0"/><a:t> 참고</a:t></a:r><a:br><a:rPr lang="ko-KR"/></a:br><a:r>'
            '<a:rPr lang="ko-KR"/><a:t>둘째 줄</a:t></a:r></a:p>',
            '<a:p><a:pPr marL="514350" indent="-514350"><a:buFont typeface="+mj-lt"/><a:buAutoNum type="arabicPeriod"/>'
            '</a:pPr><a:r><a:rPr lang="ko-KR"/><a:t>예산 검토</a:t></a:r></a:p>'):
        text.append(element(paragraph))
    slide.notes_slide.notes_text_frame.text = "발표자 메모: 예산 표를 먼저 설명한다"
    body.find(f".//{tag('p:cNvPr')}").append(element(
        '<a:extLst><a:ext uri="{FF2B5EF4-FFF2-40B4-BE49-F238E27FC236}">'
        '<a16:creationId id="{11223344-0000-4000-8000-000000000000}"/></a:ext></a:extLst>'))

    # 3: text shrunk to fit its placeholder, and a box that grows with its text
    slide = add(1, "자동 맞춤")
    slide.placeholders[1].text_frame.text = "\n".join(f"{number}. {LONG}" for number in range(1, 13))
    grows = slide.shapes.add_textbox(Inches(.5), Inches(.2), Inches(2.5), Inches(.4))
    grows.text_frame.text = "높이가 글에 맞는 상자"
    for shape, fit in ((slide.placeholders[1], '<a:normAutofit fontScale="55000" lnSpcReduction="20000"/>'),
                       (grows, "<a:spAutoFit/>")):
        settings = shape._element.find(f".//{tag('a:bodyPr')}")
        for old in list(settings):
            settings.remove(old)
        settings.append(element(fit))
    grows._element.find(f".//{tag('a:bodyPr')}").set("wrap", "square")

    # 4: a table with merged cells
    slide = add(5, "예산 표")
    table = slide.shapes.add_table(5, 4, Inches(.5), Inches(1.7), Inches(9), Inches(3)).table
    for row, first in enumerate(("구분", "인건비", "재료비", "장비비", "합계")):
        for column, head in enumerate((first, "1분기", "2분기", "합계")):
            table.cell(row, column).text = head if row == 0 or column == 0 else f"{row * column * 120:,}"
    table.cell(1, 0).merge(table.cell(2, 0))
    table.cell(4, 1).merge(table.cell(4, 2))

    # 5: a group with a group in it, and a connector
    slide = add(5, "묶음 도형")
    group = slide.shapes.add_group_shape()
    for index, word in enumerate(("기획", "개발", "평가")):
        group.shapes.add_shape(5, Inches(1 + index * 2.6), Inches(2.2), Inches(2.2), Inches(1)).text_frame.text = word
    inner = group.shapes.add_group_shape().shapes.add_textbox(Inches(2), Inches(4), Inches(3), Inches(.6))
    inner.text_frame.text = "안쪽 묶음의 글"
    slide.shapes.add_connector(1, Inches(1), Inches(5.4), Inches(8), Inches(5.6))

    # 6: a chart
    slide = add(5, "분기별 매출")
    values = CategoryChartData()
    values.categories = ["1분기", "2분기", "3분기", "4분기"]
    values.add_series("국내", (12.5, 18, 22, 31))
    values.add_series("해외", (8, 9.5, 14, 17))
    chart = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1.6), Inches(8), Inches(5),
                                   values).chart
    chart.has_legend = chart.has_title = True
    chart.chart_title.text_frame.text = "매출 (억 원)"

    # 7: a picture in a placeholder, its caption and a cropped picture
    slide = add(8, "현장 사진")
    slide.placeholders[1].insert_picture(io.BytesIO(picture((40, 90, 160))))
    slide.placeholders[2].text_frame.text = "사진 설명: 실험실 전경"
    cropped = slide.shapes.add_picture(io.BytesIO(picture((160, 90, 40))), Inches(.2), Inches(.2), Inches(2))
    cropped.crop_left, cropped.crop_top = .1, .2

    # 8: SmartArt
    _smartart(add(5, "추진 절차"), ["접수", "심사", "선정"])

    # 9: a transition, and two paragraphs that appear in turn
    slide = add(1, "차례로 나타나기")
    slide.placeholders[1].text_frame.text = "첫째 항목\n둘째 항목"
    number = slide.placeholders[1].shape_id
    slide._element.append(element(
        '<mc:AlternateContent><mc:Choice Requires="p14"><p:transition spd="slow" p14:dur="2000"><p:fade/></p:transition>'
        '</mc:Choice><mc:Fallback><p:transition spd="slow"><p:fade/></p:transition></mc:Fallback></mc:AlternateContent>'))
    slide._element.append(element(_timing(_appears(0, 3, number) + _appears(1, 7, number), number)))

    # 10: a video from the web
    slide = add(5, "소개 영상")
    poster = slide.shapes.add_picture(io.BytesIO(picture((20, 20, 20))), Inches(2), Inches(2), Inches(6))
    video = slide.part.relate_to("https://www.youtube.com/embed/xxxxxxxxxxx?feature=oembed", RELATIONSHIP_TYPE.VIDEO,
                                 is_external=True)
    poster._element.find(f"{tag('p:nvPicPr')}/{tag('p:nvPr')}").append(element(f'<a:videoFile r:link="{video}"/>'))

    # 11: empty placeholders, and notes
    add(3).notes_slide.notes_text_frame.text = "둘째 메모"

    # 12: an equation, a shape of its own outline and vertical text
    slide = add(5, "수식과 도형")
    said = '<a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="ko-KR"/><a:t>넓이는 {}</a:t></a:r>{}</a:p>'
    place = "900000 2000000 4000000 500000"
    slide.shapes._spTree.append(element(
        '<mc:AlternateContent><mc:Choice Requires="a14">'
        + _box(30, "수식 상자", place, said.format("", '<a14:m><m:oMath><m:r><m:t>S=ab</m:t></m:r></m:oMath></a14:m>'))
        + "</mc:Choice><mc:Fallback>" + _box(30, "수식 상자", place, said.format("S=ab", ""))
        + "</mc:Fallback></mc:AlternateContent>"))
    slide.shapes._spTree.append(element(_box(
        31, "자유형 1", "900000 3300000 2000000 1200000",
        '<a:bodyPr anchor="b"/><a:lstStyle/><a:p><a:pPr algn="ctr"/><a:r><a:rPr lang="ko-KR"/><a:t>삼각형</a:t></a:r></a:p>',
        '<a:custGeom><a:avLst/><a:gdLst/><a:ahLst/><a:cxnLst/><a:rect l="0" t="0" r="r" b="b"/><a:pathLst>'
        '<a:path w="100" h="60"><a:moveTo><a:pt x="0" y="60"/></a:moveTo><a:lnTo><a:pt x="50" y="0"/></a:lnTo><a:lnTo>'
        '<a:pt x="100" y="60"/></a:lnTo><a:close/></a:path></a:pathLst></a:custGeom><a:gradFill><a:gsLst><a:gs pos="0">'
        '<a:schemeClr val="accent1"/></a:gs><a:gs pos="100000"><a:schemeClr val="accent2"/></a:gs></a:gsLst>'
        '<a:lin ang="5400000" scaled="0"/></a:gradFill>', ' rot="900000"').replace(' txBox="1"', "")))
    slide.shapes._spTree.append(element(_box(
        32, "세로 글", "7000000 1700000 900000 3000000",
        '<a:bodyPr vert="eaVert"/><a:lstStyle/><a:p><a:r><a:rPr lang="ko-KR" sz="2400"><a:ln w="12700"><a:solidFill>'
        '<a:schemeClr val="accent2"/></a:solidFill></a:ln><a:effectLst><a:outerShdw blurRad="50800" dist="38100" '
        'dir="2700000"><a:srgbClr val="000000"><a:alpha val="40000"/></a:srgbClr></a:outerShdw></a:effectLst></a:rPr>'
        '<a:t>세로쓰기 글</a:t></a:r></a:p>')))
    return _saved_by_powerpoint(deck)


def libreoffice_form(data: bytes) -> bytes:
    """The deck as LibreOffice 25.8 saves one: its own declaration, space between the elements
    inside a shape, and the content types as the last part."""
    def spaced(name: str, part: bytes) -> bytes:
        if not _is_xml(name):
            return part
        root = etree.fromstring(part)
        if name.startswith(("ppt/slides/slide", "ppt/notesSlides/notesSlide")):
            for node in root.iter(etree.Element):
                inside = any(above.tag in (tag("p:sp"), tag("p:graphicFrame"), tag("p:pic"))
                             for above in (node, *node.iterancestors()))
                if inside and len(node) and node.tag != tag("a:p"):
                    node.text = "        "
                    for kid in node:
                        kid.tail = "        "
        return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + _written(root)

    parts = parts_of(data)
    parts["[Content_Types].xml"] = parts.pop("[Content_Types].xml")
    return zipped({name: spaced(name, part) for name, part in parts.items()})


def as_editor_writes(data: bytes) -> dict[str, bytes]:
    """The parts of the deck as the pinned editor writes them back after loading it: PowerPoint's
    own bytes, LibreOffice's without the space between elements. (The editor also leaves the
    declaration of the parts it only carries, which no test looks at.)"""
    out = {}
    for name, part in parts_of(data).items():
        if part.startswith(b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'):
            root = etree.fromstring(part)
            for node in root.iter(etree.Element):
                if len(node):
                    node.text = (node.text or "").strip() or None
                    for kid in node:
                        kid.tail = (kid.tail or "").strip() or None
            part = DECLARATION + _written(root)
        out[name] = part
    return out


def saved(parts: dict[str, bytes], *edits, take=(), add=()) -> bytes:
    """The deck *parts* (as_editor_writes') saved after *edits*, each a part's name with a function
    of its root that changes it, with the parts *take* gone and the pairs *add* new."""
    out = dict(parts)
    for name, change in edits:
        root = etree.fromstring(out[name])
        change(root)
        out[name] = DECLARATION + _written(root)
    for name in take:
        del out[name]
    return zipped({**out, **dict(add)})


def shape(root: etree._Element, number: int) -> etree._Element:
    """The shape numbered *number* (its p:cNvPr id) of a slide."""
    named = next(node for node in root.iter(tag("p:cNvPr")) if node.get("id") == str(number))
    return named.getparent().getparent()


def typed(old: str, new: str):
    """An edit that writes *new* for *old* in the first a:t that holds it."""
    def change(root):
        found = next(text for text in root.iter(tag("a:t")) if old in (text.text or ""))
        found.text = found.text.replace(old, new, 1)
    return change


# What the editor writes for a slide that comes, goes or moves (saved() of these parts is its save)

DECK, DECK_RELS, TYPES = "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels", "[Content_Types].xml"
_OWN = ("ppt/notesSlides/", "ppt/charts/", "ppt/embeddings/", "ppt/diagrams/", "ppt/comments/")


def rels_of(part: str) -> str:
    folder, _, base = part.rpartition("/")
    return f"{folder}/_rels/{base}.rels"


def led_to(parts: dict[str, bytes], part: str) -> dict[str, str]:
    """The parts *part* has relationships to, by id."""
    if rels_of(part) not in parts:
        return {}
    return {entry.get("Id"): posixpath.normpath(posixpath.join(posixpath.dirname(part), entry.get("Target")))
            for entry in etree.fromstring(parts[rels_of(part)]) if entry.get("TargetMode") != "External"}


def slides_of(parts: dict[str, bytes]) -> list[str]:
    """The slides in the order they are shown."""
    links = led_to(parts, DECK)
    return [links[entry.get(tag("r:id"))] for entry in etree.fromstring(parts[DECK]).find(tag("p:sldIdLst"))]


def changed_parts(parts: dict[str, bytes], *edits) -> dict[str, bytes]:
    """*parts* with *edits*, pairs of a part's name and a function of its root."""
    return parts_of(saved(parts, *edits))


def moved_slide(parts: dict[str, bytes], slide: str, to: int) -> dict[str, bytes]:
    """*slide* as the slide at place *to*, counted from 0."""
    at = slides_of(parts).index(slide)

    def move(root):
        listed = root.find(tag("p:sldIdLst"))
        entry = listed[at]
        listed.remove(entry)
        listed.insert(to, entry)
    return changed_parts(parts, (DECK, move))


def deleted_slide(parts: dict[str, bytes], slide: str) -> dict[str, bytes]:
    """The parts without *slide*, what only it led to, and the links and custom shows naming it."""
    number = next(rid for rid, part in led_to(parts, DECK).items() if part == slide)
    out = dict(parts)
    going = [slide]
    while going:
        part = going.pop()
        inner = set(led_to(out, part).values())
        out.pop(rels_of(part), None)
        out.pop(part)
        others = {name for left in out if not left.endswith(".rels") for name in led_to(out, left).values()}
        going += [name for name in inner if name in out and name not in others and name not in going
                  and name.startswith((*_OWN, "ppt/media/"))]

    def out_of_the_list(root):
        entry = next(entry for entry in root.find(tag("p:sldIdLst")) if entry.get(tag("r:id")) == number)
        for item in [*root.iter(f"{{{NAMESPACES['p14']}}}sldId")]:
            if item.get("id") == entry.get("id"):
                item.getparent().remove(item)
        for place in [entry, *(place for place in root.iter(tag("p:sld")) if place.get(tag("r:id")) == number)]:
            place.getparent().remove(place)

    def without(names):
        def change(root):
            for entry in [entry for entry in root if entry.get("Id") in names]:
                root.remove(entry)
        return change

    def untyped(root):
        for entry in [entry for entry in root if entry.get("PartName") and entry.get("PartName")[1:] not in out]:
            root.remove(entry)
    edits = [(DECK, out_of_the_list), (DECK_RELS, without({number})), (TYPES, untyped)]
    for name in [name for name in out if name.startswith("ppt/slides/slide")]:
        jumps = {rid for rid, part in led_to(out, name).items() if part == slide}
        if jumps:
            def unlinked(root, jumps=jumps):
                for link in [node for node in root.iter(tag("a:hlinkClick")) if node.get(tag("r:id")) in jumps]:
                    link.getparent().remove(link)
            edits += [(name, unlinked), (rels_of(name), without(jumps))]
    return changed_parts(out, *edits)


def _next_name(parts: dict[str, bytes], name: str) -> str:
    stem, extension = re.fullmatch(r"(.*?)\d+(\.\w+)", name).groups()
    numbers = [int(found[1]) for part in parts if (found := re.fullmatch(re.escape(stem) + r"(\d+)\.\w+", part))]
    return f"{stem}{max(numbers) + 1}{extension}"


def _listed_slide(parts: dict[str, bytes], slide: str, at: int) -> dict[str, bytes]:
    """*parts*, which hold the new part *slide*, with it in the list at place *at*."""
    root = etree.fromstring(parts[DECK])
    number = str(max(int(entry.get("id")) for entry in root.find(tag("p:sldIdLst"))) + 1)
    rid = f"rId{max(int(entry.get('Id')[3:]) for entry in etree.fromstring(parts[DECK_RELS])) + 1}"
    before = root.find(tag("p:sldIdLst"))[at - 1].get("id")

    def listed(root):
        slides = root.find(tag("p:sldIdLst"))
        entry = slides.makeelement(tag("p:sldId"), {"id": number, tag("r:id"): rid})
        slides.insert(at, entry)
        for item in [*root.iter(f"{{{NAMESPACES['p14']}}}sldId")]:
            if item.get("id") == before:
                item.addnext(item.makeelement(item.tag, {"id": number}))

    def linked(root):
        etree.SubElement(root, root[0].tag, Id=rid, Type=f"{OFFICE}/slide", Target=slide.removeprefix("ppt/"))
    return changed_parts(parts, (DECK, listed), (DECK_RELS, linked))


def _typed(names: dict[str, str]):
    """An edit of the content types that gives each new part of *names* the type of the old one."""
    def change(root):
        kinds = {entry.get("PartName"): entry for entry in root if entry.get("PartName")}
        for old, new in names.items():
            if f"/{old}" in kinds:
                etree.SubElement(root, kinds[f"/{old}"].tag, PartName=f"/{new}",
                                 ContentType=kinds[f"/{old}"].get("ContentType"))
    return change


def copied_slide(parts: dict[str, bytes], slide: str) -> tuple[dict[str, bytes], str]:
    """The parts with a copy of *slide* after it, which has its own notes, chart and SmartArt and
    shows the same pictures; and the copy's name."""
    names, pending, out = {slide: _next_name(parts, slide)}, [slide], dict(parts)
    while pending:
        for part in led_to(parts, pending.pop()).values():
            if part.startswith(_OWN) and part not in names:
                names[part] = _next_name({**parts, **dict.fromkeys(names.values(), b"")}, part)
                pending.append(part)
    for old, new in names.items():
        out[new] = parts[old]
        if rels_of(old) in parts:
            root = etree.fromstring(parts[rels_of(old)])
            for entry in root:
                led = posixpath.normpath(posixpath.join(posixpath.dirname(old), entry.get("Target")))
                if entry.get("TargetMode") != "External" and led in names:
                    entry.set("Target", posixpath.relpath(names[led], posixpath.dirname(new)))
            out[rels_of(new)] = DECLARATION + _written(root)
    out = changed_parts(out, (TYPES, _typed(names)))
    return _listed_slide(out, names[slide], slides_of(parts).index(slide) + 1), names[slide]


def added_slide(parts: dict[str, bytes], at: int, text: str = "") -> tuple[dict[str, bytes], str]:
    """The parts with a new slide on the first slide's layout at place *at*, its title *text*; and
    its name."""
    first = slides_of(parts)[0]
    slide = _next_name(parts, first)
    layout = next(entry.get("Target") for entry in etree.fromstring(parts[rels_of(first)])
                  if entry.get("Type") == f"{OFFICE}/slideLayout")
    body = f"<a:r><a:t>{text}</a:t></a:r>" if text else ""
    root = element(
        '<p:sld><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr/><p:sp><p:nvSpPr><p:cNvPr id="2" name="Title 1"/><p:cNvSpPr/><p:nvPr><p:ph type="ctrTitle"/>'
        '</p:nvPr></p:nvSpPr>'
        f'<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p>{body}</a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>')
    out = {**parts, slide: DECLARATION + _written(root), rels_of(slide): DECLARATION + (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" '
        f'Type="{OFFICE}/slideLayout" Target="{layout}"/></Relationships>').encode()}
    return _listed_slide(changed_parts(out, (TYPES, _typed({first: slide}))), slide, at), slide


def commented(data: bytes) -> bytes:
    """*data* with comments as PowerPoint writes them today: one on the first four characters of slide 2's
    text, with an answer, and a resolved one on slide 5 as a whole."""
    main, commands = "http://schemas.microsoft.com/office/powerpoint/2018/8/main", "http://schemas.microsoft.com/office/"
    names = (f'xmlns:p188="{main}" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
             f'xmlns:pc="{commands}powerpoint/2013/main/command" xmlns:ac="{commands}drawing/2013/main/command"')
    said = "<p188:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{}</a:t></a:r></a:p></p188:txBody>".format
    who, answers = "{29CE71F8-0284-434F-94EF-1244F92D0D15}", "{8BBF459F-EB4B-4FD3-99A7-97DABC1298B7}"
    parts = {
        "ppt/authors.xml": f'<p188:authorLst {names}>' + "".join(
            f'<p188:author id="{id}" initials="A" name="{name}" providerId="None" userId="{name}"/>'
            for id, name in ((who, "김 검토"), (answers, "이 담당"))) + "</p188:authorLst>",
        "ppt/comments/modernComment_101_1.xml":
            f'<p188:cmLst {names}><p188:cm authorId="{who}" created="2026-12-01T09:00:00.000" '
            'id="{092519D0-81D1-4B4C-9DA3-A3FD7FD8D42E}"><ac:txMkLst><pc:docMk/><pc:sldMk cId="1" sldId="257"/>'
            '<ac:spMk id="3"/><ac:txMk cp="0" len="4"/></ac:txMkLst><p188:replyLst>'
            f'<p188:reply authorId="{answers}" created="2026-12-02T09:00:00.000" '
            f'id="{{0C319E80-807C-44F8-BF72-622C33062C1A}}">{said("네, 맞습니다")}</p188:reply></p188:replyLst>'
            f'{said("이 말이 맞나요?")}</p188:cm></p188:cmLst>',
        "ppt/comments/modernComment_104_2.xml":
            f'<p188:cmLst {names}><p188:cm authorId="{who}" created="2026-12-03T09:00:00.000" status="resolved" '
            'id="{3D3A1BAE-F487-4070-BD70-F9FA93AF6326}"><pc:sldMkLst><pc:docMk/><pc:sldMk cId="2" sldId="260"/>'
            f'</pc:sldMkLst>{said("장 전체")}</p188:cm></p188:cmLst>'}
    kind, office = "application/vnd.ms-powerpoint.{}+xml".format, "http://schemas.microsoft.com/office/2018/10/relationships/"
    tail = {TYPES: "".join(f'<Override PartName="/{name}" ContentType="{kind("comments" if "comments" in name else "authors")}"/>'
                           for name in parts) + "</Types>"}
    for rels, link, target in ((DECK_RELS, "authors", "authors.xml"),
                               (rels_of("ppt/slides/slide2.xml"), "comments", "../comments/modernComment_101_1.xml"),
                               (rels_of("ppt/slides/slide5.xml"), "comments", "../comments/modernComment_104_2.xml")):
        tail[rels] = f'<Relationship Id="rId99" Type="{office}{link}" Target="{target}"/></Relationships>'
    held = parts_of(data)
    for name, end in tail.items():
        close = end[end.rindex("</"):].encode()
        assert held[name].rstrip().endswith(close), name
        held[name] = held[name].rstrip()[:-len(close)] + end.encode()
    return zipped({**held, **{name: xml.encode() for name, xml in parts.items()}})
