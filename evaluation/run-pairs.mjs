import { createHash } from 'node:crypto';
import { appendFileSync } from 'node:fs';
import { mkdir, mkdtemp, readFile, readdir, link, realpath, stat, unlink, writeFile } from 'node:fs/promises';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { evaluationConfig, questionMap, readJson, recordTrial, retrievalBridge, verifyRetrieval } from './run.mjs';
import { createFlashTransport, flashConfig } from './flash-transport.mjs';
import { createOpenAIPacer } from './openai-pacer.mjs';
import { localFlashProfile } from '../src/lean-retrieval.js';
import { isRecoveryProfile, usesSplitPrefix } from '../src/recovery.js';
import { readPass, reusableAfterSplit, reuseFirstPass } from './reuse-first-pass.mjs';
import { copyOfficial, economyFiles, loadEconomy, openEconomyJournal, shareToolPrefix } from './economy.mjs';
import { isDeepStrictEqual } from 'node:util';

const ROOT = fileURLToPath(new URL('../', import.meta.url));
const COHORTS = ['development', 'confirmation'];
const VALID_STATUS = new Set(['completed', 'budget_exhausted']);
const sha256 = value => createHash('sha256').update(value).digest('hex');
export function candidateDigest({sourceHashes, config, systemPrompt, nodeVersion}) {
  const sorted = (_, value) => value && typeof value === 'object' && !Array.isArray(value)
    ? Object.fromEntries(Object.keys(value).sort().map(k => [k, value[k]])) : value;
  return sha256(JSON.stringify({sourceHashes, config, systemPrompt, nodeVersion}, sorted));
}
const absent = error => {
  if (error.code !== 'ENOENT') throw error;
  return null;
};

// The 1214 study has one billable directory per stage. The separate claim
// survives a lost results directory. Never start the same phase twice.
export function studyDirectory({protocol, protocolPath, output, root = ROOT}) {
  const replication=protocol.series==='replication-v1';
  const economy=protocol.series==='economy-v1';
  const allowed=economy?['screen1','screen2','confirmation']:replication?['dev1','dev2','dev3','dev4','validation','confirmation']:
    ['transfer1','transfer2','validation','confirmation'];
  if (!allowed.includes(protocol.studyPhase) || (protocol.series!==undefined && !replication && !economy)) {
    throw new Error('Unexpected Flash study phase');
  }
  const parent = resolve(root, 'artifacts/benchmark',economy?'iteration-v18':replication?'iteration-v17':'iteration-v16','stages');
  const batch = join(parent, protocol.studyPhase);
  if (resolve(protocolPath) !== join(batch,'protocol.json') || resolve(output) !== join(batch,'runs')) {
    throw new Error('Flash study directory differs from its unique stage location');
  }
  return {parent,batch};
}

