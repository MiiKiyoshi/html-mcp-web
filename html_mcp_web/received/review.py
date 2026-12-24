"""What a save does to a Word file's review: checked against the file, and named in its notes.

flow() reads a part as its reader does: its words with the tracked changes they stand in, what is
tracked of its paragraphs, rows and looks, and its comments' marks, bookmarks, fields, notes and
pictures, in order. kept() refuses a written part that says something other than the editor meant:
where the editor showed the file as it is (o reads as n0), the written part must read as n1;
otherwise no mark of the file may be missing that n0 to n1 did not take away.

went_along() names the tracked changes, comments and bookmarks that left with words the owner
deleted. A change the owner accepted or rejected, or a comment they deleted, is not among them: the
words beside it are still there. memos_gone() does the same for a Hangul file's memos.

unnamed() finds the tracked changes of a Word file that its editor does not list.
"""
from __future__ import annotations

import re
from collections import Counter

from lxml import etree

from html_mcp_web.received.docx_import import W, W14
from html_mcp_web.received.hwpx_import import HP
from html_mcp_web.received.package import Package, ReceivedFileError, cut, parse_xml, shown
from html_mcp_web.received.wording import Said, say


def _w(name: str) -> str:
    return f"{{{W}}}{name}"


_P, _TR, _T, _DEL_TEXT, _AUTHOR, _ID, _NAME = (_w(name) for name in (
    "p", "tr", "t", "delText", "author", "id", "name"))
_INSERTED, _DELETED = (_w("ins"), _w("moveTo")), (_w("del"), _w("moveFrom"))
_LOOKS = (_w("rPrChange"), _w("pPrChange"))
_CHANGES = (*_INSERTED, *_DELETED, *_LOOKS)
_PARA_ID = f"{{{W14}}}paraId"
_BOX = f"{_w('sdtPr')}/{{{W14}}}checkbox"
#: The other marks flow() reads, each with the attribute that tells two of them apart.
_MARKS = {**{_w(name): _ID for name in ("commentRangeStart", "commentRangeEnd", "commentReference", "footnoteReference",
                                        "endnoteReference")},
          **{_w(name): _NAME for name in ("bookmarkStart", "moveFromRangeStart", "moveToRangeStart")},
          _w("fldChar"): _w("fldCharType"), _w("fldSimple"): _w("instr"),
          **{_w(name): None for name in ("bookmarkEnd", "moveFromRangeEnd", "moveToRangeEnd", "drawing", "pict",
                                         "object")}}
_TEXTS = {_T: "text", _DEL_TEXT: "struck", _w("instrText"): "instruction", _w("delInstrText"): "instruction"}
#: The marks whose halves name each other by w:id.
_RANGES = (("commentRangeStart", "commentRangeEnd", "commentReference"), ("bookmarkStart", "bookmarkEnd"),
           ("moveFromRangeStart", "moveFromRangeEnd"), ("moveToRangeStart", "moveToRangeEnd"))
#: The most marks one note names.
_NAMED = 6


def _change(mark: etree._Element) -> tuple:
    return etree.QName(mark).localname, mark.get(_AUTHOR), mark.get(_w("date"))


def flow(root: etree._Element) -> list[tuple]:
    """What the part under *root* says, in order (see the module). The glyph of a check box, which a
    save writes in the file's form, is left out."""
    out: list[tuple] = []
    inside: list[tuple] = []  # the tracked changes open here
    boxes = 0
    for event, node in etree.iterwalk(root, events=("start", "end")):
        if node.tag == _w("sdt") and node.find(_BOX) is not None:
            boxes += 1 if event == "start" else -1
        if node.tag in _CHANGES:
            if event == "start":
                inside.append(_change(node))
                if not len(node) or node.tag in _LOOKS:  # of a paragraph's end, a row or a look
                    out.append(("tracked", _change(node)))
            else:
                inside.pop()
        elif event == "end":
            continue
        elif node.tag in _TEXTS:
            piece, where = _said(node), tuple(inside)
            if boxes or not piece:
                continue
            if out and out[-1][0] == _TEXTS[node.tag] and out[-1][2] == where:
                out[-1] = (out[-1][0], out[-1][1] + piece, where)
            else:
                out.append((_TEXTS[node.tag], piece, where))
        elif node.tag in (_P, _TR):
            out.append((node.tag,))
        elif node.tag in _MARKS:
            out.append((node.tag, node.get(_MARKS[node.tag]) if _MARKS[node.tag] else None, tuple(inside)))
    return out


