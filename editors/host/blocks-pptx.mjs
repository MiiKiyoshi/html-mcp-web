// How a PowerPoint file's slides, shapes and cells are numbered: the refs the agent reads
// (read_document) and the page speaks in, taken from pptx-editor's package tree
// (@pptx-editor.dev/core/store), the same in the host (pptx.mjs) and over an open editor's store.
//
//   s3               the third slide, as PowerPoint numbers them
//   s3.sh2           the third shape of its drawing, from 0 and from the back: an equation box
//                    (mc:AlternateContent) counts as one, though the engine gives it no handle
//   s3.sh2.0         a shape in that group
//   s3.sh2.p0        a paragraph of a shape
//   s3.sh4.r1.c2     a cell of a table
//   s3.n             the slide's notes
import {
  TABLE_MAX_COLUMNS, attr, child, elements, path, presentationInfo, shapeTreeOf, tableAsDrawn, textOf, xmlPartOf,
} from '@pptx-editor.dev/core/store';
import { alternateBranch, isAlternateContent } from '@pptx-editor.dev/core/cascade';

const ATOM = '￼';
const SHAPES = new Set(['sp', 'grpSp', 'pic', 'cxnSp', 'graphicFrame', 'contentPart']);
const FRAMES = [[/\/table$/, 'table'], [/\/chart(ex)?$/, 'chart'], [/\/diagram$/, 'smartart'], [/\/ole$/, 'object']];
const MEDIA = { videoFile: 'video', quickTimeFile: 'video', audioFile: 'audio', wavAudioFile: 'audio' };

/** A ref's parts, or null: {slide} and, by what it names, {notes: true}, or {shape: [2, 0]} with
 * {para}, or {row} and {col}. */
export function parseRef(ref) {
  const match = /^s([1-9]\d{0,5})(?:(\.n)|\.sh(\d{1,6}(?:\.\d{1,6})*)(?:\.p(\d{1,6})|\.r(\d{1,6})\.c(\d{1,6}))?)?$/.exec(ref);
  if (!match) return null;
  const parts = { slide: Number(match[1]) };
  if (match[2]) parts.notes = true;
  if (match[3] !== undefined) parts.shape = match[3].split('.').map(Number);
  if (match[4] !== undefined) parts.para = Number(match[4]);
  if (match[5] !== undefined) [parts.row, parts.col] = [Number(match[5]), Number(match[6])];
  return parts;
}

const on = (value) => value !== undefined && !['0', 'false', 'none'].includes(value);
const isMath = (element) => element.local === 'm' || element.local === 'oMath' || element.local === 'oMathPara';
const holdsMath = (element) => isMath(element) || elements(element).some(holdsMath);

/**
 * A paragraph as the engine counts it: {text, look, held}. *text* has \v for a line break and U+FFFC
 * for an equation, *look(offset)* a character's {bold, italic, underline}, and *held* [{start, end,
 * kind, name, words}] are the parts that are no typed text: a field (such as the slide's number,
 * *number* here) and an equation.
 */
function paragraphOf(element, number) {
  const [looks, held] = [[], []];
  let text = '';
  for (const kid of elements(element)) {
    if (kid.kind === 'run' || kid.kind === 'field') {
      const props = child(kid, 'a:rPr');
      const look = { bold: on(attr(props, 'b')), italic: on(attr(props, 'i')), underline: on(attr(props, 'u')) };
      const name = attr(kid, 'type') ?? '';
      const words = kid.kind === 'field' && name === 'slidenum' && number !== undefined ? String(number) : textOf(child(kid, 'a:t'));
      if (kid.kind === 'field') held.push({ start: text.length, end: text.length + words.length, kind: 'field', name: name || 'field', words });
      for (let index = 0; index < words.length; index += 1) looks.push(look);
      text += words;
    } else if (kid.kind === 'break') {
      looks.push(looks.at(-1) ?? { bold: false, italic: false, underline: false });
      text += '\v';
    } else if (holdsMath(kid)) {
      looks.push({ bold: false, italic: false, underline: false });
      held.push({ start: text.length, end: text.length + 1, kind: 'equation', name: '', words: textOf(kid) });
      text += ATOM;
    }
  }
  return { text, look: (offset) => looks[offset], held };
}

/** The text of a paragraph element of slide *part*, as pptx-editor's own store is told it: a
 * comment on a range of the text keeps its place by this count. */
export function paragraphText(element, pkg, part) {
  const at = presentationInfo(pkg).slides.findIndex((slide) => slide.partName === part);
  return paragraphOf(element, at < 0 ? undefined : at + 1).text;
}

function bodyOf(body, number) {
  return elements(body).filter((element) => element.kind === 'paragraph').map((element) => paragraphOf(element, number));
}

/** *paragraphs* as one, *between* standing between two of them. */
function joined(paragraphs, between) {
  const starts = [];
  let text = '';
  paragraphs.forEach((paragraph, index) => {
    if (index) text += between;
    starts.push(text.length);
    text += paragraph.text;
  });
  const plain = { bold: false, italic: false, underline: false };
  const look = (offset) => {
    const index = starts.findLastIndex((start) => start <= offset);
    return paragraphs[index]?.look(offset - starts[index]) ?? plain;
  };
  const held = paragraphs.flatMap((one, index) => one.held.map((part) => ({ ...part,
    start: part.start + starts[index], end: part.end + starts[index] })));
  return { text, look, held };
}

