"""Import a received .pptx: a page the size of a slide for each, its drawing, and its notes under it.

The drawings are made beforehand, by the deck editor's own painter run in Node (paint_deck in
html_mcp_web/native/projection.py), in a folder with paint.json beside them. That folder comes from
the received file and is read as such: the SVG passes slide_svg.py's allow list, a picture is read
from the received file itself and kept only when its bytes are of a format a browser shows as a
picture (never SVG, which could run as a page of the project's own), and a face only from the
editors bundle. Without a drawing a page holds the slide's title and texts, read from its XML.

The faces are cut to the letters the deck draws with them. A face's file is named by the bundle's
file and those letters, so one that is there already is not cut again.
"""
from __future__ import annotations

import hashlib
import html
import io
import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from . import importing
from .importing import Imported, picture_file
from .package import Package, ReceivedFileError, shown
from .slide_svg import SafeSlide, safe_slide

if TYPE_CHECKING:
    from lxml import etree

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_NOTES = "/notesSlide"
_EMU_PER_MM = 36000
#: The slide sizes PowerPoint allows, 1 to 56 inches, in EMU.
_SMALLEST, _LARGEST = 914400, 51206400
_FONT_FILE = re.compile(r"[0-9a-f]{16}\.woff2")
HOW_TO_DRAW = "The slides are not drawn. Install the editors with html-mcp-web editors fetch to see them as they look."


def import_pptx(package: Package, title: str, painted: Path | None, media_dir: str = "media",
                kept: Path | None = None, why: str = HOW_TO_DRAW) -> Imported:
    """The deck *package* as pages. *painted* is the painter's folder, or None when there is none,
    and each page then says *why*. *media_dir* is the address of the pictures and faces, and *kept*
    the folder that may hold faces cut before."""
    width, height = _size(package)
    drawing = _Drawing(package, painted, media_dir) if painted is not None else None
    report = [_count(len(package.sections), "slide")]
    pages = []
    for number, part in enumerate(package.sections, 1):
        texts = list(_texts(package.xml(part)))
        name = next((text for is_title, text in texts if is_title and text.strip()), "") or f"Slide {number}"
        drawn = drawing.slide(number) if drawing is not None else None
        body = drawn.svg if drawn is not None else _words(texts, name, why)
        hidden = package.xml(part).get("show") in ("0", "false")
        # data-received: the layout check leaves the sender's layout alone.
        pages.append(f'<section class="page" data-received data-slide="{number}" data-title="{html.escape(_line(name))}">'
                     f"{body}</section>"
                     + _under(_notes(package, part), hidden))
    if not pages:
        pages.append('<section class="page"><div class="slide-words"><p>The presentation holds no slide.</p></div></section>')
    media, style = {}, ""
    if drawing is not None:
        media = drawing.media
        faces, style = drawing.faces(kept)
        media.update(faces)
        report += drawing.report()
    else:
        report.append(why)
    markup = '<main class="pages">\n' + "\n".join(pages) + "\n</main>"
    if len(markup.encode("utf-8")) > importing.MAX_HTML_BYTES:
        raise ReceivedFileError(f"the slides make more than {importing.MAX_HTML_BYTES} bytes of drawings, more than a page takes")
    page = f"{_mm(width)} {_mm(height)} 0 0 0 0 0 0"
    return Imported(markup, media, page, report, "sans 18 1.2 0 0 left", style=style)


def stale_faces(media: Path, *pages: str) -> list[Path]:
    """The faces in *media* that none of *pages* names: each letter new to a deck makes a file."""
    return [file for file in media.glob("*.woff2")
            if _FONT_FILE.fullmatch(file.name) and not any(file.name in page for page in pages)]


def _count(number: int, thing: str) -> str:
    return f"{number} {thing}" + ("s" if number != 1 else "")


def _mm(emu: int) -> str:
    return format(round(emu / _EMU_PER_MM, 2), "f").rstrip("0").rstrip(".")


