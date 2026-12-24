// Export PDF, Export PPTX, Export DOCX and Export HWPX in the ⋯ menu. The PDF, the pptx, the docx
// and the hwpx are built on the server while their button shows it is busy and takes no second
// press; the file then downloads. A plain link would leave the button silent for the seconds the
// export takes, and each further press would start another export and download another copy.
// What a document export left out (the X-Export-Notes header, a percent-encoded JSON list) is
// shown under the buttons. attachExport({ base, ready }) wires the four buttons, base() giving the
// route of the artifact's calls and ready() what has to be saved first, which fails the export
// when it is not.

import { $, h } from "../shared/dom.js";

// The name a download is saved under: the decoded filename*=UTF-8'' of the header when it has
// one, which keeps a Hangul name, else its quoted filename, else the format's own.
export function downloadName(disposition, format) {
  const encoded = /filename\*=UTF-8''([^;]+)/i.exec(disposition)?.[1];
  if (encoded) {
    try { return decodeURIComponent(encoded); } catch { /* fall through to the plain name */ }
  }
  return /filename="([^"]+)"/.exec(disposition)?.[1] || `${format}.${format}`;
}

// The notes an export response carries, as a list of strings; none when it has no such header.
export function exportNotes(header) {
  if (!header) return [];
  try {
    const notes = JSON.parse(decodeURIComponent(header));
    return Array.isArray(notes) ? notes.map(String) : [];
  } catch { return []; }
}

export function attachExport({ base, ready }) {
  async function download(button, format) {
    if (button.disabled) return;
    const label = button.dataset.label;
    const title = button.dataset.title ??= button.title;
    const keepsMenu = format === "docx" || format === "hwpx";
    const notice = $("#export-notes");
    notice.replaceChildren();
    button.disabled = true;
    button.classList.add("busy");
    button.textContent = `${label}…`;
    try {
      await ready();
      const response = await fetch(`${base()}/download/${format}`);
      if (!response.ok) throw new Error(await response.text());
      const blob = await response.blob();
      const name = downloadName(response.headers.get("Content-Disposition") || "", format);
      const url = URL.createObjectURL(blob);
      // The click of a document export's link is not the reviewer's: its menu stays open to show
      // the notes. The other exports close the menu as their link's click reaches the page.
      const link = h("a", { href: url, download: name });
      if (keepsMenu) link.addEventListener("click", (event) => event.stopPropagation());
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      const notes = exportNotes(response.headers.get("X-Export-Notes"));
      notice.replaceChildren(...notes.map((note) => h("span", {}, note)));
      button.textContent = label;
    } catch (error) {
      // A 404 on an export means the review server predates it: restart the MCP process.
      button.textContent = `${label} failed`;
      button.title = String(error.message || error);
      setTimeout(() => { button.textContent = label; button.title = title; }, 6000);
    } finally {
      button.disabled = false;
      button.classList.remove("busy");
      // The menu stays open after a document export, so the button that was busy takes the
      // focus it lost, unless the reviewer moved the focus elsewhere meanwhile.
      if (keepsMenu && [document.body, button].includes(document.activeElement)) button.focus();
    }
  }

  $("#download-pdf-btn").addEventListener("click", (event) => download(event.currentTarget, "pdf"));
  $("#download-pptx-btn").addEventListener("click", (event) => download(event.currentTarget, "pptx"));
  $("#download-docx-btn").addEventListener("click", (event) => download(event.currentTarget, "docx"));
  $("#download-hwpx-btn").addEventListener("click", (event) => download(event.currentTarget, "hwpx"));
}
