// The box being written in on a touch screen, laid over the page just above the keyboard and
// centred, so the words being typed are in sight whatever the keyboard covers and however narrow
// the panel is. A part of the page that holds a field and its buttons has the class typing-box:
// the reply and edit boxes on a card, and the new comment dialog. While its field has the cursor
// it stands there (typing-box.css), and once the cursor leaves it, it is back in its place, with
// its words. attachTypingBox() keeps it over the keyboard as the keyboard comes and goes and as
// the page is zoomed or moved, and keeps the cursor in the field while its buttons are pressed,
// which would otherwise move from under the finger.
//
// A framed page reads its own window as whole while the keyboard covers half of it, so the page
// that frames it may tell it: a message {pageSeen: {left, top, width, height}} from the parent
// window, the part of the window in sight, in the frame's own pixels, sent whenever that changes
// and once the frame has loaded.
//
// Shared by the review pages. It is written in tex-mcp-web, and scripts/share_page.py copies
// it to the others. A copy is never edited by hand.

const BOX = ".typing-box";
const SIDES = ["left", "top", "width", "height"];

export function attachTypingBox() {
  const own = window.visualViewport;
  let told = null;

  const place = () => {
    const box = document.activeElement?.closest(BOX);
    if (!box) return;
    const seen = told ?? { left: own.offsetLeft, top: own.offsetTop, width: own.width, height: own.height };
    const page = document.documentElement;
    const [left, right] = [Math.max(0, seen.left), Math.min(page.clientWidth, seen.left + seen.width)];
    const [top, bottom] = [Math.max(0, seen.top), Math.min(page.clientHeight, seen.top + seen.height)];
    const pixels = (length) => `${Math.round(length)}px`;
    box.style.setProperty("--seen-middle", pixels((left + right) / 2));
    box.style.setProperty("--seen-width", pixels(right - left));
    box.style.setProperty("--seen-under", pixels(page.clientHeight - bottom));
    box.style.setProperty("--seen-height", pixels(bottom - top));
  };

  document.addEventListener("focusin", place);
  own.addEventListener("resize", place);
  own.addEventListener("scroll", place);
  window.addEventListener("message", (event) => {
    if (window.parent === window || event.source !== window.parent) return;
    if (!SIDES.every((side) => Number.isFinite(event.data?.pageSeen?.[side]))) return;
    told = event.data.pageSeen;
    place();
  });

  document.addEventListener("mousedown", (event) => {
    const box = event.target.closest?.(BOX);
    if (!box?.contains(document.activeElement) || event.target.closest("textarea, input, select")) return;
    if (matchMedia("(pointer: coarse)").matches) event.preventDefault();
  });
}
