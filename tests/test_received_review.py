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
