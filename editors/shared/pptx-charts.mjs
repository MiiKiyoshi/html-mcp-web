// Draws a chart of a PowerPoint slide from the values its part keeps, for pptx-editor's drawing hook
// (installDrawingRenderers of @pptx-editor.dev/core/layout, which draws none of its own and shows
// a grey box). The host's painter (../host/pptx-paint.mjs) and the editor's page both install it.
//
// A chart drawn wrong is worse than the grey box, so every element of the part is one this file
// knows, or the answer is null: columns and bars (clustered, stacked, 100 %), lines, areas, pies,
// doughnuts, scatter and bubble charts are drawn, with one value axis. Two kinds in one plot,
// secondary axes, log scales, date axes, trend lines, error bars, 3D, radar and stock charts stay
// a box, and so does a number format or a label this file cannot write as PowerPoint would.
// Nothing here is Node's or the browser's.
import { resolveFillElement, schemeColor } from '@pptx-editor.dev/core/cascade';

const POINT = 12700;
const GREY = { r: 134, g: 134, b: 134, a: 1 };

/** Something the renderer does not draw: the chart stays a box. */
class Unknown extends Error {}
const unknown = (what) => { throw new Unknown(what); };

// ---------------------------------------------------------------- reading the part
const kids = (element) => (element?.children ?? []).filter((one) => one.type === 'element');
const all = (element, name) => kids(element).filter((one) => one.local === name);
const kid = (element, name) => kids(element).find((one) => one.local === name);
const at = (element, ...names) => names.reduce((inside, name) => kid(inside, name), element);
const attribute = (element, name) => element?.attrs.find((one) => one.local === name && !one.ns)?.value;
const words = (element) => (element?.children ?? []).map((one) => (one.type === 'text' ? one.value : words(one))).join('');
/** The val of the child *name*: *missing* without the child, *bare* for a child without a val. */
const val = (element, name, missing, bare = missing) => {
  const one = kid(element, name);
  return one ? attribute(one, 'val') ?? bare : missing;
};
const flag = (element, name, missing = false) => {
  const value = val(element, name, missing ? '1' : '0', '1');
  return value === '1' || value === 'true';
};
/** A flag that has to be in the file: programs do not agree on what one left out says. */
const said = (element, name) => (kid(element, name) ? flag(element, name) : unknown(`${element.local} without ${name}`));
function number(text, what) {
  const value = Number(text);
  if (text === undefined || String(text).trim() === '' || !Number.isFinite(value)) unknown(what);
  return value;
}

/** Refuses an element holding a child that is not among *names*. */
function known(element, names) {
  for (const one of kids(element)) {
    if (one.local === 'extLst') extensions(one);
    else if (!names.includes(one.local)) unknown(`${element.local}/${one.local}`);
  }
}

// What Office adds under an extLst that changes nothing drawn here, or what it hides already.
const HARMLESS = new Set(['uniqueId', 'showLeaderLines', 'leaderLines', 'layout', 'autoCat', 'fullRef', 'formulaRef', 'dataDisplayOptions16',
  'invertSolidFillFmt', 'dlblFieldTable', 'datalabelsRange', 'filteredBarSeries', 'filteredLineSeries', 'filteredAreaSeries', 'filteredPieSeries',
  'filteredScatterSeries', 'filteredBubbleSeries', 'numFmt', 'creationId']);
function extensions(list) {
  for (const one of all(list, 'ext').flatMap(kids)) {
    if (one.local === 'showDataLabelsRange' && ['0', 'false'].includes(attribute(one, 'val'))) continue;
    if (!HARMLESS.has(one.local)) unknown(`extension ${one.local}`);
  }
}

/** The points a c:cat, c:val, c:xVal ... keeps: {count, values: [text], format, numeric}, or null without one. */
function points(holder) {
  if (!holder) return null;
  const source = kids(holder)[0];
  if (!source) return null;
  const cache = { strRef: 'strCache', numRef: 'numCache' }[source.local];
  if (!cache && !['strLit', 'numLit'].includes(source.local)) unknown(`${holder.local}/${source.local}`);
  const list = cache ? kid(source, cache) : source;
  if (!list) unknown(`${holder.local} without kept values`);
  const values = [];
  for (const point of all(list, 'pt')) {
    if (attribute(point, 'formatCode') !== undefined) unknown('a point with a number format of its own');
    values[number(attribute(point, 'idx'), 'a point without a place')] = words(kid(point, 'v'));
  }
  const count = Math.max(number(val(list, 'ptCount', String(values.length)), 'ptCount'), values.length);
  if (count > 5000) unknown('more than 5000 points');
  return { count, values, format: words(kid(list, 'formatCode')) || 'General', numeric: source.local.startsWith('num') };
}

const numbers = (list) => Array.from({ length: list?.count ?? 0 }, (_, index) =>
  (list.values[index] === undefined || list.values[index] === '' ? null : number(list.values[index], `the value ${list.values[index]}`)));

/** Writes *value* by an Excel number format; refuses a format it does not know. */
export function formatted(value, format) {
  const sections = format.split(';');
  const own = value < 0 && sections.length > 1 && sections[1] !== '';
  if (value === 0 && sections.length > 2) unknown(`the number format ${format}`);
  const section = own ? sections[1] : sections[0];
  if (/^general$/i.test(section.trim())) {
    if (value !== 0 && (Math.abs(value) >= 1e11 || Math.abs(value) < 1e-4)) unknown('a number written with an exponent');
    return String(Number((own ? -value : value).toPrecision(10)));
  }
  let [before, digits, after] = ['', '', ''];
  // Quoted text, an escaped character, a space of some width (_x), a currency ([$₩-412]), the digits.
  const piece = /"([^"]*)"|\\(.)|(_.)|\[\$([^\]-]*)(?:-[0-9A-Fa-f]*)?\]|([#0][#0,.]*)|([-+()%$ ₩€£¥/:~]|[가-힣])|(.)/gu;
  for (const [, quoted, escaped, space, currency, digit, plain, other] of section.matchAll(piece)) {
    if (other !== undefined || (digit !== undefined && digits)) unknown(`the number format ${format}`);
    if (digit !== undefined) digits = digit;
    else {
      const literal = quoted ?? escaped ?? currency ?? plain ?? (space ? ' ' : '');
      if (digits) after += literal;
      else before += literal;
    }
  }
  const shape = /^(#,##0|#,###|0|#)(?:\.(0+))?$/.exec(digits);
  if (!shape) unknown(`the number format ${format}`);
  const places = shape[2]?.length ?? 0;
  const scaled = Math.abs(value) * (/%/.test(plainOf(section)) ? 100 : 1);
  let text = Number(scaled.toPrecision(15)).toFixed(places);
  if (text.includes('e')) unknown('a number too large to write');
  if (shape[1].includes(',')) text = text.replace(/^\d+/, (whole) => whole.replace(/\B(?=(\d{3})+$)/g, ','));
  if (shape[1].startsWith('#') && !shape[1].endsWith('0') && !places && Number(text) === 0) text = '';
  const minus = value < 0 && !own && Number(text.replace(/,/g, '')) !== 0 ? '-' : '';
  return `${minus}${before}${text}${after}`.trim();
}
const plainOf = (section) => section.replace(/"[^"]*"|\\./g, '');

// ---------------------------------------------------------------- looks
class Looks {
  constructor(part) {
    this.colors = part.colors;
    this.theme = part.theme;
    // The styles 2, 10, 18 ... colour the series by the accents in order; others by shades of one.
    const space = part.chartSpace;
    const choice = kid(space, 'AlternateContent');
    if (choice && kids(choice).some((branch) => kids(branch).some((one) => one.local !== 'style'))) unknown('chartSpace/AlternateContent');
    const style = Number(val(choice ? kid(choice, 'Fallback') ?? space : space, 'style', '2'));
    this.accents = style % 8 === 2;
    this.text = this.textOf(kid(space, 'txPr'), { size: 1000, bold: false, italic: false, color: this.scheme('tx1'), face: '+mn-lt', turn: null });
  }

  scheme(name) {
    return schemeColor(name, this.colors) ?? { r: 0, g: 0, b: 0, a: 1 };
  }

  /** The colour PowerPoint gives the series or the point *index* when the file names none. */
  auto(index) {
    if (!this.accents || index > 5) unknown('an automatic colour that is no plain accent');
    return this.scheme(`accent${index + 1}`);
  }

