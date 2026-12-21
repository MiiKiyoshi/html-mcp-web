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
from html_mcp_web.native.revisions import LOG_STEPS, WRITE_STEPS, Revisions  # noqa: E402
from html_mcp_web.native.session import Conflict, Coordinator, NeedBaseline, Stale, compose  # noqa: E402
from html_mcp_web.received import worker  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.record import read_record  # noqa: E402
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


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class StubHost:
    """The agent's host as the Word engine answers: an export of the file before the batch (the
    file itself) and after it, each op {"find", "with", "block"} replacing text in the main part."""

    def __init__(self):
        self.refuse: str | None = None
        self.edited: list[bytes] = []

    async def edit(self, path: Path, fmt: str, ops: list[dict], workdir: Path) -> dict:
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
    editor reloads (a fresh load starts the editor's ids afresh), or composed the wrong way."""
    coordinator, _, _ = made(tmp_path)
    maps = {"rId": {"rId11": "rId12"}}
    o = current_bytes(coordinator)
    coordinator._keep_baseline(o, maps)
    assert coordinator._baseline(sha(o)) == (o, maps)
    await coordinator.baseline(o)
    assert coordinator._baseline(sha(o)) == (o, {})
    assert compose({"rId": {"rId11": "rId12"}, "charPr": {"7": "3"}}, {"rId": {"rId12": "rId14", "rId5": "rId6"}}) == {
        "rId": {"rId11": "rId14", "rId12": "rId14", "rId5": "rId6"}, "charPr": {"7": "3"}}


async def test_a_late_save_is_rebased_or_kept_as_a_conflict(tmp_path: Path) -> None:
    """Review Focus. Catches: a save on an older revision written over the agent's batch (its
    change lost), or refused although it touches another paragraph; a clash written at all, or
    lost (no conflict copy)."""
    coordinator, _, _ = made(tmp_path)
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
    # A second clash the same second is kept beside the first.
    with pytest.raises(Conflict) as again:
        await coordinator.save(clash, 1, baseline)
    assert again.value.path != kept.value.path and again.value.path.read_bytes() == clash
    assert coordinator.conflict_file("../Letter-20260101-000000.docx") is None
    assert coordinator.conflict_file("Other-20260101-000000.docx") is None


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
    assert answer["revision"] == 4 and refused and events[-1]["revision"] == 4
    assert "Gamma saved" not in main_part(again.document.read_bytes())
    # The watcher's word, or a later look, finds the file behind: it is brought forward, not taken.
    await again.disk_changed()
    assert again.revisions.current().number == 4 and "check" not in jobs
    assert again.document.read_bytes() == current_bytes(again)


CRASHING = """
import asyncio, os, sys
from pathlib import Path
from html_mcp_web.native import revisions
from html_mcp_web.native.revisions import Revisions
from html_mcp_web.native.session import Coordinator
from html_mcp_web.received import worker

project, action, stop, n1 = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), Path(sys.argv[4])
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
    coordinator = Coordinator("Letter", project / "artifacts" / "Letter", "docx", Revisions(project, "Letter", "docx"),
                              None, child, broadcast)
    if action == "save":
        o = coordinator.revisions.bytes(coordinator.revisions.current().number)
        await coordinator.save(n1.read_bytes(), coordinator.revisions.current().number, await coordinator.baseline(o))
    else:
        await coordinator.restore(1)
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


@pytest.mark.timeout(600)
@pytest.mark.parametrize("action", ["save", "restore"])
async def test_a_process_killed_at_any_step_of_a_write_keeps_the_received_file_and_the_last_revision(
        tmp_path: Path, action: str) -> None:
    """Catches: a write whose crash leaves a damaged revision, a log naming bytes that are not
    there, a received file touched, or a working file that is neither revision; and a start that
    does not bring the working file back to the last revision, or cannot write the next."""
    template = tmp_path / "template"
    template.mkdir()
    imported(template)
    if action == "restore":
        coordinator, _, _ = made(template)
        o = current_bytes(coordinator)
        await coordinator.save(edit(o, "Beta two", "Beta before"), 1, await coordinator.baseline(o))
        coordinator.close()
    shutil.rmtree(template / ".html-mcp-web" / "native-cache", ignore_errors=True)
    before = Revisions(template, "Letter", "docx")
    last = before.current().number
    n1 = tmp_path / "n1.docx"
    n1.write_bytes(edit(before.bytes(last), "Alpha one", "Alpha written"))

    done, _ = crash_at(template, tmp_path, action, 0, n1)
    assert done.returncode == 0, done.stderr
    steps = done.stdout.strip().split("|")
    commit = [*WRITE_STEPS, *LOG_STEPS, *WRITE_STEPS]
    if action == "save":
        # The baseline kept, the revision committed, the save's output kept as the next baseline.
        assert steps == [*WRITE_STEPS, *commit, *WRITE_STEPS]
    else:
        assert steps == commit

    for stop in range(1, len(steps) + 1):
        done, project = crash_at(template, tmp_path, action, stop, n1)
        assert done.returncode == 9, (stop, done.stderr)
        folder = project / "artifacts/Letter"
        record = read_record(folder)
        assert sha((folder / "received.docx").read_bytes()) == record.sha256 == sha(LETTER)
        revisions = Revisions(project, "Letter", "docx")
        current = revisions.current()
        assert current.number in (last, last + 1), stop
        kept = revisions.bytes(current.number)
        assert (folder / "document.docx").read_bytes() in (before.bytes(last), kept), stop

        coordinator, events, _ = made(project)
        await coordinator.start()
        assert (folder / "document.docx").read_bytes() == kept and not any(
            event["type"] == "native-disk-refused" for event in events), stop
        assert not list(folder.glob("*.tmp")) and not list(revisions.folder.glob("*.tmp"))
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
