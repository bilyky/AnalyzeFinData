"""Morning pull from PROD: fresh bars, tokens and reference files, for a day off the home network.

Run it on the dev machine while PROD is reachable over SSH (the `prod6` alias goes through the
jump laptop on the home network; `--host` takes any other alias). After it, dev can work on a
public network for the rest of the day:

  * Data/Symbol_full     every PROD bar file that is newer than dev's (or missing) is copied in.
                         Each replaced dev file is backed up first under Data/Backup/<ts>_prod_pull/.
  * Tokens are NOT copied. Dev ignores an E*TRADE token file saved on another machine (the
                         foreign-host guard in aether/etrade/store.py), on purpose: a PROD token used
                         from dev can end PROD's session. The pull only REPORTS PROD's token state
                         (E*TRADE issue date, Chaikin expiry), read on PROD; no secret leaves it.
  * Data/prod_copy/<date>/    reference copies that dev must not overwrite with: the markers log,
                         the OceanView pack, the game state, the decision log and PROD's plan file.
  * Data/prod_pull_status.json   what was pulled and when, with no secret values.

Read-only on PROD: files are streamed out with `tar -c ... -f -` over SSH, nothing is written there.

    python scripts/sync/prod_morning_pull.py              # bars + reference copies + token report
    python scripts/sync/prod_morning_pull.py --dry-run    # show what would change, write nothing
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether import paths  # noqa: E402
from aether.bootstrap import default_portfolio_files  # noqa: E402
from aether.core import DEFAULT_PORTFOLIO  # noqa: E402

DEFAULT_HOST = os.environ.get("PROD_SSH_ALIAS", "prod6")
DEFAULT_REPO = os.environ.get("PROD_REPO_DIR", r"C:\Develop\StockTrading\AnalyzeFinData")
ET = ZoneInfo("America/New_York")


def _game_state_name() -> str:
    """The game's state file name, asked from its one owner (bootstrap), never spelled out here."""
    return default_portfolio_files()[DEFAULT_PORTFOLIO].path.name


# PROD path under Data/ -> name in the day's drop folder. Copied as files; nothing here reads them.
REFERENCE_FILES = {
    "marker_shadow.jsonl": "marker_shadow.jsonl",
    "oceanview_context.json": "oceanview_context.json",
    "oceanview_context_status.json": "oceanview_context_status.json",
    _game_state_name(): _game_state_name(),
    "decision_log.jsonl": "decision_log.jsonl",
    "position_watch/invest_plan.json": "invest_plan_prod.json",
}
TAR_BATCH = 150          # files per tar call: keeps the remote command line well under Windows' limit
MTIME_SLACK_S = 60       # a PROD file counts as newer only when it is newer by more than this


def _say(*parts) -> None:
    sys.stdout.write(" ".join(str(p) for p in parts) + "\n")


# ---------------------------------------------------------------- pure helpers (tested)

def plan_bar_updates(remote: dict, local: dict) -> list:
    """Bar files to copy: missing on dev, or newer on PROD by more than MTIME_SLACK_S.

    remote/local map a file name to its mtime (epoch seconds). Sorted for stable batches.
    """
    return sorted(n for n, m in remote.items() if n not in local or m > local[n] + MTIME_SLACK_S)


def safe_members(tar: tarfile.TarFile, allowed: set) -> list:
    """Regular-file members whose normalized name is exactly one we asked for (no links, no ..)."""
    out = []
    for m in tar.getmembers():
        name = m.name.replace("\\", "/").lstrip("./")
        if m.isfile() and name in allowed and ".." not in name.split("/") and not os.path.isabs(name):
            out.append(m)
    return out


