"""Review written into a received file: tracked changes proposed, accepted and rejected, comments and
memos, and a picture replaced, each as only its own lines.

The Word and Hangul edits are what the editors' own libraries wrote (tests/record_review.py), spliced
as an agent's batch is: each from a fresh load of the file. What a file says is read here by reading()
and threads(), which share nothing with the splice's own checks."""
from __future__ import annotations

import io
import json
import re

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.docx_import import W, W14  # noqa: E402
from html_mcp_web.received.graft import SpliceConflict  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.save import Rewrite, splice_package  # noqa: E402
from tests import received  # noqa: E402
from tests.received import changed_blocks, entries, review_docx, word_sample, zip_report  # noqa: E402
from tests.record_review import EDITS, RECORD, play  # noqa: E402
from tests.test_received_save import as_editor_writes, edited, parts_of, saved, zipped  # noqa: E402

DOCUMENT, COMMENTS, EXTENDED = "word/document.xml", "word/comments.xml", "word/commentsExtended.xml"
RELS, TYPES = "word/_rels/document.xml.rels", "[Content_Types].xml"
W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
RECORDED = json.loads(RECORD.read_text("utf-8"))


def file_of(start: str) -> bytes:
    """The file a recorded edit starts from (record_review.EDITS)."""
    return spliced(start.removeprefix("after:")).data if start.startswith("after:") else getattr(received, start)()


def outputs(name: str) -> tuple[bytes, bytes, bytes]:
    """The file the recorded edit *name* is made in, and the editor's output before and after it."""
    o = file_of(EDITS[name][0])
    return o, *play(name, RECORDED, o)


def spliced(name: str, **options):
    return splice_package(*outputs(name), mode="editor", **options)


def reading(data: bytes, part: str = DOCUMENT) -> list:
    """What the Word part says, in order: its text with the tracked changes it stands in (kind and
    author), each paragraph with what is tracked of its mark, each row with what is tracked of it,
    and each comment mark, bookmark, field and picture."""
    root = etree.fromstring(parts_of(data)[part])

    def w(*names):
        return [f"{{{W}}}{name}" for name in names]

    def tracked(marks):
        return [(etree.QName(mark).localname, mark.get(f"{{{W}}}author")) for mark in marks
                if mark.tag in w("ins", "del", "moveFrom", "moveTo", "rPrChange")]

    out = []
    for node in root.iter(etree.Element):
        name = etree.QName(node).localname
        inside = tracked(node.iterancestors())
        if node.tag in w("t", "delText", "instrText"):
            looks = tracked(node.getparent().iterfind(f"{{{W}}}rPr/*"))
            if out and out[-1][0] == name and out[-1][2:] == (inside, looks):
                out[-1] = (name, out[-1][1] + (node.text or ""), inside, looks)
            else:
                out.append((name, node.text or "", inside, looks))
        elif node.tag in w("p"):
            out.append((name, tracked(node.iterfind(f"{{{W}}}pPr/{{{W}}}rPr/*"))))
        elif node.tag in w("tr"):
            out.append((name, tracked(node.iterfind(f"{{{W}}}trPr/*"))))
        elif node.tag in w("commentRangeStart", "commentRangeEnd", "commentReference", "bookmarkStart", "bookmarkEnd",
                           "fldChar", "drawing", "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart",
                           "moveToRangeEnd"):
            out.append((name, node.get(f"{{{W}}}id"), node.get(f"{{{W}}}fldCharType"), inside))
    return out


def threads(data: bytes) -> list:
    """The comments of a Word file: id, author, text, the id of the comment it answers, and whether it is resolved."""
    parts = parts_of(data)
    if COMMENTS not in parts:
        return []
    states = {entry.get(f"{{{W15}}}paraId"): entry for entry in etree.fromstring(parts[EXTENDED])} \
        if EXTENDED in parts else {}
    comments = list(etree.fromstring(parts[COMMENTS]))
    last = {comment.findall(f"{{{W}}}p")[-1].get(f"{{{W14}}}paraId"): comment.get(f"{{{W}}}id") for comment in comments}
    out = []
    for comment in comments:
        state = states.get(comment.findall(f"{{{W}}}p")[-1].get(f"{{{W14}}}paraId"))
        out.append((comment.get(f"{{{W}}}id"), comment.get(f"{{{W}}}author"), "".join(t.text or "" for t in comment.iter(f"{{{W}}}t")),
                    last.get(state.get(f"{{{W15}}}paraIdParent")) if state is not None else None,
                    state is not None and state.get(f"{{{W15}}}done") == "1"))
    assert set(states) <= set(last)
    return out


WORD_EDITS = [name for name, (start, _) in EDITS.items() if start.endswith(("_docx", "word_sample"))]
#: The parts an edit may add, and with them the lists of links and types.
ADDED = {"first_comment": [COMMENTS, EXTENDED], "reply_old": [EXTENDED], "resolve_old": [EXTENDED]}


@pytest.mark.parametrize("name", WORD_EDITS)
def test_each_review_edit_gives_the_editors_words_marks_and_authors(name):
    o, n0, n1 = outputs(name)
    out = splice_package(o, n0, n1, mode="editor")
    assert reading(o) == reading(n0)  # the editor shows every mark of this file
    assert reading(out.data) == reading(n1) and threads(out.data) == threads(n1)
    assert (reading(n1), threads(n1)) != (reading(o), threads(o)) or name in ("accept_format",)
    report = zip_report(o, out.data)
    assert set(report["changed"]) <= {DOCUMENT, COMMENTS, EXTENDED, *((RELS, TYPES) if name in ADDED else ())}
    assert report["removed"] == [] and report["order_kept"]
    assert report["added"] == ADDED.get(name, [])


def marks(data: bytes) -> dict:
    """Every tracked change, comment mark, bookmark, field and picture of the document, by what names it."""
    root = etree.fromstring(parts_of(data)[DOCUMENT])
    found: dict = {}
    for node in root.iter(etree.Element):
        name = etree.QName(node).localname
        if node.get(f"{{{W}}}id") is not None:
            found[name, node.get(f"{{{W}}}id")] = dict(node.attrib)
        elif name in ("fldChar", "instrText", "drawing"):
            found[name, sum(key[0] == name for key in found)] = etree.tostring(node)
    return found


#: The marks an edit takes away, by w:id; any other edit takes none.
TAKEN = {"accept_deletion": {101}, "reject_deletion": {101}, "accept_insertion": {102}, "reject_insertion": {102},
         "accept_replacement": {101, 102}, "reject_replacement": {101, 102}, "accept_lee": {103}, "reject_lee": {103},
         "accept_deleted_paragraph": {104, 105}, "reject_deleted_paragraph": {104, 105},
         "accept_inserted_paragraph": {106, 107}, "reject_inserted_paragraph": {106, 107},
         "accept_format": {108}, "reject_format": {108}, "accept_all": set(range(101, 116)),
         "reject_all": set(range(101, 116)), "delete_comment": {1, 2}, "delete_commented_words": {1, 2},
         "accept_field": {1}, "reject_field": {1},
         **{f"{verb}_{move}": set(range(109, 113)) for verb in ("accept", "reject") for move in ("move_from", "move_to")},
         **{f"{verb}_row": {113, 114, 115} for verb in ("accept", "reject")}}


@pytest.mark.parametrize("name", WORD_EDITS)
def test_every_other_mark_field_and_picture_is_still_there(name):
    o = file_of(EDITS[name][0])
    had, has = marks(o), marks(spliced(name).data)
    gone = {key for key in had if has.get(key) != had[key]}
    if name == "reject_field":  # the inserted words hold the field
        gone = {key for key in gone if key[0] not in ("fldChar", "instrText")}
    assert {key[1] for key in gone} == {str(id) for id in TAKEN.get(name, ())}


def test_an_insertion_holding_a_field_is_accepted_and_rejected():
    accepted, rejected = (parts_of(spliced(name).data)[DOCUMENT] for name in ("accept_field", "reject_field"))
    assert accepted.count(b"<w:fldChar") == 3 and b"<w:ins " not in accepted
    assert b"fldChar" not in rejected and b"<w:t>See page</w:t>" in rejected


def test_comments_without_ids_get_the_ones_a_thread_needs():
    for name in ("reply_old", "resolve_old"):
        before, after = parts_of(file_of("old_comments_docx")), parts_of(spliced(name).data)
        named = re.findall(rb'w14:paraId="(\w+)"', after[COMMENTS])
        states = re.findall(rb'w15:paraId="(\w+)"', after[EXTENDED])
        assert set(states) <= set(named) and len(set(named)) == len(named)
        text = re.sub(rb' w14:paraId="\w+"', b"", after[COMMENTS])
        assert text.startswith(before[COMMENTS][:before[COMMENTS].rindex(b"</w:comments>")])


