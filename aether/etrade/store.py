"""Persistence layer for the E*TRADE service — Ports & Adapters (hexagonal).

WHY THIS EXISTS
---------------
Today every piece of E*TRADE state lives in a raw JSON file under ``Data/``:

    Data/etrade_tokens.json          OAuth access token + secret (SECRET)
    Data/etrade_browser_state.json   Playwright trusted-device cookies (SECRET)
    Data/etrade_reauth_state.json    re-auth circuit-breaker counters (non-secret)

That is fine for a single process on one box, but it blocks (a) a clean migration
to a shared database and (b) running the auth plane and a scaled data plane as
separate k8s pods. This module defines **ports** (abstract interfaces) for each
kind of state plus a **file adapter** (the default) and the ``store_db`` adapter — selected
by ``make_etrade_store`` via the explicit ``AETHER_ETRADE_STORE=db`` opt-in with *zero*
call-site changes. With the opt-in, every machine shares one E*TRADE login (token, re-auth
counters, locks) through ``database.url``, and falls back to its own files when the database
can't be reached (``_with_file_fallback``; PROD review 2026-11-13).

DESIGN NOTES
------------
* The **token and reauth** file adapters **own the JSON I/O** — the ``_TOKEN_PATH`` /
  ``_REAUTH_STATE_PATH`` load/save logic lives here, in the adapter. The legacy
  ``aether.etrade`` free functions (``_load_tokens`` / ``_save_tokens`` /
  ``_load_reauth_state`` …) are now **thin shims that delegate to these adapters** —
  the dependency arrow was inverted so the store is the single home of the logic ahead
  of retiring the free-function surface entirely. To keep the core's non-negotiable
  test seams working, the adapters still touch the package lazily at call time for
  everything seam-bearing:
    - path constants (``_TOKEN_PATH`` / ``_reauth_state_path`` …) and helpers
      (``_et_today`` / ``_log`` / ``notify``) are read off the package **at call
      time**, so a test that reassigns ``etrade._TOKEN_PATH`` (or patches
      ``etrade._et_today``) redirects the store too;
    - existence checks and deletion go through the package's ``os`` object, so
      ``mock.patch.object(etrade.os.path, "exists")`` / ``(etrade.os, "remove")``
      still intercept.
  ``FileBrowserStateStore`` reads/writes ``_BROWSER_STATE_PATH`` directly (the core
  never exposed a standalone browser-state load/save function — that I/O is inline in
  the Playwright login flow); it too reads the path constant at call time.
* **Secrets never go in a plain DB table.** The DB adapter (future) persists only
  the *non-secret* rows — circuit-breaker state. OAuth secrets and browser state
  stay in a k8s Secret / envelope-encrypted blob. The port split below marks
  each store SECRET or SHAREABLE.
* **Cross-process mutual exclusion is a port too** (``LockProvider``): the "only one
  browser mint ever opens" guarantee — a local ``O_EXCL`` lock file today, a DB
  row-lease across pods later. The file adapter wraps the *same* ``token_renewer``
  lock primitive the reauth single-flight already uses, so both share one lock
  behaviour on one file rather than drifting into two copies.
* Adapters touch the package lazily (inside methods), never at import time, so
  ``aether.etrade.__init__`` can import this module from its own bottom without a
  circular-import hazard.
"""
from __future__ import annotations

import abc
import contextlib
import json
import os
import socket
import time
from typing import Optional


def _pkg():
    """Return the fully-initialised ``aether.etrade`` package (lazy, call-time).

    Imported inside methods so this module can be imported *from* the package's
    ``__init__`` without a partially-initialised-module problem.
    """
    from aether import etrade as _p
    return _p


class StoreUnavailable(RuntimeError):
    """The shared (DB) store can't be reached or used. The fallback wrapper turns it into a
    local-file operation plus one warning; nothing else catches it."""


# ===========================================================================
# Ports (abstract interfaces) + their record schemas
# ===========================================================================

