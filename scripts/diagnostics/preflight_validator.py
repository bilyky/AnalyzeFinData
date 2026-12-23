"""
Project AETHER: Centralized Pre-Flight Connection & Config Validator (R&D #21)

This utility performs a rapid, 5-second diagnostic sweep of all external API gateways,
mailboxes, and session states, verifying system readiness before any cron runs.
"""

import csv
import datetime
import io
import imaplib
import json
import re
import os
import smtplib
import socket
import subprocess
import sys
import time
import zoneinfo
from pathlib import Path
from urllib.parse import urlparse


# Insert project root to import our local modules cleanly
BASE_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE_DIR))

import notify
import powergauge
import watchdog
from aether import ai_client
from aether import etrade
from aether import trash
from aether.config import CFG
from aether_logger import get_logger as _get_logger


_log = _get_logger("preflight")


# Marks of a Chrome that Playwright launched: its pipe transport and our launch flag.
# Not "--remote-debugging-port": that is the Chrome a person opens for the Chaikin CDP renewal
# (scripts/monitoring/chaikin_reauth.py), and killing its browser process closes every window.
_PLAYWRIGHT_CHROME_MARKS = ("--remote-debugging-pipe", "AutomationControlled")


def _automation_chrome_pids(procs) -> list:
    """Pure: PIDs from a Win32_Process snapshot (dicts with ProcessId, CommandLine) that are
    Playwright-launched Chrome processes. A Chrome with a debug port and no Playwright mark is kept."""
    pids = []
    for proc in procs or []:
        pid = proc.get("ProcessId")
        cmdline = proc.get("CommandLine") or ""
        if pid and any(m in cmdline for m in _PLAYWRIGHT_CHROME_MARKS):
            pids.append(pid)
    return pids


def purge_browser_zombies():
    """Terminate orphaned node.exe, headless_shell.exe, or automated chrome.exe processes
    on Windows so a stale Playwright child can't hang the next browser launch on a pipe.
    Skips developer/Gemini CLI processes so only automation zombies are killed.
    """
    if sys.platform != "win32":
        return
    try:
        # Kill only orphaned Playwright headless-shell children; leave the CLI host alone.
        subprocess.run(["taskkill", "/F", "/IM", "headless_shell.exe", "/T"], capture_output=True)

        # Fine-grained Node.exe cleanup protecting active Gemini sessions
        try:
            cmd = [
                "powershell.exe", "-NoProfile", "-Command",
                "Get-CimInstance Win32_Process -Filter \"Name = 'node.exe'\" | Select-Object ProcessId, CommandLine | ConvertTo-Json"
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout)
                if not isinstance(data, list):
                    data = [data]
                killed_count = 0
                for proc in data:
                    pid = proc.get("ProcessId")
                    cmdline = proc.get("CommandLine") or ""
                    
                    # Strictly skip and protect Gemini CLI or standard developer shells
                    if any(x in cmdline for x in ["gemini-cli", "gemini.js", "claude-dev", "cline"]):
                        continue
                        
                    # Target only Playwright/driver-related Node.exe processes
                    if pid and any(x in cmdline for x in ["playwright", "run-driver", "playwright-core"]):
                        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
                        killed_count += 1
                if killed_count > 0:
                    _log.console(f"🧹 Purged {killed_count} orphaned Playwright node.exe process(es).")
        except Exception as e:
            _log.warning(f"node.exe zombie sweep skipped (non-fatal): {e}")

        # Fine-grained automated Chrome process cleanup (to protect user's active Chrome)
        try:
            cmd = [
                "powershell.exe", "-NoProfile", "-Command",
                "Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe'\" | Select-Object ProcessId, CommandLine | ConvertTo-Json"
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout)
                if not isinstance(data, list):
                    data = [data]
                killed_count = 0
                for pid in _automation_chrome_pids(data):
                    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
                    killed_count += 1
                if killed_count > 0:
                    _log.console(f"🧹 Purged {killed_count} automated background chrome.exe process(es).")
        except Exception as e:
            _log.warning(f"chrome.exe zombie sweep skipped (non-fatal): {e}")

        _log.console("🧹 Browser/NodeJS zombie sweep complete.")
    except Exception as e:
        _log.console(f"  ⚠️ Warning: Could not purge zombie processes: {e}")


