"""A document as plain blocks, which the Word writer sets one for one.

Lengths are in points unless their name says mm. Colours are six hex digits without "#".
"""

from __future__ import annotations

import base64
import json
import time
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _no_borders() -> dict[str, Border | None]:
    return {"top": None, "right": None, "bottom": None, "left": None}


@dataclass
class Picture:
    """``source`` says where the picture is made, the link its page keeps on it."""

    data: bytes
    width: float
    height: float
    source: str | None = None


#: The attributes a page keeps on an <svg> to say where the figure is made: a Figma frame, a datadeck graph, a script.
MADE_BY = ("data-figma", "data-datadeck", "data-source")


def made_by(svg: bytes) -> str | None:
    """Where the drawing *svg* is made, of its root's attributes."""
    from lxml import etree

    parser = etree.XMLPullParser(events=("start",), resolve_entities=False, no_network=True, load_dtd=False)
    try:
        for at in range(0, len(svg), 1 << 16):
            parser.feed(svg[at:at + (1 << 16)])
            for _, root in parser.read_events():
                return next((root.get(name) for name in MADE_BY if root.get(name)), None)
    except etree.XMLSyntaxError:
        pass
    return None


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
    """``format`` is the CSS list-style-type at that level; ``instance`` names the ``ul`` or
    ``ol`` element the item stands in, so two sub-lists one after the other in an item are two
    lists (0 when unknown)."""

    paragraph: Paragraph
    list_id: int
    level: int
    ordered: bool
    format: str
    start: int = 1
    instance: int = 0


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
    # Where the cell's text stands from top to bottom: top, middle or bottom.
    valign: str = "top"


@dataclass
class Table:
    """``space_before`` is the gap above the table; ``cell_margins`` is the space inside every
    cell, top, right, bottom and left, or None for Word's own."""

    widths: list[float]
    rows: int
    cells: list[Cell]
    header_rows: int = 0
    align: str = "center"
    space_before: float = 0.0
    cell_margins: tuple[float, float, float, float] | None = None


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


# The page as it is drawn in a file, unscaled and unshifted: the served artifact's own
# stylesheet scales each page and moves it aside. The page keeps its size.
JS_SETUP = """
const st = document.createElement('style');
st.textContent = 'section.page{transform:none !important;margin:0 auto !important}';
document.head.appendChild(st);
"""

# The box an element is drawn in. Math is drawn where its parts are: KaTeX sets inline math
# at line height 0, and a displayed equation's boxes are as wide as the column.
DRAWN = r"""
const drawn = (el) => {
  const parts = el.matches('.katex, .katex-display') ? el.querySelectorAll('.katex-html *') : [el];
  let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
  for (const part of parts) {
    if (part.closest('.katex-mathml') !== null) continue;
    for (const box of part.getClientRects()) {
      if (box.width === 0 || box.height === 0) continue;
      left = Math.min(left, box.left); top = Math.min(top, box.top);
      right = Math.max(right, box.right); bottom = Math.max(bottom, box.bottom);
    }
  }
  return left === Infinity ? null : {left, top, width: right - left, height: bottom - top};
};
"""

