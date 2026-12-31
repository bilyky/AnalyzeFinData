# PROD review 2026-12-28 (window 12-17 .. 12-28 15:00 PT)

Source: PROD over SSH (read-only), copies in `Data/prod_copy/2026-12-28/` on dev: `aether.jsonl.1`
(11-28 .. 12-24), `aether.jsonl` (12-24 .. 12-28), the game state, trade DNA, shadows and status files.
PROD runs main at 79440d5 (pulled 2026-12-28 15:19 PT, backup `Data\Backup\20261228_151821_pre_pull_372`).

## Fixed in this PR

- **Holiday placeholder bars.** `powergauge._append_ohlcv_entry` skipped weekends but not NYSE holidays.
  The 12-25 run wrote a flat, zero-volume `provisional` bar into **538 of 617** bar files. Effects:
  - 55 "Flat placeholder detected" pricing warnings, 5 for each of 11 game positions (12-26 .. 12-28).
  - Not a repair backlog (corrected 12-31): "~540 need repair, budget 400" is the normal weekday queue
    since November (every symbol gets a close-only bar each evening; Saturday clears the rest).
  - ATR, stops and the momentum shadow were not affected: `risk_utils._load_ohlcv_bars` drops
    placeholder bars (`real_dates`).
  The writer now skips any non-session day (`aether.market_calendar.is_session`), and so does the
  prune script, renamed `scripts/sync/prune_weekend_placeholders.py` ->
  `scripts/sync/prune_non_session_placeholders.py` (one calendar for both). The bars already written
  cleared on their own: on 12-31 no PROD bar file has a 12-25 bar (the repair pass drops a placeholder
  once a fetch spans its date).

## Already fixed and deployed (no action)

- Backup failures 12-18 .. 12-21 (robocopy errors, "last successful backup N days ago" until 12-21 22:00)
  and the 12-18 pre-flight FAIL ("Active Process & File Locks=LOCKED", pipeline aborted, buys frozen):
  PR #357, pulled 12-21. Backup `last_result: ok` since; last success 12-27 22:13.
- DFEN / VXX / ETHT excluded from buys and scale-ins: PR #372, pulled 12-28 (DFEN was bought 12-24).

## Needs the owner

1. **Restart the dashboard.** Done 12-29 14:10 (processes 15872, 47288), after the 79440d5 pull.
2. **Short_Long sheet:** one symbol is listed twice (a warning on every monitor run), and three symbols
   get no Chaikin data. Details are in the owner's local review notes; clean the sheet or ignore.
3. **Groq rate limits:** 150 "returned 429; retrying" and 40 Groq fallbacks 12-24 .. 12-28, in the 05:31
   burst. The fallback answered (the reports carry the AI text). A paid tier or fewer calls per run would
   remove the noise; not urgent.
4. **DFEN position** (9 sh, cost $57.50, stop $46.62): the exclusion stops new buys and adds, not the
   holding.

## Behaviour (12-17 .. 12-28)

- 10 buys, 1 scale-in, 6 full exits, 1 partial (scale-out). 12 positions, cash $1,463 of $10,062
  equity (14.5%), AGGRESSIVE, regime bullish, breaker off.
- **Bank then buy back (R&D #66):** LHX scaled out 2 sh at $275.58 on 12-23, pyramided back 2 sh at
  $273.51 on 12-24. The same-day guard blocked the add on 12-23 only. Added to #66 as evidence; NOT WIRED
  (the simulator can't test it yet).
- **Rotation sold four winners as "mature"** (EIX +$4, AVGO +$50, ATI +$140, PCG +$101). By the last bar
  (12-24) they had risen another +0.4% to +3.5%; not attributable, since the replacements moved too, and
  the R&D #27 re-entry cooldown and winner-protect reads (PR #135) were null. No change.
- PCG: the covered call was bought back ($0.01) before the stock sale, so no naked call.
- E*TRADE renewals failed over the weekend (12-26/27; breaker 12-27 21:02), as before; Monday was clean
  (05:30 pre-flight PASS, 40/40 E*TRADE quotes at 06:45).

## Shadows

- Momentum top 10 (R&D #145): WAIT. One list (as of 11-30, recorded 12-22), score pending.
- R&D #113 rule shadow: still written daily (537 KB), still read by nothing.

## PROD steps

1. Back up the core state files to `Data\Backup\<ts>_pre_pull\`.
2. Pull main after the evening jobs (after 18:45 PT) or before 05:00. No config change, no task
   re-register.
3. Restart the dashboard (owner item 1).
4. Check: the next holiday (2027-01-01) adds no bar dated 01-01 (no prune needed; the 12-25 bars are
   already gone).

## Next review starts here

- Continued in `2026-12-31-prod-review.md`.