def test_a_comments_part_taken_while_its_comments_are_referred_to_is_refused():
    o = review_docx()
    n0 = as_editor_writes(o)
    n1 = {name: data for name, data in edited(n0, DOCUMENT, "마지막 문단", "맨 끝 문단").items() if name != COMMENTS}
    with pytest.raises(ReceivedFileError, match="commentReference=1"):
        saved(o, n0, n1)


#: The body blocks each edit may change; another edit changes one.
SEVERAL = {"propose_two": [0, 12], "accept_deleted_paragraph": None, "reject_inserted_paragraph": None,
           "accept_all": None, "reject_all": None, "type_beside_marks": [1, 8, 11], "resolve": [], "reopen": [], "resolve_old": [],
           "edit_comment": [], "accept_move_from": None, "accept_move_to": None, "reject_move_from": None,
           "reject_move_to": None}


@pytest.mark.parametrize("name", [name for name in WORD_EDITS if SEVERAL.get(name, []) is not None])
def test_a_review_edit_changes_only_its_own_blocks(name):
    o = file_of(EDITS[name][0])
    blocks = changed_blocks(o, spliced(name).data, DOCUMENT, "docx")
    assert blocks == SEVERAL[name] if name in SEVERAL else len(blocks) == 1, blocks


def test_a_rejected_proposal_gives_the_received_bytes_back():
    o = review_docx()
    proposed, n0, n1 = outputs("reject_own")
    assert parts_of(proposed)[DOCUMENT] != parts_of(o)[DOCUMENT]
    out = splice_package(proposed, n0, n1, mode="editor", pristine=o)
    assert out.data == o
    # Without the received file the words are the same, in the pieces the proposal cut them into.
    again = splice_package(proposed, n0, n1, mode="editor")
    assert reading(again.data) == reading(o) and parts_of(again.data)[DOCUMENT] != parts_of(o)[DOCUMENT]


def test_a_rejected_proposal_leaves_no_trace_below_a_new_paragraph():
    o = review_docx()
    new = '<w:p><w:r><w:t>A new first paragraph.</w:t></w:r></w:p>'
    proposed, n0, n1 = (zipped(edited(parts_of(data), DOCUMENT, "<w:body>", f"<w:body>{new}"))
                        for data in outputs("reject_own"))
    out = splice_package(proposed, n0, n1, mode="editor", pristine=o)
    assert parts_of(out.data)[DOCUMENT] == edited(parts_of(o), DOCUMENT, "<w:body>", f"<w:body>{new}")[DOCUMENT]


def test_a_first_comment_adds_its_two_parts():
    import docx

    o = word_sample()
    out = spliced("first_comment")
    assert sorted(out.added) == [COMMENTS, EXTENDED]
    assert threads(out.data) == [("0", "Agent", "Which quarter?", None, False)]
    parts = parts_of(out.data)
    for name, kind in (("comments", b"relationships/comments\""), ("commentsExtended", b"relationships/commentsExtended\"")):
        assert len(re.findall(rb"<Relationship [^>]*%s[^>]*>" % kind, parts[RELS])) == 1
        assert len(re.findall(rb'<Override [^>]*/word/%s\.xml[^>]*>' % name.encode(), parts[TYPES])) == 1
    assert docx.Document(io.BytesIO(out.data)).paragraphs[0].text == "Quarterly letter"
    # The file has no styles for comments: none is named.
    assert b"w:pStyle" not in parts[COMMENTS] and b"w:rStyle" not in parts[COMMENTS]
    assert b'w:val="CommentText"' in parts_of(spliced("reply").data)[COMMENTS]
    assert zip_report(o, out.data)["lines"][DOCUMENT] <= 14


def test_the_comment_parts_stay_when_their_last_comment_goes_and_take_the_next():
    gone = spliced("delete_last_comment")
    parts = parts_of(gone.data)
    assert threads(gone.data) == [] and COMMENTS in parts and EXTENDED in parts
    assert reading(gone.data) == reading(word_sample())
    again = spliced("comment_again")
    assert threads(again.data) == [("0", "Agent", "And this?", None, False)] and again.added == []
    assert parts_of(again.data)[RELS] == parts[RELS] and parts_of(again.data)[TYPES] == parts[TYPES]


def test_a_comment_after_the_last_one_went_in_the_same_editor_session():
    """The editor drops the parts with the last comment and adds them again with the next; the file kept them."""
    o, n0, n1 = outputs("first_comment")
    first = splice_package(o, n0, n1, mode="editor")
    gone = splice_package(first.data, n1, n0, mode="editor", known=first.maps)
    assert threads(gone.data) == [] and COMMENTS in parts_of(gone.data)
    back = splice_package(gone.data, n0, n1, mode="editor", known=gone.maps)
    assert threads(back.data) == threads(first.data) and back.added == []
    assert parts_of(back.data)[RELS] == parts_of(first.data)[RELS]


def test_deleting_commented_words_takes_the_comment_along():
    o = review_docx()
    out = spliced("delete_commented_words")
    assert [thread[0] for thread in threads(out.data)] == ["3"]
    received_3 = re.search(rb'<w:comment w:id="3".*?</w:comment>', parts_of(o)[COMMENTS]).group(0)
    assert received_3 in parts_of(out.data)[COMMENTS]
    assert b'<w15:commentEx w15:paraId="00000053" w15:done="1"/>' in parts_of(out.data)[EXTENDED]
    for name in ("word/commentsIds.xml", "word/people.xml"):
        assert parts_of(out.data)[name] == parts_of(o)[name]
    assert any("comment" in note and "최검토" in note and "이작성" in note for note in out.notes), out.notes


def test_a_comment_under_a_number_the_file_uses_is_refused():
    """A comment made on an older revision, whose number another comment of the file has since."""
    o, n0, n1 = outputs("reply")
    later = splice_package(*outputs("comment"), mode="editor").data
    assert [thread[0] for thread in threads(later)] == ["1", "2", "3", "4"]
    with pytest.raises(ReceivedFileError, match="comment 4"):
        splice_package(later, n0, n1, mode="editor")


@pytest.mark.parametrize("name", [name for name in WORD_EDITS if name not in ADDED])
def test_undoing_a_review_batch_in_file_mode(name):
    o = file_of(EDITS[name][0])
    after = spliced(name).data
    undone = splice_package(after, after, o, mode="file", pristine=o)
    assert undone.data == o


def test_undoing_a_proposal_whose_paragraph_changed_since_is_a_conflict():
    o, after = review_docx(), spliced("propose_replace").data
    since = zipped(edited(parts_of(after), DOCUMENT, " 첫 문단이다.", " 첫째 문단이다."))
    with pytest.raises(SpliceConflict, match="b0"):
        splice_package(since, after, o, mode="file")


def test_undoing_a_first_comment_takes_it_out_of_both_parts():
    o, after = word_sample(), spliced("first_comment").data
    undone = splice_package(after, after, o, mode="file", pristine=o)
    assert reading(undone.data) == reading(o) and threads(undone.data) == []
    assert parts_of(undone.data)[DOCUMENT] == parts_of(o)[DOCUMENT]


def test_undoing_a_comment_changed_since_is_a_conflict_and_another_comment_stays():
    o, after = review_docx(), spliced("comment").data
    since = zipped(edited(parts_of(after), COMMENTS, "이 말을 확인해", "이 말도 확인해"))
    with pytest.raises(SpliceConflict, match="comment 4"):
        splice_package(since, after, o, mode="file")
    since = zipped(edited(parts_of(after), COMMENTS, "확인했습니다", "다시 확인했습니다"))
    undone = splice_package(since, after, o, mode="file").data
    assert [thread[2] for thread in threads(undone)] == ["지표를 숫자로 써 주세요", "네, 고치겠습니다", "다시 확인했습니다"]


# What goes along


def without(data: bytes, pattern: str) -> bytes:
    """*data* with the one paragraph or row of its document that matches *pattern* taken out."""
    parts = parts_of(data)
    text = parts[DOCUMENT].decode()
    found = [match.group(0) for match in re.finditer(r"<w:p [^>]*>.*?</w:p>", text) if re.search(pattern, match.group(0))]
    assert len(found) == 1, len(found)
    return zipped({**parts, DOCUMENT: text.replace(found[0], "").encode()})


@pytest.mark.parametrize("pattern, named", [
    ("산학 연구", ["'연구'", "'산학 연구'", "최검토"]),
    ("삼억", ["'모두 '", "이작성"]),
    ("책갈피는", ["bookmark", "here"]),
    ("굵게", ["최검토"]),
])
def test_a_note_names_what_a_deleted_paragraph_takes_along(pattern, named):
    o = review_docx()
    n0 = zipped(as_editor_writes(o))
    if pattern == "책갈피는":  # its field and picture are not what this test deletes
        o = zipped({**parts_of(o), DOCUMENT: re.sub(r"<w:r><w:fldChar w:fldCharType=\"begin\"/>.*?</w:drawing></w:r>", "",
                                                    parts_of(o)[DOCUMENT].decode()).encode()})
        n0 = zipped(as_editor_writes(o))
    out = splice_package(o, n0, without(n0, pattern), mode="editor")
    note = next(note for note in out.notes if "went with" in note)
    assert all(name in note for name in named), note


