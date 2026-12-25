// The Hangul host: rhwp's HwpDocument (@rhwp/core) in Node, walking a .hwpx file's blocks and
// applying the agent's operations to it.
//
// rhwp numbers a section's paragraphs from 0 and inserts a paragraph BEFORE the index it is
// given; its control chain (getControls) numbers paragraphs across sections. A table is a control
// in a body paragraph, its cells counted row by row (a merged cell once) and reached by a path
// of {controlIndex, cellIndex, cellParaIndex}. rhwp has no check-box call: a check box is set by
// html-mcp's own writer after the splice (a Rewrite), as PR 3 sets one.
import fs from 'node:fs';
import init, { HwpDocument } from '@rhwp/core';
import { blocksOf, paragraphsOf, path } from './blocks-hwp.mjs';
import { checkbox, escape, field, inline, paragraphLine, pictureOf, sourceOf, tableLine } from './markup.mjs';
import { Blocks, Refusal, Rows, label, nthPlace, parseRef, quote } from './ops.mjs';
import { entries, memosOf, threadOf } from './review.mjs';
import { attribute, readParts, unescape } from './zip.mjs';

// rhwp measures text through this when it lays a page out; Node has no canvas. A rough metric
// (CJK 1 em, others 0.55 em), as the probe sets it: layout caches differ from Hangul's, and the
// splice leaves those caches as the file had them.
globalThis.measureTextWidth = (font, text) => {
  const size = /([\d.]+)px/.exec(font);
  const px = size ? parseFloat(size[1]) : 13.33;
  let width = 0;
  for (const ch of text) width += (ch.codePointAt(0) > 0x2e80 ? 1 : 0.55) * px;
  return width;
};

let started = null;

export async function open(bytes) {
  started ??= init({ module_or_path: fs.readFileSync(new URL('./rhwp_bg.wasm', import.meta.url)) });
  await started;
  return new Hangul(bytes);
}

/** rhwp's answer as an object; an answer that says it failed, as an error. */
function answered(value, what) {
  let answer = value;
  if (typeof value === 'string') {
    try { answer = JSON.parse(value); } catch { return value; }
  }
  if (answer && typeof answer === 'object' && answer.ok === false) throw new Error(`${what}: ${answer.error ?? 'refused'}`);
  return answer;
}

const json = (value) => JSON.parse(value);
const OBJECTS = { chart: '{chart}', equation: '{equation}' };
// What getControlCodes lists inside a cell or a header line (Hangul's names for its controls),
// and how the markup shows each; a 누름틀 there is shown from the field list.
const CODES = { 그림: '{picture}', '그림(묶음내)': '{picture}', 차트: '{chart}', 수식: '{equation}', 각주: '{footnote}',
  미주: '{footnote}', '양식 개체': '{form}', 표: '{table}', OLE: '{drawing}', 그리기: '{drawing}', 직선: '{drawing}',
  사각형: '{drawing}', 타원: '{drawing}', 호: '{drawing}', 다각형: '{drawing}', 곡선: '{drawing}', 묶음: '{drawing}' };
const TRACKED = 'a Hangul file takes no tracked changes here';
// The operations of a batch a Hangul file does not take, and why.
const LACKS = { propose_replace: TRACKED, propose_insert: TRACKED, propose_delete: TRACKED, decide_changes: TRACKED,
  resolve_in_file: 'a Hangul memo cannot be resolved; answer or delete it' };
const PLAIN = () => ({ bold: false, italic: false, underline: false });

/** Where a control code or a field stands, as one key: a body paragraph, a cell's paragraph of a
 * table in a body paragraph, or a header or footer line (null for anything deeper). */
function codeKey(code) {
  const [step, ...deeper] = code.path ?? [];
  if (!step) return `b:${code.section}:${code.para}`;
  if (deeper.length) return null;
  if (step.area === 'cell') return `c:${code.section}:${code.para}:${step.controlIndex}:${step.cellIndex}:${step.cellParaIndex}`;
  if (step.area === 'header' || step.area === 'footer') return `h:${code.section}:${step.area === 'header'}:${step.applyTo}:${step.cellParaIndex}`;
  return null;
}

