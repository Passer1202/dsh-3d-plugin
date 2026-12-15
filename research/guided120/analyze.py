"""Offline verification, descriptive endpoints and matched inference for the frozen transfer run."""
import argparse
from collections import Counter
import csv
from io import StringIO
from math import ceil, fsum
from statistics import fmean, median

from audit_run import (BASE, OLD, BILL, PLAN, REPLAY, SCORED, PAIRS, HISTORY, FIELDS, check_coverage,
                       digest, git_match, lock, need, price, read, save)
from statistics_paired import matched
from study import CRITERIA

ARMS = ("A","C","G")
NAMES = {"A":"官方插件","C":"contrast","G":"guided-v2"}
MEASURES = ("correct","status","requests","cny","upperCny","elapsedMs","search","read","reminders",*FIELDS)
STATS = BASE/"analysis.json"


def archived(ids, git):
    """Only compare to the immutable A and C scores on these same IDs."""
    if git:
        for f in ("pairs.csv","scored.json","closure.json","diagnostics.json","plan.json"):
            git_match(HISTORY,OLD/f)
    old, score, diag = (read(OLD/f) for f in ("closure.json","scored.json","diagnostics.json"))
    need(old["complete"] and score["closed"] and diag["scoredSha256"]==digest(OLD/"scored.json")
         and diag["profile"]=="contrast" and old["planSha256"]==digest(OLD/"plan.json"), "Incomplete reference data")
    records = list(csv.DictReader(StringIO((OLD/"pairs.csv").read_text())))
    need([r["question_id"] for r in records]==ids, "Mismatched IDs or order")
    groups = {"A":score["official"],"C":score["candidates"]["contrast"]}
    result = {}
    for line in records:
        q = line["question_id"]
        pair = {}
        for a in ("A","C"):
            grade = groups[a][q]
            raw = diag["questions"][q]["official" if a=="A" else "candidate"]
            row = {k:grade[k] if k in grade else raw[k] for k in MEASURES}
            need(all(str(v)==line[a+"_"+k] for k,v in row.items()) and
                 all(raw[k]==v for k,v in row.items() if k!="upperCny")
                 and (row["status"]=="completed" or not row["correct"])
                 and price(row)==row["cny"] and row["upperCny"]>=row["cny"], "Reference metrics mismatch")
            pair[a] = row
        result[q] = pair
    for k in ("cny","upperCny"):
        need(round(fsum(row[a][k] for row in result.values() for a in ("A","C")),8) == old[k], "Reference charges")
    return result


def review_check(plan, bill, score):
    receipt, grades = score["review"],score["guided"]
    completed = sum(r["status"]=="completed" for r in bill["rows"].values())
    need(score["method"]==plan["review"] and score["closureSha256"]==digest(BILL)
         and list(grades)==plan["ids"] and all(type(v) is bool for v in grades.values())
         and all(not grades[q] or row["status"]=="completed" for q,row in bill["rows"].items())
         and completed==receipt["outputs"]==receipt["unique"] and 0<=receipt["adjudications"]<=completed,
         "Review incomplete")
    keys = {"blind/shard-01.jsonl","judgments.json","references.jsonl"}
    for name in ["review-1","review-2"]+(["adjudicated"] if receipt["adjudications"] else []):
        keys.update("reviews/"+name+"/"+k+".jsonl" for k in ("input","votes"))
    need(set(receipt["hashes"])==keys and score["referenceSourceSha256"]==
         read(OLD/"scored.json")["review"]["hashes"]["references.jsonl"], "Missing review hashes")


def records(git=False):
    plan = lock(git)
    bill, proof, score = read(BILL),read(REPLAY),read(SCORED)
    check_coverage(plan,bill,proof)
    review_check(plan,bill,score)
    questions = archived(plan["ids"],git)
    for q,arms in questions.items():
        r = bill["rows"][q]
        arms["G"] = {"correct":score["guided"][q],**{k:r[k] for k in MEASURES if k!="correct"}}
    return questions


