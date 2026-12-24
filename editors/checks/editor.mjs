// A received file open in its editor on the review page, for ime.mjs, roundtrip.mjs and ipad.mjs.

/** Opens the artifact *alias* of the server at *url* in *page* (a Playwright page) and answers how to
 * work in it. *edit* presses Edit as an owner does; the editor opens by itself on a computer. */
export async function openEditor(page, url, alias, edit = async () => {}) {
  const base = `${url}/artifacts/${encodeURIComponent(alias)}/native`;
  const state = await (await fetch(`${base}/state`)).json();
  if (!state.editors) throw new Error(state.reason ?? `${alias}: no editors`);
  const app = state.format === 'docx' ? 'docx' : 'hwp';
  const started = Date.now();
  await page.goto(`${url}/?artifact=${encodeURIComponent(alias)}`);
  const saved = () => page.waitForFunction(() => document.querySelector('#native-status')?.dataset.state === 'saved',
    null, { timeout: 60000 });
  await edit(page);
  await saved();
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
    await page.waitForTimeout(2500);
    return saved();
  };

  return {
    app, format: state.format, loaded, file,

    /** What read_document shows of the file now. */
    text,

    /** The first body paragraph and the first cell with words, as {block, words}. */
    async places() {
      const read = await text();
      const first = (test) => {
        const [, block, words] = read.match(test) ?? [];
        return block ? { block, words: words.trim() } : null;
      };
      // A style's name stands in brackets before a paragraph's words, which it is never taken for.
      return { body: first(/^(b\d+) ¶ (?:\[[^\]]*\] )?([^*{}\n[]{4,})$/m), cell: first(/^(t\d+\.r\d+\.c\d+\.p0) ¶ ([^*{}\n]+)$/m) };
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
