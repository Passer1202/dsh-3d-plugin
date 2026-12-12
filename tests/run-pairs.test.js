import assert from 'node:assert/strict';
import { link, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { pairedSchedule, runPairedTrial, verifyPublishedBatch } from '../evaluation/run-pairs.mjs';

const config = { agent: { maxSteps: 100 } };
const [[trial]] = pairedSchedule(['77']);
const resultName = 'repeat-1/A/77.json';
const traceName = 'traces/77-A-1.jsonl';

async function saveAttempt(directory, status) {
  const result = join(directory, resultName);
  const trace = join(directory, traceName);
  await Promise.all([mkdir(dirname(result), { recursive: true }), mkdir(dirname(trace), { recursive: true })]);
  await writeFile(trace, '{"type":"start"}\n');
  await writeFile(result, JSON.stringify({
    trial_id: trial.id, query_id: trial.queryId, condition: trial.condition, repeat: trial.repeat,
    status, steps: 4, usage: [],
    result: status === 'completed' ? [{ type: 'output_text', output: 'Example answer' }] : [],
  }));
}

test('paired schedule balances which condition runs first', () => {
  const pairs = pairedSchedule(['1', '2', '3', '4']);
  assert.deepEqual(pairs.map(pair => pair.map(({ condition }) => condition)), [
    ['A', 'C'], ['C', 'A'], ['A', 'C'], ['C', 'A'],
  ]);
  assert.equal(new Set(pairs.flat().map(item => item.id)).size, 8);
});

test('resume retains failed attempts and only publishes a valid completed trial', async t => {
  const output = await mkdtemp(join(tmpdir(), 'dsh-paired-'));
  t.after(() => rm(output, { recursive: true, force: true }));
  const options = { trial, output, config };
  await assert.rejects(runPairedTrial({ ...options, record: directory => saveAttempt(directory, 'failed') }), /Attempt retained/u);
  await assert.rejects(readFile(join(output, resultName)), { code: 'ENOENT' });
  const completed = await runPairedTrial({ ...options, record: directory => saveAttempt(directory, 'completed') });
  assert.equal(completed.saved.status, 'completed');
  assert.equal(completed.reused, false);
  const retained = await runPairedTrial({ ...options, record: () => assert.fail('Completed attempt was replayed') });
  assert.equal(retained.reused, true);
  assert.equal((await readdir(join(output, 'attempts', trial.id))).length, 2);
});

test('resume publishes an already valid attempt interrupted between trace and result publication', async t => {
  const output = await mkdtemp(join(tmpdir(), 'dsh-paired-'));
  t.after(() => rm(output, { recursive: true, force: true }));
  const directory = join(output, 'attempts', trial.id, 'attempt-orphan');
  await saveAttempt(directory, 'budget_exhausted');
  await mkdir(join(output, 'traces'));
  await link(join(directory, traceName), join(output, traceName));
  const completed = await runPairedTrial({ trial, output, config, record: () => assert.fail('Valid attempt was replayed') });
  assert.equal(completed.reused, true);
  assert.equal(JSON.parse(await readFile(join(output, resultName), 'utf8')).status, 'budget_exhausted');
});

test('resuming a completed batch rechecks published records and traces', async t => {
  const output = await mkdtemp(join(tmpdir(), 'dsh-paired-'));
  t.after(() => rm(output, { recursive: true, force: true }));
  const verify = () => verifyPublishedBatch(output, { config, schedule: [trial] });
  await assert.rejects(verify(), /Invalid published record/u);
  await saveAttempt(output, 'completed');
  await verify();
  await writeFile(join(output, traceName), '');
  await assert.rejects(verify(), /Invalid complete record/u);
  await saveAttempt(output, 'timeout');
  await assert.rejects(verify(), /Invalid published record/u);
});
