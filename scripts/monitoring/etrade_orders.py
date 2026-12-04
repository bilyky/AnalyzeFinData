"""
etrade_orders.py — the broker's recent orders for every account (read-only).

Lists what was placed, filled, cancelled or expired, so a check can see whether a planned step or a
harvest sale actually happened instead of asking. A GET on E*TRADE's orders endpoint through the
shared token (ETradeClient, role "data"); it never places, changes or cancels an order. Accounts are
shown by their last 4 digits only.

Usage:
    python scripts/monitoring/etrade_orders.py                 # last 10 days, all accounts
    python scripts/monitoring/etrade_orders.py --days 3 --status EXPIRED
    python scripts/monitoring/etrade_orders.py --json
"""
import argparse
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from aether.etrade.client import ETradeClient  # noqa: E402

STATUSES = ("OPEN", "EXECUTED", "CANCELLED", "INDIVIDUAL_FILLS", "CANCEL_REQUESTED", "EXPIRED", "REJECTED")


def fetch_all(client, days: int, status: str | None = None, today: datetime.date | None = None) -> dict:
    """{last4: [order rows]} for every listed account over the last ``days`` calendar days."""
    today = today or datetime.date.today()
    frm = today - datetime.timedelta(days=days)
    return {last4: client.orders.list(key, from_date=frm, to_date=today, status=status)
            for last4, key in sorted(client.accounts.account_keys().items())}


def unfilled_note(row: dict) -> str:
    """A short reason line for a limit order that ended without a fill (expired / cancelled)."""
    if row.get("filled") or row.get("status") not in ("EXPIRED", "CANCELLED", "REJECTED"):
        return ""
    return f"{row['status'].lower()} unfilled" + (f" (limit {row['limit']:g})" if row.get("limit") else "")


def format_report(by_account: dict) -> str:
    lines = ["(times are New York, ET)"]
    for last4, rows in by_account.items():
        lines.append(f"...{last4}: {len(rows)} orders")
        for r in rows:
            fill = (f"filled {r['filled']:g} @ {r['avg_price']:g} at {r['executed']}"
                    if r.get("filled") and r.get("avg_price") is not None else unfilled_note(r) or "not filled")
            limit = f" limit {r['limit']:g}" if r.get("limit") else ""
            lines.append(f"   {r.get('placed') or '-':16s} {str(r.get('status')):10s} {str(r.get('action')):9s} "
                         f"{str(r.get('symbol')):6s} {r['ordered']:g} {r.get('price_type') or ''}{limit}: {fill}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The broker's recent orders for every account (read-only)")
    ap.add_argument("--days", type=int, default=10)
    ap.add_argument("--status", choices=STATUSES)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    data = fetch_all(ETradeClient("production", role="data"), a.days, a.status)
    sys.stdout.write((json.dumps(data, indent=1) if a.json else format_report(data)) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
