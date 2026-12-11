"""Offline blind review and paired analysis of the frozen v11 development batch."""

import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
V10 = HERE.parent / "iteration-v10"
RUNS = HERE / "development"
PACKET = HERE / "blind"
JUDGMENTS = HERE / "judgments.jsonl"
METRICS = HERE / "metrics.json"
REVIEWS = HERE / "review-provenance.json"
COMP = runpy.run_path(str(V10 / "compare-versions.py"))
DEV, blind, paired = COMP["DEVELOPMENT"], COMP["blind"], COMP["paired"]
read, lines, sha = blind.read_json, COMP["read_lines"], COMP["sha256"]
JUDGES = ["codex-session-double-blind"]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def write_once(path, contents):
    if path.exists():
        require(path.read_text() == contents, f"Existing {path.name} differs")
    else:
        blind.write_private(path, contents)


def json_text(value):
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def verified_inputs():
    marker = RUNS / "complete.json"
    require(marker.is_file() and read(marker) == {"recorded": 48} and not (RUNS / ".runner-active").exists(),
            "Wait for the frozen 48-position batch to finish before accessing scoring data.")
    plan, questions = DEV["frozen_inputs"]()
    manifest, finals = DEV["verify_completed"](RUNS, plan)
    dry_run = read(HERE / "development-plan.json")
    require({k: v for k, v in manifest.items() if k != "startedAt"} == dry_run,
            "Sampling manifest differs from the candidate plan")
    subprocess.run([sys.executable, str(HERE / "prepare-reuse.py"), "--verify"], check=True,
                   stdout=subprocess.DEVNULL)
    old_runs = V10 / "development"
    old_manifest, old_finals = DEV["verify_completed"](old_runs, plan)
    published = read(V10 / "analysis.json")
    require(published["v10MetricsSha256"] == sha(V10 / "metrics.json") and
            published["v10RunManifestSha256"] == sha(old_runs / "manifest.json") and
            published["questionsSha256"] == manifest["questionSha256"] and
            published["protocolSha256"] == manifest["confirmationProtocolSha256"], "Published baseline hash mismatch")
    _, old_rows = COMP["metric_rows"](V10 / "metrics.json", old_runs, old_manifest, plan, old_finals, JUDGES)
    labels = COMP["original_labels"](questions, old_finals, old_rows)
    return plan, questions, manifest, finals, old_rows, labels


def check_packet(questions, labels, finals):
    private = read(PACKET / "private-map.json")
    mapping = private["trials"]
    shards = sorted(PACKET.glob("shard-*.jsonl"))
    rows = [row for path in shards for row in lines(path)]
    require(shards and set(private) == {"version", "trials"} and private["version"] == 1 and
            len(mapping) == len(finals) == len(rows) and set(mapping.values()) == finals.keys() and
            {row["id"] for row in rows} == mapping.keys() and all(blind.OPAQUE_ID.fullmatch(k) for k in mapping),
            "Anonymous packet does not match the completed final answers")
    for row in rows:
        tid = mapping[row["id"]]
        qid = tid.split("-")[0]
        require(row == {"id": row["id"], "model_answer": finals[tid], "question": questions[qid],
                        "reference_answer": labels[qid]}, "Anonymous question, answer or reference differs")
    return {path.name: sha(path) for path in [PACKET / "private-map.json", *shards]}


def prepare(questions, labels, finals, shards):
    if not PACKET.exists():
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "answers.jsonl"
            blind.write_private(path, blind.json_lines({"query_id": qid, "query": question, "answer": labels[qid]}
                                                     for qid, question in questions.items()))
            blind.prepare(RUNS, path, PACKET, shards, conditions=paired.CONDITIONS)
    check_packet(questions, labels, finals)
    print(f"Verified anonymous packet for {len(finals)} final answers.")


def reveal(args, questions, labels, finals):
    packet_hashes = check_packet(questions, labels, finals)
    files = [blind.verdict_paths(paths) for paths in (args.judge_one, args.judge_two)]
    tie = blind.verdict_paths(args.adjudication) if args.adjudication else []
    with TemporaryDirectory() as tmp:
        out = Path(tmp) / "judgments.jsonl"
        DEV["reveal"](PACKET, finals, questions, files, tie, out)
        write_once(JUDGMENTS, out.read_text())
    provenance = {"packet": packet_hashes, "judgmentsSha256": sha(JUDGMENTS)}
    for label, paths in zip(("one", "two", "adjudication"), [*files, tie]):
        provenance[label] = {os.path.relpath(p, HERE.resolve()): sha(p) for p in paths}
    write_once(REVIEWS, json_text(provenance))


