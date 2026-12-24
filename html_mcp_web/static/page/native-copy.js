// "Download a copy for sending…" in the ⋯ menu of a received Word or Hangul file: the file with the
// page's open comments in it as the file's own, and a Hangul file's open proposals as tracked changes,
// each when its box is checked. The file itself stays as it is. The server builds the copy in seconds
// to a minute, so the dialog shows how long it has been at it, and stays open to name what the copy
// had to leave out (the X-Left-Out header, a percent-encoded JSON list of [id, why]).
//
// attachCopy takes base(), the route of the artifact's calls; format(), "docx" or "hwpx", or null for
// another artifact; and ready(), what is typed saved, or a throw of why not.

import { $, h } from "../shared/dom.js";
import { downloadName } from "./export.js";
import { refusalText, refusedWith } from "./fetch-json.js";

export function attachCopy({ base, format, ready }) {
  const dialog = $("#native-copy");
  const make = $("#native-copy-make");
  const said = $("#native-copy-said");
  const [threads, proposals] = [$("#native-copy-threads"), $("#native-copy-proposals")];

  async function copy() {
    const started = Date.now();
    const show = () => { said.textContent = `Making the copy… ${Math.round((Date.now() - started) / 1000)} s`; };
    const clock = setInterval(show, 1000);
    make.disabled = true;
    show();
    try {
      const [route, kind] = [base(), format()];
      await ready();
      const response = await fetch(`${route}/native/review/copy`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ threads: threads.checked, proposals: kind === "hwpx" && proposals.checked }) });
      if (!response.ok) throw new Error(await refusalText(response));
      const url = URL.createObjectURL(await response.blob());
      const link = h("a", { href: url, download: downloadName(response.headers.get("Content-Disposition") ?? "", kind) });
      dialog.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      const left = JSON.parse(decodeURIComponent(response.headers.get("X-Left-Out") ?? "[]"));
      said.replaceChildren(left.length === 0 ? "The copy is made, with everything chosen in it." : "The copy is made. Not in it:",
        ...(left.length === 0 ? [] : [h("ul", {}, left.map(([id, why]) => h("li", { text: why ? `${id}: ${why}` : id })))]));
    } catch (error) {
      said.textContent = `No copy was made: ${refusedWith(error).error}`;
    } finally {
      clearInterval(clock);
      make.disabled = false;
    }
  }

  $("#native-copy-btn").addEventListener("click", () => {
    if (!make.disabled) said.replaceChildren();
    proposals.closest("label").hidden = format() !== "hwpx";
    $("#native-copy-word").hidden = format() === "hwpx";
    dialog.showModal();
  });
  make.addEventListener("click", copy);
}
