"""No network or private inputs. Exercise the public analysis and accounting checks."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import analyze
import audit_run as audit
from behavior import trace_metrics
from post_review import observed


def example():
    return dict(status="completed",correct=True,requests=2,elapsedMs=1200,reminders=1,search=2,read=1,
                inputTokens=10000,cachedInputTokens=5000,outputTokens=50,cny=.0053,upperCny=.0053)


class Measurements(unittest.TestCase):
    def test_zero_reads_are_absent_from_the_trace(self):
        trace = {"search": 42}
        self.assertTrue(audit.tools_match(trace, {"search": 42, "get_document": 0}))
        for r in ({"search": 42, "get_document": 1}, {"search": 41},
                  {"search": 42, "external": 0}, {"search": 42, "get_document": False}):
            self.assertFalse(audit.tools_match(trace, r))
        self.assertFalse(audit.tools_match({"search": 42, "external": 1}, trace))

    def test_wrong_answers_still_cost_money(self):
        a = example()
        b = dict(a,correct=False,status="budget_exhausted",requests=100,elapsedMs=7000,upperCny=.0153)
        totals = analyze.summarize([a,b])
        self.assertEqual(totals["correct"],1)
        self.assertEqual(totals["perCorrect"],.0106)
        self.assertEqual(totals["perCorrectUpper"],.0206)
        self.assertEqual(totals["meanDecisionsCorrect"],2)
        self.assertEqual(totals["p95Seconds"],7)
        self.assertEqual(totals["over50"],1)
        self.assertEqual(totals["uncachedCny"],.0204)
        with self.assertRaises(ValueError):
            analyze.summarize([dict(a,cachedInputTokens=0)])

    def test_conservative_endpoint_and_two_thresholds(self):
        # Same accuracy. G is 10% cheaper at the adverse endpoint,
        # enough for C but below the predeclared 25% criterion against A.
        base, new = example(), example()
        base.update(cny=.01,upperCny=.015)
        new.update(cny=.008,upperCny=.009)
        rows = {str(q):dict(A=base,C=base,G=new) for q in range(6)}
        c = analyze.compare(rows,"C")
        a = analyze.compare(rows,"A")
        self.assertAlmostEqual(c["conservative"]["relativeSaving"],.1)
        self.assertAlmostEqual(c["otherEndpoint"]["relativeSaving"],1-.008/.015)
        self.assertEqual(c["conservative"]["twoSidedMcNemarP"],1)
        self.assertTrue(c["sampleGate"])
        self.assertFalse(a["sampleGate"])
        rows["1"]["G"] = dict(new,correct=False)
        c = analyze.compare(rows,"C")
        self.assertEqual(c["conservative"]["losses"],["1"])
        self.assertFalse(c["sampleGate"])

    def test_missing_review_or_fake_exhaustion_win(self):
        old = audit.read(audit.OLD/"scored.json")
        h = old["review"]["hashes"]["references.jsonl"]
        bill = {"rows":{"2":{"status":"completed"},"3":{"status":"budget_exhausted"}}}
        plan = {"ids":["2","3"],"review":{"effort":"ultra"}}
        receipt = {"outputs":1,"unique":1,"adjudications":0,"hashes":{k:"dummy" for k in (
            "blind/shard-01.jsonl","references.jsonl","judgments.json","reviews/review-1/input.jsonl",
            "reviews/review-2/input.jsonl","reviews/review-1/votes.jsonl","reviews/review-2/votes.jsonl")}}
        scores = {"closureSha256":"bound","method":plan["review"],"referenceSourceSha256":h,
                  "review":receipt,"guided":{"2":True,"3":False}}
        with patch.object(analyze,"digest",return_value="bound"):
            analyze.review_check(plan,bill,scores)
            for invalid in ({"2":True},{"2":True,"3":True},{"2":True,"3":0}):
                with self.assertRaises(ValueError):
                    analyze.review_check(plan,bill,dict(scores,guided=invalid))
            with self.assertRaises(ValueError):
                analyze.review_check(plan,bill,dict(scores,review=dict(receipt,adjudications=1)))


class ReceiptChecks(unittest.TestCase):
    def setUp(self):
        self.plan = {"ids":["2"],"budget":{"concurrency":3,"hardCny":12.2}}
        self.replay = {"planSha256":"bound","providerRequests":0,"matched":2,
                       "proof":[{"queryId":"2","matched":2,"resultSha256":"1"*64,"traceSha256":"2"*64}],
                       "snapshotSha256":"s","witnessSha256":"w","ledgerSha256":"l"}
        row = {**example(),"published":True,"trial":"2-C-1","guardRetries":0,"lastOutputTokens":30,
               "resultSha256":"1"*64,"traceSha256":"2"*64,"stop":"completed","upperCny":.022684}
        gap = {"trial":"2-C-1","status":522,"chargeCny":None,"promptTokensOnRetry":1000,"upperCny":.017384}
        self.bill = {"complete":True,"planSha256":"bound","replaySha256":"bound","witnessSha256":"w",
                     "snapshotSha256":"s","ledgerSha256":"l","physicalSends":3,"requests":2,
                     "refusals":0,"maxInFlight":2,"statusCounts":{"completed":1},"interruptions":[gap],
                     "cny":row["cny"],"upperCny":row["upperCny"],"rows":{"2":row}}

    def test_reject_drops_and_drift(self):
        with patch.object(audit,"digest",return_value="bound"):
            audit.check_coverage(self.plan,self.bill,self.replay)
            for key,value in [("physicalSends",2),("upperCny",.0053),("witnessSha256","other"),
                              ("interruptions",[]),("complete",False),("refusals",1)]:
                with self.assertRaises(ValueError):
                    audit.check_coverage(self.plan,{**self.bill,key:value},self.replay)
            for key,value in [("providerRequests",1),("matched",1),("proof",[])]:
                with self.assertRaises(ValueError):
                    audit.check_coverage(self.plan,self.bill,{**self.replay,key:value})
            bad = deepcopy(self.bill)
            bad["rows"]["2"]["status"]="budget_exhausted"
            bad["statusCounts"]={"budget_exhausted":1}
            bad["rows"]["2"]["stop"]="steps"
            with self.assertRaises(ValueError):
                audit.check_coverage(self.plan,bad,self.replay)

    def test_snapshot_binds_file_contents(self):
        with TemporaryDirectory() as tmp, patch.object(audit,"RUNS",Path(tmp)):
            p = Path(tmp)/"seen"
            p.write_text("one")
            before = audit.snapshot()
            p.write_text("two")
            self.assertNotEqual(before,audit.snapshot())


class Mechanisms(unittest.TestCase):
    def test_guidance_may_only_point_to_previous_unread_results(self):
        guard = {"type":"refusal_guard","leads":["hit"]}
        search = {"type":"tool","tool":"search","arguments":{"query":"q"},"result":[{"docid":"hit"}]}
        read = {"type":"tool","tool":"get_document","result":{"docid":"hit"}}
        self.assertEqual(observed([search,guard],set())["verifiedGuardIds"],1)
        for seq in ([guard,search], [search,read,guard], [search,dict(guard,leads=["hit","hit"])]):
            with self.assertRaises(ValueError):
                observed(seq,set())

    def test_time_window_and_relevance_are_distinct(self):
        events = [
            {"type":"usage"},
            {"type":"tool","tool":"search","arguments":{"query":"a"},"result":[{"docid":"lead"}]},
            {"type":"detection","reminder":{"message":"read"},"candidate":{"unopened":["lead"]}},
            {"type":"usage"},
            {"type":"tool","tool":"search","arguments":{"query":" A  "},"result":[{"docid":"lead"}]},
            {"type":"usage"},
            {"type":"tool","tool":"get_document","result":{"docid":"lead"}},
        ]
        hit = observed(events,{"lead"})
        self.assertEqual(hit["repeatSearches"],1)
        self.assertEqual(hit["zeroNovelSearches"],1)
        self.assertEqual(hit["openedRelevantWithinTwo"],1)
        self.assertEqual(observed(events,{"other"})["offersWithRelevant"],0)
        events.insert(-1,{"type":"usage"})
        late = observed(events,{"lead"})
        self.assertEqual(late["openedRelevantWithinTwo"],0)
        self.assertEqual(late["openedEvidence"],1)

    def test_tool_rewrite_requires_same_call_and_counts_utf8(self):
        data = {"toolCallId":"1","content":[{"type":"text","text":"压缩"}]}
        record = {"session_log":[{"type":"tool/result","data":{"message":data}}]}
        events = [{"type":"usage"},{"type":"tool","tool":"search","error":False,"callId":"1",
                  "content":[{"type":"text","text":"这是检索内容"}]}]
        result = trace_metrics(record,events)
        self.assertEqual(result["changedTools"],1)
        self.assertEqual(result["visibleBytes"],6)
        self.assertEqual(result["rawBytes"],18)
        data["toolCallId"]="2"
        with self.assertRaises(ValueError):
            trace_metrics(record,events)
