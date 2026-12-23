"""
Tests for external_intel.py — resilient email fetching and early disconnection breaks.
"""
import json
import os
import sys
import time
import unittest
import imaplib
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import external_intel


class TestExternalIntelResilience(unittest.TestCase):
    @mock.patch("external_intel.CFG")
    @mock.patch("external_intel._log")
    @mock.patch("imaplib.IMAP4_SSL")
    def test_imap_connection_lost_during_fetch_aborts_early(self, mock_imap_cls, mock_log, mock_cfg):
        # 1. Setup config
        mock_cfg.mailboxes = [
            {
                "email": "test@example.org",
                "password_env": "TEST_ENV_PASS",
                "imap_server": "imap.example.org"
            }
        ]
        mock_cfg.smtp_password = "dummy_password"
        mock_cfg.ai_max_intel_emails = 20
        
        # 2. Setup mock IMAP instance
        mock_mail = mock.MagicMock()
        mock_imap_cls.return_value = mock_mail
        
        # Mock folder select success
        mock_mail.select.return_value = ("OK", b"1")
        # Mock search to return 5 messages
        mock_mail.search.return_value = ("OK", [b"5 4 3 2 1"])
        
        # Mock fetch to raise connection lost exception on message "4"
        # Since reversed(messages) is processed: 1, 2, 3, 4, 5
        # Fetch for 1, 2, 3 succeeds, fetch for 4 fails with a socket error
        def side_effect(num, query):
            if num == b"4":
                raise Exception("socket error: TLS/SSL connection has been closed (EOF)")
            return ("OK", [(None, b"Message content data here")])
            
        mock_mail.fetch.side_effect = side_effect
        
        # 3. Call fetch_idea_emails
        with mock.patch("external_intel.email.message_from_bytes") as mock_msg_parser:
            mock_msg = mock.MagicMock()
            mock_msg.get.return_value = "" # No msg-id
            mock_msg.__getitem__.return_value = "sender"
            mock_msg.is_multipart.return_value = False
            mock_msg.get_content_type.return_value = "text/plain"
            mock_msg.get_filename.return_value = None
            mock_msg.get_content_charset.return_value = None
            mock_msg.get_payload.return_value = b"DUMMY BODY"
            mock_msg_parser.return_value = mock_msg
            
            # We mock analyze_email_content and extract_email_intel to prevent network / AI calls
            with mock.patch("external_intel.analyze_email_content", return_value=[]) as mock_analyze, \
                 mock.patch("extract_email_intel.extract", return_value={}) as mock_extract:
                ideas = external_intel.fetch_idea_emails()
                
        # 4. Verify that we stopped fetching and did not try to fetch message 5
        # In reversed order, 1, 2, 3 were called, 4 was called (and failed). 5 should NEVER be called.
        fetch_calls = [args[0][0] for args in mock_mail.fetch.call_args_list]
        self.assertIn(b"1", fetch_calls)
        self.assertIn(b"2", fetch_calls)
        self.assertIn(b"3", fetch_calls)
        self.assertIn(b"4", fetch_calls)
        self.assertNotIn(b"5", fetch_calls)
        
        # 5. Verify the error log is called with connection lost message
        mock_log.error.assert_any_call(
            "IMAP connection lost during message fetch: socket error: TLS/SSL connection has been closed (EOF)"
        )

    @mock.patch("external_intel.ai_client.evaluate")
    @mock.patch("external_intel.get_existing_symbols", return_value={"AAPL"})
    def test_analyze_email_content_truncation(self, mock_get_symbols, mock_evaluate):
        mock_evaluate.return_value = "[]"
        huge_body = "A" * 20000
        external_intel.analyze_email_content("test subject", huge_body)
        
        # Verify that evaluate was called, and the user prompt contained truncated body
        user_arg = mock_evaluate.call_args[0][1]
        self.assertIn("[... content truncated for safety ...]", user_arg)
        self.assertTrue(len(user_arg) < 10000)

    @mock.patch("aether.ai_client.subprocess.run")
    def test_ai_client_gemini_cli_truncation_gate(self, mock_run):
        mock_run.return_value = mock.MagicMock(returncode=0, stdout="Mock output")
        from aether import ai_client
        pcfg = {"type": "gemini_cli", "model": "gemini-2.5-flash"}
        system = "system instruction"
        user = "B" * 20000
        ai_client._t_gemini_cli(pcfg, "gem", system, [{"role": "user", "content": user}], 200, 0.3)
        
        # Verify that subprocess.run was called, and the prompt was passed inside the input keyword argument
        args = mock_run.call_args[0][0]
        self.assertIn("-p", args)
        # The -p arg carries the analyze instruction. Match a stable prefix rather than the
        # exact element so a punctuation/wording tweak to the prompt doesn't break this gate.
        self.assertTrue(
            any("Please analyze the following data" in a for a in args),
            f"analyze-instruction prompt not found in gemini args: {args}",
        )
        kwargs = mock_run.call_args[1]
        prompt_arg = kwargs.get("input", "")
        # Since we pipe large prompts via stdin, it is no longer truncated.
        self.assertIn("system instruction", prompt_arg)
        self.assertIn("B" * 20000, prompt_arg)

    @mock.patch("external_intel.CFG")
    @mock.patch("external_intel._log")
    @mock.patch("imaplib.IMAP4_SSL")
    def test_fetch_idea_emails_robust_to_unexpected_parsed_ideas_type(self, mock_imap_cls, mock_log, mock_cfg):
        # Setup config
        mock_cfg.mailboxes = [
            {
                "email": "test@example.org",
                "password_env": "TEST_ENV_PASS",
                "imap_server": "imap.example.org"
            }
        ]
        mock_cfg.smtp_password = "dummy_password"
        mock_cfg.ai_max_intel_emails = 20
        mock_cfg.system_cpu_threshold = 95.0
        mock_cfg.system_mem_threshold = 95.0
        mock_cfg.system_max_workers_normal = 2

        # Setup mock IMAP instance
        mock_mail = mock.MagicMock()
        mock_imap_cls.return_value = mock_mail
        mock_mail.select.return_value = ("OK", b"1")
        mock_mail.search.return_value = ("OK", [b"1"])
        mock_mail.fetch.return_value = ("OK", [(None, b"Subject: Test Subject\n\nStock alert: buy $AAPL now!")])

        with mock.patch("external_intel.email.message_from_bytes") as mock_msg_parser:
            mock_msg = mock.MagicMock()
            mock_msg.get.return_value = "unique-msg-id-123" # Trigger deduplication
            mock_msg.__getitem__.return_value = "sender"
            mock_msg.is_multipart.return_value = False
            mock_msg.get_content_type.return_value = "text/plain"
            mock_msg.get_filename.return_value = None
            mock_msg.get_content_charset.return_value = None
            mock_msg.get_payload.return_value = b"Stock alert: buy $AAPL now!"
            mock_msg_parser.return_value = mock_msg

            # 1. Test when analyze_email_content returns a dictionary instead of a list
            with mock.patch("external_intel.analyze_email_content", return_value={"symbol": "AAPL", "sentiment": "BUY", "thesis": "Strong setup"}) as mock_analyze, \
                 mock.patch("extract_email_intel.extract", return_value={}) as mock_extract:
                ideas = external_intel.fetch_idea_emails()
                self.assertEqual(len(ideas), 1)
                self.assertEqual(ideas[0]["symbol"], "AAPL")
                self.assertEqual(ideas[0]["sentiment"], "BUY")
                self.assertEqual(ideas[0]["thesis"], "Strong setup")

            # 2. Test when analyze_email_content returns a list of strings instead of dicts
            with mock.patch("external_intel.analyze_email_content", return_value=["AAPL", "MSFT"]) as mock_analyze, \
                 mock.patch("extract_email_intel.extract", return_value={}) as mock_extract:
                ideas = external_intel.fetch_idea_emails()
                self.assertEqual(len(ideas), 0)


