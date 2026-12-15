"""Reconcile one fresh guided-v2 sample before any scoring material is opened."""
from collections import Counter
from hashlib import sha256
from math import fsum
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "flash1214"))
from study import BENCH, ROOT, digest, need, read, save, json_lines
from audit import lines, path_for, trace_for, price
from accounting import charged_attempt, journal, interruptions, FIELDS

BASE = BENCH / "iteration-v20"
OLD = BENCH / "iteration-v18/stages/confirmation"
FROZEN = "f744c3b4bff64887320785085c278fb76f0afd62"
SOURCE = "22bc680b32e8f9a1eeddc0fd7386831cae48c989"
HISTORY = "5d22e836fc57c7acb7825d7b0daa48364c6b72f3"
RUNS = BASE / "runs"
PLAN = BASE / "plan.json"
BILL = BASE / "closure.json"
REPLAY = BASE / "replay.json"
SCORED = BASE / "scored.json"
PAIRS = BASE / "pairs.csv"


def git_match(rev, path):
    raw = subprocess.check_output(["git", "show", rev+":"+path.relative_to(ROOT).as_posix()], cwd=ROOT)
    need(sha256(raw).hexdigest() == digest(path), "File differs from "+rev[:7]+" "+path.name)


def lock(git=False):
    plan, previous, study = read(PLAN), read(OLD/"plan.json"), read(OLD.parents[1]/"study.json")
    ids = plan["ids"]
    need(plan["source"] == SOURCE and plan["parent"] == HISTORY and plan["nodeVersion"] == previous["nodeVersion"]
         and digest(OLD/"plan.json") == plan["previousPlanSha256"]
         and digest(OLD.parents[1]/"study.json") == plan["studySha256"]
         and plan["fingerprint"] == study["fingerprint"] and plan["review"] == study["review"]
         and previous["questionSha256"] == plan["questionSha256"] and previous["systemPrompt"] == plan["systemPrompt"]
         and len(ids) == len(set(ids)) == 120 and ids == study["cohorts"]["confirmation"] == previous["split"]["dev"],
         "Unexpected source, model, review protocol or question set")
    need(plan["schedule"] == [{"id":q+"-C-1","queryId":q,"condition":"C","repeat":1} for q in ids]
         and plan["config"] == {**previous["config"],"detector":{"flashProfile":"guided-v2","finalizeAtLimit":True}}
         and plan["budget"] == {"stopCny":11,"hardCny":12.2,"concurrency":3,"offPeakOnly":True,
                               "reservePerDispatchCny":1.06496}
         and plan["pricingCnyPerMillion"] == {"inputHit":.02,"inputMiss":1,"output":4}, "Runtime drift")
    need(plan["driver"] == "research/guided120/run.mjs" and digest(ROOT/plan["driver"]) == plan["driverSha256"]
         and set(previous["sourceHashes"]).issubset(plan["sourceHashes"])
         and {"src/guided-v2.js","src/adapters.js","src/dsh-plugin.js","src/passage-extract.js"}
             .issubset(plan["sourceHashes"])
         and all(digest(ROOT/p) == h for p,h in plan["sourceHashes"].items()), "Source digest changed")
    if git:
        git_match(FROZEN,PLAN)
        git_match(FROZEN,ROOT/plan["driver"])
        for path in plan["sourceHashes"]:
            git_match(SOURCE,ROOT/path)
    return plan


def snapshot():
    files = sorted(p.relative_to(RUNS).as_posix() for p in RUNS.rglob("*") if p.is_file())
    return sha256("".join(f"{p}\t{digest(RUNS/p)}\n" for p in files).encode()).hexdigest()


def validate_replay(plan, proof):
    need(proof["planSha256"] == digest(PLAN) and proof["providerRequests"] == 0
         and [row["queryId"] for row in proof["proof"]] == plan["ids"]
         and all(1 <= row["matched"] <= 100 for row in proof["proof"])
         and sum(row["matched"] for row in proof["proof"]) == proof["matched"], "Unverified replay")