# Walk the built pages into the blocks of the model, as JSON: every column's children in
# order, each with the data-block number the pour kept on every part of a block it cut. A
# drawing (an svg, a canvas, math) is marked data-model-shot="N" for JS_SHOT. A paragraph's
# runs keep the spaces at their ends: a part cut at a space has it at the start of the next.
JS_READ = DRAWN + f"const MADE_BY = {json.dumps(MADE_BY)};" + r"""
const PT = 0.75;
const pages = Array.from(document.querySelectorAll('section.page'));
if (pages.length === 0) return null;
const cs = (el) => getComputedStyle(el);
const pt = (px) => Math.round(px * PT * 100) / 100;
const half = (px) => Math.round(px * PT * 2) / 2;
const mm = (px) => Math.round(px * 25.4 / 96 * 10) / 10;
const hex = (colour) => {
  const parts = (colour || '').match(/[\d.]+/g);
  if (parts === null || parts.length < 3 || (parts.length > 3 && Number(parts[3]) === 0)) return null;
  return parts.slice(0, 3).map((value) => Math.round(Number(value)).toString(16).padStart(2, '0')).join('').toUpperCase();
};
const face = (s) => /mono/i.test(s.fontFamily) ? 'mono' : /sans/i.test(s.fontFamily) ? 'sans' : 'serif';
const align = (value) => /center/.test(value) ? 'center' : /right|end/.test(value) ? 'right'
  : value === 'justify' ? 'justify' : 'left';
const keepsBreaks = (el) => el !== null && /^(pre|pre-wrap|break-spaces)/.test(cs(el).whiteSpace);
const svgSource = (src) => /^data:image\/svg\+xml/i.test(src || '') || /\.svgz?(?:[?#]|$)/i.test(src || '');
const shotted = (el) => el.matches('svg, .svg-html, canvas, .katex, .katex-display')
  || (el.tagName === 'IMG' && svgSource(el.getAttribute('src')));
// A line the pour set is a block of its own, and is one line of its paragraph's text.
const isBlock = (el) => {
  if (el.matches('.ln, .pour-hyphen')) return false;
  const display = cs(el).display;
  return display !== 'none' && !display.startsWith('inline') && display !== 'contents';
};

let shots = 0;
for (const stale of document.querySelectorAll('[data-model-shot]')) stale.removeAttribute('data-model-shot');
const marks = (el, s, base) => {
  const tag = el.tagName.toLowerCase();
  const sup = base.sup || tag === 'sup' || s.verticalAlign === 'super';
  const sub = base.sub || tag === 'sub' || s.verticalAlign === 'sub';
  return {
    text: '', bold: parseInt(s.fontWeight) >= 600, italic: s.fontStyle !== 'normal',
    underline: base.underline || tag === 'u' || tag === 'ins' || s.textDecorationLine.includes('underline'),
    color: hex(s.color) || '000000',
    // Word sets a superscript smaller on its own, from the size of the text around it.
    size: sup || sub ? base.size : half(parseFloat(s.fontSize)),
    face: face(s), link: tag === 'a' && el.hasAttribute('href') ? el.getAttribute('href') : base.link,
    sup, sub, field: null,
  };
};
const baseOf = (el) => marks(el, cs(el), {underline: false, link: null, sup: false, sub: false});
const push = (out, run) => {
  // Spaces collapse across runs as they do on the page.
  const last = out.length ? out[out.length - 1] : null;
  if (run.text.startsWith(' ') && last !== null && /[ \n]$/.test(last.text)) run.text = run.text.slice(1);
  if (run.text !== '' || run.shot !== undefined || run.img !== undefined || run.field !== null) out.push(run);
};
const runsOf = (nodes, out, base) => {
  for (const n of nodes) {
    if (n.nodeType === 3) {
      if (keepsBreaks(n.parentElement)) out.push(Object.assign({}, base, {text: n.textContent}));
      else push(out, Object.assign({}, base, {text: n.textContent.replace(/\s+/g, ' ')}));
      continue;
    }
    if (n.nodeType !== 1) continue;
    const tag = n.tagName.toLowerCase();
    if (tag === 'br') { out.push(Object.assign({}, base, {text: '\n'})); continue; }
    if (/^(ul|ol|script|style|template)$/.test(tag) || n.matches('.pour-hyphen, .katex-mathml')) continue;
    const s = cs(n);
    if (s.display === 'none') continue;
    // Word has no ring around a run: a callout, a whole number from 1 to 20, is the circled
    // digit of its number in the ring's colour, as the PowerPoint export writes it.
    if (n.matches('span.callout')) {
      // One that opens a list item numbered by it is followed by a tab, which takes the words to
      // the item's hanging indent, where its later lines start, as the ring's gap does.
      const tab = n.closest('li[data-callout]')?.querySelector('span.callout') === n ? '\t' : '';
      push(out, Object.assign({}, base, {text: String.fromCodePoint(0x2460 + Number(n.textContent.trim()) - 1) + tab,
                                         color: hex(s.color) || base.color}));
      continue;
    }
    const run = marks(n, s, base);
    if (n.matches('.page-number')) { out.push(Object.assign(run, {text: n.textContent, field: 'PAGE'})); continue; }
    if (tag === 'img' && !shotted(n)) {
      const box = n.getBoundingClientRect();
      out.push(Object.assign(run, {img: n.getAttribute('src') || '', width: pt(box.width), height: pt(box.height)}));
      continue;
    }
    if (shotted(n)) {
      // An svg file is shot as drawn, and is still a file the project must hold, drawn or not.
      if (tag === 'img') run.file = n.getAttribute('src') || '';
      const svg = tag === 'svg' ? n : n.querySelector('svg');
      run.source = MADE_BY.map((name) => svg?.getAttribute(name)).find(Boolean);
      const box = drawn(n);
      if (box !== null) {
        n.setAttribute('data-model-shot', String(shots));
        Object.assign(run, {shot: shots++, width: pt(box.width), height: pt(box.height)});
      }
      if (box !== null || tag === 'img') out.push(run);
      continue;
    }
    const block = isBlock(n);
    const broken = () => out.length === 0 || out[out.length - 1].text.endsWith('\n');
    if (block && !broken()) out.push(Object.assign({}, base, {text: '\n'}));
    runsOf(n.childNodes, out, run);
    if (block && !broken()) out.push(Object.assign({}, base, {text: '\n'}));
  }
};

// A paragraph set in el's style from nodes, el's children by default. Its offsets are those
// of el's content box inside the place, the column, a cell or the header; its gap is the
// one to what stands above it there, from vbox, the box its text is drawn in.
const paraOf = (el, place, nodes, extra = {}) => {
  const s = cs(el);
  const runs = [];
  runsOf(nodes || el.childNodes, runs, baseOf(el));
  if (runs.length === 0 || runs.every((run) => run.shot === undefined && run.img === undefined && run.file === undefined
                                              && run.field === null && run.text.trim() === '')) return null;
  const box = el.getBoundingClientRect();
  const vbox = extra.vbox || box;
  const left = box.left + parseFloat(s.borderLeftWidth) + parseFloat(s.paddingLeft);
  const right = box.right - parseFloat(s.borderRightWidth) - parseFloat(s.paddingRight);
  const gap = place.bottom === null ? 0 : Math.max(0, vbox.top - place.bottom);
  place.bottom = vbox.bottom;
  // Less than half a point is how a collapsed border's half or a rounding lands, not an indent.
  const indent = (px) => Math.abs(px * PT) < 0.5 ? 0 : pt(px);
  return {kind: 'p', runs, pre: keepsBreaks(el), align: align(s.textAlign),
          indent_left: indent(left - place.left), indent_right: indent(place.right - right),
          first_line: pt(parseFloat(s.textIndent) || 0), space_before: pt(gap),
          line_height: s.lineHeight === 'normal' ? null : pt(parseFloat(s.lineHeight)),
          heading: extra.heading || null, caption: !!extra.caption};
};
// The line boxes text beside blocks is set on: a range gives the letters' own boxes, shorter
// than the line, so each line is taken a pitch tall about its middle.
const nodesBox = (parent, nodes) => {
  const range = document.createRange();
  range.setStartBefore(nodes[0]);
  range.setEndAfter(nodes[nodes.length - 1]);
  const lines = Array.from(range.getClientRects()).filter((box) => box.width > 0 && box.height > 0);
  const pitch = parseFloat(cs(parent).lineHeight);
  if (lines.length === 0 || !(pitch > 0)) return range.getBoundingClientRect();
  const middle = (box) => (box.top + box.bottom) / 2;
  return {top: Math.min(...lines.map(middle)) - pitch / 2, bottom: Math.max(...lines.map(middle)) + pitch / 2};
};

// A list's items, a nested list one level down. In a cell or a header an item is a
// paragraph of its own, its marker written as its text.
let lists = 1000000;
const ALPHA = (n) => {
  let s = '';
  for (; n > 0; n = Math.floor((n - 1) / 26)) s = String.fromCharCode(97 + (n - 1) % 26) + s;
  return s;
};
const ROMAN = (n) => [[1000, 'm'], [900, 'cm'], [500, 'd'], [400, 'cd'], [100, 'c'], [90, 'xc'], [50, 'l'],
  [40, 'xl'], [10, 'x'], [9, 'ix'], [5, 'v'], [4, 'iv'], [1, 'i']].reduce((s, [v, r]) => {
  for (; n >= v; n -= v) s += r;
  return s;
}, '');
const HANGUL = '가나다라마바사아자차카타파하';
const marker = (type, n) => ({disc: '•', circle: '◦', square: '▪', none: ''}[type]
  ?? ({'lower-alpha': ALPHA(n), 'lower-latin': ALPHA(n), 'upper-alpha': ALPHA(n).toUpperCase(),
      'upper-latin': ALPHA(n).toUpperCase(), 'lower-roman': ROMAN(n), 'upper-roman': ROMAN(n).toUpperCase(),
      hangul: HANGUL[(n - 1) % HANGUL.length]}[type] ?? String(n)) + '.');
let instances = 0;
const listOf = (list, level, out, place, id, inCell) => {
  const ordered = list.tagName === 'OL';
  const instance = ++instances;
  const indent = parseFloat(cs(list).paddingLeft) || 0;
  let number = ordered ? list.start : 1;
  for (const li of list.children) {
    if (li.tagName !== 'LI') continue;
    const s = cs(li);
    const subs = Array.from(li.children).filter((child) => /^(UL|OL)$/.test(child.tagName));
    // An item's own text stands above its first sub-list.
    let vbox;
    if (subs.length) vbox = {top: li.getBoundingClientRect().top, bottom: subs[0].getBoundingClientRect().top};
    const para = paraOf(li, place, null, {vbox});
    if (para !== null) {
      if (inCell) {
        const label = marker(s.listStyleType, number);
        const {shot, img, ...look} = para.runs[0];
        if (label) para.runs.unshift(Object.assign(look, {text: label + ' ', field: null}));
        // The marker as text starts where the page draws the marker.
        para.indent_left = pt(Math.max(0, para.indent_left / PT - indent));
        out.push(para);
      } else {
        // A marker hangs in the list's indent; an item drawn without one, as one numbered by a
        // callout, starts its first line where its own indent puts it.
        para.first_line = pt((parseFloat(s.textIndent) || 0) - (s.listStyleType === 'none' ? 0 : indent));
        out.push({kind: 'li', paragraph: para, list_id: id, level: Math.min(level, 8), ordered,
                  format: s.listStyleType, start: ordered ? list.start : 1, instance});
      }
    }
    number += 1;
    for (const sub of subs) listOf(sub, level + 1, out, place, id, inCell);
  }
};

// A table and its caption: the caption is a paragraph of its own, on the side of the table
// the page draws it, and the table's gap is the one to its first row or to a caption above.
const tableOf = (table, place, out) => {
  const box = table.getBoundingClientRect();
  const rows = Array.from(table.rows);
  const caption = table.caption;
  const below = caption !== null && cs(caption).captionSide === 'bottom';
  if (caption !== null && !below) {
    const para = paraOf(caption, place, null, {caption: true});
    if (para !== null) out.push(para);
  }
  const top = caption !== null && !below ? caption.getBoundingClientRect().bottom : box.top;
  const gap = place.bottom === null ? 0 : Math.max(0, top - place.bottom);
  // The grid's columns start where the cells start.
  const lefts = rows.flatMap((row) => Array.from(row.cells, (cell) => cell.getBoundingClientRect().left));
  lefts.sort((a, b) => a - b);
  const edges = [];
  for (const x of lefts) if (edges.length === 0 || x - edges[edges.length - 1] > 0.5) edges.push(x);
  if (edges.length === 0) edges.push(box.left);
  edges[0] = Math.min(edges[0], box.left);
  const columnAt = (x) => { let at = 0; edges.forEach((edge, index) => { if (edge <= x + 0.5) at = index; }); return at; };
  edges.push(Math.max(box.right, edges[edges.length - 1]));
  const widths = edges.slice(1).map((edge, index) => pt(edge - edges[index]));
  const taken = new Set();
  const cells = [];
  const collapsed = cs(table).borderCollapse === 'collapse';
  const side = (s, name) => {
    const style = s['border' + name + 'Style'], width = parseFloat(s['border' + name + 'Width']) || 0;
    return style === 'none' || style === 'hidden' || width === 0 ? null
      : {width: pt(width), color: hex(s['border' + name + 'Color']) || '000000'};
  };
  rows.forEach((row, rowIndex) => {
    for (const td of row.cells) {
      const r = td.getBoundingClientRect();
      const column = columnAt(r.left);
      if (taken.has(rowIndex + ',' + column)) continue;
      // A span reaches as far as the grid, and no further than the cells already placed.
      const free = (row, count) => Array.from({length: count}, (_, c) => !taken.has(row + ',' + (column + c))).every(Boolean);
      let colspan = Math.max(1, edges.slice(0, -1).filter((edge) => edge >= r.left - 0.5 && edge < r.right - 0.5).length);
      while (colspan > 1 && !free(rowIndex, colspan)) colspan -= 1;
      const asked = td.rowSpan === 0 ? rows.length - rowIndex : Math.min(td.rowSpan || 1, rows.length - rowIndex);
      let rowspan = 1;
      while (rowspan < asked && free(rowIndex + rowspan, colspan)) rowspan += 1;
      for (let k = 0; k < rowspan; k++) for (let c = 0; c < colspan; c++) taken.add((rowIndex + k) + ',' + (column + c));
      const s = cs(td);
      // A collapsed border stands half inside the cell's box.
      const share = collapsed ? 0.5 : 1;
      const inner = {left: r.left + parseFloat(s.borderLeftWidth) * share + parseFloat(s.paddingLeft),
                     right: r.right - parseFloat(s.borderRightWidth) * share - parseFloat(s.paddingRight), bottom: null};
      const paragraphs = [];
      flow(td, paragraphs, inner, true);
      const borders = {top: side(s, 'Top'), right: side(s, 'Right'), bottom: side(s, 'Bottom'), left: side(s, 'Left')};
      // A cell whose text stands on its first line's baseline has it at the top, as Word sets it.
      const valign = s.verticalAlign === 'middle' || s.verticalAlign === 'bottom' ? s.verticalAlign : 'top';
      cells.push({row: rowIndex, column, rowspan, colspan, paragraphs, borders, fill: hex(s.backgroundColor), valign});
    }
  });
  const leftGap = box.left - place.left, rightGap = place.right - box.right;
  const first = rows.length && rows[0].cells.length ? cs(rows[0].cells[0]) : null;
  // The table's box holds a caption below it too, which is measured from the last row.
  place.bottom = below && rows.length ? rows[rows.length - 1].getBoundingClientRect().bottom : box.bottom;
  out.push({kind: 'table', widths, rows: rows.length, cells, header_rows: table.tHead ? table.tHead.rows.length : 0,
            align: Math.abs(leftGap - rightGap) < 1 ? 'center' : leftGap < rightGap ? 'left' : 'right',
            space_before: pt(gap),
            cell_margins: first === null ? null
              : ['Top', 'Right', 'Bottom', 'Left'].map((side) => pt(parseFloat(first['padding' + side]) || 0))});
  if (below) {
    const para = paraOf(caption, place, null, {caption: true});
    if (para !== null) out.push(para);
  }
};

const blockOf = (el, out, place, inCell, id) => {
  const tag = el.tagName.toLowerCase();
  if (/^(script|style|template)$/.test(tag) || cs(el).display === 'none') return;
  if (tag === 'hr') { if (el.matches('.page-break') && !inCell) out.push({kind: 'break'}); return; }
  if (tag === 'ul' || tag === 'ol') { listOf(el, 0, out, place, id ?? lists++, inCell); return; }
  if (tag === 'table') {
    if (!inCell) { tableOf(el, place, out); return; }
    for (const row of el.rows) for (const cell of row.cells) flow(cell, out, place, true);
    return;
  }
  let para = null;
  if (/^h[1-6]$/.test(tag)) para = paraOf(el, place, null, {heading: Number(tag[1])});
  else if (tag === 'figcaption' || tag === 'caption') para = paraOf(el, place, null, {caption: true});
  else if (tag === 'p' || tag === 'pre') para = paraOf(el, place, null);
  else if (tag === 'img' || shotted(el)) {
    // A drawing standing on its own is a paragraph of its own, set as its parent sets it.
    para = paraOf(el.parentElement, place, [el], {vbox: el.getBoundingClientRect()});
  } else if (Array.from(el.children).some(isBlock)) { flow(el, out, place, inCell); return; }
  else para = paraOf(el, place, null);
  if (para !== null) out.push(para);
};
// A container's children in order; text written beside its blocks is a paragraph too.
const flow = (parent, out, place, inCell) => {
  let pending = [];
  const flush = () => {
    if (pending.length) {
      // Text alone in its container is drawn in the container's box; beside blocks, in its own.
      const alone = Array.from(parent.childNodes).every((node) => pending.includes(node)
        || (node.nodeType === 3 && node.textContent.trim() === '') || node.nodeType === 8);
      const para = paraOf(parent, place, pending, {vbox: alone ? undefined : nodesBox(parent, pending)});
      if (para !== null) out.push(para);
    }
    pending = [];
  };
  for (const node of parent.childNodes) {
    if (node.nodeType === 1 && isBlock(node)) { flush(); blockOf(node, out, place, inCell); }
    else if (node.nodeType === 1 || pending.length || (node.nodeType === 3 && node.textContent.trim() !== '')) {
      pending.push(node);
    }
  }
  flush();
};
const placeOf = (el) => {
  const box = el.getBoundingClientRect();
  return {left: box.left, right: box.right, bottom: null};
};

const blocks = [];
for (const page of pages) {
  for (const column of page.querySelectorAll('.column')) {
    const place = placeOf(column);
    for (const child of column.children) {
      const out = [];
      const block = child.dataset.block === undefined ? null : Number(child.dataset.block);
      blockOf(child, out, place, false, /^(UL|OL)$/.test(child.tagName) ? block : undefined);
      blocks.push({block, items: out});
    }
  }
}
const first = pages[0];
const sheet = first.getBoundingClientRect();
const body = first.querySelector('.page-body');
const frame = body === null ? sheet : body.getBoundingClientRect();
const header = first.querySelector('.page-header');
const footer = first.querySelector('.page-footer');
const story = (part) => {
  const out = [];
  if (part !== null) flow(part, out, placeOf(part), true);
  return out;
};
return {
  title: document.title, lang: document.documentElement.lang || 'en',
  page: {width: mm(sheet.width), height: mm(sheet.height), top: mm(frame.top - sheet.top),
         right: mm(sheet.right - frame.right), bottom: mm(sheet.bottom - frame.bottom), left: mm(frame.left - sheet.left),
         header: header === null ? 12.7 : mm(header.getBoundingClientRect().top - sheet.top),
         footer: footer === null ? 12.7 : mm(sheet.bottom - footer.getBoundingClientRect().bottom)},
  header: story(header), footer: story(footer), blocks, shots,
};
"""

