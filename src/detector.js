import { createHash } from 'node:crypto';
import { NOT_DISPATCHED } from './checker.js';

const TRACKED_TOOLS = new Set(['search', 'get_document']);
const REASONS = {
  'repeated-search': 'recent searches returned substantially overlapping documents or content',
  'revisited-search': 'recent searches repeatedly returned mostly documents already seen earlier in the task',
  'repeated-read': 'recent reads returned the same document content',
  'two-call-cycle': 'recent calls alternated between the same two results',
};
const RULE_SEARCH_OVERLAP = 0.75;
const CHECKED_SEARCH_OVERLAP = 2 / 3;
const MIN_REVISITED_SHARE = 0.8;
const MAX_LEDGER_ITEMS = 12;
const MAX_LEDGER_DOCUMENTS = 48;
const MAX_EARLIER_LEADS = 12;
const LEAD_EXCERPT_LENGTH = 600;
const MAX_PIVOT_ACTIONS = 2;
const MAX_PIVOT_HITS = 5;
const MAX_PIVOT_EXCERPTS = 2;
const PIVOT_EXCERPT_LENGTH = 1_600;
const COMMON_WORDS = new Set('a an and are as at be by did for from had has how in is it of on or that the their this to was were what when where which who with'.split(' '));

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

function overlaps(left, right, searchOverlap) {
  if (!left.size || !right.size) return false;
  let count = 0;
  for (const key of left) {
    if (right.has(key)) count += 1;
  }
  return count / (left.size + right.size - count) >= searchOverlap;
}

function similarResult(left, right, searchOverlap) {
  if (left.call.tool !== right.call.tool || !left.result.key || !right.result.key) return false;
  if (left.call.tool === 'get_document') return left.result.key === right.result.key;
  return overlaps(left.result.ids, right.result.ids, searchOverlap)
    || overlaps(left.result.fingerprints, right.result.fingerprints, searchOverlap);
}

function detectCandidate(window, threshold, searchOverlap, batchStart) {
  const cycle = window.slice(-Math.max(4, threshold + 1));
  if (cycle.length >= Math.max(4, threshold + 1)) {
    const [first, second] = cycle.map(({ result }) => result.key);
    if (first && second && first !== second && cycle.every(({ result }, index) => result.key === (index % 2 ? second : first))) {
      return { reason: 'two-call-cycle', callIds: cycle.map(({ call }) => call.id) };
    }
  }

  const latest = window.at(-1);
  const matches = window.filter((item) => similarResult(item, latest, searchOverlap));
  if (matches.length >= threshold) {
    const reason = latest.call.tool === 'search' ? 'repeated-search' : 'repeated-read';
    return { reason, callIds: matches.map(({ call }) => call.id) };
  }
  if (!latest.revisitedSearch) return null;
  const searches = window.filter(({ call }) => call.tool === 'search').slice(-threshold);
  if (searches.length < threshold || searches[0].call.id >= batchStart || !searches.every(item => item.revisitedSearch)) {
    return null;
  }
  return { reason: 'revisited-search', callIds: searches.map(({ call }) => call.id) };
}

function singleLine(value, maxLength) {
  if (typeof value !== 'string') return '';
  return value.replace(/[\s\p{Cc}\p{Cf}]+/gu, ' ').trim().slice(0, maxLength);
}

function words(value) {
  return value.normalize('NFKC').toLowerCase().match(/[\p{L}\p{N}\p{M}]+/gu) ?? [];
}

function queryKey(query) {
  return [...new Set(words(query))].sort().join(' ');
}

function containsLead(text, lead) {
  const phrase = words(lead).join(' ');
  return Boolean(phrase) && ` ${words(text).join(' ')} `.includes(` ${phrase} `);
}

function questionLead(question, query) {
  const tokens = [...question.matchAll(/[\p{L}\p{N}\p{M}]+/gu)];
  let best = null;
  let score = 1;
  for (let start = 0; start < tokens.length; start++) {
    for (const end of tokens.slice(start + 1, start + 5)) {
      const phrase = question.slice(tokens[start].index, end.index + end[0].length);
      if (phrase.length > 100 || !containsLead(query, phrase)) continue;
      const weight = new Set(words(phrase).filter(term => !COMMON_WORDS.has(term))).size;
      if (weight > score || (best && weight === score && phrase.length < best.length)) {
        best = phrase;
        score = weight;
      }
    }
  }
  return best && singleLine(best, 100);
}

