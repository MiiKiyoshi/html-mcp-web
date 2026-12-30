"""The page's file panel: the files of a review tool's folder as a tree, added, renamed, moved
and deleted from the page.

The panel handles the folder's own files and folders and nothing else in it, by one rule
(FilesPanel.handles). No part of the path starts with a dot, is ``__pycache__`` or holds a
control character or a line break, and a file is also one the tool lists, by its own rule (its
``listed``). So the tool's settings, git's folder and what the tool keeps for itself are never
listed, and no route reads, writes, makes, renames or deletes one of them by its name: the page
answers whoever is on this machine, and a tool's settings or a build may name commands that run.
A folder renamed, moved or deleted takes everything in it along, such files too. Every path stays
inside the folder. A link is listed and moved or removed where it lies, never what it points to,
and is read or written through only when what it points to is one of the folder's files too.

A deleted file or folder goes to the tool's trash folder, so a delete by mistake can be undone by
hand, and what has been there for TRASH_DAYS is emptied out: when the server starts, and whenever
the panel lists or deletes.

The files the tool's settings name (its ``named``) are not deleted, nor a folder holding one, and
a rename or move that takes one elsewhere is left to the tool (its ``named_moving``), which names
the new place in its settings or refuses. The tool may also turn rename and move off (its
``rename_off``), as tex-mcp-web does while the files sync with Overleaf, which would take a
renamed file for a deleted one and a new one.

Shared by the review tools. It is written in tex-mcp-web, and scripts/share_page.py copies it to
the others. A copy is never edited by hand.
"""

from __future__ import annotations

import asyncio
import mimetypes
import os
import shutil
import tempfile
import time
import unicodedata
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath

from aiohttp import web

from . import shared_file

TRASH_DAYS = 7
MAX_UPLOAD = 200 * 1024 * 1024
# The most of one folder the panel lists, and the most a search by name finds.
LISTED_MOST = 1000
FOUND_MOST = 300
# What the page shows itself rather than downloads. A page, a script or a style sheet is not
# among them: shown, it would run as the review page's own.
VIEWABLE = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".pdf", ".txt", ".log", ".csv"}


def _hidden(name: str) -> bool:
    """Whether a file or folder of *name* is kept from the panel whatever the tool lists: a name
    that starts with a dot, ``__pycache__``, and one that holds a control character or a line
    break."""
    return (name.startswith(".") or name == "__pycache__"
            or any(unicodedata.category(char) in ("Cc", "Zl", "Zp") for char in name))


class NotHandled(web.HTTPForbidden):
    """A path that is none of the folder's own files or folders."""


