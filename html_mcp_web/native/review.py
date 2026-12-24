"""The review of a received file edited in place: its tracked changes, its comments, the agent's proposals
for a Hangul file, and the copy that carries the page's threads to someone else.

The owner decides changes; the agent proposes them. Word's tracked changes are read and decided by the
editors' host. Hangul's own are read and decided by received/hwpx_tracking.py in the worker, and as the
Hangul editor cannot write one, a proposal of the agent's for a Hangul file is held beside it, in
.html-mcp-web/proposals/<alias folder>.json, until the owner accepts it (an edit like any other) or
rejects it (nothing is written). A decision goes through the coordinator (session.py) as an agent batch
does: fenced by the revision the ids were read from, the open editor's typing saved first, everything
or nothing, one revision by the owner that Undo takes back.

A held proposal keeps its paragraph as read_document gave it ("quote"), and which of the paragraphs that
read the same it was ("twin": the place among them, and how many there were). It is made only in that
paragraph, wherever it stands by now, and refused by name once the paragraph reads otherwise.
"""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Awaitable, Callable, NoReturn

from html_mcp_web.native.host import HostRefused
from html_mcp_web.native.revisions import Revision, alias_folder, write_atomically
from html_mcp_web.native.session import Coordinator, Failed
from html_mcp_web.received.package import ReceivedFileError

#: What the owner writes through native/edit: comments in the file, in the owner's name.
COMMENTS = ("comment_in_file", "reply_in_file", "resolve_in_file", "delete_comment")
#: The proposals, each with the fields it must have and may have.
PROPOSALS = {"propose_replace": (("block", "find", "with"), ("nth",)), "propose_insert": (("block", "text"), ()),
             "propose_delete": (("block",), ("find", "nth"))}
#: How many changes a refusal names, and how many operations go to the host at once.
NAMED, MOST_OPS = 10, 200
_OBJECT = "\ufffc"
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "v": "\v", "f": "\f"}
_TOKEN = re.compile(r"\\u\{([0-9A-F]+)\}|\\(.)|\{((?:\\.|[^\\{}])*)\}|(\*\*|\*|__)|(.)", re.S)
_STYLE = re.compile(r"\[(?:\\.|[^\\\]])*\] ?")
_OP = re.compile(r"op (\d+) \([^)]*\): ")


class Together(ReceivedFileError):
    """A decision refused because it takes other changes along: *ids*, which have to be named with it; none
    where only the message can say which may be meant."""

    def __init__(self, message: str, ids: list[str]):
        super().__init__(message)
        self.ids = ids


def announcing(broadcast: Callable[[dict], Awaitable[None]]) -> Callable[[dict], Awaitable[None]]:
    """*broadcast*, which after any revision also tells the page to read the review again."""
    async def tell(message: dict) -> None:
        await broadcast(message)
        if message["type"] == "native-revision":
            await broadcast({"type": "native-review", "alias": message["alias"], "revision": message["revision"]})
    return tell


async def _worked(child: Callable[[dict], Awaitable[dict]], job: dict) -> dict:
    answer = await child(job)
    if "refused" in answer:
        raise ReceivedFileError(str(answer["refused"]))
    if "result" not in answer:
        raise Failed(f"the file's review failed: {answer.get('failed', 'no answer')}")
    return answer["result"]


async def _rewritten(child: Callable[[dict], Awaitable[dict]], do: str, data: bytes, **job: Any) -> tuple[bytes, list[str]]:
    """The Hangul file *data* after the worker's job *do*, and its notes; a list travels by file."""
    with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
        file, out = Path(folder) / "file.hwpx", Path(folder) / "out.hwpx"
        file.write_bytes(data)
        for name, value in job.items():
            if isinstance(value, list):
                (Path(folder) / f"{name}.json").write_text(json.dumps(value), "utf-8")
                job[name] = str(Path(folder) / f"{name}.json")
        result = await _worked(child, {"do": do, "file": str(file), "out": str(out), **job})
        return out.read_bytes(), result["notes"]


async def display(child: Callable[[dict], Awaitable[dict]], data: bytes) -> bytes:
    """The Hangul file *data* as its editor is given it (hwpx_tracking.display), made in the worker; one
    without tracked changes is itself."""
    with zipfile.ZipFile(BytesIO(data)) as archive:
        if "Contents/header.xml" not in archive.namelist() or b"trackChange " not in archive.read("Contents/header.xml"):
            return data
    return (await _rewritten(child, "display", data))[0]


