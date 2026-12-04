import datetime
import json
import os
import re as _re
import sys
import threading
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pyetrade
import pyotp
import pytz
import requests
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright
from requests_oauthlib import OAuth1Session

from aether import notify, paths, trash
from aether.config import CFG
from aether.logger import get_logger
from aether.token_renewer import TokenRenewer as _TokenRenewer


_log = get_logger("aether.etrade")


class SmsRequired(Exception):
    """Raised when an AUTOMATED (headless) re-auth reaches E*TRADE's SMS/OTP wall.

    Device-trust has lapsed, so E*TRADE demands a one-time SMS code no code can supply. This
    is NOT a failure/ban condition — the browser and login worked, trust merely expired — so
    the automated door (scheduled_reauth) catches it to latch the profile 'sms_required' and
    alert a human, WITHOUT escalating the anti-ban circuit breaker. Carries the env for logs.
    """
    def __init__(self, env: str = "production"):
        super().__init__(f"E*TRADE {env}: SMS/OTP required — device trust lapsed")
        self.env = env


# Checkout root. This module lives at <root>/aether/etrade/__init__.py, so climb THREE
# levels (etrade/ -> aether/ -> root). Was two when this was the single-file aether/etrade.py.
_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Canonical directory for E*TRADE auth-state files (token, browser state, breaker, locks).
# Resolved through aether.paths.data_dir() — the ONE place the $AETHER_DATA_DIR-vs-<checkout>/Data
# rule lives, shared with aether.trash so the token and its soft-delete trash always co-locate.
# Defaults to <checkout>/Data (checkout-relative — the 2026-08-19 "agent couldn't locate the
# token file" incident came from a re-auth in a worktree writing to that worktree's dead Data/);
# set AETHER_DATA_DIR to an absolute path to pin every auth-state file where prod reads.
_DATA_DIR = paths.data_dir()
_TOKEN_PATH = os.path.join(_DATA_DIR, "etrade_tokens.json")
_FAIL_STATE_PATH = os.path.join(_DATA_DIR, "etrade_fail_state.json")
# The single-flight lock both automated browser doors share (get_tokens' lazy mint and
# scheduled_reauth). One definition so the two doors can never drift onto different locks.
_REAUTH_LOCK_PATH = os.path.join(_DATA_DIR, "etrade_reauth.lock")



def _load_eastern_tz():
    """Resolve America/New_York, preferring the OS tz database via ``zoneinfo`` and falling
    back to pytz's bundled zone database when the OS lacks tzdata (stripped-down Docker image
    or minimal OS). BOTH tiers are DST-aware. There is deliberately no fixed UTC-5 tier: a
    fixed offset is EST year-round and would be an hour wrong for the ~8 months the Eastern
    zone is on EDT — and since ``pytz`` (a hard top-level dependency) bundles the zone, the
    pytz tier cannot fail for this valid name, so a third tier would be unreachable anyway."""
    try:
        return ZoneInfo("America/New_York")
    except Exception:
        _log.warning(
            "zoneinfo tzdata unavailable; falling back to pytz for America/New_York "
            "(DST-aware). Install the 'tzdata' package to use the OS zone database."
        )
        return pytz.timezone("America/New_York")


_ET = _load_eastern_tz()
_RENEW_URL = {
    "sandbox":    "https://apisb.etrade.com/oauth/renew_access_token",
    "production": "https://api.etrade.com/oauth/renew_access_token",
}
_REVOKE_URL = {
    "sandbox":    "https://apisb.etrade.com/oauth/revoke_access_token",
    "production": "https://api.etrade.com/oauth/revoke_access_token",
}
# Authoritative auth-probe endpoint. The public market-clock path 404s (it is not a
# valid REST resource on this host), so a clock probe can NEVER return 200 and always
# reads as "inconclusive" even for good tokens. accounts/list is the lightest endpoint
# that actually exercises the OAuth credential and returns 200/401/403 truthfully.
_ACCTLIST_URL = {
    "sandbox":    "https://apisb.etrade.com/v1/accounts/list.json",
    "production": "https://api.etrade.com/v1/accounts/list.json",
}
_BROWSER_STATE_PATH = os.path.join(_DATA_DIR, "etrade_browser_state.json")

# Persistent real-Chrome profile jar for the "one magic button" re-auth engine. Unlike the
# static etrade_browser_state.json SNAPSHOT (a frozen cookie dump that Akamai Bot Manager's
# rolling _abck/bm_sz sensors invalidate the moment JS revalidation is due), a persistent
# profile lets those rolling cookies AND E*TRADE's device-trust live organically in a real
# profile and survive across runs — which is what makes the daily re-auth zero-touch. Under
# _DATA_DIR (gitignored Data/), so the profile — and its cookies — never reach git.
_CHROME_PROFILE_DIR = os.path.join(_DATA_DIR, "etrade_chrome_profile")

# Trust-state marker driving the automated daily re-auth door (scheduled_reauth). The state
# machine is UNSEEDED → TRUSTED → SMS_REQUIRED: the automated path opens a browser ONLY when
# this reads "trusted" (a supervised bootstrap proved the profile holds device-trust), and
# latches to "sms_required" the instant a headless run hits the OTP wall — so no automated
# browser ever hammers the login while device-trust is down. Gitignored Data/, never in git.
_TRUST_MARKER_PATH = os.path.join(_DATA_DIR, "etrade_profile_trusted.json")

# Single-source JS predicate: "has the browser LEFT the login page?" — true once we've reached
# the OAuth consent page, the OTP wall, or any non-login URL. Used by both the headed (human)
# and headless (auto-submit) waits below so the detection rule can't drift between them.
_LEFT_LOGIN_PAGE_JS = """() => {
    const href = location.href.toLowerCase();
    if (!href.includes('/pxy/login')) return true;   // left the login page
    if (href.includes('otp')) return true;           // OTP wall reached
    return !!document.querySelector(
        "input[value='Accept'], button[value='Accept'], #oauth_pin");
}"""

# Auth-state files are never hard-deleted in the hot path: a fresh, still-valid token
# can be destroyed by one transient/edge 401, so on rejection/revoke we route through
# the project-wide soft-delete (moved to Data/.trash, recoverable, purged after the
# retention window by the watchdog). See aether/trash.py.


def _et_today() -> str:
    # Always read the unmocked, physical OS system epoch clock (time.time())
    # to completely isolate live brokerage authentications from any simulated
    # or mocked date-stepping inside your game/backtest runs!
    return datetime.datetime.fromtimestamp(time.time(), _ET).date().isoformat()


def _et_is_weekend() -> bool:
    """True on a Saturday or Sunday in ET. Scheduled callers don't log in on these days, because a
    token made then expires at midnight ET before the market opens. Uses the same real clock as
    _et_today()."""
    return datetime.datetime.fromtimestamp(time.time(), _ET).weekday() >= 5


NETWORK_COOLDOWN_MIN = 15   # wait after a request-token network error (not counted as a strike)
_LOGGED_ONCE: set = set()


def _log_once(key: str, msg: str, level: str = "info") -> None:
    """Log msg the first time key is seen in this process, then at DEBUG: the same state is asked about by
    every caller (PROD 2026-11-30 05:45..08:48: 19 identical HARD-BLOCKED errors in 3 hours)."""
    if key in _LOGGED_ONCE:
        _log.debug(msg)
        return
    _LOGGED_ONCE.add(key)
    getattr(_log, level)(msg)


def _et_now() -> str:
    """Full ET timestamp (seconds) — stamps WHEN an auth verdict was computed (Temporal
    Zero-Trust: a status is only true as of its check time). Same unmocked physical clock."""
    return datetime.datetime.fromtimestamp(time.time(), _ET).isoformat(timespec="seconds")


class AuthReason:
    """The E*TRADE auth-state vocabulary, defined once.

    Shared by auth_status() and scheduled_reauth() so neither hardcodes a divergent string. The
    outcome values (renewed/reauthed/sms_required/unseeded/breaker/blocked/in_progress/weekend/
    foreign_token/failed)
    double as scheduled_reauth's `reason` field, so both paths speak one language.
    """
    RENEWED       = "renewed"        # a live same-day token was refreshed via ban-free HTTP renew
    REAUTHED      = "reauthed"       # a fresh token was minted through the browser (automated door)
    SMS_REQUIRED  = "sms_required"   # device trust lapsed — a human SMS bootstrap is required
    UNSEEDED      = "unseeded"       # profile never bootstrapped — a supervised bootstrap is required
    BREAKER       = "breaker"        # the anti-ban circuit breaker is cooling down (elapses on its own)
    BLOCKED       = "blocked"        # hard-blocked after N consecutive failures — needs a human re-auth
    IN_PROGRESS   = "in_progress"    # a mint is already in flight (single-flight loser) — no 2nd browser
    WEEKEND       = "weekend"        # scheduled caller on an ET weekend: renewed only, no login
    FOREIGN_TOKEN = "foreign_token"  # the token file came from another machine: no automated login here
    FAILED        = "failed"         # an automated browser re-auth attempt failed
    LIVE          = "live"           # token present and valid (local record, or probe-confirmed)
    EXPIRED       = "expired"        # token dead (overnight/midnight-ET) or broker-rejected (401/403)
    MISSING       = "missing"        # no token file present
    INDETERMINATE = "indeterminate"  # transient/unknown (probe blip) — never act destructively


# ---------------------------------------------------------------------------
# Config / token helpers
# ---------------------------------------------------------------------------

def _load_config(env="sandbox"):
    if env == "sandbox":
        CFG.require("etrade_sandbox_key", "etrade_sandbox_secret")
        ck, cs = CFG.etrade_sandbox_key, CFG.etrade_sandbox_secret
    else:
        CFG.require("etrade_production_key", "etrade_production_secret")
        ck, cs = CFG.etrade_production_key, CFG.etrade_production_secret
    proxy = CFG.etrade_proxy
    if proxy:
        os.environ["HTTPS_PROXY"] = proxy
        os.environ["HTTP_PROXY"]  = proxy
    else:
        os.environ.pop("HTTPS_PROXY", None)
        os.environ.pop("HTTP_PROXY",  None)
    return ck, cs, CFG.etrade_username, CFG.etrade_password


def _proxies():
    p = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    return {"http": p, "https": p} if p else {}


def manual_login_store_note(env: str = "production", backend: str | None = None) -> str:
    """A warning for a person about to log in by hand, or "" when there is nothing to say.

    PROD 2026-11-17: a manual login ran in a window without AETHER_ETRADE_STORE=db (opened before
    it was set), so the token and the breaker reset went to this machine's files only; the shared
    failure count stayed at 3 and still blocked the 21:00 automated login."""
    backend = backend or make_etrade_store().backend
    if env != "production" or backend == "db" or not CFG.database_url:
        return ""
    return ("WARNING: this window uses the '" + backend + "' token store, not the shared one. The new "
            "token and the breaker reset go to this machine's files only. If this machine uses the "
            "shared store, open a NEW PowerShell window (AETHER_ETRADE_STORE is set for the user) or "
            "run $env:AETHER_ETRADE_STORE='db' first, then run this again.")


def _save_tokens(tokens, env):
    """Shim → ``make_etrade_store().tokens.save``: the file adapter by default; with
    ``AETHER_ETRADE_STORE=db`` the shared store plus this machine's file (PROD review 11-13)."""
    make_etrade_store().tokens.save(tokens, env)


def _load_tokens(env):
    """Return cached tokens if issued today (ET), otherwise None.

    Shim → ``make_etrade_store().tokens.load``: with the shared store, a token another machine
    minted today is found here, so this machine doesn't log in again.
    """
    return make_etrade_store().tokens.load(env)


def _discard_rejected_token(tokens, env, reason):
    """Move this machine's token file to the trash (recoverable) and, with the shared store, delete
    the shared token only while it is still the one that was rejected: another machine may already
    have saved a newer one."""
    trash.soft_delete(_TOKEN_PATH, reason=reason)
    store = make_etrade_store()
    if store.backend == "db":
        store.tokens.delete(env=env, if_token=(tokens or {}).get("oauth_token"))


def _token_lock_provider():
    """The cross-process lock for renew / re-auth: the shared row lease with the shared store
    (so two machines never mint at once), else None = today's O_EXCL file lock."""
    store = make_etrade_store()
    return store.lock if store.backend == "db" else None


# A TLS certificate failure is not a dead token: it means this machine can't verify E*TRADE's
# certificate (a proxy or antivirus intercepting HTTPS). get_tokens() must not answer it with an
# automated login, which a browser (own certificate store) might complete, once an hour.
# Per thread: the dashboard's worker threads call get_tokens() concurrently, and one call must not
# clear or see another's failures (the token check and the renew run on the caller's thread).
_tls_seen = threading.local()


def _tls_failures() -> list:
    """The TLS failures noted by the current get_tokens() call on this thread."""
    if getattr(_tls_seen, "failures", None) is None:
        _tls_seen.failures = []
    return _tls_seen.failures


def _note_tls_failure(where: str, exc: Exception) -> None:
    _tls_failures().append(where)
    _log.error(f"E*TRADE: TLS certificate check failed in {where} ({exc}). Not a token problem: fix the "
               f"certificate chain (REQUESTS_CA_BUNDLE) or the proxy; see scripts/diagnostics/tls_precheck.py.")


