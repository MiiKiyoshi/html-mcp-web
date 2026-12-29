"""A proxy that shows a review page under a path of its own. It answers nothing at the top, so an
address the page names from there finds nothing.

Shared by the review tools' tests. It is written in tex-mcp-web, and scripts/share_page.py copies
it to the others. A copy is never edited by hand."""
from __future__ import annotations

import asyncio
import re
import threading


class Proxy:
    """Passes what is asked for under /desk/page/ on to the server at *port*, and answers nothing
    elsewhere. `address` is the page's there, `passed` what the server was asked for, as it was asked,
    and `elsewhere` what was asked for from the top."""

    def __init__(self, port: int) -> None:
        self.to, self.elsewhere, self.passed = port, [], []
        self.loop = asyncio.new_event_loop()
        self.server = self.loop.run_until_complete(asyncio.start_server(self.answer, "127.0.0.1", 0, limit=2 ** 18))
        self.port = self.server.sockets[0].getsockname()[1]
        self.address = f"http://127.0.0.1:{self.port}/desk/page/"
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    async def pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while part := await reader.read(2 ** 16):
                writer.write(part)
                await writer.drain()
        except OSError:
            pass
        writer.close()

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            first, rest = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n", 1)
        except (OSError, asyncio.IncompleteReadError):
            writer.close()
            return
        method, path, version = first.decode("latin-1").split(" ")
        if not path.startswith("/desk/page/"):
            self.elsewhere.append(path)
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            writer.close()
            return
        path = path.removeprefix("/desk/page")
        self.passed.append(path)
        own = f"127.0.0.1:{self.to}".encode()
        rest = rest.replace(f"127.0.0.1:{self.port}".encode(), own)
        if b"upgrade: websocket" not in rest.lower():
            rest = re.sub(rb"(?im)^connection:[^\r]*\r\n", b"", rest).replace(b"\r\n", b"\r\nConnection: close\r\n", 1)
        back, onward = await asyncio.open_connection("127.0.0.1", self.to)
        onward.write(f"{method} {path} {version}\r\n".encode("latin-1") + rest)
        await asyncio.gather(self.pipe(reader, onward), self.pipe(back, writer))

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join()