class FilesPanel:
    """The panel's routes for the folder *root*, telling the pages of each change by *broadcast*.

    *noun* names the folder in what the panel answers, as "paper". *trash* is the folder, inside
    *root*, that deleted files go to. *listed(path)* says whether a file, by its path in *root*,
    is one of the folder's own files, beside the rule every tool keeps (handles). *source()*
    gives the rule, as it stands now, for whether the page opens the file at a path itself, as
    its editor opens a source. *named()* gives the files the tool's settings name, each with what it is to them, as "the main file the paper is built from".
    *rename_off()* says why rename and move are off, or None while they are on.
    *named_moving(moves)* is told of a rename or move that takes named files elsewhere, old path
    to new, before it is made: it raises an HTTP error to refuse it, or gives what names them at
    their new places once they are there. That raises an HTTP error when it cannot, and the move
    is undone."""

    def __init__(self, root: Path, broadcast: Callable[[dict], Awaitable[None]], *, noun: str, trash: Path,
                 listed: Callable[[str], bool], source: Callable[[], Callable[[str], bool]], named: Callable[[], dict[str, str]],
                 rename_off: Callable[[], str | None],
                 named_moving: Callable[[dict[str, str]], Callable[[], Awaitable[None]]]):
        self.root = root.resolve()
        self.trash = self.root / trash
        self.broadcast = broadcast
        self.noun = noun
        self.listed = listed
        self.source = source
        self.named = named
        self.rename_off = rename_off
        self.named_moving = named_moving
        self._searching = asyncio.Lock()
        self._empty_trash()

    def add_routes(self, app: web.Application) -> None:
        app.router.add_get("/files", self._list)
        app.router.add_get("/files/raw", self._raw)
        app.router.add_post("/files/upload", self._upload)
        app.router.add_post("/files/new", self._new)
        app.router.add_post("/files/rename", self._rename)
        app.router.add_post("/files/delete", self._delete)

    # ----- paths -----

    def handles(self, relative: PurePosixPath, folder: bool) -> bool:
        """Whether *relative*, a path in the folder, is one of its folders, with *folder*, or one
        of its files, as the module says."""
        if not relative.parts or any(_hidden(part) for part in relative.parts):
            return False
        return folder or self.listed(relative.as_posix())

    def _path(self, raw: object, *, exists: bool | None = True, folder: bool = False,
              allow_root: bool = False, link_itself: bool = False) -> Path:
        """*raw* as a path inside the folder that the panel handles. *exists* True wants it
        there, False wants it free, None either. A path that is there is a folder or a file as
        it is, and one that is not is a folder when *folder* says so. With *link_itself*, a
        link is the link, for a delete or a rename, which never read or write through it.
        Otherwise what it points to must be one of the folder's files too."""
        if not isinstance(raw, str):
            raise web.HTTPBadRequest(text="path is required")
        relative = PurePosixPath(raw.strip().rstrip("/"))
        if relative.is_absolute() or ".." in relative.parts or "\\" in raw:
            raise web.HTTPBadRequest(text=f"path must be relative to the {self.noun}")
        if not relative.parts:
            if allow_root:
                return self.root
            raise web.HTTPBadRequest(text="path is required")
        path = self.root / relative
        there = path.exists() or path.is_symlink()
        if there:
            folder = path.is_dir() and not path.is_symlink()
        real = path.parent.resolve() / path.name if link_itself else path.resolve()
        try:
            real_relative = PurePosixPath(real.relative_to(self.root).as_posix())
        except ValueError:
            raise NotHandled(text=f"path must stay inside the {self.noun}") from None
        if not (self.handles(relative, folder) and self.handles(real_relative, folder)):
            raise NotHandled(text=f"{relative} is none of the {self.noun}'s {'folders' if folder else 'files'}")
        if exists is True and not there:
            raise web.HTTPNotFound(text=f"not found: {raw}")
        if exists is False and there:
            raise web.HTTPConflict(text=f"already exists: {raw}")
        return path

    def _relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _named_in(self, path: Path) -> dict[str, str]:
        """The files the settings name that are *path* or lie in it, with what each is to them."""
        here = PurePosixPath(self._relative(path))
        return {name: what for name, what in self.named().items()
                if PurePosixPath(name) == here or here in PurePosixPath(name).parents}

    async def _changed(self) -> None:
        await self.broadcast({"type": "files_changed"})

    # ----- handlers -----

    async def _list(self, request: web.Request) -> web.Response:
        """What the folder ``?dir=``, or the whole folder without it, holds itself: its folders and
        files, each file marked with whether the page opens it itself, and how many more there are
        past LISTED_MOST. The page asks for each folder it shows open, so a project's data is read
        only where the reader looks. ``entries`` is None for a folder that is not there any more.
        The whole folder comes with why rename and move are off, or None while they are on, and
        where the trash is and how many days it keeps what is deleted. With ``?find=`` words, the
        files and folders anywhere below that have them in their name (_found)."""
        words = request.query.get("find", "").strip()
        if words:
            return web.json_response(await self._found(request, words))
        folder = self._path(request.query.get("dir", ""), exists=None, folder=True, allow_root=True)
        entries, more = None, 0
        if folder.is_dir():
            entries, more = await asyncio.to_thread(self._held, folder)
        answer = {"entries": entries, "more": more}
        if folder == self.root:
            self._empty_trash()
            answer |= {"root": self.root.name, "rename_off": self.rename_off(),
                       "trash": self._relative(self.trash), "trash_days": TRASH_DAYS}
        return web.json_response(answer)

    def _shown(self, folder: str, inside: str) -> list[os.DirEntry]:
        """What the panel lists of *folder*, folders first and then by name. Its path in the panel's
        folder is *inside*, which ends with a slash. The panel handles the folder, so of each path
        only its last name is left to judge (handles)."""
        try:
            with os.scandir(folder) as found:
                children = [child for child in found if not _hidden(child.name)]
        except OSError:
            return []
        return [child for child in sorted(children, key=lambda child: (not child.is_dir(), child.name.lower()))
                if child.is_dir(follow_symlinks=False) or self.listed(f"{inside}{child.name}")]

    @staticmethod
    def _entry(child: os.DirEntry, inside: str, source: Callable[[str], bool]) -> dict:
        path, is_dir = f"{inside}{child.name}", child.is_dir(follow_symlinks=False)
        entry = {"path": path, "dir": is_dir, "link": child.is_symlink()}
        if not is_dir:
            entry["source"] = source(path)
            try:
                entry["size"] = child.stat().st_size
            except OSError:
                entry["size"] = None
        return entry

    def _held(self, folder: Path) -> tuple[list[dict], int]:
        """The entries of *folder* itself, LISTED_MOST of them at most, and how many more it holds."""
        inside = "" if folder == self.root else f"{self._relative(folder)}/"
        shown, source = self._shown(str(folder), inside), self.source()
        return [self._entry(child, inside, source) for child in shown[:LISTED_MOST]], max(0, len(shown) - LISTED_MOST)

    async def _found(self, request: web.Request, words: str) -> dict:
        """The files and folders with *words* in their name, in either case of letters, FOUND_MOST
        of them at most, and whether there may be more. This walks every folder, which takes
        minutes where a project keeps its data on a slow disk, so one search runs at a time and
        ends once the page that asked has gone or asked for other words."""
        def left() -> bool:
            return request.transport is None or request.transport.is_closing()

        async with self._searching:
            entries = await asyncio.to_thread(self._walk, words.lower(), left)
        return {"entries": entries[:FOUND_MOST], "more": len(entries) > FOUND_MOST}

    def _walk(self, words: str, left: Callable[[], bool]) -> list[dict]:
        """The entries _found gives and one more when there are, a folder's own before what the
        folders in it hold, so the nearest come first."""
        entries: list[dict] = []
        source, folders = self.source(), deque([(str(self.root), "")])
        while folders and len(entries) <= FOUND_MOST and not left():
            folder, inside = folders.popleft()
            for child in self._shown(folder, inside):
                if words in child.name.lower():
                    entries.append(self._entry(child, inside, source))
                if child.is_dir(follow_symlinks=False):
                    folders.append((child.path, f"{inside}{child.name}/"))
        return entries

    async def _raw(self, request: web.Request) -> web.StreamResponse:
        path = self._path(request.query.get("path"))
        if not path.is_file():
            raise web.HTTPNotFound(text="not a file")
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        inline = path.suffix.lower() in VIEWABLE
        name = path.name.replace('"', "")
        headers = {"Cache-Control": "no-cache",
                   "Content-Disposition": f'{"inline" if inline else "attachment"}; filename="{name}"',
                   "X-Content-Type-Options": "nosniff"}
        if path.suffix.lower() == ".svg":
            headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"
        return web.FileResponse(path, headers={**headers, "Content-Type": kind})

    async def _upload(self, request: web.Request) -> web.Response:
        """multipart: ``dir`` first, then for each file a ``path`` part, its path inside a
        dropped folder or its name, and its ``file`` part. A name already there is replaced
        only with ``replace`` set to 1 before the files. A file that is none of the folder's, as
        the .DS_Store in a folder from a Mac, is left out, and the answer names the files left
        out beside those saved. The other pages hear of what was saved, also when a later file
        ends the upload with an error."""
        reader = await request.multipart()
        folder = self.root
        replace = False
        named = None
        saved: list[str] = []
        skipped: list[str] = []
        total = 0
        try:
            while (part := await reader.next()) is not None:
                if part.name == "dir":
                    folder = self._path(await part.text(), folder=True, allow_root=True)
                    if not folder.is_dir():
                        raise web.HTTPBadRequest(text="dir is not a folder")
                elif part.name == "replace":
                    replace = (await part.text()) == "1"
                elif part.name == "path":
                    named = await part.text()
                elif part.name == "file" and (named or part.filename):
                    relative = PurePosixPath((named or part.filename).replace("\\", "/"))
                    named = None
                    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                        raise web.HTTPBadRequest(text="a file's path must stay inside the folder")
                    # A dropped folder sends its files with their paths inside it.
                    wanted = (PurePosixPath(self._relative(folder)) / relative).as_posix()
                    try:
                        target = self._path(wanted, exists=None)
                    except NotHandled:
                        skipped.append(wanted)
                        continue
                    if target.exists() and (not replace or target.is_dir()):
                        raise web.HTTPConflict(text=f"already exists: {self._relative(target)}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    # A new file of its own beside the target: a name known beforehand could be
                    # a link someone left there, and the upload would be written through it.
                    handle, staged = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".upload")
                    temp = Path(staged)
                    try:
                        with os.fdopen(handle, "wb") as out:
                            while chunk := await part.read_chunk(1 << 16):
                                total += len(chunk)
                                if total > MAX_UPLOAD:
                                    raise web.HTTPRequestEntityTooLarge(max_size=MAX_UPLOAD, actual_size=total)
                                out.write(chunk)
                        await asyncio.to_thread(shared_file.replace, temp, target)
                    finally:
                        temp.unlink(missing_ok=True)
                    saved.append(self._relative(target))
        finally:
            if saved:
                await self._changed()
        return web.json_response({"saved": saved, "skipped": skipped})

    async def _new(self, request: web.Request) -> web.Response:
        body = await request.json()
        path = self._path(body.get("path"), exists=False, folder=bool(body.get("dir")))
        if body.get("dir"):
            path.mkdir(parents=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        await self._changed()
        return web.json_response({"path": self._relative(path)})

    async def _rename(self, request: web.Request) -> web.Response:
        """``{from, to}``: a new name, or a move into another folder, under which a file stays
        one of the folder's. Files the settings name that it takes elsewhere are named at their
        new places, or the move is refused, as the tool says (named_moving)."""
        if (off := self.rename_off()) is not None:
            raise web.HTTPConflict(text=off)
        body = await request.json()
        source = self._path(body.get("from"), link_itself=True)
        folder = source.is_dir() and not source.is_symlink()
        target = self._path(body.get("to"), exists=False, folder=folder)
        if folder and target.resolve().is_relative_to(source.resolve()):
            raise web.HTTPBadRequest(text="a folder cannot go inside itself")
        here, there = PurePosixPath(self._relative(source)), PurePosixPath(self._relative(target))
        moves = {name: (there / PurePosixPath(name).relative_to(here)).as_posix() for name in self._named_in(source)}
        name_them = self.named_moving(moves) if moves else None
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)
        if name_them is not None:
            try:
                await name_them()
            except web.HTTPException:
                target.rename(source)
                raise
        await self._changed()
        return web.json_response({"path": self._relative(target)})

    async def _delete(self, request: web.Request) -> web.Response:
        """Move a file or a folder into the trash. A file the settings name, and a folder holding
        one, stay."""
        body = await request.json()
        path = self._path(body.get("path"), link_itself=True)
        if named := self._named_in(path):
            name, what = next(iter(named.items()))
            here = PurePosixPath(self._relative(path))
            said = f"{name} is {what}" if PurePosixPath(name) == here else f"{here} holds {name}, {what}"
            raise web.HTTPConflict(text=f"{said}, so it is not deleted")
        # A folder of its own for each delete, named by the time: two deletes of one name in
        # the same second must not land on each other, or the first would be lost.
        self.trash.mkdir(parents=True, exist_ok=True)
        trash = Path(tempfile.mkdtemp(dir=self.trash, prefix=time.strftime("%Y%m%d-%H%M%S-")))
        kept = trash / self._relative(path)
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(kept))
        self._empty_trash()
        await self._changed()
        return web.json_response({"trash": kept.relative_to(self.root).as_posix()})

    def _empty_trash(self, now: float | None = None) -> None:
        """Remove what was deleted more than TRASH_DAYS ago, by the time each delete's
        folder was made."""
        limit = (time.time() if now is None else now) - TRASH_DAYS * 86400
        try:
            folders = list(self.trash.iterdir())
        except OSError:
            return
        for folder in folders:
            try:
                if folder.is_dir() and not folder.is_symlink() and folder.stat().st_mtime < limit:
                    shutil.rmtree(folder)
            except OSError:
                continue
