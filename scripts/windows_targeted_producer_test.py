"""Check Windows producer scheduling without building a compiler."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ci_gate
import windows_targeted_producer as producer
from local_scheduler import JOBS_ENV, MEMORY_ENV

ARGUMENTS = ["producer.exe", "--compiler", "_build/c/ouro1"]


class ProducerTests(unittest.TestCase):
    def setUp(self):
        self.err = io.StringIO()
        self.enterContext(redirect_stderr(self.err))
        self.enterContext(patch.dict(os.environ, {"CC": "gcc", "OURO_FRONTEND_JOBS": "4"}, clear=True))
        self.enterContext(patch("local_scheduler.cpu_capacity", return_value=4))
        self.direct = self.enterContext(patch.object(producer.subprocess, "run"))
        self.launch = self.enterContext(patch.object(producer.subprocess, "Popen"))
        self.process = self.launch.return_value
        self.process.returncode = 0
        self.process.poll.return_value = 0
        self.jobs = Mock()
        self.job = self.jobs.return_value
        self.job.name = "producer-job"
        self.job.memory.return_value = (False, 3189.5)
        self.enterContext(patch.dict(sys.modules, {"ourosmith.windows_job": SimpleNamespace(Job=self.jobs)}))

    def test_incomplete_allocation_uses_the_serial_command(self):
        self.direct.return_value = subprocess.CompletedProcess([], 17)
        for allocation in ({}, {JOBS_ENV: "4"}, {MEMORY_ENV: "12582"}):
            with self.subTest(allocation=allocation), patch.dict(os.environ, allocation):
                self.assertEqual(producer.main(ARGUMENTS), 17)
                args, options = self.direct.call_args
                self.assertEqual(args[0][-2:], ["--jobs", "1"])
                self.assertEqual(options["env"][JOBS_ENV], "1")
                self.assertEqual(options["env"].get(MEMORY_ENV), allocation.get(MEMORY_ENV))
                self.assertNotIn("stdout", options)
                self.assertNotIn("stderr", options)
        self.launch.assert_not_called()
        self.jobs.assert_not_called()

    def test_hosted_allocation_inherits_live_output_and_applies_the_job_limit(self):
        os.environ.update({JOBS_ENV: "4", MEMORY_ENV: "3584"})
        self.assertEqual(producer.main(ARGUMENTS), 0)
        self.direct.assert_not_called()
        self.jobs.assert_called_once_with(3584)
        self.job.close.assert_called_once_with()
        self.job.terminate.assert_not_called()
        self.process.wait.assert_called_once_with(timeout=producer.WINDOWS_JOB_TIMEOUT_S)
        args, options = self.launch.call_args
        self.assertEqual(args[0], [getattr(sys, "_base_executable", sys.executable), "-I", "-B", "-S",
                                   str(producer.ROOT / "scripts/ourosmith/exec_child.py"), self.job.name,
                                   sys.executable, "-u", str(producer.ROOT / "scripts/native_tool_build.py"),
                                   "tools/native_build.ouro", *ARGUMENTS, "--jobs", "4"])
        self.assertNotIn("stdout", options)
        self.assertNotIn("stderr", options)
        self.assertEqual(options["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        env = options["env"]
        self.assertEqual(env[JOBS_ENV], "4")
        self.assertEqual(env[MEMORY_ENV], "3584")
        self.assertEqual(env["CC"], "gcc")
        for name in ("OURO_JOBS", "OURO_FRONTEND_JOBS", "RAYON_NUM_THREADS"):
            self.assertEqual(env[name], "1")
        self.assertIn("requested_c_workers=4 job_memory_mib=3584", self.err.getvalue())
        self.assertIn("peak_job_commit_mib=3189.500", self.err.getvalue())

    def test_hosted_failures_stay_nonzero(self):
        os.environ.update({JOBS_ENV: "1", MEMORY_ENV: "3072"})
        for status, returncode, expected in (("nonzero", 17, 17), ("memory", 0, 1), ("nonzero", 125, 125)):
            with self.subTest(status=status):
                self.job.memory.return_value = (status == "memory", 2048.0)
                self.process.returncode = returncode
                self.process.poll.return_value = returncode
                self.assertEqual(producer.main(ARGUMENTS), expected)
                self.assertIn(f"status={status} returncode={returncode}", self.err.getvalue())
        self.direct.assert_not_called()

    def test_timeout_also_stops_a_launcher_that_has_not_joined(self):
        os.environ.update({JOBS_ENV: "1", MEMORY_ENV: "3072"})
        self.process.wait.side_effect = [subprocess.TimeoutExpired(ARGUMENTS, producer.WINDOWS_JOB_TIMEOUT_S), 1]
        self.process.poll.return_value = None
        self.process.returncode = 1
        self.assertEqual(producer.main(ARGUMENTS), 1)
        self.job.terminate.assert_called_once_with()
        self.process.kill.assert_called_once_with()
        self.process.wait.assert_called_with(timeout=10)
        self.job.close.assert_called_once_with()
        self.assertIn("status=timeout returncode=1", self.err.getvalue())

    def test_interrupt_stops_the_job_and_closes_its_handle(self):
        os.environ.update({JOBS_ENV: "1", MEMORY_ENV: "3072"})
        self.process.wait.side_effect = [KeyboardInterrupt, 1]
        self.process.poll.side_effect = [None, 1]
        with self.assertRaises(KeyboardInterrupt):
            producer.main(ARGUMENTS)
        self.job.terminate.assert_called_once_with()
        self.process.kill.assert_not_called()
        self.process.wait.assert_called_with(timeout=10)
        self.job.close.assert_called_once_with()

    def test_invalid_full_allocation_fails_before_launch(self):
        os.environ.update({JOBS_ENV: "4", MEMORY_ENV: "0"})
        self.assertEqual(producer.main(ARGUMENTS), 1)
        self.assertIn(f"{MEMORY_ENV} must be a positive integer", self.err.getvalue())
        self.direct.assert_not_called()
        self.launch.assert_not_called()
        self.jobs.assert_not_called()


class ProducerRoutingTests(unittest.TestCase):
    def test_producer_build_precedes_the_serial_runtime_allocation(self):
        shell = (producer.ROOT / "scripts/windows_targeted.sh").read_text(encoding="utf-8")
        build = shell.index('"$PYTHON" scripts/windows_targeted_producer.py')
        serial = shell.index("export OURO_SCHEDULER_JOBS=1 OURO_JOBS=1 OURO_FRONTEND_JOBS=1 RAYON_NUM_THREADS=1")
        runtime = shell.index('"$producer" tests/native_managed/source_binary64.ouro')
        self.assertLess(build, serial)
        self.assertLess(serial, runtime)

    def test_kernel_images_are_inspected_with_the_windows_producer(self):
        shell = (producer.ROOT / "scripts/windows_targeted.sh").read_text(encoding="utf-8")
        self.assertIn('"$PYTHON" scripts/windows_kernel_artifact.py --producer "$producer"', shell)
        for path in ("scripts/windows_kernel_artifact.py", "tests/native_kernel/entry.ouro"):
            with self.subTest(path=path):
                self.assertTrue(ci_gate.hosted_pr_selection([path]).windows)

    def test_producer_sources_select_windows_without_expanding_other_paths(self):
        for path in ("scripts/windows_targeted_producer.py", "scripts/windows_targeted_producer_test.py"):
            with self.subTest(path=path):
                selection = ci_gate.hosted_pr_selection([path])
                self.assertTrue(selection.windows)
                self.assertFalse(selection.expanded)
                self.assertIn("ci-runner-selftest", selection.gates)


if __name__ == "__main__":
    unittest.main()
