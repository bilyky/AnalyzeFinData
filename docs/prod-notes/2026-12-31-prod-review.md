# PROD review 2026-12-31 (window 12-28 15:00 .. 12-31 09:00 PT)

Source: PROD over SSH (read-only), copies in `Data/prod_copy/2026-12-31/` on dev: `aether.jsonl`
(12-24 .. 12-31), the game state, trade DNA, shadows and status files. PROD runs main at 79440d5.
No code bug found in this window; the only open code change is this PR (#378).

## Health

- Pre-flight PASS every morning; backup `last_result: ok` (last success 12-30 22:13); breaker off.
- E*TRADE: nightly re-auth at 21:00 worked 12-28, 12-29 and 12-30; no strikes.
- **Chaikin ended PROD's session early twice**, both times while the token still had runway:
  - 12-29 ~17:00 (token said 12-30 09:11 PT): the 17:00 `run_history.py` and `main.py` failed at the
    Turnstile login. The owner logged in at 19:36 and re-ran the evening steps; the 12-30 morning
    workbook was fresh (05:45).
  - 12-30 16:00 (token said 01-05 19:36 PT): the 16:00 keep-alive caught it and emailed; the owner
    logged in at 16:50, before the 17:00 run, which then passed.
  - Cause unknown. Dev made no Chaikin call in the window. On 12-29 13:54 .. 14:21 a re-auth was tried on
    PROD: three runs from an SSH session were refused (correctly), and one desktop run captured no
    session within 600 s. The session died about three hours later.
- **PROD was silent 12-28 16:00 .. 18:08** (no log lines). The 17:00 evening run started at 18:08 and the
  Watchdog task logged exit 1. Likely sleep or a network drop; no data lost.
- Repair pass: the usual weekday queue (~545 need repair, 400 fetched, 145 deferred, Saturday clears it).
  The 12-25 holiday bars are gone.
- Dashboard restarted 12-29 14:10, so it runs 79440d5.
- AI: 92 Groq retries and 27 Groq fallbacks, 6 Gemini fallbacks, 4 Gemini 503s in the exit review. The
  fallback answered each time.

## Behaviour (12-28 .. 12-31)

- 4 buys (SJM, PKX, IEP, UAL), 3 "momentum decay" exits (JBL -$7.71, TSLA -$9.78, FDX -$3.04). No
  scale-ins, no adds to DFEN. 12 positions, cash $1,832 of $9,905 equity (18.5%), AGGRESSIVE.
- Sizing held: the risk cap cut PKX from 28 to 21 shares (1.0% of equity at its stop).
- IEP: 66% below its 52-week high, 14-day range about 17% of price, stop 53% under entry. Sizing caps the
  loss at about 1% of equity. R&D #113's rule would have held it back (see Shadows); the game gate is not
  wired.
- STLD and PKX stops are close to price because of the scarcity trailing stop (1.5x ATR under the peak
  close), as designed.

## Shadows

- Momentum top 10 (R&D #145): first list (as of 11-30) scored **+6.5 points vs SPY** over 20 sessions,
  10 of 10 beat SPY. Status WAIT (1 of 6 lists).
- R&D #113 rule shadow, first read: 15 of the game's 18 buys since 11-25 were "would hold back". Their
  price change to the last close shows no clear difference from the other 3; far too few to judge.
  Wiring the gate as is would stop most game buys.
- Markers: on 12-30 SPY and QQQ had 3 red days (R&D #138 fired); SPY is under its golden cross (#152).

## PROD steps (next pull, after #378 merges)

1. Back up the core state files to `Data\Backup\<ts>_pre_pull\`.
2. Pull main after the evening jobs (after 18:45 PT) or before 05:00. No config change, no task
   re-register, no dashboard restart needed (no dashboard code in #378).
3. Check on 2027-01-02: no bar dated 2027-01-01 in `Data\Symbol_full`.

## Next review starts here

- Did Chaikin end the session early again? Note the time and what ran on PROD before it.
- Momentum shadow: second list (as of 12-31) recorded on the first trade run after 12-31.
