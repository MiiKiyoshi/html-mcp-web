// The page around ONLYOFFICE's editors, for a Word or a PowerPoint file: spoken to in the page's
// protocol (protocol.js, the same as the present editors'), and speaking to the editor through the
// objects in its own frame, which is on the same address. None of the editor's code is here.
import { ANOTHER, VERSION, describe, keepKeys, listen, message, post, saveFrom } from './protocol.js';
import { selectionTeller, tellPlace } from './selection.js';
import { docxWords } from './docx.js';
import { limit } from './limits.js';
import { pptxWords } from './pptx.js';

const FORMAT = location.pathname.includes('/apps/pptx/') ? 'pptx' : 'docx';
const KOREAN = navigator.language.startsWith('ko');
const SHELL = new URL(`../../editor.html?${new URLSearchParams({
  embed: 1, embedSave: 1, locale: KOREAN ? 'ko' : 'en', embedOrigin: location.origin,
  user: new URLSearchParams(location.search).get('user') ?? '' })}`, location).href;
// How often the editor is looked at for a change of the document, of the selection, and of the place shown.
const LOOK_MS = 200;
const START_MS = 60000;
const OPEN_MS = 110000;
// How many of the last files made of the document are kept.
const MADE = 3;

const pause = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

/** What *look* answers once it is anything, asked again and again for *most* ms. */
async function until(look, most, late) {
  for (const end = performance.now() + most; ; await pause(20)) {
    const found = look();
    if (found) return found;
    if (performance.now() > end) throw new Error(late);
  }
}

/** The bundle's page in a frame of its own, which opens one document. */
function shell() {
  const frame = document.createElement('iframe');
  frame.src = SHELL;
  document.body.replaceChildren(frame);
  const asked = new Map();
  let failure = null;
  const receive = ({ source, origin, data }) => {
    if (source !== frame.contentWindow || origin !== location.origin || !data) return;
    if (data.type === 'document:open-failed') failure ??= new Error(data.payload?.message ?? 'no reason was given');
    const answer = asked.get(data.id);
    if (!answer) return;
    asked.delete(data.id);
    if (data.type === 'document:error') answer.reject(new Error(data.payload?.message ?? 'the editor failed'));
    else answer.resolve(data.payload);
  };
  window.addEventListener('message', receive);
  const own = {
    frame,
    ready: until(() => frame.contentDocument?.body?.classList.contains('embed-mode'), START_MS, 'the editor did not start'),
    failure: () => failure,
    fail(error) { failure ??= error; },
    ask: (type, payload = {}) => new Promise((resolve, reject) => {
      const id = `${type}-${performance.now()}-${asked.size}`;
      asked.set(id, { resolve, reject });
      frame.contentWindow.postMessage({ id, type, payload }, location.origin);
    }),
    /** The window the editor itself runs in, once it is there. */
    inner() {
      const seek = (win) => {
        if (win.document.getElementById('editor_sdk')) return win;
        for (const one of win.document.querySelectorAll('iframe')) {
          const found = one.contentWindow && seek(one.contentWindow);
          if (found) return found;
        }
        return null;
      };
      return seek(frame.contentWindow);
    },
    close() {
      window.removeEventListener('message', receive);
      frame.remove();
    },
  };
  return own;
}

/** ONLYOFFICE takes the focus at many moments, a while after it opened a file among them: let it only while
 * this frame has it in the page around, or the reader has just pressed in it. */
const GRASP_MS = 500;
let pressed = -Infinity;
window.addEventListener('pointerdown', () => { pressed = performance.now(); }, true);
function restrain(win) {
  const proto = win.HTMLElement?.prototype;
  if (!proto || proto.focus.restrained) return;
  const mayFocus = () => window.parent.document.activeElement === window.frameElement || performance.now() - pressed < GRASP_MS;
  const focus = proto.focus;
  proto.focus = function restrained(...options) { if (mayFocus()) focus.apply(this, options); };
  proto.focus.restrained = true;
  const whole = win.focus;
  win.focus = () => { if (mayFocus()) whole.call(win); };
  win.addEventListener('pointerdown', () => { pressed = performance.now(); }, true);
}

