// The tracked insertions, deletions and moves of a Word file as its XML has them. eigenpal's list of
// revisions joins those that stand beside each other and names where the first begins: it does not say
// that a paragraph's end or a table's row is tracked, which rows one entry stands for, what an object
// among the words is, or which two places are one move's.
//
// Each paragraph is read here into the text eigenpal has for it, in which an object is one U+FFFC. Where
// the two texts are not the same, no place in the paragraph is known (docx.mjs then leaves it alone).
import { childOf, kidsOf, parsed, tagOf, textOf, valueOf } from './xml.mjs';
import { readParts } from './zip.mjs';

const ATOM = '￼';
const STORY = /^word\/(?:document|header\d*|footer\d*|footnotes|endnotes)\.xml$/;
const MARK = /<w:(?:ins|del|moveFrom|moveTo|cellIns|cellDel|cellMerge|\w+Change|customXml(?:Ins|Del|MoveFrom|MoveTo)RangeStart)[\s/>]/;
const CHANGES = ['w:ins', 'w:del', 'w:moveFrom', 'w:moveTo'];
const CELL = { 'w:cellIns': 'ins', 'w:cellDel': 'del', 'w:cellMerge': 'ins' };
// The characters eigenpal's text has for a run's children.
const CHARACTERS = { 'w:tab': '\t', 'w:cr': '\v', 'w:noBreakHyphen': '\u001e', 'w:softHyphen': '\u001f', 'w:sym': '(' };
const BREAKS = { page: '\f', column: '\u000e' };
const WRAPS = ['w:hyperlink', 'w:smartTag', 'w:customXml', 'w:dir', 'w:bdo'];
const WORDS = { ins: 'inserted', del: 'deleted', moveFrom: 'moved away', moveTo: 'moved here' };

const stories = (bytes) => readParts(bytes, (name) => STORY.test(name));

/** Whether a tracked change stands in the file *bytes*, one the editor does not name among them. */
export const marked = (bytes) => [...stories(bytes).values()].some((xml) => MARK.test(xml));

/** Whether *node* holds one of *tags*, at any depth. */
const holds = (node, tags) => kidsOf(node).some((kid) => tags.includes(tagOf(kid)) || holds(kid, tags));

function objectName(node) {
  if (tagOf(node) === 'w:object') return 'embedded object';
  if (holds(node, ['w:txbxContent'])) return 'text box';
  if (holds(node, ['pic:pic', 'v:imagedata'])) return 'picture';
  return holds(node, ['c:chart']) ? 'chart' : 'drawing';
}

/** A w:t's text as it is drawn: its outer spaces only where they are kept. */
function drawn(node) {
  const text = textOf(node).replace(/\r\n|[\r\n\t]/g, ' ');
  return valueOf(node, 'xml:space') === 'preserve' ? text : text.replace(/^ +| +$/g, '');
}

