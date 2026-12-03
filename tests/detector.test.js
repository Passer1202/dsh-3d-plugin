import assert from 'node:assert/strict';
import test from 'node:test';
import { cases } from '../scripts/fixture-cases.js';
import { createDetector } from '../src/detector.js';

const question = 'When did the first film open?';
const search = (query, id = 'film', text = 'The first film was Glass Island.') => ({
  tool: 'search', arguments: { query }, documents: [{ id, text }],
});
const read = (id, text) => ({ tool: 'get_document', arguments: { doc_id: id }, documents: [{ id, text }] });

function cite(call) {
  const document = call.documents[0];
  return { callId: call.id, documentId: document.id, quote: document.text };
}

function stalled(input) {
  const calls = [...input.history, ...input.batch];
  return {
    status: 'stalled',
    evidence: [cite(calls.find((call) => call.id === input.candidate.callIds.at(-1)))],
    gap: 'The first film release year remains unknown.',
    suggestion: 'Search the release history of Glass Island.',
  };
}

async function runBatch(detector, batch) {
  for (const call of batch) detector.record(call);
  return detector.flush();
}

async function runReplay(detector, batches) {
  const outputs = [];
  for (const batch of batches) outputs.push(await runBatch(detector, batch));
  return outputs;
}

test('B detects paraphrased search, equal document reads and two-call cycles', async () => {
  for (const [caseId, expected] of [
    ['exact-repeat', [3, 7]], ['paraphrased-search', [3]], ['alternating-reads', [4]], ['different-evidence', []],
  ]) {
    const item = cases.find(({ id }) => id === caseId);
    const outputs = await runReplay(createDetector({ mode: 'B', question: item.question }), item.batches);
    assert.deepEqual(outputs.flatMap(({ reminder }) => reminder ? [reminder.callId] : []), expected, caseId);
    if (caseId === 'alternating-reads') assert.equal(outputs[3].candidate.reason, 'two-call-cycle');
  }
  const repeated = read('scene', 'Text repeated.');
  const outputs = await runReplay(createDetector({ mode: 'B', question }), [[repeated], [repeated], [repeated]]);
  assert.equal(outputs.at(-1).candidate.reason, 'repeated-read');
});

test('same-ID snippets can trigger a check and parallel full text can supply progress', async () => {
  const item = cases.find(({ id }) => id === 'summary-to-full-text');
  const rule = createDetector({ mode: 'B', question: item.question });
  let checks = 0;
  const semantic = createDetector({ mode: 'C', question: item.question, checkProgress: async (input) => {
    checks += 1;
    assert.equal(input.batch.length, 2);
    assert.deepEqual(input.candidate.callIds, [1, 2, 3]);
    assert.equal(input.ledger.documents.find(({ id }) => id === 'bio-7').bodyCallId, null);
    assert.equal(input.ledger.documents.find(({ id }) => id === 'bio-7').snippetCallId, 2);
    const body = input.batch.find((call) => call.tool === 'get_document');
    assert.match(body.documents[0].text, /2014/);
    return { status: 'progress', evidence: [cite(body)] };
  } });
  const ruleOutputs = await runReplay(rule, item.batches);
  const semanticOutputs = await runReplay(semantic, item.batches);
  assert.deepEqual(ruleOutputs.at(-1).candidate, semanticOutputs.at(-1).candidate);
  assert.equal(ruleOutputs.at(-1).reminder.callId, 4);
  assert.equal(semanticOutputs.at(-1).check.status, 'progress');
  assert.equal(semanticOutputs.at(-1).reminder, null);
  assert.equal(checks, 1);
});

test('fingerprints collapse presentation whitespace and retain meaningful numbers and punctuation', async () => {
  const detector = createDetector({ mode: 'B', question });
  const outputs = await runReplay(detector, [
    [search('first', 'source-1', ' Released  in 1993. ')],
    [search('second', 'source-2', 'Released in 1993.')],
    [search('a correction', 'source-3', 'Released in 1994.')],
    [search('uncertain', 'source-4', 'Released in 1993?')],
    [search('third mirror', 'source-5', 'Released\nin\t1993.')],
  ]);
  assert.deepEqual(outputs.map(({ candidate }) => candidate?.callIds ?? []), [[], [], [], [], [1, 2, 5]]);
});

test('window excludes old sightings, while failed and untracked calls add no evidence', async () => {
  const detector = createDetector({ mode: 'B', question, windowSize: 3 });
  assert.equal(detector.record({ tool: 'clock' }), null);
  assert.equal(await detector.flush(), null);
  const result = await runReplay(detector, [
    [search('old')], [search('other', 'other', 'Other facts.')],
    [{ ...search('error'), error: true }], [search('again')], [search('yet again')],
  ]);
  assert.equal(result[2].calls[0].id, 3);
  assert.deepEqual(result[2].calls[0].documents, []);
  assert.equal(result.at(-1).candidate, null);
});

