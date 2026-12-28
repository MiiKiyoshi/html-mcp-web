"""Where the blocks and pictures html-mcp writes itself go in a Word or Hangul file, and what its reader is told
of a picture's source (html_mcp_web/native/blocks.py, own.py): no editor, no browser."""
from __future__ import annotations

import pytest

from html_mcp_web.native import blocks, own
from html_mcp_web.received.package import ReceivedFileError
from tests.received import word_docx

#: A file of six blocks as the host's lines give it, the fourth a table.
LINES = {"b0": "¶ one", "b1": "¶ two", "b2": "¶ {picture}", "t3": "table 3x1", "t3.r0.c0.p0": "¶ a", "t3.r1.c0.p0": "¶ {picture}",
         "t3.r2.c0.p0": "¶ c", "b4": "¶ {inserted: new} words", "b5": "¶ last{inserted: ¶}", "h0.p0": "¶ head"}


def placed(ops: list[dict], fmt: str = "docx") -> dict:
    labels = [f"op {at}" for at, _ in enumerate(ops, 1)]
    blocks.check(ops, labels)
    return blocks.placed(ops, labels, LINES, 6, fmt)


def test_places_are_those_of_the_file_the_other_operations_leave():
    """Catches: places counted in the file as read, or with the blocks still to be put in; several after one
    block, or at the start, put in backwards."""
    found = placed([
        {"op": "insert_blocks", "after": "b4"}, {"op": "insert_picture", "after": "b4"},
        {"op": "insert_blocks", "after": "start"}, {"op": "insert_blocks", "after": "start"},
        {"op": "insert_paragraph", "after": "b0"}, {"op": "delete_block", "block": "b1"},
        {"op": "insert_blocks", "after": "b0"}, {"op": "replace_picture", "block": "b2"}])
    assert found == {"held": 6, "places": [{"op": 2, "at": 0}, {"op": 3, "at": 0}, {"op": 6, "at": 2}, {"op": 0, "at": 5},
                                           {"op": 1, "at": 5}, {"op": 7, "at": 2}]}


def test_blocks_put_before_a_typed_paragraph_stay_before_it():
    found = placed([{"op": "insert_blocks", "after": "b0"}, {"op": "insert_paragraph", "after": "b0"}])
    assert found == {"held": 7, "places": [{"op": 0, "at": 1}]}


def test_blocks_stay_where_the_block_before_them_is_deleted():
    found = placed([{"op": "insert_blocks", "after": "b1"}, {"op": "delete_block", "block": "b1"}])
    assert found == {"held": 5, "places": [{"op": 0, "at": 1}]}


def test_a_picture_in_a_cell_is_found_by_its_row_after_the_batch():
    picture = {"op": "replace_picture", "block": "t3.r1.c0.p0"}
    rows = [{"op": "insert_row", "table": "t3", "after": -1}, {"op": "insert_row", "table": "t3", "after": 1},
            {"op": "delete_row", "table": "t3", "row": 2}, {"op": "insert_row", "table": "t9", "after": -1}]
    assert placed([picture, *rows])["places"] == [{"op": 0, "at": 3, "row": 2, "col": 0, "para": 0}]
    assert placed([{"op": "delete_row", "table": "t3", "row": 0}, picture])["places"][0]["row"] == 0


@pytest.mark.parametrize("ops, said", [
    ([{"op": "insert_blocks", "after": "h0.p0"}], "after a block of the body"),
    ([{"op": "insert_blocks", "after": "t3.r0.c0.p0"}], "after a block of the body"),
    ([{"op": "insert_blocks", "after": "b9"}], "no block b9"),
    ([{"op": "insert_blocks", "after": "b3"}], "no block b3"),
    ([{"op": "delete_block", "block": "b1"}, {"op": "insert_blocks", "after": "b1"}], "op 1 deletes it"),
    ([{"op": "insert_blocks", "after": "b5"}], "the end of b5 is a tracked change"),
    ([{"op": "replace_picture", "block": "b4"}], "holds a tracked change"),
    ([{"op": "replace_picture", "block": "h0.p0"}], "header or footer"),
    ([{"op": "replace_picture", "block": "t3"}], "t3 is a table"),
    ([{"op": "replace_picture", "block": "t3.r7.c0.p0"}], "no paragraph t3.r7.c0.p0"),
    ([{"op": "replace_picture", "block": "b2"}, {"op": "delete_block", "block": "b2"}], "op 2 deletes it"),
    ([{"op": "replace_picture", "block": "t3.r1.c0.p0"}, {"op": "delete_row", "table": "t3", "row": 1}], "op 2 deletes its row"),
])
def test_places_that_cannot_be_are_refused(ops, said):
    with pytest.raises(ReceivedFileError, match=said):
        placed(ops)


@pytest.mark.parametrize("op, said", [
    ({"op": "insert_blocks", "after": "b0", "html": " "}, "'html' cannot be"),
    ({"op": "insert_blocks", "after": 3, "html": "<p>x</p>"}, "'after' cannot be 3"),
    ({"op": "insert_blocks", "after": "b0", "html": "<p>x</p>", "text": "x"}, "takes no 'text'"),
    ({"op": "insert_picture", "after": "b0", "path": "a.png"}, "needs 'width'"),
    ({"op": "insert_picture", "after": "b0", "path": "a.png", "width": 0}, "'width' cannot be 0"),
    ({"op": "replace_picture", "block": "b0", "path": "a.png", "source": "a\nb"}, "'source' cannot be"),
    ({"foo": 1}, "op 1: it names no operation"),
])
async def test_fields_are_checked_before_anything_is_done(op, said):
    class Untouched:
        fmt = "hwpx"

    with pytest.raises(ReceivedFileError, match=said):
        await own.edited(Untouched(), None, b"", [op], "Agent", 1, own.unknown_to_host([op], "hwpx", b""))


def test_the_source_is_told_of_each_picture_of_a_line(monkeypatch):
    """Catches: words that read like a picture's mark taken for one, sources given to the wrong picture, or told
    where the host shows other pictures than the file is seen to have."""
    from html_mcp_web.received import insert

    monkeypatch.setattr(insert, "pictures", lambda data: iter([("b0", [None, "a {b}"]), ("b1", ["x"]), ("b2", ["x"])]))
    lines = "b0 ¶ \\{picture} {picture} and {picture}\nb1 ¶ {picture} {picture}\nb2 ¶ {picture}\nb3 ¶ {picture}"
    assert own.with_sources(lines, b"", "docx") == (
        "b0 ¶ \\{picture} {picture} and {picture source: a \\{b\\}}\nb1 ¶ {picture} {picture}\n"
        "b2 ¶ {picture source: x}\nb3 ¶ {picture}")


def test_lines_of_a_file_without_pictures_are_as_the_host_gives_them():
    data = word_docx("<w:p><w:r><w:t>Alpha</w:t></w:r></w:p>")
    assert own.with_sources("b0 ¶ {picture}", data, "docx") == "b0 ¶ {picture}"
