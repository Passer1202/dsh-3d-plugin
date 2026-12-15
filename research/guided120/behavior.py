"""Mechanism checks for the tested branch. No reference answers or grading calls.

Compare the bytes of each raw tool result with the text actually retained in
the native DSH session after the tool hook. Do not equate these bytes to billed
tokens. The model-body replay independently checks all subsequent requests.
"""
import argparse
from collections import Counter
import json

from audit_run import BASE, BILL, RUNS, REPLAY, lock, digest, read, save, need, lines, path_for, trace_for, check_coverage

TARGET = BASE/"behavior.json"
REASONS = {"low-novelty","search-without-read","late-unread-lead","late-convergence"}
FIELDS = ("rawBytes","visibleBytes","changedTools","omittedSections","rereadReferences",
          "zeroSearch","earlyRefusal","offers","openedWithinTwo","firstStep","notices")


def text(blocks):
    return "".join(b["text"] for b in blocks if b["type"]=="text")


def trace_metrics(record,events):
    native = [e["data"]["message"] for e in record["session_log"] if e["type"]=="tool/result"]
    raw = [e for e in events if e["type"]=="tool"]
    need(len(native)==len(raw), "Tool/result event coverage")
    row = {k:0 for k in FIELDS}
    for old,new in zip(raw,native):
        need(old["callId"]==new["toolCallId"], "Changed tool order")
        original, rendered = text(old["content"]),text(new["content"])
        row["rawBytes"] += len(original.encode("utf8"))
        row["visibleBytes"] += len(rendered.encode("utf8"))
        row["changedTools"] += int(original!=rendered)
        if old["tool"]=="get_document" and not old["error"] and original!=rendered:
            value = json.loads(rendered) or {}
            row["omittedSections"] += int(bool(value.get("omitted_sections")))
            row["rereadReferences"] += int(value.get("same_body") is True)
    row["zeroSearch"] = sum(e["type"]=="zero_search_guard" for e in events)
    row["earlyRefusal"] = sum(e["type"]=="refusal_guard" for e in events)
    hints, counts, opened = [],Counter(),[]
    for e in events:
        if e["type"]=="usage":
            opened.append(set())
        if e["type"]=="tool" and e["tool"]=="get_document" and not e["error"] and e["result"]:
            opened[-1].add(e["result"]["docid"])
        if e["type"]=="detection" and e.get("reminder"):
            reason = e["candidate"]["reason"]
            need(reason in REASONS, "Unknown reminder reason")
            counts[reason] += 1
            hints.append((len(opened),set(e["candidate"]["unopened"]),e["reminder"]["message"]))
    need([m for _,_,m in hints] == [e["message"] for e in events if e["type"]=="reminder"],
         "Reminder not emitted in native session")
    row["firstStep"] = hints[0][0] if hints else 0
    row["notices"] = len(hints)
    for i, ids, _ in hints:
        need(0<i<len(opened),"Missing next decision")
        if ids:
            row["offers"] += 1
            row["openedWithinTwo"] += int(any(ids & actual for actual in opened[i:i+2]))
    return {**row,"reasons":dict(counts)}


def aggregate(rows,bill):
    need(list(rows)==list(bill["rows"]), "Task coverage drift")
    for q,r in rows.items():
        ref = bill["rows"][q]
        need(set(r)==set(FIELDS)|{"reasons"} and set(r["reasons"])<=REASONS and
             all(type(x) is int and x>=0 for x in [*(r[k] for k in FIELDS),*r["reasons"].values()]) and
             0<=r["openedWithinTwo"]<=r["offers"]<=r["notices"]==sum(r["reasons"].values())==ref["reminders"]
             and r["zeroSearch"]+r["earlyRefusal"]==ref["guardRetries"]
             and r["changedTools"]<=ref["search"]+ref["read"] and
             r["omittedSections"]+r["rereadReferences"]<=ref["read"] and
             r["firstStep"]<ref["requests"] and bool(r["firstStep"])==bool(r["notices"]), "Invalid event counts")
    result = {k:sum(r[k] for r in rows.values()) for k in FIELDS if k!="firstStep"}
    result.update(reasons=dict(sum((Counter(r["reasons"]) for r in rows.values()),Counter())),
                  firstAfter=dict(sorted(Counter(str(r["firstStep"]) for r in rows.values() if r["firstStep"]).items())),
                  notified=sum(bool(r["notices"]) for r in rows.values()),
                  guarded=sum(bool(r["earlyRefusal"]+r["zeroSearch"]) for r in rows.values()),
                  changedQuestions=sum(bool(r["changedTools"]) for r in rows.values()))
    return result


def check(write=False):
    plan,bill = lock(),read(BILL)
    check_coverage(plan,bill,read(REPLAY))
    if write:
        rows = {}
        for t in plan["schedule"]:
            path,trace = path_for(RUNS,t),trace_for(RUNS,t)
            q=t["queryId"]
            need(digest(path)==bill["rows"][q]["resultSha256"] and digest(trace)==bill["rows"][q]["traceSha256"],
                 "Changed source")
            rows[q] = trace_metrics(read(path),lines(trace))
        save(TARGET,{"closureSha256":digest(BILL),"rows":rows,"summary":aggregate(rows,bill)})
    obj = read(TARGET)
    need(obj["closureSha256"]==digest(BILL) and obj["summary"]==aggregate(obj["rows"],bill),
         "Behavior totals do not reproduce")
    return obj["summary"]


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write",action="store_true")
    args = parser.parse_args()
    print(check(args.write))
