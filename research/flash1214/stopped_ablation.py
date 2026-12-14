"""Descriptive follow-up only for the stopped development ablation.

Do not fill in missing answers, run the registered test, or reselect a model.
"""
import argparse
from hashlib import sha256
from math import fsum
from statistics import fmean

from recover_ablation import (BASE, PLAN, RECOVERY, NEXT, ORIGINAL, ARMS, FIELDS,
                              need, digest, read, save, lines, json_lines, trial, muted_folder,
                              check_attempt, reconcile, seal, lock, path_for, trace_for, bind,
                              amounts, review_outputs, table)
from audit import price

BILL = BASE/"diagnostic-bill.json"
REPLAY = BASE/"diagnostic-replay.json"
SCORES = BASE/"diagnostic-results.json"
CSV = BASE/"diagnostic-pairs.csv"


def close_diagnostic():
    plan, rec = lock()
    snap = seal()
    need(not snap["allPairs"] and not (BASE/"closure.json").exists(), "Not an early stop")
    charged, uncertain, extra, payments = reconcile(plan,rec,local_stop=True)
    proof = read(REPLAY)
    observed = dict(proof["entries"])
    n = len(observed)
    need(proof["planSha256"] == digest(PLAN) and proof["modelCalls"] == 0
         and proof["matchedPaid"] == len(payments)
         and proof["closedPairs"] == snap["completed"] == len(proof["entries"]) == n
         and list(observed) == plan["ids"][:n], "Incomplete offline diagnostic")
    q = plan["ids"][n]
    t = trial(q,"M")
    folder, = (NEXT/"attempts"/t["id"]).iterdir()
    query, = (row["query"] for row in lines(ORIGINAL/"questions.jsonl") if row["query_id"] == q)
    r = check_attempt(folder,t,query)
    info = read(folder/"branch.json")
    steps = r["usage"][:-1]
    h = info["reused"]
    scope = t["id"]+"/"+folder.name
    need(r["status"] == "failed" and not r["result"] and not path_for(NEXT,t).exists()
         and r["usage"][-1]["type"] == "missing_usage" and info["split"] == h+1
         and info["requests"] == len(steps)+1 and steps[:h] == read(path_for(ORIGINAL/"runs",t))["usage"][:h],
         "Expected an unfinished model path with one local refusal")
    hashes = [sha256(e["responseId"].encode()).hexdigest() for e in steps]
    need(charged.pop(scope,[]) == [(key,{k:e[k] for k in FIELDS})
                 for key,e in zip(hashes[h:],steps[h:])], "Unmatched unfinished fees")
    unfinished = {**amounts(steps[h:]),"question":q,"sharedRequests":h,
                  "traceSha256":digest(trace_for(folder,t)),"resultSha256":digest(path_for(folder,t)),
                  "scope":scope,"credited":list(enumerate(hashes[:h],1))}
    return bind(plan,rec,observed,charged,uncertain,extra,payments,unfinished=unfinished)


