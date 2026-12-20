"""The tables a received file's parts refer into, extended by an editor's save, and the check that
every reference resolves.

An editor that gives text a look the file has not defined (a new character shape in Hangul, a
style in Word) or adds a picture writes a new entry into a table of its own output. merge_header
and merge_docx_tables append each entry n1 has and n0 had not to the received file's table, under
an id the file does not use, and keep every other byte as received; an entry n0 had that n1
changes is refused. new_parts gives the parts n1 adds; remap() rewrites the ids the editor's
elements refer by into the file's; unresolved() lists the references that name nothing.

The maps run from the editor's id to the file's, by kind: "charPr", "paraPr", "borderFill" and
"numbering" for Hangul's header; "styleId", "numId", "abstractNumId" and "rId:<part>" for Word,
whose relationships are numbered per part (remap() reads the part's under "rId"). An id the file
already has for the same entry is not in them. An editor keeps its own ids between saves, so
*known*, what the previous save of the same editor session returned, says which of the file's
entries an id the editor made earlier stands for; the maps returned include it.

A Hangul reference names an entry by its id (OWPML's IDRef). PR 3's importer and patcher read
charPrIDRef and paraPrIDRef as a place in the list, which is the same in every file Hangul and
rhwp write (ids 0, 1, 2, ... in order); a new entry goes last with the id after the list's
largest, so that stays true.
"""
from __future__ import annotations

import copy
import posixpath
from urllib.parse import unquote

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.docx_import import R, W
from html_mcp_web.received.package import ReceivedFileError, parse_xml, shown
from html_mcp_web.received.splice import PartEdit

Maps = dict[str, dict[str, str]]

HEADER = "Contents/header.xml"
_HH = "http://www.hancom.co.kr/hwpml/2011/head"
#: Hangul's header lists: holder, entry and map kind, in an order where a list refers only to
#: those before it (a character shape to a border fill).
_HEADER_LISTS = (("borderFills", "borderFill", "borderFill"), ("charProperties", "charPr", "charPr"),
                 ("numberings", "numbering", "numbering"), ("paraProperties", "paraPr", "paraPr"))
_HWPX_REFS = {"charPrIDRef": "charPr", "paraPrIDRef": "paraPr", "borderFillIDRef": "borderFill"}
#: What rhwp adds to every file it writes, which is not the owner's.
_NEVER_TAKEN = frozenset(("META-INF/rhwp-byte-alpha", "Preview/PrvImage.png"))

_OFFICE_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
#: Parts a save never adds: macros and programs.
_MACROS = frozenset(("vbaproject.bin", "vbadata.xml"))
_PROGRAMS = frozenset(("bin", "exe", "dll", "com", "bat", "cmd", "js", "jse", "vbs", "vbe", "wsf", "ps1", "msi", "scr",
                       "jar", "hta", "lnk"))
#: The relationships a save may add, by type: the parts phase 1 merges or adds. An external target
#: is allowed only to a hyperlink (http, https, mailto): Word fetches a linked image whenever the
#: file is opened.
_NEW_RELATIONSHIPS = {f"{_OFFICE_RELS}/{name}" for name in ("image", "hyperlink", "numbering", "styles", "header",
                                                             "footer")}
_EXTERNAL_SCHEMES = {f"{_OFFICE_RELS}/hyperlink": ("http://", "https://", "mailto:")}
#: What the part a relationship of each type names must be, by its content type.
_TARGET_TYPES = {f"{_OFFICE_RELS}/{name}": (lambda content, suffix=suffix: content.endswith(suffix))
                 for name, suffix in (("header", ".header+xml"), ("footer", ".footer+xml"),
                                      ("numbering", ".numbering+xml"), ("styles", ".styles+xml"))}
_TARGET_TYPES[f"{_OFFICE_RELS}/image"] = lambda content: content.startswith("image/")

_STYLES, _NUMBERING, _CONTENT_TYPES = "word/styles.xml", "word/numbering.xml", "[Content_Types].xml"
_PACKAGE_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_DOCX_REF_ATTRIBUTES = {f"{{{R}}}id": "r:id", f"{{{R}}}embed": "r:embed"}
_DOCX_REF_ELEMENTS = {f"{{{W}}}numId": ("w:numId", "numId"), f"{{{W}}}rStyle": ("w:rStyle", "styleId"),
                      f"{{{W}}}pStyle": ("w:pStyle", "styleId")}


