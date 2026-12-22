import os
import sys
import atexit
import console_safe
import datetime
import pytz
import subprocess
import re
import ctypes
import html
import json
import notify
from aether import etrade
import powergauge
from pathlib import Path
from aether import market_calendar, oceanview_context, paths, scheduled_tasks, trash
from aether_logger import get_logger as _get_logger

_log = _get_logger("watchdog")

# Windows CP1252 console fallback (bug-fix workaround, not a feature): must run
# before the first non-ASCII print. Reduces, not eliminates, cp1252 crashes in
# headless runs. See AETHER_REFERENCE.md.
console_safe.install()

# --- CONFIGURATION ---
BASE_DIR = Path(__file__).resolve().parent
LOG_FILES = [
    BASE_DIR / "Data" / "autonomous_run.log",
    BASE_DIR / "daily_task.log",
]
AETHER_JSONL = BASE_DIR / "Data" / "logs" / "aether.jsonl"
XLSX_FILE = BASE_DIR / "Data" / "state_of_the_day.xlsx"
# The scheduled tasks the watchdog audits: the manifest (scripts/utils/scheduled_tasks.json),
# which register_agent_tasks.ps1 registers under \AETHER_Agents\. Old root tasks
# (AnalyzeFinData_*, Project_AETHER_Watchdog) duplicated several of them and show up as strays.
# Read at call time, never at import: the trade run imports this module, and a bad manifest
# edit must not stop it (review of #187). Tests may set TASKS to a list.
TASKS = None


def _tasks() -> list[str]:
    """The audited task paths. A broken manifest is logged as an error (it reaches the hourly
    report) and audits nothing, instead of raising in every importer."""
    if TASKS is not None:
        return list(TASKS)
    try:
        return scheduled_tasks.full_names()
    except (OSError, ValueError) as e:
        _log.error(f"🛑 [Scheduler Audit] Task manifest is unreadable or invalid: {e}")
        return []


def _retired_tasks() -> list[str]:
    """Retired task paths (known, never audited). Empty when TASKS is set or the manifest is bad."""
    if TASKS is not None:
        return []
    try:
        return scheduled_tasks.retired_names()
    except (OSError, ValueError):
        return []
# LastRunTime of each failed task already reported, so a task that keeps failing is reported
# once per failed run instead of in every hourly cycle (PROD 10-09..10-11: hourly emails).
SCHEDULER_AUDIT_STATE = BASE_DIR / "Data" / "scheduler_audit_state.json"
# Log errors already emailed today, so the same error isn't re-sent by every hourly cycle.
LOG_ERROR_STATE = BASE_DIR / "Data" / "watchdog_log_errors_state.json"
SELF_HEAL_LOCK = BASE_DIR / "Data" / "self_healing.lock"
WATCHDOG_LOCK_FILE = BASE_DIR / "Data" / "watchdog_run.lock"   # cross-process singleton (PID)
# Data-loss / backup detection (see check_data_sentinel / check_backup_health).
DATA_SENTINEL_FILE = BASE_DIR / "Data" / "data_sentinel.json"      # last good cache entry counts
BACKUP_STATUS_FILE = BASE_DIR / "Data" / "backup_status.json"      # sync_data_folder() outcomes
DATA_ALERT_MARKER = BASE_DIR / "Data" / "data_alert_sent.json"     # once-a-day email throttle
SENTINEL_DIRS = ("Symbol", "Symbol_full")
SENTINEL_MAX_DROP = 0.20     # alert when a cache loses more than 20% of its entries between runs
BACKUP_STALE_DAYS = 3        # alert when no backup has succeeded for this long
# The scheduled 07:00 trade run writes this day-stamp on a clean exit (aether.run_guard,
# stamp="trade_execution"); a manual --force run writes none. Checked from 07:30 PT on a session day.
TRADE_RUN_STAMP = BASE_DIR / "Data" / "run_stamps" / "trade_execution.date"
TRADE_RUN_DUE = (7, 30)
PACK_STATUS_STALE_H = 30     # the evening pipeline rebuilds the OceanView pack daily; older = missed
# Where the pack writes its verdict (same folder as the pack's own default, paths.data_dir()).
PACK_STATUS_FILE = Path(paths.data_dir()) / oceanview_context.STATUS_NAME


# schtasks / Set-ScheduledTask must never block a watchdog cycle. On PROD (09-22 .. 10-08) a
# schtasks /create with no timeout and an inherited stdin never returned, and the hung run held
# the singleton lock for days.
_SCHTASKS_TIMEOUT_S = 60
# A watchdog cycle that still holds the lock after this long is treated as hung: it is killed
# and the lock is reclaimed. Preflight uses the same limit.
WATCHDOG_LOCK_MAX_AGE_MIN = 120
SYNC_TIMEOUT_S = 1500  # robocopy timeout for sync_data_folder (600 s timed out on PROD 11-04 and 11-05). Only the
                       # 22:10 backup task syncs; its 150-min limit covers the 120-min wait plus this.
CORE_SYNC_TIMEOUT_S = 300  # the top-level Data/ files (state, ledgers, workbook, config), copied before
                           # the full tree; the full sync timed out 11-04 → 11-08 (PROD review 11-09).
CORE_MAX_BYTES = 50 * 1024 * 1024  # the core pass skips larger files; the state files are a few MB at most

SELF_HEAL_PROMPT_FILE = BASE_DIR / "Data" / "self_healing_prompt.txt"

# --- Agnostic AI Self-Healing Tool Configuration ---
# Supports any AI CLI or custom scripts (Gemini CLI, Claude, local Codex, custom wrappers).
# Defaults to the Claude CLI (_DEFAULT_HEALER below); override with the AETHER_HEALER_CMD environment variable.
# Placeholders: {prompt} (inline text) or {prompt_file} (safe text file path, highly recommended for Windows).
_CLAUDE_EXE = os.path.expandvars(r"%USERPROFILE%\.gnai\claude\claude.exe")
_DEFAULT_HEALER = (
    f'"{_CLAUDE_EXE}" --allowedTools "Read,Glob,Grep"'
    ' --approval-mode plan'
    ' -p "{prompt_file}"'
)
HEALER_CMD_TEMPLATE = os.environ.get("AETHER_HEALER_CMD", _DEFAULT_HEALER)

def _within_window(ts_str: str, now: datetime.datetime, window_seconds: int = 3600) -> bool:
    """True if the ISO-like timestamp string is within window_seconds of now."""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            t = datetime.datetime.strptime(ts_str[:19], fmt)
            return (now - t).total_seconds() < window_seconds
        except ValueError:
            continue
    return False


def _check_plain_logs(now: datetime.datetime) -> list[str]:
    """Scan plain-text log files for error keywords in the last hour."""
    errors = []
    _error_words = {"ERROR", "FAILED", "FATAL", "CRASH", "TRACEBACK",
                    "UNBOUNDLOCALERROR", "UNICODEENCODEERROR", "SYMBOLOGY ERROR",
                    "PORTFOLIO ERROR"}
    _skip_words = {"0 ERRORS", "NO ERRORS"}
    for log_path in LOG_FILES:
        if not log_path.exists():
            continue
        try:
            with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
            for line in lines[-50:]:
                upper = line.upper()
                if "OHLCV:" in upper:
                    continue
                if not any(w in upper for w in _error_words):
                    continue
                if any(w in upper for w in _skip_words):
                    continue
                # Try to parse the timestamp from [YYYY-MM-DD HH:MM:SS] prefix
                ts_raw = line.split("]")[0].strip("[")
                if _within_window(ts_raw, now):
                    errors.append(f"[{log_path.name}] {line.strip()}")
        except Exception as e:
            _log.warning("Failed to read log file", extra={"path": str(log_path), "error": str(e)})
    return errors


