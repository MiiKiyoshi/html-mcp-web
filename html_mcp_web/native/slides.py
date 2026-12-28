"""The operations of a PowerPoint batch that the editors' host does not have: slides written as a kit's
html, pictures, the place and size of a shape, and the words of an equation box, which the host has no handle for.

own.py says how they join a batch; the worker writes them (received/pptx_compose.py).

The html of a slide goes the way the artifact's page went: the content it was made from lends its title,
author, language and references, the kit's build.py makes the pages, and the pptx export makes slides of
them. A page made alone would count itself 2 of 2 and its first reference 1, so before the export it is
given the number and the total it has in the deck, and each reference the number the deck has for it.
"""
from __future__ import annotations

import asyncio
import dataclasses
import html
import re
import uuid
from collections import Counter
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

from html_mcp_web.native import own
from html_mcp_web.native.own import refused
from html_mcp_web.received.package import PPTX_MAIN, Package, ReceivedFileError

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_KIT_SIZE = ("12192000", "6858000")
_SLIDE = re.compile(r"s([1-9]\d{0,5})")
_SHAPE = re.compile(r"s([1-9]\d{0,5})\.sh(\d{1,6}(?:\.\d{1,6})*)")
_PARAGRAPH = re.compile(_SHAPE.pattern + r"(?:\.p(\d{1,6}))?")
#: The most a place or a size may be, in the kit's pixels.
_FAR = 10000
#: The box a drawing's fallback picture is made to fit, in pixels; the export's pixel ratio triples it.
_FALLBACK = (1280, 720)


def _size(value: Any, least: float = 0) -> bool:
    return own.size(value, least, _FAR)


def _place(value: Any) -> bool:
    return _size(value, -_FAR)


def _slide(value: Any) -> bool:
    return isinstance(value, str) and _SLIDE.fullmatch(value) is not None


def _shape(value: Any) -> bool:
    return isinstance(value, str) and _SHAPE.fullmatch(value) is not None


def _frame(value: Any) -> bool:
    return isinstance(value, dict) and value.keys() == {"x", "y", "w", "h"} and all(
        test(value[name]) for name, test in (("x", _place), ("y", _place), ("w", _size), ("h", _size)))


OPERATIONS: dict[str, own.Fields] = {
    "insert_slides": [("after", lambda value: value == "s0" or _slide(value), True), own.HTML],
    "replace_slide": [("slide", _slide, True), own.HTML],
    "insert_picture": [("slide", _slide, True), ("frame", _frame, True), *own.PICTURE],
    "replace_picture": [("block", _shape, True), *own.PICTURE],
    "set_frame": [("block", _shape, True), ("x", _place, False), ("y", _place, False), ("w", _size, False), ("h", _size, False)],
}

#: The host's operations on a text, done here where the text is in an equation box.
WORDS: dict[str, own.Fields] = {
    "replace_text": [("block", own.named, True), ("find", lambda value: own.text(value) and value != "", True), ("with", own.text, True),
                     ("nth", lambda value: isinstance(value, int) and not isinstance(value, bool) and value >= 1, False)],
    "set_text": [("block", own.named, True), ("text", own.text, True)],
}


def equations(ops: list[dict[str, Any]], then: bytes) -> dict[int, own.Fields]:
    """Which of *ops* change the words of an equation box of the deck *then*, with their fields."""
    from html_mcp_web.received.pptx_compose import Composed
    from html_mcp_web.received.pptx_equations import versions

    found, file, deck = {}, None, None
    for at, op in enumerate(ops):
        if not isinstance(op.get("op"), str) or op["op"] not in WORDS or not isinstance(op.get("block"), str):
            continue
        if (named := _PARAGRAPH.fullmatch(op["block"])) is None:
            continue
        file = file or Package.open(then)
        if int(named[1]) > len(file.sections) or b"oMath" not in file.read(file.sections[int(named[1]) - 1]):
            continue
        deck = deck or Composed(then)
        try:
            shape = deck.shape(deck.slides[int(named[1]) - 1], [int(one) for one in named[2].split(".")], "", "")
        except ReceivedFileError:
            continue  # the host says what is wrong
        if versions(shape):
            found[at] = WORDS[op["op"]]
    return found


