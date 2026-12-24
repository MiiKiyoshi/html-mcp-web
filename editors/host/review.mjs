// The review a file carries beside its words: its tracked changes, named k0, k1, … and its comments,
// named m0, m1, … each numbered as the file reads (headers, body, notes, footers; a comment's replies
// after it). The names hold for that revision of the file, as block refs do. Everything said here of
// a change or a comment is the document's own text: the answer is JSON, so it cannot write an entry.
import { Refusal } from './ops.mjs';
import { readParts } from './zip.mjs';

const VARIANTS = ['default', 'first', 'even'];
// eigenpal's names for the kinds of change; any other is one of looks (a font, a style, a numbering).
const KINDS = { Insert: 'insert', CellInsertion: 'insert', Delete: 'delete', CellDeletion: 'delete', MovedFrom: 'move', MovedTo: 'move' };
const WHY = { 'locked-content': 'a locked field holds it', 'bound-content': 'a field bound to data holds it',
  'paired-change': 'it goes with another change of the same paragraph or row; name both together' };
// How much of a change's or a comment's words an entry tells, in UTF-16 units.
const MOST_WORDS = 2000;

/** *text* as an entry tells it: without the places of objects, and not past MOST_WORDS. */
function told(text) {
  const plain = String(text ?? '').replaceAll('￼', '');
  return plain.length > MOST_WORDS ? `${plain.slice(0, MOST_WORDS).replace(/[\uD800-\uDBFF]$/, '')}…` : plain;
}

/** The entries as the host answers them: without what only an edit needs. */
export const entries = (found) => found.map(({ handle, parts, body, blocks, replies, ...entry }) => (
  replies === undefined ? entry : { ...entry, replies: entries(replies) }));

/** The entry of *found* that *id* names, not yet decided or deleted by the batch; else a refusal. */
export function named(found, id, what, at) {
  const entry = found.find((one) => one.id === id);
  if (!entry) throw new Refusal(`${at}: there is no ${what} ${id} in this file`);
  if (entry.doneBy !== undefined) throw new Refusal(`${at}: op ${entry.doneBy} ${what === 'change' ? 'decided' : 'deleted'} ${id}`);
  return entry;
}

// Word: *host* is asking's answer (blocks-docx.mjs), *refs* the block ref of each paragraph's handle.

/** The bodies text stands in, in reading order, each before those of the text boxes anchored in it. */
function storiesOf(host) {
  const { ask, each } = host;
  const document = ask({ op: 'getDocument' }).handle;
  const handles = (operations, key) => each(operations).map((answer) => answer?.[key]).filter(Boolean);
  const sections = ask({ op: 'getSections', document }).handles;
  const edges = sections.flatMap((section) => ['header', 'footer'].flatMap((kind) => VARIANTS.map((variant) => ({ op: 'getFurniture', section, kind, variant }))));
  const furniture = each(edges).map((answer) => answer?.handle ?? null);
  // One the section does not have is an empty body, and any question about that is slow: which stand is
  // asked once, and again only when a decision took a section away.
  if (host.standing?.sections !== sections.length) {
    host.standing = { sections: sections.length, edges: furniture.map((body) => body !== null && ask({ op: 'getParagraphs', body }).handles.length > 0) };
  }
  const edge = (kind) => furniture.filter((_, index) => edges[index].kind === kind && host.standing.edges[index]);
  const notes = handles(handles(['footnote', 'endnote'].map((noteKind) => ({ op: 'getNotes', document, noteKind })), 'handles').flat()
    .map((note) => ({ op: 'getNoteBody', note })), 'handle');
  const withBoxes = (bodies) => {
    const shapes = each(bodies.map((body) => ({ op: 'getShapes', span: { body }, types: ['TextBox'] })));
    return bodies.flatMap((body, index) => [body, ...handles((shapes[index]?.handles ?? []).map((shape) => ({ op: 'getShapeBody', shape })), 'handle')]);
  };
  return [...withBoxes([...edge('header'), ask({ op: 'getBody', document }).handle]), ...notes, ...withBoxes(edge('footer'))];
}