class TestIntelCacheKeying(unittest.TestCase):
    """The email-reuse cache must key on the unique Message-ID, not the subject
    (subjects repeat across daily newsletters)."""

    def _base_cfg(self, mock_cfg):
        mock_cfg.mailboxes = [{"email": "test@example.org",
                               "password_env": "TEST_ENV_PASS",
                               "imap_server": "imap.example.org"}]
        mock_cfg.smtp_password = "dummy_password"
        mock_cfg.ai_max_intel_emails = 20

    def _run_with_cache(self, cached, incoming_msg_id, incoming_subject, analyze_return):
        with mock.patch("external_intel.CFG") as mock_cfg, \
             mock.patch("external_intel._log"), \
             mock.patch("imaplib.IMAP4_SSL") as mock_imap_cls:
            self._base_cfg(mock_cfg)
            mock_mail = mock.MagicMock()
            mock_imap_cls.return_value = mock_mail
            mock_mail.select.return_value = ("OK", b"1")
            mock_mail.search.return_value = ("OK", [b"1"])
            mock_mail.fetch.return_value = ("OK", [(None, b"raw")])

            mock_msg = mock.MagicMock()
            mock_msg.get.return_value = incoming_msg_id          # msg.get("Message-ID", "")
            mock_msg.__getitem__.return_value = incoming_subject  # msg["subject"] / msg["from"]
            mock_msg.is_multipart.return_value = False
            mock_msg.get_content_type.return_value = "text/plain"
            mock_msg.get_filename.return_value = None
            mock_msg.get_content_charset.return_value = None
            mock_msg.get_payload.return_value = b"Stock alert: buy $AAPL now!"

            with mock.patch("external_intel.email.message_from_bytes", return_value=mock_msg), \
                 mock.patch("external_intel.os.path.exists", return_value=True), \
                 mock.patch("builtins.open", mock.mock_open(read_data=json.dumps(cached))), \
                 mock.patch("external_intel.analyze_email_content", return_value=analyze_return) as mock_analyze, \
                 mock.patch("extract_email_intel.extract", return_value={}):
                ideas = external_intel.fetch_idea_emails()
        return ideas, mock_analyze

    def test_same_message_id_is_reused_without_reparsing(self):
        cached = [{"msg_id": "<mid-1>", "from": "x", "subject": "Daily Brief",
                   "folder": "INBOX", "intel": {}, "symbol": "CACHED",
                   "sentiment": "BUY", "thesis": "cached"}]
        ideas, mock_analyze = self._run_with_cache(
            cached, incoming_msg_id="<mid-1>", incoming_subject="Daily Brief",
            analyze_return=[{"symbol": "FRESH"}])
        mock_analyze.assert_not_called()          # reuse skips the expensive AI call
        self.assertEqual([i["symbol"] for i in ideas], ["CACHED"])

    def test_repeated_subject_new_message_id_is_reparsed_not_reused(self):
        # The bug the fix addresses: a NEW email reusing yesterday's subject line.
        # Subject-keyed caching would wrongly serve stale intel; msg_id-keyed must reparse.
        cached = [{"msg_id": "<old-id>", "from": "x", "subject": "Daily Brief",
                   "folder": "INBOX", "intel": {}, "symbol": "STALE",
                   "sentiment": "BUY", "thesis": "stale"}]
        ideas, mock_analyze = self._run_with_cache(
            cached, incoming_msg_id="<new-id>", incoming_subject="Daily Brief",
            analyze_return=[{"symbol": "AAPL", "sentiment": "BUY", "thesis": "fresh"}])
        mock_analyze.assert_called_once()         # new message must be parsed
        self.assertEqual([i["symbol"] for i in ideas], ["AAPL"])
        self.assertNotIn("STALE", [i.get("symbol") for i in ideas])

    def test_legacy_cache_entries_without_msg_id_are_ignored(self):
        # Graceful migration: a cache written before msg_id keying has no
        # "msg_id" field. Those entries must be skipped (not crash, not reused),
        # so the incoming message is parsed fresh rather than serving old intel.
        cached = [{"from": "x", "subject": "Daily Brief", "folder": "INBOX",
                   "intel": {}, "symbol": "LEGACY", "sentiment": "BUY",
                   "thesis": "pre-migration"}]
        ideas, mock_analyze = self._run_with_cache(
            cached, incoming_msg_id="<mid-new>", incoming_subject="Daily Brief",
            analyze_return=[{"symbol": "NVDA", "sentiment": "BUY", "thesis": "fresh"}])
        mock_analyze.assert_called_once()
        self.assertEqual([i["symbol"] for i in ideas], ["NVDA"])
        self.assertNotIn("LEGACY", [i.get("symbol") for i in ideas])


