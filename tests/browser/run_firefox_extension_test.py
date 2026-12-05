#!/usr/bin/env python3
"""Test Firefox workspace cleanup without launching a browser."""

from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock, patch

import run_firefox_extension as firefox


def locked_file(winerror):
    error = PermissionError("profile/cert9.db")
    error.winerror = winerror
    return error


class FirefoxWorkspaceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(firefox, "ROOT", root))
        self.diagnostics = self.enterContext(redirect_stderr(StringIO()))

    def test_retries_sharing_and_lock_violations(self):
        remove = firefox.shutil.rmtree
        errors = [locked_file(32), locked_file(33)]

        def cleanup(work):
            if errors:
                raise errors.pop(0)
            remove(work)

        with (patch.object(firefox.shutil, "rmtree", side_effect=cleanup) as remove_tree,
              patch.object(firefox.time, "sleep") as delay,
              firefox.temporary_firefox_workspace("test-") as work):
            (work / "profile").mkdir()
        self.assertFalse(work.exists())
        self.assertEqual(remove_tree.call_count, 3)
        self.assertEqual(delay.call_count, 2)
        self.assertEqual(self.diagnostics.getvalue().count("FIREFOX_CLEANUP_RETRY"), 1)

    def test_persistent_lock_fails_when_the_retry_window_ends(self):
        lock = locked_file(32)
        with (patch.object(firefox.shutil, "rmtree", side_effect=lock) as remove_tree,
              patch.object(firefox.time, "monotonic", side_effect=[0, 0, firefox.PROFILE_CLEANUP_SECONDS]),
              patch.object(firefox.time, "sleep") as delay,
              self.assertRaises(PermissionError) as raised,
              firefox.temporary_firefox_workspace("test-") as work):
            self.assertTrue(work.is_dir())
        self.assertIs(raised.exception, lock)
        self.assertEqual(remove_tree.call_count, 2)
        delay.assert_called_once()

    def test_access_denial_does_not_retry_or_override_a_browser_error(self):
        denial = locked_file(5)
        browser_error = RuntimeError("browser probe failed")
        with (patch.object(firefox.shutil, "rmtree", side_effect=denial) as remove_tree,
              patch.object(firefox.time, "sleep") as delay):
            with self.assertRaises(PermissionError) as raised, firefox.temporary_firefox_workspace("test-") as work:
                self.assertTrue(work.is_dir())
            self.assertIs(raised.exception, denial)
            with self.assertRaises(RuntimeError) as raised, firefox.temporary_firefox_workspace("test-"):
                raise browser_error
        self.assertIs(raised.exception, browser_error)
        self.assertEqual(remove_tree.call_count, 2)
        delay.assert_not_called()
        self.assertIn("FIREFOX_CLEANUP_FAIL: profile/cert9.db", self.diagnostics.getvalue())

    def test_rejects_a_replaced_workspace_before_deletion(self):
        with (patch.object(firefox.os.path, "samestat", return_value=False),
              patch.object(firefox.shutil, "rmtree") as remove_tree,
              self.assertRaisesRegex(ValueError, "Firefox temporary workspace path changed"),
              firefox.temporary_firefox_workspace("test-") as work):
            self.assertTrue(work.is_dir())
        remove_tree.assert_not_called()


