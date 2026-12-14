"""The public verifier must reject partial, mismatched and incorrectly priced rows."""
from copy import deepcopy
import unittest
from study import read
from verify_stages import DIRECTORY, check_records


class PublishedStudy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = [read(DIRECTORY/"transfer1"/(name+".json")) for name in
                    ("closure","scored","diagnostics","plan")]

    def test_complete(self):
        check_records(*self.rows,"balanced",list(self.rows[1]["official"]))

    def test_tampering(self):
        ids=list(self.rows[1]["official"])
        for variant in ("fee","step","scope","evidence","review","spend","attempt","score"):
            with self.subTest(variant=variant):
                receipt,scored,diag,plan=deepcopy(self.rows)
                if variant=="fee":
                    receipt["attempts"][0]["cny"]+=.01
                elif variant=="step":
                    diag["questions"][ids[0]]["candidate"]["requests"]+=1
                elif variant=="scope":
                    diag["questions"].pop(ids[-1])
                elif variant=="evidence":
                    diag["questions"][ids[0]]["candidate"]["openedEvidence"]=10000
                elif variant=="review":
                    scored["review"]["outputs"]-=1
                elif variant=="spend":
                    plan["flashStopCny"]=.1
                elif variant=="attempt":
                    receipt["attempts"].pop()
                else:
                    diag["arms"]["candidate"]["correct"]+=1
                with self.assertRaises(ValueError):
                    check_records(receipt,scored,diag,plan,"balanced",ids)
