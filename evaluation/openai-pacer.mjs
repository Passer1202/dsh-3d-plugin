const MINUTE = 60_000;
const MAX_TIMER_MS = 2_147_483_647;
const MAX_BYPASSES = 2;
const MAX_BYPASS_TOKENS = 16_384;
const BACKOFF_MS = [6_000, 15_000, 30_000, 45_000];
const DURATION_UNIT_MS = { ms: 1, s: 1_000, m: MINUTE, h: 60 * MINUTE, d: 1_440 * MINUTE };

function positiveInteger(value) {
  return Number.isSafeInteger(value) && value > 0;
}

function headerCount(value) {
  if (!value || !/^\d+$/u.test(value)) return null;
  const count = Number(value);
  return Number.isSafeInteger(count) ? count : null;
}

function resetMilliseconds(value) {
  const parts = [...(value ?? '').matchAll(/(\d+(?:\.\d+)?)(ms|s|m|h|d)/gu)];
  if (!parts.length || parts.map(part => part[0]).join('') !== value) return null;
  const ms = Math.ceil(parts.reduce((total, [, count, unit]) => total + Number(count) * DURATION_UNIT_MS[unit], 0));
  return Number.isSafeInteger(ms) ? ms : null;
}

function retryAfterMilliseconds(value, now) {
  if (!value) return null;
  if (/^\d+(?:\.\d+)?$/u.test(value)) {
    const ms = Math.ceil(Number(value) * 1_000);
    return Number.isSafeInteger(ms) ? ms : null;
  }
  const date = Date.parse(value);
  return Number.isFinite(date) ? Math.max(0, date - now) : null;
}

function readRateLimits(headers, kind) {
  const limit = headerCount(headers?.get(`x-ratelimit-limit-${kind}`));
  const remaining = headerCount(headers?.get(`x-ratelimit-remaining-${kind}`));
  const resetMs = resetMilliseconds(headers?.get(`x-ratelimit-reset-${kind}`));
  return { limit: limit > 0 ? limit : null, remaining, resetMs };
}

function estimateRequest(body) {
  const json = ArrayBuffer.isView(body) ? Buffer.from(body.buffer, body.byteOffset, body.byteLength).toString() : body;
  let data;
  if (typeof json === 'string') {
    try {
      data = JSON.parse(json);
    } catch {
      // The serialized size still provides a fallback for the input estimate.
    }
  }
  const outputCap = data?.max_completion_tokens ?? data?.max_output_tokens ?? data?.max_tokens;
  const estimatedInputTokens = typeof json === 'string' ? Math.ceil(Buffer.byteLength(json) / 3) : 4_096;
  const maxOutputTokens = positiveInteger(outputCap) ? outputCap : 4_096;
  return { estimatedInputTokens, maxOutputTokens, estimatedTokens: estimatedInputTokens + maxOutputTokens };
}

function bucket(fallback) {
  return { fallback, limit: null, knownLimit: null, limitId: 0, rate: 0, balance: 0, updatedAt: 0,
    validUntil: -Infinity, observedId: 0 };
}

function available(bucket, now) {
  return Math.min(bucket.limit, bucket.balance + (now - bucket.updatedAt) * bucket.rate);
}

function reserve(bucket, amount, now) {
  if (now >= bucket.validUntil) return;
  bucket.balance = available(bucket, now) - amount;
  bucket.updatedAt = now;
}

function waitForBalance(bucket, amount, now, scale) {
  if (now >= bucket.validUntil) return 0;
  const headroom = bucket.limit * (0.1 + (1 - scale) * 0.2);
  const needed = Math.min(bucket.limit, amount + headroom);
  return Math.max(0, (needed - available(bucket, now)) / bucket.rate);
}

function observe(bucket, sample, outstanding, id, now) {
  if (sample.limit !== null && id >= bucket.limitId) {
    bucket.knownLimit = sample.limit;
    bucket.limitId = id;
  }
  const limit = sample.limit ?? bucket.knownLimit;
  if (limit === null || sample.remaining === null || sample.remaining > limit) return;
  const balance = sample.remaining - outstanding;
  if (id < bucket.observedId) {
    // A response to an older start can reveal pressure, but cannot refund a newer reservation.
    if (now < bucket.validUntil && balance < available(bucket, now)) {
      bucket.balance = balance;
      bucket.updatedAt = now;
    }
    return;
  }
  const nominalRate = limit / MINUTE;
  const spent = limit - sample.remaining;
  // Reset gives the time until full. The nominal refill caps acceleration from rounded reset values.
  const rate = sample.resetMs > 0 && spent > 0 ? Math.min(nominalRate, spent / sample.resetMs) : nominalRate;
  Object.assign(bucket, { limit, rate, balance, updatedAt: now, observedId: id,
    validUntil: now + Math.max(MINUTE, sample.resetMs ?? 0) });
}

