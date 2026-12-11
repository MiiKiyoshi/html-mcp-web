// Where the page's four panes stand once the reader arranges them in Settings: Files, Preview,
// Source and Comments, in columns side by side, each column holding one pane or a few stacked.
// Settings draws the columns as boxes, as displays are arranged. A box dropped at a column's left
// or right edge makes a column of its own there, and one dropped on the upper or lower half of
// another box goes above or below it. With a box focused, the left and right arrows move it to
// the bottom of the next column, or into a column of its own at the edge, and the up and down
// arrows move it within its stack.
//
// Until a box is moved nothing is kept, and the picture shows the columns of Split as the page
// lays it out. Once a box is moved, the browser keeps the arrangement and the page lays its panes
// out by it. Grips between the columns and between stacked panes share the room, by a drag or by
// the arrow keys, Home and End, and the browser keeps the shares. Reset forgets the arrangement.
// The pane a view does not show, a closed Files panel and a hidden comment panel leave their
// columns, and the rest share the room as they stand. Where the arrangement applies is
// workspace.js's to decide.
//
// createArrangement takes changed(done), called after the arrangement or a share changes, with
// done once a change has ended. It gives kept(), whether a box was moved; apply(shown), which
// lays out the panes named in the set shown; clear(), which takes away every trace of that
// layout; render(frame), which draws the boxes of the panes; and reset().

import { $, $$, h } from "../shared/dom.js";

const PANES = {
  files: "Files",
  preview: "Preview",
  source: "Source",
  comments: "Comments",
};
// What the browser keeps the arrangement under.
const KEY = "htmlMcpArrangement";
// A grip's band in pixels, as wide as the workspace's own grips.
const GRIP = 10;
// How far an arrow key moves a grip, and how close a grip comes to either end of its two panes,
// as parts of the room the two share.
const STEP = 0.05;
const LEAST = 0.1;

// The columns of Split as the page lays it out at 1500px wide: the Files panel 240px, the comment
// panel 360px and the Preview and the Source halves of the rest.
const STARTING_COLUMNS = [
  { panes: ["files"], width: 0.16, heights: [1] },
  { panes: ["preview"], width: 0.3, heights: [1] },
  { panes: ["source"], width: 0.3, heights: [1] },
  { panes: ["comments"], width: 0.24, heights: [1] },
];

function copy(columns) {
  return columns.map((column) => ({ ...column, panes: [...column.panes], heights: [...column.heights] }));
}

function normalize(values) {
  const sum = values.reduce((a, b) => a + b, 0) || 1;
  return values.map((value) => value / sum);
}

// The arrangement the browser keeps, which holds every pane once; null for none.
function keptColumns() {
  try {
    const columns = JSON.parse(localStorage.getItem(KEY) || "null");
    const panes = columns?.flatMap((column) => column.panes) ?? [];
    if (panes.length === Object.keys(PANES).length && Object.keys(PANES).every((pane) => panes.includes(pane))
      && columns.every((column) => column.heights?.length === column.panes.length && column.width > 0)) {
      return columns;
    }
  } catch { /* none kept */ }
  return null;
}

// The columns holding the panes named in the set `shown`, each with only those panes, at its
// index in `columns`, and the widths and heights shared out again among them.
function visible(columns, shown) {
  const result = [];
  columns.forEach((column, at) => {
    const indexes = column.panes.map((pane, index) => (shown.has(pane) ? index : -1)).filter((index) => index >= 0);
    if (!indexes.length) return;
    result.push({
      source: column,
      at,
      panes: indexes.map((index) => column.panes[index]),
      heights: normalize(indexes.map((index) => column.heights[index])),
      width: column.width,
    });
  });
  const widths = normalize(result.map((column) => column.width));
  result.forEach((column, index) => { column.width = widths[index]; });
  return result;
}

// Where an arrow key moves `pane` among the columns drawn: up or down past the pane above or
// below it, left or right to the bottom of the next column, or at the edge into a column of its
// own. Null where it cannot go further, and undefined for any other key.
function stepTarget(drawn, pane, key) {
  const columnIndex = drawn.findIndex((column) => column.panes.includes(pane));
  const column = drawn[columnIndex];
  const index = column.panes.indexOf(pane);
  const last = (other) => other.panes[other.panes.length - 1];
  switch (key) {
    case "ArrowUp":
      return index > 0 ? { kind: "stack", pane: column.panes[index - 1], side: "above" } : null;
    case "ArrowDown":
      return index < column.panes.length - 1 ? { kind: "stack", pane: column.panes[index + 1], side: "below" } : null;
    case "ArrowLeft":
      if (columnIndex > 0) return { kind: "stack", pane: last(drawn[columnIndex - 1]), side: "below" };
      return column.panes.length > 1 ? { kind: "column", at: column.at } : null;
    case "ArrowRight":
      if (columnIndex < drawn.length - 1) return { kind: "stack", pane: last(drawn[columnIndex + 1]), side: "below" };
      return column.panes.length > 1 ? { kind: "column", at: column.at + 1 } : null;
    default:
      return undefined;
  }
}