function fieldKey(found) {
  const at = found.location ?? {};
  const [step, ...deeper] = at.path ?? [];
  if (!step) return `b:${at.sectionIndex}:${at.paraIndex}`;
  if (deeper.length || step.type !== 'cell') return null;
  return `c:${at.sectionIndex}:${at.paraIndex}:${step.controlIndex}:${step.cellIndex}:${step.paraIndex}`;
}

/** The key of a text operation's target (see paragraph()), as codeKey and fieldKey make it. */
function targetKey(target) {
  if (target.where === 'body') return `b:${target.sec}:${target.para}`;
  if (target.where === 'line') return `h:${target.sec}:${target.header}:${target.applyTo}:${target.para}`;
  const [step] = JSON.parse(target.path);
  return `c:${target.sec}:${target.para}:${step.controlIndex}:${step.cellIndex}:${step.cellParaIndex}`;
}

/**
 * Each 누름틀's guide (its Direction) and whether it was filled, by field id, from the file's
 * sections: rhwp reads the guide Hangul shows in an empty field as the field's value. A field
 * not filled (dirty is not 1) whose text is its guide is empty, as PR 3's importer reads it.
 */
function guides(bytes) {
  const found = new Map();
  for (const section of readParts(bytes, (name) => /^Contents\/section\d+\.xml$/.test(name)).values()) {
    for (const begin of section.matchAll(/<(?:\w+:)?fieldBegin\b([^>]*?)(\/>|>([\s\S]*?)<\/(?:\w+:)?fieldBegin>)/g)) {
      const direction = /<(?:\w+:)?stringParam\b[^>]*name="Direction"[^>]*>([^<]*)</.exec(begin[3] ?? '');
      found.set(attribute(` ${begin[1]}`, 'id'), { guide: direction ? unescape(direction[1]).trim() : null,
        filled: attribute(` ${begin[1]}`, 'dirty') === '1' });
    }
  }
  return found;
}

class Hangul {
  constructor(bytes) {
    this.doc = new HwpDocument(new Uint8Array(bytes));
    this.guides = guides(bytes);
  }

  export() {
    return this.doc.exportHwpx();
  }

  text(sec, para) {
    return this.doc.getTextRange(sec, para, 0, this.doc.getParagraphLength(sec, para));
  }

  /** {bold, italic, underline} of each character of a paragraph, from its shape runs. */
  looks(runs, at) {
    const shapes = new Map();
    const looks = [];
    for (const run of runs) {
      if (!shapes.has(run.charShapeId)) {
        const shape = json(at(run.startOffset));
        shapes.set(run.charShapeId, { bold: !!shape.bold, italic: !!shape.italic, underline: !!shape.underline });
      }
      for (let index = run.startOffset; index < run.endOffset; index += 1) looks[index] = shapes.get(run.charShapeId);
    }
    const plain = { bold: false, italic: false, underline: false };
    return (index) => looks[index] ?? plain;
  }

  /** The 누름틀 of the file as marks, by where each stands (fieldKey). A field not filled whose
   * text is its guide reads as empty, as PR 3's importer reads it. */
  fieldsByKey() {
    const found = new Map();
    for (const one of json(this.doc.getFieldList())) {
      const key = fieldKey(one);
      if (one.fieldType !== 'clickhere' || key === null) continue;
      const guide = this.guides.get(String(one.fieldId));
      const value = guide && !guide.filled && guide.guide !== null && String(one.value).trim() === guide.guide ? '' : one.value;
      if (!found.has(key)) found.set(key, []);
      found.get(key).push({ at: one.startCharIdx, end: one.endCharIdx, shown: field(one.name, value), name: one.name });
    }
    return found;
  }

  /** The controls inside cells and header lines, by where each stands (codeKey). */
  codesByKey() {
    const found = new Map();
    for (const code of json(this.doc.getControlCodes(JSON.stringify(Object.keys(CODES))))) {
      const key = codeKey(code);
      if (key === null || key.startsWith('b:')) continue;
      if (!found.has(key)) found.set(key, []);
      found.get(key).push(code);
    }
    return found;
  }

