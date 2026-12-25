"""The tables a received file's parts refer into, extended by an editor's save, and the check that
every reference resolves.

An editor that gives text a look the file has not defined (a new character shape in Hangul, a
style in Word) or adds a picture writes a new entry into a table of its own output. merge_header
and merge_docx_tables append each entry n1 has and n0 had not to the received file's table, under
an id the file does not use, and keep every other byte as received; an entry n0 had that n1
changes is refused. merge_comments writes Word's comments and their threads by their ids, merge_memos the threads of a
Hangul file's memos. new_parts gives the parts n1 adds; remap() rewrites the ids the editor's
elements refer by into the file's; unresolved() lists the references that name nothing.

The maps run from the editor's id to the file's, by kind: "charPr", "paraPr", "borderFill" and
"numbering" for Hangul's header; "styleId", "numId", "abstractNumId" and "rId:<part>" for Word,
whose relationships are numbered per part (remap() reads the part's under "rId"). "media" (the
editor's names of pictures to the file's) is the save's, which renames them first. An id the file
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
from html_mcp_web.received.docx_import import R, W, W14
from html_mcp_web.received.package import ReceivedFileError, parse_xml, shown
from html_mcp_web.received.splice import PartEdit
from html_mcp_web.received.wording import say

Maps = dict[str, dict[str, str]]

HEADER = "Contents/header.xml"
_HH = "http://www.hancom.co.kr/hwpml/2011/head"
#: Hangul's header lists: holder, entry and map kind, in an order where a list refers only to
#: those before it (a character shape to a border fill).
_HEADER_LISTS = (("borderFills", "borderFill", "borderFill"), ("charProperties", "charPr", "charPr"),
                 ("numberings", "numbering", "numbering"), ("paraProperties", "paraPr", "paraPr"))
#: Those merged when one version of the file is put on another: the lists html-mcp itself adds to with new
#: blocks (insert.py), which no editor may change.
_FILE_LISTS = (*_HEADER_LISTS[:2], ("tabProperties", "tabPr", "tabPr"), _HEADER_LISTS[2], ("bullets", "bullet", "bullet"),
               _HEADER_LISTS[3], ("binDataList", "binItem", "binItem"))
_HWPX_REFS = {"charPrIDRef": "charPr", "paraPrIDRef": "paraPr", "borderFillIDRef": "borderFill", "tabPrIDRef": "tabPr"}
#: A character shape's font of each script (hh:fontRef's attribute) is an id in the header's
#: hh:fontface of that language; the map of each is "font:<language>".
_FONT_LANGUAGES = {"HANGUL": "hangul", "LATIN": "latin", "HANJA": "hanja", "JAPANESE": "japanese",
                   "OTHER": "other", "SYMBOL": "symbol", "USER": "user"}
#: What a header change outside the merged lists is called, by the list or setting it is in.
_HEADER_THINGS = {"fontfaces": "a font", "styles": "the styles"}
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
_COMMENT_LINKS = (f"{_OFFICE_RELS}/comments",
                  "http://schemas.microsoft.com/office/2011/relationships/commentsExtended")
_NEW_RELATIONSHIPS = {*(f"{_OFFICE_RELS}/{name}" for name in ("image", "hyperlink", "numbering", "styles", "header",
                                                              "footer")), *_COMMENT_LINKS}
#: The relationships a part has at most one of: a second would leave Word to pick between them.
_ONCE = {*(f"{_OFFICE_RELS}/{name}" for name in ("numbering", "styles")), *_COMMENT_LINKS}
_EXTERNAL_SCHEMES = {f"{_OFFICE_RELS}/hyperlink": ("http://", "https://", "mailto:")}
#: What the part a relationship of each type names must be, by its content type.
_TARGET_TYPES = {f"{_OFFICE_RELS}/{name}": (lambda content, suffix=suffix: content.endswith(suffix))
                 for name, suffix in (("header", ".header+xml"), ("footer", ".footer+xml"),
                                      ("numbering", ".numbering+xml"), ("styles", ".styles+xml"),
                                      ("comments", ".comments+xml"))}
_TARGET_TYPES[_COMMENT_LINKS[1]] = lambda content: content.endswith(".commentsExtended+xml")
_TARGET_TYPES[f"{_OFFICE_RELS}/image"] = lambda content: content in _PICTURE_TYPES.values()
#: The pictures a save adds, by the kind their bytes say (how they begin): the content type and
#: the extensions of each. Nothing else is a picture a save adds, whatever its name (svg, emf, wmf
#: and their zipped forms can carry scripts or links).
_PICTURE_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif"}
_PICTURE_MAGIC = {"png": (b"\x89PNG\r\n\x1a\n",), "jpeg": (b"\xff\xd8\xff",), "gif": (b"GIF87a", b"GIF89a")}
_PICTURE_EXTENSIONS = {"png": ("png",), "jpeg": ("jpg", "jpeg"), "gif": ("gif",)}
#: The largest part a save adds.
MAX_PICTURE_BYTES = 32 * 1024 * 1024
#: Where a Hangul picture's bytes are, and the list of the package's parts that must name it.
_BIN_DATA = "BinData/"
#: The threads of a Hangul file's memos: he:memo entries, each a memo's field id and its parent's.
MEMO_THREADS = "Contents/memoExtended.xml"
_HE = "http://www.hancom.co.kr/hwpml/2021/extended"
HWPX_CONTENT = "Contents/content.hpf"
_OPF = "http://www.idpf.org/2007/opf/"

#: Word's comments, and the thread and state of each (w15:commentEx, by the w14:paraId of the
#: comment's last paragraph).
COMMENTS, COMMENTS_EXTENDED = COMMENT_PARTS = ("word/comments.xml", "word/commentsExtended.xml")
_W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
_PARA_ID, _EX, _EX_ID, _EX_PARENT = (f"{{{W14}}}paraId", f"{{{_W15}}}commentEx", f"{{{_W15}}}paraId",
                                     f"{{{_W15}}}paraIdParent")
_STYLES, _NUMBERING, _CONTENT_TYPES = "word/styles.xml", "word/numbering.xml", "[Content_Types].xml"
_PACKAGE_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_DOCX_REF_ATTRIBUTES = {f"{{{R}}}id": "r:id", f"{{{R}}}embed": "r:embed"}
_DOCX_REF_ELEMENTS = {f"{{{W}}}numId": ("w:numId", "numId"), f"{{{W}}}rStyle": ("w:rStyle", "styleId"),
                      f"{{{W}}}pStyle": ("w:pStyle", "styleId"), f"{{{W}}}tblStyle": ("w:tblStyle", "styleId")}
#: The relationship each Word reference must name, by element and attribute.
_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
_LINK_KINDS = {(f"{{{W}}}hyperlink", f"{{{R}}}id"): f"{_OFFICE_RELS}/hyperlink",
               (f"{{{_DRAWING}}}blip", f"{{{R}}}embed"): f"{_OFFICE_RELS}/image",
               (f"{{{W}}}headerReference", f"{{{R}}}id"): f"{_OFFICE_RELS}/header",
               (f"{{{W}}}footerReference", f"{{{R}}}id"): f"{_OFFICE_RELS}/footer"}
#: Word's own bookmark for the top of the document, which a hyperlink may name.
_BUILT_IN_BOOKMARKS = frozenset(("_top",))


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


class TableRefused(ReceivedFileError):
    """A change to one of the tables the content refers into that a save cannot write: *what*
    the editor changed in *part*. The save names the block it was made in when it can."""

    def __init__(self, part: str, what: str):
        super().__init__(say("changed", where=shown(part), what=what))
        self.part, self.what = part, what


def _refused(part: str, what: str) -> TableRefused:
    return TableRefused(part, what)


def _link_refused(rels: str, entry: etree._Element, why: str) -> ReceivedFileError:
    link = say("link", id=entry.get("Id", ""), target=shown(entry.get("Target", ""), 80))
    return ReceivedFileError(say("link refused", part=shown(rels), link=link, why=why))


def remap(element: etree._Element, maps: Maps, fmt: str) -> None:
    """Rewrite the references *element* and its descendants make (charPrIDRef, paraPrIDRef,
    borderFillIDRef in Hangul; r:id, r:embed, w:numId, w:rStyle, w:pStyle in Word) from the
    editor's ids to the file's by *maps*; *maps*["rId"] is the relationships map of the part
    *element* is in. A caller editing a PartEdit tree records the change itself."""
    for node in element.iter(etree.Element):
        if fmt == "hwpx":
            for name, kind in _HWPX_REFS.items():
                _remap_attribute(node, name, maps.get(kind))
            if node.tag == f"{{{_HH}}}fontRef":
                for language, name in _FONT_LANGUAGES.items():
                    _remap_attribute(node, name, maps.get(f"font:{language}"))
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


def _without_lists(root: etree._Element, lists: tuple = _HEADER_LISTS) -> bytes:
    """The header without the entries of the lists merge_header merges and their counts, and in file mode
    (_FILE_LISTS) without those lists, which one version may not have."""
    bare = copy.deepcopy(root)
    for face in bare.iter(f"{{{_HH}}}fontface"):
        face.attrib.pop("fontCnt", None)
        for font in face.findall(f"{{{_HH}}}font"):
            face.remove(font)
    for holder_name, entry, _ in lists:
        holder = _holder(bare, holder_name)
        if holder is not None and lists is _FILE_LISTS:
            holder.getparent().remove(holder)
        elif holder is not None:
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
            if heading.get("type") not in (None, "NONE"):
                _remap_attribute(heading, "idRef", maps.get("bullet" if heading.get("type") == "BULLET" else "numbering"))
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


def _header_change(before: etree._Element, after: etree._Element) -> str:
    """What the editor changed in the header outside the lists merge_header merges, as a refusal
    names it: the first of the header's lists (hh:refList's children), else its other settings."""
    lists = next(before.iter(f"{{{_HH}}}refList"), None)
    for kid in ([kid for kid in lists if isinstance(kid.tag, str)] if lists is not None else []):
        theirs = next(after.iter(kid.tag), None)
        if theirs is None or _without_lists(kid) != _without_lists(theirs):
            return _HEADER_THINGS.get(etree.QName(kid).localname, "the document's settings")
    return "the document's settings"


def _merge_fonts(edit: PartEdit, before: etree._Element, after: etree._Element, maps: Maps) -> bool:
    """The fonts new in the editor's header (*after*, each language's hh:fontface) appended to
    the file's under the next id of that language, fontCnt raised; whether anything was written.
    An embedded font is refused (its bytes would be a part to add), and so is a font n0 has that
    n1 changed."""
    faces = {face.get("lang"): face for face in edit.root.iter(f"{{{_HH}}}fontface")}
    faces_before = {face.get("lang"): face for face in before.iter(f"{{{_HH}}}fontface")}
    wrote = False
    for face in after.iter(f"{{{_HH}}}fontface"):
        language = face.get("lang") or ""
        ids = maps.setdefault(f"font:{language}", {})
        holder = faces.get(language)
        mine = _entries(holder, "font")
        theirs_before = _entries(faces_before.get(language), "font")
        standing = {ref: ids.get(ref, ref) for ref in theirs_before if ids.get(ref, ref) in mine}
        next_id = max((_integer(ref) for ref in mine if _integer(ref) is not None), default=-1) + 1
        fonts = list(mine.values())
        added = 0
        for ref, font in _entries(face, "font").items():
            if ref in standing or ref in theirs_before:
                if ref in theirs_before and _key(theirs_before[ref]) != _key(font):
                    raise _refused(HEADER, say("a font the file has", id=ref))
                continue  # the file's font, or the editor's own it had before the edit
            if font.get("isEmbedded", "0") != "0" or font.get("binaryItemIDRef") is not None:
                raise _refused(HEADER, say("an embedded font"))
            if holder is None:
                raise _refused(HEADER, say("a font"))
            value = str(next_id)
            new = copy.deepcopy(font)
            new.tail = None
            new.set("id", value)
            if fonts:
                fonts[-1].addnext(new)
            else:
                holder.append(new)
            edit.added(new)
            fonts.append(new)
            next_id += 1
            added += 1
            if value != ref:
                ids[ref] = value
            else:
                ids.pop(ref, None)
        if added:
            count = _integer(holder.get("fontCnt"))
            holder.set("fontCnt", str(count + added if count is not None else len(fonts)))
            edit.retagged(holder)
            wrote = True
    return wrote


def merge_changes(o: bytes, n0: bytes, n1: bytes) -> tuple[bytes, bytes]:
    """Hangul's header *o* with the lists of tracked changes and their authors, and whether changes show,
    taken from *n0* to *n1* where a decision or a proposal is undone; and *n0* with them. A list the
    file has changed since is a conflict."""
    from html_mcp_web.received.graft import SpliceConflict, graft

    before, after, mine = (parse_xml(data, HEADER) for data in (n0, n1, o))
    for tag in (f"{{{_HH}}}{name}" for name in ("trackChanges", "trackChangeAuthors", "trackchageConfig")):
        old, new = next(before.iter(tag), None), next(after.iter(tag), None)
        if old is not None and new is not None:
            old.getparent().replace(old, copy.deepcopy(new))
        elif old is not None:
            old.getparent().remove(old)
        elif new is not None:
            if next(mine.iter(tag), None) is not None:  # begun since, with the same numbers for other changes
                raise SpliceConflict(HEADER, etree.QName(tag).localname)
            previous = new.getprevious()
            beside = next(before.iter(previous.tag), None) if previous is not None else None
            if beside is None:
                raise _refused(HEADER, say("the document's settings"))
            beside.addnext(copy.deepcopy(new))
    since = etree.tostring(before, xml_declaration=True, encoding="UTF-8", standalone=True)
    if canonical(before, "hwpx") == canonical(parse_xml(n0, HEADER), "hwpx"):
        return o, n0
    return graft(o, n0, since, HEADER, "hwpx", "file").data, since


def merge_header(o: bytes, n0: bytes, n1: bytes, known: Maps | None = None, mode: str = "editor") -> tuple[bytes, Maps]:
    """Hangul's Contents/header.xml *o* with the character shapes, paragraph shapes, border fills
    and numberings new in *n1* appended, and the maps from the editor's references to the file's.

    A new entry is a copy of the file's entry the editor's is nearest to in n0 (fewest attributes
    and children differing; the lowest such), with only what differs set, as PR 3's patcher
    makes one: the editor's ways of writing every entry (rhwp writes shadeColor "none" as
    "#FFFFFFFF") stay out. It goes last, under the next id, and raises the list's itemCnt. An entry
    n0 has that n1 changed, or any other change to the header, is refused. In *mode* "file" bullets and
    tabs are merged too, and a list the file has not is begun."""
    lists = _FILE_LISTS if mode == "file" else _HEADER_LISTS
    maps: Maps = {kind: dict(ids) for kind, ids in (known or {}).items()}
    if n0 == n1:
        return o, {kind: ids for kind, ids in maps.items() if ids}
    before, after = parse_xml(n0, HEADER), parse_xml(n1, HEADER)
    if _without_lists(before, lists) != _without_lists(after, lists):
        raise _refused(HEADER, say(_header_change(before, after)))
    edit = PartEdit(o, HEADER)
    wrote = _merge_fonts(edit, before, after, maps)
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

    for holder_name, entry_name, kind in lists:
        holder = _holder(edit.root, holder_name)
        if holder is None and mode == "file" and _holder(after, holder_name) is not None:
            holder = _begun(edit, _holder(after, holder_name))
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
                    raise _refused(HEADER, say("a look the file already has", kind=entry_name, id=ref))
                continue
            if ref in theirs_before and _key(theirs_before[ref]) == _key(entry):
                continue  # the editor's own entry, which it had before the edit: not the owner's
            if holder is None or not standing and mode != "file":
                raise _refused(HEADER, say("a look with nothing to copy", kind=entry_name))
            if standing:
                base = min(standing, key=lambda candidate: (_distance(theirs_before[candidate], entry, key, keyed),
                                                           _integer(candidate) if _integer(candidate) is not None else 0))
                new = _derived(mine[standing[base]], theirs_before[base], entry, maps)
            else:
                new = copy.deepcopy(entry)
                new.tail = None
                remap(new, maps, "hwpx")
            if not entries:
                next_id = _integer(entry.get("id")) or 0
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
            if edit.received_path(holder) is not None:
                edit.retagged(holder)
            wrote = True
    return (edit.to_bytes() if wrote else o), {kind: ids for kind, ids in maps.items() if ids}


def _begun(edit: PartEdit, theirs: etree._Element) -> etree._Element:
    """The list *theirs* of another version of the header, begun empty in the file's where it stands there."""
    before = theirs.getprevious()
    while before is not None and next(edit.root.iter(before.tag), None) is None:
        before = before.getprevious()
    if before is None:
        raise _refused(HEADER, say("the document's settings"))
    new = etree.Element(theirs.tag, theirs.attrib, nsmap=theirs.nsmap)
    new.set("itemCnt", "0")
    next(edit.root.iter(before.tag)).addnext(new)
    edit.added(new)
    return new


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
            raise _refused(self.name, say(what))

    def fresh_entries(self, tag: str, id_name: str, kind: str, maps: Maps, fresh_id,
                      standing: dict | None = None) -> list[etree._Element]:
        """n1's entries of *tag* that are new, as copies under ids the file has free (mapped in
        maps[kind]); an entry n0 has that n1 changed is refused. *standing*: the file's ids of the
        entries a new one may be, by _relationship()."""
        mine = self.entries(self.edit.root, tag, id_name)
        theirs_before = self.entries(self.before, tag, id_name)
        ids = maps.setdefault(kind, {})
        taken = set(mine)
        out = []
        for ref, entry in self.entries(self.after, tag, id_name).items():
            if ref in theirs_before and ids.get(ref, ref) in mine:
                if canonical(theirs_before[ref], "docx") != canonical(entry, "docx"):
                    raise _refused(self.name, say("a style or numbering the file has", kind=etree.QName(tag).localname,
                                                  id=ref))
                continue
            if ref in theirs_before and canonical(theirs_before[ref], "docx") == canonical(entry, "docx"):
                continue  # the editor's own entry (a default style), which it had before the edit
            stands = (standing or {}).get(_relationship(entry))
            value = stands or (ref if ref not in taken else fresh_id(ref, taken))
            taken.add(value)
            if value != ref:
                ids[ref] = value
            else:
                ids.pop(ref, None)
            if stands:
                continue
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
    (image, hyperlink, numbering, styles, header, footer, comments) and name a part of the package of that
    kind, or be a hyperlink to an http(s) or mailto address; a new part needs a content type. Only
    the parts that change are returned; a part n1 adds whole is new_parts', not merged here."""
    maps: Maps = {kind: dict(ids) for kind, ids in (known or {}).items()}
    added = new_parts(list(o_parts), list(n0_parts), n1_parts, "docx")
    parts = {name.lower(): data for name, data in [*o_parts.items(), *added.items()]}
    content_type = _content_type_of(o_parts, n1_parts)
    tables: dict[str, _Table] = {}
    for name in [_NUMBERING, _STYLES, *sorted(name for name in n1_parts if _rels(name))]:
        if name not in n1_parts or name not in n0_parts or n0_parts[name] == n1_parts[name]:
            continue
        if name not in o_parts:
            if canonical(parse_xml(n0_parts[name], name), "opc") == canonical(parse_xml(n1_parts[name], name), "opc"):
                continue
            raise ReceivedFileError(say("part not in file", part=shown(name)))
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
        styles.others_unchanged({style}, "the default formatting")
        last = styles.edit.root.findall(style)
        for new in styles.fresh_entries(style, _w("styleId"), "styleId", maps, _suffixed):
            for pointer in new.iter(_w("basedOn"), _w("next"), _w("link")):
                _remap_attribute(pointer, _w("val"), maps.get("styleId"))
            pending.append((styles, new, last, []))
    for name, table in tables.items():
        if _rels(name):
            relationship = f"{{{_PACKAGE_RELS}}}Relationship"
            table.others_unchanged({relationship}, "a relationship's settings")
            kind = f"rId:{_rels_source(name)}"
            mine = table.entries(table.edit.root, relationship, "Id")
            for ref, entry in table.entries(table.before, relationship, "Id").items():
                unmapped = maps.get(kind, {}).get(ref, ref) == ref
                if ref in mine and unmapped and _relationship(mine[ref]) != _relationship(entry):
                    raise _refused(name, say("a renumbered relationship", id=ref))
            last = table.edit.root.findall(relationship)
            kinds = [entry.get("Type") for entry in last]
            # An image the file links already (one put back after it was replaced) keeps its link.
            images = {_relationship(entry): ref for ref, entry in reversed(mine.items())
                      if entry.get("Type") == f"{_OFFICE_RELS}/image"}
            for new in table.fresh_entries(relationship, "Id", kind, maps, _next_rid, images):
                if new.get("Type") in _COMMENT_LINKS and new.get("Type") in kinds:
                    continue  # the editor dropped the part with its last comment; the file's stayed
                _check_relationship(name, new, parts, content_type, kinds)
                kinds.append(new.get("Type"))
                pending.append((table, new, last, []))
    # A relationships part the editor added whole (the first picture or link of a header) is
    # new_parts', but each of its relationships is one a save adds, checked the same way, and it
    # is named as Word names a part's relationships (part names ignore case, so another spelling
    # would be read as that part's too).
    names = {*o_parts, *added}
    for name, data in added.items():
        if _rels(name):
            kinds: list[str] = []
            for entry in parse_xml(data, name).iter(f"{{{_PACKAGE_RELS}}}Relationship"):
                _check_relationship(name, entry, parts, content_type, kinds)
                kinds.append(entry.get("Type"))
            folder, _, base = name.rpartition("/")
            if not (folder.endswith("_rels") and base.endswith(".rels") and _rels_source(name) in names):
                raise ReceivedFileError(say("part added", part=name, why=say("why: bad name")))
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