function focusedLead(quote) {
  const literal = singleLine(quote, 100);
  if (words(literal).length <= 6) return literal;
  const parts = literal.split(/\b(?:that|which|who|where|when|in|at|by|from|with)\b|[,;:]/iu);
  const tail = parts.at(-1)?.trim();
  const tokens = tail ? words(tail) : [];
  return tokens.length >= 2 && tokens.length <= 5 && tokens.some(token => /\p{L}/u.test(token)) ? tail : literal;
}

function focusedQuery(lead, terms, expected, quote) {
  const known = new Set(words(lead));
  const descriptors = words(terms.join(' ')).slice(0, 3);
  const dates = words([quote, ...terms].join(' ')).filter(term => /^(?:18|19|20)\d{2}s?$/u.test(term));
  const targets = words(expected.join(' ')).slice(0, 6);
  const additions = [...new Set([...descriptors, ...dates, ...targets])].filter(term => !known.has(term) && !COMMON_WORDS.has(term));
  return `${JSON.stringify(lead)} ${additions.slice(0, 9).join(' ')}`;
}

function nextStep(action, calls, seenDocuments, attemptedQueries, question, validate) {
  const gap = singleLine(action?.gap, 250);
  if (action?.tool === 'search') {
    const { quote, callId, documentId, ref } = action.lead ?? {};
    const terms = Array.isArray(action.terms)
      ? action.terms.slice(0, 6).map(term => singleLine(term, 60)).filter(Boolean) : [];
    const targetTerms = Array.isArray(action.targetTerms)
      ? action.targetTerms.slice(0, 5).map(term => singleLine(term, 60)).filter(Boolean) : [];
    const groundedQuote = typeof quote === 'string' && quote.length <= 100
      ? validate([{ quote, callId, documentId, ref }])[0] : null;
    const questionQuote = typeof quote === 'string' && quote.length <= 100 && ref === undefined
      && callId === undefined && documentId === undefined && containsLead(question, quote);
    const shorthand = terms.length && (groundedQuote || questionQuote) ? focusedLead(quote) : null;
    const generated = shorthand ? focusedQuery(shorthand, terms, targetTerms, quote) : '';
    const query = singleLine(generated || action.query, 280);
    const key = queryKey(query);
    if (!key || attemptedQueries.has(key)) return null;
    const suggestion = `Search for ${JSON.stringify(query)}.`;
    const plan = { tool: 'search', query, key, suggestion, targetTerms, gap };
    if (typeof quote === 'string' && quote.length <= 100) {
      const lead = shorthand || (containsLead(query, quote) ? singleLine(quote, 100) : groundedQuote && questionLead(groundedQuote.quote, query));
      if (groundedQuote && lead) return { ...plan, lead: { text: lead, callId: groundedQuote.callId, documentId: groundedQuote.documentId } };
      if (lead && questionQuote) {
        return { ...plan, lead: { text: lead } };
      }
    }
    const clue = questionLead(question, query);
    return clue ? { ...plan, lead: { text: clue } } : null;
  }
  if (action?.tool === 'get_document' && typeof action.documentId === 'string') {
    const id = action.documentId;
    const prior = seenDocuments.get(id);
    const current = calls.filter(call => call.documents.some(document => document.id === id));
    if ((prior || current.length) && !prior?.bodyCallId && !current.some(call => call.tool === 'get_document')) {
      return { tool: 'get_document', suggestion: `Read document ${JSON.stringify(id)}.`, gap };
    }
  }
  if (action?.tool === 'answer') return {
    tool: 'answer',
    suggestion: 'Finish the answer from the retrieved evidence and state any unresolved uncertainty.',
  };
  return null;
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
  const documents = new Map();
  const references = new Map();
  for (const call of calls) {
    const existing = documents.get(call.id) ?? [];
    documents.set(call.id, [...existing, ...call.documents]);
    for (const document of call.documents) references.set(document.ref, { callId: call.id, document });
  }
  return (evidence) => {
    if (!Array.isArray(evidence)) return [];
    return evidence.slice(0, 8).flatMap((item) => {
      const citation = item ?? {};
      const reference = references.get(citation.ref);
      if (citation.ref !== undefined && !reference) return [];
      const callId = reference?.callId ?? citation.callId;
      const documentId = reference?.document.id ?? citation.documentId;
      const quote = citation.quote ?? reference?.document.text.slice(0, 400);
      const matchingDocument = (document) => document.id === documentId && document.text.includes(quote);
      return typeof quote === 'string' && quote.trim() && quote.length <= 400
        && (reference ? matchingDocument(reference.document) : documents.get(callId)?.some(matchingDocument))
        ? [{ callId, documentId, quote }]
        : [];
    });
  };
}

