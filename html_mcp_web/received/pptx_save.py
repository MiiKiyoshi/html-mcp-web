"""Write an editor's save, or an agent's batch, into a received .pptx: save.splice_package's
contract for a PowerPoint file.

Each part of the file o is one of these, by how the editor's outputs before the edit (n0) and
after it (n1) differ:

- A slide or its notes is grafted as plain canonical XML, judged and checked by PptxRules.
- A slide's relationships and [Content_Types].xml take what a new picture or link needs. The
  editor numbers relationships and names pictures from its own package, from which a deleted
  picture is gone; the file keeps the picture and its relationship, so the same rId or
  ppt/media/image1.png may mean another picture there. So each id a slide uses is looked up by
  what it names (the type, and the address, part or picture bytes) and given the file's id for
  that, or a new one. Nothing has to be remembered between saves.
- A picture the editor dropped is kept as received, with its relationship.
- Slides added, copied, moved and deleted: the slide list, the sections and the custom shows of
  ppt/presentation.xml are merged by the slides' part names, never by p:sldId ids or rIds, which
  the editor gives again. A new slide brings the parts only it reaches (its notes, a copied chart
  or SmartArt). A deleted one takes the parts nothing else in the file reaches, which reachable
  decides on the file, whatever the editor took.
- PowerPoint's comments take one change, the mark of a comment on words, which the editor moves
  with the words. A copied slide's name the number the copy gets.
- Any other part the editor changed, took away or added refuses the save, by its name: a master,
  a layout, the theme, the presentation's settings (slide size), a chart, what a comment says.

In file mode the version n0 is mostly the file itself (the last save undone): then the result is
n1 as it is. Spliced.notes says what a save left out or took along.

The written file must reopen in python-pptx with its slides in order, hold exactly the parts meant,
and every relationship id of a written part must name what the editor meant by it.
"""
from __future__ import annotations

import copy
import hashlib
import io
import posixpath
import re
import zipfile
from bisect import bisect_left
from typing import TYPE_CHECKING, Literal
from urllib.parse import unquote

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.graft import SpliceConflict, graft, too_large
from html_mcp_web.received.package import CONTENT_TYPES, PPTX_MAIN, Package, ReceivedFileError, parse_xml, shown
from html_mcp_web.received.pptx_equations import versions
from html_mcp_web.received.pptx_history import Before, Since
from html_mcp_web.received.pptx_rules import (A, P, Earlier, PptxRules, _shapes, _timings, copy_loses, held_by,
                                              lacks, listed, reordered, touched, unseen)
from html_mcp_web.received.registry import _PICTURE_EXTENSIONS, _check_relationship, new_parts, sniffed
from html_mcp_web.received.save import _NOTHING, Spliced, _appended, _editor_output, _listed, _parts
from html_mcp_web.received.splice import PartEdit
from html_mcp_web.received.wording import say

if TYPE_CHECKING:
    from collections.abc import Mapping

    from html_mcp_web.received.pptx_history import Source
    from html_mcp_web.received.registry import Maps

_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_IMAGE, _HYPERLINK = f"{_OFFICE}/image", f"{_OFFICE}/hyperlink"
_RELATIONSHIP = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_CONTENT = "application/vnd.openxmlformats-officedocument.presentationml."
_MEDIA = "ppt/media/"
_XML = (".xml", ".rels")
_SLIDE = f"{_OFFICE}/slide"
_AUTHORS = "ppt/commentAuthors.xml"
# PowerPoint's comments of today: a comment, the words it is on, and the slide.
_MODERN = "http://schemas.microsoft.com/office/2018/10/relationships/comments"
_COMMENT = "{http://schemas.microsoft.com/office/powerpoint/2018/8/main}cm"
_MARK = "{http://schemas.microsoft.com/office/drawing/2013/main/command}txMk"
_COMMAND = "http://schemas.microsoft.com/office/powerpoint/2013/main/command"
_P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
#: A part a new slide may bring: under ppt/, in a folder, with a plain name.
_PLAIN_PART = re.compile(r"ppt/(?:[\w-]+/)+[\w-][\w .-]*", re.ASCII)
#: What a relationship of a slide leads to, as a note names it.
_NAMED = {"image": "a picture", "chart": "a chart", "diagramData": "a SmartArt drawing",
          "oleObject": "an embedded object", "package": "an embedded object"}

#: What a relationship names: its type, whether that is outside the package, and the address, the
#: part, or for a picture of the package its bytes.
Meaning = tuple[str, bool, "str | bytes"]


def splice_pptx(o: bytes, n0: bytes, n1: bytes, *, mode: Literal["editor", "file"],
                pristine: bytes | None = None, known: Maps | None = None,
                since: list[tuple[str, Source]] | None = None, earlier: list[Source] | None = None) -> Spliced:
    """*o* with the change from *n0* to *n1* written in, as save.splice_package does for the other
    formats. A ReceivedFileError (a graft.SpliceConflict in file mode) names what could not be
    written, and nothing is. The maps returned are *known*: relationships are matched by what
    they name, so there is nothing to add to them. *since*, in file mode, is who made each revision
    after n0 and what it is, *o* the last (pptx_history.Since); *earlier*, in editor mode, are the
    revisions before *o*, newest first, whose contents may come back (pptx_history.Before)."""
    if mode not in ("editor", "file"):
        raise ValueError(f"no splice mode {mode!r}")
    maps: Maps = {kind: dict(ids) for kind, ids in (known or {}).items() if ids}
    if n0 == n1:
        return Spliced(o, [], [], {}, [_NOTHING], maps)
    if mode == "file" and o == n0 and not since:  # the last save taken back: n1 is the file it was written into
        before, after = (_parts(Package.open(data), "the file", "pptx") for data in (o, n1))
        return Spliced(n1, sorted(name for name in after if before.get(name, after[name]) != after[name]),
                       [name for name in after if name not in before], {}, ["the last save is taken back whole"], maps)
    return _PptxSave(o, n0, n1, mode, pristine, since, earlier).run(maps)


def reachable(parts: dict[str, bytes], start: set[str]) -> set[str]:
    """The parts *start* leads to by relationships, itself and their relationship parts included. ""
    stands for the package, whose relationships are _rels/.rels."""
    found, pending = set(), sorted(start)
    while pending:
        name = pending.pop()
        if name in found or name and name not in parts:
            continue
        found.add(name)
        if (rels := _rels_of(name)) in parts:
            found.add(rels)
            pending += [_target(name, entry) for entry in _links(parts, name).values()
                        if entry.get("TargetMode") != "External"]
    return found - {""}


def _rels_of(part: str) -> str:
    folder, base = posixpath.split(part)
    return posixpath.join(folder, "_rels", f"{base}.rels")


def _part_of(rels: str) -> str:
    """The part whose relationships the part *rels* holds."""
    folder, base = posixpath.split(rels)
    return posixpath.join(posixpath.dirname(folder), base.removesuffix(".rels"))


def _links(parts: Mapping[str, bytes], part: str) -> dict[str, etree._Element]:
    """The relationships of *part* by id."""
    rels = _rels_of(part)
    if rels not in parts:
        return {}
    return {entry.get("Id", ""): entry for entry in parse_xml(parts[rels], rels) if entry.tag == _RELATIONSHIP}


def _target(part: str, entry: etree._Element) -> str:
    path = unquote(entry.get("Target", ""))
    return posixpath.normpath(path[1:] if path.startswith("/") else posixpath.join(posixpath.dirname(part), path))


