import hashlib
import io
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import confirmation
from confirmation import CRITERIA, accuracy_power, assess, exact_mcnemar, load_protocol


class ConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.ids = [str(i) for i in range(10)]
        self.plan = {"maxSteps": 100, "cohorts": {"development": self.ids, "confirmation": self.ids}}
        self.rows = [
            {
                "id": f"{qid}-{side}-1", "queryId": qid, "condition": side, "repeat": 1,
                "status": "completed", "correct": side == "C", "steps": 20,
                "estimatedUsd": 0.10 if side == "A" else 0.09,
            }
            for qid in self.ids
            for side in ("A", "C")
        ]

    def test_accuracy_and_cost_pass_together_on_confirmation_only(self):
        result = assess(self.rows, self.plan, "confirmation")
        self.assertTrue(result["confirmatorySuccess"])
        self.assertEqual(result["accuracy"]["winQuestionIds"], self.ids)
        self.assertEqual(result["accuracy"]["exactMcNemarTwoSidedP"], 2 / 2**10)
        self.assertEqual(result["accuracy"]["correctAnswerSteps"]["C"], dict.fromkeys(self.ids, 20))
        self.assertAlmostEqual(result["cost"]["relativeSaving"], 0.10)
        self.assertLess(result["cost"]["candidateMinusBaselineUsdInterval95"][1], 0)
        self.assertFalse(assess(self.rows, self.plan, "development")["confirmatorySuccess"])

    def test_missing_cost_blocks_confirmation_but_keeps_accuracy(self):
        self.rows[-1]["estimatedUsd"] = None
        result = assess(self.rows, self.plan, "confirmation")
        self.assertEqual(result["cost"]["pairedQuestions"], 9)
        self.assertEqual(result["cost"]["missingCostQuestionIds"], [self.ids[-1]])
        self.assertTrue(result["accuracy"]["criterionMet"])
        self.assertFalse(result["confirmatorySuccess"])

    def test_exhaustion_is_a_loss_and_transport_is_unresolved(self):
        self.rows[1].update(status="budget_exhausted", correct=False)
        self.rows[3].update(status="timeout", correct=False)
        result = assess(self.rows, self.plan, "confirmation")
        self.assertEqual(result["accuracy"]["pairedQuestions"], 9)
        self.assertEqual(result["accuracy"]["candidateCorrect"], 8)
        self.assertEqual(result["accuracy"]["unresolvedQuestionIds"], [self.ids[1]])
        self.assertFalse(result["confirmatorySuccess"])

    def test_missing_or_duplicate_rows_cannot_change_denominator(self):
        with self.assertRaisesRegex(ValueError, "frozen paired schedule"):
            assess(self.rows[:-1], self.plan, "confirmation")
        duplicate = self.rows[:-1] + [self.rows[-2]]
        with self.assertRaisesRegex(ValueError, "frozen paired schedule"):
            assess(duplicate, self.plan, "confirmation")

    def test_exact_test_and_study_power(self):
        self.assertEqual(exact_mcnemar(0, 0), 1)
        self.assertEqual(exact_mcnemar(1, 0), 1)
        self.assertEqual(exact_mcnemar(6, 0), 0.03125)
        self.assertAlmostEqual(accuracy_power(80, 0.30, 0.15), 0.6341671214)

    def test_development_only_protocol_cannot_be_used_for_confirmation(self):
        plan = {
            "version": 1, "developmentOnly": True, "groups": ["A", "C"], "criteria": CRITERIA,
            "model": "gpt-6-luna", "maxSteps": 100, "timeoutMs": 900_000,
            "cohorts": {"development": self.ids}, "excludedQuestionIds": [],
        }
        with TemporaryDirectory() as directory:
            path = Path(directory) / "protocol.json"
            path.write_text(json.dumps(plan))
            self.assertEqual(load_protocol(path, "development"), plan)
            with self.assertRaisesRegex(ValueError, "development-only"):
                load_protocol(path, "confirmation")
            plan["cohorts"]["confirmation"] = ["100", "101"]
            path.write_text(json.dumps(plan))
            with self.assertRaisesRegex(ValueError, "development-only"):
                load_protocol(path, "development")


class FreezeTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        identity = {"model": "deepseek-flash", "baseUrl": "https://api.deepseek.com",
                    "documentedVersion": "DeepSeek-V4.1-Flash-1017"}
        self.config = {
            "upstream": {"datasetRevision": "data", "indexRevision": "index"},
            "agent": {**identity, "provider": "deepseek", "thinking": "disabled", "maxSteps": 100,
                      "maxParallelToolCalls": 3, "maxTokens": 2048},
            "checker": {**identity, "timeoutMs": 25000, "maxOutputTokens": 500,
                        "requestOptions": {"thinking": {"type": "disabled"}, "temperature": 0}},
            "pricingUsdPerMillion": {role: {"input": 0.3, "cachedInput": 0.006, "output": 1.2}
                                     for role in ("agent", "checker")},
            "timeoutMs": 300_000,
        }
        confirmation.write_json(self.root / "split.json", {
            "dev": [], "formal": [], "replay_pool": [], "source_git_blob": "blob", "source": "ids",
        })
        (self.root / "ids").write_text("1\n2\n3\n4\n")

    def freeze(self, *options):
        self.protocol = self.root / ("-".join(options) or "default")
        (self.root / "config.json").write_text(json.dumps(self.config))
        argv = ["confirmation", "--benchmark", str(self.root), "freeze", "--output", str(self.protocol),
                "--development-count", "2", "--confirmation-count", "2", *options]
        with patch("sys.argv", argv), patch("sys.stdout", new_callable=io.StringIO), \
                patch.object(confirmation, "HERE", self.root), patch.object(confirmation, "verify_split"), \
                patch.object(confirmation, "checked_upstream", return_value=self.root):
            confirmation.main()
        return load_protocol(self.protocol)

    def test_flash_preserves_cohorts_limits_and_decision_rules(self):
        luna = self.freeze()
        self.assertEqual(luna, self.freeze("--provider", "openai"))
        self.assertEqual(luna["model"], "gpt-6-luna")
        self.assertNotIn("flashSettings", luna)
        flash = self.freeze("--provider", "deepseek")
        expected = {key: self.config[key] for key in ("agent", "checker", "pricingUsdPerMillion")}
        self.assertEqual(flash, {**luna, "model": "deepseek-flash", "flashSettings": expected})
        self.assertEqual((flash["maxSteps"], flash["timeoutMs"]), (100, 900_000))

    def test_freeze_flash_profile_without_changing_the_cohorts_or_reusing_answers(self):
        original = self.freeze("--provider", "deepseek")
        selected = self.freeze("--provider", "deepseek", "--flash-profile", "split-fast")
        self.assertEqual(selected, {**original, "profile":"split-fast"})
        with self.assertRaises(SystemExit), patch("sys.stderr", new_callable=io.StringIO):
            self.freeze("--flash-profile", "split-fast")

    def test_release_must_match_both_roles_and_allow_historical_records(self):
        old = deepcopy(confirmation.flash_settings(self.config))
        self.config["agent"]["documentedVersion"] = "DeepSeek-V4.1-Flash-1214"
        with self.assertRaises(ValueError):
            confirmation.flash_settings(self.config)
        self.config["checker"]["documentedVersion"] = "DeepSeek-V4.1-Flash-1214"
        self.assertEqual(confirmation.flash_settings(self.config)["agent"]["documentedVersion"],
                         "DeepSeek-V4.1-Flash-1214")
        self.assertEqual(confirmation.flash_settings(old)["agent"]["documentedVersion"],
                         "DeepSeek-V4.1-Flash-1017")

    def test_invalid_flash_settings_rejected_at_freeze_and_load(self):
        plan = self.freeze("--provider", "deepseek")
        for section, change in (
            ("agent", {"baseUrl": "https://api.deepseek.com.invalid"}),
            ("checker", {"baseUrl": "http://api.deepseek.com"}),
            ("agent", {"provider": "openai"}),
            ("checker", {"model": "gpt-6-luna"}),
            ("checker", {"documentedVersion": "other"}),
            ("agent", {"maxSteps": 101}),
            ("agent", {"apiKey": "synthetic"}),
            ("pricingUsdPerMillion", {"checker": {"input": 0.1, "cachedInput": 0.002, "output": 0.4}}),
        ):
            with self.subTest(section=section, change=change), patch.dict(self.config[section], change), \
                    patch("sys.stderr", new_callable=io.StringIO) as err:
                with self.assertRaises(SystemExit):
                    self.freeze("--provider", "deepseek")
                self.assertIn("Invalid Flash", err.getvalue())
                changed = deepcopy(plan)
                changed["flashSettings"][section].update(change)
                self.protocol.write_text(json.dumps(changed))
                with self.assertRaisesRegex(ValueError, "Invalid Flash"):
                    load_protocol(self.protocol)
        for change in ({"model": "gpt-6-luna"}, {"provider": "openai"}, {"flashSettings": None},
                       {"timeoutMs": 300_000}, {"maxSteps": 101}):
            self.protocol.write_text(json.dumps({**plan, **change}))
            with self.subTest(change=change), self.assertRaises(ValueError):
                load_protocol(self.protocol)

    def test_manifest_must_match_all_frozen_flash_settings(self):
        plan = self.freeze("--provider", "deepseek")
        schedule = [{"id": f"{qid}-{side}-1", "queryId": qid, "condition": side, "repeat": 1}
                    for qid in plan["cohorts"]["development"] for side in ("A", "C")]
        manifest = {
            "confirmationProtocolSha256": hashlib.sha256(self.protocol.read_bytes()).hexdigest(),
            "confirmationCohort": "development", "split": {"source_git_blob": "blob"}, "schedule": schedule,
            "config": {**self.config, "timeoutMs": 900_000},
        }

        def verify():
            (self.root / "manifest.json").write_text(json.dumps(manifest))
            return confirmation.verify_manifest(self.root, self.protocol, plan, "development")

        self.assertEqual(verify(), manifest)
        with patch.dict(manifest["config"], {"detector":{"flashProfile":"split-fast"}}), self.assertRaises(ValueError):
            verify()
        for section, change in (("agent", {"maxTokens": 4096}), ("checker", {"maxOutputTokens": 800}),
                                ("pricingUsdPerMillion", {"agent": confirmation.LUNA_RATES})):
            with self.subTest(section=section), patch.dict(manifest["config"][section], change), self.assertRaises(ValueError):
                verify()


class CompletionTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.protocol = self.root / "protocol.json"
        self.marker = self.root / "complete.json"
        self.plan = {
            "version": 1, "groups": ["A", "C"], "criteria": CRITERIA, "excludedQuestionIds": [],
            "cohorts": {"development": ["1", "2"], "confirmation": ["3", "4"]},
            "model": "gpt-6-luna", "maxSteps": 100, "timeoutMs": 900_000,
            "datasetRevision": "data", "indexRevision": "index", "sourceGitBlob": "blob",
        }
        confirmation.write_json(self.protocol, self.plan)
        schedule = [{"id": f"{qid}-{side}-1", "queryId": qid, "condition": side, "repeat": 1}
                    for qid in ("1", "2") for side in ("A", "C")]
        pricing = dict.fromkeys(("agent", "checker"), confirmation.LUNA_RATES)
        identity = {"provider": "openai", "model": "gpt-6-luna", "baseUrl": "https://api.openai.com/v1"}
        config = {
            "agent": {**identity, "maxSteps": 100}, "checker": identity, "timeoutMs": 900_000,
            "upstream": {"datasetRevision": "data", "indexRevision": "index"}, "pricingUsdPerMillion": pricing,
        }
        confirmation.write_json(self.root / "config.json", config)
        manifest = self.root / "manifest.json"
        confirmation.write_json(manifest, {
            "stage": "dev", "split": {"dev": ["1", "2"], "source_git_blob": "blob"}, "schedule": schedule,
            "confirmationProtocolSha256": hashlib.sha256(self.protocol.read_bytes()).hexdigest(),
            "confirmationCohort": "development", "config": config,
        })
        self.metrics = {"runManifestSha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                        "pricingUsdPerMillion": pricing, "rows": []}
        for trial in schedule:
            qid, side = trial["queryId"], trial["condition"]
            exhausted = trial == schedule[0]
            status = "budget_exhausted" if exhausted else "completed"
            self.record = {
                "trial_id": trial["id"], "query_id": qid, "condition": side, "repeat": 1,
                "steps": 10, "usage": [], "status": status,
                "result": [] if exhausted else [{"type": "output_text", "output": "test"}],
            }
            self.path = self.root / "repeat-1" / side / f"{qid}.json"
            confirmation.write_json(self.path, self.record)
            self.trace = self.root / "traces" / f"{trial['id']}.jsonl"
            confirmation.write_json(self.trace, {})
            self.metrics["rows"].append({**trial, "status": status, "steps": 10,
                                         "correct": not exhausted, "estimatedUsd": None})
        confirmation.write_json(self.marker, {"recorded": len(schedule)})

    def invoke(self, action, *extra):
        output = self.root / action
        argv = ["confirmation", "--benchmark", str(self.root), action, "--protocol", str(self.protocol), "--cohort", "development",
                "--runs", str(self.root), "--output", str(output), *map(str, extra)]
        with patch("sys.argv", argv), patch("sys.stdout", new_callable=io.StringIO):
            confirmation.main()
        return output

    def test_luna_cannot_use_flash_checker(self):
        path = self.root / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["config"]["checker"]["model"] = "deepseek-flash"
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "manifest"):
            confirmation.verify_manifest(self.root, self.protocol, self.plan, "development")

    def test_all_commands_stop_before_reading_labels_or_summary(self):
        def assert_blocked(reason):
            unused = self.root / "unused"
            for action, extra in (("answers", []), ("blind", ["--answers", unused]),
                                  ("assess", ["--summary", unused])):
                with self.subTest(reason=reason, action=action), patch("sys.stderr", new_callable=io.StringIO) as err:
                    with self.assertRaises(SystemExit):
                        self.invoke(action, *extra)
                    self.assertIn(reason, err.getvalue())
                    self.assertFalse((self.root / action).exists())

        lock = self.root / ".runner-active"
        lock.touch()
        assert_blocked("runner")
        lock.unlink()
        self.marker.unlink()
        assert_blocked("Missing completion marker")
        self.marker.write_text('{"recorded": 3}')
        assert_blocked("marker does not match")
        self.marker.write_text('{"recorded": 4}')
        self.path.write_text(json.dumps({**self.record, "status": "timeout"}))
        assert_blocked("Invalid published trial record")

    def test_invalid_published_trials_are_rejected(self):
        for change in ({"repeat": True}, {"query_id": "1"}, {"steps": 101}, {"usage": None},
                       {"result": []}, {"result": [{"type": "output_text", "output": " "}]},
                       {"status": "budget_exhausted"}):
            self.path.write_text(json.dumps({**self.record, **change}))
            with self.subTest(change=change), self.assertRaises(ValueError):
                confirmation.verify_completed_run(self.root, self.protocol, self.plan, "development")
        self.path.write_text(json.dumps(self.record))
        self.trace.unlink()
        with self.assertRaisesRegex(ValueError, "trace"):
            confirmation.verify_completed_run(self.root, self.protocol, self.plan, "development")

    def test_exhaustion_skips_judging_and_missing_cost_does_not_block_accuracy(self):
        labels = [{"query_id": qid, "query": "test", "answer": "test"} for qid in ("1", "2")]
        with patch.object(confirmation, "HERE", self.root), patch.object(confirmation, "checked_upstream"), \
                patch.object(confirmation, "load_selected_queries", return_value=labels):
            answers = self.invoke("answers")
        packet = self.invoke("blind", "--answers", answers)
        self.assertEqual(len(json.loads((packet / "private-map.json").read_text())["trials"]), 3)
        summary = self.root / "summary.json"
        for change in ({"steps": 9}, {"status": "completed"}, {"correct": True}):
            changed = [{**self.metrics["rows"][0], **change}, *self.metrics["rows"][1:]]
            summary.write_text(json.dumps({**self.metrics, "rows": changed}))
            with self.subTest(change=change), patch("sys.stderr", new_callable=io.StringIO) as err:
                with self.assertRaises(SystemExit):
                    self.invoke("assess", "--summary", summary)
                self.assertIn("published trial records", err.getvalue())
        summary.write_text(json.dumps(self.metrics))
        report = json.loads(self.invoke("assess", "--summary", summary).read_text())
        self.assertEqual(report["accuracy"]["pairedQuestions"], 2)
        self.assertEqual(report["cost"]["pairedQuestions"], 0)
