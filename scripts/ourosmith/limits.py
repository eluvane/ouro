"""Bounded process trees with scrubbed environment and explicit failures.

Windows uses a Job Object with a shared commit limit. POSIX uses inherited
RLIMIT_AS per process and a session for tree termination. Neither is an access
control sandbox; generated programs must remain repository-controlled input.
"""
from __future__ import annotations

import math
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Mapping, Optional, Sequence, cast

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import BinaryIO

    from ourosmith.windows_job import Job

ENV_KEYS = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR"})
LOG_STREAM_LIMIT = 16 * 1024 * 1024
STDERR_LINE_LIMIT = 4096


def clean_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key.upper() in ENV_KEYS}
    env.update({"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PYTHONIOENCODING": "utf-8", "PYTHONHASHSEED": "0"})
    return env


@dataclass
class RunResult:
    status: str
    returncode: Optional[int]
    stdout: str
    stderr: str
    elapsed_s: float
    peak_rss_mb: float
    argv: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "ok" and self.returncode == 0

    def classify(self) -> str:
        if self.status != "ok":
            return self.status
        if self.returncode == 0:
            return "ok"
        if self.returncode is not None and (self.returncode < 0 or self.returncode >= 0xC0000000 or self.returncode in {134, 136, 139}):
            return "crash"
        return "nonzero"


@dataclass
class RunBytesResult:
    status: str
    returncode: Optional[int]
    stdout: bytes
    stderr: bytes
    elapsed_s: float
    peak_rss_mb: float
    argv: list[str] = field(default_factory=list)


def kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        if proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        # The leader may have exited while descendants still hold the pipes.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        proc.kill()


def _drain_log(source: BinaryIO, destination: BinaryIO) -> bool:
    remaining = LOG_STREAM_LIMIT
    overflow = False
    with source:
        while chunk := source.read1(65536):
            destination.write(chunk[:remaining])
            overflow |= len(chunk) > remaining
            remaining = max(0, remaining - len(chunk))
    return overflow


def _capture_windows_logs(proc: subprocess.Popen, job: Job, files: tuple[BinaryIO, BinaryIO],
                          timeout_s: float) -> tuple[str, float, bytes]:
    assert proc.stdout is not None and proc.stderr is not None
    status = "ok"
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            try:
                drains = (pool.submit(_drain_log, proc.stdout, files[0]), pool.submit(_drain_log, proc.stderr, files[1]))
            except RuntimeError as exc:
                raise OSError(f"cannot start Windows log readers: {exc}") from exc
            try:
                proc.wait(timeout_s)
            except subprocess.TimeoutExpired:
                status = "timeout"
                job.terminate()
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=10)
            exceeded, peak_mb = job.memory()
        finally:
            # A descendant can still hold a pipe after the launcher exits.
            job.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
        overflow = [drain.result() for drain in drains]
    if exceeded:
        status = "memory"
    elif status == "ok" and any(overflow):
        status = "output-limit"
    files[1].seek(0)
    diagnostic = files[1].read(LOG_STREAM_LIMIT)
    return status, peak_mb, diagnostic


def _observe_stderr_line(source: BinaryIO, notify: Callable[[bytes], None]) -> Future[bytes]:
    result: Future[bytes] = Future()

    def read():
        try:
            with source:
                first = source.readline(STDERR_LINE_LIMIT)
                if first:
                    notify(first)
                stderr = first + source.read()
        except BaseException as error:  # noqa: BLE001 - Deliver observer errors to the waiting caller.
            result.set_exception(error)
        else:
            result.set_result(stderr)

    try:
        threading.Thread(target=read, daemon=True).start()
    except RuntimeError as error:
        raise OSError(f"cannot start stderr observer: {error}") from error
    return result


