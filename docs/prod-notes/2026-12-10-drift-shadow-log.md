# Earnings-drift shadow log (R&D #107 next step)

New: the research service's `RecordDriftSignals` use case (`aether/services/research/drift_app.py`, wired by
`aether.bootstrap.research_drift`), called from the 07:00 Oracle run (`aether_oracle.drift_shadow_section`). It
writes `Data/drift_shadow.jsonl` (one writer: `adapters/drift_jsonl.py`). No order, no game change, no new task.

The detection (`domain/drift.py`) is the #328 / #136 / #107 event definition, moved from
`scripts/backtesting/earnings_drift_study.py` so the studies and the log share one copy.

## Deploy

Pull and restart nothing: the 07:00 trade run picks it up. No config change, no scheduled-task re-register.

## Evidence to expect on PROD

- `aether.jsonl`, each trading morning around 07:00: one line from logger `drift_shadow`:
  `[drift shadow] N reporting symbol(s) checked; M new UP signal(s)[: SYM, ...]`.
- Outside earnings season N and M are often 0. In season (late Jan, late Apr, late Jul, late Oct) M is often 5-20.
- `Data/drift_shadow.jsonl` gains one row per new signal: `symbol`, `report_session`, `entry_session` (null when the
  entry close is still ahead), `reaction`, `vol_ratio`, `report_close`, `seen_on`, `late`.
- On a day with new signals the Oracle email shows an "Earnings drift (shadow, no action)" list.
- A failure shows as `[Drift shadow] skipped: ...` from logger `oracle` and never stops the run.

## What it depends on

- `Data/earnings_history.json` refreshed nightly by `AETHER_Earnings8K` (`--refresh-history`). A report filed after
  that run is seen a day later and flagged `late`.
- The 05:30 pipeline's OHLCV for the report session (`Data/Symbol_full`).

## Not yet

Scoring the log against SPY (the study's slots, stop and 60-session hold replayed on logged signals) is a follow-up,
once a few weeks of rows exist.
