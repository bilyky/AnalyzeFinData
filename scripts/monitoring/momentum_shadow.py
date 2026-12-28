"""The momentum top 10 in shadow (R&D #145; research service ``MomentumShadow``, wired by
``aether.bootstrap.research_momentum``). The daily Oracle run records the list; this prints the record.

    python scripts/monitoring/momentum_shadow.py            # the scorecard: each month's list vs SPY, 20 sessions on
    python scripts/monitoring/momentum_shadow.py --record   # record the last complete month's list if it is missing

Nothing here trades or changes a score.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether import bootstrap  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Momentum top 10 in shadow (R&D #145).")
    ap.add_argument("--record", action="store_true", help="record the last complete month's list if missing")
    a = ap.parse_args(argv)
    svc = bootstrap.research_momentum()
    if a.record:
        lst, status = svc.record()
        out = {"status": status, **({"list": lst.to_dict()} if lst else {})}
    else:
        out = svc.scorecard()
    sys.stdout.write(json.dumps(out, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
