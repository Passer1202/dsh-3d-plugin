import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().with_name("blind_judge.py")


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class BlindJudgeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.runs = self.root / "runs"
        self.answers = self.root / "answers.jsonl"
        self.packet = self.root / "packet"
        self.output = self.root / "judgments.jsonl"
        self.records = {}
        self.record_paths = {}
        self.labels = {}
        query_ids = ["101", "202", "303"]
        for query, marker in zip(query_ids, ("alpha", "beta", "gamma")):
            self.labels[query] = {
                "query_id": query,
                "query": f"Synthetic question about the {marker} control sample?",
                "answer": f"Reference text for the {marker} control sample.",
            }
        write_jsonl(self.answers, self.labels.values())
        schedule = []
        conditions = ("A", "B", "C")
        for repeat in (1, 2):
            for index, query in enumerate(query_ids):
                for offset in range(len(conditions)):
                    condition = conditions[(index + (offset if repeat == 1 else -offset)) % len(conditions)]
                    trial_id = f"{query}-{condition}-{repeat}"
                    schedule.append({"id": trial_id, "queryId": query, "condition": condition, "repeat": repeat})
                    record = {
                        "trial_id": trial_id,
                        "query_id": query,
                        "condition": condition,
                        "repeat": repeat,
                        "status": "completed",
                        "result": [{"type": "output_text", "output": f"Synthetic final response number {len(schedule)}."}],
                        "metadata": {"trace": "PRIVATE_TRACE_FIXTURE"},
                        "usage": [{"marker": "PRIVATE_USAGE_FIXTURE"}],
                        "tool_call_counts": {"search": 17, "get_document": 29},
                        "session_log": [{"marker": "PRIVATE_SESSION_FIXTURE"}],
                    }
                    path = self.runs / f"repeat-{repeat}" / condition / f"{query}.json"
                    self.records[trial_id] = record
                    self.record_paths[trial_id] = path
                    write_json(path, record)
        self.manifest = self.runs / "manifest.json"
        write_json(self.manifest, {"stage": "formal", "split": {"formal": query_ids}, "schedule": schedule})

    def run_cli(self, *arguments):
        return subprocess.run([sys.executable, str(CLI), *map(str, arguments)], capture_output=True, text=True)

    def prepare(self):
        return self.run_cli("prepare", "--runs", self.runs, "--answers", self.answers,
                            "--output", self.packet, "--shards", 3)

    def read_mapping(self):
        return json.loads((self.packet / "private-map.json").read_text(encoding="utf-8"))["trials"]

    def set_result(self, trial_id, status, result):
        self.records[trial_id].update(status=status, result=result)
        write_json(self.record_paths[trial_id], self.records[trial_id])

    def test_preparation_preserves_blinding_and_question_clusters(self):
        skipped = {"101-A-1", "202-B-2", "303-C-2"}
        self.set_result("101-A-1", "timeout", [{"type": "output_text", "output": "STALE_FINAL_FIXTURE"}])
        self.set_result("202-B-2", "completed", [])
        self.set_result("303-C-2", "completed", [{"type": "output_text", "output": "   "}])
        completed = self.prepare()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(stat.S_IMODE(self.packet.stat().st_mode), 0o700)
        shards = sorted(self.packet.glob("shard-*.jsonl"))
        self.assertEqual([path.name for path in shards], ["shard-01.jsonl", "shard-02.jsonl", "shard-03.jsonl"])
        mapping = self.read_mapping()
        self.assertEqual(set(mapping.values()), set(self.records) - skipped)
        self.assertEqual(len(mapping), len(set(mapping.values())))
        topic_shards = {}
        seen_ids = set()
        for path in shards:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            packet_text = path.read_text(encoding="utf-8")
            for marker in ("PRIVATE_TRACE_FIXTURE", "PRIVATE_USAGE_FIXTURE", "PRIVATE_SESSION_FIXTURE", "STALE_FINAL_FIXTURE", *self.records):
                self.assertNotIn(marker, packet_text)
            for row in read_jsonl(path):
                self.assertEqual(set(row), {"id", "question", "reference_answer", "model_answer"})
                self.assertRegex(row["id"], r"^[0-9a-f]{32}$")
                self.assertNotIn(row["id"], seen_ids)
                seen_ids.add(row["id"])
                trial = self.records[mapping[row["id"]]]
                label = self.labels[trial["query_id"]]
                self.assertEqual(row["question"], label["query"])
                self.assertEqual(row["reference_answer"], label["answer"])
                self.assertEqual(row["model_answer"], trial["result"][-1]["output"])
                topic_shards.setdefault(trial["query_id"], set()).add(path.name)
                self.assertNotIn(row["question"], completed.stdout + completed.stderr)
                self.assertNotIn(row["reference_answer"], completed.stdout + completed.stderr)
                self.assertNotIn(row["model_answer"], completed.stdout + completed.stderr)
        self.assertEqual(seen_ids, set(mapping))
        self.assertEqual(set(topic_shards), set(self.labels))
        self.assertTrue(all(len(paths) == 1 for paths in topic_shards.values()))
        self.assertEqual(stat.S_IMODE((self.packet / "private-map.json").stat().st_mode), 0o600)

    def test_prepare_rejects_missing_run_without_creating_packet(self):
        self.record_paths["101-A-1"].unlink()
        completed = self.prepare()
        self.assertNotEqual(completed.returncode, 0)
        self.assertFalse(self.packet.exists())

    def test_prepare_rejects_identity_mismatch_without_creating_packet(self):
        write_json(self.record_paths["101-A-1"], {**self.records["101-A-1"], "condition": "C"})
        completed = self.prepare()
        self.assertNotEqual(completed.returncode, 0)
        self.assertFalse(self.packet.exists())

    def test_reveal_accepts_repeated_paths_and_globs(self):
        completed = self.prepare()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        mapping = self.read_mapping()
        verdicts = [{"id": item, "correct": index % 2 == 0} for index, item in enumerate(mapping)]
        verdicts[0].update(note="Synthetic decisive evidence.", confidence="high")
        first = self.root / "first.jsonl"
        rest = self.root / "other-shard.jsonl"
        write_jsonl(first, verdicts[:1])
        write_jsonl(rest, verdicts[1:])
        completed = self.run_cli("reveal", "--packet", self.packet, "--verdicts", first,
                                 "--verdicts", self.root / "other-*.jsonl", "--output", self.output)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        output_rows = read_jsonl(self.output)
        self.assertEqual(len(output_rows), len(mapping))
        expected = {}
        for verdict in verdicts:
            trial_id = mapping[verdict["id"]]
            expected[trial_id] = {
                **{key: value for key, value in verdict.items() if key != "id"},
                "trial_id": trial_id,
                "status": "judged",
                "judge_model": "codex-session",
            }
        self.assertEqual({row["trial_id"]: row for row in output_rows}, expected)

    def test_reveal_rejects_bad_coverage_and_non_boolean_decisions(self):
        completed = self.prepare()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        valid = [{"id": item, "correct": True} for item in self.read_mapping()]
        invalid = {
            "missing": valid[1:],
            "duplicate": [*valid, valid[0]],
            "unknown": [*valid, {"id": "0" * 32, "correct": True}],
            "integer": [{**valid[0], "correct": 1}, *valid[1:]],
            "string": [{**valid[0], "correct": "true"}, *valid[1:]],
        }
        for label, rows in invalid.items():
            with self.subTest(label=label):
                verdicts = self.root / f"{label}.jsonl"
                write_jsonl(verdicts, rows)
                completed = self.run_cli("reveal", "--packet", self.packet, "--verdicts", verdicts,
                                         "--output", self.output)
                self.assertNotEqual(completed.returncode, 0)
                self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
