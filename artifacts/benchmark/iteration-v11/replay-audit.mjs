// Reconstruct the inputs at the recorded draft boundary. No model calls or retrieval.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { resolve } from 'node:path';

const base = new URL('../iteration-v10/', import.meta.url);
const benchmark = new URL('../', import.meta.url);
const load = file => JSON.parse(readFileSync(new URL(file, base), 'utf8'));
const hash = value => createHash('sha256').update(value).digest('hex');
const checked = ({path, sha256}) => {
  const raw = readFileSync(new URL(path, base));
  assert.equal(hash(raw), sha256, path);
  return raw.toString('utf8');
};
const receipts = load('sampling-receipts.json');
const manifest = JSON.parse(checked(receipts.plan.manifest));
const frozenCandidate = new URL('frozen-src/src/audit-passages.js', import.meta.url);
const localCandidate = new URL('../../../src/audit-passages.js', import.meta.url);
const selector = process.argv[2] ? pathToFileURL(resolve(process.argv[2])) : existsSync(frozenCandidate) ? frozenCandidate : localCandidate;
const selectorHash = hash(readFileSync(selector));
if (!process.argv[2]) assert.equal(selectorHash, '57a1bf270ca63958dba7bbe2eac6c71118bd3b1344d4f34f7f1fdb830e491d29',
  'Pass an explicit selector path to evaluate a different candidate');
const { auditPassages } = await import(selector.href);
const oldRunner = checked({path: 'frozen-src/src/runner.js', sha256: manifest.sourceHashes['src/runner.js']});
// The recorded v10 function is private and self-contained. Expose precisely its frozen source for this replay.
const begin = oldRunner.indexOf('function auditPassages(events, draft) {');
const end = oldRunner.indexOf('\nfunction trialStatus(', begin);
assert(begin >= 0 && end > begin);
const { auditPassages: frozenPassages } = await import('data:text/javascript,' + encodeURIComponent('export ' + oldRunner.slice(begin, end)));
const restored = [];

function toolPassages(events) {
  return events.flatMap(event => {
    if (event.type !== 'tool' || event.error) return [];
    return event.documents ?? (event.source === 'pivot' && Array.isArray(event.result)
      ? event.result.map(hit => ({id: hit.docid, text: hit.snippet})) : []);
  });
}

for (const trial of receipts.trials.filter(trial => trial.condition === 'C')) {
  const events = checked(trial.trace).trimEnd().split('\n').map(line => JSON.parse(line));
  const audits = events.filter(event => event.type === 'answer_audit');
  if (!audits.length) continue;
  assert.equal(audits.length, 1);
  const audit = audits[0];
  const auditIndex = events.indexOf(audit);
  const prior = events.slice(0, auditIndex);
  const boundary = prior.findLastIndex(event => event.type === 'usage' && event.role === 'agent');
  assert(boundary >= 0);
  const prefix = prior.slice(0, boundary + 1);
  const postDraft = prior.slice(boundary + 1);
  assert(postDraft.every(event => event.type === 'tool' && event.source === 'pivot' && /^audit-\d+$/.test(event.callId)));
  assert(!prefix.some(event => event.callId?.startsWith('audit-')));
  const draftStep = prefix.filter(event => event.type === 'usage' && event.role === 'agent').length;
  const session = JSON.parse(checked(trial.result)).session_log;
  let step = 0;
  const drafts = [];
  for (const event of session) {
    if (event.type === 'step/start') step++;
    if (event.type !== 'assistant/message' || step !== draftStep || event.data.interrupted) continue;
    const {content} = event.data.message;
    if (!content.some(block => block.type === 'tool-call')) {
      drafts.push(content.filter(block => block.type === 'text').map(block => block.text).join(''));
    }
  }
  assert.equal(drafts.length, 1);
  const [draft] = drafts;
  const { question } = prefix[0];
  const original = frozenPassages(prefix, draft);
  const candidate = auditPassages(prefix, draft, question);
  const documents = toolPassages(prefix);
  assert(!audit.source || original.some(doc => doc.id === audit.source));
  const cited = new Set(draft.match(/[\p{L}\p{N}-]+/gu) ?? []);
  for (const passages of [original, candidate]) {
    assert(passages.length <= 7 && passages.length === new Set(passages.map(doc => doc.id)).size);
    for (const passage of passages) {
      assert(documents.some(doc => doc.id === passage.id));
      assert(passage.text.length <= (cited.has(passage.id) ? 4000 : 1000));
    }
  }
  restored.push({qid: trial.queryId, audit, original, candidate, documents, postDraft: postDraft.length});
}
assert.equal(restored.length, 16);

