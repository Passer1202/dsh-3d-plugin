// The user explicitly requested all 24 pairs after independent sampling started.
// Seal a second allocation before any further sends. No new trial for any
// published answer. Only the interrupted arm of the same question may read
// its own completed decisions, and only on an exact match of the outgoing body.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync } from 'node:fs';
import { join, basename, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { lock, root, out, task, arms, trialFor, sha, digest, json, lines, planFile, save } from './ablation.mjs';
import { reply } from '../flash1214/replay-trial.mjs';
import { verifyDispatches, interruptedReserve, createFlashTransport, flashPeak } from '../../evaluation/flash-transport.mjs';
import { openEconomyJournal } from '../../evaluation/economy.mjs';
import { recordTrial, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';
import { runPairedTrial } from '../../evaluation/run-pairs.mjs';

const moduleFile='research/guided120/finish_ablation.mjs';
export const more=join(out,'continuation'), nextPlan=join(out,'continuation.json');
const firstClose=join(out,'finished.json');
export const snap=p=>sha(readdirSync(p,{recursive:true,withFileTypes:true}).filter(e=>e.isFile())
  .map(e=>join(e.parentPath,e.name).slice(p.length+1)).sort()
  .map(name=>name+'\t'+digest(join(p,name))+'\n').join(''));
export const append=(f,v)=>appendFileSync(f,JSON.stringify(v)+'\n',{mode:0o600,flush:true});
export function attempt(runs,t) {
  const parent=join(runs,'attempts',t.id);
  if(!existsSync(parent)) return null;
  const dirs=readdirSync(parent);
  assert.equal(dirs.length,1);
  const dir=join(parent,dirs[0]), name='repeat-1/C/'+t.queryId+'.json';
  return {dir,name,path:join(dir,name),trace:join(dir,'traces',t.id+'.jsonl'),
    scope:t.id+'/'+dirs[0],published:existsSync(join(runs,name))};
}

export async function ledger(base,arm,plan) {
  const runs=join(base,arm,'runs');
  const j=await openEconomyJournal(runs,true,false);
  verifyDispatches(j.starts,j.prior,plan.fingerprint);
  const extra=interruptedReserve(j.interruptions,j.prior);
  assert.ok(!existsSync(join(runs,'replayed.jsonl')));
  const priced=j.prior.filter(r=>!r.rejected);
  assert.ok(priced.every(r=>r.status===200));
  return {runs,priced,summary:{snapshotSha256:snap(runs),ledgerSha256:digest(join(runs,'requests.jsonl')),
    witnessSha256:digest(join(base,arm,'send-witness.txt')),sends:j.starts.length+j.interruptions.length,
    requests:priced.length,upperCny:Number((extra+j.prior.reduce((v,r)=>v+r.estimatedCny,0)).toFixed(8))}};
}

export async function inputs(live=false) {
  const data=lock(true), {plan}=data, before=json(firstClose);
  assert.ok(before.planSha256===digest(planFile) && before.reason==='budget' && before.paired<24);
  const pending={},prior={},completed=[],responseIds=new Set();
  for (const arm of arms) {
    const {runs,priced,summary}=await ledger(out,arm,plan);
    assert.ok(before.unknownReserve[arm]===0 && Math.abs(before.paid[arm]-summary.upperCny)<1e-7);
    prior[arm]=summary;
    pending[arm]=new Map();
    let handled=0;
    for(const [i,q] of plan.ids.entries()){
      const t=trialFor(q),f=attempt(runs,t);
      const entries=priced.filter(r=>r.attempt.startsWith(t.id+'/'));
      assert.ok(i>=before.paired || f?.published);
      assert.ok(i<=before.paired || !f);
      for(const x of entries){
        assert.ok(!responseIds.has(x.responseIdSha256) && f && x.attempt===f.scope);
        responseIds.add(x.responseIdSha256);
        handled++;
      }
      if(f?.published) {
        const s=json(f.path);
        assert.ok(s.steps===entries.length && digest(join(runs,f.name))===digest(f.path));
        assert.ok(s.usage.every((u,j)=>sha(u.responseId)===entries[j].responseIdSha256));
        completed.push(arm+'/'+q);
        continue;
      }
      const partial={priorMs:0,history:[]};
      if(f) {
        const s=json(f.path),replies=s.session_log.filter(r=>r.type==='assistant/message');
        assert.ok(s.status==='failed' && s.trial_id===t.id && !s.result.length &&
          s.usage.at(-1).type==='missing_usage' && entries.length===replies.length && entries.length+1===s.usage.length);
        partial.priorMs=s.elapsed_ms;
        partial.history=entries.map((r,i)=>{
          const usage=s.usage[i];
          assert.ok(usage.systemFingerprint===plan.fingerprint && r.responseIdSha256===sha(usage.responseId));
          return {usage,hash:r.bodySha256,content:replies[i].data.message.content};
        });
      }
      assert.ok(partial.priorMs<plan.config.timeoutMs && entries.length<plan.config.agent.maxSteps);
      pending[arm].set(q,partial);
    }
    assert.equal(handled,priced.length);
  }
  assert.deepEqual(completed.sort(),before.completed.slice().sort());
  const schedule=plan.schedule.map(t=>({...t,order:t.order.filter(a=>pending[a].has(t.queryId))})).filter(t=>t.order.length);
  assert.ok(schedule.length && schedule.length+before.paired===24);
  const registration={sourcePlanSha256:digest(planFile),initialCloseSha256:digest(firstClose),
    resumeCodeSha256:digest(join(root,moduleFile)),prior,schedule,
    existingSessions:completed.length,pairsOnFirstStop:before.paired,
    recoveredDecisions:Object.fromEntries(arms.map(a=>[a,[...pending[a].values()].reduce((n,r)=>n+r.history.length,0)])),
    authorization:'After the original expense stop, finish all 24 preselected independent pairs; no other subjects. No grades or references opened before continuing.',
    scope:'Supersedes the first spending stop and incomplete-pair analysis for this continuation only. Retain both original receipts and all other settings. Do not collect any answer twice. Full-pair analysis as in the original plan.',
    budget:{unit:'remaining decisions',maxPerSession:100,maxTokensPerDecision:4096,secondsPerSession:900,
      remaining:48*100-prior.G.requests-prior.M.requests,offPeakOnly:true,concurrency:2,
      policy:'Only missing decisions of the 48 registered sessions, inclusive of existing decisions and elapsed active time. No further monetary stop imposed by the experimenter. Stop on price window, model drift or unpriced loss.'}};
  if(live){
    assert.deepEqual(json(nextPlan),registration);
    for(const file of [moduleFile,'artifacts/benchmark/iteration-v21/continuation.json']){
      const committed=execFileSync('git',['show','HEAD:'+file],{cwd:root,env:{PATH:process.env.PATH}});
      assert.equal(sha(committed),digest(join(root,file)));
    }
  }
  return {...data,pending,registration};
}

async function complete(data,retrieval) {
  const {plan,qs,pending,registration}=data;
  assert.ok(!existsSync(more) && !flashPeak(Date.now()));
  const key=readFileSync(0,'utf8').trim();
  assert.ok(/^sk-[a-zA-Z0-9_-]+$/.test(key));
  mkdirSync(more,{mode:0o700});
  save(join(more,'started.json'),{continuationSha256:digest(nextPlan),startedAtMs:Date.now()});
  const clients={},completed=[],states={};
  let halted=false;
  for(const arm of arms) {
    const runs=join(more,arm,'runs');
    mkdirSync(runs,{recursive:true,mode:0o700});
    const j=await openEconomyJournal(runs,false,false);
    const check=()=>assert.ok(!halted && !flashPeak(Date.now()));
    const client=createFlashTransport({offPeakOnly:true,journal:{...j,fingerprint:plan.fingerprint,
      onDispatch:x=>{check();j.onDispatch(x);},onInterrupt:x=>{check();j.onInterrupt(x);}},
      onAttempt:r=>{
        append(join(runs,'requests.jsonl'),{...r,at:Date.now()});
        if(r.estimatedCny==null || (r.status!==429 && (r.status!==200 || r.fingerprint!==plan.fingerprint ||
            r.model!=='deepseek-flash' || !r.responseIdSha256))) halted=true;
      },
      fetchImpl:(url,opts)=>{
        assert.ok(url.href==='https://api.deepseek.com/chat/completions' && opts.redirect==='error');
        return fetch(url,{...opts,headers:{Authorization:'Bearer '+key,'Content-Type':'application/json'},redirect:'error'});
      }});
    clients[arm]={client,runs};
  }
  async function invoke(arm,q) {
    const {history,priorMs}=pending[arm].get(q);
    const trial=trialFor(q),{runs,client}=clients[arm];
    const config={...plan.config,timeoutMs:plan.config.timeoutMs-priorMs};
    const question=qs.get(q);
    try {
      const status=await runPairedTrial({trial,output:runs,config,record:async dir=>{
        const scope=trial.id+'/'+basename(dir);
        let cursor=0;
        await recordTrial({trial,question,config,output:dir,run:async({signal,onEvent})=>{
          const {result,info}=await task({arm,question,plan,retrieval,signal,onEvent,
            send:(url,o)=>{
              const i=cursor++;
              assert.ok(i<100 && !halted);
              if(i<history.length){
                const r=history[i];
                assert.equal(sha(o.body),r.hash,'Refuse to restore a changed decision');
                return reply(r.content,r.usage,false);
              }
              return client.fetch(url,o,scope);
            }});
          assert.ok(cursor>history.length);
          save(join(dir,'mask.json'),info);
          save(join(dir,'restored.json'),{priorMs,decisions:history.length});
          return result;
        }});
      }});
      assert.ok(!status.reused);
      completed.push(arm+'/'+q);
    } catch {halted=true;}
  }
  let pairs=registration.pairsOnFirstStop;
  for(const {queryId,order} of registration.schedule){
    await Promise.all(order.map(arm=>invoke(arm,queryId)));
    if(halted) break;
    const cost=arms.reduce((total,k)=>total+registration.prior[k].upperCny+clients[k].client.snapshot().estimatedCny,0);
    console.log('Closed pairs',++pairs,'of 24. Combined upper CNY',cost.toFixed(6));
  }
  for(const a of arms) states[a]=clients[a].client.snapshot();
  const closed=pairs===24 && completed.length+registration.existingSessions===48 && !halted;
  save(join(more,'finished.json'),{continuationSha256:digest(nextPlan),completed,states,closed,endedAtMs:Date.now()});
  assert.ok(closed);
  console.log('All 48 independent trials closed.');
}

async function main() {
  const arg=process.argv[2];
  assert.ok(process.argv.length===3 && ['--freeze','--run','--check'].includes(arg));
  const data=await inputs(arg==='--run');
  if(arg==='--freeze'){
    assert.ok(!existsSync(more) && !existsSync(join(out,'reviews')));
    save(nextPlan,data.registration);
    console.log('Committed schedule needed for',data.registration.schedule.length,'remaining question positions.');
    return;
  }
  const retrieval=retrievalBridge(data.plan.config.retrieval.baseUrl);
  await verifyRetrieval(retrieval,data.plan.config);
  if(arg==='--run') await complete(data,retrieval);
  else console.log('Snapshot, cost and index checks passed.');
}
if(process.argv[1] && pathToFileURL(resolve(process.argv[1])).href===import.meta.url)
  main().catch(e=>{console.error('Stopped',e.name,e.code??'',e.stack?.match(/finish_ablation\.mjs:\d+:\d+/)?.[0]);process.exitCode=1;});
