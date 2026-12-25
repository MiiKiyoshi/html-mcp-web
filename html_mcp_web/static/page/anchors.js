// Where a comment's words are on the pages, and how a selection is written down as a comment's
// anchor. A text anchor keeps the quoted words, the text around them, the path of child positions
// to each of its ends and the digest of the document it was taken from; it is found again by its
// path while the words there are still the same, else by its words and the text around them.
//
// createAnchors takes digest(), the digest of the artifact shown, and made(), whether its page is made
// of a file that was itself made from the page comments were written on. It gives
// captureTextAnchor(range); resolveAnchor(anchor), the range of an anchor's words, or null when
// they are gone; lastKnownPlace(anchor), the element the words were in, as deep as the page still
// has it; rangeFromShown(shown), the words the server says a stretch of the source shows; and, for
// a received file's editor (native-comments.js), anchorFromQuote(words, format), the anchor of words
// chosen there, or null, and wordsOf(anchor), an anchor's words as the file has them.

import { frameDocument } from "./deck-dom.js";

export function createAnchors({ digest, made = () => false }) {

  function ignoredTextNode(node) {
    const parent = node.parentElement;
    return parent === null || Boolean(parent.closest("script, style, noscript, template, .html-mcp-highlight-layer"));
  }
  
  function textSnapshot(doc) {
    const nodes = [];
    const starts = [];
    let text = "";
    // Text from different blocks reads as one word without this: a table row came out as
    // "MetricValue". The stored prefix and suffix are cut from this text, so the
    // break lands in them too, and resolution compares anchors against this same snapshot,
    // which keeps the two sides consistent.
    const blockOf = new Map();
    const nearestBlock = (element) => {
      for (let current = element; current !== null; current = current.parentElement) {
        if (blockOf.has(current)) return blockOf.get(current);
        const display = doc.defaultView.getComputedStyle(current).display;
        if (!display.startsWith("inline") && display !== "contents") {
          for (let walk = element; walk !== current; walk = walk.parentElement) blockOf.set(walk, current);
          blockOf.set(current, current);
          return current;
        }
      }
      return null;
    };
    let previousBlock = null;
    const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode;
      if (ignoredTextNode(node)) continue;
      const block = nearestBlock(node.parentElement);
      if (previousBlock !== null && block !== previousBlock) text += "\n";
      previousBlock = block;
      starts.push(text.length);
      nodes.push(node);
      text += node.nodeValue;
    }
    return { nodes, starts, text };
  }
  
  function nodePath(node, root) {
    const path = [];
    let current = node;
    while (current !== root) {
      const parent = current.parentNode;
      if (parent === null) throw new Error("selection is outside the artifact body");
      path.push(Array.prototype.indexOf.call(parent.childNodes, current));
      current = parent;
    }
    return path.reverse();
  }
  
  function nodeAtPath(root, path) {
    let current = root;
    for (const index of path) {
      if (index < 0 || index >= current.childNodes.length) return null;
      current = current.childNodes[index];
    }
    return current;
  }
  
  function absoluteTextOffset(snapshot, container, offset) {
    const index = snapshot.nodes.indexOf(container);
    if (index < 0) throw new Error("selection boundary is not artifact text");
    return snapshot.starts[index] + offset;
  }

  function wholeCharacterBoundary(text, offset, side) {
    const previous = text.charCodeAt(offset - 1);
    const next = text.charCodeAt(offset);
    const splitsSurrogate = previous >= 0xD800 && previous <= 0xDBFF
      && next >= 0xDC00 && next <= 0xDFFF;
    return splitsSurrogate ? offset + (side === "after" ? 1 : -1) : offset;
  }

  function wholeCharacterSlice(text, start, end) {
    return text.slice(
      wholeCharacterBoundary(text, start, "after"),
      wholeCharacterBoundary(text, end, "before"),
    );
  }
  
  // A drag does not always stop inside a text node. Released on the edge between two
  // inline boxes, which a rendered formula is full of, the boundary is the element and the
  // offset counts its children: the anchor then has no text node to measure from, and the
  // comment button vanished on a selection the reader could see highlighted. The boundary
  // moves to the nearest text in the direction the reader was dragging.
  function textPoint(snapshot, container, offset, edge) {
    if (container.nodeType === Node.TEXT_NODE) {
      return {
        node: container,
        offset: wholeCharacterBoundary(
          container.nodeValue, offset, edge === "start" ? "before" : "after",
        ),
      };
    }
    const point = frameDocument().createRange();
    point.setStart(container, offset);
    let low = 0;
    let high = snapshot.nodes.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (point.comparePoint(snapshot.nodes[middle], 0) < 0) low = middle + 1;
      else high = middle;
    }
    if (edge === "start") {
      const node = snapshot.nodes[low] ?? snapshot.nodes[snapshot.nodes.length - 1];
      if (node === undefined) throw new Error("selection boundary is not artifact text");
      return { node, offset: node === snapshot.nodes[low] ? 0 : node.nodeValue.length };
    }
    const node = snapshot.nodes[low - 1] ?? snapshot.nodes[0];
    if (node === undefined) throw new Error("selection boundary is not artifact text");
    return { node, offset: node === snapshot.nodes[0] && low === 0 ? 0 : node.nodeValue.length };
  }

  function captureTextAnchor(range) {
    const doc = frameDocument();
    const snapshot = textSnapshot(doc);
    const start = textPoint(snapshot, range.startContainer, range.startOffset, "start");
    const end = textPoint(snapshot, range.endContainer, range.endOffset, "end");
    const measured = doc.createRange();
    measured.setStart(start.node, start.offset);
    measured.setEnd(end.node, end.offset);
    const quote = measured.toString();
    if (!quote.trim()) throw new Error("Select artifact text before commenting")
    const startOffset = absoluteTextOffset(snapshot, start.node, start.offset);
    const endOffset = absoluteTextOffset(snapshot, end.node, end.offset);
    return {
      kind: "text",
      quote,
      prefix: wholeCharacterSlice(snapshot.text, Math.max(0, startOffset - 120), startOffset),
      suffix: wholeCharacterSlice(snapshot.text, endOffset, endOffset + 120),
      start: { path: nodePath(start.node, doc.body), offset: start.offset },
      end: { path: nodePath(end.node, doc.body), offset: end.offset },
      artifact_digest: digest(),
    };
  }
  
  
  function normalizeWithMap(text) {
    let normalized = "";
    const map = [];
    let pendingSpace = false;
    let pendingIndex = -1;
    for (let index = 0; index < text.length; index += 1) {
      const character = text[index];
      if (/\s/u.test(character)) {
        if (normalized.length > 0) {
          pendingSpace = true;
          pendingIndex = index;
        }
        continue;
      }
      if (pendingSpace) {
        normalized += " ";
        map.push(pendingIndex);
        pendingSpace = false;
      }
      normalized += character;
      map.push(index);
    }
    return { normalized, map };
  }
  
  function allOccurrences(text, needle) {
    const result = [];
    let position = 0;
    while (position <= text.length - needle.length) {
      const found = text.indexOf(needle, position);
      if (found < 0) break;
      result.push(found);
      position = found + 1;
    }
    return result;
  }
  
  function boundaryAt(snapshot, absolute, endBoundary) {
    for (let index = 0; index < snapshot.nodes.length; index += 1) {
      const start = snapshot.starts[index];
      const length = snapshot.nodes[index].nodeValue.length;
      const limit = start + length;
      if (absolute < limit || (absolute === limit && endBoundary)) {
        return { node: snapshot.nodes[index], offset: Math.max(0, Math.min(length, absolute - start)) };
      }
    }
    const node = snapshot.nodes[snapshot.nodes.length - 1];
    return node === undefined ? null : { node, offset: node.nodeValue.length };
  }
  
  function rangeFromAbsolute(doc, snapshot, start, end) {
    const first = boundaryAt(snapshot, start, false);
    const last = boundaryAt(snapshot, end, true);
    if (first === null || last === null) return null;
    const range = doc.createRange();
    range.setStart(first.node, first.offset);
    range.setEnd(last.node, last.offset);
    return range;
  }
  
  function rangeFromPath(anchor) {
    const doc = frameDocument();
    const start = nodeAtPath(doc.body, anchor.start.path);
    const end = nodeAtPath(doc.body, anchor.end.path);
    if (start === null || end === null) return null;
    try {
      const range = doc.createRange();
      range.setStart(start, anchor.start.offset);
      range.setEnd(end, anchor.end.offset);
      return normalizeWithMap(range.toString()).normalized === normalizeWithMap(anchor.quote).normalized ? range : null;
    } catch (error) {
      return null;
    }
  }
  
  function rangeFromQuote(anchor) {
    const doc = frameDocument();
    const snapshot = textSnapshot(doc);
    const documentText = normalizeWithMap(snapshot.text);
    const quote = normalizeWithMap(anchor.quote).normalized;
    if (!quote) return null;
    const prefix = normalizeWithMap(anchor.prefix).normalized;
    const suffix = normalizeWithMap(anchor.suffix).normalized;
    const occurrences = allOccurrences(documentText.normalized, quote);
    if (occurrences.length === 0) return null;
    // Normalizing drops the space at either end of the stored context, and a selection
    // that starts or ends between words has one there: the document is read past that
    // space the same way, or the context sits one character off and never matches.
    const candidates = occurrences.map((start) => {
      const before = documentText.normalized.slice(0, start).trimEnd().slice(-prefix.length || documentText.normalized.length);
      const after = documentText.normalized.slice(start + quote.length).trimStart().slice(0, suffix.length);
      return {
        start,
        score: Number(prefix.length > 0 && before === prefix) + Number(suffix.length > 0 && after === suffix),
      };
    });
    const bestScore = Math.max(...candidates.map((candidate) => candidate.score));
    const best = candidates.filter((candidate) => candidate.score === bestScore);
    if (best.length !== 1) return null;
    // The original context is the evidence that this is the same spot. When context was
    // stored but no side matches, the quoted text is gone; a same-string match elsewhere
    // must not adopt the comment. It stays unattached and the card shows it as stale.
    if ((prefix.length > 0 || suffix.length > 0) && bestScore === 0) return null;
    const normalizedStart = best[0].start;
    const normalizedEnd = normalizedStart + quote.length - 1;
    const rawStart = documentText.map[normalizedStart];
    const rawEnd = documentText.map[normalizedEnd] + 1;
    return rangeFromAbsolute(doc, snapshot, rawStart, rawEnd);
  }
  
  // The pages' text without spacing, of the text nodes *kept* leaves, and where each character
  // stands in the snapshot.
  function squeezed(snapshot, kept) {
    const raw = [];
    let text = "";
    snapshot.nodes.forEach((node, index) => {
      if (!kept(node.parentElement)) return;
      for (let offset = 0; offset < node.nodeValue.length; offset += 1) {
        if (/\s/.test(node.nodeValue[offset])) continue;
        raw.push(snapshot.starts[index] + offset);
        text += node.nodeValue[offset];
      }
    });
    return { raw, text };
  }

  // How much of *text* around the *length* characters at *at* is the end of *before* and the start
  // of *after*, in characters.
  function around(text, at, length, before, after) {
    let matched = 0;
    while (matched < before.length && at - matched - 1 >= 0
      && text[at - matched - 1] === before[before.length - matched - 1]) matched += 1;
    let ahead = 0;
    while (ahead < after.length && at + length + ahead < text.length
      && text[at + length + ahead] === after[ahead]) ahead += 1;
    return matched + ahead;
  }

  // How many characters next to the words say that they are the ones chosen, and how many of their own
  // when they stand once (rangeFromPageBefore).
  const MADE_CONTEXT = 8;
  const MADE_ALONE = 16;

  // The words a received file's editor names are the file's: without the list numbers the page
  // writes, and without the header and footer each page repeats between the lines of the body.
  const FURNITURE = ".page-header, .page-footer";
  const fileText = (furniture) => (parent) => !parent.closest("[data-label]")
    && (parent.closest(FURNITURE) !== null) === furniture;

  // The cell of a received table a block's *ref* such as t5.r2.c1.p0 names, and the paragraph in it, or
  // nulls. Its column is Hangul's own; in Word (*format* "docx") it is the place among the row's cells,
  // where a cell merged into the one above it, which the page leaves out, counts too.
  function cellOf(doc, ref, format) {
    const [, number, row, wanted, paragraph] = (/^t(\d+)\.r(\d+)\.c(\d+)\.p(\d+)$/.exec(ref) ?? []).map(Number);
    const rows = doc.querySelector(`table[data-block="${number}"]`)?.rows ?? [];
    const above = [];
    for (let at = 0; at <= row && at < rows.length; at += 1) {
      const cells = [...rows[at].cells];
      for (let column = 0, place = 0; ; place += 1) {
        let one = above[column];
        if (!(one?.until > at)) {
          const cell = cells.shift();
          if (cell === undefined) break;
          one = above[column] = { until: at + cell.rowSpan, width: cell.colSpan };
          // The room Word leaves before a row's first cell is none.
          if (cell.dataset.src === undefined) place -= 1;
          else if (at === row && (format === "docx" ? place : column) === wanted) {
            const own = [...cell.querySelectorAll("p")].filter((one) => one.closest("td") === cell);
            return { cell, line: own[paragraph] ?? null };
          }
        }
        column += one.width;
      }
    }
    return { cell: null, line: null };
  }

  // What a deck's page has of the slide a block's *ref* such as s5.sh1.p0 is on, or of its notes (s5.n), which
  // stand under it; null for another ref.
  function slideOf(doc, ref) {
    const [, number, notes] = /^s(\d+)(\.n)?/.exec(ref) ?? [];
    const slide = number === undefined ? null : doc.querySelector(`[data-slide="${number}"]`);
    return slide !== null && notes ? slide.nextElementSibling : slide;
  }

  // Words chosen in a received file's editor: *quote* between *prefix* and *suffix*, starting in
  // the block *block* (b3, or t5.r2.c1.p0 in a table; h0.p0 and f0.p0 are a header's and a
  // footer's; of a deck's s5.sh1.p0 only that slide is looked in). Where they stand more than once, their own cell is looked in first, then the text
  // around them tells, then the block nearest; where two places are left, they are not told apart.
  // The page draws a checkbox or a field's hint where the editor has a character: of such words,
  // as many from the first on as their own block shows. The anchor keeps the block. Where the editor
  // cannot name the words (*exact* false), or the page has none of them or cannot tell which, it is on
  // the block (in a table the cell) as a whole, quotes how that starts, and says so by `exact`.
  function anchorFromQuote({ quote, prefix, suffix, block, exact }, format) {
    const plain = (words) => (words ?? "").replace(/[\s\ufffc]+/gu, "");
    const wanted = plain(quote);
    if (!wanted) return null;
    const [before, after] = [plain(prefix), plain(suffix)];
    const doc = frameDocument();
    const snapshot = textSnapshot(doc);
    const deck = slideOf(doc, block ?? "");
    const own = fileText(/^[hf]/.test(block ?? ""));
    const kept = deck === null ? own : (parent) => own(parent) && deck.contains(parent);
    const number = Number(/^[bt](\d+)/.exec(block ?? "")?.[1] ?? NaN);
    const known = deck !== null || !Number.isNaN(number);
    const { cell, line } = cellOf(doc, block ?? "", format);
    const within = (parent, part) => deck !== null || (part?.contains(parent) ?? parent.closest(`[data-block="${number}"]`) !== null);
    const best = ({ raw, text }, words) => {
      const found = allOccurrences(text, words).map((at) => {
        const range = rangeFromAbsolute(doc, snapshot, raw[at], raw[at + words.length - 1] + 1);
        const parent = range.startContainer.parentElement;
        const own = parent.closest("[data-block]")?.dataset.block;
        return { range, score: around(text, at, words.length, before, after),
          inside: Number(cell?.contains(parent) ?? false) + Number(line?.contains(parent) ?? false),
          far: Number.isNaN(number) || own === undefined ? 0 : Math.abs(own - number) };
      });
      // A cell with nothing of the text around the words, which others have, is not the one meant.
      const some = found.some((one) => one.score > 0);
      const rank = (one) => (some && one.score === 0 ? 0 : one.inside);
      const order = (a, b) => rank(b) - rank(a) || b.score - a.score || a.far - b.far;
      const [first, second] = found.sort(order);
      // Of a header's words, which each page repeats, any will do.
      return second !== undefined && known && order(first, second) === 0 ? undefined : first?.range;
    };
    let range = best(squeezed(snapshot, kept), wanted);
    if (range === undefined && known) {
      const near = squeezed(snapshot, (parent) => kept(parent) && within(parent, cell));
      for (let length = wanted.length - 1; length > 1 && range === undefined; length -= 1) {
        range = best(near, wanted.slice(0, length));
      }
    }
    let whole = exact === false;
    if (range === undefined && known) {
      const { raw } = squeezed(snapshot, (parent) => kept(parent) && within(parent, line ?? cell));
      if (raw.length > 0) range = rangeFromAbsolute(doc, snapshot, raw[0], raw[Math.min(raw.length, 80) - 1] + 1);
      whole = true;
    }
    if (range === undefined) return null;
    return { ...captureTextAnchor(range), ...(block ? { block } : {}), ...(whole ? { exact: false } : {}) };
  }

  // The words are read off the page while it has them, with all of the text around them: a form's
  // like lines are told apart by what stands far off.
  function wordsOf(anchor) {
    const range = resolveAnchor(anchor);
    const { quote, prefix, suffix } = anchor;
    if (range === null) return { quote, prefix, suffix };
    const snapshot = textSnapshot(frameDocument());
    const { raw, text } = squeezed(snapshot, fileText(range.startContainer.parentElement.closest(FURNITURE) !== null));
    const after = (at) => (at < 0 ? raw.length : at);
    const first = absoluteTextOffset(snapshot, range.startContainer, range.startOffset);
    const last = absoluteTextOffset(snapshot, range.endContainer, range.endOffset);
    const start = after(raw.findIndex((at) => at >= first));
    const end = after(raw.findIndex((at) => at >= last));
    return { quote: text.slice(start, end) || quote, prefix: text.slice(0, start), suffix: text.slice(end) };
  }

  // The words a stretch of the source shows, found on the pages without spacing, as the
  // server gives them. The words around them pick among repeats. Words the page shows
  // another way, such as math the source writes as TeX, give the place the words before
  // them end, or else the place the words after them begin.
  function rangeFromShown(shown) {
    const doc = frameDocument();
    if (doc === null || doc.body === null) return null;
    const snapshot = textSnapshot(doc);
    // A formula is read as the source writes it, by the TeX in its annotation alone: the
    // glyphs KaTeX draws for it would stand between the words around it and their match.
    const { raw, text } = squeezed(snapshot, (parent) => !parent?.closest(".katex")
      || Boolean(parent.closest('annotation[encoding="application/x-tex"]')));
    const score = (at, length) => around(text, at, length, shown.before, shown.after);
    const best = (wanted) => {
      if (!wanted) return null;
      const found = allOccurrences(text, wanted);
      if (found.length === 0) return null;
      return found.reduce((top, at) => (score(at, wanted.length) > score(top, wanted.length) ? at : top));
    };
    const at = best(shown.quote);
    if (at !== null) {
      // TeX found in a formula's hidden annotation stands for the formula as drawn.
      const range = rangeFromAbsolute(doc, snapshot, raw[at], raw[at + shown.quote.length - 1] + 1);
      const formula = (node) => (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement)?.closest(".katex");
      const first = formula(range.startContainer);
      const last = formula(range.endContainer);
      if (first) range.setStartBefore(first);
      if (last) range.setEndAfter(last);
      return range;
    }
    const lead = shown.before.slice(-24);
    const before = best(lead);
    if (before !== null) {
      const end = raw[before + lead.length - 1] + 1;
      return rangeFromAbsolute(doc, snapshot, end, end);
    }
    const trail = shown.after.slice(0, 24);
    const after = best(trail);
    return after === null ? null : rangeFromAbsolute(doc, snapshot, raw[after], raw[after]);
  }

  // Words chosen on the HTML page a file was made from, on the page made of that file: it writes a
  // list's numbers and a header where the other had none, so the text around the words is compared
  // without them, and only as far as it goes on being the same. Two places alike are not told apart, and
  // words long enough to be told by themselves need nothing of it when they stand once.
  function rangeFromPageBefore(anchor) {
    const doc = frameDocument();
    const snapshot = textSnapshot(doc);
    const plain = (words) => words.replace(/\s+/gu, "");
    const quote = plain(anchor.quote);
    if (!quote) return null;
    const [before, after] = [plain(anchor.prefix), plain(anchor.suffix)];
    const { raw, text } = squeezed(snapshot, fileText(false));
    const [first, second] = allOccurrences(text, quote)
      .map((at) => ({ at, score: around(text, at, quote.length, before, after) }))
      .sort((a, b) => b.score - a.score);
    if (first === undefined || first.score === second?.score) return null;
    if (first.score < MADE_CONTEXT && (second !== undefined || quote.length < MADE_ALONE)) return null;
    return rangeFromAbsolute(doc, snapshot, raw[first.at], raw[first.at + quote.length - 1] + 1);
  }

  function resolveAnchor(anchor) {
    return rangeFromPath(anchor) ?? rangeFromQuote(anchor)
      ?? (made() && anchor.block === undefined ? rangeFromPageBefore(anchor) : null);
  }

  // Where the reader was pointing when they wrote a comment whose text has since gone.
  // The stored path is walked as deep as the page still allows, so a rewritten sentence
  // gives back the paragraph and a rewritten paragraph the block around it; a page that
  // is gone altogether gives back nothing, since a place off the pages is no place. The page made of
  // a file has other elements at the paths of the page before it, so there the words alone tell.
  function lastKnownPlace(anchor) {
    if (made() && anchor.block === undefined) return null;
    const doc = frameDocument();
    if (doc === null || doc.body === null) return null;
    for (let depth = anchor.start.path.length; depth > 0; depth--) {
      const node = nodeAtPath(doc.body, anchor.start.path.slice(0, depth));
      if (node === null) continue;
      const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
      if (element !== null && element.closest("section.page") !== null) return element;
    }
    return null;
  }

  return { captureTextAnchor, resolveAnchor, lastKnownPlace, rangeFromShown, anchorFromQuote, wordsOf };
}
