// The Edit | Read switch of a received Word, Hangul or PowerPoint file, and what the page shows around its
// editor (native-editor.js): the save's state in the artifact's bar, a band over the file for what
// is not saved and what else the reader has to know, a cover while the frame is held, and a bar
// under the editor after an agent's batch, with its Undo. The ⋯ menu lists the file's versions, and
// the copies kept of what could not be written into it. Such a copy may be the only place of
// someone's words: each is told of, one after the other, in every tab and over reloads, until the
// reader downloads it or dismisses the message, which the browser keeps. The copy of a refused save
// that is still in the editor is told of with the refusal. The file's own tracked changes and
// comments are in the Changes panel (native-review.js); native-copy.js makes the copy for sending.
// Edit is the file in its editor; Read is the page made from it, read only, which also shows while the
// editor opens the file. A file opens in Edit,
// or as the reader last chose for it. On a touch device it opens in Read, and the editor, tens of
// megabytes, is loaded once Edit is tapped; so does a page that was ended while its editor loaded.
// A deck or document made of the page's own HTML has the switch too, for its owner (native-first.js):
// it opens in Read, the page as it always was, and its first Edit, once confirmed, makes the file. It
// goes on opening in Read until the reader chooses Edit; Versions goes back to its page.
// The browser the server opens for its own layout check gets the page made from the file alone: it
// opened the file in an editor as well, tens of megabytes, and an agent's edit waited for that one too.
// Every message is shown as text: a refusal quotes the file.
//
// createNativeView takes project; saveSource(), what is typed in the Source saved; the socket (open(),
// send(message)); prefix, what the browser keeps the choice under; anchors and commentOn(anchor), for
// the comments on the editor's words
// (native-comments.js); and for the Changes panel showRange(range), words of the page marked a
// moment, and showTab(name), a tab of the sidebar shown. It gives render(), the artifact shown
// followed; opened(comment), a comment opened in the list, shown in the editor while Edit shows;
// mayLeave(), what is typed saved before another artifact is shown, answering whether the page may
// go, and stay(), when it does not go after all; settle(), the same before an export; saved(),
// resolved once nothing is unsaved, before the page is loaded again for newer code; rests(), whether
// the page's own keys rest, those pressed being meant for the editor; heard(message), a message of
// the server's; connected() and lost(), the socket's; and attach().

import { isServersCheck } from "../layout-check.js";
import { $, h, scrollToShow } from "../shared/dom.js";
import { viewer } from "../shared/share.js";
import { setSidebarCollapsed } from "../shared/sidebar.js";
import { frameDocument } from "./deck-dom.js";
import { fetchJson, refusedWith } from "./fetch-json.js";
import { nativeComments } from "./native-comments.js";
import { attachCopy } from "./native-copy.js";
import { loadingKey, nativeEditor } from "./native-editor.js";
import { firstEdit } from "./native-first.js";
import { createNativeReview } from "./native-review.js";

// An owner's save may be a teammate's on a shared page: the versions keep no account.
const BY = { owner: "Edited on the page", agent: "Agent", disk: "Changed on disk", import: "As received",
  restore: "Restored", undo: "Agent's edit undone" };

const button = (text, title, onclick) => h("button", { type: "button", text, title, onclick });

// The note every batch has, of which of the file's parts it wrote; the reader is told the others.
const ROUTINE = ", every other part kept as received";
const toldNotes = (notes) => (notes ?? []).filter((note) => !note.endsWith(ROUTINE));

// How long the page made from a file has been read when its editor is started behind it.
const WARM_MS = 1500;
// How long the page has been out of sight when such an editor is let go again.
const REST_MS = 60000;

