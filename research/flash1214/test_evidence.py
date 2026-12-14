"""A synthetic end-to-end study with no real prompts, API, corpus or judge sessions."""
import contextlib
from decimal import Decimal as D
from hashlib import sha256
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from study import OUT, REV, check_design, digest, json_lines, read, save
from audit import lines, path_for, trace_for
from budget import SCREEN_STOPS
from evidence import lock_from_evidence, stage_evidence
from stages import make_protocol, stage_ids


def fixture(root, stage, lock=None):
    study = check_design()
    folder = root/stage
    run = folder/"runs"
    ids = stage_ids(study,stage,lock["pairs"] if lock else None)
    questions = [{"query_id":q,"query":"Synthetic "+q} for q in ids]
    save(folder/"questions.jsonl",json_lines(questions))
    h = digest(folder/"questions.jsonl")
    plan = make_protocol(study,stage,profile="balanced",source=REV,questions_sha=h,lock=lock)
    save(folder/"protocol.json",plan)
    manifest = read(OUT/"plan.json")
    manifest.update(confirmationProtocolSha256=digest(folder/"protocol.json"),questionSha256=h,
                    confirmationCohort=plan["lockedCohort"],flashStopCny=plan["flashStopCny"])
    manifest["config"]["detector"]["flashProfile"]="balanced"
    manifest["split"]["dev"]=ids
    manifest["schedule"]=[]
    starts,ends=[],[]
    for i,q in enumerate(ids):
        for c in ("AC" if i%2==0 else "CA"):
            tid=q+"-"+c+"-1"
            t={"id":tid,"queryId":q,"condition":c,"repeat":1}
            manifest["schedule"].append(t)
            scope = tid+"/attempt-mock"
            target = run/"attempts"/scope
            n = len(starts)+1
            amount = .10 if c=="A" else .07
            tokens = int(round(amount*1_000_000))-40
            start={"id":n,"startedAtMs":1797249600000,"attempt":scope,"bodySha256":"b"*64}
            starts.append(start)
            ends.append({**start,"at":start["startedAtMs"]+1,"concurrency":3,"activeAtStart":1,"status":200,
                "fingerprint":plan["journalFingerprint"],"model":"deepseek-flash","estimatedCny":amount,
                "responseIdSha256":sha256(tid.encode()).hexdigest(),
                "tokens":{"prompt_tokens":tokens,"prompt_cache_hit_tokens":0,"completion_tokens":10}})
            usage={"type":"usage","role":"agent","responseId":tid,"model":"deepseek-flash",
                   "inputTokens":tokens,"cachedInputTokens":0,"outputTokens":10}
            trace = [{"type":"start","trial":t,"question":questions[i]["query"]},usage]
            save(trace_for(target,t),json_lines(trace))
            save(path_for(target,t),{"trial_id":tid,"condition":c,"query_id":q,"repeat":1,
                "status":"completed","result":[{"type":"output_text","output":"synthetic reply"}],
                "elapsed_ms":1,"tool_call_counts":{},"steps":1,"usage":[usage]})
            for location in (path_for,trace_for):
                dest = location(run,t)
                dest.parent.mkdir(exist_ok=True,parents=True)
                os.link(location(target,t),dest)
    save(folder/"plan.json",manifest)
    save(run/"manifest.json",{**manifest,"startedAt":"fixture"})
    save(run/"complete.json",{"recorded":len(starts)})
    save(run/"dispatches.jsonl",json_lines(starts))
    save(run/"requests.jsonl",json_lines(ends))
    save(folder/"references.jsonl",json_lines({**q,"answer":"synthetic reply"} for q in questions))
    stage_evidence(stage,False,root=root)
    for label in ("review-1","review-2"):
        path=folder/"reviews"/label
        save(path/"votes.jsonl",json_lines({"id":r["id"],"correct":True} for r in lines(path/"input.jsonl")))


class Evidence(unittest.TestCase):
    def test_once_only_confirmation_after_reconciled_blind_reviews(self):
        with TemporaryDirectory() as tmp,contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            for stage in SCREEN_STOPS:
                fixture(root,stage)
            lock = lock_from_evidence(D(40),root=root)
            self.assertEqual(lock["pairs"],160)
            self.assertEqual(lock["priorCny"],6.12)
            fixture(root,"confirmation",lock)
            result = stage_evidence("confirmation",True,root=root)
            self.assertTrue(result["confirmation"]["practicalFloor"])
            self.assertFalse(result["confirmation"]["ideal"])
            self.assertAlmostEqual(result["spentCny"],27.20)
            with self.assertRaisesRegex(ValueError,"already opened"):
                lock_from_evidence(D(50),root=root)
            path = root/"validation/reviews/review-1/votes.jsonl"
            path.write_text(path.read_text().replace("true","false",1))
            with self.assertRaisesRegex(ValueError,"adjudication"):
                stage_evidence("validation",True,root=root)
