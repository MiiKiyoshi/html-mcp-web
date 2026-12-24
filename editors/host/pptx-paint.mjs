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
// and addresses reach no address in an SVG. A chart not drawn (pptx-charts.mjs) is a grey box.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { resolveSlide } from '@pptx-editor.dev/core/cascade';
import { createHarfBuzzMeasurer, initializeHarfBuzz, installDrawingRenderers, layoutSlide } from '@pptx-editor.dev/core/layout';
import { createSvgDocument, paintSlide, serializeSvgElement } from '@pptx-editor.dev/core/output';
import { imagePartFor, imageSizeEmu, binaryPartOf, presentationInfo, readPptx } from '@pptx-editor.dev/core/store';
import { chartRenderer } from '../shared/pptx-charts.mjs';

const HOST = path.dirname(fileURLToPath(import.meta.url));
const PICTURES = new Set(['png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp', 'svg']);

/** The bundle's fonts, as build.mjs lists them beside this file, with their bytes. */
function bundleFonts() {
  const listed = JSON.parse(fs.readFileSync(path.join(HOST, 'fonts.json'), 'utf8'));
  return listed.map(({ family, bold, italic, file }) => ({ family, bold, italic, file, origin: 'substitute',
    bytes: new Uint8Array(fs.readFileSync(path.join(HOST, '..', file))) }));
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
      undrawn.add(part.replace(/^\//, ''));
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
    const slide = resolveSlide(pkg, index);
    const svg = serializeSvgElement(paintSlide(createSvgDocument(), layoutSlide(slide, measurer),
      { images, imageSize, idPrefix: `s${index + 1}-`, hitTargets: false, frameLabel: () => '' }));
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
