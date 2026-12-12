"""Blind, paired evaluation of the official, current and focused-reading policies."""
import argparse
import json
from pathlib import Path
import runpy
import secrets
from statistics import fmean
import subprocess
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
EVAL = HERE.parents[2] / "evaluation"
COMMON = runpy.run_path(str(HERE.parent / "iteration-v10/score-development.py"))
LABELS = runpy.run_path(str(HERE / "grade-labels.py"))
from independent_reviews import prepare_reviews
blind, paired = COMMON["blind"], COMMON["paired"]
read, lines, sha = blind.read_json, COMMON["read_lines"], COMMON["sha256"]
PACKET = HERE / "blind"
POLICIES = ("official", "current", "focused")


def save(path, text):
    if path.exists():
        if path.read_text() != text:
            raise ValueError(f"Cannot replace a different {path}")
    else:
        blind.write_private(path, text)


def checked_answers(plan):
    inputs = LABELS["INPUT"]
    questions = inputs["read_questions"](HERE / "development-questions.jsonl")
    LABELS["completed_batches"](plan, questions)
    references = blind.read_answers(HERE / "references.jsonl", set(questions))
    if references.keys() != questions.keys() or any(
            r["query"] != questions[qid]["query"] for qid, r in references.items()):
        raise ValueError("Reference coverage or question text differs")
    answers = {}
    for name in ("current", "focused"):
        directory = HERE / name
        manifest = read(directory / "manifest.json")
        if {k: v for k, v in manifest.items() if k != "startedAt"} != read(HERE / f"{name}-plan.json"):
            raise ValueError("Run manifest differs from the plan")
        for trial in manifest["schedule"]:
            tid = trial["id"]
            official = trial["condition"] == "A"
            if name == "focused" and official:
                if not (directory / f"traces/{tid}.jsonl").samefile(HERE / f"current/traces/{tid}.jsonl"):
                    raise ValueError(f"Unexpected second official run: {tid}")
                continue
            answer = blind.final_answer(directory, trial)
            if answer is not None:
                # C-2 is an internal blind ID for the focused C run. It is not a second vote.
                if name == "focused":
                    tid = tid.removesuffix("-1") + "-2"
                answers[tid] = answer
    return answers, references


def blind_packet(answers, references):
    def display(key, trial_id):
        row = references[trial_id.split("-")[0]]
        return {"id": key, "question": row["query"], "reference_answer": row["answer"],
                "model_answer": answers[trial_id]}

    if not PACKET.exists():
        trials = list(answers)
        secrets.SystemRandom().shuffle(trials)
        mapping = {secrets.token_hex(16): trial_id for trial_id in trials}
        with TemporaryDirectory(dir=HERE) as scratch:
            directory = Path(scratch) / "packet"
            directory.mkdir(mode=0o700)
            blind.write_private(directory / "private-map.json", json.dumps({"version": 1, "trials": mapping}))
            blind.write_private(directory / "shard-01.jsonl",
                                blind.json_lines(display(key, tid) for key, tid in mapping.items()))
            directory.rename(PACKET)
    mapping = read(PACKET / "private-map.json")["trials"]
    rows = lines(PACKET / "shard-01.jsonl")
    if (len(mapping) != len(answers) or set(mapping.values()) != answers.keys()
            or rows != [display(key, tid) for key, tid in mapping.items()]):
        raise ValueError("Blind packet differs from completed responses")
    print(f"Verified {len(rows)} anonymous answers for {len(references)} questions.")


def compute_metrics(node, name, judgments, plan):
    runs = HERE / name
    votes = []
    for trial in read(runs / "manifest.json")["schedule"]:
        tid = trial["id"]
        key = tid[:-1] + "2" if name == "focused" and trial["condition"] == "C" else tid
        if key in judgments:
            votes.append({**judgments[key], "trial_id": tid})
    with TemporaryDirectory() as scratch:
        path = Path(scratch)
        blind.write_private(path / "votes.jsonl", blind.json_lines(votes))
        subprocess.run([node, str(EVAL / "metrics.mjs"), "--runs", str(runs), "--qrels", str(COMMON["QRELS"]),
                        "--judgments", str(path / "votes.jsonl"), "--output", str(path / "metrics.json")], check=True)
        data = read(path / "metrics.json")
        save(HERE / f"{name}-metrics.json", (path / "metrics.json").read_text())
    paired.check_schedule(data["rows"], plan, "development")
    if any(row["status"] not in paired.USABLE or type(row["correct"]) is not bool for row in data["rows"]):
        raise ValueError("Unresolved result in completed batch")
    return {row["id"]: row for row in data["rows"]}