def _w(name: str) -> str:
    return f"{{{W}}}{name}"


def _integer(value: str | None) -> int | None:
    """A plain decimal of at most 18 digits (an id or a count), else None."""
    return int(value) if value is not None and value.isascii() and value.isdigit() and len(value) <= 18 else None


def _key(element: etree._Element) -> bytes:
    return canonical(element, "opc")


def _keyed(element: etree._Element) -> dict[tuple[str, int], etree._Element]:
    """*element*'s element children by (tag, how many of that tag come before), in order."""
    seen: dict[str, int] = {}
    out = {}
    for kid in element:
        if isinstance(kid.tag, str):
            out[(kid.tag, seen.get(kid.tag, 0))] = kid
            seen[kid.tag] = seen.get(kid.tag, 0) + 1
    return out


def _refused(part: str, what: str) -> ReceivedFileError:
    return ReceivedFileError(f"{shown(part)}: the editor changed {what}, which html-mcp cannot write into the file "
                             "yet; nothing was saved")


def remap(element: etree._Element, maps: Maps, fmt: str) -> None:
    """Rewrite the references *element* and its descendants make (charPrIDRef, paraPrIDRef,
    borderFillIDRef in Hangul; r:id, r:embed, w:numId, w:rStyle, w:pStyle in Word) from the
    editor's ids to the file's by *maps*; *maps*["rId"] is the relationships map of the part
    *element* is in. A caller editing a PartEdit tree records the change itself."""
    for node in element.iter(etree.Element):
        if fmt == "hwpx":
            for name, kind in _HWPX_REFS.items():
                _remap_attribute(node, name, maps.get(kind))
        elif fmt == "docx":
            for name in _DOCX_REF_ATTRIBUTES:
                _remap_attribute(node, name, maps.get("rId"))
            if node.tag in _DOCX_REF_ELEMENTS:
                _remap_attribute(node, _w("val"), maps.get(_DOCX_REF_ELEMENTS[node.tag][1]))
        else:
            raise ValueError(f"no references in {fmt!r}")


def _remap_attribute(node: etree._Element, name: str, ids: dict[str, str] | None) -> None:
    value = node.get(name)
    if ids and value in ids:
        node.set(name, ids[value])


# Hangul's header


def _holder(root: etree._Element, name: str) -> etree._Element | None:
    return next(root.iter(f"{{{_HH}}}{name}"), None)


def _entries(holder: etree._Element | None, name: str) -> dict[str, etree._Element]:
    """The entries of a header list by id, in order."""
    return {kid.get("id", ""): kid for kid in holder if kid.tag == f"{{{_HH}}}{name}"} if holder is not None else {}


def _without_lists(root: etree._Element) -> bytes:
    """The header without the entries of the lists merge_header merges and their counts."""
    bare = copy.deepcopy(root)
    for holder_name, entry, _ in _HEADER_LISTS:
        holder = _holder(bare, holder_name)
        if holder is not None:
            holder.attrib.pop("itemCnt", None)
            for kid in holder.findall(f"{{{_HH}}}{entry}"):
                holder.remove(kid)
    return _key(bare)


def _distance(a: etree._Element, b: etree._Element, key, keyed) -> int:
    """How many attributes (but the id) and children *a* and *b* differ in, comparing children by
    *key* (a cached _key) found by *keyed* (a cached _keyed)."""
    names = {*a.attrib, *b.attrib} - {"id"}
    kids_a, kids_b = keyed(a), keyed(b)
    return (sum(a.get(name) != b.get(name) for name in names)
            + sum(slot not in kids_a or slot not in kids_b or key(kids_a[slot]) != key(kids_b[slot])
                  for slot in {*kids_a, *kids_b}))


