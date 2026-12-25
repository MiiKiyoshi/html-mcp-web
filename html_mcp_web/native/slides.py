"""The operations of a PowerPoint batch that the editors' host does not have: slides written as a kit's
html, pictures, and the place and size of a shape.

The host does its own operations of the batch first. These are then planned on the file it made, every ref
still naming the file as it was read, and written by the worker (received/pptx_compose.py), so the batch
stays one revision and all or nothing.

The html of a slide goes the way the artifact's page went: the content it was made from lends its title,
author, language and references, the kit's build.py makes the pages, and the pptx export makes slides of
them. A page made alone would count itself 2 of 2 and its first reference 1, so before the export it is
given the number and the total it has in the deck, and each reference the number the deck has for it.
"""
from __future__ import annotations

import asyncio
import dataclasses
import html
import json
import math
import re
import uuid
from collections import Counter
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

from html_mcp_web.received.package import PPTX_MAIN, Package, ReceivedFileError

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_KIT_SIZE = ("12192000", "6858000")
_SLIDE = re.compile(r"s([1-9]\d{0,5})")
_SHAPE = re.compile(r"s([1-9]\d{0,5})\.sh(\d{1,6}(?:\.\d{1,6})*)")
#: The most a place or a size may be, in the kit's pixels.
_FAR = 10000
#: The box a drawing's fallback picture is made to fit, in pixels; the export's pixel ratio triples it.
_FALLBACK = (640, 360)


def _text(value: Any) -> bool:
    return isinstance(value, str) and not re.search(r"[\r\n]", value)


def _named(value: Any) -> bool:
    return _text(value) and bool(value.strip())


def _size(value: Any, least: float = 0) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and least < value <= _FAR


def _place(value: Any) -> bool:
    return _size(value, -_FAR)


def _slide(value: Any) -> bool:
    return isinstance(value, str) and _SLIDE.fullmatch(value) is not None


def _shape(value: Any) -> bool:
    return isinstance(value, str) and _SHAPE.fullmatch(value) is not None


def _frame(value: Any) -> bool:
    return isinstance(value, dict) and value.keys() == {"x", "y", "w", "h"} and all(
        test(value[name]) for name, test in (("x", _place), ("y", _place), ("w", _size), ("h", _size)))


_HTML = ("html", lambda value: isinstance(value, str) and bool(value.strip()), True)
_PICTURE = [("path", _named, True), ("source", _named, False), ("alt", _text, False)]
#: Each operation's fields as editors/host/ops.mjs has the host's: the name, the test, whether it must be there.
OPERATIONS: dict[str, list[tuple[str, Callable[[Any], bool], bool]]] = {
    "insert_slides": [("after", lambda value: value == "s0" or _slide(value), True), _HTML],
    "replace_slide": [("slide", _slide, True), _HTML],
    "insert_picture": [("slide", _slide, True), ("frame", _frame, True), *_PICTURE],
    "replace_picture": [("block", _shape, True), *_PICTURE],
    "set_frame": [("block", _shape, True), ("x", _place, False), ("y", _place, False), ("w", _size, False), ("h", _size, False)],
}


def _refused(message: str) -> ReceivedFileError:
    return ReceivedFileError(f"{message}; nothing was written")


def _check(op: dict[str, Any], at: str) -> None:
    fields = OPERATIONS[op["op"]]
    for key in op.keys() - {"op", *(name for name, _, _ in fields)}:
        raise _refused(f"{at}: it takes no '{str(key)[:60]}'")
    for name, test, needed in fields:
        if op.get(name) is None:
            if needed:
                raise _refused(f"{at}: it needs '{name}'")
        elif not test(op[name]):
            raise _refused(f"{at}: '{name}' cannot be {json.dumps(op[name], ensure_ascii=False)[:60]}")
    if op["op"] == "set_frame" and all(op.get(name) is None for name in "xywh"):
        raise _refused(f"{at}: it needs one of x, y, w, h")


