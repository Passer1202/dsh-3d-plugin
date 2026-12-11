import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFile } from 'node:child_process';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { promisify } from 'node:util';
import { runHarnessTask } from '../src/runner.js';
import { comparePairedRows, estimateRequestUsd, evidenceCurve, parseEvidence } from '../evaluation/metrics.mjs';
import { extractPrefix, evaluateFragment } from '../evaluation/replay.mjs';
import { BM25_UNAVAILABLE, evaluationConfig, makeSchedule, questionMap, readJson, recordTrial, retrievalBridge, verifyRetrieval } from '../evaluation/run.mjs';

const exec = promisify(execFile);

test('formal schedule has 144 unique trials with equal per-question condition counts', async () => {
  const split = await readJson(new URL('../evaluation/split.json', import.meta.url));
  assert.equal(new Set([...split.dev, ...split.formal, ...split.replay_pool]).size, 130);
  const schedule = makeSchedule(split, 'formal');
  assert.equal(new Set(schedule.map(trial => trial.id)).size, 144);
  for (const queryId of split.formal) {
    for (const condition of ['A', 'B', 'C']) {
      assert.equal(schedule.filter(trial => trial.queryId === queryId && trial.condition === condition).length, 2);
      assert.equal(schedule.filter(trial => trial.condition === condition).length, 48);
    }
  }
  assert.throws(() => questionMap([{ query_id: '1', query: 'Q', answer: 'hidden' }]), /question-only/u);
  assert.deepEqual(makeSchedule(split, 'replay', split.replay_pool.slice(0, 2)).map(trial => trial.condition), ['A', 'A']);
  assert.throws(() => makeSchedule(split, 'replay', [split.dev[0]]), /frozen replay pool/u);
  assert.throws(() => makeSchedule(split, 'formal', [split.formal[0]]), /only supported/u);
});

test('recall counts only exposed document IDs and weights duplicate reads once', () => {
  const labels = parseEvidence('1 Q0 doc1 1\n1 Q0 doc2 1\n1 Q0 doc2 1\n').get('1');
  const events = [
    { type: 'tool', tool: 'search', result: [{ docid: 'doc1' }] },
    { type: 'tool', tool: 'get_document', result: { docid: 'doc1' } },
    { type: 'tool', tool: 'get_document', result: { docid: 'doc2' }, error: true },
    { type: 'tool', source: 'pivot', tool: 'search', result: [], candidateDocIds: ['doc2'] },
    { type: 'tool', source: 'pivot', tool: 'search', result: [{ docid: 'doc2' }] },
  ];
  assert.deepEqual(evidenceCurve(events, labels), [0, 0.5, 0.5, 0.5, 0.5, 1]);
});

test('paired comparisons average repeats within question and require complete per-question metrics', () => {
  const rows = [
    { queryId: '1', repeat: 1, condition: 'A', search: 10, read: 0, correct: true },
    { queryId: '1', repeat: 1, condition: 'B', search: 11, read: 0, correct: true },
    { queryId: '1', repeat: 2, condition: 'A', search: 10, read: 1, correct: false },
    { queryId: '1', repeat: 2, condition: 'B', search: 12, read: 2, correct: true },
    { queryId: '2', repeat: 1, condition: 'A', search: 10, read: 0, correct: true },
    { queryId: '2', repeat: 1, condition: 'B', search: 14, read: 1, correct: null },
    { queryId: '2', repeat: 2, condition: 'A', search: 10, read: 0, correct: false },
    { queryId: '2', repeat: 2, condition: 'B', search: 17, read: 0, correct: true },
  ];
  const paired = comparePairedRows(rows)['B-A'];
  assert.deepEqual(paired.toolCalls, { questions: 2, pairedRuns: 4, meanDifference: 4, interval95: [2, 6] });
  assert.deepEqual(paired.accuracy, { questions: 1, pairedRuns: 2, meanDifference: 0.5, interval95: null });
  assert.deepEqual(paired.estimatedUsd, { questions: 0, pairedRuns: 0, meanDifference: null, interval95: null });
});

