import assert from 'node:assert/strict';
import test from 'node:test';
import { createOpenAIPacer } from '../evaluation/openai-pacer.mjs';
import { createOpenAIProgressChecker, NOT_DISPATCHED } from '../src/checker.js';
import { createDetector } from '../src/detector.js';

const baseUrl = 'https://example.invalid/v1';
const options = { baseUrl, apiKey: 'test-key', model: 'example', provider: 'openai' };
const busy = () => Response.json({ error: { code: 'rate_limit_exceeded' } },
  { status: 429, headers: { 'retry-after': '60' } });

test('a checker that expired in the queue leaves both quota and spacing intact', async () => {
  const pacer = createOpenAIPacer({ fetchImpl: async () => busy() });
  await pacer.fetch(baseUrl);
  const queued = createOpenAIProgressChecker({ ...options, timeoutMs: 15, fetchImpl: pacer.fetch });
  let calls = 0;
  const detector = createDetector({ mode: 'C', question: 'Which film?', checkSpacingSteps: 12, maxChecks: 1,
    checkProgress: async (input, ctx) => {
      assert.equal(input.ledger.coverage.lastCheckedCallId, null);
      if (calls++ === 0) return queued(input, ctx);
      return { status: 'uncertain', usage: { inputTokens: 12 } };
    } });
  function step(number) {
    for (let index = 0; index < 3; index++) {
      detector.record({ tool: 'search', arguments: { query: 'film' }, documents: [{ id: '1', text: 'A film' }] });
    }
    return detector.flush({ step: number });
  }
  const early = await step(1);
  assert.equal(early.suppressed, 'checker-queue-timeout');
  assert.equal(early.check, null);
  assert.equal(pacer.snapshot().attempts, 1);
  assert.equal(pacer.snapshot().abortedBeforeStart, 1);
  assert.equal((await step(2)).check.usage.inputTokens, 12);
  assert.equal((await step(3)).suppressed, 'check-limit');
  assert.equal(calls, 2);
});

test('timeouts after dispatch are still recorded as unknown usage', async () => {
  const pacer = createOpenAIPacer({ fetchImpl: async (_url, { signal }) => new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, 2_000);
    signal.addEventListener('abort', () => { clearTimeout(timer); reject(signal.reason); }, { once: true });
  }) });
  const check = createOpenAIProgressChecker({ ...options, timeoutMs: 15, fetchImpl: pacer.fetch });
  const result = await check({ question: 'Which film?' });
  assert.equal(result.issue, 'checker-timeout');
  assert.equal(result[NOT_DISPATCHED], undefined);
  assert.equal(pacer.snapshot().attempts, 1);
  assert.equal(pacer.snapshot().abortedInFlight, 1);
});
