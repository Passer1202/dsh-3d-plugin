import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';

const v9 = new URL('../../iteration-v9/', import.meta.url);
const read = name => readFileSync(new URL(name, v9), 'utf8');
const json = name => JSON.parse(read(name));
const trace = name => read(name).trimEnd().split('\n').map(line => JSON.parse(line));

const scoring = json('development-scoring/analysis.json');
const manifestText = read('development/manifest.json');
const hash = contents => createHash('sha256').update(contents).digest('hex');
const manifest = JSON.parse(manifestText);
assert.equal(scoring.cohort, 'development');
assert.equal(scoring.accuracy.pairedQuestions, 12);
assert.deepEqual(scoring.accuracy.unresolvedQuestionIds, []);
assert.equal(scoring.runManifestSha256, hash(manifestText));
assert.equal(manifest.schedule.length, 24);
assert.equal(scoring.sourceHashes['src/runner.js'], hash(read('frozen-src/src/runner.js')));

const words = text => text.normalize('NFKC').toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [];
const stop = new Set(words(`a about after all also am an and any are as at be been being before between both but by can
  could did do does during each for from had has have he her here him his how i if in into is it its may me more most
  my name no not of on one or other our out over same she should so some than that the their them then there these they
  this those through time to under up us was we were what when where which who will with within would you your`));
const documentId = /\b\d{5,6}\b/gu;

function lexicalFeatures(text) {
  const terms = words(text.replace(documentId, ' '));
  const content = term => term.length > 1 && !stop.has(term);
  return new Set(terms.flatMap((term, index) => content(term)
    ? [term, ...(content(terms[index + 1] ?? '') ? [`${term} ${terms[index + 1]}`] : [])] : []));
}

function passagesByDocument(events, draft) {
  const documents = new Map();
  const cited = new Set(draft.match(/[\p{L}\p{N}-]+/gu) ?? []);
  for (const event of events) {
    if (event.type !== 'tool' || event.error) continue;
    const returned = event.documents ?? (event.source === 'pivot' && Array.isArray(event.result)
      ? event.result.map(hit => ({ id: hit.docid, text: hit.snippet })) : []);
    for (const { id, text } of returned) {
      if (!id || !text) continue;
      const document = documents.get(id) ?? { id, cited: cited.has(id), budget: cited.has(id) ? 4000 : 1000,
        variants: new Map() };
      if (!document.variants.has(text)) {
        document.variants.set(text, { text, callId: event.callId, line: event.line });
      }
      if (!document.longest || document.longest.text.length < text.length) {
        document.longest = document.variants.get(text);
        documents.delete(id);
        documents.set(id, document);
      }
    }
  }
  return [...documents.values()].reverse().sort((a, b) => Number(b.cited) - Number(a.cited));
}

function range(source, start, end) {
  return { callId: source.callId, line: source.line, start, end, text: source.text.slice(start, end) };
}

function chunks(source, from = 0) {
  const ranges = [];
  const text = source.text;
  for (let start = from; start < text.length;) {
    const tail = text.slice(start, start + 340);
    let length = tail.length;
    if (start + length < text.length) {
      const breaks = [...tail.matchAll(/(?:[.!?]\s|\n+)/gu)];
      const lastBreak = breaks.at(-1);
      if (lastBreak?.index >= 160) length = lastBreak.index + lastBreak[0].length;
      else if (tail.lastIndexOf(' ') >= 160) length = tail.lastIndexOf(' ') + 1;
    }
    ranges.push(range(source, start, start + length));
    start += length;
  }
  return ranges;
}

function rankFeatures(question, draft, documents) {
  const available = documents.map(document => new Set([...document.variants.values()]
    .flatMap(({ text }) => [...lexicalFeatures(text)])));
  const weights = new Map();
  for (const [input, multiplier] of [[draft, 0.35], [question, 1]]) {
    for (const term of lexicalFeatures(input)) {
      const documentFrequency = available.filter(features => features.has(term)).length;
      const specificity = Math.log(1 + (available.length + 1) / (documentFrequency + 1));
      weights.set(term, multiplier * specificity * (term.includes(' ') ? 2 : 1));
    }
  }
  return text => [...lexicalFeatures(text)].reduce((score, term) => score + (weights.get(term) ?? 0), 0);
}

