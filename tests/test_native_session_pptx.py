"""The coordinator's writes to a received PowerPoint file. The editor gives the name of a deleted
slide and the number of a deleted shape to the next new one, so an undo, a late save or a batch the
owner overtook must know from the revisions in between that the slide or the shape it was made on is
still that one. The editor's outputs and the host's are received_pptx's."""
from __future__ import annotations

import asyncio
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("hwpx")
pytest.importorskip("pptx")

from lxml import etree  # noqa: E402

from html_mcp_web.native.revisions import Revisions  # noqa: E402
from html_mcp_web.native.session import Conflict, Coordinator  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.record import ImportRecord, write_record  # noqa: E402
from tests.received_pptx import (  # noqa: E402
    DECK, added_slide, as_editor_writes, changed_parts, commented, copied_slide, deleted_slide, element, korean_pptx,
    led_to, parts_of, rels_of, shape, slides_of, tag, typed, zipped)
from tests.test_native_session import current_bytes, sha, the_worker  # noqa: E402

FIFTH, NEW = "ppt/slides/slide5.xml", "ppt/slides/slide13.xml"
LINK = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"


class Host:
    """The agent's host: each op does a function of the parts as the editor writes them."""

    async def edit(self, path: Path, fmt: str, ops: list, workdir: Path, author: str = "") -> dict:
        n0 = as_editor_writes(Path(path).read_bytes())
        n1 = n0
        for op in ops:
            n1 = op["do"](n1)
        out = {name: Path(workdir) / f"{name}.pptx" for name in ("n0", "n1")}
        out["n0"].write_bytes(zipped(n0))
        out["n1"].write_bytes(zipped(n1))
        return {"applied": len(ops), "rewrites": [], "blocks": [], **out}


class Deck:
    """A deck open in the owner's editor, which holds *parts* made on the revision *base*."""

    def __init__(self, tmp_path: Path, data: bytes | None = None):
        data = data or korean_pptx()
        folder = tmp_path / "artifacts" / "Deck"
        folder.mkdir(parents=True)
        (folder / "received.pptx").write_bytes(data)
        (folder / "document.pptx").write_bytes(data)
        write_record(folder, ImportRecord(
            format="pptx", received="received.pptx", source_name="Deck.pptx", sha256=sha(data),
            converted_from_hwp=False, conversion_report=None, imported_at="2026-12-24T00:00:00Z",
            content="content.html", mode="native"))

        async def broadcast(message: dict) -> None:
            pass

        self.of = Coordinator("Deck", folder, "pptx", Revisions(tmp_path, "Deck", "pptx"), Host(), the_worker([]),
                              broadcast, project_seconds=600)
        self.load()

    @property
    def number(self) -> int:
        return self.of.revisions.current().number

    def load(self) -> None:
        """The page opens the current file in the editor, as it does after an agent's batch."""
        self.parts, self.base, self.key = as_editor_writes(current_bytes(self.of)), self.number, None

    async def owner(self, *changes) -> dict:
        """The owner's *changes*, autosaved."""
        baseline = self.key or await self.of.baseline(zipped(self.parts))
        n1 = self.parts
        for change in changes:
            n1 = change(n1)
        answer = await self.of.save(zipped(n1), self.base, baseline)
        self.parts, self.base, self.key = n1, answer["revision"], answer["baseline"]
        return answer

    async def agent(self, *changes) -> str:
        """A batch of the agent's, after which the page loads the file again."""
        batch = (await self.of.agent_edit(self.number, [{"do": change} for change in changes]))["batch"]
        self.load()
        return batch

    async def overtaken(self, number: int, *changes) -> dict:
        """A batch of the agent's made on the revision *number*, which the owner's saves have passed."""
        base, ops = self.of.revisions.find(number), [{"do": change} for change in changes]
        return await self.of._batch(base, lambda work, then: self.of.edited(work, then, ops, "Agent", number), "agent")

    async def undo_is_a_conflict(self, batch: str) -> str:
        """The undo of *batch* refused, and nothing written."""
        number, now = self.number, current_bytes(self.of)
        with pytest.raises(ReceivedFileError, match="not undone") as refused:
            await self.of.undo(batch)
        assert (self.number, current_bytes(self.of)) == (number, now)
        return str(refused.value)


