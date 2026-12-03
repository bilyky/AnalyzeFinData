"""R&D #136 earnings-drift portfolio: event window, the slot simulator, the stop, the verdict."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import earnings_drift_portfolio_study as ep  # noqa: E402

CAL = [f"2020-01-{d:02d}" for d in range(1, 21)]
SPY = {d: 100.0 for d in CAL}


def ev(sym, entry, exit_, prices, reaction=0.06, stop=None):
    return {"sym": sym, "entry": entry, "exit": exit_, "reaction": reaction, "stop": stop, "px": prices}


class TestMakeEvent(unittest.TestCase):
    def test_entry_is_the_next_session_and_exit_h_later(self):
        old = ep.H
        ep.H = 3
        self.addCleanup(setattr, ep, "H", old)
        days = CAL[:10]
        closes = [10.0 + k for k in range(10)]
        e = ep.make_event("X", days, closes, [1.0] * 10, 2, 0.07)
        self.assertEqual(e["entry"], days[3])
        self.assertEqual(e["exit"], days[6])
        self.assertAlmostEqual(e["stop"], 13.0 - 2.5)
        self.assertIsNone(ep.make_event("X", days, closes, [1.0] * 10, 8, 0.07))   # no session after the entry


class TestSimulate(unittest.TestCase):
    def test_one_slot_gain_with_costs_and_spy_flat(self):
        e = ev("A", CAL[1], CAL[3], {CAL[1]: 10.0, CAL[2]: 11.0, CAL[3]: 12.0})
        curve = ep.simulate([e], CAL[:5], SPY, use_stop=False)
        size = 1 / ep.N_SLOTS
        expect = 1 - size + size * (1 - ep.COST) * 1.2 * (1 - ep.COST)
        self.assertAlmostEqual(curve[-1][1], expect)

    def test_filler_follows_spy_and_cash_does_not(self):
        spy = {d: 100.0 + k for k, d in enumerate(CAL[:3])}
        self.assertAlmostEqual(ep.simulate([], CAL[:3], spy, False)[-1][1], 1.02)
        self.assertAlmostEqual(ep.simulate([], CAL[:3], spy, False, spy_filler=False)[-1][1], 1.0)

    def test_stop_exits_at_the_first_close_under_it(self):
        e = ev("A", CAL[1], CAL[6], {CAL[k]: p for k, p in zip(range(1, 7), [10, 9, 7, 12, 13, 14], strict=True)},
               stop=8.0)
        size = 1 / ep.N_SLOTS
        stopped = ep.simulate([e], CAL[:8], SPY, use_stop=True)[-1][1]
        held = ep.simulate([e], CAL[:8], SPY, use_stop=False)[-1][1]
        self.assertAlmostEqual(stopped, 1 - size + size * (1 - ep.COST) * 0.7 * (1 - ep.COST))
        self.assertAlmostEqual(held, 1 - size + size * (1 - ep.COST) * 1.4 * (1 - ep.COST))

    def test_slots_full_takes_the_largest_reactions(self):
        old = ep.N_SLOTS
        ep.N_SLOTS = 2
        self.addCleanup(setattr, ep, "N_SLOTS", old)
        up = {CAL[1]: 10.0, CAL[2]: 20.0}
        flat = {CAL[1]: 10.0, CAL[2]: 10.0}
        evs = [ev("SMALL", CAL[1], CAL[2], up, reaction=0.05),
               ev("BIG1", CAL[1], CAL[2], flat, reaction=0.20),
               ev("BIG2", CAL[1], CAL[2], flat, reaction=0.10)]
        end = ep.simulate(evs, CAL[:3], SPY, use_stop=False)[-1][1]
        self.assertLess(end, 1.0)                          # SMALL (the doubler) was skipped: no gain


class TestDecide(unittest.TestCase):
    def test_verdicts(self):
        self.assertEqual(ep.decide({"a": {"both": 0.8, "cagr": 0.9}, "b": {"both": 0.85, "cagr": 0.9}}), "BEATS_SPY")
        self.assertEqual(ep.decide({"a": {"both": 0.9, "cagr": 0.9}, "b": {"both": 0.5, "cagr": 0.9}}), "INCONCLUSIVE")
        self.assertEqual(ep.decide({"a": {"both": 0.1, "cagr": 0.2}, "b": {"both": 0.0, "cagr": 0.1}}), "LOSES")
        self.assertEqual(ep.decide({"a": {"both": 0.1, "cagr": 0.2}, "b": {"both": 0.0, "cagr": 0.3}}), "INCONCLUSIVE")


if __name__ == "__main__":
    unittest.main()