def _probe_token_auth(tokens, env="production"):
    """Live-probe cached tokens against E*TRADE's accounts-list endpoint.

    Returns a tri-state so callers can tell a real rejection from a transient blip:
      True  → authorized (HTTP 200)
      False → explicitly rejected by the broker (HTTP 401/403) — safe to invalidate
      None  → indeterminate (404/5xx, rate-limit, network/proxy/timeout) — do NOT
              destroy the token on a transient failure.

    Uses accounts/list (an authenticated GET that truthfully returns 200/401/403) and
    the same proxy settings as every other brokerage call in this module (TLS verified). The
    old market-clock probe hit a path that 404s on this host, so it could never see a
    200 and always reported "inconclusive" even for valid tokens.
    """
    try:
        ck, cs, _, _ = _load_config(env)
        url = _ACCTLIST_URL.get(env, _ACCTLIST_URL["production"])
        session = OAuth1Session(ck, cs, tokens["oauth_token"], tokens["oauth_token_secret"])
        resp = session.get(url, proxies=_proxies(), timeout=10)
        if resp.status_code == 200:
            return True
        if resp.status_code in (401, 403):
            return False
        return None
    except requests.exceptions.SSLError as e:
        _note_tls_failure("the token check", e)
        return None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Token renewal / revocation
# ---------------------------------------------------------------------------

def renew_tokens(tokens, env="sandbox") -> dict | None:
    """Call E*TRADE renew endpoint. Returns updated tokens, or None if expired.

    E*TRADE tokens are valid until midnight ET. Renew extends the session by 2 h.
    Call this before every API session to avoid mid-day expiry.
    """
    # E*TRADE rejects renewal if called too soon (< 55 min) and may revoke the session.
    # We set this to 55 minutes so that hourly (60-minute) Watchdog executions can successfully
    # renew the session without drifting into soft-expiry or triggering E*TRADE rate limits.
    age_min = max(0.0, time.time() - tokens.get("saved_at", 0)) / 60
    if age_min < 55:
        _log.debug(f"Token {age_min:.0f}m old — reusing without renewal.")
        return tokens

    def _do_renew():
        ck, cs, _, _ = _load_config(env)
        session = OAuth1Session(ck, cs, tokens["oauth_token"], tokens["oauth_token_secret"])
        try:
            r = session.get(_RENEW_URL[env], proxies=_proxies(), timeout=10)
            if r.ok:
                tokens["saved_at"] = time.time()
                # A successful renewal across midnight officially promotes the token to the new day
                tokens["issued_date_et"] = _et_today()
                _save_tokens(tokens, env)
                return tokens
            _log.warning(f"Renew failed: HTTP {r.status_code} — {r.text[:120]}")
        except requests.exceptions.SSLError as e:
            _note_tls_failure("the renew", e)
        except Exception as e:
            _log.warning(f"Renew error: {e}")
        return None

    lock_path = os.path.join(_DATA_DIR, "etrade_renew.lock")
    renewer = _TokenRenewer(lock_path, _do_renew, lambda: _load_tokens(env),
                            lock_ttl=30, wait_timeout=15, lock_provider=_token_lock_provider())
    return renewer.ensure(current_token=tokens)


def _reactivate_idle_token(tokens, env) -> dict | None:
    """Try to reactivate a SAME-DAY token the broker just rejected; None if it stays rejected.

    E*TRADE inactivates an access token after 2 hours without requests: it returns 401 until
    the renew endpoint reactivates it. Only the midnight-ET expiry needs a new login. So a 401
    on a token issued today is usually an idle token, not a dead one. One renew (pure HTTP, no
    browser) and a re-probe tell the two apart, instead of discarding a recoverable token and
    paying for a fresh browser login. An indeterminate re-probe (None, network blip) keeps the
    token, matching the same-day rung's rule."""
    renewed = renew_tokens(tokens, env)
    if renewed and _probe_token_auth(renewed, env) is not False:
        _log.info("E*TRADE: idle same-day token reactivated by renew.")
        return renewed
    return None


def keep_alive(env="production") -> dict | None:
    """Ban-safe session keeper for automated/scheduled contexts (watchdog, cron).

    Renew-ONLY: never opens a browser, never calls _login_headless. It refreshes a
    still-valid same-day token via the OAuth renew endpoint (pure HTTP) and returns it.
    A same-day token the broker rejects gets one reactivation attempt (it may only be idle
    for 2 h+, see _reactivate_idle_token). If no valid same-day token exists (e.g. after the
    nightly midnight-ET expiry or a weekend gap), it returns None WITHOUT making any
    brokerage call — the caller must alert a human to re-auth manually
    (scripts/diagnostics/test_etrade.py). This is the correct anti-ban contract: a machine
    may keep a live session warm, but only a human at a browser may create a new one.
    """
    tokens = _load_tokens(env)          # same-day tokens only; None once expired
    if not tokens:
        return None
    if _probe_token_auth(tokens, env) is False:   # broker rejected (401/403): idle or dead
        return _reactivate_idle_token(tokens, env)
    return renew_tokens(tokens, env)


def revoke_tokens(tokens, env="sandbox") -> bool:
    """Revoke tokens at E*TRADE (e.g. on logout). Returns True on success."""
    ck, cs, _, _ = _load_config(env)
    session = OAuth1Session(ck, cs, tokens["oauth_token"], tokens["oauth_token_secret"])
    try:
        r = session.get(_REVOKE_URL[env], proxies=_proxies(), timeout=10)
        if r.ok:
            _discard_rejected_token(tokens, env, "revoked")   # soft-delete (recoverable)
            _log.console("Tokens revoked and cache cleared.")
            return True
        _log.console(f"  [Token] Revoke failed: HTTP {r.status_code}")
        return False
    except Exception as e:
        _log.console(f"  [Token] Revoke error: {e}")
        return False


# ---------------------------------------------------------------------------
# Automated re-auth circuit breaker (anti-ban)
# ---------------------------------------------------------------------------
# Replaying a stale saved browser session from an automation-flagged Chrome trips
# Akamai Bot Manager, which serves a silent spinner-hang instead of the login page.
# Retrying that in a tight loop is exactly what drives E*TRADE to IP-ban us (observed
# 2026-08-18: 4 headless re-auths in 8 min). This breaker is the SINGLE throttle for
# the automated browser path — it escalates the cooldown on every consecutive failure
# and only clears on a SUCCESSFUL login (automated or human). It never blocks the
# human-initiated interactive path; recovery must always be possible.
# Production keeps the canonical filename (back-compat + the file existing test/tooling
# patches point at); every OTHER env gets its own file so a sandbox or test re-auth
# failure can NEVER engage the PRODUCTION breaker — testing stays separated from prod.
_REAUTH_STATE_PATH        = os.path.join(_DATA_DIR, "etrade_reauth_state.json")
_REAUTH_BACKOFF_BASE_MIN  = 15    # first failure → 15 min; doubles each consecutive failure
_REAUTH_BACKOFF_CAP_MIN   = 360   # soft pre-deep cap; at BASE=15 it never actually binds — the
                                  # sequence steps 120→240→480, skipping past 360 (see below)
# Deep-failure ceiling: a sustained streak (>= this many consecutive failures) means the saved
# session is almost certainly dead / the IP is being watched, so from the threshold on the cap
# lifts to a hard 24 h lockout. In practice the observable cooldown just keeps doubling:
# 15→30→60→120→240→480→960, then pins at 1440 (24 h) from the 8th failure. Past a deep streak
# only a human re-auth (which resets the breaker) should bring the automated path back.
_REAUTH_DEEP_FAIL_THRESHOLD = 5
_REAUTH_DEEP_CAP_MIN        = 1440  # 24 h


def _reauth_state_path(env: str = "production") -> str:
    """Per-env circuit-breaker state file. Production uses the canonical path; any other
    env (sandbox/test) is isolated to its own file so its failures cannot cool down the
    production automated-reauth gate. The non-production name is derived from the canonical
    path's directory, so redirecting _REAUTH_STATE_PATH (e.g. to a tempfile in tests)
    relocates every env's state file together."""
    if env == "production":
        return _REAUTH_STATE_PATH
    base, name = os.path.split(_REAUTH_STATE_PATH)
    root, ext  = os.path.splitext(name)
    return os.path.join(base, f"{root}_{env}{ext}")


def _load_reauth_state(env: str = "production") -> dict:
    """Circuit-breaker state: {consecutive_failures, last_attempt, cooldown_until}.

    A missing/corrupt file reads as a fully-open gate (no active cooldown).
    Routes through ``make_etrade_store().reauth.load`` so the breaker state follows the
    configured backend: file today; a shared DB only when opted in with
    ``AETHER_ETRADE_STORE=db`` (reauth state is non-secret/shareable, so a DB backend gives
    every pod one breaker). An app ``DATABASE_URL`` alone keeps the file backend.
    Behavior-identical to the file adapter today.
    """
    return make_etrade_store().reauth.load(env)


def _save_reauth_state(state: dict, env: str = "production") -> None:
    """Routes through ``make_etrade_store().reauth.save``; the I/O body lives in the store adapter."""
    make_etrade_store().reauth.save(state, env)


def _cooldown_remaining_from_state(state: dict) -> float:
    """Seconds left on the automated-reauth cooldown for an ALREADY-LOADED breaker state dict —
    the single home of the cooldown arithmetic. 0.0 means the gate is open."""
    return max(0.0, state["cooldown_until"] - time.time())


def _reauth_cooldown_remaining(env: str = "production") -> float:
    """Seconds left on the automated-reauth cooldown. 0.0 means the gate is open."""
    return _cooldown_remaining_from_state(_load_reauth_state(env))


def reset_reauth_circuit_breaker(env: str = "production") -> None:
    """Clear the breaker. Called automatically on any SUCCESSFUL login (including the
    human `scripts/diagnostics/test_etrade.py` path), so a good re-auth restores normal
    automated operation. Safe to call by hand to force a retry.
    Routes through ``make_etrade_store().reauth.reset``; the I/O body lives in the store adapter."""
    make_etrade_store().reauth.reset(env)


def _record_reauth_attempt(env: str = "production") -> None:
    """Pessimistically arm the anti-ban breaker as a browser re-auth STARTS: bump the
    consecutive-failure count and engage the exponential cooldown up front (15→30→60→120→240
    min, lifting to a 24 h ceiling past _REAUTH_DEEP_FAIL_THRESHOLD). A confirmed success then
    retracts it via reset_reauth_circuit_breaker().

    Counting up front rather than after the attempt is the whole fix: the common failure is a
    hang/kill during the browser step (Akamai spinner, then a daemon restart) that never
    returns to record anything, which used to leave the count pinned at 0 so the breaker never
    engaged. Arming first means an attempt that never comes back still backs the next one off.
    """
    state    = _load_reauth_state(env)
    failures = state["consecutive_failures"] + 1
    cap      = _REAUTH_DEEP_CAP_MIN if failures >= _REAUTH_DEEP_FAIL_THRESHOLD else _REAUTH_BACKOFF_CAP_MIN
    backoff  = min(_REAUTH_BACKOFF_BASE_MIN * (2 ** (failures - 1)), cap)
    now = time.time()
    state["consecutive_failures"] = failures
    state["last_attempt"]         = now
    state["cooldown_until"]       = now + backoff * 60
    _save_reauth_state(state, env)
    _log.info(
        f"E*TRADE: automated re-auth attempt #{failures} — breaker armed for {backoff:.0f} min "
        f"(cleared on success). Manual re-auth: python scripts/diagnostics/test_etrade.py {env}"
    )


def _reauth_alert_threshold() -> int:
    """Consecutive-failure count at which the automated door HARD-BLOCKS and alerts. Distinct
    from the breaker's cooldown escalation: the cooldown only lengthens the wait; this is a true
    stop, cleared only when a human re-auths (which resets the failure count)."""
    return int(getattr(CFG, "etrade_reauth_alert_threshold", 3) or 3)


def _is_blocked(st: dict) -> bool:
    """The single hard-block predicate: is this reauth-state at/over the hard-block threshold?
    One definition so every door (login, breaker summary, auth_status, scheduled_reauth) decides
    'blocked' identically. Callers that already hold the state pass it in — no extra disk read."""
    return int(st.get("consecutive_failures", 0)) >= _reauth_alert_threshold()


def _reauth_blocked(env: str = "production") -> bool:
    """True once the consecutive-failure streak has reached the hard-block threshold. While
    blocked the automated mint is suppressed regardless of where the cooldown clock sits, until a
    human clears the breaker."""
    return _is_blocked(_load_reauth_state(env))


def _maybe_alert_reauth_blocked(env: str = "production", state: dict | None = None) -> None:
    """Fire the throttled 'automated re-auth failed — manual re-auth needed' alert (email +
    desktop push), but ONLY once the failure streak has reached the hard-block threshold, and at
    most once per episode (notify throttles on the marker, which clears on the next successful
    mint). Best-effort: a notification failure must never mask the underlying auth failure.

    ``state`` lets a caller that just loaded the reauth-state reuse it instead of paying a second
    disk read; when omitted the state is loaded here."""
    st = state if state is not None else _load_reauth_state(env)
    if not _is_blocked(st):
        return
    try:
        notify.send_reauth_alert(env, "failed")
    except Exception as exc:
        _log.debug(f"_maybe_alert_reauth_blocked: {exc}")


