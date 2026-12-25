"""The review of a received file edited in place: its tracked changes, its comments, the agent's proposals
for a Hangul file, and the copy that carries the page's threads to someone else.

The owner decides changes; the agent proposes them. Word's tracked changes are read and decided by the
editors' host. Hangul's own are read and decided by received/hwpx_tracking.py in the worker, and as the
Hangul editor cannot write one, a proposal of the agent's for a Hangul file is held beside it, in
.html-mcp-web/proposals/<alias folder>.json, until the owner accepts it (an edit like any other) or
rejects it (nothing is written). A decision goes through the coordinator (session.py) as an agent batch
does: fenced by the revision the ids were read from, the open editor's typing saved first, everything
or nothing, one revision by the owner that Undo takes back.

A held proposal keeps where it was made ("anchors"): its paragraph as read_document gave it, and what stands
around that: in a table its row, its column and the row's other cells, elsewhere the paragraphs before and
after. It is made only where all of that agrees, wherever it stands by now; one whose place is in doubt can
be rejected alone. A decision on other proposals writes down anew where those left stand, before the older
place, which holds again once the decision is undone.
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
from html_mcp_web.received.package import ReceivedFileError, cut

#: What the owner writes through native/edit: comments in the file, in the owner's name.
COMMENTS = ("comment_in_file", "reply_in_file", "resolve_in_file", "delete_comment")
#: The proposals, each with the fields it must have and may have.
PROPOSALS = {"propose_replace": (("block", "find", "with"), ("nth",)), "propose_insert": (("block", "text"), ()),
             "propose_delete": (("block",), ("find", "nth"))}
#: How many changes a refusal names, and how many operations go to the host at once.
NAMED, MOST_OPS = 10, 200
#: How many characters beside a comment's words tell where they are.
NEAR = 8
_OBJECT = "\ufffc"
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "v": "\v", "f": "\f"}
_TOKEN = re.compile(
    r"(?P<nothing>\{(?:tracked changes|(?:deleted|inserted|moved away|moved here): ¶)\})"
    r"|(?P<open>\{(?:deleted|inserted|moved away|moved here|field (?:\\.|[^\\{}])*?): ?)"
    r"|(?P<object>\{(?:\\.|[^\\{}])*\})|(?P<close>\})"
    r"|\\u\{(?P<code>[0-9A-F]+)\}|\\(?P<escaped>.)|(?P<look>\*\*|\*|__)|(?P<char>.)", re.S)
_STYLE = re.compile(r"\[(?:\\.|[^\\\]])*\] ?")
_CELL = re.compile(r"(.*)\.r(\d+)\.c(\d+)\.([^.]+)")
#: Why a held proposal cannot be accepted.
_CHANGED = "its paragraph changed since it was proposed"
_DOUBT = "what stands beside its paragraph changed since it was proposed, so its place is in doubt"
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


async def _rewritten(child: Callable[[dict], Awaitable[dict]], do: str, data: bytes, fmt: str = "hwpx",
                     **job: Any) -> tuple[bytes, list[str]]:
    """The file *data* after the worker's job *do*, and its notes; a list travels by file."""
    with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
        file, out = Path(folder) / f"file.{fmt}", Path(folder) / f"out.{fmt}"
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
    """The text of a paragraph from its line in read_document (an object is one U+FFFC, struck-out words
    are among the others), and the end of it that has one look and no object in it."""
    text, last, fresh = "", "", False
    for token in _TOKEN.finditer(_STYLE.sub("", line, count=1) if line.startswith("[") else line):
        kind, said = token.lastgroup, token[token.lastgroup]
        if kind == "nothing":
            continue
        if kind == "look":
            fresh = True
        elif kind in ("open", "close", "object"):
            text, last, fresh = text + (_OBJECT if kind == "object" else ""), "", False
        else:
            char = chr(int(said, 16)) if kind == "code" else _ESCAPES.get(said, said) if kind == "escaped" else said
            text, last, fresh = text + char, char if fresh else last + char, False
    return text, last


