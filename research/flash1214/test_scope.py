"""Regression tests for visibility and the all-attempt cache sensitivity."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from study import scoped_evidence
from diagnostics import include_retry_tokens
from audit import invalid_argument


class Isolation(unittest.TestCase):
    def test_observe_argument_error_but_do_not_accept_outage(self):
        error={"type":"tool","tool":"search","error":True,"result":None,
               "failure":{"message":"BM25 request failed with HTTP 400"}}
        self.assertTrue(invalid_argument(error))
        self.assertFalse(invalid_argument(dict(error,source="pivot")))
        self.assertFalse(invalid_argument(dict(error,result=[{"docid":"not-evidence"}])))
        self.assertFalse(invalid_argument(dict(error,failure={"message":"Local BM25 service unavailable"})))

    def test_only_parse_in_scope(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"judgments"
            path.write_text("123 NOT A SCORE\n1234 0 source 1\n1234 0 wrong 0\n777\n")
            self.assertEqual(scoped_evidence(path,["1234"]),{"1234":{"source"}})
            for bad in [[],["1234","555"],["123"],["bad"]]:
                with self.assertRaises(ValueError):
                    scoped_evidence(path,bad)

    def test_retry_included_once(self):
        tokens={"inputTokens":30,"cachedInputTokens":10,"outputTokens":5}
        rows={"7":{"candidate":dict(tokens,requests=1)}}
        include_retry_tokens(rows,[dict(tokens,trial="7-C-1",published=value) for value in [True,False]])
        self.assertEqual(rows["7"]["candidate"],
                         {"inputTokens":60,"cachedInputTokens":20,"outputTokens":10,"requests":1})
