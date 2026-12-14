// Run the native DSH adapter with the locked settings and synthetic replies.
// These controls check that an upstream notice actually reaches the model.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runHarnessTask } from '../src/runner.js';
import { loadPublishedGuard } from '../scripts/reproduce-upstream.js';

const file = new URL('../artifacts/benchmark/iteration-v18/stages/confirmation/plan.json', import.meta.url);
const { config } = JSON.parse(readFileSync(file, 'utf8'));

test('installed official source matches the pinned upstream SHA-256', async () => {
  await loadPublishedGuard();
});

async function run(mode, steps) {
  const requests = [];
  const result = await runHarnessTask({
    ...config.agent, detectorOptions: config.detector, mode,
    question: 'Find the year of this synthetic exhibit.',
    baseUrl: 'https://offline.invalid', apiKey: 'synthetic',
    retrieval: {
      search: async () => [{ docid: 'd', snippet: 'museum', score: 1 }],
      getDocument: async () => ({ docid: 'd', text: 'synthetic' }),
    },
    async fetchImpl(url, options) {
      assert.equal(url.hostname, 'offline.invalid');
      const i = requests.length;
      requests.push(JSON.parse(options.body));
      assert.ok(i <= steps.length);
      const tool_calls = steps[i]?.map(([name, args], j) => ({
        type: 'function', id: 'c'+i+'x'+j, function: { name, arguments: JSON.stringify(args) },
      }));
      const message = tool_calls ? { tool_calls } : { content: '2020' };
      return Response.json({
        id: 'synthetic-'+i, model: 'deepseek-flash',
        choices: [{ message, finish_reason: tool_calls ? 'tool_calls' : 'stop' }],
        usage: { prompt_tokens: 10, completion_tokens: 3, prompt_tokens_details: { cached_tokens: 0 } },
      });
    },
  });
  assert.equal(result.status, 'completed');
  const reminders = result.events.filter(e => e.type === 'reminder');
  assert.ok(reminders.every(e => e.source === 'repeat-tool-reminder'));
  const positions = reminders.map(r => requests.findIndex(x => x.messages.some(m => m.content === r.message)));
  return { requests, positions };
}

const search = ['search', { query: 'museum' }];
const read = ['get_document', { doc_id: 'd' }];
for (const [name, steps, after] of [
  ['eight identical searches', Array(8).fill([search]), [3,5,8]],
  ['eight identical reads', Array(8).fill([read]), [3,5,8]],
  ['same results after rewording', Array.from({length: 8}, (_,i) => [['search',{query:'museum '+i}]]), []],
  ['intervening read resets search count', [[search],[search],[read],[search],[search]], []],
  ['three identical calls in a single batch', [[search,search,search]], [1]],
]) {
  test('official native DSH control: '+name, async () => {
    const a = await run('A', steps);
    const n = await run('N', steps);
    assert.deepEqual(n.positions, []);
    assert.deepEqual(a.positions, after);
    const shared = after[0] ?? a.requests.length;
    assert.deepEqual(a.requests.slice(0, shared), n.requests.slice(0, shared));
    if (after.length) assert.notDeepEqual(a.requests[shared], n.requests[shared]);
  });
}
