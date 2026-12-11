"""Earnings-drift shadow log (R&D #107 next step): each morning, record the report reactions the drift satellite
would buy, without placing anything. The record is scored against SPY later, before any money follows it.

``series(symbol)`` is the raw daily OHLCV mapping (the market-data ``OhlcvStore`` port), ``calendar`` the
``EarningsCalendar`` port and ``log`` the ``DriftLog`` port. Only report sessions among SPY's last
``drift.LOOKBACK`` bars count, so a stale symbol cache can't log an old event as new.
"""
from aether.logger import get_logger
from aether.services.research.domain import drift

BARS = drift.VOL_WIN + drift.LOOKBACK + 2      # enough bars for the volume base of the oldest looked-at session


def _bars(ts: dict, n: int):
    days = sorted(ts)[-n:]
    closes = [float(ts[d]["4. close"]) for d in days]
    vols = [float(ts[d].get("5. volume") or 0) for d in days]
    return days, closes, vols


class RecordDriftSignals:
    def __init__(self, series, calendar, log, *, logger=None):
        self._series = series
        self._calendar = calendar
        self._log = log
        self._logger = logger or get_logger("drift_shadow")

    def run(self, today: str) -> dict:
        """{"checked": n symbols, "new": [rows appended]}. Raises only if SPY or the calendar can't be read."""
        hist = self._calendar.load()
        spy_ts = self._series("SPY")
        if not spy_ts:
            raise RuntimeError("no SPY bars")
        spy_days, spy_closes, _ = _bars(spy_ts, BARS + 5)
        spy = dict(zip(spy_days, spy_closes, strict=True))
        window = set(spy_days[-drift.LOOKBACK:])
        signals, checked = [], 0
        for sym, rec in (hist.get("symbols") or {}).items():
            sessions = {e["first_session"] for e in rec.get("events", []) if e.get("first_session") in window}
            if not sessions:
                continue
            try:
                ts = self._series(sym)
            except Exception as e:                  # one bad cache file doesn't stop the log
                self._logger.warning(f"[drift shadow] {sym}: unreadable OHLCV ({e})")
                continue
            if not ts:
                continue
            checked += 1
            days, closes, vols = _bars(ts, BARS)
            signals.extend(drift.recent_up_signals(sym, days, closes, vols, spy, sessions))
        new = drift.new_signals(signals, self._log.read(), today)
        self._log.append(new)
        self._logger.info(f"[drift shadow] {checked} reporting symbol(s) checked; {len(new)} new UP signal(s)"
                          + (f": {', '.join(r['symbol'] for r in new)}" if new else ""))
        return {"checked": checked, "new": new}
