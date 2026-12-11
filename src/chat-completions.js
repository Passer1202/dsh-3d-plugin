import { LlmAdapter, LlmError } from '@deepseek-ai/dsh-llm';
import { chatUsage } from './checker.js';
import { fetchOpenAI } from './openai-request.js';

const textOf = (blocks, type = 'text') => blocks.filter(block => block.type === type)
  .map(block => block.text).join('');

function toChatMessage(message, thinking) {
  const { role, content } = message;
  const text = textOf(content);
  if (role === 'tool') return { role, content: text, tool_call_id: message.toolCallId };
  if (role !== 'assistant') return { role, content: text };

  const toolCalls = content.filter(block => block.type === 'tool-call').map(block => ({
    id: block.id, type: 'function', function: { name: block.name, arguments: block.arguments },
  }));
  const reasoning = textOf(content, 'reasoning');
  return {
    role, content: text || null,
    ...(toolCalls.length > 0 && { tool_calls: toolCalls }),
    ...(thinking === 'enabled' && reasoning && { reasoning_content: reasoning }),
  };
}

export class ChatCompletionsAdapter extends LlmAdapter {
  constructor({ baseUrl, apiKey, provider, thinking, fetchImpl = fetch, onUsage = () => {},
    shouldFinish = () => false, projectMessages = messages => messages }) {
    super();
    if (typeof apiKey !== 'string' || !apiKey.trim()) throw new TypeError('An Agent API key is required');
    this.endpoint = new URL(baseUrl);
    if (!['https:', 'http:'].includes(this.endpoint.protocol) || this.endpoint.username || this.endpoint.password
      || this.endpoint.search || this.endpoint.hash) throw new TypeError('Invalid Agent API base URL');
    this.endpoint.pathname = `${this.endpoint.pathname.replace(/\/+$/u, '')}/chat/completions`;
    if (thinking !== undefined && !['enabled', 'disabled'].includes(thinking)) {
      throw new TypeError('thinking must be enabled, disabled, or omitted');
    }
    this.apiKey = apiKey;
    this.openai = provider === 'openai';
    this.thinking = this.openai ? undefined : thinking;
    this.fetchImpl = this.openai ? (url, request) => fetchOpenAI(fetchImpl, url, request) : fetchImpl;
    this.onUsage = onUsage;
    this.shouldFinish = shouldFinish;
    this.projectMessages = projectMessages;
  }

  async *stream(options) {
    const { model, messages, tools, temperature, maxTokens, stop, signal } = options;
    const tokenLimitField = this.openai ? 'max_completion_tokens' : 'max_tokens';
    const providerOptions = this.openai ? { reasoning_effort: 'none' }
      : this.thinking === undefined ? {} : { thinking: { type: this.thinking } };
    const body = {
      model,
      messages: this.projectMessages(messages.map(message => toChatMessage(message, this.thinking))),
      stream: false,
      ...(tools?.length && { tools: tools.map(({ name, description, parameters }) => ({
        type: 'function', function: { name, description, parameters },
      })) }),
      ...(tools?.length && this.shouldFinish() && { tool_choice: 'none' }),
      ...(!this.openai && temperature !== undefined && { temperature }),
      ...(maxTokens !== undefined && { [tokenLimitField]: maxTokens }),
      ...(stop?.length && { stop }),
      ...providerOptions,
    };
    let reported = false;
    const reportUsage = data => {
      if (reported) return;
      reported = true;
      this.onUsage({
        model: data?.model ?? model, responseId: data?.id ?? null,
        systemFingerprint: data?.system_fingerprint ?? null,
        usage: chatUsage(data?.usage), raw: data?.usage ?? null,
      });
    };
    const onAbort = () => reportUsage();
    signal?.throwIfAborted();
    signal?.addEventListener('abort', onAbort, { once: true });
    let data;
    try {
      const response = await this.fetchImpl(this.endpoint, {
        method: 'POST',
        headers: { Authorization: `Bearer ${this.apiKey}`, 'Content-Type': 'application/json' },
        body: JSON.stringify(body), signal, redirect: 'error',
      });
      try {
        data = await response.json();
      } catch (error) {
        if (response.ok) throw error;
      }
      if (!response.ok) throw new LlmError(`Agent API HTTP ${response.status}`, `HTTP_${response.status}`, { status: response.status });
    } finally {
      signal?.removeEventListener('abort', onAbort);
      reportUsage(data);
    }

    const choice = data?.choices?.[0];
    const message = choice?.message;
    if (!message || (message.tool_calls != null && !Array.isArray(message.tool_calls))) {
      throw new Error('Agent API response is missing a valid message');
    }
    if (!['stop', 'tool_calls', 'length'].includes(choice.finish_reason)) {
      throw new LlmError(`Agent API response stopped with ${String(choice.finish_reason)}`, 'INVALID_RESPONSE');
    }
    const toolCallCount = message.tool_calls?.length ?? 0;
    if (choice.finish_reason === 'tool_calls' && !toolCallCount) {
      throw new LlmError('Agent API response has no tool calls', 'INVALID_RESPONSE');
    }
    if (choice.finish_reason === 'stop' && !toolCallCount && !message.content?.trim()) {
      throw new LlmError('Agent API response has no answer', 'EMPTY_RESPONSE');
    }
    const blocks = [];
    if (typeof message.reasoning_content === 'string' && message.reasoning_content) {
      blocks.push({ type: 'reasoning', text: message.reasoning_content });
    }
    if (typeof message.content === 'string' && message.content) {
      blocks.push({ type: 'text', text: message.content });
    }
    for (const call of message.tool_calls ?? []) {
      const { id, function: fn } = call;
      if (typeof id !== 'string' || !id || typeof fn?.name !== 'string' || !fn.name || typeof fn.arguments !== 'string') {
        throw new Error('Agent API response includes an invalid tool call');
      }
      blocks.push({ type: 'tool-call', id, name: fn.name, arguments: fn.arguments });
    }

    for (const [index, block] of blocks.entries()) {
      yield { type: 'block-start', index, blockType: block.type };
      if (block.type === 'tool-call') {
        yield { type: 'tool-call-delta', index, id: block.id, name: block.name, argumentsDelta: block.arguments };
      } else {
        yield { type: block.type === 'text' ? 'text-delta' : 'reasoning-delta', index, text: block.text };
      }
      yield { type: 'block-end', index, block };
    }

    const usage = chatUsage(data.usage);
    if (usage?.inputTokens != null && usage.outputTokens != null) {
      yield {
        type: 'usage',
        usage: {
          inputTokens: usage.inputTokens - (usage.cachedInputTokens ?? 0),
          outputTokens: usage.outputTokens,
          totalTokens: usage.inputTokens + usage.outputTokens,
          ...(usage.cachedInputTokens !== null && { cacheReadTokens: usage.cachedInputTokens }),
        },
      };
    }

    if (choice.finish_reason === 'content_filter') throw new Error('Agent API response was filtered');
    const kind = choice.finish_reason === 'length' ? 'max-tokens' : message.tool_calls?.length ? 'tool-calls' : 'stop';
    yield { type: 'finish', reason: { kind } };
  }
}