# ---------------------------------------------------------------------------
# Persistent-profile trust state (gates the automated daily re-auth door)
# ---------------------------------------------------------------------------

def _profile_trust_state(env: str = "production") -> str:
    """Automated-reauth trust state for env: 'trusted' | 'sms_required' | 'unseeded'.

    'unseeded'     — no supervised bootstrap has proved the profile yet (default; missing file).
    'trusted'      — a bootstrap (or a prior zero-touch run) minted a token through the profile
                     browser; the automated door MAY open a browser.
    'sms_required' — a headless run hit the OTP wall; the automated door must NOT open a browser
                     until a human re-seeds via `aether etrade-login --bootstrap`.
    """
    try:
        with open(_TRUST_MARKER_PATH) as f:
            m = json.load(f)
    except (OSError, ValueError, TypeError):
        return "unseeded"
    if not isinstance(m, dict) or m.get("env") != env:
        return "unseeded"
    state = m.get("state")
    return state if state in ("trusted", "sms_required") else "unseeded"


def _set_profile_trust(env: str, state: str) -> None:
    """Persist the profile trust state ('trusted' or 'sms_required'). Best-effort."""
    try:
        os.makedirs(os.path.dirname(_TRUST_MARKER_PATH), exist_ok=True)
        with open(_TRUST_MARKER_PATH, "w") as f:
            json.dump({
                "env": env,
                "state": state,
                "updated_at": time.time(),
                "updated_date_et": _et_today(),
            }, f, indent=2)
        _log.info(f"E*TRADE {env} profile trust -> {state}")
    except OSError as e:
        _log.warning(f"E*TRADE: could not write trust marker: {e}")


def _scheduled_headless() -> bool:
    """Whether the automated daily re-auth (scheduled_reauth) runs headless. Default True; set
    AETHER_ETRADE_SCHEDULED_HEADLESS=0 (or config etrade_scheduled_headless=false) to run headful
    without a code change — the escape hatch if the prove stage finds headless trips Akamai and a
    real window survives the challenge."""
    v = os.environ.get("AETHER_ETRADE_SCHEDULED_HEADLESS")
    if v is None:
        v = str(getattr(CFG, "etrade_scheduled_headless", "") or "")
    return v.strip().lower() not in ("0", "false", "no", "off")


# ---------------------------------------------------------------------------
# OAuth — automated via Playwright
# ---------------------------------------------------------------------------

def _login_headless(ck: str, cs: str, username: str, password: str, env: str,
                    headless: bool = False, totp_secret: str | None = None) -> dict | None:
    """Fully automatic Playwright login. Returns token dict on success, None on failure.

    Two mints share this one choke point:
      * TOTP path (totp_secret set) — a headless Firefox login that self-completes MFA with a
        software VIP code (no SMS wall, no persistent-profile device-trust needed). Reboot-proof.
      * legacy path (no totp_secret) — the persistent-Chrome device-trust flow, kept for the
        supervised human bootstrap and any env without a TOTP secret.

    This is the SINGLE choke point for the automated browser path: the anti-ban circuit
    breaker is enforced here, so no retry loop or second caller can bypass it. The human
    interactive login in get_tokens() does NOT pass through here and is never blocked.

    totp_secret defaults to None → read CFG.etrade_totp_secret, so every caller automatically
    takes the TOTP path once a secret is configured, with no call-site change.
    """
    if totp_secret is None:
        totp_secret = getattr(CFG, "etrade_totp_secret", "") or ""

    # One read of the reauth-state drives both gates below (blocked, then cooldown). Both run
    # before the breaker is armed, so this pre-arm snapshot is the right value for their logs.
    _bstate = _load_reauth_state(env)

    # Hard stop after N consecutive failures (etrade_reauth_alert_threshold, default 3): a true
    # block, not just a longer cooldown, held until a human re-auths (which resets the count).
    # Checked BEFORE the cooldown clock so it binds even if the cooldown happens to have elapsed.
    if _is_blocked(_bstate):
        failures = _bstate["consecutive_failures"]
        _log_once(f"blocked:{env}",
                  f"E*TRADE: automated re-auth HARD-BLOCKED after {failures} consecutive failures "
                  f"(>= threshold {_reauth_alert_threshold()}). Manual re-auth required: "
                  f"python scripts/diagnostics/test_etrade.py {env}", level="error")
        _maybe_alert_reauth_blocked(env, state=_bstate)
        return None

    remaining = _reauth_cooldown_remaining(env)
    if remaining > 0:
        failures = _bstate["consecutive_failures"]
        _log.error(
            f"E*TRADE: automated re-auth suppressed by circuit breaker "
            f"({remaining / 60:.0f} min remaining, {failures} consecutive failures). "
            f"Manual re-auth: python scripts/diagnostics/test_etrade.py {env}"
        )
        return None

    # Arm the breaker BEFORE the browser (see _record_reauth_attempt): a hang/kill mid-attempt
    # never returns here, so only an up-front arm survives it. Success retracts; any other exit
    # (no verifier, exception, killed process) leaves the arm standing so we back off.
    _state_before = dict(_bstate)
    _record_reauth_attempt(env)
    try:
        oauth = pyetrade.ETradeOAuth(ck, cs)
        try:
            auth_url = oauth.get_request_token()
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            # The network never reached E*TRADE, so no login was tried: the strike is taken back
            # (PROD 2026-11-29 07:00: an outage's ConnectionError was the 2nd of 3 strikes). The
            # backoff is NOT: a short network cooldown stays, so an outage doesn't turn every caller
            # into another request-token call (#338 review: 5 calls -> 5 calls with no cooldown).
            now = time.time()
            state = dict(_state_before)
            state["last_attempt"] = now
            state["cooldown_until"] = max(float(_state_before.get("cooldown_until") or 0.0),
                                          now + NETWORK_COOLDOWN_MIN * 60)
            _save_reauth_state(state, env)
            retry_at = datetime.datetime.fromtimestamp(state["cooldown_until"], _ET).strftime("%H:%M ET")
            _log.warning(f"E*TRADE: request token not fetched ({type(e).__name__}): a network error, not "
                         f"counted as a login failure; next automated try after {retry_at}.")
            return None
        if totp_secret:
            verifier_code = _get_verifier_via_totp(
                auth_url, username, password, totp_secret, headless=headless,
            )
        else:
            verifier_code = _get_tokens_via_playwright(
                auth_url, username, password,
                headless=headless,
            )
        if verifier_code:
            tokens = oauth.get_access_token(verifier_code)
            _save_tokens(tokens, env)
            reset_reauth_circuit_breaker(env)   # success retracts the pre-armed failure
            _set_profile_trust(env, "trusted")  # a clean mint through the profile proves trust
            return tokens
        _log.warning("E*TRADE automated re-auth attempt failed: no verifier captured "
                     "(the login page did not complete).")
    except SmsRequired:
        # OTP wall in a headless run: the browser and login WORKED — trust merely lapsed. That
        # is not a ban-risk failure, so retract the pre-armed breaker (don't let it escalate)
        # and propagate the signal so the caller latches sms_required and alerts a human.
        reset_reauth_circuit_breaker(env)
        raise SmsRequired(env)
    except Exception as e:
        # WARNING, not DEBUG: since the breaker (08-18) and the 3-strike block (#113) a failure
        # counts, and PROD logs at INFO. On 2026-11-17 three failures blocked the automated
        # login with no reason in the log.
        _log.warning(f"E*TRADE automated re-auth attempt failed: {type(e).__name__}: {_redact_auth_text(e)}")
    # This attempt failed (no verifier, or an exception that isn't SmsRequired). The breaker was
    # already bumped up-front; if that pushed the streak to the hard-block threshold, alert now so
    # even an end-of-day 3rd failure reports without waiting for a 4th (blocked) attempt.
    _maybe_alert_reauth_blocked(env)
    return None


# The authorize URL carries the consumer key and the request token (and a page error can quote it).
# Values after "=" or ":", bare or quoted: query strings, OAuth headers (oauth_token="..."), dict reprs.
_AUTH_SECRET_QS = _re.compile(
    r"((?:key|token|oauth_[a-z_]+|verifier|password|pwd)['\"]?\s*[=:]\s*['\"]?)[^&\s'\",}]+", _re.I)


def _redact_auth_text(text) -> str:
    """An exception text safe to log: on one line (a Playwright error spans several), auth values
    masked, cut to 300 characters."""
    return _AUTH_SECRET_QS.sub(r"\1<redacted>", " ".join(str(text).split()))[:300]


