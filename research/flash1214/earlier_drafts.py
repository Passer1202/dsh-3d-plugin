"""Independently score all remaining completed drafts from dev1 and dev2, offline."""
from argparse import ArgumentParser
from hashlib import sha256
from audit import lines, trace_for, path_for
from grade import review_outputs
from replication import BATCHES,need,read,digest,save,json_lines
from reuse_stopped import BASE,initial,total
from verify import sha,check_value

PRIVATE=BASE/"earlier-private"
REPORT=BASE/"earlier-drafts.json"
STAGES=("dev1","dev2")


def aggregate(rows,diagnostics):
    data=diagnostics["questions"]
    need(rows.keys()=={q for q,r in data.items() if r["candidate"]["recovery"]},"Missing draft")
    for q,x in rows.items():
        final=data[q]["candidate"]
        need(type(x["correct"]) is bool and 0<x["steps"]<final["requests"] and
             0<x["extraCny"]<=final["cny"] and x["extraCny"]<=x["extraUpperCny"]<=final["upperCny"],
             "Incorrect fee, steps, or draft")
    fixed=sum(not x["correct"] and data[q]["candidate"]["correct"] for q,x in rows.items())
    regressed=sum(x["correct"] and not data[q]["candidate"]["correct"] for q,x in rows.items())
    return {"reopened":len(rows),"fixed":fixed,"regressed":regressed,
            "priorCorrect":diagnostics["arms"]["candidate"]["correct"]-fixed+regressed,
            "extraCny":total(r["extraCny"] for r in rows.values()),
            "extraUpperCny":total(r["extraUpperCny"] for r in rows.values()),
            "extraSteps":sum(r["steps"] for r in rows.values())}


def review(collect):
    answers,refs,rows={},{},{}
    for name in STAGES:
        p=BATCHES/name
        score=read(p/"scored.json")
        proof=read(p/"reproduced.json")
        ledger=read(p/"closure.json")
        need(ledger["complete"] and score["closed"] and proof["trialCount"]==len(ledger["trials"]) and
             digest(p/"references.jsonl")==score["review"]["hashes"]["references.jsonl"] and
             digest(p/"runs/requests.jsonl")==proof["ledgerSha256"]==ledger["ledgerSha256"] and
             not (p/"runs/.runner-active").exists(),"Expected completed, graded and reproduced cohort")
        refsById={r["query_id"]:r for r in lines(p/"references.jsonl")}
        extras={r["responseIdSha256"]:r["extraChargeUpperCny"] for r in lines(p/"runs/requests.jsonl")
                if "extraChargeUpperCny" in r}
        rows[name]={}
        for t in read(p/"plan.json")["schedule"]:
            if t["condition"]!="C":
                continue
            q=t["queryId"]
            match=[a for a in ledger["attempts"] if a["trial"]==t["id"] and a["published"]]
            tr,rec=trace_for(p/"runs",t),path_for(p/"runs",t)
            need(len(match)==1 and digest(tr)==match[0]["traceSha256"] and digest(rec)==match[0]["resultSha256"],
                 "Changed record")
            saved=read(rec)
            draft=initial(saved,lines(tr))
            if draft is None:
                continue
            text,extra=draft
            need(saved["status"]=="completed" and text!=saved["result"][0]["output"] and
                 q not in refs,"Previously judged or duplicated text")
            refs[q]=refsById[q]
            answers[q+"-P-1"]=text
            reserve=total(extras.get(sha256(u["responseId"].encode()).hexdigest(),0)
                          for u in saved["usage"][-extra["requests"]:])
            rows[name][q]={"steps":extra["requests"],"extraCny":extra["cny"],
                           "extraUpperCny":round(extra["cny"]+reserve,8)}
    save(PRIVATE/"references.jsonl",json_lines(refs.values()))
    result=review_outputs(PRIVATE,refs,answers,{q:r["answer"] for q,r in refs.items()},collect)
    if collect:
        verdicts,receipt=result
        summary={}
        for name,stage in rows.items():
            for q,r in stage.items():
                r["correct"]=verdicts[q+"-P-1"]
            summary[name]=aggregate(stage,read(BATCHES/name/"diagnostics.json"))
        save(REPORT,{"developmentOnly":True,"newAgentRequests":0,"review":receipt,"rows":rows,"summary":summary,
             "hashes":{n:digest(BATCHES/n/"diagnostics.json") for n in STAGES}})
        verify()


def verify():
    public=read(REPORT)
    need(public["developmentOnly"] and public["newAgentRequests"]==0 and
         public["rows"].keys()==set(STAGES) and public["hashes"]=={n:digest(BATCHES/n/"diagnostics.json") for n in STAGES},
         "Wrong draft set")
    receipt=public["review"]
    need(receipt["outputs"]==receipt["unique"]==sum(map(len,public["rows"].values())) and
         0<=receipt["adjudications"]<=receipt["outputs"] and all(sha(h) for h in receipt["hashes"].values()) and
         all("reviews/review-"+i+"/votes.jsonl" in receipt["hashes"] for i in ("1","2")),"Missing draft review")
    for name in STAGES:
        summary=aggregate(public["rows"][name],read(BATCHES/name/"diagnostics.json"))
        check_value(summary,public["summary"][name],"drafts")
        print(name,summary)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("action",choices=["prepare","collect","verify"])
    args=p.parse_args()
    if args.action=="verify":
        verify()
    else:
        review(args.action=="collect")
