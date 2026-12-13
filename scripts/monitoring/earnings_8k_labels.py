"""Scheduled entry point for the earnings press-release labels (research service, ``LabelReleases``,
wired by ``aether.bootstrap.research_earnings``): re-reads new SEC filings, then labels up to --max
reports with the configured AI tier. Task AETHER_Earnings8K.

    python scripts/monitoring/earnings_8k_labels.py [--max 50] [--refresh-history]

Exits 1 when an SEC block or AI outage stopped the run before any label was written.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether import bootstrap  # noqa: E402
from aether.services.research.api import DEFAULT_MAX, exit_code  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="AI labels for earnings press releases (R&D #98 Part B).")
    ap.add_argument("--max", type=int, default=DEFAULT_MAX)
    ap.add_argument("--refresh-history", action="store_true", help="re-read new filings from SEC first")
    a = ap.parse_args(argv)
    out = bootstrap.research_earnings().run(a.max, refresh_history=a.refresh_history)
    sys.stdout.write(json.dumps(out, indent=1) + "\n")
    return exit_code(out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
