"""Which scanned emails go to the AI intel extraction. Pure: no I/O.

Review of the daily-report emails, 2026-10-22..12-21: the old check passed any email whose text
held a "$" or a keyword substring ("BUY", "PICK", ...), so shop promos and personal
notices made up 49 of the 75 emails in PROD's intel caches, and their "R&D topics"
were noise. It also read only the text/plain part, and the subject was never MIME-decoded.

Rule now: an email from a known finance newsletter passes; any other passes only when its text
holds at least ``MIN_FINANCE_TERMS`` different finance words (whole words; a "$" alone is not one),
so a new newsletter with real content still gets in.
"""
from __future__ import annotations

import re
from email.header import decode_header, make_header

from aether.services.research.domain.earnings import html_to_text

# Senders whose emails are finance content (matched case-insensitively inside the From header).
# config.json email_intel.allow_senders replaces this list when it is set.
DEFAULT_ALLOW_SENDERS = ("TradeSmith", "Dividend Dispatch", "Geopolitiks", "Fidelity Viewpoints",
                         "Chaikin PowerFeed")

FINANCE_TERMS = ("STOCK", "STOCKS", "SHARES", "SHAREHOLDERS", "TICKER", "EARNINGS", "DIVIDEND",
                 "DIVIDENDS", "PORTFOLIO", "NASDAQ", "NYSE", "S&P", "ETF", "ETFS", "INVESTORS",
                 "VALUATION", "YIELD", "SECTOR", "BOND", "BONDS")
MIN_FINANCE_TERMS = 2

# Subjects of our own alerts and of personal notices (kept from the old check).
SKIP_SUBJECT_PHRASES = ("aether", "health alert", "validation failed", "portfolio summary", "invoice",
                        "receipt", "milestone", "shopper", "transaction")

_TERM_RE = re.compile(r"(?<![A-Z0-9&])(" + "|".join(re.escape(t) for t in FINANCE_TERMS) + r")(?![A-Z0-9&])")
_CASHTAG_RE = re.compile(r"(?<![\w$])\$[A-Z]{1,5}(?![\w])")    # case-sensitive: "$AAPL", not "$4" or "$aapl"


def decode_subject(raw) -> str:
    """The subject as text: RFC 2047 words (=?UTF-8?B?...?=) decoded, folded lines joined."""
    s = str(raw or "")
    try:
        s = str(make_header(decode_header(s)))
    except Exception:  # noqa: BLE001 - a malformed header keeps its raw text
        pass
    return " ".join(s.split())


def message_text(msg) -> str:
    """The email's body text: the first text/plain part, else the first text/html part as text."""
    parts = msg.walk() if msg.is_multipart() else [msg]
    plain = html = None
    for part in parts:
        if part.get_filename():
            continue
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        payload = part.get_payload(decode=True) or b""
        text = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
        if ctype == "text/plain" and plain is None:
            plain = text
        elif ctype == "text/html" and html is None:
            html = text
    if plain and plain.strip():
        return plain
    return html_to_text(html) if html else ""


def finance_terms(text: str) -> set:
    """The different finance words in ``text`` (whole words, case-insensitive). A cashtag such as
    "$AAPL" counts as one word ("CASHTAG"); a price such as "$4" or "$300" does not."""
    found = set(_TERM_RE.findall((text or "").upper()))
    if _CASHTAG_RE.search(text or ""):
        found.add("CASHTAG")
    return found


def intel_verdict(sender: str, subject: str, body: str, allow_senders=None) -> tuple:
    """(passes, reason) for one email. ``allow_senders`` empty or None means the default list.
    An allowed sender passes first; the subject skip applies only to other mail."""
    allow = [a for a in (allow_senders or DEFAULT_ALLOW_SENDERS) if str(a).strip()]
    sender_l = (sender or "").lower()
    if any(str(a).lower() in sender_l for a in allow):    # before the subject skip: an allowed
        return True, "allowed sender"                       # newsletter's "Insider transaction alert" stays
    if any(p in (subject or "").lower() for p in SKIP_SUBJECT_PHRASES):
        return False, "skipped subject"
    found = finance_terms(f"{subject} {body}")
    if len(found) >= MIN_FINANCE_TERMS:
        return True, f"finance words: {', '.join(sorted(found))}"
    return False, "marketing or non-finance"
