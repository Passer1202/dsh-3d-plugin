"""Register and execute the analysis (never the paid runner) of the independent replication."""
from argparse import ArgumentParser
from decimal import Decimal as D
from hashlib import sha256
import json
from math import fsum
import subprocess

from study import BENCH,EVAL,INPUT,OUT,ROOT,STUDY,check_design,check_schedule,digest,evidence_path,json_lines
from study import need,pilot_protocol,read,save,scoped_evidence,upstream
from audit import lines,path_for,trace_for
from stages import candidate_hash
from budget import id_hash
from evidence import batch_from_receipts
from accounting import reconcile
from grade import references,review_outputs
from diagnostics import ARMS,describe,trace_detail,include_retry_tokens
from statistics_paired import matched
from stop_transfer import PARTIAL,verify as verify_stop

BASE=BENCH/"iteration-v17"
FROZEN=BASE/"study.json"
BATCHES=BASE/"stages"
DEV=("dev1","dev2","dev3","dev4")
PHASES=DEV+("validation","confirmation")
LIMITS={"fundedCny":50,"priorReserveCny":5.25,"inFlightBufferCny":.75,"availableCny":44,
        "devBlockLimit":5.25,"devLimit":11.5,"validationLimit":6,"beforeTestLimit":16}


def git(*args):
    return subprocess.check_output(["git",*args],cwd=ROOT)


def committed(path):
    need(git("show","HEAD:"+str(path.relative_to(ROOT)))==path.read_bytes(),"Commit "+path.name+" first")


def design(use_pool=False):
    parent=check_design(use_pool)
    verify_stop()
    old=parent["cohorts"]
    # Order fixed before any Flash responses. Archive traces and qrels from the
    # retrieval study make these development IDs ineligible for validation/test.
    groups={name:old["retrieval"][i*16:(i+1)*16] for i,name in enumerate(DEV)}
    groups["validation"]=old["validation"]+old["testReserve"][-8:]
    groups["confirmation"]=old["testReserve"][:120]
    flat=sum(groups.values(),[])
    need(len(set(flat))==len(flat)==204 and set(flat).isdisjoint(old["pilot"]+old["tuning"]),"Overlap")
    need(set(groups["confirmation"]+groups["validation"]).isdisjoint(old["retrieval"]),"Previously studied")
    reserve=read(OUT/"stages/transfer1/closure.json")["cny"]+read(PARTIAL)["withMaximumContextReserveCny"]
    need(reserve<LIMITS["priorReserveCny"] and
         sum(LIMITS[k] for k in ("priorReserveCny","inFlightBufferCny","availableCny"))==50,"Funding")
    fp=read(OUT/"closure.json")["fingerprints"]
    need(len(fp)==1,"Release ambiguity")
    return {"series":"replication-v1","registeredBeijing":"2026-12-14","parentSha256":digest(STUDY),
        "parentStoppedSha256":digest(PARTIAL),"priorWorstCny":round(reserve,8),"budget":LIMITS,
        "cohorts":groups,"sourceOrder":"Original seeded order. Development = retrieval archive blocks 1–4, 16 each. "
        "Validation = 12 unused validation IDs then last 8 untouched reserve IDs. Test = first 120 untouched IDs.",
        "legacy":"Discard the incomplete transfer as performance evidence. Never score it or mix any of its answers or fees into the new comparisons.",
        "firstCandidate":"selective","eligibility":"Per development block one candidate, frozen before collection. First passing candidate advances. "
        "Use a new profile after a failed block. Stop after 4 blocks or if next cap < CNY 3. No confirmatory inference from development.",
        "gate":"At least as many correct as the official reminder AND upper bound of candidate spend <= 75% of lower bound of official spend. "
        "Apply once again on 20 validation questions, same source hash. If not qualified, leave all test inputs closed.",
        "test":"One fixed 120-pair evaluation, no outcome-based stopping, replacement or tuning. Publish a negative result too.",
        "infrastructure":"Same question and configuration per pair, one completed response per arm. Original reminder, 100 decisions, 900 s. "
        "Use 3 concurrent paired workers in off-peak time. Retain all earlier charges. A missing valid receipt, changed fingerprint, "
        "exceeded budget or partial pair stops qualification. A predeclared transient transport outage permits one byte-identical resend "
        "without resampling prior decisions. Record its first fee as unknown from 0 to (identical prompt tokens + 4 * 4096)/1e6 yuan. "
        "Publish both extremes. Never use a nominal zero to qualify. Reject a second gap for the same decision.",
        "conservativeCost":"Include all priced attempts and compare maximum possible C with minimum A. Compute paired intervals at both endpoints. "
        "A bounded conclusion requires the same cost decision over the full range. If any unbounded fees remain, no conclusion.",
        "plannedAnalysis":{**parent["confirmation"],"allowedSizes":[120],
            "missing":"Exhaustion counts wrong. Incomplete pairs or unbounded charges block qualification. "
            "The sole bounded exception is the predeclared identical resend. Include failed retries, disclose intervals.",
            "inFlight":"Before a test dispatch, reserve the 1M-context off-peak maximum for all active sends. "
            "Stop if this would exceed the test threshold plus the 0.75 yuan global buffer."},
        "review":parent["review"],"fingerprint":next(iter(fp)),
        "model":parent["documentedVersion"],"pairOrder":"AC CA alternating","testIdListSha256":id_hash(groups["confirmation"])}


