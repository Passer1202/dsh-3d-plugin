// Recovery transport for the one failed development ablation. Original data,
// experiment code, masks and price limits are immutable. Prior tool decisions
// are restored from local receipts only while the entire body hash matches.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { join, basename } from 'node:path';
import { fileURLToPath } from 'node:url';
import { questionMap, recordTrial, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';
import { runPairedTrial } from '../../evaluation/run-pairs.mjs';
import { openEconomyJournal } from '../../evaluation/economy.mjs';
import { createFlashTransport, verifyDispatches, flashPeak } from '../../evaluation/flash-transport.mjs';
import { maskedRun } from './ablate.mjs';
import { reply } from './replay-trial.mjs';
import { commonOpening, decisions } from './notice_effects.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const rel='artifacts/benchmark/iteration-v19';
const out=join(root,rel), dev=join(root,'artifacts/benchmark/iteration-v18/stages/screen1');
const old=join(out,'runs'), next=join(out,'continuation/runs');
const sha=v=>createHash('sha256').update(v).digest('hex');
const bytes=(...p)=>readFileSync(join(...p));
const digest=(...p)=>sha(bytes(...p));
const json=(...p)=>JSON.parse(bytes(...p));
const lines=(...p)=>bytes(...p).toString().split('\n').filter(Boolean).map(x=>JSON.parse(x));
const save=(path,row)=>writeFileSync(path,JSON.stringify(row,null,2)+'\n',{mode:0o600,flush:true,flag:'wx'});
const append=(path,row)=>appendFileSync(path,JSON.stringify(row)+'\n',{mode:0o600,flush:true});
const plan=json(out,'plan.json'), prior=json(dev,'plan.json'), ledger=json(dev,'closure.json');
const settings=prior.config;
const action=process.argv[2];

function readResult(path,q) {
  return json(path,'repeat-1/C',q+'.json');
}

function exchanges(record,receipts,trial) {
  const replies=record.session_log.filter(e=>e.type==='assistant/message');
  const partial=record.status==='failed';
  assert.equal(replies.length+(partial?1:0),record.usage.length);
  return replies.map(({data},i)=>{
    const usage=record.usage[i], row=receipts.get(sha(usage.responseId));
    assert.ok(row?.attempt.startsWith(trial.id+'/') && usage.systemFingerprint===plan.fingerprint);
    assert.ok(!partial || data.message.content.some(b=>b.type==='tool-call'));
    return {usage,hash:row.bodySha256,content:data.message.content,
      truncated:i+1===record.steps && record.end_reason?.kind==='max-tokens'};
  });
}

async function inputs() {
  assert.ok(process.version===plan.node && plan.sourceClosure===digest(dev,'closure.json') &&
    plan.sourcePlan===digest(dev,'plan.json') && prior.questionSha256===digest(dev,'questions.jsonl') &&
    ledger.reusedLogSha256===digest(dev,'runs/replayed.jsonl') && ledger.ledgerSha256===digest(dev,'runs/requests.jsonl'));
  assert.deepEqual(plan.ids,prior.split.dev);
  assert.deepEqual(plan.budget,{stopCny:1.5,hardCny:2.6,concurrency:2,offPeakOnly:true});
  for (const [file,h] of Object.entries({...prior.sourceHashes,...plan.extraSources})) assert.equal(digest(root,file),h);
  assert.ok(settings.agent.baseUrl==='https://api.deepseek.com' && settings.agent.maxTokens===4096 &&
    settings.agent.maxSteps===100 && settings.timeoutMs===900000 && settings.detector.flashProfile==='contrast');
  const questions=questionMap(lines(dev,'questions.jsonl'));
  const oldJournal=await openEconomyJournal(old,true,true);
  const {starts,prior:payments,interruptions}=oldJournal;
  const failed=payments.filter(p=>p.estimatedCny===null);
  assert.ok(failed.length===1 && payments.length===starts.length && !interruptions.length);
  const [gap]=failed;
  assert.ok(gap.status===522 && gap.id===starts.length && gap.attempt.startsWith(plan.ids[7]+'-C-1/') &&
    !gap.tokens && !gap.responseIdSha256 && !gap.rejected && !flashPeak(gap.startedAtMs));
  assert.ok(Object.entries(starts.at(-1)).every(([k,v])=>gap[k]===v));
  verifyDispatches(starts.slice(0,-1),payments.filter(x=>x!==gap),plan.fingerprint);
  const known=Number(payments.reduce((s,p)=>s+(p.estimatedCny??0),0).toFixed(8));
  assert.ok(known===0.55860728 && gap.id===217 && json(old,'finished.json').closed===false);
  const paid=new Map(payments.filter(e=>e.responseIdSha256).map(e=>[e.responseIdSha256,e]));
  const historic=new Map([...lines(dev,'runs/replayed.jsonl'),...lines(dev,'runs/requests.jsonl')]
    .map(e=>[e.responseIdSha256,e]));
  const items=plan.ids.map((q,index)=>{
    const trial=prior.schedule.find(t=>t.condition==='C' && t.queryId===q);
    const pinned=ledger.attempts.find(a=>a.published && a.trial===trial.id);
    assert.equal(pinned.resultSha256,digest(dev,'runs/repeat-1/C',q+'.json'));
    assert.equal(pinned.traceSha256,digest(dev,'runs/traces',trial.id+'.jsonl'));
    const base=exchanges(readResult(join(dev,'runs'),q),historic,trial);
    const oldEvents=lines(dev,'runs/traces',trial.id+'.jsonl');
    const item={q,trial,base,oldEvents,question:questions.get(q),index};
    assert.equal(existsSync(join(old,'repeat-1/C',q+'.json')),index<7);
    const path=join(old,'attempts',trial.id);
    assert.equal(existsSync(path),index<=8);
    if(index===7 || index===8) {
      const attempts=readdirSync(path);
      assert.equal(attempts.length,1);
      const dir=join(path,attempts[0]);
      const part=readResult(dir,q);
      assert.ok(part.status==='failed' && part.usage.at(-1).type==='missing_usage');
      const h=json(dir,'branch.json').reused;
      const augmented=new Map([...historic,...paid]);
      item.restore=exchanges(part,augmented,trial).slice(h);
      item.offset=h;
      item.elapsed=part.elapsed_ms;
      assert.equal(item.restore.length,index===7?39:6);
    }
    return item;
  });
  return {items,known,gap,payments};
}

async function invoke({item,retrieval,apiKey,signal,onEvent,onReuse,restoring,pay,failedHash}) {
  let matched=0;
  const {result,info}=await maskedRun({item,settings,apiKey,signal,onEvent,onReuse,retrieval,
    send:async(url,o,i)=>{
      assert.ok(url.href==='https://api.deepseek.com/chat/completions' && o.redirect==='error' &&
        JSON.parse(o.body).max_tokens===4096);
      if(restoring && item.restore) {
        const j=i-item.offset;
        assert.ok(j>=0);
        if(j<item.restore.length) {
          const prev=item.restore[j];
          assert.equal(prev.hash,sha(o.body));
          matched++;
          return reply(prev.content,prev.usage,false);
        }
        if (j===item.restore.length && item.index===7) assert.equal(sha(o.body),failedHash);
      }
      return pay(url,o,i);
    }});
  if(restoring) assert.equal(matched,item.restore?.length??0);
  return {result,info};
}

async function check(ctx,retrieval) {
  for(const item of ctx.items.slice(7,9)) {
    const abort=new AbortController();
    let size=null, count=0;
    await invoke({item,retrieval,apiKey:'offline-only',signal:abort.signal,onEvent:()=>{},onReuse:()=>{},
      failedHash:ctx.gap.bodySha256,restoring:true,pay:async (url,o)=>{
        count++;
        size=Buffer.byteLength(o.body);
        abort.abort();
        throw new Error('Stop at the unavailable response');
      }});
    assert.ok(count===1 && size===(item.index===7?315322:79868));
    console.log('Retained',item.restore.length,'paid steps, next body bytes',size,
      item.index===7?'matches failed request':'never dispatched');
  }
}

const lock=join(out,'recovery.json');
const program='research/flash1214/resume_ablation.mjs';
const maxPhysical=(1048576+4*4096)/1e6;
const round=n=>Number(n.toFixed(8));

function snapshot(dir) {
  const paths=readdirSync(dir,{recursive:true,withFileTypes:true})
    .filter(e=>e.isFile()).map(e=>join(e.parentPath,e.name).slice(dir.length+1)).sort();
  return sha(paths.map(path=>path+'\t'+digest(dir,path)+'\n').join(''));
}

function registration(ctx) {
  return {
    planSha256:digest(out,'plan.json'),transportSha256:digest(root,program),
    originalRunsSha256:snapshot(old),originalWitnessSha256:digest(out,'send-witness.txt'),
    completed:7, inProgress:[{position:8,paidToolSteps:39},{position:9,paidToolSteps:6}],
    interruption:{physical:217,status:522,chargeCny:null,bodySha256:ctx.gap.bodySha256,bytes:315322},
    knownCny:ctx.known,temporaryReserveCny:0.80,concurrency:1,
    reason:'One gateway error ended the first batch. No grades opened. Two delayed balance readings agree within 0.02 CNY of priced usage. This is a cross-check, not proof of a zero charge.',
    procedure:'One manual continuation. Preserve all published outputs. Restore only matching tool responses on the two unfinished paths. Subtract their elapsed times. First resend the exact failed request, refuse a further unpriced call and keep all original limits, treatment, cohort and analysis.',
    reserve:'Before that send reserve 0.80 CNY for the gap (more than twice the measured request bytes at one input token per byte plus 65536 overhead tokens and maximum output). This is a working assumption corroborated by the balance, not a tokenizer bound. Reserve a full 1.06496 CNY for each new in-flight dispatch. After matching, the old charge interval is [0, (same prompt tokens + 4 * 4096)/1e6] at off-peak uncached prices.'
  };
}

function authorize(ctx) {
  const entry=json(lock);
  assert.deepEqual(entry,registration(ctx));
  for(const path of [rel+'/recovery.json',rel+'/plan.json',program,...Object.keys(plan.extraSources)]) {
    const data=execFileSync('git',['show','HEAD:'+path],{cwd:root,env:{PATH:process.env.PATH}});
    assert.equal(sha(data),digest(root,path));
  }
  assert.ok(ctx.known+entry.temporaryReserveCny<plan.budget.stopCny &&
    ctx.known+entry.temporaryReserveCny+maxPhysical<=plan.budget.hardCny);
  assert.ok((2*entry.interruption.bytes+65536+4*4096)/1e6<entry.temporaryReserveCny);
  assert.ok(!existsSync(join(out,'closure.json')) && !existsSync(join(out,'reviews')));
  return entry;
}

async function resume(ctx,retrieval) {
  const entry=authorize(ctx);
  const apiKey=process.env.DEEPSEEK_API_KEY?.trim();
  assert.ok(apiKey && !flashPeak(Date.now()));
  await check(ctx,retrieval);
  mkdirSync(join(out,'continuation'),{mode:0o700});
  mkdirSync(next,{mode:0o700});
  save(join(next,'manifest.json'),{recoverySha256:digest(lock),started:Date.now()});
  const j=await openEconomyJournal(next,false,true);
  const {stopCny,hardCny}=plan.budget;
  let reserve=entry.temporaryReserveCny, settled=0, mismatch=false, done=7;
  const high=()=>round(ctx.known+settled+reserve);
  const client=createFlashTransport({
    stopCny:stopCny-ctx.known,offPeakOnly:true,journal:{...j,onInterrupt:undefined,
      fingerprint:plan.fingerprint,hardCny:hardCny-ctx.known,
      onDispatch:d=>{
        assert.ok(!mismatch && high()<stopCny && high()+maxPhysical<=hardCny && !flashPeak(d.startedAtMs));
        if (d.id===1) assert.equal(d.bodySha256,ctx.gap.bodySha256);
        j.onDispatch(d);
      }},
    onAttempt:row=>{
      append(join(next,'requests.jsonl'),{...row,concurrency:1});
      mismatch=!(row.status===200 && row.fingerprint===plan.fingerprint &&
        row.responseIdSha256 && row.activeAtStart===1 && Number.isFinite(row.estimatedCny));
      if (!mismatch) {
        settled+=row.estimatedCny;
        if (row.id===1) {
          const bound=(row.tokens.prompt_tokens+4*4096)/1e6;
          assert.ok(bound>0 && bound<reserve && row.bodySha256===ctx.gap.bodySha256);
          reserve=bound;
        }
      }
      assert.ok(!mismatch && high()<=hardCny);
    }});
  try {
    for(const item of ctx.items.slice(7)) {
      const trial=item.trial;
      const timeoutMs=settings.timeoutMs-(item.elapsed??0);
      assert.ok(timeoutMs>0 && !mismatch);
      const {reused}=await runPairedTrial({trial,output:next,config:settings,record:async directory=>{
        const scope=trial.id+'/'+basename(directory);
        await recordTrial({trial,output:directory,config:{...settings,timeoutMs},question:item.question,
          run:async({signal,onEvent})=>{
            const {result,info}=await invoke({item,retrieval,apiKey,signal,onEvent,restoring:true,
              failedHash:ctx.gap.bodySha256,
              onReuse:r=>append(join(next,'replayed.jsonl'),{attempt:scope,...r}),
              pay:(url,o)=>client.fetch(url,o,scope)});
            save(join(directory,'branch.json'),info);
            return result;
          }});
      }});
      assert.ok(!mismatch && !reused);
      console.log('Closed',++done,'of',ctx.items.length,'combined cost upper',high());
    }
  } finally {
    const closed=done===ctx.items.length && !mismatch;
    save(join(next,'finished.json'),{recoverySha256:digest(lock),done,closed,...client.snapshot(),
      previousReserveCny:reserve,combinedUpperCny:mismatch?null:high()});
  }
}

async function replay(ctx,retrieval) {
  assert.deepEqual(json(lock),registration(ctx));
  const done=json(next,'finished.json');
  assert.ok(done.closed && done.done===24 && done.recoverySha256===digest(lock));
  const journal=await openEconomyJournal(next,true,true);
  verifyDispatches(journal.starts,journal.prior,plan.fingerprint);
  assert.ok(!journal.interruptions.length && journal.prior[0].bodySha256===ctx.gap.bodySha256);
  const paid=[...ctx.payments,...journal.prior], rows={};
  let cursor=0;
  async function worker() {
    while(cursor<ctx.items.length) {
      const item=ctx.items[cursor++];
      const {q,index,trial}=item;
      const dir=index<7?old:next;
      const expected=readResult(dir,q);
      const responses=expected.session_log.filter(e=>e.type==='assistant/message');
      const emitted=[],history=[],bodyHashes=[];
      const {result,info}=await invoke({item,retrieval,apiKey:'offline-only',restoring:false,
        signal:new AbortController().signal,onEvent:e=>emitted.push(e),onReuse:e=>history.push(e),
        pay:async (url,o,i)=>{
          const usage=expected.usage[i];
          bodyHashes.push([sha(usage.responseId),sha(o.body)]);
          return reply(responses[i].data.message.content,usage,
            i+1===expected.steps && expected.end_reason?.kind==='max-tokens');
        }});
      assert.ok(result.status===expected.status && result.steps===info.requests && result.steps===expected.steps);
      assert.ok((result.answer??'')===(expected.result[0]?.output??''));
      const prefix=trial.id+'/';
      assert.deepEqual(bodyHashes,paid.filter(x=>x.attempt.startsWith(prefix) && x.responseIdSha256)
        .map(x=>[x.responseIdSha256,x.bodySha256]));
      for(const leg of item.restore?[old,next]:[dir]) {
        assert.deepEqual(history,lines(leg,'replayed.jsonl').filter(x=>x.attempt.startsWith(prefix))
          .map(({attempt,...rest})=>rest));
      }
      const source=lines(dir,'traces',trial.id+'.jsonl');
      assert.ok(source[0].type==='start' && source[0].question===item.question && source.length===emitted.length+1);
      for (const [i,{timeMs,...event}] of source.slice(1).entries())
        assert.ok(sha(JSON.stringify(event))===sha(JSON.stringify(emitted[i])),'Event mismatch');
      const first=commonOpening(item.question,decisions(source),decisions(item.oldEvents));
      assert.equal(Boolean(first),info.split!==null);
      rows[q]={...info,first:first?{M:first.A,C:first.C}:null};
    }
  }
  await Promise.all([worker(),worker()]);
  const proof={planSha256:digest(out,'plan.json'),modelCalls:0,rows};
  // JS sorts numeric keys by integer value. Emit the original cohort order.
  const record='{\n  "planSha256": "'+proof.planSha256+'",\n  "modelCalls": 0,\n  "rows": {\n'+
    plan.ids.map(q=>'    '+JSON.stringify(q)+': '+JSON.stringify(rows[q],null,2).replaceAll('\n','\n    ')).join(',\n')+
    '\n  }\n}\n';
  const file=join(out,'replayed.json');
  if(existsSync(file)) assert.equal(bytes(file).toString(),record);
  else writeFileSync(file,record,{mode:0o600,flush:true,flag:'wx'});
  console.log('Verified all',plan.ids.length,'paths including',paid.length-1,
    'priced decisions; zero new model calls.');
}

async function main(){
  assert.ok(['--freeze','--check','--continue','--replay'].includes(action) && process.argv.length===3);
  const ctx=await inputs();
  const retrieval=retrievalBridge(settings.retrieval.baseUrl);
  await verifyRetrieval(retrieval,settings);
  if (action==='--continue') return resume(ctx,retrieval);
  if (action==='--replay') return replay(ctx,retrieval);
  await check(ctx,retrieval);
  if(action==='--freeze') {
    assert.ok(!existsSync(next) && !existsSync(join(out,'reviews')));
    save(lock,registration(ctx));
  }
}
main().catch(e=>{console.error(e.name,'line',e.stack?.match(/resume_ablation\.mjs:\d+/)?.[0]);process.exitCode=1;});
