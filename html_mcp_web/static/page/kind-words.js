// The words of the page's controls that name the artifact's pages, by its kind: a deck's are
// slides, and a document's or a paper's are pages. The previews' button said "slide previews"
// on a report. A deck offers no Fit column.
//
// showKind(layout) sets them for the artifact shown.

import { $ } from "../shared/dom.js";

export function showKind(layout) {
  const word = layout === "slides" ? "slide" : "page";
  const button = $("#thumbs-btn");
  button.title = `Show or hide ${word} previews`;
  button.setAttribute("aria-label", `Show or hide ${word} previews`);
  const named = `${word === "slide" ? "Slide" : "Page"} previews`;
  $("#thumbs-pane").setAttribute("aria-label", named);
  $("#thumbs-frame").title = named;
  // Slides have no column to fit. The button goes as the tab is chosen, not once the deck is drawn
  // (zoom.js decides it for a document or a paper).
  if (layout === "slides") $("#fit-column-btn").classList.add("hidden");
}
