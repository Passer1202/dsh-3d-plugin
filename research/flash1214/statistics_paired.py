"""Matched accuracy and cost statistics. Keep tests and resampling at question level."""
from functools import lru_cache
from math import comb, fsum, isclose
import random
from statistics import fmean

from study import CRITERIA, need
from confirmation import exact_mcnemar


def exact_lower(successes, total, alpha):
    """One-sided Clopper-Pearson lower bound via inversion of a binomial tail."""
    if not successes:
        return 0.0
    lo, hi = 0.0, 1.0
    coefficients = [(i,comb(total,i)) for i in range(successes,total+1)]
    for _ in range(60):
        p = (lo+hi)/2
        tail = fsum(c*p**i*(1-p)**(total-i) for i,c in coefficients)
        if tail < alpha:
            lo = p
        else:
            hi = p
    return lo


def accuracy_bound(wins, losses, n):
    # Bonferroni simultaneous one-sided bounds for the two discordant cells.
    # Does not assume that these two multinomial counts are independent.
    need(0<=wins and 0<=losses and wins+losses<=n and n>0,"Invalid discordance counts")
    return exact_lower(wins,n,.025) + exact_lower(n-losses,n,.025) - 1


def interval(samples, confidence=.95):
    samples = sorted(samples)
    alpha = (1-confidence)/2
    return [samples[int(p*(len(samples)-1))] for p in (alpha, 1-alpha)]


def matched(rows, label):
    need(len(rows)>1, "Need independent question pairs")
    base = [r["official"] for r in rows.values()]
    candidate = [r[label] for r in rows.values()]
    wins, losses, pairs = [], [], []
    for q, a, b in zip(rows, base, candidate):
        need(all(type(r["correct"]) is bool and r["cny"]>0 for r in (a,b)), "Unknown outcome")
        if a["correct"] and not b["correct"]:
            losses.append(q)
        if b["correct"] and not a["correct"]:
            wins.append(q)
        pairs.append((a["cny"],b["cny"]))
    n = len(pairs)
    rng = random.Random(CRITERIA["bootstrapSeed"])
    differences, savings = [], []
    for _ in range(CRITERIA["bootstrapDraws"]):
        aa,bb = zip(*rng.choices(pairs,k=n))
        cost_a, cost_b = fsum(aa), fsum(bb)
        differences.append((cost_b-cost_a)/n)
        savings.append(1-cost_b/cost_a)
    p = exact_mcnemar(len(wins),len(losses))
    gain = (len(wins)-len(losses))/n
    saving = 1-fsum(b for _,b in pairs)/fsum(a for a,_ in pairs)
    enough = saving>=.25 or isclose(saving,.25,abs_tol=1e-12,rel_tol=0)
    bound = accuracy_bound(len(wins),len(losses),n)
    diff_ci = interval(differences)
    return {"n":n, "wins":wins, "losses":losses, "gain":gain, "twoSidedMcNemarP":p,
            "accuracyOneSided95Lower":bound, "relativeSaving":saving, "relativeSaving95":interval(savings),
            "meanCnyDifference95":diff_ci, "cheaper":sum(b<a for a,b in pairs),
            "screenOnly":gain>=0 and enough,
            "costCriterion":enough and diff_ci[1]<0}


def arm(rows):
    n = len(rows)
    fields = ("requests","search","read","reminders","inputTokens","cachedInputTokens","outputTokens",
              "recovery","followup","autoSearch","autoRead","focused")
    correct = [r for r in rows if r["correct"]]
    total = round(fsum(r["cny"] for r in rows),8)
    totals = {k:sum(r[k] for r in rows) for k in fields}
    return {"n":n,"correct":len(correct),"accuracy":len(correct)/n, "cny":total,"cnyPerQuestion":total/n,
            "cnyPerSuccess":total/len(correct) if correct else None,
            "meanDecisionsCorrect":fmean(r["requests"] for r in correct) if correct else None,
            "tools":totals["search"]+totals["read"],"meanRecall":fmean(r["retrieved"]/r["relevant"] for r in rows),
            "zeroHit":sum(not r["retrieved"] for r in rows),
            "meanSeconds":fmean(r["elapsedMs"] for r in rows)/1000 if all(r["elapsedMs"] is not None for r in rows) else None,
            "uncachedCny":round(total+.98*totals["cachedInputTokens"]/1e6,8),**totals}


@lru_cache(None)
def critical_wins(discordant):
    """Smallest wins count achieving positive direction and two-sided p <= 0.05."""
    tail, minimum = 0, discordant+1
    for losses in range(discordant//2+1):
        tail += comb(discordant,losses)
        if 40*tail > 2**discordant:
            break
        minimum = discordant-losses
    return minimum


@lru_cache(None)
def power(n, discordance, gain):
    """Probability of a significant net win and of also meeting a 10pp point threshold."""
    need(0 < gain <= discordance <= 1 and n>=1,"Invalid power scenario")
    win_given_disagreement = (1+gain/discordance)/2
    significant = joint = 0.
    for d in range(n+1):
        mass = comb(n,d)*discordance**d*(1-discordance)**(n-d)
        for w in range(critical_wins(d),d+1):
            p = mass*comb(d,w)*win_given_disagreement**w*(1-win_given_disagreement)**(d-w)
            significant += p
            if (2*w-d)*10>=n:
                joint += p
    return {"pSignificantGain":round(significant,6),"pAlsoGainTenPoints":round(joint,6)}
