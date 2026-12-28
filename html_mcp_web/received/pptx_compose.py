"""Slides made by the pptx export, pictures and frames written into a working .pptx: what the agent's
insert_slides, replace_slide, insert_picture, replace_picture and set_frame do to the package, and
replace_text and set_text in an equation box.

The editors' host knows none of these, so they are written here, after the host's own operations of the
batch (native/slides.py plans them). Every part they do not name keeps its bytes, and what only a
replaced slide or picture led to is taken out.

- An exported slide (the *made* deck holds them) goes onto the file's layout of the same name, and keeps a
  ground of its own only where it differs from that layout's. A layout the file lacks is added under
  the file's own master.
- A replaced slide gives its place in the deck, the sections and the custom shows to the new one, which
  is a part of its own: a change made since to the one it replaces is a conflict and is not lost.
- What makes a picture is kept in its shape's properties, which editors keep (sources).
- An equation box is one shape kept twice, and both are written (pptx_equations.py).

A splice of one version of the file onto another compares their masters, so same_masters() first gives
each version the layouts and the notes master the others have.
"""
from __future__ import annotations

import copy
import io
import posixpath
import re
from collections.abc import Callable, Container, Iterator
from typing import Any

from lxml import etree

from html_mcp_web.document.model import made_by
from html_mcp_web.received.package import CONTENT_TYPES, PPTX_MAIN, Package, ReceivedFileError, parse_xml, shown
from html_mcp_web.received.page_total import layout_of
from html_mcp_web.received.pptx_equations import BREAK, FIELD, LOOK, RUN, pieces, settle, versions
from html_mcp_web.received.pptx_rules import A, P
from html_mcp_web.received.pptx_save import (_IMAGE, _MEDIA, _OFFICE, _P14, _RELATIONSHIP, _SLIDE, _TYPES, _free, _links,
                                             _part_of, _references, _rels_of, _target, _types, _without,
                                             check_written_pptx, reachable)
from html_mcp_web.received.registry import sniffed
from html_mcp_web.received.save import _appended, _parts
from html_mcp_web.received.splice import PartEdit
from html_mcp_web.received.wording import say

_LAYOUT, _MASTER = f"{_OFFICE}/slideLayout", f"{_OFFICE}/slideMaster"
_NOTES, _NOTES_MASTER = f"{_OFFICE}/notesSlide", f"{_OFFICE}/notesMaster"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_ID = f"{{{_OFFICE}}}id"
_EMBED = f"{{{_OFFICE}}}embed"
#: The width of a slide in the pixels of a kit's page.
PAGE_PX = 1280
# As pptx_export writes a picture that is a drawing.
_SVG_EXT = "{96DAC541-7B7A-43D3-8B79-37D633B846F1}"
_SVG = "http://schemas.microsoft.com/office/drawing/2016/SVG/main"
_SOURCE_EXT = "{6E1B0B52-6C0B-4B53-9B57-3D0D1B7C9E21}"
_SOURCE = "https://github.com/OR0T/html-mcp-web/source"
#: What the host numbers as the shapes of a drawing (editors/host/blocks-pptx.mjs).
_SHAPES = {f"{{{P}}}{name}" for name in ("sp", "grpSp", "pic", "cxnSp", "graphicFrame", "contentPart")} | {
    f"{{{_MC}}}AlternateContent"}


