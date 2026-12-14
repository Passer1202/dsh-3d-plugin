// Replay a real native loop. The only HTTP endpoint used is the pinned local BM25.
import { replayTrial } from './replay-trial.mjs';
import { readFile, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';
import { SYSTEM_PROMPT } from '../../src/runner.js';
import { readJson, readJsonLines, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';

const dir = fileURLToPath(new URL('../../artifacts/benchmark/iteration-v16/', import.meta.url));
const runs = join(dir, 'runs');
const plan = await readJson(join(dir, 'plan.json'));
const exists = async path => stat(path).then(()=>true, err=>{ if(err.code==='ENOENT') return false; throw err; });
assert.ok(!await exists(join(runs,'.runner-active')), 'Wait for all sampling to stop');
assert.equal(plan.systemPrompt, SYSTEM_PROMPT);
const {startedAt, ...actual} = await readJson(join(runs,'manifest.json'));
assert.deepEqual(actual, plan);
const trials = plan.schedule;
assert.equal((await readJson(join(runs,'complete.json'))).recorded, trials.length);
const ledger = await readJsonLines(join(runs, 'requests.jsonl'));
const receipts = new Map(ledger.filter(r=>r.responseIdSha256).map(r=>[r.responseIdSha256, r.bodySha256]));
const local = retrievalBridge(plan.config.retrieval.baseUrl);
await verifyRetrieval(local, plan.config);
const cache = new Map();
const retrieval = Object.fromEntries(['search','getDocument','getFocusedDocument'].map(name=>[name, (key,opts)=>{
  const index = JSON.stringify([name,key,opts?.question,opts?.query]);
  if (!cache.has(index)) cache.set(index, local[name](key,opts));
  return cache.get(index);
}]));

const replay = (...args) => replayTrial({ plan, retrieval, receipts }, ...args);
const results = {};
for (const trial of trials) {
  const {id,queryId,condition} = trial;
  const saved = await readJson(join(runs,'repeat-1',condition,queryId+'.json'));
  const [start,...events] = await readJsonLines(join(runs,'traces',id+'.jsonl'));
  assert.deepEqual(start.trial, trial);
  const full = await replay(saved,start,events,condition,'split-fast');
  const control = condition==='A' ? 'N' : 'initial';
  const ablation = await replay(saved,start,events,condition==='A'?'N':'C',condition==='A'?'split-fast':'balanced');
  results[id] = {full,control,ablation};
}
console.log(JSON.stringify({paidRequests:0, localLookups:cache.size, results}, null, 2));