/** Reads one part's stories; *moves* are the names of the move ranges open, which may run over paragraphs. */
function reader() {
  const moves = new Map();

  const change = (node, tag = tagOf(node).slice(2)) => ({ tag, author: valueOf(node, 'w:author') ?? '', date: valueOf(node, 'w:date') ?? '',
    move: tag.startsWith('move') ? [...moves.values()].findLast((range) => range.tag === tag)?.name ?? null : null });
  const changeIn = (node) => {
    const mark = kidsOf(node).filter((kid) => CHANGES.includes(tagOf(kid))).at(-1);
    return mark === undefined ? null : change(mark);
  };
  /** Whether *node* opened or closed the range of a move. */
  const ranged = (node) => {
    const [, tag, end] = /^w:(moveFrom|moveTo)Range(Start|End)$/.exec(tagOf(node)) ?? [];
    if (end === 'Start') moves.set(`${tag}${valueOf(node, 'w:id')}`, { tag, name: valueOf(node, 'w:name') });
    else if (end === 'End') moves.delete(`${tag}${valueOf(node, 'w:id')}`);
    return end !== undefined;
  };

  /** A paragraph: its *text*; its *tracks* [{start, end, changes}], the outer change first; what stands at
   * each U+FFFC (*names*, and *notes* the note it refers to); the change its own end stands in (*mark*). */
  function paragraph(node, rows, cell) {
    const record = { text: '', tracks: [], names: new Map(), notes: new Map(), mark: null, rows, cell };
    const open = [];
    const fields = [];
    const put = (words) => {
      const field = fields.find((one) => !one.shown);
      if (field) {
        if (field.result !== undefined && words !== ATOM) field.result += words;
        return;
      }
      const start = record.text.length;
      record.text += words;
      const last = record.tracks.at(-1);
      if (!open.length || !words) return;
      if (last?.end === start && last.changes.length === open.length && last.changes.every((one, at) => one === open[at])) last.end += words.length;
      else record.tracks.push({ start, end: record.text.length, changes: [...open] });
    };
    const object = (name, note) => {
      if (!fields.some((one) => !one.shown)) {
        record.names.set(record.text.length, name);
        if (note) record.notes.set(record.text.length, note);
      }
      put(ATOM);
    };
    const run = (node) => {
      for (const part of kidsOf(node)) {
        const tag = tagOf(part);
        if (tag === 'w:t' || tag === 'w:delText') put(drawn(part));
        else if (Object.hasOwn(CHARACTERS, tag)) put(CHARACTERS[tag]);
        else if (tag === 'w:br') put(BREAKS[valueOf(part, 'w:type')] ?? '\v');
        else if (tag === 'w:footnoteReference' || tag === 'w:endnoteReference') {
          const kind = tag.slice(2, -'Reference'.length);
          object(kind, `${kind} ${valueOf(part, 'w:id')}`);
        } else if (['w:drawing', 'w:pict', 'w:object', 'mc:AlternateContent'].includes(tag)) object(objectName(part));
        else if (tag === 'w:fldChar') {
          const type = valueOf(part, 'w:fldCharType');
          if (type === 'begin') {
            // The result of a legacy text field is text to eigenpal; any other field is one object.
            const shown = !!childOf(childOf(part, 'w:ffData'), 'w:textInput');
            const at = record.text.length;
            if (!shown) object('field');
            fields.push({ shown, at });
          } else if (type === 'separate' && fields.length) fields.at(-1).result = '';
          else if (type === 'end' && fields.length) {
            const { shown, at, result } = fields.pop();
            const outer = fields.find((one) => !one.shown);
            if (outer?.result !== undefined && result) outer.result += result;
            else if (!shown && !outer && result) record.names.set(at, `field: ${result}`);
          }
        }
      }
    };
    const inline = (kids) => {
      for (const node of kids) {
        const tag = tagOf(node);
        if (ranged(node)) continue;
        if (tag === 'w:r') {
          const own = changeIn(childOf(node, 'w:rPr')); // one on the run alone, which eigenpal does not list
          if (own) open.push(own);
          run(node);
          if (own) open.pop();
        } else if (CHANGES.includes(tag)) {
          open.push(change(node));
          inline(kidsOf(node));
          open.pop();
        } else if (tag === 'w:sdt') inline(kidsOf(childOf(node, 'w:sdtContent')));
        else if (tag === 'mc:AlternateContent') inline(kidsOf(childOf(node, 'mc:Choice')));
        else if (tag === 'w:fldSimple') object(`field: ${words(node)}`);
        else if (tag === 'm:oMath' || tag === 'm:oMathPara') object('equation');
        else if (WRAPS.includes(tag)) inline(kidsOf(node));
      }
    };
    const words = (node) => (['w:t', 'w:delText'].includes(tagOf(node)) ? drawn(node) : kidsOf(node).map(words).join(''));
    record.mark = changeIn(childOf(childOf(node, 'w:pPr'), 'w:rPr'));
    inline(kidsOf(node));
    return record;
  }

  /** The paragraphs under *kids*, in order. Each knows its cell and the rows it stands in, the innermost
   * first: {change, cells: [{change, paragraphs}], table: [row]}. */
  function blocks(kids, rows = [], table = null, cell = null) {
    return kids.flatMap((node) => {
      const tag = tagOf(node);
      if (ranged(node)) return [];
      if (tag === 'w:p') return [paragraph(node, rows, cell)];
      if (tag === 'w:tbl') return blocks(kidsOf(node), rows, []);
      if (tag === 'w:tr') {
        const row = { change: changeIn(childOf(node, 'w:trPr')), cells: [], table };
        table?.push(row);
        return blocks(kidsOf(node), [row, ...rows], table);
      }
      if (tag === 'w:tc') {
        const own = kidsOf(childOf(node, 'w:tcPr')).find((kid) => Object.hasOwn(CELL, tagOf(kid)));
        const here = { change: own ? change(own, CELL[tagOf(own)]) : null, paragraphs: [] };
        rows[0]?.cells.push(here);
        here.paragraphs = blocks(kidsOf(node), rows, null, here); // those of a table in it too
        return here.paragraphs;
      }
      if (tag === 'w:sdt') return blocks(kidsOf(childOf(node, 'w:sdtContent')), rows, table, cell);
      if (tag === 'mc:AlternateContent') return blocks(kidsOf(childOf(node, 'mc:Choice')), rows, table, cell);
      return tag === 'w:customXml' ? blocks(kidsOf(node), rows, table, cell) : [];
    });
  }
  return blocks;
}

