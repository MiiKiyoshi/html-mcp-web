// A received file open in its editor, for ime.mjs, roundtrip.mjs and ipad.mjs: on the review page
// where it has the editor (#native-frame), and else in a frame of this script's own on the same
// server, which saves as the page does (native/baseline, then native/save).
const IN_FRAME = `(async ({ src, file, base }) => {
  const frame = document.createElement('iframe');
  frame.id = 'native-frame';
  frame.style.cssText = 'position:fixed;inset:0;border:0;width:100%;height:100%';
  const said = [];
  addEventListener('message', ({ data }) => said.push(data));
  const answer = async (type) => {
    const until = Date.now() + 60000;
    for (;;) {
      const found = said.findIndex((message) => message.type === type || message.type === 'failed');
      if (found >= 0) {
        const [message] = said.splice(found, 1);
        if (message.type === 'failed') throw new Error(message.message);
        return message;
      }
      if (Date.now() > until) throw new Error('the editor did not answer: ' + type);
      await new Promise((done) => setTimeout(done, 50));
    }
  };
  const send = (message) => frame.contentWindow.postMessage(message, location.origin);
  const post = async (path, body) => {
    const response = await fetch(base + '/' + path, { method: 'POST', body });
    const reply = await response.json();
    if (!response.ok) throw new Error(path.split('?')[0] + ': ' + JSON.stringify(reply));
    return reply;
  };
  document.body.replaceChildren(frame);
  frame.src = src;
  await answer('ready');
  const response = await fetch(base + '/file');
  let revision = Number(response.headers.get('X-Revision'));
  send({ type: 'load', bytes: new Uint8Array(await response.arrayBuffer()), revision, name: file });
  let { baseline } = await answer('loaded');
  window.saveNow = async () => {
    const key = (await post('baseline', baseline)).baseline;
    send({ type: 'flush' });
    const { bytes } = await answer('save');
    ({ revision } = await post('save?' + new URLSearchParams({ base: revision, baseline: key }), bytes));
    baseline = bytes;
  };
})`;

/** Opens the artifact *alias* of the server at *url* in *page* (a Playwright page) and answers how to
 * work in it. *edit* presses Edit as an owner does; the editor opens by itself on a computer. */
export async function openEditor(page, url, alias, edit = async () => {}) {
  const base = `${url}/artifacts/${encodeURIComponent(alias)}/native`;
  const state = await (await fetch(`${base}/state`)).json();
  if (!state.editors) throw new Error(state.reason ?? `${alias}: no editors`);
  const app = state.format === 'docx' ? 'docx' : 'hwp';
  const started = Date.now();
  await page.goto(`${url}/?artifact=${encodeURIComponent(alias)}`);
  const onPage = await page.locator('#native-frame').count() > 0;
  const saved = () => page.waitForFunction(() => document.querySelector('#native-status')?.dataset.state === 'saved',
    null, { timeout: 60000 });
  if (onPage) {
    await edit(page);
    await saved();
  } else {
    await page.goto(`${url}/_editors/${state.editors}/holder`);
    await page.evaluate(`${IN_FRAME}(${JSON.stringify({ base, src: `/_editors/${state.editors}/apps/${app}/index.html`, file: `${alias}.${state.format}` })})`);
  }
  const loaded = Date.now() - started;
  const send = (message) => page.evaluate((one) => document.querySelector('#native-frame').contentWindow.postMessage(one, location.origin), message);
  const file = async () => {
    const response = await fetch(`${base}/file`);
    return { revision: Number(response.headers.get('X-Revision')), bytes: Buffer.from(await response.arrayBuffer()) };
  };
  const text = async () => {
    const answer = await fetch(`${base}/read`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    return (await answer.json()).text;
  };
  /** Puts the caret at the end of *words* in *block*. */
  const caret = async ({ block, words }) => {
    await send({ type: 'find', quote: words, prefix: '', suffix: '', block });
    await page.waitForTimeout(700);
    if (app === 'docx') { // its find leaves the keyboard where it was: a click in the words takes it
      const inner = page.frameLocator('#native-frame');
      await inner.locator('.layout-run-text', { hasText: words.split(' ')[0] }).first().click();
      await send({ type: 'find', quote: words, prefix: '', suffix: '', block });
      await page.waitForTimeout(700);
    }
    // The studio's ArrowRight goes one further than the end of what is selected.
    await page.keyboard.press(app === 'hwp' ? 'End' : 'ArrowRight');
    await page.waitForTimeout(200);
  };
  /** Saves what was typed: the page does by itself after a pause. */
  const save = async () => {
    if (!onPage) return page.evaluate(() => window.saveNow());
    await page.waitForTimeout(2500);
    return saved();
  };

  return {
    app, format: state.format, onPage, loaded, file,

    /** What read_document shows of the file now. */
    text,

    /** The first body paragraph and the first cell with words, as {block, words}. */
    async places() {
      const read = await text();
      const first = (test) => {
        const [, block, words] = read.match(test) ?? [];
        return block ? { block, words: words.trim() } : null;
      };
      return { body: first(/^(b\d+) ¶ (?:\[[^\]]*\] )?([^*{}\n]{8,})$/m), cell: first(/^(t\d+\.r\d+\.c\d+\.p0) ¶ ([^*{}\n]+)$/m) };
    },

    caret,
    save,

    /** A letter typed in a Hangul table's cell and undone, so that what follows starts from a file that
     * holds the table's height as rhwp measures it: rhwp writes that with the first edit in the table,
     * and its undo keeps it. Answers whether that changed the file. */
    async settle(place) {
      if (app !== 'hwp' || !place.block.startsWith('t')) return false;
      const before = await file();
      await caret(place);
      await page.keyboard.type('a');
      await save();
      await page.keyboard.press('Control+z');
      await page.waitForTimeout(300);
      await save();
      return !(await file()).bytes.equals(before.bytes);
    },
  };
}