  /** The fill of a c:spPr: *auto* (a colour, a function giving one, or null for none) where it names none. */
  fill(shape, auto) {
    const named = kids(shape).find((one) => /Fill$/.test(one.local));
    if (!named) {
      const color = typeof auto === 'function' ? auto() : auto;
      return color ? { type: 'solid', color } : { type: 'none' };
    }
    if (!['noFill', 'solidFill', 'gradFill', 'pattFill'].includes(named.local)) unknown(named.local);
    return resolveFillElement(named, this.colors) ?? unknown(named.local);
  }

  /** The line of a c:spPr, or undefined for none. */
  line(shape, auto, width = 0.75 * POINT) {
    if (shape) known(shape, ['noFill', 'solidFill', 'gradFill', 'pattFill', 'ln', 'effectLst', 'scene3d', 'sp3d']);
    const line = kid(shape, 'ln');
    if (line) known(line, ['noFill', 'solidFill', 'gradFill', 'pattFill', 'prstDash', 'round', 'bevel', 'miter', 'headEnd', 'tailEnd']);
    const fill = this.fill(line, auto);
    if (fill.type === 'none') return undefined;
    return { fill, width: Number(attribute(line, 'w') ?? width), cap: { rnd: 'rnd', sq: 'sq' }[attribute(line, 'cap')] ?? 'flat', join: 'round',
      miterLimit: 800000, dash: val(line, 'prstDash', 'solid'), compound: 'sng' };
  }

  /** The text look a c:txPr, or a paragraph's own properties, make of *base*. */
  textOf(holder, base) {
    const paragraph = holder && kid(holder, 'p');
    return this.runOf(at(paragraph, 'pPr', 'defRPr'), { ...base, turn: turnOf(kid(holder, 'bodyPr')) ?? base.turn });
  }

  runOf(props, base) {
    if (!props) return base;
    const fill = this.fill(props, null);
    return { ...base, size: Number(attribute(props, 'sz') ?? base.size),
      bold: attribute(props, 'b') === undefined ? base.bold : ['1', 'true'].includes(attribute(props, 'b')),
      italic: attribute(props, 'i') === undefined ? base.italic : ['1', 'true'].includes(attribute(props, 'i')),
      color: fill.type === 'solid' ? fill.color : base.color,
      face: attribute(kid(props, 'latin'), 'typeface') ?? base.face };
  }

  face(name, script) {
    const theme = /^\+(m[jn])-/.exec(name);
    if (!theme) return name;
    return (theme[1] === 'mj' ? this.theme.majorFont : this.theme.minorFont)[script];
  }
}

/** The turn a bodyPr gives its text in degrees, or null where it leaves it to PowerPoint. */
function turnOf(body) {
  if (!['horz', undefined].includes(attribute(body, 'vert'))) unknown('a label written upright');
  const turn = attribute(body, 'rot');
  return turn === undefined || Math.abs(Number(turn)) > 5400000 ? null : Number(turn) / 60000;
}

// ---------------------------------------------------------------- what is drawn
/** Collects the drawing's elements in the frame's own box, in EMU. */
class Drawing {
  constructor(frame, part, looks) {
    this.frame = frame;
    this.part = part.partName;
    this.looks = looks;
    this.out = [];
    this.count = 0;
  }

  add(x, y, cx, cy, more, turn = 0) {
    this.count += 1;
    this.out.push({ nodeId: `chart-${this.frame.nodeId}-${this.count}`, partName: this.part, layer: this.frame.layer, name: '', hidden: false,
      kind: 'shape', fill: { type: 'none' }, geometry: { kind: 'preset', preset: 'rect', adjust: new Map() },
      xfrm: { x, y, cx: Math.max(1, cx), cy: Math.max(1, cy), rot: (turn + 360) % 360, flipH: false, flipV: false }, ...more });
  }

  rect(box, fill, line) {
    if (fill.type === 'none' && !line) return;
    this.add(box.l, box.t, box.r - box.l, box.b - box.t, { fill, line });
  }

  /** A path of commands with x and y in the frame's box. */
  path(commands, fill, line) {
    const xs = commands.flatMap((one) => [one.x, one.x1, one.x2]).filter((one) => one !== undefined);
    const ys = commands.flatMap((one) => [one.y, one.y1, one.y2]).filter((one) => one !== undefined);
    const [x, y] = [Math.min(...xs), Math.min(...ys)];
    const moved = commands.map((one) => Object.fromEntries(Object.entries(one)
      .map(([key, value]) => [key, key === 'op' ? value : value - (key.startsWith('x') ? x : y)])));
    this.add(x, y, Math.max(...xs) - x, Math.max(...ys) - y, { fill, line, geometry: { kind: 'paths',
      paths: [{ commands: moved, fill: fill.type === 'none' ? 'none' : 'norm', stroke: Boolean(line) }] } });
  }

  stroke(x1, y1, x2, y2, line) {
    if (line) this.path([{ op: 'M', x: x1, y: y1 }, { op: 'L', x: x2, y: y2 }], { type: 'none' }, line);
  }

  /** Text in the box from (x, y), whose *lines* are its paragraphs. */
  text(lines, x, y, cx, cy, look, { align = 'ctr', wrap = 'none', turn = 0 } = {}) {
    const none = { pts: 0 };
    const props = { size: look.size, bold: look.bold, italic: look.italic, underline: 'none', strike: 'noStrike', caps: 'none', spacing: 0, baseline: 0,
      latin: this.looks.face(look.face, 'latin') || 'Calibri', ea: this.looks.face('+mn-ea', 'ea') || '', cs: this.looks.face('+mn-cs', 'cs') || '',
      fill: { type: 'solid', color: look.color } };
    const id = `chart-${this.frame.nodeId}-${this.count + 1}`;
    const paragraphs = lines.map((text, index) => ({ nodeId: `${id}-p${index}`, level: 0, align, marL: 0, marR: 0, indent: 0, lineSpacing: { pct: 1 },
      spaceBefore: none, spaceAfter: none, bullet: null, defaultTab: 914400, tabs: [], rtl: false, eaLineBreak: true, latinLineBreak: false,
      hangingPunct: false, runs: text ? [{ kind: 'text', nodeId: `${id}-r${index}`, text, props }] : [], endProps: props }));
    this.add(x, y, cx, cy, { text: { body: { lIns: 0, tIns: 0, rIns: 0, bIns: 0, anchor: 'ctr', anchorCtr: false, wrap, vert: 'horz', rot: 0,
      upright: false, numCol: 1, spcCol: 0, autofit: { kind: 'none' }, spcFirstLastPara: false }, paragraphs } }, turn);
  }
}

// How wide and high a text will be, near enough to keep room for it: the words are laid out by the
// engine, centred on or beside the place given here.
const wide = (char) => char >= 'ᄀ' && char <= '￦' && !(char >= ' ' && char <= '⁯');
const widthOf = (text, look) => [...text].reduce((sum, char) => sum + (wide(char) ? 1 : 0.56), 0) * (look.size / 100) * POINT;
const heightOf = (look) => (look.size / 100) * POINT * 1.25;

/** *text* broken at spaces into lines no wider than *width*, or null where a word is wider. */
function broken(text, look, width) {
  const lines = [''];
  for (const word of text.split(/\s+/)) {
    if (widthOf(word, look) > width) return null;
    const longer = lines.at(-1) ? `${lines.at(-1)} ${word}` : word;
    if (widthOf(longer, look) <= width) lines[lines.length - 1] = longer;
    else lines.push(word);
  }
  return lines;
}

// ---------------------------------------------------------------- series
const GROUPS = { barChart: 'bar', lineChart: 'line', areaChart: 'area', pieChart: 'pie', doughnutChart: 'pie', scatterChart: 'scatter', bubbleChart: 'bubble' };
const GROUP_PARTS = {
  barChart: ['barDir', 'grouping', 'varyColors', 'ser', 'dLbls', 'gapWidth', 'overlap', 'axId'],
  lineChart: ['grouping', 'varyColors', 'ser', 'dLbls', 'marker', 'smooth', 'axId'],
  areaChart: ['grouping', 'varyColors', 'ser', 'dLbls', 'axId'],
  pieChart: ['varyColors', 'ser', 'dLbls', 'firstSliceAng'],
  doughnutChart: ['varyColors', 'ser', 'dLbls', 'firstSliceAng', 'holeSize'],
  scatterChart: ['scatterStyle', 'varyColors', 'ser', 'dLbls', 'axId'],
  bubbleChart: ['varyColors', 'ser', 'dLbls', 'bubbleScale', 'showNegBubbles', 'sizeRepresents', 'bubble3D', 'axId'],
};

