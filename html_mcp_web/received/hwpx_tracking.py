"""The tracked changes of a Hangul file: listed, decided and proposed.

Hangul marks a change in the text, between hp:insertBegin or hp:deleteBegin and its end (Id pairs
the two, TcId names the change), and keeps who made it and when in Contents/header.xml. The editor
(rhwp) shows none of it, so html-mcp works on the file itself.

python-hwpx makes each change on a document of its own; what it made is written into the received
bytes at the smallest elements (graft), so only the header's lists of changes and authors and the
paragraphs concerned move. What the text says is then compared with what the decision or the
proposal must make of it (_said): a struck-out word never comes back as text by accident, and no
other change goes along unseen. A change python-hwpx would guess at is not decided: one whose mark
has no end of the same Id in its paragraph (it drops the mark and keeps the struck-out words), a
change of format (the look before is not in the file), and one number used for two kinds.

A proposal in a file set to hide its changes also sets hh:trackchageConfig to show them, as
python-hwpx does: hidden, the old and the new words would read as one text.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.hwpx_import import HP
from html_mcp_web.received.package import Package, ReceivedFileError, cut, parse_xml
from html_mcp_web.received.registry import HEADER
from html_mcp_web.received.wording import say

if TYPE_CHECKING:
    import hwpx

_HH = "http://www.hancom.co.kr/hwpml/2011/head"
_P, _RUN, _T = (f"{{{HP}}}{name}" for name in ("p", "run", "t"))
#: Each mark by its tag: what it does and whether it opens the change.
_MARKS = {f"{{{HP}}}{kind}{end}": (kind, end == "Begin") for kind in ("insert", "delete") for end in ("Begin", "End")}
_FORMATS = ("charshape", "parashape")
_CHANGE, _AUTHOR, _LISTS = f"{{{_HH}}}trackChange", f"{{{_HH}}}trackChangeAuthor", (
    f"{{{_HH}}}trackChanges", f"{{{_HH}}}trackChangeAuthors")
#: The section's own settings, which stay when the words around them go.
_SETUP = (f"{{{HP}}}secPr", f"{{{HP}}}colPr")


@dataclass
class Change:
    """One tracked change: its number (TcId), what it does, who made it and when, the words it holds (an
    object by its name in brackets, a table by the words of its cells), and the first top-level paragraph (counted from 0 in *part*) that marks it."""

    id: int
    kind: Literal["insert", "delete", "other"]
    author: str
    date: str | None
    text: str
    part: str
    paragraph: int
    decidable: bool


def _number(value: str | None) -> int | None:
    value = (value or "").strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 18 else None


def _own(p: etree._Element) -> list[tuple[etree._Element | None, str]]:
    """What the paragraph *p* itself holds, in order: ("", text) pieces, and each element of a run or a
    text with "" (a mark, a tab, a table, whose own paragraphs are not read here)."""
    out: list[tuple[etree._Element | None, str]] = []
    for run in p.iterchildren(_RUN):
        for kid in run.iterchildren(etree.Element):
            if kid.tag != _T:
                out.append((kid, ""))
                continue
            out.append((None, kid.text or ""))
            for inner in kid.iterchildren(etree.Element):
                out += [(inner, ""), (None, inner.tail or "")]
    return out


def _pairs(own: list) -> dict[etree._Element, etree._Element]:
    """Each opening mark of a paragraph (*own*: _own()) with the end Hangul pairs it with: the first of
    its kind and Id after it."""
    out, marks = {}, [node for node, _ in own if node is not None and node.tag in _MARKS]
    for index, mark in enumerate(marks):
        kind, opens = _MARKS[mark.tag]
        if opens and mark.get("Id"):
            end = next((later for later in marks[index + 1:]
                        if _MARKS[later.tag] == (kind, False) and later.get("Id") == mark.get("Id")), None)
            if end is not None:
                out[mark] = end
    return out


Pieces = list[tuple[frozenset, str]]


def _pieces(p: etree._Element) -> Pieces:
    """The paragraph *p*'s own content in pieces, each with the changes it stands in as (kind, TcId): its
    text, and "<tag>" for anything else but the section's settings."""
    own = _own(p)
    pairs = _pairs(own)
    ends = {end: begin for begin, end in pairs.items()}
    opened: list[etree._Element] = []
    out: Pieces = []
    for node, text in own:
        if node is None or node.tag not in _MARKS:
            if node is not None:
                text = "" if node.tag in _SETUP or any(kid.tag in _SETUP for kid in node) else f"<{node.tag}>"
            out.append((frozenset((_MARKS[mark.tag][0], mark.get("TcId")) for mark in opened), text))
        elif node in pairs:
            opened.append(node)
        elif node in ends:
            opened.remove(ends[node])
    return out


