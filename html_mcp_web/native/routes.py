"""The routes of a received file edited in place, under each artifact's /artifacts/<alias>/native/.

The editor on the page and the agent's tools reach the artifact's Coordinator (session.py) here; the
server's page token guards them as it guards every route. Answers are JSON but the file itself:
409 {"need": "baseline"} for a save whose editor output is not known, 409 {"conflict": name, "at",
"message", "replaced"} for a late save kept as a conflict copy, or one made on another file that had
the name (replaced), 409 {"stale": revision} for an agent batch made
on an older revision, 400 {"refused": message} for an edit the splicer or the host will not write
(nothing was; a decision that takes other changes along names them in "together"), 503 {"error": message}
when the editors, Node or the worker cannot do it, 404 for an artifact that is not edited in place. A
save answered 400 or 503 names in "kept" the copy of it that was kept. A body is at most the app's
client_max_size (64 MiB).
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from aiohttp import web

from html_mcp_web.native.review import COMMENTS, Review, Together
from html_mcp_web.native.revisions import KEEP, MAX_BYTES
from html_mcp_web.native.session import Conflict, Coordinator, Failed, NeedBaseline, Stale
from html_mcp_web.received.package import ReceivedFileError

if TYPE_CHECKING:
    from html_mcp_web.server import HtmlReviewServer

#: How many operations one agent batch holds (spec "The agent"; the host's own cap).
MOST_OPS = 200
TYPES = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "hwpx": "application/hwp+zip",
         "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}


def _answered(handler: Callable[[Any, web.Request], Awaitable[web.StreamResponse]]):
    """A native route, its coordinator's refusals answered as JSON."""
    async def answer(self: Any, request: web.Request) -> web.StreamResponse:
        try:
            return await handler(self, request)
        # Each answer also says it in words, as "error", as the agent's tools read a refusal.
        except NeedBaseline:
            return web.json_response({"need": "baseline", "error": "the editor's previous output is not known; "
                                                                   "send it and save again"}, status=409)
        except Stale as stale:
            return web.json_response({"stale": stale.current, "error": str(stale)}, status=409)
        except Conflict as conflict:
            return web.json_response({"conflict": conflict.path.name, "at": conflict.at, "message": str(conflict),
                                      "replaced": conflict.replaced, "error": str(conflict)}, status=409)
        except ReceivedFileError as error:
            together = {"together": error.ids} if isinstance(error, Together) else {}
            return web.json_response({"refused": str(error), "error": str(error), **together, **_copy(error)}, status=400)
        except web.HTTPException:
            raise
        except Exception as error:  # noqa: BLE001 - the worker, the host or Node failed; nothing was written
            return web.json_response({"error": str(error) or type(error).__name__, **_copy(error)}, status=503)
    return answer


def _copy(error: Exception) -> dict[str, str]:
    """The copy kept of the save that failed as *error*, as its answer names it."""
    kept = getattr(error, "kept", None)
    return {} if kept is None else {"kept": kept}