def _check_structured_log(now: datetime.datetime) -> list[str]:
    """Scan aether.jsonl for ERROR entries in the last hour."""
    errors = []
    if not AETHER_JSONL.exists():
        return errors
    try:
        with open(AETHER_JSONL, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        for line in reversed(lines):  # Scan backwards to handle high volume log files efficiently
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            
            ts_str = entry.get("ts", "")
            # Since the log is chronological, if we encounter an entry older than 2 hours,
            # we can stop scanning backwards.
            if ts_str:
                parsed_t = None
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
                    try:
                        parsed_t = datetime.datetime.strptime(ts_str[:19], fmt)
                        break
                    except ValueError:
                        continue
                if parsed_t and (now - parsed_t).total_seconds() > 7200:
                    break

            if entry.get("level", "").upper() != "ERROR":
                continue
            if not _within_window(ts_str, now):
                continue
            module = entry.get("module", "")
            msg = entry.get("msg", "")
            extra = entry.get("extra", {})
            exc = entry.get("exc", "")
            detail = f" | {json.dumps(extra)}" if extra else ""
            if exc:
                # Include just the last line of the traceback
                detail += f" | {exc.strip().splitlines()[-1]}"
            errors.append(f"[{module}] {msg}{detail}")
        
        errors.reverse()  # Restore chronological order
    except Exception as e:
        _log.warning("Failed to scan structured log", extra={"error": str(e)})
    return errors


def check_logs(log_found: bool = True):
    """Audit all AETHER logs (plain text + structured JSONL) for errors in the last hour.

    ``log_found=False`` skips the "found issues" warning, for the re-audit later in the
    same cycle, which would otherwise log the same issues a second time."""
    now = datetime.datetime.now()
    errors = _check_plain_logs(now) + _check_structured_log(now)
    if errors and log_found:
        _log.warning("check_logs found issues", extra={"count": len(errors)})
    return errors

def extract_latest_traceback():
    """Extract the most recent multi-line traceback from the autonomous log."""
    log_path = BASE_DIR / "Data" / "autonomous_run.log"
    if not log_path.exists():
        return ""
    
    try:
        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
        
        # Look for the last "failed (Exit 1):" block
        parts = content.split("failed (Exit ")
        if len(parts) > 1:
            last_failure = parts[-1]
            return "AI Game failed (Exit " + last_failure[:1500] # Limit size safely
    except Exception as e:
        _log.error(f"Failed to extract traceback: {e}")
    return ""

def trigger_ai_self_healing(traceback):
    """Headlessly trigger the configured AI CLI Agent synchronously to self-heal the python codebase on the fly."""
    if SELF_HEAL_LOCK.exists():
        _log.console("  [Healer] Circuit breaker active (self_healing.lock found). Skipping AI trigger.")
        return False, "Circuit breaker active. Code needs manual review.", ""
    
    # Create the lock to prevent recursive self-healing loops
    with open(SELF_HEAL_LOCK, "w", encoding="utf-8") as f:
        f.write(f"Active since: {datetime.datetime.now()}\nTraceback: {traceback[:200]}\n")
        
    _log.error("🧠 [AETHER BRAIN] CRITICAL ERROR DETECTED. ACTIVATING SYNCHRONOUS SELF-HEALER...")
    
    _prompt_template = BASE_DIR / "prompts" / "self_healing.md"
    if _prompt_template.exists():
        prompt = _prompt_template.read_text(encoding="utf-8").replace("{traceback}", traceback)
    else:
        prompt = f"[AETHER SELF-HEALER] Pipeline crashed. Traceback:\n{traceback}\n\nRead the failing file, diagnose the root cause, apply a minimal fix, run python -m unittest discover tests, commit only if all tests pass."
    
    try:
        # Write the prompt to a safe text file to avoid Windows escaping issues
        with open(SELF_HEAL_PROMPT_FILE, "w", encoding="utf-8") as f:
            f.write(prompt)
            
        cmd = HEALER_CMD_TEMPLATE.format(
            prompt=prompt.replace('"', '\\"').replace('\n', ' '),
            prompt_file=str(SELF_HEAL_PROMPT_FILE)
        )
        _log.console(f"🚀 [AETHER BRAIN] Dispatching self-healing command (prompt written to file)")
        
        result = subprocess.run(
            cmd,
            shell=True,
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=300,
            errors="ignore"
        )
        
        # Merge stdout and stderr for full visibility
        console_log = f"STDOUT:\n{result.stdout}\n\nSTDERR:\n{result.stderr}"
        
        if result.returncode == 0:
            _log.console("✅ [AETHER BRAIN] Self-healing process completed successfully.")
            return True, "Self-healer executed successfully.", console_log
        else:
            _log.error(f"❌ [AETHER BRAIN] Self-healer exited with code {result.returncode}.")
            return False, f"Self-healer failed with exit code {result.returncode}.", console_log
            
    except subprocess.TimeoutExpired:
        _log.error("❌ [AETHER BRAIN] Self-healing process timed out (5 minute limit reached).")
        return False, "Self-healing process timed out (5 min limit reached).", "TIMEOUT"
    except Exception as e:
        _log.error(f"❌ Failed to run Self-Healer: {e}")
        # Clean up files if we fail to spawn (ephemeral locks — hard delete)
        trash.soft_delete(SELF_HEAL_LOCK, reason="self-heal-lock", force=True)
        trash.soft_delete(SELF_HEAL_PROMPT_FILE, reason="self-heal-prompt", force=True)
        return False, f"Execution failure: {e}", str(e)

def _first_report_of_failed_run(task: str, last_run: str) -> bool:
    """True the first time a failed run (task + its LastRunTime) is seen. With no LastRunTime
    the failure is always reported (nothing to tell runs apart). A task that fails and then
    never runs again (e.g. its trigger is disabled) is reported once and then stays quiet."""
    if not last_run:
        return True
    try:
        seen = json.loads(SCHEDULER_AUDIT_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    if seen.get(task) == last_run:
        return False
    seen[task] = last_run
    try:
        SCHEDULER_AUDIT_STATE.parent.mkdir(parents=True, exist_ok=True)
        SCHEDULER_AUDIT_STATE.write_text(json.dumps(seen, indent=1), encoding="utf-8")
    except OSError as e:
        _log.warning(f"Could not save the scheduler audit state: {e}")
    return True


# The per-task failed-run line check_task_scheduler logs. Those failures are reported through
# check_task_scheduler, once per failed run, so the log scan leaves them out. Other
# "[Scheduler Audit]" errors (e.g. an unreadable task manifest) have no other route to the email.
_AUDIT_FAILED_RUN = "failed on its last execution"


def _new_log_errors(errors: list[str], today: str) -> tuple[list[str], set]:
    """(log errors not yet emailed today, the day's signatures including them). Nothing is saved
    here: call _save_log_error_state only after the email went out, so a failed send doesn't
    mark the errors as sent."""
    try:
        state = json.loads(LOG_ERROR_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    seen = set(state.get(today, []))
    first, more = {}, {}
    for err in errors:
        if "[Scheduler Audit]" in err and _AUDIT_FAILED_RUN in err:
            continue
        sig = _error_signature(err)
        if sig in seen:
            continue
        if sig in first:
            more[sig] += 1
        else:
            first[sig], more[sig] = err, 0
    seen |= set(first)
    new = [e + (f"  (+{more[s]} more with the same error)" if more[s] else "") for s, e in first.items()]
    return new, seen


# Where a line's cause starts: an HTTP client/server error or a Python exception name.
_CAUSE_RE = re.compile(r"\b\d{3} (?:Client|Server) Error\b|\b[A-Z]\w*(?:Error|Exception)\b")


def _error_signature(err: str) -> str:
    """One signature per cause: the source tag plus the text from the error itself on, with
    digits as '#'. PROD 11-01/11-02: one OpenRouter 404 logged once per email subject and per
    stock, and each line counted as a new error, so the recovery email went out 5 times."""
    m = _CAUSE_RE.search(err)
    if m:
        source = err.split("]", 1)[0] + "] " if err.startswith("[") else ""
        err = source + err[m.start():]
    return re.sub(r"\d+", "#", err)[:200]


def _save_log_error_state(today: str, seen: set) -> None:
    """Record the day's emailed log-error signatures (after a successful send)."""
    try:
        LOG_ERROR_STATE.parent.mkdir(parents=True, exist_ok=True)
        LOG_ERROR_STATE.write_text(json.dumps({today: sorted(seen)}, indent=1), encoding="utf-8")
    except OSError as e:
        _log.warning(f"Could not save the log-error state: {e}")


def _report_status(compilation_passed, ai_triggered: bool, recovery_actions: list[str]) -> tuple[str, str]:
    """(color, text) for the recovery email's status badge. "HEALED" only when the watchdog acted
    (AI healer ran, or ghost processes were killed); findings alone read ATTENTION."""
    if compilation_passed == "SKIPPED":
        return "#7f8c8d", "SKIPPED (OFF-MARKET)"
    if not compilation_passed:
        return "#c0392b", "MANUAL INTERVENTION REQUIRED"
    if ai_triggered or any(a.startswith("Killed ghost") for a in recovery_actions):
        return "#27ae60", "NOMINAL (HEALED)"
    return "#e67700", "ATTENTION: SEE FINDINGS BELOW"


def check_task_scheduler():
    """Verify all AETHER tasks are present, and audit each for a failed last execution.

    Returns (missing, failed):
      missing = tasks absent from Task Scheduler (or unqueryable) -> safe to re-register.
      failed  = tasks that exist but whose last run exited with a real failure code ->
                alert only. Re-registering a crashed task does not fix the crash and would
                churn/reset it (and re-fire the alert) every hourly cycle, so failed tasks
                are surfaced for manual review, not routed through heal_tasks.
    """
    missing = []
    failed = []
    for task in _tasks():
        # Use absolute task path starting with backslash to prevent folder-relative lookup failures
        abs_task = f"\\{task}" if not task.startswith("\\") else task
        # Split abs_task into (name, folder) so the PowerShell audit below queries the SAME
        # location schtasks did — a root task ("\Name") -> TaskPath "\"; a foldered task
        # ("\AETHER_Agents\Name") -> TaskPath "\AETHER_Agents\". Hardcoding a folder here
        # would make Get-ScheduledTask find nothing and the audit silently never fire.
        task_name = abs_task.rsplit("\\", 1)[-1]
        task_path = abs_task[: len(abs_task) - len(task_name)] or "\\"
        try:
            result = subprocess.run(["schtasks", "/query", "/tn", abs_task], capture_output=True, text=True, errors="replace",
                                    stdin=subprocess.DEVNULL, timeout=_SCHTASKS_TIMEOUT_S)
            if result.returncode != 0:
                # Avoid assuming a task is missing on environment failures, access issues,
                # or DLL initialization crashes (e.g. exit code 3221225794 / 0xC0000142).
                output = f"{result.stdout or ''} {result.stderr or ''}".lower()
                if "cannot find" in output or "not find" in output:
                    missing.append(task)
            else:
                # Query LastTaskResult via PowerShell to catch silent crashes/terminations.
                ps_cmd = [
                    "powershell.exe", "-NoProfile", "-Command",
                    f"$i = Get-ScheduledTask -TaskName '{task_name}' -TaskPath '{task_path}' -ErrorAction SilentlyContinue | Get-ScheduledTaskInfo; "
                    "if ($i) { \"$($i.LastTaskResult)|$(if ($i.LastRunTime) { $i.LastRunTime.ToString('o') })\" }"
                ]
                ps_res = subprocess.run(ps_cmd, capture_output=True, text=True, errors="replace",
                                        stdin=subprocess.DEVNULL, timeout=_SCHTASKS_TIMEOUT_S)
                if ps_res.returncode == 0:
                    try:
                        code_str, _, last_run = ps_res.stdout.strip().partition("|")
                        res_code = int(code_str)
                        # Benign LastTaskResult codes (WinError.h SCHED_S_*): 0=Success,
                        # 267008=READY, 267009=RUNNING, 267011=HAS_NOT_RUN, 267012=NO_MORE_RUNS,
                        # 267035=SOME_TRIGGERS_FAILED, 267045=QUEUED. Anything else (a real app exit code,
                        # or 267014=TERMINATED) is a genuine execution failure.
                        benign = (0, 267008, 267009, 267011, 267012, 267035, 267045)
                        if res_code not in benign and _first_report_of_failed_run(task, last_run):
                            _log.error(f"🛑 [Scheduler Audit] Task '{task}' failed on its last execution (Exit Code: {res_code}).")
                            failed.append(task)
                    except ValueError:
                        pass
        except subprocess.TimeoutExpired:
            # A hung query is not evidence the task is missing; skip it this cycle.
            _log.warning(f"[Scheduler Audit] Query for '{task}' timed out after {_SCHTASKS_TIMEOUT_S}s; skipped.")
        except OSError:
            missing.append(task)
    return missing, failed

# Only console processes whose command line references THIS repo are AETHER-owned
# and therefore safe to purge. 30-minute minimum age matches roadmap #29(b).
_ORPHAN_MIN_AGE_MIN = 30


def _parse_listener_pids_8888(netstat_stdout: str) -> set[int]:
    """Pure: extract PIDs of processes *listening* on port 8888 from `netstat -ano`
    output. Identifies a listener by the invariant socket shape (TCP, local address
    ends in :8888, foreign address is the null endpoint) rather than the word
    "LISTENING", which is localized on non-English Windows.
    """
    pids: set[int] = set()
    for line in netstat_stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local, foreign, pid = parts[1], parts[2], parts[-1]
        if not local.endswith(":8888"):
            continue
        # A listening socket has no bound peer; an established connection does.
        if foreign not in ("0.0.0.0:0", "[::]:0", "*:*"):
            continue
        if pid.isdigit() and int(pid) > 0:
            pids.add(int(pid))
    return pids


def _select_stale_server_pids(server_processes: list) -> list:
    """Pure: given [(pid, creation_date_str), ...] for the duplicate server.py
    binders, return the PIDs to terminate — every one except the newest (latest
    creation date). Keeping the newest preserves the just-started server.
    """
    if len(server_processes) <= 1:
        return []
    ordered = sorted(server_processes, key=lambda x: x[1])
    return [pid for pid, _ in ordered[:-1]]


def check_port_8888_sentry():
    """Verify if multiple processes are trying to bind to port 8888 (the Web UI port)
    and automatically terminate any duplicate server.py processes.
    """
    if sys.platform != "win32":
        return
    try:
        # Run netstat to find listening processes on port 8888
        res = subprocess.run(["cmd.exe", "/c", "netstat -ano | findstr :8888"], capture_output=True, text=True, errors="ignore")
        pids = _parse_listener_pids_8888(res.stdout)

        if len(pids) > 1:
            _log.warning(f"⚠️ Port Sentry: Multiple processes ({pids}) binding to port 8888!")
            server_processes = []
            for pid in pids:
                cmd = ["powershell.exe", "-NoProfile", "-Command", f"Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}' | Select-Object CreationDate, CommandLine | ConvertTo-Json"]
                proc_res = subprocess.run(cmd, capture_output=True, text=True, errors="ignore")
                if proc_res.returncode == 0 and proc_res.stdout.strip():
                    try:
                        proc_data = json.loads(proc_res.stdout)
                        cmdline = proc_data.get("CommandLine") or ""
                        if "server.py" in cmdline.lower():
                            creation_date = proc_data.get("CreationDate") or ""
                            server_processes.append((pid, creation_date))
                    except Exception:
                        pass

            for pid in _select_stale_server_pids(server_processes):
                _log.warning(f"🧹 Port Sentry: Terminating duplicate older server.py process (PID={pid})")
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    except Exception as e:
        _log.warning(f"Port Sentry check failed (non-fatal): {e}")


def _select_orphans_to_purge(procs: list, repo_path: str,
                             min_age_min: float = _ORPHAN_MIN_AGE_MIN) -> list:
    """Pure: from the PowerShell process snapshot (a list of dicts with keys
    ProcessId, AgeMinutes, CommandLine, ChildCount), return the PIDs that are
    SAFE to force-kill.

    Safety contract (this is the whole point of the function): a process is
    purged only if it is **AETHER-owned** — its command line references this
    repo's directory — AND it is childless AND older than the TTL. A process we
    cannot attribute to AETHER is never returned, no matter how old or idle, so
    the sweep can never touch the user's own shells or unrelated console hosts.
    """
    repo = (repo_path or "").replace("\\", "/").lower()
    victims: list = []
    if not repo:
        return victims
    for p in procs:
        cmdline = (p.get("CommandLine") or "").replace("\\", "/").lower()
        if repo not in cmdline:
            continue  # not AETHER-owned → never kill (non-invasive)
        try:
            if int(p.get("ChildCount") or 0) != 0:
                continue
            if float(p.get("AgeMinutes") or 0) <= min_age_min:
                continue
            victims.append(int(p["ProcessId"]))
        except (TypeError, ValueError, KeyError):
            continue
    return victims


def clean_orphaned_containers():
    """Force-terminate ONLY AETHER-owned orphaned powershell.exe/conhost.exe
    processes — childless, older than 30 minutes, and whose command line points at
    this repo. PowerShell only *snapshots* the process table (PID, age, child
    count, command line); the kill decision is made by the pure, tested
    `_select_orphans_to_purge` in Python. This keeps the sweep "non-invasive" per
    roadmap #29(b): it can never kill the user's own shells, unrelated console
    hosts, or a non-AETHER job.
    """
    if sys.platform != "win32":
        return
    try:
        # Snapshot only — no Stop-Process here; Python decides and kills.
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name = 'powershell.exe' or Name = 'conhost.exe'\" | "
            "ForEach-Object { "
            "  $p = $_; "
            "  $kids = @(Get-CimInstance Win32_Process -Filter \"ParentProcessId = $($p.ProcessId)\").Count; "
            "  [PSCustomObject]@{ "
            "    ProcessId = $p.ProcessId; "
            "    AgeMinutes = ((Get-Date) - $p.CreationDate).TotalMinutes; "
            "    CommandLine = $p.CommandLine; "
            "    ChildCount = $kids "
            "  } "
            "} | ConvertTo-Json -Depth 2"
        )
        cmd = ["powershell.exe", "-NoProfile", "-Command", ps_cmd]
        res = subprocess.run(cmd, capture_output=True, text=True, errors="ignore")
        if not res.stdout.strip():
            return
        data = json.loads(res.stdout)
        if isinstance(data, dict):   # ConvertTo-Json emits a bare object for a single row
            data = [data]
        for pid in _select_orphans_to_purge(data, str(BASE_DIR)):
            _log.warning(f"🧹 Process Sentry: purging orphaned AETHER console process PID={pid} "
                         f"(childless, >{_ORPHAN_MIN_AGE_MIN}min)")
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    except Exception as e:
        _log.warning(f"Orphaned process cleanup failed (non-fatal): {e}")


def supervise_processes():
    """R&D #29: Autonomous Process Supervisor & Port Sentry.
    Detects and cleans up port 8888 socket duplicates and orphaned console host processes.
    """
    _log.console("🔍 Running Autonomous Process Supervisor & Port Sentry (R&D #29)...")
    check_port_8888_sentry()
    clean_orphaned_containers()


def purge_stray_tasks():
    """Detect Task Scheduler entries in our namespace that are not in the TASKS white-list.

    Log-only by default: deletion is DESTRUCTIVE and can catch legitimate ad-hoc tasks
    (e.g. a *_Test entry), so a stray is only auto-deleted when AETHER_PURGE_STRAY_TASKS=1
    is explicitly set. Otherwise it is reported and left in place.
    """
    do_delete = os.environ.get("AETHER_PURGE_STRAY_TASKS", "").strip() == "1"
    try:
        # Query all scheduled tasks recursively in LIST format with verbose details
        result = subprocess.run(["schtasks", "/query", "/fo", "LIST", "/v"], capture_output=True, text=True, errors="replace",
                                stdin=subprocess.DEVNULL, timeout=_SCHTASKS_TIMEOUT_S)
        if result.returncode == 0:
            tasks = []
            current = {}
            for line in result.stdout.splitlines():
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
            aether_tasks = [t["taskname"] for t in tasks if "aether" in t["taskname"].lower() or "analyzefindata" in t["taskname"].lower()]

            # Whitelist = the full \AETHER_Agents\ paths of the audited tasks, nothing else. A task
            # with the same name at the root or in another folder is a duplicate (the 10-12 double
            # 05:30 / 07:00 runs), as are the old root tasks (AnalyzeFinData_*, Project_AETHER_Watchdog).
            # Retired tasks are known, not strays: the registrar disables them.
            whitelist = {t.lower() for t in _tasks() + _retired_tasks()}
            stray_tasks = [name for name in aether_tasks if name.lower() not in whitelist]

            if stray_tasks:
                if not do_delete:
                    _log.warning(f"[Stray-Task] Detected {len(stray_tasks)} task(s) outside the production white-list "
                                 f"(log-only; set AETHER_PURGE_STRAY_TASKS=1 to delete): {stray_tasks}")
                else:
                    _log.warning(f"[Stray-Task] Purging {len(stray_tasks)} stray task(s) (AETHER_PURGE_STRAY_TASKS=1): {stray_tasks}")
                    for t in stray_tasks:
                        del_res = subprocess.run(["schtasks", "/delete", "/tn", t, "/f"], capture_output=True, text=True, errors="replace",
                                                 stdin=subprocess.DEVNULL, timeout=_SCHTASKS_TIMEOUT_S)
                        if del_res.returncode == 0:
                            _log.info(f"[Stray-Task] Deleted stray task '{t}'.")
                        else:
                            _log.error(f"[Stray-Task] Failed to delete '{t}' (rc={del_res.returncode}): {del_res.stderr.strip()}")
    except Exception as e:
        _log.error(f"Failed to execute stray task purge: {e}")

def check_data_freshness():
    """Ensure the workbook was updated in the last 24h."""
    if not XLSX_FILE.exists():
        return "CRITICAL: state_of_the_day.xlsx missing!"
    
    mtime = datetime.datetime.fromtimestamp(XLSX_FILE.stat().st_mtime)
    if (datetime.datetime.now() - mtime).total_seconds() > 90000: # ~25 hours
        return f"WARNING: Data is stale. Last updated: {mtime}"
    return None


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _cache_entry_counts():
    """Entries in each market-data cache dir (one listdir each). Honors AETHER_CACHE_DIR."""
    counts = {}
    for name in SENTINEL_DIRS:
        d = Path(paths.cache_dir()) / name
        counts[name] = len(os.listdir(d)) if d.is_dir() else 0
    return counts


def check_data_sentinel():
    """Alert when a market-data cache shrank sharply since the last run.

    Returns a list of alert strings. On 2026-10-06 Data/Symbol (551,396 files) and
    Data/Symbol_full (578) were wiped and nothing noticed. While alerting, the LAST GOOD
    baseline is kept, so the alert repeats on every run until the data is restored.
    """
    now = _cache_entry_counts()
    prev = (_read_json(DATA_SENTINEL_FILE) or {}).get("counts")
    alerts = []
    if prev:
        for name, before in prev.items():
            after = now.get(name, 0)
            if before and after < before * (1 - SENTINEL_MAX_DROP):
                alerts.append(f"CRITICAL: Data/{name} dropped from {before} to {after} entries since the "
                              f"last watchdog run. Restore it from the backup before running the game or "
                              f"pipeline (an empty OHLCV cache makes every symbol stale). If the drop was "
                              f"intentional (a planned prune), delete {DATA_SENTINEL_FILE.name} to accept "
                              f"the new size.")
    if not alerts:
        _write_json(DATA_SENTINEL_FILE, {"counts": now, "recorded": datetime.datetime.now().isoformat()})
    return alerts


def _record_backup_status(result):
    """Record a sync_data_folder() outcome; keeps the time of the last success."""
    status = _read_json(BACKUP_STATUS_FILE) or {}
    now = datetime.datetime.now().isoformat()
    if result == "core_ok":     # the core pass only; the full pass records last_attempt/last_result
        status["last_core_success"] = now
    else:
        status.update(last_attempt=now, last_result=result)
        if result == "ok":
            status["last_success"] = now
    try:
        _write_json(BACKUP_STATUS_FILE, status)
    except OSError as e:
        _log.warning(f"⚠️ Could not record backup status: {e}")


def backup_status() -> dict:
    """The recorded backup outcome: {"last_attempt", "last_result", "last_success"} (any may be
    missing). Written by sync_data_folder(), which only the AETHER_Data_Backup task calls."""
    return _read_json(BACKUP_STATUS_FILE) or {}


def check_backup_health():
    """Alert when no backup has succeeded for BACKUP_STALE_DAYS (or ever)."""
    status = _read_json(BACKUP_STATUS_FILE) or {}
    last_ok, last_result = status.get("last_success"), status.get("last_result", "unknown")
    if not last_ok:
        return [f"WARNING: no successful Data backup has been recorded (last result: {last_result})."]
    try:
        age = datetime.datetime.now() - datetime.datetime.fromisoformat(last_ok)
    except ValueError:
        return [f"WARNING: backup status is unreadable (last_success={last_ok!r})."]
    if age.days >= BACKUP_STALE_DAYS:
        core = status.get("last_core_success") or "never"
        if last_result == "timeout":
            cause = (f"The full sync ran out of time ({SYNC_TIMEOUT_S}s). "
                     f"Core state files last copied: {core}.")
        else:
            cause = f"The backup share may be unreachable. Core state files last copied: {core}."
        return [f"WARNING: last successful Data backup was {age.days} days ago ({last_ok}); "
                f"last result: {last_result}. {cause}"]
    return []


def check_trade_run_today(now=None):
    """Alert when an NYSE session day has no scheduled trade run by TRADE_RUN_DUE (Pacific).

    PROD 2026-11-11: the 07:00 run never happened and nothing said so (PROD review 11-12)."""
    now = now or datetime.datetime.now(pytz.timezone("America/Los_Angeles"))
    today = now.date()
    if not market_calendar.is_session(today) or (now.hour, now.minute) < TRADE_RUN_DUE:
        return []
    try:
        last = TRADE_RUN_STAMP.read_text(encoding="utf-8").strip() if TRADE_RUN_STAMP.exists() else ""
    except OSError as e:
        last = f"unreadable ({e})"
    if last == today.isoformat():
        return []
    return [f"WARNING: no scheduled trade run today ({today.isoformat()}); the last one was "
            f"{last or 'never'}. Check the AETHER_ExecuteTrades task and execute_trades_agent.log. "
            "To trade today, run: ai_portfolio_game.py --run --force"]


def check_context_pack_health():
    """Alert when the OceanView context pack's last build was "failed", or it stopped being
    rebuilt (status older than PACK_STATUS_STALE_H). Reads the verdict the pack writes on every
    scheduled (daily_task) build (oceanview_context.STATUS_NAME; interactive reads don't write it). No status yet (never built, e.g. right after a deploy)
    is not an alert: the next evening pipeline creates it. "degraded" is logged by the pack
    itself, not emailed here."""
    status = _read_json(PACK_STATUS_FILE)
    if status is None:
        return []
    at = status.get("generated_at")
    try:
        built = datetime.datetime.fromisoformat(at)
    except (TypeError, ValueError):
        return [f"WARNING: the OceanView context pack status is unreadable (generated_at={at!r})."]
    if built.tzinfo is None:
        built = built.astimezone()                     # naive = local time
    age_h = (datetime.datetime.now(datetime.timezone.utc) - built).total_seconds() / 3600
    alerts = []
    if age_h > PACK_STATUS_STALE_H:
        alerts.append(f"WARNING: the OceanView context pack was last built {age_h:.0f} h ago ({at}). "
                      f"The evening pipeline (daily_task) should rebuild it every day.")
    if status.get("health") == "failed":
        detail = "; ".join(status.get("warnings") or [])[:400]
        alerts.append(f"CRITICAL: the OceanView context pack's last build ({at}) is FAILED, so "
                      f"don't advise on account numbers until it recovers. {detail}")
    return alerts


def _alert_key(alert):
    """Identity of an alert for throttling: its text with the numbers blanked, so the same
    alert repeated hourly (counts unchanged or not) is one key, but a different alert —
    another folder, or a CRITICAL after a WARNING — is a new one."""
    return re.sub(r"\d+", "#", alert)


def send_data_alerts(alerts, subject="🛑 Project AETHER: data-loss / backup alert",
                     heading="Project AETHER: data-loss / backup alert"):
    """Email data-loss / backup alerts; each distinct alert at most once per calendar day.

    Throttled PER ALERT, not per day: a single daily marker let the first alert of the
    day (e.g. an unreachable-backup WARNING) silence a later CRITICAL cache wipe.
    """
    if not alerts:
        return
    for a in alerts:
        _log.error(a)
    today = datetime.date.today().isoformat()
    marker = _read_json(DATA_ALERT_MARKER) or {}
    sent = set(marker.get("sent", [])) if marker.get("date") == today else set()
    new = [a for a in alerts if _alert_key(a) not in sent]
    if not new:
        return
    # Escaped: alert text can carry exception messages (e.g. the pack's warnings).
    body = (f"<h3>{html.escape(heading)}</h3><ul>"
            + "".join(f"<li>{html.escape(a)}</li>" for a in new) + "</ul>")
    try:
        notify.send_email(subject, body, is_html=True)
        _write_json(DATA_ALERT_MARKER, {"date": today, "sent": sorted(sent | {_alert_key(a) for a in new})})
    except Exception as e:
        _log.error(f"❌ Failed to send data alert email: {e}")

def heal_tasks(missing_tasks, force=False):
    """Report missing scheduled tasks. The watchdog never creates tasks itself: every task is
    registered by scripts/utils/register_agent_tasks.ps1 from the manifest (one source). The old
    in-watchdog registrar re-created legacy root tasks that duplicated AETHER_Agents ones."""
    tasks = list(_tasks() if force else missing_tasks)
    if tasks:
        _log.warning(f"⚠️ Missing scheduled task(s): {', '.join(tasks)}. Re-register them with "
                     "scripts/utils/register_agent_tasks.ps1 in an elevated PowerShell; the watchdog does not create them.")


def kill_ghost_processes():
    """Kill hung background python processes that might be locking resources."""
    _log.console("🧹 Cleaning up hung background python processes...")
    try:
        # We strictly terminate background python processes holding AnalyzeFinData resources.
        # We NEVER forcefully terminate excel.exe automatically because the user may have
        # other open, unsaved, and highly important unrelated spreadsheets!
        subprocess.run(["powershell", "Get-Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'AnalyzeFinData' } | Stop-Process -Force"], capture_output=True)
    except:
        pass

def is_market_hours() -> bool:
    """Return True if current time is within active US equity market hours (6:30 AM - 1:15 PM PST, weekdays)."""
    try:
        tz_la = pytz.timezone("America/Los_Angeles")
        now_la = datetime.datetime.now(tz_la)
    except Exception:
        now_la = datetime.datetime.now()
        
    # Check weekday (Saturday=5, Sunday=6)
    if now_la.weekday() in (5, 6):
        return False
        
    # Check time: 6:30 AM - 1:15 PM Pacific
    # 6:30 AM = 390 min; 1:15 PM = 795 min
    current_minutes = now_la.hour * 60 + now_la.minute
    if 390 <= current_minutes <= 795:
        return True
    return False


# Browser profiles under Data/ that a running browser keeps open (E*TRADE login, Chaikin CDP
# renewal). The full backup pass skips them.
BROWSER_PROFILE_DIRS = ("etrade_chrome_profile", "chaikin_chrome_profile", "etrade_firefox_profile")


def _robocopy_errors(stdout: str, limit: int = 5) -> str:
    """The first `limit` ERROR lines robocopy printed, joined; '' if there are none."""
    lines = [ln.strip() for ln in (stdout or "").splitlines() if "ERROR" in ln]
    more = f" (+{len(lines) - limit} more)" if len(lines) > limit else ""
    return " | ".join(lines[:limit]) + more if lines else ""


def sync_data_folder() -> bool:
    """Sync the local Data folder to the backup Z: drive if available.
    Returns True on success (or skipped if drive is offline), False on error.
    """
    if is_market_hours():
        _log.info("⏸️ Active NYSE market hours in progress (6:30 AM - 1:15 PM PST). Skipping Data sync to prevent resource/file locks.")
        return True # Safe bypass to prevent locking active databases/workbooks during trading
        
    src = BASE_DIR / "Data"
    dst = r"\\10.0.0.156\Storage\Yura\Develop\StockTrading\AnalyzeFinData\Data"
    
    if not src.exists():
        _log.warning(f"⚠️ Source Data folder does not exist: {src}")
        return False
        
    try:
        dst_path = Path(dst)
        z_drive = dst_path.anchor
        if not os.path.exists(z_drive):
            _log.warning(f"⚠️ Backup drive {z_drive} is not connected or accessible. Skipping Data sync.")
            _record_backup_status("offline")  # check_backup_health() makes a long outage loud
            return True # Not a failure of sync itself, just offline
            
        dst_path.mkdir(parents=True, exist_ok=True)
        # 1. Core state first: the top-level files only (no /E), without logs and without files over
        # CORE_MAX_BYTES (archives such as Symbol.zip), so a full-tree timeout no longer leaves the
        # game state, ledgers and workbook unbacked. The full pass below still copies the rest.
        core_cmd = ["robocopy", str(src), dst, "/R:1", "/W:1", "/NFL", "/NDL", "/NJH", "/NJS",
                    f"/MAX:{CORE_MAX_BYTES}", "/XF", "*.log"]
        try:
            core = subprocess.run(core_cmd, capture_output=True, text=True, errors="replace",
                                  timeout=CORE_SYNC_TIMEOUT_S)
            if core.returncode < 8:
                _log.info(f"✅ Core state files copied to {dst}.")
                _record_backup_status("core_ok")
            else:
                # robocopy writes its errors to stdout (stderr stays empty), so name the failed files from there.
                _log.error(f"❌ Core state copy failed (rc={core.returncode}). "
                           f"{_robocopy_errors(core.stdout) or 'Stderr: ' + (core.stderr or '').strip()}")
        except subprocess.TimeoutExpired:
            _log.error(f"❌ Core state copy timed out ({CORE_SYNC_TIMEOUT_S}s limit reached).")

        # 2. The full tree (caches included).
        _log.console(f"🔄 Syncing Data folder to: {dst} ...")
        # Use /E (recursive copy, NO DELETIONS) instead of /MIR to prevent data loss on backup drive.
        # Exclude the live browser profiles: robocopy fails on the files an open browser
        # locks (Default/Crashpad/GPUPersistentCache), which makes every night rc >= 8.
        # The Symbol/Symbol_full caches stay in the backup; SYNC_TIMEOUT_S is sized for them.
        cmd = [
            "robocopy", str(src), dst, "/E", "/R:1", "/W:1", "/MT:8", "/NFL", "/NDL", "/NJH", "/NJS",
            "/XD", *BROWSER_PROFILE_DIRS,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=SYNC_TIMEOUT_S)
        if result.returncode < 8:
            _log.info(f"✅ Data folder successfully synchronized to {dst}.")
            _record_backup_status("ok")
            return True
        else:
            # robocopy prints its per-file errors on stdout; stderr is empty (PROD 12-07..12-16).
            _log.error(f"❌ Robocopy sync failed (rc={result.returncode}). "
                       f"{_robocopy_errors(result.stdout) or 'Stderr: ' + result.stderr.strip()}")
            _record_backup_status("error")
            return False
    except subprocess.TimeoutExpired:
        _log.warning(f"⚠️ Data folder sync timed out ({SYNC_TIMEOUT_S}s limit reached). This is an incomplete backup.")
        _record_backup_status("timeout")
        return False # Treat timeout as a failure, not a success, per mandatory backup policy
    except Exception as e:
        _log.error(f"❌ Failed to sync Data folder to Z: drive: {e}", exc_info=True)
        _record_backup_status("error")
        return False

def is_pid_running(pid: int) -> bool:
    """Return True if a python process with the given PID is actively running on Windows."""
    if pid <= 0:
        return False
    try:
        res = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, errors="replace",
                             stdin=subprocess.DEVNULL, timeout=_SCHTASKS_TIMEOUT_S)
        return "No tasks" not in res.stdout and str(pid) in res.stdout and "python" in res.stdout.lower()
    except Exception:
        return False

def _recovery_next_steps_html(compilation_passed, ai_triggered) -> str:
    """Render the SECTION-4 "Next Steps" <li> bullets for the recovery email.

    ``compilation_passed`` is tri-state: ``True`` (validation ran and passed),
    ``False`` (ran and failed), or the string ``"SKIPPED"`` (off-market — the
    compile check was deliberately not run). Only a *verified* ``True`` may emit
    the success bullets: ``"SKIPPED"`` is a truthy string, so testing it truthily
    printed "pushed the fix to the main branch" under an OFF-MARKET badge — a
    false-green. Hence the strict ``is True`` / ``is False`` identity checks.
    """
    items = []
    if compilation_passed is True and ai_triggered:
        items.append('<li><b>AETHER Self-Healer:</b> Surgically patched the codebase and pushed the fix to the main branch.</li>')
    if compilation_passed is True:
        items.append('<li><b>Automatic Resume:</b> Normal scheduled trading tasks will continue on their next hourly trigger.</li>')
    if ai_triggered:
        items.append('<li><b>Action Required:</b> Please delete the circuit breaker lock file at <span style="font-family: monospace; background: #ffe0b2; padding: 2px 4px;">Data/self_healing.lock</span> to enable future self-healing runs once you are satisfied with this fix.</li>')
    if compilation_passed is False:
        items.append('<li><b>Alert:</b> The codebase failed to compile after the self-healing attempt. Immediate manual developer intervention is required.</li>')
    return "\n                    ".join(items)


def _pid_is_watchdog(pid: int) -> bool:
    """True when the process's command line runs watchdog.py. False when it doesn't or can't be read."""
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
            capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
            timeout=_SCHTASKS_TIMEOUT_S)
        return "watchdog.py" in (res.stdout or "").lower()
    except Exception as e:
        _log.warning(f"⚠️ Could not read the command line of PID={pid}: {e}")
        return False


