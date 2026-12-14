import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readJson } from '../evaluation/run.mjs';
import { createFlashTransport, flashCny, flashConfig } from '../evaluation/flash-transport.mjs';

const usage = { prompt_tokens: 1_000_000, completion_tokens: 5_000, prompt_cache_hit_tokens: 500_000 };
const weekend = Date.parse('2026-12-12T04:00:00Z');

test('Flash charges cache hits once, uses Beijing time and rejects impossible usage', () => {
  assert.equal(flashCny(usage, weekend), 0.53);
  assert.equal(flashCny(usage, Date.parse('2026-12-11T03:00:00Z')), 1.06);
  assert.equal(flashCny(usage, Date.parse('2026-12-11T04:00:00Z')), 0.53);
  assert.equal(flashCny({ ...usage, prompt_tokens: 42 }, weekend), null);
});

test('Flash uses a separate model, endpoint and fixed prices for both roles', async () => {
  const cfg = await readJson(new URL('../evaluation/config.json', import.meta.url));
  const { agent, checker, pricingUsdPerMillion } = cfg;
  const plan = { model: 'deepseek-flash', timeoutMs: 900_000, flashSettings: { agent, checker, pricingUsdPerMillion } };
  assert.equal(flashConfig(cfg, plan).timeoutMs, 900_000);
  for (const change of [{ model: 'gpt-6-luna' }, { flashSettings: {} }, { timeoutMs: 10 }]) {
    assert.throws(() => flashConfig(cfg, { ...plan, ...change }));
  }
  const other = { ...agent, baseUrl: 'https://example.invalid' };
  assert.throws(() => flashConfig({ ...cfg, agent: other }, { ...plan, flashSettings: { ...plan.flashSettings, agent: other } }));
});

test('Flash counts previous attempts, preserves the response and stops starting requests at threshold', async () => {
  const log = [];
  const transport = createFlashTransport({ stopCny: 1, prior: [{ estimatedCny: 0.5 }],
    onAttempt: event => log.push(event), fetchImpl: async () => Response.json({ usage }) });
  const r = await transport.fetch('https://example.invalid', { body: 'private question' });
  assert.deepEqual((await r.json()).usage, usage);
  await assert.rejects(transport.fetch('https://example.invalid', {}), /threshold/u);
  assert.equal(log.length, 1);
  assert.equal(log[0].id, 2);
  assert.doesNotMatch(JSON.stringify(log), /private|question|https/u);
});

test('missing usage and payment failures stop Flash requests across workers', async () => {
  for (const status of [200, 402]) {
    let count = 0;
    const transport = createFlashTransport({ onAttempt() {}, fetchImpl: async () => {
      count++;
      return Response.json({}, { status });
    } });
    await transport.fetch('https://example.invalid', {});
    await assert.rejects(transport.fetch('https://example.invalid', {}), /usage|account/u);
    assert.equal(count, 1);
  }
});

test('a locked study never sends during peak hours and binds each request to its response', async t => {
  const now = t.mock.method(Date, 'now', () => Date.parse('2026-12-14T01:00:00Z'));
  const log = [];
  const channel = createFlashTransport({ offPeakOnly:true, onAttempt:e=>log.push(e),
    fetchImpl: async () => Response.json({ id:'private-id', usage }) });
  const request = {body:'private prompt'};
  await assert.rejects(channel.fetch('https://example.invalid', request), /peak pricing/);
  assert.equal(log.length, 0);
  now.mock.mockImplementation(() => Date.parse('2026-12-14T10:00:00Z'));
  await channel.fetch('https://example.invalid', request);
  assert.equal(log[0].estimatedCny, 0.53);
  const hash = text => createHash('sha256').update(text).digest('hex');
  assert.equal(log[0].bodySha256, hash(request.body));
  assert.equal(log[0].responseIdSha256, hash('private-id'));
  assert.doesNotMatch(JSON.stringify(log), /private/);
});