def _places(text: str, find: str) -> list[int]:
    """Where *find* starts in *text*, counted as the host counts nth."""
    return [match.start() for match in re.finditer(f"(?={re.escape(find)})", text)]


def _name(change: dict) -> str:
    """How a refusal names a listed change, a held proposal, or a mark without an id."""
    words = " to ".join(f"'{cut(text, 40)}'" for text in (change.get("before"), change.get("after"), change.get("text")) if text)
    why = f", {change['why']}" if change.get("why") else ""
    if change.get("held"):
        return f"{change['id']} ({words}{why})"
    what = {"insert": "insertion", "delete": "deletion", "replace": "replacement", "move": "move"}.get(change["kind"], "format change")
    said = f"the {what}{f' of {words}' if words else ''}{f' by {author}' if (author := change['author']) else ''}{why}"
    return f"{change['id']} ({said})" if "id" in change else f"{said}, which the editor does not list"


def _names(changes: list[dict]) -> str:
    more = f" and {len(changes) - NAMED} more" if len(changes) > NAMED else ""
    return "; ".join(map(_name, changes[:NAMED])) + more


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Paragraphs:
    """The paragraphs of a file, *lines* as read_document gives them by their refs, and what stands around each."""

    def __init__(self, lines: dict[str, str]):
        self.lines = lines
        self._alike: dict[str, list[str]] = {}
        self._stories: dict[str, list[str]] = {}
        self._rows: dict[tuple[str, str], list[list]] = {}
        self._at: dict[str, int] = {}
        tables: dict[str, int] = {}
        for ref, line in lines.items():
            self._alike.setdefault(line, []).append(ref)
            story = self._stories.setdefault(_story(ref), [])
            self._at[ref] = len(story)
            story.append(line)
            if cell := _CELL.fullmatch(ref):
                table, row, col, own = cell.groups()
                tables.setdefault(table, len(tables))
                self._rows.setdefault((table, row), []).append([col, own, line])
        self._tables = tables

    def around(self, ref: str) -> list:
        if cell := _CELL.fullmatch(ref):
            table, row, col, own = cell.groups()
            return ["cell", self._tables[table], row, col, own,
                    [one for one in self._rows[table, row] if one[:2] != [col, own]]]
        story, at = self._stories[_story(ref)], self._at[ref]
        return ["text", _story(ref), story[at - 1] if at else None, story[at + 1] if at + 1 < len(story) else None]

    def anchor(self, ref: str, nth: int) -> dict:
        """Where a proposal for the paragraph *ref* stands, on the *nth* place of its words there."""
        line, around = self.lines[ref], self.around(ref)
        return {"block": ref, "quote": line, "around": around, "nth": nth, "alike": len(self._same(line, around))}

    def _same(self, line: str, around: list) -> list[str]:
        return [ref for ref in self._alike.get(line, ()) if self.around(ref) == around]

    def place(self, one: dict) -> tuple[str, int] | None:
        """The paragraph the proposal *one* is for as they are now, and which of its places there; None when
        that is in doubt."""
        for anchor in one["anchors"]:
            same = self._same(anchor["quote"], anchor["around"])
            # Of several that nothing tells apart, only the one that never moved.
            if len(same) == anchor["alike"] and (len(same) == 1 or anchor["block"] in same):
                return anchor["block"] if len(same) > 1 else same[0], anchor["nth"]
        return None

    def told(self, one: dict) -> dict:
        """The proposal *one* as the list gives it."""
        place = self.place(one)
        why = {} if place else {"why": _CHANGED if one["anchors"][0]["quote"] not in self._alike else _DOUBT}
        return {"id": one["id"], "held": True, "kind": "replace" if one["old"] and one["new"] else "delete" if one["old"] else "insert",
                "author": one["author"], "date": one["date"], "block": place[0] if place else None, "before": one["old"],
                "after": one["new"], "decidable": place is not None, **why}


def _story(ref: str) -> str:
    """The header or footer *ref* is in, or "" for the text."""
    return found[0] if (found := re.match(r"[hf]\d+", ref)) else ""


