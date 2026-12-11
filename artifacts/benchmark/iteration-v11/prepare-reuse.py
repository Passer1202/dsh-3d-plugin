"""Validate the frozen 24-question comparison and seed only its official A runs."""

import argparse
import hashlib
import json
import os
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OLD = HERE.parent / "iteration-v10"
SAMPLED = OLD / "development"
RUNNER = "src/runner.js"
MODULE = "src/audit-passages.js"
CONFIG = "evaluation/config.json"


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def official_runner(source, old):
    # The old callback reads local state and then exits in A. The candidate
    # exits immediately. Compare the actual runner outside that callback.
    start = source.index("    ctx.on('agent/turn-stopping'")
    end = source.index("    if (mode === 'A') await ctx.plugin(upstreamReminder", start)
    callback = source[start:end]
    if old:
        require("signal.aborted || mode !== 'C' || !answer" in callback, "Unknown official mode guard")
    else:
        require(callback.splitlines()[1].strip() == "if (mode !== 'C') return;", "Answer review can run in A")
    runner = source[:start] + source[end:]
    if old:
        start = runner.index("function auditPassages(")
        end = runner.index("function trialStatus(", start)
        runner = runner[:start] + runner[end:]
    else:
        runner = runner.replace("import { auditPassages } from './audit-passages.js';\n", "")
        runner = runner.replace("export { auditPassages };\n", "")
    return runner


