# 🛡️ Project AETHER: Master System Reference Manual

Welcome to the **AETHER Master System Reference Manual**. This document serves as the absolute, single-source-of-truth registry for AETHER's architecture, predictive models, technical indicators, risk heuristics, self-healing systems, quality assurance protocols, and calibration configurations. 

Use this manual as your core blueprint whenever you want to **add, remove, or modify** any system feature, symbol, or mathematical parameter.

---

## 🗺️ 1. System Data-Flow Architecture

AETHER operates via a strict, circular **"Zero-Trust" data loop** designed to maintain absolute data integrity and prevent overwrite collisions:

```text
[Master Source] (state_of_the_day.xlsx in Root)
       │
       ▼
[History Backfiller] (run_history.py & rapidapi.py) ──► Saves to ──► [Local Database] (Data/Symbol_full/)
       │                                                                      │
       ▼                                                                      ▼
[Processing Engine] (main.py / powergauge.py / scoring.py / patterns.py) ─────┘
       │
       ├─► Generates ──► [Automated Output] (Data/state_of_the_day.xlsx)
       │
       └─► Executes ──► [AI Risk Portfolio Manager] (ai_portfolio_game.py)
                                │
                                └─► Triggers ──► [Shadow Copilot] (real_copilot.py) ──► Emails tickets
```

### 🚫 Core Rule of the Master Source:
*   **The Root `state_of_the_day.xlsx` is the Master Source.** All new symbols, initial watchlists, or manual profile parameters must be added to *this* file.
*   **The `Data/state_of_the_day.xlsx` is the Automated Output.** The processing engine (`main.py`) reads the Master Source, runs the quantitative scores, and overwrites the file in the `Data/` folder. **Never edit the file inside the `Data/` folder directly, as your changes will be erased on the next pipeline run.**

---

## 📊 2. Master Capabilities & Features Catalog

### A. Core Prediction & Scoring Models
*   **`buying_ratio` (BR) Model (`powergauge.py`):** Compiles Chaikin PGR, sub-category ratings, relative volume, OB/OS, Long-Term Trend, Money Flow, and weekly seasonality into a consolidated score in `[-10.0, +10.0]`.
*   **`S10` Short-Term Entry Score (`scoring.py`):** Calculates entry quality over a 10-day horizon (`[-10.0, +10.0]`). Compiles Relative Volume, OB/OS, Money Flow, contrarian Industry Strength, contrarian Long-Term Trend, Seasonality, Market Regime, Fibonacci, RSI Divergence, and pattern overlays.
*   **`L60` Long-Term Position Score (`scoring.py`):** Measures intermediate-to-long-term trend durability over a 60-day horizon (`[-10.0, +10.0]`). Focuses on core moving average alignments and primary trend strength.
*   **SPY-RSP Breadth Divergence Guard (Active):** Standardizes a trend score for Cap-Weighted **SPY** and Equal-Weighted **RSP**. If `SPY - RSP > 4.0`, it flags a technology-concentrated, narrow market top and automatically downgrades the active risk profile by one level (e.g. `BALANCED` ➡️ `DEFENSIVE`).
*   **Weekly Seasonality Detection Engine (`scoring.py`):** Groups historical daily closing prices over 25 years by `(month, week_of_month)`. Calculates the historical 10-day forward return of that calendar week and applies a weighted tailwind (`+1.0`) or headwind (`-1.0`) factor.
*   **Fibonacci Retracement Score (`scoring.py`):** Maps the current price against key retracement levels (23.6%, 38.2%, 50.0%, 61.8%) computed from historical high-low channels.
*   **RSI Divergence Engine (`scoring.py`):** Detects classic bullish and bearish divergences between price and RSI(14) to identify short-term momentum exhaustion and trend exhaustion.
*   **AI Sell Evaluation Engine (`sell_eval.py` & `prompts/sell_evaluation.md`):** A hybrid qualitative reasoning module that combines an LLM's fundamental analysis of company-specific risks (earnings outlook, structural headwinds, competitive decay) with technical charts to deliver a clear `SELL`, `REDUCE`, or `HOLD` second opinion on active reviews.
*   **Digit-Sum Factor (`scoring.digit_sum_score`, status):** still added to S10 (and half to L60), but R&D #72 (2026-11-12) found no out-of-sample value (rebuilt from pre-2023 data: ranking IC -0.0008, t -0.61; portfolio t 1.42): verdict REMOVE, pending its removal PR.

### B. Advanced Pattern Recognition Suite (`patterns.py`)
*   **Candlestick Pattern Engine:** Tracks and aggregates **17 distinct Japanese candlestick patterns** over a 5-day lookback window.
*   **Chart Pattern Engine:** Detects structural chart formations including **Head & Shoulders**, **Inverse Head & Shoulders**, **Double Tops**, **Double Bottoms**, **Cup & Handle**, **Bull Flags**, and **Bear Flags**.
*   **Momentum Pattern Engine:** Identifies 20/50 SMA crossovers (Golden/Death Crosses) and MACD crossovers (signal lines and trend crossovers).
*   **Contrarian Calibration Override:** Programmatically negates the combined pattern score (`-1.0 * pattern_score`) because backtests prove overbought patterns act as contrarian, meaning low scores represent bullish bottoming recovery plays.

### C. Active Risk Management Heuristics (`ai_portfolio_game.py`)
*   **Adaptive Strategy Profiles:** Automatically scales portfolio settings based on broad market momentum (`SPY L60` score):
    *   `DEFENSIVE`: Max 3 open positions, 10% maximum trade size, minimum 50% cash buffer.
    *   `BALANCED`: Max 5 open positions, 15% maximum trade size, minimum 20% cash buffer.
    *   `AGGRESSIVE`: Max 6 open positions, 15% maximum trade size, minimum 0% cash buffer.
