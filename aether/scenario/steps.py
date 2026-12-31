"""Stateful scenario stages for the scenario package (hexagonal, BUILD phase B5).

WHAT THIS IS
------------
The stateful seam of the ``ai_portfolio_game`` -> ``aether/scenario`` refactor
(design doc ``plans/scenario-refactor.md``, R&D #44, now superseded by R&D #78). The
earlier price-port, entity-view and helper modules were never used and were deleted
in R&D #78 step S2. This module began lifting the god-function's *stateful stages* out of
``run_daily_ai_management`` as plain functions that take the raw ``state`` dict,
mutate it in place, and return their result — the shape a ``RunContext`` step will
compose in B7.

Since the switch the game runs these stages through ``runners.run_daily_management``;
they are the only copy of this logic. The "extracted verbatim from" notes below
describe where each block came from.

FIRST STAGE: ``determine_profile``
----------------------------------
Extracted verbatim from the profile-determination block at the top of
``run_daily_ai_management`` (the four-branch Adaptive/Manual-override chain). Two
things it does, unchanged from the root:

* mutates ``state["profile"]`` and ``state["profile_mode"]`` in place, and
* returns the resolved ``profile`` string.

The one intentional cleanup is a **dedup**: the root had the "Adaptive
Cash-Deployment Upgrade Gate" copied byte-for-byte in two of the four branches
(the MANUAL-override auto-reset branch and the plain-autopilot ``else`` branch).
Here it lives once, in :func:`_apply_cash_deployment_gate`, called from both — the
same computation, so the behaviour is identical while the single source of truth
removes the copy-paste drift risk.

THE ``_pkg()`` SEAM (load-bearing)
----------------------------------
Like ``prices.py`` / ``helpers.py`` / ``etrade/store.py``, this resolves its
``ai_portfolio_game`` collaborators (``get_market_regime``,
``_has_strong_setups_today``, the ``_log`` sink) off the live module object **at
call time** via :func:`_pkg`, never a module-level ``from ai_portfolio_game
import ...``. That keeps the pinned ``mock.patch.object(game, ...)`` seams
intercepting after the REPLACE phase routes the root's block through this
function, and avoids a top-level import cycle once the root becomes a facade.
"""
from __future__ import annotations

from aether import data_completeness, preflight_status, rule_shadow


def _pkg():
    """Return the ``ai_portfolio_game`` module, resolved lazily at call time.

    Imported inside the function (never at module import) so collaborators are
    looked up on the live module object each call — a ``mock.patch.object(game,
    ...)`` then keeps intercepting after callers move into this package, and there
    is no circular-import hazard with the root script. Mirrors
    ``aether/etrade/store.py::_pkg()``.
    """
    import ai_portfolio_game as _p
    return _p


def _apply_cash_deployment_gate(state, profile):
    """The Adaptive Cash-Deployment Upgrade Gate (autopilot only).

    Verbatim from ``run_daily_ai_management`` — where it was duplicated in both
    the MANUAL-override auto-reset branch and the plain-autopilot ``else`` branch;
    hoisted here so the two branches share one definition. When cash is plentiful
    (> 40% of equity) and strong bottom setups exist, a ``DEFENSIVE`` regime is
    upgraded to ``BALANCED`` so idle cash can be deployed safely. Returns the
    (possibly upgraded) ``profile``; no state mutation.
    """
    game = _pkg()
    equity = state.get("equity", 0)
    cash_ratio = state.get("balance", 0) / equity if equity > 1.0 else 0
    if profile == "DEFENSIVE" and cash_ratio > 0.40 and game._has_strong_setups_today(min_score=9.5):
        game._log.console(f"  [AETHER] Cash is plentiful ({cash_ratio*100:.1f}%) and strong bottom setups are detected.")
        game._log.info("  -> Adaptively upgrading today's strategy profile from DEFENSIVE to BALANCED to deploy cash safely!")
        profile = "BALANCED"
    return profile


def determine_profile(state, manual_profile=None):
    """Resolve today's strategy profile (Adaptive vs. Manual Override).

    Extracted from the top of ``run_daily_ai_management``. Mutates
    ``state["profile"]`` and ``state["profile_mode"]`` in place and returns the
    resolved ``profile`` string. Behaviour is identical to the root block; the
    duplicated cash-deployment gate is the single :func:`_apply_cash_deployment_gate`.
    """
    game = _pkg()

    if manual_profile and manual_profile.upper() == "ADAPTIVE":
        profile = game.get_market_regime()
        state["profile"] = profile
        state["profile_mode"] = "ADAPTIVE"
        game._log.info(f"🤖 AI ACTIVE STRATEGY: {profile} (Adaptive pilot restored)")
    elif manual_profile:
        profile = manual_profile
        state["profile"] = profile
        state["profile_mode"] = "MANUAL"
        game._log.info(f"🤖 AI ACTIVE STRATEGY: {profile} (Manual Override - Locked)")
    elif state.get("profile_mode") == "MANUAL":
        # Auto-Reset Manual Override: A manual override is a one-time tactical choice.
        # On the next automated run (no CLI profile passed), we automatically reset back to ADAPTIVE autopilot.
        game._log.console("  [AETHER] Manual override expired. Automatically resetting back to Adaptive autopilot...")
        state["profile_mode"] = "ADAPTIVE"
        profile = game.get_market_regime()
        profile = _apply_cash_deployment_gate(state, profile)
        state["profile"] = profile
        game._log.info(f"🤖 AI ACTIVE STRATEGY: {profile} (Adaptive)")
    else:
        profile = game.get_market_regime()
        state["profile_mode"] = "ADAPTIVE"
        profile = _apply_cash_deployment_gate(state, profile)
        state["profile"] = profile
        game._log.info(f"🤖 AI ACTIVE STRATEGY: {profile} (Adaptive)")

    return profile


def assemble_symbol_universe(state, ws):
    """Build the day's symbol universe and pre-heal stale caches (B6).

    Extracted verbatim from the block in ``run_daily_ai_management`` that runs
    between the profile decision and the live price fetch. It does four things,
    all unchanged from the root:

    1. **Positions list** — ``symbols_to_check`` = the held-position keys.
    2. **Pre-flight OHLCV heal** — batch-heal any position whose cache is stale
       (via ``_cache_stale`` / ``_heal_symbol_cache``) *before* the decision loop,
       so ``_sma50`` never blocks on a live network call mid-iteration. The
       per-process ``_HEAL_ATTEMPTED`` guard lives on the root module and is
       preserved automatically: ``_heal_symbol_cache`` is resolved off the live
       module via :func:`_pkg`, so it mutates the same global set.
    3. **Legacy-position scarcity heal** — scans the Research sheet and stamps
       ``is_scarcity`` onto any held position that predates the scarcity core
       (mutates ``state["positions"][sym]`` in place).
    4. **Universe assembly** — the deduped ``all_syms`` set the price source is
       asked to quote: held + active-setup + queued + SPY (SPY is always included
       for the circuit breaker).

    Returns the four assembled lists as a dict
    ``{symbols_to_check, research_symbols, queued_syms, all_syms}`` so the caller
    (and, later, the B7 ``RunContext``) can thread them into the price gate and
    the decision loop. The live price fetch and the empty-prices gate stay with
    the caller — this stage only decides *which* symbols to price.
    """
    game = _pkg()

    symbols_to_check = list(state["positions"].keys())

    # Pre-flight: batch-heal stale OHLCV caches before the decision loop so
    # _sma50 never blocks on a live network call mid-iteration.
    stale_syms = [s for s in symbols_to_check if game._cache_stale(s, max_stale_days=game._MAX_STALE_DAYS)]
    if stale_syms:
        game._log.info(f"[Pre-flight] Healing {len(stale_syms)} stale OHLCV cache(s) before evaluation: {stale_syms}")
        for _s in stale_syms:
            game._heal_symbol_cache(_s)

    # Dynamically heal/classify legacy positions
    for row in ws.iter_rows(min_row=2, values_only=True):
        sym = row[3]
        if sym in state["positions"] and "is_scarcity" not in state["positions"][sym]:
            industry_str = row[4] or ""
            is_scarcity = game.instruments.is_scarcity_asset(sym, industry_str)
            state["positions"][sym]["is_scarcity"] = is_scarcity
            game._log.info(f"  [AETHER State Healer] Classified existing position {sym} as scarcity={is_scarcity}")

    research_symbols = game._active_setup_symbols(ws)

    queued = state.get("queued_orders", [])
    queued_syms = [q["symbol"] for q in queued]

    # Ensure we always fetch the live price of SPY for our Circuit Breaker
    all_syms = list(set(symbols_to_check + research_symbols + queued_syms + ["SPY"]))

    return {
        "symbols_to_check": symbols_to_check,
        "research_symbols": research_symbols,
        "queued_syms": queued_syms,
        "all_syms": all_syms,
    }