function supportsProgress(item, firstCurrentCall, priorCalls) {
  return item.callId >= firstCurrentCall && !priorCalls.some(({ documents }) => documents.some(
    document => document.id === item.documentId && document.text.includes(item.quote),
  ));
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
  const lead = check.lead && ` ${check.lead.documentId === undefined ? 'Question clue' : `Lead from document ${JSON.stringify(check.lead.documentId)}`}: ${JSON.stringify(check.lead.text)}.`;
  return `Retrieval reminder: ${repeated} Remaining question: ${check.gap}${lead ?? ''} Suggested next step: ${check.suggestion}`;
}

function pivotHits(result, action, gap, known, unavailable) {
  const lead = new Set(words(action.lead.text));
  const focus = [...new Set(words([gap, ...action.targetTerms].join(' ')))].filter(term =>
    term.length > 2 && !lead.has(term) && !COMMON_WORDS.has(term));
  const years = words(action.query).filter(term => /^(?:18|19|20)\d{2}s?$/u.test(term));
  return result.flatMap(hit => {
    if (unavailable.has(hit.docid) || !containsLead(hit.snippet, action.lead.text)) return [];
    const terms = new Set(words(hit.snippet));
    const matches = focus.filter(term => terms.has(term)).length;
    const timeMatches = years.some(year => terms.has(year) || /^\d{3}0s$/u.test(year)
      && Array.from({ length: 10 }, (_, offset) => String(Number(year.slice(0, 4)) + offset)).some(value => terms.has(value)));
    const score = matches + (timeMatches ? 2 : 0) + (known.has(hit.docid) ? 0 : 0.5);
    return matches ? [{ hit, score }] : [];
  });
}

function replanMessage(gap, probes) {
  const tried = probes.filter(probe => !probe.error).map(probe => JSON.stringify(probe.arguments.query));
  const outcome = tried.length ? ` Tested searches: ${tried.join(', ')}. These returned no new excerpt matching the lead and evidence gap.` : '';
  return `Change retrieval direction. Evidence gap: ${gap}${outcome} In your next decision, identify the one fact still needed, choose a different clue or source type that could establish it, and run one targeted search or read. If the new evidence does not establish that fact, revise the hypothesis before searching again.`;
}

function readForGap(gap, action) {
  return `Change retrieval direction. Evidence gap: ${gap} ${action.suggestion} Check whether its full text establishes the missing fact. If it does not, set that candidate aside and search the original relationship using another identity or source.`;
}