function selectRanges(document, score) {
  const { longest, variants } = document;
  const budget = Math.min(document.budget, longest.text.length);
  if (longest.text.length <= budget && variants.size === 1) {
    return { ...document, ranges: [range(longest, 0, longest.text.length)], relevance: score(longest.text) };
  }
  const head = range(longest, 0, Math.floor(budget / 4));
  const candidates = [...variants.values()].flatMap(source => chunks(source, source === longest ? head.end : 0));
  const ranked = candidates.map(candidate => ({ candidate, relevance: score(candidate.text) }))
    .sort((a, b) => b.relevance - a.relevance);
  const ranges = [head];
  let remaining = budget - head.text.length;
  for (const { candidate } of ranked) {
    if (candidate.text.length + 2 > remaining) continue;
    const normalized = words(candidate.text).join(' ');
    if (!normalized || ranges.some(existing => {
      const prior = words(existing.text).join(' ');
      return prior.includes(normalized) || normalized.includes(prior);
    })) continue;
    ranges.push(candidate);
    remaining -= candidate.text.length + 2;
  }
  return { ...document, ranges, relevance: Math.max(0, score(head.text), ...ranked.map(item => item.relevance)) };
}

function selection(question, draft, events) {
  const documents = passagesByDocument(events, draft);
  const score = rankFeatures(question, draft, documents);
  const ranked = documents.map(document => selectRanges(document, score));
  const baseline = documents.slice(0, 7).map(document => ({ ...document,
    ranges: [range(document.longest, 0, Math.min(document.budget, document.longest.text.length))] }));
  const sameDocuments = ranked.slice(0, 7);
  const reranked = ranked.toSorted((a, b) => Number(b.cited) - Number(a.cited) || b.relevance - a.relevance)
    .slice(0, 7);
  for (const variant of [baseline, sameDocuments, reranked]) {
    assert.equal(variant.length, Math.min(documents.length, 7));
    for (const { ranges, budget, longest, variants } of variant) {
      assert(ranges.map(excerpt => excerpt.text).join('\n\n').length <= Math.min(budget, longest.text.length));
      for (const excerpt of ranges) {
        assert([...variants.values()].some(source => source.line === excerpt.line
          && source.callId === excerpt.callId && source.text.slice(excerpt.start, excerpt.end) === excerpt.text));
      }
    }
  }
  return { documents, baseline, sameDocuments, reranked };
}

function replay(trial) {
  const events = trace(`development/traces/${trial.id}.jsonl`).map((event, index) => ({ ...event, line: index + 1 }));
  const auditIndex = events.findIndex(event => event.type === 'answer_audit');
  if (auditIndex < 0) return null;
  assert.equal(trial.condition, 'C');
  assert.equal(events.filter(event => event.type === 'answer_audit').length, 1);
  const audit = events[auditIndex];
  const agentResponse = events.findLastIndex((event, index) => index < auditIndex && event.type === 'usage'
    && event.role === 'agent');
  assert(agentResponse > 0);
  const prefix = events.slice(0, agentResponse + 1);
  for (const event of events.slice(agentResponse + 1, auditIndex)) {
    assert.equal(event.type, 'tool');
    assert.equal(event.source, 'pivot');
    assert.match(event.callId, /^audit-\d+$/u);
  }
  assert(!prefix.some(event => event.callId?.startsWith('audit-')));

  const record = json(`development/repeat-1/C/${trial.queryId}.json`);
  assert.equal(record.trial_id, trial.id);
  const firstReview = events.find(event => event.type === 'draft_review')?.seq ?? Infinity;
  const messages = record.session_log.filter(event => event.seq < firstReview && event.type === 'assistant/message'
    && !event.data.interrupted && !event.data.message.content.some(block => block.type === 'tool-call'));
  assert.equal(messages.length, 1);
  const message = messages[0];
  const priorSteps = record.session_log.filter(event => event.seq < message.seq && event.type === 'step/start').length;
  assert.equal(priorSteps, prefix.filter(event => event.type === 'usage' && event.role === 'agent').length);
  const draft = message.data.message.content.filter(block => block.type === 'text').map(block => block.text).join('');

  // These are the tool results actually displayed through search/get_document, or through a retrieval notice.
  const notices = prefix.filter(event => event.type === 'reminder' || event.type === 'route_reset');
  for (const event of prefix.filter(event => event.source === 'pivot' && event.result?.length)) {
    for (const hit of event.result) {
      assert(event.callId.startsWith('route-')
        ? notices.some(notice => notice.type === 'route_reset' && notice.message.includes(JSON.stringify(hit)))
        : notices.some(notice => notice.type === 'reminder' && notice.message.includes(hit.docid)
          && notice.message.includes(hit.snippet)));
    }
  }
  const { question } = prefix[0];
  const variants = selection(question, draft, prefix);
  assert(!audit.source || variants.baseline.some(document => document.id === audit.source));
  return { questionId: trial.queryId, question, draft, step: priorSteps, historicalStatus: audit.status, ...variants };
}

