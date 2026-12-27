"""A Word file written as ONLYOFFICE writes it, for the tests that need no editor.

Every style has another id, each paragraph an id of its own and a property list with nothing in it, a picture
two versions; ids are counted anew, and the parts the editor does not know are gone."""
from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Callable

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
W15 = "http://schemas.microsoft.com/office/word/2012/wordml"


def _w(name: str) -> str:
    return f"{{{W}}}{name}"


def as_office(data: bytes, edit: Callable[[dict[str, etree._Element]], None] = lambda parts: None) -> bytes:
    """What the editor saves of the Word file *data* after *edit*, which is given its parts' roots by name."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    roots = {name: etree.fromstring(part) for name, part in parts.items()
             if name.startswith("word/") and name.endswith(".xml")}
    number = 0x20000000
    for name in ("word/document.xml", *sorted(roots)):
        for paragraph in roots[name].iter(_w("p")):
            if not paragraph.get(f"{{{W14}}}paraId", "").startswith("2000"):
                paragraph.set(f"{{{W14}}}paraId", f"{number:08X}")
                number += 1
    edit(roots)
    styles = {style.get(_w("styleId")): str(600 + index) for index, style in enumerate(
        roots["word/styles.xml"].iter(_w("style")) if "word/styles.xml" in roots else ())}
    for name, root in roots.items():
        if "commentsExtended" not in name:
            _written(root, styles)
    _counted(roots)
    kept = {name: etree.tostring(roots[name]) if name in roots else part for name, part in {**parts, **roots}.items()
            if not name.startswith("customXml/")}
    kept["docProps/core.xml"] = f"<core at='{number}'/>".encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, part in kept.items():
            archive.writestr(name, part)
    return out.getvalue()


def _written(root: etree._Element, styles: dict[str, str]) -> None:
    for paragraph in root.iter(_w("p")):
        settings = paragraph.find(_w("pPr"))
        if settings is None:
            settings = etree.Element(_w("pPr"))
            paragraph.insert(0, settings)
        for name in ("pBdr", "spacing", "ind", "rPr"):
            if settings.find(_w(name)) is None:
                etree.SubElement(settings, _w(name))
        etree.SubElement(paragraph, _w("r"))
        for run in paragraph.iter(_w("r")):
            for name in [name for name in run.attrib if name.startswith(_w("rsid"))]:
                del run.attrib[name]
    for name in ("pStyle", "rStyle", "tblStyle", "basedOn", "next", "link"):
        for one in root.iter(_w(name)):
            one.set(_w("val"), styles.get(one.get(_w("val")), one.get(_w("val"))))
    for style in root.iter(_w("style")):
        style.set(_w("styleId"), styles[style.get(_w("styleId"))])


def _counted(roots: dict[str, etree._Element]) -> None:
    comments = roots.get("word/comments.xml")
    if comments is None:
        return
    ids, paragraphs = {}, {}
    for index, one in enumerate(comments):
        ids[one.get(_w("id"))] = str(index)
        one.set(_w("id"), str(index))
        for paragraph in one.iter(_w("p")):
            paragraphs[paragraph.get(f"{{{W14}}}paraId")] = f"{index + 1:08X}"
            paragraph.set(f"{{{W14}}}paraId", f"{index + 1:08X}")
    for one in roots["word/document.xml"].iter(*(_w(f"comment{name}") for name in ("RangeStart", "RangeEnd", "Reference"))):
        one.set(_w("id"), ids[one.get(_w("id"))])


def paragraph(parts: dict[str, etree._Element], words: str) -> etree._Element:
    """The paragraph of the body whose text begins with *words*."""
    return next(one for one in parts["word/document.xml"].iter(_w("p"))
                if "".join(text.text or "" for text in one.iter(_w("t"))).startswith(words))


def text(data: bytes, part: str = "word/document.xml") -> list[str]:
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read(part))
    return ["".join(one.text or "" for one in block.iter(_w("t"))) for block in root.iter(_w("p"))]


def source(data: bytes, part: str = "word/document.xml") -> str:
    return re.sub(r' xmlns:\w+="[^"]*"', "", zipfile.ZipFile(io.BytesIO(data)).read(part).decode())


A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"


def as_office_deck(parts: dict[str, bytes], edit: Callable[[dict[str, etree._Element]], None] = lambda pages: None) -> bytes:
    """What the editor saves of a deck of *parts* after *edit*, which is given its slides' roots by name: the
    shapes on a slide under other numbers, settings that say nothing, and no a:rPr attribute it does not know."""
    pages = {name: etree.fromstring(part) for name, part in parts.items()
             if re.fullmatch(r"ppt/(slides|notesSlides)/[^/]+\.xml", name)}
    for page, root in pages.items():
        numbers, place = {}, sum(map(ord, page))
        for index, shape in enumerate(root.find(f"{{{P}}}cSld/{{{P}}}spTree")):
            for name in list(shape.iter(f"{{{P}}}cNvPr"))[:1]:
                if index > 1:
                    numbers[name.get("id")] = str(1_000_000 + place * 100 + int(name.get("id")))
                    name.set("id", numbers[name.get("id")])
        for one in root.iter():
            for key in ("spid", "id") if one.tag in (f"{{{P}}}spTgt", f"{{{P}}}bldP", f"{{{A}}}stCxn", f"{{{A}}}endCxn") else ():
                if one.get(key) in numbers:
                    one.set(key, numbers[one.get(key)])
    edit(pages)
    for root in pages.values():
        for paragraph in root.iter(f"{{{A}}}p"):
            if paragraph.find(f"{{{A}}}pPr") is None:
                paragraph.insert(0, etree.fromstring(f'<a:pPr xmlns:a="{A}"><a:defRPr/></a:pPr>'))
            for look in paragraph.iter(f"{{{A}}}rPr", f"{{{A}}}endParaRPr"):
                look.attrib.pop("dirty", None)
                look.attrib.pop("altLang", None)
        for settings in root.iter(f"{{{P}}}spPr"):
            settings.set("bwMode", "auto")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, part in parts.items():
            archive.writestr(name, etree.tostring(pages[name]) if name in pages else part)
    return out.getvalue()