# The box of a marked drawing in the document's pixels, once it is scrolled into view.
JS_SHOT = DRAWN + r"""
const el = document.querySelector('[data-model-shot="' + arguments[0] + '"]');
el.scrollIntoView({block: 'center'});
const box = drawn(el);
return [box.left + scrollX, box.top + scrollY, box.width, box.height];
"""

# Marks a run states; runs that agree on all of them are one run.
_MARKS = ("bold", "italic", "underline", "color", "size", "face", "link", "sup", "sub")


def _project_file(src: str, project_dir: Path) -> Path:
    """The file an img points at, which must be inside the project. Its path is read from the
    project folder, as the page reads it (its base is /project/), wherever the document is."""
    from ..config import resolve_on_disk

    source = resolve_on_disk(project_dir, src.split("?", 1)[0].split("#", 1)[0]).resolve()
    if not source.is_relative_to(project_dir.resolve()) or not source.is_file():
        raise FileNotFoundError(f"image {src!r} is not a file inside the project "
                                "(an image's path is read from the project folder)")
    return source


def _image_bytes(src: str, project_dir: Path) -> bytes:
    """A raster image an img points at: a data URI, or a file inside the project."""
    if src.startswith("data:"):
        head, payload = src.split(",", 1)
        return base64.b64decode(payload) if ";base64" in head else urllib.parse.unquote_to_bytes(payload)
    return _project_file(src, project_dir).read_bytes()


