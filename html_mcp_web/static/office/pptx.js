// The words of the deck open in ONLYOFFICE: what the owner selected, a quote found and shown, and
// marks over what an agent changed. Slides, shapes and paragraphs are numbered as the agent's host
// numbers them (editors/host/blocks-pptx.mjs), over the editor's own deck.
import { marker } from './marks.js';
import { offsetOf, placeOf, textOf } from './text.js';
import { again, place, quoted, sure, told } from './words.js';

const [PARAGRAPH, TABLE] = [1, 2];
const MERGED = 2; // a cell below the first of a merge
// The editor numbers what it read anew, by chance, and what it makes for a slide without notes 2, 3, 4.
const MADE = 1000;

const elementsOf = (content) => content.Content.filter((one) => one.GetType() === PARAGRAPH);
const tableOf = (shape) => (shape.graphicObject?.GetType?.() === TABLE ? shape.graphicObject : null);

/** Every shape of *shapes* with its place in the drawing, groups before what they hold. */
function* eachShape(shapes, prefix) {
  for (const [index, shape] of shapes.entries()) {
    yield [`${prefix}${index}`, shape];
    // A SmartArt drawing is one, with none of its words numbered.
    if (shape.spTree && !shape.isSmartArtObject?.()) yield* eachShape(shape.spTree, `${prefix}${index}.`);
  }
}

const noted = (slide) => slide?.notes?.cSld.spTree.some((shape) => Number(shape.nvSpPr?.cNvPr.id) > MADE) === true;
const notesOf = (slide) => (noted(slide) ? slide.notes.getBodyShape?.()?.getDocContent?.() ?? null : null);

/** The deck's paragraphs as words.js takes them, each with its slide's number from 0, its *shape*, and the
 * editor's own paragraphs in it, *parts* [{own, start}]: a cell and the notes are several in one. */
export function* paragraphsOf(logic) {
  const one = (ref, slide, shape, owns) => {
    let text = '';
    const atoms = new Map();
    const parts = owns.map((own, index) => {
      if (index) text += '\n';
      const start = text.length;
      const read = textOf(own);
      for (const [at, words] of read.atoms) atoms.set(start + at, words);
      text += read.text.replaceAll('\v', '\n');
      return { own, start };
    });
    return { ref, slide, shape, parts, text, atoms };
  };
  for (const [slide, page] of logic.Slides.entries()) {
    for (const [ref, shape] of eachShape(page.cSld.spTree, `s${slide + 1}.sh`)) {
      const table = tableOf(shape);
      if (table) {
        for (const [r, row] of table.Content.entries()) {
          let c = 0;
          for (const cell of row.Content) {
            if (cell.GetVMerge() !== MERGED) yield one(`${ref}.r${r}.c${c}`, slide, shape, elementsOf(cell.Content));
            c += cell.GetGridSpan();
          }
        }
      } else if (!shape.spTree) {
        const content = shape.getDocContent?.();
        if (content) for (const [p, own] of elementsOf(content).entries()) yield one(`${ref}.p${p}`, slide, shape, [own]);
      }
    }
    const notes = notesOf(page);
    if (notes) yield { ...one(`s${slide + 1}.n`, slide, null, elementsOf(notes)), notes: true };
  }
}

