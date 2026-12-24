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
- Any other part the editor changed, took away or added refuses the save, by its name: a master,
  a layout, the theme, the presentation (slide size, slide list), a chart, a comment.

The written file must reopen in python-pptx with the slides it had, and every relationship id of
a written part must name what the editor meant by it.
"""
from __future__ import annotations

import copy
import io
import posixpath
from typing import TYPE_CHECKING, Literal
from urllib.parse import unquote

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.graft import SpliceConflict, graft, too_large
from html_mcp_web.received.package import CONTENT_TYPES, Package, ReceivedFileError, parse_xml, shown
from html_mcp_web.received.pptx_rules import A, PptxRules
from html_mcp_web.received.registry import _check_relationship, new_parts, sniffed
from html_mcp_web.received.save import _NOTHING, Spliced, _appended, _editor_output, _listed, _parts
from html_mcp_web.received.splice import PartEdit
from html_mcp_web.received.wording import say

if TYPE_CHECKING:
    from html_mcp_web.received.registry import Maps

_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_IMAGE, _HYPERLINK = f"{_OFFICE}/image", f"{_OFFICE}/hyperlink"
_RELATIONSHIP = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_CONTENT = "application/vnd.openxmlformats-officedocument.presentationml."
_MEDIA = "ppt/media/"
_XML = (".xml", ".rels")

#: What a relationship names: its type, whether that is outside the package, and the address, the
#: part, or for a picture of the package its bytes.
Meaning = tuple[str, bool, "str | bytes"]


def splice_pptx(o: bytes, n0: bytes, n1: bytes, *, mode: Literal["editor", "file"],
                pristine: bytes | None = None, known: Maps | None = None) -> Spliced:
    """*o* with the change from *n0* to *n1* written in, as save.splice_package does for the other
    formats. A ReceivedFileError (a graft.SpliceConflict in file mode) names what could not be
    written, and nothing is. The maps returned are *known*: relationships are matched by what
    they name, so there is nothing to add to them."""
    if mode not in ("editor", "file"):
        raise ValueError(f"no splice mode {mode!r}")
    maps: Maps = {kind: dict(ids) for kind, ids in (known or {}).items() if ids}
    if n0 == n1:
        return Spliced(o, [], [], {}, [_NOTHING], maps)
    return _PptxSave(o, n0, n1, mode, pristine).run(maps)


def _rels_of(part: str) -> str:
    folder, base = posixpath.split(part)
    return posixpath.join(folder, "_rels", f"{base}.rels")


def _links(parts: dict[str, bytes], part: str) -> dict[str, etree._Element]:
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


def _references(root: etree._Element) -> list[tuple[etree._Element, str]]:
    """Each relationship id an element of *root* names, as (element, attribute); an empty one (a
    link that is an action) names none."""
    return [(node, name) for node in root.iter(etree.Element) for name, value in node.attrib.items()
            if value and name.startswith(f"{{{_OFFICE}}}")]


class _PptxSave:
    def __init__(self, o: bytes, n0: bytes, n1: bytes, mode: str, pristine: bytes | None):
        self.o, self.mode, self.pristine = o, mode, pristine
        file = Package.open(o)
        if file.format != "pptx":
            raise ReceivedFileError(say("other format", version="the file", fmt="pptx"))
        self.slides = file.sections
        self.o_parts = _parts(file, "the file")
        self.n0_parts, self.n1_parts = (
            _parts(_editor_output(data, which), f"the editor's output {which} the edit", "pptx")
            for data, which in ((n0, "before"), (n1, "after")))
        self.pristine_parts = _parts(Package.open(pristine), "the received file") if pristine is not None else {}
        self.places = self.named(file)
        self.written: dict[str, bytes] = {}
        self.added: dict[str, bytes] = {}
        self.placed: dict = {}

    def named(self, file: Package) -> dict[str, tuple[str, str]]:
        """Each slide and notes part of the file, with what a refusal calls it and its ref."""
        kinds = {(item.get("PartName") or "").lstrip("/").lower(): item.get("ContentType", "")
                 for item in file.xml(CONTENT_TYPES) if item.tag == f"{_TYPES}Override"}
        out = {}
        for number, slide in enumerate(self.slides, 1):
            out[slide] = say("slide", number=str(number)), f"s{number}"
            for kind, target, external in file.relationships(slide).values():
                if kind == f"{_OFFICE}/notesSlide" and not external and target in self.o_parts:
                    out[target] = say("notes of", number=str(number)), f"s{number}.n"
        return {name: place for name, place in out.items()
                if kinds.get(name.lower()) in (f"{_CONTENT}slide+xml", f"{_CONTENT}notesSlide+xml")}

    def run(self, maps: Maps) -> Spliced:
        self.sort_parts()
        for name in self.places:
            self.page(name)
        self.unused_pictures()
        self.content_types()
        self.written = {name: data for name, data in self.written.items() if data != self.o_parts[name]}
        if not self.written and not self.added:
            return Spliced(self.o, [], [], {}, [_NOTHING], maps)
        parts = sorted(self.written)
        lines = [f"{_listed(parts)} rewritten" if parts else "",
                 f"{_listed(list(self.added))} added" if self.added else ""]
        note = ", ".join(line for line in lines if line) + ", every other part kept as received"
        placed = {name: self.placed[name] for name in parts if self.placed.get(name)}
        return Spliced(self.package(), parts, list(self.added), placed, [note], maps)

    # The parts

    def sort_parts(self) -> None:
        """Refuse any part the editor changed, took away or added but slides and notes, their
        relationships, the content types and pictures."""
        pages = {*self.places, *(_rels_of(name) for name in self.places), CONTENT_TYPES}
        for name in self.n1_parts:
            if name not in self.n0_parts and not name.startswith(_MEDIA):
                if self.mode == "file" and name in self.o_parts:
                    continue  # a part the file kept
                raise ReceivedFileError(say("part added", part=shown(name), why=say("why: powerpoint part")))
        for name, before in self.n0_parts.items():
            after = self.n1_parts.get(name)
            if after is None:
                if self.mode == "editor" and not name.startswith(_MEDIA):
                    raise ReceivedFileError(say("part taken", part=shown(name)))
                continue
            if before == after or name in pages:
                continue
            if name.startswith(_MEDIA):
                # Another picture under the name of one the editor dropped: a slide's relationship
                # to it is matched by its bytes. Any other part's would show the new one.
                if self.named_elsewhere(name):
                    raise ReceivedFileError(say("part changed", part=shown(name)))
                continue
            if not name.lower().endswith(_XML) or not self.same(name, before, after):
                raise ReceivedFileError(say("part changed" if name in self.o_parts else "part not in file",
                                            part=shown(name)))

    @staticmethod
    def same(name: str, a: bytes, b: bytes) -> bool:
        return canonical(parse_xml(a, name), "opc") == canonical(parse_xml(b, name), "opc")

    def named_elsewhere(self, picture: str) -> bool:
        """Whether a part that is no slide and no notes page names *picture*."""
        for rels in self.n1_parts:
            folder, base = posixpath.split(rels)
            part = posixpath.join(posixpath.dirname(folder), base[:-len(".rels")])
            if base.endswith(".rels") and part not in self.places and any(
                    entry.get("TargetMode") != "External" and _target(part, entry) == picture
                    for entry in _links(self.n1_parts, part).values()):
                return True
        return False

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
        where, ref = self.places[name]
        rules = PptxRules(where)
        file, n0, n1 = (parse_xml(data, name) for data in (self.o_parts[name], before, after))
        if self.mode == "editor":
            rules.fit(file, n0, n1)
            rules.judge(n0, n1)
        meant = self.relationships(name, n0, n1)
        if self.mode == "editor":  # an id that now names another part of the file, by its relationship alone
            rules.judge(n0, n1)
        try:
            grafted = graft(self.o_parts[name], etree.tostring(n0, encoding="UTF-8"),
                            etree.tostring(n1, encoding="UTF-8"), name, "opc", self.mode,
                            pristine=self.pristine_parts.get(name))
        except SpliceConflict:  # named by the ref of a Word or Hangul block
            texts = ("".join(p.itertext(f"{{{A}}}t")) for p in file.iter(f"{{{A}}}p"))
            raise SpliceConflict(ref, next((text for text in texts if text.strip()), "")) from None
        if grafted.data is self.o_parts[name]:
            return
        written = parse_xml(grafted.data, name)
        rules.kept(file, n0, n1, written, ordered=self.mode == "editor")
        self.check_references(name, file, written, meant)
        self.written[name], self.placed[name] = grafted.data, grafted.placed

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
        silent = [{meaning for rid, meaning in side.items()
                   if meaning[0] not in (_IMAGE, _HYPERLINK) and rid not in {node.get(key) for node, key in references}}
                  for side, references in zip(theirs, used)]
        if self.mode == "editor" and (silent[1] - set(theirs[0].values()) or silent[0] - set(theirs[1].values())):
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
            if data is None or sniffed(data) is None:
                # Never a picture for this check, so it says which: no such part, or no picture.
                parts = {part.lower(): held for part, held in self.n1_parts.items()}
                _check_relationship(_rels_of(name), entry, parts, lambda part: "", [])
                raise ReceivedFileError(say("part added", part=shown(target), why=say("why: not a picture")))
            entry.set("Target", posixpath.relpath(self.picture(target, data), posixpath.dirname(name)))
        else:
            _check_relationship(_rels_of(name), entry, {}, lambda part: "", [])
        entry.set("Id", rid)
        return entry

    def picture(self, name: str, data: bytes) -> str:
        """The part of the written file holding the picture *data*, which the editor calls *name*:
        one that holds these bytes, else a new one, under a name the file does not use."""
        for parts in (self.o_parts, self.added):
            for part, held in parts.items():
                if part.startswith(_MEDIA) and held == data:
                    return part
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
        """The content types with one for each new picture; a type the editor changed is refused."""
        def listed(root):
            return {(kid.tag, (kid.get("Extension") or kid.get("PartName") or "").lower()): kid.get("ContentType", "")
                    for kid in root if isinstance(kid.tag, str)}

        before, after = (listed(parse_xml(parts[CONTENT_TYPES], CONTENT_TYPES))
                         for parts in (self.n0_parts, self.n1_parts))
        if any(after.get(key, kind) != kind for key, kind in before.items()):
            raise ReceivedFileError(say("part changed", part=CONTENT_TYPES))
        if not self.added:
            return
        edit = PartEdit(self.o_parts[CONTENT_TYPES], CONTENT_TYPES)
        mine = listed(edit.root)
        for name, data in self.added.items():
            kind, extension = f"image/{sniffed(data)}", name.rpartition(".")[2].lower()
            had = mine.get((f"{_TYPES}Default", extension))
            if had == kind:
                continue
            if had is None:
                entry = edit.root.makeelement(f"{_TYPES}Default", {"Extension": extension, "ContentType": kind})
                mine[(entry.tag, extension)] = kind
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

        parts = {**self.o_parts, **self.written, **self.added}
        if self.pristine is not None and list(parts.items()) == list(self.pristine_parts.items()):
            return self.pristine
        data = keep_zip_info(self.o, rewrite_package_parts(self.o, self.written)) if self.written else self.o
        if self.added:
            data = _appended(data, self.added, self.o)
        check_written_pptx(data, len(self.slides))
        report = project_byte_splice(data=data, changed_part_names=sorted(self.written), byte_identical=False,
                                     open_safety=None, source=self.o)
        if report.preservation.untouched_part_payloads.changed != 0:
            raise ReceivedFileError(say("untouched changed"))
        return data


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