def _run(data: dict[str, Any], shots: list[bytes], project_dir: Path) -> Run:
    picture = None
    if "img" in data:
        picture = Picture(_image_bytes(data["img"], project_dir), data["width"], data["height"])
    elif "shot" in data:
        picture = Picture(shots[data["shot"]], data["width"], data["height"], data.get("source"))
    # An svg file is shot as drawn, and must be in the project whether it drew anything or not.
    if "file" in data and not data["file"].startswith("data:"):
        _project_file(data["file"], project_dir)
    if "file" in data and picture is not None:
        picture.source = made_by(_image_bytes(data["file"], project_dir))
    return Run(text=data["text"], field=data["field"], picture=picture, **{name: data[name] for name in _MARKS})


def _paragraph(data: dict[str, Any], shots: list[bytes], project_dir: Path) -> Paragraph:
    runs: list[Run] = []
    for run in (_run(item, shots, project_dir) for item in data["runs"]):
        last = runs[-1] if runs else None
        plain = run.picture is None and run.field is None
        if not data["pre"] and plain and last is not None and last.text.endswith((" ", "\n")):
            run.text = run.text.lstrip(" ")
        if (last is not None and plain and last.picture is None and last.field is None
                and all(getattr(last, name) == getattr(run, name) for name in _MARKS)):
            last.text += run.text
        elif run.text or not plain:
            runs.append(run)
    for end in (0, -1):
        while not data["pre"] and runs and runs[end].picture is None and runs[end].field is None:
            runs[end].text = runs[end].text.lstrip() if end == 0 else runs[end].text.rstrip()
            if runs[end].text:
                break
            runs.pop(end)
    return Paragraph(runs, align=data["align"], indent_left=data["indent_left"], indent_right=data["indent_right"],
                     first_line=data["first_line"], space_before=data["space_before"],
                     line_height=data["line_height"], heading=data["heading"], caption=data["caption"])


