import timers from 'node:timers/promises';

const BACKOFF_MS = [2_000, 8_000, 20_000];
const BATCH_BACKOFF_MS = [6_000, 20_000, 45_000];
const MAX_RETRY_DELAY_MS = 60_000;
const RETRYABLE_ERRORS = new Set(['rate_limit_exceeded', 'slow_down', 'server_is_overloaded']);

function retryAfterMilliseconds(headers) {
  const value = headers.get('retry-after');
  if (!value) return null;
  const seconds = Number(value);
  if (Number.isFinite(seconds) && seconds >= 0) return seconds * 1_000;
  const date = Date.parse(value);
  return Number.isFinite(date) ? Math.max(0, date - Date.now()) : null;
}

/** A rejected request may be retried before returning a model decision to DSH. */
export async function fetchOpenAI(fetchImpl, endpoint, options) {
  for (let attempt = 0; attempt < BACKOFF_MS.length; attempt++) {
    const response = await fetchImpl(endpoint, options);
    if (response.status !== 429 && response.status !== 503) return response;
    const retryAfter = retryAfterMilliseconds(response.headers);
    const data = await response.clone().json().catch(() => null);
    // A response reporting billable work must reach the normal usage recorder.
    if (data?.usage != null) return response;
    const code = data?.error?.code;
    const batchLimit = response.status === 429 && (!code || code === 'rate_limited' || code === 'too_many_requests');
    if (code === 'insufficient_quota' || (!batchLimit && !RETRYABLE_ERRORS.has(code) && retryAfter === null)) return response;
    const backoff = (batchLimit ? BATCH_BACKOFF_MS : BACKOFF_MS)[attempt];
    const minimum = retryAfter ?? backoff;
    if (minimum > MAX_RETRY_DELAY_MS) return response;
    const delay = Math.min(MAX_RETRY_DELAY_MS, minimum + Math.floor(Math.random() * 200));
    await response.body?.cancel();
    await timers.setTimeout(delay, undefined, { signal: options.signal });
  }
  return fetchImpl(endpoint, options);
}
