"""
Unit tests for scripts/monitoring/chaikin_reauth.py — the JWT-expiry decoder that
drives the proactive weekly re-auth's runway gate. No network, no browser.

  python -m unittest discover -s tests -v
"""
import base64
import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "monitoring"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import chaikin_reauth as cr


def _make_jwt(payload: dict) -> str:
    """Build a syntactically valid (unsigned) JWT with the given payload claims."""
    def b64(obj):
        raw = json.dumps(obj).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64(payload)}.sig"


class TestDecodeExp(unittest.TestCase):
    def test_valid_exp_returns_utc_datetime(self):
        exp_ts = 1_900_000_000  # fixed epoch seconds
        got = cr._decode_exp(_make_jwt({"exp": exp_ts}))
        self.assertIsNotNone(got)
        self.assertEqual(got, datetime.datetime.fromtimestamp(exp_ts, tz=datetime.timezone.utc))
        self.assertEqual(got.tzinfo, datetime.timezone.utc)  # tz-aware, never naive

    def test_exp_padding_restored(self):
        # A payload whose base64url length is not a multiple of 4 must still decode
        # (the helper restores stripped '=' padding). Assert it round-trips.
        exp_ts = 1_888_777_666
        token = _make_jwt({"exp": exp_ts, "iat": exp_ts - 604800})
        got = cr._decode_exp(token)
        self.assertEqual(got, datetime.datetime.fromtimestamp(exp_ts, tz=datetime.timezone.utc))

    def test_missing_exp_claim_returns_none(self):
        self.assertIsNone(cr._decode_exp(_make_jwt({"iat": 123})))

    def test_garbage_token_returns_none(self):
        for bad in ("", "not-a-jwt", "only.two", "a.!!!notbase64!!!.c"):
            self.assertIsNone(cr._decode_exp(bad), f"expected None for {bad!r}")

    def test_non_integer_exp_returns_none(self):
        # exp that can't be int()'d must be swallowed, not raised.
        self.assertIsNone(cr._decode_exp(_make_jwt({"exp": "soon"})))


class TestSessionFromStore(unittest.TestCase):
    def test_maps_members_camelcase(self):
        store = {"sessionToken": "tok", "jsessionId": "SID", "sessionKey": "SK",
                 "email": "u@e.com"}
        self.assertEqual(
            cr._session_from_store(store),
            {"jwttoken": "tok", "jsessionid": "SID", "uuid": "u@e.com"},
        )

    def test_falls_back_to_sessionKey_then_sessionId(self):
        self.assertEqual(
            cr._session_from_store({"sessionToken": "t", "sessionKey": "SK"})["jsessionid"], "SK")
        self.assertEqual(
            cr._session_from_store({"sessionToken": "t", "sessionId": "SI"})["jsessionid"], "SI")

    def test_missing_token_returns_empty(self):
        self.assertEqual(cr._session_from_store({"jsessionId": "x"}), {})
        self.assertEqual(cr._session_from_store({}), {})
        self.assertEqual(cr._session_from_store(None), {})


class TestEmailThrottle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = cr._NOTIFY_STATE
        cr._NOTIFY_STATE = os.path.join(self.tmp, "notify.json")

    def tearDown(self):
        cr._NOTIFY_STATE = self._orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_read_is_pure_then_stamp_throttles(self):
        # _email_throttled is a pure read: repeated checks stay False until a caller stamps.
        self.assertFalse(cr._email_throttled("k", 6.0))
        self.assertFalse(cr._email_throttled("k", 6.0))  # still False — read has no side-effect
        cr._stamp_email_sent("k")                        # only an explicit stamp opens the window
        self.assertTrue(cr._email_throttled("k", 6.0))   # now throttled

    def test_aged_stamp_allows_again(self):
        old = datetime.datetime.now(tz=datetime.timezone.utc).timestamp() - 7 * 3600
        with open(cr._NOTIFY_STATE, "w", encoding="utf-8") as fh:
            json.dump({"k": old}, fh)
        self.assertFalse(cr._email_throttled("k", 6.0))  # 7h older than the 6h window

    def test_kinds_are_independent(self):
        cr._stamp_email_sent("a")
        self.assertTrue(cr._email_throttled("a", 6.0))
        self.assertFalse(cr._email_throttled("b", 6.0))  # different kind is not throttled


