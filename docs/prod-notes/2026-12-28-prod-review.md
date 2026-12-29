# PROD review 2026-12-28 (window 12-17 .. 12-28 15:00 PT)

Source: PROD over SSH (read-only), copies in `Data/prod_copy/2026-12-28/` on dev: `aether.jsonl.1`
(11-28 .. 12-24), `aether.jsonl` (12-24 .. 12-28), the game state, trade DNA, shadows and status files.
PROD runs main at 79440d5 (pulled 2026-12-28 15:19 PT, backup `Data\Backup\20261228_151821_pre_pull_372`).

## Fixed in this PR

- **Holiday placeholder bars.** `powergauge._append_ohlcv_entry` skipped weekends but not NYSE holidays.
  The 12-25 run wrote a flat, zero-volume `provisional` bar into **538 of 617** bar files. Effects:
  - the nightly repair pass logged "540 need repair, budget 400 this run, 140 deferred" on 12-26 and 12-27,
    spending its whole API budget on bars the API never returns;
  - 55 "Flat placeholder detected" pricing warnings, 5 for each of 11 game positions (12-26 .. 12-28).
  - ATR, stops and the momentum shadow were not affected: `risk_utils._load_ohlcv_bars` drops
    placeholder bars (`real_dates`).
  The writer now skips any non-session day (`aether.market_calendar.is_session`), and so does the
  prune script, renamed `scripts/sync/prune_weekend_placeholders.py` ->
  `scripts/sync/prune_non_session_placeholders.py` (one calendar for both). The bars already written
  should also clear on their own: the repair pass drops a placeholder once a fetch spans its date,
  about 400 files a night from the 12-28 evening run. Not checked yet (PROD was unreachable on 12-29).

## Already fixed and deployed (no action)

- Backup failures 12-18 .. 12-21 (robocopy errors, "last successful backup N days ago" until 12-21 22:00)
  and the 12-18 pre-flight FAIL ("Active Process & File Locks=LOCKED", pipeline aborted, buys frozen):
  PR #357, pulled 12-21. Backup `last_result: ok` since; last success 12-27 22:13.
- DFEN / VXX / ETHT excluded from buys and scale-ins: PR #372, pulled 12-28 (DFEN was bought 12-24).

## Needs the owner

1. **Restart the dashboard.** Its two `server.py` processes date from 12-21 19:13, so it runs neither
   #345 (3-way price alarm) nor #372 (the #152 shadow markers in `aether/markers.py`). Start
   `server.py restart` outside an SSH session (WMI `Win32_Process.Create` or the local console).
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
4. Optional, owner OK: clear the 12-25 bars now instead of waiting for the repair pass. Dry run
   `python scripts\sync\prune_non_session_placeholders.py`, then `--apply` (it backs up every file it
   changes to `Data\Backup\<ts>_non_session_placeholders\Symbol_full\`). Run it outside the 05:30 and
   17:00 jobs.
5. Check: the next holiday (2027-01-01) adds no bar dated 01-01; the repair line falls from "540 need
   repair" to near zero within two evenings.

## Next review starts here

- Repair backlog gone (no "need repair" in the hundreds).
- Dashboard process newer than 12-28.
- Momentum shadow: first score (due after the 12-29 bar).
