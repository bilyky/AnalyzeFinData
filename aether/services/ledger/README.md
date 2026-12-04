# ledger service

**Purpose:** the learning records the game keeps about itself (R&D #78 S7, `plans/aether-services.md`):
- the closed-trade DNA ledger (`Data/trade_history_dna.json`): this service writes the closed-trade
  records;
- the failure rules learned from it (`Data/failure_dna_rules.json`): read-only here.
  `retrospective_analyzer.py` writes them, or the proposed file on a `--report` run (#344 review).

File paths live in `aether/ledgers.py` (one home; the test harness redirects them there).

**Public API (`api.py`, `API_VERSION` 0.1.0):**
- `LedgerService.record_closed_trade(event)`: the subscriber for `portfolio.PositionClosed`. It
  appends the trade's record (symbol, buy and sell dates and prices, qty, P&L %, holding days, the
  buy DNA) and logs `Logged closed trade DNA for ...`. A position without buy DNA writes nothing.
  Errors propagate to the publisher.
- `LedgerService.failure_rules()`: the active rules; `[]` when the file is missing or empty.
  Unreadable JSON raises, and the game's buy check logs it as before.
- `closed_trade_record(...)`: the pure record builder.

**Layout:** `domain/trades.py` (pure); `ports.py` (`TradeLedger`, `FailureRulesSource`); `app.py`;
`adapters/json_files.py` (`JsonTradeLedger`, `JsonFailureRules`).

**Wiring:** `aether.bootstrap.ledger_service()` and `ledger_events()`. The latter is an event bus with
`PositionClosed -> record_closed_trade`. `ai_portfolio_game.log_closed_trade_dna` publishes the event;
it stays as the patch point the stages and tests use. `check_failure_rules` reads the rules through
the service, and the rule matching stays in the game until S8.

**Events:** subscribes to `PositionClosed`, defined in the portfolio domain. Until S8 the game
publishes it. From S8, the trading service's unit of work publishes the portfolio's own events.

**Next (the second S7 PR):**
- the circuit breaker's trigger records, which `aether/circuit_breaker.py` writes into the same
  ledger itself;
- the `bootstrap_dna` rebuild;
- the decision log (`aether/decision_eval.py`).
- the failure-rules writes, which move behind the service (a `save`) so it owns the file it reads.
  Today `retrospective_analyzer.py` writes it directly.

**Known risk:** if the ledger is unreadable, the breaker's writer starts from an empty list and
then writes, so one broken file would be replaced by a single trigger record. Not changed here; the
next PR fixes it with a red test.

**Follow-up:** the ledger writes are the old `open("w")`. Making them atomic, as F1 did for the game
state, is still to do.
