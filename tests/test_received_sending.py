"""What a copy for sending keeps from the reader it is sent to: what is gone from the text of the file is
gone from the copy too, or named."""
from __future__ import annotations

import re

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.received.sending import cleaned  # noqa: E402
from tests.received import RELATIONSHIPS, hangul_sample, review_docx, sample_png, word_docx  # noqa: E402
from tests.test_received_save import parts_of  # noqa: E402

RELS, TYPES, DOCUMENT = "word/_rels/document.xml.rels", "[Content_Types].xml", "word/document.xml"
PREVIEW, IMAGE, LIST, SECTION = "Preview/PrvText.txt", "Preview/PrvImage.png", "Contents/content.hpf", "Contents/section0.xml"


def packed(parts: dict[str, bytes]) -> bytes:
    """*parts* as a package, one the sample did not have included."""
    from tests.received import _zip

    return _zip([(name, data, 0 if name == "mimetype" else 8) for name, data in parts.items()])


def with_type(parts: dict[str, bytes], name: str, kind: str) -> None:
    parts[TYPES] = parts[TYPES].replace(b"</Types>", f'<Override PartName="/{name}" ContentType="{kind}"/></Types>'.encode())


def related(parts: dict[str, bytes], rels: str, id: str, kind: str, target: str) -> None:
    parts[rels] = parts[rels].replace(b"</Relationships>",
                                      f'<Relationship Id="{id}" Type="{kind}" Target="{target}"/></Relationships>'.encode())


@pytest.mark.parametrize("sample", [review_docx, hangul_sample],
                         ids=["docx", "hwpx"])
def test_a_file_with_nothing_left_over_is_sent_as_it_is(sample):
    data = sample()
    assert cleaned(data) == (data, [])


def test_a_picture_no_longer_in_the_word_file_is_not_in_the_copy():
    parts = parts_of(review_docx())
    parts["word/media/old.png"] = sample_png()
    related(parts, RELS, "rId77", f"{RELATIONSHIPS}/image", "media/old.png")
    parts["word/media/nobody.png"] = sample_png()
    related(parts, RELS, "rId78", f"{RELATIONSHIPS}/hyperlink", "https://secret.example/" + '" TargetMode="External')
    out, _ = cleaned(packed(parts))
    now = parts_of(out)
    assert set(now) == set(parts) - {"word/media/old.png", "word/media/nobody.png"}
    assert b"old.png" not in now[RELS] and b"secret" not in now[RELS] and b"media/a.png" in now[RELS]
    # Nothing else moved.
    assert all(now[name] == parts[name] for name in now if name != RELS)


def test_the_thumbnail_and_what_nobody_wrote_leave_the_word_copy():
    parts = parts_of(review_docx())
    parts["docProps/thumbnail.png"] = sample_png()
    related(parts, "_rels/.rels", "rId9", "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail",
            "docProps/thumbnail.png")
    parts["word/people.xml"] = parts["word/people.xml"].replace(
        b"</w15:people>", '<w15:person w15:author="남은이"/></w15:people>'.encode())
    # Comment 3's words are gone from the text, its entries are not.
    parts[DOCUMENT] = re.sub(rb'<w:commentRange(?:Start|End) w:id="3"/>|<w:r>(?:(?!</w:r>).)*<w:commentReference w:id="3"/></w:r>', b"",
                             parts[DOCUMENT])
    out, _ = cleaned(packed(parts))
    now = parts_of(out)
    assert "docProps/thumbnail.png" not in now and b"thumbnail" not in now["_rels/.rels"]
    assert "남은이" not in now["word/people.xml"].decode() and "최검토" in now["word/people.xml"].decode()
    assert "확인했습니다" not in now["word/comments.xml"].decode() and "네, 고치겠습니다" in now["word/comments.xml"].decode()
    assert b"00000053" not in now["word/commentsExtended.xml"] and b"00000053" not in now["word/commentsIds.xml"]
    assert b"00000052" in now["word/commentsExtended.xml"] and b"00000052" in now["word/commentsIds.xml"]


def test_an_answer_word_anchors_nowhere_stays_with_its_comment():
    parts = parts_of(review_docx())
    parts[DOCUMENT] = re.sub(rb'<w:commentRange(?:Start|End) w:id="2"/>|<w:r>(?:(?!</w:r>).)*<w:commentReference w:id="2"/></w:r>', b"",
                             parts[DOCUMENT])
    data = packed(parts)
    assert cleaned(data)[0] == data


