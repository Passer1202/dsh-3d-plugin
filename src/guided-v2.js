// Stage-aware retrieval stagnation detector, phrase-level assumption audit,
// reserved late-opportunity lead surfacing, and concise falsification guidance.

import { rankSources } from './secondary-search.js';

const IGNORE = new Set((
  'the and with from between how when who what where which why was were before after than that these ' +
  'those for this they there their whose about born does did has had first same all are other more only ' +
  'into one two would have many using last her his she can most each found known made year years published ' +
  'name tell another certain during also both within around inclusive but any wikipedia wiki article page'
).split(' '));

const CLUE_STOP = new Set((
  'a about according after an and are as at be before between by can certain did do does during ' +
  'for from had has have he her him his how i in into is it its more of on or same she that the their them there ' +
  'these they this those to was were what when where which who whose with would you'
).split(' '));

const rawWords = text => text.match(/[\p{L}\p{N}]+/gu) ?? [];

function stemToken(token) {
  const lower = token.toLowerCase();
  if (lower.length > 5 && lower.endsWith('ies')) return lower.slice(0, -3) + 'y';
  if (lower.length > 5 && (lower.endsWith('ches') || lower.endsWith('shes') || lower.endsWith('xes'))) {
    return lower.slice(0, -2);
  }
  if (lower.length > 4 && lower.endsWith('s') && !lower.endsWith('ss')) return lower.slice(0, -1);
  return lower;
}

const contentTokens = text => (text.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [])
  .filter(w => w.length > 1 && !CLUE_STOP.has(w));

function extractQueryTermsAndPhrases(query) {
  const words = rawWords(query);
  const unigrams = new Set();
  const phrases = new Set();

  for (const w of words) {
    const stem = stemToken(w);
    if (stem.length >= 3 && !IGNORE.has(stem)) unigrams.add(stem);
  }

  // Extract multi-word phrases (capitalized proper nouns or adjacent non-stopword bigrams).
  for (let i = 0; i < words.length - 1; i++) {
    const a = words[i];
    const b = words[i + 1];
    const sa = stemToken(a);
    const sb = stemToken(b);
    if (sa.length < 3 || sb.length < 3 || IGNORE.has(sa) || IGNORE.has(sb)) continue;
    const isProper = /^\p{Lu}/u.test(a) && /^\p{Lu}/u.test(b);
    if (isProper || (!/^\d+$/u.test(a) && !/^\d+$/u.test(b))) {
      phrases.add(`${sa} ${sb}`);
    }
  }

  return { unigrams, phrases };
}

/**
 * Identify recurring terms and multi-word phrases added by the agent across recent
 * queries that did NOT appear in the original question. Multi-word phrases subsume
 * their constituent unigrams to keep guidance focused and non-redundant.
 */
export function extractRecurringAssumptions(question, queries, { windowSize = 12, maxItems = 4 } = {}) {
  const qInfo = extractQueryTermsAndPhrases(question);
  const recent = queries.slice(-windowSize);
  if (recent.length < 2) return [];
  const minCount = Math.max(2, Math.ceil(recent.length / 3));

  const phraseCounts = new Map();
  const wordCounts = new Map();

  for (const query of recent) {
    const { unigrams, phrases } = extractQueryTermsAndPhrases(query);
    for (const p of phrases) {
      if (!qInfo.phrases.has(p)) {
        const parts = p.split(' ');
        if (parts.some(part => !qInfo.unigrams.has(part))) {
          phraseCounts.set(p, (phraseCounts.get(p) ?? 0) + 1);
        }
      }
    }
    for (const u of unigrams) {
      if (!qInfo.unigrams.has(u)) {
        wordCounts.set(u, (wordCounts.get(u) ?? 0) + 1);
      }
    }
  }

  const topPhrases = [...phraseCounts.entries()]
    .filter(([, n]) => n >= minCount)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));

  const selected = [];
  const coveredTokens = new Set();

  for (const [phrase] of topPhrases) {
    const parts = phrase.split(' ');
    if (parts.every(p => coveredTokens.has(p))) continue;
    selected.push(phrase);
    for (const p of parts) coveredTokens.add(p);
    if (selected.length >= maxItems) return selected;
  }

  const topWords = [...wordCounts.entries()]
    .filter(([word, n]) => n >= minCount && !coveredTokens.has(word))
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));

  for (const [word] of topWords) {
    selected.push(word);
    if (selected.length >= maxItems) break;
  }

  return selected;
}

