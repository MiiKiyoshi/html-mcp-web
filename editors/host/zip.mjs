// One part of a received package, read straight from its zip: for what the editors' models do not
// say (a Hangul 누름틀's guide text, a Word legacy form field's name and state).
import zlib from 'node:zlib';

/** The parts of the zip *bytes* whose names *wanted* accepts, as text, by name. */
export function readParts(bytes, wanted) {
  const data = Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const end = data.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  const parts = new Map();
  if (end < 0) return parts;
  let at = data.readUInt32LE(end + 16);
  for (let count = data.readUInt16LE(end + 10); count > 0 && at + 46 <= data.length; count -= 1) {
    const method = data.readUInt16LE(at + 10);
    const size = data.readUInt32LE(at + 20);
    const nameLength = data.readUInt16LE(at + 28);
    const offset = data.readUInt32LE(at + 42);
    const name = data.toString('utf8', at + 46, at + 46 + nameLength);
    if (wanted(name) && (method === 0 || method === 8)) {
      const start = offset + 30 + data.readUInt16LE(offset + 26) + data.readUInt16LE(offset + 28);
      const raw = data.subarray(start, start + size);
      parts.set(name, (method === 8 ? zlib.inflateRawSync(raw) : raw).toString('utf8'));
    }
    at += 46 + nameLength + data.readUInt16LE(at + 30) + data.readUInt16LE(at + 32);
  }
  return parts;
}

const ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };

/** XML text with its entities read. */
export function unescape(text) {
  return text.replace(/&(#x[0-9A-Fa-f]+|#\d+|amp|lt|gt|quot|apos);/g, (_, name) => (name[0] === '#'
    ? String.fromCodePoint(name[1] === 'x' ? parseInt(name.slice(2), 16) : Number(name.slice(1))) : ENTITIES[name]));
}

/** The value of attribute *name* in the start tag *tag*, or null. */
export function attribute(tag, name) {
  const found = new RegExp(`\\s${name.replace(':', '\\:')}\\s*=\\s*("([^"]*)"|'([^']*)')`).exec(tag);
  return found ? unescape(found[2] ?? found[3]) : null;
}
