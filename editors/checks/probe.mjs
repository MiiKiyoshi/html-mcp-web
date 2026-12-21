// Checks every call html-mcp makes of the pinned editors, on the received files tests/received.py
// writes, and records what it found in <out-dir>/probe.json. Exits 0 only when every check holds.
// usage: node editors/checks/probe.mjs <out-dir> [--studio <rhwp checkout with rhwp-studio/dist built>]
// With --studio it also checks the checkout's commit and version, measures the studio's dist and
// drives it through @rhwp/editor in Chrome (Playwright, the system's Chrome).
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import zlib from 'node:zlib';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { writeSamples } from './samples.mjs';

const EDITORS = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(path.join(EDITORS, 'package.json'));
const args = process.argv.slice(2);
if (!args[0] || args[0].startsWith('--')) {
  console.error('usage: node editors/checks/probe.mjs <out-dir> [--studio <rhwp checkout>]');
  process.exit(2);
}
const OUT = path.resolve(args[0]);
const STUDIO = args.includes('--studio') ? path.resolve(args[args.indexOf('--studio') + 1]) : null;
fs.mkdirSync(OUT, { recursive: true });

const packageDir = (name) => path.join(EDITORS, 'node_modules', ...name.split('/'));
const versionOf = (name) => JSON.parse(fs.readFileSync(path.join(packageDir(name), 'package.json'), 'utf8')).version;
const probe = {
  node: process.version,
  versions: Object.fromEntries(['@rhwp/core', '@rhwp/editor', '@docx-editor.dev/core', '@docx-editor.dev/react',
    '@docx-editor.dev/fonts', '@docx-editor.dev/fonts-cjk', 'react', 'react-dom'].map((name) => [name, versionOf(name)])),
  rhwp: JSON.parse(fs.readFileSync(path.join(EDITORS, 'rhwp.json'), 'utf8')),
  hwp: {}, docx: {}, editor: {}, react: {}, studio: {},
  failures: [],
};
const check = (ok, what) => { if (!ok) probe.failures.push(what); return ok; };
const attempt = (what, run) => {
  try { return run(); } catch (error) { probe.failures.push(`${what}: threw ${String(error).slice(0, 300)}`); return undefined; }
};
const short = (value, length = 400) => (typeof value === 'string' ? value : JSON.stringify(value)).slice(0, length);

/** Each entry of a zip, by name in the order the central directory lists them, uncompressed. */
function unzip(bytes) {
  const data = Buffer.from(bytes);
  const end = data.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  const parts = new Map();
  let at = data.readUInt32LE(end + 16);
  for (let index = data.readUInt16LE(end + 10); index > 0; index -= 1) {
    const method = data.readUInt16LE(at + 10);
    const size = data.readUInt32LE(at + 20);
    const nameLength = data.readUInt16LE(at + 28);
    const offset = data.readUInt32LE(at + 42);
    const name = data.toString('utf8', at + 46, at + 46 + nameLength);
    const start = offset + 30 + data.readUInt16LE(offset + 26) + data.readUInt16LE(offset + 28);
    const raw = data.subarray(start, start + size);
    parts.set(name, method === 8 ? zlib.inflateRawSync(raw) : Buffer.from(raw));
    at += 46 + nameLength + data.readUInt16LE(at + 30) + data.readUInt16LE(at + 32);
  }
  return parts;
}
const xml = (bytes, name) => unzip(bytes).get(name)?.toString('utf8') ?? '';
const count = (text, pattern) => (text.match(pattern) ?? []).length;
const same = (a, b, name) => Buffer.compare(unzip(a).get(name) ?? Buffer.alloc(0), unzip(b).get(name) ?? Buffer.alloc(0)) === 0;

/** The section's top-level hp:p elements: those outside any hp:subList. */
function topParagraphs(section) {
  let depth = 0;
  let found = 0;
  for (const tag of section.matchAll(/<(\/?)hp:(p|subList)\b[^>]*?(\/?)>/g)) {
    if (tag[2] === 'subList') depth += tag[1] ? -1 : tag[3] ? 0 : 1;
    else if (!tag[1] && depth === 0) found += 1;
  }
  return found;
}

const samples = writeSamples(path.join(OUT, 'samples'));
const read = (name) => new Uint8Array(fs.readFileSync(samples[name]));

