// The review page on an iPad, as Playwright's WebKit plays one: opens a received file, taps Edit, taps
// into a paragraph, types and waits for Saved, with a screenshot; then opens a large file and records
// the time to `loaded` and the memory where the browser tells it. It needs the review page's own editor
// (#native-frame). usage: node editors/checks/ipad.mjs <server-url> <alias> [<alias of a large file>] [--chrome]
// Playwright's WebKit comes with: npx playwright install webkit (in editors/). It has none for some
// systems, Ubuntu 20.04 among them: --chrome takes the same steps in Chrome with an iPad's screen and
// touch, which says nothing of Safari's memory or its keyboard.
import { chromium, devices, webkit } from 'playwright';
import { openEditor } from './editor.mjs';

const chrome = process.argv.includes('--chrome');
const [url, alias, large] = process.argv.slice(2).filter((one) => one !== '--chrome');
if (!alias) {
  console.error('usage: node editors/checks/ipad.mjs <server-url> <alias> [<alias of a large file>] [--chrome]');
  process.exit(2);
}
const browser = await (chrome ? chromium.launch({ channel: 'chrome' }) : webkit.launch());
const tapEdit = async (page) => page.locator('#native-switch button[data-native-view="edit"]').tap();
try {
  const open = async (name) => {
    const page = await (await browser.newContext({ ...devices['iPad Pro 11 landscape'] })).newPage();
    const editor = await openEditor(page, url, name, tapEdit);
    if (!editor.onPage) throw new Error('this server has no editor on its review page yet');
    console.log(`${name}: loaded in ${editor.loaded} ms`);
    return { page, editor };
  };

  const { page, editor } = await open(alias);
  const { body } = await editor.places();
  await editor.caret(body);
  await page.keyboard.insertText('한글');
  await editor.save();
  const line = (await editor.text()).split('\n').find((one) => one.startsWith(`${body.block} `));
  await page.screenshot({ path: `ipad-${alias}.png` });
  const typed = line.includes('한글');
  console.log(`  ${typed ? 'ok' : 'FAILED'}: ${line}\n  screenshot: ipad-${alias}.png`);
  if (!typed) process.exitCode = 1;
  await page.context().close();

  if (large) {
    const { page: other } = await open(large);
    const used = await other.evaluate(() => performance.memory?.usedJSHeapSize ?? null);
    console.log(`  memory: ${used === null ? 'this browser does not tell' : `${Math.round(used / 2 ** 20)} MB`}`);
    await other.screenshot({ path: `ipad-${large}.png` });
  }
} finally {
  await browser.close();
}
