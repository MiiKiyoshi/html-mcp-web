"""The editors' pages' protocol code (editors/apps/protocol.js), run in Node against a stand-in for
the page and an editor, without the bundle."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.native import NODE

PROTOCOL = Path(__file__).resolve().parent.parent / "editors" / "apps" / "protocol.js"

# The page is a parent window that records what it is sent; the editor's version moves when the
# script says the owner typed.
SCRIPT = """
const sent = [];
globalThis.window = { location: { origin: 'http://127.0.0.1' },
  parent: { postMessage: (message) => sent.push(message.type) } };
const { saveFrom } = await import('./protocol.mjs');
let version = 4;
const typeDuringExport = %s;
const base = await saveFrom(async () => {
  await new Promise((resolve) => setTimeout(resolve, 10));
  if (typeDuringExport) version += 1; // a keystroke lands while the editor exports
  return new Uint8Array([1, 2, 3]);
}, async () => version, 7);
console.log(JSON.stringify({ sent, base, version }));
"""


@pytest.mark.skipif(NODE is None, reason="Node 20.16 or later required")
@pytest.mark.parametrize("typed", [True, False], ids=["typed-during-export", "quiet"])
def test_a_keystroke_during_a_save_is_marked_dirty_after_it(tmp_path, typed):
    shutil.copyfile(PROTOCOL, tmp_path / "protocol.mjs")
    (tmp_path / "check.mjs").write_text(SCRIPT % ("true" if typed else "false"), encoding="utf-8")
    done = subprocess.run([NODE, "check.mjs"], cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    # The save is clean up to the version read before the export, so the editor's next look at
    # its version (the Hangul page's watch, or this dirty) still sees the keystroke as unsaved.
    assert answer["base"] == 4
    assert answer["sent"] == (["save", "dirty"] if typed else ["save"])
