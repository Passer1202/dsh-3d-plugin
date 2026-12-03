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
