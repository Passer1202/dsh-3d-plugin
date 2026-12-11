"""Blind-review v9 and v10 on the same 24 development questions."""

import argparse
import json
from pathlib import Path
import runpy
import secrets


HERE = Path(__file__).resolve().parent
V9 = HERE.parent / "iteration-v9"
V10_RUN = HERE / "development"
V9_RUN = V9 / "development"
V9_SCORING = V9 / "development-scoring"
DEVELOPMENT = runpy.run_path(str(HERE / "score-development.py"))
blind = DEVELOPMENT["blind"]
paired = DEVELOPMENT["paired"]
sha256 = DEVELOPMENT["sha256"]
read_lines = DEVELOPMENT["read_lines"]
read_json = blind.read_json
PROTOCOL = DEVELOPMENT["PROTOCOL"]
QUESTIONS = DEVELOPMENT["QUESTIONS"]
VERSIONS = ("v9C", "v10C")
RUN_PAIRS = "evaluation/run-pairs.mjs"


def frozen_cohort():
    plan = paired.load_protocol(PROTOCOL, "development")
    selection = plan["developmentSelection"]
    old, new = selection["reusedQuestionIds"], selection["newQuestionIds"]
    rows = read_lines(QUESTIONS)
    old_rows = {row["query_id"]: row for row in read_lines(V9 / "development-questions.jsonl")}
    if (plan.get("developmentOnly") is not True or len(old) != 12 or len(new) != 12 or
            plan["cohorts"] != {"development": old + new} or
            [row["query_id"] for row in rows] != old + new or
            len({row["query"] for row in rows}) != 24 or
            any(set(row) != {"query_id", "query"} or not isinstance(row["query"], str) or
                not row["query"].strip() for row in rows) or
            sha256(QUESTIONS) != selection["questionSha256"] or
            sha256(V9 / "protocol.json") != selection["sourceV9ProtocolSha256"] or
            sha256(V9 / "development-questions.jsonl") != selection["sourceV9DevelopmentQuestionsSha256"] or
            old_rows.keys() != set(old) or rows[:12] != [old_rows[qid] for qid in old]):
        raise ValueError("Development questions do not match the frozen 12 + 12 selection.")
    return plan, old, new, {row["query_id"]: row["query"] for row in rows}


def result_path(runs, trial):
    return runs / f'repeat-{trial["repeat"]}' / trial["condition"] / f'{trial["queryId"]}.json'


def trace_path(runs, trial):
    return runs / "traces" / f'{trial["id"]}.jsonl'


