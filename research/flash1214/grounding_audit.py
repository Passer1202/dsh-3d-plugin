"""Development-only first-pass document selection. Run BM25 before joining labels."""
from argparse import ArgumentParser
import json
import subprocess
from replication import BATCHES, ROOT, EVAL, read, save, need, scoped_evidence, upstream, evidence_path, digest
from audit import lines

JS="""
import { readFileSync } from 'node:fs';
import { retrievalBridge, verifyRetrieval } from './evaluation/run.mjs';
import { inspectSources } from './src/grounding.js';
import { rankSources } from './src/secondary-search.js';
const {config,samples}=JSON.parse(readFileSync(0,'utf8'));
if(config.retrieval.baseUrl!=='http://127.0.0.1:8765')throw new Error('Local retrieval only');
const retrieval=retrievalBridge(config.retrieval.baseUrl);
await verifyRetrieval(retrieval,config);
const output=[];
for (const {question,events} of samples) {
  const opened=new Set(events.filter(e=>e.tool==='get_document').map(e=>e.result.docid));
  const batches=events.filter(e=>e.tool==='search').map(e=>({query:e.arguments.query,hits:e.result}));
  const ranked=rankSources(question,[],batches).filter(r=>!opened.has(r.hit.docid));
  const prior=ranked.map(r=>r.hit.docid);
  const extra=[];
  const {excerpts}=await inspectSources({question,events,retrieval,emit:e=>extra.push(e)});
  const queue=extra.filter(e=>e.tool==='get_document' && e.result).map(e=>e.result.docid);
  const shown=excerpts.map(e=>e[0]);
  if (shown.length!==queue.length || new Set(shown).size!==shown.length ||
      shown.some(id=>!queue.includes(id)) || queue.some(id=>opened.has(id) ||
      !prior.includes(id))) throw new Error('Provenance');
  output.push({prior,opened:[...opened],snippetSix:prior.slice(0,6),passageSix:shown.slice(0,6),
    wide:prior.slice(0,queue.length),queue,shown,
    searches:extra.filter(e=>e.tool==='search').length});
  if(output.length%8===0)console.error('Offline examples inspected:',output.length);
}
process.stdout.write(JSON.stringify(output));
"""


def analyze(node):
    ids, samples = [], []
    for stage in ("dev1","dev2"):
        base = BATCHES/stage
        need(read(base/"scored.json")["closed"] and read(base/"closure.json")["complete"],"Not reviewed")
        plan=read(base/"plan.json")
        for q in read(BATCHES.parent/"study.json")["cohorts"][stage]:
            start,*events=lines(base/"runs/traces"/(q+"-C-1.jsonl"))
            need(q==start["trial"]["queryId"] and q not in ids,"Mismatched task")
            first=[]
            for e in events:
                if e["type"]=="recovery_start":
                    break
                if e["type"]=="tool" and not e["error"] and not e.get("source") and e["result"]:
                    first.append({k:e[k] for k in ("type","tool","arguments","result")})
            samples.append({"question":start["question"],"events":first})
            ids.append(q)
    payload=json.dumps({"config":{k:plan["config"][k] for k in ("upstream","retrieval")},"samples":samples}).encode()
    log=json.loads(subprocess.check_output([node,"--input-type=module","-e",JS],cwd=ROOT,input=payload))
    need(len(log)==len(ids)==32,"Wrong sample")
    labels=scoped_evidence(evidence_path(upstream(),read(EVAL/"split.json")),ids)
    counts=[]
    for q,row in zip(ids,log):
        counts.append({k:bool(set(row[k])&labels[q]) for k in ("opened","prior","snippetSix","passageSix","wide","queue","shown")})
    def summary(rows):
        return {"n":len(rows),**{k:sum(r[k] for r in rows) for k in counts[0]}}
    config={"scope":"Development only, closed first-pass histories of dev1 + dev2. No new model calls. "
           "Run on every task whether or not the model would ask for recovery. Count questions with a labeled source. "
           "SnippetSix and passageSix restrict each ranking to its first six IDs. Wide selects one previously unopened "
           "ID per local read by snippet rank. Queue prioritizes the first result per query. Shown verifies that each "
           "successfully read source contributes text. A labeled document does not guarantee the answer is in the excerpt. "
           "No estimate of answer quality or causal effect.",
           "nSearch":sum(r["searches"] for r in log),"nRead":sum(len(r["queue"]) for r in log),
           "nShown":sum(len(r["shown"]) for r in log),"all":summary(counts),
           "noInitialEvidenceRead":summary([r for r in counts if not r["opened"]]),
           "sha256":{f:digest(ROOT/f) for f in ("src/grounding.js","src/secondary-search.js")}}
    return config


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("--node",required=True)
    p.add_argument("--save",action="store_true")
    a=p.parse_args()
    result=analyze(a.node)
    print(result)
    if a.save:
        save(BATCHES.parent/"grounding-development.json",result)
