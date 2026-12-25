"""The look of a file made from an artifact's page, for the Read page to keep the look the page had.

A received file is drawn in faces the page has: a deck in the editors' own, a Word or Hangul file in one
family, serif or sans, for the whole of it. A file made here says more of itself. Its deck carries the
template's faces (pptx_export.embed_fonts), and the painter measures and draws with them as the editor
does. Its documents name the family of each run (docx_export.FACES, hwpx_export.FACES), and the page
sets each in its template's face of that family. The page also takes the file's lines, lists, page
breaks and page numbers as the page it was made from had them.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import struct
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from html_mcp_web.docx_export import FACES
from html_mcp_web.received.address import element_at, parse_address
from html_mcp_web.received.importing import family

if TYPE_CHECKING:
    from lxml import etree

    from html_mcp_web.received.importing import Imported
    from html_mcp_web.received.package import Package

_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_KINDS = {latin: kind for kind, (latin, _) in FACES.items()}
_STYLES = {"regular": (False, False), "bold": (True, False), "italic": (False, True), "boldItalic": (True, True)}
_RUN = re.compile(r'data-run="([^"]+)"[^>]*>([^<]*)')
_PARAGRAPH = re.compile(r'<p data-src="([^"]+)"(?: style="([^"]*)")?>(.*?)</p>', re.S)
_SIZE = re.compile(r"font-size: ([\d.]+)pt")
_FIELD = re.compile(r'data-src="([^"]+)" data-locked="field"')
#: How far a document's list stands in from what holds it, in pt (document/skeleton.css, ul and ol).
LIST_STEP = 18.0
#: What the page showed without a frame, and a paragraph that holds a page break alone, which took no room.
_PLAIN = """[data-locked]:is([data-locked="page break"], [data-locked="section settings"], [data-locked="page number"]) { border: 0; color: inherit; }
p:has(> [data-locked="page break"]:only-child, > .ln > [data-locked="page break"]:only-child) { height: 0; margin: 0; padding: 0; overflow: hidden; }"""
#: A label takes no room in its line and ends just before the text, as a list's marker does.
_LABELS = """:is(ITEMS) [data-label] { display: inline-flex; justify-content: flex-end; width: 0; margin: 0; white-space: nowrap; }
:is(ITEMS) [data-label]::after { content: ""; flex: none; width: .35em; }"""


# ----- A deck -----


def embedded(package: Package) -> list[dict]:
    """The faces the deck carries as embed_fonts writes them, whole and not packed: each its family,
    bold, italic and data. One packed as PowerPoint packs its own is left out."""
    faces = []
    parts = {one.get("Id"): one.get("Target") for one in package.xml("ppt/_rels/presentation.xml.rels")}
    for font in package.xml(package.main).iter(f"{_P}embeddedFont"):
        for kind, (bold, italic) in _STYLES.items():
            named = font.find(f"{_P}{kind}")
            part = f"ppt/{parts.get(named.get(f'{_R}id'))}" if named is not None else None
            if part not in package.names:
                continue
            data = package.read(part).ljust(16, b"\0")
            size, flags = struct.unpack_from("<I", data, 4)[0], struct.unpack_from("<I", data, 12)[0]
            face = data[-size:] if 0 < size < len(data) else b""
            if not flags & 0x10000004 and face[:4] in (b"\0\1\0\0", b"true"):
                faces.append({"family": font.find(f"{_P}font").get("typeface"), "bold": bold, "italic": italic, "data": face})
    return faces


def painter_with(faces: list[dict], bundle: Path, out: Path) -> Path:
    """The *bundle*'s painter made to know the deck's own *faces* too, as a program to run. The painter reads
    the faces it has from the list beside it and answers each by its file there, under the folder above: so
    it is copied, with a longer list, into the folder *out* it draws into, and the bundle's own files are
    copied to the names they have in it."""
    host = out / "host"
    host.mkdir(parents=True)
    for name in ("host.mjs", "harfbuzz.wasm"):
        shutil.copyfile(bundle / "host" / name, host / name)
    listed = []
    for face in faces:
        face["file"] = f"face-{hashlib.sha256(face['data']).hexdigest()[:16]}.ttf"
        (out / face["file"]).write_bytes(face["data"])
        listed.append({key: face[key] for key in ("family", "bold", "italic", "file")})
    for face in json.loads((bundle / "host" / "fonts.json").read_text("utf-8")):
        (out / face["file"]).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(bundle / face["file"], out / face["file"])
        listed.append(face)
    (host / "fonts.json").write_text(json.dumps(listed), "utf-8")
    return host / "host.mjs"


def with_notes_face(imported: Imported, faces: list[dict], painted: Path, media_dir: str, kept: Path | None) -> Imported:
    """The deck's page with the notes under its slides as its script was: as high, its words whole, and in
    the deck's own face of *faces*, whose files are in *painted* (painter_with), or without one in a deck's
    plain face (slides/skeleton.css)."""
    from html_mcp_web.received.pptx_import import face_rule

    words = html.unescape(re.sub(r"<svg\b.*?</svg>|<[^>]+>", "", imported.html, flags=re.S))
    face = next((one for one in faces if not one["bold"] and not one["italic"]), None)
    named, media, rules = "Inter", imported.media, [imported.style] if imported.style else []
    if face is not None and words.strip():
        named = "deck-notes"
        name, data, rule = face_rule(named, painted / face["file"], face["file"], words, media_dir, kept)
        media = {**media, name: data}
        rules.append(rule)
    rules.append(f':root {{ --sans-face: "{named}"; }}\n.script-block {{ height: 164px; word-break: keep-all; }}')
    return replace(imported, media=media, style="\n".join(rules))


# ----- A document -----


class _Word:
    """What a Word file says of a run's face, a paragraph's least line in pt and a list item's hang."""

    def __init__(self, package: Package) -> None:
        pass

    def face(self, run: etree._Element) -> str | None:
        fonts = run.find(f"{_W}rPr/{_W}rFonts")
        return None if fonts is None else fonts.get(f"{_W}ascii") or fonts.get(f"{_W}hAnsi")

    def least_line(self, paragraph: etree._Element) -> float | None:
        spacing = paragraph.find(f"{_W}pPr/{_W}spacing")
        if spacing is None or spacing.get(f"{_W}lineRule") != "atLeast":
            return None
        return float(spacing.get(f"{_W}line", 0)) / 20

    def hung(self, paragraph: etree._Element, style: dict[str, str]) -> float | None:
        """How far the text of an item with a label stands from the paragraph's own left: Word's left indent
        is the text's, and its label hangs."""
        return 0.0 if style.get("text-indent", "").startswith("-") else None

    def numbers_page(self, items: list[etree._Element]) -> bool:
        """Whether the field that is *items* is the page's own number."""
        return "".join(code.text or "" for item in items for code in item.iter(f"{_W}instrText")).split()[:1] == ["PAGE"]