def verify_runs(runs, runtime, plan, old, new, questions):
    manifest, finals = DEVELOPMENT["verify_completed"](runs, plan)
    v10_manifest, v10_finals = DEVELOPMENT["verify_completed"](V10_RUN, plan)
    v9_manifest = read_json(V9_RUN / "manifest.json")
    paired.check_schedule(v9_manifest["schedule"], {"cohorts": {"development": old}}, "development")
    comparison_plan = runs.parent / "development-plan.json"
    provenance = read_json(runs.parent / "provenance.json")
    expected_source = {**v9_manifest["sourceHashes"], RUN_PAIRS: v10_manifest["sourceHashes"][RUN_PAIRS]}
    if (read_json(V9_RUN / "complete.json") != {"recorded": 24} or
            manifest["config"] != v9_manifest["config"] or
            manifest["sourceHashes"] != expected_source or
            any(manifest[key] != v9_manifest[key] for key in ("nodeVersion", "systemPrompt")) or
            manifest["split"] != v10_manifest["split"] or manifest["schedule"] != v10_manifest["schedule"] or
            read_json(comparison_plan) != {key: val for key, val in manifest.items() if key != "startedAt"} or
            any(sha256(runtime / path) != digest for path, digest in expected_source.items()) or
            provenance["developmentOnly"] is not True or provenance["nodeVersion"] != manifest["nodeVersion"] or
            provenance["runtime"]["runPairsV9Sha256"] != v9_manifest["sourceHashes"][RUN_PAIRS] or
            provenance["runtime"]["runPairsComparisonSha256"] != expected_source[RUN_PAIRS] or
            provenance["runtime"]["packageJsonSha256"] != sha256(runtime / "package.json") or
            provenance["runtime"]["dryRun"]["sha256"] != sha256(comparison_plan) or
            provenance["input"]["protocol"]["sha256"] != sha256(PROTOCOL) or
            provenance["input"]["questions"]["sha256"] != sha256(QUESTIONS)):
        raise ValueError("The comparison manifest or actual runtime differs from frozen v9.")

    schedule = manifest["schedule"]
    if (len(schedule) != 48 or set(runs.glob("repeat-*/*/*.json")) !=
            {result_path(runs, trial) for trial in schedule}):
        raise ValueError("The comparison must contain exactly the 48 final trial records.")
    retained = provenance["retained"]
    expected_new = [f"{qid}-C-1" for qid in new]
    if (provenance["pending"]["trialIds"] != expected_new or provenance["pending"]["count"] != len(expected_new) or
            retained["A"]["count"] != 24 or retained["A"]["manifestSha256"] != sha256(V10_RUN / "manifest.json") or
            retained["C"]["count"] != 12 or retained["C"]["manifestSha256"] != sha256(V9_RUN / "manifest.json") or
            retained["canonicalSha256ByTrial"].keys() != {trial["id"] for trial in schedule} - set(expected_new)):
        raise ValueError("The comparison provenance does not identify the 36 retained and 12 fresh trials.")
    for trial in schedule:
        qid, condition, trial_id = trial["queryId"], trial["condition"], trial["id"]
        result = result_path(runs, trial)
        trace = trace_path(runs, trial)
        with trace.open(encoding="utf-8") as handle:
            start = json.loads(next(handle, "{}"), object_pairs_hook=blind.unique_object)
        if start.get("type") != "start" or start.get("trial") != trial or start.get("question") != questions[qid]:
            raise ValueError(f'Comparison trace does not start with the frozen trial {trial["id"]}.')
        if trial_id in expected_new:
            attempts = (runs / "attempts" / trial_id).glob("attempt-*")
            published = [attempt for attempt in attempts
                         if result_path(attempt, trial).is_file() and trace_path(attempt, trial).is_file() and
                         result.samefile(result_path(attempt, trial)) and trace.samefile(trace_path(attempt, trial))]
            if len(published) != 1 or sha256(trace) == sha256(trace_path(V10_RUN, trial)):
                raise ValueError(f"Fresh v9 trial {trial_id} lacks its own published attempt and trace.")
        else:
            source = V10_RUN if condition == "A" else V9_RUN
            hashes = {"resultSha256": sha256(result), "traceSha256": sha256(trace)}
            if (hashes != retained["canonicalSha256ByTrial"][trial_id] or
                    sha256(result_path(source, trial)) != hashes["resultSha256"] or
                    sha256(trace_path(source, trial)) != hashes["traceSha256"]):
                raise ValueError(f"The reused record or trace differs for {trial_id}.")
    return manifest, finals, v10_manifest, v10_finals, v9_manifest


def read_verdicts(paths, expected):
    decisions = {}
    for path in paths:
        for row in read_lines(path):
            if (not {"id", "correct"} <= row.keys() or
                    not row.keys() <= {"id", "correct", "note", "confidence"} or
                    not isinstance(row["id"], str) or type(row["correct"]) is not bool or
                    row["id"] not in expected or row["id"] in decisions or
                    ("note" in row and not isinstance(row["note"], str)) or
                    ("confidence" in row and row["confidence"] not in {"low", "medium", "high"})):
                raise ValueError("Invalid, duplicate, or unexpected blind verdict.")
            decisions[row["id"]] = row["correct"]
    if decisions.keys() != expected:
        raise ValueError("Blind verdicts do not cover the expected opaque IDs.")
    return decisions


