#!/usr/bin/env python3
"""Process-tree memory sampling and budget enforcement."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import memory_watch


class MemoryWatchBudgetTests(unittest.TestCase):
    @staticmethod
    def measure(sample: int):
        with (patch.object(memory_watch, "os", SimpleNamespace(name="posix")),
              patch.object(Path, "is_dir", return_value=True),
              patch.object(memory_watch, "tree_rss_kb", side_effect=[sample, 0]),
              patch.object(subprocess, "Popen") as start,
              patch.object(memory_watch, "terminate_process_tree") as stop,
              patch.object(time, "sleep") as pause):
            process = start.return_value
            process.poll.side_effect = [None, 0]
            process.wait.return_value = 0
            report = memory_watch.run_measured(
                ["mock"], cwd=Path("."), label="mock", budget_kb=128, sample_interval_s=1,
            )
        return report, process, stop, pause

    def test_markdown_failure_prevents_publication_of_json(self):
        with (patch.object(memory_watch, "run_measured", return_value={"returncode": 1}),
              patch.object(memory_watch, "write_markdown", side_effect=OSError("write failed")),
              patch.object(memory_watch, "write_json_atomic") as publish,
              self.assertRaisesRegex(OSError, "write failed")):
            memory_watch.main(["--markdown", "report.md", "--json", "report.json", "--", "mock"])
        publish.assert_not_called()

    def test_only_a_new_child_peak_can_raise_the_sampled_peak(self):
        for before, after, expected, status in (
            (0, 256, 256, "fail"),
            (192, 256, 256, "fail"),
            (256, 256, 64, "pass"),
            (0, 32, 64, "pass"),
        ):
            with (self.subTest(before=before, after=after),
                  patch.object(memory_watch.platform, "system", return_value="Linux"),
                  patch.object(memory_watch, "resource_mod") as resource):
                resource.getrusage.side_effect = [SimpleNamespace(ru_maxrss=value) for value in (before, after)]
                report, _, stop, _ = self.measure(64)
                self.assertEqual(report["peak_rss_kb"], expected)
                self.assertEqual(report["budget_status"], status)
                self.assertEqual(report["measurement"]["rusage_children_delta_kb"], after - before)
                self.assertFalse(report["measurement"]["terminated_for_budget"])
                stop.assert_not_called()

    def test_budget_requires_a_positive_reading_and_stops_at_first_excess(self):
        for sample, status, stopped in ((0, "fail", False), (128, "pass", False), (129, "fail", True)):
            with self.subTest(sample=sample), patch.object(memory_watch, "resource_mod", None):
                report, process, stop, pause = self.measure(sample)
                self.assertEqual(report["budget_status"], status)
                self.assertEqual(report["measurement"]["terminated_for_budget"], stopped)
                if stopped:
                    stop.assert_called_once_with(process)
                    pause.assert_not_called()
                else:
                    stop.assert_not_called()


@unittest.skipUnless(os.name == "nt", "Windows process counters required")
class WindowsMemoryTests(unittest.TestCase):
    def test_repeated_reads_reuse_bindings(self):
        import ctypes

        with patch.object(ctypes, "WinDLL", wraps=ctypes.WinDLL) as load:
            for _ in range(2):
                self.assertGreater(memory_watch.read_rss_kb_win(os.getpid()), 0)
                self.assertGreater(memory_watch.process_create_time_win(os.getpid()), 0)
                self.assertIn(os.getpid(), memory_watch.proc_parent_map_win())
            load.assert_not_called()

    def test_peak_survives_exit_before_first_sample(self):
        command = [sys.executable, "-B", "-S", "-c", "pass"]
        with subprocess.Popen(command) as process:
            self.assertEqual(process.wait(timeout=5), 0)
            with (patch.object(subprocess, "Popen", return_value=process),
                  patch.object(memory_watch, "tree_rss_kb", return_value=0)):
                report = memory_watch.run_measured(
                    command, cwd=Path("."), label="short", budget_kb=1, sample_interval_s=1,
                )
            self.assertGreater(report["peak_rss_kb"], 1)
            self.assertEqual(report["budget_status"], "fail")
            self.assertFalse(report["measurement"]["terminated_for_budget"])


@unittest.skipUnless(os.name == "posix" and Path("/proc").is_dir(), "Linux process inventory required")
class MemoryWatchTerminationTests(unittest.TestCase):
    def test_nested_session_is_terminated_with_measured_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "child.pid"
            child = ("import os,time; from pathlib import Path; "
                     f"p=Path({str(marker)!r}); temporary=p.with_suffix('.tmp'); "
                     "temporary.write_text(str(os.getpid())); temporary.replace(p); time.sleep(60)")
            parent = ("import subprocess,sys,time; "
                      f"subprocess.Popen([sys.executable,'-c',{child!r}],start_new_session=True); "
                      "time.sleep(60)")
            process = subprocess.Popen([sys.executable, "-c", parent], start_new_session=True)
            child_pid = None
            try:
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(marker.exists(), "nested child did not start")
                child_pid = int(marker.read_text())
                self.assertIn(child_pid, memory_watch.process_tree(process.pid))
                self.assertNotEqual(os.getpgid(child_pid), os.getpgid(process.pid))
                memory_watch.terminate_process_tree(process)
                process.wait(timeout=5)
                status = Path("/proc") / str(child_pid) / "stat"
                deadline = time.monotonic() + 5
                while status.exists() and time.monotonic() < deadline:
                    try:
                        state = status.read_text().split(") ", 1)[1].split()[0]
                    except FileNotFoundError:
                        break
                    if state == "Z":
                        break
                    time.sleep(0.01)
                else:
                    if status.exists():
                        self.fail("measured descendant survived in its separate session")
            finally:
                for pid in (child_pid, process.pid):
                    if pid is not None:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
