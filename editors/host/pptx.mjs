// The PowerPoint host: pptx-editor's headless automation host (@pptx-editor.dev/core/automation,
// Apache) in Node, reading a .pptx file's slides and applying the agent's operations to it.
//
// The slides are read from the engine's own package tree (blocks-pptx.mjs), which tells a field
// and an equation from typed text; the automation host, over the same store, makes the changes.
// Each operation is one or a few calls, and nothing is saved until every one has gone through, so
// a batch is all or nothing. The engine counts text its own way, and an offset in another count
// would change other words, so a text is edited only where the two agree (Deck.text).
//
// A batch names slides, shapes and rows as the file was read. What it answers as changed is named
// in the edited file's numbering.
import { createStoreAutomationHost } from '@pptx-editor.dev/core/automation';
import { PptxDocumentStore, readPptx } from '@pptx-editor.dev/core/store';
import { eachShape, paragraphText, parseRef, shapeAt, slideCount, slideOf } from './blocks-pptx.mjs';
import { escape, field, inline, paragraphLine, tableLine } from './markup.mjs';
import { Refusal, Rows, checkBatch as checked, label, nthPlace, quote } from './ops.mjs';
import { told } from './review.mjs';

const TEXT = (value) => typeof value === 'string' && !/[\r\n]/.test(value);
const REF = (value) => typeof value === 'string' && parseRef(value) !== null;
const SLIDE = (value) => typeof value === 'string' && /^s[1-9]\d{0,5}$/.test(value);
const INT = (least) => (value) => Number.isInteger(value) && value >= least;
const CELLS = (value) => Array.isArray(value) && value.length > 0 && value.every(TEXT);

// Each operation's fields, as ops.mjs has them. "after" of a slide is the slide it goes behind, "s0" for
// the front; "layout" is a layout's name, by default the one of the slide before it. A \v in a
// text is a line break within its paragraph.
const OPERATIONS = {
  replace_text: [['block', REF, true], ['find', (v) => TEXT(v) && v !== '', true], ['with', TEXT, true], ['nth', INT(1), false]],
  set_text: [['block', REF, true], ['text', TEXT, true]],
  set_cell: [['cell', REF, true], ['text', TEXT, true]],
  insert_row: [['table', REF, true], ['after', INT(-1), true], ['cells', CELLS, true]],
  delete_row: [['table', REF, true], ['row', INT(0), true]],
  set_notes: [['slide', SLIDE, true], ['text', TEXT, true]],
  add_slide: [['after', (v) => v === 's0' || SLIDE(v), true], ['layout', TEXT, false]],
  duplicate_slide: [['slide', SLIDE, true]],
  move_slide: [['slide', SLIDE, true], ['after', (v) => v === 's0' || SLIDE(v), true]],
  delete_slide: [['slide', SLIDE, true]],
};

/** ops.mjs's check with these operations. Notes are a text of several paragraphs, so set_notes
 * alone may hold line ends. */
export function checkBatch(ops) {
  const lined = (op) => op?.op === 'set_notes' && typeof op.text === 'string';
  checked(Array.isArray(ops) ? ops.map((op) => (lined(op) ? { ...op, text: op.text.replace(/\r\n?|\n/g, ' ') } : op)) : ops, OPERATIONS);
}

const named = (op, index) => label({ ...op, block: op.block ?? op.cell ?? op.table ?? op.slide ?? op.after }, index);

// Where the engine refuses what it is asked.
class EngineRefusal extends Error {
  constructor(operation, error) {
    super(`${operation}: ${error?.message ?? error?.code ?? 'refused'}`);
  }
}

export async function open(bytes) {
  return new Deck(bytes);
}

const shownOf = (part) => (part.kind === 'equation' ? '{equation}' : field(part.name, part.words));
const markupOf = ({ text, look, held }) => inline(text, look, held.map((part) => ({ at: part.start, end: part.end, shown: shownOf(part) })));
const what = (part) => (part.kind === 'equation' ? 'an equation' : `the field ${escape(part.name)}`);

class Deck {
  constructor(bytes) {
    const read = readPptx(new Uint8Array(bytes));
    if (!read.ok) throw new Refusal(`the PowerPoint editor cannot open the file: ${escape(JSON.stringify(read.error).slice(0, 200))}`);
    this.store = new PptxDocumentStore(read.pkg, { paragraphText });
    this.host = createStoreAutomationHost(this.store);
  }

