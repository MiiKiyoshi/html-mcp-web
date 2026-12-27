// The Changes panel of a received Word, Hangul or PowerPoint file, a tab of the sidebar that the Changes button in
// the artifact's bar opens: the file's tracked changes and the agent's proposals, which the owner
// accepts or rejects, and the comments in the file, answered and, in Word, resolved. The editors show
// none of them, so each is listed with its words. It needs no editor, so it works beside Read too.
//
// The list is read from the server for one revision, and what it calls a change (k3, m0) is good for
// that revision alone. Everything here is asked for with that revision and its sha256, after what the
// owner was typing is saved; as that save makes a revision, the server may answer that the list is
// stale. It is then read again and the same change looked for in it by its words, author and date. One
// that cannot be told for sure is not decided. One thing is done at a time.
//
// A PowerPoint file has no tracked changes, and its comments are listed to be read only.
//
// All text of the file (words, names, comments) and all that quotes it is set as text.
//
// createNativeReview takes root, the tab's pane; project; fetchJson; settle(words, work), work done once
// everything typed is saved and with the editor held, words over it, or a throw of why it cannot be
// saved; and view: open(), the panel brought into sight, and away(), another tab shown in its place;
// point(block), a block shown; tell(words or null), what has to be known before typing in the file;
// wrote(), after a revision made here; and notes(notes), those of a batch's notes its reader is told.
// It gives render(), the artifact shown followed, editor(office), whether the file opens in ONLYOFFICE, and
// heard(message), a native-* message of the server's.

import { $, h } from "../shared/dom.js";
import { viewer } from "../shared/share.js";
import { refusedWith } from "./fetch-json.js";

// More changes than this are decided only once the reader has said so again.
const FEW = 3;
// How long after a save of the owner's typing, with none after it, the list is read again: reading it
// starts the editors' host, and typing seldom touches a change.
const TYPED_MS = 5000;
const NOT_TRACKED = "This file asks for tracked changes. What you type here is not tracked.";
const NOT_SHOWN = "Struck-out words are not shown here. Decide a paragraph's changes before typing in it.";
// The changes of a Word file with struck-out words in them, which typing over or deleting around takes along.
const STRIKING = ["delete", "replace", "move"];

const many = (count) => (count === 1 ? "1 change" : `${count.toLocaleString("en")} changes`);

// Word writes the time of its own clock as if it were UTC, so a date is shown as it is written.
function day(date) {
  const at = new Date(date);
  return Number.isNaN(at.getTime()) ? "" : at.toLocaleDateString([], { dateStyle: "medium", timeZone: "UTC" });
}

// What a change or a comment is told by in another reading of the list, where its number may be another's.
const changeKey = ({ kind, author, date, before, after, of, held, id }) =>
  JSON.stringify([kind, author, date, before, after, of ?? null, held ? id : null]);
const commentKey = ({ author, date, text, quote }) => JSON.stringify([author, date, text, quote]);

// *chosen* of the list *before* as they stand in the list *now*, or null when one cannot be told.
function found(chosen, before, now, key) {
  const [was, is] = [before.map(key), now.map(key)];
  if (was.length === is.length && was.every((one, at) => one === is[at])) return chosen.map((one) => now[before.indexOf(one)]);
  const same = chosen.map((one) => (was.filter((other) => other === key(one)).length === 1
    ? now.filter((_, at) => is[at] === key(one)) : []));
  return same.every((ones) => ones.length === 1) ? same.flat() : null;
}

