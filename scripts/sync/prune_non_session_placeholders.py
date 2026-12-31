"""
Cleanup: delete placeholder bars dated on a non-session day (a weekend or an NYSE holiday)
from Data/Symbol_full/*_daily.json.

A placeholder (bar_provenance.is_provisional) on a day NYSE doesn't trade can never be replaced
by the RapidAPI repair, which only settles it once a fetch spans its date. powergauge used to
write one on every weekend run (fixed 2026-10) and on holidays (fixed 2026-12: the 12-25 run
wrote one into 538 files). The writer now skips non-sessions, so this only clears a backlog.

Weekday placeholders are NOT touched here: their close is real, and the next compact
RapidAPI fetch (rapidapi.py, nightly) replaces each with the settled bar. The report counts
them so you can see what is left for that pass.

Dry run by default. --apply first copies every file it will change into
Data/Backup/<timestamp>_non_session_placeholders/Symbol_full/, then rewrites it atomically.

Usage:
    python scripts/sync/prune_non_session_placeholders.py            # dry run
    python scripts/sync/prune_non_session_placeholders.py --apply
"""
import argparse
import datetime
import glob
import json
import os
import shutil
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)

from aether.market_calendar import is_session
from bar_provenance import is_provisional


def _out(line: str = "") -> None:
    """Report line — intentional CLI output, unprefixed."""
    sys.stdout.write(line + "\n")


def _non_session(day: str) -> bool:
    return not is_session(datetime.date.fromisoformat(day))


def non_session_placeholders(ts: dict) -> list[str]:
    return sorted(d for d, bar in ts.items() if is_provisional(bar) and _non_session(d))


def prune_file(path: str, backup_dir: str | None) -> tuple[int, int]:
    """(non-session placeholders removed-or-found, session placeholders left). Writes only when
    backup_dir is given, after copying the original there."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    ts = data.get("Time Series (Daily)") or {}
    drop = non_session_placeholders(ts)
    session_left = sum(1 for d, bar in ts.items() if is_provisional(bar) and not _non_session(d))
    if drop and backup_dir:
        shutil.copy2(path, os.path.join(backup_dir, os.path.basename(path)))
        for d in drop:
            del ts[d]
        if ts:
            data.setdefault("Meta Data", {})["3. Last Refreshed"] = max(ts)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    return len(drop), session_left


def run(data_dir: str, apply: bool) -> dict:
    files = sorted(glob.glob(os.path.join(data_dir, "Symbol_full", "*_daily.json")))
    backup_dir = None
    if apply:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_dir = os.path.join(data_dir, "Backup", f"{stamp}_non_session_placeholders", "Symbol_full")
        os.makedirs(backup_dir, exist_ok=True)
    removed = session = changed = 0
    errors = []
    for path in files:
        try:
            n, left = prune_file(path, backup_dir)
        except (OSError, json.JSONDecodeError) as e:
            errors.append(f"{os.path.basename(path)}: {type(e).__name__}: {e}")
            continue
        removed += n
        session += left
        changed += bool(n)
    verb = "removed" if apply else "would remove"
    _out(f"\n{len(files)} files: {verb} {removed} non-session placeholder bars from {changed} files")
    _out(f"session placeholders left for the nightly RapidAPI compact fetch: {session}")
    if backup_dir:
        _out(f"originals backed up to {backup_dir}")
    for e in errors:
        _out(f"  ERROR {e}")
    return {"files": len(files), "removed": removed, "changed_files": changed,
            "session_left": session, "backup_dir": backup_dir, "errors": errors}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Delete OHLCV placeholder bars dated on non-session days")
    ap.add_argument("--data-dir", default=os.path.join(BASE_DIR, "Data"))
    ap.add_argument("--apply", action="store_true", help="write changes (after backing up)")
    a = ap.parse_args()
    run(a.data_dir, a.apply)