class TestCdpDispatch(unittest.TestCase):
    def test_cdp_flag_dispatches(self):
        orig_argv = sys.argv
        sys.argv = ["chaikin_reauth.py", "--cdp"]
        try:
            with mock.patch.object(cr, "_run_cdp_reauth", return_value=0) as m:
                rc = cr.main()
        finally:
            sys.argv = orig_argv
        self.assertEqual(rc, 0)
        m.assert_called_once()

    def test_check_does_not_dispatch_cdp(self):
        orig_argv = sys.argv
        sys.argv = ["chaikin_reauth.py", "--check"]
        try:
            with mock.patch.object(cr, "_run_cdp_reauth") as m, \
                 mock.patch.object(cr.pg, "_load_session_from_file", return_value={}):
                cr.main()
        finally:
            sys.argv = orig_argv
        m.assert_not_called()


class TestCdpHiddenSession(unittest.TestCase):
    """12-23 PROD: a --cdp run in session 0 launched an invisible Chrome, waited 600 s, exited and left that
    Chrome holding the profile and port 9222, so the owner could not log in from the desktop."""

    def _args(self, **kw):
        a = mock.Mock(cdp_endpoint="http://localhost:9222", no_launch=False, login_timeout=0)
        for k, v in kw.items():
            setattr(a, k, v)
        return a

    def _patches(self, alive=False, hidden=False):
        return [mock.patch.object(cr.cdp, "ensure_localhost_noproxy"),
                mock.patch.object(cr, "_cdp_alive", return_value=alive),
                mock.patch.object(cr, "_hidden_session", return_value=hidden),
                mock.patch.object(cr, "_find_chrome", return_value="chrome.exe"),
                mock.patch.object(cr, "_notify_manual_reauth")]

    def test_session0_launches_no_browser(self):
        ps = self._patches(hidden=True)
        for p in ps:
            p.start()
        try:
            with mock.patch.object(cr, "_launch_chrome") as launch:
                rc = cr._run_cdp_reauth(self._args())
            self.assertEqual(rc, 2)
            launch.assert_not_called()
            cr._notify_manual_reauth.assert_called_once()
        finally:
            for p in ps:
                p.stop()

    def test_session0_may_still_attach_to_a_running_chrome(self):
        ps = self._patches(alive=True, hidden=True)
        for p in ps:
            p.start()
        try:
            with mock.patch.object(cr, "_launch_chrome") as launch, \
                 mock.patch.object(cr, "_poll_for_login", return_value={}) as poll, \
                 mock.patch.object(cr.pg, "_load_session_from_file", return_value={}):
                rc = cr._run_cdp_reauth(self._args())
            self.assertEqual(rc, 1)
            launch.assert_not_called()
            poll.assert_called_once()
        finally:
            for p in ps:
                p.stop()

    def test_timeout_closes_the_chrome_it_launched(self):
        proc = mock.Mock(pid=4242)
        proc.poll.return_value = None
        alive = iter([False, True, True])
        ps = self._patches()
        for p in ps:
            p.start()
        try:
            with mock.patch.object(cr, "_cdp_alive", side_effect=lambda *a, **k: next(alive, True)), \
                 mock.patch.object(cr, "_launch_chrome", return_value=proc), \
                 mock.patch.object(cr, "_poll_for_login", return_value={}), \
                 mock.patch.object(cr.pg, "_load_session_from_file", return_value={}), \
                 mock.patch.object(cr, "_close_launched_chrome") as close:
                rc = cr._run_cdp_reauth(self._args())
            self.assertEqual(rc, 1)
            close.assert_called_once_with(proc)
        finally:
            for p in ps:
                p.stop()

    def _launch_run(self, poll=None, probe="valid", poll_exc=None):
        proc = mock.Mock(pid=4242)
        proc.poll.return_value = None
        alive = iter([False, True, True])
        ps = self._patches()
        for p in ps:
            p.start()
        try:
            with mock.patch.object(cr, "_cdp_alive", side_effect=lambda *a, **k: next(alive, True)), \
                 mock.patch.object(cr, "_launch_chrome", return_value=proc), \
                 mock.patch.object(cr, "_poll_for_login", return_value=poll, side_effect=poll_exc), \
                 mock.patch.object(cr.pg, "_load_session_from_file", return_value={}), \
                 mock.patch.object(cr.pg, "_save_session_to_file"), \
                 mock.patch.object(cr.pg, "_probe_session", return_value=probe), \
                 mock.patch.object(cr, "_backup_session"), \
                 mock.patch.object(cr, "_close_launched_chrome") as close:
                try:
                    rc = cr._run_cdp_reauth(self._args())
                except RuntimeError:
                    rc = "raised"
            return rc, close, proc
        finally:
            for p in ps:
                p.stop()

    def test_invalid_token_closes_the_chrome_it_launched(self):
        rc, close, proc = self._launch_run(poll={"jwttoken": "x"}, probe="expired")
        self.assertEqual(rc, 4)
        close.assert_called_once_with(proc)

    def test_an_exception_still_closes_the_chrome_it_launched(self):
        rc, close, proc = self._launch_run(poll_exc=RuntimeError("boom"))
        self.assertEqual(rc, "raised")
        close.assert_called_once_with(proc)

    def test_success_leaves_the_window_open(self):
        rc, close, _ = self._launch_run(poll={"jwttoken": "x"}, probe="valid")
        self.assertEqual(rc, 0)
        close.assert_not_called()

    def test_attached_chrome_is_never_closed(self):
        ps = self._patches(alive=True)
        for p in ps:
            p.start()
        try:
            with mock.patch.object(cr, "_poll_for_login", return_value={}), \
                 mock.patch.object(cr.pg, "_load_session_from_file", return_value={}), \
                 mock.patch.object(cr.subprocess, "run") as run:
                rc = cr._run_cdp_reauth(self._args())
            self.assertEqual(rc, 1)
            run.assert_not_called()
        finally:
            for p in ps:
                p.stop()

    def test_close_only_touches_our_running_child(self):
        done = mock.Mock(pid=1)
        done.poll.return_value = 0
        with mock.patch.object(cr.subprocess, "run") as run:
            cr._close_launched_chrome(None)
            cr._close_launched_chrome(done)
        run.assert_not_called()
        live = mock.Mock(pid=77)
        live.poll.return_value = None
        with mock.patch.object(cr.subprocess, "run") as run, mock.patch.object(cr.os, "name", "nt"):
            cr._close_launched_chrome(live)
        self.assertEqual(run.call_args[0][0], ["taskkill", "/PID", "77", "/T", "/F"])

    def test_hidden_session_is_session_zero(self):
        with mock.patch.object(cr, "_session_id", return_value=0):
            self.assertTrue(cr._hidden_session())
        for sid in (1, None):
            with mock.patch.object(cr, "_session_id", return_value=sid):
                self.assertFalse(cr._hidden_session())

    def test_this_process_session_is_readable_on_windows(self):
        sid = cr._session_id()
        if cr.os.name == "nt":
            self.assertIsInstance(sid, int)
        else:
            self.assertIsNone(sid)