  /** How the markup shows a control in a cell or a header line: a cell's picture with its source. */
  shownAt({ kind, path: at, section, para, control }) {
    if (kind !== '그림' || at[0].area !== 'cell') return CODES[kind];
    return pictureOf(sourceOf(json(this.doc.getCellPicturePropertiesByPath(section, para, JSON.stringify(at), control)).description));
  }

  /** The file's blocks as the agent reads them, and what an edit needs to find each. */
  walk() {
    const doc = this.doc;
    const found = blocksOf(doc);
    const objects = new Map(json(doc.getObjects()).map((object) => [`${object.para}:${object.controlIndex}`, object.kind]));
    const fields = this.fieldsByKey();
    const codes = this.codesByKey();
    const marksAt = (key) => [...(codes.get(key) ?? []).map((code) => ({ at: code.offset, end: code.offset, shown: this.shownAt(code) })),
      ...(fields.get(key) ?? [])];
    const blocks = [];
    const lines = [];
    const forms = [];
    const top = [];
    const bottom = [];
    this.lines = new Map(found.lines.map(({ ref, sec, header, applyTo, para }) => [ref, { sec, header, applyTo, para }]));
    for (const { ref, sec, header, applyTo, para, text } of found.lines) {
      const markup = inline(text, PLAIN, marksAt(`h:${sec}:${header}:${applyTo}:${para}`));
      (header ? top : bottom).push({ ref, line: paragraphLine(ref, null, markup), text, top: null });
    }

    found.blocks.forEach(({ ref, sec, para, global, controls: own, text, table }, index) => {
      const entry = { kind: table ? 't' : 'p', sec, settings: own.some((control) => control.ctrlId === 'secd') };
      const marks = [];
      const positions = own.length ? json(doc.getControlTextPositions(sec, para)) : [];
      for (const control of own) {
        const at = positions[control.controlIndex] ?? 0;
        let shown = null;
        if (control.ctrlId === 'tbl' && control !== table.tables[0]) shown = '{table}';
        else if (control.ctrlId === 'fn' || control.ctrlId === 'en') shown = '{footnote}';
        else if (control.ctrlId === 'eqed') shown = '{equation}';
        else if (control.ctrlId === 'gso' && objects.get(`${global}:${control.controlIndex}`) === 'picture') {
          shown = pictureOf(sourceOf(json(doc.getPictureProperties(sec, para, control.controlIndex)).description));
        } else if (control.ctrlId === 'gso') shown = OBJECTS[objects.get(`${global}:${control.controlIndex}`)] ?? '{drawing}';
        else if (control.ctrlId === 'form') {
          const form = json(doc.getFormValue(sec, para, control.controlIndex));
          const name = form.caption || form.name || '';
          if (form.formType === 'CheckBox' || form.formType === 'RadioButton') {
            shown = checkbox(name, Number(form.value) === 1);
            forms.push({ entry, names: [form.caption, form.name].filter(Boolean) });
          } else {
            shown = field(name, form.text ?? '');
          }
        }
        if (shown !== null) marks.push({ at, end: at, shown });
      }
      marks.push(...(fields.get(`b:${sec}:${para}`) ?? []));
      const style = json(doc.getStyleAt(sec, para)).name ?? '';
      const looks = this.looks(json(doc.getCharShapeRuns(sec, para, 0, text.length)), (at) => doc.getCharPropertiesAt(sec, para, at));
      const markup = inline(text, looks, marks);
      if (table) {
        const { control } = table;
        entry.control = control;
        entry.rows = new Rows(table.rows);
        lines.push({ ref, line: tableLine(ref, table.rows, table.cols, style, markup), text: markup.trim() ? text : null, top: index });
        for (const { ref: cellRef, cell, inner, text: words } of table.cells) {
          const at = path(control, cell, inner);
          const cellLooks = this.looks(json(doc.getCharShapeRunsInCellByPath(sec, para, at, 0, [...words].length)),
            (offset) => doc.getCellCharPropertiesAtByPath(sec, para, at, offset));
          const cellMarks = marksAt(`c:${sec}:${para}:${control}:${cell}:${inner}`);
          lines.push({ ref: cellRef, line: paragraphLine(cellRef, null, inline(words, cellLooks, cellMarks)), text: words, top: index });
        }
      } else {
        lines.push({ ref, line: paragraphLine(ref, style, markup), text, top: index });
      }
      blocks.push(entry);
    });
    return { blocks, lines: [...top, ...lines, ...bottom], paragraphs: paragraphsOf(found), forms, refs: blocks.length };
  }