export async function checkReplication({parent}, protocol, plan) {
  const study=await readJson(join(parent,'..','study.json'));
  if (protocol.studySha256!==sha256(await readFile(join(parent,'..','study.json'))) ||
      (protocol.studyPhase==='dev1' && protocol.profile!==study.firstCandidate) ||
      protocol.profile!==plan.config.detector.flashProfile ||
      !isDeepStrictEqual(study.cohorts[protocol.studyPhase],plan.split.dev) ||
      protocol.journalFingerprint!==study.fingerprint || protocol.offPeakOnly!==true ||
      protocol.concurrency!==3 || !protocol.requireFrozenPlan || protocol.previewOnly ||
      protocol.flashStopCny!==plan.flashStopCny || plan.flashStopCny>study.budget.availableCny ||
      !['development','confirmation'].includes(protocol.lockedCohort) ||
      (protocol.studyPhase==='confirmation')!==(protocol.lockedCohort==='confirmation')) {
    throw new Error('Replication schedule or budget mismatch');
  }
  const history=protocol.previousEvidence;
  const stages=Object.keys(history);
  const dev=stages.filter(name=>name.startsWith('dev'));
  const final=protocol.studyPhase==='confirmation';
  const eligible=protocol.studyPhase==='validation'||final;
  if (dev.length>4 || (eligible && !dev.length) ||
      (!eligible && protocol.studyPhase!=='dev'+(dev.length+1)) ||
      !isDeepStrictEqual(stages,[...dev.map((_,i)=>'dev'+(i+1)),...(final?['validation']:[])])) {
    throw new Error('Invalid replication order');
  }
  let spent=0;
  for (const stage of stages) {
    const file=join(parent,stage,'scored.json');
    if (sha256(await readFile(file))!==history[stage]) throw new Error('Changed screening record');
    const prior=await readJson(file);
    const last=stage===dev.at(-1)||stage==='validation';
    if (!prior.closed || !Number.isFinite(prior.spendUpperCny) || prior.spendUpperCny<=0 ||
        (!eligible && Object.hasOwn(prior.candidateSha256,protocol.profile)) ||
        prior.qualified!==(last && eligible) ||
        (prior.qualified && prior.candidateSha256[protocol.profile]!==candidateDigest(plan))) {
      throw new Error('Ineligible replication stage or different candidate');
    }
    spent+=prior.spendUpperCny;
  }
  const b=study.budget;
  const cap=final?b.availableCny-spent:eligible?Math.min(b.validationLimit,b.beforeTestLimit-spent):
    Math.min(b.devBlockLimit,b.devLimit-spent);
  if (!(cap>0) || (!eligible && cap<3) || (eligible && !final && cap<4) ||
      Math.abs(cap-plan.flashStopCny)>1e-8) throw new Error('Replication cost limit drift');
}

export async function claimStudy({parent, batch}, protocolSha, resume) {
  if (await realpath(batch) !== batch) throw new Error('Unexpected study directory link');
  const path = join(parent, basename(batch) + '.claim');
  const receipt = protocolSha + '\n';
  if (!resume) return writeFile(path,receipt,{flag:'wx',mode:0o600,flush:true});
  if (await readFile(path,'utf8') !== receipt) throw new Error('Different Flash study claim');
}

export function pairedSchedule(ids) {
  return ids.map((queryId, index) => (index % 2 ? ['C', 'A'] : ['A', 'C']).map(condition => ({
    queryId, condition, repeat: 1, id: `${queryId}-${condition}-1`,
  })));
}

function selectedIds(protocol, cohort, split, config) {
  const developmentOnly = protocol.developmentOnly === true;
  const cohorts = developmentOnly ? ['development'] : COHORTS;
  if (!cohorts.includes(cohort) || (developmentOnly && Object.hasOwn(protocol.cohorts ?? {}, 'confirmation'))
      || protocol.version !== 1 || JSON.stringify(protocol.groups) !== '["A","C"]'
      || protocol.datasetRevision !== config.upstream.datasetRevision || protocol.model !== config.agent.model
      || protocol.indexRevision !== config.upstream.indexRevision || protocol.sourceGitBlob !== split.source_git_blob
      || protocol.maxSteps !== config.agent.maxSteps || protocol.timeoutMs !== config.timeoutMs
      || !Array.isArray(protocol.excludedQuestionIds)) {
    throw new Error('The cohort or protocol does not match the frozen A/C configuration');
  }
  const all = cohorts.flatMap(name => {
    const ids = protocol.cohorts?.[name];
    if (!Array.isArray(ids) || !ids.length || ids.some(id => typeof id !== 'string' || !/^\d+$/u.test(id))) {
      throw new Error(`Invalid ${name} question IDs`);
    }
    return ids;
  });
  const previous = new Set([...split.dev, ...split.formal, ...split.replay_pool, ...protocol.excludedQuestionIds]);
  if (new Set(all).size !== all.length || all.some(id => previous.has(id))) {
    throw new Error('The cohorts overlap each other or previously reserved questions');
  }
  return protocol.cohorts[cohort];
}

function paths(directory, trial) {
  return {
    result: join(directory, `repeat-${trial.repeat}`, trial.condition, `${trial.queryId}.json`),
    trace: join(directory, 'traces', `${trial.id}.jsonl`),
  };
}