class TokenStore(abc.ABC):
    """OAuth access token + secret.  **SECRET — never persisted to a plain DB table.**

    Record schema::

        env             str    "sandbox" | "production"
        oauth_token     str    OAuth1 access token          (SECRET)
        oauth_token_secret str OAuth1 access token secret   (SECRET)
        saved_at        float  epoch seconds of last write/renew
        issued_date_et  str    ISO date (America/New_York) the token was issued
        generation      int    monotonically increasing version (rotation guard)
    """

    @abc.abstractmethod
    def load(self, env: str) -> Optional[dict]:
        """Today's token for ``env`` (same-day ET guard), else None."""

    @abc.abstractmethod
    def load_any_date(self, env: str) -> Optional[dict]:
        """Token for ``env`` regardless of issue date (for renewal attempts)."""

    @abc.abstractmethod
    def save(self, tokens: dict, env: str) -> None:
        """Persist tokens, stamping env / saved_at / issued_date_et."""

    @abc.abstractmethod
    def delete(self, env: Optional[str] = None, if_token: Optional[str] = None) -> None:
        """Remove the cached token (e.g. on explicit 401/403 rejection). A shared store deletes only
        while it still holds ``if_token``, so one machine never deletes another's newer token."""


class BrowserStateStore(abc.ABC):
    """Playwright storage_state (trusted-device cookies).  **SECRET.**

    Record schema: opaque Playwright ``storage_state`` blob (cookies + origins).
    """

    @abc.abstractmethod
    def exists(self) -> bool: ...

    @abc.abstractmethod
    def load(self) -> Optional[dict]: ...

    @abc.abstractmethod
    def save(self, blob: dict) -> None: ...


class ReauthStateStore(abc.ABC):
    """Automated-reauth circuit-breaker counters.  **SHAREABLE (non-secret).**

    Record schema (per env)::

        env                  str
        consecutive_failures int
        last_attempt         float  epoch seconds
        cooldown_until       float  epoch seconds (0 = gate open)
    """

    @abc.abstractmethod
    def load(self, env: str = "production") -> dict: ...

    @abc.abstractmethod
    def save(self, state: dict, env: str = "production") -> None: ...

    @abc.abstractmethod
    def reset(self, env: str = "production") -> None: ...


# Default lock lease (seconds) for ``LockProvider.single_flight`` (the reauth door's lease) —
# kept as a local literal because this module imports ``token_renewer`` lazily (inside
# methods) to avoid an import-time circular with ``aether.etrade.__init__``.
_DEFAULT_LOCK_TTL = 300


class LockHandle:
    """Opaque token returned by ``LockProvider.acquire`` and handed back to
    ``release``. Carries whatever the adapter needs to let go of the lock:

        name  str  the logical lock name the caller asked for
        path  str  file adapter: the resolved lock-file path
        fd    int  file adapter: the open O_EXCL descriptor

    A DB row-lease adapter would instead stash a lease id / row key here — the
    caller never inspects the handle, so the shape is adapter-private.
    """

    __slots__ = ("name", "path", "fd", "owner")

    def __init__(self, name: str, path: Optional[str] = None, fd: Optional[int] = None,
                 owner: Optional[str] = None):
        self.name = name
        self.path = path
        self.fd = fd
        self.owner = owner   # DB row-lease adapter: the lease owner it must match on release


