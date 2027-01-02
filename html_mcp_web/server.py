"""aiohttp server for reviewing project HTML artifacts."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import fnmatch
import functools
import hashlib
import html
import json
import logging
import mimetypes
import math
import os
import posixpath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Iterator
from urllib.parse import quote, unquote, urlencode

import yaml
from aiohttp import WSCloseCode, WSMsgType, web

from .comments import (
    WRITER,
    Comment,
    CommentStore,
    SourceAnchor,
    SuggestedEdit,
    anchor_from_dict,
    capture_source_anchor,
    locate_fragments,
    swap_fragments,
    waiting,
)
from .config import (
    DEFAULT_CONFIG_NAME,
    ArtifactConfig,
    Config,
    DuplicateNameError,
    FILE_FORMATS,
    alias_file_name,
    artifact_address,
    cannot_name_an_artifact,
    find_alias,
    get_content_file,
    NEUTRAL,
    guideline_files_for,
    guideline_folders_for,
    now_a_file,
    get_main_file,
    get_project_dir,
    get_builder_dir,
    get_template_dir,
    load_config,
    nfc,
    remove_artifact,
    resolve_on_disk,
    with_file,
    write_bytes_atomically,
)
from . import banned_words
from . import chrome
from . import page_token
from .pdf_export import print_artifact_pdf, print_figure_pdf
from . import __version__
from .docx_export import export_docx
from .hwpx_export import export_hwpx
from .pptx_export import export_pptx
from .shared import accounts, shared_file
from .shared.calls import Calls
from .shared.files_panel import FilesPanel
from .shared.own_pages import only_its_own_pages
from .shared.page_modules import module_links
from .shared.update import Update
from .tool import TOOL
from .space import (
    intersection,
    maximal_free_regions,
    union_area,
    union_bbox,
    validated_space_pages,
)
from .source_place import locate, shown_text
from .watcher import Watcher

logger = logging.getLogger(__name__)


PRINT_PAGE_SIZES = {"slides": "13.333in 7.5in", "report": "A4 portrait", "document": "A4 portrait"}
# Kept by the browser and asked about at each use: unchanged, it is not sent again.
NO_CACHE = {"Cache-Control": "no-cache"}
KEPT_FOR_GOOD = {"Cache-Control": "public, max-age=31536000, immutable"}
# What the file panel lists beside the files the watch patterns name: the pictures and PDFs a
# reader opens there, whatever the page reloads for.
PANEL_ALSO = ("*.pdf", "*.png", "*.jpg", "*.jpeg", "*.gif", "*.svg", "*.webp")
# A thread's status is the reviewer's to set, from the page, once the reply and the edit
# have been read: an agent that closed its own work hid the reasoning it is judged by,
# and a rule that only the instructions carried was read by some sessions and not others.
STATUS_FROM_PAGE = ("an agent does not change a thread's status: reply, record the edited files and "
                    "leave it open; the reviewer resolves, archives or reopens it from the page")
STATUSES = ("open", "resolved", "archived")


def _attachment(name: str) -> str:
    """A Content-Disposition for *name*: the plain filename when it is ASCII, its quotes and
    backslashes as underscores, else "document" with the name's extension (document.docx,
    document.hwpx, document.pptx), and the UTF-8 name in filename* for a browser that reads it."""
    plain = re.sub(r'["\\]', "_", name) if name.isascii() else f"document{Path(name).suffix}"
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"


# How long an export waits for a program that holds the old file open (on Windows, Word or Hangul).
REPLACE_SECONDS = 1.0


def _replace(source: Path, target: Path) -> None:
    """``os.replace(source, target)``, tried again for REPLACE_SECONDS when the system refuses
    with PermissionError, as Windows does while another program holds *target* open; then an
    error that names the file."""
    deadline = time.monotonic() + REPLACE_SECONDS
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError as error:
            if time.monotonic() >= deadline:
                raise PermissionError(
                    f"{target.name} is in use by another program; close it and export again") from error
            time.sleep(0.02)


def _written_whole(write: Callable[[str, Path, Path], dict[str, Any]]) -> Callable[[str, Path, Path], dict[str, Any]]:
    """*write* (url, out, project_dir) made to write beside *out* and move the file over it, so
    a reader opening *out* during an export finds the old file or the new one, whole. A failed
    write leaves neither the file beside it nor a folder made for it."""
    def written(url: str, out: Path, project_dir: Path) -> dict[str, Any]:
        # Deepest first, so each is empty once the one inside it is gone.
        made = [folder for folder in (out.parent, *out.parent.parents) if not folder.exists()]
        out.parent.mkdir(parents=True, exist_ok=True)
        temporary = out.with_name(f".{uuid.uuid4().hex}.tmp")
        try:
            report = write(url, temporary, project_dir)
            _replace(temporary, out)
        except BaseException:
            temporary.unlink(missing_ok=True)
            for folder in made:
                try:
                    folder.rmdir()
                except OSError:
                    break
            raise
        return {**report, "path": str(out)}
    return written


PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


class ChildFailed(Exception):
    """A received file's export or import whose process ended without an answer."""


# The files an import writes in its artifact's folder, and the build beside them.
IMPORT_WRITES = ("received.docx", "received.hwpx", "received.json", "media", "content.html", "document.html",
                 "document.docx", "document.hwpx", "received.pptx", "document.pptx")
#: What /_editors/ answers each page of the editors with: nothing outside this server, scripts only
#: from it (the editors' WebAssembly compiled), pictures, fonts and fetches of its own or the
#: page's data: and blob: URLs, and no plug-ins. Each directive is named, so none falls back to
#: another's sources, but frame-ancestors: it asks of every page around, and the review page may be
#: held by one of another address, such as a dashboard's; an editor hears only a page of its own
#: address right around it (editors/apps/protocol.js). Both app pages carry their own <style>, and
#: the editors set styles from script.
EDITORS_CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; "
               "img-src 'self' data: blob:; font-src 'self' data: blob:; connect-src 'self' data: blob:; "
               "object-src 'none'; frame-src 'self'; base-uri 'none'; form-action 'self'")
#: ONLYOFFICE makes its panels' templates into functions as it runs. Nothing goes out all the same.
OFFICE_CSP = EDITORS_CSP.replace("'wasm-unsafe-eval'", "'unsafe-eval'")


def _taken_back(config_path: Path, alias: str, target: Path, made: list[Path], kind: str) -> None:
    """Take back what an import that ended without an answer may have left, and nothing else:
    its folder *target*, then each folder of *made* (those it would make, deepest first) that is
    left empty, and the config entry *alias* whose files are in *target*. A stopped import takes
    itself back; one killed outright cannot. Whatever else was written meanwhile, in artifacts/
    or the config, stays."""
    if made:
        shutil.rmtree(target, ignore_errors=True)
        for folder in made[1:]:
            try:
                folder.rmdir()
            except OSError:
                break
    else:
        # The folder was there, empty: only what an import writes is taken out of it.
        for name in IMPORT_WRITES:
            path = target / name
            with contextlib.suppress(OSError):
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
    with contextlib.suppress(OSError, ValueError):
        remove_artifact(config_path, alias, target)
    # A native import's revisions, which the import would have taken back itself; those of an artifact
    # of that name before are set aside, where the import did not come to it.
    from .native.revisions import Revisions

    with contextlib.suppress(OSError):
        Revisions(config_path.parent, alias, kind).clear()


#: The steps of drawing one page of a received file in its editor's page (the app at /_editors/),
#: in a headless browser. A page of the same origin holds the app in a frame, as the review page
#: does, and speaks its protocol (editors/apps/protocol.js): it waits for "ready", posts the file
#: with "load" and waits for "loaded", so a page is never taken from what the editor showed before
#: the file. Then the page is found in the frame; each answers null while the editor is drawing.
_NATIVE_HOST = """
const [src] = arguments;
window.said = [];
addEventListener('message', (event) => {
  if (event.origin === location.origin && event.data && typeof event.data.type === 'string') {
    window.said.push(event.data.type === 'failed' ? `failed: ${event.data.message}` : event.data.type);
  }
});
const frame = document.createElement('iframe');
frame.src = src;
frame.style.cssText = 'position: fixed; left: 0; top: 0; border: 0; width: 1280px; height: 1800px; background: #fff';
document.body.replaceChildren(frame);
return true;
"""
_NATIVE_LOAD = """
const [address, name, signal] = arguments;
const bytes = new Uint8Array(await (await fetch(address, {signal})).arrayBuffer());
document.querySelector('iframe').contentWindow.postMessage({type: 'load', bytes, revision: 1, name}, location.origin);
return bytes.length;
"""
_NATIVE_FIND = {
    # eigenpal lays every page out at once, and fills a page's content once it is in sight.
    "docx": """
const [n] = arguments;
const frame = document.querySelector('iframe');
const doc = frame.contentDocument;
const pages = doc.querySelectorAll('.docx-page');
if (!pages.length) return null;
if (n > pages.length) return {count: pages.length};
const page = pages[n - 1];
page.scrollIntoView({block: 'start'});
await new Promise((done) => setTimeout(done, 400));
if (!page.querySelector('.docx-page-content')) return null;
const outer = frame.getBoundingClientRect();
const box = page.getBoundingClientRect();
// Still being laid out: asked again.
if (!box.width || !box.height) return null;
return {count: pages.length, box: [outer.x + box.x, outer.y + box.y, box.width, box.height]};
""",
    # rhwp-studio draws only the pages in sight, each a canvas placed at its top in the scrolled
    # content: the tops seen while the view moves down give the pages in order.
    "hwp": """
const [n] = arguments;
const frame = document.querySelector('iframe');
const inner = frame.contentDocument && frame.contentDocument.querySelector('iframe');
const studio = inner && inner.contentDocument;
const view = studio && studio.getElementById('scroll-container');
if (!view || !studio.querySelector('canvas.document-page-canvas')) return null;
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const tops = new Set();
let top = null;
for (let y = 0; ; y += view.clientHeight / 2) {
  view.scrollTop = y;
  await wait(150);
  for (const canvas of studio.querySelectorAll('canvas.document-page-canvas')) tops.add(parseFloat(canvas.style.top));
  const sorted = [...tops].sort((a, b) => a - b);
  if (sorted.length >= n) { top = sorted[n - 1]; break; }
  if (y + view.clientHeight >= view.scrollHeight) return {count: sorted.length};
}
view.scrollTop = Math.max(0, top - 10);
await wait(800);
const canvas = [...studio.querySelectorAll('canvas.document-page-canvas')].find((c) => parseFloat(c.style.top) === top);
if (!canvas || !canvas.hasAttribute('data-rhwp-rendered-zoom')) return null;
const outer = frame.getBoundingClientRect();
const middle = inner.getBoundingClientRect();
const box = canvas.getBoundingClientRect();
if (!box.width || !box.height) return null;
return {count: tops.size, box: [outer.x + middle.x + box.x, outer.y + middle.y + box.y, box.width, box.height]};
""",
}
#: How long the editor may take to open the file and draw the page, all told: well inside the 120 s
#: the agent's client waits for an answer. Past it the browser is stopped.
NATIVE_PAGE_SECONDS = 60.0


def _native_png(url: str, address: str, name: str, app: str, page: int, dpi: int, gray: bool,
                stop: dict[str, Callable[[], None]]) -> bytes | int:
    """The PNG of page *page* of the file at *address*, drawn by the editor's page at *url*; or the
    number of pages, when the file has fewer (said twice, a second apart, as a long file is still
    being laid out). Everything happens within NATIVE_PAGE_SECONDS: each script is given up at the
    deadline, its fetch aborted, and *stop*["kill"] stops the browser for a caller that stops
    waiting first."""
    deadline = time.monotonic() + NATIVE_PAGE_SECONDS
    late = TimeoutError(f"the editor did not draw page {page} within {NATIVE_PAGE_SECONDS:g} s")

    def run(script: str, *args):
        left = deadline - time.monotonic()
        if left <= 0:
            raise late
        # A script that never settles is given up at the deadline, in the page itself.
        try:
            return tab.execute_script(
                "const quit = new AbortController();"
                f"const timer = setTimeout(() => quit.abort(), {int(left * 1000)});"
                "return Promise.race([(async (...arguments_) => {" + script.replace("arguments", "arguments_")
                + "})(...arguments, quit.signal), new Promise((_, no) => quit.signal.addEventListener('abort', "
                "() => no(new Error('late'))))]).finally(() => clearTimeout(timer));", args)
        except RuntimeError:
            if time.monotonic() >= deadline - 0.05:
                raise late from None
            raise

    folder = chrome.profile("html_mcp_chrome_")
    process = chrome.start(folder, "--window-size=1280,1800", "about:blank")
    stop["kill"] = lambda: chrome.stop(process, folder)
    try:
        tab = chrome.Page(chrome.listening(process, folder))
        try:
            tab.call("Emulation.setDeviceMetricsOverride", width=1280, height=1800, deviceScaleFactor=dpi / 96,
                     mobile=False)
            # A plain page of this server holds the frame: the same origin, no script of its own (the
            # answer that there is no such editors file).
            tab.navigate(url.split("/apps/")[0] + "/holder")
            run(_NATIVE_HOST, url)

            def said(word: str) -> None:
                while True:
                    heard = run("return window.said;")
                    failed = next((line for line in heard if line.startswith("failed: ")), None)
                    if failed is not None:
                        raise RuntimeError(f"the editor {failed}")
                    if word in heard:
                        return
                    time.sleep(0.25)

            said("ready")
            run(_NATIVE_LOAD, address, name)
            said("loaded")
            counted = None
            while True:
                found = run(_NATIVE_FIND[app], page)
                if found is None:
                    time.sleep(0.5)
                    continue
                if "box" in found:
                    break
                if counted == found["count"]:
                    return counted
                counted = found["count"]
                time.sleep(1)
            if gray:
                tab.execute_script("document.documentElement.style.filter = 'grayscale(1)';")
            return tab.screenshot(found["box"])
        finally:
            tab.close()
    finally:
        chrome.stop(process, folder)
        chrome.remove(folder)


def _page_words(message: str) -> str:
    """An import's refusal for the page, which has no --name or --folder: another file name."""
    return re.sub(r"give (another )?--name( or --folder)?|give another --folder", "rename the file", message)


def comment_json(comment: Comment) -> dict[str, Any]:
    """A comment as the review page and the agent's tools read it: as stored, with stale on
    one whose source selection is no longer found, and awaits_agent on a thread holding
    words of the reviewer's that the agent has not answered."""
    data = comment.to_dict()
    if isinstance(comment.anchor, SourceAnchor) and comment.anchor.stale:
        data["stale"] = True
    if waiting(comment.thread):
        data["awaits_agent"] = True
    return data


def _set_config_key(path: Path, key: str, value: Any) -> None:
    """Set the top-level ``key: value`` line of a config, leaving every other line, comment and
    order as it was. The file is read and written as bytes, so its line endings stay."""
    lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
    ending = (lines[0][len(lines[0].rstrip("\r\n")):] if lines else "") or "\n"
    pattern = re.compile(rf"^{re.escape(key)}\s*:")
    found = [i for i, line in enumerate(lines) if pattern.match(line)]
    text = f"{key}: {json.dumps(value, ensure_ascii=False)}{ending}"
    for i in reversed(found[1:]):
        del lines[i]
    if found:
        lines[found[0]] = text
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += ending
        lines.append(text)
    path.write_bytes("".join(lines).encode("utf-8"))


def refusal(status: int, error: str) -> web.Response:
    return web.json_response({"error": error}, status=status)


def refused_as_json(handler: Callable[[Any, web.Request], Awaitable[web.StreamResponse]]):
    """A comment route, which refuses as JSON {"error": words} as the review page and the
    agent's tools read it, whatever part of the route refused."""
    @functools.wraps(handler)
    async def answer(self: Any, request: web.Request) -> web.StreamResponse:
        try:
            return await handler(self, request)
        except web.HTTPError as error:
            return refusal(error.status, error.text)
    return answer


async def json_object(request: web.Request) -> dict[str, Any] | None:
    """The request's JSON object, or None for a body that is not one."""
    try:
        data = await request.json()
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def strip_script_blocks(source: str) -> str:
    """Remove the speaker-script blocks a slides template emits after its pages."""
    return re.sub(r'\s*<div class="script-block">.*?</div>\s*</div>', "", source, flags=re.S)


# A fit error names the block that spills; these are the ones a reader answers either by
# trimming that block or by moving something to where the page still has room.
# Code spans and inline math, whose semicolons are their notation's own.
FLOORPLAN_NOT_PROSE = re.compile(r"`[^`]*`|\$\$.*?\$\$|\$[^$]*\$")


def floorplan_semicolons(path: Path) -> str | None:
    """Where a planning record uses a semicolon in its prose, as one note, or None.

    Fenced blocks, code spans, and $-delimited math are not prose. Math is recognised only
    within one line. A file that does not exist is not a problem: nothing asks for one here."""
    if not path.is_file():
        return None
    lines: list[int] = []
    fenced = False
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if not fenced and ";" in FLOORPLAN_NOT_PROSE.sub("", line):
            lines.append(number)
    if not lines:
        return None
    shown = ", ".join(str(number) for number in lines[:8]) + (f" and {len(lines) - 8} more" if len(lines) > 8 else "")
    return (f"{path.name} uses a semicolon on {'line' if len(lines) == 1 else 'lines'} {shown}. "
            "Write separate statements instead")


FIT_ERROR = re.compile(r"^page (\d+) .*?(?:overflows its content area|wastes its last line|exceeds the)")
# Base64 data of 1 KB or more, such as a skin's fonts and the images it repeats on every page.
# The review page loads it from an address of its own, so the browser keeps one copy across
# revisions instead of decoding it again inside every reloaded document.
SHAREABLE_DATA = re.compile(r"data:([\w.+/-]+);base64,([A-Za-z0-9+/=]{1024,})")
SCRIPT_ELEMENT = re.compile(r"<script\b.*?</script>", re.IGNORECASE | re.DOTALL)
# Room worth naming: tall enough to take a line of text and wide enough to hold one.
ROOM_CLEARANCE = 8.0
ROOM_MIN_WIDTH = 80.0
ROOM_MIN_HEIGHT = 20.0
ROOM_MAX_BOXES = 120