def _derived(o_base: etree._Element, n0_base: etree._Element, n1_entry: etree._Element,
             maps: Maps) -> etree._Element:
    """A copy of the file's entry *o_base* with only the attributes and children in which the
    editor's new entry *n1_entry* differs from *n0_base* (the editor's version of *o_base*) set
    from it, their references remapped by *maps*, as PR 3's patcher derives a shape."""
    new = copy.deepcopy(o_base)
    new.tail = None
    for name in {*n0_base.attrib, *n1_entry.attrib} - {"id"}:
        if n0_base.get(name) != n1_entry.get(name):
            if n1_entry.get(name) is None:
                new.attrib.pop(name, None)
            else:
                new.set(name, n1_entry.get(name))
                if name in _HWPX_REFS:
                    _remap_attribute(new, name, maps.get(_HWPX_REFS[name]))
    before, after, mine = _keyed(n0_base), _keyed(n1_entry), _keyed(new)
    for key in before:
        if key not in after and key in mine:
            new.remove(mine.pop(key))
    previous = None
    for key, kid in after.items():
        if key in before and _key(before[key]) == _key(kid):
            previous = mine.get(key, previous)
            continue
        fresh = copy.deepcopy(kid)
        remap(fresh, maps, "hwpx")
        for heading in fresh.iter(f"{{{_HH}}}heading"):
            if heading.get("type") not in (None, "NONE", "BULLET"):
                _remap_attribute(heading, "idRef", maps.get("numbering"))
        if key in mine:
            fresh.tail = mine[key].tail
            new.replace(mine[key], fresh)
        elif previous is not None:
            fresh.tail = None
            previous.addnext(fresh)
        else:
            fresh.tail = None
            new.insert(0, fresh)
        mine[key] = previous = fresh
    return new


def merge_header(o: bytes, n0: bytes, n1: bytes, known: Maps | None = None) -> tuple[bytes, Maps]:
    """Hangul's Contents/header.xml *o* with the character shapes, paragraph shapes, border fills
    and numberings new in *n1* appended, and the maps from the editor's references to the file's.

    A new entry is a copy of the file's entry the editor's is nearest to in n0 (fewest attributes
    and children differing; the lowest such), with only what differs set, as PR 3's patcher
    makes one: the editor's ways of writing every entry (rhwp writes shadeColor "none" as
    "#FFFFFFFF") stay out. It goes last, under the next id, and raises the list's itemCnt. An entry
    n0 has that n1 changed, or any other change to the header, is refused."""
    maps: Maps = {kind: dict(ids) for kind, ids in (known or {}).items()}
    if n0 == n1:
        return o, {kind: ids for kind, ids in maps.items() if ids}
    before, after = parse_xml(n0, HEADER), parse_xml(n1, HEADER)
    if _without_lists(before) != _without_lists(after):
        raise _refused(HEADER, "the document's fonts, styles or other settings")
    edit = PartEdit(o, HEADER)
    wrote = False
    keys: dict[etree._Element, bytes] = {}
    children: dict[etree._Element, dict] = {}

    def key(element: etree._Element) -> bytes:
        if element not in keys:
            keys[element] = _key(element)
        return keys[element]

    def keyed(element: etree._Element) -> dict:
        if element not in children:
            children[element] = _keyed(element)
        return children[element]

    for holder_name, entry_name, kind in _HEADER_LISTS:
        holder = _holder(edit.root, holder_name)
        mine = _entries(holder, entry_name)
        theirs_before = _entries(_holder(before, holder_name), entry_name)
        theirs = _entries(_holder(after, holder_name), entry_name)
        ids = maps.setdefault(kind, {})
        # The editor's entries that stand for one of the file's: its own id, or the one known.
        standing = {ref: ids.get(ref, ref) for ref in theirs_before if ids.get(ref, ref) in mine}
        entries = list(mine.values())
        next_id = max((_integer(entry.get("id")) for entry in entries if _integer(entry.get("id")) is not None),
                      default=-1) + 1
        added = 0
        for ref, entry in theirs.items():
            if ref in standing:
                if _key(theirs_before[ref]) != _key(entry):
                    raise _refused(HEADER, f"{entry_name} {ref}, a {entry_name} the file already has")
                continue
            if ref in theirs_before and _key(theirs_before[ref]) == _key(entry):
                continue  # the editor's own entry, which it had before the edit: not the owner's
            if not standing or holder is None:
                raise _refused(HEADER, f"the {holder_name}, adding a {entry_name} the file has none to copy")
            base = min(standing, key=lambda candidate: (_distance(theirs_before[candidate], entry, key, keyed),
                                                       _integer(candidate) if _integer(candidate) is not None else 0))
            new = _derived(mine[standing[base]], theirs_before[base], entry, maps)
            new.set("id", str(next_id))
            if entries:
                entries[-1].addnext(new)
            else:
                holder.append(new)
            edit.added(new)
            value = str(next_id)
            if value != ref:
                ids[ref] = value
            else:
                ids.pop(ref, None)
            entries.append(new)
            next_id += 1
            added += 1
        if added:
            count = _integer(holder.get("itemCnt"))
            holder.set("itemCnt", str(count + added if count is not None else len(entries)))
            edit.retagged(holder)
            wrote = True
    return (edit.to_bytes() if wrote else o), {kind: ids for kind, ids in maps.items() if ids}


