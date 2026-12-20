// Packs the folder build.mjs wrote into the release asset html-mcp-web downloads, the same bytes
// for the same folder: entries in sorted order, each a file with mode 644, owner 0, time 0, and
// a gzip header with no time and no system. A member name over 100 characters fails, which keeps
// the plain tar header and, on Windows, the unpacked paths well inside 260 characters.
//
// usage: node editors/pack.mjs [--dist <dir>] [--out <file>]
// By default editors/dist into editors/out/html-mcp-web-editors-<n>.tar.gz, where n is the
// version html_mcp_web/native/editors.json names. Prints the file, its size and its sha256.
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

const EDITORS = path.dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const option = (name) => (args.includes(name) ? args[args.indexOf(name) + 1] : undefined);
const version = JSON.parse(fs.readFileSync(path.join(EDITORS, '..', 'html_mcp_web', 'native', 'editors.json'), 'utf8')).version;
const DIST = path.resolve(option('--dist') ?? path.join(EDITORS, 'dist'));
const OUT = path.resolve(option('--out') ?? path.join(EDITORS, 'out', `html-mcp-web-editors-${version}.tar.gz`));
const LONGEST = 100;

function fail(message) {
  console.error(`pack: ${message}`);
  process.exit(1);
}

/** A ustar header of 512 bytes for a regular file. */
function header(name, size) {
  const block = Buffer.alloc(512);
  const field = (offset, length, value) => block.write(value, offset, length, 'utf8');
  const octal = (offset, length, value) => field(offset, length, `${value.toString(8).padStart(length - 1, '0')}\0`);
  field(0, 100, name);
  octal(100, 8, 0o644);
  octal(108, 8, 0);
  octal(116, 8, 0);
  octal(124, 12, size);
  octal(136, 12, 0);
  block.fill(' ', 148, 156); // the checksum counts its own field as spaces
  field(156, 1, '0');
  field(257, 6, 'ustar\0');
  field(263, 2, '00');
  let sum = 0;
  for (const byte of block) sum += byte;
  field(148, 8, `${sum.toString(8).padStart(6, '0')}\0 `);
  return block;
}

if (!fs.existsSync(path.join(DIST, 'bundle.json'))) fail(`${DIST} holds no bundle.json; run build.mjs first`);
const names = [];
for (const entry of fs.readdirSync(DIST, { recursive: true, withFileTypes: true })) {
  const full = path.join(entry.parentPath ?? entry.path, entry.name);
  const name = path.relative(DIST, full).split(path.sep).join('/');
  if (entry.isSymbolicLink()) fail(`${name} is a link`);
  if (!entry.isFile()) continue;
  if (Buffer.byteLength(name) > LONGEST) fail(`${name} is longer than ${LONGEST} characters`);
  names.push(name);
}
names.sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)));
const parts = [];
for (const name of names) {
  const data = fs.readFileSync(path.join(DIST, ...name.split('/')));
  parts.push(header(name, data.length), data, Buffer.alloc((512 - (data.length % 512)) % 512));
}
parts.push(Buffer.alloc(1024));
const packed = zlib.gzipSync(Buffer.concat(parts), { level: 9 });
packed.writeUInt32LE(0, 4); // no time
packed[9] = 255; // no system: the byte zlib sets differs between Windows and the others
fs.mkdirSync(path.dirname(OUT), { recursive: true });
fs.writeFileSync(OUT, packed);
console.log(OUT);
console.log(`${names.length} files, ${packed.length} bytes`);
console.log(`sha256 ${createHash('sha256').update(packed).digest('hex')}`);