  /** Where *entry* stands now in its section. */
  static local(blocks, entry) {
    let count = 0;
    for (const other of blocks.live) {
      if (other === entry) return count;
      if (other.sec === entry.sec) count += 1;
    }
    throw new Error('the block is gone');
  }

  /** The cell at *row*, *col* of the table *entry* now, by its cellIndex, or -1. */
  cellAt(blocks, entry, row, col) {
    const para = Hangul.local(blocks, entry);
    const size = json(this.doc.getTableDimensions(entry.sec, para, entry.control));
    for (let cell = 0; cell < size.cellCount; cell += 1) {
      const where = json(this.doc.getCellInfoByPath(entry.sec, para, path(entry.control, cell)));
      if (where.row === row && where.col === col) return cell;
    }
    return -1;
  }

  /** The cells of row *row* of the table *entry* now, in column order, by cellIndex. */
  rowCells(blocks, entry, row) {
    const para = Hangul.local(blocks, entry);
    const size = json(this.doc.getTableDimensions(entry.sec, para, entry.control));
    const cells = [];
    for (let cell = 0; cell < size.cellCount; cell += 1) {
      const where = json(this.doc.getCellInfoByPath(entry.sec, para, path(entry.control, cell)));
      if (where.row === row) cells.push({ cell, col: where.col });
    }
    return cells.sort((a, b) => a.col - b.col).map(({ cell }) => cell);
  }

  /** The paragraph *ref* names for a text operation: in the body, in a cell, or a header line. */
  paragraph(blocks, ref, at) {
    const parts = parseRef(ref);
    if (parts.kind === 'h' || parts.kind === 'f') {
      const line = this.lines.get(ref);
      if (!line) throw new Refusal(`${at}: there is no line ${ref}`);
      return { where: 'line', ref, ...line };
    }
    const entry = blocks.find(`${parts.kind}${parts.index}`, at);
    if (parts.row === undefined) {
      if (entry.kind === 't') throw new Refusal(`${at}: ${ref} is a table: name a paragraph of a cell, as ${ref}.r0.c0.p0`);
      return { where: 'body', entry, sec: entry.sec, para: Hangul.local(blocks, entry) };
    }
    if (parts.para === undefined) throw new Refusal(`${at}: name a paragraph of the cell, as ${ref}.p0`);
    const row = entry.rows.find(parts.row, at, `t${parts.index}`);
    const cell = this.cellAt(blocks, entry, entry.rows.position(row), parts.col);
    if (cell < 0) throw new Refusal(`${at}: t${parts.index} has no cell r${parts.row}.c${parts.col}`);
    const para = Hangul.local(blocks, entry);
    if (parts.para >= this.doc.getCellParagraphCountByPath(entry.sec, para, path(entry.control, cell))) {
      throw new Refusal(`${at}: there is no paragraph ${ref}`);
    }
    return { where: 'cell', entry, sec: entry.sec, para, path: path(entry.control, cell, parts.para) };
  }

  textOf(target) {
    const doc = this.doc;
    if (target.where === 'body') return this.text(target.sec, target.para);
    if (target.where === 'cell') {
      return doc.getTextInCellByPath(target.sec, target.para, target.path, 0, doc.getCellParagraphLengthByPath(target.sec, target.para, target.path));
    }
    return json(doc.getHeaderFooterParaInfo(target.sec, target.header, target.applyTo, target.para)).text ?? '';
  }

