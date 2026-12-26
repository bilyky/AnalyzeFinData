"""
Project AETHER Oracle: real-account advisory engine.
Audits the configured real E*TRADE account (config `oracle.account`, defaults to
the first real account) for stop-loss breaches and technical decay, and surfaces
buy setups toward the doubling goal in config `oracle.target_date`.

Account id, baseline equity, and target date come from config (gitignored) — never
hardcode account numbers or balances in source.
"""
import datetime
import html

import ai_portfolio_game
import data_api
from aether import bootstrap, buy_specs, drop_risk, earnings_calendar, margin_watch, marker_log, markers, pick_eval, pick_lists, risk_utils, rule_shadow, sell_rules
from aether.config import CFG
from aether.risk_utils import calculate_atr, is_elite_breakout_candidate
from aether_logger import get_logger as _get_logger

_oracle_log = _get_logger("oracle")


def _read_accounts():
    """One live read of every account (balances and portfolios through E*TRADE's auth path), or None."""
    try:
        return data_api.read_accounts()
    except Exception as e:
        _oracle_log.warning(f"Failed to load E*TRADE accounts for Oracle: {e}")
        return None


def get_oracle_account(accts_data=None):
    """Return live data for the configured real account, or None if unavailable.

    accts_data: an earlier data_api.read_accounts() result to reuse (one broker read per run);
    read here when not given.
    Zero-Trust: never fabricate balances. When the account cannot be read, callers
    render a "data unavailable" state rather than advising against a made-up equity.
    """
    target = CFG.oracle_account
    if not target:
        _oracle_log.warning("Oracle has no configured account (config oracle.account / accounts.real).")
        return None
    try:
        if accts_data is None:
            accts_data = _read_accounts()
        for acct in (accts_data or {}).get("accounts", []):
            if acct.get("id") == target:
                return acct
        _oracle_log.warning(f"Oracle account {target} not found in live E*TRADE accounts.")
    except Exception as e:
        _oracle_log.warning(f"Failed to load E*TRADE accounts for Oracle: {e}")
    return None

def audit_oracle_portfolio(acct):
    """
    Audit active holdings for the configured real E*TRADE account.
    Returns: (sells, holds) lists of formatted dicts.
    """
    sells = []
    holds = []
    
    holdings = acct.get("holdings", [])
    for h in holdings:
        sym = h.get("symbol", "").upper()
        # Skip non-tradable proxy/cash entries (CUSIP-like symbols contain digits;
        # real equity tickers are alpha-only).
        if not sym or any(c.isdigit() for c in sym):
            continue
            
        qty = h.get("qty", 0.0)
        cost = h.get("buy", 0.0)
        current = h.get("current", 0.0)
        stop = h.get("stop")
        pnl_pct = h.get("pnl_pct", 0.0)
        s10 = h.get("s10", 0.0) or 0.0
        l60 = h.get("l60", 0.0) or 0.0
        total = s10 + l60
        status = h.get("status", "")
        
        # ── Criteria 1: Stop-Loss Breach (Crucial) ──
        in_breach = False
        if stop is not None and current <= stop:
            in_breach = True
            
        # ── Criteria 2: Technical Momentum Collapse ──
        decay_limit = getattr(CFG, "oracle_decay_limit", -2.0)

        tech_decay = False
        if total < decay_limit or status == "REDUCE":
            tech_decay = True

        h_data = {
            "symbol": sym,
            "qty": qty,
            "cost": cost,
            "current": current,
            "stop": stop,
            "pnl_pct": pnl_pct,
            "s10": s10,
            "l60": l60,
            "total": total,
            "status": status,
            "reason": ""
        }

        # Determine technical action
        action = "HOLD"
        reason = ""
        if in_breach:
            action = "SELL"
            reason = f"CRITICAL STOP BREACH: Price ${current:.2f} fell below stop floor of ${stop:.2f}."
        elif tech_decay:
            action = "SELL"
            reason = f"MOMENTUM COLLAPSE: Technical score is decaying heavily at {total:.1f} (Short10: {s10:.1f}, Long60: {l60:.1f})."

        # AI Exit Override Gate (R&D #14), the shared rule in sell_rules.ai_exit_override: a stop
        # breach always sells; a momentum SELL is downgraded only when the holding is safely in profit.
        # ATR is read only when a momentum SELL could be overridden (one OHLCV read, not one per holding).
        atr = calculate_atr(sym) if action == "SELL" and not in_breach else None
        old_action = action
        action, override_reason, ignored_reason = sell_rules.ai_exit_override(
            action, reason, price=current, cost=cost, atr=atr, holding=h, is_stop=in_breach)
        if ignored_reason:
            _oracle_log.info(f"🛑 [AI OVERRIDE] Real-account position {sym}: AI verdict not applied ({ignored_reason}).")
        if override_reason:
            reason = f"⚠️ [AI EXIT OVERRIDE] {old_action} overridden! Downgraded to {action} due to {override_reason} (was {reason})"
            _oracle_log.info(f"🛡️ [AI OVERRIDE] Real-account position {sym} sell overridden! Downgraded to {action} due to: {override_reason}")

        h_data["reason"] = reason
        h_data["action"] = action
        
        if action in ("SELL", "REDUCE"):
            sells.append(h_data)
        else:
            holds.append(h_data)
            
    return sells, holds