def price_and_settle(state, all_syms, symbols_to_check, today):
    """Fetch live prices, gate on data availability, and settle the book (B6).

    Extracted verbatim from the block in ``run_daily_ai_management`` that runs
    between the symbol-universe assembly (:func:`assemble_symbol_universe`) and
    the queued-order / decision loops. It establishes the day's single source of
    price truth and settles the portfolio against it — five steps, all unchanged
    from the root:

    1. **Live price fetch** — ``get_live_prices(all_syms)`` (E*TRADE primary,
       Google Finance fallback, via the B1 price source).
    2. **Price Source Gate** — if *no* prices came back at all, raise
       ``RuntimeError`` rather than proceed on stale workbook prices: with no live
       source of truth the run must crash, not trade blind.
    3. **Circuit breaker** — ``circuit_breaker.enforce_circuit_breaker`` (the
       systemic-crash guard; may de-risk into cash — mutates ``state`` in place).
    4. **Options settlement** — ``options.resolve_expiring_options`` settles any
       weekly covered call expiring today (R&D #26; mutates ``state`` in place).
    5. **Equity mark** — Zero-Trust: *surface* held positions with no live quote
       via ``_log.console`` but do NOT abort over them (aborting would skip
       stop-loss enforcement on every other position, violating the Rule of Loss
       Minimization); then mark ``state["equity"]`` to live prices, unpriced
       names falling back to cost inside ``_live_equity``.

    Returns the ``prices`` dict for the caller (and, later, the B7
    ``RunContext``) to thread into the queued-order execution and the decision
    loops. Every collaborator (``get_live_prices``, ``circuit_breaker``,
    ``options``, ``_live_equity``, the ``_log`` sink) is resolved off the live
    root module at call time via :func:`_pkg`, so ``mock.patch.object(game, ...)``
    still intercepts and the circuit-breaker / options mutations land on the same
    ``state`` object the caller holds.
    """
    game = _pkg()

    prices = game.get_live_prices(all_syms)

    # --- Price Source Gate ---
    # Primary source: E*TRADE live API. Automatic fallback: Google Finance scraper.
    # If both fail (prices is empty), crash — no stale workbook prices allowed.
    if not prices:
        raise RuntimeError("Critical Data Failure: Both E*TRADE and Google Finance fallback returned no prices. No live source of truth available!")

    # --- Systemic Crash Circuit Breaker Guard ---
    game.circuit_breaker.enforce_circuit_breaker(state, prices, ledger=game.ledger_service(log=game._log))

    # --- Options Settlement Pass (R&D #26) ---
    # Settle any active weekly Covered Calls expiring today!
    game.options.resolve_expiring_options(state, today, prices)

    # Zero-Trust: surface held positions with no live quote, but do NOT abort the
    # run over them — aborting would skip stop-loss enforcement on every *other*
    # position too, violating the Rule of Loss Minimization. Unpriced names fall
    # back to cost for the equity figure (via _live_equity) and are held (their
    # cost-based price won't trip a stop) until a quote returns.
    missing_prices = [sym for sym in symbols_to_check if sym not in prices or not prices[sym] or prices[sym] <= 0]
    if missing_prices:
        game._log.console(f"  [AETHER] PORTFOLIO ERROR: No live quote found for held positions {missing_prices}! Using cost basis for their equity share and skipping their stop check this run.")

    state["equity"] = round(game._live_equity(state["balance"], state["positions"], prices), 0)

    return prices


def apply_preflight_gate(state, queued, today, force):
    """No buys after a failed morning pre-flight, unless the run was started by hand with --force.

    Reads today's verdict (:mod:`aether.preflight_status`). On a FAIL it sets the buy freeze that
    :func:`deploy_capital` honours (new buys, after-hours queueing, scale-ins) and drops queued BUY
    orders; queued SELLs, stops and exits still run. An active breaker reason is kept. Runs after
    :func:`price_and_settle`, whose breaker sets or clears the same key. Returns the queue to execute.

    PROD 2026-11-09: the pipeline aborted on an expired Chaikin session and the 07:00 run still bought
    ATI and added to COMP and AU (owner decision, PROD review 11-09).
    """
    game = _pkg()
    if not preflight_status.failed_on(today):
        return queued
    if force:
        # Allowed (owner decision), but never silent: PROD 11-11's manual run bought after a FAIL
        # and left no trace of the bypass (PROD review 11-12).
        game._log.warning("⚠️ [Pre-flight Gate] bypassed by --force: today's morning pre-flight FAILED; "
                          "this manual run may buy.")
        return queued
    failed = preflight_status.failures_on(today)
    reason = ("Today's morning pre-flight FAILED" + (f" ({'; '.join(failed)})" if failed else " (see morning_pipeline.log)")
              + "; rerun by hand with --run --force")
    state.setdefault(game.circuit_breaker.FREEZE_KEY, reason)
    dropped = [q["symbol"] for q in queued if q.get("type") == "BUY"]
    game._log.warning(f"🛑 [Pre-flight Gate] [SKIPPED] new buys and scale-ins this run: {reason}."
                      + (f" Dropped queued BUYs: {', '.join(dropped)}." if dropped else ""))
    return [q for q in queued if q.get("type") != "BUY"]


def data_health_reasons(report, remembered) -> tuple:
    """Why today's inputs are not fit to buy on, and the fields to remember. Pure: returns
    ``(reasons, fields)``; an empty ``reasons`` means fine.

    ``report`` is :func:`aether.data_completeness.check` for the latest snapshot day; ``remembered`` is
    the memory so far (``data_completeness.remembered_fields()``). A field that went empty (only fields
    the game reads, ``data_completeness.GAME_INPUT_FIELDS``) stays in the memory and keeps the freeze on
    until its fill rate is back to ``data_completeness.USUAL_FILL`` or the owner releases it
    (``--accept-fields``): the check itself compares with the last 10 sessions, so after about a week an
    outage becomes the new normal and its alarm stops (2026-09-01..09-09 alarmed, 09-10 onward silent
    while the fields stayed empty until 11-05).
    """
    rates = report.get("fill_rates") or {}
    dropped = report.get("dropped_fields") or []
    kept = [f for f in remembered if rates.get(f, 0.0) < data_completeness.USUAL_FILL]
    fields = sorted(set(kept) | set(dropped))
    reasons = list(report.get("gate") or [])
    still = [f for f in kept if f not in dropped]
    if still:
        reasons.append(f"{len(still)} game-input fields still empty since their outage: {', '.join(still[:6])}"
                       + (" ..." if len(still) > 6 else ""))
    return reasons, fields


def apply_data_health_gate(state, queued, force):
    """No buys on broken inputs: freeze new buys and scale-ins when the data-completeness check of the
    latest snapshot day fails (fields gone empty, snapshot count drop, bad values, missing price
    bars), until the inputs recover. Exits, stops and queued SELLs still run. --force bypasses with a
    warning, like the pre-flight gate.

    PROD 2026-08-31..09-15: the Chaikin API switch left 44 fields empty and the game kept buying; the
    11 buys of that window trailed SPY by 4.75 pp on average over the next 10 sessions (1 of 11 beat it).
    A failure of the check itself also freezes buys (doubt in the data means wait).
    """
    game = _pkg()
    try:
        # The memory is data_completeness's file, not the portfolio state. A state saved by the first
        # #288 build may still carry it: move it over once (save_game then drops the key).
        legacy = state.get(data_completeness.LEGACY_STATE_KEY) or []
        stored = data_completeness.remembered_fields()
        reasons, fields = data_health_reasons(data_completeness.check(), sorted(set(stored) | set(legacy)))
        if fields != stored:
            data_completeness.save_remembered_fields(fields)
        state.pop(data_completeness.LEGACY_STATE_KEY, None)   # only once the file holds it
    except Exception as e:                      # the check could not run: we do not know the data is sound
        reasons = [f"data-completeness check failed: {type(e).__name__}: {e}"]
    if not reasons:
        return queued
    if force:
        game._log.warning("⚠️ [Data-Health Gate] bypassed by --force: " + "; ".join(reasons))
        return queued
    reason = "Data-health freeze: " + "; ".join(reasons)
    state.setdefault(game.circuit_breaker.FREEZE_KEY, reason)
    dropped = [q["symbol"] for q in queued if q.get("type") == "BUY"]
    game._log.warning(f"🛑 [Data-Health Gate] [SKIPPED] new buys and scale-ins this run: {reason}."
                      + (f" Dropped queued BUYs: {', '.join(dropped)}." if dropped else ""))
    return [q for q in queued if q.get("type") != "BUY"]