/** Every tracked change the editor names, in order: [{handle, body}]. */
function revisionsOf(host) {
  const found = new Map(); // sections share their headers
  const bodies = storiesOf(host);
  host.each(bodies.map((body) => ({ op: 'getRevisions', body }))).forEach((answer, index) => {
    if (answer === null) throw new Error('getRevisions: refused'); // never "none" for a story that could not be read
    for (const handle of answer.handles) if (!found.has(handle.ref)) found.set(handle.ref, { handle, body: bodies[index] });
  });
  return [...found.values()];
}

/** Reads the words of spans of a body: {words, whole, place, refs}, place the
 * number of its first paragraph and the offset there, refs those of the paragraphs it runs over. */
function reader(host, refs) {
  const bodies = new Map();
  const texts = new Map();
  const text = (paragraph) => {
    if (!texts.has(paragraph.ref)) texts.set(paragraph.ref, host.ask({ op: 'getText', target: paragraph, projection: 'model' }).text);
    return texts.get(paragraph.ref);
  };
  const paragraphs = (body) => {
    if (!bodies.has(body.ref)) {
      const handles = host.ask({ op: 'getParagraphs', body }).handles;
      bodies.set(body.ref, { handles, number: new Map(handles.map(({ ref }, index) => [ref, index])) });
    }
    return bodies.get(body.ref);
  };
  const over = (body, span) => {
    const { handles, number } = paragraphs(body);
    const [first, last] = [number.get(span?.start.paragraph.ref), number.get(span?.end.paragraph.ref)];
    return first === undefined || last === undefined ? [] : handles.slice(first, last + 1);
  };
  return {
    words: (body, span) => {
      const run = over(body, span);
      return run.map((paragraph, index) => text(paragraph).slice(index === 0 ? span.start.offset : 0,
        index === run.length - 1 ? span.end.offset : undefined)).join('\n');
    },
    whole: (body, span) => over(body, span).map(text).join('\n'),
    place: (body, span) => [paragraphs(body).number.get(span?.start.paragraph.ref) ?? Number.MAX_SAFE_INTEGER, span?.start.offset ?? 0],
    refs: (body, span) => over(body, span).map(({ ref }) => refs.get(ref)).filter(Boolean),
  };
}

/** Whether *a* and *b*, one after the other in the text, are the two halves of one replacement. */
const replaces = (a, b) => [a.type, b.type].sort().join() === 'Delete,Insert' && a.words !== '' && b.words !== ''
  && a.span.end.paragraph.ref === b.span.start.paragraph.ref && a.span.end.offset === b.span.start.offset;

/** What tells two changes apart when the editor names them anew: their kind, author and date. */
const signature = (type, author, date) => [type, author, date].join('\0');

/**
 * The file's tracked changes: [{id, kind, author, date, block, before, after}], and for an edit the
 * editor's *parts* of it ([{handle, place in the listing, signature}]), the *body* it stands in and the
 * *blocks* it runs over. A deletion beside an
 * insertion by the same author at the same time is one replacement, and the two places of a move are
 * one move, so neither is decided by half. *block* is null in a note or a text box, which read_document has no refs for.
 */
export function changesOf(host, refs) {
  const listed = revisionsOf(host);
  const facts = host.each(listed.flatMap(({ handle }) => ['getRevisionType', 'getRevisionAuthor', 'getRevisionDate', 'getRevisionRange']
    .map((op) => ({ op, revision: handle }))));
  const read = reader(host, refs);
  const halves = listed.map(({ handle, body }, index) => {
    const [type, author, date, range] = facts.slice(4 * index, 4 * index + 4);
    const span = range?.span;
    return { handle, place: index, body, span, type: type?.text ?? '', author: author?.text ?? '', date: date?.text ?? '', words: read.words(body, span) };
  });
  const together = (a, b) => a.author === b.author && a.date === b.date && a.body.ref === b.body.ref;
  const taken = new Set();
  const changes = [];
  halves.forEach((half, index) => {
    if (taken.has(half)) return;
    let kind = KINDS[half.type] ?? 'format';
    let mate;
    const next = halves[index + 1];
    if (next && together(half, next) && replaces(half, next)) {
      kind = 'replace';
      mate = next;
    } else if (kind === 'move') {
      const others = halves.filter((one) => !taken.has(one) && KINDS[one.type] === 'move' && one.type !== half.type && together(half, one));
      mate = others.find((one) => one.words === half.words) ?? (others.length === 1 ? others[0] : undefined);
    }
    const both = mate ? [half, mate] : [half];
    for (const one of both) taken.add(one);
    const old = both.find(({ type }) => type === 'Delete' || type === 'CellDeletion' || type === 'MovedFrom');
    const fresh = both.find((one) => one !== old);
    const looks = kind === 'format' ? half.words || read.whole(half.body, half.span) : null;
    const blocks = both.flatMap((one) => read.refs(one.body, one.span));
    changes.push({ id: `k${changes.length}`, kind, author: half.author, date: half.date, block: blocks[0] ?? null,
      before: told(looks ?? old?.words), after: told(looks ?? fresh?.words), body: half.body, blocks,
      parts: both.map((one) => ({ handle: one.handle, place: one.place, signature: signature(one.type, one.author, one.date) })) });
  });
  return changes;
}

