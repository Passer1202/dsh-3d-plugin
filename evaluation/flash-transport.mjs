import { setTimeout } from 'node:timers/promises';
import { createHash } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import { fetchOpenAI } from '../src/openai-request.js';

export function flashConfig(base, protocol) {
  const { agent, checker, pricingUsdPerMillion } = base;
  if (agent.provider !== 'deepseek' || protocol.model !== 'deepseek-flash' || protocol.timeoutMs !== 900_000
      || [agent, checker].some(role => role.model !== protocol.model || role.baseUrl !== 'https://api.deepseek.com')
      || !isDeepStrictEqual(protocol.flashSettings, { agent, checker, pricingUsdPerMillion })) {
    throw new Error('DeepSeek settings differ from the fixed Flash protocol');
  }
  return { ...base, timeoutMs: protocol.timeoutMs };
}

// Upper estimate on Chinese public holidays that fall on a weekday. No request text or credentials are stored.
export function flashPeak(at) {
  const beijing = new Date(at + 8 * 3_600_000);
  const day = beijing.getUTCDay();
  const hour = beijing.getUTCHours();
  return day >= 1 && day <= 5 && ((hour >= 9 && hour < 12) || (hour >= 14 && hour < 18));
}

export function flashCny(usage, at) {
  const { prompt_tokens: input, completion_tokens: output } = usage ?? {};
  const cached = usage?.prompt_cache_hit_tokens ?? usage?.prompt_tokens_details?.cached_tokens ?? 0;
  if (![input, output, cached].every(n => Number.isSafeInteger(n) && n >= 0) || cached > input) return null;
  return ((input - cached) + cached * 0.02 + output * 4) * (flashPeak(at) ? 2 : 1) / 1_000_000;
}

const digest = text => createHash('sha256').update(text).digest('hex');

// Pair workers bound concurrent Flash requests. A soft threshold cannot recall requests already in flight.
export function createFlashTransport({ fetchImpl = fetch, onAttempt, prior = [], stopCny = Infinity, offPeakOnly = false }) {
  if (!(stopCny > 0) || prior.some(event => !Number.isFinite(event.estimatedCny) || event.estimatedCny < 0)) {
    throw new Error('Invalid Flash spending threshold or incomplete usage ledger');
  }
  let estimatedCny = prior.reduce((sum, row) => sum + row.estimatedCny, 0);
  let attempts = prior.length;
  let active = 0;
  let maxInFlight = 0;
  let stopped;
  let cooldownUntil = 0;
  async function attempt(url, options) {
    if (stopped || estimatedCny >= stopCny) throw new Error(stopped ?? 'Flash spending threshold reached');
    if (Date.now() < cooldownUntil) {
      await setTimeout(Math.max(0, cooldownUntil - Date.now()), undefined, { signal: options.signal });
      return attempt(url, options);
    }
    const startedAtMs = Date.now();
    if (offPeakOnly && flashPeak(startedAtMs)) throw new Error('Flash study paused during peak pricing');
    const id = ++attempts;
    const activeAtStart = ++active;
    maxInFlight = Math.max(active, maxInFlight);
    let response;
    let responseIdSha256;
    let amount = null;
    try {
      response = await fetchImpl(url, options);
      const data = await response.clone().json().catch(() => null);
      if (typeof data?.id === 'string') responseIdSha256 = digest(data.id);
      amount = data?.usage != null ? flashCny(data.usage, startedAtMs) : response.ok ? null : 0;
      if ([401, 402, 403].includes(response.status)) stopped = 'Flash account unavailable';
      if ([429, 503].includes(response.status)) {
        const retry = Number(response.headers.get('retry-after'));
        cooldownUntil = Math.max(cooldownUntil, Date.now() + (Number.isFinite(retry) && retry > 0 ? retry * 1000 : 5_000));
      }
      return response;
    } finally {
      active--;
      if (amount == null) stopped = 'Missing Flash usage, reconcile costs before resuming';
      else estimatedCny += amount;
      onAttempt({ id, startedAtMs, activeAtStart, status: response?.status ?? null,
        ...(typeof options.body === 'string' && { bodySha256: digest(options.body) }), responseIdSha256,
        networkMs: Date.now() - startedAtMs, estimatedCny: amount });
    }
  }
  return { fetch: (url, options) => fetchOpenAI(attempt, url, options),
    snapshot: () => ({ attempts, maxInFlight, estimatedCny, stopped }) };
}
