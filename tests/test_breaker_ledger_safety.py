"""The circuit breaker's trigger record goes through the ledger service, which never writes over an
unreadable ledger (R&D #78 S7).

Before: ``log_circuit_breaker_trigger_dna`` read an unreadable ``trade_history_dna.json`` as an
empty list, appended its trigger and wrote the whole file, so one broken file lost every
closed-trade record.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aether import bootstrap, ledgers
from aether import circuit_breaker as cb

_STATE = {"positions": {"AAA": {"cost": 10.0, "stop_loss": 9.0}}, "equity": 1000.0, "balance": 500.0}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dna = Path(self._tmp.name) / "trade_history_dna.json"
        for p in (mock.patch.object(ledgers, "TRADE_DNA_FILE", self.dna),
                  mock.patch.object(cb, "load_vxx_prev_close", return_value=None),
                  mock.patch.object(cb, "_log")):
            p.start()
            self.addCleanup(p.stop)

    def _log(self):
        return cb._log

    def trigger(self):
        cb.log_circuit_breaker_trigger_dna("SPY -3%", _STATE, prices={}, _spy_series=[],
                                           ledger=bootstrap.ledger_service(log=cb._log))


class TestUnreadableLedger(_Base):
    def test_an_unreadable_ledger_is_never_written_over(self):
        self.dna.write_text("{broken: closed trades live here", encoding="utf-8")
        self.trigger()
        self.assertEqual(self.dna.read_text(encoding="utf-8"), "{broken: closed trades live here")
        self.assertIn("trigger not recorded", self._log().error.call_args[0][0])


class TestNormalPaths(_Base):
    def test_appends_after_existing_records(self):
        self.dna.write_text(json.dumps([{"symbol": "OLD", "pnl_pct": 1.0}]), encoding="utf-8")
        self.trigger()
        records = json.loads(self.dna.read_text(encoding="utf-8"))
        self.assertEqual([r.get("symbol", r.get("type")) for r in records], ["OLD", "CIRCUIT_BREAKER_TRIGGER"])
        self.assertEqual(records[1]["open_positions"], [{"symbol": "AAA", "cost": 10.0, "stop_loss": 9.0,
                                                         "is_scarcity": False}])
        self.assertIn("Logged systemic trigger DNA", self._log().warning.call_args[0][0])

    def test_one_trigger_per_day(self):
        self.trigger()
        self.trigger()
        records = json.loads(self.dna.read_text(encoding="utf-8"))
        self.assertEqual(len(records), 1)

    def test_a_missing_ledger_and_folder_are_created(self):
        self.dna = Path(self._tmp.name) / "new" / "trade_history_dna.json"
        with mock.patch.object(ledgers, "TRADE_DNA_FILE", self.dna):
            self.trigger()
        self.assertEqual(json.loads(self.dna.read_text(encoding="utf-8"))[0]["type"], "CIRCUIT_BREAKER_TRIGGER")


class TestLedgerInjection(unittest.TestCase):
    """Review of #351: the breaker takes the ledger service from its caller and doesn't import the
    composition root at module level."""

    def test_an_injected_ledger_is_used(self):
        fake = mock.Mock()
        fake.breaker_trigger_logged_on.return_value = False
        with mock.patch.object(cb, "load_vxx_prev_close", return_value=None), mock.patch.object(cb, "_log"):
            cb.log_circuit_breaker_trigger_dna("SPY -3%", _STATE, prices={}, _spy_series=[], ledger=fake)
        fake.record_breaker_trigger.assert_called_once()

    def test_without_a_ledger_nothing_is_recorded_and_it_says_so(self):
        with mock.patch.object(cb, "load_vxx_prev_close", return_value=None), mock.patch.object(cb, "_log") as log:
            cb.log_circuit_breaker_trigger_dna("SPY -3%", _STATE, prices={}, _spy_series=[])
        self.assertIn("no ledger service", log.error.call_args[0][0])

    def test_enforce_passes_the_ledger_through(self):
        fake = object()
        with mock.patch.object(cb, "check_systemic_risk", return_value=(True, "SPY -3%")), \
             mock.patch.object(cb, "load_spy_history", return_value=[]), \
             mock.patch.object(cb, "log_circuit_breaker_trigger_dna") as logged, \
             mock.patch.object(cb, "_save_record"), mock.patch.object(cb, "_log"):
            cb.enforce_circuit_breaker({"positions": {}}, prices={}, ledger=fake)
        self.assertIs(logged.call_args.kwargs["ledger"], fake)

    def test_importing_the_breaker_does_not_load_bootstrap(self):
        import subprocess
        import sys
        code = "import sys, aether.circuit_breaker; print('aether.bootstrap' in sys.modules)"
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                             cwd=str(Path(__file__).resolve().parents[1]))
        self.assertEqual(out.stdout.strip().splitlines()[-1], "False", out.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