class TestZeroIdeasReason(unittest.TestCase):
    """The pipeline's 0-ideas warning says why (PROD 2026-10-20: mail was read, the AI step 404'd,
    and the old warning blamed mailbox auth)."""

    def test_reason_per_scan_outcome(self):
        cases = [
            ({"mailbox_errors": 1, "candidates": 0, "extraction_failures": 0, "skipped": 0}, "mailbox scan failed for 1"),
            ({"mailbox_errors": 0, "candidates": 0, "extraction_failures": 0, "skipped": 0}, "no matching emails"),
            ({"mailbox_errors": 0, "candidates": 5, "extraction_failures": 5, "skipped": 0}, "5 email(s) were read, but every AI extraction failed"),
            ({"mailbox_errors": 0, "candidates": 5, "extraction_failures": 2, "skipped": 0}, "none had an idea"),
        ]
        for scan, expected in cases:
            with self.subTest(scan=scan), mock.patch.dict(external_intel.last_scan, scan):
                self.assertIn(expected, external_intel.zero_ideas_reason())

    def test_failed_extractions_are_counted_by_a_real_scan(self):
        with mock.patch("external_intel.CFG") as mock_cfg, \
             mock.patch("external_intel._log"), \
             mock.patch("imaplib.IMAP4_SSL") as mock_imap_cls:
            TestIntelCacheKeying._base_cfg(self, mock_cfg)
            mock_mail = mock.MagicMock()
            mock_imap_cls.return_value = mock_mail
            mock_mail.select.return_value = ("OK", b"1")
            mock_mail.search.return_value = ("OK", [b"1"])
            mock_mail.fetch.return_value = ("OK", [(None, b"raw")])
            mock_msg = mock.MagicMock()
            mock_msg.get.return_value = "<mid-404>"
            mock_msg.__getitem__.return_value = "Two Themes to Own"
            mock_msg.is_multipart.return_value = False
            mock_msg.get_content_type.return_value = "text/plain"
            mock_msg.get_filename.return_value = None
            mock_msg.get_content_charset.return_value = None
            mock_msg.get_payload.return_value = b"Stock alert: buy $AAPL now!"
            with mock.patch("external_intel.email.message_from_bytes", return_value=mock_msg), \
                 mock.patch("external_intel.os.path.exists", return_value=False), \
                 mock.patch("external_intel.analyze_email_content",
                            side_effect=RuntimeError("404 Client Error: Not Found")):
                ideas = external_intel.fetch_idea_emails()
        self.assertEqual(ideas, [])
        self.assertEqual(external_intel.last_scan,
                         {"mailbox_errors": 0, "candidates": 1, "extraction_failures": 1, "skipped": 0})
        self.assertIn("every AI extraction failed", external_intel.zero_ideas_reason())

        # A second scan in the same process starts from zero, and a failed login is counted.
        with mock.patch("external_intel.CFG") as mock_cfg, \
             mock.patch("external_intel._log"), \
             mock.patch("imaplib.IMAP4_SSL") as mock_imap_cls, \
             mock.patch("external_intel.os.path.exists", return_value=False):
            TestIntelCacheKeying._base_cfg(self, mock_cfg)
            mock_imap_cls.return_value.login.side_effect = imaplib.IMAP4.error("AUTHENTICATIONFAILED")
            self.assertEqual(external_intel.fetch_idea_emails(), [])
        self.assertEqual(external_intel.last_scan,
                         {"mailbox_errors": 1, "candidates": 0, "extraction_failures": 0, "skipped": 0})
        self.assertIn("mailbox scan failed for 1", external_intel.zero_ideas_reason())