async def edited(coordinator: Any, work: Path, then: bytes, ops: list[dict[str, Any]], author: str,
                 number: int) -> tuple[bytes, list[str], list[str]]:
    """Coordinator.edited() for a batch that holds one of OPERATIONS."""
    labels = [f"op {at} ({op['op']} {op.get('block') or op.get('slide') or op.get('after') or ''}".rstrip() + ")"
              for at, op in enumerate(ops, 1)]
    for op, at in zip(ops, labels):
        if op["op"] in OPERATIONS:
            _check(op, at)
    _apart(ops, labels)
    hosts = [at for at, op in enumerate(ops) if op["op"] not in OPERATIONS]
    data, blocks, notes = then, [], []
    if hosts:
        try:
            data, blocks, notes = await coordinator.edited(work, then, [ops[at] for at in hosts], author, number)
        except ReceivedFileError as error:
            # The host counts the operations it was given.
            raise ReceivedFileError(re.sub(r"(^|: )op (\d+)(?= )", lambda found: f"{found[1]}op {hosts[int(found[2]) - 1] + 1}",
                                           str(error))) from None
    loop = asyncio.get_running_loop()
    plan = _Plan(then, data, ops, labels)
    made = None
    if plan.sections:
        made = work / "made.pptx"
        await _exported(coordinator.kit, plan, data, made)
    for step in plan.shapes:
        if "path" in step:
            await _picture(coordinator, step, work)
    (work / "plan.json").write_text(json.dumps(plan.job()), "utf-8")
    (work / "now.pptx").write_bytes(data)
    answer = await coordinator.child({"do": "compose", "file": str(work / "now.pptx"), "plan": str(work / "plan.json"),
                                      "made": None if made is None else str(made), "out": str(work / "composed.pptx")})
    if "refused" in answer:
        raise ReceivedFileError(str(answer["refused"]))
    if "result" not in answer:
        from html_mcp_web.native.session import Failed

        raise Failed(f"the slides could not be written: {answer.get('failed', 'no answer')}")
    out = (work / "composed.pptx").read_bytes()
    final = await loop.run_in_executor(None, lambda: Package.open(out).sections)
    was = Package.open(data).sections
    refs = [(final.index(was[int(found[1]) - 1]) + 1, found[2]) for block in blocks
            if (found := re.fullmatch(r"s(\d+)(.*)", block)) and was[int(found[1]) - 1] in final]
    refs += [(final.index(part) + 1, tail) for part, tail in answer["result"]["refs"]]
    return out, [f"s{slide}{tail}" for slide, tail in sorted(dict.fromkeys(refs), key=lambda ref: ref[0])], [
        *notes, *plan.notes, *answer["result"]["notes"]]


def _names(op: dict[str, Any]) -> str | None:
    """The slide an operation changes something of."""
    found = re.match(r"s\d+(?=\.|$)", str(op.get("block") or op.get("cell") or op.get("table") or op.get("slide") or ""))
    return found[0] if found and op["op"] != "move_slide" else None


def _apart(ops: list[dict[str, Any]], labels: list[str]) -> None:
    """Refuse a batch that changes a slide it also replaces, or one of OPERATIONS on a slide it deletes."""
    replaced, deleted = ({op.get("slide"): at for at, op in enumerate(ops) if op["op"] == name}
                         for name in ("replace_slide", "delete_slide"))
    for at, op in enumerate(ops):
        inserts = op["op"] == "insert_slides"
        slide = op["after"] if inserts else _names(op)
        if not inserts and replaced.get(slide, at) != at:
            raise _refused(f"{labels[at]}: op {replaced[slide] + 1} replaces that slide; change the new one in the next batch")
        if op["op"] in OPERATIONS and slide in deleted:
            raise _refused(f"{labels[at]}: op {deleted[slide] + 1} deletes that slide")