def _meaning(parts: dict[str, bytes], part: str, entry: etree._Element) -> Meaning:
    kind = entry.get("Type", "")
    if entry.get("TargetMode") == "External":
        return kind, True, entry.get("Target", "")
    target = _target(part, entry)
    return kind, False, parts[target] if target.startswith(_MEDIA) and target in parts else target.lower()


def _told(parts: Mapping[str, bytes], name: str, held: Mapping[str, bytes] | None = None) -> etree._Element:
    """The part *name* with each relationship id given as what it names, which two versions of a
    file may number differently; a part, by its name, or by what it holds in *held*."""
    root, links = parse_xml(parts[name], name), _links(parts, name)
    for node, key in _references(root):
        if node.get(key) in links:
            kind, external, what = _meaning(parts, name, links[node.get(key)])
            if held and not external and (target := _target(name, links[node.get(key)])) in held:
                what = held[target]
                if target.lower().endswith(_XML):
                    what = etree.tostring(parse_xml(what, target), method="c14n")
            what = hashlib.sha256(what).hexdigest()[:16] if isinstance(what, bytes) else what
            node.set(key, f"{kind.rpartition('/')[2]} {what}")
    return root


def _references(root: etree._Element) -> list[tuple[etree._Element, str]]:
    """Each relationship id an element of *root* names, as (element, attribute); an empty one (a
    link that is an action) names none."""
    return [(node, name) for node in root.iter(etree.Element) for name, value in node.attrib.items()
            if value and name.startswith(f"{{{_OFFICE}}}")]


def _silent(parts: Mapping[str, bytes], name: str, root: etree._Element | None = None) -> set[Meaning]:
    """What the relationships of the part *name* (its content *root*) mean that no element of it names: a
    slide's layout, its notes and comments, a notes page's slide. A picture or a link nothing shows
    any more is none of them."""
    root = parse_xml(parts[name], name) if root is None else root
    used = {node.get(key) for node, key in _references(root)}
    return {meaning for rid, entry in _links(parts, name).items()
            if (meaning := _meaning(parts, name, entry))[0] not in (_IMAGE, _HYPERLINK) and rid not in used}


def _marks(root: etree._Element) -> dict[str | None, etree._Element]:
    """The mark of each of PowerPoint's comments that is on words, by the comment's id."""
    return {comment.get("id"): mark for comment in root.iter(_COMMENT) for mark in comment.iter(_MARK)}


def _names(sections) -> list[tuple[str, str]] | None:
    return None if sections is None else [(number, name) for number, name, _ in sections]


def _homes(sections) -> dict[str, str]:
    return {slide: number for number, _, slides in sections or () for slide in slides}


def _flat(sections) -> list[str]:
    return [slide for _, _, slides in sections for slide in slides]


class _Deck:
    """The slide list of one version: its slides, sections and custom shows, by the slides' parts."""

    def __init__(self, parts: dict[str, bytes], slides: list[str]):
        self.slides = slides
        self.root = parse_xml(parts[PPTX_MAIN], PPTX_MAIN)
        self.links = _links(parts, PPTX_MAIN)
        self.list = self.root.find(f"{{{P}}}sldIdLst")
        entries = [] if self.list is None else [kid for kid in self.list if isinstance(kid.tag, str)]
        self.entries = dict(zip(slides, entries))
        if len(self.entries) != len(entries):
            raise ReceivedFileError(say("part changed", part=PPTX_MAIN))  # a slide listed twice
        self.section_list = next(self.root.iter(f"{{{_P14}}}sectionLst"), None)

    def sections(self) -> list[tuple[str, str, list[str]]] | None:
        """Each section's id and name with its slides."""
        if self.section_list is None:
            return None
        numbers = {entry.get("id"): slide for slide, entry in self.entries.items()}
        return [(section.get("id", ""), section.get("name", ""),
                 [numbers[item.get("id")] for item in section.iter(f"{{{_P14}}}sldId") if item.get("id") in numbers])
                for section in self.section_list.iterfind(f"{{{_P14}}}section")]

    def homes(self) -> dict[str, str]:
        """The id of the section each slide is in."""
        return _homes(self.sections())

    def shown(self) -> list[tuple[etree._Element, str]]:
        """Each place of a custom show, with the slide it names."""
        places = self.root.iterfind(f"{{{P}}}custShowLst/{{{P}}}custShow/{{{P}}}sldLst/{{{P}}}sld")
        return [(item, _target(PPTX_MAIN, self.links[rid]) if (rid := item.get(f"{{{_OFFICE}}}id", "")) in self.links
                 else "") for item in places]

    def rest(self, but: set[str]) -> tuple:
        """The presentation without its slides, its sections and what custom shows say of the slides
        *but*, and its relationships to other parts than slides."""
        root = copy.deepcopy(self.root)
        for entry in list(root.iterfind(f"{{{P}}}sldIdLst/*")):
            entry.getparent().remove(entry)
        places = root.iterfind(f"{{{P}}}custShowLst/{{{P}}}custShow/{{{P}}}sldLst/{{{P}}}sld")
        for place, (_, slide) in zip(list(places), self.shown()):
            place.attrib.clear()
            if slide in but:
                place.getparent().remove(place)
            else:
                place.set("slide", slide)
        for sections in list(root.iter(f"{{{_P14}}}sectionLst")):
            extension = sections.getparent()
            extensions = extension.getparent()
            extensions.remove(extension)
            if not len(extensions):
                extensions.getparent().remove(extensions)
        others = {(rid, entry.get("Type"), entry.get("Target"), entry.get("TargetMode"))
                  for rid, entry in self.links.items() if entry.get("Type") != _SLIDE}
        return canonical(root, "opc"), others