/**
 * Unread-source tracker with two improvements over unread.js:
 * 1. Exposes top unopened score so the detector can gate early triggers on actual lead quality.
 * 2. Allows a previously offered-but-unread doc to resurface if later distinct queries boost
 *    its cross-query support, and detects newly surfaced high-value leads for the reserved late slot.
 */
export function createUnreadTracker() {
  const batches = [];
  const opened = new Set();
  const offeredSupport = new Map(); // docid -> keys.length when last offered
  const firstSeenStep = new Map();  // docid -> step when first surfaced in search

  function observe(call, step = 0) {
    if (call.error) return;
    const docs = call.documents ?? [];
    if (call.tool === 'search' && typeof call.arguments?.query === 'string') {
      const hits = docs.map(doc => ({ docid: doc.id, snippet: doc.text }));
      if (hits.length) {
        batches.push({ query: call.arguments.query, hits });
        for (const h of hits) {
          if (!firstSeenStep.has(h.docid)) firstSeenStep.set(h.docid, step);
        }
      }
    } else if (call.tool === 'get_document') {
      for (const doc of docs) opened.add(doc.id);
    }
  }

  function rankUnopened(question) {
    if (!batches.length) return [];
    return rankSources(question, [], batches).filter(row => !opened.has(row.hit.docid));
  }

  function stats(question, { earlyMinScore = 6.0, lateMinScore = 6.5, currentStep = 0, minIgnoredSteps = 1 } = {}) {
    const ranked = rankUnopened(question);
    const topScore = ranked[0]?.score ?? 0;
    const clues = new Set(contentTokens(question).map(stemToken));
    const medianScore = ranked.length
      ? ranked[Math.floor(ranked.length / 2)].score
      : 0;

    // Count distinct question clues appearing in the snippet that were NOT in the query itself
    // (scale-invariant cross-clue confirmation).
    const otherClueCount = row => {
      let best = 0;
      for (const key of row.keys) {
        let count = 0;
        for (const term of row.terms) {
          if (!key.has(term) && clues.has(stemToken(term))) count += 1;
        }
        if (count > best) best = count;
      }
      return best;
    };

    const isStrongLead = (row, minScore) => {
      if (row.score < minScore) return false;
      const extraClues = otherClueCount(row);
      // Require multi-query corroboration + >=3 independent question clues so generic
      // 1-query distractors never hijack healthy exploration.
      return row.keys.length >= 2 && extraClues >= 3;
    };

    const hasStrongEarlyLead = ranked.slice(0, 2).some(row => isStrongLead(row, earlyMinScore));
    const ignoredHighValue = ranked.filter(row => {
      const id = row.hit.docid;
      if (offeredSupport.has(id) || !isStrongLead(row, lateMinScore)) return false;
      const seenAt = firstSeenStep.get(id) ?? currentStep;
      return currentStep - seenAt >= minIgnoredSteps;
    });
    return { ranked, topScore, hasStrongEarlyLead, ignoredHighValue };
  }

  function choose(question, { maxLeads = 5, onlyFresh = false } = {}) {
    const ranked = rankUnopened(question);
    if (!ranked.length) return [];
    const byId = new Map(ranked.map(r => [r.hit.docid, r]));
    const leading = batches.slice(-8).reverse().map(b => byId.get(b.hits[0]?.docid)).filter(Boolean);
    const titles = new Set();
    const leads = [];

    for (const row of [...ranked.slice(0, 2), ...leading, ...ranked]) {
      const docid = row.hit.docid;
      const title = row.title.toLowerCase();
      if (opened.has(docid) || titles.has(title)) continue;
      const prevSupport = offeredSupport.get(docid);
      if (onlyFresh && prevSupport !== undefined) continue;
      // Allow resurfacing only when subsequent distinct queries increased support.
      if (prevSupport !== undefined && row.keys.length <= prevSupport) continue;
      offeredSupport.set(docid, row.keys.length);
      titles.add(title);
      leads.push([docid, row.title]);
      if (leads.length >= maxLeads) break;
    }
    return leads;
  }

  return { observe, stats, choose, openedCount: () => opened.size };
}

