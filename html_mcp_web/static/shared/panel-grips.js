// The grips that size a review page's panel, #sidebar, within .layout: its left edge,
// #sidebar-width-grip, where the panel sits beside what is reviewed, and the bar along its
// top, #sidebar-grip, where it sits under it. There the row of tabs under the bar, .sidebar-tabs,
// is dragged as the bar is, and a tap on a tab still chooses it: the bar is thinner than a
// finger, which landed on the tabs. A drag sets the size, and so do the keys on a focused grip: the arrows by a step, Home to the largest and End to the smallest. A double
// click on a grip gives back the size the page's CSS sets, and forgets the kept one. The browser
// keeps each size under the page's prefix, as <prefix>SidebarWidth and <prefix>PanelHeight,
// and the size is set on .layout as the CSS variable the page names, which the page's CSS lays
// the panel out by. The page's CSS also shows the grip its layout has. Their look is
// panel-grips.css. follow() and stepped(), the drag and the keys of a grip, also serve a page's
// own grips.
//
// Shared by the review pages. It is written in tex-mcp-web, and scripts/share_page.py copies
// it to the others. A copy is never edited by hand.

import { $ } from "./dom.js";

// The tab row sits directly under the bar, and dragging moves the panel's edge out from under
// the finger: on release the tabs were where the finger now was, and the tap that ends a drag
// landed on one of them. A drag is not a tap, so clicks in the panel are ignored for this many
// milliseconds after one, at the capture phase, before any tab sees them. A window rather than
// a one-shot: the drag itself leaves a click behind, and a one-shot was spent on that one and
// let the offender through.
const DRAG_QUIET = 400;

// How far a key moves a grip, in pixels.
const STEP = 40;

// How far a press on the tab row moves up or down before it is a drag and not a tap, in pixels.
const TAP_SLOP = 6;

