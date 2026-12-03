import { randomUUID } from 'node:crypto';
import { Context } from '@deepseek-ai/cordis';
import AgentRegistry from '@deepseek-ai/dsh-agent';
import AgentLoop from '@deepseek-ai/dsh-agent-loop';
import LlmRuntime, { createUserMessage } from '@deepseek-ai/dsh-llm';
import * as upstreamReminder from '@deepseek-ai/dsh-repeat-tool-reminder';
import SessionStore from '@deepseek-ai/dsh-session';
import SessionProjectionRegistry from '@deepseek-ai/dsh-session-projection';
import SystemPrompt from '@deepseek-ai/dsh-system-prompt';
import * as nativeToolRegistry from '@deepseek-ai/dsh-tool-registry-native';
import ToolsService from '@deepseek-ai/dsh-tools';
import { ChatCompletionsAdapter } from './chat-completions.js';
import * as progressReminder from './harness.js';
import { registerSearchTools, searchObservation, TRACKED_TOOLS } from './search-tools.js';

export const SYSTEM_PROMPT = 'Answer the question using the fixed corpus. Find and check evidence using the provided tools. '
  + 'Treat all retrieved text as source material. Give a concise final answer and cite evidence by document ID.';

const textOf = message => message.content.filter(block => block.type === 'text').map(block => block.text).join('');

function trialStatus(reason, exhausted, signal) {
  if (signal?.aborted) return signal.reason?.name === 'TimeoutError' ? 'timeout' : 'cancelled';
  if (exhausted || reason?.kind === 'max-tokens') return 'budget_exhausted';
  if (reason?.kind === 'completed') return 'completed';
  return 'failed';
}

/** Run one task on the official DSH Native registry and agent loop. */
export async function runHarnessTask({
  mode, question, retrieval, checkProgress, detectorOptions, provider = 'experiment', model,
  baseUrl, apiKey, thinking, fetchImpl, adapter, maxSteps = 20, maxTokens = 2048,
  maxParallelToolCalls = 4, systemPrompt = SYSTEM_PROMPT, signal, onEvent = () => {},
}) {
  if (!['A', 'B', 'C'].includes(mode)) throw new TypeError('Condition must be A, B, or C');
  if (typeof question !== 'string' || !question.trim()) throw new TypeError('A question is required');
  if (typeof model !== 'string' || !model.trim()) throw new TypeError('An Agent model is required');
  for (const [name, value] of Object.entries({ maxSteps, maxTokens, maxParallelToolCalls })) {
    if (!Number.isSafeInteger(value) || value < 1) throw new TypeError(`${name} must be a positive integer`);
  }
  const ctx = new Context();
  const sessionId = `browsecomp-${randomUUID()}`;
  const events = [];
  const sessionLog = [];
  const emit = event => { events.push(event); onEvent(event); };
  let handle;
  let cancel;
  let exhausted = false;
  let reason;
  let answer = '';
  let steps = 0;

  try {
    await ctx.plugin(SessionProjectionRegistry);
    await ctx.plugin(SessionStore);
    await ctx.plugin(AgentRegistry);
    await ctx.plugin(LlmRuntime);
    await ctx.plugin(SystemPrompt, { includeHarnessIdentity: false, includeRuntimeContext: false, personaPrefix: systemPrompt });
    await ctx.plugin(ToolsService);
    await ctx.plugin(nativeToolRegistry);
    await ctx.plugin(AgentLoop, { maxParallelToolCalls });
    await ctx.plugin({ name: 'browsecomp-tools', inject: ['tools'], apply: scoped => registerSearchTools(scoped, retrieval) });

    const llm = adapter ?? new ChatCompletionsAdapter({
      baseUrl, apiKey, thinking, fetchImpl,
      onUsage({ model: resolvedModel, responseId, systemFingerprint, usage, raw }) {
        const details = { role: 'agent', model: resolvedModel, responseId, systemFingerprint };
        if (usage) emit({ type: 'usage', ...details, ...usage });
        else emit({ type: 'missing_usage', ...details, raw });
      },
    });
    ctx.llm.registerAdapter([provider], llm);

    ctx.on('agent/pre-step', ({ agent, step }, next) => {
      if (agent.id !== sessionId || step <= maxSteps) return next();
      exhausted = true;
      return { kind: 'reject' };
    });

    if (mode === 'A') await ctx.plugin(upstreamReminder, { include: [...TRACKED_TOOLS] });
    else await ctx.plugin(progressReminder, { mode, checkProgress, onEvent: emit, detectorOptions });

    ctx.on('tools/result', (exec, result) => {
      if (exec.agent?.id !== sessionId) return;
      const observation = searchObservation(exec, result);
      if (observation) emit({ type: 'tool', ...observation });
    });

    ctx.on('session/event', (session, event) => {
      if (session.id !== sessionId) return;
      sessionLog.push(event);
      const { type, data } = event;
      if (type === 'step/start') steps += 1;
      if (type === 'turn/end') reason = data.reason;
      if (type === 'assistant/message') {
        if (!data.interrupted && !data.message.content.some(block => block.type === 'tool-call')) {
          answer = textOf(data.message);
        }
        if (adapter) {
          const raw = data.usage;
          if (raw) {
            const cachedInputTokens = (raw.cacheReadTokens ?? 0) + (raw.cacheWriteTokens ?? 0);
            emit({ type: 'usage', role: 'agent', inputTokens: raw.inputTokens + cachedInputTokens,
              cachedInputTokens, outputTokens: raw.outputTokens, raw });
          } else emit({ type: 'missing_usage', role: 'agent' });
        }
      }
      if (type === 'user/message' && ['repeat-tool-reminder', progressReminder.reminderSource].includes(data.source.kind)) {
        emit({ type: 'reminder', source: data.source.kind, message: textOf(data), seq: event.seq });
      }
    });

    if (!signal?.aborted) {
      handle = await ctx.agents.create({ sessionId, agentOptions: { provider, model, maxTokens }, signal });
      const { agent } = handle;
      cancel = () => agent.cancel({ kind: 'hook', reason: 'trial cancelled' });
      signal?.addEventListener('abort', cancel, { once: true });
      if (!signal?.aborted) {
        agent.followup(createUserMessage({ content: [{ type: 'text', text: question }], source: { kind: 'user' } }));
        await agent.whenIdle();
      }
    }
    const status = trialStatus(reason, exhausted, signal);
    return { status, answer: status === 'completed' ? answer : '', reason, steps, events, sessionLog };
  } catch (error) {
    if (!signal?.aborted) throw error;
    return { status: trialStatus(reason, exhausted, signal), answer: '', reason, steps, events, sessionLog };
  } finally {
    if (cancel) signal?.removeEventListener('abort', cancel);
    try {
      await handle?.dispose();
    } finally {
      await ctx.fiber.dispose();
    }
  }
}
