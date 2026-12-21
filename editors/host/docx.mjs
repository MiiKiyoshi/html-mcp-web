// The Word host: eigenpal's headless automation host (@docx-editor.dev/core/automation, Apache)
// in Node, walking a .docx file's blocks and applying the agent's operations to it.
//
// eigenpal names everything by handle, and a handle stays with its paragraph, row or table
// while other parts of the document change. Its text offsets are those of the "model" text, in
// which a field, a picture or another atom is one U+FFFC. A row insertion or deletion must be
// alone in an execute call; each operation here is one call, and nothing is saved until every
// one has gone through, so a batch is still all or nothing.
import { createServerAutomationHost } from '@docx-editor.dev/core/automation';
import { XMLParser } from 'fast-xml-parser';
import { checkbox, escape, field, inline, paragraphLine, tableLine } from './markup.mjs';
import { Blocks, Refusal, Rows, label, nthPlace, parseRef, quote } from './ops.mjs';
import { readParts } from './zip.mjs';

const ATOM = '￼';
const MODEL = 'model';
const TICKED = /[☒☑✓✔✗✘]/;
const VARIANTS = ['default', 'first', 'even'];

export async function open(bytes) {
  return new Word(bytes);
}

const tagOf = (node) => Object.keys(node ?? {}).find((key) => key !== ':@');
const kidsOf = (node) => (node && node[tagOf(node)]) || [];
const valueOf = (node, name) => node?.[':@']?.[name] ?? null;
const childOf = (node, tag) => kidsOf(node).find((kid) => tagOf(kid) === tag);
const on = (value) => !['0', 'false', 'off'].includes(String(value));
const textOf = (node) => kidsOf(node).map((kid) => kid['#text'] ?? '').join('');

/**
 * What the main document's XML says and eigenpal's model does not, read with an XML parser from
 * the body's live content (comments are no content; of an mc:AlternateContent only its
 * mc:Choice counts, as Word reads it):
 * - each paragraph eigenpal lists in the body, in the same order: its text (w:t and w:delText)
 *   and its legacy form fields: check boxes and drop-downs, in order ({name, kind, checked,
 *   chosen}; eigenpal lists them by their code alone), and text fields ({name, result}; eigenpal
 *   does not list them);
 * - content controls by alias and by tag: {checked, items: [{display, value}]} (a box's glyph
 *   need not say whether it is ticked; a drop-down is set by an item's value, read by its text).
 * A file it cannot read this way gives no paragraphs, and its forms read unnamed.
 */