def shown_text(p: etree._Element) -> list[tuple[etree._Element | None, str]]:
    """What the paragraph *p* itself shows, in order: (None, text) without its struck-out words, and (table, "")."""
    nodes = [node for node, _ in _own(p) if node is None or node.tag not in _MARKS]
    return [(node, "") if node is not None else (None, text) for node, (inside, text) in zip(nodes, _pieces(p))
            if (node is None or node.tag == f"{{{HP}}}tbl") and not any(kind == "delete" for kind, _ in inside)]


#: What a change holds beside words, by the name of its element.
_OBJECTS = {"pic": "[picture]", "equation": "[equation]", "chart": "[chart]", "ole": "[embedded object]", "footNote": "[footnote]",
            "endNote": "[endnote]", "header": "[header]", "footer": "[footer]", "bookmark": "[bookmark]", "pageNum": "[page number]",
            "autoNum": "[number]", "newNum": "[number]", "indexmark": "[index mark]", "hiddenComment": "[hidden comment]",
            **dict.fromkeys(("line", "rect", "ellipse", "arc", "polygon", "curve", "connectLine", "container", "textart"), "[drawing]"),
            **dict.fromkeys(("checkBtn", "radioBtn", "btn", "edit", "comboBox", "listBox", "scrollBar"), "[form]"),
            "tab": "\t", "lineBreak": "\n", "nbSpace": " ", "fwSpace": " ", "hyphen": "-", "titleMark": "", "fieldEnd": "",
            "colPr": "", "secPr": ""}


def _named(node: etree._Element) -> str:
    """How a change says it holds the element *node*."""
    name = etree.QName(node).localname
    if name == "ctrl":
        return "".join(_named(kid) for kid in node.iterchildren(etree.Element))
    if name == "fieldBegin":
        return "[memo]" if node.get("type") == "MEMO" else "[field]"
    if name == "tbl":
        return "\n".join(" | ".join(
            " ".join("".join(text if one is None else _named(one) for one, text in _own(p) if one is None or one.tag not in _MARKS)
                     for p in cell.iterfind(f"{{{HP}}}subList/{_P}"))
            for cell in row.iterchildren(f"{{{HP}}}tc")) for row in node.iterchildren(f"{{{HP}}}tr"))
    return _OBJECTS.get(name, "[object]")


def _said(pieces: Pieces, decided: set[str] = frozenset(), gone: str | None = None) -> Pieces:
    """*pieces* joined where they stand in the same changes, once the changes *decided* are: the words of
    those of the kind *gone* leave, and the others' stand in them no more."""
    out: Pieces = []
    for inside, text in pieces:
        if not text or any(kind == gone and id in decided for kind, id in inside):
            continue
        inside = frozenset(change for change in inside if change[1] not in decided)
        if out and out[-1][0] == inside:
            out[-1] = (inside, out[-1][1] + text)
        else:
            out.append((inside, text))
    return out


def _all(root: etree._Element, decided: set[str] = frozenset(), gone: str | None = None) -> Pieces:
    """_said() of every paragraph under *root* in order, without those of an object that leaves."""
    pieces: Pieces = []
    left: set[etree._Element] = set()
    for p in root.iter(_P):
        if any(above in left for above in p.iterancestors()):
            continue
        pieces += _pieces(p)
        if gone is None:
            continue
        opened: list[etree._Element] = []
        own = _own(p)
        pairs = _pairs(own)
        for node, _ in own:
            if node is None:
                continue
            if node in pairs and _MARKS[node.tag][0] == gone and node.get("TcId") in decided:
                opened.append(pairs[node])
            elif node in opened:
                opened.remove(node)
            elif opened and node.tag not in _MARKS:
                left.add(node)
    return _said(pieces, decided, gone)


def _sections(file: Package) -> dict[str, etree._Element]:
    return {name: parse_xml(file.read(name), name) for name in file.sections}


def _hangul(data: bytes) -> Package:
    file = Package.open(data)
    if file.format != "hwpx":
        raise ReceivedFileError(say("other format", version="the file", fmt="hwpx"))
    return file