def on(part: str, change):
    return lambda parts: changed_parts(parts, (part, change))


def copy_of(slide: str):
    return lambda parts: copied_slide(parts, slide)[0]


def without(slide: str):
    return lambda parts: deleted_slide(parts, slide)


def at(number: int, x: int):
    return lambda root: shape(root, number).find(f".//{tag('a:off')}").set("x", str(x))


def gone(number: int):
    def change(root):
        found = shape(root, number)
        found.getparent().remove(found)
    return change


def box(words: str, x: int, turn: int = 0, number: int = 10):
    """A text box as the editor draws one, with the next free number."""
    return lambda root: root.find(f".//{tag('p:spTree')}").append(element(
        f'<p:sp><p:nvSpPr><p:cNvPr id="{number}" name="TextBox {number - 1}"/><p:cNvSpPr txBox="1"/>'
        '<p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm{f" rot={chr(34)}{turn}{chr(34)}" if turn else ""}><a:off x="{x}" y="635000"/>'
        '<a:ext cx="1270000" cy="762000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square"/><a:lstStyle/><a:p><a:r><a:rPr lang="ko-KR"/><a:t>{words}</a:t></a:r></a:p>'
        '</p:txBody></p:sp>'))


def turned(number: int, turn: int):
    def change(root):
        place = shape(root, number).find(f".//{tag('a:xfrm')}")
        place.attrib.pop("rot", None)
        if turn:
            place.set("rot", str(turn))
    return change


def where(data: bytes, slide: str, number: int) -> str:
    return shape(etree.fromstring(parts_of(data)[slide]), number).find(f".//{tag('a:off')}").get("x")


LINE = 9  # the connector of slide 5


async def moved_by_the_agent(deck: Deck) -> tuple[str, str]:
    """A copy of slide 5 whose line the owner moved and the agent put back: the batch, and where the
    line of slide 5 stands."""
    x = where(current_bytes(deck.of), FIFTH, LINE)
    await deck.owner(copy_of(FIFTH))
    await deck.owner(on(NEW, at(LINE, 111)))
    return await deck.agent(on(NEW, at(LINE, int(x)))), x


async def test_an_undo_does_not_change_another_slide_of_the_same_name(tmp_path: Path) -> None:
    deck = Deck(tmp_path)
    batch, x = await moved_by_the_agent(deck)
    await deck.owner(without(NEW))
    deck.load()
    await deck.owner(copy_of(FIFTH))
    assert "s6" in await deck.undo_is_a_conflict(batch)
    assert where(current_bytes(deck.of), NEW, LINE) == x


async def test_an_undo_on_a_slide_that_stayed_is_written_below_later_edits(tmp_path: Path) -> None:
    deck = Deck(tmp_path)
    batch, _ = await moved_by_the_agent(deck)
    await deck.owner(on(NEW, typed("묶음", "도형 묶음")), without("ppt/slides/slide2.xml"))
    await deck.owner(on(NEW, typed("기획", "계획")), copy_of("ppt/slides/slide7.xml"))
    await deck.of.undo(batch)
    now = current_bytes(deck.of)
    assert where(now, NEW, LINE) == "111" and "도형 묶음 도형" in parts_of(now)[NEW].decode()


@pytest.mark.parametrize("saves", [1, 2], ids=["in one save", "in two saves"])
async def test_an_undo_does_not_change_another_shape_of_the_same_number(tmp_path: Path, saves: int) -> None:
    """The owner deletes the box the batch turned and draws another, which gets its number."""
    deck = Deck(tmp_path)
    await deck.owner(on(FIFTH, box("첫 상자", 635000, 1800000)))
    batch = await deck.agent(on(FIFTH, turned(10, 0)))
    changes = [on(FIFTH, gone(10)), on(FIFTH, box("다른 상자", 2540000))]
    for step in [changes] if saves == 1 else [[change] for change in changes]:
        await deck.owner(*step)
    assert "s5" in await deck.undo_is_a_conflict(batch)


