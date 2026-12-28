"""The coordinator of one received file edited in place: every write to its working file, in order.

The owner's editor saves, the agent's batches, an undo of a batch, a restore of an old revision and a
file copied over document.<ext> on disk are each a new revision (revisions.py), made one at a time
under the artifact's lock. Each is spliced in the worker (received/worker.py), never in the server:

- An owner's save sends the editor's new output N1, the revision it was made on (its base) and the
  sha256 of the editor's previous output N0 (its baseline), which the coordinator keeps by that hash
  in .html-mcp-web/native-cache/<alias folder>/, over a restart too, with the id maps the save that made
  it returned (save.py's known): the editor keeps its own ids between saves. A save on the current
  revision is spliced in editor mode onto it. A save on an older revision (a tab asleep during an
  agent batch) is spliced onto its base, then that result onto the current file in file mode; a
  place both changed keeps the editor's bytes as a conflict copy in .html-mcp-web/conflicts/ and
  writes nothing. The editor still lacks what the file changed at, so the file its output stands
  for (the first splice's result) is kept with that baseline: its next save, should it come before
  the page has reloaded it, is spliced onto that file and rebased again. The answer says it
  ("rebased"). Each save has an id the page made, which its revision keeps as its batch: a save sent
  again, its answer lost on the way, is known by that id alone, and is answered as it was.
- An agent batch is fenced by the revision the agent read. The open editor is asked to flush and
  lock (at most FLUSH_SECONDS, without the lock, so its save goes first); the host edits that
  revision's bytes, so the agent's refs hold; the result is spliced in editor mode and, when the
  file moved meanwhile, onto the current file in file mode as a late save is. The editor is told
  to unlock whatever happens. A batch with something to draw (own.py) is made of that revision
  before the editor is asked anything, since the browser may be busy with an export.
- The owner's decisions on tracked changes and comments in the file (review.py) go the way an agent
  batch does, as revisions by the owner whose batch starts with "review-".
- An undo of a batch is the file-mode splice that takes the batch back; a restore writes an old
  revision's bytes as a new revision.
- A file copied over document.<ext> is taken as a revision by "disk" once it opens and passes the
  open checks against the received file; otherwise the page is told and the last revision is still
  served.

A write is committed as revisions.py says: the revision's bytes, then its log line, then the working
file, each atomically, so a crash leaves the received file, the last revision and either the old or
the new working file. The log line is the commit point. The sha256 last written to or taken from
document.<ext> is kept beside the revisions ("written"); the working file is never replaced without
looking at it first:

- Every write, under the lock, first takes a working file that is neither the current revision nor
  that sha (the owner saved it in Word, or copied a file over it, before the watcher said so) as a
  revision by "disk", onto which the write is then rebased, or, when the checks refuse it, keeps
  it in .html-mcp-web/conflicts/ and tells the page.
- Right before the working file is replaced it is read again: a file that changed while the splice
  ran is kept in conflicts/ too, and the page is told.
- A working file equal to that sha while the log has moved on was left behind by a crash or a
  failed write (Windows refuses to replace a file another program holds open), and is brought
  forward to the current revision. A failed write is told on the page until the file holds the
  revision ("behind"), and tried again after AGAIN_SECONDS, each pause twice the last, by the same
  steps, so a file somebody else saved meanwhile is taken and not written over.

A revision's number alone does not say which file it is of: another file imported under the name
starts again at 1. The page and the agent's tools therefore send the sha256 of the revision a save,
an edit or a restore is made on; a save made on another file is kept in conflicts/, an edit or a
restore is refused. And a write is made only while the current revision is the one it was spliced
onto. A Word file is given to its editor with a mark (mark.py), by which a save of another document
opened in the editor is refused.

A copy in conflicts/ may be the only place of someone's words: the page is told of each and lists
them all, none is removed but by the owner, and the same bytes are kept once. A save that was
refused is in the editor alone, which a tablet drops with its tab, so its bytes are kept there too,
one copy for each time a page opened the file (the save's *session*, which the copy's name holds):
the next refusal takes its place, and the session's next save that is written, or kept as a clash,
holds its words and takes it away.

The projection (content.html, which the page builds from) is made PROJECT_SECONDS after the last
revision, a new revision restarting the wait, or at once when the page asks; never on the save path.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, NamedTuple

from html_mcp_web.native import office, own, thin
from html_mcp_web.native.mark import stamped, unstamped
from html_mcp_web.native.projection import is_current, marker
from html_mcp_web.native.revisions import Revision, Revisions, alias_folder, set_aside, write_atomically
from html_mcp_web.received.package import HWPX_MIMETYPE, ReceivedFileError

logger = logging.getLogger(__name__)

#: How long an agent batch waits for the open editor's flush, and how long after the last revision
#: the projection is made.
FLUSH_SECONDS = 3.0
PROJECT_SECONDS = 30.0
#: How long until a working file that could not be written is written again, and the longest wait.
AGAIN_SECONDS = 2.0
AGAIN_MOST_SECONDS = 60.0
#: How many of the editors' baselines are kept: one per open editor is used.
BASELINES = 8
_SHA = re.compile(r"[0-9a-f]{64}")
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
_SECTION = re.compile(r"Contents/section\d+\.xml")


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _kept_at(path: Path) -> str:
    """When the conflict copy *path* was last kept."""
    return _utc(path.stat().st_mtime)


class NeedWhole(Exception):
    """What the page left out of a file is not held here: it sends the file again, whole."""


class NeedBaseline(Exception):
    """The editor's previous output is not known: the editor sends it (POST native/baseline) and
    saves again."""


class Stale(Exception):
    """The agent's batch was made on a revision the file has moved on from."""

    def __init__(self, current: int, asked: int | None = None):
        since = f"revision {asked}" if asked is not None else "that revision"
        super().__init__(f"the file changed since {since} (now {current}); read it again")
        self.current = current


class Conflict(Exception):
    """A late save changed a place the file changed at since its base, or, *replaced*, was made on
    another file that had the name: its bytes are kept at *path*, and nothing was written."""

    def __init__(self, path: Path, message: str, replaced: bool = False):
        super().__init__(message)
        self.path = path
        self.at = _kept_at(path)
        self.replaced = replaced


class Replaced(ReceivedFileError):
    """Another file was imported under the artifact's name; nothing was written."""

    def __init__(self):
        super().__init__("another file was put in the place of this one meanwhile; nothing was written")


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


def _notes(first: list[str], then: list[str]) -> list[str]:
    """The notes of a splice onto an older revision and of the one that brought it onto the current
    file, each once; without the first's summary, which counts the parts of that older file."""
    return list(dict.fromkeys([*first[1:], *then]))


def convert(project_dir: Path, alias: str, folder: Path, record: Any, data: bytes) -> None:
    """Make the PR 3 artifact *alias* in *folder* a received file edited in place, its working file
    *data* (PR 3's export of its content): revision 1 by "import", the working file and the sha last
    written. converted() then has the record say native, last, so a convert cut short is made again
    whole."""
    revisions, document = Revisions(project_dir, alias, record.format), Path(folder) / f"document.{record.format}"
    if document.exists() and _bytes(revisions.path(1)) != document.read_bytes():
        set_aside(document)
    revisions.clear()
    revisions.append(data, "import", None, [])
    write_atomically(document, data)
    write_atomically(revisions.folder / "written", _sha(data).encode("utf-8"))


