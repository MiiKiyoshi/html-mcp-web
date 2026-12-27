"""The coordinator of a received file edited in place: the owner's saves, the agent's batches, undo,
restore and a file copied over the working file, each a numbered revision, one at a time, spliced
by the real worker; the agent's host is a stand-in that edits the Word file's text. A process
killed at any step of a write leaves the received file and the last revision whole."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.native import revisions as revisions_module  # noqa: E402
from html_mcp_web.native.host import HostRefused  # noqa: E402
from html_mcp_web.native.mark import MARK, stamped, unstamped  # noqa: E402
from html_mcp_web.native.revisions import LOG_STEPS, PRUNE_STEP, WRITE_STEPS, Revisions  # noqa: E402
from html_mcp_web.native.session import Conflict, Coordinator, NeedBaseline, Stale  # noqa: E402
from html_mcp_web.received import worker  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.record import read_record  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.received import word_docx  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
MAIN = "word/document.xml"
LETTER = word_docx("<w:p><w:r><w:t>Alpha one</w:t></w:r></w:p><w:p><w:r><w:t>Beta two</w:t></w:r></w:p>"
                   "<w:p><w:r><w:t>Gamma three</w:t></w:r></w:p>")


def edit(data: bytes, old: str, new: str) -> bytes:
    """*data* with *old* replaced by *new* in its main part, every other entry as it was."""
    source, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for info in source.infolist():
            payload = source.read(info.filename)
            if info.filename == MAIN:
                text = payload.decode("utf-8")
                assert text.count(old) == 1, old
                payload = text.replace(old, new).encode("utf-8")
            archive.writestr(info, payload)
    return out.getvalue()


def main_part(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return archive.read(MAIN).decode("utf-8")


def names(data: bytes) -> list[str]:
    return zipfile.ZipFile(io.BytesIO(data)).namelist()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class StubHost:
    """The agent's host as the Word engine answers: an export of the file before the batch (the
    file itself) and after it, each op {"find", "with", "block"} replacing text in the main part."""

    def __init__(self):
        self.refuse: str | None = None
        self.edited: list[bytes] = []

    async def edit(self, path: Path, fmt: str, ops: list[dict], workdir: Path, author: str = "Agent") -> dict:
        data = Path(path).read_bytes()
        self.edited.append(data)
        if self.refuse:
            raise HostRefused(self.refuse)
        after = data
        for op in ops:
            after = edit(after, op["find"], op["with"])
        n0, n1 = Path(workdir) / "n0.docx", Path(workdir) / "n1.docx"
        n0.write_bytes(data)
        n1.write_bytes(after)
        return {"applied": len(ops), "rewrites": [], "blocks": [op["block"] for op in ops], "n0": n0, "n1": n1}


def the_worker(jobs: list[str]):
    """The worker's own run(), in a thread; *jobs* gets each job's name."""
    async def child(job: dict) -> dict:
        jobs.append(job["do"])
        return await asyncio.get_running_loop().run_in_executor(None, worker.run, job)
    return child


def imported(tmp_path: Path, data: bytes = LETTER) -> Path:
    return tmp_path / import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, "Letter.docx")["folder"]


def made(tmp_path: Path, **keywords) -> tuple[Coordinator, list[dict], list[str]]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    folder = imported(tmp_path) if not (tmp_path / "artifacts" / "Letter").exists() else tmp_path / "artifacts/Letter"
    events: list[dict] = []
    jobs: list[str] = []

    async def broadcast(message: dict) -> None:
        events.append(message)

    coordinator = Coordinator("Letter", folder, "docx", Revisions(tmp_path, "Letter", "docx"), StubHost(),
                              the_worker(jobs), broadcast, **keywords)
    return coordinator, events, jobs


def current_bytes(coordinator: Coordinator) -> bytes:
    return coordinator.revisions.bytes(coordinator.revisions.current().number)


async def test_a_save_writes_a_revision_and_tells_the_page(tmp_path: Path) -> None:
    """Catches: a save that does not reach the working file, or rewrites the received one; no
    revision or no message for the page; the projection written on the save path (it builds the
    page); a projection per save instead of one after the last."""
    coordinator, events, jobs = made(tmp_path, project_seconds=600)
    folder = coordinator.folder
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    assert baseline == sha(o)
    n1 = edit(o, "Beta two", "Beta 2")
    answer = await coordinator.save(n1, 1, baseline)
    assert answer["revision"] == 2 and answer["blocks"] == ["b1"]
    assert "Beta 2" in main_part((folder / "document.docx").read_bytes())
    assert (folder / "received.docx").read_bytes() == LETTER
    assert coordinator.revisions.current().by == "owner"
    assert events[-1] == {"type": "native-revision", "alias": "Letter", "revision": 2, "by": "owner", "batch": None,
                          "blocks": ["b1"]}
    assert "Beta 2" not in (folder / "content.html").read_text("utf-8") and "project" not in jobs

    # Two more saves within the wait: each restarts it (the waiting projection is cancelled and
    # another takes its place), and the projection runs once, after the last.
    waiting = coordinator._waiting
    n2 = edit(n1, "Gamma three", "Gamma 3")
    assert (await coordinator.save(n2, 2, sha(n1)))["revision"] == 3
    await asyncio.sleep(0)
    assert waiting.cancelled() and coordinator._waiting is not waiting
    waiting = coordinator._waiting
    n3 = edit(n2, "Alpha one", "Alpha 1")
    assert (await coordinator.save(n3, 3, sha(n2)))["revision"] == 4
    await asyncio.sleep(0)
    assert waiting.cancelled() and not coordinator._waiting.done() and "project" not in jobs
    coordinator.project_seconds = 0.05
    coordinator.schedule_projection()
    for _ in range(400):
        if coordinator._projected() == coordinator.revisions.current().sha256:
            break
        await asyncio.sleep(0.05)
    content = (folder / "content.html").read_text("utf-8")
    assert jobs.count("project") == 1 and all(word in content for word in ("Alpha 1", "Beta 2", "Gamma 3"))

    # Asked at once (the page's POST native/project), it runs now, and not again for the same revision.
    n4 = edit(n3, "Beta 2", "Beta II")
    await coordinator.save(n4, 4, sha(n3))
    await coordinator.project_now()
    assert "Beta II" in (folder / "content.html").read_text("utf-8")
    await coordinator.project_now()
    assert jobs.count("project") == 2
    coordinator.close()

    # A save that changes nothing makes no revision.
    assert (await coordinator.save(n4, 5, sha(n4)))["revision"] == 5 and coordinator.revisions.current().number == 5


async def test_an_unknown_baseline_is_asked_for(tmp_path: Path) -> None:
    """Catches: a save whose previous output is not known spliced against a guess; a baseline
    the cache holds under its name but with other bytes; maps that are not maps trusted."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    n1 = edit(o, "Beta two", "Beta 2")
    for asked in (sha(o), "zz", "../" * 30):
        with pytest.raises(NeedBaseline):
            await coordinator.save(n1, 1, asked)
    assert coordinator.revisions.current().number == 1
    baseline = await coordinator.baseline(o)
    assert (await coordinator.save(n1, 1, baseline))["revision"] == 2

    # The cache file of a baseline with other bytes, or maps that are not maps, are not trusted.
    path, maps_path = coordinator._baseline_paths(sha(n1))
    path.write_bytes(b"other")
    with pytest.raises(NeedBaseline):
        await coordinator.save(edit(n1, "Beta 2", "Beta 3"), 2, sha(n1))
    await coordinator.baseline(n1)
    maps_path.write_text(json.dumps({"rId": {"rId9": 3}}), "utf-8")
    with pytest.raises(NeedBaseline):
        await coordinator.save(edit(n1, "Beta 2", "Beta 3"), 2, sha(n1))