# Word's styles, numbering, relationships and content types


def _rels_source(name: str) -> str:
    """The part whose relationships the .rels part *name* holds ("" for the package's)."""
    folder, _, base = name.rpartition("/")
    owner = folder[:-len("_rels")].rstrip("/") if folder.endswith("_rels") else folder
    return f"{owner}/{base[:-len('.rels')]}" if owner else base[:-len(".rels")]


class _Table:
    """One of Word's reference parts being merged: the file's as a PartEdit, the editor's two."""

    def __init__(self, name: str, o: bytes, n0: bytes, n1: bytes):
        self.name = name
        self.edit = PartEdit(o, name)
        self.before, self.after = parse_xml(n0, name), parse_xml(n1, name)

    def entries(self, root: etree._Element, tag: str, id_name: str) -> dict[str, etree._Element]:
        return {kid.get(id_name, ""): kid for kid in root if kid.tag == tag}

    def others_unchanged(self, tags: set[str], what: str) -> None:
        def bare(root):
            copied = copy.deepcopy(root)
            for kid in [kid for kid in copied if kid.tag in tags]:
                copied.remove(kid)
            return canonical(copied, "docx")
        if bare(self.before) != bare(self.after):
            raise _refused(self.name, what)

    def fresh_entries(self, tag: str, id_name: str, kind: str, maps: Maps, fresh_id) -> list[etree._Element]:
        """n1's entries of *tag* that are new, as copies under ids the file has free (mapped in
        maps[kind]); an entry n0 has that n1 changed is refused."""
        mine = self.entries(self.edit.root, tag, id_name)
        theirs_before = self.entries(self.before, tag, id_name)
        ids = maps.setdefault(kind, {})
        taken = set(mine)
        out = []
        for ref, entry in self.entries(self.after, tag, id_name).items():
            if ref in theirs_before and ids.get(ref, ref) in mine:
                if canonical(theirs_before[ref], "docx") != canonical(entry, "docx"):
                    raise _refused(self.name, f"{etree.QName(tag).localname} {ref}, which the file already has")
                continue
            if ref in theirs_before and canonical(theirs_before[ref], "docx") == canonical(entry, "docx"):
                continue  # the editor's own entry (a default style), which it had before the edit
            value = ref if ref not in taken else fresh_id(ref, taken)
            taken.add(value)
            if value != ref:
                ids[ref] = value
            else:
                ids.pop(ref, None)
            new = copy.deepcopy(entry)
            new.tail = None
            new.set(id_name, value)
            out.append(new)
        return out

    def place(self, new: etree._Element, after: list[etree._Element], before: list[etree._Element]) -> None:
        """Append *new* after the last of *after*, else before the first of *before*, else last."""
        if after:
            after[-1].addnext(new)
        elif before:
            before[0].addprevious(new)
        else:
            self.edit.root.append(new)
        after.append(new)
        self.edit.added(new)


def _next_number(ref: str, taken: set[str], prefix: str = "") -> str:
    numbers = [int(value[len(prefix):]) for value in taken
               if value.startswith(prefix) and value[len(prefix):].isascii() and value[len(prefix):].isdigit()]
    return f"{prefix}{max(numbers, default=0) + 1}"


def _next_rid(ref: str, taken: set[str]) -> str:
    return _next_number(ref, taken, "rId")


def _suffixed(ref: str, taken: set[str]) -> str:
    number = 2
    while f"{ref}-{number}" in taken:
        number += 1
    return f"{ref}-{number}"