// ---------------------------------------------------------------- rhwp, headless
const coreDir = packageDir('@rhwp/core');
const { default: init, HwpDocument } = await import('@rhwp/core');
// A rough metric (CJK 1 em, others 0.55 em), as the spike's gen/rhwp_roundtrip.mjs sets it; a
// browser measures with its canvas.
globalThis.measureTextWidth = (font, text) => {
  const size = /([\d.]+)px/.exec(font);
  const px = size ? parseFloat(size[1]) : 13.33;
  let width = 0;
  for (const ch of text) width += (ch.codePointAt(0) > 0x2e80 ? 1 : 0.55) * px;
  return width;
};
await init({ module_or_path: fs.readFileSync(path.join(coreDir, 'rhwp_bg.wasm')) });
const openHwp = (name) => new HwpDocument(read(name));
const SECTION = 'Contents/section0.xml';
const HEADER = 'Contents/header.xml';
const hwp = probe.hwp;

hwp.deterministic = {};
for (const name of ['hangul.hwpx', 'hard.hwpx']) {
  attempt(`hwp determinism ${name}`, () => {
    const doc = openHwp(name);
    const first = doc.exportHwpx();
    const second = doc.exportHwpx();
    const fresh = openHwp(name).exportHwpx();
    const parts = (a, b) => ({ section0: same(a, b, SECTION), header: same(a, b, HEADER),
      prvImage: same(a, b, 'Preview/PrvImage.png'), entries: [...unzip(a).keys()].join(',') === [...unzip(b).keys()].join(',') });
    hwp.deterministic[name] = { sameDocument: parts(first, second), freshLoad: parts(first, fresh),
      entries: [...unzip(first).keys()] };
    check(hwp.deterministic[name].sameDocument.section0 && hwp.deterministic[name].sameDocument.header,
      `hwp ${name}: two exports of one unedited document differ in section0.xml or header.xml`);
  });
}

attempt('hwp insertParagraph', () => {
  const doc = openHwp('hangul.hwpx');
  const text = (i) => doc.getTextRange(0, i, 0, doc.getParagraphLength(0, i));
  const before = [text(1), text(2)];
  const paragraphs = doc.getParagraphCount(0);
  const answer = doc.insertParagraph(0, 1);
  const after = [text(1), text(2), text(3)];
  const where = after[0] === '' && after[1] === before[0] ? 'before' : after[0] === before[0] && after[1] === '' ? 'after' : 'unknown';
  hwp.insertParagraph = where;
  hwp.insertParagraphAnswer = short(answer);
  check(doc.getParagraphCount(0) === paragraphs + 1 && where !== 'unknown', `hwp insertParagraph(0, 1): ${short(after)}`);
  const inserted = where === 'before' ? 1 : 2;
  check(topParagraphs(xml(doc.exportHwpx(), SECTION)) === paragraphs + 1, 'hwp insertParagraph: the export lacks the paragraph');
  hwp.deleteParagraphAnswer = short(doc.deleteParagraph(0, inserted));
  check(doc.getParagraphCount(0) === paragraphs && text(1) === before[0], 'hwp deleteParagraph did not remove the inserted paragraph');
  check(topParagraphs(xml(doc.exportHwpx(), SECTION)) === paragraphs, 'hwp deleteParagraph: the export keeps the paragraph');
});

// The sample's table is the only control of body paragraph 5; its cells count row by row, so
// 서울 (row 2, column 1) is cell 6 after the 3 cells of row 0 and the 2 of row 1.
const TABLE = { para: 5, control: 0 };
const CELL = JSON.stringify([{ controlIndex: 0, cellIndex: 6, cellParaIndex: 0 }]);
hwp.cellPath = 'path_json = JSON array, outermost table first, of {"controlIndex","cellIndex","cellParaIndex"}; '
  + 'cellIndex counts the cells row by row (merged cells once), from the body paragraph parent_para_idx';