def _get_verifier_via_totp(auth_url, username, password, totp_secret, headless=True):
    """Headless Firefox login that self-completes MFA with a software TOTP code.

    Ports the proven wetrade (mason-krause/wetrade) technique — a throwaway Firefox context,
    E*TRADE's own login selectors, and the six-digit VIP code typed into the DEDICATED
    #securityCode field (NOT appended to the password). No SMS wall, no persistent device-trust
    profile, no device-print handshake to stall on. Every wait is BOUNDED so a hang fails fast
    instead of blocking the daily door (the exact failure mode of the cold-Chrome path).

    Returns the OAuth verifier string (to exchange for an access token) or None. Never prints
    the code or the verifier. Honors HTTPS_PROXY/HTTP_PROXY the same way the Chrome path does
    (unset on the clean-egress host → direct).
    """
    _LOGIN_URL = "https://us.etrade.com/etx/pxy/login"
    _USER_SEL = "input#USER, input[name='USER'], input[name='username']"
    _PASS_SEL = "input#password, input#PASSWORD, input[name='PASSWORD'], input[type='password']"
    _SECCODE_SEL = "input#securityCode, input[name='securityCode']"
    _SUBMIT_SEL = "#mfaLogonButton, button:has-text('Log on'), input[value='Log on']"
    _ACCEPT_SEL = "input[value='Accept'], button:has-text('Accept'), [value='Accept']"

    proxy_url = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    pw_proxy = {"server": proxy_url} if proxy_url else None

    def _snap(page, name):
        # OFF by default: a submitted login page holds the live TOTP code and username in its
        # fields, so the always-on daily door must not leave credential-bearing PNGs on disk.
        # Opt in with AETHER_ETRADE_TOTP_DEBUG=1 only when hand-debugging a mint.
        if not os.environ.get("AETHER_ETRADE_TOTP_DEBUG"):
            return
        try:
            p = os.path.join(_DATA_DIR, f"etrade_totp_{name}.png")
            page.screenshot(path=p)
            _log.info("  [TOTP] Screenshot: %s | URL: %s", p, page.url[:80])
        except Exception:
            pass

    def _page_state(page) -> str:
        """What the login page shows, without any field value: the URL path, the title, and
        which known controls are visible. Safe to log (no username, password or code); the
        screenshots stay opt-in (_snap). PROD 2026-11-17 and 11-21/22: "Security-code field not
        shown", then no submit button, with nothing logged about what the page was."""
        try:
            parts = [f"url={urlsplit(page.url).path[:60]}", f"title={(page.title() or '')[:60]!r}"]
            for label, sel in (("user", _USER_SEL), ("password", _PASS_SEL),
                               ("security-code box", "input#useSecurityCode, [for='useSecurityCode']"),
                               ("security-code field", _SECCODE_SEL), ("submit", _SUBMIT_SEL),
                               ("captcha", "iframe[src*='captcha'], iframe[title*='challenge']")):
                loc = page.locator(sel)
                n = loc.count()
                parts.append(f"{label}={'visible' if n and loc.first.is_visible() else ('hidden' if n else 'absent')}")
            return ", ".join(parts)
        except Exception as e:   # diagnostics must never break the login path
            return f"page state unavailable ({type(e).__name__})"

    def _visible_text(page, limit: int = 240) -> str:
        """The page's visible text, collapsed and cut, with digit runs masked (no account numbers)."""
        try:
            txt = " ".join((page.inner_text("body", timeout=3000) or "").split())
            return _re.sub(r"\d{4,}", "<digits>", txt)[:limit]
        except Exception as e:
            return f"text unavailable ({type(e).__name__})"

    def _fill_verified(page, sel, value, label):
        """Type into a field that renders from a skeleton then HYDRATES a moment later.

        The cold-mint failure was keystrokes dropped into a not-yet-interactive input →
        an empty-form submit → E*TRADE's "unable to process your request". Guard it: click
        the locator (Playwright auto-waits true actionability, so the click lands only once
        the widget is live), type with a human delay, then VERIFY the value stuck — and if it
        didn't, set it directly via fill() and re-verify. Returns True iff the field holds the
        value. Never logs the value itself.
        """
        loc = page.locator(sel).first
        try:
            loc.wait_for(state="visible", timeout=20000)
        except Exception:
            _log.warning("  [TOTP] %s field never became visible.", label)
            return False
        got = ""
        for _ in range(3):
            try:
                loc.click(timeout=8000)
                loc.fill("")
                page.keyboard.type(value, delay=90)
                got = (loc.input_value(timeout=4000) or "").strip()
            except Exception as e:
                _log.debug("  [TOTP] %s type attempt: %s", label, e)
                got = ""
            if got == value:
                return True
            # Keystrokes dropped (field hydrating) — set directly and re-verify.
            try:
                loc.fill(value)
                got = (loc.input_value(timeout=4000) or "").strip()
                if got == value:
                    return True
            except Exception:
                pass
            page.wait_for_timeout(700)
        _log.warning("  [TOTP] %s field did not retain input after retries.", label)
        return False

    with sync_playwright() as p:
        browser = p.firefox.launch(headless=headless, proxy=pw_proxy)
        try:
            context = browser.new_context()
            # Hide the automation flag — a cheap, well-known bot tell.
            context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => false})")
            page = context.new_page()

            _log.info("  [TOTP] Opening E*TRADE login…")
            page.goto(_LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
            _snap(page, "01_login")

            # Credentials — type into the HYDRATED fields and verify each value stuck
            # (the login widget renders a skeleton first; typing too early is silently lost).
            if not _fill_verified(page, _USER_SEL, username, "user"):
                _snap(page, "01b_user_empty")
                return None
            if not _fill_verified(page, _PASS_SEL, password, "password"):
                _snap(page, "01c_pass_empty")
                return None

            # Software-TOTP MFA: tick the security-code CHECKBOX (id #useSecurityCode — the
            # label [for=…] alone doesn't always toggle it), type the current 6-digit code into
            # its DEDICATED field, then submit. No SMS is ever requested.
            try:
                box = page.locator(
                    "input#useSecurityCode, input[name='useSecurityCode'], "
                    "[for='useSecurityCode']").first
                box.wait_for(state="visible", timeout=6000)
                try:
                    if not box.is_checked():
                        box.check(timeout=4000)
                except Exception:
                    box.click(timeout=4000)   # label/non-checkbox fallback
                page.wait_for_selector(_SECCODE_SEL, timeout=6000)
                _fill_verified(page, _SECCODE_SEL, pyotp.TOTP(totp_secret).now(), "security-code")
                page.wait_for_timeout(300)
            except Exception:
                # No security-code control on this render — device already trusted / no MFA
                # prompt. Proceed to submit; the login may complete without a code.
                _log.info("  [TOTP] Security-code field not shown — submitting without a code. "
                          "Page: %s", _page_state(page))

            try:
                page.click(_SUBMIT_SEL, timeout=8000)
            except PWTimeout:
                _log.warning("  [TOTP] No submit button within 8s. Page: %s", _page_state(page))
                raise
            _snap(page, "02_submitted")

            # Leave the login page (bounded — a stall fails fast instead of hanging).
            try:
                page.wait_for_function(_LEFT_LOGIN_PAGE_JS, timeout=20000)
            except PWTimeout:
                _log.warning("  [TOTP] Still on the login page after 20s — inspecting state.")
                _snap(page, "02b_stalled")

            # Occasional post-login interstitial ("Continue"/consent) before the authorize page.
            for sel in ("button:has-text('Continue')", "input[value='Continue']"):
                try:
                    page.click(sel, timeout=2500)
                    break
                except PWTimeout:
                    continue

            # OAuth authorize page → Accept → the verifier lives in an input's value.
            page.goto(auth_url, wait_until="domcontentloaded", timeout=30000)
            _snap(page, "03_authorize")
            try:
                page.click(_ACCEPT_SEL, timeout=10000)
            except PWTimeout:
                # PROD 2026-11-29: E*TRADE answered "Due to a logon delay or other issue, your
                # authentication could not be completed" here, and our log only said "timeout".
                _log.warning("  [TOTP] No Accept button on the authorize page. Page: %s | Text: %s",
                             _page_state(page), _visible_text(page))
                raise
            page.wait_for_timeout(600)
            _snap(page, "04_accept")

            # Extract the verifier the same disciplined way the Chrome path does: prefer the
            # known verifier inputs, and VALIDATE the value looks like an E*TRADE OAuth PIN
            # (^[A-Z0-9]{4,10}$) so we never grab a stray hidden/CSRF input's value.
            verifier = None
            for sel in ("input[readonly]", "input#oauth_pin",
                        "input[name='oauth_verifier']", "input"):
                try:
                    for el in page.locator(sel).all():
                        raw = (el.get_attribute("value", timeout=2000) or "").strip()
                        if _re.match(r"^[A-Z0-9]{4,10}$", raw):
                            verifier = raw
                            break
                except Exception:
                    continue
                if verifier:
                    break
            if not verifier and "oauth_verifier=" in page.url:
                cand = page.url.split("oauth_verifier=")[1].split("&")[0].strip()
                if _re.match(r"^[A-Z0-9]{4,10}$", cand):
                    verifier = cand

            if verifier:
                _log.info("  [TOTP] Verifier captured: [captured]")
            else:
                _log.warning("  [TOTP] No verifier found on the Accept page.")
            return verifier
        finally:
            try:
                browser.close()
            except Exception:
                pass


def _get_tokens_via_playwright(auth_url, username, password, headless=False):
    """Open the E*TRADE auth URL, log in, accept, and return the verifier code.

    Runs a PERSISTENT real-Chrome profile (_CHROME_PROFILE_DIR) rather than a throwaway
    browser seeded with a static cookie snapshot: the profile dir now IS the state, so
    Akamai's rolling sensor cookies and E*TRADE's device-trust persist across runs and the
    daily re-auth needs no manual OTP. After a successful auth the live cookies are also
    dumped to _BROWSER_STATE_PATH as a harmless secondary backup (the profile is primary).

    (There is no storage_state parameter: launch_persistent_context is incompatible with
    storage_state= — the profile jar supersedes it — so no caller passes a cookie snapshot.)
    headless: run the browser without a window. Default False (headed) for the supervised
    bootstrap / human path; a proven-trusted profile can later drive a headless daily run.
    """
    _USER_SELECTORS = ["input#USER", "input[name='USER']", "input[name='username']",
                       "input[type='text']", "input[autocomplete='username']"]
    _PASS_SELECTORS = ["input#PASSWORD", "input[name='PASSWORD']",
                       "input[name='password']", "input[type='password']"]
    _ACCEPT_SELECTORS = ["input[value='Accept']", "button[value='Accept']",
                         "input[value='accept']", "button:has-text('Accept')",
                         "a:has-text('Accept')"]
    _VERIFIER_SELECTORS = ["div#oauth_pin", "input#oauth_pin",
                           "div.oauth-pin", "span.verifier", "div.verifier"]

    def _try_fill(page, selectors, value, step_name):
        for sel in selectors:
            try:
                page.wait_for_selector(sel, timeout=4000)
                page.click(sel)
                page.type(sel, value, delay=60)   # human-like keystroke timing
                return True
            except PWTimeout:
                continue
        _log.console(f"  [Auth] Could not auto-fill {step_name} — complete it manually in the browser.")
        return False

    verifier = None

    # Read proxy from config (env vars set by _load_config are not picked up by Playwright)
    proxy_url = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    pw_proxy = {"server": proxy_url} if proxy_url else None

    with sync_playwright() as p:
        # Persistent context: the profile dir carries Akamai's rolling cookies + E*TRADE's
        # device-trust across runs, so there is no separate browser/context to seed or close
        # (launch_persistent_context returns the context and owns the browser).
        os.makedirs(_CHROME_PROFILE_DIR, exist_ok=True)
        _log.info("  [Auth] Using persistent Chrome profile: %s", _CHROME_PROFILE_DIR)

        # Defensively clean up any stale Chrome lock file (SingletonLock) before launching.
        # This completely prevents BrowserType.launch_persistent_context from crashing with
        # exitCode=21 (RESULT_CODE_PROFILE_IN_USE) on Windows if a previous session crashed.
        lock_file = os.path.join(_CHROME_PROFILE_DIR, "SingletonLock")
        if os.path.exists(lock_file):
            try:
                os.remove(lock_file)
                _log.info("  [Auth] Removed stale Chrome SingletonLock file to prevent profile-in-use errors.")
            except Exception as le:
                _log.warning("  [Auth] Could not remove stale SingletonLock (might be locked by an active process): %s", le)

        ctx = p.chromium.launch_persistent_context(
            _CHROME_PROFILE_DIR,
            headless=headless,
            proxy=pw_proxy,
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            args=["--disable-blink-features=AutomationControlled"],
            # Suppress Chrome's default --enable-automation switch: it paints the
            # "Chrome is being controlled by automated test software" infobar and is a
            # cheap, well-known Akamai Bot Manager tell that stalls the login POST even
            # when a human types the credentials. Removing it drops that fingerprint.
            ignore_default_args=["--enable-automation"],
        )
        # Remove navigator.webdriver flag so E*TRADE doesn't detect automation
        ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        # Capture verifier from any URL navigation (redirect-based delivery)
        def _on_framenavigated(frame):
            nonlocal verifier
            if frame == page.main_frame and "oauth_verifier=" in frame.url:
                verifier = frame.url.split("oauth_verifier=")[1].split("&")[0]
                _log.info("  [Auth] Verifier captured from redirect: [captured]")

        page.on("framenavigated", _on_framenavigated)

        _SS = _DATA_DIR

        def _snap(name):
            try:
                p = os.path.join(_SS, f"etrade_debug_{name}.png")
                page.screenshot(path=p)
                _log.console(f"  [Debug] Screenshot: {p}  |  URL: {page.url[:80]}")
            except Exception as exc:
                _log.debug("etrade auth: debug screenshot failed: %s", exc)

        try:
            _log.console("Opening E*TRADE authorization page...")
            page.goto(auth_url, wait_until="domcontentloaded", timeout=30000)
            _snap("01_loaded")

            # How the login form gets filled depends on WHO drives it. Programmatic keystrokes
            # (page.type / page.press) carry a behavioral fingerprint E*TRADE's Akamai bot-check
            # flags — the "Log on" button then spins forever on the .../pxy/login URL and the flow
            # stalls. A HUMAN typing on a trusted device passes cleanly (and, device-trust intact,
            # is never even asked for SMS). So:
            #   * headless (automated daily run on an already-PROVEN profile) -> auto-fill + submit
            #   * headed  (supervised bootstrap / re-seed)                    -> the HUMAN types
            if headless:
                user_ok = _try_fill(page, _USER_SELECTORS, username, "username")
                pass_ok = _try_fill(page, _PASS_SELECTORS, password, "password")
                _snap("02_filled")
            else:
                user_ok = pass_ok = False   # skip the auto-submit + 30s auto-wait blocks below
                _snap("02_login_page")
                # Human-action prompt that gates a 3-min blocking wait below — must stay
                # visible even under LOG_LEVEL=WARNING (CONSOLE is suppressed there), so use
                # warning, not console. See _log.console vs .warning gating in aether/logger.py.
                _log.warning("\n" + "=" * 68)
                _log.warning("  ACTION NEEDED - log in YOURSELF in the browser window:")
                _log.warning("    1. Type your User ID + password and click 'Log on'.")
                _log.warning("       (If the SCRIPT types, Akamai stalls the login; your own")
                _log.warning("        typing on this trusted device passes cleanly.)")
                _log.warning("    2. If asked, complete SMS and tick 'remember this device'.")
                _log.warning("    3. On the 'Authorize application' page, click Accept.")
                _log.warning("  Then return here - the verifier is captured automatically.")
                _log.warning("=" * 68 + "\n")
                try:
                    page.wait_for_function(_LEFT_LOGIN_PAGE_JS, timeout=180000)  # 3 min for the human
                    _log.console(f"  [Auth] Login processed - page is now: {page.url[:80]}")
                except Exception:
                    _log.console("  [Auth] Did not leave the login page within 3 min - inspecting state.")
                _snap("03b_post_login")
            if user_ok and pass_ok:
                # Press Enter exactly once on the first matching password field to prevent duplicate submission loops
                submitted = False
                for sel in _PASS_SELECTORS:
                    try:
                        page.wait_for_selector(sel, timeout=3000)
                        page.press(sel, "Enter")
                        _log.console("  [Auth] Enter pressed on password field.")
                        submitted = True
                        break
                    except Exception:
                        continue
                
                if submitted:
                    # Wait for navigation/load state with grace, without re-submitting and spamming E*TRADE
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=15000)
                        _log.console("  [Auth] Submitted login form via Enter.")
                    except Exception:
                        _log.console("  [Auth] Submission page load completed silently or timed out.")
                else:
                    try:
                        page.evaluate("document.querySelector('button').click()")
                        _log.console("  [Auth] Submitted via JS click.")
                        page.wait_for_load_state("domcontentloaded", timeout=15000)
                    except Exception as e:
                        _log.console(f"  [Auth] Submit failed ({e}) — click Log on manually.")
            _snap("03_after_submit")

            # E*TRADE's login submit is an AJAX/SPA call: no full-document navigation fires, so
            # the domcontentloaded wait above returns while the "Log on" button is still spinning
            # on the SAME .../pxy/login URL. Proceeding immediately made the flow hunt for consent
            # controls on the login page itself (it toggled the login page's "Remember User ID"
            # box and found no Accept button), then poll fruitlessly for a verifier that never
            # appears. Wait for the page to actually LEAVE the login screen — the OAuth consent
            # page, the OTP wall, or any non-login URL — before running the OTP / Accept logic.
            # Bounded so a genuine Akamai spinner-hang still fails fast instead of blocking.
            if user_ok and pass_ok:
                try:
                    page.wait_for_function(_LEFT_LOGIN_PAGE_JS, timeout=30000)
                    _log.console(f"  [Auth] Login processed — page is now: {page.url[:80]}")
                except Exception:
                    _log.console("  [Auth] Still on the login page after 30s (slow render or Akamai "
                          "hold) — proceeding to inspect the current state.")
                _snap("03b_post_login")

            # Handle MFA / OTP step (sendotpcode page)
            if "sendotpcode" in page.url or "otp" in page.url.lower():
                _snap("04_otp_page")
                if headless:
                    # Automated/scheduled path: device-trust lapsed and E*TRADE wants a one-time
                    # SMS. No human is here — do NOT click "Send Code" (that fires a real SMS for
                    # nothing) and do NOT wait. Abort instantly with a distinct signal so the
                    # caller latches 'sms_required' and alerts a human. Close the context first so
                    # any partial Akamai cookie progress flushes to the persistent profile.
                    _log.warning("  [Auth] OTP wall hit in headless mode — aborting for manual SMS re-auth.")
                    try:
                        ctx.close()
                    except Exception as exc:
                        _log.debug("etrade auth: ctx.close() during headless OTP abort failed: %s", exc)
                    raise SmsRequired()
                _log.console("  [Auth] MFA required — clicking 'Send Code'...")
                for sel in ["button:has-text('Send Code')", "input[value='Send Code']",
                            "button[type='submit']"]:
                    try:
                        page.click(sel, timeout=5000)
                        _log.console("  [Auth] SMS code sent to your phone.")
                        break
                    except PWTimeout:
                        continue
                _log.console("  [Auth] Enter the SMS code in the browser window, then submit.")
                # Wait up to 2 min for user to leave ALL OTP-related pages
                _otp_pages = ("sendotpcode", "enterotpcode", "verifyotpcode")
                for _ in range(24):
                    page.wait_for_timeout(5000)
                    if not any(p in page.url for p in _otp_pages):
                        _snap("05_after_otp")
                        break
                else:
                    _log.console("  [Auth] Still on OTP page — complete it manually in the browser.")

            if not verifier:
                # Wait for the authorize page to fully load
                try:
                    page.wait_for_load_state("networkidle", timeout=10000)
                except Exception as exc:
                    _log.debug("etrade auth: wait_for_load_state(networkidle) timed out: %s", exc)
                _snap("06_authorize_page")

                # Scroll window + any scrollable divs to reveal checkbox/buttons
                try:
                    page.evaluate("""
                        window.scrollTo(0, document.body.scrollHeight);
                        Array.from(document.querySelectorAll('div')).forEach(d => {
                            if (d.scrollHeight > d.clientHeight) d.scrollTop = d.scrollHeight;
                        });
                    """)
                    page.wait_for_timeout(700)
                except Exception as exc:
                    _log.debug("etrade auth: scroll-to-reveal failed: %s", exc)

                # Check agreement checkbox — try role locator, CSS, then JS fallback
                try:
                    page.get_by_role("checkbox").first.check(timeout=3000)
                    _log.console("  [Auth] Checked agreement checkbox (role).")
                    page.wait_for_timeout(500)
                except Exception:
                    try:
                        page.locator("input[type='checkbox']").first.check(timeout=2000)
                        _log.console("  [Auth] Checked agreement checkbox (locator).")
                        page.wait_for_timeout(500)
                    except Exception:
                        try:
                            page.evaluate(
                                "document.querySelector('input[type=\"checkbox\"]')?.click()"
                            )
                            page.wait_for_timeout(500)
                            _log.console("  [Auth] Checked agreement checkbox (JS).")
                        except Exception as exc:
                            _log.debug("etrade auth: agreement-checkbox JS fallback failed: %s", exc)

                # Auto-click Accept — try role locator first, then CSS selectors, then JS
                accepted = False
                try:
                    with page.expect_navigation(timeout=15000):
                        page.get_by_role("button", name="Accept").click(timeout=5000)
                    _log.console("  [Auth] Clicked Accept (role).")
                    _snap("07_after_accept")
                    accepted = True
                except Exception as exc:
                    _log.debug("etrade auth: Accept (role) click failed: %s", exc)

                if not accepted:
                    for sel in _ACCEPT_SELECTORS:
                        try:
                            page.wait_for_selector(sel, timeout=5000)
                            with page.expect_navigation(timeout=15000):
                                page.click(sel)
                            _log.console("  [Auth] Clicked Accept.")
                            _snap("07_after_accept")
                            accepted = True
                            break
                        except (PWTimeout, Exception):
                            continue

                if not accepted:
                    # JS fallback — click any button whose visible text is "Accept"
                    try:
                        _url_before = page.url
                        page.evaluate("""() => {
                            const btns = [...document.querySelectorAll('button, input[type=submit]')];
                            const a = btns.find(b => (b.textContent || b.value || '').trim() === 'Accept');
                            if (a) a.click();
                        }""")
                        page.wait_for_timeout(3000)
                        if page.url != _url_before:
                            _log.console("  [Auth] Clicked Accept (JS).")
                            _snap("07_after_accept")
                            accepted = True
                    except Exception as exc:
                        _log.debug("etrade auth: Accept (JS) fallback failed: %s", exc)

                if not accepted:
                    _snap("07_no_accept")
                    _log.console("  [Auth] Accept button not found — complete it manually in the browser.")

            def _try_read_verifier():
                """Attempt to extract verifier from the current page."""
                # 1. E*TRADE puts the code in a readonly/text input on the Complete Authorization page
                for sel in ["input[readonly]", "input#oauth_pin", "input[name='oauth_verifier']",
                            "input[type='text']"]:
                    try:
                        el = page.query_selector(sel)
                        if el:
                            val = (el.get_attribute("value") or "").strip()
                            if val and _re.match(r'^[A-Z0-9]{4,10}$', val):
                                return val
                    except Exception as exc:
                        _log.debug("etrade auth: verifier input read failed: %s", exc)
                # 2. Known text containers
                for sel in _VERIFIER_SELECTORS:
                    try:
                        el = page.query_selector(sel)
                        if el:
                            text = el.inner_text().strip()
                            if text and _re.match(r'^[A-Z0-9]{4,10}$', text):
                                return text
                    except Exception as exc:
                        _log.debug("etrade auth: verifier text-container read failed: %s", exc)
                # 3. Scan body — look for "verification code" context then grab adjacent uppercase word
                try:
                    body = page.inner_text("body")
                    # Match the code that appears right after "verification code is below" or similar
                    m = _re.search(r'(?:verification code[^A-Z0-9]*|code is[^A-Z0-9]*)([A-Z0-9]{4,10})', body)
                    if m:
                        return m.group(1)
                except Exception as exc:
                    _log.debug("etrade auth: verifier body-scan failed: %s", exc)
                return None

            # Poll page for verifier up to 3 minutes
            if not verifier:
                _log.console("Waiting for E*TRADE verifier code (up to 3 min)...")
                for _ in range(36):
                    if verifier:
                        break
                    try:
                        verifier = _try_read_verifier()
                    except Exception as exc:
                        _log.debug("etrade auth: verifier poll read failed: %s", exc)
                    if verifier:
                        break
                    page.wait_for_timeout(5000)

        except SmsRequired:
            # Device trust lapsed and the OTP wall appeared in a headless run. This is NOT a
            # browser-interaction failure (login worked) — propagate it intact so the caller
            # latches sms_required. The finally still runs; verifier is None so no state save.
            raise
        except Exception as e:
            _log.console(f"  [Auth] Browser interaction error: {e}")
        finally:
            # Save browser state (trusted-device cookies) before closing — through the
            # BrowserStateStore port so the write path is swappable (file today, DB
            # later) with no change to this login flow. The file adapter is
            # behaviour-identical to the old inline write: makedirs + utf-8
            # json.dump(indent=2, ensure_ascii=False) to _BROWSER_STATE_PATH, which
            # avoids Windows cp1252 encoding errors. ctx.storage_state() returns a
            # dict — no file I/O by Playwright — passed straight to the port.
            if verifier:
                try:
                    make_etrade_store().browser_state.save(ctx.storage_state())
                    _log.console("  [Auth] Browser state saved — future logins skip MFA.")
                except Exception as e:
                    _log.console(f"  [Auth] Could not save browser state: {e}")
            # Persistent context owns its browser — closing the context tears both down.
            try:
                ctx.close()
            except Exception as exc:
                _log.debug("etrade auth: ctx.close() in finally failed: %s", exc)

    # Always fall back to manual entry if automation couldn't capture the verifier
    if not verifier:
        if not sys.stdin.isatty():
            raise RuntimeError(
                "E*TRADE: Cannot prompt for verification code in a headless or non-interactive environment. "
                "Failing immediately to prevent background process hang."
            )

        # Human-action prompt that gates the blocking input() below — must stay visible even
        # under LOG_LEVEL=WARNING (CONSOLE is suppressed there), so use warning, not console.
        _log.warning("\nCould not auto-capture verifier. Open this URL in your browser if it isn't open:")
        _log.warning("  %s", auth_url)
        _log.warning("Log in, click Accept, then paste the code shown on screen.")
        try:
            verifier = input("Verification code: ").strip()
        except EOFError:
            raise RuntimeError(
                "E*TRADE: Cannot prompt for verification code in a headless or non-interactive environment (EOFError). "
                "Failing immediately to prevent background process hang."
            )

    return verifier


