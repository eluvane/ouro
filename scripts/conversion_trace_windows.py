#!/usr/bin/env python3
"""Run one Windows conversion workload with a bounded process tree."""
from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

if os.name == "nt":
    from ourosmith.windows_job import ExtendedLimits, Job, api, checked, set_information

    current_process = api("GetCurrentProcess", wintypes.HANDLE, [])
    active_processor_groups = api("GetActiveProcessorGroupCount", wintypes.WORD, [])
    active_processor_count = api("GetActiveProcessorCount", wintypes.DWORD, [wintypes.WORD])
    get_affinity = api("GetProcessAffinityMask", wintypes.BOOL, [
        wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t),
    ])
    get_job_information = api("QueryInformationJobObject", wintypes.BOOL, [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
    ])
    get_memory_status = api("GlobalMemoryStatusEx", wintypes.BOOL, [ctypes.c_void_p])

MAX_CPUS = 19
MIB = 1024 * 1024
POLL_SECONDS = 0.1
CLEANUP_SECONDS = 5
JOB_BASIC_ACCOUNTING = 1
JOB_EXTENDED_LIMITS = 9
JOB_LIMIT_AFFINITY = 0x0010
JOB_LIMIT_MEMORY = 0x0200
JOB_LIMIT_KILL_ON_CLOSE = 0x2000
JOB_LIMIT_BREAKAWAY = 0x1800
LAUNCHER = Path(__file__).resolve().with_name("ourosmith") / "exec_child.py"


class JobAccounting(ctypes.Structure):
    _fields_ = [
        ("total_user_time", ctypes.c_int64), ("total_kernel_time", ctypes.c_int64),
        ("period_user_time", ctypes.c_int64), ("period_kernel_time", ctypes.c_int64),
        ("page_faults", wintypes.DWORD),
        ("total_processes", wintypes.DWORD), ("active_processes", wintypes.DWORD),
        ("terminated_processes", wintypes.DWORD),
    ]


class MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.DWORD), ("load", wintypes.DWORD),
        ("total_physical", ctypes.c_uint64), ("available_physical", ctypes.c_uint64),
        ("total_page_file", ctypes.c_uint64), ("available_page_file", ctypes.c_uint64),
        ("total_virtual", ctypes.c_uint64), ("available_virtual", ctypes.c_uint64),
        ("available_extended_virtual", ctypes.c_uint64),
    ]


class RunFailure(Exception):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def positive_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("expected positive finite seconds")
    return seconds


def parse_args(argv: list[str] | None) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     usage="%(prog)s [options] -- EXECUTABLE [ARG ...]")
    parser.add_argument("--cpus", type=positive_int, default=1, help=f"logical processors in the Job, at most {MAX_CPUS}")
    parser.add_argument("--memory-mib", type=positive_int, default=3072, help="Job commit limit")
    parser.add_argument("--reserve-mib", type=positive_int, default=4096, help="available physical memory for the host")
    parser.add_argument("--timeout-seconds", type=positive_seconds, default=120)
    parser.add_argument("--evidence", type=Path, help="write a new JSON file in an existing directory")
    arguments = sys.argv[1:] if argv is None else argv
    separator = arguments.index("--") if "--" in arguments else len(arguments)
    args = parser.parse_args(arguments[:separator])
    command = arguments[separator + 1:]
    if args.cpus > MAX_CPUS:
        parser.error(f"--cpus must be at most {MAX_CPUS}")
    if not command or not command[0]:
        parser.error("a command after -- is required")
    return args, command


def resolve_command(command: list[str]) -> list[str]:
    path = Path(command[0])
    if not path.is_file():
        found = shutil.which(command[0])
        if found is None:
            raise FileNotFoundError(f"executable not found: {command[0]}")
        path = Path(found)
    executable = path.resolve(strict=True)
    if executable.suffix.casefold() not in {"", ".exe"}:
        raise ValueError(f"expected a Windows executable: {executable}")
    return [str(executable), *command[1:]]