async def test_the_maps_of_a_save_stay_with_its_baseline_until_a_reload(tmp_path: Path) -> None:
    """Catches (Task 4 m11): the maps of a save stored under another baseline, kept after the
    editor reloads (a fresh load starts the editor's ids afresh)."""
    coordinator, _, _ = made(tmp_path)
    maps = {"rId": {"rId11": "rId12"}}
    o = current_bytes(coordinator)
    coordinator._keep_baseline(o, maps)
    assert coordinator._baseline(sha(o)) == (o, maps)
    await coordinator.baseline(o)
    assert coordinator._baseline(sha(o)) == (o, {})


async def test_a_late_save_is_rebased_or_kept_as_a_conflict(tmp_path: Path) -> None:
    """Review Focus. Catches: a save on an older revision written over the agent's batch (its
    change lost), or refused although it touches another paragraph; a clash written at all, or
    lost (no conflict copy)."""
    coordinator, events, _ = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    agent = await coordinator.agent_edit(1, [{"find": "Alpha one", "with": "Alpha agent", "block": "b0"}])
    assert agent["revision"] == 2 and agent["changed"] == ["b0"]

    late = edit(o, "Gamma three", "Gamma owner")
    answer = await coordinator.save(late, 1, baseline)
    assert answer["revision"] == 3
    text = main_part(current_bytes(coordinator))
    assert "Alpha agent" in text and "Gamma owner" in text and "Beta two" in text
    assert main_part((coordinator.folder / "document.docx").read_bytes()) == text

    clash = edit(o, "Alpha one", "Alpha owner")
    before = (coordinator.folder / "document.docx").read_bytes()
    with pytest.raises(Conflict) as kept:
        await coordinator.save(clash, 1, baseline)
    assert kept.value.path.read_bytes() == clash and kept.value.path.parent == tmp_path / ".html-mcp-web/conflicts"
    assert kept.value.path.name.startswith("Letter-") and coordinator.conflict_file(kept.value.path.name) == kept.value.path
    assert "Alpha agent" in str(kept.value) or "b0" in str(kept.value), str(kept.value)
    assert (coordinator.folder / "document.docx").read_bytes() == before and coordinator.revisions.current().number == 3
    # A second clash the same second is kept beside the first; the same bytes are kept once.
    other = edit(o, "Alpha one", "Alpha other")
    with pytest.raises(Conflict) as again:
        await coordinator.save(other, 1, baseline)
    assert again.value.path != kept.value.path and again.value.path.read_bytes() == other
    os.utime(kept.value.path, (1000, 1000))
    with pytest.raises(Conflict) as same:
        await coordinator.save(clash, 1, baseline)
    assert same.value.path == kept.value.path and len(list(coordinator.conflicts.iterdir())) == 2
    # Newest first, by when each was last kept.
    assert [copy["name"] for copy in coordinator.kept()] == [kept.value.path.name, again.value.path.name]
    assert [event["type"] for event in events].count("native-conflict") == 3
    assert coordinator.conflict_file("../Letter-20260101-000000.docx") is None
    assert coordinator.conflict_file("Other-20260101-000000.docx") is None


async def test_typing_after_a_rebased_save_goes_onto_what_the_editor_holds(tmp_path: Path) -> None:
    """The editor still shows the file without the agent's batch while its next save comes, before
    the page reloads it. Catches: that save spliced as if the editor held the batch, which wrote
    the owner's paragraph over the agent's; one refused although it only goes on in the owner's
    own paragraph; an answer that does not say the editor is behind the file."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    await coordinator.agent_edit(1, [{"find": "Alpha one", "with": "Alpha agent", "block": "b0"}])
    late = edit(o, "Gamma three", "Gamma owner")
    first = await coordinator.save(late, 1, baseline)
    assert first["revision"] == 3 and first["rebased"] is True
    more = edit(late, "Gamma owner", "Gamma owner typed on")
    second = await coordinator.save(more, first["revision"], first["baseline"])
    assert second["revision"] == 4 and second["rebased"] is True
    text = main_part(current_bytes(coordinator))
    assert "Alpha agent" in text and "Gamma owner typed on" in text
    over = edit(more, "Alpha one", "Alpha owner")
    with pytest.raises(Conflict) as kept:
        await coordinator.save(over, second["revision"], second["baseline"])
    assert kept.value.path.read_bytes() == over
    assert main_part(current_bytes(coordinator)) == text and coordinator.revisions.current().number == 4


NEW_PARAGRAPH = "</w:p><w:p><w:r><w:t>New words</w:t></w:r></w:p>"


def grown(data: bytes) -> bytes:
    """*data* with a paragraph after the first, which nothing in the file tells from a second one."""
    return edit(data, "Alpha one</w:t></w:r></w:p>", "Alpha one</w:t></w:r>" + NEW_PARAGRAPH)


@pytest.mark.parametrize("change, once", [
    (grown, "New words"), (lambda data: edit(data, "Alpha one", "Alpha one two"), "Alpha one two"),
    (lambda data: edit(data, "<w:p><w:r><w:t>Beta two</w:t></w:r></w:p>", ""), "Alpha one")],
    ids=["a paragraph added", "words typed", "a paragraph deleted"])
async def test_a_rebased_save_sent_again_is_written_once(tmp_path: Path, change, once: str) -> None:
    """Review of Task 10, 3a. The agent wrote, the owner's save went onto that, and its answer was
    lost. Catches: the same save written a second time (a paragraph twice), or kept as a conflict
    with itself; the page not told that the editor lacks the agent's words, or given a baseline
    from which its next save is counted wrong."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    await coordinator.agent_edit(1, [{"find": "Gamma three", "with": "Gamma agent", "block": "b2"}])
    n1 = change(o)
    first = await coordinator.save(n1, 1, baseline, save_id="a" * 32)
    text = main_part(current_bytes(coordinator))
    again = await coordinator.save(n1, 1, baseline, save_id="a" * 32)
    assert again == {**first, "blocks": []} and first["revision"] == 3 and first["rebased"] is True
    assert main_part(current_bytes(coordinator)) == text and text.count(once) == 1 and "Gamma agent" in text
    assert not coordinator.conflicts.exists()


async def test_the_same_edit_undone_elsewhere_is_written(tmp_path: Path) -> None:
    """Review of Task 10, 5. Catches: a save taken for one sent again because another device once
    wrote the same bytes, and undid them: nothing written, and the page told it was."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    typed = edit(o, "Alpha one", "Alpha yes")
    other = await coordinator.save(typed, 1, baseline, save_id="a" * 32)
    await coordinator.save(o, 2, other["baseline"], save_id="b" * 32)
    assert (await coordinator.save(typed, 1, baseline, save_id="c" * 32))["revision"] == 4
    assert "Alpha yes" in main_part(current_bytes(coordinator))


@pytest.mark.parametrize("lost", [False, True], ids=["cache kept", "cache lost"])
async def test_a_save_after_a_restart_goes_onto_what_the_editor_holds(tmp_path: Path, lost: bool) -> None:
    """Review of Task 10, 3b and 6. The server restarts after a rebased save, before the page has
    loaded the file again. Catches: the next save counted from before that one (its paragraph
    twice); the editor's ids forgotten; with the cache lost too, the first save sent again by its
    id from the output before it not giving the baseline back."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    await coordinator.agent_edit(1, [{"find": "Gamma three", "with": "Gamma agent", "block": "b2"}])
    n1 = grown(o)
    first = await coordinator.save(n1, 1, baseline, save_id="a" * 32)
    maps = {"charPr": {"9": "12"}}
    coordinator._keep_baseline(LETTER, maps)
    coordinator.close()
    if lost:
        shutil.rmtree(coordinator.cache)
    again, _, _ = made(tmp_path)
    more = edit(n1, "Beta two", "Beta typed later")
    if lost:
        with pytest.raises(NeedBaseline):
            await again.save(more, first["revision"], first["baseline"], save_id="b" * 32)
        rebuilt = await again.save(n1, 1, await again.baseline(o), save_id="a" * 32)
        assert rebuilt == {**first, "blocks": []}
    else:
        assert again._baseline(sha(LETTER)) == (LETTER, maps)
    await again.save(more, first["revision"], first["baseline"], save_id="b" * 32)
    text = main_part(current_bytes(again))
    assert text.count("New words") == 1 and "Beta typed later" in text and "Gamma agent" in text
    assert [revision.batch for revision in again.revisions.list() if revision.by == "owner"] == ["b" * 32, "a" * 32]