def merge_docx_tables(o_parts: dict[str, bytes], n0_parts: dict[str, bytes], n1_parts: dict[str, bytes],
                      known: Maps | None = None) -> tuple[dict[str, bytes], Maps]:
    """Word's reference parts with the entries new in *n1_parts* appended, and the maps from the
    editor's ids to the file's.

    word/styles.xml takes new w:style (an id the file uses gets "-2"), word/numbering.xml new
    w:abstractNum and w:num (the next free number), each .rels part new relationships (the next
    free rId), and [Content_Types].xml what a part new_parts takes needs. An entry n0 has that n1
    changed, or any other change to these parts, is refused; an entry n0 already had that the file
    lacks is the editor's own and is left out. A new relationship must be of a kind a save makes
    (image, hyperlink, numbering, styles, header, footer) and name a part of the package of that
    kind, or be a hyperlink to an http(s) or mailto address; a new part needs a content type. Only
    the parts that change are returned; a part n1 adds whole is new_parts', not merged here."""
    maps: Maps = {kind: dict(ids) for kind, ids in (known or {}).items()}
    parts = {name.lower() for name in [*o_parts, *new_parts(list(o_parts), list(n0_parts), n1_parts)]}
    content_type = _content_type_of(o_parts, n1_parts)
    tables: dict[str, _Table] = {}
    for name in [_NUMBERING, _STYLES, *sorted(name for name in n1_parts if name.endswith(".rels"))]:
        if name not in n1_parts or name not in n0_parts or n0_parts[name] == n1_parts[name]:
            continue
        if name not in o_parts:
            if canonical(parse_xml(n0_parts[name], name), "opc") == canonical(parse_xml(n1_parts[name], name), "opc"):
                continue
            raise _refused(name, "a part the file does not have")
        tables[name] = _Table(name, o_parts[name], n0_parts[name], n1_parts[name])
    pending: list[tuple[_Table, etree._Element, list, list]] = []
    numbering = tables.get(_NUMBERING)
    if numbering is not None:
        abstract, num, cleanup = _w("abstractNum"), _w("num"), _w("numIdMacAtCleanup")
        numbering.others_unchanged({abstract, num}, "the numbering's settings")
        root = numbering.edit.root
        abstracts, nums = root.findall(abstract), root.findall(num)
        for new in numbering.fresh_entries(abstract, _w("abstractNumId"), "abstractNumId", maps, _next_number):
            pending.append((numbering, new, abstracts, nums or root.findall(cleanup)))
        for new in numbering.fresh_entries(num, _w("numId"), "numId", maps, _next_number):
            pointer = new.find(_w("abstractNumId"))
            if pointer is not None:
                _remap_attribute(pointer, _w("val"), maps.get("abstractNumId"))
            pending.append((numbering, new, nums, root.findall(cleanup)))
    styles = tables.get(_STYLES)
    if styles is not None:
        style = _w("style")
        styles.others_unchanged({style}, "the document's default formatting")
        last = styles.edit.root.findall(style)
        for new in styles.fresh_entries(style, _w("styleId"), "styleId", maps, _suffixed):
            for pointer in new.iter(_w("basedOn"), _w("next"), _w("link")):
                _remap_attribute(pointer, _w("val"), maps.get("styleId"))
            pending.append((styles, new, last, []))
    for name, table in tables.items():
        if name.endswith(".rels"):
            relationship = f"{{{_PACKAGE_RELS}}}Relationship"
            table.others_unchanged({relationship}, "its relationships' settings")
            kind = f"rId:{_rels_source(name)}"
            mine = table.entries(table.edit.root, relationship, "Id")
            for ref, entry in table.entries(table.before, relationship, "Id").items():
                unmapped = maps.get(kind, {}).get(ref, ref) == ref
                if ref in mine and unmapped and _relationship(mine[ref]) != _relationship(entry):
                    raise _refused(name, f"relationship {ref}, which the editor numbered as the file does not")
            last = table.edit.root.findall(relationship)
            for new in table.fresh_entries(relationship, "Id", kind, maps, _next_rid):
                _check_relationship(name, new, parts, content_type)
                pending.append((table, new, last, []))
    for table, new, after, before in pending:
        if table.name in (_NUMBERING, _STYLES):
            remap(new, maps, "docx")  # a style's numbering, a level's paragraph style
        table.place(new, after, before)
    changed = {name: table.edit.to_bytes() for name, table in tables.items()
               if any(entry[0] is table for entry in pending)}
    types = _content_types(o_parts, n0_parts, n1_parts)
    if types is not None:
        changed[_CONTENT_TYPES] = types
    return changed, {kind: ids for kind, ids in maps.items() if ids}


