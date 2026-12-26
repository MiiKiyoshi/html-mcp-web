"""New blocks and pictures in a Word or Hangul file edited in place: insert_blocks, insert_picture and
replace_picture.

What goes in is a small file of the same format, the *fragment*, which the document kit's own exporter
wrote (native/rendering.py). It holds the blocks of every operation of the batch, each after a
paragraph reading MARK, and an empty paragraph at its end. insert() puts copies of them into the file
the editor's part of the batch left, with what they refer to: numberings, relationships, pictures, and
in Hangul the shapes, borders, bullets and tabs of Contents/header.xml. An entry the file has already
is used as it is, any other goes last under a free id, and every other byte of the file is kept.

In a file the kit made the blocks keep the exporter's looks, which their neighbours have. In any
other, and where the owner gave the text another look since, a heading takes the format of the file's
own headings of its level and a paragraph that of its body text (Formats), and only what the html
says of its own is kept: bold, italic, an underline, a colour, the monospaced face, a size as a ratio
of the text's, an alignment, an indent, a list's number. A table, a caption and a picture's line keep
the kit's layout in the file's face. A level of heading the file has not is refused.

A picture's alt text and its source, the line "source: ..." that says where it is made, are kept with
it: in Word its description and its title (wp:docPr), in Hangul its comment (hp:shapeComment).
"""
from __future__ import annotations

import copy
import posixpath
import re
from collections import Counter
from collections.abc import Iterator
from typing import Any, NoReturn

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.docx_import import R, W, Styles, _apply_paragraph, _outline_level
from html_mcp_web.received.hwpx_import import HC, HH, HP
from html_mcp_web.received.package import DOCX_MAIN, Package, ReceivedFileError, shown
from html_mcp_web.received.registry import sniffed
from html_mcp_web.received.splice import PartEdit

#: The text of the paragraph before each operation's blocks in the fragment, its number after it, and
#: of the one after the last.
MARK = "html-mcp blocks "
SOURCE = "source: "

_HEADER, _MANIFEST, _TYPES = "Contents/header.xml", "Contents/content.hpf", "[Content_Types].xml"
_NUMBERING, _STYLES, _RELS = "word/numbering.xml", "word/styles.xml", "word/_rels/document.xml.rels"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
#: The pictures a save may add (registry.new_parts), so that Undo can put one back.
_IMAGES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif"}
#: The share of the body text a paragraph's format needs to be taken for the text's own.
_COMMON = 0.2


def _w(name: str) -> str:
    return f"{{{W}}}{name}"


def _hp(name: str) -> str:
    return f"{{{HP}}}{name}"


def _hh(name: str) -> str:
    return f"{{{HH}}}{name}"


def _refuse(why: str) -> NoReturn:
    raise ReceivedFileError(f"{why}; nothing was written")


def _after(anchor: etree._Element, new: etree._Element) -> None:
    """Puts *new* after *anchor*, whose tail stays where it is."""
    tail = anchor.tail
    anchor.addnext(new)
    new.tail, anchor.tail = None, tail


def _number(value: str | None) -> int:
    return int(value) if value is not None and value.isascii() and value.isdigit() else 0


def insert(data: bytes, fragment: bytes, ops: list[dict[str, Any]], held: int, places: list[dict[str, int]],
           made: bool) -> tuple[bytes, list[tuple[int, list[str]]]]:
    """*data* with the blocks and pictures of *fragment* put where *places* say, as native/blocks.py
    finds them for the operations *ops* by their numbers, *held* how many blocks the file has then; and
    for each place where blocks went in, after how many of the file's and of which kinds ("b" or "t").
    *made*: the kit's exporter wrote the file."""
    package = Package.open(data)
    file = (_Word if package.format == "docx" else _Hangul)(package, Package.open(fragment), made)
    if len(file.blocks) != held:
        _refuse("the batch's other operations leave the file with blocks that cannot be told apart; send the new blocks and "
                "pictures in a batch of their own")
    pictures = [place for place in places if ops[place["op"]]["op"] == "replace_picture"]
    for place in pictures:
        file.replace(place, ops[place["op"]])
    put: list[tuple[int, list[str]]] = []
    for place in (place for place in places if place not in pictures):
        before = sum(len(kinds) for _, kinds in put)
        put.append((place["at"], file.put(place["op"], place["at"], place["at"] + before, ops[place["op"]])))
    return file.written(data), put


def named(refs: list[str], put: list[tuple[int, list[str]]]) -> list[str]:
    """The host's *refs* of the blocks a batch changed, in the numbering of the file with the blocks *put*
    in, those included."""
    body, lines = [ref for ref in refs if ref[0] in "bt"], [ref for ref in refs if ref[0] not in "bt"]
    out = [(int(ref[1:]) + sum(len(kinds) for at, kinds in put if at <= int(ref[1:])), ref[0]) for ref in body]
    before = 0
    for at, kinds in put:
        out += [(at + before + index, kind) for index, kind in enumerate(kinds)]
        before += len(kinds)
    return [f"{kind}{number}" for number, kind in sorted(out)] + lines


def frame(data: bytes, after: str) -> str:
    """The page the block *after* ("start" for the first) stands on, as an import's data-page gives it, its
    right margin moved so that the text is as wide as a column where the section has more."""
    package = Package.open(data)
    number = int(re.match(r"[bt](\d+)", after).group(1)) if after != "start" else 0
    if package.format == "docx":
        from html_mcp_web.received.docx_import import _Importer

        body = package.xml(DOCX_MAIN).find(_w("body"))
        blocks = _word_blocks(body)
        # A section's settings stand in its last paragraph, after which the next one starts.
        after = blocks[number] if after != "start" and number < len(blocks) else body
        section = next(iter(after.xpath(f"({'descendant' if after is body else 'following'}::w:sectPr[parent::w:pPr or "
                                        "parent::w:body])[1]", namespaces={"w": W})), None)
        columns = section.find(_w("cols")) if section is not None else None
        count, gap = (_number(columns.get(_w("num"))), _number(columns.get(_w("space"))) / 1440) \
            if columns is not None else (1, 0)
        page = _Importer(package, "media").page(section)
    else:
        from html_mcp_web.received.hwpx_import import _Importer

        sections = [package.xml(name) for name in package.sections]
        root = next((root for at, root in enumerate(sections)
                     if number < sum(len(one.findall(_hp("p"))) for one in sections[:at + 1])), sections[0])
        columns = next(root.iter(_hp("colPr")), None)
        count, gap = (_number(columns.get("colCount")), _number(columns.get("sameGap")) / 7200) \
            if columns is not None else (1, 0)
        page = _Importer(package, "media").page(root)
    if count > 1:
        values = [float(value) for value in page.split()]
        text = values[0] - values[3] - values[5]
        values[3] += text - (text - gap * 25.4 * (count - 1)) / count
        page = " ".join(f"{value:.1f}" for value in values)
    return page


def pictures(data: bytes) -> Iterator[tuple[str, list[str | None]]]:
    """The host's ref of each paragraph of the body and of a cell with pictures, and the source each keeps."""
    package = Package.open(data)
    if package.format == "docx":
        def of(paragraph: etree._Element) -> list[str | None]:
            return [_source(next(drawing.iter(f"{{{_WP}}}docPr")).get("title")) for drawing in paragraph.iter(_w("drawing"))
                    if next(drawing.iter(f"{{{_PIC}}}pic"), None) is not None]

        def cells(block: etree._Element) -> Iterator[tuple[int, int, list[etree._Element]]]:
            for row, line in enumerate(block.findall(_w("tr")) if block.tag == _w("tbl") else ()):
                for col, cell in enumerate(line.findall(_w("tc"))):
                    yield row, col, _word_blocks(cell)
        blocks = _word_blocks(package.xml(DOCX_MAIN).find(_w("body")))
    else:
        def of(paragraph: etree._Element) -> list[str | None]:
            return [_source(picture.findtext(_hp("shapeComment"))) for picture in paragraph.findall(f"{_hp('run')}/{_hp('pic')}")]

        def cells(block: etree._Element) -> Iterator[tuple[int, int, list[etree._Element]]]:
            table = block.find(f"{_hp('run')}/{_hp('tbl')}")
            for cell in table.iterfind(f"{_hp('tr')}/{_hp('tc')}") if table is not None else ():
                at = cell.find(_hp("cellAddr"))
                yield _number(at.get("rowAddr")), _number(at.get("colAddr")), cell.findall(f"{_hp('subList')}/{_hp('p')}")
        blocks = [block for name in package.sections for block in package.xml(name).findall(_hp("p"))]
    for number, block in enumerate(blocks):
        within = [(f"t{number}.r{row}.c{col}.p{at}", one) for row, col, held in cells(block) for at, one in enumerate(held)]
        for ref, paragraph in within or [(f"b{number}", block)]:
            if found := of(paragraph):
                yield ref, found


