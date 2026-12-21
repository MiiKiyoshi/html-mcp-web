// The compact markup the agent reads a file in: one line per block, its ref first.
//
//   b12 ¶ [<style>] text with **bold**, *italic* and __underlined__ runs
//   t13 table 3x2
//   t13.r0.c1.p0 ¶ a cell's paragraph
//   h0.p0 ¶ a header line of section 0 (f0.p0 a footer line)
//
// Inline, in place of what is not text: {field <name>: <value>}, {checkbox <name>: on|off},
// {picture}, {chart}, {drawing}, {equation}, {footnote}, {table} (a table inside a paragraph
// beside the one the block is).

/**
 * One paragraph's text as markup. *chars* is the paragraph's text; *looks(i)* the character's
 * {bold, italic, underline}; *marks* [{at, end, shown}] stand for chars[at, end) (end = at for a
 * mark that holds no text), in order.
 */
export function inline(chars, looks, marks) {
  const pieces = [];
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
      const look = looks(index);
      if (look.bold !== open.bold || look.italic !== open.italic || look.underline !== open.underline) {
        close();
        if (look.bold) pieces.push('**');
        if (look.italic) pieces.push('*');
        if (look.underline) pieces.push('__');
        open = { ...look };
      }
      pieces.push(chars[index]);
    }
  };
  for (const mark of [...marks].sort((a, b) => a.at - b.at || a.end - b.end)) {
    if (mark.at < at) continue;
    text(at, mark.at);
    close();
    pieces.push(mark.shown);
    at = Math.max(mark.end, mark.at);
  }
  text(at, chars.length);
  close();
  return pieces.join('');
}

export const field = (name, value) => `{field ${name}: ${value}}`;
export const checkbox = (name, on) => `{checkbox ${name}: ${on ? 'on' : 'off'}}`;

/** A paragraph's line: its ref, ¶, its style for a body paragraph that names one, its markup. */
export function paragraphLine(ref, style, markup) {
  return `${ref} ¶${style ? ` [${style}]` : ''} ${markup}`.trimEnd();
}

export const tableLine = (ref, rows, cols, extra = '') => `${ref} table ${rows}x${cols}${extra ? ` ¶ ${extra}` : ''}`;

/**
 * The read job's text from the walk's lines ([{ref, line, text, top}]; *top* the index of the
 * top-level block a line belongs to, null for header and footer lines): with *blocks* ("12-30"),
 * the lines of those top-level blocks; with *find*, only the lines whose text holds it (case
 * sensitive; a table's own line holds none).
 */
export function readText(lines, find, blocks, Refusal) {
  let kept = lines;
  if (blocks !== null && blocks !== undefined) {
    const range = /^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$/.exec(String(blocks));
    if (!range) throw new Refusal(`blocks takes a range like 12-30, not '${String(blocks).slice(0, 40)}'`);
    const first = Number(range[1]);
    const last = range[2] === undefined ? first : Number(range[2]);
    kept = kept.filter((line) => line.top !== null && line.top >= first && line.top <= last);
  }
  if (find !== null && find !== undefined && find !== '') kept = kept.filter((line) => line.text !== null && line.text.includes(find));
  return kept.map((line) => line.line).join('\n');
}
