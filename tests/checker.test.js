import assert from 'node:assert/strict';
import test from 'node:test';
import { createOpenAIProgressChecker } from '../src/checker.js';

const config = { baseUrl: 'https://provider.invalid/v1/', apiKey: 'test-key', model: 'model-pinned' };
const input = { question: 'Example question?', candidate: { reason: 'repeated-read', callIds: [1, 2, 3] } };
const raw = { prompt_tokens: 120, completion_tokens: 15, prompt_cache_hit_tokens: 40, total_tokens: 135 };

test('checker sends JSON-mode request and records observed usage, including cache hits', async () => {
  const check = createOpenAIProgressChecker({ ...config, requestOptions: { thinking: { type: 'disabled' } }, fetchImpl: async (url, options) => {
    assert.equal(String(url), 'https://provider.invalid/v1/chat/completions');
    assert.equal(options.headers.authorization, 'Bearer test-key');
    assert.equal(options.redirect, 'error');
    const body = JSON.parse(options.body);
    assert.deepEqual(body.response_format, { type: 'json_object' });
    assert.deepEqual(body.thinking, { type: 'disabled' });
    assert.equal(body.stream, false);
    assert.equal(body.model, 'model-pinned');
    assert.equal(body.max_tokens, 800);
    assert.equal(body.temperature, 0);
    assert.deepEqual(JSON.parse(body.messages[1].content), input);
    return Response.json({
      model: 'model-returned', usage: raw,
      choices: [{ finish_reason: 'stop', message: { content: '{"status":"progress"}' } }],
    });
  } });
  assert.deepEqual(await check(input), {
    status: 'progress', model: 'model-returned', usage: { inputTokens: 120, outputTokens: 15, cachedInputTokens: 40, raw },
  });
});

test('OpenAI checker uses Luna JSON mode and the completion token limit', async () => {
  const check = createOpenAIProgressChecker({ ...config, provider: 'openai', model: 'gpt-6-luna',
    baseUrl: 'https://api.openai.com/v1', fetchImpl: async (url, { body }) => {
      assert.equal(url.href, 'https://api.openai.com/v1/chat/completions');
      const request = JSON.parse(body);
      assert.equal(request.reasoning_effort, 'none');
      assert.equal(request.max_completion_tokens, 800);
      assert.ok(!('max_tokens' in request));
      assert.ok(!('thinking' in request));
      assert.deepEqual(request.response_format, { type: 'json_object' });
      return Response.json({ choices: [{ finish_reason: 'stop', message: { content: '{"status":"uncertain"}' } }] });
    },
  });
  assert.equal((await check(input)).status, 'uncertain');
});

test('OpenAI checker retries a temporary 429 and stops on exhausted quota', async () => {
  for (const code of ['rate_limit_exceeded', 'insufficient_quota']) {
    let requests = 0;
    const check = createOpenAIProgressChecker({ ...config, provider: 'openai', fetchImpl: async () => {
      requests++;
      if (requests === 1) return Response.json({ error: { code } }, { status: 429, headers: { 'retry-after': '0' } });
      return Response.json({ choices: [{ finish_reason: 'stop', message: { content: '{"status":"uncertain"}' } }] });
    } });
    const result = await check(input);
    assert.equal(requests, code === 'rate_limit_exceeded' ? 2 : 1);
    assert.equal(result.issue, code === 'rate_limit_exceeded' ? undefined : 'checker-http-429');
  }
});

test('checker preserves provider usage for incomplete, invalid and failed responses', async () => {
  for (const [finish_reason, content, status, issue] of [
    ['length', '{"status":"stalled"}', 200, 'checker-incomplete'],
    ['stop', ' ', 200, 'checker-invalid-json'],
    ['stop', '[]', 200, 'checker-invalid-json'],
    ['stop', ' ', 503, 'checker-http-503'],
  ]) {
    const check = createOpenAIProgressChecker({ ...config, fetchImpl: async () => Response.json({
      usage: raw, choices: [{ finish_reason, message: { content } }],
    }, { status }) });
    const result = await check(input);
    assert.equal(result.status, 'uncertain');
    assert.equal(result.issue, issue);
    assert.deepEqual(result.usage.raw, raw);
  }
});

test('checker propagates task cancellation without treating missing usage as zero', async () => {
  const controller = new AbortController();
  controller.abort();
  const check = createOpenAIProgressChecker({ ...config, fetchImpl: async (_url, { signal }) => {
    signal.throwIfAborted();
  } });
  assert.deepEqual(await check(input, { signal: controller.signal }), { status: 'uncertain', issue: 'aborted', usage: null });
});
