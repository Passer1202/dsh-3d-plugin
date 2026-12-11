"""Prepare and score the complete v10 development-only paired benchmark."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from math import isfinite
from pathlib import Path
import re
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
BENCHMARK = HERE.parent
V9 = BENCHMARK / "iteration-v9"
PROTOCOL = HERE / "protocol.json"
QUESTIONS = HERE / "development-questions.jsonl"
QRELS = BENCHMARK / "upstream" / "topics-qrels" / "qrel_evidence.txt"
sys.path.insert(0, str(BENCHMARK.parent.parent / "evaluation"))

import blind_judge as blind
import confirmation as paired
from prepare import checked_upstream, verify_split


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_lines(path):
    return [json.loads(line, object_pairs_hook=blind.unique_object)
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def frozen_inputs():
    plan = paired.load_protocol(PROTOCOL, "development")
    selection = plan["developmentSelection"]
    ids = plan["cohorts"]["development"]
    reused, new = selection["reusedQuestionIds"], selection["newQuestionIds"]
    if len(reused) != 12 or len(new) != 12 or ids != reused + new:
        raise ValueError("Expected the frozen 12 reused and 12 newly sampled questions.")
    if (sha256(QUESTIONS) != selection["questionSha256"] or
            sha256(V9 / "protocol.json") != selection["sourceV9ProtocolSha256"] or
            sha256(V9 / "development-questions.jsonl") != selection["sourceV9DevelopmentQuestionsSha256"]):
        raise ValueError("Frozen development input hash mismatch.")
    rows = read_lines(QUESTIONS)
    archived_questions = {row["query_id"]: row for row in read_lines(V9 / "development-questions.jsonl")}
    if ([row["query_id"] for row in rows] != ids or
            any(set(row) != {"query_id", "query"} or not isinstance(row["query"], str) or
                not row["query"].strip() for row in rows) or
            rows[:12] != [archived_questions[qid] for qid in reused]):
        raise ValueError("Development question payload differs from the frozen split.")
    evidence = QRELS.read_bytes()
    git_blob = hashlib.sha1(f"blob {len(evidence)}\0".encode() + evidence).hexdigest()
    if git_blob != plan["sourceGitBlob"]:
        raise ValueError("Official evidence does not match the frozen Git blob.")
    pool = {line.split()[0] for line in evidence.decode().splitlines() if line.strip()}
    excluded = set(plan["excludedQuestionIds"]) | set(reused)
    eligible = pool - excluded
    counts = (len(pool), len(excluded), len(eligible))
    frozen_counts = (selection["officialPoolSize"], selection["newSelectionExcludedCount"],
                     selection["newSelectionEligibleCount"])
    if counts != frozen_counts or paired.rank_ids(eligible, plan["seed"])[:12] != new:
        raise ValueError("New development IDs do not match the frozen selection rule.")
    return plan, {row["query_id"]: row["query"] for row in rows}


def verify_completed(runs, plan):
    manifest = paired.verify_manifest(runs, PROTOCOL, plan, "development")
    marker = runs / "complete.json"
    if (manifest["questionSha256"] != sha256(QUESTIONS) or
            not marker.is_file() or
            blind.read_json(marker) != {"recorded": len(manifest["schedule"])}):
        raise ValueError("Finish the frozen 48-trial development run before scoring.")
    eligible = {}
    for trial in manifest["schedule"]:
        qid, side = trial["queryId"], trial["condition"]
        path = runs / "repeat-1" / side / f"{qid}.json"
        record = blind.read_json(path)
        answer = blind.final_answer(runs, trial)
        if (record["status"] not in paired.USABLE or
                (record["status"] == "completed") != (answer is not None) or
                record["result"] and answer is None or
                (answer is not None and len(record["result"]) != 1) or
                type(record["steps"]) is not int or not 1 <= record["steps"] <= plan["maxSteps"] or
                not isinstance(record["usage"], list) or
                not (runs / "traces" / f'{trial["id"]}.jsonl').is_file()):
            raise ValueError(f'Incomplete or invalid paired trial {trial["id"]}.')
        if answer is not None:
            eligible[trial["id"]] = answer
    return manifest, eligible


def dataset_labels(plan, questions):
    config = blind.read_json(paired.HERE / "config.json")
    upstream = checked_upstream(BENCHMARK / "upstream", config)
    split = blind.read_json(paired.HERE / "split.json")
    verify_split(upstream, split)
    if (config["upstream"]["datasetRevision"] != plan["datasetRevision"] or
            split["source_git_blob"] != plan["sourceGitBlob"]):
        raise ValueError("Dataset revision or evidence labels differ from the frozen protocol.")

    helper = runpy.run_path(str(BENCHMARK / "provenance" / "read-scoring-answers.py"))
    pin, git = plan["datasetRevision"], helper["git"]
    names = subprocess.check_output(git + ["ls-tree", "--name-only", f"{pin}:data"], text=True).splitlines()
    if len(names) != 6 or any(not re.fullmatch(r"test-[0-9]{5}-of-00006\.parquet", name) for name in names):
        raise ValueError("Unexpected pinned Parquet shards.")
    decrypt = helper["decrypt"]

    def selected_labels(name):
        path = f"data/{name}"
        pointer = subprocess.check_output(git + ["show", f"{pin}:{path}"], text=True)
        match = re.fullmatch(r"version https://git-lfs.github.com/spec/v1\noid sha256:([a-f0-9]{64})\nsize (\d+)\n", pointer)
        if match is None:
            raise ValueError("Invalid pinned Parquet pointer.")
        digest, size = match.groups()
        url = f'{helper["source"]}/resolve/{pin}/{path}'
        with helper["RangeFile"](url, int(size), digest) as remote:
            parquet = helper["pq"].ParquetFile(remote, pre_buffer=False)
            rows = parquet.read(columns=["query_id", "query", "answer"], use_threads=False).to_pylist()
        return [decrypt["transform_decrypt"](row, decrypt["DEFAULT_CANARY"], {"query_id"})
                for row in rows if row["query_id"] in questions]

    labels = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for batch in pool.map(selected_labels, names):
            for row in batch:
                qid = row["query_id"]
                if (qid in labels or set(row) != {"query_id", "query", "answer"} or
                        row["query"] != questions[qid] or not isinstance(row["answer"], str) or
                        not row["answer"].strip()):
                    raise ValueError(f"Pinned dataset payload differs for development question {qid}.")
                labels[qid] = row
    if labels.keys() != questions.keys():
        raise ValueError("Pinned dataset labels do not cover all 24 development questions.")
    return [labels[qid] for qid in questions]


def prepare_packet(runs, packet, plan, questions, shards):
    with TemporaryDirectory(prefix="v10-labels-") as temporary:
        references = Path(temporary) / "answers.jsonl"
        blind.write_private(references, blind.json_lines(dataset_labels(plan, questions)))
        eligible, planned = blind.prepare(runs, references, packet, shards, conditions=paired.CONDITIONS)
    print(f"Prepared {eligible} anonymous final answers from {planned} trials across {shards} shards.")


def reveal(packet, eligible, questions, judges, adjudication, output):
    mapping = blind.read_json(packet / "private-map.json")["trials"]
    visible = [row for path in sorted(packet.glob("shard-*.jsonl")) for row in read_lines(path)]
    if (set(mapping.values()) != set(eligible) or len(visible) != len(mapping) or
            {row["id"] for row in visible} != set(mapping) or
            any(set(row) != {"id", "question", "reference_answer", "model_answer"} or
                row["model_answer"] != eligible[mapping[row["id"]]] or
                row["question"] != questions[mapping[row["id"]].split("-", 1)[0]]
                for row in visible)):
        raise ValueError("Blind packet does not match the completed run.")
    with TemporaryDirectory(prefix="v10-verdicts-") as temporary:
        reviews = []
        consumed = set()
        for index, files in enumerate(judges):
            paths = set(blind.verdict_paths(files))
            if paths & consumed:
                raise ValueError("Each review must use its own set of verdict files.")
            consumed |= paths
            destination = Path(temporary) / f"review-{index}.jsonl"
            blind.reveal(packet, files, destination)
            reviews.append({row["trial_id"]: row for row in read_lines(destination)})

        first, second = reviews
        disputed = {opaque: trial for opaque, trial in mapping.items()
                    if first[trial]["correct"] != second[trial]["correct"]}
        if disputed and not adjudication:
            # Report only opaque IDs so the tie-breaker can continue blind.
            raise ValueError("Independent reviews disagree. Adjudicate these opaque IDs: " +
                             ", ".join(sorted(disputed)))
        resolved = {}
        if adjudication:
            if not disputed or set(blind.verdict_paths(adjudication)) & consumed:
                raise ValueError("Use a distinct adjudication file for disputed IDs only.")
            tie_packet = Path(temporary) / "disputed"
            tie_packet.mkdir(mode=0o700)
            blind.write_private(tie_packet / "private-map.json",
                                json.dumps({"version": 1, "trials": disputed}))
            destination = Path(temporary) / "adjudicated.jsonl"
            blind.reveal(tie_packet, adjudication, destination)
            resolved = {row["trial_id"]: row for row in read_lines(destination)}
        rows = []
        for trial in first:
            row = resolved.get(trial, first[trial])
            rows.append({**row, "judge_model": "codex-session-double-blind",
                         "review_correct": [review[trial]["correct"] for review in reviews],
                         "adjudicated": trial in resolved})
        blind.write_private(output, blind.json_lines(rows))
    print(f"Revealed {len(rows)} judgments after two full reviews, with {len(resolved)} adjudicated.")


def valid_cost(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def compare(ids, baseline, candidate, baseline_label, candidate_label, plan):
    names = dict(zip(paired.CONDITIONS, (baseline_label, candidate_label)))
    rows, questions = [], {}
    for qid in ids:
        sides = {}
        for side, table in zip(paired.CONDITIONS, (baseline, candidate)):
            row = table[qid]
            rows.append({**row, "id": f"{qid}-{side}-1", "queryId": qid, "condition": side, "repeat": 1})
            sides[names[side]] = {
                "status": row["status"], "correct": row["correct"],
                "correctAnswerRound": row["steps"] if row["correct"] is True else None,
                "estimatedUsd": row["estimatedUsd"],
                "estimatedUsdLowerBound": row.get("estimatedUsdLowerBound", row["estimatedUsd"]),
            }
        costs = [sides[name]["estimatedUsd"] for name in names.values()]
        complete = all(sides[name]["status"] in paired.USABLE for name in names.values())
        questions[qid] = {"trials": sides, "candidateMinusBaselineUsd":
                          costs[1] - costs[0] if complete and all(map(valid_cost, costs)) else None}

    result = paired.assess(rows, {**plan, "cohorts": {"development": ids}}, "development")
    result["accuracy"]["correctAnswerSteps"] = {
        names[side]: steps for side, steps in result["accuracy"]["correctAnswerSteps"].items()}
    result["cost"]["observedUsdLowerBoundByCondition"] = {
        names[side]: cost for side, cost in result["cost"]["observedUsdLowerBoundByCondition"].items()}
    base_mean = result["cost"]["baselineMeanUsd"]
    cand_mean = result["cost"]["candidateMeanUsd"]
    result["cost"]["candidateMinusBaselineMeanUsd"] = cand_mean - base_mean if base_mean is not None else None
    result["cost"].pop("criterionMet")
    result["accuracy"].pop("criterionMet")
    result.pop("confirmatorySuccess")
    return {"baseline": baseline_label, "candidate": candidate_label, **result, "questions": questions}


def assess(runs, manifest, metrics_path, output, plan, eligible):
    metrics = blind.read_json(metrics_path)
    if (metrics["runManifestSha256"] != sha256(runs / "manifest.json") or
            metrics["pricingUsdPerMillion"] != manifest["config"]["pricingUsdPerMillion"] or
            (eligible and metrics["judgeModels"] != ["codex-session-double-blind"])):
        raise ValueError("Metrics do not match the frozen run, pricing, and double review.")
    rows = metrics["rows"]
    paired.check_schedule(rows, plan, "development")
    if any(row["status"] not in paired.USABLE or type(row["correct"]) is not bool or
           (row["status"] == "completed") != (row["id"] in eligible) or
           (row["status"] == "budget_exhausted" and row["correct"])
           for row in rows):
        raise ValueError("Every completed final answer needs a score and every budget exhaustion is incorrect.")

    selection = plan["developmentSelection"]
    reused, new = selection["reusedQuestionIds"], selection["newQuestionIds"]
    previous_path = V9 / "development-scoring" / "metrics.json"
    previous_analysis = blind.read_json(V9 / "development-scoring" / "analysis.json")
    previous = blind.read_json(previous_path)
    if (previous_analysis["cohort"] != "development" or
            previous_analysis["confirmationProtocolSha256"] != selection["sourceV9ProtocolSha256"] or
            previous_analysis["summarySha256"] != sha256(previous_path) or
            previous_analysis["runManifestSha256"] != previous["runManifestSha256"] or
            metrics["pricingUsdPerMillion"] != previous["pricingUsdPerMillion"]):
        raise ValueError("Archived v9 development metrics do not match the recorded provenance or pricing.")
    paired.check_schedule(previous["rows"], {"cohorts": {"development": reused}}, "development")

    baseline = {row["queryId"]: row for row in rows if row["condition"] == "A"}
    candidate = {row["queryId"]: row for row in rows if row["condition"] == "C"}
    old = {row["queryId"]: row for row in previous["rows"] if row["condition"] == "C"}
    result = {
        "developmentOnly": True,
        "costBasis": metrics["costBasis"],
        "protocolSha256": sha256(PROTOCOL),
        "questionsSha256": sha256(QUESTIONS),
        "v10RunManifestSha256": metrics["runManifestSha256"],
        "v10MetricsSha256": sha256(metrics_path),
        "v9RunManifestSha256": previous["runManifestSha256"],
        "v9MetricsSha256": sha256(previous_path),
        "comparisons": {
            "v10All": compare(reused + new, baseline, candidate, "v10A", "v10C", plan),
            "v10Reused": compare(reused, baseline, candidate, "v10A", "v10C", plan),
            "v10New": compare(new, baseline, candidate, "v10A", "v10C", plan),
            "v9ToV10ReusedCandidate": compare(reused, old, candidate, "v9C", "v10C", plan),
        },
    }
    blind.write_private(output, json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(f"Wrote development cohort and historical comparisons to {output}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="action", required=True)
    subcommands.add_parser("verify-input")
    prepare = subcommands.add_parser("prepare", help="Fetch pinned reference labels after complete sampling.")
    prepare.add_argument("--packet", type=Path, required=True)
    prepare.add_argument("--shards", type=int, default=3)
    reveal_command = subcommands.add_parser("reveal", help="Combine two offline blind reviews.")
    reveal_command.add_argument("--packet", type=Path, required=True)
    reveal_command.add_argument("--judge-one", nargs="+", required=True)
    reveal_command.add_argument("--judge-two", nargs="+", required=True)
    reveal_command.add_argument("--adjudication", nargs="+")
    summarize = subcommands.add_parser("assess")
    summarize.add_argument("--metrics", type=Path, required=True)
    for command in (prepare, reveal_command, summarize):
        command.add_argument("--runs", type=Path, required=True)
    for command in (reveal_command, summarize):
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        plan, questions = frozen_inputs()
        if args.action == "verify-input":
            print("Verified frozen input hashes, 24 development question payloads, and new-ID selection.")
            return
        manifest, eligible = verify_completed(args.runs, plan)
        if args.action == "prepare":
            prepare_packet(args.runs, args.packet, plan, questions, args.shards)
        elif args.action == "reveal":
            reveal(args.packet, eligible, questions, (args.judge_one, args.judge_two), args.adjudication, args.output)
        else:
            assess(args.runs, manifest, args.metrics, args.output, plan, eligible)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
