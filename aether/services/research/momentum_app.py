"""Use case: the momentum top 10 in shadow (R&D #145). Record one list per complete month; score the record.

``record`` is cheap on most days: it reads SPY's dates, finds the last complete month and stops when that month is
already logged. Only on the first run after a month ends does it read the universe's bars and append one list.
Nothing here trades or changes a score.
"""
from __future__ import annotations

import datetime

from aether.logger import get_logger
from aether.services.research.domain.momentum import build_list, last_complete_month_end, review, score
from aether.services.research.ports import BarsSource, MomentumLog

SPY = "SPY"


class MomentumShadow:
    def __init__(self, bars: BarsSource, log: MomentumLog, *, logger=None):
        self._bars = bars
        self._log = log
        self._logger = logger or get_logger("momentum_shadow")

    def record(self, today: str | None = None) -> tuple:
        """(list or None, status): 'recorded', 'already_recorded', 'no_complete_month' or 'no_eligible_symbols'."""
        today = today or datetime.date.today().isoformat()
        spy_dates, _ = self._bars.bars(SPY)
        as_of = last_complete_month_end(spy_dates)
        if as_of is None:
            return None, "no_complete_month"
        if any(x.as_of == as_of for x in self._log.read()):
            return None, "already_recorded"
        lst = build_list(as_of, {s: self._bars.bars(s) for s in self._bars.symbols()}, today)
        if not lst.picks:
            self._logger.warning(f"[momentum shadow] no eligible symbols at {as_of}")
            return None, "no_eligible_symbols"
        self._log.append(lst)
        self._logger.info(f"[momentum shadow] {as_of}: {', '.join(p.symbol for p in lst.picks)} "
                          f"(universe {lst.universe})")
        return lst, "recorded"

    def scorecard(self) -> dict:
        """Every logged list scored against today's bars (domain.momentum.score), with the review status."""
        lists = self._log.read()
        names = {p.symbol for x in lists for p in x.picks}
        card = score(lists, {s: self._bars.bars(s) for s in names}, self._bars.bars(SPY))
        card["review"] = review(card)
        return card
