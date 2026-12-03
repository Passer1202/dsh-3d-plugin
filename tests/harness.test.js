import assert from 'node:assert/strict';
import { setTimeout } from 'node:timers/promises';
import test from 'node:test';
import { runHarnessTask } from '../src/runner.js';

const QUESTION = 'When did the director release her first feature?';
const EXCERPT = 'Ava Lee directed The Forest.';
const makeCall = (id, name, args) => ({ id, type: 'function', function: { name, arguments: JSON.stringify(args) } });
const search = (id, query) => makeCall(id, 'search', { query });
const read = (id, docId) => makeCall(id, 'get_document', { doc_id: docId });
const hit = { docid: 'D1', snippet: EXCERPT, score: 2, truncated: true };

function runScript(mode, script, options = {}) {
  const requests = [];
  const fetchImpl = async (_url, { body }) => {
    const request = JSON.parse(body);
    const step = requests.push(request) - 1;
    if (step >= script.length) throw new Error('unexpected model request');
    const output = script[step];
    const message = Array.isArray(output) ? { tool_calls: output } : { content: output };
    return Response.json({
      id: `reply-${step}`, model: 'mock-model-2026-12-03',
      choices: [{ message, finish_reason: Array.isArray(output) ? 'tool_calls' : 'stop' }],
      usage: { prompt_tokens: 19, completion_tokens: 3, prompt_tokens_details: { cached_tokens: 5 } },
    });
  };
  const retrieval = {
    search: async () => [hit],
    getDocument: async id => ({ docid: id, text: 'Her first feature was released in 1971.', truncated: true }),
  };
  return {
    requests,
    result: runHarnessTask({
      mode, question: QUESTION, retrieval, fetchImpl, model: 'mock-model',
      baseUrl: 'https://provider.test/v1', apiKey: 'mock', thinking: 'disabled', ...options,
    }),
  };
}

test('the real Native DSH runner installs just the selected reminder condition', async () => {
  const script = [[search('c1', 'director')], [search('c2', 'who directed')], [search('c3', 'filmmaker')], '1971 [D1]'];
  const checker = async ({ question, batch, history }) => {
    assert.equal(question, QUESTION);
    assert.deepEqual(history.flatMap(call => call.documents.map(doc => doc.id)), ['D1', 'D1']);
    assert.equal(batch[0].documents[0].truncated, true);
    return {
      status: 'stalled', gap: 'Release year of the first feature.', suggestion: 'Search for the filmography.',
      evidence: [{ callId: batch[0].id, documentId: 'D1', quote: EXCERPT }],
      usage: { inputTokens: 17, outputTokens: 4, cachedInputTokens: 0, raw: { counted: true } },
    };
  };

  for (const mode of ['A', 'B', 'C']) {
    const { requests, result } = runScript(mode, script, { checkProgress: checker });
    const run = await result;
    assert.equal(run.status, 'completed');
    assert.equal(run.answer, '1971 [D1]');
    assert.deepEqual(requests[0].tools.map(tool => tool.function.name).sort(), ['get_document', 'search']);
    assert.equal(requests[0].thinking.type, 'disabled');
    assert.deepEqual(run.events.filter(event => event.type === 'tool').map(event => event.result), [[hit], [hit], [hit]]);
    const reminders = run.events.filter(event => event.type === 'reminder');
    assert.equal(reminders.length, mode === 'A' ? 0 : 1);
    if (mode === 'C') assert.match(reminders[0].message, /Search for the filmography/);
    if (mode !== 'A') {
      assert.equal(reminders[0].source, 'progress-repeat-reminder');
      assert.ok(requests.at(-1).messages.some(message => message.role === 'user' && message.content === reminders[0].message));
    }
    const agentUsage = run.events.filter(event => event.type === 'usage' && event.role === 'agent');
    assert.equal(agentUsage.length, 4);
    assert.equal(agentUsage[0].inputTokens, 19);
    assert.equal(agentUsage[0].cachedInputTokens, 5);
    assert.equal(agentUsage[0].model, 'mock-model-2026-12-03');
    assert.equal(run.events.filter(event => event.type === 'usage' && event.role === 'checker').length, mode === 'C' ? 1 : 0);
    const { usage } = run.sessionLog.find(event => event.type === 'assistant/message').data;
    assert.deepEqual(usage, { inputTokens: 14, outputTokens: 3, totalTokens: 22, cacheReadTokens: 5 });
  }
});

