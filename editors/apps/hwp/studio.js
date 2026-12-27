// The rhwp-studio in this page's frame, spoken to on the same origin: what its message API does not
// give a host. The API names a selected paragraph and not the words, selects whole body paragraphs
// only, and tells of no change. The studio itself keeps the parts used here for its plugins
// (rhwpStudio.plugins.deps); `cursor`, `viewportManager`, `virtualScroll` and `container` are its
// input handler's own, and so is what guardPictures() uses. build.mjs pins the studio, and
// tests/test_native_apps.py and test_native_browser.py fail where one of these is gone.
import { unzipSync } from 'fflate';
import { blocksOf, paragraphsOf } from '../../host/blocks-hwp.mjs';
import { again, place, quoted, sure, told } from '../../host/words.mjs';

const MARK_MS = 4000;
// How far the mouse goes, held down, before it drags a table's line or a picture. Less is a click.
const DRAG_PX = 3;
// What a save can write as a new picture (received/registry.py), by its first bytes.
const PICTURE = /^(\x89PNG\r\n\x1a\n|\xff\xd8\xff|GIF8[79]a)/;
const MAX_PICTURE_BYTES = 32 * 1024 * 1024;
const ONLY_THESE = '여기서는 32MB까지의 PNG, JPEG, GIF 그림만 넣을 수 있습니다. 다른 그림은 한글에서 넣어 주세요.';
const NOTICE_MS = 8000;
const SHOWN = new Set(['fn', 'en', 'eqed', 'gso', 'form']); // the controls the page's text shows

// rhwp counts characters; a string here counts UTF-16 units.
const units = (text, characters) => [...text].slice(0, characters).join('').length;
const characters = (text, offset) => [...text.slice(0, offset)].length;

/** The studio in *frame* (its window), with: edits(), which grows with every change to the document;
 * certain(), which grows with those the studio is sure of; swapped(), true when the document in it is
 * not the one open at the last opened(). */
