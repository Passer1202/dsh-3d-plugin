import assert from 'node:assert/strict';
import { setTimeout } from 'node:timers/promises';
import test from 'node:test';
import { runHarnessTask } from '../src/runner.js';
import { NOT_DISPATCHED } from '../src/checker.js';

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
    const decision = script[step];
    const output = typeof decision === 'function' ? decision(request) : decision;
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

test('no-reminder requests match official until the first delivered notice', async () => {
  const script = [[search('c1','A')], [search('c2','A')], [search('c3','A')], '1971 [D1]'];
  const official = runScript('A', script);
  const bare = runScript('N', script);
  const [a, n] = await Promise.all([official.result, bare.result]);
  assert.equal(a.events.filter(e => e.type === 'reminder').length, 1);
  assert.equal(n.events.filter(e => e.type === 'reminder' || e.type === 'detection').length, 0);
  assert.deepEqual(official.requests.slice(0, 3), bare.requests.slice(0, 3));
  assert.notDeepEqual(official.requests[3], bare.requests[3]);
  assert.equal(n.status, 'completed');
});

test('the real Native DSH runner installs just the selected reminder condition', async () => {
  const script = [[search('c1', 'director')], [search('c2', 'who directed')], [search('c3', 'filmmaker')], '1971 [D1]'];
  const checker = async ({ question, batch, history }) => {
    assert.equal(question, QUESTION);
    assert.deepEqual(history.flatMap(call => call.documents.map(doc => doc.id)), ['D1', 'D1']);
    assert.equal(batch[0].documents[0].truncated, true);
    return {
      status: 'stalled', gap: 'Release year of the first feature.', nextAction: { tool: 'search', query: 'Ava Lee filmography',
        lead: { callId: batch[0].id, documentId: 'D1', quote: 'Ava Lee' } },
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
    const tools = run.events.filter(event => event.type === 'tool');
    assert.deepEqual(tools.filter(event => event.source !== 'pivot').map(event => event.result), [[hit], [hit], [hit]]);
    assert.deepEqual(tools.filter(event => event.source === 'pivot').map(event => event.result), mode === 'C' ? [[]] : []);
    const reminders = run.events.filter(event => event.type === 'reminder');
    assert.equal(reminders.length, mode === 'A' ? 0 : 1);
    if (mode === 'C') {
      assert.match(reminders[0].message, /Evidence gap: Release year of the first feature/);
      assert.match(reminders[0].message, /choose a different clue or source type/);
    }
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

test('C focuses only previously visible truncated reads and falls back to the original tool response', async () => {
  const script = [
    [search('original', 'original query')],
    [read('first', 'D1'), read('same-batch', 'D1'), read('short', 'D2')],
    [search('new-query', 'new query'), read('focused', 'D1')],
    [read('fallback', 'D1'), read('short-repeat', 'D2')],
    '1971 [D1]',
  ];
  const original = { docid: 'D1', text: 'Original prefix', truncated: true };
  const focused = { ...original, text: 'Relevant passage in 1971' };
  const short = { docid: 'D2', text: 'Short original', truncated: false };
  const focusedRequests = [];
  const retrieval = {
    search: async () => [hit],
    getDocument: async docid => (docid === original.docid ? original : short),
    async getFocusedDocument(docid, { question, query }) {
      focusedRequests.push({ docid, question, query });
      if (query === 'new query') throw new Error('Focus route failed');
      return focused;
    },
  };
  const readsOf = run => run.events.filter(event => event.type === 'tool' && event.tool === 'get_document')
    .map(event => event.content[0].text);
  const encode = values => values.map(value => JSON.stringify(value));
  const options = { retrieval, maxParallelToolCalls: 1, checkProgress: async () => null };
  const enabled = runScript('C', script, { ...options, detectorOptions: { focusRepeatedDocument: true } });
  const disabled = runScript('C', script, options);
  const control = runScript('A', script, { ...options, detectorOptions: { focusRepeatedDocument: true } });
  const [c, cDisabled, a] = await Promise.all([enabled.result, disabled.result, control.result]);
  const other = await runScript('C', [[read('separate', 'D1')], 'Answer'], {
    ...options, question: 'Different question', detectorOptions: { focusRepeatedDocument: true },
  }).result;
  assert.deepEqual([c, cDisabled, a, other].map(run => run.status), Array(4).fill('completed'));
  assert.deepEqual(enabled.requests[0].tools, control.requests[0].tools);
  assert.deepEqual(readsOf(c), encode([original, original, short, focused, original, short]));
  assert.deepEqual(readsOf(cDisabled), encode([original, original, short, original, original, short]));
  assert.deepEqual(readsOf(a), readsOf(cDisabled));
  assert.deepEqual(readsOf(other), encode([original]));
  assert.deepEqual(focusedRequests, [
    { docid: 'D1', question: QUESTION, query: 'original query' },
    { docid: 'D1', question: QUESTION, query: 'new query' },
  ]);
});

test('C uses a targeted pivot excerpt to change the next Native DSH tool action', async () => {
  const weakTerms = ['festival', 'biography'];
  const usefulTerms = ['film archive', 'first feature', 'release'];
  const weakQuery = `"Ava Lee" ${weakTerms.join(' ')}`;
  const usefulQuery = `"Ava Lee" ${usefulTerms.join(' ')}`;
  const source = { docid: 'archive', snippet: 'Ava Lee presented her first feature at its 1971 release.' };
  const results = new Map([[weakQuery, [{ docid: 'aside', snippet: 'Ava Lee joined the festival jury.' }]], [usefulQuery, [source]]]);
  const script = [[search('c1', 'director')], [search('c2', 'who directed')], [search('c3', 'filmmaker')],
    request => {
      const notice = request.messages.at(-1).content;
      assert.match(notice, /Read document "archive"/u);
      assert.ok(notice.includes(source.snippet));
      assert.ok(!notice.includes('festival jury'));
      return [read('c4', 'archive')];
    }, '1971 [archive]'];
  const { result } = runScript('C', script, {
    retrieval: {
      async search(query) { return results.get(query) ?? [hit]; },
      async getDocument(docid) { return { docid, text: source.snippet }; },
    },
    async checkProgress({ batch }) {
      const { ref } = batch[0].documents[0];
      const lead = { ref, quote: 'Ava Lee' };
      return { status: 'stalled', gap: 'Release year of the first feature.', evidence: [{ ref }],
        nextActions: [weakTerms, usefulTerms].map(terms => ({ tool: 'search', terms, lead, targetTerms: ['first feature', 'release'] })) };
    },
  });
  const run = await result;
  assert.equal(run.status, 'completed');
  assert.equal(run.answer, '1971 [archive]');
  assert.deepEqual(run.events.filter(event => event.source === 'pivot').map(event => event.result), [[], [source]]);
  assert.ok(run.events.some(event => event.tool === 'get_document' && event.arguments.doc_id === 'archive'));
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

test('the OpenAI development Agent sends tool-compatible Luna parameters', async () => {
  const { requests, result } = runScript('B', [[search('c1', 'director')], '1971'], {
    provider: 'openai', model: 'gpt-6-luna', baseUrl: 'https://api.openai.com/v1',
  });
  const run = await result;
  assert.equal(run.status, 'completed');
  assert.equal(run.answer, '1971');
  assert.equal(requests[0].model, 'gpt-6-luna');
  assert.equal(requests[0].reasoning_effort, 'none');
  assert.equal(requests[0].max_completion_tokens, 2048);
  assert.ok(!('max_tokens' in requests[0]));
  assert.ok(!('thinking' in requests[0]));
  assert.deepEqual(requests[0].tools.map(tool => tool.function.name).sort(), ['get_document', 'search']);
});

test('the native loop delivers the revised C reminder for cross-step revisits', async () => {
  const results = {
    first: ['a', 'b', 'c', 'd', 'e'], second: ['f', 'g', 'h', 'i', 'j'],
    third: ['a', 'b', 'c', 'd', 'k'], fourth: ['d', 'e', 'f', 'g', 'l'], fifth: ['g', 'h', 'i', 'j', 'm'],
  };
  const script = [[search('c1', 'first'), search('c2', 'second')],
    [search('c3', 'third')], [search('c4', 'fourth')], [search('c5', 'fifth')], 'Insufficient evidence.'];
  const retrieval = {
    search: async query => results[query].map(docid => ({ docid, snippet: `Source ${docid}` })),
    getDocument: async () => null,
  };
  const checkProgress = async ({ candidate, batch }) => {
    assert.deepEqual(candidate, { reason: 'revisited-search', callIds: [3, 4, 5] });
    const { id, documents: [{ id: documentId, text }] } = batch[0];
    return { status: 'stalled', evidence: [{ callId: id, documentId, quote: text }],
      gap: 'Release year still open.', nextAction: { tool: 'get_document', documentId } };
  };

  const revision = runScript('C', script, { retrieval, checkProgress });
  const control = runScript('B', script, { retrieval });
  const [c, b] = await Promise.all([revision.result, control.result]);
  assert.equal(c.status, 'completed');
  assert.equal(b.status, 'completed');
  assert.equal(b.events.filter(event => event.type === 'reminder').length, 0);
  const reminders = c.events.filter(event => event.type === 'reminder');
  assert.equal(reminders.length, 1);
  assert.match(reminders[0].message, /Read document "g"/);
  assert.ok(revision.requests.at(-1).messages.some(message => message.content === reminders[0].message));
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
      const { id, documents: [body] } = batch[1];
      return { status: 'progress', evidence: [{ callId: id, documentId: body.id, quote: body.text }],
        usage: { inputTokens: 9, outputTokens: 2 } };
    },
  });
  const run = await result;
  assert.equal(run.status, 'completed');
  assert.equal(checked, 1);
  assert.deepEqual(completionOrder, ['get_document', 'search']);
  assert.equal(run.events.find(event => event.type === 'detection' && event.check)?.check.status, 'progress');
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

test('the last allowed model decision counts as an answer in both conditions', async () => {
  for (const mode of ['A', 'C']) {
    const script = [[search('c1', 'director')], request => {
      assert.equal(request.tool_choice, mode === 'C' ? 'none' : undefined);
      assert.equal(request.messages.some(message => message.content?.includes('last available model decision')), mode === 'C');
      return '1971 [D1]';
    }];
    const { result } = runScript(mode, script, { maxSteps: 2, detectorOptions: { finalizeAtLimit: true },
      async checkProgress() { assert.fail('no repeat yet'); } });
    const run = await result;
    assert.equal(run.status, 'completed');
    assert.equal(run.steps, 2);
    assert.equal(run.answer, '1971 [D1]');
    assert.equal(run.events.filter(event => event.type === 'budget_notice').length, mode === 'C' ? 1 : 0);
  }
});

test('C reviews an unresolved draft with a bounded new route and keeps the revised answer', async () => {
  const script = [[search('c1', 'director')], 'I can’t reliably identify the director.', request => {
    assert.ok(request.messages.some(message => message.content?.includes('Review the unresolved draft')));
    assert.ok(request.messages.some(message => message.content?.includes('search the original relationship using a different identity or source')));
    assert.ok(request.messages.some(message => message.content?.includes('I can’t reliably identify')));
    return [read('c2', 'D1')];
  }, '1971 [D1]'];
  const { result } = runScript('C', script, { maxSteps: 4, detectorOptions: { reviewUnresolvedAnswer: true },
    async checkProgress() { assert.fail('no repeated retrieval'); } });
  const run = await result;
  assert.equal(run.status, 'completed');
  assert.equal(run.steps, 4);
  assert.equal(run.answer, '1971 [D1]');
  assert.equal(run.events.filter(event => event.type === 'draft_review').length, 1);
  assert.equal(run.events.filter(event => event.type === 'budget_notice').length, 1);
});

test('C reserves model decisions for verification after a provisional answer', async () => {
  const { requests, result } = runScript('C', [[search('c1', 'director')], 'I can’t identify the release year.',
    [read('c2', 'D1')], '1971 [D1]'], {
    maxSteps: 8, detectorOptions: { earlyDraft: true, reviewUnresolvedAnswer: true, initialPlan: true },
    async checkProgress(input) {
      assert.equal(input.phase, 'initial_plan');
      return { focus: 'Determine the release year.', queries: ['Ava Lee first feature release', 'The Forest film director archive'] };
    },
  });
  const run = await result;
  assert.equal(run.status, 'completed');
  assert.equal(run.steps, 4);
  assert.equal(run.answer, '1971 [D1]');
  assert(requests[0].messages.some(message => message.content?.includes('Ava Lee first feature release')));
  assert.equal(requests[1].tool_choice, 'none');
  assert.equal(requests[2].tool_choice, undefined);
  assert.equal(run.events.filter(event => event.type === 'draft_checkpoint').length, 1);
  assert.equal(run.events.filter(event => event.type === 'draft_review').length, 1);
});

test('a grounded audit can steer a confident but conflicting answer', async () => {
  const toolSteps = Array.from({ length: 7 }, (_, index) => [search(`c${index}`, `director ${index}`)]);
  const { result } = runScript('C', [...toolSteps, 'The release year is 1972 [D1].', request => {
    assert.ok(request.messages.some(message => message.content?.includes('Recheck source "D1"')));
    assert.ok(request.messages.some(message => message.content?.includes('first feature release archive')));
    return '1971 [D1]';
  }], { detectorOptions: { auditCandidate: true, maxChecks: 0 }, async checkProgress(input) {
    assert.equal(input.phase, 'answer_audit');
    assert.equal(input.passages[0].id, 'D1');
    return { status: 'revise', ref: input.passages[0].ref, reason: 'The source names the director but gives no release year.',
      nextQuery: 'first feature release archive' };
  } });
  const run = await result;
  assert.equal(run.status, 'completed');
  assert.equal(run.steps, 9);
  assert.equal(run.answer, '1971 [D1]');
  assert.equal(run.events.filter(event => event.type === 'answer_audit').length, 1);
});

test('C compacts identical returned text and keeps call IDs and evidence in the session log', async () => {
  const snippet = EXCERPT.repeat(20);
  const script = [[search('c1', 'first')], [search('c2', 'same')], [search('c3', 'updated')], '1971 [D1]'];
  for (const mode of ['A', 'C']) {
    const { requests, result } = runScript(mode, script, {
      detectorOptions: { compactEvidence: true, maxChecks: 0 },
      async checkProgress() { assert.fail('no checker budget'); },
      retrieval: {
        async search(query) { return [{ ...hit, snippet: query === 'updated' ? snippet + ' New archival detail.' : snippet }]; },
        async getDocument() { return null; },
      },
    });
    const run = await result;
    assert.equal(run.answer, '1971 [D1]');
    const tools = requests.at(-1).messages.filter(message => message.role === 'tool');
    assert.deepEqual(tools.map(message => message.tool_call_id), ['c1', 'c2', 'c3']);
    assert.equal(JSON.parse(tools[0].content)[0].snippet, snippet);
    assert.equal(JSON.parse(tools[2].content)[0].snippet, snippet + ' New archival detail.');
    const repeat = JSON.parse(tools[1].content)[0];
    assert.equal(repeat.docid, hit.docid);
    assert.equal(repeat.score, hit.score);
    assert.equal(repeat.snippet, mode === 'C' ? undefined : snippet);
    assert.equal(repeat.same_text_as_earlier, mode === 'C' ? 'snippet' : undefined);
    assert.equal(run.events.filter(event => event.type === 'tool')[1].documents[0].text, snippet);
  }
});

test('a route check cancelled in the queue can still run on a later step', async () => {
  const calls = Array.from({ length: 26 }, (_, i) => [search(`c${i}`, `film ${i}`)]);
  let attempts = 0;
  const { result } = runScript('C', [...calls, '1971'], {
    maxSteps: 100, detectorOptions: { recoverStalledRoute: true, maxChecks: 0 },
    async checkProgress({ phase }) {
      assert.equal(phase, 'route_recovery');
      if (attempts++ === 0) return { [NOT_DISPATCHED]: true, issue: 'checker-queue-timeout' };
      return { status: 'continue', usage: { inputTokens: 12 } };
    },
  });
  const run = await result;
  assert.equal(attempts, 2);
  assert.equal(run.events.filter(e => e.type === 'checker_skipped').length, 1);
  assert.deepEqual(run.events.filter(e => e.role === 'checker').map(e => e.type), ['usage']);
});

test('C can actually execute a different search and move the stalled model off the previous history', async () => {
  const oldCalls = Array.from({ length: 23 }, (_, index) => [search(`c${index}`, `festival results ${index}`)]);
  const routeQuery = 'director first feature archive release';
  const source = { docid: 'archive', snippet: 'Her first feature was released in 1971.' };
  const { result } = runScript('C', [...oldCalls, request => {
    assert.ok(request.messages.some(message => message.content === QUESTION));
    assert.equal(request.messages.filter(message => message.role === 'tool').length, 0);
    assert.ok(request.messages.some(message => message.content?.includes(source.snippet)));
    assert.ok(request.messages.some(message => message.content?.includes(EXCERPT)));
    assert.ok(!request.messages.some(message => message.content?.includes('invented fact not in a source')));
    return [read('verified', source.docid)];
  }, '1971 [archive]'], {
    maxSteps: 100,
    detectorOptions: { compactEvidence: true, recoverStalledRoute: true, maxChecks: 0 },
    async checkProgress({ phase, passages, attempts }) {
      assert.equal(phase, 'route_recovery');
      assert.equal(attempts.length, 12);
      return { status: 'change', focus: 'Release year', anchor: 'first feature', query: routeQuery,
        evidence: [{ ref: passages[0].ref, quote: EXCERPT }, { ref: passages[0].ref, quote: 'invented fact not in a source' }] };
    },
    retrieval: {
      async search(query) { return query === routeQuery ? [source] : [hit]; },
      async getDocument(docid) { return { docid, text: source.snippet }; },
    },
  });
  const run = await result;
  assert.equal(run.answer, '1971 [archive]');
  assert.equal(run.steps, 25);
  assert.equal(run.events.filter(event => event.type === 'route_reset').length, 1);
  assert.deepEqual(run.events.filter(event => event.source === 'pivot').map(event => event.result), [[source]]);
});

test('a supported cited answer with a secondary caveat is kept if the auditor identifies no conflict', async () => {
  const decisions = Array.from({ length: 7 }, (_, index) => [search(`c${index}`, `director ${index}`)]);
  const answer = '1971 [D1]\n\nI cannot verify the festival date.';
  const { result } = runScript('C', [...decisions, answer], {
    detectorOptions: { auditCandidate: true, reviewUnresolvedAnswer: true, preserveCitedDraft: true, maxChecks: 0 },
    async checkProgress({ phase }) {
      assert.equal(phase, 'answer_audit');
      return { status: 'uncertain' };
    },
  });
  const run = await result;
  assert.equal(run.answer, answer);
  assert.equal(run.steps, 8);
  assert.equal(run.events.filter(event => event.type === 'draft_review').length, 0);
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
