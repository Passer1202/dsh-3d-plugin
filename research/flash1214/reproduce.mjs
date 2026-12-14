// Verify the observed decision inputs, not stochastic reproducibility of the LLM.
// Uses only closed runs, question-only input, the local searcher and saved replies.
// No label store, reviewer output, model endpoint, answer index or API key.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { replayTrial } from './replay-trial.mjs';
import { SYSTEM_PROMPT } from '../../src/runner.js';
import { questionMap, readJson, readJsonLines, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';

const sha=data=>createHash('sha256').update(data).digest('hex');
const base=fileURLToPath(new URL('../../',import.meta.url));
const stage=process.argv[2];
assert.match(stage,/^(dev[1-4]|validation|confirmation)$/);
const folder=join(base,'artifacts/benchmark/iteration-v17/stages',stage);
const runs=join(folder,'runs');
const plan=await readJson(join(folder,'plan.json'));
const exists=async path=>stat(path).then(()=>true,e=>{if (e.code==='ENOENT')return false;throw e;});
assert.ok(!await exists(join(runs,'.runner-active')));
assert.equal((await readJson(join(runs,'complete.json'))).recorded,plan.schedule.length);
assert.equal(plan.systemPrompt,SYSTEM_PROMPT);
const {startedAt,...manifest}=await readJson(join(runs,'manifest.json'));
assert.deepEqual(manifest,plan);
assert.equal(sha(await readFile(join(folder,'questions.jsonl'))),plan.questionSha256);
const questions=questionMap(await readJsonLines(join(folder,'questions.jsonl')));
const ledger=await readJsonLines(join(runs,'requests.jsonl'));
const receipts=new Map(ledger.filter(e=>e.responseIdSha256).map(e=>[e.responseIdSha256,e.bodySha256]));
const local=retrievalBridge(plan.config.retrieval.baseUrl);
await verifyRetrieval(local,plan.config);
const summary={stage,planSha256:sha(await readFile(join(folder,'plan.json'))),
  ledgerSha256:sha(await readFile(join(runs,'requests.jsonl'))),providerRequests:0,trialCount:0,
  matchedRequests:0,withoutReminderIdentical:0,withoutReminderDiverged:0,firstChangeByTrial:{}};
for(const t of plan.schedule){
  const saved=await readJson(join(runs,'repeat-1',t.condition,t.queryId+'.json'));
  const [start,...events]=await readJsonLines(join(runs,'traces',t.id+'.jsonl'));
  assert.deepEqual(start.trial,t);
  // The question passed into the replay comes from the question-only file.
  const user={question:questions.get(t.queryId)};
  assert.ok(user.question===start.question);
  const cache=new Map();
  const retrieval=Object.fromEntries(['search','getDocument','getFocusedDocument'].map(name=>[name,(key,opts)=>{
    const index=JSON.stringify([name,key,opts?.question,opts?.query]);
    if(!cache.has(index))cache.set(index,local[name](key,opts));
    return cache.get(index);
  }]));
  const run=mode=>replayTrial({plan,retrieval,receipts},saved,user,events,mode,plan.config.detector.flashProfile);
  try {
    const full=await run(t.condition);
    summary.matchedRequests+=full.matched;
    summary.trialCount++;
    if(t.condition==='A'){
      const n=await run('N');
      if(n.firstMismatch===null)summary.withoutReminderIdentical++;
      else {
        summary.withoutReminderDiverged++;
        summary.firstChangeByTrial[t.id]=n.firstMismatch;
      }
    }
  } catch {
    throw new Error('Local reproduction failed for trial '+t.id);
  }
  if(!(summary.trialCount%16))console.error('Verified '+summary.trialCount+' trials');
}
console.log(JSON.stringify(summary,null,2));
