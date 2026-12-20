"""Where an element of a received file is: its part and its path of element children.

An address is written as the path from the part's root, counting element children only
(comments and processing instructions are skipped): /1/0/37. The main part is left out;
another part is named before a "#", as word/header1.xml#/0/1, and its root is
word/header1.xml#/. A group of sibling runs ends with the last one's place: /0/2/3-5 is runs
3 to 5.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from html_mcp_web.received.package import ReceivedFileError, shown

if TYPE_CHECKING:
    from lxml import etree

_ADDRESS = re.compile(r"(?:([^#]+)#)?/((?:(?:0|[1-9][0-9]{0,8})/)*(?:0|[1-9][0-9]{0,8})(?:-(?:0|[1-9][0-9]{0,8}))?)?")


@dataclass(frozen=True)
class Address:
    """An element of the part *part*, or with *last* the sibling runs path[-1] to last."""

    part: str
    path: tuple[int, ...]
    last: int | None = None


def _not_an_address(text: str) -> ReceivedFileError:
    return ReceivedFileError(f'"{shown(text)}" is not an address of the received file')


def format_address(address: Address, main: str) -> str:
    prefix = "" if address.part == main else f"{address.part}#"
    group = "" if address.last is None else f"-{address.last}"
    return prefix + "/" + "/".join(str(index) for index in address.path) + group


def parse_address(text: str, main: str) -> Address:
    match = _ADDRESS.fullmatch(text)
    if not match:
        raise _not_an_address(text)
    part, steps = match.group(1) or main, match.group(2) or ""
    if not steps:
        return Address(part, ())
    steps, _, last = steps.partition("-")
    path = tuple(int(step) for step in steps.split("/"))
    if last and int(last) <= path[-1]:
        raise _not_an_address(text)
    return Address(part, path, int(last) if last else None)


def element_children(element: etree._Element) -> list[etree._Element]:
    """The element's children that are elements, without comments and processing instructions."""
    return [child for child in element if isinstance(child.tag, str)]


def element_at(root: etree._Element, path: tuple[int, ...]) -> etree._Element:
    element = root
    for index in path:
        children = element_children(element)
        if not 0 <= index < len(children):
            raise _not_an_address("/" + "/".join(str(step) for step in path))
        element = children[index]
    return element


def path_of(element: etree._Element) -> tuple[int, ...]:
    path: list[int] = []
    parent = element.getparent()
    while parent is not None:
        path.append(element_children(parent).index(element))
        element, parent = parent, parent.getparent()
    return tuple(reversed(path))
