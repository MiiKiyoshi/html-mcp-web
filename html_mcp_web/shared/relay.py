"""Keep the agent's connection to a tool's MCP server open across an update of the tool.

The agent starts the tool's MCP server as a program and talks to it over the program's standard
input and output, one JSON-RPC message per line. An update changes the tool's files on disk,
while a running process keeps the code it loaded. So the program the agent starts relays: it
runs the server as a child, the same program with --child, which keeps the process name tools
that list running servers go by, and passes every line between the agent and the child.

The relay looks at the package's Python files and at the folder the environment installs
packages in. Once they have changed, have stayed as they are between two looks, no update of
the install holds UPDATE_LOCK, and the program with --check builds the server from them, the
relay waits until neither side has a request open and the child has no work under way that a
new child would cut, which the child says by holding the lock of the file BUSY_ENV names
(hold_while). It then ends the child, starts a new one, and gives it the agent's own
initialize and initialized again, keeping the answer to itself.
The lines the agent sent meanwhile follow, and the agent is told that the tools may have
changed, which the relay's answer to the first initialize says it may be told. The server's
instructions and name stay those of the first start until the agent connects again, and the
relay keeps its own code until then. Each child is given SESSION_ENV in its environment, the
same for every child of one relay, so that the page knows them as one session (listening.py).

A child that ends by itself ends the relay with its exit code, as the server alone would end,
and so does a new child that does not answer the initialize. When the agent closes its side,
the child's input is closed, and when the agent ends the relay with SIGTERM, the child is given
SIGTERM, so that it ends as it would without the relay.
"""

from __future__ import annotations

import json
import os
import queue
import secrets
import signal
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, NoReturn

from . import filelock, tied

# How often the files are looked at, in seconds.
LOOK_EVERY = 2.0
# How long the new code may take to build the server, a child to end once its input is closed,
# and a new child to answer the initialize.
CHECK_TIMEOUT = 120.0
END_TIMEOUT = 15.0
START_TIMEOUT = 60.0
# The id of the initialize the relay gives a new child itself.
OWN_ID = "relay-initialize"
TOOLS_CHANGED = b'{"jsonrpc":"2.0","method":"notifications/tools/list_changed"}\n'
# The variable that names the session to each child, the same for all children of one relay.
SESSION_ENV = "MCP_RELAY_SESSION"
# The variable that names the file whose lock a child holds while it has work under way, and
# how often the child looks whether it has, in seconds.
BUSY_ENV = "MCP_RELAY_BUSY"
BUSY_EVERY = 0.5

# True in a server the relay started, as the tool's CLI sets it from --child.
relayed = False


def program() -> list[str]:
    """The command that started this process: the program itself when it is one, as an
    installed entry point is, so that the child it starts has the same process name, or else
    Python with the options and arguments it was given, as for python -m or python -c."""
    first = Path(sys.argv[0])
    if first.suffix != ".py" and first.is_file():
        return list(sys.argv)
    return [sys.executable, *sys.orig_argv[1:]]


def update_lock() -> Path:
    """The file an update of the install holds the lock of while it runs (update.py)."""
    return Path(sys.prefix) / ".update.lock"


def _held(path: Path) -> bool:
    """Whether another process holds the lock of *path*. A file that cannot be made there
    is held by no one."""
    try:
        with path.open("a") as handle:
            filelock.lock(handle, wait=False)
            filelock.unlock(handle)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


def _updating() -> bool:
    return _held(update_lock())


def hold_while(busy: Callable[[], bool]) -> None:
    """In a server the relay started, hold the lock of the file BUSY_ENV names while *busy()*
    says the server has work under way that a new server would cut, such as a build or a
    translation, so that the relay starts new code only once it is done. *busy()* is asked
    every BUSY_EVERY seconds on a thread of its own. Elsewhere this does nothing.

    Work begun within BUSY_EVERY before the relay looks is not yet seen. A request the page
    is waiting on still ends, as the server's stop lets the requests it answers finish for some
    seconds; work the server runs by itself, such as a build, a translation or the live sync
    with Overleaf, starts again in the new server."""
    path = os.environ.get(BUSY_ENV)
    if not path:
        return

    def hold() -> None:
        held = None
        while True:
            working = busy()
            if working and held is None:
                held = open(path, "a")
                filelock.lock(held)
            elif not working and held is not None:
                filelock.unlock(held)
                held.close()
                held = None
            time.sleep(BUSY_EVERY)

    threading.Thread(target=hold, name="relay-busy", daemon=True).start()