def check(ops: list[dict[str, Any]], labels: list[str]) -> None:
    """Refuse a frame set to nothing, a batch that changes a slide it also replaces, or one of OPERATIONS on a slide
    it deletes."""
    for op, at in zip(ops, labels):
        if op["op"] == "set_frame" and all(op.get(name) is None for name in "xywh"):
            raise refused(f"{at}: it needs one of x, y, w, h")
    _apart(ops, labels)


async def composed(coordinator: Any, work: Path, then: bytes, data: bytes, ops: list[dict[str, Any]], labels: list[str],
                   blocks: list[str]) -> tuple[bytes, list[str], list[str]]:
    """The deck *data*, which the host's part of the batch made of *then* and whose *blocks* it changed, with the
    batch's own slides and shapes; the refs of all it changed; notes."""
    plan = _Plan(then, data, ops, labels)
    made = None
    if plan.sections:
        made = work / "made.pptx"
        await _exported(coordinator.kit, plan, data, made)
    for step in plan.shapes:
        if "path" in step:
            await _picture(coordinator, step, work)
    out, result = await own.compose(coordinator, work, data, plan.job(), made)
    final = await asyncio.get_running_loop().run_in_executor(None, lambda: Package.open(out).sections)
    was = Package.open(data).sections
    refs = [(final.index(was[int(found[1]) - 1]) + 1, found[2]) for block in blocks
            if (found := re.fullmatch(r"s(\d+)(.*)", block)) and was[int(found[1]) - 1] in final]
    refs += [(final.index(part) + 1, tail) for part, tail in result["refs"]]
    return out, [f"s{slide}{tail}" for slide, tail in sorted(dict.fromkeys(refs), key=lambda ref: ref[0])], [
        *plan.notes, *result["notes"]]


def _names(op: dict[str, Any]) -> str | None:
    """The slide an operation changes something of."""
    found = re.match(r"s\d+(?=\.|$)", str(op.get("block") or op.get("cell") or op.get("table") or op.get("slide") or ""))
    return found[0] if found and op["op"] != "move_slide" else None


def still_there(ops: list[dict[str, Any]], then: bytes, now: bytes) -> None:
    """Refuse a batch made on the file *then* that replaces a slide the file *now* has no more."""
    was, held = Package.open(then).sections, Package.open(now).sections
    for op in ops:
        if op["op"] == "replace_slide" and was[int(op["slide"][1:]) - 1] not in held:
            raise refused(f"{op['slide']} was deleted meanwhile, so it cannot be replaced; read the file again")


