"""Close and reconcile every Flash sampling attempt before any labels are opened."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

from study import CAP, OUT, WORKERS, digest, need, plan_run, read, save
from confirmation import USABLE, verify_completed_run

RUNS = OUT / "runs"
LOCAL = timezone(timedelta(hours=8))


def lines(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def amounts(events):
    fields = ["inputTokens", "cachedInputTokens", "outputTokens"]
    need(all(e["role"] == "agent" and e["type"] == "usage" and e["model"] == "deepseek-flash"
             and all(type(e[k]) is int and e[k] >= 0 for k in fields) and e["inputTokens"] >= e["cachedInputTokens"]
             for e in events), "Unpriced request or changed model")
    usage = {k:sum(e[k] for e in events) for k in fields}
    return {"requests":len(events), **usage, "cny":price(usage)}


def price(usage):
    return (100*usage["inputTokens"] - 98*usage["cachedInputTokens"] + 400*usage["outputTokens"]) / 100_000_000


def ledger(events, rows):
    need(sorted(r["id"] for r in rows) == list(range(1,len(rows)+1)), "Incomplete request IDs")
    expected = {sha256(e["responseId"].encode()).hexdigest(): price(e) for e in events}
    need(len(expected) == len(events) and rows, "Duplicate responses or empty ledger")
    stop, total = None, 0
    for r in rows:
        tm = datetime.fromtimestamp(r["startedAtMs"]/1000, LOCAL)
        need(tm.weekday() >= 5 or not (9 <= tm.hour < 12 or 14 <= tm.hour < 18), "Peak pricing")
        need(r["startedAtMs"] <= r["at"] and 1 <= r["activeAtStart"] <= r["concurrency"] == WORKERS
             and re.fullmatch("[0-9a-f]{64}",r["bodySha256"]), "Invalid attempt receipt")
        charge = r["estimatedCny"]
        need(type(charge) in (float,int) and charge >= 0, "Unknown charge")
        if 200 <= r["status"] < 300 or charge:
            need(expected.pop(r["responseIdSha256"],None) == round(charge,8), "Unmatched charge")
        total += charge
        if stop is None and total >= CAP:
            stop = r["at"]
    need(not expected and (stop is None or all(r["startedAtMs"] <= stop for r in rows)),
         "Unbilled response or overrun beyond in-flight requests")
    return {"requests":len(rows), "http":dict(Counter(str(r["status"]) for r in rows)), "stopReached":stop is not None,
            "totalCny":round(total,8), "inFlightMax":max(r["activeAtStart"] for r in rows),
            "startBeijing":datetime.fromtimestamp(min(r["startedAtMs"] for r in rows)/1000, LOCAL).isoformat(),
            "endBeijing":datetime.fromtimestamp(max(r["at"] for r in rows)/1000, LOCAL).isoformat()}


def path_for(root, trial):
    return root/"repeat-1"/trial["condition"]/(trial["queryId"]+".json")


def trace_for(root, trial):
    return root/"traces"/(trial["id"]+".jsonl")


def invalid_argument(event):
    # Keep a model's own invalid request in the observed trajectory. Redrawing it
    # would give that arm an extra attempt. A local service outage is different.
    return (event.get("error") is True and not event.get("source")
            and event.get("tool") in ("search","get_document")
            and (event.get("failure") or {}).get("message")=="BM25 request failed with HTTP 400"
            and not event.get("result") and not event.get("documents"))


def check_attempt(root, trial, query):
    result, trace = path_for(root,trial), trace_for(root,trial)
    rec = read(result)
    events = lines(trace)
    need(rec["trial_id"] == trial["id"] and rec["query_id"] == trial["queryId"] and rec["repeat"] == 1
         and rec["condition"] == trial["condition"] and events[0]["question"] == query
         and events[0]["trial"] == trial, "Mismatched trial")
    usage = [{k:v for k,v in e.items() if k!="timeMs"} for e in events if e["type"] in ("usage","missing_usage")]
    need(usage == rec["usage"], "Trace not reconciled")
    need(not any(e.get("error") and not invalid_argument(e) for e in events if e["type"]=="tool"),
         "Local tool failure")
    if rec["status"] in USABLE:
        need(len(usage) == rec["steps"] and 0 < rec["steps"] <= 100
             and ((rec["status"]=="completed" and len(rec["result"])==1 and rec["result"][0]["output"].strip())
                  or (rec["status"]=="budget_exhausted" and not rec["result"])), "Unresolved trial")
    return rec


def close(node):
    plan, questions = plan_run(node)
    need(not (RUNS/".runner-active").exists(), "Wait for the runner")
    manifest = read(RUNS/"manifest.json")
    need({k:v for k,v in manifest.items() if k!="startedAt"} == read(OUT/"plan.json"), "Manifest changed")
    scheduled = {t["id"]:t for t in manifest["schedule"]}
    attempts = RUNS/"attempts"
    need({p.name for p in attempts.iterdir()} <= scheduled.keys(), "Unplanned attempts")
    ids, receipts, all_usage, published, skipped = {}, [], [], [], []
    for tid,t in scheduled.items():
        path = path_for(RUNS,t)
        if not path.exists():
            skipped.append(tid)
        linked = 0
        for folder in sorted((attempts/tid).glob("attempt-*")):
            rec = check_attempt(folder,t,questions[t["queryId"]]["query"])
            live = path.exists() and path.samefile(path_for(folder,t))
            need(live == (rec["status"] in USABLE), "Unpublished successful trial")
            if live:
                need(trace_for(folder,t).samefile(trace_for(RUNS,t)), "Trace not linked to trial")
                linked += 1
                ids[tid] = t
                published.extend(rec["usage"])
            all_usage.extend(rec["usage"])
            receipts.append({"trial":tid,"status":rec["status"], "published":live, **amounts(rec["usage"]),
                             "resultSha256":digest(path_for(folder,t)),"traceSha256":digest(trace_for(folder,t))})
        need(linked == int(path.exists()), "Trial coverage mismatch")
    requests = lines(RUNS/"requests.jsonl")
    bill = ledger(all_usage,requests)
    if skipped:
        # Terminal budget censoring is never a full or confirmatory run. No resume after grading.
        need(bill["stopReached"] and not (RUNS/"complete.json").exists() and
             all(r["status"]=="failed" for r in receipts if not r["published"]), "Recover before unblinding")
    else:
        verify_completed_run(RUNS,OUT/"protocol.json",plan,"development")
    pairs = [q for q in questions if all(f"{q}-{s}-1" in ids for s in "AC")]
    need(bill["totalCny"] == amounts(all_usage)["cny"] and not (RUNS/".runner-active").exists(),
         "Unresolved provider usage")
    result = {"planSha256":digest(OUT/"plan.json"), "ledgerSha256":digest(RUNS/"requests.jsonl"),
              "complete":not skipped, "closed":True, "pairs":pairs, "unresolved":skipped,
              "published":amounts(published),"allAttempts":amounts(all_usage), "billing":bill,
              "retries":len(receipts)-len({a["trial"] for a in receipts}), "attempts":receipts,
              "fingerprints":dict(Counter(e.get("systemFingerprint") or "not-reported" for e in all_usage))}
    save(OUT/"closure.json",result)
    print("Closed",len(ids),"of",len(scheduled),"trials,",len(pairs),"pairs.",bill)
    return result, ids, questions
