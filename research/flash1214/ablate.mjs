// A follow-up on development data only. C is the original contrast profile.
// M uses exactly the same DSH runner but the Flash adapter never sends its
// progress notices. The local shadow detector still generates the suggestions.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { appendFileSync, mkdirSync, readFileSync, writeFileSync, existsSync } from 'node:fs';
import { join, resolve, basename } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { runHarnessTask, SYSTEM_PROMPT } from '../../src/runner.js';
import { recordTrial, questionMap, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';
import { runPairedTrial } from '../../evaluation/run-pairs.mjs';
import { createFlashTransport, verifyDispatches, interruptedReserve } from '../../evaluation/flash-transport.mjs';
import { openEconomyJournal } from '../../evaluation/economy.mjs';
import { reply } from './replay-trial.mjs';
import { decisions, commonOpening } from './notice_effects.mjs';

const ROOT = fileURLToPath(new URL('../../', import.meta.url));
const dirs = 'artifacts/benchmark';
const original = join(ROOT, dirs, 'iteration-v18/stages/screen1');
const folder = join(ROOT, dirs, 'iteration-v19');
const runs = join(folder, 'runs');
const planFile = join(folder, 'plan.json');
const json = path => JSON.parse(readFileSync(path, 'utf8'));
const lines = path => readFileSync(path, 'utf8').split('\n').filter(Boolean).map(x=>JSON.parse(x));
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const digest = file => sha(readFileSync(file));
const fresh = (file,object) => writeFileSync(file,JSON.stringify(object,null,2)+'\n',
  {flag:'wx',mode:0o600,flush:true});
const log = (file,object) => appendFileSync(file, JSON.stringify(object)+'\n',{mode:0o600,flush:true});

export function omitGuidance(body, notices) {
  if (!notices.length) return body;
  const data=JSON.parse(body);
  // Never match on a keyword. Keep the original question, system prompt,
  // tool messages, budget notice, and every other request field unchanged.
  let index=0, userSeen=false;
  data.messages=data.messages.filter(m=>{
    if (m.role!=='user') return true;
    if (!userSeen) { userSeen=true; return true; }
    if (index===notices.length || m.content!==notices[index]) return true;
    index++;
    return false;
  });
  if (index!==notices.length) throw new Error('Guidance event/message mismatch');
  return JSON.stringify(data);
}

// Prove the common prefix by comparing every complete outgoing body. Check
// even the *unmasked* first divergent body against the old paid request.
// After divergence there is never a fallback to a historical response.
export function junction({base,send,onReuse}) {
  const notices=[];
  let cursor=0, split=null;
  return {
    watch(event) {
      if (event.type!=='reminder') return;
      assert.ok(event.source==='progress-repeat-reminder' && event.message && notices.length<2);
      notices.push(event.message);
    },
    async request(url,options) {
      const i=cursor++, body=omitGuidance(options.body,notices);
      if (split===null) {
        const prev=base[i];
        if (!prev || prev.hash!==sha(options.body)) throw new Error('Unexpected difference before intervention');
        if (!notices.length) {
          // A final response is eligible only as an offline identity check
          // on an entirely identical path. It cannot become a paid prompt.
          if (i<base.length-1 && !prev.content.some(b=>b.type==='tool-call'))
            throw new Error('Only tool decisions may be shared before a split');
          onReuse({index:i+1,bodySha256:prev.hash,responseIdSha256:sha(prev.usage.responseId)});
          return reply(prev.content, prev.usage, prev.truncated);
        }
        assert.ok(sha(body)!==prev.hash && notices.length===1);
        split=i+1;
      }
      return send(url,{...options,body},i);
    },
    info:()=>({split,masked:notices.length,requests:cursor,reused:split===null?cursor:split-1})
  };
}

function config(action) {
  const plan=json(planFile);
  const originalPlan=json(join(original,'plan.json'));
  const ledger=json(join(original,'closure.json'));
  assert.deepEqual(plan.ids,originalPlan.split.dev);
  assert.equal(plan.ids.length,24);
  assert.equal(new Set(plan.ids).size,24);
  assert.equal(plan.sourceStage,'iteration-v18/stages/screen1');
  assert.deepEqual(plan.budget,{stopCny:1.5,hardCny:2.6,concurrency:2,offPeakOnly:true});
  assert.equal(plan.node,process.version);
  assert.ok(originalPlan.config.agent.baseUrl==='https://api.deepseek.com' &&
    originalPlan.config.agent.model==='deepseek-flash' && originalPlan.config.detector.flashProfile==='contrast' &&
    originalPlan.config.agent.maxSteps===100 && originalPlan.config.timeoutMs===900000 &&
    originalPlan.systemPrompt===SYSTEM_PROMPT);
  assert.equal(ledger.planSha256,digest(join(original,'plan.json')));
  assert.equal(digest(join(original,'closure.json')),plan.sourceClosure);
  assert.equal(digest(join(original,'questions.jsonl')),originalPlan.questionSha256);
  assert.equal(digest(join(original,'runs/requests.jsonl')),ledger.ledgerSha256);
  assert.equal(digest(join(original,'runs/replayed.jsonl')),ledger.reusedLogSha256);
  for (const [file,expected] of Object.entries({...originalPlan.sourceHashes,...plan.extraSources}))
    assert.equal(digest(join(ROOT,file)),expected,'Source changed: '+file);
  if (action==='--run') {
    const gitPlan=execFileSync('git',['show','HEAD:artifacts/benchmark/iteration-v19/plan.json'],{cwd:ROOT,env:{PATH:process.env.PATH}});
    assert.equal(sha(gitPlan),digest(planFile));
    for (const file of Object.keys(plan.extraSources))
      assert.equal(sha(execFileSync('git',['show','HEAD:'+file],{cwd:ROOT,env:{PATH:process.env.PATH}})),plan.extraSources[file]);
  }
  const questions=questionMap(lines(join(original,'questions.jsonl')));
  assert.deepEqual([...questions.keys()],plan.ids);
  const receipts=new Map([...lines(join(original,'runs/replayed.jsonl')),...lines(join(original,'runs/requests.jsonl'))]
    .map(x=>[x.responseIdSha256,x]));
  const inputs=plan.ids.map(q=>{
    const trial=originalPlan.schedule.find(t=>t.condition==='C' && t.queryId===q);
    const record=ledger.attempts.find(a=>a.published && a.trial===trial.id);
    const location=join(original,'runs/repeat-1/C',q+'.json');
    const trace=join(original,'runs/traces',trial.id+'.jsonl');
    assert.ok(record.resultSha256===digest(location) && record.traceSha256===digest(trace));
    const saved=json(location);
    const responses=saved.session_log.filter(x=>x.type==='assistant/message');
    assert.ok(responses.length===saved.steps && saved.usage.length===saved.steps);
    const base=saved.usage.map((usage,i)=>{
      const previous=receipts.get(sha(usage.responseId));
      assert.ok(previous?.attempt.startsWith(trial.id+'/') && usage.systemFingerprint===plan.fingerprint);
      return {usage,hash:previous.bodySha256,content:responses[i].data.message.content,
        truncated:i+1===saved.steps && saved.end_reason?.kind==='max-tokens'};
    });
    return {q,trial,base,question:questions.get(q),oldEvents:lines(trace)};
  });
  return {plan,inputs,settings:originalPlan.config};
}

export async function maskedRun({item,settings,retrieval,send,onReuse,apiKey,signal,onEvent}) {
  const mask=junction({base:item.base,send,onReuse});
  const result=await runHarnessTask({...settings.agent,apiKey,mode:'C',question:item.question,
    detectorOptions:settings.detector,signal,retrieval,fetchImpl:mask.request,
    onEvent:e=>{mask.watch(e);onEvent(e);}});
  return {result,info:mask.info()};
}

async function run({plan,inputs,settings},retrieval) {
  const apiKey=process.env.DEEPSEEK_API_KEY?.trim();
  if (!apiKey || existsSync(join(folder,'closure.json'))) throw new Error('Not a new funded study');
  // Exclusive one-shot run. A transport failure cannot trigger a second batch.
  mkdirSync(runs,{mode:0o700});
  fresh(join(runs,'manifest.json'),{planSha256:digest(planFile),started:Date.now()});
  const journal=await openEconomyJournal(runs,false,true);
  const {stopCny,hardCny,concurrency,offPeakOnly}=plan.budget;
  const client=createFlashTransport({stopCny,offPeakOnly,journal:{...journal,
    fingerprint:plan.fingerprint,hardCny,queueForReserve:true},
    onAttempt:row=>log(join(runs,'requests.jsonl'),{...row,concurrency})});
  let pos=0,done=0,halt=false;
  async function worker() {
    while (pos<inputs.length && !halt) {
      const item=inputs[pos++];
      const {trial,question}=item;
      try {
        await runPairedTrial({trial,output:runs,config:settings,record:async directory=>{
          const scope=trial.id+'/'+basename(directory);
          await recordTrial({trial,question,output:directory,config:settings,
            run:async ({signal,onEvent})=>{
              const {result,info}=await maskedRun({item,settings,apiKey,retrieval,signal,onEvent,
                onReuse:row=>log(join(runs,'replayed.jsonl'),{attempt:scope,...row}),
                send:(url,opts)=>{
                  if (halt || url.href!=='https://api.deepseek.com/chat/completions' ||
                      opts.redirect!=='error' || JSON.parse(opts.body).max_tokens!==4096)
                    throw new Error('Stopped or unregistered dispatch');
                  return client.fetch(url,opts,scope);
                }});
              fresh(join(directory,'branch.json'),info);
              return result;
            }});
        }});
        done++;
        console.log('Closed',done,'/',inputs.length,'new HTTP decisions',client.snapshot().attempts,
          'new upper CNY',client.snapshot().estimatedCny.toFixed(6));
      } catch {
        halt=true;
        throw new Error('A trial stopped. Inspect local receipts before any other work.');
      }
    }
  }
  const ended=await Promise.allSettled(Array.from({length:concurrency},worker));
  const closed=ended.every(w=>w.status==='fulfilled') && done===inputs.length;
  fresh(join(runs,'finished.json'),{planSha256:digest(planFile),closed,done,...client.snapshot()});
  if(!closed) throw new Error('Batch terminated. No automatic restart.');
}

// Offline only. Reconstruct requests with BM25 and saved responses. During
// preflight, end each path immediately before the first changed model call.
async function compare({plan,inputs,settings},retrieval,preflight) {
  const rows={};
  let index=0;
  const journal=preflight ? null : await openEconomyJournal(runs,true,true);
  const paid=journal?.prior??[];
  if (!preflight) {
    const finished=json(join(runs,'finished.json'));
    assert.ok(finished.closed && finished.done===inputs.length && finished.planSha256===digest(planFile));
    verifyDispatches(journal.starts,paid,plan.fingerprint);
    interruptedReserve(journal.interruptions,paid);
  }
  const reused=preflight ? [] : lines(join(runs,'replayed.jsonl'));
  async function worker(){
    while (index<inputs.length) {
      const item=inputs[index++];
      const {q,trial}=item;
      const expected=preflight?null:json(join(runs,'repeat-1/C',q+'.json'));
      const responses=expected?.session_log.filter(e=>e.type==='assistant/message');
      let halted=false;
      const emitted=[],history=[],bodyHashes=[];
      const controller=new AbortController();
      const {result,info}=await maskedRun({item,settings,apiKey:'local-only',retrieval,
        signal:controller.signal,onEvent:e=>emitted.push(e),onReuse:e=>history.push(e),
        send:async (url,o,i)=>{
          if(preflight) {
            halted=true;
            controller.abort();
            throw new Error('End of local prefix');
          }
          const usage=expected.usage[i];
          bodyHashes.push([sha(usage.responseId),sha(o.body)]);
          return reply(responses[i].data.message.content,usage,
            i+1===expected.steps && expected.end_reason?.kind==='max-tokens');
        }});
      if (preflight) {
        assert.ok(halted ? info.split===info.requests :
          info.split===null && result.status==='completed' && result.steps===item.base.length);
        rows[q]=info;
        continue;
      }
      assert.ok(result.status===expected.status && result.steps===info.requests && result.steps===expected.steps);
      assert.ok((result.answer??'')===(expected.result[0]?.output??''));
      const prefix=trial.id+'/';
      assert.deepEqual(bodyHashes,paid.filter(x=>x.attempt.startsWith(prefix) && x.responseIdSha256)
        .map(x=>[x.responseIdSha256,x.bodySha256]));
      assert.deepEqual(history,reused.filter(x=>x.attempt.startsWith(prefix)).map(({attempt,...rest})=>rest));
      const source=lines(join(runs,'traces',trial.id+'.jsonl'));
      assert.ok(source[0].type==='start' && source[0].question===item.question &&
        source.length===emitted.length+1);
      for (const [i,{timeMs,...event}] of source.slice(1).entries())
        assert.ok(sha(JSON.stringify(event))===sha(JSON.stringify(emitted[i])),'Event mismatch');
      const first=commonOpening(item.question,decisions(source),decisions(item.oldEvents));
      assert.equal(Boolean(first),info.split!==null);
      rows[q]={...info,first:first ? {M:first.A,C:first.C}:null};
    }
  }
  await Promise.all([worker(),worker()]);
  const total=Object.values(rows).reduce((s,x)=>s+x.reused,0);
  const changed=Object.values(rows).filter(r=>r.split!==null).length;
  console.log('Checked',inputs.length,'paths;',changed,'changed at the first reminder;',total,'identical requests; zero model calls.');
  if (!preflight) {
    const record={planSha256:digest(planFile),modelCalls:0,
      rows:Object.fromEntries(plan.ids.map(q=>[q,rows[q]]))};
    const file=join(folder,'replayed.json');
    if(existsSync(file)) assert.deepEqual(json(file),record);
    else fresh(file,record);
  }
}

async function main() {
  const action=process.argv[2];
  assert.ok(['--check','--run','--replay'].includes(action) && process.argv.length===3);
  const locked=config(action);
  const retrieval=retrievalBridge(locked.settings.retrieval.baseUrl);
  await verifyRetrieval(retrieval,locked.settings);
  if (action==='--run') await run(locked,retrieval);
  else await compare(locked,retrieval,action==='--check');
}

if(process.argv[1] && pathToFileURL(resolve(process.argv[1])).href===import.meta.url) {
  main().catch(e=>{console.error('Ablation failed:',e?.code??e?.name,'at',e?.stack?.split('\n')
    .filter(line=>line.includes('ablate.mjs:'))[0]?.match(/ablate\.mjs:\d+:\d+/)?.[0]??'preflight');process.exitCode=1;});
}
