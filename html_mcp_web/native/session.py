"""The coordinator of one received file edited in place: every write to its working file, in order.

The owner's editor saves, the agent's batches, an undo of a batch, a restore of an old revision and a
file copied over document.<ext> on disk are each a new revision (revisions.py), made one at a time
under the artifact's lock. Each is spliced in the worker (received/worker.py), never in the server:

- An owner's save sends the editor's new output N1, the revision it was made on (its base) and the
  sha256 of the editor's previous output N0 (its baseline), which the coordinator keeps by that hash
  for the session in .html-mcp-web/native-cache/<alias>/ with the id maps the save that made it
  returned (save.py's known): the editor keeps its own ids between saves. A save on the current
  revision is spliced in editor mode onto it. A save on an older revision (a tab asleep during an
  agent batch) is spliced onto its base, then that result onto the current file in file mode, the
  two steps' maps composed; a place both changed keeps the editor's bytes as a conflict copy in
  .html-mcp-web/conflicts/ and writes nothing.
- An agent batch is fenced by the revision the agent read. The open editor is asked to flush and
  lock (at most FLUSH_SECONDS, without the lock, so its save goes first); the host edits that
  revision's bytes, so the agent's refs hold; the result is spliced in editor mode and, when the
  file moved meanwhile, onto the current file in file mode as a late save is. The editor is told
  to unlock whatever happens.
- An undo of a batch is the file-mode splice that takes the batch back; a restore writes an old
  revision's bytes as a new revision.
- A file copied over document.<ext> is taken as a revision by "disk" once it opens and passes the
  open checks against the received file; otherwise the page is told and the last revision is still
  served.

A write is committed as revisions.py says: the revision's bytes, then its log line, then the working
file, each atomically, so a crash leaves the received file, the last revision and either the old or
the new working file. The log line is the commit point: a working file that could not be written
after it (Windows refuses to replace a file another program holds open) is written at the next
write, and a working file that is a kept revision's bytes is brought to the current one when the
next coordinator starts, never taken as a file copied over it.

The projection (content.html, which the page builds from) is made PROJECT_SECONDS after the last
revision, a new revision restarting the wait, or at once when the page asks; never on the save path.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable

from html_mcp_web.config import alias_file_name
from html_mcp_web.native.revisions import Revision, Revisions, write_atomically
from html_mcp_web.received.package import ReceivedFileError

logger = logging.getLogger(__name__)

#: How long an agent batch waits for the open editor's flush, and how long after the last revision
#: the projection is made.
FLUSH_SECONDS = 3.0
PROJECT_SECONDS = 30.0
#: How many of an editor session's baselines are kept: one per open editor is used.
BASELINES = 8
_SHA = re.compile(r"[0-9a-f]{64}")
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
_SECTION = re.compile(r"Contents/section\d+\.xml")


class NeedBaseline(Exception):
    """The editor's previous output is not known: the editor sends it (POST native/baseline) and
    saves again."""


class Stale(Exception):
    """The agent's batch was made on a revision the file has moved on from."""

    def __init__(self, current: int):
        super().__init__(f"the file changed since that revision (now {current}); read it again")
        self.current = current


class Conflict(Exception):
    """A late save changed a place the file changed at since its base: its bytes are kept at *path*,
    and nothing was written."""

    def __init__(self, path: Path, message: str):
        super().__init__(message)
        self.path = path


class Failed(RuntimeError):
    """The worker or the host failed on its own; nothing was written."""


class _Conflicted(ReceivedFileError):
    """The worker's answer to a file-mode splice that met a place changed since."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _maps(value: Any) -> dict[str, dict[str, str]] | None:
    """*value* when it is id maps ({kind: {id: id}}, strings throughout), else None."""
    if not isinstance(value, dict):
        return None
    for kind, ids in value.items():
        if not isinstance(kind, str) or not isinstance(ids, dict) or any(
                not isinstance(key, str) or not isinstance(target, str) for key, target in ids.items()):
            return None
    return value


def compose(first: dict[str, dict[str, str]], then: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """The maps of two splices one after the other: the editor's ids to the base file's (*first*),
    then the base file's to the current file's (*then*). An id *first* does not name is the base
    file's own, and goes through *then* as it is."""
    out = {kind: dict(ids) for kind, ids in then.items()}
    for kind, ids in first.items():
        later = then.get(kind, {})
        out.setdefault(kind, {}).update({editor: later.get(base, base) for editor, base in ids.items()})
    return {kind: ids for kind, ids in out.items() if ids}


