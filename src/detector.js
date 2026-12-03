import { createHash } from 'node:crypto';

const TRACKED_TOOLS = new Set(['search', 'get_document']);
const REASONS = {
  'repeated-search': 'recent searches returned substantially overlapping documents or content',
  'repeated-read': 'recent reads returned the same document content',
  'two-call-cycle': 'recent calls alternated between the same two results',
};
const DOCUMENT_OVERLAP = 0.75;
const MAX_LEDGER_ITEMS = 12;
const MAX_LEDGER_DOCUMENTS = 48;

function fingerprint(text) {
  const normalized = text.normalize('NFC').replace(/\s+/gu, ' ').trim();
  return normalized ? createHash('sha256').update(normalized).digest('hex') : null;
}

function summarizeResult(call) {
  const ids = new Set();
  const fingerprints = new Set();
  const entries = [];
  for (const document of call.documents) {
    const hash = fingerprint(document.text);
    ids.add(document.id);
    if (hash) fingerprints.add(hash);
    entries.push([document.id, hash]);
  }
  const key = ids.size ? JSON.stringify([call.tool, entries.map((entry) => JSON.stringify(entry)).sort()]) : null;
  return { ids, fingerprints, key };
}

function overlaps(left, right) {
  if (!left.size || !right.size) return false;
  let count = 0;
  for (const key of left) {
    if (right.has(key)) count += 1;
  }
  return count / (left.size + right.size - count) >= DOCUMENT_OVERLAP;
}

function similarResult(left, right) {
  if (left.call.tool !== right.call.tool || !left.result.key || !right.result.key) return false;
  if (left.call.tool === 'get_document') return left.result.key === right.result.key;
  return overlaps(left.result.ids, right.result.ids) || overlaps(left.result.fingerprints, right.result.fingerprints);
}

function detectCandidate(window, threshold) {
  const cycle = window.slice(-Math.max(4, threshold + 1));
  if (cycle.length >= Math.max(4, threshold + 1)) {
    const [first, second] = cycle.map(({ result }) => result.key);
    if (first && second && first !== second && cycle.every(({ result }, index) => result.key === (index % 2 ? second : first))) {
      return { reason: 'two-call-cycle', callIds: cycle.map(({ call }) => call.id) };
    }
  }

  const latest = window.at(-1);
  const matches = window.filter((item) => similarResult(item, latest));
  if (matches.length < threshold) return null;
  const reason = latest.call.tool === 'search' ? 'repeated-search' : 'repeated-read';
  return { reason, callIds: matches.map(({ call }) => call.id) };
}

function singleLine(value, maxLength) {
  if (typeof value !== 'string') return '';
  return value.replace(/[\s\p{Cc}\p{Cf}]+/gu, ' ').trim().slice(0, maxLength);
}

function checkerCalls(calls, characterBudget) {
  const documentCount = calls.reduce((total, call) => total + call.documents.length, 0);
  const excerptLimit = documentCount ? Math.floor(characterBudget / documentCount) : 0;
  return calls.map((call) => ({
    ...call,
    arguments: Object.fromEntries(Object.entries(call.arguments).map(([key, value]) => [key, singleLine(value, 500)])),
    documents: call.documents.map((document) => ({
      id: document.id,
      text: document.text.slice(0, excerptLimit),
      truncated: document.truncated === true || document.text.length > excerptLimit,
    })),
  }));
}

function evidenceValidator(calls) {
  const documents = new Map(calls.map((call) => [call.id, call.documents]));
  return (evidence) => {
    if (!Array.isArray(evidence)) return [];
    return evidence.slice(0, 8).flatMap((item) => {
      const { callId, documentId, quote } = item ?? {};
      const matchingDocument = (document) => document.id === documentId && document.text.includes(quote);
      return typeof quote === 'string' && quote.trim() && quote.length <= 400 && documents.get(callId)?.some(matchingDocument)
        ? [{ callId, documentId, quote }]
        : [];
    });
  };
}

