// The file panel on the left: the files of the tool's folder as a tree, opened by the folder
// button in the top bar, which the browser keeps open or closed for next time. On a wide screen
// the panel is a column of its own. On a narrow or upright one the page's style lays it over the
// workspace, and it closes once a file is chosen. The server lists the folder's own files and
// folders and nothing else in it (shared/files_panel.py), one folder at a time: the panel asks for
// the folders it shows open, and for a search by name once the reader has typed it. A file the page opens itself, as its
// editor opens a source, goes to the page, an image or a PDF to a preview over the page, and any
// other file to a tab of its own. Each row's ⋯ (or a right click) renames, downloads or deletes it into the trash, and the
// head's ⋯ makes a file or a folder or uploads files. Files and folders dropped from the
// computer upload into the folder they land on, and a row dragged onto a folder moves there.
// While the server turns rename and move off, as tex-mcp-web's does while the files sync with
// Overleaf, the panel offers neither.
//
// The tree takes the keys of a WAI-ARIA tree: up and down move from row to row, right opens a
// folder and then goes into it, left closes it or goes to the folder a row is in, Enter opens, F2
// renames, Delete deletes, and the context menu key or Shift+F10 opens the row's menu, whose items
// up and down move through and Escape closes.
//
// createFiles takes prefix, which begins the names the browser keeps the panel's state under, as
// "texMcp"; noun, what the folder is to the reader, as "paper"; example, a file name to suggest
// for a new file; openSource(file), which opens a file the page opens itself and says whether it
// did; refreshSources(), after the files change; unsaved(), the file the editor holds unsaved
// edits to, or null; letGo(path), which tells the editor that the reader agreed to lose the edits
// to *path*, and null that the panel is done with them; and resized(), after the panel opens or
// closes or its width changes. It gives attach() and refresh().
//
// On a wide screen the panel's right edge is dragged to widen or narrow it, as the comment
// panel's left edge is, from NARROWEST to half the window. The arrows on the focused edge step
// it, Home to the widest and End to the narrowest, and a double click gives back the width the
// page's style sets. The browser keeps the width.
//
// Shared by the review tools. It is written in tex-mcp-web, and scripts/share_page.py copies it
// to the others. A copy is never edited by hand.

import { $, h } from "./dom.js";
import { responseError } from "./comment-api.js";
import { follow, stepped } from "./panel-grips.js";

const IMAGE_TYPES = /\.(png|jpe?g|gif|svg|webp)$/i;
const DRAG_TYPE = "application/x-review-files-path";
const ITEM = '[role="treeitem"]';
// The panel's width as the page's style reads it.
const WIDTH = "--files-width";
const NARROWEST = 160;
// How long after the last letter of a search the server is asked, in milliseconds.
const TYPED = 250;

