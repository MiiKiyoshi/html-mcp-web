// The words of the Word file open in ONLYOFFICE: what the owner selected, a quote found and shown,
// and marks over what an agent changed. The blocks are numbered as the agent's host numbers them
// (editors/host/blocks-docx.mjs), over the editor's own document.
import { marker } from './marks.js';
import { again, place, quoted, sure, told } from './words.js';

const ATOM = '￼';
const APART = /^[hf]/; // the refs of headers and footers
// What a run holds, by the editor's numbers for it: characters, and what is written as one here.
const TEXT = 1;
const SPACE = 2;
const END = 4;
const BREAK = 16;
const TAB = 21;
const FIELD = 69;
const CODE = 70;
const PAGE_BREAK = 2;
const [RUN, MATH] = [39, 38];
const [PARAGRAPH, TABLE] = [1, 2];
const [BEGIN, SEPARATE] = [0, 1];
// A place is held until it has stood still for STILL_MS: the pages are laid out one after another.
const STILL_MS = 700;
const HOLD_MS = 30000;
const HANDS = ['wheel', 'touchstart', 'pointerdown', 'keydown', 'beforeinput'];
// The paragraphs' own numbers, which the editor gives a new one only as it writes the file, from 1 on
// and not the same each time.
const FIRST_NUMBER = 0x20000000;

/** The text of *paragraph*, the words of its fields (*atoms*, by offset), and with *placed* where each
 * character stands (*at*), as the way to it through what holds it. */
export function textOf(paragraph, placed = false) {
  let text = '';
  const [at, atoms, fields] = [[], new Map(), []];
  let held = []; // what an open field shows
  let begun = null;
  const add = (char, way) => {
    if (fields.length) {
      if (fields.every((field) => field.shows)) held.push([char, way]);
      return;
    }
    text += char;
    if (placed) for (let unit = 0; unit < char.length; unit += 1) at.push(way);
  };
  const field = (item, way) => {
    if (item.CharType === BEGIN) {
      if (!fields.length) [held, begun] = [[], way];
      fields.push({ shows: false });
    } else if (fields.length && item.CharType === SEPARATE) {
      fields.at(-1).shows = true;
    } else if (fields.length) {
      fields.pop();
      if (fields.length) return;
      const words = held.map(([char]) => char).join('');
      if (words) atoms.set(text.length, words);
      add(ATOM, begun);
    }
  };
  const walk = (holder, way) => holder.Content.forEach((item, index) => {
    const here = placed ? [...way, index] : way;
    if (holder.Type !== RUN) {
      if (item.Type === MATH) add(ATOM, here);
      // Marks of comments, bookmarks and moves hold nothing.
      else if (item.Content?.forEach) {
        if (!item.IsPlaceHolder?.()) walk(item, here);
      }
    } else if (item.Type === TEXT) add(String.fromCodePoint(item.Value), here);
    else if (item.Type === SPACE) add(' ', here);
    else if (item.Type === TAB) add('\t', here);
    else if (item.Type === BREAK) add(item.BreakType === PAGE_BREAK ? '\f' : '\v', here);
    else if (item.Type === FIELD) field(item, here);
    else if (item.Type !== END && item.Type !== CODE) add(ATOM, here);
  });
  walk(paragraph, []);
  // A field that goes on in the next paragraph, such as a table of contents, is its words.
  if (fields.length) {
    fields.length = 0;
    for (const [char, way] of held) add(char, way);
  }
  return { text, atoms, at };
}

/** The paragraphs of the document with their refs, headers first and footers last. */
export function* paragraphsOf(logic) {
  function* inside(content) {
    for (const item of content.Content) {
      const kind = item.GetType();
      if (kind === PARAGRAPH) yield item;
      else if (kind === TABLE) for (const row of item.Content) for (const cell of row.Content) yield* inside(cell.Content);
      else if (item.Content?.Content) yield* inside(item.Content);
    }
  }
  function* top(content) {
    for (const item of content.Content) {
      if (item.GetType() === PARAGRAPH || item.GetType() === TABLE) yield item;
      else if (item.Content?.Content) yield* top(item.Content);
    }
  }
  const lines = { h: [], f: [] };
  const seen = new Set();
  logic.SectionsInfo.Elements.forEach(({ SectPr: section }, number) => {
    for (const [kind, name] of [['h', 'Header'], ['f', 'Footer']]) {
      let count = 0;
      for (const variant of ['Default', 'First', 'Even']) {
        const story = section[name + variant]?.Content;
        if (!story || seen.has(story)) continue;
        seen.add(story);
        for (const paragraph of inside(story)) lines[kind].push([`${kind}${number}.p${count++}`, paragraph]);
      }
    }
  });
  yield* lines.h;
  let block = 0;
  for (const item of top(logic)) {
    if (item.GetType() === PARAGRAPH) {
      yield [`b${block}`, item];
    } else {
      for (const [r, row] of item.Content.entries()) {
        for (const [c, cell] of row.Content.entries()) {
          let p = 0;
          for (const paragraph of inside(cell.Content)) yield [`t${block}.r${r}.c${c}.p${p++}`, paragraph];
        }
      }
    }
    block += 1;
  }
  yield* lines.f;
}

