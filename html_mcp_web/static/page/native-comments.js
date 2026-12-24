// Comments on the words of a received Word or Hangul file while its editor shows. The words chosen
// in the editor are found on the page Read shows, which is made from the same file, and the comment
// is kept on them there, as one written in Read is: one comment, in both views and for the agent.
// Opening a comment has the editor show the paragraph its words stand in, found by the server from
// the words the page has at the comment's place.
//
// nativeComments takes editor(), the open editor (native-editor.js) or null; file(path), a route of
// the file's; anchors (anchorFromQuote(words, format), resolveAnchor(anchor), wordsOf(anchor)); commentOn(anchor), the new comment
// dialog; and tell(words), what the reader has to know, or null. It gives selected(words, place),
// the words chosen now, or null, and where on the screen the pointer chose them, or null;
// opened(comment), a comment opened in the list; forget(), another file shown; and attach().

import { $ } from "../shared/dom.js";
import { frameDocument } from "./deck-dom.js";
import { fetchJson } from "./fetch-json.js";

// The longest the page is waited for to show the file as it is now.
const PAGE_MS = 30000;
const GAP = 8;

export function nativeComments({ editor, file, anchors, commentOn, tell }) {
  const menu = $("#native-selection");
  const button = $("#native-comment-btn");
  let words = null;
  let asked = 0;

  // Under the pointer that chose the words, and in the corner when the keys did.
  function draw(place) {
    menu.classList.toggle("hidden", words === null);
    if (words === null) return;
    const pane = menu.offsetParent.getBoundingClientRect();
    const right = pane.width - menu.offsetWidth - GAP;
    const bottom = pane.height - menu.offsetHeight - GAP;
    const at = place === null ? { x: right - 20, y: bottom - 28 }
      : { x: place.x - pane.left, y: place.y - pane.top + 2 * GAP };
    menu.style.left = `${Math.max(GAP, Math.min(at.x, right))}px`;
    menu.style.top = `${Math.max(GAP, Math.min(at.y, bottom))}px`;
  }

  // The page Read shows made from the file as it is now, and in its frame.
  async function pageNow(session) {
    await fetchJson(file("project"), { method: "POST" });
    const { artifacts } = await fetchJson("/state");
    const { revision } = artifacts[session.alias];
    const shown = () => Number(frameDocument()?.documentElement?.dataset.htmlMcpRevision ?? -1);
    for (const end = Date.now() + PAGE_MS; shown() < revision;) {
      if (editor() !== session) return;
      if (Date.now() > end) throw new Error("the page made from the file did not come");
      await new Promise((done) => setTimeout(done, 50));
    }
  }

  async function comment() {
    const session = editor();
    const chosen = words;
    // What was just typed may be among the words.
    if (!await session.settle()) throw new Error("the file is not saved");
    await pageNow(session);
    if (editor() !== session) return;
    const anchor = anchors.anchorFromQuote(chosen, session.format);
    if (anchor === null) throw new Error("the page made from the file does not show these words");
    commentOn(anchor);
    words = null;
    draw(null);
  }

  return {
    selected(chosen, place) {
      words = chosen;
      draw(place);
    },
    async opened({ anchor }) {
      const session = editor();
      const mine = ++asked;
      tell(null);
      if (anchor.kind === "area" || anchor.kind === "page") {
        tell("This comment is on a place of the page. Read shows it.");
        return;
      }
      if (anchor.kind !== "text") return;
      // The places are counted in the file, which has to hold what the editor does.
      if (session.unsaved()) await session.settle();
      await pageNow(session);
      if (mine !== asked || editor() !== session) return;
      // Read shows a comment whose words are gone as such, though the words stand elsewhere too.
      const { at } = anchors.resolveAnchor(anchor) === null ? { at: null } : await fetchJson(file("locate"), {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(anchors.wordsOf(anchor)),
      });
      if (mine !== asked || editor() !== session) return;
      if (at !== null) {
        session.point(at.ref, at.offset);
        return;
      }
      const gone = "The words of this comment are not in the file any more.";
      tell(anchor.block ? `${gone} The paragraph now at their place is shown.` : gone);
      if (anchor.block) session.point(anchor.block, 0);
    },
    forget() {
      asked += 1;
      words = null;
      draw(null);
    },
    attach() {
      // The words stay chosen in the editor as the button is pressed.
      button.addEventListener("pointerdown", (event) => event.preventDefault());
      button.addEventListener("click", () => {
        button.disabled = true;
        comment().catch((error) => tell(`No comment could be made: ${error.message}`))
          .finally(() => { button.disabled = false; });
      });
    },
  };
}