def _load_tokens_any_date(env) -> dict | None:
    """Load cached tokens regardless of issue date — for renewal attempts.

    Shim → ``make_etrade_store().tokens.load_any_date``.
    """
    return make_etrade_store().tokens.load_any_date(env)


def _get_failure_state():
    fail_path = _FAIL_STATE_PATH
    if os.path.exists(fail_path):
        try:
            with open(fail_path, "r") as f:
                return json.load(f)
        except Exception as exc:
            _log.debug("etrade: failure-state read failed: %s", exc)
    return {"consecutive_failures": 0, "last_failure_time": 0}


def check_etrade_cookie_freshness():
    """Verify that our saved Playwright browser state (cookies) is fresh.
    If it is older than 25 days, send a proactive email warning to re-auth.

    Skipped when a TOTP secret is configured: the TOTP login (_get_verifier_via_totp) uses a
    fresh browser and never reads or refreshes this file, so its age says nothing and the
    warning repeated daily on PROD.
    """
    if getattr(CFG, "etrade_totp_secret", ""):
        return
    state_path = _BROWSER_STATE_PATH
    if os.path.exists(state_path):
        try:
            mtime = os.path.getmtime(state_path)
            age_days = (time.time() - mtime) / (24 * 3600)
            if age_days > 25.0:
                _log.warning(f"🕒 [E*TRADE ALERT] Your E*TRADE Trusted Device cookies are {age_days:.1f} days old and expiring soon!")
                
                # Deduplicate email alerts: send at most once per calendar day
                state = _get_failure_state()
                today_str = _et_today()
                if state.get("last_warning_sent_date") == today_str:
                    return
                
                state["last_warning_sent_date"] = today_str
                fail_path = _FAIL_STATE_PATH
                try:
                    os.makedirs(os.path.dirname(fail_path), exist_ok=True)
                    with open(fail_path, "w") as f:
                        json.dump(state, f)
                except Exception as exc:
                    _log.debug("etrade: failure-state write failed: %s", exc)

                try:
                    msg = (
                        f"🕒 [PROACTIVE MAINTENANCE NOTICE]\n\n"
                        f"Your saved E*TRADE Trusted Device cookies are {age_days:.1f} days old (expiration threshold is 30-45 days).\n"
                        f"To prevent an automatic daily run blockage or offline lockout during active trading hours, "
                        f"please execute a manual re-authentication sync to refresh your trusted-device session state:\n\n"
                        f"  powershell command:\n"
                        f"  python -c \"import aether.etrade as e; e.get_tokens('production', allow_browser=True)\"\n\n"
                        f"Please complete this sync during after-hours."
                    )
                    notify.send_email("🕒 ALERT: E*TRADE Trusted Session Expiring Soon", msg)
                    _log.info("📧 Proactive E*TRADE session expiration warning dispatched via email.")
                except Exception as ne:
                    _log.error(f"Failed to dispatch proactive session warning email: {ne}")
        except Exception as e:
            _log.error(f"Error checking E*TRADE cookie freshness: {e}")