def auth_report(auth: dict, now_utc: datetime) -> dict:
    """PROD's token state as plain facts (no secrets): E*TRADE issued today? Chaikin days left?"""
    today_et = now_utc.astimezone(ET).strftime("%Y-%m-%d")
    issued = auth.get("etrade_issued_date_et")
    out = {"etrade_issued_date_et": issued, "etrade_today": issued == today_et, "chaikin_exp_utc": None,
           "chaikin_days_left": None, "lines": []}
    if issued is None:
        out["lines"].append("PROD E*TRADE token: none found")
    else:
        out["lines"].append(f"PROD E*TRADE token: issued {issued}" + ("" if issued == today_et else
                                                                      f" - NOT today ({today_et})"))
    exp = auth.get("chaikin_exp")
    if exp:
        e = datetime.fromtimestamp(int(exp), ZoneInfo("UTC"))
        days = (e - now_utc).total_seconds() / 86400
        out.update(chaikin_exp_utc=e.isoformat(), chaikin_days_left=round(days, 2))
        out["lines"].append(f"PROD Chaikin session: expires {e:%Y-%m-%d %H:%M} UTC ({days:.1f} days)"
                            + (" - RENEW SOON" if days < 3 else ""))
    else:
        out["lines"].append("PROD Chaikin session: expiry unknown")
    return out


def backup_then_replace(src: Path, dst: Path, backup_root: Path, rel: str) -> None:
    """Copy src over dst; when dst exists, copy it to backup_root/rel first. Keeps src's mtime."""
    if dst.exists():
        b = backup_root / rel
        b.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dst, b)
        if b.stat().st_size != dst.stat().st_size:
            raise OSError(f"backup of {dst} is incomplete")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".pulltmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


# ---------------------------------------------------------------- SSH side

