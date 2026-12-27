"""What ONLYOFFICE saves of a Word file, put on the file as received (received/office.py)."""
from __future__ import annotations

import copy
import io
import zipfile

import pytest
from lxml import etree

from html_mcp_web.received import office
from html_mcp_web.received.package import ReceivedFileError
from html_mcp_web.received.save import splice_package
from tests.office_writer import W, W14, as_office, paragraph, source, text
from tests.received import field_change_docx, hard_docx, old_comments_docx, review_docx, word_docx, word_sample

THEME = '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="one"/>'
W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
P, R, T = (f"{{{W}}}{name}" for name in ("p", "r", "t"))


def saved(data: bytes, edit, before=lambda parts: None, seen=None) -> bytes:
    """The file after the owner's *edit*, by the way a save takes."""
    told = office.as_the_file(data, as_office(data, before), as_office(data, edit), seen)
    return splice_package(data, data, told, mode="editor", pristine=data).data


def words(run_text: str) -> etree._Element:
    run = etree.Element(R)
    etree.SubElement(run, T).text = run_text
    return run


def changed(before: bytes, after: bytes) -> list[str]:
    a, b = (zipfile.ZipFile(io.BytesIO(data)) for data in (before, after))
    return [name for name in dict.fromkeys([*a.namelist(), *b.namelist()])
            if name not in a.namelist() or name not in b.namelist() or a.read(name) != b.read(name)]


@pytest.mark.parametrize("data", [word_sample(), review_docx(), hard_docx(), field_change_docx()], ids=["letter", "review", "report", "field"])
def test_what_the_owner_did_not_touch_stays_as_received(data: bytes) -> None:
    assert office.as_the_file(data, as_office(data), as_office(data)) == data
    assert office.missing(data, as_office(data)) == []


def test_typing_changes_the_words_alone() -> None:
    data = word_sample()

    def typed(parts):
        paragraph(parts, "A centred").find(R).find(T).text = "A well centred paragraph about the budget."

    after = saved(data, typed)
    assert changed(data, after) == ["word/document.xml"]
    assert source(after) == source(data).replace("A centred paragraph", "A well centred paragraph")


def test_words_typed_in_a_header_go_to_the_files_header() -> None:
    data = word_sample()

    def typed(parts):
        next(parts["word/header1.xml"].iter(f"{{{W}}}t")).text = "Another letterhead"

    after = saved(data, typed)
    assert changed(data, after) == ["word/header1.xml"] and "Another letterhead" in source(after, "word/header1.xml")


def test_another_theme_is_refused_by_its_name() -> None:
    data = word_sample()

    def coloured(parts):
        parts["word/theme/theme1.xml"] = etree.fromstring(THEME.replace("one", "two"))

    with pytest.raises(ReceivedFileError, match="the colours or fonts of the theme"):
        saved(data, coloured, lambda parts: parts.__setitem__("word/theme/theme1.xml", etree.fromstring(THEME)))


def test_words_nothing_places_are_refused(monkeypatch) -> None:
    from html_mcp_web.received import office_docx

    monkeypatch.setattr(office_docx, "told", lambda o, *_: o)
    with pytest.raises(ReceivedFileError, match="in a place html-mcp does not know; nothing was saved"):
        saved(word_sample(), lambda parts: next(parts["word/header1.xml"].iter(f"{{{W}}}t")).set("x", "") or setattr(
            next(parts["word/header1.xml"].iter(f"{{{W}}}t")), "text", "lost"))


def test_a_paragraph_cut_in_two_keeps_its_look_in_both() -> None:
    data = word_sample()

    def cut(parts):
        whole = paragraph(parts, "A centred")
        rest = copy.deepcopy(whole)
        rest.set(f"{{{W14}}}paraId", "00000001")
        whole.find(R).find(T).text, rest.find(R).find(T).text = "A centred", " paragraph about the budget."
        whole.addnext(rest)

    after = saved(data, cut)
    assert [one for one in text(after) if "entred" in one or "budget" in one] == ["A centred", " paragraph about the budget."]
    assert source(after).count('<w:jc w:val="center"/>') == source(data).count('<w:jc w:val="center"/>') + 1
    assert "00000001" not in source(after)


