"""The momentum top 10 as a paper portfolio (R&D #145; research service ``MomentumPaper``, wired by
``aether.bootstrap.research_momentum_paper``). It starts with the AI game (2026-06-17, $10,000) so the two compare on
the same days.

    python scripts/monitoring/momentum_paper.py            # today's replay vs SPY and the game
    python scripts/monitoring/momentum_paper.py --record   # append the days not yet in Data/momentum_paper.jsonl
                                                           # (the last new row also stores the game's equity)

Nothing here trades, changes a score or writes the game's file (its equity is read through the portfolio queries).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether import bootstrap  # noqa: E402
from aether.core.ids import DEFAULT_PORTFOLIO  # noqa: E402


def game_equity():
    """The AI game's equity through the read-only portfolio queries, or None when it can't be read."""
    try:
        view = bootstrap.bootstrap().portfolio_queries.view(DEFAULT_PORTFOLIO)
        return float(view.equity) if view is not None and view.equity is not None else None
    except Exception as e:  # noqa: BLE001 - the comparison is optional; say why it is missing
        sys.stderr.write(f"game equity unavailable: {e}\n")
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Momentum top 10 as a paper portfolio (R&D #145).")
    ap.add_argument("--record", action="store_true", help="append the replayed days not yet logged")
    a = ap.parse_args(argv)
    svc = bootstrap.research_momentum_paper()
    if a.record:
        rows, s = svc.record(game_equity=game_equity())
        out = {"new_rows": len(rows), "last_day": rows[-1]["day"] if rows else None, "summary": s}
    else:
        out = svc.report(game_equity())
    sys.stdout.write(json.dumps(out, indent=1, default=str) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