def get_oracle_buy_candidates(acct, held_back=None):
    """
    Query the research rows to find the top active setups that we don't already hold.
    Returns sorted list of top candidates. A candidate the R&D #113 loss filters hold back
    (aether.buy_specs: a waiver admit far below its 52-week high, or below a falling 200-day) is
    left out and, when ``held_back`` is a list, appended to it as {"symbol", "reasons"}; a
    candidate below a falling 200-day stays in with that as a flag (mostly a volatility sign).
    """
    held_syms = {h.get("symbol", "").upper() for h in acct.get("holdings", [])}
    candidates = []

    s10_floor = getattr(CFG, "oracle_s10_floor", 2.5)
    bubble_limit = getattr(CFG, "oracle_bubble_limit", 2.5)
    min_rr = getattr(CFG, "oracle_min_rr_ratio", 1.5)

    try:
        research_data = data_api.read_research()
        rows = research_data.get("rows", [])
        
        for r in rows:
            sym = r.get("symbol", "").upper()
            if not sym or sym in held_syms:
                continue
            
            # Check setup criteria
            if r.get("setup") is True:
                # Calculate combined score
                s10 = r.get("s10", 0.0) or 0.0
                l60 = r.get("l60", 0.0) or 0.0
                combined = s10 + l60
                
                # Check momentum floor
                if s10 < s10_floor:
                    continue
                    
                # Rejects if bubble guard trips
                z_score = ai_portfolio_game.calculate_bubble_z_score(sym)
                if z_score is not None and z_score >= bubble_limit:
                    continue  # bubble zone
                    
                # Enforce strict Risk/Reward verification gate (Reward must be >= 1.5x of the Risk)
                price = r.get("price", 0.0) or 0.0
                stop = r.get("stop", 0.0) or 0.0
                target = r.get("target", 0.0) or 0.0
                
                risk = price - stop
                reward = target - price
                rr_ratio = (reward / risk) if risk > 0 else 0.0
                
                # EXEMPTION (High-Score PGR Bypass - R&D #13 & R&D #32 Unification):
                # We delegate to our centralized, AI-agnostic quantitative validation gate to determine
                # if the asset qualifies as an elite breakout leader, waiving the PGR and R:R constraints.
                is_elite_breakout = is_elite_breakout_candidate(combined, s10)
                
                if rr_ratio < min_rr and not is_elite_breakout:
                    continue  # Fail-safe R:R check: reject unfavorable narrow-upside setups

                # R&D #113 loss filters (shared checks in aether.buy_specs; split-adjusted closes)
                closes = risk_utils._load_ohlcv_series(sym)[2]
                reasons = buy_specs.loss_filter_reasons(rr_ratio < min_rr, closes)
                rule_shadow.log([rule_shadow.record("oracle", sym, str(datetime.date.today()), price, rr_ratio < min_rr,
                                                    closes, admitted=not reasons)])
                if reasons:
                    _oracle_log.info(f"[R&D #113] Oracle held back {sym}: {'; '.join(reasons)}")
                    if held_back is not None:
                        held_back.append({"symbol": sym, "reasons": reasons})
                    continue
                flags = buy_specs.loss_flags(closes)

                candidates.append({
                    "symbol": sym,
                    "price": price,
                    "stop": stop,
                    "target": target,
                    "s10": s10,
                    "l60": l60,
                    "combined": combined,
                    "pgr": r.get("pgr", "N/A"),
                    "patterns": r.get("patterns", ""),
                    "rr": rr_ratio,
                    "rr_waived": rr_ratio < min_rr,   # admitted only by the elite-breakout waiver
                    "flags": flags,                   # R&D #113 warnings shown with the idea
                })
                
        # Sort by combined score descending
        candidates.sort(key=lambda x: x["combined"], reverse=True)
    except Exception as e:
        _oracle_log.warning(f"Oracle failed to query buy candidates: {e}")
        
    return candidates

