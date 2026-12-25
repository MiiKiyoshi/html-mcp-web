// The words of the deck open in pptx-editor: what the owner selected, a quote found and shown, and
// marks over what an agent changed. Slides, shapes and paragraphs are numbered as the host numbers them
// (../../host/blocks-pptx.mjs), over the live editor.
import { notesFieldText, notesSelection } from '@pptx-editor.dev/core/editor';
import { eachShape, parseRef, shapeAt, slideCount, slideOf } from '../../host/blocks-pptx.mjs';
import { again, place, quoted, sure, told } from '../../host/words.mjs';

export const NOTES = '.pptx-notes__text';
const MARK_MS = 4000;
const COLOR = 'rgb(255,196,0)';

/** The words in *editor* (a PptxEditorInstance with a deck open), read anew once its revision has moved. */
export function wordsOf(editor) {
  let model = null;
  let marks = null;
  let timer = null;

  /** The deck's paragraphs as words.mjs takes them, each with its slide's number from 0, and with the
   * element (*id*), *paragraph* and *cell* the editor knows it by, or *notes*. */
  function read() {
    const { revision } = editor.snapshot();
    if (model?.revision === revision) return model.paragraphs;
    const pkg = editor.session.store.package;
    const paragraphs = [];
    for (let slide = 0; slide < slideCount(pkg); slide += 1) {
      const { shapes, notes } = slideOf(pkg, slide);
      const add = (ref, one, where) => paragraphs.push({ ref, slide, ...where,
        // A cell and the notes are several paragraphs in one, parted as the lines are where they are read.
        text: one.text.replace(/[\v\r]/g, '\n'), ends: [...one.text.matchAll(/\r/g)].map(({ index }) => index),
        atoms: new Map(one.held.filter(({ kind }) => kind === 'equation').map(({ start, words }) => [start, words])) });
      for (const [ref, { id, paragraphs: own, table }] of eachShape(shapes, `s${slide + 1}.sh`)) {
        own?.forEach((one, paragraph) => add(`${ref}.p${paragraph}`, one, { id, paragraph }));
        table?.cells.forEach((row, r) => row.forEach((one, c) => { if (one) add(`${ref}.r${r}.c${c}`, one, { id, cell: { row: r, column: c } }); }));
      }
      if (notes) add(`s${slide + 1}.n`, notes, { notes: true });
    }
    model = { revision, paragraphs };
    return paragraphs;
  }

  const same = (a, b) => a?.row === b?.row && a?.column === b?.column;
  /** The editor's point (of the text of element *id* on *slide*, or its *cell*) as {number, offset} among
   * *paragraphs*, or null. Another slide has elements of the same ids. */
  function placeOf(paragraphs, slide, id, cell, point) {
    const number = paragraphs.findIndex((one) => one.slide === slide && one.id === id && same(one.cell, cell) && (cell ? true : one.paragraph === point.paragraph));
    if (number < 0) return null;
    const start = cell && point.paragraph ? paragraphs[number].ends[point.paragraph - 1] + 1 : 0;
    return start + point.offset <= paragraphs[number].text.length ? { number, offset: start + point.offset } : null;
  }
  /** And back: the editor's point of *offset* in *paragraph*. */
  function pointOf({ cell, paragraph, ends }, offset) {
    if (!cell) return { paragraph, offset };
    const before = ends.filter((end) => end < offset);
    return { paragraph: before.length, offset: before.length ? offset - before.at(-1) - 1 : offset };
  }

  function show(slide) {
    if (editor.snapshot().currentSlide !== slide) editor.goToSlide(slide);
  }

  function mark(selectors) {
    clear();
    if (!selectors.length) return;
    marks = document.createElement('style');
    // A shape of the slide's SVG shows no outline, so it glows, by a measure of the drawing's own.
    const drawing = document.querySelector('.pptx-surface__slide');
    const glow = drawing ? 5 * drawing.viewBox.baseVal.width / drawing.clientWidth : 0;
    marks.textContent = `${selectors.join()} { outline: 3px solid ${COLOR}; }
      .pptx-surface__slide :is(${selectors.join()}) { filter: drop-shadow(0 0 ${glow}px ${COLOR}) drop-shadow(0 0 ${glow}px ${COLOR}); }`;
    document.head.append(marks);
    timer = setTimeout(clear, MARK_MS);
  }
  function clear() {
    clearTimeout(timer);
    marks?.remove();
    marks = null;
  }

  /** The words from *start* to *end*, or null where there are none. */
  function said(paragraphs, start, end, exact) {
    const fields = quoted(paragraphs, start, end);
    return fields.quote.trim() ? { ...fields, exact } : null;
  }
  /** The words of the paragraphs numbered *numbers*; those between them are not the owner's. */
  function whole(paragraphs, numbers) {
    if (!numbers.length) return null;
    const exact = numbers.at(-1) - numbers[0] === numbers.length - 1;
    const last = exact ? numbers.at(-1) : numbers[0];
    return said(paragraphs, { number: numbers[0], offset: 0 }, { number: last, offset: paragraphs[last].text.length }, exact);
  }

  return {
    /** The selection as {key, read}, *read* giving the fields of `selection`; null for none. */
    selection() {
      const { selection, currentSlide } = editor.snapshot();
      const field = document.activeElement?.closest(NOTES);
      if (field) {
        const range = notesSelection(field);
        if (!range || range.start === range.end) return null;
        return { key: JSON.stringify([currentSlide, range]), read: () => {
          const paragraphs = read();
          const number = paragraphs.findIndex(({ slide, notes }) => notes && slide === currentSlide);
          const text = notesFieldText(field);
          if (paragraphs[number]?.text === text) return said(paragraphs, { number, offset: range.start }, { number, offset: range.end }, true);
          return { quote: text.slice(range.start, range.end), prefix: '', suffix: '', block: `s${currentSlide + 1}`, exact: false }; // not saved yet
        } };
      }
      const key = JSON.stringify([currentSlide, selection]);
      if (selection.kind === 'text') {
        const { anchor, focus, nodeId, cell } = selection;
        if (anchor.paragraph === focus.paragraph && anchor.offset === focus.offset) return null;
        return { key, read: () => {
          const paragraphs = read();
          const ends = [anchor, focus].map((point) => placeOf(paragraphs, currentSlide, nodeId, cell, point));
          if (ends.includes(null)) return null; // a drawing's own words, which read_document does not number
          ends.sort((a, b) => a.number - b.number || a.offset - b.offset);
          return said(paragraphs, ...ends, true);
        } };
      }
      if (selection.kind === 'cells') {
        const { anchor, focus, nodeId } = selection;
        const within = (at, a, b) => at >= Math.min(a, b) && at <= Math.max(a, b);
        return { key, read: () => {
          const paragraphs = read();
          return whole(paragraphs, paragraphs.flatMap(({ slide, id, cell }, number) => (slide === currentSlide && id === nodeId && cell
            && within(cell.row, anchor.row, focus.row) && within(cell.column, anchor.column, focus.column) ? [number] : [])));
        } };
      }
      if (selection.kind !== 'shapes' || selection.nodeIds.length !== 1) return null;
      return { key, read: () => { // a box is its words, and its own ref
        const { shapes } = slideOf(editor.session.store.package, currentSlide);
        const ref = [...eachShape(shapes, `s${currentSlide + 1}.sh`)].find(([, { id }]) => id === selection.nodeIds[0])?.[0];
        const paragraphs = read();
        const words = ref && whole(paragraphs, paragraphs.flatMap((one, number) => (one.ref.startsWith(`${ref}.`) ? [number] : [])));
        return words ? { ...words, block: ref } : null;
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
      const first = paragraphs[found.start.number];
      show(first.slide);
      if (first.notes) { // to select words there would take the keyboard
        mark([NOTES]);
        return;
      }
      // The editor selects in one box at a time.
      const number = paragraphs.findLastIndex((one, at) => at >= found.start.number && at <= found.end.number && one.slide === first.slide && one.id === first.id && same(one.cell, first.cell));
      const last = paragraphs[number];
      editor.setSelection({ kind: 'text', nodeId: first.id, ...(first.cell ? { cell: first.cell } : {}),
        anchor: pointOf(first, found.start.offset), focus: pointOf(last, number === found.end.number ? found.end.offset : last.text.length) });
    },

    /** Turn to the slide of *block*, or of the only paragraph that has its *text* now, and put the caret
     * back, answering whether it was. */
    view({ block, text, caret }) {
      const paragraphs = read();
      const slide = (text ? paragraphs[again(paragraphs, block, text)]?.slide : undefined) ?? (parseRef(block ?? '')?.slide ?? 0) - 1;
      if (slide < 0 || slide >= editor.snapshot().slides.length) return false;
      show(slide);
      const held = caret ? paragraphs[sure(paragraphs, caret)] : null;
      if (held?.slide !== slide || held.notes) return false;
      const point = pointOf(held, caret.offset);
      editor.setSelection({ kind: 'text', nodeId: held.id, ...(held.cell ? { cell: held.cell } : {}), anchor: point, focus: point });
      return true;
    },

    /** Where the reader is, as the fields of `viewing`: the slide, by a paragraph that is on it alone. */
    viewing() {
      const { currentSlide, selection } = editor.snapshot();
      const paragraphs = read();
      const own = paragraphs.filter(({ slide, text }) => slide === currentSlide && text.trim());
      const known = own.find(({ text }) => paragraphs.filter((one) => one.text === text).length === 1) ?? own[0];
      const at = selection.kind === 'text' ? placeOf(paragraphs, currentSlide, selection.nodeId, selection.cell, selection.focus) : null;
      const held = at && paragraphs[at.number];
      return { block: known?.ref ?? `s${currentSlide + 1}`, offset: 0, text: known?.text ?? '', top: 0,
        caret: held ? { block: held.ref, text: held.text, offset: at.offset, ...told(paragraphs, at.number) } : null };
    },

    /** Whether the slide shown has notes: the save cannot give a slide its first ones. */
    noted: () => slideOf(editor.session.store.package, editor.snapshot().currentSlide).notes !== null,

    /** Mark the shapes named, and their slides in the list, for a few seconds. */
    highlight({ blocks }) {
      if (!Array.isArray(blocks)) return;
      const pkg = editor.session.store.package;
      mark([...new Set(blocks.map(parseRef).filter((parts) => parts && parts.slide <= slideCount(pkg)).flatMap((parts) => {
        const index = parts.slide - 1;
        const id = parts.shape && shapeAt(slideOf(pkg, index).shapes, parts.shape)?.id;
        return [`.pptx-rail__item[data-index="${index}"]`,
          ...(id ? [`.pptx-surface__slide [data-node-id="${CSS.escape(id)}"]`] : []),
          ...(parts.notes && index === editor.snapshot().currentSlide ? [NOTES] : [])];
      }))]);
    },

    close: clear,
  };
}