async def test_an_undo_on_a_shape_edited_since_is_written(tmp_path: Path) -> None:
    deck = Deck(tmp_path)
    await deck.owner(on(FIFTH, box("첫 상자", 635000, 1800000)))
    batch = await deck.agent(on(FIFTH, turned(10, 0)))
    await deck.owner(on(FIFTH, typed("첫 상자", "새 글")))
    await deck.owner(on(FIFTH, at(10, 777)))
    await deck.of.undo(batch)
    now = current_bytes(deck.of)
    assert where(now, FIFTH, 10) == "777"
    assert shape(etree.fromstring(parts_of(now)[FIFTH]), 10).find(f".//{tag('a:xfrm')}").get("rot") == "1800000"


async def test_a_late_save_does_not_write_on_another_slide(tmp_path: Path) -> None:
    """The owner moves a line on a slide while the agent deletes that slide and copies another."""
    deck = Deck(tmp_path)
    await deck.owner(copy_of(FIFTH))
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(without(NEW))
    await deck.agent(copy_of(FIFTH))
    deck.parts, deck.base, deck.key = asleep
    now, own = current_bytes(deck.of), zipped(on(NEW, at(LINE, 111))(deck.parts))
    with pytest.raises(Conflict) as conflict:
        await deck.owner(on(NEW, at(LINE, 111)))
    assert conflict.value.path.read_bytes() == own and current_bytes(deck.of) == now
    assert conflict.value.path.suffix == ".pptx" and deck.of.conflict_file(conflict.value.path.name)
    # On a slide that stayed the same one it is written.
    await deck.owner(on(FIFTH, at(LINE, 111)))
    assert where(current_bytes(deck.of), FIFTH, LINE) == "111"


async def test_a_save_after_a_late_one_does_not_write_on_another_slide(tmp_path: Path) -> None:
    """Two saves before the page has loaded the file again: the second is counted from the first's output,
    which is of the file as it was before the agent's batches, and not of the revision the first made."""
    deck = Deck(tmp_path)
    await deck.owner(copy_of(FIFTH))
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(without(NEW))
    await deck.agent(copy_of(FIFTH))
    deck.parts, deck.base, deck.key = asleep
    assert (await deck.owner(on(FIFTH, typed("기획", "계획"))))["rebased"]
    assert (await deck.owner(on(FIFTH, typed("계획", "계획과 준비"))))["rebased"]
    now = current_bytes(deck.of)
    assert "계획과 준비" in parts_of(now)[FIFTH].decode()
    with pytest.raises(Conflict):
        await deck.owner(on(NEW, at(LINE, 111)))
    assert current_bytes(deck.of) == now


async def test_an_overtaken_batch_does_not_write_on_another_slide(tmp_path: Path) -> None:
    deck = Deck(tmp_path)
    await deck.owner(copy_of(FIFTH))
    read = deck.number
    await deck.owner(without(NEW))
    deck.load()
    await deck.owner(copy_of(FIFTH))
    now = current_bytes(deck.of)
    with pytest.raises(ReceivedFileError, match="batch was not written"):
        await deck.overtaken(read, on(NEW, at(LINE, 111)))
    assert current_bytes(deck.of) == now


async def test_a_revision_no_longer_kept_leaves_no_certainty(tmp_path: Path) -> None:
    deck = Deck(tmp_path)
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(on(FIFTH, typed("기획", "계획")))
    await deck.agent(on(FIFTH, typed("평가", "점검")))
    deck.of.revisions.path(2).unlink()
    deck.parts, deck.base, deck.key = asleep
    with pytest.raises(Conflict, match="revision 2.*no longer kept"):
        await deck.owner(on(FIFTH, at(LINE, 111)))
    assert deck.number == 3


