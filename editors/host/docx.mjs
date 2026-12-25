// The Word host: eigenpal's headless automation host (@docx-editor.dev/core/automation, Apache)
// in Node, walking a .docx file's blocks and applying the agent's operations to it.
//
// eigenpal names everything by handle, and a handle stays with its paragraph, row or table
// while other parts of the document change. Its text offsets are those of the "model" text, in
// which a field, a picture or another atom is one U+FFFC. A row insertion or deletion must be
// alone in an execute call; each operation here is one call, and nothing is saved until every
// one has gone through, so a batch is still all or nothing.
import { createServerAutomationHost } from '@docx-editor.dev/core/automation';
import { asking, atomsOf, blocksOf, objectsOf, paragraphsOf, textOf as wordsOf } from './blocks-docx.mjs';
import { checkbox, escape, field, inline, paragraphLine, pictureOf, sourceOf, tableLine } from './markup.mjs';
import { Blocks, Refusal, Rows, label, nthPlace, parseRef, quote } from './ops.mjs';
import { hasMarks, marked, rowChange, storiesIn, trackedIn, wordOf } from './marks-docx.mjs';
import { changesOf, commentsOf, decidable, decide, entries, threadOf } from './review.mjs';
import { childOf, kidsOf, parsed, tagOf, textOf, valueOf } from './xml.mjs';
import { attribute, readParts } from './zip.mjs';

const ATOM = '￼';
const TICKED = /[☒☑✓✔✗✘]/;

export async function open(bytes) {
  return new Word(bytes);
}

const on = (value) => !['0', 'false', 'off'].includes(String(value));
const LOOKLESS = { bold: false, italic: false, underline: false };
const TRACKS = { ins: 'insertion', del: 'deletion', moveFrom: 'move', moveTo: 'move' };
const TRACKED_TYPES = ['Insert', 'Delete', 'MovedFrom', 'MovedTo', 'CellInsertion', 'CellDeletion'];
const now = () => `${new Date().toISOString().slice(0, 19)}Z`;

/**
 * What the main document's XML says and eigenpal's model does not, read with an XML parser from
 * the body's live content (comments are no content; of an mc:AlternateContent only its
 * mc:Choice counts, as Word reads it):
 * - each paragraph eigenpal lists in the body, in the same order: its text (w:t and w:delText)
 *   and its legacy form fields: check boxes and drop-downs, in order ({name, kind, checked,
 *   chosen}; eigenpal lists them by their code alone), and text fields ({name, result}; eigenpal
 *   does not list them); and the source kept in each of its pictures (sourceOf);
 * - content controls by alias and by tag: {checked, items: [{display, value}]} (a box's glyph
 *   need not say whether it is ticked; a drop-down is set by an item's value, read by its text).
 * A file it cannot read this way gives no paragraphs, and its forms read unnamed.
 */
