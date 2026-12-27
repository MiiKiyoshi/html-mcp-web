"""How a Hangul file's tables look: the widths of their columns, and each cell's height, margins,
borders, ground and where its text stands; and how close the letters of a run stand.

The Read view of a file edited in place is drawn with them (native/projection.py). An import
edited as HTML has none: what the page may change there is what the export writes back.

A table gets data-cols, its columns' widths in mm, which the build lays it out by
(document/build.py), and a cell data-cell, the number of its rule in the content's <style>: cells
that look alike share one, so a form of thousands of cells has some dozens of rules.
"""
from __future__ import annotations

import re

from html_mcp_web.received.address import element_children

HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HH = "http://www.hancom.co.kr/hwpml/2011/head"
HC = "http://www.hancom.co.kr/hwpml/2011/core"

#: HWPUNIT, 1/7200 inch, to a mm.
_PER_MM = 7200 / 25.4
_MOST = 1_000_000  # HWPUNIT: about 3.5 m
#: The most columns a table is laid out by: Hangul makes no more than 63 at once, and widths are
#: worked out per column.
MOST_COLUMNS = 1024
#: The closest letters are set, in hundredths of their size: drawn at their full width, they run
#: into each other when closer.
CLOSEST = -8
_COLOR = re.compile(r"#(?:[0-9A-Fa-f]{2})?([0-9A-Fa-f]{6})")
_WIDTH = re.compile(r"(\d{1,2}(?:\.\d{1,3})?) ?mm")
_LINES = {"SOLID": "solid", "DASH": "dashed", "LONG_DASH": "dashed", "DASH_DOT": "dashed", "DASH_DOT_DOT": "dashed",
          "DOT": "dotted", "CIRCLE": "dotted", "DOUBLE_SLIM": "double", "SLIM_THICK": "double", "THICK_SLIM": "double",
          "SLIM_THICK_SLIM": "double"}
_STANDS = {"TOP": "top", "CENTER": "middle", "BOTTOM": "bottom"}
#: What the Read view changes of the page an import has: nothing in it is typed into, so what is
#: locked stands as the file shows it.
PLAIN = """[data-locked]:not(img) { border: 0; color: inherit; }
[data-locked="section settings"], [data-locked="table"] { display: none; }
[data-locked="tracked change"] { color: #666; }
/* An empty paragraph is an empty line; an empty cell is as high as the file says. */
p[data-src] { min-height: 1lh; }
/* Spaces stand as typed: a form sets the places of its words with them. */
[data-run] { white-space: pre-wrap; }
.ln [data-run] { white-space: pre; }
[data-char] { letter-spacing: var(--own); }
.ln [data-char] .ls { letter-spacing: calc(var(--ls) + var(--own)); }
table[data-cols] { table-layout: fixed; }
table[data-cols] td { box-sizing: border-box; overflow-wrap: anywhere; }
/* Hangul gives a cell's last line no space under it. */
td[data-cell] > p { position: relative; top: calc((1em - 1lh) / 2); }
td[data-cell] > p:last-child { margin-bottom: calc(1em - 1lh); }
td[data-cell] > p:only-child { min-height: 0; }"""


def _length(element, name: str) -> int | None:
    value = element.get(name, "") if element is not None else ""
    return min(int(value), _MOST) if value.isascii() and value.isdigit() and len(value) < 10 else None


def _mm(value: float) -> str:
    return format(round(value / _PER_MM, 2), "g")


def column_widths(cells: list[tuple[int, int, int | None]]) -> list[float] | None:
    """The widths of a table's columns, from its cells as (column, columns covered, width). A column
    no cell has alone gets what the merged ones leave it; those nothing tells apart share evenly.
    None where the cells say too little."""
    count = max((column + span for column, span, _ in cells), default=0)
    if not 0 < count <= MOST_COLUMNS:
        return None
    # Where each column's left edge stands: a cell's width ties its two edges.
    edges: list[float | None] = [0, *[None] * count]
    # A cell of one column says more than a merged one, whose width can be left from before a change.
    ties = {(column, column + span): width for column, span, width in reversed(cells) if width}
    ties = dict(sorted(ties.items(), key=lambda tie: (tie[0][1] - tie[0][0], tie[0][0])))
    moved = True
    while moved:
        moved = False
        for (left, right), width in ties.items():
            if edges[left] is not None and edges[right] is None:
                edges[right], moved = edges[left] + width, True
            elif edges[right] is not None and edges[left] is None:
                edges[left], moved = edges[right] - width, True
            if moved and right - left > 1:
                break
    if edges[count] is None:
        return None
    known = [index for index, edge in enumerate(edges) if edge is not None]
    for before, after in zip(known, known[1:]):
        for index in range(before + 1, after):
            edges[index] = edges[before] + (edges[after] - edges[before]) * (index - before) / (after - before)
    widths = [right - left for left, right in zip(edges, edges[1:])]
    return widths if all(width >= 0 for width in widths) and sum(widths) > 0 else None


