"""HTTP client used by the MCP tool surface."""

import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import httpx
import yaml

from . import page_token
from .config import DEFAULT_CONFIG_NAME, find_config, load_config
from .project_server import SharedProjectServer

# How a folder is set up for review, read only when it is: an agent follows it with its shell.
INIT_GUIDE = Path(__file__).resolve().parent / "agent" / "init.md"
CLI = Path(sys.executable).parent / "html-mcp-web"


class ProjectSetupError(RuntimeError):
    def __init__(self, config_path: Path, error: Exception):
        super().__init__(f"{config_path}: {error}")
        self.config_path = config_path


class ProjectClient:
    def __init__(self, shared: SharedProjectServer):
        self.shared = shared

    async def request_json(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: float = 60.0,  # a server just started builds its pages before it answers
    ) -> Any:
        response = await self._request(method, path, body, timeout=timeout)
        return response.json() if response.content else None

    async def get_bytes(self, path: str, timeout: float) -> bytes:
        return (await self._request("GET", path, None, timeout=timeout)).content

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        timeout: float,
    ) -> httpx.Response:
        try:
            self.shared.ensure()
            async with httpx.AsyncClient(timeout=timeout, headers=page_token.headers()) as client:
                response = await client.request(
                    method,
                    f"http://127.0.0.1:{self.shared.port}{path}",
                    json=body,
                )
        except (httpx.HTTPError, RuntimeError) as error:
            raise RuntimeError(f"project server request failed: {error}") from error
        if response.status_code >= 400:
            # The comment routes refuse as JSON {"error": words}; the others in words.
            words = response.text
            if response.headers.get("content-type", "").startswith("application/json"):
                words = response.json()["error"]
            raise RuntimeError(f"project server request failed ({response.status_code}): {words}")
        return response


class ProjectBinding:
    """Bind one MCP process to the project discovered from its startup directory.

    *on_serve* runs with the client each time this process comes to the project afresh: at
    the session's start when a config is there, at the first tool call that finds one written
    since, as init writes it, and whenever it starts the server again because the process
    that served the project went away."""

    # How often keep() looks whether the server of a bound project still runs, in seconds.
    KEEP_EVERY = 5.0

    def __init__(self, start_dir: Path, on_serve: Callable[["ProjectClient"], None] | None = None):
        self.start_dir = start_dir.resolve()
        self.on_serve = on_serve
        self._lock = threading.Lock()
        self._shared: SharedProjectServer | None = None
        self._client: ProjectClient | None = None
        # The project whose first start here failed, for keep() to start again.
        self._failed: SharedProjectServer | None = None

    def bound_config_path(self) -> Path | None:
        """The config a successful connection bound to, or None, without connecting."""
        with self._lock:
            return None if self._shared is None else self._shared.config_path

    def connect(self) -> ProjectClient | None:
        with self._lock:
            if self._client is not None:
                client = self._client
                afresh = client.shared.ensure()
            else:
                config_path = find_config(self.start_dir)
                if config_path is None:
                    return None
                shared = None
                try:
                    config = load_config(config_path)
                    shared = SharedProjectServer(config)
                    shared.ensure()
                except (OSError, RuntimeError, TypeError, ValueError, yaml.YAMLError) as error:
                    self._failed = shared
                    raise ProjectSetupError(config_path, error) from error
                self._shared = shared
                self._failed = None
                self._client = client = ProjectClient(shared)
                afresh = True
        if afresh and self.on_serve is not None:
            self.on_serve(client)
        return client

    def busy(self) -> bool:
        """Whether the server this process runs has work under way that a restart would cut."""
        shared = self._shared
        return shared is not None and shared.busy()

    def keep(self) -> None:
        """Look every KEEP_EVERY seconds, once this process is bound to a project, whether
        the project's server still runs, and serve it here when the process that served it has
        gone: its session ended, or an update replaced it (shared/relay.py). So too when the
        project's first start here failed: a busy machine gives a server up that is slow to
        start, and after an update every server starts at the same moment. Runs in a thread
        of its own and never returns; a failure is said once on stderr until it changes."""
        said = None
        while True:
            time.sleep(self.KEEP_EVERY)
            shared = self._shared or self._failed
            if shared is None or not shared.vacant():
                continue
            try:
                self.connect()
                said = None
            except (OSError, RuntimeError) as error:
                if str(error) != said:
                    print(f"html-mcp-web could not serve the project again: {error}", file=sys.stderr)
                    said = str(error)

    def require_client(self) -> ProjectClient:
        client = self.connect()
        if client is None:
            raise RuntimeError(
                f"this folder is not set up for review: {DEFAULT_CONFIG_NAME} was not found from "
                f"{self.start_dir}. A config written here serves the HTML files in this folder and its subfolders. "
                f"Ask the user whether to set it up now; if they agree, follow {INIT_GUIDE} with {CLI}."
            )
        return client

    def stop(self) -> None:
        with self._lock:
            if self._shared is not None:
                self._shared.stop()
            self._shared = None
            self._client = None