def _said(text: etree._Element) -> str:
    """The text of a w:t as Word draws it: its outer spaces only where they are kept."""
    said = text.text or ""
    return said if text.get("{http://www.w3.org/XML/1998/namespace}space") == "preserve" else said.strip(" \t\r\n")


def _words(element: etree._Element) -> str:
    return "".join(_said(text) for text in element.iter(_T, _DEL_TEXT))


def _marks(root: etree._Element) -> Counter:
    """The tracked changes with their words, and the other marks, each counted."""
    found = Counter((*_change(node), _words(node)) for node in root.iter(*_CHANGES))
    found.update((node.tag, node.get(_MARKS[node.tag]) if _MARKS[node.tag] else None) for node in root.iter(*_MARKS))
    return found


def kept(o: bytes, written: bytes, n0: bytes, n1: bytes, part: str) -> None:
    """Refuse the Word part *written* when it does not say what the owner's change makes of *o*."""
    mine, out, before, after = (parse_xml(data, part) for data in (o, written, n0, n1))
    if flow(mine) == flow(before):
        if flow(out) != flow(after):
            raise ReceivedFileError(say("review differs", part=shown(part)))
        return
    lost = _marks(mine) - _marks(out) - (_marks(before) - _marks(after))
    if lost:
        raise ReceivedFileError(say("review lost", part=shown(part)))


def undecided(o: bytes, written: bytes, part: str) -> None:
    """Refuse the Word part *written* by an agent's edit when a tracked insertion, deletion or move of
    *o* is not there as it was, by its author, date and words in each paragraph: only the owner
    decides one. What the edit proposes itself is another's: it has another date."""
    was, now = (_tracked(parse_xml(data, part)) for data in (o, written))
    named = {change for change, _ in was}
    changed = was - now + Counter({key: count for key, count in (now - was).items() if key[0] in named})
    if changed:
        (tag, author, _), words = next(iter(changed))
        raise ReceivedFileError(say("review decided", part=shown(part), what=say(
            f"gone: {tag}" if words else "mark: end", text=cut(words, 40), author=author or "")))


def _tracked(root: etree._Element) -> Counter:
    """Each tracked insertion, deletion and move of each paragraph with its words there, and each on a
    paragraph's end or a table's row, counted."""
    found: dict[tuple, str] = {}
    for node in root.iter(*_INSERTED, *_DELETED):
        above = node.getparent()
        while above is not None and above.tag not in (_P, _TR):
            above = above.getparent()
        key = _change(node), above, len(node) == 0
        found[key] = found.get(key, "") + _words(node)
    return Counter((change, words) for (change, _, _), words in found.items())


def halves(element: etree._Element) -> str | None:
    """What *element* holds one half of, the other being elsewhere in its part, or None."""
    root = element.getroottree().getroot()
    inside = set(element.iter(etree.Element))
    for names in _RANGES:
        tags = [_w(name) for name in names]
        here = {node.get(_ID) for node in element.iter(*tags)}
        if here and any(node.get(_ID) in here and node not in inside for node in root.iter(*tags)):
            return say("a comment" if names[0].startswith("comment") else
                       "a bookmark" if names[0].startswith("bookmark") else "a tracked change")
    kinds = Counter(node.get(_w("fldCharType")) for node in element.iter(_w("fldChar")))
    return say("a field") if kinds["begin"] != kinds["end"] else None