def changes(data: bytes) -> list[Change]:
    """The tracked changes the text of the Hangul file *data* marks, in the order they come."""
    file = _hangul(data)
    header = parse_xml(file.read(HEADER), HEADER)
    entries = {(entry.get("id") or "").strip(): entry for entry in header.iter(_CHANGE)}
    authors = {author.get("id"): author.get("name") or "" for author in header.iter(_AUTHOR)}
    only = next(iter(authors.values())) if len(authors) == 1 else ""  # Hangul may number a lone author otherwise
    found: dict[str, Change] = {}
    for part, root in _sections(file).items():
        for index, block in enumerate(root.iterchildren(etree.Element)):
            for p in block.iter(_P):
                own = _own(p)
                pairs = _pairs(own)
                marks = [(node.get("TcId") or "", _MARKS[node.tag][0], node in pairs) for node, _ in own
                         if node is not None and node.tag in _MARKS and _MARKS[node.tag][1]]
                marks += [(p.get("paraTcId"), "other", False)] if p.get("paraTcId") is not None else []
                marks += [(run.get("charTcId"), "other", False) for run in p.iterchildren(_RUN)
                          if run.get("charTcId") is not None]
                for name, kind, ended in marks:
                    entry = entries.get(name.strip())
                    if name not in found:
                        number = _number(name)
                        found[name] = Change(
                            number if number is not None else -1, kind,
                            authors.get(entry.get("authorID"), only) if entry is not None else "",
                            entry.get("date") if entry is not None else None, "", part, index,
                            number is not None and name == str(number)
                            and (entry is None or (entry.get("type") or "").lower() not in _FORMATS))
                    change = found[name]
                    change.decidable = change.decidable and ended and change.kind == kind
                nodes = [node for node, _ in own if node is None or node.tag not in _MARKS]
                for node, (inside, text) in zip(nodes, _pieces(p)):
                    for name in {id for _, id in inside}:
                        if name in found:
                            found[name].text += text if node is None else _named(node)
    return list(found.values())


def _open(data: bytes) -> hwpx.HwpxDocument:
    import hwpx

    return hwpx.HwpxDocument.open(data)


def decide(data: bytes, ids: list[int], accept: bool) -> bytes:
    """*data* with the tracked changes *ids* accepted or rejected; refused as a whole when one of them
    cannot be, or when somebody else's change stands in words that would go."""
    from hwpx.errors import HwpxError

    listed = {change.id: change for change in changes(data)}
    for id in ids:
        if id not in listed:
            raise ReceivedFileError(say("no change", id=str(id)))
        if not listed[id].decidable:
            raise ReceivedFileError(say("change undecidable", id=str(id), text=cut(listed[id].text, 40)))
    if not ids:
        return data
    decided, gone = {str(id) for id in ids}, "delete" if accept else "insert"
    before = _sections(_hangul(data))
    with _open(data) as doc:
        try:
            for id in dict.fromkeys(ids):
                (doc.tracking.accept if accept else doc.tracking.reject)(change=id)
            theirs = doc.to_bytes()
        except HwpxError as error:
            raise ReceivedFileError(say("tracking refused", why=str(error))) from error

    def others(roots) -> Counter:
        return Counter((mark.tag, mark.get("TcId")) for root in roots.values() for mark in root.iter(*_MARKS)
                       if mark.get("TcId") not in decided)

    after = _sections(_hangul(theirs))
    if others(before) != others(after):
        raise ReceivedFileError(say("change inside"))
    if any(_all(before[name], decided, gone) != _all(after[name]) for name in before) or any(
            mark.get("TcId") in decided for root in after.values() for mark in root.iter(*_MARKS)):
        raise ReceivedFileError(say("tracking differs"))
    marked = {name: {_block(mark) for mark in root.iter(*_MARKS) if mark.get("TcId") in decided}
              for name, root in before.items()}
    joined = {name: {index + 1 for index in blocks} if any(
        mark.get("paraend") == "1" for mark in before[name].iter(*_MARKS)) else set() for name, blocks in marked.items()}
    return _written(data, theirs, {name: marked[name] | joined[name] for name in before}, decided)


