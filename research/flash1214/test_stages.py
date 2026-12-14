"""Adoption rules on synthetic measurements. Never open a test question."""
from copy import deepcopy
from decimal import Decimal as D
import unittest

from study import OUT, check_design, read
from stages import acceptance, candidate_hash, lock_test, screen, stage_ids


def cell(price,correct=True):
    return {"status":"completed","cny":price,"correct":correct,"requests":3}


class Gates(unittest.TestCase):
    def setUp(self):
        self.study = check_design()
        self.pilot = read(OUT/"analysis.json")
        self.batches = {}
        for stage in ["transfer1","transfer2","validation"]:
            ids = stage_ids(self.study,stage)
            self.batches[stage] = {"closed":True,"spentCny":2.04,
                "official":{q:cell(.1) for q in ids},
                "candidates":{"balanced":{q:cell(.07) for q in ids}},
                "candidateSha256":{"balanced":"a"*64}}

    def decide(self):
        return lock_test(self.study,self.pilot,D(40),self.batches)

    def test_dry_limit_and_identity(self):
        lock = self.decide()
        self.assertEqual(lock["pairs"],160)
        self.assertEqual(lock["remainingCny"],33.88)
        with self.assertRaises(ValueError):
            stage_ids(self.study,"confirmation",161)
        p = read(OUT/"plan.json")
        modified = deepcopy(p)
        modified["config"]["detector"]["flashProfile"]="balanced"
        self.assertNotEqual(candidate_hash(p),candidate_hash(modified))
        self.assertEqual(candidate_hash(p),candidate_hash({**p,"questionSha256":"0"*64}))
        self.batches["validation"]["candidateSha256"]["balanced"]="b"*64
        with self.assertRaises(ValueError):
            self.decide()

    def test_failed_validation_holds_test_closed(self):
        row = next(iter(self.batches["validation"]["candidates"]["balanced"].values()))
        row["correct"]=False
        with self.assertRaises(ValueError):
            self.decide()
        row["correct"]=True
        row["cny"]=.14
        self.batches["validation"]["spentCny"]=2.11
        with self.assertRaises(ValueError):
            self.decide()
        row["status"]="budget_exhausted"
        with self.assertRaises(ValueError):
            self.decide()

    def test_screen_is_ranked_and_excludes_tests(self):
        phase = self.batches["transfer2"]
        arms = phase["candidates"]
        arms["other"]={q:cell(.05) for q in phase["official"]}
        first = next(iter(phase["official"]))
        phase["official"][first]["correct"]=False
        self.assertEqual(screen(self.study,"transfer2",phase["official"],arms),"other")
        arms["other"][first]["correct"]=False
        self.assertEqual(screen(self.study,"transfer2",phase["official"],arms),"balanced")
        with self.assertRaises(ValueError):
            screen(self.study,"confirmation",phase["official"],arms)

    def test_parity_and_superiority_are_distinct(self):
        lock = self.decide()
        ids=stage_ids(self.study,"confirmation",lock["pairs"])
        rows = {q:{"official":cell(.1),"candidate":cell(.075)} for q in ids}
        tie = acceptance(self.study,lock,rows)
        self.assertTrue(tie["practicalFloor"])
        self.assertFalse(tie["ideal"])
        for q in ids[:8]:
            rows[q]["official"]["correct"]=False
        win = acceptance(self.study,lock,rows)
        self.assertTrue(win["ideal"])
        self.assertFalse(win["historicalJointCriterion"])
        for q in ids:
            rows[q]["candidate"]["cny"]=.08
        miss = acceptance(self.study,lock,rows)
        self.assertFalse(miss["practicalFloor"])
        self.assertFalse(miss["ideal"])
        rows.pop(ids[-1])
        with self.assertRaises(ValueError):
            acceptance(self.study,lock,rows)
