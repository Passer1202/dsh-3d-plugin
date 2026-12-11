import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { CONDITIONS, interruptedTrial, readJson, readJsonLines, readPartialTrace, returnedDocIds } from './run.mjs';

const average = values => values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
const nonnegative = value => Number.isSafeInteger(value) && value >= 0;
const incompleteBilling = new Set(['failed', 'cancelled', 'timeout', 'interrupted']);

export function parseEvidence(contents) {
  const mapping = new Map();
  for (const line of contents.trim().split(/\r?\n/u)) {
    const [query, , doc, relevance] = line.trim().split(/\s+/u);
    if (Number(relevance) <= 0) continue;
    if (!query || !doc || !Number.isFinite(Number(relevance))) throw new Error('Invalid evidence qrel');
    if (!mapping.has(query)) mapping.set(query, new Set());
    mapping.get(query).add(doc);
  }
  return mapping;
}

export function evidenceCurve(events, evidence) {
  const retrieved = new Set();
  const curve = [0];
  for (const event of events) {
    if (event.type !== 'tool' || !['search', 'get_document'].includes(event.tool)) continue;
    for (const id of returnedDocIds(event)) {
      if (evidence.has(id)) retrieved.add(id);
    }
    curve.push(retrieved.size / evidence.size);
  }
  return curve;
}

export function estimateRequestUsd(event, rates) {
  const { inputTokens, outputTokens, cachedInputTokens } = event;
  if (!rates || ![inputTokens, outputTokens, cachedInputTokens].every(nonnegative)) return null;

  // Older manifests have no separate cache-write rate. OpenAI's optional
  // cache_write_tokens field defaults to zero when omitted.
  const reportedWrites = event.raw?.prompt_tokens_details?.cache_write_tokens;
  const writeTokens = rates.cacheWrite === undefined || reportedWrites === undefined ? 0 : reportedWrites;
  if (!nonnegative(writeTokens) || cachedInputTokens + writeTokens > inputTokens) return null;

  const input = (inputTokens - cachedInputTokens - writeTokens) * rates.input
    + cachedInputTokens * rates.cachedInput + writeTokens * (rates.cacheWrite ?? rates.input);
  const output = outputTokens * rates.output;
  const longContext = rates.longContext;
  return (longContext && inputTokens > longContext.inputTokensAbove
    ? input * longContext.inputMultiplier + output * longContext.outputMultiplier
    : input + output) / 1_000_000;
}

function usageForRole(role, events, config, checks, status) {
  const usage = events.filter(event => event.role === role);
  if (role === 'checker' && !checks && !usage.length && !incompleteBilling.has(status)) {
    return { inputTokens: 0, outputTokens: 0, cachedInputTokens: 0, estimatedUsd: 0 };
  }
  if (!usage.length || (role === 'checker' && usage.length < checks)
      || incompleteBilling.has(status)) return null;
  const totals = { inputTokens: 0, outputTokens: 0, cachedInputTokens: 0, estimatedUsd: 0 };
  const rates = config.pricingUsdPerMillion[role];
  let cacheKnown = true;
  let costKnown = true;
  for (const event of usage) {
    const { inputTokens, outputTokens, cachedInputTokens } = event;
    if (!nonnegative(inputTokens) || !nonnegative(outputTokens)) return null;
    totals.inputTokens += inputTokens;
    totals.outputTokens += outputTokens;
    if (!nonnegative(cachedInputTokens) || cachedInputTokens > inputTokens) {
      cacheKnown = false;
    } else totals.cachedInputTokens += cachedInputTokens;
    const cost = estimateRequestUsd(event, rates);
    if (Number.isFinite(cost)) totals.estimatedUsd += cost;
    else costKnown = false;
  }
  if (!cacheKnown) totals.cachedInputTokens = null;
  if (!costKnown) totals.estimatedUsd = null;
  return totals;
}