// Only after both policies have selected their inputs do we consult the historical outcomes and diagnostic anchors.
const correct = load('analysis.json').comparisons.v10All.accuracy.correctAnswerSteps.v10C;
const evidenceFile = readFileSync(new URL('upstream/topics-qrels/qrel_evidence.txt', benchmark));
assert.equal(createHash('sha1').update(`blob ${evidenceFile.length}\0`).update(evidenceFile).digest('hex'),
  manifest.split.source_git_blob);
const evidence = new Map();
for (const line of evidenceFile.toString('utf8').trim().split(/\r?\n/u)) {
  const [qid, , docid, relevance] = line.trim().split(/\s+/u);
  if (Number(relevance) <= 0) continue;
  if (!evidence.has(qid)) evidence.set(qid, new Set());
  evidence.get(qid).add(docid);
}
const anchors = load('visible-evidence-pilot/evidence.json');
anchors.push({question: '497', fact: 'Shafeer Sait 与 Pachakuthira 出现在同一句中', alternatives: [
  {id: '68061', phrase: 'Shafeer Sait, who has directed many hit films including Pachakuthira'},
]});
const normalized = text => text.toLowerCase().replace(/\s+/gu, ' ');
function covers(passages, anchor) {
  return anchor.alternatives.some(({id, phrase}) => passages.some(doc => doc.id === id
    && normalized(doc.text).includes(normalized(phrase))));
}
const rows = restored.map(({qid, audit, original, candidate, documents, postDraft}) => {
  const available = anchors.filter(anchor => anchor.question === qid && covers(documents, anchor));
  const correctItem = Object.hasOwn(correct, qid);
  const matched = passages => [...new Set(passages.map(doc => doc.id).filter(id => evidence.get(qid).has(id)))];
  return {qid, correctItem, historicalVerdict: audit.status, excludedFollowUpSearches: postDraft,
    originalIds: original.map(doc => doc.id), candidateIds: candidate.map(doc => doc.id),
    historicalSource: audit.source ?? null,
    sourceRetained: audit.source ? candidate.some(doc => doc.id === audit.source) : null,
    sameInput: JSON.stringify(original) === JSON.stringify(candidate),
    affectedAnchors: available.filter(a => covers(original, a) !== covers(candidate, a)).map(a => ({
      fact: a.fact, added: covers(candidate, a),
    })),
    anchors: {available: available.length, original: available.filter(a => covers(original, a)).length,
      candidate: available.filter(a => covers(candidate, a)).length},
    officialRelevantDocuments: {available: matched(documents), original: matched(original), candidate: matched(candidate)},
    chars: {original: original.reduce((n, doc) => n + doc.text.length, 0),
      candidate: candidate.reduce((n, doc) => n + doc.text.length, 0)},
  };
});
const tokenizerConfig = manifest.config.retrieval;
const tokenizerPath = new URL(`huggingface/hub/models--${tokenizerConfig.tokenizer.replace('/', '--')}/snapshots/${tokenizerConfig.tokenizerRevision}/tokenizer.json`, benchmark);
const serialized = restored.flatMap(({original, candidate}) => [JSON.stringify(original), JSON.stringify(candidate)]);
const counts = JSON.parse(execFileSync(fileURLToPath(new URL('venv/bin/python', benchmark)), [
  '-c', 'import json, sys\nfrom tokenizers import Tokenizer\nt = Tokenizer.from_file(sys.argv[1])\nprint(json.dumps([len(x.ids) for x in t.encode_batch(json.load(sys.stdin), add_special_tokens=False)]))',
  fileURLToPath(tokenizerPath),
], {input: JSON.stringify(serialized), encoding: 'utf8'}));
assert.equal(counts.length, rows.length * 2);
rows.forEach((row, i) => {row.passageJsonTokens = {original: counts[2 * i], candidate: counts[2 * i + 1]};});
const annualReport = restored.find(row => row.qid === '761').documents.filter(doc => doc.id === '12217');
console.log(JSON.stringify({selectorHash, frozenRunnerHash: manifest.sourceHashes['src/runner.js'], tokenizer: tokenizerConfig.tokenizer,
  historicalTrials: receipts.trials.filter(trial => trial.condition === 'C').length,
  annualReport761: {longestSeenCharacters: Math.max(...annualReport.map(doc => doc.text.length)),
    sawMetricPhrase: annualReport.some(doc => normalized(doc.text).includes('non-gaap operating expenses'))},
  rows}, null, 2));