def room_for_errors(errors: list[str], space_pages: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The free rectangles on each page a fit error names, largest first.

    Reported beside the errors because the block that spills is not always the block to
    change: a page whose left column is 10px over may have 100px going spare under the
    right one.
    """
    pages = {page["number"]: page for page in space_pages}
    room: dict[str, list[dict[str, Any]]] = {}
    for error in errors:
        match = FIT_ERROR.match(error)
        if match is None:
            continue
        number = int(match.group(1))
        if str(number) in room or number not in pages:
            continue
        page = pages[number]
        scope_ref, scope = content_area(page)
        drawn = leaf_boxes(page, scope_ref)
        # The search over free rectangles grows steeply with the number of boxes, and this
        # runs inside the request that carries the whole measurement: a page that somehow
        # still arrives with hundreds of them is answered with the blocks one level down
        # rather than left to hold the server.
        if len(drawn) > ROOM_MAX_BOXES:
            children = page["children"] if scope_ref is None else page["nodes"][scope_ref]["children"]
            drawn = [(ref, page["nodes"][ref]["bbox"]) for ref in children]
        regions = maximal_free_regions(
            scope, [box for _, box in drawn], ROOM_CLEARANCE, ROOM_MIN_WIDTH, ROOM_MIN_HEIGHT)
        regions.sort(key=lambda box: box[2] * box[3], reverse=True)
        room[str(number)] = [
            {"bbox": [round(value, 2) for value in box],
             **({"below": ref} if (ref := block_above(box, drawn)) else {})}
            for box in regions[:3]
        ]
    return room


def content_area(page: dict[str, Any]) -> tuple[str | None, list[float]]:
    """The box on the page that content is written into.

    Measured against the whole page, the title bar and the body box fill it between them
    and nothing reads as free, while the room the writer can use is inside the body. The
    body is the largest top-level block that holds other blocks.
    """
    best: tuple[float, str] | None = None
    for ref in page["children"]:
        node = page["nodes"][ref]
        if not node["children"]:
            continue
        area = node["bbox"][2] * node["bbox"][3]
        if best is None or area > best[0]:
            best = (area, ref)
    if best is None:
        return None, page["bbox"]
    return best[1], page["nodes"][best[1]]["bbox"]


def leaf_boxes(page: dict[str, Any], scope_ref: str | None) -> list[tuple[str, list[float]]]:
    """What actually occupies the content area. A container is not an obstacle: its own box
    would cover the space its children leave between them.

    A figure, a table and a rendered formula are where the descent stops. Their insides are
    not places a block could be moved to, and a formula is built from hundreds of little
    spans: one page came to 719 boxes, and the free-region search, whose cost climbs steeply
    with them, held the server for minutes while no other request was served.
    """
    start = page["children"] if scope_ref is None else page["nodes"][scope_ref]["children"]
    found: list[tuple[str, list[float]]] = []
    stack = list(start)
    while stack:
        ref = stack.pop()
        node = page["nodes"][ref]
        whole = node["kind"] in ("object", "table") or "katex" in node["element"]
        if node["children"] and not whole:
            stack.extend(node["children"])
        else:
            found.append((ref, node["bbox"]))
    return found


def block_above(box: list[float], drawn: list[tuple[str, list[float]]]) -> str | None:
    """The block sitting directly over a free rectangle, which is what makes the rectangle
    findable on the page: "under the right column" rather than a pair of numbers."""
    left, top, width, _ = box
    best: tuple[float, str] | None = None
    for ref, (cx, cy, cw, ch) in drawn:
        overlap = min(left + width, cx + cw) - max(left, cx)
        gap = top - (cy + ch)
        if overlap < width / 2 or gap < 0 or gap > 40:
            continue
        if best is None or gap < best[0]:
            best = (gap, ref)
    return None if best is None else best[1]


def artifact_text(path: Path) -> str:
    """The artifact's readable text on one line, for comparing against anchor quotes."""
    source = path.read_text(encoding="utf-8")
    source = re.sub(r"<(script|style)\b.*?</\1>", " ", source, flags=re.S | re.I)
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", source)).split())


def pdf_reader():
    """PyMuPDF, with its messages sent to stderr. It writes them to stdout by default, and
    this server runs inside the MCP server's process, whose stdout carries JSON-RPC: a notice
    printed there, a newer release's warning about the old `fitz` name, broke the client's
    reading of the stream.

    Since version 2, importing it also loads its page analysis and its Markdown writer, and with
    them numpy and onnxruntime, which start threads for every core. Nothing here uses either. It
    goes on without a part whose import fails, so the two fail while it is imported, and only then."""
    left_out = [name for name in ("pymupdf.layout", "pymupdf4llm") if name not in sys.modules]
    for name in left_out:
        sys.modules[name] = None  # type: ignore[assignment]
    try:
        import pymupdf
    finally:
        for name in left_out:
            sys.modules.pop(name, None)
    pymupdf.set_messages(stream=sys.stderr)
    return pymupdf


def page_numbers(spec: str, count: int) -> list[int]:
    """The pages a spec such as "47-69" or "47-52,57,62-63" names, in order, each once."""
    numbers: list[int] = []
    for part in spec.split(","):
        first, _, last = part.strip().partition("-")
        try:
            span = range(int(first), int(last or first) + 1)
            if not span:
                raise ValueError
        except ValueError as error:
            raise web.HTTPBadRequest(text=f"pages {spec!r}: {part.strip()!r} is not a page or a range like 47-69") from error
        if span[0] < 1 or span[-1] > count:
            raise web.HTTPBadRequest(text=f"pages {spec!r}: {part.strip()!r} is not within 1..{count}")
        numbers.extend(number for number in span if number not in numbers)
    return numbers


def page_pngs(pdf: bytes, spec: str | None, dpi: int, gray: bool) -> Iterator[tuple[int, bytes]]:
    """The pages of a printed artifact that spec names, or every page, each with its
    number as a png."""
    pymupdf = pdf_reader()
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        numbers = page_numbers(spec, doc.page_count) if spec is not None else range(1, doc.page_count + 1)
        colorspace = pymupdf.csGRAY if gray else pymupdf.csRGB
        for number in numbers:
            yield number, doc[number - 1].get_pixmap(dpi=dpi, colorspace=colorspace).tobytes("png")


def artifact_css_version(static_dir: Path) -> int:
    css = static_dir / "artifact.css"
    return int(css.stat().st_mtime) if css.is_file() else 0


def artifact_html(main_file: Path, layout: str, static_dir: Path, for_print: bool = False) -> str:
    """The main file as the review page shows it and the printer prints it: its links read
    from the project folder, with the page size and the review's own styles."""
    source = main_file.read_text(encoding="utf-8")
    if for_print:
        # Speaker scripts are screen-only. Hiding them with CSS is not enough for the
        # printer: a hidden block between pages made the printing browser drop the
        # background layer of the page before it, so the print copy carries no script
        # blocks at all.
        source = strip_script_blocks(source)
    page_size = PRINT_PAGE_SIZES[layout]
    # Every address is from where the page is, <root>/artifacts/<alias>/artifact, so a proxy may show
    # the review page under a path of its own. Those after <base> are from the project folder's.
    # The pages are made for light, and artifact.css says so with `color-scheme: only light`,
    # which keeps a browser's own dark painting off. Samsung Internet does not read that and
    # paints any page dark that does not name the dark scheme in this tag, so the tag names
    # both. The style sheet still decides what is drawn: light.
    head_content = (
        '<meta name="color-scheme" content="light dark">'
        '<base href="../../project/">'
        f'<link rel="stylesheet" href="../static/artifact.css?v={artifact_css_version(static_dir)}">'
        f'<style id="html-mcp-page-style">@page {{ size: {page_size}; margin: 0; }}</style>'
    )
    source = re.sub(
        r"(<html\b)([^>]*>)",
        rf'\1 data-html-mcp-layout="{layout}"\2',
        source,
        count=1,
        flags=re.IGNORECASE,
    )
    if re.search(r"<head\b", source, flags=re.IGNORECASE):
        return re.sub(r"(<head\b[^>]*>)", rf"\1{head_content}", source, count=1, flags=re.IGNORECASE)
    return f"{head_content}{source}"


# The folders of static whose files' newest change is the tag the page names them under.
TAGGED = ("", "shared", "page")


def kept_file(target: Path, headers: dict[str, str]) -> web.FileResponse:
    """The file at *target*, which compress() may send compressed."""
    response = web.FileResponse(target, headers=headers)
    response["file"] = target
    return response


def static_file(static_dir: Path, name: str, tag: str | None = None) -> web.FileResponse:
    # The tag names a moment rather than a directory: the file beneath it is the one
    # in the static directory, whatever tag was asked for.
    target = (static_dir / re.sub(r"^v\d+/", "", name)).resolve()
    if not target.is_relative_to(static_dir.resolve()) or not target.is_file():
        raise web.HTTPNotFound()
    # A file the tag counts is another address once it changes, so the browser keeps it: asked for
    # again one by one, the page's modules took seconds on a phone's line at every reload. Not
    # while the tag is seconds old, when a second change may still leave it as it is.
    settled = tag is not None and name.startswith(f"{tag}/") and time.time() - int(tag[1:]) > 5
    counted = target.parent in [(static_dir / folder).resolve() for folder in TAGGED]
    return kept_file(target, KEPT_FOR_GOOD if settled and counted else NO_CACHE)


@functools.lru_cache(maxsize=8)
def name_matcher(patterns: tuple[str, ...]) -> Callable[[str], bool]:
    """Whether a path in the project, or its name, matches one of *patterns*, as fnmatch tells
    it for each pattern, in one pass: the file panel asks it of every file in the project."""
    compiled = re.compile("|".join(fnmatch.translate(os.path.normcase(pattern)) for pattern in patterns))
    return lambda path: bool(compiled.match(os.path.normcase(path.rsplit("/", 1)[-1]))
                             or compiled.match(os.path.normcase(path)))


def project_file(project_dir: Path, path: str) -> web.FileResponse:
    try:
        target = resolve_on_disk(project_dir, path).resolve()
    except DuplicateNameError as error:
        raise web.HTTPConflict(text=str(error)) from error
    if not target.is_relative_to(project_dir) or not target.is_file():
        raise web.HTTPNotFound()
    # Judged by where the path leads, in any case of its letters: macOS and Windows take
    # .HTML-MCP-WEB for the same folder, and Windows a backslash for a slash.
    if target.relative_to(project_dir).parts[0].casefold() in (DEFAULT_CONFIG_NAME, ".html-mcp-web"):
        raise web.HTTPNotFound()
    return kept_file(target, NO_CACHE)


# What is worth compressing on its way: a picture, a .woff2 or a PDF is compressed already. The editors'
# .ttf fonts and WebAssembly go down by half, once for each bundle, as the browser keeps them.
COMPRESSED_TYPES = ("text/", "application/json", "application/javascript", "image/svg+xml", "font/ttf", "application/wasm")
# What a file is answered with also when it goes compressed.
KEPT_HEADERS = ("Cache-Control", "Content-Security-Policy", "X-Content-Type-Options")
# Python's own table of endings, as aiohttp's FileResponse has. The system's is not asked: Windows'
# registry often has .js as text/plain, and a browser runs no module sent as that.
FILE_TYPES = mimetypes.MimeTypes()
FILE_TYPES.add_type("font/ttf", ".ttf")


@web.middleware
async def compress(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
    """Compress what is text and more than a packet long, for a browser that takes it: a deck of
    760 KB is 150 KB on the line."""
    response = await handler(request)
    if response.prepared or request.method != "GET" or "gzip" not in request.headers.get("Accept-Encoding", ""):
        return response
    if isinstance(response, web.FileResponse):
        kind = FILE_TYPES.guess_type(request.path)[0] or response.headers.get("Content-Type", "")
        if "file" not in response or "Range" in request.headers or not (kind.startswith(COMPRESSED_TYPES) or "pressed" in response):
            return response
        # Answered here and not by aiohttp's FileResponse, which with compression on ends a 304
        # with the end of a compressed body, and the browser's next reply on that connection broke.
        path: Path = response["file"]
        at = path.stat()
        mark = f"{at.st_mtime_ns:x}-{at.st_size:x}"
        headers = {**{name: response.headers[name] for name in KEPT_HEADERS if name in response.headers},
                   "ETag": f'"{mark}"', "Vary": "Accept-Encoding"}
        if any(tag.value == mark for tag in request.if_none_match or ()):
            return web.Response(status=304, headers=headers)
        pressed: Path | None = response.get("pressed")
        body = await asyncio.to_thread((pressed or path).read_bytes)
        response = web.Response(body=body, headers={**headers, "Content-Type": kind})
        if pressed is not None:
            response.headers["Content-Encoding"] = "gzip"
            return response
    elif not (isinstance(response, web.Response) and isinstance(response.body, bytes) and len(response.body) > 1400
              and response.content_type.startswith(COMPRESSED_TYPES)):
        return response
    response.headers["Vary"] = "Accept-Encoding"
    response.enable_compression(web.ContentCoding.gzip)
    return response


@dataclass
class ArtifactRuntime:
    alias: str
    config: ArtifactConfig
    main_file: Path
    content_file: Path | None
    template_dir: Path | None
    store: CommentStore
    # The project folder, which image paths are read from.
    project_dir: Path | None = None
    build_error: str | None = None
    # Whether the last build ran past BUILD_SECONDS and was stopped.
    build_timed_out: bool = False
    revision: int = 1
    layout_revision: int | None = None
    layout_errors: list[str] = field(default_factory=list)
    layout_warnings: list[str] = field(default_factory=list)
    layout_room: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    space_revision: int | None = None
    # The tag of the page code that made the stored result. The page code is the checker,
    # and a result kept after it changed went on answering for a revision nobody edited:
    # a deck saved seconds before new rules arrived reported no errors under them.
    layout_static: str | None = None
    # The lists of banned words the stored result was made with.
    layout_banned: list[dict[str, Any]] = field(default_factory=list)
    # The token of the server's own layout check while it runs. Only a report carrying it
    # is recorded: browsers measure a few pixels apart, and a review page on another engine
    # or pixel ratio turned the same content's result from overflowing to clean and back.
    check_token: str | None = None
    # What the files looked like when this revision was made. A watcher can stop
    # delivering events without saying so, and then everything downstream, the layout
    # check included, goes on describing a file nobody has read since.
    seen_content: tuple[int, int] | None = None
    seen_main: tuple[int, int] | None = None
    # The content as the last build read it.
    built_from: tuple[int, int] | None = None
    space_pages: list[dict[str, Any]] = field(default_factory=list)
    # The documents last served to review pages, oldest first, by digest: each with the data
    # it loads by address. A review page puts the edited pages of a revision into the
    # document it shows, and reads that document again to compare it with the revision:
    # the pages it keeps go on loading data named in the earlier document.
    served: dict[str, tuple[str, dict[str, tuple[str, bytes]]]] = field(default_factory=dict)
    # The main file's stamp and the artifact stylesheet's version the newest one was made from.
    served_from: tuple[tuple[int, int] | None, int] | None = None

    def digest(self) -> str | None:
        # None means the file is gone. is_file() alone cannot promise the read: the file
        # can be renamed away between the check and it, which is exactly when this runs
        # (the reviewer reorganising while the server answers).
        try:
            return hashlib.sha256(self.main_file.read_bytes()).hexdigest()
        except FileNotFoundError:
            return None

    def missing_file(self) -> str:
        # For a templated artifact the file to write is the content and the main file is
        # built from it; named after the main file, the error sent a reader after a build.
        if self.content_file is not None and not self.content_file.is_file():
            return (f"content file not found: {self.content_file} "
                    f"(the template builds {self.main_file} from it)")
        return f"HTML artifact not found: {self.main_file}"

    def state(self) -> dict[str, Any]:
        comments = self.store.list()
        comment_counts = {status: sum(comment.status == status for comment in comments) for status in STATUSES}
        data: dict[str, Any] = {
            "layout": self.config.layout,
            "main_file": self.config.main,
            "edit_file": self.config.content if self.content_file is not None else self.config.main,
            # A main file can be missing mid-session: the reviewer renaming it, a build not
            # run yet. That is this artifact's problem, reported on this artifact, and must
            # not take the whole project's server down with it; the watcher picks the file
            # up when it appears and the next state carries a digest again.
            "artifact_digest": (made := self.digest()),
            **({} if made is not None else {"error": self.missing_file()}),
            "revision": self.revision,
            "layout_check": {
                "checked_revision": self.layout_revision,
                "errors": list(self.layout_errors),
                "warnings": list(self.layout_warnings),
                # Where the page still has room, for the pages the errors name. A fit error
                # says which block spills, and a reader who only has that trims it; the
                # room may be in the other column.
                "room": {page: list(regions) for page, regions in self.layout_room.items()},
            },
            "space_revision": self.space_revision,
            "comment_counts": comment_counts,
            # The format of the file an imported document was made from, which it exports to alone.
            "received": Path(self.config.received).suffix[1:] if self.config.received else None,
        }
        if self.config.content is not None:
            data["template"] = self.config.template
            data["content_file"] = self.config.content
            data["template_dir"] = str(self.template_dir) if self.template_dir else None
            data["build_error"] = self.build_error
        return data

    def reset_layout(self) -> None:
        self.layout_revision = None
        self.layout_errors = []
        self.layout_warnings = []
        self.layout_room = {}
        self.space_revision = None
        self.space_pages = []
        self.layout_static = None

    def stamp(self, path: Path | None) -> tuple[int, int] | None:
        """What a file looks like from outside: when it was written and how long it is."""
        if path is None or not path.is_file():
            return None
        state = path.stat()
        return (state.st_mtime_ns, state.st_size)

    def note_files(self) -> None:
        # The content is noted as the last build read it, not as it is now. Noted after a
        # build, a write that landed while the build ran read as taken, and the watcher's
        # report of it was dropped, so the slides stayed a write behind.
        self.seen_content = self.built_from if self.built_from is not None else self.stamp(self.content_file)
        self.seen_main = self.stamp(self.main_file)

    def rebuild(self) -> None:
        self.built_from = self.stamp(self.content_file)
        self.build()

    def moved_on(self) -> bool:
        """Whether either file has changed since this revision was made."""
        return (self.stamp(self.content_file) != self.seen_content
                or self.stamp(self.main_file) != self.seen_main)

    # How long a build may run.
    BUILD_SECONDS = 120.0

    def build(self) -> None:
        self.build_timed_out = False
        builder = self.template_dir / "build.py" if self.template_dir else None
        if builder is None or not builder.is_file():
            self.build_error = f"template builder not found: {builder}"
            return
        try:
            result = subprocess.run(
            # In UTF-8 mode, which the output is read in: elsewhere Windows writes and reads a
            # child's output in its code page, which most often has no letter of a Korean name.
                [sys.executable, "-X", "utf8", str(builder), str(self.content_file), str(self.main_file)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.BUILD_SECONDS,
                # The pour reads image paths from the project folder, as the page does.
                env={**os.environ, "HTML_MCP_PROJECT": str(self.project_dir)} if self.project_dir else None,
            )
        except subprocess.TimeoutExpired:
            # Reported on the artifact like any failed build; raised, it answered the request a 500.
            self.build_timed_out = True
            self.build_error = f"the build took longer than {self.BUILD_SECONDS:g} s and was stopped"
            return
        self.build_error = None if result.returncode == 0 else (result.stderr or result.stdout).strip()[-2000:]


class HtmlReviewServer:
    # How long the server's own layout check may take before an answer says it did not finish.
    LAYOUT_CHECK_SECONDS = 45.0
    # The process that runs one export of an imported document, or one import of a received file,
    # and how long it may take. At the size a received file may reach an export takes about
    # 1.7 GiB (Word) or 3.5 GiB and three minutes (Hangul), and Python keeps what it freed: in the
    # server that memory stayed taken. A process of its own gives it back when it ends.
    RECEIVED_WORKER = (sys.executable, "-X", "utf8", "-m", "html_mcp_web.received.worker")
    RECEIVED_SECONDS = 900.0

    def __init__(self, config: Config):
        self.config = config
        # The token exists before the first request, so the programs on this machine send it then.
        if config.page_token:
            page_token.ensure_token()
        self.project_dir = get_project_dir(config).resolve()
        self.static_dir = Path(__file__).parent / "static"
        self.websockets: set[web.WebSocketResponse] = set()
        self.websocket_artifacts: dict[web.WebSocketResponse, str | None] = {}
        # The address each review page reached the server at, which the server's own layout
        # check opens when a change it has to check arrives with no request to take one from.
        self.websocket_hosts: dict[web.WebSocketResponse, str] = {}
        self.pdf_lock = asyncio.Lock()
        # Pages made for a PowerPoint file's new slides, by a name of their own, while they are exported.
        self.pieces: dict[str, str] = {}
        # One export of an imported document or import of a received file at a time, for their memory.
        self.received_lock = asyncio.Lock()
        self.received_worker = self.RECEIVED_WORKER
        self.received_seconds = self.RECEIVED_SECONDS
        self.received_children: set[asyncio.subprocess.Process] = set()
        # While an import runs, the config is not applied: the import applies it once it ends. The
        # entry it writes is taken back if it fails, and must not be built or served meanwhile.
        self.importing = False
        self.config_held = False
        # The builds that failed and are not run again until their content changes, by content
        # file: its stamp and the error. A build stopped for its time took that time again at every
        # change to the config, on the loop.
        self.failed_builds: dict[Path, tuple[tuple[int, int] | None, str]] = {}
        self.generated_paths: set[Path] = set()
        # The renders this server saved into the project, as each file looked once written.
        self.saved_renders: dict[Path, tuple[int, int]] = {}
        # The reviewer's Call agent presses, kept beside the comments so that a press
        # outlives a server restart.
        self.review = Calls(self.project_dir / ".html-mcp-web", DEFAULT_CONFIG_NAME, lambda: self.config.agents,
                            lambda press: self._review_line(press), lambda message: self.broadcast(message),
                            self._pressed)
        # The accounts of this machine the page is shared with (share), as uids, or None while it
        # is not shared; the account each open page came from; and on a shared page the teammate
        # who made each of the last presses, by press number.
        self.shared = config.shared_uids()
        self.websocket_accounts: dict[web.WebSocketResponse, str | None] = {}
        self.pressers: dict[int, str] = {}
        # The ⋯ menu's Update of this install.
        self.update = Update(TOOL, __version__, lambda: self.config.update_check)
        self.closing = False
        self.headless_check = asyncio.Lock()
        # The checking browser and its profile while a check runs, so a server that stops
        # mid-check can still end the browser and remove the profile.
        self.check_runs: set[tuple[asyncio.subprocess.Process, str]] = set()
        # The one task that ends each checking browser, which a check cancelled while it waits
        # leaves running, for the stop to wait for.
        self.check_endings: dict[asyncio.subprocess.Process, asyncio.Task] = {}
        # The tasks running a check. A task left pending when the loop closed never reached
        # its cleanup, and its browser outlived the server.
        self.check_tasks: set[asyncio.Task] = set()
        # One catch-up at a time: a rebuild takes seconds, and every state read asks.
        self.catching_up = asyncio.Lock()
        # Built by the first catch-up, once the server serves: a report's build sets its pages
        # in a headless browser, which on a slow machine took longer than the server is given
        # to start.
        self.artifacts = self._create_artifacts(config, build=False)
        # The received files edited in place, by alias (html_mcp_web/native/session.py), with one
        # host for the agent's batches for the whole server, made once the editors are asked for;
        # the editors' URL prefix and why they cannot run, found once; and the pages with an editor
        # open, by artifact.
        self.natives: dict[str, Any] = {}
        # The artifacts whose record says native, with a coordinator or not: one whose files cannot
        # be read is still never exported from, or edited through, its content file.
        self.native_records: set[str] = set()
        # The suggestions being written into a deck now, by artifact and comment.
        self._applying: set[tuple[str, str]] = set()
        # The coordinators of files whose artifacts went back to their pages, for what a tab with an
        # editor still open had not saved.
        self.natives_left: dict[str, Any] = {}
        self._native_host: Any = None
        self._editors: dict[str, Any] | None = None
        self._editors_bundle: Path | None = None
        self._editors_node: str | None = None
        self._editors_missing = "the editors are not installed; run html-mcp-web editors fetch"
        self.native_editor_sockets: dict[web.WebSocketResponse, set[str]] = {}
        self._sync_natives()
        self.watcher = self._create_watcher(config)

    def _runtime_of(self, config: Config, alias: str) -> ArtifactRuntime:
        comment_path = self.project_dir / ".html-mcp-web" / "comments" / f"{alias_file_name(alias)}.json"
        return ArtifactRuntime(
            alias=alias,
            config=config.artifacts[alias].served(),
            main_file=get_main_file(config, alias).resolve(),
            content_file=(get_content_file(config, alias).resolve()
                          if get_content_file(config, alias) is not None else None),
            template_dir=get_builder_dir(config, alias),
            store=CommentStore(comment_path),
            project_dir=self.project_dir,
        )

    def _note_build(self, runtime: ArtifactRuntime, failed: bool) -> None:
        """Keep *runtime*'s build error, when *failed*, for the content it was built from."""
        if failed and runtime.build_error is not None:
            self.failed_builds[runtime.content_file] = (runtime.built_from, runtime.build_error)
        else:
            self.failed_builds.pop(runtime.content_file, None)

    def _create_artifacts(self, config: Config, build: bool = True) -> dict[str, ArtifactRuntime]:
        runtimes: dict[str, ArtifactRuntime] = {}
        for alias in config.artifacts:
            runtime = self._runtime_of(config, alias)
            stale = runtime.content_file is not None and runtime.content_file.is_file() and (
                not runtime.main_file.is_file()
                or runtime.content_file.stat().st_mtime > runtime.main_file.stat().st_mtime)
            failed = self.failed_builds.get(runtime.content_file) if runtime.content_file is not None else None
            if stale and build and failed is not None and failed[0] == runtime.stamp(runtime.content_file):
                # Not built again until the content changes.
                runtime.build_error = failed[1]
            elif stale and build:
                runtime.rebuild()
                self._note_build(runtime, runtime.build_timed_out)
            # A missing main is reported on the artifact (state carries the error), not
            # raised: raising here took the whole server down over one artifact while the
            # reviewer was renaming its file, and blocked every healthy one with it.
            runtime.note_files()
            if stale and not build:
                # Content not yet built reads as a change the next catch-up takes.
                runtime.seen_content = None
            runtimes[alias] = runtime
        return runtimes

    def _create_watcher(self, config: Config) -> Watcher:
        return Watcher(self.project_dir, [*config.watch, *self._native_patterns()], config.ignore,
                       self.on_project_change, self._artifact_roots())

    # Received files edited in place

    def _native_patterns(self) -> list[str]:
        """The working file of each native artifact, as a watch pattern of its own: no config's
        patterns name a .docx or .hwpx."""
        patterns = []
        for coordinator in self.natives.values():
            with contextlib.suppress(ValueError):
                relative = coordinator.document.resolve().relative_to(self.project_dir).as_posix()
                patterns.append(re.sub(r"([*?\[])", r"[\1]", relative))
        return patterns

    def watch_natives(self) -> None:
        """Watch the config's patterns and every native artifact's working file."""
        self.watcher.update_patterns([*self.config.watch, *self._native_patterns()], self.config.ignore)

    def _sync_natives(self) -> None:
        """A coordinator for each artifact whose record says it is edited in place, kept while its
        artifact stays the same; one whose artifact is gone or changed is closed. The file of an artifact
        edited in one made from its page is mended first, where that is certain."""
        wanted: dict[str, tuple[Path, str, tuple[str, str]]] = {}
        for alias, runtime in self.artifacts.items():
            if runtime.config.received is None or runtime.content_file is None:
                continue
            from .received.package import ReceivedFileError
            from .received.record import read_record

            folder = runtime.content_file.parent
            if runtime.config.file is not None:
                self._mend(alias, folder, Path(runtime.config.file).suffix[1:])
            try:
                record = read_record(folder)
            except ReceivedFileError:
                continue
            if record.mode == "native":
                # Another file imported under the name since is not the coordinator's.
                wanted[alias] = (folder, record.format, (record.sha256, record.imported_at))
        # One that cannot be read is edited in its file too, and its page's HTML is not its source.
        self.native_records = set(wanted) | {alias for alias, runtime in self.artifacts.items()
                                             if runtime.config.file is not None}
        for alias in list(self.natives):
            coordinator = self.natives[alias]
            if wanted.get(alias) != (coordinator.folder, coordinator.fmt, coordinator.imported):
                coordinator.close()
                del self.natives[alias]
        for alias, (folder, fmt, _) in wanted.items():
            if alias not in self.natives:
                self.add_native(alias, folder, fmt)

    def _mend(self, alias: str, folder: Path, fmt: str) -> None:
        from .native.session import mend
        from .received.package import ReceivedFileError

        with contextlib.suppress(ReceivedFileError, OSError):
            mend(self.project_dir, alias, folder, fmt)

    def unreadable(self, runtime: ArtifactRuntime) -> str | None:
        """Why the file made from an artifact's page is not shown for editing, and what is safe to do; None
        when it is, or there is none."""
        from .native.revisions import Revisions

        file = runtime.config.file
        if file is None or runtime.alias in self.natives:
            return None
        kept = Revisions(self.project_dir, runtime.alias, Path(file).suffix[1:], made=True).folder
        return (f"{file} cannot be opened: files beside it, or its versions in "
                f"{kept.relative_to(self.project_dir).as_posix()}, are missing, damaged or closed to this server. Nothing "
                "of it is removed. Put them back and try again, or go back to the page: the next Edit then makes a new "
                "file, and keeps this one under another name")

    def add_native(self, alias: str, folder: Path | None = None, fmt: str | None = None) -> Any:
        """The coordinator of the native artifact *alias*, made now; None when its files cannot be
        read (the artifact then reports nothing native)."""
        from .received.package import ReceivedFileError
        from .received.record import read_record

        runtime = self.artifacts[alias]
        try:
            if folder is None or fmt is None:
                folder = runtime.content_file.parent
                fmt = read_record(folder).format
            coordinator = self._coordinator(alias, folder, fmt, made=runtime.config.file is not None)
        except (ReceivedFileError, OSError, ValueError) as error:
            # A record or revisions that cannot be read, or a folder outside the project.
            logger.warning("%s cannot be edited in place: %s", alias, error)
            return None
        self.natives[alias] = coordinator
        self.native_records.add(alias)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop()
            asyncio.ensure_future(coordinator.start())
        return coordinator

    def _coordinator(self, alias: str, folder: Path, fmt: str, made: bool) -> Any:
        from .native import blocks, slides
        from .native.review import announcing
        from .native.revisions import Revisions
        from .native.session import Coordinator

        lang = None
        if made:
            with contextlib.suppress(OSError, UnicodeDecodeError):
                page = resolve_on_disk(self.project_dir, self.config.artifacts[alias].main).read_text("utf-8")
                # The built page knows ko and en; one in another language is told by its Hangul, as a received file.
                said = re.search(r"<html[^>]*\slang=[\"']?(ko|en)\b", page, re.I)
                lang = said and said[1].lower()
        return Coordinator(
            alias, folder, fmt, Revisions(self.project_dir, alias, fmt, made), self.native_host, self.native_child,
            announcing(self.broadcast), lang=lang,
            editor_open=lambda: any(alias in shown for shown in self.native_editor_sockets.values()),
            kit=slides.Kit(self, alias) if fmt == "pptx" else blocks.Kit(self, alias, folder, fmt, made))

    # Files made from an artifact's page (native/routes.py, _make)

    def made_folder(self, runtime: ArtifactRuntime, fmt: str) -> tuple[Path, str]:
        """The folder of the file of format *fmt* made from the page of *runtime*, beside the page's
        source, and what is in it of a file of before (native/session.py, Kept)."""
        from .native.session import kept

        folder = (runtime.content_file or runtime.main_file).parent / f"file-{fmt}"
        return folder, kept(self.project_dir, runtime.alias, folder, fmt).state

    def made_coordinator(self, alias: str, folder: Path, fmt: str) -> Any:
        """The coordinator of the file in *folder*: the one a tab may still save to, or a new one."""
        left = self.natives_left.get(alias)
        return left if left is not None and left.folder == folder else self._coordinator(alias, folder, fmt, made=True)

    async def export_page(self, runtime: ArtifactRuntime, fmt: str, out: Path) -> dict[str, Any]:
        if fmt == "pptx":
            return await self._export_pptx(runtime, out)
        return await self._export_document(runtime, fmt, _written_whole(export_docx if fmt == "docx" else export_hwpx), out)

    def config_with_file(self, alias: str, file: str | None) -> tuple[str, Config]:
        """The config's text with the artifact edited in *file*, or in its page again with None, and the
        config it is. A ValueError says why it cannot be."""
        text = with_file(self.config.config_path.read_bytes().decode("utf-8"), alias, file)
        config = Config.from_dict(yaml.safe_load(text), self.config.config_path)
        if config.port != self.config.port:
            raise ValueError(f"port changed in {DEFAULT_CONFIG_NAME}, and applies when the agent restarts")
        return text, config

    async def build_made(self, alias: str, file: str) -> None:
        """Build the page made from *file* before the artifact shows it."""
        runtime = self._runtime_of(self.config_with_file(alias, file)[1], alias)
        await asyncio.get_running_loop().run_in_executor(None, runtime.rebuild)
        if runtime.build_error is not None:
            raise ValueError(f"the page of the file could not be built: {runtime.build_error}")

    async def follow(self, alias: str, file: str | None, coordinator: Any) -> None:
        """Make the artifact's one source *file*, written by *coordinator*, or with None its page again:
        one line of the config, written atomically, and applied here before anything else runs."""
        text, _ = self.config_with_file(alias, file)
        write_bytes_atomically(self.config.config_path, text.encode("utf-8"))
        if file is None:
            if (left := self.natives.pop(alias, None)) is not None:
                self.natives_left[alias] = left
                left.followed = False
        else:
            self.natives_left.pop(alias, None)
            self.natives[alias] = coordinator
            coordinator.followed = True
        await self.apply_config()

    def native_editors(self) -> dict[str, Any]:
        """The editors' URL prefix under /_editors/ ({"editors": the first 12 hex digits of the
        bundle's sha256}), or None and the reason they cannot run here; and that of ONLYOFFICE's
        ({"office": prefix}) where it is installed too."""
        if self._editors is None:
            from .native import editors, office

            if self._editors_bundle is None:
                self._editors_bundle = editors.installed()
            if self._editors_bundle is None:
                return {"editors": None, "reason": self._editors_missing}
            node = editors.node(self.config.node)
            if node is None:
                return {"editors": None, "reason": "Node 20.16 or later was not found; install it, or name "
                                                   "it as node: in the config"}
            self._editors_node = node
            self._editors = {"editors": editors.manifest()["sha256"][:12], "reason": None, "office": office.installed()}
        return self._editors

    def native_host(self) -> Any:
        """The one host the agent's batches run on, or None without the editors or Node."""
        if self._native_host is None and self.native_editors()["editors"] is not None:
            from .native import editors
            from .native.host import HostRunner

            node = self._editors_node or editors.node(self.config.node)
            bundle = self._editors_bundle or editors.installed()
            if node is not None and bundle is not None:
                self._native_host = HostRunner(node, bundle)
        return self._native_host

    async def native_child(self, job: dict[str, Any]) -> dict[str, Any]:
        """A worker job of a native artifact, in its turn with every other received file's job."""
        async with self.received_lock:
            return await self._received_child(job)

    async def editors_file(self, request: web.Request) -> web.StreamResponse:
        """GET /_editors/<prefix>/<path>: a file of the editors' pages from the installed bundle,
        kept by the browser for good, as the prefix changes with the bundle. A folder answers its
        index.html. The studio fetches any file a url= names: that parameter is dropped."""
        from .native import editors, office

        if "url" in request.query or "filename" in request.query:
            query = {key: value for key, value in request.query.items() if key not in ("url", "filename")}
            raise web.HTTPSeeOther(request.rel_url.raw_path + (f"?{urlencode(query)}" if query else ""))
        prefix, asked = self.native_editors(), request.match_info["prefix"]
        bundle = self._editors_bundle or editors.installed()
        if prefix["editors"] is None or bundle is None or asked not in (prefix["editors"], prefix["office"]):
            raise web.HTTPNotFound(text="no such editors file")
        relative = request.match_info["path"]
        parts = [part for part in relative.split("/") if part]
        if not parts or any(
                part in (".", "..") or "\\" in part or ":" in part or part.endswith((".", " ")) for part in parts):
            raise web.HTTPNotFound(text="no such editors file")
        if asked == prefix["office"]:
            found = office.served(parts)
            if found is None:
                raise web.HTTPNotFound(text="no such editors file")
            path, bundle = found
        elif parts[0] not in ("apps", "licenses", "NOTICE.md"):
            raise web.HTTPNotFound(text="no such editors file")
        else:
            path = bundle.joinpath(*parts)
            if path.is_dir():
                path = path / "index.html"
        policy = OFFICE_CSP if asked == prefix["office"] else EDITORS_CSP
        try:
            path.resolve().relative_to(bundle.resolve())
        except ValueError:
            raise web.HTTPNotFound(text="no such editors file") from None
        if not path.is_file():
            raise web.HTTPNotFound(text="no such editors file")
        headers = {"Cache-Control": "max-age=31536000, immutable", "Content-Security-Policy": policy,
                   "X-Content-Type-Options": "nosniff"}
        if path.suffix == ".wasm":
            headers["Content-Type"] = "application/wasm"
        elif path.suffix == "":
            headers["Content-Type"] = "application/octet-stream"
        response = kept_file(path, headers)
        pressed = path.with_name(path.name + ".gz")
        if pressed.is_file():
            response["pressed"] = pressed
        return response

    def _artifact_roots(self) -> list[Path]:
        # Only the directories that hold artifact files are watched recursively; the
        # templates live outside the project, and the rest of the project is not walked.
        roots = [runtime.main_file.parent for runtime in self.artifacts.values()]
        roots += [runtime.content_file.parent for runtime in self.artifacts.values()
                  if runtime.content_file is not None]
        return roots

    def artifact_guideline(self, alias: str) -> list[Path]:
        return guideline_files_for(self.config, self.config.artifacts[alias].layout)

    def banned_words(self, alias: str) -> list[dict[str, Any]]:
        """The lists of banned words of the guidelines this artifact follows, none while the
        config has them off."""
        if not self.config.banned_words:
            return []
        return banned_words.read_lists(guideline_folders_for(self.config, self.config.artifacts[alias].layout))

    @staticmethod
    def _native_revision(coordinator: Any) -> dict[str, Any]:
        """The current revision of a native artifact and its sha256, or None for both while its
        revisions cannot be read: the state of every artifact is built from it."""
        from .received.package import ReceivedFileError

        try:
            current = coordinator.revisions.current()
        except ReceivedFileError:
            return {"revision": None, "sha256": None}
        return {"revision": current.number, "sha256": current.sha256}

    def artifact_state(self, runtime: ArtifactRuntime) -> dict[str, Any]:
        guidelines = self.artifact_guideline(runtime.alias)
        native = self.natives.get(runtime.alias)
        return {
            **runtime.state(),
            # A file edited in place: its revision, the editors' URL prefix or why
            # they cannot run here, and whether the file was made from the artifact's page.
            **({"native": {**self._native_revision(native), **self.native_editors(),
                           "made": runtime.config.file is not None}}
               if native is not None else {}),
            # A file made from the page that cannot be opened: neither it nor its page's HTML is edited.
            **({"unreadable": why} if (why := self.unreadable(runtime)) is not None else {}),
            # What the artifact looks like, not the builder of the page made from its file.
            **({"template_dir": str(own) if (own := get_template_dir(self.config, runtime.alias)) else None}
               if runtime.config.file is not None else {}),
            # The guideline this artifact follows and the ones it extends, base first.
            "guideline": [str(path) for path in guidelines],
            # The checks that carry a neutral guideline's own rules run only where it applies.
            "neutral_guideline": bool(guidelines) and guidelines[0].parent.name in NEUTRAL.values(),
            # The words the layout check reports wherever a reader sees them.
            "banned_words": self.banned_words(runtime.alias),
        }

    def project_state(self) -> dict[str, Any]:
        artifacts = {alias: self.artifact_state(runtime) for alias, runtime in self.artifacts.items()}
        return {
            # The tag of the code being served. A page stamped with another one is running
            # code this server no longer serves, and reloads itself on seeing this.
            "static": self.static_tag(),
            "config_path": str(self.config.config_path),
            "project_dir": str(self.project_dir),
            "port": self.config.port,
            "review": {"calls": self.review.calls, "consumed": self.review.consumed,
                       "waiters": self.review.waiters, "queued": self.review.queued,
                       "lanes": self.review.page_lanes()},
            "artifacts": artifacts,
            # Whether the layout can be checked at all: only the server checks it, in Chrome.
            "layout_checker": chrome.binary() is not None,
            # The origins besides loopback ones that a framing page may be told the artifact
            # shown from (page/embedded.js).
            "frame_hosts": list(self.config.frame_hosts),
        }

    def _refresh_runtime_paths(self, runtime: ArtifactRuntime) -> None:
        main = get_main_file(self.config, runtime.alias).resolve()
        content = get_content_file(self.config, runtime.alias)
        content = content.resolve() if content is not None else None
        if main != runtime.main_file:
            runtime.main_file = main
        if content != runtime.content_file:
            runtime.content_file = content

    def runtime(self, request: web.Request) -> ArtifactRuntime:
        try:
            runtime = self.artifacts[find_alias(self.config, request.match_info["alias"])]
            self._refresh_runtime_paths(runtime)
            return runtime
        except DuplicateNameError as error:
            raise web.HTTPConflict(text=str(error)) from error
        except ValueError as error:
            raise web.HTTPNotFound(text=str(error)) from error

    async def get_alias(self, request: web.Request) -> web.Response:
        return web.json_response({"alias": self.runtime(request).alias})

    async def broadcast(self, message: dict[str, Any]) -> None:
        dead: list[web.WebSocketResponse] = []
        encoded = json.dumps(message, ensure_ascii=False)
        for socket in self.websockets:
            try:
                await socket.send_str(encoded)
            except ConnectionError:
                dead.append(socket)
        for socket in dead:
            self.websockets.discard(socket)
            self.websocket_accounts.pop(socket, None)
            self.websocket_artifacts.pop(socket, None)
            self.websocket_hosts.pop(socket, None)

    def has_review_ui(self, alias: str) -> bool:
        return alias in self.websocket_artifacts.values()

    def review_host(self, alias: str) -> str | None:
        """The address a review page showing this artifact reached the server at."""
        return next((self.websocket_hosts[socket] for socket, shown in self.websocket_artifacts.items()
                     if shown == alias and socket in self.websocket_hosts), None)

    async def on_project_change(self, path: str) -> None:
        changed = Path(path).resolve()
        if changed == self.config.config_path:
            try:
                await self.apply_config()
            except (FileNotFoundError, TypeError, ValueError, yaml.YAMLError) as error:
                await self.broadcast({"type": "config_error", "error": str(error), **self.project_state()})
            return
        native = next((coordinator for coordinator in self.natives.values()
                       if changed == coordinator.document.resolve()), None)
        if native is not None:
            # In a task of its own: the watcher's next change waits for nobody's lock.
            native.disk_soon()
            return
        if changed in self.generated_paths:
            self.generated_paths.remove(changed)
            return
        # A render saved for the reader is no change to any artifact. Saved into the project,
        # it matched the watched "*.png" and moved every artifact's revision, which threw
        # away the layout check each time a page was rendered for the user.
        if changed in self.saved_renders:
            with contextlib.suppress(FileNotFoundError):
                state = changed.stat()
                if (state.st_mtime_ns, state.st_size) == self.saved_renders[changed]:
                    return
        if (runtime := self._beside_page(changed)) is not None:
            await self._beside_changed(runtime, changed)
            return
        affected: list[ArtifactRuntime] = []
        for runtime in self.artifacts.values():
            with contextlib.suppress(DuplicateNameError):
                self._refresh_runtime_paths(runtime)
            source = runtime.content_file or runtime.main_file
            if changed == source and source.is_file():
                with contextlib.suppress(ValueError):
                    runtime.store.refresh_source_anchors(
                        source, source.relative_to(self.project_dir).as_posix())
            # The state read compares the files with what was noted and takes a change it
            # finds, and the watcher reports the same change a debounce later. Both moved
            # the revision, so one write cost two reloads and two checks. A change already
            # taken leaves the files as noted, and is not taken again.
            if changed in (runtime.content_file, runtime.main_file) and not runtime.moved_on():
                continue
            if runtime.content_file is not None and changed == runtime.content_file:
                previous_mtime = runtime.main_file.stat().st_mtime_ns if runtime.main_file.is_file() else None
                runtime.rebuild()
                current_mtime = runtime.main_file.stat().st_mtime_ns if runtime.main_file.is_file() else None
                if runtime.build_error is None and current_mtime != previous_mtime:
                    self.generated_paths.add(runtime.main_file)
                affected.append(runtime)
            elif changed == runtime.main_file:
                affected.append(runtime)
        if not affected and changed not in {path for runtime in self.artifacts.values()
                                            for path in (runtime.content_file, runtime.main_file)}:
            # A watched file that is no artifact's own, a stylesheet or an image, is taken
            # to touch them all; a change to an artifact's own file that was already taken
            # touches none.
            affected = list(self.artifacts.values())
        for runtime in affected:
            runtime.revision += 1
            runtime.reset_layout()
            runtime.note_files()
        await self.broadcast({"type": "artifacts_changed", "path": changed.relative_to(self.project_dir).as_posix(), **self.project_state()})
        self._check_shown(affected)

    def _check_shown(self, runtimes: Iterable[ArtifactRuntime]) -> None:
        """A review page shows the server's check, so what one is looking at is checked now."""
        for runtime in runtimes:
            host = self.review_host(runtime.alias)
            if host is not None:
                asyncio.ensure_future(self._ensure_layout_checked(runtime, host))

    def _beside_page(self, changed: Path) -> ArtifactRuntime | None:
        """The artifact of *changed*, a file no artifact shows now: the page its file was made from, or
        something in the folder of a file made or kept."""
        for runtime in self.artifacts.values():
            if changed in (runtime.content_file, runtime.main_file):
                return None
        for alias, artifact in self.config.artifacts.items():
            page = [resolve_on_disk(self.project_dir, name).resolve() for name in (artifact.main, artifact.content) if name]
            if artifact.file is not None and changed in page:
                return self.artifacts[alias]
            if any(parent.parent == page[-1].parent and re.fullmatch(rf"file-{fmt}(-kept-[0-9]+)?", parent.name)
                   for parent in changed.parents for fmt in FILE_FORMATS.get(artifact.layout, ())):
                return self.artifacts[alias]
        return None

    async def _beside_changed(self, runtime: ArtifactRuntime, changed: Path) -> None:
        """Nothing is built from *changed*. Somebody who wrote the kept page is told it is not shown."""
        kept = runtime.content_file is not None and runtime.content_file.parent not in changed.parents
        if runtime.config.file is not None and kept and changed.suffix in (".html", ".htm"):
            await self.broadcast({"type": "native-page-changed", "alias": runtime.alias,
                                  "path": changed.relative_to(self.project_dir).as_posix()})

    def static_tag(self) -> str:
        """The newest change among the files the page loads, as one path segment.

        It rides in the path rather than in a query because those files are modules: a
        relative import resolves against its module's URL with the query dropped, so a
        viewer.js named with a fresh query still pulled the stylesheet and the sidebar
        the browser already held. Safari served a sidebar several versions old however
        often the page was reloaded. The files the review pages share, and the page's own
        modules, sit in folders of their own and count as well.
        """
        newest = max((path.stat().st_mtime for folder in TAGGED
                      for path in (self.static_dir / folder).iterdir() if path.is_file()), default=0)
        return f"v{int(newest)}"

    async def index(self, request: web.Request) -> web.Response:
        tag = self.static_tag()
        page = (self.static_dir / "index.html").read_text(encoding="utf-8")
        # The page carries the tag it was built with. A server restarted on newer code
        # sends a state with another tag, and the page, still running the modules it
        # loaded, reloads rather than going on: an open review page kept checking a deck
        # with the layout rules from before a restart and posting the results.
        page = page.replace('<meta charset="utf-8">',
                            f'<meta charset="utf-8">\n'
                            f'  <meta name="html-mcp-static" content="{tag}">\n'
                            f'  <meta name="html-mcp-home" content="{html.escape(str(Path.home()), quote=True)}">', 1)
        page = page.replace('"static/', f'"static/{tag}/')
        links = await asyncio.to_thread(module_links, self.static_dir, tag, "viewer.js")
        return web.Response(text=page.replace("</head>", f"{links}</head>", 1),
                            content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "no-store"})

    async def static(self, request: web.Request) -> web.FileResponse:
        return static_file(self.static_dir, request.match_info["name"], self.static_tag())

    def _artifact_html(self, runtime: ArtifactRuntime, for_print: bool = False) -> str:
        return artifact_html(runtime.main_file, runtime.config.layout, self.static_dir, for_print)

    def _artifact_css_version(self) -> int:
        return artifact_css_version(self.static_dir)

    async def artifact(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        for_print = request.query.get("print") == "1"
        if (piece := request.query.get("piece")) is not None:
            if piece not in self.pieces:
                raise web.HTTPNotFound(text="those slides are no longer kept")
            return web.Response(text=self.pieces[piece], content_type="text/html", charset="utf-8", headers=NO_CACHE)
        try:
            # The review page asks for shared data. The pptx export reads image data from the
            # document it photographs, so it and the printer get the document as written.
            if request.query.get("shared") == "1":
                body = self._shared_artifact(runtime, request.query.get("served"))
                # Named by its digest, so a deck that has not changed is not sent again.
                reply = web.Response(text=body, content_type="text/html", charset="utf-8", headers=NO_CACHE)
                reply.etag = hashlib.sha1(body.encode("utf-8")).hexdigest()
                if any(tag.value == reply.etag.value for tag in request.if_none_match or ()):
                    return web.Response(status=304, headers={**NO_CACHE, "ETag": reply.headers["ETag"]})
                return reply
            else:
                body = self._artifact_html(runtime, for_print)
        except FileNotFoundError as error:
            raise web.HTTPNotFound(text=f"HTML artifact not found: {runtime.main_file}") from error
        return web.Response(text=body, content_type="text/html",
                            charset="utf-8", headers={"Cache-Control": "no-store"})

    # How many served documents an artifact keeps: the deck and the column of a review page
    # each show one, and a burst of edits serves a few more before they catch up.
    SERVED_KEPT = 4

    def _shared_artifact(self, runtime: ArtifactRuntime, served: str | None) -> str:
        """The document for a review page, with its large data loaded by address.

        It is made once for each version of the main file: the deck and the column each ask
        for it, and making it reads and rewrites the whole file. It carries its digest, by
        which the page asks for it again.
        """
        if served is not None:
            if served not in runtime.served:
                raise web.HTTPNotFound(text="that document is no longer kept")
            return runtime.served[served][0]
        made_from = (runtime.stamp(runtime.main_file), self._artifact_css_version())
        if made_from == runtime.served_from:
            return next(reversed(runtime.served.values()))[0]
        body, assets = self._share_data(runtime, self._artifact_html(runtime))
        digest = hashlib.sha1(body.encode("utf-8")).hexdigest()
        body = re.sub(r"<html\b", f'<html data-html-mcp-served="{digest}"', body, count=1, flags=re.IGNORECASE)
        runtime.served.pop(digest, None)
        runtime.served[digest] = (body, assets)
        while len(runtime.served) > self.SERVED_KEPT:
            del runtime.served[next(iter(runtime.served))]
        runtime.served_from = made_from
        return body

    @staticmethod
    def _share_data(runtime: ArtifactRuntime, body: str) -> tuple[str, dict[str, tuple[str, bytes]]]:
        assets: dict[str, tuple[str, bytes]] = {}

        def address(match: re.Match[str]) -> str:
            name = hashlib.sha1(match.group(2).encode("ascii")).hexdigest()
            assets.setdefault(name, (match.group(1), base64.b64decode(match.group(2))))
            return f"..{artifact_address(runtime.alias)}/asset/{name}"

        # Script text is left as written: a script may read its data as a data URI.
        pieces: list[str] = []
        start = 0
        for script in SCRIPT_ELEMENT.finditer(body):
            pieces.append(SHAREABLE_DATA.sub(address, body[start:script.start()]))
            pieces.append(script.group(0))
            start = script.end()
        pieces.append(SHAREABLE_DATA.sub(address, body[start:]))
        return "".join(pieces), assets

    async def shared_asset(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        name = request.match_info["name"]
        asset = next((assets[name] for _, assets in reversed(runtime.served.values()) if name in assets), None)
        if asset is None:
            raise web.HTTPNotFound(text="no such data in the documents last served to review pages")
        content_type, data = asset
        # Named by its content, so a cached copy never goes stale.
        return web.Response(body=data, content_type=content_type, headers=KEPT_FOR_GOOD)

    async def _pdf(self, runtime: ArtifactRuntime) -> bytes:
        url = f"http://127.0.0.1:{self.config.port}{artifact_address(runtime.alias)}/artifact?print=1"
        async with self.pdf_lock:
            return await asyncio.get_running_loop().run_in_executor(None, print_artifact_pdf, url, runtime.config.layout)

    async def download_pdf(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        try:
            pdf = await self._pdf(runtime)
        except Exception as error:
            raise web.HTTPServiceUnavailable(text=f"PDF export failed: {error}") from error
        return web.Response(body=pdf, content_type="application/pdf",
                            headers={"Content-Disposition": f'attachment; filename="{runtime.main_file.stem}.pdf"'})

    async def _export_pptx(self, runtime: ArtifactRuntime, out: Path) -> dict[str, Any]:
        if runtime.config.layout != "slides":
            raise web.HTTPBadRequest(text="pptx export applies to slides artifacts")
        # Not the print URL: that one strips the speaker scripts, and each becomes its
        # slide's notes. They are hidden with CSS for the shots instead, which is enough
        # here because the export photographs each page element rather than printing.
        url = f"http://127.0.0.1:{self.config.port}{artifact_address(runtime.alias)}/artifact"
        try:
            async with self.pdf_lock:
                return await asyncio.get_running_loop().run_in_executor(
                    None, export_pptx, url, out, self.project_dir, runtime.template_dir)
        except Exception as error:
            raise web.HTTPServiceUnavailable(text=f"pptx export failed: {error}") from error

    def default_pptx_path(self, runtime: ArtifactRuntime) -> Path:
        return self.project_dir / "export" / f"{alias_file_name(runtime.alias)}.pptx"

    def _pages_kept(self, alias: str) -> list[Path]:
        """The files of the page the artifact's file was made from; none for an artifact without one."""
        artifact = self.config.artifacts[alias]
        return [] if artifact.file is None else [
            resolve_on_disk(self.project_dir, name).resolve() for name in (artifact.main, artifact.content) if name]

    def _refuse_own_files(self, runtime: ArtifactRuntime, out: Path) -> None:
        """An export never overwrites the artifact's own content or main file, whatever the case,
        as a file system that ignores it would open them; nor anything in the server's own folder,
        nor any imported document's received file, record or working file."""
        if any(own is not None and nfc(str(own)).casefold() == nfc(str(out)).casefold()
               for own in (runtime.main_file, runtime.content_file, *self._pages_kept(runtime.alias))):
            raise web.HTTPBadRequest(text="out must not overwrite the artifact's own content or main file")
        state = nfc(str(self.project_dir / ".html-mcp-web")).casefold()
        if nfc(str(out)).casefold().startswith(state + os.sep.casefold()):
            raise web.HTTPBadRequest(text="out must not be inside .html-mcp-web, the server's own folder")
        for other in self.artifacts.values():
            # The artifact's own are refused by its export, by name.
            if other is runtime or other.config.received is None or other.content_file is None:
                continue
            folder = other.content_file.parent
            kept = {Path(other.config.received).name, "received.json", "document.docx", "document.hwpx",
                    "document.pptx"}
            if (nfc(str(out.parent)).casefold() == nfc(str(folder)).casefold()
                    and nfc(out.name).casefold() in {nfc(name).casefold() for name in kept}):
                raise web.HTTPBadRequest(text=f"out must not overwrite {other.alias}'s received, record or "
                                              "working file")

    async def export_pptx(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        if runtime.config.received is not None:
            return await self._export_document_to(request, "pptx", None)
        data = await request.json()
        try:
            out = (resolve_on_disk(self.project_dir, data["out"]).resolve()
                   if "out" in data else self.default_pptx_path(runtime))
        except DuplicateNameError as error:
            raise web.HTTPConflict(text=str(error)) from error
        if not out.is_relative_to(self.project_dir):
            raise web.HTTPBadRequest(text="out must stay inside the project directory")
        self._refuse_own_files(runtime, out)
        return web.json_response(await self._export_pptx(runtime, out))

    async def download_pptx(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        if runtime.config.received is not None:
            return await self._download_document(request, "pptx", None, PPTX_TYPE)
        # Built in a folder removed once it is read, so a download leaves no copy in the project.
        with tempfile.TemporaryDirectory(prefix="html_mcp_pptx_") as folder:
            out = Path(folder) / f"{alias_file_name(runtime.alias)}.pptx"
            await self._export_pptx(runtime, out)
            body = out.read_bytes()
        return web.Response(
            body=body, content_type=PPTX_TYPE,
            headers={"Content-Disposition": f'attachment; filename="{out.name}"', "Cache-Control": "no-store"})

    async def _received_child(self, job: dict[str, Any]) -> dict[str, Any]:
        """The answer of received/worker.py to *job*, run in a process of its own, stopped once
        it has run received_seconds; the caller holds received_lock. Raises ChildFailed when it
        gives no answer."""
        # The job as JSON, which escapes every control character a name might hold.
        process = await asyncio.create_subprocess_exec(
            *self.received_worker, json.dumps(job), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        self.received_children.add(process)
        try:
            out, err = await asyncio.wait_for(process.communicate(), self.received_seconds)
        except asyncio.TimeoutError:
            await self._end_child(process)
            raise ChildFailed(f"it took longer than {self.received_seconds:g} s and was stopped") from None
        except BaseException:
            await self._end_child(process)
            raise
        finally:
            self.received_children.discard(process)
        try:
            return json.loads(out.decode("utf-8"))
        except ValueError:
            # What it printed is for the log: a traceback names the server's files.
            logger.warning("%s ended with %s: %s", job["do"], process.returncode,
                           err.decode("utf-8", "replace").strip()[-2000:])
            raise ChildFailed(f"its process ended with {process.returncode}") from None

    @staticmethod
    async def _end_child(process: asyncio.subprocess.Process) -> None:
        """Stop *process*, which an import takes as an interrupt and undoes itself; kill it
        when it has not ended ten seconds later."""
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 10)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()

    async def _export_received(self, runtime: ArtifactRuntime, kind: str, out: Path) -> dict[str, Any]:
        """An imported document written at *out* in its received format, in a process of its own
        (no browser, no pdf_lock): its file is written in a folder of its own beside *out* and
        moved over it only once the process has finished. A refusal (ReceivedFileError) is a 400
        with its message, which names the block; any other failure a 503 naming the format."""
        received = Path(runtime.config.received).suffix[1:]
        if kind != received:
            raise web.HTTPBadRequest(text=f"an imported document exports only to its received format, {received}")
        folder = runtime.content_file.parent
        # Whatever the case, as a file system that ignores it would open the received file.
        if (nfc(str(out.parent)).casefold() == nfc(str(folder)).casefold()
                and fnmatch.fnmatchcase(nfc(out.name).casefold(), "received.*")):
            raise web.HTTPBadRequest(text="out must not overwrite the received file")
        # The folders are made once the export's turn has come, so one queued behind another
        # leaves nothing in the project meanwhile.
        async with self.received_lock:
            # Deepest first, so each is empty once the one inside it is gone.
            made = [parent for parent in (out.parent, *out.parent.parents) if not parent.exists()]
            scratch = out.parent / f".{uuid.uuid4().hex}.tmp"
            try:
                scratch.mkdir(parents=True)
                answer = await self._received_child(
                    {"do": "export", "folder": str(folder), "content": str(runtime.content_file),
                     "out": str(scratch / out.name)})
                if "result" in answer:
                    await asyncio.get_running_loop().run_in_executor(None, _replace, scratch / out.name, out)
                    return {**answer["result"], "path": str(out)}
            except (ChildFailed, OSError) as error:
                raise web.HTTPServiceUnavailable(text=f"{kind} export failed: {error}") from None
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
                if not out.exists():
                    for parent in made:
                        try:
                            parent.rmdir()
                        except OSError:
                            break
        if "refused" in answer:
            raise web.HTTPBadRequest(text=answer["refused"])
        raise web.HTTPServiceUnavailable(text=f"{kind} export failed: {answer.get('failed')}")

    async def _export_native(self, runtime: ArtifactRuntime, kind: str, out: Path) -> dict[str, Any]:
        """A received file edited in place written at *out* as it is: its current revision."""
        coordinator = self.natives.get(runtime.alias)
        if coordinator is None:
            raise web.HTTPServiceUnavailable(text=f"{runtime.alias}'s working file and revisions cannot be read")
        if kind != coordinator.fmt:
            raise web.HTTPBadRequest(
                text=f"an imported document exports only to its received format, {coordinator.fmt}")
        own = {nfc(name).casefold() for name in (coordinator.document.name, coordinator.received.name)}
        if nfc(str(out.parent)).casefold() == nfc(str(coordinator.folder)).casefold() and nfc(out.name).casefold() in own:
            raise web.HTTPBadRequest(text="out must not overwrite the received file or the working file")
        from .native.revisions import write_atomically

        current = coordinator.revisions.current()
        data = coordinator.revisions.bytes(current.number)
        out.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.get_running_loop().run_in_executor(None, write_atomically, out, data)
        return {"path": str(out), "format": kind, "revision": current.number,
                "notes": [f"the working file as it is, at revision {current.number}"]}

    async def _export_document(self, runtime: ArtifactRuntime, kind: str, write, out: Path) -> dict[str, Any]:
        """A document artifact written as *kind* by *write* at *out*, under pdf_lock, from the
        screen URL; a failure is a 503 naming the format. An imported document is written by
        _export_received instead."""
        if runtime.alias in self.native_records:
            return await self._export_native(runtime, kind, out)
        if runtime.config.layout != "document":
            raise web.HTTPBadRequest(text=f"{kind} export applies to document artifacts")
        if runtime.config.received is not None:
            return await self._export_received(runtime, kind, out)
        url = f"http://127.0.0.1:{self.config.port}{artifact_address(runtime.alias)}/artifact"
        try:
            async with self.pdf_lock:
                return await asyncio.get_running_loop().run_in_executor(None, write, url, out, self.project_dir)
        except Exception as error:
            raise web.HTTPServiceUnavailable(text=f"{kind} export failed: {error}") from error

    async def _export_document_to(self, request: web.Request, kind: str, write) -> web.Response:
        """POST export/<kind>: the file goes to the body's out, a path in the project, or to
        export/<alias>.<kind>. The body is a JSON object, and an empty body is {}. Either path
        is resolved, so a link cannot lead it out of the project, and it must not name a folder."""
        runtime = self.runtime(request)
        body = await request.read()
        try:
            data = json.loads(body.decode("utf-8")) if body.strip() else {}
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="the body must be a JSON object")
        out = data.get("out", f"export/{alias_file_name(runtime.alias)}.{kind}")
        # No file name holds a NUL, and the file system calls refuse one.
        if not isinstance(out, str) or "\x00" in out:
            raise web.HTTPBadRequest(text="out must be a path, as a string")
        try:
            out = resolve_on_disk(self.project_dir, out).resolve()
        except DuplicateNameError as error:
            raise web.HTTPConflict(text=str(error)) from error
        if not out.is_relative_to(self.project_dir):
            raise web.HTTPBadRequest(text="out must stay inside the project directory")
        if out.is_dir():
            raise web.HTTPBadRequest(text="out must name a file, not a folder")
        self._refuse_own_files(runtime, out)
        return web.json_response(await self._export_document(runtime, kind, write, out))

    async def _download_document(self, request: web.Request, kind: str, write, content_type: str) -> web.Response:
        runtime = self.runtime(request)
        name = f"{alias_file_name(runtime.alias)}.{kind}"
        # Built in a folder removed once it is read, so a download leaves no copy in the project.
        with tempfile.TemporaryDirectory(prefix=f"html_mcp_{kind}_") as folder:
            out = Path(folder) / name
            report = await self._export_document(runtime, kind, write, out)
            body = out.read_bytes()
        headers = {"Content-Disposition": _attachment(name), "Cache-Control": "no-store"}
        # What the export left out reaches the menu in a header, as the file itself is the body.
        if report.get("notes"):
            headers["X-Export-Notes"] = quote(json.dumps(report["notes"], ensure_ascii=False), safe="")
        return web.Response(body=body, content_type=content_type, headers=headers)

    async def export_docx(self, request: web.Request) -> web.Response:
        # Written beside its target and moved over it, as the hwpx route is.
        return await self._export_document_to(request, "docx", _written_whole(export_docx))

    async def download_docx(self, request: web.Request) -> web.Response:
        return await self._download_document(
            request, "docx", _written_whole(export_docx),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    async def export_hwpx(self, request: web.Request) -> web.Response:
        return await self._export_document_to(request, "hwpx", _written_whole(export_hwpx))

    async def download_hwpx(self, request: web.Request) -> web.Response:
        # The content type the package's own mimetype entry names.
        return await self._download_document(
            request, "hwpx", _written_whole(export_hwpx), "application/hwp+zip")

    async def import_received(self, request: web.Request) -> web.Response:
        """POST /import?name=<alias>&accept_loss=0|1, the body a received file's bytes and
        X-File-Name its name, percent-encoded: the file imported as a document artifact, in a
        process of its own, then the config applied, which builds it. 200 {alias, report,
        build_error}; 409 {needs_confirmation, lines} for an .hwp not yet accepted; 400 with the
        reason the file or name is refused; 503 when the import could not finish."""
        from .received.importer import file_stem

        try:
            file_name = unquote(request.headers.get("X-File-Name", ""), errors="strict")
        except UnicodeDecodeError:
            file_name = ""
        if not file_name or "\x00" in file_name:
            raise web.HTTPBadRequest(text="X-File-Name must name the received file, percent-encoded as UTF-8")
        name = request.query.get("name") or None
        try:
            data = await request.read()
        except web.HTTPRequestEntityTooLarge:
            raise web.HTTPRequestEntityTooLarge(
                max_size=request.client_max_size,
                text=f"{file_name} is larger than the {request.client_max_size // 2 ** 20} MiB the page takes; import "
                     f"it from a shell in the project's folder: html-mcp-web import {shlex.quote(file_name)}") from None
        config_path = self.config.config_path
        # The alias and folder the importer takes, so a take-back names what the child wrote.
        alias = name if name is not None else file_stem(file_name)
        build_error = None
        # The file goes to the child in a folder removed once it has ended.
        with tempfile.TemporaryDirectory(prefix="html_mcp_import_") as folder:
            received = Path(folder) / "received"
            received.write_bytes(data)
            del data
            async with self.received_lock:
                # The folders an import that ends without an answer made, deepest first. An alias
                # the config already has, or a folder already holding anything, is not the import's
                # own: the import refuses either, so a take-back there would take another's files.
                try:
                    target = resolve_on_disk(self.project_dir, f"artifacts/{alias_file_name(alias)}")
                except DuplicateNameError:
                    target = self.project_dir / "artifacts" / alias_file_name(alias)
                ours = (not cannot_name_an_artifact(alias)
                        and nfc(alias) not in {nfc(existing) for existing in self._config_aliases(config_path)}
                        and not (target.exists() and (not target.is_dir() or any(target.iterdir()))))
                made = [path for path in (target, *target.parents) if not path.exists()] if ours else []
                self.importing = True
                try:
                    answer = await self._received_child(
                        {"do": "import", "project": str(self.project_dir), "config": str(config_path),
                         "data": str(received), "file_name": file_name, "alias": name,
                         "accept_loss": request.query.get("accept_loss") == "1", "port": self.config.port})
                    if "result" in answer:
                        build_error = await self._build_imported(answer["result"]["alias"])
                except ChildFailed as error:
                    if ours:
                        kind = Path(file_name).suffix[1:].lower()
                        _taken_back(config_path, alias, target, made, "hwpx" if kind == "hwp" else kind)
                    answer = {"failed": str(error)}
                finally:
                    self.importing = False
                    held, self.config_held = self.config_held, False
        if "result" in answer or held:
            try:
                await self.apply_config()
            except (FileNotFoundError, TypeError, ValueError, yaml.YAMLError) as error:
                await self.broadcast({"type": "config_error", "error": str(error), **self.project_state()})
        if "result" in answer:
            return web.json_response({"alias": answer["result"]["alias"], "report": answer["result"]["report"],
                                      "build_error": build_error})
        if answer.get("needs_confirmation"):
            return web.json_response({"needs_confirmation": True, "lines": answer["lines"]}, status=409)
        if "refused" in answer:
            raise web.HTTPBadRequest(text=_page_words(answer["refused"]))
        raise web.HTTPServiceUnavailable(text=f"import failed: {answer.get('failed')}")

    @staticmethod
    def _config_aliases(config_path: Path) -> set[str]:
        """The aliases the config at *config_path* names now; none when it cannot be read."""
        try:
            artifacts = (yaml.safe_load(config_path.read_bytes().decode("utf-8")) or {}).get("artifacts")
        except (OSError, ValueError, AttributeError, yaml.YAMLError):
            return set()
        return {str(alias) for alias in artifacts} if isinstance(artifacts, dict) else set()

    async def _build_imported(self, alias: str) -> str | None:
        """Build the imported artifact *alias* off the loop, before the config is applied, which
        then finds it built (C13); its error, which is kept so the config does not build it again.
        Any failure is the build's error: the import itself is done."""
        runtime = None
        try:
            runtime = self._runtime_of(load_config(self.config.config_path), alias)
            await asyncio.get_running_loop().run_in_executor(None, runtime.rebuild)
        except Exception as error:  # noqa: BLE001 - reported in the answer, as a build error
            if runtime is None:
                return str(error) or type(error).__name__
            runtime.build_error = str(error) or type(error).__name__
        self._note_build(runtime, True)
        return runtime.build_error

    async def stop_received(self, app: web.Application) -> None:
        """End an export or import still running as the server stops; its request answers 503."""
        await asyncio.gather(*(self._end_child(process) for process in list(self.received_children)))

    @staticmethod
    def _render_options(request: web.Request) -> tuple[int, bool]:
        try:
            dpi = int(request.query["dpi"]) if "dpi" in request.query else 96
        except ValueError as error:
            raise web.HTTPBadRequest(text="dpi must be an integer") from error
        if not 36 <= dpi <= 300:
            raise web.HTTPBadRequest(text="dpi must be in 36..300")
        gray_value = request.query["gray"] if "gray" in request.query else "1"
        if gray_value not in {"0", "1"}:
            raise web.HTTPBadRequest(text="gray must be 0 or 1")
        return dpi, gray_value == "1"

    def _render_path(self, written: str) -> Path:
        # A relative path is the project's and stays inside it. An absolute one, or one
        # from ~, is a place the caller chose outside the project, such as a scratch folder.
        path = Path(written).expanduser()
        try:
            if path.is_absolute():
                return resolve_on_disk(self.project_dir, path).resolve()
            out = resolve_on_disk(self.project_dir, path).resolve()
        except DuplicateNameError as error:
            raise web.HTTPConflict(text=str(error)) from error
        if not out.is_relative_to(self.project_dir):
            raise web.HTTPBadRequest(text="a relative save must stay inside the project directory")
        return out

    def _save_render(self, written: str, png: bytes) -> Path:
        # Saved here rather than by the caller, so the server knows the file as its own.
        out = self._render_path(written)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png)
        state = out.stat()
        self.saved_renders[out] = (state.st_mtime_ns, state.st_size)
        return out

    async def _printed(self, runtime: ArtifactRuntime) -> bytes:
        try:
            return await self._pdf(runtime)
        except Exception as error:
            raise web.HTTPServiceUnavailable(text=f"PDF export failed: {error}") from error

    async def render_pages(self, request: web.Request) -> web.Response:
        """Every page, or the pages named, as pngs in one folder from one print: a reviewer
        handed a deck's pages took one call per page, each answer spent in the transcript."""
        runtime = self.runtime(request)
        if runtime.alias in self.native_records:
            raise self._not_a_page(runtime, "a file's pages are drawn by its editor: render one page at a time")
        dpi, gray = self._render_options(request)
        if "save" not in request.query:
            raise web.HTTPBadRequest(text="save names the folder the pages go into")
        folder = self._render_path(request.query["save"])
        pdf = await self._printed(runtime)
        numbers = []
        for number, png in page_pngs(pdf, request.query.get("pages"), dpi, gray):
            self._save_render(str(folder / f"p{number}.png"), png)
            numbers.append(number)
        return web.json_response({"path": str(folder), "pages": numbers})

    async def render_page(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        try:
            page = int(request.query["page"])
        except (KeyError, ValueError) as error:
            raise web.HTTPBadRequest(text="page must be an integer") from error
        dpi, gray = self._render_options(request)
        # A one-line fix in one block does not need the whole page back: a target ref crops
        # the render to that block, at a fraction of the tokens the full page costs.
        # A box in page pixels, as an area comment holds one, crops the same way.
        target_ref = request.query.get("target")
        drawn = request.query.get("bbox")
        if runtime.alias in self.native_records:
            if target_ref is not None or drawn is not None:
                raise self._not_a_page(runtime, "a file's page is drawn whole: give page alone")
            png = await self._native_page(runtime, page, dpi, gray)
            if "save" not in request.query:
                return web.Response(body=png, content_type="image/png")
            return web.json_response({"path": str(self._save_render(request.query["save"], png))})
        if target_ref is not None and drawn is not None:
            raise web.HTTPBadRequest(text="target and bbox each name a part of the page, so give one")
        target_box = None
        if target_ref is not None or drawn is not None:
            self.drop_stale_layout()
            if runtime.space_revision != runtime.revision:
                await self._ensure_layout_checked(runtime, request.host)
            if runtime.space_revision != runtime.revision:
                raise web.HTTPConflict(
                    text="the layout check of the current revision did not finish, so the page's "
                         "size in pixels is unknown. Try again")
            if target_ref is not None and not target_ref.startswith(f"p{page}:"):
                raise web.HTTPBadRequest(text=f"target {target_ref!r} is not on page {page}")
            space_page = next((value for value in runtime.space_pages if value["number"] == page), None)
            if space_page is None:
                raise web.HTTPNotFound(text=f"page {page} is not in the artifact")
            if target_ref is not None:
                if target_ref not in space_page["nodes"]:
                    raise web.HTTPNotFound(text=f"unknown target {target_ref!r} on page {page}")
                target_box = (space_page["nodes"][target_ref]["bbox"], space_page["bbox"])
            else:
                try:
                    x1, y1, x2, y2 = (float(value) for value in drawn.split(","))
                except ValueError as error:
                    raise web.HTTPBadRequest(text="bbox reads x1,y1,x2,y2 in page pixels") from error
                if not (x1 < x2 and y1 < y2):
                    raise web.HTTPBadRequest(text="bbox needs x1 < x2 and y1 < y2")
                target_box = ((x1, y1, x2 - x1, y2 - y1), space_page["bbox"])
        pdf = await self._printed(runtime)
        pymupdf = pdf_reader()
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            if not 1 <= page <= doc.page_count:
                raise web.HTTPBadRequest(text=f"page must be in 1..{doc.page_count}")
            colorspace = pymupdf.csGRAY if gray else pymupdf.csRGB
            clip = None
            if target_box is not None:
                # The measurement is in page pixels and the PDF in points; the ratio of the
                # two page widths carries one into the other. A small margin keeps the
                # block's immediate surroundings in the picture.
                (x, y, w, h), page_bbox = target_box
                scale = doc[page - 1].rect.width / page_bbox[2]
                margin = 8.0
                clip = pymupdf.Rect(
                    max(0.0, x - margin) * scale,
                    max(0.0, y - margin) * scale,
                    min(page_bbox[2], x + w + margin) * scale,
                    min(page_bbox[3], y + h + margin) * scale,
                )
            png = doc[page - 1].get_pixmap(dpi=dpi, colorspace=colorspace, clip=clip).tobytes("png")
        if "save" not in request.query:
            return web.Response(body=png, content_type="image/png")
        return web.json_response({"path": str(self._save_render(request.query["save"], png))})

    async def _native_page(self, runtime: ArtifactRuntime, page: int, dpi: int, gray: bool) -> bytes:
        """Page *page* of a received file edited in place as its editor draws it: the editor's
        page opened in a headless browser on this server, the file loaded into it, the page found
        and shot. A deck's slide is printed from the page Read shows, which the editor's painter drew."""
        coordinator = self.natives.get(runtime.alias)
        editors = self.native_editors()
        if coordinator is None or editors["editors"] is None:
            raise web.HTTPServiceUnavailable(text=editors["reason"] or f"{runtime.alias}'s file cannot be read")
        if coordinator.fmt == "pptx":
            return await self._slide(runtime, coordinator, page, dpi, gray)
        app = "hwp" if coordinator.fmt == "hwpx" else "docx"
        url = f"http://127.0.0.1:{self.config.port}/_editors/{editors['editors']}/apps/{app}/"
        address = f"{artifact_address(runtime.alias)}/native/file?for=editor"
        stop: dict[str, Callable[[], None]] = {}
        try:
            async with self.pdf_lock:
                drawing = asyncio.get_running_loop().run_in_executor(
                    None, _native_png, url, address, f"document.{coordinator.fmt}", app, page, dpi, gray, stop)
                try:
                    # The drawing keeps its own bound; this one holds if the browser stops answering.
                    answer = await asyncio.wait_for(drawing, NATIVE_PAGE_SECONDS + 5)
                except asyncio.TimeoutError:
                    if "kill" in stop:
                        await asyncio.get_running_loop().run_in_executor(None, stop["kill"])
                    raise TimeoutError(f"the editor did not draw page {page} within {NATIVE_PAGE_SECONDS:g} s") \
                        from None
        except Exception as error:  # noqa: BLE001 - the browser or the editor failed; nothing was drawn
            raise web.HTTPServiceUnavailable(text=f"the page could not be drawn: {error}") from error
        if isinstance(answer, int):
            raise web.HTTPBadRequest(text=f"page must be in 1..{answer}")
        return answer

    async def _slide(self, runtime: ArtifactRuntime, coordinator: Any, page: int, dpi: int, gray: bool) -> bytes:
        """Slide *page* of a deck, its page made from the file as it is now."""
        try:
            await coordinator.project_now()
        except Exception as error:  # noqa: BLE001 - the worker or the painter failed; nothing was drawn
            raise web.HTTPServiceUnavailable(text=f"the slide could not be drawn: {error}") from error
        await self.catch_up()
        for _, png in page_pngs(await self._printed(runtime), str(page), dpi, gray):
            return png

    async def render_figure(self, request: web.Request) -> web.Response:
        """One figure of a report or a document as a vector PDF of the drawing's own size,
        for a paper that includes it as a graphic."""
        runtime = self.runtime(request)
        layout = runtime.config.layout
        if layout not in ("report", "document"):
            raise web.HTTPBadRequest(text="a figure is exported from a report or a document artifact")
        try:
            number = int(request.query["number"])
        except (KeyError, ValueError) as error:
            raise web.HTTPBadRequest(text="number must be an integer") from error
        url = f"http://127.0.0.1:{self.config.port}{artifact_address(runtime.alias)}/artifact?print=1"
        try:
            async with self.pdf_lock:
                pdf = await asyncio.get_running_loop().run_in_executor(
                    None, print_figure_pdf, url, number, layout == "report")
        except ValueError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        except Exception as error:
            raise web.HTTPServiceUnavailable(text=f"PDF export failed: {error}") from error
        if "save" not in request.query:
            return web.Response(body=pdf, content_type="application/pdf")
        return web.json_response({"path": str(self._save_render(request.query["save"], pdf))})

    async def project_file(self, request: web.Request) -> web.StreamResponse:
        return project_file(self.project_dir, request.match_info["path"])

    # ----- the file panel's rules (shared/files_panel.py) -----

    def panel_lists(self, path: str) -> bool:
        """Whether the file panel lists *path*: a file the watch patterns name, as the page
        reloads for, or one of PANEL_ALSO."""
        return name_matcher((*self.config.watch, *PANEL_ALSO))(path)

    def named_files(self) -> dict[str, str]:
        """The files the configuration names, each as a path in the project, which its check
        keeps them in, with what it is to its artifact."""
        named: dict[str, str] = {}
        for alias, artifact in self.config.artifacts.items():
            runtime = self.artifacts.get(alias)
            main_rel = (runtime.main_file.relative_to(self.project_dir).as_posix()
                        if runtime is not None and runtime.main_file.is_relative_to(self.project_dir)
                        else posixpath.normpath(artifact.main))
            named[main_rel] = f"the file the artifact {alias} shows"
            if artifact.content is not None:
                content_rel = (runtime.content_file.relative_to(self.project_dir).as_posix()
                               if runtime is not None and runtime.content_file is not None
                               and runtime.content_file.is_relative_to(self.project_dir)
                               else posixpath.normpath(artifact.content))
                named[content_rel] = f"the content the artifact {alias} is built from"
            for path in self._pages_kept(alias):
                named[path.relative_to(self.project_dir).as_posix()] = f"the page the file of the artifact {alias} was made from"
            if artifact.file is not None:
                named[posixpath.normpath(artifact.file)] = f"the file the artifact {alias} is edited in"
        return named

    def named_stay(self, moves: dict[str, str]) -> Callable[[], Awaitable[None]]:
        """A file the configuration names keeps its name and place: the file panel's rename or
        move that takes one elsewhere is refused, and the configuration is edited by hand."""
        name = next(iter(moves))
        raise web.HTTPConflict(text=f"{name} is {self.named_files()[name]}, and {DEFAULT_CONFIG_NAME} names it "
                                    "there, so it is not moved or renamed")

    def source_file(self, runtime: ArtifactRuntime) -> tuple[Path, str]:
        path = runtime.content_file or runtime.main_file
        try:
            relative = path.relative_to(self.project_dir).as_posix()
        except ValueError as error:
            raise web.HTTPForbidden(text="editable source must stay inside the project") from error
        if not path.is_file():
            raise web.HTTPNotFound(text=f"source not found: {relative}")
        return path, relative

    @staticmethod
    def read_source(path: Path) -> tuple[str, str]:
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise web.HTTPUnsupportedMediaType(text="source must be UTF-8 text") from error
        return text, hashlib.sha256(data).hexdigest()

    async def get_source(self, request: web.Request) -> web.Response:
        path, relative = self.source_file(self.runtime(request))
        text, revision = self.read_source(path)
        return web.json_response(
            {"path": relative, "text": text, "revision": revision},
            headers={"Cache-Control": "no-store"},
        )

    async def source_place(self, request: web.Request) -> web.Response:
        """Where in the edit file words selected on the page come from: {quote, prefix,
        suffix, title} -> {path, revision, line_start, column_start, line_end, column_end,
        whole}, in the editor's lines and columns."""
        path, relative = self.source_file(self.runtime(request))
        text, revision = self.read_source(path)
        data = await request.json()
        try:
            place = locate(text, str(data["quote"]), str(data["prefix"]), str(data["suffix"]), str(data["title"]))
        except (KeyError, TypeError) as error:
            raise web.HTTPBadRequest(text="quote, prefix, suffix and title are required") from error
        if place is None:
            raise web.HTTPNotFound(text=f"the selected words and their surroundings are not in {relative} as written")
        return web.json_response({"path": relative, "revision": revision, **asdict(place)})

    async def source_shown(self, request: web.Request) -> web.Response:
        """What the page shows of a selection in the edit file: {line_start, column_start,
        line_end, column_end} in the editor's lines and columns -> {quote, before, after,
        title}, without spacing."""
        path, relative = self.source_file(self.runtime(request))
        text, _ = self.read_source(path)
        data = await request.json()
        try:
            shown = shown_text(text, int(data["line_start"]), int(data["column_start"]),
                               int(data["line_end"]), int(data["column_end"]))
        except (KeyError, TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text=f"line_start, column_start, line_end and column_end: {error}") from error
        if not shown.quote:
            raise web.HTTPNotFound(text="the selection holds markup alone, which the page does not show")
        return web.json_response(asdict(shown))

    @staticmethod
    def _not_a_page(runtime: ArtifactRuntime, why: str) -> web.HTTPBadRequest:
        """The refusal of what only a page of HTML is asked, *why*; after the news, for a file made from one."""
        made = runtime.config.file
        return web.HTTPBadRequest(text=why if made is None else f"{now_a_file(runtime.alias, made)}; {why}")

    def _refuse_native_source(self, runtime: ArtifactRuntime) -> None:
        """A native artifact's content file is made from its working file, never edited."""
        if runtime.alias in self.native_records:
            raise web.HTTPBadRequest(
                text=f"{runtime.alias} is a file edited in place: its content.html is made from its "
                     f"working file, document.{Path(runtime.config.received).suffix[1:]}; edit the file with "
                     "edit_document")

    async def save_source(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        data = await request.json()
        # After the wait for the body: the artifact may have become a native one meanwhile.
        self._refuse_native_source(runtime)
        path, relative = self.source_file(runtime)
        if not isinstance(data.get("text"), str) or not isinstance(data.get("revision"), str):
            raise web.HTTPBadRequest(text="text and revision are required")
        _, current_revision = self.read_source(path)
        if data["revision"] != current_revision:
            return web.json_response(
                {"error": "source changed after it was opened", "revision": current_revision},
                status=409,
            )
        revision = self._replace_source(path, data["text"])
        runtime.store.refresh_source_anchors(path, relative)
        return web.json_response({"path": relative, "revision": revision})

    def _replace_source(self, path: Path, text: str) -> str:
        """Write the editable source in one step and return its new revision. The watcher
        sees the change like any save, so a templated artifact rebuilds from it."""
        encoded = text.encode("utf-8")
        staging_dir = self.project_dir / ".html-mcp-web"
        staging_dir.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "wb", dir=staging_dir, prefix="source-save-", suffix=".new", delete=False
            ) as handle:
                handle.write(encoded)
                temporary = Path(handle.name)
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
            shared_file.replace(temporary, path)
        finally:
            if temporary is not None:
                with contextlib.suppress(FileNotFoundError):
                    temporary.unlink()
        return hashlib.sha256(encoded).hexdigest()

    async def catch_up(self) -> None:
        """Bring the artifacts level with what is on disk.

        The watcher is how a change is normally noticed, and it is the faster way, but it
        is an event stream: its thread can stop delivering, and nothing downstream can
        tell that from a project nobody is editing. Everything then goes on describing the
        file as it was, and the layout check reports a clean pass on content the server
        has never read. So the files are asked directly whenever the state is read, which
        costs two stats an artifact and makes a stopped watcher slow rather than silent.
        """
        async with self.catching_up:
            for runtime in self.artifacts.values():
                with contextlib.suppress(DuplicateNameError):
                    self._refresh_runtime_paths(runtime)
            behind = [runtime for runtime in self.artifacts.values() if runtime.moved_on()]
            if not behind:
                return
            for runtime in behind:
                # Content never noted is content not yet built since the server started.
                if runtime.content_file is None or runtime.seen_content is not None:
                    logger.warning("%s changed on disk without the watcher saying so", runtime.alias)
                source = runtime.content_file or runtime.main_file
                source_seen = runtime.seen_content if runtime.content_file is not None else runtime.seen_main
                if runtime.stamp(source) != source_seen and source.is_file():
                    with contextlib.suppress(ValueError):
                        runtime.store.refresh_source_anchors(
                            source, source.relative_to(self.project_dir).as_posix())
                if runtime.content_file is not None and runtime.stamp(runtime.content_file) != runtime.seen_content:
                    runtime.rebuild()
                    if runtime.build_error is None:
                        self.generated_paths.add(runtime.main_file)
                runtime.revision += 1
                runtime.reset_layout()
                runtime.note_files()
            await self.broadcast({"type": "artifacts_changed", "path": None, **self.project_state()})

    async def get_state(self, request: web.Request) -> web.Response:
        # An agent reads completion off this state, and an artifact outside every review
        # tab had nothing that ran the check it waited for. The check is started here, one
        # at a time, and a later state carries its result.
        await self.catch_up()
        self.drop_stale_layout()
        if not self.headless_check.locked():
            for runtime in self.artifacts.values():
                if runtime.space_revision != runtime.revision and runtime.main_file.is_file():
                    asyncio.ensure_future(self._ensure_layout_checked(runtime, request.host))
                    break
        return web.json_response(self.project_state())

    async def apply_config(self) -> None:
        if self.importing:
            # Applied by the import once it ends (import_received).
            self.config_held = True
            return
        config = load_config(self.config.config_path)
        if config.port != self.config.port:
            raise ValueError(
                f"port changed from {self.config.port} to {config.port}; the new port applies when the agent restarts"
            )
        replacements = self._create_artifacts(config)
        for alias, replacement in replacements.items():
            current = self.artifacts[alias] if alias in self.artifacts else None
            if current is not None and current.config == replacement.config:
                replacements[alias] = current
            elif current is not None:
                replacement.revision = current.revision + 1
        if config.page_token:
            page_token.ensure_token()
        self.config = config
        self.shared = config.shared_uids()
        self.artifacts = replacements
        self._sync_natives()
        self.watch_natives()
        self.watcher.set_roots(self._artifact_roots())
        await self._close_unshared()
        # Turning the banned words on or off changes what the check finds.
        self.drop_stale_layout()
        state = self.project_state()
        await self.broadcast({"type": "config_reloaded", **state})
        self._check_shown(self.artifacts.values())

    async def update_layout(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        data = await request.json()
        try:
            revision = int(data["revision"])
            produced_by = str(data["static"])
            check = data["check"]
            settled = data["settled"]
            if not isinstance(settled, bool):
                raise ValueError("settled must be true or false")
            errors = data["errors"]
            warnings = data["warnings"]
            for name, found in (("errors", errors), ("warnings", warnings)):
                if not isinstance(found, list) or not all(isinstance(value, str) and value for value in found):
                    raise ValueError(f"{name} must be a list of non-empty strings")
            space_pages = validated_space_pages(data["space"])
        except (KeyError, TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        # A result from a page running other code than this server serves is not this
        # server's check: a page left open across a restart went on posting results made
        # with the rules from before it, and they were recorded against new revisions.
        if produced_by != self.static_tag():
            raise web.HTTPConflict(
                text=f"layout result comes from page code {produced_by}; this server serves "
                     f"{self.static_tag()}. Reload the review page.")
        if runtime.check_token is None or check != runtime.check_token:
            raise web.HTTPConflict(text="layout results are recorded only from the server's own check")
        if revision != runtime.revision:
            raise web.HTTPConflict(text=f"layout revision {revision} does not match current revision {runtime.revision}")
        # Measured before its fonts or images arrived, the page reports again once they have,
        # and that report is the one kept.
        if not settled:
            return web.json_response(self.artifact_state(runtime))
        runtime.layout_revision = revision
        runtime.layout_errors = list(errors)
        runtime.layout_warnings = list(warnings)
        runtime.space_revision = revision
        runtime.layout_static = produced_by
        runtime.space_pages = space_pages
        runtime.layout_room = room_for_errors(errors, space_pages)
        await self.broadcast({"type": "layout_checked", **self.project_state()})
        return web.json_response(self.artifact_state(runtime))

    async def _ensure_layout_checked(self, runtime: ArtifactRuntime, host: str) -> None:
        """Run the server's own layout check of the current revision.

        The check is browser work: the review page's scripts measure the artifact and post
        the result back. Browsers measure a few pixels apart, and the same content
        overflowed at one pixel ratio and fitted at another, so the result recorded is
        always this one: a headless Chrome on this host at its default pixel ratio, the
        browser the PDF and pptx exports print with. Its page carries a token that
        update_layout requires, and one check runs at a time.
        """
        if runtime.space_revision == runtime.revision:
            return
        if chrome.binary() is None or self.closing:
            return
        task = asyncio.current_task()
        self.check_tasks.add(task)
        try:
            await self._run_layout_check(runtime, host)
        finally:
            self.check_tasks.discard(task)

    async def _run_layout_check(self, runtime: ArtifactRuntime, host: str) -> None:
        import secrets

        async with self.headless_check:
            if runtime.space_revision == runtime.revision:
                return
            runtime.check_token = secrets.token_urlsafe(16)
            # Read before the page reads them, so a list saved in between leaves this result stale.
            runtime.layout_banned = self.banned_words(runtime.alias)
            profile = chrome.profile("html_mcp_check_")
            address = f"http://{host}/?{urlencode({'artifact': runtime.alias, 'check': runtime.check_token})}"
            # A page that asks for its token gets it as a cookie, which the browser takes once
            # it has started on a blank page: on its command line the token would be anyone's
            # on this machine to read.
            process = chrome.start(profile, "about:blank" if self.config.page_token else address)
            run = (process, profile)
            self.check_runs.add(run)
            try:
                if self.config.page_token:
                    try:
                        await asyncio.get_running_loop().run_in_executor(None, chrome.open_page, process, profile, address)
                    except Exception as error:
                        logger.warning("the layout check's browser did not open the review page: %s", error)
                        return
                for _ in range(int(self.LAYOUT_CHECK_SECONDS / 0.5)):
                    if runtime.space_revision == runtime.revision:
                        return
                    await asyncio.sleep(0.5)
            finally:
                runtime.check_token = None
                # Shielded, so a cancelled check still waits for its browser to exit before
                # the profile goes: removed under a running browser, files came back into it.
                await asyncio.shield(self._ending(process, profile))
                chrome.remove(profile)
                self.check_runs.discard(run)
                self.check_endings.pop(process, None)

    def _ending(self, process: subprocess.Popen, profile: str) -> asyncio.Future:
        """The task that ends a checking browser on *profile* and every process under it and
        waits until they exit, started when first asked for."""
        if process not in self.check_endings:
            self.check_endings[process] = asyncio.get_running_loop().run_in_executor(None, chrome.stop, process, profile)
        return self.check_endings[process]

    async def layout_state(self, request: web.Request) -> web.Response:
        """The current revision's layout errors, once a browser has checked it.

        One answer either way: the check is started or waited for here, so the agent never
        receives a count that means "not yet" and has to ask again.
        """
        runtime = self.runtime(request)
        if runtime.alias in self.native_records:
            raise self._not_a_page(runtime, "a file keeps its own layout; check it with image()")
        if runtime.digest() is None:
            # Nothing to check: say what is missing now rather than wait on a browser.
            return web.json_response({"revision": runtime.revision, "errors": None,
                                      "error": runtime.missing_file()})
        no_browser = chrome.binary() is None
        self.drop_stale_layout()
        if runtime.layout_revision != runtime.revision and not no_browser:
            await self._ensure_layout_checked(runtime, request.host)
        checked = runtime.layout_revision == runtime.revision
        data: dict[str, Any] = {
            "revision": runtime.revision,
            "errors": list(runtime.layout_errors) if checked else None,
        }
        # Only when there are any: most answers have none, and every key is read by a model.
        if checked and runtime.layout_warnings:
            data["warnings"] = list(runtime.layout_warnings)
        if not checked:
            # Said at once when nothing can check: waiting would only end in the same answer.
            data["unchecked"] = (f"{chrome.MISSING}, so nothing can check the layout" if no_browser
                                 else "the layout check did not finish. Try again")
        if runtime.build_error is not None:
            data["build_error"] = runtime.build_error
        # The planning record beside the edit file, `<alias>.FLOORPLAN.md`, is prose too,
        # under the neutral guidelines, which ask for one.
        guidelines = self.artifact_guideline(runtime.alias)
        floorplan = None
        if guidelines and guidelines[0].parent.name in NEUTRAL.values():
            try:
                floorplan_path = resolve_on_disk(
                    (runtime.content_file or runtime.main_file).parent,
                    f"{alias_file_name(runtime.alias)}.FLOORPLAN.md",
                )
            except DuplicateNameError as error:
                raise web.HTTPConflict(text=str(error)) from error
            floorplan = floorplan_semicolons(floorplan_path)
        if floorplan is not None:
            data["floorplan"] = floorplan
        return web.json_response(data)

    async def measure_space(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        try:
            # A stated revision guards against measuring a page that changed underneath;
            # left out, the current one is meant, without an inspect round to learn it.
            revision = int(request.query["revision"]) if "revision" in request.query else runtime.revision
            page_number = int(request.query["page"])
            clearance = float(request.query["clearance"])
            min_width = float(request.query["min_width"]) if "min_width" in request.query else 0.0
            min_height = float(request.query["min_height"]) if "min_height" in request.query else 0.0
            if revision < 1 or page_number < 1:
                raise ValueError("revision and page must be positive integers")
            dimensions = (clearance, min_width, min_height)
            if not all(math.isfinite(value) and value >= 0 for value in dimensions):
                raise ValueError("clearance and minimum dimensions must be finite and non-negative")
        except (KeyError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        if revision != runtime.revision:
            raise web.HTTPConflict(text=f"requested revision {revision} does not match current revision {runtime.revision}")
        self.drop_stale_layout()
        if runtime.space_revision != revision:
            await self._ensure_layout_checked(runtime, request.host)
        if runtime.space_revision != revision:
            raise web.HTTPConflict(
                text=f"the layout check of revision {revision} did not finish, so its space is unknown. Try again"
            )
        page = next((value for value in runtime.space_pages if value["number"] == page_number), None)
        if page is None:
            raise web.HTTPNotFound(text=f"page {page_number} does not exist")
        target_ref = request.query["target"] if "target" in request.query else None
        if target_ref is None:
            scope = page["bbox"]
            child_refs = page["children"]
            node = None
        else:
            try:
                node = page["nodes"][target_ref]
            except KeyError as error:
                raise web.HTTPNotFound(text=f"unknown target {target_ref!r} on page {page_number}") from error
            scope = node["bbox"]
            child_refs = node["children"]
        children = [page["nodes"][ref] for ref in child_refs]
        obstacles = [child["bbox"] for child in children]
        if node is not None:
            obstacles.extend(node["lines"])
            if node["kind"] == "object" and not obstacles:
                # The drawn extent is what an SVG actually covers; without it the whole
                # box counts as occupied and empty sides of a drawing stay invisible.
                obstacles.append(node["content_bbox"] if "content_bbox" in node else node["bbox"])
        clipped_content = [value for box in obstacles if (value := intersection(box, scope)) is not None]
        content_bbox = union_bbox(clipped_content)
        scope_area = scope[2] * scope[3]
        used_area = union_area(obstacles, scope)
        result: dict[str, Any] = {
            "artifact": runtime.alias,
            "revision": revision,
            "page": page_number,
            "target": target_ref,
            "bbox": [round(value, 2) for value in scope],
            "clearance": clearance,
            "content_bbox": None if content_bbox is None else [round(value, 2) for value in content_bbox],
            "unused_ratio": round(1 - used_area / scope_area, 4) if scope_area > 0 else 0.0,
            "children": [
                {
                    "ref": ref,
                    "kind": child["kind"],
                    "element": child["element"],
                    "bbox": [round(value, 2) for value in child["bbox"]],
                    **({"row": child["row"], "column": child["column"]} if "row" in child else {}),
                }
                for ref, child in zip(child_refs, children)
            ],
            "free_regions": maximal_free_regions(scope, obstacles, clearance, min_width, min_height),
        }
        if content_bbox is not None:
            result["edge_space"] = {
                "top": round(content_bbox[1] - scope[1], 2),
                "right": round(scope[0] + scope[2] - content_bbox[0] - content_bbox[2], 2),
                "bottom": round(scope[1] + scope[3] - content_bbox[1] - content_bbox[3], 2),
                "left": round(content_bbox[0] - scope[0], 2),
            }
        if node is not None:
            result["kind"] = node["kind"]
            result["element"] = node["element"]
            result["padding"] = node["padding"]
            result["overflow"] = node["overflow"]
            if "width_constraints" in node:
                result["width_constraints"] = node["width_constraints"]
            if node["lines"]:
                last_line = sorted(node["lines"], key=lambda box: (box[1], box[0]))[-1]
                result["text"] = {
                    "line_count": len(node["lines"]),
                    "last_line_right_space": round(scope[0] + scope[2] - last_line[0] - last_line[2], 2),
                    "remaining_vertical_space": round(scope[1] + scope[3] - last_line[1] - last_line[3], 2),
                }
        return web.json_response(result)

    @refused_as_json
    async def list_comments(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        status = request.query["status"] if "status" in request.query else None
        if status is not None and status not in STATUSES:
            raise web.HTTPBadRequest(text="status must be open, resolved or archived")
        return web.json_response({"comments": [comment_json(comment) for comment in runtime.store.list(status=status)]})

    @refused_as_json
    async def get_comment(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        try:
            comment = runtime.store.get(request.match_info["comment_id"])
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        return web.json_response(comment_json(comment))

    @refused_as_json
    async def add_comment(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        data = await request.json()
        try:
            raw_anchor = data["anchor"]
            if raw_anchor.get("kind") == "source":
                path, relative = self.source_file(runtime)
                _, revision = self.read_source(path)
                if data.get("source_revision") != revision:
                    raise web.HTTPConflict(
                        text="source changed after this text was selected; reload and select again"
                    )
                if nfc(str(raw_anchor.get("file") or "")) != nfc(relative):
                    raise ValueError("source anchor must use this artifact's edit_file")
                anchor = capture_source_anchor(
                    path,
                    relative,
                    int(raw_anchor["line_start"]),
                    int(raw_anchor["line_end"]),
                    int(raw_anchor["column_start"]),
                    int(raw_anchor["column_end"]),
                )
                if not anchor.quote.strip():
                    raise ValueError("source anchor quote must not be empty")
            else:
                anchor = anchor_from_dict(raw_anchor)
            author = data["author"] if "author" in data else "human"
            if author not in {"human", "agent"}:
                raise ValueError("invalid author")
            comment = runtime.store.add(anchor, str(data["text"]), author=author)
        except web.HTTPException:
            raise
        except (KeyError, TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        await self.broadcast({"type": "comment_added", "artifact": runtime.alias, "comment": comment_json(comment)})
        return web.json_response(comment_json(comment), status=201)

    @refused_as_json
    async def reply_comment(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        data = await request.json()
        comment_id = request.match_info["comment_id"]
        author = data["author"] if "author" in data else "human"
        if author not in {"human", "agent"}:
            raise web.HTTPBadRequest(text="invalid author")
        try:
            comment = runtime.store.reply(comment_id, str(data["text"]), author,
                                          [str(value) for value in data["edits"]] if "edits" in data else None)
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        except (TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        await self.broadcast({"type": "comment_updated", "artifact": runtime.alias, "comment": comment_json(comment)})
        return web.json_response(comment_json(comment))

    def _anchor_text_survives(self, runtime: ArtifactRuntime, comment: Comment) -> bool:
        """Whether the spot a comment points at still reads the same in the artifact.

        The spot is the quote in its stored context. The quote alone proved nothing:
        lambda*delay rewritten into Sigma(lambda*delay) still contains the old quote, and
        the warning fired on a sentence that had just been changed. Context that is gone
        means the edit reached this spot; all of it intact means it was not touched, which
        is normal for a question or for a change made elsewhere, so it is reported rather
        than refused. Spacing is dropped on both sides: the anchor carries the rendered
        page's spacing, the artifact the source's.
        """
        anchor = comment.anchor.to_dict()
        if anchor["kind"] != "text":
            return False
        quote = "".join(anchor["quote"].split())
        if not quote:
            return False
        spot = "".join((anchor["prefix"] + anchor["quote"] + anchor["suffix"]).split())
        # The comments are already updated when this runs; an artifact renamed away in
        # between must not turn that finished update into a 500. Gone means not surviving.
        try:
            return spot in "".join(artifact_text(runtime.main_file).split())
        except FileNotFoundError:
            return False

    @refused_as_json
    async def export_comments(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        data = await request.json()
        try:
            ids = data["comment_ids"]
            if not isinstance(ids, list) or not all(isinstance(key, str) for key in ids):
                raise ValueError("comment_ids must be a list of strings")
            return web.json_response(runtime.store.export_comments(ids))
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        except (OSError, TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error

    @refused_as_json
    async def update_comments(self, request: web.Request) -> web.Response:
        """The agent's batch: replies, a draft of replies, or rewrites of its own entries.
        A thread's status is the reviewer's, set by /comments/status from the page."""
        runtime = self.runtime(request)
        data = await request.json()
        try:
            if "status" in data:
                raise ValueError(STATUS_FROM_PAGE)
            if "author" in data:
                raise ValueError("the batch is the agent's; the reviewer replies on a thread of its own")
            replies_file = data.get("replies_file")
            entry_edits = data.get("entry_edits")
            comment_ids = data["comment_ids"] if replies_file is None and entry_edits is None else []
            message = data["message"] if "message" in data else ""
            edited_files = data["edited_files"] if "edited_files" in data else None
            if not isinstance(comment_ids, list) or not all(isinstance(value, str) for value in comment_ids):
                raise ValueError("comment_ids must be a list of strings")
            if not isinstance(message, str):
                raise ValueError("message must be a string")
            if edited_files is not None and (
                not isinstance(edited_files, list) or not all(isinstance(value, str) for value in edited_files)
            ):
                raise ValueError("edited_files must be a list of strings")
            # By comment, the stamp of the last entry the agent had been handed.
            read_until = data["read_until"] if "read_until" in data else None
            if read_until is not None and (
                not isinstance(read_until, dict) or not all(isinstance(value, str) for value in read_until.values())
            ):
                raise ValueError("read_until must map comment ids to stamps")
            if replies_file is not None:
                if not isinstance(replies_file, str) or any(
                    key in data for key in ("comment_ids", "message", "entry_edits", "read_until")
                ):
                    raise ValueError("a draft is given alone")
                comments = runtime.store.reply_file(replies_file, edits=edited_files)
            elif entry_edits is not None:
                # Rewrites of the agent's own entries: {comment, entry, updated, text} each,
                # the updated stamp being the comment's as the agent read it.
                if any(key in data for key in ("comment_ids", "message", "read_until")):
                    raise ValueError("entry_edits excludes other updates")
                if not isinstance(entry_edits, list) or not all(
                    isinstance(item, dict) and isinstance(item.get("comment"), str)
                    and isinstance(item.get("entry"), str)
                    and isinstance(item.get("updated"), str) and isinstance(item.get("text"), str)
                    for item in entry_edits
                ):
                    raise ValueError("entry_edits must be a list of {comment, entry, updated, text}")
                comments = runtime.store.edit_agent_entries(
                    [(item["comment"], item["entry"], item["text"]) for item in entry_edits],
                    {item["comment"]: item["updated"] for item in entry_edits})
            else:
                comments = runtime.store.update_many(comment_ids, "agent", message, edits=edited_files,
                                                     read_until=read_until)
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        except (TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        result: dict[str, Any] = {
            "updated": [
                {"id": comment.id, "status": comment.status, "updated": comment.updated}
                for comment in comments
            ]
        }
        # An agent reporting an edit, with the files it touched, is told where the quoted
        # text is still in the artifact unchanged: normal when the fix landed elsewhere (a
        # heading anchored over the body it asked about), and the one hint that the edit
        # went to the wrong place when it was not.
        if edited_files:
            untouched = [comment.id for comment in comments if self._anchor_text_survives(runtime, comment)]
            if untouched:
                result["note"] = (
                    f"anchor text unchanged for {', '.join(untouched)}; normal when the fix landed "
                    "in the files recorded, and the place to look if it was meant to change that text"
                )
        await self.broadcast({
            "type": "comments_updated",
            "artifact": runtime.alias,
            "comment_ids": [comment.id for comment in comments],
        })
        return web.json_response(result)

    @refused_as_json
    async def set_comment_status(self, request: web.Request) -> web.Response:
        """The reviewer gives the picked comments one status in one call, and the page one
        notice. An undo that resolves comments again gives each the moment it was resolved
        at before, by id (resolved)."""
        runtime = self.runtime(request)
        data = await json_object(request)
        if data is None:
            return refusal(400, "the body must be a JSON object")
        ids = data["ids"] if "ids" in data else None
        status = data["status"] if "status" in data else None
        times = data["resolved"] if "resolved" in data else {}
        if not isinstance(ids, list) or not all(isinstance(comment_id, str) for comment_id in ids):
            return refusal(400, "ids must be a list of comment ids")
        if status not in STATUSES:
            return refusal(400, "status must be open, resolved or archived")
        try:
            if not isinstance(times, dict) or (times and status != "resolved") or not set(times) <= set(ids):
                raise ValueError
            for moment in times.values():
                datetime.fromisoformat(moment)
        except (TypeError, ValueError):
            return refusal(400, "resolved must map ids being resolved to the ISO times they were resolved at before")
        if ids:
            try:
                runtime.store.update_many(ids, "human", "", status=status, resolved_at=times)
            except KeyError as error:
                return refusal(404, error.args[0])
            except ValueError as error:
                return refusal(400, str(error))
        await self.broadcast({"type": "comments_updated", "artifact": runtime.alias, "comment_ids": ids})
        return web.json_response({"ids": ids, "status": status})

    @refused_as_json
    async def edit_comment_entry(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        data = await request.json()
        comment_id = request.match_info["comment_id"]
        author = data["author"] if "author" in data else "human"
        if author not in {"human", "agent"}:
            raise web.HTTPBadRequest(text="invalid author")
        try:
            thread = runtime.store.get(comment_id).thread
            index = int(data["index"])
        except (KeyError, TypeError, ValueError):
            thread, index = [], -1
        if 0 <= index < len(thread) and (refused := self._not_theirs(request, thread[index])) is not None:
            return refused
        try:
            comment = runtime.store.edit_entry(comment_id, int(data["index"]), str(data["text"]), author)
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        except (IndexError, TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        await self.broadcast({"type": "comment_updated", "artifact": runtime.alias, "comment": comment_json(comment)})
        return web.json_response(comment_json(comment))

    @refused_as_json
    async def delete_comment_entry(self, request: web.Request) -> web.Response:
        """The reviewer deletes a message they wrote. A thread's first message goes with its
        thread. What the agent wrote and the records of applying and rejecting stay."""
        runtime = self.runtime(request)
        comment_id = request.match_info["comment_id"]
        data = await json_object(request)
        if data is None:
            return refusal(400, "the body must be a JSON object")
        try:
            index = int(data["index"])
        except (KeyError, TypeError, ValueError):
            return refusal(400, "index is required")
        try:
            thread = runtime.store.get(comment_id).thread
        except KeyError:
            thread = []
        if not 0 <= index < len(thread):
            return refusal(404, f"no such entry in {comment_id}")
        entry = thread[index]
        if (refused := self._not_theirs(request, entry)) is not None:
            return refused
        if entry.author != "human" or entry.applied or entry.rejected:
            return refusal(409, "you can only delete your own messages")
        if index == 0:
            runtime.store.delete(comment_id)
            await self.broadcast({"type": "comment_deleted", "artifact": runtime.alias, "comment_id": comment_id})
            return web.json_response({"deleted": comment_id})
        comment = runtime.store.remove_entry(comment_id, entry.id)
        await self.broadcast({"type": "comment_updated", "artifact": runtime.alias, "comment": comment_json(comment)})
        return web.json_response(comment_json(comment))

    @refused_as_json
    async def suggest_comment(self, request: web.Request) -> web.Response:
        """The agent proposes a change to the editable source on one thread, or with ops to the deck."""
        runtime = self.runtime(request)
        data = await request.json()
        if "ops" in data:
            return await self._suggest_batch(request, runtime, data)
        self._refuse_native_source(runtime)
        path, relative = self.source_file(runtime)
        try:
            changes = [(str(change["old"]), str(change["new"])) for change in data["changes"]]
            text, _ = self.read_source(path)
            # Every piece is found in the file now, so the proposal the reviewer sees is
            # measured against the source rather than against what the agent remembered.
            locate_fragments(text, changes)
            if all(old == new for old, new in changes):
                raise ValueError("the edits leave the source as it is")
            comment = runtime.store.suggest(
                request.match_info["comment_id"], str(data["updated"]), str(data["text"]),
                SuggestedEdit(file=relative, changes=changes))
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        except (TypeError, ValueError) as error:
            raise web.HTTPConflict(text=str(error)) from error
        await self.broadcast({"type": "comment_updated", "artifact": runtime.alias, "comment": comment_json(comment)})
        return web.json_response(comment_json(comment))

    async def _suggest_batch(self, request: web.Request, runtime: ArtifactRuntime, data: dict[str, Any]) -> web.Response:
        """The agent proposes a batch of edit_document's operations for a deck edited as a file."""
        from .native.routes import NativeRoutes
        from .native.session import Stale
        from .native.suggest import suggested

        coordinator = self.natives.get(runtime.alias)
        if coordinator is None or coordinator.fmt != "pptx":
            self._refuse_native_source(runtime)
            raise web.HTTPBadRequest(text=f"ops go with a PowerPoint file, which {runtime.alias} is not; give changes")
        revision, sha256, ops = NativeRoutes.batch(data)
        comment_id = request.match_info["comment_id"]
        try:
            suggestion = await suggested(coordinator, self._working_file(coordinator), revision, sha256, ops)
            comment = runtime.store.suggest(comment_id, str(data["updated"]), str(data["text"]), suggestion)
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        except (TypeError, ValueError, Stale) as error:
            raise web.HTTPConflict(text=str(error)) from error
        except RuntimeError as error:  # the host or Node failed
            raise web.HTTPServiceUnavailable(text=str(error)) from error
        await self.broadcast({"type": "comment_updated", "artifact": runtime.alias, "comment": comment_json(comment)})
        return web.json_response(comment_json(comment))

    def _working_file(self, coordinator: Any) -> str:
        return (coordinator.folder / f"document.{coordinator.fmt}").relative_to(self.project_dir).as_posix()

    async def _apply_batch(self, runtime: ArtifactRuntime, comment: Comment, updated: str) -> Comment:
        """Write the batch *comment* suggests into the deck as edit_document does, on the revision it was
        written on, and record it. The thread is held to what the reviewer saw before the file is written, and
        a word added to it while the file was does not lose the record."""
        coordinator, suggestion = self.natives.get(runtime.alias), comment.suggestion
        if coordinator is None or nfc(suggestion.file) != nfc(file := self._working_file(coordinator)):
            raise ValueError(f"the proposal is for {suggestion.file}, which {runtime.alias} is not edited in now")
        if comment.updated != updated or comment.status != "open":
            raise ValueError("the comment changed since it was read")
        if (place := (runtime.alias, comment.id)) in self._applying:
            raise ValueError("the suggestion is being applied")
        self._applying.add(place)
        try:
            batch = suggestion.batch
            await coordinator.agent_edit(batch["revision"], batch["ops"], batch["sha256"], late=True)
            now = runtime.store.get(comment.id)
            if now.suggestion != suggestion:
                return now
            return runtime.store.apply_suggestion(comment.id, now.updated, lambda _: [file])
        finally:
            self._applying.discard(place)

    @refused_as_json
    async def withdraw_suggestion(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        data = await request.json()
        try:
            comment = runtime.store.withdraw_suggestion(
                request.match_info["comment_id"], str(data["updated"]), str(data["text"]))
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        except (TypeError, ValueError) as error:
            raise web.HTTPConflict(text=str(error)) from error
        await self.broadcast({"type": "comment_updated", "artifact": runtime.alias, "comment": comment_json(comment)})
        return web.json_response(comment_json(comment))

    @refused_as_json
    async def apply_suggestion(self, request: web.Request) -> web.Response:
        """The reviewer writes a thread's proposal into the source, as the Source view saves."""
        runtime = self.runtime(request)
        data = await request.json()
        comment = None
        with contextlib.suppress(KeyError):
            comment = runtime.store.get(request.match_info["comment_id"])
        if comment is not None and comment.suggestion is not None and comment.suggestion.batch is not None:
            try:
                comment = await self._apply_batch(runtime, comment, str(data["updated"]))
            except (KeyError, ValueError) as error:
                raise web.HTTPConflict(text=str(error)) from error
            except RuntimeError as error:  # the host, the worker or Node failed; nothing was written
                raise web.HTTPServiceUnavailable(text=str(error)) from error
            await self.broadcast({"type": "comment_updated", "artifact": runtime.alias, "comment": comment_json(comment)})
            return web.json_response(comment_json(comment))
        self._refuse_native_source(runtime)
        path, relative = self.source_file(runtime)

        def write(suggestion: SuggestedEdit) -> list[str]:
            if nfc(suggestion.file) != nfc(relative):
                raise ValueError(f"the proposal is for {suggestion.file}, and this artifact now edits {relative}")
            text, _ = self.read_source(path)
            # Looked for again: a source that moved under the proposal refuses it instead
            # of writing something the reviewer did not see.
            self._replace_source(path, swap_fragments(text, suggestion.changes))
            return [relative]

        try:
            comment = runtime.store.apply_suggestion(request.match_info["comment_id"], str(data["updated"]), write)
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        except (TypeError, ValueError) as error:
            raise web.HTTPConflict(text=str(error)) from error
        runtime.store.refresh_source_anchors(path, relative)
        comment = runtime.store.get(comment.id)
        await self.broadcast({"type": "comment_updated", "artifact": runtime.alias, "comment": comment_json(comment)})
        return web.json_response(comment_json(comment))

    @refused_as_json
    async def reject_suggestion(self, request: web.Request) -> web.Response:
        """The reviewer turns down the agent's suggestion: it leaves the thread, and the
        record in its place says what it was."""
        runtime = self.runtime(request)
        comment_id = request.match_info["comment_id"]
        data = await json_object(request)
        if data is None or "updated" not in data or not isinstance(data["updated"], str) or not data["updated"]:
            return refusal(400, "updated stamp is required")
        try:
            comment = runtime.store.reject_suggestion(comment_id, data["updated"])
        except KeyError:
            return refusal(404, f"no comment {comment_id}")
        except ValueError as error:
            return refusal(409, str(error))
        await self.broadcast({"type": "comment_updated", "artifact": runtime.alias, "comment": comment_json(comment)})
        return web.json_response(comment_json(comment))

    @refused_as_json
    async def delete_comment(self, request: web.Request) -> web.Response:
        runtime = self.runtime(request)
        comment_id = request.match_info["comment_id"]
        # On a shared page a thread goes only with every message a person wrote in it theirs.
        try:
            thread = runtime.store.get(comment_id).thread
        except KeyError:
            thread = []
        for entry in thread:
            if entry.author == "human" and (refused := self._not_theirs(request, entry)) is not None:
                return refused
        try:
            runtime.store.delete(comment_id)
        except KeyError as error:
            raise web.HTTPNotFound(text=str(error)) from error
        await self.broadcast({"type": "comment_deleted", "artifact": runtime.alias, "comment_id": comment_id})
        return web.Response(status=204)

    # What acts as the owner beyond this page, by method and path: a teammate on a shared page is
    # refused it. Everything else, Call agent and the source included, is theirs as well.
    OWNER_ONLY = (
        (("POST",), "/update"),
        (("GET", "POST"), "/share"),
        (("POST",), "/import"),
    )

    @web.middleware
    async def _owners_own(self, request: web.Request,
                          handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
        """Refuse a teammate what acts as the owner (OWNER_ONLY), and write what the request
        writes in the comments under its writer's account."""
        method = "GET" if request.method == "HEAD" else request.method
        if not accounts.is_owner(request) and any(
                method in methods and (request.path == prefix or request.path.startswith(prefix + "/"))
                for methods, prefix in self.OWNER_ONLY):
            raise web.HTTPForbidden(text=f"Only {accounts.name_of(accounts.owner())}, whose page this is, can do this.")
        token = WRITER.set(request.get("account"))
        try:
            return await handler(request)
        finally:
            WRITER.reset(token)

    async def account(self, request: web.Request) -> web.Response:
        """Who is looking: the account, or null on a page that is not shared, the owner's name,
        whether the one looking is the owner, whether the page is shared, and whether it can be:
        on Linux, from a project with a configuration to write share into."""
        return web.json_response({"account": request.get("account"), "owner": accounts.name_of(accounts.owner()),
                                  "owner_view": accounts.is_owner(request), "sharing": self.shared is not None,
                                  "can_share": sys.platform.startswith("linux") and self.config.config_path is not None})

    async def share_accounts(self, request: web.Request) -> web.Response:
        """The people the owner can share the page with (accounts.people)."""
        return web.json_response(await asyncio.to_thread(accounts.people, accounts.owner(), self.shared))

    async def share(self, request: web.Request) -> web.Response:
        """Share the page with the accounts named, written into the configuration as share,
        which applies at once. The rest of the file stays as it was."""
        data = await json_object(request)
        names = data.get("accounts") if data is not None else None
        if not isinstance(names, list):
            return refusal(400, "accounts must be a list of account names")
        path = self.config.config_path
        if path is None:
            return refusal(409, f"this project has no {DEFAULT_CONFIG_NAME}")
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        raw["share"] = names
        try:
            Config.from_dict(raw, path)
        except ValueError as error:
            return refusal(400, str(error))
        _set_config_key(path, "share", names)
        await self.apply_config()
        return web.json_response({"share": self.config.share})

    def _not_theirs(self, request: web.Request, entry: Any) -> web.Response | None:
        """On a shared page, a 403 for changing a message another person wrote. The owner keeps
        the messages written before the page was shared, which name no one."""
        if self.shared is None:
            return None
        owner = accounts.is_owner(request)
        if entry.account != request.get("account") and not (owner and entry.account is None):
            return refusal(403, "you can only change your own messages")
        return None

    def _pressed(self, body: dict[str, Any]) -> None:
        """On a shared page, note who pressed when it was not the owner, for the line the agent
        wakes to."""
        writer = WRITER.get()
        if writer is not None and writer != accounts.name_of(accounts.owner()):
            self.pressers[self.review.calls + 1] = writer
            for old in sorted(self.pressers)[:-50]:
                del self.pressers[old]

    async def _close_unshared(self) -> None:
        """Close the pages the page would no longer answer: with share set, each but the owner's
        and those of the accounts listed, including pages opened before it was set, whose
        account is not known; with share gone under a page token, each teammate's."""
        owner = accounts.name_of(accounts.owner())
        allowed = {*(self.config.share or []), owner}
        for socket, account in list(self.websocket_accounts.items()):
            if (account not in allowed if self.shared is not None
                    else self.config.page_token and account is not None and account != owner):
                self.websockets.discard(socket)
                self.websocket_accounts.pop(socket, None)
                await socket.close(code=WSCloseCode.POLICY_VIOLATION, message=b"no longer shared")

    def _review_line(self, press: int | None = None) -> str:
        # The line counts what a wake-up is for: the open threads read_comments(new=True)
        # gives, with words for the agent it has neither answered nor carried before. A
        # count of open threads sent an agent to read one it had answered.
        from .mcp_server import read_cursor

        counts = {}
        for alias, runtime in self.artifacts.items():
            cursor = read_cursor(self.project_dir, alias)
            edge = datetime.fromisoformat(cursor) if cursor is not None else None
            counts[alias] = sum(bool(waiting(comment.thread, edge)) for comment in runtime.store.list(status="open"))
        listed = ", ".join(f"{count} on '{alias}'" for alias, count in counts.items() if count)
        number = self.review.calls if press is None else press
        return (f"[review] reviewer called (press #{number}): "
                + (f"new comments: {listed}" if listed else "no new comments")
                + " -- read them with read_comments(new=True)"
                + (f" -- pressed by {self.pressers[number]}" if number in self.pressers else ""))

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse(heartbeat=30)
        await socket.prepare(request)
        self.websockets.add(socket)
        self.websocket_accounts[socket] = request.get("account")
        self.websocket_artifacts[socket] = None
        self.websocket_hosts[socket] = request.host
        await socket.send_json({"type": "state", **self.project_state()})
        try:
            async for message in socket:
                if message.type == WSMsgType.ERROR:
                    break
                if message.type == WSMsgType.TEXT:
                    try:
                        event = json.loads(message.data)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get("type") == "native-editor" and isinstance(event.get("artifact"), str):
                        # A page that opened or closed an editor, which an agent batch asks to flush.
                        try:
                            target_alias = find_alias(self.config, event["artifact"])
                        except ValueError:
                            target_alias = event["artifact"]
                        shown = self.native_editor_sockets.setdefault(socket, set())
                        (shown.add if event.get("open") else shown.discard)(target_alias)
                        continue
                    raw_alias = event.get("artifact") if event.get("type") == "active_artifact" else None
                    alias = None
                    if isinstance(raw_alias, str):
                        with contextlib.suppress(ValueError):
                            alias = find_alias(self.config, raw_alias)
                    if alias in self.artifacts:
                        self.websocket_artifacts[socket] = alias
                        asyncio.ensure_future(self._ensure_layout_checked(self.artifacts[alias], request.host))
        finally:
            self.websockets.discard(socket)
            self.websocket_accounts.pop(socket, None)
            self.websocket_artifacts.pop(socket, None)
            self.websocket_hosts.pop(socket, None)
            self.native_editor_sockets.pop(socket, None)
        return socket

    async def start_watcher(self, app: web.Application) -> None:
        self.watcher.start(asyncio.get_running_loop())

    async def start_natives(self, app: web.Application) -> None:
        for coordinator in list(self.natives.values()):
            asyncio.ensure_future(coordinator.start())

    async def renew_editors(self, app: web.Application) -> None:
        """Download the editors this version names, in an install that updates itself and has an
        earlier version's: the update brings the code alone, and every Edit was refused after it.
        A daemon thread does it, so the server's end never waits for a download."""
        from .native import editors

        if not (self.config.update_check and self.update.way() is not None and editors.outdated()):
            return
        loop = asyncio.get_running_loop()
        missing, self._editors_missing = self._editors_missing, (
            "the editors this version needs are being downloaded; try again in a minute")

        def ended(reason: str) -> None:
            self._editors_missing = reason
            asyncio.ensure_future(self.broadcast({"type": "state", **self.project_state()}))

        def work() -> None:
            reason = missing
            try:
                editors.renew()
            except (editors.EditorsError, OSError) as error:
                reason = (f"the editors this version needs could not be downloaded ({error}); "
                          "run html-mcp-web editors fetch")
            with contextlib.suppress(RuntimeError):  # the server ended meanwhile
                loop.call_soon_threadsafe(ended, reason)

        threading.Thread(target=work, name="editors", daemon=True).start()

    async def stop_natives(self, app: web.Application) -> None:
        for coordinator in self.natives.values():
            coordinator.close()

    async def stop_watcher(self, app: web.Application) -> None:
        self.watcher.stop()

    # A check profile older than this belongs to no running check, which takes at most
    # LAYOUT_CHECK_SECONDS.
    STALE_PROFILE_SECONDS = 600.0

    async def sweep_check_profiles(self, app: web.Application) -> None:
        # A server killed mid-check never reaches its cleanup, and its profile stays in the
        # temporary directory, with the folder a browser ended by a signal leaves there: a
        # machine collected 1232 profiles, 12GB, in nine days. Each start removes this user's
        # stale ones. Windows has no user ids, and there the temporary directory is this
        # user's own.
        now = time.time()
        for profile in Path(tempfile.gettempdir()).glob("html_mcp_check_*"):
            try:
                info = profile.stat()
            except FileNotFoundError:
                continue
            if (os.name == "nt" or info.st_uid == os.getuid()) and now - info.st_mtime > self.STALE_PROFILE_SECONDS:
                chrome.remove(str(profile))

    async def stop_checks(self, app: web.Application) -> None:
        # A running check is cancelled and awaited, so its own cleanup ends the browser and
        # removes the profile. Whatever is left after that is ended here. It runs as the
        # server shuts down, before aiohttp waits up to a minute for the requests in flight:
        # among them are a check's own page, on a WebSocket, and a layout request waiting for
        # the check, which end once the check does, and stop() waits less than that minute.
        running = [task for task in self.check_tasks if task is not asyncio.current_task()]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        for process, profile in list(self.check_runs):
            if process.poll() is None or process in self.check_endings:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(self._ending(process, profile)), timeout=10)
            chrome.remove(profile)
        self.check_runs.clear()
        self.check_endings.clear()

    def drop_stale_layout(self) -> None:
        # A stored result holds for the checker code that made it. Once the served page
        # code changes, every result made with the old code is dropped and the next read
        # checks again. So is one made with other lists of banned words.
        tag = self.static_tag()
        for alias, runtime in self.artifacts.items():
            if runtime.layout_static is not None and (
                    runtime.layout_static != tag or runtime.layout_banned != self.banned_words(alias)):
                runtime.reset_layout()

    def create_app(self) -> web.Application:
        # The layout check posts a measurement of every block on every page, which grows
        # with the deck: a 26-page deck measured 1.2MB and aiohttp's default ceiling of 1MB
        # turned the check off with nothing on screen to say why. The body comes from the
        # page this server itself serves, over the loopback, so the ceiling only has to be
        # out of the way.
        app = web.Application(client_max_size=64 * 1024 * 1024, middlewares=[
            only_its_own_pages("html-mcp-web"), accounts.only_shared(accounts.owner(), lambda: self.shared),
            # A shared page knows each account by its connection, and asks for no token.
            page_token.only_with_its_token(lambda: self.config.page_token and self.shared is None),
            self._owners_own, compress])
        app["review_server"] = self
        app.router.add_get("/", self.index)
        app.router.add_get("/static/{name:.*}", self.static)
        app.router.add_get("/project/{path:.*}", self.project_file)
        app.router.add_get("/state", self.get_state)
        base = "/artifacts/{alias}"
        app.router.add_get(f"{base}/alias", self.get_alias)
        app.router.add_get(f"{base}/artifact", self.artifact)
        app.router.add_get(f"{base}/asset/{{name}}", self.shared_asset)
        app.router.add_get(f"{base}/download/pdf", self.download_pdf)
        app.router.add_post(f"{base}/export/pptx", self.export_pptx)
        app.router.add_get(f"{base}/download/pptx", self.download_pptx)
        app.router.add_post(f"{base}/export/docx", self.export_docx)
        app.router.add_get(f"{base}/download/docx", self.download_docx)
        app.router.add_post(f"{base}/export/hwpx", self.export_hwpx)
        app.router.add_get(f"{base}/download/hwpx", self.download_hwpx)
        app.router.add_get(f"{base}/render/page", self.render_page)
        app.router.add_get(f"{base}/render/pages", self.render_pages)
        app.router.add_get(f"{base}/render/figure", self.render_figure)
        app.router.add_post(f"{base}/layout", self.update_layout)
        app.router.add_get(f"{base}/space", self.measure_space)
        app.router.add_get(f"{base}/layout", self.layout_state)
        app.router.add_get(f"{base}/source", self.get_source)
        app.router.add_put(f"{base}/source", self.save_source)
        app.router.add_get(f"{base}/comments", self.list_comments)
        app.router.add_get(f"{base}/comments/{{comment_id}}", self.get_comment)
        app.router.add_post(f"{base}/comments", self.add_comment)
        app.router.add_post(f"{base}/source-place", self.source_place)
        app.router.add_post(f"{base}/source-shown", self.source_shown)
        app.router.add_post(f"{base}/comments/update", self.update_comments)
        app.router.add_post(f"{base}/comments/status", self.set_comment_status)
        app.router.add_post(f"{base}/comments/export", self.export_comments)
        app.router.add_post(f"{base}/comments/{{comment_id}}/reply", self.reply_comment)
        app.router.add_post(f"{base}/comments/{{comment_id}}/suggest", self.suggest_comment)
        app.router.add_post(f"{base}/comments/{{comment_id}}/withdraw", self.withdraw_suggestion)
        app.router.add_post(f"{base}/comments/{{comment_id}}/apply-suggestion", self.apply_suggestion)
        app.router.add_post(f"{base}/comments/{{comment_id}}/reject-suggestion", self.reject_suggestion)
        app.router.add_post(f"{base}/comments/{{comment_id}}/edit", self.edit_comment_entry)
        app.router.add_post(f"{base}/comments/{{comment_id}}/delete-entry", self.delete_comment_entry)
        app.router.add_delete(f"{base}/comments/{{comment_id}}", self.delete_comment)
        self.review.add_routes(app)
        self.update.add_routes(app)
        FilesPanel(self.project_dir, self.broadcast, noun="project", trash=Path(".html-mcp-web") / "trash",
                   listed=self.panel_lists, source=lambda: self.named_files().__contains__,
                   named=self.named_files, rename_off=lambda: None, named_moving=self.named_stay).add_routes(app)
        app.router.add_get("/ws", self.websocket)
        app.router.add_get("/account", self.account)
        app.router.add_get("/share/accounts", self.share_accounts)
        app.router.add_post("/share", self.share)
        app.router.add_post("/import", self.import_received)
        from .native.routes import NativeRoutes

        NativeRoutes(self).add_routes(app)
        app.router.add_get("/_editors/{prefix}/{path:.*}", self.editors_file)
        app.on_startup.append(self.start_watcher)
        app.on_startup.append(self.start_natives)
        app.on_startup.append(self.renew_editors)
        app.on_startup.append(self.sweep_check_profiles)
        app.on_shutdown.append(self.release_waiters)
        app.on_shutdown.append(self.close_pages)
        app.on_shutdown.append(self.stop_checks)
        app.on_shutdown.append(self.stop_natives)
        app.on_shutdown.append(self.stop_received)
        app.on_cleanup.append(self.stop_watcher)
        return app

    def busy(self) -> bool:
        """Whether a layout check is under way, which a restart would cut. Asked on the
        server's loop."""
        return any(not task.done() for task in self.check_tasks)

    async def release_waiters(self, app: web.Application) -> None:
        self.closing = True
        self.review.close()

    async def close_pages(self, app: web.Application) -> None:
        """A page's socket stays open until one side closes it, and the runner's cleanup waits
        for it; the page connects again, to the server that starts next."""
        await asyncio.gather(*(socket.close(code=WSCloseCode.GOING_AWAY) for socket in list(self.websockets)))