export function summarizeRows(rows) {
  return Object.fromEntries(CONDITIONS.map(condition => {
    const group = rows.filter(row => row.condition === condition);
    const attempted = group.filter(row => row.status !== 'unrecorded');
    const costs = group.map(row => row.estimatedUsd).filter(cost => cost !== null);
    const judged = group.filter(row => row.correct !== null);
    const successful = group.filter(row => row.correct === true);
    const correct = successful.length;
    const correctAnswerSteps = successful.map(({ id, queryId, repeat, steps }) => ({ trialId: id, queryId, repeat, steps: steps ?? null }));
    const knownCorrectSteps = correctAnswerSteps.map(row => row.steps).filter(Number.isSafeInteger);
    const averageCost = costs.length === group.length ? average(costs) : null;
    const maxCalls = Math.max(0, ...attempted.map(row => row.curve.length - 1));
    const coverageCurve = Array.from({ length: maxCalls + 1 }, (_, callIndex) => ({
      calls: callIndex,
      meanRecall: average(attempted.map(row => row.curve[Math.min(callIndex, row.curve.length - 1)])),
      observedAtLeast: attempted.filter(row => row.curve.length > callIndex).length,
    }));
    const meanTokens = (role, field) => {
      const values = group.map(row => row[role]?.[field] ?? null);
      return values.includes(null) ? null : average(values);
    };
    return [condition, {
      scheduled: group.length,
      recorded: attempted.length,
      statuses: Object.fromEntries([...new Set(group.map(row => row.status))].map(
        status => [status, group.filter(row => row.status === status).length],
      )),
      knownCorrect: correct,
      correctAnswerSteps,
      averageStepsWhenCorrect: average(knownCorrectSteps),
      correctAnswersWithKnownSteps: knownCorrectSteps.length,
      missingVerdicts: group.length - judged.length,
      accuracy: judged.length === group.length ? average(group.map(row => Number(row.correct))) : null,
      accuracyLowerBound: group.length ? correct / group.length : null,
      evidenceRecall: attempted.length === group.length ? average(group.map(row => row.recall)) : null,
      averageSearchCalls: attempted.length === group.length ? average(group.map(row => row.search)) : null,
      averageReadCalls: attempted.length === group.length ? average(group.map(row => row.read)) : null,
      averageToolCalls: attempted.length === group.length ? average(group.map(row => row.search + row.read)) : null,
      averagePivotSearches: attempted.length === group.length ? average(group.map(row => row.pivotSearches ?? 0)) : null,
      averageInputTokens: {
        agent: meanTokens('agent', 'inputTokens'),
        checker: meanTokens('checker', 'inputTokens'),
      },
      averageOutputTokens: {
        agent: meanTokens('agent', 'outputTokens'),
        checker: meanTokens('checker', 'outputTokens'),
      },
      averageEstimatedUsd: averageCost,
      totalEstimatedUsdLowerBound: group.reduce((sum, row) => sum + (row.estimatedUsdLowerBound ?? row.estimatedUsd ?? 0), 0),
      runsWithKnownCost: costs.length,
      coverageCurve,
    }];
  }));
}

function bootstrapInterval(values) {
  if (values.length < 2) return null;
  const samples = [];
  let state = 124003;
  for (let sample = 0; sample < 10_000; sample++) {
    let total = 0;
    for (let draw = 0; draw < values.length; draw++) {
      state = (Math.imul(1664525, state) + 1013904223) >>> 0;
      const index = Math.floor(state / 0x100000000 * values.length);
      total += values[index];
    }
    samples.push(total / values.length);
  }
  samples.sort((left, right) => left - right);
  const percentile = fraction => samples[Math.floor(fraction * (samples.length - 1))];
  return [percentile(0.025), percentile(0.975)];
}

export function comparePairedRows(rows) {
  const questions = new Map();
  for (const row of rows) {
    if (!questions.has(row.queryId)) questions.set(row.queryId, new Map());
    const repeats = questions.get(row.queryId);
    if (!repeats.has(row.repeat)) repeats.set(row.repeat, {});
    repeats.get(row.repeat)[row.condition] = row;
  }
  const metrics = {
    accuracy: row => typeof row?.correct === 'boolean' ? Number(row.correct) : null,
    evidenceRecall: row => row?.recall,
    toolCalls: row => row?.search + row?.read,
    stepsToCorrectAnswer: row => row?.stepsToCorrectAnswer,
    estimatedUsd: row => row?.estimatedUsd,
  };
  const contrasts = [['B', 'A'], ['C', 'B'], ['C', 'A']];
  return Object.fromEntries(contrasts.map(([treatment, reference]) => {
    const results = Object.entries(metrics).map(([metric, pick]) => {
      const means = [];
      let pairedRuns = 0;
      for (const repeats of questions.values()) {
        const differences = [...repeats.values()].map(conditions => {
          const after = pick(conditions[treatment]);
          const before = pick(conditions[reference]);
          return Number.isFinite(after) && Number.isFinite(before) ? after - before : null;
        });
        if (differences.includes(null)) continue;
        means.push(average(differences));
        pairedRuns += differences.length;
      }
      return [metric, {
        questions: means.length,
        pairedRuns,
        meanDifference: average(means),
        interval95: bootstrapInterval(means),
      }];
    });
    return [`${treatment}-${reference}`, Object.fromEntries(results)];
  }));
}

