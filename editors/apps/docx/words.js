// The words of the document open in eigenpal's editor: what the owner selected, a quote found and
// shown, and marks over what an agent changed. The blocks are numbered as the host numbers them
// (../../host/blocks-docx.mjs), over the live editor.
import { createBrowserAutomationHost } from '@docx-editor.dev/core/editor';
import { asking, atomsOf, blocksOf, objectsOf, paragraphsOf, textOf } from '../../host/blocks-docx.mjs';
import { again, place, quoted, sure, told } from '../../host/words.mjs';

const MARK_MS = 4000;
// A place is held until every font has come and it has stood still for STILL_MS: the text is laid out
// anew a second or so after its fonts came, long after the scroll.
const STILL_MS = 3000;
const HOLD_MS = 30000;
const HANDS = ['wheel', 'touchstart', 'pointerdown', 'keydown', 'beforeinput'];
const MARKS = 'html-mcp-changed';
const APART = /^[hf]/; // the refs of headers and footers
const SCROLLER = '.docx-editor__scroll-container';
const ATOM = '￼';

/** The words in *editor* (a DocxEditor, ready), read anew once *edits()* has moved; *awaited()* is
 * whether a font is still to come. */
export function wordsOf(editor, edits, awaited) {
  let model = null;
  let timer = null;
  let letGo = () => {};

  /** The document's paragraphs as words.mjs takes them, each with the editor's own id for it. */
  function read() {
    if (model?.edits === edits()) return model.paragraphs;
    const host = createBrowserAutomationHost(editor);
    const asked = asking(host);
    const listed = editor.getParagraphs();
    let next = 0;
    const paragraphs = paragraphsOf(blocksOf(asked)).map(({ ref, handle }) => {
      const text = textOf(asked, handle);
      let id = null;
      if (text) {
        id = host.highlightRangeOf({ start: { paragraph: handle, offset: 0 }, end: { paragraph: handle, offset: text.length } })?.blockId ?? null;
        const at = listed.findIndex(({ blockId }, index) => index >= next && blockId === id);
        if (at >= 0) next = at + 1;
      } else if (listed[next]?.text === '') { // an empty one has no words to ask for: the next in order
        id = listed[next].blockId;
        next += 1;
      }
      const atoms = text.includes(ATOM) ? atomsOf(objectsOf(asked, handle, text)) : undefined;
      return { ref, text, atoms, id };
    });
    model = { edits: edits(), paragraphs };
    return paragraphs;
  }

  const inBlock = (block) => read().filter(({ ref, id }) => id !== null && (ref === block || ref.startsWith(`${block}.`)));

  function mark(ranges) {
    clearTimeout(timer);
    editor.setHighlights(MARKS, ranges, { color: 'rgba(255,196,0,.35)' });
    timer = setTimeout(() => editor.clearHighlights(MARKS), MARK_MS);
  }

  /** The lines drawn now, in reading order, each {line, id, offset}: where its text starts in its
   * paragraph's. */
  function lines() {
    const lengths = new Map();
    return [...document.querySelectorAll('.docx-line')].map((line) => {
      const id = line.dataset.paragraphId;
      const offset = lengths.get(id) ?? 0;
      lengths.set(id, offset + line.textContent.length);
      return { line, id, offset };
    });
  }

  /** Scroll to a paragraph, and to the line of it that holds *offset*, *below* pixels from the view's
   * top if given. */
  function show(id, offset = 0, below = null) {
    letGo();
    editor.scrollToBlock(id, { block: 'center' });
    if (!(offset > 0) && below === null) return;
    const start = performance.now();
    let moved = start;
    let held = true;
    // The reader's own hands end it at once.
    const release = () => {
      held = false;
      for (const kind of HANDS) window.removeEventListener(kind, release, true);
    };
    for (const kind of HANDS) window.addEventListener(kind, release, { capture: true, passive: true });
    letGo = release;
    const put = () => {
      if (!held) return;
      const line = lines().findLast((one) => one.id === id && one.offset <= offset)?.line;
      const scroller = line?.closest(SCROLLER);
      const now = performance.now();
      if (scroller) {
        const [row, view] = [line.getBoundingClientRect(), scroller.getBoundingClientRect()];
        const [before, off] = [scroller.scrollTop, row.top - view.top - (below ?? view.height / 2)];
        if (Math.abs(off) >= 1) scroller.scrollTop += off;
        if (scroller.scrollTop !== before || awaited()) moved = now;
      } else {
        moved = now;
      }
      if (now - moved < STILL_MS && now - start < HOLD_MS) requestAnimationFrame(put);
      else release();
    };
    requestAnimationFrame(() => requestAnimationFrame(put));
  }

  return {
    /** The selection as {key, read}, *read* giving the fields of `selection`; null for none. */
    selection() {
      const cells = editor.getTableCellSelection();
      if (cells) {
        return { key: JSON.stringify(cells), read: () => {
          const paragraphs = read();
          const numbers = paragraphs.flatMap(({ id }, number) => (cells.cellIds.some((cell) => id?.startsWith(`${cell}.`)) ? [number] : []));
          if (!numbers.length) return null;
          // Cells side by side in reading order are words in a row; a column of several is not.
          const exact = numbers.at(-1) - numbers[0] === numbers.length - 1;
          const last = exact ? numbers.at(-1) : numbers[0];
          return said(paragraphs, { number: numbers[0], offset: 0 }, { number: last, offset: paragraphs[last].text.length }, exact);
        } };
      }
      const range = editor.getSelectionRange();
      if (!range || (range.anchor.blockId === range.head.blockId && range.anchor.offset === range.head.offset)) return null;
      return { key: JSON.stringify([range.anchor, range.head]), read: () => {
        const paragraphs = read();
        const point = ({ blockId, offset }) => ({ number: paragraphs.findIndex(({ id }) => id === blockId), offset });
        const [start, end] = [point(range.anchor), point(range.head)].sort((a, b) => a.number - b.number || a.offset - b.offset);
        if (start.number >= 0) return said(paragraphs, start, end, true);
        // A note or a text box, which read_document does not number.
        const text = editor.getParagraphText(range.anchor.blockId)?.text.replaceAll(ATOM, '') ?? '';
        return text.trim() ? { quote: text, prefix: '', suffix: '', block: null, exact: false } : null;
      } };
    },

    /** Select the words of *quote* in *block* and show them; the block alone where it lacks them. */
    find({ quote, prefix, suffix, block }) {
      const paragraphs = read();
      const found = place(paragraphs, quote, prefix, suffix, block ?? null);
      if (found === null) {
        this.view({ block });
        return;
      }
      const [first, last] = [paragraphs[found.start.number], paragraphs[found.end.number]];
      const range = { anchor: { blockId: first.id, offset: found.start.offset }, head: { blockId: last.id, offset: found.end.offset } };
      show(first.id, found.start.offset);
      // A selection in a header or footer opens it, and the next save would then write the whole file
      // anew: words there are marked instead.
      if (APART.test(first.ref) || !editor.exec({ type: 'setSelection', range }).ok) {
        mark([{ blockId: first.id, start: found.start.offset, length: (first === last ? found.end.offset : first.text.length) - found.start.offset }]);
      }
    },

    /** Scroll to *block*, to the place *offset* in its text when one is given, *top* pixels below the
     * view's top; and put the caret back, answering whether it was. */
    view({ block, offset, text, top, caret }) {
      const paragraphs = read();
      const held = caret ? paragraphs[sure(paragraphs, caret)] : null;
      let back = false;
      if (held?.id && !APART.test(held.ref)) {
        const point = { blockId: held.id, offset: caret.offset };
        back = editor.exec({ type: 'setSelection', range: { anchor: point, head: point } }).ok === true;
      }
      const own = paragraphs[again(paragraphs, block, text)];
      const first = own?.id ? own : block ? inBlock(block)[0] : undefined;
      if (first) show(first.id, (own || first.ref === block) && Number.isInteger(offset) ? offset : 0, top);
      return back;
    },

    /** Where the reader is, as the fields of `viewing`; null when no block's line is in view. */
    viewing() {
      const paragraphs = read();
      const scroller = document.querySelector(SCROLLER);
      if (!scroller) return null;
      const view = scroller.getBoundingClientRect();
      const inBody = new Map(paragraphs.filter(({ ref }) => !APART.test(ref)).map((one) => [one.id, one]));
      const { line, id, offset } = lines().find((one) => inBody.has(one.id) && one.line.getBoundingClientRect().bottom > view.top + 1) ?? {};
      const box = line?.getBoundingClientRect();
      if (!box || box.top >= view.bottom) return null;
      const head = editor.getSelectionRange()?.head;
      const held = head && inBody.get(head.blockId);
      return { block: inBody.get(id).ref, offset, text: inBody.get(id).text, top: box.top - view.top,
        caret: held ? { block: held.ref, text: held.text, offset: head.offset, ...told(paragraphs, paragraphs.indexOf(held)) } : null };
    },

    highlight({ blocks }) {
      if (!Array.isArray(blocks)) return;
      mark(blocks.flatMap(inBlock).filter(({ text }) => text).map(({ id, text }) => ({ blockId: id, start: 0, length: text.length })));
    },

    close() {
      clearTimeout(timer);
      letGo();
    },
  };
}

function said(paragraphs, start, end, exact) {
  const fields = quoted(paragraphs, start, end);
  return fields.quote.trim() ? { ...fields, exact } : null;
}