def _size(package: Package) -> tuple[int, int]:
    size = package.xml(package.main).find(f"{_P}sldSz")
    try:
        width, height = (int(size.get(name)) for name in ("cx", "cy")) if size is not None else (9144000, 6858000)
    except (TypeError, ValueError):
        width = height = 0
    if not (_SMALLEST <= width <= _LARGEST and _SMALLEST <= height <= _LARGEST):
        raise ReceivedFileError(f"{package.main} gives the slides no size PowerPoint allows")
    return width, height


class _Drawing:
    """The painter's folder: its slides, the pictures they show and the faces they are set in."""

    def __init__(self, package: Package, folder: Path, media_dir: str) -> None:
        self.package, self.folder, self.media_dir = package, folder, media_dir
        try:
            painted = json.loads((folder / "paint.json").read_text("utf-8"))
            self.painted = {
                "slides": [{"file": str(one["file"]), "charts": [bool(chart["drawn"]) for chart in one["charts"]]}
                           for one in painted["slides"]],
                "fonts": [{"id": str(one["id"]), "file": str(one["file"])} for one in painted["fonts"]],
                "pictures": {str(name): str(part) for name, part in painted["pictures"].items()},
                "undrawn": [str(part) for part in painted["undrawn"]]}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise ReceivedFileError(f"the drawings of the slides cannot be read ({type(error).__name__})") from None
        if len(self.painted["slides"]) != len(package.sections):
            raise ReceivedFileError("the drawings are not of this deck: their number is not its slides'")
        self.media: dict[str, bytes] = {}
        self.undrawn = list(self.painted["undrawn"])
        self.used: dict[str, set[str]] = {}
        self.pictures: dict[str, str] = {}
        for name, part in self.painted["pictures"].items():
            data = package.read(part)
            file, _ = picture_file(data)
            if file is None:
                self.undrawn.append(part)
                continue
            self.media[file] = data
            self.pictures[name] = f"{media_dir}/{file}"

    def slide(self, number: int) -> SafeSlide:
        name = self.painted["slides"][number - 1]["file"]
        if name != f"slide-{number}.svg":
            raise ReceivedFileError(f"the drawing of slide {number} is missing")
        try:
            data = (self.folder / name).read_bytes()
        except OSError:
            raise ReceivedFileError(f"the drawing of slide {number} is missing") from None
        drawn = safe_slide(data, number, self.pictures)
        for face, letters in drawn.faces.items():
            self.used.setdefault(face, set()).update(letters)
        return drawn

    def faces(self, kept: Path | None) -> tuple[dict[str, bytes], str]:
        """The faces the slides use, cut to their letters, by file name, and the rules that name them."""
        from html_mcp_web.native import editors

        bundle = editors.installed()
        files, rules = {}, []
        for font in self.painted["fonts"]:
            letters = self.used.get(font["id"])
            # The bundle's, or one the deck itself carries (native/faces.py), which is beside the drawings.
            source = next((file for root in (bundle, self.folder) if root is not None
                           and root.resolve() in (file := (root / font["file"]).resolve()).parents and file.is_file()), None)
            if not letters or source is None:
                continue
            name, data, rule = face_rule(font["id"], source, font["file"], letters, self.media_dir, kept)
            files[name] = data
            rules.append(rule)
        return files, "\n".join(rules)

    def report(self) -> list[str]:
        lines = []
        if self.pictures:
            lines.append(_count(len(self.pictures), "picture"))
        charts = [drawn for slide in self.painted["slides"] for drawn in slide["charts"]]
        if charts:
            lines.append(_count(len(charts), "chart") + (f", {charts.count(False)} of a kind shown as a grey box"
                                                    if False in charts else ""))
        lines += [f"not drawn: {shown(part)}, a picture no browser shows safely" for part in dict.fromkeys(self.undrawn)]
        return lines


