"""Tests for scripts/monitoring/invest_plan.py: step states and how fills cover steps, the
wait-a-day rule after a big market drop, the RSP-stretched swap, stops on fills, the
sell-window countdown, and "never act when not sure" on stale or missing prices.
All plan values are placeholders (2030 dates, round amounts), not a real plan."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "monitoring"))
import invest_plan as ip  # noqa: E402

D = datetime.date
TODAY = D(2030, 3, 6)                       # a Wednesday; the last completed session is Tue 03-05


def _bars(closes, end=D(2030, 3, 5)):
    """Daily bars on consecutive sessions ending on `end`."""
    days, d = [], end
    while len(days) < len(closes):
        if ip.market_calendar.is_session(d):
            days.append(d.isoformat())
        d -= datetime.timedelta(days=1)
    days.reverse()
    return {"days": days, "idx": {x: i for i, x in enumerate(days)}, "c": list(closes), "o": list(closes),
            "h": list(closes), "l": list(closes), "v": [1.0] * len(closes)}


PLAN = {"steps": [{"date": "2030-03-06", "amount": 2000, "buy": "SPY"},
                  {"date": "2030-03-13", "amount": 2000, "buy": "RSP (SPY if RSP is stretched)"}],
        "rules": {"wait_if_market_day": -0.02, "index_stop": -0.08, "sell_from": "2030-04-15",
                  "sell_to": "2030-04-22", "latest_sell": "2030-04-29"}, "fills": []}
FLAT = _bars([100.0] * 80)


def _fill(date, amount, symbol="SPY", price=100.0):
    return {"date": date, "symbol": symbol, "shares": amount / price, "price": price}


class TestSteps(unittest.TestCase):
    def test_states(self):
        s = ip.step_status(PLAN, D(2030, 3, 13), [_fill("2030-03-06", 2000)])
        self.assertEqual([x["state"] for x in s], ["done", "due today"])
        self.assertEqual([x["state"] for x in ip.step_status(PLAN, D(2030, 3, 14), [])], ["overdue", "overdue"])
        self.assertEqual([x["state"] for x in ip.step_status(PLAN, D(2030, 3, 5), [])], ["later", "later"])

    def test_fills_cover_only_steps_on_or_before_their_date(self):
        early = [_fill("2030-03-01", 4000, symbol="XYZ")]                # before every step: covers nothing
        self.assertEqual([x["state"] for x in ip.step_status(PLAN, D(2030, 3, 14), early)], ["overdue", "overdue"])
        mid = [_fill("2030-03-10", 4000)]                                 # covers the first step only
        self.assertEqual([x["state"] for x in ip.step_status(PLAN, D(2030, 3, 14), mid)], ["done", "overdue"])

    def test_rounding_slack_is_one_percent_of_the_step(self):
        # fractional shares leave a few dollars: 3.3 sh @ 600 = 1980 covers a 2000 step (1% = 20)
        frac = {"date": "2030-03-06", "symbol": "SPY", "shares": 3.3, "price": 600.0}
        self.assertEqual(ip.step_status(PLAN, TODAY, [frac])[0]["state"], "done")
        self.assertEqual(ip.step_status(PLAN, TODAY, [_fill("2030-03-06", 1981.0)])[0]["state"], "done")
        self.assertEqual(ip.step_status(PLAN, TODAY, [_fill("2030-03-06", 1979.0)])[0]["state"], "due today")
        small = {**PLAN, "steps": [{"date": "2030-03-06", "amount": 50, "buy": "SPY"}]}     # $1 floor
        self.assertEqual(ip.step_status(small, TODAY, [_fill("2030-03-06", 49.2)])[0]["state"], "done")
        self.assertEqual(ip.step_status(small, TODAY, [_fill("2030-03-06", 48.5)])[0]["state"], "due today")

    def test_a_partly_filled_step_buys_what_is_left(self):
        r = ip.check({**PLAN, "fills": [_fill("2030-03-06", 1200.0)]}, TODAY, {"SPY": FLAT, "RSP": FLAT})
        self.assertEqual(r["steps"][0]["left"], 800.0)
        self.assertIn("BUY step 2030-03-06: $800 left of $2,000 SPY", r["actions"][0])
        self.assertEqual(ip.step_status(PLAN, TODAY, [])[0]["left"], 2000)

    def test_step_on_a_market_holiday(self):
        plan = {**PLAN, "steps": [{"date": "2026-11-26", "amount": 1000, "buy": "SPY"}]}   # Thanksgiving
        r = ip.check(plan, D(2026, 11, 26), {"SPY": _bars([100.0] * 80, end=D(2026, 11, 25)), "RSP": None})
        self.assertEqual(r["actions"], ["Nothing to do today."])
        self.assertIn("falls on a market holiday", r["notes"][0])

    def test_due_step_buys(self):
        r = ip.check(PLAN, TODAY, {"SPY": FLAT, "RSP": FLAT})
        self.assertEqual(r["actions"], ["BUY step 2030-03-06: $2,000 SPY (limit order)"])

    def test_wait_a_day_after_a_big_market_drop(self):
        drop = _bars([100.0] * 79 + [97.9])                                   # -2.1%
        r = ip.check(PLAN, TODAY, {"SPY": drop, "RSP": FLAT})
        self.assertTrue(r["actions"][0].startswith("WAIT a day: SPY fell -2.1%"))
        plan = {**PLAN, "rules": {**PLAN["rules"], "wait_if_market_day": -0.25}}   # exact in floating point
        edge = _bars([100.0] * 79 + [75.0])                                   # exactly the threshold: wait
        self.assertTrue(ip.check(plan, TODAY, {"SPY": edge, "RSP": FLAT})["actions"][0].startswith("WAIT"))

    def test_rsp_step_when_rsp_is_stretched(self):
        hot = _bars([100.0] * 70 + [100.0 + k for k in range(1, 11)], end=D(2030, 3, 12))
        r = ip.check(PLAN, D(2030, 3, 13), {"SPY": _bars([100.0] * 80, end=D(2030, 3, 12)), "RSP": hot})
        due = [a for a in r["actions"] if "2030-03-13" in a][0]
        self.assertIn("is stretched (RSI 100", due)                          # the warning, not the step label


class TestFillsAndWindow(unittest.TestCase):
    def test_index_stop_and_winner_stop(self):
        fills = [{"date": "2030-03-06", "symbol": "SPY", "shares": 10, "price": 100.0},
                 {"date": "2030-03-13", "symbol": "ABC", "shares": 10, "price": 50.0, "stop": 45.0}]
        st = ip.fill_status(fills, {"SPY": 92.0, "ABC": 46.0}, -0.08)
        self.assertEqual([(f["stopped"], round(f["stop"], 2)) for f in st], [(True, 92.0), (False, 45.0)])
        self.assertAlmostEqual(st[0]["pnl"], -80.0)
        self.assertFalse(ip.fill_status(fills, {"SPY": 92.01, "ABC": 45.0}, -0.08)[0]["stopped"])
        self.assertTrue(ip.fill_status(fills, {"SPY": 99.0, "ABC": 45.0}, -0.08)[1]["stopped"])

    def test_index_stop_follows_the_average_cost(self):
        # Owner 2026-11-20: buying more SPY moves its stop to 8% under the new average, for every lot.
        fills = [{"date": "2030-03-06", "symbol": "SPY", "shares": 10, "price": 100.0},
                 {"date": "2030-03-13", "symbol": "SPY", "shares": 10, "price": 90.0}]
        st = ip.fill_status(fills, {"SPY": 88.0}, -0.08)
        self.assertEqual([round(f["stop"], 2) for f in st], [87.4, 87.4])          # 95 * 0.92
        self.assertEqual([f["stopped"] for f in st], [False, False])                # the first lot alone would be
        self.assertTrue(ip.fill_status(fills, {"SPY": 88.0}, -0.08, basis="lot")[0]["stopped"])   # stopped at 92

    def test_one_sell_for_the_whole_symbol(self):
        plan = {**PLAN, "fills": [{"date": "2030-03-06", "symbol": "SPY", "shares": 10, "price": 100.0},
                                  {"date": "2030-03-13", "symbol": "SPY", "shares": 10, "price": 90.0}]}
        falling = [120.0 - 0.4 * i for i in range(80)]            # lows only fall: no confirmed support anywhere
        falling[-1] = 87.0
        r = ip.check(plan, D(2030, 3, 20), {"SPY": _bars(falling, end=D(2030, 3, 19)), "RSP": FLAT})
        sells = [a for a in r["actions"] if a.startswith(("SELL SPY", "WAIT (not sure): SELL SPY"))]
        self.assertEqual(len(sells), 1)
        self.assertIn("all 20 sh", sells[0])
        self.assertIn("8% under the average cost 95.00", sells[0])

    def test_support_but_never_closer_than_8_percent(self):
        # Owner 2026-11-20: the stop sits at support (x 0.99, the game's rule) only when that is at least 8% down.
        fills = [{"date": "2030-03-06", "symbol": "SPY", "shares": 10, "price": 100.0}]
        closes = [100.0] * 30 + [97, 95, 93, 91, 93, 95, 97, 99] + [100.0] * 2      # a confirmed swing low at 91
        bars = _bars(closes, end=D(2030, 3, 6))
        self.assertEqual(ip.entry_support(fills, "SPY", bars), 91)
        st = ip.fill_status(fills, {"SPY": 90.5}, -0.08, supports={"SPY": 91.0})    # 90.09 is below 92: support
        self.assertEqual((st[0]["stop"], st[0]["stop_source"], st[0]["stopped"]), (90.09, "support", False))
        st = ip.fill_status(fills, {"SPY": 93.0}, -0.08, supports={"SPY": 96.0})    # support 95.04 too close: 8%
        self.assertEqual((round(st[0]["stop"], 2), st[0]["stop_source"], st[0]["stopped"]), (92.0, "pct", False))
        st = ip.fill_status(fills, {"SPY": 69.0}, -0.08, supports={"SPY": 60.0})    # support 59.40: capped at 30%
        self.assertEqual((round(st[0]["stop"], 2), st[0]["stop_source"], st[0]["stopped"]), (70.0, "cap", True))
        st = ip.fill_status(fills, {"SPY": 75.0}, -0.08, supports={"SPY": 60.0}, index_stop_max=-0.20)
        self.assertEqual(round(st[0]["stop"], 2), 80.0)
        st = ip.fill_status(fills, {"SPY": 91.5}, -0.08, supports={"SPY": None})
        self.assertEqual((round(st[0]["stop"], 2), st[0]["stop_source"], st[0]["stopped"]), (92.0, "pct", True))

    def test_support_ignores_bars_after_the_last_buy(self):
        fills = [{"date": "2030-03-06", "symbol": "SPY", "shares": 10, "price": 100.0}]
        later = [100.0] * 40 + [97, 95, 93, 91, 93, 95, 97, 99]          # the swing low forms after the buy
        self.assertIsNone(ip.entry_support(fills, "SPY", _bars(later, end=D(2030, 3, 18))))

    def test_sell_window(self):
        plan = {**PLAN, "fills": [_fill("2030-03-06", 100)]}
        r = ip.check(plan, D(2030, 4, 15), {"SPY": _bars([100.0] * 80, end=D(2030, 4, 12)), "RSP": FLAT})
        self.assertIn("SELL WINDOW: sell the plan's lots with limit orders by 2030-04-22 (latest 2030-04-29)",
                      r["actions"])
        r = ip.check(plan, D(2030, 4, 1), {"SPY": _bars([100.0] * 80, end=D(2030, 3, 29)), "RSP": FLAT})
        self.assertIn("14 days to the sell window", r["notes"][0])

    def test_long_term_lots_skip_the_sell_window_but_share_the_stop(self):
        # Owner 2026-11-21: new money held into next year sits in the same plan, marked "hold": "long".
        plan = {**PLAN, "fills": [_fill("2030-03-06", 100),
                                  {"date": "2030-04-01", "symbol": "SPY", "shares": 1, "price": 80.0, "hold": "long"}]}
        r = ip.check(plan, D(2030, 4, 15), {"SPY": _bars([100.0] * 80, end=D(2030, 4, 12)), "RSP": FLAT})
        win = [a for a in r["actions"] if "SELL WINDOW" in a]
        self.assertEqual(len(win), 1)
        self.assertIn("keep the 1 long-term lot(s) (SPY)", win[0])
        self.assertEqual({round(f["avg_cost"], 2) for f in r["fills"]}, {90.0})          # (1x100 + 1x80) / 2
        only_long = {**PLAN, "fills": [plan["fills"][1]]}
        r = ip.check(only_long, D(2030, 4, 15), {"SPY": _bars([100.0] * 80, end=D(2030, 4, 12)), "RSP": FLAT})
        self.assertFalse([a for a in r["actions"] if "SELL WINDOW" in a])

    def test_long_term_lots_never_cover_a_step(self):
        long_fill = {"date": "2030-03-06", "symbol": "SPY", "shares": 20, "price": 100.0, "hold": "long"}
        r = ip.check({**PLAN, "fills": [long_fill]}, TODAY, {"SPY": FLAT, "RSP": FLAT})
        self.assertEqual(r["steps"][0]["state"], "due today")

    def test_sell_window_needs_holdings(self):
        r = ip.check(PLAN, D(2030, 4, 15), {"SPY": _bars([100.0] * 80, end=D(2030, 4, 12)), "RSP": FLAT})
        self.assertFalse([a for a in r["actions"] if "SELL WINDOW" in a])


class TestOdds(unittest.TestCase):
    """Owner 2026-11-21: every index holding shows the win/loss odds of today's setup (descriptive)."""

    def test_counts_past_setups_in_the_same_band_without_look_ahead(self):
        # 100 flat, a drop to 90 (10% under the 50-day), a recovery to 100, repeated; today is in the drop.
        cycle = [100.0] * 60 + [90.0] * 5 + [100.0] * 60
        closes = cycle * 3 + [100.0] * 60 + [90.0]
        o = ip.odds(closes)
        self.assertEqual(o["bucket"], "8%+ under the 50-day average")
        self.assertEqual(o["n"], 3)                       # one per past drop (5 days each, 20+ apart)
        self.assertEqual((o["p_up"], o["p_up_first"], o["p_down_first"]), (1.0, 1.0, 0.0))
        self.assertAlmostEqual(o["median"], 100 / 90 - 1)
        self.assertEqual(ip.odds(closes + [50.0] * 70, len(closes) - 1), o)   # later bars change nothing

    def test_short_history_and_no_past_setup(self):
        self.assertIsNone(ip.odds([100.0] * 40))
        self.assertEqual(ip.odds([100.0] * 200 + [80.0])["n"], 0)

    def test_check_adds_one_odds_note_per_index_fund(self):
        cycle = [100.0] * 60 + [90.0] * 5 + [100.0] * 60
        spy = _bars(cycle * 3 + [100.0] * 60 + [90.0], end=D(2030, 3, 5))
        plan = {**PLAN, "fills": [_fill("2030-03-01", 100)]}
        r = ip.check(plan, TODAY, {"SPY": spy, "RSP": FLAT})
        notes = [n for n in r["notes"] if n.startswith("SPY odds")]
        self.assertEqual(len(notes), 1)
        self.assertIn("n=3, descriptive", notes[0])
        self.assertIn("-8% first 0%, +8% first 100%", notes[0])
        self.assertEqual(r["odds"]["SPY"]["n"], 3)


