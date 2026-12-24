// The artifact tabs, first in the top bar after the folder button: one for each artifact the
// project names, each with a small mark of its kind (document, slides or paper), the one shown
// marked and a click showing another. The browser's tab says which artifact is shown, and the
// ⋯ menu offers the exports of its kind.
//
// The tabs are a row that scrolls sideways when they outnumber it and shows no scrollbar: an
// edge with tabs past it fades out, and a button after the row, "N more", lists every artifact,
// with a search field once there are more than ten. On a phone the row gives way to one button
// naming the artifact shown, which opens the same list. A project of one artifact shows no row.
// The row turns to a tab when it is opened and when the row's width changes, a wheel over the
// row turns it, and it stays where a reader turned it while the page only draws the tabs again.
//
// createArtifactTabs takes project (project(), alias(), artifact()) and select(alias), which shows
// another artifact. It gives render().

import { $, h, clear } from "../shared/dom.js";
import { displayPath } from "./path-display.mjs";
import { homePath } from "./project.js";

// What a person reads for each layout. The layout `report` is a two-column paper.
export const KINDS = {
  document: { name: "Document", says: "A4, one column, exports Word, Hangul and PDF" },
  slides: { name: "Slides", says: "16:9, exports PowerPoint" },
  report: { name: "Paper", says: "A4, two columns like a journal, exports PDF" },
};
export const kindOf = (layout) => KINDS[layout] ?? { name: layout, says: "" };
const kindKey = (layout) => (layout === "report" ? "paper" : layout);

// More artifacts than this, and the list opens with a search field.
const SEARCH_FROM = 11;