/** The labels a c:dLbls (or a point's c:dLbl) asks for, over *base*. */
function labelsOf(element, base, looks) {
  if (!element) return base;
  known(element, ['idx', 'dLbl', 'delete', 'layout', 'numFmt', 'spPr', 'txPr', 'dLblPos', 'showLegendKey', 'showVal', 'showCatName', 'showSerName',
    'showPercent', 'showBubbleSize', 'separator', 'showLeaderLines', 'leaderLines']);
  if (kids(kid(element, 'layout')).length) unknown('a data label moved by hand');
  if (flag(element, 'delete')) return { shows: [] };
  if (said(element, 'showLegendKey')) unknown('a data label with a legend key');
  const shape = kid(element, 'spPr');
  const shows = ['showSerName', 'showCatName', 'showVal', 'showPercent', 'showBubbleSize'].filter((name) => (name === 'showBubbleSize' ? flag : said)(element, name));
  if (shows.length && (looks.fill(shape, null).type !== 'none' || looks.line(shape, null))) unknown('a data label in a box');
  const format = kid(element, 'numFmt');
  const look = looks.textOf(kid(element, 'txPr'), base?.look ?? looks.text);
  if (shows.length && look.turn) unknown('a turned data label');
  return { shows, place: val(element, 'dLblPos', base?.place), look,
    separator: kid(element, 'separator') ? words(kid(element, 'separator')) : base?.separator ?? ', ',
    format: format && !['1', 'true'].includes(attribute(format, 'sourceLinked')) ? attribute(format, 'formatCode') : base?.format };
}

function seriesOf(group, element, order, looks) {
  const kind = GROUPS[group.local];
  known(element, ['idx', 'order', 'tx', 'spPr', 'invertIfNegative', 'marker', 'dPt', 'dLbls', 'cat', 'val', 'xVal', 'yVal', 'bubbleSize', 'smooth',
    'explosion', 'bubble3D']);
  const index = number(val(element, 'idx', String(order)), 'idx');
  const label = kid(element, 'tx');
  const name = label ? (kid(label, 'v') ? words(kid(label, 'v')) : points(label)?.values.filter((one) => one !== undefined).join(' ') ?? '') : '';
  const values = points(kid(element, 'val') ?? kid(element, 'yVal'));
  const places = points(kid(element, 'cat') ?? kid(element, 'xVal'));
  if (Number(val(element, 'explosion', '0')) > 0) unknown('a slice pulled out');
  const own = new Map();
  for (const point of all(element, 'dPt')) {
    known(point, ['idx', 'invertIfNegative', 'marker', 'bubble3D', 'explosion', 'spPr']);
    if (Number(val(point, 'explosion', '0')) > 0) unknown('a slice pulled out');
    if (kid(point, 'marker') && kind !== 'pie' && kind !== 'bar') unknown('a point with a marker of its own');
    own.set(number(val(point, 'idx'), 'dPt'), kid(point, 'spPr'));
  }
  if (own.size && kind === 'line') unknown('a line whose points look unlike it');
  if (own.size && ['scatter', 'area'].includes(kind)) unknown('points that look unlike their series');
  const series = { element, index, order: number(val(element, 'order', String(order)), 'order'), name: name || `Series ${index + 1}`, own,
    values: numbers(values), format: values?.format ?? 'General', places, shape: kid(element, 'spPr'),
    sizes: numbers(points(kid(element, 'bubbleSize'))) };
  if (kind === 'bar' && series.values.some((value) => value < 0) && flag(element, 'invertIfNegative', true)) unknown('a negative bar whose colour is inverted');
  const labels = kid(element, 'dLbls') ?? kid(group, 'dLbls');
  series.labels = labelsOf(labels, null, looks) ?? { shows: [] };
  series.label = (at) => {
    const one = all(labels, 'dLbl').find((point) => Number(val(point, 'idx')) === at);
    return one ? labelsOf(one, series.labels, looks) : series.labels;
  };
  return series;
}

const SYMBOLS = ['diamond', 'square', 'triangle', 'x', 'star', 'circle', 'plus', 'dot', 'dash'];

/** The marker of a line or a scatter series: {symbol, size, fill, line}, or null for none. */
function markerOf(series, shown, looks) {
  const marker = kid(series.element, 'marker');
  if (marker) known(marker, ['symbol', 'size', 'spPr']);
  let symbol = val(marker, 'symbol', shown ? 'auto' : 'none');
  if (symbol === 'none') return null;
  if (symbol === 'auto') symbol = SYMBOLS[series.index % SYMBOLS.length];
  if (!SYMBOLS.includes(symbol)) unknown(`the marker ${symbol}`);
  const shape = kid(marker, 'spPr');
  const auto = () => looks.auto(series.index);
  return { symbol, size: Number(val(marker, 'size', '5')) * POINT, fill: looks.fill(shape, auto), line: looks.line(shape, kid(shape, 'ln') ? auto : null) };
}

function drawMarker(drawing, marker, x, y) {
  const { symbol, size, fill, line } = marker;
  const half = size / 2;
  const box = { l: x - half, t: y - half, r: x + half, b: y + half };
  const cross = line ?? { fill, width: 0.75 * POINT, cap: 'flat', join: 'round', miterLimit: 800000, dash: 'solid', compound: 'sng' };
  const corners = (...list) => drawing.path([...list.map(([dx, dy], index) => ({ op: index ? 'L' : 'M', x: x + dx * half, y: y + dy * half })), { op: 'Z' }], fill, line);
  if (symbol === 'square') drawing.rect(box, fill, line);
  else if (symbol === 'circle' || symbol === 'dot') {
    const small = symbol === 'dot' ? half / 2 : half;
    drawing.add(x - small, y - small, 2 * small, 2 * small, { fill, line, geometry: { kind: 'preset', preset: 'ellipse', adjust: new Map() } });
  } else if (symbol === 'diamond') corners([0, -1], [1, 0], [0, 1], [-1, 0]);
  else if (symbol === 'triangle') corners([0, -1], [1, 1], [-1, 1]);
  else if (symbol === 'dash') corners([-1, -0.3], [1, -0.3], [1, 0.3], [-1, 0.3]);
  else {
    if (symbol !== 'plus') {
      drawing.stroke(x - half, y - half, x + half, y + half, cross);
      drawing.stroke(x - half, y + half, x + half, y - half, cross);
    }
    if (symbol !== 'x') drawing.stroke(x, y - half, x, y + half, cross);
    if (symbol === 'plus') drawing.stroke(x - half, y, x + half, y, cross);
  }
}

// ---------------------------------------------------------------- axes
const AXIS_PARTS = ['axId', 'scaling', 'delete', 'axPos', 'majorGridlines', 'title', 'numFmt', 'majorTickMark', 'minorTickMark', 'tickLblPos', 'spPr',
  'txPr', 'crossAx', 'crosses', 'crossesAt', 'auto', 'lblAlgn', 'lblOffset', 'tickLblSkip', 'tickMarkSkip', 'noMultiLvlLbl', 'crossBetween',
  'majorUnit', 'minorUnit'];

function axisOf(element, looks) {
  known(element, AXIS_PARTS);
  const scaling = kid(element, 'scaling');
  known(scaling, ['orientation', 'max', 'min']);
  if (val(element, 'minorTickMark', 'none') !== 'none') unknown('minor tick marks');
  const grid = kid(element, 'majorGridlines');
  const format = kid(element, 'numFmt');
  const asked = (name) => (kid(scaling, name) ? number(val(scaling, name), name) : null);
  return { element, reversed: val(scaling, 'orientation', 'minMax') === 'maxMin', min: asked('min'), max: asked('max'),
    unit: kid(element, 'majorUnit') ? number(val(element, 'majorUnit'), 'majorUnit') : null, gone: said(element, 'delete'),
    ticks: val(element, 'majorTickMark', 'cross'), labels: val(element, 'tickLblPos', 'nextTo'), look: looks.textOf(kid(element, 'txPr'), looks.text),
    line: looks.line(kid(element, 'spPr'), GREY), grid: grid && looks.line(kid(grid, 'spPr'), GREY), title: kid(element, 'title'),
    linked: !format || ['1', 'true'].includes(attribute(format, 'sourceLinked')), format: attribute(format, 'formatCode') };
}

/** Gives *axis* its scale over *values*, as Excel chooses it where the file does not: from 0 unless
 * the values lie within a sixth of the largest, a twentieth above the largest, in steps of 1, 2 or
 * 5, about *most* of them. */
