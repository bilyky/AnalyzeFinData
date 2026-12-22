"""The nightly backup copies the core state files first, then the full Data/ tree.

PROD 11-04 → 11-08: the full robocopy timed out every night (600 s, then 1500 s), so no state file was
backed up for five nights. The top-level files (game state, ledgers, workbook, config) are small, so
they go first with their own timeout and their own success time (PROD review 2026-11-09).
"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import watchdog


def _ok(*_a, **_k):
    return subprocess.CompletedProcess([], 1, stdout="", stderr="")


class BackupCoreFirstTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.status_file = Path(self._td.name) / "backup_status.json"
        self._patches = [
            mock.patch.object(watchdog, "BACKUP_STATUS_FILE", self.status_file),
            mock.patch.object(watchdog, "is_market_hours", return_value=False),
            mock.patch("os.path.exists", return_value=True),
            mock.patch.object(Path, "exists", return_value=True),
            mock.patch.object(Path, "mkdir"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._td.cleanup()

    def _status(self):
        return json.loads(self.status_file.read_text(encoding="utf-8"))

    def test_core_files_go_first_without_recursion(self):
        with mock.patch("subprocess.run", side_effect=_ok) as run:
            self.assertTrue(watchdog.sync_data_folder())
        core_cmd, full_cmd = run.call_args_list[0].args[0], run.call_args_list[1].args[0]
        self.assertNotIn("/E", core_cmd)
        self.assertIn(f"/MAX:{watchdog.CORE_MAX_BYTES}", core_cmd)        # archives wait for the full pass
        self.assertIn("/E", full_cmd)
        self.assertEqual(run.call_args_list[0].kwargs["timeout"], watchdog.CORE_SYNC_TIMEOUT_S)
        st = self._status()
        self.assertEqual(st["last_result"], "ok")
        self.assertIn("last_core_success", st)

    def test_full_timeout_still_records_the_core_copy(self):
        def run(cmd, **kw):
            if "/E" in cmd:
                raise subprocess.TimeoutExpired(cmd="robocopy", timeout=kw["timeout"])
            return _ok()
        with mock.patch("subprocess.run", side_effect=run), \
             self.assertLogs("aether.watchdog", level="WARNING") as logs:
            self.assertFalse(watchdog.sync_data_folder())
        st = self._status()
        self.assertEqual(st["last_result"], "timeout")
        self.assertIn("last_core_success", st)
        self.assertNotIn("last_success", st)
        self.assertTrue(any(f"{watchdog.SYNC_TIMEOUT_S}s" in m for m in logs.output), logs.output)
        self.assertFalse(any("600s" in m for m in logs.output), logs.output)

    def test_full_pass_skips_every_browser_profile(self):
        # PROD 12-07..12-16: rc=11 every night while the Chaikin CDP Chrome had its profile open.
        with mock.patch("subprocess.run", side_effect=_ok) as run:
            watchdog.sync_data_folder()
        full_cmd = run.call_args_list[1].args[0]
        xd = full_cmd[full_cmd.index("/XD") + 1:]
        for name in ("etrade_chrome_profile", "chaikin_chrome_profile", "etrade_firefox_profile"):
            self.assertIn(name, xd)

    def test_failure_logs_robocopy_error_lines_from_stdout(self):
        out = ("   2026/12/16 22:12:03 ERROR 32 (0x00000020) Copying File C:\\x\\Data\\a\\Cookies\n"
               "The process cannot access the file because it is being used by another process.\n")

        def run(cmd, **_kw):
            rc = 11 if "/E" in cmd else 1
            return subprocess.CompletedProcess(cmd, rc, stdout=out if rc == 11 else "", stderr="")
        with mock.patch("subprocess.run", side_effect=run), \
             self.assertLogs("aether.watchdog", level="ERROR") as logs:
            self.assertFalse(watchdog.sync_data_folder())
        self.assertTrue(any("rc=11" in m and "ERROR 32" in m and "Cookies" in m for m in logs.output),
                        logs.output)
        self.assertEqual(self._status()["last_result"], "error")

    def test_core_copy_failure_also_logs_robocopy_error_lines(self):
        # The core pass (game state, workbook, ledgers) failed the same way would have logged only an empty
        # stderr before (#357 review): robocopy writes its errors to stdout.
        out = "   2026/12/21 22:10:04 ERROR 32 (0x00000020) Copying File C:\\x\\Data\\ai_portfolio_game.json\n"

        def run(cmd, **_kw):
            if "/E" in cmd:
                return _ok()
            return subprocess.CompletedProcess(cmd, 8, stdout=out, stderr="")
        with mock.patch("subprocess.run", side_effect=run), \
             self.assertLogs("aether.watchdog", level="ERROR") as logs:
            watchdog.sync_data_folder()
        self.assertTrue(any("Core state copy failed (rc=8)" in m and "ERROR 32" in m
                            and "ai_portfolio_game.json" in m for m in logs.output), logs.output)
        self.assertNotIn("last_core_success", self._status())

    def test_robocopy_errors_caps_the_list(self):
        out = "\n".join(f"ERROR 32 file{i}" for i in range(8))
        msg = watchdog._robocopy_errors(out, limit=5)
        self.assertIn("file4", msg)
        self.assertNotIn("file5", msg)
        self.assertIn("(+3 more)", msg)
        self.assertEqual(watchdog._robocopy_errors(""), "")

    def test_health_message_for_a_timeout_does_not_blame_the_share(self):
        self.status_file.write_text(json.dumps({
            "last_attempt": "2026-11-08T22:10:05", "last_result": "timeout",
            "last_success": "2026-11-03T22:12:09", "last_core_success": "2026-11-08T22:10:40"}),
            encoding="utf-8")
        msgs = watchdog.check_backup_health()
        self.assertEqual(len(msgs), 1)
        self.assertNotIn("unreachable", msgs[0])
        self.assertIn("2026-11-08T22:10:40", msgs[0])


if __name__ == "__main__":
    unittest.main()
