// This plugin can only use the user question and tool results already in the session.
// Preserve source positions: never paraphrase or join distant spans without a separator.
import { readingNotice, unreadSources } from './unread.js';
import { directionNotice } from './hypotheses.js';
const ignored = new Set(('a about according after an and are as at be before between by can certain did do does during ' +
  'for from had has have he her him his how i in into is it its more of on or same she that the their them there ' +
  'these they this those to was were what when where which who whose with would you').split(' '));
const words = text => (text.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [])
  .filter(term => term.length > 1 && !ignored.has(term));
const pairs = terms => terms.slice(1).map((term, i) => terms[i] + ' ' + term);
const gap = '\n[…]\n';
export const localFlashProfile = profile => ['lean','balanced','reading','evidence','contrast','guided-v2'].includes(profile);

function boundary(text, offset) {
  if (offset >= text.length) return text.length;
  const space = text.slice(offset, offset + 40).search(/\s/u);
  return space >= 0 ? offset + space : offset + Number(/[\uDC00-\uDFFF]/u.test(text[offset]));
}

export function extractPassages(text, question, query, body = false, expanded = false) {
  const [lead, width, limit] = body ? [2000, 1050, 5] : expanded ? [250, 390, 2] : [150, 410, 1];
  if (text.length <= lead + width * limit + 120) return text;
  const ask = words(question);
  const target = new Set(words(query));
  const focus = new Set(words(question.split(/[?.!]+\s+/u).at(-1)));
  const terms = new Set([...ask, ...target]);
  const phrases = new Set([...pairs(ask), ...pairs(words(query))]);
  const chunks = [];
  const counts = new Map();
  for (let pos = lead; pos < text.length; pos += Math.floor(width / 2)) {
    const start = boundary(text, Math.max(lead, Math.min(pos, text.length - width)));
    const end = boundary(text, Math.min(text.length, start + width));
    const sequence = words(text.slice(start, end));
    const found = [...new Set(sequence)].filter(term => terms.has(term));
    for (const term of found) counts.set(term, (counts.get(term) ?? 0) + 1);
    chunks.push({ start, end, found, matches: new Set(pairs(sequence).filter(pair => phrases.has(pair))).size });
    if (end === text.length) break;
  }
  for (const part of chunks) {
    part.score = part.matches * 4;
    for (const term of part.found) {
      const weight = 1 + Number(focus.has(term)) + Number(target.has(term));
      part.score += weight * Math.log1p(chunks.length / counts.get(term));
    }
  }
  const spans = [{ start: 0, end: boundary(text, lead) }];
  for (const part of chunks.sort((a, b) => b.score - a.score || a.start - b.start)) {
    if (spans.some(s => s.start < part.end && part.start < s.end)) continue;
    spans.push(part);
    if (spans.length > limit) break;
  }
  const selected = spans.sort((a, b) => a.start - b.start);
  let output = '';
  let cursor = 0;
  for (const { start, end } of selected) {
    output += (start > cursor ? gap : '') + text.slice(start, end);
    cursor = end;
  }
  return output + (cursor < text.length ? gap : '');
}

// Recreate the same prefix on every request, even when a later query opens a different passage.
export function leanMessages(messages, question, profile = 'lean') {
  const evidence = profile === 'evidence';
  const reading = evidence || profile === 'reading' || profile === 'contrast';
  const balanced = reading || profile === 'balanced';
  let decision = 0;
  const calls = new Map();
  const queries = new Map();
  const seen = new Map();
  const bodies = new Set();
  const complete = new Map();
  return messages.map(message => {
    if (message.role === 'assistant') {
      decision++;
      for (const call of message.tool_calls ?? []) calls.set(call.id, call.function);
      return message;
    }
    if (message.role !== 'tool') return message;
    const call = calls.get(message.tool_call_id);
    if (!['search', 'get_document'].includes(call?.name)) return message;
    let args, value;
    try {
      args = JSON.parse(call.arguments);
      value = JSON.parse(message.content);
    } catch { return message; }
    if (call.name === 'get_document') {
      if (!value || typeof value.text !== 'string' || typeof value.docid !== 'string'
        || value.docid !== args?.doc_id) return message;
      if (bodies.has(value.docid)) {
        if (balanced && complete.get(value.docid) === message.content) {
          return { ...message, content: JSON.stringify({ docid: value.docid, same_body: true }) };
        }
        complete.set(value.docid, message.content);
        return message;
      }
      bodies.add(value.docid);
      const excerpt = extractPassages(value.text, question, queries.get(value.docid) ?? '', true);
      if (excerpt === value.text) {
        complete.set(value.docid, message.content);
        return message;
      }
      return { ...message, content: JSON.stringify({ docid: value.docid, text: excerpt,
        truncated: true, note: 'Read this ID again for the complete available text.' }) };
    }
    if (typeof args?.query !== 'string' || !Array.isArray(value)
        || !value.every(h => typeof h?.docid === 'string' && typeof h.snippet === 'string')) return message;
    // Preserve the exact opening retrieval, including attribution and dates.
    // Only later results are shortened. Never rewrite the cached prefix.
    if (reading && (decision === 1 || (evidence && decision === 2))) {
      for (const {docid,snippet} of value) {
        queries.set(docid,args.query);
        const prior=seen.get(docid) ?? new Set();
        prior.add(snippet);
        seen.set(docid,prior);
      }
      return message;
    }
    const results = value.map(({ docid, snippet }, rank) => {
      queries.set(docid, args.query);
      const prior = seen.get(docid) ?? new Set();
      // Preserve the leading result for each hypothesis. A date, author or
      // identifier can be essential even if it barely overlaps the question.
      const excerpt = evidence && rank === 0 ? snippet
        : extractPassages(snippet, question, args.query, false, balanced && rank < 2);
      if (prior.has(excerpt) || (balanced && [...prior].some(shown => shown === snippet ||
        excerpt.split(gap).every(part => shown.includes(part))))) return { docid, same_excerpt: true };
      prior.add(excerpt);
      seen.set(docid, prior);
      return { docid, snippet: excerpt };
    });
    return { ...message, content: JSON.stringify(results) };
  });
}

