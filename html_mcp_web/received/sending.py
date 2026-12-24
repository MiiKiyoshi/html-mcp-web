"""A copy of a received file for somebody else: without what the file still carries of words and pictures
that are no longer in it.

An edit in place leaves the rest of the package as it was, so the file can hold what its text no longer
says: a picture that was replaced, the preview Hangul drew of the file as it came, a comment whose
words are gone. cleaned() takes these out, each only where nothing in the file names it, and names what
it cannot look into. What stays is as it was, byte for byte. It is for the copy alone: the owner's file
keeps everything.
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from typing import Iterable
from urllib.parse import unquote

from lxml import etree

from html_mcp_web.received.docx_import import W, W14
from html_mcp_web.received.package import CONTENT_TYPES, DOCX_MAIN, HWPX_CONTENT, Package, shown
from html_mcp_web.received.splice import PartEdit

_W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
_PREVIEW, _PICTURE = "Preview/PrvText.txt", "Preview/PrvImage.png"
#: How much of the text Hangul puts into its preview.
_PREVIEWED = 1024
#: The relationships a part has by naming them where it uses them; the others (styles, comments) hold by
#: being there.
_NAMED_KINDS = frozenset(("image", "hyperlink", "oleObject", "package", "chart", "chartEx", "diagramData", "diagramLayout",
                          "diagramQuickStyle", "diagramColors", "diagramDrawing", "header", "footer", "aFChunk", "video", "audio",
                          "media", "control", "subDocument", "slicer", "ink"))


def cleaned(data: bytes) -> tuple[bytes, list[str]]:
    """The received file *data* without what nothing in it names any more, and what stays in it unseen, a
    line each."""
    file = Package.open(data)
    parts, gone, named = (_word if file.format == "docx" else _hangul)(file)
    if parts or gone:
        data = _packaged(data, parts, gone, file.format)
    return data, named


def _packaged(data: bytes, parts: dict[str, bytes], gone: set[str], fmt: str) -> bytes:
    from html_mcp_web.received.export import keep_zip_info
    from html_mcp_web.received.save import check_written

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as archive:
        for info in source.infolist():
            if info.filename not in gone:
                kept = zipfile.ZipInfo(info.filename, info.date_time)
                kept.compress_type = info.compress_type
                archive.writestr(kept, parts.get(info.filename) if info.filename in parts else source.read(info))
    written = keep_zip_info(data, out.getvalue())
    check_written(written, data, fmt)
    return written


def _without(part: PartEdit, elements: Iterable[etree._Element]) -> int:
    count = 0
    for element in list(elements):
        part.remove(element)
        count += 1
    return count


def _values(root: etree._Element) -> set[str]:
    return {value for node in root.iter(etree.Element) for value in node.attrib.values()}


# Word


def _word(file: Package) -> tuple[dict[str, bytes], set[str], list[str]]:
    out: dict[str, bytes] = {}

    def now(name: str) -> etree._Element:
        return PartEdit(out[name], name).root if name in out else file.xml(name)

    main = file.relationships(DOCX_MAIN)
    beside = {kind.rsplit("/", 1)[-1]: target for kind, target, external in main.values() if not external and target in file.names}
    stories = [DOCX_MAIN, *(target for kind, target, external in main.values() if not external and target in file.names
                            and kind.rsplit("/", 1)[-1] in ("header", "footer", "footnotes", "endnotes"))]
    for kind, mark in (("footnotes", "footnoteReference"), ("endnotes", "endnoteReference")):
        if kind in beside:
            used = {node.get(f"{{{W}}}id") for node in file.xml(DOCX_MAIN).iter(f"{{{W}}}{mark}")}
            edit = PartEdit(file.read(beside[kind]), beside[kind])
            if _without(edit, (note for note in edit.root.iterchildren(etree.Element)
                               if note.get(f"{{{W}}}type") in (None, "normal") and note.get(f"{{{W}}}id") not in used)):
                out[beside[kind]] = edit.to_bytes()
    if "comments" in beside:
        _comments(file, beside, {node.get(f"{{{W}}}id") for name in stories for node in now(name).iter(f"{{{W}}}commentReference")}, out)
    if "people" in beside:
        said = {value for name in {*stories, *(beside[kind] for kind in ("comments",) if kind in beside)}
                for node in now(name).iter(etree.Element) if (value := node.get(f"{{{W}}}author")) is not None}
        edit = PartEdit(file.read(beside["people"]), beside["people"])
        if _without(edit, (one for one in edit.root.iterchildren(etree.Element) if one.get(f"{{{_W15}}}author") not in said)):
            out[beside["people"]] = edit.to_bytes()

    # The relationships nothing uses, then the parts no relationship leads to.
    names = {name.lower(): name for name in file.names}
    reached: set[str] = set()
    waiting = [""]
    while waiting:
        part = waiting.pop()
        folder, base = posixpath.split(part)
        rels = names.get(posixpath.join(folder, "_rels", f"{base}.rels").lower())
        if rels is None:
            continue
        reached.add(rels)
        edit = PartEdit(file.read(rels), rels)
        values = _values(now(part)) if part and part.lower().endswith(".xml") else None
        unused = [one for one in edit.root.iterchildren(etree.Element)
                  if (kind := (one.get("Type") or "").rsplit("/", 1)[-1]) == "thumbnail" and not part
                  or values is not None and kind in _NAMED_KINDS and one.get("Id") not in values]
        if _without(edit, unused):
            out[rels] = edit.to_bytes()
        for one in edit.root.iterchildren(etree.Element):
            if one.get("TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/", folder, one.get("Target") or "")).lstrip("/")
                found = names.get(target.lower()) or names.get(unquote(target).lower())
                if found is not None and found not in reached:
                    reached.add(found)
                    waiting.append(found)
    gone = {name for name in file.names if name not in reached and name != CONTENT_TYPES and not name.endswith("/")}
    if gone:
        listed = {f"/{name}".lower() for name in gone}
        edit = PartEdit(file.read(CONTENT_TYPES), CONTENT_TYPES)
        if _without(edit, (one for one in edit.root.iterchildren(etree.Element)
                           if unquote(one.get("PartName") or "").lower() in listed)):
            out[CONTENT_TYPES] = edit.to_bytes()
    return {name: part for name, part in out.items() if name not in gone}, gone, _word_unseen(file, reached)


def _comments(file: Package, beside: dict[str, str], marked: set[str | None], out: dict[str, bytes]) -> None:
    """Writes to *out* the comment parts without the comments no text is marked with; an answer goes with
    the comment it answers."""
    edit = PartEdit(file.read(beside["comments"]), beside["comments"])
    comments = list(edit.root.iterchildren(f"{{{W}}}comment"))
    paragraph = {comment: [p.get(f"{{{W14}}}paraId") for p in comment.iter(f"{{{W}}}p")][-1:] for comment in comments}
    above = {}
    if "commentsExtended" in beside:
        above = {one.get(f"{{{_W15}}}paraId"): one.get(f"{{{_W15}}}paraIdParent")
                 for one in file.xml(beside["commentsExtended"]).iterchildren(etree.Element)}
    kept = {id for comment in comments if comment.get(f"{{{W}}}id") in marked for id in paragraph[comment] if id}
    lost = [comment for comment in comments if comment.get(f"{{{W}}}id") not in marked
            and not any(above.get(id) in kept for id in paragraph[comment] if id and above.get(id))]
    if not lost:
        return
    ids = {id for comment in lost for id in paragraph[comment] if id}
    _without(edit, lost)
    out[beside["comments"]] = edit.to_bytes()
    durable = set()
    for kind, name in (("commentsExtended", "paraId"), ("commentsIds", "paraId"), ("commentsExtensible", "durableId")):
        if kind not in beside:
            continue
        edit, among = PartEdit(file.read(beside[kind]), beside[kind]), ids if name == "paraId" else durable
        entries = [one for one in edit.root.iterchildren(etree.Element) if _named(one, name) in among]
        if kind == "commentsIds":
            durable = {_named(one, "durableId") for one in entries}
        if _without(edit, entries):
            out[beside[kind]] = edit.to_bytes()


def _named(element: etree._Element, name: str) -> str | None:
    """The attribute *name* of *element*, in whatever namespace."""
    return next((value for key, value in element.attrib.items() if etree.QName(key).localname == name), None)


def _word_unseen(file: Package, reached: set[str]) -> list[str]:
    named = []

    def holds(name: str) -> bool:
        root = file.xml(name)
        return bool(len(root) or (root.text or "").strip())

    if any(re.fullmatch(r"customXml/item\d*\.xml", name, re.I) and holds(name) for name in reached):
        named.append("custom XML data, which Word does not show")
    named += [f"the embedded file {shown(posixpath.basename(name), 60)}, with all that is in it"
              for name in sorted(reached) if "/embeddings/" in f"/{name.lower()}"]
    if any(name.lower().startswith("word/glossary/") for name in reached):
        named.append("building blocks, which Word does not show in the text")
    if "word/settings.xml" in reached and next(file.xml("word/settings.xml").iter(f"{{{W}}}docVar"), None) is not None:
        named.append("variables of the document, which Word does not show")
    if any(_drawn(node, "Choice") != _drawn(node, "Fallback")
           for node in file.xml(DOCX_MAIN).iter("{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent")):
        named.append("a text box that says something else to old versions of Word")
    return named


def _drawn(alternate: etree._Element, which: str) -> str | None:
    """The words of the text boxes in one of the two forms a drawing has; None when it is not there."""
    form = alternate.find(f"{{*}}{which}")
    if form is None or alternate.find("{*}Choice") is None or alternate.find("{*}Fallback") is None:
        return None
    return "".join(text.text or "" for box in form.iter(f"{{{W}}}txbxContent") for text in box.iter(f"{{{W}}}t"))


# Hangul


def _hangul(file: Package) -> tuple[dict[str, bytes], set[str], list[str]]:
    out: dict[str, bytes] = {}
    gone = {_PICTURE} & set(file.names)
    values = {value for name in file.names if name.endswith(".xml") and name.startswith(("Contents/", "Chart/"))
              for value in _values(file.xml(name))}

    def used(href: str, id: str | None = None) -> bool:
        return id in values or href in values or posixpath.basename(href) in values

    edit = PartEdit(file.read(HWPX_CONTENT), HWPX_CONTENT)
    items = {one: posixpath.normpath(one.get("href") or "") for one in edit.root.iter("{*}item")}
    lost = [one for one, href in items.items() if href.startswith(("BinData/", "Chart/")) and not used(href, one.get("id"))]
    if _without(edit, lost):
        out[HWPX_CONTENT] = edit.to_bytes()
    kept = {href for one, href in items.items() if one not in lost}
    gone |= {name for name in file.names if name.startswith(("BinData/", "Chart/")) and not name.endswith("/")
             and name not in kept and not used(name)}
    if _PREVIEW in file.names:
        said = _text(file)
        if not _says(said, file.read(_PREVIEW)):
            out[_PREVIEW] = said[:_PREVIEWED].encode("utf-8")
    named = [f"the file's own history ({shown(name, 60)})" for name in file.names if "histor" in name.lower() and not name.endswith("/")]
    return {name: part for name, part in out.items() if name not in gone}, gone, named


def _text(file: Package) -> str:
    """The text of the sections as Hangul previews it: a line for each paragraph, and one for each row
    of a table, its cells in <>; struck-out words are not in it."""
    from html_mcp_web.received.hwpx_import import HP
    from html_mcp_web.received.hwpx_tracking import shown_text

    def line(p: etree._Element, cell: bool = False) -> str:
        said = ""
        for table, text in shown_text(p):
            if table is None:
                said += text
            elif not cell:
                rows = ("".join(f"<{' '.join(filter(None, (line(own, True) for own in one.iter(f'{{{HP}}}p'))))}>"
                                for one in row.iterchildren(f"{{{HP}}}tc")) for row in table.iterchildren(f"{{{HP}}}tr"))
                said += "\r\n".join(rows)
        return said

    lines = [line(p) for name in file.sections for p in file.xml(name).iterchildren(f"{{{HP}}}p")]
    return "\r\n".join(filter(None, lines)) + "\r\n"


def _says(text: str, preview: bytes) -> bool:
    """Whether all that the received *preview* says is still in *text*, in its order."""
    try:
        old = preview.decode("utf-16" if preview[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8")
    except UnicodeDecodeError:
        return False

    def bare(words: str) -> str:
        return re.sub(r"[\s<>\ufeff]+", "", words)

    text, at = bare(text), 0
    for words in filter(None, map(bare, re.split(r"[\r\n<>]+", old))):
        at = text.find(words, at)
        if at < 0:
            return False
        at += len(words)
    return True