class TestNotifyOnFailure(unittest.TestCase):
    def test_headed_failure_notifies_and_returns_1(self):
        calls = []
        orig_argv = sys.argv
        sys.argv = ["chaikin_reauth.py", "--force"]
        try:
            with mock.patch.object(cr.pg, "_load_session_from_file", return_value={}), \
                 mock.patch.object(cr, "_backup_session", lambda: None), \
                 mock.patch.object(cr.pg, "_login_via_browser",
                                   side_effect=RuntimeError("turnstile 600010")), \
                 mock.patch.object(cr, "_notify_manual_reauth",
                                   side_effect=lambda reason: calls.append(reason)):
                rc = cr.main()
        finally:
            sys.argv = orig_argv
        self.assertEqual(rc, 1)
        self.assertEqual(len(calls), 1)


class TestNotifyDays(unittest.TestCase):
    """Runway-watch (--notify-days): browser-free, throttled daily nudge before expiry."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_state = cr._NOTIFY_STATE
        cr._NOTIFY_STATE = os.path.join(self.tmp, "notify.json")

    def tearDown(self):
        cr._NOTIFY_STATE = self._orig_state
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, days_runway, threshold, sent):
        exp = (datetime.datetime.now(tz=datetime.timezone.utc)
               + datetime.timedelta(days=days_runway))
        session = {"jwttoken": _make_jwt({"exp": int(exp.timestamp())}),
                   "jsessionid": "x", "uuid": "u@e.com"}
        orig_argv = sys.argv
        sys.argv = ["chaikin_reauth.py", "--notify-days", str(threshold)]
        try:
            with mock.patch.object(cr.pg, "_load_session_from_file", return_value=session), \
                 mock.patch.object(cr.pg, "_probe_session", return_value="valid"), \
                 mock.patch.object(cr, "send_email",
                                   side_effect=lambda **kw: sent.append(kw)), \
                 mock.patch.object(cr.pg, "_login_via_browser",
                                   side_effect=AssertionError("must NOT launch a browser")):
                rc = cr.main()
        finally:
            sys.argv = orig_argv
        return rc

    def test_emails_when_below_threshold(self):
        sent = []
        rc = self._run(days_runway=1.0, threshold=2.5, sent=sent)
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)

    def test_no_email_when_above_threshold(self):
        sent = []
        rc = self._run(days_runway=5.0, threshold=2.5, sent=sent)
        self.assertEqual(rc, 0)
        self.assertEqual(sent, [])

    def test_throttled_across_two_runs(self):
        sent = []
        self._run(days_runway=1.0, threshold=2.5, sent=sent)
        self._run(days_runway=1.0, threshold=2.5, sent=sent)  # second run within 20h
        self.assertEqual(len(sent), 1)  # only one email despite two below-threshold runs

    def test_send_failure_does_not_burn_throttle(self):
        # A transient SMTP failure must NOT stamp the throttle — the reminder is retried next run.
        exp = (datetime.datetime.now(tz=datetime.timezone.utc)
               + datetime.timedelta(days=1.0))
        session = {"jwttoken": _make_jwt({"exp": int(exp.timestamp())}),
                   "jsessionid": "x", "uuid": "u@e.com"}
        orig_argv = sys.argv
        sys.argv = ["chaikin_reauth.py", "--notify-days", "2.5"]
        try:
            # First run: send raises (transient SMTP failure) — window must stay open.
            with mock.patch.object(cr.pg, "_load_session_from_file", return_value=session), \
                 mock.patch.object(cr.pg, "_probe_session", return_value="valid"), \
                 mock.patch.object(cr, "send_email",
                                   side_effect=OSError("smtp down")), \
                 mock.patch.object(cr.pg, "_login_via_browser",
                                   side_effect=AssertionError("must NOT launch a browser")):
                self.assertEqual(cr.main(), 0)
            self.assertFalse(cr._email_throttled("runway_low", 20.0),
                             "a failed send must not stamp the throttle")
            # Second run: send succeeds — the reminder that the failure would have burned goes out.
            sent = []
            self._run(days_runway=1.0, threshold=2.5, sent=sent)
            self.assertEqual(len(sent), 1)
        finally:
            sys.argv = orig_argv


_PT = cr.pytz.timezone("America/Los_Angeles")
_UTC = datetime.timezone.utc


def _pt(y, m, d, hh=8, mm=0):
    return _PT.localize(datetime.datetime(y, m, d, hh, mm))


class TestWeekdayRefreshDue(unittest.TestCase):
    """The 7-day token kept expiring on Sunday evening; the Sunday reauth failed with no working day
    left (PROD 11-08). Refresh on a weekday when the token would not outlive the next weekday run
    plus a day; at the weekend only when it dies before Monday's run (PROD review 11-09)."""

    EXP_1109 = datetime.datetime(2026, 11, 9, 1, 44, 50, tzinfo=_UTC)     # Sun 11-08 17:44 PT
    EXP_1116 = datetime.datetime(2026, 11, 16, 14, 35, 43, tzinfo=_UTC)   # Mon 11-16 06:35 PT

    def test_friday_refreshes_a_token_that_dies_over_the_weekend(self):
        self.assertTrue(cr.weekday_refresh_due(self.EXP_1109, _pt(2026, 11, 6)))
        self.assertTrue(cr.weekday_refresh_due(self.EXP_1116, _pt(2026, 11, 13)))

    def test_thursday_waits_when_friday_still_has_a_day(self):
        self.assertFalse(cr.weekday_refresh_due(self.EXP_1109, _pt(2026, 11, 5)))
        self.assertFalse(cr.weekday_refresh_due(self.EXP_1116, _pt(2026, 11, 12)))

    def test_the_one_day_margin_leaves_a_working_day_to_retry(self):
        wed_0700 = _pt(2026, 11, 11, 7, 0).astimezone(_UTC)
        self.assertTrue(cr.weekday_refresh_due(wed_0700, _pt(2026, 11, 9)))    # Mon: Tue is the retry
        self.assertFalse(cr.weekday_refresh_due(_pt(2026, 11, 11, 9, 0).astimezone(_UTC), _pt(2026, 11, 9)))

    def test_midweek_with_plenty_of_runway_waits(self):
        self.assertFalse(cr.weekday_refresh_due(self.EXP_1116, _pt(2026, 11, 9)))

    def test_weekend_only_as_a_last_resort(self):
        self.assertTrue(cr.weekday_refresh_due(self.EXP_1116, _pt(2026, 11, 14)))     # dies Mon 06:35
        later = datetime.datetime(2026, 11, 17, 18, 0, tzinfo=_UTC)                    # Tue 10:00 PT
        self.assertFalse(cr.weekday_refresh_due(later, _pt(2026, 11, 14)))
        # Dies Monday noon: Monday 08:00 can still renew it, so the weekend does not open a browser.
        mon_noon = _pt(2026, 11, 16, 12, 0).astimezone(_UTC)
        self.assertFalse(cr.weekday_refresh_due(mon_noon, _pt(2026, 11, 14)))

    def test_expired_or_unknown_is_always_due(self):
        self.assertTrue(cr.weekday_refresh_due(self.EXP_1109, _pt(2026, 11, 9)))
        self.assertTrue(cr.weekday_refresh_due(None, _pt(2026, 11, 10)))