def test_a_decision_is_not_noted_as_something_that_went_along():
    for name in WORD_EDITS:
        if name != "delete_commented_words":
            assert not [note for note in spliced(name).notes if "went with" in note], name


def test_a_hangul_change_names_the_objects_and_tells_the_tables_it_takes():
    """Catches: a struck-out picture, note or table told as an empty line."""
    from html_mcp_web.received.hwpx_tracking import changes

    def struck(opens: str, closes: str) -> list:
        parts = parts_of(received.tracked_hwpx())
        text = parts["Contents/section0.xml"].decode()
        begin, end = (f'<hp:run charPrIDRef="0"><hp:t><hp:delete{mark} Id="9" TcId="1"/></hp:t></hp:run>' for mark in ("Begin", "End"))
        text = re.sub(r'<hp:deleteBegin Id="1" TcId="1"/>지운말<hp:deleteEnd Id="1" TcId="1"/>', "", text)
        at = text.index(opens)
        at = text.rindex("<hp:run", 0, at)
        stop = text.index("</hp:run>", text.index(closes, at)) + len("</hp:run>")
        parts["Contents/section0.xml"] = (text[:at] + begin + text[at:stop] + end + text[stop:]).encode()
        return [change.text for change in changes(zipped(parts)) if change.kind == "delete"]

    assert struck("<hp:pic ", "</hp:pic>") == ["그림: [picture]"]
    assert struck("<hp:footNote ", "</hp:footNote>") == ["각주가 있는 문단[footnote]"]
    assert struck("<hp:tbl ", "</hp:tbl>") == ["이름 | 김철수 | 나이\n가로로 합친 칸 | 41\n주소 | 서울 | 끝"]


PLAIN = "<w:r><w:t>사업의 목표는 연구산학 연구 기반을 넓히는 것이다.</w:t></w:r>"


@pytest.mark.parametrize("pattern, new", [
    (r"(?<=w14:paraId=\"00000021\")([^>]*>).*?(?=</w:p>)", rf"\1{PLAIN}"),  # both words back as text
    (r"<w:ins w:id=\"103\"[^>]*>(.*?)</w:ins>", r"\1"),
    (r"<w:del w:id=\"101\".*?</w:del>", ""),
    (r"<w:pPr><w:rPr><w:del w:id=\"104\"[^>]*/></w:rPr></w:pPr>", ""),
    (r"<w:trPr>.*?</w:trPr>", ""),
    (r"<w:moveFrom w:id=\"110\".*?</w:moveFrom>", ""),
    (r"<w:moveTo w:id=\"112\"[^>]*>(.*?)</w:moveTo>", r"\1")], ids=["set-text", "ins", "del", "mark", "row", "moveFrom", "moveTo"])
def test_an_agents_save_that_loses_a_tracked_change_is_refused(pattern, new):
    """The second wall, behind the host's own: only a decision takes a mark away. The owner's typing may."""
    o = review_docx()
    parts = parts_of(o)
    text, count = re.subn(pattern, new, parts[DOCUMENT].decode(), count=1, flags=re.S)
    assert count == 1
    n1 = zipped({**parts, DOCUMENT: text.encode()})
    with pytest.raises(ReceivedFileError, match="a tracked change, .*, which only the owner decides"):
        splice_package(o, o, n1, mode="agent")
    for mode in ("editor", "decision"):
        assert splice_package(o, o, n1, mode=mode).data != o


def test_an_agents_save_does_not_put_words_under_somebodys_mark():
    o = review_docx()
    parts = parts_of(o)
    n1 = zipped({**parts, DOCUMENT: parts[DOCUMENT].replace("모두 ".encode(), "거의 모두 ".encode())})
    with pytest.raises(ReceivedFileError, match="only the owner decides"):
        splice_package(o, o, n1, mode="agent")


@pytest.mark.parametrize("name", [name for name in WORD_EDITS if name.startswith(("propose", "first_comment", "reply", "resolve"))])
def test_an_agents_proposals_and_comments_pass_the_wall(name):
    assert splice_package(*outputs(name), mode="agent").data == spliced(name).data


def test_a_decision_does_not_name_what_it_decided_as_lost():
    """A deletion over three paragraphs, accepted: the words of the middle one are nowhere any more."""
    who = 'w:author="Kim" w:date="2026-12-20T09:01:00Z"'
    end = f'<w:pPr><w:rPr><w:del w:id="9" {who}/></w:rPr></w:pPr>'
    gone = [f'<w:del w:id="{id}" {who}><w:r><w:delText>gone{id}</w:delText></w:r></w:del>' for id in (1, 2, 3)]
    first, last = '<w:p w14:paraId="00000001">', '<w:p w14:paraId="00000003">'
    o = received.word_docx(f'{first}{end}<w:r><w:t>가 </w:t></w:r>{gone[0]}</w:p><w:p w14:paraId="00000002">{end}{gone[1]}</w:p>'
                           f'{last}{gone[2]}<w:r><w:t> 나</w:t></w:r></w:p><w:p w14:paraId="00000004"><w:r><w:t>끝</w:t></w:r></w:p>')
    parts = parts_of(o)
    body = re.sub(r"<w:p w14:paraId=\"00000001\">.*?(?=<w:p w14:paraId=\"00000004\")",
                  f"{last}<w:r><w:t>가 </w:t></w:r><w:r><w:t> 나</w:t></w:r></w:p>", parts[DOCUMENT].decode(), flags=re.S)
    n1 = zipped({**parts, DOCUMENT: body.encode()})
    assert any("gone1" in note for note in splice_package(o, o, n1, mode="editor").notes)
    assert not any("went with" in note for note in splice_package(o, o, n1, mode="decision").notes)


def test_a_note_shows_where_it_cuts_words_short():
    o = review_docx()
    parts = parts_of(o)
    long = zipped({**parts, DOCUMENT: parts[DOCUMENT].replace("모두 ".encode(), ("모두 " * 30).encode())})
    note, = [note for note in splice_package(long, long, without(long, "삼억"), mode="editor").notes if "went with" in note]
    assert f"'{('모두 ' * 30)[:39]}…'" in note


def test_a_deleted_row_takes_its_comment_out_of_the_comment_parts():
    parts = parts_of(review_docx())
    cell = "<w:t xml:space=\"preserve\">항목</w:t></w:r>"
    text = parts[DOCUMENT].decode()
    mark = re.search(r'<w:commentRangeStart w:id="3"/>', text).group(0)
    end = re.search(r'<w:commentRangeEnd w:id="3"/><w:r>.*?</w:r>', text).group(0)
    text = text.replace(mark, "").replace(end, "").replace(cell, f"{cell}{mark}{end}")
    o = zipped({**parts, DOCUMENT: text.encode()})
    out = splice_package(o, o, o, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=0, text="항목금액")])
    assert [thread[0] for thread in threads(out.data)] == ["1", "2"]
    assert any("went with" in note and "확인했습니다" in note for note in out.notes), out.notes


@pytest.mark.parametrize("half", ['<w:bookmarkStart w:id="0" w:name="here"/>', '<w:commentRangeStart w:id="3"/>'])
def test_a_row_holding_one_half_of_a_mark_is_not_deleted(half):
    parts = parts_of(review_docx())
    text = parts[DOCUMENT].decode().replace(half, "")
    cell = "<w:t xml:space=\"preserve\">항목</w:t></w:r>"
    o = zipped({**parts, DOCUMENT: text.replace(cell, cell + half).encode()})
    with pytest.raises(ReceivedFileError, match="row 0 of table 0"):
        splice_package(o, o, o, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=0, text="항목금액")])


# What stays refused


@pytest.mark.parametrize("old, new, what", [
    ("<w:tcW w:w=\"4500\" w:type=\"dxa\"/>",
     '<w:tcW w:w="4500" w:type="dxa"/><w:cellIns w:id="900" w:author="A" w:date="2026-12-24T09:00:00Z"/>', "the table's layout|a tracked change"),
    ('<w:cols w:space="425"/>', '<w:cols w:space="425"/><w:sectPrChange w:id="900" w:author="A"/>', "the section settings"),
])
def test_tracked_cell_and_section_changes_stay_refused(old, new, what):
    n0 = as_editor_writes(review_docx())
    text = n0[DOCUMENT].decode()
    assert old in text
    with pytest.raises(ReceivedFileError, match=what):
        saved(review_docx(), n0, {**n0, DOCUMENT: text.replace(old, new, 1).encode()})


