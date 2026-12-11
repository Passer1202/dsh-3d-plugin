import { setTimeout } from 'node:timers/promises';

const BACKOFF_MS = [2_000, 8_000, 20_000];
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
  for (const backoff of BACKOFF_MS) {
    const response = await fetchImpl(endpoint, options);
    if (response.status !== 429 && response.status !== 503) return response;
    const retryAfter = retryAfterMilliseconds(response.headers);
    const data = await response.clone().json().catch(() => null);
    const code = data?.error?.code;
    if (code === 'insufficient_quota' || (!RETRYABLE_ERRORS.has(code) && retryAfter === null)) return response;
    const delay = (retryAfter ?? backoff) + Math.floor(Math.random() * 200);
    if (delay > MAX_RETRY_DELAY_MS) return response;
    await response.body?.cancel();
    await setTimeout(delay, undefined, { signal: options.signal });
  }
  return fetchImpl(endpoint, options);
}
