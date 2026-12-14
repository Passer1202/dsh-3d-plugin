"""One-time transfer2 recovery. Never issues labels, never permits confirmation."""
from decimal import Decimal as D
from hashlib import sha256
from math import fsum
from pathlib import Path

from study import OUT, digest, need, read, save, check_design
from audit import lines, path_for
from accounting import journal
from stages import candidate_hash

FOLDER=OUT/"stages/transfer2"
RUNS=FOLDER/"runs"
CONTROL=FOLDER/"incident.json"
SNAPSHOT=FOLDER/"before-continuation.json"
RESERVE=D("1.06496")
CAP=D("1.50")


def gap(starts,ends,protocol):
    need(len(starts)==len(ends)==163 and [s["id"] for s in starts]==list(range(1,164)) and
         sorted(r["id"] for r in ends)==list(range(1,164)),"Changed ledger coverage")
    missing=[r for r in ends if r.get("estimatedCny") is None]
    need(len(missing)==1,"Not a single unresolved attempt")
    m=missing[0]
    need(m["id"]==157 and m["status"]==522 and m["attempt"].startswith("971-C-1/attempt-")
         and not {"tokens","responseIdSha256","model","fingerprint","rejected"}.intersection(m)
         and starts[156].items()<=m.items() and m["startedAtMs"]<=m["at"] and
         len(m["bodySha256"])==64 and m["concurrency"]==3, "Unexpected gap")
    # Project only fully receipted requests to a dense copy. The 522 remains
    # explicitly unpriced in both the immutable raw ledger and the result.
    def dense(rows):
        return [dict(r,id=r["id"]-int(r["id"]>157)) for r in rows if r["id"]!=157]
    paid=journal(dense(starts),dense(ends),protocol)
    known=round(fsum(r["estimatedCny"] for r in ends if r["id"]!=157),8)
    need(known==.88201242 and m["attempt"] in paid,"Unexpected pre-interruption charge")
    return m,paid,known


def conditional_bound(change,known):
    # Assumes a settled, isolated window and < 1 cent display error at each end.
    delta=D(str(change))-D(str(known))
    need(delta>=D("-.02"),"Balance has not settled or is inconsistent")
    return [float(max(D(0),delta-D(".02"))),float(delta+D(".02"))]


def freeze():
    check_design(True)
    need(not (RUNS/".runner-active").exists() and not (RUNS/"complete.json").exists()
         and not (RUNS/"dispatches-2.jsonl").exists() and not (FOLDER/"references.jsonl").exists()
         and not (FOLDER/"reviews").exists(),"Stop before continuing or grading")
    files={str(p.relative_to(FOLDER)):digest(p) for p in sorted(RUNS.rglob("*")) if p.is_file()}
    plan=read(FOLDER/"plan.json")
    protocol=read(FOLDER/"protocol.json")
    missing,_,known=gap(lines(RUNS/"dispatches.jsonl"),lines(RUNS/"requests.jsonl"),protocol)
    retained=[t["id"] for t in plan["schedule"] if path_for(RUNS,t).is_file()]
    tid,attempt=missing["attempt"].split("/")
    failed=next(t for t in plan["schedule"] if t["id"]==tid)
    need(len(retained)==8 and tid not in retained and
         read(path_for(RUNS/"attempts"/tid/attempt,failed))["status"]=="failed","Changed partial batch")
    need(D(str(known))+CAP+RESERVE<D(str(protocol["flashStopCny"])) and
         plan["config"]["agent"]["maxTokens"]==4096,"Unsafe continuation")
    save(SNAPSHOT,files)
    window=round(read(OUT/"stages/transfer1/closure.json")["cny"]+known,8)
    record={"phase":"transfer2","developmentOnly":True,"gapRequest":157,"gapTrial":tid,"http":522,
            "unknownCny":None,"knownCny":known,"retained":retained,
            "frozenProtocolSha256":digest(FOLDER/"protocol.json"),"frozenPlanSha256":digest(FOLDER/"plan.json"),
            "candidateSha256":candidate_hash(plan),"snapshotSha256":digest(SNAPSHOT),
            "runnerSha256":digest(Path(__file__).with_name("resume_transfer.mjs")),
            "oldDispatchSha256":digest(RUNS/"dispatches.jsonl"),"oldLedgerSha256":digest(RUNS/"requests.jsonl"),
            "contextReserveCny":float(RESERVE),"remainingStopCny":float(CAP),
            "contextAssumption":"1,048,576 uncached input tokens + 4,096 output tokens, one off-peak request.",
            "balanceCrossCheck":{"netChangeCny":2.63,"knownAcrossBothStagesCny":window,
             "conditionalGapCny":conditional_bound(2.63,window),
             "assumptions":"Settled account with no other flows and up to one cent error per balance display."},
            "descriptiveScreen":"Require no fewer correct and C + 0.02 CNY <= 0.75 * A, including all known retries.",
            "confirmationAllowed":False,
            "decision":"A missing fee is never a zero-cost refusal. No canonical scored.json or test lock from this supplement."}
    save(CONTROL,record)
    print("Verified",len(files),"files",len(retained),"retained answers. Known CNY",known,"plus one unresolved 522.")


if __name__=="__main__":
    freeze()
