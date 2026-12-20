// The editors' headless host: one JSON job on argv, its answer as one JSON line on stdout, as
// html_mcp_web/received/worker.py answers. Task 6 writes the reading and editing jobs; until then
// every job is answered as failed, so the first bundle builds and a caller learns why.
process.stdout.write(`${JSON.stringify({ failed: 'no host yet' })}\n`);