def _source(said: str | None) -> str | None:
    """Where a picture is made, of what its title (Word) or comment (Hangul) says."""
    return next((line[len(SOURCE):] for line in (said or "").split("\n") if line.startswith(SOURCE)), None)


class _File:
    """The file being written: its parts edited, added and dropped, and the fragment's."""

    kinds: dict[bool, str] = {False: "b", True: "t"}

    def __init__(self, package: Package, fragment: Package, made: bool):
        self.package, self.fragment, self.made = package, fragment, made
        self.edits: dict[str, PartEdit] = {}
        self.added: dict[str, bytes] = {}
        self.dropped: set[str] = set()
        self.media: dict[str, str] = {}

    def edit(self, name: str) -> PartEdit:
        if name not in self.edits:
            self.edits[name] = PartEdit(self.package.read(name), name)
        return self.edits[name]

    def groups(self, blocks: list[etree._Element]) -> dict[int, tuple[etree._Element, list[etree._Element]]]:
        """The fragment's blocks for each operation by its number, with the mark before them."""
        found: dict[int, tuple] = {}
        for block in blocks:
            said = self.text(block)
            if said.startswith(MARK):
                current = found[int(said[len(MARK):])] = (block, [])
            else:
                current[1].append(block)
        # The first stands at the head of a page, with no space above it.
        self.last_mark = current[0]
        return found

    def text(self, block: etree._Element) -> str:
        return "".join(block.itertext(self.t))

    def free(self, name: str) -> str:
        """*name* with the next number no part of the file has."""
        stem, _, ending = name.rpartition(".")
        stem, number = stem.rstrip("0123456789"), 1
        taken = {part.lower() for part in (*self.package.names, *self.added)}
        while any(part.startswith(f"{stem}{number}.".lower()) for part in taken):
            number += 1
        return f"{stem}{number}.{ending}"

    def picture(self, name: str) -> str:
        """The file's name for the fragment's picture *name*: the part with the same bytes, or a new one."""
        if name not in self.media:
            data, ending = self.fragment.read(name), name.rpartition(".")[2].lower()
            if ending not in _IMAGES:
                _refuse(f"a .{ending} picture cannot be put into the file; give a png, jpg, gif or svg")
            folder = name.rpartition("/")[0] + "/"
            same = next((part for part in (*self.package.names, *self.added) if part not in self.dropped
                         and part.startswith(folder) and part.rpartition(".")[2].lower() == ending
                         and self.added.get(part, None if part in self.added else self.package.read(part)) == data), None)
            self.media[name] = same or self.free(name)
            if same is None:
                self.added[self.media[name]] = data
        return self.media[name]

    def outside(self, at: int, now: int, opened: str, closed: str) -> None:
        """Refuses a place inside a field that runs over several paragraphs (a table of contents): the field
        is written anew from its code, and the blocks would go."""
        depth = 0
        for block in self.blocks[:now]:
            for node in block.iter(opened, closed):
                kind = node.get(_w("fldCharType"), node.tag)
                depth += (kind in ("begin", _hp("fieldBegin"))) - (kind in ("end", _hp("fieldEnd")))
        if depth > 0:
            _refuse(f"after block {at - 1} is inside a field that runs over several paragraphs, as a table of contents "
                    "does; put the blocks before or after it")

    def common(self, texts: list[tuple[int, int, Any, Any]], at: int):
        """The format body text takes at the block *at*: of *texts* (block, length, key, format), the nearest
        whose key at least _COMMON of the text has, else the most common; None without any text."""
        share: Counter = Counter()
        for _, length, key, _ in texts:
            share[key] += length
        if not share:
            return None
        least = _COMMON * share.total()
        often = [one for one in texts if share[one[2]] >= least] \
            or [one for one in texts if share[one[2]] == max(share.values())]
        return self.nearest(often, at)[3]

    @staticmethod
    def nearest(found: list[tuple], at: int) -> tuple:
        """The one of *found* whose block is nearest to the place after *at* blocks, the one before first."""
        return min(found, key=lambda one: (abs(at - 1 - one[0]), one[0] >= at))

    def written(self, data: bytes) -> bytes:
        """The package *data* with the edits, checked."""
        from hwpx.patch import rewrite_package_parts

        from html_mcp_web.received.export import keep_zip_info
        from html_mcp_web.received.save import _appended, check_written

        self.finish()
        changed = {name: edit.to_bytes() for name, edit in self.edits.items()}
        self.added.update({name: changed.pop(name) for name in [*changed] if name not in self.package.names})
        out = keep_zip_info(data, rewrite_package_parts(data, {
            name: value for name, value in changed.items() if value != self.package.read(name)}))
        out = _appended(without(out, self.dropped), self.added, data)
        check_written(out, data, self.package.format)
        self.check(out, data)
        return out

    def check(self, out: bytes, data: bytes) -> None:
        pass

    def finish(self) -> None:
        pass


def without(data: bytes, names: set[str]) -> bytes:
    """The package *data* without the entries *names*, every other as it is."""
    import io
    import zipfile

    from html_mcp_web.received.export import keep_zip_info

    if not names:
        return data
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        target.comment = source.comment
        for info in source.infolist():
            if info.filename not in names:
                target.writestr(info, source.read(info), info.compress_type)
    return keep_zip_info(data, out.getvalue())


def tell(picture: etree._Element, alt: str | None, source: str | None) -> None:
    """Keeps the text and the source of a Hangul *picture* in its comment."""
    comment = picture.find(_hp("shapeComment"))
    if comment is None:
        comment = etree.Element(_hp("shapeComment"))
        _after(next(picture.find(_hp(name)) for name in ("caption", "outMargin", "pos", "sz")
                    if picture.find(_hp(name)) is not None), comment)
    comment.text = described(alt, source, comment.text or "") or None


def described(alt: str | None, source: str | None, had: str) -> str:
    """A Hangul picture's comment: *had* with its text and its source line replaced by those given."""
    lines = [line for line in had.split("\n") if not line.startswith(SOURCE)] if alt is None else [alt]
    source = source or _source(had)
    return "\n".join([*(line for line in lines if line), *([SOURCE + source] if source else [])])


# Word


def _word_blocks(body: etree._Element) -> list[etree._Element]:
    """The blocks of w:body as the host counts them: paragraphs and tables, a content control's one by one."""
    out = []
    for child in body:
        if child.tag in (_w("p"), _w("tbl")):
            out.append(child)
        elif child.tag == _w("sdt") and child.find(_w("sdtContent")) is not None:
            out += _word_blocks(child.find(_w("sdtContent")))
    return out


#: The order of the properties of a run and of a paragraph in the schema.
_RPR = ("rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow", "emboss",
        "imprint", "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing", "w", "kern", "position", "sz",
        "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign", "rtl", "cs", "em", "lang",
        "eastAsianLayout", "specVanish", "oMath")
