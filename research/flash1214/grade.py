"""Prepare two isolated reviews only after the paid batch and native replay close."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import runpy
import secrets

from study import BENCH, OUT, INPUT, digest, json_lines, need, read, save, upstream
from audit import RUNS, close, lines, path_for, trace_for
from independent_reviews import prepare_reviews


def references(questions, pin, directory=OUT):
    private = directory/"references.jsonl"
    if not private.exists():
        git = ["git","-C",str(BENCH / "provenance/dataset-git")]
        decoder = runpy.run_path(str(upstream()/"scripts_build_index/decrypt_dataset.py"))
        shards = read(directory/"question-provenance.json")["shards"]
        def load(shard):
            rows, receipt = INPUT["load_shard"](Path(shard["path"]).name, git, pin, set(questions), decoder,
                                                columns=["query_id","query","answer"])
            need(all(shard[k]==receipt[k] for k in ("path","bytes","lfsSha256","selectedQuestionIds")),
                 "Scoring sources changed")
            return rows
        records = {}
        with ThreadPoolExecutor(max_workers=3) as workers:
            for rows in workers.map(load, [s for s in shards if s["selectedQuestionIds"]]):
                for row in rows:
                    q = row["query_id"]
                    need(q not in records and row.keys()=={"query_id","query","answer"} and
                         row["query"]==questions[q]["query"] and row["answer"].strip(), "Invalid reference")
                    records[q] = row
        need(records.keys()==questions.keys(), "Incomplete labels")
        save(private,json_lines(records[q] for q in questions))
    # Bind a re-opened cache to the scoring snapshot. The private receipt also
    # binds the dataset and question revisions before the first blind review.
    if (directory/"analysis.json").exists():
        need(digest(private)==read(directory/"analysis.json")["review"]["hashes"][private.name],
             "Reference cache differs from published receipt")
    save(directory/"blind/reference-receipt.json", {"dataset":pin, "questionSha256":digest(directory/"questions.jsonl"),
                                             "referenceSha256":digest(private)})
    rows = lines(private)
    need([r["query_id"] for r in rows]==list(questions) and all(r["query"]==questions[r["query_id"]]["query"]
         and r["answer"].strip() for r in rows), "Changed question in scoring material")
    return {r["query_id"]:r["answer"] for r in rows}


def verified_outputs(trials):
    replay = read(OUT/"replay.json")
    need(replay["paidRequests"]==0 and replay["results"].keys()==trials.keys(), "Incomplete replay")
    outputs = {}
    for tid,t in trials.items():
        q = t["queryId"]
        rec = read(path_for(RUNS,t))
        check = replay["results"][tid]
        n = rec["steps"]
        need(check["full"]=={"matched":n,"firstMismatch":None}, "Changed paid request")
        if rec["status"]=="completed":
            outputs[tid]=rec["result"][0]["output"]
        if t["condition"]!="C":
            continue
        start = next((e for e in lines(trace_for(RUNS,t)) if e["type"]=="recovery_start"),None)
        k = start["previousSteps"] if start else n
        need(check["ablation"]=={"matched":k,"firstMismatch":None}, "Unverified initial output")
        if start or rec["status"]=="completed":
            messages = [e["data"]["message"]["content"] for e in rec["session_log"] if e["type"]=="assistant/message"]
            fields = messages[k-1]
            answer = "".join(b["text"] for b in fields if b["type"]=="text")
            need(not any(b["type"]=="tool-call" for b in fields) and answer.strip()
                 and (start or answer==outputs[tid]), "Missing initial answer")
            outputs[f"{q}-P-1"] = answer
    return outputs


def review(node,collect=False):
    audit,trials,questions = close(node)
    need(audit["complete"] and not audit["unresolved"], "Never release incomplete pairs")
    outputs = verified_outputs(trials)
    refs = references(questions, read(OUT/"protocol.json")["datasetRevision"])
    return review_outputs(OUT,questions,outputs,refs,collect)


def review_outputs(directory, questions, outputs, refs, collect):
    blind = directory/"blind"
    # Repeated byte-identical answers to the same question get exactly one verdict.
    unique = {}
    for tid,answer in outputs.items():
        unique.setdefault((tid.split("-")[0],answer),[]).append(tid)
    blind.mkdir(mode=0o700,exist_ok=True)
    mapping = blind/"private-map.json"
    if not mapping.exists():
        groups = list(unique.values())
        secrets.SystemRandom().shuffle(groups)
        save(mapping,{secrets.token_hex(16):tids for tids in groups})
    mapping = read(mapping)
    need(len(mapping)==len(unique) and sorted(mapping.values())==sorted(unique.values()), "Altered review mapping")
    def display(key,tids):
        q=tids[0].split("-")[0]
        return {"id":key,"question":questions[q]["query"],"reference_answer":refs[q],"model_answer":outputs[tids[0]]}
    shard = blind/"shard-01.jsonl"
    save(shard,json_lines(display(*item) for item in mapping.items()))
    votes = prepare_reviews(directory/"reviews",shard,collect_votes=collect)
    print("Checked",len(outputs),"answers,",len(mapping),"unique anonymous responses per reviewer.")
    if not collect:
        return
    disagreements = {key for key in mapping if votes["review-1"][key] != votes["review-2"][key]}
    need(votes.get("adjudicated",{}).keys()==disagreements,"Unresolved disagreement")
    verdicts = {tid: votes.get("adjudicated",{}).get(key, votes["review-1"][key])
                for key,tids in mapping.items() for tid in tids}
    need(verdicts.keys()==outputs.keys(),"Missing verdicts")
    save(directory/"judgments.json",verdicts)
    files = [shard, directory/"references.jsonl", directory/"judgments.json"]
    for name in votes:
        files.extend(directory/"reviews"/name/(file+".jsonl") for file in ("input","votes"))
    return verdicts, {"outputs":len(outputs),"unique":len(mapping),"adjudications":len(disagreements),
                      "hashes":{str(f.relative_to(directory)):digest(f) for f in files}}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node",default="node")
    args=parser.parse_args()
    review(args.node)