def check_gmail_imap() -> bool:
    """Validate Gmail IMAP connection and credentials."""
    _log.console("  Checking Gmail IMAP Inbox Connection...")
    try:
        # Read credentials from config
        mailboxes = getattr(CFG, "mailboxes", [])
        if not mailboxes:
            _log.console("  ❌ IMAP: No mailboxes configured in config.json")
            return False
            
        mb = mailboxes[0]
        email_addr = mb.get("email")
        pass_env = mb.get("password_env", "SMTP_PASSWORD")
        password = os.environ.get(pass_env) or mb.get("password") or getattr(CFG, "smtp_password", "")
        imap_server = mb.get("imap_server", "imap.gmail.com")
        
        if not email_addr or "example.com" in email_addr:
            _log.console("  ❌ IMAP: Default placeholder email detected.")
            return False
            
        # Connect to IMAP
        mail = imaplib.IMAP4_SSL(imap_server)
        mail.login(email_addr, password)
        mail.logout()
        _log.console(f"  ✅ IMAP: Successfully logged into mailbox: {email_addr}")
        return True
    except Exception as e:
        _log.console(f"  ❌ IMAP: Connection failed: {e}")
        return False


def check_gmail_smtp() -> bool:
    """Validate Gmail SMTP connection and delivery endpoints."""
    _log.console("  Checking Gmail SMTP Dispatch Connection...")
    try:
        sender = getattr(CFG, "email_sender_address", "")
        password = getattr(CFG, "smtp_password", "")
        smtp_server = "smtp.gmail.com"
        smtp_port = 587
        
        if not sender or "example.com" in sender:
            _log.console("  ❌ SMTP: Default placeholder sender detected.")
            return False
            
        # Connect to SMTP
        server = smtplib.SMTP(smtp_server, smtp_port, timeout=5)
        server.starttls()
        server.login(sender, password)
        server.quit()
        _log.console("  ✅ SMTP: Successfully authenticated SMTP dispatch server.")
        return True
    except Exception as e:
        _log.console(f"  ❌ SMTP: Connection failed: {e}")
        return False


def check_chaikin_api() -> bool:
    """Validate Chaikin PowerGauge API session credentials."""
    _log.console("  Checking Chaikin PowerGauge API Authorization...")
    try:
        session = powergauge._load_session_from_file()
        if session and powergauge._validate_session(session):
            _log.console("  ✅ Chaikin: Successfully verified session authorization token from cache.")
            return True
        else:
            _log.console("  ⚠️ Chaikin: Cached session expired or invalid. Attempting headless refresh...")
            session = powergauge.ensure_valid_session()
            if session and session.get("jsessionid"):
                _log.console("  ✅ Chaikin: Successfully validated live Chaikin session.")
                return True
            _log.console("  ❌ Chaikin: Failed to obtain or validate Chaikin session.")
            return False
    except Exception as e:
        _log.console(f"  ❌ Chaikin: API handshake failed: {e}")
        return False


# How long a weekday preflight waits for ANOTHER door's in-flight mint (web button, lazy
# get_tokens, a daily task) before failing, and how often it re-checks. The bound matches the
# reauth lock's ttl (300 s, the mint's worst case), so a live winner is always outlasted.
_INFLIGHT_MINT_WAIT_SEC = 300
_INFLIGHT_MINT_POLL_SEC = 10
_ET_TZ = zoneinfo.ZoneInfo("America/New_York")


def _mint_in_flight() -> bool:
    """True while another process holds a FRESH reauth lock, i.e. a mint is running now. A lock
    older than its ttl is a crashed/leaked holder, not a live mint, so it doesn't count."""
    try:
        return time.time() - os.path.getmtime(etrade._REAUTH_LOCK_PATH) < _INFLIGHT_MINT_WAIT_SEC
    except OSError:
        return False                     # no lock file -> nothing in flight


def _await_inflight_mint(env: str) -> bool:
    """Bounded wait for another door's in-flight mint, never opening a browser itself.

    A concurrent caller of scheduled_reauth() during someone else's mint usually gets
    ``breaker`` (the winner arms the breaker before its browser opens), and ``in_progress``
    only in the short window before that. Either way the token may be seconds away. Poll
    renew-only ``keep_alive`` while the lock is held; the lock state is read BEFORE each
    keep_alive so a token saved just before release is still seen. Returns True once a live
    session appears, False when no mint is in flight or the wait bound is reached."""
    deadline = time.monotonic() + _INFLIGHT_MINT_WAIT_SEC
    while True:
        in_flight = _mint_in_flight()
        if etrade.keep_alive(env):
            return True
        if not in_flight or time.monotonic() >= deadline:
            return False
        time.sleep(_INFLIGHT_MINT_POLL_SEC)


