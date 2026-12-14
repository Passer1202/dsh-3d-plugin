import assert from 'node:assert/strict';
import { link, mkdir, mkdtemp, readFile, readdir, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { checkReplication, claimStudy, studyDirectory, pairedSchedule, runPairedTrial, verifyFlashArchive, verifyPublishedBatch } from '../evaluation/run-pairs.mjs';

test('reject a different initial candidate before any billable dispatch',async()=>{
  const base=join(process.cwd(),'artifacts/benchmark/iteration-v17');
  const raw=await readFile(join(base,'study.json'));
  const study=JSON.parse(raw);
  const p={studySha256:createHash('sha256').update(raw).digest('hex'),studyPhase:'dev1',profile:study.firstCandidate,
    journalFingerprint:study.fingerprint,offPeakOnly:true,concurrency:3,requireFrozenPlan:true,
    flashStopCny:study.budget.devBlockLimit,lockedCohort:'development',previousEvidence:{}};
  const plan={config:{detector:{flashProfile:p.profile}},split:{dev:study.cohorts.dev1},flashStopCny:p.flashStopCny};
  const location={parent:join(base,'stages')};
  await checkReplication(location,p,plan);
  plan.config.detector.flashProfile='split-fast';
  await assert.rejects(checkReplication(location,{...p,profile:'split-fast'},plan),/mismatch/);
});

const config = { agent: { maxSteps: 100 } };
const [[trial]] = pairedSchedule(['77']);
const resultName = 'repeat-1/A/77.json';
const traceName = 'traces/77-A-1.jsonl';

test('a Flash batch has one location and one claim even with concurrent starts',async t => {
  const root = await realpath(await mkdtemp(join(tmpdir(),'flash-batch-')));
  t.after(()=>rm(root,{recursive:true,force:true}));
  const dir=join(root,'artifacts/benchmark/iteration-v16/stages/confirmation');
  await mkdir(dir,{recursive:true});
  const args = {root,protocol:{studyPhase:'confirmation'},protocolPath:join(dir,'protocol.json'),output:join(dir,'runs')};
  assert.throws(()=>studyDirectory({...args,output:join(dir,'different')}),/unique stage/);
  const key=studyDirectory(args);
  const attempts=await Promise.allSettled([claimStudy(key,'phase-one',false),claimStudy(key,'phase-one',false)]);
  assert.equal(attempts.filter(t=>t.status==='fulfilled').length,1);
  await assert.rejects(claimStudy(key,'new-session',true),/Different/);
  await claimStudy(key,'phase-one',true);
});

test('a new split-fast development pair plans from scratch without keys or archives', async t => {
  const temp = await mkdtemp(join(tmpdir(),'flash-fresh-'));
  t.after(()=>rm(temp,{recursive:true,force:true}));
  const file = name => new URL('../evaluation/'+name,import.meta.url);
  const {agent,checker,pricingUsdPerMillion,upstream} = JSON.parse(await readFile(file('config.json')));
  const split = JSON.parse(await readFile(file('split.json')));
  const ids = ['100001','100002'];
  const protocol = {version:1,groups:['A','C'],model:agent.model,maxSteps:100,timeoutMs:900000,
    profile:'split-fast',flashSettings:{agent,checker,pricingUsdPerMillion},excludedQuestionIds:[],
    sourceGitBlob:split.source_git_blob,indexRevision:upstream.indexRevision,datasetRevision:upstream.datasetRevision,
    developmentOnly:true,cohorts:{development:ids}};
  await writeFile(join(temp,'protocol.json'),JSON.stringify(protocol));
  await writeFile(join(temp,'questions.jsonl'),ids.map(id=>JSON.stringify({query_id:id,query:'Example '+id})).join('\n'));
  const plan = JSON.parse(execFileSync(process.execPath,[fileURLToPath(file('run-pairs.mjs')),
    '--plan','--provider','deepseek','--protocol','protocol.json','--cohort','development',
    '--questions','questions.jsonl','--flash-stop-cny','0.1'],{cwd:temp,env:{}}));
  assert.deepEqual(plan.config.detector,{flashProfile:'split-fast',finalizeAtLimit:true});
  assert.equal(plan.flashStopCny,0.1);
  assert.deepEqual(plan.schedule,pairedSchedule(ids).flat());
  assert.deepEqual((await readdir(temp)).sort(),['protocol.json','questions.jsonl']);
});

test('before any paid Flash launch, check frozen code, budget, and both baseline files', async t => {
  const output = await mkdtemp(join(tmpdir(), 'flash-check-'));
  t.after(() => rm(output,{recursive:true,force:true}));
  const sha = value => createHash('sha256').update(value).digest('hex');
  const manifest = {flashStopCny:0.05,sourceHashes:{test:'frozen'},schedule:[trial]};
  const protocol = {baseline:{[trial.id]:{resultSha256:sha('record'),traceSha256:sha('log')}}};
  const input = {manifest,protocol,output,protocolPath:join(output,'protocol.json')};
  await writeFile(join(output,'plan.json'),JSON.stringify(manifest));
  await assert.rejects(verifyFlashArchive(input),{code:'ENOENT'});
  for (const [file,content] of [[resultName,'record'],[traceName,'log']]) {
    await mkdir(join(output,dirname(file)),{recursive:true});
    await writeFile(join(output,file),content);
  }
  await verifyFlashArchive(input);
  for (const change of [{sourceHashes:{test:'updated'}},{flashStopCny:1}]) {
    await assert.rejects(verifyFlashArchive({...input,manifest:{...manifest,...change}}),/plan differs/u);
  }
  await writeFile(join(output,traceName),'drift');
  await assert.rejects(verifyFlashArchive(input),/official record changed/u);
});

async function saveAttempt(directory, status) {
  const result = join(directory, resultName);
  const trace = join(directory, traceName);
  await Promise.all([mkdir(dirname(result), { recursive: true }), mkdir(dirname(trace), { recursive: true })]);
  await writeFile(trace, '{"type":"start"}\n');
  await writeFile(result, JSON.stringify({
    trial_id: trial.id, query_id: trial.queryId, condition: trial.condition, repeat: trial.repeat,
    status, steps: 4, usage: [],
    result: status === 'completed' ? [{ type: 'output_text', output: 'Example answer' }] : [],
  }));
}

test('paired schedule balances which condition runs first', () => {
  const pairs = pairedSchedule(['1', '2', '3', '4']);
  assert.deepEqual(pairs.map(pair => pair.map(({ condition }) => condition)), [
    ['A', 'C'], ['C', 'A'], ['A', 'C'], ['C', 'A'],
  ]);
  assert.equal(new Set(pairs.flat().map(item => item.id)).size, 8);
});

test('resume retains failed attempts and only publishes a valid completed trial', async t => {
  const output = await mkdtemp(join(tmpdir(), 'dsh-paired-'));
  t.after(() => rm(output, { recursive: true, force: true }));
  const options = { trial, output, config };
  await assert.rejects(runPairedTrial({ ...options, record: directory => saveAttempt(directory, 'failed') }), /Attempt retained/u);
  await assert.rejects(readFile(join(output, resultName)), { code: 'ENOENT' });
  const completed = await runPairedTrial({ ...options, record: directory => saveAttempt(directory, 'completed') });
  assert.equal(completed.saved.status, 'completed');
  assert.equal(completed.reused, false);
  const retained = await runPairedTrial({ ...options, record: () => assert.fail('Completed attempt was replayed') });
  assert.equal(retained.reused, true);
  assert.equal((await readdir(join(output, 'attempts', trial.id))).length, 2);
});

test('resume publishes an already valid attempt interrupted between trace and result publication', async t => {
  const output = await mkdtemp(join(tmpdir(), 'dsh-paired-'));
  t.after(() => rm(output, { recursive: true, force: true }));
  const directory = join(output, 'attempts', trial.id, 'attempt-orphan');
  await saveAttempt(directory, 'budget_exhausted');
  await mkdir(join(output, 'traces'));
  await link(join(directory, traceName), join(output, traceName));
  const completed = await runPairedTrial({ trial, output, config, record: () => assert.fail('Valid attempt was replayed') });
  assert.equal(completed.reused, true);
  assert.equal(JSON.parse(await readFile(join(output, resultName), 'utf8')).status, 'budget_exhausted');
});

test('resuming a completed batch rechecks published records and traces', async t => {
  const output = await mkdtemp(join(tmpdir(), 'dsh-paired-'));
  t.after(() => rm(output, { recursive: true, force: true }));
  const verify = () => verifyPublishedBatch(output, { config, schedule: [trial] });
  await assert.rejects(verify(), /Invalid published record/u);
  await saveAttempt(output, 'completed');
  await verify();
  await writeFile(join(output, traceName), '');
  await assert.rejects(verify(), /Invalid complete record/u);
  await saveAttempt(output, 'timeout');
  await assert.rejects(verify(), /Invalid published record/u);
});
