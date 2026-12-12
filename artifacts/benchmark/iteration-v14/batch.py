"""Prepare, independently grade and audit a frozen Flash batch from the repo root."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
V13 = HERE.parent / "iteration-v13"
ROOT = HERE.parents[2]
BUDGETS = {"split": 0.39}


def previous(script):
    spec = importlib.util.spec_from_file_location("v13", V13 / (script + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def freeze(profile, node):
    budget = BUDGETS[profile]
    previous("prepare-batch").prepare(profile, node, directory=HERE, stop=budget, resume_balanced=True)
    folder = HERE / profile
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
    print(sum(r["retry"] for r in retries.values()), "questions routed to a fresh follow-up.")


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
