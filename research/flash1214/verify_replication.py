"""Audit every completed replication stage using only the public numeric records."""
from argparse import ArgumentParser
from collections import defaultdict
from copy import deepcopy
from math import fsum

from replication import (BATCHES,DEV,FROZEN,PHASES,check_plan,design,digest,endpoints,need,next_spec,read)
from verify import check_value,sha
from verify_stages import check_records


def verify_bounds(closure,scored,diag):
    extras=closure["interruptions"]
    reserve=defaultdict(list)
    for item in extras:
        tid=item["trial"]
        tok=item["promptTokensOnRetry"]
        need(tid in closure["trials"] and item["chargeCny"] is None and
             item["status"] in (None,502,503,504,520,521,522,523,524) and
             type(tok) is int and 0<=tok<=1_048_576 and item["upperCny"]==(tok+4*4096)/1e6,
             "Unbounded transport uncertainty")
        reserve[tid].append(item["upperCny"])
    need((sha(closure["interruptedSha256"]) if extras else closure["interruptedSha256"] is None)
         and closure["upperCny"]==scored["spendUpperCny"]==
             round(closure["cny"]+fsum(e["upperCny"] for e in extras),8),"Changed aggregate cost bound")
    for tid,charge in closure["trials"].items():
        q,side,_=tid.split("-")
        s=(scored["official"] if side=="A" else scored["candidates"][diag["profile"]])[q]
        d=diag["questions"][q]["official" if side=="A" else "candidate"]
        need(s["upperCny"]==d["upperCny"]==charge["upperCny"]==round(charge["cny"]+fsum(reserve[tid]),8),
             "Changed cost bound for "+tid)


def verify(git=False,pool=False):
    study=design(pool)
    need(study==read(FROZEN),"Registered design changed")
    closed={}
    incomplete=0
    for stage in PHASES:
        p=BATCHES/stage
        if not (p/"scored.json").exists():
            if p.exists() and (p/"protocol.json").exists():
                check_plan(stage,closed,git)
                if stage=="dev4" and (p/"incomplete.json").exists():
                    from close_replication import verify as check_stop
                    check_stop()
                    incomplete=read(p/"incomplete.json")["knownCny"]
                else:
                    print(stage,"frozen, no completed grades")
            continue
        plan=check_plan(stage,closed,git)
        profile=plan["config"]["detector"]["flashProfile"]
        ids=study["cohorts"][stage]
        receipt,batch,diag=[read(p/(k+".json")) for k in ("closure","scored","diagnostics")]
        need(receipt["planSha256"]==digest(p/"plan.json") and diag["scoredSha256"]==digest(p/"scored.json")
             and batch["evidenceSha256"]=={k:digest(p/k) for k in ("protocol.json","plan.json","closure.json",
                                                                    "question-provenance.json")},
             "Unbound public records")
        verify_bounds(receipt,batch,diag)
        strict=deepcopy(receipt)
        for charge in strict["trials"].values():
            del charge["upperCny"]
        strict["httpAttempts"]-=len(strict["interruptions"])
        check_records(strict,batch,diag,plan,profile,ids)
        result=endpoints(batch["official"],batch["candidates"][profile])
        check_value(result,batch["inference"],"robust paired analysis")
        need(receipt["upperCny"]<=plan["flashStopCny"] and
             batch["qualified"] is (None if stage=="confirmation" else result["adverse"]["screenOnly"]),
             "Unfunded or ineligible stage")
        closed[stage]=batch
        print(stage,profile,len(ids),"pairs",receipt["httpAttempts"],"HTTP",
              receipt["cny"],"to",receipt["upperCny"],"CNY verified")
    total=round(fsum(b["spendUpperCny"] for b in closed.values())+incomplete,8)
    need(total<=study["budget"]["availableCny"],"Past funding ceiling")
    print("Replication including any archived incomplete stage, upper total",total,"CNY. No provider calls.")
    return closed


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--git",action="store_true")
    parser.add_argument("--pool",action="store_true")
    args=parser.parse_args()
    verify(args.git,args.pool)
