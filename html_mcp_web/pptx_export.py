"""Turn a built slide deck into an editable pptx with headless Chrome and python-pptx.

Each block inside a body page's content becomes its own shape at the position it has in
the html (a 1280x720 px page is 12192000x6858000 EMU, 9525 EMU per px):
  - text blocks without KaTeX (p, headings, li, table-free inline text) -> text boxes
  - ul / ol                                                             -> bulleted / numbered text boxes
  - <img>                                                               -> the image file
  - tables without KaTeX                                                -> pptx tables
  - a div that paints a background or border                            -> a rounded panel, then its content
  - inline <svg> (self-contained)                                       -> real vector, with a screenshot fallback
  - KaTeX, canvas, anything else                                        -> a 3x screenshot of that element
The title bar, footer, and corner logos bake into the background of the slide's layout so they
cannot be grabbed; only the content stays editable over them, with the bar's title, which is the
slide's title placeholder, and the page number. The deck has one layout for each kind of page it
uses (cover, contents, divider, body, closing), named so, and no other; a slide whose ground differs
from its layout's, a divider with a picture of its own, carries its own background. A page number
"N / M" is the slide-number placeholder, in a shape named "Page total": N is PowerPoint's
slide-number field, so it follows the slide when slides move, and M is plain text, the count of the
pages before any appendix. An appendix label ("A1 / A3") is a text box of plain text. A page
without a body box (cover, contents, divider) lays every piece of its text over the page as an
editable box, numbers a skin draws with ::before or ::after included, and every ring, bar,
capsule and rule of its content area as a shape, a ring carrying its number. The rest, the
page's ground, its art and its footer bar, is baked into the background.
Every skin is handled the same way; its look comes through the HTML it styles, so no skin
carries a pptx.

Skin configuration lives in skin.json under "pptx":
  fonts        the deck face, embedded so the pptx renders the same on a machine that
               lacks it: {"family": "Noto Sans KR", "regular": "fonts/X-Regular.ttf",
               "bold": ..., "italic": ..., "boldItalic": ...}, paths beside skin.json.
               Static TrueType (glyf) files whose fsType permits embedding; PowerPoint
               ignores CFF/OTF and variable fonts. Every run is set in family.
  font         typeface for every run when nothing is embedded; default Arial

Requires Chrome or Edge, python-pptx, and fontTools when fonts are embedded.
"""
import base64
import copy
import io
import json
import re
import urllib.parse
import struct
import time
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

EMU_PER_PX = 9525
DPR = 3
PAGE_WIDTH_PX = 1280
PAGE_HEIGHT_PX = 720
PT_PER_PX = 0.75
# How much more room than the page measured a one-line table cell gives its words: a share
# of their width and a few pixels, for PowerPoint's slightly wider setting of the same face.
TEXT_SLACK = (1.08, 2.0)
DEFAULT_FONT = "Arial"
MONO_FONT = "Consolas"
# A list item's marker as the page draws it, by its list-style-type.
BULLETS = {"disc": "•", "circle": "◦", "square": "▪"}
NUMBERS = {"decimal": "arabicPeriod", "lower-alpha": "alphaLcPeriod", "upper-alpha": "alphaUcPeriod",
           "lower-roman": "romanLcPeriod", "upper-roman": "romanUcPeriod"}

JS_SETUP = """
const st = document.createElement('style');
st.textContent = 'section.page{width:%dpx !important;height:%dpx !important;margin:0 auto !important;'
  + 'transform:none !important;box-shadow:none !important;border-radius:0 !important}'
  + '.script-block{display:none !important}';
document.head.appendChild(st);
""" % (PAGE_WIDTH_PX, PAGE_HEIGHT_PX)

# A label the deck wraps is measured again when the fonts arrive, so the snapshot waits
# for them as it waits for the images.
JS_READY = ("return document.readyState === 'complete' && "
            "Array.from(document.images).every(im => im.complete) && "
            "document.fonts.status === 'loaded'")

JS_PAGES = "return document.querySelectorAll('section.page').length;"

# A speaker script rides in a div.script-block right after its page. It is read as
# paragraphs rather than as one run of text, since the block is hidden for the shot and a
# hidden element's innerText loses the breaks between them.
JS_SCRIPT = ("const page = document.querySelectorAll('section.page')[arguments[0]];"
             "const next = page.nextElementSibling;"
             "if (next === null || !next.classList.contains('script-block')) return [];"
             "const parts = Array.from(next.querySelectorAll('p, li'));"
             "const lines = parts.length ? parts.map((part) => part.textContent)"
             "                           : [next.textContent];"
             "return lines.map((line) => line.trim().replace(/\\s+/g, ' ')).filter(Boolean);")

# Hide the marked elements on one page so the background screenshot leaves their place empty
# for the editable shapes laid over it. A body page hides its own content blocks.
JS_HIDE = ("const page = document.querySelectorAll('section.page')[arguments[0]];"
           "for (const i of arguments[1]) { const el = page.querySelector('[data-pptx-index=\"' + i + '\"]');"
           "if (el) el.style.visibility = 'hidden'; }")

# A full-bleed page hides only the letters of the marked text, and only the paint of the
# shapes laid over it: hiding an element took everything drawn inside it along. Generated
# text left on an element keeps its own letters.
JS_HIDE_TEXT = """
if (document.getElementById('pptx-hide-text') === null) {
  const st = document.createElement('style');
  st.id = 'pptx-hide-text';
  st.textContent = '[data-pptx-hide]{-webkit-text-fill-color:transparent !important;text-shadow:none !important}'
    + '[data-pptx-hide]::before,[data-pptx-hide]::after{-webkit-text-fill-color:currentcolor !important}'
    + '[data-pptx-unpaint]{background:none !important;border-color:transparent !important;box-shadow:none !important}';
  document.head.appendChild(st);
}
const page = document.querySelectorAll('section.page')[arguments[0]];
for (const [attribute, marks] of [['data-pptx-hide', arguments[1]], ['data-pptx-unpaint', arguments[2]]]) {
  for (const i of marks) {
    const el = page.querySelector('[data-pptx-index="' + i + '"]');
    if (el) el.setAttribute(attribute, '');
  }
}
"""

# What a page holds of its own and a new page of its kind would not: its body, the bar's title,
# the page number and the pictures of a full-bleed page's content area. With these hidden the
# page is its layout's ground.
JS_HIDE_OWN = ("const page = document.querySelectorAll('section.page')[arguments[0]];"
               "for (const el of page.querySelectorAll('.body, .tbar h2, .pageno, "
               "[data-layout-guard] :is(img, svg, canvas, video)')) el.style.visibility = 'hidden';")

