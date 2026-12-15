// Run only after independent sampling exits. No external model transport.
// Bind every successful charged decision to one native model response. For
// a budget stop, also verify the paid prefix up to the local budget refusal.
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { isDeepStrictEqual as same } from 'node:util';
import { arms, task, out, trialFor, planFile, digest, sha, json, lines, save } from './ablation.mjs';
import { retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';
import { reply } from '../flash1214/replay-trial.mjs';

import { snap, more, nextPlan, attempt, ledger, inputs } from './finish_ablation.mjs';

const finished=join(more,'finished.json');
async function verify() {
  const {plan,qs,registration}=await inputs(true);
  const end=json(finished),start=json(join(more,'started.json'));
  assert.ok(end.closed && end.continuationSha256===start.continuationSha256 &&
    start.continuationSha256===digest(nextPlan) && end.completed.length+registration.existingSessions===48);
  const retrieval=retrievalBridge(plan.config.retrieval.baseUrl);
  await verifyRetrieval(retrieval,plan.config);
  const proof={planSha256:digest(planFile),finishedSha256:digest(finished),continuationSha256:digest(nextPlan),providerRequests:0,arms:{}};
  const distinct=new Set(), jobs=[];
  for(const arm of arms) {
    const initial=await ledger(out,arm,plan), continuation=await ledger(more,arm,plan);
    const verified=proof.arms[arm]={initial:initial.summary,continuation:continuation.summary,
      sends:initial.summary.sends+continuation.summary.sends,records:[]};
    assert.ok(same(initial.summary,registration.prior[arm]) &&
      Math.abs(continuation.summary.upperCny-end.states[arm].estimatedCny)<1e-7);
    let count=0;
    for(const q of plan.ids){
      const t=trialFor(q), left=attempt(initial.runs,t), right=attempt(continuation.runs,t);
      const before=initial.priced.filter(x=>x.attempt===left?.scope);
      const next=continuation.priced.filter(x=>x.attempt===right?.scope);
      assert.ok(left?.published ? !right && !next.length : right?.published && next.length);
      assert.equal(Boolean(right),end.completed.includes(arm+'/'+q));
      const chosen=right??left, {dir,name:result}=chosen, trace='traces/'+t.id+'.jsonl';
      const runs=right?continuation.runs:initial.runs;
      for(const f of [result,trace]) assert.equal(digest(join(dir,f)),digest(join(runs,f)));
      const priorMs=right && left ? json(left.path).elapsed_ms : 0;
      if(right) assert.deepEqual(json(join(dir,'restored.json')),{priorMs,decisions:before.length});
      const charged=before.concat(next);
      for(const r of charged) {
        assert.ok(r.status===200 && !distinct.has(r.responseIdSha256));
        distinct.add(r.responseIdSha256);
        count++;
      }
      const rec={id:q,published:true,segment:right?'continuation':'initial',priorMs,
        restored:right?before.length:0,matched:charged.length,
        resultSha256:digest(join(dir,result)),traceSha256:digest(join(dir,trace))};
      verified.records.push(rec);
      jobs.push(async()=>{
        const saved=json(join(dir,result)), [begin,...events]=lines(join(dir,trace));
        assert.ok(same(begin.trial,t) && begin.question===qs.get(q));
        assert.ok(['completed','budget_exhausted'].includes(saved.status));
        const answers=saved.session_log.filter(x=>x.type==='assistant/message');
        const used=saved.usage.filter(x=>x.type==='usage');
        assert.equal(used.length,charged.length);
        const seen=[];
        let i=0;
        const {result:run,info}=await task({arm,plan,retrieval,question:qs.get(q),onEvent:e=>seen.push(e),
          send:async(u,o)=>{
            const paid=charged[i], receipt=used[i];
            assert.ok(paid && receipt && paid.bodySha256===sha(o.body) &&
              paid.responseIdSha256===sha(receipt.responseId),'Paid request mismatch');
            const truncated=i+1===saved.steps && saved.end_reason?.kind==='max-tokens';
            return reply(answers[i++].data.message.content,receipt,truncated);
          }});
        assert.ok(i===charged.length && run.status===saved.status);
        assert.ok(run.answer===(saved.result[0]?.output??'') && run.steps===saved.steps);
        assert.ok(same(info,json(join(dir,'mask.json'))));
        assert.equal(seen.length,events.length);
        for (let pos=0;pos<events.length;pos++) {
          const {timeMs,...record}=events[pos];
          assert.ok(same(JSON.parse(JSON.stringify(seen[pos])),record),'Event mismatch at '+pos);
        }
        Object.assign(rec,{first:info.first,generated:info.generated,visible:info.visible,affected:info.affected});
      });
    }
    assert.equal(count,initial.priced.length+continuation.priced.length);
  }
  let next=0,done=0;
  async function worker() {
    while(next<jobs.length) {
      const i=next++;
      try {await jobs[i]();}
      catch(e){console.error('Replay failed at run',i+1);throw e;}
      if(++done%8===0) console.log('Checked',done,'of',jobs.length);
    }
  }
  await Promise.all(Array.from({length:3},worker));
  for(const k of arms) {
    const a=proof.arms[k];
    for(const [dir,label] of [[out,'initial'],[more,'continuation']]) {
      assert.equal(a[label].snapshotSha256,snap(join(dir,k,'runs')));
      assert.equal(a[label].witnessSha256,digest(join(dir,k,'send-witness.txt')));
    }
  }
  proof.uniqueResponses=distinct.size;
  const path=join(out,'replay.json');
  if(existsSync(path)) assert.ok(same(proof,json(path)));
  else save(path,proof);
  console.log('Replayed',done,'sessions,',distinct.size,'distinct billed decisions. No model calls.');
}
verify().catch(e=>{console.error(e.name,e.code??'',e.stack?.match(/replay_ablation\.mjs:\d+:\d+/)?.[0]);process.exitCode=1;});
