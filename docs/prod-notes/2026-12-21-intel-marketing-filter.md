# Intel email scan: marketing filter, decoded subjects, HTML-only emails

From the review of the daily-report emails (10-22..12-21). In PROD's intel caches, 49 of the 75 scanned
emails were shop or personal mail (IKEA, AliExpress, Lowe's, Best Buy, Hims, Zillow, bank notices). They
passed because the old check took any email whose text held a "$" or a keyword substring ("BUY", "PICK").
Their "R&D topics" filled the report.

## What changes

- New rule (`aether/services/research/domain/intel_filter.py`, through the research service's `api.py`):
  - an email from a known finance sender passes;
  - any other email passes only with 2+ different finance words (whole words; a cashtag like `$AAPL`
    counts, a price like `$4` doesn't).
- Default senders: TradeSmith, Dividend Dispatch, Geopolitiks, Fidelity Viewpoints, Chaikin PowerFeed.
  `config.json` → `email_intel.allow_senders` replaces the list when set.
- Subjects are MIME-decoded (no more `=?UTF-8?B?...` in the report).
- An HTML-only email is read as text (it used to have an empty body).
- `last_scan["skipped"]` counts the skipped emails. A run with only skipped emails says so in the
  "no ideas" reason.

Replay on the 75 cached emails (sender and subject only): kept 26 (all from finance senders), skipped
49 (all marketing or personal). Topics kept 40, dropped 22.

## PROD steps

1. Pull main. No task change.
2. Optional: add `email_intel.allow_senders` to `config.json` to add or remove senders. Without it the
   default list applies.

## Check after the next 05:30 run

- The report's External Intelligence block lists only newsletters.
- No raw `=?UTF-8?` text in the report.
- If a wanted newsletter disappears, add its sender name to `allow_senders`.

No feature-doc change (there is no feature entry for the email intel scan).
