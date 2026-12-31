"""
AETHER Web Dashboard — FastAPI server.

Usage:
    python server.py            # foreground (dev mode, auto-reload)
    python server.py start      # daemonize (background process)
    python server.py stop       # stop the background process
    python server.py restart    # stop + start
    python server.py status     # show running/stopped + port
    python server.py upgrade    # git pull + restart

Dashboard: http://localhost:8888  (port configurable via config.json web.port)
API docs:  http://localhost:8888/docs
"""

import argparse
import asyncio
import ctypes
import datetime
import base64
import shutil
import uuid
import tempfile
import hashlib
import hmac
import html as _html_mod
import json
import os
import re
import requests
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from fastapi import Body, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from config import CFG
from external_intel import dedup_rd_topics
import data_api
import oceanview_api
from aether import dev_progress
import uvicorn
import ai_portfolio_game
import ai_client
import watchdog
import sell_eval
from aether import stock_compare
import aether.option_pricing as op
from aether import etrade
from aether import notify
from aether_logger import get_logger

# ── Paths ─────────────────────────────────────────────────────────────────────

_DIR     = Path(__file__).resolve().parent
_PID     = _DIR / "Data" / "webserver.pid"
_LOG     = _DIR / "Data" / "webserver.log"
_PYTHON  = sys.executable
_log     = get_logger("server")

_TOKEN_TTL = 12 * 3600   # session token lifetime (seconds)

# ── Config (lazy import to avoid import-time side effects in CLI mode) ────────

def _cfg():
    return CFG


# ── Session token (HMAC-signed, JWT-like; no external deps) ────────────────────

def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(user: str, secret: str, ttl: int = _TOKEN_TTL) -> str:
    body = _b64(json.dumps({"u": user, "exp": int(time.time()) + ttl}).encode())
    sig = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_token(token: str, secret: str) -> str | None:
    """Return the username if the token is valid and unexpired, else None."""
    if not token or not secret:
        return None
    try:
        body, sig = token.split(".", 1)
        expected = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(_b64d(body))
        if payload.get("exp", 0) < time.time():
            return None
        return payload.get("u")
    except Exception:
        return None


def check_credentials(username: str, password: str, admins: list) -> bool:
    """Constant-time-ish credential check against the configured admin list."""
    ok = False
    for a in admins:
        u_match = hmac.compare_digest(str(a.get("user", "")), username)
        p_match = hmac.compare_digest(str(a.get("pass", "")), password)
        if u_match and p_match:
            ok = True
    return ok


# ── FastAPI application ───────────────────────────────────────────────────────

