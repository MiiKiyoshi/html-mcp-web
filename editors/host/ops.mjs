// The agent's batch: the operations it may hold, their fields, the refs they name, and the
// blocks a batch moves while it runs. Both hosts (hwp.mjs, docx.mjs) take a batch through these,
// so read, edit and locate name blocks alike in both formats.

/** A job the host will not do; nothing is written. The message names the operation. */
export class Refusal extends Error {}

export const MOST_OPS = 200;

// Text is one paragraph's: a line break would split it as each editor sees fit.
const TEXT = (value) => typeof value === 'string' && !/[\r\n]/.test(value);
const REF = (value) => typeof value === 'string' && parseRef(value) !== null;
const INT = (least) => (value) => Number.isInteger(value) && value >= least;
const FLAG = (value) => typeof value === 'boolean';
const COLOR = (value) => typeof value === 'string' && /^#[0-9A-Fa-f]{6}$/.test(value);
const SIZE = (value) => typeof value === 'number' && value > 0 && value <= 1638;
const CELLS = (value) => Array.isArray(value) && value.length > 0 && value.every(TEXT);

// Each operation's fields: [name, test, required]. "nth" counts from 1; insert_row's "after" is
// the row it goes below, -1 for above the first; size is in points.
const OPERATIONS = {
  replace_text: [['block', REF, true], ['find', (v) => TEXT(v) && v !== '', true], ['with', TEXT, true], ['nth', INT(1), false]],
  set_text: [['block', REF, true], ['text', TEXT, true]],
  insert_paragraph: [['after', REF, true], ['text', TEXT, true]],
  delete_block: [['block', REF, true]],
  set_cell: [['cell', REF, true], ['text', TEXT, true]],
  insert_row: [['table', REF, true], ['after', INT(-1), true], ['cells', CELLS, true]],
  delete_row: [['table', REF, true], ['row', INT(0), true]],
  set_field: [['name', TEXT, true], ['value', TEXT, true]],
  set_checkbox: [['name', TEXT, true], ['checked', FLAG, true]],
  format: [['block', REF, true], ['find', (v) => TEXT(v) && v !== '', false], ['bold', FLAG, false],
    ['italic', FLAG, false], ['underline', FLAG, false], ['color', COLOR, false], ['size', SIZE, false]],
};
const LOOKS = ['bold', 'italic', 'underline', 'color', 'size'];

/** "op 3 (replace_text b12)": how a message names the operation at *index*. */
export function label(op, index) {
  const target = [op?.block, op?.cell, op?.table, op?.after, op?.name].find((value) => typeof value === 'string');
  const name = typeof op?.op === 'string' ? op.op : '?';
  return `op ${index + 1} (${name}${target === undefined ? '' : ` ${target}`})`;
}

/** Refuses a batch whose shape is wrong, before any operation runs. */
export function checkBatch(ops) {
  if (!Array.isArray(ops)) throw new Refusal('the operations must be a list');
  if (ops.length > MOST_OPS) throw new Refusal(`a batch holds at most ${MOST_OPS} operations, not ${ops.length}`);
  ops.forEach((op, index) => {
    if (op === null || typeof op !== 'object' || Array.isArray(op)) throw new Refusal(`op ${index + 1}: it is not an operation`);
    if (!Object.hasOwn(OPERATIONS, op.op)) throw new Refusal(`op ${index + 1}: there is no operation ${quote(op.op)}`);
    const fields = OPERATIONS[op.op];
    const known = new Set(['op', ...fields.map(([name]) => name)]);
    for (const key of Object.keys(op)) if (!known.has(key)) throw new Refusal(`${label(op, index)}: it takes no ${quote(key)}`);
    for (const [name, test, required] of fields) {
      if (op[name] === undefined || op[name] === null) {
        if (required) throw new Refusal(`${label(op, index)}: it needs ${quote(name)}`);
      } else if (typeof op[name] === 'string' && /[\r\n]/.test(op[name])) {
        throw new Refusal(`${label(op, index)}: ${quote(name)} holds a line break; a text is one paragraph`);
      } else if (!test(op[name])) {
        throw new Refusal(`${label(op, index)}: ${quote(name)} cannot be ${JSON.stringify(op[name]).slice(0, 60)}`);
      }
    }
    if (op.op === 'format' && !LOOKS.some((look) => op[look] !== undefined && op[look] !== null)) {
      throw new Refusal(`${label(op, index)}: it needs one of ${LOOKS.join(', ')}`);
    }
  });
}

export function quote(value) {
  return `'${String(value).slice(0, 60)}'`;
}

/**
 * A ref's parts: "b12" {kind: 'b', index: 12}; "t13" {kind: 't', index: 13}; "t13.r2.c1"
 * {kind: 't', index, row, col}; "t13.r2.c1.p0" {..., para}; "h0.p1" {kind: 'h', index: 0, para: 1}
 * (a header line of section 0; "f" for a footer); null for anything else.
 */
export function parseRef(ref) {
  let match = /^([bt])(\d+)$/.exec(ref);
  if (match) return { kind: match[1], index: Number(match[2]) };
  match = /^t(\d+)\.r(\d+)\.c(\d+)(?:\.p(\d+))?$/.exec(ref);
  if (match) {
    return { kind: 't', index: Number(match[1]), row: Number(match[2]), col: Number(match[3]),
      para: match[4] === undefined ? undefined : Number(match[4]) };
  }
  match = /^([hf])(\d+)\.p(\d+)$/.exec(ref);
  if (match) return { kind: match[1], index: Number(match[2]), para: Number(match[3]) };
  return null;
}

