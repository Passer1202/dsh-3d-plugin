import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFile, readdir, stat, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual, parseArgs } from 'node:util';
import { estimateRequestUsd } from '../../../evaluation/metrics.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const VALID_STATUS = new Set(['completed', 'budget_exhausted']);
const roles = ['agent', 'checker'];
const isUsage = event => ['usage', 'missing_usage'].includes(event.type);
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const absent = error => {
  if (error.code !== 'ENOENT') throw error;
  return null;
};
const json = bytes => JSON.parse(bytes.toString('utf8'));
const read = path => readFile(path).catch(absent);
const metadata = path => stat(path).catch(absent);
const require = (condition, message) => {
  if (!condition) throw new Error(message);
};
const round = (value, digits = 3) => Number(value.toFixed(digits));
const sum = (rows, value) => rows.reduce((total, row) => total + value(row), 0);
const countBy = (rows, key) => Object.fromEntries(Map.groupBy(rows, key).entries().map(([name, group]) => [name, group.length]));

function trialPaths(directory, { id, repeat, condition, queryId }) {
  return {
    result: join(directory, `repeat-${repeat}`, condition, `${queryId}.json`),
    trace: join(directory, 'traces', `${id}.jsonl`),
  };
}

function emptyCosts() {
  return Object.fromEntries(roles.map(role => [role, { observedUsd: 0, known: 0, missing: 0, reportedTokens: 0 }]));
}

function trackCost(costs, event, rates) {
  const role = costs[event.role];
  require(role && Object.hasOwn(costs, event.role), 'Invalid usage role');
  const usd = event.type === 'usage' ? estimateRequestUsd(event, rates[event.role]) : null;
  if (event.type === 'usage' && Number.isSafeInteger(event.inputTokens) && Number.isSafeInteger(event.outputTokens)) {
    role.reportedTokens += event.inputTokens + event.outputTokens;
  }
  if (Number.isFinite(usd)) {
    role.observedUsd += usd;
    role.known++;
  } else role.missing++;
}

function summarizeCosts(rows) {
  const result = Object.fromEntries(roles.map(role => [role, {
    observedUsd: round(sum(rows, row => row[role].observedUsd), 12),
    known: sum(rows, row => row[role].known),
    missing: sum(rows, row => row[role].missing),
    reportedTokens: sum(rows, row => row[role].reportedTokens),
  }]));
  return { ...result, observedUsd: round(result.agent.observedUsd + result.checker.observedUsd, 12) };
}

function distribution(values) {
  if (!values.length) return null;
  const sorted = values.toSorted((a, b) => a - b);
  const percentile = fraction => sorted[Math.ceil(sorted.length * fraction) - 1];
  const median = (sorted[Math.floor((sorted.length - 1) / 2)] + sorted[Math.floor(sorted.length / 2)]) / 2;
  return { min: sorted[0], median, p95: percentile(0.95), max: sorted.at(-1),
    mean: round(sum(sorted, x => x) / sorted.length) };
}

function lines(bytes) {
  if (!bytes) return [];
  // A killed or active writer may leave part of the last line.
  return bytes.toString('utf8').split('\n').slice(0, -1).filter(Boolean);
}