def metric_rows(path, runs, manifest, plan, finals, judge_models):
    metrics = read_json(path)
    if (metrics["stage"] != manifest["stage"] or metrics["runManifestSha256"] != sha256(runs / "manifest.json") or
            metrics["pricingUsdPerMillion"] != manifest["config"]["pricingUsdPerMillion"] or
            metrics["judgeModels"] != judge_models or (not judge_models and metrics["judgeUsage"])):
        raise ValueError(f"Metrics provenance does not match {runs.name}.")
    paired.check_schedule(metrics["rows"], plan, "development")
    rows = {}
    for row in metrics["rows"]:
        trial_id = row["id"]
        run = read_json(result_path(runs, row))
        full_cost, lower_cost = row["estimatedUsd"], row["estimatedUsdLowerBound"]
        valid_cost = DEVELOPMENT["valid_cost"]
        if (row["status"] not in paired.USABLE or row["status"] != run["status"] or
                row["steps"] != run["steps"] or row["observedUsage"] != run["usage"] or
                (row["status"] == "completed") != (trial_id in finals) or
                (trial_id not in finals and row["correct"] is not False) or
                (trial_id in finals and (type(row["correct"]) is not bool if judge_models else
                                         row["correct"] is not None)) or
                not valid_cost(lower_cost) or (full_cost is not None and
                                               (not valid_cost(full_cost) or full_cost != lower_cost))):
            raise ValueError(f"Metrics and final trial record differ for {trial_id}.")
        rows[trial_id] = row
    return metrics, rows


def published_scores(plan, old, questions, manifest, finals, v9_manifest):
    old_plan = {**plan, "cohorts": {"development": old}}
    old_finals = {trial["id"] for trial in v9_manifest["schedule"]
                  if blind.final_answer(V9_RUN, trial) is not None}
    old_metrics_path = V9_SCORING / "metrics.json"
    v9_metrics, v9_rows = metric_rows(old_metrics_path, V9_RUN, v9_manifest, old_plan, old_finals, ["codex-session"])
    v10_metrics, v10_rows = metric_rows(HERE / "metrics.json", V10_RUN, manifest, plan, finals,
                                       ["codex-session-double-blind"])
    analysis = read_json(HERE / "analysis.json")
    old_analysis = read_json(V9_SCORING / "analysis.json")
    if (analysis["developmentOnly"] is not True or analysis["protocolSha256"] != sha256(PROTOCOL) or
            analysis["questionsSha256"] != sha256(QUESTIONS) or
            analysis["v10RunManifestSha256"] != v10_metrics["runManifestSha256"] or
            analysis["v10MetricsSha256"] != sha256(HERE / "metrics.json") or
            analysis["v9RunManifestSha256"] != v9_metrics["runManifestSha256"] or
            analysis["v9MetricsSha256"] != sha256(old_metrics_path) or
            old_analysis["cohort"] != "development" or
            old_analysis["confirmationProtocolSha256"] != plan["developmentSelection"]["sourceV9ProtocolSha256"] or
            old_analysis["runManifestSha256"] != v9_metrics["runManifestSha256"] or
            old_analysis["summarySha256"] != sha256(old_metrics_path) or
            old_analysis["sourceHashes"] != v9_manifest["sourceHashes"] or
            v9_metrics["costBasis"] != v10_metrics["costBasis"] or
            v9_metrics["pricingUsdPerMillion"] != v10_metrics["pricingUsdPerMillion"]):
        raise ValueError("Published development scores do not match the published analysis or frozen runs.")

    labels = original_labels(questions, finals, v10_rows)
    return v9_rows, v10_rows, labels, v10_metrics["costBasis"]


