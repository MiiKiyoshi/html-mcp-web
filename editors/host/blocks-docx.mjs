// How a Word file's blocks are numbered: the refs the agent reads (read_document) and the page speaks
// in. The host (docx.mjs) walks a file through this and the Word editor's page (../apps/docx) the
// document open in it: both ask an automation host of eigenpal's, headless or over the live editor.
import { Refusal } from './ops.mjs';

const ATOM = '￼';
const MODEL = 'model';
const VARIANTS = ['default', 'first', 'even'];

/** What asks *host*: ask(operation) is one operation's answer, and throws where eigenpal refuses it;
 * each(operations) the answers to several reads at once, each null where it refused. */
export function asking(host) {
  return {
    ask(operation) {
      const answer = host.execute({ operations: [operation] });
      const result = answer.results?.[0];
      if (!result || result.status !== 'ok') {
        const error = result?.error ?? answer.error ?? {};
        throw new Error(`${operation.op}: ${error.message ?? error.code ?? 'refused'}`);
      }
      return result.value;
    },
    each(operations) {
      if (!operations.length) return [];
      const answer = host.execute({ operations });
      return operations.map((_, index) => (answer.results?.[index]?.status === 'ok' ? answer.results[index].value : null));
    },
  };
}

/**
 * The blocks of the document *host* (asking's answer) holds, in order, and its header and footer lines:
 * - body: the handle of every paragraph of the body, tables' included;
 * - blocks: [{ref, handle, table}], *table* null or {size, rows: [{handle, cells: [[paragraph handle]]}]};
 * - lines: [{ref, header, handle}].
 */
export function blocksOf({ ask }) {
  const document = ask({ op: 'getDocument' }).handle;
  const scope = ask({ op: 'getBody', document }).handle;
  const paragraphsOf = (body) => ask({ op: 'getParagraphs', body }).handles;
  const body = paragraphsOf(scope);
  let tables;
  try {
    tables = ask({ op: 'getTables', scope: { body: scope } }).handles;
  } catch (error) {
    if (/traversal limit/.test(String(error?.message))) {
      throw new Refusal('the Word editor cannot walk a file this large (it stops at 100,000 table nodes)');
    }
    throw error;
  }
  const tableOf = new Map();
  const shapes = tables.map((table, number) => {
    const size = ask({ op: 'getTable', table }).table;
    const rows = ask({ op: 'getTableRows', table }).handles.map((row) => {
      const cells = ask({ op: 'getTableCells', row }).handles.map((cell) => {
        const paragraphs = paragraphsOf(ask({ op: 'getTableCellBody', cell }).handle);
        for (const paragraph of paragraphs) tableOf.set(paragraph.ref, number);
        return paragraphs;
      });
      return { handle: row, cells };
    });
    return { handle: table, table: { size, rows } };
  });
  const blocks = [];
  const placed = new Set();
  for (const paragraph of body) {
    const number = tableOf.get(paragraph.ref);
    if (number === undefined) {
      blocks.push({ ref: `b${blocks.length}`, handle: paragraph, table: null });
    } else if (!placed.has(number)) {
      placed.add(number);
      blocks.push({ ref: `t${blocks.length}`, ...shapes[number] });
    }
  }
  const lines = [];
  const seen = new Set();
  ask({ op: 'getSections', document }).handles.forEach((section, number) => {
    for (const kind of ['header', 'footer']) {
      let count = 0;
      for (const variant of VARIANTS) {
        let story;
        try { story = ask({ op: 'getFurniture', section, kind, variant }).handle; } catch { continue; }
        for (const handle of paragraphsOf(story)) {
          if (seen.has(handle.ref)) continue;
          seen.add(handle.ref);
          lines.push({ ref: `${kind === 'header' ? 'h' : 'f'}${number}.p${count}`, header: kind === 'header', handle });
          count += 1;
        }
      }
    }
  });
  return { body, blocks, lines };
}

/** The paragraphs of blocksOf's answer that hold text, in reading order, headers first and footers last:
 * [{ref, para, handle}], *para* the number of the block, null for a header or footer line. */
export function paragraphsOf({ blocks, lines }) {
  const line = ({ ref, handle }) => ({ ref, para: null, handle });
  return [...lines.filter((one) => one.header).map(line),
    ...blocks.flatMap(({ ref, handle, table }, para) => (table === null ? [{ ref, para, handle }]
      : table.rows.flatMap((row, r) => row.cells.flatMap((cell, c) => cell.map((one, p) => ({ ref: `${ref}.r${r}.c${c}.p${p}`, para, handle: one })))))),
    ...lines.filter((one) => !one.header).map(line)];
}

export const textOf = ({ ask }, paragraph) => ask({ op: 'getText', target: paragraph, projection: MODEL }).text;

/** What stands at each U+FFFC of *text*, the text of *paragraph*: [{at, picture, field}], *field* null or
 * {code, result}, the words the field shows. */
export function objectsOf({ each }, paragraph, text) {
  const places = [];
  for (let at = text.indexOf(ATOM); at >= 0; at = text.indexOf(ATOM, at + 1)) places.push(at);
  const span = (at) => ({ start: { paragraph, offset: at }, end: { paragraph, offset: at + 1 } });
  const answers = each(places.flatMap((at) => [{ op: 'getInlinePictures', span: span(at) }, { op: 'getFields', span: span(at) }]));
  const handles = places.map((_, index) => answers[2 * index + 1]?.handles?.[0] ?? null);
  const facts = each(handles.filter(Boolean).flatMap((field) => [{ op: 'getField', field }, { op: 'getFieldResult', field }]));
  let fact = 0;
  return places.map((at, index) => {
    const picture = !!answers[2 * index]?.handles?.length;
    if (!handles[index]) return { at, picture, field: null };
    const [code, result] = [facts[fact], facts[fact + 1]];
    fact += 2;
    return { at, picture, field: { code: (code?.field?.code ?? '').trim(), result: result?.text ?? '' } };
  });
}

/** The words the fields of *objects* (objectsOf's answer) show, by offset, as words.mjs takes them. */
export const atomsOf = (objects) => new Map(objects.filter(({ field }) => field?.result).map(({ at, field }) => [at, field.result]));