# Walk a page's DOM into a flat list of shapes. Containers descend; a container that
# paints something becomes a panel first so its content sits on it.
JS_EXTRACT = r"""
const idx = arguments[0];
const page = document.querySelectorAll('section.page')[idx];
const pr = page.getBoundingClientRect();
const cs = (el, pseudo) => getComputedStyle(el, pseudo || null);
const rel = (r) => [r.left - pr.left, r.top - pr.top, r.width, r.height];
// A page without a body box (cover, contents, divider) is baked whole with every piece of its
// text laid over it, so its text is taken piece by piece where it is drawn.
const fullBleed = page.querySelector('.body') === null;
// The kind names the page's layout; a closing page is a cover too, so it is asked first.
const kind = !fullBleed ? 'body'
  : ['closing', 'cover', 'contents', 'divider'].find((name) => page.classList.contains(name)) || 'page';

// Text a skin draws with ::before or ::after, a contents number in its ring, is in no node
// the page holds, so it stayed in the picture. On a full-bleed page each piece becomes a real
// span carrying the pseudo-element's computed style, in the same place in the tree, and the
// pseudo-element is switched off. The span keeps its counter steps, so the counters run on.
// Content this cannot spell out, a counter style other than decimal ones or a counter it
// cannot trace, stays a pseudo-element in the picture.
const pairs = (value, fallback) => {
  const out = {};
  if (!value || value === 'none') return out;
  for (const m of value.matchAll(/(-?[_a-zA-Z][\w-]*)(?:\s+(-?\d+))?/g)) out[m[1]] = m[2] === undefined ? fallback : Number(m[2]);
  return out;
};
const generated = (el, which) => !['none', 'normal'].includes(cs(el, which).content);
const steps = (el, which, name) => (which === null || generated(el, which))
  ? (pairs(cs(el, which).counterIncrement, 1)[name] || 0) : 0;
// The value a ::before shows: from the nearest reset above, every step taken in tree order up
// to it, the element's own and its ::before's included. A second reset on the way starts a
// counter of its own, which this does not follow.
const counterBefore = (el, name) => {
  let scope = el;
  while (scope !== null && !(name in pairs(cs(scope).counterReset, 0))) scope = scope.parentElement;
  if (scope === null) return null;
  let value = pairs(cs(scope).counterReset, 0)[name];
  const walker = document.createTreeWalker(scope, NodeFilter.SHOW_ELEMENT);
  for (let node = walker.currentNode; node !== null && node !== el; node = walker.nextNode()) {
    if (node !== scope && name in pairs(cs(node).counterReset, 0)) return null;
    value += steps(node, null, name) + steps(node, '::before', name);
    if (!node.contains(el)) value += steps(node, '::after', name);
  }
  return value + steps(el, null, name) + steps(el, '::before', name);
};
const spelled = (el, which) => {
  if (!generated(el, which)) return null;
  let rest = cs(el, which).content.trim();
  let text = '';
  while (rest !== '') {
    const quoted = rest.match(/^"((?:[^"\\]|\\.)*)"\s*/);
    const counted = which === '::before' ? rest.match(/^counter\(\s*([^,\s)]+)\s*(?:,\s*([\w-]+)\s*)?\)\s*/) : null;
    if (quoted) {
      text += quoted[1].replace(/\\(.)/g, '$1');
      rest = rest.slice(quoted[0].length);
    } else if (counted && ['decimal', 'decimal-leading-zero'].includes(counted[2] || 'decimal')) {
      const value = counterBefore(el, counted[1]);
      if (value === null) return null;
      text += counted[2] === 'decimal-leading-zero' && value >= 0 && value < 10 ? '0' + value : String(value);
      rest = rest.slice(counted[0].length);
    } else return null;
  }
  return text;
};
const BLOCKISH = /^(block|flex|grid|table|list-item|flow-root)$/;
const painted = (s) => (s.backgroundColor !== 'rgba(0, 0, 0, 0)' && s.backgroundColor !== 'transparent')
  || (parseFloat(s.borderTopWidth) > 0 && s.borderTopStyle !== 'none')
  || (parseFloat(s.borderLeftWidth) > 0 && s.borderLeftStyle !== 'none')
  || (parseFloat(s.borderBottomWidth) > 0 && s.borderBottomStyle !== 'none')
  || (parseFloat(s.borderRightWidth) > 0 && s.borderRightStyle !== 'none');
// An empty pseudo-element that paints, a contents sub-item's bar, becomes a span the same way,
// so it can be a shape of its own.
if (fullBleed) {
  const found = [];
  for (const el of page.querySelectorAll('*')) {
    if (el.closest('svg') !== null) continue;
    for (const which of ['::before', '::after']) {
      const text = spelled(el, which);
      const style = cs(el, which);
      if (text === null || (text.trim() === '' && !painted(style))) continue;
      found.push({el, which, text, props: Array.from(style, (name) => [name, style.getPropertyValue(name)])});
    }
  }
  // Every value is read before any pseudo-element is switched off, since one switched off
  // stops counting.
  if (found.length && document.getElementById('pptx-pseudo-off') === null) {
    const st = document.createElement('style');
    st.id = 'pptx-pseudo-off';
    st.textContent = '[data-pptx-before]::before{content:none !important}[data-pptx-after]::after{content:none !important}';
    document.head.appendChild(st);
  }
  for (const {el, which, text, props} of found) {
    const span = document.createElement('span');
    for (const [name, value] of props) if (name !== 'content') span.style.setProperty(name, value);
    span.textContent = text;
    if (which === '::before') el.prepend(span); else el.append(span);
    el.setAttribute(which === '::before' ? 'data-pptx-before' : 'data-pptx-after', '');
  }
}
const items = [];
let counter = 0;
for (const stale of page.querySelectorAll('[data-pptx-index]')) stale.removeAttribute('data-pptx-index');
const mark = (el) => { el.setAttribute('data-pptx-index', String(counter)); return counter++; };

// A numbered marker: a round fill with a digit on it. A run carries no shape of its own,
// and both ways round it fail. A highlight is a rectangle that some readers carry on past
// a line break, and a shape placed at the marker's own coordinates drifts from the digit,
// because the text is laid out again in the deck's own metrics. The character that already
// means this is used instead: it sits in the line, so it cannot drift.
const luminance = (colour) => {
  const parts = (colour.match(/[\d.]+/g) || []).slice(0, 3).map(Number);
  return parts.length < 3 ? 1 : (0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]) / 255;
};
const badgeRun = (el, s, base) => {
  const rects = el.getClientRects();
  if (rects.length !== 1) return null;
  const radius = /%$/.test(s.borderTopLeftRadius)
    ? parseFloat(s.borderTopLeftRadius) / 100
    : (parseFloat(s.borderTopLeftRadius) || 0) / Math.max(1, Math.min(rects[0].width, rects[0].height));
  if (radius < 0.4) return null;
  const number = Number(el.textContent.trim());
  if (!Number.isInteger(number) || number < 1 || number > 20) return null;
  // Filled when the disc is darker than what is written on it, hollow when it is not, as a
  // ring with no fill is; the glyph is one colour and the numeral is left open, which is how
  // the page draws it too. Unicode has both for 1 to 20, in two runs each for the filled.
  const painted = s.backgroundColor !== 'rgba(0, 0, 0, 0)' && s.backgroundColor !== 'transparent';
  const filled = painted && luminance(s.backgroundColor) < luminance(s.color);
  const glyph = !filled ? 0x2460 + number - 1 : number <= 10 ? 0x2776 + number - 1 : 0x24EB + number - 11;
  // A ring drawn by its border is as wide as the page draws it, so the circled digit is set at
  // the size whose circle is that wide in the item's face; at the ring's type it came out
  // little more than half as wide.
  let size = parseFloat(s.fontSize);
  if (!painted) {
    numberRuler.font = `${s.fontStyle} ${s.fontWeight} 100px ${s.fontFamily}`;
    const ink = numberRuler.measureText(String.fromCodePoint(glyph));
    const across = ink.actualBoundingBoxLeft + ink.actualBoundingBoxRight;
    if (across > 0) size = rects[0].width * 100 / across;
  }
  return Object.assign({}, base, {
    // A ring that opens a list item numbered by it is followed by a tab, which takes the words
    // to where the item's later lines start, as the ring's gap does on the page.
    text: String.fromCodePoint(glyph) + (el.closest('li[data-callout]')?.querySelector('span.callout') === el ? '\t' : ''),
    color: filled ? s.backgroundColor : s.color,
    size, mono: false, chip: null,
  });
};

// A code block keeps its line breaks and its indentation: the text is the layout there,
// and collapsing it ran a listing together into one line.
const keepsBreaks = (el) => el !== null && /^(pre|pre-wrap|break-spaces)/.test(cs(el).whiteSpace);

const runsOf = (node, out, base, nodes = node.childNodes) => {
  for (const n of nodes) {
    // The room a label leaves: whole spaces in Arial at the text's size, and one smaller for
    // the rest. A single space sized to the whole room made its line as tall as that size, and
    // pushed the items under it out of their box.
    if (n.pad) {
      numberRuler.font = `${base.size}px Arial`;
      const space = numberRuler.measureText(' ').width;
      const whole = Math.floor(n.pad / space);
      if (whole > 0) out.push(Object.assign({}, base, {text: ' '.repeat(whole), face: 'Arial'}));
      const rest = n.pad - whole * space;
      if (rest > 0.5) out.push(Object.assign({}, base, {text: ' ', face: 'Arial', size: base.size * rest / space}));
      continue;
    }
    if (n.nodeType === 3) {
      if (keepsBreaks(n.parentElement)) {
        const lines = n.textContent.split('\n');
        for (let index = 0; index < lines.length; index++) {
          if (index > 0 && out.length > 0) out.push(Object.assign({}, base, {text: '\v'}));
          if (lines[index] !== '') out.push(Object.assign({}, base, {text: lines[index]}));
        }
        continue;
      }
      const t = n.textContent.replace(/\s+/g, ' ');
      if (t.trim() === '' && out.length === 0) continue;
      if (t !== '') out.push(Object.assign({}, base, {text: t}));
    } else if (n.nodeType === 1) {
      const tg = n.tagName.toLowerCase();
      if (tg === 'br') { out.push(Object.assign({}, base, {text: '\v'})); continue; }
      if (tg === 'ul' || tg === 'ol') continue;
      const s = cs(n);
      if (s.display === 'none') continue;
      const mono = /mono/i.test(s.fontFamily) || tg === 'code' || base.mono;
      const painted = s.backgroundColor !== 'rgba(0, 0, 0, 0)' && s.backgroundColor !== 'transparent';
      // A full-bleed page keeps the disc in its picture, so its digit stays a digit. A ring
      // drawn by its border, such as a callout, is a disc too.
      const ringed = parseFloat(s.borderTopWidth) > 0 && s.borderTopStyle !== 'none';
      const marker = (painted || ringed) && !fullBleed ? badgeRun(n, s, base) : null;
      if (marker) { out.push(marker); continue; }
      // Every inline background travels the same way, whatever paints it: a highlight mark, a
      // code chip, or a span coloured in place. Only code carried it before, and a table's
      // marked cells came out plain.
      const chipBg = (painted && s.display.startsWith('inline')) ? s.backgroundColor : base.chip;
      // A block inside a run of text, such as a header cell's two lines written as two
      // spans with display: block, sets its words on lines of their own. Joined into one
      // run, "Parameter" and "change" read "Parameterchange" and wrapped where the cell
      // ran out of width.
      // The label and the words of a list item's hanging line (span.hang) stand side by side
      // as the columns of a grid, on one line.
      const block = !s.display.startsWith('inline') && s.display !== 'contents' && !n.matches('.hang > *');
      if (block && out.length > 0 && out[out.length - 1].text !== '\v') out.push(Object.assign({}, base, {text: '\v'}));
      const b = Object.assign({}, base, {
        bold: (parseInt(s.fontWeight) >= 600) || base.bold,
        italic: s.fontStyle === 'italic' || base.italic,
        color: s.color, size: parseFloat(s.fontSize), mono,
        spacing: s.letterSpacing === 'normal' ? 0 : (parseFloat(s.letterSpacing) || 0),
        chip: chipBg,
        link: tg === 'a' ? n.getAttribute('href') : base.link,
        sup: tg === 'sup' || base.sup, sub: tg === 'sub' || base.sub,
      });
      runsOf(n, out, b);
      if (block && out.length > 0 && out[out.length - 1].text !== '\v') out.push(Object.assign({}, base, {text: '\v'}));
    }
  }
};
const paraOf = (el, level, marginTop, nodes = el.childNodes) => {
  const s = cs(el);
  const runs = [];
  runsOf(el, runs, {bold: parseInt(s.fontWeight) >= 600, italic: s.fontStyle === 'italic',
                    color: s.color, size: parseFloat(s.fontSize), mono: /mono/i.test(s.fontFamily),
                    spacing: s.letterSpacing === 'normal' ? 0 : (parseFloat(s.letterSpacing) || 0), chip: null,
                    link: null, sup: false, sub: false}, nodes);
  while (runs.length && runs[0].text.trim() === '' && runs[0].text !== '\v') runs.shift();
  // A break the last block left behind ends nothing, and would end the cell in an empty line.
  while (runs.length && runs[runs.length - 1].text.trim() === '') runs.pop();
  return {level, runs, size: parseFloat(s.fontSize),
          lh: parseFloat(s.lineHeight) / parseFloat(s.fontSize) || 1.2,
          align: s.textAlign, marginTop: marginTop || 0,
          // The gap under a paragraph is as much a part of the page as the gap over it, and
          // bullets are usually spaced with this one alone.
          marginBottom: parseFloat(s.marginBottom) || 0};
};
const numberRuler = document.createElement('canvas').getContext('2d');
// An svg travels as a file of its own, without the page's style sheet, so a shape that takes
// its colours from a class, such as a callout's ring set in the skin's colour, came out
// filled black with its number black on it. Such an element, and what it holds, carries its
// colours and weight as drawn.
const standalone = (svg) => {
  const copy = svg.cloneNode(true);
  const drawn = svg.querySelectorAll(':scope [class], :scope [class] *');
  const copied = copy.querySelectorAll(':scope [class], :scope [class] *');
  drawn.forEach((element, index) => {
    const s = cs(element);
    for (const name of ['fill', 'stroke', 'stroke-width']) copied[index].setAttribute(name, s.getPropertyValue(name));
    // A reader of the file takes bold or normal, and drew a 650 as normal.
    copied[index].setAttribute('font-weight', parseInt(s.fontWeight) >= 600 ? 'bold' : 'normal');
  });
  return copy;
};
// The lines of a list item, cut where they start at another place: PowerPoint starts all the
// lines of a paragraph but the first at one margin, and a line after a label or an arrow
// (span.hang, which the deck's builder sets) starts under the words after it. Each piece is
// the nodes it holds, where its first line starts and where its later lines start.
const hangPieces = (container, piece, pieces, left, origin) => {
  const words = (n) => n.nodeType === 1 || n.textContent.trim() !== '';
  for (const n of container.childNodes) {
    if (n.nodeType === 1 && n.classList.contains('hang')) {
      const [label, text] = n.children;
      const hung = piece.nodes.some(words) ? {nodes: []} : piece;
      if (hung !== piece) pieces.push(hung);
      hung.first = label.getBoundingClientRect().left - origin;
      hung.left = text.getBoundingClientRect().left - origin;
      hung.nodes.push(...label.childNodes);
      // A label that takes the room of a wider one in its list (span.hang.labelled) ends before
      // its words start, and the gap goes on as spaces in Arial as wide as it.
      const ends = document.createRange();
      ends.selectNodeContents(label);
      const gap = hung.left - (ends.getBoundingClientRect().right - origin);
      if (gap > 0.5) hung.nodes.push({nodeType: 0, textContent: '', pad: gap});
      hangPieces(text, hung, pieces, hung.left, origin);
      piece = {first: left, left, nodes: []};
      pieces.push(piece);
      continue;
    }
    if (n.nodeType === 1 && /^(ul|ol)$/i.test(n.tagName)) continue;
    if (n.nodeType === 1 && n.tagName === 'BR' && !piece.nodes.some(words)) continue;
    piece.nodes.push(n);
  }
};
const listParas = (list, level, out, root = list) => {
  const origin = root.getBoundingClientRect().left;
  for (const li of list.children) {
    if (li.tagName.toLowerCase() !== 'li') continue;
    const s = cs(li);
    // The marker the page draws, which a skin or a component may set to square or none, and
    // where the item's text starts, measured from the list's left edge.
    // A number's room is what the browser gives it: the number, its point and a space in the
    // item's face. A fixed 14px left "1." touching its words.
    numberRuler.font = `${s.fontStyle} ${s.fontWeight} ${s.fontSize} ${s.fontFamily}`;
    const textLeft = li.getBoundingClientRect().left + parseFloat(s.borderLeftWidth) + parseFloat(s.paddingLeft) - origin;
    const marker = {marker: s.listStyleType, number: li.value,
                    numberRoom: numberRuler.measureText(`${li.value}. `).width, markerColor: s.color};
    // A marker PowerPoint is handed as letters is a dot or a square from Arial, as its own
    // markers are, and a space in Arial wide enough to make up the marker's room.
    numberRuler.font = `${s.fontSize} Arial`;
    marker.arial = Object.fromEntries(['•', '◦', '▪', ' '].map((letter) => [letter, numberRuler.measureText(letter).width]));
    let para;
    if (li.querySelector(':scope > .hang')) {
      const pieces = [{first: textLeft, left: textLeft, nodes: []}];
      hangPieces(li, pieces[0], pieces, textLeft, origin);
      const kept = pieces.filter((piece) => piece.nodes.some((n) => n.nodeType === 1 || n.textContent.trim() !== ''));
      kept.forEach((piece, index) => {
        para = Object.assign(paraOf(li, level, index === 0 ? parseFloat(s.marginTop) || 0 : 0, piece.nodes),
                             index === 0 ? marker : {marker: 'none'},
                             {firstLine: piece.first - piece.left, textLeft: piece.left, hang: true});
        if (index < kept.length - 1) para.marginBottom = 0;
        out.push(para);
      });
    } else {
      para = Object.assign(paraOf(li, level, parseFloat(s.marginTop) || 0), marker, {
        firstLine: parseFloat(s.textIndent) || 0, textLeft});
      out.push(para);
    }
    const subs = [...li.children].filter((child) => /^(ul|ol)$/i.test(child.tagName));
    if (!subs.length) continue;
    // On the page an item's gap under it comes after its sub-items, and a sub-list's own top
    // margin stands between the item's text and its first sub-item. Laid out item by item,
    // the gap went under the item's text and nothing stood between the last sub-item and the
    // next item.
    para.marginBottom = 0;
    for (const sub of subs) {
      const start = out.length;
      listParas(sub, level + 1, out, root);
      if (out.length > start) out[start].marginTop = Math.max(out[start].marginTop, parseFloat(cs(sub).marginTop) || 0);
    }
    const last = out[out.length - 1];
    last.marginBottom = Math.max(last.marginBottom, parseFloat(s.marginBottom) || 0,
                                 ...subs.map((sub) => parseFloat(cs(sub).marginBottom) || 0));
  }
};
// Positioned children (a footer's page number and label) keep their own boxes too, and so
// does a figure: an inline <svg> is not a block, so a box holding one read as a leaf and
// the whole drawing came out as a line of text made of its own labels.
const FIGURE = /^(svg|canvas|video|img)$/;
// On a full-bleed page an inline block is a block too: a divider's capsule is one, and the
// page around it read as a single line made of the capsule's number and its label.
const INLINE_BLOCK = /^inline-(block|flex|grid|table)$/;
const hasBlockChild = (el) => Array.from(el.children).some((ch) => {
  const c = cs(ch);
  return BLOCKISH.test(c.display) || (fullBleed && INLINE_BLOCK.test(c.display))
    || c.position === 'absolute' || c.position === 'fixed' || FIGURE.test(ch.tagName.toLowerCase());
});
// Images in inline flow (a row of <img> in a div, default display:inline) are not block
// children, so their container reads as a leaf whose text is taken while the images are
// dropped. Each such image still needs its own picture frame.
// An <img> whose source is an svg is no image python-pptx can hold as it is; it goes as
// a shot, with the file itself riding along as the vector, the way an inline <svg> does.
const svgSource = (src) => /^data:image\/svg\+xml/i.test(src || '') || /\.svgz?(?:[?#]|$)/i.test(src || '');
const inlineImages = (el) => {
  for (const im of el.querySelectorAll('img')) {
    const ir = im.getBoundingClientRect();
    if (ir.width === 0 || ir.height === 0) continue;
    const src = im.getAttribute('src');
    if (svgSource(src)) items.push({kind: 'shot', rect: rel(ir), i: mark(im), svgFile: src});
    else items.push({kind: 'img', rect: rel(ir), src, i: mark(im)});
  }
};

const emit = (el) => {
  const tag = el.tagName.toLowerCase();
  if (tag === 'aside' || tag === 'script' || tag === 'style') return;
  const s = cs(el);
  if (s.display === 'none' || s.visibility === 'hidden') return;
  const r = el.getBoundingClientRect();
  if (r.width === 0 || r.height === 0) {
    // A wrapper that takes no room can still hold what is drawn: a scaled contents list sits
    // in one, and its items were skipped with it.
    if (fullBleed) for (const ch of el.children) emit(ch);
    return;
  }
  const rect = rel(r);
  const hasKatex = !!el.querySelector('.katex') || el.classList.contains('katex');
  const container = hasBlockChild(el);
  if (tag === 'img') {
    if (svgSource(el.getAttribute('src'))) {
      items.push({kind: 'shot', rect, i: mark(el), svgFile: el.getAttribute('src')});
      return;
    }
    // Where the picture is actually painted: object-fit decides how it sits in a box of
    // another shape, and taking the box alone stretched a tall figure across a wide one.
    items.push({kind: 'img', rect, src: el.getAttribute('src'), fit: s.objectFit,
                natural: [el.naturalWidth, el.naturalHeight], i: mark(el)});
    return;
  }
  // A block that holds math (a paragraph, a list, a table) is shot whole; a container
  // that merely has math somewhere inside descends so the rest stays editable.
  const leafBlock = !container || tag === 'table' || tag === 'ul' || tag === 'ol';
  if (tag === 'svg' || tag === 'canvas' || tag === 'video' || (hasKatex && leafBlock)) {
    // A self-contained inline <svg> (styles on its own tags, no external CSS) travels as
    // real vector so it stays sharp; the screenshot still rides along as the fallback for
    // viewers older than PowerPoint 2016. KaTeX is HTML, not one svg, so it stays raster.
    const item = {kind: 'shot', rect, i: mark(el)};
    if (tag === 'svg') item.svg = new XMLSerializer().serializeToString(standalone(el));
    items.push(item); return;
  }
  if (tag === 'table') {
    const rows = [];
    for (const tr of el.querySelectorAll('tr')) {
      const cells = [];
      for (const td of tr.children) {
        const s2 = cs(td);
        // A cell that spans says so, and the row carries its own height: a spanning cell is
        // as tall as the rows it covers, which is not the height of the row it starts in.
        // A cell's text sits inside its own padding, and a cell the page shows on one line stays
        // on one line: a narrow column of a wide table, filled to its edge, broke its number
        // over several lines under PowerPoint's own wider margins and pushed the table off the slide.
        const range = document.createRange();
        range.selectNodeContents(td);
        // A subscript sits lower than its line but overlaps it, so a line ends only where the
        // next box starts below the bottom of the boxes before it.
        let lines = 0, bottom = -Infinity;
        const boxes = [...range.getClientRects()].filter((b) => b.width > 0);
        for (const b of [...boxes].sort((a, b) => a.top - b.top)) {
          if (b.top >= bottom - 1) lines += 1;
          bottom = Math.max(bottom, b.bottom);
        }
        const textWidth = boxes.length ? Math.max(...boxes.map((b) => b.right)) - Math.min(...boxes.map((b) => b.left)) : 0;
        cells.push({rect: rel(td.getBoundingClientRect()),
                    colSpan: td.colSpan || 1, rowSpan: td.rowSpan || 1,
                    padding: [parseFloat(s2.paddingLeft) || 0, parseFloat(s2.paddingTop) || 0,
                              parseFloat(s2.paddingRight) || 0, parseFloat(s2.paddingBottom) || 0],
                    oneLine: lines <= 1, textWidth,
                    align: s2.textAlign, bg: s2.backgroundColor, para: paraOf(td, 0, 0),
                    borderBottom: [s2.borderBottomColor, parseFloat(s2.borderBottomWidth) || 0, s2.borderBottomStyle],
                    borderTop: [s2.borderTopColor, parseFloat(s2.borderTopWidth) || 0, s2.borderTopStyle],
                    borderLeft: [s2.borderLeftColor, parseFloat(s2.borderLeftWidth) || 0, s2.borderLeftStyle],
                    borderRight: [s2.borderRightColor, parseFloat(s2.borderRightWidth) || 0, s2.borderRightStyle]});
      }
      if (cells.length) rows.push({rect: rel(tr.getBoundingClientRect()), cells});
    }
    items.push({kind: 'table', rect, rows, i: mark(el)});
    return;
  }
  // On a full-bleed page a list is taken item by item where each is drawn: its numbers are
  // the skin's, which a list box would replace with PowerPoint's own.
  if ((tag === 'ul' || tag === 'ol') && !fullBleed) {
    const paras = [];
    listParas(el, 0, paras);
    items.push({kind: 'text', rect, paras, list: tag, i: mark(el)});
    return;
  }
  if (painted(s)) {
    // Sizes as drawn: a scaled contents list draws its rings and their lines smaller than the
    // style says, and a radius given in percent is a share of the box.
    const scale = el.offsetWidth > 0 ? r.width / el.offsetWidth : 1;
    const side = (name) => [s['border' + name + 'Color'], s['border' + name + 'Style'] === 'none' ? 0 : (parseFloat(s['border' + name + 'Width']) || 0) * scale];
    const radius = /%$/.test(s.borderTopLeftRadius)
      ? parseFloat(s.borderTopLeftRadius) / 100 * Math.min(r.width, r.height)
      : (parseFloat(s.borderTopLeftRadius) || 0) * scale;
    // On a full-bleed page a shape inside the content area, a ring, a bar, a capsule or a rule,
    // comes over as a shape of its own, which the picture under it leaves out, so it can be
    // moved. The chrome outside that area, the page's ground and the footer bar, stays in the
    // picture as it does on a body page.
    const lifted = fullBleed && el.closest('[data-layout-guard]') !== null;
    const panel = {kind: 'panel', rect, bg: s.backgroundColor, radius, lifted,
                   borders: {top: side('Top'), right: side('Right'), bottom: side('Bottom'), left: side('Left')}, i: mark(el)};
    items.push(panel);
    if (!container) {
      inlineImages(el);
      const para = paraOf(el, 0, 0);
      // A lifted shape holding only text, a number in its ring, carries the text itself, so
      // the two move together and the text sits where the shape centres it.
      if (para.runs.length && lifted) {
        panel.paras = [para];
        panel.pad = ['Top', 'Right', 'Bottom', 'Left'].map((name) =>
          ((parseFloat(s['border' + name + 'Width']) || 0) + (parseFloat(s['padding' + name]) || 0)) * scale);
        return;
      }
      if (para.runs.length) items.push({kind: 'text', rect: [rect[0] + (parseFloat(s.paddingLeft) || 0), rect[1] + (parseFloat(s.paddingTop) || 0),
        rect[2] - (parseFloat(s.paddingLeft) || 0) - (parseFloat(s.paddingRight) || 0), rect[3] - (parseFloat(s.paddingTop) || 0) - (parseFloat(s.paddingBottom) || 0)],
        paras: [para], list: null, i: mark(el)});
      return;
    }
  }
  if (container) {
    // Words written straight into a container, beside its blocks, belong to no child: on a
    // full-bleed page they go into a span of their own, so they are taken too.
    if (fullBleed) {
      for (const node of Array.from(el.childNodes)) {
        if (node.nodeType !== 3 || node.textContent.trim() === '') continue;
        const span = document.createElement('span');
        node.replaceWith(span);
        span.appendChild(node);
      }
    }
    for (const ch of el.children) emit(ch);
    return;
  }
  inlineImages(el);
  const para = paraOf(el, 0, 0);
  if (para.runs.length) items.push({kind: 'text', rect, paras: [para], list: null, i: mark(el)});
};

const body = page.querySelector('.body');
const titleEl = page.querySelector('.tbar h2');
const title = (titleEl || {}).textContent || '';
// The chrome (title bar, footer, corner logos) bakes into the slide background so it
// cannot be grabbed; only the body's own blocks, tagged here, stay as editable shapes laid
// over it. The bar's title is an exception: the deck is edited per page by its title, so
// the words come back as a text box while the bar stays baked.
for (const ch of page.children) {
  if (ch === body || ch.classList.contains('script-block')) continue;
  emit(ch);
}
// The page number comes back too: baked into the picture it could not be corrected
// when slides were added, moved or removed.
const lift = (el, extra) => {
  const marked = el === null ? null : el.getAttribute('data-pptx-index');
  const item = marked === null ? undefined : items.find((it) => String(it.i) === marked && it.kind === 'text');
  if (item) Object.assign(item, {body: true}, extra);
};
lift(titleEl, {heading: true});
lift(page.querySelector('.pageno'), {pageno: true});
const chromeCount = items.length;
if (body) for (const ch of body.children) emit(ch);
for (let k = chromeCount; k < items.length; k++) items[k].body = true;
// A reference line is a box as wide as its words, and PowerPoint, setting the same face a
// little wider, broke its last word onto a line of its own. Each line reaches to the
// slide's right edge instead, where the body leaves nothing; the text box adds 6px of its own.
const refs = body && body.querySelector(':scope > .refs');
if (refs) for (const line of refs.children) {
  const marked = line.getAttribute('data-pptx-index');
  const item = items.find((it) => it.kind === 'text' && String(it.i) === marked);
  if (item) item.rect[2] = pr.width - item.rect[0] - 6;
}
// A footnote ends at the right edge of the body or of its column, as wide as its words, and is
// widened by up to 24px into the room at its right, the body's margin or the 36px between the
// columns of two, where a footnote in the left column stops 6px short of the right column's
// text boxes. It never reaches past the slide.
if (body) for (const note of body.querySelectorAll('.footnote')) {
  const marked = note.getAttribute('data-pptx-index');
  const item = items.find((it) => it.kind === 'text' && String(it.i) === marked);
  if (item) item.rect[2] += Math.max(0, Math.min(24, pr.width - 6 - item.rect[0] - item.rect[2]));
}
// On a full-bleed page a line of text goes where its letters are drawn and does not wrap: a
// number centred in a ring by the ring's own layout came out at the ring's left edge, and
// PowerPoint's letters, a little wider, broke a label in two. Its alignment is read from
// where the letters sit in their box. A scaled list is measured as drawn, so its sizes take
// the scale too. Text of several lines keeps its block and wraps in it. A shape carrying its
// text keeps its own box, and its text takes the scale and the alignment only.
const place = (item) => {
  const el = page.querySelector('[data-pptx-index="' + item.i + '"]');
  if (el === null || !item.paras || item.paras.length !== 1) return;
  const box = el.getBoundingClientRect();
  const scale = el.offsetWidth > 0 ? box.width / el.offsetWidth : 1;
  if (Math.abs(scale - 1) > 0.01) {
    for (const para of item.paras) {
      para.size *= scale; para.marginTop *= scale; para.marginBottom *= scale;
      for (const run of para.runs) run.size *= scale;
    }
  }
  const range = document.createRange();
  range.selectNodeContents(el);
  const lines = Array.from(range.getClientRects()).filter((r) => r.width > 0 && r.height > 0);
  if (lines.length === 0) return;
  const top = Math.min(...lines.map((r) => r.top)), bottom = Math.max(...lines.map((r) => r.bottom));
  if (bottom - top > 1.5 * Math.max(...lines.map((r) => r.height))) return;
  const left = Math.min(...lines.map((r) => r.left)), right = Math.max(...lines.map((r) => r.right));
  const s = cs(el);
  const inner = [box.left + (parseFloat(s.borderLeftWidth) + parseFloat(s.paddingLeft)) * scale,
                 box.right - (parseFloat(s.borderRightWidth) + parseFloat(s.paddingRight)) * scale];
  const para = item.paras[0];
  if (right - left < inner[1] - inner[0] - 4) {
    if (Math.abs((left + right) / 2 - (inner[0] + inner[1]) / 2) < 2) para.align = 'center';
    else if (Math.abs(right - inner[1]) < 2) para.align = 'right';
    else para.align = 'left';
  }
  item.nowrap = true;
  if (item.kind === 'text') item.rect = [left - pr.left, top - pr.top, right - left, bottom - top];
};
if (fullBleed) for (const item of items) if (item.kind === 'text' || item.lifted) place(item);
return {title: title.trim(), hasBody: !!body, kind, items};
"""