def test_a_mark_the_editor_does_not_show_is_not_lost():
    """An editor that drops an insertion's mark when it opens the file: typing beside it is refused."""
    o = review_docx()
    n0 = as_editor_writes(o)
    text = n0[DOCUMENT].decode()
    n0[DOCUMENT] = re.sub(r'<w:ins w:id="103"[^>]*>(.*?)</w:ins>', r"\1", text).encode()
    with pytest.raises(ReceivedFileError, match="b2 .*a tracked change"):
        saved(o, n0, edited(n0, DOCUMENT, "삼억 원", "사억 원"))
    out = saved(o, n0, edited(n0, DOCUMENT, "마지막 문단", "맨 끝 문단"))
    assert b'<w:ins w:id="103"' in parts_of(out.data)[DOCUMENT]


# Hangul memos

SECTION, HEADER, MANIFEST = "Contents/section0.xml", "Contents/header.xml", "Contents/content.hpf"
THREADS = "Contents/memoExtended.xml"
HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
MEMO_EDITS = [name for name, (start, _) in EDITS.items()
              if "memo" in start or start == "hangul_sample"]


def memos(data: bytes) -> list:
    """The memos of a Hangul section in order: id, author, text, the words each is on, and the memo it answers."""
    parts = parts_of(data)
    root = etree.fromstring(parts[SECTION])
    above = {memo.get("id"): memo.get("parentId") for memo in etree.fromstring(parts[THREADS])} if THREADS in parts else {}
    out = []
    for begin in root.iter(f"{{{HP}}}fieldBegin"):
        if begin.get("type") != "MEMO":
            continue
        ends = [end for end in root.iter(f"{{{HP}}}fieldEnd") if end.get("beginIDRef") == begin.get("id")]
        assert len(ends) == 1
        block = next(node for node in begin.iterancestors() if node.tag == f"{{{HP}}}p")
        words, inside = "", False
        for node in block.iter():
            if node in (begin, ends[0]):
                inside = node is begin
            elif inside and node.tag == f"{{{HP}}}t" and not any(
                    up.tag == f"{{{HP}}}fieldBegin" for up in node.iterancestors()):
                words += "".join(node.itertext())
        author = next(kid.text for kid in begin.iter(f"{{{HP}}}stringParam") if kid.get("name") == "Author")
        text = "".join("".join(t.itertext()) for t in begin.iter(f"{{{HP}}}t"))
        out.append((begin.get("id"), author, text, words, above.get(begin.get("id"))))
    return out


@pytest.mark.parametrize("name", MEMO_EDITS)
def test_memos_are_added_answered_changed_and_removed(name):
    o, n0, n1 = outputs(name)
    out = splice_package(o, n0, n1, mode="editor")
    assert memos(o) == memos(n0) and memos(out.data) == memos(n1)
    assert (memos(out.data) != memos(o)) == (name != "type_beside_memo")
    report = zip_report(o, out.data)
    assert set(report["changed"]) <= {SECTION, THREADS, MANIFEST} and report["removed"] == [] and report["order_kept"]
    assert report["added"] == ([THREADS] if name == "answer_memo" else [])
    # The 누름틀 of another paragraph and everything else keep their bytes.
    field = re.compile(rb'<hp:p [^>]*>(?:(?!</hp:p>).)*type="CLICK_HERE".*?</hp:p>', re.DOTALL)
    assert field.search(parts_of(out.data)[SECTION]).group(0) == field.search(parts_of(o)[SECTION]).group(0)
    blocks = changed_blocks(o, out.data, SECTION, "hwpx")
    assert blocks == ([1, 8] if name == "memo_after_removed" else [2])


def test_a_memos_thread_part_is_listed_once_and_forgets_removed_memos():
    answered, removed, again = (parts_of(spliced(name).data) for name in ("answer_memo", "remove_memo", "memo_after_removed"))
    for parts in (answered, removed, again):
        assert parts[MANIFEST].count(b"Contents/memoExtended.xml") == 1
    assert answered[THREADS].count(b"<he:memo ") == 1 and removed[THREADS].count(b"<he:memo ") == 0
    # The editor gives the freed ids out again: the two new memos are no thread.
    ids = {memo[0] for memo in memos(spliced("memo_after_removed").data)}
    assert ids == {memo[0] for memo in memos(spliced("answer_memo").data)}
    assert [memo[4] for memo in memos(spliced("memo_after_removed").data)] == [None, None]


@pytest.mark.parametrize("name", MEMO_EDITS)
def test_undoing_a_memo_edit_in_file_mode(name):
    o, after = file_of(EDITS[name][0]), spliced(name).data
    undone = splice_package(after, after, o, mode="file", pristine=o).data
    assert memos(undone) == memos(o) and parts_of(undone)[SECTION] == parts_of(o)[SECTION]
    if name != "answer_memo":  # whose part stays
        assert undone == o


def test_a_removed_memo_gives_the_received_bytes_back():
    o = file_of("hangul_sample")
    after, n0, n1 = outputs("remove_memo")
    out = splice_package(after, n0, n1, mode="editor", pristine=o)
    assert parts_of(out.data)[SECTION] == parts_of(o)[SECTION]


def test_every_other_hangul_field_stays_guarded():
    o, n0, n1 = outputs("add_memo")
    parts = parts_of(n1)
    for old, new in (('type="CLICK_HERE" name="성명"', 'type="CLICK_HERE" name="이름"'),
                     ('type="MEMO"', 'type="HYPERLINK"')):
        with pytest.raises(ReceivedFileError, match="a field"):
            splice_package(o, n0, zipped(edited(parts, SECTION, old, new)), mode="editor")


def test_a_memo_that_would_break_the_file_is_refused():
    o, n0, n1 = outputs("add_memo")
    parts = parts_of(n1)
    id = memos(n1)[0][0]
    text = parts[SECTION].decode()
    end = re.search(rf'<hp:ctrl><hp:fieldEnd beginIDRef="{id}"[^>]*/></hp:ctrl>', text).group(0)
    with pytest.raises(ReceivedFileError, match="memo"):  # a memo with no end
        splice_package(o, n0, zipped(edited(parts, SECTION, end, "")), mode="editor")
    with pytest.raises(ReceivedFileError, match="a field, "):  # made on an older revision: the file has the id since
        splice_package(spliced("add_memo").data, n0, zipped(edited(
            parts, SECTION, "금액을 확인", "다른 메모")), mode="editor")
    begin = re.search(r'<hp:ctrl><hp:fieldBegin [^>]*type="MEMO".*?</hp:fieldBegin></hp:ctrl>', text).group(0)
    elsewhere = text.replace(begin, "").replace(end, "")  # the same, on words of another paragraph
    place = elsewhere.index("<hp:t>", elsewhere.index("셋째") - 40) if "셋째" in elsewhere else elsewhere.rindex("<hp:t>")
    n1 = zipped({**parts, SECTION: (elsewhere[:place] + begin + end + elsewhere[place:]).encode()})
    with pytest.raises(ReceivedFileError, match="two under one number"):
        splice_package(spliced("add_memo").data, n0, n1, mode="editor")


@pytest.mark.parametrize("thread", ['<he:memo id="x" parentId="1"/>', '<he:other id="1"/>', '<he:memo id="1" parentId="2" a="3"/>'])
def test_a_memo_thread_part_holds_memos_alone(thread):
    o, n0, n1 = outputs("answer_memo")
    parts = parts_of(n1)
    parts[THREADS] = re.sub(rb"<he:memo [^>]*/>", thread.encode(), parts[THREADS])
    with pytest.raises(ReceivedFileError, match="memoExtended"):
        splice_package(o, n0, zipped(parts), mode="editor")


# Hangul's own tracked changes (hwpx_tracking)


def tracking():
    from html_mcp_web.received import hwpx_tracking

    return hwpx_tracking


def listed(data: bytes) -> list:
    return [(change.id, change.kind, change.author, change.text, change.paragraph) for change in tracking().changes(data)]


def line(data: bytes, index: int = 1) -> str:
    """The text of a top-level paragraph, struck-out words included."""
    p = etree.fromstring(parts_of(data)[SECTION])[index]
    return "".join("".join(t.itertext()) for t in p.iter(f"{{{HP}}}t"))


STRUCK = (1, "delete", "김검토", "지운말", 1)
PUT_IN, ADDED_WORDS = (2, "insert", "김검토", "넣은말", 1), (3, "insert", "김검토", " 덧붙인 말", 1)


def test_the_tracked_changes_of_a_hangul_file_are_listed():
    module = tracking()
    assert listed(received.tracked_hwpx()) == [STRUCK, PUT_IN, ADDED_WORDS]
    first = module.changes(received.tracked_hwpx())[0]
    assert (first.part, first.date, first.decidable) == (SECTION, "2026-12-20T09:01:00Z", True)
    assert module.changes(received.hangul_sample()) == []