def converted(folder: Path, record: Any) -> None:
    from html_mcp_web.received.record import write_record

    record.mode = "native"
    write_record(Path(folder), record, write=write_atomically)


def _bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


class Kept(NamedTuple):
    """What is in the folder of a file made from an artifact's page: "none"; "first", what the first
    Edit alone wrote, cut short or with its record lost; "whole", a file that can be opened; or "lost",
    one that cannot, and may hold what somebody wrote. *record* is None where it has to be written
    again, and *received* the bytes of received.<fmt>, from its revision where the file is damaged."""
    state: Literal["none", "first", "whole", "lost"]
    record: Any = None
    received: bytes | None = None


def kept(project_dir: Path, alias: str, folder: Path, fmt: str) -> Kept:
    """The file of format *fmt* made before in *folder*, as Kept says; nothing is written."""
    from html_mcp_web.received.record import read_record

    revisions = Revisions(project_dir, alias, fmt, made=True)
    record = None
    with contextlib.suppress(ReceivedFileError):
        record = read_record(folder)
        if (record.mode, record.format) != ("native", fmt):
            record = None
    try:
        received, working = _bytes(folder / f"received.{fmt}"), _bytes(folder / f"document.{fmt}")
        files, line, last = revisions.files(), revisions.find(1), revisions.last()
        first = _bytes(files[1]) if 1 in files else None
        only_first = revisions.first_only()
        # The working file is written again from the newest version.
        newest = max(files, default=0)
        if working is None and files:
            if last is not None and newest <= last.number:
                revisions.bytes(last.number)
            elif not zipfile.is_zipfile(files[newest]):
                return Kept("lost")
    except (OSError, ReceivedFileError):
        return Kept("lost")
    if received is None and working is None and not files and line is None:
        return Kept("none")
    sha = record.sha256 if record is not None else line.sha256 if line is not None else None
    if sha is None and None not in (received, first) and received != first:
        return Kept("lost")
    good = next((data for data in (received, first) if data is not None and sha in (None, _sha(data))), None)
    if good is None and (record is None or not files):
        return Kept("lost")
    if record is None and only_first and working in (None, good):
        return Kept("first", received=good)
    return Kept("whole", record, good)


def mend(project_dir: Path, alias: str, folder: Path, fmt: str) -> bool:
    """Write again what the folder of a file made before lacks, from what its revisions and its other
    files hold (its working file and its log are the coordinator's, _recover); False when that cannot
    be done for certain, and nothing is written."""
    before = kept(project_dir, alias, folder, fmt)
    if before.state not in ("first", "whole"):
        return False
    folder.mkdir(exist_ok=True)
    if before.received is not None:
        _write_received(folder / f"received.{fmt}", before.received)
    if before.record is None:
        # One closed to this server would leave its mode to the new one.
        (folder / "received.json").unlink(missing_ok=True)
        _made_record(folder, alias, fmt, before.received, Revisions(project_dir, alias, fmt, made=True).find(1))
    return True


def _write_received(path: Path, data: bytes) -> None:
    """received.<fmt> holding *data*; another file there, which somebody may have saved over it, is set aside."""
    there = _bytes(path)
    if there == data:
        return
    if there is not None:
        set_aside(path)
    write_atomically(path, data)


def _made_record(folder: Path, alias: str, fmt: str, data: bytes, first: Revision | None) -> None:
    """The record of a file made from a page, as an import writes one, last: without it the first Edit
    was cut short, and is made again whole."""
    from html_mcp_web.received.record import ImportRecord, write_record

    at = first.at if first is not None else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    write_record(folder, ImportRecord(
        format=fmt, received=f"received.{fmt}", source_name=f"{alias}.{fmt}", sha256=_sha(data),
        converted_from_hwp=False, conversion_report=None, imported_at=at, content="", mode="native"),
        write=write_atomically)


def make(project_dir: Path, alias: str, folder: Path, fmt: str, data: bytes) -> list[Path]:
    """Write in *folder* what an artifact of the pages is edited in from now on, the file *data* exported
    from its page: kept as received.<fmt>, revision 1, and the working file, with a record as an import
    writes one. Nothing follows them until the config names the file (server.follow). What is there of a
    file of before is set aside, and its new folders given, unless it is a first Edit's alone."""
    from html_mcp_web.received.record import RECORD

    folder, revisions = Path(folder), Revisions(project_dir, alias, fmt, made=True)
    aside, before = [], kept(project_dir, alias, folder, fmt)
    if before.state in ("whole", "lost"):
        aside = [set_aside(path) for path in (folder, revisions.folder) if path.exists()]
    elif before.state == "first":
        _write_received(folder / f"received.{fmt}", before.received)
    folder.mkdir(exist_ok=True)
    (folder / RECORD).unlink(missing_ok=True)
    revisions.clear()
    write_atomically(folder / f"received.{fmt}", data)
    write_atomically(folder / f"document.{fmt}", data)
    first = revisions.append(data, "import", None, [])
    write_atomically(revisions.folder / "written", first.sha256.encode("utf-8"))
    _made_record(folder, alias, fmt, data, first)
    return aside