class TestNotSure(unittest.TestCase):
    def test_a_holding_older_than_spy_is_a_doubt(self):
        plan = {**PLAN, "fills": [{"date": "2030-02-20", "symbol": "RSP", "shares": 10, "price": 100.0}]}
        r = ip.check(plan, TODAY, {"SPY": FLAT, "RSP": _bars([100.0] * 80, end=D(2030, 3, 1))})
        self.assertIn("price bars for RSP end before SPY's (2030-03-05): refresh first", r["doubts"])

    def test_stale_prices_turn_buys_and_sells_into_wait(self):
        stale = _bars([100.0] * 79 + [96.0], end=D(2030, 2, 26))           # last bar a week old
        plan = {**PLAN, "fills": [{"date": "2030-03-06", "symbol": "SPY", "shares": 10, "price": 105.0}]}
        r = ip.check(plan, TODAY, {"SPY": stale, "RSP": FLAT})
        self.assertIn("price cache is 5 session(s) old", r["doubts"][0])
        self.assertTrue(r["actions"])
        self.assertTrue(all(a.startswith("WAIT") for a in r["actions"]), r["actions"])

    def test_up_to_date_cache_has_no_doubt(self):
        self.assertEqual(ip.sessions_behind("2030-03-05", TODAY), 0)
        self.assertEqual(ip.sessions_behind("2030-03-06", TODAY), 0)       # after the close
        self.assertEqual(ip.sessions_behind("2030-03-01", TODAY), 2)       # Mon + Tue missing
        self.assertEqual(ip.sessions_behind("2026-11-25", D(2026, 11, 27)), 0)   # Thanksgiving in between

    def test_holding_without_bars_is_a_doubt(self):
        plan = {**PLAN, "fills": [{"date": "2030-03-06", "symbol": "ZZZ", "shares": 1, "price": 10.0, "stop": 9.0}]}
        r = ip.check(plan, TODAY, {"SPY": FLAT, "RSP": FLAT, "ZZZ": None})
        self.assertIn("no price bars for ZZZ", r["doubts"][0])
        self.assertTrue(all(a.startswith("WAIT") for a in r["actions"]), r["actions"])


