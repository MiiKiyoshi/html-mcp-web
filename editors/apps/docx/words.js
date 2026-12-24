// The words of the document open in eigenpal's editor: what the owner selected, a quote found and
// shown, and marks over what an agent changed. The blocks are numbered as the host numbers them
// (../../host/blocks-docx.mjs), over the live editor.
import { createBrowserAutomationHost } from '@docx-editor.dev/core/editor';
import { asking, atomsOf, blocksOf, objectsOf, paragraphsOf, textOf } from '../../host/blocks-docx.mjs';
import { place, quoted } from '../../host/words.mjs';

const MARK_MS = 4000;
const MARKS = 'html-mcp-changed';
const ATOM = '￼';

/** The words in *editor* (a DocxEditor, ready), read anew once *edits()* has moved. */
export function wordsOf(editor, edits) {
  let model = null;
  let timer = null;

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

  /** Scroll to a paragraph, and to the line of it that holds *offset*. */
  function show(id, offset = 0) {
    editor.scrollToBlock(id, { block: 'center' });
    if (!(offset > 0)) return;
    requestAnimationFrame(() => requestAnimationFrame(() => {
      let left = offset;
      const line = [...document.querySelectorAll('.docx-line')].filter((one) => one.dataset.paragraphId === id)
        .find((one) => (left -= one.textContent.length) < 0);
      const scroller = line?.closest('.docx-editor__scroll-container');
      if (!scroller) return;
      const [row, view] = [line.getBoundingClientRect(), scroller.getBoundingClientRect()];
      scroller.scrollTop += row.top - view.top - view.height / 2;
    }));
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
      if (/^[hf]/.test(first.ref) || !editor.exec({ type: 'setSelection', range }).ok) {
        mark([{ blockId: first.id, start: found.start.offset, length: (first === last ? found.end.offset : first.text.length) - found.start.offset }]);
      }
    },

    view({ block, offset }) {
      const first = block ? inBlock(block)[0] : undefined;
      if (first) show(first.id, first.ref === block && Number.isInteger(offset) ? offset : 0);
    },

    highlight({ blocks }) {
      if (!Array.isArray(blocks)) return;
      mark(blocks.flatMap(inBlock).filter(({ text }) => text).map(({ id, text }) => ({ blockId: id, start: 0, length: text.length })));
    },

    close() { clearTimeout(timer); },
  };
}

function said(paragraphs, start, end, exact) {
  const fields = quoted(paragraphs, start, end);
  return fields.quote.trim() ? { ...fields, exact } : null;
}