attempt('hwp table rows', () => {
  const doc = openHwp('hangul.hwpx');
  const inserted = JSON.parse(doc.insertTableRow(0, TABLE.para, TABLE.control, 2, true));
  let section = xml(doc.exportHwpx(), SECTION);
  check(inserted.ok && inserted.rowCount === 4 && /rowCnt="4"/.test(section) && count(section, /<hp:tr>/g) === 4,
    `hwp insertTableRow(0, 5, 0, 2, true): ${short(inserted)}`);
  const deleted = JSON.parse(doc.deleteTableRow(0, TABLE.para, TABLE.control, 3));
  section = xml(doc.exportHwpx(), SECTION);
  check(deleted.ok && deleted.rowCount === 3 && count(section, /<hp:tr>/g) === 3, `hwp deleteTableRow(0, 5, 0, 3): ${short(deleted)}`);
  hwp.tableRows = { insertTableRow: 'row_idx 0-based; below=true puts the row after it', answer: inserted, deleteAnswer: deleted };
});
attempt('hwp cell text', () => {
  const doc = openHwp('hangul.hwpx');
  check(doc.getTextInCellByPath(0, TABLE.para, CELL, 0, 2) === '서울', 'hwp getTextInCellByPath does not read 서울');
  const insert = doc.insertTextInCellByPath(0, TABLE.para, CELL, 0, '부산');
  const remove = doc.deleteTextInCellByPath(0, TABLE.para, CELL, 2, 2);
  const section = xml(doc.exportHwpx(), SECTION);
  check(doc.getTextInCellByPath(0, TABLE.para, CELL, 0, 10) === '부산' && section.includes('<hp:t>부산</hp:t>')
    && !section.includes('서울'), `hwp cell edit: ${short(insert)} ${short(remove)}`);
  hwp.cellEdit = { insertAnswer: insert, deleteAnswer: remove };
});

// applyCharFormat keys, as rhwp-studio sends them: fontSize in HWPUNIT (1 pt = 100), textColor #RRGGBB.
const LOOKS = [
  [{ bold: true }, (shape) => /<hh:bold\/>/.test(shape)],
  [{ italic: true }, (shape) => /<hh:italic\/>/.test(shape)],
  [{ underline: true }, (shape) => /<hh:underline type="BOTTOM"/.test(shape)],
  [{ textColor: '#FF0000' }, (shape) => /textColor="#FF0000"/.test(shape)],
  [{ fontSize: 1400 }, (shape) => /height="1400"/.test(shape)],
];
hwp.charFormat = {};
for (const [props, holds] of LOOKS) {
  attempt(`hwp applyCharFormat ${short(props)}`, () => {
    const doc = openHwp('hangul.hwpx');
    const answer = doc.applyCharFormat(0, 8, 0, 3, JSON.stringify(props));
    const out = doc.exportHwpx();
    const run = /<hp:run charPrIDRef="(\d+)"><hp:t>마지막<\/hp:t>/.exec(xml(out, SECTION));
    const shape = run ? new RegExp(`<hh:charPr id="${run[1]}"[^>]*>.*?</hh:charPr>`).exec(xml(out, HEADER))?.[0] ?? '' : '';
    hwp.charFormat[Object.keys(props)[0]] = { props, answer: short(answer, 120), charPr: run?.[1] ?? null, holds: holds(shape) };
    check(holds(shape), `hwp applyCharFormat ${short(props)} is not in the exported shape of 마지막`);
  });
}

attempt('hwp setFieldValueByName', () => {
  const doc = openHwp('hangul.hwpx');
  const answer = doc.setFieldValueByName('성명', '홍길동');
  const section = xml(doc.exportHwpx(), SECTION);
  const field = /<hp:fieldBegin[^>]*name="성명".*?<\/hp:ctrl>(.*?)<hp:ctrl><hp:fieldEnd/.exec(section);
  hwp.setFieldValueByName = { answer: short(answer), between: field?.[1] ?? null };
  check(field && field[1].includes('홍길동') && !field[1].includes('이름을 쓰세요'), 'hwp setFieldValueByName did not fill 성명');
});

attempt('hwp getStructure', () => {
  const doc = openHwp('hangul.hwpx');
  hwp.getStructure = Object.fromEntries(['auto', 'outline', 'clause'].map((mode) => [mode, short(doc.getStructure(mode), 300)]));
  // The outline tree has no tables, cells or coordinates, so a walk uses the calls below.
  hwp.walk = 'getSectionCount, getParagraphCount(sec), getControls() (ctrlId, para, controlIndex; "tbl" for tables), '
    + 'getTableDimensions(sec, para, control), getCellInfoByPath, getCellParagraphCountByPath, getTextInCellByPath, '
    + 'getTextRange(sec, para, 0, getParagraphLength(sec, para))';
  for (const [name, para, rows, cells] of [['hangul.hwpx', 5, 3, 8], ['hard.hwpx', 77, 91, 361]]) {
    const other = openHwp(name);
    const tables = JSON.parse(other.getControls()).filter((control) => control.ctrlId === 'tbl' && control.list === 0);
    const size = tables.length ? JSON.parse(other.getTableDimensions(0, tables[0].para, tables[0].controlIndex)) : null;
    hwp[`walk:${name}`] = { paragraphs: other.getParagraphCount(0), tables: tables.map((t) => [t.para, t.controlIndex]), size };
    check(tables.length === 1 && tables[0].para === para && size?.rowCount === rows && size?.cellCount === cells,
      `hwp walk of ${name}: ${short(hwp[`walk:${name}`])}`);
  }
});

