#!/usr/bin/env python3
"""Exercise the Win64 parallel-process fixture and observe Windows process handles."""

from __future__ import annotations

import argparse
import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from frontend_native_process import CAPTURE, IMPORTS, inspect_image, kernel, require, wait_pid
from repo_support import sha256_file, write_json_atomic


def check_result(mode, exit_code, stdout, stderr):
    require(exit_code == 0 and stdout == f"{mode}\n".encode() and not stderr,
            f"{mode}: exit={exit_code}, stdout={stdout!r}, stderr={stderr!r}")


def observe_timeout(binary, work, mode, markers):
    api = kernel()
    handles = []
    pids = []
    parent = None
    try:
        with (work / "stdout").open("wb") as stdout, (work / "stderr").open("wb") as stderr:
            parent = subprocess.Popen([str(binary), mode, *map(str, markers)], cwd=work,
                                      stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
            for marker in markers:
                pid = wait_pid(marker, parent)
                require(pid not in (os.getpid(), parent.pid, *pids), f"{mode}: PIDs overlap")
                handle = api.OpenProcess(0x100000, False, pid)
                require(handle, f"{mode}: cannot hold process handle {ctypes.get_last_error()}")
                handles.append(handle)
                pids.append(pid)
                require(api.WaitForSingleObject(handle, 0) == 258, f"{mode}: worker was already stopped")
            exit_code = parent.wait(timeout=10)
            for index, handle in enumerate(handles):
                # The third handle, when present, belongs to a grandchild.
                require(api.WaitForSingleObject(handle, 1000 if index == 2 else 0) == 0,
                        f"{mode}: worker {index + 1} survived cancellation")
        check_result(mode, exit_code, (work / "stdout").read_bytes(), (work / "stderr").read_bytes())
        return {"worker_pids": pids, "held_handles_signaled": True}
    finally:
        if parent is not None and parent.poll() is None:
            parent.terminate()
            parent.wait(timeout=10)
        for handle in handles:
            require(api.CloseHandle(handle), f"{mode}: cannot close observation handle")


def run_case(binary, root, mode):
    work = root / mode
    work.mkdir()
    first = work / "first.pid"
    second = work / "second.pid"
    started = time.monotonic()
    detail = {}
    if mode in ("timeout-first", "timeout-second"):
        markers = [first, second]
        if mode == "timeout-first":
            markers.append(work / "leaf.pid")
        detail = observe_timeout(binary, work, mode, markers)
    else:
        other = work / "absent.exe" if mode.startswith("missing-") else second
        result = subprocess.run([str(binary), mode, str(first), str(other)], cwd=work,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        check_result(mode, result.returncode, result.stdout, result.stderr)
        if mode == "overlap":
            pids = [int(marker.read_bytes()) for marker in (first, second)]
            require(all(pid > 0 for pid in pids) and pids[0] != pids[1], "overlap: expected distinct worker PIDs")
            detail = {"worker_pids": pids}
    return {"case": mode, "seconds": time.monotonic() - started, **detail}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--out", type=Path, default=Path("_build/r8-parallel"))
    options = parser.parse_args()
    require(os.name == "nt", "Win64 is required for the parallel-process fixture")
    original = options.binary.resolve(strict=True)
    image = inspect_image(original, IMPORTS[CAPTURE], {"kernel32.dll": (
        "CreateJobObjectW", "CreateProcessW", "GetTickCount64", "WaitForSingleObject",
    )})
    require("CreateThread" not in image["import_symbols"]["kernel32.dll"], "fixture imports a worker thread API")
    options.out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="win64-", dir=options.out.resolve()))
    binary = work / "parallel worker 雪.exe"
    shutil.copyfile(original, binary)
    require(sha256_file(binary) == image["sha256"], "fixture copy differs from the inspected image")
    cases = ("overlap", "timeout-first", "timeout-second", "missing-first", "missing-second",
             "invalid-argument", "invalid-timeout")
    rows = [run_case(binary, work, mode) for mode in cases]
    report = work / "report.json"
    write_json_atomic(report, {"image": image, "rows": rows})
    print(report)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        print(f"parallel-process fixture: {error}", file=sys.stderr)
        raise SystemExit(1) from error