def summarize(items):
    n = len(items)
    charged = [x["cny"] for x in items]
    lower, upper = [round(fsum(x[k] for x in items),8) for k in ("cny","upperCny")]
    correct = [x["requests"] for x in items if x["correct"]]
    tokens = {k:sum(x[k] for x in items) for k in FIELDS}
    need(price(tokens) == lower and upper >= lower > 0, "Token sums do not match the receipt costs")
    times = [x["elapsedMs"]/1000 for x in items]
    turns = [x["requests"] for x in items]
    p95 = lambda a:sorted(a)[ceil(n*.95)-1]
    return {"n":n,"correct":len(correct),"accuracy":len(correct)/n,
            "exhausted":sum(x["status"]=="budget_exhausted" for x in items),
            "cny":lower,"upperCny":upper,"meanCny":lower/n,"meanUpperCny":upper/n,
            "perCorrect":lower/len(correct) if correct else None,
            "perCorrectUpper":upper/len(correct) if correct else None,
            "medianCny":median(charged),"p95Cny":p95(charged),
            "p95UpperCny":p95([x["upperCny"] for x in items]),
            "uncachedCny":(tokens["inputTokens"]+4*tokens["outputTokens"])/1e6,
            "decisions":sum(turns),"meanDecisions":fmean(turns),"medianDecisions":median(turns),
            "meanDecisionsCorrect":fmean(correct) if correct else None,"p95Decisions":p95(turns),
            "over24":sum(x>24 for x in turns),"over50":sum(x>50 for x in turns),
            "meanSeconds":fmean(times),"medianSeconds":median(times),"p95Seconds":p95(times),
            "reminded":sum(x["reminders"]>0 for x in items),
            **{key:sum(x[key] for x in items) for key in ("search","read","reminders")},**tokens}


def compare(questions, arm):
    """Charge uncertainty is separate from question resampling uncertainty."""
    need(arm in ("A","C") and (CRITERIA["bootstrapDraws"],CRITERIA["bootstrapSeed"])==(20000,124003),
         "Analysis configuration drift")
    def endpoint(base_key,g_key):
        pairs = {q:{label:{"correct":r[k]["correct"],"cny":r[k][fee]}
                    for label,k,fee in (("official",arm,base_key),("guided","G",g_key))}
                 for q,r in questions.items()}
        result = matched(pairs,"guided")
        return {k:v for k,v in result.items() if k not in ("screenOnly","costCriterion")}
    conservative = endpoint("cny","upperCny")
    optimistic = endpoint("upperCny","cny")
    known = endpoint("cny","cny")
    both = [r for r in questions.values() if r[arm]["correct"] and r["G"]["correct"]]
    cheaper = conservative["relativeSaving"]>0 and conservative["meanCnyDifference95"][1]<0
    quarter = conservative["relativeSaving"]>=.25
    followup = conservative["gain"]>=0 and cheaper and (arm=="C" or quarter)
    return {"conservative":conservative,"otherEndpoint":optimistic,"knownOnly":known,
            "bothCorrect":len(both),"bothWrong":sum(not r[arm]["correct"] and not r["G"]["correct"]
                                                    for r in questions.values()),
            "meanTurnsBothCorrect":{k:fmean(r[k]["requests"] for r in both) if both else None for k in (arm,"G")},
            "costDifferenceBelowZero":cheaper,"savingAtLeast25Percent":quarter,
            "sampleGate":followup, "accuracyImprovementAtFivePercent":conservative["gain"]>0
                and conservative["twoSidedMcNemarP"]<=.05}