def original_labels(questions, finals, rows):
    published_packet = HERE / "blind"
    mapping = read_json(published_packet / "private-map.json")["trials"]
    shard = read_lines(published_packet / "shard-01.jsonl")
    judgments = read_lines(HERE / "judgments.jsonl")
    by_trial = {row["trial_id"]: row for row in judgments}
    if (len(mapping) != len(finals) or set(mapping.values()) != finals.keys() or len(shard) != len(mapping) or
            {row["id"] for row in shard} != mapping.keys() or len(judgments) != len(finals) or
            by_trial.keys() != finals.keys() or any(not blind.OPAQUE_ID.fullmatch(opaque) for opaque in mapping)):
        raise ValueError("Published v10 review does not cover the actual completed final answers.")
    reviews = [read_verdicts([HERE / f"review-{i}.jsonl"], mapping.keys()) for i in (1, 2)]
    labels = {}
    for row in shard:
        opaque = row["id"]
        tid = mapping[opaque]
        qid = rows[tid]["queryId"]
        label = row["reference_answer"]
        verdict = by_trial[tid]
        votes = [review[opaque] for review in reviews]
        if (set(row) != {"id", "question", "model_answer", "reference_answer"} or
                row["question"] != questions[qid] or row["model_answer"] != finals[tid] or
                not isinstance(label, str) or not label.strip() or labels.setdefault(qid, label) != label or
                verdict["judge_model"] != "codex-session-double-blind" or verdict["status"] != "judged" or
                verdict["review_correct"] != votes or verdict["adjudicated"] is not (votes[0] != votes[1]) or
                verdict["correct"] is not rows[tid]["correct"] or
                (not verdict["adjudicated"] and verdict["correct"] is not votes[0])):
            raise ValueError(f"Published v10 scoring provenance differs for development question {qid}.")
    if labels.keys() != questions.keys():
        raise ValueError("The published v10 shard does not provide a consistent label for every frozen question.")
    return labels


def expected_packet(questions, labels, finals, v10_finals):
    rows = {}
    for version, answers in zip(VERSIONS, (finals, v10_finals)):
        for qid in questions:
            answer = answers.get(f"{qid}-C-1")
            if answer is not None:
                rows[f"{version}/{qid}"] = {"question": questions[qid], "reference_answer": labels[qid],
                                              "model_answer": answer}
    return rows


def write_packet(packet, expected):
    mapping = {}
    rows = []
    for trial, values in expected.items():
        opaque = secrets.token_hex(16)
        while opaque in mapping:
            opaque = secrets.token_hex(16)
        mapping[opaque] = trial
        rows.append({"id": opaque, **values})
    secrets.SystemRandom().shuffle(rows)
    packet.mkdir(mode=0o700)
    blind.write_private(packet / "shard-01.jsonl", blind.json_lines(rows))
    blind.write_private(packet / "private-map.json", json.dumps({"version": 1, "trials": mapping}) + "\n")
    print(f"Prepared {len(rows)} anonymous final answers from 48 version trials.")


def hash_files(paths):
    return [sha256(path) for path in paths]


def joined_scores(packet, expected, reviews, adjudication):
    private = read_json(packet / "private-map.json")
    mapping = private["trials"]
    shard = read_lines(packet / "shard-01.jsonl")
    if (set(private) != {"version", "trials"} or private["version"] != 1 or
            len(mapping) != len(expected) or set(mapping.values()) != expected.keys() or
            len(shard) != len(mapping) or {row["id"] for row in shard} != mapping.keys() or
            any(not blind.OPAQUE_ID.fullmatch(opaque) for opaque in mapping) or
            any(row != {"id": row["id"], **expected[mapping[row["id"]]]} for row in shard)):
        raise ValueError("The blind packet differs from the frozen reference labels or actual final answers.")
    first_paths, second_paths = [blind.verdict_paths(files) for files in reviews]
    tie_paths = blind.verdict_paths(adjudication) if adjudication else []
    if len(set(first_paths + second_paths + tie_paths)) != len(first_paths + second_paths + tie_paths):
        raise ValueError("Both reviews and any adjudication require distinct files.")
    first, second = (read_verdicts(paths, mapping.keys()) for paths in (first_paths, second_paths))
    disputed = {opaque for opaque in mapping if first[opaque] != second[opaque]}
    if disputed and not tie_paths:
        raise ValueError("Independent reviews disagree. Adjudicate these opaque IDs: " + ", ".join(sorted(disputed)))
    if tie_paths and not disputed:
        raise ValueError("Adjudication is only allowed for disputed opaque IDs.")
    final = {**first, **(read_verdicts(tie_paths, disputed) if disputed else {})}
    by_trial = {trial: {"correct": final[opaque], "reviewCorrect": [first[opaque], second[opaque]],
                        "adjudicated": opaque in disputed} for opaque, trial in mapping.items()}
    provenance = {
        "packetSha256": sha256(packet / "shard-01.jsonl"),
        "privateMapSha256": sha256(packet / "private-map.json"),
        "reviewOneSha256": hash_files(first_paths),
        "reviewTwoSha256": hash_files(second_paths),
        "adjudicationSha256": hash_files(tie_paths),
    }
    return by_trial, provenance