const refsOf = (listed) => new Set(listed.map(({ handle }) => handle.ref));

/** What of *changes* the editor can both accept and reject, by id: each way is tried on a copy of the
 * file that open() gives, for all changes at once. */
export function decidable(open, changes, host) {
  const stuck = new Set();
  for (const action of ['accept', 'reject']) {
    const copy = Object.assign(open(), { standing: host.standing });
    const listed = revisionsOf(copy); // a copy names its changes in the same order
    for (const body of new Map(listed.map((one) => [one.body.ref, one.body])).values()) {
      try { copy.ask({ op: 'resolveRevisionBatch', body, action }); } catch { /* the body keeps them all */ }
    }
    const left = refsOf(revisionsOf(copy));
    listed.forEach(({ handle }, index) => { if (left.has(handle.ref)) stuck.add(index); });
  }
  return new Set(changes.filter(({ parts }) => !parts.some(({ place }) => stuck.has(place))).map(({ id }) => id));
}

/** Accepts or rejects those of *changes* that *ids* name ("all" that still stand): these, whole, and no
 * other, else a refusal. Answers them. The editor itself says "ok" to a decision it made in part, and
 * names some of the others anew after one, so what is left is held against what should be. */
export function decide(host, changes, ids, accept, at) {
  const waiting = changes.filter(({ doneBy }) => doneBy === undefined);
  const chosen = ids === 'all' ? waiting : [...new Set(ids)].map((id) => named(changes, id, 'change', at));
  const others = waiting.filter((change) => !chosen.includes(change));
  let why = null;
  for (const body of new Map(chosen.map((change) => [change.body.ref, change.body])).values()) {
    const revisions = chosen.filter((change) => change.body.ref === body.ref).flatMap(({ parts }) => parts.map(({ handle }) => handle));
    const { result } = host.ask({ op: 'resolveRevisionBatch', body, action: accept ? 'accept' : 'reject', revisions });
    why ??= result.skipped[0]?.detail ?? result.skipped[0]?.reason ?? null;
  }
  const left = revisionsOf(host).map(({ handle }) => handle);
  const refs = new Set(left.map(({ ref }) => ref));
  const names = (some) => some.map(({ id }) => id).slice(0, 10).join(', ');
  const kept = chosen.filter(({ parts }) => parts.some(({ handle }) => refs.has(handle.ref)));
  if (kept.length || why !== null) {
    throw new Refusal(`${at}: ${names(kept.length ? kept : chosen)} cannot be decided: ${WHY[why] ?? `the editor keeps it${why ? ` (${why})` : ''}`}`);
  }
  const due = others.flatMap(({ parts }) => parts).sort((a, b) => a.place - b.place);
  const anew = left.filter((handle, index) => handle.ref !== due[index]?.handle.ref);
  const facts = host.each(anew.flatMap((revision) => ['getRevisionType', 'getRevisionAuthor', 'getRevisionDate'].map((op) => ({ op, revision }))));
  const signed = new Map(anew.map(({ ref }, index) => [ref, signature(...facts.slice(3 * index, 3 * index + 3).map((fact) => fact?.text ?? ''))]));
  if (left.length !== due.length || due.some((part, index) => (signed.get(left[index].ref) ?? part.signature) !== part.signature)) {
    const gone = others.filter(({ parts }) => parts.some(({ handle }) => !refs.has(handle.ref)));
    // Those named anew look gone too: only where the numbers agree are they surely the ones.
    const sure = gone.flatMap(({ parts }) => parts).filter(({ handle }) => !refs.has(handle.ref)).length === due.length - left.length;
    throw new Refusal(sure ? `${at}: ${names(gone)} would be decided along with it; decide ${names(gone)} first, or name all of them together`
      : `${at}: other changes would be decided along with it; name those inside it too, or decide them first`);
  }
  due.forEach((part, index) => { part.handle = left[index]; });
  return chosen;
}