// Track novelty per completed decision so parallel queries cannot trigger an early warning.
export function leanDetector(question, profile = 'lean') {
  const contrast=profile==='contrast';
  const suggestions=['reading','evidence','contrast'].includes(profile) ? unreadSources() : null;
  const queries=[];
  const seen = new Set();
  const tried = new Set();
  let pending = [];
  let dry = 0;
  let notices = 0;
  let calls = 0;
  let searchSteps = 0;
  let searches = 0;
  let prompted = false;
  const hints = question.split(/[.?!;,:]+\s+/u).map(value => value.trim()).filter(Boolean);
  return {
    record(call) { pending.push({ ...call, id: ++calls }); },
    async flush({ signal }) {
      if (!pending.length) return null;
      const batch = pending;
      pending = [];
      const result = { calls: batch, candidate: null, reminder: null, check: null, probes: [], suppressed: null };
      const hits = new Set();
      let read = false;
      let count = 0;
      for (const call of batch) {
        if (call.error) continue;
        suggestions?.observe(call);
        if (call.tool === 'search') {
          count++;
          if (contrast && typeof call.arguments.query==='string') queries.push(call.arguments.query);
          for (const term of words(call.arguments.query ?? '')) tried.add(term);
          for (const doc of call.documents) hits.add(doc.id);
        } else if (call.documents.length) read = true;
      }
      const fresh = [...hits].filter(id => !seen.has(id));
      dry = !read && hits.size && fresh.length / hits.size <= 0.2 ? dry + 1 : 0;
      for (const id of hits) seen.add(id);
      searchSteps = read || !count ? 0 : searchSteps + 1;
      searches = searchSteps ? searches + count : 0;
      const broad = (profile === 'balanced' || suggestions !== null) && !prompted &&
        searchSteps >= (contrast?2:3) && searches >= (contrast?4:5);
      const stillSearching = suggestions && prompted && searchSteps >= (contrast?6:8) && searches >= (contrast?10:12);
      if ((!broad && !stillSearching && dry < 2) || signal?.aborted || notices >= 2) return result;
      const score = clue => new Set(words(clue).filter(word => !tried.has(word))).size;
      const clue = hints.filter(score).sort((a, b) => score(b) - score(a))[0];
      const pivot = clue ? 'check this underused clue independently: ' + JSON.stringify(clue.slice(0, 180))
        : 'test a different candidate by dropping the assumed name and combining two independent facts.';
      const message = broad
        ? 'Several searches without opening a source. If ready, answer. Otherwise use the most distinctive clue ' +
          'to infer one or two plausible candidates. Treat them as hypotheses. Test a name against an independent ' +
          'clue in a short query, or open the most promising source. Drop a name if the evidence contradicts it.'
        : 'Repeated results. If the requested fact is supported, answer now. Otherwise ' + pivot;
      const guidance=contrast ? directionNotice({question,sources:suggestions,queries,clue,
        fresh:fresh.length,total:hits.size,second:prompted}) : suggestions && readingNotice(question,suggestions,clue,dry>=2);
      result.candidate = { reason: broad || stillSearching ? 'search-without-read' : 'low-novelty',
        callIds: batch.map(call => call.id),...(guidance && {unopened:guidance.leads}) };
      const reasoning = profile==='evidence' && prompted
        ? 'Your last batch surfaced '+fresh.length+' new document IDs out of '+hits.size+'. ' +
          'If the trail is still inconclusive, reconsider the assumption behind the searches. '+
          'Translate a clue into the terms a source would actually use. Test that clue without the leading candidate, '+
          'then verify a new hypothesis against another constraint.\n'
        : '';
      result.reminder = { callId: calls, message:reasoning+(guidance?.message ?? message) };
      notices++;
      prompted = true;
      dry = 0;
      return result;
    },
  };
}
