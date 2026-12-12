import assert from 'node:assert/strict';
import test from 'node:test';
import { entityQueries, leadQueries, LEAD_PROMPT } from '../src/search-leads.js';
import { createOpenAIProgressChecker } from '../src/checker.js';

test('lead queries keep distinct valid hypotheses in order and bound fanout', () => {
  const queries = ['   Title     name\n', 'TITLE-name', undefined, false, '9', 'xyz'.repeat(50),
    '城市 别名', 'new name', ...Array.from({ length: 20 }, (_, i) => 'title ' + i)];
  assert.deepEqual(leadQueries({ queries }, 3), ['Title name', '城市 别名', 'new name']);
  assert.equal(leadQueries({ queries }).length, 8);
  assert.deepEqual(leadQueries({ queries: 2 }), []);
  assert.deepEqual(leadQueries(null), []);
});

test('search derived facts and test each name in its domain without passing on unverified predictions', () => {
  const queries = entityQueries({ keys: ['original event', 'year source', 'discarded key'],
    inference: 'Unverified', names: ['A Person', '', 'a person', null, 'Another Person'], context: 'published' });
  assert.deepEqual(queries, ['original event', 'year source', 'A Person published', 'Another Person published']);
  assert.deepEqual(entityQueries({ names: [null, {}] }), []);
});

test('a separate query planning request sees only the question and reports its own usage', async () => {
  const input = { phase: 'search_leads', question: 'Where was the novel published?' };
  const check = createOpenAIProgressChecker({ model: 'mock', apiKey: 'mock', baseUrl: 'https://example.invalid',
    fetchImpl: async (_, request) => {
      const body = JSON.parse(request.body);
      assert.deepEqual(body.messages, [{ role: 'system', content: LEAD_PROMPT }, { role: 'user', content: JSON.stringify(input) }]);
      return Response.json({ usage: { prompt_tokens: 40, completion_tokens: 12, prompt_cache_hit_tokens: 20 },
        choices: [{ finish_reason: 'stop', message: { content: '{"queries":["author biography"]}' } }] });
    } });
  const plan = await check(input);
  assert.deepEqual(leadQueries(plan), ['author biography']);
  assert.equal(plan.usage.outputTokens, 12);
});