def files_of(package: Path) -> tuple:
    """The package's Python files as they are on disk, each with its time and size, and the
    time of the folder the environment installs packages in, which pip changes as it ends."""
    found = []
    for path in [*package.rglob("*.py"), Path(sysconfig.get_paths()["purelib"])]:
        try:
            stat = path.stat()
        except OSError:
            # Gone between the listing and the look: the next look sees what came of it.
            continue
        found.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(sorted(found))


def _say(command: list[str], words: str) -> None:
    print(f"{Path(command[0]).name}: {words}", file=sys.stderr, flush=True)


def _builds(command: list[str]) -> bool:
    try:
        done = subprocess.run([*command, "--check"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=CHECK_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as error:
        _say(command, f"the updated code could not be checked, so the running server stays: {error}")
        return False
    if done.returncode != 0:
        said = done.stderr.decode("utf-8", errors="replace").strip().splitlines()[-6:]
        _say(command, "the updated code does not start, so the running server stays:\n" + "\n".join(said))
        return False
    return True


def _watch(package: Path, command: list[str], events: queue.Queue) -> None:
    """Put ("new code",) in *events* each time the files have changed to code that builds."""
    running = seen = files_of(package)
    refused = None
    while True:
        time.sleep(LOOK_EVERY)
        now = files_of(package)
        if now not in (running, refused) and now == seen and not _updating():
            if _builds(command):
                running = now
                events.put(("new code", None, None))
            else:
                refused = now
        seen = now


def _read(stream, events: queue.Queue, side: str, generation: int | None) -> None:
    for line in iter(stream.readline, b""):
        events.put((side, generation, line))
    events.put((side, generation, None))


def _messages(line: bytes) -> list[dict]:
    try:
        parsed = json.loads(line)
    except ValueError:
        return []
    return [message for message in (parsed if isinstance(parsed, list) else [parsed]) if isinstance(message, dict)]


class _Stopped(Exception):
    pass


class _End(Exception):
    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


def _stop(signum, frame):
    raise _Stopped


class Relay:
    """The relay between the agent, on this process's standard input and output, and the
    server *command* starts with --child, from the code in *package*."""

    def __init__(self, command: list[str], package: Path):
        self.command, self.package = command, package
        self.session = secrets.token_hex(8)
        self.busy_path = Path(tempfile.gettempdir()) / f"mcp-relay-{self.session}.busy"
        self.events: queue.Queue = queue.Queue()
        self.child: subprocess.Popen | None = None
        self.generation = 0
        # The agent's initialize and initialized, given again to each new child.
        self.initialize: dict | None = None
        self.initialized: dict | None = None
        # The ids of the requests each side has sent and the other not yet answered.
        self.open_from_agent: set = set()
        self.open_from_server: set = set()
        # The agent's lines while the child is replaced, None otherwise.
        self.held: list[bytes] | None = None
        self.new_code = False

    def run(self) -> int:
        signal.signal(signal.SIGTERM, _stop)
        self._start()
        threading.Thread(target=_read, args=(sys.stdin.buffer, self.events, "agent", None), daemon=True).start()
        threading.Thread(target=_watch, args=(self.package, self.command, self.events), daemon=True).start()
        try:
            while True:
                due = (self.new_code and self.initialize is not None and not self.open_from_agent
                       and not self.open_from_server)
                if due and not _held(self.busy_path):
                    self.new_code = False
                    self._replace()
                    continue
                try:
                    # New code waits for the child's work: look again in a while.
                    self._handle(self.events.get(timeout=BUSY_EVERY if due else None))
                except queue.Empty:
                    pass
        except _End as end:
            return end.code
        except (_Stopped, KeyboardInterrupt):
            return self._end_child(at_once=True)

    def _start(self) -> None:
        self.generation += 1
        # Started from this thread, the main one, so that it ends with this process (tied.py).
        self.child = tied.popen([*self.command, "--child"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                env={**os.environ, SESSION_ENV: self.session, BUSY_ENV: str(self.busy_path)})
        threading.Thread(target=_read, args=(self.child.stdout, self.events, "server", self.generation),
                         daemon=True).start()

    def _end_child(self, at_once: bool = False) -> int:
        """End the child as an agent ends a server, by closing its input, or with *at_once* by
        SIGTERM, and give its exit code. One that has not ended within END_TIMEOUT is given
        SIGTERM, and then SIGKILL."""
        child = self.child
        if at_once:
            child.terminate()
        else:
            try:
                child.stdin.close()
            except OSError:
                pass
        try:
            return child.wait(END_TIMEOUT)
        except subprocess.TimeoutExpired:
            child.terminate()
            try:
                return child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
                return child.wait()

    def _handle(self, event: tuple) -> None:
        side, generation, line = event
        if side == "new code":
            self.new_code = True
        elif side == "agent":
            if line is None:
                raise _End(self._end_child())
            self._from_agent(line)
        elif line is None:
            if generation == self.generation:
                raise _End(self.child.wait())
        else:
            self._from_server(line)

    def _from_agent(self, line: bytes) -> None:
        for message in _messages(line):
            method = message.get("method")
            if method == "initialize":
                self.initialize = message
            elif method == "notifications/initialized":
                self.initialized = message
            if method == "notifications/cancelled":
                self.open_from_agent.discard((message.get("params") or {}).get("requestId"))
            elif method is not None and "id" in message:
                self.open_from_agent.add(message["id"])
            elif method is None and "id" in message:
                self.open_from_server.discard(message["id"])
        if self.held is not None:
            self.held.append(line)
        else:
            self._to_child(line)

    def _from_server(self, line: bytes) -> None:
        for message in _messages(line):
            method = message.get("method")
            if method == "notifications/cancelled":
                self.open_from_server.discard((message.get("params") or {}).get("requestId"))
            elif method is not None and "id" in message:
                self.open_from_server.add(message["id"])
            elif method is None and "id" in message:
                self.open_from_agent.discard(message["id"])
                if (self.initialize is not None and message["id"] == self.initialize.get("id")
                        and isinstance(message.get("result"), dict)):
                    # The relay tells the agent when the tools may have changed.
                    capabilities = message["result"].setdefault("capabilities", {})
                    capabilities.setdefault("tools", {})["listChanged"] = True
                    line = json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
        self._to_agent(line)

    def _to_child(self, line: bytes) -> None:
        try:
            self.child.stdin.write(line)
            self.child.stdin.flush()
        except OSError:
            # The child has ended; its closed output says so next.
            pass

    def _to_agent(self, line: bytes) -> None:
        try:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
        except OSError:
            raise _End(self._end_child()) from None

    def _replace(self) -> None:
        self.held = []
        self._end_child()
        self._start()
        self._to_child(json.dumps({**self.initialize, "id": OWN_ID}).encode("utf-8") + b"\n")
        deadline = time.monotonic() + START_TIMEOUT
        while True:
            try:
                event = self.events.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                _say(self.command, f"the updated server did not answer within {START_TIMEOUT:.0f} s")
                self._end_child()
                raise _End(1) from None
            side, generation, line = event
            if side == "server" and generation == self.generation and line is not None:
                if any(message.get("id") == OWN_ID and "method" not in message for message in _messages(line)):
                    break
            if side == "server" and generation == self.generation and line is None:
                _say(self.command, "the updated server ended as it started")
            self._handle(event)
        if self.initialized is not None:
            self._to_child(json.dumps(self.initialized).encode("utf-8") + b"\n")
        held, self.held = self.held, None
        for line in held:
            self._to_child(line)
        self._to_agent(TOOLS_CHANGED)


def run(package: Path, command: list[str] | None = None) -> NoReturn:
    """Relay for the server *command*, else this process's own, starts with --child, from
    *package*, and end this process with the relay's exit code. It ends at once: the thread
    that reads the agent's input may still wait in it, holding the lock that the interpreter's
    own ending would wait for."""
    relay = Relay(program() if command is None else command, package)
    code = relay.run()
    try:
        relay.busy_path.unlink(missing_ok=True)
    except OSError:
        # Windows keeps a file a running process holds open.
        pass
    sys.stdout.flush()
    sys.stderr.flush()
    # A child ended by a signal has the signal's negative number, which a shell shows as 128 more.
    os._exit(128 - code if code < 0 else code)
