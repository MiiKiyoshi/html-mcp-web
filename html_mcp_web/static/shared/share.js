// Who is looking at the page, and the Share part of Settings. A review page can be shared with
// other accounts of this machine (share in the configuration): the server then knows each
// request's account, says it at GET /account, and lets only the owner change whom the page is
// shared with (GET /share/accounts, POST /share). The owner picks people by account name, with
// a mark for those logged in now and for those who run labdeck or a review tool. A teammate
// reads whose page it is, and the owner's own controls (Overleaf, Update) are hidden from
// them. Its look is share.css.
//
// Shared by the review pages. It is written in tex-mcp-web, and scripts/share_page.py copies
// it to the others. A copy is never edited by hand.

import { h } from "./dom.js";
import { responseError } from "./comment-api.js";

// Who the page is looking through: their account, the owner's, whether it is the owner, and
// whether the page is shared. Filled in by loadViewer(); until then the page is its owner's.
export const viewer = { account: null, owner: null, ownerView: true, sharing: false, canShare: false };

export async function loadViewer() {
  try {
    const response = await fetch("/account");
    if (response.ok) {
      const told = await response.json();
      Object.assign(viewer, { account: told.account, owner: told.owner, ownerView: told.owner_view,
                              sharing: told.sharing, canShare: told.can_share });
    }
  } catch {
    // A page whose server cannot answer yet is its owner's, as before sharing.
  }
  document.body.classList.toggle("shared-teammate", !viewer.ownerView);
  document.body.classList.toggle("shared-page", viewer.sharing);
  return viewer;
}

// Whether the person looking may rewrite or delete *entry*: on a shared page only its writer,
// and the owner the entries written before the page was shared, which name no one. What is on
// Overleaf goes there under the owner's name, so it is the owner's alone.
export function mayChangeEntry(entry) {
  if (!viewer.sharing) return true;
  if (!viewer.ownerView && (entry.name !== undefined || entry.overleaf !== undefined)) return false;
  return entry.account === undefined ? viewer.ownerView : entry.account === viewer.account;
}

function personRow(person, onChange) {
  const notes = [person.online ? "logged in" : null, person.tools ? "uses labdeck or a review tool" : null]
    .filter(Boolean).join(", ");
  return h("label", { class: "share-person" },
    h("input", { type: "checkbox", value: person.name, checked: person.shared ? "" : null, onchange: onChange }),
    h("span", { class: "share-name", text: person.name }),
    notes ? h("span", { class: "share-note", text: notes }) : null);
}

// The Share part of Settings, drawn into *place*: for the owner, one box per account to share
// the page with, saved as each is ticked, under what sharing means and the page's own *note*;
// for a teammate, whose page it is.
export async function drawShare(place, note = "") {
  if (viewer.ownerView && !viewer.canShare) return;
  place.replaceChildren(h("h4", { text: "Share" }));
  place.hidden = false;
  if (!viewer.ownerView) {
    place.append(h("p", { class: "share-whose", text: `This is ${viewer.owner}'s page, shared with you (${viewer.account}).` }));
    return;
  }
  const status = h("p", { class: "share-status", role: "status" });
  const list = h("div", { class: "share-people", role: "group", "aria-label": "Accounts to share this page with" });
  place.append(h("p", { class: "share-hint", text: "People on this machine who may open this page, comment and call the agent. "
    + `The agent they call is yours.${note ? ` ${note}` : ""}` }), list, status);
  const response = await fetch("/share/accounts");
  if (!response.ok) {
    status.textContent = await responseError(response);
    return;
  }
  const people = await response.json();
  const save = async () => {
    const chosen = [...list.querySelectorAll("input:checked")].map((box) => box.value);
    const answer = await fetch("/share", { method: "POST", headers: { "Content-Type": "application/json" },
                                           body: JSON.stringify({ accounts: chosen }) });
    status.textContent = answer.ok
      ? (chosen.length ? `Shared with ${chosen.join(", ")}.` : "Shared with no one but you.")
      : await responseError(answer);
    if (answer.ok) {
      Object.assign(viewer, { sharing: true });
      document.body.classList.add("shared-page");
    }
  };
  list.append(...(people.length ? people.map((person) => personRow(person, save))
    : [h("p", { class: "share-hint", text: "No other account on this machine has a home folder." })]));
}