def describe(bill, replay, votes):
    rows = bill["rows"]
    ids = list(rows)
    n = len(rows)
    need(list(votes) == ids == list(replay) and
         all(set(v) == set(ARMS) and all(type(x) is bool for x in v.values()) for v in votes.values()),
         "Unknown or missing verdict")
    for q,row in rows.items():
        for a in ARMS:
            need(row[a]["status"] == "completed" or (row[a]["status"] == "budget_exhausted"
                 and not votes[q][a]), "Unknown outcome")
        if replay[q]["split"] is None:
            need(row["C"] == row["M"] and votes[q]["M"] == votes[q]["C"], "Unchanged path differs")

    def summary(arm, chosen):
        selected = [rows[q][arm] for q in chosen]
        total = round(fsum(r["cny"] for r in selected),8)
        upper = round(fsum(r["upperCny"] for r in selected),8)
        correct = [rows[q][arm]["requests"] for q in chosen if votes[q][arm]]
        tokens = {k:sum(r[k] for r in selected) for k in FIELDS}
        need(total == price(tokens), "Post-stop total mismatch")
        return {"n":len(chosen),"correct":len(correct),"cny":total,"upperCny":upper,
                "meanCny":total/len(chosen),"meanUpperCny":upper/len(chosen),
                "meanDecisions":fmean(r["requests"] for r in selected),
                "meanOnCorrect":fmean(correct) if correct else None,
                "exhausted":sum(r["status"]=="budget_exhausted" for r in selected),
                "decisions":sum(r["requests"] for r in selected),"tools":sum(r["tools"] for r in selected),
                "remindersShown":sum(r["remindersShown"] for r in selected),
                "uncachedCny":round(total+.98*tokens["cachedInputTokens"]/1e6,8),**tokens}

    def partition(base, other):
        return {key:[q for q in ids if (votes[q][base],votes[q][other])==pair]
                for key,pair in (("wins",(False,True)),("losses",(True,False)),
                                 ("both",(True,True)),("neither",(False,False)))}

    changed = [q for q in ids if replay[q]["split"] is not None]

    def behavior(eligible, outcome):
        same = [replay[q]["first"] for q in changed]
        need(all(e[a]["delivered"] == 1 and e["M"][eligible] == e["C"][eligible]
                 for e in same for a in ("M","C")), "Unpaired opportunity")
        pairs = [(e["M"][outcome],e["C"][outcome]) for e in same if e["C"][eligible]]
        need(all(a in (0,1) and b in (0,1) for a,b in pairs), "Duplicate first suggestion")
        return {"n":len(pairs),"M":sum(a for a,_ in pairs),"C":sum(b for _,b in pairs),
                "onlyM":pairs.count((1,0)),"onlyC":pairs.count((0,1)),"both":pairs.count((1,1))}

    previous = read(ORIGINAL/"scored.json")
    earlier = {"A":previous["official"],"C":previous["candidates"]["contrast"]}
    arms = {a:summary(a,ids) for a in ARMS}
    low = arms["M"]["correct"]
    return {"all":arms,"reminderEligible":{a:summary(a,changed) for a in ("M","C")},
            "fullVsMuted":partition("M","C"),"mutedVsOfficial":partition("A","M"),
            "readWithinTwo":behavior("withUnopened","readSuggestionWithinTwo"),
            "newSearchWithoutRecurringTerms":behavior("withRecentAssumption","changedAndFoundNewWithinTwo"),
            "regradeDifferences":{a:sum(votes[q][a]!=group[q]["correct"] for q in ids)
                                  for a,group in earlier.items()},
            "possibleMutedCorrectOutOf24":[low,low+24-n]}


def check_endings(rows, endings):
    # Both exhausted decision budgets and max-tokens truncations return
    # budget_exhausted in the pinned runner. Neither produces a scorable answer.
    agent = read(ORIGINAL/"plan.json")["config"]["agent"]
    expected = {f"{q}-{a}-1" for q,r in rows.items() for a in ARMS if r[a]["status"] == "budget_exhausted"}
    need(set(endings) == expected, "Missing or extra termination reason")
    for key,x in endings.items():
        q,a,_ = key.split("-")
        need(x["requests"] == rows[q][a]["requests"] and 0 < x["requests"] <= agent["maxSteps"]
             and 0 <= x["lastOutputTokens"] <= agent["maxTokens"], "Unmatched ending")
        if x["reason"] == "max-tokens":
            need(x["lastOutputTokens"] == agent["maxTokens"], "Unexpected output ceiling")
        else:
            need(x["reason"] == "steps" and x["requests"] == agent["maxSteps"], "Unexpected step ceiling")


def grade(collect):
    questions, bill = close_diagnostic()
    old = read(ORIGINAL/"scored.json")
    need(digest(ORIGINAL/"references.jsonl")==old["review"]["hashes"]["references.jsonl"], "References drift")
    references = [r for r in lines(ORIGINAL/"references.jsonl") if r["query_id"] in questions]
    refs = {r["query_id"]:r["answer"] for r in references}
    need(refs.keys()==questions.keys() and len(refs)==len(references), "Reference scope mismatch")
    save(BASE/"references.jsonl",json_lines(references))
    outputs, endings = {}, {}
    for q,row in bill["rows"].items():
        for a in ARMS:
            folder = muted_folder(q,list(questions)) if a=="M" else ORIGINAL/"runs"
            r = read(path_for(folder,trial(q,a)))
            if row[a]["status"] == "completed":
                outputs[f"{q}-{a}-1"] = r["result"][0]["output"]
            else:
                need(not r["result"], "A scored answer was excluded")
                reason = (r["end_reason"] or {}).get("kind")
                endings[f"{q}-{a}-1"] = {"reason":"max-tokens" if reason=="max-tokens" else "steps",
                    "requests":r["steps"],"lastOutputTokens":r["usage"][-1]["outputTokens"]}
    check_endings(bill["rows"],endings)
    review = review_outputs(BASE,questions,outputs,refs,collect)
    if collect:
        decisions, receipt = review
        votes = {q:{a:decisions.get(f"{q}-{a}-1",False) for a in ARMS} for q in questions}
        replay = dict(read(REPLAY)["entries"])
        result = {"diagnosticBillSha256":digest(BILL),"review":receipt,"votes":votes,"exhaustions":endings,
                  "analysis":describe(bill,replay,votes)}
        save(SCORES,result)
        save(CSV,table(bill,replay,votes))
        verify()


