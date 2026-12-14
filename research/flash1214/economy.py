"""One economical study. Control reuse is limited to a fixed development cohort."""
from argparse import ArgumentParser
from decimal import Decimal as D
from hashlib import sha256
from math import fsum
import subprocess

from replication import (BATCHES as OLD, FROZEN as PARENT, BENCH, EVAL, ROOT, INPUT, OUT, check_design,
    pilot_protocol, read, need, save, json_lines, digest, git, committed, check_schedule, id_hash, candidate_hash,
    upstream, reconcile, references, review_outputs, path_for, trace_for, lines, batch_from_receipts,
    scoped_evidence, evidence_path, ARMS, trace_detail, include_retry_tokens, describe, endpoints)
from close_replication import verify as closed_development

BASE=BENCH/"iteration-v18"
STUDY=BASE/"study.json"
STAGES=BASE/"stages"
PHASES=("screen1","screen2","confirmation")
REGISTRY={"screen1":"contrast","screen2":"targeted"}
LIMITS={"maximumNewCny":31.5,"screenTotalCny":4,"screenStopCny":2.35,"formalStopCny":28,
        "inFlightCny":1.065}
SERIES="economy-v1"


def design(pool=False):
    parent=check_design(pool)
    prev=read(PARENT)
    _,high=closed_development()
    spent=round(prev["priorWorstCny"]+high,8)
    need(spent+LIMITS["maximumNewCny"]<50,"Funding exceeded")
    # Fixed, order-only choice. There is no inspection of individual grades.
    dev=sum((prev["cohorts"][name][:8] for name in ("dev1","dev2","dev3")),[])
    formal=parent["cohorts"]["testReserve"][120:240]
    need(len(set(dev))==24 and len(set(formal))==120 and
         set(formal).isdisjoint(set().union(*prev["cohorts"].values())) and
         set(formal).isdisjoint(parent["excludedQuestionIds"]),"Earlier question or missing record")
    return {"series":SERIES,"dateBeijing":"2026-12-15","parentSha256":digest(PARENT),
        "developmentStopSha256":digest(OLD/"dev4/incomplete.json"),"priorUpperCny":spent,
        "reuseDiagnosticSha256":digest(OLD.parent/"completed-only/reproduction.json"),
        "budget":LIMITS,"profiles":REGISTRY,"model":prev["model"],"fingerprint":prev["fingerprint"],
        "cohorts":{"development":dev,"confirmation":formal},"formalIdSha256":id_hash(formal),
        "selection":"First eight positions of each fully closed dev1, dev2 and dev3 block. Reuse all 24 official "
        "records. At most two opening tool decisions can be shared if their request hashes match. "
        "No reuse after the first change. Count historical costs in each arm; pay only for new requests.",
        "gate":"Run contrast first. Only if it fails, screen targeted once on the same development questions. "
        "Advance the first candidate with at least as many correct AND savings >=25% at adverse fees. "
        "Each screen is separately developed and frozen. The second profile is only a reserved name until then. "
        "Re-review all completed answers blindly. No validation fee or extra gate.",
        "formal":"Reserve positions 121 through 240, disjoint from the entire previous study including its held-out sets. "
        "One frozen version, one paired test, no reuse, alternating AC / CA, three workers. No peeking, substitution, or retrial on quality grounds. "
        "No qualifying screen means no test. Publish a negative result as well.",
        "transport":prev["infrastructure"],"quality":"Every pair required. Count exhaustion wrong and include charges. "
        "Unbounded charges, changed model, or unresolved requests prevent qualification. "
        "Off-peak only. Stop sending at the stage limit. Account for bounded in-flight requests even on interruption.",
        "analysis":{**{k:v for k,v in prev["plannedAnalysis"].items()
                      if k not in ("originalJointTest","onlyAfterFundingAndValidation")},
            "computation":"20,000 paired draws with replacement, seed 124003. The inherited criteria field is "
                          "only a file-format requirement. The endpoints and gate here govern this study.",
            "inFlight":"Before dispatch, reserve 1.06496 yuan per outstanding request under the remaining "
                       "hard cap. Queue to reduce concurrency if needed. The formal stop threshold leaves "
                       "at least 1.065 yuan. Crossing the stop threshold disqualifies the batch.",
            "prerequisite":"Funded and qualified screen. No intermediate validation sample.",
            "allowedSizes":[120]},"review":prev["review"]}