class TestWeekdayAwareMain(unittest.TestCase):
    def _run(self, now, exp):
        orig_argv = sys.argv
        sys.argv = ["chaikin_reauth.py", "--weekday-aware"]
        try:
            with mock.patch.object(cr.pg, "_load_session_from_file", return_value={"jwttoken": "x"}), \
                 mock.patch.object(cr, "_decode_exp", return_value=exp), \
                 mock.patch.object(cr.pg, "_probe_session", return_value="valid"), \
                 mock.patch.object(cr, "_now_local", return_value=now), \
                 mock.patch.object(cr, "_backup_session", lambda: None), \
                 mock.patch.object(cr.pg, "_login_via_browser", return_value={}) as login, \
                 mock.patch.object(cr, "_notify_manual_reauth"):
                cr.main()
        finally:
            sys.argv = orig_argv
        return login

    def test_not_due_opens_no_browser(self):
        self._run(_pt(2026, 11, 12), TestWeekdayRefreshDue.EXP_1116).assert_not_called()

    def test_due_runs_the_headed_login(self):
        # Headed, and it waits --login-timeout (default 600 s) for the person to click Login, telling
        # them first (PROD 2026-11-24: the form was filled, the 60 s wait ran out before the click).
        self._run(_pt(2026, 11, 13), TestWeekdayRefreshDue.EXP_1116).assert_called_once_with(
            headless=False, human_wait_s=600, on_waiting=cr._notify_login_waiting)


class TestReminderNamesTheDeadline(unittest.TestCase):
    def test_runway_watch_subject_names_the_expiry(self):
        orig_argv = sys.argv
        sys.argv = ["chaikin_reauth.py", "--notify-days", "2.5"]
        exp = TestWeekdayRefreshDue.EXP_1116
        now = datetime.datetime(2026, 11, 14, 15, 0, tzinfo=_UTC)
        try:
            with mock.patch.object(cr.pg, "_load_session_from_file", return_value={"jwttoken": "x"}), \
                 mock.patch.object(cr, "_decode_exp", return_value=exp), \
                 mock.patch.object(cr.pg, "_probe_session", return_value="valid"), \
                 mock.patch.object(cr, "_now_utc", return_value=now), \
                 mock.patch.object(cr, "_email_throttled", return_value=False), \
                 mock.patch.object(cr, "_stamp_email_sent"), \
                 mock.patch.object(cr, "send_email") as send:
                cr.main()
        finally:
            sys.argv = orig_argv
        self.assertIn("Mon 11-16 06:35 PT", send.call_args.kwargs["subject"])


if __name__ == "__main__":
    unittest.main()