def next_spec(previous):
    """History contains complete (and only complete) prior blocks."""
    names=list(previous)
    dev=names[:-1] if names and names[-1]=="validation" else names
    need(dev==list(DEV[:len(dev)]) and len(dev)<=4,"Noncontiguous development")
    need(all(x["closed"] and 0<x["spendUpperCny"]<=6 and type(x["qualified"]) is bool for x in previous.values()),
         "Incomplete screening")
    paid=sum((D(str(v["spendUpperCny"])) for v in previous.values()),D(0))
    need(not any(previous[k]["qualified"] for k in dev[:-1]),"Continued after qualification")
    if names!=dev:
        need(dev and previous[dev[-1]]["qualified"] and previous["validation"]["qualified"] and
             previous[dev[-1]]["candidateSha256"]==previous["validation"]["candidateSha256"],"Validation failed")
        return "confirmation",float(D(44)-paid),previous["validation"]["candidateSha256"]
    if dev and previous[dev[-1]]["qualified"]:
        cap=min(D(6),D(16)-paid)
        need(cap>=4,"Insufficient validation credit")
        return "validation",float(cap),previous[dev[-1]]["candidateSha256"]
    cap=min(D("5.25"),D("11.5")-paid)
    need(len(dev)<4 and cap>=3,"Development stopped without qualification")
    return DEV[len(dev)],float(cap),None


def protocol_for(study,previous,stage,profile,source,qhash):
    expected,cap,identity=next_spec(previous)
    need(stage==expected,"Not the eligible next stage")
    if identity:
        need(list(identity)==[profile],"Candidate changed after qualification")
    else:
        need((stage!="dev1" or profile==study["firstCandidate"]) and
             all(profile not in p["candidates"] for p in previous.values()),"Repeated or incorrect candidate")
    parent=check_design()
    plan=pilot_protocol(parent,qhash)
    plan.pop("pilot")
    final=stage=="confirmation"
    ids=study["cohorts"][stage]
    group="confirmation" if final else "development"
    blocks={"development":study["cohorts"]["validation"],"confirmation":ids} if final else {"development":ids}
    pool=set(parent["excludedQuestionIds"]).union(*parent["cohorts"].values())
    history={k:digest(BATCHES/k/"scored.json") for k in previous}
    lock=None
    if final:
        lock={"candidateSha256":identity[profile],"pairs":len(ids),"remainingCny":cap,
              "profile":profile,"idListSha256":id_hash(ids),"priorEvidenceSha256":history}
    return {**plan,"series":study["series"],"studyPhase":stage,"lockedCohort":group,"cohorts":blocks,
            "profile":profile,"frozenRevision":source,"excludedQuestionIds":sorted(pool-set().union(*blocks.values())),
            "developmentOnly":not final,"studySha256":digest(FROZEN),"flashStopCny":cap,
            "journalFingerprint":study["fingerprint"],"previousEvidence":history,"selection":lock,
            "acceptance":study["plannedAnalysis"],"previewOnly":False}


def history(stage,with_git=False):
    previous={}
    for key in PHASES:
        if key==stage:
            break
        path=BATCHES/key
        if not (path/"scored.json").exists():
            need(not path.exists() and not (BATCHES/(key+".claim")).exists(),"Unfinished earlier phase")
            continue
        current=read(path/"scored.json")
        need(current["closed"] and all(digest(path/k)==h for k,h in current["evidenceSha256"].items()),"Unbound history")
        if with_git:
            for f in ("scored.json","diagnostics.json","closure.json","plan.json","protocol.json"):
                committed(path/f)
        previous[key]=current
    return previous


