from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from blind_judge import json_lines
from independent_reviews import prepare_reviews, rows


class ReviewTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "reviews"
        self.packet = Path(temp.name) / "originals"
        self.packet.write_text(json_lines(
            {"id": format(i, "032x"), "question": "Q", "reference_answer": "R", "model_answer": str(i)}
            for i in range(3)))
        prepare_reviews(self.root, self.packet)

    def vote(self, name, correct):
        path = self.root / name
        decisions = [{"id": r["id"], "correct": r["model_answer"] in correct} for r in rows(path / "input.jsonl")]
        (path / "votes.jsonl").write_text(json_lines(decisions))
        return decisions

    def collect(self):
        return prepare_reviews(self.root, self.packet, collect_votes=True)

    def test_disputes_only_and_distinct_ids(self):
        first = self.vote("review-1", {"1", "2"})
        second = self.vote("review-2", {"1"})
        self.assertTrue({r["id"] for r in first}.isdisjoint(r["id"] for r in second))
        with self.assertRaisesRegex(ValueError, "1 disputed"):
            self.collect()
        third = self.vote("adjudicated", {"2"})
        self.assertEqual(len(third), 1)
        self.assertNotIn(third[0]["id"], [r["id"] for r in first + second])
        self.assertEqual(self.collect()["adjudicated"], {format(2, "032x"): True})

    def test_swapped_incomplete_duplicate_and_malformed_verdicts(self):
        first = self.vote("review-1", {"1"})
        second = self.vote("review-2", {"1"})
        self.assertEqual(len(self.collect()), 2)
        for bad in (first, second[:-1], second + second[:1], [{**second[0], "correct": 1}, *second[1:]]):
            (self.root / "review-2/votes.jsonl").write_text(json_lines(bad))
            with self.assertRaises(ValueError):
                self.collect()

    def test_edited_canonical_answer_or_review_is_rejected(self):
        packet = self.root / "review-1/input.jsonl"
        for path in (self.packet, packet):
            original = path.read_text()
            path.write_text(original.replace('"R"', '"other"'))
            with self.assertRaisesRegex(ValueError, "Changed inputs"):
                prepare_reviews(self.root, self.packet)
            path.write_text(original)
