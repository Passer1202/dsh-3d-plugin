import test from 'node:test';
import assert from 'node:assert/strict';
import { leanDetector, leanMessages, extractPassages } from '../src/lean-retrieval.js';
import { runHarnessTask } from '../src/runner.js';

const question = 'Which writer? The first edition was printed in Glasgow.';
const filler = 'Unrelated filler. '.repeat(80);
const snippet = 'Title of the book\n' + filler + ' First edition printed in Glasgow: 1971.';
const body = 'A source. ' + filler.repeat(10) + 'First edition printed in Glasgow: 1971.';
const doc = { docid: '9', text: body, truncated: true };
const hit = { docid: '9', snippet, score: 1, truncated: true };
function exchange(id, name, args, data) {
  return [{ role: 'assistant', tool_calls: [{ id, function: { name, arguments: JSON.stringify(args) } }] },
    { role: 'tool', tool_call_id: id, content: JSON.stringify(data) }];
}
const search = id => exchange(id, 'search', { query: 'first edition' }, [hit]);
const read = id => exchange(id, 'get_document', { doc_id: '9' }, doc);

test('lean selection keeps titles and distant matching evidence in the original order', () => {
  for (const [text, full] of [[snippet, false], [body, true]]) {
    const result = extractPassages(text, question, 'first edition', full);
    assert.ok(result.length < text.length);
    assert.match(result, /Glasgow: 1971/u);
    let cursor = 0;
    for (const span of result.split('\n[…]\n')) {
      const pos = text.indexOf(span, cursor);
      assert.ok(pos >= cursor);
      cursor = pos + span.length;
    }
  }
});

test('lean view preserves prefixes, all source IDs, new evidence and a complete second read', () => {
  const first = [...search('a'), ...read('b')];
  const longer = [...first, ...search('c'), ...read('d'),
    ...exchange('e', 'search', { query: 'printer' }, [{ ...hit, snippet: 'A new printer.' }])];
  const before = structuredClone(longer);
  const projected = leanMessages(longer, question);
  assert.deepEqual(projected.slice(0, first.length), leanMessages(first, question));
  assert.equal(JSON.parse(projected[1].content)[0].docid, '9');
  assert.match(projected[3].content, /Read this ID again/u);
  assert.deepEqual(JSON.parse(projected[5].content), [{ docid: '9', same_excerpt: true }]);
  assert.deepEqual(JSON.parse(projected[7].content), doc);
  assert.match(projected[9].content, /new printer/u);
  assert.deepEqual(before, longer);
});

test('a single burst of duplicates cannot trigger the local pivot and reading resets the streak', async () => {
  const d = leanDetector(question);
  async function batch(tool = 'search') {
    for (let i = 0; i < 3; ++i) d.record({ tool, documents: [{ id: '9' }], arguments: { query: 'writer' } });
    return d.flush({});
  }
  for (const t of ['search', 'search', 'get_document', 'search']) assert.equal((await batch(t)).reminder, null);
  assert.match((await batch()).reminder.message, /Glasgow/u);
  for (let i = 0; i < 3; ++i) await batch();
  assert.equal((await batch()).reminder, null);
});

test('only C projects excerpts in the real native agent loop without a checker', async () => {
  for (const mode of ['A', 'C']) {
    const requests = [];
    const result = await runHarnessTask({ mode, question, detectorOptions: { flashProfile: 'lean', initialPlan: true },
      model: 'mock', baseUrl: 'https://example.invalid', apiKey: 'mock',
      retrieval: { async search() { return [hit]; }, async getDocument() { return doc; } },
      async fetchImpl(_, options) {
        requests.push(JSON.parse(options.body));
        const call = { id: 'c1', type: 'function', function: { name: 'search', arguments: '{"query":"first edition"}' } };
        const message = requests.length === 1 ? { tool_calls: [call] } : { content: '1971 [9]' };
        return Response.json({ choices: [{ message, finish_reason: message.content ? 'stop' : 'tool_calls' }] });
      } });
    assert.equal(result.status, 'completed');
    assert.equal(requests.length, 2);
    const last = JSON.parse(requests[1].messages.at(-1).content)[0];
    assert.equal(last.snippet === snippet, mode === 'A');
    assert.match(last.snippet, /Glasgow/u);
    assert.deepEqual(result.events.find(event => event.type === 'tool').result, [hit]);
  }
});

test('balanced leaves more context at the top and references only already delivered complete bodies', () => {
  const hits = Array.from({ length: 5 }, (_, i) => ({ ...hit, docid: String(i + 1) }));
  const messages = [...exchange('s', 'search', { query: 'Glasgow' }, hits),
    ...read('a'), ...read('b'), ...read('c'),
    ...exchange('d', 'get_document', { doc_id: '9' }, { ...doc, text: 'changed body' })];
  const projected = leanMessages(messages, question, 'balanced');
  const shown = JSON.parse(projected[1].content);
  assert.ok(shown[1].snippet.length > shown[2].snippet.length);
  assert.deepEqual(shown.map(item => item.docid), hits.map(item => item.docid));
  assert.deepEqual(projected[5], messages[5]);
  assert.deepEqual(JSON.parse(projected[7].content), { docid: '9', same_body: true });
  assert.deepEqual(projected[9], messages[9]);
});

test('balanced redirects broad search once per task only after several decisions and a read resets the count', async () => {
  const d = leanDetector(question, 'balanced');
  let n = 0;
  async function step(tool = 'search') {
    for (let i = 0; i < 2; ++i) d.record({ tool, arguments: { query: 'writer' }, documents: [{ id: String(n++) }] });
    return d.flush({});
  }
  for (const t of ['search', 'search', 'get_document', 'search', 'search']) assert.equal((await step(t)).reminder, null);
  const redirect = await step();
  assert.equal(redirect.candidate.reason, 'search-without-read');
  assert.match(redirect.reminder.message, /independent clue/u);
  for (let i = 0; i < 5; ++i) assert.equal((await step()).reminder, null);
});
