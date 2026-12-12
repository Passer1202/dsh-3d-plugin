"""Check the complete Flash development run, then issue or collect two blind reviews."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from math import isclose
from pathlib import Path
import runpy
from statistics import fmean
import subprocess
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
PACKET = HERE / "blind"
REVIEWS = HERE / "reviews"
V12 = runpy.run_path(str(HERE.parent / "score.py"))
V10 = runpy.run_path(str(HERE.parents[1] / "iteration-v10/compare-versions.py"))
COMMON, LABELS = V12["COMMON"], V12["LABELS"]
blind, paired = COMMON["blind"], COMMON["paired"]
read, lines, sha, save = (V12[key] for key in ("read", "lines", "sha", "save"))
from independent_reviews import prepare_reviews

WEEKEND = {"input": 1, "cachedInput": 0.02, "output": 4}
BEIJING = timezone(timedelta(hours=8))


def cost(event, rates):
    input_tokens, cached, output = (event[k] for k in ("inputTokens", "cachedInputTokens", "outputTokens"))
    if any(type(n) is not int or n < 0 for n in (input_tokens, cached, output)) or cached > input_tokens:
        raise ValueError("Invalid or incomplete Flash token usage.")
    return ((input_tokens - cached) * rates["input"] + cached * rates["cachedInput"]
            + output * rates["output"]) / 1_000_000


def spend(events):
    if any(event["role"] not in ("agent", "checker") for event in events):
        raise ValueError("Unexpected Flash usage role.")
    known = [event for event in events if event["type"] == "usage"]
    return {"agentRequests": sum(event["role"] == "agent" for event in known),
            "checkerRequests": sum(event["role"] == "checker" for event in known),
            "missingUsage": len(events) - len(known),
            **{k: sum(event[k] for event in known) for k in ("inputTokens", "cachedInputTokens", "outputTokens")},
            "observedPeakUsd": round(sum(cost(event, paired.FLASH_RATES) for event in known), 12),
            "observedWeekendCny": round(sum(cost(event, WEEKEND) for event in known), 12)}


def check_requests(events):
    requests = lines(RUNS / "requests.jsonl")
    if (not requests or any(type(row["id"]) is not int for row in requests)
            or sorted(row["id"] for row in requests) != list(range(1, len(requests) + 1))):
        raise ValueError("Missing or duplicate Flash request IDs.")
    statuses, charges = Counter(), Counter()
    for row in requests:
        status, charge = row["status"], row["estimatedCny"]
        if (type(status) is not int or not 100 <= status < 600 or not COMMON["valid_cost"](charge)
                or type(row["startedAtMs"]) is not int or row["at"] < row["startedAtMs"]):
            raise ValueError("An unfinished Flash request or missing charge needs reconciliation.")
        when = datetime.fromtimestamp(row["startedAtMs"] / 1000, BEIJING)
        if when.weekday() < 5:
            raise ValueError("The weekend rate does not cover this Flash request.")
        statuses[status] += 1
        if 200 <= status < 300 or charge:
            charges[round(charge, 12)] += 1
    # HTTP completion order can differ from trial order. Match the whole multiset.
    expected = Counter(round(cost(event, WEEKEND), 12) for event in events if event["type"] == "usage")
    if charges != expected:
        raise ValueError("Flash HTTP charges differ from agent and checker usage across all attempts.")
    failed = [row for row in requests if not 200 <= row["status"] < 300]
    return {"requests": len(requests), "statuses": dict(sorted(statuses.items())),
            "failedRequests": len(failed), "failedRequestCny": round(sum(r["estimatedCny"] for r in failed), 12),
            "totalCny": round(sum(r["estimatedCny"] for r in requests), 12)}


def trace_usage(path, trial, query, *, partial=False):
    usage = []
    with path.open("rb") as trace:
        for index, line in enumerate(trace):
            if partial and not line.endswith(b"\n"):
                break
            event = json.loads(line, object_pairs_hook=blind.unique_object)
            if not index and (event.get("type") != "start" or event.get("trial") != trial
                              or event.get("question") != query):
                raise ValueError(f'Wrong trial or question in trace for {trial["id"]}.')
            if event["type"] in ("usage", "missing_usage"):
                event.pop("timeMs", None)
                usage.append(event)
    return usage


def check_attempts(manifest, questions):
    published, discarded = [], []
    attempts = RUNS / "attempts"
    if {p.name for p in attempts.iterdir() if p.is_dir()} != {t["id"] for t in manifest["schedule"]}:
        raise ValueError("Flash attempt directories differ from the frozen schedule.")
    retries = 0
    for trial in manifest["schedule"]:
        tid, qid, side = (trial[key] for key in ("id", "queryId", "condition"))
        result = Path(f"repeat-1/{side}/{qid}.json")
        trace = Path(f"traces/{tid}.jsonl")
        query = questions[qid]["query"]
        usage = trace_usage(RUNS / trace, trial, query)
        if not any(event["role"] == "agent" for event in usage) or usage != read(RUNS / result)["usage"]:
            raise ValueError(f"Published trace and usage are incomplete or differ for {tid}.")
        published.extend(usage)
        matches = 0
        for attempt in (attempts / tid).iterdir():
            if not attempt.is_dir():
                continue
            if (attempt / result).is_file() and (attempt / result).samefile(RUNS / result):
                if not (attempt / trace).samefile(RUNS / trace):
                    raise ValueError(f"Wrong published trace for {tid}.")
                matches += 1
                continue
            retries += 1
            record = read(attempt / result) if (attempt / result).exists() else None
            extra = (trace_usage(attempt / trace, trial, query, partial=record is None)
                     if (attempt / trace).exists() else [])
            if record is not None and (record["trial_id"] != tid or record["query_id"] != qid
                                       or record["condition"] != side or record["repeat"] != trial["repeat"]
                                       or record["status"] not in blind.RUN_STATUSES or record["status"] in paired.USABLE
                                       or record["usage"] != extra):
                raise ValueError(f"Ambiguous or inconsistent retry for {tid}.")
            discarded.extend(extra)
        if matches != 1:
            raise ValueError(f"Expected one published attempt for {tid}.")
    return {"trialRetries": retries, "published": spend(published), "discardedAttempts": spend(discarded),
            "allAttempts": spend(published + discarded), "http": check_requests(published + discarded)}


def checked_inputs():
    protocol = HERE / "protocol.json"
    plan = paired.load_protocol(protocol, "development")
    manifest, _ = paired.verify_completed_run(RUNS, protocol, plan, "development")
    ids = plan["cohorts"]["development"]
    old = paired.load_protocol(LABELS["PROTOCOL"], "development")
    selection = old["developmentSelection"]
    question_map = LABELS["INPUT"]["question_map"]
    archived = question_map(lines(LABELS["QUESTIONS"]))
    questions = question_map(lines(HERE / "questions.jsonl"))
    if (plan.get("developmentOnly") is not True or plan["model"] != paired.MODELS["deepseek"]
            or len(ids) != 12 or ids != selection["reusedQuestionIds"][:12]
            or list(archived) != old["cohorts"]["development"] or selection["questionSha256"] != sha(LABELS["QUESTIONS"])
            or list(questions) != ids or questions != {qid: archived[qid] for qid in ids}
            or plan["questionSha256"] != sha(HERE / "questions.jsonl")
            or manifest["questionSha256"] != plan["questionSha256"] or manifest["split"]["dev"] != ids
            or manifest["config"]["detector"].get("focusRepeatedDocument", False)
            or read(HERE / "plan.json") != {k: v for k, v in manifest.items() if k != "startedAt"}):
        raise ValueError("Flash input or completed manifest differs from the frozen development comparison.")
    billing = check_attempts(manifest, questions)
    if (RUNS / ".runner-active").exists():
        raise ValueError("Wait for the Flash runner to exit.")
    # Only now open archived labels. The v12 helper needs its original, full question map.
    labels = LABELS["original_labels"](old, archived)
    references = {qid: {**questions[qid], "answer": labels[qid]} for qid in ids}
    answers = {t["id"]: answer for t in manifest["schedule"] if (answer := blind.final_answer(RUNS, t))}
    return plan, manifest, billing, references, answers


def review_packet(answers, references, collect):
    shard = PACKET / "shard-01.jsonl"
    if not collect and not PACKET.exists():
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "references.jsonl"
            blind.write_private(path, blind.json_lines(references.values()))
            blind.prepare(RUNS, path, PACKET, shards=1, conditions=paired.CONDITIONS)
    mapping = read(PACKET / "private-map.json")["trials"]
    rows = lines(shard)
    if (len(mapping) != len(answers) or set(mapping.values()) != answers.keys()
            or len(rows) != len(mapping) or {r["id"] for r in rows} != mapping.keys()
            or list(PACKET.glob("shard-*.jsonl")) != [shard]):
        raise ValueError("Blind packet does not cover the completed Flash answers.")
    for row in rows:
        tid = mapping[row["id"]]
        ref = references[tid.split("-")[0]]
        if row != {"id": row["id"], "question": ref["query"], "reference_answer": ref["answer"],
                   "model_answer": answers[tid]}:
            raise ValueError("Changed anonymous question, reference or response.")
    print(f"Verified {len(answers)} anonymous answers from {len(references)} pairs.")
    return prepare_reviews(REVIEWS, shard, collect_votes=collect)


def reveal(answers, references, rounds):
    with TemporaryDirectory() as temporary:
        paths = {}
        for name, decisions in rounds.items():
            paths[name] = [Path(temporary) / f"{name}.jsonl"]
            blind.write_private(paths[name][0], blind.json_lines(
                {"id": key, "correct": decisions[key]} for key in sorted(decisions)))
        output = Path(temporary) / "judgments.jsonl"
        COMMON["reveal"](PACKET, answers, {k: v["query"] for k, v in references.items()},
                         [paths["review-1"], paths["review-2"]], paths.get("adjudicated"), output)
        save(HERE / "judgments.jsonl", output.read_text())
        return {row["trial_id"]: row for row in lines(output)}


def metrics(node, plan, manifest, answers, votes):
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "metrics.json"
        subprocess.run([node, str(V12["EVAL"] / "metrics.mjs"), "--runs", str(RUNS),
                        "--qrels", str(COMMON["QRELS"]), "--judgments", str(HERE / "judgments.jsonl"),
                        "--output", str(path)], check=True)
        models = ["codex-session-double-blind"] if votes else []
        _, rows = V10["metric_rows"](path, RUNS, manifest, plan, answers, models)
        for tid, row in rows.items():
            usage = spend(row["observedUsage"])
            if (row["correct"] is not votes.get(tid, {}).get("correct", False)
                    or not isclose(row["estimatedUsdLowerBound"], usage["observedPeakUsd"], abs_tol=1e-12)):
                raise ValueError(f"Verdict or peak USD estimate mismatch for {tid}.")
            row["estimatedWeekendCny"] = usage["observedWeekendCny"] if row["estimatedUsd"] is not None else None
        save(HERE / "metrics.json", path.read_text())
    return rows


def summarize(plan, rows, billing, votes):
    ids = plan["cohorts"]["development"]
    sides = {name: {qid: rows[f"{qid}-{side}-1"] for qid in ids}
             for side, name in zip(paired.CONDITIONS, ("official", "current"))}
    compared = COMMON["compare"](ids, sides["official"], sides["current"], "official", "current", plan)
    results = {}
    for name, table in sides.items():
        group = list(table.values())
        costs = [r["estimatedWeekendCny"] for r in group]
        results[name] = {**V12["totals"](group), "meanWeekendCny": fmean(costs) if None not in costs else None,
                         "usage": spend([event for r in group for event in r["observedUsage"]])}
    fields = ("correct", "steps", "stepsToCorrectAnswer", "status", "estimatedUsd", "estimatedWeekendCny",
              "search", "read")
    questions = {qid: {name: {k: table[qid][k] for k in fields} for name, table in sides.items()} for qid in ids}
    files = ["protocol.json", "plan.json", "questions.jsonl", "runs/manifest.json", "runs/complete.json",
             "runs/requests.jsonl", "blind/shard-01.jsonl", "judgments.jsonl", "metrics.json"]
    files.extend(f"reviews/{name}/{kind}.jsonl" for name in ("review-1", "review-2", "adjudicated")
                 if (REVIEWS / name).exists() for kind in ("input", "votes"))
    result = {"developmentOnly": True, "model": plan["model"], "blindAnswers": len(votes),
              "reviewProtocol": {"requestedModel": "gpt-6.2-sol", "requestedEffort": "ultra",
                                 "independentReviews": 2, "adjudication": "disagreements only"},
              "adjudications": sum(r["adjudicated"] for r in votes.values()),
              "hashes": {p: sha(HERE / p) for p in files},
              "peakUsdPerMillion": paired.FLASH_RATES, "weekendCnyPerMillion": WEEKEND,
              "billing": billing, "results": results,
              "currentVsOfficial": {k: compared[k] for k in ("accuracy", "cost")}, "questions": questions}
    save(HERE / "analysis.json", json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps({"results": results, "billing": billing}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "assess"))
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    try:
        plan, manifest, billing, references, answers = checked_inputs()
        rounds = review_packet(answers, references, args.action == "assess")
        if args.action == "assess":
            votes = reveal(answers, references, rounds)
            summarize(plan, metrics(args.node, plan, manifest, answers, votes), billing, votes)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
