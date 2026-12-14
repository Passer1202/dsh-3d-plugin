"""Recompute the 120-pair costs from public CSV tokens with decimal arithmetic.

No private records, network, other project code or historical report text needed.
"""
from collections import Counter, defaultdict
import csv
from decimal import Decimal as D
import json
from pathlib import Path

FOLDER = Path(__file__).resolve().parents[2] / "artifacts/benchmark/iteration-v18/stages/confirmation"


def check(condition):
    if not condition:
        raise ValueError("Published question, price, or denominator mismatch")


def read(name):
    return json.loads((FOLDER / name).read_text(encoding="utf8"), parse_float=D)


def calculate():
    plan, ledger, score = map(read, ("plan.json", "closure.json", "scored.json"))
    with (FOLDER / "pairs.csv").open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    ids = [r["question_id"] for r in rows]
    check(len(set(ids)) == len(ids) == 120 and Counter((t["queryId"],t["condition"]) for t in plan["schedule"])
          == Counter((q,k) for q in ids for k in "AC"))
    reserve = defaultdict(D)
    for gap in ledger["interruptions"]:
        limit = (D(gap["promptTokensOnRetry"]) + 4*plan["config"]["agent"]["maxTokens"])/1_000_000
        check(gap["chargeCny"] is None and limit == gap["upperCny"])
        reserve[gap["trial"]] += limit
    # Recorded off-peak charges, in yuan per million tokens. Include wrong
    # answers too. Sum before rounding and before dividing by the success count.
    totals = {}
    for k, grades in [("A",score["official"]), ("C",score["candidates"]["contrast"])]:
        lower = upper = D(0)
        correct = decisions = reminders = 0
        for row in rows:
            q = row["question_id"]
            def value(field):
                return row[k+"_"+field]
            tokens, hit, out = (int(value(f)) for f in ("inputTokens","cachedInputTokens","outputTokens"))
            check(0 <= hit <= tokens and out >= 0)
            cost = (tokens-hit + D("0.02")*hit + 4*out)/1_000_000
            ceiling = cost + reserve.pop(f"{q}-{k}-1",D(0))
            check(cost == D(value("cny")) == grades[q]["cny"])
            check(ceiling == D(value("upperCny")) == grades[q]["upperCny"])
            check(value("correct") == str(grades[q]["correct"]) and type(grades[q]["correct"]) is bool)
            correct += int(value("correct") == "True")
            decisions += int(value("requests"))
            reminders += int(value("reminders"))
            lower += cost
            upper += ceiling
        totals[k] = (lower,upper,correct,decisions,reminders)
    check(not reserve and sum(t[0] for t in totals.values()) == ledger["cny"] and
          sum(t[1] for t in totals.values()) == ledger["upperCny"])
    return totals


if __name__ == "__main__":
    for arm,(lo,hi,n,steps,notices) in calculate().items():
        print(f"{arm}  {steps} 次模型决策，{notices} 次提醒，答对 {n} 题")
        for name, fee in (("已知用量",lo),("含缺失回执上限",hi)):
            print(f"  {name}  {fee:.8f} ÷ {n} = {fee/n:.13f} ≈ {fee/n:.4f} 元/答对一题")