RIDE = {"status": "paused_until_drop", "steps_left": 3, "step": {"SPY": 1000, "RSP": 1000},
        "day_drop": 0.02, "under_last_buy": 0.05, "markers": ["rubber_band"]}
RIDE_PLAN = {**PLAN, "steps": [], "ride": RIDE,
             "fills": [{**_fill("2030-02-01", 1000, price=100.0), "hold": "long"}]}


class TestRideDropTriggers(unittest.TestCase):
    def ride_action(self, spy, qqq=FLAT, plan=RIDE_PLAN, today=TODAY):
        r = ip.check(plan, today, {"SPY": spy, "RSP": FLAT, "QQQ": qqq})
        return [a for a in r["actions"] if "RIDE" in a], r

    def test_quiet_market_stays_paused(self):
        acts, r = self.ride_action(FLAT)
        self.assertEqual(acts, [])
        self.assertTrue(any(n.startswith("ride paused until a drop (3 step(s) left)") for n in r["notes"]))

    def test_a_2_percent_down_day(self):
        acts, _ = self.ride_action(_bars([100.0] * 79 + [97.9]))
        self.assertEqual(len(acts), 1)
        self.assertIn("spy_day_drop", acts[0])
        self.assertIn("buy ONE step (SPY $1,000, RSP $1,000)", acts[0])

    def test_5_percent_under_the_last_buy_not_the_high(self):
        slide = _bars([110.0] * 40 + [96.0 - 0.005 * k for k in range(40)])   # far under the 110 high, small days
        acts, _ = self.ride_action(slide)
        self.assertEqual(acts, [])                                        # 4% under the 100 buy: no trigger
        deeper = _bars([110.0] * 40 + [95.0 - 0.005 * k for k in range(40)])
        acts, _ = self.ride_action(deeper)
        self.assertIn("spy_under_last_buy", acts[0])

    def test_rubber_band_on_spy_or_qqq(self):
        rb = _bars([100.0] * 75 + [101.0, 100.6, 100.3, 100.1, 100.0])        # 4 small reds: not exactly 3
        acts, _ = self.ride_action(rb)
        self.assertEqual(acts, [])
        rb3 = _bars([100.0] * 76 + [101.0, 100.7, 100.4, 100.2])              # exactly 3 reds, each under 2%
        acts, _ = self.ride_action(FLAT, qqq=rb3)
        self.assertIn("rubber_band_QQQ", acts[0])
        acts, _ = self.ride_action(rb3)
        self.assertIn("rubber_band_SPY", acts[0])

    def test_no_steps_left_or_not_paused(self):
        drop = _bars([100.0] * 79 + [97.9])
        done = {**RIDE_PLAN, "ride": {**RIDE, "steps_left": 0}}
        self.assertEqual(self.ride_action(drop, plan=done)[0], [])
        active = {**RIDE_PLAN, "ride": {**RIDE, "status": "active"}}
        acts, r = self.ride_action(drop, plan=active)
        self.assertEqual(acts, [])
        self.assertFalse(any("ride paused" in n for n in r["notes"]))

    def test_stale_bars_turn_the_buy_into_a_wait(self):
        drop = _bars([100.0] * 79 + [97.9], end=D(2030, 3, 1))                # 2 sessions behind
        r = ip.check(RIDE_PLAN, TODAY, {"SPY": drop, "RSP": _bars([100.0] * 80, end=D(2030, 3, 1)), "QQQ": FLAT})
        self.assertTrue(any(a.startswith("WAIT (not sure): RIDE") for a in r["actions"]), r["actions"])

    def test_exact_thresholds_fire(self):
        ride = {**RIDE, "day_drop": 0.25, "under_last_buy": 0.25}              # exact in floating point
        fills = RIDE_PLAN["fills"]
        fired, _s, _d = ip.ride_triggers({"SPY": _bars([100.0] * 79 + [75.0]), "QQQ": FLAT}, ride, fills)
        self.assertIn("spy_day_drop", fired)                                  # exactly -25% on the day
        self.assertIn("spy_under_last_buy", fired)                            # exactly 25% under the 100 buy
        fired, _s, _d = ip.ride_triggers({"SPY": _bars([100.0] * 79 + [75.01]), "QQQ": FLAT}, ride, fills)
        self.assertEqual(fired, [])                                           # a hair above both lines

    def test_the_last_long_spy_buy_is_the_reference(self):
        fills = [{**_fill("2030-02-20", 1000, price=100.0), "hold": "long"},   # later in time, listed first
                 {**_fill("2030-01-10", 1000, price=120.0), "hold": "long"},
                 {**_fill("2030-02-25", 1000, price=200.0)},                    # not a ride lot: ignored
                 {**_fill("2030-02-26", 1000, symbol="RSP", price=200.0), "hold": "long"}]   # not SPY: ignored
        spy = _bars([100.0] * 40 + [96.0 - 0.005 * k for k in range(40)])     # ~4.2% under 100, far under 120 / 200
        fired, status, _d = ip.ride_triggers({"SPY": spy, "QQQ": FLAT}, RIDE, fills)
        self.assertNotIn("spy_under_last_buy", fired)
        self.assertIn("4.2% under the last ride buy", status)

    def test_a_stale_or_missing_marker_fund_is_a_doubt(self):
        rb3 = _bars([100.0] * 76 + [101.0, 100.7, 100.4, 100.2], end=D(2030, 3, 1))   # QQQ 2 sessions behind
        r = ip.check(RIDE_PLAN, TODAY, {"SPY": FLAT, "RSP": FLAT, "QQQ": rb3})
        self.assertTrue(any("QQQ end before SPY" in d for d in r["doubts"]), r["doubts"])
        self.assertFalse(any(a.startswith("RIDE") for a in r["actions"]))
        r = ip.check(RIDE_PLAN, TODAY, {"SPY": _bars([100.0] * 79 + [97.9]), "RSP": FLAT})   # no QQQ at all
        self.assertTrue(any("no price bars for QQQ" in d for d in r["doubts"]), r["doubts"])
        self.assertTrue(any(a.startswith("WAIT (not sure): RIDE") for a in r["actions"]), r["actions"])

    def test_unknown_marker_is_a_doubt(self):
        plan = {**RIDE_PLAN, "ride": {**RIDE, "markers": ["no_such_marker"]}}
        r = ip.check(plan, TODAY, {"SPY": FLAT, "RSP": FLAT, "QQQ": FLAT})
        self.assertTrue(any("unknown marker" in d for d in r["doubts"]), r["doubts"])

    def test_no_ride_buy_on_a_day_the_report_sells_an_index_lot(self):
        fills = [{**_fill("2030-02-01", 1000, price=100.0), "hold": "long"},
                 {**_fill("2030-02-02", 1000, price=100.0)}]                   # a plan lot (has a stop)
        plan = {**RIDE_PLAN, "fills": fills}
        crash = _bars([100.0] * 79 + [80.0])                                   # under the 8% stop, and a -20% day
        r = ip.check(plan, TODAY, {"SPY": crash, "RSP": FLAT, "QQQ": FLAT})
        self.assertTrue(any(a.startswith("SELL SPY") for a in r["actions"]), r["actions"])
        self.assertFalse(any(a.startswith("RIDE") for a in r["actions"]), r["actions"])
        self.assertTrue(any("no ride buy today" in n for n in r["notes"]), r["notes"])

    def test_fired_with_no_steps_left_says_so(self):
        done = {**RIDE_PLAN, "ride": {**RIDE, "steps_left": 0}}
        acts, r = self.ride_action(_bars([100.0] * 79 + [97.9]), plan=done)
        self.assertEqual(acts, [])
        self.assertTrue(any("but no steps left" in n for n in r["notes"]), r["notes"])

    def test_the_sign_of_the_thresholds_is_ignored(self):
        plan = {**RIDE_PLAN, "ride": {**RIDE, "day_drop": -0.02}}             # written like wait_if_market_day
        up_day = _bars([100.0] * 79 + [101.0])
        self.assertEqual(self.ride_action(up_day, plan=plan)[0], [])           # a +1% day never fires
        self.assertIn("spy_day_drop", self.ride_action(_bars([100.0] * 79 + [97.9]), plan=plan)[0][0])

    def test_main_loads_the_marker_funds(self):
        import json
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "plan.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(RIDE_PLAN, f)
            loaded = []
            with mock.patch.object(ip.pw, "load_bars", side_effect=lambda s: loaded.append(s) or FLAT), \
                    mock.patch.object(ip, "_out"):
                ip.main(["--plan", path])
        self.assertIn("QQQ", loaded)
        self.assertEqual(ip.ride_symbols(RIDE_PLAN), {"SPY", "QQQ"})
        self.assertEqual(ip.ride_symbols({**RIDE_PLAN, "ride": {**RIDE, "status": "active"}}), set())
        self.assertEqual(ip.ride_symbols(PLAN), set())