def create_app():
    _log = get_logger("server")

    # Signing secret: configured value survives restarts; otherwise ephemeral.
    _secret = _cfg().web_secret or secrets.token_hex(32)
    if not _cfg().web_secret:
        _log.warning("[AETHER] No web.secret configured -- using an ephemeral signing "
                     "secret (admin sessions won't survive a restart).")

    app = FastAPI(title="AETHER Dashboard", version="1.0")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:8888", "http://127.0.0.1:8888",
                        "http://localhost:3000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ── Static files ──────────────────────────────────────────────────────────

    @app.middleware("http")
    async def _revalidate_dashboard_assets(request, call_next):
        """Force the browser to revalidate the dashboard HTML/JS/CSS on every load
        (ETag/Last-Modified still yield 304s when unchanged). Without this, an edited
        app.js can be served from cache after a restart, leaving a tab stuck on
        'Loading…' because the old code lacks the new loader."""
        resp = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/static"):
            resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        return resp

    web_dir = _DIR / "web"
    if web_dir.exists():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    @app.get("/", include_in_schema=False)
    async def root():
        index = web_dir / "index.html"
        if index.exists():
            return FileResponse(str(index))
        return JSONResponse({"status": "AETHER API running", "docs": "/docs"})

    @app.get("/plan/intc", include_in_schema=False)
    async def intc_plan(authorization: str = Header(default="")):
        # Personal, printable income/protection plan. Lives in Data/ (gitignored, private),
        # so the page is served on demand and 404s cleanly on any checkout that lacks it.
        # Login required: the dashboard listens on the network (web.host 0.0.0.0).
        _require_admin(authorization)
        plan = _DIR / "Data" / "INTC_Income_Plan.html"
        if plan.exists():
            return FileResponse(str(plan))
        raise HTTPException(status_code=404, detail="Data/INTC_Income_Plan.html not found")

    # ── Health ────────────────────────────────────────────────────────────────

    @app.get("/api/health")
    async def health():
        return data_api.get_system_health()

    @app.get("/api/docs")
    async def get_docs():
        ref_path = _DIR / "AETHER_REFERENCE.md"
        if ref_path.exists():
            with open(ref_path, encoding="utf-8") as f:
                return {"markdown": f.read()}
        raise HTTPException(status_code=404, detail="AETHER_REFERENCE.md not found")

    @app.get("/api/roadmap")
    async def get_roadmap():
        roadmap_path = _DIR / "plans" / "roadmap.md"
        if roadmap_path.exists():
            with open(roadmap_path, encoding="utf-8") as f:
                return {"markdown": f.read()}
        raise HTTPException(status_code=404, detail="plans/roadmap.md not found")

    @app.get("/api/dev/project-model")
    def get_project_model():
        """Development > Project Model: R&D #78 progress plus live code metrics."""
        try:
            return dev_progress.project_model(_DIR)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="plans/aether-services-progress.json not found")

    @app.get("/api/intel-ideas")
    def get_intel_ideas():
        cache_path = _DIR / "Data" / "intel_ideas_cache.json"
        if not cache_path.exists():
            return {"ideas": []}
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                records = json.load(f)
            raw = ((r.get("intel") or {}).get("rd_topics", []) for r in records)
            return {"ideas": dedup_rd_topics(raw)}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to read intel ideas cache: {e}")

    @app.get("/api/wiki")
    async def get_wiki():
        wiki_path = _DIR / "Data" / "wiki.json"
        if wiki_path.exists():
            with open(wiki_path, encoding="utf-8") as f:
                return json.load(f)
        raise HTTPException(status_code=404, detail="Data/wiki.json not found")

    # ── Portfolio ─────────────────────────────────────────────────────────────

    @app.get("/api/portfolio")
    async def portfolio():
        return data_api.read_portfolio()

    @app.get("/api/portfolio/options")
    async def portfolio_options():
        try:
            return data_api.read_written_calls()
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/options/adviser")
    async def options_adviser_endpoint(symbol: str = Query(..., description="Target stock ticker")):
        try:
            symbol = symbol.strip().upper()
            # Fetch the current price of the underlying from our active portfolio or cache
            portfolio_data = data_api.read_portfolio()
            positions = portfolio_data.get("positions", {})
            spot = None
            if symbol in positions:
                spot = positions[symbol].get("price") or positions[symbol].get("cost")
            if not spot:
                spot = _price_cache.get(symbol, {}).get("price", 100.0)
            
            # Synthesize modeled call chain (30-day expiry, modeled 30% vol)
            today = datetime.date.today()
            expiry = today + datetime.timedelta(days=30)
            quotes = op.synthesize_chain(spot, expiry, today, 0.30)
            recommendations = []
            for q in quotes:
                if q.option_type == "CALL" and q.strike > spot:
                    recommendations.append({
                        "strike": q.strike,
                        "premium": q.mid,
                        "delta": q.delta,
                        "expiry": expiry.strftime("%Y-%m-%d"),
                        "roi_percentage": round((q.mid / spot) * 100, 2)
                    })
            # Sort by strike ascending (closest to spot first)
            recommendations.sort(key=lambda x: x["strike"])
            return {
                "symbol": symbol,
                "underlying_price": spot,
                "recommendations": recommendations[:3] # Top 3 recommended covered calls
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # ── Live prices ───────────────────────────────────────────────────────────

    _price_cache: dict = {}
    _price_ts: float   = 0.0

    @app.get("/api/prices")
    async def prices(symbols: str = Query(..., description="Comma-separated tickers")):
        nonlocal _price_ts
        sym_list = [s.strip().upper() for s in symbols.split(",") if s.strip()]
        now = time.monotonic()
        # Serve from cache if <60s old
        cached_all = all(s in _price_cache for s in sym_list)
        if cached_all and now - _price_ts < 60:
            return {s: _price_cache[s] for s in sym_list}
        # Fetch live (blocking call — run in thread to avoid blocking event loop)
        loop = asyncio.get_running_loop()
        try:
            fresh = await loop.run_in_executor(None, ai_portfolio_game.get_live_prices, sym_list)
            _price_cache.update(fresh)
            _price_ts = now
        except Exception:
            fresh = {}
        return {s: _price_cache.get(s, 0) for s in sym_list}

    # ── Wiki Config Hook ──────────────────────────────────────────────────────

    @app.get("/api/wiki/config")
    async def wiki_config():
        return {
            "DEFENSIVE": ai_portfolio_game.get_strategy_rules("DEFENSIVE"),
            "BALANCED": ai_portfolio_game.get_strategy_rules("BALANCED"),
            "AGGRESSIVE": ai_portfolio_game.get_strategy_rules("AGGRESSIVE")
        }

    # ── Picks ─────────────────────────────────────────────────────────────────

    @app.get("/api/picks")
    async def picks():
        return data_api.read_picks()

    # ── Replacements ──────────────────────────────────────────────────────────

    @app.get("/api/replacements")
    async def replacements():
        return data_api.read_replacements()

    # ── A-Reserves ────────────────────────────────────────────────────────────

    @app.get("/api/reserves")
    async def reserves():
        return data_api.read_reserves()

    @app.get("/api/markers")
    async def markers():
        return data_api.read_markers()

    @app.get("/api/momentum-paper")
    async def momentum_paper():
        return data_api.read_momentum_paper()

    @app.get("/api/ai_buildout")
    async def ai_buildout(theme: str = Query("ai_buildout")):
        return data_api.read_ai_buildout(theme)

    # ── Accounts (2 real + 1 game) ──────────────────────────────────────────────

    @app.get("/api/oceanview/summary")
    async def oceanview_summary(symbol: str = Query("", description="default: the position-watch config's symbol"),
                                authorization: str = Header(default="")):
        """The OceanView tab: position-watch's report (read-only, no journal write), the
        journal and RETRO, lots, the vest/ESPP calendar and study results. Private: login."""
        _require_admin(authorization)
        sym = symbol.strip().upper()
        if sym and not re.fullmatch(r"[A-Z.]{1,6}", sym):     # it becomes part of private file names
            raise HTTPException(status_code=400, detail="symbol must be 1-6 letters")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, oceanview_api.summary, sym or None)

    @app.get("/api/accounts")
    async def accounts(authorization: str = Header(default="")):
        _require_admin(authorization)          # real broker accounts: login required
        return data_api.read_accounts()

    # ── Requalify — live AI position analysis ────────────────────────────────

    _rq_store: dict = {}
    _rq_lock = threading.Lock()
    _RQ_TTL = 600
    _RQ_P1_TOKENS = 300
    _RQ_P2_TOKENS = 350

    def _rq_evict():
        now = time.time()
        with _rq_lock:
            stale = [k for k, v in _rq_store.items() if now - v["ts"] > _RQ_TTL]
            for k in stale:
                del _rq_store[k]

    @app.post("/api/requalify")
    async def requalify(
        body: dict = Body(...),
        authorization: str = Header(default=""),
    ):
        _require_admin(authorization)          # live Chaikin, E*TRADE quotes and the strong AI tier
        """Phase 1: fetch live factors + run AI on factors only.
        Spawns a background thread for Phase 2 (news enrichment)."""
        symbol = (body.get("symbol") or "").upper().strip()
        cost   = body.get("cost")   # float or None
        if not symbol:
            return {"error": "symbol required"}

        loop = asyncio.get_running_loop()

        rq_data = await loop.run_in_executor(None, lambda: data_api.requalify_symbol(symbol, cost))
        factors = rq_data.get("factors", {})
        regime  = rq_data.get("regime", "Unknown")

        recommendation = rationale = risk = confidence = ""
        provider = None
        if ai_client.primary():
            try:
                prompt_path = _DIR / "prompts" / "requalify.md"
                system_prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else ""
                user_prompt   = data_api.build_requalify_prompt(symbol, factors, cost, regime)
                raw = await loop.run_in_executor(
                    None,
                    lambda: ai_client.evaluate(system_prompt, user_prompt, max_tokens=_RQ_P1_TOKENS, tier="strong")
                )
                m = re.search(r'\{.*\}', raw, re.DOTALL)
                if m:
                    parsed = json.loads(m.group())
                    recommendation = parsed.get("recommendation", "")
                    rationale      = parsed.get("rationale", "")
                    risk           = parsed.get("risk", "")
                    confidence     = parsed.get("confidence", "")
                provider = ai_client.primary()
            except Exception as _ai_err:
                _log.warning("Requalify AI Phase 1 failed", extra={"error": str(_ai_err)})

        verdict = verdict_note = ""
        if factors.get("det_action") and cost:
            try:
                ctx = {
                    "symbol": symbol,
                    "action": factors["det_action"],
                    "reason": factors.get("det_reason", ""),
                    "cost":   cost,
                    "price":  factors.get("price", 0),
                    "pnl_pct": round((factors.get("price", 0) - cost) / cost * 100, 2) if cost else 0,
                    "s10":    factors.get("s10", 0),
                    "l60":    factors.get("l60", 0),
                    "stop":   factors.get("stop"),
                    "sma50":  None,
                    "pgr":    factors.get("pgr", "N"),
                    "patterns": factors.get("patterns", ""),
                }
                ev = await loop.run_in_executor(None, lambda: sell_eval.evaluate_exit(ctx))
                verdict      = ev.get("verdict", "")
                verdict_note = ev.get("note", "")
            except Exception:
                pass

        # Register Phase 2 run
        run_id = f"rq_{symbol}_{int(time.time())}"
        with _rq_lock:
            _rq_store[run_id] = {"status": "pending", "ts": time.time()}
        _rq_evict()

        def _phase2():
            _deadline = time.time() + 90
            try:
                news = []
                try:
                    for query in [f'"{symbol}" stock news 2026', f'"{symbol}" earnings analyst 2026']:
                        if time.time() > _deadline:
                            break
                        r = requests.get(
                            "https://html.duckduckgo.com/html/",
                            params={"q": query},
                            headers={"User-Agent": "Mozilla/5.0"},
                            timeout=10,
                        )
                        if r.status_code == 200:
                            body = r.text[:200_000]
                            snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', body, re.DOTALL)
                            for s in snippets[:3]:
                                clean = re.sub(r'<[^>]+>', '', _html_mod.unescape(s)).strip()
                                if clean and len(clean) > 20:
                                    news.append(clean)
                        if len(news) >= 5:
                            break
                except Exception:
                    pass

                rec2 = rationale2 = risk2 = ""
                if ai_client.primary() and news:
                    try:
                        prompt_path2 = _DIR / "prompts" / "requalify.md"
                        sys2 = prompt_path2.read_text(encoding="utf-8") if prompt_path2.exists() else ""
                        usr2 = data_api.build_requalify_prompt(symbol, factors, cost, regime, news=news)
                        raw2 = ai_client.evaluate(sys2, usr2, max_tokens=_RQ_P2_TOKENS, tier="strong")
                        m2 = re.search(r'\{.*\}', raw2, re.DOTALL)
                        if m2:
                            p2 = json.loads(m2.group())
                            rec2       = p2.get("recommendation", "")
                            rationale2 = p2.get("rationale", "")
                            risk2      = p2.get("risk", "")
                    except Exception:
                        pass

                with _rq_lock:
                    _rq_store[run_id] = {
                        "status":         "done",
                        "ts":             time.time(),
                        "recommendation": rec2 or recommendation,
                        "rationale":      rationale2 or rationale,
                        "risk":           risk2 or risk,
                        "news":           news,
                    }
            except Exception as _e2:
                with _rq_lock:
                    _rq_store[run_id] = {
                        "status": "done", "ts": time.time(),
                        "recommendation": recommendation,
                        "rationale": rationale,
                        "risk": risk,
                        "news": [],
                        "error": str(_e2),
                    }

        threading.Thread(target=_phase2, daemon=True).start()

        return {
            "run_id":         run_id,
            "symbol":         symbol,
            "recommendation": recommendation,
            "rationale":      rationale,
            "risk":           risk,
            "confidence":     confidence,
            "verdict":        verdict,
            "verdict_note":   verdict_note,
            "factors":        factors,
            "news_pending":   True,
            "provider":       provider,
            "error":          rq_data.get("error"),
        }

    @app.get("/api/requalify/{run_id}")
    async def requalify_poll(run_id: str):
        with _rq_lock:
            entry = _rq_store.get(run_id)
        if not entry:
            return {"status": "not_found"}
        if entry["status"] == "pending":
            return {"status": "pending"}
        return {"status": "done", **{k: v for k, v in entry.items() if k not in ("status", "ts")}}

    # ── Multi-stock comparison ──────────────────────────────────────────────────

    @app.post("/api/compare")
    async def compare(body: dict = Body(...), authorization: str = Header(default="")):
        """Structured side-by-side comparison + deterministic ranking for a list of
        symbols. Pure data (no LLM) — the single source of truth any client (UI, chat,
        agent skill) summarizes. Body: {"symbols": ["TG","CC",...], "as_of"?: "YYYY-MM-DD",
        "summarize"?: bool}. With summarize=true, attaches an on-demand AI WHY narrative
        (quantitative factors only) under data["summary"], or a plain-language
        data["summary_error"] saying why it is unavailable."""
        symbols = [s.upper().strip() for s in (body.get("symbols") or []) if str(s).strip()]
        if not symbols:
            return {"error": "symbols required"}
        if body.get("summarize"):
            _require_admin(authorization)      # the AI summary spends the provider's quota
        as_of = body.get("as_of")
        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(None, stock_compare.compare_data, symbols, as_of)
        if body.get("summarize"):
            # Blocking network call — keep it off the event loop.
            summary, summary_error = await loop.run_in_executor(
                None, stock_compare.summarize_comparison, data)
            data["summary"] = summary
            data["summary_error"] = summary_error
        return data

    # ── History ───────────────────────────────────────────────────────────────

    @app.get("/api/history")
    async def history(
        limit:  int = Query(50,  ge=1, le=500),
        offset: int = Query(0,   ge=0),
    ):
        return data_api.read_history(limit=limit, offset=offset)

    @app.get("/api/history/equity-curve")
    async def equity_curve():
        return data_api.read_equity_curve()

    # ── Pipeline log ──────────────────────────────────────────────────────────

    @app.get("/api/pipeline/logs")
    async def pipeline_logs(lines: int = Query(100, ge=1, le=1000), authorization: str = Header(default="")):
        _require_admin(authorization)          # logs: machine paths, auth events, trade decisions
        return {"lines": data_api.read_log_tail(lines)}

    @app.get("/api/logs/aether")
    async def aether_log_txt(lines: int = Query(200, ge=1, le=2000), authorization: str = Header(default="")):
        """Last N lines from Data/logs/aether.log (plain text, newest-last). Login required."""
        _require_admin(authorization)

        p = _DIR / "Data" / "logs" / "aether.log"
        if not p.exists():
            return {"lines": []}
        try:
            all_lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            return {"lines": all_lines[-lines:]}
        except Exception as e:
            return {"lines": [], "error": str(e)}

    @app.get("/api/logs/aether/json")
    async def aether_log_json(lines: int = Query(200, ge=1, le=2000),
                              level: str = Query("", description="Filter by level: DEBUG INFO WARNING ERROR"),
                              authorization: str = Header(default="")):
        """Last N JSONL entries from Data/logs/aether.jsonl, optionally filtered by level. Login required."""
        _require_admin(authorization)


        p = _DIR / "Data" / "logs" / "aether.jsonl"
        if not p.exists():
            return {"entries": []}
        try:
            raw = p.read_text(encoding="utf-8", errors="replace").splitlines()
            entries = []
            for line in raw:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if level and obj.get("level", "").upper() != level.upper():
                        continue
                    entries.append(obj)
                except Exception:
                    continue
            return {"entries": entries[-lines:]}
        except Exception as e:
            return {"entries": [], "error": str(e)}

    # ── Research sheet (full screener output) ─────────────────────────────────

    @app.get("/api/research")
    async def research():
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, data_api.read_research)

    # ── Symbol detail (all-in-one for the symbol modal) ──────────────────────

    @app.get("/api/symbol/{symbol}")
    async def symbol_detail(symbol: str):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, data_api.read_symbol, symbol)

    # ── Level backtest (support/resistance accuracy) ──────────────────────────

    @app.get("/api/backtest")
    async def backtest(symbol: str = Query(..., min_length=1, max_length=8),
                       horizon: int = Query(20, ge=5, le=60)):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, data_api.read_backtest, symbol, horizon)

    # ── AI Chat ───────────────────────────────────────────────────────────────

    @app.post("/api/chat")
    async def chat_endpoint(
        messages: list = Body(...),
        authorization: str = Header(default=""),
    ):
        """Multi-turn chat with the configured AI provider, augmented with live
        AETHER context (portfolio state, regime, top picks, OHLCV freshness).
        messages: [{role: user|assistant, content: str}]"""
        _require_admin(authorization)          # it spends the AI provider's quota: login required
        if not ai_client.primary():
            return {"reply": "No AI provider configured. Enable one in config.json under ai.providers.", "provider": None}

        # Sanitise incoming history: allow only known roles with string content.
        # Strips role=system injections that could override our system prompt.
        VALID_ROLES = {"user", "assistant"}
        messages = [m for m in messages
                    if isinstance(m, dict) and m.get("role") in VALID_ROLES
                    and isinstance(m.get("content"), str)][:50]  # cap history length

        # Detect uppercase ticker candidates in the last user message BEFORE
        # building context — this gates the 9-second read_research() cold load.
        last_user = next(
            (m["content"] for m in reversed(messages) if m.get("role") == "user"), ""
        )
        raw_candidates = re.findall(r'\b[A-Z]{2,5}\b', last_user)
        # Compare intent: an explicit "compare / vs / versus / side by side" cue, or a
        # ticker-adjacent "A or B" (kept tight so "buy or sell AAPL" does NOT match).
        # When present with >=2 known tickers we render the shared ranked comparison block
        # (relaxing the per-symbol [:3] cap) instead of independent per-symbol lines.
        _lc = last_user.lower()
        compare_intent = any(cue in _lc for cue in
                             ("compare", " vs ", " vs.", "versus", "compared to",
                              "side by side", "side-by-side")) \
            or bool(re.search(r'\b[A-Z]{2,5}\s+or\s+[A-Z]{2,5}\b', last_user))

        def _build_context():
            """Build the system prompt. Runs in a thread via run_in_executor so
            it does not block the event loop while loading OHLCV data."""
            try:
                pf = data_api.read_portfolio()
                health = data_api.get_system_health()
                picks_d = data_api.read_picks()
                positions_str = ", ".join(
                    f"{p['symbol']} (status: held)"
                    for p in pf.get("positions", [])
                ) or "none"
                top_picks = ", ".join(
                    p.get("Symbol", "") for p in picks_d.get("picks", [])[:5]
                ) or "none"

                symbol_context = ""
                if raw_candidates:
                    try:
                        research_rows = {r["symbol"]: r
                                         for r in data_api.read_research().get("rows", [])}
                        # Compare intent: up to 6 tickers ranked side-by-side; else the
                        # usual per-symbol lines capped at 3.
                        cap = 6 if compare_intent else 3
                        mentioned = [w for w in raw_candidates if w in research_rows][:cap]
                        if compare_intent and len(mentioned) >= 2:
                            cmp = stock_compare.compare_data(mentioned)
                            block = stock_compare.render_for_summary(cmp)
                            symbol_context = (
                                "\nThe user is COMPARING these symbols. Live AETHER "
                                "comparison data (deterministic engine — the single source "
                                "of truth):\n" + block +
                                "\n\nUsing ONLY those factors, write a side-by-side read, then "
                                "the ranking with a single top pick, then a one-line WHY per "
                                "symbol grounded in its actual factors, and end with the key "
                                "caveat. Honor the stale_warning if set (treat stop/target/R:R "
                                "as approximate). Capital preservation comes first. Keep it "
                                "plaintext (no markdown tables)."
                            )
                        elif mentioned:
                            lines = [
                                f"  {sym}: PGR={r.get('pgr','?')} S10={r.get('s10','?')} "
                                f"L60={r.get('l60','?')} Combined={r.get('combined','?')} "
                                f"Status={r.get('status','?')} Setup={'YES' if r.get('setup') else 'no'} "
                                f"Price=${r.get('price','?')} Stop=${r.get('stop','?')}({r.get('stop_source','?')}) "
                                f"Target=${r.get('target','?')} WinPct={r.get('win_pct','?')}% "
                                f"MoneyFlow={r.get('money_flow','?')} Patterns={r.get('patterns','?') or 'none'}"
                                for sym in mentioned
                                for r in [research_rows[sym]]
                            ]
                            symbol_context = "\nLive AETHER data for mentioned symbols:\n" + "\n".join(lines)
                    except Exception as _sym_err:
                        _log.warning("Symbol context build failed", extra={"error": str(_sym_err)})

                index_context = ""
                try:
                    research_rows = data_api.read_research().get("rows", [])
                    index_details = []
                    for r in research_rows:
                        sym = r.get("symbol")
                        if sym in ("SPY", "QQQ", "DIA"):
                            close = r.get("price", "?")
                            change = r.get("change_pct", "?") or r.get("change_percent", "?")
                            pgr = r.get("pgr", "?")
                            index_details.append(
                                f"    {sym}: Close=${close} | DayChange={change}% | PGR={pgr}"
                            )
                    if index_details:
                        index_context = "\n  Major Market Index Status Today:\n" + "\n".join(index_details)
                except Exception as _idx_err:
                    _log.warning("Index context build failed", extra={"error": str(_idx_err)})

                skill_context = ""
                try:
                    skill_file = _DIR / ".gemini" / "skills" / "aether-copilot" / "SKILL.md"
                    if skill_file.exists():
                        skill_context = f"\nActive Copilot Skill Rules:\n{skill_file.read_text(encoding='utf-8')[:12000]}\n"
                    
                    ref_dir = _DIR / ".gemini" / "skills" / "aether-copilot" / "references"
                    if ref_dir.exists():
                        ref_texts = []
                        for ref_file in ref_dir.glob("*.md"):
                            ref_texts.append(f"--- Reference: {ref_file.name} ---\n{ref_file.read_text(encoding='utf-8')[:2000]}")
                        if ref_texts:
                            skill_context += "\nActive Reference Strategies:\n" + "\n".join(ref_texts)
                except Exception as _sk_err:
                    _log.warning("Skill context build failed", extra={"error": str(_sk_err)})

                return (
                    "You are AETHER, an expert quantitative trading assistant embedded in a live portfolio dashboard.\n"
                    "IMPORTANT: All the data you need is provided below in this system prompt. "
                    "Never say you cannot access real-time data — you already have it. "
                    "Answer from the data provided; do not suggest the user check external sites.\n\n"
                    "CRITICAL: Whenever the user asks ANY question about today's market performance (e.g. 'What happened today with market?'), "
                    "you MUST first inspect 'Major Market Index Status Today' below and answer ONLY from those actual figures. "
                    "Lead with the real daily closes and percentage changes given there, rather than generalizing from the "
                    "intermediate-term macro regime label. Never invent index levels, percentages, or symbol events that are "
                    "not present in the data below.\n"
                    "Do NOT give generic textbook lists (like geopolitical tensions, interest rate hikes, or unemployment data). "
                    "Instead, perform a specific, data-driven technical read of the figures provided:\n"
                    "  - State today's actual index closing performance from the data below.\n"
                    "  - Relate it to the current macro regime label and the portfolio's positions/actions shown below "
                    "(only reference trades or stop/target events that actually appear in the portfolio state).\n"
                    "  - If the requested figures are not present in the data below, say so plainly instead of estimating.\n\n"
                    f"Major Market Index Status Today:\n"
                    f"{index_context or '    (index data unavailable — do not state specific index levels or percentages)'}\n\n"
                    f"Portfolio state:\n"
                    f"  Profile: {pf.get('profile','?')} | Equity: ${pf.get('equity',0):,.2f} "
                    f"| Cash: ${pf.get('balance',0):,.2f} | Return: {pf.get('return_pct',0):+.2f}%\n"
                    f"  Open positions: {positions_str}\n"
                    f"  Market regime: {health.get('market_regime', picks_d.get('market_regime','?'))}\n"
                    f"  Top screener picks today: {top_picks}\n"
                    f"  Data fresh: {'yes' if health.get('data_fresh') else 'NO — stale'}\n\n"
                    f"{skill_context}"
                    f"{symbol_context}\n\n"
                    "Rules: hard ATR stop > soft momentum signal > winner-protection "
                    "(Flower Protection — never sell a winner above its 50-DMA on a momentum dip). "
                    "Capital preservation is the absolute priority. Answer concisely."
                )
            except Exception as _ctx_err:
                _log.error("Chat context build failed", extra={"error": str(_ctx_err)}, exc_info=True)
                return "You are AETHER, a quantitative trading assistant. Live portfolio data is currently unavailable."

        # Build context in executor (off the event loop), then call AI with
        # the full system prompt. read_research() is cached 60s so only the
        # first ticker-bearing message per minute pays the OHLCV load cost.
        loop = asyncio.get_running_loop()
        system = await loop.run_in_executor(None, _build_context)
        try:
            reply, answered = await loop.run_in_executor(
                None, lambda: ai_client.chat_with_provider(messages, system=system, max_tokens=800,
                                                           tier="strong")
            )
        except Exception as e:
            tried = ", ".join(ai_client.provider_chain(tier="strong"))
            _log.warning("ai_client.chat() failed on every provider",
                         extra={"providers": tried, "msg_count": len(messages), "error": str(e)})
            return {"reply": f"No AI provider answered (tried: {tried or 'none configured'}; "
                             f"last error: {type(e).__name__}). Check the provider keys and config.",
                    "provider": None}
        return {"reply": reply, "provider": answered}

    # ── Selector scorecard (backtracked) ──────────────────────────────────────

    @app.get("/api/scorecard")
    async def scorecard(horizon: int = Query(10, ge=1, le=60)):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, data_api.read_scorecard, horizon)

    # ── Run pipeline (protected) ──────────────────────────────────────────────

    _pipeline_proc: list = []   # mutable container for the running subprocess

    def _require_admin(authorization: str) -> str:
        """Fail-closed admin gate. Requires a valid Bearer session token.
        Returns the admin username, or raises 401."""
        token = ""
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        user = verify_token(token, _secret)
        if not user:
            raise HTTPException(status_code=401, detail="Admin authentication required")
        return user

    # ── Auth ──────────────────────────────────────────────────────────────────

    @app.post("/api/login")
    async def login(username: str = Body(...), password: str = Body(...)):
        cfg = _cfg()
        if not cfg.web_admins:
            raise HTTPException(status_code=403,
                                detail="Admin login disabled: configure web.admins in config.json.")
        if not check_credentials(username, password, cfg.web_admins):
            raise HTTPException(status_code=401, detail="Invalid username or password")
        return {"token": make_token(username, _secret), "user": username, "expires_in": _TOKEN_TTL}

    @app.get("/api/whoami")
    async def whoami(authorization: str = Header(default="")):
        token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
        user = verify_token(token, _secret)
        return {"authenticated": bool(user), "user": user}

    @app.post("/api/pipeline/run")
    async def run_pipeline(authorization: str = Header(default="")):
        _require_admin(authorization)
        lock = _DIR / "Data" / "pipeline.lock"
        if lock.exists():
            return {"status": "already_running", "message": "Pipeline is already running"}
        try:
            proc = subprocess.Popen(
                [_PYTHON, str(_DIR / "autonomous_pipeline.py")],
                cwd=str(_DIR),
            )
            _pipeline_proc.clear()
            _pipeline_proc.append(proc)
            return {"status": "started", "pid": proc.pid}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    # ── Scheduled tasks ───────────────────────────────────────────────────────

    @app.get("/api/tasks")
    async def tasks():
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, data_api.read_scheduled_tasks)
        return {"tasks": result}

    @app.get("/api/tasks/manual")
    async def manual_tasks():
        return {"tasks": data_api.read_manual_tasks()}

    # In-memory run registry: run_id -> {log_path, pid, done}
    _runs: dict = {}
    _runs_lock = threading.Lock()

    @app.post("/api/tasks/run")
    async def run_task(
        task_id: str = Body(...),
        input_value: str = Body(default=""),
        authorization: str = Header(default=""),
    ):
        registry = {t["id"]: t for t in data_api.MANUAL_TASKS}
        task = registry.get(task_id)
        if not task:
            raise HTTPException(status_code=404, detail=f"Unknown task: {task_id}")
        if task.get("admin_only"):
            _require_admin(authorization)
        script = _DIR / task["script"]
        if not script.exists():
            raise HTTPException(status_code=404, detail=f"Script not found: {task['script']}")
        args = list(task.get("args", []))
        inp = task.get("input")
        if inp:
            raw_val = input_value.strip() if input_value.strip() else (inp.get("default") or "")
            if not raw_val:
                return {"status": "error", "message": "Input value required."}
            named_arg = inp.get("arg")          # e.g. "--date"
            pos_arg   = inp.get("arg_position") # e.g. 0
            if named_arg:
                # Named: insert --date VALUE (do NOT uppercase dates/paths)
                args += [named_arg, raw_val]
            else:
                val = raw_val.upper()
                args.insert(pos_arg if pos_arg is not None else len(args), val)
        run_id = str(uuid.uuid4())[:8]
        log_dir = _DIR / "Data" / "task_runs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{run_id}.log"
        try:
            with open(log_path, "w", encoding="utf-8") as lf:
                proc = subprocess.Popen(
                    [_PYTHON, str(script)] + args,
                    stdout=lf, stderr=subprocess.STDOUT,
                    cwd=str(_DIR),
                    # Force UTF-8 so a task's non-ASCII output can't crash the streamed
                    # cp1252 log on Windows (the log file itself is opened utf-8).
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                )
            with _runs_lock:
                _runs[run_id] = {"log": log_path, "pid": proc.pid, "proc": proc,
                                 "admin_only": bool(task.get("admin_only"))}
            return {"status": "started", "pid": proc.pid, "run_id": run_id,
                    "task_id": task_id, "label": task["label"]}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    @app.get("/api/tasks/output/{run_id}")
    async def task_output(run_id: str, offset: int = Query(0, ge=0), authorization: str = Header(default="")):
        """Stream lines from a task's log file starting at byte `offset`.
        Returns {lines, offset, done} so the client can poll incrementally.
        An admin-only task's output needs the login too: it can hold private numbers, and
        the run id alone was enough to read it."""
        with _runs_lock:
            run = _runs.get(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        if run.get("admin_only", True):
            _require_admin(authorization)
        log_path = run["log"]
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(offset)
                chunk = f.read(32768)   # max 32 KB per poll
                new_offset = f.tell()
        except FileNotFoundError:
            chunk, new_offset = "", offset
        proc = run["proc"]
        done = proc.poll() is not None
        return {"lines": chunk, "offset": new_offset, "done": done,
                "exit_code": proc.returncode if done else None}

    @app.post("/api/tasks/heal")
    async def heal_tasks(authorization: str = Header(default="")):
        _require_admin(authorization)
        loop = asyncio.get_running_loop()
        def _heal():
            watchdog.heal_tasks([], force=True)
        await loop.run_in_executor(None, _heal)
        return {"status": "healed"}

    @app.post("/api/etrade/reauth")
    async def etrade_reauth(
        bootstrap: bool = Body(default=False, embed=True),
        authorization: str = Header(default=""),
    ):
        """Human-initiated E*TRADE re-authentication (the "one magic button" HTTP front door).

        Launches the SAME `etrade-login` CLI as a subprocess — it opens a real browser and can
        take minutes, so it MUST NOT run inline in the request thread — tracked in the existing
        _runs registry and polled through the shared GET /api/tasks/output/{run_id}. bootstrap
        forces a headed browser for the rare one-time OTP that re-seeds device trust. Admin-only;
        the automated anti-ban breaker still governs any headless path this ultimately drives.
        """
        _require_admin(authorization)
        run_id = str(uuid.uuid4())[:8]
        log_dir = _DIR / "Data" / "task_runs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"etrade_reauth_{run_id}.log"
        cmd = [_PYTHON, __file__, "etrade-login"]
        if bootstrap:
            cmd.append("--bootstrap")
        try:
            with open(log_path, "w", encoding="utf-8") as lf:
                proc = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, cwd=str(_DIR))
            with _runs_lock:
                _runs[run_id] = {"log": log_path, "pid": proc.pid, "proc": proc, "admin_only": True}
            return {"status": "started", "pid": proc.pid, "run_id": run_id,
                    "bootstrap": bootstrap, "label": "E*TRADE re-authenticate"}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    @app.get("/api/etrade/status")
    async def etrade_status(probe: bool = True, authorization: str = Header(default="")):
        """Read-only E*TRADE auth state — the broker-confirmed view (probe=true, the default).

        Delegates to etrade.auth_status(). probe=true runs the ban-free local->refresh->probe
        ladder (at most a renew + one authenticated GET, never a browser), so it runs in a worker
        thread to keep the event loop free; ?probe=false is the instant pure-local view.
        Admin-only: a probe touches the broker."""
        _require_admin(authorization)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, lambda: etrade.auth_status("production", probe=probe))

    @app.post("/api/etrade/scheduled-reauth")
    async def etrade_scheduled_reauth(authorization: str = Header(default="")):
        """Trigger the automated (unattended) re-auth door — the web "+" button.

        Distinct from POST /api/etrade/reauth (the HEADED human door that spawns the browser
        CLI): this drives etrade.scheduled_reauth(), which is renew-FIRST (pure HTTP, returns in
        <1s in the common case) and only opens a headless browser AT MOST once, gated by the
        trust marker + circuit breaker + a non-blocking single-flight lock. Runs in a worker
        thread so the rare overnight mint can't block the event loop; the single-flight lock means
        a concurrent lazy/scheduled mint returns reason='in_progress' rather than a 2nd browser.
        Admin-only."""
        _require_admin(authorization)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, lambda: etrade.scheduled_reauth("production"))

    return app