function scale(axis, values, most, whole = null) {
  let [low, high] = [Math.min(...values), Math.max(...values)];
  if (!values.length || (low === 0 && high === 0)) [low, high] = [0, 1];
  const spread = high - low;
  let [from, to] = [Math.min(0, low), Math.max(0, high)];
  if (low > 0 && spread > 0 && spread / high <= 1 / 6) from = low - spread / 2;
  if (high < 0 && spread > 0 && spread / -low <= 1 / 6) to = high + spread / 2;
  const room = (to - from) / 20;
  if (to > 0) to += room;
  if (from < 0) from -= room;
  if (whole) [from, to] = whole;
  from = axis.min ?? from;
  to = axis.max ?? to;
  if (!(to > from)) unknown('an axis whose end is before its start');
  const raw = (to - from) / Math.max(2, Math.min(10, Math.floor(most)));
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = axis.unit ?? [1, 2, 5, 10].map((one) => one * power).find((one) => one >= raw * (1 - 1e-9));
  if (!(step > 0) || (to - from) / step > 100) unknown('an axis of too many steps');
  if (axis.min === null && !whole) from = Math.floor(from / step + 1e-9) * step;
  if (axis.max === null && !whole) to = Math.ceil(to / step - 1e-9) * step;
  axis.from = from;
  axis.to = to;
  axis.marks = Array.from({ length: Math.floor((to - from) / step + 1e-9) + 1 }, (_, index) => Number((from + index * step).toPrecision(12)));
  axis.place = (value) => (axis.reversed ? 1 - (value - from) / (to - from) : (value - from) / (to - from));
}

/** The labels of a scaled axis. Steps chosen here must not be rounded by the number format, or the axis would tell other values. */
function marked(axis, format) {
  const section = plainOf(format);
  const parts = 10 ** ((/\.(0+)/.exec(section)?.[1].length ?? 0) + (section.includes('%') ? 2 : 0));
  if (axis.unit === null && !/^general$/i.test(format.trim()) && axis.marks.some((mark) => Math.abs(mark * parts - Math.round(mark * parts)) > 1e-6)) unknown('axis labels that round');
  return axis.marks.map((mark) => formatted(mark, format));
}

/** Where on *other* the axis *axis* crosses it, as a value of *other*, or for the categories 0 or 1 (their ends). */
function crossing(axis, other) {
  if (kid(axis.element, 'crossesAt')) {
    const asked = number(val(axis.element, 'crossesAt'), 'crossesAt');
    if (other.names) return asked === 1 ? 0 : unknown('an axis that crosses between categories');
    return Math.min(other.to, Math.max(other.from, asked));
  }
  const crosses = val(axis.element, 'crosses', 'autoZero');
  if (other.names) return crosses === 'max' ? 1 : 0;
  if (crosses === 'max') return other.to;
  return crosses === 'min' ? other.from : Math.min(other.to, Math.max(other.from, 0));
}

// ---------------------------------------------------------------- the parts around the plot
/** A c:layout set by hand as {x, y, w, h} of the whole, or null. */
function byHand(holder) {
  const manual = at(holder, 'layout', 'manualLayout');
  if (!manual) return null;
  if (val(manual, 'xMode') !== 'edge' || val(manual, 'yMode') !== 'edge') unknown('a part moved off its own place');
  if (val(manual, 'wMode', 'factor') !== 'factor' || val(manual, 'hMode', 'factor') !== 'factor') unknown('a part sized by its edge');
  const read = (name) => (kid(manual, name) ? number(val(manual, name), name) : null);
  return { x: read('x'), y: read('y'), w: read('w'), h: read('h'), inner: val(manual, 'layoutTarget', 'outer') === 'inner' };
}

/** The lines and the look of a c:title, *instead* where it has no words of its own. */
function titleOf(title, instead, base, looks) {
  if (!title) return null;
  known(title, ['tx', 'layout', 'overlay', 'spPr', 'txPr']);
  if (looks.fill(kid(title, 'spPr'), null).type !== 'none' || looks.line(kid(title, 'spPr'), null)) unknown('a title in a box');
  const rich = at(title, 'tx', 'rich');
  let look = looks.textOf(rich ?? kid(title, 'txPr'), { ...base, bold: true });
  if (!rich) {
    const lines = kid(title, 'tx') ? [points(kid(title, 'tx'))?.values.join(' ') ?? ''] : instead ? [instead] : [];
    return lines.length ? { lines, look } : null;
  }
  look = looks.runOf(at(kids(rich).filter((one) => one.local === 'p').find((one) => kid(one, 'r')), 'r', 'rPr'), look);
  const lines = all(rich, 'p').map((paragraph) => kids(paragraph).filter((one) => ['r', 'fld'].includes(one.local)).map((one) => words(kid(one, 't'))).join(''));
  if (all(rich, 'p').some((paragraph) => kid(paragraph, 'br'))) unknown('a title with a line break');
  return lines.some(Boolean) ? { lines, look } : null;
}

const LEGEND_GAP = 6 * POINT;

/** Draws the legend inside *room* and takes its place out of it. */
function drawLegend(drawing, legend, entries, whole, room, looks) {
  known(legend, ['legendPos', 'legendEntry', 'layout', 'overlay', 'spPr', 'txPr']);
  const gone = new Set();
  for (const entry of all(legend, 'legendEntry')) {
    known(entry, ['idx', 'delete', 'txPr']);
    if (flag(entry, 'delete')) gone.add(Number(val(entry, 'idx')));
  }
  const kept = entries.filter((_, index) => !gone.has(index));
  if (!kept.length) return;
  const look = looks.textOf(kid(legend, 'txPr'), looks.text);
  const place = val(legend, 'legendPos', 'r');
  const [line, key] = [heightOf(look), (look.size / 100) * POINT * (kept.some((one) => one.stroke !== undefined) ? 1.6 : 0.6)];
  const widths = kept.map(({ name }) => key + LEGEND_GAP + widthOf(name, look));
  const manual = byHand(legend);
  const across = manual?.w && manual?.h ? manual.w > manual.h * (whole.r / whole.b) : place === 't' || place === 'b';
  const space = manual?.w ? manual.w * whole.r : across ? room.r - room.l : Math.max(...widths);
  // Rows of entries side by side, or one below the other.
  const rows = [];
  let used = Infinity;
  kept.forEach((entry, index) => {
    if (!across || used + 2 * LEGEND_GAP + widths[index] > space) {
      rows.push([]);
      used = 0;
    }
    rows.at(-1).push({ ...entry, x: used + (used ? 2 * LEGEND_GAP : 0), width: widths[index] });
    used = rows.at(-1).at(-1).x + widths[index];
  });
  const height = rows.length * line;
  if (!manual && (height > (room.b - room.t) * (across ? 0.4 : 1) || (!across && space > (room.r - room.l) * 0.5))) unknown('a legend too large for its chart');
  let [left, top] = [room.l, room.t];
  if (manual) [left, top] = [(manual.x ?? 0) * whole.r, (manual.y ?? 0) * whole.b + (manual.h ? Math.max(0, manual.h * whole.b - height) / 2 : 0)];
  else if (place === 'b') top = room.b - height;
  else if (place !== 't') {
    if (place !== 'l') left = room.r - space;
    if (place !== 'tr') top = (room.t + room.b - height) / 2;
  }
  const box = manual?.w && manual?.h ? { l: left, t: manual.y * whole.b, r: left + space, b: (manual.y + manual.h) * whole.b }
    : { l: left, t: top, r: left + space, b: top + height };
  drawing.rect(box, looks.fill(kid(legend, 'spPr'), null), looks.line(kid(legend, 'spPr'), null));
  rows.forEach((row, index) => {
    const start = across ? left + (space - (row.at(-1).x + row.at(-1).width)) / 2 : left;
    const middle = top + (index + 0.5) * line;
    for (const { name, fill, line: border, stroke, marker, x, width } of row) {
      const side = (look.size / 100) * POINT * 0.6;
      if (stroke !== undefined) {
        drawing.stroke(start + x, middle, start + x + key, middle, stroke ?? undefined);
        if (marker) drawMarker(drawing, marker, start + x + key / 2, middle);
      } else {
        drawing.rect({ l: start + x, t: middle - side / 2, r: start + x + side, b: middle + side / 2 }, fill, border);
      }
      drawing.text([name], start + x + key + LEGEND_GAP, middle - line / 2, width - key - LEGEND_GAP, line, look, { align: 'l' });
    }
  });
  if (flag(legend, 'overlay') || manual) return;
  if (place === 'b') room.b = top - LEGEND_GAP;
  else if (place === 't') room.t = top + height + LEGEND_GAP;
  else if (place === 'l') room.l = left + space + LEGEND_GAP;
  else room.r = left - LEGEND_GAP;
}