function perTrial({ trial, run, events, evidence, judge, config }) {
  if (!run) return {
    ...trial, status: 'unrecorded', correct: null, steps: null, stepsToCorrectAnswer: null, estimatedUsd: null,
  };
  if (!evidence?.size) throw new Error(`Missing qrel for ${trial.queryId}`);
  const retrieved = new Set(run.retrieved_docids);
  const recall = [...evidence].filter(id => retrieved.has(id)).length / evidence.size;
  const curve = evidenceCurve(events, evidence);
  if (curve.at(-1) !== recall) throw new Error(`Trace/run recall mismatch for ${trial.id}`);
  const checks = events.filter(event => ['planning', 'answer_audit'].includes(event.type) || (event.type === 'detection' && event.check)).length;
  const agent = usageForRole('agent', run.usage, config, checks, run.status);
  const checker = usageForRole('checker', run.usage, config, checks, run.status);
  const estimatedUsd = [agent?.estimatedUsd, checker?.estimatedUsd].every(Number.isFinite)
    ? agent.estimatedUsd + checker.estimatedUsd
    : null;
  const estimatedUsdLowerBound = estimatedUsd ?? run.usage.reduce((sum, event) => {
    const cost = estimateRequestUsd(event, config.pricingUsdPerMillion[event.role]);
    return Number.isFinite(cost) ? sum + cost : sum;
  }, 0);
  const answer = run.result.at(-1)?.output;
  const hasAnswer = run.status === 'completed' && typeof answer === 'string' && answer.trim().length > 0;
  const correct = hasAnswer ? judge?.correct ?? null : false;
  const loggedSteps = run.session_log?.filter(event => event.type === 'step/start').length;
  const steps = Number.isSafeInteger(run.steps) && run.steps >= 0 ? run.steps : loggedSteps || null;
  return {
    ...trial,
    status: run.status,
    correct,
    steps,
    stepsToCorrectAnswer: correct === true ? steps : null,
    recall,
    search: run.tool_call_counts.search,
    read: run.tool_call_counts.get_document,
    pivotSearches: events.filter(event => event.type === 'tool' && event.source === 'pivot').length,
    agent,
    checker,
    estimatedUsd,
    estimatedUsdLowerBound,
    observedUsage: run.usage,
    curve,
  };
}

async function main() {
  const { values } = parseArgs({ options: {
    runs: { type: 'string' },
    qrels: { type: 'string' },
    judgments: { type: 'string' },
    output: { type: 'string' },
  } });
  if (!values.runs || !values.qrels || !values.output) {
    throw new Error('Provide --runs, --qrels and --output');
  }
  const manifestBytes = await readFile(join(values.runs, 'manifest.json'));
  const manifest = JSON.parse(manifestBytes.toString('utf8'));
  const qrels = await readFile(values.qrels);
  const blobHash = createHash('sha1').update(`blob ${qrels.length}\0`).update(qrels).digest('hex');
  if (blobHash !== manifest.split.source_git_blob) throw new Error('Qrels differ from the pinned official evidence labels');
  const evidence = parseEvidence(qrels.toString('utf8'));
  const judgments = values.judgments ? await readJsonLines(values.judgments) : [];
  const byId = new Map(judgments.map(row => [row.trial_id, row]));
  if (byId.size !== judgments.length) throw new Error('Duplicate judgment trial IDs');
  const rows = [];
  for (const trial of manifest.schedule) {
    const path = join(values.runs, `repeat-${trial.repeat}`, trial.condition, `${trial.queryId}.json`);
    let run = await readJson(path).catch(error => {
      if (error.code !== 'ENOENT') throw error;
      return null;
    });
    if (run && run.trial_id !== trial.id) throw new Error(`Wrong trial record at ${path}`);
    const tracePath = join(values.runs, 'traces', `${trial.id}.jsonl`);
    const events = run && run.status !== 'interrupted' ? await readJsonLines(tracePath) : await readPartialTrace(tracePath);
    if (!run && events) run = interruptedTrial(trial, events, manifest.config);
    rows.push(perTrial({ trial, run, events: events ?? [], evidence: evidence.get(trial.queryId), judge: byId.get(trial.id), config: manifest.config }));
  }
  const summary = {
    stage: manifest.stage,
    runManifestSha256: createHash('sha256').update(manifestBytes).digest('hex'),
    costBasis: 'Estimate using the rates frozen in the run manifest and actual API usage. Invoices and judge usage are separate.',
    pricingUsdPerMillion: manifest.config.pricingUsdPerMillion,
    groups: summarizeRows(rows),
    pairedComparisons: comparePairedRows(rows),
    judgeModels: [...new Set(judgments.map(row => row.judge_model).filter(Boolean))],
    judgeUsage: judgments.filter(row => row.usage).map(row => ({
      trialId: row.trial_id, model: row.judge_model, usage: row.usage,
    })),
    rows,
  };
  await writeFile(values.output, JSON.stringify(summary, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) await main();
