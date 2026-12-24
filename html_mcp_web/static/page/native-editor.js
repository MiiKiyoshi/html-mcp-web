// One received Word or Hangul file open in its own editor: the editor's page in a frame, its
// messages (editors/apps/protocol.js), and every save. The file is the owner's: what is typed is
// written, kept as a conflict copy, or said to be unsaved, and never dropped in silence.
//
// The editor is asked for its bytes (`flush`) 1.5 s after the last change, when the page is hidden
// or the frame loses the focus, on Ctrl+S or Cmd+S, and when the server asks before an agent's
// batch, whose token the save then carries. The bytes go to native/save with the revision, its
// sha256 and the key of the editor's previous output (`kept`), from which the server finds what
// changed. Loads and saves run one after another (`inTurn`), so none reads a document half loaded.
//
// - A change made while a save is on its way sets `dirty` again, and the next save takes it.
// - A save whose answer did not come (the network, a server that stopped) may have been written:
//   the same bytes are sent again first (`unsure`), under the id the save had, by which the server
//   knows if it wrote them.
// - When the file has moved on (a save answered `rebased`, a revision by anyone else), the frame
//   is held still, what was typed until then is saved, and the file is loaded again (`follow`).
//   What cannot be saved keeps the editor as it is, and the bar says why.
// - Another file imported under the name starts again at revision 1. It is told by the sha256, and
//   loaded in the same way; the server keeps a save of the file before it as a conflict copy.
//
// nativeEditor takes alias and format ("docx" or "hwpx"); frame, the iframe the editor runs in,
// which is made anew each time the editor starts; bar, what the page shows of it: status(words,
// state), hold(words) over the frame or hold(null), problem(message) or problem(null),
// conflict(name, at, why), a version kept as a copy just now, batch(message) after an agent's batch or batch(null), notice(words, name),
// shut(message), the editor not to be had, and selection(words, place), the words chosen in the
// editor or null, with where the pointer chose them on the screen or null; socket (open(),
// send(message)); and fetchJson. It gives alias and format;
// show("edit" or "read"); close(); settle(), everything typed saved, answering whether it is;
// leave(), the same before the page goes to another artifact, answering null or why not, and
// stay(), when it does not go after all; keydown(event), Ctrl+S or Cmd+S in the page around the
// frame; heard(message), a native-* message of the server's; known(revision, sha256), a revision the
// file is said to be at; connected() and lost(), the socket's; during(words, work), work that writes
// the file from beside the editor (the Changes panel's), done with everything typed saved and the
// frame held, words over it; reload(), undoLast(), undo(batch) and
// restore(revision, sha256); unsaved(); and point(block, offset), a paragraph shown and marked a
// moment.

// Where a tab keeps that this artifact's editor is being loaded. An iPad short of memory ends the
// page there and opens it again, which then finds the mark (native-view.js).
export const loadingKey = (alias) => `html-mcp-native-loading:${alias}`;

const PAUSE_MS = 1500;
// How long until a save whose answer did not come is sent again, doubled each time up to a minute.
const AGAIN_MS = 5000;
const AGAIN_MOST_MS = 60000;
// The longest each step is waited for: the editor's start holds a download of tens of MB.
const START_MS = 180000;
const LOAD_MS = 120000;
const FLUSH_MS = 30000;
const SAVE_MS = 180000;
// The Hangul editor's page looks for a change twice a second: a key this recent may be one it has
// not said yet.
const UNSEEN_MS = 700;
const PROTOCOL = 1;
const APPS = { docx: "docx", hwpx: "hwp" };
const MAC = /Mac|iPhone|iPad/.test(navigator.platform);

// A save's name, 32 hexadecimal digits; crypto.randomUUID is not there over plain http.
const saveId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");

const same = (a, b) => a.length === b.length && a.every((byte, at) => byte === b[at]);

