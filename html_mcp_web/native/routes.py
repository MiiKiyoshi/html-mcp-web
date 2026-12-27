"""The routes of a received file edited in place, under each artifact's /artifacts/<alias>/native/.

The editor on the page and the agent's tools reach the artifact's Coordinator (session.py) here; the
server's page token guards them as it guards every route. Answers are JSON but the file itself:
409 {"need": "baseline"} for a save whose editor output is not known, 409 {"need": "whole"} for a body
with ?thin=1 (thin.py) that leaves out what is not held here, 409 {"conflict": name, "at",
"message", "replaced"} for a late save kept as a conflict copy, or one made on another file that had
the name (replaced), 409 {"stale": revision} for an agent batch made
on an older revision, 400 {"refused": message} for an edit the splicer or the host will not write
(nothing was; a decision that takes other changes along names them in "together"), 503 {"error": message}
when the editors, Node or the worker cannot do it, 404 for an artifact that is not edited in place. A
save answered 400 or 503 names in "kept" the copy of it that was kept. A body is at most the app's
client_max_size (64 MiB), and the editor's output at most thin.MOST_BYTES.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
import tempfile
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from aiohttp import web

from html_mcp_web.config import FILE_FORMATS
from html_mcp_web.native import thin
from html_mcp_web.native.office import FORMATS
from html_mcp_web.native.review import COMMENTS, Review, Together
from html_mcp_web.native.revisions import KEEP, MAX_BYTES, Revisions, free_name
from html_mcp_web.native.session import Conflict, Coordinator, Failed, NeedBaseline, NeedWhole, Stale, make, mend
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
        except NeedWhole:
            return web.json_response({"need": "whole", "error": "what was left out of the file is not known; send all of it"},
                                     status=409)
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
        app.router.add_get(f"{base}/part/{{sha}}", self.part)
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
        app.router.add_get(f"{base}/made", self.made)
        app.router.add_post(f"{base}/back", self.back)

    def coordinator(self, request: web.Request, left: bool = False) -> Coordinator:
        """The artifact's coordinator; with *left* also one its artifact went back from to its page, for
        what a tab with an editor still open had not saved."""
        runtime = self.server.runtime(request)
        coordinator = self.server.natives.get(runtime.alias) or (self.server.natives_left.get(runtime.alias) if left else None)
        if coordinator is None:
            raise web.HTTPNotFound(text=self.server.unreadable(runtime)
                                   or f"{runtime.alias} is not a file edited in place; call guide() again")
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

    @classmethod
    def batch(cls, data: dict[str, Any]) -> tuple[int, str | None, list[dict]]:
        """The revision, its sha256 and the operations of a batch."""
        ops = data.get("ops")
        if not isinstance(ops, list) or any(not isinstance(op, dict) for op in ops):
            raise web.HTTPBadRequest(text="ops must be a list of operations")
        if len(ops) > MOST_OPS:
            raise web.HTTPBadRequest(text=f"a batch holds at most {MOST_OPS} operations, not {len(ops)}")
        return cls.number(data.get("revision"), "revision"), cls.sha256(data.get("sha256")), ops

    @_answered
    async def file(self, request: web.Request) -> web.Response:
        """The file as it is now; with ?editor or ?for=editor, as its editor on the page opens it, and
        with ?parts=1 by its parts, the large ones named by a hash (thin.py) and to be had at native/part."""
        coordinator = self.coordinator(request)
        if "editor" in request.query or request.query.get("for") == "editor":
            current, data = await asyncio.get_running_loop().run_in_executor(None, coordinator.for_editor)
            data = await coordinator.shown(data)
            if "parts" in request.query:
                data = await asyncio.get_running_loop().run_in_executor(None, coordinator.listed, data, current.number)
        else:
            current = coordinator.revisions.current()
            data = coordinator.revisions.bytes(current.number)
        return web.Response(body=data, content_type=TYPES[coordinator.fmt],
                            headers={"X-Revision": str(current.number), "X-Sha256": current.sha256,
                                     "Cache-Control": "no-store"})

    @_answered
    async def part(self, request: web.Request) -> web.Response:
        coordinator = self.coordinator(request)
        data = await asyncio.get_running_loop().run_in_executor(None, coordinator.part, request.match_info["sha"])
        if data is None:
            raise web.HTTPNotFound(text="no such part of the file")
        return web.Response(body=data, content_type="application/octet-stream",
                            headers={"Cache-Control": "private, max-age=31536000, immutable"})

    @staticmethod
    async def output(request: web.Request) -> bytes:
        """The editor's output, which may be longer than what the page takes to import: a larger file is
        imported by the command, and its pictures come unpacked."""
        return await request.clone(client_max_size=thin.MOST_BYTES).read()

    @_answered
    async def state(self, request: web.Request) -> web.Response:
        """How the file stands, and the editors for it: "office" is ONLYOFFICE's prefix, or null with
        "office_reason" where it is installed and the file is not one for it; with it "signed", the name
        that comments and tracked changes made there get."""
        from html_mcp_web.shared import accounts

        coordinator, editors = self.coordinator(request), {**self.server.native_editors()}
        if editors.get("office") is not None:
            reason = None
            if coordinator.fmt in FORMATS:
                reason = await asyncio.get_running_loop().run_in_executor(None, coordinator.unshown)
            if coordinator.fmt not in FORMATS or reason is not None:
                editors |= {"office": None, "office_reason": reason}
            else:
                editors["signed"] = request.get("account") or accounts.name_of(accounts.owner())
        return web.json_response({**editors, **coordinator.state()})

    @_answered
    async def baseline(self, request: web.Request) -> web.Response:
        coordinator, data = self.coordinator(request, left=True), await self.output(request)
        if "thin" in request.query:
            number, sha256 = self.number(request.query.get("revision"), "revision"), self.sha256(request.query.get("sha256"))
            data = await asyncio.get_running_loop().run_in_executor(None, coordinator.whole_output, data, number, sha256)
        if "office" not in request.query:
            return web.json_response({"baseline": await coordinator.baseline(data)})
        baseline, missing = await coordinator.office_baseline(data, self.number(request.query.get("revision"), "revision"))
        return web.json_response({"baseline": baseline, "missing": missing})

    @_answered
    async def save(self, request: web.Request) -> web.Response:
        coordinator = self.coordinator(request, left=True)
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
        data, baseline = await self.output(request), request.query.get("baseline", "")
        if "thin" in request.query:
            data = await asyncio.get_running_loop().run_in_executor(None, coordinator.whole_save, data, baseline)
        return web.json_response(await coordinator.save(data, base, baseline, token,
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
        by = data.get("by")
        if by not in (None, "owner"):
            raise web.HTTPBadRequest(text='by is "owner" or absent')
        revision, sha256, ops = self.batch(data)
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
        document.<ext>. There is no way back. An artifact that was never a file is made one (_make)."""
        from html_mcp_web.native.session import convert, converted
        from html_mcp_web.received.record import read_record
        from html_mcp_web.shared import accounts

        runtime = self.server.runtime(request)
        if not accounts.is_owner(request):
            # One way, for good: on a shared page only its owner makes it.
            raise web.HTTPForbidden(text="Only the page's owner can make a file edited in place")
        if runtime.config.received is None or runtime.config.file is not None:
            return await self._make(request)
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

    @_answered
    async def made(self, request: web.Request) -> web.Response:
        """What the page asks before the first Edit: the formats the artifact can be edited in, those it
        has a file of from before it went back to its page, those of one that cannot be opened, with the
        folders Edit sets it and its versions aside in, and why the editors cannot run here."""
        runtime = self.server.runtime(request)
        formats = [] if runtime.config.received is not None else FILE_FORMATS.get(runtime.config.layout, ())
        found = {fmt: self.server.made_folder(runtime, fmt) for fmt in formats}
        return web.json_response({
            **self.server.native_editors(), "formats": list(formats),
            "kept": [fmt for fmt, (_, state) in found.items() if state == "whole"],
            "aside": {fmt: [free_name(path).relative_to(self.server.project_dir).as_posix() for path in
                            (folder, Revisions(self.server.project_dir, runtime.alias, fmt, made=True).folder)
                            if path.exists()] for fmt, (folder, state) in found.items() if state == "lost"}})

    async def _make(self, request: web.Request) -> web.Response:
        """A slides or document artifact edited as a file from now on, {"format": "pptx", "docx" or
        "hwpx"}: the file is exported from its page, or with "again" the one kept from before is opened
        as it was left. Everything is written beside the page's files first, and one line in the config
        makes the artifact the file's: cut short at any step before it, the artifact is its page as it
        was. Pressed twice, or in two browsers, the second is answered with the file already made."""
        data = await self.body(request)
        async with self.converting:
            await self.server.catch_up()
            runtime = self.server.runtime(request)
            alias = runtime.alias
            if (coordinator := self.server.natives.get(alias)) is not None:
                return web.json_response({"revision": coordinator.revisions.current().number, "format": coordinator.fmt,
                                          "notes": []})
            formats = FILE_FORMATS.get(runtime.config.layout, ())
            if runtime.config.file is not None:
                # Put back since, perhaps.
                await self.server.apply_config()
                if (coordinator := self.server.natives.get(alias)) is None:
                    raise web.HTTPBadRequest(text=self.server.unreadable(runtime))
                return web.json_response({"revision": coordinator.revisions.current().number, "format": coordinator.fmt,
                                          "notes": []})
            if runtime.config.received is not None or not formats:
                raise web.HTTPBadRequest(text=f"{alias} cannot be edited as a file: a paper has no Word, Hangul or "
                                              "PowerPoint form")
            fmt = data.get("format") or (formats[0] if len(formats) == 1 else None)
            if fmt not in formats:
                raise web.HTTPBadRequest(text=f"format must be {' or '.join(formats)}")
            editors = self.server.native_editors()
            if editors["editors"] is None:
                raise web.HTTPBadRequest(text=f"{alias} could not be edited as a file here: {editors['reason']}")
            if runtime.build_error or not runtime.main_file.is_file():
                raise web.HTTPBadRequest(text=f"{alias}'s page is not built ({runtime.build_error or runtime.missing_file()}); "
                                              "the file is made from it, so mend it first")
            source = [path for path in (runtime.content_file, runtime.main_file) if path is not None]
            before = [path.read_bytes() for path in source]
            folder, state = self.server.made_folder(runtime, fmt)
            kept = state == "whole"
            if data.get("again") is True and not kept:
                raise web.HTTPBadRequest(text=f"the file from before cannot be opened. {alias} can be made a file from "
                                              "its page again, and what is left of the one before is kept beside it")
            name = f"{folder.relative_to(self.server.project_dir).as_posix()}/document.{fmt}"
            # A config that cannot take the line is refused before anything is made.
            self._takes(alias, name)
            notes: list[str] = []
            exported = None
            if data.get("again") is not True:
                with tempfile.TemporaryDirectory(prefix="html_mcp_convert_") as scratch:
                    out = Path(scratch) / f"document.{fmt}"
                    notes = (await self.server.export_page(runtime, fmt, out)).get("notes", [])
                    answer = await self.server.native_child(
                        {"do": "check", "file": str(out), "received": str(out), "format": fmt})
                    if "result" not in answer:
                        raise Failed(f"the file made cannot be opened: {answer.get('refused') or answer.get('failed')}")
                    exported = out.read_bytes()
            self._unchanged(alias, source, before)
            left = self.server.natives_left.get(alias)
            async with left.lock if left is not None else contextlib.nullcontext():
                if kept:
                    mend(self.server.project_dir, alias, folder, fmt)
                else:
                    # What a tab still open saves next is of another file.
                    if self.server.natives_left.pop(alias, None) is not None:
                        left.close()
                    aside = await asyncio.get_running_loop().run_in_executor(
                        None, make, self.server.project_dir, alias, folder, fmt, exported)
                    if aside:
                        notes = [*notes, "The file from before could not be opened, and is kept in " + " and ".join(
                            path.relative_to(self.server.project_dir).as_posix() for path in aside)]
            coordinator = self.server.made_coordinator(alias, folder, fmt)
            await coordinator.start()
            again = exported if kept else None
            await coordinator.project_now(again)
            await self.server.build_made(alias, name)
            # From here to the artifact counting as the file nothing else runs on this loop: an edit of
            # the page is in the file, or the page stays what is followed.
            while self.server.importing:
                await asyncio.sleep(0.1)

            def ready() -> None:
                self._unchanged(alias, source, before)
                self._takes(alias, name)

            follow = partial(self.server.follow, alias, name, coordinator)
            if again is not None:
                await coordinator.remake(again, ready, follow)
            else:
                ready()
                await follow()
        current = coordinator.revisions.current().number
        await self.server.broadcast({"type": "native-revision", "alias": alias, "revision": current,
                                     "by": "import", "batch": None, "blocks": []})
        return web.json_response({"revision": current, "format": fmt, "notes": notes})

    def _takes(self, alias: str, name: str) -> None:
        try:
            self.server.config_with_file(alias, name)
        except (OSError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error

    @staticmethod
    def _unchanged(alias: str, source: list[Path], before: list[bytes]) -> None:
        try:
            same = [path.read_bytes() for path in source] == before
        except OSError:
            same = False
        if not same:
            raise web.HTTPBadRequest(text=f"{alias} was changed while it was written into the file; nothing was "
                                          "done, so try again")

    @_answered
    async def back(self, request: web.Request) -> web.Response:
        """An artifact edited in the file made from its page shown as that page again, which the agent
        then edits. The file and its versions stay, for the next Edit."""
        from html_mcp_web.shared import accounts

        if not accounts.is_owner(request):
            raise web.HTTPForbidden(text="Only the page's owner can go back to the page")
        async with self.converting:
            runtime = self.server.runtime(request)
            if runtime.config.file is None:
                raise web.HTTPBadRequest(text=f"{runtime.alias} is not edited in a file made from its page")
            while self.server.importing:
                await asyncio.sleep(0.1)
            coordinator = self.server.natives.get(runtime.alias)
            async with coordinator.lock if coordinator is not None else contextlib.nullcontext():
                await self.server.follow(runtime.alias, None, None)
        return web.json_response({"alias": runtime.alias})
