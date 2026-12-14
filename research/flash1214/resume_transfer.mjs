// One interrupted development batch only. No changes to the study runner, source,
// prompts, original ledger, claim or limits. A second receipt gap stops this job.
import assert from 'node:assert/strict';
import { appendFileSync } from 'node:fs';
import { readFile, writeFile, unlink, realpath } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { basename, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { claimStudy, studyDirectory, candidateDigest, runPairedTrial, verifyPublishedBatch } from '../../evaluation/run-pairs.mjs';
import { createFlashTransport } from '../../evaluation/flash-transport.mjs';
import { readJson, questionMap, recordTrial, retrievalBridge, verifyRetrieval } from '../../evaluation/run.mjs';
import { runHarnessTask, SYSTEM_PROMPT } from '../../src/runner.js';
import { createOpenAIProgressChecker } from '../../src/checker.js';

const root=fileURLToPath(new URL('../../',import.meta.url));
const rel='artifacts/benchmark/iteration-v16/stages/transfer2';
const folder=join(root,rel);
const runs=join(folder,'runs');
const sha=value=>createHash('sha256').update(value).digest('hex');
const load=async file=>readFile(join(folder,file));
const hash=async file=>sha(await load(file));
const ledger=async file=>(await load('runs/'+file).catch(e=>{if(e.code==='ENOENT')return '';throw e;}))
  .toString().split('\n').filter(Boolean).map(JSON.parse);
const append=(file,row)=>appendFileSync(join(runs,file),JSON.stringify(row)+'\n',{mode:0o600,flush:true});
const bind=async name=>{
  const bytes=await readFile(join(root,name));
  assert.equal(sha(bytes),sha(execFileSync('git',['show','HEAD:'+name],{cwd:root})));
};
const configPath=join(folder,'protocol.json');
const protocol=await readJson(configPath);
const {startedAt,...manifest}=await readJson(join(runs,'manifest.json'));
const lock=await readJson(join(folder,'incident.json'));
assert.equal(process.argv.length,3);
assert.ok(['--check','--continue'].includes(process.argv[2]));
for(const f of ['incident.json','plan.json','protocol.json']) await bind(rel+'/'+f);
await bind('research/flash1214/resume_transfer.mjs');
assert.equal(sha(await readFile(fileURLToPath(import.meta.url))),lock.runnerSha256);
assert.deepEqual(manifest,await readJson(join(folder,'plan.json')));
assert.equal(manifest.nodeVersion,process.version);
assert.equal(manifest.systemPrompt,SYSTEM_PROMPT);
assert.equal(await hash('questions.jsonl'),manifest.questionSha256);
assert.equal(await hash('protocol.json'),manifest.confirmationProtocolSha256);
assert.equal(candidateDigest(manifest),lock.candidateSha256);
assert.equal(protocol.studyPhase,'transfer2');
assert.equal(protocol.lockedCohort,'development');
assert.equal(lock.remainingStopCny,1.5);
assert.ok(lock.remainingStopCny+lock.knownCny+lock.contextReserveCny<protocol.flashStopCny);
const cfg=manifest.config;
assert.equal(cfg.agent.baseUrl,'https://api.deepseek.com');
assert.equal(cfg.agent.model,'deepseek-flash');
assert.equal(protocol.concurrency,3);
assert.equal(await realpath(runs),runs);
for(const [path,h] of Object.entries(manifest.sourceHashes)) assert.equal(sha(await readFile(join(root,path))),h);
const location=studyDirectory({protocol,protocolPath:configPath,output:runs});
await claimStudy(location,sha(manifest.confirmationProtocolSha256+startedAt),true);
const active=join(runs,'.runner-active');
await writeFile(active,String(process.pid)+'\n',{flag:'wx',mode:0o600});
try {
  const frozen=await readJson(join(folder,'before-continuation.json'));
  assert.equal(await hash('before-continuation.json'),lock.snapshotSha256);
  for (const [name,h] of Object.entries(frozen)) assert.equal(await hash(name),h);
  await readFile(join(runs,'complete.json')).then(()=>assert.fail('Already completed'),e=>assert.equal(e.code,'ENOENT'));
  const prior=await ledger('requests-2.jsonl');
  const earlier=await ledger('requests.jsonl');
  const ids=new Set(earlier.map(e=>e.responseIdSha256).filter(Boolean));
  for(const e of prior) if(e.responseIdSha256) {
    assert.ok(!ids.has(e.responseIdSha256));
    ids.add(e.responseIdSha256);
  }
  const journal={fingerprint:protocol.journalFingerprint,starts:await ledger('dispatches-2.jsonl'),
    onDispatch:e=>append('dispatches-2.jsonl',e)};
  const pacer=createFlashTransport({journal,prior,offPeakOnly:true,stopCny:lock.remainingStopCny,
    onAttempt:e=>append('requests-2.jsonl',{at:Date.now(),concurrency:3,...e})});
  const questions=questionMap((await load('questions.jsonl')).toString().trim().split('\n').map(JSON.parse));
  assert.deepEqual([...questions.keys()],manifest.split.dev);
  console.log('Verified frozen inputs, retained records, strict segment and original claim.');
  if(process.argv[2]==='--continue'){
    const apiKey=process.env.DEEPSEEK_API_KEY?.trim();
    assert.ok(apiKey);
    const retrieval=retrievalBridge(cfg.retrieval.baseUrl);
    let next=0, failure;
    async function worker() {
      while(!failure && next<manifest.schedule.length) {
        const pair=manifest.schedule.slice(next,next+2);
        next+=2;
        for(const trial of pair) {
          if(failure)return;
          const {reused}=await runPairedTrial({trial,output:runs,config:cfg,async record(output) {
            assert.ok(!lock.retained.includes(trial.id),'Cannot redraw a retained trial');
            await verifyRetrieval(retrieval,cfg);
            const send=(url,opts)=>pacer.fetch(url,opts,trial.id+'/'+basename(output));
            const check=createOpenAIProgressChecker({...cfg.checker,apiKey,fetchImpl:send});
            return recordTrial({trial,output,config:cfg,question:questions.get(trial.queryId),run:runHarnessTask,
              provider:{...cfg.agent,apiKey,retrieval,detectorOptions:cfg.detector,fetchImpl:send,
                systemPrompt:SYSTEM_PROMPT,checkProgress:trial.condition==='C'?check:undefined}});
          }});
          console.log(trial.id,reused?'retained':'recorded');
        }
      }
    }
    await Promise.all(Array.from({length:3},()=>worker().catch(e=>{failure??=e;})));
    console.log('Continuation only',pacer.snapshot());
    if(failure)throw failure;
    await verifyPublishedBatch(runs,manifest);
    await writeFile(join(runs,'complete.json'),JSON.stringify({recorded:manifest.schedule.length})+'\n',{flag:'wx',mode:0o600});
  }
} finally {
  await unlink(active);
}