class Remote:
    def __init__(self, host: str, repo: str, runner=subprocess.run):
        self.host, self.repo, self.run = host, repo.rstrip("\\/"), runner

    def _ssh(self, cmd: str, *, binary=False, timeout=600):
        r = self.run(["ssh", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", self.host, cmd],
                     capture_output=True, timeout=timeout)
        if r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            raise RuntimeError(f"ssh {self.host} failed ({r.returncode}): {err[-1] if err else ''}")
        return r.stdout if binary else r.stdout.decode("utf-8", "replace")

    def powershell(self, script: str, timeout=300) -> str:
        enc = base64.b64encode(("$ProgressPreference='SilentlyContinue'\n" + script).encode("utf-16-le")).decode()
        return self._ssh(f"powershell -NoProfile -NonInteractive -EncodedCommand {enc}", timeout=timeout)

    def manifest(self) -> dict:
        """{'bars': {name: mtime}, 'files': {relpath: mtime|None}, 'auth': {...}} from PROD's Data/.

        'auth' holds only the E*TRADE token's issue date/env and the Chaikin JWT's `exp`, computed on
        PROD: no token or secret is sent back."""
        rels = list(REFERENCE_FILES)
        ps = (
            f"Set-Location '{self.repo}\\Data'\n"
            "$e=[DateTime]'1970-01-01'\n"
            "$b=@{}; Get-ChildItem Symbol_full -File | ForEach-Object { "
            "$b[$_.Name]=[int64](($_.LastWriteTimeUtc-$e).TotalSeconds) }\n"
            "$f=@{}; foreach ($r in @(" + ",".join(f"'{r}'" for r in rels) + ")) { "
            "if (Test-Path $r) { $f[$r]=[int64](((Get-Item $r).LastWriteTimeUtc-$e).TotalSeconds) } else { $f[$r]=$null } }\n"
            "$a=@{}\n"
            "if (Test-Path etrade_tokens.json) { $t=Get-Content etrade_tokens.json -Raw | ConvertFrom-Json; "
            "$a['etrade_issued_date_et']=$t.issued_date_et; $a['etrade_env']=$t.env }\n"
            "if (Test-Path session.json) { try { $j=(Get-Content session.json -Raw | ConvertFrom-Json).jwttoken; "
            "$p=$j.Split('.')[1].Replace('-','+').Replace('_','/'); $p=$p+('='*((4-$p.Length%4)%4)); "
            "$a['chaikin_exp']=([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($p))|ConvertFrom-Json).exp "
            "} catch { $a['chaikin_exp']=$null } }\n"
            "@{bars=$b; files=$f; auth=$a} | ConvertTo-Json -Compress -Depth 3\n"
        )
        out = self.powershell(ps)
        start = out.find("{")
        return json.loads(out[start:])

    def fetch(self, rels: list, into: Path) -> list:
        """Stream rels (relative to PROD's Data/) out with tar and extract them under into/."""
        got = []
        for i in range(0, len(rels), TAR_BATCH):
            batch = rels[i:i + TAR_BATCH]
            data_dir = f"{self.repo}\\Data".replace("\\", "/")
            names = " ".join(f'"{r}"' for r in batch)
            raw = self._ssh(f'tar -czf - -C "{data_dir}" {names}', binary=True, timeout=1200)
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as t:
                members = safe_members(t, set(batch))
                t.extractall(into, members=members, filter="data")
                got += [m.name.replace("\\", "/").lstrip("./") for m in members]
        return got


# ---------------------------------------------------------------- the run

def local_bars(ohlcv: Path) -> dict:
    return {p.name: int(p.stat().st_mtime) for p in ohlcv.glob("*.json")} if ohlcv.exists() else {}


def valid_json(p: Path) -> bool:
    try:
        if p.suffix == ".jsonl":
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    json.loads(line)
        else:
            json.loads(p.read_text(encoding="utf-8"))
        return True
    except (OSError, ValueError):
        return False


def run(args, remote: Remote, data: Path, ohlcv: Path, now: datetime | None = None) -> dict:
    now = now or datetime.now(ZoneInfo("UTC"))
    today_et = now.astimezone(ET).strftime("%Y-%m-%d")
    stamp = now.astimezone().strftime("%Y%m%d_%H%M%S")
    backup_root = data / "Backup" / f"{stamp}_prod_pull"
    drop = data / "prod_copy" / now.astimezone().strftime("%Y-%m-%d")
    status = {"at": now.isoformat(timespec="seconds"), "host": remote.host, "dry_run": bool(args.dry_run),
              "bars": {}, "tokens": {}, "reference": []}

    man = remote.manifest()
    todo = [] if args.no_bars else plan_bar_updates(man.get("bars", {}), local_bars(ohlcv))
    status["bars"] = {"prod_files": len(man.get("bars", {})), "to_copy": len(todo)}
    _say(f"PROD {remote.host}: {len(man.get('bars', {}))} bar files, {len(todo)} newer than dev")

    status["tokens"] = auth_report(man.get("auth") or {}, now)
    for line in status["tokens"]["lines"]:
        _say(line)

    want = ["Symbol_full/" + n for n in todo]
    want += [r for r in REFERENCE_FILES if man.get("files", {}).get(r)]
    if args.dry_run:
        _say("dry run: nothing written; would fetch", len(want), "files")
        return status

    with tempfile.TemporaryDirectory(prefix="prod_pull_") as tmp:
        stage = Path(tmp)
        got = set(remote.fetch(want, stage))

        copied = bad = 0
        for n in todo:
            src = stage / "Symbol_full" / n
            if ("Symbol_full/" + n) not in got or not valid_json(src):
                bad += 1
                continue
            backup_then_replace(src, ohlcv / n, backup_root, f"Symbol_full/{n}")
            copied += 1
        status["bars"].update({"copied": copied, "skipped_bad": bad})
        _say(f"bars: copied {copied}, skipped {bad} (missing or not valid JSON)")

        drop.mkdir(parents=True, exist_ok=True)
        for rel, name in REFERENCE_FILES.items():
            if rel in got:
                shutil.copy2(stage / rel, drop / name)
                status["reference"].append(name)
        _say(f"reference copies -> {drop} ({len(status['reference'])} files)")

    (data / "prod_pull_status.json").write_text(json.dumps(status, indent=1), encoding="utf-8")
    return status


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Morning pull from PROD for a day off the home network.")
    ap.add_argument("--host", default=DEFAULT_HOST, help="SSH alias of PROD (default prod6 / $PROD_SSH_ALIAS)")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="PROD checkout path (default $PROD_REPO_DIR)")
    ap.add_argument("--dry-run", action="store_true", help="show what would change, write nothing")
    ap.add_argument("--no-bars", action="store_true", help="skip Data/Symbol_full")
    args = ap.parse_args(argv)
    t0 = time.time()
    try:
        run(args, Remote(args.host, args.repo), Path(paths.data_dir()), Path(paths.ohlcv_dir()))
    except (RuntimeError, subprocess.TimeoutExpired, OSError, ValueError) as e:
        sys.stderr.write(f"PROD pull failed: {e}\n")
        return 1
    _say(f"done in {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