function wordForms(bytes) {
  const xml = readParts(bytes, (name) => name === 'word/document.xml').get('word/document.xml') ?? '';
  const paragraphs = [];
  const controls = new Map();
  if (!xml || /<!DOCTYPE/i.test(xml)) return { paragraphs, controls };
  let tree;
  try {
    tree = new XMLParser({ preserveOrder: true, ignoreAttributes: false, attributeNamePrefix: '', trimValues: false,
      parseTagValue: false, parseAttributeValue: false }).parse(xml);
  } catch {
    return { paragraphs, controls };
  }
  const control = (props) => {
    const box = childOf(childOf(props, 'w14:checkbox'), 'w14:checked');
    const list = childOf(props, 'w:dropDownList') ?? childOf(props, 'w:comboBox');
    const known = { checked: childOf(props, 'w14:checkbox') ? on(valueOf(box, 'w14:val') ?? (box ? '1' : '0')) : null,
      items: kidsOf(list).filter((kid) => tagOf(kid) === 'w:listItem').map((item) => ({
        display: valueOf(item, 'w:displayText') ?? valueOf(item, 'w:value') ?? '', value: valueOf(item, 'w:value') ?? '' })) };
    for (const tag of ['w:alias', 'w:tag']) {
      const name = valueOf(childOf(props, tag), 'w:val');
      if (name) controls.set(name, controls.has(name) ? null : known);
    }
  };
  const paragraph = (nodes) => {
    const record = { text: '', forms: [], inputs: [] };
    const open = [];
    const close = (fieldData, result) => {
      const name = valueOf(childOf(fieldData, 'w:name'), 'w:val') ?? '';
      const box = childOf(fieldData, 'w:checkBox');
      const list = childOf(fieldData, 'w:ddList');
      if (box) {
        const checked = childOf(box, 'w:checked');
        record.forms.push({ name, kind: 'checkBox',
          checked: checked ? on(valueOf(checked, 'w:val') ?? '1') : on(valueOf(childOf(box, 'w:default'), 'w:val') ?? '0') });
      } else if (list) {
        const entries = kidsOf(list).filter((kid) => tagOf(kid) === 'w:listEntry').map((kid) => valueOf(kid, 'w:val') ?? '');
        const chosen = Number(valueOf(childOf(list, 'w:result'), 'w:val') ?? valueOf(childOf(list, 'w:default'), 'w:val') ?? 0);
        record.forms.push({ name, kind: 'ddList', chosen: entries[chosen] ?? '' });
      } else if (childOf(fieldData, 'w:textInput')) {
        record.inputs.push({ name, result });
      }
    };
    const inline = (kids) => {
      for (const node of kids) {
        const tag = tagOf(node);
        if (tag === 'w:r') {
          for (const part of kidsOf(node)) {
            const kind = tagOf(part);
            if (kind === 'w:t' || kind === 'w:delText') {
              record.text += textOf(part);
              if (kind === 'w:t' && open.at(-1)?.result !== undefined) open.at(-1).result += textOf(part);
            } else if (kind === 'w:fldChar') {
              const type = valueOf(part, 'w:fldCharType');
              if (type === 'begin') open.push({ data: childOf(part, 'w:ffData') });
              else if (type === 'separate' && open.length) open.at(-1).result = '';
              else if (type === 'end' && open.length) {
                const done = open.pop();
                if (done.data) close(done.data, done.result ?? '');
              }
            }
          }
        } else if (tag === 'w:sdt') {
          control(childOf(node, 'w:sdtPr'));
          inline(kidsOf(childOf(node, 'w:sdtContent')));
        } else if (tag === 'mc:AlternateContent') {
          inline(kidsOf(childOf(node, 'mc:Choice')));
        } else if (['w:hyperlink', 'w:ins', 'w:del', 'w:moveTo', 'w:moveFrom', 'w:smartTag', 'w:customXml', 'w:fldSimple',
          'w:dir', 'w:bdo'].includes(tag)) {
          inline(kidsOf(node));
        }
      }
    };
    inline(nodes);
    return record;
  };
  const blocks = (kids) => {
    for (const node of kids) {
      const tag = tagOf(node);
      if (tag === 'w:p') paragraphs.push(paragraph(kidsOf(node)));
      else if (['w:tbl', 'w:tr', 'w:tc', 'w:customXml'].includes(tag)) blocks(kidsOf(node));
      else if (tag === 'w:sdt') {
        control(childOf(node, 'w:sdtPr'));
        blocks(kidsOf(childOf(node, 'w:sdtContent')));
      } else if (tag === 'mc:AlternateContent') blocks(kidsOf(childOf(node, 'mc:Choice')));
    }
  };
  blocks(kidsOf(childOf(tree.find((node) => tagOf(node) === 'w:document'), 'w:body')));
  return { paragraphs, controls };
}

class Word {
  constructor(bytes) {
    const opened = createServerAutomationHost(new Uint8Array(bytes));
    if (!opened.ok) throw new Refusal(`the Word editor cannot open the file: ${String(opened.error?.message ?? opened.reason ?? 'refused').slice(0, 200)}`);
    this.host = opened.host;
    ({ paragraphs: this.xml, controls: this.known } = wordForms(bytes));
    this.xmlOf = new Map();
    this.legacy = this.xml.flatMap((record) => [...record.forms, ...record.inputs.map((input) => ({ ...input, kind: 'textInput' }))]);
    this.document = this.ask({ op: 'getDocument' }).handle;
    this.body = this.ask({ op: 'getBody', document: this.document }).handle;
  }

