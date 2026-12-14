// Offline audit only, for a terminated (incomplete) run. Rebuild every
// dispatched model body with the pinned runner and local BM25, including
// all paid decisions of the last unfinished path. No provider transport.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { questionMap, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';
import { openEconomyJournal } from '../../evaluation/economy.mjs';
import { verifyDispatches } from '../../evaluation/flash-transport.mjs';
import { maskedRun } from './ablate.mjs';
import { reply } from './replay-trial.mjs';
import { commonOpening, decisions } from './notice_effects.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const out=join(root,'artifacts/benchmark/iteration-v19');
const dev=join(root,'artifacts/benchmark/iteration-v18/stages/screen1');
const old=join(out,'runs'), next=join(out,'continuation/runs');
const sha=s=>createHash('sha256').update(s).digest('hex');
const read=(...p)=>readFileSync(join(...p));
const digest=(...p)=>sha(read(...p));
const json=(...p)=>JSON.parse(read(...p));
const lines=(...p)=>read(...p).toString().split('\n').filter(Boolean).map(l=>JSON.parse(l));
const plan=json(out,'plan.json'), prior=json(dev,'plan.json'), ledger=json(dev,'closure.json');
const config=prior.config, halted=json(next,'finished.json');

async function main(){
  assert.ok(process.argv.length===2 && !halted.closed && halted.done>=9 && halted.done<plan.ids.length);
  assert.equal(process.version,plan.node);
  assert.deepEqual(plan.ids,prior.split.dev);
  assert.ok(plan.sourcePlan===digest(dev,'plan.json') && plan.sourceClosure===digest(dev,'closure.json') &&
    prior.questionSha256===digest(dev,'questions.jsonl') && halted.recoverySha256===digest(out,'recovery.json') &&
    ledger.reusedLogSha256===digest(dev,'runs/replayed.jsonl') && ledger.ledgerSha256===digest(dev,'runs/requests.jsonl'));
  for(const [file,h] of Object.entries({...prior.sourceHashes,...plan.extraSources}))
    assert.equal(digest(root,file),h);
  const questions=questionMap(lines(dev,'questions.jsonl'));
  const first=await openEconomyJournal(old,true,true);
  const last=await openEconomyJournal(next,true,true);
  assert.ok(!first.interruptions.length && !last.interruptions.length);
  const gap=first.prior.at(-1);
  assert.ok(gap.status===522 && gap.bodySha256===last.starts[0].bodySha256 && gap.estimatedCny===null);
  verifyDispatches(first.starts.slice(0,-1),first.prior.slice(0,-1),plan.fingerprint);
  verifyDispatches(last.starts,last.prior,plan.fingerprint);
  const paid=[...first.prior.slice(0,-1),...last.prior];
  const original=new Map([...lines(dev,'runs/replayed.jsonl'),...lines(dev,'runs/requests.jsonl')]
    .map(x=>[x.responseIdSha256,x.bodySha256]));
  const retrieval=retrievalBridge(config.retrieval.baseUrl);
  await verifyRetrieval(retrieval,config);
  const rows=new Map();
  let pos=0, matched=0;
  async function worker() {
    while(pos<=halted.done) {
      const index=pos++, q=plan.ids[index], partial=index===halted.done;
      const trial=prior.schedule.find(t=>t.condition==='C' && t.queryId===q);
      const pin=ledger.attempts.find(a=>a.published && a.trial===trial.id);
      const path='repeat-1/C/'+q+'.json', trace='traces/'+trial.id+'.jsonl';
      assert.ok(digest(dev,'runs',path)===pin.resultSha256 && digest(dev,'runs',trace)===pin.traceSha256);
      const saved=json(dev,'runs',path);
      const messages=saved.session_log.filter(e=>e.type==='assistant/message');
      const base=saved.usage.map((usage,i)=>({hash:original.get(sha(usage.responseId)),usage,
        content:messages[i].data.message.content,truncated:i+1===saved.steps && saved.end_reason?.kind==='max-tokens'}));
      const item={base,question:questions.get(q)};
      const leg=index<7?old:next;
      const parent=join(leg,'attempts',trial.id);
      const dirs=readdirSync(parent);
      assert.equal(dirs.length,1);
      const folder=join(parent,dirs[0]);
      assert.equal(existsSync(join(leg,path)),!partial);
      const expected=json(folder,path), source=lines(folder,trace);
      if(!partial) {
        assert.equal(digest(leg,path),digest(folder,path));
        assert.equal(digest(leg,trace),digest(folder,trace));
      }
      const responses=expected.session_log.filter(e=>e.type==='assistant/message');
      const emitted=[],history=[],bodies=[],abort=new AbortController();
      let stopped=0;
      const {result,info}=await maskedRun({item,settings:config,apiKey:'offline-only',retrieval,
        signal:abort.signal,onEvent:e=>emitted.push(e),onReuse:e=>history.push(e),
        send:async (url,o,i)=>{
          if(partial && i===responses.length) {
            stopped++;
            abort.abort();
            throw new Error('End of recorded suffix');
          }
          const usage=expected.usage[i];
          bodies.push([sha(usage.responseId),sha(o.body)]);
          return reply(responses[i].data.message.content,usage,
            i+1===expected.steps && expected.end_reason?.kind==='max-tokens');
        }});
      assert.deepEqual(info,json(folder,'branch.json'));
      const prefix=trial.id+'/';
      assert.deepEqual(bodies,paid.filter(x=>x.attempt.startsWith(prefix)).map(x=>[x.responseIdSha256,x.bodySha256]));
      matched+=bodies.length;
      for(const branch of index===7||index===8?[old,next]:[leg])
        assert.deepEqual(history,lines(branch,'replayed.jsonl').filter(x=>x.attempt.startsWith(prefix))
          .map(({attempt,...rest})=>rest));
      assert.ok(source[0].type==='start' && source[0].question===item.question);
      const stop=partial?source.findIndex(e=>e.type==='missing_usage'):source.length;
      assert.ok(stop>0 && (partial || stop===emitted.length+1));
      for(const [i,{timeMs,...e}] of source.slice(1,stop).entries())
        assert.ok(sha(JSON.stringify(e))===sha(JSON.stringify(emitted[i])),'Event mismatch');
      if(partial) {
        assert.ok(stopped===1 && expected.status==='failed' && !expected.result.length &&
          responses.length===history.length+bodies.length && expected.usage.at(-1).type==='missing_usage');
      } else {
        assert.ok(!stopped && result.status===expected.status && result.steps===info.requests &&
          result.steps===expected.steps && (result.answer??'')===(expected.result[0]?.output??''));
        const opportunity=commonOpening(item.question,decisions(source),decisions(lines(dev,'runs',trace)));
        assert.equal(Boolean(opportunity),info.split!==null);
        rows.set(q,{...info,first:opportunity?{M:opportunity.A,C:opportunity.C}:null});
      }
    }
  }
  await Promise.all([worker(),worker()]);
  assert.ok(matched===paid.length && rows.size===halted.done);
  const obj={planSha256:digest(out,'plan.json'),modelCalls:0,closedPairs:rows.size,
    matchedPaid:matched,entries:plan.ids.slice(0,rows.size).map(q=>[q,rows.get(q)])};
  const file=join(out,'diagnostic-replay.json');
  if(existsSync(file)) assert.deepEqual(json(file),obj);
  else writeFileSync(file,JSON.stringify(obj,null,2)+'\n',{mode:0o600,flush:true,flag:'wx'});
  console.log('Verified',matched,'paid decisions including unfinished path;',rows.size,'complete pairs; no new calls.');
}
main().catch(e=>{console.error(e.name,e.stack?.match(/replay_stopped_ablation\.mjs:\d+/)?.[0]);process.exitCode=1;});