function trafficSummary(bytes, costs) {
  const rows = lines(bytes).map(JSON.parse).sort((a, b) => a.startedAtMs - b.startedAtMs);
  const sessions = [];
  for (const row of rows) {
    if (!sessions.length || row.id === 1) sessions.push([]);
    sessions.at(-1).push(row);
  }
  const stats = sessions.map(session => {
    const first = session[0].startedAtMs;
    const last = Math.max(...session.map(row => row.finishedAtMs));
    const wallMs = last - first;
    const reservedTokens = sum(session, row => row.estimatedTokens);
    const gaps = session.slice(1).map((row, index) => row.startedAtMs - session[index].startedAtMs);
    const unloggedSlots = Math.max(...session.map(row => row.id)) - new Set(session.map(row => row.id)).size;
    return { first, last, wallMs, gaps, reservedTokens, unloggedSlots };
  });
  let left = 0;
  let rollingTokens = 0;
  let peakRequestsPer60s = 0;
  let peakEstimatedTokensPer60s = 0;
  for (const [right, row] of rows.entries()) {
    rollingTokens += row.estimatedTokens;
    while (row.startedAtMs - rows[left].startedAtMs >= 60_000) rollingTokens -= rows[left++].estimatedTokens;
    peakRequestsPer60s = Math.max(peakRequestsPer60s, right - left + 1);
    peakEstimatedTokensPer60s = Math.max(peakEstimatedTokensPer60s, rollingTokens);
  }
  const activeWallMs = sum(stats, row => row.wallMs);
  const estimatedTokens = sum(stats, row => row.reservedTokens);
  const statuses = countBy(rows, row => String(row.status));
  const usageEvents = sum(roles, role => costs[role].known + costs[role].missing);
  const reportedTokens = sum(roles, role => costs[role].reportedTokens);
  const retryableStatuses = (statuses['429'] ?? 0) + (statuses['503'] ?? 0);
  const unloggedSlots = sum(stats, row => row.unloggedSlots);
  return {
    attempts: rows.length,
    sessions: stats.length,
    statuses,
    http429: statuses['429'] ?? 0,
    http503: statuses['503'] ?? 0,
    transportErrors: rows.filter(row => row.status === null && !row.aborted).length,
    abortedInFlight: rows.filter(row => row.status === null && row.aborted).length,
    logicalUsageEvents: usageEvents,
    httpAttemptsMinusUsageEvents: rows.length - usageEvents,
    applicationHttpRetries: rows.length && !unloggedSlots && !retryableStatuses ? 0 : null,
    applicationHttpRetryUpperBound: rows.length && !unloggedSlots ? retryableStatuses : null,
    unloggedAttemptSlots: unloggedSlots,
    requestWindowWallMs: stats.length ? stats.at(-1).last - stats[0].first : null,
    activeRequestWindowMs: stats.length ? activeWallMs : null,
    activeRequestsPerMinute: activeWallMs ? round(rows.length * 60_000 / activeWallMs) : null,
    activeEstimatedTokensPerMinute: activeWallMs ? round(estimatedTokens * 60_000 / activeWallMs) : null,
    activeReportedTokensPerMinute: activeWallMs ? round(reportedTokens * 60_000 / activeWallMs) : null,
    estimatedTokens,
    reportedTokens,
    peakRequestsPer60s,
    peakEstimatedTokensPer60s,
    maxInFlight: Math.max(0, ...rows.map(row => row.activeAtStart)),
    startIntervalMs: distribution(stats.flatMap(row => row.gaps)),
    queueWaitMs: distribution(rows.map(row => row.waitMs)),
    networkMs: distribution(rows.map(row => row.networkMs)),
  };
}

async function batchFiles(name, progress) {
  const directory = join(HERE, name);
  const [manifestBytes, retainedBytes, marker, requestBytes, active] = await Promise.all([
    read(join(directory, 'manifest.json')), read(join(directory, 'retained.json')),
    metadata(join(directory, 'complete.json')), read(join(directory, 'requests.jsonl')),
    metadata(join(directory, '.runner-active')),
  ]);
  if (!manifestBytes && progress) return null;
  require(manifestBytes && retainedBytes, `Missing ${name} manifest or retained index`);
  const manifest = json(manifestBytes);
  const retained = json(retainedBytes);
  const reused = new Set(retained.retained);
  const ids = manifest.schedule.map(trial => trial.id);
  require(ids.length === new Set(ids).size && reused.size === retained.retained.length
    && [...reused].every(id => ids.includes(id))
    && isDeepStrictEqual(ids.filter(id => !reused.has(id)), retained.scheduledFresh), `Invalid ${name} reuse index`);
  const attemptRoot = join(directory, 'attempts');
  const attemptIds = await readdir(attemptRoot).catch(absent) ?? [];
  require(attemptIds.every(id => retained.scheduledFresh.includes(id)), `Unexpected attempt path in ${name}`);
  const attempts = new Map(await Promise.all(attemptIds.map(async id => {
    const at = join(attemptRoot, id);
    const dirs = (await readdir(at, { withFileTypes: true })).filter(entry => entry.isDirectory());
    return [id, dirs.map(entry => join(at, entry.name)).sort()];
  })));
  return { name, directory, manifest, manifestBytes, retained, retainedBytes, reused, attempts, marker, requestBytes,
    rates: manifest.config.pricingUsdPerMillion, active: Boolean(active) };
}

