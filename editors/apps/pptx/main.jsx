// The PowerPoint editor's page: eigenpal's pptx-editor in Korean, with the fonts this bundle ships (no
// web fonts) and the charts it does not draw itself, spoken to in the page's protocol (../protocol.js).
import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { PptxEditor, useFonts } from '@pptx-editor.dev/react';
import { notesFieldText, notesSelection, selectNotes } from '@pptx-editor.dev/core/editor';
import { installDrawingRenderers } from '@pptx-editor.dev/core/layout';
import { elements, shapeTreeOf } from '@pptx-editor.dev/core/store';
import { isAlternateContent } from '@pptx-editor.dev/core/cascade';
import ko from '@pptx-editor.dev/i18n/ko';
import { packagedFonts } from '@docx-editor.dev/fonts';
import { cjkFonts } from '@docx-editor.dev/fonts-cjk/browser';
import '@pptx-editor.dev/core/styles/editor.css';
import { eachShape, slideCount, slideOf } from '../../host/blocks-pptx.mjs';
import { chartRenderer } from '../../shared/pptx-charts.mjs';
import { ANOTHER, VERSION, describe, keepKeys, listen, post, saveFrom } from '../protocol.js';
import { selectionTeller, tellPlace } from '../selection.js';
import { NOTES, wordsOf } from './words.js';

// How long the selection rests before the page is told of it.
const SELECTION_MS = 200;
// The longest wait for a frame: a page out of sight draws none.
const FRAME_MS = 100;

installDrawingRenderers({ chart: chartRenderer });
// A file let go beside the slide would otherwise be opened by the browser in the editor's place.
for (const type of ['dragover', 'drop']) window.addEventListener(type, (event) => event.preventDefault());
keepKeys();

const frame = () => new Promise((resolve) => {
  requestAnimationFrame(resolve);
  setTimeout(resolve, FRAME_MS);
});

// What is typed and not in the deck yet: the notes box keeps its text to itself until it is left, and
// a syllable still being composed is nowhere but on the screen. *count* moves with each.
const drafts = { count: 0, notes: '', composing: null };
const drafted = () => {
  drafts.count += 1;
  post('dirty');
};
const notesAt = (target) => (target instanceof Element ? target.closest(NOTES) : null);
window.addEventListener('focusin', ({ target }) => {
  const notes = notesAt(target);
  if (notes !== null) drafts.notes = notesFieldText(notes);
});
for (const type of ['input', 'beforeinput', 'keydown', 'compositionend']) {
  window.addEventListener(type, ({ target }) => {
    const notes = notesAt(target);
    const text = notes && notesFieldText(notes);
    if (notes === null || text === drafts.notes) return;
    drafts.notes = text;
    drafted();
  });
}
window.addEventListener('compositionupdate', ({ target, data }) => {
  drafts.composing = target;
  if (data && target.closest('.pptx-surface')) drafted();
}, true);
window.addEventListener('compositionend', () => { drafts.composing = null; }, true);

// What the editor can do and the server cannot write into the received file (../../../html_mcp_web/received,
// pptx_rules.py and pptx_save.py): it would refuse the whole save, and every one after it until the
// owner had undone the change. Their buttons are greyed with the reason instead.
const UNWRITTEN = new Set(['insertChart', 'setChartData', 'setChartType', 'setChartFormat', 'setChartColor',
  'insertEquation', 'setEquation', 'setDiagramText', 'addDiagramShape', 'deleteDiagramShape',
  'addAnimation', 'removeAnimation', 'moveAnimation', 'setAnimationTiming', 'setTransition',
  'setSlidesHidden', 'setSlideBackground', 'setSlideSize', 'applyLayout', 'setLockAspectRatio',
  'addComment', 'replyToComment', 'editComment', 'deleteComment', 'resolveComment', 'reopenComment']);
// Nor does it write a chart, a SmartArt drawing or a film copied onto a slide, only copies of these kinds.
const COPIED = ['text', 'picture', 'line', 'table', 'group'];
const IN_POWERPOINT = '이 변경은 여기서 저장할 수 없습니다. PowerPoint에서 해 주세요.';

