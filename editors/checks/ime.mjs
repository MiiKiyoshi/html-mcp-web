// Composes Hangul in a received file as an input method does (Chrome's Input.imeSetComposition), in a
// body paragraph and in a table cell, saves, takes it back with Ctrl+Z twice and checks that the file
// is back to its bytes.
// usage: node editors/checks/ime.mjs <server-url> <alias>
import { chromium } from 'playwright';
import { openEditor } from './editor.mjs';

const [url, alias] = process.argv.slice(2);
if (!alias) {
  console.error('usage: node editors/checks/ime.mjs <server-url> <alias>');
  process.exit(2);
}
const SYLLABLES = [['ㅎ', '하', '한'], ['ㄱ', '그', '글']];
const browser = await chromium.launch({ channel: 'chrome' });
let failed = false;
const check = (ok, what) => { if (!ok) failed = true; console.log(`  ${ok ? 'ok' : 'FAILED'}: ${what}`); };
try {
  const page = await (await browser.newContext({ viewport: { width: 1400, height: 950 } })).newPage();
  const editor = await openEditor(page, url, alias);
  const keys = await page.context().newCDPSession(page);
  const { body, cell } = await editor.places();
  const read = async (block) => (await editor.text()).split('\n').find((line) => line.startsWith(`${block} `));
  for (const [where, place] of [['a body paragraph', body], ['a table cell', cell]]) {
    console.log(`${alias}: ${where}, ${place?.block ?? 'none'}`);
    if (!place) continue;
    if (await editor.settle(place)) console.log("  rhwp wrote the table's height as it measures it");
    const [start, words] = [await editor.file(), await editor.text()];
    await editor.caret(place);
    for (const steps of SYLLABLES) {
      for (const text of steps) {
        await keys.send('Input.imeSetComposition', { text, selectionStart: text.length, selectionEnd: text.length });
        await page.waitForTimeout(40);
      }
      await keys.send('Input.insertText', { text: steps.at(-1) });
      await page.waitForTimeout(100);
    }
    await editor.save();
    const typed = await read(place.block);
    check(typed.endsWith(`${place.words}한글`), `the file reads "${place.words}한글" (${typed})`);
    for (let press = 0; press < 2; press += 1) {
      await page.keyboard.press('Control+z');
      await page.waitForTimeout(400);
    }
    await editor.save();
    const undone = await editor.file();
    check(await editor.text() === words, `after Ctrl+Z twice the file reads as before (${await read(place.block)})`);
    check(undone.bytes.equals(start.bytes), 'and is back to its bytes');
  }
} finally {
  await browser.close();
}
process.exit(failed ? 1 : 0);
