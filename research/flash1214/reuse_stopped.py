"""Post-stop descriptive analysis. Never a qualification record or a paid continuation."""
from argparse import ArgumentParser
from collections import defaultdict
from math import fsum

import close_replication as stopped
import stop_transfer as earlier
from study import (read,save,digest,need,json_lines,INPUT,EVAL,upstream,evidence_path,scoped_evidence)
from audit import lines,trace_for,path_for,amounts,check_attempt
from grade import references,review_outputs
from summarize import measurements
from verify import sha,check_value

BASE=stopped.BATCHES.parent/"completed-only"
PRIVATE=BASE/"local"
SOURCES={"transfer2":earlier.FOLDER,"dev4":stopped.FOLDER}
REPORT=BASE/"diagnostics.json"


def published(path):
    """Both original studies must already be closed, with no possible continuation in this analysis."""
    plan=read(path/"plan.json")
    ledger=read(path/"incomplete.json")
    need(all(not (path/p).exists() for p in ("references.jsonl","reviews","scored.json",
         "runs/complete.json","runs/.runner-active")),"Unexpected review or paid run")
    paid={a["trial"]:a for a in ledger["attempts"] if a["published"]}
    rows={}
    for trial in plan["schedule"]:
        tid=trial["id"]
        source=path_for(path/"runs",trial)
        need(source.exists()==(tid in paid),"Missing completed attempt")
        if tid not in paid:
            continue
        entry=paid[tid]
        need(digest(source)==entry.get("resultSha256",entry.get("sha256")),"Archived answer changed")
        if "traceSha256" in entry:
            need(digest(trace_for(path/"runs",trial))==entry["traceSha256"],"Trace drift")
        rows[tid]=trial
    need(len(rows)==len(paid) and digest(path/"questions.jsonl")==plan["questionSha256"],"Coverage drift")
    return rows


def select():
    earlier.verify()
    stopped.verify()
    trials={key:published(p) for key,p in SOURCES.items()}
    need([len(x) for x in trials.values()]==[14,27],"Wrong publication counts")
    return trials


def subset(path,trials):
    source=INPUT["read_questions"](path/"questions.jsonl")
    ids={r["queryId"] for r in trials.values()}
    chosen={q:r for q,r in source.items() if q in ids}
    target=PRIVATE/path.name
    origin=read(path/"question-provenance.json")
    for shard in origin["shards"]:
        shard["selectedQuestionIds"]=[q for q in shard["selectedQuestionIds"] if q in chosen]
    save(target/"questions.jsonl",json_lines(chosen.values()))
    save(target/"question-provenance.json",{"questionSha256":digest(target/"questions.jsonl"),
         "shards":origin["shards"]})
    return chosen


def initial(record,events):
    """Only a completed first pass inside a published trial is a supplement."""
    starts=[i for i,e in enumerate(events) if e["type"]=="recovery_start"]
    if not starts:
        return None
    need(len(starts)==1,"More than one draft boundary")
    i=starts[0]
    k=events[i]["previousSteps"]
    messages=[e["data"]["message"]["content"] for e in record["session_log"] if e["type"]=="assistant/message"]
    need(0<k<len(messages)==record["steps"] and k==sum(e["type"]=="usage" for e in events[:i]),
         "Draft boundary")
    blocks=messages[k-1]
    answer="".join(b["text"] for b in blocks if b["type"]=="text")
    need(answer.strip() and not any(b["type"]=="tool-call" for b in blocks),"Missing finished draft")
    extra=amounts([e for e in events[i:] if e["type"]=="usage"])
    return answer,extra


