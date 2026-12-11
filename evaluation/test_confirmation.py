import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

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
