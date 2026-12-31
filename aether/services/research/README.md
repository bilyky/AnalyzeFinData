# research service

**Purpose:** the screener's output, the `Research` sheet of `state_of_the_day.xlsx`, read once per
run and by column name (R&D #78 S6, `plans/aether-services.md`, plan P9).

**Public API (`api.py`, `API_VERSION` 0.1.0):**
- `COLUMNS`: the one column map, name -> (0-based index, header label). Two columns the screener
  fills have no label: `symbol` (3) and `sell_prev_close` (8, usually empty). A test keeps the
  labelled ones equal to `aether.workbook_write.RESEARCH_HEADERS`.
- `header_mismatches(header)`: `(index, expected, found)` for each labelled column the header row
  doesn't match.
- `ResearchRow`: one screened symbol with named fields (`symbol`, `pgr`, `price`, `s10`, `l60`,
  `setup`, ...). Values are as stored; `raw` keeps the whole row.
- `ResearchSheet`: the read-once snapshot. `research_rows()` and `row_for(symbol)` give
  `ResearchRow`s. `iter_rows(min_row=, max_row=, values_only=True)` behaves like openpyxl's
  read-only worksheet, so the scenario stages, which still index `row[N]`, read it unchanged
  (transitional: from S8 they take `ResearchRow`s). `close()` is a no-op.
- `ResearchSource.load() -> ResearchSheet`: the port.

**Adapter:** `adapters/openpyxl_source.py`: `OpenpyxlResearchSource(path)`.
- It opens the workbook read-only with cached values, reads the whole sheet, and closes it.
- Inside a daily run (`aether.core.run.run_scope`), the snapshot is kept for the rest of the run
  while the file's size and modification time are unchanged. Outside a run every load reads the
  file, as before.
- A header row that doesn't match the map is logged as an ERROR, naming each column. The run
  doesn't stop: that would be a new trading gate, so it waits for the owner's decision.

**Wiring:** `aether.bootstrap.research_source(path=)`. The game's `research_sheet()` passes its own
`XLSX_FILE`. `steps.open_research_workbook` and `get_market_regime` read through it, so a daily
run opens the workbook once.

**Not moved yet: other code that reads this sheet by position.** The end state is one map, so each
of these moves onto `COLUMNS` / `ResearchRow`:
- the scenario stages (`aether/scenario/steps.py`) and the game's own readers, in S8;
- `workbook_read.research_rows` (it feeds the morning picks), `data_api`, `real_copilot`,
  `external_intel` and `aether/data_completeness`, with the services that own them (S8, S10);
- the `Short_Long` / Research price fallback in `send_daily_summary`, and the other report
  readers (reporting, S10);
- `aether/options.py`'s header lookup. It already gets the run's snapshot; its own by-name
  lookup stays until S8.

## Earnings press-release labels (R&D #98 Part B, PR #329)

Nightly task `AETHER_Earnings8K` (`scripts/monitoring/earnings_8k_labels.py`) labels each SEC 8-K
item 2.02 press release with the configured `cheap` AI tier: results, guidance, tone. Research data
only; nothing in the trade run reads it.

**Public API (`api.py`, 0.2.0):** `LabelReleases` (the use case), the frozen value objects
`EarningsEvent`, `ReleaseLabel`, `LabelRecord`, `FetchResult`, `LabelAnswer`, the ports below,
`PROMPT_VERSION`, `DEFAULT_MAX` and `exit_code(summary)`.

- **`domain/earnings.py`** (pure): `pick_exhibit_ranked` (exhibit-99 name, else a press/release/
  earnings name, else the largest other document), `html_to_text`, `parse_label`, the queue
  `due` (recent reports newest first, then the 2021+ backfill oldest first; reports with transient
  failures go last and drop out after `MAX_TRANSIENT`), `progress`, `transient_tries`,
  `failure_status`, the fixed prompt `SYSTEM` and `PROMPT_VERSION`.
- **`earnings_app.py`:** `LabelReleases.run(max_n, today=, refresh_history=)`: due -> fetch ->
  label -> append. An SEC block or an AI skip writes nothing and ends the run. The prompt holds
  only the release text (no ticker or date); each row records the provider, the model and the
  pick rank.
- **Ports (`ports.py`):** `FilingSource` (`blocked()`, `index()`, `document()`, each returning a
  `FetchResult` with its status), `LabelStore` (`read()`, `append()`), `Labeller`
  (`label(system, text) -> LabelAnswer`), `EarningsCalendar` (`refresh()`, `load()`, `status()`).
- **Adapters:** `sec_edgar.SecEdgarFilings`, `labels_jsonl.JsonlLabelStore` (the one writer of
  `Data/earnings_8k_labels.jsonl`), `ai_labeller.AiStepLabeller` (`ai_step`, cheap tier),
  `earnings_calendar.EarningsHistoryCalendar`.
- **Wiring:** `aether.bootstrap.research_earnings()`; it reads `ledgers.EARNINGS_8K_LABELS_FILE`
  when called, so the test harness's redirect applies.

**Follow-ups (not in #329):**
- Move the EDGAR client out of `aether/ai_buildout.py` into `adapters/sec_edgar.py`, returning
  `(data, status)` with no module globals; `ai_buildout` and its other consumers then import it.
  Today the adapter reads the client's `last_fetch_status()` / `sec_blocked()` right after each
  call and returns the status with the data, so the port has no side channel.
- Move `aether/earnings_history.py` (the report dates, `Data/earnings_history.json`) into this
  service behind `EarningsCalendar`.

## Elliott wave catalog (R&D #119, stage S1)

- **Domain:** `domain/elliott.py`, a deterministic wave counter (pure). Zigzag pivots on closes per timeline
  (`TIMELINES`: short = daily 6%, medium = daily 12%, long = weekly 25%), the hard impulse rules, an
  ending-diagonal variant, a clean score from the Fibonacci ratios, and the stage (`in_wave3`, `in_wave5`,
  `complete5`, `diagonal5`) with the projected target and progress.
- **Use case:** `elliott_app.py` `ElliottCatalog.run()`: counts every symbol on every timeline and keeps the
  *easy matches* (textbook count, clean >= 0.60, newest pivot recent). Rules are in the module docstring and in
  roadmap #119.
- **Ports:** `BarSource` (split-adjusted closes), `CatalogStore` (snapshot + log).
- **Adapters:** `adapters/ohlcv_files.py` `OhlcvFileBars` (the OHLCV cache, `split_adjust_ohlcv`, placeholder bars
  dropped); `adapters/elliott_catalog_files.py` `FileCatalogStore`, the only writer of
  `Data/elliott_catalog_<day>.json` and `Data/elliott_catalog_log.jsonl` (named in `aether.ledgers`).
- **Wiring:** `aether.bootstrap.research_elliott()`. CLI: `scripts/backtesting/elliott_catalog.py`.
- Descriptive only: S2/S3 (roadmap #119) decide whether a count predicts anything.
- **Per-stock fit:** `domain/elliott_fit.py` + `elliott_fit_app.py` `ElliottFit` (G0 -> G2 settings per stock, own-shuffle test), `research_elliott_fit()`, CLI `scripts/backtesting/elliott_fit.py`; `Data/elliott_fit_<day>.json`.
- **Forward tracker:** `elliott_forward_app.py` `ElliottForward` follows the confirmed cells' new setups on new bars (`research_elliott_forward()`, CLI `scripts/backtesting/elliott_forward.py`, nightly AETHER_ElliottForward); `Data/elliott_forward_<fit day>.json` and `Data/elliott_forward_log.jsonl`.

## Momentum top 10 in shadow (R&D #145)

R&D #145 ran a monthly momentum top 10 through the live portfolio rules (2012 on) and it passed its
pre-registered rule, but the top 5 stocks made 70% of the profit. So the list is recorded and scored,
not traded. Research data only; nothing in the trade run reads it.

**Public API (`api.py`, 0.3.0; 0.5.0 adds `MomentumPaper`, `PaperReplay` and `PaperLog`):** `MomentumShadow` (the use case), the frozen value objects
`MomentumList` and `Pick`, `MOMENTUM_RULE`, and the ports `BarsSource` and `MomentumLog`.

- **`domain/momentum.py`** (pure): `signal` (12-month return skipping the last month, and 60-day
  volatility, on the last close), `last_complete_month_end`, `build_list` (bars after `as_of` are
  never read) and `score` (each pick's return over 20 sessions minus SPY's, from today's bars).
  The same rule as `scripts/backtesting/momentum_stops_study.py`; on 2026-11-30 both gave the same
  10 names in the same order.
- **`momentum_app.py`:** `MomentumShadow.record(today=)` appends one list per complete month. It
  reads only SPY's dates when that month is already logged. `scorecard()` scores the whole log.
- **Adapters:** `adapters/momentum_jsonl.py` (`JsonlMomentumLog`, the only writer of
  `Data/momentum_shadow.jsonl`, `ledgers.MOMENTUM_SHADOW_FILE`) and `adapters/ohlcv_bars.py`
  (`CachedBars`: split-adjusted closes through `risk_utils._load_ohlcv_bars`; transitional until
  `market_data`'s `OhlcvService` serves split-adjusted bars).

**Review rule (owner 2026-12-21, fixed before the first live list):** `domain.momentum.review`.
One list a month swings widely, and confirming the edge from live lists alone would take about 36
months, so the shadow's job is to catch a break. The bands are the backtest's own distribution of
this score (178 lists, 2012-2026, the study's own years, so somewhat flattering):
- **WAIT** under 6 scored lists;
- **AMBER** when the last 6 lists average below -1.40 points (the backtest's 5th percentile);
- **RED** when the last 12 average below -0.06 (5th percentile): the edge looks broken, so flag it on
  the roadmap and stop considering it for money;
- **GREEN** otherwise.
`eligible_for_owner_review` needs 12 scored lists and a 12-list mean of at least +0.60 (10th
percentile). Even then the owner decides, and any money goes in small and under the study's stops.

**Wiring:** `aether.bootstrap.research_momentum()`. The daily Oracle run
(`aether_oracle.momentum_shadow_section`) records the list and adds a one-line email note on the
run that records it, with the review status. `python scripts/monitoring/momentum_shadow.py` prints the scorecard
(`--record` records a missing month by hand).

## Momentum top 10 as a paper portfolio (0.5.0)

Owner 2026-12-31: "yes, set up momentum top 10 as a second paper portfolio". The same list, run as a
$10,000 paper book from the AI game's first day (`START` 2026-06-17, `INITIAL` 10,000), so the two
compare on the same days. Research data only; nothing in the trade run reads it.

- **`domain/momentum_paper.py`** (pure): `snapshot_rows` (one row per replayed day not yet logged;
  the open book only on the last day; rows before the first recording are `backfill`), `summary`
  (return, drawdown, trades, vs SPY from the first open and vs the game's equity when given) and
  `max_drawdown`.
- **`momentum_paper_app.py`:** `MomentumPaper.record(today=)` and `report(game_equity=)`.
- **Ports:** `PaperReplay` (the rules replayed from a start date) and `PaperLog`.
- **Adapters:** `adapters/momentum_replay.py` (`StudyReplay`) runs #145's own code,
  `momentum_stops_study` for the lists, regime stand-in and panel and `portfolio_backtest.simulate`
  for the book, so the paper rules can't drift from the tested ones. It is the only module under
  `aether/` that reaches into `scripts/backtesting`, and it loads those modules on the first `run`.
  `adapters/momentum_paper_jsonl.py` (`JsonlPaperLog`) is the only writer of
  `Data/momentum_paper.jsonl` (`ledgers.MOMENTUM_PAPER_FILE`), append-only.

**Wiring:** `aether.bootstrap.research_momentum_paper()`. Task `AETHER_MomentumPaper` (19:15) runs
`scripts/monitoring/momentum_paper.py --record`; without `--record` it prints the report, with the
game's equity read through `bootstrap().portfolio_queries` (the research service never reads the
game's file). The dashboard's **Research → Paper vs Game** reads `MomentumPaper.view()` through
`data_api.read_momentum_paper` (`/api/momentum-paper`): the log alone, no replay; each row carries SPY as
dollars and, on the night it was written, the game's equity reading (the game keeps no daily equity history).

## Intel email filter (0.4.0)

**Public API (`api.py`, 0.4.0):** `intel_verdict(sender, subject, body, allow_senders=None)`,
`decode_subject`, `message_text`, `DEFAULT_ALLOW_SENDERS`. Pure rules in `domain/intel_filter.py`, no I/O.
An allowed newsletter sender passes first; other mail is skipped on our own alert/notice subjects and
passes only with 2+ different finance words. `external_intel.py` (the scan) calls it;
`config.json` → `email_intel.allow_senders` replaces the default sender list.
