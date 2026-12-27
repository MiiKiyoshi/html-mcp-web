// Builds the editors bundle html-mcp-web downloads (html_mcp_web/native/editors.json) into one
// folder, which pack.mjs then packs:
//   host/host.mjs        the headless host, bundled by esbuild, with the WebAssembly of @rhwp/core and of
//                        pptx-editor's text shaper beside it
//   host/fonts.json      the fonts slides are drawn with: [{family, bold, italic, file}], the pages' own
//   apps/docx/, apps/pptx/, apps/assets/
//                        the Word and PowerPoint editors' pages (apps/docx, apps/pptx), by Vite in one
//                        build, so that what both use, the fonts above all, is there once
//   apps/hwp/            the Hangul editor's page (apps/hwp), by Vite
//   apps/hwp/studio/     rhwp-studio, built from rhwp's source at editors/rhwp.json's commit
//   licenses/            the licence texts of every package and font in the bundle
//   NOTICE.md            every package and font in the bundle with its licence
//   bundle.json          the lockfile's sha256, the rhwp commit, and the packages with their licences
// Every page is built with relative URLs, so the bundle works under any /_editors/<prefix>/.
// The build fails on a package or a font whose licence is not one the bundle may ship, on a
// forbidden package, and on a studio that is not the pinned one or would reach outside the server.
//
// usage: node editors/build.mjs --rhwp <rhwp checkout at rhwp.json's commit> [--out <dir>]
// The checkout needs rhwp-studio, npm, rhwp-shared, vendor/npm/ajv, assets/fonts, assets/licenses,
// licenses and src/renderer. Builders need Node ^20.19.0 || >=22.12.0 (Vite 8).
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const EDITORS = path.dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const option = (name) => (args.includes(name) ? args[args.indexOf(name) + 1] : undefined);
if (!option('--rhwp')) {
  console.error('usage: node editors/build.mjs --rhwp <rhwp checkout> [--out <dir>]');
  process.exit(2);
}
const RHWP = path.resolve(option('--rhwp'));
const STUDIO = path.join(RHWP, 'rhwp-studio');
const OUT = path.resolve(option('--out') ?? path.join(EDITORS, 'dist'));
const MODULES = path.join(EDITORS, 'node_modules');

// What the bundle may ship code and fonts under, and what it may never hold.
const ALLOWED = new Set(['MIT', 'Apache-2.0', 'ISC', 'BSD-2-Clause', 'BSD-3-Clause', '0BSD', 'Zlib', 'CC0-1.0',
  'Unlicense', 'BlueOak-1.0.0', 'OFL-1.1', 'LicenseRef-GUST-Font-License', 'GUST-Font-License-1.0',
  'LPPL-1.3c-or-later']);
const FORBIDDEN_NAMES = /editor-api|@docx-editor\.dev\/pro\b|docx-to-pdf|telemetry|superdoc|pptist|@anthropic-ai\/|@opentelemetry\//i;
// Also the AI providers' hosts: rhwp's own OpenAI and Gemini code is raw fetch, in no package of
// its own, and only RHWP_WITHOUT_AI keeps it out.
const FORBIDDEN_WORDS = ['ingest.superdoc.dev', 'editor-api', '@anthropic-ai', 'opentelemetry', 'api.anthropic.com',
  'api.openai.com', 'generativelanguage.googleapis.com'];
