import { strict as assert } from 'node:assert';
import { createHash } from 'node:crypto';
import { readFile, readdir, stat } from 'node:fs/promises';
import { join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { estimateRequestUsd } from '../../../evaluation/metrics.mjs';

const previous = fileURLToPath(new URL('../iteration-v10/', import.meta.url));
const finalStatuses = new Set(['completed', 'budget_exhausted']);
const decoder = new TextDecoder('utf-8', { fatal: true });
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const json = bytes => JSON.parse(decoder.decode(bytes));
const load = async path => json(await readFile(path));
const usageEvent = event => event.type === 'usage' || event.type === 'missing_usage';
const near = (actual, expected) => assert.ok(Number.isFinite(expected) && Math.abs(actual - expected) < 1e-10,
  `Recorded cost ${actual} differs from ${expected}`);

async function optional(path) {
  try { return await readFile(path); } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    return null;
  }
}

function paths(directory, trial) {
  return {
    result: join(directory, 'repeat-1', trial.condition, `${trial.queryId}.json`),
    trace: join(directory, 'traces', `${trial.id}.jsonl`),
  };
}

async function sameFile(first, second) {
  try {
    const [a, b] = await Promise.all([stat(first, { bigint: true }), stat(second, { bigint: true })]);
    return a.dev === b.dev && a.ino === b.ino;
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    return false;
  }
}

// Interrupted appends can leave a partial UTF-8 code point or JSON object.
function traceEvents(bytes, allowPartial) {
  if (!bytes) return { events: [], partial: true };
  const tail = bytes.lastIndexOf(10) + 1;
  const lines = decoder.decode(bytes.subarray(0, tail)).split('\n').filter(line => line.trim());
  const events = lines.map(line => JSON.parse(line));
  if (tail < bytes.length) {
    try { events.push(json(bytes.subarray(tail))); } catch (error) {
      if (!allowPartial) throw error;
      return { events, partial: true };
    }
  }
  return { events, partial: !events.length };
}

async function inspect(directory, trial, config, question, metric = null) {
  const files = paths(directory, trial);
  const [resultBytes, traceBytes] = await Promise.all([optional(files.result), optional(files.trace)]);
  const record = resultBytes && json(resultBytes);
  const status = record?.status ?? 'interrupted';
  if (metric) assert.ok(record && traceBytes && finalStatuses.has(status), `Unpublished or incomplete: ${trial.id}`);
  else assert.ok(!finalStatuses.has(status), `Second valid attempt for ${trial.id}`);
  const { events, partial } = traceEvents(traceBytes, !metric);
  if (events.length) {
    assert.equal(events[0].type, 'start');
    assert.deepEqual(events[0].trial, trial);
    assert.equal(events[0].question, question);
  }
  if (record) {
    assert.equal(record.trial_id, trial.id);
    assert.equal(record.query_id, trial.queryId);
    assert.equal(record.repeat, trial.repeat);
    assert.equal(record.condition, trial.condition);
  }
  let usage = events.filter(usageEvent).map(({ timeMs: _time, ...event }) => event);
  // A complete result is written only after the queued trace appends have flushed.
  if (record && !partial) assert.deepEqual(usage, record.usage);
  if (record && partial) {
    const shared = Math.min(usage.length, record.usage.length);
    assert.deepEqual(usage.slice(0, shared), record.usage.slice(0, shared));
    if (record.usage.length > shared) usage = record.usage;
  }
  if (metric) {
    assert.equal(partial, false);
    assert.deepEqual(usage, metric.observedUsage);
    assert.equal(status, metric.status);
    assert.equal(record.steps, metric.steps);
    assert.equal(record.steps, record.session_log.filter(event => event.type === 'step/start').length);
    const ends = record.session_log.filter(event => event.type === 'turn/end').map(event => event.data.reason);
    assert.deepEqual(ends, [record.end_reason]);
    const reason = record.end_reason.kind;
    assert.ok(status === 'completed' ? reason === 'completed' :
      reason === 'max-tokens' || (reason === 'blocked' && record.steps === config.agent.maxSteps));
  }
  const counts = { agent: 0, checker: 0 };
  const cost = { agent: 0, checker: 0 };
  let missing = 0;
  for (const event of usage) {
    assert.ok(Object.hasOwn(counts, event.role));
    counts[event.role]++;
    const value = event.type === 'usage' ? estimateRequestUsd(event, config.pricingUsdPerMillion[event.role]) : null;
    if (value === null) missing++;
    else {
      assert.ok(Number.isFinite(value) && value >= 0);
      cost[event.role] += value;
    }
  }
  // Route recovery can issue a check without a route_reset if its proposal was rejected.
  const minimumChecks = events.filter(e => ['answer_audit', 'planning', 'route_reset'].includes(e.type)
    || (e.type === 'detection' && e.check)).length;
  const requiredAgentCalls = record?.steps ?? 0;
  missing += Math.max(0, requiredAgentCalls - counts.agent) + Math.max(0, minimumChecks - counts.checker);
  const total = cost.agent + cost.checker;
  if (metric) {
    assert.ok(counts.agent <= requiredAgentCalls);
    near(total, metric.estimatedUsdLowerBound);
    if (metric.estimatedUsd !== null) near(total, metric.estimatedUsd);
    for (const role of Object.keys(cost)) {
      if (metric[role]?.estimatedUsd != null) near(cost[role], metric[role].estimatedUsd);
    }
  }
  return {
    id: trial.id, status, steps: record?.steps ?? null, endReason: record?.end_reason?.kind ?? null,
    usageEvents: counts, missingUsageCount: missing, traceMissingOrPartial: partial,
    eventCoverageComplete: Boolean(metric && !partial && missing === 0 && metric.estimatedUsd !== null),
    observedUsd: { ...cost, total }, traceSha256: traceBytes && hash(traceBytes), resultSha256: resultBytes && hash(resultBytes),
  };
}