def execute_queued_orders(state, queued, prices, rules, ws, today, now_time, new_transactions):
    """Execute queued strategic-override orders, then clear the queue (B6).

    Extracted verbatim from the ``# 0. Execute QUEUED ORDERS`` block in
    ``run_daily_ai_management`` — the first stage after the price gate / book
    settlement (:func:`price_and_settle`) and before the SELL decision loop. A
    queued order is a strategic override placed on a prior run (or by the
    operator) that fills at today's live price. Everything is unchanged from the
    root:

    * **Queued SELL** — unwinds any option liability first
      (``options.unwind_option_liability_if_held``), pops the position, credits
      the proceeds, appends the transaction to both ``state["history"]`` and
      ``new_transactions``, and logs the closed-trade DNA. A strategic/stop exit
      is intentionally NOT freshness-gated — it must always be allowed to run.
    * **Queued BUY** — re-applies the execution-time **Zero-Trust freshness
      gate**: a buy queued overnight may now sit on a stale OHLCV cache, and the
      ATR stop below is derived from that cache, so heal once and *skip* (drop)
      the order rather than fill on untrustworthy data. Then it sizes against the
      profile's slot / allocation limits (``calculate_share_qty``), sets a
      volatility ATR stop (8% fallback), resolves the buy DNA off the Research
      sheet (``r_row[3]``=symbol, ``[6]``=pgr, ``[4]``=industry, ``[24]``=s10,
      ``[25]``=l60), opens the position, and records the transaction.
    * A price of ``<= 0`` skips that order; a SELL for a symbol not held and a
      BUY for a symbol already held are both no-ops (the ``in`` / ``not in``
      guards).

    Finally ``state["queued_orders"]`` is reset to ``[]`` — but only when there
    *were* orders (an empty queue returns early, leaving the key untouched,
    exactly as the root's ``if queued:`` skip did). ``queued`` is passed in (the
    list captured before the price fetch) so the caller — and, later, the B7
    ``RunContext`` — owns the source; ``new_transactions`` is appended in place.
    Every collaborator (``_log``, ``options``, ``log_closed_trade_dna``,
    ``_cache_stale`` / ``_heal_symbol_cache`` / ``_MAX_STALE_DAYS``,
    ``calculate_share_qty``, ``risk_utils.calculate_atr``) is resolved off the
    live root module at call time via :func:`_pkg`, so ``mock.patch.object(game,
    ...)`` still intercepts and the mutations land on the caller's ``state``.

    The one non-behavioural change from the root text is cosmetic: the root's
    ``if price <= 0: continue`` one-liner is split across two lines to satisfy the
    package's lint gate (the root file predates it). Behaviour is identical.
    """
    game = _pkg()

    # 0. Execute QUEUED ORDERS (Strategic Overrides with Volatility Sizing)
    if not queued:
        return

    game._log.info("🤖 AI EXECUTING QUEUED STRATEGIC ORDERS...")
    for order in queued:
        sym = order["symbol"]
        price = prices.get(sym, 0)
        if price <= 0:
            continue

        if order["type"] == "SELL" and sym in state["positions"]:
            pos = state["positions"][sym]
            game.options.unwind_option_liability_if_held(sym, pos, state, price, today)
            state["positions"].pop(sym)
            proceeds = pos["qty"] * price
            state["balance"] += proceeds
            tx = {
                "date": today, "time": now_time, "type": "SELL",
                "symbol": sym, "price": price, "qty": pos["qty"],
                "pnl": round((price - pos["cost"]) * pos["qty"], 2),
                "details": f"Queued Sell: {order['reason']}",
                "stop_loss": pos.get("stop_loss"),
            }
            state["history"].append(tx)
            new_transactions.append(tx)
            game._log.info(f"🤖 AI QUEUED SELL EXECUTED: {sym} at ${price} (PnL: ${tx['pnl']})")
            game.log_closed_trade_dna(sym, pos, price, today)

        elif order["type"] == "BUY" and sym not in state["positions"]:
            # Zero-Trust Freshness Gate (execution-time): a queued BUY may have sat overnight,
            # so the screen-time gate that cleared it can be stale by now. The ATR stop below is
            # derived from this cache, so re-verify freshness before filling. Heal once, then
            # SKIP (drop) the order rather than execute on untrustworthy data — the screener
            # re-surfaces the name next run if it still qualifies. (Queued SELLs are intentionally
            # NOT gated: a strategic/stop exit must always be allowed to run.)
            if game._cache_stale(sym, max_stale_days=game._MAX_STALE_DAYS):
                game._heal_symbol_cache(sym)
                if game._cache_stale(sym, max_stale_days=game._MAX_STALE_DAYS):
                    game._log.warning(f"🛑 QUEUED BUY SKIPPED (Zero-Trust Freshness): {sym} - OHLCV cache stale/missing at execution; refusing to derive an ATR stop from untrustworthy data.")
                    continue
            max_positions = rules["max_positions"]
            available_slots = max_positions - len(state["positions"])
            if state["balance"] > 500 and available_slots > 0:
                max_allocation = state["equity"] * rules["max_allocation_pct"]
                cash_to_use = min(state["balance"] / available_slots, max_allocation)

                qty = game.calculate_share_qty(sym, cash_to_use, price)
                if qty > 0:
                    cost = qty * price
                    state["balance"] -= cost

                    # Volatility-Based Stop Loss customized by profile
                    atr = game.risk_utils.calculate_atr(sym)
                    if atr and atr > 0:
                        stop_loss = round(price - (rules["atr_multiplier"] * atr), 2)
                        stop_desc = f"ATR-based Stop: ${stop_loss} ({rules['atr_multiplier']} * ATR)"
                    else:
                        stop_loss = round(price * 0.92, 2)
                        stop_desc = f"8% Fallback Stop: ${stop_loss}"

                    # Resolve buy DNA for queued buys
                    q_pgr = "Neutral"
                    q_s10 = 0.0
                    q_l60 = 0.0
                    q_score = 0.0
                    q_industry = "Unknown"
                    q_setup = None
                    for r_row in ws.iter_rows(min_row=2, values_only=True):
                        if r_row[3] == sym:
                            q_pgr = r_row[6] or "Neutral"
                            q_industry = r_row[4] or "Unknown"
                            q_setup = str(r_row[20] or '') in ('1', 'OK') if len(r_row) > 20 else None
                            try:
                                q_s10 = float(r_row[24] or 0.0)
                                q_l60 = float(r_row[25] or 0.0)
                                q_score = round(q_s10 + q_l60, 1)
                            except (ValueError, TypeError):
                                pass
                            break

                    state["positions"][sym] = {
                        "qty": qty,
                        "cost": price,
                        "stop_loss": stop_loss,
                        "buy_dna": {
                            "buy_date": today,
                            "pgr": q_pgr,
                            "s10": q_s10,
                            "l60": q_l60,
                            "score": q_score,
                            "z_score": 0.0,
                            "industry": q_industry,
                            "setup": q_setup,
                        }
                    }
                    tx = {
                        "date": today, "time": now_time, "type": "BUY",
                        "symbol": sym, "price": price, "qty": qty,
                        "details": f"Queued Buy: {order['reason']} ({stop_desc})"
                    }
                    state["history"].append(tx)
                    new_transactions.append(tx)
                    game._log.info(f"🤖 AI QUEUED BUY EXECUTED: {qty} shares of {sym} at ${price} ({stop_desc})")

    state["queued_orders"] = []


def _stop_check_line(sym, price, quoted, applied, stored, gap_frozen, action):
    """One log line per held position at the exit check: the price, where it came from, the stop the
    decision APPLIED and the action. PROD 11-19: SA crossed its stop minutes after the 07:00 check, and
    nothing in the logs showed which price that check used. With the gap guard on, the stored stop is
    not passed to the decision, which falls back to its hard floor; the line says so (review of #311)."""
    src = "live quote" if quoted else "no quote, cost used"
    stop_txt = f"${applied:.2f}" if applied else "none"
    frozen = (f" (gap guard: stored stop ${stored:.2f} not applied)" if gap_frozen and stored
              else " (gap guard)" if gap_frozen else "")
    px = f"${price:.2f}" if price else "none"
    return f"[Stop check] {sym}: price {px} ({src}), stop {stop_txt}{frozen} -> {action}"


