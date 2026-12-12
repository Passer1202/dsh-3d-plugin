import test from 'node:test';
import assert from 'node:assert/strict';
import { unresolvedDraft, recoveryPlan, withRecovery } from '../src/recovery.js';
import { runHarnessTask } from '../src/runner.js';
import { reuseFirstPass } from '../evaluation/reuse-first-pass.mjs';

const question = 'Where was the Glasgow novel printed by the Northern press?';
const search = query => ({ type: 'tool', tool: 'search', arguments: { query },
  result: [{ docid: 'x', snippet: 'Glasgow novel, printed at Northern press.' }, { docid: 'y', snippet: 'novel' }] });
const hit = search('Glasgow').result[0];

test('an uncertainty statement can reopen a draft, a definite answer stays closed', () => {
  assert.equal(unresolvedDraft('**I cannot verify** this information.'), true);
  assert.equal(unresolvedDraft('I could not locate a supporting article.'), true);
  assert.equal(unresolvedDraft('Printed by the Northern press [x].'), false);
});

test('unread lead requires distinct searches and support from other clues, excludes opened documents', () => {
  const observations = [search('Glasgow'), search('Glasgow')];
  assert.deepEqual(recoveryPlan(question, observations).unread, []);
  observations.push(search('novel'));
  assert.deepEqual(recoveryPlan(question, observations).unread, ['x']);
  observations.push({ type: 'tool', tool: 'get_document', result: { docid: 'x', text: 'Body' } });
  assert.deepEqual(recoveryPlan(question, observations).unread, []);
});

const base = { mode: 'C', question, model: 'mock', maxSteps: 7, detectorOptions: { flashProfile: 'recovery' },
  baseUrl: 'https://example.invalid', apiKey: 'mock',
  retrieval: { async search() { return [hit]; }, async getDocument() { return { docid: 'x', text: 'body' }; } } };
test('a fresh DSH session sees the recovery guidance only once and shares the decision budget', async () => {
  const requests = [];
  const result = await runHarnessTask({ ...base, async fetchImpl(_, options) {
    requests.push(JSON.parse(options.body));
    const call = { id: 'c1', type: 'function', function: { name: 'search', arguments: '{"query":"Glasgow"}' } };
    const message = requests.length === 1 ? { content: 'I cannot verify the old hypothesis.' }
      : requests.length === 2 ? { tool_calls: [call] } : { content: 'Northern press [x].' };
    return Response.json({ choices: [{ message, finish_reason: message.content ? 'stop' : 'tool_calls' }] });
  } });
  assert.equal(result.status, 'completed');
  assert.equal(result.steps, 3);
  assert.equal(result.answer, 'Northern press [x].');
  assert.equal(result.events.filter(e => e.type === 'recovery_start').length, 1);
  assert.ok(!JSON.stringify(requests[1]).includes('old hypothesis'));
  assert.match(JSON.stringify(requests[1]), /Reopen the unanswered/u);
  assert.equal(requests[2].messages.filter(m => m.content?.includes('Reopen the unanswered')).length, 1);
});

test('no retry without spare decisions or after a supported first answer, including cached trials', async () => {
  const done = { status: 'completed', steps: 6, answer: 'I cannot verify this.', events: [], sessionLog: [] };
  const never = async () => assert.fail('unexpected paid call');
  assert.equal(await withRecovery(base, never, async () => done), done);
  const accepted = { ...done, steps: 2, answer: 'Northern press [x].', events: [search('novel')] };
  const replay = reuseFirstPass(never, { completed: accepted, elapsedMs: 4, question }, 5000);
  const events = [];
  assert.equal(await replay({ ...base, onEvent: e => events.push(e), signal: new AbortController().signal }), accepted);
  assert.deepEqual(events, accepted.events);
  await assert.rejects(replay({ ...base, question: 'different' }), /differs/);
});