// The panel's grips, wired. The page gives `prefix`, what the browser keeps the sizes under,
// and `width` and `height`, the CSS variables the panel's width beside what is reviewed and
// its height under it are set as, and may give `narrowest`, the least width in pixels, 240 by
// default, for a panel whose row needs more. It also gives what it changes of these, each
// called each time it is needed:
//   split()         a split stacked above the panel, { holdable(), centerY(), holdAt(y), keep() },
//                   whose bar stays where it is on the screen while the panel's height moves;
//                   none by default
//   resizing(size)  told of each frame a drag sets "width" or "height" in
//   resized(size)   told once a drag has ended, a key has moved a grip, or a double click has
//                   given back the page's own size
// It gives back setHeight(pixels), which sets the panel's height within its limits as a drag
// does, without keeping it, and gives back the height set.
export function attachPanelGrips({
  prefix, width, height, narrowest = 240, split = () => null, resizing = () => {}, resized = () => {},
}) {
  const layout = $(".layout");
  const sidebar = $("#sidebar");
  const widthGrip = $("#sidebar-width-grip");
  const heightGrip = $("#sidebar-grip");
  const tabs = $(".sidebar-tabs");
  let draggedAt = -Infinity;

  const set = (name, pixels) => {
    const limited = Math.round(pixels);
    layout.style.setProperty(name, `${limited}px`);
    return limited;
  };
  // The width runs from the narrowest to 70% of the window, the height from 90px to 140px short
  // of it.
  const setWidth = (pixels) => set(width, Math.max(narrowest, Math.min(pixels, window.innerWidth * 0.7)));
  const setHeight = (pixels) => set(height, Math.max(90, Math.min(pixels, window.innerHeight - 140)));
  const keep = (name, pixels) => {
    try { localStorage.setItem(`${prefix}${name}`, String(pixels)); } catch { /* per-viewer only */ }
  };
  for (const [name, variable] of [["SidebarWidth", width], ["PanelHeight", height]]) {
    let saved = 0;
    try { saved = Number(localStorage.getItem(`${prefix}${name}`)); } catch { /* per-viewer only */ }
    if (saved > 0) layout.style.setProperty(variable, `${saved}px`);
  }

  // The size a drag began with, given back when the browser takes the drag for itself, as it does
  // when a second finger lands to zoom the page.
  const sizeNow = (variable) => {
    const before = layout.style.getPropertyValue(variable);
    return () => (before ? layout.style.setProperty(variable, before) : layout.style.removeProperty(variable));
  };

  // The size the page's CSS sets, given back by a double click on the grip.
  for (const [grip, name, variable, size] of [[widthGrip, "SidebarWidth", width, "width"],
    [heightGrip, "PanelHeight", height, "height"]]) {
    grip.addEventListener("dblclick", () => {
      try { localStorage.removeItem(`${prefix}${name}`); } catch { /* per-viewer only */ }
      layout.style.removeProperty(variable);
      resized(size);
    });
  }

  sidebar.addEventListener("click", (event) => {
    if (performance.now() - draggedAt >= DRAG_QUIET) return;
    event.preventDefault();
    event.stopPropagation();
  }, true);

  // A split stacked above the panel, held where its bar is now on the screen; null for none.
  const holdSplit = () => {
    const stacked = split();
    if (!stacked?.holdable()) return null;
    const y = stacked.centerY();
    return { hold: () => stacked.holdAt(y), keep: () => stacked.keep() };
  };

  widthGrip.addEventListener("pointerdown", (down) => {
    widthGrip.classList.add("dragging");
    document.body.classList.add("sidebar-resizing");
    const right = layout.getBoundingClientRect().right;
    const giveBack = sizeNow(width);
    let pixels = null;
    follow(widthGrip, down, (pointer) => {
      pixels = setWidth(right - pointer.x);
      resizing("width");
    }, (ended, moved) => {
      if (moved) draggedAt = performance.now();
      widthGrip.classList.remove("dragging");
      document.body.classList.remove("sidebar-resizing");
      if (ended.type === "pointercancel") giveBack();
      else if (pixels !== null) keep("SidebarWidth", pixels);
      resized("width");
    });
  });
  widthGrip.addEventListener("keydown", (event) => {
    const wanted = stepped(event, "ArrowLeft", "ArrowRight", sidebar.getBoundingClientRect().width);
    if (wanted === null) return;
    event.preventDefault();
    keep("SidebarWidth", setWidth(wanted));
    resized("width");
  });

  // A drag of the panel's top edge from the press or move `down` on `handle`, the edge kept
  // `above` pixels over the pointer.
  const dragHeight = (handle, down, above) => {
    // The panel grows up from its foot, which stays where it is: the foot of the page's layout,
    // or of the window, where a phone's page scrolls under a panel standing at the window's foot.
    const bottom = sidebar.getBoundingClientRect().bottom;
    const held = holdSplit();
    const giveBack = sizeNow(height);
    let pixels = null;
    follow(handle, down, (pointer) => {
      pixels = setHeight(bottom - pointer.y + above);
      held?.hold();
      resizing("height");
    }, (ended, moved) => {
      if (ended.cancelable) ended.preventDefault();
      if (moved) draggedAt = performance.now();
      if (ended.type === "pointercancel") {
        giveBack();
        held?.hold();
      } else if (pixels !== null) keep("PanelHeight", pixels);
      held?.keep();
      resized("height");
    });
  };
  // A finger may take the bar from a little over the panel (panel-grips.css): the edge then keeps
  // its distance and does not jump to the finger.
  heightGrip.addEventListener("pointerdown", (down) =>
    dragHeight(heightGrip, down, Math.min(0, down.clientY - sidebar.getBoundingClientRect().top)));
  // The tab row, while the bar over it shows. The press is a tap until it has moved up or down.
  tabs.addEventListener("pointerdown", (down) => {
    if (!down.isPrimary || down.button !== 0 || heightGrip.offsetHeight === 0) return;
    const above = down.clientY - sidebar.getBoundingClientRect().top;
    const stop = () => {
      document.removeEventListener("pointermove", move, true);
      document.removeEventListener("pointerup", stop, true);
      document.removeEventListener("pointercancel", stop, true);
    };
    const move = (moved) => {
      if (moved.pointerId !== down.pointerId) return;
      const up = Math.abs(moved.clientY - down.clientY);
      if (up < TAP_SLOP || up < Math.abs(moved.clientX - down.clientX)) return;
      stop();
      dragHeight(tabs, moved, above);
    };
    document.addEventListener("pointermove", move, true);
    document.addEventListener("pointerup", stop, true);
    document.addEventListener("pointercancel", stop, true);
  });
  heightGrip.addEventListener("keydown", (event) => {
    const wanted = stepped(event, "ArrowUp", "ArrowDown", sidebar.getBoundingClientRect().height);
    if (wanted === null) return;
    event.preventDefault();
    const held = holdSplit();
    keep("PanelHeight", setHeight(wanted));
    held?.hold();
    held?.keep();
    resized("height");
  });

  return { setHeight };
}

// A drag on a grip, from the press `down`: `frame(pointer)` sets the size from where the
// pointer is, `{ x, y }`, once a frame at most, and `end(ended, moved)` is told when the
// pointer lifts, or the browser takes it (a pointercancel), with whether it moved. A finger sends more moves than the screen draws, and
// each one resized what is reviewed and wrote the size to storage, so the grip answered late
// and the drag read as stuck: one size per frame is all a drag can show, and the size is kept
// once, at the end.
export function follow(grip, down, frame, end) {
  down.preventDefault();
  try { grip.setPointerCapture(down.pointerId); } catch { /* a synthetic or lost pointer */ }
  let pointer = null;
  let waiting = null;
  const apply = () => {
    waiting = null;
    frame(pointer);
  };
  const move = (moved) => {
    pointer = { x: moved.clientX, y: moved.clientY };
    if (waiting === null) waiting = requestAnimationFrame(apply);
  };
  const done = (ended) => {
    if (waiting !== null) cancelAnimationFrame(waiting);
    if (pointer !== null) apply();
    grip.removeEventListener("pointermove", move);
    grip.removeEventListener("pointerup", done);
    grip.removeEventListener("pointercancel", done);
    end(ended, pointer !== null);
  };
  grip.addEventListener("pointermove", move);
  grip.addEventListener("pointerup", done);
  grip.addEventListener("pointercancel", done);
}

// The size a key on a focused grip asks for, from the size now: a step larger or smaller by
// the arrows named, the largest by Home and the smallest by End; null for any other key.
export function stepped(event, larger, smaller, current) {
  if (event.key === "Home") return Infinity;
  if (event.key === "End") return 0;
  if (event.key === larger) return current + STEP;
  if (event.key === smaller) return current - STEP;
  return null;
}
