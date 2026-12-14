"""Supplement only. Measure the value of the conditional second pass without resampling."""
from argparse import ArgumentParser
from hashlib import sha256
from math import fsum

from audit import amounts, lines, path_for, trace_for
from grade import review_outputs
from replication import (BATCHES, PHASES, INPUT, need, digest, save, read, check_plan, history,
                         json_lines, reconcile, upstream, evidence_path, EVAL, scoped_evidence)
from verify import check_value, sha


def extract(record, events, extras, labels):
    """Extract the first completed answer, before any new local evidence or decisions."""
    markers=[i for i,e in enumerate(events) if e["type"]=="recovery_start"]
    if not markers:
        return None,None
    need(len(markers)==1,"Expected a single recovery")
    cursor=markers[0]
    steps=events[cursor]["previousSteps"]
    messages=[e["data"]["message"]["content"] for e in record["session_log"] if e["type"]=="assistant/message"]
    need(0<steps<len(messages)==record["steps"] and
         steps==sum(e["type"]=="usage" for e in events[:cursor]),"Ambiguous draft boundary")
    blocks=messages[steps-1]
    text="".join(b["text"] for b in blocks if b["type"]=="text")
    need(text.strip() and not any(b["type"]=="tool-call" for b in blocks),"No completed draft")
    after=events[cursor+1:]
    paid=[e for e in after if e["type"]=="usage"]
    cost=amounts(paid)
    need(cost["requests"]==record["steps"]-steps<=min(12,100-steps),"Unexpected recovery cost")
    reserve=fsum(extras.get(sha256(e["responseId"].encode()).hexdigest(),0) for e in paid)
    sources=[e for e in after if e["type"]=="recovery_sources"]
    need(len(sources)==1,"Missing source packet")
    tools=[e for e in after if e["type"]=="tool" and e.get("source")]
    preview=[e["result"]["docid"] for e in tools if e.get("result")]
    shown=sources[0]["shown"]
    need(len(tools)<=32 and all(e["source"]=="preview" and e["tool"]=="get_document" for e in tools)
         and len(shown)==len(set(shown))==len(preview) and set(shown)==set(preview)
         and len(sources[0]["expanded"])<=6 and set(sources[0]["expanded"])<=set(shown),"Hidden previews")
    before=[e for e in events[:cursor] if e["type"]=="tool" and not e["error"] and e.get("result")]
    seen={h["docid"] for e in before if e["tool"]=="search" for h in e["result"]}
    opened={e["result"]["docid"] for e in before if e["tool"]=="get_document"}
    need(set(shown)<=seen-opened and not any(e.get("source") for e in before),"Outside previous observations")
    return text,{"priorSteps":steps,"additionalSteps":cost["requests"],"knownAdditionalCny":cost["cny"],
                 "upperAdditionalCny":round(cost["cny"]+reserve,8),"previewCalls":len(tools),
                 "previewed":len(shown),"previousReadHit":bool(opened&labels),
                 "unreadHitAvailable":bool((seen-opened)&labels),"previewedHit":bool(set(shown)&labels)}


def metrics(rows,diag):
    all_c=diag["arms"]["candidate"]
    need(set(rows)=={q for q,r in diag["questions"].items() if r["candidate"]["recovery"]},
         "Missing second pass")
    wins=losses=0
    for q,x in rows.items():
        c=diag["questions"][q]["candidate"]
        ceiling=10 if diag.get("profile")=="hypotheses" else 12
        need(type(x["priorCorrect"]) is bool and x["priorSteps"]+x["additionalSteps"]==c["requests"]
             and 0<x["additionalSteps"]<=ceiling and x["priorSteps"]>0 and c["autoRead"]==x["previewCalls"]<=32
             and 0<=x["previewed"]<=x["previewCalls"] and (not x["previewedHit"] or x["unreadHitAvailable"])
             and 0<=x["knownAdditionalCny"]<=x["upperAdditionalCny"]<=c["upperCny"]
             and x["knownAdditionalCny"]<=c["cny"],"Inconsistent additional pass")
        wins+=int(c["correct"] and not x["priorCorrect"])
        losses+=int(x["priorCorrect"] and not c["correct"])
    return {"n":all_c["n"],"reopened":len(rows),"priorCorrectTotal":all_c["correct"]-wins+losses,
            "finalCorrectTotal":all_c["correct"],"fixed":wins,"regressed":losses,
            "sameCorrectness":len(rows)-wins-losses,
            **{k:round(fsum(x[k] for x in rows.values()),8) for k in ("knownAdditionalCny","upperAdditionalCny")},
            **{k:sum(x[k] for x in rows.values()) for k in ("additionalSteps","previewCalls","previewed",
                "previousReadHit","unreadHitAvailable","previewedHit")}}