test('Luna estimates bill cache writes once and apply long-context pricing per request', () => {
  const { pricingUsdPerMillion: { agent: luna } } = evaluationConfig({ agent: {}, checker: {} }, 'openai', 'dev');
  const usage = {
    inputTokens: 272_000, outputTokens: 1000, cachedInputTokens: 250_000,
    raw: { prompt_tokens_details: { cache_write_tokens: 20_000 } },
  };
  assert.equal(estimateRequestUsd(usage, luna), 0.0057);
  assert.equal(estimateRequestUsd({ ...usage, inputTokens: 272_001 }, luna), 0.0111502);
  assert.equal(estimateRequestUsd({ ...usage, raw: undefined }, luna), 0.0052);
  assert.equal(estimateRequestUsd({ ...usage, cachedInputTokens: 260_000 }, luna), null);
  const legacy = { input: 0.1, cachedInput: 0.01, output: 0.5 };
  assert.equal(estimateRequestUsd(usage, legacy), 0.0052);
});

test('paid trials require a ready local retriever with the pinned versions and settings', async () => {
  const config = await readJson(new URL('../evaluation/config.json', import.meta.url));
  const health = {
    status: 'ready', upstreamCommit: config.upstream.commit, indexRevision: config.upstream.indexRevision,
    retrieval: config.retrieval,
  };
  const retrieval = retrievalBridge(config.retrieval.baseUrl, async (url, options) => {
    assert.equal(url.pathname, '/health');
    assert.equal(options.redirect, 'error');
    return Response.json(health);
  });
  assert.deepEqual(await verifyRetrieval(retrieval, config), health);
  await assert.rejects(verifyRetrieval({ health: async () => ({ ...health, indexRevision: 'different' }) }, config), /frozen/u);
});

test('BM25 transport failure stops the real agent and saves the trial before interrupting the batch', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'dsh-outage-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const config = await readJson(new URL('../evaluation/config.json', import.meta.url));
  const [trial] = makeSchedule({ dev: ['1'] }, 'dev');
  const retrieval = retrievalBridge(config.retrieval.baseUrl, async () => { throw new TypeError('fetch failed'); });
  let modelRequests = 0;
  const provider = {
    model: 'scripted', apiKey: 'test', baseUrl: 'https://agent.invalid', retrieval,
    fetchImpl: async () => {
      modelRequests++;
      return Response.json({ choices: [{ finish_reason: 'tool_calls', message: { tool_calls: [{
        id: 'call_1', type: 'function', function: { name: 'search', arguments: '{"query":"example"}' },
      }] } }] });
    },
  };
  await assert.rejects(
    recordTrial({ trial, question: 'Which year?', config, provider, run: runHarnessTask, output: dir }),
    { message: BM25_UNAVAILABLE },
  );
  const saved = await readJson(join(dir, 'repeat-1', 'A', '1.json'));
  assert.equal(saved.status, 'failed');
  assert.equal(saved.error, BM25_UNAVAILABLE);
  assert.equal(saved.tool_call_counts.search, 1);
  assert.deepEqual(saved.result, []);
  assert.equal(modelRequests, 1);
});

