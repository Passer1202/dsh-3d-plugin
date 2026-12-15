"""Generate and independently verify the two-arm exhibits used in the paper."""
import argparse
from collections import Counter
import csv
from io import StringIO
from math import fsum
from statistics import fmean
from analyze import (records, compare, summarize, fees, MEASURES, BASE, OLD, read, save, need, digest)
from behavior import check as behavior
from post_review import check as evidence
from close_ablation import EXP, ARMS, DEV, PLAN, PROOF, BILL, GRADES, plan_check, check
from statistics_paired import matched

PAPER=BASE/"paper"
ARM_LABELS={"A":"官方原版","G":"guided-v2","M":"关闭提醒"}
PAIRS=("A","G")
SPLITS=((True,True),(False,True),(True,False),(False,False))


def emit(file,value,write):
    if write:
        save(file,value)
    actual=read(file) if isinstance(value,dict) else file.read_text(encoding="utf-8")
    need(value==actual,"Cannot reproduce "+str(file))


def pairs(data,keys,dev=False):
    out=StringIO()
    writer=csv.writer(out,lineterminator="\n")
    fields=(*MEASURES,*(("generated","guardRetries") if dev else ("retrieved","openedEvidence")))
    writer.writerow(["question_id"]+[a+"_"+k for a in keys for k in fields])
    md=["# "+("开发题消融" if dev else "官方原版与 guided-v2 同题复测")+"逐题结果","",
        ("M 为关闭常规纠偏提醒，G 为开启提醒。两组均为 guided-v2，从空会话各跑一次，独立计费。这里只列两组均已交卷或题内预算耗尽的题目。"
         if dev else "A 为官方原版，G 为 guided-v2。每个版本每题各运行一次，A 为已封存的历史答卷。按冻结顺序排列。"),
        "一轮为一次模型决策。费用单位为元，区间表示有回执的费用与计入缺失回执估算上界后的费用。","",
        "[完整精度 CSV](pairs.csv) · [汇总与核验](summary.json)","",
        "| 题号 | "+" | ".join(a+" 对错 / 轮 | "+a+" 费用 | "+a+" 可见提醒" for a in keys)+" |",
        "|---:|:---:|---:|---:|:---:|---:|---:|"]
    for q,item in data.items():
        writer.writerow([q]+[item[a][k] for a in keys for k in fields])
        cols=[q]
        for a in keys:
            r=item[a]
            grade="耗尽" if r["status"]=="budget_exhausted" else ("对" if r["correct"] else "错")
            cols.extend([grade+" / "+str(r["requests"]),fees(r["cny"],r["upperCny"]),str(r["reminders"])])
        md.append("| "+" | ".join(cols)+" |")
    return out.getvalue(),"\n".join(md)+"\n"


def cross(data,keys):
    base,new=keys
    groups={}
    for x,y in SPLITS:
        rows=[r for r in data.values() if (r[base]["correct"],r[new]["correct"])==(x,y)]
        label=("both" if x and y else base if x else new if y else "neither")
        groups[label]={"n":len(rows)}
        for a in keys:
            group=[r[a] for r in rows]
            group_info=dict(cny=round(fsum(r["cny"] for r in group),8),
                upperCny=round(fsum(r["upperCny"] for r in group),8),
                meanTurns=fmean(r["requests"] for r in group) if group else None)
            if group and "retrieved" in group[0]:
                group_info.update(found=sum(r["retrieved"]>0 for r in group),
                                  opened=sum(r["openedEvidence"]>0 for r in group))
            groups[label][a]=group_info
    need(sum(g["n"] for g in groups.values())==len(data),"Missing outcome cell")
    return groups


def main_results(write=False,git=False):
    raw=records(git)
    behavior_summary=behavior()
    ev=evidence()
    ge=read(BASE/"evidence.json")["rows"]
    ae=read(OLD/"diagnostics.json")["questions"]
    data={}
    for q,r in raw.items():
        data[q]={}
        for a,rec in (("A",ae[q]["official"]),("G",ge[q])):
            data[q][a]=dict(r[a],retrieved=rec["retrieved"],openedEvidence=rec["openedEvidence"])
    result=compare(data,"A")
    arms={}
    for a in PAIRS:
        rows=[r[a] for r in data.values()]
        d=summarize(rows)
        d["asOf"]=[sum(r["correct"] and r["requests"]<=k for r in rows) for k in range(101)]
        d["cacheFraction"]=d["cachedInputTokens"]/d["inputTokens"]
        d["componentsCny"]={"uncachedInput":(d["inputTokens"]-d["cachedInputTokens"])/1e6,
            "cachedInput":d["cachedInputTokens"]*2/1e8,"output":d["outputTokens"]*4/1e6}
        d["errors"]={"noHit":sum(not r["retrieved"] and not r["correct"] for r in rows),
                     "unopened":sum(r["retrieved"]>0 and not r["openedEvidence"] and not r["correct"] for r in rows),
                     "opened":sum(r["openedEvidence"]>0 and not r["correct"] for r in rows)}
        need(sum(d["errors"].values())+d["correct"]==len(data) and
             round(fsum(d["componentsCny"].values()),8)==d["cny"],"Unreconciled totals")
        d["retrieval"]=ev["arms"][a]
        arms[a]=d
    a,g=arms["A"],arms["G"]
    diff=a["cny"]-g["cny"]
    components={k:(v-g["componentsCny"][k])/diff for k,v in a["componentsCny"].items()}
    repro=read(OLD/"reproduced.json")
    need(repro["withoutReminderIdentical"]==len(data) and repro["withoutReminderDiverged"]==0
         and repro["ledgerSha256"]==read(OLD/"closure.json")["ledgerSha256"],"Official trace proof")
    stats={"scope":"Official versus guided-v2 on the same 120 IDs. Official trials archived.",
           "arms":arms,"paired":result,"outcomes":cross(data,PAIRS),
           "officialIdenticalWithoutNotices":repro["withoutReminderIdentical"],
           "costReductionShares":components,"uncachedSaving":1-g["uncachedCny"]/a["uncachedCny"],
           "guidedBehavior":behavior_summary,"guidedEvidence":{k:v for k,v in ev.items() if k!="arms"}}
    csvtext,md=pairs(data,PAIRS)
    for name,obj in [("summary.json",stats),("pairs.csv",csvtext),("逐题结果.md",md)]:
        emit(PAPER/name,obj,write)
    print("Main",a["correct"],g["correct"],len(data),"conservative saving",result["conservative"]["relativeSaving"])
    return stats,data


