// Rebuild all paid request bodies through the native plugin and the frozen
// local BM25 index. No network path to the model, no labels, no votes.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { SYSTEM_PROMPT } from '../../src/runner.js';
import { replayTrial } from '../flash1214/replay-trial.mjs';
import { openEconomyJournal } from '../../evaluation/economy.mjs';
import { verifyDispatches, interruptedReserve } from '../../evaluation/flash-transport.mjs';
import { verifyPublishedBatch } from '../../evaluation/run-pairs.mjs';
import { questionMap, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const dir=join(root,'artifacts/benchmark/iteration-v20'),runs=join(dir,'runs');
const prior=join(root,'artifacts/benchmark/iteration-v18/stages/confirmation');
const sha=x=>createHash('sha256').update(x).digest('hex');
const data=(...p)=>readFileSync(join(...p));
const json=(...p)=>JSON.parse(data(...p));
const lines=(...p)=>data(...p).toString().split('\n').filter(Boolean).map(x=>JSON.parse(x));
const hash=(...p)=>sha(data(...p));
const plan=json(dir,'plan.json');
const folderHash=()=>{
  const files=readdirSync(runs,{recursive:true,withFileTypes:true})
    .filter(d=>d.isFile()).map(d=>join(d.parentPath,d.name).slice(runs.length+1)).sort();
  return sha(files.map(f=>f+'\t'+hash(runs,f)+'\n').join(''));
};

async function main(){
  assert.equal(process.argv.length,2);
  const f=json(runs,'finished.json');
  assert.ok(f.closed && f.done===120 && f.planSha256===hash(dir,'plan.json') &&
    json(runs,'manifest.json').planSha256===f.planSha256 && !existsSync(join(runs,'replayed.jsonl')));
  assert.ok(plan.nodeVersion===process.version && plan.config.detector.flashProfile==='guided-v2' &&
    plan.driverSha256===hash(root,plan.driver) && plan.systemPrompt===SYSTEM_PROMPT && plan.ids.length===120);
  for(const [name,digest] of Object.entries(plan.sourceHashes))assert.equal(digest,hash(root,name));
  assert.equal(plan.questionSha256,hash(prior,'questions.jsonl'));
  const questions=questionMap(lines(prior,'questions.jsonl'));
  assert.deepEqual([...questions.keys()],plan.ids);
  const state=folderHash();
  const witness=hash(dir,'send-witness.txt');
  const journal=await openEconomyJournal(runs,true,false);
  verifyDispatches(journal.starts,journal.prior,plan.fingerprint);
  const extra=interruptedReserve(journal.interruptions,journal.prior);
  const known=journal.prior.reduce((n,x)=>n+x.estimatedCny,0);
  assert.ok(journal.starts.length===f.attempts && Math.abs(f.estimatedCny-known-extra)<1e-7 &&
    f.estimatedCny<=plan.budget.hardCny);
  await verifyPublishedBatch(runs,plan);
  const local=retrievalBridge(plan.config.retrieval.baseUrl);
  await verifyRetrieval(local,plan.config);
  const tasks=plan.schedule;
  assert.deepEqual(tasks.map(t=>t.queryId),plan.ids);
  const proof=new Array(tasks.length);
  let index=0, done=0;
  async function verify(t) {
    const q=t.queryId;
    const result='repeat-1/C/'+q+'.json', trace='traces/'+t.id+'.jsonl';
    const dirs=readdirSync(join(runs,'attempts',t.id));
    assert.ok(dirs.length===1 && t.id===q+'-C-1');
    const scope=t.id+'/'+dirs[0];
    for (const path of [result,trace])assert.equal(hash(runs,path),hash(runs,'attempts',scope,path));
    const saved=json(runs,result);
    const [start,...events]=lines(runs,trace);
    assert.deepEqual(start.trial,t);
    assert.ok(start.type==='start' && start.question===questions.get(q));
    const receipts=new Map(journal.prior.filter(r=>r.attempt===scope && r.responseIdSha256)
      .map(r=>[r.responseIdSha256,r.bodySha256]));
    assert.deepEqual([...receipts.keys()],saved.usage.map(e=>sha(e.responseId)));
    const cache=new Map();
    const retrieval=Object.fromEntries(['search','getDocument'].map(name=>[name,(arg,opts)=>{
      const key=JSON.stringify([name,arg]);
      if(!cache.has(key))cache.set(key,local[name](arg,opts));
      return cache.get(key);
    }]));
    const run=await replayTrial({plan,retrieval,receipts},saved,{question:questions.get(q)},events,'C','guided-v2');
    assert.ok(run.matched===receipts.size && run.firstMismatch===null);
    return {queryId:q,matched:run.matched,resultSha256:hash(runs,result),traceSha256:hash(runs,trace)};
  }
  async function worker(){
    while(index<tasks.length) {
      const n=index++;
      try { proof[n]=await verify(tasks[n]); }
      catch(e) {
        console.error('Verify failed at position',n+1,e.name,e.code??'',e.stack?.match(/(?:replay-trial|reproduce)\.mjs:\d+/)?.[0]);
        throw e;
      }
      if(!(++done%20)) console.log('Rebuilt',done,'of',tasks.length);
    }
  }
  await Promise.all(Array.from({length:3},worker));
  const matched=proof.reduce((n,x)=>n+x.matched,0);
  assert.equal(matched,journal.prior.filter(row=>!row.rejected).length);
  assert.ok(state===folderHash() && witness===hash(dir,'send-witness.txt'));
  const record={planSha256:f.planSha256,snapshotSha256:state,ledgerSha256:hash(runs,'requests.jsonl'),
    witnessSha256:witness,matched,providerRequests:0,source:'Local BM25 and original native guided-v2, fixed responses',proof};
  const output=join(dir,'replay.json');
  if(existsSync(output))assert.deepEqual(record,json(output));
  else writeFileSync(output,JSON.stringify(record,null,2)+'\n',{mode:0o600,flag:'wx',flush:true});
  console.log('Verified',done,'trajectories and',matched,'requests. No model calls.');
}
main().catch(e=>{console.error('Reproduction halted',e.name,e.stack?.match(/reproduce\.mjs:\d+/)?.[0]);process.exitCode=1;});