def went_along(edited: list[tuple[etree._Element, etree._Element | None]], n0: etree._Element, n1: etree._Element,
               comments: dict[str, tuple[str, str]], decision: bool = False) -> list[str]:
    """What left the part with the words deleted: *edited* pairs each paragraph, row or table the save
    changed as the editor had it before (under *n0*) with what it became (under *n1*), None when
    it was deleted; a paragraph whose w14:paraId is still there is compared with that one.
    *comments* gives each comment's author and text by its id. Of a *decision* the tracked changes that
    left are those it decided."""
    tags = (*(() if decision else _CHANGES), _w("commentReference"), _w("bookmarkStart"))

    def key(node):
        return node.tag, node.get(_ID), node.get(_NAME)

    staying = {key(node) for node in n1.iter(*tags)}
    named: dict[tuple, str] = {}
    anchors = None
    paragraphs = {p.get(_PARA_ID): p for p in n1.iter(_P) if p.get(_PARA_ID) is not None}
    for before, after in edited:
        after = paragraphs.get(before.get(_PARA_ID), after)
        gone = [node for node in before.iter(*tags) if key(node) not in staying and key(node) not in named]
        if not gone:
            continue
        now = "".join(_said(text) for text in after.iter(_T)) if after is not None else None
        for node in gone:
            if node.tag == _w("commentReference"):
                anchors = _anchors(n0) if anchors is None else anchors
                words = anchors.get(node.get(_ID), "")
                if now is None or words and words not in now:
                    author, text = comments.get(node.get(_ID), ("", ""))
                    named[key(node)] = say("gone: comment", text=cut(text, 40), author=author)
            elif node.tag == _w("bookmarkStart"):
                if node.get(_NAME) != "_GoBack":
                    named[key(node)] = say("gone: bookmark", name=node.get(_NAME, ""))
            elif not any(above.tag in _CHANGES for above in node.iterancestors()):  # else it is that one's
                holder = next(above for above in node.iterancestors() if above.tag in (_w("r"), _P)) \
                    if node.tag in _LOOKS else node
                words = _words(holder) if holder.tag != _P else ""  # a paragraph's own look has no words
                if words and not (_whole_change(before) if now is None else _decided(node, before, words, now)):
                    named[key(node)] = say(f"gone: {etree.QName(node).localname}", text=cut(words, 40),
                                           author=node.get(_AUTHOR, ""))
    return list(named.values())


def note(named: list[str]) -> str:
    """The note that says what went_along() *named*."""
    more = [say("gone: more", count=str(len(named) - _NAMED))] if len(named) > _NAMED else []
    return say("went along", things=Said(", ".join([*named[:_NAMED], *more])))


def memos_gone(o: bytes, written: bytes) -> list[str]:
    """The note, if any, that names the memos of the Hangul file *o* that *written* lost with the words
    they were on. A memo whose words are still there was deleted by itself."""
    file = Package.open(o)
    if not any(b"MEMO" in file.read(part) for part in file.sections):
        return []
    before, _ = _memos(o)
    after, texts = _memos(written)
    named = [name for id, (name, around) in before.items()
             if id not in after and not any(around in text for text in texts)]
    return [note(named)] if named else []


def _memos(data: bytes) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """The memos of a Hangul file by id, each as a note names it and with its words and a few beside
    them; and the text of every paragraph."""
    file = Package.open(data)
    memos, texts = {}, []
    for part in file.sections:
        for p in parse_xml(file.read(part), part).iter(f"{{{HP}}}p"):
            text, opened, spans = "", {}, []
            for node in p.iterfind(f"{{{HP}}}run/*"):
                begin, end = node.find(f"{{{HP}}}fieldBegin"), node.find(f"{{{HP}}}fieldEnd")
                if node.tag == f"{{{HP}}}t":
                    text += "".join(node.itertext())
                elif begin is not None and begin.get("type") == "MEMO":
                    opened[begin.get("id")] = begin, len(text)
                elif end is not None and end.get("beginIDRef") in opened:
                    spans.append((*opened.pop(end.get("beginIDRef")), len(text)))
            for begin, start, stop in [*spans, *((begin, start, len(text)) for begin, start in opened.values())]:
                author = begin.find(f"{{{HP}}}parameters/{{{HP}}}stringParam[@name='Author']")
                said = "".join(piece for t in begin.iter(f"{{{HP}}}t") for piece in t.itertext())
                memos[begin.get("id")] = (say("gone: memo", text=cut(said, 40), author=author.text or "" if author is not None
                                              else ""), text[max(start - 8, 0):stop + 8])
            texts.append(text)
    return memos, texts