class _PptxSave:
    def __init__(self, o: bytes, n0: bytes, n1: bytes, mode: str, pristine: bytes | None,
                 since: list[tuple[str, Source]] | None = None, earlier: list[Source] | None = None):
        self.o, self.mode, self.pristine = o, mode, pristine
        file = Package.open(o)
        if file.format != "pptx":
            raise ReceivedFileError(say("other format", version="the file", fmt="pptx"))
        self.slides = file.sections
        self.o_parts = _parts(file, "the file")
        before, after = _editor_output(n0, "before"), _editor_output(n1, "after")
        self.n0_parts, self.n1_parts = (_parts(package, f"the editor's output {which} the edit", "pptx")
                                        for package, which in ((before, "before"), (after, "after")))
        self.n0_slides, self.n1_slides = before.sections, after.sections
        self.new = [slide for slide in self.n1_slides if slide not in self.n0_slides and slide not in self.slides]
        self.gone = [slide for slide in self.n0_slides if slide not in self.n1_slides and slide in self.slides]
        self.pristine_parts = _parts(Package.open(pristine), "the received file") if pristine is not None else {}
        self.places, self.n0_places = self.named(file), self.named(before)
        self.before = Before([*(earlier or ()), *([pristine] if pristine is not None else ())])
        self.since = Since(self.n0_parts, self.o_parts, since) if mode == "file" else None
        self.written: dict[str, bytes] = {}
        self.added: dict[str, bytes] = {}
        self.removed: set[str] = set()
        self.used: set[str] = set()  # the file's parts a new slide leads to
        self.order = self.slides
        self.placed: dict = {}
        self.notes: list[str] = []
        self.unshown: list[tuple[str, str, str]] = []  # what a page no longer shows: where, its kind, its part

    @staticmethod
    def named(file: Package) -> dict[str, tuple[str, str, str]]:
        """Each slide and notes part of *file*, with what a refusal calls it, its ref and its slide."""
        kinds = {(item.get("PartName") or "").lstrip("/").lower(): item.get("ContentType", "")
                 for item in file.xml(CONTENT_TYPES) if item.tag == f"{_TYPES}Override"}
        out = {}
        for number, slide in enumerate(file.sections, 1):
            out[slide] = say("slide", number=str(number)), f"s{number}", slide
            for kind, target, external in file.relationships(slide).values():
                if kind == f"{_OFFICE}/notesSlide" and not external and target in file.names:
                    out[target] = say("notes of", number=str(number)), f"s{number}.n", slide
        return {name: place for name, place in out.items()
                if kinds.get(name.lower()) in (f"{_CONTENT}slide+xml", f"{_CONTENT}notesSlide+xml")}

    def run(self, maps: Maps) -> Spliced:
        for slide in self.n1_slides:
            # The editor gives a deleted slide's name again, and two editors name their new slides
            # alike: the file's is another, also when it says the same.
            if slide not in self.n0_slides and slide in self.slides:
                raise self.conflict(slide)
        if self.since is not None:
            for slide in [*self.gone, *self.moved()]:
                if slide in self.slides and not self.since.same_slide(slide):
                    raise self.conflict(slide)
        for slide in self.new:
            self.bring(slide)
        self.sort_parts()
        if self.gone:
            self.take_away()
        if self.n0_parts[PPTX_MAIN] != self.n1_parts[PPTX_MAIN] or self.new or self.gone:
            self.presentation()
        self.authors()
        for name in self.places:
            if name not in self.removed:
                self.page(name)
        self.unused_pictures()
        self.lead_nowhere()
        self.stay_inside()
        self.content_types()
        self.written = {name: data for name, data in self.written.items()
                        if name not in self.removed and data != self.o_parts[name]}
        if not self.written and not self.added and not self.removed:
            return Spliced(self.o, [], [], {}, [_NOTHING, *self.notes], maps)
        parts = sorted(self.written)
        lines = [f"{_listed(parts)} rewritten" if parts else "",
                 f"{_listed(list(self.added))} added" if self.added else "",
                 f"{_listed(sorted(self.removed))} removed" if self.removed else ""]
        note = ", ".join(line for line in lines if line) + ", every other part kept as received"
        placed = {name: self.placed[name] for name in parts if self.placed.get(name)}
        return Spliced(self.package(), parts, list(self.added), placed, [note, *self.notes], maps)

    # The parts

    def sort_parts(self) -> None:
        """Refuse any part the editor changed, took away or added but slides and notes, their
        relationships, what comes or goes with a slide, the slide list, the content types and
        pictures."""
        pages = {*self.places, *(_rels_of(name) for name in self.places), CONTENT_TYPES, PPTX_MAIN,
                 _rels_of(PPTX_MAIN), _AUTHORS}
        for name in self.n1_parts:
            if name not in self.n0_parts and not name.startswith(_MEDIA) and name not in self.added:
                if name in self.o_parts and self.same(name, self.o_parts[name], self.n1_parts[name]):
                    continue  # a part the file kept
                pasted = {"ppt/charts": "a chart", "ppt/diagrams": "a SmartArt drawing"}.get(posixpath.dirname(name))
                if pasted is not None:
                    raise ReceivedFileError(say("drawing pasted", what=pasted))
                raise ReceivedFileError(say("part added", part=shown(name), why=say("why: powerpoint part")))
        with_slides = reachable(self.n0_parts, set(self.gone))
        for name, before in self.n0_parts.items():
            after = self.n1_parts.get(name)
            if after is None:
                if self.mode == "editor" and not name.startswith(_MEDIA) and name not in with_slides:
                    raise ReceivedFileError(say("part taken", part=shown(name)))
                continue
            if before == after or name in pages:
                continue
            page = name if name in self.n0_places else _part_of(name)
            if self.mode == "file" and page in self.n0_places and page not in self.places:
                raise self.conflict(page)  # its slide was deleted since
            if name.startswith(_MEDIA):
                # Another picture under the name of one the editor dropped: a slide's relationship
                # to it is matched by its bytes. Any other part's would show the new one.
                if self.named_elsewhere(name):
                    raise ReceivedFileError(say("part changed", part=shown(name)))
                continue
            if not name.lower().endswith(_XML) or not (self.same(name, before, after) or self.marks(name)):
                raise ReceivedFileError(say("part changed" if name in self.o_parts else "part not in file",
                                            part=shown(name)))

    @staticmethod
    def same(name: str, a: bytes, b: bytes) -> bool:
        return a == b or name.lower().endswith(_XML) and (
            canonical(parse_xml(a, name), "opc") == canonical(parse_xml(b, name), "opc"))

    def marks(self, name: str) -> bool:
        """Write the marks of PowerPoint's comments that the editor moved with the words they are on, when
        nothing else of the part *name* changed. One that is elsewhere in the file by now is a conflict."""
        before, after = (parse_xml(parts[name], name) for parts in (self.n0_parts, self.n1_parts))
        was, now = _marks(before), _marks(after)
        moved = {id: (canonical(was[id], "opc"), copy.deepcopy(mark)) for id, mark in now.items()
                 if id in was and canonical(was[id], "opc") != canonical(mark, "opc")}
        for mark in (*was.values(), *now.values()):
            mark.attrib.clear()
            mark[:] = []
        if name not in self.o_parts or canonical(before, "opc") != canonical(after, "opc"):
            return False
        edit = PartEdit(self.o_parts[name], name)
        mine = _marks(edit.root)
        for id, (old, new) in moved.items():
            if id not in mine or canonical(mine[id], "opc") != old:
                raise self.conflict(next(slide for slide in self.n0_slides if name in (
                    _target(slide, entry) for entry in _links(self.n0_parts, slide).values())))
            mine[id].attrib.clear()
            mine[id].attrib.update(new.attrib)
            mine[id][:] = list(new)
            edit.changed(mine[id])
        self.written[name] = edit.to_bytes()
        return True

    def named_elsewhere(self, picture: str) -> bool:
        """Whether a part that is no slide and no notes page names *picture*."""
        for rels in self.n1_parts:
            part = _part_of(rels)
            if rels.endswith(".rels") and part not in self.places and part not in self.added and any(
                    entry.get("TargetMode") != "External" and _target(part, entry) == picture
                    for entry in _links(self.n1_parts, part).values()):
                return True
        return False

    # Slides that come, go or move

    @staticmethod
    def title(parts: dict[str, bytes], page: str) -> str:
        """The first text of a slide or a notes page."""
        texts = ("".join(p.itertext(f"{{{A}}}t")) for p in parse_xml(parts[page], page).iter(f"{{{A}}}p"))
        return next((text for text in texts if text.strip()), "")

    def conflict(self, page: str) -> SpliceConflict:
        """The conflict at the file's slide or notes *page*; at n0's when the file has it no more."""
        places, parts = (self.places, self.o_parts) if page in self.places else (self.n0_places, self.n0_parts)
        return SpliceConflict(places[page][1], self.title(parts, page))

    def deck_changed(self) -> ReceivedFileError:
        """What the slide list of the file and the edit do not agree on, in file mode a conflict."""
        if self.mode == "file":
            return SpliceConflict("", "", say("the deck"))
        return ReceivedFileError(say("part changed", part=PPTX_MAIN))

    def moved(self) -> list[str]:
        """The slides that n1 has before or after another one than n0 does, or in another section."""
        if self.n0_parts[PPTX_MAIN] == self.n1_parts[PPTX_MAIN]:
            return []
        homes = [_Deck(parts, slides).homes() for parts, slides in ((self.n0_parts, self.n0_slides),
                                                                   (self.n1_parts, self.n1_slides))]
        moved = reordered(self.n0_slides, self.n1_slides)
        return [slide for slide in self.n0_slides if slide in moved or slide in self.n1_slides
                and homes[0].get(slide) != homes[1].get(slide)]

    def bring(self, slide: str) -> None:
        """Add a new slide of n1 with the parts only it leads to. A part both n0 and the file have is
        led to; a picture is matched by its bytes. An editor's new part must be of a kind the file
        has, and one that is not XML (a chart's workbook) a copy of one in the file, or come back as
        an earlier version of the file had it; that version's bytes are written then."""
        kinds, had = _types(self.n1_parts), set(_types(self.o_parts).values()) - {"application/xml"}
        links = [(_part_of(name), entry) for name in self.o_parts if name.endswith(".rels")
                 for entry in parse_xml(self.o_parts[name], name) if entry.tag == _RELATIONSHIP]
        outside = {(entry.get("Type"), entry.get("Target")) for _, entry in links if entry.get("TargetMode") == "External"}
        # Such as #_ftn1, in text pasted from Word: the file has it so, and a copy may.
        nowhere = {(entry.get("Type"), entry.get("Target")) for part, entry in links
                   if entry.get("TargetMode") != "External" and _target(part, entry) not in self.o_parts}
        pending = [slide]
        while pending:
            name = pending.pop()
            if name in self.added:
                continue
            back = self.before.same(name, self.n1_parts) if self.mode == "editor" else None
            parts = self.n1_parts if back is None else back
            data, kind = parts[name], kinds.get(name, "")
            why = None
            if name.lower() in {part.lower() for part in self.o_parts}:
                why = say("why: has part")
            elif not _PLAIN_PART.fullmatch(name):
                why = say("why: bad name")
            elif self.mode == "editor" and back is None:
                if name.lower().endswith(".xml"):
                    if kind not in (f"{_CONTENT}slide+xml", f"{_CONTENT}notesSlide+xml") and kind not in had:
                        why = say("why: new kind")
                elif data not in self.o_parts.values():
                    why = say("why: no copy")
            if why is not None:
                raise ReceivedFileError(say("part added", part=shown(name), why=why))
            self.added[name] = data
            if self.mode == "editor" and back is None and kind == f"{_CONTENT}slide+xml":
                self.whole_copy(name)
                was = next(iter(self.before.pages(name)), None)
                if was is not None and (what := lacks(was, _told(self.n1_parts, name))):
                    where = say("slide", number=str(self.n1_slides.index(name) + 1))
                    self.notes.append(say("came back without", where=where, what=listed(what)))
            rels = _rels_of(name)
            if rels in parts:
                edit = PartEdit(parts[rels], rels)
                for entry in edit.root:
                    if entry.tag != _RELATIONSHIP:
                        continue
                    if entry.get("TargetMode") == "External":
                        if self.mode == "editor" and (entry.get("Type"), entry.get("Target")) not in outside \
                                and not self.before.led(name, _meaning(parts, name, entry)):
                            _check_relationship(rels, entry, {}, lambda part: "", [])
                        continue
                    target = _target(name, entry)
                    if target.startswith(_MEDIA) and target in parts:
                        place = self.picture(target, parts[target])
                        if place != target:
                            entry.set("Target", posixpath.relpath(place, posixpath.dirname(name)))
                            edit.changed(entry)
                        self.used.add(place)
                    elif target in self.n0_parts and target in self.n1_parts and target in self.o_parts:
                        self.used.add(target)
                    elif target in self.n1_parts and target not in self.n0_parts:
                        pending.append(target)
                    elif target in self.n1_parts or (entry.get("Type"), entry.get("Target")) not in nowhere:
                        raise ReceivedFileError(say("dangling", references=shown(f"{rels} {entry.get('Id')}")))
                self.added[rels] = edit.to_bytes()
            if name.lower().endswith(".xml"):
                links = _links(parts, name)
                for node, key in _references(parse_xml(data, name)):
                    if node.get(key) not in links:
                        raise ReceivedFileError(say("dangling", references=shown(f"{name} {node.get(key)}")))

    def whole_copy(self, name: str) -> None:
        """Refuse a copy of a slide that lacks what the file's own holds and the editor dropped."""
        new = _told(self.n1_parts, name)
        for number, slide in enumerate(self.slides, 1):
            before = self.n0_parts.get(slide)
            if before is None or before == self.o_parts[slide]:
                continue
            lost = copy_loses(_told(self.o_parts, slide), _told(self.n0_parts, slide), new)
            if lost is not None:
                raise ReceivedFileError(say("would lose", where=say("the copy of", number=str(number)), tag=lost))

    def take_away(self) -> None:
        """Remove the deleted slides with what nothing else of the file leads to."""
        staying = {name: data for name, data in self.o_parts.items() if name not in self.gone}
        own = reachable(self.o_parts, set(self.gone))
        self.removed = own - reachable(staying, {"", *self.used})
        for slide in self.gone:
            if self.mode == "file":
                alone = reachable(self.o_parts, {slide}) & self.removed
                if any(self.o_parts[name] != self.n0_parts.get(name) for name in alone):
                    raise self.conflict(slide)
            root = parse_xml(self.o_parts[slide], slide)
            kinds = {entry.get("Type", "").rpartition("/")[2] for entry in _links(self.o_parts, slide).values()}
            what = [say(phrase) for kind, phrase in (("notesSlide", "its notes"), ("comments", "its comments"),
                                                     ("comment", "its comments"), ("chart", "a chart"),
                                                     ("diagramData", "a SmartArt drawing")) if kind in kinds]
            what += held_by(root)
            if next(root.iter(f"{{{P}}}spTgt"), None) is not None:
                what.append(say("animations"))
            if self.mode == "editor" and self.n0_parts[slide] != self.o_parts[slide]:
                what += unseen(root, parse_xml(self.n0_parts[slide], slide))
            if what:
                where = say("block", ref=self.places[slide][0], text=shown(self.title(self.o_parts, slide)[:40]))
                self.notes.append(say("deleted with", where=where, what=listed(what)))

    def merged_order(self) -> list[str]:
        """The file's slides in their new order: n1's, with those only the file has (added since, in
        file mode) after the slide they follow. When both n1 and the file moved slides since n0,
        nothing says which order is meant."""
        file = [slide for slide in self.slides if slide not in self.gone]
        both = [slide for slide in file if slide in self.n0_slides and slide in self.n1_slides]
        was, now = ([slide for slide in slides if slide in both] for slides in (self.n0_slides, self.n1_slides))
        if both == was:
            order, others = [slide for slide in self.n1_slides if slide in file or slide in self.new], file
        elif was == now:
            order, others = file, [slide for slide in self.n1_slides if slide in file or slide in self.new]
        elif self.mode == "file":
            raise self.conflict(next(a for a, b in zip(both, was) if a != b))
        else:
            raise self.deck_changed()
        return _with_others(order, others)

    def presentation(self) -> None:
        """Write the slide list, the sections and the custom shows into ppt/presentation.xml, and the
        slides' relationships into its own."""
        file, before, after = (_Deck(parts, slides) for parts, slides in (
            (self.o_parts, self.slides), (self.n0_parts, self.n0_slides), (self.n1_parts, self.n1_slides)))
        come_or_go = {*self.n0_slides} ^ {*self.n1_slides}
        if before.rest(come_or_go) != after.rest(come_or_go):
            raise ReceivedFileError(say("part changed", part=PPTX_MAIN))
        self.order = self.merged_order()
        rels, deck = _rels_of(PPTX_MAIN), PartEdit(self.o_parts[PPTX_MAIN], PPTX_MAIN)
        links = PartEdit(self.o_parts[rels], rels)
        mine = _Deck(self.o_parts, self.slides)
        mine.root = deck.root
        mine.list = deck.root.find(f"{{{P}}}sldIdLst")
        if mine.list is None:
            raise ReceivedFileError(say("part changed", part=PPTX_MAIN))
        mine.entries = dict(zip(self.slides, [kid for kid in mine.list if isinstance(kid.tag, str)]))
        mine.section_list = next(deck.root.iter(f"{{{_P14}}}sectionLst"), None)

        # The custom shows and relationships of the slides that go, then those of the new ones.
        for place, slide in mine.shown():
            if slide in self.gone:
                deck.remove(place)
        ids = {}
        for entry in [entry for entry in links.root if entry.tag == _RELATIONSHIP]:
            if entry.get("Type") == _SLIDE and _target(PPTX_MAIN, entry) in self.gone:
                links.remove(entry)
            else:
                ids[entry.get("Id")] = entry
        numbers = {entry.get("id") for slide, entry in mine.entries.items() if slide not in self.gone}
        for slide in self.new:
            entry = copy.deepcopy(after.entries[slide])
            entry.tail = None
            rid = entry.get(f"{{{_OFFICE}}}id")
            link = copy.deepcopy(after.links[rid])
            link.tail = None
            if rid in ids:
                rid = _free(ids)
            if entry.get("id") in numbers:
                given, number = entry.get("id"), str(max(int(number) for number in numbers) + 1)
                entry.set("id", number)
                self.renumber(slide, given, number)
            link.set("Id", rid)
            entry.set(f"{{{_OFFICE}}}id", rid)
            numbers.add(entry.get("id"))
            ids[rid] = link
            links.root.append(link)
            links.added(link)
            mine.entries[slide] = entry
        _arrange(deck, mine.list, [mine.entries[slide] for slide in self.order])
        self.write_sections(deck, mine, file.sections(), before.sections(), after)
        if self.new:
            self.shows_again(deck, file, before, after, ids)
        self.written[PPTX_MAIN], self.written[rels] = deck.to_bytes(), links.to_bytes()

    def renumber(self, slide: str, given: str, number: str) -> None:
        """Have the comments of the new *slide* name it by *number*, which it got in place of *given*."""
        for entry in _links(self.n1_parts, slide).values():
            part = _target(slide, entry)
            if entry.get("Type") == _MODERN and part in self.added:
                edit = PartEdit(self.added[part], part)
                for named in edit.root.iter(f"{{{_COMMAND}}}sldMk"):
                    if named.get("sldId") == given:
                        named.set("sldId", number)
                        edit.changed(named)
                self.added[part] = edit.to_bytes()

    def shows_again(self, deck: PartEdit, file: _Deck, before: _Deck, after: _Deck, ids: dict) -> None:
        """Put a slide that comes back into the custom shows it was in."""
        shows = [[(place.getparent().getparent().get("id"), slide) for place, slide in version.shown()]
                 for version in (file, before, after)]
        if not any(slide in self.new for _, slide in shows[2]):
            return
        if shows[0] != shows[1]:
            raise self.deck_changed()
        rids = {_target(PPTX_MAIN, entry): rid for rid, entry in ids.items() if entry.get("Type") == _SLIDE}
        for show in deck.root.iterfind(f"{{{P}}}custShowLst/{{{P}}}custShow"):
            places = show.find(f"{{{P}}}sldLst")
            for kid in list(places):
                places.remove(kid)
            for number, slide in shows[2]:
                if number == show.get("id") and slide in rids:
                    etree.SubElement(places, f"{{{P}}}sld").set(f"{{{_OFFICE}}}id", rids[slide])
            deck.changed(places)

    def merged_sections(self, file, before, theirs) -> list[tuple[str, str, list[str]]] | None:
        """The file's sections with the slides n1 put into another section there too, and its new
        ones in n1's section, or beside the slide they follow where the file has no such section."""
        if [_names(side) for side in (before, theirs)] != [_names(before)] * 2:
            raise self.deck_changed()
        mine, was, now = (_homes(side) for side in (file, before, theirs))
        moving = {slide: now.get(slide) for slide in self.n1_slides
                  if slide in self.n0_slides and now.get(slide) != was.get(slide)}
        if file is None:
            if moving:
                raise self.deck_changed()
            return None
        known = {number for number, _, _ in file}
        for slide, home in moving.items():
            if slide not in self.slides:
                continue  # deleted since
            if mine.get(slide) != was.get(slide) or home not in known:
                raise self.conflict(slide)
            mine[slide] = home
        for slide in self.new:
            earlier = self.order[:self.order.index(slide)][::-1]
            beside = next((mine[other] for other in earlier if other in mine), file[0][0])
            mine[slide] = now[slide] if now.get(slide) in known else beside
        wanted = [(number, name, [slide for slide in self.order if mine.get(slide) == number])
                  for number, name, _ in file]
        if _flat(file) == self.slides and _flat(wanted) != self.order:
            raise self.deck_changed()  # a section would no longer be a run of slides
        return wanted

    def write_sections(self, deck: PartEdit, mine: _Deck, file, before, after: _Deck) -> None:
        """The section list: n1's when the file's is n0's, else the file's with what the edit did."""
        theirs = after.sections()
        wanted = theirs if file == before else self.merged_sections(file, before, theirs)
        if wanted == file:
            return
        old = mine.section_list
        if wanted is None:
            extension = old.getparent()
            extensions = extension.getparent()
            deck.remove(extension if len(extensions) > 1 else extensions)
            return
        held = {} if old is None else {section.get("id"): section for section in old.iterfind(f"{{{_P14}}}section")}
        sections = etree.Element(f"{{{_P14}}}sectionLst", nsmap={"p14": _P14})
        for number, name, slides in wanted:
            section = copy.deepcopy(held[number]) if number in held else etree.Element(f"{{{_P14}}}section", id=number)
            section.tail = None
            section.set("name", name)
            items = section.find(f"{{{_P14}}}sldIdLst")
            if items is None:
                items = section.makeelement(f"{{{_P14}}}sldIdLst")
                section.insert(0, items)
            for kid in list(items):
                items.remove(kid)
            for slide in slides:
                etree.SubElement(items, f"{{{_P14}}}sldId", id=mine.entries[slide].get("id"))
            sections.append(section)
        if old is not None:
            for kid in list(old):
                old.remove(kid)
            old.text = None
            old.extend(list(sections))
            deck.changed(old)
            return
        extension = copy.deepcopy(after.section_list.getparent())
        extension.tail = None
        for kid in list(extension):
            extension.remove(kid)
        extension.append(sections)
        extensions = deck.root.find(f"{{{P}}}extLst")
        if extensions is None:
            extensions = etree.SubElement(deck.root, f"{{{P}}}extLst")
            extensions.append(extension)
            deck.added(extensions)
        else:
            extensions.insert(0, extension)
            deck.added(extension)

    def authors(self) -> None:
        """A copied slide's comments get new numbers, which move each author's lastIdx."""
        versions = [parts.get(_AUTHORS) for parts in (self.o_parts, self.n0_parts, self.n1_parts)]
        if versions[1] == versions[2] or None in versions:
            return
        bare = [parse_xml(data, _AUTHORS) for data in versions[1:]]
        for root in bare:
            for author in root:
                author.attrib.pop("lastIdx", None)
        if canonical(bare[0], "opc") != canonical(bare[1], "opc"):
            raise ReceivedFileError(say("part changed", part=_AUTHORS))
        try:
            self.written[_AUTHORS] = graft(*versions, _AUTHORS, "opc", self.mode).data
        except SpliceConflict:  # slides with comments were copied on both sides
            raise self.deck_changed() from None

    def lead_nowhere(self) -> None:
        """Take the relationships to a removed part out of the parts that stay."""
        for rels in [name for name in self.o_parts if name.endswith(".rels")] if self.removed else ():
            part = _part_of(rels)
            if rels in self.removed or part == PPTX_MAIN:
                continue
            edit = PartEdit(self.written.get(rels, self.o_parts[rels]), rels)
            led = [entry for entry in edit.root if entry.tag == _RELATIONSHIP and entry.get("TargetMode") != "External"
                   and _target(part, entry) in self.removed]
            if not led:
                continue
            ids = {entry.get("Id") for entry in led}
            for entry in led:
                edit.remove(entry)
            root = parse_xml(self.written.get(part, self.o_parts[part]), part) if part in self.o_parts else None
            for node, key in _references(root) if root is not None else ():
                if node.get(key) in ids:
                    raise ReceivedFileError(say("dangling", references=shown(f"{part} {node.get(key)}")))
            self.written[rels] = edit.to_bytes()

    # A slide or a notes page

    def page(self, name: str) -> None:
        rels = _rels_of(name)
        before, after = self.n0_parts.get(name), self.n1_parts.get(name)
        if before is None or after is None:
            if before is not after and self.mode == "editor":
                raise ReceivedFileError(say("part taken", part=shown(name)))
            return
        pictures = any(self.n0_parts[part] != data for part, data in self.n1_parts.items()
                       if part.startswith(_MEDIA) and part in self.n0_parts)
        if before == after and self.n0_parts.get(rels) == self.n1_parts.get(rels) and not pictures:
            return
        too_large(name, self.o_parts[name], before, after)  # before anything parses them
        where = self.places[name][0]
        rules = PptxRules(where)
        file, n0, n1 = (parse_xml(data, name) for data in (self.o_parts[name], before, after))
        if self.since is not None:
            self.still_there(name, file, n0, n1)
        if self.mode == "editor":
            earlier = Earlier(self.before.pages(name), _told(self.n1_parts, name)) if self.returns(n0, n1) else None
            rules.fit(file, n0, n1)
            rules.copies = lambda: self.copies(name)
            rules.judge(n0, n1, earlier)
            rules.came_back(n0, earlier)
        meant = self.relationships(name, n0, n1)
        if self.mode == "editor":  # an id that now names another part of the file, by its relationship alone
            rules.judge(n0, n1, earlier)
        self.left_inside(name, where, n0, n1, meant)
        try:
            grafted = graft(self.o_parts[name], etree.tostring(n0, encoding="UTF-8"),
                            etree.tostring(n1, encoding="UTF-8"), name, "opc", self.mode,
                            pristine=self.pristine_parts.get(name))
        except SpliceConflict:  # named by the ref of a Word or Hangul block
            raise self.conflict(name) from None
        if grafted.data is self.o_parts[name]:
            self.notes += rules.notes
            return
        written = parse_xml(grafted.data, name)
        try:
            rules.kept(file, n0, n1, written, ordered=self.mode == "editor")
        except ReceivedFileError:
            if self.mode == "file":  # n1 onto n0 is written as it is: only a later change is in the way
                raise self.conflict(name) from None
            raise
        self.check_references(name, file, written, meant)
        self.notes += rules.notes
        self.written[name], self.placed[name] = grafted.data, grafted.placed

    def copies(self, name: str) -> Earlier:
        """The file's slides, in place of earlier versions of the page *name*: a chart deleted from a new
        copy of a slide before its first save, and brought back after it, was in no version of the
        copy, but is on the slide the copy was made of. Parts are told by what the file holds in them."""
        return Earlier((_told(self.o_parts, slide, self.o_parts) for slide in self.slides if slide != name),
                       _told(self.n1_parts, name, self.o_parts))

    @staticmethod
    def returns(n0: etree._Element, n1: etree._Element) -> bool:
        """Whether *n1* has shapes or animations that *n0* lacks, which may have been there before."""
        return bool(_shapes(n1).keys() - _shapes(n0).keys()) or (
            sum(1 for root in _timings(n1) for _ in root.iter()) > sum(1 for root in _timings(n0) for _ in root.iter()))

    def still_there(self, name: str, file: etree._Element, n0: etree._Element, n1: etree._Element) -> None:
        """In file mode, the conflict when a slide or a shape *n1* changes is not certainly the one
        *n0* has, or the file has given the number of one that is new or comes back."""
        numbers = [[key[1] for key in _shapes(root)] for root in (file, n0, n1)]
        given_again = (set(numbers[2]) - set(numbers[1])) & set(numbers[0])
        changed = touched(n0, n1) | set(reordered(*numbers[1:])) & set(numbers[0])
        if given_again or not self.since.same_slide(self.places[name][2], name) \
                or not self.since.same_shapes(name, changed):
            raise self.conflict(name)

    def left_inside(self, name: str, where: str, n0: etree._Element, n1: etree._Element,
                    meant: dict[str, Meaning]) -> None:
        """Remember what the page no longer shows, for stay_inside (*n0* and *n1* name relationships
        by the file's ids)."""
        links, now = _links(self.o_parts, name), {node.get(key) for node, key in _references(n1)}
        # The picture of an equation box is of no shape the owner sees.
        now |= {node.get(key) for shape in _shapes(n0).values() for other in versions(shape)[1:] for node, key in _references(other)}
        self.unshown += [(where, links[rid].get("Type", "").rpartition("/")[2], _target(name, links[rid]))
                         for rid in dict.fromkeys(node.get(key) for node, key in _references(n0))
                         if rid in links and rid not in now and links[rid].get("TargetMode") != "External"
                         and _meaning(self.o_parts, name, links[rid]) not in meant.values()]

    def stay_inside(self) -> None:
        """Say that a picture or a chart deleted from a page stays in the package, unless another
        page still shows it."""
        parts = {name: data for name, data in {**self.o_parts, **self.added, **self.written}.items()
                 if name not in self.removed}
        shown = set()
        for name in parts if self.unshown else ():
            if not name.endswith(".rels") or not name.startswith("ppt/"):
                continue
            part = _part_of(name)
            if part not in parts:
                continue  # a list some program left behind
            links = _links(parts, part)
            if part.startswith(("ppt/slides/", "ppt/notesSlides/")):  # a page keeps those it no longer uses
                links = {rid: links[rid] for rid in {node.get(key) for node, key in _references(
                    parse_xml(parts[part], part))} if rid in links}
            shown.update(_target(part, entry) for entry in links.values() if entry.get("TargetMode") != "External")
        left: dict[str, list[str]] = {}
        for where, kind, target in self.unshown:
            if kind in _NAMED and target in parts and target not in shown:
                left.setdefault(where, []).append(_NAMED[kind])
        self.notes += [say("stays inside", where=where, what=listed([say(phrase) for phrase in dict.fromkeys(what)]))
                       for where, what in left.items()]

    def relationships(self, name: str, n0: etree._Element, n1: etree._Element) -> dict[str, Meaning]:
        """Give the ids *n0* and *n1* name relationships by the file's, in place, and write the
        relationships the file lacks; what each id of n1 means."""
        rels = _rels_of(name)
        links, before, after = (_links(parts, name) for parts in (self.o_parts, self.n0_parts, self.n1_parts))
        mine = {rid: _meaning(self.o_parts, name, entry) for rid, entry in links.items()}
        theirs = [{rid: _meaning(parts, name, entry) for rid, entry in entries.items()}
                  for parts, entries in ((self.n0_parts, before), (self.n1_parts, after))]
        used = [_references(root) for root in (n0, n1)]

        # The relationships no element names (the layout, the notes, comments) are the slide's own.
        silent = [_silent(parts, name, root) for parts, root in ((self.n0_parts, n0), (self.n1_parts, n1))]
        if silent[1] - set(theirs[0].values()) or silent[0] - set(theirs[1].values()):
            raise ReceivedFileError(say("part changed", part=shown(rels)))

        def found(rid: str, meaning: Meaning) -> str | None:
            if mine.get(rid) == meaning:
                return rid
            return next((other for other, had in mine.items() if had == meaning), None)

        ids: list[dict[str, str]] = [{}, {}]
        for rid in dict.fromkeys(node.get(key) for node, key in used[0]):
            meaning = theirs[0].get(rid)
            if meaning is None and rid not in mine:
                continue  # it names nothing, in the file as in the editor
            own = found(rid, meaning) if meaning is not None else None
            if own is None:
                raise ReceivedFileError(say("renumbered", part=shown(rels), id=rid, theirs=_shown(meaning),
                                            mine=_shown(mine.get(rid))))
            ids[0][rid] = own
        new = []
        for rid in dict.fromkeys(node.get(key) for node, key in used[1]):
            meaning = theirs[1].get(rid)
            if meaning is None:
                if rid not in theirs[0] and rid in {node.get(key) for node, key in used[0]}:
                    continue  # it named nothing before the edit either
                raise ReceivedFileError(say("dangling", references=shown(f"{name} {rid}")))
            own = found(rid, meaning)
            if own is None:
                own = rid if rid not in mine else _free(mine)
                new.append(self.new_relationship(name, after[rid], own))
                mine[own] = meaning
            ids[1][rid] = own
        for references, side in zip(used, ids):
            for node, key in references:
                node.set(key, side.get(node.get(key), node.get(key)))
        if new:
            if rels not in self.o_parts:
                raise ReceivedFileError(say("part not in file", part=shown(rels)))
            edit = PartEdit(self.o_parts[rels], rels)
            for entry in new:
                edit.root.append(entry)
                edit.added(entry)
            self.written[rels] = edit.to_bytes()
        return {own: theirs[1][rid] for rid, own in ids[1].items()}

    def new_relationship(self, name: str, entry: etree._Element, rid: str) -> etree._Element:
        """A copy of n1's *entry* for the file under the id *rid*: a link to an outside address, or
        a picture, which is added to the file when it does not hold its bytes."""
        entry = copy.deepcopy(entry)
        entry.tail = None
        if entry.get("Type") == _IMAGE and entry.get("TargetMode") != "External":
            target = _target(name, entry)
            data = self.n1_parts.get(target) if target.startswith(_MEDIA) else None
            if data is None or self.mode == "editor" and sniffed(data) is None and not self.before.picture(data):
                # Never a picture for this check, so it says which: no such part, or no picture.
                parts = {part.lower(): held for part, held in self.n1_parts.items()}
                _check_relationship(_rels_of(name), entry, parts, lambda part: "", [])
                raise ReceivedFileError(say("part added", part=shown(target), why=say("why: not a picture")))
            entry.set("Target", posixpath.relpath(self.picture(target, data), posixpath.dirname(name)))
        elif self.mode == "editor" and not self.before.led(name, _meaning(self.n1_parts, name, entry)) or (
                entry.get("TargetMode") != "External" and ((target := _target(name, entry)) in self.removed
                                                           or target not in {**self.o_parts, **self.added})):
            _check_relationship(_rels_of(name), entry, {}, lambda part: "", [])
        entry.set("Id", rid)
        return entry

    def picture(self, name: str, data: bytes) -> str:
        """The part of the written file holding the picture *data*, which the editor calls *name*:
        one that holds these bytes, else a new one, under a name the file does not use."""
        for parts in (self.o_parts, self.added):
            for part, held in parts.items():
                if part.startswith(_MEDIA) and held == data:
                    self.removed.discard(part)  # it went with a slide that is deleted
                    return part
        if self.mode == "editor" and not self.before.picture(data):
            kind, (stem, _, extension) = sniffed(data), name.rpartition(".")
            if kind and extension.lower() not in _PICTURE_EXTENSIONS[kind]:
                name = f"{stem}.{kind}"  # the editor goes by what the picture's file was called
            new_parts([], [], {name: data}, "docx")  # a plain name, a PNG, JPEG or GIF, not too large
        taken = {part.lower() for part in (*self.o_parts, *self.added)}
        number, extension = 1, name.rpartition(".")[2]
        while name.lower() in taken:
            name = f"{_MEDIA}image{number}.{extension}"
            number += 1
        self.added[name] = data
        return name

    def unused_pictures(self) -> None:
        """Refuse a picture the editor added that no slide it changed names."""
        held = {*self.o_parts.values(), *self.added.values()}
        for name, data in self.n1_parts.items():
            if name.startswith(_MEDIA) and self.n0_parts.get(name) != data and data not in held:
                raise ReceivedFileError(say("part added", part=shown(name), why=say("why: powerpoint part")))

    def content_types(self) -> None:
        """The content types with one for each new part and none for a removed one; a type the editor
        changed is refused."""
        def listed_in(root):
            return {(kid.tag, (kid.get("Extension") or kid.get("PartName") or "").lower()): kid
                    for kid in root if isinstance(kid.tag, str)}

        before, after = (listed_in(parse_xml(parts[CONTENT_TYPES], CONTENT_TYPES))
                         for parts in (self.n0_parts, self.n1_parts))
        if any(after[key].get("ContentType") != entry.get("ContentType") for key, entry in before.items()
               if key in after):
            raise ReceivedFileError(say("part changed", part=CONTENT_TYPES))
        if not self.added and not self.removed:
            return
        edit = PartEdit(self.o_parts[CONTENT_TYPES], CONTENT_TYPES)
        mine, theirs = listed_in(edit.root), _types(self.n1_parts)
        for name in self.removed:
            entry = mine.pop((f"{_TYPES}Override", f"/{name}".lower()), None)
            if entry is not None:
                edit.remove(entry)
        for name, data in self.added.items():
            extension = name.rpartition(".")[2].lower()
            kind = f"image/{sniffed(data)}" if name.startswith(_MEDIA) and sniffed(data) else theirs.get(name, "")
            had = mine.get((f"{_TYPES}Default", extension))
            if had is not None and had.get("ContentType") == kind:
                continue
            if had is None and (name.startswith(_MEDIA) or (f"{_TYPES}Override", f"/{name}".lower()) not in after):
                entry = edit.root.makeelement(f"{_TYPES}Default", {"Extension": extension, "ContentType": kind})
                mine[(entry.tag, extension)] = entry
                edit.root.insert(0, entry)
            else:
                entry = edit.root.makeelement(f"{_TYPES}Override", {"PartName": f"/{name}", "ContentType": kind})
                edit.root.append(entry)
            edit.added(entry)
        self.written[CONTENT_TYPES] = edit.to_bytes()

    # The checks and the package

    def check_references(self, name: str, file: etree._Element, written: etree._Element,
                         meant: dict[str, Meaning]) -> None:
        """Refuse a written part with a relationship id that names nothing, unless the file had it,
        or something else than the editor meant by it."""
        parts = {**self.o_parts, **self.added, **self.written}
        links = {rid: _meaning(parts, name, entry) for rid, entry in _links(parts, name).items()}
        had = {node.get(key) for node, key in _references(file)}
        for rid in dict.fromkeys(node.get(key) for node, key in _references(written)):
            if rid not in links and rid not in had:
                raise ReceivedFileError(say("dangling", references=shown(f"{name} {rid}")))
            if rid in meant and links.get(rid) != meant[rid]:
                raise ReceivedFileError(say("renumbered", part=shown(_rels_of(name)), id=rid,
                                            mine=_shown(links.get(rid)), theirs=_shown(meant[rid])))

    def package(self) -> bytes:
        """The written file, checked; the pristine bytes when every part is the pristine file's."""
        from hwpx.mutation_report import project_byte_splice
        from hwpx.patch import rewrite_package_parts

        from html_mcp_web.received.export import keep_zip_info

        parts = {name: data for name, data in {**self.o_parts, **self.written, **self.added}.items()
                 if name not in self.removed}
        for name in {*self.written, *self.added}:
            if name in parts and _says_the_same(name, parts[name], self.pristine_parts.get(name)):
                parts[name] = self.pristine_parts[name]
                (self.added if name in self.added else self.written)[name] = parts[name]
        if self.pristine is not None and parts == self.pristine_parts:
            return self.pristine
        data = self.o
        if self.written or self.removed:
            data = rewrite_package_parts(self.o, self.written)
            data = keep_zip_info(self.o, _without(data, self.removed) if self.removed else data)
        if self.added:
            data = _appended(data, self.added, self.o)
        check_written_pptx(data, len(self.order))
        file = Package.open(data)
        if file.sections != self.order or _parts(file, "the written file") != parts:
            raise ReceivedFileError(say("untouched changed"))
        report = project_byte_splice(data=data, changed_part_names=sorted({*self.written, *self.removed}),
                                     byte_identical=False, open_safety=None, source=self.o)
        if report.preservation.untouched_part_payloads.changed != 0:
            raise ReceivedFileError(say("untouched changed"))
        return data


