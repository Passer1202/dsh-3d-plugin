from copy import deepcopy
from unittest import TestCase
from reuse_stopped import SOURCES, charges, summarize, read, BASE
from earlier_drafts import aggregate


class ReuseTest(TestCase):
    def test_pairing_does_not_treat_unmatched_answers_as_errors(self):
        # Use only published numeric columns, never a provider or raw trajectories.
        p=BASE/"diagnostics.json"
        if not p.exists():
            self.skipTest("No diagnostic archive")
        stages=read(p)["sources"]
        for name,n,unpaired in [("transfer2",6,2),("dev4",13,1)]:
            d=stages[name]
            costs=charges(SOURCES[name])
            rows=deepcopy(d["questions"])
            stats=summarize(rows,costs)
            self.assertEqual(stats["completePairs"],n)
            self.assertEqual(sum(s["n"] for s in stats["singles"].values()),unpaired)
            for r in rows.values():
                if len(r)==1:
                    x=next(iter(r.values()))
                    x["correct"]=not x["correct"]
            self.assertEqual(summarize(rows,costs)["paired"],stats["paired"])
            self.assertEqual(stats["overallKnownCny"],read(SOURCES[name]/"incomplete.json")["knownCny"])

    def test_adverse_retry_and_unpriced_receipts_are_distinct(self):
        p=BASE/"diagnostics.json"
        if not p.exists():
            self.skipTest("No diagnostic archive")
        d=read(p)["sources"]["transfer2"]
        costs=charges(SOURCES["transfer2"])
        rows=deepcopy(d["questions"])
        stats=summarize(rows,costs)
        self.assertLess(stats["pairedSaving"],stats["pairedSavingWithoutFailedAttempts"])
        self.assertEqual(stats["overallUnpriced"],1)
        next(r["C"] for r in rows.values() if len(r)==2)["unpriced"]=1
        with self.assertRaisesRegex(ValueError,"paired receipt"):
            summarize(rows,costs)

    def test_trigger_cannot_silently_exclude_a_failed_draft(self):
        diag={"questions":{"10":{"candidate":{"recovery":1}}}}
        with self.assertRaisesRegex(ValueError,"Missing draft"):
            aggregate({},diag)