def get_tokens(env="sandbox", allow_browser=False, headless=False):
    """Return valid OAuth tokens, minimising browser interaction.

    Priority:
    1. Today's cached tokens → silent renewal via E*TRADE OAuth endpoint (no browser).
    2. Yesterday's cached tokens → silent renewal attempt.
    3. Silent renewal failed + saved browser state exists → headless Playwright re-auth
       using trusted-device cookies (no MFA, no human needed on most days).
    4. Browser state missing/stale → return None if allow_browser=False,
       or interactive full login if allow_browser=True.

    Return contract (-> dict | None): when allow_browser=False and every silent/headless
    path is exhausted this FAILS SOFT and returns None (it does NOT raise) so guarded
    callers can fall back (e.g. get_live_prices → Google Finance, read_accounts → Excel).
    Callers that use the returned tokens unconditionally MUST guard for None themselves.
    Only the interactive allow_browser=True path can raise (headless-environment guard).
    """
    ck, cs, username, password = _load_config(env)
    _tls_seen.failures = []             # TLS failures seen during THIS call on this thread

    # Try today's tokens (fast path — no browser)
    cached = _load_tokens(env)
    if cached:
        # Pre-Flight Active Verification (R&D #21 Unification):
        # We actively test the cached token's validity against E*TRADE's server clock.
        # If it is unauthorized (False), first try to reactivate it (a 2 h+ idle token returns 401
        # until renewed); only if it stays rejected is it soft-deleted and re-auth triggered.
        # If it is authorized (True) or indeterminate (None), we KEEP the token and attempt renewal!
        auth = _probe_token_auth(cached, env)
        if auth is False:
            reactivated = _reactivate_idle_token(cached, env)
            if reactivated:
                check_etrade_cookie_freshness()
                return reactivated
            _log.warning("🚨 [E*TRADE ALERT] E*TRADE rejected the cached token (401/403) even after a renew. Moving it to trash (recoverable)...")
            _discard_rejected_token(cached, env, "rejected-401")
            cached = None
        else:
            renewed = renew_tokens(cached, env)
            if renewed:
                check_etrade_cookie_freshness()
                return renewed
        _log.warning("E*TRADE: today's token renewal failed.")

    # Try yesterday's tokens — a renew attempt, then VERIFIED with the broker before use.
    if not cached:
        stale = _load_tokens_any_date(env)
        if stale:
            _log.info("Attempting renewal of previous-day E*TRADE tokens...")
            # The data probe is skipped BEFORE the renew (a yesterday token is expected to be
            # rejected there, which would kill it before a renew could be tried), but the RENEWED
            # token must be probed before it is returned: renew_tokens can report success on a
            # dead token (the <55-min guard-reuse makes no network call; an HTTP-OK renew
            # re-stamps issued_date_et=today). The overnight test (Data/etrade_overnight_renew.log)
            # recorded REJECTED in both runs (one post-midnight ET, one on a days-stale token) and
            # never AUTHORIZED, so trusting the renew unprobed let preflight report a dead token
            # as live. Only an explicit reject (False) falls
            # through to the mint; an indeterminate probe (None, network blip) keeps the token,
            # matching the same-day rung, so a blip can never trigger a browser.
            renewed = renew_tokens(stale, env)
            if renewed:
                if _probe_token_auth(renewed, env) is False:
                    _log.warning(
                        "E*TRADE: previous-day token renewed but the broker rejected it "
                        "(likely midnight-ET expiry). Soft-deleting to trash (recoverable) and "
                        "falling through to re-auth."
                    )
                    _discard_rejected_token(renewed, env, "rejected-after-overnight-renew")
                else:
                    _log.info("Previous-day token renewed and verified.")
                    check_etrade_cookie_freshness()
                    return renewed

    # A TLS failure in the token check or the renew is a certificate problem, not a dead token:
    # stop before the automated login (a person may still log in with allow_browser=True).
    tls_failed = _tls_failures()
    if tls_failed and not allow_browser:
        _log.error("E*TRADE: skipping automated re-auth: TLS certificate check failed "
                   f"({', '.join(dict.fromkeys(tls_failed))}). Returning None.")
        return None

    # Silent renewal exhausted — try headless Playwright with saved browser state.
    # Uses the same cross-process file lock as renew_tokens() to guarantee only ONE
    # process opens a browser even when multiple tasks fire simultaneously.
    # Gate the automated browser path on EITHER a saved browser-state file (legacy device-trust
    # mint) OR a configured TOTP secret (the headless VIP mint needs no saved browser state). Left
    # as file-only, a trashed/rotated browser_state.json would silently disable the proven TOTP
    # path even though it would work fine.
    # A token file saved on another machine (a copy of PROD's Data/) was skipped above. Logging this
    # machine in automatically would open a new session on the shared app key, which can end the
    # other machine's session. A person (allow_browser=True) may still log in here.
    foreign = None if allow_browser else FileTokenStore().foreign_host(env)
    if foreign:
        _log.warning(f"E*TRADE: the token file was saved on another machine ({foreign}); no automated "
                     "login on this one. Log in here by hand if this machine should trade.")
    # An ET weekend: nothing trades, and a token made now expires at midnight ET before Monday's
    # open, so an automated login can only add a failure (PROD 2026-11-28/29: the weekend morning
    # briefing's account read made 2 of the 3 failures that hard-blocked it). scheduled_reauth already
    # skips these days; a person (allow_browser=True) still may log in.
    weekend_skip = not allow_browser and _et_is_weekend()
    if weekend_skip:
        _log_once("weekend", f"E*TRADE: ET weekend: no automated login ({env}); the token is renewed "
                             "only, and the Sunday-night run logs in for Monday.")
    if not foreign and not weekend_skip and (os.path.exists(_BROWSER_STATE_PATH)
                                             or bool(getattr(CFG, "etrade_totp_secret", ""))):
        # Anti-ban circuit breaker (single source of truth = etrade_reauth_state.json,
        # enforced inside _login_headless). Fast-fail here for a clean log + to skip the
        # renewer setup while the breaker is cooling down; _login_headless self-gates too,
        # so this pre-check can never be the only line of defence.
        remaining = _reauth_cooldown_remaining(env)
        if remaining > 0:
            failures = _load_reauth_state(env)["consecutive_failures"]
            _log.error(
                f"E*TRADE: skipping automated re-auth — circuit breaker active "
                f"({remaining / 60:.0f} min remaining, {failures} consecutive failures). "
                f"Manual re-auth: python scripts/diagnostics/test_etrade.py {env}"
            )
        else:
            _log.info("Attempting automatic re-authentication via saved browser state...")
            lock_path = _REAUTH_LOCK_PATH
            reauth_renewer = _TokenRenewer(
                lock_path,
                renew_fn=lambda: _login_headless(ck, cs, username, password, env, headless=headless),
                load_fn=lambda: _load_tokens(env),   # date-checked: only returns today's tokens
                # ttl must exceed the browser's worst case (verifier poll is up to ~3 min +
                # login nav); a shorter ttl lets a second process treat a live winner's lock as
                # stale and launch an overlapping browser (_TokenRenewer._acquire steal path).
                lock_ttl=300,
                # A concurrent (loser) caller must not block an inline data request on the rare
                # overnight browser mint: it waits only this long, then falls back to a stale/None
                # load and the caller's own soft-fail path. The winner still mints fully inline;
                # ttl=300 (> browser worst case) guarantees the loser never opens a second browser.
                wait_timeout=int(getattr(CFG, "etrade_reauth_wait_timeout_sec", 10) or 10),
                lock_provider=_token_lock_provider(),
            )
            try:
                tokens = reauth_renewer.ensure(current_token=cached)
                if tokens and tokens.get("issued_date_et") == _et_today():
                    _log.info("E*TRADE: automatic re-authentication succeeded.")
                    return tokens
                _log.warning("E*TRADE: automatic re-authentication failed (the reason is logged above).")
            except SmsRequired:
                # Trust lapsed mid-renewal; don't swallow it as a generic error — let the
                # dedicated door (scheduled_reauth) latch sms_required and alert a human.
                raise
            except Exception as e:
                _log.warning(f"E*TRADE: headless Playwright re-auth error: {e}")

    if not allow_browser:
        # Documented contract (-> dict | None): the headless/automated path fails soft so
        # guarded callers can fall back (e.g. Google Finance pricing). Callers that use the
        # return value unconditionally MUST guard it themselves — not all of them do.
        _log.warning("E*TRADE: all automatic renewal and headless re-auth methods failed; "
                     "returning None. Run scripts/diagnostics/test_etrade.py once to re-authenticate.")
        return None

    if not sys.stdin.isatty():
        raise RuntimeError("E*TRADE: cannot re-authenticate in a headless environment.")

    _log.console("Re-authenticating with browser...")

    oauth = pyetrade.ETradeOAuth(ck, cs)
    auth_url = oauth.get_request_token()
    _log.console(f"Auth URL: {auth_url}")

    # When a software-VIP TOTP secret is configured, self-complete 2FA through the proven
    # firefox_totp path (the same choke point the automated door uses via _login_headless)
    # instead of stalling on a human typing the code into the Chromium profile — this headed
    # "wait for a person" step was the historic spinner-hang on the interactive verify. Falls
    # back to the persistent-profile browser only when no secret is set (the supervised monthly
    # SMS bootstrap / re-seed, which re-proves device trust).
    totp_secret = getattr(CFG, "etrade_totp_secret", "") or ""
    if totp_secret:
        verifier_code = _get_verifier_via_totp(
            auth_url, username, password, totp_secret, headless=headless,
        )
    else:
        verifier_code = _get_tokens_via_playwright(
            auth_url, username, password,
            headless=headless,
        )
    # Redacted: this is captured to a served task-run log by POST /api/etrade/reauth, so log
    # only whether a verifier was captured, never the one-time-use code itself.
    _log.info("Verifier %s", "captured" if verifier_code else "not captured")

    tokens = oauth.get_access_token(verifier_code)
    _save_tokens(tokens, env)
    # A successful human re-auth clears the automated-reauth circuit breaker, so scheduled
    # jobs resume normal operation without waiting out any residual cooldown.
    reset_reauth_circuit_breaker(env)
    # A clean interactive mint through the profile browser (re-)proves device trust, so the
    # automated daily door is armed again after a monthly SMS bootstrap.
    _set_profile_trust(env, "trusted")
    _log.console("Tokens saved to cache.")
    return tokens


def _breaker_summary(env: str = "production", *, state: dict | None = None) -> dict:
    """JSON-friendly snapshot of the automated-reauth breaker for the re-auth result dict.
    Pass an already-loaded `state` to reuse a single read of the breaker file (else it reads
    its own)."""
    st = state if state is not None else _load_reauth_state(env)
    return {
        "consecutive_failures": st["consecutive_failures"],
        "cooldown_remaining_min": round(_cooldown_remaining_from_state(st) / 60, 1),
        # True once the streak has reached the hard-block threshold: the automated door is stopped
        # (not merely cooling) until a human re-auths. Flows to /api/health + the web badge.
        "blocked": _is_blocked(st),
    }


def reauthenticate(env: str = "production", bootstrap: bool = False, headless: bool = False) -> dict:
    """Human-initiated full E*TRADE re-auth — the single core every front door calls
    (CLI `etrade-login`, POST /api/etrade/reauth, web button).

    Drives the persistent-Chrome-profile engine (_CHROME_PROFILE_DIR): Akamai's rolling
    sensor cookies and E*TRADE's device-trust live in a real profile jar that survives across
    runs, so the daily happy path needs no manual verifier/OTP paste. A rare one-time
    supervised bootstrap re-seeds device trust when it lapses (a human enters the SMS OTP and
    checks "remember this device"); after that the trust window carries the zero-touch runs.

    bootstrap=True forces a headed browser (a human must be present for the OTP). Returns a
    JSON-serializable dict so the HTTP endpoint and CLI render it uniformly. This is the
    HUMAN door. The scheduler now has its OWN dedicated automated door, scheduled_reauth(),
    which is gated by the persistent-profile trust marker + circuit breaker + a once/day guard
    and never opens a browser while trust is down — so the anti-ban contract holds: an
    unattended browser opens at most once/day, only through that door, only while trusted.
    """
    if bootstrap:
        headless = False   # a human must watch to enter the one-time OTP that re-seeds trust
    # breaker_state is filled in on every return path below (post get_tokens, so it reflects
    # the attempt); no eager snapshot here — it would just be overwritten.
    result = {
        "ok": False, "env": env, "bootstrap": bootstrap, "issued_date_et": None,
        "has_token": False, "quote_ok": False, "breaker_state": None,
        "message": "",
    }
    try:
        tokens = get_tokens(env, allow_browser=True, headless=headless)
    except Exception as e:
        result["message"] = f"re-auth raised: {e}"
        result["breaker_state"] = _breaker_summary(env)
        return result

    if not tokens:
        result["message"] = ("re-auth failed — no token minted. If the circuit breaker is "
                             "cooling down, wait it out or reset_reauth_circuit_breaker(); "
                             "otherwise re-run supervised with bootstrap=True.")
        result["breaker_state"] = _breaker_summary(env)
        return result

    result["has_token"] = True
    result["issued_date_et"] = tokens.get("issued_date_et")

    # Light live smoke check — a real AAPL quote proves the minted token actually authorizes
    # (mirrors scripts/diagnostics/test_etrade.py). A token that saves but can't quote is a FAIL.
    try:
        market = get_market(tokens, env)
        data = market.get_quote(["AAPL"], resp_format="json")
        quotes = _walk(data, "QuoteData")
        px = _last_trade(quotes[0]) if quotes else 0.0
        result["quote_ok"] = px > 0
        if px > 0:
            result["aapl"] = px
    except Exception as e:
        result["message"] = f"token minted but smoke quote failed: {e}"

    result["breaker_state"] = _breaker_summary(env)
    result["ok"] = result["has_token"] and result["quote_ok"]
    if result["ok"] and not result["message"]:
        result["message"] = f"E*TRADE {env} re-authenticated; token issued {result['issued_date_et']}."
    return result