class _Hangul:
    """The same of a Hangul file."""

    def __init__(self, package: Package) -> None:
        head = package.xml("Contents/header.xml")
        self.runs = {shape.get("id"): shape for shape in head.iter("{*}charPr")}
        self.paragraphs = {shape.get("id"): shape for shape in head.iter("{*}paraPr")}
        self.fonts = {font.get("id"): font.get("face") for group in head.iter("{*}fontface")
                      if group.get("lang") == "LATIN" for font in group.iter("{*}font")}

    def face(self, run: etree._Element) -> str | None:
        shape = self.runs.get(run.get("charPrIDRef"))
        ref = shape.find("{*}fontRef") if shape is not None else None
        return None if ref is None else self.fonts.get(ref.get("latin"))

    def least_line(self, paragraph: etree._Element) -> float | None:
        shape = self.paragraphs.get(paragraph.get("paraPrIDRef"))
        spacing = next(shape.iter("{*}lineSpacing"), None) if shape is not None else None
        return None if spacing is None or spacing.get("type") != "AT_LEAST" else float(spacing.get("value", 0)) / 100

    def hung(self, paragraph: etree._Element, style: dict[str, str]) -> float | None:
        shape = self.paragraphs.get(paragraph.get("paraPrIDRef"))
        heading = shape.find("{*}heading") if shape is not None else None
        # Hangul stands the text after the label itself: one step of the page's lists.
        return LIST_STEP if heading is not None and heading.get("type") in ("NUMBER", "BULLET") else None

    def numbers_page(self, items: list[etree._Element]) -> bool:
        return any(number.get("numType") == "PAGE" for item in items for number in item.iter("{*}autoNum"))