const FONT = /\.(ttf|otf|woff2?)$/i;
// The studio decodes a font from its bytes, which holds the page up, one name after another. From the
// address it already has for the same bytes the browser decodes them beside the page, all at once.
const FONT_BYTES = 'new FontFace(entry.name, resource.bytes)';
const FONT_URL = 'new FontFace(entry.name, `url("${resource.cssUrl}")`)';
// eigenpal's font files and their licences (@docx-editor.dev/fonts/licenses, fonts-cjk/licenses).
const EIGENPAL_FONTS = [
  [/^Caladea-/, 'Apache-2.0', 'fonts/licenses/LICENSE-Caladea.txt'],
  [/^Carlito-/, 'OFL-1.1', 'fonts/licenses/OFL-Carlito.txt'],
  [/^Liberation(Sans|Serif|Mono)-/, 'OFL-1.1', 'fonts/licenses/LICENSE-Liberation.txt'],
  [/^Selawik-/, 'OFL-1.1', 'fonts/licenses/OFL-Selawik.txt'],
  [/^NotoSansArabic-/, 'OFL-1.1', 'fonts/licenses/NotoSansArabic-OFL.txt'],
  [/^NotoSansMath-/, 'OFL-1.1', 'fonts/licenses/NotoSansMath-OFL.txt'],
  [/^NotoSansSymbols2-/, 'OFL-1.1', 'fonts/licenses/NotoSansSymbols2-OFL.txt'],
  [/^TeXGyreAdventor-/, 'LicenseRef-GUST-Font-License', 'fonts/licenses/GUST-FONT-LICENSE.txt'],
  [/^NotoSansCJKjp-/, 'OFL-1.1', 'fonts-cjk/licenses/NotoSansCJK-OFL.txt'],
];
// The family each of them is, by the start of its file's name (@docx-editor.dev/fonts/assets).
const FAMILIES = { Caladea: 'Caladea', Carlito: 'Carlito', LiberationSans: 'Liberation Sans', LiberationSerif: 'Liberation Serif',
  LiberationMono: 'Liberation Mono', Selawik: 'Selawik', NotoSansArabic: 'Noto Sans Arabic', NotoSansMath: 'Noto Sans Math',
  NotoSansSymbols2: 'Noto Sans Symbols 2', TeXGyreAdventor: 'TeX Gyre Adventor', NotoSansCJKjp: 'Noto Sans CJK JP' };
// A studio font rhwp's font-notices.json does not list: its derivation, sha256 and licence are in
// assets/fonts/MANIFEST-RHWP-LMM-VariableOutline.txt.
const RHWP_FONTS_UNLISTED = {
  'LatinModernMath-VariableOutline-subset.otf': {
    sha256: 'c3b70b3a6ad5d7b03fb9c86067b6fc212b3a084870a9acff13238190137bf260',
    license: 'GUST-Font-License-1.0 AND LPPL-1.3c-or-later',
    licenseFiles: ['LatinModernMath-GUST-FONT-LICENSE.txt', 'LPPL-1.3c.txt'],
  },
};

const readJson = (file) => JSON.parse(fs.readFileSync(file, 'utf8'));
const sha256 = (data) => createHash('sha256').update(data).digest('hex');
const posix = (file) => file.split(path.sep).join('/');
const licenceIds = (expression) => new Set((expression.match(/[A-Za-z0-9.+-]+/g) ?? [])
  .filter((word) => !['AND', 'OR', 'WITH'].includes(word)));
// A failure is thrown, so the staging folders' cleanup still runs, and said in one line.
class BuildError extends Error {}
function fail(message) {
  throw new BuildError(message);
}
process.on('uncaughtException', (error) => {
  console.error(error instanceof BuildError ? `build: ${error.message}` : error);
  process.exit(1);
});
function walk(folder) {
  return fs.readdirSync(folder, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile() || entry.isSymbolicLink())
    .map((entry) => path.join(entry.parentPath ?? entry.path, entry.name)).sort();
}

