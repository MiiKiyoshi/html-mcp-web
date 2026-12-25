"""What a deck's other revisions say that the three versions of a splice do not.

An owner who takes a deletion back (Ctrl+Z after the save) gives the file again what a save does
not add: a chart, an embedded object, a video link. Before looks for it in the revisions the file
had, and in the received file; what comes back as one of them held it is written, in its bytes.

A slide's part name and a shape's number are given again: after a slide or a shape is deleted, the
editor may name the next new one the same. So the bytes of n0 and of the file cannot tell whether
"slide 4" or "shape 5" is still the one the change was made to. Since looks at every revision from
n0 to the file, and calls a slide or a shape the same one only when nothing in between puts it in
doubt; a change to any other is a conflict, never written.

A revision that is damaged on the disk holds nothing for Before, and leaves Since in doubt.
"""
from __future__ import annotations

import copy
import io
import zipfile
import zlib
from collections.abc import Iterator, Mapping
from functools import cached_property
from pathlib import Path

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.package import PPTX_MAIN, parse_xml
from html_mcp_web.received.pptx_rules import P, Key, PptxRules, _plain, _shapes, same_one

#: A revision: its bytes, or the file that holds them.
Source = bytes | str | Path

# What zipfile raises for a file that is no whole package.
_DAMAGED = (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError)


class Version(Mapping[str, bytes]):
    """The parts of a revision, each read when it is asked for."""

    def __init__(self, source: Source):
        self.archive = zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source)
        self.names = {info.filename: (info.CRC, info.file_size) for info in self.archive.infolist()}

    def __getitem__(self, name: str) -> bytes:
        return self.archive.read(name)

    def __contains__(self, name: object) -> bool:
        return name in self.names

    def __iter__(self) -> Iterator[str]:
        return iter(self.names)

    def __len__(self) -> int:
        return len(self.names)

    @cached_property
    def whole(self) -> bool:
        """Whether every part of it can be read."""
        try:
            return self.archive.testzip() is None
        except _DAMAGED:
            return False


def _opened(source: Source) -> Version | None:
    """The revision *source*, or None for one that is no package any more."""
    try:
        return Version(source)
    except _DAMAGED:
        return None


def _alike(name: str, a: Mapping[str, bytes], b: Mapping[str, bytes]) -> bool:
    if name not in a or name not in b:
        return name not in a and name not in b
    one, other = a[name], b[name]
    return one == other or canonical(parse_xml(one, name), "opc") == canonical(parse_xml(other, name), "opc")


class Before:
    """The versions of the file before this one, newest first, the received file last."""

    def __init__(self, sources: list[Source]):
        self.sources = sources
        self.versions: list[Version | None] = []

    def holding(self, *names: str) -> Iterator[Version]:
        """The versions that hold the part named first, one for each form these parts had."""
        seen = set()
        for at in range(len(self.sources)):
            if at == len(self.versions):
                self.versions.append(_opened(self.sources[at]))
            version = self.versions[at]
            if version is None:
                continue
            marks = tuple(version.names.get(name) for name in names)
            if marks[0] is not None and marks not in seen and version.whole:
                seen.add(marks)
                yield version

    def pages(self, name: str) -> list[etree._Element]:
        """The slide or notes page *name* as each version had it, its relationship ids told."""
        from html_mcp_web.received.pptx_save import _rels_of, _told

        return [_told(version, name) for version in self.holding(name, _rels_of(name))]

    def same(self, name: str, parts: Mapping[str, bytes]) -> Version | None:
        """The version that had the part *name* as *parts* has it: the same bytes, or an XML part that
        says the same and leads to the same, also where no element of it says so (a slide's layout,
        its notes page and that page's slide)."""
        from html_mcp_web.received.pptx_save import _rels_of, _silent, _told

        xml = name.lower().endswith(".xml")
        now = _told(parts, name) if xml else None
        for version in self.holding(name, _rels_of(name)):
            if not xml:
                if version[name] == parts[name]:
                    return version
                continue
            was = _told(version, name)
            told = [was, now]
            if name.startswith("ppt/slides/"):  # what an editor works out to fit a text or a table
                told = [was, copy.deepcopy(now)]
                PptxRules("").fit(was, copy.deepcopy(was), told[1])
            if _plain(told[0]) == _plain(told[1]) and _silent(version, name) == _silent(parts, name):
                return version
        return None

    def led(self, name: str, meaning: tuple) -> bool:
        """Whether a version's part *name* had a relationship that means *meaning*."""
        from html_mcp_web.received.pptx_save import _links, _meaning, _rels_of

        return any(meaning == _meaning(version, name, entry) for version in self.holding(name, _rels_of(name))
                   for entry in _links(version, name).values())

    def picture(self, data: bytes) -> bool:
        """Whether a version held the picture *data*."""
        mark = zlib.crc32(data), len(data)
        return any(name.startswith("ppt/media/") and held == mark and version[name] == data
                   for version in self.holding("[Content_Types].xml") for name, held in version.names.items())