  /** One operation's answer; an operation eigenpal refuses, as an error. */
  ask(operation) {
    const answer = this.host.execute({ operations: [operation] });
    const result = answer.results?.[0];
    if (!result || result.status !== 'ok') {
      const error = result?.error ?? answer.error ?? {};
      throw new Error(`${operation.op}: ${error.message ?? error.code ?? 'refused'}`);
    }
    return result.value;
  }

  /** The answers to several reads at once, each null where eigenpal refused it. */
  each(operations) {
    if (!operations.length) return [];
    const answer = this.host.execute({ operations });
    return operations.map((_, index) => (answer.results?.[index]?.status === 'ok' ? answer.results[index].value : null));
  }

  export() {
    const saved = this.host.save();
    if (!saved.ok) throw new Error(`save: ${saved.error?.message ?? 'refused'}`);
    return saved.bytes;
  }

  paragraphsOf(body) {
    return this.ask({ op: 'getParagraphs', body }).handles;
  }

  text(paragraph) {
    return this.ask({ op: 'getText', target: paragraph, projection: MODEL }).text;
  }

  span(paragraph, start, end) {
    return { start: { paragraph, offset: start }, end: { paragraph, offset: end } };
  }

  /** The inline content controls of a paragraph: [{start, end, name, subtype, handle, shown}]. */
  controlsIn(paragraph, length) {
    const scope = { span: { paragraph } };
    if (!length) return [];
    let handles;
    try { handles = this.ask({ op: 'getContentControls', scope }).handles; } catch { return []; }
    const controls = [];
    for (const handle of handles) {
      const [title, tag, subtype, text, empty, range, inside] = this.each(
        ['getContentControlTitle', 'getContentControlTag', 'getContentControlSubtype', 'getContentControlText',
          'getContentControlPlaceholderShown', 'getContentControlRange', 'getContentControlParagraphs']
          .map((op) => ({ op, contentControl: handle })));
      const span = range?.span;
      if (!span || inside?.handles?.length || span.start.paragraph.ref !== paragraph.ref || span.end.paragraph.ref !== paragraph.ref) continue;
      const name = title?.text || tag?.text || '';
      const kind = subtype?.text ?? '';
      const words = text?.text ?? '';
      controls.push({ start: span.start.offset, end: span.end.offset, name, subtype: kind, handle,
        shown: kind === 'checkbox' ? checkbox(name, this.known.get(name)?.checked ?? TICKED.test(words))
          : field(name, empty?.value ? '' : words) });
    }
    return controls;
  }

  /** What each atom of a paragraph is, as markup: {offset: shown}. A legacy check box or drop-down
   * takes its name and state from the paragraph's XML (wordForms), the nth form field of the
   * paragraph for the nth there; where the two do not count alike, it reads unnamed. */
  atomsIn(paragraph, text) {
    const places = [...text].reduce((found, ch, index) => (ch === ATOM ? [...found, index] : found), []);
    const shown = new Map();
    const answers = this.each(places.flatMap((at) => [
      { op: 'getInlinePictures', span: this.span(paragraph, at, at + 1) },
      { op: 'getFields', span: this.span(paragraph, at, at + 1) }]));
    const fields = places.map((_, index) => answers[2 * index + 1]?.handles?.[0] ?? null);
    const facts = this.each(fields.filter(Boolean).flatMap((handle) => [{ op: 'getField', field: handle },
      { op: 'getFieldResult', field: handle }]));
    let fact = 0;
    const read = fields.map((handle) => {
      if (!handle) return null;
      const [code, result] = [facts[fact], facts[fact + 1]];
      fact += 2;
      return { code: (code?.field?.code ?? '').trim(), result: result?.text ?? '' };
    });
    const forms = read.filter((found) => found && /^(FORMCHECKBOX|FORMDROPDOWN)\b/.test(found.code));
    const record = this.xmlOf.get(paragraph.ref);
    const named = record && record.forms.length === forms.length ? record.forms : null;
    places.forEach((at, index) => {
      const found = read[index];
      if (answers[2 * index]?.handles?.length) shown.set(at, '{picture}');
      else if (!found) shown.set(at, '{drawing}');
      else if (named && forms.includes(found)) {
        const legacy = named[forms.indexOf(found)];
        shown.set(at, legacy.kind === 'checkBox' ? checkbox(legacy.name, legacy.checked) : field(legacy.name, legacy.chosen));
      } else {
        shown.set(at, field(found.code.split(/\s+/)[0] || 'field', found.result));
      }
    });
    return shown;
  }