def _checked_note(b: dict) -> str:
    """What the Oracle actually checked for a buy idea: no bottom detection, no news. The setup
    flag, the scores and the reward/risk, and whether the elite-breakout waiver let it in."""
    parts = ["Setup OK"]
    if b.get("s10") is not None:
        parts.append(f"S10 {b['s10']:+.1f}")
    parts.append(f"S10+L60 {b.get('combined', 0.0):+.1f} (PGR: {b.get('pgr', 'N/A')})")
    if b.get("rr") is not None:
        parts.append(f"reward/risk {b['rr']:.2f}"
                     + (" (under the minimum: admitted only by the elite-breakout waiver)" if b.get("rr_waived") else ""))
    note = ", ".join(parts) + f". Patterns: {b.get('patterns') or 'none'}. "
    if b.get("flags"):
        note += "⚠️ " + "; ".join(b["flags"]) + ". "
    return note + "Not checked: news, earnings, legal or regulatory events."


def _target_date() -> datetime.date | None:
    raw = (CFG.oracle_target_date or "").strip()
    try:
        return datetime.date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def generate_oracle_html(acct, sells, holds, buys, held_back=None):
    """Render the AETHER Oracle advisory section as HTML."""
    today = datetime.date.today()
    target_date = _target_date()
    days_left = (target_date - today).days if target_date else None
    target_label = target_date.strftime("%m/%d/%Y") if target_date else "N/A"
    acct_id = (acct.get("id") or CFG.oracle_account or "").strip()

    current_equity = acct.get("equity")
    start_equity = CFG.oracle_start_equity or 0.0
    double_target = start_equity * 2
    if current_equity and double_target > 0:
        progress_pct = min(100.0, max(0.0, (current_equity / double_target) * 100.0))
    else:
        progress_pct = 0.0

    # Render progress bar
    progress_bar = f"""
    <div style="background: #30363d; border-radius: 4px; height: 16px; width: 100%; margin: 10px 0; overflow: hidden; border: 1px solid #444c56;">
        <div style="background: linear-gradient(90deg, #58a6ff 0%, #1f6feb 100%); width: {progress_pct:.1f}%; height: 100%; border-radius: 3px;"></div>
    </div>
    """

    # Factual advisory summary (capital-preservation tone — no hype)
    pitch = ""
    if sells:
        pitch += f"<b>{len(sells)} position(s)</b> in the real portfolio are in stop-loss breach or technical-momentum decay. Reclaiming that capital is the priority. "
        if buys:
            best_buy = buys[0]
            pitch += f"Cutting them frees cash to rotate into <b>{best_buy['symbol']}</b>, a confirmed setup with a combined momentum score of +{best_buy['combined']:.1f} (PGR: {best_buy['pgr']})."
        else:
            pitch += "No qualifying buy setups today — hold the freed capital as a cash cushion until one appears."
    elif buys:
        best_buy = buys[0]
        pitch += f"All positions are above their technical floors. The highest-conviction candidate today is <b>{best_buy['symbol']}</b> at ${best_buy['price']:.2f} (stop ${best_buy['stop'] or 0.0:.2f}, target ${best_buy['target'] or 0.0:.2f}, combined score +{best_buy['combined']:.1f})."
    else:
        pitch += "All active positions are holding above their technical floors and no buy candidate meets the risk-reward threshold today. No action recommended — hold."

    # Sells Table/Cards
    sells_html = ""
    if sells:
        for s in sells:
            pnl_color = "#ff7b72" if s["pnl_pct"] < 0 else "#7ee787"
            sells_html += f"""
            <div style="background-color: #1c1313; border: 1px solid #f85149; border-radius: 6px; padding: 12px; margin-bottom: 10px; border-left: 5px solid #f85149;">
                <div style="font-weight: bold; font-size: 15px; color: #ff7b72;">🚨 REALLOCATE: {s['symbol']} ({s['qty']} shares @ ${s['cost']:.2f})</div>
                <div style="font-size: 13px; color: #c9d1d9; margin: 5px 0;"><b>Rationale:</b> {s['reason']}</div>
                <div style="font-size: 12px; color: #8b949e;">Current: ${s['current']:.2f} | P&L: <span style="color: {pnl_color}; font-weight: bold;">{s['pnl_pct']:.1f}%</span> | Technical Score: {s.get('total', 0.0):.1f}</div>
            </div>
            """
    else:
        sells_html = "<div style='color: #8b949e; font-style: italic; padding: 10px;'>No sells or reallocations recommended today. Portfolio is holding above risk floors.</div>"

    # Holds Table/Cards
    holds_html = ""
    if holds:
        for h in holds:
            pnl_color = "#ff7b72" if h["pnl_pct"] < 0 else "#7ee787"
            pnl_sign = "+" if h["pnl_pct"] >= 0 else ""
            holds_html += f"""
            <tr style="border-bottom: 1px solid #21262d;">
                <td style="padding: 8px; font-weight: bold; color: #58a6ff;">{h['symbol']}</td>
                <td style="padding: 8px; text-align: center; color: #c9d1d9;">{h['qty']}</td>
                <td style="padding: 8px; text-align: right; color: #c9d1d9;">${h['cost']:.2f}</td>
                <td style="padding: 8px; text-align: right; color: #c9d1d9;">${h['current']:.2f}</td>
                <td style="padding: 8px; text-align: right; color: {pnl_color}; font-weight: bold;">{pnl_sign}{h['pnl_pct']:.1f}%</td>
                <td style="padding: 8px; text-align: right; color: #8b949e;">{h['total']:.1f}</td>
            </tr>
            """
    else:
        holds_html = "<tr><td colspan='6' style='color: #8b949e; text-align: center; padding: 15px; font-style: italic;'>No holdings in stable condition.</td></tr>"

    # Buys Table/Cards
    buys_html = ""
    if buys:
        earnings = earnings_calendar.load()
        for b in buys[:3]:
            # Advisory only (PROD 11-19: SA fell ~30% the day after it was recommended): a known
            # report date, or "unknown" when neither E*TRADE nor Chaikin has one.
            due = earnings_calendar.note(b['symbol'], today, earnings, unknown=True)
            due_html = (f'<div style="font-size: 12px; color: #f0883e; margin-top: 4px;">&#9888; {due}</div>'
                        if due else "")
            # Drop-prone history and a size hint (advisory): the most shares at which a stop-out
            # or a worst-1% day costs ~1% of the account, like the game's per-trade risk cap.
            prof = drop_risk.profile(b['symbol'])
            risk = drop_risk.note(prof)
            if risk:
                due_html += f'<div style="font-size: 12px; color: #f85149; margin-top: 4px;">&#9888; {risk}</div>'
            hint = drop_risk.size_hint(b['price'], b['stop'] or 0.0, current_equity or 0.0, prof)
            if hint is not None:
                due_html += (f'<div style="font-size: 12px; color: #8b949e; margin-top: 4px;">Size hint: up to '
                             f'{hint} shares (a stop-out or a worst-1% day = about 1% of the account)</div>')
            buys_html += f"""
            <div style="background-color: #0f1c13; border: 1px solid #56d364; border-radius: 6px; padding: 12px; margin-bottom: 10px; border-left: 5px solid #56d364;">
                <div style="font-weight: bold; font-size: 15px; color: #7ee787;">🟢 TRIGGER ACTIVE: {b['symbol']} (Entry Price: ${b['price']:.2f})</div>
                <div style="font-size: 13px; color: #c9d1d9; margin: 5px 0;"><b>Checked:</b> {_checked_note(b)}</div>
                <div style="font-size: 12px; color: #8b949e;">Est. Stop-Loss: ${b['stop'] or 0.0:.2f} | Profit Target: ${b['target'] or 0.0:.2f}</div>
                {due_html}
            </div>
            """
    else:
        buys_html = "<div style='color: #8b949e; font-style: italic; padding: 10px;'>No new buy setups meet our strict qualification threshold today.</div>"
    if held_back:
        buys_html += ("<div style='font-size: 12px; color: #8b949e; padding: 6px 2px;'><b>Held back by the loss filters "
                      "(R&D #113):</b> " + "; ".join(f"{html.escape(h['symbol'])}: {html.escape(', '.join(h['reasons']))}"
                                                    for h in held_back[:5]) + "</div>")

    acct_mask = f"...{acct_id}" if acct_id else "real account"
    days_str = str(days_left) if days_left is not None else "N/A"
    equity_str = f"${current_equity:,.2f}" if current_equity else "unavailable"
    balance = acct.get("balance", 0.0) or 0.0

    html_content = f"""
    <div style="font-family: monospace; background-color: #0d1117; color: #c9d1d9; border: 1px solid #30363d; border-radius: 8px; padding: 25px; margin-top: 40px; box-shadow: 0 4px 6px rgba(0,0,0,0.15);">
        <h2 style="color: #58a6ff; border-bottom: 1px solid #30363d; padding-bottom: 12px; margin-top: 0; font-size: 20px; font-weight: bold; letter-spacing: 0.5px;">
            💎 AETHER Oracle Market Advisory (Project Oracle)
        </h2>

        <!-- Objective Progress Card -->
        <table border="0" cellpadding="10" cellspacing="0" style="width: 100%; border-collapse: collapse; background: #161b22; border-radius: 6px; margin-bottom: 20px; border: 1px solid #30363d;">
            <tr>
                <td style="padding: 15px; vertical-align: top; width: 50%;">
                    <div style="font-size: 11px; color: #8b949e; text-transform: uppercase; font-weight: bold;">Advisory Target</div>
                    <div style="font-size: 20px; font-weight: bold; color: #58a6ff; margin: 4px 0;">Double Real Account ({acct_mask})</div>
                    <div style="font-size: 12px; color: #8b949e;">Target date: {target_label} | Days Remaining: <b>{days_str}</b></div>
                </td>
                <td style="padding: 15px; vertical-align: top; width: 50%; border-left: 1px solid #30363d;">
                    <div style="font-size: 11px; color: #8b949e; text-transform: uppercase; font-weight: bold;">Portfolio Standing</div>
                    <div style="font-size: 20px; font-weight: bold; color: #7ee787; margin: 4px 0;">{equity_str} / ${double_target:,.2f}</div>
                    <div style="font-size: 12px; color: #8b949e;">Current Balance: <b>${balance:,.2f}</b> | Progress: <b>{progress_pct:.1f}%</b></div>
                </td>
            </tr>
            <tr>
                <td colspan="2" style="padding: 5px 15px 15px 15px;">
                    {progress_bar}
                </td>
            </tr>
        </table>
        
        <!-- Guru Pitch -->
        <div style="background-color: #1f242c; border: 1px solid #388bfd; border-radius: 6px; padding: 15px; line-height: 1.6; font-size: 14px; margin-bottom: 25px; border-left: 5px solid #388bfd; color: #e6edf3;">
            <b>🔮 Advisory Perspective:</b><br>
            {pitch}
        </div>
        
        <!-- Sell Recommendations -->
        <h3 style="color: #ff7b72; font-size: 15px; border-bottom: 1px solid #30363d; padding-bottom: 5px; margin-top: 25px;">
            🚨 Tactical Action: Capital Reallocations ({len(sells)})
        </h3>
        {sells_html}
        
        <!-- Buy Recommendations -->
        <h3 style="color: #7ee787; font-size: 15px; border-bottom: 1px solid #30363d; padding-bottom: 5px; margin-top: 25px;">
            🟢 Top High-Conviction Breakout Setup Recommendations
        </h3>
        <p style="font-size: 11px; color: #8b949e; margin: 4px 0 8px 0;"><i>Criteria: {html.escape(pick_lists.criteria(pick_lists.ORACLE_BUYS))}</i></p>
        {buys_html}
        
        <!-- Holds List -->
        <h3 style="color: #58a6ff; font-size: 15px; border-bottom: 1px solid #30363d; padding-bottom: 5px; margin-top: 25px;">
            🛡️ Current Holdings Audit in Stable Standing ({len(holds)})
        </h3>
        <table border="0" cellpadding="0" cellspacing="0" style="width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 10px;">
            <thead>
                <tr style="background: #161b22; color: #8b949e; border-bottom: 1px solid #30363d;">
                    <th style="padding: 8px; text-align: left;">Symbol</th>
                    <th style="padding: 8px; text-align: center;">Qty</th>
                    <th style="padding: 8px; text-align: right;">Cost Basis</th>
                    <th style="padding: 8px; text-align: right;">Current</th>
                    <th style="padding: 8px; text-align: right;">P&L</th>
                    <th style="padding: 8px; text-align: right;">Tech Score</th>
                </tr>
            </thead>
            <tbody>
                {holds_html}
            </tbody>
        </table>
        
        <p style="margin-top: 35px; border-top: 1px solid #30363d; padding-top: 15px; font-size: 11px; color: #8b949e; line-height: 1.5;">
            ⚠️ <i><b>Advisor Disclosure:</b> AETHER Oracle is a quantitative, data-driven reasoning framework. All advice is informational. This model adapts to any uncontrolled manual state in account {acct_mask} and recalculates reallocations toward the {target_label} milestone. No automated trading orders have been placed on your real-money brokerage account.</i>
        </p>
    </div>
    """
    return html_content

