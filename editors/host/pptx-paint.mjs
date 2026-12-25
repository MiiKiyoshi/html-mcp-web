// Draws a deck's slides without a browser, by pptx-editor's own layout and painter: one SVG a
// slide with its words as live text, for the page a received deck is read on.
//
// The job writes into its folder slide-<n>.svg, n as PowerPoint numbers the slides, and
// paint.json, which it also answers:
//   {"width", "height"           the slide in EMU
//    "slides":   [{"file", "hidden", "charts": [{"part", "drawn"}]}]
//    "fonts":    [{"id", "family", "bold", "italic", "file"}]
//    "pictures": {"media/p1.png": "ppt/media/image1.png"},
//    "undrawn":  ["ppt/media/image2.emf"]}   pictures no browser shows, left out
// The SVGs name a face by its id (font-family="pptx-f1-3"), and "file" is that face's path in the
// bundle. They name a picture as media/p<n>.<ext>, a name made here: the deck's own names, links
// and addresses reach no address in an SVG. A picture that is an SVG itself could run as a page, so
// it is never named: the copy in pixels PowerPoint keeps beside it is, or it is undrawn. A chart not
// drawn (pptx-charts.mjs) is a grey box. A paragraph is one <text>, its pieces <tspan>s with a line
// break and a tab of the file's in them, so its words read as the file has them; a list's mark is one of its own.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { resolveSlide } from '@pptx-editor.dev/core/cascade';
import { createHarfBuzzMeasurer, initializeHarfBuzz, installDrawingRenderers, layoutSlide } from '@pptx-editor.dev/core/layout';
import { createSvgDocument, elementsWithAttribute, paintSlide, serializeSvgElement } from '@pptx-editor.dev/core/output';
import { attr, binaryPartOf, elements, imagePartFor, imageSizeEmu, presentationInfo, readPptx, xmlPartOf } from '@pptx-editor.dev/core/store';
import { chartRenderer } from '../shared/pptx-charts.mjs';

const HOST = path.dirname(fileURLToPath(import.meta.url));
const PICTURES = new Set(['png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp']);

/** The bundle's fonts, as build.mjs lists them beside this file, with their bytes. */
function bundleFonts() {
  const listed = JSON.parse(fs.readFileSync(path.join(HOST, 'fonts.json'), 'utf8'));
  return listed.map(({ family, bold, italic, file }) => ({ family, bold, italic, file, origin: 'substitute',
    bytes: new Uint8Array(fs.readFileSync(path.join(HOST, '..', file))) }));
}

/** Whether *root* shows the picture *rId* in a copy in pixels too: the id is an a:blip's asvg:svgBlip. */
const hasCopy = (root, rId) => elements(root).some((one) => (one.local === 'svgBlip' && attr(one, 'r:embed') === rId) || hasCopy(one, rId));

/** Every text laid out among the *items* of a slide. */
function* textsOf(items) {
  for (const item of items) {
    if (item.text) yield item.text;
    if (item.poster) yield* textsOf([item.poster]);
    for (const cell of item.table?.cells ?? []) if (cell.text) yield cell.text;
    for (const inner of [item.children, item.drawing, item.chart]) if (inner) yield* textsOf(inner);
  }
}

// The painter writes a run's index on what it draws of it (data-run), and nothing that tells the
// paragraph or the line. So each index is made "paragraph line index" first, the line marked "!"
// when it ends in a line break of the file's, a character it covers and does not draw.
function numberLines({ lines }) {
  lines.forEach((line, at) => {
    const last = line.runs.at(-1);
    const broken = last !== undefined && last.start + last.text.length < line.end ? '!' : '';
    // Of a line with an equation the painter pairs runs and marks by their index, so it stays.
    const numbered = line.marks?.length ? [...line.runs, ...line.marks].map((one) => [one, `m${one.runIndex}`]) : line.runs.map((one, index) => [one, index]);
    for (const [one, index] of numbered) one.runIndex = `${line.paragraph} ${at}${broken} ${index}`;
  });
}

/** Makes one <text> of the pieces of each paragraph of the text group *group*. A paragraph with a
 * piece that is turned or set from right to left stays as it was drawn. */
