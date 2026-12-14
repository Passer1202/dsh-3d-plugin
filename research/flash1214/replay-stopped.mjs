// Only replay published answers. Local tools and recorded model outputs are
// sufficient to check both complete requests and the first-pass-only policy.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile,stat } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { SYSTEM_PROMPT } from '../../src/runner.js';
import { questionMap, readJson, readJsonLines, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';
import { replayTrial } from './replay-trial.mjs';

const base=fileURLToPath(new URL('../../artifacts/benchmark/',import.meta.url));
const sha=data=>createHash('sha256').update(data).digest('hex');
const digest=async f=>sha(await readFile(f));
const out={providerRequests:0,stages:{}};
for(const [name,version,profile] of [['dev4',17,'contrast'],['transfer2',16,'balanced']]) {
  const p=join(base,'iteration-v'+version,'stages',name);
  const runs=join(p,'runs');
  for(const f of ['.runner-active','complete.json'])
    await assert.rejects(stat(join(runs,f)),{code:'ENOENT'});
  const plan=await readJson(join(p,'plan.json'));
  const partial=await readJson(join(p,'incomplete.json'));
  const {startedAt,...manifest}=await readJson(join(runs,'manifest.json'));
  assert.deepEqual(manifest,plan);
  assert.equal(plan.systemPrompt,SYSTEM_PROMPT);
  assert.equal(await digest(join(p,'questions.jsonl')),plan.questionSha256);
  const qs=questionMap(await readJsonLines(join(p,'questions.jsonl')));
  const history=await readJsonLines(join(runs,'requests.jsonl'));
  if(version===16)history.push(...await readJsonLines(join(runs,'requests-2.jsonl')));
  const receipts=new Map(history.filter(r=>r.responseIdSha256).map(r=>[r.responseIdSha256,r.bodySha256]));
  const local=retrievalBridge(plan.config.retrieval.baseUrl);
  await verifyRetrieval(local,plan.config);
  const stats={archiveSha256:await digest(join(p,'incomplete.json')),profile,trials:0,fullMatched:0,
    firstPassMatched:0,firstPassTrials:0,noReminderIdentical:0,noReminderDiverged:0};
  for(const attempt of partial.attempts.filter(a=>a.published)){
    const trial=plan.schedule.find(t=>t.id===attempt.trial);
    const {queryId,condition}=trial;
    const rec=join(runs,'repeat-1',condition,queryId+'.json');
    assert.equal(await digest(rec),attempt.resultSha256??attempt.sha256);
    const saved=await readJson(rec);
    const [start,...events]=await readJsonLines(join(runs,'traces',trial.id+'.jsonl'));
    assert.deepEqual(start.trial,trial);
    const question=qs.get(queryId);
    assert.equal(start.question,question);
    const cache=new Map();
    const retrieval=Object.fromEntries(['search','getDocument','getFocusedDocument'].map(k=>[k,(key,options)=>{
      const id=JSON.stringify([k,key,options?.question,options?.query]);
      if(!cache.has(id))cache.set(id,local[k](key,options));
      return cache.get(id);
    }]));
    const run=(mode,variant,firstPassOnly=false)=>replayTrial({plan,receipts,retrieval,firstPassOnly},
      saved,{question},events,mode,variant);
    try {
      const actual=await run(condition,plan.config.detector.flashProfile);
      stats.trials++;
      stats.fullMatched+=actual.matched;
      if(condition==='C') {
        const first=await run('C',profile,true);
        stats.firstPassMatched+=first.matched;
        stats.firstPassTrials++;
      } else {
        const n=await run('N',plan.config.detector.flashProfile);
        if(n.firstMismatch===null)stats.noReminderIdentical++;
        else stats.noReminderDiverged++;
      }
    }catch{
      throw new Error('Offline request, tool event or output mismatch for '+trial.id);
    }
    if(!(stats.trials%8))console.error(name,stats.trials,'published cases matched');
  }
  out.stages[name]=stats;
}
console.log(JSON.stringify(out,null,2));