def decide_exits(state, prices, rules, ws, today, now_time, new_transactions):
    """Run the per-position SELL decision loop; return the symbols to liquidate (B6).

    Extracted verbatim from the ``# SELL logic — unified deterministic exit
    policy`` block in ``run_daily_ai_management`` — the stage after
    :func:`execute_queued_orders` and before the live SELL execution loop. For
    every held position (iterated over a snapshot of the keys), unchanged from the
    root:

    * **Research-sheet read** — ``row[24]``=s10, ``row[25]``=l60 and the
      **SELL-side** prev-close ``row[8]`` (falling back to cost). ``row[8]`` is
      deliberately kept distinct from the BUY-side ``row[10]`` (design constraint
      2) — do not unify.
    * **Profit-Lock ratchet** (only with a positive ATR) — tracks
      ``pos["highest_close_since_acq"]``; once in profit by > 1.0x ATR trails the
      stop up to ``peak - multiplier*ATR`` (1.5x for scarcity, else the profile's
      ``atr_multiplier``, default 2.5), never lowering it; past 1.5x ATR the stop
      is lifted to the cost basis (breakeven lock).
    * **Bank-As-You-Go scale-out** (Defensive Overlay Rule B, market hours only)
      — ``risk_utils.scale_out_plan`` sizes a partial sale off the original lot,
      always keeping >= 1 share, advancing ``pos["banked_pct"]``; the partial SELL
      is recorded in ``state["history"]`` and ``new_transactions`` here. A
      high-conviction flower (``l60 >= CFG.system_covered_call_l60_ceiling``) is
      held and the hold is logged.
    * **Gap-Down Guard** — ``circuit_breaker.is_single_stock_gap_frozen`` freezes
      the stop (passes ``stop_loss=None``) so an opening whipsaw can't trip it.
    * **Exit decision** — ``decision_eval.build_entry`` is the single source of the
      action (``_sma50`` is read only when ``sell_rules.soft_exit`` fires).
    * **AI second-opinion override** (R&D #14, ``sell_rules.ai_exit_override``) — a
      momentum ``SELL`` of a position safely in profit (more than
      ``FLOWER_PROFIT_ATR`` x ATR above cost) is downgraded to ``HOLD`` / ``WATCH``
      when a real-time shadow verdict, a stored position verdict key
      (``shadow_verdict`` / ``ai_verdict`` / ``verdict``), or the stored
      ``verdicts`` dict says ``HOLD`` / ``FLAG-FOR-REVIEW``, checked in that order.
      A stop exit, a loser or a marginal gain always sells; an ignored verdict is
      logged with the reason.
    * **Routing** — a surviving ``SELL`` is queued in ``state["queued_orders"]``
      (deduped) when outside market hours, else collected for liquidation; a
      ``REVIEW`` is logged as winner-protected. All entries are then written via
      ``decision_eval.log_decisions`` (skipped when there were no positions).

    Returns ``symbols_to_sell`` — an insertion-ordered ``{symbol: exit_reason}``
    dict (the ``rules_reason``, or ``"Technical exit"`` when empty) that the
    caller's execution loop liquidates and records on each SELL tx (#136); the
    same ``exit_reason`` feeds the after-hours queue entry. This function sells
    nothing outright except the partial
    scale-out. ``is_market_hours`` is still called late and per position, as in
    the root; since S5 (#309) its live E*TRADE clock answer is asked once per run
    (``market_data.run_scope``) and only the time window is checked each call.
    Every collaborator (``_log``,
    ``risk_utils``, ``is_market_hours``, ``CFG``, ``circuit_breaker``, ``_sma50``,
    ``sell_rules``, ``decision_eval``) is resolved off the live root module at
    call time via :func:`_pkg`, so ``mock.patch.object(game, ...)`` still
    intercepts and every mutation lands on the caller's ``state``.
    """
    game = _pkg()

    # SELL logic — unified deterministic exit policy (sell_rules.exit_decision):
    # hard ATR stop > soft momentum signal (winner-protected) > hold.
    symbols_to_sell = {}  # sym -> exit reason, recorded on the SELL tx
    decision_entries = []
    for sym in list(state["positions"].keys()):
        pos = state["positions"][sym]
        s10 = l60 = 0
        prev_close = pos.get("cost", 0.0)
        for row in ws.iter_rows(min_row=2, values_only=True):
            if row[3] == sym:
                s10 = row[24] or 0
                l60 = row[25] or 0
                try:
                    prev_close = float(row[8] or pos.get("cost", 0.0))
                except Exception:
                    prev_close = pos.get("cost", 0.0)
                break
        price = prices.get(sym, pos.get("cost"))

        # ── AETHER Profit-Lock Trailing Stop-Loss Ratchet (Priority 1) ──
        atr = game.risk_utils.calculate_atr(sym)
        if atr and atr > 0:
            # 1. Peak Price Tracking: track highest close since acquisition
            highest_close = pos.get("highest_close_since_acq", 0.0)
            highest_close = max(highest_close, pos.get("cost", 0.0), price)
            pos["highest_close_since_acq"] = highest_close

            # Determine trailing multiplier (1.5x for Scarcity, profile rules-based for Standard)
            is_scarcity = pos.get("is_scarcity", False)
            multiplier = 1.5 if is_scarcity else rules.get("atr_multiplier", 2.5)

            # 2. Peter Lynch Flower Protection: Only ratchet stop upward once safely in profit (> FLOWER_PROFIT_ATR x ATR)
            if game.sell_rules.safely_in_profit(price, pos.get("cost", 0.0), atr):
                recalculated_stop = round(highest_close - (multiplier * atr), 2)
                old_stop = pos.get("stop_loss", 0.0)
                if recalculated_stop > old_stop:
                    pos["stop_loss"] = recalculated_stop
                    game._log.info(f"[Profit-Lock] {sym} stop ratcheted: ${old_stop:.2f} -> ${recalculated_stop:.2f} (peak close ${highest_close:.2f})")
                    game._log.info(f"🛡️ [Profit-Lock] {sym} stop ratcheted upwards: ${old_stop:.2f} ➡️ ${recalculated_stop:.2f}")

            # 3. Breakeven Trigger: If price has rallied > 1.5x ATR, lock in exact purchase Cost Basis (Breakeven)
            if (price - pos.get("cost", 0.0)) > (1.5 * atr):
                old_stop = pos.get("stop_loss", 0.0)
                cost_basis = pos.get("cost", 0.0)
                if cost_basis > old_stop:
                    pos["stop_loss"] = cost_basis
                    game._log.info(f"[Breakeven Lock] {sym} stop raised to cost basis: ${old_stop:.2f} -> ${cost_basis:.2f}")
                    game._log.info(f"🛡️ [Breakeven Lock] {sym} stop bumped to Cost Basis: ${old_stop:.2f} ➡️ ${cost_basis:.2f}")
        # ── Bank-As-You-Go scale-out (Defensive Overlay — Rule B) ──
        # Take PARTIAL profit as a winner runs through ATR tiers — distinct from
        # the full, pop-based liquidation loop below. This only ever removes risk
        # (never scales a loser, never adds exposure), reduces pos["qty"] rather
        # than popping the position, and persists pos["banked_pct"] (the cumulative
        # fraction sold) so each tier fires exactly once. Executes only in market
        # hours; if a tier is crossed after-hours it fires on the next live cycle.
        if atr and atr > 0 and price and price > 0 and pos.get("qty", 0) > 1 and game.is_market_hours():
            banked_pct = float(pos.get("banked_pct", 0.0) or 0.0)
            # Pass the conviction bar into the pure planner: a high-conviction
            # flower (L60 >= the covered-call ceiling) is never trimmed, mirroring
            # the covered-call flower exclusion so the two winner-side mechanics
            # share ONE conviction bar (plans/roadmap.md, Jul-25 dont-sell-winners). The planner
            # returns frac 0.0 + a "held: high-conviction flower" reason when it
            # suppresses a would-be bank; surface that so the hold is visible.
            so_frac, so_reason = game.risk_utils.scale_out_plan(
                price, pos.get("cost", 0.0), atr, banked_pct,
                l60=l60, l60_ceiling=game.CFG.system_covered_call_l60_ceiling)
            if so_frac <= 0 and so_reason.startswith("held: high-conviction"):
                game._log.info(f"🌺 [Scale-Out] {sym}: {so_reason}")
            if so_frac > 0 and banked_pct < 1.0:
                # banked_pct is a fraction of the ORIGINAL lot; recover the original
                # size (works for legacy positions with no banked_pct) to size the sale.
                original_qty = pos["qty"] / (1.0 - banked_pct)
                sell_qty = int(round(so_frac * original_qty))
                # Keep at least one share so the trailing-stop exit path owns the
                # final close (log_closed_trade_dna / option unwind live there).
                sell_qty = max(0, min(sell_qty, pos["qty"] - 1))
                if sell_qty >= 1:
                    proceeds = sell_qty * price
                    state["balance"] += proceeds
                    pos["qty"] -= sell_qty
                    pos["banked_pct"] = round(banked_pct + so_frac, 6)
                    tx = {"date": today, "time": now_time, "type": "SELL",
                          "symbol": sym, "price": price, "qty": sell_qty,
                          "pnl": round((price - pos.get("cost", 0.0)) * sell_qty, 2),
                          "details": f"Scale-out (Bank-As-You-Go): {so_reason}"}
                    state["history"].append(tx)
                    new_transactions.append(tx)
                    game._log.info(f"🏦 [Scale-Out] {sym}: banked {sell_qty} sh at "
                              f"${price:.2f} — {so_reason}; {pos['qty']} sh left trailing")
        # ────────────────────────────────────────────────────────────────

        # Check Idiosyncratic Single-Stock Gap-Down Guard (Whipsaw protection)
        is_gap_frozen = False
        if game.circuit_breaker.is_single_stock_gap_frozen(sym, price, prev_close):
            is_gap_frozen = True
            gap_pct = round(((price - prev_close) / prev_close) * 100, 2) if prev_close > 0 else 0.0
            game._log.info(f"❄️ [Gap Guard] {sym} gapped down {gap_pct}% overnight. Holding stop wide to prevent opening whipsaw.")

        # Only pay the OHLCV read when the soft signal actually fires (winner-
        # protection is the only consumer of sma50); HOLD positions skip the I/O.
        sma50 = game._sma50(sym) if game.sell_rules.soft_exit(s10, l60) else None
        # build_entry is the single source of the decision: it runs the exit
        # policy once, logs it, and (run_shadow=None) shadow-runs AI only for
        # non-HOLD candidates. The action it returns drives the actual sell.
        entry = game.decision_eval.build_entry(
            symbol=sym, price=price, cost=pos.get("cost"),
            stop_loss=None if is_gap_frozen else pos.get("stop_loss"),
            s10=s10, l60=l60, sma50=sma50,
            date=today, run_shadow=None, time=now_time)

        # AI Second-Opinion Exit Override Gate (R&D Item 14), one rule in sell_rules.ai_exit_override:
        # an AI HOLD / FLAG-FOR-REVIEW downgrades a momentum SELL of a position safely in profit;
        # a stop breach, a loser or a marginal gain always sells.
        old_action = entry["rules_action"]
        entry["rules_action"], override_reason, ignored_reason = game.sell_rules.ai_exit_override(
            old_action, entry["rules_reason"], price=price, cost=pos.get("cost"), atr=atr,
            live_verdicts=entry.get("verdicts"), holding=pos)
        if override_reason:
            entry["rules_reason"] = f"AI Override: {override_reason} (was {entry['rules_reason']})"
            game._log.info(
                f"🛡️ [AI EXIT OVERRIDE] {sym} sell overridden! "
                f"Decision downgraded from {old_action} to {entry['rules_action']}. Reason: {override_reason}"
            )
        elif ignored_reason:
            game._log.info(f"🛑 [AI Override] {sym}: AI verdict not applied ({ignored_reason}).")

        decision_entries.append(entry)
        game._log.info(_stop_check_line(sym, price, sym in prices, entry.get("stop"), pos.get("stop_loss"),
                                        is_gap_frozen, entry["rules_action"]))
        if entry["rules_action"] == "SELL":
            exit_reason = entry["rules_reason"] or "Technical exit"
            if not game.is_market_hours():
                # Queue the sell instead of executing immediately
                if not any(q["symbol"] == sym and q["type"] == "SELL" for q in state.get("queued_orders", [])):
                    state.setdefault("queued_orders", []).append({
                        "type": "SELL", "symbol": sym, "reason": f"Exit triggered: {exit_reason}"
                    })
                    game._log.info(f"📝 [Queued] After-hours SELL queued for {sym}: {entry['rules_reason']}")
            else:
                symbols_to_sell[sym] = exit_reason
        elif entry["rules_action"] == "REVIEW":
            # Winner above its 50-DMA on a soft signal — hold, don't dump.
            game._log.info(f"🌸 AI HOLD (winner-protected): {sym} — {entry['rules_reason']}")
    if decision_entries:
        game.decision_eval.log_decisions(decision_entries)
    return symbols_to_sell