CONTRACT = word_docx("<w:p><w:r><w:t>Contract title</w:t></w:r></w:p><w:p><w:r><w:t>Clause 1: pay 100</w:t></w:r></w:p>"
                     "<w:p><w:r><w:t>Clause 2: sign</w:t></w:r></w:p>")


@pytest.mark.parametrize("base", [1, 2], ids=["a revision both have", "a revision it has not"])
async def test_a_save_never_goes_into_another_file_of_the_same_name(tmp_path: Path, base: int) -> None:
    """Review of Task 10, 1. The page holds a file that was removed, and another was imported under
    its name, whose revisions start at 1 as well. Catches: the old file's words written into the
    new one; the owner's version dropped; the page asked for a baseline of the old file, from
    which it would be."""
    old = edit(LETTER, "Beta two", "Beta before") if base == 2 else LETTER
    imported(tmp_path, CONTRACT)
    coordinator, _, _ = made(tmp_path)
    typed = edit(old, "Gamma three", "Gamma typed")
    for baseline in (sha(old), await coordinator.baseline(old)):
        with pytest.raises(Conflict) as kept:
            await coordinator.save(typed, base, baseline, save_id="a" * 32, sha256=sha(old))
        assert kept.value.path.read_bytes() == typed and "another file" in str(kept.value) and kept.value.replaced
    assert current_bytes(coordinator) == CONTRACT and coordinator.revisions.current().number == 1
    assert (coordinator.folder / "document.docx").read_bytes() == CONTRACT


@pytest.mark.parametrize("write", ["save", "agent", "restore"])
async def test_a_file_put_in_its_place_during_a_write_is_left_alone(tmp_path: Path, write: str) -> None:
    """Catches: another file imported under the name while the splice of the one before ran, and
    that splice's result written as the new file's next revision."""
    project = tmp_path / "project"
    coordinator, _, _ = made(project)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    if write == "restore":
        await coordinator.save(edit(o, "Beta two", "Beta 2"), 1, baseline)
    splice, check = coordinator.child, coordinator._take_disk

    def replaced() -> None:
        shutil.rmtree(project)
        project.mkdir()
        imported(project, CONTRACT)

    async def child(job: dict) -> dict:
        answer = await splice(job)
        if job["do"] == "splice":
            replaced()
        return answer

    async def taken() -> None:
        await check()
        replaced()
    if write == "restore":
        coordinator._take_disk = taken
    else:
        coordinator.child = child
    with pytest.raises(ReceivedFileError if write != "save" else Conflict, match="another file"):
        await {"save": lambda: coordinator.save(edit(o, "Beta two", "Beta typed"), 1, baseline, sha256=sha(o)),
               "agent": lambda: coordinator.agent_edit(1, [{"find": "Beta two", "with": "Beta agent", "block": "b1"}]),
               "restore": lambda: coordinator.restore(1, sha256=sha(o))}[write]()
    assert current_bytes(coordinator) == CONTRACT and coordinator.revisions.current().number == 1
    assert coordinator.document.read_bytes() == CONTRACT


async def test_an_edit_or_a_restore_of_the_file_before_is_refused(tmp_path: Path) -> None:
    """Catches: the agent's refs, or the version chosen in a list, taken for those of another file
    that has the name now."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    await coordinator.save(edit(o, "Beta two", "Beta 2"), 1, await coordinator.baseline(o))
    other = sha(CONTRACT)
    with pytest.raises(Stale, match="read it again"):
        await coordinator.agent_edit(2, [{"find": "Beta 2", "with": "x", "block": "b1"}], sha256=other)
    with pytest.raises(ReceivedFileError, match="another file"):
        await coordinator.restore(1, sha256=other)
    assert coordinator.revisions.current().number == 2
    assert (await coordinator.agent_edit(2, [{"find": "Beta 2", "with": "Beta x", "block": "b1"}],
                                         sha256=coordinator.revisions.current().sha256))["revision"] == 3
    assert (await coordinator.restore(1, sha256=sha(o)))["revision"] == 4


async def test_a_document_opened_in_its_place_in_the_editor_is_not_saved(tmp_path: Path) -> None:
    """Review of Task 10, 2. The file is marked for the load the editor has of it. Catches: a
    document opened in the editor in the place of this one saved over it, whether it has no mark
    or the mark of another load; a mark that reaches the working file, a revision or a conflict
    copy, by a save, a save again, a rebased one or a copy over document.docx."""
    coordinator, _, _ = made(tmp_path)
    o = stamped(LETTER)
    assert o != stamped(LETTER) and unstamped(o)[0] != o
    assert unstamped(stamped(o))[1] != unstamped(o)[1] and MARK not in names(unstamped(stamped(o))[0])
    baseline = await coordinator.baseline(o)
    for other in (CONTRACT, stamped(CONTRACT), edit(LETTER, "Beta two", "Beta x")):
        with pytest.raises(ReceivedFileError, match="another document"):
            await coordinator.save(other, 1, baseline)
    assert coordinator.revisions.current().number == 1 and not coordinator.conflicts.exists()

    n1 = edit(o, "Beta two", "Beta 2")
    first = await coordinator.save(n1, 1, baseline)
    n2 = edit(n1, "Beta 2", "Beta 3")
    assert (await coordinator.save(n2, 2, first["baseline"]))["revision"] == 3
    await coordinator.agent_edit(3, [{"find": "Gamma three", "with": "Gamma agent", "block": "b2"}])
    late = await coordinator.save(edit(o, "Alpha one", "Alpha late"), 1, baseline)
    assert late["revision"] == 5 and late["rebased"]
    clash = edit(o, "Gamma three", "Gamma late")
    with pytest.raises(Conflict) as kept:
        await coordinator.save(clash, 1, baseline)
    assert main_part(kept.value.path.read_bytes()) == main_part(clash)
    coordinator.document.write_bytes(stamped(edit(current_bytes(coordinator), "Beta 3", "Beta 4")))
    await coordinator.disk_changed()
    assert "Beta 4" in main_part(current_bytes(coordinator)) and coordinator.revisions.current().by == "disk"
    await coordinator.restore(5)
    again = coordinator.for_editor()[1]
    await coordinator.save(edit(again, "Beta 3", "Beta 5"), 7, await coordinator.baseline(again))
    everywhere = [coordinator.document, kept.value.path, *coordinator.revisions.folder.glob("*.docx")]
    assert len(everywhere) == 10
    for path in everywhere:
        assert MARK not in names(path.read_bytes()) and MARK.encode() not in path.read_bytes(), path


async def test_a_save_sent_again_is_written_once(tmp_path: Path) -> None:
    """A page whose save was written but whose answer was lost sends the same bytes again. Catches:
    the second one kept as a conflict with the first, or made a revision of its own; the page told
    the editor is behind when it is not, or not told when the agent wrote since."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    n1 = edit(o, "Gamma three", "Gamma owner")
    first = await coordinator.save(n1, 1, baseline, save_id="a" * 32)
    assert first["revision"] == 2 and first["rebased"] is False and first["baseline"] == sha(n1)
    again = await coordinator.save(n1, 1, baseline, save_id="a" * 32)
    assert again["revision"] == 2 and again["rebased"] is False and again["baseline"] == sha(n1)
    await coordinator.agent_edit(2, [{"find": "Gamma owner", "with": "Gamma agent", "block": "b2"}])
    behind = await coordinator.save(n1, 1, baseline, save_id="a" * 32)
    assert behind["revision"] == 3 and behind["rebased"] is True and behind["blocks"] == []
    assert "Gamma agent" in main_part(current_bytes(coordinator))
    assert not coordinator.conflicts.exists()