const before = (a, b) => {
  for (let depth = 0; depth < Math.max(a.length, b.length); depth += 1) {
    const [x, y] = [a[depth] ?? -1, b[depth] ?? -1];
    if (x !== y) return x < y;
  }
  return false;
};

export function docxWords({ win, api, logic, version }) {
  const control = api.WordControl;
  const drawn = logic.DrawingDocument;
  const marks = marker(win);
  let model = null;
  let next = FIRST_NUMBER;
  const numbered = new WeakSet();
  let letGo = () => {};

  /** The document's paragraphs as words.js takes them, each with the editor's own. */
  function read() {
    const now = version();
    if (model?.version !== now) {
      model = { version: now, paragraphs: Array.from(paragraphsOf(logic), ([ref, own]) => ({ ref, own, ...textOf(own) })) };
    }
    return model.paragraphs;
  }

  /** The editor's place of *offset* in *own*, a paragraph's text. */
  function placeOf(own, offset) {
    const { at } = textOf(own, true);
    if (!at.length) return own.Get_StartPos();
    const way = offset < at.length ? at[offset] : [...at.at(-1).slice(0, -1), at.at(-1).at(-1) + 1];
    const place = new (own.Get_StartPos().constructor)();
    way.forEach((index, depth) => place.Update(index, depth));
    return place;
  }

  /** And back. */
  function offsetOf(own, place) {
    const way = Array.from({ length: place.GetDepth() + 1 }, (_, depth) => place.Get(depth));
    const { at } = textOf(own, true);
    const found = at.findIndex((one) => !before(one, way));
    return found < 0 ? at.length : found;
  }

  /** Where a place in *own* is drawn, on the window's screen; null before its page is laid out. */
  function onScreen(own, place) {
    if (!own.Lines?.length || !own.Pages?.length) return null;
    const spot = own.Get_XYByContentPos(place);
    const point = spot && drawn.ConvertCoordsToCursorWR(spot.X, spot.Y, spot.PageNum);
    if (!point || point.Error) return null;
    const box = win.document.getElementById('editor_sdk').getBoundingClientRect();
    const scale = drawn.ConvertCoordsToCursorWR(spot.X, spot.Y + spot.Height, spot.PageNum).Y - point.Y;
    return { left: box.left + point.X, top: box.top + point.Y, height: scale };
  }

  const viewBox = () => win.document.getElementById('id_main_view').getBoundingClientRect();

  /** The caret at one place, or the words between two; *caret* is not told of by the editor as a change. */
  function select(from, to = from) {
    const [start, end] = [from, to].map(({ own, place }) => {
      logic.RemoveSelection();
      own.Set_ParaContentPos(place, true, -1, -1);
      own.Document_SetThisElementCurrent(false);
      return logic.GetContentPosition(false);
    });
    if (from !== to) logic.SetSelectionByContentPositions(start, end);
    logic.Document_UpdateSelectionState();
    logic.Document_UpdateInterfaceState();
  }

  /** Scroll to the place in a paragraph, *below* pixels under the view's top if given, and hold it there
   * while the pages are laid out, until the reader's own hands end it. */
  function show(own, offset = 0, below = null) {
    letGo();
    const start = performance.now();
    let moved = start;
    let held = true;
    const release = () => {
      held = false;
      for (const kind of HANDS) win.removeEventListener(kind, release, true);
    };
    for (const kind of HANDS) win.addEventListener(kind, release, { capture: true, passive: true });
    letGo = release;
    const put = () => {
      if (!held) return;
      const now = performance.now();
      const spot = onScreen(own, placeOf(own, offset));
      const view = viewBox();
      const off = spot === null ? null : Math.round(spot.top - view.top - (below ?? view.height / 2));
      const was = control.m_dScrollY;
      if (off) control.m_oScrollVerApi?.scrollByY(off);
      if (off === null || control.m_dScrollY !== was) moved = now;
      if (now - moved < STILL_MS && now - start < HOLD_MS) win.requestAnimationFrame(put);
      else release();
    };
    put();
  }

  /** The lines of the text from *start* to *end* of a paragraph, as they are drawn now. */
  function linesOf(own, start = 0, end = Infinity) {
    const out = [];
    for (let line = 0; line < (own.Lines?.length ?? 0); line += 1) {
      const from = own.Get_StartRangePos2(line, 0);
      const to = own.Get_EndRangePos2(line, own.Lines[line].Ranges.length - 1);
      const [first, last] = [offsetOf(own, from), offsetOf(own, to)];
      if (last < start || first >= end) continue;
      const left = onScreen(own, first < start ? placeOf(own, start) : from);
      const right = onScreen(own, last > end ? placeOf(own, end) : to);
      if (left && right) out.push({ left: left.left, top: left.top, height: left.height, width: Math.max(right.left - left.left, 2) });
    }
    return out;
  }

  const chosen = () => read().flatMap(({ own }, index) => (own.IsSelectionUse() && !own.IsSelectionEmpty() ? [index] : []));

  function said(paragraphs, start, end, exact) {
    const fields = quoted(paragraphs, start, end);
    return fields.quote.trim() ? { ...fields, exact } : null;
  }

  return {
    tracking: () => logic.GetGlobalTrackRevisions?.() === true,

    /** Give each paragraph a number of its own before the file is written: by them the server knows the
     * paragraphs of one save again in the next. */
    number() {
      const seen = new Set();
      for (const own of logic.GetAllParagraphs({ All: true })) {
        if (!own.ParaId || seen.has(own.ParaId) || !numbered.has(own)) own.ParaId = next++;
        numbered.add(own);
        seen.add(own.ParaId);
      }
    },

    /** The selection as {key, read}, *read* giving the fields of `selection`; null for none. */
    selection() {
      if (!logic.IsSelectionUse() || logic.IsSelectionEmpty()) return null;
      const { Start: from, End: to } = logic.GetSelectionBounds() ?? {};
      return { key: JSON.stringify([version(), from?.X, from?.Y, from?.Page, to?.X, to?.Y, to?.Page]), read: () => {
        const paragraphs = read();
        const numbers = chosen();
        if (numbers.length) {
          // Cells side by side in reading order are words in a row; a column of several is not.
          const exact = numbers.at(-1) - numbers[0] === numbers.length - 1;
          const [first, last] = [numbers[0], exact ? numbers.at(-1) : numbers[0]];
          const edge = (number, start) => ({ number, offset: offsetOf(paragraphs[number].own, paragraphs[number].own.Get_ParaContentPos(true, start)) });
          const ends = [edge(first, true), edge(last, false)];
          return said(paragraphs, ...ends.sort((a, b) => a.number - b.number || a.offset - b.offset), exact);
        }
        // A note or a text box, which read_document does not number.
        const text = logic.GetSelectedText(false, { ParaSeparator: '\n' }) ?? '';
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
      const end = first === last ? found.end.offset : first.text.length;
      // To select in a header or footer opens it: words there are marked instead.
      if (APART.test(first.ref)) marks.mark(() => linesOf(first.own, found.start.offset, end));
      else select({ own: first.own, place: placeOf(first.own, found.start.offset) }, { own: last.own, place: placeOf(last.own, found.end.offset) });
      show(first.own, found.start.offset);
    },

    /** Scroll to *block*, to the place *offset* in its text when one is given, *top* pixels below the
     * view's top; and put the caret back, answering whether it was. */
    view({ block, offset, text, top, caret }) {
      const paragraphs = read();
      const held = caret ? paragraphs[sure(paragraphs, caret)] : null;
      const back = Boolean(held) && !APART.test(held.ref);
      if (back) select({ own: held.own, place: placeOf(held.own, caret.offset) });
      const own = paragraphs[again(paragraphs, block, text)];
      const first = own ?? (block ? paragraphs.find(({ ref }) => ref === block || ref.startsWith(`${block}.`)) : undefined);
      if (first) show(first.own, (own || first.ref === block) && Number.isInteger(offset) ? offset : 0, top);
      return back;
    },

    /** Where the reader is, as the fields of `viewing`; null when no block's line is in view. */
    viewing() {
      const paragraphs = read();
      const view = viewBox();
      const page = drawn.m_lDrawingFirst;
      let seen = null;
      for (const { ref, own, text } of paragraphs) {
        if (APART.test(ref) || !own.Pages?.length || own.GetAbsolutePage(own.Pages.length - 1) < page) continue;
        for (let line = 0; line < own.Lines.length && seen === null; line += 1) {
          const from = own.Get_StartRangePos2(line, 0);
          const spot = onScreen(own, from);
          if (spot && spot.top + spot.height > view.top + 1) seen = { ref, text, offset: offsetOf(own, from), top: spot.top - view.top };
        }
        if (seen !== null) break;
      }
      if (seen === null || seen.top >= view.height) return null;
      const at = logic.GetCurrentParagraph();
      const number = at ? paragraphs.findIndex(({ own }) => own === at) : -1;
      const held = paragraphs[number];
      return { block: seen.ref, offset: seen.offset, text: seen.text, top: seen.top,
        caret: held && !APART.test(held.ref) ? { block: held.ref, text: held.text,
          offset: offsetOf(at, at.Get_ParaContentPos(at.IsSelectionUse(), false)), ...told(paragraphs, number) } : null };
    },

    /** What moves as the reader scrolls. */
    placeKey: () => control.m_dScrollY,

    highlight({ blocks }) {
      if (!Array.isArray(blocks)) return;
      const named = read().filter(({ ref, text }) => text && blocks.some((block) => ref === block || ref.startsWith(`${block}.`)));
      marks.mark(() => named.flatMap(({ own }) => (own.GetAbsolutePage(0) <= drawn.m_lDrawingEnd
        && own.GetAbsolutePage(Math.max(own.Pages.length - 1, 0)) >= drawn.m_lDrawingFirst ? linesOf(own) : [])));
    },
  };
}