def freeze(stage,profile,node):
    study=design(True)
    need(study==read(FROZEN),"Study drift")
    committed(FROZEN)
    previous=history(stage,True)
    expected,cap,identity=next_spec(previous)
    folder=BATCHES/stage
    need(expected==stage and not (folder/"runs").exists() and not (BATCHES/(stage+".claim")).exists(),
         "No opening a blocked or started stage")
    need(not git("status","--porcelain","--","src","evaluation","package-lock.json","research/flash1214"),"Uncommitted code")
    rev=git("rev-parse","HEAD").decode().strip()
    path=folder/"protocol.json"
    if path.exists():
        rev=read(path)["frozenRevision"]
    preview=protocol_for(study,previous,stage,profile,rev,"0"*64)
    if identity:
        last=read(BATCHES/list(previous)[-1]/"plan.json")
        need(all(digest(ROOT/k)==h for k,h in last["sourceHashes"].items()) and
             identity[profile]==candidate_hash(last),"Candidate must remain frozen before opening new inputs")
    ids=study["cohorts"][stage]
    inputs=folder/"questions.jsonl"
    receipt=folder/"question-provenance.json"
    if not receipt.exists():
        if stage in DEV:
            cached=OUT/"retrieval-dev"
            source=read(cached/"provenance.json")
            need(digest(cached/"questions.jsonl")==source["questionSha256"],"Changed offline inputs")
            rows=INPUT["read_questions"](cached/"questions.jsonl")
            shards=source["shards"]
            for s in shards:
                s["selectedQuestionIds"]=[q for q in s["selectedQuestionIds"] if q in ids]
        else:
            rows,shards=INPUT["load_new"](upstream(),preview["datasetRevision"],ids)
            need(rows.keys()==set(ids),"Question coverage")
        save(inputs,json_lines(rows[q] for q in ids))
        save(receipt,{"questionSha256":digest(inputs),"shards":shards})
    data=INPUT["read_questions"](inputs)
    need(list(data)==ids and len({v["query"].strip() for v in data.values()})==len(ids)
         and digest(inputs)==read(receipt)["questionSha256"],"Input drift")
    p=protocol_for(study,previous,stage,profile,rev,digest(inputs))
    save(path,p)
    group=p["lockedCohort"]
    cmd=[node,EVAL/"run-pairs.mjs","--plan","--provider","deepseek","--protocol",path,"--cohort",group,
         "--questions",inputs,"--concurrency","3","--flash-stop-cny",str(cap)]
    raw=subprocess.check_output(cmd,cwd=ROOT,env={})
    save(folder/"plan.json",raw.decode())
    checked=check_plan(stage,previous,True)
    print(stage,profile,len(ids),"pairs, threshold",cap,"CNY, candidate",candidate_hash(checked))


def check_plan(stage,previous,git_flag):
    study=read(FROZEN)
    folder=BATCHES/stage
    plan=read(folder/"plan.json")
    p=read(folder/"protocol.json")
    source=read(folder/"question-provenance.json")
    orig=read(OUT/"question-provenance.json")["shards"]
    ids=study["cohorts"][stage]
    shards=source["shards"]
    need(len(orig)==len(shards)==6 and all(all(a[k]==b[k] for k in ("path","lfsSha256","bytes","ranges"))
         for a,b in zip(orig,shards)) and sorted(q for s in shards for q in s["selectedQuestionIds"])==sorted(ids),
         "Question provenance")
    need(p==protocol_for(study,previous,stage,p["profile"],p["frozenRevision"],source["questionSha256"]),
         "Protocol drift")
    check_schedule(plan["schedule"],p,p["lockedCohort"])
    pilot=read(OUT/"plan.json")
    pilot["config"]["detector"]["flashProfile"]=p["profile"]
    need(plan["confirmationProtocolSha256"]==digest(folder/"protocol.json") and
         plan["questionSha256"]==p["questionSha256"] and plan["flashStopCny"]==p["flashStopCny"] and
         plan["confirmationCohort"]==p["lockedCohort"] and plan["split"]=={**read(EVAL/"split.json"),"dev":ids}
         and all(plan[k]==pilot[k] for k in ("config","nodeVersion","systemPrompt"))
         and pilot["sourceHashes"].keys()<=plan["sourceHashes"].keys()
         and [t["id"] for t in plan["schedule"]]==[f"{q}-{c}-1" for i,q in enumerate(ids) for c in ("CA" if i%2 else "AC")],
         "Schedule or model drift")
    if git_flag:
        for f,h in plan["sourceHashes"].items():
            need(sha256(git("show",p["frozenRevision"]+":"+f)).hexdigest()==h,"Code drift "+f)
    identity=next_spec(previous)[2]
    need(identity is None or identity=={p["profile"]:candidate_hash(plan)},"Candidate changed")
    return plan


