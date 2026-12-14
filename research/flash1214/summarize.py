"""Reconcile the pilot and publish only non-text, trial-level measurements."""
import argparse
from study import EVAL, OUT, check_design, digest, evidence_path, need, read, save, upstream
from audit import RUNS, amounts, lines, path_for, trace_for
from grade import review
from statistics_paired import arm, matched


def measurements(record, events, correct, labels, prefix=False):
    if prefix:
        idx = next((i for i,e in enumerate(events) if e["type"]=="recovery_start"),len(events))
        events = events[:idx]
    tools = [e for e in events if e["type"]=="tool"]
    results = set()
    for e in tools:
        if e.get("error"):
            raise ValueError("Tool failure")
        for r in (e["result"] if e["tool"]=="search" else [e["result"]]):
            if r:
                results.add(r["docid"])
    usage = amounts([e for e in events if e["type"]=="usage"])
    if not prefix:
        need(results==set(record["retrieved_docids"]) and len(tools)==sum(record["tool_call_counts"].values())
             and record["steps"]==usage["requests"], "Published counts changed")
    return {"correct":correct, "status":"completed" if prefix and usage["requests"]<record["steps"] else record["status"],
            "elapsedMs":None if prefix else record["elapsed_ms"],
            "relevant":len(labels),"retrieved":len(results&labels),
            "search":sum(e["tool"]=="search" for e in tools),"read":sum(e["tool"]=="get_document" for e in tools),
            "reminders":sum(e["type"]=="reminder" for e in events),"recovery":sum(e["type"]=="recovery_start" for e in events),
            "followup":sum(e["type"]=="followup_start" for e in events),
            "autoSearch":sum(e.get("source")=="pivot" for e in tools),
            "autoRead":sum(e.get("source") in ("preview","focused") for e in tools),
            "focused":sum(e.get("source")=="focused" for e in tools), **usage}


def summarize(rows):
    totals = {k:arm([r[k] for r in rows.values()]) for k in ("official","initial","full")}
    results = {k:matched(rows,k) for k in ("initial","full")}
    assessment = {"pilotOnly":True,"roomToDevelop":len(rows)-totals["official"]["correct"]>=2 or results["full"]["screenOnly"],
                  "sameNoReminder":sum(r["noReminderSameInput"] for r in rows.values()),
                  "extraRecoveryCny":round(totals["full"]["cny"]-totals["initial"]["cny"],8),
                  "correctedByRecovery":[q for q,r in rows.items() if not r["initial"]["correct"] and r["full"]["correct"]],
                  "lostToRecovery":[q for q,r in rows.items() if r["initial"]["correct"] and not r["full"]["correct"]]}
    return {"assessment":assessment, "arms":totals, "vsOfficial":results}


def main(node):
    votes, receipt = review(node,True)
    design=check_design(True)
    replay=read(OUT/"replay.json")["results"]
    ids=design["cohorts"]["pilot"]
    labels={q:set() for q in ids}
    for line in evidence_path(upstream(),read(EVAL/"split.json")).read_text().splitlines():
        q, _, doc, rel = line.split()
        if q in labels and float(rel)>0:
            labels[q].add(doc)
    rows={q:{} for q in ids}
    for trial in read(OUT/"plan.json")["schedule"]:
        q,tid=trial["queryId"],trial["id"]
        record = read(path_for(RUNS,trial))
        events = lines(trace_for(RUNS,trial))
        check=replay[tid]
        if trial["condition"]=="A":
            rows[q]["noReminderSameInput"]=check["full"]==check["ablation"]
            rows[q]["official"]=measurements(record,events,votes.get(tid,False),labels[q])
        else:
            rows[q]["full"]=measurements(record,events,votes.get(tid,False),labels[q])
            rows[q]["initial"]=measurements(record,events,votes.get(f"{q}-P-1",False),labels[q],True)
            need(rows[q]["initial"]["requests"]==check["ablation"]["matched"],"Abbreviated prefix")
    analysis=summarize(rows)
    names=("protocol-study.json","protocol.json","plan.json","question-provenance.json","closure.json","replay.json")
    save(OUT/"analysis.json", {"model":design["documentedVersion"], "questions":rows, **analysis,
                               "review":{**design["review"],**receipt}, "hashes":{k:digest(OUT/k) for k in names}})
    for k,v in analysis.items():
        print(k,v)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node",default="node")
    main(parser.parse_args().node)
