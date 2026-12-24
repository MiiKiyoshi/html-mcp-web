// What the page is told of the owner's selection, the same way by both editors.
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
      last = key;
      send(null);
    },
  };
}
