// Pinned, one-arm transfer evaluation. The model has the question-only
// file, the local retrieval service and this run's history. There is no
// import of cached answers, old traces, evidence annotations or votes.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { basename, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { runHarnessTask, SYSTEM_PROMPT } from '../../src/runner.js';
import { questionMap, recordTrial, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';
import { runPairedTrial, verifyPublishedBatch } from '../../evaluation/run-pairs.mjs';
import { openEconomyJournal } from '../../evaluation/economy.mjs';
import { createFlashTransport, verifyDispatches, interruptedReserve, flashPeak } from '../../evaluation/flash-transport.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const path='artifacts/benchmark/iteration-v20';
const dir=join(root,path), runs=join(dir,'runs'), planFile=join(dir,'plan.json');
const baseline=join(root,'artifacts/benchmark/iteration-v18');
const prior=join(baseline,'stages/confirmation');
const source='22bc680b32e8f9a1eeddc0fd7386831cae48c989';
const parent='5d22e836fc57c7acb7825d7b0daa48364c6b72f3';
const driver='research/guided120/run.mjs';
const sha=data=>createHash('sha256').update(data).digest('hex');
const digest=(...p)=>sha(readFileSync(join(...p)));
const json=(...p)=>JSON.parse(readFileSync(join(...p)));
const lines=(...p)=>readFileSync(join(...p),'utf8').split('\n').filter(Boolean).map(x=>JSON.parse(x));
const git=(...args)=>execFileSync('git',args,{cwd:root,env:{PATH:process.env.PATH}});
const save=(file,row)=>writeFileSync(file,JSON.stringify(row,null,2)+'\n',{mode:0o600,flag:'wx',flush:true});
const append=(file,row)=>appendFileSync(file,JSON.stringify(row)+'\n',{mode:0o600,flush:true});

function settings() {
  const previous=json(prior,'plan.json'), study=json(baseline,'study.json');
  const ids=study.cohorts.confirmation;
  assert.equal(previous.questionSha256,digest(prior,'questions.jsonl'));
  assert.deepEqual(ids,previous.split.dev);
  assert.ok(ids.length===120 && new Set(ids).size===120 && previous.nodeVersion===process.version &&
    previous.systemPrompt===SYSTEM_PROMPT && previous.config.detector.flashProfile==='contrast');
  const config={...previous.config,detector:{flashProfile:'guided-v2',finalizeAtLimit:true}};
  const {agent}=config;
  assert.ok(agent.model==='deepseek-flash' && agent.provider==='deepseek' && agent.thinking==='disabled' &&
    agent.baseUrl==='https://api.deepseek.com' && agent.maxSteps===100 && agent.maxTokens===4096 &&
    agent.maxParallelToolCalls===4 && config.timeoutMs===900000 && config.retrieval.baseUrl==='http://127.0.0.1:8765');
  const files=[...new Set([...Object.keys(previous.sourceHashes),'package.json','evaluation/independent_reviews.py',
    ...readdirSync(join(root,'src')).filter(f=>f.endsWith('.js')).map(f=>'src/'+f)])].sort();
  const hashes=Object.fromEntries(files.map(f=>[f,digest(root,f)]));
  for (const f of files) assert.equal(sha(git('show',source+':'+f)),hashes[f],'changed '+f);
  assert.equal(git('rev-parse',source+'^').toString().trim(),parent);
  const schedule=previous.schedule.filter(t=>t.condition==='C');
  assert.deepEqual(schedule,ids.map(queryId=>({queryId,condition:'C',repeat:1,id:queryId+'-C-1'})));
  return {
    study:'Guided-v2 transfer to the existing 120 BrowseComp-Plus questions',
    branch:'antigravity/guided-v2-experiment',source,parent,registeredBeijing:'2026-12-15',
    cohort:'iteration-v18/stages/confirmation',previousPlanSha256:digest(prior,'plan.json'),
    studySha256:digest(baseline,'study.json'),questionSha256:previous.questionSha256,ids,
    nodeVersion:process.version,fingerprint:study.fingerprint,sourceHashes:hashes,
    driver,driverSha256:digest(root,driver),systemPrompt:SYSTEM_PROMPT,config,schedule,
    budget:{stopCny:11,hardCny:12.2,concurrency:3,offPeakOnly:true,reservePerDispatchCny:1.06496},
    pricingCnyPerMillion:{inputMiss:1,inputHit:.02,output:4},
    recovery:'One identical resend for a transient transport loss per dispatch. Up to three backoff retries for explicitly rejected rate-limited requests without usage. Each send is witnessed. Bound missing fees by same input at uncached rate and the 4096-token output cap. No outcome retries. Disable new dispatch on unpriced error, model drift or spend limit. Include every physical request.',
    comparison:'Retest, not a fresh holdout. Only G (guided-v2, native C in this isolated folder) runs now, from scratch. A (official) and C (contrast) use frozen v18 adjudication, costs and outcomes from parent. No claim of simultaneous randomization. No test-time tuning or plugin change.',
    analysis:{
      primary:'G versus C, all 120 pairs. Eligible for a follow-up only if no fewer correct in this sample and conservatively cheaper with upper 95% paired mean fee difference below zero. Report 25% savings as a separate threshold.',
      secondary:'G versus A with original practical target: no fewer correct in sample, at least 25% savings and upper 95% paired mean fee difference below zero. Never automatically promote.',
      methods:'Exact two-sided McNemar and paired percentile bootstrap (20000 resamples, seed 124003). Use G upper cost and comparator lower cost, show opposite bounds too. Describe time, turns on correct answers, tokens, tools, reminders, no-cache sensitivity. Exploratory for this fixed set.',
      closure:'All 120 required. Count genuine exhaustion wrong, including max output truncation. Aggregate all request prices, authenticate source and ledger, reconstruct sent bodies before any blind review. No missing or unresolved responses. No outcome-driven stopping.'
    },
    review:study.review,grading:'Only new G answers. Independent anonymized passes after sampling closes, adjudicate only disagreements. The agent receives no GT. Previously closed A/C labels remain immutable.'
  };
}

function bind(live) {
  const plan=json(planFile);
  assert.deepEqual(plan,settings());
  if(live) for(const f of [path+'/plan.json',driver])
    assert.equal(sha(git('show','HEAD:'+f)),digest(root,f));
  const questions=questionMap(lines(prior,'questions.jsonl'));
  assert.deepEqual([...questions.keys()],plan.ids);
  return {plan,questions};
}

function validateRequest(url,opts,question) {
  assert.ok(url.href==='https://api.deepseek.com/chat/completions' && opts.method==='POST' && opts.redirect==='error');
  const body=JSON.parse(opts.body);
  assert.ok(body.model==='deepseek-flash' && body.thinking.type==='disabled' && body.max_tokens===4096 &&
    body.messages.find(m=>m.role==='user')?.content===question && body.stream===false);
  assert.deepEqual(body.tools.map(t=>t.function.name).sort(),['get_document','search']);
}

// Check the real runner with synthetic decisions and no provider calls.
async function preflight({plan,questions},retrieval) {
  const question=questions.get(plan.ids[0]);
  let n=0;
  const result=await runHarnessTask({...plan.config.agent,mode:'C',apiKey:'offline-only',
    question,retrieval,detectorOptions:plan.config.detector,signal:AbortSignal.timeout(30000),
    onEvent:()=>{},fetchImpl:async (url,o)=>{
      validateRequest(url,o,question);
      assert.ok(++n<=2);
      const message=n===1?{tool_calls:[{id:'demo',type:'function',function:{
        name:'search',arguments:JSON.stringify({query:'museum'})}}]}:{content:'offline test'};
      return Response.json({id:'local'+n,model:plan.config.agent.model,
        choices:[{message,finish_reason:n===1?'tool_calls':'stop'}],
        usage:{prompt_tokens:100,completion_tokens:12,prompt_cache_hit_tokens:0}});
    }});
  assert.ok(result.status==='completed' && n===2);
  console.log('Preflight passed. 120 verified questions, native guided-v2 and local BM25. No provider calls.');
}

async function run({plan,questions},retrieval) {
  const {stopCny,hardCny,concurrency,offPeakOnly}=plan.budget;
  assert.ok(!existsSync(runs) && !existsSync(join(dir,'closure.json')) && !flashPeak(Date.now()));
  // Read a pipe, not argv or a project file. The adapter receives a placeholder.
  // Only attach the credential after validating the destination and request.
  const credential=readFileSync(0,'utf8').trim();
  assert.ok(/^sk-[a-zA-Z0-9_-]+$/.test(credential));
  mkdirSync(runs,{mode:0o700});
  save(join(runs,'manifest.json'),{planSha256:digest(planFile),startedAtMs:Date.now()});
  const journal=await openEconomyJournal(runs,false,false);
  let halted=false, position=0,done=0;
  const client=createFlashTransport({stopCny,offPeakOnly,
    journal:{...journal,hardCny,fingerprint:plan.fingerprint,queueForReserve:true},
    onAttempt:e=>append(join(runs,'requests.jsonl'),{...e,concurrency,at:Date.now()}),
    fetchImpl:(u,o)=>{
      assert.equal(u.href,'https://api.deepseek.com/chat/completions');
      return fetch(u,{...o,headers:{Authorization:'Bearer '+credential,'Content-Type':'application/json'},redirect:'error'});
    }});
  async function worker(end) {
    while(!halted && position<end) {
      const trial=plan.schedule[position++];
      const question=questions.get(trial.queryId);
      try {
        const {reused}=await runPairedTrial({trial,output:runs,config:plan.config,record:async directory=>{
          const scope=trial.id+'/'+basename(directory);
          await recordTrial({trial,question,config:plan.config,output:directory,
            run:({signal,onEvent})=>runHarnessTask({...plan.config.agent,apiKey:'transport-only',mode:'C',
              question,detectorOptions:plan.config.detector,signal,onEvent,retrieval,
              fetchImpl:(url,o)=>{
                if(halted) throw new Error('Another trial stopped');
                validateRequest(url,o,question);
                return client.fetch(url,o,scope);
              }})});
        }});
        assert.equal(reused,false);
        const snap=client.snapshot();
        console.log('Done',++done,'of',plan.ids.length,'API decisions',snap.attempts,'upper CNY',snap.estimatedCny.toFixed(6));
      } catch (e) {
        halted=true;
        console.error('Stopped at position',plan.schedule.indexOf(trial)+1,e.name);
      }
    }
  }
  // The first paid question is part of the frozen study. Check the model
  // fingerprint before launching the other workers. Never run a paid pilot.
  await worker(1);
  if(!halted) await Promise.all(Array.from({length:concurrency},()=>worker(plan.ids.length)));
  const snap=client.snapshot();
  const finished=done===plan.ids.length && !halted && !snap.stopped && snap.estimatedCny<=hardCny;
  save(join(runs,'finished.json'),{planSha256:digest(planFile),closed:finished,done,endedAtMs:Date.now(),...snap});
  assert.ok(finished,'Sampling interrupted. Inspect the sealed journal. Do not start another batch.');
  await verifyPublishedBatch(runs,plan);
  const final=await openEconomyJournal(runs,true,false);
  verifyDispatches(final.starts,final.prior,plan.fingerprint);
  const unknown=interruptedReserve(final.interruptions,final.prior);
  const amount=final.prior.reduce((a,b)=>a+b.estimatedCny,0);
  assert.ok(Math.abs(amount+unknown-snap.estimatedCny)<1e-7);
  console.log('Sampling complete. Physical sends',final.starts.length+final.interruptions.length,
    'known CNY',amount.toFixed(8),'upper CNY',(amount+unknown).toFixed(8));
}

async function main() {
  const action=process.argv[2];
  assert.ok(process.argv.length===3 && ['--freeze','--check','--run'].includes(action));
  if(action==='--freeze') {
    mkdirSync(dir,{recursive:true,mode:0o700});
    assert.ok(!existsSync(runs));
    save(planFile,settings());
    return;
  }
  const input=bind(action==='--run');
  const retrieval=retrievalBridge(input.plan.config.retrieval.baseUrl);
  await verifyRetrieval(retrieval,input.plan.config);
  if(action==='--check') await preflight(input,retrieval);
  else await run(input,retrieval);
}

main().catch(e=>{
  console.error('Guided study stopped',e.name,e.code??'',e.stack?.match(/run\.mjs:\d+:\d+/)?.[0]??'preflight');
  process.exitCode=1;
});
