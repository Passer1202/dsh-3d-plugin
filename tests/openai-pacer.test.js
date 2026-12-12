import assert from 'node:assert/strict';
import test from 'node:test';
import { createOpenAIPacer } from '../evaluation/openai-pacer.mjs';

const endpoint = 'https://example.invalid/v1/chat/completions';
const body = maxOutput => JSON.stringify({ messages: [{ content: 'private input' }], max_completion_tokens: maxOutput });
const response = (remaining = 2_000_000, limit = 2_000_000, reset = '0s') => new Response(null, { headers: {
  'x-ratelimit-limit-requests': '5000', 'x-ratelimit-remaining-requests': '4999', 'x-ratelimit-reset-requests': '12ms',
  'x-ratelimit-limit-tokens': String(limit), 'x-ratelimit-remaining-tokens': String(remaining), 'x-ratelimit-reset-tokens': reset,
} });
const flush = () => new Promise(resolve => setImmediate(resolve));

function mockTransport() {
  const calls = [];
  function fetchImpl() {
    return new Promise(resolve => calls.push({ start: Date.now(), resolve }));
  }
  return { calls, fetchImpl };
}

test('headerless requests are charge-spaced and capped at two in flight', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 0 });
  const { calls, fetchImpl } = mockTransport();
  const pacer = createOpenAIPacer({ fetchImpl, fallbackRequestsPerMinute: 60_000,
    fallbackTokensPerMinute: 60_000, minSpacingMs: 1 });
  const options = { body: body(100) };
  const spacing = Math.ceil(Buffer.byteLength(options.body) / 3) + 100;
  const pending = Array.from({ length: 3 }, () => pacer.fetch(endpoint, options));
  assert.equal(calls.length, 1);
  t.mock.timers.tick(spacing - 1);
  assert.equal(calls.length, 1);
  t.mock.timers.tick(1);
  assert.deepEqual(calls.map(call => call.start), [0, spacing]);
  t.mock.timers.tick(spacing);
  assert.equal(calls.length, 2);
  calls[0].resolve(new Response());
  await flush();
  assert.deepEqual(calls.map(call => call.start), [0, spacing, spacing * 2]);
  calls.slice(1).forEach(call => call.resolve(new Response()));
  await Promise.all(pending);
  assert.equal(pacer.snapshot().maxInFlight, 2);
});

test('fresh quota balances permit four paced requests without charging estimates after feedback', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 0 });
  const events = [];
  const { calls, fetchImpl } = mockTransport();
  const pacer = createOpenAIPacer({ fetchImpl, onAttempt: event => events.push(event) });
  const seed = pacer.fetch(endpoint, { body: body(20) });
  calls[0].resolve(response());
  await seed;
  const pending = Array.from({ length: 4 }, () => pacer.fetch(endpoint, {
    body: body(280_000), headers: { authorization: 'Bearer private key' },
  }));
  for (let index = 0; index < 4; index++) t.mock.timers.tick(200);
  assert.deepEqual(calls.map(call => call.start), [0, 200, 400, 600, 800]);
  calls.slice(1).forEach(call => call.resolve(response()));
  await Promise.all(pending);
  assert.equal(pacer.snapshot().maxInFlight, 4);
  assert.equal(pacer.snapshot().responsesWithRateLimits, 5);
  assert.deepEqual(events[4].rateLimits.requests, { limit: 5000, remaining: 4999, resetMs: 12 });
  assert.equal(events[4].estimatedTokens, Math.ceil(Buffer.byteLength(body(280_000)) / 3) + 280_000);
  assert.doesNotMatch(JSON.stringify(events), /private input|private key|example\.invalid/u);
});

