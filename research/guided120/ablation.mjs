// A new run per (arm, question). M only masks progress notices on the wire.
// Sampling does not import grading, prior responses, evidence labels or reference answers.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { basename, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { runHarnessTask, SYSTEM_PROMPT } from '../../src/runner.js';
import { recordTrial, questionMap, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';
import { runPairedTrial } from '../../evaluation/run-pairs.mjs';
import { createFlashTransport, flashPeak } from '../../evaluation/flash-transport.mjs';
import { openEconomyJournal } from '../../evaluation/economy.mjs';
import { omitGuidance } from '../flash1214/ablate.mjs';

export const root=fileURLToPath(new URL('../../',import.meta.url));
const folder='artifacts/benchmark/iteration-v21', runner='research/guided120/ablation.mjs';
export const out=join(root,folder), planFile=join(out,'plan.json');
export const original=join(root,'artifacts/benchmark/iteration-v18/stages/screen1');
const mainStudy=join(root,'artifacts/benchmark/iteration-v20/plan.json');
export const sha=data=>createHash('sha256').update(data).digest('hex');
export const digest=f=>sha(readFileSync(f));
export const json=f=>JSON.parse(readFileSync(f));
export const lines=f=>readFileSync(f,'utf8').split('\n').filter(Boolean).map(x=>JSON.parse(x));
export const save=(p,x)=>writeFileSync(p,JSON.stringify(x,null,2)+'\n',{mode:0o600,flag:'wx',flush:true});
const log=(p,x)=>appendFileSync(p,JSON.stringify(x)+'\n',{mode:0o600,flush:true});
export const arms=['G','M'];
export const trialFor=queryId=>({queryId,condition:'C',repeat:1,id:queryId+'-C-1'});
const git=f=>execFileSync('git',['show',f],{cwd:root,env:{PATH:process.env.PATH}});
export function settings() {
  const main=json(mainStudy), dev=json(join(original,'plan.json'));
  const previous=join(root,'artifacts/benchmark/iteration-v19/plan.json');
  const ids=dev.split.dev;
  assert.deepEqual(ids,json(previous).ids);
  assert.equal(ids.length,24);
  assert.ok(new Set(ids).size===24 && !ids.some(q=>main.ids.includes(q)));
  assert.equal(main.source,'22bc680b32e8f9a1eeddc0fd7386831cae48c989');
  assert.equal(main.nodeVersion,process.version);
  assert.equal(main.systemPrompt,SYSTEM_PROMPT);
  assert.deepEqual(main.config.detector,{flashProfile:'guided-v2',finalizeAtLimit:true});
  assert.equal(dev.questionSha256,digest(join(original,'questions.jsonl')));
  assert.equal(main.config.agent.baseUrl,'https://api.deepseek.com');
  assert.equal(main.config.agent.model,'deepseek-flash');
  assert.equal(main.config.agent.maxTokens,4096);
  assert.equal(main.config.agent.maxSteps,100);
  assert.equal(main.config.timeoutMs,900000);
  assert.equal(main.config.retrieval.baseUrl,'http://127.0.0.1:8765');
  for (const [p,h] of Object.entries(main.sourceHashes)) assert.equal(digest(join(root,p)),h);
  const extra=[runner,'research/flash1214/ablate.mjs','research/flash1214/notice_effects.mjs'];
  return {study:'Native guided-v2 regular reminder ablation, development only',dateBeijing:'2026-12-16',
    profileSource:main.source,mainPlanSha256:digest(mainStudy),sourceDevPlanSha256:digest(join(original,'plan.json')),
    earlierAblationPlanSha256:digest(previous),questionSha256:dev.questionSha256,ids,
    node:process.version,fingerprint:main.fingerprint,review:main.review,config:main.config,
    pricingCnyPerMillion:main.pricingCnyPerMillion,systemPrompt:SYSTEM_PROMPT,
    extraSources:Object.fromEntries(extra.map(name=>[name,digest(join(root,name))])),
    arms:{G:'Unmodified guided-v2. Send regular notices.',M:'Same guided-v2 with only progress-repeat-reminder messages omitted before sending.'},
    design:'Two independent fresh sessions per question, native condition C in separate folders. No replay, sharing or reuse during sampling. Keep compression, early refusal guard, verification after zero searches, last-step instructions and detector in both. No answer or guidance labels provided.',
    schedule:ids.map((q,i)=>({queryId:q,order:i%2?['M','G']:['G','M']})),
    budget:{perArmCny:1.5,totalCny:2,concurrency:2,offPeakOnly:true},
    dispatch:'Both arms of one question concurrently. Alternate launch order. Before each request reserve uncached UTF-8 bytes plus formatting allowance and maximum output. Wait for outstanding costs if necessary. One logged identical resend on recoverable transport failure when funded. Rate rejections follow client backoff. Stop before an unfunded request, on unpriced loss, backend drift or terminal error. Never redraw answers.',
    analysis:'No model selection. Report paired correctness, cost including failed attempts, decisions and actions. If all 24 pairs close, report exact two-sided McNemar and paired percentile bootstrap for cost, 20000 draws, seed 124003. Results describe development only. Never pool with the main 120.',
    stop:'If stopped, seal and report paid attempts and unpaired work separately. Descriptive complete pairs only in original order. Real budget exhaustion counts wrong. Do not score unsampled answers. No outcome-dependent stops.',
    grading:'After closure and local replay only. Shuffle and rekey both arms together, deduplicate identical answers within each question. Two independent blind judges. Fresh adjudication for conflicts only.'};
}

export function lock(live=false) {
  const plan=json(planFile);
  assert.deepEqual(plan,settings());
  if(live) for(const p of [folder+'/plan.json','artifacts/benchmark/iteration-v20/plan.json',...Object.keys(plan.extraSources)])
    assert.equal(sha(git('HEAD:'+p)),digest(join(root,p)));
  const rows=lines(join(original,'questions.jsonl'));
  assert.ok(rows.every(v=>Object.keys(v).sort().join(',')==='query,query_id'));
  const qs=questionMap(rows);
  assert.deepEqual([...qs.keys()],plan.ids);
  return {plan,qs};
}

export async function task({arm,question,plan,retrieval,send,signal,onEvent=()=>{}}) {
  const notices=[];
  let decisions=0,first=0,affected=0;
  const result=await runHarnessTask({...plan.config.agent,mode:'C',question,retrieval,
    detectorOptions:plan.config.detector,apiKey:'transport-only',signal,
    onEvent:e=>{
      if(e.type==='reminder') {
        assert.ok(e.source==='progress-repeat-reminder' && e.message);
        notices.push(e.message);
      }
      onEvent(e);
    },
    fetchImpl:(u,o)=>{
      assert.ok(arms.includes(arm) && u.href==='https://api.deepseek.com/chat/completions' &&
        o.redirect==='error' && o.method==='POST');
      const data=JSON.parse(o.body);
      assert.ok(data.model==='deepseek-flash' && data.thinking.type==='disabled' && data.max_tokens===4096 &&
        data.stream===false && data.messages.find(m=>m.role==='user').content===question);
      assert.deepEqual(data.tools.map(t=>t.function.name).sort(),['get_document','search']);
      const omitted=omitGuidance(o.body,notices);
      assert.equal(JSON.parse(omitted).messages.length,data.messages.length-notices.length);
      const body=arm==='M'?omitted:o.body;
      decisions++;
      if(notices.length) {
        first ||= decisions;
        assert.notEqual(sha(o.body),sha(omitted));
        if(arm==='M') affected++;
      }
      return send(u,{...o,body});
    }});
  return {result,info:{arm,decisions,first,generated:notices.length,
    visible:arm==='G'?notices.length:0,affected}};
}

// This local preflight uses a refusal, artificial parallel searches and synthetic replies.
// Both paths must differ only by the progress notices, retaining the independent guards.
export async function preflight(plan) {
  const captures={};
  for(const arm of arms) {
    const bodies=[], events=[];
    const {result,info}=await task({arm,plan,question:'Which sample exhibit opened in spring?',
      onEvent:e=>events.push(e),
      retrieval:{search:async()=>[{docid:'sample',snippet:'A public gallery in spring. '.repeat(65)}],
        getDocument:async()=>null},
      send:async(_,o)=>{
        bodies.push(JSON.parse(o.body));
        const i=bodies.length;
        const message=i===1?{content:'A candidate.'}:i<7?{tool_calls:[{type:'function',id:'offline'+i,
          function:{name:'search',arguments:JSON.stringify({query:'sample '+i})}}]}:{content:'Sample [sample]'};
        return Response.json({id:'offline-'+i,model:'deepseek-flash',choices:[{message,finish_reason:message.tool_calls?'tool_calls':'stop'}],
          usage:{prompt_tokens:10,completion_tokens:4,prompt_cache_hit_tokens:0}});
      }});
    assert.ok(result.status==='completed' && bodies.length===7 && info.generated>0 && info.visible===(arm==='M'?0:info.generated));
    assert.equal(events.filter(e=>e.type==='zero_search_guard').length,1);
    captures[arm]={bodies,events};
  }
  const active=[];
  for(const [i,b] of captures.G.bodies.entries()) {
    const known=b.messages.filter(m=>m.role==='user' && captures.G.events.some(e=>e.type==='reminder' && e.message===m.content));
    active.push(known.length);
    assert.deepEqual(JSON.parse(omitGuidance(JSON.stringify(b),known.map(m=>m.content))),captures.M.bodies[i]);
  }
  assert.ok(active.some(n=>n>0));
  console.log('Both native sessions passed the synthetic isolation check without model calls.');
}

export function reserveFor(body) {
  const tokens=Buffer.byteLength(body)+4096+64*JSON.parse(body).messages.length;
  return (Math.min(tokens,1048576)+4*4096)/1e6;
}

async function run({plan,qs},retrieval) {
  assert.ok(!existsSync(join(out,'started.json')) && !flashPeak(Date.now()));
  const secret=readFileSync(0,'utf8').trim();
  assert.ok(/^sk-[a-zA-Z0-9_-]+$/.test(secret));
  const {totalCny,perArmCny}=plan.budget;
  const paid={G:0,M:0},pending={G:0,M:0},unknownReserve={G:0,M:0},clients={};
  const sum=o=>o.G+o.M;
  const fits=(k,n)=>sum(paid)+sum(pending)+n<=totalCny && paid[k]+pending[k]+n<=perArmCny;
  let reason=null;
  const stop=why=>{reason ||= why;throw new Error('Sampling stopped');};
  save(join(out,'started.json'),{planSha256:digest(planFile),startedAtMs:Date.now()});
  for(const k of arms) {
    const runs=join(out,k,'runs');
    mkdirSync(runs,{mode:0o700,recursive:true});
    const j=await openEconomyJournal(runs,false,false);
    const client=createFlashTransport({stopCny:perArmCny,offPeakOnly:true,
      journal:{...j,fingerprint:plan.fingerprint,onDispatch:x=>{
        if(reason) stop(reason);
        j.onDispatch(x);
      },onInterrupt:x=>{
        if(reason) stop(reason);
        const n=pending[k];
        if(!fits(k,n)) stop('unfunded-retry');
        pending[k]+=n;
        j.onInterrupt(x);
      }},
      onAttempt:r=>{
        const amount=r.estimatedCny+(r.extraChargeUpperCny??0);
        if(r.estimatedCny==null || !Number.isFinite(amount)) {
          unknownReserve[k]+=pending[k];
          reason ||= 'unpriced-request';
        } else {
          paid[k]+=amount;
          if(amount>pending[k]+1e-10) reason ||= 'reserve-exceeded';
          if(r.status!==429 && (r.status!==200 || r.model!=='deepseek-flash' ||
             r.fingerprint!==plan.fingerprint || !r.responseIdSha256)) reason ||= 'provider-error';
        }
        log(join(runs,'requests.jsonl'),{...r,reservedCny:pending[k],at:Date.now()});
      },
      fetchImpl:(url,options)=>{
        assert.equal(url.href,'https://api.deepseek.com/chat/completions');
        return fetch(url,{...options,headers:{Authorization:'Bearer '+secret,'Content-Type':'application/json'},redirect:'error'});
      }});
    clients[k]={runs,client,async send(url,opts,scope){
      const n=reserveFor(opts.body);
      while(!reason && !fits(k,n) && pending[k==='G'?'M':'G']>0)
        await delay(50,undefined,{signal:opts.signal});
      if(reason || !fits(k,n)) stop('budget');
      assert.equal(pending[k],0);
      pending[k]=n;
      try {return await client.fetch(url,opts,scope);}
      finally {pending[k]=0;}
    }};
  }
  const completed=[];
  async function session(k,trial) {
    const {runs,send}=clients[k], question=qs.get(trial.queryId);
    try {
      const r=await runPairedTrial({trial,output:runs,config:plan.config,record:async current=>{
        const scope=trial.id+'/'+basename(current);
        await recordTrial({trial,question,output:current,config:plan.config,run:async({signal,onEvent})=>{
          const {result,info}=await task({arm:k,question,plan,retrieval,signal,onEvent,
            send:(url,opts)=>send(url,opts,scope)});
          save(join(current,'mask.json'),info);
          return result;
        }});
      }});
      assert.ok(!r.reused);
      completed.push(k+'/'+trial.queryId);
    } catch { reason ||= 'terminal-error'; }
  }
  let paired=0;
  for(const {queryId,order} of plan.schedule) {
    const trial=trialFor(queryId);
    await Promise.all(order.map(k=>session(k,trial)));
    if(arms.every(k=>completed.includes(k+'/'+queryId))) paired++;
    console.log('Closed pairs',paired,'/ 24, independent trials',completed.length,
      'accounted CNY',sum(paid).toFixed(6),'unpriced reserve',sum(unknownReserve).toFixed(6),
      'sends before gateway retries',arms.map(k=>clients[k].client.snapshot().attempts).join('/'));
    if(reason) break;
  }
  const states=Object.fromEntries(arms.map(k=>[k,clients[k].client.snapshot()]));
  save(join(out,'finished.json'),{planSha256:digest(planFile),completed,paired,
    endedAtMs:Date.now(),reason,paid,unknownReserve,states});
  console.log('Sampling ended:',reason??'complete',paired,'pairs');
  if(reason && reason!=='budget') process.exitCode=1;
}
async function main() {
  const action=process.argv[2];
  assert.ok(process.argv.length===3 && ['--freeze','--check','--run'].includes(action));
  if(action==='--freeze') {
    assert.ok(!existsSync(join(out,'started.json')));
    mkdirSync(out,{recursive:true,mode:0o700});
    save(planFile,settings());
    return;
  }
  const data=lock(action==='--run');
  const retrieval=retrievalBridge(data.plan.config.retrieval.baseUrl);
  await verifyRetrieval(retrieval,data.plan.config);
  await preflight(data.plan);
  if(action==='--run') await run(data,retrieval);
}
if(process.argv[1] && pathToFileURL(resolve(process.argv[1])).href===import.meta.url)
  main().catch(e=>{console.error('Stopped:',e.name,e.code??'',e.stack?.match(/ablation\.mjs:\d+:\d+/)?.[0]);process.exitCode=1;});