def merge_comments(o_parts: dict[str, bytes], n0_parts: dict[str, bytes], n1_parts: dict[str, bytes],
                   mode: str = "editor") -> dict[str, bytes]:
    """Word's comments.xml and commentsExtended.xml with n0 to n1's change, by w:id and w15:paraId:
    new comments appended, changed ones written as a paragraph's text is, gone ones removed, and
    every other entry's bytes kept. Only the parts that change are returned; one the file has not
    is n1's (new_parts'), in the file's styles.

    An editor drops both parts with the last comment and makes them again with the next: the file
    keeps them, empty between. A new comment under a number the file uses since is refused, in
    file mode so is a comment changed since (graft.SpliceConflict). A thread names a comment by its
    last paragraph's w14:paraId, the file's own where it has one, else the editor's is written."""
    from html_mcp_web.received.graft import SpliceConflict, _Graft
    from html_mcp_web.received.rules import DocxRules

    if all(n0_parts.get(name) == n1_parts.get(name) for name in COMMENT_PARTS):
        return {}

    def entries(parts: dict[str, bytes], name: str, tag: str, id_name: str) -> dict[str, etree._Element]:
        return {kid.get(id_name, ""): kid for kid in parse_xml(parts[name], name) if kid.tag == tag} \
            if name in parts else {}

    def last(comment: etree._Element) -> etree._Element | None:
        return next((p for p in reversed(comment) if p.tag == _w("p")), None)

    style_ids = {style.get(_w("styleId")) for style in parse_xml(o_parts[_STYLES], _STYLES).iter(_w("style"))} \
        if _STYLES in o_parts else set()
    comment = _w("comment")
    before, after = (entries(parts, COMMENTS, comment, _w("id")) for parts in (n0_parts, n1_parts))
    added = COMMENTS not in o_parts
    if added and before:  # comments the editor shows and the file has not under this name
        raise ReceivedFileError(say("part not in file", part=COMMENTS))
    if added and not after:
        return {}
    edit = PartEdit(n1_parts[COMMENTS] if added else o_parts[COMMENTS], COMMENTS)
    mine = {kid.get(_w("id"), ""): kid for kid in edit.root if kid.tag == comment}
    work = _Graft(edit, "docx", mode, DocxRules() if mode == "editor" else None)

    def checked(id: str, entry: etree._Element) -> None:
        inside = DocxRules().refused_inside(None, None, entry)
        if inside:
            raise ReceivedFileError(say("comment holds", id=id, what=inside))

    def in_the_files_styles(entry: etree._Element) -> bool:
        gone = [style for style in entry.iter(_w("pStyle"), _w("rStyle")) if style.get(_w("val")) not in style_ids]
        for style in gone:
            settings = style.getparent()
            settings.remove(style)
            if not len(settings):
                settings.getparent().remove(settings)
        return bool(gone)

    wrote = False
    if added:
        for id, entry in mine.items():
            if mode == "editor":
                checked(id, entry)
            if in_the_files_styles(entry):
                edit.changed(entry)
                wrote = True
    else:
        previous = None  # the comment of the file before the next new one, in n1's order
        for id, entry in after.items():
            if id in before:
                if canonical(before[id], "docx") != canonical(entry, "docx"):
                    if id not in mine:
                        raise ReceivedFileError(say("comment not in file", id=id))
                    if mode == "file" and canonical(mine[id], "docx") != canonical(before[id], "docx"):
                        raise SpliceConflict(say("comment", id=id), "".join(entry.itertext(_w("t"))))
                    work.stack.append((mine[id], before[id], entry))
                    while work.stack:
                        work.frame(*work.stack.pop())
                    wrote = True
            elif id in mine:
                raise ReceivedFileError(say("comment number", id=id))
            else:
                if mode == "editor":
                    checked(id, entry)
                new = copy.deepcopy(entry)
                new.tail = None
                in_the_files_styles(new)
                if previous is not None:
                    previous.addnext(new)
                else:
                    edit.root.append(new) if mode == "editor" or not len(edit.root) else edit.root.insert(0, new)
                edit.added(new)
                mine[id] = new
                wrote = True
            previous = mine.get(id, previous)
        for id, entry in before.items():
            if id not in after and id in mine:
                if mode == "file" and canonical(mine[id], "docx") != canonical(entry, "docx"):
                    raise SpliceConflict(say("comment", id=id), "".join(entry.itertext(_w("t"))))
                edit.remove(mine.pop(id))
                wrote = True

    # The threads. The file's name for each of the editor's paragraph ids, and the comment it is.
    out = {}
    names: dict[str, str] = {}
    owner: dict[str, etree._Element] = {}
    for theirs in (before, after):
        for id, entry in theirs.items():
            p, own = last(entry), last(mine[id]) if id in mine else None
            if p is not None and p.get(_PARA_ID) is not None:
                kept = own.get(_PARA_ID) if own is not None else None
                names[p.get(_PARA_ID)] = kept or p.get(_PARA_ID)
                if own is not None and kept is None:
                    owner[p.get(_PARA_ID)] = own

    def named(entry: etree._Element) -> etree._Element:
        """*entry* by the file's paragraph ids, each written into the comment that has none."""
        nonlocal wrote
        new = copy.deepcopy(entry)
        new.tail = None
        for name in (_EX_ID, _EX_PARENT):
            value = new.get(name)
            if value is None:
                continue
            new.set(name, names.get(value, value))
            if value in owner:
                p = owner.pop(value)
                p.set(_PARA_ID, value)
                if edit.received_path(p) is not None:
                    edit.retagged(p)
                wrote = True
        return new

    before, after = (entries(parts, COMMENTS_EXTENDED, _EX, _EX_ID) for parts in (n0_parts, n1_parts))
    if COMMENTS_EXTENDED in o_parts:
        threads = PartEdit(o_parts[COMMENTS_EXTENDED], COMMENTS_EXTENDED)
        mine_ex = {kid.get(_EX_ID, ""): kid for kid in threads.root if kid.tag == _EX}
        moved = False
        previous = None
        for id, entry in after.items():
            own = mine_ex.get(names.get(id, id))
            if id not in before:
                if own is not None:
                    raise ReceivedFileError(say("comment number", id=id))
                own = named(entry)
                if previous is not None:
                    previous.addnext(own)
                else:
                    threads.root.append(own) if mode == "editor" or not len(threads.root) \
                        else threads.root.insert(0, own)
                threads.added(own)
                moved = True
            elif canonical(before[id], "opc") != canonical(entry, "opc"):
                if own is None:
                    raise ReceivedFileError(say("comment not in file", id=id))
                if mode == "file" and dict(own.attrib) != dict(before[id].attrib):
                    raise SpliceConflict(say("comment", id=id), "")
                new = named(entry)
                for name in {*before[id].attrib, *entry.attrib}:
                    if before[id].get(name) == entry.get(name):
                        continue
                    if entry.get(name) is None:
                        own.attrib.pop(name, None)
                    else:
                        own.set(name, new.get(name))
                threads.retagged(own)
                moved = True
            previous = own if own is not None else previous
        for id in before:
            if id not in after and names.get(id, id) in mine_ex:
                threads.remove(mine_ex[names.get(id, id)])
                moved = True
        if moved:
            out[COMMENTS_EXTENDED] = threads.to_bytes()
    elif after and not before:
        threads = PartEdit(n1_parts[COMMENTS_EXTENDED], COMMENTS_EXTENDED)
        for own in [kid for kid in threads.root if kid.tag == _EX]:
            new = named(own)
            if dict(new.attrib) != dict(own.attrib):
                for name, value in new.attrib.items():
                    own.set(name, value)
                threads.retagged(own)
        out[COMMENTS_EXTENDED] = threads.to_bytes()
    elif {id: dict(entry.attrib) for id, entry in before.items()} != {id: dict(entry.attrib) for id, entry in after.items()}:
        raise ReceivedFileError(say("part not in file", part=COMMENTS_EXTENDED))
    if wrote or added:
        out[COMMENTS] = edit.to_bytes()
    return out


