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
const declined = status => [401,402,403,429].includes(status);
function explicitCacheCount(usage) {
  const flat = usage?.prompt_cache_hit_tokens;
  const nested = usage?.prompt_tokens_details?.cached_tokens;
  return Number.isSafeInteger(flat ?? nested) && (flat == null || nested == null || flat === nested);
}

const recoverable = status => status === null || [502,503,504,520,521,522,523,524].includes(status);
const maxGap = (1_048_576 + 4 * 4096) / 1e6;

// Optional for the replication study only. One extra physical send is journaled
// before dispatch. The first attempt stays unpriced and can never count as free.
export function interruptedReserve(extra, rows) {
  const pending = new Map(extra.map(x=>[x.id,x]));
  if (pending.size !== extra.length) throw new Error('Duplicate interruption');
  let reserve = 0;
  for (const row of rows) {
    const x=pending.get(row.id);
    if (!x && row.extraChargeUpperCny === undefined) continue;
    if (!x || !recoverable(x.http) || x.chargeCny !== null || x.maxTokens !== 4096 ||
        !['startedAtMs','bodySha256','attempt'].every(k=>x[k]===row[k]) ||
        !Number.isSafeInteger(row.tokens?.prompt_tokens) || row.tokens.prompt_tokens > 1_048_576 ||
        row.status !== 200 || x.startedAtMs > x.failedAt || x.failedAt > x.retryAt || x.retryAt > row.at ||
        flashPeak(x.retryAt) || flashPeak(x.startedAtMs) ||
        row.extraChargeUpperCny !== (row.tokens.prompt_tokens+4*x.maxTokens)/1e6) {
      throw new Error('Unmatched interrupted Flash request');
    }
    reserve+=row.extraChargeUpperCny;
    pending.delete(row.id);
  }
  if (pending.size) throw new Error('Incomplete interrupted Flash request');
  return reserve;
}

// A paid batch can be resumed only when the durable pre-send journal and
// response ledger agree. One missing response could hide a billable request.
export function verifyDispatches(starts, ends, fingerprint) {
  if (typeof fingerprint !== 'string' || !fingerprint || starts.length !== ends.length) {
    throw new Error('Reconcile incomplete Flash dispatches before resuming');
  }
  const byId = new Map(ends.map(row => [row.id, row]));
  for (const [i, sent] of starts.entries()) {
    const row = byId.get(i + 1);
    if (!row || sent.id !== i + 1 || !sent.attempt || !sent.bodySha256
        || !['attempt', 'bodySha256', 'startedAtMs'].every(k => sent[k] === row[k])
        || !Number.isFinite(row.estimatedCny) || row.estimatedCny < 0
        || !Number.isInteger(row.status) || row.status < 200 || row.status >= 600
        || (row.rejected ? !declined(row.status) || row.estimatedCny !== 0 || row.tokens !== undefined :
            (row.fingerprint !== fingerprint || row.model !== 'deepseek-flash' || !row.responseIdSha256 ||
             !explicitCacheCount(row.tokens) || row.tokens.prompt_cache_hit_tokens == null ||
             flashCny(row.tokens, row.startedAtMs) !== row.estimatedCny))) {
      throw new Error('Unmatched Flash request, price or model version');
    }
  }
}

