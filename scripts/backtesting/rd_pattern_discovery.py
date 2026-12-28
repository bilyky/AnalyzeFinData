"""Weekly R&D pattern discovery without the Gemini CLI (scheduled as AETHER_PatternDiscovery).

The AETHER_RD_Scientist agent task ran this through the Gemini CLI and failed with HTTP 403 every
Saturday from at least 2026-09-19 to 2026-11-14, so no report was written after the 08-18 replay.

1. Computation (Python): ``pattern_discovery.py --date <today - 25 days> --top 10`` writes
   ``Data/pattern_discovery_<date>.json`` (the 25-day lag lets the 10-day window settle, as the
   pattern-discover skill says). A 25-day-old date can't have 60-day returns, so its L60 half was
   always empty (PROD review 11-18, item 6; owner 2026-12-22: "#1"). A second run at
   ``today - 95 days`` (60 sessions is about 86 calendar days, plus margin) gives the L60 half; it
   skips the failure-DNA analyzer (``--no-retro``, the first run already ran it) and gets only the
   time left in TASK_BUDGET_S, so the task stays inside its 20-minute limit. If it fails or runs out
   of time, the email says so and the S10 half still goes out.
2. Analysis (our AI layer, config ``ai``): the skill's own analysis steps (Step 3 to the end of
   ``.claude/commands/pattern-discover.md``) plus the report go to ``aether.ai_step``. The answer
   is saved as ``Data/pattern_discovery_<date>_ai.md`` and emailed.
3. If the AI step can't run, it is skipped: the email says why and carries the computed counts,
   and the report stays on disk. The task exits 1 only when the computation failed or the email
   could not be sent.

    python scripts/backtesting/rd_pattern_discovery.py              # S10: today - 25 days, L60: today - 95
    python scripts/backtesting/rd_pattern_discovery.py --date 2026-10-22 [--l60-date 2026-08-13]
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether import ai_step, ledgers, notify
from aether_logger import get_logger as _get_logger

_log = _get_logger("rd_pattern_discovery")

BASE_DIR = Path(__file__).resolve().parent.parent.parent
OUT_DIR = BASE_DIR / "Data"                       # where pattern_discovery.py writes its report
SKILL = BASE_DIR / ".claude" / "commands" / "pattern-discover.md"
SCRIPT = BASE_DIR / "scripts" / "backtesting" / "pattern_discovery.py"
REPLAY_LAG_DAYS = 25
L60_REPLAY_LAG_DAYS = 95
COMPUTE_TIMEOUT_S = 900
TASK_BUDGET_S = 17 * 60                           # the task's limit is 20 min: leave room for the AI step and email
MIN_L60_TIME_S = 120
L60_KEYS = ("l60_analysis", "candidates_l60", "fp_guards_l60")
MAX_REPORT_CHARS = 40000                          # keep the prompt inside the providers' context


def replay_date(today: datetime.date) -> str:
    return (today - datetime.timedelta(days=REPLAY_LAG_DAYS)).isoformat()


def l60_replay_date(s10_day: str) -> str:
    """The L60 replay: as far behind the S10 date as the two lags differ (today - 95 by default)."""
    d = datetime.date.fromisoformat(s10_day)
    return (d - datetime.timedelta(days=L60_REPLAY_LAG_DAYS - REPLAY_LAG_DAYS)).isoformat()


def merge_l60(report: dict, l60_report: dict | None, l60_day: str, why: str = "") -> dict:
    """The S10 run's report with its L60 half taken from the L60 run (or marked unavailable)."""
    out = dict(report)
    out["l60_replay_date"] = l60_day
    if l60_report is None:
        out["l60_analysis"] = {"unavailable": why or "the L60 replay did not run"}
        out["candidates_l60"], out["fp_guards_l60"] = [], []
    else:
        for k in L60_KEYS:
            out[k] = l60_report.get(k)
    return out


def analysis_instructions() -> str:
    """The skill's analysis steps (Step 3 to the end): one source for what the analysis should do."""
    text = SKILL.read_text(encoding="utf-8")
    start = text.find("## Step 3")
    # 11-19: the analysis suggested `--validate --pattern "industry_strength=Strong"`; there is no
    # --pattern option, so the command failed.
    return (text[start:] if start >= 0 else text) + (
        "\n\nUse only the commands and options written in these steps. Never invent a command-line "
        "option; if a step has no command for what you want to suggest, say so in words.")


def _counts(report: dict) -> str:
    def part(key):
        a = report.get(key) or {}
        if a.get("unavailable"):
            return f"not available ({a['unavailable']})"
        return (f"{len(a.get('missed') or [])} missed, {len(a.get('false_positives') or [])} false positives, "
                f"universe avg {a.get('universe_avg')}")
    s10_day, l60_day = report.get("replay_date", "?"), report.get("l60_replay_date")
    l60 = f"L60 (replay {l60_day}): " if l60_day else "L60: "
    return f"S10 (replay {s10_day}): {part('s10_analysis')}\n{l60}{part('l60_analysis')}"


def _send(subject: str, body: str) -> bool:
    """Send the job's email; a failure is logged (no traceback) and returned, never raised, so the
    files already written stay and the task exits 1 instead of crashing."""
    try:
        notify.send_email(subject, body)
        return True
    except Exception as e:
        _log.error(f"Could not send '{subject}': {e}")
        return False


