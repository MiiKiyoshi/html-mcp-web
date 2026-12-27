// The document's words by place: a quote found again among a file's paragraphs, and the words
// between two places written down as a quote. The hosts (hwp.mjs, docx.mjs) and the editors'
// pages (../apps) both work on these, so a comment's words are found the same way in the file and
// in the open editor. Nothing here is Node's or the browser's.
//
// A paragraph is {ref, text, atoms, cuts}. An object that takes a character of *text* is written
// U+FFFC there; *atoms* (a Map from its offset) gives the words it shows, such as a field's
// result, and an object it does not name shows none. *cuts* (a Set of offsets) are the places
// where an object stands between two characters.

const ATOM = '￼';
const CONTEXT = 32;

/** The words of *paragraphs* without white space, and where each character stands: the paragraph's
 * number and the offset in its text. */
function squeezed(paragraphs) {
  const [pieces, numbers, offsets] = [[], [], []];
  paragraphs.forEach(({ text, atoms }, number) => {
    for (let offset = 0; offset < text.length; offset += 1) {
      const shown = text[offset] === ATOM ? atoms?.get(offset) ?? '' : text[offset];
      for (let index = 0; index < shown.length; index += 1) {
        if (/\s/.test(shown[index])) continue;
        pieces.push(shown[index]);
        numbers.push(number);
        offsets.push(offset);
      }
    }
  });
  return { text: pieces.join(''), numbers, offsets };
}

const squeeze = (text) => String(text ?? '').replace(/\s+/g, '').replaceAll(ATOM, '');

function* occurrences(text, wanted) {
  for (let at = text.indexOf(wanted); at >= 0; at = text.indexOf(wanted, at + 1)) yield at;
}

/**
 * Where *quote* stands among *paragraphs* (in reading order), as {start, end}, each {number, offset}
 * (*end* past its last character); null when it is not there. White space is ignored, as a page
 * may break lines elsewhere. Of several places the one whose text around it matches most of the end
 * of *prefix* and the start of *suffix* is taken, then the one spaced as the quote is, then the
 * first. With *block*, only places starting in that block count (a table's cells are its).
 */
export function place(paragraphs, quote, prefix, suffix, block = null) {
  const wanted = squeeze(quote);
  if (!wanted) return null;
  const [before, after] = [squeeze(prefix), squeeze(suffix)];
  const { text, numbers, offsets } = squeezed(paragraphs);
  let best = null;
  for (const at of occurrences(text, wanted)) {
    const { ref, text: own } = paragraphs[numbers[at]];
    if (block !== null && ref !== block && !ref?.startsWith(`${block}.`)) continue;
    const end = at + wanted.length;
    let head = 0;
    while (head < before.length && head < at && before[before.length - 1 - head] === text[at - 1 - head]) head += 1;
    let tail = 0;
    while (tail < after.length && after[tail] === text[end + tail]) tail += 1;
    const score = head + tail + (own.startsWith(quote, offsets[at]) ? 0.5 : 0);
    if (best === null || score > best.score) best = { at, end, score };
  }
  if (best === null) return null;
  return { start: { number: numbers[best.at], offset: offsets[best.at] },
    end: { number: numbers[best.end - 1], offset: offsets[best.end - 1] + 1 } };
}

/** place() as the locate job answers it: {ref, sec, para, offset}, or null. */
export function locate(paragraphs, quote, prefix, suffix) {
  const found = place(paragraphs, quote, prefix, suffix);
  if (found === null) return null;
  const { ref, sec, para } = paragraphs[found.start.number];
  return { ref, sec, para, offset: found.start.offset };
}

/** The number of the paragraph that was *ref* when its text was *text*: *ref* itself if it still has that
 * text, else the only one that has it (blocks added above it give it another ref), else -1. */
export function again(paragraphs, ref, text) {
  const same = paragraphs.flatMap((one, number) => (one.text === text ? [number] : []));
  return same.find((number) => paragraphs[number].ref === ref) ?? (same.length === 1 ? same[0] : -1);
}

/** What tells the paragraph *number* from others of the same text: the paragraphs' texts before it, and
 * those after it, each as one number, with how many there are. */