class TestMorningAlert(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp()
        self.state = os.path.join(self.dir, "alert.json")
        self.sent = []

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def _r(self, actions, doubts=(), last_bar="2030-03-05"):
        return {"actions": list(actions), "doubts": list(doubts), "notes": ["a note"], "last_bar": last_bar}

    def _send(self, r, bars=None):
        return ip.send_alert({"name": "test plan"}, r, bars or {"SPY": FLAT}, self.state,
                             send=lambda subj, body: self.sent.append((subj, body)))

    def test_quiet_when_nothing_to_do(self):
        self.assertEqual(self._send(self._r([ip.NOTHING])), "quiet")
        self.assertEqual(self.sent, [])
        self.assertFalse(os.path.exists(self.state))

    def test_an_action_is_sent_once_per_bar(self):
        r = self._r(["RIDE: drop trigger on 2030-03-05 - buy ONE step"])
        self.assertEqual(self._send(r), "sent")
        self.assertEqual(self._send(r), "already sent")
        self.assertEqual(len(self.sent), 1)
        self.assertIn("RIDE: drop trigger", self.sent[0][0])
        self.assertIn("a note", self.sent[0][1])
        self.assertEqual(self._send(self._r(r["actions"], last_bar="2030-03-06")), "sent")
        self.assertEqual(len(self.sent), 2)

    def test_a_doubt_alone_is_sent(self):
        self.assertEqual(self._send(self._r([ip.NOTHING], doubts=["SPY bars are stale"])), "sent")
        self.assertIn("SPY bars are stale", self.sent[0][1])
        self.assertNotIn(ip.NOTHING, self.sent[0][1])

    def test_a_firing_watch_marker_is_sent(self):
        c = [100.0] * 250 + [99.0] * 10 + [101.0]          # back above the 200-day after 10 closes at or below
        self.assertEqual(self._send(self._r([ip.NOTHING]), bars={"SPY": _bars(c)}), "sent")
        self.assertIn("Back above 200-day (SPY)", self.sent[0][1])
        self.assertEqual(ip.watch_markers({"SPY": FLAT}), [])


if __name__ == "__main__":
    unittest.main()
