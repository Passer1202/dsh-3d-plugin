"""Prepare, independently grade and audit a frozen Flash batch from the repo root."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
V13 = HERE.parent / "iteration-v13"
ROOT = HERE.parents[2]
BUDGETS = {"split": 0.39, "split-focus": 0.07, "split-plus": 0.085, "split-fast": 0.06}


def previous(script):
    spec = importlib.util.spec_from_file_location("v13", V13 / (script + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reuse_split(profile, node):
    # No labels, votes or evaluation outcomes participate in this decision.
    eligible = json.loads(subprocess.check_output([node, ROOT / "evaluation/reuse-first-pass.mjs",
                      V13 / "balanced/runs", profile, "--unchanged"]))
    score = previous("score")
    archive = score.candidate(HERE / "split")
    _, manifest, _, _ = score.checked_run(archive)
    signatures = {}
    for trial in manifest["schedule"]:
        if trial["condition"] != "C" or not eligible[trial["id"]]:
            continue
        paths = {"resultSha256": f"repeat-1/C/{trial['queryId']}.json",
                 "traceSha256": f"traces/{trial['id']}.jsonl"}
        record = signatures[trial["id"]] = {}
        for key, path in paths.items():
            src, dst = archive.RUNS / path, HERE / profile / "runs" / path
            dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not dst.exists():
                os.link(src, dst)
            if dst.is_symlink() or not dst.samefile(src):
                raise ValueError("Expected an unchanged retained trial")
            record[key] = score.sha(src)
    return signatures


def freeze(profile, node):
    budget = BUDGETS[profile]
    folder = HERE / profile
    if (folder / "runs/manifest.json").exists():
        raise ValueError("Already started")
    retained = reuse_split(profile, node) if profile == "split-focus" else None
    prior_runs = HERE / "split-focus/runs" if profile in ("split-plus","split-fast") else None
    if prior_runs:
        score = previous("score")
        score.checked_run(score.candidate(prior_runs.parent))
    previous("prepare-batch").prepare(profile, node, directory=HERE, stop=budget, resume_balanced=not prior_runs,
                                     retained_split=retained, prior_runs=prior_runs)
    plan = subprocess.check_output([node, ROOT / "evaluation/run-pairs.mjs", "--provider", "deepseek",
        "--questions", HERE.parent / "iteration-v12/flash/questions.jsonl", "--cohort", "development",
        "--protocol", folder / "protocol.json", "--flash-stop-cny", str(budget), "--concurrency", "4", "--plan"])
    first = json.loads((V13 / "balanced/plan.json").read_bytes())
    current = json.loads(plan)
    for name in ("stage", "schedule", "split", "systemPrompt", "nodeVersion", "questionSha256"):
        if first[name] != current[name]:
            raise ValueError("Changed first-pass protocol " + name)
    if (current["config"] != {**first["config"], "detector": {"flashProfile":profile, "finalizeAtLimit":True}}
            or current["flashStopCny"] != budget):
        raise ValueError("Configuration or budget changed")
    path = folder / "plan.json"
    if not path.exists():
        with path.open("xb") as out:
            out.write(plan)
    if path.read_bytes() != plan:
        raise ValueError("Plan changed")
    retries = json.loads((folder / "protocol.json").read_bytes())["firstPass"]
    print(sum(r["retry"] and tid not in (retained or {}) for tid,r in retries.items()), "new follow-ups.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=BUDGETS)
    parser.add_argument("action", choices=["freeze", "prepare", "assess", "diagnose"])
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    if args.action == "freeze":
        freeze(args.profile, args.node)
    elif args.action == "diagnose":
        previous("diagnose").diagnose(HERE / args.profile)
    else:
        previous("score").main(HERE)
