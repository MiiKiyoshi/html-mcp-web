// Where the number of a comment stands by its mark: left of it, or else above, below or right of
// it, at the first of these where it hides nothing, or where it hides least of the page's letters
// and of the numbers already there.
//
// badgePlaces(local) serves one drawing of the marks; local(frame, box) gives a box on screen in
// the page's own pixels. It gives place(frame, box, digits), the { left, top } in the page's
// pixels of a number of so many digits by the mark at box, which is in them too.

import { NOT_DRAWN } from "./selection-rects.js";

const HEIGHT = 18;
const GAP = 3;
const width = (digits) => Math.max(HEIGHT, 10 + 7 * digits);
// A letter's box has room above and below for the tallest letters of its font.
const ROOM = 0.15;
// So little of a number's own area over a letter hides nothing of it.
const SLIGHT = 0.04;

// The boxes on screen of the words on a page, one for each piece of text and line.
function wordBoxes(page) {
  const doc = page.ownerDocument;
  const range = doc.createRange();
  const walker = doc.createTreeWalker(page, NodeFilter.SHOW_TEXT);
  const boxes = [];
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    if (node.nodeValue.trim() === "" || node.parentElement.closest(NOT_DRAWN) !== null) continue;
    // A range in an <svg> does not say where its letters are; the label they are in does.
    if (node.parentElement.namespaceURI === "http://www.w3.org/2000/svg") {
      boxes.push(node.parentElement.getBoundingClientRect());
      continue;
    }
    range.selectNodeContents(node);
    boxes.push(...range.getClientRects());
  }
  return boxes.filter((box) => box.width > 0 && box.height > 0);
}

export function badgePlaces(local) {
  const taken = new Map();
  return (frame, box, digits) => {
    const { page } = frame;
    if (!taken.has(page)) {
      taken.set(page, wordBoxes(page).map((one) => {
        const { left, top, width: wide, height } = local(frame, one);
        return { left, right: left + wide, top: top + height * ROOM, bottom: top + height * (1 - ROOM) };
      }));
    }
    const boxes = taken.get(page);
    const wide = width(digits);
    const places = [
      [box.left - wide - GAP, box.top - 1],
      [box.left, box.top - HEIGHT - 1],
      [box.left, box.top + box.height + 1],
      [box.left + box.width + GAP, box.top - 1],
    ].map(([left, top]) => ({
      left: Math.max(0, Math.min(left, page.scrollWidth - wide)),
      top: Math.max(0, Math.min(top, page.scrollHeight - HEIGHT)),
    }));
    const hidden = ({ left, top }) => boxes.reduce((sum, one) => sum
      + Math.max(0, Math.min(left + wide, one.right) - Math.max(left, one.left))
        * Math.max(0, Math.min(top + HEIGHT, one.bottom) - Math.max(top, one.top)), 0);
    const areas = places.map(hidden);
    const least = Math.min(...areas) + SLIGHT * wide * HEIGHT;
    const place = places[areas.findIndex((area) => area <= least)];
    boxes.push({ left: place.left, right: place.left + wide, top: place.top, bottom: place.top + HEIGHT });
    return place;
  };
}