@pytest.mark.parametrize("by", ["restore", "disk", "import"])
async def test_a_file_put_back_leaves_no_certainty_where_it_differs(tmp_path: Path, by: str) -> None:
    """An old revision restored, a file PowerPoint saved, or one made from the page again, may hold another
    slide under the name and number with no revision in between that lacks it."""
    deck = Deck(tmp_path)
    old = current_bytes(deck.of)
    batch = await deck.agent(on(FIFTH, at(LINE, 111)), on("ppt/slides/slide4.xml", at(3, 111)))
    whole = changed_parts(parts_of(current_bytes(deck.of)), (FIFTH, typed("기획", "계획")))
    if by == "disk":
        deck.of.document.write_bytes(zipped(whole))
        await deck.of.disk_changed()
    elif by == "import":
        await deck.of.remake(zipped(whole), lambda: None, lambda: asyncio.sleep(0))
    else:
        deck.load()
        await deck.owner(on(FIFTH, typed("기획", "계획")))
        changed = deck.number
        await deck.owner(on(FIFTH, typed("계획", "기획")))
        await deck.of.restore(changed)
    assert deck.of.revisions.current().by == by and current_bytes(deck.of) != old
    assert "s5" in await deck.undo_is_a_conflict(batch)


async def test_the_same_blank_slide_added_twice_is_a_conflict(tmp_path: Path) -> None:
    """The owner and the agent both add a slide, which the editor names alike: one is not dropped."""
    deck = Deck(tmp_path)
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(lambda parts: added_slide(parts, 12)[0])
    deck.parts, deck.base, deck.key = asleep
    with pytest.raises(Conflict) as conflict:
        await deck.owner(lambda parts: added_slide(parts, 12)[0])
    assert len(slides_of(parts_of(conflict.value.path.read_bytes()))) == 13 and deck.number == 2


async def test_typing_on_a_slide_the_agent_deleted_keeps_a_copy(tmp_path: Path) -> None:
    deck = Deck(tmp_path)
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(without(FIFTH))
    deck.parts, deck.base, deck.key = asleep
    with pytest.raises(Conflict, match="s5 .'묶음 도형'."):
        await deck.owner(on(FIFTH, typed("묶음", "도형")))


async def test_a_box_added_by_both_keeps_a_copy(tmp_path: Path) -> None:
    deck = Deck(tmp_path)
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(on(FIFTH, box("에이전트", 635000)))
    deck.parts, deck.base, deck.key = asleep
    with pytest.raises(Conflict, match="s5"):
        await deck.owner(on(FIFTH, box("내 상자", 2540000)))


CHART = "ppt/slides/slide6.xml"


def told(data: bytes) -> dict:
    """The parts, the lists of content types and relationships in any order."""
    return {name: sorted(etree.tostring(kid) for kid in etree.fromstring(part))
            if name.endswith((".rels", "[Content_Types].xml")) else part for name, part in parts_of(data).items()}


async def test_what_the_owner_takes_back_after_an_autosave_is_saved(tmp_path: Path) -> None:
    """Each of the owner's deletions is autosaved, then each Ctrl+Z is."""
    deck = Deck(tmp_path)
    await deck.owner(on(FIFTH, typed("기획", "계획")))
    held = [(deck.parts, current_bytes(deck.of))]
    for change in (without(CHART), on("ppt/slides/slide7.xml", gone(3)), without("ppt/slides/slide8.xml")):
        await deck.owner(change)
        held.append((deck.parts, current_bytes(deck.of)))
    for parts, file in reversed(held[:-1]):
        await deck.owner(lambda _, parts=parts: parts)
        assert told(current_bytes(deck.of)) == told(file)


async def test_a_copy_deleted_and_taken_back_is_saved(tmp_path: Path) -> None:
    """The received file never held it, a revision did."""
    deck = Deck(tmp_path)
    await deck.owner(copy_of(CHART))
    copied, file = deck.parts, current_bytes(deck.of)
    await deck.owner(without(NEW))
    await deck.owner(lambda _: copied)
    now = parts_of(current_bytes(deck.of))
    assert NEW in now and now == parts_of(file)