def execute_exits(state, symbols_to_sell, prices, today, now_time, new_transactions):
    """Liquidate the positions :func:`decide_exits` picked (B6).

    Extracted verbatim from the live SELL execution loop in
    ``run_daily_ai_management`` — the stage right after :func:`decide_exits` and
    before BUY screening. For each ``{symbol: exit_reason}`` entry, in order,
    unchanged from the root:

    * the price falls back to cost when the symbol is unquoted;
    * ``options.unwind_option_liability_if_held`` buys back a written covered
      call first, so no naked call is left behind;
    * the position is popped from ``state["positions"]``;
    * **STP LMT @ market** (R&D #8) — if the price is at or below a positive
      ``stop_loss``, the order is a stop-limit with its limit at the market price,
      so the fill is the market price (never the stop), and the tx details get
      ``[STP LMT @ market, stop <stop>]``;
    * the proceeds are credited to ``state["balance"]``; the SELL tx (with
      ``pnl``, ``Exit: <reason>`` and the position's ``stop_loss``, #136) is
      appended to ``state["history"]`` and ``new_transactions``;
    * ``log_closed_trade_dna`` records the closed trade.

    Returns nothing; every change lands on the caller's ``state`` and
    ``new_transactions``. ``_log``, ``options`` and ``log_closed_trade_dna`` are
    resolved off the live root module at call time via :func:`_pkg`, so
    ``mock.patch.object(game, ...)`` still intercepts.
    """
    game = _pkg()

    for sym, exit_reason in symbols_to_sell.items():
        pos = state["positions"][sym]
        price = prices.get(sym, pos["cost"])
        game.options.unwind_option_liability_if_held(sym, pos, state, price, today)
        state["positions"].pop(sym)

        # Slippage-Protected Limit Stop (STP LMT - R&D #8): once the price is at or below the
        # stop, the order is a stop-limit whose limit is the market price, so it fills at the
        # market price. A gap below the stop is a real loss; filling at the stop overstated P&L.
        stop_loss = pos.get("stop_loss", 0.0)
        stop_fill = stop_loss > 0.0 and price <= stop_loss
        if stop_fill:
            game._log.info(f"🛡️ [STP LMT] {sym} stop ${stop_loss:.2f} triggered; limit at market ${price:.2f}, filled at ${price:.2f}.")

        proceeds = pos["qty"] * price
        state["balance"] += proceeds
        tx = {"date": today, "time": now_time, "type": "SELL", "symbol": sym, "price": price, "qty": pos["qty"], "pnl": round((price - pos["cost"]) * pos["qty"], 2),
              "details": f"Exit: {exit_reason}" + (f" [STP LMT @ market, stop {stop_loss:.2f}]" if stop_fill else ""),
              "stop_loss": pos.get("stop_loss")}
        state["history"].append(tx)
        new_transactions.append(tx)
        game._log.info(f"🤖 AI LIVE SELL: {sym} at ${price} (Time: {now_time})")
        game.log_closed_trade_dna(sym, pos, price, today)