def _run_limited(
    argv: Sequence[str], *, timeout_s: float, memory_mb: int,
    cwd: Optional[Path] = None, env: Optional[Mapping[str, str]] = None,
    stdin_text: Optional[str] = None, stdin_fd: int | None = None,
    raw: bool = False, shared_job: Optional[str] = None,
    observe_process: Callable[[int], AbstractContextManager] | None = None,
    windows_cpu_mask: int | None = None, output_files: tuple[BinaryIO, BinaryIO] | None = None,
    windows_cpu_masks: tuple[int, ...] | None = None,
    on_stderr_line: Callable[[bytes], None] | None = None,
) -> RunResult | RunBytesResult:
    if not argv or not math.isfinite(timeout_s) or timeout_s <= 0 or memory_mb <= 0:
        raise ValueError("command, positive finite timeout, and positive memory limit are required")
    if stdin_fd is not None and stdin_text is not None:
        raise ValueError("stdin_text and stdin_fd are mutually exclusive")
    if stdin_fd is not None and stdin_fd < 0:
        raise ValueError("stdin_fd must be a nonnegative file descriptor")
    job_affinity = windows_cpu_mask is not None or windows_cpu_masks is not None
    if job_affinity and os.name != "nt":
        raise ValueError("job CPU affinity requires Windows")
    if output_files is not None and (os.name != "nt" or stdin_text is not None):
        raise ValueError("bounded file logs require a Windows job without in-memory stdin")
    if output_files is not None and on_stderr_line is not None:
        raise ValueError("stderr observation requires in-memory logs")
    started = time.perf_counter()
    argv = list(map(str, argv))
    job = None
    proc = None
    stderr_pipe = None
    peak_mb = 0.0
    status = "ok"
    result_type = RunBytesResult if raw else RunResult
    child_env = clean_env() if env is None else dict(env)
    executable = shutil.which(argv[0], path=child_env.get("PATH"))
    if executable is None and Path(argv[0]).is_file():
        executable = str(Path(argv[0]).resolve())
    if executable is None:
        message = f"executable not found: {argv[0]}"
        return result_type("spawn-error", None, b"" if raw else "",
                           message.encode("utf-8") if raw else message, 0.0, 0.0, argv)
    command = [executable, *argv[1:]]
    try:
        options = {}
        if os.name == "nt":
            from ourosmith.windows_job import Job

            if windows_cpu_masks is None:
                job = Job(memory_mb, cpu_mask=windows_cpu_mask)
            else:
                job = Job(memory_mb, cpu_mask=windows_cpu_mask, cpu_masks=windows_cpu_masks)
            limit = job.name
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
            if windows_cpu_mask is None:
                options["creationflags"] |= subprocess.BELOW_NORMAL_PRIORITY_CLASS
        else:
            limit = str(memory_mb)
            options["start_new_session"] = True
        # Windows venv redirectors own a kill-on-close job themselves. The
        # trusted stdlib-only launcher must not acquire that extra lifetime;
        # Anvil's job owns the command and all of its descendants.
        interpreter = getattr(sys, "_base_executable", sys.executable) if os.name == "nt" else sys.executable
        shared_args = ["--shared-job", shared_job] if shared_job is not None else []
        startup = ["-I", "-B", "-S"] if job_affinity else []
        launcher = [interpreter, *startup, str(Path(__file__).with_name("exec_child.py")), *shared_args, limit, *command]
        stdin = stdin_fd
        if stdin is None:
            stdin = subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL
        stderr_fd = subprocess.PIPE
        try:
            if on_stderr_line is not None:
                read_fd, stderr_fd = os.pipe()
                try:
                    stderr_pipe = os.fdopen(read_fd, "rb")
                except BaseException:
                    os.close(read_fd)
                    raise
            proc = subprocess.Popen(launcher, cwd=cwd, env=child_env, stdin=stdin,
                                    stdout=subprocess.PIPE, stderr=stderr_fd, **options)
        finally:
            if stderr_fd != subprocess.PIPE:
                os.close(stderr_fd)
        with observe_process(proc.pid) if observe_process is not None else nullcontext():
            if output_files is not None:
                assert job is not None
                status, peak_mb, diagnostic = _capture_windows_logs(proc, job, output_files, timeout_s)
                raw_stdout = raw_stderr = b""
            else:
                stderr_result = None
                if on_stderr_line is not None:
                    assert stderr_pipe is not None
                    stderr_result = _observe_stderr_line(stderr_pipe, on_stderr_line)
                    stderr_pipe = None
                    deadline = time.perf_counter() + timeout_s
                try:
                    # Binary pipes preserve LSP Content-Length and CRLF exactly on
                    # Windows; TextIOWrapper would translate existing CRLF twice.
                    raw_stdout, raw_stderr = proc.communicate(input=stdin_text.encode("utf-8") if stdin_text is not None else None,
                                                              timeout=timeout_s)
                    if stderr_result is not None:
                        # A descendant can hold stderr open after the launcher exits.
                        if not wait((stderr_result,), timeout=max(0, deadline - time.perf_counter())).done:
                            raise subprocess.TimeoutExpired(launcher, timeout_s)
                        raw_stderr = stderr_result.result()
                except subprocess.TimeoutExpired:
                    status = "timeout"
                    if job:
                        job.terminate()
                    kill_tree(proc)
                    raw_stdout, raw_stderr = proc.communicate(timeout=10)
                    if stderr_result is not None:
                        raw_stderr = stderr_result.result(timeout=10)
                diagnostic = raw_stderr
        stdout = raw_stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")
        stderr = raw_stderr.decode("utf-8", errors="replace").replace("\r\n", "\n")
        if job and output_files is None:
            exceeded, peak_mb = job.memory()
            if exceeded:
                status = "memory"
        if proc.returncode != 0 and (b"MemoryError" in diagnostic or b"Cannot allocate memory" in diagnostic):
            status = "memory"
        if diagnostic.startswith(b"OURO_SMITH_LIMIT_SETUP:"):
            status = "spawn-error"
        return result_type(status, proc.returncode, raw_stdout if raw else stdout,
                           raw_stderr if raw else stderr, time.perf_counter() - started, peak_mb, argv)
    except OSError as exc:
        message = str(exc)
        return result_type("spawn-error", None, b"" if raw else "",
                           message.encode("utf-8") if raw else message,
                           time.perf_counter() - started, peak_mb, argv)
    finally:
        if stderr_pipe is not None:
            stderr_pipe.close()
        if job:
            job.close()
        if proc:
            if output_files is None:
                kill_tree(proc)
            elif proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


