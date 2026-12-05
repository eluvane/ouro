#!/usr/bin/env python3
"""Check Windows conversion workload limits with small child processes."""
from __future__ import annotations

import ctypes
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from ctypes import wintypes
from io import StringIO
from pathlib import Path

import conversion_trace_windows as runner

SCRIPT = Path(__file__).resolve()
PYTHON = getattr(sys, "_base_executable", sys.executable)
MEMORY_MIB = 128
GROUP_MEMORY_MIB = 192
ALLOCATION_MIB = 112
WAIT_TIMEOUT = 258


def workload_argv(*args: str) -> list[str]:
    return [PYTHON, "-B", "-E", "-S", str(SCRIPT), "--workload", *args]


def observed_affinity() -> str:
    process, system = ctypes.c_size_t(), ctypes.c_size_t()
    runner.checked(runner.get_affinity(runner.current_process(), ctypes.byref(process), ctypes.byref(system)))
    return hex(process.value)


def memory_snapshot() -> dict:
    raw = ctypes.create_string_buffer(144)
    length = wintypes.DWORD()
    runner.checked(runner.get_job_information(None, runner.JOB_EXTENDED_LIMITS, raw, len(raw), ctypes.byref(length)))
    limits = runner.ExtendedLimits.from_buffer_copy(raw)
    # Check the Win64 layout independently of the launcher's ctypes structure.
    cap, peak_process, peak_job = struct.unpack_from("<QQQ", raw, 120)
    if length.value != len(raw) or (cap, peak_process, peak_job) != (
            limits.job_memory, limits.peak_process, limits.peak_job):
        raise ValueError("unexpected Windows Job information layout")
    counters = ctypes.create_string_buffer(80)
    struct.pack_into("<I", counters, 0, len(counters))
    memory_info = runner.api("K32GetProcessMemoryInfo", wintypes.BOOL, [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
    ])
    runner.checked(memory_info(runner.current_process(), counters, len(counters)))
    return {"job_info_bytes": length.value, "job_limit_bytes": cap, "job_peak_bytes": peak_job,
            "process_commit_bytes": struct.unpack_from("<Q", counters, 72)[0]}


def observe_commit(size_mib: int, hold: bool) -> int:
    allocate = runner.api("VirtualAlloc", ctypes.c_void_p, [
        ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD,
    ])
    before = memory_snapshot()
    address = allocate(None, size_mib * runner.MIB, 0x3000, 0x04)
    error = 0 if address else ctypes.get_last_error()
    try:
        print(json.dumps({"bytes": size_mib * runner.MIB, "accepted": bool(address), "error": error,
                          "before": before, "after": memory_snapshot()}), flush=True)
        if address and hold and sys.stdin.buffer.read(1) != b"\n":
            return 1
    finally:
        if address:
            free = runner.api("VirtualFree", wintypes.BOOL, [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD])
            runner.checked(free(address, 0, 0x8000))
    return 0