# ── CLI lifecycle management ──────────────────────────────────────────────────

def _read_pid() -> int | None:
    try:
        return int(_PID.read_text().strip())
    except Exception:
        return None


def _is_running(pid: int) -> bool:
    """Cross-platform liveness check.

    On Windows, os.kill(pid, 0) TERMINATES the process (there is no signal-0
    probe — it falls through to TerminateProcess), so we must use OpenProcess.
    """
    if sys.platform == "win32":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ProcessLookupError):
            return False


def cmd_start():
    pid = _read_pid()
    if pid and _is_running(pid):
        _log.info(f"Already running (pid {pid}).")
        return
    cfg = _cfg()
    port = cfg.web_port
    host = cfg.web_host
    log_f = open(_LOG, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [_PYTHON, __file__, "serve", "--port", str(port), "--host", host],
        cwd=str(_DIR),
        stdout=log_f, stderr=log_f,
        start_new_session=True,
    )
    _PID.write_text(str(proc.pid))
    time.sleep(1.5)
    if _is_running(proc.pid):
        _log.info(f"Started AETHER Dashboard (pid {proc.pid}) -> http://{host}:{port}")
    else:
        _log.info("Failed to start. Check Data/webserver.log.")


def cmd_stop():
    pid = _read_pid()
    if not pid:
        _log.info("Not running (no PID file).")
        return
    if not _is_running(pid):
        _PID.unlink(missing_ok=True)
        _log.info("Not running (stale PID removed).")
        return
    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(10):
            time.sleep(0.5)
            if not _is_running(pid):
                break
        _PID.unlink(missing_ok=True)
        _log.info(f"Stopped (pid {pid}).")
    except Exception as e:
        _log.warning(f"Error stopping: {e}")