// The pictures it writes (registry.py's _PICTURE_MAGIC and MAX_PICTURE_BYTES), by how their bytes begin.
const PICTURE = /^(\x89PNG\r\n\x1a\n|\xff\xd8\xff|GIF8[79]a)/;
const MAX_PICTURE_BYTES = 32 * 1024 * 1024;
const ONLY_THESE = '여기서는 32MB까지의 PNG, JPEG, GIF 그림만 넣을 수 있습니다. 다른 그림은 PowerPoint에서 넣어 주세요.';

function guard(editor) {
  const { can, exec } = editor;
  const refused = ({ type, view }) => UNWRITTEN.has(type) || (type === 'setPresentationView' && view === 'slideMaster');
  editor.can = (command, options) => (refused(command) ? { ok: false, reason: IN_POWERPOINT } : can(command, options));
  editor.exec = (command, options) => (refused(command) ? editor.reject(IN_POWERPOINT) : exec(command, options));
}

/** How many elements in *element* PowerPoint keeps in two versions, such as a PDF as a picture. */
const twofold = (element) => (isAlternateContent(element) ? 1 : 0)
  + elements(element).reduce((sum, kid) => sum + twofold(kid), 0);

/** A check to run after each change: a copy or a picture the save cannot write is undone. Keys, the
 * clipboard and a drag copy without passing `guard`, so it goes by the slide: one never has more of these than
 * when first seen. A picture may also come with a shape of another deck; the deck's own can all be written. */
function copyGuard(editor) {
  const held = new Map(); // how many, by the slide's part
  const pictures = () => [...editor.session.store.package.parts]
    .filter(([name, { kind }]) => kind === 'binary' && name.startsWith('/ppt/media/')).map(([, { bytes }]) => bytes);
  const own = pictures();
  const written = (bytes) => (bytes.length <= MAX_PICTURE_BYTES && PICTURE.test(String.fromCharCode(...bytes.subarray(0, 8))))
    || own.some((mine) => mine === bytes || (mine.length === bytes.length && mine.every((byte, at) => byte === bytes[at])));
  return () => {
    const { store, info } = editor.session;
    for (const part of held.keys()) if (!info.slides.some(({ partName }) => partName === part)) held.delete(part);
    const { part, shapes } = slideOf(store.package, editor.snapshot().currentSlide);
    const count = [...eachShape(shapes, '')].filter(([, { kind }]) => !COPIED.includes(kind)).length
      + twofold(shapeTreeOf(store.package, part));
    if (!held.has(part)) held.set(part, count);
    const strange = !pictures().every(written);
    if (count <= held.get(part) && !strange) return;
    editor.exec({ type: 'undo' });
    editor.reject(strange ? ONLY_THESE : IN_POWERPOINT);
  };
}

/** Put what is only drafted into the deck, by taking the focus out of its box for a moment. */
function settle() {
  const box = document.activeElement;
  const notes = notesAt(box);
  const composing = drafts.composing !== null && drafts.composing === box && box.closest('.pptx-surface') !== null;
  if (notes === null && !composing) return;
  const caret = notes && notesSelection(notes);
  box.blur();
  box.focus({ preventScroll: true });
  if (caret) selectNotes(notes, caret.start, caret.end);
}