def summarize_all(questions):
    bill = read(BILL)
    arms = {a:summarize([r[a] for r in questions.values()]) for a in ARMS}
    comparisons = {}
    for k in ("C","A"):
        b, g = arms[k], arms["G"]
        result = compare(questions,k)
        result.update(uncachedSaving=1-g["uncachedCny"]/b["uncachedCny"],
                      outputReduction=1-g["outputTokens"]/b["outputTokens"],
                      p95Reduction=1-g["p95Seconds"]/b["p95Seconds"])
        comparisons[k] = result
    return {"test":"Same-question transfer, existing A/C versus new guided-v2",
            "inputs":{p.name:digest(p) for p in (PLAN,BILL,REPLAY,SCORED)},
            "archive":{p:digest(OLD/p) for p in ("pairs.csv","scored.json","diagnostics.json","closure.json")},
            "arms":arms,"guidedVersus":comparisons,
            "guardRetries":sum(r["guardRetries"] for r in bill["rows"].values()),
            "stopReasons":dict(Counter(r["stop"] for r in bill["rows"].values()))}


def csv_table(questions):
    text = StringIO()
    writer = csv.writer(text,lineterminator="\n")
    writer.writerow(["question_id"]+[a+"_"+k for a in ARMS for k in MEASURES]+["G_stop","G_guardRetries"])
    bill = read(BILL)
    for q,r in questions.items():
        detail = bill["rows"][q]
        writer.writerow([q]+[r[a][k] for a in ARMS for k in MEASURES]+[detail["stop"],detail["guardRetries"]])
    return text.getvalue()


def fees(lo,hi,places=5):
    a, b = f"{lo:.{places}f}",f"{hi:.{places}f}"
    return a if a==b else a+" 至 "+b


def item_table(questions):
    lines = ["# 120 道同题复测逐题结果","",
             "按冻结顺序列出。A 是官方插件，C 是 contrast，G 是本次新测的 guided-v2。"
             "每题每组作答一次。A 和 C 沿用早前已封存的结果。轮数指模型决策次数，一轮可并行调用多个工具。"
             "费用为人民币，区间上端包含网关缺失回执的保守估计。","",
             "[研究摘要](README.md) · [原始精度 CSV](pairs.csv) · [冻结配置](plan.json)","",
             "| 题号 | A 对错 / 轮 | C 对错 / 轮 | G 对错 / 轮 | A 费用 | C 费用 | G 费用 | G 提醒 | G 用时（秒） |",
             "|---:|:---:|:---:|:---:|---:|---:|---:|---:|---:|"]
    def outcome(x):
        label = "耗尽" if x["status"]=="budget_exhausted" else ("对" if x["correct"] else "错")
        return f"{label} / {x['requests']}"
    for q,r in questions.items():
        vals = [q]+[outcome(r[a]) for a in ARMS]+[fees(r[a]["cny"],r[a]["upperCny"]) for a in ARMS]
        lines.append("| "+" | ".join(vals+[str(r["G"]["reminders"]),f"{r['G']['elapsedMs']/1000:.2f}"])+" |")
    return "\n".join(lines)+"\n"


def verify(write=False,git=False):
    questions = records(git)
    stats = summarize_all(questions)
    for path,content in ((STATS,stats),(PAIRS,csv_table(questions)),(BASE/"逐题结果.md",item_table(questions))):
        if write:
            save(path,content)
        stored = read(path) if isinstance(content,dict) else path.read_text(encoding="utf8")
        need(stored == content,"Published table does not reproduce: "+path.name)
    for k,r in stats["arms"].items():
        print(k,r["correct"],"/",r["n"],"CNY",r["cny"],"to",r["upperCny"],"P95",r["p95Seconds"])
    for k,r in stats["guidedVersus"].items():
        p = r["conservative"]
        print("G vs",k,"wins",len(p["wins"]),"losses",len(p["losses"]),"exact P",p["twoSidedMcNemarP"],
              "saving",p["relativeSaving"],"95%",p["relativeSaving95"],"eligible",r["sampleGate"])
    return stats


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write",action="store_true")
    parser.add_argument("--git",action="store_true")
    args = parser.parse_args()
    verify(args.write,args.git)