/** Schedule each HTTP attempt once. The callers retain their retry and response handling. */
export function createOpenAIPacer({ fetchImpl = fetch, onAttempt = () => {}, maxConcurrent = 4,
  fallbackRequestsPerMinute = 60, fallbackTokensPerMinute = 1_600_000, minSpacingMs = 200,
  allowSmallBypass = false } = {}) {
  if (typeof allowSmallBypass !== 'boolean') throw new TypeError('allowSmallBypass must be a boolean');
  if (![maxConcurrent, fallbackRequestsPerMinute, fallbackTokensPerMinute, minSpacingMs].every(positiveInteger)) {
    throw new RangeError('Pacer rates, concurrency, and spacing must be positive integers');
  }
  const requests = bucket(fallbackRequestsPerMinute);
  const tokens = bucket(fallbackTokensPerMinute);
  const queue = [];
  const dispatched = new WeakSet();
  const inFlight = new Map();
  const recentStarts = new Map();
  const summary = { attempts: 0, responses: 0, rateLimited: 0, throttleEpisodes: 0, transportErrors: 0,
    abortedBeforeStart: 0, abortedInFlight: 0, responsesWithRateLimits: 0, observerErrors: 0,
    estimatedTokens: 0, queueWaitMs: 0, networkMs: 0, maxInFlight: 0, maxQueued: 0,
    bypasses: 0, bypassTokens: 0 };
  let timer;
  let lastStart = -Infinity;
  let lastEstimatedTokens = 0;
  let cooldownUntil = -Infinity;
  let throttleLevel = 0;
  let nextRecovery = Infinity;

  function pump() {
    clearTimeout(timer);
    while (queue.length) {
      const now = Date.now();
      const scale = 2 ** (-throttleLevel / 2);
      const tokenFeedback = now < tokens.validUntil;
      const requestFeedback = now < requests.validUntil;
      const concurrent = tokenFeedback && throttleLevel === 0 ? maxConcurrent : Math.min(maxConcurrent, 2);
      if (inFlight.size >= concurrent) return;
      const requestRate = requestFeedback ? requests.limit * 0.9
        : Math.min(requests.fallback, (requests.knownLimit ?? Infinity) * 0.8);
      const tokenRate = Math.min(tokens.fallback, (tokens.knownLimit ?? Infinity) * 0.8);
      const spacing = Math.max(minSpacingMs, MINUTE / requestRate,
        tokenFeedback ? 0 : lastEstimatedTokens * MINUTE / tokenRate) / scale;
      const sharedDelay = Math.max(lastStart + spacing - now, cooldownUntil - now,
        waitForBalance(requests, 1, now, scale));
      let index = 0;
      let delay = Math.max(sharedDelay, waitForBalance(tokens, queue[0].estimate.estimatedTokens, now, scale));
      if (allowSmallBypass && tokenFeedback && delay > sharedDelay) {
        // Each pass costs at most one second of refill. Respect every skipped entry's
        // lifetime budget, even if an earlier head is cancelled or leaves the queue.
        let budget = tokens.rate * 1_000;
        for (let i = 1; i < queue.length; i++) {
          const skipped = queue[i - 1];
          if (skipped.passes >= MAX_BYPASSES) break;
          const cap = Math.min(MAX_BYPASS_TOKENS, skipped.estimate.estimatedTokens / 4);
          budget = Math.min(budget, cap - skipped.passedTokens);
          const size = queue[i].estimate.estimatedTokens;
          if (size > budget) continue;
          const wait = Math.max(sharedDelay, waitForBalance(tokens, size, now, scale));
          if (wait < delay) {
            index = i;
            delay = wait;
          }
          if (delay === sharedDelay) break;
        }
      }
      if (delay > 0) {
        timer = setTimeout(pump, Math.min(MAX_TIMER_MS, Math.ceil(delay)));
        return;
      }

      const [entry] = queue.splice(index, 1);
      if (index > 0) {
        summary.bypasses++;
        summary.bypassTokens += entry.estimate.estimatedTokens;
        for (let i = 0; i < index; i++) {
          queue[i].passes++;
          queue[i].passedTokens += entry.estimate.estimatedTokens;
        }
      }
      entry.signal?.removeEventListener('abort', entry.abort);
      if (entry.signal) dispatched.add(entry.signal);
      lastStart = now;
      lastEstimatedTokens = entry.estimate.estimatedTokens;
      const id = ++summary.attempts;
      inFlight.set(id, lastEstimatedTokens);
      recentStarts.set(id, { time: now, tokens: lastEstimatedTokens });
      for (const [oldId, start] of recentStarts) {
        if (start.time > now - MINUTE) break;
        recentStarts.delete(oldId);
      }
      const activeAtStart = inFlight.size;
      summary.maxInFlight = Math.max(summary.maxInFlight, activeAtStart);
      summary.estimatedTokens += lastEstimatedTokens;
      summary.queueWaitMs += now - entry.queuedAt;
      reserve(requests, 1, now);
      reserve(tokens, lastEstimatedTokens, now);
      execute(entry, id, now, activeAtStart).then(entry.resolve, entry.reject);
    }
  }

  async function execute(entry, id, startedAtMs, activeAtStart) {
    let response;
    try {
      response = await fetchImpl(entry.input, entry.options);
      return response;
    } finally {
      // Settle after the current scheduler pass even when a transport throws synchronously.
      await Promise.resolve();
      const finishedAtMs = Date.now();
      inFlight.delete(id);
      const status = response?.status ?? null;
      const rateLimits = response && {
        requests: readRateLimits(response.headers, 'requests'), tokens: readRateLimits(response.headers, 'tokens'),
      };
      const retryAfterMs = retryAfterMilliseconds(response?.headers?.get('retry-after'), finishedAtMs);
      summary.networkMs += finishedAtMs - startedAtMs;
      if (response) {
        summary.responses++;
        if (Object.values(rateLimits).some(sample => Object.values(sample).some(value => value !== null))) {
          summary.responsesWithRateLimits++;
        }
        let outstandingRequests = inFlight.size;
        let outstandingTokens = [...inFlight.values()].reduce((sum, size) => sum + size, 0);
        for (const [laterId, start] of recentStarts) {
          if (laterId > id && !inFlight.has(laterId)) {
            outstandingRequests++;
            outstandingTokens += start.tokens;
          }
        }
        observe(requests, rateLimits.requests, outstandingRequests, id, finishedAtMs);
        observe(tokens, rateLimits.tokens, outstandingTokens, id, finishedAtMs);
      } else if (entry.signal?.aborted) {
        summary.abortedInFlight++;
      } else {
        summary.transportErrors++;
      }
      if (status === 429 || (status === 503 && retryAfterMs !== null)) {
        if (status === 429) summary.rateLimited++;
        if (finishedAtMs >= cooldownUntil) {
          summary.throttleEpisodes++;
          throttleLevel = Math.min(throttleLevel + 1, BACKOFF_MS.length);
        }
        const backoff = retryAfterMs ?? BACKOFF_MS[throttleLevel - 1];
        cooldownUntil = Math.max(cooldownUntil, finishedAtMs + Math.max(minSpacingMs, backoff));
        nextRecovery = cooldownUntil + 10_000;
      } else if (response?.ok && throttleLevel > 0 && finishedAtMs >= nextRecovery) {
        throttleLevel--;
        nextRecovery = finishedAtMs + 10_000;
      }
      try {
        onAttempt({ id, queuedAtMs: entry.queuedAt, startedAtMs, finishedAtMs, activeAtStart,
          waitMs: startedAtMs - entry.queuedAt, networkMs: finishedAtMs - startedAtMs, ...entry.estimate,
          status, aborted: !response && Boolean(entry.signal?.aborted), rateLimits: rateLimits ?? null, retryAfterMs,
          cooldownRemainingMs: Math.max(0, cooldownUntil - finishedAtMs) });
      } catch {
        summary.observerErrors++;
      }
      pump();
    }
  }

  function pacedFetch(input, options) {
    const signal = options?.signal ?? (input instanceof Request ? input.signal : undefined);
    return new Promise((resolve, reject) => {
      if (signal?.aborted) {
        summary.abortedBeforeStart++;
        reject(signal.reason);
        return;
      }
      const entry = { input, options, signal, resolve, reject, queuedAt: Date.now(),
        estimate: estimateRequest(options?.body), passes: 0, passedTokens: 0 };
      entry.abort = () => {
        queue.splice(queue.indexOf(entry), 1);
        summary.abortedBeforeStart++;
        reject(signal.reason);
        pump();
      };
      signal?.addEventListener('abort', entry.abort, { once: true });
      queue.push(entry);
      summary.maxQueued = Math.max(summary.maxQueued, queue.length);
      pump();
    });
  }

  // The checker uses one unique signal for its entire logical request, including retries.
  pacedFetch.wasDispatched = signal => dispatched.has(signal);
  return { fetch: pacedFetch, snapshot: () => ({ ...summary, waiting: queue.length, inFlight: inFlight.size,
    cooldownRemainingMs: Math.max(0, cooldownUntil - Date.now()), throttleLevel,
    limits: { tokens: tokens.knownLimit, requests: requests.knownLimit },
    configuration: { maxConcurrent, fallbackRequestsPerMinute, fallbackTokensPerMinute, minSpacingMs, allowSmallBypass } }) };
}