def cmd_status():
    pid = _read_pid()
    cfg = _cfg()
    if pid and _is_running(pid):
        _log.info(f"Running  pid={pid}  http://{cfg.web_host}:{cfg.web_port}")
    else:
        _log.info(f"Stopped  (port {cfg.web_port})")


def cmd_restart():
    cmd_stop()
    time.sleep(0.5)
    cmd_start()


def cmd_upgrade():
    _log.info("Pulling latest code...")
    subprocess.run(["git", "pull"], cwd=str(_DIR), check=True)
    cmd_restart()


def _write_commit_stamp():
    """Stamp the git HEAD at server start so health checks can detect stale processes."""
    try:
        head = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"],
                                        cwd=str(_DIR), text=True, timeout=3).strip()
        (_DIR / "Data" / "server_commit.txt").write_text(head)
    except Exception:
        pass


def cmd_serve(host: str, port: int):
    """Run uvicorn in-process (called by cmd_start subprocess)."""
    _write_commit_stamp()
    app = create_app()
    uvicorn.run(app, host=host, port=port, log_level="info")


def cmd_regen_secret():
    """Generate a fresh web.secret in config.json and restart if running.
    Invalidates all existing admin sessions (everyone must log in again)."""
    cfg_path = _DIR / "config.json"
    if not cfg_path.exists():
        _log.info("config.json not found — create it from config.json.example first.")
        return

    # Backup before writing (Data/Backup is gitignored)
    (_DIR / "Data" / "Backup").mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = _DIR / "Data" / "Backup" / f"config_{ts}.json"
    shutil.copy2(cfg_path, bak)

    cfg = json.loads(cfg_path.read_text())
    web = cfg.get("web") or {}
    web["secret"] = secrets.token_hex(32)
    cfg["web"] = web
    tmp = str(cfg_path) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, cfg_path)

    _log.info(f"New web.secret written (64 chars). Backup: {bak}")
    _log.info("All existing admin sessions are now invalid.")
    pid = _read_pid()
    if pid and _is_running(pid):
        _log.info("Server is running -> restarting to apply...")
        cmd_restart()
    else:
        _log.info("Start the server for it to take effect: python server.py start")


