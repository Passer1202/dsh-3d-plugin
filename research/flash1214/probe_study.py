"""Evaluate the new query policy at equal search budgets on development traces."""
import argparse
import subprocess
from study import check_design,INPUT,upstream,read,OUT,BENCH,EVAL,save,digest,need,ROOT,scoped_evidence
from offline import archived_queries
from prepare import evidence_path
from retriever import load_bm25_searcher
from types import SimpleNamespace
import json
from statistics import fmean
D=OUT/"retrieval-dev"
study=check_design()
ids=study["cohorts"]["retrieval"]
rule=study["retrieval"]


def datasets():
    for m,h in rule["sha256"].items():
        histories=archived_queries(OUT/"public-archives"/(m+".jsonl"),h,ids)
        need(digest(D/"questions.jsonl")==read(D/"provenance.json")["questionSha256"],"Offline input drift")
        rows=INPUT["read_questions"](D/"questions.jsonl")
        yield m,[(q,rows[q]["query"],histories[q][:5],histories[q][5:]) for q in ids]
    for name,base in [("t1",OUT/"stages/transfer1/runs"),("pilot",OUT/"runs"),("old",BENCH/"iteration-v13/balanced/runs"),("luna",BENCH/"iteration-v10/development")]:
        data=[]
        need((base/"complete.json").exists(),"Only closed cohorts")
        for path in sorted((base/"traces").glob("*-C-1.jsonl")):
            q=path.name.split("-")[0]
            need(q in set(study["excludedQuestionIds"]+study["cohorts"]["pilot"]+study["cohorts"]["tuning"][:12]),"Prohibited cohort")
            tr=[json.loads(l) for l in path.read_bytes().splitlines()]
            end=next((i for i,e in enumerate(tr) if e["type"]=="recovery_start"),len(tr))
            qs=[e["arguments"]["query"] for e in tr[:end] if e["type"]=="tool" and not e.get("source") and e["tool"]=="search"]
            data.append((q,tr[0]["question"],qs,[]))
        yield name,data


def compare(node):
    cfg=read(OUT/"plan.json")["config"]
    index=BENCH/"huggingface/hub/datasets--Tevatron--browsecomp-plus-indexes/snapshots"/cfg["upstream"]["indexRevision"]/"bm25"
    bm=load_bm25_searcher(upstream())(SimpleNamespace(index_path=str(index)))
    bm.searcher.set_bm25(.9,.4)
    cache={}
    def docs(qs):
        for query in qs:
            if query not in cache:
                cache[query]={h["docid"] for h in bm.search(query,5)}
        return set().union(*(cache[q] for q in qs))
    js="""
    import {readFileSync} from 'node:fs';
    import {splitQueries} from './src/secondary-search.js';
    import {clueProbes} from './src/selective.js';
    const plans=JSON.parse(readFileSync(0,'utf8')).map(([question,queries])=>{
      const events=queries.map(query=>({type:'tool',tool:'search',arguments:{query},result:[]}));
      return {split:splitQueries(events),selective:clueProbes(question,events)};
    });
    process.stdout.write(JSON.stringify(plans));
    """
    measurements={}
    for name,rows in datasets():
        source=json.dumps([(question,hist) for _,question,hist,_ in rows]).encode()
        proposals=json.loads(subprocess.check_output([node,'--input-type=module','-e',js],input=source,cwd=ROOT))
        need(len(proposals)==len(rows),"Missing query plan")
        comparisons=[]
        for (q,_,history,tail),arms in zip(rows,proposals):
            if name in ("gpt5","o3"):
                arms["recorded"]=tail
            k=min(24,*(len(v) for v in arms.values()))
            first=docs(history)
            comparisons.append((q,k,first,{a:docs(seq[:k])-first for a,seq in arms.items()}))
        measurements[name]=comparisons
        print(name,"done",len(cache),flush=True)
    # Only score the already-issued queries, never feed labels to the policy.
    scope={q for rows in measurements.values() for q,*_ in rows}
    evidence=scoped_evidence(evidence_path(upstream(),read(EVAL/"split.json")),scope)
    result={}
    for name,rows in measurements.items():
        initial=sum(bool(docs&evidence[q]) for q,k,docs,_ in rows)
        scores={}
        for a in rows[0][3]:
            gains=[len(extra[a]&evidence[q])/len(evidence[q]) for q,k,first,extra in rows]
            scores[a]={"firstHit":sum(bool(extra[a]&evidence[q]) and not (first&evidence[q]) for q,k,first,extra in rows),
                       "anyNewHit":sum(x>0 for x in gains),"meanRecallGain":round(fmean(gains),6)}
        result[name]={"n":len(rows),"atLeastOneBefore":initial,"extraSearchesEach":sum(k for _,k,_,_ in rows),
                      "equalBudget":scores}
        print(name,result[name])
    return {"developmentOnly":True,"remoteRequests":0,"topK":5,"uniqueLocalQueries":len(cache),
            "design":"Exploratory comparison with up to 24 extra searches. Separate from the registered 5-search study.",
            "overlap":"GPT-5 and o3 use the same 100 IDs. Older Luna and Flash development tasks overlap.",
            "sha256":{f:digest(ROOT/f) for f in ("src/selective.js","src/secondary-search.js","evaluation/retriever.py")},
            "sources":result}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node",required=True)
    parser.add_argument("--save",action="store_true")
    args=parser.parse_args()
    results=compare(args.node)
    if args.save:
        save(D/"paired-coverage.json",results)