def _unavailable_html() -> str:
    """Rendered when the real account cannot be read — never advise on fabricated data."""
    return (
        "<div style='font-family: monospace; background:#0d1117; color:#c9d1d9; "
        "border:1px solid #30363d; border-radius:8px; padding:25px; margin-top:40px;'>"
        "<h2 style='color:#58a6ff; margin-top:0;'>💎 AETHER Oracle Market Advisory (Project Oracle)</h2>"
        "<p style='color:#d29922;'>⚠️ Real account data is currently unavailable "
        "(E*TRADE not reachable or account not configured). No advisory is generated — "
        "Zero-Trust policy forbids recommending actions against unverified balances.</p></div>"
    )


def margin_section(accts_data=None) -> str:
    """Margin watch for every real account (R&D #39), not only the Oracle's one: a margined account
    the Oracle doesn't trade can still be near a call. Live broker data only; never raises.
    accts_data: the run's data_api.read_accounts() result (read here when not given)."""
    try:
        if accts_data is None:
            accts_data = data_api.read_accounts()
        vs = margin_watch.views(accts_data, CFG.accounts_real, margin_watch.load_requirements(),
                                CFG.oracle_margin_rate_pct, margin_watch.load_purchases())
        for v in vs:
            if v.get("unpriced"):
                _oracle_log.warning(f"[Margin watch] Account ...{str(v['id'])[-4:]} has debt but no priced holdings: "
                                    f"the requirement can't be computed.")
            if v.get("open_calls"):
                due = ", ".join(f"{k} ${a:,.2f}" for k, a in v["open_calls"].items())
                _oracle_log.warning(f"[Margin watch] Account ...{str(v['id'])[-4:]} has an open call per the broker: {due}.")
            elif not v.get("unpriced") and (v["call_drop"] is None or v["call_drop"] <= 0):
                _oracle_log.warning(f"[Margin watch] Account ...{str(v['id'])[-4:]} is at or under its maintenance "
                                    f"requirement (excess ${v['excess']:,.0f}).")
        return margin_watch.render_html(vs)
    except Exception as e:
        _oracle_log.warning(f"[Margin watch] skipped: {e}")
        return ""


