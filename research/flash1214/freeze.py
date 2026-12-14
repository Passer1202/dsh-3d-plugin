"""Freeze one eligible Flash stage. Reads only question columns and never calls a model."""
from argparse import ArgumentParser
from hashlib import sha256
import json
import subprocess

from study import (EVAL, INPUT, OUT, ROOT, check_design, check_schedule, digest, json_lines,
                   load_protocol, need, read, save, upstream)
from evidence import PHASES, ROOT as STAGES
from stages import candidate_hash, make_protocol, screen, stage_ids


def git(*args):
    return subprocess.check_output(["git", *args],cwd=ROOT)


def previous(study,stage,profile):
    """Check the preceding signed-off result before any question download."""
    if stage=="transfer1":
        need(profile=="balanced" and read(OUT/"analysis.json")["assessment"]["roomToDevelop"],
             "First transfer must assess the light prefix")
        return None,None
    prev=PHASES[PHASES.index(stage)-1]
    path=STAGES/prev/"scored.json"
    need(git("show","HEAD:"+str(path.relative_to(ROOT)))==path.read_bytes(), "Commit prior evidence first")
    batch=read(path)
    need(batch["closed"] and all(digest(path.parent/k)==v for k,v in batch["evidenceSha256"].items()),
         "Changed preceding evidence")
    winner=screen(study,prev,batch["official"],batch["candidates"])
    if stage=="transfer2":
        return None,None
    need(profile==winner and winner is not None, "Candidate did not qualify")
    identity=batch["candidateSha256"][winner]
    if stage=="validation":
        return None,identity
    lock_path=STAGES/"test-lock.json"
    need(git("show","HEAD:"+str(lock_path.relative_to(ROOT)))==lock_path.read_bytes(), "Commit test lock first")
    lock=read(lock_path)
    need(lock["candidateSha256"]==identity and
         lock["priorEvidenceSha256"]=={s:digest(STAGES/s/"scored.json") for s in PHASES[:-1]},
         "Changed funding or validation")
    return lock,identity


def freeze(stage,profile,node):
    study=check_design(True)
    folder=STAGES/stage
    need(not (folder/"runs").exists() and not (STAGES/(stage+".claim")).exists(), "Phase already started")
    lock,identity=previous(study,stage,profile)
    ids=stage_ids(study,stage,lock["pairs"] if lock else None)
    rev=git("rev-parse","HEAD").decode().strip()
    need(not git("status","--porcelain","--","src","evaluation","package-lock.json","research/flash1214"),
         "Commit study sources before preparing live input")
    questions,record=folder/"questions.jsonl",folder/"question-provenance.json"
    pin=read(EVAL/"config.json")["upstream"]["datasetRevision"]
    if not record.exists():
        rows,shards=INPUT["load_new"](upstream(),pin,ids)
        need(rows.keys()==set(ids), "Input coverage mismatch")
        save(questions,json_lines(rows[q] for q in ids))
        save(record,{"questionSha256":digest(questions),"shards":shards})
    data=INPUT["read_questions"](questions)
    receipt=read(record)
    shards=receipt["shards"]
    original=read(OUT/"question-provenance.json")["shards"]
    need(list(data)==ids and len(set(q["query"].strip() for q in data.values()))==len(ids) and
         receipt["questionSha256"]==digest(questions) and len(shards)==len(original) and
         sorted(q for s in shards for q in s["selectedQuestionIds"])==sorted(ids) and
         all(all(s[k]==p[k] for k in ("path","bytes","lfsSha256","ranges")) for s,p in zip(shards,original)),
         "Input columns, shard digest, query uniqueness or cohort mismatch")
    path=folder/"protocol.json"
    if path.exists():
        rev=read(path)["frozenRevision"]
    protocol=make_protocol(study,stage,profile=profile,source=rev,questions_sha=digest(questions),lock=lock)
    save(path,protocol)
    arm=protocol["lockedCohort"]
    load_protocol(path,arm)
    args=[node,EVAL/"run-pairs.mjs","--plan","--provider","deepseek","--protocol",path,"--cohort",arm,
          "--questions",questions,"--concurrency",str(protocol["concurrency"]),
          "--flash-stop-cny",str(protocol["flashStopCny"])]
    raw=subprocess.check_output(args,cwd=ROOT,env={})
    plan=json.loads(raw)
    check_schedule(plan["schedule"],protocol,arm)
    need([r["id"] for r in plan["schedule"]]==[f"{q}-{c}-1" for i,q in enumerate(ids)
                                               for c in ("AC" if i%2==0 else "CA")], "Pair order changed")
    pilot=read(OUT/"plan.json")
    cfg=pilot["config"]
    cfg["detector"]["flashProfile"]=profile
    need(all(plan[k]==pilot[k] for k in ("config","systemPrompt","nodeVersion"))
         and plan["questionSha256"]==digest(questions) and plan["confirmationProtocolSha256"]==digest(path),
         "Different execution settings")
    for name,value in plan["sourceHashes"].items():
        need(sha256(git("show",rev+":"+name)).hexdigest()==value, "Source mismatch "+name)
    h=candidate_hash(plan)
    need(identity is None or h==identity, "Candidate changed after transfer")
    save(folder/"plan.json",raw.decode())
    print(stage,profile,len(ids),"pairs,",len(plan["sourceHashes"]),"source files, cap",plan["flashStopCny"],
          "CNY, candidate",h)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=PHASES)
    p.add_argument("profile")
    p.add_argument("--node",required=True,help="absolute path to pinned Node binary")
    args=p.parse_args()
    freeze(args.stage,args.profile,args.node)