  /** Refuses replacing [start, end) of a paragraph (in the body, a cell or a header line) when
   * that would cut a field or remove an object (a picture, a box, a note): a field is changed
   * only inside its own text. rhwp's text calls take an object out with the text around it (a
   * header line's picture went with a replaced range); one at either end of the range stays. */
  guard(target, start, end, at, ref) {
    const key = targetKey(target);
    for (const found of this.fieldsByKey().get(key) ?? []) {
      const overlaps = start < found.end && end > found.at;
      if (overlaps && !(found.at <= start && end <= found.end)) {
        throw new Refusal(`${at}: the text runs into the field ${escape(found.name)} in ${ref}; change the field with set_field`);
      }
    }
    const places = target.where === 'body' ? json(this.doc.getControlTextPositions(target.sec, target.para))
      : (this.codesByKey().get(key) ?? []).map((code) => code.offset);
    if (places.some((place) => start < place && place < end)) {
      throw new Refusal(`${at}: the text runs through an object in ${ref} (a picture, a box or a note)`);
    }
  }

  replace(target, start, end, text) {
    const doc = this.doc;
    if (target.where === 'body') {
      answered(doc.replaceText(target.sec, target.para, start, end - start, text), 'replaceText');
    } else if (target.where === 'cell') {
      if (end > start) answered(doc.deleteTextInCellByPath(target.sec, target.para, target.path, start, end - start), 'deleteTextInCellByPath');
      if (text) answered(doc.insertTextInCellByPath(target.sec, target.para, target.path, start, text), 'insertTextInCellByPath');
    } else {
      answered(doc.replaceRangeInHeaderFooter(target.sec, target.header, target.applyTo, target.para, start, target.para, end, text),
        'replaceRangeInHeaderFooter');
    }
  }

  changed(blocks, target) {
    if (target.where === 'line') blocks.lines.add(target.ref);
    else blocks.changed.add(target.entry);
  }

  /** The file's memos, as the review job answers them. Its tracked changes rhwp does not name. */
  review() {
    return { changes: [], comments: entries(memosOf(this.doc, paragraphsOf(blocksOf(this.doc)))), tracking: false };
  }

  /** Applies *ops*, all of them or none (a refusal leaves the document unexported). Memos are signed
   * *author*. */
  edit(ops, author) {
    ops.forEach((op, index) => {
      if (Object.hasOwn(LACKS, op.op)) throw new Refusal(`${label(op, index)}: ${LACKS[op.op]}`);
    });
    const walked = this.walk();
    const blocks = new Blocks(walked.blocks);
    const rewrites = [];
    const comments = ops.some((op) => op.comment) ? memosOf(this.doc, walked.paragraphs) : [];
    ops.forEach((op, index) => {
      const at = label(op, index);
      try {
        this[op.op](op, { at, blocks, rewrites, walked, comments, author, number: index + 1 });
      } catch (error) {
        if (error instanceof Refusal) throw error;
        throw new Refusal(`${at}: the editor refused it: ${String(error?.message ?? error).slice(0, 200)}`);
      }
    });
    return { rewrites, blocks: blocks.changedRefs(), places: blocks.places() };
  }

  replace_text(op, { at, blocks }) {
    const target = this.paragraph(blocks, op.block, at);
    const place = nthPlace(this.textOf(target), op.find, op.nth ?? 1);
    if (!place) throw new Refusal(`${at}: ${quote(op.find)} is not in the block${(op.nth ?? 1) > 1 ? ` ${op.nth} times` : ''}`);
    this.guard(target, place[0], place[1], at, op.block);
    this.replace(target, place[0], place[1], op.with);
    this.changed(blocks, target);
  }

  set_text(op, { at, blocks }) {
    const target = this.paragraph(blocks, op.block, at);
    const length = this.textOf(target).length;
    this.guard(target, 0, length, at, op.block);
    this.replace(target, 0, length, op.text);
    this.changed(blocks, target);
  }

  insert_paragraph(op, { at, blocks }) {
    const parts = parseRef(op.after);
    if (parts.row !== undefined || parts.kind === 'h' || parts.kind === 'f') {
      throw new Refusal(`${at}: a paragraph goes after a block of the body, as b12 or t13`);
    }
    const anchor = blocks.find(op.after, at);
    const entry = { kind: 'p', sec: anchor.sec, settings: false };
    const place = Hangul.local(blocks, blocks.held[blocks.upTo(anchor.added ?? anchor) - 1]) + 1;
    answered(this.doc.insertParagraph(anchor.sec, place), 'insertParagraph');
    if (op.text) answered(this.doc.insertText(anchor.sec, place, 0, op.text), 'insertText');
    blocks.insertAfter(anchor, entry);
  }

