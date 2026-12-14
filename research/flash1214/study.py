"""Freeze the Flash-1214 cohorts and pilot. Only 'input' fetches data, never answers."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "artifacts/benchmark"
OUT = BENCH / "iteration-v16"
EVAL = ROOT / "evaluation"
sys.path.insert(0, str(EVAL))
from blind_judge import json_lines, read_json as read, write_private
from confirmation import (CRITERIA, check_schedule, flash_settings, load_protocol, previous_ids, rank_ids)
from prepare import checked_upstream, evidence_path, verify_split

INPUT = runpy.run_path(str(BENCH / "iteration-v12/prepare-input.py"))
REV = "9b36c7117b2f7c32f5d115a7c17a5597fd666866"
SEED = "dsh-flash-1214-course-20261214-v1"
VERSION = "DeepSeek-V4.1-Flash-1214"
SIZES = {"pilot": 8, "tuning": 24, "validation": 12, "retrieval": 100, "testReserve": 400}
PROFILE = "split-fast"
CAP = 1.80
WORKERS = 3
STUDY = OUT / "protocol-study.json"


def need(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    text = value if isinstance(value, str) else json.dumps(value, indent=2, allow_nan=False) + "\n"
    if not path.exists():
        write_private(path, text)
    need(path.read_text() == text, f"Record differs from the existing file {path.name}")


def upstream():
    config = read(EVAL / "config.json")
    split = read(EVAL / "split.json")
    repo = checked_upstream(BENCH / "upstream", config)
    verify_split(repo, split)
    return repo


def scoped_evidence(path, allowed):
    """Parse relevance only for the IDs of an already closed batch."""
    evidence = {q:set() for q in allowed}
    need(evidence and all(isinstance(q,str) and q.isdecimal() for q in evidence), "Invalid evidence scope")
    with path.open(encoding="utf8") as rows:
        for line in rows:
            parts = line.split(None,1)
            if not parts or parts[0] not in evidence:
                continue
            q,_,doc,rel = line.split()
            if float(rel)>0:
                evidence[q].add(doc)
    need(all(evidence.values()), "Missing scoped evidence")
    return evidence


def partition(pool, old):
    need(len(pool) == 830 and len(old) == 286 and old < pool, "Unexpected source pool or history")
    ranked = rank_ids(pool - old, SEED)
    need(len(ranked) == sum(SIZES.values()), "Unexpected pool size")
    groups = {}
    i = 0
    for role, n in SIZES.items():
        groups[role] = ranked[i:i+n]
        i += n
    return groups


def history():
    prior = read(BENCH / "iteration-v15/protocol.json")
    return set(prior["excludedQuestionIds"]).union(*prior["cohorts"].values())


def design(groups):
    return {
        "study": "Flash 1214 course study", "dateBeijing": "2026-12-14",
        "model": "deepseek-flash", "documentedVersion": VERSION, "pilotRevision": REV,
        "seed": SEED, "order": "Sort unused IDs by ascending SHA256 of UTF8 seed:ID, ties by ID.",
        "poolSize": 830, "excludedQuestionIds": sorted(history()), "cohorts": groups,
        "pilot": {"role": "screen only", "official": "A", "candidate": PROFILE,
                  "additionalControl": "N offline. Reuse an A response only on byte-identical request. Stop at first mismatch.",
                  "ablation": "Submit C's observed initial final answer before any recovery, using that prefix's cost.",
                  "continueIf": "A misses at least two of eight OR C matches or exceeds A and saves at least 25 percent.",
                  "strictlySeparateFromTest": True, "stopCny": CAP, "offPeakOnly": True},
        "tuning": {"blocks": [12, 12], "maxCandidatesPerBlock": 2, "reuse": "Only identical observations with full cost.",
                   "selection": "Require at least as many correct and 25% lower model fees. Rank by correct then cost."},
        "validation": {"candidates": 1, "minimumCorrectDelta": 0, "minimumSaving": 0.25,
                       "failure": "Do not open confirmation. Report validation failure."},
        "retrieval": {"source": "Tevatron/browsecomp-plus-runs", "revision": "3c2b136c6382d2f7d43587bbc0a77f68b024c339",
                      "sha256": {"gpt5": "74e8e2b24d0ff250ec86a26c392a55a9a5d34ac9911d253b2e35e017341cf944",
                                 "o3": "3a57de8d173f88fc54f0b2bf5598f2eea08dc1658ef6e224faad9e9ef21256a2"},
                      "prefixSearches": 5, "maxExtraSearches": 5,
                      "compare": "Next recorded searches vs frozen splitQueries from prefix only. Use the smaller available count, even zero.",
                      "metric": "Macro recall over all IDs per trace source. Secondary: first hit. No answer accuracy. Local BM25 top 5."},
        "confirmation": {"onlyAfterFundingAndValidation": True, "testOrdering": "One fixed prefix. Never choose size using test outcomes.",
                         "allowedSizes": list(range(80, 401, 20)), "repeats": 1, "arms": ["A", "C"],
                         "pairOrder": "AC, CA alternating", "maxSteps": 100, "timeoutMs": 900000,
                         "offPeakOnly": True, "originalJointTest": CRITERIA,
                         "target": "Positive accuracy difference and two-sided exact McNemar p <= .05, plus cost goal.",
                         "practicalFloor": "At least as many correct in the sample plus cost goal. Does not prove population non-inferiority.",
                         "costGoal": "At least 25% lower mean CNY cost with upper 95% paired bootstrap difference below zero.",
                         "accuracySensitivity": "One-sided 95% conservative lower bound on matched difference, margin -5pp, not a substitute for observed parity.",
                         "missing": "Exhaustion counts wrong. Incomplete pairs or unknown fees block confirmation. Report retries separately.",
                         "independence": "No prior test answers, labels, evidence, reuse, tuning or optional outcome stopping."},
        "review": {"model":"gpt-6.2-sol", "effort":"ultra", "independent":2, "adjudication":"disagreements only"},
    }


def check_design(use_pool=False):
    data = read(STUDY)
    drawn = [q for group in data["cohorts"].values() for q in group]
    pool = set(drawn) | history()
    if use_pool:
        official = {line.split()[0] for line in evidence_path(upstream(), read(EVAL/"split.json")).read_text().splitlines() if line.strip()}
        need(pool == official, "Different official pool")
    need(data == design(partition(pool, history())) and list(data["cohorts"]) == list(SIZES), "Changed split or study design")
    return data


def pilot_protocol(study, digest_):
    cfg, split = read(EVAL/"config.json"), read(EVAL/"split.json")
    need(cfg["agent"]["documentedVersion"] == VERSION, "Wrong Flash release")
    return {"version": 1, "groups": ["A", "C"], "seed": SEED, "provider": "deepseek", "model": study["model"],
            "profile": PROFILE, "maxSteps": 100, "timeoutMs": 900000, "flashSettings": flash_settings(cfg),
            "datasetRevision": cfg["upstream"]["datasetRevision"], "indexRevision": cfg["upstream"]["indexRevision"],
            "sourceGitBlob": split["source_git_blob"], "excludedQuestionIds": study["excludedQuestionIds"],
            "cohorts": {"development": study["cohorts"]["pilot"]}, "developmentOnly": True,
            "criteria": CRITERIA, "review": study["review"], "questionSha256": digest_, "frozenRevision": REV,
            "studySha256": digest(STUDY), "requireFrozenPlan": True, "lockedCohort": "development",
            "offPeakOnly": True, "flashStopCny": CAP, "concurrency": WORKERS, "pilot": study["pilot"]}


def check_inputs():
    data = check_design(True)
    plan = load_protocol(OUT/"protocol.json", "development")
    questions = INPUT["read_questions"](OUT/"questions.jsonl")
    receipt = read(OUT/"question-provenance.json")
    shards = receipt["shards"]
    need(plan == pilot_protocol(data, digest(OUT/"questions.jsonl")) and list(questions) == data["cohorts"]["pilot"]
         and len({v["query"].strip() for v in questions.values()}) == len(questions)
         and receipt["questionSha256"] == plan["questionSha256"]
         and len(shards) == len({s["path"] for s in shards}) == 6
         and sorted(q for s in shards for q in s["selectedQuestionIds"]) == sorted(questions)
         and all([r["field"] for r in s["ranges"]] == ["footer-length", "footer", "query_id", "query"] for s in shards),
         "Unexpected questions, provenance or budget")
    return plan, questions


def plan_run(node, create=False):
    plan, questions = check_inputs()
    cmd = [node, EVAL/"run-pairs.mjs", "--provider", "deepseek", "--protocol", OUT/"protocol.json",
           "--cohort", "development", "--questions", OUT/"questions.jsonl", "--concurrency", str(WORKERS),
           "--flash-stop-cny", str(CAP), "--plan"]
    if not create and (OUT/"runs/complete.json").is_file():
        # Later experiments change the runner. Re-scoring the closed pilot uses
        # only the original pre-sampling manifest and the exact Git sources.
        path = OUT/"plan.json"
        raw = subprocess.check_output(["git","show","ad539f39a5a7700941ecbeede82518d4e992d9e0:"+
                                       str(path.relative_to(ROOT))], cwd=ROOT)
    else:
        raw = subprocess.check_output(cmd, cwd=ROOT)
    manifest = json.loads(raw)
    check_schedule(manifest["schedule"], plan, "development")
    old = read(BENCH/"iteration-v15/plan.json")
    config = old["config"]
    for role in ("agent","checker"):
        config[role]["documentedVersion"] = VERSION
    need(all(manifest[k] == old[k] for k in ("config","systemPrompt","nodeVersion"))
         and manifest["sourceHashes"].keys() == old["sourceHashes"].keys(), "Different benchmark settings")
    for name, value in manifest["sourceHashes"].items():
        need(sha256(subprocess.check_output(["git", "show", REV+":"+name], cwd=ROOT)).hexdigest() == value, name)
    if create:
        save(OUT/"plan.json", raw.decode())
    need(raw == (OUT/"plan.json").read_bytes(), "Frozen runner differs")
    print(f"Verified {len(questions)} pairs, {len(manifest['sourceHashes'])} pinned sources and CNY {CAP} stop.")
    return plan, questions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["draw", "verify-draw", "input", "plan", "verify"])
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    if args.action == "draw":
        split = read(EVAL / "split.json")
        pool = {line.split()[0] for line in evidence_path(upstream(), split).read_text().splitlines() if line.strip()}
        if not STUDY.exists():
            need(history() == previous_ids(BENCH, split) & pool, "New historical IDs. Reconcile before drawing.")
        save(STUDY, design(partition(pool, history())))
    if args.action in ("draw","verify-draw"):
        print({k:len(v) for k,v in check_design(True)["cohorts"].items()})
    elif args.action == "input":
        data = check_design(True)
        need(not (OUT / "runs/manifest.json").exists(), "Sampling started")
        ids = data["cohorts"]["pilot"]
        pin = read(EVAL/"config.json")["upstream"]["datasetRevision"]
        rows, receipts = INPUT["load_new"](upstream(), pin, ids)
        need(set(rows) == set(ids), "Missing pilot rows")
        save(OUT/"questions.jsonl", json_lines(rows[q] for q in ids))
        h = digest(OUT/"questions.jsonl")
        save(OUT/"question-provenance.json", {"questionSha256": h, "shards": receipts})
        save(OUT/"protocol.json", pilot_protocol(data,h))
        check_inputs()
        print("Fetched question-only rows", len(ids))
    else:
        plan_run(args.node, args.action == "plan")


if __name__ == "__main__":
    main()