class NativeRoutes:
    def __init__(self, server: HtmlReviewServer):
        self.server = server
        self.converting = asyncio.Lock()
        self.reviews: dict[str, Review] = {}
        # The batches of comments visitors of a shared page wrote, each with its writer's account.
        self.written: dict[str, str] = {}

    def add_routes(self, app: web.Application) -> None:
        base = "/artifacts/{alias}/native"
        app.router.add_get(f"{base}/file", self.file)
        app.router.add_get(f"{base}/state", self.state)
        app.router.add_post(f"{base}/baseline", self.baseline)
        app.router.add_post(f"{base}/save", self.save)
        app.router.add_post(f"{base}/read", self.read)
        app.router.add_post(f"{base}/edit", self.edit)
        app.router.add_post(f"{base}/locate", self.locate)
        app.router.add_get(f"{base}/review", self.reviewed)
        app.router.add_post(f"{base}/review/decide", self.decide)
        app.router.add_post(f"{base}/review/copy", self.send_copy)
        app.router.add_get(f"{base}/revisions", self.revisions)
        app.router.add_post(f"{base}/undo", self.undo)
        app.router.add_post(f"{base}/restore", self.restore)
        app.router.add_get(f"{base}/conflicts", self.conflicts)
        app.router.add_get(f"{base}/conflicts/{{name}}", self.conflict)
        app.router.add_delete(f"{base}/conflicts/{{name}}", self.delete_conflict)
        app.router.add_post(f"{base}/project", self.project)
        app.router.add_post(f"{base}/convert", self.convert)

    def coordinator(self, request: web.Request) -> Coordinator:
        runtime = self.server.runtime(request)
        coordinator = self.server.natives.get(runtime.alias)
        if coordinator is None:
            raise web.HTTPNotFound(text=f"{runtime.alias} is not a received file edited in place")
        return coordinator

    def review(self, request: web.Request) -> Review:
        from html_mcp_web.shared import accounts

        coordinator, runtime = self.coordinator(request), self.server.runtime(request)
        review = self.reviews.get(runtime.alias)
        if review is None or review.coordinator is not coordinator:
            review = self.reviews[runtime.alias] = Review(coordinator, lambda: runtime.store.list(status="open"),
                                                          accounts.name_of(accounts.owner()))
        return review

    @staticmethod
    async def body(request: web.Request) -> dict[str, Any]:
        try:
            data = json.loads((await request.read()).decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="the body must be a JSON object")
        return data

    @staticmethod
    def number(value: Any, name: str) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise web.HTTPBadRequest(text=f"{name} must be a revision number") from None
        if isinstance(value, bool) or number < 1:
            raise web.HTTPBadRequest(text=f"{name} must be a revision number")
        return number

    @staticmethod
    def sha256(value: Any) -> str | None:
        if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)):
            raise web.HTTPBadRequest(text="sha256 must be a revision's, in 64 hexadecimal digits")
        return value

    @_answered
    async def file(self, request: web.Request) -> web.Response:
        """The file as it is now; with ?editor or ?for=editor, as its editor on the page opens it."""
        coordinator = self.coordinator(request)
        if "editor" in request.query or request.query.get("for") == "editor":
            current, data = await asyncio.get_running_loop().run_in_executor(None, coordinator.for_editor)
            data = await coordinator.shown(data)
        else:
            current = coordinator.revisions.current()
            data = coordinator.revisions.bytes(current.number)
        return web.Response(body=data, content_type=TYPES[coordinator.fmt],
                            headers={"X-Revision": str(current.number), "X-Sha256": current.sha256,
                                     "Cache-Control": "no-store"})

    @_answered
    async def state(self, request: web.Request) -> web.Response:
        coordinator = self.coordinator(request)
        return web.json_response({**coordinator.state(), **self.server.native_editors()})

    @_answered
    async def baseline(self, request: web.Request) -> web.Response:
        return web.json_response({"baseline": await self.coordinator(request).baseline(await request.read())})

    @_answered
    async def save(self, request: web.Request) -> web.Response:
        coordinator = self.coordinator(request)
        base = self.number(request.query.get("base"), "base")
        token = request.query.get("token") or None
        sha256, save_id = self.sha256(request.query.get("sha256")), request.query.get("id", "")
        if sha256 is None:
            raise web.HTTPBadRequest(text="sha256 must be the base revision's")
        if not re.fullmatch(r"[0-9a-f]{32}", save_id):
            raise web.HTTPBadRequest(text="id must name the save, in 32 hexadecimal digits")
        session = request.query.get("session")
        if session is not None and not re.fullmatch(r"[0-9a-f]{32}", session):
            raise web.HTTPBadRequest(text="session must name the page's opening of the file, in 32 hexadecimal digits")
        data = await request.read()
        return web.json_response(await coordinator.save(data, base, request.query.get("baseline", ""), token,
                                                        save_id=save_id, sha256=sha256, session=session))

    @_answered
    async def read(self, request: web.Request) -> web.Response:
        coordinator = self.coordinator(request)
        data = await self.body(request)
        find, blocks = data.get("find"), data.get("blocks")
        if not (find is None or isinstance(find, str)) or not (blocks is None or isinstance(blocks, str)):
            raise web.HTTPBadRequest(text="find and blocks must be strings")
        listed = await self.review(request).list() if data.get("review") else {}
        answer = await coordinator.read(find, blocks)
        if listed and listed["revision"] != answer["revision"]:
            raise Stale(answer["revision"], listed["revision"])
        return web.json_response({**listed, **answer})

    @_answered
    async def edit(self, request: web.Request) -> web.Response:
        """A batch of the agent's; with by "owner", comments in the file by whoever asks, in their name."""
        from html_mcp_web.shared import accounts

        review = self.review(request)
        data = await self.body(request)
        ops, by = data.get("ops"), data.get("by")
        if by not in (None, "owner"):
            raise web.HTTPBadRequest(text='by is "owner" or absent')
        if not isinstance(ops, list) or any(not isinstance(op, dict) for op in ops):
            raise web.HTTPBadRequest(text="ops must be a list of operations")
        if len(ops) > MOST_OPS:
            raise web.HTTPBadRequest(text=f"a batch holds at most {MOST_OPS} operations, not {len(ops)}")
        revision, sha256 = self.number(data.get("revision"), "revision"), self.sha256(data.get("sha256"))
        account, visiting = request.get("account"), not accounts.is_owner(request)
        # On a shared page somebody else writes comments as themselves, whatever the request says.
        if visiting and any(op.get("op") in COMMENTS for op in ops):
            by = "owner"
            if account is None or await review.not_theirs(revision, ops, sha256, account):
                raise web.HTTPForbidden(text="Only the page's owner can delete somebody else's comment")
        owner = None if by is None else account or accounts.name_of(accounts.owner())
        answer = await review.edit(revision, ops, sha256, owner)
        if visiting and owner is not None:
            self.written[answer["batch"]] = owner
        return web.json_response(answer)

    @_answered
    async def reviewed(self, request: web.Request) -> web.Response:
        return web.json_response(await self.review(request).list())

    @_answered
    async def decide(self, request: web.Request) -> web.Response:
        from html_mcp_web.shared import accounts

        review = self.review(request)
        if not accounts.is_owner(request):
            raise web.HTTPForbidden(text="Only the page's owner can accept or reject changes")
        data = await self.body(request)
        ids, accept = data.get("ids"), data.get("accept")
        if ids != "all" and (not isinstance(ids, list) or not ids or any(not isinstance(id, str) for id in ids)):
            raise web.HTTPBadRequest(text='ids must be a list of changes, or "all"')
        if not isinstance(accept, bool):
            raise web.HTTPBadRequest(text="accept must be true or false")
        return web.json_response(await review.decide(self.number(data.get("revision"), "revision"), ids, accept,
                                                     self.sha256(data.get("sha256"))))

    @_answered
    async def send_copy(self, request: web.Request) -> web.Response:
        """The file with the chosen threads and proposals in it, as a download; X-Left-Out says what is not
        in it, a JSON list of [id, why], and X-Stays what is in it unseen, a JSON list of lines, both
        percent-encoded. A header is read up to 8 KB, so past the first few a reason is left empty,
        never an id."""
        from urllib.parse import quote

        from html_mcp_web.config import alias_file_name
        from html_mcp_web.server import _attachment

        review, data = self.review(request), await self.body(request)
        copy, left, stays = await review.send_copy(*(data.get(what) is True for what in ("threads", "answers", "proposals")))
        fmt, alias = review.coordinator.fmt, review.coordinator.alias
        said, room = [], 3000
        for id, why in left:
            why = why[:100]
            room -= len(quote(why, safe=""))
            said.append([id, why if room > 0 else ""])
        return web.Response(body=copy, content_type=TYPES[fmt], headers={
            "Content-Disposition": _attachment(f"{alias_file_name(alias)}.{fmt}"), "Cache-Control": "no-store",
            "X-Stays": quote(json.dumps([line[:120] for line in stays[:5]], ensure_ascii=False), safe="[],:-"),
            "X-Left-Out": quote(json.dumps(said, ensure_ascii=False, separators=(",", ":")), safe="[],:-")})

    @_answered
    async def locate(self, request: web.Request) -> web.Response:
        coordinator = self.coordinator(request)
        data = await self.body(request)
        words = [data.get(key, "") for key in ("quote", "prefix", "suffix")]
        if any(not isinstance(word, str) for word in words) or not words[0]:
            raise web.HTTPBadRequest(text="quote must be text, and prefix and suffix text or absent")
        return web.json_response(await coordinator.locate(*words))

    @_answered
    async def revisions(self, request: web.Request) -> web.Response:
        coordinator = self.coordinator(request)
        listed, current = coordinator.revisions.list(limit=500), coordinator.revisions.current()
        # How many of a file as big as this one the revisions' folder holds, where its size is the limit.
        room = MAX_BYTES // max(current.size, 1)
        return web.json_response({"current": current.number, "room": room if room < KEEP else None,
                                  "revisions": [asdict(revision) for revision in listed]})

    @_answered
    async def undo(self, request: web.Request) -> web.Response:
        from html_mcp_web.shared import accounts

        coordinator = self.coordinator(request)
        batch = (await self.body(request)).get("batch")
        if not isinstance(batch, str) or not batch:
            raise web.HTTPBadRequest(text="batch must name an agent batch")
        # What the owner decided or wrote; a batch of a visitor's own comments is known until the server stops.
        if batch.startswith("review-") and not accounts.is_owner(request) and (
                batch not in self.written or self.written[batch] != request.get("account")):
            raise web.HTTPForbidden(text="Only the page's owner can undo this")
        return web.json_response(await coordinator.undo(batch))

    @_answered
    async def restore(self, request: web.Request) -> web.Response:
        coordinator = self.coordinator(request)
        data = await self.body(request)
        return web.json_response(await coordinator.restore(self.number(data.get("revision"), "revision"),
                                                           self.sha256(data.get("sha256"))))

    def copy(self, request: web.Request) -> Path:
        path = self.coordinator(request).conflict_file(request.match_info["name"])
        if path is None:
            raise web.HTTPNotFound(text="no such conflict copy of this artifact")
        return path

    @_answered
    async def conflicts(self, request: web.Request) -> web.Response:
        return web.json_response({"copies": self.coordinator(request).kept()})

    @_answered
    async def conflict(self, request: web.Request) -> web.StreamResponse:
        from html_mcp_web.server import _attachment

        path = self.copy(request)
        return web.Response(body=path.read_bytes(), content_type=TYPES[path.suffix[1:]],
                            headers={"Content-Disposition": _attachment(path.name), "Cache-Control": "no-store"})

    @_answered
    async def delete_conflict(self, request: web.Request) -> web.Response:
        from html_mcp_web.shared import accounts

        if not accounts.is_owner(request):
            raise web.HTTPForbidden(text="Only the page's owner can delete a kept version")
        path = self.copy(request)
        path.unlink()
        return web.json_response({"deleted": path.name})

    @_answered
    async def project(self, request: web.Request) -> web.Response:
        coordinator = self.coordinator(request)
        await coordinator.project_now()
        return web.json_response({"revision": coordinator.revisions.current().number})

    @_answered
    async def convert(self, request: web.Request) -> web.Response:
        """An artifact imported as HTML (PR 3) made a received file edited in place, once: its
        content's pending edits written into the file by PR 3's export, which becomes revision 1 of
        document.<ext>. There is no way back."""
        from html_mcp_web.native.session import convert, converted
        from html_mcp_web.received.record import read_record
        from html_mcp_web.shared import accounts

        runtime = self.server.runtime(request)
        if not accounts.is_owner(request):
            # One way, for good: on a shared page only its owner makes it.
            raise web.HTTPForbidden(text="Only the page's owner can make a file edited in place")
        if runtime.config.received is None or runtime.content_file is None:
            raise web.HTTPBadRequest(text=f"{runtime.alias} is not an imported document")
        editors = self.server.native_editors()
        if editors["editors"] is None:
            raise web.HTTPBadRequest(text=f"{runtime.alias} could not be edited as a file here: {editors['reason']}")
        async with self.converting:
            folder = runtime.content_file.parent
            record = read_record(folder)
            if record.mode == "native" or runtime.alias in self.server.natives:
                raise web.HTTPBadRequest(text=f"{runtime.alias} is already edited in place")
            content = runtime.content_file.read_bytes()
            scratch = Path(tempfile.mkdtemp(prefix="html_mcp_convert_"))
            try:
                out = scratch / f"document.{record.format}"
                answer = await self.server.native_child(
                    {"do": "export", "folder": str(folder), "content": str(runtime.content_file), "out": str(out)})
                if "refused" in answer:
                    raise ReceivedFileError(answer["refused"])
                if "result" not in answer:
                    raise Failed(f"the export failed: {answer.get('failed', 'no answer')}")
                data = out.read_bytes()
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
            await asyncio.get_running_loop().run_in_executor(
                None, convert, self.server.project_dir, runtime.alias, folder, record, data)
            # From here to the artifact counting as native nothing else runs on this loop, where the
            # page's edits of the HTML are written: an edit is in the file, or refused.
            if runtime.content_file.read_bytes() != content:
                (folder / f"document.{record.format}").unlink(missing_ok=True)
                raise web.HTTPBadRequest(text=f"{runtime.alias} was changed while it was written into the file; "
                                              "nothing was done, so try again")
            converted(folder, record)
            self.server.native_records.add(runtime.alias)
            coordinator = self.server.add_native(runtime.alias)
            self.server.watch_natives()
        if coordinator is None:
            raise web.HTTPServiceUnavailable(text=f"{runtime.alias} could not be opened in place")
        await coordinator.start()
        await self.server.broadcast({"type": "native-revision", "alias": runtime.alias, "revision": 1,
                                     "by": "import", "batch": None, "blocks": []})
        # A page open on the artifact shows its HTML, which is made from the file from now on.
        await self.server.broadcast({"type": "state", **self.server.project_state()})
        return web.json_response({"revision": 1, "format": record.format, "notes": answer["result"].get("notes", [])})