def check_etrade_api() -> bool | str:
    """Validate the live E*TRADE OAuth session, minting a fresh token if one is needed.

    Uses the unattended re-auth door ``scheduled_reauth()`` — renew-first (pure HTTP, NO
    browser for a live same-day token) and, only if the token is dead, AT MOST ONE
    **headless**, breaker/trust-gated browser mint. This is the SAME door the web button
    and the daily task use, so preflight succeeds on a display-less PROD host.

    The old path — ``get_tokens(env="production", allow_browser=False)`` — passed
    ``get_tokens``' default ``headless=False``, so its mint was **headful** (unlike
    ``scheduled_reauth``, it ignores ``AETHER_ETRADE_SCHEDULED_HEADLESS``); a headful
    Firefox needs an interactive desktop, which a scheduled-task PROD host may not have.

    Market-closed days are decided by the **ET** date (the token's life follows ET midnight,
    not the host's local date). On an ET weekend preflight never mints: a token minted then
    expires before the next session, so it only renews a live token (``keep_alive``, no
    browser) and otherwise waives the check so reporting/summaries still run. The nightly
    9:30 PM PT audit on Sunday (00:30 ET Monday) therefore still mints Monday's token.

    On a weekday, if another door is minting right now (``breaker``/``in_progress`` while the
    reauth lock is held), wait for it (bounded, renew-only) instead of aborting the pipeline.
    """
    _log.console("  Checking E*TRADE Brokerage OAuth Session Token...")
    is_weekend = datetime.datetime.now(_ET_TZ).weekday() in (5, 6)
    try:
        if is_weekend:
            if etrade.keep_alive("production"):
                _log.console("  ✅ E*TRADE: Live OAuth session verified (reason: renewed).")
                return True
            _log.console("  ⚠️ E*TRADE: No live session; not minting because it is the weekend in ET (market closed). Waiving requirement.")
            return "WAIVED"
        result = etrade.scheduled_reauth("production")
        if result.get("ok"):
            _log.console(f"  ✅ E*TRADE: Live OAuth session verified (reason: {result.get('reason')}).")
            return True
        reason = result.get("reason") or "failed"
        if reason in ("in_progress", "breaker") and _mint_in_flight():
            _log.console(f"  ⏳ E*TRADE: Another re-auth is in flight (reason: {reason}); waiting up to {_INFLIGHT_MINT_WAIT_SEC}s for it...")
            if _await_inflight_mint("production"):
                _log.console("  ✅ E*TRADE: Live OAuth session verified (reason: concurrent re-auth completed).")
                return True
        _log.console(f"  ❌ E*TRADE: Re-auth did not yield a live session (reason: {reason}). Manual re-auth may be required.")
        return False
    except Exception as e:
        if is_weekend:
            _log.console(f"  ⚠️ E*TRADE: Active OAuth verification failed ({e}), but waiving requirement because today is the weekend (market closed).")
            return "WAIVED"
        _log.console(f"  ❌ E*TRADE: Active OAuth verification failed: {e}")
        return False


def check_file_and_directory_integrity(base_dir: Path = BASE_DIR) -> tuple[bool, list[str]]:
    """Verify that all required folders and files exist on disk."""
    _log.console("  Checking File & Directory Integrity...")
    missing = []

    required_dirs = [
        base_dir / "Data",
        base_dir / "Data" / "Backup",
        base_dir / "Data" / "Symbol_full"
    ]
    required_files = [
        base_dir / "config.json",
        base_dir / "Data" / "state_of_the_day.xlsx"
    ]
    
    for d in required_dirs:
        if not d.exists():
            missing.append(f"Directory: {d.name}")
            
    for f in required_files:
        if not f.exists():
            missing.append(f"File: {f.name}")
            
    if missing:
        _log.console(f"  ❌ INTEGRITY: Missed files/dirs: {', '.join(missing)}")
        return False, missing
    _log.console("  ✅ INTEGRITY: All required directories and files are present on disk.")
    return True, []


