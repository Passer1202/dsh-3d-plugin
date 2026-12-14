"""Exploratory decomposition using published numbers only. Never a selection rule."""
from argparse import ArgumentParser
from collections import Counter
from math import fsum
from statistics import fmean
from replication import BATCHES,PHASES,read,digest,save,need
from verify import check_value


def summarize(rows):
    costs=lambda row:row["cny"]
    total=round(fsum(map(costs,rows)),8)
    n=len(rows)
    billed=sum(r["inputTokens"] for r in rows)
    hit=sum(r["cachedInputTokens"] for r in rows)
    output=sum(r["outputTokens"] for r in rows)
    breakdown={"cacheMissCny":round((billed-hit)/1e6,8),"cacheReadCny":round(.02*hit/1e6,8),
               "generationCny":round(4*output/1e6,8)}
    need(round(fsum(breakdown.values()),8)==total,"Price decomposition")
    def group(values):
        return {"n":len(values),"correct":sum(r["correct"] for r in values),
                "meanCost":fmean(map(costs,values)) if values else None}
    bins={"noHit":[],"retrievedNotRead":[],"read":[]}
    for r in rows:
        key="read" if r["openedEvidence"] else "retrievedNotRead" if r["retrieved"] else "noHit"
        bins[key].append(r)
    no_repeat=sum(r["repeatSearches"]==0 and r["zeroNovelSearches"]>0 for r in rows)
    return {"n":n,"knownSpend":total,**breakdown,"cacheFraction":hit/billed if billed else None,
            "inputPerQuestion":billed/n,"uncachedInputPerQuestion":(billed-hit)/n,
            "outputPerQuestion":output/n,"toolActionsPerQuestion":sum(r["search"]+r["read"] for r in rows)/n,
            "noVerbatimRepeatButStale":no_repeat,"invalidToolArguments":sum(r.get("invalidArgumentCalls",0) for r in rows),
            "topThreeCostShare":fsum(sorted(map(costs,rows))[-3:])/total,
            "byEvidence":{k:group(rs) for k,rs in bins.items()},
            "bySecondPass":{"no":group([r for r in rows if not r["recovery"]]),
                            "yes":group([r for r in rows if r["recovery"]])},
            "reminderReasons":dict(sum((Counter(r["triggerCounts"]) for r in rows),Counter()))}


def metrics(stage,root=BATCHES):
    path=root/stage
    d=read(path/"diagnostics.json")
    batch=read(path/"scored.json")
    need(batch["closed"] and d["scoredSha256"]==digest(path/"scored.json"),"Incomplete evaluation")
    rows=d["questions"]
    a=[r["official"] for r in rows.values()]
    c=[r["candidate"] for r in rows.values()]
    n=len(a)
    # A-lower, C-upper, also in the leave-one-question analysis.
    def saving(keep):
        return 1-fsum(c[i]["upperCny"] for i in keep)/fsum(a[i]["cny"] for i in keep)
    loo=[saving([i for i in range(n) if i!=drop]) for drop in range(n)]
    all_done=[i for i in range(n) if a[i]["status"]==c[i]["status"]=="completed"]
    comparable=sum(int(c[i]["correct"])-int(a[i]["correct"]) for i in all_done)
    return {"stage":stage,"diagnosticsSha256":digest(path/"diagnostics.json"),
            "note":"Post-hoc diagnostics only. Components include all known fees. Savings use C upper vs A lower. "
                   "Conditioning on read, recovery or completion does not identify a treatment effect.",
            "official":summarize(a),"candidate":summarize(c),
            "leaveOneOutSavingRange":[min(loo),max(loo)],
            "bothCompleted":{"n":len(all_done),"correctDelta":comparable,"saving":saving(all_done) if all_done else None},
            "pairedCostPerCorrectSaving":1-d["arms"]["candidate"]["cnyPerSuccess"]/d["arms"]["official"]["cnyPerSuccess"]
                if batch["inference"]["exactBilling"] and all(x["correct"] for x in d["arms"].values()) else None}


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=PHASES+("screen1","screen2"))
    parser.add_argument("--economy",action="store_true")
    parser.add_argument("--write",action="store_true")
    args=parser.parse_args()
    from economy import STAGES, PHASES as phases
    need(args.stage in (phases if args.economy else PHASES),"Wrong study")
    root=STAGES if args.economy else BATCHES
    stats=metrics(args.stage,root)
    path=root/args.stage/"mechanisms.json"
    if args.write:
        save(path,stats)
    check_value(stats,read(path),"mechanisms")
    print(args.stage,"leave-one-pair-out",stats["leaveOneOutSavingRange"],"both completed",stats["bothCompleted"])