  /** The legacy text fields of *paragraph*, whose model text is *text*: [{start, end, name,
   * result}], each where the paragraph's XML text is its text (atoms aside) and holds the field's
   * result once. */
  textFieldsIn(paragraph, text) {
    const record = this.xmlOf.get(paragraph.ref);
    if (!record || record.text !== text.replaceAll(ATOM, '')) return [];
    return record.inputs.filter((found) => found.result && text.indexOf(found.result) === text.lastIndexOf(found.result)
      && text.includes(found.result))
      .map((found) => ({ start: text.indexOf(found.result), end: text.indexOf(found.result) + found.result.length, ...found }));
  }

  /** A paragraph as markup, and its model text. */
  markup(paragraph) {
    const text = this.text(paragraph);
    const controls = this.controlsIn(paragraph, text.length);
    const atoms = this.atomsIn(paragraph, text);
    const marks = [...controls.map(({ start, end, shown }) => ({ at: start, end, shown })),
      ...this.textFieldsIn(paragraph, text).map(({ start, end, name, result }) => ({ at: start, end, shown: field(name, result) })),
      ...[...atoms].map(([at, shown]) => ({ at, end: at + 1, shown }))];
    const hidden = (index) => marks.some((mark) => mark.at <= index && index < mark.end);
    const plain = [...Array(text.length).keys()].filter((index) => !hidden(index));
    const fonts = this.each(plain.map((index) => ({ op: 'getFont', span: this.span(paragraph, index, index + 1) })));
    const looks = new Map(plain.map((index, at) => {
      const font = fonts[at]?.font ?? {};
      return [index, { bold: font.bold === true, italic: font.italic === true, underline: !!font.underline && font.underline !== 'None' }];
    }));
    const none = { bold: false, italic: false, underline: false };
    return { text, markup: inline(text, (index) => looks.get(index) ?? none, marks) };
  }

