// Standalone, native DeepSeek Harness plugin (`progress-retrieval-guard`).
// Performs BOTH prefix-stable tool-output compression (via `tools/post-execute`)
// and progress-aware stagnation guidance (via `agent/pre-step`), requiring ZERO
// custom LLM adapter projection hooks.

import { createUserMessage } from '@deepseek-ai/dsh-llm';
import { createRetrievalAdapter, createCodingAdapter } from './adapters.js';
import { createGuidedDetector, formatRefusalGuardNotice, isEarlyRefusal } from './guided-v2.js';

export const name = 'progress-retrieval-guard';
export const inject = ['agents', 'tools'];
export const reminderSource = 'progress-repeat-reminder';
export const refusalGuardSource = 'retrieval-refusal-guard';

function extractQuestion(messages) {
  return messages
    .filter(message => message.source?.kind === 'user')
    .flatMap(message => message.content ?? [])
    .filter(block => block.type === 'text')
    .map(block => block.text)
    .join('\n');
}

function createCodingNoticeDetector() {
  let pending = [];
  let notices = 0;
  return {
    record(obs) {
      pending.push(obs);
    },
    async flush({ signal, codingState } = {}) {
      if (!pending.length) return null;
      const batch = pending;
      pending = [];
      const result = { calls: batch, candidate: null, reminder: null, check: null, probes: [], suppressed: null };
      if (signal?.aborted || notices >= 3) return result;
      const loop = codingState?.lastErrorLoop;
      if (!loop) return result;
      codingState.lastErrorLoop = null;
      notices += 1;
      result.candidate = { reason: 'coding-error-loop', command: loop.command, count: loop.count };
      result.reminder = {
        callId: batch.at(-1).callId,
        message: [
          `Repeated failing command detected (${loop.tool} × ${loop.count}: ${JSON.stringify(loop.command)}).`,
          `Recurring failure tail: ${JSON.stringify(loop.preview)}`,
          'Stop re-running the same failing check without changing root cause. Inspect the failing line/assumption or test an alternative hypothesis.',
        ].join('\n'),
      };
      return result;
    },
  };
}

/**
 * Install the native DSH progress-aware guard + post-execute compressor plugin.
 *
 * @param {import('@deepseek-ai/cordis').Context} ctx
 * @param {object} [options]
 * @param {boolean} [options.compress=true] Enable native `tools/post-execute` output compression & deduplication.
 * @param {boolean} [options.enableGuidance=true] Enable stage-aware stagnation reminders.
 * @param {boolean} [options.enableCodingAdapter=false] Also enable Coding Agent tool adapter (`grep`/`read_file`/`bash`).
 * @param {object} [options.detectorOptions] Options forwarded to `createGuidedDetector`.
 * @param {(event: object) => void} [options.onEvent] Telemetry callback for detection events.
 * @param {(observation: object) => void} [options.onRawObservation] Callback receiving raw pre-compression observations.
 */