class TestExtractionParallelism(unittest.TestCase):
    """PROD 2026-10-06 .. 10-09: the 05:30 batch ran 5 extraction threads, each making 2+ AI
    calls, against a free AI tier, and got bursts of HTTP 429. The worker count now comes
    from config (ai.max_parallel_extractions, default 1)."""

    def _fetch(self, parallel, analyze=None):
        real_pool = external_intel.ThreadPoolExecutor
        with mock.patch("external_intel.CFG") as mock_cfg,              mock.patch("external_intel._log") as self.fetch_log,              mock.patch("imaplib.IMAP4_SSL") as mock_imap_cls,              mock.patch("external_intel.ThreadPoolExecutor", wraps=real_pool) as pool,              mock.patch("external_intel.email.message_from_bytes") as parse,              mock.patch("external_intel.analyze_email_content", return_value=[], side_effect=analyze),              mock.patch("extract_email_intel.extract", return_value={}):
            mock_cfg.mailboxes = [{"email": "test@example.org", "password_env": "TEST_ENV_PASS",
                                   "imap_server": "imap.example.org"}]
            mock_cfg.smtp_password = "dummy_password"
            mock_cfg.ai_max_intel_emails = 20
            mock_cfg.ai_max_parallel_extractions = parallel
            mail = mock.MagicMock()
            mock_imap_cls.return_value = mail
            mail.select.return_value = ("OK", b"1")
            mail.search.return_value = ("OK", [b"1"])
            mail.fetch.return_value = ("OK", [(None, b"Subject: S\n\nbuy $AAPL")])
            msg = mock.MagicMock()
            msg.get.return_value = f"msg-{parallel}"
            msg.__getitem__.return_value = "sender"
            msg.is_multipart.return_value = False
            msg.get_content_type.return_value = "text/plain"
            msg.get_filename.return_value = None
            msg.get_content_charset.return_value = None
            msg.get_payload.return_value = b"Stock alert: buy $AAPL now!"
            parse.return_value = msg
            external_intel.fetch_idea_emails()
        return pool.call_args.kwargs.get("max_workers")

    def test_worker_count_follows_config(self):
        self.assertEqual(self._fetch(1), 1)
        self.assertEqual(self._fetch(3), 3)