attempt('hwp check box', () => {
  const named = Object.getOwnPropertyNames(HwpDocument.prototype).filter((name) => /check/i.test(name));
  hwp.checkbox = false;
  hwp.checkNamedMethods = named;
  // Not a "check" name: setFormValue on the form control that holds the hp:checkBtn.
  const doc = openHwp('hangul.hwpx');
  const tagOf = (bytes) => /<hp:checkBtn[^>]*>/.exec(xml(bytes, SECTION))?.[0] ?? '';
  const unedited = tagOf(doc.exportHwpx());
  const answer = doc.setFormValue(0, 4, 0, JSON.stringify({ value: 1 }));
  const box = tagOf(doc.exportHwpx());
  hwp.setFormValue = { answer: short(answer), checkBtn: box, checked: /value="CHECKED"/.test(box),
    receivedTag: /<hp:checkBtn[^>]*>/.exec(xml(read('hangul.hwpx'), SECTION))?.[0] ?? '', uneditedExportTag: unedited,
    onlyTheValueChanged: unedited.replace('value="UNCHECKED"', 'value="CHECKED"') === box };
});

// ---------------------------------------------------------------- eigenpal, headless
const { createServerAutomationHost, isSolitaryAutomationCommand } = await import('@docx-editor.dev/core/automation');
const DOCUMENT = 'word/document.xml';
const docx = probe.docx;
function openDocx(name) {
  const opened = createServerAutomationHost(read(name));
  if (!opened.ok) throw new Error(`eigenpal refused ${name}: ${short(opened)}`);
  const host = opened.host;
  const run = (operations, extra = {}) => host.execute({ operations, ...extra });
  const ask = (operation) => {
    const answer = run([operation]).results[0];
    if (answer.status !== 'ok') throw new Error(`${operation.op}: ${short(answer)}`);
    return answer.value;
  };
  const body = ask({ op: 'getBody', document: ask({ op: 'getDocument' }).handle }).handle;
  const saved = () => {
    const result = host.save();
    if (!result.ok) throw new Error(`save: ${short(result)}`);
    return result.bytes;
  };
  return { host, run, ask, body, saved, document: () => xml(saved(), DOCUMENT) };
}

docx.deterministic = {};
for (const name of ['word.docx', 'hard.docx']) {
  attempt(`docx determinism ${name}`, () => {
    const one = openDocx(name);
    const first = one.saved();
    const second = one.saved();
    const fresh = openDocx(name).saved();
    const ids = (bytes) => (xml(bytes, DOCUMENT).match(/w14:paraId="[0-9A-F]+"/g) ?? []).join();
    const parts = (a, b) => Object.fromEntries([...unzip(a).keys()].map((part) => [part, same(a, b, part)]));
    docx.deterministic[name] = { sameHost: parts(first, second), freshHost: parts(first, fresh),
      paraIdsStableAcrossHosts: ids(first) === ids(fresh) };
    check(same(first, second, DOCUMENT), `docx ${name}: two saves of one unedited host differ in document.xml`);
  });
}

attempt('docx scoped cell edit', () => {
  const doc = openDocx('word.docx');
  const unscoped = doc.ask({ op: 'search', scope: { body: doc.body }, text: 'D' }).spans[0];
  const firstHit = doc.ask({ op: 'getText', target: unscoped.start.paragraph }).text;
  const table = doc.ask({ op: 'getTables', scope: { body: doc.body } }).handles[0];
  const row = doc.ask({ op: 'getTableRows', table }).handles[1];
  const cell = doc.ask({ op: 'getTableCells', row }).handles[1];
  const cellBody = doc.ask({ op: 'getTableCellBody', cell }).handle;
  const span = doc.ask({ op: 'search', scope: { body: cellBody }, text: 'D' }).spans[0];
  doc.ask({ op: 'replaceSpan', span, text: 'D edited' });
  const document = doc.document();
  docx.cellEdit = { unscopedFirstHit: firstHit, calls: 'getTables{scope:{body}} > getTableRows{table} > getTableCells{row} '
    + '> getTableCellBody{cell} > search{scope:{body: cellBody}, text} > replaceSpan{span, text}' };
  check(document.includes('<w:t>D edited</w:t>') && document.includes('Dear reader, this paragraph has a '),
    'docx: the cell edit scoped to the table did not change D alone');
});

