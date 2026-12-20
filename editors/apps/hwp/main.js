// The Hangul editor's page: rhwp-studio, from ./studio/ in this bundle, embedded by @rhwp/editor
// and spoken to in the page's protocol (../protocol.js).
import { createEditor } from '@rhwp/editor';
import { VERSION, describe, listen, post, saveFrom } from '../protocol.js';

// How often the editor is asked whether the owner changed the document or the selection: the
// studio reports neither as an event to its host.
const WATCH_MS = 500;

const frame = document.getElementById('editor');
let revision = null;
let changeSeq = null;
let selected = null;
let watching = true;
// Loads and exports run one after another, so a flush never reads a document half loaded.
let queue = Promise.resolve();
const inTurn = (work) => (queue = queue.then(work, work));

try {
  const editor = await createEditor(frame, { studioUrl: './studio/' });

  const sequence = async () => (await editor.getDocumentState()).changeSeq;

  async function watch() {
    if (revision === null || !watching) return;
    const state = await editor.getDocumentState();
    if (changeSeq !== null && state.changeSeq !== changeSeq) post('dirty');
    changeSeq = state.changeSeq;
    const context = await editor.getSelectionContext();
    const target = context.collapsed || !context.target ? null : context.target;
    const key = target && `${target.section}:${target.paragraph}`;
    if (key !== selected) {
      selected = key;
      // The studio names the paragraph and not the text selected in it.
      if (target) post('selection', { quote: null, prefix: null, suffix: null, block: null,
        section: target.section, paragraph: target.paragraph });
    }
  }

  listen({
    load: (data) => inTurn(async () => {
      revision = null;
      const bytes = data.bytes instanceof Uint8Array ? data.bytes : new Uint8Array(data.bytes);
      try {
        await editor.loadFile(bytes, data.name || 'document.hwpx', { skipUnsavedGuard: true });
      } catch (error) {
        post('failed', { message: describe(error) });
        return;
      }
      // Read before the export: an edit made meanwhile then shows as a change.
      changeSeq = await sequence();
      const baseline = await editor.exportHwpx();
      selected = null;
      revision = data.revision;
      post('loaded', { revision, baseline });
    }),
    flush: () => inTurn(async () => {
      if (revision === null) throw new Error('no document is loaded to save');
      changeSeq = await saveFrom(() => editor.exportHwpx(), sequence, revision);
    }),
    lock: () => { frame.inert = true; },
    unlock: () => { frame.inert = false; },
    // The studio can place the caret on a whole body paragraph only (Task 0's probe): the page
    // sends the paragraph the server located.
    find: (data) => focus(editor, data),
    view: (data) => focus(editor, data),
    highlight: () => {},
  });
  // A studio that stops answering is said once, and the watch stops.
  setInterval(() => inTurn(() => watch().catch((error) => {
    watching = false;
    post('failed', { message: `the Hangul editor stopped answering: ${describe(error)}` });
  })), WATCH_MS);
  post('ready', { format: 'hwpx', version: VERSION });
} catch (error) {
  post('failed', { message: describe(error) });
}

async function focus(editor, data) {
  if (!Number.isInteger(data.section) || !Number.isInteger(data.paragraph)) return;
  await editor.focusTarget({ kind: 'body_paragraph', section: data.section, paragraph: data.paragraph,
    charOffset: 0, length: Number.isInteger(data.length) ? data.length : 0 });
}