def select_affinity(allowed: int, count: int) -> int:
    if allowed < 0 or not 1 <= count <= min(MAX_CPUS, allowed.bit_count()):
        raise ValueError(f"requested {count} CPUs, affinity permits {allowed.bit_count()}, maximum is {MAX_CPUS}")
    selected = 0
    for _ in range(count):
        cpu = allowed & -allowed
        selected |= cpu
        allowed ^= cpu
    return selected


def processor_limits(count: int) -> tuple[int, int, int]:
    groups = checked(active_processor_groups())
    if groups != 1:
        raise ValueError(f"one active processor group is required, found {groups}")
    active = checked(active_processor_count(0))
    process_mask, system_mask = ctypes.c_size_t(), ctypes.c_size_t()
    checked(get_affinity(current_process(), ctypes.byref(process_mask), ctypes.byref(system_mask)))
    allowed = process_mask.value & system_mask.value
    if not 0 < allowed.bit_count() <= active <= ctypes.sizeof(ctypes.c_size_t) * 8:
        raise ValueError("could not establish available processor affinity")
    return active, allowed, select_affinity(allowed, count)


def job_information(job: Job, information_class: int, value):
    checked(get_job_information(job.handle, information_class, ctypes.byref(value), ctypes.sizeof(value), None))
    return value


def verify_job_limits(job: Job, mask: int, memory_mib: int) -> int:
    limits = job_information(job, JOB_EXTENDED_LIMITS, ExtendedLimits())
    required = JOB_LIMIT_MEMORY | JOB_LIMIT_KILL_ON_CLOSE
    if (limits.basic.flags & required) != required or limits.basic.flags & JOB_LIMIT_BREAKAWAY:
        raise ValueError("the repository Job lacks the required memory and lifetime limits")
    expected_flags = limits.basic.flags | JOB_LIMIT_AFFINITY
    limits.basic.flags = expected_flags
    limits.basic.affinity = mask
    checked(set_information(job.handle, JOB_EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)))
    effective = job_information(job, JOB_EXTENDED_LIMITS, ExtendedLimits())
    if (effective.basic.flags != expected_flags or effective.basic.affinity != mask
            or effective.job_memory != memory_mib * MIB):
        raise ValueError("Windows did not apply the requested Job limits")
    return effective.basic.flags


def observe_memory(report: dict, required_mib: int) -> int:
    memory = MemoryStatus()
    memory.length = ctypes.sizeof(memory)
    checked(get_memory_status(ctypes.byref(memory)))
    available = memory.available_physical // MIB
    report["host_total_physical_mib"] = memory.total_physical // MIB
    report["host_min_available_physical_mib"] = min(report.get("host_min_available_physical_mib", available), available)
    if available < required_mib:
        raise RunFailure("host-memory", f"{available} MiB available physical memory, {required_mib} MiB required")
    return available


def accounting(job: Job, report: dict) -> int:
    info = job_information(job, JOB_BASIC_ACCOUNTING, JobAccounting())
    report["job_user_cpu_ns"] = info.total_user_time * 100
    report["job_kernel_cpu_ns"] = info.total_kernel_time * 100
    report["job_total_processes"] = info.total_processes
    report["job_active_processes"] = info.active_processes
    return info.active_processes


def wait_for_workload(job: Job, process: subprocess.Popen, args: argparse.Namespace,
                      deadline: float, report: dict) -> int:
    while True:
        observe_memory(report, args.reserve_mib)
        returncode = process.poll()
        active = accounting(job, report)
        exceeded, report["peak_job_commit_mib"] = job.memory()
        if exceeded:
            raise RunFailure("job-memory", f"Job commit limit of {args.memory_mib} MiB reached")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RunFailure("timeout", f"workload exceeded {args.timeout_seconds:g} seconds")
        # A launcher exit does not mean that its descendants have exited.
        if returncode is not None and active == 0:
            return returncode
        interval = min(remaining, POLL_SECONDS)
        if returncode is None:
            try:
                process.wait(timeout=interval)
            except subprocess.TimeoutExpired:
                pass
        else:
            time.sleep(interval)