def test_joined_paragraphs_are_one_and_what_the_editor_does_not_show_stays() -> None:
    data = word_docx('<w:p><w:r><w:t>One</w:t></w:r><w:r><w:lastRenderedPageBreak/><w:t> more</w:t></w:r></w:p>'
                     '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Two</w:t></w:r></w:p>')

    def without_page_breaks(parts):
        for one in list(parts["word/document.xml"].iter(f"{{{W}}}lastRenderedPageBreak")):
            one.getparent().remove(one)

    def joined(parts):
        without_page_breaks(parts)
        first, second = paragraph(parts, "One"), paragraph(parts, "Two")
        first.extend(second.findall(R))
        second.getparent().remove(second)

    after = saved(data, joined, without_page_breaks)
    assert text(after) == ["One moreTwo"]
    assert "lastRenderedPageBreak" in source(after) and "<w:b/>" in source(after)


def test_a_new_look_is_added_to_the_words_own() -> None:
    data = word_docx('<w:p><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hint="eastAsia"/><w:sz w:val="30"/></w:rPr><w:t>Look here</w:t></w:r></w:p>')

    def bold(parts):
        run = paragraph(parts, "Look").find(R)
        run.find(f"{{{W}}}rPr").append(etree.Element(f"{{{W}}}b"))

    assert '<w:rFonts w:ascii="Arial" w:hint="eastAsia"/><w:b/><w:sz w:val="30"/>' in source(saved(data, bold))


def test_a_comment_keeps_its_id_when_those_before_it_are_deleted() -> None:
    data = review_docx()

    def deleted(parts):
        comments, threads = parts["word/comments.xml"], parts["word/commentsExtended.xml"]
        gone = {comments[0].get(f"{{{W}}}id"), comments[1].get(f"{{{W}}}id")}  # a remark and its answer
        comments[:] = comments[2:]
        threads[:] = threads[2:]
        for name in ("RangeStart", "RangeEnd", "Reference"):
            for one in list(parts["word/document.xml"].iter(f"{{{W}}}comment{name}")):
                if one.get(f"{{{W}}}id") in gone:
                    one.getparent().remove(one)

    before, after = source(data, "word/comments.xml"), source(saved(data, deleted), "word/comments.xml")
    comments = before[before.index("<w:comment "):before.index("</w:comments>")].split("<w:comment ")[1:]
    assert [one in after for one in comments] == [False, False, True]


def test_what_is_deleted_and_back_is_the_files_own() -> None:
    data = word_sample()
    first = (data, as_office(data))

    def gone(parts):
        whole = paragraph(parts, "A centred")
        whole.getparent().remove(whole)

    without = saved(data, gone)
    assert "A centred" not in source(without)
    told = office.as_the_file(without, as_office(data, gone), first[1], first)
    assert source(splice_package(without, without, told, mode="editor").data) == source(data)


def test_a_list_with_other_numbers_is_a_new_one() -> None:
    data = word_sample()

    def bullets(parts):
        next(parts["word/numbering.xml"].iter(f"{{{W}}}numFmt")).set(f"{{{W}}}val", "bullet")

    after = saved(data, bullets)
    before, now = source(data, "word/numbering.xml"), source(after, "word/numbering.xml")
    assert now.startswith(before[:before.index("</w:abstractNum>")]) and now.count("<w:abstractNum ") == before.count("<w:abstractNum ") + 1


def test_another_document_in_the_files_place_is_refused() -> None:
    data = word_sample()

    def other(parts):
        for one in parts["word/document.xml"].iter(P):
            one.set(f"{{{W14}}}paraId", "3" + one.get(f"{{{W14}}}paraId")[1:])

    with pytest.raises(ReceivedFileError, match="another document"):
        saved(data, other)


