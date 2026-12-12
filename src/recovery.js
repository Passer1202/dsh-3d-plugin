import { followupQueries, repeatedTruncation, revisitDocument, secondarySearch } from './secondary-search.js';

export const isRecoveryProfile = profile => ['recovery', 'split', 'split-focus', 'split-plus'].includes(profile);

export function needsRecovery(profile, first, maxSteps) {
  if (first.status !== 'completed' || maxSteps - first.steps < 2) return false;
  if (profile === 'split-plus') return declinedAnswer(first.answer) && followupQueries(first.events).length > 0;
  return unresolvedDraft(first.answer) ||
    (isRecoveryProfile(profile) && profile !== 'recovery' && first.events.some(e => e.type === 'reminder'));
}

export function recoveryRoute(profile, first, maxSteps) {
  if (!needsRecovery(profile, first, maxSteps)) return 'keep';
  if (profile === 'split-plus') return 'followup';
  if (profile === 'split-focus' && repeatedTruncation(first.events)) return 'focus';
  return !profile || profile === 'recovery' ? 'recovery' : 'split';
}

// No reference labels, answer keys or task IDs are involved in the retry decision.
export function unresolvedDraft(answer) {
  const text = answer.replace(/[*_`]/gu, '').replace(/\s+/gu, ' ');
  return /\b(?:cannot|can['’]t|could not|couldn['’]t|unable to|failed to) (?:\w+ ){0,2}(?:find|identify|locate|verify|confirm|determine|establish|answer|provide|name|be determined)\b/iu.test(text)
    || /\b(?:no (?:matching|supporting|relevant) (?:document|evidence|source)|insufficient evidence|unconfirmed|would be (?:a guess|speculation)|(?:not|never) (?:appear to )?contain (?:a|the|any) (?:matching )?(?:source|document|answer)|none of (?:the|my) (?:tests|searches|sources|documents) (?:found|produced|returned|confirm))\b/iu.test(text);
}

// Only reopen a clear refusal. An otherwise specific answer may acknowledge
// that some secondary details could not be checked.
export function declinedAnswer(answer) {
  const text = answer.replace(/[*_#`]/gu, '').trim();
  const conclusion = text.split(/\n\s*\n/u).at(-1).replace(/\s+/gu, ' ');
  return /\b(?:insufficient (?:evidence |information )?to (?:confirm|establish|identify|answer|determine)|unresolved (?:identification|question)|(?:cannot|unable to|can['’]t|declin(?:e|ing) to) (?:give|provide|name|assert|identify)|would be (?:a guess|speculation))\b/iu.test(conclusion);
}

const common = new Set(('the a an for from have that their this then more than they were been are which who what into ' +
  'was when about where how between would with other same after before during does these where whose name also').split(' '));
const terms = s => new Set((s.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [])
  .filter(w => w.length >= 3 && !common.has(w)));

// Only rank documents already returned in this task. Repetition alone is a weak signal.
// Favor a source that also matches clues outside the query that retrieved it.
export function recoveryPlan(question, events) {
  const clues = terms(question);
  const opened = new Set();
  const hits = new Map();
  const tried = new Set();
  for (const e of events) {
    if (e.type !== 'tool' || e.error || e.source) continue;
    if (e.tool === 'get_document' && e.result?.text) {
      opened.add(e.result.docid);
    } else if (e.tool === 'search' && Array.isArray(e.result)) {
      const query = e.arguments?.query?.trim().toLowerCase().replace(/\s+/gu, ' ');
      if (!query) continue;
      for (const w of terms(query)) tried.add(w);
      for (const [rank, hit] of e.result.entries()) {
        if (!hit?.docid || typeof hit.snippet !== 'string') continue;
        const seen = hits.get(hit.docid) ?? { id: hit.docid, rank, queries: new Set(), overlap: 0, beyond: 0 };
        seen.queries.add(query);
        seen.rank = Math.min(rank, seen.rank);
        const matched = [...terms(hit.snippet)].filter(term => clues.has(term));
        const keywords = terms(query);
        seen.beyond = Math.max(seen.beyond, matched.filter(w => !keywords.has(w)).length);
        seen.overlap = Math.max(seen.overlap, matched.length);
        hits.set(hit.docid, seen);
      }
    }
  }
  const weight = hit => hit.overlap + Math.min(hit.queries.size, 4) - hit.rank;
  const unread = [...hits.values()].filter(hit => !opened.has(hit.id) && hit.rank <= 1 &&
    hit.overlap >= Math.max(3, clues.size * 0.35) && hit.beyond >= 2 && hit.queries.size >= 2)
    .sort((a, b) => weight(b) - weight(a)).slice(0, 1).map(hit => hit.id);
  const unused = [...clues].filter(term => !tried.has(term)).slice(0, 6);
  const guidance = [
    'Reopen the unanswered question from scratch. The previous search was inconclusive. Do not assume its candidate or repeat its conclusion.',
    'Work out likely real-world identities from the clues. Use short searches for a distinctive statistic, relationship or phrase on its own. ' +
    'Translate indirect clues into likely terms used by sources. Test alternative names or regions when results conflict. Cross-check the requested detail.',
    ...(unused.length ? ['Question terms not yet tried directly: ' + JSON.stringify(unused) + '.'] : []),
    ...(unread.length ? ['Repeated high-ranking sources seen only in excerpts: ' + JSON.stringify(unread) +
      '. Read a body only if relevant. Rank alone is not evidence.'] : []),
    'Give your strongest supported specific answer, with a document ID and any material caveats. Never fabricate a citation.',
  ].join(' ');
  return { unread, unused, guidance };
}

// Each pass runs the native loop with the question and one notice. All passes
// use one signal and one decision budget. Replay substitutes the entire prefix.
export async function withRecovery(options, run, firstPass) {
  const { maxSteps = 20, question, signal, onEvent } = options;
  const profile = options.detectorOptions?.flashProfile;
  const plus = profile === 'split-plus';
  const prefix = { ...options, detectorOptions: { flashProfile: plus ? 'split-focus' : 'balanced' } };
  const original = firstPass ? await firstPass(prefix) : plus ? await withRecovery(prefix, run) : await run(prefix);
  const route = recoveryRoute(profile, original, maxSteps);
  if (signal?.aborted || route === 'keep') return original;
  const firstPlan = route === 'recovery' ? recoveryPlan(question, original.events) : {};
  const marker = { type: plus ? 'followup_start' : 'recovery_start', previousSteps: original.steps,
    unread: firstPlan.unread ?? [], unused: firstPlan.unused ?? [] };
  onEvent?.(marker);
  const input = { question, events: original.events, retrieval: options.retrieval, signal, onErrorRecord: onEvent };
  const focused = route === 'focus' ? await revisitDocument(input) : null;
  const records = focused?.records ?? [];
  for (const event of records) onEvent?.(event);
  let plan = focused?.guidance ? focused : firstPlan;
  if (!plan.guidance) {
    plan = await secondarySearch({...input, followup:plus});
    records.push(...plan.records);
    for (const event of plan.records) onEvent?.(event);
    if (plus && !plan.guidance) return {...original, events:[...original.events, marker, ...records]};
  }
  const remaining = maxSteps - original.steps;
  const extra = await run({ ...options, maxSteps: plus ? Math.min(6, remaining) : remaining, recoveryNotice: plan.guidance,
    detectorOptions: { flashProfile: 'lean' } });
  return { ...extra, steps: original.steps + extra.steps,
    events: [...original.events, marker, ...records, ...extra.events],
    sessionLog: [...original.sessionLog, ...extra.sessionLog] };
}