class Coordinator:
    """The writes to the working file document.<fmt> of the artifact *alias* in *folder*, one at a
    time. *host* edits for the agent (None without the editors or Node); *child* runs a worker job
    and gives its answer; *broadcast* tells the review pages. *editor_open* says whether an editor
    of this artifact is open on a page, which is asked to flush before an agent batch."""

    def __init__(self, alias: str, folder: Path, fmt: str, revisions: Revisions, host: Any,
                 child: Callable[[dict], Awaitable[dict]], broadcast: Callable[[dict], Awaitable[None]], *,
                 editor_open: Callable[[], bool] = lambda: False, project_seconds: float = PROJECT_SECONDS,
                 flush_seconds: float = FLUSH_SECONDS):
        from html_mcp_web.received.importer import file_stem, media_dir_for
        from html_mcp_web.received.record import read_record

        self.alias, self.folder, self.fmt = alias, Path(folder), fmt
        self.revisions, self.host, self.child, self.broadcast = revisions, host, child, broadcast
        self.editor_open = editor_open
        self.project_seconds, self.flush_seconds = project_seconds, flush_seconds
        self.lock = asyncio.Lock()
        self.project_dir = revisions.folder.parent.parent.parent
        state = self.project_dir / ".html-mcp-web"
        self.cache = state / "native-cache" / alias_file_name(alias)
        self.conflicts = state / "conflicts"
        self.document = self.folder / f"document.{fmt}"
        record = read_record(self.folder)
        self.received = self.folder / record.received
        self.received_sha = record.sha256
        self.title = file_stem(record.source_name)
        self.media_dir = media_dir_for(self.folder.resolve().relative_to(self.project_dir.resolve()).as_posix())
        # The message of a file copied over document.<ext> that was refused, until the next revision.
        self.disk_refused: str | None = None
        self._flushes: dict[str, asyncio.Event] = {}
        self._waiting: asyncio.Task | None = None
        self._projecting = asyncio.Lock()
        self._disk_pending = False
        # Whether document.<ext> is behind the current revision: its write failed after the log line.
        self._behind = False
        self._recover()

    # Start and stop

    def _recover(self) -> None:
        """Clear the session's baselines, and finish a write a crash cut short: a working file that
        is a kept revision's bytes (the crash came between the log line and the working file, or its
        write failed) or missing is written from the current revision; any other is a file copied
        over it, which start() judges."""
        import shutil

        shutil.rmtree(self.cache, ignore_errors=True)
        # The temporary files of writes a crash cut short.
        for left in [*self.folder.glob(f"{self.document.name}.*.tmp"), *self.revisions.folder.glob("*.tmp")]:
            left.unlink(missing_ok=True)
        if not self.revisions.list(limit=1):
            # A record with no revisions (removed by hand): the working file, or the received one, is
            # revision 1.
            source = self.document if self.document.is_file() else self.received
            self.revisions.append(source.read_bytes(), "import", None, [])
        current = self.revisions.current()
        try:
            data = self.document.read_bytes()
        except FileNotFoundError:
            data = None
        if data is not None and _sha(data) == current.sha256:
            return
        if data is None or self._kept(_sha(data)):
            write_atomically(self.document, self.revisions.bytes(current.number))
        else:
            self._disk_pending = True

    def _kept(self, sha: str) -> bool:
        """Whether *sha* is the bytes of a revision still kept."""
        return any(revision.sha256 == sha for revision in self.revisions.list(limit=10**9))

    async def start(self) -> None:
        """Judge a file copied over document.<ext> while the server was stopped, and make the
        projection when it is behind the current revision."""
        if self._disk_pending:
            self._disk_pending = False
            await self.disk_changed()
        if self._projected() != self.revisions.current().sha256:
            self.schedule_projection()

    def close(self) -> None:
        if self._waiting is not None:
            self._waiting.cancel()
            self._waiting = None

    # The editor's baselines

    def _baseline_paths(self, sha: str) -> tuple[Path, Path]:
        # 16 hex digits name the file, for Windows' path limit; the whole hash is checked on reading.
        return self.cache / f"{sha[:16]}.{self.fmt}", self.cache / f"{sha[:16]}.json"

    def _keep_baseline(self, data: bytes, maps: dict[str, dict[str, str]] | None) -> str:
        sha = _sha(data)
        self.cache.mkdir(parents=True, exist_ok=True)
        path, maps_path = self._baseline_paths(sha)
        write_atomically(path, data)
        if maps:
            write_atomically(maps_path, json.dumps(maps).encode("utf-8"))
        else:
            maps_path.unlink(missing_ok=True)
        kept = sorted(self.cache.glob(f"*.{self.fmt}"), key=lambda found: found.stat().st_mtime_ns)
        for old in kept[:-BASELINES]:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)
        return sha

    def _baseline(self, sha: str) -> tuple[bytes, dict[str, dict[str, str]] | None]:
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise NeedBaseline
        path, maps_path = self._baseline_paths(sha)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise NeedBaseline from None
        if _sha(data) != sha:
            raise NeedBaseline
        try:
            maps = _maps(json.loads(maps_path.read_text("utf-8")))
        except FileNotFoundError:
            maps = {}
        except ValueError:
            maps = None
        if maps is None:
            # Maps that are not maps are not the save's: the editor sends its output again.
            raise NeedBaseline
        return data, maps

    async def baseline(self, n0: bytes) -> str:
        """Keep *n0*, the editor's output right after it loaded the file, as a baseline with no
        maps (a reload starts the editor's ids afresh), and return its sha256."""
        return await asyncio.get_running_loop().run_in_executor(None, self._keep_baseline, n0, None)

    # The worker

    async def _splice(self, work: Path, step: str, o: bytes, n0: bytes, n1: bytes, mode: str, *,
                      known: dict | None = None, rewrites: list | None = None) -> tuple[bytes, dict]:
        """The worker's splice of *n0* to *n1* into *o*, and its result. A conflict raises
        _Conflicted, a refusal ReceivedFileError, any other failure Failed."""
        names = {}
        for name, data in (("o", o), ("n0", n0), ("n1", n1)):
            names[name] = work / f"{step}-{name}.{self.fmt}"
            names[name].write_bytes(data)
        job: dict[str, Any] = {"do": "splice", "mode": mode, "pristine": str(self.received),
                               "out": str(work / f"{step}-out.{self.fmt}"), "known": None, "rewrites": None,
                               **{name: str(path) for name, path in names.items()}}
        # By file: the job travels on the worker's command line.
        for key, value in (("known", known), ("rewrites", rewrites)):
            if value:
                (work / f"{step}-{key}.json").write_text(json.dumps(value), "utf-8")
                job[key] = str(work / f"{step}-{key}.json")
        answer = await self.child(job)
        if "conflict" in answer:
            raise _Conflicted(str(answer["conflict"]))
        if "refused" in answer:
            raise ReceivedFileError(str(answer["refused"]))
        if "result" not in answer:
            raise Failed(f"the splice failed: {answer.get('failed', 'no answer')}")
        return (work / f"{step}-out.{self.fmt}").read_bytes(), answer["result"]

    def _checked(self) -> None:
        """Refuse every write once the received file is not the one imported: it is the file the
        splice gives back received bytes from."""
        from html_mcp_web.received.record import check_received, read_record

        check_received(self.folder, read_record(self.folder))

    # Writing a revision

    def _commit(self, data: bytes, by: str, batch: str | None, blocks: list[str]) -> Revision:
        revision = self.revisions.append(data, by, batch, blocks)
        self._write_document(data)
        return revision

    def _write_document(self, data: bytes) -> None:
        """document.<ext> written as the current revision. The revision is made already: a write that
        fails leaves the working file behind, which the next write or start brings forward."""
        try:
            write_atomically(self.document, data)
        except OSError as error:
            self._behind = True
            logger.warning("%s could not be written (%s); it is written again at the next revision",
                           self.document, error)
        else:
            self._behind = False

    async def _written(self, data: bytes, by: str, batch: str | None, blocks: list[str]) -> Revision:
        revision = await asyncio.get_running_loop().run_in_executor(None, self._commit, data, by, batch, blocks)
        self.disk_refused = None
        self.schedule_projection()
        await self.broadcast({"type": "native-revision", "alias": self.alias, "revision": revision.number,
                              "by": by, "batch": batch, "blocks": blocks})
        return revision

    def _blocks(self, data: bytes, placed: list[dict]) -> list[str]:
        """The host's refs of the body blocks a splice wrote (Placed paths into *data*), in order."""
        from html_mcp_web.native.host import host_ref
        from html_mcp_web.received.package import Package

        package = Package.open(data)
        refs: list[str] = []
        roots: dict[str, Any] = {}
        for entry in placed:
            part, path = entry.get("part"), entry.get("path") or []
            if entry.get("kind") == "removed" or not (part == "word/document.xml" or _SECTION.fullmatch(part or "")):
                continue
            if part not in roots:
                roots[part] = package.xml(part)
            root = roots[part]
            if part == "word/document.xml":
                if len(path) < 2 or path[0] >= len(root) or root[path[0]].tag != f"{{{_W}}}body":
                    continue
                body, index = root[path[0]], path[1]
            else:
                if not path:
                    continue
                body, index = root, path[0]
            if index >= len(body):
                continue
            block = body[index]
            table = block.tag == f"{{{_W}}}tbl" or any(
                kid.tag == f"{{{_HP}}}tbl" for run in block if isinstance(run.tag, str) for kid in run)
            ref = host_ref(data, self.fmt, part, f"{'t' if table else 'b'}{index}")
            if ref is not None and ref not in refs:
                refs.append(ref)
        return refs

    # The owner's saves

    async def save(self, n1: bytes, base: int, baseline: str, token: str | None = None) -> dict:
        """Write the editor's save *n1*, made on revision *base* from its previous output *baseline*
        (a sha256), as the module says. *token* names the flush it answers, if any."""
        try:
            async with self.lock:
                return await self._save(n1, base, baseline)
        finally:
            if token is not None and token in self._flushes:
                self._flushes[token].set()

    async def _save(self, n1: bytes, base: int, baseline: str) -> dict:
        n0, known = self._baseline(baseline)
        current = self.revisions.current()
        if not isinstance(base, int) or not 1 <= base <= current.number:
            raise ReceivedFileError(f"there is no revision {base} of this file (now {current.number}); reload it")
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._checked)
        now = self.revisions.bytes(current.number)
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            work = Path(folder)
            if base == current.number:
                data, result = await self._splice(work, "save", now, n0, n1, "editor", known=known)
                maps = result.get("maps") or {}
            else:
                if self.revisions.find(base) is None or not self.revisions.path(base).is_file():
                    raise Conflict(self._keep_conflict(n1), f"revision {base}, which this save was made on, is "
                                                            "no longer kept, so the save cannot be placed; nothing "
                                                            "was saved")
                then = self.revisions.bytes(base)
                # The editor's known ids are its own, for the first step; the second is between html-mcp's files.
                step, first = await self._splice(work, "save", then, n0, n1, "editor", known=known)
                try:
                    data, result = await self._splice(work, "rebase", now, then, step, "file")
                except _Conflicted as conflict:
                    raise Conflict(self._keep_conflict(n1), str(conflict)) from None
                maps = compose(first.get("maps") or {}, result.get("maps") or {})
        if data == now:
            await loop.run_in_executor(None, self._keep_baseline, n1, maps)
            return {"revision": current.number, "blocks": [], "notes": result.get("notes", [])}
        blocks = await loop.run_in_executor(None, self._blocks, data, result.get("placed") or [])
        revision = await self._written(data, "owner", None, blocks)
        await loop.run_in_executor(None, self._keep_baseline, n1, maps)
        return {"revision": revision.number, "blocks": blocks, "notes": result.get("notes", [])}

    def _keep_conflict(self, data: bytes) -> Path:
        self.conflicts.mkdir(parents=True, exist_ok=True)
        stem = f"{alias_file_name(self.alias)}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        path, number = self.conflicts / f"{stem}.{self.fmt}", 1
        while path.exists():
            number += 1
            path = self.conflicts / f"{stem}-{number}.{self.fmt}"
        write_atomically(path, data)
        return path

    def conflict_file(self, name: str) -> Path | None:
        """The conflict copy *name* of this artifact, or None for any other name."""
        pattern = re.escape(alias_file_name(self.alias)) + r"-\d{8}-\d{6}(-\d+)?\." + re.escape(self.fmt)
        if not re.fullmatch(pattern, name):
            return None
        path = self.conflicts / name
        return path if path.is_file() else None

    # The agent

    async def agent_edit(self, revision: int, ops: list[dict]) -> dict:
        """Apply the agent's batch *ops*, made on *revision*, as the module says."""
        current = self.revisions.current().number
        if revision != current:
            raise Stale(current)
        if self.host is None:
            raise Failed("the editors are not installed here, so the agent cannot edit the file")
        token = uuid.uuid4().hex
        flushed = self._flushes[token] = asyncio.Event()
        await self.broadcast({"type": "native-flush", "alias": self.alias, "token": token})
        await self.broadcast({"type": "native-lock", "alias": self.alias})
        try:
            if self.editor_open():
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(flushed.wait(), self.flush_seconds)
            async with self.lock:
                return await self._agent_edit(revision, ops)
        finally:
            self._flushes.pop(token, None)
            await self.broadcast({"type": "native-unlock", "alias": self.alias})

    async def _agent_edit(self, revision: int, ops: list[dict]) -> dict:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._checked)
        then = self.revisions.bytes(revision)
        batch = uuid.uuid4().hex[:12]
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            work = Path(folder)
            file = work / f"file.{self.fmt}"
            file.write_bytes(then)
            answer = await self.host.edit(file, self.fmt, ops, work)
            n0, n1 = Path(answer["n0"]).read_bytes(), Path(answer["n1"]).read_bytes()
            data, result = await self._splice(work, "agent", then, n0, n1, "editor", rewrites=answer.get("rewrites"))
            current = self.revisions.current()
            now = then if current.number == revision else self.revisions.bytes(current.number)
            if current.number != revision:
                # The owner's flush or another save came first: the batch goes onto it as a late save does.
                try:
                    data, result = await self._splice(work, "rebase", now, then, data, "file")
                except _Conflicted as conflict:
                    raise ReceivedFileError(f"{conflict}; the agent's batch was not written") from None
        blocks = [str(block) for block in answer.get("blocks") or []]
        if data == now:
            return {"revision": current.number, "batch": None, "changed": [], "notes": result.get("notes", [])}
        written = await self._written(data, "agent", batch, blocks)
        return {"revision": written.number, "batch": batch, "changed": blocks, "notes": result.get("notes", [])}

    async def read(self, find: str | None, blocks: str | None) -> dict:
        """The current revision as the agent reads it: {"revision", "text"}."""
        if self.host is None:
            raise Failed("the editors are not installed here, so the file cannot be read as blocks")
        current = self.revisions.current()
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            file = Path(folder) / f"file.{self.fmt}"
            file.write_bytes(self.revisions.bytes(current.number))
            answer = await self.host.read(file, self.fmt, find, blocks)
        return {"revision": current.number, "text": answer["text"]}

    async def locate(self, quote: str, prefix: str, suffix: str) -> dict:
        """Where *quote* stands in the current revision: {"revision", "at"} (None when not found)."""
        if self.host is None:
            raise Failed("the editors are not installed here, so a quote cannot be located in the file")
        current = self.revisions.current()
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            file = Path(folder) / f"file.{self.fmt}"
            file.write_bytes(self.revisions.bytes(current.number))
            at = await self.host.locate(file, self.fmt, quote, prefix, suffix)
        return {"revision": current.number, "at": at}

    # Undo, restore, the file on disk

    async def undo(self, batch: str) -> dict:
        """Take the agent's batch *batch* back, by a file-mode splice; a place changed since refuses."""
        async with self.lock:
            history = self.revisions.list(limit=10**9)
            made = next((revision for revision in history if revision.by == "agent" and revision.batch == batch), None)
            if made is None:
                raise ReceivedFileError(f"no batch {str(batch)[:40]!r} of the agent's is kept; nothing was undone")
            if any(revision.by == "undo" and revision.batch == batch for revision in history):
                raise ReceivedFileError("that batch was undone already; nothing was undone")
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, self._checked)
            after = self.revisions.bytes(made.number)
            try:
                before = self.revisions.bytes(made.number - 1)
            except ReceivedFileError:
                raise ReceivedFileError("the file before that batch is no longer kept; nothing was undone") from None
            current = self.revisions.current()
            now = self.revisions.bytes(current.number)
            with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
                try:
                    data, result = await self._splice(Path(folder), "undo", now, after, before, "file")
                except _Conflicted as conflict:
                    raise ReceivedFileError(f"{conflict}; the batch was not undone") from None
            if data == now:
                return {"revision": current.number, "blocks": [], "notes": result.get("notes", [])}
            blocks = await loop.run_in_executor(None, self._blocks, data, result.get("placed") or [])
            revision = await self._written(data, "undo", batch, blocks)
            return {"revision": revision.number, "blocks": blocks, "notes": result.get("notes", [])}

    async def restore(self, number: int) -> dict:
        """Write revision *number*'s bytes as a new revision."""
        async with self.lock:
            data = self.revisions.bytes(number)
            current = self.revisions.current()
            if data == self.revisions.bytes(current.number):
                return {"revision": current.number}
            revision = await self._written(data, "restore", None, [])
            return {"revision": revision.number}

    async def disk_changed(self) -> None:
        """document.<ext> changed on disk: the coordinator's own write (its sha is the current
        revision's) is passed over; a file copied over it is taken as a revision by "disk" once it
        passes the checks, else the page is told and the last revision is still served."""
        async with self.lock:
            try:
                data = self.document.read_bytes()
            except FileNotFoundError:
                data = None
            current = self.revisions.current()
            if data is not None and _sha(data) == current.sha256:
                return
            if self._behind and data is not None and self._kept(_sha(data)):
                # Not a copy: the working file this coordinator could not bring forward.
                await asyncio.get_running_loop().run_in_executor(
                    None, self._write_document, self.revisions.bytes(current.number))
                return
            if data is None:
                message = f"{self.document.name} was removed; the last revision is still served"
            else:
                with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
                    file = Path(folder) / f"disk.{self.fmt}"
                    file.write_bytes(data)
                    try:
                        answer = await self.child({"do": "check", "file": str(file), "received": str(self.received),
                                                   "format": self.fmt})
                    except Exception as error:  # noqa: BLE001 - a check that did not finish takes nothing
                        answer = {"failed": str(error) or type(error).__name__}
                if "result" in answer:
                    revision = await asyncio.get_running_loop().run_in_executor(
                        None, self.revisions.append, data, "disk", None, [])
                    self.disk_refused = None
                    self.schedule_projection()
                    await self.broadcast({"type": "native-revision", "alias": self.alias,
                                          "revision": revision.number, "by": "disk", "batch": None, "blocks": []})
                    return
                why = answer.get("refused") or answer.get("failed") or "it could not be checked"
                message = (f"{self.document.name} was changed on disk and cannot be taken ({why}); the last revision "
                           "is still served")
            self.disk_refused = message
            await self.broadcast({"type": "native-disk-refused", "alias": self.alias, "message": message})

    # The projection

    def _projected(self) -> str | None:
        try:
            return (self.revisions.folder / "projected").read_text("utf-8").strip()
        except OSError:
            return None

    def schedule_projection(self) -> None:
        """Make the projection PROJECT_SECONDS from now, unless another revision comes first."""
        if self._waiting is not None:
            self._waiting.cancel()
        self._waiting = asyncio.ensure_future(self._project_later())

    async def _project_later(self) -> None:
        await asyncio.sleep(self.project_seconds)
        self._waiting = None
        try:
            await self.project_now()
        except Exception as error:  # noqa: BLE001 - the Read view stays a revision behind, and says nothing
            logger.warning("the projection of %s failed: %s", self.alias, error)

    async def project_now(self) -> None:
        """Write content.html from the current revision, unless it was made from it already."""
        async with self._projecting:
            current = self.revisions.current()
            if self._projected() == current.sha256:
                return
            with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
                file = Path(folder) / f"project.{self.fmt}"
                file.write_bytes(self.revisions.bytes(current.number))
                answer = await self.child({"do": "project", "folder": str(self.folder), "file": str(file),
                                           "title": self.title, "media_dir": self.media_dir})
            if "result" not in answer:
                raise Failed(f"the Read view could not be made: {answer.get('refused') or answer.get('failed')}")
            write_atomically(self.revisions.folder / "projected", current.sha256.encode("utf-8"))

    # The page

    def state(self) -> dict:
        return {"revision": self.revisions.current().number, "format": self.fmt, "disk": self.disk_refused}
