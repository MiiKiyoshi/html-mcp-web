// What the page is told of the owner's selection and place, the same way by both editors.
import { post } from './protocol.js';

const NONE = { quote: '', prefix: '', suffix: '', block: null, exact: true };

/** The sender of `selection`. *key* names a selection (null for none), so that one is told once. */
export function selectionTeller() {
  let last = null;
  let told = false; // whether the page now holds words
  const send = (fields) => {
    if (fields === null && !told) return;
    told = fields !== null;
    post('selection', fields ?? NONE);
  };
  return {
    /** The selection is now *key*; *read* gives its fields, or null when it holds no words. */
    now(key, read) {
      if (key === last) return;
      last = key;
      send(key === null ? null : read());
    },
    /** The editor itself has just selected *key* for `find`: those are not the owner's words. */
    own(key) {
      if (key === last) return; // it selected nothing: the owner's words are still chosen
      last = key;
      send(null);
    },
  };
}

/** Tell the page where the reader is: *read* gives the fields of `viewing`, or null. */
export function tellPlace(read) {
  try {
    const place = read();
    if (place !== null) post('viewing', place);
  } catch (error) { // no reason to stop a save
    console.warn('html-mcp: the place in the document could not be read:', error);
  }
}