test('in-flight reservations block a large request without allowing small requests to cut in line', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 0 });
  const { calls, fetchImpl } = mockTransport();
  const pacer = createOpenAIPacer({ fetchImpl, minSpacingMs: 10 });
  const seed = pacer.fetch(endpoint, { body: body(20) });
  calls[0].resolve(response(65_000, 100_000, '21s'));
  await seed;
  const first = pacer.fetch(endpoint, { body: body(40_000) });
  const large = pacer.fetch(endpoint, { body: body(40_000) });
  const small = pacer.fetch(endpoint, { body: body(10) });
  t.mock.timers.tick(30);
  assert.deepEqual(calls.map(call => call.start), [0, 30]);
  t.mock.timers.tick(100);
  assert.equal(calls.length, 2);
  calls[1].resolve(response(95_000, 100_000, '3s'));
  await first;
  assert.deepEqual(calls.map(call => call.start), [0, 30, 130]);
  t.mock.timers.tick(14);
  assert.deepEqual(calls.map(call => call.start), [0, 30, 130, 144]);
  calls.slice(2).forEach(call => call.resolve(response()));
  await Promise.all([large, small]);
});

test('a late response with higher balance cannot refund a newer reservation', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 0 });
  const { calls, fetchImpl } = mockTransport();
  const pacer = createOpenAIPacer({ fetchImpl, minSpacingMs: 20 });
  const seed = pacer.fetch(endpoint, { body: body(20) });
  calls[0].resolve(response(100_000, 100_000));
  await seed;
  const older = pacer.fetch(endpoint, { body: body(10_000) });
  const newer = pacer.fetch(endpoint, { body: body(10_000) });
  t.mock.timers.tick(20);
  t.mock.timers.tick(20);
  calls[2].resolve(response(20_000, 100_000, '48s'));
  await newer;
  const waiting = pacer.fetch(endpoint, { body: body(10_000) });
  calls[1].resolve(response(100_000, 100_000));
  await older;
  t.mock.timers.tick(40);
  assert.equal(calls.length, 3);
  t.mock.timers.tick(6_000);
  assert.equal(calls.length, 4);
  calls[3].resolve(response());
  await waiting;
});

test('429 Retry-After pauses the shared queue and queued abort consumes no request slot', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 0 });
  const events = [];
  const { calls, fetchImpl } = mockTransport();
  const pacer = createOpenAIPacer({ fetchImpl, onAttempt: event => events.push(event) });
  const controller = new AbortController();
  const rateLimited = pacer.fetch(endpoint);
  const aborted = pacer.fetch(endpoint, { signal: controller.signal });
  const waiting = pacer.fetch(endpoint);
  calls[0].resolve(new Response(null, { status: 429, headers: { 'retry-after': new Date(5_000).toUTCString() } }));
  assert.equal((await rateLimited).status, 429);
  const reason = new Error('test cancellation');
  controller.abort(reason);
  await assert.rejects(aborted, error => error === reason);
  t.mock.timers.tick(4_999);
  assert.equal(calls.length, 1);
  t.mock.timers.tick(1);
  assert.deepEqual(calls.map(call => call.start), [0, 5_000]);
  calls[1].resolve(response());
  await waiting;
  assert.equal(events[0].retryAfterMs, 5_000);
  assert.equal(pacer.snapshot().rateLimited, 1);
  assert.equal(pacer.snapshot().abortedBeforeStart, 1);
  assert.equal(pacer.snapshot().attempts, 2);
});

test('a transport throw releases capacity and reports only sanitized timing', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 0 });
  const events = [];
  const failure = new Error('message from transport containing private details');
  let attempts = 0;
  const pacer = createOpenAIPacer({ maxConcurrent: 1, onAttempt: event => events.push(event),
    fetchImpl() {
      if (attempts++ === 0) throw failure;
      return response();
    },
  });
  const first = pacer.fetch(endpoint, { body: body(20) });
  const second = pacer.fetch(endpoint, { body: body(20) });
  await assert.rejects(first, error => error === failure);
  t.mock.timers.tick(1_000);
  assert.equal((await second).status, 200);
  assert.equal(events[0].status, null);
  assert.equal(events[0].rateLimits, null);
  assert.doesNotMatch(JSON.stringify(events), /private/u);
  assert.equal(pacer.snapshot().transportErrors, 1);
  assert.equal(pacer.snapshot().inFlight, 0);
});
