"""R&D #119 forward tracker: confirmed cells are re-found on new bars, new setups recorded once, outcomes
updated, and only setups made after the fit run are scored."""
import unittest
from datetime import date, timedelta

from aether.services.research import elliott_forward_app as T


def swings(n_cycles=30, steps=5, d0=date(2020, 1, 1)):
    path = []
    lvl = 100.0
    for i in range(n_cycles):
        path += [lvl, lvl * 1.12, lvl * 1.05]
        lvl *= 1.08 if i % 3 else 0.97
    c = []
    for a, b in zip(path, path[1:]):
        c += [a + (b - a) * k / steps for k in range(steps)]
    c.append(path[-1])
    d = [(d0 + timedelta(days=i)).isoformat() for i in range(len(c))]
    return d, list(c), list(c), c


class FakeBars:
    def __init__(self, data):
        self.data = data

    def ohlc(self, sym, as_of=None):
        if sym not in self.data:
            return [], [], [], []
        d, h, lo, c = self.data[sym]
        k = [i for i, x in enumerate(d) if as_of is None or x <= as_of]
        return [d[i] for i in k], [h[i] for i in k], [lo[i] for i in k], [c[i] for i in k]


class FakeStore:
    def __init__(self):
        self.saved, self.rows = {}, []

    def load(self, day):
        return self.saved.get(day)

    def save(self, day, snap):
        self.saved[day] = snap
        return "mem://" + day

    def append_log(self, rows):
        self.rows += rows


def fit(sym, stage, pattern="waveC", swing=0.04, mult=1.0, basis="close", tl="short"):
    return {"symbol": sym, "stage": stage, "timeline": tl, "pattern": pattern,
            "params": {"swing": swing, "multiple": mult, "basis": basis}}


class TestPieces(unittest.TestCase):
    def test_cells_merge_the_stages_that_chose_the_same_settings(self):
        reg = {"fits": [fit("X", "G0"), fit("X", "G1"), fit("X", "G2", mult=1.618), fit("Y", "G1")]}
        cs = T.cells(reg)
        self.assertEqual(len(cs), 3)
        self.assertEqual([c["stages"] for c in cs if c["symbol"] == "X" and c["params"]["multiple"] == 1.0][0],
                         ["G0", "G1"])

    def test_kind_and_status(self):
        r = {"date": "2026-12-20", "end": None, "open": True, "hit": None}
        self.assertEqual(T.kind_of(r, "2026-12-18"), "forward")
        self.assertEqual(T.kind_of(dict(r, date="2026-12-01"), "2026-12-18"), "carried")
        self.assertEqual(T.kind_of(dict(r, date="2026-12-01", end="2026-12-19"), "2026-12-18"), "carried")
        self.assertIsNone(T.kind_of(dict(r, date="2026-12-01", end="2026-12-18"), "2026-12-18"))
        self.assertIsNone(T.kind_of(dict(r, date="2026-12-01", open=False), "2026-12-18"))
        self.assertEqual(T.status_of(r), "open")
        self.assertEqual(T.status_of(dict(r, open=False)), "expired")
        self.assertEqual(T.status_of(dict(r, hit=True)), "hit")
        self.assertEqual(T.status_of(dict(r, hit=False)), "stopped")


class TestRun(unittest.TestCase):
    def setUp(self):
        self.data = {"X": swings()}
        self.d = self.data["X"][0]
        self.reg_day = self.d[len(self.d) // 2]
        self.reg = {"as_of": self.reg_day, "fits": [fit("X", "G0"), fit("X", "G1"), fit("GONE", "G1")]}

    def test_records_once_updates_outcomes_and_scores_forward_only(self):
        store = FakeStore()
        app = T.ElliottForward(FakeBars(self.data), store)
        mid = self.d[len(self.d) // 2 + 20]
        s1 = app.run(self.reg, as_of=mid, day="day1")
        self.assertEqual(s1["cells_watched"], 2)
        n1 = len(s1["setups"])
        self.assertGreater(n1, 0)
        for s in s1["setups"].values():
            self.assertEqual(s["first_seen"], "day1")
            self.assertEqual(s["stages"], ["G0", "G1"])
            self.assertTrue(s["date"] > self.reg_day or s["kind"] == "carried")
        new1 = [e for e in store.rows if e["event"] == "new"]
        self.assertTrue(all(e["run_at"] for e in store.rows))
        self.assertEqual(len(new1), n1)

        s2 = app.run(self.reg, as_of=self.d[-1], day="day2")
        self.assertGreater(len(s2["setups"]), n1)
        self.assertEqual(len([e for e in store.rows if e["event"] == "new"]), len(s2["setups"]))  # once each
        for s in s2["setups"].values():
            if s["kind"] == "forward" and s["first_seen"] == "day1":
                self.assertIn(s["status"], ("hit", "stopped", "expired", "open"))
        fwd = [s for s in s2["setups"].values() if s["kind"] == "forward"]
        done = [s for s in fwd if s["hit"] is not None]
        self.assertGreater(len(done), 0)
        sc = s2["score_forward"]
        self.assertEqual(sc["events"], len(done))
        self.assertEqual(sc["hits"], sum(1 for s in done if s["hit"]))
        resolved = [e for e in store.rows if e["event"] == "resolved"]
        self.assertEqual(len({e["key"] for e in resolved}), len(resolved))   # a setup resolves once
        for e in resolved:
            self.assertEqual(s2["setups"][e["key"]]["resolved_on"], e["day"])

        s3 = app.run(self.reg, as_of=self.d[-1], day="day3")       # same bars: nothing new, nothing resolved
        self.assertEqual(s3["events_today"], [])
        self.assertEqual(s3["score_forward"], sc)

    def test_setups_open_on_the_run_day_are_carried_and_kept_out_of_the_score(self):
        first = T.ElliottForward(FakeBars(self.data), FakeStore()).run(self.reg, as_of=self.d[-1], day="d")
        pick = next(s for s in first["setups"].values() if s["hit"] is not None and s["bars"] > 1)
        reg = dict(self.reg, as_of=pick["date"])            # the fit run happened on the day the setup began
        st = T.ElliottForward(FakeBars(self.data), FakeStore()).run(reg, as_of=self.d[-1], day="d")
        self.assertEqual(st["setups"][pick["key"]]["kind"], "carried")
        fwd = [s for s in st["setups"].values() if s["kind"] == "forward"]
        self.assertTrue(all(s["date"] > pick["date"] for s in fwd))
        self.assertEqual(st["score_forward"]["events"], sum(1 for s in fwd if s["hit"] is not None))
        self.assertLess(st["score_forward"]["events"],
                        sum(1 for s in st["setups"].values() if s["hit"] is not None))


if __name__ == "__main__":
    unittest.main()
