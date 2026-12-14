"""Reconcile a manually resumed development ablation, then run the frozen analysis.

No sampling or grading here before both journals and the full replay close.
Public verification uses only the non-sensitive artifacts and frozen code.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from math import fsum

import ablate as ab
from ablate import BASE, ORIGINAL, RUNS, PLAN, ARMS, trial, old_record, report, table
from study import ROOT, digest, read, save, need, json_lines
from audit import LOCAL, lines, amounts, check_attempt, trace_for, path_for
from accounting import token_row, FIELDS
from grade import review_outputs

RECOVERY = BASE / "recovery.json"
NEXT = BASE / "continuation/runs"
MAX_PHYSICAL = (1048576 + 4*4096) / 1e6


def snapshot(folder):
    paths = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    return sha256("".join(f"{p}\t{digest(folder/p)}\n" for p in paths).encode()).hexdigest()


def lock():
    plan, rec = read(PLAN), read(RECOVERY)
    need(plan == ab.design() and rec["planSha256"] == digest(PLAN)
         and rec["transportSha256"] == digest(ROOT/"research/flash1214/resume_ablation.mjs")
         and rec["completed"] == 7 and rec["concurrency"] == 1
         and rec["inProgress"] == [{"position":8,"paidToolSteps":39},{"position":9,"paidToolSteps":6}]
         and rec["interruption"]["status"] == 522 and rec["interruption"]["chargeCny"] is None,
         "Recovery plan or original protocol changed")
    return plan, rec


def seal():
    """Freeze the physical files after exit. Recheck before and after replay."""
    plan, rec = lock()
    done = read(NEXT/"finished.json")
    need(done["recoverySha256"] == digest(RECOVERY)
         and snapshot(RUNS) == rec["originalRunsSha256"]
         and digest(BASE/"send-witness.txt") == rec["originalWitnessSha256"]
         and done["closed"] == (done["done"] == len(plan["ids"])), "Unsealed run")
    target = BASE/"snapshots.json"
    if not target.exists():
        need(not any((BASE/n).exists() for n in ("replayed.json","diagnostic-replay.json","reviews")),
             "Seal the files before replay")
    save(target,{"recoverySha256":digest(RECOVERY),"stopPolicySha256":digest(BASE/"stop-policy.md"),
                 "continuationRunsSha256":snapshot(NEXT),
                 "continuationWitnessSha256":digest(NEXT.parent/"send-witness.txt"),
                 "completed":done["done"],"allPairs":done["closed"]})
    return read(target)


def payment_journal(folder, concurrency, plan, gap=None, local_stops=0):
    receipts, starts = [lines(folder/(key+".jsonl")) for key in ("requests","dispatches")]
    sent = (folder/"dispatches.jsonl").read_bytes().splitlines()
    witness = Counter("dispatches " + sha256(line).hexdigest() for line in sent)
    by_id = {r["id"]:r for r in receipts}
    need(not (folder/"interrupted.jsonl").stat().st_size
         and witness == Counter((folder.parent/"send-witness.txt").read_text().splitlines())
         and len(by_id) == len(receipts) == len(starts) == read(folder/"finished.json")["attempts"]-local_stops,
         "Incomplete send ledger, extra retry, or unmatched witness")
    for i, start in enumerate(starts,1):
        row = by_id.get(i)
        need(row and start["id"] == i and start.items() <= row.items()
             and set(start) == {"id","startedAtMs","attempt","bodySha256"}
             and 1 <= row["activeAtStart"] <= row["concurrency"] == concurrency
             and type(row["networkMs"]) is int and row["networkMs"] >= 0, "Bad dispatch")
        tm = datetime.fromtimestamp(start["startedAtMs"]/1000,LOCAL)
        need(tm.weekday() >= 5 or not (9 <= tm.hour < 12 or 14 <= tm.hour < 18), "Peak tariff")
        if gap and i == gap["physical"]:
            need(row["bodySha256"] == gap["bodySha256"] and row["status"] == gap["status"]
                 and row["estimatedCny"] is None and not row.get("tokens")
                 and not row.get("responseIdSha256") and not row.get("rejected") and i == len(starts),
                 "Unmatched failure")
        else:
            need(row["status"] == 200 and not row.get("extraChargeUpperCny")
                 and token_row(row,plan["fingerprint"]) is not None, "Additional failure or unknown fee")
    return receipts


def reconcile(plan, rec, *, local_stop=False):
    need(read(RUNS/"manifest.json")["planSha256"] == digest(PLAN)
         and snapshot(RUNS) == rec["originalRunsSha256"]
         and digest(BASE/"send-witness.txt") == rec["originalWitnessSha256"], "First leg changed")
    earlier, done = (read(folder/"finished.json") for folder in (RUNS, NEXT))
    need(not earlier["closed"] and earlier["done"] == rec["completed"]
         and done["closed"] == (not local_stop) and done["maxInFlight"] == 1
         and (done["done"] == len(plan["ids"]) if not local_stop else 9 <= done["done"] < len(plan["ids"]))
         and done["recoverySha256"] == read(NEXT/"manifest.json")["recoverySha256"] == digest(RECOVERY),
         "Wait for complete closure")
    old = payment_journal(RUNS,plan["budget"]["concurrency"],plan,rec["interruption"])
    resumed = payment_journal(NEXT,rec["concurrency"],plan,local_stops=int(local_stop))
    gap, retry = old[-1], resumed[0]
    tid = trial(plan["ids"][rec["completed"]],"M")["id"]
    need(gap["id"] == rec["interruption"]["physical"] and retry["id"] == 1
         and gap["bodySha256"] == retry["bodySha256"]
         and gap["attempt"].split("/")[0] == retry["attempt"].split("/")[0] == tid
         and gap["startedAtMs"] + gap["networkMs"] <= retry["startedAtMs"], "Not the same request")
    upper = (retry["tokens"]["prompt_tokens"] + 4*4096) / 1e6
    extra = Counter({tid:upper})
    uncertain = [{"trial":tid,"status":gap["status"],"chargeCny":None,
                  "promptTokensOnRetry":retry["tokens"]["prompt_tokens"],"upperCny":upper}]
    known = round(fsum(e["estimatedCny"] for e in old[:-1]),8)
    need(known == rec["knownCny"] == round(earlier["estimatedCny"],8)
         and 0 < upper == done["previousReserveCny"] < rec["temporaryReserveCny"]
         and known+rec["temporaryReserveCny"]+MAX_PHYSICAL <= plan["budget"]["hardCny"],
         "Budget opening balance mismatch")
    spent = known
    for i,r in enumerate(resumed):
        before = round(spent + (upper if i else rec["temporaryReserveCny"]),8)
        need(before < plan["budget"]["stopCny"] and before+MAX_PHYSICAL <= plan["budget"]["hardCny"]
             and r["id"] == i+1 and r["activeAtStart"] == 1, "Insufficient reserve")
        spent += r["estimatedCny"]
    need(round(spent-known,8) == round(done["estimatedCny"],8)
         and round(spent+upper,8) == done["combinedUpperCny"] <= plan["budget"]["hardCny"],
         "Final total mismatch")
    if local_stop:
        need(spent < plan["budget"]["stopCny"] <= done["combinedUpperCny"],
             "Only a local budget refusal can close this diagnostic")
    paid = old[:-1] + resumed
    charged = defaultdict(list)
    need(len({e["responseIdSha256"] for e in paid}) == len(paid), "Duplicate paid response")
    for entry in paid:
        charged[entry["attempt"]].append((entry["responseIdSha256"],token_row(entry,plan["fingerprint"])))
    return charged, uncertain, extra, paid


def muted_folder(q, ids):
    return RUNS if ids.index(q)<7 else NEXT


def close():
    plan, rec = lock()
    need(seal()["allPairs"], "Do not score an unfinished run as a full comparison")
    charged, uncertain, extra, payments = reconcile(plan, rec)
    replay = read(BASE/"replayed.json")
    need(replay["planSha256"] == digest(PLAN) and replay["modelCalls"] == 0
         and list(replay["rows"]) == plan["ids"], "Missing replay")
    return bind(plan,rec,replay["rows"],charged,uncertain,extra,payments)


def bind(plan,rec,observed,charged,uncertain,extra,payments,*,unfinished=None):
    diagnostic = unfinished is not None
    replay_file = "diagnostic-replay.json" if diagnostic else "replayed.json"
    target = "diagnostic-bill.json" if diagnostic else "closure.json"
    need(list(observed) == plan["ids"][:len(observed)]
         and diagnostic == (len(observed) < len(plan["ids"])), "Invalid cohort")
    archived = read(ORIGINAL / "closure.json")
    archive = {r["trial"]: r for r in archived["attempts"] if r["published"]}
    need(archived["complete"] and not archived["interruptions"] and len(archived["attempts"]) == len(archive) == 48,
         "Unexpected historical attempt or missing price")
    credited = defaultdict(list)
    for folder in (RUNS,NEXT):
        for e in lines(folder/"replayed.jsonl"):
            credited[e["attempt"]].append((e["index"],e["responseIdSha256"]))
    need(digest(ORIGINAL / "questions.jsonl") == read(ORIGINAL / "plan.json")["questionSha256"],
         "Changed question-only input")
    qs = {r["query_id"]: r for r in lines(ORIGINAL / "questions.jsonl")}
    need(list(qs) == plan["ids"] and all(set(q) == {"query_id","query"} for q in qs.values()), "Bad question file")
    rows, all_usage = {}, set()
    retained = {plan["ids"][p["position"]-1]:p["paidToolSteps"] for p in rec["inProgress"]}
    active_scopes = set()
    if diagnostic:
        partial_scope = unfinished.pop("scope")
        active_scopes.add(partial_scope)
        need(credited.pop(partial_scope) == unfinished.pop("credited"), "Partial credit mismatch")
    for q in observed:
        t = trial(q, "M")
        branch = observed[q]
        folder = muted_folder(q,plan["ids"])
        attempt, = (folder / "attempts" / t["id"]).iterdir()
        scope = t["id"] + "/" + attempt.name
        active_scopes.add(scope)
        m = check_attempt(folder, t, qs[q]["query"])
        c = old_record(q, "C", archive)
        h = branch["reused"]
        need(read(attempt / "branch.json") == {k: v for k, v in branch.items() if k != "first"}
             and m["steps"] == branch["requests"] and m["usage"][:h] == c["usage"][:h]
             and branch["masked"] == len(m["reminders"]) <= 2, "Changed prefix")
        need(m["status"] in ("completed","budget_exhausted"), "Incomplete answer")
        if branch["split"] is None:
            need(h == m["steps"] == c["steps"] and not branch["masked"] and not c["reminders"]
                 and m["result"] == c["result"] and not branch["first"], "Path not identical")
        else:
            need(branch["split"] == h+1 <= m["steps"] and h < c["steps"] and
                 branch["masked"] and branch["first"] and c["reminders"], "Unverified intervention")
        usage = [sha256(e["responseId"].encode()).hexdigest() for e in m["usage"]]
        need(not all_usage.intersection(usage) and len(set(usage)) == len(usage)
             and all(e["systemFingerprint"] == plan["fingerprint"] for e in m["usage"]), "Bad receipt ID")
        all_usage.update(usage)
        prefix = list(enumerate(usage[:h],1))
        need(credited.pop(scope) == prefix, "Credit mismatch")
        paid = charged.pop(scope,[])
        if q in retained:
            part, = (RUNS/"attempts"/t["id"]).iterdir()
            partial_scope = t["id"]+"/"+part.name
            active_scopes.add(partial_scope)
            prior = check_attempt(part,t,qs[q]["query"])
            saved = charged.pop(partial_scope)
            need(prior["status"] == "failed" and prior["usage"][-1]["type"] == "missing_usage"
                 and not prior["result"] and len(saved) == retained[q] and credited.pop(partial_scope) == prefix
                 and prior["usage"][:-1] == m["usage"][:h+len(saved)]
                 and prior["elapsed_ms"] + m["elapsed_ms"] <= 900000, "Mismatched restoration")
            paid = saved + paid
        need(paid == [(key, {k: u[k] for k in FIELDS})
                     for key, u in zip(usage[h:], m["usage"][h:])], "Unmatched payment")
        row = {}
        for name in ARMS:
            r = m if name == "M" else old_record(q, name, archive)
            totals = amounts(r["usage"])
            if name != "M":
                need(totals.items() <= archive[r["trial_id"]].items(), "Archived fee mismatch")
            row[name] = {**totals, "status": r["status"], "upperCny": round(totals["cny"] +
                         (extra[t["id"]] if name == "M" else 0), 8), "tools": sum(r["tool_call_counts"].values()),
                         "remindersShown": 0 if name == "M" else len(r["reminders"])}
        row["shared"] = amounts(m["usage"][:h])
        row["traceSha256"] = digest(trace_for(folder,t))
        row["resultSha256"] = digest(path_for(folder,t))
        rows[q] = row
    scopes = {d.parent.name+"/"+d.name for folder in (RUNS,NEXT)
              for d in (folder/"attempts").glob("*/*") if d.is_dir()}
    need(not charged and not credited and scopes == active_scopes
         and len(scopes) == len(observed)+2+int(diagnostic), "Unmatched attempt")
    new = round(fsum(x["estimatedCny"] for x in payments), 8)
    high = round(new+fsum(extra.values()), 8)
    unused = unfinished["cny"] if diagnostic else 0
    need(high == read(NEXT/"finished.json")["combinedUpperCny"] and new == round(unused + fsum(
        r["M"]["cny"] - r["shared"]["cny"] for r in rows.values()), 8), "Unreconciled credit")
    record = {"planSha256": digest(PLAN), "replaySha256": digest(BASE / replay_file),
              "recoverySha256":digest(RECOVERY), "snapshotsSha256":digest(BASE/"snapshots.json"),
              "continuationRunsSha256":snapshot(NEXT),
              "continuationWitnessSha256":digest(NEXT.parent/"send-witness.txt"),
              "rows":rows,"complete":not diagnostic, "newCny":new, "newUpperCny":high, "interruptions":uncertain,
              "http":len(payments)+len(uncertain), "refusals":0}
    seal()
    if diagnostic:
        record.update(unfinished=unfinished,notStarted=len(plan["ids"])-len(observed)-1,localRefusals=1)
    save(BASE / target, record)
    print("Closed", len(rows), "triples,", record["http"], "physical HTTP, new CNY", new, "to", high)
    return {q:qs[q] for q in observed}, record


def grade(collect):
    # The agent cannot invoke this path. References are scoped to the closed
    # 24-question development archive. Never load official test responses.
    qs, bill = close()
    earlier = read(ORIGINAL/"scored.json")
    need(digest(ORIGINAL/"references.jsonl") == earlier["review"]["hashes"]["references.jsonl"], "References drift")
    refs = {r["query_id"]:r["answer"] for r in lines(ORIGINAL/"references.jsonl")}
    need(refs.keys() == qs.keys(), "Scoped references only")
    save(BASE/"references.jsonl", json_lines(lines(ORIGINAL/"references.jsonl")))
    outputs = {}
    for q,row in bill["rows"].items():
        for arm in ARMS:
            if row[arm]["status"] == "completed":
                path = muted_folder(q,list(qs)) if arm=="M" else ORIGINAL/"runs"
                outputs[f"{q}-{arm}-1"] = read(path_for(path,trial(q,arm)))["result"][0]["output"]
    review = review_outputs(BASE, qs, outputs, refs, collect)
    if not collect:
        return
    decisions, receipt = review
    votes = {q:{a:decisions.get(f"{q}-{a}-1",False) for a in ARMS} for q in qs}
    replay = read(BASE/"replayed.json")["rows"]
    result = {"closureSha256":digest(BASE/"closure.json"),"review":receipt,"votes":votes,
              "analysis":report(bill,replay,votes)}
    save(BASE/"scored.json",result)
    save(BASE/"pairs.csv",table(bill,replay,votes))
    verify()


def verify():
    plan, rec = lock()
    bill = read(BASE/"closure.json")
    sealed = read(BASE/"snapshots.json")
    need(sealed["allPairs"] and sealed["completed"] == len(plan["ids"])
         and sealed["stopPolicySha256"] == digest(BASE/"stop-policy.md")
         and bill["snapshotsSha256"] == digest(BASE/"snapshots.json")
         and all(sealed[k] == bill[k] for k in ("recoverySha256","continuationRunsSha256",
                                                "continuationWitnessSha256")), "Unbound replay")
    need(bill["recoverySha256"] == digest(RECOVERY) and len(bill["interruptions"]) == 1
         and bill["interruptions"][0]["trial"] == trial(plan["ids"][rec["completed"]],"M")["id"]
         and bill["interruptions"][0]["status"] == rec["interruption"]["status"]
         and bill["refusals"] == 0 and bill["newCny"] >= rec["knownCny"], "Drift in recovery checks")
    ab.verify()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=["seal","close","prepare","collect","verify"])
    command = parser.parse_args().command
    if command == "seal":
        print("Snapshot matches",seal()["completed"],"completed pairs.")
    elif command == "close":
        close()
    elif command == "verify":
        verify()
    else:
        grade(command=="collect")