attempt('docx row deletion', () => {
  const doc = openDocx('word.docx');
  const table = doc.ask({ op: 'getTables', scope: { body: doc.body } }).handles[0];
  const first = doc.ask({ op: 'getParagraphs', body: doc.body }).handles[0];
  const together = doc.run([{ op: 'updateTable', table, mutation: { kind: 'deleteRows', index: 2, count: 1 } },
    { op: 'setFont', span: { paragraph: first }, font: { bold: true } }]);
  const alone = doc.run([{ op: 'updateTable', table, mutation: { kind: 'deleteRows', index: 2, count: 1 } }]);
  const rows = count(doc.document(), /<w:tr[ >]/g);
  docx.deleteRow = 'updateTable {table, mutation: {kind: "deleteRows", index, count}}, alone in its batch';
  docx.deleteRowWithOtherOps = together.results.map((result) => result.error?.code ?? result.status);
  check(alone.ok && rows === 2, `docx updateTable deleteRows: ok ${alone.ok}, ${rows} rows`);
  // deleteParagraph on the only paragraph of a cell of the last row, F: does a w:tr go?
  const other = openDocx('word.docx');
  const cellParagraph = other.ask({ op: 'getParagraphs', body: other.body }).handles[16];
  const deleted = other.run([{ op: 'deleteParagraph', paragraph: cellParagraph }]);
  const after = other.document();
  docx.deleteParagraphInRow = { result: deleted.results[0]?.error?.code ?? deleted.results[0]?.status,
    rows: count(after, /<w:tr[ >]/g), fKept: after.includes('<w:t>F</w:t>') };
  docx.solitary = Object.fromEntries([
    ['insertTableRows', { op: 'insertTableRows', row: { kind: 'tableRow', ref: 'x' }, location: 'after', count: 1 }],
    ['updateTable deleteRows', { op: 'updateTable', table: table, mutation: { kind: 'deleteRows', index: 0, count: 1 } }],
    ['setFont', { op: 'setFont', span: { paragraph: first }, font: { bold: true } }],
  ].map(([name, operation]) => [name, isSolitaryAutomationCommand(operation)]));
});

attempt('docx legacy text field', () => {
  const doc = openDocx('word.docx');
  const codes = doc.ask({ op: 'getFields', span: { body: doc.body } }).handles
    .map((field) => doc.ask({ op: 'getField', field }).field.code.trim());
  docx.fieldsListed = codes;
  docx.setFieldResult = codes.includes('FORMTEXT') ? 'listed' : false;
  // FORMTEXT is not a field to eigenpal; its result is text replaceSpan reaches.
  const paragraph = doc.ask({ op: 'getParagraphs', body: doc.body }).handles[9];
  const span = doc.ask({ op: 'search', scope: { paragraph }, text: '2026' }).spans[0];
  doc.ask({ op: 'replaceSpan', span, text: '2027' });
  const document = doc.document();
  docx.formTextResult = 'replaceSpan on the result text, searched in the field\'s paragraph';
  check(/<w:name w:val="Year"\/>.*?FORMTEXT.*?w:fldCharType="separate".*?<w:t>2027<\/w:t>.*?w:fldCharType="end"/.test(document),
    'docx: the FORMTEXT result did not become 2027 inside its field');
});

attempt('docx content controls', () => {
  const doc = openDocx('word.docx');
  const controls = doc.ask({ op: 'getContentControls', scope: { body: doc.body } }).handles;
  const named = (name) => controls.find((control) => [
    doc.ask({ op: 'getContentControlTitle', contentControl: control }).text,
    doc.ask({ op: 'getContentControlTag', contentControl: control }).text].includes(name));
  doc.ask({ op: 'setContentControlValue', contentControl: named('이름'), value: { kind: 'text', text: '이영희' } });
  doc.ask({ op: 'setContentControlValue', contentControl: named('동의'), value: { kind: 'checkbox', checked: true } });
  const document = doc.document();
  const box = /<w:sdt><w:sdtPr><w:alias w:val="동의"\/>.*?<\/w:sdt>/.exec(document)?.[0] ?? '';
  docx.contentControls = { text: document.includes('이영희'), checkbox: /<w14:checked w14:val="1"\/>/.test(box),
    checkboxContent: /<w:sym w:char="2612"/.test(box) ? 'w:sym 2612' : /<w:t>☒<\/w:t>/.test(box) ? 'w:t ☒' : box,
    placeholderFlagKept: /<w:showingPlcHdr\/>/.test(document) };
  check(docx.contentControls.text && docx.contentControls.checkbox, `docx setContentControlValue: ${short(docx.contentControls)}`);
});

