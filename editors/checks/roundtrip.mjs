// Types into received files in their editors, saves, undoes it and saves again, and prints what each
// save changed in the file (tests/received.py's zip_report). Exits 0 only when a save changed no
// part but the document's own, and the undo brought the file back to its bytes (in a Hangul
// table, once rhwp has written the table's height: settle() in editor.mjs).
// usage: node editors/checks/roundtrip.mjs <server-url> <alias>...
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
import { openEditor } from './editor.mjs';
import { python } from './samples.mjs';

const [url, ...aliases] = process.argv.slice(2);
if (!aliases.length) {
  console.error('usage: node editors/checks/roundtrip.mjs <server-url> <alias>...');
  process.exit(2);
}
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const OUT = fs.mkdtempSync(path.join(os.tmpdir(), 'roundtrip-'));
const report = (before, after) => {
  const files = [before, after].map((bytes, index) => {
    const file = path.join(OUT, String(index));
    fs.writeFileSync(file, bytes);
    return file;
  });
  return JSON.parse(execFileSync(python(), ['-c', 'import json, pathlib, sys; from tests.received import zip_report; '
    + 'print(json.dumps(zip_report(*(pathlib.Path(one).read_bytes() for one in sys.argv[1:]))))', ...files], { cwd: ROOT, encoding: 'utf8' }));
};
const line = ({ same, changed, added, removed, lines, order_kept: ordered }) => `${same.length} parts the same, changed ${JSON.stringify(lines)}`
  + `${changed.length ? '' : ' (nothing)'}, added ${added.length}, removed ${removed.length}${ordered ? '' : ', order lost'}`;

const browser = await chromium.launch({ channel: 'chrome' });
let failed = false;
const check = (ok, what) => { if (!ok) { failed = true; console.log(`  FAILED: ${what}`); } };
try {
  for (const alias of aliases) {
    const context = await browser.newContext({ viewport: { width: 1400, height: 950 } });
    const page = await context.newPage();
    const editor = await openEditor(page, url, alias);
    const main = editor.format === 'docx' ? /^word\/document\.xml$/ : /^(Contents\/section\d+\.xml|Preview\/.*)$/;
    console.log(`${alias} (${editor.onPage ? 'on the review page' : 'in a frame of its own'}), loaded in ${editor.loaded} ms`);
    const { body, cell } = await editor.places();
    for (const place of [body, cell].filter(Boolean)) {
      const received = await editor.file();
      if (await editor.settle(place)) {
        console.log(`  first edit in ${place.block}, undone: ${line(report(received.bytes, (await editor.file()).bytes))} (rhwp's own height of the table)`);
      }
      const start = await editor.file();
      await editor.caret(place);
      await page.keyboard.type('ab');
      await editor.save();
      const typed = await editor.file();
      const first = report(start.bytes, typed.bytes);
      console.log(`  typed in ${place.block}: revision ${typed.revision}, ${line(first)}`);
      check(typed.revision > start.revision && first.changed.length > 0, 'the save changed nothing');
      check([...first.changed, ...first.added, ...first.removed].every((name) => main.test(name)) && first.order_kept, 'a part besides the document changed');
      for (let press = 0; press < 2; press += 1) {
        await page.keyboard.press('Control+z');
        await page.waitForTimeout(300);
        if (editor.app === 'docx') break; // letters typed in a row are one step there
      }
      await editor.save();
      const undone = await editor.file();
      console.log(`  undone: revision ${undone.revision}, ${line(report(start.bytes, undone.bytes))}`);
      check(undone.bytes.equals(start.bytes), 'the undo did not bring the file back to its bytes');
    }
    await context.close();
  }
} finally {
  await browser.close();
  fs.rmSync(OUT, { recursive: true, force: true });
}
process.exit(failed ? 1 : 0);
