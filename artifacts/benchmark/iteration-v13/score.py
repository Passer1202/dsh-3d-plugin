"""Verify one completed Flash candidate, privately review C, and pair it with archived A."""

import argparse
import importlib.util
import json
from math import isclose
from pathlib import Path
import random
import re
from statistics import fmean
import subprocess
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
V12 = HERE.parent / "iteration-v12"
ARCHIVE = V12 / "flash"
ARCHIVE_SHA = "91866a192afe2ef614fa26ae0cb5045af1853ac10ac5bb60407ec88651024f3b"


def load(path):
    # Each v12 helper uses module-local directories. Keep candidate and archive isolated.
    spec = importlib.util.spec_from_file_location("v12_score", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


source = load(ARCHIVE / "score.py")
blind, paired = source.blind, source.paired
read, lines, sha, save = source.read, source.lines, source.sha, source.save
from independent_reviews import prepare_reviews


def candidate(root):
    flash = load(V12 / "flash/score.py")
    flash.HERE, flash.RUNS = root, root / "runs"
    flash.PACKET, flash.REVIEWS = root / "blind", root / "reviews"
    return flash


def check_budget(requests, limit):
    if not source.COMMON["valid_cost"](limit) or not limit:
        raise ValueError("Missing or invalid Flash spending threshold.")
    # The transport records completions. An in-flight request can finish above the limit.
    total, reached = 0.0, None
    for request in requests:
        if type(request["at"]) is not int:
            raise ValueError("Missing Flash request completion timestamp.")
        total += request["estimatedCny"]
        if total >= limit and reached is None:
            reached = request["at"]
    if reached is not None and any(r["startedAtMs"] > reached for r in requests):
        raise ValueError("Flash requests started after reaching the frozen spending threshold.")
    return {"flashStopCny": limit, "thresholdReached": reached is not None,
            "incrementalWeekendCny": round(total, 12)}


def verify_baseline(runs, trials, baseline, questions):
    if set(baseline) != {t["id"] for t in trials}:
        raise ValueError("Expected a frozen A record and trace for every pair.")
    for trial in trials:
        tid, qid = trial["id"], trial["queryId"]
        result = Path(f"repeat-1/A/{qid}.json")
        trace = Path(f"traces/{tid}.jsonl")
        if (any((runs / p).is_symlink() or not (runs / p).samefile(ARCHIVE / "runs" / p)
                for p in (result, trace))
                or baseline[tid] != {"resultSha256": sha(runs / result), "traceSha256": sha(runs / trace)}
                or source.trace_usage(runs / trace, trial, questions[qid]["query"]) != read(runs / result)["usage"]):
            raise ValueError(f"Archived A record or trace differs for {tid}.")


def trace_events(path):
    events = lines(path)
    for event in events:
        event.pop("timeMs", None)
    return events


def retained_prefix(events, before, frozen, max_steps):
    """Verify a cut at a complete, search-heavy batch, with room to answer."""
    stop = frozen.get("retainedEvents")
    if (type(stop) is not int or stop <= 0 or stop >= len(events)
            or frozen["retry"] != (stop < len(events)-1)):
        raise ValueError("Invalid retained event count")
    if not frozen["retry"]:
        return events, before
    keep = events[:stop+1]
    steps = [e for e in keep if e["type"] in ("usage","missing_usage")]
    start = next(i for i,e in enumerate(keep) if e["type"] == "recovery_start")
    searches, reads = 0, 0
    for e in keep[start+1:]:
        if e["type"] != "tool" or e.get("source") or e.get("error"):
            continue
        if e["tool"] == "search" and isinstance(e["result"],list):
            searches += 1
        if e["tool"] == "get_document" and (e.get("result") or {}).get("text"):
            reads += 1
    if (keep[-1]["type"] != "tool" or events[stop+1]["type"] != "detection" or searches < 12 or reads >= 2
            or len(steps) > max_steps-2 or any(e["role"] != "agent" for e in steps)
            or steps != before["usage"][:len(steps)]):
        raise ValueError("Invalid early routing boundary")
    return keep, {**before, "usage":steps, "steps":len(steps)}


def check_recovery(flash, trials, plan, questions):
    # Recheck the original trials and their HTTP ledger without opening old labels or votes.
    fast = plan["profile"] == "split-fast"
    followup = fast or plan["profile"] == "split-plus"
    source_dir = (flash.HERE.parent if plan["profile"] == "recovery" else HERE) / "balanced"
    prefix = candidate(flash.HERE.parent / "split-focus" if followup else source_dir)
    previous, _, original_billing, _ = checked_run(prefix)
    frozen = plan["firstPass"]
    runs, prior = flash.RUNS, prefix.RUNS
    retained = plan.get("retainedSplit", {})
    if retained:
        if plan["profile"] != "split-focus" or not set(retained) < set(frozen):
            raise ValueError("Unrecognized source for retained records")
        split = candidate(flash.HERE.parent / "split")
        old, _, _, _ = checked_run(split)
        if old["profile"] != "split" or old["firstPass"] != frozen or old["baseline"] != plan["baseline"]:
            raise ValueError("Unexpected first pass in the split archive")
    attempts = runs / "attempts"
    if (previous["baseline"] != plan["baseline"] or set(frozen) != {t["id"] for t in trials}
            or {p.name for p in attempts.iterdir()} != set(frozen) - set(retained)):
        raise ValueError("Recovery must cover exactly the frozen prior trials.")
    published, extra, retried, reused, included = [], [], [], [], []
    for trial in trials:
        tid, qid = trial["id"], trial["queryId"]
        result, trace = Path(f"repeat-1/C/{qid}.json"), Path(f"traces/{tid}.jsonl")
        if tid in retained:
            if (any((runs / p).is_symlink() or not (runs / p).samefile(split.RUNS / p) for p in (result, trace))
                    or retained[tid] != {"resultSha256":sha(runs / result), "traceSha256":sha(runs / trace)}):
                raise ValueError("Wrong retained split trial")
        else:
            folders = list((attempts / tid).iterdir())
        if tid not in retained and (len(folders) != 1 or not folders[0].name.startswith("attempt-")
                or any((runs / p).is_symlink() or (folders[0] / p).is_symlink()
                       or not (runs / p).samefile(folders[0] / p) or (runs / p).samefile(prior / p)
                       for p in (result, trace))):
            raise ValueError(f"Expected one independent published recovery attempt for {tid}.")
        retry = frozen[tid]["retry"]
        expected = {"retry":retry, "resultSha256":sha(prior / result), "traceSha256":sha(prior / trace)}
        if fast:
            expected["retainedEvents"] = frozen[tid].get("retainedEvents")
        if type(retry) is not bool or frozen[tid] != expected:
            raise ValueError(f"Changed {previous['profile']} first pass for {tid}.")
        before, current = read(prior / result), read(runs / result)
        first, events = trace_events(prior / trace), trace_events(runs / trace)
        if fast:
            first, before = retained_prefix(first,before,frozen[tid],plan["maxSteps"])
            if retry:
                before["result"] = read(HERE / "balanced/runs" / result)["result"]
        included.extend(before["usage"])
        if (not events or events[0] != {"type": "start", "trial": trial, "question": questions[qid]["query"]}
                or events[1:len(first)] != first[1:]
                or any(r["metadata"]["trace"] != str(trace) for r in (before, current))):
            raise ValueError(f"Recovery trace differs from the first pass for {tid}.")
        suffix = events[len(first):]
        marker = "followup_start" if followup else "recovery_start"
        markers = [i for i, event in enumerate(events) if event["type"] == marker]
        if (markers != ([len(first)] if retry else []) or any(e["type"] == "start" for e in suffix)
                or retry and (type(suffix[0].get("previousSteps")) is not int
                              or suffix[0]["previousSteps"] != before["steps"])
                or not retry and (suffix or any(current[k] != before[k] for k in (
                    "status", "result", "steps", "tool_call_counts", "retrieved_docids")))):
            raise ValueError(f"Recovery decision or unchanged answer mismatch for {tid}.")
        added = [e for e in suffix if e["type"] in ("usage", "missing_usage")]
        steps = sum(e["role"] == "agent" for e in added)
        empty = False
        if followup and retry:
            probes = [e for e in suffix if e.get("source") == "pivot" and e.get("tool") == "search"]
            previews = [e for e in suffix if e.get("source") == "preview" and e.get("tool") == "get_document"]
            empty = not any(e["result"] for e in probes)
            if (not 1 <= len(probes) <= 16 or steps > (2 if fast else 6) or len(previews) != int(not empty)
                    or any(e.get("error") for e in probes + previews)
                    or empty and (len(suffix) != 1 + len(probes) or current["result"] != before["result"])):
                raise ValueError(f"Invalid bounded follow-up for {tid}.")
        if (bool(steps) != (retry and not empty) or current["usage"] != before["usage"] + added
                or before["steps"] != sum(e["role"] == "agent" for e in before["usage"])
                or current["steps"] != before["steps"] + steps):
            raise ValueError(f"Recovery step count or usage mismatch for {tid}.")
        if retry:
            retried.append(tid)
        (reused if tid in retained else extra).extend(added)
        published.extend(current["usage"])
    if not fast and flash.spend(included) != original_billing["published"]:
        raise ValueError("Retained first-pass usage differs")
    return {"trialRetries": 0, "recoveryTrialIds": retried,
            **({"retainedTrials":list(retained), "reusedFollowups":flash.spend(reused)} if retained else {}),
            "reusedFirstPass": flash.spend(included), "incrementalUsage": flash.spend(extra),
            "published": flash.spend(published), "discardedAttempts": flash.spend([]),
            "allAttempts": flash.spend(published), "http": flash.check_requests(extra)}


def checked_run(flash):
    root, runs = flash.HERE, flash.RUNS
    protocol = root / "protocol.json"
    plan = paired.load_protocol(protocol, "development")
    manifest, _ = paired.verify_completed_run(runs, protocol, plan, "development")
    if sha(ARCHIVE / "analysis.json") != ARCHIVE_SHA:
        raise ValueError("The published Flash comparison has changed.")
    historical = read(ARCHIVE / "analysis.json")
    hashes = historical["hashes"]
    if any(sha(ARCHIVE / path) != hashes[path] for path in ("plan.json", "protocol.json", "questions.jsonl")):
        raise ValueError("The archived Flash inputs have changed.")
    original, previous = read(ARCHIVE / "protocol.json"), read(ARCHIVE / "plan.json")
    questions = source.LABELS["INPUT"]["question_map"](lines(ARCHIVE / "questions.jsonl"))
    ids = plan["cohorts"]["development"]
    detector = manifest["config"]["detector"]
    gate = plan["developmentGate"]
    if (plan["profile"] != root.name or detector["flashProfile"] != root.name
            or plan["developmentOnly"] is not True or len(ids) != 12 or list(questions) != ids
            or type(gate["minimumCorrectDelta"]) is not int
            or not source.COMMON["valid_cost"](gate["minimumRelativeSaving"])
            or any(plan[k] != v for k, v in original.items() if k not in ("budget", "decision"))
            or any(manifest[k] != previous[k] for k in ("stage", "schedule", "split", "systemPrompt", "questionSha256"))
            or manifest["config"] != {**previous["config"], "detector": detector}
            or read(root / "plan.json") != {k: v for k, v in manifest.items() if k != "startedAt"}):
        raise ValueError("Candidate differs from the frozen Flash comparison.")
    schedule = manifest["schedule"]
    if (set(runs.glob("repeat-*/*/*.json")) != {source.V10["result_path"](runs, t) for t in schedule}
            or set(runs.glob("traces/*.jsonl")) != {source.V10["trace_path"](runs, t) for t in schedule}):
        raise ValueError("Unexpected published results or traces.")
    verify_baseline(runs, [t for t in schedule if t["condition"] == "A"], plan["baseline"], questions)
    fresh = [t for t in schedule if t["condition"] == "C"]
    billing = (check_recovery(flash, fresh, plan, questions) if "firstPass" in plan
               else flash.check_attempts({"schedule": fresh}, questions))
    billing.update(check_budget(lines(runs / "requests.jsonl"), manifest["flashStopCny"]))
    incremental = billing.get("incrementalUsage", billing["allAttempts"])
    if (billing["allAttempts"]["missingUsage"] or billing["incrementalWeekendCny"] != billing["http"]["totalCny"]
            or billing["incrementalWeekendCny"] != incremental["observedWeekendCny"]):
        raise ValueError("Incomplete Flash usage or unreconciled incremental charges.")
    if (runs / ".runner-active").exists():
        raise ValueError("Wait for the candidate runner to exit.")
    return plan, manifest, billing, historical


def checked_inputs(flash):
    plan, manifest, billing, historical = checked_run(flash)
    hashes, schedule, runs = historical["hashes"], manifest["schedule"], flash.RUNS
    # Access labels and prior judgments only after verifying all pairs, retries and billing.
    if sha(ARCHIVE / "judgments.jsonl") != hashes["judgments.jsonl"]:
        raise ValueError("The archived Flash judgments have changed.")
    _, _, _, references, archived_answers = source.checked_inputs()
    answers = {t["id"]: answer for t in schedule if (answer := blind.final_answer(runs, t))}
    official = {tid: answer for tid, answer in answers.items() if tid in plan["baseline"]}
    old_votes = {r["trial_id"]: r for r in lines(ARCHIVE / "judgments.jsonl") if r["trial_id"] in plan["baseline"]}
    if (official != {tid: a for tid, a in archived_answers.items() if tid in plan["baseline"]}
            or old_votes.keys() != official.keys()
            or any(r["correct"] is not historical["questions"][tid.split("-")[0]]["official"]["correct"]
                   for tid, r in old_votes.items())):
        raise ValueError("Historical A votes do not match the published comparison.")
    return plan, manifest, billing, references, answers, old_votes, historical


def review(flash, answers, references, old_votes, collect):
    fresh = {tid: answer for tid, answer in answers.items() if tid.endswith("-C-1")}
    if old_votes.keys() != answers.keys() - fresh.keys():
        raise ValueError("All official answers require archived judgments.")
    if not fresh:
        if flash.PACKET.exists() or flash.REVIEWS.exists():
            raise ValueError("Unexpected review files for an exhausted candidate.")
        return old_votes
    packet = flash.PACKET
    shard = packet / "shard-01.jsonl"
    if (collect or flash.REVIEWS.exists()) and not packet.is_dir():
        raise ValueError("Missing original anonymous packet.")
    v12 = load(V12 / "score.py")
    v12.HERE, v12.PACKET = flash.HERE, packet
    v12.blind_packet(fresh, references)
    if list(packet.glob("shard-*.jsonl")) != [shard]:
        raise ValueError("Expected one anonymous shard for all completed candidate answers.")
    if collect and any(not (flash.REVIEWS / name / "input.jsonl").is_file()
                       for name in ("review-1", "review-2")):
        raise ValueError("Both original independent review inputs are required.")
    rounds = prepare_reviews(flash.REVIEWS, shard, collect_votes=collect)
    if not collect:
        return
    with TemporaryDirectory() as tmp:
        paths = {}
        for name, votes in rounds.items():
            path = Path(tmp) / (name + ".jsonl")
            blind.write_private(path, blind.json_lines({"id": key, "correct": vote} for key, vote in votes.items()))
            paths[name] = [path]
        output = Path(tmp) / "votes.jsonl"
        source.COMMON["reveal"](packet, fresh, {q: r["query"] for q, r in references.items()},
                                [paths["review-1"], paths["review-2"]], paths.get("adjudicated"), output)
        return {**old_votes, **{r["trial_id"]: r for r in lines(output)}}


def saving_interval(pairs, criteria):
    """Percentile interval of 1 - sum(C)/sum(A), resampling whole question pairs."""
    rng = random.Random(criteria["bootstrapSeed"])
    samples = []
    for _ in range(criteria["bootstrapDraws"]):
        baseline, candidate = zip(*rng.choices(pairs, k=len(pairs)))
        if not sum(baseline):
            return None
        samples.append(1 - sum(candidate) / sum(baseline))
    samples.sort()
    tail = (1 - criteria["costBootstrapConfidence"]) / 2
    return [samples[int(p * (len(samples) - 1))] for p in (tail, 1 - tail)]


def summarize(flash, plan, rows, billing, votes, old_votes, historical):
    ids = plan["cohorts"]["development"]
    sides = {name: {q: rows[f"{q}-{condition}-1"] for q in ids}
             for condition, name in (("A", "official"), ("C", "candidate"))}
    fields = ("correct", "steps", "stepsToCorrectAnswer", "status", "estimatedUsd", "estimatedWeekendCny",
              "search", "read")
    questions = {q: {name: {k: table[q][k] for k in fields} for name, table in sides.items()} for q in ids}
    if any(questions[q]["official"] != historical["questions"][q]["official"] for q in ids):
        raise ValueError("Recomputed official metrics differ from the published comparison.")
    results = {}
    for name, table in sides.items():
        group = list(table.values())
        events = [e for r in group for e in r["observedUsage"]]
        if any(r["estimatedWeekendCny"] is None for r in group):
            raise ValueError("Missing cost for a completed pair.")
        results[name] = {**source.V12["totals"](group), "accuracy": fmean(r["correct"] for r in group),
                         "meanWeekendCny": fmean(r["estimatedWeekendCny"] for r in group),
                         "usage": source.spend(events),
                         "byRole": {role: source.spend([e for e in events if e["role"] == role])
                                    for role in ("agent", "checker")}}
    if results["candidate"]["usage"] != billing["published"]:
        raise ValueError("Candidate metrics and billed trial usage disagree.")
    compared = source.COMMON["compare"](ids, sides["official"], sides["candidate"], "official", "candidate", plan)
    cost = compared["cost"]
    cost["relativeSavingInterval95"] = saving_interval(
        [(sides["official"][q]["estimatedUsd"], sides["candidate"][q]["estimatedUsd"]) for q in ids], plan["criteria"])
    gate = plan["developmentGate"]
    saving, threshold = cost["relativeSaving"], gate["minimumRelativeSaving"]
    passed = (results["candidate"]["correct"] - results["official"]["correct"] >= gate["minimumCorrectDelta"]
              and saving is not None and (saving >= threshold or isclose(saving, threshold, rel_tol=0, abs_tol=1e-12)))
    files = ["plan.json", "protocol.json", "runs/manifest.json", "runs/complete.json", "runs/requests.jsonl",
             "judgments.jsonl", "metrics.json"]
    if len(votes) > len(old_votes):
        files.append("blind/shard-01.jsonl")
        files.extend(f"reviews/{name}/{kind}.jsonl" for name in ("review-1", "review-2", "adjudicated")
                     if (flash.REVIEWS / name).exists() for kind in ("input", "votes"))
    result = {"developmentOnly": True, "profile": plan["profile"], "model": plan["model"],
              "developmentGate": gate, "developmentGatePassed": passed,
              "reusedOfficial": {"source": "iteration-v12/flash", "analysisSha256": ARCHIVE_SHA,
                                 "judgmentsSha256": historical["hashes"]["judgments.jsonl"],
                                 "judgments": len(old_votes), "incrementalWeekendCny": 0},
              "blindAnswers": len(votes) - len(old_votes), "reviewProtocol": historical["reviewProtocol"],
              "adjudications": sum(r["adjudicated"] for tid, r in votes.items() if tid not in old_votes),
              "hashes": {p: sha(flash.HERE / p) for p in files}, "questionSha256": plan["questionSha256"],
              "peakUsdPerMillion": paired.FLASH_RATES, "weekendCnyPerMillion": source.WEEKEND,
              "billing": billing, "results": results, "questions": questions,
              "candidateVsOfficial": {"accuracy": compared["accuracy"], "cost": cost}}
    if "profileSelection" in plan:
        rule = plan["profileSelection"]
        result["selectedOverReference"] = (passed and results["candidate"]["correct"] >= rule["minimumCorrect"]
            and results["candidate"]["usage"]["observedWeekendCny"] < rule["maximumTotalCnyExclusive"])
    save(flash.HERE / "analysis.json", json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps({k: result[k] for k in ("developmentGatePassed", "results", "billing", "candidateVsOfficial")},
                     indent=2))


def main(directory=HERE):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile")
    parser.add_argument("action", choices=("prepare", "assess"))
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.profile):
        parser.error("Invalid candidate profile.")
    try:
        flash = candidate(directory / args.profile)
        plan, manifest, billing, references, answers, old_votes, historical = checked_inputs(flash)
        votes = review(flash, answers, references, old_votes, args.action == "assess")
        if args.action == "assess":
            if votes.keys() != answers.keys():
                raise ValueError("Missing or extra judgments.")
            save(flash.HERE / "judgments.jsonl", blind.json_lines(votes[key] for key in sorted(votes)))
            rows = flash.metrics(args.node, plan, manifest, answers, votes)
            summarize(flash, plan, rows, billing, votes, old_votes, historical)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