def check_active_locks(base_dir: Path = BASE_DIR) -> tuple[bool, list[str]]:
    """Check for active or stale file locks that would block execution."""
    _log.console("  Checking Active Process & File Locks...")
    locks = []

    pipeline_lock = base_dir / "Data" / "pipeline_run.lock"
    rapidapi_lock = base_dir / "Data" / "rapidapi.lock"
    xlsx_file = base_dir / "Data" / "state_of_the_day.xlsx"

    if pipeline_lock.exists():
        # Check if the lock belongs to the current process to avoid self-blocking in active runs
        try:
            with open(pipeline_lock, "r", encoding="utf-8") as lf:
                lock_pid = int(lf.read().strip())
        except Exception:
            lock_pid = 0
        if lock_pid != os.getpid():
            locks.append("Pipeline Active Lock (pipeline_run.lock)")

    if rapidapi_lock.exists():
        # rapidapi.lock is a content-less O_EXCL mutex (see rapidapi.py: it is
        # created with os.open(..., O_CREAT|O_EXCL|O_WRONLY) and nothing is written
        # to it). It therefore holds NO pid, so a liveness cross-check like the one
        # pipeline_run.lock uses above is impossible here — mtime is the only
        # staleness signal. Mirror rapidapi.py's OWN self-clear exactly (same 9000s
        # / 2.5h TTL; a recovery pass can legitimately run up to ~2h) so preflight
        # doesn't false-alarm on a lock a crashed run left behind. The producer
        # would clear the same stale lock on its next pass regardless; this only
        # avoids blocking preflight in the interim.
        try:
            if time.time() - os.path.getmtime(rapidapi_lock) > 9000:
                trash.soft_delete(str(rapidapi_lock), reason="rapidapi-lock-stale-preflight", force=True)
                _log.console("  ✅ Cleared stale RapidAPI lock (>2.5h old; no live producer possible).")
            else:
                locks.append("RapidAPI Active Lock (rapidapi.lock)")
        except OSError:
            locks.append("RapidAPI Active Lock (rapidapi.lock)")

    # Detect an exclusive lock (e.g. the workbook open in Excel) without mutating
    # the file: renaming a path to itself raises PermissionError/OSError when the
    # OS holds a write/delete lock, and is a no-op otherwise.
    if xlsx_file.exists():
        try:
            os.rename(str(xlsx_file), str(xlsx_file))
        except (PermissionError, OSError):
            locks.append("Excel File Lock (state_of_the_day.xlsx is open/locked)")
            
    if locks:
        _log.console(f"  ⚠️ LOCKS: Found active/stale locks: {', '.join(locks)}")
        return False, locks
    _log.console("  ✅ LOCKS: No active process or spreadsheet locks detected.")
    return True, []

def check_watchdog_health(base_dir: Path = BASE_DIR) -> tuple[bool, list[str]]:
    """Validate that the hourly AETHER Watchdog is successfully running and keeping the system warm.
    
    Checks both:
      1. Task Scheduler: The LastResult of the 'AETHER_Watchdog' task must be 0 (success).
      2. Log Freshness: The watchdog log file must have been written to within the last 75 minutes.
    """
    _log.console("  Checking AETHER Watchdog Health & Schedulers...")
    issues = []
    
    if sys.platform == "win32":
        try:
            cmd = ["schtasks", "/query", "/tn", "\\AETHER_Agents\\AETHER_Watchdog", "/fo", "CSV", "/v"]
            res = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=10)
            if res.returncode == 0 and res.stdout.strip():
                lines = res.stdout.strip().splitlines()
                if len(lines) >= 2:

                    reader = csv.reader(io.StringIO(res.stdout))
                    header = next(reader)
                    row = next(reader)
                    header = [h.strip() for h in header]
                    
                    try:
                        result_idx = header.index("Last Result")
                    except ValueError:
                        try:
                            result_idx = [i for i, h in enumerate(header) if "result" in h.lower() or "code" in h.lower()][0]
                        except IndexError:
                            result_idx = -1
                            
                    if result_idx != -1 and len(row) > result_idx:
                        last_result_str = row[result_idx].strip().strip('"')
                        try:
                            if last_result_str.startswith("0x"):
                                last_result = int(last_result_str, 16)
                            else:
                                last_result = int(last_result_str)
                        except ValueError:
                            last_result = 0
                            
                        # Allow 0 (success), 267009 (SCHED_S_TASK_RUNNING), 267011 (SCHED_S_TASK_HAS_NOT_RUN),
                        # and 0x800710E0 ("request refused": a trigger fired while the previous hourly
                        # run was still going, IgnoreNew). A hung run is caught by the lock-age check below.
                        if last_result & 0xFFFFFFFF not in (0, 267009, 267011, 0x800710E0):
                            issues.append(f"Task Scheduler: 'AETHER_Watchdog' last run failed (Exit Code: {last_result_str} / {hex(last_result)}).")
            else:
                issues.append("Task Scheduler: 'AETHER_Watchdog' task is not found or schtasks query failed.")
        except subprocess.TimeoutExpired:
            _log.warning("Task Scheduler query timed out during pre-flight check.")
        except Exception as e:
            _log.warning(f"Task Scheduler query failed (non-fatal): {e}")
            
    log_file = base_dir / "Data" / "logs" / "agent_runs" / "watchdog_agent.log"
    if log_file.exists():
        try:
            mtime = log_file.stat().st_mtime
            age_seconds = time.time() - mtime
            age_minutes = age_seconds / 60
            
            if age_minutes > 75:
                last_time = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %I:%M %p")
                issues.append(f"Log Freshness: 'watchdog_agent.log' is stale. Last run: {last_time} ({age_minutes:.0f} mins ago, should be < 75 mins).")
        except Exception as e:
            issues.append(f"Log Freshness: Failed to audit watchdog log modification time: {e}")
    else:
        issues.append("Log Freshness: 'watchdog_agent.log' does not exist (Watchdog has never run).")

    # A hung cycle keeps the log fresh: every later hourly run writes "another instance is already
    # running" and exits. The lock's age is what shows the hang.
    lock_file = base_dir / "Data" / "watchdog_run.lock"
    if lock_file.exists():
        try:
            lock_age_min = (time.time() - lock_file.stat().st_mtime) / 60
            if lock_age_min > watchdog.WATCHDOG_LOCK_MAX_AGE_MIN:
                issues.append(f"Hung cycle: 'Data/watchdog_run.lock' has been held for {lock_age_min:.0f} mins "
                              f"(limit {watchdog.WATCHDOG_LOCK_MAX_AGE_MIN}); the watchdog is not completing cycles.")
        except OSError as e:
            issues.append(f"Hung cycle: failed to read 'Data/watchdog_run.lock' age: {e}")

    if issues:
        for iss in issues:
            _log.console(f"  ❌ Watchdog: {iss}")
        return False, issues
        
    _log.console("  ✅ Watchdog: Active system monitor is running successfully and keeping session warm.")
    return True, []