def screen_buys(state, prices, rules, ws, profile, today):
    """Size the BUY slots and rank today's buy candidates (B6).

    Extracted verbatim from the ``# BUY logic`` block in
    ``run_daily_ai_management`` — the stage after :func:`execute_exits` and
    before momentum rotation. Nothing is bought here. Unchanged from the root:

    * **Slots** — ``determine_max_positions`` may expand ``rules["max_positions"]``
      when cash is plentiful; ``available_slots`` is what's left after the held
      positions, and ``min_cash_required`` is ``equity * rules["cash_buffer_pct"]``.
    * **Research-sheet scan** — a held symbol only records its score in
      ``active_position_scores``. Every other row must pass, in order: not an
      excluded instrument, the adaptive s10 floor, an active setup with a price,
      the Zero-Trust OHLCV freshness gate (one self-heal, then reject), the
      CNXC gap-down guard (``row[10]`` prev close; > 8% gap needs a confirmed
      bottom), the R:R and 5% target-gain gates when the sheet has both stop
      and target (an elite breakout waives them; incomplete S/R only logs a
      synthesized thesis), and finally the profile score threshold or a
      confirmed bottom.
    * **Overbought guard** (R&D #32) — −1.5 to a candidate whose cached
      checklist shows no strength and no timing, or a Weak industry.
    * ``top_buys`` is sorted by total score, highest first.

    Returns ``{"max_positions", "available_slots", "min_cash_required",
    "top_buys", "active_position_scores"}`` — the values the rotation and BUY
    execution stages read next. Every collaborator is resolved off the live
    root module at call time via :func:`_pkg`, so ``mock.patch.object(game, ...)``
    still intercepts.
    """
    game = _pkg()

    # BUY logic (filtered by profile momentum threshold)
    base_max = rules["max_positions"]

    # Dynamic Position-Slot Expansion: add slots while cash above the profile buffer is > 15% of equity and we are full.
    cash_ratio = state["balance"] / state["equity"] if state["equity"] > 1.0 else 0.0
    max_positions = game.determine_max_positions(cash_ratio, len(state["positions"]), base_max,
                                                 rules["cash_buffer_pct"])
    if max_positions > base_max:
        game._log.info(f"[Slot Expansion] Cash {cash_ratio*100:.1f}% is above the {rules['cash_buffer_pct']*100:.0f}% buffer by more than {game.CFG.system_slot_expand_free_cash*100:.0f}%; slots {base_max} -> {max_positions}.")

    available_slots = max_positions - len(state["positions"])

    # Enforce defensive cash buffer
    min_cash_required = state["equity"] * rules["cash_buffer_pct"]

    # Always build top_buys list and track active position scores
    top_buys = []
    active_position_scores = {}
    shadow = []             # plan T0.4: what the R&D #113 loss filter would do to each admitted buy (no effect)

    for row in ws.iter_rows(min_row=2, values_only=True):
        sym = row[3]
        if not sym:
            continue
        rr_waived = False
        shadow_closes = None    # reuse the series the S/R branch loads (one load per row)
        total_score = (row[24] or 0.0) + (row[25] or 0.0)

        # If sym is currently in positions, record its current score
        if sym in state["positions"]:
            active_position_scores[sym] = total_score
            continue

        # TEMPORARY: skip leveraged/inverse/crypto ETFs as new long buys — the
        # long swing-low framework doesn't fit them (see instruments.py + R&D).
        # They still get ATR-based stops if already held; this only blocks entry.
        if game.instruments.is_excluded(sym):
            continue
        setup = str(row[20] or '')
        price = prices.get(sym, 0)
        short10 = row[24] or 0.0

        # Dynamic Adaptive s10 Floor (R&D #15) — thresholds single-sourced via helper.
        cash_pct = (state["balance"] / state["equity"]) * 100.0 if state.get("equity", 0) > 0 else 0.0
        required_floor = game.adaptive_s10_floor(cash_pct)

        # Strict Short10 Momentum Floor: Reject buy entries if short-term momentum is below required floor
        if short10 < required_floor:
            if (setup in ('1', 'OK', 1)) and price > 0:
                game._log.warning(f"🛑 AI BUY REJECTED (Momentum Floor): {sym} - Short10 score {short10} is below required {required_floor} floor (cash_pct={round(cash_pct, 1)}%).")
            continue

        # Filter by strategy profile threshold OR mathematically confirmed bottom
        if (setup in ('1', 'OK', 1)) and price > 0:
            # Zero-Trust Freshness Gate (CLAUDE.md Rule of Zero-Trust / Temporal Zero-Trust):
            # Never OPEN a new position on stale or missing OHLCV. Every downstream risk level —
            # the ATR stop assigned in _execute_buys, swing support, and is_bottom_confirmed just
            # below — is derived from this cache, so acting on a stale bar is the real "buying
            # blind" (empty workbook S/R is not — that still gets a live ATR stop). Attempt one
            # self-heal, then reject if the cache is still not fresh. Held positions are pre-healed
            # above (line ~1437); this extends the identical discipline to buy candidates, which
            # were previously ungated. NOTE: this gate sits at the top of the qualifying-candidate
            # block, so it applies to EVERY buy candidate — those with explicit workbook S/R just
            # as much as the empty-S/R rows handled below — not only the empty-S/R case. Validated
            # over the live cache: a meaningful fraction of symbols are stale on any given day, and
            # their ATR stops would be computed off old bars.
            if game._cache_stale(sym, max_stale_days=game._MAX_STALE_DAYS):
                _healed = game._heal_symbol_cache(sym)  # bool: True only on a real refresh
                if game._cache_stale(sym, max_stale_days=game._MAX_STALE_DAYS):
                    # Distinguish missing vs N-days-stale in the reject line, reusing the cheap
                    # raw-JSON age (_cache_age_days) that _cache_stale already read — not the
                    # heavier split-adjusting ohlcv_age_days. The precise heal outcome (healed /
                    # lock-deferred / failed / 0-updates) is on the preceding [Self-Healer] line,
                    # so lock-deferral is separable from genuine failure.
                    _age = game._cache_age_days(sym)
                    _age_desc = "missing" if _age is None else f"{_age}d stale"
                    game._log.warning(f"🛑 AI BUY REJECTED (Zero-Trust Freshness): {sym} - OHLCV cache {_age_desc}, self-heal did not refresh it (healed={_healed}; see preceding [Self-Healer] line for lock-deferral vs failure); refusing to derive risk levels from untrustworthy data.")
                    continue

            bottom_ok, bottom_msg = game.is_bottom_confirmed(sym)

            # Catastrophic Gap Guard (The CNXC Trap):
            # Reject gap-downs > 8% unless bottom is independently confirmed — a volume-confirmed
            # capitulation gap is exactly the entry signal bottom detection targets.
            prev_close = row[10]
            if prev_close and prev_close > 0:
                gap_pct = (price - prev_close) / prev_close
                if gap_pct <= -0.08 and not bottom_ok:
                    game._log.warning(f"🛑 AI BUY REJECTED (CNXC Trap): {sym} - Gap-Down {round(gap_pct*100, 1)}% with no confirmed bottom.")
                    continue

            # Reward-to-Risk & Target Upside Filter (Risk-Reward Gate):
            # Reject if the projected Reward-to-Risk ratio is below CFG.system_default_min_rr,
            # OR if the projected target gain percentage is below 5.0% of the current price.
            # EXEMPTION (Breakout Risk-Reward Waiver - R&D #13 & #32):
            # An elite momentum leader (see is_elite_breakout_candidate: combined + s10 both
            # above the CFG.system_bypass_* floors) waives the conservative R:R and target-gain
            # fallback restrictions below, to capture breakout alpha on names with no real
            # overhead resistance. Gate is delegated so the thresholds live in one place.
            stop_val = game._to_float(row[9], 0.0)
            target_val = game._to_float(row[11], 0.0)
            pgr_val = str(row[6] or "Neutral")

            is_elite_breakout = game.risk_utils.is_elite_breakout_candidate(total_score, short10)

            # The R:R and target-gain gates apply ONLY when the workbook carries explicit
            # Support/Resistance levels (row[9]/row[11]). A row with empty workbook S/R is NOT
            # "buying blind": the execution path assigns a downstream ATR-based stop, so such a
            # setup is intentionally allowed to fall through to the ATR fallback rather than be
            # rejected here. Do NOT re-add a hard reject on missing workbook S/R — it preempts
            # that ATR stop and rejects entries the system was designed to make.
            if stop_val > 0 and target_val > 0:
                upside = target_val - price
                downside = price - stop_val
                rr_ratio = round(upside / downside, 2) if downside > 0 else 0.0
                target_gain_pct = round((upside / price) * 100, 2) if price > 0 else 0.0

                min_rr = game.CFG.system_default_min_rr
                if rr_ratio < min_rr:
                    if is_elite_breakout:
                        rr_waived = True
                        game._log.info(f"🛡️ [R&D #32 Breakout Waiver] Waived {min_rr}:1 R:R limit for elite breakout leader: {sym} (Combined Score: {total_score}, PGR: {pgr_val}, R:R: {rr_ratio}:1).")
                    else:
                        game._log.warning(f"🛑 AI BUY REJECTED (Risk-Reward Gate): {sym} - Reward-to-Risk ratio of {rr_ratio}:1 is less than the required {min_rr}:1 minimum (Upside: ${round(upside, 2)}, Downside: ${round(downside, 2)}).")
                        continue

                if target_gain_pct < 5.0:
                    if is_elite_breakout:
                        game._log.info(f"🛡️ [R&D #32 Breakout Waiver] Waived 5.0% target upside limit for elite breakout leader: {sym} (Combined Score: {total_score}, PGR: {pgr_val}, Target Gain: {target_gain_pct}%).")
                    else:
                        game._log.warning(f"🛑 AI BUY REJECTED (Risk-Reward Gate): {sym} - Projected target gain of {target_gain_pct}% is less than the required 5.0% minimum (Upside: ${round(upside, 2)}).")
                        continue
            else:
                # Incomplete workbook S/R (missing stop AND/OR target — this branch is the negation
                # of `stop_val > 0 and target_val > 0`) — synthesize the risk thesis for TRANSPARENCY,
                # not as a gate.
                # The freshness gate above already proved the cache is trustworthy, and _execute_buys
                # assigns a live ATR stop, so this row is not "buying blind". Derive stop/target from
                # the SAME split-adjusted, provenance-reporting resolvers the UI and backtests use and
                # log the thesis. We deliberately DO NOT hard-gate on this synthesized R:R: the nearest
                # confirmed resistance is structurally the smallest possible upside while support can be
                # far below, so a uniform R:R>=2 reject would gut the fresh pipeline (validated live —
                # most fresh names score R:R<2 on synthesized levels). The R:R / target-gain quality
                # screen stays scoped to explicit workbook levels; freshness is the real safety gate.
                excl = game.instruments.is_excluded(sym)
                # Load the (freshness-gated) split-adjusted series ONCE and feed both resolvers,
                # instead of letting each reload + re-adjust the same cache is_bottom_confirmed
                # already read above. Freshness is guaranteed by the gate, so the resolvers'
                # internal staleness check is redundant here and passing the series skips it.
                _hi, _lo, _cl, _ = game.risk_utils._load_ohlcv_series(sym)
                shadow_closes = _cl
                _sd = game.risk_utils.resolve_stop_detailed(price, highs=_hi, lows=_lo, closes=_cl, exclude_swing=excl)
                _td = game.risk_utils.resolve_target_detailed(price, highs=_hi, lows=_lo, closes=_cl, exclude_swing=excl)
                _wb_sr = f"workbook stop={row[9]!r}/target={row[11]!r} incomplete"
                game._log.info(f"[Synthesized Risk Thesis] {sym} @ ${price}: stop ${_sd.get('stop')} ({_sd.get('source')}) / target ${_td.get('target')} ({_td.get('source')}) — {_wb_sr}; live ATR stop applied at execution.")

            if total_score >= rules["min_score_threshold"] or bottom_ok:
                bottom_desc = f" (Bottom Confirmed: {bottom_msg})" if bottom_ok else ""
                top_buys.append({
                    "sym": sym,
                    "price": price,
                    "total": total_score,
                    "pgr": row[6] or "Neutral",
                    "s10": row[24] or 0.0,
                    "l60": row[25] or 0.0,
                    "bottom_desc": bottom_desc,
                    "industry": row[4],
                    "setup": True,      # only active-setup rows reach here; the buy DNA records it
                })
                if shadow_closes is None:
                    shadow_closes = game.risk_utils._load_ohlcv_series(sym)[2]
                shadow.append(rule_shadow.record("game", sym, today, price, rr_waived, shadow_closes, admitted=True))
            else:
                game._log.warning(f"🛑 AI BUY REJECTED (Profile Threshold): {sym} - Combined score {round(total_score, 2)} is below the {profile} minimum of {rules['min_score_threshold']} and no confirmed bottom.")

    # ── R&D #32 Overbought Breakout Guard score penalty ──
    for buy_cand in top_buys:
        sym_upper = buy_cand["sym"].upper()
        cache = game._load_symbol_today_cache(sym_upper, today)
        if cache:
            checklist = cache.get("checklist_stocks", {})
            strength_count = checklist.get("strengthCount", 1)
            timing_count = checklist.get("timingCount", 1)
            industry_rating = checklist.get("industry", "Neutral")

            if (strength_count < 1 and timing_count < 1) or industry_rating == "Weak":
                buy_cand["total"] -= 1.5
                game._log.info(f"🛡️ [R&D #32 Guard] Applied -1.5 score penalty to {sym_upper} (overbought/weak-sector: strength={strength_count}, timing={timing_count}, industry={industry_rating})")

    top_buys.sort(key=lambda x: x["total"], reverse=True)
    rule_shadow.log(shadow)
    return {
        "max_positions": max_positions,
        "available_slots": available_slots,
        "min_cash_required": min_cash_required,
        "top_buys": top_buys,
        "active_position_scores": active_position_scores,
    }