  ask(operation) {
    const answer = this.host.execute({ operations: [operation] });
    const result = answer.results?.[0];
    if (result?.status !== 'ok') throw new EngineRefusal(operation.op, result?.error ?? answer.error);
    const { value } = result;
    return value && value.kind in value ? value[value.kind] : value;
  }

  export() {
    const saved = this.host.save();
    if (!saved.ok) throw new Error(`the PowerPoint editor cannot write the file: ${saved.error?.message ?? saved.reason ?? 'refused'}`);
    return saved.bytes;
  }

  /** The file's slides as the agent reads them, and their paragraphs for locate(). */
  walk() {
    const [lines, paragraphs] = [[], []];
    const count = slideCount(this.store.package);
    for (let index = 0; index < count; index += 1) {
      const top = index + 1;
      const slide = slideOf(this.store.package, index);
      const add = (ref, line, text = null) => lines.push({ ref, line, text, top });
      let para = 0;
      const words = (ref, one, style = null) => {
        add(ref, paragraphLine(ref, style, markupOf(one)), one.text);
        const equations = one.held.filter((part) => part.kind === 'equation').map((part) => [part.start, part.words]);
        paragraphs.push({ ref, text: one.text, atoms: new Map(equations), sec: index, para });
        para += 1;
      };
      add(`s${top}`, `s${top} slide${slide.hidden ? ' {hidden}' : ''} [${escape(slide.layout)}]`);
      for (const [ref, shape] of eachShape(slide.shapes, `s${top}.sh`)) {
        if (shape.kind === 'text') {
          shape.paragraphs.forEach((one, at) => words(`${ref}.p${at}`, one, shape.placeholder));
        } else if (shape.kind === 'table') {
          add(ref, tableLine(ref, shape.table.rows, shape.table.columns));
          shape.table.cells.forEach((row, r) => row.forEach((cell, c) => { if (cell) words(`${ref}.r${r}.c${c}`, cell); }));
        } else if (shape.kind === 'group') {
          add(ref, `${ref} group`);
        } else if (shape.kind !== 'line') {
          add(ref, `${ref} {${shape.kind}}`);
        }
      }
      if (slide.notes) words(`s${top}.n`, slide.notes);
    }
    return { lines, paragraphs, refs: count };
  }

  /** The comments in the deck, to be read only, as docx.mjs's review() gives a Word file's: by slide, on the
   * shape or the slide *block* names and the words *quote* there. PowerPoint tracks no changes. */
  review() {
    let count = 0;
    const said = ({ author, date, text }) => ({ id: `m${count++}`, author: author ?? '', date: date ?? '', text: told(text) });
    const comments = this.ask({ op: 'listSlides' }).flatMap((slide, index) => {
      const shapes = [...eachShape(slideOf(this.store.package, index).shapes, `s${index + 1}.sh`)];
      return this.ask({ op: 'readComments', slide }).map((comment) => {
        const { kind, shapeId, start, length } = comment.anchor;
        const [ref, shape] = shapes.find(([, { number }]) => shapeId !== undefined && number === shapeId) ?? [`s${index + 1}`];
        const words = kind === 'text' ? (shape?.paragraphs ?? []).map(({ text }) => text).join('\n').slice(start, start + length) : '';
        return { ...said(comment), resolved: comment.resolved === true, block: ref, quote: told(words), replies: comment.replies.map(said) };
      });
    });
    return { changes: [], comments, tracking: false };
  }

  /** Applies *ops*, all of them or none (a refusal leaves the deck unsaved). */
  edit(ops) {
    const handles = this.ask({ op: 'listSlides' });
    if (handles.length !== slideCount(this.store.package)) throw new Error('the PowerPoint editor counts the slides another way');
    this.read = handles.map((handle, index) => ({ handle, ref: `s${index + 1}`, tables: new Map() }));
    this.live = [...this.read];
    this.changed = new Map();
    ops.forEach((op, index) => {
      const at = named(op, index);
      try {
        this[op.op](op, { at, number: index + 1 });
      } catch (error) {
        if (error instanceof EngineRefusal) throw new Refusal(`${at}: the editor refused it: ${escape(error.message.slice(0, 200))}`);
        throw error;
      }
    });
    const order = new Map(this.live.map((slide, index) => [slide, index]));
    const blocks = [...this.changed.values()].filter(({ slide }) => order.has(slide))
      .map(({ slide, tail }) => [order.get(slide), `s${order.get(slide) + 1}${tail()}`]).sort(([a], [b]) => a - b);
    return { rewrites: [], blocks: [...new Set(blocks.map(([, ref]) => ref))] };
  }