async def test_an_agent_batch_flushes_locks_and_unlocks(tmp_path: Path) -> None:
    """Catches (F7): the batch run before the open editor's flush is written (the typed text lost
    or the batch on a stale file), the lock held while waiting for the flush (the flush then waits
    on the batch), refs taken from the flushed file; a batch with no editor open waiting the 3 s."""
    events: list[dict] = []
    holder: dict = {}

    async def editor_socket(message: dict) -> None:
        events.append(message)
        if message["type"] == "native-flush":
            coordinator = holder["coordinator"]
            asyncio.ensure_future(coordinator.save(holder["typed"], 1, holder["baseline"], message["token"]))

    coordinator, _, _ = made(tmp_path, editor_open=lambda: True)
    coordinator.broadcast = editor_socket
    holder["coordinator"] = coordinator
    o = current_bytes(coordinator)
    holder["baseline"] = await coordinator.baseline(o)
    holder["typed"] = edit(o, "Gamma three", "Gamma typed")
    answer = await coordinator.agent_edit(1, [{"find": "Alpha one", "with": "Alpha agent", "block": "b0"}])
    order = [(event["type"], event.get("by")) for event in events]
    assert order == [("native-flush", None), ("native-lock", None), ("native-revision", "owner"),
                     ("native-revision", "agent"), ("native-unlock", None)]
    assert answer["revision"] == 3 and answer["batch"] and events[3]["batch"] == answer["batch"]
    text = main_part(current_bytes(coordinator))
    assert "Gamma typed" in text and "Alpha agent" in text
    # The host edited the revision the agent read, so its refs held.
    assert coordinator.host.edited == [o]
    with pytest.raises(Stale) as stale:
        await coordinator.agent_edit(1, [])
    assert stale.value.current == 3

    # No editor open: no wait.
    quiet, quiet_events, _ = made(tmp_path / "quiet", flush_seconds=60)
    started = time.monotonic()
    await quiet.agent_edit(1, [{"find": "Beta two", "with": "Beta agent", "block": "b1"}])
    assert time.monotonic() - started < 30
    assert [event["type"] for event in quiet_events] == ["native-flush", "native-lock", "native-revision",
                                                         "native-unlock"]


async def test_overlapping_batches_unlock_the_editor_once_both_are_done(tmp_path: Path) -> None:
    """Review M8. Catches: the first batch's unlock freeing the editor while the second still runs."""
    coordinator, events, _ = made(tmp_path)
    await asyncio.gather(
        coordinator.agent_edit(1, [{"find": "Alpha one", "with": "Alpha agent", "block": "b0"}]),
        coordinator.agent_edit(1, [{"find": "Gamma three", "with": "Gamma agent", "block": "b2"}]))
    kinds = [event["type"] for event in events]
    assert kinds.count("native-unlock") == 1 and kinds[-1] == "native-unlock"
    assert kinds.count("native-revision") == 2
    text = main_part(current_bytes(coordinator))
    assert "Alpha agent" in text and "Gamma agent" in text


async def test_a_refused_batch_unlocks_and_writes_nothing(tmp_path: Path) -> None:
    """Catches: the editor left locked after a refusal; a refused batch that leaves a revision;
    a batch whose rebase meets the owner's flush at the same paragraph written anyway."""
    coordinator, events, _ = made(tmp_path)
    before = (coordinator.folder / "document.docx").read_bytes()
    coordinator.host.refuse = "b9 is not a block of this file; nothing was written"
    with pytest.raises(ReceivedFileError, match="b9 is not a block"):
        await coordinator.agent_edit(1, [{"find": "Alpha one", "with": "x", "block": "b9"}])
    assert events[-1] == {"type": "native-unlock", "alias": "Letter"}
    assert coordinator.revisions.current().number == 1 and (coordinator.folder / "document.docx").read_bytes() == before

    # The owner's flush changed the paragraph the batch changes: refused by name, unlocked, nothing written.
    coordinator.host.refuse = None
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)

    async def flushing(message: dict) -> None:
        events.append(message)
        if message["type"] == "native-flush":
            await coordinator.save(edit(o, "Alpha one", "Alpha typed"), 1, baseline, message["token"])

    coordinator.broadcast = flushing
    with pytest.raises(ReceivedFileError, match="the agent's batch was not written"):
        await coordinator.agent_edit(1, [{"find": "Alpha one", "with": "Alpha agent", "block": "b0"}])
    assert events[-1]["type"] == "native-unlock" and coordinator.revisions.current().number == 2
    assert "Alpha typed" in main_part(current_bytes(coordinator))


async def test_undo_takes_one_batch_back(tmp_path: Path) -> None:
    """Catches: an undo that takes back every batch since, or the last one instead of the one
    named; the paragraph given back not as received; an undo over the owner's later change."""
    coordinator, _, _ = made(tmp_path)
    first = await coordinator.agent_edit(1, [{"find": "Alpha one", "with": "Alpha agent", "block": "b0"}])
    second = await coordinator.agent_edit(2, [{"find": "Gamma three", "with": "Gamma agent", "block": "b2"}])
    undone = await coordinator.undo(first["batch"])
    assert undone["revision"] == 4 and coordinator.revisions.current().by == "undo"
    text = main_part(current_bytes(coordinator))
    assert "Alpha one" in text and "Gamma agent" in text
    received_alpha = main_part(LETTER).split("<w:p>")[1]
    assert received_alpha in text
    with pytest.raises(ReceivedFileError, match="undone already"):
        await coordinator.undo(first["batch"])
    # A batch past others is taken back alone: the file before it is the one before its revision.
    third = await coordinator.agent_edit(4, [{"find": "Beta two", "with": "Beta agent", "block": "b1"}])
    assert (await coordinator.undo(third["batch"]))["revision"] == 6
    text = main_part(current_bytes(coordinator))
    assert "Alpha one" in text and "Beta two" in text and "Gamma agent" in text

    # The owner changes the second batch's paragraph: its undo refuses, naming it, and writes nothing.
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    await coordinator.save(edit(o, "Gamma agent", "Gamma owner"), 6, baseline)
    with pytest.raises(ReceivedFileError, match="Gamma owner") as refused:
        await coordinator.undo(second["batch"])
    assert "not undone" in str(refused.value)
    assert coordinator.revisions.current().number == 7
    with pytest.raises(ReceivedFileError, match="no batch"):
        await coordinator.undo("nothing")


CONTROL = word_docx(
    "<w:p><w:r><w:t>Alpha one</w:t></w:r></w:p>"
    '<w:sdt><w:sdtPr><w:alias w:val="name"/><w:id w:val="5"/><w:showingPlcHdr/></w:sdtPr><w:sdtContent>'
    "<w:p><w:r><w:t>Your name</w:t></w:r></w:p></w:sdtContent></w:sdt><w:p><w:r><w:t>Gamma three</w:t></w:r></w:p>")


def settings(data: bytes) -> list[str]:
    """The names of what the content control's settings hold, those of its look after the look's."""
    from lxml import etree

    root = etree.fromstring(main_part(data).encode())
    return [etree.QName(node).localname for node in next(root.iter("{*}sdtPr")).iterdescendants()]


async def test_an_undo_beside_a_setting_made_in_word_keeps_the_order_of_the_settings(tmp_path: Path) -> None:
    """The agent fills a placeholder, which the Word engine writes by taking w:showingPlcHdr away; the
    owner locks the control in Word and copies the file back; the batch is undone. Catches: the
    placeholder's mark written before the lock, where the schema has it after."""
    imported(tmp_path, CONTROL)
    coordinator, _, _ = made(tmp_path)
    batch = await coordinator.agent_edit(1, [
        {"find": "Your name", "with": "Kim", "block": "b1"},
        {"find": "<w:showingPlcHdr/>", "with": "", "block": "b1"}])
    locked = edit(current_bytes(coordinator), '<w:id w:val="5"/>', '<w:id w:val="5"/><w:lock w:val="sdtLocked"/>')
    (coordinator.folder / "document.docx").write_bytes(locked)
    await coordinator.undo(batch["batch"])
    assert settings(current_bytes(coordinator)) == ["alias", "id", "lock", "showingPlcHdr"]
    assert "Your name" in main_part(current_bytes(coordinator))


