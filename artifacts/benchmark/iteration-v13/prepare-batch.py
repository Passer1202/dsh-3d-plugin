"""Freeze a new candidate. Reuse all 12 complete official trials without loading judgments."""
import argparse
from hashlib import sha256
import json
import os
import subprocess
from pathlib import Path


HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent / "iteration-v12/flash"
LIMITS = {"lean": 0.85, "balanced": 0.85, "recovery": 0.62}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def load(name):
    return json.loads((ARCHIVE / name).read_text())


def prepare(profile, node, *, directory=HERE, stop=None, resume_balanced=False, retained_split=None, prior_runs=None):
    if digest(ARCHIVE / "analysis.json") != "91866a192afe2ef614fa26ae0cb5045af1853ac10ac5bb60407ec88651024f3b":
        raise ValueError("Archived Flash summary changed")
    hashes = load("analysis.json")["hashes"]
    for name in ["protocol.json", "plan.json", "questions.jsonl", "runs/manifest.json", "runs/complete.json", "metrics.json"]:
        if digest(ARCHIVE / name) != hashes[name]:
            raise ValueError("Archived input changed: " + name)
    original = load("protocol.json")
    diag = load("diagnostics.json")
    ids = original["cohorts"]["development"]
    if len(ids) != 12 or load("runs/complete.json") != {"recorded": 24}:
        raise ValueError("Incomplete baseline")
    root = directory / profile
    limit = LIMITS[profile] if stop is None else stop
    if (root / "runs/manifest.json").exists():
        raise ValueError("Already started")
    baseline = {}
    for qid in ids:
        tid = qid + "-A-1"
        record, trace = f"runs/repeat-1/A/{qid}.json", f"runs/traces/{tid}.jsonl"
        result = load(record)
        if (result["trial_id"] != tid or result["status"] != "completed"
                or digest(ARCHIVE / trace) != diag["questions"][qid]["official"]["traceSha256"]):
            raise ValueError("Changed archived record " + tid)
        baseline[tid] = {"resultSha256": digest(ARCHIVE / record), "traceSha256": digest(ARCHIVE / trace)}
        for name in [record, trace]:
            source, target = ARCHIVE / name, root / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not target.exists():
                os.link(source, target)
            if target.is_symlink() or not target.samefile(source):
                raise ValueError("Unrecognized destination " + tid)
    protocol = {**original, "profile": profile, "baseline": baseline,
                "budget": f"Stop new requests at {limit} CNY excluding in-flight requests. No reference access before completion.",
                "decision": "Screen on all 12 pairs. Equal or more correct and at least 25% lower cost. No confirmatory claim.",
                "developmentGate": {"minimumCorrectDelta": 0, "minimumRelativeSaving": 0.25}}
    if profile == "recovery" or resume_balanced or prior_runs:
        protocol["firstPass"] = json.loads(subprocess.check_output([
            node, HERE.parents[2] / "evaluation/reuse-first-pass.mjs", prior_runs or HERE / "balanced/runs", profile]))
        stages = "all three" if prior_runs else "both"
        protocol["budget"] += f" Bill {stages} passes in the method comparison. Only new HTTP requests count toward the stop."
    if retained_split is not None:
        protocol["retainedSplit"] = retained_split
    if profile == "split-fast":
        protocol["profileSelection"] = {"minimumCorrect":11, "maximumTotalCnyExclusive":0.57654794,
                                 "referenceProfile":"split-plus"}
        protocol["decision"] += " Prefer to split-plus only with at least 11 correct at lower full cost."
    path = root / "protocol.json"
    text = json.dumps(protocol, indent=2) + "\n"
    if not path.exists():
        with path.open("x") as out:
            out.write(text)
    if path.read_text() != text:
        raise ValueError("Protocol mismatch")
    print(profile, len(baseline), "official records reused, stop at", limit, "CNY")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=LIMITS)
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    prepare(args.profile, args.node)
