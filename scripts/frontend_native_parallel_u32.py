#!/usr/bin/env python3
"""Exercise the Win64 scoped U32 workers and inspect their executable imports."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

from frontend_native_process import inspect_image, require
from repo_support import sha256_file, write_json_atomic


WORKER_IMPORTS = {"kernel32.dll": (
    "CreateEventW", "CreateThread", "GetCurrentThreadId", "GetExitCodeThread",
    "GetProcessHandleCount", "GetProcessHeaps", "HeapCreate", "HeapDestroy",
    "SetEvent", "VirtualProtect", "WaitForSingleObject",
)}
THREAD_IDS = re.compile(rb"workers ([1-9][0-9]*) ([1-9][0-9]*) ([1-9][0-9]*)")
ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/native_managed/source_parallel_u32.ouro"
REDUCER = ROOT / "runtime/platform/windows_parallel_reduce.ouro"


def replace_once(source, before, after):
    require(source.count(before) == 1, f"expected one fault site for {before!r}")
    return source.replace(before, after)


def rebase_imports(original, target, reducer):
    source = original.read_text(encoding="utf-8")
    imports, terminator, body = source.partition(";")
    require(terminator and imports.startswith("import "), f"missing import block in {original}")

    def relative_import(match):
        path = (original.parent / match[1]).resolve()
        destination = reducer if path == REDUCER else path
        return f'"{Path(os.path.relpath(destination, target.parent)).as_posix()}"'

    return re.sub(r'"([^"\n]+\.ouro)"', relative_import, imports) + terminator + body


def prepare_fault_sources(directory):
    snapshots = []
    for fault in ("second-launch", "join"):
        workspace = directory.resolve() / fault
        fixture = workspace / FIXTURE.relative_to(ROOT)
        reducer = workspace / REDUCER.relative_to(ROOT)
        input_source = rebase_imports(FIXTURE, fixture, reducer)
        runtime_source = rebase_imports(REDUCER, reducer, reducer)
        if fault == "second-launch":
            input_source = replace_once(input_source, 'parallel_probe_run "accept" one',
                                        'parallel_probe_run "second-launch-failure" one')
            runtime_source = replace_once(runtime_source, "let! second := parallel_thread_launch second_descriptor;",
                "let! count := raw_load_size_at second_descriptor (parallel_thread_length_offset one);\n"
                "               let! second := (if usize_equal count (usize_sub one one) then\n"
                "                 runtime_pure (RawPtr U8) (raw_null U8) else parallel_thread_launch second_descriptor);")
        else:
            runtime_source = replace_once(runtime_source,
                "let! status := windows_wait_process thread (parallel_thread_infinite one);",
                "let! status := runtime_pure U32 (parallel_thread_infinite one);")
        snapshots.append((fixture, input_source, reducer, runtime_source))
    for fixture, input_source, reducer, runtime_source in snapshots:
        reducer.parent.mkdir(parents=True, exist_ok=True)
        fixture.parent.mkdir(parents=True, exist_ok=True)
        reducer.write_text(runtime_source, encoding="utf-8")
        fixture.write_text(input_source, encoding="utf-8")
        print(fixture)


def execute_fixture(binary, mode):
    path = binary.resolve(strict=True)
    image = inspect_image(path, ("kernel32.dll",), WORKER_IMPORTS)
    result = subprocess.run([str(path)], stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    require(sha256_file(path) == image["sha256"], f"{mode}: executable changed during the probe")
    return image, result


def run_fixture(binary, mode, expected_reports):
    image, result = execute_fixture(binary, mode)
    require(result.returncode == 0 and not result.stderr,
            f"{mode}: exit={result.returncode}, stdout={result.stdout!r}, stderr={result.stderr!r}")
    lines = result.stdout.splitlines()
    require(len(lines) == expected_reports + 1 and lines[-1] == mode.encode("ascii"),
            f"{mode}: unexpected stdout {result.stdout!r}")
    workers = []
    for line in lines[:-1]:
        report = THREAD_IDS.fullmatch(line)
        require(report is not None, f"{mode}: missing Win64 thread IDs in {line!r}")
        controller, first, second = map(int, report.groups())
        require(len({controller, first, second}) == 3, f"{mode}: thread IDs overlap")
        workers.append({"controller": controller, "workers": [first, second]})
    return {"case": mode, "image": image, "threads": workers}


def run_join_fault(binary):
    image, result = execute_fixture(binary, "accept")
    require(result.returncode == 86 and not result.stdout and not result.stderr,
            f"join-fault: exit={result.returncode}, stdout={result.stdout!r}, stderr={result.stderr!r}")
    return {"case": "join-fault", "image": image, "exit_code": result.returncode}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-fault-sources", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--second-launch-fault-image", type=Path)
    parser.add_argument("--join-fault-image", type=Path)
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    images = options.binary or options.second_launch_fault_image or options.join_fault_image
    if options.prepare_fault_sources is not None:
        if images or options.out:
            parser.error("prepare source fixtures separately from executing images")
        prepare_fault_sources(options.prepare_fault_sources)
        return
    if options.binary is None or options.out is None:
        parser.error("--binary and --out are required when executing images")
    require(os.name == "nt", "Win64 is required for the scoped worker fixture")
    rows = [run_fixture(options.binary, "accept", 2)]
    if options.second_launch_fault_image is not None:
        rows.append(run_fixture(options.second_launch_fault_image, "second-launch-failure", 1))
    if options.join_fault_image is not None:
        rows.append(run_join_fault(options.join_fault_image))
    options.out.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(options.out, {"rows": rows})
    print(options.out)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        print(f"parallel U32 fixture: {error}", file=sys.stderr)
        raise SystemExit(1) from error