def development(write=False,git=False):
    plan=plan_check(git)
    bill,blind=read(BILL),read(GRADES)
    check(plan,bill,read(PROOF))
    ids=bill["completeIds"]
    votes,receipt=blind["scores"],blind["review"]
    need(blind["closureSha256"]==digest(BILL) and blind["method"]==plan["review"] and
         blind["sourceSha256"]==read(DEV/"scored.json")["review"]["hashes"]["references.jsonl"] and
         set(votes)==set(ARMS) and all(list(votes[a])==ids for a in ARMS),"Missing grades")
    data={}
    for q in ids:
        data[q]={}
        for a in ARMS:
            r=bill["arms"][a]["rows"][q]
            decision=votes[a][q]
            need(type(decision) is bool and (r["status"]=="completed" or not decision),"Invalid exhaustion grade")
            data[q][a]={**r,"correct":decision}
    complete=sum(r[a]["status"]=="completed" for r in data.values() for a in ARMS)
    need(receipt["outputs"]==complete and 0<=receipt["adjudications"]<=receipt["unique"]<=complete
         and all("reviews/"+path+"/votes.jsonl" in receipt["hashes"] for path in
                 (["review-1","review-2"]+(["adjudicated"] if receipt["adjudications"] else []))),"Review coverage")
    arms={a:summarize([row[a] for row in data.values()]) for a in ARMS}
    need(arms["M"]["reminders"]==0,"Muted arm received a reminder")
    other={k:round(bill[k]-fsum(arms[a][k] for a in ARMS),8) for k in ("cny","upperCny")}
    summary={"scope":"Development only. Independent fresh runs. M muted, G visible.",
             "sourceSha256":digest(GRADES),"n":len(ids),"planned":len(plan["ids"]),"stop":bill["reason"],
             "arms":arms,"outcomes":cross(data,("M","G")),"unpairedSpend":other,"reviewed":receipt["unique"],
             "disputes":receipt["adjudications"],"generated":{k:sum(r[k]["generated"] for r in data.values()) for k in ARMS},
             "guards":{k:sum(r[k]["guardRetries"] for r in data.values()) for k in ARMS},
             "savingLow":1-arms["G"]["upperCny"]/arms["M"]["cny"],
             "savingHigh":1-arms["G"]["cny"]/arms["M"]["upperCny"],
             "cheaper":sum(r["G"]["upperCny"]<r["M"]["cny"] for r in data.values())}
    if len(ids)==len(plan["ids"]):
        result=matched({q:{n:dict(correct=r[k]["correct"],cny=r[k][p]) for n,k,p in
            (("official","M","cny"),("guided","G","upperCny"))} for q,r in data.items()},"guided")
        summary["paired"]={k:v for k,v in result.items() if k not in ("screenOnly","costCriterion")}
    # Descriptive influence diagnostic only. Do not remove any pair from the primary analysis.
    order=sorted(ids,key=lambda q:data[q]["M"]["cny"]-data[q]["G"]["cny"],reverse=True)
    if len(order)>2:
        gap=arms["M"]["cny"]-arms["G"]["cny"]
        front=fsum(data[q]["M"]["cny"]-data[q]["G"]["cny"] for q in order[:2])
        tail={a:fsum(data[q][a]["cny"] for q in order[2:]) for a in ARMS}
        summary["postHocTopTwo"]={"ids":order[:2],"differenceCny":round(front,8),
            "shareOfNet":front/gap if gap else None,"remainingSaving":1-tail["G"]/tail["M"]}
    csvtext,md=pairs(data,("M","G"),dev=True)
    for name,obj in [("summary.json",summary),("pairs.csv",csvtext),("逐题结果.md",md)]:
        emit(EXP/name,obj,write)
    print("Development",len(ids),"pairs, correct M and G",arms["M"]["correct"],arms["G"]["correct"])
    return summary,data


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--git",action="store_true")
    parser.add_argument("--write",action="store_true")
    parser.add_argument("--only",choices=("main","development"))
    args=parser.parse_args()
    for name,fn in (("main",main_results),("development",development)):
        if not args.only or args.only==name:
            fn(args.write,args.git)
