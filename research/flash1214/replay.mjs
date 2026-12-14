// Replay a real native loop. The only HTTP endpoint used is the pinned local BM25.
import { createHash } from 'node:crypto';
import { readFile, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';
import { runHarnessTask, SYSTEM_PROMPT } from '../../src/runner.js';
import { readJson, readJsonLines, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';

const sha = data => createHash('sha256').update(data).digest('hex');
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

function reply(content, usage) {
  const text = content.filter(b=>b.type==='text').map(b=>b.text).join('');
  const calls = content.filter(b=>b.type==='tool-call').map(b=>({
    id:b.id, type:'function', function:{name:b.name,arguments:b.arguments}
  }));
  const message = {role:'assistant', content:text||null, ...(calls.length && {tool_calls:calls})};
  return Response.json({model:usage.model, id:usage.responseId, system_fingerprint:usage.systemFingerprint,
    usage:usage.raw, choices:[{message,finish_reason:calls.length?'tool_calls':'stop'}]});
}

async function replay(saved, start, events, mode, profile) {
  const replies = saved.session_log.filter(e=>e.type==='assistant/message');
  assert.equal(saved.steps, replies.length);
  const initial = profile === 'balanced';
  const stop = initial ? events.findIndex(e=>e.type==='recovery_start') : -1;
  const expected = stop < 0 ? events : events.slice(0,stop);
  const length = stop < 0 ? saved.steps : events[stop].previousSteps;
  const emitted = [];
  let calls = 0, mismatch = null;
  const result = await runHarnessTask({
    ...plan.config.agent, mode, question:start.question, retrieval,
    baseUrl:'https://replay.invalid', apiKey:'local-replay',
    detectorOptions:{...plan.config.detector,flashProfile:profile}, onEvent:e=>emitted.push(e),
    async fetchImpl(endpoint, request) {
      assert.equal(endpoint.hostname, 'replay.invalid');
      const usage = saved.usage[calls];
      if (!usage || calls>=length || receipts.get(sha(usage.responseId)) !== sha(request.body)) {
        mismatch = calls + 1;
        throw new Error('Replay stopped before a different request');
      }
      return reply(replies[calls++].data.message.content,usage);
    }
  }).catch(error=>{ if (mode==='N' && mismatch) return null; throw error; });
  if (mode==='N' && mismatch) return {matched:calls, firstMismatch:mismatch};
  assert.ok(!mismatch && calls===length && result.steps===length, 'Request mismatch: '+saved.trial_id+' at '+(calls+1));
  assert.equal(result.status, stop < 0 ? saved.status : 'completed');
  const end = replies[length-1].data.message.content;
  if (result.status==='completed') {
    assert.equal(result.answer,end.filter(b=>b.type==='text').map(b=>b.text).join(''));
    if (stop < 0) assert.equal(result.answer,saved.result[0].output);
  }
  assert.equal(emitted.length,expected.length);
  for (const [i,{timeMs,...e}] of expected.entries()) {
    assert.deepEqual(JSON.parse(JSON.stringify(emitted[i])), e, 'Logged event mismatch '+saved.trial_id+' '+i);
  }
  return {matched:calls,firstMismatch:null};
}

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
