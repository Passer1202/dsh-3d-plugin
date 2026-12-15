"""Exploratory evidence analysis, available only after independent grading."""
import argparse
from statistics import fmean
from analyze import BASE, OLD, ARMS, records, need, save, read
from audit_run import BILL, RUNS, PLAN, SCORED, digest, lines, trace_for
from study import EVAL, evidence_path, upstream, scoped_evidence

FILE = BASE/"evidence.json"


def observed(events, labels):
    seen, opened, queries = set(), set(), set()
    stale = repeated = step = offers = leads = 0
    search_hits = set()
    notice_ids = guard_ids = 0
    first = None
    following = []
    for event in events:
        if event["type"]=="usage":
            step += 1
        if event["type"]=="refusal_guard" or (event["type"]=="detection" and event.get("reminder")):
            guard = event["type"]=="refusal_guard"
            listed = event["leads"] if guard else event["candidate"]["unopened"]
            ids = set(listed)
            need(len(ids)==len(listed) and ids <= search_hits-opened, "Lead was absent from prior unread hits")
            if guard:
                guard_ids += len(listed)
                continue
            notice_ids += len(listed)
            if ids:
                offers += 1
            related = ids & labels
            if related:
                leads += 1
                following.append([step,related,False])
        if event["type"]!="tool" or event.get("error"):
            continue
        if event["tool"]=="search":
            query = " ".join(event["arguments"]["query"].casefold().split())
            repeated += int(query in queries)
            queries.add(query)
            batch = {r["docid"] for r in event["result"]}
            search_hits.update(batch)
            stale += int(not batch-seen)
            seen.update(batch)
        elif event["result"]:
            doc = event["result"]["docid"]
            seen.add(doc)
            opened.add(doc)
            for item in following:
                if item[0]<step<=item[0]+2 and doc in item[1]:
                    item[2]=True
        if first is None and labels&seen:
            first = step
    opened_suggestion = sum(r[2] for r in following)
    return {"relevant":len(labels),"retrieved":len(seen&labels),"openedEvidence":len(opened&labels),
            "firstHitAfterDecision":first,"repeatSearches":repeated,"zeroNovelSearches":stale,
            "offers":offers,"offersWithRelevant":leads,"openedRelevantWithinTwo":opened_suggestion,
            "verifiedNoticeIds":notice_ids,"verifiedGuardIds":guard_ids}


def aggregate(data, questions):
    baseline = read(OLD/"diagnostics.json")["questions"]
    need(list(data)==list(questions), "Wrong comparison sample")
    areas = {"A":{q:r["official"] for q,r in baseline.items()},
             "C":{q:r["candidate"] for q,r in baseline.items()},"G":data}
    for q,x in data.items():
        arm = questions[q]["G"]
        need(areas["A"][q]["relevant"]==areas["C"][q]["relevant"]==x["relevant"]>0 and
             0<=x["openedEvidence"]<=x["retrieved"]<=x["relevant"] and
             ((x["firstHitAfterDecision"] is None and not x["retrieved"]) or
              (x["retrieved"]>0 and 0<x["firstHitAfterDecision"]<=arm["requests"])) and
             0<=x["repeatSearches"]<=arm["search"] and 0<=x["zeroNovelSearches"]<=arm["search"] and
             0<=x["openedRelevantWithinTwo"]<=x["offersWithRelevant"]<=x["offers"]<=arm["reminders"]
             and x["verifiedNoticeIds"]>=x["offers"] and x["verifiedGuardIds"]>=0,
             "Evidence or suggestion accounting drift")
    summary = {}
    for a in ARMS:
        group=areas[a]
        summary[a]={"meanRecall":fmean(x["retrieved"]/x["relevant"] for x in group.values()),
                    "openedOne":sum(x["openedEvidence"]>0 for x in group.values()),
                    "readButWrong":sum(bool(x["openedEvidence"]) and not questions[q][a]["correct"]
                                       for q,x in group.items()),
                    "noHit":sum(x["retrieved"]==0 for x in group.values()),
                    "noHitCorrect":sum(x["retrieved"]==0 and questions[q][a]["correct"] for q,x in group.items()),
                    "zeroNovelSearches":sum(x["zeroNovelSearches"] for x in group.values()),
                    "repeatSearches":sum(x["repeatSearches"] for x in group.values())}
    return {"arms":summary,**{k:sum(x[k] for x in data.values()) for k in (
        "offers","offersWithRelevant","openedRelevantWithinTwo","verifiedNoticeIds","verifiedGuardIds")}}


def check(write=False):
    questions = records()
    bill, plan = read(BILL),read(PLAN)
    if write:
        source=evidence_path(upstream(),read(EVAL/"split.json"))
        labels=scoped_evidence(source,plan["ids"])
        data={}
        for t in plan["schedule"]:
            q = t["queryId"]
            trace=trace_for(RUNS,t)
            need(digest(trace)==bill["rows"][q]["traceSha256"], "Changed trace")
            data[q] = observed(lines(trace),labels[q])
        save(FILE,{"scoredSha256":digest(SCORED),"sourceGitBlob":read(EVAL/"split.json")["source_git_blob"],
                   "rows":data,"summary":aggregate(data,questions)})
    audit=read(FILE)
    need(audit["scoredSha256"]==digest(SCORED) and
         audit["sourceGitBlob"]==read(EVAL/"split.json")["source_git_blob"] and
         audit["summary"]==aggregate(audit["rows"],questions), "Evidence exhibit drift")
    return audit["summary"]


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write",action="store_true")
    print(check(parser.parse_args().write))