def rubber_band_section() -> str:
    """Markers in shadow (aether/markers.py; the first is R&D #138's rubber band on SPY / QQQ): log every marker on
    every fund's last bar, and show a short note on the days one fires. No order, no advice to trade; the log is
    scored before any money follows it. Never raises."""
    try:
        entries, fired = markers.record_today(risk_utils._load_ohlcv_bars, marker_log)
        marker_log.log(entries)
        if not fired:
            return ""
        logged = marker_log.read()
        rows = []
        for m, sym, day in fired:
            dates, _h, _l, closes = risk_utils._load_ohlcv_bars(sym)
            track = markers.score_shadow(logged, {sym: dict(zip(dates, closes, strict=True))}, rule=m.rule, h=m.horizon)
            t = (track.get(sym) or {}).get("fired") or {}
            ahead = "next day" if m.horizon == 1 else f"next {m.horizon} sessions"
            so_far = (f"shadow so far: {t['n']} day(s), {ahead} {t['mean'] * 100:+.2f}% on average"
                      if t.get("n") else "shadow so far: no scored days yet")
            rows.append(f"<li><b>{html.escape(sym)}</b> {html.escape(m.name.lower())} ({html.escape(day)}): "
                        f"{html.escape(m.describe)} Study: {html.escape(m.study.get(sym, ''))}; {so_far}.</li>")
        return ("<div style='font-size: 12px; color: #8b949e; padding: 8px 2px; border-top: 1px solid #30363d;'>"
                "<b>Markers (shadow, no action):</b><ul style='margin: 4px 0;'>" + "".join(rows) +
                "</ul>Each study acted at that close; a buy at today's open was not tested. Tracked here, and on the "
                "web UI (Research &rarr; Markers), before any money follows them.</div>")
    except Exception as e:
        _oracle_log.warning(f"[Markers] skipped: {e}")
        return ""


