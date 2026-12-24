"""The pre-flight failure alert names the failed checks and their reasons.

PROD 2026-12-09 05:30: the alert said only "one or more gateways are offline". Which check failed
was only in PROD's aether.jsonl, which could not be reached that day.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from scripts.diagnostics import preflight_validator as pv
import autonomous_pipeline as ap


def _run(etrade=True, locks=(True, []), watchdog=(True, [])):
    with mock.patch.object(pv, "purge_browser_zombies"), \
         mock.patch.object(pv, "check_gmail_imap", return_value=True), \
         mock.patch.object(pv, "check_gmail_smtp", return_value=True), \
         mock.patch.object(pv, "check_chaikin_api", return_value=True), \
         mock.patch.object(pv, "check_etrade_api", return_value=etrade), \
         mock.patch.object(pv, "check_file_and_directory_integrity", return_value=(True, [])), \
         mock.patch.object(pv, "check_active_locks", return_value=locks), \
         mock.patch.object(pv, "check_watchdog_health", return_value=watchdog), \
         mock.patch.object(pv, "check_scheduled_tasks_integrity", return_value=(True, [])), \
         mock.patch.object(pv, "check_pipeline_smoke_test", return_value=("SKIPPED", [])), \
         mock.patch.object(pv, "check_ai_providers", return_value=(False, ["no strong tier"])), \
         mock.patch.object(pv.sys, "argv", ["preflight_validator.py"]):
        return pv.preflight_report()


class LastFailuresTest(unittest.TestCase):
    def test_failed_checks_with_reasons(self):
        ok, failures = _run(etrade=False, locks=(False, ["Pipeline Active Lock (pipeline_run.lock)"]))
        self.assertFalse(ok)
        self.assertEqual(failures, [
            "E*TRADE Brokerage OAuth",
            "Active Process & File Locks: Pipeline Active Lock (pipeline_run.lock)",
        ])

    def test_a_pass_has_no_failures_and_advisory_is_not_one(self):
        self.assertEqual(_run(), (True, []))

    def test_the_bool_entry_point_matches_the_report(self):
        with mock.patch.object(pv, "preflight_report", return_value=(False, ["Gmail IMAP"])):
            self.assertIs(pv.run_preflight_diagnostics(), False)

    def test_watchdog_reasons_are_joined(self):
        _ok, failures = _run(watchdog=(False, ["Log Freshness: stale", "Hung cycle: lock held 300 mins"]))
        self.assertEqual(failures,
                         ["AETHER Watchdog Health: Log Freshness: stale; Hung cycle: lock held 300 mins"])


class AlertEmailTest(unittest.TestCase):
    def test_subject_and_body_name_the_checks(self):
        subject, body = ap.preflight_failure_email(
            ["E*TRADE Brokerage OAuth", "Active Process & File Locks: Pipeline Active Lock (pipeline_run.lock)"])
        self.assertIn("E*TRADE Brokerage OAuth, Active Process & File Locks", subject)
        self.assertIn("Pipeline Active Lock (pipeline_run.lock)", body)
        self.assertIn("no buys", body)

    def test_unknown_failures_point_to_the_log(self):
        subject, body = ap.preflight_failure_email([])
        self.assertTrue(subject.endswith("Pre-Flight Failed!"), subject)
        self.assertIn("Pre-flight summary", body)


class PipelineSendsNamedAlertTest(unittest.TestCase):
    def test_main_mails_the_failed_checks(self):
        import tempfile
        from pathlib import Path
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)

        with mock.patch.object(ap, "PIPELINE_LOCK_FILE", Path(td.name) / "pipeline_run.lock"), \
             mock.patch.object(ap, "cleanup_orphaned_processes"), \
             mock.patch.object(ap, "atexit"), \
             mock.patch.object(ap, "DailyRunGuard"), \
             mock.patch.object(ap, "verify_data_freshness", return_value=(False, "stale")), \
             mock.patch.object(ap, "is_market_hours", return_value=False), \
             mock.patch.object(ap, "preflight_report", return_value=(False, ["Chaikin PowerGauge API"])), \
             mock.patch.object(ap.notify, "send_email") as send, \
             mock.patch.object(ap, "log"), \
             mock.patch.object(ap.preflight_status, "record") as rec, \
             mock.patch("sys.argv", ["autonomous_pipeline.py"]):
            with self.assertRaises(SystemExit):
                ap.main()
        self.assertIn("Chaikin PowerGauge API", send.call_args.args[0])
        self.assertEqual(rec.call_args.kwargs["failures"], ["Chaikin PowerGauge API"])


class StatusKeepsFailuresTest(unittest.TestCase):
    def test_record_and_read_back(self):
        import tempfile
        from pathlib import Path
        from aether import preflight_status as ps
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        with mock.patch.object(ps, "STATUS_FILE", Path(td.name) / "preflight_status.json"):
            ps.record(False, today="2026-12-09", failures=["E*TRADE Brokerage OAuth"])
            self.assertTrue(ps.failed_on("2026-12-09"))
            self.assertEqual(ps.failures_on("2026-12-09"), ["E*TRADE Brokerage OAuth"])
            self.assertEqual(ps.failures_on("2026-12-10"), [])
            ps.record(True, today="2026-12-09")
            self.assertEqual(ps.failures_on("2026-12-09"), [])
            self.assertFalse(ps.failed_on("2026-12-09"))


if __name__ == "__main__":
    unittest.main()