async def test_a_late_save_and_an_overtaken_batch_keep_the_notes_of_both_steps(tmp_path: Path) -> None:
    deck = Deck(tmp_path)
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(on("ppt/slides/slide2.xml", typed("지역혁신 ", "지역 ")))
    deck.parts, deck.base, deck.key = asleep
    notes = (await deck.owner(on("ppt/slides/slide9.xml", lambda root: (
        gone(3)(root), root.remove(root.find(tag("p:timing")))))))["notes"]
    said = "slide 9 ('Content Placeholder 2'): deleted, and with it its animation"
    assert notes.count(said) == 1 and sum("rewritten" in note for note in notes) == 1
    batch = await deck.overtaken(1, on("ppt/slides/slide10.xml", gone(3)))
    assert sum("a video or sound" in note for note in batch["notes"]) == 1


async def test_a_late_save_refused_beside_the_later_file_keeps_a_copy(tmp_path: Path, monkeypatch) -> None:
    """The save is right for the file it was made on, so whatever the second step refuses, it is kept."""
    deck = Deck(tmp_path)
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(on(FIFTH, typed("기획", "계획")))
    deck.parts, deck.base, deck.key = asleep
    splice = deck.of._splice

    async def refusing(work, step, *args, **kwargs):
        if step == "rebase":
            raise ReceivedFileError("the written file would not hold the edit")
        return await splice(work, step, *args, **kwargs)
    monkeypatch.setattr(deck.of, "_splice", refusing)
    now = current_bytes(deck.of)
    with pytest.raises(Conflict, match="would not hold") as conflict:
        await deck.owner(on(FIFTH, at(LINE, 111)))
    assert conflict.value.path.is_file() and current_bytes(deck.of) == now


# Review of PR 3

SECOND = "ppt/slides/slide2.xml"  # has notes


async def test_the_notes_of_a_slide_copied_again_lead_to_their_own_slide(tmp_path: Path) -> None:
    """Finding 1: the copy's notes page has the name, and says the same, as that of a copy the agent made
    and took back, whose slide had the name that a new slide has now."""
    deck = Deck(tmp_path)
    batch = await deck.agent(copy_of(SECOND))
    await deck.of.undo(batch)
    deck.load()
    await deck.agent(lambda parts: added_slide(parts, 2)[0])
    await deck.agent(copy_of(SECOND))
    parts = parts_of(current_bytes(deck.of))
    pages = {slide: page for slide in slides_of(parts) for page in led_to(parts, slide).values() if "notesSlide" in page}
    assert len(pages) == len(set(pages.values())) == 3
    for slide, page in pages.items():
        assert [part for part in led_to(parts, page).values() if part.startswith("ppt/slides/")] == [slide]
    await deck.agent(without(slides_of(parts)[2]))  # and the slides beside it can go


async def test_a_new_slide_has_the_layout_the_editor_shows(tmp_path: Path) -> None:
    """Finding 1: two layouts may give a new slide the same content. Catches: the layout of the slide that
    had this one's name before."""
    def added(layout: str):
        def change(parts: dict[str, bytes]) -> dict[str, bytes]:
            parts, slide = added_slide(parts, 2)
            had = next(name for name in led_to(parts, slide).values() if "slideLayout" in name)
            rels = parts[rels_of(slide)].replace(had.rpartition("/")[2].encode(), layout.encode())
            return {**parts, rels_of(slide): rels}
        return change

    deck = Deck(tmp_path)
    for layout in ("slideLayout7.xml", "slideLayout11.xml"):
        await deck.owner(added(layout))
        assert f"ppt/slideLayouts/{layout}" in led_to(parts_of(current_bytes(deck.of)), NEW).values()
        await deck.owner(without(NEW))


async def test_a_chart_deleted_from_a_copy_before_its_first_save_comes_back(tmp_path: Path) -> None:
    """Finding 3: no revision held the chart on the copy, whose parts are in the file all the same."""
    deck = Deck(tmp_path)
    copied = copied_slide(deck.parts, CHART)[0]
    chart = next(etree.fromstring(copied[NEW]).iter(tag("p:graphicFrame"))).find(f".//{tag('p:cNvPr')}").get("id")
    await deck.owner(lambda _: changed_parts(copied, (NEW, gone(int(chart)))))
    await deck.owner(lambda _: copied)
    parts = parts_of(current_bytes(deck.of))
    part = next(name for name in led_to(parts, NEW).values() if "charts/" in name)
    assert next(etree.fromstring(parts[NEW]).iter(tag("p:graphicFrame"))) is not None
    assert part not in led_to(parts, CHART).values() and parts[part] == copied[part]