// ---------------------------------------------------------------- what is built from
const [major, minor] = process.versions.node.split('.').map(Number);
if (!((major === 20 && minor >= 19) || (major === 22 && minor >= 12) || major > 22)) {
  fail(`Node ${process.version} cannot run Vite 8; use ^20.19.0 || >=22.12.0`);
}
const rhwp = readJson(path.join(EDITORS, 'rhwp.json'));
const lockBytes = fs.readFileSync(path.join(EDITORS, 'package-lock.json'));
const lock = readJson(path.join(EDITORS, 'package-lock.json'));
const head = execFileSync('git', ['-C', RHWP, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
if (head !== rhwp.commit) fail(`the rhwp checkout is at ${head}; rhwp.json names ${rhwp.commit}`);
const core = readJson(path.join(MODULES, '@rhwp', 'core', 'package.json')).version;
const studioVersion = readJson(path.join(STUDIO, 'package.json')).version;
if (core !== rhwp.core || studioVersion !== rhwp.core) {
  fail(`rhwp.json names core ${rhwp.core}; installed @rhwp/core is ${core}, rhwp-studio is ${studioVersion}`);
}
fs.rmSync(OUT, { recursive: true, force: true });
fs.mkdirSync(OUT, { recursive: true });

// ---------------------------------------------------------------- packages, by the modules built
// Each module a build bundles is traced to its package and the lockfile that installed it.
const shipped = new Map();
function ship(name, entry, licenseDir) {
  if (!entry?.license) fail(`${name}: no licence in its lockfile`);
  shipped.set(name, { version: entry.version, license: entry.license, licenseDir });
}
function shipInstalled(root, lockfile, file) {
  const relative = posix(path.relative(root, file));
  const key = relative.match(/^node_modules\/(?:@[^/]+\/)?[^/]+(?:\/node_modules\/(?:@[^/]+\/)?[^/]+)*/)?.[0];
  if (!key) return false;
  const name = key.split('node_modules/').at(-1);
  ship(name, lockfile.packages[key], path.join(root, key));
  return true;
}
const editorsRoot = path.dirname(fs.realpathSync(MODULES));
const appsRoot = path.join(EDITORS, 'apps');
const hostRoot = path.join(EDITORS, 'host');
const sharedRoot = path.join(EDITORS, 'shared');
function shipEditorsModule(id) {
  if (id.startsWith('\0') || !path.isAbsolute(id)) return;
  const bare = id.split('?')[0];
  const file = fs.existsSync(bare) ? fs.realpathSync(bare) : bare;
  if ([appsRoot, hostRoot, sharedRoot].some((root) => file.startsWith(root + path.sep))) return; // html-mcp-web's own
  if (!shipInstalled(editorsRoot, lock, file)) fail(`a module no package installed reached the bundle: ${id}`);
}
const recorder = (root, seen) => ({
  name: 'html-mcp-web-packages',
  generateBundle(_, bundle) {
    for (const output of Object.values(bundle)) {
      if (output.type === 'chunk') for (const id of Object.keys(output.modules)) seen.add(id);
      for (const id of output.originalFileNames ?? []) seen.add(path.resolve(root, id));
    }
  },
});

// ---------------------------------------------------------------- the host
const esbuild = await import('esbuild');
// emf-converter turns an EMF picture into a PNG on a canvas, which Node does not have: the host never
// calls it (pptx-paint.mjs draws no such picture), so it stays out.
const host = await esbuild.build({
  entryPoints: [path.join(EDITORS, 'host', 'host.mjs')], bundle: true, platform: 'node', format: 'esm',
  target: 'node20.16', outfile: path.join(OUT, 'host', 'host.mjs'), metafile: true, logLevel: 'warning',
  external: ['emf-converter'],
});
for (const input of Object.keys(host.metafile.inputs)) {
  const file = path.resolve(input);
  shipEditorsModule(file);
}
fs.copyFileSync(path.join(MODULES, '@rhwp', 'core', 'rhwp_bg.wasm'), path.join(OUT, 'host', 'rhwp_bg.wasm'));
ship('@rhwp/core', lock.packages['node_modules/@rhwp/core'], path.join(MODULES, '@rhwp', 'core'));
fs.copyFileSync(path.join(MODULES, '@pptx-editor.dev', 'core', 'dist', 'harfbuzz.wasm'), path.join(OUT, 'host', 'harfbuzz.wasm'));

// ---------------------------------------------------------------- the pages
const { build } = await import('vite');
const react = (await import('@vitejs/plugin-react')).default;
async function page(root, out, plugins, input) {
  const seen = new Set();
  await build({
    configFile: false, root, base: './', publicDir: false, logLevel: 'warn', plugins: [...plugins, recorder(root, seen)],
    build: { outDir: out, emptyOutDir: false, chunkSizeWarningLimit: 20000, rolldownOptions: input ? { input } : {} },
  });
  for (const id of seen) shipEditorsModule(id);
}
// The editors' fflate is apps/packing.js, which has the package itself.
const PACKING = path.join(appsRoot, 'packing.js');
const packing = {
  name: 'html-mcp-web-packing',
  enforce: 'pre',
  resolveId: (source, importer) => (source === 'fflate' && importer !== PACKING ? PACKING : null),
};
await page(path.join(appsRoot, 'hwp'), path.join(OUT, 'apps', 'hwp'), []);
await page(appsRoot, path.join(OUT, 'apps'), [packing, react()], ['docx', 'pptx'].map((app) => path.join(appsRoot, app, 'index.html')));

// ---------------------------------------------------------------- rhwp-studio
// As rhwp's own build-desktop.mjs builds it: relative URLs, a public folder of our own (which
// drops the PWA service worker), and here also without the AI assistant, web fonts or samples.
const pkg = path.join(RHWP, 'pkg');
fs.mkdirSync(pkg, { recursive: true });
for (const name of ['rhwp.js', 'rhwp_bg.wasm', 'rhwp.d.ts', 'rhwp_bg.wasm.d.ts']) {
  fs.copyFileSync(path.join(MODULES, '@rhwp', 'core', name), path.join(pkg, name));
}
if (!fs.existsSync(path.join(STUDIO, 'node_modules'))) {
  // Vite has set NODE_ENV to production in this process, which would leave Vite itself out.
  const { NODE_ENV, ...env } = process.env;
  execFileSync(process.platform === 'win32' ? 'npm.cmd' : 'npm',
    ['ci', '--include=dev', '--ignore-scripts', '--no-audit', '--no-fund'],
    { cwd: STUDIO, stdio: 'inherit', shell: process.platform === 'win32', env });
}
const studioLock = readJson(path.join(STUDIO, 'package-lock.json'));
const staging = fs.mkdtempSync(path.join(RHWP, '.html-mcp-web-'));
try {
  const publicDir = path.join(staging, 'public');
  const left = new Set(['fonts', 'samples', 'rhwp.js', 'rhwp.d.ts', 'rhwp_bg.wasm', 'rhwp_bg.wasm.d.ts']
    .map((name) => path.join(STUDIO, 'public', name)));
  fs.cpSync(path.join(STUDIO, 'public'), publicDir, {
    recursive: true, filter: (file) => !left.has(file) && !fs.lstatSync(file).isSymbolicLink(),
  });
  // Every font rhwp ships, the two Cafe24 faces among them: their licence
  // (assets/fonts/licenses/Cafe24*-LICENSE.pdf) is SIL OFL 1.1, which allows bundling them with
  // other software when the notice and the licence text go with them, as they do here.
  fs.cpSync(path.join(RHWP, 'assets', 'fonts'), path.join(publicDir, 'fonts'), { recursive: true });
  const modulesFile = path.join(staging, 'modules.json');
  const runner = path.join(STUDIO, '.html-mcp-web-build.mjs');
  fs.writeFileSync(runner, [
    "import fs from 'node:fs';",
    "import { build } from 'vite';",
    'const seen = new Set();',
    'await build({ configFile: "vite.config.ts", base: "./", logLevel: "warn",',
    '  build: { outDir: process.argv[2], emptyOutDir: true },',
    '  plugins: [{ name: "html-mcp-web-packages", generateBundle(_, bundle) {',
    '    for (const output of Object.values(bundle)) if (output.type === "chunk") for (const id of Object.keys(output.modules)) seen.add(id);',
    '  } }, { name: "html-mcp-web-fonts", enforce: "pre", transform(code, id) {',
    '    if (!id.endsWith("/src/core/font-loader.ts")) return null;',
    `    if (code.split(${JSON.stringify(FONT_BYTES)}).length !== 2) throw new Error("rhwp-studio loads its fonts in another way now");`,
    `    return { code: code.replace(${JSON.stringify(FONT_BYTES)}, () => ${JSON.stringify(FONT_URL)}), map: null };`,
    '  } }] });',
    'fs.writeFileSync(process.argv[3], JSON.stringify([...seen]));',
  ].join('\n'));
  try {
    execFileSync(process.execPath, [runner, path.join(OUT, 'apps', 'hwp', 'studio'), modulesFile], {
      cwd: STUDIO, stdio: 'inherit',
      // RHWP_WITHOUT_HWPCTRL leaves out the HwpCtrl plugin, which html-mcp-web does not use: its
      // cursor is not the owner's (Task 0's probe).
      env: { ...process.env, RHWP_SUBSECOND: '0', RHWP_DESKTOP_PUBLIC_DIR: publicDir, RHWP_WITHOUT_AI: '1',
        RHWP_WITHOUT_HWPCTRL: '1',
        RHWP_DISABLE_EXTERNAL_WEBFONTS: '1' },
    });
  } finally {
    fs.rmSync(runner, { force: true });
  }
  const studioRoot = fs.realpathSync(STUDIO);
  for (const id of readJson(modulesFile)) {
    if (id.startsWith('\0') || !path.isAbsolute(id)) continue;
    const file = id.split('?')[0];
    if (shipInstalled(studioRoot, studioLock, file)) continue;
    const vendored = posix(path.relative(RHWP, file)).match(/^vendor\/npm\/([^/]+)\//)?.[1];
    if (vendored) {
      const vendor = readJson(path.join(RHWP, 'vendor', 'npm', vendored, 'package.json'));
      ship(`${vendor.name} (vendored in rhwp)`, vendor, path.join(RHWP, 'vendor', 'npm', vendored));
    } else if (file.startsWith(pkg + path.sep)) {
      // pkg/ is the installed @rhwp/core, copied above.
    } else if (file.startsWith(RHWP + path.sep)) {
      ship('rhwp-studio', { version: `${studioVersion} (${rhwp.commit.slice(0, 12)})`, license: 'MIT' }, RHWP);
    } else {
      fail(`a module from outside rhwp reached the studio: ${id}`);
    }
  }
} finally {
  fs.rmSync(staging, { recursive: true, force: true });
}
const studioOut = path.join(OUT, 'apps', 'hwp', 'studio');
const wasms = fs.readdirSync(path.join(studioOut, 'assets')).filter((name) => /^rhwp_bg-.*\.wasm$/.test(name));
const coreWasm = sha256(fs.readFileSync(path.join(MODULES, '@rhwp', 'core', 'rhwp_bg.wasm')));
if (wasms.length !== 1 || sha256(fs.readFileSync(path.join(studioOut, 'assets', wasms[0]))) !== coreWasm) {
  fail('the studio does not carry the installed @rhwp/core WebAssembly');
}
for (const name of ['sw.js', 'registerSW.js', 'manifest.webmanifest', 'samples']) {
  if (fs.existsSync(path.join(studioOut, name))) fail(`the studio still has ${name}`);
}

// ---------------------------------------------------------------- licences of the packages
for (const [name, entry] of shipped) {
  if (FORBIDDEN_NAMES.test(name)) fail(`${name} may not be in the bundle`);
  const outside = [...licenceIds(entry.license)].filter((id) => !ALLOWED.has(id));
  if (outside.length) fail(`${name} ${entry.version} is licensed ${entry.license}, which the bundle does not ship`);
  const target = path.join(OUT, 'licenses', ...name.replace(/ .*/, '').split('/'));
  const files = fs.readdirSync(entry.licenseDir).filter((file) => /^(LICEN[CS]E|COPYING|NOTICE|THIRD_PARTY)/i.test(file));
  for (const file of files) {
    fs.mkdirSync(target, { recursive: true });
    fs.cpSync(path.join(entry.licenseDir, file), path.join(target, file), { recursive: true });
  }
  entry.texts = files.map((file) => posix(path.relative(OUT, path.join(target, file))));
}

// ---------------------------------------------------------------- licences of the fonts
// Each font file in the bundle is known by its bytes: rhwp's from assets/fonts/licenses/
// font-notices.json, eigenpal's from its packages' assets.
const known = new Map();
const rhwpFonts = path.join(RHWP, 'assets', 'fonts');
const notices = readJson(path.join(rhwpFonts, 'licenses', 'font-notices.json')).fonts;
for (const font of [...notices, ...Object.entries(RHWP_FONTS_UNLISTED).map(([file, entry]) => ({ file, ...entry }))]) {
  const bytes = fs.readFileSync(path.join(rhwpFonts, font.file));
  if (font.sha256 && sha256(bytes) !== font.sha256) fail(`${font.file} is not the font rhwp's notices list`);
  known.set(sha256(bytes), { license: font.license,
    texts: font.licenseFiles.map((file) => `apps/hwp/studio/fonts/licenses/${file}`) });
}
for (const pack of ['fonts', 'fonts-cjk']) {
  const assets = path.join(MODULES, '@docx-editor.dev', pack, 'assets');
  for (const file of fs.readdirSync(assets).filter((name) => FONT.test(name))) {
    const rule = EIGENPAL_FONTS.find(([pattern]) => pattern.test(file));
    if (!rule) fail(`@docx-editor.dev/${pack} ships ${file}, whose licence the build does not know`);
    const text = path.join(OUT, 'licenses', 'fonts', path.basename(rule[2]));
    fs.mkdirSync(path.dirname(text), { recursive: true });
    fs.copyFileSync(path.join(MODULES, '@docx-editor.dev', rule[2]), text);
    if (rule[1].includes('GUST')) fs.copyFileSync(path.join(MODULES, '@docx-editor.dev', 'fonts', 'licenses', 'LPPL-1.3c.txt'),
      path.join(OUT, 'licenses', 'fonts', 'LPPL-1.3c.txt'));
    known.set(sha256(fs.readFileSync(path.join(assets, file))), { license: rule[1], texts: [posix(path.relative(OUT, text))], face: file });
  }
}
const fonts = [];
for (const file of walk(OUT).filter((name) => FONT.test(name))) {
  const font = known.get(sha256(fs.readFileSync(file)));
  if (!font) fail(`${posix(path.relative(OUT, file))} is a font whose licence the build does not know`);
  const outside = [...licenceIds(font.license)].filter((id) => !ALLOWED.has(id));
  if (outside.length) fail(`${posix(path.relative(OUT, file))} is licensed ${font.license}, which the bundle does not ship`);
  for (const text of font.texts) if (!fs.existsSync(path.join(OUT, text))) fail(`no licence text at ${text}`);
  fonts.push({ file: posix(path.relative(OUT, file)), ...font });
}
fs.writeFileSync(path.join(OUT, 'host', 'fonts.json'), `${JSON.stringify(fonts.filter(({ file }) => file.startsWith('apps/assets/')).map(({ file, face }) => {
  const [, stem, style] = /^(\w+)-(Regular|Bold|Italic|BoldItalic)\./.exec(face) ?? [];
  if (!Object.hasOwn(FAMILIES, stem)) fail(`the family of the font ${face} is not known`);
  return { family: FAMILIES[stem], bold: style.startsWith('Bold'), italic: style.endsWith('Italic'), file };
}), null, 1)}\n`);

// ---------------------------------------------------------------- notices and the manifest
const lockSha = sha256(lockBytes);
const cell = (text) => String(text).replace(/\|/g, '\\|');
const notice = [
  '# Notices',
  '',
  `The html-mcp-web editors bundle, built from html-mcp-web's \`editors/\` (package-lock.json sha256 ${lockSha})`,
  `and rhwp at ${rhwp.commit}. Each package and font below is in the bundle; its licence text is in`,
  '`licenses/`, or for the studio\'s fonts in `apps/hwp/studio/fonts/licenses/`.',
  '',
  '## Packages',
  '',
  '| Package | Version | Licence | Licence text |',
  '| --- | --- | --- | --- |',
  ...[...shipped].sort(([a], [b]) => (a < b ? -1 : 1)).map(([name, entry]) =>
    `| \`${cell(name)}\` | ${cell(entry.version)} | ${cell(entry.license)} | ${entry.texts.map((text) => `\`${text}\``).join(', ') || 'none in the package'} |`),
  '',
  '## Fonts',
  '',
  '| File | Licence | Licence text |',
  '| --- | --- | --- |',
  ...fonts.map((font) => `| \`${font.file}\` | ${cell(font.license)} | ${font.texts.map((text) => `\`${text}\``).join(', ')} |`),
  '',
];
fs.writeFileSync(path.join(OUT, 'NOTICE.md'), notice.join('\n'));
fs.writeFileSync(path.join(OUT, 'bundle.json'), `${JSON.stringify({
  lock_sha256: lockSha, rhwp_commit: rhwp.commit, rhwp,
  packages: Object.fromEntries([...shipped].sort(([a], [b]) => (a < b ? -1 : 1))
    .map(([name, entry]) => [name, { version: entry.version, license: entry.license }])),
}, null, 2)}\n`);

// ---------------------------------------------------------------- nothing that must not be there
// The licence texts under licenses/ are the packages' own, as they ship them, and may name
// packages the bundle leaves out (rhwp's lists the studio's AI client).
for (const file of walk(OUT)) {
  if (fs.lstatSync(file).isSymbolicLink()) fail(`${file} is a link`);
  if (file.startsWith(path.join(OUT, 'licenses') + path.sep)) continue;
  const data = fs.readFileSync(file);
  for (const word of FORBIDDEN_WORDS) if (data.includes(word)) fail(`${posix(path.relative(OUT, file))} holds ${word}`);
}
// Every outside address in the code is one editors/outside-urls.json names with why it is never
// requested; another would be a request leaving the server.
const allowedHosts = readJson(path.join(EDITORS, 'outside-urls.json'));
for (const file of walk(OUT)) {
  if (file.startsWith(path.join(OUT, 'licenses') + path.sep) || !/\.(m?js|html|css)$/.test(file)) continue;
  for (const [, host] of fs.readFileSync(file, 'latin1').matchAll(/https?:\/\/([A-Za-z0-9.-]+)/g)) {
    if (!Object.hasOwn(allowedHosts, host.toLowerCase())) {
      fail(`${posix(path.relative(OUT, file))} names ${host}, which editors/outside-urls.json does not list`);
    }
  }
}
const bytes = walk(OUT).reduce((sum, file) => sum + fs.statSync(file).size, 0);
console.log(`build: ${OUT}: ${walk(OUT).length} files, ${bytes} bytes, ${shipped.size} packages, ${fonts.length} fonts`);