def test_the_only_paragraph_cut_and_put_back_is_no_other_document() -> None:
    data = word_docx("<w:p><w:r><w:t>One</w:t></w:r></w:p>")

    def put_back(parts):
        only = paragraph(parts, "One")
        only.set(f"{{{W14}}}paraId", "20000009")
        only.append(words(" more"))

    assert text(saved(data, put_back)) == ["One more"]


def noted_docx() -> bytes:
    """A file of two paragraphs, the first with a footnote."""
    data = word_docx('<w:p><w:r><w:t>One</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p><w:p><w:r><w:t>Two</w:t></w:r></w:p>')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts["word/footnotes.xml"] = (f'<w:footnotes xmlns:w="{W}"><w:footnote w:id="2"><w:p><w:r><w:footnoteRef/></w:r><w:r><w:t>A note</w:t>'
                                   "</w:r></w:p></w:footnote></w:footnotes>").encode()
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"
    for name, end, entry in (
            ("[Content_Types].xml", b"</Types>", f'<Override PartName="/word/footnotes.xml" ContentType="{kind}"/>'),
            ("word/_rels/document.xml.rels", b"</Relationships>", '<Relationship Id="rId90" Type="http://schemas.openxmlformats.org/'
             'officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>')):
        parts[name] = parts[name].replace(end, entry.encode() + end)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, part in parts.items():
            archive.writestr(name, part)
    return out.getvalue()


def test_a_paragraph_with_a_note_can_be_deleted() -> None:
    data = noted_docx()

    def gone(parts):
        whole = next(one for one in parts["word/document.xml"].iter(P) if one.find(f".//{{{W}}}footnoteReference") is not None)
        whole.getparent().remove(whole)
        for note in [one for one in parts["word/footnotes.xml"] if one.find(f".//{T}") is not None]:
            note.getparent().remove(note)

    assert "footnoteReference" not in source(saved(data, gone))


def test_text_and_pictures_the_editor_does_not_show_are_named() -> None:
    data = word_sample()

    def poorer(parts):
        run = paragraph(parts, "A picture").find(f".//{{{W}}}drawing")
        run.getparent().remove(run)
        paragraph(parts, "A centred").find(R).find(T).text = "A centred"

    assert office.missing(data, as_office(data, poorer)) == ["“paragraph about the budget.”", "a picture or drawing"]


def test_a_paragraph_without_settings_gets_its_first_before_its_text() -> None:
    data = word_docx("<w:p><w:r><w:t>One</w:t></w:r></w:p>")

    def centred(parts):
        settings = etree.Element(f"{{{W}}}pPr")
        etree.SubElement(settings, f"{{{W}}}jc").set(f"{{{W}}}val", "center")
        paragraph(parts, "One").insert(0, settings)

    assert '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:t>One</w:t></w:r></w:p>' in source(saved(data, centred))


@pytest.mark.parametrize("wrap", ['w:del w:id="7" w:author="Kim" w:date="2026-12-01T00:00:00Z"', 'w:hyperlink w:anchor="here"'])
def test_what_is_put_inside_a_link_or_tracked_change_leaves_all_its_words(wrap: str) -> None:
    name = wrap.split()[0]
    kind = "delText" if name == "w:del" else "t"
    data = word_docx(f'<w:p><w:r><w:t>Before</w:t></w:r><{wrap}><w:r><w:{kind}>one two</w:{kind}></w:r></{name}></w:p>')

    def typed(parts):
        whole = next(parts["word/document.xml"].iter(f"{{{W}}}{name[2:]}"))
        rest = copy.deepcopy(whole)
        next(whole.iter(f"{{{W}}}{kind}")).text, next(rest.iter(f"{{{W}}}{kind}")).text = "one", " two"
        whole.addnext(words("here"))
        whole.getnext().addnext(rest)

    after = etree.fromstring(zipfile.ZipFile(io.BytesIO(saved(data, typed))).read("word/document.xml"))
    held = [(one.tag.split("}")[1], "".join(one.itertext())) for one in next(after.iter(P))]
    assert held == [("r", "Before"), (name[2:], "one"), ("r", "here"), (name[2:], " two")]
    ids = [one.get(f"{{{W}}}id") for one in after.iter(f"{{{W}}}del")]
    assert len(set(ids)) == len(ids)


