// Freeze the search policy against existing traces. Read judgments only after
// all new local searches and rankings have finished.
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { followupQueries, rankSources } from '../../../src/secondary-search.js';
import { declinedAnswer } from '../../../src/recovery.js';
import { retrievalBridge, verifyRetrieval } from '../../../evaluation/run.mjs';
import { parseEvidence } from '../../../evaluation/metrics.mjs';

const read = path => readFile(new URL(path,import.meta.url), 'utf8');
const config = JSON.parse(await read('../../../evaluation/config.json'));
const retrieval = retrievalBridge(config.retrieval.baseUrl);
await verifyRetrieval(retrieval, config);
const root = 'split-focus/';
const protocol = JSON.parse(await read(root + 'protocol.json'));
const run = [];
for (const qid of protocol.cohorts.development) {
  const trace = await read(root+'runs/traces/'+qid+'-C-1.jsonl');
  const events = trace.trim().split('\n').map(s=>JSON.parse(s));
  const prior = JSON.parse(await read(root+'runs/repeat-1/C/'+qid+'.json'));
  const probes = followupQueries(events);
  const batches = [];
  for (const query of probes) batches.push({query, hits:await retrieval.search(query)});
  const ranked = rankSources(events[0].question, events, batches);
  run.push({qid, declined:declinedAnswer(prior.result[0].output), ranked, queries:probes.length,
    traceSha256:createHash('sha256').update(trace).digest('hex')});
}
const text = await read('../upstream/topics-qrels/qrel_evidence.txt');
if (createHash('sha1').update('blob '+Buffer.byteLength(text)+'\0'+text).digest('hex') !== protocol.sourceGitBlob)
  throw new Error('Unrelated evidence');
const labels = parseEvidence(text);
const data = {};
for (const {qid,declined,ranked,queries,traceSha256} of run) {
  const matches = ranked.flatMap(({hit},i)=>labels.get(qid).has(hit.docid) ? [i+1] : []);
  data[qid] = {declined,queries,uniqueNew:ranked.length,newRelevantPositions:matches,traceSha256};
}
console.log(JSON.stringify(data,null,2));