class _Plan:
    """Where the batch's own slides go, their numbers, and what is done to the shapes. The *order* is of the deck's
    slides by their parts, and of the new ones by their page in the exported deck, whose first is its cover."""

    def __init__(self, then: bytes, data: bytes, ops: list[dict[str, Any]], labels: list[str]):
        from html_mcp_web.received.page_total import total

        self.then, deck = Package.open(then).sections, Package.open(data)
        self.size = deck.xml(PPTX_MAIN).find("{*}sldSz")
        self.order: list[str | int] = list(deck.sections)
        self.sections: list[Any] = []
        self.references: list[Any] = []
        self.replaced: dict[str, int] = {}
        self.shapes: list[dict[str, Any]] = []
        self.notes: list[str] = []
        self.inserted: Counter[str] = Counter()
        said = total(deck)
        appendix = deck.sections[said] if said and said < len(deck.sections) else None
        for at, op in enumerate(ops):
            if op["op"] == "insert_slides":
                self.insert(op, labels[at], ops[:at])
            elif op["op"] == "replace_slide":
                self.replaced[self.part(op["slide"], labels[at])] = self.read(op, labels[at], 1)[0]
            elif op["op"] in OPERATIONS:
                self.shapes.append(self.step(op, labels[at]))
        self.number(appendix)
        # Where the export has each page. A closing page is the last a build takes.
        self.built = {page: at for at, page in enumerate(sorted(self.labels, key=lambda page: self.sections[
            page - 1].attributes.get("data-layout") == "closing"), 1)}

    def part(self, ref: str, at: str) -> str:
        number = int(ref[1:])
        if number > len(self.then):
            raise _refused(f"{at}: there is no slide {ref}")
        return self.then[number - 1]

    def step(self, op: dict[str, Any], at: str) -> dict[str, Any]:
        """The operation *op* on a shape, as the worker takes it."""
        step = {**op, "at": at, "ref": op.get("block")}
        if op["op"] == "insert_picture":
            return {**step, "slide": self.part(op["slide"], at), "frame": [op["frame"][name] for name in "xywh"]}
        slide, place = _SHAPE.fullmatch(op["block"]).groups()
        step |= {"slide": self.part(f"s{slide}", at), "place": [int(number) for number in place.split(".")]}
        return step | ({"frame": [op.get(name) for name in "xywh"]} if op["op"] == "set_frame" else {})

    def insert(self, op: dict[str, Any], at: str, before: list[dict[str, Any]]) -> None:
        """The slides of *op* go behind the one it names, and behind those put there *before* it."""
        after = op["after"]
        moved = {one.get("slide"): one.get("after") for one in before if one["op"] == "move_slide"}
        behind = sum(one["op"] == "add_slide" and one.get("after") == after or
                     one["op"] == "duplicate_slide" and one.get("slide") == after for one in before)
        behind += sum(place == after for place in moved.values()) + self.inserted[after]
        place = behind + (0 if after == "s0" else self.order.index(self.part(after, at)) + 1)
        pages = self.read(op, at)
        self.order[place:place] = pages
        self.inserted[after] += len(pages)

    def read(self, op: dict[str, Any], at: str, most: int | None = None) -> list[int]:
        """The pages the sections of *op* will be."""
        from html_mcp_web.template_content import ContentParser, Element

        parser = ContentParser()
        try:
            parser.feed(op["html"])
            parser.close()
        except ValueError as error:
            raise _refused(f"{at}: {error}") from None
        sections = []
        for child in parser.root.children:
            if isinstance(child, Element) and child.tag == "section":
                sections.append(child)
            elif isinstance(child, Element) and child.tag == "ol" and "references" in child.attributes.get("class", "").split():
                self.references += [entry for entry in child.children if isinstance(entry, Element)]
            elif isinstance(child, Element) or child.strip() and not child.startswith("<!--"):
                what = f"<{child.tag}>" if isinstance(child, Element) else f"'{child.strip()[:40]}'"
                raise _refused(f"{at}: {what} stands outside a section; 'html' holds sections and ol.references")
        if not sections or most is not None and len(sections) > most:
            raise _refused(f"{at}: 'html' holds {len(sections)} sections, not {'one' if most else 'one or more'}")
        first = len(self.sections) + 1
        self.sections += sections
        return list(range(first, first + len(sections)))

    def number(self, appendix: str | None) -> None:
        """What the number of each page says. The slides from *appendix* on are outside the total, and so are new
        ones right before it, or at the end, from the first whose section says data-appendix."""
        end = len(self.order) if appendix is None else self.order.index(appendix)
        first = end
        while first and isinstance(self.order[first - 1], int):
            first -= 1
        flags = {page: section.attributes.pop("data-appendix", None) is not None
                 for page, section in enumerate(self.sections, 1)}
        self.total = next((at for at in range(first, end) if flags[self.order[at]]), end)
        pages = {page: at for at, page in enumerate(self.order) if isinstance(page, int)} | {
            page: self.order.index(slide) for slide, page in self.replaced.items()}
        count = len(self.order) - self.total
        self.labels = {page: f"{at + 1} / {self.total}" if at < self.total else f"A{at - self.total + 1} / A{count}"
                       for page, at in pages.items()}
        if appendix is not None and any(isinstance(slide, int) for slide in self.order[self.total:]):
            self.notes.append("the numbers of the appendix's other slides (A1 / A3) are plain text and stay as they were")

    def job(self) -> dict[str, Any]:
        return {"order": self.order, "replaced": self.replaced, "pages": self.built,
                "total": self.total if self.sections else None, "shapes": self.shapes}


