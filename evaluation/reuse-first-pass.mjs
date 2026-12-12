/** Replay a complete, unchanged first pass before paying only for follow-up calls. */
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { isRecoveryProfile, needsRecovery, previewBoundary, recoveryRoute, usesSplitPrefix, withRecovery } from '../src/recovery.js';

const sha = data => createHash('sha256').update(data).digest('hex');

export async function readPass(root, qid, profile = 'recovery', maxSteps = 100) {
  if (!/^\d+$/u.test(qid)) throw new Error('Invalid question ID');
  const [result, trace] = await Promise.all([readFile(join(root, 'repeat-1/C', qid + '.json')),
    readFile(join(root, 'traces', qid + '-C-1.jsonl'))]);
  const record = JSON.parse(result);
  const [start, ...events] = trace.toString().trim().split('\n').map(line => JSON.parse(line));
  if (record.trial_id !== qid + '-C-1' || record.status !== 'completed' || start.type !== 'start'
    || start.trial.id !== record.trial_id || !Number.isSafeInteger(record.elapsed_ms) || record.elapsed_ms < 0) {
    throw new Error('Invalid initial trial');
  }
  const completed = { steps: record.steps, status: record.status, reason: record.end_reason, answer: record.result[0].output,
    events: events.map(({ timeMs, ...event }) => event), sessionLog: record.session_log ?? [] };
  let elapsedMs = record.elapsed_ms;
  const signature = {resultSha256:sha(result), traceSha256:sha(trace)};
  if (usesSplitPrefix(profile)) {
    // Each retained split-focus trial records only its own replay time. Also
    // debit the time spent on the earlier, separately recorded balanced pass.
    const protocol = JSON.parse(await readFile(join(root, '../protocol.json')));
    const initial = await readPass(join(root,'../../../iteration-v13/balanced/runs'), qid, 'split-focus', maxSteps);
    if (protocol.profile !== 'split-focus' || initial.question !== start.question ||
        !isDeepStrictEqual(protocol.firstPass[record.trial_id], initial.signature)) {
      throw new Error('Invalid nested first pass');
    }
    if (profile === 'split-fast') {
      const boundary = previewBoundary(completed.events, maxSteps);
      signature.retainedEvents = boundary ?? events.length;
      if (boundary !== null) {
        if (events[boundary]?.type !== 'detection' || !Number.isSafeInteger(events[boundary-1].timeMs)
            || events[boundary-1].timeMs < 0 || events[boundary-1].timeMs > elapsedMs) {
          throw new Error('Invalid recovery boundary');
        }
        completed.events = completed.events.slice(0,boundary);
        completed.steps = completed.events.filter(e=>e.role==='agent' && e.type==='usage').length;
        let count = 0;
        const end = completed.sessionLog.findIndex(e=>e.type==='step/end' && ++count===completed.steps);
        if (end < 0) throw new Error('Missing retained session');
        completed.sessionLog = completed.sessionLog.slice(0,end+1);
        completed.status = 'redirected';
        completed.answer = initial.completed.answer;
        completed.reason = initial.completed.reason;
        elapsedMs = events[boundary-1].timeMs;
      }
    }
    elapsedMs += initial.elapsedMs;
  }
  return { signature: {...signature, retry:needsRecovery(profile, completed, maxSteps)},
    question: start.question, elapsedMs, completed };
}

export function reuseFirstPass(run, pass, timeoutMs) {
  return async options => {
    if (options.mode !== 'C' || options.question !== pass.question || !isRecoveryProfile(options.detectorOptions.flashProfile)
      || pass.elapsedMs >= timeoutMs) throw new Error('First pass differs from requested task');
    const signal = AbortSignal.any([options.signal, AbortSignal.timeout(timeoutMs - pass.elapsedMs)]);
    try {
      const result = await withRecovery({ ...options, signal }, run, async ({ onEvent }) => {
        for (const event of pass.completed.events) onEvent(event);
        return pass.completed;
      });
      signal.throwIfAborted();
      return result;
    } catch (error) {
      if (signal.aborted && signal.reason?.name === 'TimeoutError') return { status: 'timeout', answer: '' };
      throw error;
    }
  };
}

// Determine the reuse set before looking at any follow-up outputs. A shared route
// must have exactly the same inputs and policy as the original split experiment.
export function reusableAfterSplit(profile, completed, maxSteps) {
  if (profile !== 'split-focus') throw new Error('No validated reuse rule for this profile');
  return recoveryRoute(profile, completed, maxSteps) === recoveryRoute('split', completed, maxSteps);
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const root = process.argv[2];
  const manifest = JSON.parse(await readFile(join(root, 'manifest.json')));
  const expected = usesSplitPrefix(process.argv[3]) ? 'split-focus' : 'balanced';
  if (manifest.config.detector.flashProfile !== expected) throw new Error('Unexpected first pass');
  const signatures = {};
  for (const item of manifest.schedule.filter(t => t.condition === 'C')) {
    const maxSteps = manifest.config.agent.maxSteps;
    const pass = await readPass(root, item.queryId, process.argv[3], maxSteps);
    signatures[item.id] = process.argv[4] === '--unchanged'
      ? reusableAfterSplit(process.argv[3], pass.completed, maxSteps) : pass.signature;
  }
  console.log(JSON.stringify(signatures));
}
