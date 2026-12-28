// One received Word, Hangul or PowerPoint file open in its own editor: the editor's page in a frame, its
// messages (editors/apps/protocol.js), and every save. The file is the owner's: what is typed is
// written, kept as a conflict copy, or said to be unsaved, and never dropped in silence.
//
// The editor is asked for its bytes (`flush`) 1.5 s after the last change (5 s in a file of more than
// 10 MB, which takes the editor a while to pack), 12 s after the first one
// not saved where the typing goes on without a pause (once no syllable is being composed), when the
// page is hidden or the frame loses the focus, on Ctrl+S or Cmd+S, and when the server asks before an agent's
// batch, whose token the save then carries. The bytes go to native/save with the revision, its
// sha256 and the key of the editor's previous output (`kept`), from which the server finds what
// changed; only what differs from that output is sent, unless the server asks for all of it (thin.js).
// Loads and saves run one after another (`inTurn`), so none reads a document half loaded.
//
// - A change made while a save is on its way sets `dirty` again, and the next save takes it.
// - A save whose answer did not come (the network, a server that stopped) may have been written:
//   the same bytes are sent again first (`unsure`), under the id the save had, by which the server
//   knows if it wrote them.
// - When the file has moved on (a save answered `rebased`, a revision by anyone else), the frame
//   is held still, what was typed until then is saved, and the file is loaded again (`follow`).
//   What cannot be saved keeps the editor as it is, and the bar says why. The server keeps the bytes
//   of a refused save as a copy until this opening of the file (`session`) saves.
// - The reader types on after a load: the editor puts the caret back where its paragraph is known,
//   and the frame is given the focus it had. Where it is not, the keys go nowhere (`rests`).
// - Until the editor has the file for the first time, the page made from it shows, to be read and
//   scrolled (`bar.covered`). On a computer the editor starts while that page is read (`warm`),
//   and is let go again while the page is out of sight (`cool`).
// - A Word or PowerPoint file opens in ONLYOFFICE where the server has it (native/office.py). One it is
//   not for, by the server's word, by failing to open or by lacking something once open, opens in the
//   editor of the editors bundle, and the bar says why (`turned`).
// - The file is asked for until it comes, with a limit on a server that goes silent.
// - Another file imported under the name starts again at revision 1. It is told by the sha256, and
//   loaded in the same way; the server keeps a save of the file before it as a conflict copy.
//
// nativeEditor takes alias and format ("docx", "hwpx" or "pptx"); frame, the iframe the editor runs in,
// which is made anew each time the editor starts; bar, what the page shows of it: status(words,
// state), hold(words) over the frame or hold(null),
// covered(on), whether the file's page shows in the editor's place, problem(message) or problem(null),
// editor(why, office), why the file is not in ONLYOFFICE, or null, and whether it is; disk(message), why the working file lacks what was saved, or disk(null), conflict(name, at, why), a
// version kept as a copy just now, copies(), one of a refused save that the editor holds no more, batch(message) after an agent's batch or batch(null), notice(words, name),
// shut(message), the editor not to be had, and selection(words, place), the words chosen in the
// editor or null, with where the pointer chose them on the screen or null; socket (open(),
// send(message)); and fetchJson. It gives alias and format;
// show("edit" or "read"); warm(), the editor started before it is
// asked for; cool(), one started so and not used let go; close(); settle(), everything typed saved, answering whether it is;
// leave(), the same before the page goes to another artifact, answering null or why not, and
// stay(), when it does not go after all; keydown(event), Ctrl+S or Cmd+S in the page around the
// frame; heard(message), a native-* message of the server's; known(revision, sha256), a revision the
// file is said to be at; connected() and lost(), the socket's; look(), the server asked whether the
// working file holds the last revision; during(words, work), work that writes the file from beside the
// editor (the Changes panel's), done with everything typed saved and the frame held, words over it;
// reload(), undoLast(), undo(batch) and restore(revision, sha256); unsaved(); redraw(), the bar told
// again how it stands; rests(), whether the keys pressed in the page are meant for the editor, which
// cannot have them now; and point(block, offset), a paragraph shown and marked a
// moment.

import { same, thin, unlisted } from "./thin.js";

// Where a tab keeps that this artifact's editor is being loaded. An iPad short of memory ends the
// page there and opens it again, which then finds the mark (native-view.js).
export const loadingKey = (alias) => `html-mcp-native-loading:${alias}`;