_PPR = ("pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr", "widowControl", "numPr", "suppressLineNumbers",
        "pBdr", "shd", "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap", "overflowPunct", "topLinePunct",
        "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd", "snapToGrid", "spacing", "ind", "contextualSpacing",
        "mirrorIndents", "suppressOverlap", "jc", "textDirection", "textAlignment", "textboxTightWrap", "outlineLvl",
        "divId", "cnfStyle", "rPr", "sectPr", "pPrChange")


def _set(holder: etree._Element, order: tuple[str, ...], new: etree._Element) -> etree._Element:
    """Puts *new*, a property of *holder*, in its place in the schema's *order*, in place of the one there."""
    name = etree.QName(new).localname
    for old in holder.findall(new.tag):
        holder.remove(old)
    later = {_w(one) for one in order[order.index(name) + 1:]}
    following = next((kid for kid in holder if kid.tag in later), None)
    if following is not None:
        following.addprevious(new)
    else:
        holder.append(new)
    return new


def _property(name: str, **values: str) -> etree._Element:
    return etree.Element(_w(name), {_w(key): value for key, value in values.items()}, nsmap={"w": W})


def _value(holder: etree._Element | None, name: str) -> str | None:
    found = holder.find(_w(name)) if holder is not None else None
    return found.get(_w("val"), "1") if found is not None else None


def _same(a: etree._Element | None, b: etree._Element | None) -> bool:
    return (a is None) == (b is None) and (a is None or canonical(a, "docx") == canonical(b, "docx"))