const FONTS = [
  [{ bold: true }, /<w:b\/>/], [{ italic: true }, /<w:i\/>/], [{ underline: 'Single' }, /<w:u w:val="single"\/>/],
  [{ color: '#FF0000' }, /<w:color w:val="FF0000"\/>/], [{ size: 14 }, /<w:sz w:val="28"\/>/],
];
docx.setFont = {};
for (const [font, pattern] of FONTS) {
  attempt(`docx setFont ${short(font)}`, () => {
    const doc = openDocx('word.docx');
    const span = doc.ask({ op: 'search', scope: { body: doc.body }, text: 'Closing' }).spans[0];
    doc.ask({ op: 'setFont', span, font });
    const run = /<w:r>(?:(?!<w:r>).)*?<w:t[^>]*>Closing<\/w:t><\/w:r>/.exec(doc.document())?.[0] ?? '';
    docx.setFont[Object.keys(font)[0]] = { font, run };
    check(pattern.test(run), `docx setFont ${short(font)}: ${run}`);
  });
}

attempt('docx insertParagraph', () => {
  const doc = openDocx('word.docx');
  const anchor = doc.ask({ op: 'getParagraphs', body: doc.body }).handles[1];
  doc.ask({ op: 'insertParagraph', anchor: { paragraph: anchor }, where: 'after', text: 'New paragraph.' });
  const document = doc.document();
  docx.insertParagraph = '{op: "insertParagraph", anchor: {paragraph} | {body, at: "first"|"last"}, where: "before"|"after", text}';
  check(document.indexOf('plain ending.') < document.indexOf('New paragraph.')
    && document.indexOf('New paragraph.') < document.indexOf('A centred'), 'docx insertParagraph did not put the paragraph after its anchor');
});

attempt('docx expectedRevision', () => {
  const doc = openDocx('word.docx');
  const paragraph = doc.ask({ op: 'getParagraphs', body: doc.body }).handles[0];
  const moved = doc.run([{ op: 'setFont', span: { paragraph }, font: { bold: true } }]);
  const stale = doc.run([{ op: 'setFont', span: { paragraph }, font: { italic: true } }], { expectedRevision: moved.revision - 1 });
  docx.staleCode = stale.results[0]?.error?.code ?? null;
  docx.staleResponse = { ok: stale.ok, changed: stale.changed, revision: stale.revision };
  check(!stale.ok && !stale.changed && docx.staleCode === 'stale-revision', `docx expectedRevision: ${short(stale)}`);
});

