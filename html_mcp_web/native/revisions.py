"""The numbered revisions of a received file edited in place.

Every write to an artifact's working file (document.<ext>) is a revision: its bytes are kept as
<number>.<ext> in .html-mcp-web/revisions/<alias_folder(alias)>/, and a line in log.jsonl beside them says who
made it (the owner, the agent, a file copied over it on disk, the import, a restore or an undo),
the agent's batch or the owner's save, by its id, the blocks it changed, and the bytes' sha256 and
size. The log line is the revision: the bytes are written and synced first, so a crash at any step
leaves either the revision whole or no line naming it, and a torn last line is ignored. The last
KEEP revisions are kept, fewer when they pass MAX_BYTES together, and never the first, the file as imported.

Every file here, and the working file, is written by write_atomically: a temporary file in the
same folder, synced, renamed over the target, and the folder synced. Its steps, and the log's,
each pass through _step, where the crash tests stop the process.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import logging

from html_mcp_web.config import alias_file_name
from html_mcp_web.received.package import ReceivedFileError
from html_mcp_web.shared import shared_file

KEEP = 100
MAX_BYTES = 500 * 2**20
logger = logging.getLogger(__name__)
LOG = "log.jsonl"
WHO = ("owner", "agent", "disk", "import", "restore", "undo")
#: The steps of one atomic write and of one log line, in order: the crash tests stop at each.
WRITE_STEPS = ("write", "fsync", "rename", "sync folder")
LOG_STEPS = ("log write", "log fsync")
#: The step before each pruned revision's file is removed.
PRUNE_STEP = "prune"


def _step(name: str) -> None:
    """A point where a write can be cut short. Nothing happens here; a crash test stops the
    process at one."""


def write_atomically(path: Path, data: bytes) -> None:
    """*data* written at *path* through a temporary file in its folder, synced, then renamed over
    it and the folder synced. The mode of the file replaced is kept, else the umask's."""
    path = Path(path)
    handle, temp = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            _step("write")
            stream.write(data)
            stream.flush()
            _step("fsync")
            os.fsync(stream.fileno())
        try:
            os.chmod(temp, stat.S_IMODE(path.stat().st_mode))
        except FileNotFoundError:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(temp, 0o666 & ~umask)
        _step("rename")
        shared_file.replace(temp, path)
    except BaseException:
        # Windows refuses this too while another program has the file open, and the error to tell is the first.
        with contextlib.suppress(PermissionError):
            Path(temp).unlink(missing_ok=True)
        raise
    _step("sync folder")
    _sync_folder(path.parent)


def alias_folder(alias: str) -> str:
    """The name of the folder an artifact's revisions (and its editors' cache) are kept in: the
    alias as a file name, and 8 hex digits of its sha256, so two aliases a file system takes for
    one (Letter and letter on macOS and Windows, or a Korean name in its two Unicode forms) keep
    folders of their own."""
    return f"{alias_file_name(alias)}-{hashlib.sha256(alias.encode('utf-8')).hexdigest()[:8]}"


def free_name(path: Path) -> Path:
    """The first name <name>-kept-<n> nothing beside *path* has, its suffix kept when it is a file's."""
    suffix = path.suffix if path.is_file() else ""
    stem, number = path.name.removesuffix(suffix), 1
    while (found := path.with_name(f"{stem}-kept-{number}{suffix}")).exists():
        number += 1
    return found


def set_aside(path: Path) -> Path:
    """*path*, which may hold what somebody wrote, out of the way of what is written there next."""
    return path.rename(free_name(path))


def _sync_folder(folder: Path) -> None:
    # Windows cannot open a folder to sync it; its renames are durable without.
    with contextlib.suppress(OSError):
        handle = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)


@dataclass(frozen=True)
class Revision:
    number: int
    at: str
    by: Literal["owner", "agent", "disk", "import", "restore", "undo"]
    batch: str | None
    blocks: list[str]
    sha256: str
    size: int


