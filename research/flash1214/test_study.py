"""Offline negative controls. All inputs are synthetic or published measurements."""
from copy import deepcopy
from decimal import Decimal as D
import unittest

from study import OUT, check_design, history, partition, read
from budget import affordable, id_hash, rates, scenario, select_prefix
from statistics_paired import accuracy_bound, critical_wins, matched, power
from confirmation import accuracy_power, exact_mcnemar
from verify import check_pilot, check_retrieval


class PublicStudy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.study = check_design()
        cls.pilot, cls.closure, cls.replay, cls.plan, cls.offline = [
            read(OUT/(f+".json")) for f in ("analysis","closure","replay","plan","retrieval")]

    def test_no_overlap_and_tampered_pool(self):
        groups = self.study["cohorts"]
        old = history()
        pool = old.union(*groups.values())
        self.assertEqual(len(pool),830)
        self.assertEqual(partition(pool,old),groups)
        with self.assertRaises(ValueError):
            partition(pool,old|{groups["pilot"][0]})

    def test_pilot_rejects_drift(self):
        for mutate in [
            lambda a,c,r,p: a["questions"][c["pairs"][0]]["full"].update(cny=.1),
            lambda a,c,r,p: c["attempts"].pop(),
            lambda a,c,r,p: c["billing"].update(totalCny=0.0),
            lambda a,c,r,p: next(iter(r["results"].values()))["ablation"].update(firstMismatch=1),
            lambda a,c,r,p: p["schedule"].reverse(),
        ]:
            args = deepcopy((self.pilot,self.closure,self.replay,self.plan))
            mutate(*args)
            with self.assertRaises(ValueError):
                check_pilot(self.study,*args)

    def test_retrieval_counts_include_no_extra_searches(self):
        for block in self.offline["sources"].values():
            self.assertEqual(len(block["questions"]),100)
            self.assertLess(block["summary"]["withExtraSearches"],100)
        data = deepcopy(self.offline)
        next(iter(data["sources"]["o3"]["questions"].values()))["extra"]=6
        with self.assertRaises(ValueError):
            check_retrieval(self.study,data)

    def test_exact_directional_power(self):
        for d in range(31):
            expected = next((w for w in range(d//2+1,d+1) if exact_mcnemar(w,d-w)<=.05),d+1)
            self.assertEqual(critical_wins(d),expected)
        self.assertEqual(power(5,1,1)["pSignificantGain"],0)
        self.assertEqual(power(6,1,1)["pSignificantGain"],1)
        self.assertAlmostEqual(power(32,.3,.15)["pAlsoGainTenPoints"],accuracy_power(32,.3,.15),6)
        self.assertAlmostEqual(power(160,.3,.10)["pSignificantGain"],.596203)

    def test_ties_are_not_noninferiority(self):
        self.assertAlmostEqual(accuracy_bound(0,0,8),.025**(1/8)-1)
        self.assertLess(accuracy_bound(0,0,8),-.05)
        for n in (8,80,400):
            self.assertGreater(accuracy_bound(3,2,n),accuracy_bound(2,3,n))
        with self.assertRaises(ValueError):
            accuracy_bound(5,4,8)

    def test_zero_or_unknown_cost_is_not_a_cheap_win(self):
        for price in (0,-.1):
            rows = {q:{"official":{"correct":True,"cny":1},"test":{"correct":True,"cny":price}}
                    for q in ("1","2")}
            with self.assertRaises(ValueError):
                matched(rows,"test")

    def test_budget_is_determined_without_holdout_outcomes(self):
        for b,lo,hi in [(30,100,140),(40,160,200),(50,200,260)]:
            forecasts = scenario(self.study,self.pilot,D(b))
            for key,size in [("full",lo),("initial",hi)]:
                self.assertEqual(forecasts[key]["pairs"],size)
                self.assertLessEqual(forecasts[key]["withTestReserveCny"],b)
                r = rates(self.study,self.pilot,key)
                result = select_prefix(self.study,self.pilot,D(b),r["transfer"]+r["validation"],
                                       12*r["pair"],r["validation"])
                self.assertEqual(result["pairs"],size)
                self.assertEqual(result["idListSha256"],id_hash(self.study["cohorts"]["testReserve"][:size]))
        self.assertEqual(affordable(self.study,D(40),D(9),D(.4)),0)
        with self.assertRaises(ValueError):
            select_prefix(self.study,self.pilot,D(40),D(1),D(3),D(3))
        with self.assertRaises(ValueError):
            affordable(self.study,D(60),D(7),D(".15"))


if __name__=="__main__":
    unittest.main()