def cmd_etrade_login(bootstrap: bool = False) -> None:
    """Human-initiated E*TRADE re-auth via the persistent-profile engine — the CLI front door
    for the "one magic button" (also the entry point POST /api/etrade/reauth shells out to, so
    there is exactly one execution path). Replaces the ad-hoc scripts/diagnostics/test_etrade.py
    as the real re-auth command. --bootstrap opens a headed browser for the rare one-time OTP
    that re-seeds device trust; without it the daily zero-touch path runs. Prints the JSON
    result and exits non-zero on failure so a caller / CI can detect it."""
    result = etrade.reauthenticate("production", bootstrap=bootstrap)
    _log.info("E*TRADE re-auth result: %s", json.dumps(result))
    raise SystemExit(0 if result.get("ok") else 1)


def cmd_etrade_reauth(scheduled: bool = False) -> None:
    """The AUTOMATED (unattended) daily E*TRADE re-auth door — what the Task Scheduler runs.

    Delegates to etrade.scheduled_reauth(), which is safe by construction: it renews first
    (no browser), opens the ONE allowed automated browser only while the persistent profile is
    trusted, and latches 'sms_required' the instant an OTP wall appears — so nothing here ever
    hammers the login or risks a ban. On a trust-lapse state (sms_required / unseeded) it fires
    the throttled email + desktop-push alert. The 'failed' streak alert is NOT fired here: it is
    centralized in the breaker/failure site (_maybe_alert_reauth_blocked), which alerts once the
    consecutive-failure count reaches the hard-block threshold — so EVERY door (lazy get_tokens,
    this scheduled path, the web button, the script) reports a failure streak identically instead
    of only this one. Prints the JSON result; exits 0 on ok (renewed or reauthed), 1 otherwise so
    the scheduler/CI can detect it. With --scheduled (the Task Scheduler run), ET weekends only
    renew. That case (reason 'weekend') exits 0, so the task doesn't show as failed on weekends."""
    result = etrade.scheduled_reauth("production", weekend_mint=not scheduled)
    _log.info("E*TRADE scheduled re-auth result: %s", json.dumps(result))
    if not result.get("ok") and result.get("reason") in {"sms_required", "unseeded"}:
        try:
            notify.send_reauth_alert("production", result["reason"])
        except Exception as e:
            _log.warning("E*TRADE re-auth alert failed: %s", e)
    raise SystemExit(0 if result.get("ok") or result.get("reason") == etrade.AuthReason.WEEKEND else 1)


