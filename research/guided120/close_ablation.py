"""Seal the two independent development arms, then issue anonymized review packets."""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
from math import fsum
from pathlib import Path
import re

from audit_run import (BASE, BENCH, HISTORY, ROOT, PLAN as MAIN, lock, read, lines, save,
                       git_match, need, digest, json_lines, path_for, trace_for, tools_match)
from accounting import FIELDS, token_row, interruptions, charged_attempt
from audit import LOCAL, price
from grade import review_outputs

EXP = BENCH/"iteration-v21"
DEV = BENCH/"iteration-v18/stages/screen1"
PLAN = EXP/"plan.json"
PROOF = EXP/"replay.json"
BILL = EXP/"closure.json"
GRADES = EXP/"scored.json"
FROZEN = "d208d8e273ca99dafff73a4d5c34785c3901dde4"
ARMS = ("G","M")
MORE=EXP/"continuation"
CONT=EXP/"continuation.json"


def plan_check(git=False):
    main = lock(git)
    plan = read(PLAN)
    ids = plan["ids"]
    earlier = BENCH/"iteration-v19/plan.json"
    need(plan["mainPlanSha256"]==digest(MAIN) and plan["profileSource"]==main["source"]
         and plan["sourceDevPlanSha256"]==digest(DEV/"plan.json") and plan["earlierAblationPlanSha256"]==digest(earlier)
         and plan["questionSha256"]==read(DEV/"plan.json")["questionSha256"]
         and ids==read(earlier)["ids"]==read(DEV/"plan.json")["split"]["dev"]
         and len(ids)==len(set(ids))==24 and not set(ids)&set(main["ids"])
         and plan["schedule"]==[{"queryId":q,"order":["M","G"] if i%2 else ["G","M"]} for i,q in enumerate(ids)]
         and all(plan[k]==main[k] for k in ("config","pricingCnyPerMillion","fingerprint","systemPrompt","review"))
         and plan["budget"]==dict(perArmCny=1.5,totalCny=2,concurrency=2,offPeakOnly=True)
         and tuple(plan["arms"])==ARMS and all(digest(ROOT/p)==h for p,h in plan["extraSources"].items()),
         "Unregistered ablation or changed inputs")
    if git:
        git_match(FROZEN,PLAN)
        for p in plan["extraSources"]:
            git_match(FROZEN,ROOT/p)
    extra=read(CONT)
    left={(a,q) for entry in extra["schedule"] for q in [entry["queryId"]] for a in entry["order"]}
    start=extra["pairsOnFirstStop"]
    need(extra["sourcePlanSha256"]==digest(PLAN) and extra["resumeCodeSha256"]==digest(ROOT/"research/guided120/finish_ablation.mjs")
         and [t["queryId"] for t in extra["schedule"]]==ids[start:]
         and all(a in ARMS and q in ids[start:] for a,q in left) and len(left)+extra["existingSessions"]==48
         and all((a,q) in left for a in ARMS for q in ids[start+1:])
         and extra["budget"]["maxPerSession"]==100 and extra["budget"]["secondsPerSession"]==900
         and extra["budget"]["maxTokensPerDecision"]==4096
         and extra["budget"]["remaining"]==4800-sum(entry["requests"] for entry in extra["prior"].values()),
         "Changed continuation plan")
    return plan


def snapshot(root):
    files=sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    return sha256("".join(f"{p}\t{digest(root/p)}\n" for p in files).encode()).hexdigest()


