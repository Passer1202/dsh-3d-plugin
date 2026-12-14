"""Recompute completed Flash comparisons from public artifacts without model access.

The released hashes commit to private observations. They do not prove the correctness
of individual grades or the contents of the withheld prompts and network responses.
"""
from argparse import ArgumentParser
from decimal import Decimal
from hashlib import sha256
from math import fsum
import subprocess

from study import EVAL, OUT, ROOT, check_design, check_schedule, digest, need, read
from accounting import FIELDS, price
from diagnostics import ARMS, describe
from evidence import PHASES, ROOT as DIRECTORY
from stages import acceptance, candidate_hash, lock_test, make_protocol, screen
from verify import check_value, sha


def check_inputs(study, stage, folder, lock, git):
    p=read(folder/"protocol.json")
    plan=read(folder/"plan.json")
    prov=read(folder/"question-provenance.json")
    original=read(OUT/"question-provenance.json")["shards"]
    hashes=plan["sourceHashes"]
    need(p==make_protocol(study,stage,profile=p["profile"],source=p["frozenRevision"],
                          questions_sha=prov["questionSha256"],lock=lock), "Changed protocol "+stage)
    ids=p["cohorts"][p["lockedCohort"]]
    shards=prov["shards"]
    need(len(shards)==len(original)==6 and all(all(s[k]==o[k] for k in ("path","bytes","lfsSha256","ranges"))
         for s,o in zip(shards,original)) and sorted(q for s in shards for q in s["selectedQuestionIds"])==sorted(ids),
         "Unexpected question source")
    check_schedule(plan["schedule"],p,p["lockedCohort"])
    pilot=read(OUT/"plan.json")
    pilot["config"]["detector"]["flashProfile"]=p["profile"]
    need(plan["confirmationProtocolSha256"]==digest(folder/"protocol.json") and
         plan["questionSha256"]==p["questionSha256"] and plan["flashStopCny"]==p["flashStopCny"] and
         plan["confirmationCohort"]==p["lockedCohort"] and
         plan["split"]=={**read(EVAL/"split.json"),"dev":ids} and
         all(plan[k]==pilot[k] for k in ("config","nodeVersion","systemPrompt")) and
         set(pilot["sourceHashes"])<=hashes.keys() and all(sha(v) for v in hashes.values()) and
         [t["id"] for t in plan["schedule"]]==[f"{q}-{c}-1" for i,q in enumerate(ids) for c in ("CA" if i%2 else "AC")],
         "Schedule, price or configuration changed")
    if git:
        for name,value in hashes.items():
            actual=subprocess.check_output(["git","show",p["frozenRevision"]+":"+name],cwd=ROOT)
            need(sha256(actual).hexdigest()==value,"Source differs at "+name)
    return p,plan,ids