  /** The file's blocks as the agent reads them, and what an edit needs to find each. */
  walk() {
    const bodyParagraphs = this.paragraphsOf(this.body);
    if (bodyParagraphs.length === this.xml.length) bodyParagraphs.forEach((paragraph, index) => this.xmlOf.set(paragraph.ref, this.xml[index]));
    let tables;
    try {
      tables = this.ask({ op: 'getTables', scope: { body: this.body } }).handles;
    } catch (error) {
      if (/traversal limit/.test(String(error?.message))) {
        throw new Refusal('the Word editor cannot walk a file this large (it stops at 100,000 table nodes)');
      }
      throw error;
    }
    const tableOf = new Map();
    const shapes = tables.map((table, number) => {
      const size = this.ask({ op: 'getTable', table }).table;
      const rows = this.ask({ op: 'getTableRows', table }).handles.map((row) => {
        const cells = this.ask({ op: 'getTableCells', row }).handles.map((cell) => {
          const paragraphs = this.paragraphsOf(this.ask({ op: 'getTableCellBody', cell }).handle);
          for (const paragraph of paragraphs) tableOf.set(paragraph.ref, number);
          return paragraphs;
        });
        return { handle: row, cells };
      });
      return { table, size, rows, number };
    });

    const blocks = [];
    const lines = [];
    const paragraphs = [];
    const placed = new Set();
    for (const paragraph of bodyParagraphs) {
      const number = tableOf.get(paragraph.ref);
      if (number === undefined) {
        const index = blocks.length;
        const ref = `b${index}`;
        const style = this.ask({ op: 'getStyle', span: { paragraph } }).name ?? '';
        const { text, markup } = this.markup(paragraph);
        blocks.push({ kind: 'p', handle: paragraph });
        lines.push({ ref, line: paragraphLine(ref, style, markup), text: text.replaceAll(ATOM, ''), top: index });
        paragraphs.push({ ref, sec: 0, para: index, text });
      } else if (!placed.has(number)) {
        placed.add(number);
        const index = blocks.length;
        const ref = `t${index}`;
        const shape = shapes[number];
        blocks.push({ kind: 't', handle: shape.table, rows: new Rows(shape.rows.length) });
        blocks.at(-1).rows.read.forEach((row, at) => { row.handle = shape.rows[at].handle; });
        lines.push({ ref, line: tableLine(ref, shape.size.rowCount, shape.size.columnCount), text: null, top: index });
        shape.rows.forEach((row, r) => row.cells.forEach((cellParagraphs, c) => cellParagraphs.forEach((cellParagraph, p) => {
          const cellRef = `${ref}.r${r}.c${c}.p${p}`;
          const { text, markup } = this.markup(cellParagraph);
          lines.push({ ref: cellRef, line: paragraphLine(cellRef, null, markup), text: text.replaceAll(ATOM, ''), top: index });
          paragraphs.push({ ref: cellRef, sec: 0, para: index, text });
        })));
      }
    }

    const top = [];
    const bottom = [];
    this.lines = new Map();
    const seen = new Set();
    this.ask({ op: 'getSections', document: this.document }).handles.forEach((section, number) => {
      for (const kind of ['header', 'footer']) {
        let count = 0;
        for (const variant of VARIANTS) {
          let story;
          try { story = this.ask({ op: 'getFurniture', section, kind, variant }).handle; } catch { continue; }
          for (const paragraph of this.paragraphsOf(story)) {
            if (seen.has(paragraph.ref)) continue;
            seen.add(paragraph.ref);
            const ref = `${kind === 'header' ? 'h' : 'f'}${number}.p${count}`;
            count += 1;
            const { text, markup } = this.markup(paragraph);
            this.lines.set(ref, paragraph);
            (kind === 'header' ? top : bottom).push({ ref, line: paragraphLine(ref, null, markup), text: text.replaceAll(ATOM, ''), top: null });
          }
        }
      }
    });
    return { blocks, lines: [...top, ...lines, ...bottom], paragraphs, refs: blocks.length };
  }

  /** The paragraph *ref* names for a text operation: in the body, in a cell, or a header line. */
  paragraph(blocks, ref, at) {
    const parts = parseRef(ref);
    if (parts.kind === 'h' || parts.kind === 'f') {
      const handle = this.lines.get(ref);
      if (!handle) throw new Refusal(`${at}: there is no line ${ref}`);
      return { where: 'line', ref, handle };
    }
    const entry = blocks.find(`${parts.kind}${parts.index}`, at);
    if (parts.row === undefined) {
      if (entry.kind === 't') throw new Refusal(`${at}: ${ref} is a table: name a paragraph of a cell, as ${ref}.r0.c0.p0`);
      return { where: 'body', entry, handle: entry.handle };
    }
    if (parts.para === undefined) throw new Refusal(`${at}: name a paragraph of the cell, as ${ref}.p0`);
    const paragraphs = this.cellParagraphs(entry, parts, at);
    if (!paragraphs[parts.para]) throw new Refusal(`${at}: there is no paragraph ${ref}`);
    return { where: 'cell', entry, handle: paragraphs[parts.para] };
  }

