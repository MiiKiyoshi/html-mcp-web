// The letters of a formula as KaTeX draws them. Beside the drawn formula (.katex-html) KaTeX keeps
// a hidden MathML copy with the TeX, and it lays the drawing out in inline tables (.vlist-t) whose
// rows are a fraction's two halves, a script, a limit or a line of several. Those boxes are larger
// than the letters in them and lie over one another, so only the letters say what is where.
//
// glyphsOf(formula) gives the letters in the text's order, each { node, start, end, box }, box
// being its place on screen; and partBetween(formula, from, to), the range of the letters between
// two points { x, y } on screen. A point is at the nearest letter's nearer side, as a caret is, and
// two points at one side take the letter the first is on, or else the second. What the points cut
// through is taken whole: a fraction or a script by a point outside it, and each of two lines by a
// point in the other. All of the letters are the formula itself, its hidden copy too.

export const HIDDEN_COPY = ".katex-mathml";

const BLANK = /^[\s\u200b]*$/;

export function glyphsOf(formula) {
  const doc = formula.ownerDocument;
  const walker = doc.createTreeWalker(formula.querySelector(".katex-html") ?? formula, NodeFilter.SHOW_TEXT);
  const range = doc.createRange();
  const glyphs = [];
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    let start = 0;
    for (const letter of node.nodeValue) {
      const end = start + letter.length;
      if (!BLANK.test(letter)) {
        range.setStart(node, start);
        range.setEnd(node, end);
        const box = range.getBoundingClientRect();
        if (box.width > 0 && box.height > 0) glyphs.push({ node, start, end, box });
      }
      start = end;
    }
  }
  return glyphs;
}

// The letter nearest to a point. A line is told by the height, so a point far to the side of a
// short line is on it and not on a longer one above.
const SIDEWAYS = 3;

function nearest(glyphs, { x, y }) {
  const far = ({ box }) => Math.max(box.left - x, 0, x - box.right)
    + SIDEWAYS * Math.max(box.top - y, 0, y - box.bottom)
    + Math.abs(y - (box.top + box.bottom) / 2) / 100;
  let best = 0;
  for (let index = 1; index < glyphs.length; index += 1) {
    if (far(glyphs[index]) < far(glyphs[best])) best = index;
  }
  return best;
}

// The outermost part under *shared* that holds a letter and is laid out in rows of its own; where
// *shared* is what holds such rows, the letter's row.
function partOf(node, shared) {
  if (shared.nodeType !== Node.ELEMENT_NODE) return null;
  const rows = shared.matches(".vlist");
  let part = null;
  for (let one = node.parentElement; one !== shared && one !== null; one = one.parentElement) {
    if (rows ? one.parentElement === shared : one.matches(".vlist-t")) part = one;
  }
  return part;
}

export function partBetween(formula, from, to) {
  const range = formula.ownerDocument.createRange();
  range.selectNode(formula);
  const glyphs = glyphsOf(formula);
  if (glyphs.length === 0) return range;
  const place = (point) => {
    const at = nearest(glyphs, point);
    const { left, right } = glyphs[at].box;
    return { at, on: point.x >= left && point.x <= right, caret: point.x > (left + right) / 2 ? at + 1 : at };
  };
  const [start, end] = [place(from), place(to)];
  let first = Math.min(start.caret, end.caret);
  let last = Math.max(start.caret, end.caret) - 1;
  if (last < first) first = last = start.on ? start.at : end.at;
  const letters = () => {
    range.setStart(glyphs[first].node, glyphs[first].start);
    range.setEnd(glyphs[last].node, glyphs[last].end);
  };
  letters();
  const shared = range.commonAncestorContainer;
  const [head, tail] = [first, last].map((at) => partOf(glyphs[at].node, shared));
  if (head !== null) while (first > 0 && head.contains(glyphs[first - 1].node)) first -= 1;
  if (tail !== null) while (last < glyphs.length - 1 && tail.contains(glyphs[last + 1].node)) last += 1;
  if (first === 0 && last === glyphs.length - 1) range.selectNode(formula);
  else letters();
  return range;
}