def _plain(line: str) -> tuple[str, str]:
    """The text of a paragraph from its line in read_document (an object is one U+FFFC), and the end of it
    that has one look and no object in it."""
    text, last, fresh = "", "", False
    for code, escaped, held, look, char in _TOKEN.findall(_STYLE.sub("", line, count=1) if line.startswith("[") else line):
        if look:
            fresh = True
        elif code or escaped or char:
            char = chr(int(code, 16)) if code else _ESCAPES.get(escaped, escaped) if escaped else char
            text, last, fresh = text + char, char if fresh else last + char, False
        else:
            field = re.match(r"field (?:\\.|[^\\])*?: ?(.*)", held, re.S)
            text, last, fresh = text + (_plain(field[1])[0] if field else _OBJECT), "", False
    return text, last


def _places(text: str, find: str) -> list[int]:
    """Where *find* starts in *text*, counted as the host counts nth."""
    return [match.start() for match in re.finditer(f"(?={re.escape(find)})", text)]


def _name(change: dict) -> str:
    """How a refusal names a listed change, a held proposal, or a mark without an id."""
    words = " to ".join(f"'{text[:40]}'" for text in (change.get("before"), change.get("after"), change.get("text")) if text)
    if change.get("held"):
        return f"{change['id']} ({words})"
    what = {"insert": "insertion", "delete": "deletion", "replace": "replacement", "move": "move"}.get(change["kind"], "format change")
    said = f"the {what}{f' of {words}' if words else ''}{f' by {author}' if (author := change['author']) else ''}"
    return f"{change['id']} ({said})" if "id" in change else f"{said}, which the editor does not list"