def face_rule(face: str, source: Path, file: str, letters: Iterable[str], media_dir: str,
              kept: Path | None) -> tuple[str, bytes, str]:
    """The face *source*, known as *file*, cut to *letters*: its name in the media folder, its bytes, from
    the folder *kept* when it was cut before, and the rule that names it *face*."""
    text = "".join(sorted(set(letters)))
    name = hashlib.sha256(f"{file}\n{text}".encode("utf-8", "surrogatepass")).hexdigest()[:16] + ".woff2"
    there = kept / name if kept is not None else None
    data = there.read_bytes() if there is not None and there.is_file() else _cut(source, text)
    # The whole address in ASCII, so that no folder's name ends the rule or the style.
    address = quote(media_dir, safe="/%") + "/" + name
    return name, data, f'@font-face {{ font-family: "{face}"; src: url("{address}") format("woff2"); }}'


def _cut(source: Path, text: str) -> bytes:
    """The face *source* with the glyphs of *text* alone, as woff2."""
    from fontTools import subset

    options = subset.Options(flavor="woff2", layout_features=["*"], notdef_outline=True)
    options.drop_tables += ["FFTM"]  # FontForge's own dates, which the cutter would warn of
    font = subset.load_font(str(source), options)
    cutter = subset.Subsetter(options)
    cutter.populate(text=text)
    cutter.subset(font)
    out = io.BytesIO()
    subset.save_font(font, out, options)
    return out.getvalue()


def _shown_nodes(node: etree._Element) -> Iterator[etree._Element]:
    """*node* and what it holds, in order, without the copies kept for older programs."""
    if isinstance(node.tag, str) and node.tag != f"{_MC}Fallback":
        yield node
        for child in node:
            yield from _shown_nodes(child)


def _paragraphs(node: etree._Element) -> Iterator[str]:
    for paragraph in _shown_nodes(node):
        if paragraph.tag == f"{_A}p":
            yield "".join("\n" if one.tag == f"{_A}br" else one.text or ""
                          for one in _shown_nodes(paragraph) if one.tag in (f"{_A}t", f"{_A}br"))


def _place(shape: etree._Element) -> str | None:
    """The type of the placeholder a shape is, "" for one of no type, None for no placeholder."""
    held = shape.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
    return None if held is None else held.get("type", "")


def _texts(slide: etree._Element) -> Iterator[tuple[bool, str]]:
    """The slide's paragraphs in its order, each with whether it is the title's; the title's as one."""
    for node in _shown_nodes(slide):
        if node.tag == f"{_P}sp":
            if _place(node) in ("title", "ctrTitle"):
                yield True, "\n".join(_paragraphs(node))
            else:
                yield from ((False, text) for text in _paragraphs(node))
        elif node.tag == f"{_P}graphicFrame":
            yield from ((False, text) for text in _paragraphs(node))


def _notes(package: Package, part: str) -> list[str]:
    for kind, target, external in package.relationships(part).values():
        if kind.endswith(_NOTES) and not external and target in package.names:
            lines = [text for node in _shown_nodes(package.xml(target)) if node.tag == f"{_P}sp" and _place(node) == "body"
                     for text in _paragraphs(node)]
            return lines if any(line.strip() for line in lines) else []
    return []


def _line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _said(text: str) -> str:
    return html.escape(text, quote=False).replace("\n", "<br>")


def _words(texts: list[tuple[bool, str]], name: str, why: str) -> str:
    """A slide that is not drawn: its title, its texts and why."""
    lines = "".join(f"<p>{_said(text)}</p>" for is_title, text in texts if not is_title and text.strip())
    return (f'<div class="slide-words"><p class="slide-undrawn">{html.escape(why, quote=False)}</p>'
            f"<h2>{_said(name)}</h2>{lines}</div>")


def _under(notes: list[str], hidden: bool) -> str:
    """What stands under a slide, as a deck's speaker script does: its notes, and that it is hidden."""
    lines = ['<p class="slide-hidden">Hidden in the slide show</p>'] if hidden else []
    lines += [f"<p>{_said(line)}</p>" for line in notes]
    return f'\n<div class="script-block"><div class="script-text">{"".join(lines)}</div></div>' if lines else ""
