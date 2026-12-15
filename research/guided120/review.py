"""Prepare two independent packets only for the newly completed arm."""
import argparse
from audit_run import (BASE, OLD, RUNS, BILL, SCORED, HISTORY, close, lock,
                       digest, git_match, json_lines, lines, need, path_for, read, save)
from grade import review_outputs


def review(collect=False):
    plan = lock()
    questions, bill = close()
    need(bill["complete"] and len(questions) == len(bill["rows"]) == 120, "Cannot grade partial data")
    git_match(HISTORY,OLD/"scored.json")
    previous = read(OLD/"scored.json")
    source = OLD/"references.jsonl"
    need(previous["closed"] and digest(source) == previous["review"]["hashes"]["references.jsonl"],
         "Reference source does not match the archived audit")
    records = lines(source)
    need([r["query_id"] for r in records] == plan["ids"] and all(
         r["query"] == questions[r["query_id"]]["query"] and r["answer"].strip() for r in records),
         "Reference order or identity mismatch")
    save(BASE/"references.jsonl",json_lines(records))
    refs = {r["query_id"]:r["answer"] for r in records}
    answers = {}
    for trial in plan["schedule"]:
        q = trial["queryId"]
        result = path_for(RUNS,trial)
        need(digest(result) == bill["rows"][q]["resultSha256"], "Changed response")
        if bill["rows"][q]["status"]=="completed":
            answers[q+"-G-1"] = read(result)["result"][0]["output"]
    receipt = review_outputs(BASE,questions,answers,refs,collect)
    if not collect:
        return
    votes, coverage = receipt
    need(coverage["outputs"] == coverage["unique"] == len(answers) and votes.keys() == answers.keys(),
         "Incomplete review")
    grades = {q:votes.get(q+"-G-1",False) for q in plan["ids"]}
    save(SCORED,{"closureSha256":digest(BILL),"referenceSourceSha256":digest(source),
                 "method":plan["review"],"review":coverage,"guided":grades})
    print("New G verdicts",len(grades),"correct",sum(grades.values()),"adjudications",coverage["adjudications"])


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare","collect"])
    review(parser.parse_args().command=="collect")