def test_words_put_beside_others_whose_look_changes_too_take_the_new_one() -> None:
    data = word_docx("<w:p><w:r><w:t>abc</w:t></w:r></w:p>")

    def edited(parts):
        run = paragraph(parts, "abc").find(R)
        run.insert(0, etree.fromstring(f'<w:rPr xmlns:w="{W}"><w:b/></w:rPr>'))
        run.find(T).text = "Xabc"
        more = copy.deepcopy(run)
        etree.SubElement(more.find(f"{{{W}}}rPr"), f"{{{W}}}i")
        more.find(T).text = "Y"
        run.addnext(more)

    assert ("<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Xabc</w:t></w:r><w:r><w:rPr><w:b/><w:i/></w:rPr><w:t>Y</w:t></w:r></w:p>"
            in source(saved(data, edited)))


def test_a_tracked_change_of_settings_says_there_were_none() -> None:
    data = word_docx("<w:p><w:r><w:t>One</w:t></w:r></w:p>")

    def centred(parts):
        paragraph(parts, "One").insert(0, etree.fromstring(
            f'<w:pPr xmlns:w="{W}"><w:jc w:val="center"/><w:pPrChange w:id="1" w:author="Kim" w:date="2026-12-01T00:00:00Z"><w:pPr>'
            "<w:pBdr/><w:spacing/></w:pPr></w:pPrChange></w:pPr>"))

    assert 'w:date="2026-12-01T00:00:00Z"><w:pPr/></w:pPrChange>' in source(saved(data, centred)).replace(' w:id="1"', "")


def test_everything_deleted_and_back_is_the_same_document() -> None:
    data = word_docx("<w:p><w:r><w:t>One</w:t></w:r></w:p><w:p><w:r><w:t>Two</w:t></w:r></w:p>")

    def others(parts):
        for index, one in enumerate(list(parts["word/document.xml"].iter(P))):
            one.set(f"{{{W14}}}paraId", f"2000009{index}")
            one.find(f".//{T}").text = "Other"

    first = as_office(data)
    now = office.as_the_file(data, first, as_office(data, lambda parts: paragraph(parts, "Two").getparent().remove(paragraph(parts, "Two"))))
    assert office.as_the_file(now, as_office(now, others), first, (data, first)) is not None


def test_an_equation_deleted_with_the_words_around_it_is_not_kept_in_silence() -> None:
    math = "http://schemas.openxmlformats.org/officeDocument/2006/math"
    data = word_docx("<w:p><w:r><w:t>One</w:t></w:r></w:p><w:p><m:oMath><m:r><m:t>x+1</m:t></m:r></m:oMath></w:p>")

    def alone(parts):
        for one in list(parts["word/document.xml"].iter(f"{{{math}}}oMath")):
            whole = etree.Element(f"{{{math}}}oMathPara")
            one.getparent().replace(one, whole)
            whole.append(one)

    def typed_over(parts):
        alone(parts)
        whole = parts["word/document.xml"].find(f".//{{{math}}}oMathPara").getparent()
        whole.getparent().remove(whole)
        paragraph(parts, "One").find(R).find(T).text = "O typed"

    with pytest.raises(ReceivedFileError, match="an equation"):
        saved(data, typed_over, alone)


def test_a_comment_without_a_paragraph_id_is_not_resolved_in_silence() -> None:
    entries = "".join(f'<w15:commentEx w15:paraId="{number:08X}" w15:done="{{}}"/>' for number in (1, 2, 3))

    def threads(*done):
        return lambda parts: parts.__setitem__("word/commentsExtended.xml", etree.fromstring(
            f'<w15:commentsEx xmlns:w15="{W15}">{entries.format(*done)}</w15:commentsEx>'))

    with pytest.raises(ReceivedFileError, match="write an answer to it as well"):
        saved(old_comments_docx(), threads(1, 0, 0), threads(0, 0, 0))


