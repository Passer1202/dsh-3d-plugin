"""Recompute the development scoreboard using only published aggregates. No API keys or datasets."""
from decimal import Decimal as D
from hashlib import sha256
import json
from math import comb
from pathlib import Path
import argparse
import subprocess

HERE = Path(__file__).resolve().parent


def read(file):
    return json.loads((HERE / file).read_bytes(), parse_float=D)


def digest(file):
    return sha256((HERE / file).read_bytes()).hexdigest()


def equal(a, b, item):
    if a != b:
        raise ValueError(f"Check failed for {item}, {a} != {b}")


def priced(row):
    cached = row["cachedInputTokens"]
    amount = (row["inputTokens"] - cached + D(".02") * cached + 4 * row["outputTokens"]) / 1_000_000
    equal(row["observedWeekendCny"], amount, "token price")
    equal(row["missingUsage"], 0, "usage coverage")
    return amount


def verify(check_sources=False):
    launched, charges, summary = 0, D(0), {}
    for study in ("leads", "entities", "bridge"):
        record = read(study+"/recall.json")
        equal(record["plannerCalls"], 12, study)
        launched += record["plannerCalls"]
        charges += record["plannerCny"]
    baseline = read("../iteration-v12/flash/analysis.json")
    frozen = read("../iteration-v13/balanced/analysis.json")
    for profile in ("split", "split-focus", "split-plus", "split-fast"):
        d, plan, diag, protocol = (read(f"{profile}/{s}.json") for s in ("analysis","plan","diagnostics","protocol"))
        for name in ("plan.json", "protocol.json"):
            equal(d["hashes"][name], digest(profile+"/"+name), name)
        if check_sources:
            commit = {"split":"1dae9f7","split-focus":"1700a40","split-plus":"9ec207c","split-fast":"43f58e5"}[profile]
            for name, expected in plan["sourceHashes"].items():
                frozen_file = subprocess.check_output(["git","show",commit+":"+name], cwd=HERE.parents[2])
                equal(sha256(frozen_file).hexdigest(),expected,commit+" "+name)
        equal(plan["confirmationProtocolSha256"], d["hashes"]["protocol.json"], "plan protocol")
        equal(plan["config"]["detector"]["flashProfile"], profile, "profile")
        equal(diag["analysisSha256"], digest(profile+"/analysis.json"), "diagnostics")
        equal(d["reusedOfficial"]["analysisSha256"], digest("../iteration-v12/flash/analysis.json"), "official")
        equal(d["blindAnswers"], 12, "blind coverage")
        equal(d["reviewProtocol"]["independentReviews"], 2, "blind review")
        equal(d["adjudications"], 0, "disagreements")
        equal(d["developmentOnly"], True, "cohort")
        equal(d["weekendCnyPerMillion"], {"input":1,"cachedInput":D(".02"),"output":4}, "rate")
        equal(d["questionSha256"], frozen["questionSha256"], "question file")
        equal(list(d["questions"]), protocol["cohorts"]["development"], "order")
        if len(set(d["questions"])) != 12:
            raise ValueError("Require 12 paired questions")
        for key, pair in d["questions"].items():
            equal(pair["official"], baseline["questions"][key]["official"], "baseline result")
        for side, label in (("official","official"),("candidate",profile)):
            answers = [r[side] for r in d["questions"].values()]
            row = d["results"][side]
            cost = priced(row["usage"])
            equal(sum(r["estimatedWeekendCny"] for r in answers),cost,"question charges")
            equal(sum(r["correct"] for r in answers),row["correct"],"correct count")
            equal({r["status"] for r in answers},{"completed"},"completed questions")
            equal(sum(r["steps"] for r in answers),row["usage"]["agentRequests"],"decisions")
            equal(row["usage"]["checkerRequests"],0,"checker calls")
            equal(d["candidateVsOfficial"]["accuracy"]["correctAnswerSteps"][side],
                  {q:r[side]["steps"] for q,r in d["questions"].items() if r[side]["correct"]}, "correct steps")
            summary[label] = {"correct":row["correct"],"cny":cost,"tools":sum(r["read"]+r["search"] for r in answers),
                              "decisions":row["usage"]["agentRequests"]}
        official, candidate = summary["official"], summary[profile]
        delta = [int(r["candidate"]["correct"]) - int(r["official"]["correct"]) for r in d["questions"].values()]
        wins, losses = delta.count(1), delta.count(-1)
        n = wins+losses
        p = min(D(1), D(2 * sum(comb(n,k) for k in range(min(wins,losses)+1))) / D(2**n))
        equal(d["candidateVsOfficial"]["accuracy"]["exactMcNemarTwoSidedP"],p,"McNemar")
        saving = 1-candidate["cny"]/official["cny"]
        if abs(d["candidateVsOfficial"]["cost"]["relativeSaving"]-saving)>D("1e-12"):
            raise ValueError("Cost comparison differs")
        equal(d["developmentGatePassed"], wins >= losses and saving >= D(".25"), "development gate")
        b = d["billing"]
        equal(b["published"],d["results"]["candidate"]["usage"],"total usage")
        equal(b["trialRetries"],0,"retries")
        equal(b["thresholdReached"],False,"stop threshold")
        equal(b["flashStopCny"],plan["flashStopCny"],"budget")
        parts = [b[name] for name in ("reusedFirstPass","reusedFollowups","incrementalUsage") if name in b]
        equal(sum(priced(r) for r in parts),candidate["cny"],"replayed plus fresh charges")
        for field in ("agentRequests","inputTokens","outputTokens","cachedInputTokens"):
            equal(sum(r[field] for r in parts), b["published"][field],field)
        additional = priced(b["incrementalUsage"])
        equal(additional,b["incrementalWeekendCny"],"new usage")
        equal(additional,b["http"]["totalCny"],"new transport charges")
        equal(b["http"]["requests"],b["incrementalUsage"]["agentRequests"],"new request count")
        equal(b["http"]["statuses"],{"200":b["http"]["requests"]},"HTTP statuses")
        launched += b["http"]["requests"]
        charges += additional
        if profile=="split-fast":
            selection = protocol["profileSelection"]
            equal(selection["maximumTotalCnyExclusive"],summary["split-plus"]["cny"],"reference cost")
            equal(selection["minimumCorrect"],summary["split-plus"]["correct"],"reference accuracy")
            equal(d["selectedOverReference"],candidate["correct"]>=selection["minimumCorrect"] and
                  candidate["cny"] < selection["maximumTotalCnyExclusive"],"selection")
            def savings(pair):
                return pair["official"]["estimatedWeekendCny"]-pair["candidate"]["estimatedWeekendCny"]
            pairs = sorted(d["questions"].values(),key=savings,reverse=True)
            largest = sum(map(savings,pairs[:2]))
            remaining = sum(pair["official"]["estimatedWeekendCny"] for pair in pairs[2:])
            sensitivity = {"shareFromTwoLargestSavings":round(largest/sum(map(savings,pairs)),6),
                           "savingOnRemainingTen":round(sum(map(savings,pairs[2:]))/remaining,6)}

    for label, path in (("split-plus","same-access.json"),("split-fast","same-access-fast.json")):
        grouped = read(path)
        selected = {}
        for key, expected in grouped["questions"].items():
            source = expected["pick"]
            if source not in ("split",label):
                raise ValueError("Unexpected source for fixed-access comparison")
            equal(expected["traceSha256"],read(source+"/diagnostics.json")["questions"][key]["candidate"]["traceSha256"],
                  "ablation trace")
            entry = selected[key] = read(source+"/analysis.json")["questions"][key]["candidate"]
            for a,b in (("correct","correct"),("steps","steps"),("cny","estimatedWeekendCny")):
                equal(expected[a], entry[b], "retained observation")
        equal(set(selected),set(baseline["questions"]),"matched-access coverage")
        equal(grouped["correct"],sum(x["correct"] for x in selected.values()),"matched-access score")
        equal(grouped["costCny"],sum(x["estimatedWeekendCny"] for x in selected.values()),"matched-access cost")
        equal(grouped["tools"],sum(x["search"]+x["read"] for x in selected.values()),"matched-access tools")
        equal(grouped["steps"],sum(x["steps"] for x in selected.values()),"matched-access steps")
    native = read("native-replay.json")
    equal(native["modelRequests"],0,"offline replay")
    for name, side in (("official","official"),("fast","candidate"),("openingOnly","candidate")):
        equal(set(native["results"][name]),set(baseline["questions"]),"replay coverage")
        for key, observed in native["results"][name].items():
            variants = ["split-fast","split"] if name=="openingOnly" else ["split-fast"]
            source = next(p for p in variants if observed["traceSha256"] ==
                          read(p+"/diagnostics.json")["questions"][key][side]["traceSha256"])
            row = read(source+"/analysis.json")["questions"][key][side]
            equal(observed["steps"],row["steps"],"native replay steps")
            equal(observed["tools"],row["search"]+row["read"],"native replay tools")
            if name=="openingOnly":
                expected = read("same-access-fast.json")["questions"][key]
                equal((row["steps"],row["correct"],row["estimatedWeekendCny"]),
                      (expected["steps"],expected["correct"],expected["cny"]),"matched replay outcome")
    print(json.dumps({"newRequests":launched,"incrementalCny":charges,"fullMethods":summary,
                      "costSensitivity":sensitivity},default=str,indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-sources",action="store_true",help="Also verify the four frozen Git snapshots")
    verify(parser.parse_args().check_sources)