def _content_type_of(o_parts: dict[str, bytes], n1_parts: dict[str, bytes]):
    """The content type of a part by its lowercase name, as the file's [Content_Types].xml gives
    it, else n1's (for a part n1 adds); "" for none."""
    overrides: dict[str, str] = {}
    defaults: dict[str, str] = {}
    for parts in (n1_parts, o_parts):  # the file's last, so its own entries win
        if _CONTENT_TYPES in parts:
            for kid in parse_xml(parts[_CONTENT_TYPES], _CONTENT_TYPES):
                if kid.tag == f"{{{_TYPES}}}Override":
                    overrides[(kid.get("PartName") or "").lower()] = kid.get("ContentType", "")
                elif kid.tag == f"{{{_TYPES}}}Default":
                    defaults[(kid.get("Extension") or "").lower()] = kid.get("ContentType", "")

    def content_type(name: str) -> str:
        return overrides.get(f"/{name}", defaults.get(name.rpartition(".")[2] if "." in name else "", ""))
    return content_type


def _check_relationship(rels: str, entry: etree._Element, parts: set[str], content_type) -> None:
    """Refuse a relationship the editor added unless its type is one a save may add and its
    target is a part of the package (*parts*, lowercase) of the kind the type names (by
    *content_type*), or, for a hyperlink, an http(s) or mailto address."""
    kind, target = entry.get("Type", ""), entry.get("Target", "")
    named = f"relationship {entry.get('Id')} to {target[:80]}"
    if kind not in _NEW_RELATIONSHIPS:
        raise _refused(rels, f"{named}, a kind ({kind.rpartition('/')[2]}) html-mcp does not add")
    if entry.get("TargetMode") == "External":
        if not target.lower().startswith(_EXTERNAL_SCHEMES.get(kind, ())):
            raise _refused(rels, f"{named}, an outside address html-mcp does not add")
        return
    source = _rels_source(rels)
    folder = source.rpartition("/")[0]
    path = unquote(target)
    resolved = posixpath.normpath(path[1:] if path.startswith("/") else posixpath.join(folder, path))
    if "\\" in path or resolved == ".." or resolved.startswith(("../", "/")) or resolved.lower() not in parts:
        raise _refused(rels, f"{named}, which names no part of the package")
    expected = _TARGET_TYPES.get(kind)
    if expected is not None and not expected(content_type(resolved.lower())):
        raise _refused(rels, f"{named}, which is not a {kind.rpartition('/')[2]} part")


def _relationship(entry: etree._Element) -> tuple:
    return entry.get("Type"), entry.get("Target"), entry.get("TargetMode")


def _content_types(o_parts: dict[str, bytes], n0_parts: dict[str, bytes], n1_parts: dict[str, bytes]) -> bytes | None:
    """[Content_Types].xml with the Override or Default each part new_parts takes needs and the
    file lacks, taken from n1's; None when nothing is needed. An entry n0 has that n1 changed is
    refused."""
    if _CONTENT_TYPES not in n1_parts or _CONTENT_TYPES not in o_parts:
        return None
    default, override = f"{{{_TYPES}}}Default", f"{{{_TYPES}}}Override"

    def keyed(root):
        return {(kid.tag, ((kid.get("Extension") if kid.tag == default else kid.get("PartName")) or "").lower()): kid
                for kid in root if kid.tag in (default, override)}

    theirs = keyed(parse_xml(n1_parts[_CONTENT_TYPES], _CONTENT_TYPES))
    if _CONTENT_TYPES in n0_parts:
        for key, entry in keyed(parse_xml(n0_parts[_CONTENT_TYPES], _CONTENT_TYPES)).items():
            if key in theirs and theirs[key].get("ContentType") != entry.get("ContentType"):
                raise _refused(_CONTENT_TYPES, f"the content type of {key[1]}")
    added = new_parts(list(o_parts), list(n0_parts), n1_parts)
    if not added:
        return None
    edit = PartEdit(o_parts[_CONTENT_TYPES], _CONTENT_TYPES)
    mine = keyed(edit.root)
    wanted = []
    for name in added:
        own = (override, f"/{name}".lower())
        extension = (default, name.rpartition(".")[2].lower() if "." in name.rpartition("/")[2] else "")
        if own in theirs and own not in mine:
            wanted.append(own)
        elif own not in mine and own not in theirs and extension in theirs and extension not in mine:
            wanted.append(extension)
        elif own not in mine and extension not in mine:
            raise ReceivedFileError(f"the editor added {shown(name)} with no content type, which a package needs; "
                                    "nothing was saved")
    wanted = list(dict.fromkeys(wanted))
    if not wanted:
        return None
    for key in wanted:
        new = copy.deepcopy(theirs[key])
        new.tail = None
        edit.root.append(new)
        edit.added(new)
        mine[key] = new
    return edit.to_bytes()


