"""Write an editor's save, or an agent's batch, into a received file: the three-tree splice of a whole
package.

splice_package(o, n0, n1) takes three versions of the file: o, the file on disk; n0, what the editor
(or html-mcp, in file mode) wrote before the edit; n1, what it wrote after. Each part of o is:

- kept as received when n0 and n1 hold the same bytes for it, or the same canonical XML;
- merged when it is a table the content refers into (Hangul's Contents/header.xml; Word's styles,
  numbering, relationships and content types): registry appends what n1 adds, under ids the file
  has free, and the maps from the editor's ids to the file's are applied to n0 and n1 before the
  graft;
- grafted when it holds content (Hangul's sections; Word's document, headers, footers and notes),
  each with one Rules of its format in editor mode. In file mode all three trees are html-mcp's own
  files, already judged when they were written, so the graft takes no rules: an undo puts back a
  paragraph holding a field, which an editor may not add;
- refused, named, when it is any other part (Word's settings, docProps, fonts, theme; Hangul's
  settings, preview, content.hpf, META-INF) the editor changed canonically or took away: the owner's
  track changes, protection, hyphenation or document title land there, and html-mcp does not write
  them yet. Only a change on EDITOR_HABITS, a change an editor was seen to make on its own, is kept
  out of the file instead, with a note. In file mode a part n1 lacks is kept: an undo of a save that
  added a part (Word's numbering) keeps it, as the merged tables keep the entries and relationships
  a save appended, unused but resolving; but Hangul's lists of tracked changes and their authors go
  back with the marks (registry.merge_changes).

Word's comments and their threads are merged by their ids (registry.merge_comments), and so are the
threads of a Hangul file's memos (registry.merge_memos), whose texts stand in the sections. The
pictures of Word's two editor outputs take the file's names first (name_media), as the editor uses
the name of an image it dropped again. A new
Hangul part is taken only when it is those threads or a picture under BinData/, and
Contents/content.hpf lists it (registry.merge_manifest appends its item). A table change that cannot be written names the
block the edit was made in. Every XML part of each version
is read under the received file's XML budgets (package.MAX_PACKAGE_XML_BYTES and
MAX_PACKAGE_XML_TAGS, counted per version before anything is parsed), so a part of tens of MiB
zipped into tens of KiB is refused at once.

Parts n1 adds (registry.new_parts) are appended after the received entries, in n1's order. Then the
agent's rewrites (operations the editor cannot make: a check box set in the file's own form, a Word
table row deleted) are applied. A written Hangul section must hold every tracked change of the
received one (marks_kept): rhwp drops their marks when it opens a file, so its outputs have none.
It must hold every field, memo, note, bookmark and picture the owner did not take away
(fields_kept), and a written Word part must read as the editor's does (review.kept). Nor may a
Hangul text lose anything else rhwp does not keep (texts_kept). The written file must leave no
reference naming nothing that the received file did not already leave so, must give every
relationship a written element names the target the editor meant, and must pass check_written and
python-hwpx's mutation report that every untouched part kept its payload. A save that changes nothing returns o itself; one whose every part
is the pristine file's (typing a word and undoing it) returns the pristine bytes unchecked, the one
write not checked: they are the received file, which Hangul or Word opened.

The editor keeps its own ids between saves: *known* is what the previous save of the same editor
session returned as Spliced.maps, and the maps returned include it.
"""
from __future__ import annotations

import io
import posixpath
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Literal
from urllib.parse import unquote

from html_mcp_web.received import package as limits
from html_mcp_web.received.package import Package, ReceivedFileError, parse_xml, shown, sniff
from html_mcp_web.received.wording import say, thing

if TYPE_CHECKING:
    from lxml import etree

    from html_mcp_web.received.graft import Placed
    from html_mcp_web.received.registry import Maps
    from html_mcp_web.received.splice import PartEdit

_HEADER = "Contents/header.xml"
_SECTION = "Contents/section0.xml"
_MANIFEST = "Contents/content.hpf"
_MEMO_THREADS = "Contents/memoExtended.xml"
_CONTENT_TYPES = "[Content_Types].xml"
_WORD_TABLES = ("word/styles.xml", "word/numbering.xml")
_WORD_COMMENTS = ("word/comments.xml", "word/commentsExtended.xml")
#: Word's content parts by the end of their content type.
_WORD_CONTENT = (".main+xml", ".header+xml", ".footer+xml", ".footnotes+xml", ".endnotes+xml")
_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_ON = ("1", "true", "on")
_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
_HP_P, _HP_RUN, _HP_T = (f"{{{_HP}}}{name}" for name in ("p", "run", "t"))
#: What fields_kept counts: a field's begin and end (a memo is one), notes, bookmarks and pictures.
_FIELDS = tuple(f"{{{_HP}}}{name}" for name in ("fieldBegin", "fieldEnd", "footNote", "endNote", "bookmark", "pic"))
#: The marks of a Hangul tracked change: what it does, and whether the mark opens it.
_MARKS = {f"{{{_HP}}}{kind}{end}": (kind, end == "Begin") for kind in ("insert", "delete") for end in ("Begin", "End")}


#: The changes an editor makes on its own to a part the splice neither grafts nor merges, by part
#: name: each a test of (n0's bytes, n1's bytes), true for the habit, with the save that showed it.
#: Such a change is kept out of the file; any other refuses the save. Empty: no real save of the
#: samples changed such a part between n0 and n1 (Task 4: rhwp 0.9.2 one word, seven edits, italic,
#: Enter and a check box, with and without Preview/PrvImage.png in the file; eigenpal 2.46.0 one
#: word, cell, bold, row deleted, check box, new paragraph, track changes on). The owner's own
#: changes do land there: eigenpal's setDocumentProperties changes docProps/core.xml, and
#: setHyphenationSettings adds word/settings.xml.
EDITOR_HABITS: dict[str, Callable[[bytes, bytes], bool]] = {}
_XML_NAMES = (".xml", ".rels", ".hpf", ".rdf")


def _reference(name: str, fmt: str) -> bool:
    if fmt == "hwpx":
        return name in (_HEADER, _MANIFEST, _MEMO_THREADS)
    return name == _CONTENT_TYPES or name in (*_WORD_TABLES, *_WORD_COMMENTS) or name.lower().endswith(".rels")


