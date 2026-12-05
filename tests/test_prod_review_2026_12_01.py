"""PROD review 2026-12-01 fixes.

E*TRADE (11-28..11-30 outage, see plans/prod_review_2026-11-30.md and -12-01.md):
1. No automated browser login from a non-interactive get_tokens() on an ET weekend: the weekend
   morning briefing's account read made 2 of the 3 failures that hard-blocked it.
2. A request-token network failure is not counted as a login failure (11-29 07:00 ConnectionError).
3. The hard block is logged once per process (19 identical errors in 3 hours on 11-30).
4. The authorize page's visible text is logged when Accept is missing.

Chaikin (11-30 08:00 Page.fill timeout while the session probed valid):
5. A login page that already left /login skips the form; a missing form logs the page's path/title.
6. A renewal that hands back a token expiring no later than the old one is a failure, not "Re-auth OK".
"""
import datetime
import os
import sys
import time
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "monitoring"))
import tests  # noqa: F401  hermetic harness
import chaikin_reauth as cr
import powergauge as pg
from aether import etrade

_SRC = open(os.path.join(os.path.dirname(__file__), "..", "aether", "etrade", "__init__.py"), encoding="utf-8").read()


class WeekendGuardTest(unittest.TestCase):
    def _get_tokens(self, weekend, allow_browser=False):
        with mock.patch.object(etrade, "_load_config", return_value=("ck", "cs", "u", "pw")), \
             mock.patch.object(etrade, "_load_tokens", return_value=None), \
             mock.patch.object(etrade, "_load_tokens_any_date", return_value=None), \
             mock.patch.object(etrade, "_tls_failures", return_value=[]), \
             mock.patch.object(etrade.FileTokenStore, "foreign_host", return_value=None), \
             mock.patch.object(etrade.CFG, "etrade_totp_secret", "SECRET"), \
             mock.patch.object(etrade, "_reauth_cooldown_remaining", return_value=0.0), \
             mock.patch.object(etrade, "_et_is_weekend", return_value=weekend), \
             mock.patch.object(etrade, "_TokenRenewer") as renewer, \
             mock.patch.object(etrade, "_login_headless") as login:
            renewer.return_value.ensure.return_value = None
            if allow_browser:
                with mock.patch.object(etrade.sys.stdin, "isatty", return_value=False):
                    try:
                        etrade.get_tokens("production", allow_browser=True)
                    except RuntimeError:
                        pass          # the interactive fallback refuses without a terminal
            else:
                self.assertIsNone(etrade.get_tokens("production", allow_browser=False))
        return renewer, login

    def test_no_automated_login_on_an_et_weekend(self):
        renewer, login = self._get_tokens(weekend=True)
        renewer.assert_not_called()
        login.assert_not_called()

    def test_a_weekday_still_reaches_the_automated_login(self):
        renewer, _ = self._get_tokens(weekend=False)
        renewer.assert_called_once()

    def test_a_person_may_still_log_in_on_a_weekend(self):
        renewer, _ = self._get_tokens(weekend=True, allow_browser=True)
        renewer.assert_called_once()


