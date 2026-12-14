"""Audit the stopped transfer without preparing references or votes."""
from argparse import ArgumentParser
from math import fsum
import json
import subprocess

from incident import CONTROL, FOLDER, RUNS, SNAPSHOT, gap, CAP, RESERVE
from study import ROOT, digest, need, read, save, check_design
from accounting import journal, FIELDS
from audit import lines, path_for, trace_for, price
from verify_stages import check_inputs

PARTIAL=FOLDER/"incomplete.json"


def partial(node):
    p,plan,ids=check_inputs(check_design(True),"transfer2",FOLDER,None,True)
    lock=read(CONTROL)
    need(not any((FOLDER/name).exists() for name in
         ("references.jsonl","reviews","scored.json","blind","runs/complete.json","runs/.runner-active")),
         "The incomplete batch must remain ungraded")
    need(digest(SNAPSHOT)==lock["snapshotSha256"] and all(digest(FOLDER/f)==h for f,h in read(SNAPSHOT).items()),
         "Changed snapshot")
    missing,prior,known=gap(lines(RUNS/"dispatches.jsonl"),lines(RUNS/"requests.jsonl"),p)
    new=lines(RUNS/"requests-2.jsonl")
    current=journal(lines(RUNS/"dispatches-2.jsonl"),new,{**p,"flashStopCny":float(CAP)})
    charges=[s for segment in (prior,current) for g in segment.values() for s in g]
    need(len(charges)==len(set(charges)) and not prior.keys()&current.keys() and
         not any(a.split("/")[0] in lock["retained"] for a in current),"Duplicate charge or redrawn task")
    paid={**prior,**current}
    attempts=[]
    completed={q:set() for q in ids}
    for t in plan["schedule"]:
        tid,q=t["id"],t["queryId"]
        final=path_for(RUNS,t)
        for folder in sorted((RUNS/"attempts"/tid).glob("attempt-*")):
            ref=tid+"/"+folder.name
            path=path_for(folder,t)
            live=path.exists() and final.exists() and path.samefile(final)
            if live:
                need(trace_for(folder,t).samefile(trace_for(RUNS,t)) and t["condition"] not in completed[q],
                     "Trace coverage")
                completed[q].add(t["condition"])
            charge=paid.pop(ref,{})
            usage={k:sum(v[k] for v in charge.values()) for k in FIELDS}
            need(read(path)["status"] in (("completed","budget_exhausted") if live else ("failed","timeout")),
                 "Unexpected publication")
            attempts.append({"trial":tid,"published":live,"knownCny":price(usage),"knownRequests":len(charge),
                             "missingReceipts":int(ref==missing["attempt"]),"sha256":digest(path),**usage})
    extra=round(fsum(v["estimatedCny"] for v in new),8)
    total=round(extra+known,8)
    need(not paid and total+float(RESERVE)<p["flashStopCny"] and
         round(fsum(x["knownCny"] for x in attempts),8)==total,"Spend drift")
    proof=json.loads(subprocess.check_output([node,"research/flash1214/prefix_check.mjs"],cwd=ROOT))
    save(PARTIAL,{"state":"Incomplete and ungraded. No adoption, validation or confirmation in this study.",
          "stop":"Supplement reached its pre-dispatch threshold. All in-flight charges included.",
          "incidentSha256":digest(CONTROL),"newDispatchSha256":digest(RUNS/"dispatches-2.jsonl"),
          "newLedgerSha256":digest(RUNS/"requests-2.jsonl"),"httpAttempts":len(new)+163,
          "knownCny":total,"continuationKnownCny":extra,"missingReceiptCny":None,
          "withMaximumContextReserveCny":round(total+float(RESERVE),8),
          "knownFailedAttemptCny":round(fsum(x["knownCny"] for x in attempts if not x["published"]),8),
          "published":sum(map(len,completed.values())),"pairs":sum(len(g)==2 for g in completed.values()),
          "prefixReproduction":proof,"attempts":attempts})
    verify()


def verify():
    old=read(CONTROL)
    result=read(PARTIAL)
    attempts=result["attempts"]
    published={x["trial"] for x in attempts if x["published"]}
    need(result["incidentSha256"]==digest(CONTROL) and result["missingReceiptCny"] is None
         and sum(x["missingReceipts"] for x in attempts)==1
         and all(price(x)==x["knownCny"] and 0<=x["cachedInputTokens"]<=x["inputTokens"] for x in attempts)
         and result["knownCny"]==round(fsum(x["knownCny"] for x in attempts),8)
         and result["knownFailedAttemptCny"]==round(fsum(x["knownCny"] for x in attempts if not x["published"]),8)
         and result["published"]==len(published)==14 and set(old["retained"])<=published
         and result["pairs"]==sum(q+"-A-1" in published and q+"-C-1" in published
                                  for q in read(FOLDER/"plan.json")["split"]["dev"])==6
         and result["httpAttempts"]==sum(x["knownRequests"]+x["missingReceipts"] for x in attempts)
         and result["withMaximumContextReserveCny"]==round(result["knownCny"]+float(RESERVE),8)<3.5
         and not (FOLDER/"scored.json").exists(),"Inconsistent incomplete study")
    print("Stopped transfer verified:",result["published"],"of 24 trials,",result["knownCny"],
          "CNY + 1 missing charge. No grading.")


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--node",help="Private closure with prefix reproduction against local BM25")
    args=parser.parse_args()
    if args.node:
        partial(args.node)
    else:
        verify()