def endpoints(a,c):
    """Every paired sample is monotone in each arm's nonnegative fee."""
    def compare(high):
        rows={q:{"official":dict(r,cny=r["cny" if high else "upperCny"]),
                 "candidate":dict(c[q],cny=c[q]["upperCny" if high else "cny"])} for q,r in a.items()}
        return matched(rows,"candidate")
    bad=compare(True)
    same=all(x["upperCny"]==x["cny"] for x in [*a.values(),*c.values()])
    return {"exactBilling":same,"adverse":bad,"favorable":bad if same else compare(False),
            "practicalFloor":bad["gain"]>=0 and bad["costCriterion"],
            "ideal":bad["gain"]>0 and bad["twoSidedMcNemarP"]<=.05 and bad["costCriterion"],
            "minusFivePointSensitivity":bad["accuracyOneSided95Lower"]>-.05}


def close_stage(stage,collect):
    study=design(True)
    need(study==read(FROZEN),"Changed design")
    folder=BATCHES/stage
    previous=history(stage)
    plan=check_plan(stage,previous,True)
    p=read(folder/"protocol.json")
    questions=INPUT["read_questions"](folder/"questions.jsonl")
    receipt=reconcile(folder,questions)
    need(receipt["complete"] and receipt["upperCny"]<=p["flashStopCny"],"Unresolved or overspent batch")
    records={t["id"]:read(path_for(folder/"runs",t)) for t in plan["schedule"]}
    outputs={k:r["result"][0]["output"] for k,r in records.items() if r["status"]=="completed"}
    if collect:
        need(all((folder/("reviews/review-"+s+"/votes.jsonl")).exists() for s in ("1","2")),"Incomplete review")
    refs=references(questions,p["datasetRevision"],folder)
    votes=review_outputs(folder,questions,outputs,refs,collect)
    print("Coverage",len(questions),"pairs,",receipt["httpAttempts"],"HTTP,",
          receipt["cny"],"to",receipt["upperCny"],"CNY, retries",receipt["retryCny"],"exhausted",receipt["exhausted"])
    if not collect:
        return
    data=batch_from_receipts(plan,receipt,records,*votes)
    data["evidenceSha256"]={k:digest(folder/k) for k in ("protocol.json","plan.json","closure.json","question-provenance.json")}
    data["spendUpperCny"]=receipt["upperCny"]
    a=data["official"]
    c=data["candidates"][p["profile"]]
    result=endpoints(a,c)
    data["inference"]=result
    data["qualified"]=result["adverse"]["screenOnly"] if stage!="confirmation" else None
    rows={q:{} for q in questions}
    labels=scoped_evidence(evidence_path(upstream(),read(EVAL/"split.json")),rows)
    for t in plan["schedule"]:
        q,k=t["queryId"],t["condition"]
        grade=(a if k=="A" else c)[q]
        row=trace_detail(records[t["id"]],lines(trace_for(folder/"runs",t)),grade,labels[q])
        row["upperCny"]=grade["upperCny"]
        rows[q][ARMS[k]]=row
    include_retry_tokens(rows,receipt["attempts"])
    stats=describe(rows)
    need(round(fsum(v["cny"] for v in stats["arms"].values()),8)==receipt["cny"],"Total drift")
    save(folder/"scored.json",data)
    save(folder/"diagnostics.json",{"profile":p["profile"],"scoredSha256":digest(folder/"scored.json"),
         "feeNote":"Token and CNY fields reflect known charges. Use upperCny and scored.json inference for any interruptions.",
         **stats,"questions":rows})
    for side,r in stats["arms"].items():
        print(side,r["correct"],"/",r["n"],"cost",r["cny"],"steps",r["requests"],"tools",r["tools"],
              "zero hits",r["zeroHit"],"reminders",r["reminders"],"recovery",r["recovery"])
    print("Pass",data["qualified"],"statistics",{k:v for k,v in result["adverse"].items() if k not in ("wins","losses")})


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=["register","freeze","prepare","collect"])
    parser.add_argument("stage",choices=PHASES,nargs="?")
    parser.add_argument("--profile")
    parser.add_argument("--node")
    args=parser.parse_args()
    if args.command=="register":
        save(FROZEN,design(True))
        print("Stored study design. No question text or answers opened.")
    elif args.command=="freeze":
        freeze(args.stage,args.profile,args.node)
    else:
        close_stage(args.stage,args.command=="collect")