# The box of a whole page, in the document's pixels, once it is scrolled into view.
JS_PAGE = """
const page = document.querySelectorAll('section.page')[arguments[0]];
page.scrollIntoView();
const box = page.getBoundingClientRect();
return [box.left + scrollX, box.top + scrollY, box.width, box.height];
"""

# Marks restart at 0 on every page, so the lookup stays inside the page being exported;
# a document-wide search returned an earlier page's element and its picture was
# stretched into this page's box.
JS_ELEMENT = """
const page = document.querySelectorAll('section.page')[arguments[0]];
const el = page.querySelector('[data-pptx-index="' + arguments[1] + '"]');
el.scrollIntoView({block: 'center'});
const box = el.getBoundingClientRect();
return [box.left + scrollX, box.top + scrollY, box.width, box.height];
"""


def _px(value: float):
    from pptx.util import Emu
    return Emu(int(round(value * EMU_PER_PX)))


def _rgb(css: str | None):
    from pptx.dml.color import RGBColor
    match = re.match(r"rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)", css or "")
    if not match or (match[4] is not None and float(match[4]) == 0):
        return None
    return RGBColor(int(match[1]), int(match[2]), int(match[3]))


def _set_font(run, name: str) -> None:
    from pptx.oxml.ns import qn
    run.font.name = name
    rPr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs"):
        element = rPr.find(qn(tag))
        if element is None:
            element = rPr.makeelement(qn(tag), {})
            rPr.append(element)
        element.set("typeface", name)