class Composed:
    """A deck with parts changed, added and taken out."""

    def __init__(self, data: bytes, label: str = "the file"):
        self.data, file = data, Package.open(data)
        self.slides, self.parts = file.sections, _parts(file, label, "pptx")
        self.was = dict(self.parts)
        self.edits: dict[str, PartEdit] = {}
        self.kinds: dict[str, str] = {}

    def edit(self, name: str) -> PartEdit:
        if name not in self.edits:
            if name not in self.parts:
                raise ReceivedFileError(say("part not in file", part=shown(name)))
            self.edits[name] = PartEdit(self.parts[name], name)
        return self.edits[name]

    def flush(self) -> None:
        """Write the edits so far into the parts."""
        for name, edit in self.edits.items():
            self.parts[name] = edit.to_bytes()
        self.edits.clear()

    def free(self, name: str) -> str:
        """*name*, or with the next number the first the deck does not use."""
        taken = {part.lower() for part in self.parts}
        stem, number, end = re.fullmatch(r"(.*?)(\d*)(\.\w+)", name).groups()
        at = int(number or 1)
        while name.lower() in taken or _rels_of(name).lower() in taken:
            name, at = f"{stem}{at}{end}", at + 1
        return name

    def add(self, name: str, data: bytes, kind: str) -> str:
        name = self.free(name)
        self.parts[name], self.kinds[name] = data, kind
        return name

    def media(self, name: str, data: bytes) -> str:
        """The part that holds the picture *data*: one that does, else a new one, *name* where it is free."""
        held = next((part for part, there in self.parts.items() if part.startswith(_MEDIA) and there == data), None)
        return held or self.add(name, data, f"image/{sniffed(data) or 'svg+xml'}")

    def relate(self, part: str, kind: str, target: str, rid: str | None = None) -> str:
        """The id by which *part* leads to *target*, *rid* for a new one where that is free."""
        edit = self.edit(_rels_of(part))
        entries = {entry.get("Id"): entry for entry in edit.root if entry.tag == _RELATIONSHIP}
        for known, entry in entries.items():
            if entry.get("Type") == kind and entry.get("TargetMode") != "External" and _target(part, entry) == target:
                return known
        if rid is None or rid in entries:
            rid = _free(entries)
        entry = edit.root.makeelement(_RELATIONSHIP, {
            "Id": rid, "Type": kind, "Target": posixpath.relpath(target, posixpath.dirname(part))})
        edit.root.append(entry)
        edit.added(entry)
        return rid

    def led(self, part: str, kind: str) -> str | None:
        """The part that *part* leads to by a relationship of the type *kind*."""
        self.flush()
        return next((_target(part, entry) for entry in _links(self.parts, part).values() if entry.get("Type") == kind), None)

    def let_go(self) -> None:
        """Take out what the deck led to and does not any more."""
        self.flush()
        for name in reachable(self.was, {""}) - reachable(self.parts, {""}):
            self.parts.pop(name, None)

    def package(self) -> bytes:
        """The deck written and checked, every part that was not changed byte for byte as it was."""
        from hwpx.patch import rewrite_package_parts

        from html_mcp_web.received.export import keep_zip_info

        self.let_go()
        added = {name: data for name, data in self.parts.items() if name not in self.was}
        gone = self.was.keys() - self.parts.keys()
        if added or gone:
            self.content_types(added, gone)
            self.flush()
        written = {name: data for name, data in self.parts.items() if name in self.was and data != self.was[name]}
        if not written and not added and not gone:
            return self.data
        data = rewrite_package_parts(self.data, written)
        data = keep_zip_info(self.data, _without(data, gone) if gone else data)
        if added:
            data = _appended(data, added, self.data)
        file = Package.open(data)
        check_written_pptx(data, len(file.sections))
        if _parts(file, "the written file") != self.parts:
            raise ReceivedFileError(say("untouched changed"))
        return data

    def content_types(self, added: dict[str, bytes], gone: set[str]) -> None:
        edit = self.edit(CONTENT_TYPES)
        for entry in [entry for entry in edit.root if entry.tag == f"{_TYPES}Override"]:
            if entry.get("PartName", "").lstrip("/").lower() in {name.lower() for name in gone}:
                edit.remove(entry)
        known = {entry.get("Extension", "").lower(): entry.get("ContentType") for entry in edit.root
                 if entry.tag == f"{_TYPES}Default"}
        for name in added:
            extension, kind = name.rpartition(".")[2].lower(), self.kinds[name]
            if known.get(extension) == kind:
                continue
            if extension not in known and not extension == "xml":
                entry = edit.root.makeelement(f"{_TYPES}Default", {"Extension": extension, "ContentType": kind})
                known[extension] = kind
                edit.root.insert(0, entry)
            else:
                entry = edit.root.makeelement(f"{_TYPES}Override", {"PartName": f"/{name}", "ContentType": kind})
                edit.root.append(entry)
            edit.added(entry)

    # Layouts

    def layouts(self) -> dict[str, str]:
        """The layouts' parts in the masters' order, each with its name."""
        self.flush()
        found = {}
        for master in self.masters():
            links = _links(self.parts, master)
            for entry in parse_xml(self.parts[master], master).iterfind(f"{{{P}}}sldLayoutIdLst/{{{P}}}sldLayoutId"):
                if (link := links.get(entry.get(_ID))) is not None and (part := _target(master, link)) in self.parts:
                    found[part] = _name(self.parts, part)
        return found

    def masters(self) -> list[str]:
        links = _links(self.parts, PPTX_MAIN)
        entries = parse_xml(self.parts[PPTX_MAIN], PPTX_MAIN).iterfind(f"{{{P}}}sldMasterIdLst/{{{P}}}sldMasterId")
        return [_target(PPTX_MAIN, links[entry.get(_ID)]) for entry in entries if entry.get(_ID) in links]

    def bring_layout(self, other: "Composed", layout: str) -> str:
        """Add the layout part *layout* of the deck *other* under the master of that name, else the first."""
        self.flush()
        theirs = other.led(layout, _MASTER)
        master = theirs if theirs in self.masters() else self.masters()[0]
        kinds = _types(other.parts)
        name = self.add(layout, other.parts[layout], kinds[layout])
        rels = PartEdit(other.parts[_rels_of(layout)], _rels_of(layout))
        for entry in rels.root:
            target = _target(layout, entry)
            if entry.get("Type") == _MASTER:
                target = master
            elif target.startswith(_MEDIA) and target in other.parts:
                target = self.media(target, other.parts[target])
            else:
                raise ReceivedFileError(say("part changed", part=shown(layout)))
            _lead(rels, entry, name, target)
        self.add(_rels_of(name), rels.to_bytes(), kinds[_rels_of(layout)])
        given = next(entry for entry in parse_xml(other.parts[theirs], theirs).iter(f"{{{P}}}sldLayoutId")
                     if (link := _links(other.parts, theirs).get(entry.get(_ID))) is not None
                     and _target(theirs, link) == layout)
        rid = self.relate(master, _LAYOUT, name, given.get(_ID))
        roots = [parse_xml(self.parts[part], part) for part in (PPTX_MAIN, *self.masters())]
        numbers = {int(entry.get("id")) for root in roots for entry in root.iter(f"{{{P}}}sldMasterId", f"{{{P}}}sldLayoutId")
                   if entry.get("id")}
        number = int(given.get("id") or 0)
        edit = self.edit(master)
        listed = edit.root.find(f"{{{P}}}sldLayoutIdLst")
        if listed is None:
            raise ReceivedFileError(say("part changed", part=shown(master)))
        entry = etree.SubElement(listed, f"{{{P}}}sldLayoutId", {
            "id": str(number if number >= 2**31 and number not in numbers else max(numbers) + 1), _ID: rid})
        edit.added(entry)
        return name

    def bring_notes_master(self, other: "Composed") -> str | None:
        """The notes master, *other*'s where this deck has none."""
        own, theirs = (deck.led(PPTX_MAIN, _NOTES_MASTER) for deck in (self, other))
        if own is not None or theirs is None:
            return own
        given = next(rid for rid, entry in _links(other.parts, PPTX_MAIN).items() if entry.get("Type") == _NOTES_MASTER)
        name = self.bring_tree(other, theirs)
        self.relate(PPTX_MAIN, _NOTES_MASTER, name, given)
        return name

    def bring_tree(self, other: "Composed", part: str) -> str:
        """Add *part* of *other* with all it leads to (a notes master and its theme)."""
        kinds = _types(other.parts)
        name = self.media(part, other.parts[part]) if part.startswith(_MEDIA) else self.add(part, other.parts[part], kinds[part])
        if (rels := _rels_of(part)) in other.parts and _rels_of(name) not in self.parts:
            edit = PartEdit(other.parts[rels], rels)
            for entry in edit.root:
                if entry.get("TargetMode") != "External":
                    _lead(edit, entry, name, self.bring_tree(other, _target(part, entry)))
            self.add(_rels_of(name), edit.to_bytes(), kinds[rels])
        return name

    # Slides

    def bring_slide(self, made: "Composed", slide: str, old: str | None = None) -> str:
        """Add the slide *slide* of the exported deck *made*; its notes are those of the slide *old* when it
        has none."""
        theirs = made.led(slide, _LAYOUT)
        layout = next((part for part, name in self.layouts().items() if name == _name(made.parts, theirs)), None)
        if layout is None:
            layout = self.bring_layout(made, theirs)
        kinds = _types(made.parts)
        name = self.free("ppt/slides/slide1.xml")
        page, rels = PartEdit(made.parts[slide], slide), PartEdit(made.parts[_rels_of(slide)], _rels_of(slide))
        self.ground(made, page, rels, slide, theirs, layout)
        self.parts[name], self.kinds[name] = b"", kinds[slide]  # its name, which its notes lead to
        used = {node.get(key) for node, key in _references(page.root)}
        for entry in [entry for entry in rels.root if entry.tag == _RELATIONSHIP]:
            kind, target = entry.get("Type"), _target(slide, entry)
            if entry.get("TargetMode") == "External":
                continue
            if kind == _LAYOUT:
                _lead(rels, entry, name, layout)
            elif kind == _NOTES:
                master = self.bring_notes_master(made)
                _lead(rels, entry, name, self.bring_notes(made, target, name, master))
            elif kind == _IMAGE and entry.get("Id") not in used:
                rels.remove(entry)
            elif kind == _IMAGE:
                _lead(rels, entry, name, self.media(target, made.parts[target]))
            else:
                raise ReceivedFileError(f"the slide leads to {shown(target)}, which cannot be put into the file; nothing was written")
        self.parts[name] = page.to_bytes()
        self.add(_rels_of(name), rels.to_bytes(), kinds[_rels_of(slide)])
        if old is not None and made.led(slide, _NOTES) is None and (notes := self.led(old, _NOTES)) is not None:
            self.relate(name, _NOTES, self.bring_notes(self, notes, name, None))
        return name

    def bring_notes(self, other: "Composed", notes: str, slide: str, master: str | None) -> str:
        """Add the notes page *notes* of *other* as *slide*'s, under the notes master *master*, or its own."""
        kinds = {**_types(other.was), **other.kinds}
        name = self.add(notes, other.parts[notes], kinds[notes])
        rels = PartEdit(other.parts[_rels_of(notes)], _rels_of(notes))
        for entry in rels.root:
            if entry.get("TargetMode") == "External":
                continue
            target = _target(notes, entry)
            if entry.get("Type") == _SLIDE and other.led(target, _NOTES) == notes:
                target = slide
            elif entry.get("Type") == _NOTES_MASTER:
                target = master or target
            elif target.startswith(_MEDIA):
                target = self.media(target, other.parts[target])
            _lead(rels, entry, name, target)
        self.add(_rels_of(name), rels.to_bytes(), kinds[_rels_of(notes)])
        return name

    def ground(self, made: "Composed", page: PartEdit, rels: PartEdit, slide: str, theirs: str, layout: str) -> None:
        """Leave the slide *page* its ground only where the file's *layout* shows another."""
        from html_mcp_web.pptx_export import _same_ground

        held = page.root.find(f"{{{P}}}cSld")
        own = held.find(f"{{{P}}}bg")
        mine, its = _ground(self.parts, layout), _ground(made.parts, slide if own is not None else theirs)
        if mine is not None and its is not None and _same_ground(mine, its):
            if own is not None:
                page.remove(own)
        elif own is None and its is not None:
            own = copy.deepcopy(parse_xml(made.parts[theirs], theirs).find(f"{{{P}}}cSld/{{{P}}}bg"))
            own.tail = None
            blip = next(own.iter(f"{{{A}}}blip"))
            entry = copy.deepcopy(_links(made.parts, theirs)[blip.get(_EMBED)])
            entry.tail = None
            rid = _free(_links(made.parts, slide))
            entry.set("Id", rid)
            blip.set(_EMBED, rid)
            held.insert(0, own)
            page.added(own)
            rels.root.append(entry)
            rels.added(entry)

    def place(self, order: list[str | int], brought: dict[int, str]) -> None:
        """List the brought slides (by their page) where *order* has them among the file's slides."""
        rids = {page: self.relate(PPTX_MAIN, _SLIDE, name) for page, name in brought.items() if page in order}
        links = {rid: _target(PPTX_MAIN, entry) for rid, entry in (
            (entry.get("Id"), entry) for entry in self.edit(_rels_of(PPTX_MAIN)).root if entry.tag == _RELATIONSHIP)}
        deck = self.edit(PPTX_MAIN)
        listed = deck.root.find(f"{{{P}}}sldIdLst")
        entries = {links.get(entry.get(_ID)): entry for entry in listed if isinstance(entry.tag, str)}
        sections = [section.find(f"{{{_P14}}}sldIdLst") for section in deck.root.iter(f"{{{_P14}}}section")]
        previous = None
        for slide in order:
            if isinstance(slide, str):
                previous = entries[slide]
                continue
            number = str(max([255, *(int(one.get("id")) for one in entries.values())]) + 1)
            entry = listed.makeelement(f"{{{P}}}sldId", {"id": number, _ID: rids[slide]})
            _behind(deck, listed, previous, entry)
            entries[brought[slide]] = entry
            if sections and None not in sections:
                places = [one for places in sections for one in places]
                beside = next((one for one in places if previous is not None and one.get("id") == previous.get("id")), None)
                item = listed.makeelement(f"{{{_P14}}}sldId", {"id": number})
                _behind(deck, sections[0] if beside is None else beside.getparent(), beside, item)
            previous = entry

    def replace(self, old: str, new: str) -> None:
        """Give the place of the slide *old* to *new*, for all that leads to it but its own notes."""
        notes = self.led(old, _NOTES)
        for name in [name for name in self.parts if name.endswith(".rels") and _part_of(name) != notes]:
            part = _part_of(name)
            for rid, link in _links(self.parts, part).items():
                if link.get("Type") == _SLIDE and link.get("TargetMode") != "External" and _target(part, link) == old:
                    edit = self.edit(name)
                    _lead(edit, next(entry for entry in edit.root if entry.get("Id") == rid), part, new)

    # Shapes

    def shape(self, slide: str, place: list[int], at: str, ref: str) -> etree._Element:
        """The shape the host calls *ref*, *place* its number and, in groups, those of what holds it."""
        found = self.edit(slide).root.find(f"{{{P}}}cSld/{{{P}}}spTree")
        for number in place:
            if found.tag == f"{{{_MC}}}AlternateContent":
                raise ReceivedFileError(f"{at}: {ref} is a drawing the editor cannot change; nothing was written")
            inside = [kid for kid in found if kid.tag in _SHAPES]
            if number >= len(inside) or found.tag not in (f"{{{P}}}spTree", f"{{{P}}}grpSp"):
                raise ReceivedFileError(f"{at}: there is no shape {ref}; nothing was written")
            found = inside[number]
        return found

    def reword(self, slide: str, box: etree._Element, step: dict[str, Any]) -> None:
        """Do the replace_text or set_text *step* in the equation box *box*, in both its versions."""
        at, ref = step["at"], step["ref"]
        shape = versions(box)[0]
        body, before = shape.find(f"{{{P}}}txBody"), copy.deepcopy(shape)
        paragraphs = [] if body is None else body.findall(f"{{{A}}}p")
        if step["para"] is None or step["para"] >= len(paragraphs):
            why = f"name a paragraph of the shape, as {ref}.p0" if step["para"] is None else f"there is no paragraph {ref}"
            raise ReceivedFileError(f"{at}: {why}; nothing was written")
        _write(paragraphs[step["para"]], step, at, ref)
        edit = self.edit(slide)
        used = {node.get(key) for node, key in _references(box)}
        settle(box, before)
        edit.changed(box)
        used -= {node.get(key) for node, key in _references(edit.root)}
        rels = self.edit(_rels_of(slide))
        for entry in [entry for entry in rels.root if entry.get("Id") in used and entry.get("Type") == _IMAGE]:
            rels.remove(entry)

    def frame(self, slide: str, shape: etree._Element) -> list[int]:
        """The place and size of *shape*, its layout's where it has none itself, in EMU."""
        from pptx import Presentation

        own = _xfrm(shape)
        if own is not None:
            return [int(own[at].get(name)) for at, name in ((0, "x"), (0, "y"), (1, "cx"), (1, "cy"))]
        tree, held = shape.getparent(), shape.find("{*}nvSpPr/{*}nvPr/{*}ph")
        while etree.QName(tree).namespace == _MC:
            tree = tree.getparent()
        deck = Presentation(io.BytesIO(self.data))
        page = next(page for page in deck.slides if str(page.part.partname) == f"/{slide}")
        found = next((one for one in page.shapes if one.shape_id == int(shape[0][0].get("id"))), None)
        if found is None and held is not None:  # an equation box, which python-pptx does not list
            found = next((one for one in page.slide_layout.placeholders if one.placeholder_format.idx == int(held.get("idx", 0))), None)
        if tree.tag != f"{{{P}}}spTree" or found is None or found.width is None:
            raise ReceivedFileError("the shape has no place of its own; nothing was written")
        return [found.left, found.top, found.width, found.height]

    def set_frame(self, slide: str, shape: etree._Element, frame: list[int]) -> None:
        """Put *shape* at *frame* (x, y, width, height in EMU); a table's columns and rows are sized with it."""
        edit, xfrm = self.edit(slide), _xfrm(shape)
        if xfrm is None:
            xfrm = etree.Element(f"{{{A}}}xfrm")
            etree.SubElement(xfrm, f"{{{A}}}off")
            etree.SubElement(xfrm, f"{{{A}}}ext")
            shape.find(f"{{{P}}}spPr").insert(0, xfrm)
        x, y, width, height = (str(value) for value in frame)
        for lines, name, now in (("tblGrid/{*}gridCol", "w", frame[2]), ("tr", "h", frame[3])):
            sizes = shape.findall(f"{{*}}graphic/{{*}}graphicData/{{*}}tbl/{{*}}{lines}")
            was = sum(int(one.get(name)) for one in sizes)
            for one in sizes if was else ():
                one.set(name, str(round(int(one.get(name)) * now / was)))
        for at, given in ((0, {"x": x, "y": y}), (1, {"cx": width, "cy": height})):
            for name, value in given.items():
                xfrm[at].set(name, value)
        edit.changed(shape)

    def insert_picture(self, slide: str, frame: list[int], given: dict[str, Any]) -> int:
        """Put a picture over all the slide holds, and return the number the host will call it by."""
        edit = self.edit(slide)
        tree = edit.root.find(f"{{{P}}}cSld/{{{P}}}spTree")
        number = max((int(one.get("id")) for one in edit.root.iter("{*}cNvPr") if one.get("id", "").isdigit()), default=1) + 1
        x, y, width, height = frame
        picture = etree.fromstring(
            f'<p:pic xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{_OFFICE}"><p:nvPicPr><p:cNvPr id="{number}" name="Picture {number}"/>'
            '<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr><p:blipFill><a:blip/><a:stretch>'
            f'<a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{width}" cy="{height}"/>'
            '</a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>')
        self.fill(slide, picture, given)
        tree.insert(len(tree) - (tree[-1].tag == f"{{{P}}}extLst"), picture)
        edit.added(picture)
        return sum(1 for kid in tree if kid.tag in _SHAPES) - 1

    def replace_picture(self, slide: str, shape: etree._Element, given: dict[str, Any], at: str) -> None:
        """Show another picture in *shape*, whole, at its place and width and in the new one's proportions."""
        if shape.tag != f"{{{P}}}pic" or any(shape.find(f"{{{P}}}nvPicPr/{{{P}}}nvPr/{{{A}}}{name}") is not None
                                              for name in ("videoFile", "audioFile", "quickTimeFile", "wavAudioFile")):
            raise ReceivedFileError(f"{at}: it is not a picture; nothing was written")
        x, y, width, _ = self.frame(slide, shape)
        edit = self.edit(slide)
        if given.get("source") is None:
            given = {**given, "source": given.get("svg") and made_by(given["svg"]) or _made(
                shape, _drawings(self.edit(_rels_of(slide)).root, slide, self.parts), self.parts.__getitem__)}
        used = {node.get(key) for node, key in _references(shape)}
        fill = shape.find(f"{{{P}}}blipFill")
        for part in fill.findall(f"{{{A}}}srcRect"):
            fill.remove(part)
        self.fill(slide, shape, given)
        self.set_frame(slide, shape, [x, y, width, max(1, round(width * given["height"] / given["width"]))])
        used -= {node.get(key) for node, key in _references(edit.root)}
        rels = self.edit(_rels_of(slide))
        for entry in [entry for entry in rels.root if entry.get("Id") in used and entry.get("Type") == _IMAGE]:
            rels.remove(entry)

    def fill(self, slide: str, picture: etree._Element, given: dict[str, Any]) -> None:
        """The picture's data, its drawing beside it, its words for who cannot see it and what makes it; the
        last two stay as they were when not given."""
        blip = etree.Element(f"{{{A}}}blip", {_EMBED: self.relate(slide, _IMAGE, self.media(
            f"{_MEDIA}image1.{'jpg' if sniffed(given['data']) == 'jpeg' else sniffed(given['data'])}", given["data"]))},
            nsmap={"r": _OFFICE})
        if given.get("svg"):
            rid = self.relate(slide, _IMAGE, self.media(f"{_MEDIA}image1.svg", given["svg"]))
            extension = etree.SubElement(etree.SubElement(blip, f"{{{A}}}extLst"), f"{{{A}}}ext", uri=_SVG_EXT)
            etree.SubElement(extension, f"{{{_SVG}}}svgBlip", {_EMBED: rid}, nsmap={"asvg": _SVG})
        fill = picture.find(f"{{{P}}}blipFill")
        old = fill.find(f"{{{A}}}blip")
        if old is not None:
            fill.replace(old, blip)
        else:
            fill.insert(0, blip)
        named = picture.find(f"{{{P}}}nvPicPr/{{{P}}}cNvPr")
        if given.get("alt") is not None:
            named.set("descr", given["alt"])
        if given.get("source") is not None:
            for one in named.findall(f"{{{A}}}extLst/{{{A}}}ext[@uri='{_SOURCE_EXT}']"):
                one.getparent().remove(one)
            extensions = named.find(f"{{{A}}}extLst")
            if extensions is None:
                extensions = etree.SubElement(named, f"{{{A}}}extLst")
            extension = etree.SubElement(extensions, f"{{{A}}}ext", uri=_SOURCE_EXT)
            etree.SubElement(extension, f"{{{_SOURCE}}}source", nsmap={"h": _SOURCE}).text = given["source"]


