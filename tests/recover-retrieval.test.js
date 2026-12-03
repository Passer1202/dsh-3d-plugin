import assert from 'node:assert/strict';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';

import { recoverRetrieval } from '../evaluation/recover_retrieval.mjs';
import { BM25_UNAVAILABLE, makeSchedule } from '../evaluation/run.mjs';

const resultPath = trial => join(`repeat-${trial.repeat}`, trial.condition, `${trial.queryId}.json`);
const tracePath = trial => join('traces', `${trial.id}.jsonl`);
const missing = path => assert.rejects(readFile(path), { code: 'ENOENT' });

async function makeFixture(t, transportTool = 'search', transportMessage = 'fetch failed') {
  const root = await mkdtemp(join(tmpdir(), 'retrieval-recovery-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const source = join(root, 'original');
  const destination = join(root, 'recovered');
  const planOutput = join(root, 'plan.json');
  const split = { formal: ['101', '202'] };
  const schedule = makeSchedule(split, 'formal');
  const manifest = { stage: 'formal', split, schedule };
  const inputs = new Map([['manifest.json', `${JSON.stringify(manifest)}\n`]]);

  for (const trial of schedule) {
    const event = { type: 'tool', tool: 'search', error: false };
    if (trial.id === '101-B-2') {
      Object.assign(event, { tool: transportTool, error: true, failure: { message: transportMessage } });
    } else if (trial.id === '101-A-1') {
      Object.assign(event, {
        tool: 'get_document', error: true, failure: { message: 'BM25 request failed with HTTP 404' },
      });
    } else if (trial.id === '202-C-2') {
      event.failure = { message: 'fetch failed' };
    }
    const record = {
      trial_id: trial.id,
      query_id: trial.queryId,
      condition: trial.condition,
      repeat: trial.repeat,
      status: 'completed',
      tool_call_counts: { search: Number(event.tool === 'search'), get_document: Number(event.tool === 'get_document') },
      metadata: { trace: `traces/${trial.id}.jsonl` },
    };
    inputs.set(resultPath(trial), `${JSON.stringify(record)}\n`);
    inputs.set(tracePath(trial), `${[{ type: 'start', trial }, event].map(item => JSON.stringify(item)).join('\n')}\n`);
  }
  for (const [path, content] of inputs) {
    const input = join(source, path);
    await mkdir(dirname(input), { recursive: true });
    await writeFile(input, content);
  }
  return { args: { source, destination, planOutput }, inputs, manifest };
}

async function omitInput(fixture, path) {
  await rm(join(fixture.args.source, path));
  fixture.inputs.delete(path);
}

test('retrieval transport failures withhold only the corresponding A/B/C question and repeat', async (t) => {
  for (const [name, tool, message, traceOnly] of [
    ['legacy search result', 'search', 'fetch failed', false],
    ['get_document trace-only outage', 'get_document', BM25_UNAVAILABLE, true],
  ]) {
    await t.test(name, async (subtest) => {
      const fixture = await makeFixture(subtest, tool, message);
      const { args, inputs, manifest } = fixture;
      const affected = manifest.schedule.filter(trial => trial.queryId === '101' && trial.repeat === 2);
      const outage = affected.find(trial => trial.condition === 'B');
      if (traceOnly) await omitInput(fixture, resultPath(outage));
      const plan = await recoverRetrieval(args);
      assert.equal(plan.plannedTrials, 12);
      assert.equal(plan.transportErrors, 1);
      assert.equal(plan.directlyAffectedTrials, 1);
      assert.equal(plan.retainedTrials, 9);
      assert.equal(plan.withheldTrials, 3);
      assert.deepEqual(plan.affectedBlocks, [{
        queryId: '101', repeat: 2,
        trials: affected.map(({ id }) => ({ id, transportErrors: Number(id === '101-B-2') })),
      }]);
      assert.deepEqual(JSON.parse(await readFile(args.planOutput, 'utf8')), plan);

      const withheld = new Set(affected.flatMap(trial => [resultPath(trial), tracePath(trial)]));
      for (const [path, content] of inputs) {
        assert.equal(await readFile(join(args.source, path), 'utf8'), content);
        if (withheld.has(path)) await missing(join(args.destination, path));
        else assert.equal(await readFile(join(args.destination, path), 'utf8'), content);
      }
      if (traceOnly) {
        await missing(join(args.source, resultPath(outage)));
        await missing(join(args.destination, resultPath(outage)));
      }
    });
  }
});

test('recovery retains an unaffected partial trace and leaves never-started trials absent', async (t) => {
  const fixture = await makeFixture(t);
  const { args, inputs, manifest } = fixture;
  const partial = manifest.schedule.find(trial => trial.id === '101-A-1');
  const neverStarted = manifest.schedule.find(trial => trial.id === '202-C-2');
  await omitInput(fixture, resultPath(partial));
  await omitInput(fixture, resultPath(neverStarted));
  await omitInput(fixture, tracePath(neverStarted));
  const partialTrace = `${inputs.get(tracePath(partial))}{"type":"tool","failure":`;
  await writeFile(join(args.source, tracePath(partial)), partialTrace);

  const plan = await recoverRetrieval(args);
  assert.equal(plan.withheldTrials, 3);
  for (const directory of [args.source, args.destination]) {
    assert.equal(await readFile(join(directory, tracePath(partial)), 'utf8'), partialTrace);
    await missing(join(directory, resultPath(partial)));
    await missing(join(directory, resultPath(neverStarted)));
    await missing(join(directory, tracePath(neverStarted)));
  }
});

test('recovery rejects missing planned inputs and mismatches before creating outputs', async (t) => {
  await t.test('trial record without its trace', async (subtest) => {
    const { args, manifest } = await makeFixture(subtest);
    await rm(join(args.source, tracePath(manifest.schedule[0])));
    await assert.rejects(recoverRetrieval(args), /trace/iu);
    await missing(join(args.destination, 'manifest.json'));
    await missing(args.planOutput);
  });

  await t.test('mismatched trace identity', async (subtest) => {
    const { args, manifest } = await makeFixture(subtest);
    const [first, second] = manifest.schedule;
    const path = join(args.source, tracePath(first));
    const events = (await readFile(path, 'utf8')).trimEnd().split('\n').map(line => JSON.parse(line));
    events[0].trial = second;
    await writeFile(path, `${events.map(event => JSON.stringify(event)).join('\n')}\n`);
    await assert.rejects(recoverRetrieval(args), /Trace does not match the schedule/u);
    await missing(join(args.destination, 'manifest.json'));
    await missing(args.planOutput);
  });

  await t.test('manifest missing a planned trial', async (subtest) => {
    const { args, manifest } = await makeFixture(subtest);
    manifest.schedule.pop();
    await writeFile(join(args.source, 'manifest.json'), JSON.stringify(manifest));
    await assert.rejects(recoverRetrieval(args), /Source manifest does not match/u);
    await missing(join(args.destination, 'manifest.json'));
    await missing(args.planOutput);
  });
});

test('recovery refuses to overwrite a destination or an existing plan', async (t) => {
  await t.test('existing destination', async (subtest) => {
    const { args } = await makeFixture(subtest);
    const existing = join(args.destination, 'manifest.json');
    await mkdir(args.destination);
    await writeFile(existing, 'existing destination');
    await assert.rejects(recoverRetrieval(args), { code: 'EEXIST' });
    assert.equal(await readFile(existing, 'utf8'), 'existing destination');
    await missing(args.planOutput);
  });

  await t.test('existing plan', async (subtest) => {
    const { args } = await makeFixture(subtest);
    await writeFile(args.planOutput, 'existing plan');
    await assert.rejects(recoverRetrieval(args), { code: 'EEXIST' });
    assert.equal(await readFile(args.planOutput, 'utf8'), 'existing plan');
    await missing(join(args.destination, 'manifest.json'));
  });
});
