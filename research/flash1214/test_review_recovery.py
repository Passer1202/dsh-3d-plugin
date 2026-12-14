from hashlib import sha256
from unittest import TestCase
from review_recovery import extract,metrics


def decision(text):
    return {"type":"assistant/message","data":{"message":{"content":[{"type":"text","text":text}]}}}


def usage(name):
    return {"type":"usage","role":"agent","responseId":name,"model":"deepseek-flash",
            "inputTokens":1000,"cachedInputTokens":500,"outputTokens":50}


class RecoveryReview(TestCase):
    def setUp(self):
        self.record={"session_log":[decision("first"),decision("final")],"steps":2}
        self.events=[usage("x"),{"type":"tool","tool":"search","error":False,"result":[{"docid":"d"}]},
          {"type":"recovery_start","previousSteps":1},
          {"type":"tool","tool":"get_document","source":"preview","result":{"docid":"d"}},
          {"type":"recovery_sources","shown":["d"],"expanded":[]},usage("y")]

    def test_charges_only_the_actual_second_pass(self):
        extra={sha256(b"x").hexdigest():.10,sha256(b"y").hexdigest():.02}
        first,row=extract(self.record,self.events,extra,{"d"})
        self.assertEqual(first,"first")
        self.assertEqual(row["priorSteps"],1)
        self.assertEqual(row["knownAdditionalCny"],.00071)
        self.assertEqual(row["upperAdditionalCny"],.02071)
        self.assertTrue(row["previewedHit"])
        self.assertFalse(row["previousReadHit"])
        self.assertEqual(extract(self.record,self.events[:2],{},set()),(None,None))

    def test_provenance_and_intervention_boundary(self):
        self.events[4]["shown"]=[]
        with self.assertRaisesRegex(ValueError,"Hidden previews"):
            extract(self.record,self.events,{},set())
        self.events[4]["shown"]=["d"]
        self.events[1]["result"][0]["docid"]="unrelated"
        with self.assertRaisesRegex(ValueError,"Outside previous observations"):
            extract(self.record,self.events,{},set())
        self.events[2]["previousSteps"]=2
        with self.assertRaisesRegex(ValueError,"draft boundary"):
            extract(self.record,self.events,{},set())

    def test_empty_recovery_and_counterfactual_changes(self):
        _,row=extract(self.record,self.events,{},{"d"})
        candidate={"requests":2,"autoRead":1,"recovery":1,"correct":True,"upperCny":.1,"cny":.1}
        diag={"arms":{"candidate":{"n":3,"correct":2}},"questions":{
            "1":{"candidate":candidate},"2":{"candidate":dict(candidate,correct=False)},
            "3":{"candidate":dict(candidate,recovery=0)}}}
        rows={"1":dict(row,priorCorrect=False),"2":dict(row,priorCorrect=True)}
        report=metrics(rows,diag)
        self.assertEqual(report["fixed"],1)
        self.assertEqual(report["regressed"],1)
        self.assertEqual(report["priorCorrectTotal"],report["finalCorrectTotal"])
        with self.assertRaisesRegex(ValueError,"Missing second pass"):
            metrics({},diag)
        self.assertEqual(metrics({},{"arms":diag["arms"],"questions":{}})["reopened"],0)
