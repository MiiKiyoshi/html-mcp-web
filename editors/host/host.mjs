// The editors' headless host: one JSON job on stdin, its answer as one JSON object on stdout, as
// html_mcp_web/native/host.py's HostRunner runs it. The job never travels on the command line:
// an edit carries up to 200 operations, past what one argument holds on Linux or a command line
// on Windows, where a Node named by a .cmd shim would also read its arguments through cmd.exe.
//
//   {"do": "read", "file", "format": "hwpx" | "docx", "find", "blocks"}  -> {"text", "refs"}
//   {"do": "edit", "file", "format", "ops", "author", "n0", "n1"}        -> {"applied", "rewrites", "blocks", "places"}
//   {"do": "review", "file", "format"}                                   -> {"changes", "comments", "tracking"}
//   {"do": "baseline", "file", "format", "n0"}                           -> {"n0"}
//   {"do": "locate", "file", "format", "quote", "prefix", "suffix"}       -> {"ref", "sec", "para", "offset"} | null
//   {"do": "paint", "file", "format": "pptx", "out": folder}             -> what pptx-paint.mjs wrote there
//
// "format" is also "pptx" in every job, whose operations and refs are pptx.mjs's.
// "author" signs the comments and the proposed changes of an edit, "Agent" when the job names none.
// An edit exports the file before its operations (n0) and after them (n1), and writes both only
// once every operation has gone through: a refused batch writes nothing. The answer is
// {"result": ...}, {"refused": message} or {"failed": message}.
import fs from 'node:fs';
import { format } from 'node:util';

// What the editors print is for the log; stdout carries the answer alone. Set before an editor
// is loaded (they are imported below, when a job names one).
for (const name of ['log', 'info', 'warn', 'error', 'debug', 'trace']) {
  console[name] = (...args) => process.stderr.write(`${format(...args)}\n`);
}

/** Each [path, bytes] written whole: under a name of its own first, then renamed, so a host
 * stopped part way leaves no half-written export at the job's paths. */
function written(files) {
  for (const [path, bytes] of files) fs.writeFileSync(`${path}.part`, bytes);
  for (const [path] of files) fs.renameSync(`${path}.part`, path);
}

async function engine(name) {
  if (name === 'hwpx') return import('./hwp.mjs');
  if (name === 'docx') return import('./docx.mjs');
  if (name === 'pptx') return import('./pptx.mjs');
  return null;
}

async function run(job) {
  const { Refusal, checkBatch } = await import('./ops.mjs');
  const { locate } = await import('./words.mjs');
  const { readText } = await import('./markup.mjs');
  try {
    if (job.do === 'paint' && job.format === 'pptx') return { result: await (await import('./pptx-paint.mjs')).paint(job, Refusal) };
    if (!['read', 'edit', 'review', 'baseline', 'locate'].includes(job.do)) return { failed: `no job '${String(job.do).slice(0, 40)}'` };
    const opened = await engine(job.format);
    if (opened === null) return { refused: `no editor for the format '${String(job.format).slice(0, 20)}'` };
    if (job.do === 'edit') (opened.checkBatch ?? checkBatch)(job.ops);
    const doc = await opened.open(fs.readFileSync(job.file));
    if (job.do === 'read') {
      const walked = doc.walk();
      return { result: { text: readText(walked.lines, job.find, job.blocks, Refusal, job.limit ?? undefined), refs: walked.refs } };
    }
    if (job.do === 'locate') return { result: locate(doc.walk().paragraphs, job.quote, job.prefix, job.suffix) };
    if (job.do === 'review') return { result: doc.review() };
    const n0 = doc.export();
    if (job.do === 'baseline') {
      written([[job.n0, n0]]);
      return { result: { n0: job.n0 } };
    }
    const done = doc.edit(job.ops, job.author || 'Agent');
    const n1 = job.ops.length ? doc.export() : n0;
    written([[job.n0, n0], [job.n1, n1]]);
    return { result: { applied: job.ops.length, rewrites: done.rewrites, blocks: done.blocks, places: done.places } };
  } catch (error) {
    if (error instanceof Refusal) return { refused: error.message };
    return { failed: String(error?.message ?? error).slice(0, 500) || 'the host failed' };
  }
}

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
let answer;
try {
  answer = await run(JSON.parse(Buffer.concat(chunks).toString('utf8')));
} catch (error) {
  answer = { failed: `the job cannot be read: ${String(error?.message ?? error).slice(0, 200)}` };
}
process.stdout.write(`${JSON.stringify(answer)}\n`);