def propose(data: bytes, edits: list[dict], author: str) -> bytes:
    """*data* with each edit {part, paragraph, old, new} as a tracked change by *author*: *old*, found once
    in the top-level paragraph (or its table), struck out and *new* put after it; *new* alone goes
    at the paragraph's end, *old* alone is only struck out."""
    from hwpx.errors import HwpxError
    from hwpx.oxml import HwpxOxmlParagraph

    if not edits:
        return data
    touched: dict[str, set[int]] = {}
    with _open(data) as doc:
        sections = {section.part_name.lstrip("/"): section for section in doc.oxml.sections}
        for edit in edits:
            part, index, old, new = edit["part"], edit["paragraph"], edit["old"], edit["new"]
            where = say("proposal", part=part, paragraph=str(index))
            blocks = list(sections[part].element.iterchildren(etree.Element)) if part in sections else []
            if not isinstance(index, int) or not 0 <= index < len(blocks):
                raise ReceivedFileError(say("proposal nowhere", where=where))
            if not old and not new:
                raise ReceivedFileError(say("proposal empty", where=where))
            if any(ord(character) < 32 or character in "\ufffe\uffff" for character in new):
                raise ReceivedFileError(say("proposal lines", where=where))
            p, at = _place(blocks[index], old, where)
            pieces = _pieces(p)
            paragraph = HwpxOxmlParagraph(p, sections[part])
            try:
                if not old:
                    made = [("insert", doc.tracking.insert(paragraph, new, author=author))]
                elif not new:
                    made = [("delete", doc.tracking.delete(paragraph, match=old, author=author))]
                else:
                    both = doc.tracking.replace(paragraph, old, new, author=author)
                    made = [("delete", both.delete), ("insert", both.insert)]
            except HwpxError as error:
                raise ReceivedFileError(say("tracking refused", why=str(error))) from error
            marks = {kind: frozenset({(kind, str(change.change_id))}) for kind, change in made}
            head, rest = _cut(pieces, at)
            struck, tail = _cut(rest, len(old))
            meant = [*head, *((marks["delete"], text) for _, text in struck if old),
                     *([(marks["insert"], new)] if new else []), *tail]
            if _said(_pieces(p)) != _said(meant):
                raise ReceivedFileError(say("tracking differs"))
            touched.setdefault(part, set()).add(index)
        theirs = doc.to_bytes()
    return _written(data, theirs, touched)


def _place(block: etree._Element, old: str, where: str) -> tuple[etree._Element, int]:
    """The paragraph of the top-level *block* that holds *old*, and where its text (struck-out words
    counted) has it; the block's own end for no *old*. Refused unless *old* is there once, outside
    every tracked change."""
    if not old:
        if any(kid.tag == f"{{{HP}}}tbl" for run in block.iterchildren(_RUN) for kid in run):
            raise ReceivedFileError(say("proposal table", where=where))
        return block, sum(len(text) for _, text in _pieces(block))
    found = []
    for p in block.iter(_P):
        at = 0
        seen: list[tuple[int, str, bool]] = []  # each character read: its place, itself, whether in a change
        for inside, text in _pieces(p):
            if text.startswith("<{"):
                seen.append((at, "\0", False))  # an object, which no words cross
            elif not any(kind == "delete" for kind, _ in inside):
                seen += [(at + offset, character, bool(inside)) for offset, character in enumerate(text)]
            at += len(text)
        read, start = "".join(character for _, character, _ in seen), -1
        while (start := read.find(old, start + 1)) >= 0:
            found.append((p, seen[start:start + len(old)]))
    if len(found) != 1:
        raise ReceivedFileError(say("proposal not once", where=where, old=cut(old, 40), count=str(len(found))))
    p, characters = found[0]
    if any(changed for _, _, changed in characters) or characters[-1][0] - characters[0][0] != len(old) - 1:
        raise ReceivedFileError(say("proposal in change", where=where, old=cut(old, 40)))
    return p, characters[0][0]


def _cut(pieces: Pieces, at: int) -> tuple[Pieces, Pieces]:
    """*pieces* before and after the character *at*."""
    head: Pieces = []
    for index, (inside, text) in enumerate(pieces):
        if at <= len(text):
            return [*head, (inside, text[:at])], [(inside, text[at:]), *pieces[index + 1:]]
        head.append((inside, text))
        at -= len(text)
    return head, []


def _block(element: etree._Element) -> int:
    """The place of the top-level block of its section that holds *element*."""
    node = element
    while node.getparent().getparent() is not None:
        node = node.getparent()
    return [kid for kid in node.getparent() if isinstance(kid.tag, str)].index(node)


