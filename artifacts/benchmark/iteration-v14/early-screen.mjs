// Explore a time-of-intervention change on existing, already used dev traces.
// No inference. The supplemental Luna traces only test the search mechanism.
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { followupQueries, rankSources, oldDocuments } from '../../../src/secondary-search.js';
import { retrievalBridge, verifyRetrieval } from '../../../evaluation/run.mjs';
import { parseEvidence } from '../../../evaluation/metrics.mjs';
const read = path => readFile(new URL(path, import.meta.url), 'utf8');
const config = JSON.parse(await read('../../../evaluation/config.json'));
const retrieval = retrievalBridge(config.retrieval.baseUrl);
await verifyRetrieval(retrieval, config);
const protocol = JSON.parse(await read('split-focus/protocol.json'));
const extra = JSON.parse(await read('../iteration-v10/protocol.json')).developmentSelection.newQuestionIds;
const outputs = [];
const cached = new Map();
for (const [kind, ids] of [['flash',protocol.cohorts.development],['luna',extra]]) {
  const flash = kind === 'flash';
  for (const qid of ids) {
    const history = await read(flash ? 'split-focus/runs/traces/'+qid+'-C-1.jsonl'
      : '../iteration-v10/development/traces/'+qid+'-A-1.jsonl');
    const [start,...events] = history.trim().split('\n').map(s=>JSON.parse(s));
    if (!flash) events.unshift({type:'recovery_start'});
    const index = events.findIndex(e=>e.type==='recovery_start');
    if (index < 0) continue;
    let searched = 0, opened = 0, decisions = 0;
    const observed = new Set();
    for (let i=index+1; i<events.length; i++) {
      const e = events[i];
      if (e.type === 'tool' && !e.source && !e.error) {
        if (e.tool === 'search') searched++;
        if (e.tool === 'get_document' && e.result?.text) opened++;
      }
      if (e.type !== 'usage' || e.role !== 'agent') continue;
      for (const n of [12,16]) {
        if (observed.has(n) || searched<n) continue;
        observed.add(n);
        const prefix = events.slice(0,i);
        const probes = followupQueries(prefix);
        const batches = [];
        for (const query of probes) {
          if (!cached.has(query)) cached.set(query,await retrieval.search(query));
          batches.push({query,hits:cached.get(query)});
        }
        const ranked = rankSources(start.question,prefix,batches);
        const remainingCny = flash ? events.slice(i).filter(e=>e.type==='usage').reduce((acc,u)=>
          acc+(u.inputTokens-.98*u.cachedInputTokens+4*u.outputTokens)/1e6,0) : null;
        outputs.push({kind, qid, n, searched, opened, decisions, queries:probes.length, ranked,
          seen:oldDocuments(prefix), remainingCny, traceSha256:createHash('sha256').update(history).digest('hex')});
      }
      decisions++;
    }
  }
}
const raw = await read('../upstream/topics-qrels/qrel_evidence.txt');
if (createHash('sha1').update('blob '+Buffer.byteLength(raw)+'\0'+raw).digest('hex')!==protocol.sourceGitBlob)
  throw new Error('Evidence changed');
const evidence = parseEvidence(raw);
const report = outputs.map(({ranked,seen,...row})=>{
  const labels = evidence.get(row.qid);
  return {...row,knownRelevant:[...seen].filter(d=>labels.has(d)).length, newDocuments:ranked.length,
    topScores:ranked.slice(0,3).map(r=>Number(r.score.toFixed(2))),
    newRelevantPositions:ranked.flatMap(({hit},i)=>labels.has(hit.docid) ? [i+1] : [])};
});
console.log(JSON.stringify(report,null,2));