async function reportProgress(batch) {
  if (!batch) return { started: false };
  const { directory, manifest, reused, attempts, rates } = batch;
  const fresh = manifest.schedule.filter(trial => !reused.has(trial.id));
  const states = await Promise.all(fresh.map(async trial => {
    const published = await metadata(trialPaths(directory, trial).result);
    const paths = await Promise.all((attempts.get(trial.id) ?? []).map(async at => {
      const path = trialPaths(at, trial).trace;
      return await metadata(path) ? path : null;
    }));
    return { published, paths: paths.filter(Boolean) };
  }));
  const costs = emptyCosts();
  const paths = states.flatMap(state => state.paths);
  if (paths.length) {
    // Only usage lines reach this process, even when tool output is large.
    const command = spawn('rg', ['--no-config', '--no-ignore', '--threads', '1', '--no-filename', '--no-line-number',
      '--color', 'never', '^[{]"timeMs":-?[0-9]+,"type":"(usage|missing_usage)"', '--', ...paths],
    { stdio: ['ignore', 'pipe', 'inherit'] });
    const exited = new Promise((resolve, reject) => {
      command.once('error', reject);
      command.once('close', resolve);
    });
    for await (const line of createInterface({ input: command.stdout })) {
      let event;
      try { event = JSON.parse(line); } catch { continue; }
      trackCost(costs, event, rates);
    }
    require([0, 1].includes(await exited), 'Could not extract live usage events');
  }
  const observedCost = summarizeCosts([costs]);
  const publishedCount = states.filter(state => state.published).length;
  return { started: true, active: batch.active, planned: manifest.schedule.length, retained: reused.size,
    freshPublished: publishedCount, freshStarted: attempts.size,
    freshStartedUnpublished: attempts.size - publishedCount, freshNotStarted: fresh.length - attempts.size,
    trialRetries: sum([...attempts.values()], paths => Math.max(0, paths.length - 1)),
    observedFreshCost: observedCost, http: trafficSummary(batch.requestBytes, observedCost) };
}