export function nativeEditor({ alias, format, frame, bar, socket, fetchJson }) {
  const base = `/artifacts/${encodeURIComponent(alias)}/native`;
  let view = "read";
  let closed = false;
  // The editor's page: its address while it is up, or null; whether it stopped answering; and the
  // answer awaited of it.
  let source = null;
  let hung = false;
  let awaited = null;
  // The editor's output the server knows, while a document is open: its bytes, the revision and the
  // key it goes by there, and the id of the save it was. After a rebased save, `before` is the last
  // one that stood for a revision.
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
  // What has just lost the focus in the page around the frame.
  let lost = null;
  let lastKey = 0;
  // The words chosen in the editor, and where on the screen the pointer was let go last, until a
  // key or a scroll.
  let chosen = null;
  let pointer = null;
  let timer = null;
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
    later(PAUSE_MS);
    draw();
  }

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
      win.addEventListener("keydown", (event) => {
        if (types(event)) lastKey = Date.now();
        pointer = null;
        keydown(event);
      }, true);
      win.addEventListener("pointerup", (event) => pointed(onScreen(win, event.clientX, event.clientY)), true);
      win.addEventListener("wheel", () => pointed(null), { capture: true, passive: true });
      win.addEventListener("focusin", (event) => { caret = event.target; });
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
      frame.inert = true;
      frame.blur();
    } else if (!held && frame.inert) {
      frame.inert = false;
      if (focused) refocus();
    }
    bar.hold(words);
  }

  // The focus given back to the field typed in, which an editor just unlocked takes a moment to
  // let have it, unless it has gone elsewhere in the page.
  function refocus(tries = 20) {
    if (closed || frame.inert || !caret?.isConnected || ![document.body, frame].includes(document.activeElement)) return;
    frame.contentWindow.focus();
    caret.focus();
    if (tries > 0 && caret.ownerDocument.activeElement !== caret) setTimeout(() => refocus(tries - 1), 50);
  }

  // An editor takes the focus as it opens a file. While the frame is held that is never the reader's
  // doing, so whoever is writing beside it (an answer, a comment) goes on there: the next key would
  // go into the file.
  function losing(event) {
    lost = event.target;
    setTimeout(() => { lost = null; });
  }

  function taken() {
    const writing = lost;
    if (!frame.inert || document.activeElement !== frame || writing === null) return;
    // Given back at once, it would be the page's in name only and the keys still the frame's.
    setTimeout(() => {
      if (document.activeElement === frame && writing.isConnected) writing.focus();
    });
  }

  function hold(words) {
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
    if (response.status >= 500) throw Object.assign(new Error(`${said.error}; it is tried again`), { again: true });
    return { ok: response.ok, said };
  }

  // The file as the server has it now.
  async function fetched() {
    const known = latest;
    const response = await reach("file?for=editor", { cache: "no-store" });
    if (!response.ok) throw new Error(await response.text());
    const revision = Number(response.headers.get("X-Revision"));
    const sha256 = response.headers.get("X-Sha256");
    return { known, revision, sha256, bytes: new Uint8Array(await response.arrayBuffer().catch(unreached)) };
  }

  async function load({ known, revision, sha256, bytes }) {
    const reader = place;
    kept = null;
    choose(null);
    // The caret does not come back with the file, and a key would land at its start.
    focused = false;
    const loaded = answer("loaded", LOAD_MS, "the editor did not open the file in time");
    marked(true);
    send({ type: "load", bytes, revision, name: `${alias}.${format}` });
    const { baseline } = await loaded;
    marked(false);
    kept = { bytes: baseline, revision, sha256, key: null, id: null, before: null };
    settled = baseline;
    unsure = null;
    clash = null;
    dirty = false;
    behind = false;
    problem = null;
    // What the file is at now, unless a later revision was heard of meanwhile.
    if (latest === known) latest = revision;
    watch();
    if (reader !== null) send({ ...reader, type: "view" });
    if (marks.length > 0) send({ type: "highlight", blocks: marks });
    marks = [];
    // The first save asks for it again when this one fails.
    await baselineKey().catch(() => {});
  }

  async function baselineKey() {
    const { ok, said } = await post("baseline", kept.bytes);
    if (!ok) throw new Error(said.error);
    kept.key = said.baseline;
  }

  // The server lost what a rebased save stood on. That save sent again, by its id and from the output
  // before it, has the server make it anew: a change counted from before it would be written twice.
  async function rebuild() {
    const lost = kept;
    kept = { ...lost.before, key: null };
    try {
      await write(lost.bytes, null, lost.id);
    } catch (error) {
      kept = lost;
      throw error;
    }
  }

  // The editor's bytes now, as a save the server answers or a conflict copy it keeps.
  async function write(bytes, token, id = saveId()) {
    for (let asked = false; ; asked = true) {
      unsure = { bytes, id };
      if (kept.key === null) await baselineKey();
      const query = new URLSearchParams({
        base: kept.revision, sha256: kept.sha256, baseline: kept.key, id, ...(token ? { token } : {}) });
      const { ok, said } = await post(`save?${query}`, bytes);
      if (ok) {
        kept = { bytes, revision: said.revision, sha256: said.sha256, key: said.baseline, id,
          before: said.rebased ? kept.before ?? kept : null };
        latest = Math.max(latest, said.revision);
        if (said.rebased) behind = true;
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
        clash = said.replaced ? "this file was replaced by another meanwhile" : "someone changed this paragraph meanwhile";
        bar.conflict(said.conflict, said.at, clash);
        behind = true;
        break;
      }
      unsure = null;
      throw new Error(said.refused ?? said.error);
    }
    unsure = null;
    settled = bytes;
  }

  // Everything typed until now written. A flush the server asked for is answered though nothing
  // changed: its batch waits for the token.
  async function put(token = null) {
    if (unsure !== null) await write(unsure.bytes, null, unsure.id);
    const flushed = answer("save", FLUSH_MS, "the editor did not answer");
    send({ type: "flush" });
    const { bytes } = await flushed;
    if (token !== null || !same(bytes, settled)) await write(bytes, token);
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
        if (!dirty && settled === before) await load(file);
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
    bar.problem(problem?.message ?? null);
    if (saving || (dirty && problem === null)) bar.status("Saving…", "saving");
    else bar.status(problem === null ? "Saved" : "Not saved", problem === null ? "saved" : "unsaved");
  }

  // ----- Opening and closing -----

  function tell(open) {
    if (socket.open()) socket.send({ type: "native-editor", artifact: alias, open });
  }

  async function start() {
    const state = await fetchJson(`${base}/state`);
    if (state.editors === null) throw new Error(state.reason);
    if (state.disk !== null) bar.notice(state.disk, null);
    source = `/_editors/${state.editors}/apps/${APPS[format]}/`;
    kept = null;
    hung = false;
    marked(true);
    startFrame(source);
    freeze();
    const { version } = await answer("ready", START_MS, "the editor did not start");
    if (version !== PROTOCOL) throw new Error("the installed editors are of another version; run html-mcp-web editors fetch");
    watch();
    await load(await fetched());
    tell(true);
  }

  // The editor cannot be had: the page shows the file read only and says why.
  function shut(error) {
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
    hold("Opening the file…");
    bar.status("Opening…", "opening");
    try {
      if (source === null || hung) await start();
      else await load(await fetched());
    } catch (error) {
      // A reload the server did not answer leaves the editor as it was.
      if (kept === null) shut(error);
      else trouble(error);
    }
    hold(null);
    draw();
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
        const now = await fetchJson(`${base}/state`);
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

  // Before the page goes to another artifact: everything typed saved, the frame held from then on. It
  // answers null, or why something is not in the file.
  function leave() {
    if (kept !== null) hold("Saving…");
    return inTurn(async () => {
      if (kept === null) return null;
      hold("Saving…");
      await saveAll();
      const why = problem?.message
        ?? (clash === null ? null : `${clash}; your version is kept as a file`);
      if (why === null) return null;
      hold(null);
      await follow();
      return why;
    });
  }

  // Held first, which ends a syllable being composed. The server's own flush and lock come in between,
  // so *work* is not in the queue; the frame is let go in it, after the file that was written is loaded.
  async function during(words, work) {
    const turn = works += 1;
    working = words;
    freeze();
    try {
      const why = await leave();
      if (why !== null) throw new Error(`Nothing was done, as what you typed is not in the file: ${why}`);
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
  window.addEventListener("blur", taken);
  document.addEventListener("focusout", losing);
  document.addEventListener("visibilitychange", hidden);
  window.addEventListener("beforeunload", leaving);
  window.addEventListener("pagehide", left);

  return {
    alias,
    format,
    show(wanted) {
      view = wanted;
      freeze();
      if (wanted === "edit") return inTurn(() => open());
      return settle();
    },
    close() {
      if (closed) return;
      closed = true;
      clearTimeout(timer);
      stopWaiting(new Error("the editor was closed"));
      window.removeEventListener("message", receive);
      window.removeEventListener("blur", taken);
      document.removeEventListener("focusout", losing);
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("beforeunload", leaving);
      window.removeEventListener("pagehide", left);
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
      } else if (message.type === "native-disk-refused") {
        bar.notice(message.message, message.conflict ?? null);
      }
    },
    known,
    connected() {
      if (kept !== null) tell(true);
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
    // The editor's own undo, by its key, then a save.
    undoLast() {
      const target = caret?.isConnected ? caret : null;
      const win = target?.ownerDocument.defaultView;
      target?.dispatchEvent(new win.KeyboardEvent("keydown", {
        key: "z", code: "KeyZ", keyCode: 90, which: 90, ctrlKey: !MAC, metaKey: MAC, bubbles: true, cancelable: true,
      }));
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