function Editor() {
  const fonts = useFonts(packagedFonts(), cjkFonts());
  // The document open now: its bytes, its revision, and a key that remounts the editor per load.
  const [opened, setOpened] = useState(null);
  const [locked, setLocked] = useState(false);
  // Whether the slide shown has notes. Without, the box for them is not shown: what is typed there the
  // editor would drop (a deck with no notes master) or the server refuse, with all that came with it.
  const [noted, setNoted] = useState(true);
  const current = useRef(null); // {editor, revision, loadId}, once it is open
  // The open deck's words (words.js), its selection as the page knows it, and what the page asked to
  // be shown while the deck was still opening.
  const words = useRef(null);
  const selection = useRef(null);
  const waiting = useRef([]);
  const loads = useRef(0);

  useEffect(() => {
    selection.current = selectionTeller();
    const once = (work) => (data) => {
      if (words.current === null) waiting.current.push(() => work(data));
      else work(data);
    };
    const stop = listen({
      load: (data) => {
        current.current = null;
        words.current?.close();
        words.current = null;
        waiting.current = [];
        const bytes = data.bytes instanceof Uint8Array ? data.bytes : new Uint8Array(data.bytes);
        setOpened({ bytes, revision: data.revision, key: (loads.current += 1) });
      },
      flush: async () => {
        const open = current.current;
        if (open === null) throw new Error('no document is loaded to save');
        settle();
        const { count } = drafts;
        await frame();
        if (current.current !== open) return; // another load came meanwhile
        await saveFrom(async () => {
          const bytes = open.editor.save();
          if (bytes === null) throw new Error('the editor gave no bytes to save: a slide of the deck is damaged');
          if (open.editor.getDocumentHandle().loadId !== open.loadId) throw new Error(ANOTHER);
          tellPlace(() => words.current?.viewing() ?? null);
          return bytes;
        }, () => open.editor.snapshot().revision, open.revision);
        if (drafts.count !== count) post('dirty'); // typed since, and not in these bytes
      },
      lock: () => {
        settle();
        setLocked(true);
      },
      unlock: () => setLocked(false),
      find: once((data) => {
        words.current.find(data);
        selection.current.own(words.current.selection()?.key ?? null);
      }),
      highlight: once((data) => words.current.highlight(data)),
      view: once((data) => post('viewed', { caret: words.current.view(data) })),
    });
    post('ready', { format: 'pptx', version: VERSION });
    return stop;
  }, []);

  async function ready(editor) {
    const { bytes, revision, key } = opened;
    guard(editor);
    try {
      const { ok } = await editor.load(bytes);
      if (loads.current !== key) return; // another load came meanwhile
      const failure = editor.snapshot().openFailure;
      const baseline = ok && !failure ? editor.save() : null;
      if (baseline === null) {
        post('failed', { message: `the PowerPoint editor could not open the file (${editor.snapshot().openFailure?.code ?? 'a slide is damaged'})` });
        return;
      }
      const { loadId } = editor.getDocumentHandle();
      current.current = { editor, revision, loadId };
      selection.current.now(null);
      words.current = wordsOf(editor);
      setNoted(words.current.noted());
      post('loaded', { revision, baseline });
      watch(editor, loadId, key);
      for (const work of waiting.current.splice(0)) work();
    } catch (error) {
      post('failed', { message: describe(error) });
    }
  }

  /** Tell the page of edits, of the selection and of the slide shown, from here on. */
  function watch(editor, loadId, key) {
    let { revision, currentSlide } = editor.snapshot();
    let timer = null;
    const checkCopies = copyGuard(editor);
    if (slideCount(editor.session.store.package)) checkCopies();
    const soon = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (words.current === null || loads.current !== key) return;
        try {
          const chosen = words.current.selection();
          selection.current.now(chosen?.key ?? null, chosen?.read);
        } catch (error) {
          console.warn('html-mcp: the selection could not be read:', error);
        }
      }, SELECTION_MS);
    };
    editor.subscribe(() => {
      if (loads.current !== key) return;
      const now = editor.snapshot();
      if (editor.getDocumentHandle().loadId !== loadId) {
        post('failed', { message: ANOTHER });
        return;
      }
      if (now.revision !== revision) post('dirty');
      if (now.currentSlide !== currentSlide) tellPlace(words.current.viewing);
      if (now.revision !== revision || now.currentSlide !== currentSlide) {
        setNoted(words.current.noted());
        // Once the change is through, and before anything can ask for a save.
        if (slideCount(editor.session.store.package)) queueMicrotask(checkCopies);
      }
      ({ revision, currentSlide } = now);
      // Words of SmartArt are written neither: the drawing is chosen as a whole.
      if (now.selection.diagramNode) editor.setSelection({ kind: 'shapes', nodeIds: [now.selection.nodeId] });
      soon();
    });
    document.onselectionchange = soon; // the notes box's own
  }

  if (opened === null) return null;
  return (
    <div style={{ height: '100%' }} inert={locked}>
      <PptxEditor key={opened.key} locale={ko} fonts={fonts} mode="edit" openFailure={false} onReady={ready}
        notesPane={{ className: noted ? '' : 'without-notes' }} />
    </div>
  );
}

try {
  createRoot(document.getElementById('editor')).render(<Editor />);
} catch (error) {
  post('failed', { message: describe(error) });
}