function tableOf(frame, number) {
  const drawn = tableAsDrawn(frame, TABLE_MAX_COLUMNS);
  if (!drawn) return { rows: 0, columns: 0, cells: [] };
  const { grid, cells } = drawn;
  return { rows: cells.length, columns: drawn.columns,
    // A cell that a merge hides is null: PowerPoint shows and types into the merge's first one.
    cells: cells.map((row, r) => Array.from({ length: drawn.columns }, (_, c) => {
      const block = grid.blocks[grid.owner[r * drawn.columns + c]];
      return block?.row === r && block.col === c && row[c] ? joined(bodyOf(child(row[c], 'a:txBody'), number), '\r') : null;
    })) };
}

/** A shape of the drawing: {id, number, kind, engine, ...}, *id* its element's in the engine's tree, *number*
 * the one the file gives it; *engine* false where the engine gives it no handle. */
function shapeOf(element, root, number, engine) {
  const named = elements(element).map((kid) => child(kid, 'p:cNvPr')).find(Boolean);
  return { id: element.id, number: named && attr(named, 'id'), ...kindOf(element, root, number, engine) };
}

function kindOf(element, root, number, engine) {
  if (isAlternateContent(element)) {
    const branch = elements(element).find((one) => one.local === 'Choice' && holdsMath(one)) ?? alternateBranch(element, root);
    const inside = elements(branch).filter((one) => SHAPES.has(one.local)).map((one) => shapeOf(one, root, number, false));
    if (inside.length === 1) return { ...inside[0], equation: holdsMath(element) };
    return inside.length ? { kind: 'group', engine: false, shapes: inside } : { kind: 'drawing', engine: false };
  }
  const placeholder = path(element, 'p:nvSpPr', 'p:nvPr', 'p:ph');
  switch (element.local) {
    case 'grpSp': return { kind: 'group', engine, shapes: shapesOf(element, root, number, engine) };
    case 'pic': {
      const media = elements(path(element, 'p:nvPicPr', 'p:nvPr')).find((one) => Object.hasOwn(MEDIA, one.local));
      return { kind: media ? MEDIA[media.local] : 'picture', engine };
    }
    case 'graphicFrame': {
      const uri = attr(path(element, 'a:graphic', 'a:graphicData'), 'uri') ?? '';
      const kind = FRAMES.find(([pattern]) => pattern.test(uri))?.[1] ?? 'drawing';
      return kind === 'table' ? { kind, engine, table: tableOf(element, number) } : { kind, engine };
    }
    case 'cxnSp': return { kind: 'line', engine };
    case 'sp': return { kind: 'text', engine, placeholder: placeholder && (attr(placeholder, 'type') ?? 'obj'),
      paragraphs: bodyOf(child(element, 'p:txBody'), number) };
    default: return { kind: 'drawing', engine };
  }
}

function shapesOf(parent, root, number, engine = true) {
  return elements(parent).filter((element) => SHAPES.has(element.local) || isAlternateContent(element))
    .map((element) => shapeOf(element, root, number, engine));
}

/** The notes of a slide as one text, or null for a slide without any; paragraphs parted by \n, as
 * the engine reads and writes them. */
function notesOf(pkg, part) {
  const body = elements(shapeTreeOf(pkg, part)).find((element) => attr(path(element, 'p:nvSpPr', 'p:nvPr', 'p:ph'), 'type') === 'body');
  const text = body && child(body, 'p:txBody');
  return text ? joined(bodyOf(text), '\n') : null;
}

const layoutName = (pkg, part) => attr(child(xmlPartOf(pkg, part)?.root, 'p:cSld'), 'name') ?? '';

/** One slide of *pkg* as it stands, *index* from 0: {part, layout, hidden, shapes, notes}. */
export function slideOf(pkg, index) {
  const slide = presentationInfo(pkg).slides[index];
  const root = xmlPartOf(pkg, slide.partName)?.root;
  return { part: slide.partName, layout: layoutName(pkg, slide.layoutPart), hidden: slide.hidden,
    shapes: shapesOf(shapeTreeOf(pkg, slide.partName), root, index + 1),
    notes: slide.notesPart ? notesOf(pkg, slide.notesPart) : null };
}

export const slideCount = (pkg) => presentationInfo(pkg).slides.length;

/** The shape at *place* ([2, 0]: the first in the third, a group) among *shapes*, or undefined. */
export function shapeAt(shapes, [first, ...rest]) {
  const shape = shapes[first];
  return rest.length ? shape?.shapes && shapeAt(shape.shapes, rest) : shape;
}

/** Every shape of a slide with its ref, groups before what they hold. */
export function* eachShape(shapes, prefix) {
  for (const [index, shape] of shapes.entries()) {
    yield [`${prefix}${index}`, shape];
    if (shape.shapes) yield* eachShape(shape.shapes, `${prefix}${index}.`);
  }
}