def archive():
    result={}
    for name in ("dev1","dev2","dev3"):
        base=OLD/name
        closure=read(base/"closure.json")
        prev=read(base/"plan.json")
        need(closure["complete"] and closure["planSha256"]==digest(base/"plan.json") and
             read(base/"reproduced.json")["trialCount"]==32,"Unverified archive")
        for q in prev["split"]["dev"][:8]:
            rows=[a for a in closure["attempts"] if a["trial"]==q+"-A-1"]
            need(len(rows)==1 and rows[0]["published"] and
                 not any(x["trial"]==q+"-A-1" for x in closure["interruptions"]),"Ambiguous control")
            result[q]={"stage":name,"ledgerSha256":closure["ledgerSha256"],"closureSha256":digest(base/"closure.json"),
                       **{k:rows[0][k] for k in ("resultSha256","traceSha256","requests","cny")}}
    return result


def next_phase(history):
    names=list(history)
    need(names==list(PHASES[:len(names)]) and len(names)<=2,"Unexpected history")
    need(all(x["closed"] and type(x["qualified"]) is bool and 0<x["newUpperCny"]<=LIMITS["screenStopCny"]
             for x in history.values()),"Unfunded or partial screen")
    need(not any(history[k]["qualified"] for k in names[:-1]),"Continued past selection")
    paid=sum((D(str(x["newUpperCny"])) for x in history.values()),D(0))
    need(paid<=D(str(LIMITS["screenTotalCny"])) and
         all(list(x["candidateSha256"])==[REGISTRY[k]] for k,x in history.items()),"Invalid screening spend or profile")
    hard=D(str(LIMITS["maximumNewCny"]))-paid
    if names and history[names[-1]]["qualified"]:
        winner=history[names[-1]]
        cap=min(D(str(LIMITS["formalStopCny"])),hard-D(str(LIMITS["inFlightCny"])))
        return "confirmation",next(iter(winner["candidateSha256"])),float(cap),float(hard)
    need(len(names)<2,"No qualifying screen")
    cap=min(D(str(LIMITS["screenStopCny"])),D(str(LIMITS["screenTotalCny"]))-paid)
    name=PHASES[len(names)]
    return name,REGISTRY[name],float(cap),float(hard)


def protocol(study,history,name,rev,qhash):
    stage,profile,cap,hard=next_phase(history)
    need(stage==name,"Wrong stage")
    parent=check_design()
    plan=pilot_protocol(parent,qhash)
    plan.pop("pilot")
    final=stage=="confirmation"
    group="confirmation" if final else "development"
    cohorts=study["cohorts"] if final else {"development":study["cohorts"]["development"]}
    pool=set(parent["excludedQuestionIds"]).union(*parent["cohorts"].values())
    evidence={k:digest(STAGES/k/"scored.json") for k in history}
    lock=None
    if final:
        winner=history[list(history)[-1]]
        lock={"profile":profile,"pairs":120,"candidateSha256":winner["candidateSha256"][profile],
              "remainingCny":cap,"idListSha256":study["formalIdSha256"],"priorEvidenceSha256":evidence}
    return {**plan,"series":SERIES,"studyPhase":name,"studySha256":digest(STUDY),"lockedCohort":group,
        "cohorts":cohorts,"profile":profile,"frozenRevision":rev,"excludedQuestionIds":sorted(pool-set().union(*cohorts.values())),
        "developmentOnly":not final,"hardCny":hard,"flashStopCny":cap,"journalFingerprint":study["fingerprint"],
        "archive":None if final else archive(),"previousEvidence":evidence,"selection":lock,"acceptance":study["analysis"]}


def history(name,commit=False):
    previous={}
    for k in PHASES[:PHASES.index(name)]:
        folder=STAGES/k
        if not (folder/"scored.json").exists():
            need(not folder.exists() and not (STAGES/(k+".claim")).exists(),"Stage is not closed")
            continue
        row=read(folder/"scored.json")
        need(row["closed"] and all(digest(folder/f)==h for f,h in row["evidenceSha256"].items()),"Detached scores")
        if commit:
            for f in ("protocol.json","plan.json","closure.json","scored.json","diagnostics.json"):
                committed(folder/f)
        previous[k]=row
    return previous


