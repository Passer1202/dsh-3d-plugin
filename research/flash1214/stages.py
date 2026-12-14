"""Stage inputs, validation gates and dry runs. This module never launches a paid job."""
import argparse
from decimal import Decimal as D
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from study import (CRITERIA, EVAL, OUT, ROOT, STUDY, check_design, check_schedule, digest, json_lines,
                   load_protocol, need, pilot_protocol, read, save)
from budget import PATH, POLICY, SCREEN_STOPS, id_hash, one_candidate, select_prefix
from statistics_paired import matched


def candidate_hash(manifest):
    """Bind the profile, implementation, model, retriever and system instructions."""
    payload = {k:manifest[k] for k in ("sourceHashes","config","systemPrompt","nodeVersion")}
    return sha256(json.dumps(payload,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()


def stage_ids(study, stage, size=None):
    groups = study["cohorts"]
    n1,n2 = study["tuning"]["blocks"]
    if stage == "confirmation":
        need(type(size) is int and size in study["confirmation"]["allowedSizes"], "Unregistered test size")
        return groups["testReserve"][:size]
    need(stage in SCREEN_STOPS and size is None, "Unexpected stage or size")
    return {"transfer1":groups["tuning"][:n1],"transfer2":groups["tuning"][n1:n1+n2],
            "validation":groups["validation"]}[stage]


def screen(study, stage, official, candidates):
    """One prespecified pair of transfer alternatives at most. Never select on test results."""
    need(stage in SCREEN_STOPS, "Screening is prohibited on confirmation")
    ids = stage_ids(study,stage)
    limit = 1 if stage=="validation" else study["tuning"]["maxCandidatesPerBlock"]
    need(1<=len(candidates)<=limit and all(list(rows)==ids for rows in [official,*candidates.values()]),
         "Candidate count or cohort coverage")
    def measure(rows):
        for r in rows.values():
            need(r["status"] in ("completed","budget_exhausted") and type(r["correct"]) is bool and
                 (not r["correct"] or r["status"]=="completed") and
                 type(r["cny"]) in (float,int) and 0<r["cny"]<100, "Unresolved screening row")
        return sum(r["correct"] for r in rows.values()), sum(D(str(r["cny"])) for r in rows.values())
    hits,cost = measure(official)
    order = []
    for name,values in candidates.items():
        correct,amount = measure(values)
        if correct>=hits and amount<=cost*D(".75"):
            order.append((-correct,amount,name))
    return min(order)[2] if order else None


def lock_test(study, pilot, budget, stages):
    """Consume three closed, cost-reconciled batches. Never read test predictions."""
    need(list(stages)==list(SCREEN_STOPS), "Missing pre-test stage")
    total, forecasts = D(0), []
    frozen = None
    for stage,batch in stages.items():
        spending = D(str(batch["spentCny"]))
        need(batch["closed"] is True and 0<spending<=SCREEN_STOPS[stage], "Unresolved stage cost")
        total += spending
        arms = batch["candidates"]
        official = batch["official"]
        name = screen(study,stage,official,arms)
        official_cny = sum(D(str(r["cny"])) for r in official.values())
        candidate_cny = {k:sum(D(str(r["cny"])) for r in v.values()) for k,v in arms.items()}
        # Exactly one candidate is paid per block. Prefix analyses stay
        # exploratory and do not enter the deployment decision.
        need(len(arms)==1 and spending==official_cny+sum(candidate_cny.values()), "Incomplete phase spending")
        if stage=="transfer1":
            continue
        need(name is not None, "Deployment did not pass. Leave test inputs closed.")
        signature = batch["candidateSha256"][name]
        need(re.fullmatch("[0-9a-f]{64}",signature) and
             (frozen is None or frozen==(name,signature)),"Changed candidate at validation")
        frozen = (name,signature)
        forecasts.append(official_cny+candidate_cny[name])
    decision = select_prefix(study,pilot,budget,total,*forecasts)
    need(decision["pairs"]>0, "Insufficient budget for 80 complete pairs")
    return {**decision,"profile":frozen[0],"candidateSha256":frozen[1],"priorCny":float(total),
            "fundingCny":float(budget),"budgetSha256":digest(PATH)}


def acceptance(study, lock, rows):
    """Call once on the complete, adjudicated, retry-inclusive confirmation table."""
    ids = stage_ids(study,"confirmation",lock["pairs"])
    need(list(rows)==ids and id_hash(ids)==lock["idListSha256"] and lock["budgetSha256"]==digest(PATH)
         and len(rows)>0, "Holdout drift or incomplete coverage")
    for row in rows.values():
        for arm in ("official","candidate"):
            entry = row[arm]
            need(entry["status"] in ("completed","budget_exhausted") and
                 (entry["status"]=="completed" or entry["correct"] is False) and
                 type(entry["requests"]) is int and 1<=entry["requests"]<=100 and
                 type(entry["cny"]) in (float,int) and 0<entry["cny"]<100,"Unresolved trial")
    m = matched(rows,"candidate")
    sig = m["twoSidedMcNemarP"]<=CRITERIA["twoSidedAccuracyAlpha"]
    cost = m["costCriterion"]
    return {**m,"ideal":cost and sig and m["gain"]>0, "practicalFloor":cost and m["gain"]>=0,
            "minusFivePointSensitivity":m["accuracyOneSided95Lower"]>-.05,
            "historicalJointCriterion":sig and m["gain"]>=CRITERIA["minimumAccuracyGain"]
            and m["relativeSaving"]+1e-12>=CRITERIA["minimumRelativeCostSaving"] and m["meanCnyDifference95"][1]<0}


def make_protocol(study, stage, *, profile, source, questions_sha, lock=None, preview=False):
    final = stage=="confirmation"
    ids = stage_ids(study,stage,lock["pairs"] if final else None)
    cohort = "confirmation" if final else "development"
    if final:
        need(lock["idListSha256"]==id_hash(ids) and lock["profile"]==profile
             and lock["budgetSha256"]==digest(PATH), "Holdout prefix or candidate mismatch")
        need(preview or (lock.get("candidateSha256") and set(lock.get("priorEvidenceSha256",{}))==set(SCREEN_STOPS)),
             "Missing validation identity")
    plan = pilot_protocol(study,questions_sha)
    plan.pop("pilot")
    cohorts = {"development":study["cohorts"]["validation"],"confirmation":ids} if final else {"development":ids}
    all_ids = set(study["excludedQuestionIds"]).union(*study["cohorts"].values())
    allowed = set().union(*cohorts.values())
    fps = read(OUT/"closure.json")["fingerprints"]
    need(len(fps)==1 and "not-reported" not in fps,"Ambiguous pilot release")
    cap = lock["remainingCny"] if final else float(SCREEN_STOPS[stage])
    need(0<cap<=50 and re.fullmatch("[a-f0-9]{40}",source) and re.fullmatch("[a-f0-9]{64}",questions_sha),
         "Missing source, spend limit or input digest")
    return {**plan,"studyPhase":stage,"profile":profile,"lockedCohort":cohort,"cohorts":cohorts,
            "excludedQuestionIds":sorted(all_ids-allowed),"developmentOnly":not final,
            "frozenRevision":source,"journalFingerprint":next(iter(fps)),"flashStopCny":cap,
            "phaseBudgetSha256":digest(PATH),"deploymentSha256":digest(POLICY),"previewOnly":preview,"selection":lock,
            "acceptance":study["confirmation"]}


def dry_run(node, budget):
    """Exercise the real CLI's --plan branch on dummy input with an empty environment."""
    node = shutil.which(node)
    need(node is not None, "Specify the project Node.js executable with --node")
    study,pilot = check_design(), read(OUT/"analysis.json")
    s = one_candidate(study,pilot,budget)["full"]
    rev = subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
    for stage in [*SCREEN_STOPS,"confirmation"]:
        final = stage=="confirmation"
        if final and not s["pairs"]:
            print("No affordable confirmation in the full-cost scenario")
            break
        ids = stage_ids(study,stage,s["pairs"] if final else None)
        lock = {"pairs":len(ids),"profile":"balanced","idListSha256":id_hash(ids),"budgetSha256":digest(PATH),
                "remainingCny":round(float(budget)-s["allFutureCny"]+s["testCny"],4)} if final else None
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            path=folder/"questions.jsonl"
            save(path,json_lines({"query_id":q,"query":"Synthetic input "+q} for q in ids))
            plan = make_protocol(study,stage,profile="balanced",source=rev,questions_sha=digest(path),
                                 lock=lock,preview=True)
            p=folder/"protocol.json"
            save(p,plan)
            cohort = plan["lockedCohort"]
            load_protocol(p,cohort)
            cmd = [node,EVAL/"run-pairs.mjs","--plan","--provider","deepseek","--protocol",p,
                   "--questions",path,"--cohort",cohort,"--flash-stop-cny",str(plan["flashStopCny"]),
                   "--concurrency",str(plan["concurrency"])]
            output = json.loads(subprocess.check_output(cmd,cwd=ROOT,env={}))
            check_schedule(output["schedule"],plan,cohort)
            need(output["questionSha256"]==digest(path) and output["confirmationProtocolSha256"]==digest(p)
                 and output["flashStopCny"]==plan["flashStopCny"],"Runner drift")
            print(stage,len(ids),"pairs",len(output["schedule"]),"trials, preview only, no model calls")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node",default="node")
    parser.add_argument("--cny",type=D,default=D(40))
    args=parser.parse_args()
    dry_run(args.node,args.cny)