  /** Notes that *tail* (".sh2.p0") of *slide* changed; a function where a row may still move. */
  touch(slide, tail = '') {
    const key = `${slide.handle.ref} ${typeof tail === 'function' ? this.changed.size : tail}`;
    this.changed.set(key, { slide, tail: typeof tail === 'function' ? tail : () => tail });
  }

  /** The slide *ref* names, as read; refuses one the file did not have or the batch deleted. */
  slide(number, at) {
    const slide = this.read[number - 1];
    if (!slide) throw new Refusal(`${at}: there is no slide s${number}`);
    if (slide.deletedBy !== undefined) throw new Refusal(`${at}: op ${slide.deletedBy} deleted slide s${number}`);
    return slide;
  }

  /** What stands on *slide* now. */
  now(slide) {
    return slideOf(this.store.package, this.live.indexOf(slide));
  }

  /** The shape *parts* names as it stands now, with the engine's handle for it. */
  shape(parts, at) {
    const slide = this.slide(parts.slide, at);
    const tail = `.sh${parts.shape.join('.')}`;
    const { shapes } = this.now(slide);
    const shape = shapeAt(shapes, parts.shape);
    if (!shape) throw new Refusal(`${at}: there is no shape s${parts.slide}${tail}`);
    if (shape.equation) throw new Refusal(`${at}: s${parts.slide}${tail} is an equation box, which can be changed in PowerPoint only`);
    if (!shape.engine) throw new Refusal(`${at}: s${parts.slide}${tail} is a drawing the editor cannot change`);
    // The engine lists a drawing's shapes without those it gives no handle.
    let [inside, handle] = [shapes, slide.handle];
    for (const place of parts.shape) {
      const list = this.ask({ op: 'listShapes', container: handle });
      const known = inside.filter((one) => one.engine);
      if (list.length !== known.length) throw new Refusal(`${at}: the editor counts the shapes of s${parts.slide} another way`);
      handle = list[known.indexOf(inside[place])];
      inside = inside[place].shapes;
    }
    return { slide, tail, shape, handle };
  }

  /**
   * The text *parts* names, a shape's paragraph or a cell: {slide, tail, text, held, start, write}.
   * *start* is where it begins in what the engine calls the text (a shape's paragraphs are one
   * text there, parted by \r).
   */
  text(ref, at) {
    const parts = parseRef(ref);
    if (!parts.shape) throw new Refusal(`${at}: name a paragraph or a cell, as ${ref}.sh1.p0`);
    if (parts.row !== undefined) return this.cell(parts, ref, at);
    const found = this.shape(parts, at);
    if (found.shape.kind === 'table') throw new Refusal(`${at}: ${ref} is a table: name a cell, as s${parts.slide}${found.tail}.r0.c0`);
    if (found.shape.kind !== 'text') throw new Refusal(`${at}: ${ref} holds no text`);
    if (parts.para === undefined) throw new Refusal(`${at}: name a paragraph of the shape, as ${ref}.p0`);
    const { paragraphs } = found.shape;
    const one = paragraphs[parts.para];
    if (!one) throw new Refusal(`${at}: there is no paragraph ${ref}`);
    this.agree({ shape: found.handle }, paragraphs.map(({ text }) => text).join('\r'), ref, at);
    const start = paragraphs.slice(0, parts.para).reduce((sum, { text }) => sum + text.length + 1, 0);
    return { slide: found.slide, tail: `${found.tail}.p${parts.para}`, ...one, start, where: { shape: found.handle } };
  }

  agree(where, text, ref, at) {
    if (this.ask({ op: 'readText', ...where }) !== text) throw new Refusal(`${at}: the editor counts the text of ${ref} another way than the file; change it in PowerPoint`);
  }

  /** The table *parts* names, with its rows as the batch has moved them. */
  table(parts, ref, at) {
    const found = this.shape(parts, at);
    if (found.shape.kind !== 'table') throw new Refusal(`${at}: ${ref} is not a table`);
    const { tables } = found.slide;
    if (!tables.has(found.tail)) tables.set(found.tail, new Rows(found.shape.table.rows));
    return { ...found, table: found.shape.table, rows: tables.get(found.tail) };
  }