def check(name,previous,with_git=False):
    study=read(STUDY)
    folder=STAGES/name
    plan=read(folder/"plan.json")
    p=read(folder/"protocol.json")
    prov=read(folder/"question-provenance.json")
    ids=study["cohorts"][p["lockedCohort"]]
    source=read(OUT/"question-provenance.json")["shards"]
    shards=prov["shards"]
    need(len(shards)==len(source)==6 and sorted(q for s in shards for q in s["selectedQuestionIds"])==sorted(ids)
         and all(all(a[k]==b[k] for k in ("path","lfsSha256","bytes","ranges")) for a,b in zip(shards,source)),
         "Question source coverage")
    need(p==protocol(study,previous,name,p["frozenRevision"],prov["questionSha256"]),"Protocol drift")
    check_schedule(plan["schedule"],p,p["lockedCohort"])
    expect=read(OUT/"plan.json")
    expect["config"]["detector"]["flashProfile"]=p["profile"]
    need(plan["confirmationProtocolSha256"]==digest(folder/"protocol.json") and
         plan["questionSha256"]==p["questionSha256"] and plan["flashStopCny"]==p["flashStopCny"] and
         plan["confirmationCohort"]==p["lockedCohort"] and plan["split"]=={**read(EVAL/"split.json"),"dev":ids}
         and all(plan[k]==expect[k] for k in ("config","nodeVersion","systemPrompt"))
         and expect["sourceHashes"].keys()<=plan["sourceHashes"].keys() and
         {"evaluation/economy.mjs","evaluation/confirmation.py","evaluation/blind_judge.py",
          "research/flash1214/replay-trial.mjs",*("research/flash1214/"+n+".py" for n in
              ("economy","accounting","replication","grade","statistics_paired","verify_economy","evidence",
               "diagnostics","verify_stages","verify_replication"))}<=plan["sourceHashes"].keys() and
         [t["id"] for t in plan["schedule"]]==[f"{q}-{c}-1" for i,q in enumerate(ids) for c in ("CA" if i%2 else "AC")],
         "Frozen runtime, order or schedule mismatch")
    if p["selection"]:
        need(p["selection"]["candidateSha256"]==candidate_hash(plan),"Candidate identity changed")
    if with_git:
        for f,h in plan["sourceHashes"].items():
            need(sha256(git("show",p["frozenRevision"]+":"+f)).hexdigest()==h,"Code drift "+f)
    return plan


def close(name):
    path=STAGES/name
    plan=preflight(name)
    qs=INPUT["read_questions"](path/"questions.jsonl")
    r=reconcile(path,qs)
    need(r["complete"] and r["newUpperCny"]<=plan["flashStopCny"] and len(r["trials"])==len(plan["schedule"]),
         "Unresolved coverage or unplanned spending")
    print(name,"completed",len(r["trials"]),"/",len(plan["schedule"]),"trials. Active:",(path/"runs/.runner-active").exists())
    print("Paid HTTP",r["httpAttempts"],"new CNY",r["newCny"],"to",r["newUpperCny"],
          "archive",r["reusedCny"],"retry",r["retryCny"],"exhausted",r["exhausted"],"gaps",len(r["interruptions"]))
    return plan,qs,r


def grade(name,collect):
    path=STAGES/name
    plan,qs,ledger=close(name)
    p=read(path/"protocol.json")
    records={t["id"]:read(path_for(path/"runs",t)) for t in plan["schedule"]}
    outputs={tid:x["result"][0]["output"] for tid,x in records.items() if x["status"]=="completed"}
    if name!="confirmation":
        # Approved archived reference material is used only after closure and
        # only for the same question. The extractor never runs in the agent.
        prior={}
        for source in ("dev1","dev2","dev3"):
            base=OLD/source
            file=base/"references.jsonl"
            need(digest(file)==read(base/"scored.json")["review"]["hashes"]["references.jsonl"],"Changed label archive")
            prior.update((r["query_id"],r) for r in lines(file) if r["query_id"] in qs)
        save(path/"references.jsonl",json_lines(prior[q] for q in qs))
    labels=references(qs,p["datasetRevision"],path)
    result=review_outputs(path,qs,outputs,labels,collect)
    if not collect:
        return
    batch=batch_from_receipts(plan,ledger,records,*result)
    batch["evidenceSha256"]={k:digest(path/k) for k in ("protocol.json","plan.json","closure.json","question-provenance.json")}
    batch.update(spendUpperCny=ledger["upperCny"],newCny=ledger["newCny"],newUpperCny=ledger["newUpperCny"])
    profile=p["profile"]
    a,c=batch["official"],batch["candidates"][profile]
    test=endpoints(a,c)
    batch.update(inference=test,qualified=test["adverse"]["screenOnly"] if name!="confirmation" else None)
    rows={q:{} for q in qs}
    labels=scoped_evidence(evidence_path(upstream(),read(EVAL/"split.json")),qs)
    for t in plan["schedule"]:
        q,k=t["queryId"],t["condition"]
        grade_row=(a if k=="A" else c)[q]
        row=trace_detail(records[t["id"]],lines(trace_for(path/"runs",t)),grade_row,labels[q])
        row["upperCny"]=grade_row["upperCny"]
        rows[q][ARMS[k]]=row
    include_retry_tokens(rows,ledger["attempts"])
    stats=describe(rows)
    need(round(fsum(v["cny"] for v in stats["arms"].values()),8)==ledger["cny"],"Cost mismatch")
    save(path/"scored.json",batch)
    save(path/"diagnostics.json",{"profile":profile,"scoredSha256":digest(path/"scored.json"),
         "feeNote":"Compare full recorded usage. Actual new charges are separate in closure.json. Development "
                   "replays tool prefixes, so wall times and cross-day cache behavior are not directly comparable.",
         **stats,"questions":rows})
    for side,r in stats["arms"].items():
        print(side,r["correct"],"/",r["n"],"CNY",r["cny"],"steps",r["requests"],"tools",r["tools"],"no hit",r["zeroHit"])
    print("Screen",batch["qualified"],"practical",test["practicalFloor"],"ideal",test["ideal"],
          {k:v for k,v in test["adverse"].items() if k not in ("wins","losses")})