/** The words of a point's label, or '' for none. */
function labelWords(label, series, value, name, share, size) {
  const texts = { showSerName: () => series.name, showCatName: () => name, showPercent: () => formatted(share, label.shows.includes('showVal') ? '0%' : label.format ?? '0%'),
    showVal: () => formatted(value, label.format ?? series.format), showBubbleSize: () => formatted(size, label.format ?? series.format) };
  return label.shows.map((one) => texts[one]()).join(label.separator === '\n' ? '\n' : label.separator);
}

function drawLabel(drawing, text, look, x, y, side) {
  if (!text) return;
  const lines = text.split('\n');
  const [cx, cy, gap] = [Math.max(...lines.map((line) => widthOf(line, look))), heightOf(look) * lines.length, 2 * POINT];
  const [dx, dy] = { t: [0, -1], b: [0, 1], l: [-1, 0], r: [1, 0], ctr: [0, 0] }[side];
  drawing.text(lines, x - cx / 2 + dx * (cx / 2 + gap), y - cy / 2 + dy * (cy / 2 + gap), cx, cy, look, { align: side === 'r' ? 'l' : side === 'l' ? 'r' : 'ctr' });
}

// ---------------------------------------------------------------- pies and doughnuts
/** A slice between two shares of the turn, clockwise from the top, turned by *first* degrees. */
function slice(x, y, outer, inner, from, to, first) {
  const angle = (share) => (share * 360 + first - 90) * (Math.PI / 180);
  const on = (radius, share) => [x + radius * Math.cos(angle(share)), y + radius * Math.sin(angle(share))];
  // Bézier arcs of at most a quarter of a quarter turn, whose error is far below a pixel.
  const arc = (radius, start, end) => {
    const parts = Math.ceil(Math.abs(end - start) * 16);
    return Array.from({ length: parts }, (_, index) => {
      const [a, b] = [start + ((end - start) * index) / parts, start + ((end - start) * (index + 1)) / parts];
      const reach = (4 / 3) * Math.tan((angle(b) - angle(a)) / 4) * radius;
      const [[ax, ay], [bx, by]] = [on(radius, a), on(radius, b)];
      return { op: 'C', x1: ax - reach * Math.sin(angle(a)), y1: ay + reach * Math.cos(angle(a)),
        x2: bx + reach * Math.sin(angle(b)), y2: by - reach * Math.cos(angle(b)), x: bx, y: by };
    });
  };
  const point = (op, [px, py]) => ({ op, x: px, y: py });
  if (to - from > 1 - 1e-9) {
    const ring = [point('M', on(outer, from)), ...arc(outer, from, to), { op: 'Z' }];
    return inner ? [...ring, point('M', on(inner, to)), ...arc(inner, to, from), { op: 'Z' }] : ring;
  }
  if (!inner) return [point('M', [x, y]), point('L', on(outer, from)), ...arc(outer, from, to), { op: 'Z' }];
  return [point('M', on(outer, from)), ...arc(outer, from, to), point('L', on(inner, to)), ...arc(inner, to, from), { op: 'Z' }];
}

function drawPie(drawing, group, series, look, room, manual, whole, looks) {
  const doughnut = group.local === 'doughnutChart';
  const first = number(val(group, 'firstSliceAng', '0'), 'firstSliceAng');
  const box = manual ? { l: manual.x * whole.r, t: manual.y * whole.b, r: (manual.x + manual.w) * whole.r, b: (manual.y + manual.h) * whole.b } : room;
  const texts = series.map((one) => {
    if (one.values.some((value) => value < 0)) unknown('a pie with a negative value');
    const sum = one.values.reduce((total, value) => total + (value ?? 0), 0);
    if (!sum) unknown('a pie of nothing');
    let from = 0;
    return one.values.map((value, index) => {
      const share = (value ?? 0) / sum;
      from += share;
      const label = one.label(index);
      return { index, share, from: from - share, to: Math.min(1, from), label, text: share ? labelWords(label, one, value, look.names[index], share) : '' };
    });
  });
  const side = Math.min(box.r - box.l, box.b - box.t);
  const beside = (part) => !doughnut && part.text && (part.label.place === 'outEnd'
    || (['bestFit', undefined].includes(part.label.place) && widthOf(part.text, part.label.look) > part.share * 2 * Math.PI * side * 0.35));
  // As large as the box leaves it with the labels beside it.
  const turned = (part) => (((part.from + part.to) / 2) * 360 + first - 90) * (Math.PI / 180);
  const sizeOf = (part) => [widthOf(part.text, part.label.look) / 2, heightOf(part.label.look) / 2];
  const away = (part) => Math.abs(Math.cos(turned(part))) * sizeOf(part)[0] + Math.abs(Math.sin(turned(part))) * sizeOf(part)[1] + 2 * POINT;
  const radius = Math.min(side / 2, ...(manual ? [] : texts.flat().filter(beside).flatMap((part) => {
    const [half, tall] = sizeOf(part);
    return [((box.r - box.l) / 2 - half) / Math.abs(Math.cos(turned(part))) - away(part), ((box.b - box.t) / 2 - tall) / Math.abs(Math.sin(turned(part))) - away(part)];
  })));
  if (radius < side / 6) unknown('a pie with no room for its labels');
  const [x, y] = [(box.l + box.r) / 2, (box.t + box.b) / 2];
  const hole = doughnut ? (radius * number(val(group, 'holeSize'), 'a doughnut that does not say its hole')) / 100 : 0;
  texts.forEach((parts, ring) => {
    const inner = hole + ((radius - hole) * ring) / series.length;
    const outer = hole + ((radius - hole) * (ring + 1)) / series.length;
    for (const part of parts) {
      if (!part.share) continue;
      const { fill, line } = look.point(series[ring], part.index);
      drawing.path(slice(x, y, outer, doughnut ? inner : 0, part.from, part.to, first), fill, line);
    }
  });
  texts.forEach((parts, ring) => {
    for (const part of parts) {
      if (!part.text) continue;
      const [cos, sin] = [Math.cos(turned(part)), Math.sin(turned(part))];
      let reach = radius * 0.5;
      if (doughnut) reach = hole + ((radius - hole) * (ring + 0.5)) / series.length;
      else if (beside(part)) reach = radius + away(part);
      else if (part.label.place !== 'ctr') reach = radius - away(part);
      drawLabel(drawing, part.text, part.label.look, x + reach * cos, y + reach * sin, 'ctr');
    }
  });
}