def _name(parts: dict[str, bytes], layout: str) -> str:
    return parse_xml(parts[layout], layout).find(f"{{{P}}}cSld").get("name", "")


def _ground(parts: dict[str, bytes], page: str) -> bytes | None:
    """The picture a slide or a layout has as its ground."""
    blip = parse_xml(parts[page], page).find(f"{{{P}}}cSld/{{{P}}}bg/{{{P}}}bgPr/{{{A}}}blipFill/{{{A}}}blip")
    link = _links(parts, page).get(blip.get(_EMBED)) if blip is not None else None
    return parts.get(_target(page, link)) if link is not None else None


def _lead(rels: PartEdit, entry: etree._Element, part: str, target: str) -> None:
    """Have the relationship *entry*, one of *part*'s now, lead to *target*."""
    path = posixpath.relpath(target, posixpath.dirname(part))
    if entry.get("Target") != path:
        entry.set("Target", path)
        rels.changed(entry)


def _behind(edit: PartEdit, parent: etree._Element, previous: etree._Element | None, entry: etree._Element) -> None:
    if previous is None:
        parent.insert(0, entry)
    else:
        entry.tail, previous.tail = None, previous.tail
        parent.insert(parent.index(previous) + 1, entry)
    edit.added(entry)


def _typed(text: str, look: etree._Element | None) -> list[etree._Element]:
    """*text* as runs and line breaks, each with the properties *look*."""
    out = []
    for part in re.findall(r"\v|[^\v]+", text):
        run = etree.Element(BREAK if part == "\v" else RUN)
        if look is not None:
            run.append(copy.deepcopy(look))
        if part != "\v":
            etree.SubElement(run, f"{{{A}}}t").text = part
        out.append(run)
    return out