@pytest.mark.parametrize("ids, accept, left, words", [
    ([1], True, [PUT_IN, ADDED_WORDS], "본문 넣은말첫째"),
    ([1], False, [PUT_IN, ADDED_WORDS], "본문 지운말넣은말첫째"),
    ([2], True, [STRUCK, ADDED_WORDS], "본문 지운말넣은말첫째"),
    ([2], False, [STRUCK, ADDED_WORDS], "본문 지운말첫째"),
    ([3, 1, 2], True, [], "본문 넣은말첫째"),
    ([1, 2, 3], False, [], "본문 지운말첫째"),
])
def test_deciding_a_hangul_change_moves_only_its_paragraph(ids, accept, left, words):
    import hwpx

    o = received.tracked_hwpx()
    out = tracking().decide(o, ids, accept)
    assert listed(out) == left and line(out).startswith(words)
    assert ("덧붙인" in line(out)) == (accept or 3 not in ids)
    report = zip_report(o, out)
    assert sorted(report["changed"]) == [HEADER, SECTION]
    assert report["added"] == report["removed"] == [] and report["order_kept"]
    assert changed_blocks(o, out, SECTION, "hwpx") == [1]
    assert hwpx.validate_editor_open_safety(out).ok
    # Only the header's two lists changed.
    bare = [re.sub(rb"<hh:trackChange(s|Authors)\b.*?</hh:trackChange\1>|<hh:trackChange(s|Authors)\b[^>]*/>", b"",
                   parts_of(data)[HEADER], flags=re.DOTALL) for data in (o, out)]
    assert bare[0] == bare[1]


@pytest.mark.parametrize("ids, accept", [([1, 2, 3], True), ([1], False), ([2, 3], False)])
def test_a_decision_is_undone_in_file_mode_and_its_paragraph_takes_typing_after(ids, accept):
    o = received.tracked_hwpx()
    decided = tracking().decide(o, ids, accept)
    back = splice_package(decided, decided, o, mode="file", pristine=o).data
    assert parts_of(back) == parts_of(o)
    assert listed(splice_package(decided, decided, o, mode="file").data) == listed(o)
    again = splice_package(back, o, decided, mode="file", pristine=o).data  # done once more
    assert listed(again) == listed(decided)
    if len(ids) == 3:
        typed = with_section(decided, ("넣은말", "바꾼말"))
        assert "바꾼말" in line(splice_package(decided, decided, typed, mode="editor").data)


@pytest.mark.parametrize("sample", [received.hangul_sample, received.tracked_hwpx])
def test_a_proposal_is_undone_in_file_mode(sample):
    o = sample()
    proposed = tracking().propose(o, [{"part": SECTION, "paragraph": 2, "old": "예산", "new": "비용"}], "Agent")
    assert parts_of(splice_package(proposed, proposed, o, mode="file", pristine=o).data) == parts_of(o)
    since = with_section(proposed, ("마지막 문단", "맨 끝 문단"))
    undone = splice_package(since, proposed, o, mode="file").data
    assert listed(undone) == listed(o) and "맨 끝 문단" in line(undone, -1)


def with_section(data: bytes, *changes: tuple[str, str]) -> bytes:
    parts = parts_of(data)
    for old, new in changes:
        parts = edited(parts, SECTION, old, new)
    return zipped(parts)


@pytest.mark.parametrize("changes, id", [
    ([('<hp:deleteEnd Id="1" TcId="1"/>', "")], 1),  # no end: python-hwpx would keep the struck-out words
    ([('<hp:deleteEnd Id="1" TcId="1"/>', '<hp:deleteEnd Id="9" TcId="1"/>')], 1),
    ([('<hp:insertBegin Id="3" TcId="3"/>', '<hp:insertBegin Id="3" TcId="1"/>')], 1),  # two kinds under one number
])
def test_a_change_that_cannot_be_decided_is_refused(changes, id):
    o = with_section(received.tracked_hwpx(), *changes)
    assert [change.decidable for change in tracking().changes(o) if change.id == id] == [False]
    for accept in (True, False):
        with pytest.raises(ReceivedFileError, match=f"change {id} "):
            tracking().decide(o, [id], accept)
    with pytest.raises(ReceivedFileError, match="change 77;"):
        tracking().decide(o, [77], True)


def test_a_format_change_is_listed_and_not_decided():
    parts = edited(parts_of(received.tracked_hwpx()), HEADER, '<hh:trackChange type="Insert" date="2026-12-20T09:03:00Z"',
                   '<hh:trackChange type="CharShape" date="2026-12-20T09:03:00Z" authorID="1" hide="0" id="8"/>'
                   '<hh:trackChange type="Insert" date="2026-12-20T09:03:00Z"')
    text = parts[SECTION].decode()
    at = text.index("둘째 문단")
    run = text.rindex("<hp:run ", 0, at)
    o = zipped({**parts, SECTION: (text[:run] + '<hp:run charTcId="8" ' + text[run + len("<hp:run "):]).encode()})
    found = [change for change in tracking().changes(o) if change.kind == "other"]
    assert [(change.id, change.author, change.paragraph, change.decidable) for change in found] == [(8, "김검토", 2, False)]
    with pytest.raises(ReceivedFileError, match="change 8 "):
        tracking().decide(o, [8], True)


def test_a_change_inside_another_is_not_lost_with_it():
    o = with_section(received.tracked_hwpx(), (
        "넣은말", '넣<hp:deleteBegin Id="5" TcId="1"/>은<hp:deleteEnd Id="5" TcId="1"/>말'))
    with pytest.raises(ReceivedFileError, match="another tracked change"):
        tracking().decide(o, [2], False)
    assert line(tracking().decide(o, [1, 2, 3], False)).startswith("본문 지운말첫째")


def test_a_deletion_that_would_take_half_a_field_is_refused():
    begin = '<hp:ctrl><hp:fieldBegin id="77" type="HYPERLINK" name="" editable="0" dirty="0" fieldid="77"/></hp:ctrl>'
    end = '<hp:ctrl><hp:fieldEnd beginIDRef="77" fieldid="77"/></hp:ctrl>'
    inside = f'지운</hp:t>{begin}<hp:t>말'
    whole = with_section(received.tracked_hwpx(), ("지운말", f"지운</hp:t>{begin}<hp:t>링크</hp:t>{end}<hp:t>말"))
    assert line(tracking().decide(whole, [1], True)).startswith("본문 넣은말첫째")
    half = with_section(received.tracked_hwpx(), ("지운말", inside), ("넣은말", f"넣은말</hp:t>{end}<hp:t>"))
    with pytest.raises(ReceivedFileError, match="field"):
        tracking().decide(half, [1], True)
    assert "지운말" in line(tracking().decide(half, [1], False))


def test_a_deleted_paragraph_break_joins_the_next_paragraph():
    o = with_section(received.tracked_hwpx(), ('<hp:deleteEnd Id="1" TcId="1"/>', '<hp:deleteEnd Id="1" TcId="1" paraend="1"/>'))
    out = tracking().decide(o, [1], True)
    assert "둘째 문단" in line(out) and listed(out) == [PUT_IN, ADDED_WORDS]
    assert len(etree.fromstring(parts_of(out)[SECTION])) == len(etree.fromstring(parts_of(o)[SECTION])) - 1
    before, after = (etree.fromstring(parts_of(data)[SECTION]) for data in (o, out))
    assert [etree.tostring(kid) for kid in before[3:]] == [etree.tostring(kid) for kid in after[2:]]
    assert parts_of(splice_package(out, out, o, mode="file", pristine=o).data) == parts_of(o)


@pytest.mark.parametrize("edit, changes, words", [
    ({"old": "예산", "new": "비용"}, [("delete", "예산"), ("insert", "비용")], "둘째 문단: 예산비용 검토"),
    ({"old": "예산 ", "new": ""}, [("delete", "예산 ")], "둘째 문단: 예산 검토"),
    ({"old": "", "new": " 끝."}, [("insert", " 끝.")], "둘째 문단: 예산 검토 끝."),
])
def test_a_proposal_in_a_hangul_file_marks_one_paragraph(edit, changes, words):
    o = received.hangul_sample()
    out = tracking().propose(o, [{"part": SECTION, "paragraph": 2, **edit}], "Agent")
    assert [(change.kind, change.text) for change in tracking().changes(out)] == changes
    assert {change.author for change in tracking().changes(out)} == {"Agent"} and line(out, 2) == words
    report = zip_report(o, out)
    assert sorted(report["changed"]) == [HEADER, SECTION] and changed_blocks(o, out, SECTION, "hwpx") == [2]
    rejected = tracking().decide(out, [change.id for change in tracking().changes(out)], False)
    assert line(rejected, 2) == line(o, 2) and tracking().changes(rejected) == []
    # A save from an editor that shows no marks keeps the proposal.
    assert len(tracking().changes(splice_package(out, o, with_section(o, ("마지막 문단", "맨 끝 문단")),
                                                 mode="editor").data)) == len(changes)


FIELDS = tuple(f"{{{HP}}}{name}" for name in ("fieldBegin", "fieldEnd", "bookmark", "footNote", "endNote", "pic", "tbl",
                                              "equation"))