class _Word(_File):
    t = _w("t")

    def __init__(self, package: Package, fragment: Package, made: bool):
        super().__init__(package, fragment, made)
        self.body = self.edit(DOCX_MAIN).root.find(_w("body"))
        self.blocks = _word_blocks(self.body)
        self.styles = Styles(package.xml(_STYLES) if _STYLES in package.names else None)
        theirs = fragment.xml(DOCX_MAIN).find(_w("body"))
        blocks = _word_blocks(theirs)
        self.spare = blocks.pop()  # the empty paragraph at the end
        self.fragments = self.groups(blocks)
        self.links = fragment.relationships(DOCX_MAIN)
        self.style_names = {style.get(_w("styleId")): _value(style, "name").lower()
                            for style in fragment.xml(_STYLES).iter(_w("style"))}
        self.mine = {(_value(style, "name") or "").lower(): style_id
                     for (kind, style_id), style in self.styles.styles.items() if kind in ("paragraph", "table")}
        self.numbers: dict[str, str] = {}
        self.ids = max([_number(node.get("id")) for name in package.names if re.fullmatch(r"word/[^/]+\.xml", name)
                        and b"docPr" in package.read(name) for node in package.xml(name).iter(f"{{{_WP}}}docPr")], default=0)
        self.texts, self.headings, self.captions = self.formats()

    # The file's own formats

    def level(self, paragraph: etree._Element) -> int | None:
        """The heading level of *paragraph*, from 1, None for no heading."""
        style = self.styles.paragraph_style_id(paragraph)
        self.styles.outline(paragraph, style)
        level = _outline_level([paragraph.find(_w("pPr"))], self.styles.outlines[style])
        return level + 1 if level is not None and 0 <= level <= 8 else None

    def formats(self) -> tuple[list, list, list]:
        """The body's paragraphs with text whose format a new one can take: those of the running text, the
        headings (their key is the level) and the captions, each (block, length, key, (pPr, rPr))."""
        texts, headings, captions = [], [], []
        for at, block in enumerate(self.blocks):
            said = self.text(block).strip() if block.tag == _w("p") else ""
            if not said or next(block.iter(_w("drawing"), _w("pict")), None) is not None:
                continue
            runs = Counter()
            looks = {}
            for run in block.iter(_w("r")):
                look = run.find(_w("rPr"))
                key = canonical(look, "docx") if look is not None else b""
                runs[key] += len(self.text(run))
                looks[key] = look
            settings, look = block.find(_w("pPr")), looks[runs.most_common(1)[0][0]]
            style = self.styles.paragraph_style_id(block)
            name = _value(self.styles.styles.get(("paragraph", style)), "name") or ""
            level = self.level(block)
            entry = (settings, look)
            if level is not None:
                headings.append((at, len(said), level, entry))
            elif name.lower() == "caption":
                captions.append((at, len(said), "", entry))
            elif not name.lower().startswith("toc ") and not self.numbered(settings, style):
                bare = self.bare(settings)
                texts.append((at, len(said), (canonical(bare, "docx"), canonical(self.plain(look), "docx")), entry))
        return texts, headings, captions

    def numbered(self, settings: etree._Element | None, style: str | None) -> bool:
        holders = [settings, *(one.find(_w("pPr")) for one in reversed(self.styles.chain("paragraph", style)))]
        found = next((one for one in holders if one is not None and one.find(_w("numPr")) is not None), None)
        return found is not None and _value(found.find(_w("numPr")), "numId") != "0"

    @staticmethod
    def bare(settings: etree._Element | None) -> etree._Element:
        """A copy of a paragraph's settings without what is that paragraph's alone."""
        new = copy.deepcopy(settings) if settings is not None else _property("pPr")
        new.tail = None
        for name in ("pageBreakBefore", "framePr", "sectPr", "pPrChange", "cnfStyle", "rPr"):
            for kid in new.findall(_w(name)):
                new.remove(kid)
        return new

    @staticmethod
    def plain(look: etree._Element | None) -> etree._Element:
        """A copy of a run's look without a tracked change."""
        new = copy.deepcopy(look) if look is not None else _property("rPr")
        new.tail = None
        for name in ("ins", "del", "moveFrom", "moveTo", "rPrChange"):
            for kid in new.findall(_w(name)):
                new.remove(kid)
        return new

    def size(self, settings: etree._Element | None, look: etree._Element | None) -> float:
        """The size in points of a run of *look* in a paragraph of *settings*."""
        run = etree.Element(_w("r"))
        if look is not None:
            run.append(copy.deepcopy(look))
        paragraph = etree.Element(_w("p"))
        if settings is not None:
            paragraph.append(copy.deepcopy(settings))
        key = canonical(look, "docx") if look is not None else b""
        return self.styles.run_values(self.styles.paragraph_style_id(paragraph), run, key)["size"]

    def heading(self, level: int, at: int) -> tuple | None:
        found = [one for one in self.headings if one[2] == level]
        if found:
            return self.nearest(found, at)[3]
        for (kind, style), _ in self.styles.styles.items():
            if kind == "paragraph" and not self.made:
                paragraph = etree.Element(_w("p"))
                etree.SubElement(paragraph, _w("pPr")).append(_property("pStyle", val=style))
                if self.level(paragraph) == level:
                    return paragraph.find(_w("pPr")), None
        if self.made:
            return None
        has = sorted({one[2] for one in self.headings})
        _refuse(f"the file has no heading of level {level} whose format a new one could take ("
                + (f"it has level {', '.join(map(str, has))}" if has else "it has none") + "); write it as a paragraph")

    def dress(self, paragraph: etree._Element, style: str, mark: etree._Element, at: int) -> bool:
        """Gives the fragment's *paragraph*, of the *style* of that name, the file's formats for the place after
        *at* blocks; *mark* is the fragment's plain paragraph, which the kit's looks are told against. Whether
        it kept the kit's own layout."""
        settings, plain = paragraph.find(_w("pPr")), mark.find(_w("pPr"))
        ref = mark.find(_w("r")).find(_w("rPr"))
        own = self.common(self.texts, at)
        placed = own is None or paragraph.getparent() is not None or (
            next(paragraph.iter(_w("drawing")), None) is not None and not self.text(paragraph).strip())
        taken = own
        if style.startswith("heading ") and (found := self.heading(int(style[len("heading "):]), at)) is not None:
            taken, placed = found, False
        elif style == "caption" and self.captions:
            taken, placed = self.nearest(self.captions, at)[3], False
        elif style == "caption" or style.startswith("heading "):
            placed = True
        if taken is not own:
            runs = Counter()
            for run in paragraph.iter(_w("r")):
                runs[run] = len(self.text(run))
            if runs:
                ref = copy.deepcopy(runs.most_common(1)[0][0].find(_w("rPr")))
        base_settings, base = taken or (None, None)
        base, size = self.plain(base), self.size(base_settings, base)
        for run in paragraph.iter(_w("r")):
            look = run.find(_w("rPr"))
            new = self.look(look, ref, base, size)
            run.replace(look, new) if len(new) else run.remove(look)
        if placed:
            new = settings
            for kid in new.findall(_w("pStyle")):
                new.remove(kid)
        else:
            new = self.bare(base_settings)
            for name in ("jc", "ind", "numPr"):
                theirs = settings.find(_w(name))
                if theirs is not None and taken is own and not _same(theirs, plain.find(_w(name))):
                    _set(new, _PPR, theirs)
            paragraph.replace(settings, new)
        for mine in new.findall(_w("rPr")):
            new.remove(mine)
        if len(base):
            _set(new, _PPR, copy.deepcopy(base))
        return placed

    @staticmethod
    def look(theirs: etree._Element, ref: etree._Element, base: etree._Element, size: float) -> etree._Element:
        """The file's look *base*, *size* points large, with what the kit's *theirs* says otherwise than its
        plain *ref*."""
        new = copy.deepcopy(base)
        for name in ("b", "i", "u", "vertAlign", "color"):
            if _value(theirs, name) != _value(ref, name):
                _set(new, _RPR, copy.deepcopy(theirs.find(_w(name))))
        if _value(theirs, "sz") != _value(ref, "sz"):
            half = str(round(size * 2 * _number(_value(theirs, "sz")) / _number(_value(ref, "sz"))))
            _set(new, _RPR, _property("sz", val=half))
            _set(new, _RPR, _property("szCs", val=half))
        faces = [one.find(_w("rFonts")).get(_w("ascii")) for one in (theirs, ref)]
        if faces[0] != faces[1] and faces[0] == "Consolas":
            _set(new, _RPR, copy.deepcopy(theirs.find(_w("rFonts"))))
        return new

    def own_look(self, mark: etree._Element, at: int) -> bool:
        """Whether the exporter's looks are the file's at the place after *at* blocks."""
        own = self.common(self.texts, at)
        return self.made and (own is None or _same(own[1], mark.find(_w("r")).find(_w("rPr"))))

    # The blocks

    def put(self, number: int, at: int, now: int, op: dict[str, Any]) -> list[str]:
        """Puts the blocks of the operation *op*, which has that *number*, in after the first *at* of the file as
        it was, *now* with those put in already; their kinds."""
        mark, theirs = self.fragments[number]
        new = [copy.deepcopy(block) for block in theirs]
        self.outside(at, now, _w("fldChar"), _w("fldChar"))
        anchor = self.blocks[now - 1] if now else None
        following = self.blocks[now] if now < len(self.blocks) else None
        top = anchor
        while top is not None and top.getparent() is not self.body:
            if _word_blocks(top.getparent())[-1] is not top:
                _refuse(f"block {at - 1} is inside a content control, which new blocks cannot be put into; put them after "
                        "its last block")
            top = top.getparent().getparent()
        spare = copy.deepcopy(self.spare)
        own = self.own_look(mark, at)
        placed = []
        for block in (*new, spare):
            styles = {paragraph: self.style_names.get(_value(paragraph.find(_w("pPr")), "pStyle"), "")
                      for paragraph in block.iter(_w("p"))}
            self.carry(block)
            for paragraph, style in styles.items() if not own else ():
                if self.dress(paragraph, style, mark, at) and block is not spare:
                    placed.append(block)
        table = _w("tbl")
        # The kit's space beside a table or a picture, where the file's own text brings less.
        gap = self.space_of(self.last_mark)[0]
        for block, after in zip(new, (*new[1:], None)):
            if block.tag == table and block in placed and after is not None and after not in placed:
                if self.space_of(after)[0] < gap:
                    self.space(after, "before", gap)
            elif block.tag != table and block in placed and after not in placed:
                self.space(block, "after", max(gap, self.space_of(block)[1]))
        # Word joins two tables that touch, and wants a paragraph after the last one.
        if new[0].tag == table and anchor is not None and anchor.tag == table:
            new.insert(0, copy.deepcopy(spare))
        if new[-1].tag == table and (following is None or following.tag == table):
            new.append(spare)
        # The space above a table is the paragraph's before it (docx_export.write_docx).
        above = self.space_of(mark)[1] if theirs[0].tag == table else 0
        edit = self.edit(DOCX_MAIN)
        if above and new[0].tag != table:
            self.space(new[0], "after", above)
        elif above and anchor is not None and self.space_of(anchor)[1] < above:
            self.space(anchor, "after", above)
            edit.changed(anchor)
        if following is not None and following.tag == table and anchor is not None and anchor.tag == _w("p") \
                and self.space_of(new[-1])[1] < self.space_of(anchor)[1]:
            self.space(new[-1], "after", self.space_of(anchor)[1])
        self.tell(new, op)
        for block in reversed(new):
            if top is not None:
                _after(top, block)
            else:
                self.body.insert(0, block)
        for block in reversed(new):
            edit.added(block)
        self.blocks[now:now] = new
        return [self.kinds[block.tag == table] for block in new]

    def space_of(self, paragraph: etree._Element) -> tuple[int, int]:
        """The space before and after *paragraph* in twips."""
        return _apply_paragraph(paragraph.find(_w("pPr")),
                                self.styles.paragraph_base(self.styles.paragraph_style_id(paragraph)))[3:5]

    @staticmethod
    def space(paragraph: etree._Element, side: str, twips: int) -> None:
        settings = paragraph.find(_w("pPr"))
        if settings is None:
            settings = _property("pPr")
            paragraph.insert(0, settings)
        spacing = settings.find(_w("spacing"))
        if spacing is None:
            spacing = _set(settings, _PPR, _property("spacing"))
        spacing.set(_w(side), str(twips))
        for name in ("Autospacing", "Lines"):
            spacing.attrib.pop(_w(side + name), None)

    def carry(self, block: etree._Element) -> None:
        """Rewrites what *block* refers to from the fragment's ids to the file's."""
        for node in block.iter(etree.Element):
            if node.tag in (_w("pStyle"), _w("tblStyle")):
                name = self.style_names[node.get(_w("val"))]
                if name in self.mine:
                    node.set(_w("val"), self.mine[name])
                else:
                    node.getparent().remove(node)
            elif node.tag == _w("numId"):
                node.set(_w("val"), self.numbering(node.get(_w("val"))))
            elif node.tag == f"{{{_WP}}}docPr":
                self.ids += 1
                node.set("id", str(self.ids))
                node.set("name", f"Picture {self.ids}")
            for name in (f"{{{R}}}id", f"{{{R}}}embed"):
                if node.get(name) is not None:
                    node.set(name, self.link(node.get(name)))

    def numbering(self, number: str) -> str:
        """The file's number for the fragment's w:num *number*: a list of its own, so that it counts from its
        own start."""
        if number not in self.numbers:
            theirs = self.fragment.xml(_NUMBERING)
            num = next(one for one in theirs.iter(_w("num")) if one.get(_w("numId")) == number)
            abstract = next(one for one in theirs.iter(_w("abstractNum"))
                            if one.get(_w("abstractNumId")) == _value(num, "abstractNumId"))
            if _NUMBERING not in self.package.names and _NUMBERING not in self.edits:
                self.edits[_NUMBERING] = PartEdit(f'<w:numbering xmlns:w="{W}"></w:numbering>'.encode(), _NUMBERING)
                self.relate(f"{_OFFICE}/numbering", "numbering.xml")
                self.type("Override", "PartName", f"/{_NUMBERING}",
                          "application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml")
            edit = self.edit(_NUMBERING)
            ids = []
            for new, key in ((copy.deepcopy(abstract), "abstractNumId"), (copy.deepcopy(num), "numId")):
                mine = edit.root.findall(new.tag)
                ids.append(str(max((_number(one.get(_w(key))) for one in mine), default=0) + 1))
                new.set(_w(key), ids[-1])
                later = edit.root.find(_w("num")) if key == "abstractNumId" else edit.root.find(_w("numIdMacAtCleanup"))
                if mine:
                    _after(mine[-1], new)
                elif later is not None:
                    later.addprevious(new)
                else:
                    edit.root.append(new)
                edit.added(new)
            new.find(_w("abstractNumId")).set(_w("val"), ids[0])
            self.numbers[number] = ids[1]
        return self.numbers[number]

    def link(self, rid: str) -> str:
        """The file's relationship for the fragment's *rid*: a picture's or a hyperlink's."""
        kind, target, external = self.links[rid]
        if not external:
            target = posixpath.relpath(self.picture(target), "word")
        return self.relate(kind, target, external)

    def relate(self, kind: str, target: str, external: bool = False) -> str:
        if _RELS not in self.package.names:
            _refuse("the file's document has no relationships part")
        root = self.edit(_RELS).root
        entries = list(root)
        for entry in entries:
            if (entry.get("Type"), entry.get("Target"), entry.get("TargetMode") == "External") == (kind, target, external):
                return entry.get("Id")
        rid = f"rId{max([_number((entry.get('Id') or '')[3:]) for entry in entries], default=0) + 1}"
        new = etree.SubElement(root, root.tag.replace("Relationships", "Relationship"),
                               {"Id": rid, "Type": kind, "Target": target, **({"TargetMode": "External"} if external else {})})
        self.edit(_RELS).added(new)
        return rid

    def replace(self, place: dict[str, int], op: dict[str, Any]) -> None:
        """Gives the one picture of the paragraph at *place* the image of the operation *op*, in its place and
        as wide, as high as the image's own shape makes it."""
        paragraph = self.blocks[place["at"]]
        if "row" in place:
            cell = paragraph.findall(_w("tr"))[place["row"]].findall(_w("tc"))[place["col"]]
            paragraph = _word_blocks(cell)[place["para"]]
        drawings = list(paragraph.iter(_w("drawing")))
        pictures = [picture for drawing in drawings for picture in drawing.iter(f"{{{_PIC}}}pic")]
        if len(drawings) != 1 or len(pictures) != 1 or next(paragraph.iter(_w("pict"), _w("object"), f"{{{_MC}}}AlternateContent"),
                                                            None) is not None:
            _refuse(f"replace_picture {op['block']}: the paragraph holds {len(pictures) or 'no'} "
                    f"picture{'s' if len(pictures) != 1 else ''} beside {len(drawings) - len(pictures)} other drawings; it takes "
                    "one with one picture and no other drawing" if pictures or drawings
                    else f"replace_picture {op['block']}: the paragraph holds no picture")
        drawing, picture = drawings[0], pictures[0]
        theirs = next(self.fragments[place["op"]][1][0].iter(_w("drawing")))
        wide, high = (int(next(theirs.iter(f"{{{_WP}}}extent")).get(name)) for name in ("cx", "cy"))
        extent = next(drawing.iter(f"{{{_WP}}}extent"))
        height = str(max(1, round(int(extent.get("cx")) * high / wide)))
        extent.set("cy", height)
        for size in picture.findall(f"{{{_PIC}}}spPr/{{{_A}}}xfrm/{{{_A}}}ext"):
            size.set("cx", extent.get("cx"))
            size.set("cy", height)
        fill = picture.find(f"{{{_PIC}}}blipFill")
        for crop in fill.findall(f"{{{_A}}}srcRect"):
            fill.remove(crop)
        blip = fill.find(f"{{{_A}}}blip")
        before = [blip.attrib.pop(f"{{{R}}}{name}") for name in ("embed", "link") if blip.get(f"{{{R}}}{name}") is not None]
        for more in blip.findall(f"{{{_A}}}extLst"):  # the svg the old picture is drawn from
            before += [node.get(f"{{{R}}}embed") for node in more.iter(etree.Element) if node.get(f"{{{R}}}embed")]
            blip.remove(more)
        blip.set(f"{{{R}}}embed", self.link(next(theirs.iter(f"{{{_A}}}blip")).get(f"{{{R}}}embed")))
        self.tell([drawing], {"source": _source(next(theirs.iter(f"{{{_WP}}}docPr")).get("title")), **op})
        self.edit(DOCX_MAIN).changed(drawing)
        for rid in before:
            self.unlink(rid)

    def unlink(self, rid: str) -> None:
        """Drops the relationship *rid* of the main document when nothing there uses it any more, and its part
        when no other part does. A picture of a kind a save does not add stays, or an Undo could not show it."""
        used = {value for node in self.edit(DOCX_MAIN).root.iter(etree.Element) for name, value in node.attrib.items()
                if name.startswith(f"{{{R}}}")}
        edit = self.edit(_RELS)
        entry = next((entry for entry in edit.root if entry.get("Id") == rid), None)
        if rid in used or entry is None:
            return
        links = {name: self.package.relationships(name) for name in self.package.names}
        _, target, external = links[DOCX_MAIN][rid]
        if not external and target in self.package.names and sniffed(self.package.read(target)) is None:
            return
        edit.remove(entry)
        left = [(name, one) for name, found in links.items() for one, (_, part, away) in found.items()
                if part == target and not away and (name, one) != (DOCX_MAIN, rid)]
        if external or left or target in self.media.values():
            return
        self.dropped.add(target)
        types = self.edit(_TYPES)
        for entry in [entry for entry in types.root if entry.get("PartName") == f"/{target}"]:
            types.remove(entry)

    def tell(self, blocks: list[etree._Element], op: dict[str, Any]) -> None:
        """Keeps the operation's alt text and source with its picture."""
        for node in (node for block in blocks for node in block.iter(f"{{{_WP}}}docPr")):
            if op.get("alt"):
                node.set("descr", op["alt"])
            if op.get("source"):
                node.set("title", SOURCE + op["source"])

    def finish(self) -> None:
        """The content types of the pictures and of a numbering part put in."""
        for ending in {name.rpartition(".")[2] for name in self.added if name.startswith("word/media/")}:
            self.type("Default", "Extension", ending, _IMAGES[ending.lower()])

    def type(self, tag: str, name: str, value: str, kind: str) -> None:
        edit = self.edit(_TYPES)
        names = [entry.get(name, "").lower() for entry in edit.root]
        if value.lower() in names:
            return
        new = etree.Element(edit.root.tag.replace("Types", tag), {name: value, "ContentType": kind})
        if tag == "Default":
            edit.root.insert(0, new)
        else:
            edit.root.append(new)
        edit.added(new)