def charges(runs,plan,proof,seen):
    starts,ends,gaps=(lines(runs/(k+".jsonl")) for k in ("dispatches","requests","interrupted"))
    witness=[k+" "+sha256(raw).hexdigest() for k in ("dispatches","interrupted")
             for raw in (runs/(k+".jsonl")).read_bytes().splitlines()]
    need(Counter(witness)==Counter((runs.parent/"send-witness.txt").read_text().splitlines())
         and proof["snapshotSha256"]==snapshot(runs) and proof["ledgerSha256"]==digest(runs/"requests.jsonl")
         and proof["witnessSha256"]==digest(runs.parent/"send-witness.txt")
         and len(starts)==len(ends) and len(starts)+len(gaps)==proof["sends"]
         and not (runs/"replayed.jsonl").exists(),"Dispatch or sample drift")
    groups={}
    for i,(sent,row) in enumerate(zip(starts,ends),1):
        tm=datetime.fromtimestamp(sent["startedAtMs"]/1000,LOCAL)
        need(sent["id"]==i and sent.items()<=row.items() and row["activeAtStart"]==1
             and row["startedAtMs"]<=row["at"] and row["status"] in (200,429)
             and re.fullmatch(r"[0-9]+-C-1/attempt-[a-zA-Z0-9]+",sent["attempt"])
             and (tm.weekday()>=5 or not(9<=tm.hour<12 or 14<=tm.hour<18))
             and (runs.parent.parent==MORE or row["estimatedCny"]+row.get("extraChargeUpperCny",0)<=row["reservedCny"]+1e-10),
             "Unbound or unpriced dispatch")
        tok=token_row(row,plan["fingerprint"])
        batch=groups.setdefault(row["attempt"],{})
        if tok is not None:
            key=row["responseIdSha256"]
            need(key not in seen and row["status"]==200,"Duplicate paid response across sessions")
            seen.add(key)
            batch[key]=tok
    uncertain,extra=interruptions(gaps,ends,{"series":"economy-v1","flashSettings":plan["config"]})
    return groups,uncertain,extra,sum(r.get("rejected",False) for r in ends)


def check(plan,bill,proof):
    ids=plan["ids"]
    need(bill["planSha256"]==proof["planSha256"]==digest(PLAN) and proof["providerRequests"]==0 and
         bill["replaySha256"]==digest(PROOF) and bill["completeIds"]==ids[:len(bill["completeIds"])]
         and bill["completeIds"] and bill["reason"] in (None,"budget") and
         ((len(bill["completeIds"])==24)==(bill["reason"] is None)), "Incomplete closure")
    continuation=read(CONT)
    need(proof["continuationSha256"]==digest(CONT) and bill["completeIds"]==ids and bill["reason"] is None,
         "A complete second-stage cohort is required")
    completed=[]
    for a in ARMS:
        summary=bill["arms"][a]
        rows=summary["rows"]
        path=proof["arms"][a]
        schedule={row["queryId"] for row in continuation["schedule"] if a in row["order"]}
        need(path["initial"]==continuation["prior"][a] and
             sum(v["restored"] for v in path["records"])==continuation["recoveredDecisions"][a] and
             all((v["segment"]=="continuation")== (v["id"] in schedule) for v in path["records"]) and
             path["initial"]["sends"]+path["continuation"]["sends"]==path["sends"] and
             all(0<=v["restored"]<v["matched"] and v["published"] for v in path["records"]),"Stage coverage")
        need(list(rows)==[v["id"] for v in path["records"]]==ids[:len(rows)] and len(rows)<=len(bill["completeIds"])+1,
             "Missing questions or post-stop entries")
        in_arm=set()
        for rec in path["records"]:
            q=rec["id"]
            r=rows[q]
            need(rec["matched"]==r["requests"] and rec["published"]==r["published"]
                 and rec["visible"]==(rec["generated"] if a=="G" else 0)
                 and r["reminders"]==rec["visible"] and r["generated"]==rec["generated"]
                 and r["resultSha256"]==rec["resultSha256"] and r["traceSha256"]==rec["traceSha256"]
                 and r["trial"]==q+"-C-1" and r["status"] in ("completed","budget_exhausted","failed")
                 and r["published"]==(r["status"]!="failed") and (r["published"] or bill["reason"]=="budget")
                 and 0<=r["cachedInputTokens"]<=r["inputTokens"] and price(r)==r["cny"]
                 and r["upperCny"]==round(r["cny"]+fsum(t["upperCny"] for t in summary["interruptions"]
                                                         if t["trial"]==r["trial"]),8),
                 "Unverified reported outcome or price")
            if r["published"]:
                in_arm.add(q)
                need(1<=r["requests"]<=100 and r["cny"]>0 and r["visibleAfter"]==rec["first"]
                     and rec["affected"]==(r["requests"]-rec["first"]+1 if a=="M" and rec["first"] else 0),
                     "Bad notice exposure or decision count")
        completed.append(in_arm)
        need(summary["sends"]==path["sends"]==sum(r["requests"] for r in rows.values())+
             len(summary["interruptions"])+summary["rateRejections"] and
             all(summary[k]==round(fsum(r[k] for r in rows.values()),8) for k in ("cny","upperCny"))
             and summary["upperCny"]==round(path["initial"]["upperCny"]+path["continuation"]["upperCny"],8),"Arm total mismatch")
    need(set.intersection(*completed)==set(bill["completeIds"]) and
         proof["uniqueResponses"]==sum(r["requests"] for arm in bill["arms"].values() for r in arm["rows"].values())
         and all(bill[k]==round(fsum(bill["arms"][a][k] for a in ARMS),8) for k in ("cny","upperCny"))
         and proof["uniqueResponses"]<=4800,"Paired coverage or cap mismatch")