def check_records(closure, scored, diag, plan, profile, ids, *, prior_cny=0, reused_calls=0):
    need(closure["complete"] and scored["closed"] and 0<closure["cny"]==scored["spentCny"]
         and round(closure["cny"]-prior_cny,8)<=plan["flashStopCny"]
         and sha(closure["dispatchSha256"]) and sha(closure["ledgerSha256"]) and
         list(scored["official"])==list(scored["candidates"][profile])==list(diag["questions"])==ids
         and list(scored["candidates"])==[profile] and diag["profile"]==profile and
         scored["candidateSha256"]=={profile:candidate_hash(plan)}, "Unmatched stage")
    groups={t["id"]:[] for t in plan["schedule"]}
    for a in closure["attempts"]:
        need(a["trial"] in groups and all(type(a[k]) is int and a[k]>=0 for k in (*FIELDS,"requests")) and
             a["inputTokens"]>=a["cachedInputTokens"] and price(a)==a["cny"] and type(a["published"]) is bool and
             a["published"]==(a["status"] in {"completed","budget_exhausted"}), "Attempt cost or status")
        groups[a["trial"]].append(a)
    exhaust=0
    need(groups.keys()==closure["trials"].keys(), "Missing trial")
    for t in plan["schedule"]:
        group=groups[t["id"]]
        published=[a for a in group if a["published"]]
        need(len(published)==1 and all(sha(published[0][k]) for k in ("traceSha256","resultSha256")),
             "Incomplete publication")
        live=published[0]
        q=t["queryId"]
        row=diag["questions"][q][ARMS[t["condition"]]]
        score=(scored["official"] if t["condition"]=="A" else scored["candidates"][profile])[q]
        receipt={"cny":round(fsum(a["cny"] for a in group),8),"attempts":len(group),
                 "retryCny":round(fsum(a["cny"] for a in group if not a["published"]),8)}
        need(receipt==closure["trials"][t["id"]] and receipt.items()<=score.items() and
             all(score[k]==row[k] for k in ("cny","retryCny","correct","status","elapsedMs","requests"))
             and score["tools"]=={"search":row["search"],"get_document":row["read"]}
             and 1<=row["requests"]==live["requests"]<=100 and row["status"]==live["status"]
             and type(row["correct"]) is bool and (not row["correct"] or row["status"]=="completed")
             and all(row[k]==sum(a[k] for a in group) for k in FIELDS)
             and 0<=row["openedEvidence"]<=row["retrieved"]<=row["relevant"]
             and 0<=row["autoSearch"]<=row["search"] and 0<=row["autoRead"]<=row["read"],
             "Inconsistent score, usage or evidence at "+t["id"])
        exhaust+=row["status"]=="budget_exhausted"
    review=scored["review"]
    need(exhaust==closure["exhausted"] and len(groups)==review["outputs"]+exhaust
         and 0<=review["adjudications"]<=review["unique"]<=review["outputs"]
         and all(sha(v) for v in review["hashes"].values())
         and all("reviews/"+s+"/votes.jsonl" in review["hashes"] for s in ("review-1","review-2"))
         and closure["httpAttempts"]+reused_calls>=sum(a["requests"] for a in closure["attempts"])
         and all(closure[k]==round(fsum(t[k] for t in closure["trials"].values()),8) for k in ("cny","retryCny")),
         "Unreconciled coverage, reviews or charges")
    computed=describe(diag["questions"])
    check_value(computed,{k:diag[k] for k in computed},"paired measurements")


def verify(git=False):
    study=check_design()
    closed={}
    lock=None
    seen=set()
    winner=None
    for stage in PHASES:
        folder=DIRECTORY/stage
        if not (folder/"scored.json").exists():
            continue
        need(len(closed)==PHASES.index(stage),"Non-contiguous results")
        if stage=="confirmation":
            lock=read(DIRECTORY/"test-lock.json")
            expected=lock_test(study,read(OUT/"analysis.json"),Decimal(str(lock["fundingCny"])),closed)
            expected["priorEvidenceSha256"]={s:digest(DIRECTORY/s/"scored.json") for s in closed}
            check_value(expected,lock,"test lock")
        p,plan,ids=check_inputs(study,stage,folder,lock,git)
        profile=p["profile"]
        need(not seen.intersection(ids),"Reused question")
        seen.update(ids)
        receipt,scored,diag=[read(folder/(name+".json")) for name in ("closure","scored","diagnostics")]
        need(receipt["planSha256"]==digest(folder/"plan.json") and diag["scoredSha256"]==digest(folder/"scored.json")
             and scored["evidenceSha256"]=={k:digest(folder/k) for k in ("protocol.json","plan.json","closure.json")},
             "Hash mismatch")
        check_records(receipt,scored,diag,plan,profile,ids)
        if stage in ("validation","confirmation"):
            need(winner==profile and scored["candidateSha256"]==closed["transfer2"]["candidateSha256"],
                 "Unqualified or changed candidate")
        if lock:
            check_value(acceptance(study,lock,diag["questions"]),scored["confirmation"],"acceptance")
        else:
            winner=screen(study,stage,scored["official"],scored["candidates"])
        closed[stage]=scored
        print(stage,profile,len(ids),"pairs",receipt["httpAttempts"],"HTTP",receipt["cny"],"CNY verified")
    need(closed,"No closed stages found")
    return closed


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--git",action="store_true",help="Verify pinned sources using local Git history")
    args=parser.parse_args()
    verify(args.git)