def without_comments(parts: dict[str, bytes], ids: set[str]) -> dict[str, bytes]:
    """The comments parts of *parts* without the comments *ids* and their threads; those that change."""
    out, ends = {}, set()
    for name, tag, id_name, gone in ((COMMENTS, _w("comment"), _w("id"), ids), (COMMENTS_EXTENDED, _EX, _EX_ID, ends)):
        if name not in parts:
            continue
        edit = PartEdit(parts[name], name)
        found = [kid for kid in edit.root if kid.tag == tag and kid.get(id_name) in gone]
        for kid in found:
            ends.update(p.get(_PARA_ID) for p in kid.iter(_w("p")) if p.get(_PARA_ID) is not None)
            edit.remove(kid)
        if found:
            out[name] = edit.to_bytes()
    return out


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


def _rels(name: str) -> bool:
    """Whether *name* is a relationships part (part names ignore case)."""
    return name.lower().endswith(".rels")


def sniffed(data: bytes) -> str | None:
    """The picture kind a save adds that *data* is by its first bytes ("png", "jpeg", "gif"), else None."""
    return next((kind for kind, starts in _PICTURE_MAGIC.items() if data.startswith(starts)), None)


def _check_relationship(rels: str, entry: etree._Element, parts: dict[str, bytes], content_type,
                        kinds: list[str]) -> None:
    """Refuse a relationship the editor added unless its type is one a save may add, the part has
    none of that type yet where it may have one (styles, numbering), and its target is a part of
    the package (*parts*, by lowercase name) of the kind the type names (by *content_type*; a
    picture's bytes must be that type), or, for a hyperlink, an http(s) or mailto address with no
    space or control character."""
    kind, target = entry.get("Type", ""), entry.get("Target", "")
    named = kind.rpartition("/")[2]
    if kind not in _NEW_RELATIONSHIPS:
        raise _link_refused(rels, entry, say("why: link kind", kind=named))
    if kind in _ONCE and kind in kinds:
        raise _link_refused(rels, entry, say("why: second", kind=named))
    if entry.get("TargetMode") == "External":
        if (not target.lower().startswith(_EXTERNAL_SCHEMES.get(kind, ()))
                or any(ord(character) <= 32 or ord(character) == 127 for character in target)):
            raise _link_refused(rels, entry, say("why: outside"))
        return
    if kind in _EXTERNAL_SCHEMES:
        raise _link_refused(rels, entry, say("why: inside hyperlink"))
    source = _rels_source(rels)
    folder = source.rpartition("/")[0]
    path = unquote(target)
    resolved = posixpath.normpath(path[1:] if path.startswith("/") else posixpath.join(folder, path))
    if "\\" in path or resolved == ".." or resolved.startswith(("../", "/")) or resolved.lower() not in parts:
        raise _link_refused(rels, entry, say("why: no target"))
    expected = _TARGET_TYPES.get(kind)
    declared = content_type(resolved.lower())
    picture = sniffed(parts[resolved.lower()]) if kind == f"{_OFFICE_RELS}/image" else None
    if expected is not None and not expected(declared) or picture is not None and declared != _PICTURE_TYPES[picture] \
            or kind == f"{_OFFICE_RELS}/image" and picture is None:
        raise _link_refused(rels, entry, say("why: wrong target", kind=say(f"target: {named}")))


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
                raise _refused(_CONTENT_TYPES, say("a content type", part=shown(key[1])))
    added = new_parts(list(o_parts), list(n0_parts), n1_parts, "docx")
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
            raise ReceivedFileError(say("part added", part=shown(name), why=say("why: no type")))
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