# The html of slides

async def _exported(kit: Any, plan: _Plan, data: bytes, out: Path) -> None:
    """The plan's sections made into slides in the deck *out*, its first slide a cover."""
    from html_mcp_web.template_content import ContentParser, _elements

    source = kit.content()
    if source is None:
        raise _refused("this file was not made from a kit's page, so it takes no slides as html; "
                       "add_slide and duplicate_slide make slides of its own layouts")
    if (plan.size.get("cx"), plan.size.get("cy")) != _KIT_SIZE:
        raise _refused("the slides of this file have another size than the kit's pages, so it takes none as html")
    parser = ContentParser()
    parser.feed(source.read_text(encoding="utf-8"))
    parser.close()
    body = _elements(parser.root, "body")[0]
    lists = [child for child in body.children if getattr(child, "tag", None) == "ol"
             and "references" in child.attributes.get("class", "").split()]
    known = {entry.attributes.get("id"): entry.inner_html().strip() for one in lists for entry in _elements(one, "li")}
    references = "".join([*(one.inner_html() for one in lists), *(
        entry.to_html() for entry in plan.references if known.get(entry.attributes.get("id")) != entry.inner_html().strip())])
    attributes = "".join(f' {name}="{html.escape(value or "", quote=True)}"' for name, value in body.attributes.items())
    content = (f'<!doctype html>\n<html><head><meta charset="utf-8">{_elements(parser.root, "title")[0].to_html()}</head>\n'
               f'<body{attributes}>\n' + "\n".join(plan.sections[page - 1].to_html() for page in plan.built)
               + f'\n<ol class="references">{references}</ol>\n</body></html>\n')
    await kit.export(content, lambda made: _in_place(made, [plan.labels[page] for page in plan.built], data), out)


def _in_place(made: str, labels: list[str], data: bytes) -> str:
    """The built page with the numbers its slides and references have in the deck *data*."""
    numbers = iter([None, *labels])
    made = re.sub(r'(<span class="pageno">)([^<]*)', lambda found: found[1] + (next(numbers) or found[2]), made)
    entry = re.compile(r"<span>\[(\d+)\] (.*?)</span>(?=<span>\[\d+\] |$)", re.S)
    lines = re.compile(r'(<p class="refs">)(.*?)(</p>)', re.S)
    own = {int(number): _plain(html.unescape(re.sub(r"<[^>]+>", "", text)))
           for line in lines.finditer(made) for number, text in entry.findall(line[2])}
    if not own:
        return made
    known = _references(data)
    last, given = max(known.values(), default=0), {}
    for number, text in sorted(own.items()):
        if text not in known:
            last += 1
            known[text] = last
        given[number] = known[text]

    def line(found: re.Match) -> str:
        entries = sorted((given[int(number)], text) for number, text in entry.findall(found[2]))
        return found[1] + "".join(f"<span>[{number}] {text}</span>" for number, text in entries) + found[3]

    made = lines.sub(line, made)
    return re.sub(r'(class="cite">\[)([\d, ]+)(?=\])', lambda found: found[1] + ", ".join(
        str(given[int(number)]) for number in found[2].split(",")), made)