class NetworkErrorIsNotAStrikeTest(unittest.TestCase):
    def _login(self, err):
        before = {"consecutive_failures": 2, "last_attempt": 1.0, "cooldown_until": 0.0}
        with mock.patch.object(etrade, "_load_reauth_state", return_value=dict(before)), \
             mock.patch.object(etrade, "_reauth_cooldown_remaining", return_value=0.0), \
             mock.patch.object(etrade, "_record_reauth_attempt") as record, \
             mock.patch.object(etrade, "_save_reauth_state") as save, \
             mock.patch.object(etrade, "_maybe_alert_reauth_blocked") as alert, \
             mock.patch.object(etrade, "_get_verifier_via_totp", return_value=None) as totp, \
             mock.patch.object(etrade, "pyetrade") as pye:
            pye.ETradeOAuth.return_value.get_request_token.side_effect = err
            out = etrade._login_headless("ck", "cs", "u", "pw", "production", totp_secret="S")
        return out, before, record, save, alert, totp

    def test_a_connection_error_puts_the_count_back_but_keeps_a_cooldown(self):
        start = time.time()
        out, before, record, save, alert, totp = self._login(requests.exceptions.ConnectionError("no route"))
        self.assertIsNone(out)
        record.assert_called_once()
        saved, env = save.call_args.args
        self.assertEqual((saved["consecutive_failures"], env), (before["consecutive_failures"], "production"))
        self.assertGreaterEqual(saved["cooldown_until"], start + etrade.NETWORK_COOLDOWN_MIN * 60 - 1)
        alert.assert_not_called()
        totp.assert_not_called()

    def test_a_timeout_puts_the_count_back(self):
        _, before, _, save, _, _ = self._login(requests.exceptions.ReadTimeout("slow"))
        self.assertEqual(save.call_args.args[0]["consecutive_failures"], before["consecutive_failures"])

    def test_two_calls_with_the_network_down_make_one_request(self):
        """#338 review probe: 5 calls made 5 request-token calls, the cooldown gone with the strike."""
        store = {"consecutive_failures": 2, "last_attempt": 0.0, "cooldown_until": 0.0}
        with mock.patch.object(etrade, "_load_reauth_state", side_effect=lambda env="production": dict(store)),              mock.patch.object(etrade, "_save_reauth_state", side_effect=lambda st, env="production": store.update(st)),              mock.patch.object(etrade, "_maybe_alert_reauth_blocked"),              mock.patch.object(etrade, "_get_verifier_via_totp", return_value=None),              mock.patch.object(etrade, "pyetrade") as pye:
            pye.ETradeOAuth.return_value.get_request_token.side_effect = requests.exceptions.ConnectionError("down")
            for _ in range(5):
                etrade._login_headless("ck", "cs", "u", "pw", "production", totp_secret="S")
        self.assertEqual(pye.ETradeOAuth.return_value.get_request_token.call_count, 1)
        self.assertEqual(store["consecutive_failures"], 2)             # not counted as a strike
        self.assertGreater(store["cooldown_until"], time.time())       # but backed off

    def test_any_other_failure_still_counts(self):
        _, _, record, save, alert, _ = self._login(RuntimeError("401 consumer_key_rejected"))
        record.assert_called_once()
        save.assert_not_called()
        alert.assert_called_once()


class LogOnceTest(unittest.TestCase):
    def test_same_key_logs_once_then_debug(self):
        etrade._LOGGED_ONCE.discard("test-key")
        with mock.patch.object(etrade, "_log") as log:
            etrade._log_once("test-key", "blocked", level="error")
            etrade._log_once("test-key", "blocked", level="error")
        log.error.assert_called_once_with("blocked")
        log.debug.assert_called_once_with("blocked")

    def test_the_hard_block_message_goes_through_it(self):
        block = _SRC[_SRC.index("    if _is_blocked(_bstate):"):_SRC.index("    remaining = _reauth_cooldown_remaining(env)\n    if remaining > 0:\n        failures = _bstate")]
        self.assertIn('_log_once(f"blocked:{env}"', block)
        self.assertNotIn("_log.error(", block)


class AuthorizeTextTest(unittest.TestCase):
    def test_a_missing_accept_logs_the_page_text_with_digits_masked(self):
        self.assertIn('"  [TOTP] No Accept button on the authorize page. Page: %s | Text: %s"', _SRC)
        self.assertIn("_page_state(page), _visible_text(page))", _SRC)
        body = _SRC[_SRC.index("    def _visible_text(page"):_SRC.index("    def _fill_verified(")]
        self.assertIn('_re.sub(r"\\d{4,}", "<digits>"', body)
        self.assertNotIn("input_value", body)


class _Page:
    def __init__(self, path, title="Chaikin"):
        self.path, self._title, self.waited = path, title, 0

    def wait_for_timeout(self, ms):
        self.waited += ms

    def evaluate(self, js):
        return self.path

    def title(self):
        return self._title