  insert_blocks(op, { at, blocks, number }) {
    blocks.reserve(blocks.anchor(op.after, at), number - 1);
  }

  insert_picture(op, context) {
    this.insert_blocks(op, context);
  }

  replace_picture(op, { at, blocks, number }) {
    if (!['h', 'f'].includes(parseRef(op.block).kind)) this.paragraph(blocks, op.block, at);
    blocks.picture(op.block, number - 1, at);
  }

  delete_block(op, { at, blocks, number }) {
    const parts = parseRef(op.block);
    if (parts.row !== undefined || parts.kind === 'h' || parts.kind === 'f') {
      throw new Refusal(`${at}: delete_block takes a block of the body, as b12 or t13`);
    }
    const entry = blocks.find(op.block, at);
    if (entry.settings) throw new Refusal(`${at}: ${op.block} holds the section's settings (its page, header and footer)`);
    answered(this.doc.deleteParagraph(entry.sec, Hangul.local(blocks, entry)), 'deleteParagraph');
    blocks.remove(entry, number);
  }

  table(blocks, ref, at) {
    const parts = parseRef(ref);
    if (parts.kind !== 't' || parts.row !== undefined) throw new Refusal(`${at}: ${ref} is not a table`);
    return blocks.find(ref, at);
  }

  set_cell(op, { at, blocks }) {
    const parts = parseRef(op.cell);
    if (parts.kind !== 't' || parts.row === undefined || parts.para !== undefined) {
      throw new Refusal(`${at}: set_cell names a cell, as t13.r2.c1`);
    }
    const entry = blocks.find(`t${parts.index}`, at);
    const row = entry.rows.find(parts.row, at, `t${parts.index}`);
    const cell = this.cellAt(blocks, entry, entry.rows.position(row), parts.col);
    if (cell < 0) throw new Refusal(`${at}: t${parts.index} has no cell r${parts.row}.c${parts.col}`);
    const para = Hangul.local(blocks, entry);
    const count = this.doc.getCellParagraphCountByPath(entry.sec, para, path(entry.control, cell));
    if (count !== 1) throw new Refusal(`${at}: the cell holds ${count} paragraphs; set each with set_text, as ${op.cell}.p0`);
    const target = { where: 'cell', entry, sec: entry.sec, para, path: path(entry.control, cell) };
    const length = this.textOf(target).length;
    this.guard(target, 0, length, at, op.cell);
    this.replace(target, 0, length, op.text);
    blocks.changed.add(entry);
  }

  insert_row(op, { at, blocks }) {
    const entry = this.table(blocks, op.table, at);
    const after = op.after === -1 ? null : entry.rows.find(op.after, at, op.table);
    const below = entry.rows.below(after);
    const para = Hangul.local(blocks, entry);
    const place = below === null ? 0 : entry.rows.position(below);
    answered(this.doc.insertTableRow(entry.sec, para, entry.control, place, below !== null), 'insertTableRow');
    const row = below === null ? 0 : place + 1;
    entry.rows.insertAfter(after, {});
    const cells = this.rowCells(blocks, entry, row);
    if (op.cells.length > cells.length) throw new Refusal(`${at}: the new row of ${op.table} has ${cells.length} cells, not ${op.cells.length}`);
    op.cells.forEach((text, column) => {
      const target = { where: 'cell', entry, sec: entry.sec, para, path: path(entry.control, cells[column]) };
      this.replace(target, 0, this.textOf(target).length, text);
    });
    blocks.changed.add(entry);
  }

  delete_row(op, { at, blocks, number }) {
    const entry = this.table(blocks, op.table, at);
    const row = entry.rows.find(op.row, at, op.table);
    answered(this.doc.deleteTableRow(entry.sec, Hangul.local(blocks, entry), entry.control, entry.rows.position(row)), 'deleteTableRow');
    entry.rows.remove(row, number);
    blocks.changed.add(entry);
  }

