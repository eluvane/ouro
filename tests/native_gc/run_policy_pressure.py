#!/usr/bin/env python3
"""Build and compare two GC credit floors with one checked Win64 workload."""

from __future__ import annotations

import argparse
import os
import platform
import statistics
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

ENTRY = "tests/native_gc/policy_pressure.ouro"
COLLECTOR = "runtime/managed_collect.ouro"
REFERENCE_FLOOR = b"let minimum : USize := usize_shift_left(one, raw_size_to_u32 (usize_add(eight, usize_add eight four))) in"
LARGER_FLOOR = b"let minimum : USize := usize_shift_left(one, raw_size_to_u32 (usize_add(usize_add eight eight, usize_add four (usize_add one one)))) in"
POLICIES = {"floor-1mib": 1 << 20, "floor-4mib": 1 << 22}
HEADER = struct.Struct("<8Q")
SAMPLE = struct.Struct("<2Q")
ALLOCATIONS = 65536
LIVE_OBJECTS = 128
LIVE_BYTES = LIVE_OBJECTS * 64
OBJECT_CHARGE = 4096


def snapshot() -> dict[str, bytes]:
    from frontend_regen import capture_unit_inputs

    captured = {}

    def read_source(path: Path) -> bytes:
        unit = path.resolve().relative_to(ROOT).as_posix()
        captured[unit] = path.read_bytes()
        return captured[unit]

    graph, _ = capture_unit_inputs([ENTRY], read_source=read_source)
    return {unit: captured[unit] for unit in graph[ENTRY]}


def build(
    producer: Path,
    wsl_producer: str | None,
    work: Path,
    sources: dict[str, bytes],
    larger_floor: bool,
) -> dict:
    from frontend_native_process import inspect_image
    from repo_support import sha256_file

    for unit, source in sources.items():
        destination = work / unit
        destination.parent.mkdir(parents=True, exist_ok=True)
        if unit == COLLECTOR and larger_floor:
            source = source.replace(REFERENCE_FLOOR, LARGER_FLOOR, 1)
        destination.write_bytes(source)
    command = (
        [str(producer)]
        if wsl_producer is None
        else [
            "wsl",
            "--cd",
            str(work),
            "--exec",
            "timeout",
            "240s",
            wsl_producer,
        ]
    )
    command.extend([ENTRY, "pressure.exe"])
    subprocess.run(command, cwd=work, timeout=250, check=True)
    image = inspect_image(
        work / "pressure.exe",
        ["kernel32.dll"],
        {
            "kernel32.dll": {
                "HeapAlloc",
                "HeapFree",
                "HeapDestroy",
                "QueryPerformanceCounter",
            },
        },
    )
    return {
        "argv": command,
        "cwd": str(work),
        "image": image,
        "collector_sha256": sha256_file(work / COLLECTOR),
    }


def schedule(floor: int) -> tuple[list[int], int, int]:
    credit_bytes = grant_bytes = max(floor, LIVE_BYTES + LIVE_OBJECTS * OBJECT_CHARGE)
    requested_bytes = LIVE_BYTES
    total_requested_bytes = 0
    before_collection_bytes = []
    for index in range(ALLOCATIONS):
        allocation_bytes = 16384 if index % 64 == 0 else 40
        charge_bytes = allocation_bytes + OBJECT_CHARGE
        if credit_bytes < charge_bytes:
            before_collection_bytes.append(requested_bytes)
            requested_bytes = LIVE_BYTES
            credit_bytes = grant_bytes
        credit_bytes = max(0, credit_bytes - charge_bytes)
        requested_bytes += allocation_bytes
        total_requested_bytes += allocation_bytes
    return before_collection_bytes, requested_bytes, total_requested_bytes


def run_image(image: Path) -> tuple[int, bytes, bytes, float, int]:
    from memory_watch import read_rss_kb_win

    started = time.perf_counter()
    deadline = started + 60
    peak_working_set_kib = 0
    with subprocess.Popen(
        [str(image)],
        cwd=image.parent,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process:
        try:
            while True:
                peak_working_set_kib = max(
                    peak_working_set_kib, read_rss_kb_win(process.pid)
                )
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    raise ValueError(f"{image}: native pressure test timed out")
                try:
                    stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)
        return (
            process.returncode,
            stdout,
            stderr,
            time.perf_counter() - started,
            peak_working_set_kib,
        )