async function inspect(directory, trial, maxSteps) {
  const { result, trace } = paths(directory, trial);
  const saved = await readJson(result).catch(absent);
  if (!saved) return null;
  if (saved.trial_id !== trial.id || saved.query_id !== trial.queryId
      || saved.condition !== trial.condition || saved.repeat !== trial.repeat) {
    throw new Error(`Trial identity mismatch: ${result}`);
  }
  if (VALID_STATUS.has(saved.status)) {
    const traceInfo = await stat(trace);
    const hasAnswer = saved.result?.length === 1 && saved.result[0]?.type === 'output_text'
      && typeof saved.result[0].output === 'string' && Boolean(saved.result[0].output.trim());
    if (!Number.isSafeInteger(saved.steps) || saved.steps < 1 || saved.steps > maxSteps
        || !Array.isArray(saved.usage) || !Array.isArray(saved.result)
        || (saved.status === 'completed') !== hasAnswer || (saved.status === 'budget_exhausted' && saved.result.length)
        || !traceInfo.isFile() || !traceInfo.size) {
      throw new Error(`Invalid complete record: ${result}`);
    }
  }
  return saved;
}

async function publish(source, destination) {
  await mkdir(dirname(destination), { recursive: true });
  try {
    await link(source, destination);
  } catch (error) {
    if (error.code !== 'EEXIST') throw error;
    const [from, to] = await Promise.all([stat(source), stat(destination)]);
    if (from.ino !== to.ino || from.dev !== to.dev) throw error;
  }
}

/** Keep every attempt and publish only valid records, trace first, so publication can resume safely. */
export async function runPairedTrial({ trial, output, config, record }) {
  const published = await inspect(output, trial, config.agent.maxSteps);
  if (published) {
    if (!VALID_STATUS.has(published.status)) throw new Error(`Unexpected published status: ${trial.id}`);
    return { saved: published, reused: true };
  }
  const parent = join(output, 'attempts', trial.id);
  await mkdir(parent, { recursive: true, mode: 0o700 });
  const existing = await readdir(parent, { withFileTypes: true });
  const complete = [];
  for (const entry of existing) {
    if (!entry.isDirectory()) continue;
    const directory = join(parent, entry.name);
    const saved = await inspect(directory, trial, config.agent.maxSteps);
    if (VALID_STATUS.has(saved?.status)) complete.push({ directory, saved });
  }
  if (complete.length > 1) throw new Error(`Multiple complete attempts for ${trial.id}`);
  const reused = complete.length === 1;
  const directory = reused ? complete[0].directory : await mkdtemp(join(parent, 'attempt-'));
  if (!reused) await record(directory);
  const saved = reused ? complete[0].saved : await inspect(directory, trial, config.agent.maxSteps);
  if (!saved || !VALID_STATUS.has(saved.status)) {
    const detail = saved?.end_reason?.error?.status ?? saved?.end_reason?.error?.code ?? saved?.status ?? 'unrecorded';
    throw new Error(`Trial ${trial.id} stopped (${detail}). Attempt retained at ${directory}. Use --resume after recovery.`);
  }
  const source = paths(directory, trial);
  const destination = paths(output, trial);
  await publish(source.trace, destination.trace);
  await publish(source.result, destination.result);
  return { saved, reused };
}

export async function verifyPublishedBatch(output, manifest) {
  for (const trial of manifest.schedule) {
    const saved = await inspect(output, trial, manifest.config.agent.maxSteps);
    if (!VALID_STATUS.has(saved?.status)) throw new Error(`Invalid published record for ${trial.id}`);
  }
}