def ai_payload(report: dict) -> str:
    """The report as compact JSON for the AI step. An analysis's ``winners`` list is dropped when
    every winner is already in ``missed`` or ``bought`` (each winner is one or the other unless it
    was not in the universe), so the same rows aren't sent twice. PROD 11-17: Groq refused the
    full prompt (413 Payload Too Large)."""
    out = dict(report)
    for key in ("s10_analysis", "l60_analysis"):
        a = out.get(key)
        if not isinstance(a, dict) or not a.get("winners"):
            continue
        seen = {json.dumps(r, sort_keys=True, default=str) for r in (a.get("missed") or []) + (a.get("bought") or [])}
        if all(json.dumps(r, sort_keys=True, default=str) in seen for r in a["winners"]):
            out[key] = {k: v for k, v in a.items() if k != "winners"}
    return json.dumps(out, default=str, separators=(",", ":"))[:MAX_REPORT_CHARS]


def rules_summary(since: float = 0.0) -> str:
    """The failure-DNA "proposed vs live" lines from the report the analyzer just wrote (pattern
    discovery runs it report-only in Phase 7), or "" when the report has none or was written
    before ``since`` (Phase 7 failed, so the file is an older run's)."""
    try:
        if ledgers.RETRO_REPORT_FILE.stat().st_mtime < since - 2:   # 2 s: file-clock granularity
            return ""
        text = ledgers.RETRO_REPORT_FILE.read_text(encoding="utf-8")
    except OSError:
        return ""
    head = "RULES (proposed vs live):"
    i = text.find(head)
    return text[i:].split("\n\n", 1)[0].strip() if i >= 0 else ""


def _compute(day: str, top: int, timeout: float, extra=()) -> tuple:
    """Run pattern_discovery.py for one date: (report dict or None, detail)."""
    cmd = [sys.executable, str(SCRIPT), "--date", day, "--top", str(top), "--no-email", *extra]
    _log.info(f"Pattern discovery for {day}: {' '.join(cmd[1:])}")
    try:
        res = subprocess.run(cmd, cwd=str(BASE_DIR), capture_output=True, text=True, errors="replace",
                             timeout=timeout, stdin=subprocess.DEVNULL)
        failed = res.returncode != 0
        detail = (res.stderr or res.stdout or "")[-2000:]
    except subprocess.TimeoutExpired:
        failed, detail = True, f"timed out after {int(timeout)}s"
    path = OUT_DIR / f"pattern_discovery_{day}.json"
    if failed or not path.exists():
        return None, detail or f"{path.name} was not written"
    return json.loads(path.read_text(encoding="utf-8")), ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", help="S10 replay date YYYY-MM-DD (default: today - 25 days)")
    ap.add_argument("--l60-date", help="L60 replay date YYYY-MM-DD (default: the S10 date - 70 days)")
    ap.add_argument("--top", type=int, default=10)
    args = ap.parse_args()
    day = args.date or replay_date(datetime.date.today())
    l60_day = args.l60_date or l60_replay_date(day)

    started = time.time()
    report, detail = _compute(day, args.top, COMPUTE_TIMEOUT_S)
    report_path = OUT_DIR / f"pattern_discovery_{day}.json"
    if report is None:
        _log.error(f"Pattern discovery computation failed for {day}: {detail[-300:]}")
        _send(f"AETHER R&D: pattern discovery {day} failed",
              f"pattern_discovery.py did not produce {report_path.name}.\n\n{detail}")
        return 1

    left = TASK_BUDGET_S - (time.time() - started)
    if left < MIN_L60_TIME_S:
        l60_report, why = None, f"no time left in the task's budget ({int(left)}s)"
    else:
        l60_report, why = _compute(l60_day, args.top, min(COMPUTE_TIMEOUT_S, left), extra=("--no-retro",))
        why = why[-300:].strip().splitlines()[-1] if why else ""
    if l60_report is None:
        _log.warning(f"L60 replay {l60_day} unavailable: {why}")
    report = merge_l60(report, l60_report, l60_day, why)
    rules = rules_summary(started)
    rules = f"\n\nFailure-DNA {rules}" if rules else ""
    payload = ai_payload(report)
    result = ai_step.run(f"pattern discovery {day}", analysis_instructions(),
                         f"DATE = {day} (the s10_* keys)\nL60 DATE = {l60_day} (the l60_* keys come from that replay, "
                         f"Data/pattern_discovery_{l60_day}.json)\nReport JSON:\n{payload}",
                         tier="strong", max_tokens=3000, notify_on_skip=False)
    if result.text:
        ai_path = OUT_DIR / f"pattern_discovery_{day}_ai.md"
        ai_path.write_text(result.text + "\n", encoding="utf-8")
        sent = _send(f"AETHER R&D: pattern discovery {day}",
                     f"{_counts(report)}{rules}\n\nAI analysis ({result.provider}), also saved as {ai_path.name}:\n\n{result.text}")
    else:
        sent = _send(f"AETHER R&D: pattern discovery {day} (AI analysis skipped)",
                     f"The computation finished; the AI analysis was skipped.\n\nReason: {result.skipped}\n\n"
                     f"{_counts(report)}{rules}\n\n{_report_files(report_path, l60_day, l60_report)} Run the "
                     "pattern-discover skill by hand on it, or fix the 'ai' providers in config.json.")
    return 0 if sent else 1


def _report_files(report_path, l60_day, l60_report) -> str:
    """Where the report lives. The S10 file on disk keeps an empty L60 half; the real one is in the
    L60 replay's own file (review of #368)."""
    if l60_report is None:
        return f"The report is in Data/{report_path.name} (no L60 replay this run)."
    return (f"The S10 half is in Data/{report_path.name}; the L60 half is in "
            f"Data/pattern_discovery_{l60_day}.json.")


if __name__ == "__main__":
    raise SystemExit(main())
