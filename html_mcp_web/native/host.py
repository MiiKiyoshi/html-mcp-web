"""The editors' headless hosts, run by Node from the editors bundle: a received file read as
numbered blocks, edited by a batch of operations, exported without an edit, or searched for a
quote.

One host runs at a time, each in a process of its own for the one job, as received/worker.py
runs PR 3's jobs. The job goes to the host on stdin, as JSON, never on the command line: a batch
of 200 operations passes what one argument may hold on Linux and what a whole command line may
hold on Windows, and on Windows a Node named by a .cmd shim would read its arguments through
cmd.exe. Files travel by the paths the job names. The answer is one JSON object on stdout:
{"result": ...}, {"refused": message} for a job the host will not do (nothing is written), or
{"failed": message}.

The host numbers a file's blocks as the agent sees them: the body's paragraphs and tables in
order, across a Hangul file's sections, a Word table counted as one block and the paragraphs
inside a block-level content control one by one. The splice names a block within its part;
host_ref turns that name into the host's."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

from lxml import etree

from html_mcp_web.received.package import ReceivedFileError, parse_xml

logger = logging.getLogger(__name__)

#: How long a job may run (spec: a batch runs at most 60 s), and how long a stopped host has to
#: end before it is killed.
SECONDS = 60.0
KILL_SECONDS = 10.0
#: How much of an answer is read from the host (a read answers at most 200 KB of text), and how
#: much of what it prints for the log is kept.
MOST_ANSWER = 4 * 2**20
KEEP_LOG = 64 * 2**10

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
_SECTION = re.compile(r"Contents/section(\d+)\.xml")


class HostFailed(RuntimeError):
    """The host gave no answer, or failed on its own."""


class _TooMuch(Exception):
    pass


async def _answer(stream: asyncio.StreamReader) -> bytes:
    """What the host writes on stdout, refused past MOST_ANSWER."""
    out = bytearray()
    while chunk := await stream.read(2**16):
        out += chunk
        if len(out) > MOST_ANSWER:
            raise _TooMuch
    return bytes(out)


async def _log(stream: asyncio.StreamReader) -> bytes:
    """The end of what the host writes on stderr: read to its end, KEEP_LOG bytes kept."""
    kept = b""
    while chunk := await stream.read(2**16):
        kept = (kept + chunk)[-KEEP_LOG:]
    return kept


async def _talk(process: asyncio.subprocess.Process, job: bytes) -> tuple[bytes, bytes]:
    async def send() -> None:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            process.stdin.write(job)
            await process.stdin.drain()
            process.stdin.close()

    _, out, err = await asyncio.gather(send(), _answer(process.stdout), _log(process.stderr))
    await process.wait()
    return out, err


class HostRefused(ReceivedFileError):
    """The host would not do the job; the message names the operation and the block."""


class HostRunner:
    """Runs the host in *bundle* (host/host.mjs) with *node*, one job at a time, each stopped once
    it has run *seconds*."""

    def __init__(self, node: str, bundle: Path, seconds: float = SECONDS) -> None:
        self.node = node
        self.script = Path(bundle) / "host" / "host.mjs"
        self.seconds = seconds
        self.lock = asyncio.Lock()

    async def run(self, job: dict[str, Any]) -> dict[str, Any]:
        """The host's answer to *job*. Raises HostFailed when it gives none in time."""
        async with self.lock:
            process = await asyncio.create_subprocess_exec(
                self.node, str(self.script), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                out, err = await asyncio.wait_for(_talk(process, json.dumps(job, ensure_ascii=False).encode("utf-8")),
                                                  self.seconds)
            except asyncio.TimeoutError:
                await _end(process)
                raise HostFailed(f"the editor's host took longer than {self.seconds:g} s and was stopped") from None
            except _TooMuch:
                await _end(process)
                raise HostFailed(f"the editor's host answered more than {MOST_ANSWER // 2**20} MiB and was stopped") from None
            except BaseException:
                await _end(process)
                raise
        try:
            answer = json.loads(out.decode("utf-8"))
        except ValueError:
            # What it printed is for the log: an editor's error can quote the document.
            logger.warning("the editor's host ended with %s: %s", process.returncode,
                           err.decode("utf-8", "replace").strip()[-2000:])
            raise HostFailed(f"the editor's host ended with {process.returncode}") from None
        if not isinstance(answer, dict):
            raise HostFailed("the editor's host answered something that is not a job's answer")
        return answer

    async def _result(self, job: dict[str, Any]) -> Any:
        answer = await self.run(job)
        if "refused" in answer:
            raise HostRefused(str(answer["refused"]))
        if "result" not in answer:
            raise HostFailed(f"the editor's host failed: {answer.get('failed', 'no answer')}")
        return answer["result"]

    async def read(self, path: Path, fmt: str, find: str | None, blocks: str | None, *, limit: int | None = None) -> dict:
        """The file as numbered blocks: {"text": the markup, "refs": how many top-level blocks}. The
        text stops after *limit* bytes (the host's 200 KB when None), at a whole block, with a last
        line naming the blocks to read next."""
        return await self._result({"do": "read", "file": str(path), "format": fmt, "find": find, "blocks": blocks,
                                   "limit": limit})

    async def review(self, path: Path, fmt: str) -> dict:
        """The file's review: {"changes": its tracked changes, "comments", "tracking": whether it asks
        for changes to be tracked}, the ids good for these bytes."""
        return await self._result({"do": "review", "file": str(path), "format": fmt})

    async def edit(self, path: Path, fmt: str, ops: list[dict], workdir: Path, author: str = "Agent") -> dict:
        """*ops* applied to the file, all or nothing: the answer ({"applied", "rewrites",
        "blocks"}) with "n0" and "n1", the paths in *workdir* of the export without the edit and of
        the edited one; *author* signs its comments and proposals. A refused batch raises HostRefused
        and writes neither."""
        n0, n1 = Path(workdir) / f"n0.{fmt}", Path(workdir) / f"n1.{fmt}"
        result = await self._result({"do": "edit", "file": str(path), "format": fmt, "ops": ops,
                                     "author": author, "n0": str(n0), "n1": str(n1)})
        return {**result, "n0": n0, "n1": n1}

    async def baseline(self, path: Path, fmt: str, out: Path) -> Path:
        """The file as the editor exports it without an edit, written to *out*."""
        await self._result({"do": "baseline", "file": str(path), "format": fmt, "n0": str(out)})
        return Path(out)

    async def locate(self, path: Path, fmt: str, quote: str, prefix: str, suffix: str) -> dict | None:
        """Where *quote* stands, between *prefix* and *suffix* as near as the file allows:
        {"ref", "sec", "para", "offset"} (the paragraph's ref, the section and the top-level
        paragraph holding it, the quote's offset in its paragraph), or None."""
        return await self._result({"do": "locate", "file": str(path), "format": fmt, "quote": quote,
                                   "prefix": prefix, "suffix": suffix})


async def _end(process: asyncio.subprocess.Process) -> None:
    """Stop *process*; kill it when it has not ended KILL_SECONDS later. On Windows the whole tree
    goes: a Node named by a .cmd shim runs under cmd.exe, which terminate alone would end."""
    if process.returncode is None:
        if sys.platform == "win32":
            with contextlib.suppress(OSError):
                stopper = await asyncio.create_subprocess_exec(
                    "taskkill", "/T", "/F", "/PID", str(process.pid), stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                await stopper.wait()
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), KILL_SECONDS)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()


