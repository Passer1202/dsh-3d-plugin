/** Replay a complete, unchanged first pass before paying only for follow-up calls. */
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { isRecoveryProfile, needsRecovery, withRecovery } from '../src/recovery.js';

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
  return { signature: {resultSha256:sha(result), traceSha256:sha(trace), retry:needsRecovery(profile, completed, maxSteps)},
    question: start.question, elapsedMs: record.elapsed_ms, completed };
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

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const root = process.argv[2];
  const manifest = JSON.parse(await readFile(join(root, 'manifest.json')));
  if (manifest.config.detector.flashProfile !== 'balanced') throw new Error('Expected balanced first pass');
  const signatures = {};
  for (const item of manifest.schedule.filter(t => t.condition === 'C')) {
    signatures[item.id] = (await readPass(root, item.queryId, process.argv[3], manifest.config.agent.maxSteps)).signature;
  }
  console.log(JSON.stringify(signatures));
}
