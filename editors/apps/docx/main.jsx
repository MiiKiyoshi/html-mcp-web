// The Word editor's page: eigenpal's editor with the fonts this bundle ships (no web fonts), spoken
// to in the page's protocol (../protocol.js).
import { useCallback, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { DocxEditor, useFonts } from '@docx-editor.dev/react';
import { packagedFonts } from '@docx-editor.dev/fonts';
import { executeImageCommand } from '@docx-editor.dev/core/editor';
import { cjkFonts } from '@docx-editor.dev/fonts-cjk/browser';
import '@docx-editor.dev/react/styles.css';
import { ANOTHER, VERSION, describe, keepKeys, listen, post, saveFrom } from '../protocol.js';
import { selectionTeller, tellPlace } from '../selection.js';
import { wordsOf } from './words.js';

// How long the selection rests before the page is told of it.
const SELECTION_MS = 200;
// How long a scroll rests before the page is told where it ended.
const SCROLL_MS = 300;
// The menus without the rows this bundle has nothing to do with. No bug report on github.com with this
// page's address. In File only Page setup: another document opened here would be saved over this
// artifact, Save writes a file to the downloads, and Export and Print need packages that are not here,
// as do the rows of NEVER, which would stand greyed for good. The editor's own keys for Open and Save,
// Ctrl+O and Ctrl+S, do nothing.
const NEVER = ['review.revisionMarkup', 'review.previousChange', 'review.nextChange', 'review.acceptAllChanges', 'review.rejectAllChanges',
  'review.compareDocuments'];
const gone = (slot) => <DocxEditor.Menu.Item key={slot} slotId={slot} hidden />;
const MENU = { reportIssue: false, onOpen() {}, onSave() {}, children: [
  <DocxEditor.Menu.File key="file" preset={false}><DocxEditor.Menu.PageSetup /></DocxEditor.Menu.File>,
  <DocxEditor.Menu.Format key="format">{gone('layout.hyphenation')}</DocxEditor.Menu.Format>,
  <DocxEditor.Menu.Review key="review">{NEVER.map(gone)}</DocxEditor.Menu.Review>,
] };

// The menu keeps the input its Open reads a document from. Nothing read there may reach the editor.
window.addEventListener('change', (event) => {
  if (event.target.type === 'file' && event.target.accept.includes('.docx')) event.stopImmediatePropagation();
}, true);
// A file let go beside the text would otherwise be opened by the browser in the editor's place.
for (const type of ['dragover', 'drop']) window.addEventListener(type, (event) => event.preventDefault());

// The editor hands each font to the browser as bytes, which are decoded on the spot and hold the page
// up. From an address the browser decodes them beside the page. The editor waits for load() either way.
const Face = window.FontFace;
window.FontFace = class extends Face {
  constructor(family, source, descriptors) {
    const address = typeof source === 'string' ? null : URL.createObjectURL(new Blob([source]));
    super(family, address === null ? source : `url("${address}")`, descriptors);
    if (address === null) return;
    const done = () => URL.revokeObjectURL(address);
    this.loaded.then(done, done);
  }
};

keepKeys();

const PICTURES = ['image/png', 'image/jpeg', 'image/gif'];

/** A button that puts another picture in the place of the inline one selected in *instance*, with its
 * size and its words kept. */
function ReplacePicture({ instance }) {
  const [shown, setShown] = useState(false);
  const chooser = useRef(null);
  useEffect(() => {
    const look = () => {
      const image = instance.snapshot().image;
      setShown(image?.kind === 'inline' && image.resourceStatus === 'ready');
    };
    look();
    return instance.on('selectionChange', look);
  }, [instance]);

  async function replace(event) {
    const file = event.target.files[0];
    event.target.value = ''; // the same file can be chosen again
    if (!file) return;
    try {
      if (!PICTURES.includes(file.type)) throw new Error('it takes a PNG, JPEG or GIF');
      const done = await executeImageCommand(instance, { type: 'replaceImage', data: new Uint8Array(await file.arrayBuffer()), mime: file.type });
      if (!done.ok) throw new Error(done.reason);
    } catch (error) {
      post('failed', { message: `the picture was not replaced: ${describe(error)}` });
    }
  }

  return (
    <>
      <input ref={chooser} className="replace-picture" type="file" accept={PICTURES.join()} hidden onChange={replace} />
      <button className="replace-picture" type="button" hidden={!shown} onMouseDown={(event) => event.preventDefault()}
        onClick={() => chooser.current.click()}>Replace picture</button>
    </>
  );
}

function Editor() {
  const resolve = useFonts(packagedFonts(), cjkFonts());
  // How many times fonts are being fetched now: the text is laid out anew when they have come.
  const fetching = useRef(0);
  const fonts = useCallback(async (request) => {
    fetching.current += 1;
    try {
      return await resolve(request);
    } finally {
      fetching.current -= 1;
    }
  }, [resolve]);
  // The document open now: its bytes, its revision, and a key that remounts the editor per load.
  const [opened, setOpened] = useState(null);
  const [locked, setLocked] = useState(false);
  // The editor of the open document, once it is loaded.
  const [loaded, setLoaded] = useState(null);
  const editor = useRef(null);
  const current = useRef(null);
  // How many edits the owner has made, so a save can tell whether one came while it exported.
  const edits = useRef(0);
  // The open document's words (words.js), its selection as the page knows it, and what the page
  // asked to be shown while the document was still opening.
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
        setLoaded(null);
        const bytes = data.bytes instanceof Uint8Array ? data.bytes : new Uint8Array(data.bytes);
        setOpened({ bytes, revision: data.revision, name: data.name, key: (loads.current += 1) });
      },
      flush: async () => {
        const open = current.current;
        if (open === null || editor.current === null) throw new Error('no document is loaded to save');
        await saveFrom(async () => {
          const bytes = await editor.current.save();
          if (bytes === null) throw new Error('the editor gave no bytes to save');
          if (editor.current.getDocumentHandle()?.loadId !== open.loadId) throw new Error(ANOTHER);
          tellPlace(() => words.current?.viewing() ?? null);
          return new Uint8Array(bytes);
        }, () => edits.current, open.revision);
      },
      lock: () => setLocked(true),
      unlock: () => setLocked(false),
      find: once((data) => {
        words.current.find(data);
        selection.current.own(words.current.selection()?.key ?? null);
      }),
      highlight: once((data) => words.current.highlight(data)),
      view: once((data) => post('viewed', { caret: words.current.view(data) })),
    });
    let timer = null;
    const scrolled = () => {
      clearTimeout(timer);
      timer = setTimeout(() => { if (words.current !== null) tellPlace(words.current.viewing); }, SCROLL_MS);
    };
    window.addEventListener('scroll', scrolled, true);
    post('ready', { format: 'docx', version: VERSION });
    return () => {
      stop();
      window.removeEventListener('scroll', scrolled, true);
    };
  }, []);

  async function ready(instance) {
    const failure = instance.snapshot().openFailure;
    if (failure) {
      post('failed', { message: `the Word editor could not open the file (${failure.code})` });
      return;
    }
    try {
      const baseline = new Uint8Array(await instance.save());
      if (loads.current !== opened.key) return; // another load came meanwhile
      current.current = { ...opened, loadId: instance.getDocumentHandle().loadId };
      selection.current.now(null);
      words.current = wordsOf(instance, () => edits.current, () => fetching.current > 0);
      setLoaded(instance);
      post('loaded', { revision: opened.revision, baseline, tracking: instance.surface.session.trackingSettings().trackRevisions });
      let timer = null;
      instance.on('selectionChange', () => {
        clearTimeout(timer);
        timer = setTimeout(tell, SELECTION_MS);
      });
      for (const work of waiting.current.splice(0)) work();
    } catch (error) {
      post('failed', { message: describe(error) });
    }
  }

  function tell() {
    if (words.current === null || loads.current !== opened.key) return;
    try {
      const chosen = words.current.selection();
      selection.current.now(chosen?.key ?? null, chosen?.read);
    } catch (error) {
      console.warn('html-mcp: the selection could not be read:', error);
    }
  }

  function changed(change) {
    if (current.current === null) return;
    // A refresh is the editor's own; an edit has no source. Another document is said at once.
    if (change.source === 'load') post('failed', { message: ANOTHER });
    if (change.source) return;
    edits.current += 1;
    post('dirty');
  }

  if (opened === null) return null;
  return (
    <div style={{ height: '100%' }} inert={locked}>
      <DocxEditor key={opened.key} ref={editor} document={opened.bytes} title={opened.name} fonts={fonts} mode="edit" menu={MENU}
        openFailure={false} onReady={ready} onChange={changed} />
      {loaded && <ReplacePicture instance={loaded} />}
    </div>
  );
}

try {
  createRoot(document.getElementById('editor')).render(<Editor />);
} catch (error) {
  post('failed', { message: describe(error) });
}
