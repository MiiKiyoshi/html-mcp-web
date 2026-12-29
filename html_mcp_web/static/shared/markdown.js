// The words of a comment as the markdown an agent writes them: **bold**, *italic* and
// _italic_, `code`, links, fenced code blocks, lists, headings and tables, and TeX math between
// $ and $, or $$ and $$ for a formula set apart, drawn by KaTeX. Every line stays where it
// was written, blank lines too, and anything else is shown as written: a word with
// underscores, a*b*c, a path, a backslash, HTML, and a line of a suggestion that starts with
// − or +.
//
//   renderMarkdown(text)  the text drawn, as a DocumentFragment, for an element whose
//                         white-space is pre-wrap. Math shows as written until KaTeX has
//                         loaded, which happens once, the first time a text has math, and
//                         stays as written where KaTeX cannot read it.
//   renderWords(text)     the same words without their marks, line by line, for a one-glance
//                         preview: a bullet as •, a numbered item with its number, a table's
//                         row with | between its cells, and math drawn in the line, a formula
//                         set apart too
//
// Text with no markdown in it comes back as it was, as one text node.
//
// Shared by the review pages. It is written in tex-mcp-web, and scripts/share_page.py copies
// it to the others. A copy is never edited by hand.

import { h } from "./dom.js";