def _clear_bullet(pPr) -> None:
    from pptx.oxml.ns import qn
    for tag in ("a:buNone", "a:buChar", "a:buAutoNum", "a:buFont", "a:buClr"):
        for element in pPr.findall(qn(tag)):
            pPr.remove(element)


def _set_list_marker(p_xml, para: dict[str, Any], font: str) -> None:
    from pptx.oxml.ns import qn
    pPr = p_xml.get_or_add_pPr()
    marker = para["marker"]
    # The text starts where the page starts it, and the marker hangs in the room before it.
    pPr.set("marL", str(int(para["textLeft"] * EMU_PER_PX)))
    _clear_bullet(pPr)
    if marker == "none":
        # An item with no marker starts its first line where the page does: a list item
        # numbered by a callout hangs its later lines after the ring.
        pPr.set("indent", str(int(para["firstLine"] * EMU_PER_PX)))
        pPr.append(pPr.makeelement(qn("a:buNone"), {}))
        return
    if marker not in BULLETS and marker not in NUMBERS:
        raise ValueError(f'a list item marked "{marker}" has no PowerPoint marker; the export knows '
                         + ", ".join([*BULLETS, *NUMBERS, "none"]))
    # The browser gives a dot or a square room in proportion to the item's type, 14px beside
    # 17px text, so a large item's marker kept to 14px ran into its first letter, and a number
    # the width of the number, its point and a space.
    room = para["numberRoom"] if marker in NUMBERS else max(14, 0.82 * para["size"])
    if para.get("hang") and para["firstLine"] < 0:
        # An item whose lines after the first start under the words after its label. PowerPoint
        # sets the words after its own marker where the later lines start, and how far a tab
        # goes differs between readers, so the marker is written as the item's first letters:
        # a dot or a square with a space in Arial, whose widths are known, or the number, its
        # point and a space in the item's face, which is the room the page gives it.
        pPr.set("indent", str(int((para["firstLine"] - room) * EMU_PER_PX)))
        pPr.append(pPr.makeelement(qn("a:buNone"), {}))
        first = {**para["runs"][0], "chip": None, "link": None, "sup": False, "sub": False,
                 "bold": False, "italic": False, "spacing": 0, "mono": False}
        if marker in NUMBERS:
            letters = [{**first, "text": f'{para["number"]}. ', "color": para["markerColor"]}]
        else:
            dot, space = para["arial"][BULLETS[marker]], para["arial"][" "]
            letters = [{**first, "text": BULLETS[marker], "color": para["markerColor"], "face": "Arial"},
                       {**first, "text": " ", "face": "Arial", "size": para["size"] * max(0.0, room - dot) / space}]
        para["runs"] = [*letters, *para["runs"]]
        return
    pPr.set("indent", str(int(-room * EMU_PER_PX)))
    # The marker keeps the item's colour; PowerPoint otherwise takes its first run's, and a
    # callout opening the item turned the dot the callout's colour.
    colour = _rgb(para["markerColor"])
    if colour is not None:
        clr = pPr.makeelement(qn("a:buClr"), {})
        clr.append(clr.makeelement(qn("a:srgbClr"), {"val": str(colour)}))
        pPr.append(clr)
    if marker in BULLETS:
        # A dot or a square comes from Arial, which every reader has and which draws it at the
        # middle of the letters. The deck's CJK face draws it as a full-width ideograph, wider
        # than the marker's room, and a reader that lacks that face set it at the cap line.
        pPr.append(pPr.makeelement(qn("a:buFont"), {"typeface": "Arial"}))
        pPr.append(pPr.makeelement(qn("a:buChar"), {"char": BULLETS[marker]}))
        return
    pPr.append(pPr.makeelement(qn("a:buFont"), {"typeface": font}))
    pPr.append(pPr.makeelement(qn("a:buAutoNum"), {"type": NUMBERS[marker]}))