def _plain(text: str) -> str:
    return " ".join(text.split())


def _references(data: bytes) -> dict[str, int]:
    """The references the slides list ("[3] A. Author, ..."), each with its number."""
    file, found = Package.open(data), {}
    for slide in file.sections:
        for paragraph in file.xml(slide).iter(f"{_A}p"):
            text = _plain("".join(" " if node.tag == f"{_A}br" else node.text or ""
                                  for node in paragraph.iter(f"{_A}t", f"{_A}br")))
            if re.match(r"\[\d+\] ", text):
                parts = re.split(r"\[(\d+)\] ", text)[1:]
                for number, entry in zip(parts[::2], parts[1::2]):
                    found.setdefault(entry.strip(), int(number))
    return found


# Pictures

async def _picture(coordinator: Any, step: dict[str, Any], work: Path) -> None:
    """Read the picture *step* names, a file inside the project, and leave it in *work* for the worker, a drawing
    with a picture of it for programs that show none."""
    from html_mcp_web.config import resolve_on_disk
    from html_mcp_web.received.registry import MAX_PICTURE_BYTES, sniffed

    at, path = step["at"], step.pop("path")
    try:
        project = coordinator.project_dir.resolve()
        file = resolve_on_disk(project, path).resolve()
        if not file.is_relative_to(project) or not file.is_file():
            raise FileNotFoundError
        data = file.read_bytes()
    except (OSError, ValueError):
        raise _refused(f"{at}: '{path[:200]}' is not a file inside the project") from None
    if len(data) > MAX_PICTURE_BYTES:
        raise _refused(f"{at}: '{path[:200]}' is larger than {MAX_PICTURE_BYTES // 2**20} MB")
    name = work / f"picture-{uuid.uuid4().hex}"
    if sniffed(data) is not None:
        from PIL import Image

        try:
            with Image.open(BytesIO(data)) as picture:
                step["width"], step["height"] = picture.size
        except (OSError, ValueError, Image.DecompressionBombError):
            raise _refused(f"{at}: '{path[:200]}' cannot be read as a picture") from None
    else:
        svg, (width, height) = _drawing(data, coordinator.kit.font(), f"{at}: '{path[:200]}'")
        step["width"], step["height"] = width, height
        step["svg"] = str(name.with_suffix(".svg"))
        Path(step["svg"]).write_bytes(svg)
        data = await coordinator.kit.painted(svg, width, height)
    step["data"] = str(name)
    name.write_bytes(data)


def _drawing(data: bytes, font: str, what: str) -> tuple[bytes, tuple[float, float]]:
    """The svg *data* as the pptx export writes one, and its size in pixels."""
    from lxml import etree

    from html_mcp_web.pptx_export import _normalize_svg
    from html_mcp_web.received.package import parse_xml

    try:
        root = parse_xml(data, "picture.svg")
    except ReceivedFileError:
        root = None
    if root is None or etree.QName(root).localname != "svg":
        raise _refused(f"{what} is not an svg, png, jpg or gif")
    sides = [re.fullmatch(r"\s*(\d*\.?\d+)(?:px)?\s*", root.get(name, "")) for name in ("width", "height")]
    box = re.split(r"[\s,]+", (root.get("viewBox") or "").strip())
    if all(sides):
        width, height = (float(side[1]) for side in sides)
        if len(box) != 4:
            root.set("viewBox", f"0 0 {width:g} {height:g}")
    else:
        try:
            width, height = (float(side) for side in box[2:4])
        except ValueError:
            width = height = 0
    if width <= 0 or height <= 0:
        raise _refused(f"{what} says no size: give its svg a viewBox")
    scale = min(_FALLBACK[0] / width, _FALLBACK[1] / height)
    width, height = width * scale, height * scale
    return _normalize_svg(etree.tostring(root), width, height, font), (width, height)