export function apply(ctx, {
  compress = true,
  enableGuidance = true,
  enableRefusalGuard = true,
  maxRefusalGuardStep = 16,
  maxRefusalRetries = 1,
  enableCodingAdapter = false,
  detectorOptions = {},
  onEvent = () => {},
  onRawObservation = () => {},
} = {}) {
  const retrievalAdapter = createRetrievalAdapter({ compress });
  const codingAdapter = enableCodingAdapter ? createCodingAdapter({ compress }) : null;
  const states = new WeakMap();
  const statesBySessionId = new Map();

  ctx.on('agent/disposed', ({ agent }) => {
    states.delete(agent);
    if (agent?.id) statesBySessionId.delete(agent.id);
  });

  ctx.on('session/event', (session, event) => {
    const state = statesBySessionId.get(session.id);
    if (!state) return;
    if (event.type === 'assistant/message') {
      const { data } = event;
      if (!data.interrupted && !data.message.content.some(block => block.type === 'tool-call')) {
        state.lastAssistantText = data.message.content
          .filter(block => block.type === 'text')
          .map(block => block.text)
          .join('');
      } else {
        state.lastAssistantText = '';
      }
    }
  });

  // Zero-cost native turn-stopping guards:
  // 1. Zero-search verification guard: prevents 0-search parametric hallucinations.
  // 2. Early-refusal guard (step <= 16): rescues premature give-ups without dragging out late dead ends.
  ctx.on('agent/turn-stopping', async ({ agent, turn, signal }) => {
    if (!enableGuidance || !enableRefusalGuard || signal?.aborted) return;
    const state = states.get(agent);
    if (!state || state.turn !== turn) return;
    const draft = state.lastAssistantText.trim();
    if (!draft) return;
    const refCtx = state.retrievalDetector.refusalContext();

    if (!codingAdapter && state.totalToolCalls === 0 && !state.zeroSearchGuarded && state.step <= 2) {
      state.zeroSearchGuarded = true;
      state.lastAssistantText = '';
      onEvent({ type: 'zero_search_guard', turn, step: state.step });
      agent.steer(createUserMessage({
        content: [{
          type: 'text',
          text: 'You have not searched the corpus yet. Verify your candidate answer against the corpus with at least one search tool call before answering, then cite the supporting document IDs.',
        }],
        source: { kind: refusalGuardSource, form: 'notice', summary: 'Verify answer against corpus' },
      }));
      return;
    }

    if (state.refusalRetries >= maxRefusalRetries || state.step > maxRefusalGuardStep) return;
    if (refCtx.searchCount < 2 || !isEarlyRefusal(draft)) return;
    state.refusalRetries += 1;
    state.lastAssistantText = '';
    const noticeText = formatRefusalGuardNotice(refCtx);
    onEvent({
      type: 'refusal_guard',
      turn,
      step: state.step,
      assumptions: refCtx.assumptions,
      leads: refCtx.leads.map(([id]) => id),
    });
    agent.steer(createUserMessage({
      content: [{ type: 'text', text: noticeText }],
      source: { kind: refusalGuardSource, form: 'notice', summary: 'Reopen premature refusal' },
    }));
  });

  // Native DSH post-execute waterfall: runs strictly in model call order before
  // session log commit, guaranteeing immutable prefix stability for KV Cache.
  ctx.on('tools/post-execute', async (exec, result, next) => {
    const downstream = await next();
    if (!exec.agent || exec.parent !== undefined) return downstream;
    const state = states.get(exec.agent);
    if (!state) return downstream;
    state.totalToolCalls += 1;

    if (retrievalAdapter.match(exec.name)) {
      const rawObs = retrievalAdapter.observe(exec, result);
      if (rawObs) {
        onRawObservation(rawObs, exec);
        state.retrievalDetector.record(rawObs);
      }
      if (downstream.kind === 'accept' && !result.isError) {
        const compressed = retrievalAdapter.compress(exec, result, state.retrievalState);
        if (typeof compressed === 'string') {
          return { ...downstream, content: [{ type: 'text', text: compressed }] };
        }
      }
      return downstream;
    }

    if (codingAdapter && codingAdapter.match(exec.name)) {
      const rawObs = codingAdapter.observe(exec, result);
      if (rawObs) {
        onRawObservation(rawObs, exec);
        state.codingDetector.record(rawObs);
      }
      if (downstream.kind === 'accept') {
        const compressed = codingAdapter.compress(exec, result, state.codingState);
        if (typeof compressed === 'string') {
          return { ...downstream, content: [{ type: 'text', text: compressed }] };
        }
      }
      return downstream;
    }

    return downstream;
  });

  // Pre-step waterfall: initializes per-turn state, increments decision counter,
  // flushes completed tool batch, and appends concise guidance (append-only).
  ctx.on('agent/pre-step', async ({ agent, signal, turn, step }, next) => {
    const decision = await next();
    if (decision.kind !== 'enter' || signal.aborted) return decision;

    let state = states.get(agent);
    if (!state || state.turn !== turn) {
      const question = extractQuestion(decision.messages);
      if (!question.trim()) return decision;
      state = {
        turn,
        step: 0,
        totalToolCalls: 0,
        zeroSearchGuarded: false,
        refusalRetries: 0,
        lastAssistantText: '',
        retrievalState: retrievalAdapter.createState(question),
        retrievalDetector: createGuidedDetector(question, detectorOptions),
        codingState: codingAdapter ? codingAdapter.createState(question) : null,
        codingDetector: codingAdapter ? createCodingNoticeDetector() : null,
      };
      states.set(agent, state);
      if (agent?.id) statesBySessionId.set(agent.id, state);
    }

    state.step = step;
    state.retrievalState.decision += 1;

    const appended = [];
    const retrievalBatch = await state.retrievalDetector.flush({ signal, step });
    if (retrievalBatch) {
      const { calls, candidate, check, reminder, suppressed } = retrievalBatch;
      onEvent({ type: 'detection', turn, calls, candidate, check, reminder: enableGuidance ? reminder : null, suppressed });
      if (enableGuidance && reminder && !signal.aborted) {
        appended.push(createUserMessage({
          content: [{ type: 'text', text: reminder.message }],
          source: { kind: reminderSource, form: 'notice', summary: 'Retrieval guidance' },
        }));
      }
    }

    if (state.codingDetector) {
      const codingBatch = await state.codingDetector.flush({ signal, codingState: state.codingState });
      if (codingBatch) {
        onEvent({ type: 'detection', turn, domain: 'coding', ...codingBatch });
        if (enableGuidance && codingBatch.reminder && !signal.aborted) {
          appended.push(createUserMessage({
            content: [{ type: 'text', text: codingBatch.reminder.message }],
            source: { kind: reminderSource, form: 'notice', summary: 'Coding loop guidance' },
          }));
        }
      }
    }

    if (!appended.length || signal.aborted) return decision;
    return { ...decision, messages: [...decision.messages, ...appended] };
  });
}
