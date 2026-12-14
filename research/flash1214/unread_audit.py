"""Score unseen-document recommendations on already closed development traces."""
from argparse import ArgumentParser
import json
import subprocess

from replication import BATCHES,ROOT,OUT,EVAL,read,save,need,scoped_evidence,upstream,evidence_path,digest
from audit import lines
from study import check_design


def analyze(node):
    plan=check_design()
    reports={}
    for name,folder,ids in (
            ("pilot",OUT,plan["cohorts"]["pilot"]),
            ("transfer1",OUT/"stages/transfer1",plan["cohorts"]["tuning"][:12]),
            ("dev1",BATCHES/"dev1",read(BATCHES.parent/"study.json")["cohorts"]["dev1"])):
        need((folder/"runs/complete.json").is_file() and (folder/("analysis.json" if name=="pilot" else "scored.json")).is_file(),
             "Not completed and reviewed")
        def task(q):
            start,*events=lines(folder/"runs/traces"/(q+"-C-1.jsonl"))
            need(start["trial"]["queryId"]==q,"Unexpected scope")
            history=[]
            for e in events:
                if e["type"]=="recovery_start":
                    break
                if e["type"]=="usage":
                    history.append([])
                if e["type"]=="tool" and not e.get("source"):
                    history[-1].append({k:e.get(k) for k in ("arguments","tool","documents","error")})
            return [start["question"],history]
        src=r"""
        import {readFileSync} from 'node:fs';
        import {leanDetector} from './src/lean-retrieval.js';
        const inputs=JSON.parse(readFileSync(0,'utf8'));
        const output=[];
        for(const [question,batches] of inputs){
          const d=leanDetector(question,'reading');
          const seen=new Set(),opened=new Set(),chosen=new Set();
          const selected=[],naive=[],pool=[];
          for(const batch of batches){
            for (const e of batch){
              d.record(e);
              if(!e.error)for(const doc of e.documents??[]){
                (e.tool==='search'?seen:opened).add(doc.id);
              }
            }
            const r=await d.flush({});
            if(r?.reminder){
              const leads=r.candidate.unopened;
              const available=[...seen].filter(id=>!opened.has(id));
              if(leads.some(id=>!available.includes(id)))throw new Error('Unseen/previously opened lead');
              selected.push(...leads);
              pool.push(...available);
              for(const id of available.filter(id=>!chosen.has(id)).slice(0,leads.length)){
                chosen.add(id);
                naive.push(id);
              }
            }
          }
          output.push({selected,naive,pool});
        }
        process.stdout.write(JSON.stringify(output));
        """
        data=json.loads(subprocess.check_output([node,"--input-type=module","-e",src],cwd=ROOT,
                         input=json.dumps([task(q) for q in ids]).encode()))
        need(len(data)==len(ids) and all(len(r["naive"])==len(r["selected"]) for r in data),"Coverage")
        # Neither the local retrieval nor recommendations are generated with these labels.
        labels=scoped_evidence(evidence_path(upstream(),read(EVAL/"split.json")),ids)
        reports[name]={"n":len(ids),"tasksWithSuggestions":sum(bool(r["selected"]) for r in data),
            "suggestionsPerPolicy":sum(len(r["selected"]) for r in data),
            "tasksWithRelevantUnopenedSource":{k:sum(bool(set(r[k])&labels[q]) for q,r in zip(ids,data))
                                               for k in ("pool","naive","selected")}}
    return {"developmentOnly":True,"modelRequests":0,
            "comparison":"Fixed first-pass trajectories. Count tasks with a qrel in the unread pool at a notice, "
            "among the first available unread sources, and among an equally sized ranked list. No answer rescoring.",
            "sha256":{f:digest(ROOT/f) for f in ("src/unread.js","src/lean-retrieval.js","src/secondary-search.js")},
            "cohorts":reports}


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("--node",required=True)
    p.add_argument("--save",action="store_true")
    a=p.parse_args()
    result=analyze(a.node)
    if a.save:
        save(BATCHES.parent/"unread-development.json",result)
    print(result["cohorts"])
