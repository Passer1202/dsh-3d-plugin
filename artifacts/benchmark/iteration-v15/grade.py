"""Validate the frozen run, issue two isolated blind packets and assess all 12 pairs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import runpy
from statistics import fmean

from freeze import BENCH, HERE, INPUT, LIMIT_CNY, N, check_inputs, generate, require, save
from confirmation import assess, check_schedule, verify_completed_run

V13 = runpy.run_path(str(BENCH / 'iteration-v13/score.py'))
flash = V13["candidate"](HERE)
blind = flash.blind
read = flash.read
RUNS = HERE / "runs"
COHORT = "confirmation"


def audit(node):
    generate(node,True)
    plan, questions, upstream = check_inputs()
    manifest, observed = verify_completed_run(RUNS,HERE / "protocol.json",plan,COHORT)
    require(read(HERE / "plan.json") == {k:v for k,v in manifest.items() if k != "startedAt"}
            and len(observed) == 2*N and not {"firstPass","retainedSplit","baseline"}.intersection(plan),
            "Unexpected batch configuration or reuse")
    billing = flash.check_attempts(manifest, questions)
    billing.update(V13["check_budget"](flash.lines(RUNS/"requests.jsonl"),LIMIT_CNY))
    require(not billing["allAttempts"]["missingUsage"] and billing["incrementalWeekendCny"] ==
            billing["http"]["totalCny"] == billing["allAttempts"]["observedWeekendCny"],
            "Incomplete or mismatched usage")
    ids = set()
    for t in manifest["schedule"]:
        record = read(flash.V10["result_path"](RUNS,t))
        require(record["steps"] == len(record["usage"]) and record["steps"] <= plan["maxSteps"],
                "Decision budget mismatch")
        for e in record["usage"]:
            require(e["role"] == "agent" and e["model"] == plan["model"] and e.get("responseId")
                    and e["responseId"] not in ids, "Unexpected provider or reused response")
            ids.add(e["responseId"])
    require(len(ids) == billing["published"]["agentRequests"], "Unaccounted model response")
    print("Verified",len(observed),"trials,",len(ids),"unique published requests,",billing["trialRetries"],
          "trial retries,",billing["incrementalWeekendCny"],"CNY.")
    return plan, questions, upstream, manifest, billing


def fetch_references(plan,questions,upstream):
    # This function is called only after a complete, immutable, cost-reconciled batch.
    path = HERE/"references.jsonl"
    if not path.exists():
        git = ["git","-C",str(BENCH/"provenance/dataset-git")]
        decrypt = runpy.run_path(str(upstream/"scripts_build_index/decrypt_dataset.py"))
        provenance = read(HERE/"question-provenance.json")
        shards = [s for s in provenance["shards"] if s["selectedQuestionIds"]]

        def load(shard):
            rows, receipt = INPUT["load_shard"](Path(shard["path"]).name,git,plan["datasetRevision"],
                set(questions),decrypt,columns=["query_id","query","answer"])
            require(all(shard[k]==receipt[k] for k in ("path","bytes","lfsSha256","selectedQuestionIds")),
                    "Scoring source does not match the frozen prompts")
            return rows

        records = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            for rows in pool.map(load,shards):
                for row in rows:
                    qid = row["query_id"]
                    require(row.keys()=={"query_id","query","answer"} and qid not in records
                            and row["query"]==questions[qid]["query"] and isinstance(row["answer"],str)
                            and row["answer"].strip(), "Unexpected scoring row")
                    records[qid] = row
        require(set(records) == set(questions),"Incomplete reference coverage")
        blind.write_private(path,blind.json_lines(records[q] for q in questions))
    refs = blind.read_answers(path,set(questions))
    require(set(refs)==set(questions) and all(r["query"]==questions[q]["query"] for q,r in refs.items()),
            "Mismatched question in private reference material")
    return refs


def summarize(plan, manifest, billing, answers, votes, node):
    # The earlier metric reader validates a single repetition using its 'development' key.
    # Limit that adapter to the exact confirmation IDs. Check against the full protocol independently.
    ids = plan["cohorts"][COHORT]
    rows = flash.metrics(node, {"cohorts":{"development":ids}},manifest,answers,votes)
    check_schedule(list(rows.values()),plan,COHORT)
    compared = assess(list(rows.values()),plan,COHORT)
    require(not compared["accuracy"]["unresolvedQuestionIds"] and not compared["cost"]["missingCostQuestionIds"],
            "Incomplete paired comparison")
    by_side, questions = {}, {i:{} for i in ids}
    fields = ("correct","steps","stepsToCorrectAnswer","status","estimatedUsd","estimatedWeekendCny","search","read")
    for side, name in (("A","official"),("C","candidate")):
        group = [rows[f"{i}-{side}-1"] for i in ids]
        usage = flash.spend([u for r in group for u in r["observedUsage"]])
        by_side[name] = {**flash.V12["totals"](group), "accuracy":fmean(r["correct"] for r in group),
            "meanWeekendCny":fmean(r["estimatedWeekendCny"] for r in group), "usage":usage,
            "search":sum(r["search"] for r in group),"read":sum(r["read"] for r in group)}
        for qid,r in zip(ids,group):
            questions[qid][name] = {k:r[k] for k in fields}
    require(flash.spend([u for r in rows.values() for u in r["observedUsage"]]) == billing["published"],
            "Metrics differ from the provider ledger")
    pairs = [(q["official"]["estimatedWeekendCny"],q["candidate"]["estimatedWeekendCny"]) for q in questions.values()]
    compared["cost"]["relativeSavingInterval95"] = V13["saving_interval"](pairs,plan["criteria"])
    passed = (by_side["candidate"]["correct"] - by_side["official"]["correct"] >= plan["screen"]["minimumCorrectDelta"]
              and compared["cost"]["relativeSaving"] >= plan["screen"]["minimumRelativeSaving"])
    files = ["selection.json","protocol.json","plan.json","questions.jsonl","question-provenance.json",
             "runs/manifest.json","runs/complete.json","runs/requests.jsonl","blind/shard-01.jsonl",
             "judgments.jsonl","metrics.json"]
    for review in ("review-1","review-2","adjudicated"):
        if (flash.REVIEWS/review).is_dir():
            files.extend(f"reviews/{review}/{part}.jsonl" for part in ("input","votes"))
    analysis = {"frozenRevision":plan["frozenRevision"],"profile":plan["profile"],"model":plan["model"],
                "questionSha256":plan["questionSha256"],"reviewProtocol":plan["review"],"blindAnswers":len(votes),
                "adjudications":sum(row["adjudicated"] for row in votes.values()),"screen":plan["screen"],
                "screenPassed":passed,"weekendCnyPerMillion":flash.WEEKEND,"billing":billing,
                "results":by_side,"questions":questions,"candidateVsOfficial":compared,
                "hashes":{name:sha256((HERE/name).read_bytes()).hexdigest() for name in files}}
    save("analysis.json",analysis)
    print(json.dumps({"screenPassed":passed,"adjudications":analysis["adjudications"],
                      "results":by_side,"comparison":compared},indent=2))
    runpy.run_path(str(BENCH/"iteration-v13/diagnose.py"))["diagnose"](HERE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["audit","prepare","assess"])
    parser.add_argument("--node",default="node")
    args = parser.parse_args()
    plan, questions, upstream, manifest, billing = audit(args.node)
    if args.action == "audit":
        return
    refs = fetch_references(plan,questions,upstream)
    answers = {t["id"]:answer for t in manifest["schedule"] if (answer:=blind.final_answer(RUNS,t))}
    rounds = flash.review_packet(answers,refs,args.action=="assess")
    if args.action == "assess":
        votes = flash.reveal(answers,refs,rounds)
        summarize(plan,manifest,billing,answers,votes,args.node)


if __name__ == "__main__":
    main()
