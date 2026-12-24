// The XML of a package's part as fast-xml-parser reads it, in order: a tree of {tag: [children], ':@': attributes}.
import { XMLParser } from 'fast-xml-parser';
import { unescape } from './zip.mjs';

export const tagOf = (node) => Object.keys(node ?? {}).find((key) => key !== ':@');
export const kidsOf = (node) => (node && node[tagOf(node)]) || [];
export const valueOf = (node, name) => {
  const value = node?.[':@']?.[name];
  return value === undefined ? null : unescape(String(value));
};
export const childOf = (node, tag) => kidsOf(node).find((kid) => tagOf(kid) === tag);
export const textOf = (node) => unescape(kidsOf(node).map((kid) => kid['#text'] ?? '').join(''));

/** The top nodes of the part *xml*, or null when it is not one to read. */
export function parsed(xml) {
  if (!xml || /<!DOCTYPE/i.test(xml)) return null;
  try {
    return new XMLParser({ preserveOrder: true, ignoreAttributes: false, attributeNamePrefix: '', trimValues: false,
      parseTagValue: false, parseAttributeValue: false, processEntities: false }).parse(xml);
  } catch {
    return null;
  }
}
