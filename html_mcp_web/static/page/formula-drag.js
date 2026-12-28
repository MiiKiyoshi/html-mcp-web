// A drag of the mouse within a formula selects the letters it went over, and one between a formula
// and the words around it takes the formula whole. KaTeX lays a formula out in inline tables whose
// cells (.vlist) lie over its letters, so the pointer meets a cell rather than a letter: left to
// the browser, a drag over the words under a brace selected nothing, and one from the words beside
// a formula into it selected a block of cells that ended wherever the cells did. So the letters are
// found by where they are drawn (formula-glyphs.js). A drag whose ends are both outside formulas is
// left to the browser, as is a touch, whose handles set the selection themselves.
//
// createFormulaDrag(doc) gives down(event) and up(event), for the document's pointerdown and
// pointerup; up sets the selection before the selection's menu reads it.

import { partBetween } from "./formula-glyphs.js";

const MOVED = 4;

export function createFormulaDrag(doc) {
  let start = null;

  const formulaAt = (x, y) => doc.elementFromPoint(x, y)?.closest(".katex") ?? null;

  // The place in the text under a point, in whichever form the browser offers.
  function caretAt(x, y) {
    if (doc.caretPositionFromPoint) {
      const position = doc.caretPositionFromPoint(x, y);
      return position === null ? null : { node: position.offsetNode, offset: position.offset };
    }
    const range = doc.caretRangeFromPoint?.(x, y);
    return range ? { node: range.startContainer, offset: range.startOffset } : null;
  }

  // An end of the drag: the formula under it, or else the place in the text.
  function end(x, y) {
    const formula = formulaAt(x, y);
    if (formula !== null) return { formula };
    const caret = caretAt(x, y);
    return caret === null ? null : { caret };
  }

  return {
    down(event) {
      start = event.button === 0 && event.pointerType !== "touch"
        ? { x: event.clientX, y: event.clientY, end: end(event.clientX, event.clientY) } : null;
    },
    up(event) {
      const from = start;
      start = null;
      if (from === null || from.end === null) return;
      if (Math.hypot(event.clientX - from.x, event.clientY - from.y) < MOVED) return;
      const to = end(event.clientX, event.clientY);
      if (to === null || (!from.end.formula && !to.formula)) return;
      let range;
      if (from.end.formula && from.end.formula === to.formula) {
        range = partBetween(to.formula, from, { x: event.clientX, y: event.clientY });
      } else {
        range = doc.createRange();
        // Which end comes first in the text: the drag may run backwards.
        const before = (point) => (point.formula
          ? { node: point.formula.parentNode, offset: Array.prototype.indexOf.call(point.formula.parentNode.childNodes, point.formula) }
          : { node: point.caret.node, offset: point.caret.offset });
        const probe = doc.createRange();
        const head = before(from.end);
        probe.setStart(head.node, head.offset);
        const tail = before(to);
        const [first, last] = probe.comparePoint(tail.node, tail.offset) >= 0 ? [from.end, to] : [to, from.end];
        if (first.formula) range.setStartBefore(first.formula);
        else range.setStart(first.caret.node, first.caret.offset);
        if (last.formula) range.setEndAfter(last.formula);
        else range.setEnd(last.caret.node, last.caret.offset);
      }
      const selection = doc.defaultView.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    },
  };
}