  cellParagraphs(entry, parts, at) {
    const row = entry.rows.find(parts.row, at, `t${parts.index}`);
    const cells = this.ask({ op: 'getTableCells', row: row.handle }).handles;
    if (!cells[parts.col]) throw new Refusal(`${at}: t${parts.index} has no cell r${parts.row}.c${parts.col}`);
    return this.paragraphsOf(this.ask({ op: 'getTableCellBody', cell: cells[parts.col] }).handle);
  }

  /** Refuses replacing [start, end) of a paragraph when that would cut a content control or
   * remove an atom (a field, a picture): a control is changed only inside its own text. */
  guard(handle, text, start, end, at, ref) {
    for (const control of this.controlsIn(handle, text.length)) {
      const overlaps = start < control.end && end > control.start;
      if (overlaps && !(control.start <= start && end <= control.end)) {
        throw new Refusal(`${at}: the text runs into the field ${escape(control.name)} in ${ref}; change it with set_field or set_checkbox`);
      }
    }
    for (const found of this.textFieldsIn(handle, text)) {
      if (start < found.end && end > found.start && !(found.start <= start && end <= found.end)) {
        throw new Refusal(`${at}: the text runs into the field ${escape(found.name)} in ${ref}; change it with set_field`);
      }
    }
    if (text.slice(start, end).includes(ATOM)) {
      throw new Refusal(`${at}: the text runs through a field or a picture in ${ref}`);
    }
  }

  changed(blocks, target) {
    if (target.where === 'line') blocks.lines.add(target.ref);
    else blocks.changed.add(target.entry);
  }

  /** Applies *ops*, all of them or none (a refusal leaves the document unsaved). */
  edit(ops) {
    const walked = this.walk();
    const blocks = new Blocks(walked.blocks);
    const rewrites = [];
    ops.forEach((op, index) => {
      const at = label(op, index);
      try {
        this[op.op](op, { at, blocks, rewrites, number: index + 1 });
      } catch (error) {
        if (error instanceof Refusal) throw error;
        throw new Refusal(`${at}: the editor refused it: ${String(error?.message ?? error).slice(0, 200)}`);
      }
    });
    return { rewrites, blocks: blocks.changedRefs() };
  }

  replace_text(op, { at, blocks }) {
    const target = this.paragraph(blocks, op.block, at);
    const text = this.text(target.handle);
    const place = nthPlace(text, op.find, op.nth ?? 1);
    if (!place) throw new Refusal(`${at}: ${quote(op.find)} is not in the block${(op.nth ?? 1) > 1 ? ` ${op.nth} times` : ''}`);
    this.guard(target.handle, text, place[0], place[1], at, op.block);
    this.ask({ op: 'replaceSpan', span: this.span(target.handle, place[0], place[1]), text: op.with });
    this.changed(blocks, target);
  }

  set_text(op, { at, blocks }) {
    const target = this.paragraph(blocks, op.block, at);
    const text = this.text(target.handle);
    this.guard(target.handle, text, 0, text.length, at, op.block);
    this.ask({ op: 'replaceSpan', span: { paragraph: target.handle }, text: op.text });
    this.changed(blocks, target);
  }

  insert_paragraph(op, { at, blocks }) {
    const parts = parseRef(op.after);
    if (parts.row !== undefined || parts.kind === 'h' || parts.kind === 'f') {
      throw new Refusal(`${at}: a paragraph goes after a block of the body, as b12 or t13`);
    }
    const anchor = blocks.find(op.after, at);
    const last = anchor.added ?? anchor;
    let placed;
    if (last.kind !== 't') {
      placed = this.ask({ op: 'insertParagraph', anchor: { paragraph: last.handle }, where: 'after', text: op.text });
    } else {
      const next = blocks.live[blocks.position(last) + 1];
      if (!next || next.kind === 't') throw new Refusal(`${at}: Word takes no paragraph here, after ${op.after} and before a table or the end`);
      placed = this.ask({ op: 'insertParagraph', anchor: { paragraph: next.handle }, where: 'before', text: op.text });
    }
    blocks.insertAfter(anchor, { kind: 'p', handle: placed.handle ?? placed });
  }

