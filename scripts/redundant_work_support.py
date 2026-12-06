"""Bounded offline subprocess capture shared by redundant-work adapters."""
from __future__ import annotations

import math
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Sequence

from ourosmith.limits import clean_env


def _resource_limits(memory_mib: int, timeout_seconds: float, max_file_bytes: int) -> None:
    import resource

    def lower_limit(which: int, soft: int, hard: int) -> None:
        _previous_soft, previous_hard = resource.getrlimit(which)
        if previous_hard != resource.RLIM_INFINITY:
            hard = min(hard, previous_hard)
        resource.setrlimit(which, (min(soft, hard), hard))

    memory_bytes = memory_mib * 1024 * 1024
    lower_limit(resource.RLIMIT_AS, memory_bytes, memory_bytes)
    cpu_seconds = max(1, math.ceil(timeout_seconds))
    lower_limit(resource.RLIMIT_CPU, cpu_seconds, cpu_seconds + 1)
    lower_limit(resource.RLIMIT_FSIZE, max_file_bytes, max_file_bytes)


def _stop_process(process: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        elif process.poll() is None:
            process.kill()
    except ProcessLookupError:
        pass


def run_bounded(argv: Sequence[str], cwd: Path, timeout_seconds: float = 20,
                max_output_bytes: int = 2 * 1024 * 1024,
                memory_mib: int = 512, *, env: dict[str, str] | None = None,
                capture_bytes: bool = False, max_file_bytes: int | None = None) -> dict:
    """Capture stdout and stderr under one byte budget.

    Output overflow and the wall timeout stop capture. POSIX applies address
    space, CPU time and per-file size limits and cleans up the process group.
    On Windows, a Job Object limits memory and terminates its members at cleanup.
    """
    if (isinstance(argv, (str, bytes)) or not argv
            or any(not isinstance(argument, (str, os.PathLike)) or not str(argument) for argument in argv)):
        raise ValueError("a nonempty argument sequence is required")
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0
            or type(max_output_bytes) is not int or max_output_bytes <= 0
            or (max_file_bytes is not None and (type(max_file_bytes) is not int or max_file_bytes <= 0))
            or type(memory_mib) is not int or memory_mib <= 0):
        raise ValueError("process bounds must be finite and positive; byte and memory limits must be integers")
    if env is not None and (not isinstance(env, dict)
                            or any(not isinstance(key, str) or not isinstance(value, str) for key, value in env.items())):
        raise ValueError("environment keys and values must be strings")
    empty = b"" if capture_bytes else ""
    result = {"status": "unavailable", "returncode": None, "stdout": empty,
              "stderr": empty, "output_truncated": False,
              "memory_enforced": os.name in {"posix", "nt"},
              "descendants_enforced": os.name in {"posix", "nt"},
              "file_size_enforced": os.name == "posix"}
    file_limit_bytes = max(1024 * 1024, max_output_bytes) if max_file_bytes is None else max_file_bytes
    options = {"start_new_session": True,
               "preexec_fn": lambda: _resource_limits(memory_mib, timeout_seconds, file_limit_bytes)} if os.name == "posix" else {}
    child_env = {**clean_env(), **(env or {}), "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"}
    command = list(map(str, argv))
    job = None
    try:
        if os.name == "nt":
            from ourosmith.windows_job import Job

            executable = shutil.which(command[0], path=child_env.get("PATH"))
            if executable is None and Path(command[0]).is_file():
                executable = str(Path(command[0]).resolve())
            if executable is None:
                raise FileNotFoundError(f"executable not found: {command[0]}")
            job = Job(memory_mib)
            interpreter = getattr(sys, "_base_executable", sys.executable)
            command = [interpreter, str(Path(__file__).with_name("ourosmith") / "exec_child.py"),
                       job.name, executable, *command[1:]]
            options["creationflags"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                        | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
        process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=child_env,
                                   **options)
    except (OSError, subprocess.SubprocessError) as error:
        if job is not None:
            job.close()
        result["stderr"] = str(error).encode("utf-8", errors="backslashreplace") if capture_bytes else str(error)
        return result

    output = {"stdout": bytearray(), "stderr": bytearray()}
    lock = threading.Lock()
    overflow = threading.Event()
    failed_read = threading.Event()
    captured_bytes = 0

    def drain(stream, name: str) -> None:
        nonlocal captured_bytes
        try:
            while chunk := stream.read1(4096):
                with lock:
                    remaining_bytes = max(0, max_output_bytes - captured_bytes)
                    output[name].extend(chunk[:remaining_bytes])
                    captured_bytes += min(len(chunk), remaining_bytes)
                    if len(chunk) > remaining_bytes:
                        overflow.set()
                        return
        except (OSError, ValueError):
            failed_read.set()
        finally:
            stream.close()

    readers = [threading.Thread(target=drain, args=(process.stdout, "stdout"), daemon=True),
               threading.Thread(target=drain, args=(process.stderr, "stderr"), daemon=True)]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + timeout_seconds
    status = "ok"
    try:
        while process.poll() is None or any(reader.is_alive() for reader in readers):
            if overflow.is_set():
                status = "output-limit"
                break
            if time.monotonic() >= deadline:
                status = "timeout"
                break
            if failed_read.is_set():
                status = "capture-error"
                break
            time.sleep(min(0.02, max(0, deadline - time.monotonic())))
        if job is not None:
            try:
                exceeded, _peak = job.memory()
                if exceeded:
                    status = "memory"
            except OSError:
                status = "capture-error"
    finally:
        # A successful leader may leave descendants with redirected pipes.
        # The session belongs to this invocation even after its leader exits.
        if job is not None:
            # KILL_ON_JOB_CLOSE also covers descendants whose leader exited.
            job.close()
        else:
            _stop_process(process)
        process.wait(timeout=2)
        for reader in readers:
            reader.join(timeout=1)
    if overflow.is_set():
        status = "output-limit"
    elif failed_read.is_set():
        status = "capture-error"
    elif status == "ok" and process.returncode:
        status = "failed"
    result.update(status=status, returncode=process.returncode,
                  output_truncated=overflow.is_set())
    for name, stream_bytes in output.items():
        if capture_bytes:
            result[name] = bytes(stream_bytes)
            continue
        try:
            text = bytes(stream_bytes).decode("utf-8")
        except UnicodeDecodeError:
            text = bytes(stream_bytes).decode("utf-8", errors="replace")
            result["status"] = "invalid-encoding"
        result[name] = text.replace("\r\n", "\n")
    return result