@dataclass(frozen=True)
class Rewrite:
    """An agent operation the editor cannot make, applied to the file after the graft: a check box
    named *name* set to *checked* (the content control's alias or tag, or the legacy field's name,
    in Word; the caption or name in Hangul), or row *row* of the body's table *table* deleted, Word
    only. Tables and rows are counted from 0 as eigenpal counts them: the body's tables in order,
    one inside a content control included and one nested in a cell not; a table's own rows, one
    inside a content control not. *text* is the row's text (its w:t text joined, in order), which
    must match, so a row counted otherwise is refused rather than deleted."""

    kind: Literal["checkbox", "delete_row"]
    name: str | None = None
    table: int | None = None
    row: int | None = None
    checked: bool | None = None
    text: str | None = None


@dataclass
class Spliced:
    """The file's bytes; the received parts rewritten and the parts added, by name; what each grafted
    part had written, by part; one line saying what changed; and the maps from the editor's ids to
    the file's, for the next save of the same editor session."""

    data: bytes
    parts: list[str]
    added: list[str]
    placed: dict[str, list[Placed]]
    notes: list[str]
    maps: Maps = field(default_factory=dict)


def splice_package(o: bytes, n0: bytes, n1: bytes, *, mode: Literal["editor", "agent", "decision", "file"],
                   pristine: bytes | None = None, rewrites: list[Rewrite] = [],
                   known: Maps | None = None, since: list[tuple[str, Any]] | None = None,
                   earlier: list[Any] | None = None) -> Spliced:
    """*o* with the change from *n0* to *n1* and the *rewrites* written in, as the module says: what the
    owner did in the editor, an agent's edit, which may not take a tracked change of a Word file away, the
    owner's decision on such changes, or, in mode "file", one version of the file put on another. A
    ReceivedFileError (a graft.SpliceConflict in file mode) names what could not be written, and
    nothing is. *since* and *earlier* are for a PowerPoint file (pptx_save.splice_pptx)."""
    if mode not in ("editor", "agent", "decision", "file"):
        raise ValueError(f"no splice mode {mode!r}")
    maps: Maps = {kind: dict(ids) for kind, ids in (known or {}).items() if ids}
    if n0 == n1 and not rewrites:
        return Spliced(o, [], [], {}, [_NOTHING], maps)
    if sniff(o) == "pptx":
        from html_mcp_web.received.pptx_save import splice_pptx

        if rewrites:
            raise ValueError("a PowerPoint file takes no rewrites")
        # An agent's edit and the owner's decision are the editor's output too.
        return splice_pptx(o, n0, n1, mode="file" if mode == "file" else "editor", pristine=pristine,
                           known=known, since=since, earlier=earlier)
    work = _Save(o, n0, n1, mode, pristine)
    return work.run(list(rewrites), maps)


_NOTHING = "nothing changed: the file is kept as it was"


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