*   **`is_bottom_confirmed()` 3-day Slope Trigger:** Computes the first and second derivatives of a stock's 3-day price slope to verify that the downward velocity of a pullback has flattened and turned positive (average slope > 0.5% and accelerating).
*   **The "On-Trigger Strike" (Strike Trigger):** Allows immediate entry into bottom-confirmed setups, bypassing strict Defensive profile score restrictions.
*   **Unified Exit Policy (`sell_rules.exit_decision`):** Single source of truth for sell/status decisions — a hard ATR stop-loss floor (a static `price <= stop` check, now **enforced**; 1.5/2.5/3.5×ATR by profile, cost×0.92 fallback) always wins, then a soft momentum signal (S10+L60<0), then hold.
*   **Flower Protection (Peter Lynch):** A soft exit on a position that is in profit AND above its 50-day MA is downgraded to REVIEW instead of SELL — winners aren't dumped on a momentum dip. Only ever overrides the soft signal, never the hard stop.
*   **The "Catastrophic Gap Guard" (CNXC Trap Protection):** Instantly rejects any BUY order if today's live price is more than 8% below yesterday's workbook close, protecting capital from waterfall crashes on earnings panics.
*   **The 2.5-Sigma Bubble Guard:** Dynamically calculates any asset's Z-score distance from its 500-day moving average. If the Z-score `> 2.5` (Super-Bubble Zone), the asset is blacklisted from new purchases, avoiding overextended parabolic peaks.
*   **High-Score PGR Bypass & R:R Waiver (R&D #13 & #32 Unification):** We delegate candidate validation to a centralized, AI-agnostic quantitative validation gate `is_elite_breakout_candidate()`. If a candidate exhibits an extreme, high-conviction Combined Trend Score ($\ge 8.0$) and positive Short10 momentum ($\ge 2.0$), the system completely waives both the Chaikin PGR rating constraint and the strict 2:1 Risk-to-Reward gate! This prevents slow fundamental data or static R:R traps from blocking high-alpha breakouts (such as `SAM` or `CVEO`).
*   **Split-Adjusted Level Detection (`risk_utils._split_adjust_ohlcv`):** The local OHLCV cache is raw Alpha-Vantage, **unadjusted** (no adjusted-close field), so a stock split inside the pivot/ATR lookback leaves pre-split bars at ¼× or 4× the current price scale — poisoning swing-low support, swing-high resistance, and ATR. Every unadjusted series is now back-adjusted onto the current scale (cumulative product of detected split ratios) before `detect_support`/`detect_resistance`/`_atr_from_series` and the separate `calculate_atr` path run. A day-over-day close ratio outside `[0.55, 1.8]` is a split candidate, confirmed **only** when the open moved by ~the same factor (`|r_open − r_close| ≤ 0.35·r_close`) — so a real intraday crash (open near prior close) is preserved, not adjusted away. No-split symbols hit a fast path with zero behavior change. Surfaced by the Aug-8 leveraged/inverse/crypto levels study, where unadjusted pivots were the dominant cause of that cohort's low backtest win-rate.

### D. Structural Email Intelligence Scraper (`extract_email_intel.py` & `external_intel.py`)
*   **Multi-Folder Newsletter Scanning:** Scans your Gmail `INBOX`, `[Gmail]/Promotions`, `[Gmail]/Spam`, and `[Gmail]/Trash` to aggregate financial newsletter research, capturing ideas that bypass your standard inbox.
*   **Deep Signal Extraction Pass (`extract_email_intel.py`):** Uses custom rubrics (`prompts/email_intel_extraction.md`) to extract high-cognitive parameters:
    *   **Dated Catalysts:** Contract expirations, regulatory deadlines, and earnings dates.
    *   **Supply Chain Facts:** Physical capacity constraints, tonnage, and GW volume constraints.
    *   **Missing Tickers:** Outlooked downstream or upstream plays the newsletter author did not explicitly highlight.
    *   **Implied R&D Topics:** Analytical ideas implied by data trends to enrich ongoing R&D.
*   **Adversarial Claim Verification (`_verify`):** Runs an isolated Zero-Trust second-pass verifier LLM on extracted claims, categorizing them as `VERIFIED`, `PLAUSIBLE`, or `QUESTIONABLE` to protect your decision loop from typical newsletter exaggeration.
*   **Symbology Cross-Referencing & US Format Filtration (`verify_symbols`):** Validates extracted symbols against your active (~485-symbol) Research universe, automatically attaching the Power Gauge Rating (PGR) and combined technical score to matching symbols, and isolating unlisted plays. Employs a strict **`is_valid_us_ticker()`** regex gate to automatically filter out non-tradeable garbage tokens, private companies, or foreign suffixes (such as `SpaceX`, `Anthropic`, or `2449.TW`) from your reports.
*   **Rich Structural Layout rendering:** Aggregates and displays catalysts, watchlist omissions (with interactive hover reasons), and bulleted R&D ideas in your Daily Trade Report HTML emails.

### E. Multi-Stock Comparison & Ranking (`aether/stock_compare.py`)
*   **Deterministic Comparison Engine (`compare_data`):** One pure, LLM-free, network-free function selects the requested symbols straight from the already-computed Research rows (no recompute, no extra workbook reads) and ranks them by combined score — ties broken by confirmed setup, then reward:risk, then symbol — so the ordering is fully stable and reproducible. This is the **single source of truth**; every surface below ranks the identical numbers the identical way.
*   **Freshness-Aware (Zero-Trust):** Each row carries a `stale` flag when its stop/target fell back to a fixed % off price (old OHLCV cache), and a comparison-wide `stale_warning` fires if any compared symbol is stale, so levels are never shown as exact when they are only approximate.
*   **Optional AI "WHY" Narrative (`summarize_comparison`, `prompts/compare_stocks.md`):** On demand, layers a ranked WHY read over the quantitative factors only (no web access). Degrades gracefully — when the rubric, a provider, or the provider call is unavailable it returns a plain-language reason (shown to the user) instead of a bare failure.
*   **Four Surfaces, One Engine:** The **Research page** (row-selection checkboxes + inline compare panel + on-demand Summarize), the **web chat** ("compare/vs" intent → ranked side-by-side), the **console** (`scripts/analysis/compare_stocks.py … --summarize --send`), and the **`/compare-stocks` agent skill** all call the same engine. The agent surface additionally layers live news/events web search on top of the shared rubric.

### F. AI Provider Layer (`aether/ai_client.py`, R&D #53)
The AI only advises; it never gates a trade. Every caller catches a failure and falls back to its rule-based answer.

*   **Call sites name a tier, not a provider.** `cheap` is for short, frequent calls: intel extraction, the setups' one-line risk audit, sell eval, scarcity classification. `strong` is for rare, longer calls: stock compare, web chat, research Q&A, intel verification. A test (`tests/test_ai_tiers.py`) fails if a production call site leaves the tier out.
*   **Providers are config, not code.** `config.json` → `ai.providers` holds one block per provider: `type`, `model`, `endpoint`, `api_key_source` (`env:VAR` or a literal key), and optional `extra_body`. `ai.tiers` holds ordered lists of provider names. Switching from a free to a paid provider means editing a tier list and enabling a block. `config.json.example` starts with free providers only: Groq first, then Gemini (Flash-Lite for `cheap`, Flash for `strong`). OpenRouter's free models are not used, because about half of their hosts may train on prompts and these prompts hold positions. The example also has disabled blocks ready for OpenRouter (paid), Together, Fireworks, Mistral, Azure OpenAI (v1), Bedrock and Anthropic. The plan is to move to paid models as soon as a realized, cash gain covers their cost (R&D #53).
*   **Transports.** `TRANSPORTS` maps each `type` to one function with the same signature: `openai_compatible` (any `/chat/completions` endpoint with a Bearer key), `anthropic` (Messages API), `gemini_cli`. A new wire format is one new entry.
*   **Routing.** An explicit `provider=` uses only that provider. Otherwise a call tries its tier's providers, then the `strong` tier's, then `primary`, then any other enabled provider. Providers that are disabled or have no key are skipped. An empty answer counts as a failure, so the next provider gets the call. `evaluate_with_provider()` / `chat_with_provider()` return the name of the provider that answered.
*   **Visibility.** Every success logs `AI call ok` with tier, provider, model, ms and input/output size; every failure logs a warning. Preflight's `AI Providers (advisory)` check (WARN, never blocks the run) needs at least one usable provider per tier and checks that each endpoint host resolves. That check would have caught the misspelled `openrpouter.ai` host that stopped every AI call on PROD from 2026-09-24 to 2026-10-05.
*   **Choosing providers.** With `AETHER_AI_CAPTURE=<file>` set, each request is appended to a JSONL file (it holds position data: keep it local). `scripts/diagnostics/ai_provider_bakeoff.py` runs those prompts through several providers and writes the answers side by side.

### G. Earnings Research Data (`aether/earnings_history.py`, research service `LabelReleases`, R&D #98)
Research data only: nothing in the trade run reads it.

*   **Report dates.** `python -m aether.earnings_history` builds `Data/earnings_history.json` from SEC 8-K item 2.02 filings (accession, acceptance time in New York time, the first session after the release). It reports SEC blocks, expired cache and missing pages and exits 1 instead of writing a partial file.
*   **Press-release labels.** Task `AETHER_Earnings8K` (`scripts/monitoring/earnings_8k_labels.py`) (research service: `aether/services/research/earnings_app.py`, wired by `bootstrap.research_earnings`) fetches each new report's press release and asks the `cheap` AI tier, with one fixed prompt (`PROMPT_VERSION`), for results (beat / miss / inline / unclear), guidance (raised / lowered / maintained / none / unclear) and tone (-2..2). Output: `Data/earnings_8k_labels.jsonl` (its only writer), one row per report with the provider, the model and how the document was picked. The prompt holds only the release text, no ticker or date. An SEC block or AI outage writes nothing and exits 1. Used by the R&D #98 Part B study.

---

## 🧱 3. System Resilience & Headless Safety Gates

*   **E\*TRADE Session & TLS Safety (PRs #253, #257, #270):** every E\*TRADE, Chaikin and EDGAR call verifies TLS certificates (Windows trust store via the optional `truststore` package, else certifi; `AETHER_TLS_TRUSTSTORE=0` opts out of the store, never out of verification; `scripts/diagnostics/tls_precheck.py` before a deploy). A certificate failure in the token check or renew, or a token file saved on another machine, never triggers an automated login.
*   **Strict Pricing Verification Gate (`data_api.py`):** Reconciles every loaded position price (E*TRADE live, Excel fallback, and AI Game) against the local `Symbol_full` settled close cache. Raises `PricingDiscrepancyError` on deviation exceeding the configured tolerance, protecting the portfolio from silent price corruption.
*   **Autonomic Cache Self-Healer (`ai_portfolio_game.py`):** Checks `Symbol_full` OHLCV caches for missing or stale files before each evaluation loop. If a cache is stale, triggers an on-demand RapidAPI backfill (`_heal_symbol_cache`), un-blinding critical safety rules like Winner Protection and MA crossovers.
*   **Consolidated Intraday Stop Breach Alerts (`intraday_monitor.py`):** Batches all stop breaches detected in a single monitor pass into one summary email instead of one email per breach. Missing quotes are one warning per pass; when half or more of the positions have no price, one "stop monitor has no prices" email goes out per day, and a position with no quote keeps its known breach state. A symbol listed more than once on Short_Long is checked once, against its highest stop, and the duplicate is logged. Each breach gets a factual note (price, % below the stop) and no AI-written cause or "close immediately" advice: from just a price and a stop the AI invented causes and numbers (2026-11-19). It does not run on a weekend or market holiday (prices would be the last close), and a breach already reported is emailed again only after a further 3% drop or a stop change; a new breach alerts at once (PROD review 2026-11-22: 12 emails on a falling day at the old 1% step).
*   **Daily-Repeating Task Triggers (`register_agent_tasks.ps1`, from `scripts/utils/scheduled_tasks.json`):** Registers Windows Task Scheduler triggers with `-Daily` repetition so the Watchdog and Stop Monitor continue through weekends without manual re-registration. All active scheduled tasks run headlessly as **S4U background services (No-Password `/np` mode)** under your Windows user account, permanently preventing Event ID 332 "user not logged on" scheduling failures.
*   **Systemic Crash Circuit Breaker (`circuit_breaker.py`):** Audits SPY single-day return (< −2%), rolling 10-day drawdown (< −5%), and VXX surge (> +15%) every run. When triggered: freezes queued BUY orders, tightens non-scarcity stop-losses to 1×ATR, and backfeeds the event to `Data/trade_history_dna.json`. AETHER Elastic Memory caches original stops and restores them automatically once the market stabilizes, unless a ratchet raised the stop after the tightening (then the higher stop stays).
*   **Pre-Flight Buy Gate (`aether/preflight_status.py`, `steps.apply_preflight_gate`):** The morning pipeline records its pre-flight verdict in `Data/preflight_status.json`. When today's verdict is FAIL (or unreadable), the scheduled trade run makes no new buys, scale-ins or queued BUYs; stops and exits still run. A run started by hand with `ai_portfolio_game.py --run --force` may buy, and logs `[Pre-flight Gate] bypassed by --force`. The same run applies a **data-health freeze** (`steps.apply_data_health_gate`): when `data_completeness.check()` reports fields gone empty, a snapshot-count drop, bad values or missing bars, no new buys; only fields the game reads count (`data_completeness.GAME_INPUT_FIELDS`); emptied ones are remembered in `Data/data_gate_memory.json` (the module's own file, not the game state) until they fill again, the evening email shows the freeze while it holds, and `python -m aether.data_completeness --accept-fields <field>` releases a field for good (edits only that file, after a backup). Missing snapshots for the last session, or a check that cannot run, also freeze buys.
*   **Trade DNA Bootstrapper (`bootstrap_dna.py`):** One-time setup script. Parses `Data/ai_portfolio_game.json` history, pairs BUY/SELL transactions via FIFO, backfills buy-state DNA (PGR, scores) from Excel backups, and seeds `Data/trade_history_dna.json` with past closed trades.
*   **Feedback Retrospective Analyzer (`retrospective_analyzer.py`):** Run weekly (manually or scheduled). Separates winners from losers across `trade_history_dna.json`, statistically clusters recurring failure patterns (requires ≥3-trade samples), writes rejection rules to `Data/failure_dna_rules.json`, audits circuit breaker "near-miss" threshold boundaries, and outputs `Data/retrospective_report.txt`. Run by hand, it sets the live rules. The Saturday AETHER_PatternDiscovery run (Phase 7 of `pattern_discovery.py`) calls it with `--report-only`: the rules go to `Data/failure_dna_rules_proposed.json` and the report lists how they differ from the live ones, so no scheduled job changes which buys the game rejects (#274). The game now matches the analyzer's z-score rule (`greater_equal_2.5`); it matched only `greater_than_2.5` before. *Behaviour reflection* (2026-11-17, read-only, `aether/behaviour_reflection.py`): the report also shows the game's own actions from the ledger: sells by exit type per month with what the stock did 10 sessions later vs SPY, new-buy results vs SPY, score whipsaw after a buy (decision log), turnover and median days held, and Rule B banks followed by a scale-in within 5 sessions. A flat trade no longer counts as a win, the breaker list says "last 5 of N", live buys now record the Setup flag in the trade DNA, and the email's validation table shows the pattern name and its real average return.
*   **The \"AETHER Healer\" (`watchdog.py`):** Headless, synchronously blocking AI self-healing loop. Intercepts pipeline tracebacks, invokes `claude.exe` (configured via `AETHER_HEALER_CMD` env var) with a structured 6-step diagnostic protocol (`prompts/self_healing.md`), applies a minimal code fix, runs the full test suite, and commits only on green. A `self_healing.lock` circuit breaker prevents recursive loops.
    *   *Cross-Process Execution Singleton (`watchdog_run.lock`):* Implements a strict, atomic file-lock (`Data/watchdog_run.lock` with native `tasklist` PID matching and automatic `atexit` cleanup handlers) that immediately exits if another instance is already running, preventing dual-process file locks, database conflicts, or log collusions.
    *   *Non-Destructive Network Synchronization & Task Auto-Purging:* 
        *   *Network Sync:* Backs up the local `Data/` folder to the configured network backup share with native `robocopy` (non-destructive `/E`). It copies the top-level `Data/` files first (game state, ledgers, workbook, config; logs excluded) with their own 300 s limit and records `last_core_success`, then the full tree with a 1500 s limit. Runs once a day from the `AETHER_Data_Backup` task (time in `scripts/utils/scheduled_tasks.json`; `scripts/utils/run_data_backup.py` is the only caller), after the day's data collection: if a collecting script (daily_task, main.py, run_history.py, rapidapi.py, the pipeline) is still running it waits up to 2 hours first. Exits 1 when the share is offline or the copy fails. The sync still refuses to run during NYSE trading hours (6:30 AM - 1:15 PM PST). The evening report shows the last successful backup and flags it when older than 30 h.
        *   *Stray-Task Auto-Purging (Pillar 1 Self-Sanitation):* Scans Windows Task Scheduler hourly, parses all AETHER/AnalyzeFinData tasks, and programmatically exports stray, non-whitelisted, or duplicate tasks (such as `AnalyzeFinData_Morning_Test`) to `Data/task_backups/` as an XML config, deletes them, and dispatches an active email warning notification.
        *   *Retired tasks and the missed-run alert:* a manifest entry with `"retired": "<reason>"` is never registered (`register_agent_tasks.ps1` disables one that exists) and is not audited. From 07:30 PT on an NYSE session day, the watchdog alerts once a day when `Data/run_stamps/trade_execution.date` (written by the scheduled 07:00 trade run) is not today's.
        *   *No Gemini CLI in scheduled tasks:* the four CLI agent tasks are retired (HTTP 403 on PROD). Their work runs in Python, and the AI part goes through `aether/ai_step.py` (our `ai_client`, config `ai` providers and tiers). An AI step that can't run is skipped, logged and reported in the job's email; the computed output is kept. `AETHER_PatternDiscovery` (Saturday 10:00, `scripts/backtesting/rd_pattern_discovery.py`) replaces RD_Scientist; `AETHER_StatusReport` (14:00 on NYSE sessions, `scripts/utils/skill_report.py --skill status`) replaces PostMarketReporter. DailyDriver duplicated AETHER_Morning and PostMarketSync had no skill file, so neither has a replacement.
*   **Live Requalify (`POST /api/requalify`, `GET /api/requalify/{run_id}`):** Two-phase AI position analysis available from the Accounts tab and Symbol detail modal. Phase 1 fetches live Chaikin data (`powergauge.get_symbol_data`), runs the deterministic exit engine (`sell_rules.exit_decision`), and generates an AI recommendation using `prompts/requalify.md` (BUY MORE / HOLD / REVIEW / REDUCE / SELL). Phase 2 runs in a background thread, scrapes recent news, re-runs the AI with news context, and the frontend polls `GET /api/requalify/{run_id}` to update the result in place.
*   **Shared E*TRADE login (`aether/etrade/store_db.py`, opt-in `AETHER_ETRADE_STORE=db`):** machines that share one E*TRADE consumer key (PROD and dev) keep one token, the re-auth counters and the renew/re-auth locks in the `database.url` Postgres, so a login on one machine no longer kills the other's token. The token row is a Fernet-encrypted blob (key derived from the production consumer secret); browser state stays per machine; a rejected token is deleted only while the shared row still holds it. When the database can't be reached, each machine uses its own files (one warning per operation) and may log in as before; after a failure a process skips the database for 5 minutes (`SHARED_RETRY_S`). Lock leases use the database's clock. Without the opt-in nothing changes.
*   **Chaikin Session Renewal (`scripts/monitoring/chaikin_reauth.py`, PR #251):** the ~7-day Chaikin token is renewed by `AETHER_Chaikin_Reauth` (daily 08:00, `--weekday-aware`, opens Chrome on a logged-on desktop) on a weekday before it runs out; at the weekend only if it dies before Monday 08:00. `AETHER_Chaikin_Runway_Watch` (daily 07:00, `--notify-days 2.5`) never opens a browser and emails a reminder at most once a day, naming the expiry. The System page's two Chaikin buttons run the same script (admin only). The 08:00 renewal fills in the login and waits up to 10 minutes (`--login-timeout`) for someone to click Login, emailing once that it is waiting; the hourly watchdog and data fetches never open a browser (a headless login cannot pass Turnstile) and send at most one 'session needs a login' email per 6 hours (state in `Data/chaikin_alert_state.json`). If the Chrome profile is still logged in, the login skips the form; a renewal that gets back a token expiring no later than the old one is reported as a failure, not a renewal (PROD 2026-11-30). The System page's Chrome login (`--cdp`) likewise waits for a token that expires later than the current one: a Chrome still logged in shows the current token, so it says once to log out of Chaikin and log in again (2026-12-03).
*   **Dashboard Login for Private Data (`server.py::_require_admin`, PRs #243, #252):** real accounts, the private plan page, the OceanView tab, logs, chat, live requalify, Compare's AI summary, running or healing tasks, E*TRADE status and re-auth, and an admin-only task's output need the login (`web.admins`, 12-hour sessions; set `web.secret` so sessions survive a restart). Market data and the paper game stay open.
*   **Proactive E*TRADE Session Keeper & Anti-Ban Cooldown (`watchdog.py` & `aether/etrade/__init__.py`):**
    *   *Hourly upkeep:* Every hour the watchdog calls `scheduled_reauth()`. It renews the token over HTTP and only opens a headless browser if the token is dead, the profile is trusted and the breaker is clear (see `ETRADE_AUTH.md` §3). The renewal lockout is **`55 minutes`**, so hourly runs can renew without the session going stale.
    *   *Pre-Flight Verification:* Before `get_tokens` returns a cached token, it checks it against the `accounts/list` endpoint. If E*TRADE rejects it, it tries one renew first, because a token goes inactive after 2 hours idle. Only if that fails is the token moved to trash and a new login tried. A token from the previous day is renewed and then checked, so a dead one is never reported as live.
    *   *15-Minute Reauth Cooldown (Anti-Ban Guard):* Implements a strict 15-minute reauth cooldown (`etrade_cooldown.lock`) inside `get_tokens()` to prevent rapid-fire browser logins during connection glitches, permanently shielding your brokerage account from rate-limiting bans.
    *   *Zero-Touch Headless Daily Mint via Software TOTP (`aether/etrade/__init__.py::_get_verifier_via_totp`):* When an `etrade_totp_secret` (Symantec VIP SYMZ) is configured, the cold daily reauth self-completes MFA with a `pyotp`-generated 6-digit code typed into E*TRADE's dedicated `#securityCode` field (never appended to the password) — no SMS wall, so the overnight door needs no human. A `_fill_verified()` guard types-then-verifies each field to survive the login form's skeleton→hydrate race (dropped keystrokes → recovers via `fill()`), and the same anti-ban circuit breaker still gates every attempt. Wired through the one `_login_headless` choke point; a TOTP-configured env is treated as trusted so an unseeded profile no longer blocks the mint. Provisioning + one-time E*TRADE 2FA registration is done via `scripts/etrade_totp_wizard.py`. Offline-hermetic tests in `tests/test_etrade_totp_login.py`; the daily task is only installed after one live headed mint passes on the clean-egress host.
*   **Windows CP1252 Console Fallback (`console_safe.py`) — bug-fix workaround, not a feature:** A defensive patch for a legacy-Windows console bug, not a designed capability. The three scheduled entry points (`watchdog.py`, `ai_portfolio_game.py`, `autonomous_pipeline.py`) each call `console_safe.install()` — a single shared implementation — which reconfigures `stdout`/`stderr` to UTF-8 and wraps them in a `SafeStreamWrapper` that, on `UnicodeEncodeError`, re-encodes the line with `errors='replace'` — so a stray non-ASCII glyph (emoji, `↑`) degrades to a placeholder (`?`) instead of crashing a headless Task Scheduler run. `install()` is idempotent and a no-op off Windows. Scope is those three processes only: scripts that don't call it, and any child `python` invoked without `PYTHONIOENCODING=utf-8`, can still raise cp1252 errors — so this reduces, but does not "completely prevent," console encoding crashes.
*   **The RapidAPI "Content Validation & Symbology Gate" (`rapidapi.py`):** 
    *   *Content Validation:* Verifies that the API response contains valid `'Time Series (Daily)'` data before writing. If it finds a rate limit or API key error, **it aborts the write, protecting our multi-year historical files from corruption.**
    *   *Symbology Translation:* Maps E*TRADE/Chaikin period symbols to Alpha Vantage format (e.g. `MOG.A` → `MOG-A`, `IAC` → `IACVV`) at request time while preserving original filenames on disk.
    *   *Reference ETFs:* The nightly pass also fetches the reference ETFs (`CFG.reference_symbols`; default QQQ, SMH, SOXX, XLK, SPY, RSP, GDX, and VXX/UVXY in place of the VIX index, which the API does not serve; override with `rapidapi.reference_symbols` in config.json or `AETHER_REFERENCE_SYMBOLS`) when they are off the Research sheet, ahead of the rest of the queue, as soon as they miss the latest session's bar. The evening completeness check alarms when one has no bar for the previous session.
*   **The E\*TRADE "Always Refresh" Safety Gate:** Forces live HTTP token renewal requests on every single price pull. If token renewal fails headlessly (preventing browser manual inputs), **it immediately raises a RuntimeError and crashes cleanly (Exit 1)** rather than hanging on manual console prompts, allowing the Watchdog to recover.

---

## 🛡️ 4. Production & Real-Account Integrations

*   **Oracle Margin Watch (`aether/margin_watch.py`, R&D #39, PR #256):** the Oracle's email shows, for every real account with a margin loan, debt, equity, the maintenance requirement, the fall that reaches a call, open calls as the broker states them, and the sales that free the most requirement first (wash-window losses last). Live broker figures only; recommend-only.
*   **Earnings Date Flag (`aether/earnings_calendar.py`):** advisory only, nothing is blocked. The evening `daily_task` builds `Data/earnings_calendar.json` for the screen from E*TRADE quotes (`nextEarningDate`, read with the data-plane client) and Chaikin's raw response (`epsData.nextReportDate`), keeping the earliest date on or after today. The evening email marks a pick whose report is due within 7 days; the Oracle's buy cards show that, or "earnings date unknown" when neither source has one. Coverage is partial: on 2026-11-19 7 of 50 sampled symbols had a future date (E*TRADE often returns the last report's date). Built after SA was recommended on 11-18 and fell ~30% on 11-19; neither source had a date for SA, so this would not have flagged it.
*   **Drop-Risk Flag and Size Hint (`aether/drop_risk.py`):** advisory only. Counts a stock's drop days in the 756 sessions before the latest bar with `risk_utils.drop_day_flags`, the same definition R&D #115 tested (a return of -10% or worse that the next session does not fully reverse; returns across session gaps left out; real, split-adjusted bars). 4 or more marks the stock as high drop risk in the evening email and on the Oracle's buy cards (R&D #115: such buys hit a -15% worst close within 10 sessions 8.9% of the time vs 1.2%). The Oracle card also gives a size hint: the most shares at which a stop-out or a worst-1% day costs `system.max_trade_risk_pct` of the account, the game's per-trade cap. R&D #117 found skipping such buys did not help a portfolio, so it stays a warning.
*   **Oracle Buy-Idea Loss Filters (`aether/buy_specs.py`, R&D #113):** the Oracle holds back an idea that got in only through the elite-breakout waiver while more than 10% below its 52-week high (such admits hit a -15% path low within 20 sessions about twice as often, 2023-2026), and lists it under "Held back by the loss filters". An idea below a falling 200-day average stays in, flagged (mostly a volatility sign after the ATR-matched check; a volatility rule is R&D #114). The checks are pure and shared so other recommenders can call them (plan F11).
*   **One Trading Regime (`aether/regime.py`, plan F5):** the morning email, the dashboard and the status report show `ai_portfolio_game.get_market_regime_label()`, the profile the game trades on (SPY Long60 band, then the breadth step). The old report-only copy in `workbook_read` (no breadth step) is gone; `scoring.market_regime(date)` is a separate per-date score input.
*   **OceanView Tab & Context Pack (`oceanview_api.py`, `aether/oceanview_context.py`, R&D #79):** one dashboard tab for a concentrated holding (position-watch call, RETRO, lots with tax, wash-sale calendar, dated plan, study results; `/api/oceanview/summary`, admin login) and one context manifest for agents with a health verdict (ok / degraded / failed); the broker read never opens a browser.
*   **Position Watch (`scripts/monitoring/position_watch.py`):** a daily, recommend-only TRIM / HOLD / WAIT call for one concentrated holding (default INTC), with tax lots outside vest/ESPP wash windows, a concentration floor (default 30%) and a journal scored by RETRO. Any doubt in the inputs turns a TRIM into WAIT. The lots file is refreshed from E*TRADE during the workbook update (`aether/lots_refresh.py`, `lot_sources` mapping): read-only, written only when the lots add up to the position, after a backup. Position-watch's folder, config, lots and journal paths have one owner, `aether/position_watch_store.py` (the only writer of the lots file); the lots are read through the E*TRADE client's read-only accounts feed (`ETradeClient.accounts.account_keys` / `position_lots`).
*   **Tax-Loss Harvest List (`python -m aether.harvest`):** every losing position across the listed E*TRADE accounts from the live tax lots, with short/long-term loss, estimated tax value, wash-sale warnings (a buy within 30 days) and the first clean buy-back date. Read-only, recommend-only.
*   **Buy Rules in Shadow (`aether/rule_shadow.py`, plan T0.4):** every game buy and every Oracle idea gets a line in `Data/rule_shadow.jsonl` saying whether the R&D #113 loss filter would hold it back; the scorer compares later returns by that verdict. No decision changes.
*   **Markers (`aether/markers.py`, R&D #138):** named market patterns kept for study and validation, defined once (rule, funds, horizon, study). Each Oracle run logs them to their own store, `Data/marker_shadow.jsonl` (`aether/marker_log.py`, the only writer); their history is recomputed from bars; the web UI shows them under Research -> Markers (`GET /api/markers`). First marker: the 1-day rubber band on SPY and QQQ. No orders, no score; the owner's paused ride uses it as one of three manual buy triggers (2026-12-03). Two more on SPY (owner 2026-12-28, shadow only, descriptive stats, not judged): back above the 200-day after 10 closes at or below it, and a double bottom (W) breakout over the middle peak (`index_signals.reclaim_200`, `double_bottom_w`). Charts: on the tab (Chart.js) and as a PNG (`python -m aether.marker_chart <marker> <symbol> --out file.png`, like `primal_funcs.signal_chart` for patterns).
*   **Momentum Top 10 in Shadow (research service `MomentumShadow`, R&D #145, PR pending, 2026-12-21):** once per complete month the daily Oracle run records the 10 names with the best 12-month return (skipping the last month) to its own store, `Data/momentum_shadow.jsonl` (`adapters/momentum_jsonl.py`, the only writer), and adds a one-line note to the email on that run. `python scripts/monitoring/momentum_shadow.py` scores each list against SPY 20 sessions later, with a review status (from 6 lists: Amber / Red bands from the backtest's worst 5%; money only by the owner after 12 lists). No orders, no score: #145 passed its backtest but most of the gain came from a few stocks.
*   **Dated Investment Plan Check (`scripts/monitoring/invest_plan.py`):** which step of a private dated plan is due, wait a day after a market drop, holdings vs stops, days to the sell window. A paused ride resumes one step on any of three drops (SPY -2% day, SPY 5% under the last ride buy, the rubber-band marker). `--alert` (task `AETHER_InvestPlanAlert`, 06:15) emails the actions, doubts and firing watch markers once per price bar, and stays quiet on a day with nothing to do.
*   **Options & Tax Adviser (`options_adviser.py`, `aether/options_adviser.py`):** a six-strategy options menu (collar, protective put, covered call, cash-secured put, bull-put and bear-call spreads) with economics and U.S. tax flags; offline chain by default, one read-only live fetch with `--live`. The OceanView skill doesn't use it for employer stock under a hedging ban (not enforced by the tool).
*   **R&D Item 14: AI Second-Opinion Exit Override Gate (`sell_rules.ai_exit_override`, used by the game, its scenario stage and the Oracle):** Never applies to a stop breach, which always executes, nor to a position that isn't safely in profit (more than 1.0 x ATR above cost, the Flower Protection threshold). Intercepts deterministic momentum pullbacks (soft exits) and automatically overrides and downgrades them to `WATCH` or `HOLD` if the position's AI shadow verdict (e.g. `github_gpt` or `claude-3-5-sonnet`) is positive (`FLAG-FOR-REVIEW` or `HOLD`), letting strong winners run.
*   **AETHER Profit-Lock Trailing Stop Ratchet (`ai_portfolio_game.py`):** Dynamically ratchets trailing stop-losses upward as positions rally. Employs **Peter Lynch Flower Protection** (only ratcheting stops once safely in profit by $> 1.0x$ ATR) and the **Breakeven Lock Trigger** (bumping the stop to the exact purchase cost basis once the price rallies $> 1.5x$ ATR, so a normal-fill exit no longer closes below entry — subject to gap/slippage risk).
*   **Zero-Cash Drag Autopilot & 0% Cash Floors (`ai_portfolio_game.py`):** Dynamically drops the cash buffer floor to `0.0%` (allowing full 100% capital deployment) strictly during the `AGGRESSIVE` market regime (strong bull, SPY L60 > 2), completely eliminating cash drag.
*   **Fractional Share Sizing Precision (`aether/instruments.py` & `ai_portfolio_game.py`):** Supports precise, 3-decimal-place fractional share sizing (e.g., buying `1.458` shares) for core ETFs (DIA, SPY, QQQ, IWM) and S&P 100 blue chips, completely eliminating residual cash drag from whole-share integer rounding.
*   **Dynamic Position-Slot Expansion (`ai_portfolio_game.py`):** If cash above the profile's cash buffer exceeds `15.0%` of total equity (`system.slot_expand_free_cash`) and we are at the maximum position limit (e.g. 6), the system adds slots (7, 8, ...) to deploy idle cash. With a 20% buffer that needs more than 35% cash.
*   **Dynamic Pyramiding (Sizing Up Winners) & Pullback Dip Scale-In (`ai_portfolio_game.py`):** If cash exceeds `10.0%` of equity, the system dynamically scales into active, high-performing green positions. It allows pyramiding scale-ins on profitable, risk-locked winners that have strong long-term trend support (`l60 >= 2.0`) even during short-term pullback dips (`s10 >= 0.0`), purchasing more shares (up to the 15% maximum position allocation cap) and cleanly recalculating their blended cost bases. A scale-in needs the stop at or above cost, and the added shares follow the same per-trade loss cap as a new buy (`system.max_trade_risk_pct`, default 1% of equity at the stop). The price must be at or above 98% of the peak close since entry (`PYRAMID_PEAK_TOLERANCE` in `aether/scenario/steps.py`), and there is no scale-in on a symbol sold earlier the same day.
*   **Strict Short10 Momentum Floor of $\ge 2.5$ (`ai_portfolio_game.py`):** An anti-fragile risk filter backed by unmocked backtracking studies. It strictly prohibits buying any candidate if its Short-Term entry momentum score is below `2.5` on entry. In backtracking, this momentum floor blocked 40% of historically losing trades (including PKX, ETHT, and SA), raising the historical win rate from 50.0% to 66.7% and net P&L from +7.75% to +27.88% on that sample.
*   **Weekday Price Closing Change Streaks:** Computes Green/Red streaks from actual trading-day closes only, filtering weekends and calendar gaps.
*   **The Real-Account Shadow Copilot (`real_copilot.py`):** Securely logs into the real-money production E\*TRADE account headlessly, retrieves active real positions, cross-references local technical sheets, and emails HTML SELL and BUY trade tickets (no execution keys required).
*   **The Agnostic Online Fallback Scraper (`ai_portfolio_game.py`):** Scrapes real-time prices from Google Finance (`jsname="Pdsbrc"`).
*   **NYSEARCA ETF Exchange Suffixing:** Appends the correct exchange suffix (`NYSEARCA`, `NASDAQ`, `NYSE`, `AMEX`) to ETF symbols for Google Finance fallback pricing when the E\*TRADE API is offline.

---

## 🧪 5. Quality Assurance & Testing Suite

*   **Development Tab: Project Model (`aether/dev_progress.py`, `GET /api/dev/project-model`, PR #242):** the R&D #78 redesign's steps, fixes and services with status and PR (from `plans/aether-services-progress.json`), plus code metrics measured live on each load (lines in the game root, `aether/scenario`, `aether/services`; `game.X` calls, `_pkg()` shims, magic `row[N]` indexes). Read-only, no login.

AETHER possesses an automated, rigorous unit-testing suite (**296 tests** across scoring, sell-rules, circuit breaker, exit-decision scorecard, config, breadth filter, DNA ledger, and sheet sync) that programmatically verifies the mathematical and operational correctness of all system components.

### 🚀 How to Execute the QA Suite:
Before committing any code modifications, always execute the full test suite using our virtual environment:
```powershell
.\venv\Scripts\python.exe -m unittest discover tests
```
*   **Expected Output:** `Ran <N> tests in XXs. OK` (all green)
*   **Pre-Flight Linter:** `daily_task.py` executes `ruff check` on every single daily run before executing the trading logic, blocking any run if syntax or style issues are detected.

---

## 🎛️ 6. Calibration & Model Tuning Guide

AETHER's factor weights are fully customizable and backtest-driven:

1.  **Where Weights Are Stored:** All short-term and long-term weights are centrally configured as lookup dictionaries in **`scoring.py`** and **`patterns.py`**.
2.  **How to Run the Backtester:** To calculate how predictive our factors are across nearly 300,000 historical data points, run the factor ratings backtester:
    ```powershell
    .\venv\Scripts\python.exe scripts\backtesting\backtest_ratings.py
    ```
3.  **How to Interpret Backtest Output:** The backtester prints the **10-day forward return spread** for each factor and outputs a **Suggested Weight**:
    ```text
    --- CHART PATTERN SCORE - Raw Factor Spread (Phase A) ---
      10d spread (high vs low bucket): 11.83%
      -> Suggested weight: +-1.5 in short_score, +-0.75 in long_score
    ```
    Simply copy these suggested weights directly into `scoring.py` to optimize the model's accuracy.

5.  **🗓️ Scheduled Milestone: Saturday, July 11, 2026 — Peter Lynch, Trader Vic, and Market Breadth Engines:**
    We will develop three major quantitative and risk-mitigation modules:
    *   **The Peter Lynch & Trader Vic Engine (`patterns.py`):** 🚀 **FULLY IMPLEMENTED, TESTED, AND DEPLOYED!** Successfully built and shipped the real-time Trader Vic **"1-2-3 Reversal"** and **"2B Pattern"** price action bottom snipers inside `patterns.py`, yielding a powerful `+2.0` score boost to bottom-confirmed setups.
    *   **Dynamic Structural Scarcity Core (80/20):** 🚀 **FULLY IMPLEMENTED, TESTED, AND DEPLOYED!** Successfully built and shipped the dedicated hard-asset allocation cap, LLM-powered asset classifier with local JSON caching (`Data/scarcity_cache.json`), and custom "shrink-ray" capital sizer inside `ai_portfolio_game.py` and `instruments.py`. The cap is **dynamic (Option C, see `plans/dynamic-scarcity-cap.md`)**: it ramps smoothly from a 20% base toward a per-profile ceiling (Aggressive 40% / Balanced 35% / Defensive 25%) as conviction (Short10+Long60) rises — replacing the old binary 8.0 cliff — and `_execute_buys()` additionally clamps every buy to the profile's per-position ceiling (Defensive 10% / Balanced-Aggressive 15%).
    *   **The SPY-RSP Breadth Divergence Filter & 2.5-Sigma Bubble Guard:** 🚀 **FULLY IMPLEMENTED, TESTED, AND DEPLOYED!** Both macro guards are active under the hood, protecting our capital from top-heavy market breadth anomalies and parabolic, overextended asset bubbles.
    *   **Instant Local Pricing & After-Hours Queuing:** 🚀 **FULLY IMPLEMENTED, TESTED, AND DEPLOYED!** Added instant local Excel-based after-hours price extraction (reducing diagnostic run latency by 87%) and real-world after-hours order queuing to completely eliminate lookahead bias and pre-market gap risk.

6.  **🗓️ Scheduled Milestone: Saturday, July 18, 2026 — The Autonomic Self-Tuning Optimizer & Retrospective (`calibrate_model.py` & `retrospective.py`):**
    We will develop a fully automated self-calibration and learning engine. 
    *   **The Optimizer (`calibrate_model.py`):** Headlessly runs `backtest_ratings.py`, parses the generated factor spreads, programmatically writes the newly optimized coefficients directly into `scoring.py` and `patterns.py` (updating designated anchor blocks), automatically runs the **296-test QA suite** to verify 100% code stability, and emails a beautiful comparative audit report to your inbox.
    *   **The Post-Mortem Retrospective & Failure DNA Loop (`retrospective_analyzer.py` & `bootstrap_dna.py`):** 🚀 **FULLY IMPLEMENTED, TESTED, AND DEPLOYED!** Successfully built and shipped the complete closed-loop retrospective system. It pairs up closed trades, chronologically backtracks their purchase dates using daily spreadsheet backups, and logs their exact PGR, scores, and Z-scores to `Data/trade_history_dna.json`. Runs every Saturday to statistically cluster true failures, automatically write active rejection rules (`Data/failure_dna_rules.json`), and output a rich human retrospective report (`Data/retrospective_report.txt`). Active rejections are autonomously enforced during buy cycles to block bad-habit trades on autopilot!

7.  **🗓️ Scheduled Milestone: Saturday, July 25, 2026 — Dividend Yield Factors & Cash Dividend Reinvestment (R&D Lab Module):**
    We will develop a comprehensive Dividend Valuation & Reinvestment engine inside `scoring.py` and `ai_portfolio_game.py` to boost our compounding returns:
    *   **Dividend Yield Factor (`scoring.py`):** Maps the current stock's forward dividend yield (sourced from live E*TRADE API quotes) into our quantitative scoring model, providing a fundamental valuation floor for defensive scarcity assets during market downtrends.
    *   **Cash Dividend Reinvestment (`ai_portfolio_game.py`):** Automatically detects dividend payout dates from held positions, collects the cash dividends, and reinvests them directly back into our cash balance to maximize capital compounding efficiency, accelerating our target trajectory toward the $20,000 portfolio goal.

8.  **🗓️ Scheduled Milestone: Saturday, August 1, 2026 — Momentum Balancing & Market Summarization Skills (R&D Lab Module):**
    We will develop two critical quantitative and AI research studies to optimize capital efficiency and data-grounded chat analysis:
    *   **Short10 Momentum Floor Qualification Tuning (Finding Balance) (`ai_portfolio_game.py`):** Research and develop an additional qualification parameter (such as Long60 trend strength $\ge 5.0$, a high Money Flow rating, or stable PGR 'Bu/Bu+') to dynamically bypass the strict `s10 >= 2.5` floor, allowing the portfolio to purchase steady, slow-moving long-term winners (like FANG with `s10 = 0.7`) while still blocking rapid-loss traps (like PKX/ETHT).
    *   **Market Summarization Skill Development (`watchdog.py` & `server.py`):** Develop a custom, un-compromised Gemini CLI Agent Skill (and matching dashboard API) that headlessly ingests live intraday index ticks, parses daily newsletter text blocks, and generates a cohesive, data-grounded macro market summary (explaining exact indices catalysts and relative strength sector shifts) to completely eliminate generic RAG lists.
    *   **Model-Agnostic Token Optimizer (`prompt_optimizer.py`):** Research and build a dynamic token and prompt optimizer that dynamically prunes, compresses, or stashes verbose skill instructions and references based on the active LLM provider (Gemini, Claude, etc.) and available context-window limits. Employs lightweight truncation heuristics or semantic-similarity slicing to ensure extreme context token efficiency.
    *   **Unified Agent Skills Registry (`skills_registry.py`):** Design an extensible Skills Registry that automatically indexes, catalogs, and manages all active agent skills inside `.gemini/skills/` (and other directories). Provides a programmatic query interface allowing the Chat Agent and Daily Driver to selectively trigger and load *only the specific skills* relevant to the active user inquiry, completely eliminating massive prompt bloating.
    *   **Option Trading & Volatility Patterns (R&D #26):** 🚀 **COVERED-CALL INCOME ENGINE IMPLEMENTED, TESTED, AND DEPLOYED!** Shipped the first income strategy of the R&D #26 layer: a weekly covered-call writer (`aether/options.py` — Black-Scholes-Merton pricing, `select_covered_call` strike ladder, `execute_weekly_covered_call_pass`) that sells calls against risk-locked winners and books the premium to the ledger. A call covers whole 100-share contracts only; under 100 shares nothing is written (until 2026-10 the sim wrote calls on any share count, e.g. 6 COIN shares). Two backtest-gated refinements landed on top (Jul-18 optimizer discipline): **(1) per-symbol ATR-implied volatility** — `atr_implied_vol()` replaces the flat IV=0.30 with `clamp((ATR/price)·√252·K, floor, ceiling)` (K=0.67, floor 0.18, ceiling 0.64, calibrated in `scripts/backtesting/covered_call_iv_study.py`), the stored `sigma` reused at buy-to-close so writes and unwinds price against the same model; **(2) high-conviction flower exclusion** — winners whose `L60 ≥ CFG.system_covered_call_l60_ceiling` (default 6.0, env `AETHER_CC_L60_CEILING`) are left uncapped, gated by `scripts/backtesting/covered_call_winner_study.py` (GATE PASS: >50%-momentum cohort covered-vs-held edge −0.49%, t≤−1.96), honoring the Flower-Protection rule (Jul-11 session, `plans/roadmap.md`). Remaining R&D #26 scope (cash-secured puts, iron condors, IV rank/percentile, Bollinger+Keltner squeeze patterns, delta-hedging backtests) is still open/design.
    *   **Dynamic Momentum Rotation Engine (R&D #27):** 🚀 **FULLY IMPLEMENTED, TESTED, AND DEPLOYED!** Successfully built and shipped the regime-adaptive slot-swapping mechanism inside AGGRESSIVE mode. It automatically monitors slots, identifies elite breakouts (combined score >= 12.0), and swaps out the lowest-scoring, mature (profit-locked/breakeven) positions to maximize compounding velocity and capital efficiency. It does not run when the circuit breaker (or another buy freeze) has frozen buys for the run: the freed slot could not be used (PROD 2026-11-24 sold TDC that way; fixed in the 11-24 review PR).

---

## ⏰ 7. Automated Production Schedulers & Task Execution Timeline

To achieve complete off-market stability and prevent system timeouts, AETHER separates **Lightweight Session Refreshers** (always run first with Priority 1) from **Heavy, Slow Diagnostics** (CIM process sweeps, code compilation checks, and workbook refreshes). Heavy diagnostic tasks are strictly time-locked and run only during active market/preparation hours.

**The task list lives in one file: `scripts/utils/scheduled_tasks.json`.** Each task there has its
schedule, command (Python script and arguments, or AI-agent prompt), time limit, log file, run-as
mode, a short summary and a full description. Everything reads it:

*   `scripts/utils/register_agent_tasks.ps1` registers exactly those tasks under `\AETHER_Agents\`
    (`-DryRun` prints what it would register without touching Task Scheduler).
*   The watchdog audits them (`watchdog.TASKS`); any other AETHER/AnalyzeFinData task is reported
    as a stray. The watchdog never creates tasks.
*   The dashboard's **System** page lists every task with its live status, schedule, description
    and parameters (`/api/tasks`, built by `data_api.read_scheduled_tasks`).

To add or change a task, edit the manifest, then run the registrar in an elevated PowerShell.
Do not copy the schedule into this document or anywhere else.

## 🏁 8. Developer Modification Checklist

Use this checklist whenever you want to **add, remove, or modify** any system asset or parameter:

### A. When ADDING a New Symbol:
1.  [ ] Open the root **`state_of_the_day.xlsx`** (Master Source).
2.  [ ] Locate the next empty row in the **`Research`** sheet.
3.  [ ] Write the Symbol in Column D, the Industry in Column E, and set the PGR and Setup placeholders. Save the file.
4.  [ ] The next morning at 5:30 AM PST, the pipeline (`run_history.py`) will automatically fetch, backfill, and save the historical OHLCV data to `Data/Symbol_full/` natively.

### B. When MODIFYING a Factor Weight:
1.  [ ] Run `.\venv\Scripts\python.exe scripts\backtesting\backtest_ratings.py` to extract the empirically suggested weights.
2.  [ ] Open **`scoring.py`** or **`patterns.py`**.
3.  [ ] Modify the target weight coefficient (e.g., `candlestick_score * -0.15`).
4.  [ ] Execute the test suite `.\venv\Scripts\python.exe -m unittest discover tests` to verify no regressions were introduced.
5.  [ ] Commit your changes to git and push to `main`.

## 🧭 9. Runtime Behavior Rules (moved from AGENT.md, 2026-10-07)

How the trading system itself behaves. These were in `AGENT.md` §6–§7; they are read when
changing sizing, profile, market-hours, pricing or feedback-loop code.

### 📈 E*TRADE Platform Capabilities & Sizing Heuristics

#### Fractional Share Order Entry
E*TRADE supports fractional share order entry, allowing precise capital allocation without rounding down to the nearest whole share.
*   **Available Assets:** Most S&P 100® stocks, plus major ETFs: **DIA**, **SPY**, **QQQ**, and **IWM**.
*   **Precision:** Up to **three decimal places** (e.g., `1.458` shares).
*   **Expansion:** E*TRADE plans more fractional symbols and dollar-based fractional orders.
*   **Sizing Precision:** For these optionable symbols, bypass the whole-share rounding integer constraint and allow up to three decimal places for share quantities in position-sizing modules (`risk_utils.py`, `ai_portfolio_game.py`). This allows exact target allocations (e.g., exactly 10.0% or 15.0% allocation) without holding unnecessary cash drag from whole-share rounding.

#### State-Aware Persistent Profile Modes (MANUAL vs. ADAPTIVE)
To guarantee predictability across automated daily executions:
*   **One-Time Tactical Override:** Executing a manual run with an explicit `--profile <PROFILE>` CLI parameter sets the system state to `"profile_mode": "MANUAL"`. This overrides the autopilot for *that specific session only*.
*   **Automatic Autopilot Restoration:** Subsequent automated daily tasks (which run with no CLI parameters) will **automatically detect the manual override state, print an auto-reset warning, and restore the `"profile_mode": "ADAPTIVE"` autopilot**, safely falling back to the dynamic regime selector with zero manual intervention required.
*   **Manual Restoration:** To manually restore the autopilot immediately at any time, execute a run with `--profile ADAPTIVE`. This restores `"profile_mode": "ADAPTIVE"`, enabling the dynamic regime selectors for that session.

#### ⚙️ Adaptive Cash-Deployment Upgrade Gate (Capital Efficiency Rule)
To prevent the portfolio from holding excessive, non-productive cash buffer during high-conviction bottoming opportunities:
*   **The Trigger:** When on autopilot (`ADAPTIVE` mode) and the market regime evaluates to `DEFENSIVE`, the system automatically audits your local state:
    1.  **Cash Check:** Is your cash balance greater than **40.0%** of your total portfolio equity?
    2.  **Setup Check:** Do we detect **2 or more strong, safe, and verified bottom setups** (`Setup == 1`, combined momentum score `>= 9.5`, and 500-day Z-Score `< 2.5` to avoid bubble-chasing)?
*   **The Action:** If both conditions are met, the autopilot **automatically upgrades today's strategy profile from DEFENSIVE to BALANCED for this daily session**, opening up 2 additional slots to deploy idle cash safely.

#### 🕒 Two-Factor Dynamic Market Hours Check (Stale-Price Prevention)
To completely prevent executing orders on stale weekend or holiday prices:
*   **The Check:** Before proceeding to execute any trades, the system performs a **two-factor live validation**:
    1.  **Official Clock:** Pings E*TRADE's `/v1/market/clock.json` to verify `currentStatus == "REGULAR"`.
    2.  **Empirical SPY Ticker:** Pings a live quote for the `SPY` ETF and converts its `dateTimeUTC` to NY Time. If the last trade did NOT occur today, the market is treated as closed (Holiday/Weekend).
*   **Dynamic Fallback:** If the network or E*TRADE API is offline, the check seamlessly falls back to our local weekend and static NYSE holiday filters, ensuring the system remains indestructible and never blocks.

#### 🌐 Price Fetching & Fallback Hierarchy (Zero-Trust Data Rule)
To maximize data accuracy while eliminating API rate-limits, suspended sessions, and sequential network latency:
*   **The Rule:** If local workbook data (`state_of_the_day.xlsx`) is available and we are outside of active market hours (after-hours and weekends), **always** read prices directly from this local file first (near-instant 0.1-second lookup).
*   **Active Trading Hours:** During active market hours (weekdays 6:30 AM - 1:15 PM PST), bypass the static local workbook and execute the **regular live process**:
    1.  **Primary:** Query the live E*TRADE Production API for real-time streaming quotes.
    2.  **Agnostic Fallback:** If E*TRADE fails or is missing specific ticker quotes, immediately fallback to scrape Google Finance.

### 📊 Antifragile Feedback Analyzer & Failure DNA Loop

To maintain an adaptive, self-correcting quantitative trading desk, Project AETHER operates a closed-loop retrospective feedback system:
*   **Phase 1: Real-Time Buy DNA Freezing:** When the autopilot executes any BUY action (live or queued), it must capture and freeze the candidate's exact buy-state metrics (PGR rating, S10/L60 trend score, combined score, Z-score, and buy date) inside the position's record in `ai_portfolio_game.json`.
*   **Phase 2: Closed-Trade DNA Logging:** On position exits (sells), the system automatically calls `log_closed_trade_dna()` to calculate holding days, final realized P&L %, and append the completed trade details to `Data/trade_history_dna.json`.
*   **Phase 3: The Weekly Retrospective Analyzer:** Every Saturday, `retrospective_analyzer.py` must be run (manually or via task scheduler) to scan the raw trade ledger, separate successes from failures, automatically filter out market-panic days (e.g. SPY down > 2%), and run statistical clustering on true failures to isolate bad habits (e.g., buying weak, sub-5.0 combined scores).
*   **Phase 4: Dynamic Rejection Rules:** The retrospective analyzer writes these toxic patterns to `Data/failure_dna_rules.json` when run by hand, and outputs a rich, human-readable summary in `Data/retrospective_report.txt`. With `--report-only` (the weekly scheduled run) it writes `Data/failure_dna_rules_proposed.json` instead and the report lists the proposed-vs-live differences.
*   **Phase 5: The Autopilot Rejection Guard:** During the daily buy cycle (`_execute_buys` in `ai_portfolio_game.py`), the buy-loop must run `check_failure_rules()` on all prospective candidates, immediately rejecting any stock matching our dynamically generated toxic rules on autopilot!

---

AETHER is engineered for absolute clarity, precision, and long-term performance. Stick to these rules, trust the data, and let the machine execute! 🚀💼🛡️⚙️⚡🧬
