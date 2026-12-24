// The Hangul editor's page: rhwp-studio, from ./studio/ in this bundle, embedded by @rhwp/editor
// and spoken to in the page's protocol (../protocol.js).
import { createEditor } from '@rhwp/editor';
import { VERSION, describe, listen, post, saveFrom } from '../protocol.js';
import { selectionTeller } from '../selection.js';
import { studio } from './studio.js';

// How often the studio is asked whether the owner changed the document or the selection.
const WATCH_MS = 300;

const frame = document.getElementById('editor');
let revision = null;
// The studio's edits the page knows of, and its export with exactly those.
let known = { certain: 0, edits: 0, bytes: null };
let watching = true;
// Loads and exports run one after another, so a flush never reads a document half loaded.
let queue = Promise.resolve();
const inTurn = (work) => (queue = queue.then(work, work));
const equal = (a, b) => a.length === b.length && a.every((byte, index) => byte === b[index]);

try {
  // The embed chrome has no File > Open or Save and takes no dropped document: another document
  // opened here would be saved over this artifact.
  const editor = await createEditor(frame, { studioUrl: './studio/?chrome=embed' });
  const open = studio(frame.querySelector('iframe').contentWindow);
  const selection = selectionTeller();

  async function watch() {
    if (revision === null || !watching) return;
    const now = { certain: open.certain(), edits: open.edits() };
    if (now.certain !== known.certain) {
      post('dirty');
      known = { ...now, bytes: null };
    } else if (now.edits !== known.edits) {
      // Perhaps an edit and perhaps only a redraw: the export tells.
      const bytes = await editor.exportHwpx();
      if (known.bytes === null || !equal(bytes, known.bytes)) post('dirty');
      known = { ...now, bytes };
    }
  }

  function look() {
    if (revision === null) return;
    // What cannot be read here is no reason to stop watching for edits.
    try {
      open.redraw();
      const chosen = open.selection();
      selection.now(chosen?.key ?? null, () => open.words(chosen));
    } catch (error) {
      console.warn('html-mcp: the selection could not be read:', error);
    }
  }

  const loaded = (work) => (data) => inTurn(() => (revision === null ? undefined : work(data)));

  listen({
    load: (data) => inTurn(async () => {
      revision = null;
      const bytes = data.bytes instanceof Uint8Array ? data.bytes : new Uint8Array(data.bytes);
      open.opening();
      try {
        await editor.loadFile(bytes, data.name || 'document.hwpx', { skipUnsavedGuard: true });
      } catch (error) {
        post('failed', { message: describe(error) });
        return;
      }
      // Read before the export: an edit made meanwhile then shows as a change.
      const now = { certain: open.certain(), edits: open.edits() };
      const baseline = await editor.exportHwpx();
      known = { ...now, bytes: baseline };
      selection.now(null);
      revision = data.revision;
      post('loaded', { revision, baseline });
    }),
    flush: () => inTurn(async () => {
      if (revision === null) throw new Error('no document is loaded to save');
      if (open.swapped()) throw new Error('the editor holds another document than the one opened here, so it was not saved; reload the page');
      const certain = open.certain();
      let bytes;
      const edits = await saveFrom(async () => (bytes = await editor.exportHwpx()), () => open.edits(), revision);
      known = { certain, edits, bytes };
    }),
    lock: () => { frame.inert = true; },
    unlock: () => { frame.inert = false; },
    find: loaded((data) => {
      open.find(data);
      selection.own(open.selection()?.key ?? null);
    }),
    view: loaded((data) => open.view(data)),
    highlight: loaded((data) => open.highlight(data)),
  });
  // A studio that stops answering is said once, and the watch stops.
  setInterval(() => {
    look();
    inTurn(() => watch().catch((error) => {
      watching = false;
      post('failed', { message: `the Hangul editor stopped answering: ${describe(error)}` });
    }));
  }, WATCH_MS);
  post('ready', { format: 'hwpx', version: VERSION });
} catch (error) {
  post('failed', { message: describe(error) });
}
