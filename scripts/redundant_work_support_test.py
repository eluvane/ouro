"""Small subprocess probes for audit resource and cleanup guarantees."""
from __future__ import annotations

import json
import io
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import redundant_work_support as support
from redundant_work_support import run_bounded


ROOT = Path(__file__).resolve().parents[1]


def running(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat")
        if state.exists() and state.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] == "Z":
            return False
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class BoundedProcessTests(unittest.TestCase):
    def python(self, source: str, **kwargs) -> dict:
        return run_bounded([sys.executable, "-c", source], cwd=ROOT,
                           timeout_seconds=kwargs.pop("timeout_seconds", 3), **kwargs)

    def test_output_and_nonzero_exit_are_retained(self) -> None:
        result = self.python("import sys; print('output'); print('error', file=sys.stderr); sys.exit(7)")
        self.assertEqual((result["status"], result["returncode"]), ("failed", 7))
        self.assertEqual((result["stdout"], result["stderr"]), ("output\n", "error\n"))

    def test_missing_command_is_unavailable(self) -> None:
        result = run_bounded([str(ROOT / "_build/nonexistent-redundant-work-test-tool")], cwd=ROOT)
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["returncode"])

    def test_total_stdout_and_stderr_share_one_limit(self) -> None:
        result = self.python("import os; os.write(1, b'a' * 65536); os.write(2, b'b' * 65536)",
                             max_output_bytes=4096)
        self.assertEqual(result["status"], "output-limit")
        self.assertTrue(result["output_truncated"])
        self.assertLessEqual(len(result["stdout"].encode()) + len(result["stderr"].encode()), 4096)

    def test_exact_output_limit_is_not_truncation(self) -> None:
        result = self.python("import os; os.write(1, b'a' * 2048); os.write(2, b'b' * 2048)",
                             max_output_bytes=4096)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["output_truncated"])
        self.assertEqual(len(result["stdout"]) + len(result["stderr"]), 4096)

    def test_invalid_utf8_is_explicit(self) -> None:
        result = self.python("import os; os.write(1, bytes([255]))")
        self.assertEqual(result["status"], "invalid-encoding")
        self.assertEqual(result["stdout"], "\ufffd")

    def test_byte_capture_keeps_line_endings_and_nontext(self) -> None:
        result = self.python("import os; os.write(1, bytes([13, 10, 0])); os.write(2, bytes([255]))",
                             capture_bytes=True)
        self.assertEqual((result["status"], result["stdout"], result["stderr"]), ("ok", b"\r\n\0", b"\xff"))

    def test_timeout_terminates_the_command(self) -> None:
        started = time.monotonic()
        result = self.python("import time; time.sleep(30)", timeout_seconds=0.15)
        self.assertEqual(result["status"], "timeout")
        self.assertIsNotNone(result["returncode"])
        self.assertLess(time.monotonic() - started, 3)

    def test_environment_and_literal_argv(self) -> None:
        argument = "; echo never-executed $(false)"
        result = run_bounded([sys.executable, "-c", "import os,sys; print(os.environ['OURO_AUDIT_TEST']); print(os.environ['LC_ALL']); print(sys.argv[1])", argument],
                             cwd=ROOT, env={"OURO_AUDIT_TEST": "set", "LC_ALL": "invalid-locale"})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["stdout"], "set\nC\n" + argument + "\n")

    def test_parent_startup_environment_is_not_inherited(self) -> None:
        inherited = {key: "audit-untrusted-startup-value" for key in
                     ("BASH_ENV", "ENV", "NODE_OPTIONS", "PYTHONPATH")}
        with patch.dict(os.environ, inherited):
            result = self.python("import os; print(any(key in os.environ for key in ['BASH_ENV','ENV','NODE_OPTIONS','PYTHONPATH']))")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["stdout"], "False\n")

    def test_invalid_bounds_are_rejected_before_spawn(self) -> None:
        for options in ({"timeout_seconds": 0}, {"timeout_seconds": float("inf")},
                        {"timeout_seconds": float("nan")}, {"timeout_seconds": True},
                        {"max_output_bytes": 0}, {"max_output_bytes": 2.5},
                        {"max_file_bytes": 0}, {"max_file_bytes": True},
                        {"memory_mib": 0}, {"memory_mib": float("inf")},
                        {"env": {"BAD": 12}}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                run_bounded([sys.executable, "-c", "pass"], cwd=ROOT, **options)
        for argv in ([], "echo", [""]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                run_bounded(argv, cwd=ROOT)

    @unittest.skipUnless(os.name == "posix", "POSIX resource limits")
    def test_memory_cpu_and_file_limits_are_installed(self) -> None:
        result = self.python("import json,resource; print(json.dumps([resource.getrlimit(item) for item in [resource.RLIMIT_AS,resource.RLIMIT_CPU,resource.RLIMIT_FSIZE]]))",
                             timeout_seconds=2.2, memory_mib=128, max_output_bytes=1024)
        self.assertEqual(result["status"], "ok", result["stderr"])
        self.assertEqual(json.loads(result["stdout"]), [[128 * 1024 * 1024] * 2, [3, 4], [1024 * 1024] * 2])
        self.assertTrue(result["memory_enforced"])
        self.assertTrue(result["file_size_enforced"])

    @unittest.skipUnless(os.name == "posix", "POSIX file-size limits")
    def test_generated_file_cannot_exceed_its_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            command = [sys.executable, "-c", "import os; descriptor=os.open('capture.bin',os.O_CREAT|os.O_WRONLY,0o600); [os.write(descriptor,b'x'*65536) for _ in range(32)]"]
            result = run_bounded(command, cwd=root, timeout_seconds=3, max_output_bytes=1024)
            self.assertNotEqual(result["returncode"], 0)
            self.assertLessEqual((root / "capture.bin").stat().st_size, 1024 * 1024)

    @unittest.skipUnless(os.name == "posix", "POSIX file-size limits")
    def test_artifact_and_pipe_limits_are_independent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = "from pathlib import Path; Path('artifact').write_bytes(bytes(1048577)); print('four')"
            command = [sys.executable, "-c", script]
            result = run_bounded(command, root, max_output_bytes=4, max_file_bytes=1048577, capture_bytes=True)
            self.assertEqual((result["status"], result["stdout"]), ("output-limit", b"four"))
            self.assertEqual((root / "artifact").stat().st_size, 1048577)
            result = run_bounded(command, root, max_output_bytes=4096, max_file_bytes=4096)
            self.assertEqual(result["status"], "failed")
            self.assertEqual((root / "artifact").stat().st_size, 4096)

    @unittest.skipUnless(os.name == "posix", "POSIX process groups")
    def test_descendant_holding_pipes_is_stopped_on_timeout(self) -> None:
        self.check_descendant(redirect=False)

    @unittest.skipUnless(os.name == "posix", "POSIX process groups")
    def test_detached_pipes_do_not_leave_a_live_descendant(self) -> None:
        self.check_descendant(redirect=True)

    def check_descendant(self, *, redirect: bool) -> None:
        options = ", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL" if redirect else ""
        source = "import subprocess,sys; child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']" + options + "); print(child.pid, flush=True)"
        result = self.python(source, timeout_seconds=0.3)
        self.assertTrue(result["descendants_enforced"])
        pid = int(result["stdout"].strip())
        try:
            deadline = time.monotonic() + 1
            while running(pid) and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertFalse(running(pid), "owned descendant survived runner cleanup")
            self.assertEqual(result["status"], "ok" if redirect else "timeout")
        finally:
            if running(pid):
                os.kill(pid, signal.SIGKILL)


class WindowsDispatchTests(unittest.TestCase):
    def run_windows(self, *, memory=False, spawn_error=False):
        job = Mock(name="existing_windows_job")
        job.name = "Local\\OuroSmith-audit-test"
        job.memory.return_value = (memory, 12.0)
        factory = Mock(return_value=job)
        process = Mock(returncode=0, stdout=io.BytesIO(b"ok\n"), stderr=io.BytesIO(b""))
        process.poll.return_value = 0
        process.wait.return_value = 0
        with patch.object(support, "os", SimpleNamespace(name="nt", PathLike=os.PathLike)), \
                patch.dict(sys.modules, {"ourosmith.windows_job": SimpleNamespace(Job=factory)}), \
                patch.object(support.subprocess, "Popen", side_effect=OSError("spawn failed") if spawn_error else None,
                             return_value=process) as launch:
            result = run_bounded([sys.executable, "-c", "pass"], cwd=ROOT, memory_mib=123)
        return result, factory, job, launch

    def test_existing_job_launcher_owns_memory_and_descendants(self) -> None:
        result, factory, job, launch = self.run_windows()
        self.assertEqual(result["status"], "ok")
        factory.assert_called_once_with(123)
        command = launch.call_args.args[0]
        self.assertEqual(command[0], getattr(sys, "_base_executable", sys.executable))
        self.assertEqual(Path(command[1]), ROOT / "scripts/ourosmith/exec_child.py")
        self.assertEqual(command[2], job.name)
        self.assertEqual(command[-2:], ["-c", "pass"])
        self.assertNotIn("preexec_fn", launch.call_args.kwargs)
        self.assertTrue(result["memory_enforced"])
        self.assertTrue(result["descendants_enforced"])
        self.assertFalse(result["file_size_enforced"])
        job.close.assert_called_once()

    def test_memory_event_is_not_reported_as_success(self) -> None:
        result, _factory, job, _launch = self.run_windows(memory=True)
        self.assertEqual(result["status"], "memory")
        job.close.assert_called_once()

    def test_failed_spawn_releases_job(self) -> None:
        result, _factory, job, _launch = self.run_windows(spawn_error=True)
        self.assertEqual(result["status"], "unavailable")
        job.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
