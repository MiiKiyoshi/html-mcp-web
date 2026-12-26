// A file sent between the page and the server without what the other side holds of it already, as
// html_mcp_web/native/thin.py says. A deck of 24 MB whose words were changed is 40 KB on the line.
//
// thin(bytes, held) gives the body to send of the file *bytes* to a server that holds *held*, or that
// holds nothing when it is null; and null for a file that is not a zip read here. unlisted(listing,
// part) gives the file the server listed, part(sha256) giving the packed bytes of a large part: a zip
// of the same parts, none of them packed. The browser unpacks them beside the page, several at a
// time, where the editors would do it one by one while the page stands still. same(a, b) is whether
// two are equal.

// The smallest packed part looked for in the file held: a smaller one is sent.
const LARGE = 4096;
// The most a file may be unpacked and be given to an editor so.
const MOST_LOOSE = 150e6;
const STORED = 0;
const DEFLATED = 8;
const UTF8 = 0x800;

export function same(a, b) {
  if (a.length !== b.length) return false;
  for (let at = 0; at < a.length; at += 1) if (a[at] !== b[at]) return false;
  return true;
}

const through = async (data, stream) => new Uint8Array(await new Response(new Blob([data]).stream().pipeThrough(stream)).arrayBuffer());
const inflated = ({ method, data }) => (method === STORED ? data : through(data, new DecompressionStream("deflate-raw")));

// The parts of the zip *bytes* in their order, by name, or null where one is none of these: read
// once, whole, stored or deflated, not encrypted, and of a name every reader reads alike.
function partsOf(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let end = bytes.length - 22;
  while (end >= 0 && end > bytes.length - 65558 && view.getUint32(end, true) !== 0x06054b50) end -= 1;
  if (end < 0 || view.getUint32(end, true) !== 0x06054b50) return null;
  const parts = new Map();
  let at = view.getUint32(end + 16, true);
  for (let left = view.getUint16(end + 10, true); left > 0; left -= 1) {
    if (view.getUint32(at, true) !== 0x02014b50) return null;
    const flags = view.getUint16(at + 8, true);
    const method = view.getUint16(at + 10, true);
    const length = view.getUint32(at + 20, true);
    const named = view.getUint16(at + 28, true);
    const head = view.getUint32(at + 42, true);
    const raw = bytes.subarray(at + 46, at + 46 + named);
    if ((flags & 1) || (method !== STORED && method !== DEFLATED) || !((flags & UTF8) || raw.every((byte) => byte < 128))) return null;
    const name = new TextDecoder("utf-8", { fatal: true }).decode(raw);
    const start = head + 30 + view.getUint16(head + 26, true) + view.getUint16(head + 28, true);
    if (parts.has(name) || start + length > bytes.length) return null;
    parts.set(name, { name, method, crc: view.getUint32(at + 16, true), size: view.getUint32(at + 24, true),
      data: bytes.subarray(start, start + length) });
    at += 46 + named + view.getUint16(at + 30, true) + view.getUint16(at + 32, true);
  }
  return parts;
}

async function alike(one, other) {
  if (one.crc !== other.crc || one.size !== other.size) return false;
  if (one.method === other.method && same(one.data, other.data)) return true;
  return same(await inflated(one), await inflated(other));
}

export async function thin(bytes, held) {
  const parts = partsOf(bytes);
  const there = held === null ? new Map() : partsOf(held);
  if (parts === null || there === null) return null;
  const listed = await Promise.all(Array.from(parts.values(), async (part) => {
    const { name, method, size, crc, data } = part;
    const other = data.length < LARGE ? undefined : there.get(name);
    if (other !== undefined && await alike(part, other)) return { line: [name, method, size, crc, null], data: null };
    if (data.length < LARGE) return { line: [name, method, size, crc, data.length], data };
    // The editors leave a picture they write unpacked.
    const small = await through(await inflated(part), new CompressionStream("deflate-raw"));
    return { line: [name, DEFLATED, size, crc, small.length], data: small };
  }));
  return new Blob([JSON.stringify(listed.map(({ line }) => line)), "\n", ...listed.flatMap(({ data }) => (data === null ? [] : [data]))]);
}

// A zip of *parts*, [name, method, size, crc, data] each, as they are packed.
function zipped(parts) {
  const names = parts.map(([name]) => new TextEncoder().encode(name));
  const ends = names.reduce((sum, name) => sum + 46 + name.length, 22);
  const out = new Uint8Array(parts.reduce((sum, [, , , , data], nth) => sum + 30 + names[nth].length + data.length, ends));
  const view = new DataView(out.buffer);
  let at = 0;
  let central = out.length - ends;
  const from = central;
  for (const [nth, [, method, size, crc, data]] of parts.entries()) {
    const fields = (place) => {
      view.setUint16(place, 20, true);
      view.setUint16(place + 2, UTF8, true);
      view.setUint16(place + 4, method, true);
      view.setUint16(place + 8, 0x21, true); // 1 January 1980
      view.setUint32(place + 10, crc, true);
      view.setUint32(place + 14, data.length, true);
      view.setUint32(place + 18, size, true);
      view.setUint16(place + 22, names[nth].length, true);
    };
    view.setUint32(at, 0x04034b50, true);
    fields(at + 4);
    out.set(names[nth], at + 30);
    out.set(data, at + 30 + names[nth].length);
    view.setUint32(central, 0x02014b50, true);
    view.setUint16(central + 4, 20, true);
    fields(central + 6);
    view.setUint32(central + 42, at, true);
    out.set(names[nth], central + 46);
    at += 30 + names[nth].length + data.length;
    central += 46 + names[nth].length;
  }
  view.setUint32(central, 0x06054b50, true);
  view.setUint16(central + 8, parts.length, true);
  view.setUint16(central + 10, parts.length, true);
  view.setUint32(central + 12, central - from, true);
  view.setUint32(central + 16, from, true);
  return out;
}

export async function unlisted(listing, part) {
  let at = listing.indexOf(10) + 1;
  const listed = JSON.parse(new TextDecoder().decode(listing.subarray(0, at)));
  if (listed === null) return listing.slice(at);
  const loose = listed.reduce((sum, [, , size]) => sum + size, 0) <= MOST_LOOSE;
  return zipped(await Promise.all(listed.map(async ([name, method, size, crc, there]) => {
    const own = typeof there === "number";
    const data = own ? listing.subarray(at, at += there) : await part(there);
    if (!loose) return [name, method, size, crc, data];
    const all = await inflated({ method, data });
    if (all.length !== size) throw new Error(`${name} came cut short`);
    return [name, STORED, size, crc, all];
  })));
}
