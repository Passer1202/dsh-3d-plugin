"""Account for the final development stop. Never open or prepare any answer keys."""
from argparse import ArgumentParser
from collections import Counter
from math import fsum

from accounting import charged_attempt,journal
from audit import lines,path_for,trace_for,price
from replication import BATCHES,FROZEN,DEV,check_plan,history,INPUT,read,save,need,digest
from verify import sha

STAGE=DEV[-1]
FOLDER=BATCHES/STAGE
RUNS=FOLDER/"runs"
ARCHIVE=FOLDER/"incomplete.json"


def state():
    need(not any((FOLDER/f).exists() for f in ("scored.json","references.jsonl","reviews","blind",
             "draft-private","runs/complete.json","runs/.runner-active")),"Incomplete study must stay ungraded")
    need(not any((BATCHES/name).exists() for name in ("validation","confirmation")),"Reserved holdouts must remain closed")
    return read(FOLDER/"plan.json")


def close():
    plan=state()
    need(plan==check_plan(STAGE,history(STAGE,True),True),"Unfrozen plan")
    protocol=read(FOLDER/"protocol.json")
    questions=INPUT["read_questions"](FOLDER/"questions.jsonl")
    need(digest(FOLDER/"questions.jsonl")==plan["questionSha256"] and
         {k:v for k,v in read(RUNS/"manifest.json").items() if k!="startedAt"}==plan and
         not (RUNS/"interrupted.jsonl").exists(),"Changed inputs or unmatched gap")
    starts=lines(RUNS/"dispatches.jsonl")
    ends=lines(RUNS/"requests.jsonl")
    paid=journal(starts,ends,protocol)
    attempts=[]
    need({d.name for d in (RUNS/"attempts").iterdir()}<={t["id"] for t in plan["schedule"]},"Unplanned trials")
    for t in plan["schedule"]:
        path=path_for(RUNS,t)
        for folder in (RUNS/"attempts"/t["id"]).glob("attempt-*"):
            live=path.exists() and path.samefile(path_for(folder,t))
            if live:
                need(trace_for(folder,t).samefile(trace_for(RUNS,t)),"Trace mismatch")
            else:
                reason=read(path_for(folder,t))["end_reason"]
                need(reason["error"]["message"]=="Flash spending threshold reached","Unexpected failure")
            charges=paid.pop(t["id"]+"/"+folder.name,{})
            attempts.append(charged_attempt(folder,t,questions[t["queryId"]]["query"],live,charges))
    need(not paid and len(starts)==len(ends)==sum(x["requests"] for x in attempts),"Unassigned expense")
    known=round(fsum(x["estimatedCny"] for x in ends),8)
    failed=round(fsum(x["cny"] for x in attempts if not x["published"]),8)
    save(ARCHIVE,{"closed":False,"graded":False,"adopted":False,
        "decision":"Stop. No selection, validation, or test in this study. No answer keys requested.",
        "reason":"Development dispatch threshold. The final simultaneous requests were already in flight.",
        "planSha256":digest(FOLDER/"plan.json"),"dispatchSha256":digest(RUNS/"dispatches.jsonl"),
        "ledgerSha256":digest(RUNS/"requests.jsonl"),"httpAttempts":len(ends),"unpriced":0,
        "knownCny":known,"failedCny":failed,"stopCny":plan["flashStopCny"],
        "inFlightOverrunCny":round(known-plan["flashStopCny"],8),"attempts":attempts})


def verify():
    plan=state()
    info=read(ARCHIVE)
    attempts=info["attempts"]
    ids={t["id"] for t in plan["schedule"]}
    published={x["trial"] for x in attempts if x["published"]}
    pairs=sum(q+"-A-1" in published and q+"-C-1" in published for q in plan["split"]["dev"])
    need(info["planSha256"]==digest(FOLDER/"plan.json") and sha(info["ledgerSha256"]) and sha(info["dispatchSha256"])
         and not any(info[k] for k in ("closed","graded","adopted","unpriced"))
         and Counter(x["status"] for x in attempts)=={"completed":27,"failed":3}
         and len(set(x["trial"] for x in attempts))==len(attempts)==30
         and published<={x["trial"] for x in attempts}<=ids and len(ids)==32 and len(published)==27 and pairs==13
         and all(price(x)==x["cny"] and 0<=x["cachedInputTokens"]<=x["inputTokens"]
                 and x["published"]==(x["status"]=="completed") and sha(x["traceSha256"]) and sha(x["resultSha256"])
                 for x in attempts)
         and sum(x["requests"] for x in attempts)==info["httpAttempts"]==729
         and info["knownCny"]==round(fsum(x["cny"] for x in attempts),8)
         and info["failedCny"]==round(fsum(x["cny"] for x in attempts if not x["published"]),8)
         and info["stopCny"]==plan["flashStopCny"] and 0<info["inFlightOverrunCny"]==
             round(info["knownCny"]-info["stopCny"],8)<.01,"Inconsistent incomplete study")
    prior=list(history(STAGE).values())
    need(len(prior)==3 and not any(x["qualified"] for x in prior),"Earlier eligible candidate")
    low=round(fsum(read(BATCHES/name/"closure.json")["cny"] for name in DEV[:3])+info["knownCny"],8)
    high=round(fsum(x["spendUpperCny"] for x in prior)+info["knownCny"],8)
    need(round(high-info["inFlightOverrunCny"],8)==read(FROZEN)["budget"]["devLimit"],"Wrong cap")
    print("Closed development at",len(published),"/",len(ids),"answers,",pairs,"pairs. No grades for dev4.",
          "All development",low,"to",high,"CNY. Failed trials",info["failedCny"])
    return low,high


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("--close",action="store_true")
    a=p.parse_args()
    if a.close:
        close()
    verify()