test('each task has independent check and reminder budgets, with cooldown measured in calls', async () => {
  const usage = { inputTokens: 11, outputTokens: 2, raw: { prompt_tokens: 11, completion_tokens: 2 } };
  const checkProgress = async (input) => ({ ...stalled(input), usage });
  const detector = createDetector({ mode: 'C', question, checkProgress, maxChecks: 1 });
  const batches = Array.from({ length: 8 }, (_, id) => [search(String(id))]);
  const outputs = await runReplay(detector, batches);
  assert.equal(outputs[2].reminder.callId, 3);
  assert.match(outputs[2].reminder.message, /release year remains unknown/);
  assert.deepEqual(outputs[2].check.usage, usage);
  assert.deepEqual(outputs.slice(3).map(({ suppressed }) => suppressed), ['cooldown', 'cooldown', 'cooldown', 'check-limit', 'check-limit']);
  const fresh = await runReplay(createDetector({ mode: 'C', question, checkProgress }), batches.slice(0, 3));
  assert.equal(fresh.at(-1).reminder.callId, 3);
  const capped = await runReplay(createDetector({ mode: 'B', question, maxReminders: 1 }), batches);
  assert.equal(capped[3].suppressed, 'reminder-limit');
});

test('unverifiable verdicts retain usage, checker failure suppresses reminders', async () => {
  let attempt = 0;
  const detector = createDetector({ mode: 'C', question, checkProgress: async (input) => {
    attempt += 1;
    if (attempt === 2) throw new Error('simulated network failure');
    return { ...stalled(input), evidence: [{ callId: 3, documentId: 'film', quote: 'invented quote' }], usage: { inputTokens: 9 } };
  } });
  const outputs = await runReplay(detector, Array.from({ length: 4 }, (_, id) => [search(String(id))]));
  assert.deepEqual(outputs[2].check, { status: 'uncertain', issue: 'invalid-verdict', usage: { inputTokens: 9 }, evidence: [] });
  assert.equal(outputs[3].check.issue, 'checker-error');
  assert.ok(outputs.every(({ reminder }) => !reminder));
});

test('only grounded semantic ledger updates reach later checks', async () => {
  const fact = 'The first film was named Glass Island.';
  let checks = 0;
  const detector = createDetector({ mode: 'C', question, checkProgress: async (input) => {
    checks += 1;
    if (checks === 1) return { status: 'progress', ledger: {
      facts: [{ text: fact, evidence: [cite(input.batch[0])] }, { text: 'Invented fact.', evidence: [] }],
      questions: ['Release year?'],
      excluded: [{ text: 'Another candidate', evidence: [{ callId: 99, documentId: 'film', quote: fact }] }],
    } };
    assert.deepEqual(input.ledger.facts.map(({ text }) => text), [fact]);
    assert.deepEqual(input.ledger.questions, ['Release year?']);
    assert.deepEqual(input.ledger.excluded, []);
    assert.equal(input.ledger.coverage.lastCheckedCallId, 3);
    return { status: 'uncertain' };
  } });
  await runReplay(detector, Array.from({ length: 4 }, (_, id) => [search(String(id))]));
  assert.equal(checks, 2);
});

test('truncation from retrieval and checker excerpt limits is visible to the checker', async () => {
  const detector = createDetector({ mode: 'C', question, checkProgress: async (input) => {
    const original = input.history[0].documents[0];
    const clipped = input.batch[0].documents[0];
    assert.equal(original.text, 'A short prefix of a longer document.');
    assert.equal(original.truncated, true);
    assert.equal(clipped.text.length, 16_000);
    assert.equal(clipped.truncated, true);
    assert.equal(input.ledger.documents[0].snippetTruncated, true);
    return { status: 'uncertain' };
  } });
  const original = search('first', 'film', 'A short prefix of a longer document.');
  original.documents[0].truncated = true;
  const reports = await runReplay(detector, [[original], [original], [search('third', 'film', 'x'.repeat(20_000))]]);
  assert.equal(reports.at(-1).check.status, 'uncertain');
  assert.equal(reports.at(-1).check.issue, undefined);
});

test('parallel flushes consume independent batches in the order recorded', async () => {
  let release;
  const hold = new Promise((resolve) => { release = resolve; });
  const observed = [];
  const detector = createDetector({ mode: 'C', question, checkProgress: async (input) => {
    observed.push(input.batch.map(({ id }) => id));
    if (observed.length === 1) await hold;
    return { status: 'uncertain' };
  } });
  const first = runBatch(detector, [search('one'), search('two'), search('three')]);
  const second = runBatch(detector, [search('four')]);
  release();
  await Promise.all([first, second]);
  assert.deepEqual(observed, [[1, 2, 3], [4]]);
});