export function told(paragraphs, number) {
  const side = (some) => {
    let hash = 0;
    for (const { text } of some) for (let at = 0; at <= text.length; at += 1) hash = (Math.imul(hash, 31) + (text.charCodeAt(at) || 0)) | 0;
    return { count: some.length, hash };
  };
  return { before: side(paragraphs.slice(0, number)), after: side(paragraphs.slice(number + 1)) };
}

/** The number of the paragraph that had *text* and stood as *before* and *after* (told's answer) say:
 * the one with all before it, or all after it, as it was, else the only one of that text, else -1. A like
 * paragraph beside it, such as another empty cell, is never taken for it. */
export function sure(paragraphs, { text, before, after }) {
  const alike = (a, b) => a.count === b.count && a.hash === b.hash;
  for (const number of new Set([before.count, paragraphs.length - 1 - after.count])) {
    if (paragraphs[number]?.text !== text) continue;
    const now = told(paragraphs, number);
    if (alike(now.before, before) || alike(now.after, after)) return number;
  }
  const same = paragraphs.flatMap((one, number) => (one.text === text ? [number] : []));
  return same.length === 1 ? same[0] : -1;
}

/** The words of a paragraph's text from *start* to *end*, its objects as the words they show. */
export function shown({ text, atoms }, start = 0, end = text.length) {
  let out = '';
  for (let offset = start; offset < end; offset += 1) out += text[offset] === ATOM ? atoms?.get(offset) ?? '' : text[offset];
  return out;
}

/**
 * The words from *start* to *end* ({number, offset} among *paragraphs*) as a quote: {quote, prefix,
 * suffix, block}, paragraphs parted by line ends, *block* the ref of the one it starts in. *prefix*
 * and *suffix* are up to 32 characters around it in its own paragraphs, and no further than an object
 * whose words are not known: the page finds words by an exact match of this text, and shows such
 * objects, and a list's numbers between paragraphs, its own way. Only where the quote is there more
 * than once does a side with no text of its own take the paragraphs before or after, so that a
 * table's repeated cells are told apart.
 */
export function quoted(paragraphs, start, end) {
  const pieces = [];
  for (let number = start.number; number <= end.number; number += 1) {
    pieces.push(shown(paragraphs[number], number === start.number ? start.offset : 0,
      number === end.number ? end.offset : undefined));
  }
  const quote = pieces.join('\n');
  const isUnknown = ({ text, atoms, cuts }, offset, edge) => cuts?.has(edge) || (text[offset] === ATOM && !atoms?.get(offset));
  /** The text before (*step* -1) or after a place in a paragraph, to its end or an unknown object. */
  const side = (paragraph, from, step) => {
    let at = from;
    while (step < 0 ? at > 0 : at < paragraph.text.length) {
      if (isUnknown(paragraph, step < 0 ? at - 1 : at, at)) break;
      at += step;
    }
    const whole = at === (step < 0 ? 0 : paragraph.text.length) && !(paragraph.cuts?.has(at));
    return { text: step < 0 ? shown(paragraph, at, from) : shown(paragraph, from, at), whole };
  };
  const found = occurrences(squeezed(paragraphs).text, squeeze(quote));
  const again = squeeze(quote) !== '' && !found.next().done && !found.next().done;
  const around = (point, step) => {
    let { text, whole } = side(paragraphs[point.number], point.offset, step);
    whole &&= !text.trim();
    for (let number = point.number + step; again && whole && paragraphs[number] && text.length <= 2 * CONTEXT; number += step) {
      const next = side(paragraphs[number], step < 0 ? paragraphs[number].text.length : 0, step);
      text = step < 0 ? `${next.text}\n${text}` : `${text}\n${next.text}`;
      whole = next.whole;
    }
    // By whole characters: a surrogate pair is never cut in two.
    return (step < 0 ? [...text].slice(-CONTEXT) : [...text].slice(0, CONTEXT)).join('');
  };
  return { quote, prefix: around(start, -1), suffix: around(end, 1), block: paragraphs[start.number].ref ?? null };
}
