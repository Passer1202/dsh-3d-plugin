"""Prepare private reference labels after both v12 development batches complete."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent
INPUT = runpy.run_path(str(HERE / "prepare-input.py"))

import blind_judge as blind
from confirmation import CONDITIONS, USABLE, load_protocol, verify_manifest
from prepare import checked_upstream


PROTOCOL, QUESTIONS = INPUT["PROTOCOL"], INPUT["QUESTIONS"]
V10 = INPUT["V10_PROTOCOL"].parent
OUTPUT = HERE / "references.jsonl"
COLUMNS = INPUT["COLUMNS"] + ["answer"]
digest = INPUT["digest"]


def completed_batches(plan, questions):
    batches = [HERE / name for name in ("current", "focused")]
    for runs in batches:
        marker = runs / "complete.json"
        if (not marker.is_file() or blind.read_json(marker) != {"recorded": 72}
                or (runs / ".runner-active").exists()):
            raise ValueError(f"Finish all 72 positions in {runs.name} before opening reference labels.")
    manifests = []
    for runs in batches:
        name = runs.name
        manifest = verify_manifest(runs, PROTOCOL, plan, "development")
        if (manifest["questionSha256"] != digest(QUESTIONS) or manifest["split"]["dev"] != list(questions)
                or manifest["config"]["detector"].get("focusRepeatedDocument", False) != (name == "focused")):
            raise ValueError(f"The {name} manifest does not match the frozen experiment.")
        for trial in blind.planned_trials(manifest, conditions=CONDITIONS):
            qid, tid, side = (trial[key] for key in ("queryId", "id", "condition"))
            answer = blind.final_answer(runs, trial)
            record = blind.read_json(runs / f"repeat-1/{side}/{qid}.json")
            with (runs / "traces" / f"{tid}.jsonl").open(encoding="utf-8") as trace:
                start = json.loads(next(trace, "{}"), object_pairs_hook=blind.unique_object)
            if (record["status"] not in USABLE or (record["status"] == "completed") != (answer is not None)
                    or len(record["result"]) != int(answer is not None)
                    or type(record["steps"]) is not int or not 1 <= record["steps"] <= plan["maxSteps"]
                    or not isinstance(record["usage"], list) or start.get("type") != "start"
                    or start.get("trial") != trial or start.get("question") != questions[qid]["query"]):
                raise ValueError(f"Unusable {name} run record for trial {tid}.")
        manifests.append(manifest)
    current, focused = manifests
    expected_focus_config = {**current["config"], "detector": {
        **current["config"]["detector"], "focusRepeatedDocument": True,
    }}
    if (focused["config"] != expected_focus_config or
            any(current[key] != focused[key] for key in ("schedule", "systemPrompt", "sourceHashes", "nodeVersion"))):
        raise ValueError("The two completed batches do not share the frozen comparison settings.")


def original_labels(plan, questions):
    comp = runpy.run_path(str(V10 / "compare-versions.py"))
    development = comp["DEVELOPMENT"]
    v10_plan, v10_questions = development["frozen_inputs"]()
    selection = plan["developmentSelection"]
    runs = V10 / "development"
    manifest, finals = development["verify_completed"](runs, v10_plan)
    published = blind.read_json(V10 / "analysis.json")
    metrics = V10 / "metrics.json"
    if (published["v10MetricsSha256"] != digest(metrics)
            or published["v10RunManifestSha256"] != digest(runs / "manifest.json")
            or published["questionsSha256"] != selection["sourceV10QuestionsSha256"]
            or published["protocolSha256"] != selection["sourceV10ProtocolSha256"]
            or list(v10_questions) != selection["reusedQuestionIds"]
            or any(questions[qid]["query"] != query for qid, query in v10_questions.items())):
        raise ValueError("Archived v10 grading inputs differ from the reused questions.")
    _, rows = comp["metric_rows"](metrics, runs, manifest, v10_plan, finals, ["codex-session-double-blind"])
    return comp["original_labels"](v10_questions, finals, rows)


def new_labels(plan, questions):
    root = INPUT["BENCHMARK"]
    receipt = blind.read_json(INPUT["RECEIPT"])
    config = blind.read_json(INPUT["EVALUATION"] / "config.json")
    upstream = checked_upstream(root / "upstream", config)
    git = ["git", "-C", str(root / "provenance/dataset-git")]
    pin = plan["datasetRevision"]
    current_ids = set(plan["developmentSelection"]["newQuestionIds"])
    if (receipt["datasetRevision"] != pin or receipt["protocolSha256"] != digest(PROTOCOL)
            or config["upstream"]["datasetRevision"] != pin):
        raise ValueError("Dataset provenance does not match the complete experiment.")
    decrypt = runpy.run_path(str(upstream / "scripts_build_index/decrypt_dataset.py"))

    def read_shard(shard):
        name = Path(shard["path"]).name
        rows, fetched = INPUT["load_shard"](name, git, pin, current_ids, decrypt, columns=COLUMNS)
        if any(fetched[key] != shard[key] for key in ("path", "lfsSha256", "bytes", "selectedQuestionIds")):
            raise ValueError("Label shard differs from the frozen question provenance.")
        return rows

    labels = {}
    selected_shards = [shard for shard in receipt["shards"] if shard["selectedQuestionIds"]]
    with ThreadPoolExecutor(max_workers=3) as pool:
        for rows in pool.map(read_shard, selected_shards):
            for row in rows:
                qid = row["query_id"]
                if (row.keys() != set(COLUMNS) or qid in labels or row["query"] != questions[qid]["query"]
                        or not isinstance(row["answer"], str) or not row["answer"].strip()):
                    raise ValueError("New reference does not match the frozen question.")
                labels[qid] = row["answer"]
    if labels.keys() != current_ids:
        raise ValueError("New references do not cover the 12 newly sampled question IDs.")
    return labels


def main():
    plan = load_protocol(PROTOCOL, "development")
    questions = INPUT["read_questions"](QUESTIONS)
    selection = plan["developmentSelection"]
    if (len(questions) != 36 or len(selection["newQuestionIds"]) != 12
            or len(selection["reusedQuestionIds"]) != 24 or list(questions) != plan["cohorts"]["development"]
            or selection["questionSha256"] != digest(QUESTIONS)):
        raise ValueError("Question-only input does not match the frozen v12 development cohort.")
    completed_batches(plan, questions)
    if OUTPUT.exists():
        raise FileExistsError("Private references already exist.")
    answers = {**original_labels(plan, questions), **new_labels(plan, questions)}
    blind.write_private(OUTPUT, blind.json_lines({**row, "answer": answers[qid]} for qid, row in questions.items()))
    print(f"Prepared {len(questions)} private development references.")


if __name__ == "__main__":
    main()