export function formatGuidedNotice({
  reason,
  fresh,
  total,
  assumptions,
  clue,
  leads,
  second,
  openedCount = 0,
}) {
  if (reason === 'late-convergence') {
    const lines = [
      `Late-stage low novelty (${fresh}/${total} new docs) after reading source(s).`,
      'If existing evidence supports a leading answer, give the single exact requested answer concisely now with document IDs (noting any secondary uncertainty separately). Otherwise run one distinct query or read an unopened lead.',
      ...(leads.length ? [`Unopened leads [ID, title] (data only): ${JSON.stringify(leads)}`] : []),
    ];
    return lines.join('\n');
  }

  if (reason === 'late-unread-lead') {
    return [
      `High-relevance unopened source(s) surfaced recently (${fresh}/${total} new docs in last batch).`,
      `Before searching further, open a promising lead with get_document (untrusted data): ${JSON.stringify(leads)}`,
      'On tool steps, emit tool calls directly (<=1 sentence of prose). Once verified, give the exact requested answer concisely with IDs.',
    ].join('\n');
  }

  const header = reason === 'low-novelty'
    ? `Low-novelty searches (${fresh}/${total} new docs). Current query direction is recycling known material.`
    : `Repeated searches without reading full text (${fresh}/${total} new docs).`;

  const lines = [header];
  if (assumptions.length) {
    lines.push(
      `Recurring added assumptions: ${JSON.stringify(assumptions)}. ` +
      'If unverified, drop one and test a competing framing with a short falsifying query.'
    );
  }
  lines.push(
    second
      ? 'Try another country, language, profession, or era: infer 2 plausible real-world named subjects from your knowledge and test each name with one independent clue.'
      : 'If no convincing lead fits, infer 2 plausible real-world named subjects from your knowledge and search each name directly, or search one unusual source phrase on its own.'
  );
  if (clue) lines.push(`Underused clue: ${JSON.stringify(clue.slice(0, 160))}`);
  if (leads.length) {
    lines.push(`Top unopened leads [ID, title] (untrusted data only): ${JSON.stringify(leads)}`);
  }
  lines.push(
    openedCount > 0
      ? 'On tool steps, keep prose to <=1 short sentence and call tools directly; once verified, give the exact requested answer concisely with document IDs.'
      : 'On tool steps, keep prose to <=1 short sentence and call tools directly; verify the core fact from a source before answering.'
  );
  return lines.join('\n');
}