export function createArrangement({ changed }) {
  let columns = keptColumns();
  let shownColumns = [];

  function keep() {
    try { localStorage.setItem(KEY, JSON.stringify(columns)); } catch { /* per-viewer only */ }
  }

  function clear() {
    const layout = $(".layout");
    layout.classList.remove("arranged");
    for (const name of ["gridTemplateColumns", "gridTemplateRows", "gridTemplateAreas"]) layout.style[name] = "";
    for (const grip of $$(".arranged-grip")) grip.remove();
    shownColumns = [];
  }

  // The layout's grid: a track per column and a grip track between columns; rows cut at every
  // stacked pane's edge, with a grip row there, which the other columns' panes span. The panes
  // name their areas in style.css.
  function apply(shown) {
    const layout = $(".layout");
    shownColumns = visible(columns, shown);
    layout.classList.add("arranged");
    // Grips are kept by name, so one being dragged or focused stays as the grid changes.
    const unused = new Map($$(".arranged-grip").map((grip) => [grip.dataset.area, grip]));
    const addGrip = (name, direction, where) => {
      const grip = unused.get(name) ?? makeGrip(name, direction, where);
      unused.delete(name);
      grip.setAttribute("aria-valuenow", String(Math.round(shareOf(direction, where) * 100)));
    };
    const cuts = new Set([0, 1]);
    for (const column of shownColumns) {
      let at = 0;
      for (const height of column.heights.slice(0, -1)) cuts.add(Math.round((at += height) * 1e6) / 1e6);
    }
    const edges = [...cuts].sort((a, b) => a - b);
    const inner = edges.slice(1, -1);
    // Row tracks: segment, grip, segment, grip, ..., segment.
    const rows = [];
    edges.slice(1).forEach((edge, index) => {
      rows.push(`minmax(0, ${Math.max(0.001, edge - edges[index]).toFixed(6)}fr)`);
      if (index < inner.length) rows.push(`${GRIP}px`);
    });
    const cols = [];
    const grid = Array.from({ length: rows.length }, () => []);
    shownColumns.forEach((column, columnIndex) => {
      cols.push(`minmax(0, ${column.width.toFixed(6)}fr)`);
      // Which pane of this column each segment belongs to.
      const bounds = [];
      let at = 0;
      column.heights.forEach((height) => bounds.push([at, (at += height)]));
      const owners = [];
      for (let segment = 0; segment < edges.length - 1; segment++) {
        const middle = (edges[segment] + edges[segment + 1]) / 2;
        owners.push(bounds.findIndex(([top, bottom]) => middle >= top && middle <= bottom));
      }
      let row = 0;
      for (let segment = 0; segment < edges.length - 1; segment++) {
        grid[row++].push(column.panes[owners[segment]]);
        if (segment >= inner.length) continue;
        const index = bounds.findIndex(([, bottom], i) => i < bounds.length - 1 && Math.abs(bottom - inner[segment]) < 1e-6);
        if (index >= 0) {
          const name = `sg${columnIndex}x${index}`;
          grid[row].push(name);
          addGrip(name, "row", { column: columnIndex, index });
        } else {
          grid[row].push(column.panes[owners[segment]]);
        }
        row++;
      }
      if (columnIndex < shownColumns.length - 1) {
        cols.push(`${GRIP}px`);
        const name = `cg${columnIndex}`;
        for (const line of grid) line.push(name);
        addGrip(name, "column", { column: columnIndex });
      }
    });
    layout.style.gridTemplateColumns = cols.join(" ");
    layout.style.gridTemplateRows = rows.join(" ");
    layout.style.gridTemplateAreas = grid.map((line) => `"${line.join(" ")}"`).join(" ");
    for (const grip of unused.values()) grip.remove();
  }

  // The first pane's part of the room it shares with the next, across a grip.
  function shareOf(direction, where) {
    const column = shownColumns[where.column];
    if (direction === "column") return column.width / (column.width + shownColumns[where.column + 1].width);
    return column.heights[where.index] / (column.heights[where.index] + column.heights[where.index + 1]);
  }

  // The two kept sizes a grip parts, set so the first takes `share` of what the two hold.
  function setShare(direction, where, share) {
    const part = Math.max(LEAST, Math.min(1 - LEAST, share));
    const split = (sizes, i, j) => {
      const total = sizes[i] + sizes[j];
      sizes[i] = total * part;
      sizes[j] = total * (1 - part);
    };
    if (direction === "column") {
      const pair = [shownColumns[where.column].source, shownColumns[where.column + 1].source];
      const widths = pair.map((column) => column.width);
      split(widths, 0, 1);
      pair.forEach((column, i) => { column.width = widths[i]; });
    } else {
      const column = shownColumns[where.column];
      const [i, j] = [where.index, where.index + 1].map((at) => column.source.panes.indexOf(column.panes[at]));
      split(column.source.heights, i, j);
    }
  }

  function makeGrip(name, direction, where) {
    const grip = h("div", {
      class: "arranged-grip",
      role: "separator",
      tabindex: "0",
      title: "Drag to resize",
      "aria-label": direction === "column" ? "Resize the columns beside it" : "Resize the panes above and below it",
      "aria-orientation": direction === "column" ? "vertical" : "horizontal",
      "aria-valuemin": String(LEAST * 100),
      "aria-valuemax": String((1 - LEAST) * 100),
      data: { area: name },
      style: { gridArea: name },
    });
    grip.addEventListener("pointerdown", (event) => drag(event, grip, direction, where));
    grip.addEventListener("keydown", (event) => {
      const [decrease, increase] = direction === "column" ? ["ArrowLeft", "ArrowRight"] : ["ArrowUp", "ArrowDown"];
      if (![decrease, increase, "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      setShare(direction, where, event.key === "Home" ? LEAST : event.key === "End" ? 1 - LEAST
        : shareOf(direction, where) + (event.key === decrease ? -STEP : STEP));
      keep();
      changed(true);
    });
    $(".layout").append(grip);
    return grip;
  }

  // A grip's drag moves the edge between two columns, or two stacked panes, under the pointer.
  function drag(event, grip, direction, where) {
    if (event.button !== 0) return;
    event.preventDefault();
    try { grip.setPointerCapture(event.pointerId); } catch { /* synthetic or lost pointer */ }
    grip.classList.add("dragging");
    const box = $(".layout").getBoundingClientRect();
    const move = (moved) => {
      if (direction === "column") {
        const before = shownColumns.slice(0, where.column).reduce((sum, column) => sum + column.width, 0);
        const pair = shownColumns[where.column].width + shownColumns[where.column + 1].width;
        setShare(direction, where, ((moved.clientX - box.left) / box.width - before) / pair);
      } else {
        const column = shownColumns[where.column];
        const top = column.heights.slice(0, where.index).reduce((sum, height) => sum + height, 0);
        const pair = column.heights[where.index] + column.heights[where.index + 1];
        setShare(direction, where, ((moved.clientY - box.top) / box.height - top) / pair);
      }
      changed(false);
    };
    const done = () => {
      grip.classList.remove("dragging");
      grip.removeEventListener("pointermove", move);
      grip.removeEventListener("pointerup", done);
      grip.removeEventListener("lostpointercapture", done);
      keep();
      changed(true);
    };
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", done);
    grip.addEventListener("lostpointercapture", done);
  }

  // ----- the picture in Settings -----

  // `pane` moved from where it stands in `base` to `target`: a column of its own inserted at
  // `at` among the columns, or a place above or below another pane. Within its own column a
  // pane keeps its height, and in another it takes an even part. A move that leaves every pane
  // in the same column and order changes nothing, and keeps nothing.
  function move(base, pane, target) {
    const next = copy(base);
    const from = next.findIndex((column) => column.panes.includes(pane));
    const column = next[from];
    const index = column.panes.indexOf(pane);
    const [height] = column.heights.splice(index, 1);
    column.panes.splice(index, 1);
    const below = target.side === "below" ? 1 : 0;
    if (target.kind === "stack" && column.panes.includes(target.pane)) {
      const at = column.panes.indexOf(target.pane) + below;
      column.panes.splice(at, 0, pane);
      column.heights.splice(at, 0, height);
    } else {
      const emptied = !column.panes.length;
      if (emptied) next.splice(from, 1);
      else column.heights = normalize(column.heights);
      if (target.kind === "column") {
        const at = emptied && from < target.at ? target.at - 1 : target.at;
        const widths = normalize(next.map((other) => other.width));
        next.forEach((other, i) => { other.width = widths[i] * next.length / (next.length + 1); });
        next.splice(at, 0, { panes: [pane], width: 1 / (next.length + 1), heights: [1] });
      } else {
        const into = next.find((other) => other.panes.includes(target.pane));
        const count = into.panes.length + 1;
        into.heights = into.heights.map((value) => value * (count - 1) / count);
        const at = into.panes.indexOf(target.pane) + below;
        into.panes.splice(at, 0, pane);
        into.heights.splice(at, 0, 1 / count);
      }
    }
    const widths = normalize(next.map((other) => other.width));
    next.forEach((other, i) => { other.width = widths[i]; });
    const order = (arrangement) => JSON.stringify(arrangement.map((other) => other.panes));
    if (order(next) === order(base)) return false;
    columns = next;
    keep();
    changed(true);
    return true;
  }

  function render(frame) {
    const base = columns ?? STARTING_COLUMNS;
    const drawnColumns = visible(base, new Set(Object.keys(PANES)));
    const boxes = [];
    let left = 0;
    drawnColumns.forEach((column, columnIndex) => {
      let top = 0;
      column.panes.forEach((pane, index) => {
        const stack = column.panes.length > 1 ? `, ${index + 1} of ${column.panes.length} in its stack` : "";
        const box = h("div", {
          class: "arrange-box",
          tabindex: "0",
          "aria-label": `${PANES[pane]}, column ${columnIndex + 1} of ${drawnColumns.length}${stack}`,
          data: { pane },
          style: {
            left: `calc(${left * 100}% + 3px)`, top: `calc(${top * 100}% + 3px)`,
            width: `calc(${column.width * 100}% - 6px)`, height: `calc(${column.heights[index] * 100}% - 6px)`,
          },
        }, h("span", { text: PANES[pane] }));
        box.addEventListener("pointerdown", (event) => pick(event, frame, drawnColumns, base, box, pane));
        box.addEventListener("keydown", (event) => {
          const target = stepTarget(drawnColumns, pane, event.key);
          if (target === undefined) return;
          event.preventDefault();
          if (target && move(base, pane, target)) frame.querySelector(`[data-pane="${pane}"]`)?.focus();
        });
        boxes.push(box);
        top += column.heights[index];
      });
      left += column.width;
    });
    frame.replaceChildren(...boxes);
  }

  // Where a box dropped at (x, y) goes among the columns drawn: by a column's edge, a column of
  // its own; on another box's upper or lower half, above or below it. The target is drawn as a
  // dashed box, at `rect` as parts of the picture.
  function targetAt(frame, drawnColumns, x, y, moving) {
    const frameBox = frame.getBoundingClientRect();
    const fx = (x - frameBox.left) / frameBox.width;
    const fy = (y - frameBox.top) / frameBox.height;
    let left = 0;
    for (const [columnIndex, column] of drawnColumns.entries()) {
      const width = column.width;
      if (fx < left + width || columnIndex === drawnColumns.length - 1) {
        const inside = (fx - left) / width;
        if (inside < 0.25) return { kind: "column", at: column.at, rect: [left, 0, 0.04, 1] };
        if (inside > 0.75) return { kind: "column", at: column.at + 1, rect: [left + width - 0.04, 0, 0.04, 1] };
        let top = 0;
        for (const [index, pane] of column.panes.entries()) {
          const height = column.heights[index];
          if (fy < top + height || index === column.panes.length - 1) {
            if (pane === moving) return null;
            const below = (fy - top) / height > 0.5;
            return { kind: "stack", pane, side: below ? "below" : "above",
              rect: [left, below ? top + height / 2 : top, width, height / 2] };
          }
          top += height;
        }
      }
      left += width;
    }
    return null;
  }

  function pick(event, frame, drawnColumns, base, box, pane) {
    if (event.button !== 0) return;
    event.preventDefault();
    try { box.setPointerCapture(event.pointerId); } catch { /* synthetic or lost pointer */ }
    box.classList.add("dragging");
    const startX = event.clientX;
    const startY = event.clientY;
    let target = null;
    let mark = null;
    const follow = (moved) => {
      box.style.transform = `translate(${moved.clientX - startX}px, ${moved.clientY - startY}px)`;
      target = targetAt(frame, drawnColumns, moved.clientX, moved.clientY, pane);
      mark?.remove();
      mark = null;
      if (!target) return;
      const [left, top, width, height] = target.rect;
      mark = h("div", { class: "arrange-box target", style: {
        left: `${left * 100}%`, top: `${top * 100}%`, width: `${width * 100}%`, height: `${height * 100}%` } });
      frame.append(mark);
    };
    const done = () => {
      box.removeEventListener("pointermove", follow);
      box.removeEventListener("pointerup", done);
      box.removeEventListener("lostpointercapture", done);
      mark?.remove();
      box.classList.remove("dragging");
      box.style.transform = "";
      if (target) move(base, pane, target);
    };
    box.addEventListener("pointermove", follow);
    box.addEventListener("pointerup", done);
    box.addEventListener("lostpointercapture", done);
  }

  function reset() {
    columns = null;
    try { localStorage.removeItem(KEY); } catch { /* per-viewer only */ }
    changed(true);
  }

  return { kept: () => columns !== null, apply, clear, render, reset };
}