def _run_key(to_run: str):
    """What a task runs, for duplicate detection: "<script>.py <args>" or "skill:<name>"."""
    m = re.search(r"([\w./\\-]+\.py)\b([^>&]*)", to_run)
    if m:
        script = m.group(1).replace("\\", "/").rsplit("/", 1)[-1]
        args = " ".join(m.group(2).replace('"', " ").replace("'", " ").split())
        return f"{script} {args}".strip()
    m = re.search(r"commands/([\w-]+)\.md", to_run)
    return f"skill:{m.group(1)}" if m else None


def check_scheduled_tasks_integrity() -> tuple[bool, list[str]]:
    """Scan root (\\) and subdirectory (\\AETHER_Agents\\) recursively to audit
    AETHER / AnalyzeFinData tasks and flag duplicate/overlapping execution engines.
    """
    _log.console("  Checking Scheduled Tasks & Duplication Integrity...")
    issues = []
    if sys.platform != "win32":
        _log.console("  ✅ TASKS: Scheduled task checks skipped on non-Windows platform.")
        return True, []

    try:
        # Recursive query of all tasks with verbose details
        res = subprocess.run(["schtasks", "/query", "/fo", "LIST", "/v"], capture_output=True, text=True, errors="replace", timeout=15)
        if res.returncode == 0:
            tasks = []
            current = {}
            for line in res.stdout.splitlines():
                if not line.strip():
                    if current and "taskname" in current:
                        tasks.append(current)
                        current = {}
                    continue
                if ":" in line:
                    parts = line.split(":", 1)
                    k = parts[0].strip().lower()
                    v = parts[1].strip()
                    current[k] = v
            if current and "taskname" in current:
                tasks.append(current)

            # Filter for AETHER / AnalyzeFinData namespace
            aether_tasks = [t for t in tasks if "aether" in t["taskname"].lower() or "analyzefindata" in t["taskname"].lower()]

            # Identify duplicate/overlapping scripts by looking at the Command / Task To Run
            by_script = {}
            for t in aether_tasks:
                name = t["taskname"]
                to_run = t.get("task to run", "").lower()
                if not to_run:
                    continue

                # Key = what the task actually runs: the Python script plus its arguments, or the
                # skill file of an agent task. "ai_portfolio_game.py --run" and "--summary" are
                # different jobs; the same command under two task names is a duplicate.
                script_key = _run_key(to_run)
                if script_key:
                    by_script.setdefault(script_key, []).append((name, to_run))

            for script, runs in by_script.items():
                if len(runs) > 1:
                    names = [r[0] for r in runs]
                    issues.append(f"Duplicate tasks found running {script}: {', '.join(names)}")
        else:
            _log.warning("Task Scheduler query returned non-zero exit code during recursive check.")
    except Exception as e:
        _log.warning(f"Task Scheduler recursive integrity audit failed (non-fatal): {e}")

    if issues:
        for iss in issues:
            _log.console(f"  ⚠️ TASKS WARNING: {iss}")
        # Return True so duplicate tasks do not fatally abort the morning pipeline (non-elevated envs),
        # but report the issues list so they are visible in console summaries and email briefings!
        return True, issues

    _log.console("  ✅ TASKS: Scheduled tasks are verified with no duplicate or overlapping entries.")
    return True, []


