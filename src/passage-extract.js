// Fact-preserving, sentence-aware, multi-query extractive passage selection.
// Never paraphrases source text; every returned span is a verbatim substring in original order.

const IGNORED = new Set((
  'a about according after an and are as at be before between by can certain did do does during ' +
  'for from had has have he her him his how i in into is it its more of on or same she that the their them there ' +
  'these they this those to was were what when where which who whose with would you'
).split(' '));

export const PASSAGE_GAP = '\n[…]\n';

const tokenize = text => (text.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [])
  .filter(term => term.length > 1 && !IGNORED.has(term));

const bigrams = terms => terms.slice(1).map((term, i) => `${terms[i]} ${term}`);

function snapWordBoundary(text, offset, direction) {
  if (offset <= 0) return 0;
  if (offset >= text.length) return text.length;
  if (direction === 'backward') {
    const start = Math.max(0, offset - 40);
    const slice = text.slice(start, offset);
    const lastSpace = slice.search(/\s[^\s]*$/u);
    if (lastSpace >= 0) return start + lastSpace + 1;
    return offset - Number(/[\uDC00-\uDFFF]/u.test(text[offset]));
  }
  const space = text.slice(offset, offset + 40).search(/\s/u);
  return space >= 0 ? offset + space : offset + Number(/[\uDC00-\uDFFF]/u.test(text[offset]));
}

/**
 * Align span boundaries to sentence or paragraph breaks when nearby so dates,
 * numbers, and subject-predicate clauses are not sliced in half.
 */