const STORY = /^word\/(?:document|header\d*|footer\d*|footnotes|endnotes)\.xml$/;
const MARK = /<w:(?:ins|del|moveFrom|moveTo|cellIns|cellDel|cellMerge|\w+Change|customXml(?:Ins|Del|MoveFrom|MoveTo)RangeStart)[\s/>]/;

/** Whether a tracked change stands in the file *bytes*, one the editor does not name among them. */
export const marked = (bytes) => [...readParts(bytes, (name) => STORY.test(name)).values()].some((xml) => MARK.test(xml));

/** The file's comments: [{id, author, date, text, resolved, block, quote, replies: [{id, author, date,
 * text}]}], each with the editor's *handle*. */
export function commentsOf(host, refs) {
  const read = reader(host, refs);
  const comments = [];
  let count = 0;
  const said = (handle) => {
    const [author, date, text] = host.each(['getCommentAuthor', 'getCommentDate', 'getCommentText'].map((op) => ({ op, comment: handle })));
    return { id: `m${count++}`, author: author?.text ?? '', date: date?.text ?? '', text: told(text?.text), handle };
  };
  const seen = new Set();
  for (const body of storiesOf(host)) {
    // The editor lists them as the comments part does; they are numbered as the text they stand on reads.
    const listed = host.ask({ op: 'getComments', scope: { body } }).handles.filter(({ ref }) => !seen.has(ref));
    const facts = listed.map((handle) => {
      seen.add(handle.ref);
      const [resolved, range, replies] = host.each(['getCommentResolved', 'getCommentRange', 'getCommentReplies'].map((op) => ({ op, comment: handle })));
      return { handle, resolved, span: range?.span, replies, place: read.place(body, range?.span) };
    });
    facts.sort((a, b) => a.place[0] - b.place[0] || a.place[1] - b.place[1]);
    for (const { handle, resolved, span, replies } of facts) {
      comments.push({ ...said(handle), resolved: resolved?.value === true, block: read.refs(body, span)[0] ?? null,
        quote: told(read.words(body, span)), replies: (replies?.handles ?? []).map(said) });
    }
  }
  return comments;
}

/** The comment *id* names among *comments* and the one its thread hangs on: {comment, root}. */
export function threadOf(comments, id, at) {
  const root = comments.find((one) => one.id === id || one.replies.some((reply) => reply.id === id));
  if (!root) throw new Refusal(`${at}: there is no comment ${id} in this file`);
  named([root], root.id, 'comment', at);
  return { root, comment: root.id === id ? root : named(root.replies, id, 'comment', at) };
}

// Hangul: *doc* is rhwp's document, *paragraphs* paragraphsOf's answer (blocks-hwp.mjs).

/** The file's memos, as commentsOf gives a Word file's; *handle* is rhwp's number of each. */
export function memosOf(doc, paragraphs) {
  const key = ({ sec, para, control, cell, inner }) => [sec, para, control, cell, inner].join();
  const places = new Map(paragraphs.filter(({ line }) => !line).map((one) => [key(one), one]));
  const memos = JSON.parse(doc.getMemoList());
  let count = 0;
  const said = ({ id, author, date, text }) => ({ id: `m${count++}`, author: author ?? '', date: date ?? '', text: told(text), handle: id });
  return memos.filter(({ parentId }) => parentId === null).map((memo) => {
    const [step, ...deeper] = memo.path ?? [];
    const place = memo.place === 'body' || (memo.place === 'tableCell' && !deeper.length)
      ? places.get(key({ sec: memo.sectionIndex, para: memo.paraIndex, control: step?.controlIndex, cell: step?.cellIndex, inner: step?.paraIndex })) : undefined;
    return { ...said(memo), resolved: false, block: place?.ref ?? null, quote: told(place?.text.slice(memo.startCharIdx, memo.endCharIdx)),
      replies: memos.filter(({ parentId }) => parentId === memo.id).map(said) };
  });
}
