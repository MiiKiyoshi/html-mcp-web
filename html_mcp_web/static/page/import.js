// Import DOCX, HWPX or HWP in the ⋯ menu, the owner's alone: the received file the reviewer picks
// is posted to /import, which makes a document artifact of it; the page then opens it. An .hwp is
// imported only once the reviewer accepts, in confirm(), what its conversion to .hwpx loses; a file
// or name the server refuses, and an import that did not build, is named under the menu, where an
// export's notes go.
// attachImport({ project }) wires the button and its file input; the page it opens is read afresh,
// so the project shown now is not asked.

import { $, h } from "../shared/dom.js";
import { viewer } from "../shared/share.js";

export function attachImport({ project }) {
  const button = $("#import-btn");
  const input = $("#import-file");
  const label = button.dataset.label;

  async function post(file, acceptLoss) {
    const query = new URLSearchParams({ accept_loss: acceptLoss ? "1" : "0" });
    return fetch(`/import?${query}`, {
      method: "POST", body: file, headers: { "X-File-Name": encodeURIComponent(file.name) },
    });
  }

  async function take(file) {
    const notice = $("#export-notes");
    notice.replaceChildren();
    button.disabled = true;
    button.classList.add("busy");
    button.textContent = `${label}…`;
    try {
      let response = await post(file, false);
      if (response.status === 409) {
        const { lines } = await response.json();
        if (!confirm(lines.join("\n"))) return;
        response = await post(file, true);
      }
      if (!response.ok) throw new Error(await response.text());
      const { alias, build_error: failed } = await response.json();
      // An import that did not build stays on this page, its reason under the menu; its tab is there.
      if (failed) {
        notice.replaceChildren(h("span", {}, `${alias} was imported, but it did not build: ${failed}`));
        return;
      }
      // The server has applied its config before it answers, so the page opened on the new
      // artifact finds it.
      location.assign(`?artifact=${encodeURIComponent(alias)}`);
    } catch (error) {
      // The server's reason, which may quote the received file: set as text.
      notice.replaceChildren(h("span", {}, String(error.message || error)));
    } finally {
      button.disabled = false;
      button.classList.remove("busy");
      button.textContent = label;
    }
  }

  // Shown to the owner alone, as /import answers no one else. Who is looking is known once the
  // page has asked the server, which is before the menu can be opened.
  $("#more-btn").addEventListener("click", () => { button.hidden = !viewer.ownerView; }, true);
  button.addEventListener("click", () => {
    if (!button.disabled) input.click();
  });
  input.addEventListener("change", () => {
    const [file] = input.files;
    // Emptied, so the same file can be picked again.
    input.value = "";
    if (file) take(file);
  });
}
