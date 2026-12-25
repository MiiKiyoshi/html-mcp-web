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
const WORDS = (value) => TEXT(value) && value !== '';
const COMMENT = (value) => typeof value === 'string' && /^m\d+$/.test(value);
const CHANGES = (value) => value === 'all' || (Array.isArray(value) && value.length > 0 && value.every((id) => typeof id === 'string' && /^k\d+$/.test(id)));
const NAME = (value) => WORDS(value) && value.trim() !== '';
const REPLIES = (value) => Array.isArray(value) && value.every((one) => one !== null && typeof one === 'object'
  && Object.keys(one).sort().join() === 'author,text' && NAME(one.author) && WORDS(one.text));
const AFTER = (value) => value === 'start' || REF(value);
const HTML = (value) => typeof value === 'string' && value.trim() !== '';
const MM = (value) => typeof value === 'number' && value > 0 && value <= 1000;
const CELLS = (value) => Array.isArray(value) && value.length > 0 && value.every(TEXT);

// Each operation's fields: [name, test, required]. "nth" counts from 1; insert_row's "after" is
// the row it goes below, -1 for above the first; size is in points. A comment and a change are
// named as the review job lists them (review.mjs). A comment's own "author" and its "replies"
// ({author, text}) are html-mcp's, for the copy it makes for sending: it takes neither from an agent.
// insert_blocks, insert_picture and replace_picture are html-mcp's to write, once the editor is done:
// the host says where (Blocks.places).
const OPERATIONS = {
  replace_text: [['block', REF, true], ['find', WORDS, true], ['with', TEXT, true], ['nth', INT(1), false]],
  set_text: [['block', REF, true], ['text', TEXT, true]],
  insert_paragraph: [['after', REF, true], ['text', TEXT, true]],
  insert_blocks: [['after', AFTER, true], ['html', HTML, true]],
  insert_picture: [['after', AFTER, true], ['path', WORDS, true], ['width', MM, true], ['caption', WORDS, false],
    ['source', WORDS, false], ['alt', WORDS, false]],
  replace_picture: [['block', REF, true], ['path', WORDS, true], ['source', WORDS, false], ['alt', WORDS, false]],
  delete_block: [['block', REF, true]],
  set_cell: [['cell', REF, true], ['text', TEXT, true]],
  insert_row: [['table', REF, true], ['after', INT(-1), true], ['cells', CELLS, true]],
  delete_row: [['table', REF, true], ['row', INT(0), true]],
  set_field: [['name', TEXT, true], ['value', TEXT, true]],
  set_checkbox: [['name', TEXT, true], ['checked', FLAG, true]],
  format: [['block', REF, true], ['find', WORDS, false], ['bold', FLAG, false],
    ['italic', FLAG, false], ['underline', FLAG, false], ['color', COLOR, false], ['size', SIZE, false]],
  propose_replace: [['block', REF, true], ['find', WORDS, true], ['with', TEXT, true], ['nth', INT(1), false]],
  propose_insert: [['block', REF, true], ['text', WORDS, true]],
  propose_delete: [['block', REF, true], ['find', WORDS, false], ['nth', INT(1), false]],
  comment_in_file: [['block', REF, true], ['find', WORDS, true], ['text', WORDS, true], ['nth', INT(1), false],
    ['author', NAME, false], ['replies', REPLIES, false]],
  reply_in_file: [['comment', COMMENT, true], ['text', WORDS, true]],
  resolve_in_file: [['comment', COMMENT, true], ['resolved', FLAG, true]],
  delete_comment: [['comment', COMMENT, true]],
  decide_changes: [['changes', CHANGES, true], ['accept', FLAG, true]],
};
const LOOKS = ['bold', 'italic', 'underline', 'color', 'size'];

/** "op 3 (replace_text b12)": how a message names the operation at *index*. */
export function label(op, index) {
  const changes = Array.isArray(op?.changes) ? op.changes.slice(0, 5).join(', ') || undefined : op?.changes;
  const target = [op?.block, op?.cell, op?.table, op?.after, op?.name, op?.comment, changes].find((value) => typeof value === 'string');
  const name = typeof op?.op === 'string' ? op.op : '?';
  return `op ${index + 1} (${name}${target === undefined ? '' : ` ${target}`})`;
}