def freeze(name,node):
    study=design()
    need(study==read(STUDY),"Protocol changed")
    committed(STUDY)
    previous=history(name,True)
    if previous:
        from verify_economy import verify
        need(verify(git=True,before=name)==previous,"Predecessors did not verify")
    stage,profile,cap,hard=next_phase(previous)
    folder=STAGES/name
    need(name==stage and not (folder/"runs").exists() and not (STAGES/(name+".claim")).exists(),"Already started or blocked")
    need(not git("status","--porcelain","--","src","evaluation","package-lock.json","research/flash1214"),"Uncommitted code")
    rev=git("rev-parse","HEAD").decode().strip()
    if (folder/"protocol.json").exists():
        rev=read(folder/"protocol.json")["frozenRevision"]
    preview=protocol(study,previous,name,rev,"0"*64)
    ids=study["cohorts"][preview["lockedCohort"]]
    inputs=folder/"questions.jsonl"
    receipt=folder/"question-provenance.json"
    if name=="confirmation":
        chosen=read(STAGES/list(previous)[-1]/"plan.json")
        need(all(digest(ROOT/k)==h for k,h in chosen["sourceHashes"].items()) and
             preview["selection"]["candidateSha256"]==candidate_hash(chosen),"Changed before opening confirmation")
    if not receipt.exists():
        if name=="confirmation":
            rows,shards=INPUT["load_new"](upstream(),preview["datasetRevision"],ids)
            need(rows.keys()==set(ids),"Wrong held-out questions")
        else:
            rows={}
            for src in ("dev1","dev2","dev3"):
                path=OLD/src/"questions.jsonl"
                need(digest(path)==read(OLD/src/"plan.json")["questionSha256"],"Control question drift")
                rows.update(INPUT["read_questions"](path))
            shards=read(OUT/"retrieval-dev/provenance.json")["shards"]
            for s in shards:
                s["selectedQuestionIds"]=[q for q in s["selectedQuestionIds"] if q in ids]
        save(inputs,json_lines(rows[q] for q in ids))
        save(receipt,{"questionSha256":digest(inputs),"shards":shards})
    rows=INPUT["read_questions"](inputs)
    need(list(rows)==ids and len({r["query"] for r in rows.values()})==len(ids) and
         read(receipt)["questionSha256"]==digest(inputs),"Duplicate or missing input")
    save(folder/"protocol.json",protocol(study,previous,name,rev,digest(inputs)))
    cmd=[node,EVAL/"run-pairs.mjs","--plan","--provider","deepseek","--protocol",folder/"protocol.json",
         "--cohort",preview["lockedCohort"],"--questions",inputs,"--concurrency","3","--flash-stop-cny",str(cap)]
    save(folder/"plan.json",subprocess.check_output(cmd,cwd=ROOT,env={}).decode())
    plan=check(name,previous,True)
    print("Locked",name,profile,len(ids),"pairs, new threshold",cap,"candidate",candidate_hash(plan))


def preflight(name):
    need(read(STUDY)==design(),"Study drift")
    committed(STUDY)
    folder=STAGES/name
    previous=history(name,True)
    if previous:
        from verify_economy import verify
        need(verify(git=True,before=name)==previous,"Previous stage drift")
    plan=check(name,previous,True)
    for f in ("plan.json","protocol.json","question-provenance.json"):
        committed(folder/f)
    need(digest(folder/"questions.jsonl")==plan["questionSha256"] and
         all(digest(ROOT/k)==v for k,v in plan["sourceHashes"].items()),"Changed local inputs")
    return plan


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["design","freeze","preflight","close","prepare","collect"])
    parser.add_argument("stage",nargs="?",choices=PHASES)
    parser.add_argument("--node",default="node")
    args=parser.parse_args()
    if args.action=="design":
        spec=design()
        save(STUDY,spec)
        print("Registered",spec["series"],{k:len(v) for k,v in spec["cohorts"].items()},spec["budget"])
    else:
        need(args.stage is not None,"Choose one stage")
        if args.action=="freeze":
            freeze(args.stage,args.node)
        elif args.action=="preflight":
            preflight(args.stage)
        elif args.action=="close":
            close(args.stage)
        else:
            grade(args.stage,args.action=="collect")
