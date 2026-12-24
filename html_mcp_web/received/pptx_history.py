"""What a deck's other revisions say that the three versions of a splice do not.

A slide's part name and a shape's number are given again: after a slide or a shape is deleted, the
editor may name the next new one the same. So the bytes of n0 and of the file cannot tell whether
"slide 4" or "shape 5" is still the one the change was made to. Since looks at every revision from
n0 to the file, and calls a slide or a shape the same one only when nothing in between puts it in
doubt; a change to any other is a conflict, never written.
"""
from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator, Mapping
from pathlib import Path

from lxml import etree

from html_mcp_web.received.canon import canonical
from html_mcp_web.received.package import PPTX_MAIN, parse_xml
from html_mcp_web.received.pptx_rules import P, Key, _shapes, same_one

#: A revision: its bytes, or the file that holds them.
Source = bytes | str | Path


class Version(Mapping[str, bytes]):
    """The parts of a revision, each read when it is asked for."""

    def __init__(self, source: Source):
        self.archive = zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source)
        self.names = set(self.archive.namelist())

    def __getitem__(self, name: str) -> bytes:
        return self.archive.read(name)

    def __contains__(self, name: object) -> bool:
        return name in self.names

    def __iter__(self) -> Iterator[str]:
        return iter(self.names)

    def __len__(self) -> int:
        return len(self.names)


def _alike(name: str, a: Mapping[str, bytes], b: Mapping[str, bytes]) -> bool:
    if name not in a or name not in b:
        return name not in a and name not in b
    one, other = a[name], b[name]
    return one == other or canonical(parse_xml(one, name), "opc") == canonical(parse_xml(other, name), "opc")


class Since:
    """The deck from n0 to the file. *since* holds who made each revision after n0 and what it is,
    the file's own last; without it the file is taken for the one step after n0."""

    def __init__(self, n0: Mapping[str, bytes], file: Mapping[str, bytes], since: list[tuple[str, Source]] | None):
        since = since or [("", b"")]
        self.versions = [n0, *(Version(source) for _, source in since[:-1]), file]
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
        disk or an old revision restored may hold another slide under the name and number: there
        only one that did not change is known."""
        from html_mcp_web.received.pptx_save import _links, _rels_of, _target

        page = page or slide
        if len({listed.get(slide) for listed in self.numbers()}) != 1 or slide not in self.lists[0]:
            return False
        if page != slide and any(page not in (_target(slide, entry) for entry in _links(parts, slide).values())
                                 for parts in self.versions):
            return False
        return all(_alike(name, a, b) for by, a, b in self.steps if by in ("disk", "restore")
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
