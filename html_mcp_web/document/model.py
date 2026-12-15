"""A document as plain blocks, which the Word writer sets one for one.

Lengths are in points unless their name says mm. Colours are six hex digits without "#".
"""

from __future__ import annotations

from dataclasses import dataclass, field


def _no_borders() -> dict[str, Border | None]:
    return {"top": None, "right": None, "bottom": None, "left": None}


@dataclass
class Picture:
    data: bytes
    width: float
    height: float


@dataclass
class Run:
    """``text`` "\\n" is a line break; ``face`` is serif, sans or mono; ``field`` is "PAGE" or
    None; ``size`` is a multiple of 0.5."""

    text: str = ""
    bold: bool = False
    italic: bool = False
    underline: bool = False
    color: str = "000000"
    size: float = 11.0
    face: str = "serif"
    link: str | None = None
    sup: bool = False
    sub: bool = False
    field: str | None = None
    picture: Picture | None = None


@dataclass
class Paragraph:
    runs: list[Run]
    align: str = "left"
    indent_left: float = 0.0
    indent_right: float = 0.0
    first_line: float = 0.0
    space_before: float = 0.0
    line_height: float | None = None
    heading: int | None = None
    caption: bool = False


@dataclass
class ListItem:
    """``format`` is the CSS list-style-type at that level."""

    paragraph: Paragraph
    list_id: int
    level: int
    ordered: bool
    format: str
    start: int = 1


@dataclass
class Border:
    width: float
    color: str


@dataclass
class Cell:
    row: int
    column: int
    paragraphs: list[Paragraph]
    rowspan: int = 1
    colspan: int = 1
    borders: dict[str, Border | None] = field(default_factory=_no_borders)
    fill: str | None = None


@dataclass
class Table:
    widths: list[float]
    rows: int
    cells: list[Cell]
    header_rows: int = 0
    align: str = "center"


@dataclass
class PageBreak:
    pass


@dataclass
class PageSetup:
    """All in mm."""

    width: float = 210.0
    height: float = 297.0
    top: float = 25.4
    right: float = 25.4
    bottom: float = 25.4
    left: float = 25.4
    header: float = 12.7
    footer: float = 12.7


@dataclass
class DocumentModel:
    blocks: list[Paragraph | ListItem | Table | PageBreak]
    page: PageSetup = field(default_factory=PageSetup)
    header: list[Paragraph] = field(default_factory=list)
    footer: list[Paragraph] = field(default_factory=list)
    title: str = ""
    lang: str = "en"