def momentum_shadow_section() -> str:
    """R&D #145's momentum top 10 in shadow (aether/services/research): record the list once per complete month and
    show a short note on the run that records it. No order, no score change; the list is scored before any money
    follows it. Never raises."""
    try:
        svc = bootstrap.research_momentum(log=_oracle_log)
        lst, status = svc.record()
        if status != "recorded":
            return ""
        names = ", ".join(html.escape(p.symbol) for p in lst.picks)
        rv = svc.scorecard()["review"]
        if rv["status"] == "WAIT":
            track = f"Record: {rv['scored']} scored list(s); the review starts at 6."
        else:
            m12 = "n/a" if rv["mean_last_12"] is None else f"{rv['mean_last_12']:+.1f}"
            track = (f"Review: <b>{rv['status']}</b> (last 6 lists {rv['mean_last_6']:+.1f}, last 12 {m12} points vs SPY "
                     f"per 20 sessions; amber below {rv['bands']['amber_6']}, red below {rv['bands']['red_12']}).")
            if rv["eligible_for_owner_review"]:
                track += " The record meets the bar for the owner to consider a small, stopped allocation."
        return ("<div style='font-size: 12px; color: #8b949e; padding: 8px 2px; border-top: 1px solid #30363d;'>"
                f"<b>Momentum top 10 (shadow, no action), {html.escape(lst.as_of)}:</b> {names}. {track} R&amp;D #145 "
                "passed its backtest but most of the gain came from a few stocks, so this list is only recorded and "
                "scored (<code>scripts/monitoring/momentum_shadow.py</code>).</div>")
    except Exception as e:
        _oracle_log.warning(f"[Momentum shadow] skipped: {e}")
        return ""


