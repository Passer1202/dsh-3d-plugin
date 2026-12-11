const DOCUMENT_LIMIT = 7;
const MATCH_WINDOW = 600;
const GAP = '\n[…]\n';
const COMMON = new Set(('a an and any are as at be been between by can could did do does first for from had has have '
  + 'he her his how i in into is it its last me my name of on or please provide specific that the their them '
  + 'there these they this those to was were what when where which who with would you').split(' '));

function features(text) {
  const words = text.normalize('NFKC').toLowerCase().match(/[\p{L}\p{M}\p{N}]+/gu) ?? [];
  const result = new Set();
  let previous = '';
  for (const word of words) {
    if (word.length < 2 || COMMON.has(word)) {
      previous = '';
      continue;
    }
    result.add(word);
    if (previous) result.add(previous + ' ' + word);
    previous = word;
  }
  return result;
}

function queryWeights(question, draft, documents) {
  const sentences = question.trim().split(/(?<=[.?!])\s+|\n+/u);
  const request = sentences.findLast(sentence => sentence.trimEnd().endsWith('?'))
    ?? sentences.find(sentence => /\b(?:identify|please|tell me|name the|need you to)\b/iu.test(sentence))
    ?? sentences[0];
  const weights = new Map();
  for (const [text, weight] of [[question, 1], [draft, 1], [request, 4]]) {
    for (const feature of features(text)) {
      const value = weight * (feature.includes(' ') ? 2 : 1);
      weights.set(feature, Math.max(value, weights.get(feature) ?? 0));
    }
  }
  const frequencies = new Map();
  for (const [, text] of documents) {
    for (const feature of features(text)) {
      if (weights.has(feature)) frequencies.set(feature, (frequencies.get(feature) ?? 0) + 1);
    }
  }
  for (const [feature, frequency] of frequencies) {
    const inverseFrequency = Math.log((documents.length + 1) / (frequency + 0.5));
    weights.set(feature, weights.get(feature) * inverseFrequency);
  }
  return weights;
}

function strongestWindow(text, weights) {
  let best = { start: 0, score: 0 };
  for (let start = 0; start < text.length; start += MATCH_WINDOW / 2) {
    let score = 0;
    for (const feature of features(text.slice(start, start + MATCH_WINDOW))) score += weights.get(feature) ?? 0;
    if (score > best.score) best = { start, score };
    if (start + MATCH_WINDOW >= text.length) break;
  }
  return best;
}

function excerptAround(text, start, budget) {
  if (start + MATCH_WINDOW <= budget || text.length <= budget) return text.slice(0, budget);
  const headLength = Math.min(Math.floor(budget / 3), budget - GAP.length - MATCH_WINDOW);
  if (headLength <= 0) return text.slice(start, start + budget);
  const width = budget - headLength - GAP.length;
  const from = Math.max(headLength, Math.min(start, text.length - width));
  if (from === headLength) return text.slice(0, budget);
  return text.slice(0, headLength) + GAP + text.slice(from, from + width);
}

// Retain cited sources and at least six original passages. The remaining slot can
// recover an earlier source when one passage matches the requested fact more closely.
export function auditPassages(events, draft, question = '') {
  const found = new Map();
  for (const event of events) {
    if (event.type !== 'tool' || event.error) continue;
    const documents = event.documents ?? (event.source === 'pivot' && Array.isArray(event.result)
      ? event.result.map(hit => ({ id: hit.docid, text: hit.snippet })) : []);
    for (const { id, text } of documents) {
      const previous = found.get(id);
      if (!id || !text || previous?.length >= text.length) continue;
      found.delete(id);
      found.set(id, text);
    }
  }
  const cited = new Set(draft.match(/[\p{L}\p{N}-]+/gu) ?? []);
  const ordered = [...found.entries()].reverse().sort(([left], [right]) => Number(cited.has(right)) - Number(cited.has(left)));
  const passages = ordered.slice(0, DOCUMENT_LIMIT).map(([id, text], index) => ({
    ref: `R${index + 1}`, id, text: text.slice(0, cited.has(id) ? 4_000 : 1_000),
  }));
  if (!question || ordered.length <= DOCUMENT_LIMIT || passages.every(passage => cited.has(passage.id))) return passages;

  const weights = queryWeights(question, draft, ordered);
  let replaceIndex;
  let lowestScore = Infinity;
  for (const [index, passage] of passages.entries()) {
    if (cited.has(passage.id)) continue;
    const { score } = strongestWindow(passage.text, weights);
    if (score <= lowestScore) { lowestScore = score; replaceIndex = index; }
  }
  const original = passages[replaceIndex];
  let bestScore = lowestScore;
  for (const [id, text] of ordered.slice(DOCUMENT_LIMIT)) {
    const { score, start } = strongestWindow(text, weights);
    if (score <= bestScore) continue;
    const excerpt = excerptAround(text, start, original.text.length);
    // An unusually short original passage also limits the replacement. Only
    // credit matches actually present in the text that will reach the checker.
    const visibleScore = strongestWindow(excerpt, weights).score;
    if (visibleScore > bestScore) {
      bestScore = visibleScore;
      passages[replaceIndex] = { ref: original.ref, id, text: excerpt };
    }
  }
  return passages;
}