// An archived Flash comparison must not silently pay for a new baseline or
// start sampling a different candidate than the one frozen before launch.
export async function verifyFlashArchive({ protocolPath, output, protocol, manifest }) {
  const plan = await readJson(join(dirname(protocolPath), 'plan.json'));
  if (!isDeepStrictEqual(plan, manifest)) throw new Error('Frozen Flash plan differs from the requested run');
  const trials = manifest.schedule.filter(t => t.condition === 'A');
  if (!trials.length || Object.keys(protocol.baseline).length !== trials.length) {
    throw new Error('Unexpected frozen baseline size');
  }
  for (const trial of trials) {
    const signature = protocol.baseline[trial.id];
    const { result, trace } = paths(output, trial);
    if (!signature || sha256(await readFile(result)) !== signature.resultSha256 ||
        sha256(await readFile(trace)) !== signature.traceSha256) throw new Error('Frozen official record changed');
  }
}

async function main() {
  const { values } = parseArgs({ options: {
    protocol: { type: 'string' }, cohort: { type: 'string' }, questions: { type: 'string' },
    output: { type: 'string' }, plan: { type: 'boolean' }, resume: { type: 'boolean' },
    'max-pairs': { type: 'string' },
    'focus-repeated-document': { type: 'boolean' },
    concurrency: { type: 'string', default: '1' },
    provider: { type: 'string', default: 'openai' }, 'flash-stop-cny': { type: 'string' },
  } });
  const flash = values.provider === 'deepseek';
  const threshold = values['flash-stop-cny'];
  if (!['openai', 'deepseek'].includes(values.provider) ||
      (threshold !== undefined && (!flash || !Number.isFinite(Number(threshold)) || Number(threshold) <= 0))) {
    throw new Error('Invalid provider or Flash spending threshold');
  }
  if (!values.protocol || !values.questions || (!values.output && !values.plan)
      || !(flash ? /^(?:[1-9]|1[0-6])$/u : /^[1-4]$/u).test(values.concurrency) || (values.plan && values.resume)) {
    throw new Error('Provide --protocol, --cohort, --questions, and --output (or --plan), with --concurrency 1–4 (1–16 for Flash)');
  }
  const [protocolText, questionText, split, baseConfig, runtime, checker] = await Promise.all([
    readFile(values.protocol, 'utf8'), readFile(values.questions, 'utf8'),
    readJson(join(ROOT, 'evaluation/split.json')), readJson(join(ROOT, 'evaluation/config.json')),
    import('../src/runner.js'), import('../src/checker.js'),
  ]);
  const protocol = JSON.parse(protocolText);
  if (protocol.previewOnly && !values.plan) throw new Error('A preview cannot launch a paid batch');
  if (protocol.journalFingerprint !== undefined && (!flash || !protocol.requireFrozenPlan
      || typeof protocol.journalFingerprint !== 'string' || !protocol.journalFingerprint
      || protocol.firstPass || protocol.baseline)) {
    throw new Error('Journaled Flash pairs need a fresh run and a locked model fingerprint');
  }
  if (protocol.requireFrozenPlan && (!flash || protocol.concurrency !== Number(values.concurrency)
      || protocol.flashStopCny !== Number(threshold) || protocol.offPeakOnly !== true
      || values['max-pairs'] !== undefined || values.cohort !== protocol.lockedCohort)) {
    throw new Error('Flash phase, pacing or budget differs from the frozen study');
  }
  if (!flash && protocol.flashSettings) throw new Error('Flash requires --provider deepseek');
  const config = flash ? flashConfig(baseConfig, protocol) : JSON.parse(JSON.stringify(evaluationConfig(baseConfig, 'openai', 'dev')));
  if (protocol.profile !== undefined) {
    if (!flash || (!localFlashProfile(protocol.profile) && !isRecoveryProfile(protocol.profile))
      || values['focus-repeated-document']) throw new Error('Invalid Flash profile');
    if (threshold === undefined) throw new Error('Flash candidates require --flash-stop-cny');
    config.detector = { flashProfile: protocol.profile, finalizeAtLimit: true };
  }
  if (values['focus-repeated-document']) config.detector.focusRepeatedDocument = true;
  const ids = selectedIds(protocol, values.cohort, split, config);
  const questions = questionMap(questionText.split(/\r?\n/u).filter(line => line.trim()).map(line => JSON.parse(line)));
  if ((protocol.questionSha256 && sha256(questionText) !== protocol.questionSha256)
      || questions.size !== ids.length || ids.some(id => !questions.has(id))) {
    throw new Error('Question-only input must match the selected cohort exactly');
  }
  const pairs = pairedSchedule(ids);
  const passes = new Map();
  if (protocol.retainedSplit && !protocol.firstPass) throw new Error('Missing archived first-pass signatures');
  if (protocol.firstPass) {
    if (!isRecoveryProfile(protocol.profile) || Object.keys(protocol.firstPass).length !== ids.length) {
      throw new Error('Invalid first-pass manifest');
    }
    const root = join(dirname(values.protocol), usesSplitPrefix(protocol.profile)
      ? '../split-focus/runs' : '../../iteration-v13/balanced/runs');
    for (const id of ids) {
      const pass = await readPass(root, id, protocol.profile, config.agent.maxSteps);
      if (!isDeepStrictEqual(pass.signature, protocol.firstPass[id + '-C-1']) || pass.question !== questions.get(id)) {
        throw new Error('First-pass results or retry decisions changed');
      }
      passes.set(id, pass);
    }
    if (protocol.retainedSplit) {
      const reuse = pairs.flat().filter(t => t.condition === 'C' &&
        reusableAfterSplit(protocol.profile, passes.get(t.queryId).completed, config.agent.maxSteps));
      if (reuse.length !== Object.keys(protocol.retainedSplit).length) throw new Error('Unexpected retained split size');
      for (const trial of reuse) {
        const expected = protocol.retainedSplit[trial.id];
        const { result, trace } = paths(values.output ?? join(dirname(values.protocol), 'runs'), trial);
        if (!expected || sha256(await readFile(result)) !== expected.resultSha256 ||
            sha256(await readFile(trace)) !== expected.traceSha256) throw new Error('Changed or missing split record');
      }
    }
  }
  const limit = values['max-pairs'];
  const count = limit === undefined ? pairs.length : Number(limit);
  if (limit !== undefined && (values.cohort !== 'development' || !/^[1-9]\d*$/u.test(limit)
      || !Number.isSafeInteger(count) || count > pairs.length)) {
    throw new Error('--max-pairs must select a positive prefix of the development cohort');
  }
  const production = (await readdir(join(ROOT, 'src'))).filter(file => file.endsWith('.js')).sort();
  const files = ['package-lock.json', 'evaluation/config.json', 'evaluation/split.json', 'evaluation/retriever.py',
    'evaluation/run.mjs', 'evaluation/run-pairs.mjs', 'evaluation/openai-pacer.mjs', 'evaluation/flash-transport.mjs',
    'evaluation/reuse-first-pass.mjs', ...production.map(file => `src/${file}`)];
  const economy=protocol.series==='economy-v1';
  if (economy) files.push(...economyFiles);
  const sourceHashes = Object.fromEntries(await Promise.all(files.map(async path => [path, sha256(await readFile(join(ROOT, path)))])));
  const manifest = {
    stage: 'dev', confirmationCohort: values.cohort, confirmationProtocolSha256: sha256(protocolText),
    nodeVersion: process.version, config, split: { ...split, dev: ids }, schedule: pairs.flat(),
    ...(flash && threshold !== undefined && { flashStopCny: Number(threshold) }),
    systemPrompt: runtime.SYSTEM_PROMPT, questionSha256: sha256(questionText), sourceHashes,
  };
  if (values.plan) {
    console.log(JSON.stringify(manifest, null, 2));
    return;
  }
  if (protocol.journalFingerprint && values.cohort === 'confirmation' &&
      (protocol.selection?.candidateSha256 !== candidateDigest(manifest)
       || protocol.selection?.pairs !== ids.length
       || protocol.selection?.idListSha256 !== sha256(ids.join('\n') + '\n')
       || protocol.selection?.remainingCny !== manifest.flashStopCny)) {
    throw new Error('Confirmation candidate, test prefix or budget differs from validation');
  }
  if (protocol.requireFrozenPlan && !isDeepStrictEqual(manifest, await readJson(join(dirname(values.protocol), 'plan.json')))) {
    throw new Error('Flash code, questions or configuration differs from the frozen study');
  }
  const location = protocol.journalFingerprint && studyDirectory({protocol,protocolPath:values.protocol,output:values.output});
  if (economy && !location) throw new Error('Missing signed economy study');
  const archived=economy?await loadEconomy(ROOT,protocol,manifest,questions):null;
  const replication=protocol.series==='replication-v1';
  if (replication) {
    if (!location) throw new Error('Missing journal or study directory');
    await checkReplication(location,protocol,manifest);
  }
  if (location && protocol.studyPhase === 'confirmation' && !replication && !economy) {
    const lock = await readJson(join(location.parent,'test-lock.json'));
    if (!isDeepStrictEqual(protocol.selection, lock)) throw new Error('Changed test lock');
    for (const stage of ['transfer1','transfer2','validation']) {
      if (lock.priorEvidenceSha256?.[stage] !== sha256(await readFile(join(location.parent,stage,'scored.json')))) {
        throw new Error('Changed validation evidence');
      }
    }
  }
  if (flash && protocol.baseline) {
    await verifyFlashArchive({protocolPath:values.protocol, output:values.output, protocol, manifest});
  }
  const keyName = flash ? 'DEEPSEEK_API_KEY' : 'OPENAI_API_KEY';
  const apiKey = process.env[keyName]?.trim();
  if (!apiKey) throw new Error(`${keyName} is required`);
  const retrieval = retrievalBridge(config.retrieval.baseUrl);
  const path = join(values.output, 'manifest.json');
  const marker = join(values.output, 'complete.json');
  await mkdir(values.output, { recursive: true, mode: 0o700 });
  if (location && await realpath(values.output) !== resolve(values.output)) throw new Error('Unexpected study output link');
  const active = join(values.output, '.runner-active');
  try {
    await writeFile(active, `${process.pid}\n`, { flag: 'wx', mode: 0o600 });
  } catch (error) {
    if (error.code !== 'EEXIST') throw error;
    throw new Error(`An active runner lock exists at ${active}. Check its PID before removing a stale lock.`);
  }
  try {
    if (values.resume) {
      const { startedAt, ...original } = await readJson(path);
      if (location) await claimStudy(location,sha256(manifest.confirmationProtocolSha256 + startedAt),true);
      if (JSON.stringify(original) !== JSON.stringify(manifest)) {
        throw new Error('Frozen source, runtime, configuration, or question input differs');
      }
    } else {
      await verifyRetrieval(retrieval, config);
      const startedAt = new Date().toISOString();
      await writeFile(path, JSON.stringify({ ...manifest, startedAt }, null, 2) + '\n',
        { flag: 'wx', mode: 0o600 });
      if (location) await claimStudy(location,sha256(manifest.confirmationProtocolSha256 + startedAt),false);
    }
    const priorCompletion = await readJson(marker).catch(absent);
    if (priorCompletion) {
      if (priorCompletion.recorded !== manifest.schedule.length) throw new Error('Invalid completion marker');
      await verifyPublishedBatch(values.output, manifest);
      console.log(`Already completed ${priorCompletion.recorded} trials.`);
      return;
    }
    const concurrency = Number(values.concurrency);
    const traffic = join(values.output, 'requests.jsonl');
    const dispatches = join(values.output, 'dispatches.jsonl');
    const readLedger = async file => (await readFile(file, 'utf8').catch(absent) ?? '')
      .split('\n').filter(Boolean).map(line => JSON.parse(line));
    const durable=economy ? await openEconomyJournal(values.output, values.resume, !!archived) : null;
    const journal = durable ? {
      ...durable, fingerprint:protocol.journalFingerprint, hardCny:protocol.hardCny, queueForReserve:true,
    } : protocol.journalFingerprint && {
      fingerprint: protocol.journalFingerprint, starts: await readLedger(dispatches),
      onDispatch: entry => appendFileSync(dispatches, JSON.stringify(entry) + '\n', {mode:0o600,flush:true}),
      ...(replication && {
        ...(protocol.studyPhase==='confirmation' && {hardCny:protocol.flashStopCny+0.75}),
        interruptions:await readLedger(join(values.output,'interrupted.jsonl')),
        onInterrupt:entry=>appendFileSync(join(values.output,'interrupted.jsonl'),
          JSON.stringify(entry)+'\n',{mode:0o600,flush:true}),
      }),
    };
    const onAttempt = event => appendFileSync(traffic, JSON.stringify({ at: Date.now(), concurrency, ...event }) + '\n',
      { mode: 0o600, flush:economy });
    const pacer = flash ? createFlashTransport({
      onAttempt, stopCny: threshold === undefined ? Infinity : Number(threshold),
      offPeakOnly: protocol.offPeakOnly === true,
      prior: durable?.prior ?? await readLedger(traffic), journal,
    }) : createOpenAIPacer({
      maxConcurrent: concurrency, allowSmallBypass: true,
      fetchImpl(url, options) {
        const deadline = AbortSignal.timeout(60_000);
        const signal = options.signal ? AbortSignal.any([options.signal, deadline]) : deadline;
        return fetch(url, { ...options, signal });
      },
      onAttempt,
    });
    // A single retry budget in fetchOpenAI covers both the checker and agent.
    const fetchImpl = pacer.fetch;
    const checkProgress = checker.createOpenAIProgressChecker({ ...config.checker, apiKey, fetchImpl });
    let next = 0;
    let failure;
    async function worker() {
      while (!failure && next < count) {
        const pair = pairs[next++];
        for (const trial of pair) {
          if (failure) return;
          const { saved, reused } = await runPairedTrial({
            trial, output: values.output, config,
            async record(output) {
              const original=archived?.get(trial.queryId);
              if (archived && !original) throw new Error('No archived control, refusing a paid replacement');
              if (original && trial.condition==='A') return copyOfficial(output,trial,original);
              await verifyRetrieval(retrieval, config);
              const scope=trial.id + '/' + basename(output);
              const paid = journal ? (url, options) => pacer.fetch(url, options, scope) : fetchImpl;
              const send=original?shareToolPrefix(original.exchange,paid,entry=>
                appendFileSync(join(values.output,'replayed.jsonl'),JSON.stringify({attempt:scope,...entry})+'\n',
                  {mode:0o600,flush:true})):paid;
              const check = journal ? checker.createOpenAIProgressChecker({ ...config.checker, apiKey, fetchImpl:send }) : checkProgress;
              return recordTrial({
                trial, output, config, question: questions.get(trial.queryId),
                run: trial.condition === 'C' && passes.size
                  ? reuseFirstPass(runtime.runHarnessTask, passes.get(trial.queryId), config.timeoutMs)
                  : runtime.runHarnessTask,
                provider: { ...config.agent, apiKey, retrieval, detectorOptions: config.detector, fetchImpl:send,
                  systemPrompt: runtime.SYSTEM_PROMPT, checkProgress: trial.condition === 'C' ? check : undefined },
              });
            },
          });
          console.log(`${trial.id}: ${saved.status}, ${saved.steps} decisions${reused ? ' (retained)' : ''}`);
        }
      }
    }
    await Promise.all(Array.from({ length: concurrency }, () => worker().catch(error => { failure ??= error; })));
    console.log('API pacing', pacer.snapshot());
    if (failure) throw failure;
    if (count === pairs.length) {
      await writeFile(marker, JSON.stringify({ recorded: manifest.schedule.length }) + '\n', { flag: 'wx', mode: 0o600 });
    } else {
      console.log(`Finished first ${count} development pairs of ${pairs.length}. Resume with the full cohort to mark completion.`);
    }
  } finally {
    await unlink(active);
  }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) await main();