  set_field(op, { at, blocks }) {
    const named = json(this.doc.getFieldList()).filter((found) => found.name === op.name);
    if (!named.length) throw new Refusal(`${at}: there is no field ${quote(op.name)}`);
    answered(this.doc.setFieldValueByName(op.name, op.value), 'setFieldValueByName');
    for (const found of named) {
      const entry = blocks.live.filter((other) => other.sec === found.location?.sectionIndex)[found.location?.paraIndex];
      if (entry) blocks.changed.add(entry);
    }
  }

  set_checkbox(op, { at, blocks, rewrites, walked }) {
    const boxes = walked.forms.filter((form) => form.names.includes(op.name));
    if (!boxes.length) throw new Refusal(`${at}: there is no check box ${quote(op.name)}`);
    if (boxes.length > 1) throw new Refusal(`${at}: ${boxes.length} check boxes are named ${quote(op.name)}`);
    if (boxes[0].entry.deletedBy !== undefined) throw new Refusal(`${at}: op ${boxes[0].entry.deletedBy} deleted it`);
    rewrites.push({ kind: 'checkbox', name: op.name, checked: op.checked });
    blocks.changed.add(boxes[0].entry);
  }

  format(op, { at, blocks }) {
    const target = this.paragraph(blocks, op.block, at);
    if (target.where === 'line') throw new Refusal(`${at}: format takes a paragraph of the body or of a cell`);
    const text = this.textOf(target);
    const place = op.find === undefined || op.find === null ? [0, text.length] : nthPlace(text, op.find, 1);
    if (!place) throw new Refusal(`${at}: ${quote(op.find)} is not in the block`);
    if (place[1] === place[0]) throw new Refusal(`${at}: ${op.block} holds no text`);
    const look = {};
    for (const key of ['bold', 'italic', 'underline']) if (typeof op[key] === 'boolean') look[key] = op[key];
    if (op.color) look.textColor = op.color.toUpperCase();
    if (op.size) look.fontSize = Math.round(op.size * 100);
    const shape = JSON.stringify(look);
    if (target.where === 'body') answered(this.doc.applyCharFormat(target.sec, target.para, place[0], place[1], shape), 'applyCharFormat');
    else answered(this.doc.applyCharFormatInCellByPath(target.sec, target.para, target.path, place[0], place[1], shape), 'applyCharFormatInCellByPath');
    this.changed(blocks, target);
  }

  comment_in_file(op, { at, blocks, author }) {
    const target = this.paragraph(blocks, op.block, at);
    if (target.where === 'line') throw new Refusal(`${at}: Hangul puts no memo in a header or footer`);
    const place = nthPlace(this.textOf(target), op.find, op.nth ?? 1);
    if (!place) throw new Refusal(`${at}: ${quote(op.find)} is not in the block${(op.nth ?? 1) > 1 ? ` ${op.nth} times` : ''}`);
    const memo = JSON.stringify({ author: op.author ?? author, text: op.text });
    let made;
    try {
      if (target.where === 'body') made = answered(this.doc.insertMemo(target.sec, target.para, place[0], place[1], memo), 'insertMemo');
      else made = answered(this.doc.insertMemoByPath(target.sec, target.para, target.path, place[0], place[1], memo), 'insertMemoByPath');
    } catch (error) {
      if (String(error).includes('memo_overlap')) throw new Refusal(`${at}: these words already carry a memo`);
      throw error;
    }
    for (const reply of op.replies ?? []) answered(this.doc.insertMemoReply(made.id, JSON.stringify(reply)), 'insertMemoReply');
    this.changed(blocks, target);
  }

  reply_in_file(op, { at, blocks, comments, author }) {
    const { root } = threadOf(comments, op.comment, at);
    answered(this.doc.insertMemoReply(root.handle, JSON.stringify({ author, text: op.text })), 'insertMemoReply');
    if (root.block) blocks.touch(root.block);
  }

  delete_comment(op, { at, blocks, comments, number }) {
    const { root, comment } = threadOf(comments, op.comment, at);
    answered(this.doc.removeMemo(comment.handle), 'removeMemo');
    comment.doneBy = number;
    if (root.block) blocks.touch(root.block);
  }
}