class Coordinator:
    """The writes to the working file document.<fmt> of the artifact *alias* in *folder*, one at a
    time. *host* edits for the agent (None without the editors or Node); *child* runs a worker job
    and gives its answer; *broadcast* tells the review pages. *editor_open* says whether an editor
    of this artifact is open on a page, which is asked to flush before an agent batch. *kit* makes the
    file's slides or blocks from html, and its pictures (slides.Kit, blocks.Kit)."""

    def __init__(self, alias: str, folder: Path, fmt: str, revisions: Revisions, host: Any,
                 child: Callable[[dict], Awaitable[dict]], broadcast: Callable[[dict], Awaitable[None]], *,
                 editor_open: Callable[[], bool] = lambda: False, project_seconds: float = PROJECT_SECONDS,
                 flush_seconds: float = FLUSH_SECONDS, kit: Any = None, lang: str | None = None):
        from html_mcp_web.received.importer import file_stem, media_dir_for
        from html_mcp_web.received.record import read_record

        self.alias, self.folder, self.fmt = alias, Path(folder), fmt
        self.revisions, self.child, self.broadcast = revisions, child, broadcast
        self._resolve_host: Callable[[], Any] | None = host if callable(host) else None
        self._host: Any = None if self._resolve_host is not None else host
        self.editor_open, self.kit = editor_open, kit
        self.project_seconds, self.flush_seconds = project_seconds, flush_seconds
        self.lock = asyncio.Lock()
        self.project_dir = revisions.folder.parent.parent.parent
        state = self.project_dir / ".html-mcp-web"
        self.cache = state / "native-cache" / alias_folder(alias)
        self.conflicts = state / "conflicts"
        self.document = self.folder / f"document.{fmt}"
        record = read_record(self.folder)
        self.received = self.folder / record.received
        self.imported = (record.sha256, record.imported_at)
        self.title = file_stem(record.source_name)
        # The language of the page a made file came from; None for a received one.
        self.lang = lang
        self.media_dir = media_dir_for(self.folder.resolve().relative_to(self.project_dir.resolve()).as_posix())
        # The message of a file copied over document.<ext> that was refused, until the next revision.
        self.disk_refused: str | None = None
        # Why document.<ext> lacks the current revision, until it holds it.
        self.behind: str | None = None
        self._forward_task: asyncio.Task | None = None
        self._flushes: dict[str, asyncio.Event] = {}
        self._waiting: asyncio.Task | None = None
        self._projecting = asyncio.Lock()
        self._disk_pending = False
        # The sha256 of a file over document.<ext> that the checks refused and that is kept already.
        self._refused: str | None = None
        self._disk_task: asyncio.Task | None = None
        self._disk_wanted = False
        # The revision listed last, and where in it each part named by a hash stands (thin.py).
        self._parts: tuple[int, dict[str, tuple[int, int]]] = (0, {})
        # The sha256 of a revision that ONLYOFFICE opened with something missing, and what.
        self._lost: tuple[str, list[str]] = ("", [])
        # How many agent batches hold the editor locked.
        self._locks = 0
        #: Whether the artifact is edited in this file: not after its owner went back to the page (server.follow),
        #: when only what a tab still held is saved here, nor once it is closed.
        self.followed = True
        self._recover()

    @property
    def host(self) -> Any:
        if self._host is None and self._resolve_host is not None:
            self._host = self._resolve_host()
        return self._host

    @host.setter
    def host(self, value: Any) -> None:
        self._host = value
        self._resolve_host = None

    # Start and stop

    def _recover(self) -> None:
        """Finish a write a crash cut short: a working file that is missing, or is the sha last written while the log has moved on, is written from the
        current revision; any other is a file put there while the server was stopped, which start()
        takes as it takes one while it runs. A project from before the "written" sha takes the
        revision just before the current one for a crash's leftover."""
        from html_mcp_web.received.record import check_received, read_record

        # The temporary files of writes a crash cut short.
        for left in [*self.folder.glob(f"{self.document.name}.*.tmp"), *self.folder.glob("content.html.*.tmp"),
                     *(self.folder / "media").glob("*.tmp"), *self.revisions.folder.glob("*.tmp"),
                     *self.conflicts.glob("*.tmp"), *self.cache.glob("*.tmp")]:
            left.unlink(missing_ok=True)
        data = _bytes(self.document)
        sha = None if data is None else _sha(data)
        self.revisions.mend(sha)
        last = self.revisions.last()
        if last is not None and sha == last.sha256:
            # The newest version's file, lost or damaged, is the working file still.
            if _bytes(path := self.revisions.path(last.number)) != data:
                write_atomically(path, data)
        elif not self.revisions.list(limit=1):
            # A record with no revisions (removed by hand): the received file, as checked at import, is
            # the first there is, and a working file that differs is somebody's, not one left behind.
            self.revisions.append(check_received(self.folder, read_record(self.folder)), "import", None, [])
            (self.revisions.folder / "written").unlink(missing_ok=True)
            if data is not None and sha != self.revisions.current().sha256:
                self._disk_pending = True
                return
        current = self.revisions.current()
        written = self._written_sha()
        if data is not None and sha == current.sha256:
            if written != current.sha256:
                self._set_written(current.sha256)
            return
        if written is not None:
            behind = data is None or self._left_behind(sha)
        else:
            previous = self.revisions.find(current.number - 1)
            behind = data is None or (previous is not None and sha == previous.sha256)
        if behind:
            if data is not None and written is None:
                self._set_written(sha)
            self._write_document(self.revisions.bytes(current.number))
        else:
            self._disk_pending = True

    def _left_behind(self, sha: str) -> bool:
        """Whether a working file with *sha*, not the current revision's, is an older one a failed write
        left there: a version the log does not name, or one whose successor's file is gone, is kept."""
        current = self.revisions.current()
        return (sha == self._written_sha() and self.revisions.path(current.number).is_file()
                and self.revisions.names(sha))

    def _written_sha(self) -> str | None:
        """The sha256 last written to, or taken from, document.<ext>."""
        try:
            return (self.revisions.folder / "written").read_text("utf-8").strip() or None
        except OSError:
            return None

    def _set_written(self, sha: str) -> None:
        write_atomically(self.revisions.folder / "written", sha.encode("utf-8"))

    async def start(self) -> None:
        """Judge a file copied over document.<ext> while the server was stopped, write one that could
        not be written then, and make the projection when it is behind the current revision."""
        await self._tell_behind(None)
        if self._disk_pending:
            self._disk_pending = False
            await self.disk_changed()
        if not is_current(self._projected(), self.revisions.current().sha256, self.fmt):
            self.schedule_projection()

    def close(self) -> None:
        self.followed = False
        if self._waiting is not None:
            self._waiting.cancel()
            self._waiting = None
        for task in (self._disk_task, self._forward_task):
            if task is not None:
                task.cancel()

    # What the editor is given, and its baselines

    def for_editor(self) -> tuple[Revision, bytes]:
        """The current revision and its bytes as the editor opens them."""
        current = self.revisions.current()
        data = self.revisions.bytes(current.number)
        return current, stamped(data) if self.fmt == "docx" else data

    def listed(self, data: bytes, number: int) -> bytes:
        """*data*, revision *number* as the editor is given it, by its parts, the large ones named (thin.py)."""
        listing, parts = thin.listing(data, self.revisions.bytes(number))
        self._parts = (number, parts)
        return listing

    def part(self, sha: str) -> bytes | None:
        """The packed bytes of a part the last file listed names, or None when they are not there."""
        number, parts = self._parts
        try:
            start, end = parts[sha]
            with self.revisions.path(number).open("rb") as file:
                file.seek(start)
                data = file.read(end - start)
        except (KeyError, FileNotFoundError):
            return None
        return data if _sha(data) == sha else None

    def whole_output(self, body: bytes, number: int, sha256: str | None) -> bytes:
        """The editor's output right after it loaded revision *number*, of the sha256 given, from what
        the page sent of it (thin.py)."""
        try:
            self._same_file(number, sha256)
            held = self.revisions.bytes(number)
        except (Replaced, ReceivedFileError):
            held = b""  # enough for a body that leaves nothing out
        try:
            return thin.whole(body, held)
        except thin.Unlike as error:
            raise NeedWhole from error

    def whole_save(self, body: bytes, baseline: str) -> bytes:
        """The editor's save from what the page sent of it, the rest as in its *baseline*."""
        try:
            return thin.whole(body, self._baseline(baseline)[0])
        except thin.Unlike as error:
            raise NeedWhole from error

    def _unmarked(self, n0: bytes, n1: bytes) -> tuple[bytes, bytes]:
        """The editor's output before a save and the save, without the mark they share; a save that
        lacks it is of another document."""
        if self.fmt != "docx":
            return n0, n1
        (n0, mark), (n1, now) = unstamped(n0), unstamped(n1)
        if mark is not None and now != mark:
            raise ReceivedFileError("another document was opened in the editor in the place of this file; nothing was "
                                    "written, and Reload file opens this file again")
        return n0, n1

    def _baseline_paths(self, sha: str) -> tuple[Path, Path]:
        # 16 hex digits name the file, for Windows' path limit; the whole hash is checked on reading.
        return self.cache / f"{sha[:16]}.{self.fmt}", self.cache / f"{sha[:16]}.json"

    def _keep_baseline(self, data: bytes, maps: dict[str, dict[str, str]] | None, onto: bytes = b"",
                       first: int = 0) -> str:
        """Keep the editor's output *data* with its *maps* and, after a rebased save, *onto*, the
        file that output stands for, which no revision holds, and *first*, the revision the first of
        such saves in a row was made on. The key is the sha256 of the output and that file."""
        sha = _sha(onto + data)
        self.cache.mkdir(parents=True, exist_ok=True)
        path, maps_path = self._baseline_paths(sha)
        # The output last: a baseline a crash cut short is not there, rather than without its maps.
        if onto:
            write_atomically(path.with_suffix(".onto"), onto)
            write_atomically(path.with_suffix(".first"), str(first).encode("ascii"))
        if maps:
            write_atomically(maps_path, json.dumps(maps).encode("utf-8"))
        else:
            maps_path.unlink(missing_ok=True)
        write_atomically(path, data)
        kept = sorted(self.cache.glob(f"*.{self.fmt}"), key=lambda found: found.stat().st_mtime_ns)
        for old in kept[:-BASELINES]:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)
            old.with_suffix(".onto").unlink(missing_ok=True)
            old.with_suffix(".first").unlink(missing_ok=True)
        return sha

    def _onto(self, sha: str) -> bytes:
        """The file kept with the baseline *sha*, or nothing for one that stands for a revision."""
        try:
            return self._baseline_paths(sha)[0].with_suffix(".onto").read_bytes()
        except FileNotFoundError:
            return b""

    def _first(self, sha: str) -> int:
        """The revision kept with the file of the baseline *sha*, or 0 for one that stands for a revision."""
        try:
            return int(self._baseline_paths(sha)[0].with_suffix(".first").read_text("ascii"))
        except FileNotFoundError:
            return 0

    def _baseline(self, sha: str) -> tuple[bytes, dict[str, dict[str, str]] | None]:
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise NeedBaseline
        path, maps_path = self._baseline_paths(sha)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise NeedBaseline from None
        if _sha(self._onto(sha) + data) != sha:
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

    async def office_baseline(self, n0: bytes, revision: int) -> tuple[str, list[str]]:
        """baseline() for ONLYOFFICE, which loaded *revision*: the maps name what it opened, for
        each save after it (received/office.py). And what the file shows and the editor does not."""
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            output = Path(folder) / f"n0.{self.fmt}"
            output.write_bytes(n0)
            answer = await self.child({"do": "missing", "o": str(self.revisions.path(revision)), "n0": str(output)})
        if "refused" in answer:
            raise ReceivedFileError(str(answer["refused"]))
        if "result" not in answer:
            raise Failed(f"the editor's output could not be read: {answer.get('failed', 'no answer')}")
        if answer["result"]:
            self._lost = (self.revisions.find(revision).sha256, answer["result"])
        maps = {"office": {"first": _sha(n0), "revision": str(revision)}}
        return await asyncio.get_running_loop().run_in_executor(None, self._keep_baseline, n0, maps), answer["result"]

    def _opened(self, known: dict | None) -> list[str] | None:
        """The file and the output ONLYOFFICE began with, for a baseline of its own; None for another editor's."""
        if not known or "office" not in known:
            return None
        first = self._baseline_paths(known["office"]["first"])[0]
        try:
            os.utime(first)  # it is needed for as long as the editor has the file open
            revision = self.revisions.path(int(known["office"]["revision"]))
        except (FileNotFoundError, ReceivedFileError):
            return []
        return [str(revision), str(first)] if revision.is_file() else []

    # The worker

    async def _splice(self, work: Path, step: str, o: bytes, n0: bytes, n1: bytes, mode: str, number: int, *,
                      known: dict | None = None, rewrites: list | None = None) -> tuple[bytes, dict]:
        """The worker's splice of *n0* to *n1* into *o*, and its result; *number* is the revision o
        is, in file mode the one n0 is. A conflict raises _Conflicted, a refusal ReceivedFileError,
        any other failure Failed."""
        names = {}
        for name, data in (("o", o), ("n0", n0), ("n1", n1)):
            names[name] = work / f"{step}-{name}.{self.fmt}"
            names[name].write_bytes(data)
        job: dict[str, Any] = {"do": "splice", "mode": mode, "pristine": str(self.received),
                               "out": str(work / f"{step}-out.{self.fmt}"), "known": None, "rewrites": None,
                               **{name: str(path) for name, path in names.items()}}
        opened = self._opened(known)
        if opened is not None:
            job["office"], known = opened, None
        # By file: the job travels on the worker's command line.
        for key, value in {"known": known, "rewrites": rewrites, **self._history(mode, number)}.items():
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

    def _history(self, mode: str, number: int) -> dict[str, list]:
        """For a splice of a PowerPoint file, whose slides and shapes are given names and numbers
        again (received/pptx_history.py): the revisions before *number*, which o is, newest first,
        as "earlier", or in file mode those made after *number*, which n0 is, as "since"."""
        if self.fmt != "pptx":
            return {}
        kept = {revision.number: revision.by for revision in self.revisions.list(limit=10**9)}
        if mode != "file":
            return {"earlier": [str(self.revisions.path(made)) for made in kept if made < number]}
        since = range(number + 1, self.revisions.current().number + 1)
        lost = next((made for made in since if made not in kept), None)
        if lost is not None:
            raise _Conflicted(f"revision {lost}, made since, is no longer kept, so it is not certain that the slides "
                              "and shapes are the same ones")
        return {"since": [(kept[made], str(self.revisions.path(made))) for made in since]}

    def _checked(self) -> None:
        """Refuse every write once the received file is not the one imported: it is the file the
        splice gives back received bytes from."""
        from html_mcp_web.received.record import check_received, read_record

        check_received(self.folder, read_record(self.folder))

    # Writing a revision

    def _commit(self, data: bytes, by: str, batch: str | None, blocks: list[str],
                after: Revision) -> tuple[Revision, Path | None]:
        if self.revisions.last() != after:
            raise Replaced
        revision = self.revisions.append(data, by, batch, blocks)
        return revision, self._write_document(data)

    def _write_document(self, data: bytes) -> Path | None:
        """document.<ext> written as the current revision, *data*, and the sha kept; the conflict
        copy of a file found there that this coordinator neither wrote nor took (it was saved while
        the splice ran), or None. The revision is made already: a write that fails leaves the
        working file behind, and says why in self.behind."""
        kept = None
        try:
            try:
                there = self.document.read_bytes()
            except FileNotFoundError:
                there = None
            if there is not None and _sha(there) not in (self._written_sha(), _sha(data), self._refused):
                kept = self._keep_conflict(there)
            write_atomically(self.document, data)
        except OSError as error:
            logger.warning("%s could not be written: %s", self.document, error)
            self.behind = (f"Version {self.revisions.current().number} is kept, but {self.document.name} could not be "
                           f"written ({error.strerror or type(error).__name__}). Close it in other programs; it is tried again")
            return kept
        self.behind = None
        # Without it the next look finds the current revision there, and writes it then.
        with contextlib.suppress(OSError):
            self._set_written(_sha(data))
        return kept

    async def _tell_behind(self, before: str | None) -> None:
        """The page told when self.behind is no longer *before*, and the write tried again later."""
        if self.behind != before:
            await self.broadcast({"type": "native-behind", "alias": self.alias, "message": self.behind})
        if self.behind is not None and (self._forward_task is None or self._forward_task.done()):
            self._forward_task = asyncio.ensure_future(self._forward())

    async def _forward(self) -> None:
        pause = AGAIN_SECONDS
        while self.behind is not None:
            await asyncio.sleep(pause)
            pause = min(2 * pause, AGAIN_MOST_SECONDS)
            try:
                async with self.lock:
                    await self._take_disk()
            except Exception as error:  # noqa: BLE001 - it is tried again
                logger.warning("%s could not be brought forward: %s", self.document, error)

    async def _written(self, data: bytes, by: str, batch: str | None, blocks: list[str], after: Revision,
                       notes: list[str] | None = None) -> Revision:
        """*data*, spliced onto the revision *after*, made the next one, and the page told."""
        before = self.behind
        revision, kept = await asyncio.get_running_loop().run_in_executor(
            None, self._commit, data, by, batch, blocks, after)
        await self._tell_written(revision, kept, before, notes)
        return revision

    async def _tell_written(self, revision: Revision, kept: Path | None, before: str | None,
                            notes: list[str] | None = None) -> None:
        """The page told of *revision*, just written, and of the copy *kept* of a file it was written over."""
        self.disk_refused = None
        self.schedule_projection()
        await self.broadcast({"type": "native-revision", "alias": self.alias, "revision": revision.number,
                              "by": revision.by, "batch": revision.batch, "blocks": revision.blocks,
                              **({"notes": notes} if notes else {})})
        await self._tell_behind(before)
        if kept is not None:
            message = (f"{self.document.name} was changed on disk while revision {revision.number} was written; "
                       f"that file is kept as {kept.name}")
            self.disk_refused = message
            await self.broadcast({"type": "native-disk-refused", "alias": self.alias, "message": message,
                                  "conflict": kept.name})

    def _blocks(self, data: bytes, placed: list[dict]) -> list[str]:
        """The host's refs of the body blocks a splice wrote (Placed paths into *data*), in order, as
        native/host.py's host_ref names them; each part is read once."""
        from html_mcp_web.native.host import _host_blocks
        from html_mcp_web.received.address import element_children
        from html_mcp_web.received.package import Package

        package = Package.open(data)
        bodies: dict[str, tuple[list, list[int]]] = {}

        def body(part: str) -> tuple[list, list[int]] | None:
            """The part's top-level blocks and the host's number of the first of each."""
            if part not in bodies:
                root = package.xml(part)
                if part == "word/document.xml":
                    found = root.find(f"{{{_W}}}body")
                    blocks = element_children(found) if found is not None else []
                    numbers, counted = [], 0
                    for block in blocks:
                        numbers.append(counted)
                        counted += _host_blocks(block)
                else:
                    number = int(re.fullmatch(r"Contents/section(\d+)\.xml", part).group(1))
                    before = sum(sum(1 for kid in package.xml(f"Contents/section{earlier}.xml")
                                     if kid.tag == f"{{{_HP}}}p") for earlier in range(number))
                    blocks = element_children(root)
                    numbers = [before + index for index in range(len(blocks))]
                bodies[part] = (blocks, numbers)
            return bodies[part]

        refs: list[str] = []
        for entry in placed:
            part, path = entry.get("part") or "", list(entry.get("path") or [])
            if entry.get("kind") == "removed" or not (part == "word/document.xml" or _SECTION.fullmatch(part)):
                continue
            if part == "word/document.xml":
                root = package.xml(part)
                children = element_children(root)
                if len(path) < 2 or path[0] >= len(children) or children[path[0]].tag != f"{{{_W}}}body":
                    continue
                index = path[1]
            elif path:
                index = path[0]
            else:
                continue
            blocks, numbers = body(part)
            if index >= len(blocks):
                continue
            block = blocks[index]
            table = block.tag == f"{{{_W}}}tbl" or any(
                kid.tag == f"{{{_HP}}}tbl" for run in block if isinstance(run.tag, str) for kid in run)
            ref = f"{'t' if table else 'b'}{numbers[index]}"
            if ref not in refs:
                refs.append(ref)
        return refs

    # The owner's saves

    async def save(self, n1: bytes, base: int, baseline: str, token: str | None = None, *,
                   save_id: str | None = None, sha256: str | None = None, session: str | None = None) -> dict:
        """Write the editor's save *n1*, made on revision *base* from its previous output *baseline*
        (a sha256), as the module says. *token* names the flush it answers, if any; *save_id* is the
        page's name for this save, the same when it is sent again; *sha256* is the base's; *session*
        names this opening of the file, whose refused save is kept, and is named as the error's *kept*."""
        try:
            async with self.lock:
                try:
                    try:
                        answer = await self._save(n1, base, baseline, save_id, sha256)
                    except Replaced as replaced:
                        raise Conflict(self._keep_conflict(n1), str(replaced), replaced=True) from None
                except NeedBaseline:
                    raise
                except Conflict:
                    await self._let_go(session)
                    raise
                except Exception as error:
                    error.kept = self._keep_refused(n1, session)
                    raise
                await self._let_go(session)
                return answer
        except Conflict as conflict:
            # The page that sent it may be gone by now.
            await self.broadcast({"type": "native-conflict", "alias": self.alias, "conflict": conflict.path.name})
            raise
        finally:
            if token is not None and token in self._flushes:
                self._flushes[token].set()

    async def _save(self, n1: bytes, base: int, baseline: str, save_id: str | None, sha256: str | None) -> dict:
        await self._take_disk()
        # Before a baseline is asked for: that of another file is none of this one's.
        self._same_file(base, sha256)
        output = n1
        n0, known = self._baseline(baseline)
        onto = self._onto(baseline)
        chain = self._first(baseline) if onto else 0
        loop = asyncio.get_running_loop()
        n0, n1 = await loop.run_in_executor(None, self._unmarked, n0, n1)
        current = self.revisions.current()
        if not isinstance(base, int) or not 1 <= base <= current.number:
            raise ReceivedFileError(f"there is no revision {base} of this file (now {current.number}); reload it")
        await loop.run_in_executor(None, self._checked)
        now = self.revisions.bytes(current.number)
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            work = Path(folder)
            rebased = bool(onto) or base != current.number
            # What the revisions tell of a deck's slides starts where the editor's file does: at the revision
            # the first of its rebased saves was made on.
            first = chain or base
            if not rebased:
                data, result = await self._splice(work, "save", now, n0, n1, "editor", base, known=known)
                maps = result.get("maps") or {}
            else:
                if not onto and (self.revisions.find(base) is None or not self.revisions.path(base).is_file()):
                    raise Conflict(self._keep_conflict(n1), f"revision {base}, which this save was made on, is "
                                                            "no longer kept, so the save cannot be placed; nothing "
                                                            "was saved")
                then = onto or self.revisions.bytes(base)
                # The editor's known ids are its own, for the first step; the second is between html-mcp's files.
                onto, step = await self._splice(work, "save", then, n0, n1, "editor", base + 1 if onto else base, known=known)
                maps = step.get("maps") or {}
                made = self.revisions.saved(save_id)
                if made is not None:
                    # This save was written already, as that revision; the page did not hear of it.
                    data, result, rebased = now, step, made.number != current.number or made.sha256 != _sha(onto)
                else:
                    try:
                        data, result = await self._splice(work, "rebase", now, then, onto, "file", first)
                    except ReceivedFileError as refused:
                        # What only the file's later revisions refuse in a deck is no fault of the save.
                        if self.fmt != "pptx" and not isinstance(refused, _Conflicted):
                            raise
                        raise Conflict(self._keep_conflict(n1), str(refused)) from None
                    result["notes"] = _notes(step.get("notes", []), result.get("notes", []))
        blocks = []
        if data != now:
            blocks = await loop.run_in_executor(None, self._blocks, data, result.get("placed") or [])
            current = await self._written(data, "owner", save_id, blocks, current)
        if known and "office" in known:
            maps = known
        key = await self._next_baseline(output, maps, onto if rebased else b"", first)
        return {"revision": current.number, "sha256": current.sha256, "blocks": blocks,
                "notes": result.get("notes", []), "baseline": key, "rebased": rebased, "behind": self.behind}

    def _same_file(self, number: int, sha256: str | None) -> None:
        """Raise Replaced unless revision *number* of this file is the one whose sha256 is given."""
        if sha256 is None:
            return
        revision = self.revisions.find(number)
        if revision is None or revision.sha256 != sha256:
            raise Replaced

    async def _next_baseline(self, n1: bytes, maps: dict, onto: bytes, first: int) -> str:
        """Keep the save's output as the editor's next baseline, and return its key. The save is made
        already: a cache that cannot be written asks the editor for its baseline at its next save."""
        try:
            return await asyncio.get_running_loop().run_in_executor(None, self._keep_baseline, n1, maps, onto, first)
        except OSError as error:
            logger.warning("the editor's baseline for %s could not be kept: %s", self.alias, error)
            return _sha(onto + n1)

    def _keep_refused(self, data: bytes, session: str | None) -> str | None:
        """The refused save *data* kept in the place of the *session*'s last one: the copy's name, or
        None when it could not be."""
        if session is None:
            return None
        try:
            kept = self._keep_conflict(data, session)
            for old in self._copies(session):
                if old != kept:
                    old.unlink()
        except OSError as error:
            logger.warning("a refused save of %s could not be kept: %s", self.alias, error)
            return None
        return kept.name

    async def _let_go(self, session: str | None) -> None:
        """The *session*'s refused save removed: a later one holds its words."""
        copies = [] if session is None else self._copies(session)
        for path in copies:
            with contextlib.suppress(OSError):
                path.unlink()
        if copies:
            await self.broadcast({"type": "native-conflict", "alias": self.alias, "conflict": None})

    def _keep_conflict(self, data: bytes, session: str = "") -> Path:
        if self.fmt == "docx":
            # One that cannot be read is kept as it is.
            with contextlib.suppress(ReceivedFileError):
                data = unstamped(data)[0]
        for path in self._copies(session):
            if path.stat().st_size == len(data) and path.read_bytes() == data:
                os.utime(path)
                return path
        self.conflicts.mkdir(parents=True, exist_ok=True)
        stem = f"{alias_folder(self.alias)}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        # A save of the file that had the name before this one may be of the other kind.
        kind = "docx" if b"[Content_Types].xml" in data else "hwpx" if HWPX_MIMETYPE in data else self.fmt
        if kind == "docx" and self._holds(data, "ppt/presentation.xml"):
            kind = "pptx"
        mine = f"-r{session[:16]}" if session else ""
        path, number = self.conflicts / f"{stem}{mine}.{kind}", 1
        while path.exists():
            number += 1
            path = self.conflicts / f"{stem}-{number}{mine}.{kind}"
        write_atomically(path, data)
        return path

    @staticmethod
    def _holds(data: bytes, part: str) -> bool:
        with contextlib.suppress(zipfile.BadZipFile), zipfile.ZipFile(BytesIO(data)) as archive:
            return part in archive.namelist()
        return False

    def _copies(self, session: str | None = None) -> list[Path]:
        """This artifact's conflict copies, those of another file that had the name included; with
        *session*, that session's refused save alone, or for "" all that are no refused save's."""
        mine = r"(-r[0-9a-f]{16})?" if session is None else f"-r{session[:16]}" if session else ""
        pattern = re.compile(re.escape(alias_folder(self.alias)) + rf"-\d{{8}}-\d{{6}}(-\d+)?{mine}\.(docx|hwpx|pptx)")
        return [path for path in self.conflicts.glob("*") if pattern.fullmatch(path.name) and path.is_file()]

    def conflict_file(self, name: str) -> Path | None:
        """The conflict copy *name* of this artifact, or None for any other name."""
        return next((path for path in self._copies() if path.name == name), None)

    def kept(self) -> list[dict]:
        """The conflict copies as the page lists them, the one kept last first."""
        return sorted(({"name": path.name, "at": _kept_at(path), "size": path.stat().st_size}
                       for path in self._copies()), key=lambda copy: copy["at"], reverse=True)

    # The agent

    def fresh(self, revision: int, sha256: str | None = None) -> Revision:
        """The current revision, which *revision*, of the sha256 given, must be."""
        current = self.revisions.current()
        if revision != current.number or sha256 not in (None, current.sha256):
            raise Stale(current.number, revision if revision != current.number else None)
        return current

    async def shown(self, data: bytes) -> bytes:
        """The file *data* as the editor and the host are given it: a Hangul file's struck-out words hidden."""
        from html_mcp_web.native.review import display

        return await display(self.child, data) if self.fmt == "hwpx" else data

    def earlier(self, revision: int, sha256: str | None = None) -> Revision:
        """The revision *revision* of this file, which may have changed since."""
        self._same_file(revision, sha256)
        if (found := self.revisions.find(revision)) is None:
            raise ReceivedFileError(f"revision {revision} is no longer kept")
        return found

    async def tried(self, revision: int, ops: list[dict], sha256: str | None = None) -> bool:
        """Whether the agent's batch *ops* changes *revision*, the current one. Nothing is written."""
        current = self.fresh(revision, sha256)
        if self.host is None:
            raise Failed("the editors are not installed here, so the agent cannot edit the file")
        then = self.revisions.bytes(current.number)
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            return (await self.edited(Path(folder), then, ops, "Agent", revision))[0] != then

    async def agent_edit(self, revision: int, ops: list[dict], sha256: str | None = None, *, author: str = "Agent",
                         by: str = "agent", late: bool = False) -> dict:
        """Apply the agent's batch *ops*, made on *revision*, whose sha256 is given, as the module says; or
        with *by* "owner" the owner's, *author* the name its comments get. One applied *late*, as a suggestion
        is, may be on an earlier revision, and is refused where the file changed since."""
        (self.earlier if late else self.fresh)(revision, sha256)
        if self.host is None:
            raise Failed("the editors are not installed here, so the agent cannot edit the file")

        async def edited(work: Path, then: bytes) -> tuple[bytes, list[str], list[str]]:
            return await self.edited(work, then, ops, author, revision)

        if not own.among(ops, self.fmt):
            return await self.batch(revision, sha256, edited, by, late)
        # What is new is built and drawn, which waits for whatever else the browser draws, before the
        # editor is locked; what the owner writes meanwhile is met as a save that came first is.
        before, since = self.revisions.bytes(revision), self.revisions.current().number
        try:
            with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
                made = await edited(Path(folder), before)
        except Exception:
            self._still_edited(since)  # what went away meanwhile, if it did, is why
            raise

        async def drawn(work: Path, then: bytes) -> tuple[bytes, list[str], list[str]]:
            if then != before:
                raise Replaced
            current = self.revisions.current().number
            if self.fmt == "pptx" and current != revision:
                from html_mcp_web.native.slides import still_there

                await asyncio.get_running_loop().run_in_executor(
                    None, still_there, ops, before, self.revisions.bytes(current))
            return made

        return await self.batch(revision, sha256, drawn, by, late=True, since=since)

    def _still_edited(self, since: int) -> None:
        """Refuse a batch begun when the current revision was *since*, once the file is not edited any more or
        was made from the artifact's page again."""
        if not self.followed:
            raise ReceivedFileError(f"{self.document.name} is not edited here any more: its owner went back to the page, or "
                                    "it cannot be opened; call guide() again; nothing was written")
        if any(revision.by == "import" and revision.number > since for revision in self.revisions.list(limit=10**9)):
            raise ReceivedFileError("the file was made from its page again meanwhile; read it again; nothing was written")

    async def batch(self, revision: int, sha256: str | None,
                    make: Callable[[Path, bytes], Awaitable[tuple[bytes, list[str], list[str]]]], by: str,
                    late: bool = False, since: int | None = None) -> dict:
        """Write what *make* makes of the bytes of *revision* in a work folder ((the file, the refs of the
        blocks it wrote, its notes)) as a revision by *by*, the editor flushed first and locked meanwhile.
        *since*: the revision that was current when the work on it began, when that is not now."""
        since = self.revisions.current().number if since is None else since
        self._still_edited(since)
        current = (self.earlier if late else self.fresh)(revision, sha256)
        token = uuid.uuid4().hex
        flushed = self._flushes[token] = asyncio.Event()
        await self.broadcast({"type": "native-flush", "alias": self.alias, "token": token})
        self._locks += 1
        # Whose work the editor waits for, when it is not the agent's.
        await self.broadcast({"type": "native-lock", "alias": self.alias, **({"by": by} if by == "owner" else {})})
        try:
            if self.editor_open():
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(flushed.wait(), self.flush_seconds)
            async with self.lock:
                self._still_edited(since)
                return await self._batch(current, make, by)
        finally:
            self._flushes.pop(token, None)
            self._locks -= 1
            # The editor stays locked while another batch runs.
            if not self._locks:
                await self.broadcast({"type": "native-unlock", "alias": self.alias})

    async def edited(self, work: Path, then: bytes, ops: list[dict], author: str,
                     number: int = 0) -> tuple[bytes, list[str], list[str]]:
        """The file *then*, which is revision *number*, with the host's edit *ops* spliced in, the refs of the
        blocks it wrote, its notes."""
        if mine := await asyncio.get_running_loop().run_in_executor(None, own.unknown_to_host, ops, self.fmt, then):
            return await own.edited(self, work, then, ops, author, number, mine)
        file = work / f"file.{self.fmt}"
        file.write_bytes(await self.shown(then))
        answer = await self.host.edit(file, self.fmt, ops, work, author=author)
        n0, n1 = Path(answer["n0"]).read_bytes(), Path(answer["n1"]).read_bytes()
        mode = "decision" if any(op.get("op") == "decide_changes" for op in ops) else "agent"
        data, result = await self._splice(work, "agent", then, n0, n1, mode, number,
                                          rewrites=answer.get("rewrites"))
        return data, [str(block) for block in answer.get("blocks") or []], result.get("notes", [])

    async def _batch(self, base: Revision, make: Callable, by: str) -> dict:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._checked)
        await self._take_disk()
        then = self.revisions.bytes(base.number)
        batch = f"{'review-' if by == 'owner' else ''}{uuid.uuid4().hex[:12]}"
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            work = Path(folder)
            data, blocks, notes = await make(work, then)
            self._same_file(base.number, base.sha256)
            current = self.revisions.current()
            now = then if current == base else self.revisions.bytes(current.number)
            if current != base:
                # The owner's flush or another save came first: the batch goes onto it as a late save does.
                try:
                    data, result = await self._splice(work, "rebase", now, then, data, "file", base.number)
                    # Not _notes: a decision's own have no summary in front.
                    notes = list(dict.fromkeys([*notes, *result.get("notes", [])]))
                except _Conflicted as conflict:
                    whose = "the agent's batch was not" if by == "agent" else "nothing was"
                    raise ReceivedFileError(f"{conflict}; {whose} written") from None
        if data == now:
            return {"revision": current.number, "sha256": current.sha256, "batch": None, "changed": [],
                    "notes": notes}
        written = await self._written(data, by, batch, blocks, current, notes)
        return {"revision": written.number, "sha256": written.sha256, "batch": batch, "changed": blocks,
                "notes": [*notes, *([self.behind] if self.behind else [])]}

    async def read(self, find: str | None, blocks: str | None) -> dict:
        """The current revision as the agent reads it: {"revision", "text"}."""
        if self.host is None:
            raise Failed("the editors are not installed here, so the file cannot be read as blocks")
        current = self.revisions.current()
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            file = Path(folder) / f"file.{self.fmt}"
            file.write_bytes(await self.shown(self.revisions.bytes(current.number)))
            text = (await self.host.read(file, self.fmt, find, blocks))["text"]
            text = await asyncio.get_running_loop().run_in_executor(None, own.with_sources, text, file.read_bytes(), self.fmt)
        return {"revision": current.number, "sha256": current.sha256, "text": text}

    async def locate(self, quote: str, prefix: str, suffix: str) -> dict:
        """Where *quote* stands in the current revision: {"revision", "at"} (None when not found)."""
        if self.host is None:
            raise Failed("the editors are not installed here, so a quote cannot be located in the file")
        current = self.revisions.current()
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            file = Path(folder) / f"file.{self.fmt}"
            file.write_bytes(await self.shown(self.revisions.bytes(current.number)))
            at = await self.host.locate(file, self.fmt, quote, prefix, suffix)
        return {"revision": current.number, "at": at}

    # Undo, restore, the file on disk

    async def undo(self, batch: str) -> dict:
        """Take the batch *batch*, the agent's or a decision of the owner's, back by a file-mode splice; a
        place changed since refuses."""
        async with self.lock:
            await self._take_disk()
            history = self.revisions.list(limit=10**9)
            made = next((revision for revision in history if revision.batch == batch and (
                revision.by == "agent" or revision.by == "owner" and batch.startswith("review-"))), None)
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
                    data, result = await self._splice(Path(folder), "undo", now, after, before, "file", made.number)
                except _Conflicted as conflict:
                    raise ReceivedFileError(f"{conflict}; the batch was not undone") from None
            if now == after:
                data = before  # to the byte: a splice keeps the parts and the list entries the batch added
            if data == now:
                return {"revision": current.number, "blocks": [], "notes": result.get("notes", [])}
            blocks = await loop.run_in_executor(None, self._blocks, data, result.get("placed") or [])
            revision = await self._written(data, "undo", batch, blocks, current)
            return {"revision": revision.number, "blocks": blocks, "notes": result.get("notes", [])}

    async def restore(self, number: int, sha256: str | None = None) -> dict:
        """Write the bytes of revision *number*, whose sha256 is given, as a new revision."""
        async with self.lock:
            await self._take_disk()
            self._same_file(number, sha256)
            data = self.revisions.bytes(number)
            current = self.revisions.current()
            if data == self.revisions.bytes(current.number):
                return {"revision": current.number}
            revision = await self._written(data, "restore", None, [], current)
            return {"revision": revision.number}

    async def remake(self, data: bytes, ready: Callable[[], None], follow: Callable[[], Awaitable[None]]) -> None:
        """Write *data*, exported again from the artifact's page, as a new revision, and follow() it at
        once, unless ready() raises: a remake that fails before leaves no revision, one whose follow() fails
        the file as it was, and nothing else runs on this loop from that look at the page and the config
        until follow() has written the config."""
        async with self.lock:
            await self._take_disk()
            ready()
            before, last = self.behind, self.revisions.current()
            was = self.revisions.bytes(last.number)
            revision, kept = self._commit(data, "import", None, [], last)
            try:
                await follow()
            except BaseException:
                self._commit(was, "restore", None, [], revision)
                raise
            await self._tell_written(revision, kept, before)

    def disk_soon(self) -> None:
        """disk_changed() in a task of its own, the watcher not waiting on the lock; changes that
        arrive while it runs make it run once more."""
        self._disk_wanted = True
        if self._disk_task is None or self._disk_task.done():
            self._disk_task = asyncio.ensure_future(self._disk_loop())

    async def _disk_loop(self) -> None:
        while self._disk_wanted:
            self._disk_wanted = False
            try:
                await self.disk_changed()
            except Exception as error:  # noqa: BLE001 - the next change or write looks again
                logger.warning("the file on disk of %s could not be judged: %s", self.alias, error)

    async def disk_changed(self) -> None:
        """document.<ext> changed on disk: taken as _take_disk says; a removed one is reported, and
        the next write puts it back."""
        async with self.lock:
            if not self.document.exists():
                message = f"{self.document.name} was removed; the last revision is still served"
                self.disk_refused = message
                await self.broadcast({"type": "native-disk-refused", "alias": self.alias, "message": message})
                return
            await self._take_disk()

    async def _take_disk(self) -> None:
        """Under the lock: the working file as this coordinator left it is passed over, and one left
        behind (its sha the one last written, the log moved on) is brought forward. Any other was
        put there by someone else: taken as a revision by "disk" once it passes the checks, else
        kept in conflicts/ and the page told, the last revision still served. One removed while it
        waited to be written is written."""
        try:
            data = self.document.read_bytes()
        except FileNotFoundError:
            data = None
        if data is None and self.behind is None:
            return
        sha = None if data is None else _sha(data)
        current, before = self.revisions.current(), self.behind
        loop = asyncio.get_running_loop()
        if sha == current.sha256:
            if self._written_sha() != sha:
                await loop.run_in_executor(None, self._set_written, sha)
            self.behind = None
            await self._tell_behind(before)
            return
        if sha is None or self._left_behind(sha):
            await loop.run_in_executor(None, self._write_document, self.revisions.bytes(current.number))
            await self._tell_behind(before)
            return
        if sha == self._refused:
            return
        there = data
        if self.fmt == "docx":
            # A copy of the editor's own output; one that cannot be read is refused below.
            with contextlib.suppress(ReceivedFileError):
                data = (await loop.run_in_executor(None, unstamped, data))[0]
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            file = Path(folder) / f"disk.{self.fmt}"
            file.write_bytes(data)
            try:
                answer = await self.child({"do": "check", "file": str(file), "received": str(self.received),
                                           "format": self.fmt})
            except Exception as error:  # noqa: BLE001 - a check that did not finish takes nothing
                answer = {"failed": str(error) or type(error).__name__}
        if "result" in answer:
            def taken() -> Revision:
                revision = self.revisions.append(data, "disk", None, [])
                self._set_written(sha)
                self.behind = None
                if data is not there and self.document.read_bytes() == there:
                    self._write_document(data)
                return revision

            revision = await loop.run_in_executor(None, taken)
            self.disk_refused = None
            self.schedule_projection()
            await self.broadcast({"type": "native-revision", "alias": self.alias, "revision": revision.number,
                                  "by": "disk", "batch": None, "blocks": []})
            await self._tell_behind(before)
            if before is not None:
                self.disk_refused = (f"{self.document.name} was changed on disk before version {current.number} could "
                                     "be written into it; that version is under Versions")
                await self.broadcast({"type": "native-disk-refused", "alias": self.alias, "message": self.disk_refused})
            return
        why = answer.get("refused") or answer.get("failed") or "it could not be checked"
        kept = await loop.run_in_executor(None, self._keep_conflict, data)
        self._refused = sha
        message = (f"{self.document.name} was changed on disk and cannot be taken ({why}); it is kept as "
                   f"{kept.name}, and the last revision is still served")
        self.disk_refused = message
        await self.broadcast({"type": "native-disk-refused", "alias": self.alias, "message": message,
                              "conflict": kept.name})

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

    async def project_now(self, data: bytes | None = None) -> None:
        """Write content.html from the current revision, or from *data*, which is to be the next, unless it
        was made from it already."""
        if data is not None and self._waiting is not None:
            self._waiting.cancel()
            self._waiting = None
        async with self._projecting:
            current = self.revisions.current()
            sha = current.sha256 if data is None else _sha(data)
            if is_current(self._projected(), sha, self.fmt):
                return
            with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
                file = Path(folder) / f"project.{self.fmt}"
                file.write_bytes(self.revisions.bytes(current.number) if data is None else data)
                answer = await self.child({"do": "project", "folder": str(self.folder), "file": str(file),
                                           "title": self.title, "media_dir": self.media_dir,
                                           "made": self.revisions.made, "lang": self.lang})
            if "result" not in answer:
                raise Failed(f"the Read view could not be made: {answer.get('refused') or answer.get('failed')}")
            made = marker(sha, answer["result"].get("drawn_by"))
            write_atomically(self.revisions.folder / "projected", made.encode("utf-8"))

    # The page

    def unshown(self) -> str | None:
        """Why the current revision is not one for ONLYOFFICE, or None."""
        current = self.revisions.current()
        sha, lost = self._lost
        if sha == current.sha256:
            named = ", ".join(lost[:3]) + (f" and {len(lost) - 3} more" if len(lost) > 3 else "")
            return f"ONLYOFFICE does not show {named}"
        return office.unshown(self.revisions.path(current.number), current.sha256)

    def state(self) -> dict:
        current = self.revisions.current()
        return {"revision": current.number, "sha256": current.sha256, "format": self.fmt, "disk": self.disk_refused,
                "behind": self.behind}
