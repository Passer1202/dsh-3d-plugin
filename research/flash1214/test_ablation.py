"""Regression tests for the interrupted development ablation accounting."""
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from recover_ablation import payment_journal, snapshot


class TransportEvidence(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)/"runs"
        self.folder.mkdir()
        start = {"id":1,"attempt":"1-C-1/attempt-test","bodySha256":"a"*64,"startedAtMs":1797272946023}
        row = {**start,"activeAtStart":1,"concurrency":1,"networkMs":27,"model":"deepseek-flash",
               "status":200,"fingerprint":"same","responseIdSha256":"b"*64,"estimatedCny":0.00000902,
               "tokens":{"prompt_tokens":2,"completion_tokens":2,"prompt_cache_hit_tokens":1}}
        self.write("finished.json",{"attempts":2})
        self.write("dispatches.jsonl",start)
        self.write("requests.jsonl",row)
        (self.folder/"interrupted.jsonl").write_text("")
        fingerprint = sha256(json.dumps(start).encode()).hexdigest()
        (self.folder.parent/"send-witness.txt").write_text("dispatches "+fingerprint+"\n")
        self.plan = {"fingerprint":"same"}

    def write(self, name, obj):
        (self.folder/name).write_text(json.dumps(obj)+"\n")

    def check(self):
        return payment_journal(self.folder,1,self.plan,local_stops=1)

    def test_local_stop_is_never_billed_or_used_to_cover_missing_network_responses(self):
        self.assertEqual(len(self.check()),1)
        with self.assertRaises(ValueError):
            payment_journal(self.folder,1,self.plan)
        (self.folder/"requests.jsonl").write_text("")
        with self.assertRaises(ValueError):
            self.check()

    def test_unwitnessed_call_and_wrong_tariff_fail(self):
        row, = self.check()
        self.write("requests.jsonl",{**row,"estimatedCny":0})
        with self.assertRaises(ValueError):
            self.check()
        self.write("requests.jsonl",row)
        (self.folder.parent/"send-witness.txt").write_text("")
        with self.assertRaises(ValueError):
            self.check()

    def test_snapshot_binds_paths_as_well_as_contents(self):
        before = snapshot(self.folder)
        new = self.folder/"traces"
        new.mkdir()
        (new/"a.jsonl").write_text("one")
        first = snapshot(self.folder)
        self.assertNotEqual(before,first)
        (new/"a.jsonl").write_text("two")
        self.assertNotEqual(first,snapshot(self.folder))
        (new/"b.jsonl").write_text("one")
        (new/"a.jsonl").unlink()
        self.assertNotEqual(first,snapshot(self.folder))

    def test_unknown_fee_rejected_without_the_one_registered_gap(self):
        row, = self.check()
        gap = {k:v for k,v in row.items() if k not in ("responseIdSha256","tokens","model","fingerprint")}
        gap.update(estimatedCny=None,status=522)
        self.write("requests.jsonl",gap)
        with self.assertRaises(ValueError):
            self.check()
        registered = {"physical":1,"bodySha256":"a"*64,"status":522}
        self.assertEqual(payment_journal(self.folder,1,self.plan,registered,1)[0]["estimatedCny"],None)
        with self.assertRaises(ValueError):
            payment_journal(self.folder,1,self.plan,{**registered,"bodySha256":"c"*64},1)