test('online runner records raw tool, usage, and session data; metrics preserve interrupted and missing runs', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'dsh-eval-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const config = await readJson(new URL('../evaluation/config.json', import.meta.url));
  const schedule = makeSchedule({ dev: ['1'] }, 'dev');
  const a = schedule[0];
  const b = schedule[1];
  const tool = { type: 'tool', tool: 'search', arguments: { query: 'test' }, result: [{ docid: 'doc1' }] };
  const usage = { type: 'usage', role: 'agent', inputTokens: 20, outputTokens: 3, cachedInputTokens: 4, raw: { original: true } };
  const status = await recordTrial({
    trial: a,
    question: 'Which year?',
    config,
    provider: {},
    output: dir,
    run: async ({ onEvent }) => {
      onEvent(tool);
      onEvent(usage);
      onEvent({ type: 'missing_usage', role: 'agent' });
      return {
        status: 'completed',
        answer: '2000',
        sessionLog: [{ seq: 1, type: 'step/start' }],
      };
    },
  });
  assert.equal(status, 'completed');
  const run = await readJson(join(dir, 'repeat-1', 'A', '1.json'));
  assert.deepEqual(run.retrieved_docids, ['doc1']);
  assert.equal(run.usage.length, 2);
  assert.equal(run.session_log[0].seq, 1);
  const partial = JSON.stringify({ ...tool, timeMs: 8 }) + '\n{"type"';
  await writeFile(join(dir, 'traces', `${b.id}.jsonl`), partial);
  const qrels = Buffer.from('1 Q0 doc1 1\n');
  const blob = createHash('sha1').update(`blob ${qrels.length}\0`).update(qrels).digest('hex');
  await writeFile(join(dir, 'qrels.txt'), qrels);
  await writeFile(join(dir, 'manifest.json'), JSON.stringify({
    stage: 'dev', schedule, config, split: { source_git_blob: blob },
  }));
  await writeFile(join(dir, 'judge.jsonl'), JSON.stringify({ trial_id: a.id, correct: true, judge_model: 'test-judge' }) + '\n');
  const output = join(dir, 'metrics.json');
  await exec(process.execPath, [
    'evaluation/metrics.mjs', '--runs', dir, '--qrels', join(dir, 'qrels.txt'),
    '--judgments', join(dir, 'judge.jsonl'), '--output', output,
  ]);
  const stats = await readJson(output);
  assert.deepEqual(stats.judgeModels, ['test-judge']);
  assert.equal(stats.groups.A.accuracy, 1);
  assert.equal(stats.groups.A.averageStepsWhenCorrect, 1);
  assert.deepEqual(stats.groups.A.correctAnswerSteps, [{ trialId: a.id, queryId: '1', repeat: 1, steps: 1 }]);
  assert.equal(stats.rows.find(row => row.id === a.id).stepsToCorrectAnswer, 1);
  assert.equal(stats.groups.A.averageEstimatedUsd, null);
  assert.equal(stats.groups.A.totalEstimatedUsdLowerBound, 0.000008424);
  assert.equal(stats.groups.A.averageToolCalls, 1);
  assert.equal(stats.groups.B.accuracy, 0);
  assert.equal(stats.rows.find(row => row.id === b.id).stepsToCorrectAnswer, null);
  assert.equal(stats.groups.B.evidenceRecall, 1);
  assert.deepEqual(stats.groups.B.statuses, { interrupted: 1 });
  assert.equal(stats.groups.C.accuracy, null);
  assert.deepEqual(stats.groups.C.statuses, { unrecorded: 1 });
  assert.equal(await readFile(join(dir, 'traces', `${b.id}.jsonl`), 'utf8'), partial);
});

test('replay extracts only the selected prefix in model tool-call order', async () => {
  const calls = ['a', 'b', 'c'].map(callId => ({ type: 'tool/call', data: { callId } }));
  const run = {
    condition: 'A', trial_id: '1-A-1', query_id: '1',
    session_log: [{ type: 'step/start' }, calls[0], calls[1], { type: 'step/start' }, calls[2]],
  };
  const observations = ['b', 'a', 'c'].map(callId => ({
    type: 'tool', callId, tool: 'search', arguments: { query: callId }, documents: [],
  }));
  const fragment = extractPrefix(run, [{ type: 'start', question: 'Q?' }, ...observations], 1);
  assert.deepEqual(fragment.batches[0].map(call => call.arguments.query), ['a', 'b']);
  const fed = [];
  const evaluated = await evaluateFragment(
    { ...fragment, consensus: { stalled: false, earliestCall: null } },
    async batch => { fed.push(...batch.map(call => call.arguments.query)); return [{ callId: 1, message: 'A notice' }]; },
    async () => ({ status: 'uncertain' }),
    { repeatThreshold: 2 },
  );
  assert.deepEqual(fed, ['a', 'b']);
  assert.equal(evaluated.calls, 2);
  assert.deepEqual(evaluated.reminders.A, [{ callId: 2, triggerCallId: 1, message: 'A notice' }]);
  assert.equal(evaluated.outcomes.C.warnedOnNormal, false);
});
