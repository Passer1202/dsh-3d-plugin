import { createHash } from 'node:crypto';
import { link, mkdir, open, readFile, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { createOpenAIPacer } from './openai-pacer.mjs';

export const CONDITIONS = ['A', 'B', 'C'];
const TOOLS = ['search', 'get_document'];
export const BM25_UNAVAILABLE = 'Local BM25 service unavailable';

export async function readJson(path) {
  return JSON.parse(await readFile(path, 'utf8'));
}

export async function readJsonLines(path) {
  return (await readFile(path, 'utf8')).split(/\r?\n/u).filter(line => line.trim()).map(line => JSON.parse(line));
}

export function makeSchedule(split, stage, queryIds = []) {
  if (stage === 'replay') {
    const ids = new Set(queryIds);
    if (!ids.size || ids.size !== queryIds.length || queryIds.some(id => !split.replay_pool.includes(id))) {
      throw new Error('Select distinct --query-id values from the frozen replay pool');
    }
    return queryIds.map(queryId => ({ queryId, condition: 'A', repeat: 1, id: `${queryId}-A-1` }));
  }
  if (!['dev', 'formal'].includes(stage)) throw new Error('Expected dev or formal stage');
  if (queryIds.length) throw new Error('--query-id is only supported for replay source runs');
  const repeats = stage === 'formal' ? 2 : 1;
  const schedule = [];
  for (let repeat = 1; repeat <= repeats; repeat++) {
    for (const [index, queryId] of split[stage].entries()) {
      for (let offset = 0; offset < CONDITIONS.length; offset++) {
        const direction = repeat === 1 ? offset : -offset;
        const position = (index + direction + CONDITIONS.length) % CONDITIONS.length;
        const condition = CONDITIONS[position];
        schedule.push({ queryId, condition, repeat, id: `${queryId}-${condition}-${repeat}` });
      }
    }
  }
  return schedule;
}

export function questionMap(records) {
  const values = new Map();
  for (const record of records) {
    const { query_id: id, query } = record;
    if (
      Object.keys(record).length !== 2 || typeof id !== 'string' || !/^\d+$/u.test(id)
      || typeof query !== 'string' || !query.trim() || values.has(id)
    ) throw new Error('Invalid question-only input row');
    values.set(id, query);
  }
  return values;
}

export function retrievalBridge(baseUrl, fetchImpl = fetch) {
  const endpoint = new URL(baseUrl);
  if (endpoint.protocol !== 'http:' || endpoint.hostname !== '127.0.0.1') {
    throw new Error('Expected the local BM25 HTTP endpoint');
  }
  async function request(route, options) {
    const transportFailure = cause => {
      options.signal?.throwIfAborted();
      throw new Error(BM25_UNAVAILABLE, { cause });
    };
    const response = await fetchImpl(new URL(route, endpoint), { ...options, redirect: 'error' }).catch(transportFailure);
    if (response.status >= 500) throw new Error(BM25_UNAVAILABLE);
    if (!response.ok) throw new Error(`BM25 request failed with HTTP ${response.status}`);
    return response.json().catch(transportFailure);
  }
  function post(route, payload, signal) {
    return request(route, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    });
  }
  return {
    health: () => request('/health', { signal: AbortSignal.timeout(5_000) }),
    search: (query, { signal } = {}) => post('/search', { query }, signal),
    getDocument: (docid, { signal } = {}) => post('/get_document', { docid }, signal),
    getFocusedDocument: (docid, { question, query, signal }) => post('/get_document/focused', { docid, question, query }, signal),
  };
}

export async function verifyRetrieval(retrieval, config) {
  const health = await retrieval.health();
  const settingsMatch = Object.entries(config.retrieval).every(([key, value]) => health?.retrieval?.[key] === value);
  if (health?.status !== 'ready' || health.upstreamCommit !== config.upstream.commit
      || health.indexRevision !== config.upstream.indexRevision || !settingsMatch) {
    throw new Error('BM25 readiness does not match the frozen benchmark configuration');
  }
  return health;
}

export function returnedDocIds(event) {
  if (event?.type !== 'tool' || !TOOLS.includes(event.tool) || event.error) return [];
  const documents = event.tool === 'search' ? event.result : [event.result];
  if (!Array.isArray(documents)) return [];
  return documents.filter(result => typeof result?.docid === 'string').map(result => result.docid);
}

function trialPaths(output, trial) {
  const runDir = join(output, `repeat-${trial.repeat}`, trial.condition);
  const traceDir = join(output, 'traces');
  return {
    runDir, traceDir,
    resultPath: join(runDir, `${trial.queryId}.json`),
    tracePath: join(traceDir, `${trial.id}.jsonl`),
  };
}