// ---------------------------------------------------------------- charts with two axes
function drawPlot(drawing, plot, group, kind, series, look, room, manual, whole, looks) {
  const axes = kids(plot).filter((one) => /Ax$/.test(one.local));
  if (axes.length !== 2 || axes.some((one) => !['catAx', 'valAx'].includes(one.local))) unknown(`the axes ${axes.map((one) => one.local).join(', ')}`);
  const xy = kind === 'scatter' || kind === 'bubble';
  const flat = val(group, 'barDir', 'col') === 'bar';
  const across = (axis) => ['b', 't'].includes(val(axis, 'axPos'));
  const [placesAt, valuesAt] = xy ? [axes.find(across), axes.find((one) => !across(one))]
    : [axes.find((one) => one.local === 'catAx'), axes.find((one) => one.local === 'valAx')];
  if (!placesAt || !valuesAt || (xy && axes.some((one) => one.local !== 'valAx'))) unknown('axes that do not make a plot');
  const [places, values] = [axisOf(placesAt, looks), axisOf(valuesAt, looks)];
  const grouping = val(group, 'grouping', kind === 'bar' ? 'clustered' : 'standard');
  if (!['clustered', 'standard', 'stacked', 'percentStacked'].includes(grouping)) unknown(`the grouping ${grouping}`);
  const [stacked, share] = [/tacked$/.test(grouping), grouping === 'percentStacked'];
  const count = Math.max(...series.map((one) => Math.max(one.values.length, xy ? 0 : one.places?.count ?? 0)));
  if (!count) unknown('no values');

  // What each point reaches from and to on the value axis.
  const sums = Array.from({ length: count }, (_, index) => series.reduce((sum, one) => sum + Math.abs(one.values[index] ?? 0), 0));
  const [up, down] = [Array(count).fill(0), Array(count).fill(0)];
  for (const one of series) {
    one.spans = Array.from({ length: count }, (_, index) => {
      const value = one.values[index] ?? null;
      if (value === null) return stacked && kind !== 'bar' ? unknown('a gap in a stack') : null;
      const own = share ? (sums[index] ? value / sums[index] : 0) : value;
      if (!stacked) return [0, own];
      // Bars below zero stack downwards; lines and areas add up whatever their sign.
      const pile = kind === 'bar' && own < 0 ? down : up;
      pile[index] += own;
      return [pile[index] - own, pile[index]];
    });
  }
  const blanks = series.some((one) => one.spans.some((span) => span === null));
  const gaps = val(plot.parent, 'dispBlanksAs', null);
  if (blanks && kind !== 'bar' && (kind === 'area' || gaps !== 'gap')) unknown('empty points');

  const reach = series.flatMap((one) => one.spans.filter(Boolean).flatMap((span) => (stacked ? span : [span[1]])));
  const depth = room.b - room.t;
  const steps = (axis, isFlat) => (isFlat ? (room.r - room.l) / (axis.look.size / 100 * POINT * 5) : depth / (heightOf(axis.look) * 2));
  const padded = (list) => {
    if (kind !== 'bubble' || !list.length) return list;
    const extra = (Math.max(...list) - Math.min(...list)) / 6 || Math.abs(list[0]) / 6 || 1;
    return [Math.min(...list) - extra, Math.max(...list) + extra];
  };
  scale(values, padded(reach), steps(values, flat), share ? [reach.some((one) => one < 0) ? -1 : 0, reach.some((one) => one > 0) ? 1 : 0] : null);
  const source = values.linked ? (share ? '0%' : series[0].format) : values.format;
  if (values.gone || values.labels === 'none') values.texts = [];
  else values.texts = marked(values, source);
  if (xy) {
    for (const one of series) {
      const given = one.places?.numeric ? numbers(one.places) : one.values.map((_, index) => index + 1);
      one.xs = one.values.map((_, index) => given[index] ?? unknown('a point without its x'));
    }
    scale(places, padded(series.flatMap((one) => one.xs)), steps(places, true));
    const format = places.linked ? series[0].places?.numeric ? series[0].places.format : 'General' : places.format;
    places.texts = places.gone || places.labels === 'none' ? [] : marked(places, format);
  } else {
    if (places.min !== null || places.max !== null) unknown('a cut row of categories');
    places.names = look.names;
    places.texts = places.gone || places.labels === 'none' ? [] : Array.from({ length: count }, (_, index) => look.names[index]);
    const between = kind === 'bar' || val(valuesAt, 'crossBetween', kind === 'line' ? 'between' : 'midCat') === 'between';
    places.slot = between ? 1 / count : 1 / Math.max(1, count - 1);
    places.at = (index) => {
      const along = between ? (index + 0.5) / count : count > 1 ? index / (count - 1) : 0.5;
      return places.reversed ? 1 - along : along;
    };
  }
  // A share from 0 to 1 of the way along each axis where the other crosses it.
  const zero = crossing(places, values);
  if (kind !== 'line' && !xy && zero !== Math.min(values.to, Math.max(values.from, 0))) unknown('bars that do not start at zero');
  places.stands = values.place(zero);
  const start = crossing(values, places);
  values.stands = xy ? places.place(start) : places.reversed ? 1 - start : start;

  // The side of the plot an axis's labels go on, and whether outside of it.
  const [level, upright] = flat ? [values, places] : [places, values];
  const sideOf = (axis, other) => {
    const low = other.reversed ? 1 : 0;
    const end = { low, high: 1 - low }[axis.labels];
    if (end !== undefined) return { at: end, away: end === 0 ? -1 : 1, outside: true };
    const edge = axis.stands < 1e-9 || axis.stands > 1 - 1e-9;
    return { at: axis.stands, away: edge ? (axis.stands < 0.5 ? -1 : 1) : other.reversed ? 1 : -1, outside: edge };
  };
  const [below, beside] = [sideOf(level, upright), sideOf(upright, level)];
  const gap = 5 * POINT;
  const title = (axis, turn) => titleOf(axis.title, null, looks.text, looks) && { ...titleOf(axis.title, null, looks.text, looks), turn };
  const [levelTitle, uprightTitle] = [level.gone ? null : title(level, 0), upright.gone ? null : title(upright, -90)];
  for (const axis of [level, upright]) if (axis.title && !axis.gone && (byHand(axis.title) || flag(axis.title, 'overlay'))) unknown('an axis title moved by hand');
  if (levelTitle?.look.turn) unknown('a turned axis title');
  if (uprightTitle && ![null, -90, 0].includes(uprightTitle.look.turn)) unknown('a turned axis title');
  if (uprightTitle?.look.turn === 0) uprightTitle.turn = 0;
  const titleRoom = (one) => (one ? (one.turn === 0 && one === uprightTitle ? Math.max(...one.lines.map((line) => widthOf(line, one.look)))
    : heightOf(one.look) * one.lines.length) + gap : 0);

  const widest = (room.r - room.l) * 0.35;
  const uprightLines = upright.texts.map((text) => (widthOf(text, upright.look) <= widest ? [text] : broken(text, upright.look, widest) ?? unknown('a label too long')));
  const uprightWidth = Math.max(0, ...uprightLines.flat().map((text) => widthOf(text, upright.look)));
  let box;
  if (manual) {
    if (!manual.inner) unknown('a plot placed with its labels');
    box = { l: manual.x * whole.r, t: manual.y * whole.b, r: (manual.x + manual.w) * whole.r, b: (manual.y + manual.h) * whole.b };
  } else {
    box = { ...room };
    const left = beside.away < 0;
    if (uprightTitle) box[left ? 'l' : 'r'] += titleRoom(uprightTitle) * (left ? 1 : -1);
    if (beside.outside && uprightWidth) box[left ? 'l' : 'r'] += (uprightWidth + gap) * (left ? 1 : -1);
    // Half of the last number stands past the end of a level axis.
    if (level.marks && level.texts.length) box.r = Math.min(box.r, room.r - widthOf(level.texts.at(-1), level.look) / 2);
  }

  // The labels under a level axis: in one line, broken at spaces, or slanted, some left out.
  const slot = (box.r - box.l) * (level.slot ?? 1 / Math.max(1, level.marks.length - 1));
  let [skip, slant, lines] = [1, 0, level.texts.map((text) => [text])];
  if (level.texts.length) {
    const turn = level.look.turn;
    if (level.names) skip = Number(val(level.element, 'tickLblSkip', '0')) || 0;
    const fits = (text) => widthOf(text, level.look) <= slot * (skip || 1) * 0.95;
    if (turn) slant = turn;
    else if (!level.texts.every((text, index) => (skip && index % skip) || fits(text)) && level.names) {
      const parted = level.texts.map((text) => broken(text, level.look, slot * (skip || 1) * 0.95));
      if (parted.every((one) => one && one.length <= 3)) lines = parted;
      else if (turn === 0) unknown('level labels that do not fit');
      else slant = -45;
    }
    if (!skip) skip = slant ? Math.max(1, Math.ceil(heightOf(level.look) / slot)) : 1;
  }
  const shownLevel = lines.map((_, index) => index).filter((index) => index % skip === 0);
  const sine = Math.abs(Math.sin((slant * Math.PI) / 180));
  const levelHeight = Math.max(0, ...shownLevel.map((index) => (slant
    ? widthOf(level.texts[index], level.look) * sine + heightOf(level.look) * Math.abs(Math.cos((slant * Math.PI) / 180)) : heightOf(level.look) * lines[index].length)));
  if (levelHeight > depth * 0.45) unknown('labels too long for their chart');
  if (!manual) {
    const under = below.away < 0;
    if (levelTitle) box[under ? 'b' : 't'] += titleRoom(levelTitle) * (under ? -1 : 1);
    if (below.outside && levelHeight) box[under ? 'b' : 't'] += (levelHeight + gap) * (under ? -1 : 1);
    if (upright.marks && upright.texts.length && !(levelHeight && below.outside && !under)) box.t += heightOf(upright.look) / 2;
  }
  if (box.r - box.l < (whole.r) / 5 || box.b - box.t < whole.b / 5) unknown('no room for the plot');
  const [X, Y] = [(along) => box.l + along * (box.r - box.l), (along) => box.b - along * (box.b - box.t)];
  /** A place along the categories (or x) and a value, as a point of the drawing. */
  const spot = (along, value) => (flat ? [X(values.place(value)), Y(along)] : [X(along), Y(values.place(value))]);

  // Behind the series: the plot's ground and the grid.
  drawing.rect(box, looks.fill(kid(plot, 'spPr'), null), looks.line(kid(plot, 'spPr'), null));
  const ends = (axis) => (axis.marks ? axis.marks.map(axis.place) : Array.from({ length: Math.floor(1 / axis.slot + 1e-9) + 1 }, (_, index) => index * axis.slot));
  if (level.grid) for (const along of ends(level)) drawing.stroke(X(along), box.t, X(along), box.b, level.grid);
  if (upright.grid) for (const along of ends(upright)) drawing.stroke(box.l, Y(along), box.r, Y(along), upright.grid);

  const labels = [];
  const label = (one, index, text, x, y, side) => labels.push([text, one.label(index).look, x, y, side]);
  const inside = (value, axis) => value >= axis.from - 1e-9 * Math.abs(axis.to - axis.from) && value <= axis.to + 1e-9 * Math.abs(axis.to - axis.from);
  const text = (one, index) => labelWords(one.label(index), one, one.values[index], xy ? '' : look.names[index], 0, one.sizes[index]);
  for (const one of series) if (one.labels.shows.includes('showPercent') || all(kid(one.element, 'dLbls'), 'dLbl').some((point) => flag(point, 'showPercent'))) unknown('a percent label outside a pie');
  if (xy && series.some((one) => one.labels.shows.includes('showCatName'))) unknown('an x label');

  if (kind === 'bar') {
    const overlap = number(val(group, 'overlap', '0'), 'overlap') / 100;
    if (stacked && series.length > 1 && overlap !== 1) unknown('a stack of bars side by side');
    const lanes = stacked ? 1 : series.length;
    const wide = places.slot / (lanes - (lanes - 1) * (stacked ? 0 : overlap) + number(val(group, 'gapWidth', '150'), 'gapWidth') / 100);
    series.forEach((one, lane) => one.spans.forEach((span, index) => {
      if (!span) return;
      const total = wide * (lanes - (lanes - 1) * (stacked ? 0 : overlap));
      const offset = -total / 2 + (stacked ? 0 : lane) * wide * (1 - (stacked ? 0 : overlap));
      const from = places.at(index) + (places.reversed ? -offset - wide : offset);
      const [low, high] = span.map((value) => Math.min(values.to, Math.max(values.from, value)));
      const [[x1, y1], [x2, y2]] = [spot(from, low), spot(from + wide, high)];
      const { fill, line } = look.point(one, index);
      if (low !== high) drawing.rect({ l: Math.min(x1, x2), t: Math.min(y1, y2), r: Math.max(x1, x2), b: Math.max(y1, y2) }, fill, line);
      const place = one.label(index).place ?? (stacked ? 'ctr' : 'outEnd');
      const middle = places.at(index) + (places.reversed ? -1 : 1) * (offset + wide / 2);
      const onward = (span[1] < span[0]) !== values.reversed;
      const towards = flat ? (onward ? 'l' : 'r') : onward ? 'b' : 't';
      const back = { l: 'r', r: 'l', t: 'b', b: 't' }[towards];
      const words = text(one, index);
      if (!words) return;
      if (place === 'outEnd') label(one, index, words, ...spot(middle, high), towards);
      else if (place === 'inEnd') label(one, index, words, ...spot(middle, high), back);
      else if (place === 'inBase') label(one, index, words, ...spot(middle, low), towards);
      else if (place === 'ctr') label(one, index, words, ...spot(middle, (low + high) / 2), 'ctr');
      else unknown(`a label at ${place}`);
    }));
  } else {
    const along = (one, index) => (xy ? places.place(one.xs[index]) : places.at(index));
    for (const one of series) {
      one.spans.forEach((span, index) => {
        if (span && (!span.every((value) => inside(value, values) || (!stacked && value === 0)) || !inside(span[1], values) || (xy && !inside(one.xs[index], places)))) unknown('a point outside its axis');
      });
    }
    if (kind === 'area') {
      for (const one of series) {
        const top = one.spans.map((span, index) => spot(along(one, index), span[1]));
        const base = one.spans.map((span, index) => spot(along(one, index), stacked ? span[0] : zero)).reverse();
        const { fill, line } = look.point(one, null);
        drawing.path([...[...top, ...base].map(([x, y], index) => ({ op: index ? 'L' : 'M', x, y })), { op: 'Z' }], fill, line);
        if (one.spans.some((_, index) => text(one, index))) unknown('labels in an area');
      }
    } else if (kind === 'bubble') {
      const largest = Math.max(...series.flatMap((one) => one.sizes.map((size) => size ?? 0)));
      if (!(largest > 0)) unknown('bubbles without a size');
      const full = (Math.min(box.r - box.l, box.b - box.t) / 8) * (number(val(group, 'bubbleScale', '100'), 'bubbleScale') / 100);
      const byWidth = val(group, 'sizeRepresents', 'area') === 'w';
      for (const one of series) {
        one.spans.forEach((span, index) => {
          const size = one.sizes[index] ?? unknown('a bubble without a size');
          if (size < 0 && flag(group, 'showNegBubbles')) unknown('a negative bubble');
          if (!span || size <= 0) return;
          const radius = full * (byWidth ? size / largest : Math.sqrt(size / largest));
          const [x, y] = spot(along(one, index), span[1]);
          const { fill, line } = look.point(one, index);
          drawing.add(x - radius, y - radius, 2 * radius, 2 * radius, { fill, line, geometry: { kind: 'preset', preset: 'ellipse', adjust: new Map() } });
          const side = one.label(index).place ?? 'r';
          const words = text(one, index);
          const past = { t: [0, -radius], b: [0, radius], l: [-radius, 0], r: [radius, 0], ctr: [0, 0] }[side] ?? unknown(`a label at ${side}`);
          if (words) label(one, index, words, x + past[0], y + past[1], side);
        });
      }
    } else {
      for (const one of series) {
        const dots = one.spans.map((span, index) => span && spot(along(one, index), span[1]));
        for (const run of runs(dots)) if (run.length > 1 && look.stroke(one)) drawing.path(said(one.element, 'smooth') ? smooth(run) : straight(run), { type: 'none' }, look.stroke(one));
        const marker = look.marker(one);
        dots.forEach((dot, index) => {
          if (!dot) return;
          if (marker) drawMarker(drawing, marker, ...dot);
          const side = one.label(index).place ?? 'r';
          if (!['t', 'b', 'l', 'r', 'ctr'].includes(side)) unknown(`a label at ${side}`);
          const words = text(one, index);
          if (words) label(one, index, words, ...dot, side);
        });
      }
    }
  }

  // Over the series: the axes, their labels and titles, and the values' own labels.
  const mark = 4 * POINT;
  const reachOf = (axis, away) => ({ out: [0, away], in: [0, -away], cross: [-away, away], none: null }[axis.ticks]);
  if (!level.gone) {
    const y = Y(level.stands);
    drawing.stroke(box.l, y, box.r, y, level.line);
    const ticks = level.line && reachOf(level, below.away);
    if (ticks) for (const along of ends(level)) drawing.stroke(X(along), y - ticks[0] * mark, X(along), y - ticks[1] * mark, level.line);
    const edge = Y(below.at) - below.away * gap;
    for (const index of shownLevel) {
      const x = X(level.marks ? level.place(level.marks[index]) : level.at(index));
      if (!slant) {
        const height = heightOf(level.look) * lines[index].length;
        const width = Math.max(...lines[index].map((line) => widthOf(line, level.look)));
        drawing.text(lines[index], x - width / 2, below.away < 0 ? edge : edge - height, width, height, level.look);
      } else {
        // The end of the text that is nearer to the axis stands at its place.
        const [width, height] = [widthOf(level.texts[index], level.look), heightOf(level.look)];
        const [cos, sin] = [Math.cos((slant * Math.PI) / 180), Math.sin((slant * Math.PI) / 180)];
        const away = (below.away < 0 ? 1 : -1) * Math.sign(sin);
        const [cx, cy] = [x + (away * width * cos) / 2, edge + (away * width * sin) / 2 + ((below.away < 0 ? 1 : -1) * height * Math.abs(cos)) / 2];
        drawing.text([level.texts[index]], cx - width / 2, cy - height / 2, width, height, level.look, { turn: slant });
      }
    }
  }
  if (!upright.gone) {
    const x = X(upright.stands);
    drawing.stroke(x, box.t, x, box.b, upright.line);
    const ticks = upright.line && reachOf(upright, beside.away);
    if (ticks) for (const along of ends(upright)) drawing.stroke(x + ticks[0] * mark, Y(along), x + ticks[1] * mark, Y(along), upright.line);
    const edge = X(beside.at) + beside.away * gap;
    const every = upright.names ? Math.max(1, Number(val(upright.element, 'tickLblSkip', '0')) || Math.ceil(heightOf(upright.look) / ((box.b - box.t) * upright.slot))) : 1;
    uprightLines.forEach((text, index) => {
      if (index % every) return;
      const height = heightOf(upright.look) * text.length;
      const y = Y(upright.marks ? upright.place(upright.marks[index]) : upright.at(index));
      drawing.text(text, beside.away < 0 ? edge - uprightWidth : edge, y - height / 2, uprightWidth, height, upright.look, { align: beside.away < 0 ? 'r' : 'l' });
    });
  }
  const labelRoom = (side, size) => (side.outside && size ? size + gap : 0) + gap;
  if (levelTitle) {
    const width = Math.max(...levelTitle.lines.map((line) => widthOf(line, levelTitle.look)));
    const height = heightOf(levelTitle.look) * levelTitle.lines.length;
    const y = below.away < 0 ? box.b + labelRoom(below, levelHeight) : box.t - labelRoom(below, levelHeight) - height;
    drawing.text(levelTitle.lines, (box.l + box.r - width) / 2, y, width, height, levelTitle.look);
  }
  if (uprightTitle) {
    const width = Math.max(...uprightTitle.lines.map((line) => widthOf(line, uprightTitle.look)));
    const height = heightOf(uprightTitle.look) * uprightTitle.lines.length;
    const thick = uprightTitle.turn ? height : width;
    const x = beside.away < 0 ? box.l - labelRoom(beside, uprightWidth) - thick / 2 : box.r + labelRoom(beside, uprightWidth) + thick / 2;
    drawing.text(uprightTitle.lines, x - width / 2, (box.t + box.b - height) / 2, width, height, uprightTitle.look, { turn: uprightTitle.turn });
  }
  for (const [words, face, x, y, side] of labels) drawLabel(drawing, words, face, x, y, side);
}