function wordForms(bytes) {
  const xml = readParts(bytes, (name) => name === 'word/document.xml').get('word/document.xml') ?? '';
  const paragraphs = [];
  const controls = new Map();
  const tree = parsed(xml);
  if (tree === null) return { paragraphs, controls };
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
    const record = { text: '', forms: [], inputs: [], sources: [] };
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
            } else if (kind === 'w:drawing') {
              const [shape] = kidsOf(part);
              if (childOf(childOf(childOf(shape, 'a:graphic'), 'a:graphicData'), 'pic:pic')) {
                record.sources.push(sourceOf(valueOf(childOf(shape, 'wp:docPr'), 'title')));
              }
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

/** Whether the file asks for what is typed in it to be tracked (w:trackRevisions in its settings). */
function tracks(bytes) {
  const settings = readParts(bytes, (name) => name === 'word/settings.xml').get('word/settings.xml') ?? '';
  const found = /<w:trackRevisions\b[^>]*>/.exec(settings);
  return found !== null && on(attribute(found[0], 'w:val') ?? '1');
}

function hostOf(bytes) {
  const opened = createServerAutomationHost(new Uint8Array(bytes));
  if (!opened.ok) throw new Refusal(`the Word editor cannot open the file: ${String(opened.error?.message ?? opened.reason ?? 'refused').slice(0, 200)}`);
  return opened.host;
}

class Word {
  constructor(bytes) {
    this.bytes = bytes;
    this.host = hostOf(bytes);
    Object.assign(this, asking(this.host)); // this.ask and this.each
    ({ paragraphs: this.xml, controls: this.known } = wordForms(bytes));
    this.xmlOf = new Map();
    this.marksOf = undefined; // marks() reads it when it is first asked for
    this.proposed = false;
    this.legacy = this.xml.flatMap((record) => [...record.forms, ...record.inputs.map((input) => ({ ...input, kind: 'textInput' }))]);
    this.document = this.ask({ op: 'getDocument' }).handle;
    this.body = this.ask({ op: 'getBody', document: this.document }).handle;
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
    return wordsOf(this, paragraph);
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
  atomsIn(paragraph, objects) {
    const shown = new Map();
    const read = objects.map((object) => object.field);
    const forms = read.filter((found) => found && /^(FORMCHECKBOX|FORMDROPDOWN)\b/.test(found.code));
    const record = this.xmlOf.get(paragraph.ref);
    const named = record && record.forms.length === forms.length ? record.forms : null;
    const pictures = objects.filter(({ picture }) => picture);
    const sources = record && record.sources.length === pictures.length ? record.sources : [];
    objects.forEach(({ at, picture, field: found }) => {
      if (picture) shown.set(at, pictureOf(sources[pictures.findIndex((one) => one.at === at)]));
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

  /** What the XML says of each paragraph (marks-docx.mjs), by its handle's ref; null when the file has no
   * tracked change. A paragraph whose record is not found for sure has one that is *doubtful*. */
  marks(found = null) {
    if (this.marksOf !== undefined) return this.marksOf;
    const stories = storiesIn(this.decided ? this.export() : this.bytes);
    if (stories === null) {
      this.marksOf = null;
      return null;
    }
    const { body, lines } = found ?? blocksOf(this);
    this.marksOf = new Map();
    const { paragraphs } = stories.find(({ kind }) => kind === 'body');
    const doubt = (text) => ({ text, tracks: [], mark: null, rows: [], cell: null, doubtful: true });
    body.forEach((paragraph, index) => this.marksOf.set(paragraph.ref, body.length === paragraphs.length ? paragraphs[index] : doubt(null)));
    const edges = stories.filter(({ kind }) => kind === 'edge').flatMap((story) => story.paragraphs);
    for (const { handle } of lines) {
      const text = this.text(handle);
      const same = edges.filter((record) => record.text === text);
      // Which of the lines that read the same it is, is not known: one with a change speaks for them.
      const record = same.find(hasMarks) ?? same[0] ?? (edges.some(hasMarks) ? doubt(text) : null);
      if (record) this.marksOf.set(handle.ref, { ...record, tracks: record.tracks.map((one) => ({ ...one })) });
    }
    return this.marksOf;
  }

  /** The record of *paragraph* when a tracked change is in it or may be; *doubtful* also where the XML's
   * text is not *text*, so that no place in it is known. */
  tracked(paragraph, text) {
    const record = this.marks()?.get(paragraph.ref);
    if (!record || !(record.doubtful || hasMarks(record))) return null;
    return record.doubtful || record.text !== text ? { ...record, doubtful: true } : record;
  }

  /** Refuses an edit of [start, end) of a paragraph that would decide a tracked change: only the owner
   * does. One in a paragraph whose own end or row is tracked is refused wherever it is; a proposal
   * (*proposing*) only on words that are in a change already. */
  undecided(handle, text, start, end, at, ref, proposing = false) {
    const refuse = (what) => {
      throw new Refusal(`${at}: ${what}; ${proposing ? '' : 'propose the change, or '}wait until the owner has decided`);
    };
    const record = this.tracked(handle, text);
    if (record && !proposing) {
      if (record.doubtful) refuse(`${ref} holds tracked changes whose place cannot be told for sure`);
      const own = record.mark ?? rowChange(record);
      if (own) refuse(`${ref} is itself part of a tracked ${TRACKS[own.tag]}`);
    }
    const track = record && !record.doubtful && record.tracks.find((one) => start < one.end && end > one.start);
    if (track) refuse(`${quote(text.slice(track.start, track.end).replaceAll(ATOM, ''))} in ${ref} is in a tracked ${TRACKS[track.changes.at(-1).tag]}`);
    if (this.proposed && end > start) {
      const { handles } = this.ask({ op: 'getRevisions', scope: this.span(handle, start, end) });
      const types = this.each(handles.map((revision) => ({ op: 'getRevisionType', revision })));
      if (types.some((type) => TRACKED_TYPES.includes(type?.text))) refuse(`these words of ${ref} are in a tracked change this batch proposes`);
    }
  }

  /** Refuses taking *handles* away, or putting something beside them that copies their settings, when a
   * tracked change is in them (*whole*), or when their own end or row is tracked. */
  untracked(handles, whole, at, ref) {
    if (!this.marks()) return;
    for (const handle of handles) {
      const record = this.tracked(handle, this.text(handle));
      if (record && (whole || record.doubtful || record.mark || rowChange(record))) {
        throw new Refusal(`${at}: ${ref} holds a tracked change or is part of one; propose the change, or wait until the owner has decided`);
      }
    }
  }

  /** Keeps the record of a paragraph true once [start, end) of it reads *words*. */
  wrote(handle, start, end, words) {
    const record = this.marks()?.get(handle.ref);
    if (!record || record.text === null) return;
    record.text = record.text.slice(0, start) + words + record.text.slice(end);
    for (const track of record.tracks) {
      if (track.start < end) continue;
      track.start += words.length - (end - start);
      track.end += words.length - (end - start);
    }
  }

  /** A paragraph as markup, its model text, and the words its fields show there. */
  markup(paragraph) {
    const text = this.text(paragraph);
    const controls = this.controlsIn(paragraph, text.length);
    const objects = objectsOf(this, paragraph, text);
    const atoms = this.atomsIn(paragraph, objects);
    const marks = [...controls.map(({ start, end, shown, subtype, name }) => ({ at: start, end, shown, name: subtype === 'checkbox' ? undefined : name })),
      ...this.textFieldsIn(paragraph, text).map(({ start, end, name, result }) => ({ at: start, end, shown: field(name, result), name })),
      ...[...atoms].map(([at, shown]) => ({ at, end: at + 1, shown }))];
    const hidden = (index) => marks.some((mark) => mark.at <= index && index < mark.end);
    const plain = [...Array(text.length).keys()].filter((index) => !hidden(index));
    const fonts = this.each(plain.map((index) => ({ op: 'getFont', span: this.span(paragraph, index, index + 1) })));
    const looks = new Map(plain.map((index, at) => {
      const font = fonts[at]?.font ?? {};
      return [index, { bold: font.bold === true, italic: font.italic === true, underline: !!font.underline && font.underline !== 'None' }];
    }));
    const record = this.tracked(paragraph, text);
    // The editor names no field that is struck out.
    for (const mark of marks) {
      const name = record?.doubtful ? undefined : record?.names.get(mark.at);
      if (mark.shown === '{drawing}' && name?.startsWith('field: ')) mark.shown = field('field', name.slice('field: '.length));
    }
    const { tracks, end } = record === null || record.doubtful ? { tracks: [], end: null } : trackedIn(record);
    for (const mark of marks) {
      // A control whose words are not all in one change shows which are.
      const inside = tracks.filter((one) => one.start < mark.end && one.end > mark.at);
      if (!inside.length || (inside.length === 1 && inside[0].start <= mark.at && mark.end <= inside[0].end)) continue;
      mark.word = null;
      if (mark.name !== undefined) {
        mark.shown = `{field ${escape(mark.name)}: ${inline(text.slice(mark.at, mark.end), () => LOOKLESS, [],
          inside.map((one) => ({ ...one, start: Math.max(one.start - mark.at, 0), end: one.end - mark.at })))}}`;
      }
    }
    const last = record?.doubtful ? '{tracked changes}' : end && `{${end}: ¶}`;
    return { text, atoms: atomsOf(objects), markup: inline(text, (index) => looks.get(index) ?? LOOKLESS, marks, tracks) + (last || '') };
  }

  /** The file's blocks as the agent reads them, and what an edit needs to find each. */
  walk() {
    const found = blocksOf(this);
    this.marks(found);
    if (found.body.length === this.xml.length) found.body.forEach((paragraph, index) => this.xmlOf.set(paragraph.ref, this.xml[index]));
    const read = new Map(paragraphsOf(found).map(({ ref, para, handle }) => [ref, { ref, sec: 0, para, ...this.markup(handle) }]));
    const words = (ref) => read.get(ref).text.replaceAll(ATOM, '');
    const lines = [];
    const blocks = found.blocks.map(({ ref, handle, table }, index) => {
      if (table === null) {
        const style = this.ask({ op: 'getStyle', span: { paragraph: handle } }).name ?? '';
        lines.push({ ref, line: paragraphLine(ref, style, read.get(ref).markup), text: words(ref), top: index });
        return { kind: 'p', handle };
      }
      const rows = new Rows(table.rows.length);
      rows.read.forEach((row, at) => { row.handle = table.rows[at].handle; });
      lines.push({ ref, line: tableLine(ref, table.size.rowCount, table.size.columnCount), text: null, top: index });
      for (const cellRef of [...read.keys()].filter((one) => one.startsWith(`${ref}.`))) {
        lines.push({ ref: cellRef, line: paragraphLine(cellRef, null, read.get(cellRef).markup), text: words(cellRef), top: index });
      }
      return { kind: 't', handle, rows };
    });
    this.lines = new Map(found.lines.map(({ ref, handle }) => [ref, handle]));
    const edge = (header) => found.lines.filter((one) => one.header === header).map(({ ref }) => ({ ref,
      line: paragraphLine(ref, null, read.get(ref).markup), text: words(ref), top: null }));
    return { blocks, lines: [...edge(true), ...lines, ...edge(false)], paragraphs: [...read.values()], refs: blocks.length };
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
   * remove an atom (a field, a picture): a control is changed only inside its own text; and when it
   * would decide a tracked change (undecided()). */
  guard(handle, text, start, end, at, ref, proposing = false) {
    this.undecided(handle, text, start, end, at, ref, proposing);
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

  /** The ref of each paragraph now, by its handle's. */
  refs() {
    return new Map(paragraphsOf(blocksOf(this)).map(({ ref, handle }) => [handle.ref, ref]));
  }

  /** The file's tracked changes and comments, as the review job answers them. */
  review() {
    const refs = this.refs();
    const changes = changesOf(this, refs);
    const free = changes.length ? decidable(() => asking(hostOf(this.bytes)), changes, this) : new Set();
    return { changes: entries(changes).map((change) => ({ ...change, decidable: free.has(change.id) })),
      comments: entries(commentsOf(this, refs)), tracking: tracks(this.bytes) };
  }

  /** Applies *ops*, all of them or none (a refusal leaves the document unsaved). Comments and
   * proposals are signed *author*. */
  edit(ops, author) {
    const walked = this.walk();
    const blocks = new Blocks(walked.blocks);
    const rewrites = [];
    // The names of changes and comments are the file's as read, whatever the batch does to it.
    const changes = ops.some((op) => op.op === 'decide_changes') ? changesOf(this, this.refs()) : [];
    const comments = ops.some((op) => op.comment) ? commentsOf(this, this.refs()) : [];
    ops.forEach((op, index) => {
      const at = label(op, index);
      // The editor names changes anew after other operations, so a decision could meet the wrong one.
      if (op.op === 'decide_changes' && index > 0 && ops[index - 1].op !== 'decide_changes') {
        throw new Refusal(`${at}: decide changes before the other operations of the batch`);
      }
      try {
        this[op.op](op, { at, blocks, rewrites, changes, comments, author, number: index + 1 });
      } catch (error) {
        if (error instanceof Refusal) throw error;
        throw new Refusal(`${at}: the editor refused it: ${String(error?.message ?? error).slice(0, 200)}`);
      }
    });
    return { rewrites, blocks: blocks.changedRefs(), places: blocks.places() };
  }

  replace_text(op, { at, blocks }) {
    const target = this.paragraph(blocks, op.block, at);
    const text = this.text(target.handle);
    const place = nthPlace(text, op.find, op.nth ?? 1);
    if (!place) throw new Refusal(`${at}: ${quote(op.find)} is not in the block${(op.nth ?? 1) > 1 ? ` ${op.nth} times` : ''}`);
    this.guard(target.handle, text, place[0], place[1], at, op.block);
    this.ask({ op: 'replaceSpan', span: this.span(target.handle, place[0], place[1]), text: op.with });
    this.wrote(target.handle, place[0], place[1], op.with);
    this.changed(blocks, target);
  }

  set_text(op, { at, blocks }) {
    const target = this.paragraph(blocks, op.block, at);
    const text = this.text(target.handle);
    this.guard(target.handle, text, 0, text.length, at, op.block);
    this.ask({ op: 'replaceSpan', span: { paragraph: target.handle }, text: op.text });
    this.wrote(target.handle, 0, text.length, op.text);
    this.changed(blocks, target);
  }

  insert_paragraph(op, { at, blocks }) {
    const parts = parseRef(op.after);
    if (parts.row !== undefined || parts.kind === 'h' || parts.kind === 'f') {
      throw new Refusal(`${at}: a paragraph goes after a block of the body, as b12 or t13`);
    }
    const anchor = blocks.find(op.after, at);
    const place = blocks.upTo(anchor.added ?? anchor);
    const last = blocks.held[place - 1];
    let placed;
    if (last.kind !== 't') {
      this.untracked([last.handle], false, at, op.after);
      placed = this.ask({ op: 'insertParagraph', anchor: { paragraph: last.handle }, where: 'after', text: op.text });
    } else {
      const next = blocks.held[place];
      if (!next || next.kind === 't') throw new Refusal(`${at}: Word takes no paragraph here, after ${op.after} and before a table or the end`);
      this.untracked([next.handle], false, at, `the paragraph after ${op.after}`);
      placed = this.ask({ op: 'insertParagraph', anchor: { paragraph: next.handle }, where: 'before', text: op.text });
    }
    blocks.insertAfter(anchor, { kind: 'p', handle: placed.handle ?? placed });
  }

  insert_blocks(op, { at, blocks, number }) {
    this.tracksNothing(at);
    const anchor = blocks.anchor(op.after, at);
    if (anchor && anchor.kind !== 't') this.untracked([anchor.handle], false, at, op.after);
    blocks.reserve(anchor, number - 1);
  }

  insert_picture(op, context) {
    this.insert_blocks(op, context);
  }

  replace_picture(op, { at, blocks, number }) {
    this.tracksNothing(at);
    if (!['h', 'f'].includes(parseRef(op.block).kind)) this.untracked([this.paragraph(blocks, op.block, at).handle], true, at, op.block);
    blocks.picture(op.block, number - 1, at);
  }

  /** Refuses new blocks and pictures where the file asks for its changes to be tracked: nothing here
   * writes them as a change to accept or reject. */
  tracksNothing(at) {
    if (tracks(this.bytes)) {
      throw new Refusal(`${at}: the file tracks its changes, and new blocks and pictures cannot be proposed as tracked changes; `
        + 'propose words, or ask the owner to turn tracking off');
    }
  }

  delete_block(op, { at, blocks, number }) {
    const parts = parseRef(op.block);
    if (parts.row !== undefined || parts.kind === 'h' || parts.kind === 'f') {
      throw new Refusal(`${at}: delete_block takes a block of the body, as b12 or t13`);
    }
    const entry = blocks.find(op.block, at);
    this.untracked(this.inside(entry), true, at, op.block);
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
    this.untracked(this.inRow(anchor.handle), false, at, `the row of ${op.table} beside it`);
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
    this.untracked(this.inRow(row.handle), true, at, `row ${op.row} of ${op.table}`);
    const index = this.ask({ op: 'getTableRows', table: entry.handle }).handles.findIndex((handle) => handle.ref === row.handle.ref);
    if (index < 0) throw new Refusal(`${at}: row ${op.row} of ${op.table} cannot be found in the editor`);
    this.ask({ op: 'updateTable', table: entry.handle, mutation: { kind: 'deleteRows', index, count: 1 } });
    entry.rows.remove(row, number);
    blocks.changed.add(entry);
  }

  /** The content controls named *name* (by title or tag) anywhere in the body, with the block of each. */
  controlsNamed(blocks, name) {
    return this.bodyParagraphs(blocks).flatMap(({ handle, entry }) => this.controlsIn(handle, this.text(handle).length)
      .filter((control) => control.name === name).map((control) => ({ ...control, paragraph: handle, entry })));
  }

  /** The paragraphs of the body now, each with its block: [{handle, entry}]. */
  bodyParagraphs(blocks) {
    return blocks.held.flatMap((entry) => this.inside(entry).map((handle) => ({ handle, entry })));
  }

  /** The paragraphs of a block, and those of a table's row. */
  inside(entry) {
    return entry.kind === 't' ? this.ask({ op: 'getTableRows', table: entry.handle }).handles.flatMap((row) => this.inRow(row)) : [entry.handle];
  }

  inRow(row) {
    return this.ask({ op: 'getTableCells', row }).handles.flatMap((cell) => this.paragraphsOf(this.ask({ op: 'getTableCellBody', cell }).handle));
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
      this.undecided(places[0].handle, this.text(places[0].handle), places[0].start, places[0].end, at, `the field ${op.name}`);
      this.ask({ op: 'replaceSpan', span: this.span(places[0].handle, places[0].start, places[0].end), text: op.value });
      blocks.changed.add(places[0].entry);
      return;
    }
    if (!controls.length) throw new Refusal(`${at}: there is no field ${quote(op.name)}`);
    for (const control of controls) {
      this.undecided(control.paragraph, this.text(control.paragraph), control.start, control.end, at, `the field ${op.name}`);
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
      this.undecided(boxes[0].paragraph, this.text(boxes[0].paragraph), boxes[0].start, boxes[0].end, at, `the box ${op.name}`);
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
    this.undecided(target.handle, text, place[0], place[1], at, op.block);
    const font = {};
    for (const key of ['bold', 'italic']) if (typeof op[key] === 'boolean') font[key] = op[key];
    if (typeof op.underline === 'boolean') font.underline = op.underline ? 'Single' : 'None';
    if (op.color) font.color = op.color.toUpperCase();
    if (op.size) font.size = op.size;
    this.ask({ op: 'setFont', span: this.span(target.handle, place[0], place[1]), font });
    this.changed(blocks, target);
  }

  /** The words an operation names in a block: {target, span}; all of the block's without *find*. */
  words(op, at, blocks) {
    const target = this.paragraph(blocks, op.block, at);
    const text = this.text(target.handle);
    const place = op.find === undefined || op.find === null ? [0, text.length] : nthPlace(text, op.find, op.nth ?? 1);
    if (!place) throw new Refusal(`${at}: ${quote(op.find)} is not in the block${(op.nth ?? 1) > 1 ? ` ${op.nth} times` : ''}`);
    if (place[1] === place[0]) throw new Refusal(`${at}: ${op.block} holds no text`);
    return { target, text, place, span: this.span(target.handle, place[0], place[1]) };
  }

  /** Proposals: tracked changes, which leave the words as they are until someone decides. */
  propose_replace(op, { at, blocks, author }) {
    const { target, text, place, span } = this.words(op, at, blocks);
    this.guard(target.handle, text, place[0], place[1], at, op.block, true);
    this.proposed = true;
    this.ask(op.with === '' ? { op: 'proposeDeletion', span, author } : { op: 'proposeReplacement', span, text: op.with, author });
    this.changed(blocks, target);
  }

  propose_insert(op, { at, blocks, author }) {
    const target = this.paragraph(blocks, op.block, at);
    const end = this.text(target.handle).length;
    this.proposed = true;
    this.ask({ op: 'proposeInsertion', span: this.span(target.handle, end, end), text: op.text, where: 'After', author });
    this.changed(blocks, target);
  }

  propose_delete(op, context) {
    this.propose_replace({ ...op, with: '' }, context);
  }

  comment_in_file(op, { at, blocks, author }) {
    const { target, span } = this.words(op, at, blocks);
    const { handle } = this.ask({ op: 'insertComment', span, text: op.text, author: op.author ?? author, date: now() });
    for (const reply of op.replies ?? []) this.ask({ op: 'replyToComment', comment: handle, ...reply, date: now() });
    this.changed(blocks, target);
  }

  reply_in_file(op, { at, blocks, comments, author }) {
    const { root } = threadOf(comments, op.comment, at);
    this.ask({ op: 'replyToComment', comment: root.handle, text: op.text, author, date: now() });
    if (root.block) blocks.touch(root.block);
  }

  resolve_in_file(op, { at, comments }) {
    const { root, comment } = threadOf(comments, op.comment, at);
    if (comment !== root) throw new Refusal(`${at}: ${comment.id} is a reply; resolve ${root.id}, the comment it answers`);
    this.ask({ op: 'setCommentResolved', comment: root.handle, resolved: op.resolved });
  }

  delete_comment(op, { at, blocks, comments, number }) {
    const { root, comment } = threadOf(comments, op.comment, at);
    this.ask({ op: 'deleteComment', comment: comment.handle });
    comment.doneBy = number;
    if (root.block) blocks.touch(root.block);
  }

  decide_changes(op, { at, blocks, changes, number }) {
    if (op.changes === 'all' && !changes.length) throw new Refusal(`${at}: the editor finds no tracked changes in the file`);
    const chosen = decide(this, changes, op.changes, op.accept, at);
    if (op.changes === 'all' && marked(this.export())) throw new Refusal(`${at}: the file holds a tracked change the editor does not name; decide the others by their ids`);
    this.decided = true;
    this.marksOf = undefined;
    // It may have joined, taken away or left whole paragraphs, rows and tables, each under its handle.
    const known = new Map(blocks.live.map((entry) => [entry.handle.ref, entry]));
    blocks.settle(blocksOf(this).blocks.map(({ handle, table }) => {
      const entry = known.get(handle.ref) ?? { kind: table ? 't' : 'p', handle, rows: table && new Rows(0) };
      if (table) {
        const rows = new Map(entry.rows.live.map((row) => [row.handle.ref, row]));
        entry.rows.settle(table.rows.map((row) => rows.get(row.handle.ref) ?? { handle: row.handle }), number);
      }
      return entry;
    }), number);
    for (const change of chosen) {
      change.doneBy = number;
      for (const ref of change.blocks) blocks.touch(ref);
    }
  }
}
