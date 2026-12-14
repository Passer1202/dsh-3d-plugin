"""Post-review statistics derived from private traces. No task or answer text in output."""
import argparse
from collections import Counter
from math import ceil, fsum
from statistics import median, fmean

from study import EVAL, digest, evidence_path, need, read, save, upstream
from evidence import PHASES, ROOT
from audit import lines, path_for, trace_for
from statistics_paired import arm, matched
from summarize import measurements

ARMS = {"A":"official","C":"candidate"}


def describe(rows):
    totals = {}
    for key in ARMS.values():
        subset = [r[key] for r in rows.values()]
        totals[key] = arm(subset)
        times = sorted(v["elapsedMs"]/1000 for v in subset)
        fees = sorted(v["cny"] for v in subset)
        rounds = sorted(v["requests"] for v in subset)
        p95 = ceil(.95*len(subset))-1
        totals[key].update({
            "secondsMedian":median(times),"secondsP95":times[p95],"feeMedian":median(fees),
            "feeP95":fees[p95],"meanSteps":fmean(rounds),"medianSteps":median(rounds),"stepsP95":rounds[p95],
            "reminderQuestions":sum(r["reminders"]>0 for r in subset),
            "readHitQuestions":sum(r["openedEvidence"]>0 for r in subset),
            "withoutHitsCorrect":sum(r["correct"] and not r["retrieved"] for r in subset),
            "withHitsWrong":sum(not r["correct"] and r["retrieved"]>0 for r in subset),
            "exhausted":sum(r["status"]=="budget_exhausted" for r in subset),
            "retryCny":round(fsum(r["retryCny"] for r in subset),8),
            "repeatSearches":sum(r["repeatSearches"] for r in subset),
            "zeroNovelSearches":sum(r["zeroNovelSearches"] for r in subset),
            "stepsOnCorrect":{q:r[key]["requests"] for q,r in rows.items() if r[key]["correct"]},
            "correctByRecovery":{str(stage):sum(r["correct"] and r["recovery"]==stage for r in subset)
                                 for stage in [0,1]}})
    comparison=matched(rows,"candidate")
    a=totals["official"]
    c=totals["candidate"]
    comparison["uncachedSavings"]=1-c["uncachedCny"]/a["uncachedCny"]
    comparison["bothWrong"]=sum(not r["candidate"]["correct"] and not r["official"]["correct"] for r in rows.values())
    comparison["bothCorrect"]=sum(r["candidate"]["correct"] and r["official"]["correct"] for r in rows.values())
    for first,offset in (("officialFirst",0),("candidateFirst",1)):
        sample=list(rows.values())[offset::2]
        comparison[first]={"pairs":len(sample),
            "correctDelta":sum(int(r["candidate"]["correct"])-r["official"]["correct"] for r in sample),
            "saving":1-fsum(r["candidate"]["cny"] for r in sample)/fsum(r["official"]["cny"] for r in sample)}
    return {"arms":totals,"comparison":comparison}


def trace_detail(record, events, grade, labels):
    d = measurements(record,events,grade["correct"],labels)
    need(d["requests"]==grade["requests"] and d["elapsedMs"]==grade["elapsedMs"]
         and round(d["cny"]+grade["retryCny"],8)==grade["cny"],"Wrong paid record")
    d.update(cny=grade["cny"],retryCny=grade["retryCny"])
    seen,opened,queries = set(),set(),set()
    first = None
    steps = repeated = stale = 0
    reasons=Counter()
    for e in events:
        if e["type"]=="usage":
            steps+=1
        if e["type"]=="detection" and e.get("reminder"):
            reasons[(e.get("candidate") or {}).get("reason","other")]+=1
        if e["type"]!="tool" or e.get("error"):
            continue
        if e["tool"]=="search":
            query = " ".join(e["arguments"]["query"].casefold().split())
            repeated+=int(query in queries)
            queries.add(query)
            results={doc["docid"] for doc in e["result"]}
            stale+=int(not results-seen)
            seen.update(results)
        elif e["result"]:
            doc=e["result"]["docid"]
            seen.add(doc)
            opened.add(doc)
        if first is None and seen&labels:
            first=steps
    need(d["retrieved"]==len(seen&labels),"Evidence mismatch")
    d.update(firstHitAfterDecision=first,openedEvidence=len(opened&labels),
             repeatSearches=repeated,zeroNovelSearches=stale,triggerCounts=dict(reasons))
    return d


def report(stage):
    path=ROOT/stage
    scored=read(path/"scored.json")
    closure=read(path/"closure.json")
    plan=read(path/"plan.json")
    profile=plan["config"]["detector"]["flashProfile"]
    need(closure["complete"] and scored["closed"] and scored["spentCny"]==closure["cny"]
         and all(digest(path/k)==v for k,v in scored["evidenceSha256"].items()),"Not fully reviewed")
    rows={q:{} for q in scored["official"]}
    evidence={q:set() for q in rows}
    for line in evidence_path(upstream(),read(EVAL/"split.json")).read_text().splitlines():
        q,_,doc,rel=line.split()
        if q in evidence and float(rel)>0:
            evidence[q].add(doc)
    for t in plan["schedule"]:
        q = t["queryId"]
        side = ARMS[t["condition"]]
        grade = (scored["official"] if side=="official" else scored["candidates"][profile])[q]
        record = read(path_for(path/"runs",t))
        events = lines(trace_for(path/"runs",t))
        rows[q][side]=trace_detail(record,events,grade,evidence[q])
    stats=describe(rows)
    if stage=="confirmation":
        need(all(stats["comparison"][k]==v for k,v in scored["confirmation"].items() if k in stats["comparison"]),
             "Different final comparison")
    save(path/"diagnostics.json",{"scoredSha256":digest(path/"scored.json"),"profile":profile,**stats,"questions":rows})
    for side,r in stats["arms"].items():
        print(side, r["correct"],"/",r["n"],"cost",r["cny"],"steps",r["requests"],"tools",r["tools"],
              "zero hits",r["zeroHit"],"reminders",r["reminders"],"recovery",r["recovery"],"exhausted",r["exhausted"])
    print("Comparison", {k:v for k,v in stats["comparison"].items() if k not in ("wins","losses")})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=PHASES)
    report(parser.parse_args().stage)
