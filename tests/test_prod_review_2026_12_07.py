"""PROD review 2026-12-07: weekend token-log noise and Chaikin's one-day price lag.

- The token stores logged "token is from a previous trading day — re-authenticating..." at INFO on every
  call; over the 12-05/06 weekend that was 123 lines, while nothing logs in on a weekend.
- verify_price_integrity raised a 3-way "discrepancy" for ALGM on 12-04: the game had the real close
  (30.66) and Chaikin still served the 12-03 close (33.57) until its overnight roll-over.
"""
import datetime
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import data_api
from aether import etrade
from aether.etrade.store import FileTokenStore
from aether.etrade.store_db import DbTokenStore


class _Probe:
    """A logger stand-in that records which level each message went to."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, level):
        return lambda msg, *a, **k: self.calls.append((level, str(msg)))


def _yesterday_token():
    return {"env": "production", "issued_date_et": "2000-01-01", "saved_at": 0.0,
            "oauth_token": "t", "oauth_token_secret": "s"}


class WeekendTokenLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "etrade_tokens.json")
        with open(self.path, "w") as f:
            json.dump(_yesterday_token(), f)

    def _file_load(self, weekend):
        log = _Probe()
        with mock.patch.object(etrade, "_TOKEN_PATH", self.path), mock.patch.object(etrade, "_log", log), \
             mock.patch.object(etrade, "_et_is_weekend", return_value=weekend), \
             mock.patch("aether.etrade.store._from_another_host", return_value=False):
            self.assertIsNone(FileTokenStore().load("production"))
        return [lvl for lvl, msg in log.calls if "previous trading day" in msg]

    def _db_load(self, weekend):
        log = _Probe()
        store = DbTokenStore.__new__(DbTokenStore)
        with mock.patch.object(DbTokenStore, "_row", return_value=_yesterday_token()), \
             mock.patch.object(etrade, "_log", log), mock.patch.object(etrade, "_et_is_weekend", return_value=weekend):
            self.assertIsNone(store.load("production"))
        return [lvl for lvl, msg in log.calls if "previous trading day" in msg]

    def test_a_weekend_logs_at_debug(self):
        self.assertEqual(self._file_load(weekend=True), ["debug"])
        self.assertEqual(self._db_load(weekend=True), ["debug"])

    def test_a_weekday_still_logs_at_info(self):
        self.assertEqual(self._file_load(weekend=False), ["info"])
        self.assertEqual(self._db_load(weekend=False), ["info"])


class ChaikinOneDayLagTest(unittest.TestCase):
    """The PROD 12-04 ALGM numbers: bars 12-03 close 33.57, 12-04 close 30.66; Chaikin's snapshot 33.57."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "full").mkdir()
        (self.tmp / "sym" / "ALGM").mkdir(parents=True)
        today = datetime.date.today()
        d1, d0 = (today - datetime.timedelta(days=2)).isoformat(), (today - datetime.timedelta(days=1)).isoformat()
        bars = {d1: {"1. open": "31.72", "2. high": "33.97", "3. low": "31.51", "4. close": "33.57"},
                d0: {"1. open": "31.78", "2. high": "32.51", "3. low": "30.25", "4. close": "30.66"}}
        (self.tmp / "full" / "ALGM_daily.json").write_text(json.dumps({"Time Series (Daily)": bars}))
        self.snap = self.tmp / "sym" / "ALGM" / f"ALGM_{d0}.json"

    def _check(self, chaikin_last):
        self.snap.write_text(json.dumps({"metaInfo": [{"Last": chaikin_last}]}))
        with mock.patch.object(data_api, "_OHLCV_DIR", self.tmp / "full"), \
             mock.patch.object(data_api, "_SYMBOL_DIR", self.tmp / "sym"), \
             mock.patch.object(data_api, "is_active_nyse_market_hours", return_value=False):
            data_api.verify_price_integrity("ALGM", 30.66, "Game Portfolio")

    def test_chaikin_on_the_previous_close_is_not_a_discrepancy(self):
        self._check(33.57)      # no raise

    def test_a_real_chaikin_mismatch_still_raises(self):
        with self.assertRaises(data_api.PricingDiscrepancyError) as cm:
            self._check(40.00)  # neither the latest nor the previous close
        self.assertIn("3-Way", str(cm.exception))

    def test_the_game_price_against_the_bars_is_still_checked(self):
        self.snap.write_text(json.dumps({"metaInfo": [{"Last": 33.57}]}))
        with mock.patch.object(data_api, "_OHLCV_DIR", self.tmp / "full"), \
             mock.patch.object(data_api, "_SYMBOL_DIR", self.tmp / "sym"), \
             mock.patch.object(data_api, "is_active_nyse_market_hours", return_value=False), \
             self.assertRaises(data_api.PricingDiscrepancyError) as cm:
            data_api.verify_price_integrity("ALGM", 36.00, "Game Portfolio")
        self.assertIn("2-Way", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