def summary(node, plan, questions, manifest, finals, old_rows, labels):
    provenance = read(REVIEWS)
    require(provenance["packet"] == check_packet(questions, labels, finals) and
            provenance["judgmentsSha256"] == sha(JUDGMENTS), "Packet or joined verdict changed")
    for label in ("one", "two", "adjudication"):
        for path, expected in provenance[label].items():
            require(sha(HERE / path) == expected, f"Review {label} changed")
    with TemporaryDirectory() as tmp:
        computed = Path(tmp) / "metrics.json"
        subprocess.run([node, str((HERE.parents[2] / "evaluation/metrics.mjs").resolve()), "--runs", str(RUNS),
                        "--qrels", str(DEV["QRELS"]), "--judgments", str(JUDGMENTS), "--output", str(computed)],
                       check=True)
        write_once(METRICS, computed.read_text())
    metrics, rows = COMP["metric_rows"](METRICS, RUNS, manifest, plan, finals, JUDGES)
    judgments = {row["trial_id"]: row for row in lines(JUDGMENTS)}
    require(judgments.keys() == finals.keys() and
            all(rows[tid]["correct"] is row["correct"] for tid, row in judgments.items()),
            "Metrics judgments differ from the joined votes")
    receipt = json.loads(subprocess.check_output([node, str(HERE / "attempt-costs.mjs"), str(RUNS), str(METRICS)]))
    write_once(HERE / "sampling-receipts.json", json_text(receipt))

    ids = list(questions)
    official = {q: rows[f"{q}-A-1"] for q in ids}
    previous = {q: old_rows[f"{q}-C-1"] for q in ids}
    candidate = {q: rows[f"{q}-C-1"] for q in ids}
    drift = {}
    for q in ids:
        old = old_rows[f"{q}-A-1"]
        require(all(official[q][k] == old[k] for k in ("status", "steps", "estimatedUsd", "estimatedUsdLowerBound")),
                "Cost, steps or status changed for a reused official run")
        if old["correct"] is not official[q]["correct"]:
            drift[q] = {"historicalCorrect": old["correct"], "currentCorrect": official[q]["correct"]}
    comparisons = {}
    for label, baseline in (("officialA", official), ("v10C", previous)):
        result = DEV["compare"](ids, baseline, candidate, label, "v11C", plan)
        comparisons[f"v11_vs_{label}"] = {"accuracy": result["accuracy"], "cost": result["cost"]}
    accuracy, cost = comparisons["v11_vs_v10C"]["accuracy"], comparisons["v11_vs_v10C"]["cost"]
    complete_cost = receipt["eventCoverageComplete"] and not cost["missingCostQuestionIds"]
    adoption = {"minimumAdditionalCorrect": 1, "maximumMeanCostIncreaseUsd": 0,
                "passed": bool(complete_cost and accuracy["candidateCorrect"] > accuracy["baselineCorrect"] and
                               cost["candidateMeanUsd"] <= cost["baselineMeanUsd"])}
    sides = {"officialA": official, "v10C": previous, "v11C": candidate}
    fields = ("correct", "steps", "stepsToCorrectAnswer", "status", "estimatedUsd", "estimatedUsdLowerBound")
    per_question = {q: {name: {k: table[q][k] for k in fields} for name, table in sides.items()} for q in ids}
    result = {
        "developmentOnly": True, "costBasis": metrics["costBasis"], "runManifestSha256": sha(RUNS / "manifest.json"),
        "questionsSha256": manifest["questionSha256"], "protocolSha256": manifest["confirmationProtocolSha256"],
        "v10AnalysisSha256": sha(V10 / "analysis.json"), "v10MetricsSha256": sha(V10 / "metrics.json"),
        "v11MetricsSha256": sha(METRICS), "reviewProvenanceSha256": sha(REVIEWS),
        "samplingReceiptsSha256": sha(HERE / "sampling-receipts.json"),
        "officialRegradingDifferences": drift, "comparisons": comparisons, "developmentAdoption": adoption,
        "questions": per_question,
    }
    write_once(HERE / "analysis.json", json_text(result))
    print(f"Summarized {len(ids)} questions. Candidate correct: {accuracy['candidateCorrect']}. "
          f"Candidate mean estimated USD: {cost['candidateMeanUsd']}. Development gate: {adoption['passed']}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare").add_argument("--shards", type=int, default=1)
    review = commands.add_parser("reveal")
    review.add_argument("--judge-one", required=True, nargs="+")
    review.add_argument("--judge-two", required=True, nargs="+")
    review.add_argument("--adjudication", nargs="+")
    commands.add_parser("summary").add_argument("--node", default="node")
    args = parser.parse_args()
    try:
        plan, questions, manifest, finals, old_rows, labels = verified_inputs()
        if args.command == "prepare":
            prepare(questions, labels, finals, args.shards)
        elif args.command == "reveal":
            reveal(args, questions, labels, finals)
        else:
            summary(args.node, plan, questions, manifest, finals, old_rows, labels)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
