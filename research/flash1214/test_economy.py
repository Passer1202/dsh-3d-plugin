"""No network, no private data and no use of the reserved test questions."""
import unittest
from copy import deepcopy

from economy import design, archive, read, PARENT, next_phase, endpoints
from accounting import historical_portion
from verify_economy import credits


def screen(name,passed,price):
    return {"closed":True,"qualified":passed,"candidateSha256":{name:"e"*64},"newUpperCny":price}


class EconomyTests(unittest.TestCase):
    def test_locked_cohorts(self):
        study=design()
        old=read(PARENT)["cohorts"]
        self.assertEqual(list(archive()),study["cohorts"]["development"])
        self.assertEqual(len(archive()),24)
        self.assertTrue(set(study["cohorts"]["confirmation"]).isdisjoint(set().union(*old.values())))
        self.assertEqual(len(study["cohorts"]["confirmation"]),120)

    def test_first_pass_locks_and_caps(self):
        self.assertEqual(next_phase({}),("screen1","contrast",2.35,31.5))
        first={"screen1":screen("contrast",True,2)}
        self.assertEqual(next_phase(first),("confirmation","contrast",28,29.5))
        with self.assertRaises(ValueError):
            next_phase({**first,"screen2":screen("targeted",True,1)})
        first["screen1"]["qualified"]=False
        self.assertEqual(next_phase(first),("screen2","targeted",2,29.5))
        history={**first,"screen2":screen("targeted",True,2)}
        self.assertEqual(next_phase(history),("confirmation","targeted",26.435,27.5))
        history["screen2"]["qualified"]=False
        with self.assertRaises(ValueError):
            next_phase(history)

    def test_no_answer_replay_and_no_reordering(self):
        t={"queryId":"7","condition":"C"}
        h={"7":[("r","b",{},True),("s","c",{},False)]}
        item={"attempt":"ref","bodySha256":"b","responseIdSha256":"r","index":1}
        last=dict(item,bodySha256="c",responseIdSha256="s",index=2)
        for stream in ([last],[item,last],[item,item],[item,last,last]):
            with self.assertRaises(ValueError):
                historical_portion(t,"ref",None,None,h,{"ref":stream})
        self.assertEqual(historical_portion(t,"ref",None,None,h,{"ref":[item]}),{"r":{}})

    def test_formal_study_forbids_discounts(self):
        ledger={"cny":1,"upperCny":1,"newCny":1,"newUpperCny":1,"reusedCny":0,
                "reused":[],"sendSha256":"a"*64,"reusedLogSha256":None,"attempts":[{"trial":"41-A-1"}]}
        protocol={"archive":None,"lockedCohort":"confirmation","flashStopCny":8,"hardCny":10}
        self.assertEqual(credits(ledger,protocol,deepcopy(ledger)),(0,0))
        for patch in ({"reusedCny":.1},{"newUpperCny":.8},{"reusedLogSha256":"c"*64},
                      {"reused":[{"trial":"41-A-1","inputTokens":100,"outputTokens":0,
                                  "cachedInputTokens":0,"cny":.0001,"requests":1}]}):
            with self.assertRaises(ValueError):
                credits({**ledger,**patch},protocol,ledger)

    def test_adverse_fee_decides(self):
        base={q:{"correct":True,"cny":1,"upperCny":1} for q in ("1","2")}
        candidate={q:dict(r,cny=.7,upperCny=.8) for q,r in base.items()}
        verdict=endpoints(base,candidate)
        self.assertTrue(verdict["favorable"]["screenOnly"])
        self.assertFalse(verdict["adverse"]["screenOnly"])
        self.assertFalse(verdict["practicalFloor"])