def validate_plan(plan_path, receipt, runtime):
    old = read(SAMPLED / "manifest.json")
    new = read(plan_path)
    for item in ("manifest", "protocol", "questions", "completionMarker"):
        record = receipt["plan"][item]
        require(digest(OLD / record["path"]) == record["sha256"], f"Source {item} hash changed")
    questions = dict((row["query_id"], row["query"]) for row in
                     map(json.loads, (OLD / "development-questions.jsonl").read_bytes().splitlines()))
    ids = old["split"]["dev"]
    require(len(ids) == len(questions) == 24 and set(ids) == questions.keys(), "Incorrect development questions")
    require(new["questionSha256"] == receipt["plan"]["questions"]["sha256"] and
            new["confirmationProtocolSha256"] == receipt["plan"]["protocol"]["sha256"], "Protocol/input changed")
    require(read(SAMPLED / "complete.json") == {"recorded": 48}, "Incomplete source run")
    omitted = {"config", "sourceHashes", "startedAt"}
    require({k: v for k, v in new.items() if k not in omitted} ==
            {k: v for k, v in old.items() if k not in omitted}, "Prompt, schedule or runtime changed")
    expected_config = {**old["config"], "detector": {**old["config"]["detector"], "focusAuditPassages": True}}
    require(new["config"] == expected_config, "Unexpected change to model, detector, retriever, budget or prices")
    before, after = old["sourceHashes"], new["sourceHashes"]
    require(after.keys() == before.keys() | {MODULE}, "Unexpected new or missing production file")
    for key, expected in after.items():
        require(digest(runtime / key) == expected, f"Sampled source differs from plan: {key}")
        if key in before:
            require(digest(OLD / "frozen-src" / key) == before[key], f"Archived source changed: {key}")
        if key not in (MODULE, RUNNER, CONFIG):
            require(before[key] == expected, f"Unreviewed production change: {key}")
    require(official_runner((runtime / RUNNER).read_text(), False) ==
            official_runner((OLD / "frozen-src" / RUNNER).read_text(), True), "Official runner path changed")
    return new, questions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=HERE / "development-plan.json")
    parser.add_argument("--output", type=Path, default=HERE / "development")
    parser.add_argument("--verify", action="store_true", help="Verify existing retained hard links without writing.")
    args = parser.parse_args()
    src_receipt = OLD / "sampling-receipts.json"
    receipt = read(src_receipt)
    archive = HERE / "frozen-src"
    runtime = archive if args.verify and archive.is_dir() else ROOT
    plan, questions = validate_plan(args.plan, receipt, runtime)
    output = args.output.resolve()
    require(not output.is_relative_to(OLD), "Destination must be separate from the source run")
    require(not (output / ".runner-active").exists(), "A runner is active")
    if not args.verify:
        require(not any((output / name).exists() for name in ("manifest.json", "complete.json", "attempts")) and
                not any((output / "repeat-1/C").glob("*.json")) and not any((output / "traces").glob("*-C-*.jsonl")),
                "Prepare before starting sampling, with no previous C results or attempts")
    by_id = {row["id"]: row for row in receipt["trials"]}
    require(len(by_id) == len(receipt["trials"]) == 48 and set(by_id) == {t["id"] for t in plan["schedule"]},
            "Source receipts do not cover the schedule")
    retained, links = [], []
    for trial in plan["schedule"]:
        if trial["condition"] != "A":
            continue
        tid, qid = trial["id"], trial["queryId"]
        entry = by_id[tid]
        paths = {"trace": Path("traces", f"{tid}.jsonl"), "result": Path("repeat-1/A", f"{qid}.json")}
        for kind, relative in paths.items():
            original = SAMPLED / relative
            recorded = entry[kind]
            require(original == OLD / recorded["path"] and digest(original) == recorded["sha256"],
                    f"Source {kind} differs from receipt: {tid}")
            target = output / relative
            if target.exists() or args.verify:
                require(target.is_file() and target.samefile(original), f"Retained hard link mismatch: {target}")
            links.append((original, target))
        run = read(SAMPLED / paths["result"])
        with (SAMPLED / paths["trace"]).open() as stream:
            first = json.loads(next(stream))
        require(first["type"] == "start" and first["trial"] == trial and first["question"] == questions[qid],
                f"Trace payload mismatch: {tid}")
        log = run["session_log"]
        ends = [event["data"]["reason"] for event in log if event["type"] == "turn/end"]
        steps = sum(event["type"] == "step/start" for event in log)
        require(ends == [run["end_reason"]] and len(ends) == 1 and ends[0]["kind"] == entry["endReason"] and
                run["trial_id"] == tid and run["query_id"] == qid and run["condition"] == "A" and
                run["repeat"] == 1 and run["status"] == entry["status"] and steps == entry["steps"] == run["steps"],
                f"Run identity or termination mismatch: {tid}")
        valid = run["status"] == "completed" and ends[0]["kind"] == "completed" and bool(run["result"])
        exhausted = run["status"] == "budget_exhausted" and not run["result"] and (
            ends[0]["kind"] == "max-tokens" or (ends[0]["kind"] == "blocked" and steps == plan["config"]["agent"]["maxSteps"]))
        require(valid or exhausted, f"Unusable source run: {tid}")
        retained.append(tid)
    require(len(retained) == 24 and set((output / "repeat-1/A").glob("*.json")) <= {b for _, b in links} and
            set((output / "traces").glob("*-A-*.jsonl")) <= {b for _, b in links}, "Unexpected A records")
    provenance = {
        "source": "../../iteration-v10/development", "sourceReceiptSha256": digest(src_receipt),
        "sourceManifestSha256": receipt["plan"]["manifest"]["sha256"], "candidatePlanSha256": digest(args.plan),
        "protocolSha256": plan["confirmationProtocolSha256"], "questionsSha256": plan["questionSha256"],
        "retainedA": retained, "retainedC": [], "newC": [t["id"] for t in plan["schedule"] if t["condition"] == "C"],
        "basis": "Unchanged official condition, verified original result/trace hashes, steps, and terminal events. "
                 "Each retained file is hard-linked to the published original. All candidate trials are sampled afresh.",
    }
    target = output / "baseline-a-provenance.json"
    if target.exists() or args.verify:
        recorded = read(target)
        source = recorded["source"]
        require(any((base / source).resolve() == SAMPLED for base in (output, output.parent)) or
                source == provenance["source"], "Unexpected historical source")
        require({**recorded, "source": provenance["source"]} == provenance, "Retained-run provenance mismatch")
    if not args.verify:
        for original, destination in links:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                os.link(original, destination)
        if not target.exists():
            with target.open("x") as stream:
                json.dump(provenance, stream, indent=2)
                stream.write("\n")
    print("Verified 24 retained official A positions and their provenance. The plan schedules 24 fresh C positions.")


if __name__ == "__main__":
    main()