class Since:
    """The deck from n0 to the file. *since* holds who made each revision after n0 and what it is,
    the file's own last; without it the file is taken for the one step after n0."""

    def __init__(self, n0: Mapping[str, bytes], file: Mapping[str, bytes], since: list[tuple[str, Source]] | None):
        since = since or [("", b"")]
        between = [_opened(source) for _, source in since[:-1]]
        self.certain = all(version is not None and version.whole for version in between)
        self.versions = [n0, *(version or {} for version in between), file]
        self.steps = list(zip([by for by, _ in since], self.versions, self.versions[1:]))
        self.lists: list[dict[str, str]] = []

    def numbers(self) -> list[dict[str, str]]:
        """Each version's slides with their numbers in the slide list."""
        from html_mcp_web.received.pptx_save import _OFFICE, _links, _target

        for parts in self.versions[len(self.lists):]:
            links = _links(parts, PPTX_MAIN)
            entries = parse_xml(parts[PPTX_MAIN], PPTX_MAIN).iterfind(f"{{{P}}}sldIdLst/{{{P}}}sldId")
            self.lists.append({_target(PPTX_MAIN, links[rid]): entry.get("id", "") for entry in entries
                               if (rid := entry.get(f"{{{_OFFICE}}}id")) in links})
        return self.lists

    def same_slide(self, slide: str, page: str | None = None) -> bool:
        """Whether *slide* is one slide all the way, and its notes *page* one page. A file put on the
        disk, one made from the page again or an old revision restored may hold another slide under
        the name and number: there only one that did not change is known."""
        from html_mcp_web.received.pptx_save import _links, _rels_of, _target

        page = page or slide
        if not self.certain:
            return False
        if len({listed.get(slide) for listed in self.numbers()}) != 1 or slide not in self.lists[0]:
            return False
        if page != slide and any(page not in (_target(slide, entry) for entry in _links(parts, slide).values())
                                 for parts in self.versions):
            return False
        return all(_alike(name, a, b) for by, a, b in self.steps if by in ("disk", "restore", "import")
                   for name in (slide, _rels_of(slide), page, _rels_of(page)))

    def same_shapes(self, page: str, numbers: set[str]) -> bool:
        """Whether every shape of *page* with one of *numbers* is one shape all the way."""
        def found(data: bytes) -> dict[Key, etree._Element]:
            return {key: shape for key, shape in _shapes(parse_xml(data, page)).items() if key[1] in numbers}

        before = self.versions[0][page]
        was = found(before)
        for parts in self.versions[1:] if numbers else ():
            after = parts[page]
            if after == before:
                continue
            now = found(after)
            if was.keys() != now.keys() or not all(same_one(was[key], now[key]) for key in was):
                return False
            before, was = after, now
        return True