def run(work: Path, floor: int) -> dict:
    from repo_support import sha256_bytes

    exit_code, report, stderr, wall_s, peak_working_set_kib = run_image(work / "pressure.exe")
    if exit_code != 42 or stderr:
        raise ValueError(f"{work.name}: exit {exit_code}, stderr {stderr!r}")
    if peak_working_set_kib <= 0:
        raise ValueError(f"{work.name}: no native process working-set samples")
    expected_collection_bytes, expected_final_bytes, total_requested_bytes = schedule(floor)
    if len(report) != HEADER.size + SAMPLE.size * len(expected_collection_bytes):
        raise ValueError(f"{work.name}: unexpected pressure report length {len(report)}")
    (ticks_per_second, elapsed_ticks, collections, final_requested_bytes, graph_checksum,
     live_bytes, allocations, recovered_bytes) = HEADER.unpack_from(report)
    expected_header_fields = (
        len(expected_collection_bytes),
        expected_final_bytes,
        LIVE_OBJECTS * (LIVE_OBJECTS + 1) // 2,
        LIVE_BYTES,
        ALLOCATIONS,
        0,
    )
    if (
        (collections, final_requested_bytes, graph_checksum, live_bytes, allocations, recovered_bytes)
        != expected_header_fields
        or not ticks_per_second
        or not elapsed_ticks
    ):
        raise ValueError(
            f"{work.name}: unexpected pressure report header {HEADER.unpack_from(report)}"
        )
    trace = list(SAMPLE.iter_unpack(report[HEADER.size :]))
    pause_ticks = sorted(ticks for _, ticks in trace)
    if (
        [requested_bytes for requested_bytes, _ in trace] != expected_collection_bytes
        or pause_ticks[0] == 0
        or sum(pause_ticks) > elapsed_ticks
    ):
        raise ValueError(
            f"{work.name}: collection trace differs from the pressure schedule"
        )
    return {
        "exit_code": exit_code,
        "stdout_sha256": sha256_bytes(report),
        "wall_s": wall_s,
        "pressure_s": elapsed_ticks / ticks_per_second,
        "peak_sampled_working_set_kib": peak_working_set_kib,
        "allocations": allocations,
        "allocation_requested_bytes": total_requested_bytes,
        "peak_allocated_requested_bytes": max(final_requested_bytes, max(expected_collection_bytes)),
        "retained_live_requested_bytes": live_bytes,
        "recovered_requested_bytes": recovered_bytes,
        "graph_checksum": graph_checksum,
        "collections": collections,
        "counter_frequency": ticks_per_second,
        "trace": trace,
        "pause_median_ms": 1000 * statistics.median(pause_ticks) / ticks_per_second,
        "pause_p95_ms": 1000 * pause_ticks[(95 * len(pause_ticks) - 1) // 100] / ticks_per_second,
        "pause_max_ms": 1000 * pause_ticks[-1] / ticks_per_second,
    }


def measure(work: Path) -> dict:
    samples = {case: [] for case in POLICIES}
    for trial in range(4):
        cases = POLICIES if trial % 2 == 0 else reversed(POLICIES)
        for case in cases:
            sample = run(work / case, POLICIES[case])
            sample["warmup"] = trial == 0
            samples[case].append(sample)
            print(
                f"{case} run {trial}: {sample['pressure_s']:.3f} s, {sample['collections']} collections, "
                f"{sample['peak_allocated_requested_bytes']} peak requested bytes",
                flush=True,
            )
    return samples


def main() -> int:
    sys.path.insert(0, str(ROOT / "scripts"))
    from repo_support import sha256_bytes, sha256_file, write_json_atomic

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--producer",
        type=Path,
        required=True,
        help="checked source-only native build driver",
    )
    parser.add_argument(
        "--wsl",
        action="store_true",
        help="run the producer in WSL, then execute the PEs on Windows",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="new directory for images, input copies and report",
    )
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("the test requires native execution on Windows")
    work = args.out.resolve()
    producer = args.producer.resolve(strict=True)
    producer_hash = sha256_file(producer)
    try:
        work.mkdir(parents=True)
        wsl_producer = None
        if args.wsl:
            wsl_producer = subprocess.check_output(
                ["wsl", "--exec", "wslpath", "-a", str(producer)], text=True, timeout=15
            ).strip()
        sources = snapshot()
        if sources[COLLECTOR].count(REFERENCE_FLOOR) != 1:
            raise ValueError("reference GC credit floor changed")
        builds = {
            case: build(
                producer, wsl_producer, work / case, sources, floor != (1 << 20)
            )
            for case, floor in POLICIES.items()
        }
        if len(
            {build_result["image"]["sha256"] for build_result in builds.values()}
        ) != len(POLICIES):
            raise ValueError("the two credit floors produced identical images")
        samples = measure(work)
        if sha256_file(producer) != producer_hash:
            raise ValueError("native build driver changed during comparison")
        for case, proof in builds.items():
            if sha256_file(work / case / "pressure.exe") != proof["image"]["sha256"]:
                raise ValueError(f"{case}: image changed during comparison")
        write_json_atomic(
            work / "report.json",
            {
                "kind": "ouro.native-gc-policy-pressure.v1",
                "host": platform.platform(),
                "producer": {"path": str(producer), "sha256": producer_hash},
                "inputs": {unit: sha256_bytes(data) for unit, data in sources.items()},
                "credit_floors": POLICIES,
                "builds": builds,
                "samples": samples,
                "memory_metric": "maximum sampled working set of the Windows PE process",
            },
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"native GC policy pressure: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