def stop_workload(job: Job, process: subprocess.Popen, report: dict) -> None:
    deadline = time.monotonic() + CLEANUP_SECONDS
    try:
        try:
            if process.poll() is None:
                process.kill()
        finally:
            job.terminate()
        process.wait(timeout=max(0, deadline - time.monotonic()))
        while accounting(job, report):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("the Job still has active processes")
            time.sleep(min(POLL_SECONDS, remaining))
        _, report["peak_job_commit_mib"] = job.memory()
    except (OSError, subprocess.SubprocessError) as error:
        raise RunFailure("cleanup-error", str(error)) from error


def run_workload(args: argparse.Namespace, command: list[str], report: dict) -> int:
    command = resolve_command(command)
    report["argv"] = command
    active_cpus, available_mask, mask = processor_limits(args.cpus)
    report["host_available_physical_mib_before"] = observe_memory(report, args.memory_mib + args.reserve_mib)
    job = Job(args.memory_mib)
    process = None
    finished = False
    try:
        flags = verify_job_limits(job, mask, args.memory_mib)
        report["limits"] = {"active_logical_processors": active_cpus, "available_affinity_mask": hex(available_mask),
                            "affinity_mask": hex(mask), "cpu_count": mask.bit_count(),
                            "job_flags": hex(flags), "job_commit_mib": args.memory_mib,
                            "kill_on_close": True, "host_reserve_mib": args.reserve_mib,
                            "timeout_seconds": args.timeout_seconds}
        report["peak_job_commit_source"] = "PeakJobMemoryUsed"
        report["peak_job_commit_may_include_denied_charges"] = True
        interpreter = getattr(sys, "_base_executable", sys.executable)
        # The launcher must run without Python startup hooks before it joins the Job.
        launcher = [interpreter, "-I", "-B", "-S", str(LAUNCHER), job.name, *command]
        started = time.monotonic()
        try:
            process = subprocess.Popen(launcher)
            returncode = wait_for_workload(job, process, args, started + args.timeout_seconds, report)
            finished = True
            if report["job_total_processes"] < 2:
                raise RunFailure("launch-error", "the Job launcher did not start the executable")
            return returncode
        finally:
            report["elapsed_seconds"] = time.monotonic() - started
    finally:
        try:
            if process is not None and not finished:
                stop_workload(job, process, report)
        finally:
            job.close()


def write_evidence(path: Path, report: dict) -> None:
    output = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False,
                                         dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    temporary = Path(output.name)
    try:
        with output:
            json.dump(report, output, indent=2, sort_keys=True)
            output.write("\n")
        # Windows rename fails if the destination appeared during the workload.
        temporary.rename(path)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    args, command = parse_args(argv)
    if os.name != "nt" or ctypes.sizeof(ctypes.c_size_t) != 8:
        print("conversion trace: 64-bit Python on Windows is required", file=sys.stderr)
        return 125
    evidence = args.evidence
    if evidence is not None and (os.path.lexists(evidence) or not evidence.parent.is_dir()):
        print(f"conversion trace: evidence must be a new file in an existing directory: {evidence}", file=sys.stderr)
        return 125
    report = {"kind": "ouro.conversion-trace-windows.v1", "argv": command, "cwd": str(Path.cwd()),
              "requested": {"cpu_count": args.cpus, "job_commit_mib": args.memory_mib,
                            "host_reserve_mib": args.reserve_mib, "timeout_seconds": args.timeout_seconds}}
    try:
        returncode = run_workload(args, command, report)
        report.update(status="ok" if returncode == 0 else "child-exit", child_returncode=returncode)
    except RunFailure as error:
        report.update(status=error.status, error=str(error))
        returncode = 124 if error.status == "timeout" else 125
    except KeyboardInterrupt:
        report.update(status="interrupted", error="interrupted")
        returncode = 130
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        report.update(status="runner-error", error=str(error))
        returncode = 125
    if "error" in report:
        print(f"conversion trace: {report['status']}: {report['error']}", file=sys.stderr)
    if evidence is not None:
        try:
            write_evidence(evidence, report)
        except OSError as error:
            print(f"conversion trace: cannot write evidence {evidence}: {error}", file=sys.stderr)
            return 125
    return returncode


if __name__ == "__main__":
    sys.exit(main())
