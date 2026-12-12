"""Offline regression tests with fictitious pairs, usage events and votes."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import score


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(score.blind.json_lines(data) if path.suffix == ".jsonl" else json.dumps(data))


class ScoringTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.flash = f = score.candidate(root / "synthetic")
        archive = root / "archive"
        ids = [str(i) for i in range(12)]
        questions = {q: {"query_id": q, "query": f"Q{q}?"} for q in ids}
        write(archive / "questions.jsonl", list(questions.values()))
        qrels = root / "qrels.txt"
        qrels.write_text("".join(f"{q} 0 doc 1\n" for q in ids))
        f.COMMON["QRELS"] = qrels
        blob = hashlib.sha1(f"blob {qrels.stat().st_size}\0".encode() + qrels.read_bytes()).hexdigest()
        # Reuse only the public model settings and protocol constants.
        plan = {**score.read(score.ARCHIVE / "protocol.json"), "cohorts": {"development": ids},
                "excludedQuestionIds": [], "sourceGitBlob": blob, "questionSha256": score.sha(archive / "questions.jsonl")}
        write(archive / "protocol.json", plan)
        config = {**plan["flashSettings"], "detector": {}, "timeoutMs": plan["timeoutMs"],
                  "upstream": {k: plan[k] for k in ("datasetRevision", "indexRevision")}}
        baseline, official, records, requests, schedule = {}, {}, [], [], []
        for q in ids:
            for side in ("A", "C"):
                tid = f"{q}-{side}-1"
                trial = {"id": tid, "queryId": q, "repeat": 1, "condition": side}
                schedule.append(trial)
                event = {"type": "usage", "role": "agent", "inputTokens": 20 if side == "A" else 10,
                         "cachedInputTokens": 0, "outputTokens": 0}
                exhausted = tid == "0-C-1"
                result = Path(f"repeat-1/{side}/{q}.json")
                trace = Path(f"traces/{tid}.jsonl")
                write(f.RUNS / result, {"trial_id": tid, "query_id": q, "condition": side, "repeat": 1,
                      "status": "budget_exhausted" if exhausted else "completed", "usage": [event], "steps": 1,
                      "tool_call_counts": {"search": 0, "get_document": 0}, "retrieved_docids": [],
                      "result": [] if exhausted else [{"type": "output_text", "output": f"output {q}"}]})
                write(f.RUNS / trace, [{"type": "start", "trial": trial, "question": questions[q]["query"]}, event])
                other = archive / "runs" if side == "A" else f.RUNS / "attempts" / tid / "attempt-test"
                for path in (trace, result):
                    (other / path).parent.mkdir(parents=True, exist_ok=True)
                    os.link(f.RUNS / path, other / path)
                if side == "A":
                    baseline[tid] = {"resultSha256": score.sha(f.RUNS / result), "traceSha256": score.sha(f.RUNS / trace)}
                    records.append({"trial_id": tid, "correct": q != "0", "judge_model": "codex-session-double-blind"})
                    official[q] = {"official": {"correct": q != "0", "status": "completed", "steps": 1,
                                   "stepsToCorrectAnswer": 1 if q != "0" else None, "estimatedUsd": 6e-6,
                                   "estimatedWeekendCny": 2e-5, "search": 0, "read": 0}}
                else:
                    requests.append({"id": len(requests) + 1, "startedAtMs": 172800000, "at": 172800010,
                                     "status": 200, "estimatedCny": 1e-5})
        write(f.RUNS / "complete.json", {"recorded": len(schedule)})
        write(f.RUNS / "requests.jsonl", requests)
        manifest = {"stage": "dev", "split": {"source_git_blob": blob, "dev": ids}, "schedule": schedule,
                    "systemPrompt": "test", "questionSha256": plan["questionSha256"], "config": config}
        write(archive / "plan.json", manifest)
        write(archive / "judgments.jsonl", records)
        write(archive / "analysis.json", {"questions": official, "reviewProtocol": {},
              "hashes": {p: score.sha(archive / p) for p in ("plan.json", "questions.jsonl", "judgments.jsonl", "protocol.json")}})
        write(f.HERE / "protocol.json", {**plan, "baseline": baseline, "profile": "synthetic",
              "developmentGate": {"minimumCorrectDelta": 0, "minimumRelativeSaving": .25}})
        manifest.update(confirmationProtocolSha256=score.sha(f.HERE / "protocol.json"),
                        confirmationCohort="development", flashStopCny=1)
        config["detector"]["flashProfile"] = "synthetic"
        write(f.HERE / "plan.json", manifest)
        write(f.RUNS / "manifest.json", {**manifest, "startedAt": "test"})
        mocked = patch.multiple(score, ARCHIVE=archive, ARCHIVE_SHA=score.sha(archive / "analysis.json"))
        mocked.start()
        self.addCleanup(mocked.stop)
        labels = {q: {**r, "answer": "reference"} for q, r in questions.items()}
        previous = {f"{q}-A-1": f"output {q}" for q in ids}
        archived = patch.object(score.source, "checked_inputs", return_value=(None, None, None, labels, previous))
        self.labels = archived.start()
        self.addCleanup(archived.stop)

    def test_verify_before_grading(self):
        f = self.flash
        marker = f.RUNS / "complete.json"
        write(marker, {"recorded": 23})
        with self.assertRaisesRegex(ValueError, "Completion marker"):
            score.checked_inputs(f)
        write(marker, {"recorded": 24})
        ledger = f.RUNS / "requests.jsonl"
        good = score.lines(ledger)
        write(ledger, [{**r, "estimatedCny": 2e-5} for r in good])
        with self.assertRaisesRegex(ValueError, "HTTP charges"):
            score.checked_inputs(f)
        write(ledger, good)
        trace = f.RUNS / "traces/0-A-1.jsonl"
        trace.write_bytes(trace.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "Archived A"):
            score.checked_inputs(f)
        self.labels.assert_not_called()

    def test_private_reviews_and_assessment(self):
        f = self.flash
        plan, manifest, billing, refs, answers, old, history = score.checked_inputs(f)
        with redirect_stdout(io.StringIO()):
            score.review(f, answers, refs, old, False)
            shard = f.PACKET / "shard-02.jsonl"
            write(shard, [])
            with self.assertRaisesRegex(ValueError, "one anonymous shard"):
                score.review(f, answers, refs, old, True)
            shard.unlink()
            seen = set()
            for name in ("review-1", "review-2", "adjudicated"):
                path = f.REVIEWS / name
                if name == "adjudicated":
                    with self.assertRaisesRegex(ValueError, "Prepared 1 disputed"):
                        score.review(f, answers, refs, old, True)
                rows = score.lines(path / "input.jsonl")
                self.assertEqual(len(rows), 1 if name == "adjudicated" else 11)
                self.assertTrue(all(set(r) == {"id", "question", "model_answer", "reference_answer"} for r in rows))
                self.assertTrue(seen.isdisjoint(r["id"] for r in rows))
                seen.update(r["id"] for r in rows)
                votes = [{"id": r["id"], "correct": name != "review-2" or i != 0} for i, r in enumerate(rows)]
                write(path / "votes.jsonl", votes)
            votes = score.review(f, answers, refs, old, True)
            write(f.HERE / "judgments.jsonl", list(votes.values()))
            rows = f.metrics("node", plan, manifest, answers, votes)
            score.summarize(f, plan, rows, billing, votes, old, history)
        result = score.read(f.HERE / "analysis.json")
        self.assertTrue(result["developmentGatePassed"])
        self.assertEqual(result["adjudications"], 1)
        self.assertEqual(result["results"]["candidate"]["budgetExhausted"], 1)
        self.assertEqual(result["candidateVsOfficial"]["cost"]["relativeSavingInterval95"], [.5, .5])
        self.assertEqual(result["billing"]["incrementalWeekendCny"], .00012)
        self.assertEqual(result["results"]["official"]["byRole"]["agent"]["inputTokens"], 240)
        self.assertNotIn("output 0", json.dumps(result))

    def test_charged_retry_is_incremental(self):
        runs = self.flash.RUNS
        retry = runs / "attempts/1-C-1/attempt-retry"
        trace = Path("traces/1-C-1.jsonl")
        events = score.lines(runs / trace)
        events[1]["role"] = "checker"
        write(retry / trace, events)
        record = Path("repeat-1/C/1.json")
        write(retry / record, {**score.read(runs / record), "status": "failed", "result": [], "usage": events[1:]})
        ledger = runs / "requests.jsonl"
        requests = score.lines(ledger)
        with self.assertRaisesRegex(ValueError, "HTTP charges"):
            score.checked_inputs(self.flash)
        self.labels.assert_not_called()
        write(ledger, requests + [{**requests[0], "id": 13}])
        billing = score.checked_inputs(self.flash)[2]
        self.assertEqual(billing["trialRetries"], 1)
        self.assertEqual(billing["discardedAttempts"]["checkerRequests"], 1)
        self.assertEqual(billing["incrementalWeekendCny"], .00013)
        self.assertEqual(billing["published"]["observedWeekendCny"], .00012)

    def test_in_flight_only(self):
        rows = [{"at": 10, "startedAtMs": 1, "estimatedCny": 1}, {"at": 12, "startedAtMs": 9, "estimatedCny": .2}]
        self.assertEqual(score.check_budget(rows, 1)["incrementalWeekendCny"], 1.2)
        rows[1]["startedAtMs"] = 11
        with self.assertRaisesRegex(ValueError, "threshold"):
            score.check_budget(rows, 1)


if __name__ == "__main__":
    unittest.main()