class TableLooks:
    """The looks of one file's tables. *fills*: the header's borderFill definitions, in order."""

    def __init__(self, fills: list) -> None:
        self.fills = fills
        self.ground: dict[str | None, str] = {}
        self.rules: dict[str, int] = {}
        self.chars: dict[str, float] = {}

    def columns(self, table) -> str:
        """The table's attribute, "" where its cells do not tell its columns."""
        cells = []
        for row in element_children(table):
            for cell in element_children(row) if row.tag == f"{{{HP}}}tr" else ():
                if cell.tag == f"{{{HP}}}tc":
                    column = _length(cell.find(f"{{{HP}}}cellAddr"), "colAddr")
                    if column is None:
                        return ""
                    cells.append((column, _length(cell.find(f"{{{HP}}}cellSpan"), "colSpan") or 1,
                                  _length(cell.find(f"{{{HP}}}cellSz"), "width")))
        widths = column_widths(cells)
        return "" if widths is None else f' data-cols="{" ".join(map(_mm, widths))}"'

    def cell(self, table, cell) -> str:
        """The cell's attribute."""
        margin = cell.find(f"{{{HP}}}cellMargin") if cell.get("hasMargin") == "1" else table.find(f"{{{HP}}}inMargin")
        css = "padding: " + " ".join(f"{_mm(_length(margin, side) or 0)}mm" for side in ("top", "right", "bottom", "left"))
        inner = cell.find(f"{{{HP}}}subList")
        css += f"; vertical-align: {_STANDS.get(inner.get('vertAlign', '') if inner is not None else '', 'top')}"
        # A cell over several rows is as high as they are.
        if (_length(cell.find(f"{{{HP}}}cellSpan"), "rowSpan") or 1) == 1:
            if height := _length(cell.find(f"{{{HP}}}cellSz"), "height"):
                css += f"; height: {_mm(height)}mm"
        css += self.fill(cell.get("borderFillIDRef"))
        return f' data-cell="{self.rules.setdefault(css, len(self.rules) + 1)}"'

    def char(self, ref: str | None, shape) -> str:
        """The attribute of a run in the character shape *shape* (at *ref*): letters set closer or wider (자간),
        and closer by half of what narrow ones (장평) are narrower, which a browser draws at their full width."""
        if ref not in self.chars:
            own = 0
            if shape is not None:
                for name, usual, part in (("spacing", 0, 1), ("ratio", 100, 0.5)):
                    value = shape.find(f"{{{HH}}}{name}")
                    value = value.get("hangul", "") if value is not None else ""
                    own += (int(value) - usual) * part if re.fullmatch(r"-?[0-9]{1,3}", value) else 0
            self.chars[ref] = max(CLOSEST, min(50, own)) / 100
        return f' data-char="{self.chars[ref]:g}"' if self.chars[ref] else ""

    def fill(self, ref: str | None) -> str:
        """The borders and the ground of the borderFill *ref* names by its place, from 1."""
        if ref not in self.ground:
            place = int(ref) if ref and ref.isascii() and ref.isdigit() and len(ref) < 10 else 0
            self.ground[ref] = self._fill(self.fills[place - 1]) if 0 < place <= len(self.fills) else "; border: 0"
        return self.ground[ref]

    @staticmethod
    def _fill(fill) -> str:
        css = ""
        for side in ("top", "right", "bottom", "left"):
            line = fill.find(f"{{{HH}}}{side}Border")
            kind = _LINES.get(line.get("type", "")) if line is not None else None
            if kind is None:
                css += f"; border-{side}: 0"
                continue
            width, color = _WIDTH.fullmatch(line.get("width", "")), _COLOR.fullmatch(line.get("color", ""))
            css += (f"; border-{side}: {width[1] if width else '0.12'}mm {kind} #{color[1] if color else '000000'}")
        brush = fill.find(f"{{{HC}}}fillBrush/{{{HC}}}winBrush")
        if brush is not None and (color := _COLOR.fullmatch(brush.get("faceColor", ""))):
            css += f"; background: #{color[1]}"
        return css

    def style(self) -> str:
        """The rules of the content's <style>."""
        chars = sorted({own for own in self.chars.values() if own})
        return "\n".join([PLAIN, *(f'[data-char="{own:g}"] {{ --own: {own:g}em; }}' for own in chars),
                          *(f'td[data-cell="{number}"] {{ {css}; }}' for css, number in self.rules.items())])