def check_coverage(plan, report, replay):
    validate_replay(plan,replay)
    need(report["complete"] and report["planSha256"] == digest(PLAN)
         and report["replaySha256"] == digest(REPLAY) and report["ledgerSha256"] == replay["ledgerSha256"]
         and report["witnessSha256"] == replay["witnessSha256"]
         and report["snapshotSha256"] == replay["snapshotSha256"], "Unbound audit")
    rows = report["rows"]
    need(list(rows) == plan["ids"] and report["requests"] == replay["matched"]
         and report["physicalSends"] == report["requests"]+report["refusals"]+len(report["interruptions"])
         and 0 < report["maxInFlight"] <= plan["budget"]["concurrency"]
         and report["statusCounts"] == dict(Counter(r["status"] for r in rows.values())), "Coverage drift")
    upper = Counter()
    for gap in report["interruptions"]:
        need(gap["chargeCny"] is None and gap["status"] in (None,502,503,504,520,521,522,523,524)
             and gap["upperCny"] == (gap["promptTokensOnRetry"]+4*4096)/1e6
             and 0 < gap["promptTokensOnRetry"] <= 1048576, "Invalid interruption reserve")
        upper[gap["trial"]] += gap["upperCny"]
    for entry in replay["proof"]:
        q = entry["queryId"]
        row = rows[q]
        need(row["requests"] == entry["matched"] and row["trial"] == q+"-C-1"
             and row["status"] in ("completed","budget_exhausted") and row["published"]
             and all(row[x] == entry[x] and re.fullmatch("[0-9a-f]{64}",entry[x])
                     for x in ("resultSha256","traceSha256")), "Wrong replay membership")
        need(all(type(row[k]) is int and row[k]>=0 for k in FIELDS) and row["cachedInputTokens"]<=row["inputTokens"]
             and price(row) == row["cny"] > 0 and row["upperCny"] == round(row["cny"] + upper.pop(row["trial"],0),8),
             "Price or missing-charge allocation failed")
        need(all(type(row[k]) is int and row[k]>=0 for k in ("search","read","reminders","elapsedMs","guardRetries"))
             and row["elapsedMs"] > 0 and 0<=row["lastOutputTokens"]<=4096,"Invalid activity")
        if row["status"] == "budget_exhausted":
            need((row["stop"] == "max-tokens" and row["lastOutputTokens"]==4096)
                 or (row["stop"] == "steps" and row["requests"]==100), "Incorrect exhaustion classification")
        else:
            need(row["stop"] == "completed", "Unknown terminal reason")
    need(not upper and all(report[k]==round(fsum(r[k] for r in rows.values()),8) for k in ("cny","upperCny"))
         and 0 < report["cny"] <= report["upperCny"] <= plan["budget"]["hardCny"], "Batch fee mismatch")


def tools_match(counts, saved):
    # The result lists unused tools with count 0. A trace has no event for them.
    # Counter equality treats these differently before Python 3.10.
    allowed = {"search", "get_document"}
    return (set(counts) <= allowed and set(saved) <= allowed
            and all(type(n) is int and n >= 0 for n in saved.values())
            and all(counts.get(k, 0) == saved.get(k, 0) for k in allowed))


