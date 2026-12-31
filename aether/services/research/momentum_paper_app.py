"""Use case: the momentum top 10 as a paper portfolio (R&D #145). ``record`` replays the rules from START over today's
bars and appends the days not yet logged; ``report`` replays and summarizes. Nothing here trades, changes a score or
touches the AI game's file (the game's equity comes in as an argument for the comparison)."""
from __future__ import annotations

import datetime

from aether.logger import get_logger
from aether.services.research.domain.momentum_paper import INITIAL, START, snapshot_rows, summary, view
from aether.services.research.ports import PaperLog, PaperReplay


class MomentumPaper:
    def __init__(self, replay: PaperReplay, log: PaperLog, *, logger=None):
        self._replay = replay
        self._log = log
        self._logger = logger or get_logger("momentum_paper")

    def record(self, today: str | None = None, game_equity: float | None = None) -> tuple:
        """(new rows, summary). Appends a row for every replayed day not yet in the log; the last new row carries
        ``game_equity`` (the game's equity read now) for the comparison chart."""
        today = today or datetime.date.today().isoformat()
        r = self._replay.run(START, INITIAL)
        logged = self._log.read()
        rows = snapshot_rows(r, {x.get("day") for x in logged}, today, first_record=not logged,
                             game_equity=game_equity)
        self._log.append(rows)
        s = summary(r, r.get("spy") or ([], [], []))
        if rows:
            self._logger.info(f"[momentum paper] +{len(rows)} row(s) to {rows[-1]['day']}: equity {s.get('equity')} "
                              f"({s.get('return_pct')}%), open {', '.join(s.get('open', [])) or 'none'}")
        return rows, s

    def view(self, game_now: float | None = None, game_as_of: str | None = None) -> dict:
        """The comparison view for the dashboard, from the log alone (cheap: no replay)."""
        return view(self._log.read(), game_now, game_as_of)

    def report(self, game_equity: float | None = None) -> dict:
        """Today's replay vs SPY and the game, plus how many rows the log holds (live vs backfill)."""
        r = self._replay.run(START, INITIAL)
        s = summary(r, r.get("spy") or ([], [], []), game_equity)
        logged = self._log.read()
        s["log_rows"] = len(logged)
        s["live_rows"] = sum(1 for x in logged if not x.get("backfill"))
        s["positions"] = (r.get("positions") or {})
        s["recent_lists"] = {d: names for d, names in sorted((r.get("lists") or {}).items())[-2:]}
        return s