export function smartBoundary(text, offset, direction = 'forward', { floor = 0, ceiling = text.length, maxShift = 140 } = {}) {
  const clamped = Math.max(floor, Math.min(ceiling, offset));
  if (clamped <= floor) return floor;
  if (clamped >= ceiling) return ceiling;

  if (direction === 'backward') {
    const searchStart = Math.max(floor, clamped - maxShift);
    const window = text.slice(searchStart, clamped);
    // Prefer paragraph break, then newline, then sentence-ending punctuation + whitespace.
    const para = window.lastIndexOf('\n\n');
    if (para >= 0) return searchStart + para + 2;
    const nl = window.lastIndexOf('\n');
    if (nl >= 0) return searchStart + nl + 1;
    let lastSentence = -1;
    for (const match of window.matchAll(/[.!?。！？]["'”’)\]]*\s+/gu)) {
      lastSentence = match.index + match[0].length;
    }
    if (lastSentence >= 0) return searchStart + lastSentence;
    return Math.max(floor, snapWordBoundary(text, clamped, 'backward'));
  }

  const searchEnd = Math.min(ceiling, clamped + maxShift);
  const window = text.slice(clamped, searchEnd);
  const para = window.indexOf('\n\n');
  if (para >= 0) return clamped + para;
  const sent = window.match(/[.!?。！？]["'”’)\]]*(?=\s|$)/u);
  if (sent) return clamped + sent.index + sent[0].length;
  const nl = window.indexOf('\n');
  if (nl >= 0) return clamped + nl;
  return Math.min(ceiling, snapWordBoundary(text, clamped, 'forward'));
}

/**
 * Bounded factual-density score capturing years, quantities/units, and
 * multi-word proper-noun entities that often carry multi-hop QA answers
 * without repeating question keywords.
 */
function factualDensityScore(slice) {
  const years = new Set(slice.match(/\b(?:1[5-9]\d{2}|20\d{2})\b/gu) ?? []);
  const quantMatches = slice.match(/\b\d+(?:[.,]\d+)?(?:\s*(?:%|km|m|ft|kg|lb|million|billion|thousand|years?|months?|days?|hours?|centur(?:y|ies)|acres?|miles?))\b/giu) ?? [];
  const plainNums = slice.match(/\b\d+(?:[.,]\d+)?\b/gu) ?? [];
  const entities = new Set(slice.match(/\b[A-Z][a-z]+(?:\s+(?:of|the|de|van|von|la|le|and)?\s*[A-Z][a-z]+)+\b/gu) ?? []);

  const yearBonus = Math.min(years.size, 2) * 1.1;
  const quantBonus = Math.min(quantMatches.length, 3) * 0.8 + Math.min(plainNums.length, 3) * 0.25;
  const entityBonus = Math.min(entities.size, 3) * 0.55;
  return Math.min(4.2, yearBonus + quantBonus + entityBonus);
}

const BOILERPLATE_HEADINGS = new Set([
  'references', 'external links', 'see also', 'notes', 'bibliography', 'further reading',
  'navigation', 'menu', 'contents', 'table of contents', 'categories', 'citations',
  'sources', 'footnotes', 'privacy policy', 'terms of use', 'cookie policy',
  'skip to content', 'share', 'search', 'login', 'sign in', 'sign up', 'subscribe',
  'advertisement', 'comments', 'related articles', 'related posts', 'footer', 'home',
]);

/**
 * Extract compact headings or structural section markers from omitted text ranges
 * (DTOC-inspired directory) so the agent can tell if the missing fact lives in a skipped section.
 */
export function extractOmittedSections(text, selectedSpans, { maxItems = 4, maxTotalChars = 220 } = {}) {
  const omittedRanges = [];
  let cursor = 0;
  for (const { start, end } of selectedSpans) {
    if (start > cursor) omittedRanges.push([cursor, start]);
    cursor = Math.max(cursor, end);
  }
  if (cursor < text.length) omittedRanges.push([cursor, text.length]);

  const seen = new Set();
  const sections = [];
  let usedChars = 0;

  for (const [rangeStart, rangeEnd] of omittedRanges) {
    const skipped = text.slice(rangeStart, rangeEnd);
    const lines = skipped.split(/\r?\n/u);
    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line || line.length < 3) continue;
      let heading = null;
      const md = line.match(/^#{1,4}\s+(.{2,70})$/u);
      const wiki = line.match(/^={2,4}\s*(.{2,70}?)\s*={2,4}$/u);
      if (md) {
        heading = md[1].trim();
      } else if (wiki) {
        heading = wiki[1].trim();
      } else if (
        line.length >= 4 && line.length <= 60
        && /^[A-Z][\p{L}\p{N}\s,&'()-]+$/u.test(line)
        && !/[.?!,;:]$/u.test(line)
        && line.split(/\s+/u).length <= 7
      ) {
        heading = line;
      }
      if (!heading) continue;
      const key = heading.toLowerCase();
      if (seen.has(key) || BOILERPLATE_HEADINGS.has(key)) continue;
      if (usedChars + heading.length > maxTotalChars) break;
      seen.add(key);
      sections.push(heading);
      usedChars += heading.length + 2;
      if (sections.length >= maxItems) return sections;
    }
  }
  return sections;
}

/**
 * Extract high-signal, sentence-aligned verbatim passages using the question and
 * ALL queries that surfaced this document.
 */
export function extractPassagesV2(text, question, queries = '', { body = false, expanded = false } = {}) {
  const [lead, width, limit] = body ? [2000, 1050, 5] : expanded ? [250, 400, 2] : [150, 420, 1];
  if (text.length <= lead + width * limit + 120) {
    return { text, truncated: false, omittedSections: [] };
  }

  const queryList = Array.isArray(queries)
    ? queries.filter(q => typeof q === 'string' && q.trim())
    : (typeof queries === 'string' && queries.trim() ? [queries] : []);

  const ask = tokenize(question);
  const focus = new Set(tokenize(question.split(/[?.!]+\s+/u).at(-1) ?? ''));
  const target = new Set();
  const queryPhrases = [];
  for (const q of queryList) {
    const qTerms = tokenize(q);
    for (const t of qTerms) target.add(t);
    queryPhrases.push(...bigrams(qTerms));
  }

  const terms = new Set([...ask, ...target]);
  const phrases = new Set([...bigrams(ask), ...queryPhrases]);

  const leadEnd = smartBoundary(text, lead, 'forward', { floor: Math.max(0, lead - 80), ceiling: text.length, maxShift: 120 });
  const chunks = [];
  const counts = new Map();

  for (let pos = leadEnd; pos < text.length; pos += Math.floor(width / 2)) {
    const rawStart = Math.max(leadEnd, Math.min(pos, text.length - width));
    const start = smartBoundary(text, rawStart, 'backward', { floor: leadEnd, ceiling: text.length, maxShift: 120 });
    const rawEnd = Math.min(text.length, start + width);
    const end = smartBoundary(text, rawEnd, 'forward', { floor: start + 80, ceiling: text.length, maxShift: 140 });
    const slice = text.slice(start, end);
    const sequence = tokenize(slice);
    const found = [...new Set(sequence)].filter(term => terms.has(term));
    for (const term of found) counts.set(term, (counts.get(term) ?? 0) + 1);
    const phraseMatches = new Set(bigrams(sequence).filter(pair => phrases.has(pair))).size;
    chunks.push({
      index: chunks.length,
      start,
      end,
      found,
      matches: phraseMatches,
      factDensity: factualDensityScore(slice),
      lexicalScore: 0,
      score: 0,
    });
    if (end >= text.length) break;
  }

  for (const part of chunks) {
    let lex = part.matches * 4;
    for (const term of part.found) {
      const weight = 1 + Number(focus.has(term)) + Number(target.has(term));
      lex += weight * Math.log1p(chunks.length / counts.get(term));
    }
    part.lexicalScore = lex;
  }

  // Only reward factual density when the window has lexical grounding OR sits immediately
  // adjacent to a contextually anchored window (bridging pronoun / follow-up answer sentences).
  for (let i = 0; i < chunks.length; i++) {
    const part = chunks[i];
    const hasAnchor = part.lexicalScore > 0;
    const nearStrongAnchor = (i > 0 && chunks[i - 1].lexicalScore >= 3.0)
      || (i + 1 < chunks.length && chunks[i + 1].lexicalScore >= 3.0);
    const factBoost = hasAnchor ? part.factDensity : (nearStrongAnchor ? part.factDensity * 0.75 : 0);
    part.score = part.lexicalScore + factBoost;
  }

  const spans = [{ start: 0, end: leadEnd }];
  for (const part of [...chunks].sort((a, b) => b.score - a.score || a.start - b.start)) {
    if (spans.some(s => s.start < part.end && part.start < s.end)) continue;
    spans.push({ start: part.start, end: part.end });
    if (spans.length > limit) break;
  }

  const selected = spans.sort((a, b) => a.start - b.start);
  let output = '';
  let cursor = 0;
  for (const { start, end } of selected) {
    output += (start > cursor ? PASSAGE_GAP : '') + text.slice(start, end);
    cursor = end;
  }
  if (cursor < text.length) output += PASSAGE_GAP;

  const omittedSections = body ? extractOmittedSections(text, selected) : [];
  return { text: output, truncated: true, omittedSections };
}