async function account(runs, metricsPath) {
  assert.deepEqual(await load(join(runs, 'complete.json')), { recorded: 48 }, 'The 24 pairs must be complete');
  const manifestBytes = await readFile(join(runs, 'manifest.json'));
  const manifest = json(manifestBytes);
  const metrics = await load(metricsPath);
  assert.equal(metrics.runManifestSha256, hash(manifestBytes));
  assert.deepEqual(metrics.pricingUsdPerMillion, manifest.config.pricingUsdPerMillion);
  const a = manifest.schedule.filter(t => t.condition === 'A');
  const c = manifest.schedule.filter(t => t.condition === 'C');
  assert.equal(a.length, 24);
  assert.equal(c.length, 24);
  assert.deepEqual(new Set(a.map(t => t.queryId)), new Set(c.map(t => t.queryId)));
  assert.equal(new Set(a.map(t => t.queryId)).size, 24);
  const candidates = new Set(c.map(t => t.id));
  const rowById = new Map(metrics.rows.map(row => [row.id, row]));
  assert.equal(rowById.size, 48);
  assert.equal(metrics.rows.length, 48);
  const priorBytes = await readFile(join(previous, 'sampling-receipts.json'));
  const questionBytes = await readFile(join(previous, 'development-questions.jsonl'));
  assert.equal(hash(questionBytes), manifest.questionSha256);
  const questions = new Map(traceEvents(questionBytes, false).events.map(row => [row.query_id, row.query]));
  assert.deepEqual(new Set(questions.keys()), new Set(a.map(t => t.queryId)));
  const provenance = await load(join(runs, 'baseline-a-provenance.json'));
  assert.equal(hash(priorBytes), provenance.sourceReceiptSha256);
  const priorById = new Map(json(priorBytes).trials.map(row => [row.id, row]));
  const attemptsRoot = join(runs, 'attempts');
  const parents = await readdir(attemptsRoot, { withFileTypes: true });
  assert.ok(parents.every(entry => entry.isDirectory() && candidates.has(entry.name)));
  assert.equal(parents.length, candidates.size);
  const trials = [], discarded = [];
  let retainedOfficialUsd = 0, freshValidCandidateUsd = 0;
  for (const trial of manifest.schedule) {
    assert.match(trial.queryId, /^\d+$/u);
    assert.equal(trial.repeat, 1);
    assert.equal(trial.id, `${trial.queryId}-${trial.condition}-1`);
    const metric = rowById.get(trial.id);
    assert.ok(metric && metric.condition === trial.condition && metric.queryId === trial.queryId && metric.repeat === 1);
    const question = questions.get(trial.queryId);
    const verified = await inspect(runs, trial, manifest.config, question, metric);
    const prior = priorById.get(trial.id);
    const published = paths(runs, trial);
    if (trial.condition === 'A') {
      for (const key of ['trace', 'result']) {
        assert.equal(verified[`${key}Sha256`], prior[key].sha256);
        assert.ok(await sameFile(published[key], join(previous, prior[key].path)), `Unverified retained A: ${trial.id}`);
      }
      retainedOfficialUsd += verified.observedUsd.total;
    } else {
      assert.notEqual(verified.traceSha256, prior.trace.sha256, `C reuses a previous trace: ${trial.id}`);
      const family = join(attemptsRoot, trial.id);
      const attempts = await readdir(family, { withFileTypes: true });
      for (const entry of attempts.sort((x, y) => x.name.localeCompare(y.name))) {
        assert.ok(entry.isDirectory() && entry.name.startsWith('attempt-'));
        const directory = join(family, entry.name);
        const original = paths(directory, trial);
        const [resultMatch, traceMatch] = await Promise.all([
          sameFile(original.result, published.result), sameFile(original.trace, published.trace),
        ]);
        assert.equal(resultMatch, traceMatch, `Partly linked C record: ${trial.id}`);
        if (resultMatch) {
          assert.equal(verified.attemptDirectory, undefined, `Multiple published attempts: ${trial.id}`);
          verified.attemptDirectory = relative(runs, directory);
        } else {
          discarded.push({ attemptDirectory: relative(runs, directory), ...await inspect(directory, trial, manifest.config, question) });
        }
      }
      assert.ok(verified.attemptDirectory, `Fresh C lacks its own published attempt: ${trial.id}`);
      freshValidCandidateUsd += verified.observedUsd.total;
    }
    trials.push(verified);
  }
  const discardedObservedUsd = discarded.reduce((sum, item) => sum + item.observedUsd.total, 0);
  return {
    eventCoverageComplete: trials.every(item => item.eventCoverageComplete),
    retainedOfficialUsd, freshValidCandidateUsd, discardedAttemptCount: discarded.length,
    discardedObservedUsd, newSamplingObservedUsd: freshValidCandidateUsd + discardedObservedUsd,
    currency: 'USD', excludesJudgeUsage: true, providerInvoiceReconciled: false, transportRetryCount: null,
    costBasis: 'Observed provider token usage at frozen prices. Missing usage, interrupted requests and unlogged transport retries can make estimates lower bounds.',
    trials, discardedAttempts: discarded,
  };
}

const [, , runs, metrics] = process.argv;
if (!runs || !metrics) throw new Error('Usage: node attempt-costs.mjs RUNS_DIRECTORY METRICS_JSON');
console.log(JSON.stringify(await account(resolve(runs), resolve(metrics))));
