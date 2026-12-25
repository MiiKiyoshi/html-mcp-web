// The compact markup the agent reads a file in: one line per block, its ref first.
//
//   b12 ¶ [<style>] text with **bold**, *italic* and __underlined__ runs
//   t13 table 3x2
//   t13.r0.c1.p0 ¶ a cell's paragraph
//   h0.p0 ¶ a header line of section 0 (f0.p0 a footer line)
//
// Inline, in place of what is not text: {field <name>: <value>}, {checkbox <name>: on|off},
// {picture}, or {picture source: …} where the file keeps where it is made, {chart}, {drawing},
// {equation}, {footnote}, {table} (a table inside a paragraph beside the one the block is), {form}
// (a Hangul form object in a cell or a header).
//
// Words of a Word file that are in a tracked change stand in {deleted: …}, {inserted: …}, {moved away: …}
// or {moved here: …}, and a paragraph's own end or a table row's cell in one round a ¶ at the line's end.
//
// Every piece of the document's own text (a paragraph's, a style's, a field's name and value)
// goes through escape(), so the document cannot write a line, a ref or a mark of its own: a line
// end, a control or bidi character is written as an escape, and the characters the markup is
// made of (\ * _ { } [ ] ¶) take a backslash. The text the agent sends back (find, with, text)
// is the document's own, unescaped.

const MARKUP = new Set(['\\', '*', '_', '{', '}', '[', ']', '¶']);
const NAMED = { '\n': '\\n', '\r': '\\r', '\t': '\\t', '\v': '\\v', '\f': '\\f' };

/** Whether the code point *code* is a control, a line or paragraph separator, or a bidi or
 * format mark, which the markup writes as \\u{XXXX}. */
function hidden(code) {
  return code < 0x20 || (code >= 0x7f && code <= 0x9f) || code === 0x061c || code === 0x200e || code === 0x200f
    || code === 0x2028 || code === 0x2029 || (code >= 0x202a && code <= 0x202e) || (code >= 0x2066 && code <= 0x2069)
    || code === 0xfeff;
}

/** The document text *text* as it may stand in the markup. */
export function escape(text) {
  let out = '';
  for (const ch of String(text)) {
    if (Object.hasOwn(NAMED, ch)) out += NAMED[ch];
    else if (MARKUP.has(ch)) out += `\\${ch}`;
    else if (hidden(ch.codePointAt(0))) out += `\\u{${ch.codePointAt(0).toString(16).toUpperCase().padStart(4, '0')}}`;
    else out += ch;
  }
  return out;
}

/**
 * One paragraph's text as markup. *chars* is the paragraph's text; *looks(i)* the character's
 * {bold, italic, underline}; *marks* [{at, end, shown}] stand for chars[at, end) (end = at for a
 * mark that holds no text), in order; *tracks* [{start, end, word}] the stretches in a tracked change,
 * in order. A mark takes the change it begins in, unless it says one itself (*word*, null for none).
 */
export function inline(chars, looks, marks, tracks = []) {
  const pieces = [];
  let within = null;
  const wordAt = (index) => tracks.find(({ start, end }) => start <= index && index < end)?.word ?? null;
  const into = (word) => {
    if (word === within) return;
    close();
    if (within !== null) pieces.push('}');
    if (word !== null) pieces.push(`{${word}: `);
    within = word;
  };
  let open = { bold: false, italic: false, underline: false };
  let at = 0;
  const close = () => {
    if (open.underline) pieces.push('__');
    if (open.italic) pieces.push('*');
    if (open.bold) pieces.push('**');
    open = { bold: false, italic: false, underline: false };
  };
  const text = (from, to) => {
    for (let index = from; index < to; index += 1) {
      if (tracks.length) into(wordAt(index));
      const look = looks(index);
      if (look.bold !== open.bold || look.italic !== open.italic || look.underline !== open.underline) {
        close();
        if (look.bold) pieces.push('**');
        if (look.italic) pieces.push('*');
        if (look.underline) pieces.push('__');
        open = { ...look };
      }
      pieces.push(escape(chars[index]));
    }
  };
  for (const mark of [...marks].sort((a, b) => a.at - b.at || a.end - b.end)) {
    if (mark.at < at) continue;
    text(at, mark.at);
    close();
    if (tracks.length) into(mark.word === undefined ? wordAt(mark.at) : mark.word);
    pieces.push(mark.shown);
    at = Math.max(mark.end, mark.at);
  }
  text(at, chars.length);
  close();
  into(null);
  return pieces.join('');
}

export const field = (name, value) => `{field ${escape(name)}: ${escape(value)}}`;
export const checkbox = (name, on) => `{checkbox ${escape(name)}: ${on ? 'on' : 'off'}}`;

/** What a picture's *description* (Word's title of it, Hangul's comment) keeps of where it is made: the line
 * "source: …", as html_mcp_web/received/insert.py writes it; null without one. */
export const sourceOf = (description) => /^source: (.+)$/m.exec(description ?? '')?.[1] ?? null;
export const pictureOf = (source) => (source ? `{picture source: ${escape(source)}}` : '{picture}');

/** A paragraph's line: its ref, ¶, its style for a body paragraph that names one, its markup. */
export function paragraphLine(ref, style, markup) {
  return `${ref} ¶${style ? ` [${escape(style)}]` : ''} ${markup}`.trimEnd();
}

/** A table's line, with the markup of the paragraph holding it when that paragraph has text. */
export function tableLine(ref, rows, cols, style = '', markup = '') {
  return `${ref} table ${rows}x${cols}${markup.trim() ? ` ¶${style ? ` [${escape(style)}]` : ''} ${markup}` : ''}`;
}

/** How much text a read answers at most, in bytes of UTF-8. */
export const READ_BYTES = 200_000;

/**
 * The read job's text from the walk's lines ([{ref, line, text, top}]; *top* the index of the
 * top-level block a line belongs to, null for header and footer lines): with *blocks* ("12-30"),
 * the lines of those top-level blocks; with *find*, only the lines whose text holds it (case
 * sensitive; a table's own line holds none). At most *limit* bytes, ending at a whole block (a
 * first block larger than that is cut), then a line saying which blocks to read next.
 */
export function readText(lines, find, blocks, Refusal, limit = READ_BYTES) {
  let kept = lines;
  if (blocks !== null && blocks !== undefined) {
    const range = /^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$/.exec(String(blocks));
    if (!range) throw new Refusal(`blocks takes a range like 12-30, not '${escape(String(blocks).slice(0, 40))}'`);
    const first = Number(range[1]);
    const last = range[2] === undefined ? first : Number(range[2]);
    if (last < first) throw new Refusal(`blocks ${first}-${last} runs backwards`);
    kept = kept.filter((line) => line.top !== null && line.top >= first && line.top <= last);
  }
  if (find !== null && find !== undefined && find !== '') kept = kept.filter((line) => line.text !== null && line.text.includes(find));
  let size = 0;
  let cut = kept.findIndex((line) => {
    size += Buffer.byteLength(line.line, 'utf8') + 1;
    return size - 1 > limit;
  });
  if (cut < 0) return kept.map((line) => line.line).join('\n');
  const top = kept[cut].top;
  const start = top === null ? cut : kept.findIndex((line) => line.top === top);
  if (start > 0) cut = start;
  const rest = kept.slice(cut).filter((line) => line.top !== null);
  const next = rest.length ? `: read on with blocks=${rest[0].top}-${rest.at(-1).top}` : '';
  return [...kept.slice(0, cut).map((line) => line.line), `… the text stops here at ${limit} bytes${next}`].join('\n');
}
