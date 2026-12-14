// Reconstruct a failed request locally with the native loop. Never infer a
// completion or call the provider. Only matching prior payloads may be reused.
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';
import { reply } from './replay-trial.mjs';
import { SYSTEM_PROMPT, runHarnessTask } from '../../src/runner.js';
import { readJson, readJsonLines, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';

const digest=data=>createHash('sha256').update(data).digest('hex');
const folder=fileURLToPath(new URL('../../artifacts/benchmark/iteration-v16/stages/transfer2/',import.meta.url));

export async function prefix(runs, name, rows) {
  const [id]=name.split('/');
  const [q,side]=id.split('-');
  const dir=join(runs,'attempts',name);
  const saved=await readJson(join(dir,'repeat-1',side,q+'.json'));
  const replies=saved.session_log.filter(e=>e.type==='assistant/message');
  const usage=saved.usage.filter(e=>e.type==='usage');
  const receipts=rows.filter(r=>r.attempt===name && r.tokens).sort((a,b)=>a.id-b.id);
  assert.equal(saved.trial_id,id);
  assert.equal(saved.status,'failed');
  assert.equal(usage.length,receipts.length);
  assert.equal(replies.length,receipts.length);
  assert.equal(saved.steps,usage.length+1);
  for(const [i,u] of usage.entries()){
    assert.equal(digest(u.responseId),receipts[i].responseIdSha256);
    assert.equal(receipts[i].status,200);
  }
  const calls=receipts.length;
  let sent=0;
  function substitute(next){
    return async (url,opts)=>{
      if(sent>=calls)return next(url,opts);
      const i=sent++;
      if(digest(opts.body)!==receipts[i].bodySha256)throw new Error('Prefix changed at '+id+' step '+(i+1));
      return reply(replies[i].data.message.content,usage[i],false);
    };
  }
  return {calls,substitute,spentMs:saved.elapsed_ms};
}

async function check() {
  const plan=await readJson(join(folder,'plan.json'));
  const runs=join(folder,'runs');
  const retrieval=retrievalBridge(plan.config.retrieval.baseUrl);
  await verifyRetrieval(retrieval,plan.config);
  const cases=[];
  for (const suffix of ['','-2']){
    const all=await readJsonLines(join(runs,'requests'+suffix+'.jsonl'));
    const stopped=all.find(r=>r.status===522);
    const targets=stopped?[stopped.attempt]:[...new Set(all.map(r=>r.attempt).filter(t=>t.startsWith('971-A-1/')||t.startsWith('426-A-1/')))];
    for(const target of targets) {
      const [id]=target.split('/');
      const [start]=await readJsonLines(join(runs,'attempts',target,'traces',id+'.jsonl'));
      const prior=await prefix(runs,target,all);
      let proof;
      const result=await runHarnessTask({...plan.config.agent,mode:start.trial.condition,question:start.question,
        baseUrl:'https://replay.invalid',apiKey:'local-only',retrieval,
        detectorOptions:plan.config.detector,systemPrompt:SYSTEM_PROMPT,
        fetchImpl:prior.substitute(async(url,opts)=>{
          assert.equal(url.hostname,'replay.invalid');
          const body=JSON.parse(opts.body);
          proof={trial:id,prefix:prior.calls,elapsedMs:prior.spentMs,nextDigest:digest(opts.body),
            nextBytes:Buffer.byteLength(opts.body),messages:body.messages.length,maxTokens:body.max_tokens};
          throw new Error('Offline boundary');
        })});
      assert.ok(proof && result.status==='failed','Did not reconstruct the boundary');
      if(stopped)assert.equal(proof.nextDigest,stopped.bodySha256);
      cases.push(proof);
    }
  }
  console.log(JSON.stringify({providerRequests:0,cases},null,2));
}

if(process.argv[1] && pathToFileURL(process.argv[1]).href===import.meta.url) await check();