@pytest.mark.parametrize("data", [b"", b"x" * 2000, None], ids=["empty", "no zip", "one part"])
async def test_a_damaged_old_revision_is_passed_over(tmp_path: Path, data: bytes | None) -> None:
    """Finding 4: the revisions are looked through for whatever is new in a save."""
    deck = Deck(tmp_path)
    await deck.owner(on(FIFTH, typed("기획", "계획")))
    await deck.owner(on(FIFTH, typed("계획", "기획")))
    path = deck.of.revisions.path(2)
    path.chmod(0o644)
    if data is None:  # the list of its parts is whole, slide 5 is not
        data = path.read_bytes()
        at = zipfile.ZipFile(path).getinfo(FIFTH).header_offset + 100
        data = data[:at] + b"\0" * 100 + data[at + 100:]
    path.write_bytes(data)
    await deck.owner(on(FIFTH, box("새 상자", 635000)))
    assert "새 상자" in "".join(etree.fromstring(parts_of(current_bytes(deck.of))[FIFTH]).itertext())
    # Nor does it say what became of a slide between a late save's file and this one.
    await deck.owner(copy_of(SECOND))
    late = Deck.__new__(Deck)
    late.of, late.key = deck.of, None
    late.parts, late.base = as_editor_writes(deck.of.revisions.bytes(1)), 1
    with pytest.raises(Conflict):
        await late.owner(on(FIFTH, typed("개발", "계발")))


async def test_a_slide_with_a_link_that_names_nothing_can_be_copied(tmp_path: Path) -> None:
    """Finding 5: text pasted from Word leaves links such as #_ftn1 as if they were parts. The copy has
    them as the slide has; one the file has not is refused still."""
    def linked(target: str):
        def change(parts: dict[str, bytes], slide: str = SECOND) -> dict[str, bytes]:
            entry = f'<Relationship Id="rId77" Type="{LINK}" Target="{target}"/></Relationships>'.encode()
            return {**parts, rels_of(slide): parts[rels_of(slide)].replace(b"</Relationships>", entry)}
        return change

    deck = Deck(tmp_path, zipped(linked("#_ftn1")(parts_of(korean_pptx()))))
    await deck.owner(copy_of(SECOND))
    parts = parts_of(current_bytes(deck.of))
    assert b'Target="#_ftn1"' in parts[rels_of(NEW)] and parts[rels_of(SECOND)].count(b"#_ftn1") == 1
    await deck.owner(on(NEW, typed("추진 계획", "사본")))
    with pytest.raises(ReceivedFileError, match="naming nothing"):
        await deck.owner(lambda parts: linked("#_ftn2")(copied_slide(parts, FIFTH)[0], "ppt/slides/slide14.xml"))


# PowerPoint's comments. The editor moves a comment's mark with the words it is on.

REMARKS = "ppt/comments/modernComment_101_1.xml"


def marked(start: int, length: int, words: str | None = None):
    """The mark of the comment on slide 2 put on *length* characters from *start*, as typing does it, which
    also takes out PowerPoint's own check of the words; with *words* that check is put in."""
    def change(root):
        mark = next(root.iter("{*}txMk"))
        mark.attrib.update({"cp": str(start), "len": str(length)})
        for check in list(mark):
            mark.remove(check)
        if words:
            etree.SubElement(mark, mark.tag.replace("txMk", "context"), len=str(len(words)), hash="1234")
    return change


def mark_in(data: bytes) -> tuple[str, str, int]:
    mark = next(etree.fromstring(parts_of(data)[REMARKS]).iter("{*}txMk"))
    return mark.get("cp"), mark.get("len"), len(mark)