def _dead_token_gate(trust: str, cooling: bool, blocked: bool = False):
    """Classify why a dead/absent token can't be auto-refreshed right now — the single
    definition of the trust->breaker gate, shared by the read-only classifier auth_status()
    and the acting door scheduled_reauth().

    Returns (reason, needs_manual, can_auto):
      * trust lapsed (sms_required/unseeded) -> a human must re-seed the profile.
      * blocked (>= failure threshold)       -> a true stop; a human must re-auth (resets count).
      * breaker cooling                       -> neither human nor automation acts yet.
      * trusted + breaker clear (reason=None) -> the automated door can refresh unattended.
    trust's non-'trusted' values equal the AuthReason.SMS_REQUIRED/UNSEEDED strings, so they
    are returned verbatim as the reason. `blocked` outranks a plain `cooling` because it needs a
    human, not just the passage of time — it reports its own AuthReason.BLOCKED (distinct from the
    self-elapsing BREAKER) with needs_manual=True.
    """
    if trust in ("sms_required", "unseeded"):
        return trust, True, False
    if blocked:
        return AuthReason.BLOCKED, True, False
    if cooling:
        return AuthReason.BREAKER, False, False
    return None, False, True


def _auth_summary(env: str, r: dict) -> str:
    """Human one-liner for an auth_status verdict — points at the exact next action."""
    state = r["state"]
    boot = "`aether etrade-login --bootstrap`"
    if state == AuthReason.LIVE:
        probe = r["probe"]
        if probe == "authorized":
            return f"E*TRADE {env}: authorized (broker-confirmed)."
        if probe == "indeterminate":
            return (f"E*TRADE {env}: token present; broker probe inconclusive (transient) — "
                    f"treating as live.")
        return f"E*TRADE {env}: token valid (issued today)."
    if state == AuthReason.MISSING:
        return (f"E*TRADE {env}: no token — supervised bootstrap required ({boot})."
                if r["needs_manual_auth"]
                else f"E*TRADE {env}: no token — the daily automated re-auth will mint one.")
    if state == AuthReason.EXPIRED:
        return f"E*TRADE {env}: token expired — the daily automated re-auth will refresh it."
    if state == AuthReason.SMS_REQUIRED:
        return f"E*TRADE {env}: device trust lapsed — a one-time SMS bootstrap is required ({boot})."
    if state == AuthReason.UNSEEDED:
        return f"E*TRADE {env}: profile not seeded — a supervised bootstrap is required ({boot})."
    if state == AuthReason.BLOCKED:
        return (f"E*TRADE {env}: automated re-auth BLOCKED after "
                f"{r['breaker']['consecutive_failures']} consecutive failures — manual "
                f"re-auth required ({boot}).")
    if state == AuthReason.BREAKER:
        return (f"E*TRADE {env}: automated re-auth cooling down "
                f"({r['breaker']['cooldown_remaining_min']} min left).")
    return f"E*TRADE {env}: {state}."


def auth_status(env: str = "production", *, probe: bool = False) -> dict:
    """Read-only E*TRADE auth-state classifier, shared by every surface (the /api/etrade/status
    endpoint, the /api/health embed, and the `server.py etrade-status` CLI all call this function).
    The read-only mirror of the automated door scheduled_reauth(): it reuses the AuthReason
    vocabulary and the _dead_token_gate trust/breaker gate, but NEVER opens a browser.

    Local-check -> refresh -> probe ladder (mirrors scheduled_reauth's renew-first order):
      * probe=False (default) -> pure-local: no network, no mutation. Cheap enough to embed in
        a frequently-polled health blob; the trust/breaker state alone already surfaces whether
        a human bootstrap is needed.
      * probe=True -> for a SAME-DAY token, first REFRESH via the ban-free HTTP renew (fixes the
        2 h idle timeout cheaply), then PROBE the refreshed token against the broker
        (_probe_token_auth) for ground truth. A previous-day token is an overnight/midnight-ET
        hard expiry that renew cannot bridge, so it is ruled dead locally with NO wasted probe.

    Returns a JSON-serializable dict. Every non-live state carries needs_manual_auth /
    can_auto_reauth so any caller decides what to do without re-deriving the state machine.
    """
    trust   = _profile_trust_state(env)
    _bstate = _load_reauth_state(env)          # one read of the breaker file, reused below
    breaker = _breaker_summary(env, state=_bstate)
    # Cool off the RAW remaining seconds, not the display-rounded cooldown_remaining_min (rounded
    # to 1 decimal, so it reads clear for the last ~3 s of a cooldown that scheduled_reauth still
    # honors) — derived from the same loaded state, so no extra read and no rounding drift.
    cooling = _cooldown_remaining_from_state(_bstate) > 0
    blocked = _is_blocked(_bstate)
    tokens  = _load_tokens_any_date(env)
    issued  = tokens.get("issued_date_et") if tokens else None
    is_today = bool(tokens) and issued == _et_today()

    result = {
        "env": env,
        "state": None,
        "reason": None,
        "needs_manual_auth": False,
        "can_auto_reauth": False,
        "token": {"present": bool(tokens), "issued_date_et": issued, "is_today": is_today},
        "trust": trust,
        "breaker": breaker,
        "probe": "skipped",
        "checked_at_et": _et_now(),
        "summary": "",
    }

    def _finalize(state, reason, *, needs_manual, can_auto):
        result["state"] = state
        result["reason"] = reason
        result["needs_manual_auth"] = needs_manual
        result["can_auto_reauth"] = can_auto
        result["summary"] = _auth_summary(env, result)
        return result

    def _dead(state):
        # Token is absent or dead. Why it can't be auto-refreshed is the SAME trust->breaker gate
        # scheduled_reauth uses, via the shared _dead_token_gate. reason=None means trusted+clear:
        # report the raw dead-state (missing/expired) and let the automated door fix it.
        gate_reason, needs_manual, can_auto = _dead_token_gate(trust, cooling, blocked)
        st = gate_reason or state
        return _finalize(st, st, needs_manual=needs_manual, can_auto=can_auto)

    # 1. Local, no network.
    if not tokens:
        return _dead(AuthReason.MISSING)
    if not is_today:
        # Previous-day token = overnight/midnight-ET hard expiry; renew cannot bridge it and a
        # probe would only confirm rejected -> rule dead locally, skip both refresh and probe.
        return _dead(AuthReason.EXPIRED)
    if not probe:
        # Same-day token, cheap path: valid per local record (no network touched).
        return _finalize(AuthReason.LIVE, AuthReason.LIVE, needs_manual=False, can_auto=False)

    # 2. Refresh (same-day, ban-free HTTP; the 55-min guard reuses a fresh token with no call).
    orig_saved_at = tokens.get("saved_at")
    renewed = renew_tokens(tokens, env)
    live_tokens = renewed or tokens
    # A real renew stamps a new saved_at (renew_tokens); a <55-min guard-reuse returns the same
    # token with saved_at unchanged. Comparing saved_at — not re-checking the 55-min threshold
    # (a second source of truth) and not just bool(renewed) (true for a reuse too) — is what
    # separates a genuine refresh from a reuse, so RENEWED means the token really changed.
    did_renew = bool(renewed) and live_tokens.get("saved_at") != orig_saved_at

    # 3. Probe the (possibly-renewed) token for broker ground truth.
    verdict = _probe_token_auth(live_tokens, env)
    if verdict is True:
        result["probe"] = "authorized"
        reason = AuthReason.RENEWED if did_renew else AuthReason.LIVE
        return _finalize(AuthReason.LIVE, reason, needs_manual=False, can_auto=False)
    if verdict is False:
        result["probe"] = "rejected"
        return _dead(AuthReason.EXPIRED)
    # None -> transient/indeterminate: never downgrade a same-day token on a blip.
    result["probe"] = "indeterminate"
    return _finalize(AuthReason.LIVE, AuthReason.INDETERMINATE, needs_manual=False, can_auto=False)


def scheduled_reauth(env: str = "production", *, weekend_mint: bool = True) -> dict:
    """The ONE automated (unattended) E*TRADE re-auth door — safe by construction.

    Called by the daily Task-Scheduler entry (server.py `etrade-reauth --scheduled`), the
    watchdog catch-up, preflight, goal_sentry, scripts/etrade_reauth.py and the admin
    scheduled-reauth endpoint. Opens a browser at most ONCE per invocation, and only when ALL
    of these hold, in order:
      1. keep_alive() couldn't renew a live same-day token (pure HTTP, no browser). If it
         could, we return renewed with NO browser.
      1b. It's not an ET weekend, or weekend_mint is True. Scheduled callers pass
         weekend_mint=False, because a token made on Saturday or Sunday expires before the
         market opens; they get reason 'weekend' and no browser. Manual callers keep the
         default, so a person can still log in on a weekend.
      2. The persistent-profile trust marker reads 'trusted'. If it is 'sms_required' or
         'unseeded', we open NO browser and return that reason so the caller alerts a human.
      3. The circuit breaker isn't cooling.
    Only then does it call _login_headless() DIRECTLY (the single breaker/trust choke point) —
    not get_tokens()'s priority-3 ladder, which many non-scheduled callers (pricing) hit and
    must never pop a browser through. A headless OTP wall raises SmsRequired, which latches the
    marker to 'sms_required' (no more automated browsers until a human bootstraps) and reports.

    The "at most one browser per day" property is not a standalone gate but an emergent one:
    step 1 renews any live same-day token first (so a fresh mint is reused, not re-opened); a
    failed attempt arms the breaker (step 3 blocks the rest of the day); and an OTP wall latches
    'sms_required' (step 2 blocks it) — so after any outcome of the first open, same-day reruns
    do not open a second browser.

    Returns a JSON-serializable dict: {ok, env, reason, browser_opened, ...}. `reason` is one of:
    renewed | reauthed | sms_required | unseeded | breaker | blocked | in_progress | weekend |
    foreign_token | failed.
    (`in_progress` = another mint held the single-flight lock, so this call opened no browser;
    `blocked` = the hard-block threshold was hit, so a human must re-auth — distinct from the
    self-elapsing `breaker` cooldown.)
    """
    result = {"ok": False, "env": env, "reason": "", "browser_opened": False,
              "issued_date_et": None, "breaker_state": None}

    # 1. Renew-first: a still-live same-day token needs no browser at all (ban-free HTTP).
    alive = keep_alive(env)
    if alive:
        result.update(ok=True, reason=AuthReason.RENEWED, issued_date_et=alive.get("issued_date_et"))
        result["breaker_state"] = _breaker_summary(env)
        return result

    # 1b. Scheduled caller on an ET weekend: renew only, don't log in.
    if not weekend_mint and _et_is_weekend():
        result["reason"] = AuthReason.WEEKEND
        result["breaker_state"] = _breaker_summary(env)
        return result

    # 1c. Scheduled caller, and the token file came from another machine: no automated login here
    # (a new session on the shared app key can end the other machine's). The manual door may log in.
    if not weekend_mint and FileTokenStore().foreign_host(env):
        result["reason"] = AuthReason.FOREIGN_TOKEN
        result["breaker_state"] = _breaker_summary(env)
        return result

    # 2-3. Token is dead. The automated door opens a browser ONLY while the profile is trusted
    # AND the breaker is clear — the SAME gate the read-only auth_status reports, via the shared
    # _dead_token_gate (trust lapse 'sms_required'/'unseeded' -> no browser, awaiting a human;
    # cooling -> 'breaker'). reason=None means both gates are open.
    #
    # TOTP override: a configured software-TOTP secret self-completes MFA on every cold run, so
    # there is no SMS wall and no persistent device-trust to lapse — the trust marker is moot.
    # Treat a TOTP-configured env as 'trusted' so the door isn't blocked on 'unseeded'. The
    # breaker gate below still applies (ban-safety unchanged).
    trust = "trusted" if (getattr(CFG, "etrade_totp_secret", "") or "") else _profile_trust_state(env)
    _bstate = _load_reauth_state(env)          # one read, reused for the gate + summary below
    blocked = _is_blocked(_bstate)
    # Cooling via the mockable seam (tests patch _reauth_cooldown_remaining); blocked from the
    # already-loaded state so the hard-stop is independent of the cooldown clock.
    gate_reason, _needs_manual, _can_auto = _dead_token_gate(
        trust, _reauth_cooldown_remaining(env) > 0, blocked)
    if gate_reason is not None:
        if blocked:
            # Hard-blocked: re-surface the throttled alert (no-op if already sent this episode).
            _maybe_alert_reauth_blocked(env, state=_bstate)
        result["reason"] = gate_reason
        result["breaker_state"] = _breaker_summary(env, state=_bstate)
        return result

    # All gates passed → the one allowed automated browser open, through the breaker choke point.
    # Non-blocking single-flight on the SAME lock get_tokens' lazy path uses: a scheduled/CLI/
    # button trigger and a concurrent lazy mint can never open two browsers. A loser reports
    # in_progress (not a false failure) and opens nothing; the lock's ttl reclaims a crashed
    # holder so this can't wedge forever.
    ck, cs, username, password = _load_config(env)
    # Through the LockProvider port (PR #118): a file O_EXCL lock today, a DB row-lease across pods
    # later, with zero change here. The full path resolves verbatim, honoring AETHER_DATA_DIR.
    with make_etrade_store().lock.single_flight(_REAUTH_LOCK_PATH, ttl=300) as won:
        if not won:
            result.update(reason=AuthReason.IN_PROGRESS)
            result["breaker_state"] = _breaker_summary(env)
            return result
        try:
            tokens = _login_headless(ck, cs, username, password, env, headless=_scheduled_headless())
        except SmsRequired:
            # Trust lapsed: the browser+login worked but E*TRADE demanded an OTP. Latch the marker
            # so NO further automated browser opens until a human re-seeds; breaker already cleared.
            _set_profile_trust(env, "sms_required")
            result.update(reason=AuthReason.SMS_REQUIRED, browser_opened=True)
            result["breaker_state"] = _breaker_summary(env)
            return result

        result["browser_opened"] = True
        if tokens:
            result.update(ok=True, reason=AuthReason.REAUTHED, issued_date_et=tokens.get("issued_date_et"))
        else:
            # _login_headless already escalated the breaker (or was suppressed by it) and, if the
            # streak reached the threshold, fired the blocked alert at its own failure site.
            result["reason"] = AuthReason.FAILED
        result["breaker_state"] = _breaker_summary(env)
        return result