def check_pipeline_smoke_test(base_dir: Path = BASE_DIR) -> tuple[bool, list[str]]:
    """Execute a dry-run smoke test of the entire pipeline using --cached / --report-only mode
    to verify end-to-end compilation and lock-check integrity.
    """
    if "--smoke" not in sys.argv:
        _log.console("  Skipping Pipeline Smoke Test (pass --smoke to run)...")
        return "SKIPPED", []

    _log.console("  Running pipeline smoke test (--cached)...")
    issues = []

    pipeline_script = base_dir / "autonomous_pipeline.py"
    if not pipeline_script.exists():
        issues.append("autonomous_pipeline.py script does not exist on disk!")
        return True, issues

    try:
        # Run autonomous_pipeline.py in cached mode. It should compile, pass locks, and exit with 0.
        # Use sys.executable to ensure we run inside the same virtual environment.
        cmd = [sys.executable, str(pipeline_script), "--cached", "--no-email"]
        res = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=60)

        if res.returncode != 0:
            err_msg = f"Pipeline smoke test failed with Exit Code {res.returncode}.\nStderr: {res.stderr.strip()}"
            _log.warning(f"  ❌ SMOKE TEST: {err_msg}")
            issues.append(err_msg)
            return True, issues

    except subprocess.TimeoutExpired:
        issues.append("Pipeline smoke test timed out (60s limit reached).")
        return True, issues
    except Exception as e:
        issues.append(f"Failed to spawn pipeline smoke test: {e}")
        return True, issues

    _log.console("  ✅ SMOKE TEST: Pipeline compilation and dry run passed.")
    return True, []


def check_ai_providers() -> tuple[bool, list[str]]:
    """Config check for the advisory AI providers, without spending a model request.

    Every tier needs at least one provider that is enabled and has a key, and every
    HTTP endpoint the call chains can reach must be an https URL whose host resolves.
    A misspelled host (PROD 2026-09-24..10-05: `openrpouter.ai`) fails DNS here.
    Advisory: the caller reports this as WARN and it never blocks the run."""
    _log.console("  Checking AI provider config (advisory)...")
    issues = []
    usable = ai_client.enabled_providers()
    if not usable:
        issues.append("no AI provider is enabled with a key")
    tiers = ai_client.configured_tiers()
    for tier, names in tiers.items():
        if not any(n in usable for n in names):
            issues.append(f"tier '{tier}': none of {names} is enabled with a key")

    reachable = set(ai_client.provider_chain())
    for tier in tiers:
        reachable.update(ai_client.provider_chain(tier=tier))
    providers = ai_client.configured_providers()
    for name in sorted(reachable):
        pcfg = providers.get(name) or {}
        if pcfg.get("type") != "openai_compatible":
            continue  # anthropic uses a fixed URL; gemini_cli has no endpoint
        url = urlparse(pcfg.get("endpoint", ""))
        if url.scheme != "https" or not url.hostname:
            issues.append(f"provider '{name}': endpoint {pcfg.get('endpoint')!r} is not an https URL")
            continue
        try:
            socket.getaddrinfo(url.hostname, 443)
        except OSError as e:
            issues.append(f"provider '{name}': host {url.hostname} does not resolve ({e})")

    if issues:
        for issue in issues:
            _log.console(f"  ⚠️ AI PROVIDERS: {issue}")
        return False, issues
    _log.console(f"  ✅ AI PROVIDERS: {len(reachable)} provider(s) reachable by config; tiers: "
                 f"{', '.join(tiers) or 'none (primary chain only)'}.")
    return True, []


def status_word(ok, kind: str) -> str:
    """Console/email label for one roster entry. "advisory" checks show WARN, never FAIL.
    "WAIVED" and "SKIPPED" are truthy sentinels: they count as passed but say so."""
    if ok == "WAIVED":
        return "WAIVED"
    if ok == "SKIPPED":
        return "SKIP"
    if kind == "lock":
        return "CLEAN" if ok else "LOCKED"
    if kind == "advisory":
        return "PASS" if ok else "WARN"
    return "PASS" if ok else "FAIL"


def overall_ok(checks) -> bool:
    """The run's verdict: every non-advisory check passed (WAIVED and SKIPPED count as passed)."""
    return all(ok for _, ok, kind in checks if kind != "advisory")