def _apart(ops: list[dict[str, Any]], labels: list[str]) -> None:
    replaced, deleted = ({op.get("slide"): at for at, op in enumerate(ops) if op["op"] == name}
                         for name in ("replace_slide", "delete_slide"))
    for at, op in enumerate(ops):
        inserts = op["op"] == "insert_slides"
        slide = op["after"] if inserts else _names(op)
        if not inserts and replaced.get(slide, at) != at:
            raise refused(f"{labels[at]}: op {replaced[slide] + 1} replaces that slide; change the new one in the next batch")
        if (op["op"] in OPERATIONS or "equation" in op) and slide in deleted:
            raise refused(f"{labels[at]}: op {deleted[slide] + 1} deletes that slide")
        copied = next((later for later, one in enumerate(ops) if later > at and one["op"] == "duplicate_slide" and one.get("slide") == slide), None)
        if "equation" in op and copied is not None:
            raise refused(f"{labels[at]}: op {copied + 1} copies that slide as it was; change the words beside an equation in the batch before")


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
            elif op["op"] in OPERATIONS or "equation" in op:
                self.shapes.append(self.step(op, labels[at]))
        self.number(appendix)
        # Where the export has each page. A closing page is the last a build takes.
        self.built = {page: at for at, page in enumerate(sorted(self.labels, key=lambda page: self.sections[
            page - 1].attributes.get("data-layout") == "closing"), 1)}

    def part(self, ref: str, at: str) -> str:
        number = int(ref[1:])
        if number > len(self.then):
            raise refused(f"{at}: there is no slide {ref}")
        return self.then[number - 1]

    def step(self, op: dict[str, Any], at: str) -> dict[str, Any]:
        """The operation *op* on a shape, as the worker takes it."""
        step = {**op, "at": at, "ref": op.get("block")}
        if op["op"] == "insert_picture":
            return {**step, "slide": self.part(op["slide"], at), "frame": [op["frame"][name] for name in "xywh"]}
        slide, place, para = _PARAGRAPH.fullmatch(op["block"]).groups()
        step |= {"slide": self.part(f"s{slide}", at), "place": [int(number) for number in place.split(".")],
                 "para": None if para is None else int(para)}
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
            raise refused(f"{at}: {error}") from None
        sections = []
        for child in parser.root.children:
            if isinstance(child, Element) and child.tag == "section":
                sections.append(child)
            elif isinstance(child, Element) and child.tag == "ol" and "references" in child.attributes.get("class", "").split():
                self.references += [entry for entry in child.children if isinstance(entry, Element)]
            elif isinstance(child, Element) or child.strip() and not child.startswith("<!--"):
                what = f"<{child.tag}>" if isinstance(child, Element) else f"'{child.strip()[:40]}'"
                raise refused(f"{at}: {what} stands outside a section; 'html' holds sections and ol.references")
        if not sections or most is not None and len(sections) > most:
            raise refused(f"{at}: 'html' holds {len(sections)} sections, not {'one' if most else 'one or more'}")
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
        raise refused("this file was not made from a kit's page, so it takes no slides as html; "
                       "add_slide and duplicate_slide make slides of its own layouts")
    if (plan.size.get("cx"), plan.size.get("cy")) != _KIT_SIZE:
        raise refused("the slides of this file have another size than the kit's pages, so it takes none as html")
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
        raise refused(f"{at}: '{path[:200]}' is not a file inside the project") from None
    if len(data) > MAX_PICTURE_BYTES:
        raise refused(f"{at}: '{path[:200]}' is larger than {MAX_PICTURE_BYTES // 2**20} MB")
    name = work / f"picture-{uuid.uuid4().hex}"
    if sniffed(data) is not None:
        from PIL import Image

        try:
            with Image.open(BytesIO(data)) as picture:
                step["width"], step["height"] = picture.size
        except (OSError, ValueError, Image.DecompressionBombError):
            raise refused(f"{at}: '{path[:200]}' cannot be read as a picture") from None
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
        raise refused(f"{what} is not an svg, png, jpg or gif")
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
        raise refused(f"{what} says no size: give its svg a viewBox")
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

        server, loop, folder = self.server, asyncio.get_running_loop(), out.parent
        source, page = folder / "slides-content.html", folder / "slides.html"
        source.write_text(content, encoding="utf-8")
        runtime = dataclasses.replace(server.artifacts[self.alias], template_dir=self._template(), content_file=source,
                                      main_file=page)
        await loop.run_in_executor(None, runtime.build)
        if runtime.build_error is not None:
            # The kit says what it refuses as an error of Python's, the last line of its trace.
            why = re.sub(r"\ATraceback .*\n(?:\w+Error: )?", "", runtime.build_error, flags=re.S)
            raise refused(f"the slides could not be built: {why}")
        page.write_text(finish(page.read_text(encoding="utf-8")), encoding="utf-8")
        try:
            with own.served(server, self.alias, page, "slides") as (address, folders):
                async with server.pdf_lock:
                    await loop.run_in_executor(None, export_pptx, address, out, server.project_dir, runtime.template_dir, folders)
        except (FileNotFoundError, ValueError) as error:
            raise refused(f"the slides could not be exported: {error}") from None

    def _in_type(self, svg: bytes, template: Path) -> bytes:
        """*svg*, a drawing as the export writes one, set as it stands on the page of its kit."""
        from html_mcp_web.kits import svg_in_type

        source, css = self.content(), (template / "skin.css").read_text(encoding="utf-8")
        said = re.search(r'<body[^>]*\bdata-lang="([\w-]+)"', source.read_text(encoding="utf-8")) if source else None
        named = re.search(r"--font:\s*([^;}]+)", css)
        # What names no font has the name the file knows the page's by, which this computer may lack.
        svg = re.sub(rb'(<svg\b[^>]*?) font-family="%s"' % re.escape(self.font().encode()), rb"\1", svg, count=1)
        return svg_in_type(svg, template, f"{named[1].strip() if named else 'Inter'}, 'Kit Sans CJK', system-ui, sans-serif",
                           said[1] if said else "en")

    async def painted(self, svg: bytes, width: float, height: float) -> bytes:
        """The drawing *svg* as a PNG, clear where it is not painted."""
        if (template := self._template()) is not None:
            svg = await asyncio.get_running_loop().run_in_executor(None, self._in_type, svg, template)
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