// Pair workers bound concurrent Flash requests. A soft threshold cannot recall requests already in flight.
export function createFlashTransport({ fetchImpl = fetch, onAttempt, prior = [], stopCny = Infinity, offPeakOnly = false,
  journal }) {
  if (journal) verifyDispatches(journal.starts, prior, journal.fingerprint);
  if (!(stopCny > 0) || prior.some(event => !Number.isFinite(event.estimatedCny) || event.estimatedCny < 0)) {
    throw new Error('Invalid Flash spending threshold or incomplete usage ledger');
  }
  let estimatedCny = prior.reduce((sum, row) => sum + row.estimatedCny, 0)
    + interruptedReserve(journal?.interruptions ?? [],prior);
  let attempts = prior.length;
  let active = 0;
  let maxInFlight = 0;
  let stopped;
  let cooldownUntil = 0;
  const exceedsFunding = count => journal?.hardCny !== undefined && estimatedCny+count*maxGap>journal.hardCny;
  async function attempt(url, options, scope) {
    if (stopped || estimatedCny >= stopCny) throw new Error(stopped ?? 'Flash spending threshold reached');
    // The last few yuan may only cover one worst-case request. Reduce
    // concurrency and re-check both limits as the other requests settle.
    while (exceedsFunding(active+1)) {
      if (!active || !journal?.queueForReserve) throw new Error('Insufficient reserve for in-flight Flash requests');
      await setTimeout(100, undefined, { signal: options.signal });
      if (stopped || estimatedCny >= stopCny) throw new Error(stopped ?? 'Flash spending threshold reached');
    }
    if (Date.now() < cooldownUntil) {
      await setTimeout(Math.max(0, cooldownUntil - Date.now()), undefined, { signal: options.signal });
      return attempt(url, options, scope);
    }
    const startedAtMs = Date.now();
    if (offPeakOnly && flashPeak(startedAtMs)) throw new Error('Flash study paused during peak pricing');
    if (journal && (!/^\d+-[AC]-1\/attempt-[a-zA-Z0-9]+$/u.test(scope) || typeof options.body !== 'string')) {
      throw new Error('Missing trial or request for Flash journal');
    }
    const id = ++attempts;
    const receipt = { id, startedAtMs, ...(journal && {attempt:scope}),
      ...(typeof options.body === 'string' && { bodySha256:digest(options.body) }) };
    journal?.onDispatch({...receipt});
    const activeAtStart = ++active;
    maxInFlight = Math.max(active, maxInFlight);
    let response;
    let responseIdSha256;
    let amount = null;
    try {
      let data, retry;
      for (;;) {
        let error;
        try {
          response = await fetchImpl(url, options);
        } catch (e) {
          if (!(e instanceof TypeError) || options.signal?.aborted) throw e;
          error=e;
          response=undefined;
        }
        data = response ? await response.clone().json().catch(() => null) : null;
        if (!retry && journal?.onInterrupt && offPeakOnly && !stopped &&
            recoverable(response?.status ?? null) && !data?.id && !data?.usage && !data?.choices &&
            estimatedCny+maxGap < stopCny && JSON.parse(options.body).max_tokens===4096) {
          const failedAt=Date.now();
          await setTimeout(1250, undefined, {signal:options.signal});
          const retryAt=Date.now();
          if (stopped || estimatedCny+maxGap>=stopCny || exceedsFunding(active+1) || flashPeak(retryAt) ||
              digest(options.body)!==receipt.bodySha256) throw new Error('Unsafe repeat of interrupted request');
          retry={...receipt,failedAt,retryAt,http:response?.status ?? null,chargeCny:null,maxTokens:4096};
          journal.onInterrupt({...retry});
          estimatedCny+=maxGap;
          continue;
        }
        if (error) throw error;
        break;
      }
      if (typeof data?.id === 'string') responseIdSha256 = digest(data.id);
      amount = data?.usage != null ? flashCny(data.usage, startedAtMs) : response.ok ? null : 0;
      if (journal && data?.usage != null && !explicitCacheCount(data.usage)) amount = null;
      if (journal && !response.ok && data?.usage == null) {
        // A broken gateway can lose a paid response. Only an explicit
        // authentication, balance or rate rejection counts as a free refusal.
        if (declined(response.status) && typeof data?.error?.message === 'string' && data.error.message.trim()
            && !responseIdSha256 && !data.choices) receipt.rejected = true;
        else amount = null;
      }
      if (journal && amount == null) throw new Error('Unknown Flash charge, reconcile before continuing');
      if (journal && (response.ok || data?.usage != null)) {
        const u = data?.usage;
        receipt.tokens = { prompt_tokens:u?.prompt_tokens, completion_tokens:u?.completion_tokens,
          prompt_cache_hit_tokens:u?.prompt_cache_hit_tokens ?? u?.prompt_tokens_details?.cached_tokens };
        receipt.fingerprint = data?.system_fingerprint;
        receipt.model = data?.model;
        if (receipt.fingerprint !== journal.fingerprint || receipt.model !== 'deepseek-flash' || !responseIdSha256) {
          stopped = 'Flash version or receipt changed. Do not pool versions.';
          throw new Error(stopped);
        }
      }
      if (retry) {
        if (response.status!==200 || !receipt.tokens || receipt.tokens.prompt_tokens>1_048_576) {
          stopped='Unresolved interrupted receipt';
          throw new Error(stopped);
        }
        receipt.extraChargeUpperCny=(receipt.tokens.prompt_tokens+4*retry.maxTokens)/1e6;
        estimatedCny+=receipt.extraChargeUpperCny-maxGap;
      }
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
      onAttempt({ ...receipt, activeAtStart, status: response?.status ?? null, responseIdSha256,
        networkMs: Date.now() - startedAtMs, estimatedCny: amount });
    }
  }
  return { fetch: (url, options, scope) => fetchOpenAI((u, o) => attempt(u, o, scope), url, options),
    snapshot: () => ({ attempts, maxInFlight, estimatedCny, stopped }) };
}