def probe_job(memory_mib: int, *, group: bool) -> dict:
    job = runner.Job(memory_mib)
    try:
        _, _, mask = runner.processor_limits(1)
        runner.verify_job_limits(job, mask, memory_mib)

        def command(size: int, mode: str = "once") -> list[str]:
            return [PYTHON, "-I", "-B", "-S", str(runner.LAUNCHER), job.name,
                    *workload_argv("commit", str(size), mode)]

        def sample(size: int) -> dict:
            output = subprocess.check_output(command(size), timeout=5)
            return json.loads(output)

        if not group:
            return sample(2 * memory_mib)
        holder = subprocess.Popen(command(ALLOCATION_MIB, "hold"), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            first = json.loads(holder.stdout.readline())
            overlapping = sample(ALLOCATION_MIB)
            held_during_attempt = holder.poll() is None
            holder.communicate(b"\n", timeout=5)
            if holder.returncode != 0:
                raise ValueError(f"commit holder exited {holder.returncode}")
            return {"first": first, "overlapping": overlapping, "held_during_attempt": held_during_attempt,
                    "after_release": sample(ALLOCATION_MIB)}
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.communicate(timeout=5)
    finally:
        job.close()


def workload(args: list[str]) -> int:
    operation, *arguments = args
    if operation == "affinity":
        sys.stdout.buffer.write(observed_affinity().encode("ascii"))
        return 0
    if operation == "streams":
        child = subprocess.run(workload_argv("affinity"), capture_output=True, check=True, timeout=5)
        sys.stdout.buffer.write(b"stdout\x00\r\n" + observed_affinity().encode("ascii") + b"/" + child.stdout)
        sys.stderr.buffer.write(arguments[0].encode("utf-8") + b"\x00\r\n")
        return 23
    if operation == "memory-parent":
        return subprocess.call(workload_argv("commit", str(2 * MEMORY_MIB), "once"), timeout=5)
    if operation == "commit":
        return observe_commit(int(arguments[0]), arguments[1] == "hold")
    if operation == "memory-diagnostic":
        print(json.dumps({"single": probe_job(MEMORY_MIB, group=False),
                          "group": probe_job(GROUP_MEMORY_MIB, group=True)}, sort_keys=True))
        return 0
    if operation == "detach":
        child = subprocess.Popen(workload_argv("sleep"), creationflags=subprocess.DETACHED_PROCESS,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        Path(arguments[0]).write_text(str(child.pid), encoding="ascii")
        return 0
    if operation == "sleep":
        time.sleep(20)
        return 0
    raise ValueError(f"unknown workload: {operation}")


class ArgumentTests(unittest.TestCase):
    def test_selects_lowest_available_processors(self):
        self.assertEqual(runner.select_affinity(0b110100, 2), 0b010100)
        for available, count in ((0, 1), (0b11, 3), (2**20 - 1, 20)):
            with self.subTest(available=available, count=count), self.assertRaises(ValueError):
                runner.select_affinity(available, count)

    def test_rejects_invalid_limits(self):
        for option, value in (("--cpus", "20"), ("--memory-mib", "0"),
                              ("--reserve-mib", "0"), ("--timeout-seconds", "inf")):
            with self.subTest(option=option), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                runner.parse_args([option, value, "--", "compiler.exe"])
            self.assertEqual(error.exception.code, 2)


@unittest.skipUnless(os.name == "nt" and ctypes.sizeof(ctypes.c_size_t) == 8, "requires 64-bit Windows")
class WindowsJobTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.evidence = self.directory / "evidence.json"

    def command(self, *work: str, duration: float = 6, memory_mib: int = MEMORY_MIB,
                extra: tuple[str, ...] = ()) -> list[str]:
        return [PYTHON, "-B", "-E", "-S", str(SCRIPT.with_name("conversion_trace_windows.py")),
                "--memory-mib", str(memory_mib), "--timeout-seconds", str(duration),
                "--evidence", str(self.evidence), *extra, "--", *workload_argv(*work)]

    def report(self) -> dict:
        return json.loads(self.evidence.read_text(encoding="utf-8"))

    def test_job_affinity_and_literal_streams(self):
        argument = "input & value"
        result = subprocess.run(self.command("streams", argument), capture_output=True, timeout=14)
        report = self.report()
        limits = report["limits"]
        mask = limits["affinity_mask"].encode("ascii")
        self.assertEqual(result.returncode, 23)
        self.assertEqual(result.stdout, b"stdout\x00\r\n" + mask + b"/" + mask)
        self.assertEqual(result.stderr, argument.encode("ascii") + b"\x00\r\n")
        self.assertEqual(report["status"], "child-exit")
        self.assertEqual(report["child_returncode"], 23)
        self.assertEqual(limits["cpu_count"], 1)
        self.assertEqual(int(mask, 16).bit_count(), 1)
        self.assertEqual(int(mask, 16) & ~int(limits["available_affinity_mask"], 16), 0)
        self.assertTrue(int(limits["job_flags"], 16) & runner.JOB_LIMIT_AFFINITY)
        self.assertTrue(limits["kill_on_close"])
        self.assertGreaterEqual(report["host_available_physical_mib_before"], limits["host_reserve_mib"] + MEMORY_MIB)
        self.assertEqual(report["job_total_processes"], 3)
        self.assertEqual(report["job_active_processes"], 0)
        self.assertGreaterEqual(report["job_user_cpu_ns"], 0)
        self.assertGreaterEqual(report["job_kernel_cpu_ns"], 0)
        self.assertGreater(report["job_user_cpu_ns"] + report["job_kernel_cpu_ns"], 0)

    def test_memory_limit_reaches_grandchild(self):
        result = subprocess.run(self.command("memory-parent"), capture_output=True, timeout=14)
        report = self.report()
        if report["status"] == "job-memory":
            self.assertEqual(result.returncode, 125)
        else:
            self.assertEqual(report["status"], "ok")
            self.assertEqual(result.returncode, 0)
            attempt = json.loads(result.stdout)
            self.assert_commit(attempt, MEMORY_MIB, 2 * MEMORY_MIB, accepted=False)
            self.assertGreaterEqual(report["peak_job_commit_mib"] * runner.MIB, attempt["after"]["job_peak_bytes"])
        self.assertEqual(report["limits"]["job_commit_mib"], MEMORY_MIB)
        self.assertEqual(report["peak_job_commit_source"], "PeakJobMemoryUsed")
        self.assertTrue(report["peak_job_commit_may_include_denied_charges"])
        self.assertEqual(report["job_total_processes"], 3)
        self.assertEqual(report["job_active_processes"], 0)

    def assert_commit(self, attempt: dict, memory_mib: int, size_mib: int, *, accepted: bool):
        self.assertEqual(attempt["bytes"], size_mib * runner.MIB)
        self.assertEqual(attempt["accepted"], accepted, attempt)
        self.assertEqual(attempt["error"] == 0, accepted, attempt)
        before, after = attempt["before"], attempt["after"]
        for sample in (before, after):
            self.assertEqual(sample["job_limit_bytes"], memory_mib * runner.MIB)
        actual_change = after["process_commit_bytes"] - before["process_commit_bytes"]
        requested_change = attempt["bytes"] if accepted else 0
        self.assertLess(abs(actual_change - requested_change), runner.MIB)

    def test_job_enforces_aggregate_commit(self):
        result = subprocess.run(self.command("memory-diagnostic", memory_mib=512, duration=12),
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        diagnostic = json.loads(result.stdout)
        self.assert_commit(diagnostic["single"], MEMORY_MIB, 2 * MEMORY_MIB, accepted=False)
        group = diagnostic["group"]
        self.assertTrue(group["held_during_attempt"])
        self.assertGreater(group["first"]["bytes"] + group["overlapping"]["bytes"], GROUP_MEMORY_MIB * runner.MIB)
        self.assert_commit(group["first"], GROUP_MEMORY_MIB, ALLOCATION_MIB, accepted=True)
        self.assert_commit(group["overlapping"], GROUP_MEMORY_MIB, ALLOCATION_MIB, accepted=False)
        self.assert_commit(group["after_release"], GROUP_MEMORY_MIB, ALLOCATION_MIB, accepted=True)
        self.assertEqual(self.report()["job_active_processes"], 0)

    def test_reserve_refuses_to_launch(self):
        result = subprocess.run(self.command("streams", "must not run", extra=("--reserve-mib", "1000000000")),
                                capture_output=True, timeout=4)
        report = self.report()
        self.assertEqual(result.returncode, 125)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(report["status"], "host-memory")
        self.assertNotIn("job_total_processes", report)

    def start_detached(self, duration: float):
        pid_file = self.directory / "child.pid"
        process = subprocess.Popen(self.command("detach", str(pid_file), duration=duration),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def finish_launcher():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=6)

        self.addCleanup(finish_launcher)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                pid = int(pid_file.read_text(encoding="ascii"))
                break
            except (FileNotFoundError, ValueError):
                if process.poll() is not None:
                    self.fail(f"runner exited before the descendant started: {process.communicate(timeout=6)!r}")
                time.sleep(0.02)
        else:
            self.fail("the descendant did not report its PID")

        open_process = runner.api("OpenProcess", wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD])
        handle = runner.checked(open_process(0x00100000, False, pid))
        wait = runner.api("WaitForSingleObject", wintypes.DWORD, [wintypes.HANDLE, wintypes.DWORD])
        close = runner.api("CloseHandle", wintypes.BOOL, [wintypes.HANDLE])
        self.addCleanup(lambda: runner.checked(close(handle)))
        self.assertEqual(wait(handle, 0), WAIT_TIMEOUT)
        return process, handle, wait

    def test_wall_timeout_reaps_detached_descendant(self):
        process, child, wait = self.start_detached(duration=6)
        stdout, stderr = process.communicate(timeout=13)
        report = self.report()
        self.assertEqual(process.returncode, 124)
        self.assertEqual(stdout, b"")
        self.assertIn(b"timeout", stderr)
        self.assertEqual(report["status"], "timeout")
        self.assertEqual(report["job_active_processes"], 0)
        self.assertEqual(wait(child, 0), 0)

    def test_owner_exit_kills_detached_descendant(self):
        process, child, wait = self.start_detached(duration=15)
        process.kill()
        process.communicate(timeout=6)
        self.assertEqual(wait(child, 5000), 0)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--workload"]:
        sys.exit(workload(sys.argv[2:]))
    unittest.main()