def _says_the_same(name: str, data: bytes, received: bytes | None) -> bool:
    """Whether a list of content types or relationships, or the deck, says what the *received* one
    does: the lists in any order."""
    if received is None or name not in (CONTENT_TYPES, PPTX_MAIN) and not name.endswith(".rels"):
        return False
    roots = [parse_xml(part, name) for part in (data, received)]
    if name == PPTX_MAIN:
        return canonical(roots[0], "opc") == canonical(roots[1], "opc")
    a, b = (sorted(tuple(sorted(kid.attrib.items())) + (kid.tag,) for kid in root if isinstance(kid.tag, str))
            for root in roots)
    return a == b


def _types(parts: dict[str, bytes]) -> dict[str, str]:
    """The content type of each part, its own or its extension's."""
    own, by_extension = {}, {}
    for kid in parse_xml(parts[CONTENT_TYPES], CONTENT_TYPES):
        if kid.tag == f"{_TYPES}Override":
            own[(kid.get("PartName") or "").lower()] = kid.get("ContentType", "")
        elif kid.tag == f"{_TYPES}Default":
            by_extension[(kid.get("Extension") or "").lower()] = kid.get("ContentType", "")
    return {name: own.get(f"/{name}".lower(), by_extension.get(name.rpartition(".")[2].lower(), "")) for name in parts}


