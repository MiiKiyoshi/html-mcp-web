// Writes the received files the probe opens, from tests/received.py, into a folder.
// usage: node editors/checks/samples.mjs <out-dir>
// The Python is HTML_MCP_PYTHON when set, else the repository's .venv, else python3 (3.10+).
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');

/** The sample names and the tests/received.py builder that writes each. */
export const SAMPLES = {
  'hangul.hwpx': 'hangul_sample',
  'word.docx': 'word_sample',
  'hard.hwpx': 'hard_hwpx',
  'hard.docx': 'hard_docx',
};

export function python() {
  if (process.env.HTML_MCP_PYTHON) return process.env.HTML_MCP_PYTHON;
  for (const venv of [['.venv', 'bin', 'python'], ['.venv', 'Scripts', 'python.exe']]) {
    const candidate = path.join(ROOT, ...venv);
    if (fs.existsSync(candidate)) return candidate;
  }
  return process.platform === 'win32' ? 'python' : 'python3';
}

/** Writes every sample into outDir (Python writes the files, so no bytes pass through a pipe)
 * and answers {name: path}. */
export function writeSamples(outDir) {
  fs.mkdirSync(outDir, { recursive: true });
  const script = [
    'import json, pathlib, sys',
    'from tests import received',
    'out = pathlib.Path(sys.argv[1])',
    'for name, builder in json.loads(sys.argv[2]).items():',
    '    (out / name).write_bytes(getattr(received, builder)())',
  ].join('\n');
  execFileSync(python(), ['-c', script, path.resolve(outDir), JSON.stringify(SAMPLES)],
    { cwd: ROOT, stdio: ['ignore', 'inherit', 'inherit'] });
  return Object.fromEntries(Object.keys(SAMPLES).map((name) => [name, path.join(path.resolve(outDir), name)]));
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  if (process.argv.length < 3) {
    console.error('usage: node editors/checks/samples.mjs <out-dir>');
    process.exit(2);
  }
  for (const [name, file] of Object.entries(writeSamples(process.argv[2]))) {
    console.log(name, fs.statSync(file).size, 'bytes');
  }
}
