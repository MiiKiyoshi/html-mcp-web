// The first Edit of a deck or document made of the page's own HTML: what it means is said once, and a
// document's reader picks Word or Hangul. Only then is the file made from the page, which takes as long
// as an export, and the editor opened. Nothing is written, and no editor asked for, before that.
//
// firstEdit takes base(), the artifact's address; saveSource(), what is typed in the Source saved, which
// comes first; and making(alias), told the artifact right before its file is made, and null when it was
// not. It gives ask(alias, layout).

import { $, h } from "../shared/dom.js";
import { fetchJson, refusedWith } from "./fetch-json.js";

const NAMES = { pptx: "PowerPoint", docx: "Word", hwpx: "Hangul" };

export function firstEdit({ base, saveSource, making }) {
  const dialog = $("#native-first");
  const note = $("#native-first-note");
  let busy = false;
  dialog.addEventListener("cancel", (event) => { if (busy) event.preventDefault(); });

  function fill(title, words, choices, close = "Cancel") {
    $("#native-first-title").textContent = title;
    $("#native-first-words").replaceChildren(...words.map((text) => h("p", { text })));
    note.textContent = "";
    $("#native-first-actions").replaceChildren(h("button", { value: "close", text: close }), ...choices);
  }

  async function make(alias, address, format, again) {
    const buttons = $("#native-first-actions").querySelectorAll("button");
    busy = true;
    for (const one of buttons) one.disabled = true;
    note.dataset.state = "busy";
    note.textContent = again ? "Opening the file…" : "Making the file from the page. A long deck takes a minute…";
    try {
      await saveSource();
      making(alias);
      await fetchJson(`${address}/native/convert`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ format, again }),
      });
      dialog.close();
    } catch (error) {
      making(null);
      note.dataset.state = "";
      note.textContent = `Not done: ${refusedWith(error).error}`;
    } finally {
      busy = false;
      for (const one of buttons) one.disabled = false;
    }
  }

  return async function ask(alias, layout) {
    const address = base();
    const what = layout === "slides" ? "deck" : "document";
    fill(`Edit this ${what} as a file?`, [], []);
    dialog.showModal();
    let told;
    try {
      told = await fetchJson(`${address}/native/made`);
    } catch (error) {
      note.textContent = refusedWith(error).error;
      return;
    }
    if (told.editors === null) {
      fill(`This ${what} cannot be edited here`, [`${told.reason}.`], [], "Close");
      return;
    }
    const { formats, kept, aside } = told;
    const choice = (text, format, again) => h("button", {
      type: "button", text, class: "native-first-choice", onclick: () => make(alias, address, format, again),
    });
    fill(
      `Edit this ${what} as a ${formats.map((format) => NAMES[format]).join(" or ")} file?`,
      ["From now on you and the agent edit the file. The HTML it is made from is kept and no longer followed; Versions "
        + "can go back to it.",
      ...(kept.length === 0 ? [] : [`The ${kept.map((format) => NAMES[format]).join(" and the ")} file from before is `
        + "kept. Open it as it was left, or make it again from the page as a new version."]),
      ...Object.entries(aside).map(([format, folders]) => `The ${NAMES[format]} file from before cannot be opened. When a `
        + `new one is made, what is left of it is moved to ${folders.join(" and ")}.`)],
      [...kept.map((format) => choice(`Open the kept ${NAMES[format]} file`, format, true)),
        ...formats.map((format) => choice(kept.length > 0 ? `${NAMES[format]} from the page`
          : formats.length > 1 ? NAMES[format] : "Edit", format, false))],
    );
  };
}
