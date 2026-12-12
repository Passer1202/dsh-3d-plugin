"""Verify and link previously sampled positions before starting a fresh batch."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path


HERE = Path(__file__).resolve().parent
OLD = HERE.parent / "iteration-v10"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def settings(config):
    # Both options are condition C only. An omitted option defaults to off.
    detector = {"focusAuditPassages": False, "focusRepeatedDocument": False, **config["detector"]}
    return {**config, "detector": detector}


def main(batch):
    current = batch == "current"
    source = OLD / "development" if current else HERE / "current"
    target = HERE / batch
    plan = read(HERE / f"{batch}-plan.json")
    archive = read(source / "manifest.json")
    expected = settings(archive["config"])
    expected["detector"]["focusRepeatedDocument"] = not current
    require(settings(plan["config"]) == expected, "Model, tool, pricing or budget mismatch")
    require(archive["systemPrompt"] == plan["systemPrompt"] and archive["nodeVersion"] == plan["nodeVersion"],
            "Different system prompt or runtime")
    require(read(source / "complete.json") == {"recorded": len(archive["schedule"])}, "Incomplete source")
    require(not (target / "manifest.json").exists(), "Use --resume for a batch that has started")
    protocol = read(HERE / "protocol.json")
    questions = HERE / "development-questions.jsonl"
    require(plan["questionSha256"] == digest(questions)
            and plan["confirmationProtocolSha256"] == digest(HERE / "protocol.json"), "Wrong cohort")
    texts = {x["query_id"]: x["query"] for x in map(json.loads, questions.read_text().splitlines())}
    require(list(texts) == protocol["cohorts"]["development"] and len(texts) == 36, "Question order changed")
    receipts = read(OLD / "sampling-receipts.json")
    originals = {item["id"]: item for item in receipts["trials"]}
    if current:
        require(receipts["plan"]["manifest"]["sha256"] == digest(source / "manifest.json"), "Wrong archive")
    else:
        require(archive["sourceHashes"] == plan["sourceHashes"], "Different experiment code")
    retained = []
    links = []
    for trial in archive["schedule"]:
        if not current and trial["condition"] != "A":
            continue
        require(trial in plan["schedule"], "Trial not in new plan")
        qid, side, tid = trial["queryId"], trial["condition"], trial["id"]
        result = source / f"repeat-1/{side}/{qid}.json"
        trace = source / f"traces/{tid}.jsonl"
        record = read(result)
        with trace.open() as log:
            start = json.loads(next(log))
        require(start["question"] == texts[qid] and start["trial"] == trial and record["trial_id"] == tid,
                f"Trial identity mismatch for {tid}")
        require(record["status"] in {"completed", "budget_exhausted"} and 1 <= record["steps"] <= 100,
                f"Unusable source for {tid}")
        for key, path in (("result", result), ("trace", trace)):
            if tid in originals:
                require(digest(path) == originals[tid][key]["sha256"], f"Historical {key} mismatch for {tid}")
            links.append((path, target / path.relative_to(source)))
        retained.append(tid)
    require(len(set(retained)) == len(retained) == (48 if current else 36), "Unexpected retained count")
    for path, destination in links:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            require(destination.samefile(path), f"Unexpected file at {destination}")
        else:
            os.link(path, destination)
    provenance = {"source": str(source.relative_to(HERE.parent)), "sourceManifestSha256": digest(source / "manifest.json"),
                  "retained": retained, "scheduledFresh": [t["id"] for t in plan["schedule"] if t["id"] not in retained]}
    (target / "retained.json").write_text(json.dumps(provenance, indent=2) + "\n")
    print(f"{batch}: retained {len(retained)}, new {len(provenance['scheduledFresh'])}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", choices=("current", "focused"))
    main(parser.parse_args().batch)