class ChaikinLoggedInProfileTest(unittest.TestCase):
    def test_a_page_past_login_is_detected(self):
        self.assertTrue(pg._left_login_page(_Page("/publications")))
        self.assertFalse(pg._left_login_page(_Page("/login")))

    def test_an_error_reads_as_still_on_login(self):
        page = _Page("/login")
        page.evaluate = mock.Mock(side_effect=RuntimeError("navigating"))
        self.assertFalse(pg._left_login_page(page))

    def test_page_state_names_path_and_title_only(self):
        self.assertEqual(pg._chaikin_page_state(_Page("/login", "Sign in")), "path='/login', title='Sign in'")


class SameTokenIsNotARenewalTest(unittest.TestCase):
    OLD = datetime.datetime(2026, 12, 2, 2, 43, 30, tzinfo=datetime.timezone.utc)

    def _run(self, new_exp):
        orig = sys.argv
        sys.argv = ["chaikin_reauth.py", "--force"]
        try:
            with mock.patch.object(cr.pg, "_load_session_from_file", return_value={"jwttoken": "old"}), \
                 mock.patch.object(cr, "_decode_exp", side_effect=lambda t: self.OLD if t == "old" else new_exp), \
                 mock.patch.object(cr.pg, "_probe_session", return_value="valid"), \
                 mock.patch.object(cr, "_backup_session", lambda: None), \
                 mock.patch.object(cr.pg, "_login_via_browser",
                                   return_value={"jsessionid": "J" * 20, "jwttoken": "new"}), \
                 mock.patch.object(cr, "_notify_manual_reauth") as notify:
                code = cr.main()
        finally:
            sys.argv = orig
        return code, notify

    def test_the_same_expiry_is_a_failure(self):
        code, notify = self._run(self.OLD)
        self.assertEqual(code, 1)
        self.assertIn("still logged in", notify.call_args.args[0])

    def test_a_later_expiry_is_a_renewal(self):
        code, notify = self._run(self.OLD + datetime.timedelta(days=7))
        self.assertEqual(code, 0)
        notify.assert_not_called()


class _FakeClock:
    """cr.time stand-in: each sleep moves the clock 2 s; no real waiting."""
    def __init__(self):
        self.t = 1000.0

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += s


class CdpCaptureNeedsANewerTokenTest(unittest.TestCase):
    """Owner, 2026-12-03: an early renewal "used that same token": a Chrome still logged in shows the
    current token, and the CDP poll accepted any unexpired one."""
    OLD = datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)
    NEW = OLD + datetime.timedelta(days=7)

    def _poll(self, tokens, newer_than, deadline_s=60):
        clock, seen = _FakeClock(), iter(tokens)

        def capture(endpoint, log=None):
            return ({"sessionToken": next(seen, tokens[-1]), "sessionKey": "SK" * 10}, "origin")

        with mock.patch.object(cr, "time", clock),              mock.patch.object(cr.cdp, "connect_and_capture", side_effect=capture),              mock.patch.object(cr, "_decode_exp", side_effect=lambda t: {"old": self.OLD, "new": self.NEW}.get(t)),              mock.patch.object(cr._log, "console") as console:
            out = cr._poll_for_login("ep", clock.time() + deadline_s, newer_than=newer_than)
        return out, console

    def test_the_current_token_is_not_taken_a_newer_one_is(self):
        out, console = self._poll(["old", "old", "new"], newer_than=self.OLD)
        self.assertEqual(out.get("jwttoken"), "new")
        self.assertEqual(console.call_count, 1)               # told once to log out and in again
        self.assertIn("still logged in", console.call_args.args[0])

    def test_only_the_current_token_until_the_deadline_gives_nothing(self):
        out, _ = self._poll(["old"], newer_than=self.OLD, deadline_s=10)
        self.assertEqual(out, {})

    def test_without_a_current_token_any_valid_one_is_taken(self):
        out, _ = self._poll(["old"], newer_than=None)
        self.assertEqual(out.get("jwttoken"), "old")

    def test_the_cdp_run_passes_the_current_expiry(self):
        src = open(cr.__file__, encoding="utf-8").read()
        self.assertIn('_poll_for_login(endpoint, deadline, newer_than=_decode_exp(current.get("jwttoken") or ""))', src)


if __name__ == "__main__":
    unittest.main()