/** The stretches of *dots* between the empty ones. */
function runs(dots) {
  const found = [[]];
  for (const dot of dots) {
    if (dot) found.at(-1).push(dot);
    else found.push([]);
  }
  return found;
}

const straight = (dots) => dots.map(([x, y], index) => ({ op: index ? 'L' : 'M', x, y }));

/** A curve through every one of *dots*. */
function smooth(dots) {
  const path = [{ op: 'M', x: dots[0][0], y: dots[0][1] }];
  for (let index = 0; index + 1 < dots.length; index += 1) {
    const [before, from, to, after] = [dots[index - 1] ?? dots[index], dots[index], dots[index + 1], dots[index + 2] ?? dots[index + 1]];
    path.push({ op: 'C', x1: from[0] + (to[0] - before[0]) / 6, y1: from[1] + (to[1] - before[1]) / 6,
      x2: to[0] - (after[0] - from[0]) / 6, y2: to[1] - (after[1] - from[1]) / 6, x: to[0], y: to[1] });
  }
  return path;
}

// ---------------------------------------------------------------- the chart
/** The drawing of a chart; throws where this file does not know how PowerPoint draws it. */
export function drawChart({ frame, chart: part }) {
  const space = part.chartSpace;
  known(space, ['date1904', 'lang', 'roundedCorners', 'AlternateContent', 'style', 'clrMapOvr', 'chart', 'spPr', 'txPr', 'externalData', 'printSettings', 'protection']);
  const map = kid(space, 'clrMapOvr');
  if (map?.attrs.some(({ local, value }) => ({ bg1: 'lt1', tx1: 'dk1', bg2: 'lt2', tx2: 'dk2' }[local] ?? local) !== value)) unknown('a colour map of its own');
  const chart = kid(space, 'chart') ?? unknown('no chart');
  known(chart, ['title', 'autoTitleDeleted', 'plotArea', 'legend', 'plotVisOnly', 'dispBlanksAs', 'showDLblsOverMax']);
  const plot = { ...(kid(chart, 'plotArea') ?? unknown('no plot')), parent: chart };
  const groups = kids(plot).filter((one) => /Chart$/.test(one.local));
  if (groups.length !== 1 || !GROUPS[groups[0].local]) unknown(`the plot ${groups.map((one) => one.local).join(', ')}`);
  const [group] = groups;
  known(plot, ['layout', group.local, 'catAx', 'valAx', 'spPr']);
  known(group, GROUP_PARTS[group.local]);
  const kind = GROUPS[group.local];
  if (kind === 'scatter' && !['lineMarker', 'smoothMarker'].includes(val(group, 'scatterStyle', 'lineMarker'))) unknown('a scatter style');
  if (val(group, 'scatterStyle') === 'smoothMarker' && all(group, 'ser').some((one) => !flag(one, 'smooth'))) unknown('smooth and straight at once');
  const looks = new Looks(part);
  const series = all(group, 'ser').map((one, order) => seriesOf(group, one, order, looks)).sort((a, b) => a.order - b.order);
  if (!series.length) unknown('no series');

  // One look for a series, or for each point where the colours vary.
  const plain = kid(series[0].shape, 'solidFill') && !kid(chart, 'legend');
  const varied = (kind === 'pie' || series.length === 1) && kind !== 'area' && !plain && said(group, 'varyColors');
  if (varied && ['line', 'scatter'].includes(kind)) unknown('a line of several colours');
  if (varied && kind !== 'pie' && kid(series[0].shape, 'solidFill')) unknown('a legend of points that look alike');
  if (kind === 'pie' && group.local === 'pieChart' && series.length > 1) unknown('a pie of several series');
  const count = Math.max(...series.map((one) => Math.max(one.values.length, one.places?.count ?? 0)));
  const named = series.find((one) => one.places)?.places;
  const names = Array.from({ length: count }, (_, index) => {
    const name = named?.values[index];
    if (!named) return String(index + 1);
    return named.numeric && name !== undefined && kind !== 'scatter' && kind !== 'bubble' ? formatted(number(name, 'a category'), named.format) : name ?? '';
  });
  const look = {
    names,
    point(one, index) {
      const shape = one.own.get(index) ?? one.shape;
      return { fill: looks.fill(shape, () => looks.auto(varied ? index : one.index)), line: looks.line(shape, null) };
    },
    stroke: (one) => looks.line(one.shape, () => looks.auto(one.index), 2.25 * POINT),
    marker: (one) => markerOf(one, kind === 'scatter' || flag(group, 'marker'), looks),
  };

  const [width, height] = [frame.xfrm.cx, frame.xfrm.cy];
  const whole = { l: 0, t: 0, r: width, b: height };
  const drawing = new Drawing(frame, part, looks);
  const ground = [looks.fill(kid(space, 'spPr'), null), looks.line(kid(space, 'spPr'), null)];
  if (flag(space, 'roundedCorners') && (ground[0].type !== 'none' || ground[1])) unknown('round corners');
  drawing.rect(whole, ...ground);
  const edge = 6 * POINT;
  const room = { l: edge, t: edge, r: width - edge, b: height - edge };

  // The title and the legend take their room first and are drawn over the plot.
  const under = drawing.out.length;
  const instead = series.length === 1 ? series[0].name : null;
  const gone = kid(chart, 'title') || !instead || flag(chart, 'autoTitleDeleted');
  const base = { ...looks.text, size: Math.round(looks.text.size * 1.2) };
  const title = kid(chart, 'title') ? titleOf(kid(chart, 'title'), instead, base, looks)
    : !gone ? { lines: [instead], look: { ...base, bold: true } } : null;
  if (title) {
    if (title.look.turn) unknown('a turned title');
    const [cx, cy] = [Math.max(...title.lines.map((line) => widthOf(line, title.look))), heightOf(title.look) * title.lines.length];
    const manual = byHand(kid(chart, 'title'));
    if (!manual && cx > width) unknown('a title longer than its chart');
    drawing.text(title.lines, manual ? (manual.x ?? 0) * width : (width - cx) / 2, manual ? (manual.y ?? 0) * height : room.t, cx, cy, title.look);
    if (!manual && !flag(kid(chart, 'title'), 'overlay')) room.t += cy + edge;
  }
  const legend = kid(chart, 'legend');
  if (legend) {
    const entries = varied ? names.map((name, index) => ({ name, ...look.point(series[0], index) }))
      : series.map((one) => (kind === 'line' || kind === 'scatter' ? { name: one.name, stroke: look.stroke(one) ?? null, marker: look.marker(one) }
        : { name: one.name, ...look.point(one, null) }));
    drawLegend(drawing, legend, entries, whole, room, looks);
  }
  const over = drawing.out.splice(under);
  const manual = byHand(plot);
  if (manual && [manual.x, manual.y, manual.w, manual.h].includes(null)) unknown('a plot placed in part');
  if (kind === 'pie') drawPie(drawing, group, series, look, room, manual, whole, looks);
  else drawPlot(drawing, plot, group, kind, series, look, room, manual, whole, looks);
  return [...drawing.out, ...over];
}

/** The chart renderer pptx-editor's hook takes: a drawing, or null for the grey box. */
export function chartRenderer(input) {
  try {
    return drawChart(input);
  } catch {
    return null;
  }
}