class Kit:
    """What makes slides and pictures for the coordinator of *alias*: the kit its page was made with, and Chrome."""

    def __init__(self, server: Any, alias: str):
        self.server, self.alias = server, alias

    def _template(self) -> Path | None:
        from html_mcp_web.config import get_template_dir

        artifact = self.server.config.artifacts[self.alias]
        return get_template_dir(self.server.config, self.alias) if artifact.file is not None and artifact.template else None

    def content(self) -> Path | None:
        """The content the file's page was built from, or None for a file no kit made."""
        from html_mcp_web.config import resolve_on_disk

        artifact = self.server.config.artifacts[self.alias]
        if self._template() is None or artifact.content is None or artifact.layout != "slides":
            return None
        return resolve_on_disk(self.server.project_dir, artifact.content)

    def font(self) -> str:
        """The font a drawing's text is set in when it names none."""
        from html_mcp_web.pptx_export import DEFAULT_FONT, load_pptx_config

        config = load_pptx_config(self._template())
        return config["fonts"]["family"] if "fonts" in config else config.get("font", DEFAULT_FONT)

    async def export(self, content: str, finish: Callable[[str], str], out: Path) -> None:
        """Build *content* with the kit, have *finish* write in what only the deck knows, and export it to *out*."""
        from html_mcp_web.pptx_export import export_pptx
        from html_mcp_web.server import artifact_address, artifact_html
    
        server, loop, folder = self.server, asyncio.get_running_loop(), out.parent
        source, page = folder / "slides-content.html", folder / "slides.html"
        source.write_text(content, encoding="utf-8")
        runtime = dataclasses.replace(server.artifacts[self.alias], template_dir=self._template(), content_file=source,
                                      main_file=page)
        await loop.run_in_executor(None, runtime.build)
        if runtime.build_error is not None:
            # The kit says what it refuses as an error of Python's, the last line of its trace.
            why = re.sub(r"\ATraceback .*\n(?:\w+Error: )?", "", runtime.build_error, flags=re.S)
            raise _refused(f"the slides could not be built: {why}")
        page.write_text(finish(page.read_text(encoding="utf-8")), encoding="utf-8")
        name = uuid.uuid4().hex
        server.pieces[name] = artifact_html(page, "slides", server.static_dir)
        try:
            async with server.pdf_lock:
                await loop.run_in_executor(
                    None, export_pptx, f"http://127.0.0.1:{server.config.port}{artifact_address(self.alias)}/artifact?piece={name}",
                    out, server.project_dir, runtime.template_dir)
        except (FileNotFoundError, ValueError) as error:
            raise _refused(f"the slides could not be exported: {error}") from None
        finally:
            del server.pieces[name]

    async def painted(self, svg: bytes, width: float, height: float) -> bytes:
        """The drawing *svg* as a PNG, clear where it is not painted."""
        async with self.server.pdf_lock:
            return await asyncio.get_running_loop().run_in_executor(None, _painted, svg, width, height)


def _painted(svg: bytes, width: float, height: float) -> bytes:
    import base64

    from html_mcp_web.chrome import chrome, wait_loaded
    from html_mcp_web.pptx_export import DPR

    with chrome("--window-size=1400,900", f"--force-device-scale-factor={DPR}") as page:
        page.call("Emulation.setDefaultBackgroundColorOverride", color={"r": 0, "g": 0, "b": 0, "a": 0})
        page.execute_script(
            "document.body.style.margin = 0; const image = new Image(arguments[1], arguments[2]); image.style.display = 'block';"
            "image.src = 'data:image/svg+xml;base64,' + arguments[0]; document.body.append(image);",
            [base64.b64encode(svg).decode("ascii"), width, height])
        wait_loaded(page)
        return page.screenshot([0, 0, width, height])


# What read_document says of a picture

def with_sources(text: str, data: bytes) -> str:
    """The host's lines with the source each picture's shape keeps."""
    from html_mcp_web.received.pptx_compose import pictures

    for ref, source in pictures(data):
        said = "".join(f"\\{one}" if one in "\\*_{}[]¶" else one if one.isprintable() else " " for one in source)
        text = re.sub(rf"^{re.escape(ref)} \{{picture\}}$", lambda found: f"{found[0][:-1]} source: {said}}}", text, flags=re.M)
    return text