/** The stories of the file *bytes* that hold text, or null when it has no tracked change: [{kind: 'body' |
 * 'edge' (a header or a footer) | 'note', note: the name objects give it, paragraphs}]. */
export function storiesIn(bytes) {
  const parts = stories(bytes);
  if (![...parts.values()].some((xml) => MARK.test(xml))) return null;
  return [...parts].flatMap(([name, xml]) => {
    const root = parsed(xml)?.find((node) => tagOf(node)?.startsWith('w:'));
    const kind = name === 'word/document.xml' ? 'body' : /notes\.xml$/.test(name) ? 'note' : 'edge';
    if (kind !== 'note') return [{ kind, paragraphs: reader()(kidsOf(kind === 'body' ? childOf(root, 'w:body') : root)) }];
    return kidsOf(root).filter((node) => ['w:footnote', 'w:endnote'].includes(tagOf(node)) && [null, 'normal'].includes(valueOf(node, 'w:type')))
      .map((node) => ({ kind, note: `${tagOf(node).slice(2)} ${valueOf(node, 'w:id')}`, paragraphs: reader()(kidsOf(node)) }));
  });
}

/** The change the table row or cell of *record* is in, or null. */
export const rowChange = (record) => record.cell?.change ?? record.rows.find((row) => row.change)?.change ?? null;

export const hasMarks = (record) => record.tracks.length > 0 || record.mark !== null || rowChange(record) !== null;

/** The words that say what *change* did. */
export const wordOf = (change) => WORDS[change.tag];

/** What was done to the text of *record*, as the markup marks it: [{start, end, word}], a deletion
 * before the insertion it stands in; and *end*, what was done to the paragraph's own end. */
export function trackedIn(record) {
  const row = rowChange(record);
  const word = (changes) => wordOf(['del', 'moveFrom', 'moveTo', 'ins'].map((tag) => changes.find((one) => one.tag === tag)).find(Boolean));
  const said = [];
  const put = (start, end, what) => {
    if (end <= start || what === null) return;
    if (said.at(-1)?.end === start && said.at(-1).word === what) said.at(-1).end = end;
    else said.push({ start, end, word: what });
  };
  let at = 0;
  for (const { start, end, changes } of record.tracks) {
    put(at, start, row && wordOf(row));
    put(start, end, word(changes));
    at = end;
  }
  put(at, record.text.length, row && wordOf(row));
  const last = record.mark ?? row;
  return { tracks: said, end: last && wordOf(last) };
}

/** The words of *record* from *start* to *end*, each object among them by its name in brackets. */
export function wordsIn(record, start = 0, end = record.text.length) {
  let out = '';
  for (let at = start; at < end; at += 1) out += record.text[at] === ATOM ? `[${record.names.get(at) ?? 'object'}]` : record.text[at];
  return out;
}