@pytest.mark.parametrize("done", ["0", "1"])
def test_an_answer_to_a_comment_without_a_paragraph_id_knows_its_comment(done: str) -> None:
    data = old_comments_docx()

    def answered(parts):
        root = parts["word/comments.xml"]
        answer = copy.deepcopy(root[0])
        answer.set(f"{{{W}}}id", "77")
        for one in answer.iter(P):
            one.set(f"{{{W14}}}paraId", "00000077")
        next(answer.iter(T)).text = "An answer"
        root.append(answer)
        parts["word/commentsExtended.xml"] = etree.fromstring(
            f'<w15:commentsEx xmlns:w15="{W15}"><w15:commentEx w15:paraId="00000001" w15:done="{done}"/>'
            f'<w15:commentEx w15:paraId="00000004" w15:paraIdParent="00000001" w15:done="0"/></w15:commentsEx>')

    with zipfile.ZipFile(io.BytesIO(saved(data, answered))) as archive:
        comments = etree.fromstring(archive.read("word/comments.xml"))
        state = etree.fromstring(archive.read("word/commentsExtended.xml"))
    parent = next(one.get(f"{{{W15}}}paraIdParent") for one in state if one.get(f"{{{W15}}}paraIdParent"))
    assert parent == comments[0].findall(P)[-1].get(f"{{{W14}}}paraId")
    states = {one.get(f"{{{W15}}}paraId"): one.get(f"{{{W15}}}done") for one in state}
    assert states.get(parent, "0") == done


def test_a_moved_passage_that_comes_back_ends_where_it_began() -> None:
    data = review_docx()

    def without(parts):
        for one in [one for one in parts["word/document.xml"].iter(P)
                    if one.find(f"{{{W}}}moveToRangeStart") is not None or one.find(f"{{{W}}}moveFromRangeStart") is not None]:
            one.getparent().remove(one)

    first = as_office(data)
    now = office.as_the_file(data, first, as_office(data, without))

    def typed(parts):
        for one in parts["word/document.xml"].iter(P):
            if one.find(f"{{{W}}}moveToRangeStart") is not None or one.find(f"{{{W}}}moveFromRangeStart") is not None:
                one.append(words("more"))

    after = etree.fromstring(zipfile.ZipFile(io.BytesIO(
        office.as_the_file(now, as_office(data, without), as_office(data, typed), (data, first)))).read("word/document.xml"))
    for kind in ("moveFrom", "moveTo"):
        starts, ends = ([one.get(f"{{{W}}}id") for one in after.iter(f"{{{W}}}{kind}Range{end}")] for end in ("Start", "End"))
        assert len(starts) == 1 and starts == ends


def test_words_lost_beside_words_written_are_refused(monkeypatch) -> None:
    from html_mcp_web.received import office_docx

    data = word_sample()

    def edited(*texts):
        def edit(parts):
            next(parts["word/header1.xml"].iter(T)).text = "Read otherwise than the file has it"
            for one, more in zip(list(parts["word/document.xml"].iter(T)), texts):
                one.text += more
        return edit

    partly = office.as_the_file(data, as_office(data, edited()), as_office(data, edited(" more")))
    monkeypatch.setattr(office_docx, "told", lambda *_: partly)
    with pytest.raises(ReceivedFileError, match="in a place html-mcp does not know"):
        office.as_the_file(data, as_office(data, edited()), as_office(data, edited(" more", " and more")))


