# Run a Study — backtest-first evidence before changing a rule

Use this before wiring, loosening or removing any trading rule, gate or factor, and when asked "is X
helping?". Agent-agnostic: any agent can follow it. Output: a reproducible script, a verdict under a
rule fixed in advance, and the result recorded where the project tracks R&D (here `plans/roadmap.md`)
— nulls included.

## 1. Frame it before touching data

- **Search the R&D record first.** The same rule may already have a study. An INCONCLUSIVE or failed
  one blocks wiring the rule on new anecdotes; re-open it only with a new design or more data.
- **The question in one line**, tied to the symptom that raised it (the log line, the ledger rows).
- **Groups and outcome:** what is compared (e.g. gate passes vs the cohort it excludes), over which
  horizon, on which universe. Mirror the production rule *exactly* — call the code's own function for
  the rule; never re-implement it in the study.
- **Decision rule, written down first:** the statistic, the threshold, and what each verdict does
  ("TOO_STRICT → consider relaxing; INCONCLUSIVE → keep"). Put it in the script's docstring and
  **commit and push the script before the first run**, so the history proves the order. Any later
  edit to the script, even a descriptive part, is disclosed with the result.
- **Mirror the live decision inputs, not just the rule.** If production picks a parameter from state
  the simulator lacks (a regime, a profile, a breadth check), pull that logic into a pure function
  the live code calls, and pass it in. A study on a simplified input answers a different question.

## 2. Build it so it can't fool you

- **No look-ahead:** inputs use only data available at decision time; outcomes start after it.
  Reported figures (earnings, filings, restatements) count from their **filing date**, not the
  period they describe.
- **The outcome must share no data with the feature that picks the events.** Subtracting a "normal"
  (a stock's trailing mean, a base) from the outcome is a trap when that base's window holds the same
  history the feature reads: the feature then predicts the base, not the future. R&D #141's first run
  showed t −8.6 this way; the raw outcome gave t −0.02. Evaluate the raw outcome (stock minus SPY,
  compared within the same date or month), or prove the base ends before the feature's window.
- **Count independent evidence, not rows.** Observations on the same date share one market move —
  compare groups *within* each date and test across dates. Overlapping horizons (10-day returns on
  consecutive days) are serially correlated: use a HAC / Newey-West t with lag = (horizon in sampling
  periods) − 1 — daily samples of a 10-day return → lag 9; month-end samples of a 20-day return → lag 0
  — and report the plain t only as context.
- **A small, real sample is still a sample.** One portfolio's ledger shows direction and magnitude,
  not significance — say so.
- **Reuse the project's data loaders and adjustments** (e.g. split-adjusted prices); ledger prices
  are nominal at trade time, so rescale before comparing.
- **Check the outcome distribution first** (mean vs median, extremes): one bad datum, such as an
  unadjusted split posing as a +1000% return, can flip every sign. Fix the data, or winsorize / use
  ranks and report the bounds.
- **External APIs:** cache history, pace requests, stop after repeated 403/429s, re-analyse from
  cache. Smoke-test on a slice, but don't read results from it.
- **Parallelize across independent entities** (symbols) when the replay is slow; confirm the parallel
  run reproduces the serial numbers on a small slice.

## 3. Test the study itself

- Unit-test the grouping, the statistic and the **verdict function** with fixtures where the
  candidate statistics disagree. Mutate the verdict (decide on the wrong statistic, swap a branch) and
  confirm a test fails.
- Reconcile totals against the source (sum of per-trip P&L = ledger P&L; open trips = open positions).

## 4. Run, then report honestly

- Print n, the effect size, and every statistic you computed; write the full report to a JSON file
  with the data range and run date.
- **If you change the decision statistic after seeing a result, disclose it** — state the verdict
  under the original rule and why the new one is better — then fix the rule for every future run.
- **Count passes against chance:** at |t| ≥ 1.96 about 1 test in 20 passes by luck, so a lone pass
  among many is not a finding. If a composite passes, test its strongest component alone.
- State what the study does **not** measure (stop-outs, drawdowns, costs), its biases (today's
  universe, today's classifications), groups too small to test, and what would re-open it.
- **Never wire on INCONCLUSIVE**, and treat a pass as a reason to propose a change, not to make it:
  the live change is its own PR, gated on the risk rules.

## 5. Record it

Add or update the item in the project's single R&D list (status, n, effect, statistic, verdict,
script path, caveats), and ship script + tests + note as one PR (see `ship-pr`).