class LockProvider(abc.ABC):
    """Cross-process mutual exclusion.  **SHAREABLE (non-secret).**

    The port that guarantees "only one browser mint ever opens" — today via an
    ``O_EXCL`` lock file on one box, later via a DB row-lease across pods, with
    **zero call-site changes**. ``acquire`` is *non-blocking*: it hands a
    :class:`LockHandle` to exactly one winner and ``None`` to every concurrent
    caller (the loser must NOT start a second copy of the guarded work).
    """

    @abc.abstractmethod
    def acquire(self, name: str, ttl: int = _DEFAULT_LOCK_TTL) -> Optional[LockHandle]:
        """Try to take the named lock. Returns a handle to the single winner,
        or ``None`` if it is already held. A holder whose lock is provably stale
        (dead owner / aged past ``ttl``) is reclaimed by the adapter."""

    @abc.abstractmethod
    def release(self, handle: Optional[LockHandle]) -> None:
        """Release a lock previously acquired by this provider. A ``None`` handle
        (i.e. a loser that never won) is a no-op."""

    @contextlib.contextmanager
    def single_flight(self, name: str, ttl: int = _DEFAULT_LOCK_TTL):
        """Convenience guard: yields ``True`` to the one holder (which must do the
        guarded work) and ``False`` to any concurrent caller. The holder always
        releases on exit, even on exception; a loser releases nothing.

        Usage::

            with store.lock.single_flight("etrade_reauth.lock", ttl=300) as won:
                if not won:
                    return {"reason": "in_progress"}
                do_the_one_browser_mint()
        """
        handle = self.acquire(name, ttl)
        if handle is None:
            yield False
            return
        try:
            yield True
        finally:
            self.release(handle)


# ===========================================================================
# File adapters (today's behaviour — the JSON I/O lives here; the ``aether.etrade``
# free functions are thin shims over these adapters, see module docstring)
# ===========================================================================

def _this_host() -> str:
    return socket.gethostname().lower()


_warned_hosts: set = set()   # foreign hosts already warned about in this process


def _from_another_host(tokens: dict) -> bool:
    """True when the token file was saved on another machine. A backup copy of PROD's Data/
    brought PROD's live token onto dev (2026-11-05 and 2026-11-10); dev and PROD share one app
    key, so using or renewing that token from dev can end PROD's session. Files saved before
    the host was recorded have no "host" and are used as before. The warning is logged once per
    process per host: every load (and every price fetch) checks."""
    host = tokens.get("host")
    if not host or str(host).lower() == _this_host():
        return False
    if str(host).lower() in _warned_hosts:
        return True
    _warned_hosts.add(str(host).lower())
    _pkg()._log.warning(f"E*TRADE token file was saved on another machine ({host}), not this one "
                        f"({_this_host()}): ignoring it. Log in on this machine to get its own token.")
    return True


class FileTokenStore(TokenStore):
    def load(self, env: str) -> Optional[dict]:
        """Return cached tokens if issued today (ET) on this machine, otherwise None."""
        p = _pkg()
        if not p.os.path.exists(p._TOKEN_PATH):
            return None
        with open(p._TOKEN_PATH) as f:
            tokens = json.load(f)
        if tokens.get("env") != env or _from_another_host(tokens):
            return None
        if tokens.get("issued_date_et") != p._et_today():
            # On an ET weekend nothing logs in (get_tokens), so this is expected, not news: DEBUG
            # (PROD 2026-12-05/06: 123 of these lines over one weekend).
            (p._log.debug if p._et_is_weekend() else p._log.info)(
                "Cached tokens are from a previous trading day — re-authenticating...")
            return None
        age_min = max(0.0, p.time.time() - tokens.get("saved_at", 0)) / 60
        p._log.info(f"Cached tokens found ({age_min:.0f} min old, issued today ET).")
        return tokens

    def foreign_host(self, env: str) -> Optional[str]:
        """The machine that saved the token file, when it isn't this one (else None). Read-only."""
        p = _pkg()
        try:
            with open(p._TOKEN_PATH) as f:
                tokens = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(tokens, dict) or tokens.get("env") != env:
            return None
        host = tokens.get("host")
        return host if host and str(host).lower() != _this_host() else None

    def load_any_date(self, env: str) -> Optional[dict]:
        """Load cached tokens regardless of issue date — for renewal attempts (this machine's only)."""
        p = _pkg()
        if not p.os.path.exists(p._TOKEN_PATH):
            return None
        try:
            with open(p._TOKEN_PATH) as f:
                tokens = json.load(f)
            return tokens if tokens.get("env") == env and not _from_another_host(tokens) else None
        except Exception:
            return None

    def save(self, tokens: dict, env: str) -> None:
        p = _pkg()
        tokens["env"] = env
        tokens["saved_at"]       = p.time.time()
        tokens["issued_date_et"] = p._et_today()
        tokens["host"]           = _this_host()
        p.os.makedirs(p.os.path.dirname(p._TOKEN_PATH), exist_ok=True)
        with open(p._TOKEN_PATH, "w") as f:
            json.dump(tokens, f, indent=2)
        # Log the ABSOLUTE destination: the token path is checkout-relative, so a re-auth run
        # from the wrong worktree silently saves where prod never reads. Making the target
        # visible turns that class of mistake into something you can see in one glance.
        p._log.info(f"E*TRADE {env} token saved ({tokens['issued_date_et']}) -> {p._TOKEN_PATH}")
        # A fresh token means the session is healthy again — end any active re-auth alert episode
        # so the next time a wall appears the throttled email/push fires anew (best-effort).
        try:
            p.notify.clear_reauth_alert(env)
        except Exception as exc:
            p._log.debug("etrade: clear_reauth_alert best-effort failed: %s", exc)

    def delete(self, env: Optional[str] = None, if_token: Optional[str] = None) -> None:
        p = _pkg()
        if p.os.path.exists(p._TOKEN_PATH):
            p.os.remove(p._TOKEN_PATH)


