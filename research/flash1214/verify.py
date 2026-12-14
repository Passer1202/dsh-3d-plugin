"""Verify public Flash 1214 measurements, paired statistics and budget without model access."""
import argparse
from hashlib import sha256
from math import isclose
import re
import subprocess

from study import (BENCH, CAP, EVAL, OUT, REV, ROOT, STUDY, WORKERS, check_design,
                   check_schedule, digest, need, pilot_protocol, read)
from audit import price
from budget import PATH, POLICY, deployment, projections
from offline import coverage
from summarize import summarize


def check_value(a, b, field):
    if isinstance(a, dict):
        need(isinstance(b,dict) and a.keys()==b.keys(), field)
        for k in a:
            check_value(a[k],b[k],field+"."+k)
    elif isinstance(a, list):
        need(isinstance(b,list) and len(a)==len(b), field)
        for i,(x,y) in enumerate(zip(a,b)):
            check_value(x,y,f"{field}[{i}]")
    elif type(a) is float:
        need(type(b) in (int,float) and isclose(a,b,rel_tol=1e-12,abs_tol=1e-12), field)
    else:
        need(type(a) is type(b) and a==b, field)


def sha(text):
    return isinstance(text,str) and re.fullmatch("[0-9a-f]{64}",text)


def git_verify(plan):
    def at(rev,path):
        return sha256(subprocess.check_output(["git","show",rev+":"+str(path)],cwd=ROOT)).hexdigest()
    for path,h in plan["sourceHashes"].items():
        need(at(REV,path)==h, "Source drift at "+path)
    sequence = [
        (REV,[]),
        ("bf8ebd98c28c08a849fc9db690dd21bffeccc577", ["protocol-study.json"]),
        ("ad539f39a5a7700941ecbeede82518d4e992d9e0", ["protocol.json","question-provenance.json","plan.json"]),
        ("c0398d2e867cee1a6aba0cb8264d266f26ad49e5", ["closure.json","replay.json"]),
        ("177871093f1ab9eac3740a189d7ea5e35629cd86", ["analysis.json","retrieval.json"])]
    prev = None
    for ref,files in sequence:
        if prev:
            subprocess.run(["git","merge-base","--is-ancestor",prev,ref],cwd=ROOT,check=True)
        for f in files:
            need(at(ref,(OUT/f).relative_to(ROOT))==digest(OUT/f), "Changed "+f)
        prev = ref