const PAUSE_MS = 1500;
const BIG_BYTES = 10e6;
const BIG_PAUSE_MS = 5000;
// The longest a change waits for that pause.
const MOST_MS = 12000;
// How long until a save whose answer did not come is sent again, doubled each time up to a minute.
const AGAIN_MS = 5000;
const AGAIN_MOST_MS = 60000;
// The longest each step is waited for: the editor's start holds a download of tens of MB.
const START_MS = 180000;
const LOAD_MS = 120000;
const FLUSH_MS = 30000;
const VIEW_MS = 10000;
const SAVE_MS = 180000;
// The longest the server may send nothing while the file is fetched.
const SILENT_MS = 20000;
// The Hangul editor's page looks for a change twice a second: a key this recent may be one it has
// not said yet.
const UNSEEN_MS = 700;
const PROTOCOL = 1;
const APPS = { docx: "docx", hwpx: "hwp", pptx: "pptx" };
// What takes the keys in an editor made anew with each file; the studio's stays.
const KEYS = { docx: '.docx-pages[contenteditable="true"]', pptx: ".pptx-surface__input" };
const OFFICE_KEYS = "area_id";
// The bar beside the Hangul editor's pages. A Mac hides its own at rest, and it is faint on their grey.
const STUDIO_BAR = `#scroll-container::-webkit-scrollbar { width: 14px; height: 14px; background: #e6e6e6; }
#scroll-container::-webkit-scrollbar-thumb { min-height: 40px; border: 3px solid #e6e6e6; border-radius: 7px; background: #7a7a7a; }
#scroll-container::-webkit-scrollbar-thumb:hover { background: #555; }
#scroll-container::-webkit-scrollbar-corner { background: #e6e6e6; }`;
const MAC = /Mac|iPhone|iPad/.test(navigator.platform);

// The name of a save, or of an opening of the file, 32 hexadecimal digits; crypto.randomUUID is not there over plain http.
const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");

// The field of the page that *element* is or stands in, or null.
const fieldAt = (element) => element?.closest?.("input, textarea, [contenteditable]") ?? null;