def process(stage,collect):
    folder=BATCHES/stage
    private=folder/"draft-private"
    score=read(folder/"scored.json")
    diag=read(folder/"diagnostics.json")
    need(score["closed"] and diag["profile"] in ("grounded","hypotheses") and
         diag["scoredSha256"]==digest(folder/"scored.json"),"Only after final grading")
    plan=check_plan(stage,history(stage),True)
    qs=INPUT["read_questions"](folder/"questions.jsonl")
    receipt=reconcile(folder,qs)
    need(receipt["complete"] and digest(folder/"closure.json")==score["evidenceSha256"]["closure.json"]
         and receipt["upperCny"]<=plan["flashStopCny"],"Unclosed paid sample")
    labels=scoped_evidence(evidence_path(upstream(),read(EVAL/"split.json")),qs)
    file=folder/"references.jsonl"
    need(digest(file)==score["review"]["hashes"][file.name],"Reference drift")
    refs={r["query_id"]:r for r in lines(file)}
    extras={r["responseIdSha256"]:r["extraChargeUpperCny"] for r in lines(folder/"runs/requests.jsonl")
            if "extraChargeUpperCny" in r}
    answers,rows={},{}
    for trial in plan["schedule"]:
        if trial["condition"]!="C":
            continue
        q=trial["queryId"]
        record=read(path_for(folder/"runs",trial))
        first,x=extract(record,lines(trace_for(folder/"runs",trial)),extras,labels[q])
        if first is None:
            continue
        rows[q]=x
        if record["status"]=="completed" and first==record["result"][0]["output"]:
            x["priorCorrect"]=diag["questions"][q]["candidate"]["correct"]
        else:
            need(qs[q]["query"]==refs[q]["query"],"Reference mismatch")
            answers[q+"-P-1"]=first
    review=None
    if answers:
        chosen={tid.split("-")[0]:qs[tid.split("-")[0]] for tid in answers}
        save(private/"references.jsonl",json_lines(refs[q] for q in chosen))
        votes=review_outputs(private,chosen,answers,{q:refs[q]["answer"] for q in chosen},collect)
        if collect:
            votes,review=votes
            for tid,v in votes.items():
                rows[tid.split("-")[0]]["priorCorrect"]=v
    if not collect:
        print(stage,len(rows),"reopened,",len(answers),"drafts for independent review")
        return
    proof=read(folder/"reproduced.json")
    need(proof["providerRequests"]==0 and proof["trialCount"]==len(plan["schedule"]) and
         proof["ledgerSha256"]==digest(folder/"runs/requests.jsonl") and
         proof["planSha256"]==digest(folder/"plan.json"),"Run local replay before publishing")
    report={"stage":stage,"scope":"Secondary diagnostic. Same observed first-pass trajectory; compare stopping "
            "at the initial draft to the final answer, scoring changed drafts separately. No additional model "
            "sampling. Extra cost is the second pass of the published trial, including bounded missing receipts. "
            "Document hits signal a labeled source, not the presence of the answer in the excerpt.",
            "hashes":{f:digest(folder/f) for f in ("diagnostics.json","scored.json","reproduced.json")},
            "summary":metrics(rows,diag),"review":review,"questions":rows}
    save(folder/"recovery-analysis.json",report)
    verify(stage)


def verify(stage):
    folder=BATCHES/stage
    report=read(folder/"recovery-analysis.json")
    diag=read(folder/"diagnostics.json")
    need(report["stage"]==stage and diag["profile"] in ("grounded","hypotheses") and
         report["hashes"]=={f:digest(folder/f) for f in ("diagnostics.json","scored.json","reproduced.json")},
         "Wrong recovery evidence")
    rows=report["questions"]
    review=report["review"]
    if review:
        need(0<=review["adjudications"]<=review["outputs"]==review["unique"]<=len(rows)
             and all(sha(v) for v in review["hashes"].values()) and all("reviews/review-"+i+"/votes.jsonl"
                        in review["hashes"] for i in ("1","2")),"Missing draft votes")
    check_value(metrics(rows,diag),report["summary"],"recovery supplement")
    print(stage,report["summary"])


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["prepare","collect","verify"])
    parser.add_argument("stage",choices=PHASES)
    args=parser.parse_args()
    if args.action=="verify":
        verify(args.stage)
    else:
        process(args.stage,args.action=="collect")
