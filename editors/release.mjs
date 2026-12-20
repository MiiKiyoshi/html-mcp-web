// Points html_mcp_web/native/editors.json at a packed bundle uploaded as the release
// editors-<n> of a repository: its URL, its sha256 and size, and the lockfile and rhwp commit it
// was built from. n is the version editors.json names; --version sets a new one (a bump).
//
// usage: node editors/release.mjs --repo <owner>/<name> [--version <n>] [--tarball <file>]
// The tarball is editors/out/html-mcp-web-editors-<n>.tar.gz by default, as pack.mjs writes it.
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const EDITORS = path.dirname(fileURLToPath(import.meta.url));
const MANIFEST = path.join(EDITORS, '..', 'html_mcp_web', 'native', 'editors.json');
const args = process.argv.slice(2);
const option = (name) => (args.includes(name) ? args[args.indexOf(name) + 1] : undefined);
const repo = option('--repo');
if (!repo || !/^[A-Za-z0-9-]+\/[A-Za-z0-9._-]+$/.test(repo)) {
  console.error('usage: node editors/release.mjs --repo <owner>/<name> [--version <n>] [--tarball <file>]');
  process.exit(2);
}
const manifest = JSON.parse(fs.readFileSync(MANIFEST, 'utf8'));
const version = option('--version') ? Number(option('--version')) : manifest.version;
if (!Number.isInteger(version) || version < 1) {
  console.error(`release: ${option('--version')} is not a version`);
  process.exit(2);
}
const asset = `html-mcp-web-editors-${version}.tar.gz`;
const tarball = path.resolve(option('--tarball') ?? path.join(EDITORS, 'out', asset));
const sha256 = (file) => createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const updated = {
  version,
  url: `https://github.com/${repo}/releases/download/editors-${version}/${asset}`,
  sha256: sha256(tarball),
  size: fs.statSync(tarball).size,
  lock_sha256: sha256(path.join(EDITORS, 'package-lock.json')),
  rhwp_commit: JSON.parse(fs.readFileSync(path.join(EDITORS, 'rhwp.json'), 'utf8')).commit,
};
fs.writeFileSync(MANIFEST, `${JSON.stringify(updated, null, 2)}\n`);
console.log(JSON.stringify(updated, null, 2));