test('condition A uses the upstream notice for an identical-call chain', async () => {
  const script = [[search('c1', 'director')], [search('c2', 'director')], [search('c3', 'director')], '1971'];
  const { requests, result } = runScript('A', script);
  const run = await result;
  assert.equal(run.status, 'completed');
  const reminders = run.events.filter(event => event.type === 'reminder');
  assert.equal(reminders.length, 1);
  assert.equal(reminders[0].source, 'repeat-tool-reminder');
  assert.match(reminders[0].message, /identical arguments/);
  assert.ok(requests[3].messages.some(message => message.content === reminders[0].message));
});

test('C checks the entire parallel step in model call order and keeps the body evidence', async () => {
  const script = [[search('c1', 'director')], [search('c2', 'who directed')],
    [search('c3', 'filmmaker'), read('c4', 'D1')], '1971'];
  let checked = 0;
  const completionOrder = [];
  const { result } = runScript('C', script, {
    retrieval: {
      async search(query, { signal }) {
        if (query === 'filmmaker') {
          await setTimeout(15, undefined, { signal });
          completionOrder.push('search');
        }
        return [hit];
      },
      async getDocument(id) {
        completionOrder.push('get_document');
        return { docid: id, text: 'Her first feature was released in 1971.', truncated: true };
      },
    },
    async checkProgress({ batch }) {
      checked += 1;
      assert.deepEqual(batch.map(call => call.tool), ['search', 'get_document']);
      assert.equal(batch[1].documents[0].truncated, true);
      assert.match(batch[1].documents[0].text, /1971/);
      return { status: 'progress', usage: { inputTokens: 9, outputTokens: 2 } };
    },
  });
  const run = await result;
  assert.equal(run.status, 'completed');
  assert.equal(checked, 1);
  assert.deepEqual(completionOrder, ['get_document', 'search']);
  assert.deepEqual(run.events.filter(event => event.type === 'tool').map(event => event.callId), ['c1', 'c2', 'c3', 'c4']);
  assert.equal(run.events.filter(event => event.type === 'reminder').length, 0);
});

test('step exhaustion has no checker request after the decision budget', async () => {
  const script = [[search('c1', 'director')], [search('c2', 'who directed')],
    [search('c3', 'filmmaker')], 'should never be requested'];
  const { requests, result } = runScript('C', script, {
    maxSteps: 3,
    async checkProgress() { assert.fail('checker must not run before a rejected step'); },
  });
  const run = await result;
  assert.equal(run.status, 'budget_exhausted');
  assert.equal(run.steps, 3);
  assert.equal(requests.length, 3);
  assert.equal(run.events.filter(event => event.type === 'usage' && event.role === 'checker').length, 0);
});

test('an external deadline aborts the actual provider request and retains missing usage', async () => {
  const controller = new AbortController();
  const { result } = runScript('B', [], {
    signal: controller.signal,
    async fetchImpl(_url, { signal }) {
      controller.abort(new DOMException('deadline', 'TimeoutError'));
      signal.throwIfAborted();
    },
  });
  const run = await result;
  assert.equal(run.status, 'timeout');
  assert.equal(run.answer, '');
  const usage = run.events.find(event => event.type === 'missing_usage');
  assert.equal(usage.role, 'agent');
  assert.equal(usage.raw, null);
});

test('a checker transport failure keeps usage unknown and does not supply advice', async () => {
  const script = [[search('c1', 'director')], [search('c2', 'who directed')], [search('c3', 'filmmaker')], '1971'];
  const { result } = runScript('C', script, {
    async checkProgress() { throw new Error('network unavailable'); },
  });
  const run = await result;
  assert.equal(run.status, 'completed');
  const usage = run.events.filter(event => event.type === 'missing_usage' && event.role === 'checker');
  assert.equal(usage.length, 1);
  assert.equal(run.events.filter(event => event.type === 'reminder').length, 0);
});

test('provider interruption keeps reported usage and fails the trial', async () => {
  const { result } = runScript('A', [], {
    async fetchImpl() {
      return Response.json({
        id: 'interrupted', model: 'mock-model-2026-12-03', system_fingerprint: 'snapshot-1',
        choices: [{ message: { content: 'unverified partial response' }, finish_reason: 'insufficient_system_resource' }],
        usage: { prompt_tokens: 30, completion_tokens: 5 },
      });
    },
  });
  const run = await result;
  assert.equal(run.status, 'failed');
  assert.equal(run.answer, '');
  const [usage] = run.events.filter(event => event.type === 'usage');
  assert.equal(usage.outputTokens, 5);
  assert.equal(usage.systemFingerprint, 'snapshot-1');
});