async function inspect(directory, trial, rates, { published = false, focused = false } = {}) {
  const paths = trialPaths(directory, trial);
  const [resultBytes, traceBytes] = await Promise.all([read(paths.result), read(paths.trace)]);
  const result = resultBytes && json(resultBytes);
  const valid = VALID_STATUS.has(result?.status);
  if (result) require(result.trial_id === trial.id && result.query_id === trial.queryId
    && result.condition === trial.condition && result.repeat === trial.repeat && Array.isArray(result.usage),
  `Mismatched result for ${trial.id}`);
  if (valid || published) {
    require(valid && traceBytes?.at(-1) === 10 && Number.isSafeInteger(result.steps) && result.steps >= 1
      && Array.isArray(result.result) && (result.status === 'completed'
        ? result.result.length === 1 && result.result[0].type === 'output_text' && Boolean(result.result[0].output?.trim())
        : result.result.length === 0), `Invalid published result or trace for ${trial.id}`);
  }
  const costs = emptyCosts();
  const usage = [];
  let elapsedMs = null;
  let step = 0;
  let firstLine = true;
  const documents = new Map();
  const repeats = { eligibleReads: 0, differentFromFirst: 0, differentFromPrevious: 0 };
  for (const line of lines(traceBytes)) {
    const { timeMs, ...event } = JSON.parse(line);
    if (firstLine) {
      require(event.type === 'start' && isDeepStrictEqual(event.trial, trial), `Mismatched trace for ${trial.id}`);
      firstLine = false;
    }
    elapsedMs = timeMs;
    if (isUsage(event)) {
      usage.push(event);
      trackCost(costs, event, rates);
      if (event.role === 'agent') step++;
    }
    if (!focused || event.type !== 'tool' || event.tool !== 'get_document' || event.source || event.error
      || event.result?.truncated !== true || typeof event.result.text !== 'string'
      || event.arguments?.doc_id !== event.result.docid) continue;
    const { docid, text } = event.result;
    const digest = sha(text);
    const previous = documents.get(docid);
    if (!previous) documents.set(docid, { step, first: digest, last: digest });
    else if (previous.step < step) {
      repeats.eligibleReads++;
      if (previous.first !== digest) repeats.differentFromFirst++;
      if (previous.last !== digest) repeats.differentFromPrevious++;
      previous.last = digest;
    }
  }
  if (result) require(isDeepStrictEqual(usage, result.usage), `Usage differs between result and trace for ${trial.id}`);
  return { valid, status: result?.status ?? 'interrupted', steps: result?.steps ?? null,
    elapsedMs: result?.elapsed_ms ?? elapsedMs, costs, ...(focused && { repeats }),
    resultSha256: resultBytes ? sha(resultBytes) : null, traceSha256: traceBytes ? sha(traceBytes) : null,
    partialTraceLine: Boolean(traceBytes?.length && traceBytes.at(-1) !== 10) };
}

async function buildReceipt(batch) {
  const { name, directory, manifest, retained, reused, rates, attempts, marker } = batch;
  const markerBytes = await read(join(directory, 'complete.json'));
  require(marker && markerBytes && json(markerBytes).recorded === manifest.schedule.length, `${name} is not complete`);
  require(batch.requestBytes?.length, `${name} has no request ledger`);
  const source = join(HERE, '..', retained.source);
  const sourceManifest = await read(join(source, 'manifest.json'));
  require(sourceManifest && sha(sourceManifest) === retained.sourceManifestSha256, `Reuse manifest differs for ${name}`);
  const trials = [];
  const failures = [];
  for (const trial of manifest.schedule) {
    const { id, queryId, condition } = trial;
    const focused = name === 'focused' && condition === 'C';
    const info = await inspect(directory, trial, rates, { published: true, focused });
    const origin = reused.has(id) ? 'retained' : 'fresh';
    if (origin === 'retained') {
      const from = trialPaths(source, trial);
      const [result, trace] = await Promise.all([read(from.result), read(from.trace)]);
      require(result && sha(result) === info.resultSha256 && trace && sha(trace) === info.traceSha256,
        `Retained files differ for ${name}/${id}`);
    } else {
      let matching = 0;
      for (const attempt of attempts.get(id) ?? []) {
        const row = await inspect(attempt, trial, rates);
        if (row.valid) {
          require(row.resultSha256 === info.resultSha256 && row.traceSha256 === info.traceSha256,
            `Complete attempt differs from published ${name}/${id}`);
          matching++;
        } else {
          const { valid, steps, ...details } = row;
          failures.push({ id, attempt: attempt.slice(directory.length + 1), ...details });
        }
      }
      require(matching === 1, `Expected exactly one published attempt for ${name}/${id}`);
    }
    const { valid, partialTraceLine, ...details } = info;
    require(details.steps <= manifest.config.agent.maxSteps, `Exceeded max steps for ${name}/${id}`);
    trials.push({ id, queryId, condition, origin, ...details });
  }
  const warm = trials.filter(row => row.origin === 'retained');
  const fresh = trials.filter(row => row.origin === 'fresh');
  const summary = rows => ({ count: rows.length, statuses: countBy(rows, row => row.status),
    elapsedTrialMs: distribution(rows.map(row => row.elapsedMs).filter(Number.isFinite)),
    cost: summarizeCosts(rows.map(row => row.costs)) });
  const newCost = summarizeCosts([...fresh, ...failures].map(row => row.costs));
  const rereads = trials.filter(row => row.repeats);
  return {
    manifestSha256: sha(batch.manifestBytes),
    retainedSha256: sha(batch.retainedBytes),
    completionSha256: sha(markerBytes),
    requestsSha256: batch.requestBytes ? sha(batch.requestBytes) : null,
    wallElapsedMs: Math.round(marker.mtimeMs - Date.parse(manifest.startedAt)),
    startedAt: manifest.startedAt,
    endedAt: new Date(marker.mtimeMs).toISOString(),
    retained: summary(warm),
    fresh: summary(fresh),
    failed: summary(failures),
    newCost,
    trialRetries: sum([...attempts.values()], paths => Math.max(0, paths.length - 1)),
    http: trafficSummary(batch.requestBytes, newCost),
    arms: Object.fromEntries(['A', 'C'].map(condition => [condition, summary(trials.filter(row => row.condition === condition))])),
    ...(rereads.length && { repeatedReads: {
      eligibleReads: sum(rereads, row => row.repeats.eligibleReads),
      differentFromFirst: sum(rereads, row => row.repeats.differentFromFirst),
      differentFromPrevious: sum(rereads, row => row.repeats.differentFromPrevious),
      changedQuestionIds: rereads.filter(row => row.repeats.differentFromFirst > 0).map(row => row.queryId),
    } }),
    trials,
    failures,
  };
}

