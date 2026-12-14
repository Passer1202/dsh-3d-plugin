from copy import deepcopy
import unittest
from replication import design, next_spec, read, FROZEN, endpoints
from accounting import interruptions


class Replication(unittest.TestCase):
    def test_frozen_groups(self):
        s=design()
        self.assertEqual(s,read(FROZEN))
        self.assertEqual([len(g) for g in s["cohorts"].values()],[16,16,16,16,20,120])
        self.assertLess(s["priorWorstCny"],5.25)

    def test_candidate_is_frozen_at_first_success(self):
        row={"closed":True,"spendUpperCny":2.4,"qualified":False,"candidateSha256":{"choice":"1"}}
        self.assertEqual(next_spec({}),("dev1",5.25,None))
        self.assertEqual(next_spec({"dev1":row}),("dev2",5.25,None))
        passed=dict(row,qualified=True)
        self.assertEqual(next_spec({"dev1":passed}),("validation",6,{"choice":"1"}))
        self.assertEqual(next_spec({"dev1":passed,"validation":passed}),("confirmation",39.2,{"choice":"1"}))
        for history in [{"dev2":passed},{"dev1":passed,"dev2":passed},{"dev1":passed,"validation":row},
                        {"dev1":row,"validation":passed},{"dev1":passed,"validation":dict(passed,candidateSha256={})},
                        {"dev1":dict(row,spendUpperCny=5),"dev2":dict(row,spendUpperCny=5)}]:
            with self.assertRaises(ValueError):
                next_spec(history)

    def test_assume_candidate_pays_upper_and_official_lower(self):
        a={"1":{"correct":True,"cny":1,"upperCny":1.3},"2":{"correct":False,"cny":1,"upperCny":1}}
        c={"1":{"correct":True,"cny":.7,"upperCny":1},"2":{"correct":False,"cny":.7,"upperCny":.7}}
        results=endpoints(a,c)
        self.assertFalse(results["exactBilling"])
        self.assertFalse(results["adverse"]["screenOnly"])
        self.assertTrue(results["favorable"]["screenOnly"])
        self.assertFalse(results["practicalFloor"])

    def test_validate_physical_repeat(self):
        p={"series":"replication-v1","flashSettings":{"agent":{"maxTokens":4096}}}
        shared={"attempt":"1-A-1/attempt-x","id":7,"bodySha256":"b"*64,"startedAtMs":1797249600000}
        extra={**shared,"http":522,"maxTokens":4096,"chargeCny":None,
               "failedAt":1797249600200,"retryAt":1797249601500}
        row={**shared,"status":200,"tokens":{"prompt_tokens":600},"at":1797249601700,"extraChargeUpperCny":.016984}
        self.assertEqual(dict(interruptions([extra],[row],p)[1]),{"1-A-1":.016984})
        for alt,values in [([extra,extra],[row]),([],[row]),([extra],[]),([dict(extra,chargeCny=0)],[row]),
                           ([extra],[dict(row,extraChargeUpperCny=0)]),([dict(extra,bodySha256="x")],[row])]:
            with self.assertRaises(ValueError):
                interruptions(alt,values,p)