/** Every window in the shell's frame. */
function* windowsOf(win) {
  yield win;
  for (const one of win.document?.querySelectorAll('iframe') ?? []) if (one.contentWindow) yield* windowsOf(one.contentWindow);
}

/** The keys that would open, print or save a document of the editor's own, and files let go on it. */
function guard(win, api) {
  win.addEventListener('keydown', (event) => {
    if (!(event.ctrlKey || event.metaKey)) return;
    // The page's Undo last change is a key it makes itself, which the editor does not take.
    if (event.code === 'KeyZ' && !event.isTrusted) {
      event.stopImmediatePropagation();
      api.Undo();
    }
    // Ctrl+S is the review page's, which hears it here.
    if (['KeyO', 'KeyP'].includes(event.code) || (event.code === 'KeyS' && event.shiftKey)) event.stopImmediatePropagation();
    if (['KeyO', 'KeyP', 'KeyS'].includes(event.code)) event.preventDefault();
  }, true);
  for (const type of ['dragover', 'drop']) win.addEventListener(type, (event) => event.preventDefault());
}

// The page saves by itself, and has the file and its versions; a print is not of the file as received.
// Nor can what is drawn by hand be written into the file.
const UNNEEDED = '#slot-btn-dt-save, #slot-btn-dt-print, [data-layout-name=toolbar-file], [data-layout-name=toolbar-draw] { display: none !important; }';
function unneeded(win) {
  win.document.head.appendChild(win.document.createElement('style')).textContent = UNNEEDED;
}

let host = null; // the shell now in the page
let used = false; // whether it was given a document
let open = null; // {host, win, api, logic, version(), words, revision, made: [{at, bytes}], loaded, baseline}, once a document is open
let loads = 0;
let waiting = []; // what the page asked to be shown while the document was opening
let locked = false;
const selection = selectionTeller();

function fresh() {
  host?.close();
  host = shell();
  used = false;
  host.frame.inert = locked;
  return host.ready;
}

/** The state of edits as a name: undone changes give the one before them back. */
function versionOf(win) {
  const names = new WeakMap();
  let count = 0;
  return () => {
    const { Points, Index } = win.AscCommon.History;
    const point = Points[Index];
    if (!point) return '0';
    if (!names.has(point)) names.set(point, count += 1);
    return `${names.get(point)}:${point.Items.length}`;
  };
}

async function load({ bytes, revision, name }) {
  const mine = loads += 1;
  open = null;
  waiting = [];
  selection.now(null);
  if (used) fresh();
  used = true;
  const mineHost = host;
  await mineHost.ready;
  if (loads !== mine) return;
  const buffer = new Uint8Array(bytes).buffer;
  mineHost.ask('document:open-buffer', { buffer, fileName: name, readonly: false }).catch(mineHost.fail);
  const win = await until(() => {
    if (loads !== mine) return true;
    if (mineHost.failure()) throw new Error(`ONLYOFFICE could not open the file (${mineHost.failure().message})`);
    for (const one of windowsOf(mineHost.frame.contentWindow)) restrain(one);
    const inner = mineHost.inner();
    const api = inner && (inner.editor || inner.Asc?.editor);
    return api?.isDocumentLoadComplete && api.WordControl?.m_oLogicDocument ? inner : null;
  }, OPEN_MS, 'ONLYOFFICE did not open the file in time');
  if (loads !== mine) return;
  const api = win.editor || win.Asc.editor;
  const logic = api.WordControl.m_oLogicDocument;
  const version = versionOf(win);
  for (const one of [mineHost.frame.contentWindow, win]) guard(one, api);
  limit(api, FORMAT, KOREAN);
  unneeded(win);
  const words = (FORMAT === 'pptx' ? pptxWords : docxWords)({ win, api, logic, version });
  const now = { host: mineHost, win, api, logic, version, words, revision, made: [] };
  // Making the file out of what the editor gives takes seconds for a large deck, and it is not waited
  // for: from here on an edit is none of the baseline's.
  now.loaded = await new Promise((resolve, reject) => {
    now.baseline = exported(now, resolve);
    now.baseline.then(() => resolve(now.made[0].at), reject);
  });
  if (loads !== mine) return;
  open = now;
  post('loaded', { revision, baseline: null, tracking: words.tracking() });
  for (const work of waiting.splice(0)) work();
  const made = await now.baseline.then((baseline) => ({ baseline }), (error) => ({ baseline: null, refused: describe(error) }));
  if (loads === mine) window.parent.postMessage(message('baseline', { revision, ...made }, BASELINE), location.origin);
}