def _acquire_singleton_lock() -> bool:
    """Take the cross-process watchdog lock. Returns False when a live, recent instance holds it.

    A lock older than WATCHDOG_LOCK_MAX_AGE_MIN whose PID is still alive belongs to a hung cycle:
    if that PID is really running watchdog.py, kill its process tree (it may be stuck in a child
    such as schtasks); either way take over the lock.
    """
    lock_file = WATCHDOG_LOCK_FILE
    if lock_file.exists():
        try:
            with open(lock_file, "r") as f:
                old_pid = int(f.read().strip())
            if is_pid_running(old_pid):
                age_min = (datetime.datetime.now().timestamp() - lock_file.stat().st_mtime) / 60
                if age_min < WATCHDOG_LOCK_MAX_AGE_MIN:
                    _log.warning(f"⚠️ Watchdog execution blocked: another instance is already running (PID={old_pid}). Exiting.")
                    return False
                if not _pid_is_watchdog(old_pid):
                    # Windows reuses PIDs: after a reboot the lock can name another python process
                    # (server, game, pipeline). Never kill that; the lock itself is just stale.
                    _log.warning(f"⚠️ Stale watchdog lock ({age_min:.0f} min) names PID={old_pid}, which is not "
                                 "running watchdog.py. Taking the lock without killing it.")
                else:
                    _log.error(f"🛑 Watchdog PID={old_pid} has held the lock for {age_min:.0f} min "
                               f"(limit {WATCHDOG_LOCK_MAX_AGE_MIN}); treating it as hung, killing it and taking over.")
                    kill = subprocess.run(["taskkill", "/F", "/T", "/PID", str(old_pid)], capture_output=True,
                                          text=True, errors="replace", stdin=subprocess.DEVNULL,
                                          timeout=_SCHTASKS_TIMEOUT_S)
                    if kill.returncode != 0:
                        _log.error(f"❌ taskkill PID={old_pid} failed (rc={kill.returncode}): "
                                   f"{(kill.stderr or kill.stdout or '').strip()}. Continuing alongside it.")
        except Exception as e:
            _log.warning(f"⚠️ Lock file unreadable or corrupt ({e}). Overriding...")

    # Create or update the lock file with our current PID
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_file, "w") as f:
            f.write(str(os.getpid()))
        # Register automatic cleanup of the lock file upon process termination
        atexit.register(lambda: trash.soft_delete(lock_file, reason="watchdog-lock", force=True))
    except Exception as e:
        _log.error(f"❌ Failed to write watchdog lock file: {e}")
        return False
    return True