class TestDedupRdTopics(unittest.TestCase):
    """The single-source R&D dedup shared by /api/intel-ideas and the email report."""

    def test_dedup_is_case_and_trailing_period_insensitive(self):
        # Red-green: without normalization all three would survive.
        raw = ["Backtest gap persistence", "backtest gap persistence.",
               "BACKTEST GAP PERSISTENCE"]
        self.assertEqual(external_intel.dedup_rd_topics(raw),
                         ["Backtest gap persistence"])

    def test_first_seen_form_and_order_preserved(self):
        raw = ["Alpha study", "Beta study", "alpha study."]
        self.assertEqual(external_intel.dedup_rd_topics(raw),
                         ["Alpha study", "Beta study"])

    def test_accepts_str_or_list_items_and_flattens(self):
        # Items may be a bare string OR a list of strings (both shapes rd_topics takes).
        raw = ["solo topic", ["nested one", "nested two"], "solo topic"]
        self.assertEqual(external_intel.dedup_rd_topics(raw),
                         ["solo topic", "nested one", "nested two"])

    def test_empty_whitespace_and_non_string_entries_skipped(self):
        raw = ["", "   ", None, 42, ["  keep me  ", None], "keep me"]
        self.assertEqual(external_intel.dedup_rd_topics(raw), ["keep me"])

    def test_empty_input_returns_empty_list(self):
        self.assertEqual(external_intel.dedup_rd_topics([]), [])


if __name__ == "__main__":
    unittest.main()


class TestExtractionDeadline(TestExtractionParallelism):
    """#226 review: with a dead AI chain each extraction waits out every provider's timeout, so
    the step could take the whole morning run. It now stops at ai.intel_deadline_sec."""

    def test_slow_extractions_stop_at_the_deadline(self):
        import threading
        release = threading.Event()
        self.addCleanup(release.set)

        def slow(subject, body):
            release.wait(5)
            return []
        with mock.patch("external_intel._intel_deadline_sec", return_value=0.2, create=True):
            t0 = time.monotonic()
            self._fetch(1, analyze=slow)
            elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 3.0, "the step waited for the slow extraction")
        self.assertEqual(external_intel.last_scan["extraction_failures"], 1)

    def test_deadline_default_and_bad_values(self):
        with mock.patch("external_intel.CFG") as cfg:
            for v, want in ((120, 120.0), (0, 600.0), (True, 600.0), ("x", 600.0)):
                cfg.ai_intel_deadline_sec = v
                self.assertEqual(external_intel._intel_deadline_sec(), want)


class TestExtractionFailureIsAWarning(TestExtractionParallelism):
    """A single email's failed extraction is a WARNING; "every extraction failed" reaches the
    recovery email once, as the pipeline's 0-ideas line (zero_ideas_reason)."""

    def test_failed_extraction_logs_a_warning(self):
        def boom(subject, body):
            raise RuntimeError("404 Client Error: Not Found")
        self._fetch(1, analyze=boom)
        log = self.fetch_log
        self.assertFalse([c for c in log.error.call_args_list if "Extraction failed" in str(c)])
        self.assertTrue([c for c in log.warning.call_args_list if "Extraction failed" in str(c)])
        self.assertIn("every AI extraction failed", external_intel.zero_ideas_reason())


class TestZeroIdeasLevel(unittest.TestCase):
    """#227 review: when every extraction fails the AI is down; that must be an ERROR in
    aether.jsonl, not depend on the word FAILED in autonomous_run.log."""

    def _level(self, scan):
        import autonomous_pipeline as ap
        with mock.patch.dict(external_intel.last_scan, scan), \
             mock.patch.object(ap, "_pipeline_log") as plog, mock.patch.object(ap, "log"):
            ap._log_zero_ideas()
        return "error" if plog.error.called else "warning" if plog.warning.called else None

    def test_every_extraction_failed_is_an_error_else_a_warning(self):
        cases = [
            ({"mailbox_errors": 0, "candidates": 5, "extraction_failures": 5, "skipped": 0}, "error"),
            ({"mailbox_errors": 0, "candidates": 5, "extraction_failures": 2, "skipped": 0}, "warning"),
            ({"mailbox_errors": 0, "candidates": 0, "extraction_failures": 0, "skipped": 0}, "warning"),
        ]
        for scan, want in cases:
            with self.subTest(scan=scan):
                self.assertEqual(self._level(scan), want)
