// Evaluate a frozen ranking over saved local snippets. Never exposes qrels to the plugin.
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { splitQueries, rankSources } from '../../../src/secondary-search.js';
import { parseEvidence } from '../../../evaluation/metrics.mjs';
import { unresolvedDraft } from '../../../src/recovery.js';
const read = path => readFile(new URL(path, import.meta.url), 'utf8');
const path = '../iteration-v13/balanced/';
const protocol = JSON.parse(await read(path + 'protocol.json'));
const runs = [];
for (const qid of protocol.cohorts.development) {
  const events = (await read(path+'runs/traces/'+qid+'-C-1.jsonl')).trim().split('\n').map(s=>JSON.parse(s));
  const answer = JSON.parse(await read(path+'runs/repeat-1/C/'+qid+'.json')).result[0].output;
  const risk = unresolvedDraft(answer) || events.some(e=>e.type==='reminder');
  const batches = [];
  for (const query of splitQueries(events)) {
    const key = createHash('sha256').update(query).digest('hex');
    const cached = JSON.parse(await read('private-cache/'+key+'.json'));
    if (cached.query !== query || cached.index !== protocol.indexRevision) throw new Error('Unrelated result');
    batches.push({query, hits:cached.docs});
  }
  const ranked = rankSources(events[0].question, events, batches);
  runs.push({qid, risk, ranked, queries:batches.length});
}
const text = await read('../upstream/topics-qrels/qrel_evidence.txt');
if (createHash('sha1').update('blob '+Buffer.byteLength(text)+'\0'+text).digest('hex')!==protocol.sourceGitBlob)
  throw new Error('Evidence changed');
const labels = parseEvidence(text);
const data = {};
for (const {qid,risk,ranked,queries} of runs) {
  const matches = ranked.flatMap(({hit},i)=>labels.get(qid).has(hit.docid) ? [i+1] : []);
  data[qid] = {risk,queries,uniqueNew:ranked.length, newRelevantPositions:matches};
}
console.log(JSON.stringify(data,null,2));