class FileBrowserStateStore(BrowserStateStore):
    def exists(self) -> bool:
        p = _pkg()
        return p.os.path.exists(p._BROWSER_STATE_PATH)

    def load(self) -> Optional[dict]:
        p = _pkg()
        if not p.os.path.exists(p._BROWSER_STATE_PATH):
            return None
        with open(p._BROWSER_STATE_PATH, encoding="utf-8") as f:
            return json.load(f)

    def save(self, blob: dict) -> None:
        p = _pkg()
        os.makedirs(os.path.dirname(p._BROWSER_STATE_PATH), exist_ok=True)
        with open(p._BROWSER_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(blob, f, indent=2, ensure_ascii=False)


class FileReauthStateStore(ReauthStateStore):
    def load(self, env: str = "production") -> dict:
        """Circuit-breaker state: {consecutive_failures, last_attempt, cooldown_until}.

        A missing/corrupt file reads as a fully-open gate (no active cooldown).
        """
        p = _pkg()
        try:
            with open(p._reauth_state_path(env)) as f:
                s = json.load(f)
            return {
                "consecutive_failures": int(s.get("consecutive_failures", 0)),
                "last_attempt":         float(s.get("last_attempt", 0.0)),
                "cooldown_until":       float(s.get("cooldown_until", 0.0)),
            }
        except (OSError, ValueError, TypeError):
            return {"consecutive_failures": 0, "last_attempt": 0.0, "cooldown_until": 0.0}

    def save(self, state: dict, env: str = "production") -> None:
        p = _pkg()
        path = p._reauth_state_path(env)
        try:
            p.os.makedirs(p.os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                json.dump(state, f, indent=2)
        except OSError:
            pass

    def reset(self, env: str = "production") -> None:
        self.save({"consecutive_failures": 0, "last_attempt": 0.0, "cooldown_until": 0.0}, env)


class FileLockProvider(LockProvider):
    """File-lock adapter over the shared ``O_EXCL`` primitive in ``token_renewer``.

    This wraps the **exact** module-level ``_acquire_lock`` / ``_release_lock`` that
    ``TokenRenewer`` already uses — the one that
    stamps ``{pid, host}`` on win and reclaims a dead-owner lock immediately (else
    TTL). So the reauth single-flight door and this port share **one** lock
    behaviour on one lock file; a future DB row-lease adapter can replace this class
    with zero call-site changes.

    ``lock_dir`` (default ``"Data"``) is where a *bare* lock name (e.g.
    ``"etrade_reauth.lock"``) resolves. A name that is already absolute or contains a
    path separator is used verbatim, so callers may pass a full path when they want one.
    """

    def __init__(self, lock_dir: str = "Data"):
        self._lock_dir = lock_dir

    def _resolve(self, name: str) -> str:
        if os.path.isabs(name) or os.sep in name or (os.altsep and os.altsep in name):
            return name
        return os.path.join(self._lock_dir, name)

    def acquire(self, name: str, ttl: int = _DEFAULT_LOCK_TTL) -> Optional[LockHandle]:
        from aether import token_renewer
        path = self._resolve(name)
        fd = token_renewer._acquire_lock(path, ttl)
        if fd is None:
            return None
        return LockHandle(name=name, path=path, fd=fd)

    def release(self, handle: Optional[LockHandle]) -> None:
        if handle is None:
            return
        from aether import token_renewer
        token_renewer._release_lock(handle.path, handle.fd)


# ===========================================================================
# Store bundle + factory
# ===========================================================================

class EtradeStore:
    """Bundle of the state ports, selected together for one backend.

    Every port is required — the same rule the three data stores follow — so a
    hand-built or DB bundle can never silently fall back to *file* locking by
    omitting ``lock``. The factories (:func:`_file_store`, ``make_db_store``)
    supply the adapter that matches the chosen backend.
    """

    def __init__(self, tokens: TokenStore, browser_state: BrowserStateStore,
                 reauth: ReauthStateStore, lock: LockProvider,
                 backend: str = "file"):
        self.tokens = tokens
        self.browser_state = browser_state
        self.reauth = reauth
        self.lock = lock
        self.backend = backend


def _file_store() -> EtradeStore:
    return EtradeStore(
        tokens=FileTokenStore(),
        browser_state=FileBrowserStateStore(),
        reauth=FileReauthStateStore(),
        lock=FileLockProvider(),
        backend="file",
    )


# ===========================================================================
# Shared store with a file fallback (AETHER_ETRADE_STORE=db)
# ===========================================================================

_WARNED: set = set()   # one fallback warning per operation per process

# After a StoreUnavailable this process uses its files directly for SHARED_RETRY_S, then tries the
# database again. Without it, every call during a NAS / Tailscale outage first waited the ~5 s connect
# timeout (#268 review: three get_tokens() calls took 5.1 s, 5.0 s, 5.0 s).
SHARED_RETRY_S = 300
_shared_down_until = 0.0   # time.monotonic() until which the shared store is skipped


def _fallback_warning(what: str, err: Exception) -> None:
    if what in _WARNED:
        return
    _WARNED.add(what)
    _pkg()._log.warning(f"E*TRADE shared store unavailable ({what}: {err}); using this machine's files"
                        f" (the database is tried again in {SHARED_RETRY_S // 60} min).")


def _try_shared(what: str, fn):
    """``(True, fn())`` from the shared store, or ``(False, None)`` when it is down or inside the outage window."""
    global _shared_down_until
    if time.monotonic() < _shared_down_until:
        return False, None
    try:
        return True, fn()
    except StoreUnavailable as e:
        _shared_down_until = time.monotonic() + SHARED_RETRY_S
        _fallback_warning(what, e)
        return False, None


class _FallbackTokenStore(TokenStore):
    """Shared token first; this machine's file when the database can't be reached. Every save also
    goes to the file, so a fallback starts from the latest token this machine saw."""

    def __init__(self, shared: TokenStore, local: TokenStore):
        self._shared, self._local = shared, local

    def load(self, env: str) -> Optional[dict]:
        ok, tokens = _try_shared("token load", lambda: self._shared.load(env))
        if ok and tokens:
            return tokens
        local = self._local.load(env)
        if ok and local:
            # Nothing shared today: this machine may hold one minted while the database was down.
            _try_shared("token save", lambda: self._shared.save(dict(local), env))
        return local

    def load_any_date(self, env: str) -> Optional[dict]:
        ok, tokens = _try_shared("token load", lambda: self._shared.load_any_date(env))
        return tokens if ok and tokens else self._local.load_any_date(env)

    def save(self, tokens: dict, env: str) -> None:
        self._local.save(tokens, env)
        _try_shared("token save", lambda: self._shared.save(dict(tokens), env))

    def delete(self, env: Optional[str] = None, if_token: Optional[str] = None) -> None:
        _try_shared("token delete", lambda: self._shared.delete(env=env, if_token=if_token))


class _FallbackReauthStateStore(ReauthStateStore):
    def __init__(self, shared: ReauthStateStore, local: ReauthStateStore):
        self._shared, self._local = shared, local

    def load(self, env: str = "production") -> dict:
        ok, state = _try_shared("re-auth state load", lambda: self._shared.load(env))
        return state if ok else self._local.load(env)

    def save(self, state: dict, env: str = "production") -> None:
        self._local.save(state, env)
        _try_shared("re-auth state save", lambda: self._shared.save(state, env))

    def reset(self, env: str = "production") -> None:
        self.save({"consecutive_failures": 0, "last_attempt": 0.0, "cooldown_until": 0.0}, env)


class _FallbackLockProvider(LockProvider):
    """The shared row lease; this machine's file lock when the database can't be reached."""

    def __init__(self, shared: LockProvider, local: LockProvider):
        self._shared, self._local = shared, local

    def acquire(self, name: str, ttl: int = _DEFAULT_LOCK_TTL) -> Optional[LockHandle]:
        ok, handle = _try_shared("lock", lambda: self._shared.acquire(name, ttl))
        return handle if ok else self._local.acquire(name, ttl)

    def release(self, handle: Optional[LockHandle]) -> None:
        if handle is None:
            return
        if handle.path:                       # a file lock (taken during a fallback)
            self._local.release(handle)
            return
        # If the database is down now, the lease expires on its own after its ttl.
        _try_shared("lock release", lambda: self._shared.release(handle))

    def is_held(self, name: str) -> bool:
        ok, held = _try_shared("lock", lambda: self._shared.is_held(name))
        return held if ok else os.path.exists(self._local._resolve(name))


def _with_file_fallback(shared: EtradeStore) -> EtradeStore:
    p = _pkg()
    local = _file_store()
    local.lock = FileLockProvider(lock_dir=p._DATA_DIR)
    return EtradeStore(
        tokens=_FallbackTokenStore(shared.tokens, local.tokens),
        browser_state=shared.browser_state,
        reauth=_FallbackReauthStateStore(shared.reauth, local.reauth),
        lock=_FallbackLockProvider(shared.lock, local.lock),
        backend="db",
    )


def make_etrade_store(config=None) -> EtradeStore:
    """Select the persistence backend.

    The DB backend is **explicit opt-in**: ``AETHER_ETRADE_STORE=db``. Anything else
    (unset, ``file``) -> file backend (today's behaviour).

    ``DATABASE_URL`` / config ``database.url`` alone does NOT select it. That setting is the
    app's own Postgres (``database.py``), so a host can have it configured for reasons that
    have nothing to do with E*TRADE, while the E*TRADE DB adapter is still a stub whose every
    method raises (``store_db``). Keying the backend off it made every port-routed E*TRADE
    call fail on such a host (seen on PROD: preflight's ``scheduled_reauth`` lock, and
    ``ETradeClient`` token loads). Once opted in, the URL comes from ``DATABASE_URL`` (env
    wins) or ``config.database_url``; ``config`` defaults to the global ``CFG``.
    """
    backend = (os.environ.get("AETHER_ETRADE_STORE") or "file").strip().lower()
    if backend != "db":
        return _file_store()
    if config is None:
        try:
            from aether.config import CFG
            config = CFG
        except Exception:
            config = None
    db_url = os.environ.get("DATABASE_URL") or (getattr(config, "database_url", None) if config is not None else None)
    if not db_url:
        raise ValueError("AETHER_ETRADE_STORE=db but no DATABASE_URL / database.url is configured.")
    # The token blob is encrypted with a key derived from the production consumer secret.
    key_secret = (getattr(config, "etrade_production_secret", "") or "") if config is not None else ""
    # DB backend requested — kept isolated so importing it (and SQLAlchemy) is
    # only paid for when actually selected.
    from aether.etrade.store_db import make_db_store
    return _with_file_fallback(make_db_store(db_url, key_secret))