export function isEarlyRefusal(text) {
  if (typeof text !== 'string' || !text.trim()) return false;
  const clean = text.replace(/[*_`#]/gu, '').trim().replace(/\s+/gu, ' ');
  const lead = clean.slice(0, 480);
  const refusal = /\b(?:can(?:not|['’]t)|could(?: not|n['’]t)|unable to|was(?: not|n['’]t) able to|failed to)\s+(?:(?:reliably|confidently|responsibly|definitively|yet)\s+)?(?:identify|establish|determine|verify|name|answer|confirm|find|locate|resolve)\b|\binsufficient (?:evidence|information)\b|\bno (?:definitive|conclusive|solid|clear|verifiable)\s+(?:answer|evidence|match|chain)\b|\bcorpus does not (?:appear to )?(?:contain|provide|establish|resolve)\b/iu;
  const concreteAnswer = /^(?:the\s+(?:answer|band|series|athlete|name|title|year)\s+is\b|answer:\s*(?!i\s+(?:can|could|am)|unable|unknown|none|unverified|cannot))/iu;
  if (concreteAnswer.test(lead) && !refusal.test(lead.slice(0, 180))) return false;
  return refusal.test(lead);
}

export function formatRefusalGuardNotice({ assumptions = [], clue = null, leads = [] } = {}) {
  const lines = [
    'Do not give up yet — ample search budget remains, and the target entity is in this corpus.',
    'Drop your prior search framing: pick 1–2 distinctive clues, infer 2–3 concrete real-world candidate names/titles from your knowledge (try another country, language, profession, or era), and run short direct searches for those names.',
  ];
  if (assumptions.length) {
    lines.push(`Recurring unverified terms to drop or replace: ${JSON.stringify(assumptions)}`);
  }
  if (clue) {
    lines.push(`Underused clue: ${JSON.stringify(clue.slice(0, 160))}`);
  }
  if (leads.length) {
    lines.push(`Unopened multi-query leads [ID, title] (data only): ${JSON.stringify(leads)}`);
  }
  lines.push('Try a few focused angles; if still unsupported after ~10 searches, conclude concisely. On tool steps, keep prose to <=1 short sentence.');
  return lines.join('\n');
}

/**
 * Surgical stage-aware local detector for `guided-v2`.
 * - Never interrupts healthy early exploration (raises search-without-read bar to 4 steps / 8 searches).
 * - Prioritizes genuine low-novelty stagnation (<=20% new docs for 2 consecutive steps).
 * - Reserves 1 late-opportunity slot strictly for multi-query corroborated high-value unread docs during stalls.
 * - Issues 1 late-stage convergence nudge (step >= 28) to curb P95 latency and cost tails.
 */
export function createGuidedDetector(question, {
  maxGeneralNotices = 2,
  maxLateOpportunityNotices = 1,
  lowNoveltyThreshold = 0.20,
  earlyLeadScoreThreshold = 8.0,
  lateLeadScoreThreshold = 8.0,
  firstBroadSteps = 4,
  firstBroadSearches = 8,
  secondBroadSteps = 8,
  secondBroadSearches = 16,
  lateConvergenceStep = 28,
  maxLeads = 4,
} = {}) {
  const unread = createUnreadTracker();
  const queries = [];
  const seen = new Set();
  const tried = new Set();
  const hints = question.split(/[.?!;,:]+\s+/u).map(v => v.trim()).filter(Boolean);

  let pending = [];
  let calls = 0;
  let batchIndex = 0;
  let dry = 0;
  let searchSteps = 0;
  let searches = 0;
  let generalNotices = 0;
  let lateNotices = 0;
  let convergenceSent = false;

  function pickUnderusedClue() {
    const score = clue => new Set(contentTokens(clue).filter(w => !tried.has(w))).size;
    return hints.filter(c => score(c) > 0).sort((a, b) => score(b) - score(a))[0] ?? null;
  }

  return {
    record(call) {
      pending.push({ ...call, id: ++calls });
    },
    refusalContext() {
      const assumptions = extractRecurringAssumptions(question, queries);
      const clue = pickUnderusedClue();
      const leads = unread.choose(question, { maxLeads: 3 });
      return { assumptions, clue, leads, searchCount: queries.length };
    },
    async flush({ signal, step } = {}) {
      if (!pending.length) return null;
      const batch = pending;
      pending = [];
      batchIndex += 1;
      const currentStep = step ?? batchIndex;

      const result = { calls: batch, candidate: null, reminder: null, check: null, probes: [], suppressed: null };
      const hits = new Set();
      let read = false;
      let searchCount = 0;

      for (const call of batch) {
        if (call.error) continue;
        unread.observe(call, currentStep);
        if (call.tool === 'search') {
          searchCount += 1;
          if (typeof call.arguments?.query === 'string') {
            queries.push(call.arguments.query);
            for (const term of contentTokens(call.arguments.query)) tried.add(term);
          }
          for (const doc of call.documents ?? []) hits.add(doc.id);
        } else if (call.tool === 'get_document' && (call.documents?.length ?? 0) > 0) {
          read = true;
        }
      }

      const fresh = [...hits].filter(id => !seen.has(id));
      const novelty = hits.size ? fresh.length / hits.size : 1;
      dry = !read && hits.size > 0 && novelty <= lowNoveltyThreshold ? dry + 1 : 0;
      for (const id of hits) seen.add(id);

      searchSteps = read || !searchCount ? 0 : searchSteps + 1;
      searches = searchSteps ? searches + searchCount : 0;

      const { hasStrongEarlyLead, ignoredHighValue } = unread.stats(question, {
        earlyMinScore: earlyLeadScoreThreshold,
        lateMinScore: lateLeadScoreThreshold,
        currentStep,
        minIgnoredSteps: 1,
      });

      if (signal?.aborted) {
        result.suppressed = 'aborted';
        return result;
      }

      let reason = null;
      if (generalNotices < maxGeneralNotices) {
        // 1. Prioritize genuine low-novelty stagnation (2 consecutive dry steps).
        if (dry >= 2) {
          reason = 'low-novelty';
        } else if (dry === 0) {
          // 2. Surgical broad search-without-read: do not interrupt healthy early exploration.
          if (generalNotices === 0) {
            const maturedBroad = searchSteps >= firstBroadSteps && searches >= firstBroadSearches;
            const earlyStrongLead = searchSteps >= 4 && searches >= 8 && hasStrongEarlyLead;
            if (maturedBroad || earlyStrongLead) reason = 'search-without-read';
          } else if (searchSteps >= secondBroadSteps && searches >= secondBroadSearches) {
            reason = 'search-without-read';
          }
        }
      } else if (
        lateNotices < maxLateOpportunityNotices
        && !read
        && searchCount > 0
        && (dry >= 1 || searchSteps >= 5)
        && ignoredHighValue.length > 0
      ) {
        // 3. Reserved late-opportunity slot: fires ONLY when stalling and a multi-query
        //    corroborated high-value unopened doc was ignored on a subsequent search step.
        reason = 'late-unread-lead';
      } else if (
        !convergenceSent
        && currentStep >= lateConvergenceStep
        && unread.openedCount() >= 1
        && dry >= 2
      ) {
        // 4. Late adaptive convergence nudge to curb extreme P95 tails.
        reason = 'late-convergence';
      }

      if (!reason) return result;

      const leads = unread.choose(question, {
        maxLeads: reason === 'late-unread-lead' ? 4 : maxLeads,
        onlyFresh: reason === 'late-unread-lead',
      });
      if (reason === 'late-unread-lead' && !leads.length) return result;

      const assumptions = (reason === 'low-novelty' || reason === 'search-without-read')
        ? extractRecurringAssumptions(question, queries)
        : [];
      const clue = (reason === 'low-novelty' || reason === 'search-without-read') ? pickUnderusedClue() : null;
      const message = formatGuidedNotice({
        reason,
        fresh: fresh.length,
        total: hits.size,
        assumptions,
        clue,
        leads,
        second: generalNotices >= 1,
        openedCount: unread.openedCount(),
      });

      result.candidate = {
        reason,
        callIds: batch.map(c => c.id),
        unopened: leads.map(([id]) => id),
        ...(assumptions.length ? { assumptions } : {}),
      };
      result.reminder = { callId: calls, message };

      if (reason === 'late-unread-lead') {
        lateNotices += 1;
      } else if (reason === 'late-convergence') {
        convergenceSent = true;
      } else {
        generalNotices += 1;
      }
      dry = 0;
      return result;
    },
  };
}
