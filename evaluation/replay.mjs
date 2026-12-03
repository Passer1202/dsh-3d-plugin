import { writeFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { createOpenAIProgressChecker } from '../src/checker.js';
import { createDetector } from '../src/detector.js';
import { createUpstreamReplay, loadPublishedGuard } from '../scripts/reproduce-upstream.js';
import { CONDITIONS, readJson, readJsonLines } from './run.mjs';

export function extractPrefix(run, trace, throughStep) {
  if (run.condition !== 'A' || !Array.isArray(run.session_log)) throw new Error('Provide a completed original-condition session log');
  if (!Number.isSafeInteger(throughStep) || throughStep < 1) throw new Error('Provide a positive step boundary');
  const question = trace.find(event => event.type === 'start')?.question;
  if (!question) throw new Error('Trace has no task question');
  const observations = new Map(trace.filter(event => event.type === 'tool').map(event => [event.callId, event]));
  const batches = [];
  let step = 0;
  let batch = null;
  for (const event of run.session_log) {
    if (event.type === 'step/start') {
      step++;
      if (step > throughStep) break;
      batch = [];
      batches.push(batch);
    }
    if (event.type !== 'tool/call' || !batch) continue;
    const observation = observations.get(event.data.callId);
    if (!observation) throw new Error('Trace missing a started tool call at the selected boundary');
    const { tool, arguments: args, documents, error } = observation;
    batch.push({ tool, arguments: args, documents, error });
  }
  if (step < throughStep) throw new Error('Requested step is beyond the session log');
  return {
    id: `${run.trial_id}-step-${throughStep}`,
    queryId: run.query_id,
    question,
    batches: batches.filter(calls => calls.length),
    annotations: [],
    consensus: null,
  };
}

function validLabel(label, boundaries) {
  return label && typeof label.stalled === 'boolean' && typeof label.rationale === 'string' && label.rationale.trim()
    && (label.stalled ? boundaries.has(label.earliestCall) : label.earliestCall === null);
}

export function validateFragments(rows, split) {
  if (rows.length !== 40) throw new Error('Expected exactly 40 reviewed fragments');
  const fragmentIds = new Set();
  let stalled = 0;
  for (const fragment of rows) {
    if (typeof fragment.id !== 'string' || !fragment.id || fragmentIds.has(fragment.id)
        || !split.replay_pool.includes(fragment.queryId) || !fragment.question?.trim()) {
      throw new Error('Duplicate fragment or fragment outside the fixed replay pool');
    }
    fragmentIds.add(fragment.id);
    let calls = 0;
    const boundaries = new Set();
    for (const batch of fragment.batches) {
      if (!Array.isArray(batch) || !batch.length || batch.some(call => (
        !['search', 'get_document'].includes(call.tool)
        || !call.arguments || !Array.isArray(call.documents)
      ))) throw new Error(`Invalid observation batch at ${fragment.id}`);
      calls += batch.length;
      boundaries.add(calls);
    }
    const { annotations, consensus } = fragment;
    if (!Array.isArray(annotations) || annotations.length !== 2
        || new Set(annotations.map(label => label.annotator)).size !== 2
        || annotations.some(label => typeof label.annotator !== 'string' || !label.annotator.trim() || !validLabel(label, boundaries))
        || !validLabel(consensus, boundaries)
        || (consensus.stalled && calls < consensus.earliestCall + 2)) {
      throw new Error(`Invalid or incomplete consensus at ${fragment.id}`);
    }
    if (consensus.stalled) stalled++;
  }
  if (stalled !== 20) throw new Error('Expected 20 stalled and 20 normal fragments');
}

export async function evaluateFragment(fragment, baseline, checkProgress, detectorOptions) {
  const detectors = Object.fromEntries(['B', 'C'].map(mode => [
    mode, createDetector({ ...detectorOptions, mode, question: fragment.question, checkProgress }),
  ]));
  const reminders = { A: [], B: [], C: [] };
  const checks = [];
  const { stalled, earliestCall } = fragment.consensus;
  let calls = 0;
  for (const batch of fragment.batches) {
    if (stalled && calls >= earliestCall + 2) break;
    for (const notice of await baseline(batch)) {
      reminders.A.push({ ...notice, triggerCallId: notice.callId, callId: calls + batch.length });
    }
    for (const call of batch) {
      for (const detector of Object.values(detectors)) detector.record(call);
    }
    for (const [mode, detector] of Object.entries(detectors)) {
      const result = await detector.flush();
      if (result?.reminder) reminders[mode].push(result.reminder);
      if (result?.check) checks.push(result.check);
    }
    calls += batch.length;
  }
  const outcomes = Object.fromEntries(CONDITIONS.map(mode => {
    const positions = reminders[mode].map(reminder => reminder.callId);
    return [mode, {
      alertedInWindow: stalled ? positions.some(call => call >= earliestCall && call <= earliestCall + 2) : null,
      warnedOnNormal: stalled ? null : positions.length > 0,
      prematureReminder: stalled ? positions.some(call => call < earliestCall) : null,
    }];
  }));
  return { id: fragment.id, stalled, earliestCall, calls, reminders, outcomes, checks };
}

async function main() {
  const { values } = parseArgs({ options: {
    fragments: { type: 'string' },
    output: { type: 'string' },
    'extract-run': { type: 'string' },
    trace: { type: 'string' },
    'through-step': { type: 'string' },
  } });
  if (!values.output) throw new Error('Provide --output');
  if (values['extract-run']) {
    if (!values.trace || !values['through-step']) throw new Error('Provide --trace and --through-step for extraction');
    const [run, trace] = await Promise.all([readJson(values['extract-run']), readJsonLines(values.trace)]);
    const prefix = extractPrefix(run, trace, Number(values['through-step']));
    await writeFile(values.output, JSON.stringify(prefix) + '\n', { flag: 'wx', mode: 0o600 });
    return;
  }
  if (!values.fragments) throw new Error('Provide --fragments');
  const [split, config, fragments] = await Promise.all([
    readJson(new URL('./split.json', import.meta.url)),
    readJson(new URL('./config.json', import.meta.url)),
    readJsonLines(values.fragments),
  ]);
  validateFragments(fragments, split);
  const guard = await loadPublishedGuard();
  const check = createOpenAIProgressChecker({ ...config.checker, apiKey: process.env.DEEPSEEK_API_KEY });
  const rows = [];
  for (const fragment of fragments) {
    rows.push(await evaluateFragment(fragment, createUpstreamReplay(guard), check, config.detector));
  }
  const groups = Object.fromEntries(CONDITIONS.map(mode => [mode, {
    timingDetectionRate: rows.filter(row => row.outcomes[mode].alertedInWindow).length / 20,
    normalFalseReminderRate: rows.filter(row => row.outcomes[mode].warnedOnNormal).length / 20,
    prematureStalledFragments: rows.filter(row => row.outcomes[mode].prematureReminder).length,
  }]));
  await writeFile(values.output, JSON.stringify({ config, groups, rows }, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) await main();
