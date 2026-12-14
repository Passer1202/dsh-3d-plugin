"""Account for the rounds actually observed. This never simulates forced early answers."""
from argparse import ArgumentParser
from math import fsum

from economy import STAGES, ARMS, digest, need, read, save, trace_for, lines
from accounting import FIELDS, amounts, price

CUTS=(12,24,48,72,100)


def counts(rows,k):
    return {"requests":sum(min(k,r["requests"]) for r in rows),
            "longer":sum(r["requests"]>k for r in rows),
            "answers":sum(r["requests"]<=k and r["status"]=="completed" for r in rows),
            "correct":sum(r["requests"]<=k and r["correct"] for r in rows)}


def closed_records(folder):
    bill=read(folder/"closure.json")
    diag=read(folder/"diagnostics.json")
    need(bill["complete"] and read(folder/"scored.json")["closed"] and
         diag["scoredSha256"]==digest(folder/"scored.json") and bill["planSha256"]==digest(folder/"plan.json"),
         "Only closed, scored cohorts are eligible")
    return bill,diag


def collect(stage):
    folder=STAGES/stage
    bill,diag=closed_records(folder)
    active=folder/"runs/.runner-active"
    plan=read(folder/"plan.json")
    need(not active.exists() and read(folder/"runs/complete.json")["recorded"]==len(plan["schedule"]),"Still running")
    result={"stage":stage,"paidRequests":0,"closureSha256":digest(folder/"closure.json"),
            "diagnosticsSha256":digest(folder/"diagnostics.json"),
            "scope":"Observed decisions of published attempts only, counted through each cutoff, inclusive. "
                    "No forced answer, no resampling. Zero additional calls. Retry and uncertain costs are separate.",
            "retryCny":bill["retryCny"],"unpricedUpperCny":round(bill["upperCny"]-bill["cny"],8),"arms":{}}
    live={a["trial"]:a for a in bill["attempts"] if a["published"]}
    for arm,label in ARMS.items():
        trajectories=[]
        for trial in plan["schedule"]:
            if trial["condition"]!=arm:
                continue
            name=trial["id"]
            trace=trace_for(folder/"runs",trial)
            receipt=live[name]
            need(receipt["traceSha256"]==digest(trace),"Changed trace")
            usage=[r for r in lines(trace) if r["type"]=="usage"]
            need(amounts(usage).items()<=receipt.items(),"Wrong usage")
            trajectories.append(usage)
        sample=[r[label] for r in diag["questions"].values()]
        result["arms"][arm]=[{**counts(sample,k),"through":k,**amounts([e for seq in trajectories for e in seq[:k]])}
                             for k in CUTS]
    validate(stage,result,bill,diag)
    save(folder/"rounds.json",result)


def validate(stage,result,bill,diag):
    folder=STAGES/stage
    need(result["stage"]==stage and result["paidRequests"]==0 and
         result["closureSha256"]==digest(folder/"closure.json") and result["diagnosticsSha256"]==digest(folder/"diagnostics.json")
         and result["retryCny"]==bill["retryCny"] and result["unpricedUpperCny"]==round(bill["upperCny"]-bill["cny"],8)
         and result["arms"].keys()==ARMS.keys(),"Round summary not bound to closed trials")
    for arm,label in ARMS.items():
        entries=result["arms"][arm]
        rows=[r[label] for r in diag["questions"].values()]
        totals=[a for a in bill["attempts"] if a["published"] and a["trial"].endswith("-"+arm+"-1")]
        need([e["through"] for e in entries]==list(CUTS),"Changed cutoffs")
        last={k:0 for k in ("requests",*FIELDS)}
        for e in entries:
            increment={k:e[k]-last[k] for k in FIELDS}
            need(counts(rows,e["through"]).items()<=e.items() and price(e)==e["cny"]
                 and all(type(e[k]) is int and increment[k]>=0 for k in FIELDS)
                 and increment["inputTokens"]>=increment["cachedInputTokens"]
                 and ((e["requests"]>last["requests"])==(sum(increment.values())>0)),
                 "Unreconciled decisions or prefix fees")
            last=e
        need(all(last[k]==sum(a[k] for a in totals) for k in FIELDS)
             and last["cny"]==round(fsum(a["cny"] for a in totals),8),"Full trajectory does not match receipts")


def verify(stage):
    folder=STAGES/stage
    bill,diag=closed_records(folder)
    data=read(folder/"rounds.json")
    validate(stage,data,bill,diag)
    for k,entries in data["arms"].items():
        print(k,"through round / answers / correct / CNY",
              [(e["through"],e["answers"],e["correct"],e["cny"]) for e in entries])
    return data


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=["screen1","confirmation"])
    p.add_argument("--collect",action="store_true",help="Use privately archived traces after closure")
    args=p.parse_args()
    if args.collect:
        collect(args.stage)
    verify(args.stage)
