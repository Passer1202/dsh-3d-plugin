"""Recompute economy-study totals, selection and paired inference from public files."""
from argparse import ArgumentParser
from collections import defaultdict
from copy import deepcopy
from math import fsum

from accounting import FIELDS, price
from economy import (OLD, STAGES, STUDY, PHASES, check, design, digest, endpoints, need, read)
from verify import check_value, sha
from verify_replication import verify_bounds
from verify_stages import check_records


def credits(ledger, protocol, scored):
    """Development replays are in per-arm costs but never in new spend."""
    archive=protocol["archive"]
    rows=ledger["reused"]
    credits=defaultdict(list)
    attempts=defaultdict(list)
    for a in ledger["attempts"]:
        attempts[a["trial"]].append(a)
    for row in rows:
        tid=row["trial"]
        need(tid in attempts and type(row["requests"]) is int and row["requests"]>0 and
             all(type(row[k]) is int and row[k]>=0 for k in FIELDS) and
             row["inputTokens"]>=row["cachedInputTokens"] and price(row)==row["cny"]>0,
             "Bad replay charge")
        credits[tid].append(row)
    if archive is None:
        need(not rows and protocol["lockedCohort"]=="confirmation","Reused during confirmation")
    else:
        need(archive.keys()==set(protocol["cohorts"]["development"]) and
             not any(x["trial"].endswith("-A-1") for x in ledger["interruptions"]),"Bad archive scope")
        for q,src in archive.items():
            tid=q+"-A-1"
            live=[a for a in attempts[tid] if a["published"]]
            old=read(OLD/src["stage"]/"closure.json")
            original=[a for a in old["attempts"] if a["trial"]==tid]
            need(len(original)==1 and live==original and
                 all(a["published"] or (a["requests"]==0 and a["cny"]==0) for a in attempts[tid]) and
                 credits[tid]==[{k:live[0][k] for k in ("trial","requests","cny",*FIELDS)}],
                 "Changed control or extra payment")
            candidate=q+"-C-1"
            part=credits[candidate]
            need(len(part)<=len(attempts[candidate]) and all(r["requests"]<=2 for r in part)
                 and all(sum(r[k] for r in part)<=sum(a[k] for a in attempts[candidate])
                         for k in ("requests",*FIELDS)), "Impossible opening credit")
    cny=round(fsum(r["cny"] for r in rows),8)
    count=sum(r["requests"] for r in rows)
    logged=any(r["trial"].endswith("-C-1") for r in rows)
    need(sha(ledger["sendSha256"]) and (sha(ledger["reusedLogSha256"]) if logged else ledger["reusedLogSha256"] is None)
         and cny==ledger["reusedCny"] and 0<ledger["newCny"]==scored["newCny"]==round(ledger["cny"]-cny,8)
         and ledger["newUpperCny"]==scored["newUpperCny"]==round(ledger["upperCny"]-cny,8)
         and ledger["newCny"]<=ledger["newUpperCny"]<=protocol["flashStopCny"]<=protocol["hardCny"],
         "Unfunded or inconsistent incremental cost")
    return cny,count


def verify(git=False,pool=False,before=None):
    study=design(pool)
    need(read(STUDY)==study,"Study changed")
    closed={}
    for stage in PHASES:
        if stage==before:
            break
        folder=STAGES/stage
        if not (folder/"scored.json").exists():
            if (folder/"protocol.json").exists():
                check(stage,closed,git)
                print(stage,"frozen, grades not closed")
            continue
        plan=check(stage,closed,git)
        p=read(folder/"protocol.json")
        profile=p["profile"]
        ids=study["cohorts"][p["lockedCohort"]]
        ledger,batch,diag=[read(folder/(k+".json")) for k in ("closure","scored","diagnostics")]
        need(ledger["planSha256"]==digest(folder/"plan.json") and diag["scoredSha256"]==digest(folder/"scored.json")
             and batch["evidenceSha256"]=={k:digest(folder/k) for k in ("protocol.json","plan.json","closure.json",
                                                                     "question-provenance.json")},
             "Unbound public records")
        verify_bounds(ledger,batch,diag)
        prior,calls=credits(ledger,p,batch)
        strict=deepcopy(ledger)
        for charge in strict["trials"].values():
            del charge["upperCny"]
        strict["httpAttempts"]-=len(strict["interruptions"])
        check_records(strict,batch,diag,plan,profile,ids,prior_cny=prior,reused_calls=calls)
        result=endpoints(batch["official"],batch["candidates"][profile])
        check_value(result,batch["inference"],"paired analysis")
        need(batch["qualified"] is (None if stage=="confirmation" else result["adverse"]["screenOnly"]),
             "Invalid qualification")
        closed[stage]=batch
        print(stage,profile,len(ids),"pairs",ledger["httpAttempts"],"HTTP",calls,"reused.",
              "Incremental CNY",ledger["newCny"],"to",ledger["newUpperCny"])
    total=round(fsum(b["newUpperCny"] for b in closed.values()),8)
    screen=round(fsum(b["newUpperCny"] for k,b in closed.items() if k!="confirmation"),8)
    need(total<=study["budget"]["maximumNewCny"] and screen<=study["budget"]["screenTotalCny"] and
         total+study["priorUpperCny"]<=50,"Funding exceeded")
    print("Verified upper spend since registration",total,"CNY. No provider calls.")
    return closed


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--git",action="store_true")
    parser.add_argument("--pool",action="store_true")
    args=parser.parse_args()
    verify(args.git,args.pool)
