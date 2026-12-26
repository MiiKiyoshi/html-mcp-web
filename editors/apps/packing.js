// What the Word and PowerPoint editors pack their output with (build.mjs puts it in the place of
// fflate). The output goes to html-mcp-web's page alone, which sends what changed of it. The pictures
// and fonts of a deck, tens of MB packed anew at each save while the reader types, are put in as they
// are; the words, which begin as XML does, are packed as before.
import { Deflate as Packing, deflateSync as packed } from 'fflate';

export * from 'fflate';

const DECLARATION = [0x3c, 0x3f, 0x78, 0x6d, 0x6c]; // <?xml
const level = (data) => (DECLARATION.every((byte, at) => data[at] === byte) ? 6 : 0);

export const deflateSync = (data) => packed(data, { level: level(data) });

/** fflate's Deflate as the editors use it: made with what takes the packed bytes, and pushed slices. */
export class Deflate {
  constructor(take) {
    this.take = take;
  }

  push(slice, last) {
    this.packing ??= new Packing({ level: level(slice) }, this.take);
    this.packing.push(slice, last);
  }
}
