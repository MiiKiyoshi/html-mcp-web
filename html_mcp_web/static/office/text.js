// The text of a paragraph of ONLYOFFICE's, in a Word file and on a slide alike, and the places in it: the
// editor has a way of numbers to each character, the page an offset in the text.

const ATOM = '￼';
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
const [BEGIN, SEPARATE] = [0, 1];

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

const before = (a, b) => {
  for (let depth = 0; depth < Math.max(a.length, b.length); depth += 1) {
    const [x, y] = [a[depth] ?? -1, b[depth] ?? -1];
    if (x !== y) return x < y;
  }
  return false;
};

/** The editor's place of *offset* in *own*, a paragraph's text. */
export function placeOf(own, offset) {
  const { at } = textOf(own, true);
  if (!at.length) return own.Get_StartPos();
  const way = offset < at.length ? at[offset] : [...at.at(-1).slice(0, -1), at.at(-1).at(-1) + 1];
  const place = new (own.Get_StartPos().constructor)();
  way.forEach((index, depth) => place.Update(index, depth));
  return place;
}

/** And back. */
export function offsetOf(own, place) {
  const way = Array.from({ length: place.GetDepth() + 1 }, (_, depth) => place.Get(depth));
  const { at } = textOf(own, true);
  const found = at.findIndex((one) => !before(one, way));
  return found < 0 ? at.length : found;
}