def review(collect):
    trials=select()
    questions,refs,answers,raw={},{},{},{}
    for name,path in SOURCES.items():
        chosen=subset(path,trials[name])
        need(not questions.keys()&chosen.keys(),"Stopped study overlap")
        questions.update(chosen)
        for tid,t in trials[name].items():
            q=t["queryId"]
            rec=check_attempt(path/"runs",t,chosen[q]["query"])
            events=lines(trace_for(path/"runs",t))
            draft=initial(rec,events) if t["condition"]=="C" else None
            raw[tid]=(rec,events,draft)
            if rec["status"]=="completed":
                answers[tid]=rec["result"][0]["output"]
            if draft:
                answers[q+"-P-1"]=draft[0]
    need(len(questions)==22 and len(raw)==41,"Unexpected completed sample")
    # Only IDs with at least one sealed response are allowed. Keep the original
    # cohort directories unaltered and separate from all post-stop grading.
    for name,path in SOURCES.items():
        chosen=INPUT["read_questions"](PRIVATE/name/"questions.jsonl")
        pin=read(path/"protocol.json")["datasetRevision"]
        refs.update(references(chosen,pin,PRIVATE/name))
    need(refs.keys()==questions.keys(),"Reference subset mismatch")
    save(PRIVATE/"references.jsonl",json_lines(dict(query_id=q,answer=v) for q,v in refs.items()))
    result=review_outputs(PRIVATE,questions,answers,refs,collect)
    print("Post-stop only.",len(questions),"questions,",len(raw),"published responses,",
          sum(x[2] is not None for x in raw.values()),"first drafts. Zero new agent calls.")
    if collect:
        report(trials,raw,*result)


def charges(path):
    ledger=read(path/"incomplete.json")
    costs=defaultdict(list)
    for attempt in ledger["attempts"]:
        costs[attempt["trial"]].append(attempt)
    result={}
    for tid,attempts in costs.items():
        def fee(rows):
            return round(fsum(r.get("knownCny",r.get("cny")) for r in rows),8)
        live=[r for r in attempts if r["published"]]
        need(len(live)<=1,"Duplicate answer")
        result[tid]={"published":bool(live),"answerCny":fee(live),"knownCny":fee(attempts),
                     "failedCny":fee([r for r in attempts if not r["published"]]),
                     "unpriced":sum(r.get("missingReceipts",0) for r in attempts)}
    return result


def total(items):
    return round(fsum(items),8)


def group(rows):
    correct=[x for x in rows if x["correct"]]
    return {"n":len(rows),"correct":len(correct),
          "meanStepsCorrect":sum(x["requests"] for x in correct)/len(correct) if correct else None,
          "noEvidence":sum(x["retrieved"]==0 for x in rows),
          "readHit":sum(x["opened"]>0 for x in rows),
          "knownCny":total(x["knownCny"] for x in rows),"answerCny":total(x["answerCny"] for x in rows),
          "failedCny":total(x["failedCny"] for x in rows),
          **{k:sum(x[k] for x in rows) for k in ("unpriced","requests","search","read","autoRead","autoSearch","reminders")},
          "meanSeconds":fsum(x["elapsedMs"] for x in rows)/len(rows)/1000 if rows else None}


def summarize(rows,costs):
    paired=[r for r in rows.values() if len(r)==2]
    alone=[r for r in rows.values() if len(r)==1]
    full={side:group([r[side] for r in paired]) for side in "AC"}
    singles={side:group([r[side] for r in alone if side in r]) for side in "AC"}
    a,c=full["A"],full["C"]
    need(not a["unpriced"] and not c["unpriced"],"Cost comparison lacks a paired receipt")
    drafts=[r["C"] for r in rows.values() if "C" in r and r["C"]["recovery"]]
    return {"paired":full,"singles":singles,"completePairs":len(paired),
         "COnlyCorrect":sum(r["C"]["correct"] and not r["A"]["correct"] for r in paired),
         "AOnlyCorrect":sum(r["A"]["correct"] and not r["C"]["correct"] for r in paired),
         "cheaper":sum(r["C"]["knownCny"]<r["A"]["knownCny"] for r in paired),
         "pairedSaving":1-c["knownCny"]/a["knownCny"],
         "pairedSavingWithoutFailedAttempts":1-c["answerCny"]/a["answerCny"],
         "unpublishedAttemptsKnownCny":total(x["failedCny"] for x in costs.values()),
         "unmatchedAttemptsKnownCny":total(x["knownCny"] for x in costs.values() if not x["published"]),
         "overallKnownCny":total(x["knownCny"] for x in costs.values()),
         "overallUnpriced":sum(x["unpriced"] for x in costs.values()),
         "recoveryAllPublishedC":{"n":len(drafts),
           "knownAdditionalCny":total(r["extraCny"] for r in drafts),
           "extraSteps":sum(r["extraSteps"] for r in drafts),
           "fixed":sum(r["correct"] and not r["draftCorrect"] for r in drafts),
           "regressed":sum(r["draftCorrect"] and not r["correct"] for r in drafts)}}


