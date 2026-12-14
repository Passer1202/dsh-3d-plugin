"""After grading, check how often a notice could point to a labelled source.

Never used by the plugin. Reads only sealed candidate traces and scoped qrels.
No questions, answers, labels, document identifiers or mappings in the output.
"""
from argparse import ArgumentParser
from collections import Counter

from economy import (EVAL, STAGES, digest, evidence_path, lines, need, read, save,
                     scoped_evidence, trace_for, upstream)
from rounds import closed_records


def inspect(events, labels, summary):
    """Use only previously returned, still unopened search hits at each notice."""
    found, opened, offered = set(), set(), set()
    reads, points = [], []
    pending = None
    for event in events:
        kind = event["type"]
        if kind == "usage":
            need(pending is None, "Undelivered advice")
            reads.append(set())
        elif kind == "tool" and not event.get("error"):
            if event["tool"] == "search":
                found.update(hit["docid"] for hit in event["result"])
            elif event["tool"] == "get_document" and event.get("result"):
                doc = event["result"]["docid"]
                reads[-1].add(doc)
                opened.add(doc)
        elif kind == "detection" and event.get("reminder"):
            need(pending is None and reads, "Missing decision boundary")
            pending = event
        elif kind == "reminder":
            need(pending and pending["reminder"]["message"] == event["message"], "Missing delivered advice")
            ids = pending["candidate"]["unopened"]
            eligible = found - opened
            need(len(set(ids)) == len(ids) <= 8 and set(ids) <= eligible - offered, "Ineligible suggested document")
            points.append((len(reads), eligible & labels, set(ids) & labels))
            offered.update(ids)
            pending = None
    need(pending is None and len(reads) == summary["requests"] and len(points) == summary["reminders"]
         and len(opened & labels) == summary["openedEvidence"]
         and len((found | opened) & labels) == summary["retrieved"], "Incomplete trace")
    counts = Counter(delivered=len(points))
    for index, available, shown in points:
        need(index < len(reads), "Notice without a subsequent decision")
        counts["available"] += bool(available)
        counts["shown"] += bool(shown)
        counts["readWithinTwo"] += any(shown & r for r in reads[index:index + 2])
        counts["readLaterOrWithinTwo"] += any(shown & r for r in reads[index:])
    gap = None
    if not summary["correct"] and summary["retrieved"] and not summary["openedEvidence"]:
        if counts["shown"]:
            gap = "offered"
        elif counts["available"]:
            gap = "availableButNotOffered"
        elif points:
            gap = "retrievedAfterLastNotice"
        else:
            gap = "noNotice"
    return counts, gap


KEYS = ("delivered", "available", "shown", "readLaterOrWithinTwo", "readWithinTwo")
GAPS = ("offered", "availableButNotOffered", "retrievedAfterLastNotice", "noNotice")


def validate(stage, out, diag, actions):
    folder = STAGES / stage
    need(out["stage"] == stage and out["providerRequests"] == 0 and
         out["diagnosticsSha256"] == digest(folder / "diagnostics.json")
         and out["actionsSha256"] == digest(folder / "notice-effects.json"), "Unbound reading analysis")
    n = out["notices"]
    q = out["questions"]
    for unit, data in (("notices", n), ("questions", q)):
        limits = actions[unit]
        values = [data[k] for k in KEYS]
        need(set(data) == set(KEYS) and all(type(k) is int and k >= 0 for k in values)
             and values == sorted(values, reverse=True) and data["delivered"] == limits["delivered"]
             and data["shown"] <= limits["withUnopened"]
             and data["readWithinTwo"] <= limits["readSuggestionWithinTwo"], "Invalid reading counts")
    need(all(q[k] <= n[k] <= 2*q[k] for k in KEYS), "More than two notices per question")
    missed = sum(not r["correct"] and bool(r["retrieved"]) and not r["openedEvidence"]
                 for r in (pair["candidate"] for pair in diag["questions"].values()))
    gaps = out["retrievedButNeverOpenedOnErrors"]
    need(set(gaps) == set(GAPS) and all(type(x) is int and x >= 0 for x in gaps.values())
         and sum(gaps.values()) == missed and gaps["offered"] <= q["shown"] - q["readLaterOrWithinTwo"]
         and gaps["availableButNotOffered"] <= q["available"] - q["shown"]
         and gaps["retrievedAfterLastNotice"] <= q["delivered"] - q["available"]
         and gaps["noNotice"] <= len(diag["questions"]) - q["delivered"], "Wrong gap partition")


def collect(stage):
    folder = STAGES / stage
    bill, diag = closed_records(folder)
    plan = read(folder / "plan.json")
    actions = read(folder / "notice-effects.json")
    runs = folder / "runs"
    need(not (runs / ".runner-active").exists() and
         read(runs / "complete.json")["recorded"] == len(plan["schedule"]) and
         actions["closureSha256"] == digest(folder / "closure.json")
         and actions["stage"] == stage and diag["profile"] == "contrast", "Not a sealed contrast batch")
    expected = {a["trial"]: a for a in bill["attempts"] if a["published"]}
    trials = [t for t in plan["schedule"] if t["condition"] == "C"]
    need(len(trials) == len(diag["questions"]) and
         {t["queryId"] for t in trials} == diag["questions"].keys(), "Unmatched candidate trials")
    labels = scoped_evidence(evidence_path(upstream(), read(EVAL / "split.json")), diag["questions"])
    points, questions, missed = Counter(), Counter(), Counter()
    for trial in trials:
        q = trial["queryId"]
        trace = trace_for(runs, trial)
        need(digest(trace) == expected[trial["id"]]["traceSha256"], "Unsealed observations")
        counts, gap = inspect(lines(trace), labels[q], diag["questions"][q]["candidate"])
        points.update(counts)
        questions.update(k for k in KEYS if counts[k])
        if gap:
            missed[gap] += 1
    result = {"stage": stage, "providerRequests": 0, "diagnosticsSha256": digest(folder / "diagnostics.json"),
              "actionsSha256": digest(folder / "notice-effects.json"),
              "scope": "Exploratory post-grading diagnostic for C. Available means previously returned by search "
                       "and unopened, including earlier suggestions. Shown and read refer to the same labelled "
                       "document ID. Questions count any qualifying event once. No causal effect is estimated.",
              "notices": {k: points[k] for k in KEYS}, "questions": {k: questions[k] for k in KEYS},
              "retrievedButNeverOpenedOnErrors": {k: missed[k] for k in GAPS}}
    validate(stage, result, diag, actions)
    save(folder / "reading-opportunities.json", result)
    print(stage, result["notices"], result["questions"], result["retrievedButNeverOpenedOnErrors"])


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["screen1", "confirmation"])
    collect(parser.parse_args().stage)