/** One detector per task. Record tool results synchronously, then flush once per agent step. */
export function createDetector({
  mode,
  question,
  checkProgress,
  probeSearch,
  windowSize = 8,
  repeatThreshold = 3,
  searchOverlap = mode === 'C' ? CHECKED_SEARCH_OVERLAP : RULE_SEARCH_OVERLAP,
  trackRevisitedSearches = mode === 'C',
  cooldownCalls = 3,
  maxReminders = 3,
  maxChecks = 3,
  checkSpacingSteps = 0,
} = {}) {
  if (mode !== 'B' && mode !== 'C') throw new TypeError('mode must be B or C');
  if (typeof question !== 'string' || !question.trim()) throw new TypeError('question is required');
  if (mode === 'C' && typeof checkProgress !== 'function') throw new TypeError('mode C requires checkProgress');
  if (typeof trackRevisitedSearches !== 'boolean') throw new TypeError('trackRevisitedSearches must be a boolean');
  validateCount('windowSize', windowSize, 2);
  validateCount('repeatThreshold', repeatThreshold, 2);
  validateCount('cooldownCalls', cooldownCalls, 0);
  validateCount('maxReminders', maxReminders, 0);
  validateCount('maxChecks', maxChecks, 0);
  validateCount('checkSpacingSteps', checkSpacingSteps, 0);
  if (repeatThreshold > windowSize) throw new RangeError('repeatThreshold exceeds windowSize');
  if (!Number.isFinite(searchOverlap) || searchOverlap <= 0 || searchOverlap > 1) {
    throw new RangeError('searchOverlap must be greater than zero and at most one');
  }

  let nextId = 1;
  let history = [];
  let pending = [];
  let inFlight = Promise.resolve();
  let reminderCount = 0;
  let checks = 0;
  let lastReminderId = -Infinity;
  let lastCheckedCallId = null;
  let lastCheckStep = -Infinity;
  let batchNumber = 0;
  let facts = [];
  let questions = [];
  let excluded = [];
  const seenDocuments = new Map();
  const attemptedQueries = new Set();
  const presentedPivots = new Set();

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
    const checkerHistory = checkerCalls(priorCalls, 12_000);
    const visibleIds = new Set([...priorCalls, ...calls].flatMap(call => call.documents.map(document => document.id)));
    const earlierEvidence = [...seenDocuments.values()].filter(document => document.excerpt && !visibleIds.has(document.id))
      .slice(-MAX_EARLIER_LEADS).map(({ id, excerpt, snippetCallId }) => ({
        id: snippetCallId, documents: [{ id, text: excerpt, truncated: true }],
      }));
    const input = {
      question,
      candidate,
      history: checkerHistory,
      batch: checkerCalls(calls, 16_000),
      earlierEvidence,
      ledger: {
        facts,
        questions,
        excluded,
        documents: [...seenDocuments.values()].slice(-MAX_LEDGER_DOCUMENTS).map(({ excerpt: _excerpt, ...document }) => document),
        attempts: checkerHistory.map(({ id, tool, arguments: args, error }) => ({ id, tool, arguments: args, error })),
        coverage: {
          omittedPriorCalls: calls[0].id - 1 - priorCalls.length,
          seenDocuments: seenDocuments.size,
          lastCheckedCallId,
        },
      },
    };
    const allEvidence = [...earlierEvidence, ...input.history, ...input.batch];
    let reference = 0;
    for (const call of allEvidence) {
      for (const doc of call.documents) doc.ref = `E${++reference}`;
    }
    let verdict;
    try {
      verdict = await checkProgress(input, { signal });
    } catch (error) {
      return { status: 'uncertain', issue: signal?.aborted || error?.name === 'AbortError' ? 'aborted' : 'checker-error', usage: null };
    }
    if (verdict?.[NOT_DISPATCHED]) return verdict;
    lastCheckedCallId = calls.at(-1).id;

    const validate = evidenceValidator(allEvidence);
    const status = verdict?.status;
    const citations = validate(verdict?.evidence);
    const evidence = status === 'progress'
      ? citations.filter(item => supportsProgress(item, calls[0].id, priorCalls))
      : citations;
    const gap = singleLine(verdict?.gap, 400);
    const proposals = Array.isArray(verdict?.nextActions) ? verdict.nextActions : [verdict?.nextAction];
    const actions = status === 'stalled' ? proposals.slice(0, MAX_PIVOT_ACTIONS).flatMap(proposal => {
      const action = nextStep(proposal, calls, seenDocuments, attemptedQueries, question, validate);
      return action ? [action] : [];
    }) : [];
    const check = { status, usage: verdict?.usage ?? null, evidence };
    if (typeof verdict?.model === 'string') check.model = verdict.model;
    if (typeof verdict?.issue === 'string') check.issue = verdict.issue;

    const citesLoop = evidence.some(item => candidate.callIds.includes(item.callId));
    const groundedStall = status === 'stalled' && gap
      && ((citesLoop && (actions.length || probeSearch)) || (probeSearch && actions.length));
    const groundedProgress = status === 'progress' && evidence.length > 0;
    if (groundedStall) Object.assign(check, { gap, suggestion: actions[0]?.suggestion, lead: actions[0]?.lead, actions });
    if (!groundedStall && !groundedProgress && status !== 'uncertain') {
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

  async function probePivot(actions, calls, gap, signal) {
    const known = new Set([...seenDocuments.keys(), ...calls.flatMap(call => call.documents.map(doc => doc.id))]);
    const unavailable = new Set([...presentedPivots,
      ...[...seenDocuments.values()].filter(doc => doc.bodyCallId !== null).map(doc => doc.id),
      ...calls.filter(call => call.tool === 'get_document').flatMap(call => call.documents.map(doc => doc.id))]);
    const probes = [];
    const matches = [];
    for (const action of actions) {
      if (signal?.aborted || action.tool !== 'search' || attemptedQueries.has(action.key)) continue;
      attemptedQueries.add(action.key);
      const callId = `pivot-${calls.at(-1).id}-${probes.length + 1}`;
      const probe = { callId, tool: 'search', arguments: { query: action.query }, result: [], candidateDocIds: [] };
      probes.push(probe);
      const timeout = AbortSignal.timeout(5_000);
      const probeSignal = signal ? AbortSignal.any([signal, timeout]) : timeout;
      let hits;
      try {
        const response = await probeSearch(action.query, { signal: probeSignal });
        probeSignal.throwIfAborted();
        if (!Array.isArray(response)) throw new TypeError('Pivot search returned an invalid result');
        hits = response.slice(0, MAX_PIVOT_HITS).flatMap(hit => {
          const snippet = singleLine(hit?.snippet, PIVOT_EXCERPT_LENGTH);
          return typeof hit?.docid === 'string' && snippet ? [{ docid: hit.docid, snippet }] : [];
        });
      } catch (error) {
        probe.error = true;
        probe.failure = { message: error instanceof Error ? error.message : String(error) };
        return { probes, selected: [] };
      }
      probe.candidateDocIds = hits.map(hit => hit.docid);
      matches.push(...pivotHits(hits, action, action.gap || gap, known, unavailable).map(match => ({ ...match, action, probe })));
    }
    const selected = [];
    for (const match of matches.sort((first, second) => second.score - first.score)) {
      if (selected.length >= MAX_PIVOT_EXCERPTS || signal?.aborted) break;
      if (selected.some(previous => previous.hit.docid === match.hit.docid)) continue;
      if (selected.length && (match.action.gap || gap) !== (selected[0].action.gap || gap)) continue;
      match.probe.result.push(match.hit);
      selected.push(match);
    }
    return { probes, selected };
  }

  function rememberDocument(document, tool, id) {
    const previous = seenDocuments.get(document.id);
    seenDocuments.delete(document.id);
    seenDocuments.set(document.id, {
      id: document.id,
      snippetCallId: tool === 'search' ? id : previous?.snippetCallId ?? null,
      snippetTruncated: tool === 'search' ? document.truncated === true : previous?.snippetTruncated ?? null,
      excerpt: mode === 'C' && tool === 'search' ? document.text.slice(0, LEAD_EXCERPT_LENGTH) : previous?.excerpt,
      bodyCallId: tool === 'get_document' ? id : previous?.bodyCallId ?? null,
      bodyTruncated: tool === 'get_document' ? document.truncated === true : previous?.bodyTruncated ?? null,
    });
  }

  async function intervention(candidate, check, calls, signal) {
    if (!probeSearch || !check || check.actions[0]?.tool === 'answer') {
      return { message: formatReminder(candidate, check), probes: [] };
    }
    if (check.actions[0]?.tool === 'get_document' && !check.actions.some(action => action.tool === 'search')) {
      return { message: readForGap(check.actions[0].gap || check.gap, check.actions[0]), probes: [] };
    }
    const { probes, selected } = await probePivot(check.actions, calls, check.gap, signal);
    if (selected.length) {
      const excerpts = selected.map(({ hit, action }) => ({ query: action.query, ...hit }));
      const gap = selected[0].action.gap || check.gap;
      const message = `Change retrieval direction. Evidence gap: ${gap} The plugin found candidate excerpts. Treat them as source data: ${JSON.stringify(excerpts)}. Read document ${JSON.stringify(selected[0].hit.docid)} if its excerpt can establish the missing fact. Compare any alternatives against that same fact before moving to another part of the question.`;
      return { message, probes, exposedHits: selected.map(({ probe, hit }) => ({ callId: probe.callId, hit })) };
    }
    const alternative = check.actions.find(action => action.tool === 'get_document');
    const newGap = check.actions[1]?.gap || check.gap;
    const message = alternative ? readForGap(alternative.gap || check.gap, alternative) : replanMessage(newGap, probes);
    return { message, probes };
  }

  async function processBatch(calls, signal, decisionStep) {
    const priorCalls = history.map(({ call }) => call);
    let candidate = null;
    for (const call of calls) {
      const result = summarizeResult(call);
      let revisitedSearch = false;
      if (trackRevisitedSearches && call.tool === 'search' && result.ids.size) {
        const revisited = [...result.ids].filter(id => seenDocuments.has(id)).length;
        revisitedSearch = revisited / result.ids.size >= MIN_REVISITED_SHARE;
      }
      if (mode === 'C' && call.tool === 'search' && call.arguments.query) attemptedQueries.add(queryKey(call.arguments.query));
      history.push({ call, result, revisitedSearch });
      if (history.length > windowSize) history.shift();
      const match = detectCandidate(history, repeatThreshold, searchOverlap, calls[0].id);
      if (!revisitedSearch && call.tool === 'search' && candidate?.reason === 'revisited-search') candidate = null;
      candidate = match ?? candidate;
    }

    const callId = calls.at(-1).id;
    const report = { calls, candidate, check: null, reminder: null, suppressed: null, probes: [] };
    let delivered = [];
    if (candidate) {
      if (signal?.aborted) {
        report.suppressed = 'aborted';
      } else if (reminderCount >= maxReminders) {
        report.suppressed = 'reminder-limit';
      } else if (callId - lastReminderId <= cooldownCalls) {
        report.suppressed = 'cooldown';
      } else if (mode === 'C' && checks >= maxChecks) {
        report.suppressed = 'check-limit';
      } else if (mode === 'C' && decisionStep - lastCheckStep < checkSpacingSteps) {
        report.suppressed = 'check-spacing';
      } else {
        if (mode === 'C') {
          const check = await semanticCheck(candidate, priorCalls, calls, signal);
          if (check[NOT_DISPATCHED]) {
            report.suppressed = check.issue;
          } else {
            checks++;
            lastCheckStep = decisionStep;
            report.check = check;
          }
        }
        if (mode === 'B' || (report.check?.status === 'stalled' && !signal?.aborted)) {
          const { message, probes, exposedHits = [] } = await intervention(candidate, report.check, calls, signal);
          report.probes = probes;
          if (!signal?.aborted) {
            report.reminder = { message, callId };
            delivered = exposedHits;
            reminderCount += 1;
            lastReminderId = callId;
          }
        }
      }
    }

    for (const call of calls) {
      for (const document of call.documents) {
        rememberDocument(document, call.tool, call.id);
      }
    }
    for (const { callId, hit } of delivered) {
      presentedPivots.add(hit.docid);
      rememberDocument({ id: hit.docid, text: hit.snippet, truncated: true }, 'search', callId);
    }
    return report;
  }

  function flush({ signal, step } = {}) {
    if (!pending.length) return Promise.resolve(null);
    const calls = pending;
    pending = [];
    const decisionStep = step ?? ++batchNumber;
    const result = inFlight.then(() => processBatch(calls, signal, decisionStep));
    inFlight = result.catch(() => undefined);
    return result;
  }

  return { record, flush };
}
