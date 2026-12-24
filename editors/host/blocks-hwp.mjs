// How a Hangul file's blocks are numbered: the refs the agent reads (read_document) and the page
// speaks in. The host (hwp.mjs) walks a file through this and the Hangul editor's page
// (../apps/hwp) the document open in it: both hold an rhwp HwpDocument.
const json = (value) => JSON.parse(value);

export const path = (control, cell, para = 0) => JSON.stringify([{ controlIndex: control, cellIndex: cell, cellParaIndex: para }]);

/**
 * The blocks of *doc* in order, and its header and footer lines:
 * - blocks: [{ref, sec, para, global, controls, text, table}], *para* in its section and *global*
 *   across sections, *controls* the paragraph's own, *table* null or {control, tables, rows, cols,
 *   cells: [{ref, row, col, cell, inner, text}]}, the cells' paragraphs by row and column;
 * - lines: [{ref, sec, header, applyTo, para, text}].
 */
export function blocksOf(doc) {
  const lines = [];
  for (const item of json(doc.getHeaderFooterList(0, true, 0)).items ?? []) {
    const kind = item.isHeader ? 'h' : 'f';
    const found = json(doc.getHeaderFooter(item.sectionIdx, item.isHeader, item.applyTo));
    for (let para = 0; para < (found.paraCount ?? 0); para += 1) {
      const numbered = lines.filter(({ ref }) => ref.startsWith(`${kind}${item.sectionIdx}.`)).length;
      lines.push({ ref: `${kind}${item.sectionIdx}.p${numbered}`, sec: item.sectionIdx, header: item.isHeader, applyTo: item.applyTo,
        para, text: json(doc.getHeaderFooterParaInfo(item.sectionIdx, item.isHeader, item.applyTo, para)).text ?? '' });
    }
  }
  const starts = json(doc.getSectionStarts());
  const controls = new Map();
  for (const control of json(doc.getControls())) {
    if (control.list !== 0) continue;
    if (!controls.has(control.para)) controls.set(control.para, []);
    controls.get(control.para).push(control);
  }
  const blocks = [];
  for (let sec = 0; sec < doc.getSectionCount(); sec += 1) {
    for (let para = 0; para < doc.getParagraphCount(sec); para += 1) {
      const global = starts[sec] + para;
      const own = controls.get(global) ?? [];
      const tables = own.filter((control) => control.ctrlId === 'tbl');
      const ref = `${tables.length ? 't' : 'b'}${blocks.length}`;
      const text = doc.getTextRange(sec, para, 0, doc.getParagraphLength(sec, para));
      blocks.push({ ref, sec, para, global, controls: own, text, table: tables.length ? tableOf(doc, ref, sec, para, tables) : null });
    }
  }
  return { blocks, lines };
}

function tableOf(doc, ref, sec, para, tables) {
  const control = tables[0].controlIndex;
  const size = json(doc.getTableDimensions(sec, para, control));
  const cells = [];
  for (let cell = 0; cell < size.cellCount; cell += 1) {
    const { row, col } = json(doc.getCellInfoByPath(sec, para, path(control, cell)));
    const count = doc.getCellParagraphCountByPath(sec, para, path(control, cell));
    for (let inner = 0; inner < count; inner += 1) {
      const at = path(control, cell, inner);
      cells.push({ ref: `${ref}.r${row}.c${col}.p${inner}`, row, col, cell, inner,
        text: doc.getTextInCellByPath(sec, para, at, 0, doc.getCellParagraphLengthByPath(sec, para, at)) });
    }
  }
  cells.sort((a, b) => a.row - b.row || a.col - b.col || a.inner - b.inner);
  return { control, tables, rows: size.rowCount, cols: size.colCount, cells };
}

/** The paragraphs of blocksOf's answer in reading order, headers first and footers last, as words.mjs
 * takes them: {ref, sec, para, text, control, cell, inner} for a cell's, {..., line} for a header or footer
 * line. A table's own paragraph is among them only when it has text. */
export function paragraphsOf({ blocks, lines }) {
  const line = (one) => ({ ref: one.ref, sec: one.sec, para: one.para, text: one.text, line: one });
  return [...lines.filter((one) => one.header).map(line),
    ...blocks.flatMap(({ ref, sec, para, text, table }) => [
      ...(table === null || text.trim() ? [{ ref, sec, para, text }] : []),
      ...(table?.cells ?? []).map((cell) => ({ ref: cell.ref, sec, para, text: cell.text, control: table.control, cell: cell.cell, inner: cell.inner }))]),
    ...lines.filter((one) => !one.header).map(line)];
}
