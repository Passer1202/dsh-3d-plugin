"""Describe paired outcomes after independent grading without exporting any text."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import fmean

HERE = Path(__file__).resolve().parent


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def diagnose(root):
    analysis = json.loads((root / "analysis.json").read_bytes())
    for name, expected in analysis["hashes"].items():
        if digest(root / name) != expected:
            raise ValueError("Changed scoring input " + name)
    data = json.loads((root / "metrics.json").read_bytes())
    requests = list(map(json.loads, (root / "runs/requests.jsonl").read_bytes().splitlines()))
    summary = {"requestSpanMs": max(r["at"] for r in requests) - min(r["startedAtMs"] for r in requests),
               "maxConcurrent": max(r["activeAtStart"] for r in requests),
               "cheaperPairs": sum(q["official"]["estimatedWeekendCny"] > q["candidate"]["estimatedWeekendCny"]
                                   for q in analysis["questions"].values())}
    details = {q: {} for q in analysis["questions"]}
    for side, name in [("A", "official"), ("C", "candidate")]:
        rows = [row for row in data["rows"] if row["condition"] == side]
        for r in rows:
            path = root / "runs/traces" / (r["id"] + ".jsonl")
            reminders, reads, after_repeat = [], [], set()
            step = 0
            with path.open() as log:
                for event in map(json.loads, log):
                    if event["type"] == "usage" and event["role"] == "agent":
                        step += 1
                    if event["type"] == "reminder":
                        reminders.append(step)
                    if event["type"] == "tool" and event["tool"] == "get_document" and event.get("result"):
                        if event["result"]["docid"] in reads:
                            after_repeat.add(step + 1)
                        reads.append(event["result"]["docid"])
            if step != r["steps"]:
                raise ValueError("Inconsistent step count")
            def charges(select):
                calls = [u for u in r["observedUsage"] if u["role"] == "agent"]
                return round(sum((u["inputTokens"] - 0.98 * u["cachedInputTokens"] + 4 * u["outputTokens"]) / 1e6
                                 for i, u in enumerate(calls, 1) if select(i)), 12)
            original = analysis["questions"][r["queryId"]]["official"]["steps"]
            details[r["queryId"]][name] = {"traceSha256": digest(path), "reminderSteps": reminders,
                                           "afterRepeatReadCny": charges(after_repeat.__contains__),
                                           "beyondOfficialStepsCny": charges(lambda i: i > original),
                                           "repeatReads": len(reads) - len(set(reads)), "evidenceRecall": r["recall"]}
        usage = [u for r in rows for u in r["observedUsage"]]
        starts = sum(r["observedUsage"][0]["cachedInputTokens"] for r in rows)
        cached = sum(u["cachedInputTokens"] for u in usage)
        cost = analysis["results"][name]["usage"]["observedWeekendCny"]
        correct = [r for r in rows if r["correct"]]
        summary[name] = {"meanSteps": fmean(r["steps"] for r in rows),
                         "meanStepsCorrect": fmean(r["steps"] for r in correct) if correct else None,
                         "meanEvidenceRecall": fmean(r["recall"] for r in rows),
                         "zeroEvidence": sum(r["recall"] == 0 for r in rows),
                         "reminders": sum(len(d[name]["reminderSteps"]) for d in details.values()),
                         "repeatReads": sum(d[name]["repeatReads"] for d in details.values()),
                         "afterRepeatReadCny": round(sum(d[name]["afterRepeatReadCny"] for d in details.values()), 12),
                         "beyondOfficialStepsCny": round(sum(d[name]["beyondOfficialStepsCny"] for d in details.values()), 12),
                         "firstCallUncachedCny": round(cost + starts * 0.98 / 1e6, 12),
                         "allCallsUncachedCny": round(cost + cached * 0.98 / 1e6, 12)}
    result = {"analysisSha256": digest(root / "analysis.json"), "summary": summary, "questions": details}
    text = json.dumps(result, indent=2, allow_nan=False) + "\n"
    dest = root / "diagnostics.json"
    if dest.exists() and dest.read_text() != text:
        raise ValueError("Diagnostic records changed")
    dest.write_text(text)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile")
    diagnose(HERE / parser.parse_args().profile)
