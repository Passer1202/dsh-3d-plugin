// Post-hoc ablation: with getFocusedDocument unavailable, split-focus uses the
// split route. Reuse a later answer only if its full input prefix is identical.
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import assert from 'node:assert/strict';
import { readPass } from '../../../evaluation/reuse-first-pass.mjs';
import { needsRecovery, previewBoundary } from '../../../src/recovery.js';
import { fileURLToPath } from 'node:url';
const root = p => fileURLToPath(new URL(p,import.meta.url));
const json = async p => JSON.parse(await readFile(root(p)));
const plan = await json('split/protocol.json');
const focused = await json('split-focus/protocol.json');
const profile = process.argv[2] ?? 'split-plus';
assert.ok(['split-plus','split-fast'].includes(profile));
const plus = await json(profile+'/protocol.json');
assert.deepEqual(plus.baseline,plan.baseline);
assert.deepEqual(focused.firstPass,plan.firstPass);
const selected = {};
for (const id of plan.cohorts.development) {
  const pass = await readPass(root('split/runs'),id,'split',plan.maxSteps);
  const retry = profile==='split-fast' ? previewBoundary(pass.completed.events,plan.maxSteps)!==null :
    needsRecovery(profile,pass.completed,plan.maxSteps);
  let pick = 'split';
  if (retry) {
    const prior = await readPass(root('split-focus/runs'),id,profile,plan.maxSteps);
    assert.deepEqual(prior.signature,plus.firstPass[id+'-C-1']);
    const archive = await readPass(root('split-focus/runs'),id);
    assert.deepEqual(pass.completed,archive.completed);
    assert.equal(pass.question,prior.question);
    assert.ok(prior.signature.retry);
    pick = profile;
  }
  const source = await readPass(root(pick+'/runs'),id);
  assert.ok(!source.completed.events.some(e=>e.source==='focused'));
  selected[id] = {pick,traceSha256:source.signature.traceSha256};
}
const readAnalyses = async pick => {
  const raw = await readFile(root(pick+'/analysis.json'));
  const diag = await json(pick+'/diagnostics.json');
  assert.equal(createHash('sha256').update(raw).digest('hex'),diag.analysisSha256);
  return {data:JSON.parse(raw),diag};
};
const split = await readAnalyses('split'), extended = await readAnalyses(profile);
const questions = {};
let cost=0, correct=0, tools=0, steps=0, more=0, fewer=0;
for (const [id,selection] of Object.entries(selected)) {
  const {data,diag} = selection.pick==='split' ? split : extended;
  assert.equal(diag.questions[id].candidate.traceSha256,selection.traceSha256);
  const {candidate:r,official} = data.questions[id];
  assert.deepEqual(official,split.data.questions[id].official);
  assert.deepEqual(official,extended.data.questions[id].official);
  questions[id] = {...selection, correct:r.correct, steps:r.steps, cny:r.estimatedWeekendCny};
  cost += r.estimatedWeekendCny;
  steps += r.steps;
  tools += r.read + r.search;
  correct += Number(r.correct);
  if (r.correct && !official.correct) more++;
  if (official.correct && !r.correct) fewer++;
}
const baseline = split.data.results.official.usage.observedWeekendCny;
console.log(JSON.stringify({postHoc:true,additionalCalls:0,questions, correct, more, fewer, steps, tools,
  costCny:Number(cost.toFixed(8)),relativeSaving:1-cost/baseline},null,2));