def report(trials,raw,votes,receipt):
    result={"developmentOnly":True,"adoptionAllowed":False,"providerRequests":0,
        "note":"Post-stop analysis of completed responses only. The two studies had different candidates. "
               "No pooling, missing-as-wrong, or inference on all scheduled tasks. Missingness depends on cost "
               "and duration. Pair fees include failed attempts attached to paired trials. Unmatched costs "
               "and the unpriced receipt are reported separately. Draft review uses the same blinded pool.",
        "review":receipt,"sources":{}}
    for name,path in SOURCES.items():
        costs=charges(path)
        ids={t["queryId"] for t in trials[name].values()}
        labels=scoped_evidence(evidence_path(upstream(),read(EVAL/"split.json")),ids)
        rows={}
        for tid,t in trials[name].items():
            q=t["queryId"]
            rec,events,draft=raw[tid]
            x=measurements(rec,events,votes.get(tid,False),labels[q])
            need(x.pop("cny")==costs[tid]["answerCny"],"Unmatched charge")
            opened={e["result"]["docid"] for e in events if e["type"]=="tool" and not e["error"]
                    and e["tool"]=="get_document" and e.get("result")}
            x.update(costs[tid],opened=len(opened&labels[q]),draftCorrect=votes[q+"-P-1"] if draft else None,
                     extraCny=draft[1]["cny"] if draft else 0,extraSteps=draft[1]["requests"] if draft else 0)
            rows.setdefault(q,{})[t["condition"]]=x
        result["sources"][name]={"hashes":{f:digest(path/f) for f in ("incomplete.json","plan.json","protocol.json")},
           "profile":read(path/"plan.json")["config"]["detector"]["flashProfile"],
           "summary":summarize(rows,costs),"questions":rows}
    save(REPORT,result)
    verify()


def verify():
    earlier.verify()
    stopped.verify()
    data=read(REPORT)
    need(data["developmentOnly"] is True and data["adoptionAllowed"] is False and data["providerRequests"]==0
         and data["sources"].keys()==SOURCES.keys(),"Not a diagnostic report")
    review=data["review"]
    count=0
    for name,path in SOURCES.items():
        body=data["sources"][name]
        costs=charges(path)
        rows=body["questions"]
        need(body["hashes"]=={f:digest(path/f) for f in ("incomplete.json","plan.json","protocol.json")} and
             body["profile"]==read(path/"plan.json")["config"]["detector"]["flashProfile"] and
             {q+"-"+side+"-1" for q,r in rows.items() for side in r}=={tid for tid,v in costs.items() if v["published"]},
             "Changed study or incomplete inclusion")
        for q,r in rows.items():
            for side,x in r.items():
                tid=q+"-"+side+"-1"
                need(costs[tid].items()<=x.items() and type(x["correct"]) is bool
                     and x["status"] in {"completed","budget_exhausted"} and (not x["correct"] or x["status"]=="completed")
                     and 0<=x["opened"]<=x["retrieved"]<=x["relevant"] and 0<=x["extraSteps"]<x["requests"]<=100
                     and 0<=x["extraCny"]<=x["answerCny"] and x["recovery"]==int(type(x["draftCorrect"]) is bool)
                     and (not x["recovery"] or side=="C"),"Bad diagnostic observation")
                count+=int(x["status"]=="completed")+x["recovery"]
        s=summarize(rows,costs)
        check_value(s,body["summary"],"stopped diagnostic")
        need(s["overallKnownCny"]==read(path/"incomplete.json")["knownCny"],"Cost drift")
        print(name,s["completePairs"],"pairs",[(k,v["correct"],v["knownCny"]) for k,v in s["paired"].items()],
              "paired saving",s["pairedSaving"],"unpaired",[(k,v["n"],v["correct"]) for k,v in s["singles"].items()],
              "rechecks",s["recoveryAllPublishedC"])
    need(count==review["outputs"] and 0<=review["adjudications"]<=review["unique"]<=count
         and all(sha(v) for v in review["hashes"].values()) and
         all("reviews/review-"+i+"/votes.jsonl" in review["hashes"] for i in ("1","2")),"Incomplete review")


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("action",choices=["check","prepare","collect","verify"])
    opt=p.parse_args()
    if opt.action=="verify":
        verify()
    elif opt.action=="check":
        print({name:len(group) for name,group in select().items()})
    else:
        review(opt.action=="collect")
