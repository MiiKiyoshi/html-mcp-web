// The Edit | Read switch of a received Word or Hangul file, and what the page shows around its
// editor (native-editor.js): the save's state in the artifact's bar, a band over the file for what
// is not saved and what else the reader has to know, a cover while the frame is held, and a bar
// under the editor after an agent's batch, with its Undo. The ⋯ menu lists the file's versions.
// Edit is the file in its editor; Read is the page made from it, read only. A file opens in Edit,
// or as the reader last chose for it. Every message is shown as text: a refusal quotes the file.
//
// createNativeView takes project; the socket (open(), send(message)); prefix, what the browser
// keeps the choice under; and anchors and commentOn(anchor), for the comments on the editor's words
// (native-comments.js). It gives render(), the artifact shown followed; opened(comment), a comment
// opened in the list, shown in the editor while Edit shows; mayLeave(), what is typed saved before
// another artifact is shown, answering whether the page may go, and stay(), when it does not go
// after all; settle(), the same before an export; heard(message), a message of the server's;
// connected() and lost(), the socket's; and attach().

import { $, h } from "../shared/dom.js";
import { fetchJson } from "./fetch-json.js";
import { nativeComments } from "./native-comments.js";
import { nativeEditor } from "./native-editor.js";

const BY = { owner: "You", agent: "Agent", disk: "Changed on disk", import: "As received",
  restore: "Restored", undo: "Agent's edit undone" };

const button = (text, title, onclick) => h("button", { type: "button", text, title, onclick });

// The note every batch has, of which of the file's parts it wrote; the reader is told the others.
const ROUTINE = ", every other part kept as received";

// What an agent's batch changed, by the blocks it names: b12 a paragraph, t3 or t3.r2.c1 a table.
function changedWords(blocks) {
  const tables = new Set(blocks.filter((block) => block.startsWith("t")).map((block) => block.split(".")[0])).size;
  const paragraphs = blocks.filter((block) => !block.startsWith("t")).length;
  const count = (number, word) => (number === 0 ? [] : [`${number} ${word}${number === 1 ? "" : "s"}`]);
  const parts = [...count(paragraphs, "paragraph"), ...count(tables, "table")];
  return `The agent changed ${parts.join(" and ") || "the file"}.`;
}

export function createNativeView({ project, socket, prefix, anchors, commentOn }) {
  // The artifact whose file is open, its editor, and the view shown of it.
  let shown = null;
  let editor = null;
  let view = null;
  const pane = $("#artifact-pane");
  const band = $("#native-band");
  // What the band says, by its kind; the first of these that is set shows.
  const said = { problem: null, conflict: null, notice: null, comment: null, shut: null };

  const file = (path) => `${project.base()}/native/${path}`;
  const chosen = (alias) => `${prefix}NativeView:${alias}`;

  function drawBand() {
    const line = said.problem ?? said.conflict ?? said.notice ?? said.comment ?? said.shut;
    band.hidden = line === null;
    pane.classList.toggle("has-native-band", line !== null);
    if (line !== null) band.replaceChildren(h("p", { text: line.words }), ...line.actions);
  }

  function say(kind, words, actions = []) {
    said[kind] = words === null ? null : { words, actions };
    drawBand();
  }

  const dismiss = (kind) => button("Dismiss", "Close this message", () => say(kind, null));
  const download = (name) => h("a", { class: "download-btn", href: file(`conflicts/${encodeURIComponent(name)}`),
    download: name, text: "Download", title: "Download your version of the file" });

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
    problem(message) {
      if (message === null) {
        if (said.problem !== null) say("problem", null);
        return;
      }
      const words = `Not saved: ${message}`;
      if (said.problem?.words === words) return;
      say("problem", words, [
        button("Undo last change", "Undo the last change in the editor and save", () => editor.undoLast()),
        button("Reload file", "Open the file as it is, without what is not saved", () => editor.reload()),
      ]);
    },
    conflict: (name, why) => say("conflict", `Not saved: ${why}. Your version is kept`,
      [download(name), dismiss("conflict")]),
    notice: (words, name) => say("notice", words, [...(name === null ? [] : [download(name)]), dismiss("notice")]),
    batch(message) {
      const line = $("#native-batch");
      line.hidden = message === null;
      if (message === null) return;
      const words = h("p", { role: "status", text: [changedWords(message.blocks),
        ...(message.notes ?? []).filter((note) => !note.endsWith(ROUTINE))].join(" ") });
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

  // What the server refused in its own words, out of its JSON answer.
  function refusal(error) {
    try { return JSON.parse(error.message).error ?? error.message; } catch { return error.message; }
  }

  function reveal(wanted) {
    view = wanted;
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
  }

  const choose = (wanted) => {
    if (wanted === view) return;
    localStorage.setItem(chosen(shown), wanted);
    show(wanted).catch((error) => say("notice", refusal(error), [dismiss("notice")]));
  };

  function forget() {
    editor?.close();
    editor = null;
    shown = null;
    view = null;
    for (const kind of Object.keys(said)) said[kind] = null;
    drawBand();
    comments.forget();
    bar.status("", "");
    bar.hold(null);
    bar.batch(null);
    $(".layout").classList.remove("native-edit");
  }

  function render() {
    const artifact = project.project().artifacts[project.alias()];
    const native = artifact?.native !== undefined;
    $("#native-switch").hidden = !native;
    $("#native-versions-btn").hidden = !native;
    if (native && shown === project.alias()) {
      if (editor.format === artifact.received) {
        editor.known(artifact.native.revision, artifact.native.sha256);
        return;
      }
      // A file of the other kind has the name now, and wants the other editor.
      const before = editor;
      before.leave().then(() => {
        if (editor !== before) return;
        forget();
        render();
      });
      return;
    }
    forget();
    if (!native) return;
    shown = project.alias();
    editor = nativeEditor({ alias: shown, format: artifact.received, frame: $("#native-frame"), bar, socket, fetchJson });
    editor.known(artifact.native.revision, artifact.native.sha256);
    show(localStorage.getItem(chosen(shown)) ?? "edit")
      .catch((error) => say("notice", refusal(error), [dismiss("notice")]));
  }

  // ----- Versions -----

  async function drawVersions() {
    const { current, revisions } = await fetchJson(file("revisions"));
    $("#native-versions-list").replaceChildren(...revisions.map((revision) => h("li", {},
      h("span", { class: "native-version", text: `${revision.number}. ${BY[revision.by] ?? revision.by}` }),
      h("time", { datetime: revision.at, text: new Date(revision.at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) }),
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
        }))));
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
    async settle() {
      if (editor !== null && !(await editor.settle())) throw new Error(`The last changes to ${shown} are not saved`);
    },
    heard(message) {
      if (editor !== null && message.alias === shown) editor.heard(message);
    },
    connected: () => editor?.connected(),
    lost: () => editor?.lost(),
    attach() {
      comments.attach();
      for (const choice of document.querySelectorAll(".native-view")) {
        choice.addEventListener("click", () => choose(choice.dataset.nativeView));
      }
      $("#native-versions-btn").addEventListener("click", () => {
        $("#native-versions-note").textContent = "";
        $("#native-versions").showModal();
        drawVersions().catch((error) => { $("#native-versions-note").textContent = refusal(error); });
      });
      document.addEventListener("keydown", (event) => {
        if (view === "edit" && !event.target.closest("#source-pane")) editor.keydown(event);
      });
      // In Read the band stands over the page, which starts under it.
      new ResizeObserver(() => pane.style.setProperty("--native-band-height", `${band.offsetHeight}px`)).observe(band);
    },
  };
}