def allowed(ops: list[dict]) -> None:
    """Refuse what no batch of the agent's may hold, whatever the file."""
    for number, op in enumerate(ops, 1):
        if own := next((field for field in ("author", "replies") if field in op), None):
            raise ReceivedFileError(f"op {number} ({op.get('op')}): it takes no '{own}', as whoever asks is its author; "
                                    "nothing was written")
    if any(op.get("op") == "decide_changes" for op in ops):
        raise ReceivedFileError("the owner decides changes, on the page; nothing was written")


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
            now = _Paragraphs(await self._lines(revision))
            listed = {**listed, "changes": [*listed["changes"], *map(now.told, held)]}
        return listed

    def _not_a_deck(self, what: str) -> None:
        if self.coordinator.fmt == "pptx":
            raise ReceivedFileError(f"{what}; nothing was written")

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
        if fmt == "pptx":
            return {**listed, "unnamed": []}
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
        allowed(ops)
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

    async def not_theirs(self, revision: int, ops: list[dict], sha256: str | None, name: str) -> bool:
        """Whether *ops* delete a comment that is not by *name* alone, its answers included."""
        gone = {str(op.get("comment")) for op in ops if op.get("op") == "delete_comment"}
        if not gone:
            return False
        comments = (await self._list(self.coordinator.fresh(revision, sha256)))["comments"]
        theirs = {one["id"] for comment in comments for one in (comment, *comment["replies"])
                  if all(said["author"] == name for said in ((comment, *comment["replies"]) if one is comment else (one,)))}
        return not gone <= theirs

    async def _propose(self, revision: int, ops: list[dict], sha256: str | None) -> dict:
        async with self._turn:
            current = self.coordinator.fresh(revision, sha256)
            lines, state = _Paragraphs(await self._lines(current)), self._held()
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
    def _proposal(where: str, id: str, op: dict, now: _Paragraphs) -> dict:
        def refuse(why: str) -> NoReturn:
            raise ReceivedFileError(f"{where}: {why}; nothing was proposed")

        needed, more = PROPOSALS[op["op"]]
        for field in op:
            if field not in ("op", *needed, *more):
                refuse(f"it takes no {cut(str(field), 40)!r}")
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
        quote = now.lines.get(op["block"])
        if quote is None:
            refuse(f"the file has no paragraph {cut(op['block'], 40)}")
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
                refuse(f"{cut(old, 80)!r} is not in the block{f' {nth} times' if nth > 1 else ''}")
            if old == new:
                refuse("it changes nothing")
        return {"id": id, "old": old, "new": new, "anchors": [now.anchor(op["block"], nth)], "author": "Agent", "date": _now()}

    async def _tried(self, current: Revision, made: list[dict], lines: _Paragraphs) -> None:
        data = self.coordinator.revisions.bytes(current.number)

        async def tried(some: list[dict]) -> None:
            with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
                await self.coordinator.edited(Path(folder), data, self._ops(some, lines)[0], "Agent")

        try:
            await tried(made)
        except ReceivedFileError as error:
            # Which one it was, when one by itself is refused; each is tried only now.
            for number, one in enumerate(made, 1):
                try:
                    await tried([one])
                except ReceivedFileError as alone:
                    raise ReceivedFileError(f"op {number} ({one['anchors'][0]['block']}): {_why(alone)}; nothing was proposed") from None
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
    def _ops(some: list[dict], now: _Paragraphs) -> tuple[list[dict], dict[str, list[tuple[int, str, str]]]]:
        """The host's operations that make the proposals *some*, in each paragraph from its end, so that none
        moves the words of another; and what they do to each paragraph: (where, the old words, the new)."""
        blocks: dict[str, list[tuple[dict, int]]] = {}
        for one in some:
            place = now.place(one)
            if place is None:
                raise ReceivedFileError(f"{_name(now.told(one))} cannot be accepted; nothing was written")
            blocks.setdefault(place[0], []).append((one, place[1]))
        ops, made = [], {}
        for ref, ones in blocks.items():
            text, last = _plain(now.lines[ref])
            added = "".join(one["new"] for one, _ in ones if not one["old"])
            if added and text:
                ops.append({"op": "replace_text", "block": ref, "find": last, "with": last + added, "nth": len(_places(text, last))})
            elif added:
                ops.append({"op": "set_text", "block": ref, "text": added})
            cuts = sorted(((_places(text, one["old"])[nth - 1], one, nth) for one, nth in ones if one["old"]),
                          key=lambda found: found[0], reverse=True)
            for (later, above, _), (start, below, _) in zip(cuts, cuts[1:]):
                if start + len(below["old"]) > later:
                    raise ReceivedFileError(f"{_name(now.told(below))} and {_name(now.told(above))} are on the "
                                            "same words; decide one of them first; nothing was written")
            ops += [{"op": "replace_text", "block": ref, "find": one["old"], "with": one["new"], "nth": nth} for _, one, nth in cuts]
            made[ref] = [(len(text), "", added), *((start, one["old"], one["new"]) for start, one, _ in cuts)]
        return ops, made

    @staticmethod
    def _moved(rest: list[dict], before: _Paragraphs, after: _Paragraphs, made: dict[str, list[tuple[int, str, str]]]) -> list[dict]:
        """The proposals *rest* once others were decided, which *made* that of the paragraphs: each that stood
        for sure and whose words are still there with where it stands now put first."""
        if before.lines.keys() != after.lines.keys():
            return rest  # paragraphs came or went: what was around it tells, or it is in doubt
        out = []
        for one in rest:
            if (place := before.place(one)) is not None:
                ref, nth = place
                was, now = (_plain(lines.lines[ref])[0] for lines in (before, after))
                edits = made.get(ref, [])
                if one["old"]:
                    start = _places(was, one["old"])[nth - 1]
                    moved = start + sum(len(new) - len(old) for at, old, new in edits if at < start)
                    meant = was
                    for at, old, new in edits:  # from the paragraph's end
                        meant = meant[:at] + new + meant[at + len(old):]
                    found = _places(now, one["old"])
                    nth = found.index(moved) + 1 if meant == now and moved in found and not any(
                        at < start + len(one["old"]) and start < at + len(old) for at, old, _ in edits) else None
                anchor = after.anchor(ref, nth) if nth is not None else None
                if anchor is not None and anchor != one["anchors"][0]:
                    one = {**one, "anchors": [anchor, *one["anchors"]]}
            out.append(one)
        return out

    # The owner's decisions

    async def decide(self, revision: int, ids: list[str] | str, accept: bool, sha256: str | None = None) -> dict:
        """Accept or reject the changes *ids*, or "all", as listed at *revision*: all of them or none."""
        self._not_a_deck("a PowerPoint file has no tracked changes to decide")
        self._host()
        async with self._turn:
            current = self.coordinator.fresh(revision, sha256)
            whole, stay = ids == "all", []
            if whole:
                ids, stay = self._all(await self._list(current), accept)
            ids = list(dict.fromkeys(ids))
            if self.coordinator.fmt == "docx":
                answer = await self._decide_word(current, ids, accept, whole and not stay)
            else:
                answer = await self._decide_hangul(current, ids, accept)
            if stay:
                answer = {**answer, "stayed": len(stay), "notes": [*answer["notes"], f"{len(stay)} stayed, which cannot be "
                                                                   f"{_done(accept)} here: {_names(stay)}"]}
            return answer

    @staticmethod
    def _all(listed: dict, accept: bool) -> tuple[list[str], list[dict]]:
        """The ids of the changes that can be decided, and the changes that stay."""
        changes = listed["changes"]
        can = [change for change in changes if change["decidable"] or change.get("held") and not accept]
        stay = [*(change for change in changes if change not in can), *listed["unnamed"]]
        if not can:
            raise ReceivedFileError(f"none of the {len(stay)} changes can be {_done(accept)} here: {_names(stay)}; nothing was written"
                                    if stay else "the file has no tracked changes; nothing was written")
        return [change["id"] for change in can], stay

    def _refuse_stuck(self, changes: list[dict], accept: bool) -> None:
        stuck = [change for change in changes if not change["decidable"] and not change.get("held")]
        if stuck:
            program = "Word" if self.coordinator.fmt == "docx" else "Hangul"
            raise ReceivedFileError(f"{_names(stuck)} cannot be {_done(accept)} here, only in {program}; nothing was written")

    async def _decide_word(self, current: Revision, ids: list[str], accept: bool, whole: bool) -> dict:
        if not whole:
            self._refuse_stuck([change for change in (await self._list(current))["changes"] if change["id"] in ids], accept)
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
        self._refuse_stuck([changes[id] for id in ids], accept)
        state = self._held()
        held = [one for one in state["proposals"] if one["id"] in ids]
        rest = [one for one in state["proposals"] if one["id"] not in ids]
        own = [changes[id] for id in ids if not changes[id].get("held")]
        lines = _Paragraphs(await self._lines(current) if held or rest else {})
        ops, made = self._ops(held, lines) if accept else ([], {})

        async def decided(work: Path, then: bytes) -> tuple[bytes, list[str], list[str]]:
            nonlocal rest
            data, blocks, notes = then, [], []
            if ops:
                data, blocks, notes = await self.coordinator.edited(work, then, ops, "Agent")
            if own:
                data, more = await _rewritten(self.coordinator.child, "decide", data,
                                              ids=[int(change["id"][1:]) for change in own], accept=accept)
                blocks, notes = [*blocks, *(change["block"] for change in own)], [*notes, *more]
            if rest:
                rest = self._moved(rest, lines, _Paragraphs(await self._read(data)), made)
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
        if rest != state["proposals"]:
            # After the revision: a crash between the two leaves a proposal whose paragraph has changed.
            await self._keep({**state, "proposals": rest})
        return answer

    # The copy for sending

    async def send_copy(self, threads: bool, answers: bool, proposals: bool) -> tuple[bytes, list[tuple[str, str]], list[str]]:
        """The current file without what its text no longer shows (received/sending.py), and with what the owner
        said in the page's open threads as comments in it, everybody's *answers* too, and the held proposals as
        tracked changes, as chosen; what it leaves out: (the thread's or proposal's id, why); and what stays in
        it unseen."""
        self._not_a_deck("a PowerPoint file takes no comments from this page; Export PPTX gives the file as it is")
        current = self.coordinator.revisions.current()
        data = self.coordinator.revisions.bytes(current.number)
        left: list[tuple[str, str]] = []
        # The threads first: no memo is written into a paragraph that holds struck-out words.
        if threads or answers:
            data = await self._with_threads(data, await self._lines(current), threads, answers, left)
        if proposals and (held := self._held()["proposals"]):
            now, jobs = _Paragraphs(await self._lines(current)), []
            for one in held:
                told = now.told(one)
                block = re.match(r"[bt](\d+)", told["block"] or "")
                if block is None:
                    left.append((one["id"], told.get("why", "it is in a header or a footer")))
                else:
                    jobs.append((one["id"], {"block": int(block[1]), "old": one["old"], "new": one["new"]}))

            async def proposed(data: bytes, edits: list[dict]) -> bytes:
                return (await _rewritten(self.coordinator.child, "propose", data, edits=edits, author="Agent"))[0]

            data = await self._applied(data, jobs, proposed, left)
        data, stays = await _rewritten(self.coordinator.child, "clean", data, self.coordinator.fmt)
        return data, left, stays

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

    async def _with_threads(self, data: bytes, lines: dict[str, str], own: bool, others: bool,
                            left: list[tuple[str, str]]) -> bytes:
        # No memo is written into a Hangul paragraph that holds tracked changes.
        closed = {change["block"] for change in (await self.list())["changes"] if not change.get("held")
                  and str(change["block"]).startswith("b")} if self.coordinator.fmt == "hwpx" else set()
        texts = {ref: _plain(line)[0] for ref, line in lines.items()}
        jobs = []
        for thread in self.threads():
            entries = [((entry.account or self.owner) if entry.author == "human" else "Agent", " ".join(entry.text.split()),
                        entry.author == "human" and entry.account in (None, self.owner))
                       for entry in thread.thread if not entry.applied and not entry.rejected]
            entries = [entry for entry in entries if entry[1]]
            chosen = [(author, text) for author, text, mine in entries if (own if mine else others)]
            if not chosen:
                continue
            if (entries[0][0], entries[0][1]) != chosen[0]:
                left.append((thread.id, "it was begun by somebody whose words were not chosen"))
                continue
            op = _anchored(thread.anchor, texts, lines)
            if op is None or op["block"] in closed:
                left.append((thread.id, "its place in the file is not certain" if op is None
                             else "its paragraph holds tracked changes"))
                continue
            (author, text), *more = chosen
            jobs.append((thread.id, {**op, "text": text, "author": author, **(
                {"replies": [{"author": by, "text": said} for by, said in more]} if more else {})}))

        async def written(data: bytes, ops: list[dict]) -> bytes:
            with tempfile.TemporaryDirectory(prefix="html_mcp_native_") as folder:
                return (await self.coordinator.edited(Path(folder), data, ops, "Agent"))[0]

        return await self._applied(data, jobs, written, left)


