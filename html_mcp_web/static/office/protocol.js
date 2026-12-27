// The messages the review page and an editor's page exchange by postMessage (spec, "The editors
// on the page"). Each is a plain object {type, ...fields}. An editor's page reads only messages
// from the page that holds its frame, on the same origin, and writes only to it.

/** The protocol's version, sent in `ready`, so the page can tell an editors bundle it does not
 * speak to from one it does. */
export const VERSION = 1;

/** Page to editor, with each message's fields. */
export const TO_EDITOR = {
  load: ['bytes', 'revision', 'name'], // open these bytes as revision `revision`
  flush: [], // answer with `save` and the bytes now
  lock: [], // read only while the agent edits
  unlock: [],
  // `block` is a ref as the agent's read_document gives them (b3, t5.r2.c1.p0, h0.p0).
  find: ['quote', 'prefix', 'suffix', 'block'], // select and show it, in `block` when it is not null
  highlight: ['blocks'], // mark what an agent batch changed, for 4 seconds
  // Scroll to `block`, to `offset` (UTF-16 units of its text) in it. With the fields of a `viewing`
  // the reader is put back there: the line `top` pixels below the top of the view, and the caret.
  // Answered by `viewed`.
  view: ['block', 'offset', 'text', 'top', 'caret'],
};

/** Editor to page, with each message's fields. */
export const TO_PAGE = {
  ready: ['format', 'version'], // the editor is up; `format` is 'hwpx', 'docx' or 'pptx'
  // `baseline` is the editor's export right after the load; `tracking` is whether the document asks
  // for what is typed in it to be tracked (Word only).
  loaded: ['revision', 'baseline', 'tracking'],
  dirty: [], // the owner changed the document since the last save
  save: ['bytes', 'base'], // the editor's export, made from revision `base`
  // The words the owner selected; `quote` is '' once nothing is. `exact` is false where the editor
  // selects what read_document does not show (a note, a text box) and `quote` is the text beside it.
  selection: ['quote', 'prefix', 'suffix', 'block', 'exact'],
  // Where the reader is, once a scroll has ended and right before each `save`: the topmost block in
  // view, its text, and the offset in it of a line `top` pixels below the top of the view (negative
  // for a line cut by it); `caret` is {block, text, offset, before, after}, the last two what tells its
  // paragraph from others alike (host/words.mjs), or null where it is in no block's text.
  viewing: ['block', 'offset', 'text', 'top', 'caret'],
  viewed: ['caret'], // whether the caret stands again where the `caret` of a `view` was
  failed: ['message'],
};

/** What `failed` says when `flush` finds a document in the editor that no `load` put there. */
export const ANOTHER = 'the editor holds another document than the one opened here, so it was not saved; reload the page';

/** The message `type` with `fields`, refusing a type the protocol does not name. */
export function message(type, fields = {}, names = TO_PAGE) {
  if (!Object.hasOwn(names, type)) throw new Error(`no such message: ${type}`);
  for (const key of Object.keys(fields)) {
    if (key === 'type') throw new Error(`${type}: a field cannot be named type`);
  }
  return { type, ...fields };
}

/** Send `type` with `fields` to the page holding this frame. */
export function post(type, fields = {}) {
  if (window.parent === window) return;
  window.parent.postMessage(message(type, fields), window.location.origin);
}

/** Call handlers[type](message) for each message the page sends; answers the function that stops
 * listening. A handler that throws, or answers a promise that rejects, sends `failed`. */
export function listen(handlers) {
  const receive = (event) => {
    if (event.source !== window.parent || event.origin !== window.location.origin) return;
    const data = event.data;
    if (!data || typeof data !== 'object' || !Object.hasOwn(TO_EDITOR, data.type)) return;
    const handler = handlers[data.type];
    if (!handler) return;
    Promise.resolve().then(() => handler(data)).catch((error) => post('failed', { message: describe(error) }));
  };
  window.addEventListener('message', receive);
  return () => window.removeEventListener('message', receive);
}

/** Keep the browser from opening a file, saving this page as one, or printing the editor's frame, on
 * the keys that do so in a document of one's own. The page around the frame saves by itself. */
export function keepKeys() {
  window.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && !event.altKey && ['KeyO', 'KeyP', 'KeyS'].includes(event.code)) event.preventDefault();
  });
}

/** Send `save` with the bytes `exportBytes()` gives, made from revision `base`. `version()` names
 * the editor's state of edits: it is read before the export, so an edit made while the export
 * runs, which the bytes may lack, still differs from it, and `dirty` follows the `save`. Answers
 * the version the saved bytes hold at least. */
export async function saveFrom(exportBytes, version, base) {
  const before = await version();
  const bytes = await exportBytes();
  post('save', { bytes, base });
  if ((await version()) !== before) post('dirty');
  return before;
}

/** An error as one line of text, for `failed`. The page shows it as text, never as markup. */
export function describe(error) {
  const text = error && typeof error === 'object' && 'message' in error ? error.message : String(error);
  return String(text).replace(/[\u0000-\u001f\u007f]+/g, ' ').slice(0, 300);
}