// ---------------------------------------------------------------- the editors' page surfaces
const EDITOR_METHODS = ['loadFile', 'exportHwpx', 'getSelectionContext', 'focusTarget', 'onDocumentChanged'];
attempt('@rhwp/editor surface', () => {
  const source = fs.readFileSync(path.join(packageDir('@rhwp/editor'), 'index.js'), 'utf8');
  const types = fs.readFileSync(path.join(packageDir('@rhwp/editor'), 'index.d.ts'), 'utf8');
  probe.editor.methods = Object.fromEntries(EDITOR_METHODS.map((name) => [name,
    new RegExp(`\\n  (async )?${name}\\(`).test(source) && types.includes(`${name}(`)]));
  probe.editor.commands = /readonly commands: \{\s*list\(\): Promise<CommandInfo\[\]>/.test(types);
  check(Object.values(probe.editor.methods).every(Boolean) && probe.editor.commands, `@rhwp/editor: ${short(probe.editor)}`);
});

attempt('@docx-editor.dev/react surface', () => {
  const types = fs.readFileSync(path.join(packageDir('@docx-editor.dev/react'), 'dist', 'index.d.ts'), 'utf8');
  const core = fs.readdirSync(path.join(packageDir('@docx-editor.dev/core'), 'dist')).filter((file) => file.endsWith('.d.ts'))
    .map((file) => fs.readFileSync(path.join(packageDir('@docx-editor.dev/core'), 'dist', file), 'utf8')).join('\n');
  const names = {
    'props.document (bytes)': /\n {4}document\?: DocumentSource;/.test(types) && /type DocumentSource = ArrayBuffer \| Uint8Array/.test(core),
    'props.mode "view" (read only)': /\n {4}mode\?: EditorMode;/.test(types) && /type EditorMode = 'edit' \| 'view' \| 'suggesting'/.test(types),
    'props.fonts': /\n {4}fonts\?: FontConfiguration/.test(types),
    'props.onChange': /\n {4}onChange\?: \(change: DocumentChange\) => void;/.test(types),
    'ref.save() -> ArrayBuffer': /\n {4}save\(\): Promise<ArrayBuffer \| null>;/.test(types),
    'ref.snapshot().selection': /\n {4}snapshot\(options\?/.test(types) && /readonly selection: DocRange \| null;/.test(core),
  };
  probe.react = names;
  check(Object.values(names).every(Boolean), `@docx-editor.dev/react: ${short(names)}`);
});

// ---------------------------------------------------------------- rhwp-studio
async function probeStudio(checkout) {
  const studio = probe.studio;
  const git = (...rest) => execFileSync('git', ['-C', checkout, ...rest], { encoding: 'utf8' }).trim();
  studio.commit = git('rev-parse', 'HEAD');
  studio.version = JSON.parse(fs.readFileSync(path.join(checkout, 'rhwp-studio', 'package.json'), 'utf8')).version;
  check(studio.commit === probe.rhwp.commit, `studio checkout at ${studio.commit}, rhwp.json names ${probe.rhwp.commit}`);
  check(studio.version === probe.rhwp.core && studio.version === probe.versions['@rhwp/core'],
    `rhwp-studio ${studio.version}, rhwp.json core ${probe.rhwp.core}, installed @rhwp/core ${probe.versions['@rhwp/core']}`);
  const dist = path.join(checkout, 'rhwp-studio', 'dist');
  const files = fs.readdirSync(dist, { recursive: true }).map((file) => path.join(dist, file)).filter((file) => fs.statSync(file).isFile());
  const sizeOf = (filter) => files.filter(filter).reduce((sum, file) => sum + fs.statSync(file).size, 0);
  const wasm = files.find((file) => /assets[\\/]rhwp_bg-[^\\/]*\.wasm$/.test(file));
  studio.dist = { bytes: sizeOf(() => true), files: files.length, fonts: sizeOf((file) => file.includes(`${path.sep}fonts${path.sep}`)),
    samples: sizeOf((file) => file.includes(`${path.sep}samples${path.sep}`)), wasm: wasm ? fs.statSync(wasm).size : null,
    wasmIsTheInstalledCore: wasm ? Buffer.compare(fs.readFileSync(wasm), fs.readFileSync(path.join(coreDir, 'rhwp_bg.wasm'))) === 0 : false };
  check(studio.dist.wasmIsTheInstalledCore, 'the studio dist does not carry the installed @rhwp/core WebAssembly');

  // The studio is built for the site root, so it is served there, beside a host page and @rhwp/editor.
  const editorDir = packageDir('@rhwp/editor');
  const hangul = fs.readFileSync(samples['hangul.hwpx']);
  const host = '<!doctype html><meta charset="utf-8"><div id="c" style="width:1200px;height:900px"></div>'
    + '<script type="module">import { createEditor } from "/__editor/index.js";'
    + 'window.editor = await createEditor("#c", { studioUrl: location.origin + "/" }); window.ready = true;</script>';
  const types = { '.js': 'text/javascript', '.mjs': 'text/javascript', '.wasm': 'application/wasm', '.css': 'text/css',
    '.html': 'text/html', '.json': 'application/json', '.woff2': 'font/woff2', '.svg': 'image/svg+xml', '.png': 'image/png' };
  const server = http.createServer((request, response) => {
    const url = decodeURIComponent(new URL(request.url, 'http://x').pathname);
    let file = null;
    if (url === '/__host.html') return response.writeHead(200, { 'content-type': 'text/html' }).end(host);
    if (url === '/__sample.hwpx') return response.writeHead(200, { 'content-type': 'application/octet-stream' }).end(hangul);
    if (url.startsWith('/__editor/')) file = path.join(editorDir, url.slice('/__editor/'.length));
    else file = path.join(dist, url === '/' ? 'index.html' : url);
    if (!file.startsWith(editorDir) && !file.startsWith(dist)) return response.writeHead(403).end();
    if (!fs.existsSync(file) || !fs.statSync(file).isFile()) return response.writeHead(404).end();
    response.writeHead(200, { 'content-type': types[path.extname(file)] ?? 'application/octet-stream' });
    fs.createReadStream(file).pipe(response);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const { chromium } = require('playwright');
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await (await browser.newContext({ serviceWorkers: 'block' })).newPage();
    const outside = new Set();
    const missing = new Set();
    page.on('request', (request) => { if (!/^(http:\/\/127\.0\.0\.1:\d+|blob:|data:)/.test(request.url())) outside.add(request.url()); });
    page.on('response', (response) => { if (response.status() === 404) missing.add(new URL(response.url()).pathname); });
    await page.goto(`${origin}/__host.html`);
    await page.waitForFunction(() => window.ready === true, null, { timeout: 60000 });
    const found = await page.evaluate(async (methods) => {
      const editor = window.editor;
      const bytes = await (await fetch('/__sample.hwpx')).arrayBuffer();
      const loaded = await editor.loadFile(bytes, 'hangul.hwpx');
      const exported = await editor.exportHwpx();
      const selection = await editor.getSelectionContext().catch((error) => `threw ${error}`);
      const focus = await editor.focusTarget({ kind: 'body_paragraph', section: 0, paragraph: 2, charOffset: 0, length: 12 })
        .catch((error) => `threw ${error}`);
      const focused = await editor.getSelectionContext().catch((error) => `threw ${error}`);
      const unsubscribe = editor.onDocumentChanged(() => {});
      unsubscribe();
      const commands = await editor.commands.list();
      // The find commands read no parameters; without a dialog they refuse.
      const findWithoutDialog = await editor.commands.execute('edit:find', { query: '예산' }, { allowDialog: false })
        .catch((error) => `threw ${error}`);
      // hwpctrl's SelectText moves the plugin's own cursor, not the selection the owner sees.
      let hwpctrl = null;
      try {
        const plugin = await editor.plugins.load('hwpctrl');
        const selectText = await editor.hwpctrl.call('SelectText', [1, 0, 1, 4]);
        hwpctrl = { methods: plugin.methods, selectText, selectionAfter: await editor.getSelectionContext() };
      } catch (error) { hwpctrl = `threw ${error}`; }
      return { loaded, exportedBytes: exported.length, selection, focus, focused, findWithoutDialog, hwpctrl,
        commands: commands.map((command) => command.id),
        finding: commands.filter((command) => /find|search|replace|goto|select/i.test(command.id))
          .map((command) => ({ id: command.id, opensDialog: command.opensDialog ?? false })),
        methods: Object.fromEntries(methods.map((name) => [name, typeof editor[name] === 'function'])) };
    }, EDITOR_METHODS);
    studio.live = { loaded: found.loaded, exportedBytes: found.exportedBytes, selection: found.selection, focus: found.focus,
      selectionAfterFocus: found.focused, findWithoutDialog: found.findWithoutDialog, hwpctrl: found.hwpctrl, methods: found.methods, commandCount: found.commands.length, outsideRequests: [...outside], missing: [...missing] };
    studio.commands = found.commands;
    // Find, replace and go-to open the studio's dialogs and read no parameters; the selection the
    // owner sees moves only by focusTarget, which selects a whole body paragraph.
    studio.find = found.finding;
    check(found.focused?.target?.paragraph === 2 && found.focused?.collapsed === false,
      `studio focusTarget did not select paragraph 2: ${short(found.focused)}`);
    check(found.loaded?.pageCount >= 1 && found.exportedBytes > 0, `studio did not load or export the sample: ${short(found)}`);
    check(Object.values(found.methods).every(Boolean), `studio editor methods: ${short(found.methods)}`);
    check(outside.size === 0, `the studio asked outside the server: ${[...outside].slice(0, 5).join(' ')}`);
  } finally {
    await browser.close();
    server.close();
  }
}
if (STUDIO) {
  try { await probeStudio(STUDIO); } catch (error) { probe.failures.push(`studio: threw ${String(error).slice(0, 300)}`); }
} else {
  probe.studio = 'not checked: run with --studio <rhwp checkout with rhwp-studio/dist built>';
}

fs.writeFileSync(path.join(OUT, 'probe.json'), `${JSON.stringify(probe, null, 2)}\n`);
console.log(probe.failures.length ? `probe: ${probe.failures.length} failed\n${probe.failures.join('\n')}` : 'probe: every check holds');
console.log(`wrote ${path.join(OUT, 'probe.json')}`);
process.exit(probe.failures.length ? 1 : 0);