function gather(document, group) {
  const paragraphs = new Map();
  const texts = [...group.children].flatMap((one) => (one.tagName === 'g' ? [...one.children] : [one])).filter((one) => one.tagName === 'text');
  for (const piece of texts) {
    if (piece.getAttribute('data-run') === 'bullet') continue;
    const [paragraph, line, run] = piece.getAttribute('data-run').split(' ');
    if (!paragraphs.has(paragraph)) paragraphs.set(paragraph, []);
    paragraphs.get(paragraph).push({ piece, line, run });
  }
  for (const pieces of paragraphs.values()) {
    if (pieces.some(({ piece }) => piece.parentNode !== group || piece.hasAttribute('transform') || piece.hasAttribute('textLength'))) continue;
    const whole = document.createElementNS(group.namespaceURI, 'text');
    for (const name of ['xml:space', 'style']) whole.setAttribute(name, pieces[0].piece.getAttribute(name));
    group.insertBefore(whole, pieces.at(-1).piece);
    pieces.forEach(({ piece, line, run }, at) => {
      const span = document.createElementNS(group.namespaceURI, 'tspan');
      for (const [name, value] of piece.attributeEntries) if (!whole.hasAttribute(name)) span.setAttribute(name, value);
      const next = pieces[at + 1];
      // A run is drawn in one piece a line, but for its tabs, which are left out.
      const between = next?.line === line ? (next.run === run && !run.startsWith('m') ? '\t' : '') : (next && line.endsWith('!') ? '\n' : '');
      span.textContent = piece.textContent + between;
      whole.appendChild(span);
      piece.remove();
    });
  }
}

/** Draws the deck job.file into the folder job.out. */
export async function paint(job, Refusal) {
  const read = readPptx(new Uint8Array(fs.readFileSync(job.file)));
  if (!read.ok) throw new Refusal(`the PowerPoint editor cannot open the file: ${JSON.stringify(read.error).slice(0, 200)}`);
  const { pkg } = read;
  await initializeHarfBuzz();
  const fonts = bundleFonts();
  const measurer = createHarfBuzzMeasurer(fonts);
  let charts = [];
  installDrawingRenderers({ chart(input) {
    const drawn = chartRenderer(input);
    charts.push({ part: input.chart.partName.replace(/^\//, ''), drawn: drawn !== null });
    return drawn;
  } });

  const [names, undrawn] = [new Map(), new Set()];
  const images = (source, rId) => {
    const part = imagePartFor(pkg, source, rId);
    if (!part) return undefined;
    const kind = path.posix.extname(part).slice(1).toLowerCase();
    if (!PICTURES.has(kind)) {
      if (kind !== 'svg' || !hasCopy(xmlPartOf(pkg, source)?.root, rId)) undrawn.add(part.replace(/^\//, ''));
      return undefined;
    }
    if (!names.has(part)) names.set(part, `media/p${names.size + 1}.${kind}`);
    return names.get(part);
  };
  const imageSize = (source, rId) => {
    const bytes = binaryPartOf(pkg, imagePartFor(pkg, source, rId));
    return bytes && imageSizeEmu(bytes);
  };

  fs.mkdirSync(job.out, { recursive: true });
  const info = presentationInfo(pkg);
  const used = new Set();
  const slides = info.slides.map(({ hidden }, index) => {
    charts = [];
    const laid = layoutSlide(resolveSlide(pkg, index), measurer);
    for (const text of textsOf(laid.items)) numberLines(text);
    const document = createSvgDocument();
    const root = paintSlide(document, laid, { images, imageSize, idPrefix: `s${index + 1}-`, hitTargets: false, frameLabel: () => '' });
    for (const group of [...elementsWithAttribute(root, 'data-pptx-text'), ...elementsWithAttribute(root, 'data-pptx-text-clip')]) gather(document, group);
    const svg = serializeSvgElement(root);
    for (const [id] of svg.matchAll(/pptx-f\d+-\d+/g)) used.add(id);
    const file = `slide-${index + 1}.svg`;
    fs.writeFileSync(path.join(job.out, file), svg);
    return { file, hidden, charts };
  });
  const painted = { width: info.width, height: info.height, slides,
    fonts: measurer.faces.flatMap(({ id }, index) => {
      const { family, bold, italic, file } = fonts[index];
      return used.has(id) ? [{ id, family, bold, italic, file }] : [];
    }),
    pictures: Object.fromEntries([...names].map(([part, name]) => [name, part.replace(/^\//, '')])), undrawn: [...undrawn] };
  fs.writeFileSync(path.join(job.out, 'paint.json'), JSON.stringify(painted, null, 1));
  return painted;
}