def rename_media(parts: dict[str, bytes], names: dict[str, str]) -> dict[str, bytes]:
    """A Word package's *parts* with each picture of *names* under its new name, all at once (two may
    trade theirs), in the relationships and the content types too."""
    names = {name: value for name, value in names.items() if name != value}
    if not names:
        return parts
    out = {names.get(name, name): data for name, data in parts.items()}
    lowered = {name.lower(): value for name, value in names.items()}
    for part in [name for name in out if _rels(name) or name == _CONTENT_TYPES]:
        root, renamed = parse_xml(out[part], part), False
        folder = _rels_source(part).rpartition("/")[0] if part != _CONTENT_TYPES else ""
        for entry in root.iter(f"{{{_PACKAGE_RELS}}}Relationship", f"{{{_TYPES}}}Override"):
            place = "Target" if entry.get("Target") is not None else "PartName"
            path = unquote(entry.get(place) or "")
            if entry.get("TargetMode") == "External":
                continue
            value = lowered.get(posixpath.normpath(
                path[1:] if path.startswith("/") else posixpath.join(folder, path)).lower())
            if value is not None:
                entry.set(place, entry.get(place).rpartition("/")[0] + "/" + value.rpartition("/")[2])
                renamed = True
        if renamed:
            out[part] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return out