def _names(changes: list[dict]) -> str:
    more = f" and {len(changes) - NAMED} more" if len(changes) > NAMED else ""
    return "; ".join(map(_name, changes[:NAMED])) + more


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Review:
    """The review of *coordinator*'s file; *threads* gives the page's open threads, *owner* the name the
    owner's words are signed with."""

    def __init__(self, coordinator: Coordinator, threads: Callable[[], list] = list, owner: str = "Owner"):
        self.coordinator, self.threads, self.owner = coordinator, threads, owner
        self.path = coordinator.project_dir / ".html-mcp-web" / "proposals" / f"{alias_folder(coordinator.alias)}.json"
        # The review and the paragraphs last read, each by the sha256 of its file: the host takes seconds
        # to list a long one.
        self._listed: tuple[str, dict] | None = None
        self._lines_of: tuple[str, dict[str, str]] | None = None
        self._listing = asyncio.Lock()
        # One change to the held proposals at a time.
        self._turn = asyncio.Lock()

    # Reading

    async def list(self) -> dict:
        """{"revision", "sha256", "changes", "unnamed", "comments", "tracking"}: the tracked changes and the
        held proposals (id "p2", held), the changes the editor does not list, and the comments."""
        current = self.coordinator.revisions.current()
        return {"revision": current.number, "sha256": current.sha256, **await self._list(current)}

    async def _list(self, revision: Revision) -> dict:
        async with self._listing:
            if self._listed is None or self._listed[0] != revision.sha256:
                self._listed = revision.sha256, await self._read_review(self.coordinator.revisions.bytes(revision.number))
            listed = self._listed[1]
        held = self._held()["proposals"]
        if held:
            lines = await self._lines(revision)
            listed = {**listed, "changes": [*listed["changes"], *(self._told(one, self._place(one, lines)) for one in held)]}
        return listed

    def _host(self) -> Any:
        if self.coordinator.host is None:
            raise Failed("the editors are not installed here, so the file's review cannot be read")
        return self.coordinator.host

    async def _asked(self, data: bytes, ask: Callable[[Any, Path], Awaitable[Any]]) -> Any:
        """The answer of the host to *ask* about the file *data*."""
        host, fmt = self._host(), self.coordinator.fmt
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            file = Path(folder) / f"file.{fmt}"
            file.write_bytes(await self.coordinator.shown(data))
            return await ask(host, file)

    async def _read_review(self, data: bytes) -> dict:
        fmt = self.coordinator.fmt
        listed = await self._asked(data, lambda host, file: host.review(file, fmt))
        with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
            file = Path(folder) / f"file.{fmt}"
            file.write_bytes(data)
            own = await _worked(self.coordinator.child, {"do": "tracking", "file": str(file), "format": fmt,
                                                         "every": not listed["changes"]})
        if fmt == "hwpx":
            listed["changes"] = [{
                # One whose number is none has an id that names it and decides nothing.
                "id": f"k{change['id']}" if change["id"] >= 0 else f"x{index}",
                "kind": change["kind"] if change["kind"] != "other" else "format", "author": change["author"],
                "date": change["date"], "block": change["block"], "before": "" if change["kind"] == "insert" else change["text"],
                "after": change["text"] if change["kind"] == "insert" else "", "decidable": change["decidable"],
            } for index, change in enumerate(own["changes"])]
        return {"changes": listed["changes"], "unnamed": own.get("unnamed", []), "comments": listed["comments"],
                "tracking": listed["tracking"]}

    async def _lines(self, revision: Revision) -> dict[str, str]:
        if self._lines_of is None or self._lines_of[0] != revision.sha256:
            self._lines_of = revision.sha256, await self._read(self.coordinator.revisions.bytes(revision.number))
        return self._lines_of[1]

    async def _read(self, data: bytes) -> dict[str, str]:
        """Each paragraph of the file *data* as read_document gives it, by its ref."""
        text = (await self._asked(data, lambda host, file: host.read(
            file, self.coordinator.fmt, None, None, limit=2**31)))["text"]
        return {ref: line.lstrip(" ") for ref, mark, line in (line.partition(" ¶") for line in text.split("\n")) if mark}

    # What the agent and the owner write

    async def edit(self, revision: int, ops: list[dict], sha256: str | None = None, owner: str | None = None) -> dict:
        """The agent's batch, a Hangul file's proposals held; or comments in the name of *owner*."""
        names = [op.get("op") for op in ops]
        if "decide_changes" in names:
            raise ReceivedFileError("the owner decides changes, on the page; nothing was written")
        if owner is not None:
            if any(name not in COMMENTS for name in names):
                raise ReceivedFileError("only comments are written in the owner's name; nothing was written")
            return await self.coordinator.agent_edit(revision, ops, sha256, author=owner, by="owner")
        if self.coordinator.fmt == "hwpx" and any(name in PROPOSALS for name in names if isinstance(name, str)):
            if any(not isinstance(name, str) or name not in PROPOSALS for name in names):
                raise ReceivedFileError("proposals for a Hangul file wait beside it until the owner decides, so they go in "
                                        "a batch of their own; nothing was written")
            return await self._propose(revision, ops, sha256)
        return await self.coordinator.agent_edit(revision, ops, sha256)

    async def _propose(self, revision: int, ops: list[dict], sha256: str | None) -> dict:
        async with self._turn:
            current = self.coordinator.fresh(revision, sha256)
            lines, state = await self._lines(current), self._held()
            made = [self._proposal(f"op {number} ({op['op']} {op.get('block')})", f"p{state['next'] + number - 1}", op, lines)
                    for number, op in enumerate(ops, 1)]
            # Tried on the file now, so that the owner is not asked about one that cannot be made.
            await self._tried(current, made, lines)
            state["proposals"] += made
            state["next"] += len(made)
            await self._keep(state)
        return {"revision": current.number, "sha256": current.sha256, "batch": None, "changed": [],
                "proposed": [one["id"] for one in made],
                "notes": ["held beside the file until the owner accepts them; the file is as it was"]}

    @staticmethod
    def _proposal(where: str, id: str, op: dict, lines: dict[str, str]) -> dict:
        def refuse(why: str) -> NoReturn:
            raise ReceivedFileError(f"{where}: {why}; nothing was proposed")

        needed, more = PROPOSALS[op["op"]]
        for field in op:
            if field not in ("op", *needed, *more):
                refuse(f"it takes no {str(field)[:40]!r}")
        for field in needed:
            if field not in op:
                refuse(f"it needs {field}")
        for field in ("block", "find", "with", "text"):
            if field in op and (not isinstance(op[field], str) or re.search(r"[\r\n]", op[field])
                                or not op[field] and field != "with"):
                refuse(f"{field} must be text without a line break")
        nth = op.get("nth", 1)
        if isinstance(nth, bool) or not isinstance(nth, int) or nth < 1:
            refuse("nth must be a number from 1")
        quote = lines.get(op["block"])
        if quote is None:
            refuse(f"the file has no paragraph {op['block'][:40]}")
        text, last = _plain(quote)
        if op["op"] == "propose_insert":
            old, new = "", op["text"]
            if text and not last:
                refuse("the paragraph ends in an object, after which no words can be proposed")
        else:
            old, new = op.get("find", text), op.get("with", "")
            if "find" not in op and (not text or _OBJECT in text):
                refuse("the paragraph holds an object; name the words to delete with find" if text else "the paragraph has no words")
            if len(_places(text, old)) < nth:
                refuse(f"{old[:80]!r} is not in the block{f' {nth} times' if nth > 1 else ''}")
            if old == new:
                refuse("it changes nothing")
        twins = [ref for ref, line in lines.items() if line == quote]
        return {"id": id, "block": op["block"], "old": old, "new": new, "nth": nth, "quote": quote,
                "twin": [twins.index(op["block"]), len(twins)], "author": "Agent", "date": _now()}

    async def _tried(self, current: Revision, made: list[dict], lines: dict[str, str]) -> None:
        data = self.coordinator.revisions.bytes(current.number)

        async def tried(some: list[dict]) -> None:
            with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
                await self.coordinator.edited(Path(folder), data, self._ops(some, lines), "Agent")

        try:
            await tried(made)
        except ReceivedFileError as error:
            # Which one it was, when one by itself is refused; each is tried only now.
            for number, one in enumerate(made, 1):
                try:
                    await tried([one])
                except ReceivedFileError as alone:
                    raise ReceivedFileError(f"op {number} ({one['block']}): {_why(alone)}; nothing was proposed") from None
            raise ReceivedFileError(f"{_why(error)}; nothing was proposed") from None

    # The proposals held beside a Hangul file

    def _held(self) -> dict:
        """{"imported", "next", "proposals"}; none for another file that had the name."""
        imported = list(self.coordinator.imported)
        try:
            state = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            state = {}
        return state if state.get("imported") == imported else {"imported": imported, "next": 1, "proposals": []}

    async def _keep(self, state: dict) -> None:
        def write() -> None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_atomically(self.path, json.dumps(state, ensure_ascii=False, indent=1).encode("utf-8"))

        await asyncio.get_running_loop().run_in_executor(None, write)
        await self.coordinator.broadcast({"type": "native-review", "alias": self.coordinator.alias,
                                          "revision": self.coordinator.revisions.current().number})

    @staticmethod
    def _place(one: dict, lines: dict[str, str]) -> str | None:
        """The ref of the proposal's paragraph now, or None once it reads otherwise or cannot be told apart."""
        place, count = one["twin"]
        twins = [ref for ref, line in lines.items() if line == one["quote"]]
        return twins[place] if len(twins) == count else None

    @staticmethod
    def _told(one: dict, block: str | None) -> dict:
        """The proposal as the list gives it."""
        return {"id": one["id"], "held": True, "kind": "replace" if one["old"] and one["new"] else "delete" if one["old"] else "insert",
                "author": one["author"], "date": one["date"], "block": block, "before": one["old"], "after": one["new"],
                "decidable": block is not None}

    def _ops(self, some: list[dict], lines: dict[str, str]) -> list[dict]:
        """The host's operations that make the proposals *some*: in each paragraph from its end, so that none
        moves the words of another."""
        blocks: dict[str, list[dict]] = {}
        for one in some:
            ref = self._place(one, lines)
            if ref is None:
                raise ReceivedFileError(f"{_name(self._told(one, None))}: its paragraph changed since it was proposed; "
                                        "nothing was written")
            blocks.setdefault(ref, []).append(one)
        ops = []
        for ref, ones in blocks.items():
            text, last = _plain(lines[ref])
            added = "".join(one["new"] for one in ones if not one["old"])
            if added and text:
                ops.append({"op": "replace_text", "block": ref, "find": last, "with": last + added, "nth": len(_places(text, last))})
            elif added:
                ops.append({"op": "set_text", "block": ref, "text": added})
            cuts = sorted(((_places(text, one["old"])[one["nth"] - 1], one) for one in ones if one["old"]),
                          key=lambda cut: cut[0], reverse=True)
            for (later, above), (start, below) in zip(cuts, cuts[1:]):
                if start + len(below["old"]) > later:
                    raise ReceivedFileError(f"{_name(self._told(below, ref))} and {_name(self._told(above, ref))} are on the "
                                            "same words; decide one of them first; nothing was written")
            ops += [{"op": "replace_text", "block": ref, "find": one["old"], "with": one["new"], "nth": one["nth"]} for _, one in cuts]
        return ops

    def _moved(self, rest: list[dict], before: dict[str, str], after: dict[str, str]) -> list[dict]:
        """The proposals *rest* once others were made, which leave every ref as it was: one in a paragraph
        they changed stands on the paragraph as it reads now, if its own words are as many there."""
        out = []
        for one in rest:
            ref = self._place(one, before)
            quote = after.get(ref) if ref is not None else None
            if quote is not None:
                was, now = (_places(_plain(line)[0], one["old"]) if one["old"] else [] for line in (one["quote"], quote))
                if len(was) == len(now):
                    twins = [other for other, line in after.items() if line == quote]
                    one = {**one, "quote": quote, "twin": [twins.index(ref), len(twins)]}
            out.append(one)
        return out

    # The owner's decisions

    async def decide(self, revision: int, ids: list[str] | str, accept: bool, sha256: str | None = None) -> dict:
        """Accept or reject the changes *ids*, or "all", as listed at *revision*: all of them or none."""
        self._host()
        async with self._turn:
            current = self.coordinator.fresh(revision, sha256)
            whole = ids == "all"
            if whole:
                ids = self._all(await self._list(current), accept)
            ids = list(dict.fromkeys(ids))
            if self.coordinator.fmt == "docx":
                return await self._decide_word(current, ids, accept, whole)
            return await self._decide_hangul(current, ids, accept)

    @staticmethod
    def _all(listed: dict, accept: bool) -> list[str]:
        """Every change's id; a refusal when one of them cannot be decided, or has none."""
        changes = listed["changes"]
        stuck = [change for change in changes if not change["decidable"] and (accept or not change.get("held"))]
        stuck += listed["unnamed"]
        if stuck:
            held = "; the paragraph of a proposal changed since it was made" if any(one.get("held") for one in stuck) else ""
            raise ReceivedFileError(
                f"{len(stuck)} of the {len(changes) + len(listed['unnamed'])} changes cannot be {_done(accept)} here, so none was: "
                f"{_names(stuck)}{held}; decide the others by themselves")
        if not changes:
            raise ReceivedFileError("the file has no tracked changes; nothing was written")
        return [change["id"] for change in changes]

    async def _decide_word(self, current: Revision, ids: list[str], accept: bool, whole: bool) -> dict:
        # "all" goes to the host as such: it then also refuses a file in which a mark is left.
        op = {"op": "decide_changes", "changes": "all" if whole else ids, "accept": accept}

        async def decided(work: Path, then: bytes) -> tuple[bytes, list[str], list[str]]:
            return await self.coordinator.edited(work, then, [op], "Agent")

        try:
            return await self.coordinator.batch(current.number, current.sha256, _timed(decided), "owner")
        except HostRefused as refused:
            why = _OP.sub("", str(refused), count=1)
            first = re.search(r"decide ((?:k\d+, )*k\d+) first, or name all of them together", why)
            together = first[1].split(", ") if first else []
            if not together and re.search("goes with another change|other changes would be decided along", why):
                changes = (await self._list(current))["changes"]
                rows = {_row(change["block"]) for change in changes if change["id"] in ids and change["block"]}
                beside = [change["id"] for change in changes if change["id"] not in ids and change["block"] and _row(change["block"]) in rows]
                why += f" (beside it: {', '.join(beside[:NAMED])})" if beside else ""
            raise Together(f"{why}; nothing was written", together) from None
        except ReceivedFileError as refused:
            if accept or len(ids) < 2 or "changed a field" not in str(refused):
                raise
            # Joined paragraphs can carry a field back, which a save does not write; one by one from the
            # end, many such changes leave the paragraphs beside them alone.
            raise ReceivedFileError(f"{refused}; rejected one at a time, from the last to the first, they may go through") from None

    async def _decide_hangul(self, current: Revision, ids: list[str], accept: bool) -> dict:
        changes = {change["id"]: change for change in (await self._list(current))["changes"]}
        for id in ids:
            if id not in changes:
                raise ReceivedFileError(f"there is no change {id[:20]} in this file; nothing was written")
        stuck = [changes[id] for id in ids if not changes[id]["decidable"] and not changes[id].get("held")]
        if stuck:
            raise ReceivedFileError(f"{_names(stuck)} cannot be {_done(accept)} here, only in Hangul; nothing was written")
        state = self._held()
        held = [one for one in state["proposals"] if one["id"] in ids]
        rest = [one for one in state["proposals"] if one["id"] not in ids]
        own = [changes[id] for id in ids if not changes[id].get("held")]
        lines = await self._lines(current) if held and accept else {}
        ops = self._ops(held, lines) if accept else []

        async def decided(work: Path, then: bytes) -> tuple[bytes, list[str], list[str]]:
            nonlocal rest
            data, blocks, notes = then, [], []
            if ops:
                data, blocks, notes = await self.coordinator.edited(work, then, ops, "Agent")
                if rest:
                    rest = self._moved(rest, lines, await self._read(data))
            if own:
                data, more = await _rewritten(self.coordinator.child, "decide", data,
                                              ids=[int(change["id"][1:]) for change in own], accept=accept)
                blocks, notes = [*blocks, *(change["block"] for change in own)], [*notes, *more]
            return data, list(dict.fromkeys(blocks)), notes

        answer = {"revision": current.number, "sha256": current.sha256, "batch": None, "changed": [], "notes": []}
        if ops or own:
            try:
                answer = await self.coordinator.batch(current.number, current.sha256, _timed(decided), "owner")
            except ReceivedFileError as refused:
                beside = [change["id"] for change in changes.values() if change["id"] not in ids and not change.get("held")
                          and change["block"] in {one["block"] for one in own}]
                if "another tracked change stands in the words" not in str(refused) or not beside:
                    raise
                raise Together(f"{refused} (in the same paragraph: {', '.join(beside[:NAMED])})", []) from None
        if held:
            # After the revision: a crash between the two leaves a proposal whose paragraph has changed.
            await self._keep({**state, "proposals": rest})
        return answer

    # The copy for sending

    async def send_copy(self, threads: bool, proposals: bool) -> tuple[bytes, list[tuple[str, str]]]:
        """The current file with the page's open threads as comments in it and the held proposals as tracked
        changes, as chosen; and what it leaves out: (the thread's or proposal's id, why)."""
        current = self.coordinator.revisions.current()
        data = self.coordinator.revisions.bytes(current.number)
        left: list[tuple[str, str]] = []
        # The threads first: no memo is written into a paragraph that holds struck-out words.
        if threads:
            data = await self._with_threads(data, await self._lines(current), left)
        if proposals and (held := self._held()["proposals"]):
            lines, jobs = await self._lines(current), []
            for one in held:
                block = re.match(r"[bt](\d+)", self._place(one, lines) or "")
                if block is None:
                    left.append((one["id"], "its paragraph changed since it was proposed" if self._place(one, lines) is None
                                 else "it is in a header or a footer"))
                else:
                    jobs.append((one["id"], {"block": int(block[1]), "old": one["old"], "new": one["new"]}))

            async def proposed(data: bytes, edits: list[dict]) -> bytes:
                return (await _rewritten(self.coordinator.child, "propose", data, edits=edits, author="Agent"))[0]

            data = await self._applied(data, jobs, proposed, left)
        return data, left

    async def _applied(self, data: bytes, jobs: list[tuple[str, dict]], apply: Callable[[bytes, list[dict]], Awaitable[bytes]],
                       left: list[tuple[str, str]]) -> bytes:
        """*data* with every job that can be applied; the others go to *left*, each by its id."""
        while jobs:
            some, jobs = jobs[:MOST_OPS], jobs[MOST_OPS:]
            try:
                data = await apply(data, [job for _, job in some])
            except ReceivedFileError as refused:
                named = _OP.match(str(refused)) if isinstance(refused, HostRefused) else None
                if len(some) == 1 or named:
                    left.append((some.pop(int(named[1]) - 1 if named else 0)[0], _why(refused)))
                    jobs = [*some, *jobs]
                else:
                    half = len(some) // 2
                    data = await self._applied(data, some[:half], apply, left)
                    data = await self._applied(data, some[half:], apply, left)
        return data

    async def _with_threads(self, data: bytes, lines: dict[str, str], left: list[tuple[str, str]]) -> bytes:
        said: dict[str, list[tuple[str, str]]] = {}
        roots: dict[str, dict] = {}
        # No memo is written into a Hangul paragraph that holds tracked changes.
        closed = {change["block"] for change in (await self.list())["changes"] if not change.get("held")
                  and str(change["block"]).startswith("b")} if self.coordinator.fmt == "hwpx" else set()
        for thread in self.threads():
            op = await self._anchored(thread.anchor, data, lines)
            if op is None or op["block"] in closed:
                left.append((thread.id, "its place is not found in the file" if op is None
                             else "its paragraph holds tracked changes"))
                continue
            entries = [((entry.account or self.owner) if entry.author == "human" else "Agent", " ".join(entry.text.split()))
                       for entry in thread.thread if not entry.applied and not entry.rejected]
            said[thread.id] = [entry for entry in entries if entry[1]]
            if said[thread.id]:
                roots[thread.id] = {**op, "text": said[thread.id][0][1]}

        def by(author: str) -> Callable[[bytes, list[dict]], Awaitable[bytes]]:
            async def written(data: bytes, ops: list[dict]) -> bytes:
                with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
                    return (await self.coordinator.edited(Path(folder), data, ops, author))[0]
            return written

        for author in dict.fromkeys(said[id][0][0] for id in roots):
            data = await self._applied(data, [(id, op) for id, op in roots.items() if said[id][0][0] == author], by(author), left)
        gone = {id for id, _ in left}
        # A comment gets its number once it is in the file, and the numbers move with every answer.
        waiting = {id: said[id][1:] for id in roots if id not in gone and len(said[id]) > 1}
        while waiting:
            comments = (await self._asked(data, lambda host, file: host.review(file, self.coordinator.fmt)))["comments"]
            author, jobs, taken = next(iter(waiting.values()))[0][0], [], set()
            for id, rest in list(waiting.items()):
                root = next((comment["id"] for comment in comments if comment["id"] not in taken and comment["block"] == roots[id]["block"]
                             and (comment["author"], comment["text"], comment["quote"]) == (*said[id][0], roots[id]["find"])), None)
                if root is None:
                    left.append((id, "its answers could not be put into the file"))
                    del waiting[id]
                    continue
                taken.add(root)
                if rest[0][0] == author:
                    jobs.append((id, {"op": "reply_in_file", "comment": root, "text": rest[0][1]}))
                    waiting[id] = rest[1:]
                    if not waiting[id]:
                        del waiting[id]
            data = await self._applied(data, jobs, by(author), left)
        return data

    async def _anchored(self, anchor: Any, data: bytes, lines: dict[str, str]) -> dict | None:
        """The comment_in_file operation, without its text, for a thread on words of the file; one that runs
        over several paragraphs goes to its words in the first."""
        parts = [part for part in getattr(anchor, "quote", "").split("\n") if part.strip()]
        if anchor.kind != "text" or not parts:
            return None
        words = re.compile(r"\s+".join(map(re.escape, parts[0].split())))
        texts = {ref: _plain(line)[0] for ref, line in lines.items()}
        found = [(ref, match) for ref, text in texts.items() for match in words.finditer(text)]
        if len(parts) > 1 or len(found) != 1:
            at = await self._asked(data, lambda host, file: host.locate(
                file, self.coordinator.fmt, anchor.quote, anchor.prefix, anchor.suffix))
            start = re.compile(r"\s*").match(texts.get(at["ref"], ""), at["offset"]) if at else None
            match = words.match(texts[at["ref"]], start.end()) if start else None
            if match is None:
                return None
            found = [(at["ref"], match)]
        ref, match = found[0]
        return {"op": "comment_in_file", "block": ref, "find": match[0],
                "nth": _places(texts[ref], match[0]).index(match.start()) + 1}


def _done(accept: bool) -> str:
    return "accepted" if accept else "rejected"


def _row(block: str) -> str:
    """The table row a cell's ref is in, or the ref."""
    return re.sub(r"\.c\d+.*", "", block)


def _why(refused: ReceivedFileError) -> str:
    """A refusal's reason alone."""
    return re.sub(r"(; nothing was (saved|written))+$", "", _OP.sub("", str(refused), count=1))


def _timed(make: Callable) -> Callable:
    """*make*, whose failure (out of time, most likely) is said to have decided nothing: it comes before
    anything is written."""
    async def made(work: Path, then: bytes) -> tuple[bytes, list[str], list[str]]:
        try:
            return await make(work, then)
        except ReceivedFileError:
            raise
        except Exception as error:
            fewer = "; decide the changes one at a time or in smaller groups" if "took longer than" in str(error) else ""
            raise Failed(f"{error}; nothing was decided, and the file is as it was{fewer}") from error
    return made