HANGUL_FILES = {
    "sample": received.hangul_sample, "tracked": received.tracked_hwpx, "hidden": lambda: received.tracked_hwpx(hide=1),
    "hard": received.hard_hwpx, "memos": lambda: spliced("answer_memo").data}


def held(data: bytes) -> tuple:
    """What an edit of a section must leave: its fields, memos, notes, bookmarks, pictures and tables."""
    root = etree.fromstring(parts_of(data)[SECTION])
    return [(node.tag, node.get("type"), node.get("id")) for node in root.iter(*FIELDS)], memos(data)


@pytest.mark.parametrize("name", HANGUL_FILES)
def test_every_proposal_and_decision_leaves_the_rest_of_the_file(name):
    """Two words of each paragraph that has them once proposed changed, then each side of every change decided."""
    module, o, wanted = tracking(), HANGUL_FILES[name](), 1 if name == "hard" else 3  # a long file
    texts = [line(o, index) for index in range(len(etree.fromstring(parts_of(o)[SECTION])))]
    proposed, written = o, []
    for index, text in enumerate(texts):
        for word in re.findall(r"[가-힣]{2,}", text):
            try:
                edit = {"part": SECTION, "paragraph": index, "old": word, "new": "새말"}
                proposed = module.propose(proposed, [edit], "A")
            except ReceivedFileError:
                continue  # there twice, or across a mark
            written.append(index)
            break
        if len(written) == wanted:
            break
    theirs = listed(o)
    assert len(written) == wanted and changed_blocks(o, proposed, SECTION, "hwpx") == written
    assert [entry for entry in listed(proposed) if entry[2] != "A"] == theirs and held(proposed) == held(o)
    ours = [change.id for change in module.changes(proposed) if change.author == "A"]
    assert len(ours) == 2 * len(written)
    rejected = module.decide(proposed, ours, False)
    assert [line(rejected, index) for index in range(len(texts))] == texts
    assert listed(rejected) == theirs and held(rejected) == held(o)
    for id in [change.id for change in module.changes(proposed)]:
        for accept in (True, False):
            out = module.decide(proposed, [id], accept)
            assert listed(out) == [entry for entry in listed(proposed) if entry[0] != id] and held(out) == held(o)
            assert sorted(zip_report(proposed, out)["changed"]) == [HEADER, SECTION]
            assert len(changed_blocks(proposed, out, SECTION, "hwpx")) == 1


def test_a_decision_leaves_the_entries_and_authors_of_every_other_change():
    others = ('<hh:trackChange type="CharShape" date="2026-12-20T09:03:00Z" authorID="2" hide="0" id="8"/>'
              '<hh:trackChange type="Insert" date="2026-12-20T09:01:30Z" authorID="2" hide="0" id="9"/>')
    author = '<hh:trackChangeAuthor name="이검토" mark="1" color="#00FF00" id="2"/>'
    parts = edited(parts_of(received.tracked_hwpx()), HEADER, "</hh:trackChanges>", others + "</hh:trackChanges>")
    parts = edited(parts, HEADER, "</hh:trackChangeAuthors>", author + "</hh:trackChangeAuthors>")
    out = tracking().decide(zipped(parts), [1, 2, 3], True)
    assert others in parts_of(out)[HEADER].decode() and author in parts_of(out)[HEADER].decode()


def test_a_header_written_without_somebody_elses_entry_is_refused(monkeypatch):
    import hwpx

    o, written = received.tracked_hwpx(), hwpx.HwpxDocument.to_bytes

    def losing(self, *args, **options):
        parts = parts_of(written(self, *args, **options))
        return zipped({**parts, HEADER: re.sub(rb'<hh:trackChange [^>]*id="3"[^>]*/>', b"", parts[HEADER])})

    monkeypatch.setattr(hwpx.HwpxDocument, "to_bytes", losing)
    with pytest.raises(ReceivedFileError, match="something else"):
        tracking().decide(o, [1], True)


def test_a_memo_on_words_that_go_leaves_the_threads_too():
    o = tracking().propose(spliced("answer_memo").data,
                           [{"part": SECTION, "paragraph": 1, "old": "", "new": " 끝."}], "Agent")
    entry = '<hh:trackChange type="Delete" date="2026-12-20T09:09:00Z" authorID="1" hide="0" id="90"/>'
    parts = edited(parts_of(o), HEADER, "</hh:trackChanges>", entry + "</hh:trackChanges>")
    parts = edited(parts, SECTION, "둘째 문단: </hp:t>", '둘째 문단: <hp:deleteBegin Id="90" TcId="90"/></hp:t>')
    parts = edited(parts, SECTION, "<hp:t> 검토</hp:t>", '<hp:t><hp:deleteEnd Id="90" TcId="90"/> 검토</hp:t>')
    o = zipped(parts)
    assert len(memos(o)) == 2 and parts[THREADS].count(b"<he:memo ") == 1
    accepted, rejected = (tracking().decide(o, [90], accept) for accept in (True, False))
    assert memos(accepted) == [] and parts_of(accepted)[THREADS].count(b"<he:memo ") == 0
    assert memos(rejected) == memos(o) and parts_of(rejected)[THREADS] == parts[THREADS]


def test_no_proposal_and_no_decision_give_the_file_itself():
    o = received.tracked_hwpx()
    assert tracking().propose(o, [], "A") is o and tracking().decide(o, [], True) is o


@pytest.mark.parametrize("sample", [received.hangul_sample, received.tracked_hwpx])
def test_two_proposals_on_one_version_are_not_put_together(sample):
    """Each numbered its changes from the same number on, and in a file without any made the lists."""
    o = sample()
    one, other = (tracking().propose(o, [{"part": SECTION, "paragraph": index, "old": old, "new": "새말"}], "Agent")
                  for index, old in ((2, "예산"), (8, "마지막")))
    with pytest.raises(SpliceConflict, match="changed since"):
        splice_package(one, o, other, mode="file")


def test_a_proposal_shows_in_a_file_that_hides_its_changes():
    parts = parts_of(received.tracked_hwpx())
    config = re.search(r"<hh:trackchageConfig [^>]*>", parts[HEADER].decode()).group(0)
    o = zipped(edited(parts, HEADER, config, '<hh:trackchageConfig flags="0"/>'))
    out = tracking().propose(o, [{"part": SECTION, "paragraph": 2, "old": "예산", "new": "비용"}], "Agent")
    assert b'<hh:trackchageConfig flags="0"/>' not in parts_of(out)[HEADER]
    assert b'<hh:trackchageConfig flags="0"/>' in parts_of(tracking().decide(o, [1], True))[HEADER]
    assert parts_of(splice_package(out, out, o, mode="file", pristine=o).data) == parts_of(o)


def test_proposals_beside_a_senders_changes_keep_them():
    o = received.tracked_hwpx()
    out = tracking().propose(o, [{"part": SECTION, "paragraph": 1, "old": "섞여", "new": "들어"},
                                 {"part": SECTION, "paragraph": 2, "old": "예산", "new": "비용"}], "Agent")
    assert [entry for entry in listed(out) if entry[2] == "김검토"] == [STRUCK, PUT_IN, ADDED_WORDS]
    assert len(listed(out)) == 7 and changed_blocks(o, out, SECTION, "hwpx") == [1, 2]


@pytest.mark.parametrize("edit, why", [
    ({"paragraph": 1, "old": "넣은말", "new": "x"}, "tracked change"), ({"paragraph": 1, "old": "지운말", "new": "x"}, "not"),
    ({"paragraph": 2, "old": "없는 말", "new": "x"}, "not"), ({"paragraph": 2, "old": "", "new": ""}, "nothing"),
    ({"paragraph": 1, "old": "글자가 섞여", "new": "x\ny"}, "line"), ({"paragraph": 99, "old": "a", "new": "b"}, "no paragraph"),
    ({"paragraph": 2, "old": "문", "new": "x", "part": "Contents/section9.xml"}, "no paragraph"),
])
def test_a_proposal_that_names_no_one_place_is_refused(edit, why):
    with pytest.raises(ReceivedFileError, match=why):
        tracking().propose(received.tracked_hwpx(), [{"part": SECTION, **edit}], "Agent")


def test_the_display_copy_hides_struck_out_words_and_changes_nothing_else():
    o = received.tracked_hwpx()
    shown = tracking().display(o)
    assert list(zip_report(o, shown)["changed"]) == [HEADER]
    before, after = parts_of(o)[HEADER], parts_of(shown)[HEADER]
    assert after != before
    entry = re.compile(rb'(<hh:trackChange type="Delete"[^>]*hide=")\d"')
    assert after == entry.sub(rb'\g<1>1"', before)
    for untouched in (received.hangul_sample(), received.tracked_hwpx(hide=1)):
        assert tracking().display(untouched) is untouched


# A replaced picture

IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
HEADER_RELS = "word/_rels/header1.xml.rels"
A_PICTURE = re.search(r"<w:r><w:drawing>.*?</w:drawing></w:r>", parts_of(word_sample())[DOCUMENT].decode()).group(0)


def png(shade: int) -> bytes:
    """A PNG no other *shade* has the bytes of."""
    from tests.received import sample_png

    return sample_png() + bytes([shade])


def pictured_docx(pictures: int = 1) -> bytes:
    """A Word file whose image1.png is drawn in *pictures* paragraphs, and once in the header."""
    from tests.received import word_docx

    body = "".join(f"<w:p><w:r><w:t>Picture {n}: </w:t></w:r>{A_PICTURE}</w:p>" for n in range(1, pictures + 1))
    parts = parts_of(word_docx(body + "<w:p><w:r><w:t>The end.</w:t></w:r></w:p>", media={"image1.png": png(0)},
                               rels=f'<Relationship Id="rId10" Type="{IMAGE}" Target="media/image1.png"/>',
                               header=f"<w:p>{A_PICTURE}</w:p>"))
    parts[HEADER_RELS] = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId10" '
        f'Type="{IMAGE}" Target="media/image1.png"/></Relationships>').encode()
    return zipped(parts)


def replaced(parts: dict[str, bytes], which: int, data: bytes, ending: str = "png") -> dict[str, bytes]:
    """*parts* as the Word editor writes them once picture *which* of the body was replaced by *data*: an
    image nothing uses any more goes, with its relationship, and frees its name for the next (probe 3)."""
    document, rels = parts[DOCUMENT].decode(), parts[RELS].decode()
    embeds = list(re.finditer(r'r:embed="(\w+)"', document))
    old = embeds[which].group(1)
    link = f"rId{max(int(number) for number in re.findall('rId([0-9]+)', rels + document)) + 1}"
    document = f'{document[:embeds[which].start()]}r:embed="{link}"{document[embeds[which].end():]}'
    names = {name.rpartition("/")[2].rpartition(".")[0] for name in parts if name.startswith("word/media/")}
    name = next(f"image{n}" for n in range(1, 99) if f"image{n}" not in names) + f".{ending}"
    entry = re.search(rf'<Relationship [^>]*Id="{old}"[^>]*/>', rels).group(0)
    target = re.search(r'Target="([^"]+)"', entry).group(1)
    out = dict(parts)
    types = parts["[Content_Types].xml"].decode()
    if f'"{old}"' not in document:
        rels = rels.replace(entry, "")
        if target not in rels + parts.get(HEADER_RELS, b"").decode():
            del out[f"word/{target}"]
            types = re.sub(rf'<Override [^>]*PartName="/word/{target}"[^>]*/>', "", types)
    rels = rels.replace("</Relationships>", f'<Relationship Id="{link}" Target="media/{name}" Type="{IMAGE}"/></Relationships>')
    types = types.replace("</Types>", f'<Override ContentType="image/{ending}" PartName="/word/media/{name}"/></Types>')
    return {**out, DOCUMENT: document.encode(), RELS: rels.encode(), "[Content_Types].xml": types.encode(),
            f"word/media/{name}": data}


def shown_pictures(data: bytes, part: str = DOCUMENT, rels: str = RELS) -> list[bytes]:
    """The bytes each picture of a part leads to, in order."""
    parts = parts_of(data)
    targets = {entry.get("Id"): entry.get("Target") for entry in etree.fromstring(parts[rels])}
    return [parts[f"word/{targets[id]}"] for id in re.findall(r'r:embed="(\w+)"', parts[part].decode())]


def test_a_replaced_picture_adds_a_part_and_moves_one_link():
    o = pictured_docx(2)
    n0 = as_editor_writes(o)
    done = saved(o, n0, replaced(n0, 1, png(1)))
    assert shown_pictures(done.data) == [png(0), png(1)]
    assert shown_pictures(done.data, "word/header1.xml", HEADER_RELS) == [png(0)]
    report = zip_report(o, done.data)
    assert report["added"] == ["word/media/image2.png"] and report["removed"] == []
    assert set(report["changed"]) == {DOCUMENT, RELS, "[Content_Types].xml"}
    before, after = parts_of(o), parts_of(done.data)
    assert after[RELS].count(b"<Relationship ") == before[RELS].count(b"<Relationship ") + 1
    assert after["[Content_Types].xml"].count(b"image2.png") <= 1
    links = [re.findall(rb'r:embed="\w+"', parts[DOCUMENT]) for parts in (before, after)]
    assert links[0][0] == links[1][0] != links[1][1]
    assert after[DOCUMENT].replace(links[1][1], links[0][1]) == before[DOCUMENT]
    assert any("the old picture stays inside the file" in note for note in done.notes)


def test_a_picture_is_replaced_four_times():
    parts = parts_of(pictured_docx())
    parts["word/header1.xml"] = re.sub(rb"<w:drawing>.*?</w:drawing>", b"", parts["word/header1.xml"])
    del parts[HEADER_RELS]
    o = zipped(parts)
    n0, known, names = as_editor_writes(o), None, []
    for shade in (1, 2, 3, 4):
        n1 = replaced(n0, 0, png(shade))
        names.append(next(name for name in n1 if name.startswith("word/media/")))
        done = saved(o, n0, n1, known=known)
        assert shown_pictures(done.data) == [png(shade)]
        assert all(parts_of(done.data)[name] == data for name, data in parts_of(o).items() if "media" in name)
        o, n0, known = done.data, n1, done.maps
    assert names == [f"word/media/image{n}.png" for n in (2, 1, 2, 1)]
    assert len([name for name in parts_of(o) if "media" in name]) == 5
    # The picture deleted, another inserted under its freed name.
    n1 = edited(n0, DOCUMENT, re.search(r"<w:r><w:drawing>.*?</w:drawing></w:r>", n0[DOCUMENT].decode()).group(0), "")
    gone = re.search(r'<Relationship [^>]*relationships/image"/>', n1[RELS].decode()).group(0)
    n1 = {name: data for name, data in edited(n1, RELS, gone, "").items() if "media" not in name}
    n1 = edited(n1, "[Content_Types].xml", re.search(r"<Override [^>]*image1.png[^>]*/>",
                                                      n1["[Content_Types].xml"].decode()).group(0), "")
    done = saved(o, n0, n1, known=known)
    assert shown_pictures(done.data) == []
    o, n0, known = done.data, n1, done.maps
    new = A_PICTURE.replace('"rId10"', '"rId70"').replace('docPr id="1"', 'docPr id="7"')
    n1 = edited(n0, DOCUMENT, "<w:t>The end.</w:t></w:r>", f"<w:t>The end.</w:t></w:r>{new}")
    n1 = edited(n1, RELS, "</Relationships>", f'<Relationship Id="rId70" Target="media/image1.png" Type="{IMAGE}"/></Relationships>')
    n1 = edited(n1, "[Content_Types].xml", "</Types>",
                '<Override ContentType="image/png" PartName="/word/media/image1.png"/></Types>')
    done = saved(o, n0, {**n1, "word/media/image1.png": png(9)}, known=known)
    assert shown_pictures(done.data) == [png(9)]


@pytest.mark.parametrize("sample", [word_sample, review_docx, lambda: pictured_docx(3)])
def test_every_picture_of_a_file_is_replaced_alone(sample):
    o = sample()
    n0 = as_editor_writes(o)
    pictures = shown_pictures(o)
    assert pictures
    for which in range(len(pictures)):
        done = saved(o, n0, replaced(n0, which, png(7)))
        assert shown_pictures(done.data) == [*pictures[:which], png(7), *pictures[which + 1:]]
        report = zip_report(o, done.data)
        assert set(report["changed"]) <= {DOCUMENT, RELS, "[Content_Types].xml"} and len(report["added"]) == 1
        before, after = (re.split(rb'(?<=r:embed=")\w+', parts_of(data)[DOCUMENT]) for data in (o, done.data))
        assert before == after  # nothing but one link


def test_two_pictures_replaced_between_two_saves_keep_their_own():
    o = pictured_docx(2)
    n0 = as_editor_writes(o)
    n1 = replaced(replaced(n0, 0, png(1)), 1, png(2))
    done = saved(o, n0, n1)
    assert shown_pictures(done.data) == [png(1), png(2)]
    # Each again, twice for the first: the editor's names trade places, and one is used anew.
    n2 = replaced(replaced(replaced(n1, 0, png(3)), 1, png(4)), 0, png(5))
    again = saved(done.data, n1, n2, known=done.maps)
    assert shown_pictures(again.data) == [png(5), png(4)]
    assert shown_pictures(again.data, "word/header1.xml", HEADER_RELS) == [png(0)]
    # Typing after that names nothing anew.
    typed = saved(again.data, n2, edited(n2, DOCUMENT, "The end.", "The very end."), known=again.maps)
    assert typed.added == [] and typed.maps == again.maps and shown_pictures(typed.data) == [png(5), png(4)]