  cell(parts, ref, at) {
    const name = `s${parts.slide}.sh${parts.shape.join('.')}`;
    const { slide, tail, table, rows, handle } = this.table(parts, name, at);
    const entry = rows.find(parts.row, at, name);
    const row = rows.position(entry);
    if (parts.col >= table.columns) throw new Refusal(`${at}: ${name} has no cell r${parts.row}.c${parts.col}`);
    const cell = table.cells[row][parts.col];
    // The engine would write a hidden cell's text into the one the merge shows.
    if (!cell) throw new Refusal(`${at}: a merge hides the cell ${ref}; name the first cell of the merge`);
    const where = { shape: handle, cell: { row, column: parts.col } };
    this.agree(where, cell.text, ref, at);
    const place = () => (entry.deletedBy === undefined ? `${tail}.r${rows.position(entry)}.c${parts.col}` : tail);
    return { slide, tail: place, ...cell, start: 0, where };
  }

  /** Writes *text* over [from, to) of the text *target* names, which keeps the look of the first
   * character written over. The engine gives typed text the look of what stands before it, so the
   * new text goes in behind that first character, which then goes. */
  write(target, from, to, text, at, ref) {
    const cut = target.held.find((part) => part.start < to && part.end > from);
    if (cut) throw new Refusal(`${at}: the text runs through ${what(cut)} in ${ref}`);
    const set = (start, length, words) => this.ask({ op: 'setText', ...target.where, span: { start: target.start + start, length }, text: words });
    const first = text && to > from && !/[\r\v]/.test(target.text[from]) ? String.fromCodePoint(target.text.codePointAt(from)).length : 0;
    set(from + first, to - from - first, text);
    if (first) set(from, first, '');
    this.touch(target.slide, target.tail);
  }

  replace_text(op, { at }) {
    const parts = parseRef(op.block);
    const target = parts.notes ? this.notes(parts, at) : this.text(op.block, at);
    const place = nthPlace(target.text, op.find, op.nth ?? 1);
    if (!place) throw new Refusal(`${at}: ${quote(op.find)} is not in the block${(op.nth ?? 1) > 1 ? ` ${op.nth} times` : ''}`);
    if (parts.notes) this.setNotes(target, target.text.slice(0, place[0]) + op.with + target.text.slice(place[1]), at);
    else this.write(target, place[0], place[1], op.with, at, op.block);
  }

  set_text(op, { at }) {
    if (parseRef(op.block).notes) throw new Refusal(`${at}: write the notes with set_notes`);
    const target = this.text(op.block, at);
    this.write(target, 0, target.text.length, op.text, at, op.block);
  }

  set_cell(op, { at }) {
    if (parseRef(op.cell).row === undefined) throw new Refusal(`${at}: set_cell names a cell, as s4.sh1.r2.c1`);
    this.set_text({ block: op.cell, text: op.text }, { at });
  }

  tableNamed(ref, at) {
    const parts = parseRef(ref);
    if (!parts.shape || parts.para !== undefined || parts.row !== undefined) throw new Refusal(`${at}: ${ref} is not a table`);
    return this.table(parts, ref, at);
  }

  insert_row(op, { at }) {
    const { slide, tail, table, rows, handle } = this.tableNamed(op.table, at);
    if (op.cells.length !== table.columns) throw new Refusal(`${at}: ${op.table} has ${table.columns} columns, not ${op.cells.length}`);
    const after = op.after === -1 ? null : rows.find(op.after, at, op.table);
    const added = {};
    rows.insertAfter(after, added);
    const row = rows.position(added);
    this.ask({ op: 'insertTableRows', shape: handle, index: row, count: 1 });
    const cells = shapeAt(this.now(slide).shapes, parseRef(op.table).shape).table.cells[row];
    op.cells.forEach((text, column) => {
      if (!text) return;
      if (!cells[column]) throw new Refusal(`${at}: a merge hides cell ${column} of the new row; leave its text empty`);
      this.ask({ op: 'setTableCell', shape: handle, row, column, text });
    });
    this.touch(slide, tail);
  }

  delete_row(op, { at, number }) {
    const { slide, tail, rows, handle } = this.tableNamed(op.table, at);
    const row = rows.find(op.row, at, op.table);
    // The engine takes the whole table away with its last row.
    if (rows.live.length === 1) throw new Refusal(`${at}: it is the only row of ${op.table}`);
    this.ask({ op: 'deleteTableRows', shape: handle, index: rows.position(row), count: 1 });
    rows.remove(row, number);
    this.touch(slide, tail);
  }

  notes(parts, at) {
    const slide = this.slide(parts.slide, at);
    const { notes } = this.now(slide);
    if (!notes) throw new Refusal(`${at}: slide s${parts.slide} has no notes, and a save cannot give a slide its first ones yet; write them in PowerPoint`);
    return { slide, ...notes };
  }