# ---------------------------------------------------------------------------
# Portfolio helpers
# ---------------------------------------------------------------------------

def _walk(d, key):
    """Safely extract a list for `key` from arbitrarily nested dicts."""
    if isinstance(d, dict):
        for k, v in d.items():
            if k == key:
                return v if isinstance(v, list) else [v]
            r = _walk(v, key)
            if r:
                return r
    return []


def account_keys(tokens, env="sandbox") -> dict:
    """{last 4 digits: accountIdKey} for every account the broker lists. Read-only."""
    raw = get_accounts(tokens, env).list_accounts(resp_format="json")
    return {str(a.get("accountId", ""))[-4:]: a.get("accountIdKey")
            for a in _walk(raw, "Account") if a.get("accountIdKey")}


def position_lots(tokens, symbol, account_key, env="sandbox") -> list:
    """The broker's tax lots of ``symbol`` in one account (raw PositionLot dicts). Read-only."""
    resp = get_accounts(tokens, env).get_portfolio_position_lot(symbol, account_key, resp_format="json")
    return _walk(resp, "PositionLot")


def get_orders(tokens, env=None):
    if env is None:
        env = tokens.get("env", "sandbox")
    ck, cs, _, _ = _load_config(env)
    return pyetrade.ETradeOrder(ck, cs, tokens["oauth_token"], tokens["oauth_token_secret"], dev=(env == "sandbox"))


def _et_time(ms) -> str | None:
    """E*TRADE epoch milliseconds -> 'YYYY-MM-DD HH:MM' in New York time, None when missing."""
    try:
        ms = float(ms)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return datetime.datetime.fromtimestamp(ms / 1000, ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M")


def normalize_orders(resp) -> list[dict]:
    """Flat rows, one per order leg, from a list_orders response. Pure.

    ``executed`` and ``avg_price`` are kept only when shares were filled: the broker fills those fields
    with unrelated values on expired and cancelled orders (seen 2026-11-30)."""
    rows = []
    for order in _walk(resp, "Order"):
        for d in order.get("OrderDetail") or []:
            for leg in d.get("Instrument") or []:
                filled = float(leg.get("filledQuantity") or 0)
                rows.append({
                    "order_id": order.get("orderId"),
                    "placed": _et_time(d.get("placedTime")),
                    "status": d.get("status"),
                    "action": leg.get("orderAction"),
                    "symbol": (leg.get("Product") or {}).get("symbol"),
                    "security_type": (leg.get("Product") or {}).get("securityType"),
                    "ordered": float(leg.get("orderedQuantity") or 0),
                    "filled": filled,
                    "avg_price": float(leg["averageExecutionPrice"]) if filled and leg.get("averageExecutionPrice") else None,
                    "price_type": d.get("priceType"),
                    "limit": float(d["limitPrice"]) if d.get("limitPrice") else None,
                    "term": d.get("orderTerm"),
                    "executed": _et_time(d.get("executedTime")) if filled else None,
                })
    return rows


def list_orders(tokens, account_key, from_date=None, to_date=None, status=None, env="sandbox",
                max_pages: int = 10) -> list[dict]:
    """One account's orders as normalize_orders rows, newest first. Read-only (GET .../orders).

    from_date / to_date: datetime.date or datetime (the broker wants both or neither). status: OPEN,
    EXECUTED, CANCELLED, EXPIRED, ... Follows the response's marker up to max_pages pages of 100."""
    def _dt(x):
        if x is None or isinstance(x, datetime.datetime):
            return x
        return datetime.datetime(x.year, x.month, x.day)
    if (from_date is None) != (to_date is None):
        raise ValueError("list_orders: give both from_date and to_date, or neither")
    api, rows, marker = get_orders(tokens, env), [], None
    for _ in range(max_pages):
        resp = api.list_orders(account_key, marker=marker, count=100, status=status,
                               from_date=_dt(from_date), to_date=_dt(to_date), resp_format="json")
        rows += normalize_orders(resp)
        marker = ((resp or {}).get("OrdersResponse") or {}).get("marker")
        if not marker:
            break
    return rows


def _last_trade(container, key="All") -> float:
    """lastTrade out of an E*TRADE quote node as a float, 0.0 if missing/blank.

    The price lives under a sub-object — `All` on a market quote, `Quick` on a portfolio
    position — so callers pass the enclosing node and the sub-object key.
    """
    return float((container.get(key) or {}).get("lastTrade", 0) or 0)


def fetch_positions(tokens, env="sandbox") -> list[dict]:
    """Return open positions across all accounts as flat dicts."""
    accts = get_accounts(tokens, env)
    raw   = accts.list_accounts(resp_format="json")
    acct_list = (raw.get("AccountListResponse", {})
                    .get("Accounts", {}).get("Account", []))
    if isinstance(acct_list, dict):
        acct_list = [acct_list]
    out = []
    for acct in acct_list:
        key = acct.get("accountIdKey", "")
        if not key:
            continue
        try:
            port = accts.get_account_portfolio(key, resp_format="json")
        except Exception:
            continue
        for ap in _walk(port, "AccountPortfolio"):
            for pos in _walk(ap, "Position"):
                sym  = pos.get("symbolDescription", "").strip().upper()
                qty  = float(pos.get("quantity",    0) or 0)
                cost = float(pos.get("costPerShare", 0) or 0)
                mval = float(pos.get("marketValue",  0) or 0)
                px   = _last_trade(pos, "Quick")
                date_ms = int(pos.get("dateAcquired", 0) or 0)
                acq_date = (datetime.datetime
                            .fromtimestamp(date_ms / 1000, tz=datetime.timezone.utc)
                            .date()) if date_ms else None
                acct_id   = acct.get("accountId", "")
                acct_last4 = acct_id[-4:] if len(acct_id) >= 4 else acct_id
                if sym:
                    out.append({
                        "symbol":        sym,
                        "qty":           qty,
                        "cost":          cost,
                        "price":         px or (mval / qty if qty else 0),
                        "mval":          mval,
                        "date_acquired": acq_date,
                        "account_last4": acct_last4,
                    })
    return out


def fetch_quotes(tokens, symbols: list[str], env="sandbox") -> dict[str, float]:
    """Return {SYMBOL: last_price} for the given symbols. Batches to 25 per request."""
    if not symbols:
        return {}
    market = get_market(tokens, env)
    out: dict[str, float] = {}
    # E*TRADE limits quote requests to 25 symbols per call
    for i in range(0, len(symbols), 25):
        batch = symbols[i:i + 25]
        try:
            data = market.get_quote(batch, resp_format="json")
            for q in _walk(data, "QuoteData"):
                sym = q.get("Product", {}).get("symbol", "").upper()
                px  = _last_trade(q)
                if sym and px:
                    out[sym] = px
        except Exception as e:
            # Still return what the other batches got, but say why this one is missing: a 401
            # (dead token) used to come back as a silent {} (2026-11-03).
            _log.warning(f"E*TRADE quotes failed for {len(batch)} symbols ({', '.join(batch[:5])}"
                         f"{' ...' if len(batch) > 5 else ''}): {e}")
            continue
    return out


# ---------------------------------------------------------------------------
# API object factories
# ---------------------------------------------------------------------------

def get_market(tokens, env=None):
    if env is None:
        env = tokens.get("env", "sandbox")
    ck, cs, _, _ = _load_config(env)
    return pyetrade.ETradeMarket(ck, cs, tokens["oauth_token"], tokens["oauth_token_secret"], dev=(env == "sandbox"))


def get_accounts(tokens, env=None):
    if env is None:
        env = tokens.get("env", "sandbox")
    ck, cs, _, _ = _load_config(env)
    return pyetrade.ETradeAccounts(ck, cs, tokens["oauth_token"], tokens["oauth_token_secret"], dev=(env == "sandbox"))


def is_market_open_now(tokens, env="production") -> bool | None:
    """
    Antifragile market status check. Uses a two-factor verification:
    1. Queries the official E*TRADE /v1/market/clock.json API.
    2. Empirically verifies that the SPY ETF has traded today.
    Returns True (Open), False (Closed/Holiday), or None when neither check could be read
    (network failure, an expired token's 401, a 5xx): "open" needs at least one check confirming
    it. It used to fall through to True when both calls failed (found 2026-11-11 with a dead token).
    """
    ck, cs, _, _ = _load_config(env)
    session = OAuth1Session(ck, cs, tokens["oauth_token"], tokens["oauth_token_secret"])
    
    try:
        # Factor 1: Official Market Clock API
        clock_url = "https://api.etrade.com/v1/market/clock.json"
        clock_r = session.get(clock_url, timeout=10)
        confirmed = False
        if clock_r.ok:
            clock_data = clock_r.json()
            status = clock_data.get("ClockResponse", {}).get("currentStatus")
            if status and status != "REGULAR":
                return False  # Clock explicitly says closed, pre-market, or after-hours
            confirmed = status == "REGULAR"
        
        # Factor 2: Empirical SPY Quote Timestamp Check
        quote_url = "https://api.etrade.com/v1/market/quote/SPY.json"
        quote_r = session.get(quote_url, timeout=10)
        if quote_r.ok:
            quote_data = quote_r.json().get("QuoteResponse", {}).get("QuoteData", [])
            if quote_data:
                dt_utc = quote_data[0].get("dateTimeUTC")
                if dt_utc:
                    trade_time = datetime.datetime.fromtimestamp(dt_utc, pytz.timezone("America/New_York"))
                    now_ny = datetime.datetime.now(pytz.timezone("America/New_York"))
                    
                    # If the trade did NOT happen today, the market is closed (e.g. holiday)
                    if trade_time.date() != now_ny.date():
                        return False
                    confirmed = True

        # Open only when a check confirmed it and neither said closed; nothing readable -> unknown.
        return True if confirmed else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Object facade (encapsulation / extensibility)
# ---------------------------------------------------------------------------
# Imported at the BOTTOM, after every free function/constant above is defined, so
# these submodules can `from aether import etrade` and resolve a fully-initialised
# package. They touch the package only at call time, so there is no circular-import
# hazard. The proven free-function API above is UNCHANGED and remains the back-compat
# seam every test patches; ETradeClient is the new front door that delegates to it.
from aether.etrade.client import (  # noqa: E402
    ETradeClient,
    ETradeError,
    RoleNotPermitted,
)
from aether.etrade.store import (  # noqa: E402
    BrowserStateStore,
    EtradeStore,
    FileTokenStore,
    ReauthStateStore,
    TokenStore,
    make_etrade_store,
)


# Forward-facing public API of the package: the object front door + store types.
# The free functions above stay reachable as module attributes (the back-compat
# seam every test patches); __all__ only governs `from aether.etrade import *`
# and resolves the re-export so the names above aren't flagged as unused.
__all__ = [
    "ETradeClient",
    "ETradeError",
    "RoleNotPermitted",
    "make_etrade_store",
    "EtradeStore",
    "TokenStore",
    "BrowserStateStore",
    "ReauthStateStore",
]


# ---------------------------------------------------------------------------
# Quick test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tokens = get_tokens()  # -> dict | None (fails soft); use scripts/diagnostics/test_etrade.py to re-auth
    if tokens is None:
        raise SystemExit(
            "E*TRADE tokens unavailable (expired / re-auth needed). "
            "Run: python scripts/diagnostics/test_etrade.py production"
        )

    _log.console("\n--- Quote: AAPL ---")
    market = get_market(tokens)
    _log.console(market.get_quote(["AAPL"], resp_format="json"))

    _log.console("\n--- Accounts ---")
    accts = get_accounts(tokens)
    _log.console(accts.list_accounts(resp_format="json"))