def cmd_etrade_status(probe: bool = True) -> None:
    """Print the E*TRADE auth-state classifier (etrade.auth_status) as JSON — the script door.

    probe=True (default) runs the ban-free local->refresh->probe ladder for the broker-confirmed
    state; --no-probe is the instant pure-local view. Exits non-zero IFF a human must act
    (needs_manual_auth) so cron/CI can gate on 'does someone need to run the SMS bootstrap?' — a
    self-healing expiry stays exit 0."""
    result = etrade.auth_status("production", probe=probe)
    _log.info("E*TRADE auth status: %s", json.dumps(result))
    raise SystemExit(1 if result.get("needs_manual_auth") else 0)


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AETHER Dashboard server")
    parser.add_argument(
        "cmd", nargs="?", default="dev",
        choices=["start", "stop", "restart", "status", "upgrade",
                 "regen-secret", "serve", "etrade-login", "etrade-reauth",
                 "etrade-status", "dev"],
        help="start/stop/restart/status/upgrade the background server; "
             "regen-secret rotates web.secret in config.json; "
             "'serve' runs uvicorn in-process; 'etrade-login' re-authenticates E*TRADE "
             "(add --bootstrap for the one-time supervised OTP); 'etrade-reauth --scheduled' "
             "is the unattended daily door (renew-first, trusted-profile only, alerts on SMS); "
             "'etrade-status' prints the read-only auth state (add --no-probe for local-only); "
             "omit for foreground dev mode",
    )
    parser.add_argument("--port", type=int, help="Override configured port (serve/dev)")
    parser.add_argument("--host", help="Override configured host (serve/dev)")
    parser.add_argument("--bootstrap", action="store_true",
                        help="etrade-login: headed one-time OTP run to re-seed device trust")
    parser.add_argument("--scheduled", action="store_true",
                        help="etrade-reauth: run as the unattended scheduled daily re-auth")
    parser.add_argument("--no-probe", action="store_true",
                        help="etrade-status: skip the broker probe/renew — instant pure-local view")
    args = parser.parse_args()

    if args.cmd == "start":
        cmd_start()
    elif args.cmd == "stop":
        cmd_stop()
    elif args.cmd == "restart":
        cmd_restart()
    elif args.cmd == "status":
        cmd_status()
    elif args.cmd == "upgrade":
        cmd_upgrade()
    elif args.cmd == "regen-secret":
        cmd_regen_secret()
    elif args.cmd == "serve":
        cfg = _cfg()
        cmd_serve(args.host or cfg.web_host, args.port or cfg.web_port)
    elif args.cmd == "etrade-login":
        cmd_etrade_login(bootstrap=args.bootstrap)
    elif args.cmd == "etrade-reauth":
        cmd_etrade_reauth(scheduled=args.scheduled)
    elif args.cmd == "etrade-status":
        cmd_etrade_status(probe=not args.no_probe)
    else:
        # Default: foreground dev mode (auto-reload)
        cfg = _cfg()
        app = create_app()
        uvicorn.run(app, host=args.host or cfg.web_host,
                    port=args.port or cfg.web_port, log_level="info")
