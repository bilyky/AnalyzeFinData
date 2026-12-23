"""The pre-flight Chrome sweep kills only Playwright-launched Chrome, never the CDP renewal window.

PROD 2026-12-17: the owner reported Chrome windows closing. The sweep killed every chrome.exe whose
command line had "remote-debugging-port", which is also the Chrome a person opens for the Chaikin
CDP renewal (scripts/monitoring/chaikin_reauth.py). Killing that browser process closes all its
windows. A pre-flight ran at 01:34, two minutes after that renewal attached at 01:32 (PROD review 2026-12-17).
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "diagnostics"))
import preflight_validator as pv

CHROME = r'"C:\Program Files\Google\Chrome\Application\chrome.exe"'
CDP_RENEWAL = {"ProcessId": 101, "CommandLine":
               CHROME + r" --remote-debugging-port=9222 --user-data-dir=C:\x\Data\chaikin_chrome_profile https://members.chaikinanalytics.com/login"}
PLAYWRIGHT = {"ProcessId": 202, "CommandLine":
              CHROME + r" --disable-blink-features=AutomationControlled --remote-debugging-pipe --user-data-dir=C:\x\Data\etrade_chrome_profile"}
PLAYWRIGHT_PIPE_ONLY = {"ProcessId": 303, "CommandLine":
                        r"C:\Users\u\AppData\Local\ms-playwright\chromium-1223\chrome-win64\chrome.exe --remote-debugging-pipe --no-startup-window"}
PERSONAL = {"ProcessId": 404, "CommandLine": CHROME}
RENDERER = {"ProcessId": 505, "CommandLine": CHROME + " --type=renderer"}


class AutomationChromePidsTest(unittest.TestCase):
    def test_cdp_renewal_chrome_is_kept(self):
        self.assertEqual(pv._automation_chrome_pids([CDP_RENEWAL]), [])

    def test_personal_chrome_is_kept(self):
        self.assertEqual(pv._automation_chrome_pids([PERSONAL, RENDERER]), [])

    def test_playwright_chrome_is_killed(self):
        self.assertEqual(pv._automation_chrome_pids(
            [CDP_RENEWAL, PLAYWRIGHT, PLAYWRIGHT_PIPE_ONLY, PERSONAL, {"CommandLine": None}]), [202, 303])

    def test_sweep_taskkills_only_playwright(self):
        import json
        snap = json.dumps([CDP_RENEWAL, PLAYWRIGHT, PERSONAL])

        def run(cmd, **_kw):
            out = snap if any("chrome.exe" in str(c) for c in cmd) and cmd[0] == "powershell.exe" else ""
            return mock.Mock(returncode=0, stdout=out, stderr="")

        with mock.patch.object(pv.sys, "platform", "win32"), \
             mock.patch.object(pv.subprocess, "run", side_effect=run) as r:
            pv.purge_browser_zombies()
        killed = [c.args[0][-1] for c in r.call_args_list
                  if c.args[0][:3] == ["taskkill", "/F", "/PID"]]
        self.assertEqual(killed, ["202"])


if __name__ == "__main__":
    unittest.main()