export function pptxWords({ win, api, logic, version }) {
  const control = api.WordControl;
  const marks = marker(win);
  const listMarks = marker(win, 'id_thumbnails');
  const notesMarks = marker(win, 'id_notes');
  let model = null;

  function read() {
    const now = version();
    if (model?.version !== now) model = { version: now, paragraphs: [...paragraphsOf(logic)] };
    return model.paragraphs;
  }

  const partAt = ({ parts }, offset) => parts.findLast(({ start }) => start <= offset) ?? parts[0];
  /** The offset in *paragraph* of a place in one of its parts. */
  const offsetIn = ({ parts }, own, at) => parts.find((part) => part.own === own).start + offsetOf(own, at);

  function show(slide) {
    if (logic.CurPage !== slide) control.GoToPage(slide);
  }

  /** The caret at *offset* of a paragraph, or the words from there to *offset* of another in the same box. */
  function select(first, start, last = null, end = 0) {
    const put = (paragraph, offset) => {
      const { own, start: from } = partAt(paragraph, offset);
      logic.RemoveSelection();
      own.Set_ParaContentPos(placeOf(own, offset - from), true, -1, -1);
      own.Document_SetThisElementCurrent(false);
      return [own.Parent, own.Parent.GetContentPosition(false)];
    };
    const [content, from] = put(first, start);
    if (last !== null) {
      const [other, to] = put(last, end);
      if (other === content) { // SetSelectionByContentPositions, which takes a cell's text for a Word document's
        content.RemoveSelection();
        Object.assign(content.Selection, { Use: true, Start: false, Flag: 0 });
        content.SetContentSelection(from, to, 0, 0, 0);
      }
    }
    logic.Document_UpdateSelectionState();
    logic.Document_UpdateInterfaceState();
  }

  /** What is selected on the slide shown: the numbers of the paragraphs, with where each begins and ends. */
  function chosen(paragraphs) {
    const target = logic.Get_TargetDocContent?.();
    if (!target && !cellsChosen()) return [];
    return paragraphs.flatMap((one, number) => {
      if (one.slide !== logic.CurPage) return [];
      const own = one.parts.filter((part) => part.own.IsSelectionUse() && !part.own.IsSelectionEmpty()).map((part) => part.own);
      if (!own.length) return [];
      const edges = [own[0], own.at(-1)].flatMap((part) => [true, false].map((start) => offsetIn(one, part, part.Get_ParaContentPos(true, start))));
      return [{ number, start: Math.min(...edges), end: Math.max(...edges) }];
    });
  }
  const cellsChosen = () => logic.GetCurrentController()?.selection?.textSelection?.graphicObject?.IsCellSelection?.() === true;

  function said(paragraphs, start, end, exact) {
    const fields = quoted(paragraphs, start, end);
    return fields.quote.trim() ? { ...fields, exact } : null;
  }

  /** The words of paragraphs from the first of *found* to its last; those between them are not the owner's. */
  function whole(paragraphs, found) {
    if (!found.length) return null;
    const exact = found.at(-1).number - found[0].number === found.length - 1;
    const last = exact ? found.at(-1) : found[0];
    return said(paragraphs, { number: found[0].number, offset: found[0].start }, { number: last.number, offset: last.end }, exact);
  }

  /** The box around a shape of the slide shown, on the window's screen. */
  function boxOf({ transform, extX, extY }) {
    const sdk = win.document.getElementById('editor_sdk').getBoundingClientRect();
    const corners = [[0, 0], [extX, 0], [0, extY], [extX, extY]].map(([x, y]) => logic.DrawingDocument.ConvertCoordsToCursorWR(
      transform.TransformPointX(x, y), transform.TransformPointY(x, y), logic.CurPage));
    const [left, top] = ['X', 'Y'].map((axis) => Math.min(...corners.map((one) => one[axis])));
    return { left: sdk.left + left, top: sdk.top + top, width: Math.max(...corners.map(({ X }) => X)) - left,
      height: Math.max(...corners.map(({ Y }) => Y)) - top };
  }

  const boxOfElement = (id) => {
    const { left, top, width, height } = win.document.getElementById(id).getBoundingClientRect();
    return [{ left, top, width, height }];
  };

  /** The box for notes, only where the slide has them: the server cannot give a slide its first ones. */
  let notesShown = null;
  function lookAtNotes() {
    const now = noted(logic.Slides[logic.CurPage]);
    if (now === notesShown) return;
    notesShown = now;
    control.setNotesEnable(now);
  }

  return {
    tracking: () => false,
    number() {},

    /** The selection as {key, read}, *read* giving the fields of `selection`; null for none. */
    selection() {
      const paragraphs = read();
      const found = chosen(paragraphs);
      if (found.length) return { key: JSON.stringify([logic.CurPage, found]), read: () => whole(paragraphs, found) };
      if (logic.Get_TargetDocContent?.() || logic.IsFocusOnNotes()) return null;
      const shapes = logic.GetCurrentController()?.getSelectedArray() ?? [];
      if (shapes.length !== 1) return null;
      const ref = [...eachShape(logic.Slides[logic.CurPage]?.cSld.spTree ?? [], `s${logic.CurPage + 1}.sh`)].find(([, one]) => one === shapes[0])?.[0];
      if (!ref) return null;
      return { key: ref, read: () => { // a box is its words, and its own ref
        const words = whole(paragraphs, paragraphs.flatMap((one, number) => (one.ref.startsWith(`${ref}.`) ? [{ number, start: 0, end: one.text.length }] : [])));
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
        notesMarks.mark(() => boxOfElement('id_notes'));
        return;
      }
      // The editor selects in one box at a time.
      const number = paragraphs.findLastIndex((one, at) => at >= found.start.number && at <= found.end.number && one.shape === first.shape
        && (one === first || !tableOf(first.shape)));
      const last = paragraphs[number];
      select(first, found.start.offset, last, number === found.end.number ? found.end.offset : last.text.length);
    },

    /** Turn to the slide of *block*, or of the only paragraph that has its *text* now, and put the caret
     * back, answering whether it was. */
    view({ block, text, caret }) {
      const paragraphs = read();
      const slide = (text ? paragraphs[again(paragraphs, block, text)]?.slide : undefined) ?? Number(/^s(\d+)/.exec(block ?? '')?.[1] ?? 0) - 1;
      if (slide < 0 || slide >= logic.Slides.length) return false;
      show(slide);
      const held = caret ? paragraphs[sure(paragraphs, caret)] : null;
      if (held?.slide !== slide || held.notes) return false;
      select(held, caret.offset);
      return true;
    },

    /** Where the reader is, as the fields of `viewing`: the slide, by a paragraph that is on it alone. */
    viewing() {
      const slide = logic.CurPage;
      const paragraphs = read();
      const own = paragraphs.filter((one) => one.slide === slide && one.text.trim());
      const known = own.find(({ text }) => paragraphs.filter((one) => one.text === text).length === 1) ?? own[0];
      const at = logic.Get_TargetDocContent?.()?.GetCurrentParagraph?.();
      const number = at ? paragraphs.findIndex(({ parts }) => parts.some((part) => part.own === at)) : -1;
      const held = paragraphs[number];
      return { block: known?.ref ?? `s${slide + 1}`, offset: 0, text: known?.text ?? '', top: 0,
        caret: held ? { block: held.ref, text: held.text, offset: offsetIn(held, at, at.Get_ParaContentPos(at.IsSelectionUse(), false)),
          ...told(paragraphs, number) } : null };
    },

    placeKey() {
      lookAtNotes();
      return logic.CurPage;
    },

    /** Mark the shapes named, and their slides in the list, for a few seconds. */
    highlight({ blocks }) {
      if (!Array.isArray(blocks)) return;
      const named = blocks.map((block) => /^s(\d+)(?:\.(n)|\.sh(\d+(?:\.\d+)*))?/.exec(block)).filter(Boolean);
      const shapes = named.flatMap(([, slide, , ref]) => {
        const found = ref && [...eachShape(logic.Slides[slide - 1]?.cSld.spTree ?? [], '')].find(([at]) => at === ref);
        return found ? [{ slide: slide - 1, shape: found[1] }] : [];
      });
      marks.mark(() => shapes.filter(({ slide }) => slide === logic.CurPage).map(({ shape }) => boxOf(shape)));
      const listed = new Set(named.map(([, slide]) => slide - 1));
      listMarks.mark(() => {
        const [{ left, top }] = boxOfElement('id_thumbnails');
        const ratio = win.AscCommon.AscBrowser.retinaPixelRatio;
        return control.Thumbnails.m_arrPages.filter((_, slide) => listed.has(slide)).map((one) => ({ left: left + one.left / ratio, top: top + one.top / ratio,
          width: (one.right - one.left) / ratio, height: (one.bottom - one.top) / ratio }));
      });
      if (named.some(([, slide, notes]) => notes && slide - 1 === logic.CurPage)) notesMarks.mark(() => boxOfElement('id_notes'));
    },
  };
}