async function writeResult(path, result) {
  const temporary = `${path}.${process.pid}.tmp`;
  await writeFile(temporary, JSON.stringify(result, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
  try {
    await link(temporary, path);
  } finally {
    await unlink(temporary);
  }
}

export async function readPartialTrace(path) {
  const data = await readFile(path, 'utf8').catch(error => {
    if (error.code !== 'ENOENT') throw error;
    return null;
  });
  if (data === null) return null;
  return data.split('\n').slice(0, -1).filter(line => line.trim()).map(line => JSON.parse(line));
}

export function interruptedTrial(trial, events, config) {
  const toolEvents = events.filter(event => event.type === 'tool');
  return {
    trial_id: trial.id,
    query_id: trial.queryId,
    condition: trial.condition,
    repeat: trial.repeat,
    status: 'interrupted',
    error: 'Process ended before recording a final result',
    elapsed_ms: events.at(-1)?.timeMs ?? null,
    result: [],
    tool_call_counts: {
      search: toolEvents.filter(event => event.tool === 'search').length,
      get_document: toolEvents.filter(event => event.tool === 'get_document').length,
    },
    retrieved_docids: [...new Set(toolEvents.flatMap(returnedDocIds))],
    usage: events.filter(event => ['usage', 'missing_usage'].includes(event.type)),
    reminders: events.filter(event => event.type === 'reminder'),
    metadata: { model: config.agent.model, trace: `traces/${trial.id}.jsonl` },
  };
}

export async function recordTrial({ trial, question, config, provider, run, output }) {
  const { runDir, traceDir, resultPath, tracePath } = trialPaths(output, trial);
  await Promise.all([mkdir(runDir, { recursive: true }), mkdir(traceDir, { recursive: true })]);
  const log = await open(tracePath, 'wx', 0o600);
  const started = Date.now();
  const counts = Object.fromEntries(TOOLS.map(tool => [tool, 0]));
  const docIds = new Set();
  const usage = [];
  const reminders = [];
  const infrastructure = new AbortController();
  const signal = AbortSignal.any([AbortSignal.timeout(config.timeoutMs), infrastructure.signal]);
  let recordWrites = Promise.resolve();
  function onEvent(event) {
    if (event.type === 'tool' && TOOLS.includes(event.tool)) {
      counts[event.tool]++;
      for (const id of returnedDocIds(event)) docIds.add(id);
      if (event.error && event.failure?.message === BM25_UNAVAILABLE) {
        infrastructure.abort(new Error(BM25_UNAVAILABLE));
      }
    }
    if (['usage', 'missing_usage'].includes(event.type)) usage.push(event);
    if (event.type === 'reminder') reminders.push(event);
    const line = JSON.stringify({ timeMs: Date.now() - started, ...event }) + '\n';
    recordWrites = recordWrites.then(() => log.write(line));
  }
  let runResult;
  try {
    onEvent({ type: 'start', trial, question });
    runResult = await run({
      mode: trial.condition,
      question,
      ...provider,
      signal,
      onEvent,
    });
  } catch (error) {
    runResult = { status: signal.aborted ? 'timeout' : 'failed', answer: '', error: String(error) };
  } finally {
    try {
      await recordWrites;
    } finally {
      await log.close();
    }
  }

  const outage = infrastructure.signal.aborted;
  const answer = !outage && typeof runResult.answer === 'string' ? runResult.answer : '';
  const elapsedMs = Date.now() - started;
  const result = {
    trial_id: trial.id,
    query_id: trial.queryId,
    condition: trial.condition,
    repeat: trial.repeat,
    status: outage ? 'failed' : runResult.status,
    error: outage ? BM25_UNAVAILABLE : runResult.error ?? null,
    elapsed_ms: elapsedMs,
    tool_call_counts: counts,
    retrieved_docids: [...docIds],
    result: answer ? [{ type: 'output_text', output: answer }] : [],
    usage,
    reminders,
    steps: runResult.steps ?? null,
    end_reason: runResult.reason ?? null,
    session_log: runResult.sessionLog ?? null,
    metadata: { model: config.agent.model, trace: `traces/${trial.id}.jsonl` },
  };
  await writeResult(resultPath, result);
  if (outage) throw infrastructure.signal.reason;
  return result.status;
}

export function evaluationConfig(config, provider, stage) {
  if (provider === 'deepseek') return config;
  if (provider !== 'openai' || stage !== 'dev') throw new Error('Use --provider openai with --stage dev');
  const model = { provider, model: 'gpt-6-luna', baseUrl: 'https://api.openai.com/v1', documentedVersion: 'GPT-6 Luna' };
  const standard = {
    input: 0.1,
    cachedInput: 0.01,
    cacheWrite: 0.125,
    output: 0.5,
    longContext: { inputTokensAbove: 272_000, inputMultiplier: 2, outputMultiplier: 1.5 },
  };
  return {
    ...config,
    agent: { ...config.agent, ...model, thinking: undefined },
    checker: { ...config.checker, ...model, maxOutputTokens: 2_400, requestOptions: { reasoning_effort: 'low' } },
    pricingUsdPerMillion: { agent: standard, checker: standard },
    timeoutMs: 900_000,
  };
}

async function main() {
  const { values } = parseArgs({ options: {
    questions: { type: 'string' },
    output: { type: 'string' },
    stage: { type: 'string', default: 'dev' },
    provider: { type: 'string', default: 'deepseek' },
    'query-id': { type: 'string', multiple: true },
    plan: { type: 'boolean' },
    'check-retrieval': { type: 'boolean' },
    resume: { type: 'boolean' },
  } });
  const [split, baseConfig] = await Promise.all([
    readJson(new URL('./split.json', import.meta.url)),
    readJson(new URL('./config.json', import.meta.url)),
  ]);
  const config = evaluationConfig(baseConfig, values.provider, values.stage);
  const retrieval = retrievalBridge(config.retrieval.baseUrl);
  if (values['check-retrieval']) {
    console.log(JSON.stringify(await verifyRetrieval(retrieval, config), null, 2));
    return;
  }
  const schedule = makeSchedule(split, values.stage, values['query-id']);
  if (values.plan) {
    const model = values.provider === 'openai' ? { provider: config.agent.provider, model: config.agent.model } : {};
    console.log(JSON.stringify({ stage: values.stage, ...model, schedule }, null, 2));
    return;
  }
  if (!values.questions || !values.output) throw new Error('Provide --questions and --output');
  const keyName = values.provider === 'openai' ? 'OPENAI_API_KEY' : 'DEEPSEEK_API_KEY';
  const apiKey = process.env[keyName]?.trim();
  if (!apiKey) throw new Error(`${keyName} is required`);
  const [questionData, { runHarnessTask, SYSTEM_PROMPT }, { createOpenAIProgressChecker }] = await Promise.all([
    readFile(values.questions, 'utf8'),
    import('../src/runner.js'),
    import('../src/checker.js'),
  ]);
  const questions = questionMap(questionData.split(/\r?\n/u).filter(line => line.trim()).map(line => JSON.parse(line)));
  if (schedule.some(({ queryId }) => !questions.has(queryId))) throw new Error('Input omits a scheduled question');
  await verifyRetrieval(retrieval, config);
  await mkdir(values.output, { recursive: true });
  const manifestPath = join(values.output, 'manifest.json');
  const manifest = {
    stage: values.stage, config, split, schedule, systemPrompt: SYSTEM_PROMPT,
    questionSha256: createHash('sha256').update(questionData).digest('hex'),
  };
  if (values.resume) {
    const { startedAt: _startedAt, ...original } = await readJson(manifestPath);
    if (JSON.stringify(original) !== JSON.stringify(manifest)) throw new Error('Run inputs differ from the original manifest');
  } else {
    await writeFile(manifestPath, JSON.stringify({ ...manifest, startedAt: new Date().toISOString() }, null, 2) + '\n',
      { flag: 'wx', mode: 0o600 });
  }
  const fetchImpl = values.provider === 'openai' ? createOpenAIPacer({ maxConcurrent: 1 }).fetch : fetch;
  for (const trial of schedule) {
    if (values.resume) {
      const { resultPath, tracePath } = trialPaths(values.output, trial);
      const existing = await readJson(resultPath).catch(error => {
        if (error.code !== 'ENOENT') throw error;
        return null;
      });
      if (existing) {
        if (existing.trial_id !== trial.id) throw new Error(`Wrong trial recorded at ${resultPath}`);
        continue;
      }
      const trace = await readPartialTrace(tracePath);
      if (trace !== null) {
        await writeResult(resultPath, interruptedTrial(trial, trace, config));
        console.log(`${trial.id} interrupted`);
        continue;
      }
    }
    await verifyRetrieval(retrieval, config);
    const checkProgress = trial.condition === 'C'
      ? createOpenAIProgressChecker({ ...config.checker, apiKey, fetchImpl })
      : undefined;
    const status = await recordTrial({
      trial,
      question: questions.get(trial.queryId),
      config,
      provider: {
        ...config.agent,
        apiKey,
        fetchImpl,
        retrieval,
        checkProgress,
        detectorOptions: config.detector,
        systemPrompt: SYSTEM_PROMPT,
      },
      run: runHarnessTask,
      output: values.output,
    });
    console.log(`${trial.id} ${status}`);
  }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) await main();
