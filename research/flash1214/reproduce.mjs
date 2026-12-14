// Verify the observed decision inputs, not stochastic reproducibility of the LLM.
// Uses only closed runs, question-only input, the local searcher and saved replies.
// No label store, reviewer output, model endpoint, answer index or API key.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile, readdir, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { replayTrial } from './replay-trial.mjs';
import { SYSTEM_PROMPT } from '../../src/runner.js';
import { questionMap, readJson, readJsonLines, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';

const sha=data=>createHash('sha256').update(data).digest('hex');
const base=fileURLToPath(new URL('../../',import.meta.url));
const stage=process.argv[2];
const economy=process.argv[3]==='--economy';
assert.equal(process.argv.length,economy?4:3);
assert.match(stage,economy?/^(screen[12]|confirmation)$/:/^(dev[1-4]|validation|confirmation)$/);
const folder=join(base,'artifacts/benchmark',economy?'iteration-v18':'iteration-v17','stages',stage);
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
const priorByQuery=new Map(),prefixes=[];
const closure=economy?await readJson(join(folder,'closure.json')):null;
if (economy) {
  const protocol=await readJson(join(folder,'protocol.json'));
  assert.equal(closure.ledgerSha256,sha(await readFile(join(runs,'requests.jsonl'))));
  assert.equal(closure.planSha256,sha(await readFile(join(folder,'plan.json'))));
  assert.equal(plan.confirmationProtocolSha256,sha(await readFile(join(folder,'protocol.json'))));
  assert.equal(protocol.studyPhase,stage);
  const prior=new Map();
  if (stage==='confirmation') {
    assert.equal(protocol.archive,null);
    assert.equal(closure.reused.length,0);
    assert.ok(!await exists(join(runs,'replayed.jsonl')));
  } else {
    const file=join(runs,'replayed.jsonl');
    const data=await readFile(file);
    assert.equal(data.length?sha(data):null,closure.reusedLogSha256);
    if (data.length) prefixes.push(...await readJsonLines(file));
    for (const [q,src] of Object.entries(protocol.archive)) {
      assert.ok(questions.has(q));
      assert.match(src.stage,/^dev[1-3]$/);
      const path=join(base,'artifacts/benchmark/iteration-v17/stages',src.stage,'runs/requests.jsonl');
      if (!prior.has(path)) {
        const bytes=await readFile(path);
        prior.set(path,{hash:sha(bytes),items:await readJsonLines(path)});
      }
      const {hash,items}=prior.get(path);
      assert.equal(hash,src.ledgerSha256);
      const official=items.filter(e=>e.attempt.startsWith(q+'-A-1/') && e.responseIdSha256);
      assert.equal(official.length,src.requests);
      priorByQuery.set(q,official);
    }
  }
}
async function trialReceipts(t,saved,result,trace) {
  const entries=rows=>rows.filter(e=>e.responseIdSha256).map(e=>[e.responseIdSha256,e.bodySha256]);
  if (!economy) return new Map(entries(ledger));
  const live=closure.attempts.filter(r=>r.trial===t.id && r.published);
  assert.equal(live.length,1);
  assert.equal(live[0].resultSha256,sha(await readFile(result)));
  assert.equal(live[0].traceSha256,sha(await readFile(trace)));
  const key=await stat(result);
  const folders=join(runs,'attempts',t.id);
  const published=[];
  for (const name of await readdir(folders)) {
    const copy=join(folders,name,'repeat-1',t.condition,t.queryId+'.json');
    if (await exists(copy)) {
      const info=await stat(copy);
      if(info.ino===key.ino && info.dev===key.dev)published.push(t.id+'/'+name);
    }
  }
  assert.equal(published.length,1);
  const scope=published[0];
  const paid=ledger.filter(e=>e.attempt===scope);
  const prefix=prefixes.filter(e=>e.attempt===scope);
  const old=priorByQuery.get(t.queryId);
  let rows=paid;
  if (old && t.condition==='A') {
    assert.equal(paid.length+prefix.length,0);
    rows=old;
  } else if (prefix.length) {
    assert.ok(old && t.condition==='C' && prefix.length<=2);
    for (const [i,{index,bodySha256,responseIdSha256}] of prefix.entries()) {
      assert.equal(index,i+1);
      assert.equal(bodySha256,old[i].bodySha256);
      assert.equal(responseIdSha256,old[i].responseIdSha256);
    }
    rows=[...prefix,...paid];
  }
  const map=new Map(entries(rows));
  assert.deepEqual([...map.keys()],saved.usage.map(r=>sha(r.responseId)));
  return map;
}
const local=retrievalBridge(plan.config.retrieval.baseUrl);
await verifyRetrieval(local,plan.config);
const summary={stage,planSha256:sha(await readFile(join(folder,'plan.json'))),
  ledgerSha256:sha(await readFile(join(runs,'requests.jsonl'))),providerRequests:0,trialCount:0,
  matchedRequests:0,withoutReminderIdentical:0,withoutReminderDiverged:0,firstChangeByTrial:{}};
async function verifyOne(t){
  const result=join(runs,'repeat-1',t.condition,t.queryId+'.json');
  const trace=join(runs,'traces',t.id+'.jsonl');
  const saved=await readJson(result);
  const [start,...events]=await readJsonLines(trace);
  const receipts=await trialReceipts(t,saved,result,trace);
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
    const change=t.condition==='A'?(await run('N')).firstMismatch:undefined;
    return {matched:full.matched,change};
  } catch {
    throw new Error('Local reproduction failed for trial '+t.id);
  }
}
// Bounded local concurrency only after closure. Never share retrieval results
// between arms, and reduce in frozen order so the summary is byte-stable.
const completed=new Array(plan.schedule.length);
let cursor=0,done=0;
async function worker() {
  while(cursor<plan.schedule.length) {
    const i=cursor++;
    completed[i]=await verifyOne(plan.schedule[i]);
    if(!(++done%16))console.error('Verified '+done+' trials');
  }
}
await Promise.all(Array.from({length:economy?3:1},worker));
for (const [i,{matched,change}] of completed.entries()) {
  summary.matchedRequests+=matched;
  summary.trialCount++;
  if (change===undefined) continue;
  if (change===null)summary.withoutReminderIdentical++;
  else {
    summary.withoutReminderDiverged++;
    summary.firstChangeByTrial[plan.schedule[i].id]=change;
  }
}
console.log(JSON.stringify(summary,null,2));