/** Refuses a batch whose shape is wrong, before any operation runs. The slides have *operations* of their own (pptx.mjs). */
export function checkBatch(ops, operations = OPERATIONS) {
  if (!Array.isArray(ops)) throw new Refusal('the operations must be a list');
  if (ops.length > MOST_OPS) throw new Refusal(`a batch holds at most ${MOST_OPS} operations, not ${ops.length}`);
  ops.forEach((op, index) => {
    if (op === null || typeof op !== 'object' || Array.isArray(op)) throw new Refusal(`op ${index + 1}: it is not an operation`);
    if (!Object.hasOwn(operations, op.op)) throw new Refusal(`op ${index + 1}: there is no operation ${quote(op.op)}`);
    const fields = operations[op.op];
    const known = new Set(['op', ...fields.map(([name]) => name)]);
    for (const key of Object.keys(op)) if (!known.has(key)) throw new Refusal(`${label(op, index)}: it takes no ${quote(key)}`);
    for (const [name, test, required] of fields) {
      if (op[name] === undefined || op[name] === null) {
        if (required) throw new Refusal(`${label(op, index)}: it needs ${quote(name)}`);
      } else if (test !== HTML && typeof op[name] === 'string' && /[\r\n]/.test(op[name])) {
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

/** *value* as a message quotes it, with a sign where it is cut short. */
export function quote(value) {
  const text = String(value);
  return `'${text.length > 60 ? `${text.slice(0, 60).replace(/[\uD800-\uDBFF]$/, '')}…` : text}'`;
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

/** Makes *now* the entries that stand in *list* (Blocks or Rows); what stood there and is not among them is gone. */
function settle(list, now, opNumber) {
  const stands = new Set(now);
  for (const entry of list.live.filter((one) => !stands.has(one))) list.remove(entry, opNumber);
  list.live = now;
  for (const entry of now) if (entry.added && !stands.has(entry.added)) delete entry.added;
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
    this.pictures = [];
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

  /** The block *after* names for insert_blocks and insert_picture, null for the start. */
  anchor(after, at) {
    if (after === 'start') return null;
    const parts = parseRef(after);
    if (parts.row !== undefined || parts.kind === 'h' || parts.kind === 'f') throw new Refusal(`${at}: it goes after a block of the body, as b12 or t13, or at the start`);
    return this.find(after, at);
  }

  /** Keeps the place after *anchor* (the start for null) for what html-mcp writes for operation *op*. */
  reserve(anchor, op) {
    const entry = { kind: 'b', reserved: op };
    if (anchor) this.insertAfter(anchor, entry);
    else {
      this.live.splice(this.top ? this.position(this.top) + 1 : 0, 0, entry);
      this.top = entry;
    }
    this.changed.delete(entry);
  }

  /** The blocks the editor holds: without the places kept. */
  get held() {
    return this.live.filter((entry) => entry.reserved === undefined);
  }

  /** How many blocks the editor holds up to *entry*, itself included. */
  upTo(entry) {
    return this.live.slice(0, this.position(entry) + 1).filter((one) => one.reserved === undefined).length;
  }

  /** What html-mcp writes once the editor is done, for each operation by its number from 0: new blocks
   * after the first *at* of the edited file, or a picture in its block *at*, a table's in the cell's
   * paragraph {row, col, para}. *held* is how many blocks the edited file has. */
  places() {
    const { held } = this;
    return { held: held.length, places: [
      ...this.live.filter((entry) => entry.reserved !== undefined).map((entry) => ({ op: entry.reserved, at: this.upTo(entry) })),
      // A picture whose block or row went meanwhile went with it.
      ...this.pictures.filter(({ entry, row }) => held.includes(entry) && (row === undefined || entry.rows.live.includes(row))).map(({ op, entry, row, col, para }) => ({ op, at: held.indexOf(entry),
        ...(row === undefined ? {} : { row: entry.rows.position(row), col, para }) }))] };
  }

  /** Notes that operation *op* gives the picture in the paragraph *ref* names another image. */
  picture(ref, op, at) {
    const { kind, index, row, col, para } = parseRef(ref);
    if (kind === 'h' || kind === 'f') throw new Refusal(`${at}: a picture in a header or footer cannot be replaced here`);
    const entry = this.find(`${kind}${index}`, at);
    this.pictures.push({ op, entry, row: row === undefined ? undefined : entry.rows.find(row, at, `t${index}`), col, para });
    this.changed.add(entry);
  }

  /** Notes that the batch changed the block or the header line *ref* (as read) names, if it still stands. */
  touch(ref) {
    const parts = parseRef(ref);
    if (parts.kind === 'h' || parts.kind === 'f') this.lines.add(ref);
    else if (this.read[parts.index].deletedBy === undefined) this.changed.add(this.read[parts.index]);
  }

  /** Takes the blocks that stand after an operation that may have taken some away or put some in:
   * *now* are their entries in order, the known ones among them. */
  settle(now, opNumber) {
    settle(this, now, opNumber);
  }

  /** The refs of the blocks the batch changed, in the edited file's numbering, then the header
   * and footer lines it changed. */
  changedRefs() {
    const body = this.held.flatMap((entry, index) => (this.changed.has(entry) ? [`${entry.kind === 't' ? 't' : 'b'}${index}`] : []));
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

  settle(now, opNumber) {
    settle(this, now, opNumber);
    if (this.top && !now.includes(this.top)) delete this.top;
  }
}
