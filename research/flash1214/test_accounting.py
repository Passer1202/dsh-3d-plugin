"""Synthetic multi-attempt fixture. Runs against the real frozen paired format."""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from study import OUT, digest, json_lines, read, save
from accounting import journal, reconcile
from audit import path_for, trace_for


class RetryBilling(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        run = self.folder/"runs"
        self.protocol = {**read(OUT/"protocol.json"),"journalFingerprint":"example"}
        ids = self.protocol["cohorts"]["development"]
        self.questions = {q:{"query_id":q,"query":"Example "+q} for q in ids}
        save(self.folder/"questions.jsonl",json_lines(self.questions.values()))
        self.protocol["questionSha256"]=digest(self.folder/"questions.jsonl")
        save(self.folder/"protocol.json",self.protocol)
        plan = read(OUT/"plan.json")
        plan["confirmationProtocolSha256"]=digest(self.folder/"protocol.json")
        plan["questionSha256"]=self.protocol["questionSha256"]
        save(self.folder/"plan.json",plan)
        save(run/"manifest.json",{**plan,"startedAt":"example"})
        save(run/"complete.json",{"recorded":len(plan["schedule"])})
        self.starts,self.ends = [],[]
        def dispatch(t,scope):
            i=len(self.starts)+1
            r={"id":i,"attempt":t["id"]+"/"+scope,"startedAtMs":1797249600000,"bodySha256":"a"*64}
            self.starts.append(r)
            self.ends.append({**r,"responseIdSha256":sha256(str(i).encode()).hexdigest(),"status":200,
                "estimatedCny":.00014,"at":r["startedAtMs"]+1,"activeAtStart":1,"concurrency":3,
                "tokens":{"prompt_tokens":100,"prompt_cache_hit_tokens":0,"completion_tokens":10},
                "fingerprint":"example","model":"deepseek-flash"})
            return {"type":"usage","model":"deepseek-flash","role":"agent","responseId":str(i),
                    "inputTokens":100,"cachedInputTokens":0,"outputTokens":10,"systemFingerprint":"example"}
        for i,t in enumerate(plan["schedule"]):
            tid,q = t["id"],t["queryId"]
            parent = run/"attempts"/tid
            start={"type":"start","trial":t,"question":self.questions[q]["query"]}
            record={"trial_id":tid,"query_id":q,"condition":t["condition"],"repeat":1,"steps":1}
            if i==0:
                # Crash before retrieval, then a write interrupted after a charged response.
                (parent/"attempt-empty").mkdir(parents=True)
                save(trace_for(parent/"attempt-partial",t),json_lines([start,dispatch(t,"attempt-partial")]))
                for name,events in [("attempt-local",[{"type":"missing_usage"}]),
                                    ("attempt-bm25",[dispatch(t,"attempt-bm25"),{"type":"tool","error":True}])]:
                    save(trace_for(parent/name,t),json_lines([start,*events]))
                    save(path_for(parent/name,t),{**record,"status":"failed","usage":events[:1]})
            folder=parent/"attempt-live"
            usage=dispatch(t,"attempt-live")
            save(trace_for(folder,t),json_lines([start,usage]))
            save(path_for(folder,t),{**record,"status":"completed" if i else "budget_exhausted",
                "usage":[usage],"result":[{"type":"output_text","output":"Example"}] if i else []})
            for target in (path_for,trace_for):
                dest=target(run,t)
                dest.parent.mkdir(parents=True,exist_ok=True)
                os.link(target(folder,t),dest)
        save(run/"dispatches.jsonl",json_lines(self.starts))
        save(run/"requests.jsonl",json_lines(self.ends))

    def test_resume_without_losing_costs(self):
        data = reconcile(self.folder,self.questions)
        self.assertEqual(data["exhausted"],1)
        self.assertEqual(data["httpAttempts"],18)
        self.assertEqual(len(data["attempts"]),20)
        self.assertEqual(data["retryCny"],.00028)
        self.assertEqual(data["cny"],.00252)
        self.assertEqual(next(iter(data["trials"].values()))["cny"],.00042)

    def test_unmatched_or_changed_receipts(self):
        for change in [{"estimatedCny":None},{"fingerprint":"different"},{"responseIdSha256":"x"},
                       {"attempt":"a"},{"estimatedCny":0},{"responseIdSha256":self.ends[1]["responseIdSha256"]}]:
            bad=deepcopy(self.ends)
            bad[0].update(change)
            with self.assertRaises(ValueError):
                journal(self.starts,bad,self.protocol)
        with self.assertRaises(ValueError):
            journal(self.starts,self.ends[:-1],self.protocol)
        with self.assertRaises(ValueError):
            journal(self.starts[:-1],self.ends,self.protocol)