def _no_marker(p_xml) -> None:
    from pptx.oxml.ns import qn
    pPr = p_xml.get_or_add_pPr()
    pPr.set("marL", "0")
    pPr.set("indent", "0")
    _clear_bullet(pPr)
    pPr.append(pPr.makeelement(qn("a:buNone"), {}))


def _set_run_highlight(run, color) -> None:
    """An inline element's background becomes the run's highlight, the only inline background
    a pptx run has. It goes right after the fill so the rPr child order stays valid."""
    from pptx.oxml.ns import qn
    rPr = run._r.get_or_add_rPr()
    for existing in rPr.findall(qn("a:highlight")):
        rPr.remove(existing)
    highlight = rPr.makeelement(qn("a:highlight"), {})
    srgb = highlight.makeelement(qn("a:srgbClr"), {"val": str(color)})
    highlight.append(srgb)
    fill = rPr.find(qn("a:solidFill"))
    if fill is not None:
        fill.addnext(highlight)
    else:
        rPr.insert(0, highlight)


def _fill_paragraph(p, para: dict[str, Any], font: str,
                    space_before: float | None = None) -> None:
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Pt
    # Fixed line pitch in points: a percentage is taken against PowerPoint's own single
    # spacing, which is not the browser's, and the lines drift apart.
    p.line_spacing = Pt(para["lh"] * para["size"] * PT_PER_PX)
    gap = para["marginTop"] if space_before is None else space_before
    p.space_before = Pt(gap * PT_PER_PX) if gap else Pt(0)
    p.space_after = Pt(0)
    p.alignment = {"center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}.get(para["align"], PP_ALIGN.LEFT)
    if not para["runs"]:
        run = p.add_run()
        run.text = ""
        run.font.size = Pt(para["size"] * PT_PER_PX)
        _set_font(run, font)
        return
    for piece in para["runs"]:
        if piece["text"] == "\v":
            p.add_line_break()
            continue
        run = p.add_run()
        run.text = piece["text"]
        _set_font(run, piece.get("face") or (MONO_FONT if piece["mono"] else font))
        size = piece["size"] * PT_PER_PX
        if piece["sup"] or piece["sub"]:
            size *= 0.75
            run._r.get_or_add_rPr().set("baseline", "30000" if piece["sup"] else "-25000")
        run.font.size = Pt(size)
        # Kern at every size, the way the browser does; PowerPoint otherwise leaves small
        # text unkerned and the Latin words read looser than on the page.
        run._r.get_or_add_rPr().set("kern", "0")
        run.font.bold = bool(piece["bold"])
        run.font.italic = bool(piece["italic"])
        color = _rgb(piece["color"])
        if color is not None:
            run.font.color.rgb = color
        # Tracking: the run's spc is in 1/100 pt, from the DOM's px letter-spacing.
        spacing = piece.get("spacing") or 0
        if spacing:
            run._r.get_or_add_rPr().set("spc", str(int(round(spacing * PT_PER_PX * 100))))
        chip = _rgb(piece.get("chip")) if piece.get("chip") else None
        if chip is not None:
            _set_run_highlight(run, chip)
        if piece["link"]:
            run.hyperlink.address = piece["link"]


def _add_text(slide, item: dict[str, Any], font: str):
    from pptx.enum.text import MSO_ANCHOR
    from pptx.oxml.ns import qn
    x, y, w, h = item["rect"]
    if item.get("pageno"):
        # The box is as wide as the number it was measured on, and the field grows when a
        # slide moves: "9 / 20" become "10 / 20" wrapped in a box made for one digit. It
        # keeps its centre and gains room on both sides, and does not wrap.
        x, w = x - w, 3 * w
    # The box is 6px wider than the words' box on the page, room for PowerPoint's slightly wider
    # letters. Centred lines take that room half on each side, so their middle stays where the
    # page has it: taken at the right alone, a caption stood 3px right of its picture.
    if all(para["align"] == "center" for para in item["paras"]):
        x -= 3
    box = slide.shapes.add_textbox(_px(x), _px(y), _px(w + 6), _px(h))
    frame = box.text_frame
    frame.word_wrap = not (item.get("pageno") or item.get("nowrap"))
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    # Centre the text in its box: a multi-line block fills its box so this is a no-op, while
    # a single line in a line-height-taller box (a bar title) is centred instead of riding
    # its top with empty space below.
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    bodyPr = frame._txBody.find(qn("a:bodyPr"))
    for element in list(bodyPr):
        if element.tag in (qn("a:spAutoFit"), qn("a:normAutofit")):
            bodyPr.remove(element)
    previous_bottom = 0.0
    for index, para in enumerate(item["paras"]):
        p = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        if item["list"]:
            _set_list_marker(p._p, para, font)
        else:
            _no_marker(p._p)
        # Neighbouring margins collapse on the page, where the gap is the larger of the two;
        # in a text box they would add, so the collapse is done here and carried above the
        # paragraph. Spacing bullets with margin-bottom alone is the common case, and taking
        # only margin-top closed every gap in the list.
        gap = para["marginTop"] if index == 0 else max(previous_bottom, para["marginTop"])
        _fill_paragraph(p, para, font, space_before=gap)
        previous_bottom = para.get("marginBottom", 0)
    if item.get("pageno"):
        from pptx.enum.text import PP_ALIGN
        frame.paragraphs[0].alignment = PP_ALIGN.CENTER
        total = re.fullmatch(r"\d+\s*/\s*\d+", "".join(run.text for run in frame.paragraphs[0].runs))
        _slide_number_field(frame.paragraphs[0])
        if total:
            _as_placeholder(box, "Page total", "sldNum", sz="quarter", idx="12")
    if item.get("heading"):
        _as_placeholder(box, "Title", "title")
    return box


def _as_placeholder(box, name: str, kind: str, **attributes: str) -> None:
    """The text box as its layout's placeholder of *kind*. What the master would give a placeholder
    and a text box does not have, shrinking its text to fit, is switched off."""
    from pptx.oxml.ns import qn
    non_visual = box._element.nvSpPr
    non_visual.cNvSpPr.attrib.pop("txBox")
    holder = non_visual.nvPr.get_or_add_ph()
    for key, value in {"type": kind, **attributes}.items():
        holder.set(key, value)
    box.name = name
    body = box.text_frame._txBody.find(qn("a:bodyPr"))
    body.append(body.makeelement(qn("a:noAutofit"), {}))


def _slide_number_field(p) -> None:
    """Turn the leading number of a page number ("3 / 20") into the slide-number field
    PowerPoint and LibreOffice recompute from the slide's position; the digits written
    here are only the cached value. The rest of the text stays a plain run. An appendix
    label ("A1 / A3") starts with no number, and a field would count the whole deck
    rather than the appendix, so it stays text."""
    import uuid
    from lxml import etree
    from pptx.oxml.ns import qn
    runs = p._p.findall(qn("a:r"))
    if not runs:
        return
    first = runs[0]
    text = first.find(qn("a:t"))
    match = re.fullmatch(r"(\d+)(.*)", text.text or "", re.DOTALL)
    if match is None:
        return
    field = etree.Element(qn("a:fld"), id="{" + str(uuid.uuid4()).upper() + "}", type="slidenum")
    properties = first.find(qn("a:rPr"))
    if properties is not None:
        field.append(copy.deepcopy(properties))
    etree.SubElement(field, qn("a:t")).text = match[1]
    first.addprevious(field)
    if match[2]:
        text.text = match[2]
    else:
        p._p.remove(first)


def _wider(current, other):
    """Of the two lines a pair of cells asks for along their shared edge, the one drawn."""
    if other is None or other[1] <= 0 or other[2] == "none":
        return current
    if current is None or other[1] > current[1]:
        return other
    return current


def _set_cell_borders(cell, top, bottom, left=None, right=None) -> None:
    """Each side: (css color, width px, style) from the DOM, or None for no line."""
    from pptx.oxml.ns import qn
    tcPr = cell._tc.get_or_add_tcPr()
    for tag, spec in (("a:lnL", left), ("a:lnR", right), ("a:lnT", top), ("a:lnB", bottom)):
        for element in tcPr.findall(qn(tag)):
            tcPr.remove(element)
        line = tcPr.makeelement(qn(tag), {})
        color = _rgb(spec[0]) if spec and spec[1] > 0 and spec[2] != "none" else None
        if color is None:
            line.set("w", "0")
            line.append(line.makeelement(qn("a:noFill"), {}))
        else:
            line.set("w", str(int(spec[1] * 12700)))
            fill = line.makeelement(qn("a:solidFill"), {})
            fill.append(fill.makeelement(qn("a:srgbClr"), {"val": str(color)}))
            line.append(fill)
        tcPr.append(line)


def _add_table(slide, item: dict[str, Any], font: str) -> None:
    from pptx.enum.text import MSO_ANCHOR
    from pptx.oxml.ns import qn
    from pptx.util import Emu
    rows = item["rows"]
    n_rows = len(rows)
    x, y, w, h = item["rect"]
    spans = {id(source): source["colSpan"] for row in rows for source in row["cells"]}

    # A row holds one cell per slot it still has free, not one per column: a cell above it
    # spanning down, or one before it spanning across, has already taken the rest. Filling by
    # position in the row put a header group over the wrong columns and left the far side of
    # the row empty. Each slot records the cell it belongs to and whether it starts there.
    def place(n_cols):
        owner = [[None] * n_cols for _ in range(n_rows)]
        widths = [None] * n_cols
        placed = []
        for row_index, row in enumerate(rows):
            col = 0
            for source in row["cells"]:
                while col < n_cols and owner[row_index][col] is not None:
                    col += 1
                if col >= n_cols:
                    break
                reach_rows = min(source["rowSpan"], n_rows - row_index)
                reach_cols = min(spans[id(source)], n_cols - col)
                for down in range(reach_rows):
                    for across in range(reach_cols):
                        owner[row_index + down][col + across] = (source, down == 0 and across == 0)
                if spans[id(source)] == 1:
                    widths[col] = source["rect"][2]
                placed.append((row_index, col, reach_rows, reach_cols, source))
                col += spans[id(source)]
        spare = max(0.0, w - sum(width for width in widths if width is not None))
        unknown = sum(1 for width in widths if width is None)
        return owner, [width if width is not None else spare / unknown for width in widths], placed

    # A colspan past the table's last column makes columns the page draws at no width, as
    # a group row written with colspan="13" over nine columns does. In the slide each was a
    # column of empty cells at the default text size, and every row grew to hold them. Those
    # columns are dropped and the spans over them shortened.
    n_cols = max(sum(cell["colSpan"] for cell in row["cells"]) for row in rows)
    owner, widths, placed = place(n_cols)
    dead = {col for col in range(n_cols) if widths[col] < 0.5}
    if dead and len(dead) < n_cols:
        for _, col, _, reach_cols, source in placed:
            spans[id(source)] = max(1, spans[id(source)] - len(dead & set(range(col, col + reach_cols))))
        n_cols -= len(dead)
        owner, widths, placed = place(n_cols)
    graphic = slide.shapes.add_table(n_rows, n_cols, _px(x), _px(y), _px(w), _px(h))
    table = graphic.table
    tblPr = table._tbl.tblPr
    tblPr.set("firstRow", "0")
    tblPr.set("bandRow", "0")
    style = tblPr.find(qn("a:tableStyleId"))
    if style is not None:
        # No Style, No Grid: the style adds nothing, so the per-cell borders read from the
        # DOM are the only lines. The Table Grid style drew a full grid over them in PowerPoint.
        style.text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"
    # Two cells meet along one edge and the page draws a single line there. Writing each cell
    # its own four sides left one of a pair asking for a line where the other asked for none,
    # and the slots a spanning cell covers asked for nothing at all, so a reader that draws
    # each slot of the grid in turn broke the line into pieces. The edges are settled once,
    # here, and every slot reads its four sides back off them.
    horizontal, vertical = {}, {}
    for row_index, col, reach_rows, reach_cols, source in placed:
        for across in range(reach_cols):
            above, below = (row_index, col + across), (row_index + reach_rows, col + across)
            horizontal[above] = _wider(horizontal.get(above), source["borderTop"])
            horizontal[below] = _wider(horizontal.get(below), source["borderBottom"])
        for down in range(reach_rows):
            before, after = (row_index + down, col), (row_index + down, col + reach_cols)
            vertical[before] = _wider(vertical.get(before), source["borderLeft"])
            vertical[after] = _wider(vertical.get(after), source["borderRight"])
    for col in range(n_cols):
        table.columns[col].width = _px(widths[col])
    for row_index, row in enumerate(rows):
        table.rows[row_index].height = _px(row["rect"][3])
    reach = {(row_index, col): (reach_rows, reach_cols)
             for row_index, col, reach_rows, reach_cols, _ in placed}
    span_width = {id(source): sum(widths[col:col + reach_cols]) for _, col, _, reach_cols, source in placed}
    for row_index, col, reach_rows, reach_cols, source in placed:
        if reach_rows > 1 or reach_cols > 1:
            table.cell(row_index, col).merge(
                table.cell(row_index + reach_rows - 1, col + reach_cols - 1))
    for row_index in range(n_rows):
        for col in range(n_cols):
            slot = owner[row_index][col]
            source = None if slot is None else slot[0]
            starts = slot is not None and slot[1]
            cell = table.cell(row_index, col)
            if source is not None:
                left, top, right, bottom = source["padding"]
                # A table the page sets to its contents leaves a one-line cell no room past its
                # words: a column of "12" was 16.7px inside its padding for 16.7px of digits,
                # and PowerPoint, whose words run a little wider, broke it into "1" over "2".
                # Such a cell lends its words up to most of its side padding, so they have
                # TEXT_SLACK more room than the page measured.
                if source["oneLine"]:
                    inside = span_width[id(source)] - left - right
                    short = source["textWidth"] * TEXT_SLACK[0] + TEXT_SLACK[1] - inside
                    if short > 0:
                        give = min(short, (left + right) * 0.8)
                        left, right = left - give / 2, right - give / 2
                cell.margin_left, cell.margin_top = Emu(int(left * EMU_PER_PX)), Emu(int(top * EMU_PER_PX))
                cell.margin_right, cell.margin_bottom = Emu(int(right * EMU_PER_PX)), Emu(int(bottom * EMU_PER_PX))
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            # A cell that starts a span is drawn over all of it, so its far sides are the
            # span's; a slot it covers is drawn on its own and takes the sides it sits on.
            down, across = reach[(row_index, col)] if starts else (1, 1)
            # Borders go in before the fill: the schema orders lnL/R/T/B ahead of the fill,
            # and PowerPoint drops borders that come after it (LibreOffice tolerates them).
            _set_cell_borders(cell,
                              horizontal.get((row_index, col)),
                              horizontal.get((row_index + down, col)),
                              vertical.get((row_index, col)),
                              vertical.get((row_index, col + across)))
            background = _rgb(source["bg"]) if source is not None else None
            if background is None:
                cell.fill.background()
            else:
                cell.fill.solid()
                cell.fill.fore_color.rgb = background
            if not starts:
                continue
            frame = cell.text_frame
            frame.word_wrap = not source["oneLine"]
            _fill_paragraph(frame.paragraphs[0], source["para"], font)


def _alpha(color_format, css: str | None) -> None:
    """A colour's transparency, which RGB alone drops: a capsule tinted at 6% white came out
    solid white."""
    from pptx.oxml.ns import qn
    match = re.match(r"rgba\([^)]*,\s*([\d.]+)\)", css or "")
    if match is None or float(match[1]) >= 1:
        return
    srgb = color_format._xFill.find(qn("a:srgbClr"))
    srgb.append(srgb.makeelement(qn("a:alpha"), {"val": str(int(round(float(match[1]) * 100000)))}))


def _add_panel(slide, item: dict[str, Any], font: str) -> None:
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR
    from pptx.util import Pt
    x, y, w, h = item["rect"]
    borders = item["borders"]
    sides = {name: (_rgb(color), width, color) for name, (color, width) in borders.items()}
    drawn = {name: value for name, value in sides.items() if value[0] is not None and value[1] > 0}
    uniform = len(drawn) == 4 and len({value for value in drawn.values()}) == 1
    background = _rgb(item["bg"])
    if background is not None or uniform or item.get("paras"):
        # A box rounded at half its side all round is a circle, and is drawn as one.
        circle = abs(w - h) <= 1 and item["radius"] * 2 >= min(w, h) - 1
        kind = (MSO_SHAPE.OVAL if circle else MSO_SHAPE.ROUNDED_RECTANGLE if item["radius"] > 0
                else MSO_SHAPE.RECTANGLE)
        # A border lies inside the box, and a line is drawn centred on the shape's edge, so the
        # shape is drawn half a line inside the box: drawn on the box itself, a ring came out a
        # line wider than the page's.
        inset = next(iter(drawn.values()))[1] / 2 if uniform else 0
        shape = slide.shapes.add_shape(kind, _px(x + inset), _px(y + inset), _px(w - 2 * inset), _px(h - 2 * inset))
        if item["radius"] > 0 and not circle:
            shape.adjustments[0] = min(0.5, item["radius"] / min(w, h))
        shape.shadow.inherit = False
        if background is None:
            shape.fill.background()
        else:
            shape.fill.solid()
            shape.fill.fore_color.rgb = background
            _alpha(shape.fill.fore_color, item["bg"])
        if uniform:
            color, width, css = next(iter(drawn.values()))
            shape.line.color.rgb = color
            _alpha(shape.line.color, css)
            shape.line.width = Pt(width * PT_PER_PX)
        else:
            shape.line.fill.background()
        if item.get("paras"):
            # The text the shape holds, a number in its ring: set in the shape's middle and
            # within its border and padding, it stays there wherever the shape goes.
            frame = shape.text_frame
            frame.word_wrap = not item.get("nowrap")
            top, right, bottom, left = (max(0.0, pad - inset) for pad in item["pad"])
            frame.margin_top, frame.margin_right = _px(top), _px(right)
            frame.margin_bottom, frame.margin_left = _px(bottom), _px(left)
            frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            _no_marker(frame.paragraphs[0]._p)
            _fill_paragraph(frame.paragraphs[0], item["paras"][0], font, space_before=0)
    if uniform:
        return
    # Partial borders (a rule under a header row, an accent bar on the left) are drawn as
    # thin rectangles on the sides that have them.
    for name, (color, width, css) in drawn.items():
        if name == "top":
            box = (x, y, w, width)
        elif name == "bottom":
            box = (x, y + h - width, w, width)
        elif name == "left":
            box = (x, y, width, h)
        else:
            box = (x + w - width, y, width, h)
        rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, _px(box[0]), _px(box[1]), _px(box[2]), _px(box[3]))
        rule.shadow.inherit = False
        rule.fill.solid()
        rule.fill.fore_color.rgb = color
        _alpha(rule.fill.fore_color, css)
        rule.line.fill.background()


