"""Cross-check public CSV measurements without invoking a model or reading answers."""
import csv
from decimal import Decimal
import json
from math import comb
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[2]
MAIN=ROOT/"artifacts/benchmark/iteration-v20/paper"
SMALL=ROOT/"artifacts/benchmark/iteration-v21"
HISTORY=ROOT/"artifacts/benchmark/iteration-v18/stages/confirmation"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path):
    with (path/"pairs.csv").open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


class PaperChecks(unittest.TestCase):
    def test_closed_studies(self):
        for folder,base,target,n,plan in ((MAIN,"A","G",120,MAIN.parent/"plan.json"),
                                           (SMALL,"M","G",24,SMALL/"plan.json")):
            with self.subTest(directory=folder.name):
                data=rows(folder)
                tab=read(folder/"summary.json")
                self.assertEqual([r["question_id"] for r in data],read(plan)["ids"])
                self.assertEqual(len(set(r["question_id"] for r in data)),n)
                for arm in (base,target):
                    self.assertEqual(len(data),n)
                    self.assertTrue(all(r[arm+"_status"]=="completed" for r in data))
                    self.assertEqual(sum(r[arm+"_correct"]=="True" for r in data),tab["arms"][arm]["correct"])
                    self.assertEqual(sum(int(r[arm+"_requests"]) for r in data),tab["arms"][arm]["decisions"])
                    for k in ("cny","upperCny"):
                        self.assertEqual(sum(Decimal(r[arm+"_"+k]) for r in data),Decimal(str(tab["arms"][arm][k])))
                    for r in data:
                        total,cache,out=(Decimal(r[arm+"_"+k]) for k in ("inputTokens","cachedInputTokens","outputTokens"))
                        self.assertEqual((total-Decimal(".98")*cache+4*out)/1000000,Decimal(r[arm+"_cny"]))
                a=sum(r[base+"_correct"]=="True" and r["G_correct"]=="False" for r in data)
                g=sum(r[base+"_correct"]=="False" and r["G_correct"]=="True" for r in data)
                self.assertEqual((a,g),(tab["outcomes"][base]["n"],tab["outcomes"]["G"]["n"]))
                prob=min(1,2*sum(comb(a+g,k) for k in range(min(a,g)+1))/2**(a+g))
                pair=tab["paired"]["conservative"] if n==120 else tab["paired"]
                self.assertAlmostEqual(prob,pair["twoSidedMcNemarP"])
                self.assertEqual(pair["cheaper"],sum(Decimal(r["G_upperCny"])<Decimal(r[base+"_cny"]) for r in data))

    def test_same_historical_official_scores(self):
        history=rows(HISTORY)
        self.assertEqual(len(history),120)
        for new,old in zip(rows(MAIN),history):
            self.assertEqual(new["question_id"],old["question_id"])
            for key in ("correct","cny","upperCny","requests"):
                self.assertEqual(new["A_"+key],old["A_"+key])

    def test_no_cross_arm_reuse_or_overlap(self):
        self.assertTrue(set(r["question_id"] for r in rows(SMALL)).isdisjoint(r["question_id"] for r in rows(MAIN)))
        proof=read(SMALL/"replay.json")
        plan=read(SMALL/"continuation.json")
        self.assertEqual(proof["providerRequests"],0)
        self.assertEqual(proof["uniqueResponses"],sum(int(r[a+"_requests"]) for r in rows(SMALL) for a in ("G","M")))
        self.assertTrue(all(not int(r["M_reminders"]) and r["G_reminders"]==r["G_generated"] for r in rows(SMALL)))
        self.assertTrue(any(int(r["M_generated"]) for r in rows(SMALL)))
        for a in ("G","M"):
            records=proof["arms"][a]["records"]
            self.assertEqual(sum(r["restored"] for r in records),plan["recoveredDecisions"][a])
            self.assertTrue(all(not r["restored"] or r["segment"]=="continuation" for r in records))
            self.assertEqual(len(records),24)


if __name__=="__main__":
    unittest.main()