function printable(documents) {
  return documents.map(({ id, cited, budget, ranges }, index) => ({ ref: `R${index + 1}`, id, cited, budget, ranges }));
}

function passageCharacters(documents) {
  return documents.reduce((sum, { ranges }) => sum + ranges.map(excerpt => excerpt.text).join('\n\n').length, 0);
}

const results = manifest.schedule.map(replay).filter(Boolean);
const [operation, questionId, value] = process.argv.slice(2);
if (operation === '--coverage') {
  // Evidence annotations are loaded only after all selectors have run.
  const annotations = JSON.parse(readFileSync(new URL('./evidence.json', import.meta.url), 'utf8'));
  const normalized = text => text.toLowerCase().replace(/\s+/gu, ' ');
  const rows = annotations.map(({ question, fact, alternatives }) => {
    const result = results.find(item => item.questionId === question);
    assert(result, `No recorded audit for annotated question ${question}`);
    function matches(documents, rangesOf) {
      return alternatives.flatMap(({ id, phrase }) => {
        const document = documents.find(entry => entry.id === id);
        if (!document) return [];
        return rangesOf(document).flatMap(({ text, line }) => normalized(text).includes(normalized(phrase)) ? [{ id, line }] : []);
      });
    }
    const visible = matches(result.documents, document => [...document.variants.values()]);
    assert(visible.length, `Annotation has no matching tool output: ${question} ${fact}`);
    const selected = variant => matches(result[variant], document => document.ranges);
    return { question, fact, visible, baseline: selected('baseline'), sameDocuments: selected('sameDocuments'),
      reranked: selected('reranked') };
  });
  const totals = {};
  for (const variant of ['baseline', 'sameDocuments', 'reranked']) {
    totals[variant] = { covered: rows.filter(row => row[variant].length).length,
      added: rows.filter(row => row[variant].length && !row.baseline.length).length,
      lost: rows.filter(row => !row[variant].length && row.baseline.length).length };
  }
  console.log(JSON.stringify({ total: rows.length, totals, rows }, null, 2));
} else if (['--show', '--source', '--find'].includes(operation)) {
  const item = results.find(result => result.questionId === questionId);
  assert(item, `No recorded audit for development question ${questionId}`);
  const { documents, baseline, sameDocuments, reranked, ...context } = item;
  if (operation === '--source') {
    const document = documents.find(entry => entry.id === value);
    assert(document, `No pre-audit output for document ${value}`);
    console.log(JSON.stringify([...document.variants.values()], null, 2));
  } else if (operation === '--find') {
    assert(value, 'Supply an exact case-insensitive phrase');
    const phrase = value.toLowerCase();
    const found = documents.flatMap(document => [...document.variants.values()].flatMap(source => {
      const offset = source.text.toLowerCase().indexOf(phrase);
      return offset < 0 ? [] : [{ id: document.id, offset,
        ...range(source, Math.max(offset - 120, 0), Math.min(offset + phrase.length + 130, source.text.length)) }];
    }));
    console.log(JSON.stringify(found, null, 2));
  } else {
    console.log(JSON.stringify({ ...context, baseline: printable(baseline), sameDocuments: printable(sameDocuments),
      reranked: printable(reranked) }, null, 2));
  }
} else {
  assert(!operation, 'Use --coverage, --show QUESTION, --source QUESTION DOCUMENT or --find QUESTION PHRASE');
  console.log(JSON.stringify(results.map(({ questionId, step, historicalStatus, documents, baseline, sameDocuments,
    reranked }) => ({ questionId, step, historicalStatus, visibleDocuments: documents.length,
    multipleVisibleVersions: documents.filter(document => document.variants.size > 1).length,
    nonPrefixVersions: documents.filter(document => [...document.variants.keys()]
      .some(text => !document.longest.text.startsWith(text))).length,
    baseline: baseline.map(document => document.id), sameDocuments: sameDocuments.map(document => document.id),
    reranked: reranked.map(document => document.id),
    passageCharacters: { baseline: passageCharacters(baseline), sameDocuments: passageCharacters(sameDocuments),
      reranked: passageCharacters(reranked) } })), null, 2));
}