async def test_a_late_save_gives_a_control_no_second_look(tmp_path: Path) -> None:
    """Catches: two w:rPr in one w:sdtPr, or two w:color in one w:rPr, when the agent and the owner each
    gave the control's own look something and the save is late."""
    imported(tmp_path, CONTROL)
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)

    def look(properties: str) -> dict:
        return {"find": "<w:sdtPr><w:alias", "with": f"<w:sdtPr><w:rPr>{properties}</w:rPr><w:alias"}

    await coordinator.agent_edit(1, [{**look('<w:color w:val="FF0000"/>'), "block": "b1"}])
    bold, blue = (edit(o, *look(properties).values()) for properties in ("<w:b/>", '<w:color w:val="0000FF"/>'))
    await coordinator.save(bold, 1, baseline)
    assert settings(current_bytes(coordinator))[:3] == ["rPr", "b", "color"]
    before = current_bytes(coordinator)
    with pytest.raises(Conflict):
        await coordinator.save(blue, 1, baseline)
    assert current_bytes(coordinator) == before


async def test_restore_writes_an_old_revision_as_a_new_one(tmp_path: Path) -> None:
    coordinator, events, _ = made(tmp_path)
    await coordinator.agent_edit(1, [{"find": "Alpha one", "with": "Alpha agent", "block": "b0"}])
    assert await coordinator.restore(1) == {"revision": 3}
    assert current_bytes(coordinator) == LETTER and (coordinator.folder / "document.docx").read_bytes() == LETTER
    assert coordinator.revisions.current().by == "restore" and events[-1]["by"] == "restore"
    assert await coordinator.restore(3) == {"revision": 3}


async def test_a_file_copied_over_document_becomes_a_revision(tmp_path: Path) -> None:
    """Catches (F22): the coordinator's own write taken as a disk change; a copied file that opens
    not taken; a damaged one taken, or served, or written over."""
    coordinator, events, jobs = made(tmp_path)
    document = coordinator.folder / "document.docx"
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    await coordinator.save(edit(o, "Beta two", "Beta saved"), 1, baseline)
    await coordinator.disk_changed()
    assert coordinator.revisions.current().number == 2 and "check" not in jobs

    copied = edit(current_bytes(coordinator), "Gamma three", "Gamma copied")
    document.write_bytes(copied)
    await coordinator.disk_changed()
    assert coordinator.revisions.current().by == "disk" and current_bytes(coordinator) == copied
    assert events[-1]["type"] == "native-revision" and events[-1]["by"] == "disk"

    document.write_bytes(copied[:-40])
    await coordinator.disk_changed()
    assert events[-1]["type"] == "native-disk-refused" and "document.docx" in events[-1]["message"]
    assert coordinator.revisions.current().number == 3 and current_bytes(coordinator) == copied
    assert document.read_bytes() == copied[:-40] and coordinator.state()["disk"] == events[-1]["message"]


@needs_browser  # the build pours the pages in one
@pytest.mark.parametrize("way", ["decided", "owner", "disk"])
async def test_the_read_page_builds_once_struck_out_words_are_gone(tmp_path: Path, way: str) -> None:
    """Catches: the page Read shows, made from the file as it is now, held against the file as it was
    received, by which a tracked deletion that went for good stopped every build after it."""
    from html_mcp_web.document.build import build

    line = ('<w:p><w:r><w:t>Beta two</w:t></w:r><w:del w:id="7" w:author="A" w:date="2026-01-01T00:00:00Z">'
            "<w:r><w:delText>struck out</w:delText></w:r></w:del></w:p>")
    folder = imported(tmp_path, word_docx(f"<w:p><w:r><w:t>Alpha one</w:t></w:r></w:p>{line}"
                                          "<w:p><w:r><w:t>Gamma three</w:t></w:r></w:p>"))
    coordinator, _, _ = made(tmp_path)
    content, page, skin = folder / "content.html", folder / "page.html", REPO / "templates" / "neutral-document"
    await coordinator.project_now()
    await asyncio.to_thread(build, content, page, skin)
    assert "struck out" in page.read_text("utf-8")
    o = current_bytes(coordinator)
    if way == "decided":
        await coordinator.agent_edit(1, [{"op": "decide_changes", "find": line, "with": "", "block": "b1"}])
    elif way == "owner":
        await coordinator.save(edit(o, line, ""), 1, await coordinator.baseline(o))
    else:
        coordinator.document.write_bytes(edit(o, line, ""))
        await coordinator.disk_changed()
    assert "struck out" not in main_part(current_bytes(coordinator))
    await coordinator.project_now()
    assert "struck out" not in content.read_text("utf-8")
    await asyncio.to_thread(build, content, page, skin)
    text = page.read_text("utf-8")
    assert "struck out" not in text and "Gamma three" in text
    # All of it is the file's own, which the checks of the page leave alone.
    assert text.count('data-received=""') >= 2


async def test_a_crash_between_the_log_and_the_working_file_is_finished_on_start(tmp_path: Path) -> None:
    """Catches: a working file a revision behind its log read on start as a file copied over it,
    which would write the old file back as a revision by disk."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    coordinator.revisions.append(edit(o, "Beta two", "Beta logged"), "owner", None, [])
    again, events, _ = made(tmp_path)
    assert "Beta logged" in main_part((again.folder / "document.docx").read_bytes())
    await again.start()
    again.close()
    assert again.revisions.current().number == 2 and not events


async def test_a_working_file_left_behind_is_brought_forward_not_taken_as_a_copy(tmp_path: Path,
                                                                               monkeypatch) -> None:
    """Catches: a working file two revisions behind (its writes failed after the log line, as
    Windows refuses to replace a file Word holds open) taken on start as a file copied over it,
    which would write the old file back as the newest revision; a save answered as failed though
    its revision was made; a working file left behind after the next write."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    for text in ("Beta one behind", "Beta two behind"):
        coordinator.revisions.append(edit(o, "Beta two", text), "owner", None, [])
    again, events, jobs = made(tmp_path)
    await again.start()
    again.close()
    assert "Beta two behind" in main_part((again.folder / "document.docx").read_bytes())
    assert again.revisions.current().number == 3 and "check" not in jobs and not events

    from html_mcp_web.native import session

    written = session.write_atomically
    refused = []

    def held_open(path, data):
        if path == again.document and not refused:
            refused.append(path)
            raise PermissionError(13, "the file is open in another program")
        written(path, data)

    monkeypatch.setattr(session, "write_atomically", held_open)
    now = current_bytes(again)
    baseline = await again.baseline(now)
    answer = await again.save(edit(now, "Gamma three", "Gamma saved"), 3, baseline)
    assert answer["revision"] == 4 and refused and events[-2]["revision"] == 4
    assert "Gamma saved" not in main_part(again.document.read_bytes())
    # The watcher's word, or a later look, finds the file behind: it is brought forward, not taken.
    await again.disk_changed()
    assert again.revisions.current().number == 4 and "check" not in jobs
    assert again.document.read_bytes() == current_bytes(again)


def held_open(monkeypatch, coordinator: Coordinator) -> list[bool]:
    """Every write of the working file refused, as Windows does while Word holds it open, until the
    list answered is emptied; its writes are tried again at once."""
    from html_mcp_web.native import session

    monkeypatch.setattr(session, "AGAIN_SECONDS", 0.05)
    written, held = session.write_atomically, [True]

    def write(path, data):
        if path == coordinator.document and held:
            raise PermissionError(13, "Permission denied", str(path))
        written(path, data)

    monkeypatch.setattr(session, "write_atomically", write)
    return held


async def until(test) -> None:
    for _ in range(200):
        if test():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("it did not come")