def _write(paragraph: etree._Element, step: dict[str, Any], at: str, ref: str) -> None:
    """The text operation *step* in *paragraph*. The new text looks as the first character it is put over."""
    parts = pieces(paragraph)
    text, new = "".join(said for _, said in parts), step["with"] if step["op"] == "replace_text" else step["text"]
    start, end = 0, len(text)
    if step["op"] == "replace_text":
        start, nth = -1, step.get("nth") or 1
        for _ in range(nth):
            if (start := text.find(step["find"], start + 1)) < 0:
                raise ReceivedFileError(f"{at}: '{step['find'][:60]}' is not in the block{f' {nth} times' if nth > 1 else ''}; "
                                        "nothing was written")
        end = start + len(step["find"])
    place, look, first, gone = 0, None, None, []
    for piece, said in parts:
        begins, place = place, place + len(said)
        if begins >= end or place <= start:
            continue
        if piece.tag not in (RUN, BREAK):
            what = "a field" if piece.tag == FIELD else "an equation"
            raise ReceivedFileError(f"{at}: the text runs through {what} in {ref}; change the words beside it with replace_text; "
                                    "nothing was written")
        if first is None:
            first, look = piece, piece.find(LOOK)
        gone.append((piece, said[:max(0, start - begins)], said[max(0, end - begins):]))
    if first is None:  # an empty paragraph
        last = paragraph.find(f"{{{A}}}endParaRPr")
        if last is not None:
            look = copy.deepcopy(last)
            look.tag = LOOK
        index = len(paragraph) if last is None else paragraph.index(last)
        paragraph[index:index] = _typed(new, look)
        return
    if len(gone) == 1 and "\v" not in new and first.tag == RUN and gone[0][1] + new + gone[0][2]:
        first.find(f"{{{A}}}t").text = gone[0][1] + new + gone[0][2]
        return
    index = paragraph.index(first)
    head, tail = gone[0][1], gone[-1][2]
    last_look = gone[-1][0].find(LOOK)
    for piece, _, _ in gone:
        paragraph.remove(piece)
    paragraph[index:index] = [*_typed(head + new, look), *_typed(tail, last_look)] if "\v" not in new else [
        *_typed(head, look), *_typed(new, look), *_typed(tail, last_look)]


