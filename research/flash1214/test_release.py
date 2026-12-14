"""Audit consistency checks on the public screening summaries."""
import unittest
from copy import deepcopy

from economy import STAGES, read
from verify_release import check_actions, check_replay, paired_quality
from costs import scale
from rounds import validate


class Publication(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path=STAGES/"screen1"
        cls.actions,cls.replay,cls.bill,cls.diag=[read(path/(file+".json"))
            for file in ("notice-effects","reproduced","closure","diagnostics")]

    def test_detect_false_follow_through(self):
        check_actions(self.actions,self.diag,24)
        wrong=deepcopy(self.actions)
        wrong["sameOpeningFirstOpportunity"]["C"]["readSuggestionWithinTwo"]=0
        with self.assertRaises(ValueError):
            check_actions(wrong,self.diag,24)
        wrong=deepcopy(self.actions)
        wrong["questions"]["delivered"]-=1
        with self.assertRaises(ValueError):
            check_actions(wrong,self.diag,24)
        wrong=deepcopy(self.actions)
        wrong["sameOpeningFirstOpportunity"]["both"]["changedAndFoundNewWithinTwo"]=0
        with self.assertRaises(ValueError):
            check_actions(wrong,self.diag,24)

    def test_cutoffs_include_neither_invented_answers_nor_future_fees(self):
        data=read(STAGES/"screen1"/"rounds.json")
        validate("screen1",data,self.bill,self.diag)
        for key in ("correct","inputTokens","requests","cny"):
            bad=deepcopy(data)
            bad["arms"]["C"][1][key]+=1
            with self.assertRaises(ValueError):
                validate("screen1",bad,self.bill,self.diag)

    def test_replay_needs_all_decisions_and_no_calls(self):
        check_replay(self.replay,self.bill,self.diag)
        for key in ("providerRequests","matchedRequests","withoutReminderDiverged"):
            with self.assertRaises(ValueError):
                check_replay(dict(self.replay,**{key:self.replay[key]+1}),self.bill,self.diag)

    def test_not_all_correct_sets_are_the_same_questions(self):
        outcomes=paired_quality(self.diag["questions"])
        self.assertEqual(outcomes["bothCorrect"]["n"],14)
        self.assertEqual(outcomes["officialOnly"]["n"],3)
        self.assertEqual(outcomes["candidateOnly"]["n"],4)
        self.assertEqual(outcomes["bothWrong"]["n"],3)

    def test_axis_never_hides_zero_or_a_tail(self):
        for series in ([0,0],[.00004,.03],[.1,-.00007],[-3.2,-3],[-1.3,.72]):
            ticks=scale(series)
            self.assertIn(0,ticks)
            self.assertLessEqual(min(ticks),min(series))
            self.assertGreaterEqual(max(ticks),max(series))
