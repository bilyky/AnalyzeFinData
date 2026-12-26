"""R&D #107 study 2: the random-entry control set and the verdict."""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import core_satellite_control_study as cc  # noqa: E402

DAYS = [f"2020-01-{d:02d}" for d in range(1, 31)] + [f"2020-02-{d:02d}" for d in range(1, 29)]


class TestControl(unittest.TestCase):
    def setUp(self):
        spy = {d: 100.0 for d in DAYS}
        self.ok = cc.eligible(DAYS, spy)
        closes = [10.0 + k * 0.1 for k in range(len(DAYS))]
        self.per = {"A": (DAYS, closes, [1.0] * len(DAYS), self.ok), "B": (DAYS, closes, [1.0] * len(DAYS), self.ok)}

    def test_eligible_needs_volume_history_and_room_at_the_end(self):
        self.assertEqual(self.ok[0], cc.eds.VOL_WIN)
        self.assertEqual(self.ok[-1], len(DAYS) - 3)

    def test_counts_per_symbol_and_entries_inside_the_window(self):
        ev = cc.control_events(self.per, {"A": 3, "B": 2}, random.Random(1), "2020-01-25", "2020-02-20")
        self.assertEqual(sum(e["sym"] == "A" for e in ev), 3)
        self.assertEqual(sum(e["sym"] == "B" for e in ev), 2)
        self.assertTrue(all("2020-01-25" <= e["entry"] <= "2020-02-20" for e in ev))

    def test_same_seed_same_set(self):
        a = cc.control_events(self.per, {"A": 4}, random.Random(7), DAYS[0], DAYS[-1])
        b = cc.control_events(self.per, {"A": 4}, random.Random(7), DAYS[0], DAYS[-1])
        self.assertEqual([e["entry"] for e in a], [e["entry"] for e in b])

    def test_empty_pool_gives_no_events(self):
        self.assertEqual(cc.control_events(self.per, {"A": 2}, random.Random(1), "2021-01-01", "2021-02-01"), [])


class TestDecide(unittest.TestCase):
    def test_verdicts(self):
        self.assertEqual(cc.decide({"a": 0.8, "b": 0.9}), "TIMING_EDGE")
        self.assertEqual(cc.decide({"a": 0.8, "b": 0.79}), "INCONCLUSIVE")
        self.assertEqual(cc.decide({"a": 0.5, "b": 0.2}), "LIST_EFFECT")
        self.assertEqual(cc.decide({"a": 0.51, "b": 0.2}), "INCONCLUSIVE")


if __name__ == "__main__":
    unittest.main()