# Hangul


#: The header's lists by the kind of entry, and the order they stand in.
_LISTS = {"borderFill": "borderFills", "charPr": "charProperties", "tabPr": "tabProperties", "numbering": "numberings",
          "bullet": "bullets", "paraPr": "paraProperties"}
_ORDER = ("fontfaces", "borderFills", "charProperties", "tabProperties", "numberings", "bullets", "paraProperties", "styles")
_CHAR = ("fontRef", "ratio", "spacing", "relSz", "offset", "italic", "bold", "underline", "strikeout", "outline", "shadow",
         "emboss", "engrave", "supscript", "subscript")
#: The controls of a section, which its first paragraph holds.
_SECTION = ("colPr", "header", "footer", "pageNum", "pageHiding")


def _hc(name: str) -> str:
    return f"{{{HC}}}{name}"


def _margins(shape: etree._Element) -> dict[bool, etree._Element]:
    """The margins of a paragraph shape: those for older readers (True), in half units, and the others."""
    return {any(above.tag == _hp("default") for above in margin.iterancestors()): margin for margin in shape.iter(_hh("margin"))}


class _Hangul(_File):
    t = _hp("t")

    def __init__(self, package: Package, fragment: Package, made: bool):
        super().__init__(package, fragment, made)
        self.part_of = {}
        for name in package.sections:
            self.part_of.update(dict.fromkeys(self.edit(name).root.findall(_hp("p")), name))
        self.blocks = list(self.part_of)
        self.header = self.edit(_HEADER).root
        self.theirs = fragment.xml(_HEADER)
        blocks = fragment.xml(fragment.main).findall(_hp("p"))
        self.spare = blocks.pop()
        self.fragments = self.groups(blocks)
        self.styles = {style.get("name"): style for style in self.header.iter(_hh("style"))}
        self.style_names = {style.get("id"): style.get("name") for style in self.theirs.iter(_hh("style"))}
        self.names = {style.get("id"): name for name, style in self.styles.items()}
        self.maps: dict[tuple[str, str], str] = {}
        self.keys: dict[str, dict[bytes, str]] = {}
        nodes = [node for block in self.blocks for node in block.iter(etree.Element)]
        self.used = {node.get(name) for node in nodes for name in ("id", "instid", "fieldid")}
        self.over = max((_number(node.get("zOrder")) for node in nodes), default=0)
        self.texts, self.headings, self.captions = self.formats()

    def text(self, block: etree._Element) -> str:
        """The words of the paragraph or the run *block*, a table's and a header's in it left out."""
        runs = block.findall(_hp("run")) if block.tag == _hp("p") else [block]
        return "".join("".join(node.itertext()) for run in runs for node in run.findall(_hp("t")))

    def entry(self, root: etree._Element, kind: str, ref: str | None) -> etree._Element | None:
        """The entry *ref* of *kind* in the header *root*."""
        return next((one for one in root.iter(_hh(kind)) if one.get("id") == ref), None)

    # The file's own formats

    def level(self, shape: etree._Element | None) -> int | None:
        """The heading level of a paragraph shape, from 1; 0 for a list's, None for any other."""
        heading = shape.find(_hh("heading")) if shape is not None else None
        kind = heading.get("type") if heading is not None else "NONE"
        return None if kind == "NONE" else _number(heading.get("level")) + 1 if kind == "OUTLINE" else 0

    def formats(self) -> tuple[list, list, list]:
        """As _Word.formats, a format being (style, paragraph shape, character shape) by their ids."""
        texts, headings, captions = [], [], []
        shapes = {shape.get("id"): shape for shape in self.header.iter(_hh("paraPr"))}
        for at, block in enumerate(self.blocks):
            said = self.text(block).strip()
            if not said or next(block.iter(_hp("tbl"), _hp("pic")), None) is not None:
                continue
            runs = Counter()
            for run in block.findall(_hp("run")):
                runs[run.get("charPrIDRef")] += len(self.text(run))
            style = block.get("styleIDRef")
            entry = (style, block.get("paraPrIDRef"), runs.most_common(1)[0][0])
            level = self.level(shapes.get(entry[1]))
            name = self.names.get(style) or ""
            if level:
                headings.append((at, len(said), level, entry))
            elif name == "캡션":
                captions.append((at, len(said), "", entry))
            elif level is None and not name.startswith("차례"):
                texts.append((at, len(said), entry, entry))
        return texts, headings, captions

    def heading(self, level: int, at: int) -> tuple | None:
        found = [one for one in self.headings if one[2] == level]
        if found:
            return self.nearest(found, at)[3]
        if self.made:
            return None
        for style in self.styles.values():
            if self.level(self.entry(self.header, "paraPr", style.get("paraPrIDRef"))) == level:
                return style.get("id"), style.get("paraPrIDRef"), style.get("charPrIDRef")
        has = sorted({one[2] for one in self.headings})
        _refuse(f"the file has no heading of level {level} whose format a new one could take ("
                + (f"it has level {', '.join(map(str, has))}" if has else "it has none") + "); write it as a paragraph")

    def own_look(self, mark: etree._Element, at: int) -> bool:
        """Whether the exporter's looks are the file's at the place after *at* blocks."""
        own = self.common(self.texts, at)
        return self.made and (own is None or self.kept("charPr", self.brought("charPr", self.shape(mark)), new=False) == own[2])

    @staticmethod
    def shape(paragraph: etree._Element) -> str:
        """The character shape of most of the paragraph's text."""
        runs = Counter()
        for run in paragraph.findall(_hp("run")):
            runs[run.get("charPrIDRef")] += sum(len("".join(node.itertext())) for node in run.findall(_hp("t")))
        return runs.most_common(1)[0][0]

    def dress(self, paragraph: etree._Element, mark: etree._Element, at: int, placed: bool) -> bool:
        """As _Word.dress; *placed*: the paragraph keeps the kit's own layout in any case (a cell's, a
        picture's, a table's)."""
        style = self.style_names.get(paragraph.get("styleIDRef"), "")
        ref, own = self.shape(mark), self.common(self.texts, at)
        taken = own
        level = re.fullmatch(r"개요 (\d+)", style)
        if level is not None and (found := self.heading(int(level.group(1)), at)) is not None:
            taken, placed = found, False
        elif style == "캡션" and self.captions:
            taken, placed = self.nearest(self.captions, at)[3], False
        elif level is not None or style == "캡션" or own is None:
            placed = True
        if taken is not own:
            ref = self.shape(paragraph)
        body = taken or ("0", "0", (self.styles.get("바탕글") or next(iter(self.styles.values()))).get("charPrIDRef"))
        base = self.entry(self.header, "charPr", body[2])
        for run in paragraph.findall(_hp("run")):
            run.set("charPrIDRef", self.look(run.get("charPrIDRef"), ref, base))
        shape = self.entry(self.theirs, "paraPr", paragraph.get("paraPrIDRef"))
        if placed:
            paragraph.set("paraPrIDRef", self.carried("paraPr", shape.get("id")))
            paragraph.set("styleIDRef", body[0])
        else:
            plain = self.entry(self.theirs, "paraPr", mark.get("paraPrIDRef"))
            paragraph.set("paraPrIDRef", self.laid(shape, plain, body[1]) if taken is own else body[1])
            paragraph.set("styleIDRef", body[0])
        return placed

    def spaced(self, paragraph: etree._Element, mark: etree._Element) -> None:
        """Gives *paragraph* after it the space the kit's plain paragraph *mark* has before it."""
        new = copy.deepcopy(self.entry(self.header, "paraPr", paragraph.get("paraPrIDRef")))
        gaps = _margins(self.entry(self.theirs, "paraPr", mark.get("paraPrIDRef")))
        for place, mine in _margins(new).items():
            mine.find(_hc("next")).set("value", gaps[place].find(_hc("prev")).get("value"))
        paragraph.set("paraPrIDRef", self.kept("paraPr", new))

    def look(self, theirs: str, ref: str, base: etree._Element) -> str:
        """The id of the file's look *base* with what the kit's character shape *theirs* says otherwise than
        its plain *ref*."""
        if theirs == ref:
            return base.get("id")
        said, plain = (self.brought("charPr", one) for one in (theirs, ref))
        new = copy.deepcopy(base)
        for name in ("bold", "italic", "underline", "supscript", "subscript"):
            mine, other = said.find(_hh(name)), plain.find(_hh(name))
            if (mine is None) == (other is None) and (mine is None or mine.get("type") == other.get("type")):
                continue
            for old in new.findall(_hh(name)):
                new.remove(old)
            if mine is not None:
                later = {_hh(one) for one in _CHAR[_CHAR.index(name) + 1:]}
                following = next((kid for kid in new if kid.tag in later), None)
                following.addprevious(copy.deepcopy(mine)) if following is not None else new.append(copy.deepcopy(mine))
        if said.get("textColor") != plain.get("textColor"):
            new.set("textColor", said.get("textColor"))
        if said.get("height") != plain.get("height"):
            size = _number(base.get("height")) * _number(said.get("height")) / _number(plain.get("height"))
            new.set("height", str(round(size / 50) * 50))
        latin = self.entry(next(face for face in self.theirs.iter(_hh("fontface")) if face.get("lang") == "LATIN"), "font",
                           self.entry(self.theirs, "charPr", theirs).find(_hh("fontRef")).get("latin"))
        if latin.get("face") == "Consolas":
            new.find(_hh("fontRef")).set("latin", said.find(_hh("fontRef")).get("latin"))
        return self.kept("charPr", new)

    def laid(self, theirs: etree._Element, plain: etree._Element, base: str) -> str:
        """The id of the file's paragraph shape *base* with the alignment, the margins, the list head and the
        tabs the kit's *theirs* has otherwise than its *plain* one."""
        new = copy.deepcopy(self.entry(self.header, "paraPr", base))
        said, usual = _margins(theirs), _margins(plain)
        differs = False
        for place, mine in _margins(new).items():
            for name in ("intent", "left", "right"):
                value = said[place].find(_hc(name)).get("value")
                if value != usual[place].find(_hc(name)).get("value") and mine.find(_hc(name)) is not None:
                    mine.find(_hc(name)).set("value", value)
                    differs = True
        brought = self.brought("paraPr", theirs.get("id"))
        for name, value in (("align", "horizontal"), ("heading", "type")):
            if theirs.find(_hh(name)).get(value) != plain.find(_hh(name)).get(value):
                differs = True
                if name == "align":
                    new.find(_hh(name)).set(value, theirs.find(_hh(name)).get(value))
                else:
                    new.replace(new.find(_hh(name)), brought.find(_hh(name)))
        if theirs.get("tabPrIDRef") != plain.get("tabPrIDRef"):
            new.set("tabPrIDRef", brought.get("tabPrIDRef"))
            differs = True
        return self.kept("paraPr", new) if differs else base

    # The header's entries

    def brought(self, kind: str, ref: str) -> etree._Element:
        """A copy of the fragment's entry *ref* of *kind*, what it refers to carried into the file."""
        new = copy.deepcopy(self.entry(self.theirs, kind, ref))
        new.tail = None
        for node in new.iter(etree.Element):
            for name, other in (("borderFillIDRef", "borderFill"), ("tabPrIDRef", "tabPr"), ("charPrIDRef", "charPr")):
                if node.get(name) is not None and self.entry(self.theirs, other, node.get(name)) is not None:
                    node.set(name, self.carried(other, node.get(name)))
            if node.tag == _hh("heading") and node.get("type") in ("NUMBER", "BULLET"):
                node.set("idRef", self.carried("numbering" if node.get("type") == "NUMBER" else "bullet", node.get("idRef")))
            if node.tag == _hh("fontRef"):
                for face in self.theirs.iter(_hh("fontface")):
                    name = face.get("lang").lower()
                    node.set(name, self.font(face, node.get(name)))
        return new

    def carried(self, kind: str, ref: str) -> str:
        """The file's id for the fragment's entry *ref* of *kind*."""
        if (kind, ref) not in self.maps:
            self.maps[kind, ref] = self.kept(kind, self.brought(kind, ref))
        return self.maps[kind, ref]

    def kept(self, kind: str, entry: etree._Element, new: bool = True) -> str | None:
        """The id of the file's entry that reads as *entry*, else of *entry* put last in its list (None
        without *new*). A numbering is always its own: a list counts from its own start."""
        def key(one: etree._Element) -> bytes:
            bare = copy.deepcopy(one)
            bare.tail = None
            bare.attrib.pop("id", None)
            return canonical(bare, "hwpx")

        holder = next(self.header.iter(_hh(_LISTS[kind])), None)
        if kind not in self.keys:
            self.keys[kind] = {}
            for one in holder.iterchildren(_hh(kind)) if holder is not None else ():
                self.keys[kind].setdefault(key(one), one.get("id"))
        found = self.keys[kind].get(key(entry)) if kind != "numbering" else None
        if found is not None or not new:
            return found
        edit = self.edit(_HEADER)
        if holder is None:
            earlier = _ORDER[:_ORDER.index(_LISTS[kind])]
            before = [kid for kid in next(self.header.iter(_hh("refList"))) if etree.QName(kid).localname in earlier][-1]
            holder = etree.Element(_hh(_LISTS[kind]), itemCnt="0", nsmap={"hh": HH})
            _after(before, holder)
            edit.added(holder)
        self.keys[kind][key(entry)] = ref = self.append(holder, entry, "itemCnt")
        return ref

    def append(self, holder: etree._Element, entry: etree._Element, count: str) -> str:
        """Puts *entry* last in *holder* under the next id, which it returns."""
        mine = holder.findall(entry.tag)
        ref = str(max((_number(one.get("id")) for one in mine), default=0 if etree.QName(entry).localname in (
            "numbering", "bullet", "borderFill") else -1) + 1)
        entry.set("id", ref)
        _after(mine[-1], entry) if mine else holder.append(entry)
        edit = self.edit(_HEADER)
        edit.added(entry)
        holder.set(count, str(len(mine) + 1))
        if edit.received_path(holder) is not None:
            edit.retagged(holder)
        return ref

    def font(self, face: etree._Element, ref: str) -> str:
        """The file's id for the font *ref* of the fragment's hh:fontface *face*, by its name."""
        theirs = self.entry(face, "font", ref)
        holder = next((one for one in self.header.iter(_hh("fontface")) if one.get("lang") == face.get("lang")), None)
        if holder is None:
            _refuse(f"the file has no {face.get('lang')} fonts")
        same = next((one for one in holder if one.get("face") == theirs.get("face")), None)
        if same is not None:
            return same.get("id")
        new = copy.deepcopy(theirs)
        new.tail = None
        return self.append(holder, new, "fontCnt")

    # The blocks

    def put(self, number: int, at: int, now: int, op: dict[str, Any]) -> list[str]:
        """As _Word.put."""
        mark, theirs = self.fragments[number]
        new = [copy.deepcopy(block) for block in theirs]
        self.outside(at, now, _hp("fieldBegin"), _hp("fieldEnd"))
        own, placed = self.own_look(mark, at), []
        for block in new:
            done = set()
            for paragraph in block.iter(_hp("p")) if not own else ():
                holds = not self.text(paragraph).strip() and any(run.find(_hp(name)) is not None for run in paragraph.findall(
                    _hp("run")) for name in ("tbl", "pic"))
                if self.dress(paragraph, mark, at, placed=holds or paragraph is not block) and paragraph is block:
                    placed.append(block)
                done |= {paragraph, *paragraph.findall(_hp("run"))}
            self.carry(block, done)
        # The kit's space under a table or a picture, where the file's own text brings none.
        for block, after in zip(new, (*new[1:], None)):
            if block in placed and after not in placed:
                self.spaced(block, self.last_mark)
        self.tell(new, op)
        name = self.part_of[self.blocks[now - 1 if now else 0]]
        edit = self.edit(name)
        if now:
            for block in reversed(new):
                _after(self.blocks[now - 1], block)
        else:
            first = self.blocks[0]
            for block in new:
                first.addprevious(block)
            self.lead(first, new[0], edit)
        for block in reversed(new):
            edit.added(block)
        self.part_of.update(dict.fromkeys(new, name))
        self.blocks[now:now] = new
        return [self.kinds[any(run.find(_hp("tbl")) is not None for run in block.findall(_hp("run")))] for block in new]

    @staticmethod
    def lead(first: etree._Element, new: etree._Element, edit: PartEdit) -> None:
        """Moves the section's settings from its paragraph *first* to *new*, which stands before it now."""
        for run in first.findall(_hp("run")):
            moved = [kid for kid in run if kid.tag == _hp("secPr") or kid.tag == _hp("ctrl") and len(kid)
                     and all(etree.QName(one).localname in _SECTION for one in kid)]
            if not moved:
                continue
            holder = etree.Element(_hp("run"), charPrIDRef=run.get("charPrIDRef"), nsmap={"hp": HP})
            for kid in moved:
                holder.append(kid)
            new.insert(len([one for one in new.findall(_hp("run")) if one.find(_hp("secPr")) is not None]), holder)
            if not len(run) and len(first.findall(_hp("run"))) > 1:
                first.remove(run)
        edit.changed(first)

    def carry(self, block: etree._Element, done: set) -> None:
        """Rewrites what *block* refers to from the fragment's ids to the file's, but for the shapes and styles
        of the elements *done*, and gives its elements numbers of their own."""
        fields: dict[str, str] = {}
        for node in block.iter(etree.Element):
            for name, kind in (("charPrIDRef", "charPr"), ("paraPrIDRef", "paraPr"), ("borderFillIDRef", "borderFill")):
                if node.get(name) is not None and not (node in done and kind != "borderFill"):
                    node.set(name, self.carried(kind, node.get(name)))
            if node.get("styleIDRef") is not None and node not in done:
                style = self.styles.get(self.style_names[node.get("styleIDRef")])
                node.set("styleIDRef", style.get("id") if style is not None else "0")
            if node.get("binaryItemIDRef") is not None:
                node.set("binaryItemIDRef", self.item(node.get("binaryItemIDRef")))
            if node.get("zOrder") is not None and node.tag in (_hp("tbl"), _hp("pic")):
                self.over += 1
                node.set("zOrder", str(self.over))
            if node.tag in (_hp("p"), _hp("tbl"), _hp("pic"), _hp("fieldBegin")):
                for name in ("id", "instid", "fieldid"):
                    if node.get(name) is not None:
                        ref = node.get(name)
                        fields[ref] = fields.get(ref) or self.unused(ref)
                        node.set(name, fields[ref])
            if node.tag == _hp("fieldEnd"):
                for name in ("beginIDRef", "fieldid"):
                    node.set(name, fields.get(node.get(name), node.get(name)))

    def unused(self, ref: str) -> str:
        number = _number(ref)
        while str(number) in self.used:
            number += 1
        self.used.add(str(number))
        return str(number)

    def item(self, ref: str) -> str:
        """The file's item in Contents/content.hpf for the fragment's picture item *ref*."""
        name = self.picture(self.fragment.manifest()[ref])
        edit = self.edit(_MANIFEST)
        manifest = next(kid for kid in edit.root if etree.QName(kid).localname == "manifest")
        same = next((one for one in manifest if one.get("href") == name), None)
        if same is not None:
            return same.get("id")
        stem, taken = posixpath.splitext(posixpath.basename(name))[0], {one.get("id") for one in manifest}
        ref = next(one for one in (stem, *(f"{stem}-{number}" for number in range(2, len(taken) + 3))) if one not in taken)
        new = etree.SubElement(manifest, etree.QName(manifest).text.replace("manifest", "item"), {
            "id": ref, "href": name, "media-type": _IMAGES[name.rpartition(".")[2].lower()], "isEmbeded": "1"})
        edit.added(new)
        return ref

    def replace(self, place: dict[str, int], op: dict[str, Any]) -> None:
        """As _Word.replace."""
        block = paragraph = self.blocks[place["at"]]
        if "row" in place:
            table = next(run.find(_hp("tbl")) for run in block.findall(_hp("run")) if run.find(_hp("tbl")) is not None)
            cell = next(cell for cell in table.iterfind(f"{_hp('tr')}/{_hp('tc')}")
                        if (_number(cell.find(_hp("cellAddr")).get("rowAddr")), _number(cell.find(_hp("cellAddr")).get("colAddr")))
                        == (place["row"], place["col"]))
            paragraph = cell.find(_hp("subList")).findall(_hp("p"))[place["para"]]
        pictures = [picture for run in paragraph.findall(_hp("run")) for picture in run.findall(_hp("pic"))]
        if len(pictures) != 1:
            _refuse(f"replace_picture {op['block']}: the paragraph holds {len(pictures) or 'no'} "
                    f"picture{'s' if len(pictures) != 1 else ''}" + ("; it takes one with one picture" if pictures else ""))
        picture = pictures[0]
        turned, flip = picture.find(_hp("rotationInfo")), picture.find(_hp("flip"))
        if turned is not None and turned.get("angle", "0") != "0" \
                or flip is not None and "1" in (flip.get("horizontal"), flip.get("vertical")):
            _refuse(f"replace_picture {op['block']}: the picture is turned or mirrored, which html-mcp does not write; replace "
                    "it in Hangul")
        theirs = copy.deepcopy(next(self.fragments[place["op"]][1][0].iter(_hp("pic"))))
        size, new = picture.find(_hp("sz")), theirs.find(_hp("sz"))
        wide = _number(size.get("width"))
        high = max(1, round(wide * _number(new.get("height")) / _number(new.get("width"))))
        size.set("height", str(high))
        sides = {"width": wide, "dimwidth": wide, "right": wide, "height": high, "dimheight": high, "bottom": high}
        for name in ("orgSz", "curSz", "imgClip", "imgDim"):
            for side in theirs.find(_hp(name)).attrib:
                theirs.find(_hp(name)).set(side, str(sides.get(side, 0)))
        for point, (x, y) in zip(theirs.find(_hp("imgRect")), ((0, 0), (wide, 0), (wide, high), (0, high))):
            point.set("x", str(x))
            point.set("y", str(y))
        for name in ("orgSz", "curSz", "renderingInfo", "imgRect", "imgClip", "imgDim"):
            if picture.find(_hp(name)) is not None:
                picture.replace(picture.find(_hp(name)), theirs.find(_hp(name)))
        if turned is not None:
            turned.set("centerX", str(wide // 2))
            turned.set("centerY", str(high // 2))
        image = picture.find(_hc("img"))
        before = image.get("binaryItemIDRef")
        image.set("binaryItemIDRef", self.item(theirs.find(_hc("img")).get("binaryItemIDRef")))
        self.tell([picture], {"source": _source(theirs.findtext(_hp("shapeComment"))), **op})
        self.edit(self.part_of[block]).changed(picture)
        self.unlist(before)

    def unlist(self, ref: str) -> None:
        """Drops the picture item *ref* and its part when nothing in the file shows it any more, as unlink does."""
        edit = self.edit(_MANIFEST)
        item = next((one for one in edit.root.iter(etree.Element) if one.get("id") == ref and one.get("href")), None)
        used = any(node.get("binaryItemIDRef") == ref for name in self.package.names if name.endswith(".xml")
                   and (name in self.edits or b"binaryItemIDRef" in self.package.read(name))
                   for node in (self.edits[name].root if name in self.edits else self.package.xml(name)).iter(etree.Element))
        if used or item is None or item.get("isEmbeded", "1") != "1" or item.get("href") in self.media.values() \
                or item.get("href") not in self.package.names or sniffed(self.package.read(item.get("href"))) is None:
            return
        self.dropped.add(item.get("href"))
        edit.remove(item)
        # python-hwpx, which the exporter writes with, lists the pictures in the header as well.
        for entry in [one for one in self.header.iter(_hh("binItem")) if f"BinData/{one.get('BinData')}" == item.get("href")]:
            holder = entry.getparent()
            self.edit(_HEADER).remove(entry)
            holder.set("itemCnt", str(len(holder)))
            self.edit(_HEADER).retagged(holder)

    def tell(self, blocks: list[etree._Element], op: dict[str, Any]) -> None:
        """Keeps the operation's alt text and source with its picture."""
        for picture in (one for block in blocks for one in block.iter(_hp("pic")) if op.get("alt") or op.get("source")):
            tell(picture, op.get("alt"), op.get("source"))

    def check(self, out: bytes, data: bytes) -> None:
        """Refuses what python-hwpx's validation finds in *out* and did not in *data*."""
        import hwpx

        found = []
        for one in (out, data):
            with hwpx.HwpxDocument.open(one) as document:
                # Without the numbers: a place later in the file is not another issue.
                found.append(Counter(re.sub(r"\d+", "#", str(issue)) for issue in document.validate().issues))
        if new := found[0] - found[1]:
            _refuse(f"the written file fails python-hwpx's validation: {shown(next(iter(new)), 300)}")