/** Beside the protocol's messages: the `baseline` of `loaded`, which is null there, or why there is none
 * (`refused`). It comes before any `save`. */
const BASELINE = { baseline: ['revision', 'baseline', 'refused'] };

/** The document as a file. One that is as it was at one of the last, after an undo too, is that one: the
 * editor writes the time into each. *begun* is given its version once the editor has let its content go. */
async function exported(from, begun = () => {}) {
  const same = () => {
    const win = from.host.inner();
    return win === from.win && (win.editor || win.Asc.editor) === from.api && from.api.WordControl.m_oLogicDocument === from.logic;
  };
  if (!same()) throw new Error(ANOTHER);
  const known = from.made.find(({ at }) => at === from.version());
  if (known) return known.bytes;
  from.words.number();
  // Read before the editor writes: an edit it may lack is of a later version, and is asked for again.
  const at = from.version();
  const { x2t } = from.win.AscCommon;
  const { convertFromBin } = x2t;
  x2t.convertFromBin = (...given) => {
    x2t.convertFromBin = convertFromBin;
    begun(at);
    return convertFromBin.apply(x2t, given);
  };
  const { file } = await from.host.ask('document:save').finally(() => { x2t.convertFromBin = convertFromBin; });
  if (!same()) throw new Error(ANOTHER);
  const bytes = new Uint8Array(await file.arrayBuffer());
  from.made = [{ at, bytes }, ...from.made].slice(0, MADE);
  return bytes;
}

async function flush() {
  const from = open;
  if (from === null) throw new Error('no document is loaded to save');
  if (from.host.failure()) throw new Error(ANOTHER);
  await from.baseline;
  await saveFrom(async () => {
    const bytes = await exported(from);
    tellPlace(() => from.words.viewing());
    return bytes;
  }, from.version, from.revision);
}

function lock(on) {
  locked = on;
  if (host === null) return;
  host.frame.inert = on;
  // inert leaves the keys with a field that has them already.
  if (on) host.frame.blur();
}

const once = (work) => (data) => {
  if (open === null) waiting.push(() => work(data));
  else work(data);
};

// The editor tells of its changes in many ways; what it holds is looked at instead.
let seen = null; // {of, version, chosen, place}
function look() {
  if (open === null) return;
  if (seen?.of !== open) seen = { of: open, version: open.loaded, place: open.words.placeKey() };
  const version = open.version();
  if (version !== seen.version) {
    seen.version = version;
    post('dirty');
  }
  const place = open.words.placeKey();
  if (place !== seen.place) seen.moved = true;
  else if (seen.moved) {
    seen.moved = false;
    tellPlace(() => open.words.viewing());
  }
  seen.place = place;
  try {
    const chosen = open.words.selection();
    // Told once it rests: it is the same as at the last look.
    if ((chosen?.key ?? null) === seen.chosen) selection.now(seen.chosen, chosen?.read);
    seen.chosen = chosen?.key ?? null;
  } catch (error) {
    console.warn('html-mcp: the selection could not be read:', error);
  }
}

listen({
  load,
  flush,
  lock: () => lock(true),
  unlock: () => lock(false),
  find: once((data) => {
    open.words.find(data);
    selection.own(open.words.selection()?.key ?? null);
  }),
  highlight: once((data) => open.words.highlight(data)),
  view: once((data) => post('viewed', { caret: open.words.view(data) })),
});
keepKeys();
for (const type of ['dragover', 'drop']) window.addEventListener(type, (event) => event.preventDefault());
setInterval(look, LOOK_MS);
fresh().then(() => post('ready', { format: FORMAT, version: VERSION }), (error) => post('failed', { message: describe(error) }));
