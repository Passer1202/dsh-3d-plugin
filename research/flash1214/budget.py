"""Deterministic offline budget and power scenarios. No API, prompts or test outcomes."""
from argparse import ArgumentParser
from decimal import Decimal as D, ROUND_HALF_UP
from hashlib import sha256
import json

from study import OUT, STUDY, check_design, digest, need, read, save
from statistics_paired import power

PATH = OUT / "budget.json"
POLICY = OUT / "deployment.json"
BUFFER = D("1.20")
SCREEN_STOPS = {"transfer1": D("3.50"), "transfer2": D("3.50"), "validation": D("2.60")}
TERMS = ("initial", "full")
FEE_LIMIT = D(50)


def money(x):
    return float(x.quantize(D(".0001"), rounding=ROUND_HALF_UP))


def id_hash(ids):
    return sha256("".join(q+"\n" for q in ids).encode()).hexdigest()


def rates(study, pilot, proxy):
    n = len(study["cohorts"]["pilot"])
    need(proxy in TERMS and list(pilot["questions"]) == study["cohorts"]["pilot"],
         "Unknown scenario or pilot coverage")
    def rate(arm):
        return sum(D(str(r[arm]["cny"])) for r in pilot["questions"].values()) / n
    a, c = rate("official"), rate(proxy)
    candidates = study["tuning"]["maxCandidatesPerBlock"]
    return {"pair":a+c, "transfer":len(study["cohorts"]["tuning"])*(a+candidates*c),
            "validation":len(study["cohorts"]["validation"])*(a+c)}


def forecast(rate, n):
    test = n*rate["pair"]
    total = test + rate["transfer"] + rate["validation"]
    return {"testCny":money(test), "allFutureCny":money(total),
            "withTestReserveCny":money(total+(BUFFER-1)*test)}


def affordable(study, budget, spent, pair_rate):
    """Before any holdout access. A zero result means stop, never shorten a live test."""
    need(D(0) < budget <= FEE_LIMIT and D(0) <= spent <= budget and pair_rate > 0,
         "Invalid budget inputs")
    sizes = study["confirmation"]["allowedSizes"]
    return max([0]+[n for n in sizes if pair_rate * BUFFER * n <= budget-spent])


def select_prefix(study, pilot, budget, spent, transfer_pair_total, validation_pair_total):
    """Use the frozen candidate's 12 transfer-2 pairs and 12 validation pairs only.

    Include attributable retries. Total prior spend also covers discarded candidates.
    The two gates and evidence of payment must be checked before issuing a real plan.
    """
    low = rates(study, pilot, "initial")
    n1 = study["tuning"]["blocks"][-1]
    n2 = len(study["cohorts"]["validation"])
    need(transfer_pair_total > 0 and validation_pair_total > 0 and
         transfer_pair_total + validation_pair_total <= spent, "Unreconciled stage totals")
    expected = max(low["pair"], (transfer_pair_total+validation_pair_total)/(n1+n2))
    n = affordable(study, budget, spent, expected)
    minimum = low["transfer"]+low["validation"]
    upper = affordable(study, budget, minimum, low["pair"]) if budget >= minimum else 0
    n = min(n,upper)
    return {"pairs":n, "idListSha256":id_hash(study["cohorts"]["testReserve"][:n]) if n else None,
            "forecastCnyPerPair":float(expected), "remainingCny":float(budget-spent)}


def scenario(study, pilot, budget):
    out = {}
    for term in TERMS:
        r = rates(study,pilot,term)
        spend = r["transfer"]+r["validation"]
        size = affordable(study,budget,spend,r["pair"]) if budget >= spend else 0
        out[term] = {"pairs":size, **(forecast(r,size) if size else {})}
    return out


def one_candidate(study, pilot, budget):
    # The pre-registered two-candidate envelope remains a conservative upper
    # limit on sample size. Live deployment runs only one challenger per block.
    ceiling = scenario(study,pilot,budget)["initial"]["pairs"]
    out = {}
    for term in TERMS:
        r = rates(study,pilot,term)
        r["transfer"] = len(study["cohorts"]["tuning"])*r["pair"]
        spend = r["transfer"]+r["validation"]
        n = min(ceiling,affordable(study,budget,spend,r["pair"])) if budget>=spend else 0
        out[term] = {"pairs":n,**(forecast(r,n) if n else {})}
    return out


def deployment(study, pilot):
    return {"status":"future stages only, subject to funding and validation",
            "envelopeSha256":digest(PATH), "studySha256":digest(STUDY),
            "paidCandidatesPerBlock":1,"transferQuestionCounts":study["tuning"]["blocks"],
            "validationQuestions":len(study["cohorts"]["validation"]),
            "budgetRule":"Use receipts including retries. Do not exceed the initial-scenario size in budget.json.",
            "adoption":"Scores and charges from the same paid A/C pairs only. No prototype or replay scores.",
            "budgets":{str(b):one_candidate(study,pilot,D(b)) for b in (30,40,50)},
            "fixed160Cny":{k:money(196*rates(study,pilot,k)["pair"]) for k in TERMS}}


def projections(study, pilot):
    costs = {k:rates(study,pilot,k) for k in TERMS}
    rows = {}
    for n in study["confirmation"]["allowedSizes"]:
        rows[str(n)] = {
            "idListSha256":id_hash(study["cohorts"]["testReserve"][:n]),
            "fees":{k:forecast(v,n) for k,v in costs.items()},
            "power":[{"discordance":d,"gain":g,**power(n,d,g)}
                     for d in (.30, .50) for g in (.10, .15)]}
    return {"status":"planning only, no permission or payment implied",
            "studySha256":digest(STUDY), "analysisSha256":digest(OUT/"analysis.json"),
            "currency":"CNY", "billing":"off-peak Flash model usage only, pilot excluded",
            "tuningModel":"Existing Luna and offline traces for development. Flash for transfer and deployment.",
            "stopsCny":{k:float(v) for k,v in SCREEN_STOPS.items()}, "testCostMultiplier":float(BUFFER),
            "selection":"Before test inputs, largest allowed prefix within remaining funds divided by 1.20 times projected pair rate. Rate is the greater of pilot A+initial and the selected A+C mean over transfer 2 and validation including retries. Cap at the initial scenario size for the funded budget. Zero means do not start.",
            "idHash":"sha256 of newline-terminated UTF-8 IDs in draw order",
            "rates":{k:{key:float(v) for key,v in r.items()} for k,r in costs.items()},
            "budgets":{str(b):scenario(study,pilot,D(b)) for b in (30,40,50)}, "bySize":rows}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--save",action="store_true",help="write or verify public scenarios")
    parser.add_argument("--cny",type=D,default=D(40),help="possible new funding, in CNY")
    args = parser.parse_args()
    need(args.cny.is_finite() and 0 < args.cny <= FEE_LIMIT, "Expected 0 < CNY <= 50")
    study = check_design()
    pilot = read(OUT/"analysis.json")
    if args.save:
        save(PATH,projections(study,pilot))
        save(POLICY,deployment(study,pilot))
    print(json.dumps({"planningOnly":True,"fundingCny":float(args.cny),
                      "estimates":one_candidate(study,pilot,args.cny)},indent=2))


if __name__=="__main__":
    main()
