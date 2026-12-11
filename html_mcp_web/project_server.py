"""Shared ownership of the project review HTTP server."""

import asyncio
import concurrent.futures
import contextlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

from . import page_token
from .config import Config, load_config
from .shared import filelock, shared_file

if TYPE_CHECKING:
    from .server import HtmlReviewServer


class SharedProjectServer:
    """One MCP process serves; peers using the same config share its listener."""

    START_TIMEOUT = 10

    def __init__(self, config: Config):
        if config.config_path is None:
            raise ValueError("configuration has no file path")
        self.config_path = config.config_path.resolve()
        self.port = config.port
        self.lock_handle = None
        self.lock_guard = threading.Lock()
        self.thread: threading.Thread | None = None
        self.ready = threading.Event()
        # Set on the server's loop by stop(), for the start it ends: one of its own for each start.
        self.stop_requested = asyncio.Event()
        self.start_error: BaseException | None = None
        self.start_task: asyncio.Task | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.runner: web.AppRunner | None = None
        self.review: HtmlReviewServer | None = None

    def _remote_identity(self) -> str | None:
        try:
            request = urllib.request.Request(f"http://127.0.0.1:{self.port}/state", headers=page_token.headers())
            with urllib.request.urlopen(request, timeout=0.5) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return None
        return str(data["config_path"])

    def _serve(self) -> None:
        from .server import HtmlReviewServer

        loop = asyncio.new_event_loop()
        self.loop = loop
        stop_requested = self.stop_requested
        asyncio.set_event_loop(loop)

        review = None

        async def start() -> None:
            nonlocal review
            try:
                config = load_config(self.config_path)
                review = self.review = HtmlReviewServer(config)
                self.runner = web.AppRunner(review.create_app())
                await self.runner.setup()
                await web.TCPSite(self.runner, "127.0.0.1", self.port).start()
            except BaseException as error:
                # A cancelled start lands here too, once the startup hooks return.
                self.start_error = error
                if self.runner is not None:
                    # Startup hooks that ran (the file watcher among them) hold inotify
                    # watches; drop them here or a failed start leaks them.
                    await self.runner.cleanup()
                    self.runner = None
            finally:
                self.ready.set()

        async def serve() -> None:
            # What is not built yet is built now, the server serving and its start reported:
            # whoever asks meanwhile waits for the build.
            catching_up = asyncio.ensure_future(review.catch_up())
            await stop_requested.wait()
            catching_up.cancel()
            await asyncio.gather(catching_up, return_exceptions=True)
            await self.runner.cleanup()

        try:
            self.start_task = loop.create_task(start())
            loop.run_until_complete(self.start_task)
            if self.start_error is None:
                # The server serves until stop() asks, at whatever point of this the asking
                # comes: a stop that only stopped a running loop missed the moment between the
                # start being reported and the loop running on, and the server served on.
                loop.run_until_complete(serve())
        finally:
            loop.close()
            # The lock is tied to this thread's life: a start that was given up on still
            # frees it when its cleanup is done, and nobody has to wait for that.
            self._release_lock()

    def busy(self) -> bool:
        """Whether the server this process runs has work under way that a restart would cut
        (HtmlReviewServer.busy). A loop that does not answer within a few seconds is taken to
        be at work."""
        review, loop = self.review, self.loop
        if review is None or loop is None or not loop.is_running():
            return False

        async def ask() -> bool:
            return review.busy()

        try:
            return asyncio.run_coroutine_threadsafe(ask(), loop).result(timeout=5)
        except concurrent.futures.TimeoutError:
            return True
        except RuntimeError:
            # The loop closed meanwhile.
            return False

    def vacant(self) -> bool:
        """Whether no process serves the project: this one does not, and no other holds the
        server's lock, which the process serving it holds for as long as it does. Asks the
        lock alone, so that a look leaves nothing in the server's log."""
        if self.thread is not None and self.thread.is_alive():
            return False
        try:
            with (self.config_path.parent / ".html-mcp-web" / "server.lock").open("a", encoding="utf-8") as handle:
                filelock.lock(handle, wait=False)
                filelock.unlock(handle)
        except BlockingIOError:
            return False
        except OSError:
            # No lock to ask: a start here says what is wrong.
            return True
        return True

    def ensure(self) -> bool:
        """Serve the project here unless a process serves it already. True when this call
        started it here."""
        identity = self._remote_identity()
        if identity is not None:
            if Path(identity).resolve() != self.config_path:
                raise RuntimeError(
                    f"port {self.port} serves {identity}, not {self.config_path}; change one project's port")
            return False
        if self.thread is not None and self.thread.is_alive():
            if self.ready.is_set() and self.start_error is None:
                return False
            # A start given up on earlier is still winding down; a second thread on top of
            # it is how a slow project once piled up a hundred of them.
            if not self.ready.wait(timeout=self.START_TIMEOUT):
                raise RuntimeError(
                    "project server is still starting; its earlier start was cancelled and "
                    "is cleaning up, try again")
            self.thread.join(timeout=self.START_TIMEOUT)
            if self.thread.is_alive():
                raise RuntimeError("project server is still cleaning up a cancelled start; try again")
            self.thread = None
        lock_path = self.config_path.parent / ".html-mcp-web" / "server.lock"
        # Who holds the lock, in a file beside it: Windows lets no other process read the
        # part of a file that one holds locked.
        holder_path = lock_path.with_name("server.holder")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("a+", encoding="utf-8")
        try:
            filelock.lock(handle, wait=False)
        except BlockingIOError:
            claimed = False
            # The holder may be starting the server, which may take as long as a start here
            # may, or stopping, after which the lock is free to take.
            deadline = time.monotonic() + self.START_TIMEOUT
            while time.monotonic() < deadline:
                time.sleep(0.1)
                identity = self._remote_identity()
                if identity is not None:
                    if Path(identity).resolve() != self.config_path:
                        handle.close()
                        raise RuntimeError(f"port {self.port} is used by another project: {identity}")
                    handle.close()
                    return False
                # The holder can die mid-poll; its lock dies with it, and the takeover is
                # ours rather than an error naming a pid that no longer exists.
                try:
                    filelock.lock(handle, wait=False)
                    claimed = True
                    break
                except BlockingIOError:
                    continue
            if not claimed:
                # A holder that serves nothing. The lock dies with its process, so this holder
                # is alive; its file says who it is, so the way out can be named instead of
                # left to be dug up by hand.
                handle.close()
                try:
                    recorded = shared_file.read_text(holder_path).strip()
                except FileNotFoundError:
                    recorded = ""
                holder = f"held by {recorded}" if recorded else "holder unknown (an older version left no note)"
                raise RuntimeError(
                    f"project server lock is held but port {self.port} is not reachable; {holder}. "
                    "The holding process is alive but not serving: reconnect MCP in that session or kill "
                    "that pid, and the lock frees itself with it."
                )
        # Who holds it, for the message above when a later claimant finds us absent.
        holder_path.write_text(f"pid {os.getpid()}, port {self.port}", encoding="utf-8")
        self.lock_handle = handle
        self.ready.clear()
        self.stop_requested = asyncio.Event()
        self.start_error = None
        self.start_task = None
        self.thread = threading.Thread(target=self._serve, name="html-mcp-web", daemon=True)
        self.thread.start()
        if not self.ready.wait(timeout=self.START_TIMEOUT):
            # The startup hooks run synchronously on the loop, so a cancel takes effect
            # only once they return; the thread then cleans up what they started and
            # frees the lock. Stopping the loop instead skipped that cleanup and left
            # every watch the hooks had taken.
            if self.loop is not None and self.start_task is not None:
                self.loop.call_soon_threadsafe(self.start_task.cancel)
            raise RuntimeError(
                f"project server did not start within {self.START_TIMEOUT} seconds; "
                "the start is cancelled and cleans up in the background, try again")
        if self.start_error is not None:
            error = self.start_error
            self.stop()
            raise RuntimeError(f"project server failed to start: {error}")
        return True

    def stop(self) -> None:
        if self.loop is not None:
            with contextlib.suppress(RuntimeError):  # closed: its thread has ended
                self.loop.call_soon_threadsafe(self.stop_requested.set)
        if self.thread is not None:
            self.thread.join(timeout=10)
        self.thread = None
        self.loop = None
        self.runner = None
        self._release_lock()

    def _release_lock(self) -> None:
        with self.lock_guard:
            if self.lock_handle is not None:
                filelock.unlock(self.lock_handle)
                self.lock_handle.close()
                self.lock_handle = None