export function nativeEditor({ alias, format, frame, bar, socket, fetchJson }) {
  const base = `/artifacts/${encodeURIComponent(alias)}/native`;
  let view = "read";
  let closed = false;
  // The editor's page: its address while it is up, or null; whether it stopped answering; and the
  // answer awaited of it.
  let source = null;
  let hung = false;
  let awaited = null;
  // Whether that page is ONLYOFFICE's, and why this file is not opened in it any more, or null.
  let office = false;
  let turned = null;
  // The editor starting behind the page being read, and what was to be told of the working file then.
  let warming = null;
  let untold = null;
  // The editor's output the server knows, while a document is open: its bytes (null until ONLYOFFICE's
  // first is there), the revision and the
  // key it goes by there, null until the server has it, and the id of the save it was. The first one
  // after a load has the `file` that was loaded too, until then. After a rebased save, `before` is the
  // last one that stood for a revision.
  let kept = null;
  // The last bytes written or kept as a conflict copy, and those sent whose fate is not known.
  let settled = null;
  let unsure = null;
  let dirty = false;
  let saving = false;
  let problem = null;
  // The newest revision heard of, and whether the editor lacks something the file has.
  let latest = 0;
  let behind = false;
  // Why what the editor holds was kept as a conflict copy instead of written, or null.
  let clash = null;
  // This opening of the file, and whether the server keeps a copy of a save refused in it.
  let session = null;
  let copied = false;
  // Why the working file lacks what was saved, or null, and how often the server has said.
  let unwritten = null;
  let news = 0;
  // The agent's lock, numbered so that an unlock ends its own and none that came after it.
  let locked = false;
  let locks = 0;
  let locker = null;
  let holding = null;
  // What is being done to the file from beside the editor, in words, or null.
  let working = null;
  let works = 0;
  // Where the focus was when the frame was held, and the field typed in last.
  let focused = false;
  let caret = null;
  // From when the frame that had the focus was held, until the reader goes elsewhere in the page.
  let resting = false;
  // Whether the editor is kept from taking the focus: rhwp's takes it with each file it opens, and what
  // is typed next would be written at the file's start. Until the reader goes into the frame.
  let away = false;
  // What of the page around the frame has the focus.
  let outside = null;
  let lastKey = 0;
  // The words chosen in the editor, and where on the screen the pointer was let go last, until a
  // key or a scroll.
  let chosen = null;
  let pointer = null;
  let timer = null;
  // The end of the longest wait for a pause, whether it passed while a syllable was composed, and
  // whether one is.
  let limit = null;
  let overdue = false;
  let composing = false;
  // What stops each fetch of the file under way, and what to call as something comes.
  const fetching = new Map();
  let again = AGAIN_MS;
  let marks = [];
  // Where in the document the reader was when the editor said so last, before each save at the latest.
  let place = null;
  let loading = false;
  let turn = Promise.resolve();
  const inTurn = (work) => {
    const done = turn.then(() => (closed ? undefined : work()));
    turn = done.catch((error) => console.error(error));
    return done;
  };

  // ----- The editor's page -----

  const send = (message) => frame.contentWindow.postMessage(message, location.origin);

  function stopWaiting(error) {
    if (awaited === null) return;
    const { reject, clock } = awaited;
    awaited = null;
    clearTimeout(clock);
    reject(error);
  }

  // The editor's next message of *type*, or what it said failed; one that does not come in time is
  // an editor that has to be started again.
  function answer(type, wait, late) {
    return new Promise((resolve, reject) => {
      const clock = setTimeout(() => {
        hung = true;
        stopWaiting(new Error(late));
      }, wait);
      awaited = { type, resolve, reject, clock };
    });
  }

  function receive(event) {
    if (event.source !== frame.contentWindow || event.origin !== location.origin) return;
    const message = event.data;
    if (awaited !== null && message?.type === awaited.type) {
      const { resolve, clock } = awaited;
      awaited = null;
      clearTimeout(clock);
      // What the save holds is what was changed until it: the editor says `dirty` after it for more.
      if (message.type === "save") dirty = false;
      resolve(message);
    } else if (message?.type === "failed") {
      const error = new Error(String(message.message));
      if (awaited !== null) stopWaiting(error);
      else if (kept !== null) {
        problem = error;
        draw();
      }
    } else if (message?.type === "baseline") {
      const of = kept;
      if (of === null || of.bytes !== null || message.revision !== of.revision) return;
      if (message.baseline) based(message.baseline);
      else inTurn(() => turnedFrom(of, message.refused));
    } else if (message?.type === "selection") {
      choose(message.quote ? message : null);
    } else if (message?.type === "viewing") {
      place = message;
    } else if (message?.type === "ready") {
      restarted();
    } else if (message?.type === "dirty" || message?.type === "save") {
      changed();
    }
  }

  // Words the editor cannot name exactly, such as a note's, are the start of the text beside them.
  function choose(words) {
    if (words === null && chosen === null) return;
    chosen = words?.exact === false ? { ...words, quote: words.quote.slice(0, 80), suffix: "" } : words;
    bar.selection(chosen, pointer);
  }

  function pointed(place) {
    pointer = place;
    if (chosen !== null) bar.selection(chosen, pointer);
  }

  // A point of a window inside the frame, on the screen of this page.
  function onScreen(win, x, y) {
    for (let inner = win; inner !== window; inner = inner.parent) {
      const box = inner.frameElement.getBoundingClientRect();
      x += box.left;
      y += box.top;
    }
    return { x, y };
  }

  // The frame was loaded again by the reader: the editor in it holds no document, and must be given
  // the file before it is asked for one.
  function restarted() {
    if (kept === null) return;
    if (unsaved()) bar.notice("The editor started again. What was typed since the last save is not in the file", null);
    kept = null;
    stopWaiting(new Error("the editor started again"));
    inTurn(() => open(true));
  }

  function changed() {
    if (kept === null) return;
    dirty = true;
    later(pause());
    limit ??= setTimeout(due, MOST_MS);
    draw();
  }

  function due() {
    overdue = composing;
    if (!overdue) settle();
  }

  // Between two syllables one ends and the next begins at once.
  function composed() {
    composing = false;
    if (overdue) setTimeout(() => { if (overdue && !composing) settle(); });
  }

  const pause = () => (kept?.bytes?.length > BIG_BYTES ? BIG_PAUSE_MS : PAUSE_MS);

  function later(wait) {
    clearTimeout(timer);
    timer = setTimeout(() => settle(), wait);
  }

  // Each window of the editor's page, the studio's inside the Hangul editor's included.
  function windows(win = frame.contentWindow) {
    return [win, ...Array.from({ length: win.frames.length }, (_, at) => windows(win.frames[at])).flat()];
  }

  const watched = new WeakSet();
  function watch() {
    for (const win of windows()) {
      if (watched.has(win.document)) continue;
      watched.add(win.document);
      if (format === "hwpx" && win.document.getElementById("scroll-container")) {
        win.document.head.append(Object.assign(win.document.createElement("style"), { textContent: STUDIO_BAR }));
      }
      win.addEventListener("keydown", (event) => {
        if (types(event)) lastKey = Date.now();
        pointer = null;
        keydown(event);
      }, true);
      win.addEventListener("pointerup", (event) => pointed(onScreen(win, event.clientX, event.clientY)), true);
      win.addEventListener("wheel", () => pointed(null), { capture: true, passive: true });
      win.addEventListener("pointerdown", () => { away = false; }, true);
      win.addEventListener("focusin", (event) => {
        if (!away) {
          caret = event.target;
          outside = null;
          return;
        }
        event.target.blur();
        frame.blur();
        outside?.focus({ preventScroll: true });
      });
      win.addEventListener("compositionstart", () => { composing = true; }, true);
      // Word's editor tells of a syllable once it is done: until then its letters are no pause.
      win.addEventListener("compositionupdate", () => { if (dirty && !saving) later(pause()); }, true);
      win.addEventListener("compositionend", composed, true);
      win.addEventListener("blur", () => { if (dirty) settle(); });
      // The studio asks the reader to stay for a document it did not save itself, which this page
      // saves. Its listener is there first, so its event asks only while something is unsaved.
      const { preventDefault } = win.Event.prototype;
      Object.defineProperties(win.BeforeUnloadEvent.prototype, {
        preventDefault: { value() { if (unsaved()) preventDefault.call(this); }, configurable: true },
        returnValue: { set() {}, configurable: true } });
      win.addEventListener("beforeunload", leaving);
    }
  }

  // Whether a key changes the document, as closing the tab by Ctrl+W does not.
  function types(event) {
    if (event.ctrlKey || event.metaKey) return ["KeyV", "KeyX", "KeyY", "KeyZ"].includes(event.code);
    return event.key.length === 1 || ["Enter", "Backspace", "Delete", "Tab", "Process", "Unidentified"].includes(event.key);
  }

  function keydown(event) {
    // The editors' own Open and New would put another document in the place of this file.
    if ((event.code === "KeyO" && (event.ctrlKey || event.metaKey)) || (event.code === "KeyN" && event.altKey)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || event.code !== "KeyS") return;
    event.preventDefault();
    event.stopImmediatePropagation();
    settle();
  }

  // The frame takes neither the pointer nor the keys while it is held. inert alone leaves the keys
  // with a field that has the focus inside the frame, so the frame gives the focus up too.
  function freeze() {
    const words = working ?? (locked ? locker : holding);
    const held = words !== null || view !== "edit";
    if (held && !frame.inert) {
      focused = document.activeElement === frame;
      resting = focused && words !== null;
      frame.inert = true;
      frame.blur();
    } else if (!held && frame.inert) {
      frame.inert = false;
      if (focused) refocus();
    }
    bar.hold(words);
  }

  function typingField() {
    if (office) return windows().map((win) => win.document.getElementById(OFFICE_KEYS)).find(Boolean) ?? null;
    return KEYS[format] === undefined ? null : frame.contentDocument.querySelector(KEYS[format]);
  }

  // A field of a frame that was taken away is still in the frame's document.
  const there = (field) => Boolean(field?.isConnected && field.ownerDocument.defaultView);

  // A field that its own document has not let go of takes the keys again only with its window.
  function give(field) {
    frame.contentWindow.focus();
    field.ownerDocument.defaultView.focus();
    field.focus();
  }

  // The focus given back to the field typed in, which an editor just unlocked takes a moment to
  // let have it, unless it has gone elsewhere in the page.
  function refocus(tries = 100) {
    if (closed || frame.inert || ![document.body, frame].includes(document.activeElement)) return;
    if (!there(caret)) caret = typingField();
    if (caret === null) return;
    away = false;
    give(caret);
    // A frame in the editor's, held a moment longer than this one, keeps its field while the keys go nowhere.
    const has = caret.ownerDocument.activeElement === caret && caret.ownerDocument.hasFocus();
    if (tries > 0 && !has) setTimeout(() => refocus(tries - 1), 10);
  }

  function elsewhere(event) {
    if (event.target === frame) return;
    resting = false;
    outside = event.type === "focusin" ? event.target : null;
    // Nor may the file being opened take it from who begins to write meanwhile.
    if (frame.inert && fieldAt(outside) !== null) away = true;
  }

  function tabbed(event) {
    if (event.key === "Tab") away = false;
  }

  function hold(words) {
    if (closed) return;
    holding = words;
    freeze();
  }

  function startFrame(address) {
    const fresh = frame.cloneNode();
    fresh.removeAttribute("src");
    if (address !== null) fresh.src = address;
    frame.replaceWith(fresh);
    frame = fresh;
    caret = null;
  }

  function marked(on) {
    loading = on;
    if (on) sessionStorage.setItem(loadingKey(alias), Date.now());
    else sessionStorage.removeItem(loadingKey(alias));
  }

  // A page its reader leaves is told so; one that is ended is not.
  function left() {
    if (loading) marked(false);
  }

  // ----- The file -----

  function unreached() {
    throw Object.assign(new Error("the server did not answer; it is tried again"), { again: true });
  }

  const reach = (path, options) => fetch(`${base}/${path}`, options).catch(unreached);

  async function post(path, body) {
    const response = await reach(path, { method: "POST", body, signal: AbortSignal.timeout(SAVE_MS) });
    const text = await response.text().catch(unreached);
    let said;
    try { said = JSON.parse(text); } catch { said = { error: text || `${response.status} ${response.statusText}` }; }
    if (said.kept !== undefined) copied = true;
    if (response.status >= 500) throw Object.assign(new Error(`${said.error}; it is tried again`), { again: true, kept: said.kept });
    return { ok: response.ok, said };
  }

  // The file *bytes* sent as what *held*, which the server has, or null, lacks of it; with every part
  // when the server asks for it; and as it is when it cannot be taken apart here.
  async function postThin(path, query, bytes, held) {
    for (const there of held === null ? [null] : [held, null]) {
      const small = await thin(bytes, there).catch(() => null);
      if (small === null) continue;
      const answer = await post(`${path}?${new URLSearchParams({ ...query, thin: 1 })}`, small);
      if (answer.said.need !== "whole") return answer;
    }
    return post(`${path}?${new URLSearchParams(query)}`, bytes);
  }

  // What *read* makes of the server's answer at *path*, given up once the server has been silent for
  // too long, or the file is left. *read* is given what to call as each part comes.
  async function asked(path, read, cache = "no-store") {
    const control = new AbortController();
    let clock = null;
    const waits = () => {
      clearTimeout(clock);
      clock = setTimeout(() => control.abort(), SILENT_MS);
    };
    fetching.set(control, waits);
    // The browser fetches a few at a time: what comes of one is a sign for those that wait their turn.
    const heard = () => { for (const wait of fetching.values()) wait(); };
    waits();
    try {
      const response = await reach(path, { cache, signal: control.signal });
      if (!response.ok) throw new Error(await response.text().catch(unreached));
      return await read(response, heard);
    } finally {
      clearTimeout(clock);
      fetching.delete(control);
      if (closed) throw new Error("the editor was closed");
    }
  }

  const stateNow = () => asked("state", (response) => response.json().catch(unreached));

  async function received(response, heard) {
    const parts = [];
    for (const reader = response.body.getReader(); ;) {
      const { done, value } = await reader.read().catch(unreached);
      if (done) break;
      parts.push(value);
      heard();
    }
    return { revision: Number(response.headers.get("X-Revision")), sha256: response.headers.get("X-Sha256"),
      bytes: new Uint8Array(await new Blob(parts).arrayBuffer()) };
  }

  // The file as the server has it now. Its large parts, pictures above all, are fetched by their
  // hash, and only once: the browser keeps them. They wait for *started*, as the editor's own scripts
  // would wait behind them on a slow line, and the editor be given up.
  async function fetched(started = null) {
    const known = latest;
    const listed = await asked("file?for=editor&parts=1", received);
    await started;
    let bytes;
    try {
      bytes = await unlisted(listed.bytes, async (sha) => (await asked(`part/${sha}`, received, "default")).bytes);
    } catch (error) {
      if (closed || error.again) throw error;
      // The file moved on meanwhile, and a part is not to be had any more.
      return { known, ...await asked("file?for=editor", received) };
    }
    return { ...listed, known, bytes };
  }

  async function load({ known, revision, sha256, bytes }) {
    const reader = place;
    const typed = focused;
    kept = null;
    choose(null);
    // Until the caret is back, a key would land at the file's start.
    focused = false;
    // The first file may take the focus, unless somebody is writing in the page around the frame.
    const field = fieldAt(document.activeElement);
    if (field !== null) outside = field;
    away = settled !== null || field !== null;
    const loaded = answer("loaded", LOAD_MS, "the editor did not open the file in time");
    marked(true);
    send({ type: "load", bytes, revision, name: `${alias}.${format}` });
    const { baseline } = await loaded;
    marked(false);
    session = newId();
    kept = { bytes: baseline, revision, sha256, key: null, id: null, before: null, file: bytes, session };
    unsure = null;
    if (copied) bar.copies();
    copied = false;
    composing = false;
    clash = null;
    dirty = false;
    behind = false;
    problem = null;
    // What the file is at now, unless a later revision was heard of meanwhile.
    if (latest === known) latest = revision;
    watch();
    if (reader !== null) {
      const viewed = answer("viewed", VIEW_MS, "the editor did not answer");
      send({ ...reader, type: "view" });
      // The file is open all the same: an editor that does not say has not stopped.
      focused = await viewed.then(({ caret: back }) => typed && back, () => { hung = false; return false; });
    }
    if (marks.length > 0) send({ type: "highlight", blocks: marks });
    marks = [];
    if (baseline !== null) based(baseline);
  }

  // The output everything typed is counted from. ONLYOFFICE's page sends it a while after the file is
  // open, and before any save.
  function based(baseline) {
    kept.bytes = baseline;
    settled = baseline;
    // Not waited for: the reader can type. The first save waits for it, or asks again when it failed.
    baselineKey().catch(() => {});
  }

  // The server given the output that is kept, once, however many wait for it; its key goes to that
  // output, whatever is kept by then.
  function baselineKey() {
    const of = kept;
    of.asking ??= (async () => {
      const { ok, said } = await postThin("baseline", { revision: of.revision, sha256: of.sha256, ...(office ? { office: 1 } : {}) },
        of.bytes, of.file);
      if (!ok) {
        const refused = new Error(said.refused ?? said.error);
        if (office) inTurn(() => turnedFrom(of, refused.message));
        throw refused;
      }
      of.key = said.baseline;
      of.file = null;
      if (said.missing?.length > 0) inTurn(() => turnedFrom(of, `ONLYOFFICE does not show ${some(said.missing)}`));
    })().finally(() => { of.asking = null; });
    return of.asking;
  }

  const some = (names) => names.slice(0, 3).join(", ") + (names.length > 3 ? ` and ${names.length - 3} more` : "");

  // The file open in ONLYOFFICE, whose output *of* was, opened in the other editor once what was typed is
  // saved. Where that cannot be, it stays, and the bar says what is not saved.
  async function turnedFrom(of, why) {
    if (!office || kept === null || of.session !== session) return;
    hold("Opening the file in the other editor…");
    if (of.bytes === null) {
      // No output of it came, not even the first.
      if (dirty) bar.notice("What was typed since the file was opened is not in it", null);
      problem = null;
    } else await saveAll(); // it may have taken words it had not told of
    if (problem === null) {
      turned = why;
      try {
        await begin();
      } catch (error) {
        if (kept === null) shut(error);
        else trouble(error);
      }
    }
    hold(null);
    draw();
  }

  // The server lost what a rebased save stood on. That save sent again, by its id and from the output
  // before it, has the server make it anew: a change counted from before it would be written twice.
  async function rebuild() {
    const lost = kept;
    kept = { ...lost.before, key: null, asking: null };
    try {
      await write(lost.bytes, null, lost.id, null);
    } catch (error) {
      kept = lost;
      throw error;
    }
  }

  // The editor's bytes now, as a save the server answers or a conflict copy it keeps.
  async function write(bytes, token, id = newId(), mine = session) {
    for (let asked = false; ; asked = true) {
      unsure = { bytes, id };
      // The frame may be loaded again meanwhile, and nothing be kept: the words go to the server all the same.
      const of = kept;
      if (of.key === null) await baselineKey();
      const query = { base: of.revision, sha256: of.sha256, baseline: of.key, id,
        ...(mine ? { session: mine } : {}), ...(token ? { token } : {}) };
      const { ok, said } = await postThin("save", query, bytes, of.bytes);
      if (ok) {
        kept = { bytes, revision: said.revision, sha256: said.sha256, key: said.baseline, id,
          before: said.rebased ? of.before ?? of : null, file: null };
        latest = Math.max(latest, said.revision);
        if (said.rebased) behind = true;
        if (mine) copied = false;
        // The socket tells it, where it is open.
        if (!socket.open()) disk(said.behind);
        break;
      }
      if (said.need === "baseline" && !asked) {
        // The server lost it, and is given the output the change is counted from, never the one
        // being saved.
        if (kept.before === null) kept.key = null;
        else await rebuild();
        continue;
      }
      if (said.conflict !== undefined) {
        clash = said.replaced ? "this file was replaced by another meanwhile" : `someone changed this ${format === "pptx" ? "slide" : "paragraph"} meanwhile`;
        bar.conflict(said.conflict, said.at, clash);
        behind = true;
        if (mine) copied = false;
        break;
      }
      unsure = null;
      throw Object.assign(new Error(said.refused ?? said.error), { kept: said.kept });
    }
    unsure = null;
    settled = bytes;
  }

  // Everything typed until now written. A flush the server asked for is answered though nothing
  // changed: its batch waits for the token. So is a save after a refused one, whose copy it takes away.
  async function put(token = null) {
    if (unsure !== null) await write(unsure.bytes, null, unsure.id);
    const flushed = answer("save", FLUSH_MS, "the editor did not answer");
    send({ type: "flush" });
    const { bytes } = await flushed;
    if (token !== null || copied || !same(bytes, settled)) await write(bytes, token);
    problem = null;
    again = AGAIN_MS;
  }

  function trouble(error) {
    problem = error;
    dirty = true;
    if (!error.again) return;
    later(again);
    again = Math.min(2 * again, AGAIN_MOST_MS);
  }

  async function save(token) {
    if (kept === null) return;
    clearTimeout(timer);
    clearTimeout(limit);
    limit = null;
    overdue = false;
    saving = true;
    draw();
    try {
      await put(token);
    } catch (error) {
      trouble(error);
    }
    saving = false;
    draw();
  }

  // The file loaded again when it has something the editor lacks, once what was typed is in it.
  async function follow() {
    if (kept === null || problem !== null || (!behind && latest <= kept.revision)) return;
    hold("Opening the file as it is now…");
    try {
      while (behind || latest > kept.revision) {
        // The editor is asked last, with the file at hand: it may have taken words it had not told of.
        const file = await fetched();
        const before = settled;
        await put();
        if (!dirty && settled === before) await take(file);
      }
    } catch (error) {
      if (kept === null) shut(error);
      else trouble(error);
    }
    hold(null);
    draw();
  }

  // Everything typed until now saved, what came while a save ran included.
  async function saveAll() {
    do await save(null); while (dirty && problem === null);
  }

  function settle(token = null) {
    return inTurn(async () => {
      await save(token);
      await follow();
    });
  }

  function unsaved() {
    return kept !== null
      && (dirty || saving || problem !== null || unsure !== null || Date.now() - lastKey < UNSEEN_MS);
  }

  function draw() {
    if (closed || kept === null) return;
    bar.problem(problem === null ? null : why());
    if (saving || (dirty && problem === null)) bar.status("Saving…", "saving");
    else if (problem !== null) bar.status("Not saved", "unsaved");
    else bar.status(unwritten === null ? "Saved" : "Not in the file", unwritten === null ? "saved" : "unsaved");
  }

  // The problem, and where the words are besides the editor.
  function why() {
    return problem.kept === undefined ? problem.message
      : `${problem.message}. A copy of the file with your changes is kept under Versions`;
  }

  function disk(message) {
    if (closed) return;
    unwritten = message;
    bar.disk(message);
    draw();
  }

  async function look() {
    const before = news;
    const state = await fetchJson(`${base}/state`);
    if (news === before) disk(state.behind);
  }

  // ----- Opening and closing -----

  function tell(open) {
    if (socket.open()) socket.send({ type: "native-editor", artifact: alias, open });
  }

  // *work* done with ONLYOFFICE, or where that fails the file opened in the other editor.
  async function orOther(work, early = false) {
    try {
      await work();
    } catch (error) {
      if (!office || closed || error.again) throw error;
      turned = error.message;
      await begin(early);
    }
  }

  const start = (early = false) => orOther(() => begin(early), early);
  const take = (file) => orOther(() => load(file));

  // The editor's page started. *early*, nobody has asked for it yet, and the file is not fetched.
  async function begin(early = false) {
    office = false;
    const state = await stateNow();
    if (state.editors === null) throw new Error(state.reason);
    if (closed) return;
    if (early) untold = state.disk;
    else if (state.disk !== null) bar.notice(state.disk, null);
    office = Boolean(state.office) && turned === null;
    bar.editor(office ? null : turned ?? state.office_reason ?? null, office);
    source = office ? `/_editors/${state.office}/apps/${format}/?${new URLSearchParams({ user: state.signed })}` : `/_editors/${state.editors}/apps/${APPS[format]}/`;
    kept = null;
    hung = false;
    if (!early) marked(true);
    startFrame(source);
    freeze();
    // The file comes while the editor starts; what is wrong with it is told once there is an editor.
    const ready = answer("ready", START_MS, "the editor did not start");
    const file = early ? null : fetched(ready);
    file?.catch(() => {});
    const { version } = await ready;
    if (version !== PROTOCOL) throw new Error("the installed editors are of another version; run html-mcp-web editors fetch");
    watch();
    if (!early) await load(await file);
  }

  // Started while the file's page is read, so that Edit has only the file to open. What goes wrong is
  // told when the editor is asked for, which then starts it anew. Nothing but the opening waits for it:
  // with no file in the editor the rest of the queue asks it nothing.
  async function warmed() {
    try {
      await start(true);
    } catch {
      if (closed) return;
      source = null;
      untold = null;
      startFrame(null);
    }
    warming = null;
  }

  // The editor cannot be had: the page shows the file read only and says why.
  function shut(error) {
    if (closed) return;
    source = null;
    kept = null;
    clearTimeout(timer);
    startFrame(null);
    marked(false);
    tell(false);
    bar.shut(error.message);
  }

  async function open(anew = false) {
    if (kept !== null && !anew) return;
    bar.covered(kept === null);
    hold("Opening the file…");
    bar.status("Opening…", "opening");
    try {
      await opened();
      if (closed) return;
      tell(true);
    } catch (error) {
      // A reload the server did not answer leaves the editor as it was.
      if (kept === null) shut(error);
      else trouble(error);
    }
    if (!closed) bar.covered(false);
    hold(null);
    draw();
  }

  // The file in the editor. With none in it there is nothing to go on with, so a server that does not
  // answer is asked again, until it does or another artifact is chosen.
  async function opened() {
    await warming;
    if (closed) return;
    if (untold !== null) bar.notice(untold, null);
    untold = null;
    for (let pause = AGAIN_MS; ; pause = Math.min(2 * pause, AGAIN_MOST_MS)) {
      try {
        if (source === null || hung) await start();
        else await take(await fetched());
        return;
      } catch (error) {
        if (closed || kept !== null || !error.again) throw error;
      }
      hold("The server does not answer; it is tried again…");
      await new Promise((done) => { setTimeout(done, pause); });
      if (closed) return;
    }
  }

  // One no newer than the editor's, of other bytes, is late news, or of another file that has the
  // name now: the server is asked which.
  function known(revision, sha256) {
    const other = (now) => now.revision !== null && now.revision <= kept.revision && now.sha256 !== kept.sha256;
    const said = { revision, sha256: sha256 ?? kept?.sha256 };
    if (!(revision > latest) && kept !== null && !other(said)) return;
    latest = Math.max(latest, revision);
    inTurn(async () => {
      if (kept !== null && sha256 !== undefined && other(said)) {
        const now = await stateNow();
        if (other(now)) {
          latest = now.revision;
          behind = true;
        }
      }
      await follow();
    });
  }

  function hidden() {
    if (document.visibilityState === "hidden" && unsaved()) settle();
  }

  // Nothing can be sent as the page goes, so the reader is asked to stay while something is not
  // saved, and it is saved meanwhile.
  function leaving(event) {
    if (!unsaved()) return;
    event.preventDefault();
    event.returnValue = "";
    settle();
  }

  // Everything typed saved, the frame held from then on. It answers null, or why something is not in
  // the file, the frame let go again.
  function emptied() {
    if (kept !== null) hold("Saving…");
    return inTurn(async () => {
      if (kept === null) return null;
      hold("Saving…");
      await saveAll();
      const reason = problem !== null ? why() : clash === null ? null : `${clash}; your version is kept as a file`;
      if (reason === null) return null;
      hold(null);
      await follow();
      return reason;
    });
  }

  // The same before the page goes to another artifact. A fetch under way is not waited for: before the
  // editor has the file nothing can be unsaved.
  function leave() {
    if (kept === null) return Promise.resolve(null);
    for (const control of fetching.keys()) control.abort();
    return emptied();
  }

  // Held first, which ends a syllable being composed. The server's own flush and lock come in between,
  // so *work* is not in the queue; the frame is let go in it, after the file that was written is loaded.
  async function during(words, work) {
    const turn = works += 1;
    working = words;
    freeze();
    try {
      const reason = await emptied();
      if (reason !== null) throw new Error(`Nothing was done, as what you typed is not in the file: ${reason}`);
      return await work();
    } finally {
      // Not when the next thing asked for has begun, which holds the frame for itself.
      inTurn(() => {
        if (turn !== works) return;
        working = null;
        hold(null);
      });
    }
  }

  window.addEventListener("message", receive);
  document.addEventListener("visibilitychange", hidden);
  window.addEventListener("beforeunload", leaving);
  window.addEventListener("pagehide", left);
  document.addEventListener("pointerdown", elsewhere, true);
  document.addEventListener("focusin", elsewhere);
  document.addEventListener("keydown", tabbed, true);

  return {
    alias,
    format,
    show(wanted) {
      view = wanted;
      freeze();
      if (wanted === "edit") return inTurn(() => open());
      return settle();
    },
    warm: () => inTurn(() => {
      if (source === null && kept === null && warming === null && view === "read") warming = warmed();
    }),
    cool: () => inTurn(() => {
      if (source === null || kept !== null || warming !== null || view !== "read") return;
      source = null;
      untold = null;
      startFrame(null);
    }),
    close() {
      if (closed) return;
      closed = true;
      clearTimeout(timer);
      clearTimeout(limit);
      for (const control of fetching.keys()) control.abort();
      stopWaiting(new Error("the editor was closed"));
      window.removeEventListener("message", receive);
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("beforeunload", leaving);
      window.removeEventListener("pagehide", left);
      document.removeEventListener("pointerdown", elsewhere, true);
      document.removeEventListener("focusin", elsewhere);
      document.removeEventListener("keydown", tabbed, true);
      left();
      if (source !== null) tell(false);
      startFrame(null);
    },
    settle: () => inTurn(async () => {
      await saveAll();
      await follow();
      return problem === null;
    }),
    leave,
    during,
    // Not left after all: the reader chose the file shown again.
    stay: () => hold(null),
    keydown,
    look,
    redraw: draw,
    rests: () => resting,
    unsaved,
    point(block, offset) {
      if (kept === null) return;
      send({ type: "view", block, offset });
      send({ type: "highlight", blocks: [block] });
    },
    heard(message) {
      if (message.type === "native-flush") {
        settle(message.token);
      } else if (message.type === "native-lock") {
        locked = true;
        locks += 1;
        locker = message.by === "owner" ? "The file is being changed…" : "The agent is editing…";
        if (source !== null) send({ type: "lock" });
        freeze();
      } else if (message.type === "native-unlock") {
        // After the batch's revision has been loaded, which is in the queue already.
        const mine = locks;
        inTurn(() => {
          if (locks !== mine) return;
          locked = false;
          if (source !== null) send({ type: "unlock" });
          freeze();
        });
      } else if (message.type === "native-revision") {
        if (message.by === "agent") {
          marks = message.blocks;
          bar.batch(message);
        } else if (message.by === "undo") {
          bar.batch(null);
        }
        known(message.revision);
      } else if (message.type === "native-behind") {
        news += 1;
        disk(message.message);
      } else if (message.type === "native-disk-refused") {
        bar.notice(message.message, message.conflict ?? null);
      }
    },
    known,
    connected() {
      if (kept !== null) tell(true);
      look().catch((error) => console.error(error));
      if (problem?.again) settle();
    },
    // No unlock is heard while the socket is closed; a save that meets the batch is rebased on it.
    lost() {
      if (!locked) return;
      locked = false;
      if (source !== null) send({ type: "unlock" });
      freeze();
    },
    // The file as it is, without what the editor holds unsaved.
    reload: () => inTurn(() => open(true)),
    // The editor's own undo, by its key, then a save. The bar's button gives the focus back, so that
    // the next Ctrl+Z reaches the editor.
    undoLast() {
      const target = there(caret) ? caret : typingField();
      const win = target?.ownerDocument.defaultView;
      target?.dispatchEvent(new win.KeyboardEvent("keydown", {
        key: "z", code: "KeyZ", keyCode: 90, which: 90, ctrlKey: !MAC, metaKey: MAC, bubbles: true, cancelable: true,
      }));
      if (target) give(target);
      else frame.contentWindow.focus();
      return settle();
    },
    undo: (batch) => settle().then(() => fetchJson(`${base}/undo`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ batch }),
    })),
    restore: (revision, sha256) => settle().then(() => fetchJson(`${base}/restore`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ revision, sha256 }),
    })),
  };
}