def _xfrm(shape: etree._Element) -> etree._Element | None:
    """The element that places *shape*, when it has one."""
    for path in (f"{{{P}}}spPr/{{{A}}}xfrm", f"{{{P}}}grpSpPr/{{{A}}}xfrm", f"{{{P}}}xfrm"):
        if (found := shape.find(path)) is not None and len(found) >= 2:
            return found
    return None


def compose(data: bytes, plan: dict[str, Any], made: bytes | None) -> tuple[bytes, list[tuple[str, str]], list[str]]:
    """The deck *data* with the *plan* of native/slides.py done: the file, what it wrote (a slide's part and
    the rest of the ref, ".sh2" or nothing), and notes. *made* holds the pages, exported. A
    ReceivedFileError names what cannot be done, and nothing is."""
    from html_mcp_web.received.page_total import with_total

    deck, refs, notes = Composed(data), [], []
    pages = Composed(made, "the slides made") if made is not None else None
    width = int(parse_xml(deck.parts[PPTX_MAIN], PPTX_MAIN).find(f"{{{P}}}sldSz").get("cx"))

    def emu(values: list[float]) -> list[int]:
        return [round(value * width / PAGE_PX) for value in values]

    for step in plan["shapes"]:
        slide, at = step["slide"], step["at"]
        if step["op"] == "insert_picture":
            x, y, w, h = step["frame"]
            scale = min(w / step["width"], h / step["height"])
            wide, high = step["width"] * scale, step["height"] * scale
            frame = emu([x + (w - wide) / 2, y + (h - high) / 2, wide, high])
            refs.append((slide, f".sh{deck.insert_picture(slide, frame, step)}"))
            continue
        shape = deck.shape(slide, step["place"], at, step["ref"])
        if step["op"] == "replace_picture":
            deck.replace_picture(slide, shape, step, at)
        elif step["op"] in ("replace_text", "set_text"):
            deck.reword(slide, shape, step)
            refs.append((slide, f".sh{'.'.join(map(str, step['place']))}.p{step['para']}"))
            continue
        else:
            if len(step["place"]) > 1:
                raise ReceivedFileError(f"{at}: {step['ref']} is in a group; name the group; nothing was written")
            box = (versions(shape) or [shape])[0]
            now, before = deck.frame(slide, box), copy.deepcopy(box)
            deck.set_frame(slide, box, [given if given is not None else had for given, had in zip(
                [None if value is None else emu([value])[0] for value in step["frame"]], now)])
            if box is not shape:
                settle(shape, before)
                deck.edit(slide).changed(shape)
        refs.append((slide, f".sh{'.'.join(map(str, step['place']))}"))
    replaced = {page: old for old, page in plan["replaced"].items()}
    brought = {int(page): deck.bring_slide(pages, pages.slides[at], replaced.get(int(page)))
               for page, at in plan["pages"].items()}
    # By the file's own slides, so before one is replaced.
    if any(isinstance(slide, int) for slide in plan["order"]):
        deck.place(plan["order"], brought)
    for page, old in replaced.items():
        said = {entry.get("Type", "").rpartition("/")[2] for entry in _links(deck.parts, old).values()}
        if said & {"comments", "comment"}:
            number = str(deck.slides.index(old) + 1)
            notes.append(say("deleted with", where=say("slide", number=number), what=say("its comments")))
        deck.replace(old, brought[page])
    out = deck.package()
    if plan["total"] is not None:
        out = with_total(out, plan["total"])
    return out, [*((name, "") for name in brought.values()), *refs], notes


