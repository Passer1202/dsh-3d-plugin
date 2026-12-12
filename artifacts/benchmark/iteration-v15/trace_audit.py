"""Summarize the completed private traces without exporting text or source IDs."""
from hashlib import sha256
import json
from statistics import fmean, median

from freeze import HERE, ROOT, check_inputs, require, save
from prepare import evidence_path


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def phase():
    return dict(steps=0, inputTokens=0, cachedInputTokens=0, outputTokens=0, search=0, read=0,
                pivot=0, preview=0, focused=0, newHits=0, newReads=0)


def trial(qid, side, row, diag, evidence):
    runs = HERE / "runs"
    result = runs / "repeat-1" / side / (qid + ".json")
    raw = json.loads(result.read_bytes())
    trace = runs / "traces" / f"{qid}-{side}-1.jsonl"
    require(digest(trace) == diag["traceSha256"], "Trace changed")
    phases = {"initial": phase()}
    part = phases["initial"]
    seen, opened = set(), set()
    steps = 0
    for e in map(json.loads, trace.read_bytes().splitlines()):
        kind = e["type"]
        if kind in ("recovery_start", "followup_start"):
            name = kind.split("_")[0]
            require(e["previousSteps"] == steps and name not in phases, "Invalid phase boundary")
            part = phases[name] = phase()
        elif kind == "usage":
            steps += 1
            part["steps"] += 1
            for key in ("inputTokens", "cachedInputTokens", "outputTokens"):
                part[key] += e[key]
        elif kind == "tool":
            require(not e.get("error") and e["tool"] in ("search", "get_document"), "Unexpected tool result")
            source = e.get("source")
            if source:
                require(source in ("pivot", "preview", "focused"), "Unknown automatic tool")
                part[source] += 1
            search = e["tool"] == "search"
            part["search" if search else "read"] += 1
            hits = {r["docid"] for r in (e["result"] if search else [e["result"]])} & evidence
            part["newHits"] += len(hits - seen)
            seen.update(hits)
            if not search and e["result"].get("text"):
                part["newReads"] += len(hits - opened)
                opened.update(hits)
    for field in ("steps", "search", "read"):
        require(sum(p[field] for p in phases.values()) == row[field], "Counts differ from scorecard")
    require(len(seen) / len(evidence) == diag["evidenceRecall"], "Mismatch in evidence coverage")
    require(raw["steps"] == steps and raw["elapsed_ms"] > 0, "Missing timing")
    return {"resultSha256": digest(result), "elapsedMs": raw["elapsed_ms"], "phases": phases}


def main():
    analysis = json.loads((HERE / "analysis.json").read_bytes())
    diagnostics = json.loads((HERE / "diagnostics.json").read_bytes())
    for name, value in analysis["hashes"].items():
        require(digest(HERE / name) == value, "Changed scoring material")
    _, questions, upstream = check_inputs()
    evidence = {q: set() for q in questions}
    split = json.loads((ROOT / "evaluation/split.json").read_bytes())
    for line in evidence_path(upstream, split).read_text().splitlines():
        q, _, doc, rel = line.split()
        if q in evidence and float(rel) > 0:
            evidence[q].add(doc)
    pairs = {q: {"referenceCount": len(docs)} for q, docs in evidence.items()}
    summary = {}
    for side, label in (("A", "official"), ("C", "candidate")):
        for q, pair in pairs.items():
            pair[label] = trial(q, side, analysis["questions"][q][label], diagnostics["questions"][q][label], evidence[q])
        stages = [p[label]["phases"] for p in pairs.values()]
        times = [p[label]["elapsedMs"] for p in pairs.values()]
        summary[label] = {"meanMs": fmean(times), "medianMs": median(times), "maxMs": max(times),
                          "phases": {k: sum(k in s for s in stages) for k in ("initial", "recovery", "followup")},
                          "automatic": {k: sum(v[k] for s in stages for v in s.values())
                                        for k in ("pivot", "preview", "focused")}}
    save("trace-summary.json", {"analysisSha256": digest(HERE / "analysis.json"),
                                "referencesSha256": digest(HERE / "references.jsonl"),
                                "summary": summary, "questions": pairs})
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
