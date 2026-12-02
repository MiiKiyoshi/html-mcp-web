"""A review page answers this machine alone, and only its own pages.

A request addressed by another name, as from a site that points its name at this machine, and
one sent by another site's page, which the browser marks with that page's origin, are turned
away: either could act as the reviewer, on the folder's files and on what the page reaches
beyond them. A tool on this machine sends no origin and is answered.

Shared by the review tools. It is written in tex-mcp-web, and scripts/share_page.py copies it to
the others. A copy is never edited by hand.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from aiohttp import web

LOCAL_NAMES = ("localhost", "127.0.0.1", "::1")

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def only_its_own_pages(tool: str) -> Callable[[web.Request, Handler], Awaitable[web.StreamResponse]]:
    """The middleware that keeps the page of *tool*, as "tex-mcp-web", to its own pages."""

    @web.middleware
    async def middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        if urlsplit(f"//{request.host}").hostname not in LOCAL_NAMES:
            raise web.HTTPForbidden(text=f"{tool} answers only at localhost")
        origin = request.headers.get("Origin")
        if origin is not None and urlsplit(origin).netloc != request.host:
            raise web.HTTPForbidden(text=f"{tool} answers only its own pages")
        return await handler(request)

    return middleware