def _named(addresses: list[str]) -> str:
    return ", ".join(f'[data-src="{address}"]' for address in addresses)


def with_page_look(package: Package, imported: Imported) -> Imported:
    """The document's page set as the page it was made from: each run in the family the file names for it,
    each line as high as the file says for the size of its words (the import counts from the style's), the
    labels of a list hung before its text, and the page's number and breaks as the page showed them."""
    says = (_Word if package.format == "docx" else _Hangul)(package)

    def at(address: str) -> etree._Element:
        place = parse_address(html.unescape(address), package.main)
        return element_at(package.xml(place.part), place.path)

    def field(match: re.Match) -> str:
        place, first = parse_address(html.unescape(match[1]), package.main), at(match[1])
        items = [first, *first.itersiblings("{*}*")][:(place.last or place.path[-1]) - place.path[-1] + 1]
        if not says.numbers_page(items):
            return match[0]
        for run in items:
            count(f'[data-src="{match[1]}"]', run, "")
        return match[0].replace('"field"', '"page number"')

    def count(selector: str, run: etree._Element, words: str) -> None:
        if face := says.face(run):
            kinds[selector] = _KINDS.get(face) or family(face)
            letters[kinds[selector]] += len(words)

    kinds, letters, hung, sized = {}, Counter(), [], {}
    size = float(imported.look.split()[1])
    for run, words in _RUN.findall(imported.html):
        count(f'[data-run="{run}"]', at(run), words)

    def paragraph(match: re.Match) -> str:
        address, style, inner = match[1], dict(re.findall(r"([\w-]+): ([^;]+)", match[2] or "")), match[3]
        element = at(address)
        sizes = [float(own[1]) if (own := _SIZE.search(tag)) else size for tag in re.findall(r"<span data-run=[^>]*>", inner)]
        largest = max(sizes, default=size)
        if largest != size:
            sized.setdefault(largest, []).append(address)
        if least := says.least_line(element):
            style["line-height"] = f"{round(least / largest, 3):g}"
        if "data-label" in inner and (step := says.hung(element, style)) is not None:
            hung.append(address)
            style.pop("text-indent", None)
            style["margin-left"] = f"{float(style.get('margin-left', '0pt')[:-2]) + step:g}pt"
        said = "; ".join(f"{name}: {value}" for name, value in style.items())
        return f'<p data-src="{address}"' + (f' style="{said}"' if said else "") + f">{inner}</p>"

    markup = _FIELD.sub(field, _PARAGRAPH.sub(paragraph, imported.html))
    most = "sans" if letters["sans"] > letters["serif"] or not letters else "serif"
    rules = [_PLAIN]
    for kind in ("serif", "sans", "mono"):
        runs = [selector for selector, own in kinds.items() if own == kind != most]
        if runs:
            rules.append(f":is({', '.join(runs)}) {{ font-family: var(--{kind}); }}")
    # A line is never lower than its paragraph's own size makes it, so the paragraph takes its words'.
    for points, paragraphs in sized.items():
        rules.append(f"p:is({_named(paragraphs)}) {{ font-size: {points:g}pt; }}")
    if hung:
        rules.append(_LABELS.replace("ITEMS", _named(hung)))
    look = re.sub(r"^\w+", most, imported.look) if letters else imported.look
    return replace(imported, html=markup, style="\n".join(rules), look=look)
