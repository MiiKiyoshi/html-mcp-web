// The Word editor's page: eigenpal's editor with the fonts this bundle ships (no web fonts), spoken
// to in the page's protocol (../protocol.js).
import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { DocxEditor, useFonts } from '@docx-editor.dev/react';
import { packagedFonts } from '@docx-editor.dev/fonts';
import { cjkFonts } from '@docx-editor.dev/fonts-cjk/browser';
import '@docx-editor.dev/react/styles.css';
import { VERSION, describe, listen, post, saveFrom } from '../protocol.js';

function Editor() {
  const fonts = useFonts(packagedFonts(), cjkFonts());
  // The document open now: its bytes, its revision, and a key that remounts the editor per load.
  const [opened, setOpened] = useState(null);
  const [locked, setLocked] = useState(false);
  const editor = useRef(null);
  const current = useRef(null);
  // How many edits the owner has made, so a save can tell whether one came while it exported.
  const edits = useRef(0);

  useEffect(() => {
    let loads = 0;
    const stop = listen({
      load: (data) => {
        current.current = null;
        const bytes = data.bytes instanceof Uint8Array ? data.bytes : new Uint8Array(data.bytes);
        setOpened({ bytes, revision: data.revision, key: (loads += 1) });
      },
      flush: async () => {
        const open = current.current;
        if (open === null || editor.current === null) throw new Error('no document is loaded to save');
        await saveFrom(async () => {
          const bytes = await editor.current.save();
          if (bytes === null) throw new Error('the editor gave no bytes to save');
          return new Uint8Array(bytes);
        }, () => edits.current, open.revision);
      },
      lock: () => setLocked(true),
      unlock: () => setLocked(false),
      find: () => {},
      highlight: () => {},
      view: () => {},
    });
    post('ready', { format: 'docx', version: VERSION });
    return stop;
  }, []);

  async function ready(instance) {
    const failure = instance.snapshot().openFailure;
    if (failure) {
      post('failed', { message: `the Word editor could not open the file (${failure.code})` });
      return;
    }
    try {
      const baseline = new Uint8Array(await instance.save());
      current.current = opened;
      post('loaded', { revision: opened.revision, baseline });
    } catch (error) {
      post('failed', { message: describe(error) });
    }
  }

  function changed(change) {
    // A load or a refresh is the editor's own; an edit has no source.
    if (change.source || current.current === null) return;
    edits.current += 1;
    post('dirty');
  }

  if (opened === null) return null;
  return (
    <div style={{ height: '100%' }} inert={locked}>
      <DocxEditor key={opened.key} ref={editor} document={opened.bytes} fonts={fonts} mode="edit"
        openFailure={false} onReady={ready} onChange={changed} />
    </div>
  );
}

try {
  createRoot(document.getElementById('editor')).render(<Editor />);
} catch (error) {
  post('failed', { message: describe(error) });
}