def rotate_positions(state, prices, profile, available_slots, max_positions, top_buys,
                     active_position_scores, today, now_time, new_transactions):
    """Sell mature positions to free slots for stronger candidates (B6, R&D #27).

    Nothing is rotated when the run's buys are frozen (``circuit_breaker.FREEZE_KEY``): the freed
    slot could not be filled (PROD 2026-11-24). On a normal day a rotation can sell a position the
    exit check just held as a protected winner. That is by design: the anti-churn study (#135,
    ``scripts/backtesting/anti_churn_study.py``) found the 6 rotated winners on the PROD ledger fell
    -5.5% / -12% over the next 10 / 20 bars, so winner protection for rotations was not wired
    (one ledger, a small sample).

    Extracted verbatim from the ``# R&D #27: Dynamic Momentum Rotation Engine``
    block in ``run_daily_ai_management`` — the stage after :func:`screen_buys`
    and before BUY execution. Unchanged from the root:

    * ``evaluate_momentum_rotation`` (given the profile, the market-hours flag
      read now, the slots, the held positions, prices, the ranked ``top_buys``
      and the held scores) decides which positions to rotate out, the new slot
      count and the cash to add.
    * Each rotated position: a written call is unwound at the market price
      (cost when unquoted), the position is popped, a SELL tx with ``pnl`` and a
      ``[MOMENTUM ROTATION]`` detail goes to ``state["history"]`` and
      ``new_transactions``, and the closed-trade DNA is logged. The loop does
      not credit cash itself; ``balance_addition`` is added once at the end.

    Returns the updated ``available_slots`` for BUY execution. Every
    collaborator is resolved off the live root module at call time via
    :func:`_pkg`, so ``mock.patch.object(game, ...)`` still intercepts.
    """
    game = _pkg()

    # A rotation sells to free a slot for a stronger buy. With buys frozen by the circuit breaker
    # the slot cannot be used, so the sale would only cut a holding: PROD 2026-11-24 sold TDC
    # (+$32.58, held by winner protection a moment earlier) "to open slot" in a frozen run.
    freeze_reason = state.get(game.circuit_breaker.FREEZE_KEY)
    if freeze_reason:
        game._log.info(f"[Breaker] Momentum rotation skipped (buys frozen this run): {freeze_reason}")
        return available_slots

    # ── R&D #27: Dynamic Momentum Rotation Engine ──
    sells_to_rotate, available_slots, balance_addition = game.evaluate_momentum_rotation(
        profile, game.is_market_hours(), available_slots, max_positions,
        state["positions"], prices, top_buys, active_position_scores
    )

    for sym_to_sell in sells_to_rotate:
        pos = state["positions"][sym_to_sell]
        price = prices.get(sym_to_sell, pos["cost"])
        game.options.unwind_option_liability_if_held(sym_to_sell, pos, state, price, today)
        state["positions"].pop(sym_to_sell)

        # Retrieve score for logging details if available
        score_val = active_position_scores.get(sym_to_sell, 0.0)

        tx = {
            "date": today,
            "time": now_time,
            "type": "SELL",
            "symbol": sym_to_sell,
            "price": price,
            "qty": pos["qty"],
            "pnl": round((price - pos["cost"]) * pos["qty"], 2),
            "details": f"🔄 [MOMENTUM ROTATION] Sold mature position {sym_to_sell} (Score: {score_val:.1f}) to free slot."
        }
        state["history"].append(tx)
        new_transactions.append(tx)
        game._log.info(f"🔄 [MOMENTUM ROTATION] Sold mature position {sym_to_sell} (Score: {score_val:.1f}) @ ${price} to open slot.")
        game.log_closed_trade_dna(sym_to_sell, pos, price, today)

    state["balance"] += balance_addition
    return available_slots


# Pyramiding adds only to a position trading within 2% of its peak close since entry.
PYRAMID_PEAK_TOLERANCE = 0.98


def _near_peak(current_px, peak_close):
    """True when ``current_px`` is at or above ``PYRAMID_PEAK_TOLERANCE`` of ``peak_close``.

    No recorded peak (0 or missing) is never near a peak."""
    return bool(peak_close) and current_px >= peak_close * PYRAMID_PEAK_TOLERANCE