const FENCE = /^ {0,3}(`{3,}|~{3,})[^`]*$/;
const FENCE_END = /^ {0,3}(`{3,}|~{3,}) *$/;
// # to ###, drawn as a bold line. #### and a # with no space after it are words.
const HEADING = /^ {0,3}(#{1,3}) +(\S.*?)(?: +#+)? *$/;
// - or * and a space, or a number with . or ) and a space.
const ITEM = /^( *)([-*]|\d{1,9}[.)]) +(\S.*)$/;
// The line under a table's first row: dashes for each column, a : at the side its cells go to.
const RULE = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;
// A line break in a cell, which has no other way to write one.
const BREAK = /<br *\/?>/i;
// A run of letters longer than a column should be wide, such as a path.
const LONG = /\S{17}/;
// A line of a suggestion: − the words it replaces, + the words it puts in their place.
const SUGGESTED = /^[−+] /;
const LINK = /^\[([^[\]]+)\]\((https?:\/\/[^\s()<>]+)\)/;
const BARE_URL = /^https?:\/\/[A-Za-z0-9\-._~:/?#@!$&+,;=%()]+/;
// A letter or a digit of ASCII: inside a word or a number, where a mark stays as written, as
// in a*b*c, it`s, or `a' and `b' of LaTeX. A letter of another script is not, so a Korean
// particle may follow a closing mark.
const WORD = /[A-Za-z0-9]/;
// What may stand right before an opening * or _: a space, an opening bracket or quote, or a
// letter outside ASCII. Anything else keeps the mark as written: snake_case, src/*.js,
// $f^*$ and $x^{2}_{i}$.
const OPENS_AFTER = /[\s(["']|[^\x00-\x7f]/;
// Math, as pandoc reads it: $ with no space after it, to the next $ with no space or backslash
// before it and no digit after it, so a price as in $5 and $10 stays as written; and $$ to the
// next $$, spaces inside as one likes.
const MATH = /^(?:\$\$((?:[^$\\]|\\.)+?)\$\$|\$(?![\s$])((?:[^$\\]|\\.)+?)(?<![\s\\])\$(?!\d))/;
// KaTeX, the files every review page serves beside the shared ones.
const KATEX = new URL("../katex/", import.meta.url);
let katex = null;
let katexLoading = null;

export function renderMarkdown(text) {
  const parts = [];
  blocksOf(text).forEach((block, index, blocks) => {
    // A line ends with its line break. A list, a code block, a heading or a table ends its own
    // line, and a line break after it would show as an empty line.
    if (index > 0 && blocks[index - 1].line !== undefined) parts.push("\n");
    if (block.line !== undefined) parts.push(...(SUGGESTED.test(block.line) ? [block.line] : inline(block.line)));
    else if (block.code) parts.push(h("pre", {}, h("code", { text: block.code.join("\n") })));
    else if (block.heading !== undefined) parts.push(h("div", {}, h("strong", {}, ...inline(block.heading))));
    else if (block.rows) parts.push(drawTable(block));
    else parts.push(drawList(block));
  });
  const fragment = document.createDocumentFragment();
  fragment.append(...joined(parts));
  return typeset(fragment);
}

export function renderWords(text) {
  const fragment = document.createDocumentFragment();
  blocksOf(text).flatMap((block) => {
    if (block.line !== undefined) return [SUGGESTED.test(block.line) ? [block.line] : wordsOf(block.line)];
    if (block.code) return block.code.map((line) => [line]);
    if (block.heading !== undefined) return [wordsOf(block.heading)];
    if (block.rows) return block.rows.map(rowWords);
    return listWords(block);
  }).forEach((line, index) => {
    if (index > 0) fragment.append("\n");
    fragment.append(...line);
  });
  fragment.normalize();
  return typeset(fragment);
}

// The formulas in *root* drawn by KaTeX, now if it has loaded, or once it has. A formula KaTeX
// cannot read stays as written. Returns root.
function typeset(root) {
  const spans = Array.from(root.querySelectorAll("span.math"));
  if (spans.length) draw(spans);
  return root;
}

function draw(spans) {
  if (katex === null) {
    katexLoading ??= new Promise((resolve, reject) => {
      document.head.append(h("link", { rel: "stylesheet", href: new URL("katex.min.css", KATEX).href }));
      const script = h("script", { src: new URL("katex.min.js", KATEX).href });
      script.addEventListener("load", () => resolve((katex = window.katex)));
      script.addEventListener("error", reject);
      document.head.append(script);
    });
    katexLoading.then(() => draw(spans), () => {});
    return;
  }
  for (const span of spans) {
    // KaTeX's render empties the element before it reads the formula, so the formula is read
    // first. Its markup escapes what it was given.
    let drawn;
    try {
      drawn = katex.renderToString(span.title, { displayMode: span.classList.contains("display"), throwOnError: true });
    } catch {
      continue;
    }
    span.innerHTML = drawn;
  }
}


// The text's blocks in order: { line } for a line drawn as written, { code: lines },
// { heading }, tables, { rows, sides }, and lists, { tag: "ul" or "ol", items }.
function blocksOf(text) {
  const lines = text.split("\n");
  const blocks = [];
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index];
    const fence = FENCE.exec(line)?.[1];
    const heading = HEADING.exec(line);
    const table = tableAt(lines, index);
    if (fence) {
      // An unclosed fence runs to the end.
      const end = lines.findIndex((each, at) => at > index && FENCE_END.exec(each)?.[1].startsWith(fence));
      const last = end === -1 ? lines.length : end;
      blocks.push({ code: lines.slice(index + 1, last) });
      index = last;
    } else if (heading) {
      blocks.push({ heading: heading[2] });
    } else if (ITEM.test(line)) {
      // The items from here on, each with the indented lines under it that go on with it.
      const items = [];
      for (; index < lines.length; index++) {
        const item = ITEM.exec(lines[index]);
        if (item) items.push({ indent: item[1], marker: item[2], lines: [item[3]] });
        else if (/^ {2,}\S/.test(lines[index]) && !tableAt(lines, index)) items.at(-1).lines.push(lines[index].trim());
        else break;
      }
      index--;
      blocks.push(...listsOf(items));
    } else if (table) {
      blocks.push(table);
      index += table.rows.length;
    } else {
      blocks.push({ line });
    }
  }
  return blocks;
}

// The table that starts at a line, or null: a first row, the rule under it with as many columns,
// and each line after them with a | in it. *sides* has where each column's cells go, or null. A
// row with too few cells is filled up, and one with too many keeps the rest in its last cell.
function tableAt(lines, start) {
  const rule = lines[start + 1] ?? "";
  if (!lines[start].includes("|") || !rule.includes("|") || !RULE.test(rule) || SUGGESTED.test(lines[start])) return null;
  const sides = cellsOf(rule).map((cell) => (cell.endsWith(":") ? (cell.startsWith(":") ? "center" : "right") : null));
  const first = cellsOf(lines[start], sides.length);
  if (first.length !== sides.length) return null;
  const rows = [first];
  for (const line of lines.slice(start + 2)) {
    if (!line.includes("|")) break;
    const cells = cellsOf(line, sides.length);
    rows.push(sides.map((_, column) => (column < sides.length - 1 ? cells[column] ?? "" : cells.slice(column).join(" | "))));
  }
  return { rows, sides };
}

// A row's cells. A | in code or in math is part of its cell, unless the row has the *count* of
// cells it should have only when every | parts two; \| is a | anywhere but in math.
function cellsOf(line, count) {
  const row = line.trim().replace(/^\|/, "");
  const split = (whole) => {
    const cells = [""];
    for (let at = 0; at < row.length;) {
      const rest = row.slice(at);
      const math = whole && row[at - 1] !== "\\" ? MATH.exec(rest)?.[0] : undefined;
      const piece = math ?? (whole ? /^`[^`]+`/.exec(rest)?.[0] : undefined) ?? /^\\\|/.exec(rest)?.[0] ?? rest[0];
      if (piece === "|") cells.push("");
      else cells[cells.length - 1] += math ?? piece.replaceAll("\\|", "|");
      at += piece.length;
    }
    // The | at the row's end closes its last cell.
    if (cells.length > 1 && cells.at(-1).trim() === "") cells.pop();
    return cells.map((cell) => cell.trim());
  };
  const cells = split(true);
  const plain = cells.length === count ? cells : split(false);
  return plain.length === count ? plain : cells;
}

// The table in a box of its own, which scrolls across where the card is too narrow for it.
function drawTable({ rows, sides }) {
  const drawRow = (tag) => (cells) => h("tr", {}, ...cells.map((cell, column) =>
    h(tag, { ...(LONG.test(cell) && { class: "long" }), ...(sides[column] && { style: { textAlign: sides[column] } }) },
      ...joined(cell.split(BREAK).flatMap((line, index) => [index > 0 ? "\n" : "", ...inline(line.trim())])))));
  return h("div", { class: "table" }, h("table", {},
    h("thead", {}, drawRow("th")(rows[0])),
    rows.length > 1 ? h("tbody", {}, ...rows.slice(1).map(drawRow("td"))) : null));
}

// A row's words, with | between its cells.
function rowWords(cells) {
  return cells.flatMap((cell, column) => [column > 0 ? " | " : "", ...wordsOf(cell.split(BREAK).join(" "))]);
}

// Items in lists: a list for each run of bulleted or numbered ones, and an item indented two
// spaces or more in the lists of the item above it, one level deep.
function listsOf(items) {
  const lists = [];
  const add = (siblings, item) => {
    const tag = /\d/.test(item.marker) ? "ol" : "ul";
    if (siblings.at(-1)?.tag !== tag) siblings.push({ tag, items: [] });
    siblings.at(-1).items.push({ ...item, lists: [] });
  };
  for (const item of items) {
    const parent = lists.at(-1)?.items.at(-1);
    add(item.indent.length >= 2 && parent ? parent.lists : lists, item);
  }
  return lists;
}

function drawList(list) {
  const start = Number.parseInt(list.items[0].marker, 10);
  return h(list.tag, list.tag === "ol" && start !== 1 ? { start } : {},
    ...list.items.map((item) => h("li", {},
      ...joined(item.lines.flatMap((line, index) => [index > 0 ? "\n" : "", ...inline(line)])),
      ...item.lists.map(drawList))));
}

// A list's lines of words, each line its strings and its math.
function listWords(list) {
  return list.items.flatMap((item) => [
    [`${item.indent}${list.tag === "ul" ? "•" : item.marker} `, ...wordsOf(item.lines[0])],
    ...item.lines.slice(1).map((line) => [`${item.indent}  `, ...wordsOf(line)]),
    ...item.lists.flatMap(listWords),
  ]);
}

// One line's words: strings, and the elements of its marks.
function inline(line, linking = true) {
  // Strings, elements, and { run } for an opening * ** or _ that waits for its closing one.
  const parts = [];
  let at = 0;
  while (at < line.length) {
    const rest = line.slice(at);
    const before = line[at - 1] ?? " ";
    const ticks = /^`+/.exec(rest)?.[0];
    if (ticks) {
      // Code between one backtick and the next, each at the edge of a word. `` is LaTeX's
      // opening quote, and `a' and `b' are LaTeX's single quotes.
      const end = ticks === "`" && !WORD.test(before)
        ? [...rest.slice(1).matchAll(/`+/g)].find((tick) => tick[0] === "`" && !WORD.test(rest[tick.index + 2] ?? ""))
        : undefined;
      if (end !== undefined) parts.push(h("code", { text: rest.slice(1, end.index + 1) }));
      else parts.push(ticks);
      at += end !== undefined ? end.index + 2 : ticks.length;
      continue;
    }
    const math = before !== "\\" ? MATH.exec(rest) : null;
    if (math) {
      // The formula as written until it is drawn, and on hover after.
      parts.push(h("span", { class: math[1] ? "math display" : "math", title: (math[1] ?? math[2]).trim(), text: math[0] }));
      at += math[0].length;
      continue;
    }
    const linked = linking ? LINK.exec(rest) : null;
    if (linked) {
      parts.push(link(linked[2], inline(linked[1], false)));
      at += linked[0].length;
      continue;
    }
    const address = linking && !WORD.test(before) ? trimmed(BARE_URL.exec(rest)?.[0] ?? "") : null;
    if (address) {
      parts.push(link(address, [address]));
      at += address.length;
      continue;
    }
    const run = /^(?:\*+|_+)/.exec(rest)?.[0];
    if (run) {
      const after = line[at + run.length] ?? " ";
      const marks = run === "*" || run === "**" || run === "_";
      const closes = marks && before !== "\\" && !/\s/.test(before) && !WORD.test(after);
      const opener = closes ? parts.findLastIndex((part) => part.run === run) : -1;
      if (opener !== -1) {
        const inside = parts.splice(opener).slice(1);
        parts.push(h(run === "**" ? "strong" : "em", {}, ...joined(inside)));
      } else {
        const opens = marks && before !== "\\" && !/\s/.test(after) && OPENS_AFTER.test(before);
        parts.push(opens ? { run } : run);
      }
      at += run.length;
      continue;
    }
    // The words up to the next mark or address, or a mark that starts nothing, as they are.
    const words = /^(?:[^`[*_h$]|h(?!ttps?:\/\/))+/.exec(rest)?.[0] ?? rest[0];
    parts.push(words);
    at += words.length;
  }
  return joined(parts);
}

// A bare address ends before the stop or comma after it, and before a ) that closes a bracket
// opened before the address. An address with nothing after its // is none.
function trimmed(url) {
  const count = (mark) => url.split(mark).length - 1;
  while (/[.,;:!?]$/.test(url) || (url.endsWith(")") && count(")") > count("("))) url = url.slice(0, -1);
  return /^https?:\/\/./.test(url) ? url : null;
}

function link(href, words) {
  return h("a", { href, target: "_blank", rel: "noopener" }, ...words);
}

// *parts* with each mark left waiting written as it is, and each run of strings as one.
function joined(parts) {
  const out = [];
  for (const part of parts) {
    const piece = part.run ?? part;
    if (typeof piece === "string" && typeof out.at(-1) === "string") out[out.length - 1] += piece;
    else if (piece !== "") out.push(piece);
  }
  return out;
}

// One line's words without their marks: its strings, and its math, set in the line.
function wordsOf(line) {
  const words = (part) => {
    if (typeof part === "string") return [part];
    if (part.nodeType === Node.TEXT_NODE) return [part.data];
    if (part.matches("span.math")) {
      part.classList.remove("display");
      return [part];
    }
    return Array.from(part.childNodes).flatMap(words);
  };
  return inline(line).flatMap(words);
}
