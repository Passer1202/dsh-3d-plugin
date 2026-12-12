import { createUserMessage } from '@deepseek-ai/dsh-llm';
import { leanDetector, localFlashProfile } from './lean-retrieval.js';
import { createDetector } from './detector.js';
import { searchObservation } from './search-tools.js';

export const name = 'progress-repeat-reminder';
export const inject = ['agents', 'tools'];
export const reminderSource = 'progress-repeat-reminder';

/** The append-only session log supplies model call order for parallel results. */
export function apply(ctx, { mode = 'B', checkProgress, probeSearch, onEvent = () => {}, detectorOptions } = {}) {
  if (mode !== 'B' && mode !== 'C') throw new TypeError('Reminder mode must be B or C');
  const lean = mode === 'C' && localFlashProfile(detectorOptions?.flashProfile);
  if (mode === 'C' && !lean && typeof checkProgress !== 'function') {
    throw new TypeError('Condition C requires a progress checker');
  }
  const states = new WeakMap();

  ctx.on('agent/disposed', ({ agent }) => states.delete(agent));

  ctx.on('tools/result', (exec, result) => {
    const state = states.get(exec.agent);
    if (!state) return;
    const observation = searchObservation(exec, result);
    // Native's batch pipeline publishes settled results in model call order.
    if (observation) state.detector.record(observation);
  });

  ctx.on('agent/pre-step', async ({ agent, signal, turn, step }, next) => {
    const decision = await next();
    if (decision.kind !== 'enter' || signal.aborted) return decision;

    let state = states.get(agent);
    if (state?.turn !== turn) {
      const question = decision.messages.filter(message => message.source.kind === 'user')
        .flatMap(message => message.content).filter(block => block.type === 'text')
        .map(block => block.text).join('\n');
      if (!question.trim()) return decision;
      state = {
        turn,
        detector: lean ? leanDetector(question, detectorOptions.flashProfile)
          : createDetector({ ...detectorOptions, mode, question, checkProgress, probeSearch }),
      };
      states.set(agent, state);
    }
    const batch = await state.detector.flush({ signal, step });
    if (!batch) return decision;

    const { calls, candidate, check, reminder, suppressed, probes } = batch;
    onEvent({ type: 'detection', turn, calls, candidate, check, reminder, suppressed });
    if (check) {
      onEvent({
        type: check.usage ? 'usage' : 'missing_usage', role: 'checker', model: check.model ?? null,
        ...check.usage,
      });
    }
    for (const probe of probes) {
      onEvent({ ...probe, type: 'tool', source: 'pivot', result: signal.aborted ? [] : probe.result });
    }
    if (!reminder || signal.aborted) return decision;
    const notice = createUserMessage({
      content: [{ type: 'text', text: reminder.message }],
      source: { kind: reminderSource, form: 'notice', summary: mode === 'C' ? 'Retrieval guidance' : 'Repeated retrieval' },
    });
    return { ...decision, messages: [...decision.messages, notice] };
  });
}