async def test_typing_in_words_with_a_comment_is_saved(tmp_path: Path) -> None:
    """Catches: every save refused, for the owner and the agent, once a mark moved with the text."""
    data = zipped(changed_parts(parts_of(commented(korean_pptx())), (REMARKS, marked(0, 4, "지역혁신"))))
    deck = Deck(tmp_path, data)
    before = deck.parts
    await deck.owner(on(SECOND, typed("지역혁신 ", "지역의 혁신 ")), on(REMARKS, marked(0, 6)))
    assert mark_in(current_bytes(deck.of)) == ("0", "6", 0)
    old, new = parts_of(data)[REMARKS], parts_of(current_bytes(deck.of))[REMARKS]
    assert new.partition(b"<ac:txMk ")[0] == old.partition(b"<ac:txMk ")[0]
    assert new.partition(b"</ac:txMkLst>")[2] == old.partition(b"</ac:txMkLst>")[2]
    await deck.owner(lambda _: before)  # Ctrl+Z
    assert mark_in(current_bytes(deck.of)) == ("0", "4", 1)
    batch = await deck.agent(on(SECOND, typed("지역혁신 ", "혁신 ")), on(REMARKS, marked(0, 2)))
    assert mark_in(current_bytes(deck.of)) == ("0", "2", 0)
    await deck.of.undo(batch)
    assert mark_in(current_bytes(deck.of)) == ("0", "4", 1)
    deck.load()
    with pytest.raises(ReceivedFileError, match="modernComment"):  # what else a comment says is not the editor's
        await deck.owner(lambda parts: {**parts, REMARKS: parts[REMARKS].replace("이 말이".encode(), "그 말이".encode())})


async def test_a_mark_moved_on_both_sides_is_a_conflict(tmp_path: Path) -> None:
    """Catches: a mark that counts the characters of one side only."""
    deck = Deck(tmp_path, commented(korean_pptx()))
    asleep = deck.parts, deck.base, deck.key
    await deck.agent(on(SECOND, typed("지역혁신 ", "우리 지역혁신 ")), on(REMARKS, marked(3, 4)))
    deck.parts, deck.base, deck.key = asleep
    now = current_bytes(deck.of)
    with pytest.raises(Conflict, match="s2"):
        await deck.owner(on(REMARKS, marked(0, 5)))
    assert current_bytes(deck.of) == now


async def test_the_comments_of_a_copy_name_the_number_the_copy_gets(tmp_path: Path) -> None:
    """The agent's new slide took the number the copy has in the owner's editor. Catches: the comments
    of the copy that name the agent's slide."""
    deck = Deck(tmp_path, commented(korean_pptx()))
    asleep = deck.parts, deck.base, deck.key

    def number(parts: dict[str, bytes], slide: str) -> str:
        ids = {entry.get("Id"): entry.get("Target") for entry in etree.fromstring(parts[rels_of(DECK)])}
        return next(entry.get("id") for entry in etree.fromstring(parts[DECK]).find(tag("p:sldIdLst"))
                    if ids[entry.get(tag("r:id"))].endswith(slide.rpartition("/")[2]))

    def remarks(parts: dict[str, bytes], slide: str) -> str:
        return next(name for name in led_to(parts, slide).values() if "omment" in name)

    def copied(parts: dict[str, bytes]) -> dict[str, bytes]:
        parts, slide = copied_slide(parts, SECOND)
        return {**parts, remarks(parts, slide): parts[remarks(parts, slide)].replace(
            b'sldId="257"', f'sldId="{number(parts, slide)}"'.encode())}

    taken = "ppt/slides/slide20.xml"
    await deck.agent(lambda parts: renamed(added_slide(parts, 4)[0], NEW, taken))
    deck.parts, deck.base, deck.key = asleep
    await deck.owner(copied)
    parts = parts_of(current_bytes(deck.of))
    assert number(parts, NEW) != number(parts, taken)
    assert f'sldId="{number(parts, NEW)}"'.encode() in parts[remarks(parts, NEW)]
    assert b'sldId="257"' in parts[REMARKS]


def renamed(parts: dict[str, bytes], old: str, new: str) -> dict[str, bytes]:
    out = {new if name == old else rels_of(new) if name == rels_of(old) else name: data for name, data in parts.items()}
    for name in (rels_of(DECK), "[Content_Types].xml"):
        out[name] = out[name].replace(old.rpartition("/")[2].encode(), new.rpartition("/")[2].encode())
    return out