@pytest.mark.parametrize("line", ["<w:cr/>", '<w:br w:type="textWrapping"/>'])
def test_a_line_break_written_in_another_way_is_not_doubled_by_a_new_look(line: str) -> None:
    data = word_docx(f"<w:p><w:r><w:t>One</w:t></w:r><w:r>{line}</w:r><w:r><w:t>two</w:t></w:r></w:p>")

    def as_br(parts):  # what the editor makes of it
        for one in [*parts["word/document.xml"].iter(f"{{{W}}}cr", f"{{{W}}}br")]:
            one.getparent().replace(one, etree.Element(f"{{{W}}}br"))

    def slanted(parts):
        as_br(parts)
        for run in parts["word/document.xml"].iter(R):
            run.insert(0, etree.fromstring(f'<w:rPr xmlns:w="{W}"><w:i/></w:rPr>'))

    after = source(saved(data, slanted, as_br))
    assert after.count("<w:cr") + after.count("<w:br") == 1 and after.count("<w:i/>") > 0


RUBY = ('<w:ruby><w:rubyPr><w:rubyAlign w:val="center"/></w:rubyPr><w:rt><w:r><w:t>up</w:t></w:r></w:rt>'
        "<w:rubyBase><w:r><w:t>base</w:t></w:r></w:rubyBase></w:ruby>")
WINGDINGS = f'<w:rPr xmlns:w="{W}"><w:rFonts w:ascii="Wingdings" w:hAnsi="Wingdings"/>%s</w:rPr>'


def otherwise(inside: str, shown: str):
    """A paragraph with *inside*, and what makes *shown* of it as the editor does, with and without a new look."""
    data = word_docx(f"<w:p><w:r><w:t>One</w:t></w:r><w:r>{inside}</w:r><w:r><w:t>two</w:t></w:r></w:p><w:p><w:r><w:t>Next.</w:t></w:r></w:p>")

    def as_shown(parts):
        run = parts["word/document.xml"].findall(f".//{{{W}}}p/{R}")[1]
        run[:] = list(etree.fromstring(f'<w:r xmlns:w="{W}">{shown}</w:r>'))

    def slanted(parts):
        as_shown(parts)
        for run in parts["word/document.xml"].findall(f".//{{{W}}}p/{R}")[:3]:
            if run.find(f"{{{W}}}rPr") is None:
                run.insert(0, etree.Element(f"{{{W}}}rPr"))
            etree.SubElement(run.find(f"{{{W}}}rPr"), f"{{{W}}}i")

    def without(parts):
        as_shown(parts)
        run = parts["word/document.xml"].findall(f".//{{{W}}}p/{R}")[1]
        run.getparent().remove(run)

    return data, as_shown, slanted, without


@pytest.mark.parametrize("inside, shown, kept", [
    ('<w:sym w:font="Wingdings" w:char="F0FC"/>', (WINGDINGS % "") + "<w:t>\u00fc</w:t>", "<w:sym "),
    ("<w:t>a\tb</w:t>", "<w:t>a</w:t><w:tab/><w:t>b</w:t>", "<w:tab/>"),
])
def test_what_the_editor_writes_in_another_way_is_changed_and_deleted_and_never_doubled(inside: str, shown: str, kept: str) -> None:
    data, as_shown, slanted, without = otherwise(inside, shown)
    after = source(saved(data, slanted, as_shown))
    assert after.count(kept) == 1 and "<w:i/>" in after
    assert "\u00fc" not in after and "\t" not in after
    assert text(saved(data, without, as_shown))[0] == "Onetwo" and kept not in source(saved(data, without, as_shown))
    assert saved(data, as_shown, as_shown) == data


@pytest.mark.parametrize("inside, shown", [(RUBY, "<w:t>base</w:t>"), ('<w:sym w:font="Symbol" w:char="2192"/>', "<w:t>\u0192</w:t>")])
def test_what_the_editor_shows_in_part_is_not_changed(inside: str, shown: str) -> None:
    data, as_shown, slanted, without = otherwise(inside, shown)
    for edit in (slanted, without):
        with pytest.raises(ReceivedFileError, match="shows in part"):
            saved(data, edit, as_shown)


