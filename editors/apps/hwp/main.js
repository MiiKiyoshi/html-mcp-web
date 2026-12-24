// The Hangul editor's page: rhwp-studio, from ./studio/ in this bundle, embedded by @rhwp/editor
// and spoken to in the page's protocol (../protocol.js).
import { createEditor } from '@rhwp/editor';
import { ANOTHER, VERSION, describe, keepKeys, listen, post, saveFrom } from '../protocol.js';
import { selectionTeller, tellPlace } from '../selection.js';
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

keepKeys();
try {
  // The embed chrome has no New, Open or Save, by menu, key or command palette, and takes no dropped
  // document: another document opened here would be saved over this artifact.
  // On a busy machine the studio answers later than the 1 s @rhwp/editor waits for it; after that
  // the editor would never open.
  const editor = await createEditor(frame, { studioUrl: './studio/?chrome=embed', handshakeTimeoutMs: 60000 });
  const open = studio(frame.querySelector('iframe').contentWindow);
  const selection = selectionTeller();
  let scrolled = { top: 0, told: true };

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
      const top = open.scrolled();
      if (top !== scrolled.top) {
        scrolled = { top, told: false };
      } else if (!scrolled.told) { // at rest since the last look
        scrolled.told = true;
        tellPlace(open.viewing);
      }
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
      open.opened();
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
      const certain = open.certain();
      let bytes;
      const edits = await saveFrom(async () => {
        bytes = await editor.exportHwpx();
        if (open.swapped()) throw new Error(ANOTHER);
        tellPlace(open.viewing);
        return bytes;
      }, () => open.edits(), revision);
      known = { certain, edits, bytes };
    }),
    lock: () => { frame.inert = true; },
    unlock: () => { frame.inert = false; },
    find: loaded((data) => {
      open.find(data);
      selection.own(open.selection()?.key ?? null);
    }),
    view: loaded((data) => post('viewed', { caret: open.view(data) })),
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
