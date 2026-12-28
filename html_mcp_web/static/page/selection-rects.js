// Where the words of a range in the artifact are drawn, and the whole of what a reader dragged
// over. selectionRects(range) gives the boxes on screen of the range's letters, one per line and a
// formula's in one, and of its pictures, which the comments' marks, the search's marks and the
// selection's menu are placed by; and selectionSpan(selection), the selection as one range.
// NOT_DRAWN is what holds text of a page's that is no part of it as read.

import { frameDocument, frameWindow } from "./deck-dom.js";
import { HIDDEN_COPY } from "./formula-glyphs.js";

// The whole of what the reader dragged over, as one range. A drag usually leaves one, but KaTeX
// draws a fraction or a subscript as an inline table (.vlist is a table-cell), and a drag that
// crosses those cells puts a browser that selects table cells into cell selection, which leaves
// one range per cell. Taking the outermost boundaries reads that back as the span it looked like.
export function selectionSpan(selection) {
  const Range = frameWindow().Range;
  const span = selection.getRangeAt(0).cloneRange();
  for (let index = 1; index < selection.rangeCount; index += 1) {
    const other = selection.getRangeAt(index);
    if (span.compareBoundaryPoints(Range.START_TO_START, other) > 0) {
      span.setStart(other.startContainer, other.startOffset);
    }
    if (span.compareBoundaryPoints(Range.END_TO_END, other) < 0) {
      span.setEnd(other.endContainer, other.endOffset);
    }
  }
  return span;
}

export function selectionRects(range) {
  return svgSelectionRects(range) ?? pageSelectionRects(range);
}

const PICTURE = "img, video, canvas, svg";
// What a formula draws beside its letters: the lines of fractions, roots and bars, and braces.
const STROKE = ".frac-line, .hide-tail, .stretchy, .overline-line, .underline-line";
// What a formula breaks into lines between, and its number.
const LINE = ".katex .base, .katex .tag";
export const NOT_DRAWN = `${HIDDEN_COPY}, .html-mcp-highlight-layer, .html-mcp-search-layer`;

const shows = (box) => box.width > 0 && box.height > 0;

// A range's own client rects hold the box of every element inside it, over the letters' own: a
// paragraph as wide as the page, and in a formula each of KaTeX's boxes and those of its hidden
// copy, which reaches far out of the formula. So the letters and the pictures are measured one by
// one. A formula's letters stand at many heights, and are one box for each line it breaks into.
function pageSelectionRects(range) {
  const doc = range.startContainer.ownerDocument;
  const found = [];
  const add = (boxes, base, picture = false) => {
    for (const box of boxes) {
      if (!shows(box)) continue;
      const same = base === null ? undefined : found.find((one) => one.base === base);
      if (same === undefined) {
        found.push({ base, picture, left: box.left, top: box.top, right: box.right, bottom: box.bottom });
      } else {
        same.left = Math.min(same.left, box.left);
        same.top = Math.min(same.top, box.top);
        same.right = Math.max(same.right, box.right);
        same.bottom = Math.max(same.bottom, box.bottom);
      }
    }
  };
  const inside = (element) => {
    const own = doc.createRange();
    own.selectNode(element);
    return range.compareBoundaryPoints(Range.START_TO_START, own) <= 0
      && range.compareBoundaryPoints(Range.END_TO_END, own) >= 0;
  };
  const visit = (node) => {
    if (!range.intersectsNode(node)) return;
    const element = node.nodeType === Node.TEXT_NODE ? node.parentElement : node;
    const base = element?.closest(LINE) ?? null;
    if (node.nodeType === Node.TEXT_NODE) {
      const from = node === range.startContainer ? range.startOffset : 0;
      const to = node === range.endContainer ? range.endOffset : node.nodeValue.length;
      if (from >= to || (base !== null && /^[\s\u200b]*$/.test(node.nodeValue.slice(from, to)))) return;
      const words = doc.createRange();
      words.setStart(node, from);
      words.setEnd(node, to);
      add(svgSelectionRects(words) ?? words.getClientRects(), base);
      return;
    }
    if (element.matches(NOT_DRAWN)) return;
    if (element.matches(base === null ? PICTURE : STROKE) && inside(element)) {
      add([element.getBoundingClientRect()], base, base === null);
      return;
    }
    for (const child of node.childNodes) {
      if (child.nodeType === Node.TEXT_NODE || child.nodeType === Node.ELEMENT_NODE) visit(child);
    }
  };
  visit(range.commonAncestorContainer);
  // Words set in pieces, as a bold one in a sentence, are one stretch where no more than a space is
  // between the pieces; and a formula's bases where they stand side by side, as it breaks into lines
  // between them only.
  const joined = [];
  for (const one of found) {
    const last = joined[joined.length - 1];
    const height = last === undefined ? 0 : Math.min(one.bottom - one.top, last.bottom - last.top);
    const level = height > 0 && Math.min(one.bottom, last.bottom) - Math.max(one.top, last.top) > height / 2;
    const formula = one.base?.closest(".katex");
    const beside = level && last.base?.closest(".katex") === formula
      && (formula || (!one.picture && !last.picture && Math.abs(one.left - last.right) <= height / 4));
    if (beside) {
      last.left = Math.min(last.left, one.left);
      last.top = Math.min(last.top, one.top);
      last.right = Math.max(last.right, one.right);
      last.bottom = Math.max(last.bottom, one.bottom);
    } else joined.push(one);
  }
  return joined.map(({ left, top, right, bottom }) => ({ left, top, right, bottom, width: right - left, height: bottom - top }));
}