def _block(data: dict[str, Any], shots: list[bytes], project_dir: Path):
    if data["kind"] == "p":
        return _paragraph(data, shots, project_dir)
    if data["kind"] == "li":
        return ListItem(_paragraph(data["paragraph"], shots, project_dir), list_id=data["list_id"],
                        level=data["level"], ordered=data["ordered"], format=data["format"], start=data["start"],
                        instance=data["instance"])
    if data["kind"] == "table":
        cells = [Cell(cell["row"], cell["column"], [_paragraph(p, shots, project_dir) for p in cell["paragraphs"]],
                      rowspan=cell["rowspan"], colspan=cell["colspan"], fill=cell["fill"], valign=cell["valign"],
                      borders={side: None if border is None else Border(border["width"], border["color"])
                               for side, border in cell["borders"].items()})
                 for cell in data["cells"]]
        margins = data["cell_margins"]
        return Table(widths=data["widths"], rows=data["rows"], cells=cells, header_rows=data["header_rows"],
                     align=data["align"], space_before=data["space_before"],
                     cell_margins=None if margins is None else tuple(margins))
    return PageBreak()


def read_document(html_url: str, project_dir: Path, keep_to: Sequence[str] = ()) -> DocumentModel:
    """The built document at *html_url* as the blocks of the model. A block the pour cut
    across pages comes back whole: its parts carry one data-block, a paragraph's runs are
    joined, without the hyphen the cut added, and a list's items go on. With *keep_to* the browser loads
    nothing but the document and what lies there (chrome.Page.keep_to)."""
    from ..chrome import chrome
    from ..pptx_export import JS_READY

    with chrome("--window-size=1400,900", "--force-device-scale-factor=3") as client:
        if keep_to:
            client.keep_to(html_url, *keep_to)
        client.navigate(html_url)
        for _ in range(100):
            if client.execute_script(JS_READY):
                break
            time.sleep(0.2)
        client.execute_script(JS_SETUP)
        read = client.execute_script(JS_READ)
        if read is None:
            raise ValueError("the artifact has no section.page")
        shots = [client.screenshot(client.execute_script(JS_SHOT, [index])) for index in range(read["shots"])]

    # The parts of a cut block follow one another, and the next part goes on from the last.
    items: list[dict[str, Any]] = []
    last = None
    for entry in read["blocks"]:
        parts = entry["items"]
        if (entry["block"] is not None and entry["block"] == last and parts and items
                and parts[0]["kind"] == "p" and items[-1]["kind"] == "p"):
            items[-1] = {**items[-1], "runs": items[-1]["runs"] + parts[0]["runs"]}
            parts = parts[1:]
        items += parts
        last = entry["block"]
    return DocumentModel(
        blocks=[_block(item, shots, project_dir) for item in items],
        page=PageSetup(**read["page"]),
        header=[_paragraph(p, shots, project_dir) for p in read["header"]],
        footer=[_paragraph(p, shots, project_dir) for p in read["footer"]],
        title=read["title"],
        lang=read["lang"],
    )