def close():
    plan = lock()
    finished = read(RUNS/"finished.json")
    need(finished["closed"] and finished["done"] == 120 and not finished.get("stopped")
         and finished["planSha256"] == read(RUNS/"manifest.json")["planSha256"] == digest(PLAN),
         "Wait for full sampling to finish")
    replay = read(REPLAY)
    validate_replay(plan,replay)
    need(replay["snapshotSha256"] == snapshot() and replay["ledgerSha256"] == digest(RUNS/"requests.jsonl")
         and replay["witnessSha256"] == digest(BASE/"send-witness.txt"), "Run changed after replay")
    starts, ends, gaps = [lines(RUNS/(key+".jsonl")) for key in ("dispatches","requests","interrupted")]
    witness = [key+" "+sha256(line).hexdigest() for key in ("dispatches","interrupted")
               for line in (RUNS/(key+".jsonl")).read_bytes().splitlines()]
    need(Counter(witness) == Counter((BASE/"send-witness.txt").read_text().splitlines())
         and finished["attempts"] == len(starts) and not (RUNS/"replayed.jsonl").exists(), "Send witness drift")
    protocol = {"journalFingerprint":plan["fingerprint"],"series":"economy-v1",
                "flashSettings":{"agent":plan["config"]["agent"]},"flashStopCny":plan["budget"]["stopCny"]}
    charged = journal(starts,ends,protocol)
    uncertain, extra = interruptions(gaps,ends,protocol)
    need(all((r.get("rejected") and r["status"]==429) or r["status"]==200 for r in ends)
         and max(r["activeAtStart"] for r in ends) == finished["maxInFlight"], "Unexpected HTTP status or pacing")
    need(digest(OLD/"questions.jsonl") == plan["questionSha256"], "Question-only input changed")
    qs = {r["query_id"]:r for r in lines(OLD/"questions.jsonl")}
    need(list(qs) == plan["ids"] and all(set(q)=={"query","query_id"} for q in qs.values()), "Question scope")
    rows = {}
    expected = {t["id"] for t in plan["schedule"]}
    need({p.name for p in (RUNS/"attempts").iterdir()} == expected and
         {p.stem for p in (RUNS/"traces").glob("*.jsonl")} == expected and
         {p.stem for p in (RUNS/"repeat-1/C").glob("*.json")} == set(qs), "Extra or missing published records")
    for t in plan["schedule"]:
        q = t["queryId"]
        directory, = (RUNS/"attempts"/t["id"]).iterdir()
        scope = t["id"]+"/"+directory.name
        need(path_for(directory,t).samefile(path_for(RUNS,t)) and trace_for(directory,t).samefile(trace_for(RUNS,t)),
             "Unbound attempt")
        row = charged_attempt(RUNS,t,qs[q]["query"],True,charged.pop(scope))
        saved = read(path_for(RUNS,t))
        events = lines(trace_for(RUNS,t))
        usage = saved["usage"]
        need(all(u["systemFingerprint"]==plan["fingerprint"] and u["model"]=="deepseek-flash" and u["role"]=="agent"
                 for u in usage), "Changed backend or extra verifier")
        counts = Counter(e["tool"] for e in events if e["type"]=="tool")
        hints = [e for e in events if e["type"]=="reminder"]
        need(tools_match(counts, saved["tool_call_counts"])
             and len(hints)==len(saved["reminders"]) and all(e["source"]=="progress-repeat-reminder" for e in hints),
             "Unmatched native events")
        reason = (saved.get("end_reason") or {}).get("kind")
        stop = "completed" if row["status"]=="completed" else ("max-tokens" if reason=="max-tokens" else "steps")
        row.update(upperCny=round(row["cny"]+extra[t["id"]],8),elapsedMs=saved["elapsed_ms"],
                   lastOutputTokens=usage[-1]["outputTokens"],stop=stop,
                   search=counts["search"],read=counts["get_document"],reminders=len(hints),
                   guardRetries=sum(e["type"]=="draft_review" and e["source"]=="retrieval-refusal-guard" for e in events))
        rows[q] = row
    need(not charged, "Extra charge scope")
    amount = round(fsum(r["estimatedCny"] for r in ends),8)
    high = round(amount+fsum(extra.values()),8)
    need(high == round(finished["estimatedCny"],8), "Transport total mismatch")
    report = {"complete":True,"planSha256":digest(PLAN),"replaySha256":digest(REPLAY),
              **{k:replay[k] for k in ("snapshotSha256","ledgerSha256","witnessSha256")},
              "physicalSends":len(starts)+len(gaps),"requests":sum(r["status"]==200 for r in ends),
              "maxInFlight":finished["maxInFlight"],"refusals":sum(r.get("rejected",False) for r in ends),
              "interruptions":uncertain,"cny":amount,"upperCny":high,
              "statusCounts":dict(Counter(r["status"] for r in rows.values())),"rows":rows}
    check_coverage(plan,report,replay)
    need(replay["snapshotSha256"]==snapshot(), "Run changed during closure")
    save(BILL,report)
    print("Closed",len(rows),"trials,",report["physicalSends"],"physical sends,",len(gaps),
          "bounded interruptions. CNY",amount,"to",high,report["statusCounts"])
    return qs,report


if __name__=="__main__":
    close()