function updateEvidenceItems(current, updates, validate) {
  if (!Array.isArray(updates)) return current;
  const items = new Map(current.map((item) => [item.text, item]));
  for (const item of updates.slice(0, MAX_LEDGER_ITEMS)) {
    const text = singleLine(item?.text, 400);
    const evidence = validate(item?.evidence);
    if (!text || !evidence.length) continue;
    items.delete(text);
    items.set(text, { text, evidence });
  }
  return [...items.values()].slice(-MAX_LEDGER_ITEMS);
}

function validateCount(name, value, minimum) {
  if (!Number.isSafeInteger(value) || value < minimum) {
    throw new RangeError(`${name} must be an integer of at least ${minimum}`);
  }
}

function formatReminder(candidate, check) {
  const calls = candidate.callIds.join(', ');
  const repeated = `${REASONS[candidate.reason]} (calls ${calls}).`;
  if (!check) {
    return `Retrieval reminder: ${repeated} Check which part of the question still lacks evidence. Consider an unread document or a query targeting that gap.`;
  }
  return `Retrieval reminder: ${repeated} Remaining question: ${check.gap} Suggested next step: ${check.suggestion}`;
}

/** One detector per task. Record tool results synchronously, then flush once per agent step. */
export function createDetector({
  mode,
  question,
  checkProgress,
  windowSize = 8,
  repeatThreshold = 3,
  cooldownCalls = 3,
  maxReminders = 3,
  maxChecks = 3,
} = {}) {
  if (mode !== 'B' && mode !== 'C') throw new TypeError('mode must be B or C');
  if (typeof question !== 'string' || !question.trim()) throw new TypeError('question is required');
  if (mode === 'C' && typeof checkProgress !== 'function') throw new TypeError('mode C requires checkProgress');
  validateCount('windowSize', windowSize, 2);
  validateCount('repeatThreshold', repeatThreshold, 2);
  validateCount('cooldownCalls', cooldownCalls, 0);
  validateCount('maxReminders', maxReminders, 0);
  validateCount('maxChecks', maxChecks, 0);
  if (repeatThreshold > windowSize) throw new RangeError('repeatThreshold exceeds windowSize');

  let nextId = 1;
  let history = [];
  let pending = [];
  let inFlight = Promise.resolve();
  let reminderCount = 0;
  let checks = 0;
  let lastReminderId = -Infinity;
  let lastCheckedCallId = null;
  let facts = [];
  let questions = [];
  let excluded = [];
  const seenDocuments = new Map();

  function record({ tool, arguments: suppliedArguments = {}, documents = [], error = false }) {
    if (!TRACKED_TOOLS.has(tool)) return null;
    const argumentName = tool === 'search' ? 'query' : 'doc_id';
    const rawArgument = suppliedArguments?.[argumentName];
    const result = error ? [] : documents.flatMap((document) => {
      const { id, text, truncated } = document ?? {};
      return (typeof id === 'string' || typeof id === 'number') && String(id).trim() && typeof text === 'string'
        ? [{ id: String(id), text, ...(truncated === true ? { truncated } : {}) }]
        : [];
    });
    const call = {
      id: nextId++,
      tool,
      arguments: typeof rawArgument === 'string' || typeof rawArgument === 'number' ? { [argumentName]: String(rawArgument) } : {},
      documents: result,
      error: Boolean(error),
    };
    pending.push(call);
    return call;
  }

  async function semanticCheck(candidate, priorCalls, calls, signal) {
    signal?.throwIfAborted();
    checks += 1;
    const checkerHistory = checkerCalls(priorCalls, 12_000);
    const input = {
      question,
      candidate,
      history: checkerHistory,
      batch: checkerCalls(calls, 16_000),
      ledger: {
        facts,
        questions,
        excluded,
        documents: [...seenDocuments.values()].slice(-MAX_LEDGER_DOCUMENTS),
        attempts: checkerHistory.map(({ id, tool, arguments: args, error }) => ({ id, tool, arguments: args, error })),
        coverage: {
          omittedPriorCalls: calls[0].id - 1 - priorCalls.length,
          seenDocuments: seenDocuments.size,
          lastCheckedCallId,
        },
      },
    };
    let verdict;
    try {
      verdict = await checkProgress(input, { signal });
    } catch (error) {
      return { status: 'uncertain', issue: signal?.aborted || error?.name === 'AbortError' ? 'aborted' : 'checker-error', usage: null };
    }
    lastCheckedCallId = calls.at(-1).id;

    const validate = evidenceValidator([...input.history, ...input.batch]);
    const evidence = validate(verdict?.evidence);
    const gap = singleLine(verdict?.gap, 400);
    const suggestion = singleLine(verdict?.suggestion, 500);
    const check = { status: verdict?.status, usage: verdict?.usage ?? null, evidence };
    if (typeof verdict?.model === 'string') check.model = verdict.model;
    if (typeof verdict?.issue === 'string') check.issue = verdict.issue;

    if (check.status === 'stalled' && gap && suggestion && evidence.some((item) => candidate.callIds.includes(item.callId))) {
      check.gap = gap;
      check.suggestion = suggestion;
    } else if (check.status === 'stalled' || !['progress', 'uncertain'].includes(check.status)) {
      check.status = 'uncertain';
      check.issue = 'invalid-verdict';
    }
    if (!check.issue) {
      facts = updateEvidenceItems(facts, verdict?.ledger?.facts, validate);
      excluded = updateEvidenceItems(excluded, verdict?.ledger?.excluded, validate);
      if (Array.isArray(verdict?.ledger?.questions)) {
        questions = verdict.ledger.questions.slice(0, MAX_LEDGER_ITEMS).map((item) => singleLine(item, 400)).filter(Boolean);
      }
    }
    return check;
  }

  async function processBatch(calls, signal) {
    const priorCalls = history.map(({ call }) => call);
    let candidate = null;
    for (const call of calls) {
      const result = summarizeResult(call);
      history.push({ call, result });
      if (history.length > windowSize) history.shift();
      candidate = detectCandidate(history, repeatThreshold) ?? candidate;
    }

    const callId = calls.at(-1).id;
    const report = { calls, candidate, check: null, reminder: null, suppressed: null };
    if (candidate) {
      if (signal?.aborted) {
        report.suppressed = 'aborted';
      } else if (reminderCount >= maxReminders) {
        report.suppressed = 'reminder-limit';
      } else if (callId - lastReminderId <= cooldownCalls) {
        report.suppressed = 'cooldown';
      } else if (mode === 'C' && checks >= maxChecks) {
        report.suppressed = 'check-limit';
      } else {
        if (mode === 'C') report.check = await semanticCheck(candidate, priorCalls, calls, signal);
        if (mode === 'B' || (report.check.status === 'stalled' && !signal?.aborted)) {
          report.reminder = { message: formatReminder(candidate, report.check), callId };
          reminderCount += 1;
          lastReminderId = callId;
        }
      }
    }

    for (const call of calls) {
      for (const document of call.documents) {
        const previous = seenDocuments.get(document.id);
        seenDocuments.delete(document.id);
        seenDocuments.set(document.id, {
          id: document.id,
          snippetCallId: call.tool === 'search' ? call.id : previous?.snippetCallId ?? null,
          snippetTruncated: call.tool === 'search' ? document.truncated === true : previous?.snippetTruncated ?? null,
          bodyCallId: call.tool === 'get_document' ? call.id : previous?.bodyCallId ?? null,
          bodyTruncated: call.tool === 'get_document' ? document.truncated === true : previous?.bodyTruncated ?? null,
        });
      }
    }
    return report;
  }

  function flush({ signal } = {}) {
    if (!pending.length) return Promise.resolve(null);
    const calls = pending;
    pending = [];
    const result = inFlight.then(() => processBatch(calls, signal));
    inFlight = result.catch(() => undefined);
    return result;
  }

  return { record, flush };
}
