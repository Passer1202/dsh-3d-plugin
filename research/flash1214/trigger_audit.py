"""Run two local refusal detectors on all reviewed dev3 initial drafts. No sampling."""
from argparse import ArgumentParser
import json
import subprocess
from replication import BATCHES,ROOT,read,save,need,digest
from audit import lines
from review_recovery import verify


def audit(node):
    verify("dev3")
    path=BATCHES/"dev3"
    report=read(path/"recovery-analysis.json")
    d=read(path/"diagnostics.json")
    inputs=[]
    for q in d["questions"]:
        rec=read(path/"runs/repeat-1/C"/(q+".json"))
        steps=report["questions"].get(q,{}).get("priorSteps",rec["steps"])
        msg=[e["data"]["message"]["content"] for e in rec["session_log"] if e["type"]=="assistant/message"][steps-1]
        answer="".join(b["text"] for b in msg if b["type"]=="text")
        events=lines(path/"runs/traces"/(q+"-C-1.jsonl"))
        end=next((i for i,e in enumerate(events) if e["type"]=="recovery_start"),len(events))
        need(answer.strip() and rec["status"]=="completed" and
             not any(b["type"]=="tool-call" for b in msg),"Missing completed draft")
        inputs.append(dict(steps=steps,status="completed",answer=answer,
                           events=[e for e in events[:end] if e["type"]=="tool"]))
    code="""
        import {readFileSync} from 'node:fs';
        import {needsRecovery} from './src/recovery.js';
        const data=JSON.parse(readFileSync(0,'utf8'));
        console.log(JSON.stringify(data.map(r=>['grounded','hypotheses'].map(x=>needsRecovery(x,r,100)))));
    """
    out=json.loads(subprocess.check_output([node,"--input-type=module","-e",code],cwd=ROOT,
                                          input=json.dumps(inputs).encode()))
    need(len(out)==len(inputs) and all(v[0]==(q in report["questions"]) for v,q in zip(out,d["questions"])),
         "Changed historical trigger or sample")
    correct=[report["questions"].get(q,{}).get("priorCorrect",row["candidate"]["correct"])
             for q,row in d["questions"].items()]
    results={}
    for j,profile in enumerate(("grounded","hypotheses")):
        results[profile]={"wouldReopen":sum(v[j] for v in out),
            "reopenCorrect":sum(v[j] and ok for v,ok in zip(out,correct)),
            "reopenWrong":sum(v[j] and not ok for v,ok in zip(out,correct))}
    return {"developmentOnly":True,"modelRequests":0,"stage":"dev3","n":len(inputs),"correct":sum(correct),
            "note":"Exploratory comparison on the same drafts used to design the trigger. Cannot estimate "
                   "corrections, final accuracy or savings on new questions.",
            "sha256":{f:digest(ROOT/f) for f in ("src/recovery.js","src/hypotheses.js","src/selective.js")},
            "draftAnalysisSha256":digest(path/"recovery-analysis.json"),"results":results}


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("--node",required=True)
    p.add_argument("--save",action="store_true")
    args=p.parse_args()
    data=audit(args.node)
    print(data["results"])
    if args.save:
        save(BATCHES.parent/"trigger-development.json",data)