  /** Writes a slide's notes; the engine changes only the parts of the text that differ. */
  setNotes({ slide, text: before, held }, text, at) {
    if (text === before) return;
    // The engine would make plain text of a field it writes over, and does not count an equation.
    if (held.length) throw new Refusal(`${at}: the notes hold ${what(held[0])}; change them in PowerPoint`);
    if (before !== '' && this.ask({ op: 'readSlideNotes', slide: slide.handle }) !== before) {
      throw new Refusal(`${at}: the editor counts the text of the notes another way than the file; change them in PowerPoint`);
    }
    this.ask({ op: 'setSlideNotes', slide: slide.handle, text });
    this.touch(slide, '.n');
  }

  set_notes(op, { at }) {
    this.setNotes(this.notes(parseRef(op.slide), at), op.text.replace(/\r\n?/g, '\n'), at);
  }

  /** Where a slide goes that is put behind *after* ("s3", or "s0" for the front): behind what the batch
   * has already put there, so that slides added one by one stand in that order. */
  behind(after, at) {
    const anchor = after === 's0' ? null : this.slide(parseRef(after).slide, at);
    let place = anchor ? this.live.indexOf(anchor) + 1 : 0;
    while (this.live[place]?.behind === after) place += 1;
    return place;
  }

  /** The slides must stand in the engine as they do here, or later refs would name others. */
  settled() {
    const order = this.ask({ op: 'listSlides' }).map(({ ref }) => ref).join();
    if (order !== this.live.map(({ handle }) => handle.ref).join()) throw new Error('the PowerPoint editor put a slide elsewhere');
  }

  add(place, handle, behind) {
    const slide = { handle, behind, tables: new Map() };
    this.live.splice(place, 0, slide);
    this.settled();
    this.touch(slide);
  }

  add_slide(op, { at }) {
    const place = this.behind(op.after, at);
    const beside = this.ask({ op: 'readSlide', slide: this.live[Math.max(0, place - 1)].handle });
    const layout = op.layout === undefined || op.layout === null ? beside.layout : this.layout(op.layout, beside.master, at);
    if (!layout) throw new Refusal(`${at}: the slide before it has no layout; name one`);
    this.add(place, this.ask({ op: 'addSlide', index: place, layout }), op.after);
  }

  /** The layout named *name*: of *master* where it has one, else the only one of the deck. */
  layout(name, master, at) {
    const all = this.ask({ op: 'listMasters' }).flatMap((one) => this.ask({ op: 'listLayouts', master: one })
      .map((handle) => ({ handle, own: one.ref === master?.ref, name: this.ask({ op: 'readLayout', layout: handle }).name })));
    const same = all.filter((one) => one.name === name);
    const found = same.some((one) => one.own) ? same.filter((one) => one.own) : same;
    if (found.length > 1) throw new Refusal(`${at}: ${found.length} layouts are named ${escape(quote(name))}`);
    if (!found.length) {
      const names = [...new Set(all.map((one) => `[${escape(one.name.slice(0, 60))}]`))].slice(0, 40).join(', ');
      throw new Refusal(`${at}: there is no layout ${escape(quote(name))}; the deck has ${names || 'none'}`);
    }
    return found[0].handle;
  }

  duplicate_slide(op, { at }) {
    const slide = this.slide(parseRef(op.slide).slide, at);
    this.add(this.live.indexOf(slide) + 1, this.ask({ op: 'duplicateSlide', slide: slide.handle }), op.slide);
  }

  move_slide(op, { at }) {
    const slide = this.slide(parseRef(op.slide).slide, at);
    if (op.after === op.slide) throw new Refusal(`${at}: a slide cannot go behind itself`);
    if (op.after !== 's0') this.slide(parseRef(op.after).slide, at);
    this.live.splice(this.live.indexOf(slide), 1);
    const place = this.behind(op.after, at);
    this.live.splice(place, 0, slide);
    slide.behind = op.after;
    this.ask({ op: 'moveSlide', slide: slide.handle, index: place });
    this.settled();
    this.touch(slide);
  }

  delete_slide(op, { at, number }) {
    const slide = this.slide(parseRef(op.slide).slide, at);
    if (this.live.length === 1) throw new Refusal(`${at}: it is the deck's only slide`);
    this.ask({ op: 'deleteSlide', slide: slide.handle });
    this.live.splice(this.live.indexOf(slide), 1);
    slide.deletedBy = number;
    this.settled();
  }
}