def close():
    plan=plan_check(True)
    proof=read(PROOF)
    first=read(EXP/"finished.json")
    end=read(MORE/"finished.json")
    need(first["reason"]=="budget" and read(CONT)["initialCloseSha256"]==digest(EXP/"finished.json")
         and first["planSha256"]==read(EXP/"started.json")["planSha256"]==digest(PLAN)
         and end["closed"] and end["continuationSha256"]==read(MORE/"started.json")["continuationSha256"]==digest(CONT)
         and proof["finishedSha256"]==digest(MORE/"finished.json")
         and all(first["unknownReserve"][k]==0 for k in ARMS) and digest(DEV/"questions.jsonl")==plan["questionSha256"],
         "The paid run has not closed cleanly")
    questions={r["query_id"]:r for r in lines(DEV/"questions.jsonl")}
    need(list(questions)==plan["ids"] and all(set(d)=={"query_id","query"} for d in questions.values()),
         "Question-only input mismatch")
    seen=set()
    arms={}
    completed=[]
    for a in ARMS:
        runs=EXP/a/"runs"
        replay=proof["arms"][a]
        left,gaps,extra,refusals=charges(runs,plan,replay["initial"],seen)
        tail=MORE/a/"runs"
        right,more_gaps,extra2,more_refusals=charges(tail,plan,replay["continuation"],seen)
        extra.update({t:extra[t]+fee for t,fee in extra2.items()})
        gaps+=more_gaps
        refusals+=more_refusals
        rows={}
        for e in replay["records"]:
            q=e["id"]
            trial=dict(queryId=q,condition="C",repeat=1,id=q+"-C-1")
            prefix={}
            for root,groups in ((runs,left),(tail,right)):
                parent=root/"attempts"/trial["id"]
                if not parent.exists():
                    continue
                folder,=parent.iterdir()
                charges_here=groups.pop(trial["id"]+"/"+folder.name,{})
                if root==runs and e["segment"]=="continuation":
                    partial=read(path_for(folder,trial))
                    need(partial["status"]=="failed" and partial["elapsed_ms"]==e["priorMs"] and
                         len(charges_here)==e["restored"] and [sha256(v["responseId"].encode()).hexdigest()
                         for v in partial["usage"] if v["type"]=="usage"]==list(charges_here),
                         "Invalid recovered prefix")
                prefix.update(charges_here)
            selected=tail if e["segment"]=="continuation" else runs
            row=charged_attempt(selected,trial,questions[q]["query"],True,prefix)
            events=lines(trace_for(folder,trial))
            saved=read(path_for(folder,trial))
            counts=Counter(r["tool"] for r in events if r["type"]=="tool")
            notices=[r for r in events if r["type"]=="reminder"]
            need(tools_match(counts,saved["tool_call_counts"]) and len(notices)==len(saved["reminders"])==e["generated"]
                 and all(r["source"]=="progress-repeat-reminder" for r in notices) and
                 all(r["systemFingerprint"]==plan["fingerprint"] and r["model"]=="deepseek-flash"
                     for r in saved["usage"] if r["type"]=="usage"),"Native event mismatch")
            if row["published"]:
                completed.append(a+"/"+q)
                if row["status"]=="budget_exhausted":
                    need(row["requests"]==100 or (saved["end_reason"]["kind"]=="max-tokens" and
                         saved["usage"][-1]["outputTokens"]==4096),"Spurious exhaustion")
            row.update(upperCny=round(row["cny"]+extra.pop(trial["id"],0),8),
                reminders=e["visible"],generated=e["generated"],visibleAfter=e["first"],
                search=counts["search"],read=counts["get_document"],elapsedMs=saved["elapsed_ms"]+e["priorMs"],
                guardRetries=sum(r["type"] in ("refusal_guard","zero_search_guard") for r in events))
            rows[q]=row
        need(not left and not right and not extra and replay["initial"]["snapshotSha256"]==snapshot(runs) and replay["continuation"]["snapshotSha256"]==snapshot(tail),"Orphaned receipts")
        totals={k:round(fsum(r[k] for r in rows.values()),8) for k in ("cny","upperCny")}
        need(totals["upperCny"]==round(first["paid"][a]+end["states"][a]["estimatedCny"],8),"Unreconciled arm spend")
        arms[a]=dict(rows=rows,sends=replay["sends"],interruptions=gaps,rateRejections=refusals,**totals)
    need(sorted(completed)==sorted(first["completed"]+end["completed"]) and len(seen)==proof["uniqueResponses"],"Missing sessions")
    totals={k:round(fsum(arm[k] for arm in arms.values()),8) for k in ("cny","upperCny")}
    bill=dict(planSha256=digest(PLAN),replaySha256=digest(PROOF),reason=None,
              completeIds=plan["ids"],arms=arms,**totals)
    check(plan,bill,proof)
    save(BILL,bill)
    print("Sealed",len(bill["completeIds"]),"complete pairs,",len(seen),"unique responses, expense",totals)
    return questions,bill