export function createFiles({ prefix, noun, example, openSource, refreshSources, unsaved, letGo, resized }) {
  // Where the browser keeps the folders open, whether the panel is open, and its width.
  const KEPT = { open: `${prefix}FilesOpen`, panel: `${prefix}FilesPanel`, width: `${prefix}FilesWidth` };
  // What each folder read holds, by its path, with how many more it has than are listed; what the
  // search found, or null without one; the entries of both by path; the folders open; the menu
  // shown; the row the keys are on; why rename and move are off, or null while they are on; and
  // the trash, with the days it keeps a file.
  const state = { folders: new Map(), found: null, byPath: new Map(), open: openFolders(), menu: null, active: null,
    renameOff: null, trash: null, trashDays: null };

  function openFolders() {
    try { return new Set(JSON.parse(localStorage.getItem(KEPT.open) || "[]")); } catch { return new Set(); }
  }

  function keepOpenFolders() {
    try { localStorage.setItem(KEPT.open, JSON.stringify([...state.open])); } catch { /* per-viewer only */ }
  }

  function parentOf(path) {
    const at = path.lastIndexOf("/");
    return at < 0 ? "" : path.slice(0, at);
  }

  function nameOf(path) {
    return path.slice(path.lastIndexOf("/") + 1);
  }

  function rawUrl(path) {
    return `files/raw?path=${encodeURIComponent(path)}`;
  }

  async function post(url, body) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error(await responseError(response));
    return response.json();
  }

  function report(error) {
    console.error(error);
    alert(error.message);
  }

  // A line under the search box, as what an upload left out; "" hides it.
  function say(text, title = "") {
    const line = $("#files-status");
    line.textContent = text;
    line.title = title;
    line.hidden = !text;
  }

  async function changed() {
    await refresh();
    if (searched()) await search();
    await refreshSources();
  }

  // *request* sent, *done* once it succeeds, and the lists read again. With *edits*, the file
  // whose unsaved edits the reader agreed to lose, the editor lets them go without asking again,
  // also when the server tells the page of the change before the request answers, and keeps
  // them when the request fails.
  async function change(edits, request, done = () => {}) {
    letGo(edits);
    try {
      await request();
      done();
      await changed();
    } finally {
      letGo(null);
    }
  }

  // ----- the tree -----

  // Outline icons: a folder closed and open, and a file by kind, code, a document, a table, an
  // image, Markdown or a PDF; with the chevron that opens a folder and the magnifier of the search.
  const ICONS = {
    folder: '<path d="M2 6a2 2 0 0 1 2-2h5l2 2h9a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2Z"/>',
    open: '<path d="M2 11V6a2 2 0 0 1 2-2h5l2 2h8a2 2 0 0 1 2 2v3M4 11h18l-3 10H2Z"/>',
    code: '<path d="m8 8-4 4 4 4m8-8 4 4-4 4m-3-11-2 14"/>',
    document: '<path d="M14 2H5v20h14V7Zm0 0v5h5M8 12h8m-8 4h6"/>',
    table: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M9 4v16m6-10v10M3 15h18"/>',
    image: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8" cy="8" r="1.5"/><path d="m3 17 6-6 4 4 3-3 5 5"/>',
    markdown: '<path d="M3 18V6l5 6 5-6v12m3-5 3 4 3-4m-3 3V6"/>',
    pdf: '<path d="M14 2H5v20h14V7Zm0 0v5h5M8 13h2.5a1.5 1.5 0 0 1 0 3H8v-5m0 5v2"/>',
    chevron: '<path d="m9 5 7 7-7 7"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  };

  function icon(kind) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    for (const [name, value] of Object.entries({ viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
      "stroke-width": "1.5", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" })) {
      svg.setAttribute(name, value);
    }
    svg.innerHTML = ICONS[kind] ?? ICONS.document;
    return svg;
  }

  function kindOf(entry) {
    if (entry.dir) return "folder";
    const suffix = entry.path.toLowerCase().split(".").pop();
    if (/^(tex|bib|sty|cls|bst|py|sh|tcl|js|mjs|json|ya?ml|html?|css)$/.test(suffix)) return "code";
    if (/^(csv|tsv|xlsx?)$/.test(suffix)) return "table";
    if (IMAGE_TYPES.test(entry.path)) return "image";
    if (/^(md|markdown)$/.test(suffix)) return "markdown";
    return suffix === "pdf" ? "pdf" : "document";
  }

  function sizeOf(bytes) {
    if (bytes == null) return "";
    if (bytes < 1024) return `${bytes} B`;
    return bytes < 1024 ** 2 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  }

  function shown() {
    return $(".layout").classList.contains("files-open");
  }

  function searched() {
    return $("#files-search").value.trim();
  }

  // The folder *top* and the folders shown open in it: those open in folders that are open.
  function openIn(top) {
    const within = (path) => path === top || (path !== "" && state.open.has(path) && within(parentOf(path)));
    return [top, ...[...state.open].filter((path) => path !== top && within(path))];
  }

  // The folder *path* read from the server, and forgotten when it is not there any more.
  async function readFolder(path) {
    const response = await fetch(path ? `files?dir=${encodeURIComponent(path)}` : "files");
    if (!response.ok) return;
    const data = await response.json();
    if (data.entries) state.folders.set(path, data);
    else state.folders.delete(path);
    if (path) return;
    state.renameOff = data.rename_off;
    state.trash = data.trash;
    state.trashDays = data.trash_days;
    $("#files-root").textContent = data.root || "Files";
  }

  // The folders shown open read again. Asked for while they are read, they are read once more
  // after, however often that was: files that change all the time never have two reads at once.
  let reading = null, next = null;
  function refresh() {
    if (!shown()) return Promise.resolve();
    if (!reading) {
      reading = Promise.all(openIn("").map(readFolder)).then(render).finally(() => { reading = null; });
      return reading;
    }
    next ??= reading.catch(() => {}).then(() => {
      next = null;
      return refresh();
    });
    return next;
  }

  // The files with the words of the search in their name. A search no longer wanted is given up,
  // and the server stops looking.
  let looking = null, typed = null;
  async function search() {
    looking?.abort();
    looking = null;
    const words = searched();
    if (!words || !shown()) {
      state.found = null;
      render();
      return;
    }
    const mine = looking = new AbortController();
    try {
      const response = await fetch(`files?find=${encodeURIComponent(words)}`, { signal: mine.signal });
      if (!response.ok) throw new Error(await responseError(response));
      state.found = await response.json();
      render();
    } catch (error) {
      if (!mine.signal.aborted) throw error;
    }
  }

  // The tree of what a search found: each file and folder in the folders it lies in.
  function foundTree() {
    const folders = new Map([["", []]]);
    const listed = new Map(state.found.entries.map((entry) => [entry.path, entry]));
    const place = (entry) => {
      const parent = parentOf(entry.path);
      if (!folders.has(parent)) {
        folders.set(parent, []);
        place(listed.get(parent) ?? { path: parent, dir: true, link: false });
      }
      if (!folders.get(parent).includes(entry)) folders.get(parent).push(entry);
    };
    for (const entry of listed.values()) place(entry);
    for (const entries of folders.values()) {
      entries.sort((one, other) => other.dir - one.dir || nameOf(one.path).localeCompare(nameOf(other.path)));
    }
    return new Map([...folders].map(([path, entries]) => [path, { entries, more: 0 }]));
  }

  function render() {
    const folders = state.found ? foundTree() : state.folders;
    state.byPath = new Map([...state.folders.values(), ...folders.values()]
      .flatMap(({ entries }) => entries.map((entry) => [entry.path, entry])));
    // A folder a search found shows what was found in it, or once the reader opens it all it holds.
    const expanded = (path) => (state.found ? folders.has(path) || (state.open.has(path) && state.folders.has(path))
      : state.open.has(path));
    const note = (text) => h("p", { class: "files-note", text });
    // What the folder *path* holds, or that it is still being read.
    const inside = (path, depth) => {
      const held = folders.get(path) ?? state.folders.get(path);
      if (!held) return [note("Reading…")];
      const nodes = held.entries.map((entry) => node(entry, depth, entry.dir && expanded(entry.path), inside));
      if (held.more) nodes.push(note(`${held.more.toLocaleString("en")} more. Search by name to find one.`));
      return nodes.length ? nodes : [note("Empty folder")];
    };
    const top = state.folders.get("");
    $("#files-count").textContent = top ? String(top.entries.length + top.more) : "";
    const tree = $("#files-tree");
    const scroll = tree.scrollTop;
    // The keys stay on their row when the tree is drawn again, and stay away from it when they
    // are elsewhere, as in the editor.
    const focused = tree.contains(document.activeElement);
    const empty = !folders.get("")?.entries.length;
    tree.replaceChildren(...(empty && folders.has("")
      ? [h("p", { class: "files-empty", text: state.found ? "No file names match." : "This folder is empty." })]
      : inside("", 0)));
    if (state.found?.more) tree.append(note(`Only the first ${state.found.entries.length} are shown.`));
    tree.scrollTop = scroll;
    const active = [...tree.querySelectorAll(ITEM)].find((item) => item.dataset.path === state.active);
    select(active ?? tree.querySelector(ITEM), focused);
  }

  // Each row is a tree item that holds the group of its folder's rows. The chevron and the ⋯
  // answer the pointer, and the keys do what they do from the row.
  function node(entry, depth, expanded, inside) {
    const kind = kindOf(entry);
    const row = h("div", {
      class: "files-row",
      draggable: state.renameOff ? "false" : "true",
      data: { path: entry.path, dir: entry.dir ? "1" : "" },
    },
    entry.dir ? h("span", { class: "files-toggle", onclick: () => choose(entry) }, icon("chevron"))
      : h("span", { class: "files-spacer" }),
    h("span", { class: `files-entry kind-${kind}`, title: entry.path, onclick: () => choose(entry) },
      h("span", { class: "files-icon" }, icon(entry.dir ? (expanded ? "open" : "folder") : kind)),
      h("span", { class: "files-name", text: nameOf(entry.path) }),
      entry.link ? h("span", { class: "files-link", title: "Symbolic link", text: "↗" }) : null,
      entry.dir ? null : h("small", { class: "files-size", text: sizeOf(entry.size) })),
    h("span", { class: "files-more", "aria-hidden": "true", onclick: (event) => openMenu(entry, event.currentTarget) }, "⋯"));
    const item = h("div", {
      class: "files-node", role: "treeitem", tabindex: "-1", "aria-label": nameOf(entry.path),
      "aria-level": String(depth + 1), "aria-selected": "false", data: { path: entry.path },
      ...(entry.dir ? { "aria-expanded": String(expanded) } : {}),
    }, row);
    if (expanded) item.append(h("div", { class: "files-children", role: "group" }, ...inside(entry.path, depth + 1)));
    return item;
  }

  // *item* made the row the keys are on: the one Tab reaches, marked selected, and focused
  // when *focus* says so.
  function select(item, focus = true) {
    if (!item) return;
    for (const other of $("#files-tree").querySelectorAll(`${ITEM}[tabindex="0"]`)) {
      other.tabIndex = -1;
      other.setAttribute("aria-selected", "false");
    }
    item.tabIndex = 0;
    item.setAttribute("aria-selected", "true");
    state.active = item.dataset.path;
    if (focus) item.focus();
  }

  function treeKey(event) {
    const item = event.target.closest?.(ITEM);
    if (!item || event.altKey || event.ctrlKey || event.metaKey) return;
    const entry = state.byPath.get(item.dataset.path);
    const items = [...$("#files-tree").querySelectorAll(ITEM)];
    const at = items.indexOf(item);
    const expanded = item.getAttribute("aria-expanded") === "true";
    const key = event.shiftKey && event.key === "F10" ? "ContextMenu" : event.key;
    if (key === "ArrowDown" || key === "ArrowUp") {
      select(items[at + (key === "ArrowDown" ? 1 : -1)]);
    } else if (key === "ArrowRight") {
      if (entry.dir && !expanded) choose(entry);
      else if (expanded && item.contains(items[at + 1])) select(items[at + 1]);
    } else if (key === "ArrowLeft") {
      if (expanded) choose(entry);
      else select(item.parentElement.closest(ITEM));
    } else if (key === "Enter" || key === " ") {
      choose(entry);
    } else if (key === "F2") {
      if (state.renameOff) say(state.renameOff);
      else rename(entry).catch(report);
    } else if (key === "Delete") {
      remove(entry).catch(report);
    } else if (key === "ContextMenu") {
      openMenu(entry, item.querySelector(".files-row"), item);
    } else {
      return;
    }
    // The comment list's keys, which hear the rest, leave these alone.
    event.preventDefault();
  }

  async function choose(entry) {
    if (entry.dir) {
      const opened = !state.open.delete(entry.path);
      if (opened) state.open.add(entry.path);
      keepOpenFolders();
      render();
      if (opened) await Promise.all(openIn(entry.path).map(readFolder)).then(render, console.error);
      return;
    }
    if (entry.source) {
      // The editor asks first when it holds unsaved edits to another file. Kept, they stay
      // there with the file that has them, and nothing else opens.
      try {
        if (await openSource(entry.path) && overWorkspace()) setOpen(false);
        return;
      } catch (error) {
        console.error(error);
      }
    }
    if (overWorkspace()) setOpen(false);
    if (IMAGE_TYPES.test(entry.path) || /\.pdf$/i.test(entry.path)) showImage(entry.path);
    else window.open(rawUrl(entry.path), "_blank", "noopener");
  }

  function showImage(path) {
    // A PDF shows in the browser's own viewer, a picture as itself; a click outside closes it.
    const pdf = /\.pdf$/i.test(path);
    const overlay = h("div", { class: "files-preview", onclick: (event) => {
      if (event.target === overlay || event.target.closest(".files-preview-close")) overlay.remove();
    } },
    pdf ? h("iframe", { src: rawUrl(path), title: path }) : h("img", { src: rawUrl(path), alt: path }),
    h("span", {}, path, " ", h("button", { class: "files-preview-close", type: "button", text: "Close" })));
    document.body.append(overlay);
  }

  // ----- a row's ⋯ -----

  // The menu closed, and the keys back on *back*, the row or button it opened from by keys.
  function closeMenu(back = null) {
    state.menu?.remove();
    state.menu = null;
    back?.focus();
  }

  // The menu of *entry* at *anchor*. Opened by keys, it takes them, and gives them back to
  // *back* when it closes.
  function openMenu(entry, anchor, back = null) {
    closeMenu();
    const item = (text, action) => h("button", {
      type: "button", role: "menuitem", tabindex: "-1", text,
      onclick: () => {
        closeMenu(back);
        Promise.resolve(action()).catch(report);
      },
    });
    const items = entry.root ? [
      item("New file…", () => create("", false)),
      item("New folder…", () => create("", true)),
      item("Upload…", () => upload("")),
      item("Refresh", () => refresh())]
      : [
        state.renameOff ? null : item("Rename…", () => rename(entry)),
        entry.dir ? item("New file here…", () => create(entry.path, false)) : null,
        entry.dir ? item("New folder here…", () => create(entry.path, true)) : null,
        entry.dir ? item("Upload here…", () => upload(entry.path)) : null,
        entry.dir ? null : item("Download", () => download(entry.path)),
        item("Delete", () => remove(entry))];
    const menu = h("div", {
      class: "files-menu", role: "menu", data: { path: entry.path ?? "" },
      onkeydown: (event) => menuKey(event, back),
      // The context menu key, pressed on a row, may reach the menu it opened.
      oncontextmenu: (event) => event.preventDefault(),
    }, ...items);
    const box = anchor.getBoundingClientRect();
    Object.assign(menu.style, { left: `${box.left}px`, top: `${box.bottom + 2}px` });
    document.body.append(menu);
    state.menu = menu;
    if (back) menu.querySelector("button").focus();
  }

  function menuKey(event, back) {
    const items = [...state.menu.querySelectorAll('[role="menuitem"]')];
    const at = items.indexOf(document.activeElement);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      items[(at + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
    } else if (event.key === "Escape" || event.key === "Tab") {
      closeMenu(back);
    } else {
      return;
    }
    event.preventDefault();
  }

  // The file the editor holds unsaved edits to when it is *path* or lies in it, else null.
  function editsIn(path) {
    const open = unsaved();
    return open && (open === path || open.startsWith(`${path}/`)) ? open : null;
  }

  function lost(edits, done) {
    return `The unsaved changes to ${edits} in the editor are lost once it is ${done}.`;
  }

  async function rename(entry) {
    const to = prompt(`New name or path for ${entry.path}`, entry.path)?.trim();
    if (!to || to === entry.path) return;
    await move(entry.path, to, "renamed");
  }

  // *from* renamed or moved to *to*, once the reader agrees to lose unsaved edits to it.
  async function move(from, to, done) {
    const edits = editsIn(from);
    if (edits && !confirm(`${lost(edits, done)} ${done === "renamed" ? "Rename" : "Move"} ${from}?`)) return;
    await change(edits, () => post("files/rename", { from, to }), () => {
      if (state.active === from) state.active = to;
      if (parentOf(to)) state.open.add(parentOf(to));
      keepOpenFolders();
    });
  }

  async function create(folder, dir) {
    const name = prompt(dir ? "New folder name" : `New file name (e.g. ${example})`);
    if (!name?.trim()) return;
    const path = folder ? `${folder}/${name.trim()}` : name.trim();
    await post("files/new", { path, dir });
    if (folder) state.open.add(folder);
    keepOpenFolders();
    await changed();
  }

  async function remove(entry) {
    const what = entry.dir ? `the folder ${entry.path} and everything in it` : entry.path;
    const edits = editsIn(entry.path);
    if (!confirm(`Delete ${what}? It goes to ${state.trash} in the ${noun}, which is emptied after ${state.trashDays} days.`
      + (edits ? ` ${lost(edits, "deleted")}` : ""))) return;
    await change(edits, () => post("files/delete", { path: entry.path }), () => {
      if (state.active === entry.path) state.active = parentOf(entry.path);
    });
  }

  function download(path) {
    const link = h("a", { href: rawUrl(path), download: nameOf(path) });
    document.body.append(link);
    link.click();
    link.remove();
  }

  // ----- uploads -----

  function upload(folder) {
    const input = $("#files-upload-input");
    input.onchange = () => {
      const files = [...input.files].map((file) => ({ file, path: file.name }));
      input.value = "";
      if (files.length) send(folder, files).catch(report);
    };
    input.click();
  }

  // *files* uploaded into *folder*, and a name already there replaced once the reader agrees.
  // The server leaves out what is none of the folder's own files, and the line under the search box
  // says how many. The list is read again whatever the upload ends in, since what came before
  // an error is saved.
  async function send(folder, files) {
    say("");
    let replace = false;
    try {
      for (;;) {
        const form = new FormData();
        form.append("dir", folder);
        if (replace) form.append("replace", "1");
        for (const { file, path } of files) {
          form.append("path", path);
          form.append("file", file, nameOf(path));
        }
        const response = await fetch("files/upload", { method: "POST", body: form });
        if (response.status === 409 && !replace) {
          const why = await responseError(response);
          if (!confirm(`${why}. Replace the files that are already there?`)) return;
          replace = true;
          continue;
        }
        if (!response.ok) throw new Error(await responseError(response));
        const { skipped } = await response.json();
        if (skipped.length) {
          say(`Left out ${skipped.length} ${skipped.length === 1 ? "file that is" : "files that are"} none of the ${noun}'s.`,
            skipped.join("\n"));
        }
        if (folder) state.open.add(folder);
        keepOpenFolders();
        return;
      }
    } finally {
      await changed();
    }
  }

  // The files of a drop, with the paths inside a dropped folder.
  async function droppedFiles(transfer) {
    const entries = [...transfer.items].map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
    if (!entries.length) return [...transfer.files].map((file) => ({ file, path: file.name }));
    const found = [];
    const walk = async (entry, prefix) => {
      if (entry.isFile) {
        const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
        found.push({ file, path: `${prefix}${entry.name}` });
        return;
      }
      const reader = entry.createReader();
      let batch;
      do {
        batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
        for (const child of batch) await walk(child, `${prefix}${entry.name}/`);
      } while (batch.length);
    };
    for (const entry of entries) await walk(entry, "");
    return found;
  }

  // The folder a drop at *target* lands in: a folder row, the folder of a file row, else the top.
  function dropFolder(target) {
    const at = target.closest?.(".files-row");
    if (!at) return "";
    return at.dataset.dir ? at.dataset.path : parentOf(at.dataset.path);
  }

  function attachDrops() {
    const tree = $("#files-panel");
    let marked = null;
    const mark = (element) => {
      marked?.classList.remove("drop-here");
      marked = element;
      marked?.classList.add("drop-here");
    };
    tree.addEventListener("dragstart", (event) => {
      const at = event.target.closest?.(".files-row");
      if (!at) return;
      event.dataTransfer.setData(DRAG_TYPE, at.dataset.path);
      event.dataTransfer.effectAllowed = "move";
    });
    tree.addEventListener("dragover", (event) => {
      const types = [...event.dataTransfer.types];
      if (!types.includes(DRAG_TYPE) && !types.includes("Files")) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = types.includes(DRAG_TYPE) ? "move" : "copy";
      const folder = dropFolder(event.target);
      mark(folder ? tree.querySelector(`.files-row[data-path="${CSS.escape(folder)}"]`) : tree);
    });
    tree.addEventListener("dragleave", (event) => {
      if (!tree.contains(event.relatedTarget)) mark(null);
    });
    tree.addEventListener("drop", (event) => {
      event.preventDefault();
      mark(null);
      const folder = dropFolder(event.target);
      const moved = event.dataTransfer.getData(DRAG_TYPE);
      if (moved) {
        const to = folder ? `${folder}/${nameOf(moved)}` : nameOf(moved);
        if (state.renameOff || to === moved || to.startsWith(`${moved}/`)) return;
        move(moved, to, "moved").catch(report);
        return;
      }
      droppedFiles(event.dataTransfer).then((files) => files.length && send(folder, files)).catch(report);
    });
  }

  // ----- the panel -----

  // Whether the panel lies over the workspace, as the page's style places it on a narrow or upright screen.
  function overWorkspace() {
    return getComputedStyle($("#files-panel")).position === "absolute";
  }

  function setOpen(open) {
    $(".layout").classList.toggle("files-open", open);
    $("#files-btn").classList.toggle("active", open);
    $("#files-btn").setAttribute("aria-pressed", String(open));
    try { localStorage.setItem(KEPT.panel, open ? "1" : "0"); } catch { /* per-viewer only */ }
    resized();
    if (open) Promise.all([refresh(), search()]).catch((error) => console.error(error));
    else looking?.abort();
  }

  // ----- the panel's width -----

  function setWidth(pixels) {
    const width = Math.round(Math.max(NARROWEST, Math.min(pixels, window.innerWidth * 0.5)));
    $(".layout").style.setProperty(WIDTH, `${width}px`);
    return width;
  }

  function keepWidth(pixels) {
    try { localStorage.setItem(KEPT.width, String(pixels)); } catch { /* per-viewer only */ }
  }

  function attachWidthGrip() {
    let kept = 0;
    try { kept = Number(localStorage.getItem(KEPT.width)); } catch { /* the width the page's style sets */ }
    if (kept > 0) setWidth(kept);
    const grip = $("#files-width-grip");
    grip.addEventListener("pointerdown", (down) => {
      const left = $("#files-panel").getBoundingClientRect().left;
      let pixels = null;
      grip.classList.add("dragging");
      document.body.classList.add("sidebar-resizing");
      follow(grip, down, (pointer) => {
        pixels = setWidth(pointer.x - left);
        resized();
      }, () => {
        grip.classList.remove("dragging");
        document.body.classList.remove("sidebar-resizing");
        if (pixels !== null) keepWidth(pixels);
        resized();
      });
    });
    grip.addEventListener("keydown", (event) => {
      const wanted = stepped(event, "ArrowRight", "ArrowLeft", $("#files-panel").getBoundingClientRect().width);
      if (wanted === null) return;
      event.preventDefault();
      keepWidth(setWidth(wanted));
      resized();
    });
    grip.addEventListener("dblclick", () => {
      try { localStorage.removeItem(KEPT.width); } catch { /* per-viewer only */ }
      $(".layout").style.removeProperty(WIDTH);
      resized();
    });
  }

  function attach() {
    attachWidthGrip();
    $("#files-btn").addEventListener("click", () => setOpen(!$(".layout").classList.contains("files-open")));
    // A press by keys, which clicks with no pointer, gives the menu the keys.
    $("#files-root-more").addEventListener("click", (event) =>
      openMenu({ root: true }, event.currentTarget, event.detail === 0 ? event.currentTarget : null));
    $("#files-search").addEventListener("input", () => {
      clearTimeout(typed);
      typed = setTimeout(() => search().catch(report), searched() ? TYPED : 0);
    });
    $(".files-head .files-icon").append(icon("folder"));
    $(".files-search .files-icon").append(icon("search"));
    const tree = $("#files-tree");
    tree.addEventListener("keydown", treeKey);
    // A row clicked takes the keys, as does one reached by Tab.
    tree.addEventListener("focusin", (event) => {
      const item = event.target.closest?.(ITEM);
      if (item && item.tabIndex !== 0) select(item, false);
    });
    tree.addEventListener("contextmenu", (event) => {
      const item = event.target.closest?.(ITEM);
      if (!item) return;
      event.preventDefault();
      // The context menu key opens the menu itself, before this event comes.
      if (state.menu?.dataset.path === item.dataset.path) return;
      openMenu(state.byPath.get(item.dataset.path), item.querySelector(".files-row"));
    });
    document.addEventListener("pointerdown", (event) => {
      if (state.menu && !state.menu.contains(event.target)) closeMenu();
    });
    attachDrops();
    let open = false;
    try { open = localStorage.getItem(KEPT.panel) === "1"; } catch { /* closed */ }
    if (open) setOpen(true);
  }

  return { attach, refresh };
}