def _without(data: bytes, names: set[str]) -> bytes:
    """The archive *data* without the entries *names*."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(buffer, "w") as archive:
        archive.comment = source.comment
        for info in source.infolist():
            if info.filename not in names:
                archive.writestr(info, source.read(info))
    return buffer.getvalue()


def _with_others(order: list[str], others: list[str]) -> list[str]:
    """*order* with each slide only *others* has after the one it follows there."""
    out = list(order)
    for at, slide in enumerate(others):
        if slide not in out:
            earlier = next((other for other in reversed(others[:at]) if other in out), None)
            out.insert(0 if earlier is None else out.index(earlier) + 1, slide)
    return out


def _arrange(edit: PartEdit, parent: etree._Element, wanted: list[etree._Element]) -> None:
    """Make *wanted* the children of *parent*, in order: the longest run of its own already in that
    order stays, the others are written again where they go."""
    own = [kid for kid in parent if isinstance(kid.tag, str)]
    place = {kid: at for at, kid in enumerate(own)}
    ends: list[int] = []
    runs: list[list[etree._Element]] = []
    for kid in wanted:
        if kid in place:
            at = bisect_left(ends, place[kid])
            run = [*(runs[at - 1] if at else ()), kid]
            ends[at:at + 1], runs[at:at + 1] = [place[kid]], [run]
    stays = set(runs[-1]) if runs else set()
    for kid in own:
        if kid not in stays:
            edit.remove(kid)
    previous = None
    for kid in wanted:
        if kid not in stays:
            kid = copy.deepcopy(kid)
            kid.tail = None
            if previous is None:
                parent.insert(0, kid)
            else:
                previous.addnext(kid)
            edit.added(kid)
        previous = kid


def _free(taken) -> str:
    numbers = [int(rid[3:]) for rid in taken if rid.startswith("rId") and rid[3:].isascii() and rid[3:].isdigit()]
    return f"rId{max(numbers, default=0) + 1}"


def _shown(meaning: Meaning | None) -> str:
    if meaning is None:
        return "nothing"
    return "a picture" if isinstance(meaning[2], bytes) else meaning[2]


def check_written_pptx(data: bytes, slides: int) -> None:
    """Refuse a written file that python-pptx does not reopen with *slides* slides."""
    import pptx

    try:
        found = sum(1 for slide in pptx.Presentation(io.BytesIO(data)).slides if slide.shapes is not None)
    except Exception as error:  # noqa: BLE001 - whatever python-pptx raises, the file does not reopen
        raise ReceivedFileError(say("powerpoint reopen", why=str(error) or type(error).__name__)) from None
    if found != slides:
        raise ReceivedFileError(say("slide count", found=str(found), expected=str(slides)))