def test_a_form_field_whose_words_get_a_new_look_stays_the_files() -> None:
    settings = '<w:sdtPr><w:id w:val="7"/><w:text/></w:sdtPr>'
    data = word_docx(f"<w:p><w:r><w:t>Name</w:t></w:r><w:sdt>{settings}<w:sdtContent><w:r><w:t>inner</w:t></w:r></w:sdtContent></w:sdt></w:p>")

    def as_shown(parts):  # the editor writes settings of its own
        held = parts["word/document.xml"].find(f".//{{{W}}}sdtPr")
        held.remove(held.find(f"{{{W}}}text"))
        held.insert(0, etree.fromstring('<w15:appearance xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml" w15:val="boundingBox"/>'))
        etree.SubElement(held, f"{{{W}}}rPr")

    def slanted(parts):
        as_shown(parts)
        root = parts["word/document.xml"]
        etree.SubElement(root.find(f".//{{{W}}}sdtPr/{{{W}}}rPr"), f"{{{W}}}i")
        root.find(f".//{{{W}}}sdtContent/{R}").insert(0, etree.fromstring(f'<w:rPr xmlns:w="{W}"><w:i/></w:rPr>'))

    after = source(saved(data, slanted, as_shown))
    assert settings in after and after.count("<w:i/>") == 1


def test_a_list_the_editor_left_without_a_definition_is_no_obstacle() -> None:
    data = review_docx()

    def emptied(parts):
        num = parts["word/numbering.xml"].find(f"{{{W}}}num")
        num.remove(num.find(f"{{{W}}}abstractNumId"))

    def typed(parts):
        emptied(parts)
        next(one for one in parts["word/document.xml"].iter(T) if one.text and one.text.strip()).text += " more"

    assert " more" in source(saved(data, typed))


def test_a_tracked_change_of_look_cut_in_two_has_a_number_for_each_half() -> None:
    data = word_docx('<w:p><w:r><w:rPr><w:b/><w:rPrChange w:id="108" w:author="Kim" w:date="2026-12-01T00:00:00Z"><w:rPr/>'
                     "</w:rPrChange></w:rPr><w:t>bolder</w:t></w:r></w:p>")

    def raised(parts):
        first = next(parts["word/document.xml"].iter(R))
        rest = copy.deepcopy(first)
        first.find(T).text, rest.find(T).text = "bold", "er"
        etree.SubElement(rest.find(f"{{{W}}}rPr"), f"{{{W}}}vertAlign").set(f"{{{W}}}val", "superscript")
        rest.find(f"{{{W}}}rPr").append(rest.find(f"{{{W}}}rPr/{{{W}}}rPrChange"))
        first.addnext(rest)

    after = etree.fromstring(zipfile.ZipFile(io.BytesIO(saved(data, raised))).read("word/document.xml"))
    ids = [one.get(f"{{{W}}}id") for one in after.iter(f"{{{W}}}rPrChange")]
    assert len(ids) == 2 == len(set(ids)) and "108" in ids


def test_a_tracked_change_cut_in_two_does_not_take_the_number_of_the_next() -> None:
    ins = '<w:ins w:id="{}" w:author="Kim" w:date="2026-12-01T00:00:00Z"><w:r><w:t xml:space="preserve">{}</w:t></w:r></w:ins>'
    data = word_docx(f"<w:p>{ins.format(121, 'new row')}{ins.format(122, '100')}</w:p>")

    def typed(parts):
        first = next(parts["word/document.xml"].iter(f"{{{W}}}ins"))
        rest = copy.deepcopy(first)
        next(first.iter(T)).text, next(rest.iter(T)).text = "new ", "row"
        first.addnext(words("typed"))
        first.getnext().addnext(rest)

    after = etree.fromstring(zipfile.ZipFile(io.BytesIO(saved(data, typed))).read("word/document.xml"))
    ids = [one.get(f"{{{W}}}id") for one in after.iter(f"{{{W}}}ins")]
    assert len(ids) == 3 == len(set(ids)) and "".join(one.text for one in after.iter(T)) == "new typedrow100"