def run_oracle_advisory():
    """Main entry point to fetch and compile the Oracle advisory report."""
    try:
        data = _read_accounts()                 # one broker read, shared by the audit and the margin watch
        if data is None:                        # the read failed: no second attempt, no advice
            return _unavailable_html() + rubber_band_section() + momentum_shadow_section()
        acct = get_oracle_account(data)
        if acct is None:
            return _unavailable_html() + margin_section(data) + rubber_band_section() + momentum_shadow_section()
        sells, holds = audit_oracle_portfolio(acct)
        held_back = []
        buys = get_oracle_buy_candidates(acct, held_back)
        pick_eval.log_picks(pick_lists.ORACLE_BUYS, buys[:3])    # what the email shows
        return (generate_oracle_html(acct, sells, holds, buys, held_back) + margin_section(data) + rubber_band_section()
                + momentum_shadow_section())
    except Exception as e:
        _oracle_log.error("Fatal failure running AETHER Oracle advisory", exc_info=True)
        return f"<div style='color:#ff7b72; padding:20px; border:1px solid #f85149; background:#1c1313;'>AETHER Oracle Advisory failed to run today: {e}</div>"

if __name__ == "__main__":
    _oracle_log.info("[Oracle] Running standalone advisory audit...")
    html = run_oracle_advisory()
    _oracle_log.info(f"[Oracle] Generated HTML. Sample output len: {len(html)}")
