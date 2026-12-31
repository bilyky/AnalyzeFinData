"""``PaperReplay`` over R&D #145's own study code: ``scripts/backtesting/momentum_stops_study.py`` builds the monthly
lists, the regime stand-in and the score panel, and ``portfolio_backtest.simulate`` replays them with the live risk
rules. Reusing that code (not a copy) keeps the paper portfolio on exactly the tested rules; this adapter is the only
place in ``aether/`` that reaches into ``scripts/backtesting``. The study modules load on the first ``run`` (they pull
in numpy and the backtest loaders, which a plain ``bootstrap`` import should not pay for). The universe is the study's
(``cached_symbols``)."""
import datetime
import importlib
import os
import sys

_BT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..",
                                    "scripts", "backtesting"))
LIST_LEAD_DAYS = 31   # also build the month-end list just before start (the book's first buys come from it)


def _study():
    if _BT not in sys.path:
        sys.path.insert(0, _BT)
    return importlib.import_module("momentum_stops_study"), importlib.import_module("portfolio_backtest")


class StudyReplay:
    def run(self, start: str, initial: float) -> dict:
        ms, pb = _study()
        first_end = (datetime.date.fromisoformat(start) - datetime.timedelta(days=LIST_LEAD_DAYS)).isoformat()
        w = ms.load(ms.cached_symbols(), first_end)
        lists = ms.momentum_lists(w["sig"])
        panel = ms.panel_from_lists(w["sig"], lists)
        cal = [d for d in w["calendar"] if d >= start]
        spy = w["bars"]["SPY"]
        dates = sorted(spy["idx"], key=spy["idx"].get)
        # The study counts the last cached day as a month end; it is one only when it is the month's last session,
        # which today's bars can't tell. The simulator never acts on the last day, so this changes no trade; the
        # report just leaves that list out.
        done = {d: names for d, names in lists.items() if d != dates[-1]}
        out = {"spy": (dates, list(spy["o"]), list(spy["c"])), "lists": done}
        if not cal:
            return {**out, "curve": [], "trades": [], "positions": {}}
        r = pb.simulate(panel, w["bars"], cal, risk_rules=True, cost_bps=ms.COST_BPS, initial=initial,
                        excluded=w["excluded"], max_trade_risk_pct=ms.CFG.system_max_trade_risk_pct,
                        rank=ms.rank_from_lists(lists), profile_fn=w["profile"])
        return {**out, **r}