// A Range inside an <svg> does not report the characters it holds. Selecting nine letters of a
// label gave the whole <text> element's box (218px wide where the letters were 143), and
// selecting from the middle gave an empty rect, so a highlight covered the whole label and the
// comment button sat away from what was grabbed. The element numbers its own characters and can
// place each one, which is where the letters actually are. The shapes a touch screen's long press
// and handle drag produce are wider than one text node: element containers and spans across
// tspans, and the first cut of this handled neither, so those fell back to the misplaced native
// box. A character belongs to the selection when the range intersects its node and its offset
// lies inside; the owning <text> indexes every descendant character, so one element places them
// all, line by line.
function svgSelectionRects(range) {
  let ancestor = range.commonAncestorContainer;
  if (ancestor.nodeType === Node.TEXT_NODE) ancestor = ancestor.parentElement;
  if (ancestor === null || ancestor.namespaceURI !== "http://www.w3.org/2000/svg") return null;
  const enclosing = ancestor.closest("text");
  const roots = enclosing !== null ? [enclosing]
    : Array.from(ancestor.querySelectorAll("text")).filter((text) => range.intersectsNode(text));
  if (roots.length === 0) return null;
  const rects = [];
  for (const root of roots) {
    if (typeof root.getExtentOfChar !== "function") return null;
    const unit = extentUnit(root);
    const toScreen = textMapping(root);
    if (unit === null || toScreen === null) return null;
    const walker = frameDocument().createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let base = 0;
    let band = null;
    let node;
    while ((node = walker.nextNode()) !== null) {
      const length = node.nodeValue.length;
      if (range.intersectsNode(node)) {
        const from = range.startContainer === node ? Math.min(range.startOffset, length) : 0;
        const to = range.endContainer === node ? Math.min(range.endOffset, length) : length;
        for (let index = from; index < to; index += 1) {
          let box;
          try {
            box = root.getExtentOfChar(base + index);
          } catch (error) {
            return null;
          }
          let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
          for (const [x, y] of [[box.x, box.y], [box.x + box.width, box.y],
                                [box.x, box.y + box.height], [box.x + box.width, box.y + box.height]]) {
            const [screenX, screenY] = toScreen(x * unit, y * unit);
            left = Math.min(left, screenX); right = Math.max(right, screenX);
            top = Math.min(top, screenY); bottom = Math.max(bottom, screenY);
          }
          // One rect per line: a character on a new tspan line starts a new band rather than
          // stretching the previous one down and across. Lines set tight overlap by a sliver, so
          // joining takes half the character's height, not a mere touch.
          if (band !== null
              && Math.min(bottom, band.bottom) - Math.max(top, band.top) > (bottom - top) / 2) {
            band.left = Math.min(band.left, left);
            band.right = Math.max(band.right, right);
            band.top = Math.min(band.top, top);
            band.bottom = Math.max(band.bottom, bottom);
          } else {
            band = { left, top, right, bottom };
            rects.push(band);
          }
        }
      }
      base += length;
    }
  }
  if (rects.length === 0) return null;
  return rects.map((box) => ({ ...box, width: box.right - box.left, height: box.bottom - box.top }));
}

// Where a point of a text's user space falls on screen. Two boxes of the text are right in every
// engine: its own box in user space (getBBox) and its box on screen (getBoundingClientRect). The
// screen matrix is used where it carries the one onto the other, which keeps a turned label right;
// where it does not, as in Safari, whose matrix leaves out the CSS scale the page is drawn at and
// so put the box further off the more the page was zoomed, the two boxes give the mapping
// themselves.
function textMapping(root) {
  const box = root.getBBox();
  const rect = root.getBoundingClientRect();
  const ctm = root.getScreenCTM();
  if (ctm !== null) {
    const through = (x, y) => [ctm.a * x + ctm.c * y + ctm.e, ctm.b * x + ctm.d * y + ctm.f];
    let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
    for (const [x, y] of [[box.x, box.y], [box.x + box.width, box.y],
                          [box.x, box.y + box.height], [box.x + box.width, box.y + box.height]]) {
      const [screenX, screenY] = through(x, y);
      left = Math.min(left, screenX); right = Math.max(right, screenX);
      top = Math.min(top, screenY); bottom = Math.max(bottom, screenY);
    }
    if (Math.abs(left - rect.left) < 1.5 && Math.abs(top - rect.top) < 1.5
        && Math.abs(right - rect.right) < 1.5 && Math.abs(bottom - rect.bottom) < 1.5) {
      return through;
    }
  }
  if (box.width === 0 || box.height === 0) return null;
  const scaleX = rect.width / box.width;
  const scaleY = rect.height / box.height;
  return (x, y) => [rect.left + (x - box.x) * scaleX, rect.top + (y - box.y) * scaleY];
}

// How many user-space units one unit of a character extent is: the height the extents of all the
// characters span, against the height of the text's own box. Chromium hands the extents back
// divided by the scale the page is drawn at (a label at user-space y 282 on a page scaled by 0.76
// came back at 369); the factor is 1 where they agree.
function extentUnit(root) {
  const total = root.getNumberOfChars();
  const box = root.getBBox();
  if (total === 0 || box.height === 0) return 1;
  let top = Infinity, bottom = -Infinity;
  for (let index = 0; index < total; index += 1) {
    let extent;
    try {
      extent = root.getExtentOfChar(index);
    } catch (error) {
      return null;
    }
    top = Math.min(top, extent.y);
    bottom = Math.max(bottom, extent.y + extent.height);
  }
  return bottom > top ? box.height / (bottom - top) : 1;
}
