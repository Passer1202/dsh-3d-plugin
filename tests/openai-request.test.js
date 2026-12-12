import assert from 'node:assert/strict';
import test from 'node:test';
import { fetchOpenAI } from '../src/openai-request.js';

const endpoint = 'https://example.invalid';
const limited = code => Response.json({ error: { code } }, { status: 429 });

test('a rate limit with reported usage is passed to the usage recorder', async () => {
  const usage = { prompt_tokens: 120, completion_tokens: 15 };
  let count = 0;
  const result = await fetchOpenAI(async () => {
    count++;
    return Response.json({ error: { code: 'too_many_requests' }, usage }, { status: 429 });
  }, endpoint, {});
  assert.deepEqual((await result.json()).usage, usage);
  assert.equal(count, 1);
});

test('Retry-After exactly at the limit is honored without excess jitter', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  t.mock.method(Math, 'random', () => 0.95);
  let count = 0;
  const result = fetchOpenAI(async () => ++count === 1
    ? Response.json({}, { status: 429, headers: { 'retry-after': '60' } })
    : new Response(), endpoint, {});
  await new Promise(resolve => setImmediate(resolve));
  t.mock.timers.tick(59_999);
  assert.equal(count, 1);
  t.mock.timers.tick(1);
  assert.equal((await result).status, 200);
  assert.equal(count, 2);
});

test('mixed rate limit codes share a single budget of four HTTP attempts', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const codes = ['rate_limited', 'too_many_requests', undefined, 'rate_limit_exceeded'];
  let count = 0;
  const result = fetchOpenAI(async () => limited(codes[count++]), endpoint, {});
  for (let i = 1; i <= 3; ++i) {
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(count, i);
    t.mock.timers.tick(60_000);
  }
  assert.equal((await result).status, 429);
  assert.equal(count, 4);
});

test('unknown errors and exhausted quota are not retried', async () => {
  for (const code of ['insufficient_quota', 'unknown_error']) {
    let count = 0;
    const response = await fetchOpenAI(async () => { count++; return limited(code); }, endpoint, {});
    assert.equal(response.status, 429);
    assert.equal(count, 1);
  }
});

test('aborting the wait prevents another attempt', async () => {
  const abort = new AbortController();
  let count = 0;
  const result = fetchOpenAI(async () => {
    count++;
    abort.abort();
    return limited('too_many_requests');
  }, endpoint, { signal: abort.signal });
  await assert.rejects(result, { name: 'AbortError' });
  assert.equal(count, 1);
});
