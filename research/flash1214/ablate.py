"""Exploratory removal of contrast messages on the entire frozen development set.

The online process never imports this script. Only grade() can open answers.
The public verify command needs neither private files nor credentials.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from math import fsum
import csv
from io import StringIO
from statistics import fmean

from study import BENCH, ROOT, digest, read, save, need, json_lines
from audit import LOCAL, lines, amounts, price, check_attempt, trace_for, path_for
from accounting import interruptions, token_row, FIELDS
from statistics_paired import matched
from grade import review_outputs
from confirmation import exact_mcnemar

BASE = BENCH / "iteration-v19"
ORIGINAL = BENCH / "iteration-v18/stages/screen1"
RUNS = BASE / "runs"
PLAN = BASE / "plan.json"
EXTRA = ("research/flash1214/ablate.mjs", "research/flash1214/ablate.py",
         "research/flash1214/notice_effects.mjs", "evaluation/independent_reviews.py")
ARMS = ("A", "M", "C")


def design():
    study = read(ORIGINAL.parents[1] / "study.json")
    source = read(ORIGINAL / "plan.json")
    ids = study["cohorts"]["development"]
    need(ids == source["split"]["dev"] and len(set(ids)) == len(ids) == 24
         and set(ids).isdisjoint(study["cohorts"]["confirmation"]), "Unexpected development cohort")
    need(source["config"]["detector"]["flashProfile"] == "contrast" and
         all(digest(ROOT / name) == h for name, h in source["sourceHashes"].items()), "Frozen runtime changed")
    return {
        "study": "Development-only paired ablation of visible search guidance", "dateBeijing": "2026-12-15",
        "sourceStage": "iteration-v18/stages/screen1", "sourceClosure": digest(ORIGINAL / "closure.json"),
        "sourcePlan": digest(ORIGINAL / "plan.json"), "ids": ids, "node": source["nodeVersion"],
        "extraSources": {file: digest(ROOT / file) for file in EXTRA}, "fingerprint": study["fingerprint"],
        "budget": {"stopCny": 1.50, "hardCny": 2.60, "concurrency": 2, "offPeakOnly": True},
        "arms": {"A": "Archived official plugin, descriptive reference only.",
                 "M": "Same contrast agent as C, omit only progress-repeat-reminder messages in every outgoing "
                      "request. Keep compression, tools, system prompt and final decision. Native logs call it C.",
                 "C": "Archived full contrast agent. Primary comparison C minus M."},
        "scope": "All 24 previously selected development questions, original order. Existing A and C outcomes "
                 "were known when designing this analysis. No confirmation data or inference about a fresh test.",
        "branch": "Match request hashes including the unmodified request at first guidance. Share only identical "
                  "tool decisions until this step. After it, sample all M decisions anew. If no reminder would be "
                  "sent, verify the entire path locally and count it once per arm, with no new call.",
        "billing": "Count prefixes at historical cost in each arm. Incremental spend is new suffixes only. "
                   "Report cache sensitivity and retry bounds separately. Require all 24 pairs, matched model "
                   "fingerprint, full source checks and no unbounded receipts. No outcome-based stopping or retries.",
        "analysis": "Primary exploratory contrast on all questions: correct count, exact two-sided McNemar, "
                    "mean model cost, paired 95% percentile bootstrap (20000 draws, seed 124003). Report the "
                    "changed-request subset separately. Secondary: first suggestion opened within two decisions, "
                    "dropping recurring assumptions and finding a new document, total turns, tools, token counts. "
                    "No selection gate or changes to the frozen 120-pair results. Do not claim equivalence.",
        "review": study["review"], "grading": "Only after closure. Reblind all three arms together, collapsing "
                  "identical answers per question. Count budget exhaustion as wrong. Reconcile with earlier votes."
    }


def trial(q, arm):
    native = "C" if arm == "M" else arm
    return {"queryId": q, "condition": native, "repeat": 1, "id": f"{q}-{native}-1"}


def old_record(q, arm, archive):
    t = trial(q, arm)
    path = path_for(ORIGINAL / "runs", t)
    row = archive[t["id"]]
    need(digest(path) == row["resultSha256"] and
         digest(trace_for(ORIGINAL / "runs", t)) == row["traceSha256"], "Changed historical record")
    return read(path)


def reconcile(plan, payments, dispatch, gaps):
    budget = plan["budget"]
    need(len(payments) == len(dispatch) == len({r["id"] for r in payments}) and
         all(r["id"] == i for i, r in enumerate(dispatch, 1)), "Missing dispatch")
    unknowable, extra = interruptions(gaps, payments, {"series": "economy-v1",
        "flashSettings": {"agent": {"maxTokens": 4096}}})
    hashes, charged, scopes = set(), defaultdict(list), set()
    limit_at = None
    total = 0
    for row in payments:
        need(1 <= row["id"] <= len(dispatch) and dispatch[row["id"]-1].items() <= row.items()
             and 1 <= row["activeAtStart"] <= row["concurrency"] == budget["concurrency"]
             and row["startedAtMs"] <= row["at"], "Dispatch mismatch")
        tm = datetime.fromtimestamp(row["startedAtMs"]/1000, LOCAL)
        need(tm.weekday() >= 5 or not (9 <= tm.hour < 12 or 14 <= tm.hour < 18), "Unexpected peak tariff")
        scopes.add(row["attempt"])
        tok = token_row(row, plan["fingerprint"])
        if tok is None:
            continue
        h = row["responseIdSha256"]
        need(h not in hashes and row["status"] == 200, "Duplicate or failed paid response")
        hashes.add(h)
        charged[row["attempt"]].append((h, tok))
        total += row["estimatedCny"] + row.get("extraChargeUpperCny", 0)
        if limit_at is None and total >= budget["stopCny"]:
            limit_at = row["at"]
    need(total <= budget["hardCny"] and (limit_at is None or all(
        r["startedAtMs"] <= limit_at for r in payments)), "Overspend")
    return charged, scopes, unknowable, extra


def close():
    plan = read(PLAN)
    need(plan == design(), "Plan drift")
    finished = read(RUNS / "finished.json")
    replay = read(BASE / "replayed.json")
    need(finished["closed"] and finished["done"] == len(plan["ids"]) and
         finished["planSha256"] == replay["planSha256"] == digest(PLAN) and replay["modelCalls"] == 0
         and list(replay["rows"]) == plan["ids"], "Missing full offline verification")
    archived = read(ORIGINAL / "closure.json")
    archive = {r["trial"]: r for r in archived["attempts"] if r["published"]}
    need(archived["complete"] and not archived["interruptions"] and len(archived["attempts"]) == len(archive) == 48,
         "Unexpected historical attempt or missing price")
    payments, dispatch, gaps, copied = [lines(RUNS / (key + ".jsonl"))
                                        for key in ("requests","dispatches","interrupted","replayed")]
    witness = [key + " " + sha256(line).hexdigest() for key in ("dispatches","interrupted")
               for line in (RUNS / (key + ".jsonl")).read_bytes().splitlines()]
    need(Counter(witness) == Counter((BASE / "send-witness.txt").read_text().splitlines())
         and finished["attempts"] == len(dispatch), "Unwitnessed transport call")
    charged, scopes, uncertain, extra = reconcile(plan, payments, dispatch, gaps)
    need(digest(ORIGINAL / "questions.jsonl") == read(ORIGINAL / "plan.json")["questionSha256"],
         "Changed question-only input")
    qs = {r["query_id"]: r for r in lines(ORIGINAL / "questions.jsonl")}
    need(list(qs) == plan["ids"] and all(set(q) == {"query_id","query"} for q in qs.values()), "Bad question file")
    rows = {}
    selected = set()
    all_usage = set()
    for q in plan["ids"]:
        t = trial(q, "M")
        branch = replay["rows"][q]
        attempt, = (RUNS / "attempts" / t["id"]).iterdir()
        scope = t["id"] + "/" + attempt.name
        selected.add(scope)
        m = check_attempt(RUNS, t, qs[q]["query"])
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
        need([(e["index"], e["responseIdSha256"]) for e in copied if e["attempt"] == scope]
             == list(enumerate(usage[:h], 1)), "Credit mismatch")
        need(charged[scope] == [(key, {k: u[k] for k in FIELDS})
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
        row["traceSha256"] = digest(trace_for(RUNS,t))
        row["resultSha256"] = digest(path_for(RUNS,t))
        rows[q] = row
    need(scopes <= selected and all(e["attempt"] in selected for e in copied), "Unmatched attempt")
    new = round(fsum(x["estimatedCny"] for x in payments), 8)
    high = round(new+fsum(extra.values()), 8)
    need(high == round(finished["estimatedCny"], 8) and new == round(fsum(
        r["M"]["cny"] - r["shared"]["cny"] for r in rows.values()), 8), "Unreconciled credit")
    record = {"planSha256": digest(PLAN), "replaySha256": digest(BASE / "replayed.json"),
              "ledgerSha256": digest(RUNS / "requests.jsonl"), "dispatchSha256": digest(RUNS / "dispatches.jsonl"),
              "witnessSha256": digest(BASE / "send-witness.txt"), "creditSha256": digest(RUNS / "replayed.jsonl"),
              "interruptedSha256": digest(RUNS / "interrupted.jsonl"), "rows": rows, "complete": True,
              "newCny": new, "newUpperCny": high, "interruptions": uncertain,
              "http": len(dispatch)+len(gaps), "refusals": sum(x.get("rejected",False) for x in payments)}
    save(BASE / "closure.json", record)
    print("Closed", len(rows), "triples,", record["http"], "physical HTTP, new CNY", new, "to", high)
    return qs, record


def compare(rows, votes, subset, base, other):
    ids = list(subset)
    # Only M can have unknown fees. Show both endpoints if necessary.
    def endpoint(field):
        table = {q:{label:{"cny":rows[q][arm][field if arm=="M" else "cny"],"correct":votes[q][arm]}
                    for label,arm in (("official",base),("candidate",other))} for q in ids}
        metrics = matched(table, "candidate")
        return {k:v for k,v in metrics.items() if k not in
                ("screenOnly","costCriterion","accuracyOneSided95Lower")}
    out = endpoint("cny")
    if any(rows[q]["M"]["upperCny"] != rows[q]["M"]["cny"] for q in ids):
        out["atMUpperBound"] = endpoint("upperCny")
    return out


def behavior(first, flag):
    pairs = [(r["M"][flag],r["C"][flag]) for r in first]
    need(all(a in (0,1) and b in (0,1) for a,b in pairs), "Not a single opportunity")
    only_m, only_c = pairs.count((1,0)), pairs.count((0,1))
    return {"n":len(first), "M":sum(a for a,_ in pairs), "C":sum(b for _,b in pairs),
            "onlyM":only_m, "onlyC":only_c, "both":pairs.count((1,1)),
            "twoSidedMcNemarP":exact_mcnemar(only_c,only_m)}


def report(bill, replay, votes):
    rows = bill["rows"]
    need(rows.keys() == votes.keys() == replay.keys() and
         all(set(r)==set(ARMS) and all(type(v) is bool for v in r.values()) for r in votes.values()), "Missing grades")
    changed = [q for q in rows if replay[q]["split"] is not None]
    for q,r in rows.items():
        for arm in ARMS:
            need(r[arm]["status"] in ("completed","budget_exhausted")
                 and (r[arm]["status"] == "completed" or not votes[q][arm]), "Invalid exhaustion")
        if q not in changed:
            need(r["M"] == r["C"] and votes[q]["M"] == votes[q]["C"], "Changed answer without an intervention")

    def summary(arm, ids):
        selected = [rows[q][arm] for q in ids]
        total = round(fsum(r["cny"] for r in selected),8)
        upper = round(fsum(r["upperCny"] for r in selected),8)
        correct = [rows[q][arm]["requests"] for q in ids if votes[q][arm]]
        tokens = {k:sum(r[k] for r in selected) for k in FIELDS}
        need(total == price(tokens), "Price mismatch")
        return {"n":len(ids),"correct":len(correct),"cny":total,"upperCny":upper,"meanCny":total/len(ids),
                "costPerSuccess":total/len(correct) if correct else None,
                "meanDecisions":fmean(r["requests"] for r in selected),
                "meanOnCorrect":fmean(correct) if correct else None,
                "exhausted":sum(r["status"]=="budget_exhausted" for r in selected),
                "decisions":sum(r["requests"] for r in selected),"tools":sum(r["tools"] for r in selected),
                "remindersShown":sum(r["remindersShown"] for r in selected),
                "uncachedCny":round(total+.98*tokens["cachedInputTokens"]/1e6,8),**tokens}

    first = [replay[q]["first"] for q in changed]
    need(all(e["M"]["delivered"] == e["C"]["delivered"] == 1 and
             e["M"]["withUnopened"] == e["C"]["withUnopened"] and
             e["M"]["withRecentAssumption"] == e["C"]["withRecentAssumption"] for e in first),
         "Unmatched first suggestions")
    eligible = [e for e in first if e["M"]["withRecentAssumption"]]
    with_leads = [e for e in first if e["M"]["withUnopened"]]
    earlier = read(ORIGINAL/"scored.json")
    return {"all":{a:summary(a,list(rows)) for a in ARMS},
            "reminderEligible":{a:summary(a,changed) for a in ("M","C")},
            "fullVsMuted":compare(rows,votes,rows,"M","C"),
            "fullVsMutedEligible":compare(rows,votes,changed,"M","C"),
            "mutedVsOfficial":compare(rows,votes,rows,"A","M"),
            "readWithinTwo":behavior(with_leads,"readSuggestionWithinTwo"),
            "newSearchWithoutRecurringTerms":behavior(eligible,"changedAndFoundNewWithinTwo"),
            "regradeDifferences":{a:sum(votes[q][a] != values[q]["correct"] for q in rows)
                                  for a,values in (("A",earlier["official"]),("C",earlier["candidates"]["contrast"]))}}


def table(bill, replay, votes):
    text = StringIO()
    writer = csv.writer(text, lineterminator="\n")
    fields = ["status","requests","cny","upperCny","tools","remindersShown",*FIELDS]
    writer.writerow(["question_id","first_changed_request","shared_requests","shared_cny","new_cny","new_upper_cny"]+
                    [f"{a}_{k}" for a in ARMS for k in ["correct",*fields]])
    for q,row in bill["rows"].items():
        cost = row["shared"]["cny"]
        writer.writerow([q,replay[q]["split"],row["shared"]["requests"],cost,round(row["M"]["cny"]-cost,8),
                         round(row["M"]["upperCny"]-cost,8)]+
                        [v for a in ARMS for v in [votes[q][a],*[row[a][k] for k in fields]]])
    return text.getvalue()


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
                path = RUNS if arm=="M" else ORIGINAL/"runs"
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
    plan = read(PLAN)
    bill, replay, scores = [read(BASE/name) for name in ("closure.json","replayed.json","scored.json")]
    need(plan == design() and bill["complete"] and digest(PLAN) == bill["planSha256"] == replay["planSha256"]
         and bill["replaySha256"] == digest(BASE/"replayed.json") and replay["modelCalls"] == 0
         and scores["closureSha256"] == digest(BASE/"closure.json")
         and list(replay["rows"]) == list(bill["rows"]) == plan["ids"],"Unbound results")
    archive = {a["trial"]:a for a in read(ORIGINAL/"closure.json")["attempts"] if a["published"]}
    receipts = scores["review"]
    rows = bill["rows"]
    n = sum(r[a]["status"]=="completed" for r in rows.values() for a in ARMS)
    need(n == receipts["outputs"] and 0 <= receipts["adjudications"] <= receipts["unique"] <= n,
         "Incorrect review coverage")
    gap = Counter()
    for item in bill["interruptions"]:
        upper = (item["promptTokensOnRetry"] + 4*4096)/1e6
        need(item["chargeCny"] is None and upper == item["upperCny"] and item["trial"].endswith("-C-1"),
             "Invalid interrupted request")
        gap[item["trial"]] += upper
    for q,row in rows.items():
        info = replay["rows"][q]
        shared = row["shared"]
        need(price(shared)==shared["cny"] and 0<shared["requests"]==info["reused"]<=row["M"]["requests"]
             and info["requests"]==row["M"]["requests"] and row["M"]["remindersShown"]==0
             and all(0<=shared[k]<=min(row[a][k] for a in ("M","C")) for k in FIELDS), "Invalid paired prefix")
        need((info["split"] is None and info["first"] is None and not info["masked"]
              and shared["requests"]==info["requests"] and row["C"]["remindersShown"]==0)
             or (info["split"]==shared["requests"]+1<=info["requests"] and info["first"]
                 and 1<=info["masked"]<=2 and row["C"]["remindersShown"]>0), "Invalid branch")
        for arm in ARMS:
            old=archive[trial(q,arm)["id"]]
            if arm!="M":
                need(all(old[k]==row[arm][k] for k in (*FIELDS,"requests","cny","status")), "Changed archived quantity")
            extra=gap.pop(old["trial"],0) if arm=="M" else 0
            need(0<price(row[arm])==row[arm]["cny"] and round(row[arm]["cny"]+extra,8)==row[arm]["upperCny"],
                 "Unreconciled fee")
    need(not gap and bill["http"]==len(bill["interruptions"])+bill["refusals"]+sum(
         row["M"]["requests"]-row["shared"]["requests"] for row in rows.values()),"Unpriced requests")
    need(all(bill["new"+suffix]==round(fsum(row["M"][key]-row["shared"]["cny"] for row in rows.values()),8)
             for suffix,key in (("Cny","cny"),("UpperCny","upperCny"))) and
         0<bill["newCny"]<=bill["newUpperCny"]<=plan["budget"]["hardCny"],"New budget mismatch")
    outcomes = report(bill,replay["rows"],scores["votes"])
    need(outcomes==scores["analysis"] and
         (BASE/"pairs.csv").read_text()==table(bill,replay["rows"],scores["votes"]), "Results drift")
    print("Verified",len(rows),"questions. New CNY",bill["newCny"],"to",bill["newUpperCny"])
    for a,b in outcomes["all"].items():
        print(a,b["correct"],"/",b["n"],"cost",b["cny"],"to",b["upperCny"],"exhausted",b["exhausted"])


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("command", choices=["freeze","close","prepare","collect","verify"])
    cmd = args.parse_args().command
    if cmd == "freeze":
        need(not RUNS.exists(),"No registration after start")
        save(PLAN, design())
    elif cmd == "close":
        close()
    elif cmd in ("prepare","collect"):
        grade(cmd=="collect")
    else:
        verify()