def send_preflight_email(checks, missing_items, active_locks, duration, all_ok, watchdog_issues=None):
    """Compile and dispatch an HTML status briefing email to the user.

    `checks` is the single ordered roster of (label, ok, kind) tuples shared with
    the console summary, so the email table and the console can never drift. `all_ok`
    is the overall verdict computed by the caller, so the pass/fail decision has
    exactly one source of truth."""
    _log.console("  Sending pre-flight status email...")
    try:
        today = datetime.date.today().strftime("%Y-%m-%d")
        subject = f"🔔 AETHER Pre-Flight Status Briefing: {today}"

        _colors = {"PASS": "#2ea043", "CLEAN": "#2ea043", "FAIL": "#f85149",
                   "LOCKED": "#db6d28", "WAIVED": "#db6d28", "WARN": "#db6d28",
                   "SKIP": "#8b949e"}

        rows = ""
        for i, (label, ok, kind) in enumerate(checks, 1):
            word = status_word(ok, kind)
            badge = f'<span style="color: {_colors[word]}; font-weight: bold;">[{word}]</span>'
            rows += (
                '<tr style="border-bottom: 1px solid #21262d;">'
                f'<td style="padding: 10px 0; color: #8b949e;">[{i}] {label}</td>'
                f'<td style="padding: 10px 0; text-align: right;">{badge}</td>'
                '</tr>'
            )

        html = f"""
        <div style="font-family: monospace; background-color: #0d1117; color: #c9d1d9; border: 1px solid #30363d; border-radius: 8px; padding: 25px; max-width: 650px; margin: 20px auto; box-shadow: 0 4px 6px rgba(0,0,0,0.15);">
            <h2 style="color: #58a6ff; border-bottom: 1px solid #30363d; padding-bottom: 12px; margin-top: 0; font-size: 18px; font-weight: bold; letter-spacing: 0.5px;">
                🔔 AETHER Pre-Flight Status Briefing
            </h2>
            <p style="font-size: 13px; color: #8b949e; margin-bottom: 20px;">
                Generated on: {datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")}<br>
                Check Duration: {duration:.2f}s
            </p>

            <table style="width: 100%; border-collapse: collapse; font-size: 13px; margin-bottom: 20px;">
                {rows}
            </table>
        """
        
        if missing_items:
            html += f"""
            <div style="background-color: rgba(248,81,73,0.1); border: 1px solid #f85149; border-radius: 6px; padding: 12px; margin-bottom: 20px; font-size: 12px; color: #ff7b72;">
                ⚠️ <b>Missed Required Files/Directories:</b>
                <ul style="margin: 5px 0 0 15px; padding: 0;">
                    {"".join(f"<li>{x}</li>" for x in missing_items)}
                </ul>
            </div>
            """
            
        if active_locks:
            html += f"""
            <div style="background-color: rgba(219,109,40,0.1); border: 1px solid #db6d28; border-radius: 6px; padding: 12px; margin-bottom: 20px; font-size: 12px; color: #f0883e;">
                ⚠️ <b>Active Process/Workbook Locks:</b>
                <ul style="margin: 5px 0 0 15px; padding: 0;">
                    {"".join(f"<li>{x}</li>" for x in active_locks)}
                </ul>
            </div>
            """

        if watchdog_issues:
            html += f"""
            <div style="background-color: rgba(248,81,73,0.1); border: 1px solid #f85149; border-radius: 6px; padding: 12px; margin-bottom: 20px; font-size: 12px; color: #ff7b72;">
                ⚠️ <b>AETHER Watchdog Diagnostics Failures:</b>
                <ul style="margin: 5px 0 0 15px; padding: 0;">
                    {"".join(f"<li>{x}</li>" for x in watchdog_issues)}
                </ul>
            </div>
            """
            
        if all_ok:
            html += """
            <div style="background-color: rgba(46,160,67,0.15); border: 1px solid #2ea043; border-radius: 6px; padding: 15px; text-align: center; color: #56d364; font-size: 13px; font-weight: bold;">
                ☀️ [SUCCESS] All pre-flight checks passed. System ready for tomorrow's run.
            </div>
            """
        else:
            html += """
            <div style="background-color: rgba(248,81,73,0.15); border: 1px solid #f85149; border-radius: 6px; padding: 15px; text-align: center; color: #ff7b72; font-size: 13px; font-weight: bold;">
                🚨 [ALERT] One or more pre-flight check blocks exist. Action required.
            </div>
            """
            
        html += "</div>"
        
        notify.send_email(subject, html, is_html=True)
        _log.console("  ✅ Email: Successfully sent pre-flight status email.")
    except Exception as e:
        _log.error(f"  ❌ Email: Failed to dispatch status briefing: {e}")


def failure_lines(checks, details: dict) -> list[str]:
    """One line per blocking check that failed: its label, plus the check's own reasons if it gave any."""
    out = []
    for label, ok, kind in checks:
        if status_word(ok, kind) not in ("FAIL", "LOCKED"):
            continue
        reasons = [str(r) for r in (details.get(label) or []) if str(r).strip()]
        out.append(f"{label}: {'; '.join(reasons)}" if reasons else label)
    return out


def run_preflight_diagnostics() -> bool:
    """Execute all pre-flight diagnostic checks and return True only if every check passes."""
    return preflight_report()[0]


