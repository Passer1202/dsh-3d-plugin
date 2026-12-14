"""Synthetic, network-free tests of the post-grading reading diagnostic."""
import unittest

from reading_opportunities import inspect


def turn(*docs, notice=None, read=None):
    events = [{"type": "usage"}]
    if docs:
        events.append({"type": "tool", "tool": "search", "result": [{"docid": d} for d in docs]})
    if read:
        events.append({"type": "tool", "tool": "get_document", "result": {"docid": read}})
    if notice is not None:
        events.extend([{"type": "detection", "reminder": {"message": "open a source"},
                        "candidate": {"unopened": notice}},
                       {"type": "reminder", "message": "open a source"}])
    return events


def check(*turns, labels=("a",), opened=0, retrieved=1, correct=False):
    events = sum(turns, [])
    row = {"requests": len(turns), "reminders": sum(e["type"] == "reminder" for e in events),
           "openedEvidence": opened, "retrieved": retrieved, "correct": correct}
    return inspect(events, set(labels), row)


class OpportunitiesTest(unittest.TestCase):
    def test_only_the_offered_relevant_document_counts(self):
        start = turn("a", "b", notice=["a"])
        measures, _ = check(start, turn(read="b"), turn(), turn(read="a"),
                            labels=("a", "b"), opened=2, retrieved=2)
        self.assertEqual(measures["readWithinTwo"], 0)
        self.assertEqual(measures["readLaterOrWithinTwo"], 1)
        measures, _ = check(start, turn(), turn(read="a"), opened=1)
        self.assertEqual(measures["readWithinTwo"], 1)
        measures, _ = check(start, turn(read="b"), labels=("a", "b"), opened=1, retrieved=2)
        self.assertEqual(measures["readLaterOrWithinTwo"], 0)

    def test_no_hindsight_or_multiple_classification(self):
        self.assertEqual(check(turn("a"), turn())[1], "noNotice")
        self.assertEqual(check(turn("b", notice=["b"]), turn("a"))[1], "retrievedAfterLastNotice")
        self.assertEqual(check(turn("b", "a", notice=["b"]), turn())[1], "availableButNotOffered")
        pair = [turn("a", "b", notice=["a"]), turn("c", notice=["b"]), turn()]
        counts, gap = check(*pair)
        self.assertEqual(gap, "offered")
        self.assertEqual((counts["available"], counts["shown"]), (2, 1))
        self.assertIsNone(check(*pair, correct=True)[1])

    def test_reject_future_read_duplicate_and_undelivered_leads(self):
        for turns in [(turn("b", notice=["a"]), turn("a")),
                      (turn("a", notice=["a", "a"]), turn()),
                      (turn("a", notice=["a"]), turn(notice=["a"]), turn()),
                      (turn("a"), turn(read="a"), turn(notice=["a"]), turn()),
                      (turn("a", notice=["a"])[:-1], turn()),
                      (turn("a", notice=["a"]),)]:
            with self.assertRaises(ValueError):
                check(*turns)


if __name__ == "__main__":
    unittest.main()
