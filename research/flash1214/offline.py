"""Equal-search-budget coverage experiment on held-out public query traces. No LLM access."""
import argparse
from hashlib import sha256
import json
import re
from statistics import fmean
import subprocess
from types import SimpleNamespace

from study import BENCH, EVAL, OUT, ROOT, STUDY, check_design, digest, need, read, save, upstream
from prepare import evidence_path
from retriever import load_bm25_searcher


def archived_queries(path, expected, ids):
    # The original encrypted output and answers are not needed. Only decode JSON
    # on selected rows and read search arguments, never the output field.
    found, observed = {}, set()
    identity = sha256()
    with path.open("rb") as source:
        for line in source:
            identity.update(line)
            q = re.match(rb'\s*\{\s*"query_id"\s*:\s*"(\d+)"',line)[1].decode()
            need(q not in observed, "Duplicate archive ID")
            observed.add(q)
            if q not in ids:
                continue
            record = json.loads(line)
            need(record["query_id"] == q, "Archive ID changed")
            seq = [json.loads(e["arguments"])["query"] for e in record["result"]
                   if e.get("type")=="tool_call" and e.get("tool_name")=="search"]
            need(all(isinstance(v,str) and v.strip() for v in seq), "Broken query")
            found[q] = seq
    need(identity.hexdigest()==expected and len(observed)==830 and set(found)==set(ids), "Archive pin or coverage")
    return found


def design(rows, rule, node):
    prefix = rule["prefixSearches"]
    head = [row[:prefix] for row in rows]
    # The plugin only receives the first five searches. Interactions between
    # successive queries in the archived arm are intentionally retained.
    code = """
    import { splitQueries } from './src/secondary-search.js';
    import { readFileSync } from 'node:fs';
    const histories = JSON.parse(readFileSync(0,'utf8'));
    const generated = histories.map(queries=>splitQueries(queries.map(query=>({
      type:'tool', tool:'search', arguments:{query}
    }))));
    process.stdout.write(JSON.stringify(generated));
    """
    probes = json.loads(subprocess.check_output([node,"--input-type=module","-e",code],cwd=ROOT,
                                               input=json.dumps(head).encode()))
    need(len(probes)==len(rows), "Probe count")
    for seq, initial, proposed in zip(rows,head,probes):
        tail = seq[prefix:]
        k = min(rule["maxExtraSearches"],len(tail),len(proposed))
        yield initial, tail[:k], proposed[:k]


def coverage(records):
    n = len(records)
    a, b = [sum(r[key] > r["prefixHits"] for r in records) for key in ("recordedHits","splitHits")]
    return {"questions":n,"withExtraSearches":sum(r["extra"]>0 for r in records),
            "prefixSearches":sum(r["prefix"] for r in records),
            "extraSearchesPerArm":sum(r["extra"] for r in records),
            "macroRecall":{k:fmean(r[k+"Hits"]/r["evidenceCount"] for r in records) for k in ("prefix","recorded","split")},
            "anyHit":{k:sum(r[k+"Hits"]>0 for r in records) for k in ("prefix","recorded","split")},
            "addedAtLeastOne":{"recorded":a,"split":b},
            "splitHigher":sum(r["splitHits"]>r["recordedHits"] for r in records),
            "recordedHigher":sum(r["splitHits"]<r["recordedHits"] for r in records)}


def main(node):
    study = check_design(True)
    plan = read(OUT/"plan.json")
    for name in ("src/secondary-search.js","evaluation/retriever.py"):
        need(digest(ROOT/name)==plan["sourceHashes"][name],"Retrieval policy changed")
    ids, rule = study["cohorts"]["retrieval"], study["retrieval"]
    experiments = {}
    for model, expected in rule["sha256"].items():
        seq = archived_queries(OUT/"public-archives"/(model+".jsonl"),expected,ids)
        experiments[model] = dict(zip(ids,design([seq[q] for q in ids],rule,node)))
        need(list(experiments[model])==ids,"Incomplete design")
    config = plan["config"]
    index = (BENCH/"huggingface/hub/datasets--Tevatron--browsecomp-plus-indexes/snapshots"
             / config["upstream"]["indexRevision"] / "bm25")
    repo = upstream()
    search = load_bm25_searcher(repo)(SimpleNamespace(index_path=str(index)))
    params = config["retrieval"]
    search.searcher.set_bm25(params["k1"],params["b"])
    queries = dict.fromkeys(q for ex in experiments.values() for triple in ex.values() for seq in triple for q in seq)
    for i, q in enumerate(queries):
        queries[q] = [hit["docid"] for hit in search.search(q,params["k"])]
        if (i+1)%500==0:
            print("Replayed", i+1, "of", len(queries), "unique BM25 queries", flush=True)
    # The held-out relevance labels enter scoring only after every retrieval.
    evidence = {q:set() for q in ids}
    for line in evidence_path(repo,read(EVAL/"split.json")).read_text().splitlines():
        q, _, doc, rel = line.split()
        if q in evidence and float(rel)>0:
            evidence[q].add(doc)
    hitset = lambda qs: {doc for query in qs for doc in queries[query]}
    results = {}
    for model, ex in experiments.items():
        pairs = {}
        for q,(initial,recorded,split) in ex.items():
            hits = hitset(initial)
            need(evidence[q] and len(recorded)==len(split),"Missing evidence or unequal search budget")
            pairs[q] = {"prefix":len(initial), "extra":len(recorded), "evidenceCount":len(evidence[q]),
                        "prefixHits":len(hits & evidence[q]),
                        "recordedHits":len((hits|hitset(recorded)) & evidence[q]),
                        "splitHits":len((hits|hitset(split)) & evidence[q])}
        results[model] = {"summary":coverage(list(pairs.values())), "questions":pairs}
        print(model, results[model]["summary"])
    save(OUT/"retrieval.json", {"studySha256":digest(STUDY),"modelRequests":0,"uniqueSearches":len(queries),
                               "queryResultsSha256":sha256(json.dumps(queries,sort_keys=True).encode()).hexdigest(),
                               "sources":results})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", default="node")
    main(parser.parse_args().node)