def run_watchdog():
    # Enforce a strict cross-process execution singleton to prevent 2 watchdogs from running concurrently
    if not _acquire_singleton_lock():
        return

    _log.console(f"[{datetime.datetime.now()}] Project AETHER Healer starting...")
    
    # 0. E*TRADE Proactive Session Keeper — idempotent catch-up for the daily 05:15 door.
    #    scheduled_reauth() renews first (pure HTTP, no browser), and only if that fails AND the
    #    persistent profile is trusted does it open the ONE allowed automated browser — with a
    #    once/day + breaker gate, so an hourly watchdog can't hammer it (a missed 05:15 self-heals
    #    within the hour, then no-ops the rest of the day). It NEVER opens a browser while trust is
    #    down; it latches 'sms_required' and we alert a human. A token momentarily dead between
    #    midnight-ET and the 05:15 refresh is normal — we log it, we do NOT fail the run.
    try:
        # On ET weekends this only renews; it won't log in (reason 'weekend').
        rr = etrade.scheduled_reauth("production", weekend_mint=False)
    except Exception as e:
        rr = {"ok": False, "reason": "error"}
        _log.error(f"  [Healer] E*TRADE scheduled_reauth raised: {e}", exc_info=True)

    if rr.get("ok"):
        _log.info(f"  [Healer] E*TRADE production session OK ({rr.get('reason')}).")
    elif rr.get("reason") in ("sms_required", "unseeded"):
        # Trust lapsed — a human must re-seed. Throttled email + desktop push (once per episode).
        _log.error(f"  🛑 [Healer] E*TRADE needs manual re-auth (reason: {rr.get('reason')}).")
        try:
            notify.send_reauth_alert("production", rr["reason"])
        except Exception as ne:
            _log.error(f"  ❌ Failed to send E*TRADE re-auth alert: {ne}")
    else:
        # 'failed' / 'breaker' (cooling) / 'in_progress' / 'renewed'-miss / transient — normal,
        # not an alarm here. A sustained 'failed' streak self-reports: scheduled_reauth's own
        # breaker/failure site fires the throttled alert once the count hits the hard-block
        # threshold (so we don't email on the FIRST failure). Just log.
        _log.info(f"  [Healer] E*TRADE re-auth deferred (reason: {rr.get('reason')}). No action.")

    # 0b. Chaikin Proactive Session Keeper — uses cross-process singleton
    try:
        session = powergauge.ensure_valid_session()
        if session and session.get("jsessionid"):
            _log.info("  [Healer] Chaikin Analytics session is valid.")
        else:
            _log.error("  [Healer] Chaikin Analytics session renewal failed — manual login required.")
    except Exception as e:
        _log.error("Chaikin session keep-alive failed", extra={"error": str(e)}, exc_info=True)

    # ── Night-Hours Sentry Optimization (R&D #36) ──
    # Token refreshing is our absolute highest priority. During weekends and night hours,
    # we do not have active trading, but we still have scheduled after-hours scripts (syncs,
    # backups, audits) that must be monitored 24/7. To prevent task hangs or timeouts overnight,
    # we continue to audit tasks and logs 24/7, but we strictly skip only the heavy, slow
    # background tasks (process supervisor, compilation checks).
    try:
        tz_la = pytz.timezone("America/Los_Angeles")
        now_la = datetime.datetime.now(tz_la)
    except Exception:
        now_la = datetime.datetime.now()

    # Active operational window: Weekdays between 5:00 AM and 1:30 PM Pacific.
    is_weekend = now_la.weekday() in (5, 6)
    current_minutes = now_la.hour * 60 + now_la.minute
    is_active_window = not is_weekend and (300 <= current_minutes <= 810)  # 5:00 AM to 1:30 PM PST

    # 1. Gather Initial System Health Data
    initial_errors = check_logs()
    missing_tasks, failed_tasks = check_task_scheduler()
    data_issue = check_data_freshness()
    # 1a. Data-loss sentinel + backup health. They alert on their own: the recovery report
    #     below is only sent for healing actions or log errors, so a data issue never emailed.
    data_alerts = check_data_sentinel() + check_backup_health() + check_trade_run_today()
    send_data_alerts(data_alerts)
    # 1a'. OceanView context pack health gate (pack rebuilt by the evening daily_task).
    send_data_alerts(check_context_pack_health(),
                     subject="🛑 Project AETHER: OceanView context pack alert",
                     heading="Project AETHER: OceanView context pack alert")
    
    # 1b. Clean up any stray/duplicate AETHER tasks (Pillar 1 Self-Sanitation)
    purge_stray_tasks()

    # 1bb. Process Supervisor & Port Sentry (R&D #29)
    if is_active_window:
        supervise_processes()
    else:
        _log.info("💤 [Night-Hours Skip] Skipping heavy process supervisor and port sentry overnight.")

    # 1c. Empty the auth-state garbage can past its retention window. Rejected/revoked
    #     token files are soft-deleted (moved to Data/.trash, kept ~1 month for recovery)
    #     rather than hard-deleted; this is where they are finally purged.
    try:
        n_trashed = trash.purge_trash()
        if n_trashed:
            _log.info(f"  [Healer] Purged {n_trashed} expired file(s) from the auth trash.")
    except Exception as e:
        _log.error(f"  [Healer] Trash purge failed: {e}")

    recovery_actions = []
    ai_triggered = False
    ai_status = ""
    ai_console_log = ""
    original_traceback = extract_latest_traceback()
    
    # 2. Heal task scheduler missing tasks
    if missing_tasks:
        heal_tasks(missing_tasks)   # warns only; it does not create tasks
        recovery_actions.append(f"Missing scheduled tasks (not re-created; register them with "
                                f"scripts/utils/register_agent_tasks.ps1, elevated): {', '.join(missing_tasks)}")

    # 2b. Tasks that exist but failed their last run: alert (the email fires on a non-empty
    #     recovery_actions) but do NOT re-register — a crash isn't cured by re-registration,
    #     and re-registering every hourly cycle would churn the task and reset manual tuning.
    if failed_tasks:
        recovery_actions.append(
            f"⚠️ Tasks failed their last execution (manual review — NOT auto-re-registered): {', '.join(failed_tasks)}"
        )

    # 3. Heal resource locks if permission error is logged
    if any("PERMISSION" in str(err).upper() for err in initial_errors):
        kill_ghost_processes()
        recovery_actions.append("Killed ghost processes to resolve resource lock.")

    # 4. Perform Synchronous AI Self-Healing if a traceback is detected
    if original_traceback and any(word in original_traceback.upper() for word in ["TRACEBACK", "ERROR", "EXCEPTION"]):
        # A Python crash was found. Spawn the blocking AI Healer!
        ai_triggered, ai_status, ai_console_log = trigger_ai_self_healing(original_traceback)
        if ai_triggered:
            recovery_actions.append(f"AI Self-Healer successfully executed: {ai_status}")
        else:
            recovery_actions.append(f"AI Self-Healer triggered but failed: {ai_status}")

    # 5. Post-Healing Verification (Empirical Compilation Check)
    # We run the report script directly to see if the codebase now compiles and executes nominal!
    # Skipping this slow verification check during night-hours/weekends to prevent any chance of timeouts.
    if is_active_window:
        try:
            val_result = subprocess.run(
                [sys.executable, str(BASE_DIR / "ai_portfolio_game.py"), "--report"],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=120
            )
            compilation_passed = (val_result.returncode == 0)
            validation_output = val_result.stdout if compilation_passed else val_result.stderr
        except Exception as e:
            compilation_passed = False
            validation_output = f"Validation execution failed: {e}"
    else:
        compilation_passed = "SKIPPED"
        validation_output = "Compilation check skipped (outside active market prep/trading window)."

    # 6. Re-Audit Logs after the fix
    remaining_errors = check_logs(log_found=False)
    today_str = now_la.strftime("%Y-%m-%d")
    new_errors, log_error_sigs = ([], set()) if ai_triggered else _new_log_errors(remaining_errors, today_str)
    
    # Check if there are any active issues left
    issues = []
    if remaining_errors and not ai_triggered: # If we self-healed, the old log errors are still there, so we ignore them for the "issues" list
        issues.append("REMAINING LOG ERRORS:\n" + "\n".join(remaining_errors))
    if data_issue: 
        issues.append(data_issue)

    # 7. Construct the Consolidated HTML Recovery Report (The Final Step!)
    # We send an email if a healing action occurred, an AI healer triggered, or there are active code errors in the logs.
    if ai_triggered or recovery_actions or new_errors:
        _log.console("Healer cycle complete. Constructing consolidated recovery report...")
        
        # Color badges & status texts based on compilation result
        status_color, status_text = _report_status(compilation_passed, ai_triggered, recovery_actions)
        if compilation_passed == "SKIPPED":
            comp_color = "#7f8c8d"
            comp_text = "SKIPPED (Outside Active Prep/Trading Window)"
        else:
            comp_color = "#27ae60" if compilation_passed else "#c0392b"
            comp_text = "SUCCESS / PASSED" if compilation_passed else "FAILED / COMPILE ERROR"
        
        # Clean console log for email (last 2000 chars to avoid size limits)
        trimmed_console_log = ai_console_log[-2000:] if ai_console_log else "No AI logs available."
        
        html_report = f"""
        <html>
        <body style="font-family: sans-serif; color: #333; max-width: 800px; margin: 0 auto; padding: 20px; line-height: 1.5;">
            <h2 style="color: #2c3e50; border-bottom: 3px solid #3498db; padding-bottom: 10px; margin-bottom: 25px;">🛡️ Project AETHER: Autonomous Health & Recovery Report</h2>
            
            <!-- Overall Status Badge -->
            <div style="background: {status_color}; color: white; padding: 10px 15px; border-radius: 4px; font-weight: bold; margin-bottom: 30px; font-size: 16px; text-align: center;">
                SYSTEM STATUS: {status_text}
            </div>

            <!-- SECTION 1: DETECTED ISSUE -->
            {f'''
            <div style="background: #fdf2f2; border-left: 5px solid #ec5b5b; padding: 15px; margin-bottom: 25px; border-radius: 4px;">
                <h3 style="margin-top: 0; color: #c0392b; font-size: 15px;">🚨 1. DETECTED ISSUE (Crash Traceback):</h3>
                <pre style="background: #1e1e1e; color: #d4d4d4; padding: 12px; border-radius: 4px; font-size: 12px; overflow-x: auto; font-family: monospace;">{original_traceback}</pre>
            </div>
            ''' if original_traceback else ''}

            <!-- SECTION 1b: WHAT THIS CYCLE FOUND / DID (the reasons this email was sent) -->
            {f'''
            <div style="background: #fff4e6; border-left: 5px solid #e67700; padding: 15px; margin-bottom: 25px; border-radius: 4px;">
                <h3 style="margin-top: 0; color: #d9480f; font-size: 15px;">📋 FINDINGS AND ACTIONS THIS CYCLE:</h3>
                <ul style="font-size: 13px; padding-left: 20px; color: #333;">{"".join(f"<li>{html.escape(a)}</li>" for a in recovery_actions)}</ul>
            </div>
            ''' if recovery_actions else ''}

            <!-- SECTION 1c: NEW LOG ERRORS (first time seen today) -->
            {f'''
            <div style="background: #fff4e6; border-left: 5px solid #e67700; padding: 15px; margin-bottom: 25px; border-radius: 4px;">
                <h3 style="margin-top: 0; color: #d9480f; font-size: 15px;">📋 NEW LOG ERRORS IN THE LAST HOUR ({len(new_errors)}):</h3>
                <ul style="font-size: 12px; padding-left: 20px; color: #333; font-family: monospace;">{"".join(f"<li>{html.escape(e[:300])}</li>" for e in new_errors[:20])}</ul>
            </div>
            ''' if new_errors else ''}

            <!-- SECTION 2: AI DEBUGGING & HEALING ACTIONS -->
            {f'''
            <div style="background: #eef9ff; border-left: 5px solid #3498db; padding: 15px; margin-bottom: 25px; border-radius: 4px;">
                <h3 style="margin-top: 0; color: #2980b9; font-size: 15px;">🧠 2. AI DEBUGGING & HEALING PROCESS:</h3>
                <p style="font-size: 13px; font-weight: bold; color: #555;">Tool Invoked: <span style="font-family: monospace; background: #e0f2f1; padding: 2px 4px;">{HEALER_CMD_TEMPLATE}</span></p>
                <p style="font-size: 13px; font-weight: bold; color: #555;">Healing Status: <span style="color: {status_color};">{ai_status}</span></p>
                <h4 style="margin-bottom: 5px; font-size: 13px; color: #333;">AI Console Output logs:</h4>
                <pre style="background: #2c3e50; color: #ecf0f1; padding: 12px; border-radius: 4px; font-size: 11px; overflow-x: auto; max-height: 250px; font-family: monospace;">{trimmed_console_log}</pre>
            </div>
            ''' if ai_triggered else ''}

            <!-- SECTION 3: COMPILATION & RESULTS VALIDATION -->
            <div style="background: #f9f9f9; border-left: 5px solid #95a5a6; padding: 15px; margin-bottom: 25px; border-radius: 4px;">
                <h3 style="margin-top: 0; color: #34495e; font-size: 15px;">✅ 3. POST-HEALING VALIDATION (Execution Check):</h3>
                <p style="font-size: 13px; font-weight: bold;">Validation Script: <span style="font-family: monospace; background: #ddd; padding: 2px 4px;">python ai_portfolio_game.py --report</span></p>
                <p style="font-size: 13px; font-weight: bold;">Compilation Result: <span style="color: {comp_color}; font-size: 14px;">{comp_text}</span></p>
                <h4 style="margin-bottom: 5px; font-size: 13px; color: #333;">Validation Console Output:</h4>
                <pre style="background: #f1f2f6; color: #2c3e50; padding: 12px; border-radius: 4px; border: 1px solid #ddd; font-size: 12px; overflow-x: auto; font-family: monospace;">{html.escape(validation_output) or "(no console output)"}</pre>
            </div>

            <!-- SECTION 4: NEXT STEPS -->
            <div style="background: #fff9db; border-left: 5px solid #f59f00; padding: 15px; margin-bottom: 30px; border-radius: 4px;">
                <h3 style="margin-top: 0; color: #f08c00; font-size: 15px;">🏁 4. RESULTS & NEXT STEPS:</h3>
                <ul style="font-size: 13px; padding-left: 20px; color: #555; line-height: 1.6;">
                    {_recovery_next_steps_html(compilation_passed, ai_triggered)}
                </ul>
            </div>

            <p style="border-top: 1px solid #eee; padding-top: 15px; font-size: 11px; color: #7f8c8d;">
                🛡️ <i>AETHER Watchdog Healer | Autonomic Recovery Systems | Project: AnalyzeFinData</i>
            </p>
        </body>
        </html>
        """
        
        notify.send_email("🛡️ Project AETHER: Autonomous Health & AI Recovery Report", html_report, is_html=True)
        _log.info("Consolidated Recovery Report emailed successfully!")
        if new_errors:
            _save_log_error_state(today_str, log_error_sigs)
    else:
        _log.info("✅ System Health Check: All systems nominal.")

if __name__ == "__main__":
    run_watchdog()