def comparison_summary(groups, baseline, candidate, baseline_name, candidate_name, plan):
    summaries = {}
    for label, ids in groups.items():
        result = DEVELOPMENT["compare"](ids, baseline, candidate, baseline_name, candidate_name, plan)
        summaries[label] = {"accuracy": result["accuracy"], "cost": result["cost"]}
    return {"baseline": baseline_name, "candidate": candidate_name, "groups": summaries}


def analyze(runs, manifest, metrics_path, finals, scored, v9_rows, v10_rows, cost_basis, old, new, plan, provenance):
    metrics, comparison_rows = metric_rows(metrics_path, runs, manifest, plan, finals, [])
    if metrics["costBasis"] != cost_basis:
        raise ValueError("Comparison metrics do not share the published cost basis.")
    sides = {side: {} for side in ("officialA", *VERSIONS)}
    changed = {version: [] for version in VERSIONS}
    previous = {version: {} for version in VERSIONS}
    questions = {}
    for qid in old + new:
        a_id, c_id = f"{qid}-A-1", f"{qid}-C-1"
        official, published_v10 = v10_rows[a_id], v10_rows[c_id]
        comparison_v9 = comparison_rows[c_id]
        retained_rows = [(official, comparison_rows[a_id])]
        if qid in old:
            retained_rows.append((v9_rows[c_id], comparison_v9))
        for retained, copy in retained_rows:
            if any(retained[key] != copy[key] for key in ("estimatedUsd", "estimatedUsdLowerBound")):
                raise ValueError(f"The recomputed cost differs for retained trial {retained['id']}.")

        scores = {"officialA": official}
        for version, row in zip(VERSIONS, (comparison_v9, published_v10)):
            score = scored.get(f"{version}/{qid}")
            correct = score["correct"] if score is not None else False
            scores[version] = {**row, "correct": correct}
            historical = v9_rows.get(c_id) if version == "v9C" else published_v10
            previous[version][qid] = historical or scores[version]
            if historical is not None and correct is not historical["correct"]:
                changed[version].append({"queryId": qid, "publishedCorrect": historical["correct"],
                                         "comparisonCorrect": correct, "reviewCorrect": score["reviewCorrect"],
                                         "adjudicated": score["adjudicated"]})
        for side, row in scores.items():
            sides[side][qid] = row
        questions[qid] = {
            "trials": {side: {key: row[key] for key in ("status", "correct", "steps", "estimatedUsd",
                                                         "estimatedUsdLowerBound")} for side, row in scores.items()},
        }
        for key, baseline, candidate in (("v10CMinusV9C", "v9C", "v10C"),
                                         ("v9CMinusOfficialA", "officialA", "v9C")):
            before, after = (scores[side]["estimatedUsd"] for side in (baseline, candidate))
            questions[qid][f"{key}Usd"] = (
                after - before if before is not None and after is not None else None)

    groups = {"all": old + new, "new": new, "reused": old}
    comparisons = {
        "v9CToV10C": comparison_summary(groups, sides["v9C"], sides["v10C"], "v9C", "v10C", plan),
        "officialAToV9C": comparison_summary(groups, sides["officialA"], sides["v9C"], "officialA", "v9C", plan),
    }
    if any(changed.values()):
        comparisons["usingPublishedScoresWhereAvailable"] = {
            "v9CToV10C": comparison_summary(groups, previous["v9C"], previous["v10C"], "v9C", "v10C", plan),
            "officialAToV9C": comparison_summary(groups, sides["officialA"], previous["v9C"], "officialA", "v9C", plan),
        }
    return {
        "developmentOnly": True,
        "costBasis": cost_basis,
        "bootstrap": {"seed": plan["criteria"]["bootstrapSeed"], "draws": plan["criteria"]["bootstrapDraws"],
                      "confidence": plan["criteria"]["costBootstrapConfidence"]},
        "provenance": provenance,
        "review": {"finalAnswers": len(scored), "adjudicated": sum(row["adjudicated"] for row in scored.values())},
        "scoreChanges": changed,
        "comparisons": comparisons,
        "questions": questions,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("verify-input", help="Verify published development scores and blind-label provenance offline.")
    prepare = commands.add_parser("prepare", help="Write an anonymous version comparison packet.")
    score = commands.add_parser("assess", help="Combine two blind reviews and report the version comparison.")
    for command in (prepare, score):
        command.add_argument("--runs", type=Path, required=True)
        command.add_argument("--runtime", type=Path, help="Defaults to the runtime directory beside --runs.")
        command.add_argument("--packet", type=Path, required=True)
    score.add_argument("--judge-one", nargs="+", required=True)
    score.add_argument("--judge-two", nargs="+", required=True)
    score.add_argument("--adjudication", nargs="+")
    score.add_argument("--metrics", type=Path, required=True)
    score.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        plan, old, new, questions = frozen_cohort()
        if args.action == "verify-input":
            v10_manifest, v10_finals = DEVELOPMENT["verify_completed"](V10_RUN, plan)
            v9_manifest = read_json(V9_RUN / "manifest.json")
            published_scores(plan, old, questions, v10_manifest, v10_finals, v9_manifest)
            print("Verified published scores and matching reference labels for the frozen 24 development questions.")
            return

        runtime = args.runtime or args.runs.parent / "runtime"
        manifest, finals, v10_manifest, v10_finals, v9_manifest = verify_runs(args.runs, runtime, plan, old, new, questions)
        v9_rows, v10_rows, labels, cost_basis = published_scores(plan, old, questions, v10_manifest, v10_finals, v9_manifest)
        expected = expected_packet(questions, labels, finals, v10_finals)
        if args.action == "prepare":
            write_packet(args.packet, expected)
            return

        scores, review_provenance = joined_scores(args.packet, expected, (args.judge_one, args.judge_two), args.adjudication)
        provenance = {
            "protocolSha256": sha256(PROTOCOL),
            "questionsSha256": sha256(QUESTIONS),
            "comparisonManifestSha256": sha256(args.runs / "manifest.json"),
            "comparisonMetricsSha256": sha256(args.metrics),
            "comparisonProvenanceSha256": sha256(args.runs.parent / "provenance.json"),
            "comparisonRuntimeSourceHashes": manifest["sourceHashes"],
            "originalV9MetricsSha256": sha256(V9_SCORING / "metrics.json"),
            "publishedV10MetricsSha256": sha256(HERE / "metrics.json"),
            "publishedV10AnalysisSha256": sha256(HERE / "analysis.json"),
            "publishedV10JudgmentsSha256": sha256(HERE / "judgments.jsonl"),
            "publishedV10ReferenceShardSha256": sha256(HERE / "blind" / "shard-01.jsonl"),
            **review_provenance,
        }
        result = analyze(args.runs, manifest, args.metrics, finals, scores, v9_rows, v10_rows, cost_basis, old, new,
                         plan, provenance)
        blind.write_private(args.output, json.dumps(result, indent=2, allow_nan=False) + "\n")
        changes = result["scoreChanges"]
        print(f"Wrote paired development comparisons with {len(changes['v9C'])} v9 and {len(changes['v10C'])} v10 score changes.")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