def _revision(line: bytes) -> Revision | None:
    """The revision a log line holds, or None for a line that is not one (a torn or damaged one)."""
    try:
        data = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != set(Revision.__dataclass_fields__):
        return None
    number, size, sha, blocks = data["number"], data["size"], data["sha256"], data["blocks"]
    if (not isinstance(number, int) or isinstance(number, bool) or number < 1
            or not isinstance(size, int) or isinstance(size, bool) or size < 0
            or not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha)
            or not isinstance(data["at"], str) or data["by"] not in WHO
            or not (data["batch"] is None or isinstance(data["batch"], str))
            or not isinstance(blocks, list) or any(not isinstance(block, str) for block in blocks)):
        return None
    return Revision(**data)


class Revisions:
    """The revisions of the artifact *alias* in the project *project_dir*, files of format *fmt*. A file
    *made* from an artifact's page has a folder for each format: its document may have been made both a
    Word and a Hangul file."""

    def __init__(self, project_dir: Path, alias: str, fmt: str, made: bool = False):
        self.made = made
        self.folder = Path(project_dir) / ".html-mcp-web" / "revisions" / f"{alias_folder(alias)}{f'-{fmt}' if made else ''}"
        self.fmt = fmt

    def path(self, number: int) -> Path:
        return self.folder / f"{number}.{self.fmt}"

    def files(self) -> dict[int, Path]:
        """The kept files, by their number, those no log line names too."""
        try:
            names = os.listdir(self.folder)
        except FileNotFoundError:
            return {}
        return {int(name[:name.index(".")]): self.folder / name for name in names
                if re.fullmatch(rf"[1-9][0-9]*\.{self.fmt}", name)}

    def mend(self, working: str | None) -> None:
        """The lines a damaged log lacks written again, each from its version's file; who made it is
        not known any more. The file of the next number is a crash's leftover, a write that never was,
        unless the working file, whose sha256 is *working*, was written from it since."""
        named = {revision.number: revision for revision in self._all()}
        lost = {number: path for number, path in self.files().items() if number not in named and zipfile.is_zipfile(path)}
        if list(lost) == [max(named, default=0) + 1] and named:
            number, path = next(iter(lost.items()))
            if hashlib.sha256(path.read_bytes()).hexdigest() != working:
                return
        if not lost:
            return
        for number, path in lost.items():
            data = path.read_bytes()
            at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            named[number] = Revision(number=number, at=at, by="import" if number == 1 else "restore", batch=None,
                                     blocks=[], sha256=hashlib.sha256(data).hexdigest(), size=len(data))
        write_atomically(self.folder / LOG, b"".join(
            json.dumps(asdict(named[number]), ensure_ascii=False).encode("utf-8") + b"\n" for number in sorted(named)))
        logger.warning("the log in %s was damaged; the lines of %s are written again", self.folder, sorted(lost))

    def _all(self) -> list[Revision]:
        """Every revision the log names, oldest first; a line that is not one is passed over, and
        a number not above the one before it too."""
        try:
            raw = (self.folder / LOG).read_bytes()
        except FileNotFoundError:
            return []
        out: list[Revision] = []
        for line in raw.split(b"\n"):
            revision = _revision(line) if line.strip() else None
            if revision is not None and (not out or revision.number > out[-1].number):
                out.append(revision)
        return out

    def find(self, number: int) -> Revision | None:
        return next((revision for revision in self._all() if revision.number == number), None)

    def saved(self, save_id: str | None) -> Revision | None:
        """The revision the owner's save *save_id* made, or None."""
        return next((revision for revision in self._all()
                     if save_id is not None and revision.by == "owner" and revision.batch == save_id), None)

    def names(self, sha256: str) -> bool:
        """Whether the log names a revision of these bytes, its file kept or not."""
        return any(revision.sha256 == sha256 for revision in self._all())

    def last(self) -> Revision | None:
        return (self._all() or [None])[-1]

    def current(self) -> Revision:
        revision = self.last()
        if revision is None:
            raise ReceivedFileError(f"the revisions of the file in {self.folder} are missing; import it again")
        return revision

    def bytes(self, number: int) -> bytes:
        """The bytes of revision *number*, once their sha256 is the one its log line holds."""
        revision = self.find(number)
        gone = ReceivedFileError(f"revision {number} is no longer kept")
        if revision is None:
            raise gone
        try:
            data = self.path(number).read_bytes()
        except FileNotFoundError:
            raise gone from None
        if hashlib.sha256(data).hexdigest() != revision.sha256:
            raise ReceivedFileError(f"revision {number} was changed on disk since it was written")
        return data

    def append(self, data: bytes, by: str, batch: str | None, blocks: list[str]) -> Revision:
        """*data* kept as the next revision, made *by* someone in *batch*, changing *blocks*; then the
        revisions past KEEP or MAX_BYTES are pruned."""
        if by not in WHO:
            raise ValueError(f"no revision by {by!r}")
        revisions = self._all()
        revision = Revision(number=revisions[-1].number + 1 if revisions else 1,
                            at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), by=by, batch=batch,
                            blocks=list(blocks), sha256=hashlib.sha256(data).hexdigest(), size=len(data))
        self.folder.mkdir(parents=True, exist_ok=True)
        # A file of this number with no line naming it is a crash's leftover, or a version whose line
        # was lost since the server started.
        if (path := self.path(revision.number)).exists() and path.read_bytes() != data:
            set_aside(path)
        write_atomically(path, data)
        self._log(json.dumps(asdict(revision), ensure_ascii=False).encode("utf-8"))
        self.prune()
        return revision

    def _log(self, line: bytes) -> None:
        """*line* appended to the log, synced. A torn last line (a crash while it was written) is
        cut off first, so the new line does not join it."""
        log = self.folder / LOG
        try:
            raw = log.read_bytes()
        except FileNotFoundError:
            raw = b""
        keep = len(raw) if raw.endswith(b"\n") else raw.rfind(b"\n") + 1
        with open(log, "r+b" if raw or log.exists() else "wb") as stream:
            stream.truncate(keep)
            stream.seek(keep)
            _step("log write")
            stream.write(line + b"\n")
            stream.flush()
            _step("log fsync")
            os.fsync(stream.fileno())

    def list(self, limit: int = 50) -> list[Revision]:
        """The revisions still kept, newest first, at most *limit*."""
        kept = [revision for revision in reversed(self._all()) if self.path(revision.number).is_file()]
        return kept[:limit]

    def prune(self, keep: int | None = None, max_bytes: int | None = None) -> None:
        """Remove the files of all but the newest *keep* revisions (KEEP), then the oldest of those
        while they pass *max_bytes* (MAX_BYTES) together; never revision 1's, nor the newest's. It
        runs after a revision is made: a file that cannot be removed is left for the next prune."""
        keep = KEEP if keep is None else keep
        max_bytes = MAX_BYTES if max_bytes is None else max_bytes
        kept = [revision for revision in self._all() if self.path(revision.number).is_file()]
        if not kept:
            return
        newest = kept[-1].number
        first = [revision for revision in kept if revision.number == 1]
        rest = [revision for revision in kept if revision.number != 1]
        staying = rest[-keep:] if keep > 0 else rest[-1:]
        going = rest[:len(rest) - len(staying)]
        total = sum(revision.size for revision in first + staying)
        while total > max_bytes and staying and staying[0].number != newest:
            total -= staying[0].size
            going.append(staying.pop(0))
        for revision in going:
            _step(PRUNE_STEP)
            try:
                self.path(revision.number).unlink(missing_ok=True)
            except OSError as error:
                logger.warning("revision %s could not be pruned: %s", revision.number, error)

    def first_only(self) -> bool:
        """Whether nothing but a first revision, by import, was ever written here, whole or cut short."""
        try:
            log = (self.folder / LOG).read_bytes() if (self.folder / LOG).exists() else b""
            lines = [_revision(line) for line in log.split(b"\n") if line.strip()]
            return set(self.files()) <= {1} and (lines in ([], [None]) or len(lines) == 1 and lines[0].by == "import")
        except OSError:
            return False

    def clear(self) -> Path | None:
        """Leave no revisions here: those of somebody's edits are set aside, and their new folder given; a
        first one alone is removed."""
        if not self.first_only():
            return set_aside(self.folder)
        shutil.rmtree(self.folder, ignore_errors=True)
        return None