def run_limited(
    argv: Sequence[str], *, timeout_s: float, memory_mb: int,
    cwd: Optional[Path] = None, env: Optional[Mapping[str, str]] = None,
    stdin_text: Optional[str] = None, stdin_fd: int | None = None, shared_job: Optional[str] = None,
    windows_cpu_masks: tuple[int, ...] | None = None,
) -> RunResult:
    return cast("RunResult", _run_limited(argv, timeout_s=timeout_s, memory_mb=memory_mb,
                                     cwd=cwd, env=env, stdin_text=stdin_text, stdin_fd=stdin_fd,
                                     shared_job=shared_job, windows_cpu_masks=windows_cpu_masks))


def run_limited_bytes(
    argv: Sequence[str], *, timeout_s: float, memory_mb: int,
    cwd: Optional[Path] = None, env: Optional[Mapping[str, str]] = None,
    stdin_text: Optional[str] = None, stdin_fd: int | None = None, shared_job: Optional[str] = None,
    observe_process: Callable[[int], AbstractContextManager] | None = None,
    windows_cpu_mask: int | None = None, output_files: tuple[BinaryIO, BinaryIO] | None = None,
    on_stderr_line: Callable[[bytes], None] | None = None,
) -> RunBytesResult:
    """Capture exact bytes in memory or in separate capped seekable log files.

    For in-memory logs, the optional callback receives the first nonempty
    stderr prefix through LF, EOF, or STDERR_LINE_LIMIT, whichever comes first.
    It runs on a reader thread and must return promptly.
    """
    return cast("RunBytesResult", _run_limited(argv, timeout_s=timeout_s, memory_mb=memory_mb,
                                          cwd=cwd, env=env, stdin_text=stdin_text, stdin_fd=stdin_fd,
                                          raw=True, shared_job=shared_job, observe_process=observe_process,
                                          windows_cpu_mask=windows_cpu_mask, output_files=output_files,
                                          on_stderr_line=on_stderr_line))
