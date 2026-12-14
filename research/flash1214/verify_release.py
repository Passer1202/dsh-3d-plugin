"""Check all released aggregate exhibits without API keys, the corpus or raw answers."""
from argparse import ArgumentParser
from math import fsum
from statistics import fmean, median

from study import digest, need, read
from economy import STAGES
from verify import check_value
from verify_economy import verify
from costs import render as cost_figure
from figure import figure
from tables import render
from mechanisms import metrics
from rounds import validate as validate_rounds
from trajectory_figures import round_figure, reading_figure
from reading_opportunities import validate as validate_reading


SUBSETS=(("readSuggestionNext","readSuggestionWithinTwo","withUnopened","withNextDecision"),
         ("readSuggestionNext","immediateRead","withNextDecision"),
         ("changedAndFoundNewWithinTwo","newDocumentWithinTwo","searchedWithinTwo","withNextDecision"),
         ("changedAndFoundNewWithinTwo","omittedAssumptionsWithinTwo","assumptionThenSearch",
          "withRecentAssumption","withNextDecision"))


def check_totals(stats,limit):
    n=stats["delivered"]
    need(all(type(v) is int and 0<=v<=n for v in stats.values()) and n<=limit,"Impossible notice counts")
    for seq in SUBSETS:
        values=[stats[k] for k in seq]
        need(values==sorted(values),"Inconsistent notice totals")


def check_actions(stats,diag,n):
    a,c=diag["arms"]["official"],diag["arms"]["candidate"]
    need(stats["pairs"]==a["n"]==c["n"]==n and stats["providerRequests"]==0 and
         stats["notices"]["delivered"]==c["reminders"] and stats["questions"]["delivered"]==c["reminderQuestions"],
         "Action record drift")
    opportunities=stats["sameOpeningFirstOpportunity"]
    pairs=opportunities["count"]
    need(0<=pairs<=n,"Impossible opportunities")
    fields=set(stats["notices"])
    check_totals(stats["notices"],2*n)
    check_totals(stats["questions"],n)
    check_totals(stats["simulatedOpportunitiesA"],2*n)
    for arm,condition in zip((a,c),("A","C")):
        projection=stats["projection"][condition]
        missing=sum(r["official" if condition=="A" else "candidate"].get("invalidArgumentCalls",0)
                    for r in diag["questions"].values())
        need(projection["fullBytes"]>0 and projection["compressedBytes"]>0 and
             projection["tools"]+missing==arm["tools"],"Tool count drift")
        check_totals(opportunities[condition],pairs)
        count=opportunities[condition]
        total=stats["notices" if condition=="C" else "simulatedOpportunitiesA"]
        need(count["delivered"]==pairs and count.keys()==total.keys()==fields and
             all(count[k]<=total[k] for k in fields),"Missing matched events")
    check_totals(opportunities["both"],pairs)
    union={}
    for k in fields:
        x,y,z=[opportunities[e][k] for e in ("A","C","both")]
        if k in ("delivered","withRecentAssumption","withUnopened","withNextDecision"):
            need(x==y==z,"Different conditions on a matched prefix")
        union[k]=x+y-z
        need(z<=min(x,y) and x+y-z<=pairs and stats["questions"][k]<=stats["notices"][k],
             "Inconsistent overlap")
    check_totals(union,pairs)


def check_replay(replay,bill,diag):
    n=diag["arms"]["official"]["n"]
    total=sum(a["requests"] for a in bill["attempts"] if a["published"])
    expected={a["trial"]:a["requests"] for a in bill["attempts"] if a["published"] and a["trial"].endswith("-A-1")}
    changed=replay["firstChangeByTrial"]
    need(replay["planSha256"]==bill["planSha256"] and replay["ledgerSha256"]==bill["ledgerSha256"] and
         replay["providerRequests"]==0 and replay["trialCount"]==2*n and replay["matchedRequests"]==total and
         total==sum(r["requests"] for r in diag["arms"].values()) and
         replay["withoutReminderIdentical"]+len(changed)==len(expected)==n and
         replay["withoutReminderDiverged"]==len(changed) and
         all(tid in expected and 1<=i<=expected[tid] for tid,i in changed.items()),"Unmatched replay coverage")


def paired_quality(rows):
    """Restrict turn comparisons to common successes to separate task mix."""
    def summarize(pairs):
        info={"n":len(pairs)}
        if not pairs:
            return info
        for k,arm in (("A","official"),("C","candidate")):
            sample=[r[arm] for r in pairs]
            info[k]={"steps":fmean(r["requests"] for r in sample),
                     "medianSteps":median(r["requests"] for r in sample),
                     "meanCny":fmean(r["cny"] for r in sample)}
        info["adverseSaving"]=1-fsum(r["candidate"]["upperCny"] for r in pairs)/fsum(r["official"]["cny"] for r in pairs)
        return info
    return {label:summarize([r for r in rows.values() if (r["official"]["correct"],r["candidate"]["correct"])==key])
            for label,key in (("bothCorrect",(True,True)),("officialOnly",(True,False)),("candidateOnly",(False,True)),
                              ("bothWrong",(False,False)))}


def release(git=False):
    batches=verify(git=git)
    for stage,score in batches.items():
        path=STAGES/stage
        diag=read(path/"diagnostics.json")
        bill=read(path/"closure.json")
        replay=read(path/"reproduced.json")
        actions=read(path/"notice-effects.json")
        need(replay["stage"]==actions["stage"]==stage and actions["closureSha256"]==digest(path/"closure.json")
             and actions["planSha256"]==bill["planSha256"],"Unbound offline exhibit")
        check_replay(replay,bill,diag)
        check_actions(actions,diag,len(score["official"]))
        validate_reading(stage,read(path/"reading-opportunities.json"),diag,actions)
        validate_rounds(stage,read(path/"rounds.json"),bill,diag)
        check_value(metrics(stage,STAGES),read(path/"mechanisms.json"),"mechanisms")
        documents=render(stage,STAGES)
        documents.update({"comparison.svg":figure(stage,STAGES),"costs.svg":cost_figure(stage)})
        if stage=="confirmation":
            documents.update({"rounds.svg":round_figure(),"reading.svg":reading_figure()})
        for name,contents in documents.items():
            need((path/name).read_text(encoding="utf8")==contents,"Drift in "+stage+"/"+name)
        pairs=paired_quality(diag["questions"])
        need(sum(g["n"] for g in pairs.values())==len(score["official"]) and
             all(pairs[k]["n"]==diag["comparison"][k] for k in ("bothCorrect","bothWrong")),"Partition drift")
        print(stage,"offline receipts and all tables and figures verified.")
        print("Common successes",pairs["bothCorrect"])
    return batches


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--git",action="store_true",help="Additionally compare hashes to the local Git history.")
    args=parser.parse_args()
    release(args.git)