export function createNativeReview({ root, project, fetchJson, settle, view }) {
  const tab = $(`.tab-btn[data-tab="${root.id.slice("tab-".length)}"]`);
  const bar = $("#native-review-btn");
  const notice = h("p", { class: "native-review-notice", hidden: "" });
  const said = h("div", { id: "native-review-said", class: "native-review-said", role: "status" });
  const heading = h("h3");
  const all = [true, false].map((accept) => h("button", { type: "button", "data-acts": "",
    text: accept ? "Accept all" : "Reject all", onclick: () => decideAll(accept) }));
  const changes = h("ul");
  const comments = h("ul");
  const empty = h("p", { class: "native-review-empty" });
  const changesPart = h("section", {}, h("header", {}, heading, ...all), changes);
  const commentsPart = h("section", {}, h("header", {}, h("h3", { text: "Comments in the file" })), comments);
  root.append(notice, said, h("div", { class: "native-review-lists", tabindex: "-1" }, changesPart, commentsPart, empty));

  // The file shown: its artifact, the routes of it, its format, the list as read last and why it could
  // not be read, and the batches made here that Undo takes back.
  let open = null;
  let busy = false;
  let timer = null;

  const post = (at, path, body) => fetchJson(`${at.base}/${path}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

  // ----- The list -----

  // One reading at a time; one asked for meanwhile starts after it. Each is drawn as it comes, so what is
  // pressed is always of at.list.
  function read(at) {
    clearTimeout(timer);
    at.wanted = true;
    at.reading ??= (async () => {
      try {
        while (at.wanted) {
          at.wanted = false;
          try {
            at.list = await fetchJson(`${at.base}/review`);
            at.failed = null;
          } catch (error) {
            at.failed = refusedWith(error).error;
          }
          draw();
        }
      } finally {
        at.reading = null;
      }
    })();
    return at.reading;
  }

  // The rows of *entries* in *list*. A row stays the element it is while its entry is listed, so an
  // answer being written in one keeps its words, its caret and the syllable being composed.
  function rows(list, entries, key, make) {
    const kept = list.rows ?? new Map();
    const next = new Map();
    for (const entry of entries) {
      let name = key(entry);
      while (next.has(name)) name += "+";
      const row = kept.get(name) ?? make();
      next.set(name, row);
      row.entry = entry;
      const look = JSON.stringify([entry, viewer.ownerView]);
      if (row.look !== look) row.draw(entry);
      row.look = look;
    }
    list.rows = next;
    for (const [name, { node }] of kept) if (!next.has(name)) node.remove();
    let at = list.firstChild;
    for (const { node } of next.values()) {
      if (node === at) at = at.nextSibling;
      else list.insertBefore(node, at);
    }
  }

  const act = (text, title, onclick) => h("button", { type: "button", "data-acts": "", text, title, onclick });

  // Who and when, and the number by which the server and the agent name the entry.
  const head = ({ author, date, id }) => h("p", { class: "native-review-head" },
    h("b", { text: author || "No name" }), h("span", { text: day(date) }), id ? h("span", { text: id }) : null);

  function pointing(words, row, place = "block") {
    if (!row.entry[place]) return words;
    words.classList.add("clickable");
    words.tabIndex = 0;
    words.setAttribute("role", "button");
    words.title = place === "to" ? "Show the new place in the file" : "Show it in the file";
    words.addEventListener("click", () => view.point(row.entry[place]));
    words.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.target !== words) return;
      event.preventDefault();
      view.point(row.entry[place]);
    });
    return words;
  }

  function wordsOf({ kind, before, after, text, of }) {
    const [old, fresh] = text === undefined ? [before, after] : kind === "delete" ? [text, ""] : ["", text];
    if (kind === "move") {
      return [fresh && !old ? "Moved to here: " : "Moved from here: ", h("span", { text: old || fresh || "an empty line" })];
    }
    if (kind === "format") return ["Look changed: ", h("span", { text: after || before || text || "an empty line" })];
    if (of) {
      const what = of === "table" ? "A table" : of === "row" ? "A table row" : `${of[0].toUpperCase()}${of.slice(1)} of a table`;
      return [`${what}: `, old ? h("del", { text: old }) : h("ins", { text: fresh })];
    }
    if (!old && !fresh) return [kind === "delete" ? h("del", { text: "an empty line" }) : h("ins", { text: "an empty line" })];
    return [old ? h("del", { text: old }) : null, old && fresh ? " " : null, fresh ? h("ins", { text: fresh }) : null];
  }

  // Why a change has no button to accept it, or where a proposal stands; null for the usual one.
  function noteOf(change) {
    const program = open.format === "docx" ? "Word" : "Hangul";
    if (change.held) {
      return change.decidable ? "Proposed, not in the file yet."
        : `Proposed, not in the file. It can only be rejected, as ${change.why}.`;
    }
    return change.decidable ? null : `This one can be decided only in ${program}${change.why ? `, as ${change.why}` : ""}.`;
  }

  function changeRow() {
    const node = h("li", { class: "native-change" });
    const row = { node, draw(change) {
      const note = noteOf(change);
      const choices = [change.decidable, change.decidable || change.held].map((can, at) => (can && viewer.ownerView
        ? act(...(at === 0 ? ["Accept", "Make this change part of the text"] : ["Reject", "Leave the text without this change"]),
          () => decide([row.entry], at === 0)) : null));
      node.replaceChildren(head(change), pointing(h("p", { class: "native-change-words" }, ...wordsOf(change)), row),
        ...(change.to ? [pointing(h("p", { class: "native-change-words", text: "Moved to here" }), row, "to")] : []),
        ...(note === null ? [] : [h("p", { class: "native-review-note", text: note })]),
        ...(choices.some(Boolean) ? [h("div", { class: "native-review-acts" }, ...choices)] : []));
    } };
    return row;
  }

  // The words a comment is on; in a deck after their slide, which a comment may be on as a whole.
  function quoted({ block, quote }) {
    const slide = open.format === "pptx" && /^s(\d+)/.exec(block)?.[1];
    return slide ? `Slide ${slide}${quote ? `: ${quote}` : ""}` : quote;
  }

  function commentRow() {
    const node = h("li", { class: "native-file-comment" });
    const thread = h("div");
    const form = h("form", { hidden: "" });
    const row = { node, draw(comment) {
      node.classList.toggle("resolved", comment.resolved);
      const said = (entry) => h("div", { class: "native-said" }, head(entry), h("p", { text: entry.text }));
      thread.replaceChildren(
        ...(quoted(comment) ? [pointing(h("blockquote", { text: quoted(comment) }), row)] : []),
        said(comment), ...comment.replies.map(said),
        open.format === "pptx" ? "" : h("div", { class: "native-review-acts" },
          h("button", { type: "button", text: "Reply", title: "Answer in the file", onclick: () => write(row, form) }),
          open.format !== "docx" ? null : act(comment.resolved ? "Reopen" : "Resolve",
            comment.resolved ? "Mark the comment as open again" : "Mark the comment as done",
            () => inFile([row.entry], ([one]) => ({ op: "resolve_in_file", comment: one.id, resolved: !comment.resolved }),
              comment.resolved ? "Reopening…" : "Resolving…", comment.resolved ? "Reopened." : "Resolved."))));
    } };
    node.append(thread, form);
    return row;
  }

  // The answer's box. The file takes an answer of one line, so Enter sends it.
  function write(row, form) {
    if (!form.hidden) {
      form.querySelector("textarea").focus();
      return;
    }
    const box = h("textarea", { rows: "2", "aria-label": "Your answer", placeholder: "Answer in the file" });
    const close = () => {
      form.hidden = true;
      form.replaceChildren();
    };
    const send = async () => {
      const text = box.value.split(/\s+/).filter(Boolean).join(" ");
      if (!text || busy) return;
      box.readOnly = true;
      const sent = await inFile([row.entry], ([one]) => ({ op: "reply_in_file", comment: one.id, text }), "Writing your answer…", "Answered.");
      box.readOnly = false;
      if (sent) close();
    };
    box.addEventListener("keydown", (event) => {
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === "Enter") {
        event.preventDefault();
        send();
      } else if (event.key === "Escape") {
        event.stopPropagation();
        close();
      }
    });
    form.onsubmit = (event) => {
      event.preventDefault();
      send();
    };
    form.replaceChildren(box, h("div", { class: "native-review-acts" }, act("Send", "Write the answer into the file (Enter)", send),
      h("button", { type: "button", text: "Cancel", onclick: close })));
    form.hidden = false;
    box.focus();
  }

  let office = null; // whether the file is in ONLYOFFICE; null until that is known

  function draw() {
    if (open === null) return;
    const { list, failed, format } = open;
    const listed = list?.changes ?? [];
    const marks = (list?.unnamed ?? []).map((mark) => ({ ...mark, decidable: false, block: null }));
    const total = listed.length + marks.length;
    const asked = (list?.comments ?? []).filter(({ resolved }) => !resolved).length;
    const struck = listed.some(({ held, kind }) => !held && (format === "hwpx" || STRIKING.includes(kind)));
    // ONLYOFFICE tracks what is typed, and shows the words struck out.
    const words = office !== false ? null : [...(list?.tracking ? [NOT_TRACKED] : []), ...(struck ? [NOT_SHOWN] : [])].join(" ") || null;

    const count = total || asked;
    bar.hidden = count === 0 && failed === null;
    const what = total > 0 || count === 0 ? "Changes" : "File comments";
    bar.replaceChildren(h("span", { class: "native-review-what", text: what }),
      // A phone's bar has room for no more; the tab and the list's heading say the number.
      h("span", { class: "tab-count", text: failed !== null ? "?" : count > 99 ? "99+" : String(count) }));
    bar.setAttribute("aria-label", `${what}: ${failed === null ? count : "not read"}`);
    $("#changes-tab-count").textContent = String(count);
    $("#changes-tab-count").classList.toggle("hidden", count === 0);
    // The tab stays while it is open and while something done here can be undone.
    tab.hidden = bar.hidden && !list?.comments.length && open.done.length === 0 && !root.classList.contains("active");

    notice.textContent = words ?? "";
    notice.hidden = words === null;
    view.tell(words);
    heading.textContent = `Tracked changes${total > 0 ? ` (${total.toLocaleString("en")})` : ""}`;
    changesPart.hidden = total === 0;
    commentsPart.hidden = !list?.comments.length;
    const instead = failed !== null ? `The file's changes could not be read: ${failed} `
      : list === null ? "Reading the file's changes…"
        : total === 0 && commentsPart.hidden ? "This file has no tracked changes or comments." : "";
    empty.hidden = instead === "";
    empty.replaceChildren(instead, ...(failed === null ? [] : [act("Try again", "Read the file's changes again", () => read(open))]));
    for (const one of all) one.hidden = !viewer.ownerView || !listed.some(({ decidable }) => decidable);
    rows(changes, [...listed, ...marks], changeKey, changeRow);
    rows(comments, list?.comments ?? [], commentKey, commentRow);
    rest();
  }

  // Nothing else can be asked for while something is on its way.
  function rest() {
    root.classList.toggle("busy", busy);
    for (const button of root.querySelectorAll("[data-acts]")) button.disabled = busy;
  }

  // ----- What is done -----

  function say(words, { state = "", notes = [], actions = [] } = {}) {
    said.dataset.state = state;
    said.replaceChildren(h("p", { text: [words, ...notes].join(" ") }), ...actions);
  }

  // *work* done with *words* and the seconds it has taken shown; whether it was. What it says at its end,
  // or why it failed, stands in their place.
  async function during(words, at, work) {
    if (busy) return false;
    busy = true;
    const started = Date.now();
    const seconds = h("span", { "aria-hidden": "true" });
    say(words, { state: "working", actions: [seconds] });
    const clock = setInterval(() => { seconds.textContent = `${Math.round((Date.now() - started) / 1000)} s`; }, 1000);
    // The keys go on from the row that takes the place of the one decided.
    const row = document.activeElement?.closest("li");
    const place = row && root.contains(row) ? [row.parentElement, [...row.parentElement.children].indexOf(row)] : null;
    rest();
    let end = null;
    try {
      end = await work();
    } catch (error) {
      end = () => say(refusedWith(error).error, { state: "failed" });
    }
    clearInterval(clock);
    busy = false;
    if (at !== open) {
      rest();
      return end.ok ?? false;
    }
    end();
    draw();
    if (place !== null && (document.activeElement === document.body || document.activeElement.id === "native-frame")) {
      (place[0].children[Math.min(place[1], place[0].children.length - 1)]?.querySelector("button") ?? root.lastElementChild).focus();
    }
    return end.ok ?? false;
  }

  // The answer to ask(list, entries) for *chosen* of the *part* of *list*, the one shown when they were
  // pressed: their numbers are good with its revision alone. It is asked again with the list as it is now
  // when the file has moved on since.
  async function asking(at, list, part, chosen, key, ask) {
    let entries = chosen;
    for (let tries = 0; ; tries += 1) {
      try {
        return { answer: await ask(list, entries), list, entries };
      } catch (error) {
        const refused = refusedWith(error);
        if (refused.stale === undefined || tries === 3) throw Object.assign(error, { ...refused, list, entries });
      }
      await read(at);
      if (at.failed !== null) throw new Error(at.failed);
      entries = found(entries, list[part], at.list[part], key);
      if (entries === null) throw new Error("The file has changed since this list was read. Nothing was done; look at the list as it is now.");
      ({ list } = at);
    }
  }

  // Everything typed saved, *work* done on the file, and the list read as it is then.
  async function written(at, words, work) {
    const answer = await settle(words, work);
    if (at === open) view.wrote();
    await read(at);
    return answer;
  }

  // What was done, with its Undo, which reaches back over all that was done here.
  function did(at, words, notes = []) {
    const last = at.done.at(-1);
    say(words, { notes, actions: last === undefined ? [] : [
      act(last.words === words ? "Undo" : "Undo the one before", `Take back: ${last.words}`, () => undo(at))] });
  }

  const ended = (tell) => Object.assign(tell, { ok: true });

  function decide(chosen, accept, all = false) {
    const at = open;
    const { list: pressed } = at;
    const [doing, does, done] = accept ? ["Accepting", "Accept", "Accepted"] : ["Rejecting", "Reject", "Rejected"];
    return during(`${doing} ${many(chosen.length)}…`, at, async () => {
      try {
        const { answer, entries } = await written(at, `${doing} ${many(chosen.length)}…`, () => asking(at, pressed, "changes", chosen, changeKey,
          (list, some) => post(at, "review/decide", { revision: list.revision, sha256: list.sha256, accept,
            // By "all" the server also refuses a Word file that is left with a mark the list misses. A
            // proposal held beside a Hangul file may have come since this list, so those go by name.
            ids: at.format === "docx" && some.length === list.changes.length && !list.unnamed.length ? "all" : some.map(({ id }) => id) })));
        const stay = all ? at.list.changes.filter(({ decidable, held }) => !decidable && !(held && !accept)).length + at.list.unnamed.length : 0;
        const words = `${done} ${many(entries.length)}.${stay > 0 ? ` ${stay} stayed, which cannot be ${done.toLowerCase()} here.` : ""}`;
        const held = accept && entries.some((one) => one.held);
        if (answer.batch) at.done.push({ batch: answer.batch, words, held });
        return ended(() => did(at, words, view.notes(answer.notes)));
      } catch (error) {
        const mates = error.list?.changes.filter(({ id }) => error.together?.includes(id)) ?? [];
        if (mates.length === 0) return () => say(refusedWith(error).error, { state: "failed" });
        const both = [...error.entries, ...mates];
        return () => say(`Nothing was decided, as this goes together with ${mates.map(named).join("; ")}.`, { state: "failed",
          // The list may have been read again by then: the changes named are those of this one.
          actions: [act(`${does} the ${both.length} together`, "Decide them at once", () => {
            const now = found(both, error.list.changes, at.list.changes, changeKey);
            if (now === null) say("The file has changed since. Nothing was decided; look at the list as it is now.", { state: "failed" });
            else decide(now, accept);
          })] });
      }
    });
  }

  function named({ kind, before, after, author, of }) {
    const short = (words) => `“${words.length > 60 ? `${words.slice(0, 60)}…` : words}”`;
    const what = { insert: "the insertion", delete: "the deletion", replace: "the replacement", move: "the move" }[kind] ?? "the change of look";
    return `${what} of ${of ? `the ${of} ` : ""}${short(before || after)}${kind === "replace" ? ` by ${short(after)}` : ""}${author ? ` (${author})` : ""}`;
  }

  function decideAll(accept) {
    const listed = open.list.changes;
    // A proposal whose paragraph has changed can still be rejected.
    const can = listed.filter(({ decidable, held }) => decidable || (held && !accept));
    const total = listed.length + open.list.unnamed.length;
    const left = total - can.length;
    const does = accept ? "Accept" : "Reject";
    if ((can.length > FEW || left > 0) && !confirm(left > 0
      ? `${left} of the ${total} changes cannot be ${accept ? "accepted" : "rejected"} here and will stay. ${does} the other ${can.length}?`
      : `${does} all ${many(can.length)}?`)) return;
    decide(can, accept, true);
  }

  function inFile(chosen, op, doing, done) {
    const at = open;
    const { list: pressed } = at;
    return during(doing, at, async () => {
      const { answer } = await written(at, doing, () => asking(at, pressed, "comments", chosen, commentKey,
        (list, some) => post(at, "edit", { revision: list.revision, sha256: list.sha256, by: "owner", ops: [op(some)] })));
      if (answer.batch) at.done.push({ batch: answer.batch, words: done });
      return ended(() => did(at, done, view.notes(answer.notes)));
    });
  }

  function undo(at) {
    const last = at.done.at(-1);
    during("Undoing…", at, async () => {
      await written(at, "Undoing…", () => post(at, "undo", { batch: last.batch }));
      at.done.pop();
      return ended(() => did(at, last.held ? "Taken back. The proposal itself is not put back." : "Taken back."));
    });
  }

  bar.addEventListener("click", () => view.open());

  return {
    render() {
      const alias = project.alias();
      const artifact = project.project().artifacts[alias];
      const format = artifact?.native === undefined ? null : artifact.received;
      if (open?.alias === (format === null ? undefined : alias) && open?.format === (format ?? undefined)) return;
      clearTimeout(timer);
      open = format === null ? null
        : { alias, format, base: `${project.base()}/native`, list: null, failed: null, done: [], typed: null, wanted: false, reading: null };
      said.replaceChildren();
      for (const list of [changes, comments]) {
        list.replaceChildren();
        list.rows = undefined;
      }
      office = null;
      view.tell(null);
      bar.hidden = true;
      if (open === null) {
        if (root.classList.contains("active")) view.away();
        tab.hidden = true;
        return;
      }
      draw();
      read(open);
    },
    editor(on) {
      if (office === on) return;
      office = on;
      draw();
    },
    heard(message) {
      if (open === null || message.alias !== open.alias) return;
      if (message.type === "native-revision") {
        open.typed = message.by === "owner" && !message.batch?.startsWith("review-") ? message.revision : null;
      } else if (message.type === "native-review") {
        const typed = open.typed === message.revision;
        open.typed = null;
        clearTimeout(timer);
        if (typed) timer = setTimeout(read, TYPED_MS, open);
        else read(open);
      }
    },
  };
}
