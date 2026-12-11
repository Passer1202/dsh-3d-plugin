import assert from 'node:assert/strict';
import { mkdir, mkdtemp, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { CONDITIONS, readJson, recordTrial } from '../evaluation/run.mjs';
import { createOpenAIProgressChecker } from '../src/checker.js';
import { runHarnessTask } from '../src/runner.js';
import { cases, fixturePivotQuery, fixtureVerdict } from './fixture-cases.js';

const expectedNotices = {
  'exact-repeat': [3, 2, 2],
  'paraphrased-search': [0, 1, 1],
  'summary-to-full-text': [0, 1, 0],
};
const usage = { prompt_tokens: 100, completion_tokens: 10, prompt_tokens_details: { cached_tokens: 4 } };
const answer = '2014 [bio-7]';

function scriptedProvider(item) {
  const remaining = item.batches.flat();
  const readResult = (tool, field, argument) => {
    const index = remaining.findIndex(call => call.tool === tool && call.arguments[field] === argument);
    assert.notEqual(index, -1, `Unexpected call to ${tool}`);
    return remaining.splice(index, 1)[0].documents;
  };
  const retrieval = {
    search: async query => query === fixturePivotQuery
      ? [{ docid: 'release-5', snippet: 'Lea Park released her first feature, Glass Island, in 2014.' }]
      : readResult('search', 'query', query).map(doc => ({ docid: doc.id, snippet: doc.text })),
    getDocument: async id => {
      const [doc] = readResult('get_document', 'doc_id', id);
      return { docid: doc.id, text: doc.text };
    },
  };
  let step = 0;
  const fetchImpl = async (_url, request) => {
    const payload = JSON.parse(request.body);
    assert.deepEqual(payload.tools.map(tool => tool.function.name).sort(), ['get_document', 'search']);
    const batch = item.batches[step++];
    const message = batch ? {
      tool_calls: batch.map((call, index) => ({
        id: `call_${step}_${index}`,
        type: 'function',
        function: { name: call.tool, arguments: JSON.stringify(call.arguments) },
      })),
    } : { content: answer };
    return Response.json({ id: `reply_${step}`, model: 'scripted-main', usage,
      choices: [{ finish_reason: batch ? 'tool_calls' : 'stop', message }] });
  };
  const checkProgress = createOpenAIProgressChecker({
    baseUrl: 'https://checker.invalid', apiKey: 'synthetic', model: 'scripted-checker',
    fetchImpl: async (_url, request) => {
      const input = JSON.parse(JSON.parse(request.body).messages[1].content);
      const content = JSON.stringify(fixtureVerdict(item.expectedProgress, input));
      return Response.json({ model: 'scripted-checker', usage,
        choices: [{ finish_reason: 'stop', message: { content } }] });
    },
  });
  return {
    remaining,
    options: { retrieval, fetchImpl, checkProgress, baseUrl: 'https://agent.invalid', apiKey: 'synthetic', model: 'scripted-main' },
  };
}

const root = 'artifacts/offline';
await mkdir(root, { recursive: true });
const output = await mkdtemp(join(root, 'native-matrix-'));
const benchmarkConfig = await readJson(new URL('../evaluation/config.json', import.meta.url));
const config = { ...benchmarkConfig, agent: { model: 'scripted-main' } };
const observations = [];
for (const [index, item] of cases.entries()) {
  if (!Object.hasOwn(expectedNotices, item.id)) continue;
  for (const [modeIndex, mode] of CONDITIONS.entries()) {
    const id = String(index + 1);
    const trial = { id: `${id}-${mode}-1`, queryId: id, condition: mode, repeat: 1 };
    const { options, remaining } = scriptedProvider(item);
    const status = await recordTrial({ trial, config, question: item.question,
      run: runHarnessTask, output, provider: options });
    const run = await readJson(join(output, 'repeat-1', mode, `${id}.json`));
    assert.equal(status, 'completed', `${item.id}/${mode}: ${run.error}`);
    assert.equal(run.result[0].output, answer);
    assert.equal(remaining.length, 0);
    assert.equal(run.reminders.length, expectedNotices[item.id][modeIndex]);
    const row = {
      fixture: item.id, mode, status, calls: run.tool_call_counts, reminders: run.reminders.length,
      agentUsageEvents: run.usage.filter(event => event.role === 'agent').length,
      checkerUsageEvents: run.usage.filter(event => event.role === 'checker').length,
    };
    observations.push(row);
    console.log(JSON.stringify(row));
  }
}
await writeFile(join(output, 'smoke.json'), `${JSON.stringify({ kind: 'synthetic-native-dsh-integration', observations }, null, 2)}\n`);
console.log(output);
