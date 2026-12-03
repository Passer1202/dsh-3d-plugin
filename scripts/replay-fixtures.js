import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { createDetector } from '../src/detector.js';
import { cases } from './fixture-cases.js';
import { createUpstreamReplay, loadPublishedGuard } from './reproduce-upstream.js';

function createScriptedChecker(status) {
  return async ({ candidate, history, batch }) => {
    const evidence = [...history, ...batch]
      .filter(({ id }) => candidate.callIds.includes(id))
      .flatMap(({ id, documents }) => documents.slice(0, 1).map((doc) => ({
        callId: id,
        documentId: doc.id,
        quote: doc.text.slice(0, 80),
      })));
    return {
      status,
      evidence,
      gap: 'The release year of the first feature is still unverified.',
      suggestion: 'Search for the director’s filmography and verify the debut year.',
    };
  };
}

const guard = await loadPublishedGuard();
const rows = [];
for (const item of cases) {
  const baseline = createUpstreamReplay(guard);
  const rules = createDetector({ mode: 'B', question: item.question });
  const progress = createDetector({
    mode: 'C', question: item.question, checkProgress: createScriptedChecker(item.expectedProgress),
  });
  const trace = [];
  for (const calls of item.batches) {
    const a = await baseline(calls);
    for (const call of calls) {
      rules.record(call);
      progress.record(call);
    }
    const b = await rules.flush();
    const c = await progress.flush();
    trace.push({ calls, a, b, c });
  }
  const reminders = {
    A: trace.flatMap(({ a }) => a.map(({ callId }) => callId)),
    B: trace.flatMap(({ b }) => b?.reminder ? [b.reminder.callId] : []),
    C: trace.flatMap(({ c }) => c?.reminder ? [c.reminder.callId] : []),
  };
  assert.deepEqual(reminders.A, item.expectedUpstream, item.id);
  assert.equal(reminders.C.length > 0, item.expectedProgress === 'stalled', item.id);
  const checks = trace.flatMap(({ c }) => c?.check ? [c.check.status] : []);
  rows.push({ id: item.id, expectedProgress: item.expectedProgress, reminders, checks, trace });
  console.log(`${item.id} ${JSON.stringify({ reminders, checks })}`);
}

const output = resolve(process.argv[2] ?? 'artifacts/offline/abc-replay.json');
await mkdir(dirname(output), { recursive: true });
await writeFile(output, `${JSON.stringify({ kind: 'synthetic-abc-replay', semanticChecker: 'scripted', cases: rows }, null, 2)}\n`);
console.log(output);
