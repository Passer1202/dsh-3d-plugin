"""Reproduce the fresh Flash selection and pin the question-only paired plan."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import runpy
import subprocess
import sys

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "evaluation"))
from blind_judge import json_lines, read_json, write_private
from confirmation import load_protocol, previous_ids, rank_ids
from prepare import checked_upstream, evidence_path, verify_split

INPUT = runpy.run_path(str(BENCH / "iteration-v12/prepare-input.py"))
COMMIT = "53bfdf77bf02d6800bd9902997c92870b5789cad"
SEED = "dsh-flash-53bfdf7-independent-12-v1"
PROFILE = "split-fast"
LIMIT_CNY = 2.4
N = 12


def require(value, message):
    if not value:
        raise ValueError(message)


def save(name, obj):
    path = HERE / name
    data = obj if isinstance(obj, str) else json.dumps(obj, indent=2) + "\n"
    if not path.exists():
        write_private(path, data)
    require(path.read_text() == data, f"Frozen file differs: {name}")


def selection():
    plan = load_protocol(HERE / "selection.json", "confirmation")
    config = read_json(ROOT / "evaluation/config.json")
    split = read_json(ROOT / "evaluation/split.json")
    upstream = checked_upstream(BENCH / "upstream", config)
    verify_split(upstream, split)
    pool = {line.split()[0] for line in evidence_path(upstream, split).read_text().splitlines() if line.strip()}
    prior = set(plan["excludedQuestionIds"])
    selected = plan["cohorts"]["confirmation"]
    reserve = read_json(BENCH / "iteration-v9/protocol.json")["cohorts"]["confirmation"]
    require(len(pool) == 830 and len(reserve) == 80 and len(prior) == 272 and set(reserve) <= prior <= pool,
            "Unexpected history or reserved questions")
    require(plan["profile"] == PROFILE and plan["seed"] == SEED and len(selected) == N
            and len(plan["cohorts"]["development"]) == 2 and plan["datasetRevision"] == config["upstream"]["datasetRevision"]
            and plan["cohorts"]["development"] + selected == rank_ids(pool - prior, SEED)[:N+2],
            "Unexpected question draw")
    if not (HERE / "protocol.json").exists():
        require(previous_ids(BENCH, split) & pool == prior, "New history since selection")
    for path in BENCH.glob("iteration-*/**/protocol*.json"):
        if HERE not in path.parents:
            for group in read_json(path).get("cohorts", {}).values():
                require(not set(selected).intersection(group), "Overlapping prior group")
    return plan, selected, upstream


def protocol(plan, digest):
    return {**plan, "frozenRevision":COMMIT, "questionSha256":digest, "provider":"deepseek",
            "validationOnly":True, "concurrency":4, "flashStopCny":LIMIT_CNY,
            "budget":"Stop sending after the shared CNY estimate reaches the limit. In-flight requests may finish.",
            "costBasis":"Weekend CNY per million tokens: 1 uncached input, 0.02 cached input, 4 output.",
            "freshRun":"All 12 confirmation pairs run from scratch. The two other IDs are unused. No historical answers.",
            "screen":{"minimumCorrectDelta":0,"minimumRelativeSaving":0.25,
                      "interpretation":"Descriptive threshold only. Report the frozen joint statistical test separately."},
            "review":{"model":"gpt-6.2-sol","effort":"ultra","independent":2,"adjudication":"disagreements only"}}


def check_inputs():
    selection_plan, ids, upstream = selection()
    plan = load_protocol(HERE / "protocol.json", "confirmation")
    questions = INPUT["read_questions"](HERE / "questions.jsonl")
    receipt = read_json(HERE / "question-provenance.json")
    require(plan == protocol(selection_plan, INPUT["digest"](HERE / "questions.jsonl"))
            and receipt["questionSha256"] == plan["questionSha256"] and list(questions) == ids
            and len({r["query"].strip() for r in questions.values()}) == N
            and len(receipt["shards"]) == 6
            and sorted(q for sh in receipt["shards"] for q in sh["selectedQuestionIds"]) == sorted(ids)
            and all(s["field"] in ("query_id", "query", "footer", "footer-length")
                    for sh in receipt["shards"] for s in sh["ranges"]), "Changed input or unexpected columns")
    return plan, questions, upstream


def generate(node, verify):
    plan, _, _ = check_inputs()
    args = [node, ROOT / "evaluation/run-pairs.mjs", "--provider", "deepseek",
            "--protocol", HERE / "protocol.json", "--cohort", "confirmation", "--questions", HERE / "questions.jsonl",
            "--flash-stop-cny", str(LIMIT_CNY), "--concurrency", "4", "--plan"]
    data = subprocess.check_output(args, cwd=ROOT)
    actual = json.loads(data)
    expected = read_json(BENCH / "iteration-v14/split-fast/plan.json")
    require(all(actual[k] == expected[k] for k in ("nodeVersion", "systemPrompt", "config"))
            and actual["flashStopCny"] == LIMIT_CNY and actual["confirmationCohort"] == "confirmation"
            and len(actual["schedule"]) == N*2 and actual["questionSha256"] == plan["questionSha256"]
            and actual["split"]["dev"] == plan["cohorts"]["confirmation"], "Unexpected Flash settings")
    for name, digest in actual["sourceHashes"].items():
        content = subprocess.check_output(["git","show",COMMIT+":"+name],cwd=ROOT)
        require(sha256(content).hexdigest() == digest, "Code differs from frozen commit: "+name)
    if verify:
        require((HERE / "plan.json").read_bytes() == data, "Plan changed")
    else:
        save("plan.json", data.decode())
    print("Verified 12 new pairs and", len(actual["sourceHashes"]), "source hashes at", COMMIT[:7])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["questions","plan","verify"])
    parser.add_argument("--node", default="node")
    options = parser.parse_args()
    if options.action != "questions":
        generate(options.node,options.action == "verify")
        return
    base, ids, upstream = selection()
    require(not (HERE / "runs/manifest.json").exists(), "Batch already started")
    questions, shards = INPUT["load_new"](upstream, base["datasetRevision"], ids)
    require(set(questions) == set(ids), "Missing question-only rows")
    payload = json_lines(questions[q] for q in ids)
    digest = sha256(payload.encode()).hexdigest()
    save("questions.jsonl",payload)
    save("question-provenance.json",{"questionSha256":digest,"shards":shards})
    save("protocol.json",protocol(base,digest))
    check_inputs()
    print("Prepared", len(ids), "new question-only rows.")


if __name__ == "__main__":
    main()