class _Save:
    def __init__(self, o: bytes, n0: bytes, n1: bytes, mode: str, pristine: bytes | None):
        # An agent's edit and the owner's decision are the editor's output too.
        self.o, self.mode, self.pristine = o, "file" if mode == "file" else "editor", pristine
        self.by_agent, self.decision = mode == "agent", mode == "decision"
        self.pristine_file = Package.open(pristine) if pristine is not None else None
        file = Package.open(o)
        self.fmt, self.main = file.format, file.main
        self.o_parts = _parts(file, "the file")
        self.n0_parts, self.n1_parts = (_parts(_editor_output(data, which), f"the editor's output {which} the edit",
                                               self.fmt) for data, which in ((n0, "before"), (n1, "after")))
        self.content = self.content_parts(file)
        self.written: dict[str, bytes] = {}
        self.placed: dict[str, list[Placed]] = {}
        self.refs: dict[str, dict[str, set[str]]] = {}
        self.notes: list[str] = []
        self.swapped: list[str] = []  # the parts in which a picture was given another image
        self.gone: list[str] = []  # the review marks that went with what was deleted (review.went_along)

    def content_parts(self, file: Package) -> list[str]:
        """The parts the graft writes, in the file's order: Hangul's sections; Word's main
        document, headers, footers, footnotes and endnotes, by their content types."""
        if self.fmt == "hwpx":
            return list(file.sections)
        names = {name.lower(): name for name in file.names}
        found = {file.main}
        for item in file.xml(_CONTENT_TYPES):
            kind = item.get("ContentType", "")
            name = names.get((item.get("PartName") or "").lstrip("/").lower())
            if (item.tag == f"{{{_TYPES}}}Override" and name is not None and "wordprocessingml" in kind
                    and kind.endswith(_WORD_CONTENT)):
                found.add(name)
        return [name for name in file.names if name in found]

    def run(self, rewrites: list[Rewrite], maps: Maps) -> Spliced:
        from html_mcp_web.received.registry import new_parts

        names = maps.pop("media", {})
        if self.fmt == "docx":
            names = self.name_media(names)
        elif self.mode == "editor":
            self.n0_parts, self.n1_parts = self.name_pictures()
        kept = self.sort_parts()
        added = new_parts(list(self.o_parts), list(self.n0_parts), self.n1_parts, self.fmt)
        maps = self.merge(maps, added)
        for name in self.content:
            self.graft(name, maps)
        if self.fmt == "hwpx":
            self.merge_memos(added)
        self.pictures_lead(added)
        done = self.rewrite(rewrites)
        if names:
            maps["media"] = names
        self.written = {name: data for name, data in self.written.items() if data != self.o_parts[name]}
        for name in self.written if self.fmt == "hwpx" else ():
            if name in self.content:
                undone = (self.n0_parts[name], self.n1_parts[name]) if self.mode == "file" else None
                marks_kept(self.o_parts[name], self.written[name], name, undone)
                fields_kept(self.o_parts[name], self.written[name], self.n0_parts.get(name),
                            self.n1_parts.get(name), name)
                texts_kept(self.o_parts[name], self.written[name], self.n0_parts.get(name),
                           self.n1_parts.get(name), name)
        if self.by_agent and self.fmt == "docx":
            from html_mcp_web.received.review import undecided

            for name in self.written:
                if name in self.content:
                    undecided(self.o_parts[name], self.written[name], name)
        if self.gone:
            from html_mcp_web.received.review import note

            self.notes.append(note(self.gone))
        if self.swapped:
            self.notes.append(say("picture replaced"))
        if kept:
            self.notes.append(f"{_listed(kept)} {'is' if len(kept) == 1 else 'are'} kept as received: the editor "
                              f"changes {'it' if len(kept) == 1 else 'them'} on its own")
        if not self.written and not added:
            return Spliced(self.o, [], [], {}, [_NOTHING, *self.notes], maps)
        self.check_references(maps, added)
        parts = sorted(self.written)
        lines = [f"{_listed(parts)} rewritten" if parts else "",
                 f"{_listed(list(added))} added" if added else ""]
        self.notes.insert(0, ", ".join(line for line in lines if line) + ", every other part kept as received"
                          + "".join(f"; {line}" for line in done))
        data = self.package(added)
        placed = {name: self.placed[name] for name in parts if self.placed.get(name)}
        return Spliced(data, parts, list(added), placed, self.notes, maps)

    # The parts

    def name_media(self, known: dict[str, str]) -> dict[str, str]:
        """Give the pictures of the editor's two outputs the file's names, and return those of n1's that
        differ, the editor's name to the file's. The editor frees the name of an image it drops and
        uses it for the next one, while the file still holds the old image under it: a new image whose
        name is taken is the file's part with the same bytes, else goes under the next free name.
        *known* are the names the save before gave."""
        from html_mcp_web.received.registry import rename_media

        def media(parts):
            return {name: data for name, data in parts.items() if name.startswith("word/media/")}

        theirs, mine = media(self.n1_parts), media(self.o_parts)
        before = {name: known.get(name, name) for name in media(self.n0_parts)}
        taken = {name.lower() for name in (*self.o_parts, *self.n1_parts, *before.values())}
        after, held = {}, []
        for name, data in theirs.items():
            stem, _, ending = name.rpartition(".")
            if self.n0_parts.get(name) == data:
                after[name] = before[name]
                continue
            free = name not in before and name.lower() not in {other.lower() for other in mine}
            same = [other for other in mine if mine[other] == data and other.rpartition(".")[2] == ending]
            if free:
                after[name] = name
            elif same:
                after[name] = name if name in same else same[0]
                held.append(after[name])
            else:
                stem, number = stem.rstrip("0123456789"), 1
                while f"{stem}{number}.{ending}".lower() in taken:
                    number += 1
                after[name] = f"{stem}{number}.{ending}"
            taken.add(after[name].lower())
        self.n0_parts, self.n1_parts = rename_media(self.n0_parts, before), rename_media(self.n1_parts, after)
        for name in held:  # the file's own part, not one to add
            self.n0_parts.setdefault(name, mine[name])
        return {name: value for name, value in after.items() if name != value}

    def name_pictures(self) -> list[dict[str, bytes]]:
        """The Hangul editor's two outputs with the file's names for their pictures (registry.name_pictures),
        also where the text and the tables show one."""
        from lxml import etree

        from html_mcp_web.received.graft import too_large
        from html_mcp_web.received.registry import name_pictures

        out = []
        for parts, ids in name_pictures(self.o_parts, self.n0_parts, self.n1_parts):
            for name in [name for name, data in parts.items() if ids and b"binaryItemIDRef" in data]:
                too_large(name, parts[name])  # before anything parses it
                root = parse_xml(parts[name], name)
                for element in root.iter(etree.Element):
                    if element.get("binaryItemIDRef") in ids:
                        element.set("binaryItemIDRef", ids[element.get("binaryItemIDRef")])
                parts[name] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            out.append(parts)
        return out

    def pictures_lead(self, added: dict[str, bytes]) -> None:
        """Refuse a part with a swapped picture unless its pictures show, in order, the images n1's
        do, where the file's showed n0's."""
        for name in self.swapped:
            parts = {**self.o_parts, **added, **self.written}
            was, before, now, after = (self.images(side, name) for side in (
                self.o_parts, self.n0_parts, parts, self.n1_parts))
            if was == before and now != after:
                raise ReceivedFileError(say("picture differs", part=shown(name)))

    def images(self, parts: dict[str, bytes], name: str) -> list[bytes | None]:
        """The image each picture of the content part *name* of *parts* leads to, in order."""
        links = self.links(parts, name)
        return [parts.get(links.get(blip.get(f"{{{_R}}}embed")) or "") for blip in
                parse_xml(parts[name], name).iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip")]

    @staticmethod
    def links(parts: dict[str, bytes], name: str) -> dict[str, str | None]:
        """The part each relationship of the Word part *name* leads to, by its id; None outside the package."""
        folder, _, base = name.rpartition("/")
        rels = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
        out: dict[str, str | None] = {}
        for entry in parse_xml(parts[rels], rels) if rels in parts else ():
            path = unquote(entry.get("Target", ""))
            out[entry.get("Id")] = None if entry.get("TargetMode") == "External" else posixpath.normpath(
                path[1:] if path.startswith("/") else posixpath.join(folder, path))
        return out

    def sort_parts(self) -> list[str]:
        """Refuse a part of the file the editor took away (in editor mode), or changed when html-mcp
        neither grafts nor merges it, and one the editor has but the file has not that it changed;
        give the parts whose change is an editor's habit, kept as received."""
        kept = []
        for name in self.o_parts:
            before, after = self.n0_parts.get(name), self.n1_parts.get(name)
            if before == after or before is None:
                continue  # unchanged, or not the editor's (one n1 adds under the file's name: new_parts)
            if after is None:
                if self.mode == "file" or name in self.dropped_pictures() \
                        or name in (*_WORD_COMMENTS, _MEMO_THREADS):
                    # a part the save being undone added: its relationships stay, so it does too; a
                    # picture the editor dropped with the picture deleted: its item (Hangul) or its
                    # relationship (Word) stays, so it does too;
                    # the comments' parts and the memos' threads, which the editor drops with the last
                    # comment or answer, stay empty
                    continue
                raise ReceivedFileError(say("part taken", part=shown(name)))
            if name in self.content or _reference(name, self.fmt) or self.same(name, before, after):
                continue
            if self.habit(name, before, after):
                kept.append(name)
                continue
            raise ReceivedFileError(say("part changed", part=shown(name)))
        for name, before in self.n0_parts.items():
            after = self.n1_parts.get(name)
            if (name not in self.o_parts and after is not None and before != after
                    and not _reference(name, self.fmt) and not self.same(name, before, after)
                    and not self.habit(name, before, after)):
                raise ReceivedFileError(say("part not in file", part=shown(name)))
        return sorted(kept)

    @staticmethod
    def habit(name: str, before: bytes, after: bytes) -> bool:
        test = EDITOR_HABITS.get(name)
        return test is not None and test(before, after)

    def same(self, name: str, a: bytes, b: bytes) -> bool:
        """Whether a reader cannot tell the part's two versions apart: canonical XML, else bytes."""
        from html_mcp_web.received.canon import canonical, fmt_of

        if not name.lower().endswith(_XML_NAMES):
            return a == b
        try:
            kind = fmt_of(name, self.fmt)
            return canonical(parse_xml(a, name), kind) == canonical(parse_xml(b, name), kind)
        except ReceivedFileError:
            return a == b

    def merge(self, maps: Maps, added: dict[str, bytes]) -> Maps:
        """The reference tables merged; the maps from the editor's ids to the file's. A change to
        a table that cannot be written is refused naming the block the edit was made in."""
        from html_mcp_web.received.registry import (TableRefused, merge_changes, merge_comments, merge_docx_tables,
                                                    merge_header, merge_manifest)

        try:
            if self.fmt == "hwpx":
                if all(_HEADER in parts for parts in (self.o_parts, self.n0_parts, self.n1_parts)):
                    header, before = self.o_parts[_HEADER], self.n0_parts[_HEADER]
                    if self.mode == "file":
                        header, before = merge_changes(header, before, self.n1_parts[_HEADER])
                    header, maps = merge_header(header, before, self.n1_parts[_HEADER], maps, self.mode)
                    if header is not self.o_parts[_HEADER]:
                        self.written[_HEADER] = self.as_received(_HEADER, header)
                if all(_MANIFEST in parts for parts in (self.o_parts, self.n0_parts, self.n1_parts)):
                    manifest = merge_manifest(self.o_parts[_MANIFEST], self.n0_parts[_MANIFEST],
                                              self.n1_parts[_MANIFEST], added, self.dropped_pictures())
                    if manifest is not self.o_parts[_MANIFEST]:
                        self.written[_MANIFEST] = manifest
                elif added:
                    raise ReceivedFileError(say("part added", part=shown(next(iter(added))), why=say("why: unlisted")))
                return maps
            changed, maps = merge_docx_tables(self.o_parts, self.n0_parts, self.n1_parts, maps)
        except TableRefused as error:
            where = self.first_changed_block()
            if where is None:
                raise
            raise ReceivedFileError(say("table changed", where=where, what=error.what, part=shown(error.part))) \
                from None
        self.written.update(changed)
        comments = merge_comments({**self.o_parts, **changed}, self.n0_parts, self.n1_parts, self.mode)
        for name, data in comments.items():
            (added if name in added else self.written)[name] = self.as_received(name, data)
        return maps

    def as_received(self, name: str, data: bytes) -> bytes:
        """*data*, or the pristine file's bytes of the part when a reader cannot tell the two apart."""
        pristine = self.pristine_part(name)
        return pristine if pristine is not None and self.same(name, pristine, data) else data

    def first_changed_block(self) -> str | None:
        """The first top-level block of the content parts that the editor's two outputs differ in,
        named by its ref and text as the file has it, or None when none differs."""
        import difflib

        from html_mcp_web.received.canon import canonical
        from html_mcp_web.received.graft import too_large

        for name in self.content:
            before, after, mine = self.n0_parts.get(name), self.n1_parts.get(name), self.o_parts[name]
            if before is None or after is None or before == after:
                continue
            too_large(name, mine, before, after)  # before anything parses them
            bodies = []
            for data in (before, after, mine):
                root = parse_xml(data, name)
                body = root.find(f"{{{_W}}}body") if self.fmt == "docx" else root
                bodies.append([kid for kid in body if isinstance(kid.tag, str)] if body is not None else [])
            keys = [[canonical(kid, self.fmt) for kid in kids] for kids in bodies[:2]]
            for op, i1, i2, _, _ in difflib.SequenceMatcher(None, *keys, autojunk=False).get_opcodes():
                if op == "equal":
                    continue
                index = min(i1, len(bodies[2]) - 1)
                if index < 0:
                    break
                return _named(bodies[2][index], index, None if name == self.main else name)
        return None

    def graft(self, name: str, maps: Maps) -> None:
        from html_mcp_web.received import review
        from html_mcp_web.received.graft import graft, too_large
        from html_mcp_web.received.rules import DocxRules, HwpxRules

        before, after = self.n0_parts.get(name), self.n1_parts.get(name)
        if before is None or after is None or before == after:
            return
        part_maps = {**maps, "rId": maps.get(f"rId:{name}", {})} if self.fmt == "docx" else maps
        if any(part_maps.values()):
            too_large(name, self.o_parts[name], before, after)  # before the remap parses them
            before, after = (self.remapped(data, name, part_maps) for data in (before, after))
        rules = None if self.mode == "file" else DocxRules() if self.fmt == "docx" else HwpxRules()
        if rules is not None:
            rules.media = self.media(name, part_maps)
        grafted = graft(self.o_parts[name], before, after, name, self.fmt, self.mode,
                        pristine=self.pristine_part(name), rules=rules)
        if rules is not None and rules.swaps:
            self.swapped.append(name)
        if grafted.data is not self.o_parts[name]:
            self.written[name] = grafted.data
            self.placed[name] = grafted.placed
            self.refs[name] = grafted.new_refs
            if self.fmt == "docx":
                review.kept(self.o_parts[name], grafted.data, before, after, name)
                if self.mode == "editor" and grafted.edited:
                    was = grafted.edited[0][0].getroottree().getroot()
                    self.gone += review.went_along(grafted.edited, was, parse_xml(after, name), self.comments(), self.decision)

    def comments(self) -> dict[str, tuple[str, str]]:
        """The author and text of each comment the editor had before the edit, by its id."""
        name = _WORD_COMMENTS[0]
        parts = self.n0_parts if name in self.n0_parts else self.o_parts
        if name not in parts:
            return {}
        return {entry.get(f"{{{_W}}}id", ""): (entry.get(f"{{{_W}}}author", ""),
                                               "".join(entry.itertext(f"{{{_W}}}t")))
                for entry in parse_xml(parts[name], name).iter(f"{{{_W}}}comment")}

    def merge_memos(self, added: dict[str, bytes]) -> None:
        """The threads of a Hangul file's memos, after its sections are written."""
        from html_mcp_web.received.registry import merge_memos

        mine = self.o_parts.get(_MEMO_THREADS)
        if mine is None or not any(name in self.written for name in self.content) \
                and self.n0_parts.get(_MEMO_THREADS) == self.n1_parts.get(_MEMO_THREADS):
            return
        had, has = (set().union(*(memo_ids(parse_xml(parts[name], name)) for name in self.content))
                    for parts in (self.o_parts, {**self.o_parts, **self.written}))
        self.written[_MEMO_THREADS] = self.as_received(_MEMO_THREADS, merge_memos(
            mine, self.n0_parts.get(_MEMO_THREADS), self.n1_parts.get(_MEMO_THREADS), had, has))

    def dropped_pictures(self) -> frozenset[str]:
        """The picture parts, and the memos' threads, the editor's output had before the edit and not after."""
        folder = ("BinData/", _MEMO_THREADS) if self.fmt == "hwpx" else "word/media/"
        return frozenset(name for name in self.n0_parts if name.startswith(folder) and name not in self.n1_parts)

    def media(self, name: str, maps: Maps):
        """What a picture of the content part *name* shows, for the rules (Rules.media): the
        sha256 of the bytes its own link names through its own side's package, o through the
        file's relationships and n0 through the editor's (n0's ids, which the maps rewrote to the
        file's, taken back first), or None for a picture linked from outside or to nothing."""
        import hashlib

        from html_mcp_web.received.hwpx_import import HC
        from html_mcp_web.received.registry import HWPX_CONTENT

        sides = {"o": self.o_parts, "n0": self.n0_parts}
        editor_ids = {value: key for key, value in maps.get("rId", {}).items()}
        found: dict[tuple, dict] = {}

        def listed(side: str) -> dict:
            """Each target of the side's links of this part (Word) or items (Hangul): id to the
            part's name, None when it is outside the package."""
            if side in found:
                return found[side]
            parts, out = sides[side], {}
            if self.fmt == "docx":
                out = self.links(parts, name)
            elif HWPX_CONTENT in parts:
                for item in parse_xml(parts[HWPX_CONTENT], HWPX_CONTENT).iter("{http://www.idpf.org/2007/opf/}item"):
                    out[item.get("id")] = item.get("href") if item.get("isEmbeded", "1") == "1" else None
            found[side] = out
            return out

        def shows(side: str, element) -> str | None:
            if self.fmt == "docx":
                blips = list(element.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip"))
                link = blips[0].get(f"{{{_R}}}embed") if len(blips) == 1 else None
                if side == "n0":
                    link = editor_ids.get(link, link)
            else:
                images = element.findall(f"{{{HC}}}img")
                link = images[0].get("binaryItemIDRef") if len(images) == 1 else None
            target = listed(side).get(link)
            data = sides[side].get(target) if target is not None else None
            return hashlib.sha256(data).hexdigest() if data is not None else None
        return shows

    def remapped(self, data: bytes, name: str, maps: Maps) -> bytes:
        from lxml import etree

        from html_mcp_web.received.registry import remap

        root = parse_xml(data, name)
        remap(root, maps, self.fmt)
        return etree.tostring(root, encoding="UTF-8")

    def pristine_part(self, name: str) -> bytes | None:
        file = self.pristine_file
        return file.read(name) if file is not None and name in file.names else None

    # The agent's rewrites

    def rewrite(self, rewrites: list[Rewrite]) -> list[str]:
        """Apply *rewrites* to the grafted file; what they did, for the notes (a box set more than
        once by its last state)."""
        if not rewrites:
            return []
        edits: dict[str, PartEdit] = {}
        touched: set[str] = set()
        done: dict[tuple, str] = {}
        for rewrite in rewrites:
            _well_formed(rewrite)
            if rewrite.kind == "checkbox":
                part, changed = self.set_box(edits, rewrite.name, rewrite.checked)
                if changed:
                    touched.add(part)
                    state = "checked" if rewrite.checked else "unchecked"
                    done[("box", rewrite.name)] = f"check box {rewrite.name} {state}"
            elif rewrite.kind == "delete_row":
                touched.add(self.delete_row(edits, rewrite))
                done[("row", len(done))] = f"row {rewrite.row} of table {rewrite.table} deleted"
        for name in touched:
            self.written[name] = edits[name].to_bytes()
        return list(done.values())

    def edit(self, edits: dict[str, PartEdit], name: str) -> PartEdit:
        from html_mcp_web.received.splice import PartEdit

        if name not in edits:
            edits[name] = PartEdit(self.written.get(name, self.o_parts[name]), name)
        return edits[name]

    def set_box(self, edits: dict[str, PartEdit], name: str, checked: bool) -> tuple[str, bool]:
        """Set the one check box called *name* to *checked*: the part it is in, and whether it
        changed (not when it already was)."""
        found = [(part, box) for part in self.content for box in self.boxes(self.edit(edits, part).root, name)]
        if len(found) != 1:
            why = "no check box" if not found else f"{len(found)} check boxes"
            raise ReceivedFileError(f"the file has {why} named {shown(name)!r}; nothing was saved")
        part, box = found[0]
        edit = edits[part]
        if self.fmt == "hwpx":
            value = "CHECKED" if checked else "UNCHECKED"
            if box.get("value") == value:
                return part, False
            box.set("value", value)
            edit.retagged(box)
            return part, True
        from html_mcp_web.received.docx_patch import write_docx_checkbox

        if _word_box_state(box) == checked:
            return part, False
        write_docx_checkbox(edit, box, checked)
        return part, True

    def boxes(self, root: etree._Element, name: str) -> list[etree._Element]:
        """The check boxes under *root* called *name*: a Hangul hp:checkBtn by caption or name; a
        Word check box content control (its w:sdt) by alias or tag, or a legacy one (its
        w:checkBox) by its field's name."""
        if self.fmt == "hwpx":
            from html_mcp_web.received.hwpx_import import HP

            return [box for box in root.iter(f"{{{HP}}}checkBtn") if name in (box.get("caption"), box.get("name"))]
        from html_mcp_web.received.docx_import import W, W14

        found = []
        for sdt in root.iter(f"{{{W}}}sdt"):
            properties = sdt.find(f"{{{W}}}sdtPr")
            if properties is None or properties.find(f"{{{W14}}}checkbox") is None:
                continue
            names = [setting.get(f"{{{W}}}val") for setting in (properties.find(f"{{{W}}}alias"),
                                                                 properties.find(f"{{{W}}}tag")) if setting is not None]
            if name in names:
                found.append(sdt)
        for box in root.iter(f"{{{W}}}checkBox"):
            label = box.getparent().find(f"{{{W}}}name") if box.getparent() is not None else None
            if label is not None and label.get(f"{{{W}}}val") == name:
                found.append(box)
        return found

    def delete_row(self, edits: dict[str, PartEdit], rewrite: Rewrite) -> str:
        """Delete row *rewrite.row* of the body's table *rewrite.table*, judged as the editor-mode
        rules judge a deleted row; the part it is in."""
        if self.fmt == "hwpx":
            raise ReceivedFileError("a Hangul table row is deleted by the editor, not rewritten by html-mcp; "
                                    "nothing was saved")
        from lxml import etree

        from html_mcp_web.received import review
        from html_mcp_web.received.docx_import import W
        from html_mcp_web.received.registry import without_comments
        from html_mcp_web.received.rules import DocxRules

        name = self.main
        edit = self.edit(edits, name)
        body = edit.root.find(f"{{{W}}}body")
        tbl, tr = f"{{{W}}}tbl", f"{{{W}}}tr"
        # The body's tables in order, through content controls and other wrappers, not into a cell.
        tables = [found for found in body.iter(tbl) if not any(above.tag == tbl for above in found.iterancestors())] \
            if body is not None else []
        table, index = rewrite.table, rewrite.row
        rows = [kid for kid in tables[table] if kid.tag == tr] if 0 <= table < len(tables) else []
        if not 0 <= index < len(rows):
            raise ReceivedFileError(f"the file has no row {index} in table {table}; nothing was saved")
        row = rows[index]
        text = "".join(found.text or "" for found in row.iter(f"{{{W}}}t"))
        if text != rewrite.text:
            raise ReceivedFileError(f"row {index} of table {table} reads '{shown(text[:40])}', not "
                                    f"'{shown(rewrite.text[:40])}'; nothing was saved")
        where = f"row {index} of table {table} ('{shown(text[:40])}')"
        if len(rows) == 1:
            raise ReceivedFileError(f"{where} is the table's only row, which html-mcp does not delete; "
                                    "nothing was saved")
        if any(merge.get(f"{{{W}}}val") == "restart" for merge in row.iter(f"{{{W}}}vMerge")):
            raise ReceivedFileError(f"{where} starts a merged cell, which html-mcp cannot delete yet; "
                                    "nothing was saved")
        rules = DocxRules()
        if rules.decide(row, row, None, name) != "copy":
            raise ReceivedFileError(f"{where}: deleting it would take {rules.what(row, row, None)} with it, which "
                                    "html-mcp cannot write into the file yet; nothing was saved")
        half = review.halves(row)
        if half is not None:
            raise ReceivedFileError(f"{where} holds one end of {half} whose other end is outside it, which html-mcp "
                                    "does not cut; nothing was saved")
        self.gone += review.went_along([(row, None)], edit.root, etree.Element("none"), self.comments())
        commented = {mark.get(f"{{{W}}}id") for mark in row.iter(f"{{{W}}}commentReference")}
        edit.remove(row)
        if commented:
            self.written.update(without_comments({**self.o_parts, **self.written}, commented))
        return name

    # The checks and the package

    def check_references(self, maps: Maps, added: dict[str, bytes]) -> None:
        """Refuse a written reference that names nothing, unless the received file already left it
        so, and a written Word relationship id whose target is not the one the editor meant."""
        from html_mcp_web.received.registry import unresolved

        out = {**self.o_parts, **self.written, **added}
        names = [name for name in self.written if name in self.content]

        def subset(parts: dict[str, bytes]) -> dict[str, bytes]:
            # The written content, the tables, the main document (a hyperlink names its bookmarks)
            # and in Hangul the pictures (a picture names its image's item in content.hpf).
            return {name: parts[name] for name in parts
                    if name in names or (_reference(name, self.fmt) and name != _CONTENT_TYPES)
                    or name == self.main or name.startswith("BinData/")}

        had = set(unresolved(subset(self.o_parts), self.fmt))
        if self.mode == "file":  # what is put back may name what the received file has not either
            had |= set(unresolved(subset(self.n1_parts), self.fmt))
        # A hyperlink's bookmark is checked where the save wrote the link: one the owner deleted
        # leaves the file's own links to it as Word does.
        anchors = {f"{name} w:anchor={value}" for name, refs in self.refs.items() for value in refs.get("w:anchor", ())}
        dangling = [reference for reference in unresolved(subset(out), self.fmt) if reference not in had
                    and (" w:anchor=" not in reference or reference in anchors)]
        if dangling:
            raise ReceivedFileError(say("dangling", references=_listed([shown(item) for item in dangling[:5]])))
        if self.fmt != "docx":
            return
        for name, refs in self.refs.items():
            ids = refs.get("r:id", set()) | refs.get("r:embed", set())
            if not ids:
                continue
            folder, _, base = name.rpartition("/")
            rels = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
            mine, theirs = _relationships(out.get(rels), rels), _relationships(self.n1_parts.get(rels), rels)
            editor = {value: key for key, value in maps.get(f"rId:{name}", {}).items()}
            for rid in sorted(ids):
                meant = theirs.get(editor.get(rid, rid))
                if rid in mine and mine[rid] != meant:
                    raise ReceivedFileError(say("renumbered", part=shown(rels), id=rid, mine=shown(mine[rid][1], 80),
                                                theirs=shown(meant[1], 80) if meant else "nothing"))

    def package(self, added: dict[str, bytes]) -> bytes:
        """The written file: the received package with the written parts replaced and the new
        ones appended, checked; the pristine bytes when every part is the pristine file's."""
        from hwpx.mutation_report import project_byte_splice
        from hwpx.patch import rewrite_package_parts

        from html_mcp_web.received.export import keep_zip_info

        if self.pristine_file is not None:
            pristine = _parts(self.pristine_file, "the received file")
            if list(pristine) == [*self.o_parts, *added] and all(
                    pristine[name] == self.written.get(name, added.get(name, self.o_parts.get(name)))
                    for name in pristine):
                return self.pristine
        data = keep_zip_info(self.o, rewrite_package_parts(self.o, self.written)) if self.written else self.o
        if added:
            data = _appended(data, added, self.o)
        check_written(data, self.o, self.fmt)
        report = project_byte_splice(data=data, changed_part_names=sorted(self.written), byte_identical=False,
                                     open_safety=None, source=self.o)
        if report.preservation.untouched_part_payloads.changed != 0:
            raise ReceivedFileError(say("untouched changed"))
        return data


def _named(block: etree._Element, index: int, part: str | None) -> str:
    """The top-level *block*, the *index*th of its part, as a message names it: its ref, after the
    *part* when that is not the main one, and its text."""
    from html_mcp_web.received.graft import block_text

    table = block.tag in (f"{{{_W}}}tbl",) or any(kid.tag.endswith("}tbl") for run in block
                                                   for kid in run if isinstance(kid.tag, str))
    ref = f"{'t' if table else 'b'}{index}"
    if part is not None:
        ref = f"{shown(part)} {ref}"
    return say("block", ref=ref, text=shown(block_text(block)[:40]))


def tracked_changes(section: etree._Element) -> list[tuple[tuple, etree._Element]]:
    """The tracked changes of a Hangul section in their order, each as (what it does, its TcId, what
    stands between its two marks) with its first mark. Between them count the text, the start of a
    paragraph, and by its tag whatever else a run or a text holds: not the runs, which a save may
    split, nor the line caches, which it drops. What stands in a change inside another counts for
    the inner one alone, so the work is linear. A mark without its other half has None between."""
    from lxml import etree

    found: list[tuple[list, etree._Element]] = []  # each change as [what, TcId, what is between, whether it ended]
    opened: dict[tuple, list[list]] = {}
    inner: list[list] = []  # the changes open here, the last opened last

    def between(piece: str) -> None:
        while inner and inner[-1][3]:
            inner.pop()
        if inner:
            inner[-1][2].append(piece)

    for event, element in etree.iterwalk(section, events=("start", "end")):
        above = element.getparent()
        if event == "end":
            if above is not None and above.tag == _HP_T:
                between(element.tail or "")
        elif element.tag in _MARKS:
            kind, opens = _MARKS[element.tag]
            same = opened.setdefault((kind, element.get("TcId"), element.get("Id")), [])
            if not opens and same:
                same.pop()[3] = True
                continue
            change = [kind, element.get("TcId"), [], False]
            found.append((change, element))
            if opens:
                same.append(change)
                inner.append(change)
        elif element.tag == _HP_T:
            between(element.text or "")
        elif element.tag == _HP_P or above is not None and above.tag in (_HP_RUN, _HP_T):
            between(f"<{element.tag}>")
    return [((kind, change, "".join(pieces) if ended else None), mark) for (kind, change, pieces, ended), mark in found]


def marks_kept(o: bytes, written: bytes, part: str, undone: tuple[bytes, bytes] | None = None) -> None:
    """Refuse the Hangul section *written* unless it holds every tracked change of the received *o*,
    as often as *o* does and with the same words. Words typed between two marks are refused too:
    they would be struck out, or taken for the other author's. In file mode a change the first of
    *undone* (n0 and n1) has and the second has not may go: the batch that made it is taken back."""
    changes = tracked_changes(parse_xml(o, part))
    if not changes:
        return

    def count(section: etree._Element) -> Counter:
        return Counter(key for key, _ in tracked_changes(section))

    after = parse_xml(written, part)
    lost = Counter(key for key, _ in changes) - count(after)
    if lost and undone is not None:
        before, since = (count(parse_xml(data, part)) for data in undone)
        lost -= before - since
    if lost:
        where = _lost_from([mark for key, mark in changes if key in lost], after, part)
        raise ReceivedFileError(say("tracked change lost", where=where))


def texts_kept(o: bytes, written: bytes, n0: bytes | None, n1: bytes | None, part: str) -> None:
    """Refuse the Hangul section *written* when a text lost an element the owner did not delete: one
    of the received *o* the editor's output had not before the edit either (rhwp drops hp:hyphen).
    Counted by tag; the marks of tracked changes are marks_kept's."""
    def inside(section: etree._Element) -> list[etree._Element]:
        return [kid for text in section.iter(_HP_T) for kid in text if isinstance(kid.tag, str) and kid.tag not in _MARKS]

    def count(data: bytes | None) -> Counter:
        return Counter(kid.tag for kid in inside(parse_xml(data, part))) if data is not None else Counter()

    held = inside(parse_xml(o, part))
    lost = Counter(kid.tag for kid in held) - count(written)
    if lost:
        lost -= count(n0) - count(n1)
    if lost:
        elements = [kid for kid in held if kid.tag in lost]
        raise ReceivedFileError(say("text lost", where=_lost_from(elements, parse_xml(written, part), part),
                                    what=thing(elements[0])))


def memo_ids(section: etree._Element) -> list[str]:
    return [begin.get("id", "") for begin in section.iter(f"{{{_HP}}}fieldBegin") if begin.get("type") == "MEMO"]


def fields_kept(o: bytes, written: bytes, n0: bytes | None, n1: bytes | None, part: str) -> None:
    """Refuse the Hangul section *written* when it lost a field, memo, note, bookmark or picture n0 to n1
    did not take away, when a field in it has no end, or an end no field, that had one in *o*, and
    when a new memo has the id of another field."""
    def count(data: bytes | None) -> Counter:
        found: Counter = Counter()
        for node in parse_xml(data, part).iter(*_FIELDS) if data is not None else ():
            found[node.tag, node.get("type"), node.get("name")] += 1
        return found

    def broken(data: bytes) -> Counter:
        """The fields without one end and the ends without a field, and the ids two fields have."""
        root = parse_xml(data, part)
        begins = Counter(node.get("id") for node in root.iter(_FIELDS[0]))
        ends = Counter(node.get("beginIDRef") for node in root.iter(_FIELDS[1]))
        return (begins - ends) + (ends - begins) + Counter({id: times for id, times in begins.items() if times > 1})

    lost = count(o) - count(written) - (count(n0) - count(n1))
    if lost:
        raise ReceivedFileError(say("fields lost", part=shown(part)))
    if broken(written) - broken(o):
        raise ReceivedFileError(say("fields broken", part=shown(part)))


def _lost_from(lost: list[etree._Element], written: etree._Element, part: str) -> str:
    """The top-level block a save lost one of *lost* from, elements of the received section: the
    first that *written* does not hold as it was, else the first."""
    from lxml import etree

    kept = {etree.tostring(block) for block in written}
    blocks = [next(node for node in (element, *element.iterancestors()) if node.getparent().getparent() is None)
              for element in lost]
    block = next((block for block in blocks if etree.tostring(block) not in kept), blocks[0])
    index = [kid for kid in block.getparent() if isinstance(kid.tag, str)].index(block)
    return _named(block, index, None if part == _SECTION else part)


def _editor_output(data: bytes, which: str) -> Package:
    try:
        return Package.open(data)
    except ReceivedFileError as error:
        raise ReceivedFileError(say("unreadable", which=which, why=str(error))) from None


def _parts(package: Package, label: str, fmt: str | None = None) -> dict[str, bytes]:
    """Every entry of *package*, in its order, its XML parts read under the received file's XML
    budgets (bytes and tags summed over the parts, counted before anything parses them); refused
    when it is not of the format *fmt*."""
    if fmt is not None and package.format != fmt:
        raise ReceivedFileError(say("other format", version=label, fmt=fmt))
    out, size, tags = {}, 0, 0
    for name in package.names:
        if not name.lower().endswith(_XML_NAMES):
            out[name] = package.read(name)
            continue
        if size >= limits.MAX_PACKAGE_XML_BYTES:
            raise _too_large(name, label, f"{limits.MAX_PACKAGE_XML_BYTES} bytes")
        data = package.read(name, limit=limits.MAX_PACKAGE_XML_BYTES - size)
        size, tags = size + len(data), tags + data.count(b"<")
        if tags > limits.MAX_PACKAGE_XML_TAGS:
            raise _too_large(name, label, f"{limits.MAX_PACKAGE_XML_TAGS} tags")
        out[name] = data
    return out


def _too_large(name: str, label: str, what: str) -> ReceivedFileError:
    return ReceivedFileError(say("budget", part=shown(name), version=label, what=what))


def _well_formed(rewrite: Rewrite) -> None:
    """Refuse a rewrite whose fields are not of their kinds (a worker job's JSON may hold anything)."""
    def number(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    if rewrite.kind == "checkbox":
        if not isinstance(rewrite.name, str) or not isinstance(rewrite.checked, bool):
            raise ReceivedFileError("a check box rewrite needs a name and a state, true or false; nothing was saved")
    elif rewrite.kind == "delete_row":
        if not number(rewrite.table) or not number(rewrite.row):
            raise ReceivedFileError("a row deletion rewrite needs a table and a row, each a number; nothing was saved")
        if not isinstance(rewrite.text, str):
            raise ReceivedFileError("a row deletion needs the row's text, which says which row is meant; "
                                    "nothing was saved")
    else:
        raise ReceivedFileError(f"no rewrite {shown(str(rewrite.kind))!r}; nothing was saved")


def _word_box_state(box: etree._Element) -> bool:
    """Whether a Word check box (a content control's w:sdt or a legacy w:checkBox) is ticked."""
    from html_mcp_web.received.docx_import import W, W14

    if box.tag == f"{{{W}}}checkBox":
        flag = box.find(f"{{{W}}}checked")
        if flag is None:
            flag = box.find(f"{{{W}}}default")
            return flag is not None and flag.get(f"{{{W}}}val", "1") in _ON
        return flag.get(f"{{{W}}}val", "1") in _ON
    flag = box.find(f"{{{W}}}sdtPr/{{{W14}}}checkbox/{{{W14}}}checked")
    return flag is not None and flag.get(f"{{{W14}}}val") in _ON


def _relationships(data: bytes | None, rels: str) -> dict[str, tuple[str, str, str]]:
    """The relationships of a .rels part by id: type, target (resolved inside the package and
    lowercased, or as written for an external one) and target mode."""
    if data is None:
        return {}
    source = rels.replace("_rels/", "", 1)[:-len(".rels")]
    folder = source.rpartition("/")[0]
    out = {}
    for entry in parse_xml(data, rels):
        if entry.tag != f"{{{_PACKAGE_RELS}}}Relationship":
            continue
        target, mode = entry.get("Target", ""), entry.get("TargetMode", "Internal")
        if mode != "External":
            path = unquote(target)
            target = posixpath.normpath(path[1:] if path.startswith("/") else posixpath.join(folder, path)).lower()
        out[entry.get("Id", "")] = (entry.get("Type", ""), target, mode)
    return out


def _appended(data: bytes, added: dict[str, bytes], received: bytes) -> bytes:
    """*data* with *added* appended after its entries, deflated, dated and with the file attributes
    and system of the received file's first entry, so the same save gives the same bytes on any
    system."""
    with zipfile.ZipFile(io.BytesIO(received)) as source:
        like = source.infolist()[0]
    buffer = io.BytesIO(data)
    with zipfile.ZipFile(buffer, "a") as archive:
        for name, payload in added.items():
            info = zipfile.ZipInfo(name, like.date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr, info.create_system = like.external_attr, like.create_system
            archive.writestr(info, payload)
    return buffer.getvalue()


def check_written(data: bytes, received: bytes, fmt: str) -> None:
    """Refuse a written file Hangul or Word would not open: a Hangul file must pass python-hwpx's
    open check with no error the received file did not already have, and a Word file must reopen
    in python-docx."""
    if fmt == "hwpx":
        # Looked up at call time, so a test can stand in for it.
        import hwpx

        check = hwpx.validate_editor_open_safety(data)
        if check.blocking_package_errors or not check.reopen_ok:
            # Only what the write added is refused: the received file is checked as well, and an
            # error it already had (Hangul opened it) is no reason to refuse its edit. Errors are
            # counted, since many messages name no place: one more of a kind the file has is
            # refused. Limit: an edit that removes one such error and adds another of the same
            # message is not seen, since nothing tells the two apart.
            had = hwpx.validate_editor_open_safety(received)
            added = Counter(check.blocking_package_errors) - Counter(had.blocking_package_errors)
            reopen = not check.reopen_ok and (had.reopen_ok or check.reopen_error != had.reopen_error)
            if added or reopen:
                raise ReceivedFileError(say("hangul open check", errors=str(tuple(added.elements())
                                                                            or check.reopen_error)))
    elif fmt == "docx":
        import docx

        try:
            docx.Document(io.BytesIO(data))
        except Exception as error:  # noqa: BLE001 - whatever python-docx raises, the file does not reopen
            raise ReceivedFileError(say("word reopen", why=shown(str(error) or type(error).__name__))) from None
    elif fmt == "pptx":
        from html_mcp_web.received.pptx_save import check_written_pptx

        check_written_pptx(data, len(Package.open(data).sections))
    else:
        raise ValueError(f"no check for {fmt!r}")