def _add_picture(slide, data: bytes, rect: list[float]):
    x, y, w, h = rect
    return slide.shapes.add_picture(io.BytesIO(data), _px(x), _px(y), _px(w), _px(h))


def _painted_rect(rect: list[float], natural: list[float] | None, fit: str | None) -> list[float]:
    """Where inside its box the picture is actually painted.

    A box of another shape than the picture does not stretch it unless the page says so:
    contain fits it inside and centres it, leaving a band on two sides. Reading the box
    alone put a tall figure across a wide one.
    """
    x, y, w, h = rect
    if not natural or fit not in ("contain", "scale-down") or w <= 0 or h <= 0:
        return rect
    natural_width, natural_height = natural
    if not natural_width or not natural_height:
        return rect
    scale = min(w / natural_width, h / natural_height)
    if fit == "scale-down":
        scale = min(scale, 1.0)
    width = natural_width * scale
    height = natural_height * scale
    # object-position defaults to the centre, which is what every figure in the templates uses.
    return [x + (w - width) / 2, y + (h - height) / 2, width, height]


def _crop_to_cover(picture, rect: list[float], natural: list[float] | None) -> None:
    """cover fills the box and the rest is cut off, so the picture carries the same crop."""
    if not natural:
        return
    natural_width, natural_height = natural
    if not natural_width or not natural_height:
        return
    _, _, w, h = rect
    scale = max(w / natural_width, h / natural_height)
    width = natural_width * scale
    height = natural_height * scale
    if width > w:
        picture.crop_left = picture.crop_right = (width - w) / width / 2
    if height > h:
        picture.crop_top = picture.crop_bottom = (height - h) / height / 2