def _bare(text: str) -> str:
    return re.sub(rf"[\s{_OBJECT}]+", "", text)


def _agrees(wanted: str, inside: str, beyond: str) -> int | None:
    """How many characters of *wanted*, what a comment's words had on one side of them (nearest first), stand
    there in the file: *inside* the paragraph, or *beyond* it for words at its edge. None when they differ
    within the nearest NEAR."""
    there = inside or beyond
    if inside and not wanted:
        return None
    same = next((at for at, (a, b) in enumerate(zip(wanted, there)) if a != b), min(len(wanted), len(there)))
    return same if same >= min(NEAR, len(wanted), len(there)) else None


def _anchored(anchor: Any, texts: dict[str, str], lines: dict[str, str]) -> dict | None:
    """The comment_in_file operation, without its text, for a thread on words of the file whose paragraphs read
    *texts*; one that runs over several paragraphs goes to its words in the first. None unless the words
    around it say for certain which they are."""
    parts = [part for part in getattr(anchor, "quote", "").split("\n") if part.strip()]
    if anchor.kind != "text" or not parts:
        return None
    words = re.compile(r"\s+".join(map(re.escape, parts[0].split())))
    before, after = _bare(anchor.prefix)[::-1], _bare("".join(parts[1:]) + anchor.suffix)
    refs = list(texts)
    found = []
    for at, ref in enumerate(refs):
        for match in words.finditer(texts[ref]):
            sides = [_agrees(before, _bare(texts[ref][:match.start()])[::-1], _bare("".join(texts[one] for one in refs[max(0, at - 9):at]))[::-1]),
                     _agrees(after, _bare(texts[ref][match.end():]), _bare("".join(texts[one] for one in refs[at + 1:at + 10])))]
            found.append((ref, match, sides))
    # Both sides agree; or the words were edited beside it: one does at length, or the words are many and
    # nowhere else.
    sure = [one for one in found if None not in one[2]] or [one for one in found if max(side or 0 for side in one[2]) >= NEAR]
    if not sure and len(found) == 1 and len(_bare(parts[0])) >= 2 * NEAR:
        sure = found
    sure.sort(key=lambda one: sum(side or 0 for side in one[2]), reverse=True)
    if not sure or len(sure) > 1 and sum(side or 0 for side in sure[0][2]) - sum(side or 0 for side in sure[1][2]) < NEAR:
        return None
    ref, match, _ = sure[0]
    return {"op": "comment_in_file", "block": ref, "find": match[0], "nth": _places(texts[ref], match[0]).index(match.start()) + 1}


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