def _written(data: bytes, theirs: bytes, touched: dict[str, set[int]], decided: set[str] | None = None) -> bytes:
    """*data* with the header's lists of changes and authors and the blocks *touched* of each section as
    python-hwpx wrote them in *theirs*, checked. The changes *decided* leave the header; with None a
    proposal is written, which may add changes and set the header to show them."""
    from html_mcp_web.received.graft import graft
    from html_mcp_web.received.registry import MEMO_THREADS, merge_memos
    from html_mcp_web.received.save import fields_kept, memo_ids

    proposing = decided is None
    mine, made = _hangul(data), _hangul(theirs)
    out = {}
    for name in [HEADER, *(name for name, blocks in touched.items() if blocks)]:
        received, wanted = mine.read(name), made.read(name)
        out[name] = graft(received, received, wanted, name, "hwpx", "file").data
        before, after, meant = (parse_xml(part, name) for part in (received, out[name], wanted))
        if canonical(after, "hwpx") != canonical(meant, "hwpx") or not (
                _header_kept(before, after, decided) if name == HEADER else _blocks_only(before, after, touched[name])):
            raise ReceivedFileError(say("tracking differs"))
        if name != HEADER:  # a decision may take whole fields and pictures with its words, never half a field
            fields_kept(received, out[name], *((None, None) if proposing else (received, out[name])), name)
    if MEMO_THREADS in mine.names:  # a memo on words that went takes its place in the threads along
        had, has = ({id for name in mine.sections
                     for id in memo_ids(parse_xml(parts.get(name) or mine.read(name), name))} for parts in ({}, out))
        out[MEMO_THREADS] = merge_memos(mine.read(MEMO_THREADS), None, None, had, has)
    return _packaged(data, {name: part for name, part in out.items() if part != mine.read(name)})


def _packaged(data: bytes, parts: dict[str, bytes]) -> bytes:
    from hwpx.patch import rewrite_package_parts

    from html_mcp_web.received.export import keep_zip_info
    from html_mcp_web.received.save import check_written

    out = keep_zip_info(data, rewrite_package_parts(data, parts))
    check_written(out, data, "hwpx")
    return out


def _header_kept(before: etree._Element, after: etree._Element, decided: set[str] | None) -> bool:
    """Whether two headers differ in the lists of changes and their authors alone, and there only by the
    changes *decided*, which left, or by changes added after the others (None): every other change
    is there as it was, and so is its author."""
    old, new = ([(entry.get("id"), canonical(entry, "hwpx")) for entry in root.iter(_CHANGE)]
                for root in (before, after))
    old = [entry for entry in old if entry[0] not in (decided or ())]
    if (new[:len(old)] if decided is None else new) != old:
        return False
    named = {entry.get("authorID") for entry in after.iter(_CHANGE)}
    mine, theirs = ({author.get("id"): canonical(author, "hwpx") for author in root.iter(_AUTHOR)}
                    for root in (before, after))
    if any(theirs.get(id) != author for id, author in mine.items() if id in named):
        return False
    for root in (before, after):
        for found in list(root.iter(*_LISTS)):
            found.getparent().remove(found)
        for setting in root.iter(f"{{{_HH}}}trackchageConfig") if decided is None else ():
            setting.attrib.pop("flags", None)
    return canonical(before, "hwpx") == canonical(after, "hwpx")


def _blocks_only(before: etree._Element, after: etree._Element, touched: set[int]) -> bool:
    """Whether every top-level block of a section but the *touched* ones is there as it was, in order."""
    left = [canonical(kid, "hwpx") for kid in after if isinstance(kid.tag, str)]
    kept = [canonical(kid, "hwpx") for index, kid in enumerate(kid for kid in before if isinstance(kid.tag, str))
            if index not in touched]
    rest = iter(left)
    return all(any(block == other for other in rest) for block in kept) and len(left) <= len(kept) + len(touched)


def display(data: bytes) -> bytes:
    """*data* for the editor, whose rhwp draws struck-out words as text unless their entry in the header
    says hide="1": every deletion's says so. *data* itself when none has to change."""
    from html_mcp_web.received.splice import PartEdit

    edit = PartEdit(_hangul(data).read(HEADER), HEADER)
    shown_ones = [entry for entry in edit.root.iter(_CHANGE)
                  if (entry.get("type") or "").lower() == "delete" and entry.get("hide") != "1"]
    if not shown_ones:
        return data
    for entry in shown_ones:
        entry.set("hide", "1")
        edit.retagged(entry)
    return _packaged(data, {HEADER: edit.to_bytes()})