def test_a_footnote_whose_mark_is_gone_leaves_the_word_copy():
    parts = parts_of(word_docx('<w:p><w:r><w:t>글</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>'))
    head = parts[DOCUMENT].split(b"<w:body>")[0].replace(b"w:document", b"w:footnotes")
    notes = "".join(f'<w:footnote w:id="{id}"{kind}><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:footnote>' for id, kind, text in (
        (0, ' w:type="separator"', ""), (2, "", "남은 각주"), (3, "", "지운 각주")))
    parts["word/footnotes.xml"] = head + notes.encode() + b"</w:footnotes>"
    with_type(parts, "word/footnotes.xml", "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml")
    related(parts, RELS, "rId50", f"{RELATIONSHIPS}/footnotes", "footnotes.xml")
    now = parts_of(cleaned(packed(parts))[0])["word/footnotes.xml"].decode()
    assert "남은 각주" in now and "separator" in now and "지운 각주" not in now


def test_what_may_hold_older_words_in_a_word_file_is_named():
    parts = parts_of(review_docx())
    parts["customXml/item1.xml"] = "<내용>옛 값</내용>".encode()
    related(parts, RELS, "rId60", f"{RELATIONSHIPS}/customXml", "../customXml/item1.xml")
    parts["word/embeddings/book.xlsx"] = b"PK"
    parts[TYPES] = parts[TYPES].replace(b"<Override", b'<Default Extension="xlsx" ContentType="application/x"/><Override', 1)
    related(parts, RELS, "rId61", f"{RELATIONSHIPS}/package", "embeddings/book.xlsx")
    parts[DOCUMENT] = parts[DOCUMENT].replace(b"</w:body>", b'<w:p><w:r><w:object><o:OLEObject xmlns:o="urn:schemas-microsoft-com:office:'
                                              b'office" r:id="rId61"/></w:object></w:r></w:p></w:body>')
    data = packed(parts)
    out, named = cleaned(data)
    assert out == data and len(named) == 2
    assert any("custom" in line for line in named) and any("embedded" in line and "book.xlsx" in line for line in named)


def hangul(preview: str | None = None) -> dict[str, bytes]:
    parts = parts_of(hangul_sample())
    if preview is not None:
        parts[PREVIEW] = preview.encode()
    return parts


def test_the_hangul_preview_is_that_of_the_text_as_it_is_now():
    parts = hangul("공문 제목\r\n지운 금액 7,000만 원\r\n둘째 문단: 예산 검토\r\n")
    parts[IMAGE] = sample_png()
    out, _ = cleaned(packed(parts))
    now = parts_of(out)
    assert IMAGE not in now
    said = now[PREVIEW].decode()
    assert "7,000" not in said and said.startswith("공문 제목\r\n") and "<이름><김철수><나이>" in said
    assert all(now[name] == parts[name] for name in now if name != PREVIEW)


def test_a_hangul_preview_that_says_what_the_text_says_stays():
    parts = hangul("공문 제목\r\n<이름><김철수>\r\n마지막 문단입니다.")
    data = packed(parts)
    assert cleaned(data)[0] == data


def test_a_picture_no_longer_in_the_hangul_file_is_not_in_the_copy():
    parts = hangul()
    item = re.search(rb'<opf:item [^>]*href="BinData/[^>]*/>', parts[LIST]).group(0)
    name = re.search(rb'href="([^"]*)"', item).group(1)
    parts["BinData/image9.png"] = sample_png()
    parts["BinData/image8.png"] = sample_png()
    parts[LIST] = parts[LIST].replace(item, item + item.replace(b"image1", b"image9").replace(name, b"BinData/image9.png"))
    out, _ = cleaned(packed(parts))
    now = parts_of(out)
    assert set(now) == set(parts) - {"BinData/image8.png", "BinData/image9.png"} and name.decode() in now
    assert b"image9" not in now[LIST] and item in now[LIST]


def test_struck_out_words_stay_out_of_the_hangul_preview():
    from tests.received import tracked_hwpx

    parts = parts_of(tracked_hwpx())
    parts[PREVIEW] = "본문 지운말 첫째".encode()
    said = parts_of(cleaned(packed(parts))[0])[PREVIEW].decode()
    assert "지운말" not in said and "넣은말첫째" in said