def same_masters(*versions: bytes) -> list[bytes]:
    """The *versions* of one deck, each with the layouts and the notes master any of them has."""
    held = [{name for name in Package.open(data).names if re.fullmatch(r"ppt/(?:slideLayouts|notesMasters)/[^/]+\.xml", name)}
            for data in versions]
    if all(names == held[0] for names in held):
        return list(versions)
    decks = [Composed(data) for data in versions]
    for deck in decks:
        for other in decks:
            for layout in other.layouts():
                if layout not in deck.parts:
                    deck.bring_layout(other, layout)
            deck.bring_notes_master(other)
    return [deck.package() for deck in decks]


def pictures(data: bytes) -> Iterator[tuple[str, list[str | None]]]:
    """The host's ref of each picture whose source the deck keeps, with that source."""
    file = Package.open(data)
    for number, slide in enumerate(file.sections, 1):
        if _SOURCE.encode() not in file.read(slide) and _SVG.encode() not in file.read(slide):
            continue
        drawings = _drawings(file.xml(_rels_of(slide)), slide, file.names) if _rels_of(slide) in file.names else {}
        for shape in file.xml(slide).iter(f"{{{P}}}pic"):
            if (source := _made(shape, drawings, file.read)) is None:
                continue
            place = []
            while shape.tag != f"{{{P}}}spTree":
                parent = shape.getparent()
                if parent.tag in (f"{{{P}}}spTree", f"{{{P}}}grpSp"):
                    place.insert(0, [kid for kid in parent if kid.tag in _SHAPES].index(shape))
                shape = parent
            yield f"s{number}.sh{'.'.join(map(str, place))}", [source]


def _drawings(rels: etree._Element, slide: str, names: Container[str]) -> dict[str, str]:
    """The picture parts *slide* leads to in *rels*, of the file's *names*, by the ids of their relationships."""
    return {entry.get("Id"): _target(slide, entry) for entry in rels
            if entry.get("Type") == _IMAGE and entry.get("TargetMode") != "External" and _target(slide, entry) in names}


def _made(picture: etree._Element, drawings: dict[str, str], read: Callable[[str], bytes]) -> str | None:
    """Where the *picture* is made: what a batch said, else the link its drawing has from its page."""
    for one in picture.iterfind(f"{{{P}}}nvPicPr/{{{P}}}cNvPr/{{{A}}}extLst/{{{A}}}ext/{{{_SOURCE}}}source"):
        return one.text or ""
    for one in picture.iterfind(f"{{{P}}}blipFill/{{{A}}}blip/{{{A}}}extLst/{{{A}}}ext/{{{_SVG}}}svgBlip"):
        if one.get(_EMBED) in drawings:
            return made_by(read(drawings[one.get(_EMBED)]))
    return None