export function studio(frame) {
  const { wasm, eventBus, getInputHandler, selectTextRange } = frame.rhwpStudio.plugins.deps;
  const doc = () => wasm.borrowDocumentHandle();
  const ask = (name, ...args) => JSON.parse(doc()[name](...args));
  let certain = 0;
  let edits = 0;
  let swaps = 0;
  let sent = null;
  let model = null;
  let marks = null;

  eventBus.on('document-mutated', () => { certain += 1; edits += 1; });
  // Moving a picture, a table's borders and several dialogs announce their edit with this alone,
  // and so does a redraw that changed nothing.
  eventBus.on('document-changed', () => { edits += 1; });
  eventBus.on('document-swapped', () => { swaps += 1; edits += 1; });
  // The input the studio reads a document from. The embed chrome has no File > Open, and yet a link
  // in the text to a file on a disk asks for that file here and would open it in this one's place.
  frame.document.getElementById('file-input')?.remove();
  // A blank document moves only the first, and the second moves before the first is told.
  const holds = () => `${swaps} ${wasm.documentGeneration}`;
  eventBus.on('zoom-changed', () => frame.requestAnimationFrame(() => draw()));

  // ---------------------------------------------------------------- pictures a save cannot write
  const pictures = () => new Set(ask('getBinDataList').map(({ id }) => id));

  /** Whether the document holds a picture not among *had* that a save cannot write: by the bytes a
   * save would send, since the studio names a picture by what its file was called and hands out a
   * BMP as the PNG it draws. rhwp writes the picture *id* as BinData/image<id>. */
  function strange(had) {
    const fresh = [...pictures()].filter((id) => !had.has(id)).map(String);
    if (!fresh.length) return false;
    const sent = unzipSync(doc().exportHwpx(),
      { filter: ({ name }) => fresh.includes(/^BinData\/image(\d+)\./.exec(name)?.[1]) });
    return Object.values(sent).some((bytes) => bytes.length > MAX_PICTURE_BYTES
      || !PICTURE.test(String.fromCharCode(...bytes.subarray(0, 8))));
  }

  function say(words) {
    const notice = frame.document.createElement('div');
    notice.setAttribute('role', 'status');
    notice.style.cssText = 'position:fixed;top:16px;right:16px;z-index:21000;max-width:400px;padding:12px 14px;'
      + 'border-radius:6px;background:#1e293b;color:#f1f5f9;font:13px/1.5 sans-serif';
    notice.textContent = words;
    frame.document.body.append(notice);
    setTimeout(() => notice.remove(), NOTICE_MS);
  }

  /** Take back a paste, a drop or an insertion that brings such a picture, and say why. Every way in
   * runs as one snapshot operation of the input handler; the engine's calls below it are many, and a
   * paste has deleted the selection before it makes one. The operation then counts as none: throwing
   * from it would have the studio check its history and perhaps lock the document. */
  function guardPictures() {
    const input = getInputHandler();
    const run = input.executeOperation.bind(input);
    input.executeOperation = (task) => {
      if (task.kind !== 'snapshot' || !/paste|picture/i.test(task.operationType)) return run(task);
      const { cursor, history } = input;
      let refused = false;
      let done = false;
      input.flushDeferredPaginationIfNeeded('before-picture', false);
      const answer = run({ ...task, operation: (bridge) => {
        const had = pictures();
        const place = cursor.recoveryCheckpoint();
        const { undoStack, redoStack } = history;
        history.undoStack = [...undoStack]; // a paste over a selection records its deletion on its own
        history.redoStack = [];
        const before = bridge.saveSnapshot();
        try {
          const after = task.operation(bridge);
          refused = strange(had);
          done = !refused;
          if (done) return after;
          bridge.restoreSnapshot(before);
          place.restore();
          return null;
        } finally {
          bridge.discardSnapshot(before);
          if (!done) history.undoStack = undoStack;
          history.redoStack = redoStack;
        }
      } });
      if (refused) {
        input.afterEdit();
        say(ONLY_THESE);
      }
      return answer;
    };
  }
  guardPictures();

  /** Let a click change no size and no place. The studio takes a table's line from 4 px beside it, and put
   * the line where the mouse was let go: a click there, without any drag, moved the line to the mouse. A
   * picture followed the mouse from its first pixel. */
  function steadyDrags() {
    const input = getInputHandler();
    let pressed = { clientX: 0, clientY: 0 };
    let dragging = false;
    frame.addEventListener('mousedown', ({ clientX, clientY }) => { pressed = { clientX, clientY }; dragging = false; }, true);
    const drags = ({ clientX, clientY }) => {
      dragging ||= Math.hypot(clientX - pressed.clientX, clientY - pressed.clientY) >= DRAG_PX;
      return dragging;
    };
    const { startResizeDrag, updateResizeDrag, finishResizeDrag, updatePictureMoveDrag, updatePictureResizeDrag,
      finishPictureResizeDrag } = input;
    let beside = { x: 0, y: 0 }; // from the line to where it was taken, on the screen
    input.startResizeDrag = (edge, x, y, boxes) => {
      startResizeDrag.call(input, edge, x, y, boxes);
      const line = input.resizeDragState?.borderOriginalPos;
      const zoom = input.viewportManager.getZoom();
      beside = edge.type === 'row' ? { x: 0, y: (y - line) * zoom } : { x: (x - line) * zoom, y: 0 };
    };
    // Where the mouse would be had it taken the line itself.
    const onLine = (event) => {
      const { clientX, clientY } = drags(event) ? event : pressed;
      return { clientX: clientX - beside.x, clientY: clientY - beside.y };
    };
    input.updateResizeDrag = (event) => updateResizeDrag.call(input, onLine(event));
    input.finishResizeDrag = (event) => finishResizeDrag.call(input, onLine(event));
    input.updatePictureMoveDrag = (event) => { if (drags(event)) updatePictureMoveDrag.call(input, event); };
    input.updatePictureResizeDrag = (event) => { if (drags(event)) updatePictureResizeDrag.call(input, event); };
    input.finishPictureResizeDrag = (event) => finishPictureResizeDrag.call(input, drags(event) ? event : pressed);
  }
  steadyDrags();

  /** The document's blocks and paragraphs as they are now. */
  function read() {
    if (model?.edits !== edits) {
      const found = blocksOf(doc());
      model = { edits, found, paragraphs: paragraphsOf(found) };
    }
    return model;
  }

  // ---------------------------------------------------------------- where things are on the pages
  /** Pages and rectangles of the words from *from* to *to* (characters) of a paragraph. */
  function rectsOf(paragraph, from, to) {
    const { sec, para, control, cell, inner, line } = paragraph;
    if (line) {
      const pages = doc().pageCount();
      for (let page = 0; page < pages; page += 1) {
        let rects = [];
        try { rects = ask('getSelectionRectsInHeaderFooter', sec, line.header, line.applyTo, page, para, from, para, to); } catch { /* not on this page */ }
        if (rects.length) return rects;
      }
      return [];
    }
    if (control !== undefined) return ask('getSelectionRectsInCell', sec, para, control, cell, inner, from, inner, to);
    return ask('getSelectionRects', sec, para, from, para, to);
  }

  function rectsOfParagraph(paragraph) {
    const length = [...paragraph.text].length;
    const rects = length ? rectsOf(paragraph, 0, length) : [];
    if (rects.length || paragraph.line) return rects;
    const { sec, para, control, cell, inner } = paragraph;
    const caret = control === undefined ? ask('getCursorRect', sec, para, 0) : ask('getCursorRectInCell', sec, para, control, cell, inner, 0);
    return [{ ...caret, width: caret.height }]; // an empty paragraph: a square where its text would start
  }

  function rectsOfBlock(ref) {
    const { found, paragraphs } = read();
    const table = found.blocks.find((block) => block.ref === ref && block.table);
    if (table) {
      return ask('getTableCellBboxes', table.sec, table.para, table.table.control)
        .map(({ pageIndex, x, y, w, h }) => ({ pageIndex, x, y, width: w, height: h }));
    }
    const paragraph = paragraphs.find((one) => one.ref === ref);
    return paragraph ? rectsOfParagraph(paragraph) : [];
  }

  /** The rectangle of the character at *offset* of a paragraph, or of the paragraph's start. */
  function rectAt(paragraph, offset) {
    const from = Math.min(characters(paragraph.text, offset), [...paragraph.text].length - 1);
    return (from > 0 ? rectsOf(paragraph, from, from + 1)[0] : null) ?? rectsOfParagraph(paragraph)[0];
  }

  /** Where a rectangle's top is in the scrolled pages. */
  function topOf(rect) {
    const { virtualScroll, viewportManager } = getInputHandler();
    return virtualScroll.getPageOffset(rect.pageIndex) + rect.y * viewportManager.getZoom();
  }

  /** Scroll a rectangle to the middle of the view, if it is out of it or *always*, or to *below*
   * pixels from the view's top. */
  function show(rect, always = true, below = null) {
    if (!rect) return;
    const { container, viewportManager } = getInputHandler();
    const top = topOf(rect);
    const inView = top >= container.scrollTop && top + rect.height * viewportManager.getZoom() <= container.scrollTop + container.clientHeight;
    if (always || !inView) container.scrollTop = Math.max(0, top - (below ?? container.clientHeight / 2));
  }

  // ---------------------------------------------------------------- marks: drawn over the pages
  function clear() {
    if (marks === null) return;
    clearTimeout(marks.timer);
    marks.layer.remove();
    marks = null;
  }

  function draw() {
    if (marks === null) return;
    const { virtualScroll, viewportManager } = getInputHandler();
    const content = frame.document.getElementById('scroll-content');
    if (marks.edits !== edits) Object.assign(marks, { edits, rects: marks.find() });
    const zoom = viewportManager.getZoom();
    marks.layer.replaceChildren(...marks.rects.map((rect) => {
      const box = frame.document.createElement('div');
      box.style.cssText = `position:absolute;background:rgba(255,196,0,.35);left:${virtualScroll.getPageLeftResolved(rect.pageIndex, content.clientWidth) + rect.x * zoom}px;`
        + `top:${virtualScroll.getPageOffset(rect.pageIndex) + rect.y * zoom}px;width:${rect.width * zoom}px;height:${rect.height * zoom}px`;
      return box;
    }));
    if (marks.layer.parentNode !== content) content.append(marks.layer);
  }

  function mark(find) {
    clear();
    const layer = frame.document.createElement('div');
    layer.className = 'html-mcp-marks';
    layer.style.cssText = 'position:absolute;inset:0;pointer-events:none;z-index:4';
    marks = { layer, find, rects: [], edits: null, timer: setTimeout(clear, MARK_MS) };
    draw();
  }

  // ---------------------------------------------------------------- places as the studio has them
  const at = (test) => read().paragraphs.findIndex(test);
  const inObject = ({ isTextBox, cellPath }) => isTextBox || cellPath?.length > 1; // a text box, a table in a table

  /** The number among read().paragraphs of the one a studio's position is in, or -1. */
  function numberOf(one) {
    if (inObject(one)) return -1;
    return one.parentParaIndex === undefined
      ? at(({ line, sec, para, cell }) => !line && cell === undefined && sec === one.sectionIndex && para === one.paragraphIndex)
      : at((other) => other.sec === one.sectionIndex && other.para === one.parentParaIndex && other.control === one.controlIndex
        && other.cell === one.cellIndex && other.inner === one.cellParaIndex);
  }

  /** The studio's position of a character in a paragraph that is in no header. */
  function positionIn({ sec, para, control, cell, inner }, charOffset) {
    return { sectionIndex: sec, paragraphIndex: para, charOffset,
      ...(control === undefined ? {} : { parentParaIndex: para, controlIndex: control, cellIndex: cell, cellParaIndex: inner }) };
  }

  /** Leave a header or a note for the body, as the studio's own undo does. */
  function toBody() {
    const { cursor } = getInputHandler();
    if (cursor.isInHeaderFooter()) {
      cursor.exitHeaderFooterMode();
      eventBus.emit('headerFooterModeChanged', 'none');
    }
    if (cursor.isInFootnote()) {
      cursor.exitFootnoteMode();
      eventBus.emit('footnoteModeChanged', false);
    }
  }

  /** The topmost line of a block in view, as {block, offset, text, top}; null for none. */
  function topmost() {
    const { container, virtualScroll, viewportManager } = getInputHandler();
    const zoom = viewportManager.getZoom();
    const { scrollTop, clientHeight } = container;
    for (let y = scrollTop; y < scrollTop + clientHeight; y += 16) {
      const page = virtualScroll.getRowFirstPageAtY(y);
      const down = (y - virtualScroll.getPageOffset(page)) / zoom;
      if (down * zoom > virtualScroll.getPageHeight(page)) continue; // between two pages
      let hit;
      try { hit = wasm.hitTest(page, virtualScroll.getPageWidth(page) / zoom / 2, down); } catch { continue; }
      const paragraph = read().paragraphs[numberOf(hit)];
      if (!paragraph) continue;
      const offset = units(paragraph.text, hit.charOffset);
      const rect = rectAt(paragraph, offset);
      const top = rect && topOf(rect) - scrollTop;
      if (rect && top + rect.height * zoom > 0 && top < clientHeight) return { block: paragraph.ref, offset, text: paragraph.text, top };
    }
    return null;
  }

  // ---------------------------------------------------------------- the owner's selection
  /** The selection as {key, start, end} among read().paragraphs, *exact* false where the studio
   * selects words read_document does not show as a paragraph of its own; null for none. */
  function selection() {
    const input = getInputHandler();
    const { cursor } = input ?? {};
    if (!cursor || !doc()) return null;
    const whole = (number, last = number) => ({ start: { number, offset: 0 }, end: { number: last, offset: read().paragraphs[last].text.length } });
    const point = (number, offset) => ({ number, offset: units(read().paragraphs[number].text, offset) });
    // The paragraph a place in it is named by: its first cell when it is a table without text.
    const holder = (sec, para) => at((one) => !one.line && one.sec === sec && one.para === para);
    const inexact = (key, sec, para) => {
      const number = holder(sec, para);
      return number < 0 ? null : { key, exact: false, ...whole(number) };
    };

    const header = cursor.getHeaderFooterSelectionOrdered();
    if (header) {
      const { start, end } = header;
      const key = JSON.stringify([start, end]);
      const number = (one) => at(({ line, sec, para }) => line && sec === one.sectionIdx && line.header === one.isHeader
        && line.applyTo === one.applyTo && para === one.paraIdx);
      const [first, last] = [number(start), number(end)];
      if (first < 0 || last < 0 || (first === last && start.charOffset === end.charOffset)) return null;
      return { key, exact: true, start: point(first, start.charOffset), end: point(last, end.charOffset) };
    }
    const note = cursor.getFootnoteSelectionOrdered();
    if (note) {
      if (note.start.fnParaIdx === note.end.fnParaIdx && note.start.charOffset === note.end.charOffset) return null;
      return inexact(JSON.stringify(note), cursor.fnSectionIdx, cursor.fnParaIdx);
    }
    if (input.isInSeparateCaretSpace()) return null;

    if (input.isInCellSelectionMode()) {
      const table = cursor.getCellTableContext();
      const cells = cursor.getResolvedCellSelection()?.cellIndices ?? [];
      if (!table || !cells.length) return null;
      const key = JSON.stringify([table, cells]);
      const numbers = read().paragraphs.flatMap((one, number) => (one.control === table.ci && one.sec === table.sec && one.para === table.ppi
        && cells.includes(one.cell) ? [number] : []));
      if (!numbers.length || table.cellPath?.length > 1) return inexact(key, table.sec, table.ppi);
      // Cells side by side in reading order are words in a row; a column of several is not.
      const together = numbers.at(-1) - numbers[0] === numbers.length - 1;
      const first = numbers.filter((number) => read().paragraphs[number].cell === read().paragraphs[numbers[0]].cell);
      return { key, exact: together, ...whole(numbers[0], together ? numbers.at(-1) : first.at(-1)) };
    }

    const chosen = input.getSelection();
    if (!chosen) return null;
    const { start, end } = chosen;
    const key = JSON.stringify([start, end]);
    const same = ['sectionIndex', 'paragraphIndex', 'charOffset', 'cellIndex', 'cellParaIndex'].every((name) => start[name] === end[name])
      && JSON.stringify(start.cellPath) === JSON.stringify(end.cellPath);
    if (same) return null;
    const within = inObject(start) || inObject(end);
    let [first, last] = within ? [-1, -1] : [numberOf(start), numberOf(end)];
    if (!within && start.parentParaIndex === undefined && end.parentParaIndex === undefined) {
      // A table's paragraph with no text is not a place words stand at: the selection starts at its
      // first cell, and ends before it.
      if (first < 0) first = holder(start.sectionIndex, start.paragraphIndex);
      if (last < 0) {
        last = holder(end.sectionIndex, end.paragraphIndex) - 1;
        if (first >= 0 && last >= first) return { key, exact: true, start: point(first, start.charOffset), end: whole(last).end };
      }
    }
    if (first < 0 || last < first) return inexact(key, start.sectionIndex, start.parentParaIndex ?? start.paragraphIndex);
    return { key, exact: true, start: point(first, start.charOffset), end: point(last, end.charOffset) };
  }

  /** The words of selection()'s answer, as the page is told them; null when they are blank. */
  function words({ exact, start, end }) {
    const { found, paragraphs } = read();
    // Its two ends with the places an object stands in them: the quote's context stops there.
    const cut = (paragraph) => {
      const block = paragraph.line || paragraph.cell !== undefined ? null : found.blocks.find(({ ref }) => ref === paragraph.ref);
      const shown = block?.controls.filter(({ ctrlId }) => SHOWN.has(ctrlId)) ?? [];
      if (!shown.length) return paragraph;
      const places = ask('getControlTextPositions', paragraph.sec, paragraph.para);
      return { ...paragraph, cuts: new Set(shown.map(({ controlIndex }) => units(paragraph.text, places[controlIndex] ?? 0))) };
    };
    const ends = [...paragraphs];
    for (const { number } of [start, end]) ends[number] = cut(paragraphs[number]);
    const said = quoted(ends, start, end);
    return said.quote.trim() ? { ...said, exact } : null;
  }

  return {
    edits: () => edits,
    certain: () => certain,
    swapped: () => holds() !== sent,
    opening: clear,
    opened() { sent = holds(); },
    selection,
    words,

    /** Select the words of *quote* in *block* and show them; the block alone where it lacks them. */
    find({ quote, prefix, suffix, block }) {
      const { paragraphs } = read();
      const found = place(paragraphs, quote, prefix, suffix, block ?? null);
      if (found === null) {
        if (block) show(rectsOfBlock(block)[0]);
        return;
      }
      const first = paragraphs[found.start.number];
      const last = paragraphs[found.end.number];
      const from = characters(first.text, found.start.offset);
      const to = characters(last.text, found.end.offset);
      const input = getInputHandler();
      if (first.line || last.line) { // the studio selects these only while it edits headers
        const till = first === last ? to : [...first.text].length;
        show(rectsOf(first, from, till)[0]);
        mark(() => rectsOf(first, from, till));
        return;
      }
      toBody();
      const { sec: section, para, control, cell, inner } = first;
      const length = (first === last ? to : [...first.text].length) - from;
      selectTextRange({ section, paragraph: para, charOffset: from, length,
        ...(control === undefined ? {} : { cell: { parentPara: para, controlIndex: control, cellIndex: cell, cellPara: inner } }) });
      if (first !== last && control === undefined && last.control === undefined) {
        input.cursor.selectRange({ sectionIndex: section, paragraphIndex: para, charOffset: from },
          { sectionIndex: last.sec, paragraphIndex: last.para, charOffset: to });
        input.updateCaret();
      }
      show(rectsOf(first, from, from + length)[0], false);
    },

    /** Scroll to *block*, to the place *offset* in its text when one is given, *top* pixels below the
     * view's top; and put the caret back, answering whether it was. */
    view({ block, offset, text, top, caret }) {
      const { paragraphs } = read();
      const input = getInputHandler();
      const held = caret ? paragraphs[sure(paragraphs, caret)] : null;
      const back = Boolean(held && !held.line);
      if (back) {
        toBody();
        input.cursor.clearSelection();
        input.cursor.moveTo(positionIn(held, characters(held.text, caret.offset)));
        input.updateCaretNoScroll();
      }
      const paragraph = paragraphs[again(paragraphs, block, text)] ?? paragraphs.find(({ ref }) => ref === block);
      show(paragraph ? rectAt(paragraph, Number.isInteger(offset) ? offset : 0) : rectsOfBlock(block)[0], true, top);
      return back;
    },

    /** Where the reader is, as the fields of `viewing`. */
    viewing() {
      const place = topmost();
      if (place === null) return null;
      const input = getInputHandler();
      const { cursor } = input;
      const apart = cursor.isInHeaderFooter() || cursor.isInFootnote() || input.isInSeparateCaretSpace();
      const position = cursor.getPosition();
      const { paragraphs } = read();
      const number = apart ? -1 : numberOf(position);
      const held = paragraphs[number];
      return { ...place, caret: held ? { block: held.ref, text: held.text, offset: units(held.text, position.charOffset),
        ...told(paragraphs, number) } : null };
    },
    scrolled: () => getInputHandler().container.scrollTop,

    highlight({ blocks }) {
      if (Array.isArray(blocks)) mark(() => blocks.flatMap((ref) => rectsOfBlock(ref)));
    },

    redraw: draw,
  };
}
