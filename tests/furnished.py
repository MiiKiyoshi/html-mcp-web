"""A deck and a Word file with the parts ONLYOFFICE leaves out of what it saves, or writes in a form of its
own: embedded fonts, printer settings, a thumbnail, comments of the present kind, page numbers, and slides
whose parts are not named in the order they are shown."""
from __future__ import annotations

from tests.received import RELATIONSHIPS, WORD_DECLARATION, WORD_MAIN, WORD_NAMESPACES, sample_png, word_docx
from tests.received_pptx import commented, korean_pptx, moved_slide, parts_of, zipped

TYPES = "[Content_Types].xml"
W15 = "http://schemas.microsoft.com/office/word/2012/wordml"


def _ended(parts: dict[str, bytes], name: str, close: str, more: str) -> None:
    assert parts[name].rstrip().endswith(close.encode()), name
    parts[name] = parts[name].rstrip()[:-len(close)] + (more + close).encode()


def furnished_pptx() -> bytes:
    """Its slides are shown in the order 1, 3, 4, 5, 2, 6 to 12."""
    parts = moved_slide(parts_of(commented(korean_pptx())), "ppt/slides/slide2.xml", 4)
    parts["ppt/fonts/font1.fntdata"] = b"an embedded font" * 40
    _ended(parts, TYPES, "</Types>", '<Default Extension="fntdata" ContentType="application/x-fontdata"/>')
    _ended(parts, "ppt/_rels/presentation.xml.rels", "</Relationships>",
           f'<Relationship Id="rId77" Type="{RELATIONSHIPS}/font" Target="fonts/font1.fntdata"/>')
    deck = parts["ppt/presentation.xml"]
    at = deck.index(b"<p:notesSz")
    at = deck.index(b"/>", at) + 2
    parts["ppt/presentation.xml"] = deck[:at] + (
        b'<p:embeddedFontLst><p:embeddedFont><p:font typeface="Own Face"/><p:regular r:id="rId77"/></p:embeddedFont>'
        b"</p:embeddedFontLst>") + deck[at:]
    return zipped(parts)


def furnished_docx() -> bytes:
    text = '<w:p{}>{}<w:r><w:t xml:space="preserve">{}</w:t></w:r>{}</w:p>'.format
    field = "".join(f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>' + inner for kind, inner in (
        ("begin", '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'), ("separate", "<w:r><w:t>7</w:t></w:r>"), ("end", "")))
    body = (text("", "", "Alpha words", "")
            + text("", '<w:commentRangeStart w:id="5"/>', "Beta words", '<w:commentRangeEnd w:id="5"/><w:r><w:commentReference w:id="5"/></w:r>')
            + '<w:p><m:oMath><m:r><m:t>x+1</m:t></m:r></m:oMath></w:p>' + text("", "", "Gamma words on page ", field))
    parts = parts_of(word_docx(body, footer=text("", "", "Page ", field)))
    kinds = {"word/comments.xml": ("comments", f"{WORD_MAIN}.comments+xml"),
             "word/commentsExtended.xml": ("ext", f"{WORD_MAIN}.commentsExtended+xml"),
             "word/fontTable.xml": ("fontTable", f"{WORD_MAIN}.fontTable+xml")}
    links = {"comments": f"{RELATIONSHIPS}/comments", "fontTable": f"{RELATIONSHIPS}/fontTable",
             "ext": "http://schemas.microsoft.com/office/2011/relationships/commentsExtended"}
    parts["word/comments.xml"] = (
        f'{WORD_DECLARATION}<w:comments {WORD_NAMESPACES}><w:comment w:id="5" w:author="Kim" w:initials="K" '
        f'w:date="2026-12-01T00:00:00Z">{text(" w14:paraId=" + chr(34) + "5A5A5A5A" + chr(34), "", "Is it?", "")}</w:comment></w:comments>').encode()
    parts["word/commentsExtended.xml"] = (
        f'{WORD_DECLARATION}<w15:commentsEx xmlns:w15="{W15}"><w15:commentEx w15:paraId="5A5A5A5A" w15:done="1"/></w15:commentsEx>').encode()
    parts["word/fontTable.xml"] = (
        f'{WORD_DECLARATION}<w:fonts {WORD_NAMESPACES}><w:font w:name="Own Face"><w:embedRegular r:id="rId1" '
        'w:fontKey="{00000000-0000-0000-0000-000000000001}"/></w:font></w:fonts>').encode()
    parts["word/fonts/font1.odttf"] = b"an embedded font" * 40
    parts["word/_rels/fontTable.xml.rels"] = (
        f'{WORD_DECLARATION}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{RELATIONSHIPS}/font" Target="fonts/font1.odttf"/></Relationships>').encode()
    parts["word/printerSettings/printerSettings1.bin"] = b"a printer" * 9
    parts["docProps/thumbnail.png"] = sample_png()
    _ended(parts, TYPES, "</Types>", "".join(f'<Override PartName="/{name}" ContentType="{kind}"/>' for name, (_, kind) in kinds.items())
           + "".join(f'<Default Extension="{ending}" ContentType="{kind}"/>' for ending, kind in (
               ("odttf", "application/vnd.openxmlformats-officedocument.obfuscatedFont"), ("png", "image/png"),
               ("bin", f"{WORD_MAIN}.printerSettings"))))
    _ended(parts, "word/_rels/document.xml.rels", "</Relationships>", "".join(
        f'<Relationship Id="rId{70 + at}" Type="{links[link]}" Target="{name[5:]}"/>' for at, (name, (link, _)) in enumerate(kinds.items()))
        + f'<Relationship Id="rId80" Type="{RELATIONSHIPS}/printerSettings" Target="printerSettings/printerSettings1.bin"/>')
    _ended(parts, "_rels/.rels", "</Relationships>",
           '<Relationship Id="rId80" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail" Target="docProps/thumbnail.png"/>')
    return zipped(parts)