def host_ref(data: bytes, fmt: str, part: str, ref: str) -> str | None:
    """The host's ref for the block the splice names *ref* (b<i> or t<i>, counted within *part*)
    in the package *data*, or None for a part outside the body (a header, a footnote)."""
    kind, index = ref[0], int(ref[1:])
    with zipfile.ZipFile(BytesIO(data)) as archive:
        if fmt == "hwpx":
            number = _SECTION.fullmatch(part)
            if number is None:
                return None
            before = 0
            for earlier in range(int(number.group(1))):
                name = f"Contents/section{earlier}.xml"
                root = parse_xml(archive.read(name), name)
                before += sum(1 for child in root if child.tag == f"{{{_HP}}}p")
            return f"{kind}{before + index}"
        if part != "word/document.xml":
            return None
        body = parse_xml(archive.read(part), part).find(f"{{{_W}}}body")
    counted = 0
    for child in [child for child in body if isinstance(child.tag, str)][:index]:
        counted += _host_blocks(child)
    return f"{kind}{counted}"


def _host_blocks(element: etree._Element) -> int:
    """How many blocks the host counts for one child of w:body: a block-level content control
    counts each paragraph and table inside it."""
    if element.tag in (f"{{{_W}}}p", f"{{{_W}}}tbl"):
        return 1
    if element.tag == f"{{{_W}}}sdt":
        content = element.find(f"{{{_W}}}sdtContent")
        return sum(_host_blocks(child) for child in content) if content is not None else 0
    return 0
