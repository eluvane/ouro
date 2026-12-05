"""Check Windows producer scheduling without building a compiler."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import ci_gate
import windows_targeted_producer as producer
from local_scheduler import JOBS_ENV, MEMORY_ENV
from ourosmith.limits import RunBytesResult

ARGUMENTS = ["producer.exe", "--compiler", "_build/c/ouro1"]


class ProducerTests(unittest.TestCase):
    def setUp(self):
        self.out = io.BytesIO()
        self.err = io.BytesIO()
        self.enterContext(redirect_stdout(io.TextIOWrapper(self.out, write_through=True)))
        self.enterContext(redirect_stderr(io.TextIOWrapper(self.err, write_through=True)))
        self.enterContext(patch.dict(os.environ, {"CC": "gcc", "OURO_FRONTEND_JOBS": "4"}, clear=True))
        self.enterContext(patch("local_scheduler.cpu_capacity", return_value=4))
        self.direct = self.enterContext(patch.object(producer.subprocess, "run"))
        self.limited = self.enterContext(patch.object(producer, "run_limited_bytes"))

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
        self.limited.assert_not_called()

    def test_hosted_allocation_preserves_the_memory_cap_and_output(self):
        os.environ.update({JOBS_ENV: "4", MEMORY_ENV: "3584"})
        self.limited.return_value = RunBytesResult("ok", 0, b"out\r\n\xff", b"err\r\n\xfe\n", 2.0, 3189.5)
        self.assertEqual(producer.main(ARGUMENTS), 0)
        self.direct.assert_not_called()
        args, options = self.limited.call_args
        self.assertEqual(args[0], [sys.executable, str(producer.ROOT / "scripts/native_tool_build.py"),
                                   "tools/native_build.ouro", *ARGUMENTS, "--jobs", "4"])
        env = options["env"]
        self.assertEqual(env[JOBS_ENV], "4")
        self.assertEqual(env[MEMORY_ENV], "3584")
        self.assertEqual(env["CC"], "gcc")
        for name in ("OURO_JOBS", "OURO_FRONTEND_JOBS", "RAYON_NUM_THREADS"):
            self.assertEqual(env[name], "1")
        self.assertEqual(options["memory_mb"], 3584)
        self.assertEqual(options["timeout_s"], producer.WINDOWS_JOB_TIMEOUT_S)
        self.assertEqual(self.out.getvalue(), b"out\r\n\xff")
        self.assertIn(b"requested_c_workers=4 job_memory_mib=3584", self.err.getvalue())
        self.assertIn(b"err\r\n\xfe\n", self.err.getvalue())
        self.assertIn(b"peak_job_commit_mib=3189.500", self.err.getvalue())

    def test_hosted_failures_stay_nonzero(self):
        os.environ.update({JOBS_ENV: "1", MEMORY_ENV: "3072"})
        for status, returncode, expected in (("ok", 17, 17), ("timeout", None, 1),
                                             ("memory", 0, 1), ("spawn-error", 125, 125)):
            with self.subTest(status=status):
                self.limited.return_value = RunBytesResult(status, returncode, b"producer\r\n", b"failed\xff\n", 1.0, 2048.0)
                self.assertEqual(producer.main(ARGUMENTS), expected)
                self.assertTrue(self.out.getvalue().endswith(b"producer\r\n"))
                self.assertIn(b"failed\xff\n", self.err.getvalue())
                self.assertIn(f"status={status} returncode={returncode}".encode(), self.err.getvalue())
        self.direct.assert_not_called()

    def test_invalid_full_allocation_fails_before_launch(self):
        os.environ.update({JOBS_ENV: "4", MEMORY_ENV: "0"})
        self.assertEqual(producer.main(ARGUMENTS), 1)
        self.assertIn(f"{MEMORY_ENV} must be a positive integer".encode(), self.err.getvalue())
        self.direct.assert_not_called()
        self.limited.assert_not_called()


class ProducerRoutingTests(unittest.TestCase):
    def test_producer_build_precedes_the_serial_runtime_allocation(self):
        shell = (producer.ROOT / "scripts/windows_targeted.sh").read_text(encoding="utf-8")
        build = shell.index('"$PYTHON" scripts/windows_targeted_producer.py')
        serial = shell.index("export OURO_SCHEDULER_JOBS=1 OURO_JOBS=1 OURO_FRONTEND_JOBS=1 RAYON_NUM_THREADS=1")
        runtime = shell.index('"$producer" tests/native_managed/source_binary64.ouro')
        self.assertLess(build, serial)
        self.assertLess(serial, runtime)

    def test_producer_sources_select_windows_without_expanding_other_paths(self):
        for path in ("scripts/windows_targeted_producer.py", "scripts/windows_targeted_producer_test.py"):
            with self.subTest(path=path):
                selection = ci_gate.hosted_pr_selection([path])
                self.assertTrue(selection.windows)
                self.assertFalse(selection.expanded)
                self.assertIn("ci-runner-selftest", selection.gates)


if __name__ == "__main__":
    unittest.main()