#: The parts tracked changes stand in, the marks of one, and what each says was done.
_STORY = re.compile(r"word/(?:document|header\d*|footer\d*|footnotes|endnotes)\.xml")
_MARK = re.compile(r"(customXml)?(ins|del|moveFrom|moveTo|cellIns|cellDel|cellMerge|\w+Change)(RangeStart)?", re.I)
_DONE = {"ins": "insert", "cellins": "insert", "del": "delete", "celldel": "delete", "movefrom": "move", "moveto": "move"}


def unnamed(data: bytes, every: bool) -> list[dict]:
    """The tracked changes of the Word file *data* its editor does not list, as {kind, author, date, text,
    part}: one on a run alone (in its w:rPr) and one round a custom XML tag; *every* one when the editor
    lists none."""
    file = Package.open(data)
    out = []
    for part in filter(_STORY.fullmatch, file.names):
        for node in parse_xml(file.read(part), part).iter(f"{{{W}}}*"):
            mark = _MARK.fullmatch(etree.QName(node).localname)
            if mark is None or bool(mark[1]) != bool(mark[3]):
                continue
            above = list(node.iterancestors())
            run = above[1] if len(above) > 1 and above[0].tag == _w("rPr") and etree.QName(above[1]).localname == "r" else None
            alone = bool(mark[1]) or run is not None and mark[2].lower() in _DONE
            if not alone and (not every or any(node.tag in _LOOKS for node in above)):
                continue
            words = "".join((run if run is not None else node).itertext(_T, _DEL_TEXT, "{*}t"))
            out.append({"kind": _DONE.get(mark[2].lower(), "format"), "author": node.get(_AUTHOR, ""),
                        "date": node.get(_w("date")), "text": cut(words, 80), "part": part})
    return out


def _anchors(root: etree._Element) -> dict[str, str]:
    """The words each comment is on, by its id."""
    out: dict[str, str] = {}
    opened: set[str] = set()
    for node in root.iter(_w("commentRangeStart"), _w("commentRangeEnd"), _T, _DEL_TEXT):
        if node.tag == _w("commentRangeStart"):
            opened.add(node.get(_ID))
        elif node.tag == _w("commentRangeEnd"):
            opened.discard(node.get(_ID))
        else:
            for id in opened:
                out[id] = out.get(id, "") + _said(node)
    return out


def _side(text: etree._Element) -> str | None:
    """Whether *text* stands in an insertion or a deletion, or in neither."""
    above = next((node.tag for node in text.iterancestors() if node.tag in (*_INSERTED, *_DELETED)), None)
    return None if above is None else "in" if above in _INSERTED else "out"


def _whole_change(element: etree._Element) -> bool:
    """Whether all the words of the deleted *element* were inserted, or all deleted, by tracked
    changes: deleting it is what rejecting or accepting them does."""
    return len(sides := {_side(text) for text in element.iter(_T, _DEL_TEXT) if text.text}) == 1 and sides != {None}


def _decided(node: etree._Element, before: etree._Element, words: str, now: str) -> bool:
    """Whether the tracked change *node* of the paragraph *before* was accepted or rejected: its words,
    or the words beside it, are in what the paragraph says *now*."""
    if node.tag not in _DELETED and words in now:
        return True
    left, right, passed = "", "", False
    own = set(node.iter(_T, _DEL_TEXT))
    for text in before.iter(_T, _DEL_TEXT):
        if text in own:
            passed = True
        elif _side(text) is None:
            left, right = (left, right + _said(text)) if passed else (left + _said(text), right)
    if not left and not right:
        return True
    return bool(left) and left[-8:] in now or bool(right) and right[:8] in now
