// Offline retrieval screen. Search receives only the question and earlier search terms.
// Measure overlap against the frozen annotations only after the entire screen completes.
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { retrievalBridge, verifyRetrieval } from '../../../evaluation/run.mjs';
import { parseEvidence } from '../../../evaluation/metrics.mjs';
import { unresolvedDraft } from '../../../src/recovery.js';
const read = path => readFile(new URL(path, import.meta.url), 'utf8');
const config = JSON.parse(await read('../../../evaluation/config.json'));
const retrieval = retrievalBridge(config.retrieval.baseUrl);
await verifyRetrieval(retrieval, config);
const protocol = JSON.parse(await read('balanced/protocol.json'));
const stop = new Set(('a about above after all an and any are as at be been before being between both but by can certain ' +
  'did do does during each for from had has have he her here him his how i in into is it its more of on or same she ' +
  'that the their them there these they this those to was were what when where which who whose with would you').split(' '));
const terms = text => (text.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []).filter(t => !stop.has(t));

export function queries(question, prior) {
  const attempted = new Set(prior.flatMap(terms));
  const keys = new Set(prior.map(q => terms(q).join(' ')));
  const parts = question.split(/[.!?;:\n]|,\s+|\s+(?:and|who|which|where|that)\s+/iu)
    .map(terms).filter(words => words.length >= 3);
  const choices = [];
  for (const clause of parts) {
    const score = clause.reduce((value, term) => value + Number(!attempted.has(term)) * 2 +
      Number(/\d/u.test(term)) + Number(term.length > 6), 0) / Math.sqrt(clause.length);
    choices.push({ clause, score });
  }
  const distinct = [...new Set(terms(question))];
  const list = [distinct.slice(0, 55), ...choices.sort((a, b) => b.score - a.score).map(c => c.clause.slice(0, 16))];
  const selected = [];
  for (const item of list) {
    const query = item.join(' ');
    if (!query || keys.has(query)) continue;
    selected.push(query);
    keys.add(query);
    if (selected.length === 4) break;
  }
  return selected;
}

const saved = [];
for (const qid of protocol.cohorts.development) {
  const result = JSON.parse(await read('balanced/runs/repeat-1/C/' + qid + '.json'));
  const events = (await read('balanced/runs/traces/' + qid + '-C-1.jsonl')).trim().split('\n').map(s => JSON.parse(s));
  const past = events.filter(e => e.type === 'tool' && !e.error && e.tool === 'search');
  const seen = new Set(past.flatMap(e => e.result.map(h => h.docid)));
  const extra = [];
  for (const query of queries(events[0].question, past.map(e => e.arguments.query))) {
    extra.push((await retrieval.search(query)).map(hit => hit.docid));
  }
  saved.push({ qid, seen, extra, unresolved: unresolvedDraft(result.result[0].output) });
}

const labels = await read('../upstream/topics-qrels/qrel_evidence.txt');
if (createHash('sha1').update('blob ' + Buffer.byteLength(labels) + '\0' + labels).digest('hex') !== protocol.sourceGitBlob) {
  throw new Error('Unexpected qrels');
}
const evidence = parseEvidence(labels);
function summarize(rows) {
  const metrics = { questions: rows.length, queries: 0, noPriorEvidence: 0, firstEvidence: 0,
    extraEvidence: 0, fullQuestionGain: 0, clauseGain: 0 };
  for (const { qid, seen, extra } of rows) {
    const relevant = id => evidence.get(qid).has(id);
    const newMatch = id => relevant(id) && !seen.has(id);
    const some = [...seen].some(relevant);
    const gain = extra.flat().some(newMatch);
    metrics.queries += extra.length;
    metrics.noPriorEvidence += Number(!some);
    metrics.firstEvidence += Number(!some && gain);
    metrics.extraEvidence += Number(gain);
    metrics.fullQuestionGain += Number(extra[0]?.some(newMatch) ?? false);
    metrics.clauseGain += Number(extra.slice(1).flat().some(newMatch));
  }
  return metrics;
}
console.log(JSON.stringify({ reference: 'balanced', all: summarize(saved),
  unresolved: summarize(saved.filter(row => row.unresolved)) }, null, 2));