const { values } = parseArgs({ options: { progress: { type: 'boolean' } } });
const [current, focused] = await Promise.all(['current', 'focused'].map(name => batchFiles(name, values.progress)));
if (values.progress) {
  const result = await reportProgress(current);
  console.log(JSON.stringify({ current: result, focused: await reportProgress(focused) }, null, 2));
} else {
  const config = batch => ({ ...batch.manifest.config,
    detector: { ...batch.manifest.config.detector, focusRepeatedDocument: false } });
  require(current.manifest.config.detector.focusRepeatedDocument !== true
    && focused.manifest.config.detector.focusRepeatedDocument === true
    && isDeepStrictEqual(config(current), config(focused))
    && ['schedule', 'questionSha256', 'confirmationProtocolSha256', 'sourceHashes', 'nodeVersion', 'systemPrompt']
      .every(key => isDeepStrictEqual(current.manifest[key], focused.manifest[key])),
  'Current and focused batches have different frozen inputs');
  const a = await buildReceipt(current);
  const b = await buildReceipt(focused);
  const average = arm => round(arm.cost.observedUsd / arm.count, 12);
  const receipt = { schemaVersion: 1, currency: 'USD', billingBasis: 'Returned usage at frozen manifest rates',
    httpRetryBasis: 'Application retries follow HTTP 429 or 503. Their count is zero with neither status and otherwise '
      + 'bounded by their combined count. The HTTP and logical event totals are reported separately because logs '
      + 'have no request correlation ID.',
    current: a, focused: b,
    totalNewCost: summarizeCosts([a.newCost, b.newCost]),
    wallElapsedMs: Date.parse(b.endedAt) - Date.parse(a.startedAt),
    pairedObservedUsdPerTrial: { currentC: average(a.arms.C), focusedC: average(b.arms.C),
      delta: round(average(b.arms.C) - average(a.arms.C), 12) },
  };
  await writeFile(join(HERE, 'receipts.json'), JSON.stringify(receipt, null, 2) + '\n', { mode: 0o600 });
  console.log('Wrote receipts.json');
}