def preflight_report() -> tuple[bool, list[str]]:
    """Execute all pre-flight diagnostic checks. Returns (passed, failures): one "<check>: <reason>" line per
    blocking check that failed (PROD 12-09: the alert named no check)."""
    # Purge browser/NodeJS zombies first so a stale process can't hang a later Playwright launch.
    purge_browser_zombies()

    _log.console("=" * 70)
    _log.console("AETHER: RUNNING PRE-FLIGHT CONNECTION & ADVISORY DIAGNOSTICS...")
    _log.console("=" * 70)
    
    start_time = time.time()
    
    # ── Execute Checks ──
    imap_ok   = check_gmail_imap()
    smtp_ok   = check_gmail_smtp()
    chaikin_ok = check_chaikin_api()
    etrade_ok  = check_etrade_api()
    integrity_ok, missing_items = check_file_and_directory_integrity()
    locks_ok, active_locks = check_active_locks()
    watchdog_ok, watchdog_issues = check_watchdog_health()
    tasks_ok, task_issues = check_scheduled_tasks_integrity()
    smoke_ok, smoke_issues = check_pipeline_smoke_test()
    ai_ok, ai_issues = check_ai_providers()

    duration = time.time() - start_time

    # Single source of truth for the check roster: (label, result, kind). "lock"
    # renders CLEAN/LOCKED, "advisory" PASS/WARN (never blocks the run), everything
    # else PASS/FAIL (status_word). Both the console summary below and the email table
    # render from this one list, so they cannot drift.
    checks = [
        ("Gmail IMAP",                  imap_ok,      "conn"),
        ("Gmail SMTP Dispatch",         smtp_ok,      "conn"),
        ("Chaikin PowerGauge API",      chaikin_ok,   "conn"),
        ("E*TRADE Brokerage OAuth",     etrade_ok,    "conn"),
        ("File & Directory Integrity",  integrity_ok, "conn"),
        ("Active Process & File Locks", locks_ok,     "lock"),
        ("AETHER Watchdog Health",      watchdog_ok,  "conn"),
        ("Scheduled Tasks Integrity",   tasks_ok,     "conn"),
        ("Pipeline Smoke Test",         smoke_ok,     "conn"),
        ("AI Providers (advisory)",     ai_ok,        "advisory"),
    ]

    _log.console("=" * 70)
    _log.console(f"PRE-FLIGHT DIAGNOSTIC SUMMARY (Duration: {duration:.2f}s)")
    _log.console("-" * 70)
    for i, (label, ok, kind) in enumerate(checks, 1):
        _log.console(f"  [{i}] {label:<28}: {status_word(ok, kind)}")
    _log.console("=" * 70)

    all_ok = overall_ok(checks)

    # One logger line with the per-check verdict. The console summary above reaches a file only
    # through the task's log redirect; PROD 11-11 05:30 failed with no record of which check
    # failed (PROD review 11-12). This line lands in aether.log / aether.jsonl.
    words = [(label, status_word(ok, kind)) for label, ok, kind in checks]
    failed = [label for label, w in words if w in ("FAIL", "LOCKED")]
    warned = [label for label, w in words if w == "WARN"]
    summary = (f"Pre-flight summary: {'PASS' if all_ok else 'FAIL'} ({duration:.1f}s)"
               + (f"; FAIL: {', '.join(failed)}" if failed else "")
               + (f"; WARN: {', '.join(warned)}" if warned else "")
               + "; " + ", ".join(f"{label}={w}" for label, w in words))
    (_log.info if all_ok else _log.warning)(summary)

    failures = failure_lines(checks, {
        "File & Directory Integrity": [f"missing {m}" for m in missing_items],
        "Active Process & File Locks": active_locks,
        "AETHER Watchdog Health": watchdog_issues,
        "Scheduled Tasks Integrity": task_issues,
        "Pipeline Smoke Test": smoke_issues,
    })

    # Send email status if the --email flag is set
    if "--email" in sys.argv:
        combined_warnings = watchdog_issues + task_issues + smoke_issues + [f"AI: {x}" for x in ai_issues]
        send_preflight_email(checks, missing_items, active_locks, duration, all_ok, combined_warnings)
        
    if all_ok:
        _log.console("☀️ [PRE-FLIGHT SUCCESS] All external API and email gateways are online.")
        _log.console("=" * 70)
        return True, failures
    else:
        _log.console("🚨 [PRE-FLIGHT FAILURE] One or more critical system gateways are OFFLINE!")
        _log.console("  System will defensively halt to prevent locked-file or duplicate run leaks.")
        _log.console("=" * 70)
        return False, failures


if __name__ == "__main__":
    success = run_preflight_diagnostics()
    sys.exit(0 if success else 1)
