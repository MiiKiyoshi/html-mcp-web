"""The token that opens the review page on a machine other people log in to.

With ``page_token: true`` the page answers only a browser that opened its link, the page's
address with ``?token=`` and the token, and the programs on this machine that send the token:
the agent's tools, the waiter, and the headless Chrome the server prints and checks the layout
with. The token is the reviewer's own, one for every project, kept in their config folder and
readable by them alone, so another account on the machine can reach the page's port and still
not open it. The browser keeps it as a cookie after the first visit, and a bookmark of the
page's plain address goes on working there.
"""

from __future__ import annotations

import hmac
import os
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path

from aiohttp import web

HEADER = "X-Html-Mcp-Web-Token"
# A browser keeps cookies by host and not by port, so the name is this tool's own: a tex-mcp-web
# page on the same machine keeps its token under another name.
COOKIE = "html-mcp-web-token"

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def token_path() -> Path:
    # The folder config.USER_CONFIG_DIR names, found at each call, so a program started with
    # another home reads that home's token.
    return Path.home() / ".config" / "html-mcp-web" / "page-token"


def read_token() -> str | None:
    """The reviewer's page token, or None when none was made."""
    try:
        return token_path().read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def ensure_token() -> str:
    """The reviewer's page token, made once, readable by them alone."""
    token = read_token()
    if token is not None:
        return token
    path = token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    token = secrets.token_urlsafe(32)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        # Windows has this call only from Python 3.13 on, and no such modes: a file in the
        # user's own folder there is the user's alone as it is.
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        os.write(descriptor, f"{token}\n".encode())
    finally:
        os.close(descriptor)
    return token


def headers() -> dict[str, str]:
    """What a program on this machine sends the page: the token, when one was made."""
    token = read_token()
    return {HEADER: token} if token else {}


def link(port: int, on: bool) -> str:
    """The page's address, with the token when the page asks for it."""
    base = f"http://localhost:{port}/"
    return f"{base}?token={ensure_token()}" if on else base


def only_with_its_token(on: Callable[[], bool]) -> Callable[[web.Request, Handler], Awaitable[web.StreamResponse]]:
    """The middleware that, while *on()*, answers only a request that carries the reviewer's
    token: the cookie a browser keeps once it opened the page's link, or the header a program
    on this machine sends. The link sets the cookie and goes on to the same page without the
    token, so the address bar, and a bookmark made from it, hold the plain address."""

    @web.middleware
    async def middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        if not on():
            return await handler(request)
        token = ensure_token().encode()
        given = request.headers.get(HEADER) or request.cookies.get(COOKIE) or ""
        if hmac.compare_digest(given.encode(), token):
            return await handler(request)
        if request.method == "GET" and hmac.compare_digest(request.query.get("token", "").encode(), token):
            rest = request.rel_url.with_query({key: value for key, value in request.rel_url.query.items()
                                               if key != "token"})
            opened = web.HTTPSeeOther(str(rest))
            opened.set_cookie(COOKIE, token.decode(), httponly=True, samesite="Strict", path="/",
                              max_age=400 * 24 * 3600)
            raise opened
        raise web.HTTPForbidden(text="This review page opens from its link, which `html-mcp-web link` prints "
                                     "in the project's folder.")

    return middleware