def new_parts(o_names: list[str], n0_names: list[str], n1: dict[str, bytes]) -> dict[str, bytes]:
    """The entries of *n1* that *n0* has not (media, later comments), in n1's order; never what
    rhwp adds to every file it writes (META-INF/rhwp-byte-alpha, Preview/PrvImage.png).

    Refused: a name the file has (part names ignore case), one that is not a plain relative path
    (empty, absolute, a backslash, a "." or ".." segment), the content types part, and a macro or
    program (vbaProject.bin, vbaData.xml, or a .bin, .exe, .dll, .js, .vbs, ... part)."""
    before, file = set(n0_names), {name.lower() for name in o_names}
    out = {}
    for name, data in n1.items():
        if name in before or name in _NEVER_TAKEN:
            continue
        lowered = name.lower()
        base = lowered.rpartition("/")[2]
        if lowered in file:
            why = "a part the file already has"
        elif (not name or name.startswith("/") or "\\" in name
              or any(segment in ("", ".", "..") for segment in name.split("/"))):
            why = "a part name that is not a plain path inside the package"
        elif lowered == _CONTENT_TYPES.lower():
            why = "the package's content types"
        elif base in _MACROS or base.rpartition(".")[2] in _PROGRAMS:
            why = "a macro or program"
        else:
            out[name] = data
            continue
        raise ReceivedFileError(f"the editor added {shown(name)}, {why}; nothing was saved")
    return out


# The check


def unresolved(parts: dict[str, bytes], fmt: str) -> list[str]:
    """Every reference in *parts* that names nothing, as "<part> <attribute>=<value>", each once.

    hwpx: charPrIDRef, paraPrIDRef and borderFillIDRef (an id in the header's list) in the
    content parts (Contents/*.xml but the header). docx: r:id and r:embed (a relationship
    of the part), w:numId (a w:num of word/numbering.xml, or 0 for none), w:rStyle and w:pStyle
    (a w:style of word/styles.xml), in every XML part."""
    out: dict[str, None] = {}
    if fmt == "hwpx":
        header = parse_xml(parts[HEADER], HEADER) if HEADER in parts else None
        names = {kind: set(_entries(_holder(header, holder), entry)) if header is not None else set()
                 for holder, entry, kind in _HEADER_LISTS}
        for name, data in parts.items():
            if not (name.startswith("Contents/") and name.endswith(".xml")) or name == HEADER:
                continue
            for node in parse_xml(data, name).iter(etree.Element):
                for attribute, kind in _HWPX_REFS.items():
                    value = node.get(attribute)
                    if value is not None and value not in names[kind]:
                        out[f"{name} {attribute}={value}"] = None
        return list(out)
    if fmt != "docx":
        raise ValueError(f"no references in {fmt!r}")

    def ids(name: str, tag: str, attribute: str) -> set[str]:
        return ({kid.get(attribute) for kid in parse_xml(parts[name], name).iter(tag)} if name in parts else set())

    numbers = ids(_NUMBERING, _w("num"), _w("numId")) | {"0"}
    style_ids = ids(_STYLES, _w("style"), _w("styleId"))
    for name, data in parts.items():
        if not name.endswith(".xml") or name == _CONTENT_TYPES:
            continue
        folder, _, base = name.rpartition("/")
        rels = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
        relationships = ids(rels, f"{{{_PACKAGE_RELS}}}Relationship", "Id")
        for node in parse_xml(data, name).iter(etree.Element):
            for attribute, shown_name in _DOCX_REF_ATTRIBUTES.items():
                value = node.get(attribute)
                if value is not None and value not in relationships:
                    out[f"{name} {shown_name}={value}"] = None
            if node.tag in _DOCX_REF_ELEMENTS:
                shown_name, kind = _DOCX_REF_ELEMENTS[node.tag]
                value = node.get(_w("val"))
                if value is not None and value not in (numbers if kind == "numId" else style_ids):
                    out[f"{name} {shown_name}={value}"] = None
    return list(out)

