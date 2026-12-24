// "Download a copy for sending…" in the ⋯ menu of a received Word or Hangul file: the file with what
// the page's owner wrote in its open comments as the file's own comments, what the agent and others
// wrote there, and a Hangul file's open proposals as tracked changes, each when its box is checked;
// the others' words only once somebody asks for them. The file itself stays as it is. The server builds
// the copy in seconds to a minute, so the dialog shows how long it has been at it, and stays open to
// name what the copy had to leave out (the X-Left-Out header, a percent-encoded JSON list of [id, why])
// and what is in it that no program shows (X-Stays, a list of lines).
//
// attachCopy takes base(), the route of the artifact's calls; format(), "docx" or "hwpx", or null for
// another artifact; and ready(), what is typed saved, or a throw of why not.

import { $, h } from "../shared/dom.js";
import { viewer } from "../shared/share.js";
import { downloadName } from "./export.js";
import { fetchJson, refusalText, refusedWith } from "./fetch-json.js";

export function attachCopy({ base, format, ready }) {
  const dialog = $("#native-copy");
  const make = $("#native-copy-make");
  const said = $("#native-copy-said");
  const [threads, answers, proposals] = ["threads", "answers", "proposals"].map((what) => $(`#native-copy-${what}`));
  const resolved = $("#native-copy-resolved");
  const listed = (header) => JSON.parse(decodeURIComponent(header ?? "[]"));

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
        body: JSON.stringify({ threads: threads.checked, answers: answers.checked, proposals: kind === "hwpx" && proposals.checked }) });
      if (!response.ok) throw new Error(await refusalText(response));
      const url = URL.createObjectURL(await response.blob());
      const link = h("a", { href: url, download: downloadName(response.headers.get("Content-Disposition") ?? "", kind) });
      dialog.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      const left = listed(response.headers.get("X-Left-Out"));
      const stays = listed(response.headers.get("X-Stays"));
      said.replaceChildren(left.length === 0 ? "The copy is made, with everything chosen in it." : "The copy is made. Not in it:",
        ...(left.length === 0 ? [] : [h("ul", {}, left.map(([id, why]) => h("li", { text: why ? `${id}: ${why}` : id })))]),
        ...(stays.length === 0 ? [] : [h("p", { text: "Look at these before you send it. They are in the file and may hold older words:" }),
          h("ul", {}, stays.map((line) => h("li", { text: line })))]));
    } catch (error) {
      said.textContent = `No copy was made: ${refusedWith(error).error}`;
    } finally {
      clearInterval(clock);
      make.disabled = false;
    }
  }

  // Resolved comments are left out, which the dialog says once it knows how many there are.
  async function count() {
    resolved.hidden = true;
    const { comments } = await fetchJson(`${base()}/comments?status=resolved`);
    resolved.hidden = comments.length === 0;
    resolved.textContent = comments.length === 1 ? "1 resolved comment is left out."
      : `${comments.length.toLocaleString("en")} resolved comments are left out.`;
  }

  $("#native-copy-btn").addEventListener("click", () => {
    if (!make.disabled) said.replaceChildren();
    proposals.closest("label").hidden = format() !== "hwpx";
    // Asked anew each time: other people's words never go because a box was left checked.
    answers.checked = false;
    $("#native-copy-whose").textContent = `What ${viewer.ownerView ? "I" : viewer.owner} wrote in this page's open comments, as comments in the file`;
    count().catch((error) => { said.textContent = `The resolved comments could not be counted: ${refusedWith(error).error}`; });
    dialog.showModal();
  });
  make.addEventListener("click", copy);
}
