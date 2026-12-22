"""R&D #140 learned forecaster: features known at t, month ends, the walk-forward cutoff (no outcome that is
not complete), portfolio results, the model on a planted signal, and the pre-registered verdict."""
import datetime
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import forecaster_study as fs  # noqa: E402


def trading_days(n, start="2005-01-03"):
    d, out = datetime.date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


def bars(days, closes, vols=None):
    return {"days": days, "idx": {d: i for i, d in enumerate(days)}, "c": list(closes),
            "o": list(closes), "h": list(closes), "l": list(closes), "v": list(vols or [1000.0] * len(days))}


class TestFeatures(unittest.TestCase):
    def setUp(self):
        rng = random.Random(1)
        self.days = trading_days(400)
        c = [100.0]
        for _ in range(399):
            c.append(c[-1] * (1 + rng.uniform(-0.02, 0.021)))
        self.b = bars(self.days, c)
        self.spy = bars(self.days, [200.0 * (1 + 0.0002 * i) for i in range(400)])

    def test_features_ignore_bars_after_t(self):
        t = 300
        f = fs.features_at(self.b, self.spy, t)
        future = bars(self.days, self.b["c"][:t + 1] + [1e6] * (399 - t), [1000.0] * (t + 1) + [1e9] * (399 - t))
        self.assertEqual(fs.features_at(future, self.spy, t), f)
        past = bars(self.days, self.b["c"][:t] + [self.b["c"][t] * 2] + self.b["c"][t + 1:])
        self.assertNotEqual(fs.features_at(past, self.spy, t)["ret_5"], f["ret_5"])

    def test_needs_252_sessions_and_a_spy_bar(self):
        self.assertIsNone(fs.features_at(self.b, self.spy, 251))
        self.assertIsNotNone(fs.features_at(self.b, self.spy, 252))
        spy = bars(self.days[:300], self.spy["c"][:300])
        self.assertIsNone(fs.features_at(self.b, spy, 350))

    def test_momentum_skips_the_last_month(self):
        f = fs.features_at(self.b, self.spy, 300)
        c, s = self.b["c"], self.spy["c"]
        want = ((c[279] / c[48] - 1) - (s[279] / s[48] - 1)) * 100
        self.assertAlmostEqual(f["mom_12_1"], want)

    def test_month_ends_and_rows_carry_a_complete_future_target(self):
        ends = fs.month_end_indices(self.days)
        self.assertTrue(all(self.days[i][:7] != self.days[i + 1][:7] for i in ends))
        rows = fs.build_rows("X", self.b, self.spy)
        r = rows[0]
        t = self.days.index(r["day"])
        self.assertEqual(r["exit"], self.days[t + fs.H])
        self.assertGreater(r["exit"], r["day"])


def row(day, exit_day, y=0.0, sym="A", **f):
    base = {k: 0.0 for k in fs.FEATURES}
    base.update(f)
    return {"sym": sym, "day": day, "exit": exit_day, "y": y, **base}


class TestWalkForward(unittest.TestCase):
    def test_train_set_holds_only_complete_outcomes(self):
        rows = [row("2012-01-31", "2012-02-29"), row("2011-12-30", "2012-01-30"), row("2011-12-30", "2012-01-31")]
        self.assertEqual([r["exit"] for r in fs.train_set(rows, "2012-01-31")], ["2012-01-30"])

    def test_no_fit_ever_sees_an_outcome_ending_on_or_after_the_decision(self):
        rows = []
        days = trading_days(2400, "2004-01-02")
        ends = fs.month_end_indices(days)
        for i in ends:
            if i + 20 < len(days):
                for s in range(25):
                    rows.append(row(days[i], days[i + 20], y=float(s), sym=f"S{s}"))
        seen = []

        def spy_fit(train, test):
            cutoff = min(r["day"] for r in test)
            seen.append(max(r["exit"] for r in train) < cutoff)
            return [r["y"] for r in test], fs.np.zeros(len(fs.FEATURES))
        out = fs.walk_forward(rows, test_start="2010-01", min_train_years=5, fit=spy_fit)
        self.assertTrue(out["months"])
        self.assertTrue(all(seen))
        self.assertTrue(min(out["months"]) >= "2010-01")


class TestMonthResult(unittest.TestCase):
    def test_portfolios_deciles_and_turnover(self):
        test = [row("2015-01-30", "2015-02-27", y=float(i), sym=f"S{i}", mom_12_1=float(-i)) for i in range(20)]
        pred = [float(i) for i in range(20)]
        r = fs.month_result(test, pred)
        self.assertAlmostEqual(r["top10"], sum(range(10, 20)) / 10)
        self.assertEqual(r["top1"], 19.0)
        self.assertAlmostEqual(r["universe"], 9.5)
        self.assertAlmostEqual(r["mom10"], sum(range(10)) / 10)
        self.assertAlmostEqual(r["ic"], 1.0)
        self.assertEqual(r["deciles"][9], 18.5)
        self.assertEqual(r["deciles"][0], 0.5)
        self.assertEqual(fs.turnover(None, ["A"]), 1.0)
        self.assertEqual(fs.turnover(["A", "B"], ["B", "C"]), 0.5)


class TestModel(unittest.TestCase):
    def test_the_model_finds_a_planted_interaction(self):
        rng = random.Random(7)
        def mk(n, day):
            out = []
            for i in range(n):
                a, b = rng.uniform(-1, 1), rng.uniform(-1, 1)
                out.append(row(day, day, y=(5.0 if a > 0 and b > 0 else 0.0) + rng.gauss(0, 1),
                               sym=f"S{i}", ret_20=a, vol_20=b))
            return out
        train, test = mk(3000, "2010-01-29"), mk(400, "2015-01-30")
        pred, gain = fs.fit_predict(train, test)
        r = fs.month_result(test, pred)
        self.assertGreater(r["top10"] - r["universe"], 2.0)
        self.assertEqual(len(gain), len(fs.FEATURES))

    def test_winsor_bounds(self):
        lo, hi = fs.winsor_bounds([float(i) for i in range(101)] + [1e6])
        self.assertEqual((lo, hi), (1.0, 99.0))


class TestVerdict(unittest.TestCase):
    OK = {"months": 150, "t": 2.4, "mean": 0.5, "mean_first": 0.4, "mean_second": 0.6}

    def test_works_only_when_every_gate_passes(self):
        self.assertEqual(fs.verdict(self.OK, 0.1, 0.2, 0.3), "FORECASTER_WORKS")
        for p in ({"months": 119}, {"t": 1.9}, {"mean_first": -0.1}, {"mean_second": -0.1}, {"t": None}):
            self.assertEqual(fs.verdict({**self.OK, **p}, 0.1, 0.2, 0.3), "INCONCLUSIVE", p)
        self.assertEqual(fs.verdict(self.OK, -0.1, 0.2, 0.3), "INCONCLUSIVE")    # loses to plain momentum
        self.assertEqual(fs.verdict(self.OK, 0.1, -0.1, 0.3), "INCONCLUSIVE")    # costs eat it
        self.assertEqual(fs.verdict(self.OK, 0.1, 0.2, -0.1), "INCONCLUSIVE")    # outliers carry it
        self.assertEqual(fs.verdict(self.OK, None, 0.2, 0.3), "INCONCLUSIVE")

    def test_summary_splits_at_2019(self):
        s = fs.summarize({"2018-12": 1.0, "2019-01": 3.0})
        self.assertEqual((s["mean_first"], s["mean_second"]), (1.0, 3.0))


if __name__ == "__main__":
    unittest.main()