@pytest.mark.parametrize("write", ["save", "agent", "undo", "restore"])
async def test_a_working_file_that_cannot_be_written_is_told_and_written_later(tmp_path: Path, monkeypatch,
                                                                              write: str) -> None:
    """Review 1b, 2. Catches: a revision the page calls saved while document.docx lacks it, by any
    write; one never told as over; one written only at the next revision."""
    coordinator, events, _ = made(tmp_path)
    batch = (await coordinator.agent_edit(1, [{"find": "Alpha one", "with": "Alpha agent", "block": "b0"}]))["batch"]
    now, stood = current_bytes(coordinator), coordinator.document.read_bytes()
    held = held_open(monkeypatch, coordinator)
    baseline = await coordinator.baseline(now)
    answer = await {
        "save": lambda: coordinator.save(edit(now, "Beta two", "Beta saved"), 2, baseline),
        "agent": lambda: coordinator.agent_edit(2, [{"find": "Beta two", "with": "Beta agent", "block": "b1"}]),
        "undo": lambda: coordinator.undo(batch),
        "restore": lambda: coordinator.restore(1)}[write]()
    said = coordinator.state()["behind"]
    assert answer["revision"] == 3 and coordinator.document.read_bytes() == stood != current_bytes(coordinator)
    assert "Version 3" in said and "document.docx" in said and str(tmp_path) not in said
    told = [event for event in events if event["type"] == "native-behind"]
    assert told == [{"type": "native-behind", "alias": "Letter", "message": said}]
    if write == "save":
        assert answer["behind"] == said
    if write == "agent":
        assert said in answer["notes"]
    await asyncio.sleep(0.3)
    assert coordinator.state()["behind"] == said and len([1 for event in events if event["type"] == "native-behind"]) == 1
    held.clear()
    await until(lambda: events[-1].get("message", "") is None)
    assert coordinator.state()["behind"] is None
    assert coordinator.document.read_bytes() == current_bytes(coordinator) and coordinator.revisions.current().number == 3
    assert events[-1] == {"type": "native-behind", "alias": "Letter", "message": None}
    assert not coordinator.conflicts.exists()
    coordinator.close()


async def test_a_later_write_leaves_a_file_changed_by_somebody_else_alone(tmp_path: Path, monkeypatch) -> None:
    """Review 1b, 2. Word holds the file open, and saves. Catches: the write tried again over that
    save; the version it did not hold gone without a word; a file taken away not put back."""
    coordinator, events, _ = made(tmp_path)
    o = current_bytes(coordinator)
    held = held_open(monkeypatch, coordinator)
    await coordinator.save(edit(o, "Beta two", "Beta saved"), 1, await coordinator.baseline(o))
    in_word = edit(o, "Gamma three", "Gamma in Word")
    coordinator.document.write_bytes(in_word)
    held.clear()
    await until(lambda: events[-1]["type"] == "native-disk-refused")
    assert coordinator.document.read_bytes() == in_word == current_bytes(coordinator)
    assert [revision.by for revision in coordinator.revisions.list()] == ["disk", "owner", "import"]
    assert [event["message"] for event in events if event["type"] == "native-behind"][-1] is None
    assert "version 2" in events[-1]["message"] and events[-1]["type"] == "native-disk-refused"
    assert coordinator.state()["disk"] == events[-1]["message"]

    held.append(True)
    await coordinator.restore(2)
    coordinator.document.unlink()
    held.clear()
    await until(lambda: coordinator.state()["behind"] is None)
    assert coordinator.document.read_bytes() == current_bytes(coordinator) and "Beta saved" in main_part(
        current_bytes(coordinator))
    coordinator.close()


async def test_a_server_started_while_the_file_is_held_open_serves_it(tmp_path: Path, monkeypatch) -> None:
    """Review 1b, 2. Catches: an artifact that cannot be edited at all because its working file, a
    revision behind, could not be written as the server started."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    coordinator.revisions.append(edit(o, "Beta two", "Beta logged"), "owner", None, [])
    held = held_open(monkeypatch, coordinator)
    again, events, _ = made(tmp_path)
    assert "Version 2" in again.state()["behind"]
    await again.start()
    held.clear()
    await until(lambda: again.state()["behind"] is None)
    assert "Beta logged" in main_part(again.document.read_bytes()) and again.revisions.current().number == 2
    again.close()


async def test_a_refused_save_keeps_its_bytes_until_the_session_saves(tmp_path: Path) -> None:
    """Review 1b, 1. Catches: words whose save was refused in the page alone, which a tablet drops with
    its tab; a copy for every try; one that outlives the save that holds its words, or that goes
    with another editor's save; a clash's copy taken away with it."""
    coordinator, events, _ = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    mine, other = "a" * 32, "b" * 32
    splice = coordinator.child

    async def refusing(job: dict) -> dict:
        return {"refused": "a drawing changed; nothing was saved"} if job["do"] == "splice" else await splice(job)

    def copies() -> list[str]:
        return sorted(main_part(coordinator.conflict_file(copy["name"]).read_bytes()) for copy in coordinator.kept())

    coordinator.child = refusing
    drafts = [edit(o, "Beta two", text) for text in ("Beta x", "Beta xy")]
    for n1 in (*drafts, drafts[1]):
        with pytest.raises(ReceivedFileError, match="a drawing") as refused:
            await coordinator.save(n1, 1, baseline, session=mine)
        assert coordinator.conflict_file(refused.value.kept).read_bytes() == n1
    assert copies() == [main_part(drafts[1])] and not events
    elsewhere = edit(o, "Gamma three", "Gamma x")
    with pytest.raises(ReceivedFileError):
        await coordinator.save(elsewhere, 1, baseline, session=other)
    coordinator.child = splice
    # A server started again knows whose copy is whose.
    again, events, _ = made(tmp_path)
    assert len(again.kept()) == 2
    await again.save(drafts[1], 1, baseline, session=mine)
    assert [main_part(again.conflict_file(copy["name"]).read_bytes()) for copy in again.kept()] == [main_part(elsewhere)]
    assert events[-1] == {"type": "native-conflict", "alias": "Letter", "conflict": None}

    # A clash keeps a copy of its own, which no later save takes away.
    again.child = refusing
    clash = edit(o, "Beta two", "Beta clash")
    with pytest.raises(ReceivedFileError):
        await again.save(clash, 1, baseline, session=mine)
    again.child = splice
    with pytest.raises(Conflict) as kept:
        await again.save(clash, 1, baseline, session=mine)
    now = current_bytes(again)
    await again.save(edit(now, "Alpha one", "Alpha 1"), 2, await again.baseline(now), session=mine)
    assert {copy["name"] for copy in again.kept()} > {kept.value.path.name} and len(again.kept()) == 2
    again.close()


async def test_a_refused_copy_is_kept_before_any_write_replaces_it(tmp_path: Path) -> None:
    """Review C1(a). Catches: a file copied over document.docx that the checks refuse, "left for
    the owner", then replaced by the next batch, save, undo or restore and kept nowhere."""
    coordinator, events, _ = made(tmp_path)
    document = coordinator.document
    broken = LETTER[:-40]
    document.write_bytes(broken)
    await coordinator.disk_changed()
    refused = events[-1]
    assert refused["type"] == "native-disk-refused" and refused["conflict"].startswith("Letter-")
    kept = coordinator.conflict_file(refused["conflict"])
    assert kept is not None and kept.read_bytes() == broken
    await coordinator.agent_edit(1, [{"find": "Alpha one", "with": "Alpha agent", "block": "b0"}])
    assert "Alpha agent" in main_part(document.read_bytes())
    assert sorted(path.read_bytes() for path in coordinator.conflicts.iterdir()) == [broken]

    # Not seen by the watcher yet: the next write keeps it first.
    other = LETTER[:-80]
    for write in (lambda: coordinator.restore(1),
                  lambda: coordinator.save(edit(current_bytes(coordinator), "Gamma three", "Gamma owner"),
                                           coordinator.revisions.current().number, saved_baseline)):
        document.write_bytes(other)
        saved_baseline = await coordinator.baseline(current_bytes(coordinator))
        await write()
        assert other in [path.read_bytes() for path in coordinator.conflicts.iterdir()]
        assert document.read_bytes() == current_bytes(coordinator)
        other = other[:-10]
    # A copy that passes is taken as a revision by "disk" before the restore, not set aside.
    in_word = edit(current_bytes(coordinator), "Beta two", "Beta in Word")
    document.write_bytes(in_word)
    await coordinator.restore(1)
    assert [revision.by for revision in coordinator.revisions.list()][:2] == ["restore", "disk"]
    assert in_word not in [path.read_bytes() for path in coordinator.conflicts.iterdir()]


