"""What a context has read of the files a review tool's guide() lists, for the tool's Claude
Code hooks (guide_gate.py beside this file).

A context that calls guide() records the files its answer lists as unread, and a Read that
returned a whole file, or found it unchanged since doing so, takes it off. A listed file the
context has read whole stays read while its contents are as they were then, so guide() called
again asks only for files new to its list or changed since. The tool's tools but the open ones
are refused while guide() has not answered in this context or a listed file has not been read
in full. An edit the tool's hook waits for files too keeps them under a key of its own, edit:
and what the edit is to, which does not open the tool's tools, and counts what was read the
same way. The record is cleared whenever a context starts again (a new session, a resumed
one, a cleared one, or the summary a compaction leaves), since what was read before is no
longer in it. A subagent starts without its parent's context and has a record of its own. What
is checked is that the Read calls returned the whole files, not that they were understood.

The record is a JSON object in ~/.cache/<tool>/guide-read/<session>, or <session>-<agent> for
a subagent. Under "waits", each key is a project folder, or an edit:<...> key, and each value
the files it still waits for. Under "read", each listed file this context read whole maps to the
SHA-256 of its contents then.

Shared by the review tools' plugins. It is written in tex-mcp-web, and scripts/share_page.py
copies it to the others. A copy is never edited by hand. It needs only the standard library,
since the hooks run outside the tools' environments.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

EDIT = "edit:"
UNREAD = ("The required Read calls have not been recorded for these files in this context: "
          "{files}. Use Read without offset or limit for each file, and read its full contents "
          "before retrying this call.")



def patiently(action, *args, **kwargs):
    """Do *action*, again while Windows refuses it because another hook of this context has
    the record open for a moment, for up to two seconds."""
    for _ in range(40):
        try:
            return action(*args, **kwargs)
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(0.05)
    return action(*args, **kwargs)

class Gate:
    """The record of one tool, *name* as tex-mcp-web, whose projects are folders holding
    *config*, as .tex-mcp-web.yaml. *reminder* is what a context that starts in a project is
    told, *no_guide* why a tool is refused before guide() has answered, and *open_tools* the
    tools that need nothing read."""

    def __init__(self, name: str, config: str, reminder: str, no_guide: str, open_tools: tuple[str, ...]) -> None:
        self.config, self.reminder, self.no_guide, self.open_tools = config, reminder, no_guide, open_tools
        self.records = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / name / "guide-read"

    def project_of(self, start: Path) -> Path | None:
        for folder in (start, *start.parents):
            if (folder / self.config).is_file():
                return folder
        return None

    def record_of(self, event: dict) -> Path:
        agent = event.get("agent_id")
        return self.records / (event["session_id"] + (f"-{agent}" if agent else ""))

    def record(self, event: dict) -> dict:
        """This context's record. One of another shape counts as empty."""
        try:
            record = json.loads(patiently(self.record_of(event).read_text, encoding="utf-8"))
        except FileNotFoundError:
            record = None
        if isinstance(record, dict) and isinstance(record.get("waits"), dict) and isinstance(record.get("read"), dict):
            return record
        return {"waits": {}, "read": {}}

    def unread(self, event: dict) -> dict[str, list[str]]:
        """The files still to read, by key, for this context."""
        return self.record(event)["waits"]

    @staticmethod
    def contents(path: str) -> str | None:
        """The SHA-256 of the file at *path*, or None when it cannot be read."""
        try:
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            return None

    def to_read(self, record: dict, files: list[str]) -> list[str]:
        """Of *files*, those this context has not read whole as they now are."""
        paths = sorted(os.path.realpath(path) for path in files)
        return [path for path in paths if (now := self.contents(path)) is None or record["read"].get(path) != now]

    @contextlib.contextmanager
    def held(self, event: dict):
        """This context's record, held against the other hooks of the same context while one
        rewrites it. The Reads of one turn run their hooks at once: one hook read the record
        while another had just emptied it to write and failed, and others wrote back files
        already taken off, so a file read whole stayed unread."""
        record = self.record_of(event)
        record.parent.mkdir(parents=True, exist_ok=True)
        with open(record.with_name(record.name + ".lock"), "w") as lock:
            if os.name == "nt":
                import msvcrt

                # Waits for the lock, a second at a time, and gives up after ten.
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def keep(self, event: dict, record: dict) -> None:
        """Written whole and then put in place, so a hook reading without the lock never sees
        it half written."""
        path = self.record_of(event)
        written = path.with_name(f"{path.name}.{os.getpid()}")
        written.write_text(json.dumps(record), encoding="utf-8")
        patiently(os.replace, written, path)

    @staticmethod
    def response_text(event: dict) -> str:
        response = event.get("tool_response")
        blocks = response if isinstance(response, list) else [response]
        return "\n".join(block.get("text", "") if isinstance(block, dict) else str(block) for block in blocks)

    @staticmethod
    def deny(reason: str) -> None:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))

    def listed(self, event: dict, files: list[str], *keys: str) -> None:
        """Record *files*, which guide() listed to read, under each of *keys*, as unread but
        those this context read whole as they now are."""
        with self.held(event):
            record = self.record(event)
            for key in keys:
                record["waits"][key] = self.to_read(record, files)
            self.keep(event, record)

    def edit_unread(self, event: dict, key: str, files: list[Path]) -> list[str]:
        """The files an edit under edit:*key* still waits for: *files*, recorded the first
        time this context makes such an edit, less those it had read whole as they then were
        and those read in full since, of those there."""
        key = EDIT + key
        with self.held(event):
            record = self.record(event)
            if key not in record["waits"]:
                record["waits"][key] = self.to_read(record, [str(file) for file in files])
                self.keep(event, record)
        return [file for file in record["waits"][key] if Path(file).is_file()]

    def session_start(self, event: dict) -> None:
        self.record_of(event).unlink(missing_ok=True)
        if self.project_of(Path(event["cwd"])) is not None:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": self.reminder}}))

    def file_read(self, event: dict) -> None:
        """A Read counts when it returned the whole file: from its first line, every line,
        and every character, so a file cut at a line or a size limit does not.

        A Read without offset or limit counts too when Claude Code answers that the file is
        unchanged. It answers so, without the contents, when the same Read already returned
        the file in this context, as for a file read before guide() listed it.

        A listed file read so is kept with its contents' SHA-256, so a later list leaves it
        read while it stays as it was."""
        response = event.get("tool_response") or {}
        returned = response.get("file") or {}
        request = event.get("tool_input") or {}
        path = os.path.realpath(returned.get("filePath") or request.get("file_path", ""))
        if response.get("type") == "file_unchanged":
            if request.get("offset") is not None or request.get("limit") is not None:
                return
        else:
            try:
                whole = Path(path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return
            if not (returned.get("startLine") == 1 and returned.get("numLines") == returned.get("totalLines")
                    and len(returned.get("content") or "") >= len(whole.rstrip("\n"))):
                return
        with self.held(event):
            record = self.record(event)
            if any(path in files for files in record["waits"].values()):
                record["read"][path] = self.contents(path)
                record["waits"] = {key: [file for file in files if file != path] for key, files in record["waits"].items()}
                self.keep(event, record)

    def before_tool(self, event: dict) -> None:
        """One server serves one project, so what this context has read through guide(), for
        any project, is what the tool's tools need."""
        if event["tool_name"].rsplit("__", 1)[-1] in self.open_tools:
            return
        projects = {project: files for project, files in self.unread(event).items() if not project.startswith(EDIT)}
        files = sorted({file for listed in projects.values() for file in listed})
        if not projects:
            self.deny(self.no_guide)
        elif files:
            self.deny(UNREAD.format(files=", ".join(files)))

    def run(self, own: dict[str, Callable[[dict], None]]) -> None:
        """Run the hook the command line names on the event Claude Code gives: one of these,
        or one of *own*, the tool's."""
        hooks = {"session-start": self.session_start, "file-read": self.file_read, "before-tool": self.before_tool, **own}
        # The event is UTF-8 whatever the system's code page, which Windows would read it in.
        hooks[sys.argv[1]](json.loads(sys.stdin.buffer.read().decode("utf-8")))