def check_pilot(study, data, closed, replay, plan):
    ids = study["cohorts"]["pilot"]
    need(list(data["questions"])==ids and data["model"]==study["documentedVersion"], "Unexpected pilot")
    hashes = {f:digest(OUT/f) for f in ("protocol-study.json","protocol.json","plan.json",
              "question-provenance.json","closure.json","replay.json")}
    need(data["hashes"]==hashes and closed["planSha256"]==hashes["plan.json"]
         and sha(closed["ledgerSha256"]), "Pilot provenance")
    receipt = read(OUT/"question-provenance.json")
    shards = receipt["shards"]
    need(len(shards)==len({s["path"] for s in shards})==6 and
         sorted(q for s in shards for q in s["selectedQuestionIds"])==sorted(ids) and
         all(sha(s["lfsSha256"]) and [r["field"] for r in s["ranges"]]==
             ["footer-length","footer","query_id","query"] for s in shards), "Input column or ID")
    protocol = read(OUT/"protocol.json")
    need(protocol==pilot_protocol(study,receipt["questionSha256"]), "Pilot settings")
    check_schedule(plan["schedule"],protocol,"development")
    expected = [f"{q}-{c}-1" for i,q in enumerate(ids) for c in ("CA" if i%2 else "AC")]
    old = read(BENCH/"iteration-v15/plan.json")
    for role in ("agent","checker"):
        old["config"][role]["documentedVersion"] = data["model"]
    need(expected==[r["id"] for r in plan["schedule"]] and plan["split"]=={**read(EVAL/"split.json"),"dev":ids}
         and plan["confirmationProtocolSha256"]==hashes["protocol.json"] and plan["confirmationCohort"]=="development"
         and plan["flashStopCny"]==CAP and plan["questionSha256"]==receipt["questionSha256"]
         and all(plan[k]==old[k] for k in ("config","systemPrompt","nodeVersion"))
         and plan["sourceHashes"].keys()==old["sourceHashes"].keys()
         and all(sha(h) for h in plan["sourceHashes"].values()), "Non-matched pilot")
    attempts, bill = closed["attempts"],closed["billing"]
    need(closed["closed"] and closed["complete"] and not closed["unresolved"] and closed["pairs"]==ids
         and not closed["retries"] and [r["trial"] for r in attempts]==expected
         and list(replay["results"])==expected and replay["paidRequests"]==0, "Pilot not closed")
    fields = ("inputTokens","cachedInputTokens","outputTokens","requests")
    totals = {k:sum(t[k] for t in attempts) for k in fields}
    totals["cny"] = price(totals)
    n = totals["requests"]
    need(totals==closed["published"]==closed["allAttempts"] and bill["requests"]==n
         and bill["http"]=={"200":n} and bill["totalCny"]==totals["cny"]<CAP
         and not bill["stopReached"] and 0<bill["inFlightMax"]<=WORKERS
         and list(closed["fingerprints"].values())==[n] and "not-reported" not in closed["fingerprints"],
         "Incomplete or unpriced ledger")
    for t in attempts:
        key=t["trial"]
        q,condition,_=key.split("-")
        entry=data["questions"][q]
        a = condition=="A"
        cell = entry["official" if a else "full"]
        initial = cell if a else entry["initial"]
        need(t["published"] and t["status"]==cell["status"]=="completed"
             and sha(t["resultSha256"]) and sha(t["traceSha256"])
             and 0<initial["requests"]<=cell["requests"]<=100
             and all(t[k]==cell[k] for k in (*fields,"cny")), "Receipt "+key)
        need(all(0<=r["cachedInputTokens"]<=r["inputTokens"] and r["outputTokens"]>0
                 and 0<=r["retrieved"]<=r["relevant"]==entry["official"]["relevant"]
                 and r["cny"]==price(r) and r["status"]=="completed" and type(r["correct"]) is bool
                 for r in (cell,initial)), "Invalid measured row "+key)
        need(all(initial[k]<=cell[k] for k in (*fields,"cny","retrieved","read","search"))
             and not initial["recovery"] and not initial["followup"]
             and (cell["recovery"] or all(v==cell[k] for k,v in initial.items() if k!="elapsedMs")),
             "Invalid prefix "+key)
        need(replay["results"][key]=={"control":"N" if a else "initial",
             "full":{"matched":cell["requests"],"firstMismatch":None},
             "ablation":{"matched":initial["requests"],"firstMismatch":None}}
             and entry["noReminderSameInput"] is True and (not a or not cell["reminders"]), "Replay "+key)
    review = data["review"]
    need(study["review"].items()<=review.items() and review["outputs"]==3*len(ids)
         and review["unique"]==22 and review["adjudications"]==0
         and set(review["hashes"])=={"blind/shard-01.jsonl","references.jsonl","judgments.json",
              *(f"reviews/review-{i}/{kind}.jsonl" for i in [1,2] for kind in ["input","votes"])}
         and all(sha(v) for v in review["hashes"].values()), "Review receipts")
    for field,computed in summarize(data["questions"]).items():
        check_value(computed,data[field],field)


def check_retrieval(study, data):
    rule = study["retrieval"]
    need(data["studySha256"]==digest(STUDY) and data["modelRequests"]==0 and data["uniqueSearches"]==2826
         and sha(data["queryResultsSha256"]) and data["sources"].keys()==rule["sha256"].keys(),
         "Offline provenance")
    for name,block in data["sources"].items():
        rows = block["questions"]
        need(list(rows)==study["cohorts"]["retrieval"],"Retrieval IDs")
        for q,r in rows.items():
            need(all(type(v) is int and v>=0 for v in r.values()) and r["evidenceCount"]>0
                 and r["prefix"]<=rule["prefixSearches"] and r["extra"]<=rule["maxExtraSearches"]
                 and (not r["extra"] or r["prefix"]==rule["prefixSearches"])
                 and all(r["prefixHits"]<=r[k]<=min(r["evidenceCount"],r["prefixHits"]+5*r["extra"])
                         for k in ("recordedHits","splitHits")), "Coverage "+q)
        check_value(coverage(list(rows.values())),block["summary"],name)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool",action="store_true",help="also check local pinned benchmark IDs")
    parser.add_argument("--git",action="store_true",help="also compare public Git snapshots")
    args=parser.parse_args()
    study = check_design(args.pool)
    pilot,plan = read(OUT/"analysis.json"),read(OUT/"plan.json")
    if args.git:
        git_verify(plan)
    check_pilot(study,pilot,read(OUT/"closure.json"),read(OUT/"replay.json"),plan)
    print("8 pilot pairs, 299 requests, CNY 1.33807456, paired statistics and receipts verified")
    check_retrieval(study,read(OUT/"retrieval.json"))
    print("100 offline questions for each of two archives verified")
    check_value(projections(study,pilot),read(PATH),"budget")
    check_value(deployment(study,pilot),read(POLICY),"deployment")
    print("17 ordered test sizes, fees and exact power verified. No model calls.")


if __name__=="__main__":
    main()