// What an agent's batch changed, by the blocks it names: b12 a paragraph, t3 or t3.r2.c1 a table, and
// s4 or s4.sh1.p0 a slide or something on it.
function changedWords(blocks) {
  const slides = [...new Set(blocks.flatMap((block) => /^s(\d+)/.exec(block)?.[1] ?? []))];
  if (slides.length > 6) return `The agent changed ${slides.length} slides.`;
  if (slides.length > 0) {
    const last = slides.pop();
    return `The agent changed slide${slides.length > 0 ? `s ${slides.join(", ")} and` : ""} ${last}.`;
  }
  const tables = new Set(blocks.filter((block) => block.startsWith("t")).map((block) => block.split(".")[0])).size;
  const paragraphs = blocks.filter((block) => !block.startsWith("t")).length;
  const count = (number, word) => (number === 0 ? [] : [`${number} ${word}${number === 1 ? "" : "s"}`]);
  const parts = [...count(paragraphs, "paragraph"), ...count(tables, "table")];
  return `The agent changed ${parts.join(" and ") || "the file"}.`;
}

// What the server refused in its own words, out of its JSON answer.
export const refusal = (error) => refusedWith(error).error;

export function createNativeView({ project, saveSource, socket, prefix, anchors, commentOn, showRange, showTab }) {
  // The artifact whose file is open, its editor, and the view shown of it.
  let shown = null;
  let editor = null;
  let view = null;
  // The artifact shown as its own page, whose first Edit makes its file, and the one whose Edit was
  // pressed here.
  let offered = null;
  let pressed = null;
  const pane = $("#artifact-pane");
  const band = $("#native-band");
  // What the band says, by its kind; the first of these that is set shows. "gone" is of a file no
  // longer shown, and stays until it is dismissed; "typing" is told while Edit shows.
  const said = { unreadable: null, problem: null, gone: null, disk: null, conflict: null, notice: null, editor: null, comment: null, shut: null, typing: null };
  // What waits for the editor to have nothing unsaved, or null.
  let waiting = null;

  const file = (path) => `${project.base()}/native/${path}`;
  const chosen = (alias) => `${prefix}NativeView:${alias}`;

  function drawBand() {
    const shows = ([kind, one]) => one !== null && (kind !== "typing" || view === "edit");
    const line = Object.entries(said).find(shows)?.[1] ?? null;
    band.hidden = line === null;
    pane.classList.toggle("has-native-band", line !== null);
    if (line !== null) band.replaceChildren(h("p", { text: line.words }), ...line.actions);
  }

  function say(kind, words, actions = []) {
    said[kind] = words === null ? null : { words, actions };
    drawBand();
  }

  const dismiss = (kind) => button("Dismiss", "Close this message", () => say(kind, null));
  const download = (name, onclick) => h("a", { class: "download-btn", href: file(`conflicts/${encodeURIComponent(name)}`),
    download: name, text: "Download", title: "Download this version of the file", onclick });
  const time = (at) => new Date(at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

  // ----- The copies kept -----

  // Why a copy was made, as far as this page heard, by its name.
  const reasons = new Map();
  const seenKey = () => `${prefix}NativeSeen:${shown}`;
  const seen = () => JSON.parse(localStorage.getItem(seenKey()) ?? "[]");
  // The same bytes kept again keep their name, and are told of again.
  const mark = ({ name, at }) => `${name} ${at}`;

  function tellCopy(copy) {
    if (copy === undefined) {
      say("conflict", null);
      return;
    }
    const see = () => {
      localStorage.setItem(seenKey(), JSON.stringify([...seen(), mark(copy)]));
      tellCopies();
    };
    say("conflict", reasons.get(copy.name) ?? `A version of this file with changes that are not in it is kept (${time(copy.at)})`,
      [download(copy.name, see), button("Dismiss", "Close this message; Versions still lists the copy", see)]);
  }

  async function tellCopies() {
    const alias = shown;
    const { copies } = await fetchJson(file("conflicts"));
    if (alias !== shown) return;
    const gone = seen();
    const left = copies.map(mark).filter((copy) => gone.includes(copy));
    if (left.length < gone.length) localStorage.setItem(seenKey(), JSON.stringify(left));
    tellCopy(copies.find((copy) => !left.includes(mark(copy))));
  }

  const comments = nativeComments({
    editor: () => editor, file, anchors, commentOn,
    tell: (words) => say("comment", words, [dismiss("comment")]),
  });

  const bar = {
    selection: comments.selected,
    status(words, state) {
      $("#native-status").textContent = words;
      $("#native-status").dataset.state = state;
    },
    hold(words) {
      $("#native-hold").hidden = words === null;
      if (words !== null) $("#native-hold-words").textContent = words;
    },
    covered(on) {
      $(".native-holder").classList.toggle("opening", on);
    },
    problem(message) {
      if (message === null) {
        if (said.problem !== null) say("problem", null);
        waiting?.();
        return;
      }
      const words = `Not saved: ${message}${waiting === null ? "" : ". A newer version of this page waits until this is saved"}`;
      if (said.problem?.words === words) return;
      say("problem", words, [
        button("Undo last change", "Undo the last change in the editor and save", () => editor.undoLast()),
        button("Reload file", "Open the file as it is, without what is not saved", () => editor.reload()),
      ]);
    },
    disk(message) {
      if (message !== (said.disk?.words ?? null)) say("disk", message);
    },
    editor(why, office) {
      review.editor(office);
      say("editor", why === null ? null : `This file opens in the simpler editor: ${why}`, [dismiss("editor")]);
    },
    copies() {
      tellCopies().catch((error) => console.error(error));
    },
    conflict(name, at, why) {
      reasons.set(name, `Not saved: ${why}. Your version is kept`);
      tellCopy({ name, at });
    },
    notice(words, name) {
      if (name === null) {
        say("notice", words, [dismiss("notice")]);
        return;
      }
      reasons.set(name, words);
      tellCopies().catch(() => say("notice", words, [download(name), dismiss("notice")]));
    },
    batch(message) {
      const line = $("#native-batch");
      line.hidden = message === null;
      if (message === null) return;
      const words = h("p", { role: "status", text: [changedWords(message.blocks),
        ...toldNotes(message.notes)].join(" ") });
      const undo = button("Undo", "Take this edit of the agent's back", async () => {
        undo.disabled = true;
        try {
          await editor.undo(message.batch);
          line.hidden = true;
        } catch (error) {
          words.textContent = `Not undone: ${refusal(error)}`;
          undo.disabled = false;
        }
      });
      line.replaceChildren(words, undo, button("Dismiss", "Close this message", () => { line.hidden = true; }));
    },
    shut(message) {
      say("shut", `This file is shown read only: ${message}`);
      bar.status("", "");
      reveal("read");
    },
  };

  // ----- The Changes panel -----

  // A block shown: in the editor, or on the page Read shows, whose blocks are numbered as the file's.
  function point(block) {
    if (view === "edit") {
      editor.point(block, 0);
      return;
    }
    const [, kind, number, row] = /^([bts])(\d+)(?:\.r(\d+))?/.exec(block) ?? [];
    const parts = number === undefined ? []
      : [...frameDocument().querySelectorAll(`[data-${kind === "s" ? "slide" : "block"}="${number}"]`)];
    if (parts.length === 0) return;
    // A table cut by a page's end repeats its head there, so its rows cannot be counted.
    const place = (parts.length === 1 && row !== undefined && parts[0].querySelectorAll("tr")[row]) || parts[0];
    const range = place.ownerDocument.createRange();
    range.selectNodeContents(place);
    scrollToShow(place, { behavior: "smooth", block: "center" });
    showRange(range);
  }

  const toldKey = () => `${prefix}NativeTold:${shown}`;
  const review = createNativeReview({
    root: $("#tab-changes"), project, fetchJson,
    settle: (words, work) => editor.during(words, work),
    view: {
      open() {
        setSidebarCollapsed(false);
        showTab("changes");
      },
      away: () => showTab("comments"),
      point,
      // What has to be known before typing, until the reader has closed it once.
      tell(words) {
        if (words === null || localStorage.getItem(toldKey()) === words) say("typing", null);
        else if (said.typing?.words !== words) {
          say("typing", words, [button("Dismiss", "Close this message; the Changes panel still says it", () => {
            localStorage.setItem(toldKey(), words);
            say("typing", null);
          })]);
        }
      },
      // The page Read shows is made from the file as it is now.
      wrote() {
        if (view === "read") fetchJson(file("project"), { method: "POST" }).catch((error) => console.error(error));
      },
      notes: toldNotes,
    },
  });

  function reveal(wanted) {
    view = wanted;
    drawBand();
    $(".layout").classList.toggle("native-edit", wanted === "edit");
    for (const choice of document.querySelectorAll(".native-view")) {
      const on = choice.dataset.nativeView === wanted;
      choice.classList.toggle("active", on);
      choice.setAttribute("aria-pressed", String(on));
    }
  }

  async function show(wanted) {
    const session = editor;
    say("shut", null);
    reveal(wanted);
    if (wanted === "edit") {
      await session.show("edit");
      return;
    }
    await session.show("read");
    // The page Read shows is made from the file as it is now, and comes over the socket.
    if (editor === session) await fetchJson(file("project"), { method: "POST" });
    // A touch device is short of the memory for an editor nobody asked for.
    if (navigator.maxTouchPoints > 1) return;
    warmSoon();
  }

  // An editor nobody asked for takes some 300 MB. In a tab behind others, or in a frame whose
  // window is put away, which its document's `hidden` does not say, it is let go after a while.
  let inSight = true;
  let resting = null;
  const watched = () => inSight && !document.hidden;

  function warmSoon() {
    const session = editor;
    setTimeout(() => { if (editor === session && view === "read" && watched()) session?.warm(); }, WARM_MS);
  }

  function sight() {
    if (!watched()) {
      resting ??= setTimeout(() => { if (view === "read") editor?.cool(); }, REST_MS);
      return;
    }
    if (resting === null) return;
    clearTimeout(resting);
    resting = null;
    if (editor !== null && view === "read" && !(navigator.maxTouchPoints > 1)) warmSoon();
  }
  document.addEventListener("visibilitychange", sight);
  new IntersectionObserver((entries) => {
    inSight = entries.at(-1).isIntersecting;
    sight();
  }).observe(document.documentElement);

  const made = () => project.project().artifacts[shown]?.native?.made === true;
  const ask = firstEdit({
    base: () => project.base(),
    saveSource,
    making: (alias) => { pressed = alias; },
  });

  const choose = (wanted) => {
    if (wanted === view) return;
    if (offered !== null) {
      ask(offered, project.artifact().layout);
      return;
    }
    localStorage.setItem(chosen(shown), wanted);
    show(wanted).catch((error) => say("notice", refusal(error), [dismiss("notice")]));
  };

  // The file made from the artifact's page cannot be opened: its page is there to go back to.
  function tellUnreadable(words) {
    const ask = async (path, event) => {
      event.target.disabled = true;
      try {
        await fetchJson(file(path), { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      } catch (error) {
        tellUnreadable(refusal(error));
      }
    };
    say("unreadable", words, viewer.ownerView ? [
      button("Try again", "Open the file, once it is put back", (event) => ask("convert", event)),
      button("Go back to the page", "Show and edit the page again; nothing of the file is removed", (event) => ask("back", event)),
    ] : []);
  }

  const lost = (words) => say("gone", words, [dismiss("gone")]);

  function forget() {
    editor?.close();
    editor = null;
    shown = null;
    view = null;
    offered = null;
    waiting?.();
    for (const kind of Object.keys(said)) if (kind !== "gone") said[kind] = null;
    drawBand();
    comments.forget();
    bar.status("", "");
    bar.hold(null);
    bar.covered(false);
    bar.batch(null);
    $(".layout").classList.remove("native-edit");
  }

  function render() {
    if (isServersCheck) return;
    renderFile();
    review.render();
  }

  function renderFile() {
    const artifact = project.project().artifacts[project.alias()];
    const native = artifact?.native !== undefined;
    const offer = !native && artifact !== undefined && !artifact.received && artifact.layout !== "report";
    $("#native-switch").hidden = !native && !offer;
    // The first Edit is the owner's: share.css hides it from the others (native-editor.css).
    $("#native-switch").classList.toggle("native-offer", offer);
    $("#native-versions-btn").hidden = !native;
    // A deck takes none of the page's comments along: Export PPTX gives the file.
    $("#native-copy-btn").hidden = !native || artifact.received === "pptx";
    if (native && shown === project.alias()) {
      if (editor.format === artifact.received) {
        editor.known(artifact.native.revision, artifact.native.sha256);
        return;
      }
      // A file of the other kind has the name now, and wants the other editor.
      const before = editor;
      before.leave().then((why) => {
        if (editor !== before) return;
        if (why !== null) lost(`${shown} is another file now, and your last changes to the one before are not in it: ${why}`);
        forget();
        render();
      });
      return;
    }
    if (offer && offered === project.alias()) return;
    if (offer && editor !== null && shown === project.alias()) {
      // Gone back to its page, from another tab perhaps: what is typed here goes into the file first.
      const before = editor;
      before.leave().then((why) => {
        if (editor !== before) return;
        if (why !== null) lost(`${shown} went back to its page, and your last changes to the file are not in it: ${why}`);
        forget();
        render();
      });
      return;
    }
    if (editor?.unsaved() && project.project().artifacts[shown]?.native === undefined) {
      lost(`${shown} is not in the project any more. What you typed last may not be in its file`);
    }
    // A page being read stays so when somebody else, or another tab, makes the file.
    const reading = offered === project.alias() && pressed !== offered;
    const asked = pressed === project.alias();
    forget();
    if (offer) {
      offered = project.alias();
      reveal("read");
    }
    if (artifact?.unreadable) tellUnreadable(artifact.unreadable);
    if (!native) return;
    shown = project.alias();
    pressed = null;
    if (asked) localStorage.setItem(chosen(shown), "edit");
    editor = nativeEditor({ alias: shown, format: artifact.received, frame: $("#native-frame"), bar, socket, fetchJson });
    editor.known(artifact.native.revision, artifact.native.sha256);
    tellCopies().catch((error) => console.error(error));
    editor.look().catch((error) => console.error(error));
    const stopped = sessionStorage.getItem(loadingKey(shown)) !== null;
    sessionStorage.removeItem(loadingKey(shown));
    const usual = localStorage.getItem(chosen(shown)) ?? (artifact.native.made ? "read" : "edit");
    show(asked ? "edit" : stopped || reading || navigator.maxTouchPoints > 1 ? "read" : usual)
      .catch((error) => say("notice", refusal(error), [dismiss("notice")]));
    if (stopped) {
      say("shut", "The editor stopped while loading on this device; the file is shown read only. "
        + "Try Edit again, or edit on a computer.");
    }
  }

  // ----- Versions -----

  async function drawVersions() {
    const { current, revisions, room } = await fetchJson(file("revisions"));
    $("#native-versions-room").hidden = room === null;
    $("#native-versions-room").textContent = `The last ${room} or so versions of a file this size are kept, 500 MB in all.`;
    $("#native-versions-list").replaceChildren(...revisions.map((revision) => h("li", {},
      h("span", { class: "native-version",
        text: `${revision.number}. ${made() && revision.by === "import" ? "Made from the page" : BY[revision.by] ?? revision.by}` }),
      h("time", { datetime: revision.at, text: time(revision.at) }),
      revision.number === current ? h("span", { class: "native-version-now", text: "Now" })
        : button("Restore", `Make version ${revision.number} the file as it is now`, async (event) => {
          event.target.disabled = true;
          try {
            await editor.restore(revision.number, revision.sha256);
            $("#native-versions").close();
          } catch (error) {
            $("#native-versions-note").textContent = `Not restored: ${refusal(error)}`;
            event.target.disabled = false;
          }
        }))), ...(made() && viewer.ownerView ? [h("li", {},
      h("span", { class: "native-version", text: "The page the file was made from" }),
      button("Go back", "Show and edit the page again; the file is kept", goBack))] : []));
    await drawCopies();
  }

  async function goBack(event) {
    if (!confirm(`Go back to the page ${shown} was made from? The page is shown and edited again, as it was. The file `
      + "is kept with its versions, and Edit can open it again.")) return;
    const alias = shown;
    event.target.disabled = true;
    try {
      await editor.during("Going back to the page…", () => fetchJson(file("back"), { method: "POST" }));
      localStorage.removeItem(chosen(alias));
      $("#native-versions").close();
    } catch (error) {
      $("#native-versions-note").textContent = `Not gone back: ${refusal(error)}`;
      event.target.disabled = false;
    }
  }

  async function drawCopies() {
    const { copies } = await fetchJson(file("conflicts"));
    $("#native-copies").hidden = copies.length === 0;
    $("#native-copies-list").replaceChildren(...copies.map((copy) => h("li", {},
      h("time", { class: "native-version", datetime: copy.at, text: time(copy.at) }),
      download(copy.name),
      button("Delete", "Delete this copy for good", async () => {
        if (!confirm(`Delete ${copy.name}? What was typed in it may be nowhere else.`)) return;
        try {
          await fetchJson(file(`conflicts/${encodeURIComponent(copy.name)}`), { method: "DELETE" });
          await Promise.all([drawCopies(), tellCopies()]);
        } catch (error) {
          $("#native-versions-note").textContent = `Not deleted: ${refusal(error)}`;
        }
      }))));
  }

  async function settle() {
    if (editor !== null && !(await editor.settle())) throw new Error(`The last changes to ${shown} are not saved`);
  }

  return {
    render,
    opened(comment) {
      if (view !== "edit") return;
      comments.opened(comment).catch((error) => say("comment", `The comment's words could not be shown: ${refusal(error)}`,
        [dismiss("comment")]));
    },
    async mayLeave() {
      if (editor === null) return true;
      const why = await editor.leave();
      return why === null
        || confirm(`Your last changes to ${shown} are not in the file: ${why}. Go on without them?`);
    },
    stay: () => editor?.stay(),
    settle,
    async saved() {
      while (editor !== null) {
        const session = editor;
        const settled = await session.settle();
        if (editor !== session) continue;
        if (settled && !session.unsaved()) return;
        // A key just pressed may be one the editor has not told of; a refused save waits for the reader.
        await new Promise((done) => {
          if (settled) {
            setTimeout(done, 1000);
            return;
          }
          waiting = done;
          session.redraw();
        });
        waiting = null;
      }
    },
    rests: () => editor?.rests() ?? false,
    heard(message) {
      if (editor === null || message.alias !== shown) return;
      if (message.type === "native-page-changed") {
        say("notice", `${message.path} was changed on disk. It is the page this file was made from, so the change is not `
          + "shown here. Versions can go back to that page", [dismiss("notice")]);
        return;
      }
      // Read follows the agent as the page did before there was a file.
      if (message.type === "native-revision" && view === "read" && made()) {
        fetchJson(file("project"), { method: "POST" }).catch((error) => console.error(error));
      }
      if (message.type === "native-conflict") tellCopies().catch((error) => console.error(error));
      else if (message.type !== "native-review") editor.heard(message);
      review.heard(message);
    },
    connected() {
      editor?.connected();
      // What changed while the server could not be heard.
      review.heard({ type: "native-review", alias: shown });
    },
    lost: () => editor?.lost(),
    attach() {
      comments.attach();
      attachCopy({ base: () => project.base(), format: () => project.artifact().received, ready: settle });
      for (const choice of document.querySelectorAll(".native-view")) {
        choice.addEventListener("click", () => choose(choice.dataset.nativeView));
      }
      $("#native-versions-btn").addEventListener("click", () => {
        $("#native-versions-note").textContent = "";
        $("#native-versions").showModal();
        drawVersions().catch((error) => { $("#native-versions-note").textContent = refusal(error); });
      });
      // Another tab of this browser showed the reader a copy.
      window.addEventListener("storage", (event) => {
        if (shown !== null && event.key === seenKey()) tellCopies().catch((error) => console.error(error));
      });
      document.addEventListener("keydown", (event) => {
        if (view === "edit" && !event.target.closest("#source-pane")) editor.keydown(event);
      });
      // In Read the band stands over the page, which starts under it.
      new ResizeObserver(() => pane.style.setProperty("--native-band-height", `${band.offsetHeight}px`)).observe(band);
    },
  };
}