def deploy_capital(state, prices, rules, ws, top_buys, available_slots, min_cash_required,
                   today, now_time, new_transactions):
    """Buy the ranked candidates, scale into winners and write covered calls (B6).

    Extracted verbatim from the block that follows momentum rotation in
    ``run_daily_ai_management`` (``if available_slots > 0 and state["balance"] >
    min_cash_required:``) — the last trading stage before the root's
    ``except``/``finally``. It is one stage because the pyramiding and
    covered-call passes are nested inside its market-hours branch. When the
    circuit breaker left its verdict on ``state`` (``circuit_breaker.FREEZE_KEY``),
    no buys are queued or made and no scale-ins run; covered calls still do.
    Otherwise as in the root, and only when there is a free slot and cash above
    the buffer:

    * **After hours** — the top ``available_slots`` candidates are queued as
      BUY orders in ``state["queued_orders"]`` (deduped by symbol).
    * **Market hours** — ``_execute_buys`` buys them, then:

      * **Pyramiding** (R&D #31) — only when cash is above
        ``CFG.system_pyramiding_cash_ratio`` of equity. A symbol with a SELL
        dated today in ``state["history"]`` is skipped (no buying back what was
        just sold, #181).
        Otherwise a held position in profit and trading at or above
        ``PYRAMID_PEAK_TOLERANCE`` (98%) of its peak close, passing
        ``should_pyramid_into_winner`` on its Research-sheet s10/l60, gets more
        shares if it has more than $500 of room under
        ``rules["max_allocation_pct"]`` of equity. The cost comes out of cash, the
        cost basis is blended, and a ``BUY_SCALE_IN`` tx is recorded.
      * **Covered calls** (R&D #26) — ``options.execute_weekly_covered_call_pass``
        when the market is still open (``is_market_hours`` is read again here).

    Returns nothing; every change lands on the caller's ``state`` and
    ``new_transactions``. Every collaborator is resolved off the live root
    module at call time via :func:`_pkg`, so ``mock.patch.object(game, ...)``
    still intercepts.
    """
    game = _pkg()

    # An active circuit breaker freezes every buy: new entries, after-hours queueing and
    # scale-ins (covered calls still run). enforce_circuit_breaker only cleared queued buys and
    # tightened stops, so on PROD 2026-11-06 (SPY -3.38% the day before) the same run still
    # bought AU and added to LUV three minutes after the breaker fired.
    freeze_reason = state.get(game.circuit_breaker.FREEZE_KEY)
    frozen = bool(freeze_reason)
    if frozen:
        game._log.warning(f"[Breaker] Buying frozen this run (new buys and scale-ins): {freeze_reason}")

    if available_slots > 0 and state["balance"] > min_cash_required:
        if not game.is_market_hours():
            # Queue the buys up to available slots
            for buy in ([] if frozen else top_buys[:available_slots]):
                if not any(q["symbol"] == buy["sym"] and q["type"] == "BUY" for q in state.get("queued_orders", [])):
                    state.setdefault("queued_orders", []).append({
                        "type": "BUY", "symbol": buy["sym"], "reason": "Top-ranked quantitative pick (After-Hours)"
                    })
                    game._log.info(f"📝 [Queued] After-hours BUY queued for {buy['sym']}")
        else:
            if not frozen:
                game._execute_buys(state, top_buys, available_slots, min_cash_required, rules,
                              today, now_time, new_transactions, prices)

            # ── Dynamic Pyramiding: Scale into winning trends with idle cash ──
            cash_ratio = state["balance"] / state["equity"] if state["equity"] > 1.0 else 0.0
            if not frozen and cash_ratio > game.CFG.system_pyramiding_cash_ratio:  # idle-cash trigger for scaling in
                game._log.info(f"🛡️ [Pyramiding Pass] Checking active positions to deploy idle cash ({cash_ratio*100:.1f}%)...")
                for sym, pos in list(state["positions"].items()):
                    # Never buy back what this run (or an earlier run today) just sold, e.g.
                    # a Bank-As-You-Go scale-out: that books profit and restores the
                    # exposure at the same price (PROD GNE 2026-10-02).
                    if any(t.get("symbol") == sym and t.get("type") == "SELL" and t.get("date") == today
                           for t in state["history"]):
                        game._log.info(f"🛡️ [Pyramiding Pass] {sym}: sold earlier today; no scale-in.")
                        continue
                    # Excluded funds (leveraged / inverse / crypto, aether/instruments.py) get no new long exposure:
                    # the same long scoring that keeps them out of new buys would decide the add (owner 2026-12-28).
                    if game.instruments.is_excluded(sym):
                        game._log.info(f"🛡️ [Pyramiding Pass] {sym}: excluded instrument; no scale-in.")
                        continue
                    # R&D #31 adds only to protected positions: the stop is at or above cost.
                    stop_loss = pos.get("stop_loss") or 0.0
                    if stop_loss < pos["cost"]:
                        game._log.info(f"🛡️ [Pyramiding Pass] {sym}: stop ${stop_loss:.2f} is below cost ${pos['cost']:.2f}; no scale-in.")
                        continue
                    current_px = prices.get(sym, pos["cost"])
                    # A winner is in profit and trading at or near its peak close
                    is_winner = (current_px > pos["cost"])
                    has_peak = _near_peak(current_px, pos.get("highest_close_since_acq", 0.0))

                    # Retrieve its Short10 and Long60 momentum scores from row
                    s10 = 0.0
                    l60 = 0.0
                    for row in ws.iter_rows(min_row=2, values_only=True):
                        if row[3] == sym:
                            s10 = row[24] or 0.0
                            l60 = row[25] or 0.0
                            break

                    # Pyramiding momentum gate (R&D #31) — delegated to a single-sourced helper.
                    if game.should_pyramid_into_winner(is_winner, has_peak, s10, l60):
                        max_pos_allocation = state["equity"] * rules["max_allocation_pct"]
                        current_allocation = pos["qty"] * current_px
                        remaining_room = max_pos_allocation - current_allocation

                        if remaining_room > 500.0:  # Minimum scale-in size is $500
                            cash_to_deploy = min(state["balance"] - (state["equity"] * rules["cash_buffer_pct"]), remaining_room)
                            # Same per-trade loss cap as a new buy: the added shares may lose at most
                            # equity * max_trade_risk_pct at the stop (the old shares' locked gain is not counted).
                            max_risk_usd = state["equity"] * game.CFG.system_max_trade_risk_pct
                            risk_cap_usd = game.risk_utils.risk_capped_cash(current_px, stop_loss, max_risk_usd)
                            if risk_cap_usd is not None and cash_to_deploy > risk_cap_usd:
                                game._log.info(f"🛡️ [Pyramiding Pass] {sym}: add capped at ${risk_cap_usd:,.2f} so a stop-out at ${stop_loss:.2f} loses at most ${max_risk_usd:,.2f}.")
                                cash_to_deploy = risk_cap_usd
                            add_qty = game.calculate_share_qty(sym, cash_to_deploy, current_px)

                            if add_qty > 0:
                                cost = add_qty * current_px
                                state["balance"] -= cost

                                # Blended cost basis recalculation
                                old_qty = pos["qty"]
                                old_cost = pos["cost"]
                                new_qty = old_qty + add_qty
                                blended_cost = round(((old_qty * old_cost) + (cost)) / new_qty, 2)

                                pos["qty"] = new_qty
                                pos["cost"] = blended_cost

                                tx = {
                                    "date": today, "time": now_time, "type": "BUY_SCALE_IN",
                                    "symbol": sym, "price": current_px, "qty": add_qty,
                                    "details": f"Pyramiding Scale-In (Breakout Peak, s10={s10})"
                                }
                                state["history"].append(tx)
                                new_transactions.append(tx)

                                game._log.info(f"🛡️ [Pyramiding Scale-In] Added {add_qty} shares to {sym} @ ${current_px:.2f} (Blended Cost: ${blended_cost:.2f})")
            # ───────────────────────────────────────────────────────────

            # ── Dynamic Covered Call Writing (R&D #26): Generate weekly premium cash-flow ──
            if game.is_market_hours():
                game._log.info("🚀 [Options Pass] Checking active holdings to write weekly Covered Calls...")
                game.options.execute_weekly_covered_call_pass(state, today, prices, ws)


def finalize_run(state, wb, new_transactions):
    """Close the workbook and save the run's state (B6).

    Extracted verbatim from the ``finally:`` block of
    ``run_daily_ai_management``, so it runs whether the trading stages finished,
    returned early or raised. Unchanged from the root:

    * the workbook is closed when there is one; a failed close is ignored;
    * if ``state`` was loaded, ``save_game`` writes it, ``update_excel_log``
      records ``new_transactions``, and the portfolio value is logged;
    * if the run stopped before ``state`` was loaded, nothing is saved and that
      is logged.

    ``wb`` is ``None`` when the run never opened the workbook. The root's
    ``"wb" in locals()`` test is kept as-is for parity; here ``wb`` is always a
    local, so only ``and wb`` decides. Returns nothing. ``save_game``,
    ``update_excel_log`` and ``_log`` are resolved off the live root module at
    call time via :func:`_pkg`, so ``mock.patch.object(game, ...)`` still
    intercepts.
    """
    game = _pkg()

    if "wb" in locals() and wb:
        try:
            wb.close()
        except Exception:
            pass
    if state is not None:
        state.pop(game.circuit_breaker.FREEZE_KEY, None)   # transient, never saved
        game.save_game(state)
        game.update_excel_log(state, new_transactions)
        game._log.info(f"🤖 AI Portfolio Value: ${state['equity']} (Cash: ${round(state['balance'], 2)})")
    else:
        game._log.info("🤖 AI Management aborted before state initialization. Game state preserved.")


def open_research_workbook(today):
    """Open the workbook's Research sheet, or stop the run if it can't be trusted (B6).

    Extracted verbatim from the block of ``run_daily_ai_management`` between the
    profile/rules choice and :func:`assemble_symbol_universe`. Unchanged from the
    root:

    * no workbook file: logged, and the run is deferred;
    * a stale workbook (``workbook_staleness`` says why, #176): logged as an
      error, an alert email names the reason and how to rerun, and the run is
      refused. A failed email is logged; it does not raise;
    * otherwise the workbook is opened read-only with cached values and its
      ``Research`` sheet is returned.

    Returns ``(wb, ws)``, or ``None`` where the root returns, so the caller
    stops the run. ``XLSX_FILE``, ``workbook_staleness``, ``notify``,
    ``openpyxl`` and ``_log`` are resolved off the live root module at call
    time via :func:`_pkg`, so ``mock.patch.object(game, ...)`` still intercepts.
    """
    game = _pkg()

    if not game.XLSX_FILE.exists():
        game._log.info("Workbook not found. AI Management deferred.")
        return

    # Live-data-only mandate: never trade on a workbook neither refresh updated.
    stale = game.workbook_staleness(game.XLSX_FILE)
    if stale:
        game._log.error(f"🛑 Refusing to trade on a stale workbook: {stale}.")
        try:
            game.notify.send_email(f"ALERT: AI trades skipped - stale workbook ({today})",
                              f"The trade run did not act because the {stale}.\n\n"
                              "Check the evening daily_task and morning pipeline logs, refresh the "
                              "workbook (python main.py), then rerun: python ai_portfolio_game.py --run --force")
        except Exception as e:
            game._log.error(f"Could not send the stale-workbook alert: {e}")
        return

    # The research service reads the sheet once per run (R&D #78 S6); the snapshot stands in
    # for both the workbook (``close()`` is a no-op) and the worksheet (``iter_rows``).
    sheet = game.research_sheet()
    return sheet, sheet
