"""Recompute the frozen Flash comparison from public files. No network or model calls."""
import argparse
from hashlib import sha256
from math import fsum, isclose
import random
from statistics import fmean, median
import subprocess

from freeze import (BENCH, COMMIT, HERE, LIMIT_CNY, N, ROOT, SEED, protocol, read_json, require)
from confirmation import assess, check_schedule, load_protocol, rank_ids
from prepare import evidence_path, verify_split

LOCK = "f89bb87980bcfc1ca99be19bab339afd300128ab"
SIDES = {"A": "official", "C": "candidate"}


def digest(name):
    return sha256((HERE / name).read_bytes()).hexdigest()


def verify_design(plan, run, data, git, pool):
    draw = load_protocol(HERE / "selection.json", "confirmation")
    receipt = read_json(HERE / "question-provenance.json")
    require(plan == protocol(draw, receipt["questionSha256"]) and plan["seed"] == SEED
            and plan["profile"] == "split-fast" and plan["model"] == "deepseek-flash"
            and run["confirmationCohort"] == "confirmation" and run["flashStopCny"] == LIMIT_CNY
            and run["confirmationProtocolSha256"] == digest("protocol.json"), "Frozen design")
    ids = plan["cohorts"]["confirmation"]
    split = read_json(ROOT / "evaluation/split.json")
    prior = set(split["dev"] + split["formal"] + split["replay_pool"])
    for version in (9, 10, 12):
        history = read_json(BENCH / f"iteration-v{version}/protocol.json")
        prior.update(history["excludedQuestionIds"])
        for rows in history["cohorts"].values():
            prior.update(rows)
    require(len(prior) == 272 and sorted(prior) == plan["excludedQuestionIds"] and not prior.intersection(ids)
            and len(ids) == N and len(plan["cohorts"]["development"]) == 2, "Historical overlap")
    if pool:
        upstream = BENCH / "upstream"
        verify_split(upstream, split)
        all_ids = {s.split()[0] for s in evidence_path(upstream, split).read_text().splitlines() if s.strip()}
        require(len(all_ids) == 830 and prior <= all_ids
                and rank_ids(all_ids - prior, SEED)[:N+2] == plan["cohorts"]["development"] + ids, "Draw")
    shards = receipt["shards"]
    require(len({shard["path"] for shard in shards}) == len(shards) == 6
            and sorted(q for shard in shards for q in shard["selectedQuestionIds"]) == sorted(ids)
            and all([r["field"] for r in s["ranges"]] == ["footer-length", "footer", "query_id", "query"]
                    for s in shards), "Question-only columns")
    require(plan["questionSha256"] == data["questionSha256"] == run["questionSha256"] == data["hashes"]["questions.jsonl"]
            and run["split"]["dev"] == ids == list(data["questions"])
            and data["frozenRevision"] == COMMIT and data["profile"] == plan["profile"]
            and data["model"] == plan["model"], "Input or model")
    for name in ("selection.json", "protocol.json", "plan.json", "question-provenance.json"):
        require(data["hashes"][name] == digest(name), name)
    check_schedule(run["schedule"], plan, "confirmation")
    require([r["queryId"] for r in run["schedule"]] == [q for q in ids for _ in range(2)]
            and [r["condition"] for r in run["schedule"]] == list("ACCA") * (N // 2), "Pair order")
    old = read_json(BENCH / "iteration-v14/split-fast/plan.json")
    require(all(run[key] == old[key] for key in ("config", "nodeVersion", "systemPrompt"))
            and run["sourceHashes"].keys() == old["sourceHashes"].keys(), "Changed configuration")
    if git:
        def show(ref):
            return subprocess.check_output(["git", "show", ref], cwd=ROOT)
        require(subprocess.check_output(["git", "rev-parse", LOCK + "^"], cwd=ROOT, text=True).strip() == COMMIT,
                "Wrong parent of design lock")
        for name, value in run["sourceHashes"].items():
            require(sha256(show(COMMIT + ":" + name)).hexdigest() == value, name)
        for name in ("freeze.py", "selection.json", "plan.json", "protocol.json", "question-provenance.json"):
            path = HERE / name
            require(show(LOCK + ":" + path.relative_to(ROOT).as_posix()) == path.read_bytes(), name)


def check_side(label, data, trace, diag):
    items = [pair[label] for pair in data["questions"].values()]
    totals = data["results"][label]
    usage = totals["usage"]
    times, phases = [], []
    for q, pair in data["questions"].items():
        record = pair[label]
        part = trace["questions"][q][label]
        times.append(part["elapsedMs"])
        stats = part["phases"]
        phases.append(stats)
        require(list(stats) in (["initial"], ["initial", "recovery"], ["initial", "recovery", "followup"])
                and all(all(type(v) is int and v >= 0 for v in p.values())
                        and p["cachedInputTokens"] <= p["inputTokens"]
                        and p["pivot"] <= p["search"] and p["focused"] + p["preview"] <= p["read"]
                        for p in stats.values()), "Invalid phase totals")
        require(record["status"] == "completed" and type(record["correct"]) is bool
                and 0 < record["steps"] <= 100
                and record["stepsToCorrectAnswer"] == (record["steps"] if record["correct"] else None), "Answer")
        def count(key):
            return sum(x[key] for x in stats.values())
        # Use hundredths of a micro-yuan. The three rates are 1, 0.02 and 4 CNY per million.
        cny = (100*count("inputTokens") - 98*count("cachedInputTokens") + 400*count("outputTokens")) / 10**8
        require(all(count(k) == record[k] for k in ("steps", "search", "read"))
                and cny == record["estimatedWeekendCny"] and isclose(0.3*cny, record["estimatedUsd"], abs_tol=1e-12)
                and count("newHits") / trace["questions"][q]["referenceCount"] == diag["questions"][q][label]["evidenceRecall"]
                and count("newReads") <= count("newHits"), f"Trace totals for {q} {label}")
    s = trace["summary"][label]
    require((fmean(times), median(times), max(times)) == (s["meanMs"], s["medianMs"], s["maxMs"])
            and s["phases"] == {k: sum(k in p for p in phases) for k in ("initial", "recovery", "followup")}
            and s["automatic"] == {k: sum(v[k] for p in phases for v in p.values()) for k in ("pivot", "preview", "focused")},
            "Timing or route totals")
    for k in ("inputTokens", "cachedInputTokens", "outputTokens"):
        require(sum(v[k] for p in phases for v in p.values()) == usage[k], "Token counts")
    correct = [i for i in items if i["correct"]]
    require(len(correct) == totals["correct"] and totals["accuracy"] == len(correct)/N
            and totals["questions"] == len(items) == N and totals["budgetExhausted"] == 0
            and sum(i["steps"] for i in items) == usage["agentRequests"]
            and all(sum(i[k] for i in items) == totals[k] for k in ("read", "search"))
            and fmean(i["steps"] for i in correct) == diag["summary"][label]["meanStepsCorrect"]
            and usage["checkerRequests"] == usage["missingUsage"] == 0
            and isclose(fmean(i["estimatedWeekendCny"] for i in items), totals["meanWeekendCny"], abs_tol=1e-12)
            and round(sum(i["estimatedWeekendCny"] for i in items), 8) == usage["observedWeekendCny"], label)
    print(label, len(correct), "/", N, usage["observedWeekendCny"], "CNY,", totals["search"] + totals["read"], "tools")


def verify(git=False, pool=False):
    plan = load_protocol(HERE / "protocol.json", "confirmation")
    run, data, diag, trace = [read_json(HERE / (k + ".json")) for k in ("plan", "analysis", "diagnostics", "trace-summary")]
    verify_design(plan, run, data, git, pool)
    require(diag["analysisSha256"] == trace["analysisSha256"] == digest("analysis.json")
            and trace["questions"].keys() == diag["questions"].keys() == data["questions"].keys()
            and data["blindAnswers"] == 2*N and data["reviewProtocol"] == plan["review"] and not data["adjudications"]
            and data["weekendCnyPerMillion"] == {"input": 1, "cachedInput": 0.02, "output": 4}, "Scoring receipts")
    for label in SIDES.values():
        check_side(label, data, trace, diag)
    b = data["billing"]
    u = b["published"]
    for key in ("agentRequests", "inputTokens", "cachedInputTokens", "outputTokens", "observedWeekendCny"):
        require(round(sum(r["usage"][key] for r in data["results"].values()), 8) == u[key], key)
    require(u == b["allAttempts"] and not b["trialRetries"] and not b["thresholdReached"]
            and u["observedWeekendCny"] == b["incrementalWeekendCny"] == b["http"]["totalCny"] < b["flashStopCny"] == LIMIT_CNY
            and b["http"]["requests"] == u["agentRequests"] and b["http"]["statuses"] == {"200": u["agentRequests"]}
            and b["http"]["failedRequests"] == b["discardedAttempts"]["agentRequests"] == 0, "Full cost reconciliation")
    rows = [{**trial, **data["questions"][trial["queryId"]][SIDES[trial["condition"]]]} for trial in run["schedule"]]
    comparison = assess(rows, plan, "confirmation")
    pairs = [(r["official"]["estimatedWeekendCny"], r["candidate"]["estimatedWeekendCny"]) for r in data["questions"].values()]
    criteria = plan["criteria"]
    rng = random.Random(criteria["bootstrapSeed"])
    samples = []
    for _ in range(criteria["bootstrapDraws"]):
        a, c = zip(*rng.choices(pairs, k=N))
        # Use compensated sums so Python versions before 3.12 get the same quantiles.
        samples.append(1 - fsum(c)/fsum(a))
    samples.sort()
    tail = (1 - criteria["costBootstrapConfidence"])/2
    comparison["cost"]["relativeSavingInterval95"] = [samples[int(p*(len(samples)-1))] for p in (tail, 1-tail)]
    acc, cost = comparison["accuracy"], comparison["cost"]
    screen = (acc["candidateCorrect"] - acc["baselineCorrect"] >= plan["screen"]["minimumCorrectDelta"]
              and cost["relativeSaving"] >= plan["screen"]["minimumRelativeSaving"])
    require(comparison == data["candidateVsOfficial"] and data["screen"] == plan["screen"]
            and screen == data["screenPassed"] and diag["summary"]["cheaperPairs"] == sum(a > c for a, c in pairs),
            "Paired analysis")
    print("Paired p =", acc["exactMcNemarTwoSidedP"], "saving =", round(cost["relativeSaving"]*100, 2),
          "%, screen =", screen, "joint test =", comparison["confirmatorySuccess"])
    omitted = [1 - fsum(c for _, c in keep) / fsum(a for a, _ in keep)
               for i in range(N) for keep in [pairs[:i] + pairs[i+1:]]]
    print(f"Leave-one-out savings: {min(omitted):.1%} to {max(omitted):.1%}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--git", action="store_true", help="Verify the original source and pre-run Git snapshots")
    parser.add_argument("--pool", action="store_true", help="Repeat the draw with the pinned local upstream checkout")
    args = parser.parse_args()
    verify(args.git, args.pool)