async def test_a_word_save_before_the_watcher_is_taken_before_the_next_write(tmp_path: Path) -> None:
    """Review C1(b). Catches: the owner's save in Word, landing before the watcher's word reaches
    the coordinator, written over by the next save or batch and kept in no revision."""
    coordinator, _, jobs = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    coordinator.document.write_bytes(edit(o, "Gamma three", "Gamma in Word"))
    answer = await coordinator.save(edit(o, "Beta two", "Beta saved"), 1, baseline)
    assert [revision.by for revision in coordinator.revisions.list()] == ["owner", "disk", "import"]
    text = main_part(current_bytes(coordinator))
    assert answer["revision"] == 3 and "Gamma in Word" in text and "Beta saved" in text
    assert coordinator.document.read_bytes() == current_bytes(coordinator)

    now = current_bytes(coordinator)
    coordinator.document.write_bytes(edit(now, "Alpha one", "Alpha in Word"))
    await coordinator.agent_edit(3, [{"find": "Beta saved", "with": "Beta agent", "block": "b1"}])
    text = main_part(current_bytes(coordinator))
    assert "Alpha in Word" in text and "Beta agent" in text and "Gamma in Word" in text
    assert [revision.by for revision in coordinator.revisions.list()][:2] == ["agent", "disk"]
    assert not coordinator.conflicts.exists()


async def test_a_file_written_while_a_splice_runs_is_kept(tmp_path: Path) -> None:
    """Review C1(b), inside the lock. Catches: a Word save landing while the splice runs, replaced
    by the revision the splice makes."""
    coordinator, events, _ = made(tmp_path)
    o = current_bytes(coordinator)
    baseline = await coordinator.baseline(o)
    in_word = edit(o, "Gamma three", "Gamma in Word")
    splice = coordinator.child

    async def word_saves_meanwhile(job: dict) -> dict:
        answer = await splice(job)
        if job["do"] == "splice":
            coordinator.document.write_bytes(in_word)
        return answer

    coordinator.child = word_saves_meanwhile
    await coordinator.save(edit(o, "Beta two", "Beta saved"), 1, baseline)
    assert coordinator.document.read_bytes() == current_bytes(coordinator)
    assert [path.read_bytes() for path in coordinator.conflicts.iterdir()] == [in_word]
    kept = [event for event in events if event["type"] == "native-disk-refused"]
    assert kept and kept[-1]["conflict"] and "document.docx" in kept[-1]["message"]


async def test_a_file_copied_over_while_stopped_is_a_disk_revision(tmp_path: Path) -> None:
    """Review I3. Catches: the owner's copy of the received file over document.docx (to start over),
    made while the server was stopped, silently written back to the current revision on start."""
    coordinator, _, _ = made(tmp_path)
    o = current_bytes(coordinator)
    await coordinator.save(edit(o, "Beta two", "Beta saved"), 1, await coordinator.baseline(o))
    coordinator.close()
    coordinator.document.write_bytes(LETTER)
    again, events, _ = made(tmp_path)
    await again.start()
    again.close()
    assert again.revisions.current().by == "disk" and current_bytes(again) == LETTER
    assert again.document.read_bytes() == LETTER and events[-1]["by"] == "disk"

    # A project written before the marker: the revision before the current one is a crash's leftover.
    again.revisions.append(edit(LETTER, "Beta two", "Beta logged"), "owner", None, [])
    (again.revisions.folder / "written").unlink()
    third, events, _ = made(tmp_path)
    assert "Beta logged" in main_part(third.document.read_bytes()) and not events


async def test_the_blocks_of_a_long_save_are_found_at_once(tmp_path: Path) -> None:
    """Review I4. Catches: each written block's ref found by parsing the whole part again."""
    coordinator, _, _ = made(tmp_path)
    data = word_docx("".join(f"<w:p><w:r><w:t>Paragraph {n}</w:t></w:r></w:p>" for n in range(2000)))
    placed = [{"part": MAIN, "kind": "changed", "path": [0, n, 0]} for n in range(2000)]
    started = time.monotonic()
    refs = coordinator._blocks(data, placed)
    assert time.monotonic() - started < 1.0
    assert refs == [f"b{n}" for n in range(2000)]


def test_the_blocks_of_a_hangul_save_count_across_sections(tmp_path: Path) -> None:
    from html_mcp_web.native.host import host_ref
    from tests.received import hangul_hwpx

    para = '<hp:p id="{n}" paraPrIDRef="0" styleIDRef="0"><hp:run charPrIDRef="0"><hp:t>p{n}</hp:t></hp:run></hp:p>'
    data = hangul_hwpx("".join(para.format(n=n) for n in range(3)),
                       sections=["".join(para.format(n=n) for n in range(3, 7))])
    coordinator, _, _ = made(tmp_path)
    coordinator.fmt = "hwpx"
    placed = [{"part": "Contents/section1.xml", "kind": "changed", "path": [n]} for n in (0, 2)]
    placed += [{"part": "Contents/section0.xml", "kind": "added", "path": [1]}]
    assert coordinator._blocks(data, placed) == [host_ref(data, "hwpx", "Contents/section1.xml", "b0"),
                                                 host_ref(data, "hwpx", "Contents/section1.xml", "b2"),
                                                 host_ref(data, "hwpx", "Contents/section0.xml", "b1")]


CRASHING = """
import asyncio, os, sys
from pathlib import Path
from html_mcp_web.native import revisions
from html_mcp_web.native.revisions import Revisions
from html_mcp_web.native.session import Conflict, Coordinator, convert, converted
from html_mcp_web.received import worker
from html_mcp_web.received.record import read_record

project, action, stop, n1 = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), Path(sys.argv[4])
folder = project / "artifacts" / "Letter"
seen = []

def step(name):
    seen.append(name)
    if len(seen) == stop:
        os._exit(9)

revisions._step = step

async def child(job):
    return worker.run(job)

async def main():
    async def broadcast(message):
        pass
    if action == "convert":
        out = project / "export.docx"
        worker.run({"do": "export", "folder": str(folder), "content": str(folder / "content.html"), "out": str(out)})
        convert(project, "Letter", folder, record := read_record(folder), out.read_bytes())
        converted(folder, record)
        return
    coordinator = Coordinator("Letter", folder, "docx", Revisions(project, "Letter", "docx"), None, child, broadcast)
    if action == "save":
        # One revision is pruned as the save is made.
        revisions.KEEP = 1
        o = coordinator.revisions.bytes(coordinator.revisions.current().number)
        await coordinator.save(n1.read_bytes(), coordinator.revisions.current().number, await coordinator.baseline(o))
    elif action == "restore":
        await coordinator.restore(1)
    elif action == "conflict":
        try:
            await coordinator.save(n1.read_bytes(), 1, await coordinator.baseline(coordinator.revisions.bytes(1)))
        except Conflict:
            pass
    else:
        await coordinator.project_now()
    coordinator.close()

asyncio.run(main())
print("|".join(seen))
"""


def crash_at(template: Path, scratch: Path, action: str, stop: int, n1: Path) -> tuple[subprocess.CompletedProcess, Path]:
    project = scratch / f"{action}-{stop}"
    shutil.copytree(template, project)
    script = scratch / "crash.py"
    script.write_text(CRASHING, "utf-8")
    done = subprocess.run([sys.executable, "-X", "utf8", str(script), str(project), action, str(stop), str(n1)],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd=REPO, timeout=120,
                          env={**os.environ, "PYTHONPATH": str(REPO)})
    return done, project