def totals(rows):
    costs = [r["estimatedUsd"] for r in rows]
    return {"questions": len(rows), "correct": sum(r["correct"] for r in rows),
            "meanUsd": fmean(costs) if None not in costs else None,
            "observedUsd": sum(r["estimatedUsdLowerBound"] for r in rows),
            "meanSteps": fmean(r["steps"] for r in rows),
            "meanTools": fmean(r["search"] + r["read"] for r in rows),
            "budgetExhausted": sum(r["status"] == "budget_exhausted" for r in rows)}


def summarize(node, plan, answers, votes):
    current = compute_metrics(node, "current", votes, plan)
    focused = compute_metrics(node, "focused", votes, plan)
    ids = plan["cohorts"]["development"]
    sides = {"official": {q: current[f"{q}-A-1"] for q in ids},
             "current": {q: current[f"{q}-C-1"] for q in ids},
             "focused": {q: focused[f"{q}-C-1"] for q in ids}}
    if any(sides["official"][q] != focused[f"{q}-A-1"] for q in ids):
        raise ValueError("Reused official results differ")
    selection = plan["developmentSelection"]
    summary = {}
    for subset, questions in (("all", ids), ("new", selection["newQuestionIds"]), ("previous", selection["reusedQuestionIds"])):
        stats = {side: totals([rows[q] for q in questions]) for side, rows in sides.items()}
        comparisons = {}
        for base, candidate in (("official", "current"), ("official", "focused"), ("current", "focused")):
            compared = COMMON["compare"](questions, sides[base], sides[candidate], base, candidate, plan)
            comparisons[candidate + "_vs_" + base] = {k: compared[k] for k in ("accuracy", "cost")}
        summary[subset] = {"results": stats, "comparisons": comparisons}
    gate = plan["developmentGate"]
    metric = summary["all"]["results"]
    before, after = metric["current"], metric["focused"]
    passed = (len(ids) == gate["requiredPairedQuestions"]
              and after["correct"] - before["correct"] >= gate["minimumAdditionalCorrectAnswers"]
              and None not in (after["meanUsd"], before["meanUsd"])
              and after["meanUsd"] - before["meanUsd"] <= gate["maximumIncreaseInMeanCostUsdPerQuestion"])
    fields = ("correct", "steps", "stepsToCorrectAnswer", "status", "estimatedUsd", "search", "read")
    records = {qid: {policy: {key: sides[policy][qid][key] for key in fields} for policy in POLICIES} for qid in ids}
    review_files = sorted((HERE / "reviews").glob("*/*.jsonl"))
    result = {"developmentOnly": True, "adopt": passed, "blindAnswers": len(answers),
              "reviewProtocol": {"requestedModel": "gpt-6.2-sol", "requestedEffort": "ultra",
                                 "independentReviews": 2, "adjudication": "disagreements only",
                                 "sha256": {str(p.relative_to(HERE)): sha(p) for p in review_files}},
              "adjudications": sum(r["adjudicated"] for r in votes.values()),
              "hashes": {path: sha(HERE / path) for path in (
                  "protocol.json", "development-questions.jsonl", "references.jsonl", "blind/shard-01.jsonl",
                  "review-1.jsonl", "review-2.jsonl", "judgments.jsonl", "current-metrics.json", "focused-metrics.json")},
              "summary": summary, "questions": records}
    save(HERE / "analysis.json", json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps({"adopt": passed, "results": metric}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "assess"))
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    plan = paired.load_protocol(HERE / "protocol.json", "development")
    answers, references = checked_answers(plan)
    blind_packet(answers, references)
    rounds = prepare_reviews(HERE / "reviews", PACKET / "shard-01.jsonl", collect_votes=args.action == "assess")
    if args.action == "prepare":
        return
    for name, decisions in rounds.items():
        save(HERE / f"{name}.jsonl", blind.json_lines(
            {"id": key, "correct": decisions[key]} for key in sorted(decisions)))
    reviews = [[HERE / f"review-{i}.jsonl"] for i in (1, 2)]
    tie = HERE / "adjudicated.jsonl"
    with TemporaryDirectory() as tmp:
        out = Path(tmp) / "votes.jsonl"
        questions = {qid: row["query"] for qid, row in references.items()}
        COMMON["reveal"](PACKET, answers, questions, reviews, [tie] if tie.is_file() else None, out)
        save(HERE / "judgments.jsonl", out.read_text())
        votes = {r["trial_id"]: r for r in lines(out)}
    summarize(args.node, plan, answers, votes)


if __name__ == "__main__":
    main()
