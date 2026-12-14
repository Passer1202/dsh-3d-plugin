"""Bind one paid A/C pair per question to the actual ledger and independent reviews."""
import argparse
from decimal import Decimal as D
from math import fsum

from study import INPUT, OUT, check_design, digest, need, read, save
from accounting import reconcile
from audit import path_for
from budget import SCREEN_STOPS
from grade import references, review_outputs
from stages import acceptance, candidate_hash, lock_test, make_protocol

ROOT = OUT/"stages"
PHASES = (*SCREEN_STOPS,"confirmation")


def batch_from_receipts(manifest, receipt, records, votes, review):
    """Build selection inputs. All costs, including failures, come from the same ledger."""
    schedule = manifest["schedule"]
    ids = {t["id"] for t in schedule}
    need(receipt["complete"] and len(ids)==len(schedule) and ids==records.keys()==receipt["trials"].keys()
         and votes.keys()=={tid for tid,r in records.items() if r["status"]=="completed"}
         and len(votes)==review["outputs"], "Incomplete grades or ledger")
    a,c = {},{}
    for t in schedule:
        tid,q = t["id"],t["queryId"]
        rec = records[tid]
        need(rec["trial_id"]==tid and rec["condition"]==t["condition"] and rec["query_id"]==q
             and rec["status"] in {"completed","budget_exhausted"} and type(votes.get(tid,False)) is bool,
             "Invalid grade assignment")
        charges = receipt["trials"][tid]
        target = a if t["condition"]=="A" else c
        target[q] = {"correct":votes.get(tid,False),"status":rec["status"],"requests":rec["steps"],
                     "elapsedMs":rec["elapsed_ms"],"tools":rec["tool_call_counts"],**charges}
    need(list(a)==list(c)==manifest["split"]["dev"] and
         round(fsum(r["cny"] for r in [*a.values(),*c.values()]),8)==receipt["cny"], "Unreconciled total")
    name = manifest["config"]["detector"]["flashProfile"]
    return {"closed":True,"spentCny":receipt["cny"],"official":a,"candidates":{name:c},
            "candidateSha256":{name:candidate_hash(manifest)},"review":review}


def stage_evidence(stage,collect,*,root=ROOT):
    need(stage in PHASES, "Unexpected phase")
    folder = root/stage
    study = check_design()
    protocol = read(folder/"protocol.json")
    lock = read(root/"test-lock.json") if stage=="confirmation" else None
    expected = make_protocol(study,stage,profile=protocol["profile"],source=protocol["frozenRevision"],
                             questions_sha=digest(folder/"questions.jsonl"),lock=lock)
    need(protocol==expected and not protocol["previewOnly"], "Unexpected deployment protocol")
    questions = INPUT["read_questions"](folder/"questions.jsonl")
    receipt = reconcile(folder,questions)
    manifest = read(folder/"plan.json")
    records = {t["id"]:read(path_for(folder/"runs",t)) for t in manifest["schedule"]}
    outputs = {tid:rec["result"][0]["output"] for tid,rec in records.items() if rec["status"]=="completed"}
    if collect:
        need((folder/"references.jsonl").exists() and (folder/"blind/reference-receipt.json").exists()
             and (folder/"reviews/review-1/votes.jsonl").exists()
             and (folder/"reviews/review-2/votes.jsonl").exists(), "Missing completed reviews")
    # The only permitted reference lookup is after successful closure.
    labels = references(questions,protocol["datasetRevision"],folder)
    result = review_outputs(folder,questions,outputs,labels,collect)
    if not collect:
        return
    votes,review = result
    batch = batch_from_receipts(manifest,receipt,records,votes,review)
    batch["evidenceSha256"] = {f:digest(folder/f) for f in ("protocol.json","plan.json","closure.json")}
    if lock:
        need(lock["priorEvidenceSha256"]=={s:digest(root/s/"scored.json") for s in SCREEN_STOPS},
             "Changed validation evidence")
        candidate = batch["candidates"][lock["profile"]]
        rows = {q:{"official":a,"candidate":candidate[q]} for q,a in batch["official"].items()}
        batch["confirmation"] = acceptance(study,lock,rows)
    save(folder/"scored.json",batch)
    return batch


def lock_from_evidence(budget,*,root=ROOT):
    """Has no test results parameter. Requires original paired receipts and both sets of votes."""
    need(not (root/"confirmation/questions.jsonl").exists() and not (root/"confirmation/runs").exists(),
         "Test input already opened")
    stages = {s:stage_evidence(s,True,root=root) for s in SCREEN_STOPS}
    decision = lock_test(check_design(),read(OUT/"analysis.json"),budget,stages)
    decision["priorEvidenceSha256"] = {s:digest(root/s/"scored.json") for s in SCREEN_STOPS}
    save(root/"test-lock.json",decision)
    return decision


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    for action in ("prepare","collect"):
        sub.add_parser(action).add_argument("phase",choices=PHASES)
    sub.add_parser("lock").add_argument("--funded-cny",required=True,type=D)
    args=parser.parse_args()
    if args.command=="lock":
        print("Locked",lock_from_evidence(args.funded_cny)["pairs"],"complete pairs")
    else:
        data=stage_evidence(args.phase,args.command=="collect")
        if data:
            print("Reconciled",len(data["official"]),"pairs at",data["spentCny"],"CNY")