def _set_slide_background(slide, png: bytes) -> None:
    """Put a full-page screenshot in as the slide's background fill, not a floating picture,
    so it fills the slide and the mouse cannot grab or move it."""
    from lxml import etree
    from pptx.oxml.ns import qn

    _, rid = slide.part.get_or_add_image_part(io.BytesIO(png))
    c_sld = slide._element.find(qn("p:cSld"))
    bg = c_sld.makeelement(qn("p:bg"), {})
    bg_pr = etree.SubElement(bg, qn("p:bgPr"))
    blip_fill = etree.SubElement(bg_pr, qn("a:blipFill"))
    etree.SubElement(blip_fill, qn("a:blip")).set(qn("r:embed"), rid)
    etree.SubElement(etree.SubElement(blip_fill, qn("a:stretch")), qn("a:fillRect"))
    etree.SubElement(bg_pr, qn("a:effectLst"))
    c_sld.insert(0, bg)


# PowerPoint 2016+ keeps a picture vector when the blip references an SVG through this
# extension; the blip's own r:embed stays the raster fallback for older viewers.
SVG_EXT_URI = "{96DAC541-7B7A-43D3-8B79-37D633B846F1}"
SVG_NS = "http://schemas.microsoft.com/office/drawing/2016/SVG/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _normalize_svg(svg: bytes, width_px: float, height_px: float, font: str) -> bytes:
    """Match the SVG's viewBox aspect to the picture frame so PowerPoint, which fills the
    frame, does not stretch the drawing. The browser letterboxes (preserveAspectRatio meet);
    the viewBox is widened or heightened symmetrically to carry that same empty margin, so
    the drawing keeps its shape and stays centred. The deck font is named on the root so its
    <text> keeps the browser's metrics: an inline <svg> inherits the page font through CSS,
    but a standalone one carries no CSS, and PowerPoint would substitute a wider face and push
    labels over the drawing."""
    from lxml import etree

    root = etree.fromstring(svg)
    if root.get("font-family") is None:
        root.set("font-family", font)
    view_box = root.get("viewBox") or root.get("viewbox")
    if view_box:
        min_x, min_y, vb_w, vb_h = (float(value) for value in view_box.replace(",", " ").split())
        if vb_w > 0 and vb_h > 0 and width_px > 0 and height_px > 0:
            frame = width_px / height_px
            drawing = vb_w / vb_h
            if drawing < frame:
                widened = vb_h * frame
                min_x -= (widened - vb_w) / 2
                vb_w = widened
            elif drawing > frame:
                heightened = vb_w / frame
                min_y -= (heightened - vb_h) / 2
                vb_h = heightened
            root.set("viewBox", f"{min_x:.3f} {min_y:.3f} {vb_w:.3f} {vb_h:.3f}")
    root.attrib.pop("viewbox", None)
    root.set("preserveAspectRatio", "xMidYMid meet")
    root.set("width", f"{width_px:.2f}")
    root.set("height", f"{height_px:.2f}")
    root.attrib.pop("style", None)  # width:100%/max-height would fight the frame size
    return etree.tostring(root)


def _add_svg_picture(slide, png: bytes, svg: bytes, rect: list[float]) -> None:
    from lxml import etree
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.opc.package import Part
    from pptx.oxml.ns import qn

    picture = _add_picture(slide, png, rect)
    package = slide.part.package
    part = Part(package.next_partname("/ppt/media/image%d.svg"), "image/svg+xml", package, svg)
    rid = slide.part.relate_to(part, RT.IMAGE)
    blip = picture._element.blipFill.blip
    ext_list = blip.find(qn("a:extLst"))
    if ext_list is None:
        ext_list = etree.SubElement(blip, qn("a:extLst"))
    ext = etree.SubElement(ext_list, qn("a:ext"))
    ext.set("uri", SVG_EXT_URI)
    svg_blip = etree.SubElement(ext, f"{{{SVG_NS}}}svgBlip")
    svg_blip.set(f"{{{R_NS}}}embed", rid)


def _add_notes(slide, lines: list[str]) -> None:
    """The speaker script, where PowerPoint shows it while the deck is being presented.

    A deck's own script blocks are hidden in the slide show and left out of print, so
    without this the pptx is the one copy of the deck that has lost them.
    """
    if not lines:
        return
    frame = slide.notes_slide.notes_text_frame
    frame.text = lines[0]
    for line in lines[1:]:
        frame.add_paragraph().text = line


def _set_up_layout(layout, kind: str) -> None:
    """One of the default layouts, emptied and named for a kind of page."""
    element = layout._element
    for attribute in ("type", "preserve"):
        element.attrib.pop(attribute, None)
    element.set("userDrawn", "1")
    element.cSld.set("name", kind)
    for shape in list(layout.shapes):
        shape._element.getparent().remove(shape._element)


def _layout_placeholder(layout, shape) -> None:
    """A slide's title or page number as its layout's placeholder, in the same place. Its look is
    the placeholder's own list style, which a new slide's empty title is typed in; the title is
    left empty."""
    from pptx.oxml.ns import qn
    element = copy.deepcopy(shape._element)
    paragraph = element.txBody.find(qn("a:p"))
    level = copy.deepcopy(paragraph.find(qn("a:pPr")))
    level.tag = qn("a:lvl1pPr")
    look = copy.deepcopy(paragraph.find(f"*/{qn('a:rPr')}"))
    look.tag = qn("a:defRPr")
    # A link is the slide's own relationship, which the layout does not have.
    for link in look.findall(qn("a:hlinkClick")):
        look.remove(link)
    level.append(look)
    element.txBody.find(qn("a:lstStyle")).append(level)
    if element.nvSpPr.nvPr.ph.get("type") == "title":
        for child in list(paragraph):
            paragraph.remove(child)
    layout.shapes._spTree.append(element)


def _same_ground(one: bytes, other: bytes) -> bool:
    """Whether two page pictures show the same ground. Chrome smooths an edge a little another
    way from page to page, up to 8 of 255 over a 6x6 block in decks that were measured."""
    from PIL import Image, ImageChops
    pictures = [Image.open(io.BytesIO(data)).convert("RGB") for data in (one, other)]
    difference = ImageChops.difference(*pictures).reduce(2 * DPR)
    return max(high for _, high in difference.getextrema()) <= 16


REL_FONT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/font"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
FACE_KINDS = ("regular", "bold", "italic", "boldItalic")


def _embed_unicodes() -> set[int]:
    keep = set(range(0x20, 0x7F)) | set(range(0xA0, 0x100)) | set(range(0x370, 0x400))
    keep |= set(range(0x2000, 0x2070)) | set(range(0x2190, 0x2300))
    keep |= set(range(0x2460, 0x2500)) | set(range(0x25A0, 0x2600)) | set(range(0x3000, 0x3040))
    keep |= set(range(0x3130, 0x3190))  # Hangul compatibility Jamo
    keep |= set(range(0xAC00, 0xD7A4))  # every Hangul syllable
    keep |= set(range(0xFF00, 0xFF60))
    return keep


def _subset_ttf(path: Path) -> bytes:
    from fontTools import subset
    from fontTools.ttLib import TTFont
    font = TTFont(str(path))
    if "glyf" not in font:
        raise ValueError(f"{path}: not a TrueType-outline font (CFF); PowerPoint cannot embed it")
    if "fvar" in font:
        raise ValueError(f"{path}: variable font; a static instance is needed")
    if font["OS/2"].fsType & 0x0002:
        raise ValueError(f"{path}: fsType forbids embedding")
    options = subset.Options()
    options.layout_features = ["*"]
    options.name_IDs = ["*"]
    options.notdef_outline = True
    options.glyph_names = False
    options.hinting = True
    subsetter = subset.Subsetter(options=options)
    subsetter.populate(unicodes=_embed_unicodes())
    subsetter.subset(font)
    buffer = io.BytesIO()
    font.save(buffer)
    return buffer.getvalue()


def _ttf_to_eot(ttf: bytes) -> bytes:
    """Wrap TrueType data in an EOT 0x00020002 header without compression or XOR: the form
    PowerPoint reads from ppt/fonts/*.fntdata."""
    from fontTools.ttLib import TTFont
    font = TTFont(io.BytesIO(ttf))
    os2, head, name = font["OS/2"], font["head"], font["name"]
    family = name.getDebugName(1) or ""
    style = name.getDebugName(2) or ""
    version = name.getDebugName(5) or ""
    full = name.getDebugName(4) or family
    panose = bytes(getattr(os2.panose, f"b{key}") for key in (
        "FamilyType", "SerifStyle", "Weight", "Proportion", "Contrast",
        "StrokeVariation", "ArmStyle", "LetterForm", "Midline", "XHeight"))
    body = struct.pack("<II", 0x00020002, 0) + panose
    body += struct.pack("<BB", 1, 1 if head.macStyle & 2 else 0)
    body += struct.pack("<IHH", os2.usWeightClass, os2.fsType, 0x504C)
    body += struct.pack("<IIII", os2.ulUnicodeRange1, os2.ulUnicodeRange2, os2.ulUnicodeRange3, os2.ulUnicodeRange4)
    body += struct.pack("<II", getattr(os2, "ulCodePageRange1", 0), getattr(os2, "ulCodePageRange2", 0))
    body += struct.pack("<I", head.checkSumAdjustment) + struct.pack("<IIII", 0, 0, 0, 0)
    for text in (family, style, version, full):
        encoded = text.encode("utf-16-le")
        body += struct.pack("<HH", 0, len(encoded)) + encoded
    body += struct.pack("<HHI", 0, 0, 0)  # padding, root string (empty), root string checksum
    body += struct.pack("<I", 0)  # EUDC code page
    body += struct.pack("<HH", 0, 0)  # padding, signature (empty)
    body += struct.pack("<II", 0, 0)  # EUDC flags, EUDC font size
    return struct.pack("<II", 8 + len(body) + len(ttf), len(ttf)) + body + ttf


