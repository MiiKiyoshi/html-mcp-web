// The artifact tabs of the top bar, one for each artifact the project names, with the one shown
// marked and a click showing another, and what the bar and the browser's tab say of the artifact
// shown: its main file's name, with the path as its title, and Export PPTX for a deck alone.
//
// The tabs are a row that scrolls sideways when they outnumber it and shows no scrollbar. The row
// turns to a tab when it is opened and when the row's width changes, a wheel over the row turns
// it, and it stays where a reader turned it while the page only draws the tabs again.
//
// createArtifactTabs takes project (project(), alias(), artifact()) and select(alias), which shows
// another artifact. It gives render().

import { $, h, clear } from "../shared/dom.js";
import { displayPath, fileName } from "./path-display.mjs";
import { homePath } from "./project.js";

export function createArtifactTabs({ project, select }) {
  const tabs = $("#artifact-tabs");
  // The artifact whose tab the row was last turned to.
  let turnedTo = null;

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
  // The row narrows and widens with the window.
  new ResizeObserver(showOpen).observe(tabs);
  // A wheel that goes up and down turns the row sideways. One that goes sideways, as two fingers
  // on a trackpad or a wheel with Shift held, turns it already, and one with Ctrl or Cmd held, as
  // a trackpad's pinch is, zooms the artifact (zoom.js).
  tabs.addEventListener("wheel", (event) => {
    if (event.deltaX !== 0 || event.shiftKey || event.ctrlKey || event.metaKey) return;
    if (tabs.scrollWidth <= tabs.clientWidth) return;
    tabs.scrollLeft += event.deltaMode === WheelEvent.DOM_DELTA_LINE ? event.deltaY * 16 : event.deltaY;
    event.preventDefault();
  }, { passive: false });

  function renderTabs() {
    // The buttons are made again only when the project names other artifacts. A press is a
    // click only when it starts and ends on one button, and the server's state redraws the bar
    // at any moment, as between the two halves of a reader's press.
    const aliases = Object.keys(project.project().artifacts);
    if (Array.from(tabs.children, (tab) => tab.textContent).join("\n") !== aliases.join("\n")) {
      clear(tabs);
      turnedTo = null;
      for (const alias of aliases) {
        tabs.appendChild(h("button", {
          type: "button",
          class: "artifact-tab",
          text: alias,
          onclick: () => select(alias).catch((error) => alert(error.message)),
        }));
      }
    }
    for (const tab of tabs.children) tab.classList.toggle("active", tab.textContent === project.alias());
    if (turnedTo !== project.alias()) {
      turnedTo = project.alias();
      showOpen();
    }
  }

  function renderNames() {
    const artifact = project.artifact();
    // The file's name alone, as the editor shows it; the path is its title.
    $("#main-file").textContent = fileName(artifact.main_file);
    $("#main-file").title = displayPath(artifact.main_file, homePath());
    // The tab carries the file being reviewed, so several projects open at once stay apart in the
    // browser's tab strip.
    document.title = fileName(artifact.main_file);
    $("#download-pptx-btn").hidden = artifact.layout !== "slides";
    // An imported document exports only to the format it was received in.
    const received = artifact.received ?? null;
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