def test_a_replaced_picture_taken_back_shows_the_old_one():
    o = pictured_docx()
    n0 = as_editor_writes(o)
    n1 = replaced(n0, 0, png(1))
    done = saved(o, n0, n1)
    back = saved(done.data, n1, n0, known=done.maps)  # the editor's own undo
    assert shown_pictures(back.data) == [png(0)] and parts_of(back.data)[DOCUMENT] == parts_of(o)[DOCUMENT]
    undone = splice_package(done.data, done.data, o, mode="file", pristine=o)  # a revision taken back
    assert parts_of(undone.data)[DOCUMENT] == parts_of(o)[DOCUMENT]
    again = splice_package(undone.data, o, done.data, mode="file")
    assert shown_pictures(again.data) == [png(1)]


SVG = ('<a:blip r:embed="rId10"/>', '<a:blip r:embed="rId10"><a:extLst><a:ext uri="{96DAC541-7B7A-43D3-8B79-37D633B846F1}">'
       '<asvg:svgBlip xmlns:asvg="http://schemas.microsoft.com/office/drawing/2016/SVG/main" r:embed="rId10"/></a:ext>'
       '</a:extLst></a:blip>')


@pytest.mark.parametrize("changes, data, why", [
    ([SVG], png(1), "a drawing"),
    ([("<wp:inline ", '<wp:anchor behindDoc="0" '), ("</wp:inline>", "</wp:anchor>")], png(1), "a drawing"),
    ([('<a:blip r:embed="rId10"/>', '<a:blip r:embed="rId10" r:link="rId10"/>')], png(1), "a drawing"),
    ([], b"<svg/>", "not the picture"),
])
def test_a_picture_that_cannot_be_swapped_is_refused(changes, data, why):
    parts = parts_of(pictured_docx())
    for old, new in changes:
        parts = edited(parts, DOCUMENT, old, new)
    o = zipped(parts)
    n0 = as_editor_writes(o)
    with pytest.raises(ReceivedFileError, match=why):
        saved(o, n0, replaced(n0, 0, data))


def test_a_swapped_picture_changed_in_another_way_is_refused():
    o = pictured_docx()
    n0 = as_editor_writes(o)
    n1 = replaced(n0, 0, png(1))
    link = re.search(r'<a:blip r:embed="\w+"', n1[DOCUMENT].decode()).group(0)
    with pytest.raises(ReceivedFileError, match="a drawing"):
        saved(o, n0, edited(n1, DOCUMENT, link, link + ' cstate="print"'))


# A row's marks on both sides


@pytest.mark.parametrize("theirs, ours", [("ins", "del"), ("del", "ins")])
def test_a_row_marked_on_both_sides_has_one_list_of_settings_in_order(theirs, ours):
    """A late save marks a row the file has given another mark since."""
    from tests.received import word_docx

    def row(mark: str | None, settings: str = "") -> bytes:
        inner = settings + (f'<w:{mark} w:id="7" w:author="Kim" w:date="2026-12-24T09:00:00Z"/>' if mark else "")
        cell = "<w:tc><w:p><w:r><w:t>words</w:t></w:r></w:p></w:tc>"
        return word_docx('<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/></w:tblGrid><w:tr>'
                         f'{f"<w:trPr>{inner}</w:trPr>" if inner else ""}{cell}</w:tr></w:tbl><w:p/>')

    for settings in ("", "<w:cantSplit/>"):
        then, now, edit = (row(mark, settings) for mark in (None, theirs, ours))
        step = splice_package(then, then, edit, mode="editor").data
        written = etree.fromstring(parts_of(splice_package(now, then, step, mode="file").data)[DOCUMENT])
        found = [[etree.QName(kid).localname for kid in list] for list in written.iter(f"{{{W}}}trPr")]
        assert found == [[*(["cantSplit"] if settings else []), "ins", "del"]]


# The measures

#: What each recorded edit writes: the blocks of the document, and at most how many changed lines of the
#: document and of all other parts (zip_report's lines, an old and a new one for each line changed).
MEASURES = {
    "propose_replace": (1, 26, 0), "propose_insert": (1, 16, 0), "propose_delete": (1, 18, 0),
    "propose_two": (2, 44, 0), "accept_deletion": (1, 8, 0), "reject_deletion": (1, 11, 0),
    "accept_insertion": (1, 17, 0), "reject_insertion": (1, 8, 0), "accept_lee": (1, 7, 0), "reject_lee": (1, 8, 0),
    "accept_deleted_paragraph": (1, 15, 0), "reject_deleted_paragraph": (1, 18, 0),
    "accept_inserted_paragraph": (1, 19, 0), "reject_inserted_paragraph": (1, 15, 0), "accept_format": (1, 3, 0),
    "reject_format": (1, 5, 0), "accept_move_from": (2, 23, 0), "reject_move_from": (2, 29, 0),
    "accept_move_to": (2, 23, 0), "reject_move_to": (2, 29, 0), "accept_row": (1, 32, 0), "reject_row": (1, 35, 0),
    "accept_replacement": (1, 19, 0), "reject_replacement": (1, 19, 0), "accept_all": (8, 118, 0),
    "reject_all": (8, 129, 0), "comment": (1, 21, 14), "reply": (1, 5, 14), "resolve": (0, 0, 4), "reopen": (0, 0, 2),
    "edit_comment": (0, 0, 5), "delete_comment": (1, 16, 34), "delete_commented_words": (1, 22, 34),
    "type_beside_marks": (3, 20, 0), "first_comment": (1, 10, 4), "reject_own": (1, 25, 0),
    "delete_last_comment": (1, 5, 8), "comment_again": (1, 10, 8), "reply_old": (1, 5, 17), "resolve_old": (0, 0, 6),
    "add_memo": (1, 32, 0), "answer_memo": (1, 23, 1), "change_memo": (1, 2, 0), "remove_answer": (1, 23, 1),
    "remove_memo": (1, 50, 1), "delete_memo_words": (1, 50, 1), "type_beside_memo": (1, 2, 0),
    "memo_after_removed": (2, 60, 0), "accept_field": (1, 14, 0), "reject_field": (1, 20, 0)}


@pytest.mark.parametrize("name", EDITS)
def test_a_review_edit_writes_no_more_than_measured(name):
    o, out = file_of(EDITS[name][0]), spliced(name).data
    main, fmt = (DOCUMENT, "docx") if DOCUMENT in parts_of(o) else (SECTION, "hwpx")
    lines = zip_report(o, out)["lines"]
    blocks, document, others = MEASURES[name]
    assert len(changed_blocks(o, out, main, fmt)) == blocks
    assert lines.pop(main, 0) <= document and sum(lines.values()) <= others


def _own_rejected() -> tuple[bytes, bytes]:
    proposed, n0, n1 = outputs("reject_own")
    return review_docx(), splice_package(proposed, n0, n1, mode="editor").data


def _long_hangul(decided: bool = False) -> tuple[bytes, bytes]:
    o = received.hard_hwpx()
    edit = {"part": SECTION, "paragraph": 0, "old": "지역혁신 연구사업 추진", "new": "지역특화 연구사업 추진"}
    out = tracking().propose(o, [edit], "Agent")
    return o, tracking().decide(out, [change.id for change in tracking().changes(out)], False) if decided else out


def _typed_inside_an_insertion() -> tuple[bytes, bytes]:
    o = review_docx()
    n0 = as_editor_writes(o)
    return o, saved(o, n0, edited(n0, DOCUMENT, "산학 연구", "산업 연구")).data


def _picture_replaced() -> tuple[bytes, bytes]:
    o = pictured_docx(2)
    n0 = as_editor_writes(o)
    return o, saved(o, n0, replaced(n0, 1, png(1))).data


#: The numbers the phase was planned on (measured with the editors before anything was written), as
#: lines of each part between the received file and the written one.
PLANNED = {
    "a word typed inside an insertion": (_typed_inside_an_insertion, {DOCUMENT: 2}),
    "words typed beside a memo": (lambda: (file_of(EDITS["type_beside_memo"][0]), spliced("type_beside_memo").data), {SECTION: 2}),
    "a proposal made and rejected in Word": (_own_rejected, {DOCUMENT: 14}),
    "a proposal in a long Hangul file": (_long_hangul, {"Contents/header.xml": 7, SECTION: 3}),
    "the same rejected": (lambda: _long_hangul(decided=True), {"Contents/header.xml": 2}),
    "a picture replaced": (_picture_replaced, {DOCUMENT: 2, RELS: 1, TYPES: 1})}


@pytest.mark.parametrize("name", PLANNED)
def test_the_measures_the_phase_was_planned_on_hold(name):
    edit, planned = PLANNED[name]
    lines = zip_report(*edit())["lines"]
    assert set(lines) == set(planned) and all(lines[part] <= planned[part] for part in lines), lines