def _embedded_face(path: Path) -> bytes:
    """Subsetting a CJK face takes seconds, so the wrapped result is kept per source file
    (path, size, mtime) under the user's cache directory."""
    import hashlib
    stat = path.stat()
    key = hashlib.sha256(f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8")).hexdigest()
    cache = Path.home() / ".cache" / "html-mcp-web" / "pptx-fonts" / f"{key}.fntdata"
    if cache.is_file():
        return cache.read_bytes()
    data = _ttf_to_eot(_subset_ttf(path))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(data)
    return data


def embed_fonts(pptx_path: Path, family: str, faces: dict[str, Path]) -> None:
    """Add subset TrueType faces to a saved pptx as embedded fonts under `family`."""
    with zipfile.ZipFile(pptx_path) as archive:
        items = {name: archive.read(name) for name in archive.namelist()}
    content_types = items["[Content_Types].xml"].decode("utf-8")
    if 'Extension="fntdata"' not in content_types:
        content_types = content_types.replace(
            "</Types>", '<Default Extension="fntdata" ContentType="application/x-fontdata"/></Types>')
    rels = items["ppt/_rels/presentation.xml.rels"].decode("utf-8")
    next_id = max((int(value) for value in re.findall(r'Id="rId(\d+)"', rels)), default=0) + 1
    presentation = items["ppt/presentation.xml"].decode("utf-8")
    face_xml = ""
    part_number = 1
    for kind in (kind for kind in FACE_KINDS if kind in faces):
        # A template may carry embedded fonts of its own; their parts keep their names.
        while f"ppt/fonts/font{part_number}.fntdata" in items:
            part_number += 1
        part = f"ppt/fonts/font{part_number}.fntdata"
        items[part] = _embedded_face(faces[kind])
        rid = f"rId{next_id}"
        next_id += 1
        rels = rels.replace(
            "</Relationships>",
            f'<Relationship Id="{rid}" Type="{REL_FONT}" Target="fonts/font{part_number}.fntdata"/></Relationships>')
        face_xml += f'<p:{kind} r:id="{rid}"/>'
    entry = f'<p:embeddedFont><p:font typeface="{family}" pitchFamily="34" charset="-127"/>{face_xml}</p:embeddedFont>'
    if "<p:embeddedFontLst>" in presentation:
        # Keep the template's own entries; an earlier entry for this family gives way.
        presentation = re.sub(
            rf'<p:embeddedFont><p:font typeface="{re.escape(family)}"[^>]*/>.*?</p:embeddedFont>', "", presentation, flags=re.S)
        presentation = presentation.replace("</p:embeddedFontLst>", entry + "</p:embeddedFontLst>", 1)
    else:
        font_list = f"<p:embeddedFontLst>{entry}</p:embeddedFontLst>"
        # Schema order puts embeddedFontLst right after notesSz.
        anchor = re.search(r"<p:notesSz[^>]*/>", presentation)
        if anchor is None:
            raise ValueError("presentation.xml has no notesSz element")
        presentation = presentation[:anchor.end()] + font_list + presentation[anchor.end():]
    root = re.search(r"<p:presentation\b[^>]*>", presentation).group(0)
    if 'embedTrueTypeFonts="1"' not in root:
        presentation = presentation.replace("<p:presentation ", '<p:presentation embedTrueTypeFonts="1" ', 1)
        root = re.search(r"<p:presentation\b[^>]*>", presentation).group(0)
    if "xmlns:r=" not in root:
        presentation = presentation.replace("<p:presentation ", f'<p:presentation xmlns:r="{NS_R}" ', 1)
    items["[Content_Types].xml"] = content_types.encode("utf-8")
    items["ppt/_rels/presentation.xml.rels"] = rels.encode("utf-8")
    items["ppt/presentation.xml"] = presentation.encode("utf-8")
    with zipfile.ZipFile(pptx_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", items.pop("[Content_Types].xml"))
        for name, data in items.items():
            archive.writestr(name, data)


def _svg_file_text(src: str, project_dir: Path) -> str:
    """The svg an <img> points at, as text: a file inside the project, or a data URI."""
    if src.startswith("data:"):
        header, payload = src.split(",", 1)
        raw = base64.b64decode(payload) if ";base64" in header else urllib.parse.unquote_to_bytes(payload)
        return raw.decode("utf-8")
    from .config import resolve_on_disk

    source = resolve_on_disk(project_dir, src.split("?", 1)[0].split("#", 1)[0]).resolve()
    if not source.is_relative_to(project_dir.resolve()) or not source.is_file():
        raise FileNotFoundError(f"image {src!r} is not a file inside the project")
    return source.read_text(encoding="utf-8")


def load_pptx_config(skin_dir: Path | None) -> dict[str, Any]:
    if skin_dir is None or not (skin_dir / "skin.json").is_file():
        return {}
    config = json.loads((skin_dir / "skin.json").read_text(encoding="utf-8"))
    return dict(config.get("pptx", {}))


def export_pptx(html_url: str, out_path: Path, project_dir: Path, skin_dir: Path | None,
                keep_to: Sequence[str] = ()) -> dict[str, Any]:
    """The deck at *html_url* as the pptx *out_path*. With *keep_to* the browser loads nothing but it and what
    lies there (chrome.Page.keep_to)."""
    from pptx import Presentation

    from .chrome import chrome

    config = load_pptx_config(skin_dir)
    faces: dict[str, Path] = {}
    if "fonts" in config:
        faces = {kind: skin_dir / config["fonts"][kind] for kind in FACE_KINDS if kind in config["fonts"]}
        for kind, path in faces.items():
            if not path.is_file():
                raise FileNotFoundError(f"pptx font {kind!r}: {path} does not exist")
        font = config["fonts"]["family"]
    else:
        font = config.get("font", DEFAULT_FONT)

    with chrome("--window-size=1400,900", f"--force-device-scale-factor={DPR}") as client:
        if keep_to:
            client.keep_to(html_url, *keep_to)
        client.navigate(html_url)
        client.execute_script(JS_SETUP)
        for _ in range(100):
            if client.execute_script(JS_READY):
                break
            time.sleep(0.2)
        page_count = client.execute_script(JS_PAGES)
        if page_count == 0:
            raise ValueError("the artifact has no section.page")

        # Every skin renders the same way: the deck's own pages become the slides, so the
        # skin's look comes through its HTML and no skin carries a pptx of its own.
        prs = Presentation()
        prs.slide_width = _px(PAGE_WIDTH_PX)
        prs.slide_height = _px(PAGE_HEIGHT_PX)
        report = []
        # One layout for each kind of page, made of one of the default ones when the kind is
        # first met: its ground is that page's with what is the page's own hidden.
        spare = list(prs.slide_layouts)
        layouts, grounds, placeholders = {}, {}, {}

        def new_slide(index: int, kind: str):
            if kind not in layouts:
                layouts[kind] = spare.pop(0)
                _set_up_layout(layouts[kind], kind)
            return prs.slides.add_slide(layouts[kind])

        def set_ground(slide, index: int, kind: str) -> None:
            """The page as it stands now, under its shapes: the layout's where that is the same."""
            box = client.execute_script(JS_PAGE, [index])
            png = client.screenshot(box)
            if kind not in grounds:
                client.execute_script(JS_HIDE_OWN, [index])
                grounds[kind] = client.screenshot(box)
                _set_slide_background(layouts[kind], grounds[kind])
            if not _same_ground(png, grounds[kind]):
                _set_slide_background(slide, png)

        def add_text(slide, item: dict[str, Any], kind: str) -> None:
            box = _add_text(slide, item, font)
            if box.is_placeholder:
                placeholders.setdefault((kind, box.name), box)

        for index in range(page_count):
            info = client.execute_script(JS_EXTRACT, [index])
            script = client.execute_script(JS_SCRIPT, [index])
            kind = info["kind"]
            if not info["hasBody"]:
                slide = new_slide(index, kind)
                _add_notes(slide, script)
                # A full-bleed page's text becomes editable text boxes and the shapes of its
                # content area become shapes, in the page's order so each lies over what it
                # lay over. The picture under them keeps everything else, with their letters and
                # paint cleared, so none shows twice.
                overlaid = [item for item in info["items"]
                            if item["kind"] == "text" or (item["kind"] == "panel" and item["lifted"])]
                client.execute_script(JS_HIDE_TEXT, [
                    index, [item["i"] for item in overlaid if "paras" in item],
                    [item["i"] for item in overlaid if item["kind"] == "panel"]])
                set_ground(slide, index, kind)
                for item in overlaid:
                    if item["kind"] == "text":
                        add_text(slide, item, kind)
                    else:
                        _add_panel(slide, item, font)
                report.append({"page": index + 1, "title": info["title"], "shapes": len(overlaid),
                               "screenshot": True, "notes": len(script)})
                continue
            slide = new_slide(index, kind)
            _add_notes(slide, script)
            overlay = [item for item in info["items"] if item.get("body")]
            # An element screenshot (an svg, a KaTeX block) is taken while the element is
            # still visible; the body is then hidden so the chrome-only background does not
            # carry a second copy of what is about to become an editable shape over it.
            for item in overlay:
                if item["kind"] == "shot":
                    item["_shot"] = client.screenshot(client.execute_script(JS_ELEMENT, [index, item["i"]]))
            client.execute_script(JS_HIDE, [index, [item["i"] for item in overlay]])
            set_ground(slide, index, kind)
            for item in overlay:
                if item["kind"] == "text":
                    add_text(slide, item, kind)
                elif item["kind"] == "table":
                    _add_table(slide, item, font)
                elif item["kind"] == "panel":
                    _add_panel(slide, item, font)
                elif item["kind"] == "img":
                    src = item["src"] or ""
                    if src.startswith("data:"):
                        data = base64.b64decode(src.split(",", 1)[1])
                    else:
                        from .config import resolve_on_disk

                        source = resolve_on_disk(project_dir, src.split("?", 1)[0].split("#", 1)[0]).resolve()
                        if not source.is_relative_to(project_dir.resolve()) or not source.is_file():
                            raise FileNotFoundError(f"image {src!r} is not a file inside the project")
                        data = source.read_bytes()
                    fit = item.get("fit")
                    natural = item.get("natural")
                    picture = _add_picture(slide, data, _painted_rect(item["rect"], natural, fit))
                    if fit == "cover":
                        _crop_to_cover(picture, item["rect"], natural)
                else:
                    shot_bytes = item["_shot"]
                    if "svgFile" in item:
                        item["svg"] = _svg_file_text(item["svgFile"], project_dir)
                    if "svg" in item:
                        svg = _normalize_svg(item["svg"].encode("utf-8"), item["rect"][2], item["rect"][3], font)
                        _add_svg_picture(slide, shot_bytes, svg, item["rect"])
                    else:
                        _add_picture(slide, shot_bytes, item["rect"])
            report.append({"page": index + 1, "title": info["title"], "shapes": len(overlay),
                           "screenshot": True, "vector_svgs": sum(1 for item in overlay if "svg" in item),
                           "notes": len(script)})
        # Put on the layouts once every slide is made: a new slide takes a copy of its layout's
        # title placeholder, and these slides have theirs.
        for (kind, _), box in placeholders.items():
            _layout_placeholder(layouts[kind], box)
        for layout in spare:
            prs.slide_layouts.remove(layout)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    if faces:
        embed_fonts(out_path, font, faces)
    return {"path": str(out_path), "slides": len(prs.slides), "pages": report,
            "font": font, "embedded_faces": sorted(faces)}