def verify():
    plan, rec = lock()
    bill, proof, scores, sealed = map(read,(BILL,REPLAY,SCORES,BASE/"snapshots.json"))
    rows, unfinished, review = bill["rows"], bill["unfinished"], scores["review"]
    check_endings(rows,scores["exhaustions"])
    replay = dict(proof["entries"])
    n = len(rows)
    need(not bill["complete"] and not sealed["allPairs"] and 9 <= n < 24
         and sealed["completed"] == n == proof["closedPairs"] == len(proof["entries"])
         and bill["notStarted"] == 23-n and bill["localRefusals"] == 1 and bill["refusals"] == 0
         and unfinished["question"] == plan["ids"][n] and list(rows) == list(replay) == plan["ids"][:n]
         and bill["planSha256"] == proof["planSha256"] == digest(PLAN) and proof["modelCalls"] == 0
         and bill["recoverySha256"] == digest(RECOVERY)
         and bill["replaySha256"] == digest(REPLAY) and bill["snapshotsSha256"] == digest(BASE/"snapshots.json")
         and sealed["stopPolicySha256"] == digest(BASE/"stop-policy.md")
         and all(sealed[k] == bill[k] for k in ("recoverySha256","continuationRunsSha256","continuationWitnessSha256"))
         and scores["diagnosticBillSha256"] == digest(BILL), "Unbound diagnostic")
    count = sum(r[a]["status"]=="completed" for r in rows.values() for a in ARMS)
    need(count == review["outputs"] and 0 <= review["adjudications"] <= review["unique"] <= count,
         "Incorrect coverage")
    gap, = bill["interruptions"]
    upper = (gap["promptTokensOnRetry"]+4*4096)/1e6
    need(gap["chargeCny"] is None and gap["upperCny"] == upper and gap["status"] == 522
         and gap["trial"] == trial(plan["ids"][7],"M")["id"], "Incorrect fee interval")
    archive = {a["trial"]:a for a in read(ORIGINAL/"closure.json")["attempts"] if a["published"]}
    for q,row in rows.items():
        info, shared = replay[q], row["shared"]
        need(price(shared) == shared["cny"] and 0 < shared["requests"] == info["reused"] <= row["M"]["requests"]
             and info["requests"] == row["M"]["requests"] and row["M"]["remindersShown"]==0
             and all(0 <= shared[k] <= min(row[a][k] for a in ("M","C")) for k in FIELDS), "Invalid prefix")
        need((info["split"] is None and info["first"] is None and not info["masked"]
              and shared["requests"] == info["requests"] and not row["C"]["remindersShown"])
             or (info["split"] == shared["requests"]+1 <= info["requests"] and info["first"]
                 and 1<=info["masked"]<=2 and row["C"]["remindersShown"]>0), "Invalid split")
        for arm in ARMS:
            old = archive[trial(q,arm)["id"]]
            if arm != "M":
                need(all(old[k]==row[arm][k] for k in (*FIELDS,"requests","cny","status")), "Control changed")
            extra = upper if arm=="M" and old["trial"]==gap["trial"] else 0
            need(0 < price(row[arm]) == row[arm]["cny"] and round(row[arm]["cny"]+extra,8) == row[arm]["upperCny"],
                 "Unreconciled fee")
    need(price(unfinished)==unfinished["cny"] and proof["matchedPaid"]==bill["http"]-1==
         unfinished["requests"]+sum(r["M"]["requests"]-r["shared"]["requests"] for r in rows.values())
         and all(bill["new"+suffix]==round(unfinished["cny"] + fsum(r["M"][key]-r["shared"]["cny"]
                    for r in rows.values()),8) for suffix,key in (("Cny","cny"),("UpperCny","upperCny")))
         and rec["knownCny"]<=bill["newCny"]<plan["budget"]["stopCny"]<=bill["newUpperCny"]<=plan["budget"]["hardCny"],
         "Unreconciled stopped run")
    need(describe(bill,replay,scores["votes"]) == scores["analysis"]
         and CSV.read_text() == table(bill,replay,scores["votes"]), "Diagnostic drift")
    print("Incomplete development ablation.",n,"of 24. All physical costs",bill["newCny"],"to",bill["newUpperCny"])
    for a,r in scores["analysis"]["all"].items():
        print(a,r["correct"],"/",r["n"],"known",r["cny"],"upper",r["upperCny"],"exhausted",r["exhausted"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=["close","prepare","collect","verify"])
    cmd = parser.parse_args().command
    if cmd == "close":
        close_diagnostic()
    elif cmd == "verify":
        verify()
    else:
        grade(cmd=="collect")