/** The nth (from 1) place of *find* in *text*, as [start, end], or null. */
export function nthPlace(text, find, nth = 1) {
  let at = -1;
  for (let count = 0; count < nth; count += 1) {
    at = text.indexOf(find, at + 1);
    if (at < 0) return null;
  }
  return [at, at + find.length];
}

/**
 * The top-level blocks of a file while a batch runs: each as read (its ref then) or added by the
 * batch, in order. A batch names blocks and rows as the file was read; this says where each
 * stands now, and which the batch changed, in the edited file's numbering.
 */
export class Blocks {
  constructor(read) {
    // read: [{kind: 'p' | 't', ...the engine's own fields}], in the file's order.
    this.read = read.map((entry, index) => ({ ...entry, ref: `${entry.kind === 't' ? 't' : 'b'}${index}`, index }));
    this.live = [...this.read];
    this.changed = new Set();
    this.lines = new Set();
  }

  /** The block *ref* names, as read; refuses a ref the file did not have or the batch deleted. */
  find(ref, at) {
    const parts = parseRef(ref);
    const entry = parts && (parts.kind === 'b' || parts.kind === 't') ? this.read[parts.index] : undefined;
    if (!entry || (parts.kind === 't') !== (entry.kind === 't')) throw new Refusal(`${at}: there is no block ${ref}`);
    if (entry.deletedBy !== undefined) throw new Refusal(`${at}: op ${entry.deletedBy} deleted it`);
    return entry;
  }

  /** Where *entry* stands now among the blocks still there, from 0. */
  position(entry) {
    return this.live.indexOf(entry);
  }

  /** Adds *entry* after *anchor* and after what the batch already added after it, in order. */
  insertAfter(anchor, entry) {
    const last = anchor.added ?? anchor;
    this.live.splice(this.position(last) + 1, 0, entry);
    anchor.added = entry;
    entry.kind = entry.kind ?? 'p';
    this.changed.add(entry);
  }

  remove(entry, opNumber) {
    this.live.splice(this.position(entry), 1);
    entry.deletedBy = opNumber;
    this.changed.delete(entry);
  }

  /** The refs of the blocks the batch changed, in the edited file's numbering, then the header
   * and footer lines it changed. */
  changedRefs() {
    const body = this.live.flatMap((entry, index) => (this.changed.has(entry) ? [`${entry.kind === 't' ? 't' : 'b'}${index}`] : []));
    return [...body, ...[...this.lines].sort()];
  }
}

/** A table's rows while a batch runs: each as read, or added, in order. */
export class Rows {
  constructor(count) {
    this.read = Array.from({ length: count }, (_, index) => ({ index }));
    this.live = [...this.read];
  }

  find(row, at, ref) {
    const entry = this.read[row];
    if (!entry) throw new Refusal(`${at}: ${ref} has no row ${row}`);
    if (entry.deletedBy !== undefined) throw new Refusal(`${at}: op ${entry.deletedBy} deleted row ${row} of ${ref}`);
    return entry;
  }

  position(entry) {
    return this.live.indexOf(entry);
  }

  /** The row a new one goes below (the last the batch put below *entry*), or null for the top. */
  below(entry) {
    return entry === null ? (this.top ?? null) : (entry.added ?? entry);
  }

  insertAfter(entry, added) {
    const last = this.below(entry);
    this.live.splice(last === null ? 0 : this.position(last) + 1, 0, added);
    if (entry === null) this.top = added;
    else entry.added = added;
  }

  remove(entry, opNumber) {
    this.live.splice(this.position(entry), 1);
    entry.deletedBy = opNumber;
  }
}

/**
 * Where *quote* stands among *paragraphs* ([{ref, sec, para, text}] in reading order), judged
 * by how much of *prefix* ends before it and of *suffix* begins after it, white space ignored;
 * null when no paragraph holds it.
 */
export function locate(paragraphs, quote, prefix, suffix) {
  if (!quote) return null;
  const squeeze = (text) => text.replace(/\s+/g, '');
  const whole = paragraphs.map((paragraph) => paragraph.text).join('\n');
  const starts = [];
  paragraphs.reduce((at, paragraph) => { starts.push(at); return at + paragraph.text.length + 1; }, 0);
  const wantBefore = squeeze(prefix ?? '');
  const wantAfter = squeeze(suffix ?? '');
  let best = null;
  for (let at = whole.indexOf(quote); at >= 0; at = whole.indexOf(quote, at + 1)) {
    const before = squeeze(whole.slice(Math.max(0, at - 4 * wantBefore.length - 40), at));
    const after = squeeze(whole.slice(at + quote.length, at + quote.length + 4 * wantAfter.length + 40));
    let score = 0;
    while (score < wantBefore.length && score < before.length
      && wantBefore[wantBefore.length - 1 - score] === before[before.length - 1 - score]) score += 1;
    let tail = 0;
    while (tail < wantAfter.length && tail < after.length && wantAfter[tail] === after[tail]) tail += 1;
    if (best === null || score + tail > best.score) best = { at, score: score + tail };
  }
  if (best === null) return null;
  let index = starts.length - 1;
  while (starts[index] > best.at) index -= 1;
  const { ref, sec, para } = paragraphs[index];
  return { ref, sec, para, offset: best.at - starts[index] };
}