export function createArtifactTabs({ project, select }) {
  const tabs = $("#artifact-tabs");
  const tabSwitch = $("#artifact-switch");
  const more = $("#artifact-more-btn");
  const current = $("#artifact-current-btn");
  const list = $("#artifact-list");
  const items = $("#artifact-list-items");
  const search = $("#artifact-search");
  // The artifact whose tab the row was last turned to.
  let turnedTo = null;

  const choose = (alias) => select(alias).catch((error) => alert(error.message));

  // The open tab in the row, from its start when it is wider than the row. The row's own scroll
  // is set rather than scrollIntoView, which also scrolls the page.
  function showOpen() {
    const active = tabs.querySelector(".artifact-tab.active");
    if (active === null) return;
    const left = active.offsetLeft - tabs.offsetLeft;
    if (left < tabs.scrollLeft || active.offsetWidth > tabs.clientWidth) tabs.scrollLeft = left;
    else if (left + active.offsetWidth > tabs.scrollLeft + tabs.clientWidth) {
      tabs.scrollLeft = left + active.offsetWidth - tabs.clientWidth;
    }
  }

  // The edges the row is cut at fade out, and "N more" counts the tabs not wholly in view. The
  // button's own room is counted as the row's, so the row does not take it back and forth.
  function markCuts() {
    const room = tabs.clientWidth + (more.hidden ? 0 : more.offsetWidth);
    const overflowing = tabs.scrollWidth > room + 1;
    tabs.classList.toggle("cut-start", tabs.scrollLeft > 1);
    tabs.classList.toggle("cut-end", tabs.scrollLeft + tabs.clientWidth < tabs.scrollWidth - 1);
    const row = tabs.getBoundingClientRect();
    const out = Array.from(tabs.children).filter((tab) => {
      const box = tab.getBoundingClientRect();
      return box.left < row.left - 1 || box.right > row.right + 1;
    }).length;
    const hide = !overflowing && out === 0;
    if (more.hidden !== hide) more.hidden = hide;
    const label = `${out} more`;
    if (!hide && more.textContent !== label) more.textContent = label;
    more.setAttribute("aria-label", `${out} more artifacts: list every artifact`);
  }

  // The row narrows and widens with the window. The cuts are marked at the next frame: "N more"
  // coming or going changes the row's width again, which an observer must not do as it is told.
  let marking = null;
  const markSoon = () => {
    if (marking === null) marking = requestAnimationFrame(() => {
      marking = null;
      markCuts();
    });
  };
  new ResizeObserver(() => {
    showOpen();
    markSoon();
  }).observe(tabs);
  tabs.addEventListener("scroll", markCuts, { passive: true });
  // A wheel that goes up and down turns the row sideways. One that goes sideways, as two fingers
  // on a trackpad or a wheel with Shift held, turns it already, and one with Ctrl or Cmd held, as
  // a trackpad's pinch is, zooms the artifact (zoom.js).
  tabs.addEventListener("wheel", (event) => {
    if (event.deltaX !== 0 || event.shiftKey || event.ctrlKey || event.metaKey) return;
    if (tabs.scrollWidth <= tabs.clientWidth) return;
    tabs.scrollLeft += event.deltaMode === WheelEvent.DOM_DELTA_LINE ? event.deltaY * 16 : event.deltaY;
    event.preventDefault();
  }, { passive: false });

  function titleOf(alias) {
    const artifact = project.project().artifacts[alias];
    const kind = kindOf(artifact.layout);
    return `${alias}\n${kind.name}: ${kind.says}\n${displayPath(artifact.main_file, homePath())}`;
  }

  // The list of every artifact, which "N more" and a phone's button open. Typing in its search
  // field keeps the artifacts whose name holds the words.
  function drawList() {
    const artifacts = project.project().artifacts;
    const words = search.hidden ? "" : search.value.trim().toLowerCase();
    clear(items);
    for (const alias of Object.keys(artifacts)) {
      if (words && !alias.toLowerCase().includes(words)) continue;
      const layout = artifacts[alias].layout;
      const shown = alias === project.alias();
      items.appendChild(h("button", {
        type: "button",
        class: `artifact-item${shown ? " active" : ""}`,
        title: titleOf(alias),
        data: { alias, kind: kindKey(layout) },
        "aria-current": shown ? "true" : null,
        onclick: () => {
          closeList(true);
          choose(alias);
        },
      }, h("span", { class: "artifact-item-name", text: alias, dir: "auto" }),
      h("span", { class: "artifact-item-kind", text: kindOf(layout).name })));
    }
    if (items.children.length === 0) items.appendChild(h("p", { class: "artifact-none", text: "No artifact by that name" }));
  }

  // The button that opened the list, which takes the focus back when a choice closes it.
  let opener = null;

  function openList(from) {
    opener = from;
    search.hidden = Object.keys(project.project().artifacts).length < SEARCH_FROM;
    search.value = "";
    drawList();
    list.hidden = false;
    from.setAttribute("aria-expanded", "true");
    (search.hidden ? items.querySelector(".artifact-item.active") ?? items.firstElementChild : search)?.focus();
  }

  // focus: whether the focus, inside the list, goes back to the button that opened it.
  function closeList(focus = false) {
    if (list.hidden) return;
    const inside = list.contains(document.activeElement);
    list.hidden = true;
    more.setAttribute("aria-expanded", "false");
    current.setAttribute("aria-expanded", "false");
    if ((focus || inside) && opener !== null && opener.offsetWidth > 0) opener.focus();
  }

  for (const button of [more, current]) {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      if (list.hidden) openList(button);
      else closeList();
    });
  }
  search.addEventListener("input", drawList);
  // Enter that ends a word being composed, as Hangul is, finishes the word and picks nothing.
  search.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229) {
      // The choice gives the focus back to the button that opened the list, within this key's
      // press, and the browser then gave that button the key's activation: the list opened again.
      event.preventDefault();
      items.querySelector(".artifact-item")?.click();
    }
  });
  list.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    event.stopPropagation();
    closeList(true);
  });
  document.addEventListener("click", (event) => {
    if (!event.target.closest("#artifact-list")) closeList();
  });
  // A tap on the artifact, which is in a frame of its own, reaches this document only as the
  // window losing the focus.
  window.addEventListener("blur", () => closeList());

  function renderTabs() {
    // The buttons are made again only when the project names other artifacts. A press is a
    // click only when it starts and ends on one button, and the server's state redraws the bar
    // at any moment, as between the two halves of a reader's press.
    const artifacts = project.project().artifacts;
    const aliases = Object.keys(artifacts);
    if (Array.from(tabs.children, (tab) => tab.dataset.alias).join("\n") !== aliases.join("\n")) {
      clear(tabs);
      turnedTo = null;
      for (const alias of aliases) {
        tabs.appendChild(h("button", {
          type: "button",
          class: "artifact-tab",
          text: alias,
          dir: "auto",
          data: { alias },
          onclick: () => choose(alias),
        }));
      }
    }
    const shown = project.alias();
    for (const tab of tabs.children) {
      const alias = tab.dataset.alias;
      const kind = kindKey(artifacts[alias].layout);
      if (tab.dataset.kind !== kind) tab.dataset.kind = kind;
      const title = titleOf(alias);
      if (tab.title !== title) tab.title = title;
      tab.classList.toggle("active", alias === shown);
      if (alias === shown) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    }
    // One artifact needs no row: the page shows it alone.
    tabSwitch.classList.toggle("single", aliases.length < 2);
    current.dataset.kind = kindKey(artifacts[shown].layout);
    current.title = titleOf(shown);
    $("#artifact-current-name").textContent = shown;
    current.setAttribute("aria-label", `Artifact ${shown}: list every artifact`);
    if (!list.hidden) drawList();
    if (turnedTo !== shown) {
      turnedTo = shown;
      showOpen();
    }
    markCuts();
  }

  function renderNames() {
    const artifact = project.artifact();
    // The browser's tab names the artifact shown, so several open at once stay apart in the
    // browser's tab strip.
    document.title = project.alias();
    // An imported document exports only to the format it was received in.
    const received = artifact.received ?? null;
    $("#download-pptx-btn").hidden = artifact.layout !== "slides" && received !== "pptx";
    $("#download-docx-btn").hidden = artifact.layout !== "document" || ![null, "docx"].includes(received);
    $("#download-hwpx-btn").hidden = artifact.layout !== "document" || ![null, "hwpx"].includes(received);
  }

  return {
    render() {
      renderTabs();
      renderNames();
    },
  };
}