def new_parts(o_names: list[str], n0_names: list[str], n1: dict[str, bytes],
              fmt: str | None = None) -> dict[str, bytes]:
    """The entries of *n1* that *n0* has not (media, later comments), in n1's order; never what
    rhwp adds to every file it writes (META-INF/rhwp-byte-alpha, Preview/PrvImage.png).

    Refused: a name the file has (part names ignore case), one that is not a plain relative path
    (empty, absolute, a backslash, a "." or ".." segment), the content types part, a macro or
    program (vbaProject.bin, vbaData.xml, or a .bin, .exe, .dll, .js, .vbs, ... part), a part of
    more than MAX_PICTURE_BYTES, and any part but an XML one (.xml, .rels) that is not a PNG, JPEG
    or GIF by its bytes under a name of that kind. A Hangul file (*fmt* "hwpx") takes only such a
    picture, under BinData/, and its memos' threads."""
    before, file = set(n0_names), {name.lower() for name in o_names}
    out = {}
    for name, data in n1.items():
        if name in before or name in _NEVER_TAKEN or name in (*COMMENT_PARTS, MEMO_THREADS) and name in o_names:
            continue  # (a part the file kept when its last comment or memo went: merge_comments, merge_memos)
        lowered = name.lower()
        base = lowered.rpartition("/")[2]
        extension = base.rpartition(".")[2] if "." in base else ""
        if lowered in file:
            why = say("why: has part")
        elif (not name or name.startswith("/") or "\\" in name
              or any(segment in ("", ".", "..") for segment in name.split("/"))):
            why = say("why: bad name")
        elif lowered == _CONTENT_TYPES.lower():
            why = say("why: content types")
        elif base in _MACROS or extension in _PROGRAMS:
            why = say("why: program")
        elif fmt == "hwpx" and name == MEMO_THREADS:
            _threads(parse_xml(data, name))
            out[name] = data
            continue
        elif fmt == "hwpx" and not (name.startswith(_BIN_DATA) and name.count("/") == 1):
            why = say("why: hangul part")
        elif len(data) > MAX_PICTURE_BYTES:
            why = say("why: picture size", size=str(MAX_PICTURE_BYTES // (1024 * 1024)))
        elif fmt == "hwpx" or not lowered.endswith((".xml", ".rels")):
            why = _picture_refused(extension, data)
            if why is None:
                out[name] = data
                continue
        else:
            out[name] = data
            continue
        raise ReceivedFileError(say("part added", part=shown(name), why=why))
    return out


def _picture_refused(extension: str, data: bytes) -> str | None:
    """Why a new part of *extension* holding *data*, which must be a picture, is refused, or None."""
    if not any(extension in names for names in _PICTURE_EXTENSIONS.values()):
        return say("why: picture kind", kind=extension)
    if extension not in _PICTURE_EXTENSIONS.get(sniffed(data) or "", ()):
        return say("why: not a picture")
    return None


def _threads(root: etree._Element) -> dict[str, etree._Element]:
    """The entries of a memoExtended.xml by memo id; refused when it holds anything else."""
    entries = [kid for kid in root if isinstance(kid.tag, str)]
    if root.tag != f"{{{_HE}}}memosEx" or any(
            kid.tag != f"{{{_HE}}}memo" or set(kid.attrib) != {"id", "parentId"} or len(kid)
            or _integer(kid.get("id")) is None or _integer(kid.get("parentId")) is None for kid in entries):
        raise ReceivedFileError(say("part changed", part=MEMO_THREADS))
    return {kid.get("id"): kid for kid in entries}


def merge_memos(o: bytes, n0: bytes | None, n1: bytes | None, had: set[str], has: set[str]) -> bytes:
    """Hangul's memoExtended.xml *o* with n0 to n1's threads. The entries of a memo that went, which the
    sections *had* and have (*has*) no more, go with it: the editor gives a freed id out again, and
    the entry left behind would make the next memo an answer. The part stays, empty at last, where
    the editor drops it (*n1* None)."""
    before, after = (_threads(parse_xml(data, MEMO_THREADS)) if data is not None else {} for data in (n0, n1))
    edit = PartEdit(o, MEMO_THREADS)
    wrote = False
    mine = _threads(edit.root)
    for id, entry in list(mine.items()):
        if (id in had and id not in has) or (entry.get("parentId") in had and entry.get("parentId") not in has):
            edit.remove(mine.pop(id))
            wrote = True
    for id, entry in after.items():
        parent = entry.get("parentId")
        if id in before and before[id].get("parentId") == parent or id in mine and mine[id].get("parentId") == parent:
            continue
        if id in mine:
            mine[id].set("parentId", parent)
            edit.retagged(mine[id])
        else:
            mine[id] = copy.deepcopy(entry)
            mine[id].tail = None
            edit.root.append(mine[id])
            edit.added(mine[id])
        wrote = True
    return edit.to_bytes() if wrote else o


def name_pictures(o_parts: dict[str, bytes], *sides: dict[str, bytes]) \
        -> list[tuple[dict[str, bytes], dict[str, str]]]:
    """The Hangul editor's two outputs, *sides* (n0 and n1), with their pictures under the file's items
    and names, each with the ids that changed, the editor's to the file's. rhwp numbers the pictures
    it opens in the order of their list, whatever the file calls them, gives the number of a picture
    undone to the next one, and names a picture by what its file was called. So a picture is known
    by its bytes: each is one the file holds, or a new one, which gets a free number and the name of
    what its bytes are. An object that is no picture a save adds (an OLE one, a BMP) goes by its item
    where its bytes are not the file's. One the file holds and n0 has not is the file's own put back, and left out of
    n1, where it would be a part to add."""
    if any(HWPX_CONTENT not in parts for parts in (o_parts, *sides)):
        return [(parts, {}) for parts in sides]
    tag = f"{{{_OPF}}}item"

    def listed(parts: dict[str, bytes]) -> tuple[etree._Element, list[etree._Element]]:
        root = parse_xml(parts[HWPX_CONTENT], HWPX_CONTENT)
        return root, [item for item in root.iter(tag)
                      if (item.get("href") or "").startswith(_BIN_DATA) and item.get("href") in parts]

    def named(item: etree._Element) -> tuple[str, str, str]:
        return item.get("id") or "", item.get("href"), item.get("media-type") or ""

    root, mine = listed(o_parts)
    order = [named(item) for item in mine]  # the names given, the file's first
    left = [(named(item), o_parts[item.get("href")]) for item in mine]  # the file's no picture has yet
    taken = {(item.get("id") or "").lower() for item in root.iter(tag)} | {name.lower() for name in o_parts}
    given: dict[tuple[str, bytes], tuple[str, str, str]] = {}

    def name_of(item: etree._Element, data: bytes) -> tuple[str, str, str]:
        (id, href, media_type), kind = named(item), sniffed(data)
        if (id, data) in given:
            return given[id, data]
        same = [one for one in left if one[1] == data] or [
            one for one in left if one[0][0] == id and kind is None and sniffed(one[1]) is None]
        if same:
            found = next((one for one in same if one[0][0] == id), same[0])
            left.remove(found)
            return given.setdefault((id, data), found[0])
        stem, _, ending = href.rpartition(".")
        if kind:
            ending = ending if ending.lower() in _PICTURE_EXTENSIONS[kind] else _PICTURE_EXTENSIONS[kind][0]
            media_type = _PICTURE_TYPES[kind]
        name, number = id, 1
        while name.lower() in taken or f"{stem}.{ending}".lower() in taken:
            name, stem, number = f"image{number}", f"{_BIN_DATA}image{number}", number + 1
        order.append((name, f"{stem}.{ending}", media_type))
        taken.update((name.lower(), order[-1][1].lower()))
        return given.setdefault((id, data), order[-1])

    names = []
    for parts in sides:
        root, items = listed(parts)
        names.append((root, [(item, name_of(item, parts[item.get("href")])) for item in items]))
    own = {named(item) for item in mine} - {name for _, name in names[0][1]}
    if all(named(item) == name and name not in own for _, items in names for item, name in items):
        return [(parts, {}) for parts in sides]
    out = []
    for parts, (root, items) in zip(sides, names):
        renamed = {item.get("href") for item, _ in items}
        written = {name: data for name, data in parts.items() if name not in renamed}
        kept, ids = {}, {}
        holder = items[0][0].getparent() if items else None  # the manifest
        for item, name in items:
            data = parts[item.get("href")]
            ids[item.get("id") or ""] = name[0]
            item.getparent().remove(item)
            if name in own:
                continue
            for attribute, value in zip(("id", "href", "media-type"), name):
                item.set(attribute, value)
            item.tail = None
            kept[name] = item
            written[name[1]] = data
        for name in sorted(kept, key=order.index):
            holder.append(kept[name])
        written[HWPX_CONTENT] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        out.append((written, {id: name for id, name in ids.items() if id != name}))
    return out


def merge_manifest(o: bytes, n0: bytes, n1: bytes, added: dict[str, bytes], dropped: frozenset[str] = frozenset()) \
        -> bytes:
    """Hangul's Contents/content.hpf *o* with an opf:item for each picture *added* (new_parts'),
    copied from n1's: its href the part, its media-type the picture's, embedded, under an id the
    file does not use. The item of a picture part the editor *dropped* (rhwp drops a deleted
    picture's) stays, as the part does, unused. Anything else n1 changed in the list, an item for
    a part not added, or a part added with no item is refused."""
    item = f"{{{_OPF}}}item"
    before, after = parse_xml(n0, HWPX_CONTENT), parse_xml(n1, HWPX_CONTENT)

    def items(root):
        return [kid for kid in root.iter(item)]

    known = {_key(kid) for kid in items(before)}
    new = [kid for kid in items(after) if _key(kid) not in known]

    def bare(root):
        copied = copy.deepcopy(root)
        for kid in [kid for kid in copied.iter(item) if _key(kid) not in known or kid.get("href") in dropped]:
            kid.getparent().remove(kid)
        return _key(copied)

    if bare(before) != bare(after):
        raise _refused(HWPX_CONTENT, say("the picture list"))
    listed = {kid.get("href"): kid for kid in new}
    for name in added:
        if name not in listed:
            raise ReceivedFileError(say("part added", part=shown(name), why=say("why: unlisted")))
    if not new:
        return o
    edit = PartEdit(o, HWPX_CONTENT)
    manifest = next(edit.root.iter(f"{{{_OPF}}}manifest"), None)
    ids = {kid.get("id") for kid in edit.root.iter(item)}
    wrote = False
    for kid in new:
        name = kid.get("href") or ""
        if name == MEMO_THREADS and any(have.get("href") == name for have in edit.root.iter(item)):
            continue  # the editor dropped the part with its last memo; the file's stayed, and its item
        kind = "application/xml" if name == MEMO_THREADS else _PICTURE_TYPES.get(sniffed(added.get(name, b"")) or "")
        if (name not in added or kid.get("id") in ids or not kid.get("id") or manifest is None
                or kid.get("media-type") != kind
                or kid.get("isEmbeded", "1") != "1"
                or set(kid.attrib) - {"id", "href", "media-type", "isEmbeded"} or len(kid)):
            raise _refused(HWPX_CONTENT, say("the picture list"))
        copied = copy.deepcopy(kid)
        copied.tail = None
        last = [found for found in manifest if found.tag == item]
        if last:
            last[-1].addnext(copied)
        else:
            manifest.append(copied)
        edit.added(copied)
        ids.add(kid.get("id"))
        wrote = True
    return edit.to_bytes() if wrote else o


# The check


def unresolved(parts: dict[str, bytes], fmt: str) -> list[str]:
    """Every reference in *parts* that names nothing, or nothing of its kind, as
    "<part> <attribute>=<value>", each once.

    hwpx: charPrIDRef, paraPrIDRef and borderFillIDRef (an id in the header's list) in the
    content parts (Contents/*.xml but the header), a picture's binaryItemIDRef (an item of
    Contents/content.hpf whose part *parts* holds, when the list is in *parts*), and a character
    shape's font of each language (hh:fontRef, an id of the header's fonts of that language).
    docx: r:id and r:embed (a relationship of the part; a hyperlink's of type hyperlink, a
    picture's image), w:numId (a w:num of word/numbering.xml, or 0 for none), w:rStyle, w:pStyle
    and w:tblStyle (a w:style of word/styles.xml), a hyperlink's w:anchor (a bookmark of any
    of *parts*, or Word's _top), a w:commentReference's w:id (a comment of word/comments.xml) and
    a w15:commentEx's w15:paraId and w15:paraIdParent (a comment's last paragraph), in every XML
    part."""
    out: dict[str, None] = {}
    if fmt == "hwpx":
        header = parse_xml(parts[HEADER], HEADER) if HEADER in parts else None
        names = {kind: set(_entries(_holder(header, holder), entry)) if header is not None else set()
                 for holder, entry, kind in _HEADER_LISTS}
        images = None
        if HWPX_CONTENT in parts:  # a picture names an embedded image the package holds
            images = {kid.get("id") for kid in parse_xml(parts[HWPX_CONTENT], HWPX_CONTENT).iter(f"{{{_OPF}}}item")
                      if kid.get("href") in parts and (kid.get("href") or "").startswith(_BIN_DATA)
                      and (kid.get("media-type") or "").startswith("image/") and kid.get("isEmbeded", "1") == "1"}
        if header is not None:
            fonts = {face.get("lang"): set(_entries(face, "font")) for face in header.iter(f"{{{_HH}}}fontface")}
            for reference in header.iter(f"{{{_HH}}}fontRef"):
                for language, attribute in _FONT_LANGUAGES.items():
                    value = reference.get(attribute)
                    if value is not None and value not in fonts.get(language, set()):
                        out[f"{HEADER} fontRef {attribute}={value}"] = None
        for name, data in parts.items():
            if not (name.startswith("Contents/") and name.endswith(".xml")) or name == HEADER:
                continue
            for node in parse_xml(data, name).iter(etree.Element):
                for attribute, kind in _HWPX_REFS.items():
                    value = node.get(attribute)
                    if value is not None and value not in names[kind]:
                        out[f"{name} {attribute}={value}"] = None
                value = node.get("binaryItemIDRef")
                if value is not None and images is not None and value not in images:
                    out[f"{name} binaryItemIDRef={value}"] = None
        return list(out)
    if fmt != "docx":
        raise ValueError(f"no references in {fmt!r}")

    def ids(name: str, tag: str, attribute: str) -> set[str]:
        return ({kid.get(attribute) for kid in parse_xml(parts[name], name).iter(tag)} if name in parts else set())

    numbers = ids(_NUMBERING, _w("num"), _w("numId")) | {"0"}
    style_ids = ids(_STYLES, _w("style"), _w("styleId"))
    trees = {name: parse_xml(data, name) for name, data in parts.items()
             if name.endswith(".xml") and name != _CONTENT_TYPES}
    comments = list(trees[COMMENTS].iter(_w("comment"))) if COMMENTS in trees else []
    comment_ids = {comment.get(_w("id")) for comment in comments}
    comment_ends = {([*comment.iter(_w("p"))] or [comment])[-1].get(_PARA_ID) for comment in comments}
    bookmarks = {mark.get(_w("name")) for root in trees.values() for mark in root.iter(_w("bookmarkStart"))}
    for name, root in trees.items():
        folder, _, base = name.rpartition("/")
        rels = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
        relationships = ({kid.get("Id"): kid.get("Type") for kid in parse_xml(parts[rels], rels)
                          .iter(f"{{{_PACKAGE_RELS}}}Relationship")} if rels in parts else {})
        for node in root.iter(etree.Element):
            for attribute, shown_name in _DOCX_REF_ATTRIBUTES.items():
                value = node.get(attribute)
                if value is None:
                    continue
                kind = _LINK_KINDS.get((node.tag, attribute))
                if value not in relationships or kind is not None and relationships[value] != kind:
                    out[f"{name} {shown_name}={value}"] = None
            if node.tag in _DOCX_REF_ELEMENTS:
                shown_name, kind = _DOCX_REF_ELEMENTS[node.tag]
                value = node.get(_w("val"))
                if value is not None and value not in (numbers if kind == "numId" else style_ids):
                    out[f"{name} {shown_name}={value}"] = None
            if node.tag == _w("commentReference") and node.get(_w("id")) not in comment_ids:
                out[f"{name} w:commentReference={node.get(_w('id'))}"] = None
            if node.tag == _EX:
                for attribute in (_EX_ID, _EX_PARENT):
                    value = node.get(attribute)
                    if value is not None and value not in comment_ends:
                        out[f"{name} w15:{etree.QName(attribute).localname}={value}"] = None
            if node.tag == _w("hyperlink"):
                value = node.get(_w("anchor"))
                if value is not None and value not in bookmarks and value not in _BUILT_IN_BOOKMARKS:
                    out[f"{name} w:anchor={value}"] = None
    return list(out)