WRITE = [*WRITE_STEPS]
COMMIT = [*WRITE_STEPS, *LOG_STEPS]
#: The steps of each write the crash test cuts, in order.
STEPS = {
    # The baseline kept; the revision; one revision pruned; the working file and its sha; the save's
    # output kept as the next baseline.
    "save": [*WRITE, *COMMIT, PRUNE_STEP, *WRITE, *WRITE, *WRITE],
    "restore": [*COMMIT, *WRITE, *WRITE],
    # The baseline kept, then the clashing save kept as a conflict copy.
    "conflict": [*WRITE, *WRITE],
    # content.html, then the sha it was made from.
    "project": [*WRITE, *WRITE],
    # Revision 1, the working file, its sha, the record.
    "convert": [*COMMIT, *WRITE, *WRITE, *WRITE],
}


async def template_for(action: str, root: Path) -> Path:
    template = root / "template"
    template.mkdir()
    if action == "convert":
        folder = template / import_file(template, template / ".html-mcp-web.yaml", LETTER, "Letter.docx",
                                        native=False)["folder"]
        content = folder / "content.html"
        content.write_text(content.read_text("utf-8").replace(">Beta two<", ">Beta pending<"), "utf-8")
        return template
    imported(template)
    coordinator, _, _ = made(template)
    o = current_bytes(coordinator)
    await coordinator.save(edit(o, "Beta two", "Beta before"), 1, await coordinator.baseline(o))
    coordinator.close()
    shutil.rmtree(template / ".html-mcp-web" / "native-cache", ignore_errors=True)
    return template


@pytest.mark.timeout(900)
@pytest.mark.parametrize("action", list(STEPS))
async def test_a_process_killed_at_any_step_of_a_write_keeps_the_received_file_and_the_last_revision(
        tmp_path: Path, action: str) -> None:
    """Catches: a write whose crash leaves a damaged revision, a log naming bytes that are not
    there, a received file touched, a working file that is neither revision, a half conflict copy,
    a half content file, or a half convert; and a start that does not bring the working file back
    to the last revision, or cannot write the next."""
    template = await template_for(action, tmp_path)
    n1 = tmp_path / "n1.docx"
    if action != "convert":
        before = Revisions(template, "Letter", "docx")
        last = before.current().number
        # A conflict's save, made on revision 1, changes the paragraph revision 2 changed.
        n1.write_bytes(edit(before.bytes(1), "Beta two", "Beta clash") if action == "conflict"
                       else edit(before.bytes(last), "Alpha one", "Alpha written"))
    content_before = (template / "artifacts/Letter/content.html").read_bytes()

    done, finished = crash_at(template, tmp_path, action, 0, n1)
    assert done.returncode == 0, done.stderr
    steps = done.stdout.strip().split("|")
    assert steps == STEPS[action]

    for stop in range(1, len(steps) + 1):
        done, project = crash_at(template, tmp_path, action, stop, n1)
        assert done.returncode == 9, (stop, done.stderr)
        folder = project / "artifacts/Letter"
        record = read_record(folder)
        assert sha((folder / "received.docx").read_bytes()) == record.sha256 == sha(LETTER)
        if action == "convert":
            if record.mode == "html":
                from html_mcp_web.native.session import convert, converted

                out = project / "again.docx"
                assert worker.run({"do": "export", "folder": str(folder), "content": str(folder / "content.html"),
                                   "out": str(out)})["result"]
                convert(project, "Letter", folder, record, out.read_bytes())
                converted(folder, record)
            revisions = Revisions(project, "Letter", "docx")
            assert [(revision.number, revision.by) for revision in revisions.list()] == [(1, "import")]
            assert revisions.bytes(1) == (folder / "document.docx").read_bytes()
            assert "Beta pending" in main_part(revisions.bytes(1)) and read_record(folder).mode == "native"
            continue
        revisions = Revisions(project, "Letter", "docx")
        current = revisions.current()
        assert current.number in ((last, last + 1) if action in ("save", "restore") else (last,)), stop
        kept = revisions.bytes(current.number)
        assert (folder / "document.docx").read_bytes() in (before.bytes(last), kept), stop
        if action == "conflict":
            copies = [path for path in (project / ".html-mcp-web/conflicts").glob("*.docx")]
            assert all(path.read_bytes() == n1.read_bytes() for path in copies), stop
        if action == "project":
            assert (folder / "content.html").read_bytes() in (
                content_before, (finished / "artifacts/Letter/content.html").read_bytes()), stop

        coordinator, events, _ = made(project)
        await coordinator.start()
        assert (folder / "document.docx").read_bytes() == kept and not any(
            event["type"] == "native-disk-refused" for event in events), stop
        assert not list(folder.glob("*.tmp")) and not list(revisions.folder.glob("*.tmp"))
        assert not list((project / ".html-mcp-web/conflicts").glob("*.tmp"))
        await coordinator.project_now()
        beta = "Beta before" if "Beta before" in main_part(kept) else "Beta two"
        assert f">{beta}<" in (folder / "content.html").read_text("utf-8"), stop
        n2 = edit(kept, "Gamma three", f"Gamma after {stop}")
        answer = await coordinator.save(n2, current.number, await coordinator.baseline(kept))
        assert answer["revision"] == current.number + 1
        assert f"Gamma after {stop}" in main_part((folder / "document.docx").read_bytes())
        coordinator.close()


def test_revisions_writes_pass_their_steps(tmp_path: Path, monkeypatch) -> None:
    """The steps the crash test stops at are the writer's own, in order."""
    seen: list[str] = []
    monkeypatch.setattr(revisions_module, "_step", seen.append)
    Revisions(tmp_path, "a", "docx").append(b"x", "import", None, [])
    assert seen == [*WRITE_STEPS, *LOG_STEPS]


async def test_what_onlyoffice_saves_is_put_on_the_file_as_it_was(tmp_path: Path) -> None:
    """Catches: ONLYOFFICE's package, all of it written anew, spliced as the owner's edit; a save after one
    onto an agent's batch that loses either; a paragraph deleted and back that is the editor's, not the file's."""
    from tests.office_writer import as_office, paragraph

    def words(old: str, new: str):
        def change(parts):
            next(paragraph(parts, old).iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")).text = new
        return change

    def gone(parts):
        words("Beta", "Beta 2")(parts)
        whole = paragraph(parts, "Gamma")
        whole.getparent().remove(whole)

    coordinator, _, _ = made(tmp_path)
    coordinator.host = StubHost()
    o = current_bytes(coordinator)
    baseline, missing = await coordinator.office_baseline(as_office(o), 1)
    assert missing == []
    answer = await coordinator.save(as_office(o, words("Beta", "Beta 2")), 1, baseline)
    assert main_part(current_bytes(coordinator)) == main_part(o).replace("Beta two", "Beta 2")
    answer = await coordinator.save(as_office(o, gone), 2, answer["baseline"])
    assert "Gamma" not in main_part(current_bytes(coordinator))
    answer = await coordinator.save(as_office(o, words("Beta", "Beta 2")), 3, answer["baseline"])
    assert main_part(current_bytes(coordinator)) == main_part(o).replace("Beta two", "Beta 2")

    await coordinator.agent_edit(4, [{"find": "Alpha one", "with": "Alpha 1", "block": "b0"}])

    def both(parts):
        words("Beta", "Beta 2")(parts)
        words("Gamma", "Gamma 3")(parts)

    answer = await coordinator.save(as_office(o, both), 4, answer["baseline"])
    assert answer["rebased"] and all(text in main_part(current_bytes(coordinator)) for text in ("Alpha 1", "Beta 2", "Gamma 3"))


async def test_what_onlyoffice_does_not_show_is_told_with_its_baseline(tmp_path: Path) -> None:
    from tests.office_writer import as_office, paragraph

    def poorer(parts):
        whole = paragraph(parts, "Gamma")
        whole.getparent().remove(whole)

    coordinator, _, _ = made(tmp_path)
    assert (await coordinator.office_baseline(as_office(current_bytes(coordinator), poorer), 1))[1] == ["“Gamma three”"]
