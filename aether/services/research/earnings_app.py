"""Use case: label earnings press releases (R&D #98 Part B; owner 2026-11-25: "8-K should be scheduled").

For each due report (``domain.earnings.due``): fetch the filing's file list, pick the press release,
cut its text to TEXT_CHARS, ask the labeller with the one fixed prompt, append one row. An SEC block
or an AI outage writes nothing and ends the run; every other outcome is a row (see domain/earnings.py
for which ones are retried). Moved as-is from ``aether/earnings_8k.py`` (#329); the I/O now goes
through the ports, so the status of a SEC request comes back with its result.
"""
from __future__ import annotations

import datetime
from dataclasses import replace as _with

from aether.logger import get_logger
from aether.services.research.domain.earnings import (
    DEFAULT_MAX, FETCH_OK, MIN_TEXT_CHARS, STOPPING, SYSTEM, TEXT_CHARS, EarningsEvent, LabelRecord,
    due, failure_status, html_to_text, parse_label, pick_exhibit_ranked)
from aether.services.research.ports import EarningsCalendar, FilingSource, LabelStore, Labeller


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


class LabelReleases:
    def __init__(self, filings: FilingSource, labels: LabelStore, labeller: Labeller, calendar: EarningsCalendar,
                 now=_now, log=None):
        self._filings = filings
        self._labels = labels
        self._labeller = labeller
        self._calendar = calendar
        self._now = now
        self._log = log or get_logger("earnings_8k")

    def label_one(self, event: EarningsEvent) -> LabelRecord:
        """One record for one report (never raises)."""
        rec = LabelRecord.start(event, self._now())
        try:
            idx = self._filings.index(event.cik, event.accession)
            if idx.status != FETCH_OK or idx.data is None:
                return _with(rec, status=failure_status(idx.status), detail="index")
            items = ((idx.data.get("directory") or {}).get("item")) or []
            picked = pick_exhibit_ranked(items, event.primary_doc)
            if not picked:
                return _with(rec, status="no_exhibit")
            doc, rank = picked
            rec = _with(rec, doc=doc, pick_rank=rank)
            got = self._filings.document(event.cik, event.accession, doc)
            if got.status != FETCH_OK or got.data is None:
                return _with(rec, status=failure_status(got.status), detail=doc)
            text = html_to_text(got.data)[:TEXT_CHARS]
            rec = _with(rec, chars=len(text))
            if len(text) < MIN_TEXT_CHARS:
                return _with(rec, status="no_exhibit", detail="too little text")
            ans = self._labeller.label(SYSTEM, text)   # the text only: no ticker or date to recall the outcome from
            if ans.text is None:
                return _with(rec, status="ai_skipped", detail=(ans.skipped or "")[:200])
            rec = _with(rec, provider=ans.provider, model=ans.model)
            lab = parse_label(ans.text)
            if lab is None:
                return _with(rec, status="unparsed", detail=ans.text[:200])
            return _with(rec, results=lab.results, guidance=lab.guidance, tone=lab.tone, status="ok")
        except Exception as e:   # one bad filing must not stop the run
            return _with(rec, status="fetch_failed", detail=f"{type(e).__name__}: {e}"[:200])

    def run(self, max_n: int = DEFAULT_MAX, today: str | None = None, refresh_history: bool = False) -> dict:
        if refresh_history:
            self._calendar.refresh()
        history = self._calendar.load()
        st = self._calendar.status(history)
        if not st.get("symbols_with_reports"):
            return {"labelled": 0, "note": "no earnings history (run python -m aether.earnings_history)"}
        todo = due(history, self._labels.read(), today or datetime.date.today().isoformat())
        counts, written, stopped = {}, 0, None
        for event in todo[:max_n]:
            if self._filings.blocked():
                stopped = "sec_blocked"
                break
            rec = self.label_one(event)
            if rec.status in STOPPING:      # nothing learned about this report: write nothing
                stopped = rec.status
                self._log.warning(f"earnings 8-K labels: {rec.status} ({rec.detail or ''}); stopping this run.")
                break
            self._labels.append(rec)
            written += 1
            counts[rec.status] = counts.get(rec.status, 0) + 1
        out = {"due": len(todo), "written": written, "by_status": counts, "stopped": stopped,
               "history_complete": st.get("complete")}
        self._log.info(f"earnings 8-K labels: {out}")
        return out