  delete_block(op, { at, blocks, number }) {
    const parts = parseRef(op.block);
    if (parts.row !== undefined || parts.kind === 'h' || parts.kind === 'f') {
      throw new Refusal(`${at}: delete_block takes a block of the body, as b12 or t13`);
    }
    const entry = blocks.find(op.block, at);
    if (entry.kind === 't') this.ask({ op: 'updateTable', table: entry.handle, mutation: { kind: 'delete' } });
    else this.ask({ op: 'deleteParagraph', paragraph: entry.handle });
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
    const paragraphs = this.cellParagraphs(entry, parts, at);
    if (paragraphs.length !== 1) throw new Refusal(`${at}: the cell holds ${paragraphs.length} paragraphs; set each with set_text, as ${op.cell}.p0`);
    const text = this.text(paragraphs[0]);
    this.guard(paragraphs[0], text, 0, text.length, at, op.cell);
    this.ask({ op: 'replaceSpan', span: { paragraph: paragraphs[0] }, text: op.text });
    blocks.changed.add(entry);
  }

  insert_row(op, { at, blocks }) {
    const entry = this.table(blocks, op.table, at);
    const after = op.after === -1 ? null : entry.rows.find(op.after, at, op.table);
    const below = entry.rows.below(after);
    const anchor = below === null ? entry.rows.live[0] : below;
    if (!anchor) throw new Refusal(`${at}: ${op.table} has no row to put one beside`);
    const answer = this.ask({ op: 'insertTableRows', row: anchor.handle, location: below === null ? 'before' : 'after', count: 1,
      values: [op.cells] });
    const handles = this.ask({ op: 'getTableRows', table: entry.handle }).handles;
    const place = handles.findIndex((row) => row.ref === anchor.handle.ref) + (below === null ? -1 : 1);
    entry.rows.insertAfter(after, { handle: answer?.handles?.[0] ?? handles[place] });
    blocks.changed.add(entry);
  }

  delete_row(op, { at, blocks, number }) {
    const entry = this.table(blocks, op.table, at);
    const row = entry.rows.find(op.row, at, op.table);
    const index = this.ask({ op: 'getTableRows', table: entry.handle }).handles.findIndex((handle) => handle.ref === row.handle.ref);
    if (index < 0) throw new Refusal(`${at}: row ${op.row} of ${op.table} cannot be found in the editor`);
    this.ask({ op: 'updateTable', table: entry.handle, mutation: { kind: 'deleteRows', index, count: 1 } });
    entry.rows.remove(row, number);
    blocks.changed.add(entry);
  }

  /** The content controls named *name* (by title or tag) anywhere in the body, with the block of each. */
  controlsNamed(blocks, name) {
    return this.bodyParagraphs(blocks).flatMap(({ handle, entry }) => this.controlsIn(handle, this.text(handle).length)
      .filter((control) => control.name === name).map((control) => ({ ...control, entry })));
  }

  /** The paragraphs of the body now, each with its block: [{handle, entry}]. */
  bodyParagraphs(blocks) {
    return blocks.live.flatMap((entry) => (entry.kind === 't'
      ? this.ask({ op: 'getTableRows', table: entry.handle }).handles.flatMap((row) => this.ask({ op: 'getTableCells', row }).handles
        .flatMap((cell) => this.paragraphsOf(this.ask({ op: 'getTableCellBody', cell }).handle)))
      : [entry.handle]).map((handle) => ({ handle, entry })));
  }