def review(collect):
    questions,bill=close()
    source=DEV/"references.jsonl"
    git_match(HISTORY,DEV/"scored.json")
    need(digest(source)==read(DEV/"scored.json")["review"]["hashes"]["references.jsonl"],"Stale references")
    subset=set(bill["completeIds"])
    refs=[r for r in lines(source) if r["query_id"] in subset]
    need([r["query_id"] for r in refs]==bill["completeIds"] and
         all(r["query"]==questions[r["query_id"]]["query"] and r["answer"].strip() for r in refs),
         "Reference identities do not match")
    save(EXP/"references.jsonl",json_lines(refs))
    outputs={}
    for q in bill["completeIds"]:
        for a in ARMS:
            rec=bill["arms"][a]["rows"][q]
            if rec["status"]=="completed":
                path=EXP/a/"runs/repeat-1/C"/(q+".json")
                if not path.is_file():
                    path=MORE/a/"runs/repeat-1/C"/(q+".json")
                need(digest(path)==rec["resultSha256"],"Changed answer")
                outputs[q+"-"+a+"-1"]=read(path)["result"][0]["output"]
    result=review_outputs(EXP,questions,outputs,{r["query_id"]:r["answer"] for r in refs},collect)
    if collect:
        votes,coverage=result
        need(votes.keys()==outputs.keys() and coverage["outputs"]==len(outputs),"Missing blind verdicts")
        scores={a:{q:votes.get(q+"-"+a+"-1",False) for q in bill["completeIds"]} for a in ARMS}
        save(GRADES,dict(closureSha256=digest(BILL),sourceSha256=digest(source),
                         method=read(PLAN)["review"],review=coverage,scores=scores))
        print({a:sum(scores[a].values()) for a in ARMS},"disputes",coverage["adjudications"])


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("seal","prepare","collect"))
    args=parser.parse_args()
    if args.action=="seal":
        close()
    else:
        review(args.action=="collect")