class FirefoxShutdownTests(unittest.TestCase):
    def test_reports_one_log_tail_and_preserves_the_primary_failure(self):
        shutdown_error = RuntimeError("Firefox shutdown timed out")
        page_error = RuntimeError("page probe failed")

        def start_browser(_command, *, stdout, **_options):
            stdout.write(b"old diagnostic\n" + b"x" * 4000 + b"\npage diagnostic\n")
            stdout.flush()
            return Mock(log=stdout)

        def finish(process, _child, **_options):
            process.log.write(b"shutdown diagnostic\n")
            process.log.flush()
            raise shutdown_error

        for primary in (shutdown_error, page_error):
            with self.subTest(primary=primary):
                reserve = MagicMock()
                reserve.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 1234)
                with (TemporaryDirectory() as temporary, redirect_stderr(StringIO()) as diagnostic,
                      patch.object(firefox.socket, "socket", return_value=reserve),
                      patch.object(firefox.subprocess, "Popen", side_effect=start_browser),
                      patch.object(firefox, "wait_for", return_value=MagicMock()),
                      patch.object(firefox, "Marionette"),
                      patch.object(firefox, "check_page", side_effect=page_error if primary is page_error else None),
                      patch.object(firefox, "finish_firefox", side_effect=finish),
                      self.assertRaises(RuntimeError) as raised):
                    work = Path(temporary)
                    firefox.launch(sys.executable, work, work / "fixture.xpi", firefox.POPUP)
                self.assertIs(raised.exception, primary)
                self.assertNotIn("old diagnostic", diagnostic.getvalue())
                self.assertEqual(diagnostic.getvalue().count("page diagnostic"), 1)
                self.assertEqual(diagnostic.getvalue().count("shutdown diagnostic"), 1)
                self.assertEqual(diagnostic.getvalue().count("FIREFOX_SHUTDOWN_FAIL"), int(primary is page_error))

    def test_rejects_a_process_outside_the_launcher_and_closes_its_handle(self):
        api = Mock(SYNCHRONIZE=0x00100000)
        with (patch.dict(sys.modules, {"_winapi": api}), patch.object(firefox, "_win_parent_pid", return_value=999),
              self.assertRaisesRegex(RuntimeError, "expected a child of launcher PID 222")):
            firefox.WindowsFirefoxChild(123, 222)
        api.CloseHandle.assert_called_once_with(api.OpenProcess.return_value)
        api.TerminateProcess.assert_not_called()

    def test_already_exited_child_is_not_terminated(self):
        api = Mock(SYNCHRONIZE=0x00100000, WAIT_OBJECT_0=0, WAIT_TIMEOUT=258)
        api.WaitForSingleObject.return_value = api.WAIT_OBJECT_0
        with patch.dict(sys.modules, {"_winapi": api}), patch.object(firefox, "_win_parent_pid", return_value=222):
            child = firefox.WindowsFirefoxChild(123, 222)
        self.addCleanup(child.close)
        child.terminate()
        api.TerminateProcess.assert_not_called()

    def test_forced_shutdown_remains_a_failure(self):
        child, launcher = Mock(), Mock()
        child.wait.side_effect = [subprocess.TimeoutExpired("Firefox", 5), 1]
        launcher.poll.return_value = None
        with self.assertRaisesRegex(RuntimeError, "Firefox did not shut down within 5 seconds"):
            firefox.finish_firefox(launcher, child)
        child.terminate.assert_called_once()
        launcher.terminate.assert_called_once()

    def test_child_termination_error_does_not_hide_a_later_wait_failure(self):
        child, launcher = Mock(pid=123), Mock(pid=222)
        child.wait.side_effect = [subprocess.TimeoutExpired("Gecko", 20), 0]
        child.terminate.side_effect = PermissionError("terminate access denied")
        launcher.wait.side_effect = subprocess.TimeoutExpired("Firefox launcher", 5)
        launcher.poll.return_value = None
        with self.assertRaises(RuntimeError) as raised:
            firefox.finish_firefox(launcher, child, quit_acknowledged=True)
        self.assertIn("Gecko child PID 123 wait timed out after 20 seconds", str(raised.exception))
        self.assertIn("Gecko child PID 123 terminate: terminate access denied", str(raised.exception))
        self.assertIn("launcher PID 222 wait: Command 'Firefox launcher' timed out after 5 seconds", str(raised.exception))
        self.assertIs(raised.exception.__cause__, launcher.wait.side_effect)

    def test_acknowledged_gecko_shutdown_has_its_own_grace_period(self):
        child, launcher = Mock(), Mock()
        child.wait.return_value = launcher.wait.return_value = 0
        firefox.finish_firefox(launcher, child, quit_acknowledged=True)
        child.wait.assert_called_once_with(timeout=20)
        child.terminate.assert_not_called()
        launcher.terminate.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "uses native Windows process handles")
    def test_reads_exit_status_from_an_owned_windows_process(self):
        command = [sys.executable, "-B", "-c", "import sys; sys.stdin.buffer.read(); sys.exit(7)"]
        with subprocess.Popen(command, stdin=subprocess.PIPE) as process:
            child = firefox.WindowsFirefoxChild(process.pid, os.getpid())
            try:
                process.stdin.close()
                self.assertEqual(child.wait(timeout=5), 7)
            finally:
                child.close()


if __name__ == "__main__":
    unittest.main()