  set_field(op, { at, blocks }) {
    const named = this.controlsNamed(blocks, op.name);
    const controls = named.filter((control) => control.subtype !== 'checkbox');
    const legacy = this.legacy.filter((found) => found.name === op.name);
    if (!controls.length && (named.length || legacy.some((found) => found.kind === 'checkBox'))) {
      throw new Refusal(`${at}: ${op.name} is a check box; use set_checkbox`);
    }
    if (!controls.length && legacy.some((found) => found.kind === 'ddList')) {
      throw new Refusal(`${at}: ${op.name} is a legacy drop-down, which the agent cannot set yet`);
    }
    if (!controls.length && legacy.length) {
      // A legacy text field: its result, where its paragraph holds that text once.
      const places = this.bodyParagraphs(blocks).flatMap(({ handle, entry }) => this.textFieldsIn(handle, this.text(handle))
        .filter((found) => found.name === op.name).map((found) => ({ ...found, handle, entry })));
      if (places.length !== 1) throw new Refusal(`${at}: the text of the field ${op.name} cannot be told apart; change it with replace_text`);
      this.ask({ op: 'replaceSpan', span: this.span(places[0].handle, places[0].start, places[0].end), text: op.value });
      blocks.changed.add(places[0].entry);
      return;
    }
    if (!controls.length) throw new Refusal(`${at}: there is no field ${quote(op.name)}`);
    for (const control of controls) {
      const item = this.known.get(control.name)?.items.find((found) => found.display === op.value);
      const value = control.subtype === 'dropDownList' ? { kind: 'listItem', value: item?.value ?? op.value }
        : control.subtype === 'date' ? { kind: 'date', iso: op.value } : { kind: 'text', text: op.value };
      this.ask({ op: 'setContentControlValue', contentControl: control.handle, value });
      blocks.changed.add(control.entry);
    }
  }

  set_checkbox(op, { at, blocks, rewrites }) {
    const boxes = this.controlsNamed(blocks, op.name).filter((control) => control.subtype === 'checkbox');
    const legacy = this.legacy.filter((found) => found.kind === 'checkBox' && found.name === op.name);
    if (boxes.length + legacy.length > 1) throw new Refusal(`${at}: ${boxes.length + legacy.length} check boxes are named ${quote(op.name)}`);
    if (boxes.length) {
      this.ask({ op: 'setContentControlValue', contentControl: boxes[0].handle, value: { kind: 'checkbox', checked: op.checked } });
      blocks.changed.add(boxes[0].entry);
      return;
    }
    if (!legacy.length) throw new Refusal(`${at}: there is no check box ${quote(op.name)}`);
    // A legacy box: html-mcp writes it in the file's own form after the splice.
    const entry = this.bodyParagraphs(blocks).find(({ handle }) => this.xmlOf.get(handle.ref)?.forms.includes(legacy[0]))?.entry;
    rewrites.push({ kind: 'checkbox', name: op.name, checked: op.checked });
    if (entry) blocks.changed.add(entry);
  }

  format(op, { at, blocks }) {
    const target = this.paragraph(blocks, op.block, at);
    if (target.where === 'line') throw new Refusal(`${at}: format takes a paragraph of the body or of a cell`);
    const text = this.text(target.handle);
    const place = op.find === undefined || op.find === null ? [0, text.length] : nthPlace(text, op.find, 1);
    if (!place) throw new Refusal(`${at}: ${quote(op.find)} is not in the block`);
    if (place[1] === place[0]) throw new Refusal(`${at}: ${op.block} holds no text`);
    const font = {};
    for (const key of ['bold', 'italic']) if (typeof op[key] === 'boolean') font[key] = op[key];
    if (typeof op.underline === 'boolean') font.underline = op.underline ? 'Single' : 'None';
    if (op.color) font.color = op.color.toUpperCase();
    if (op.size) font.size = op.size;
    this.ask({ op: 'setFont', span: this.span(target.handle, place[0], place[1]), font });
    this.changed(blocks, target);
  }
}
