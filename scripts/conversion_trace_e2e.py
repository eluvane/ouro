#!/usr/bin/env python3
"""Verify and time full checks with the reference and hybrid conversion engines."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import platform
import re
import stat
from statistics import median
from subprocess import SubprocessError
import sys
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

import conversion_trace as trace
from ourosmith.limits import clean_env, run_limited_bytes
from repo_support import sha256_bytes, write_json_atomic

if TYPE_CHECKING:
    from collections.abc import Sequence

REPORT_KIND = "ouro.conversion-trace-e2e.v1"
STATS_KIND = "ouro.conversion-engine-stats.v1"
ENGINE_ENV = "OURO_CONVERSION_ENGINE"
STATS_ENV = "OURO_CONVERSION_STATS"
TIMING_ENV = "OURO_CONVERSION_TIMING"
MAX_STATS_BYTES = 4096
MAX_SAMPLES = 20
MAX_TIMEOUT_S = 3600
MODES = ("baseline", "reference", "hybrid")
# Every three rounds balance positions. Reference and hybrid alternate order.
ORDERS = (
    ("baseline", "reference", "hybrid"),
    ("hybrid", "baseline", "reference"),
    ("reference", "hybrid", "baseline"),
    ("hybrid", "reference", "baseline"),
    ("reference", "baseline", "hybrid"),
    ("baseline", "hybrid", "reference"),
)
CANDIDATE = ("equal", "unequal", "unsupported", "exhausted")
OUTCOMES = ("normalized_true", "normalized_false", "exhausted",
            *(f"malformed_{index}" for index in range(len(trace.FAULTS))))
STATS_FIELDS = {"kind", "mode", "queries", "reference_calls", "candidate", "outcomes", "digest", "timing_ns"}
FNV_OFFSET = "cbf29ce484222325"


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    trace.require(len(fields) == len(pairs), "duplicate statistics field")
    return fields


def uint64(value: object) -> bool:
    return trace.integer(value, 0, trace.MAX_ORDINAL)


def counter_list(value: object, size: int) -> bool:
    return isinstance(value, list) and len(value) == size and all(map(uint64, value))


def engine_stats(path: Path, mode: str, *, clocked: bool) -> dict:
    try:
        info = path.lstat()
        trace.require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_STATS_BYTES,
                      "statistics must be a nonempty regular file within the byte budget")
        with path.open("rb") as stream:
            data = stream.read(MAX_STATS_BYTES + 1)
        trace.require(len(data) == info.st_size and trace.stat_identity(info) == trace.stat_identity(path.lstat())
                      and data.endswith(b"\n") and data.count(b"\n") == 1,
                      "statistics changed during reading or have no single complete JSON line")
        row = json.loads(data.decode("ascii"), parse_int=trace.parse_int, object_pairs_hook=unique_fields)
        trace.require(isinstance(row, dict) and row.keys() == STATS_FIELDS and row["kind"] == STATS_KIND
                      and row["mode"] == mode, "invalid statistics kind, fields or mode")
        queries, reference_calls = row["queries"], row["reference_calls"]
        candidate_counts, outcome_counts = row["candidate"], row["outcomes"]
        trace.require(uint64(queries) and uint64(reference_calls) and counter_list(candidate_counts, len(CANDIDATE))
                      and counter_list(outcome_counts, len(OUTCOMES)), "invalid statistics counters")
        trace.require(sum(outcome_counts) == queries, "outcome counters do not sum to queries")
        trace.require(sum(candidate_counts) == (0 if mode == "reference" else queries),
                      "candidate counters do not match engine mode and queries")
        fallbacks = candidate_counts[2] + candidate_counts[3]
        trace.require(reference_calls == (fallbacks if mode == "hybrid" else queries),
                      "reference calls do not match engine mode and fallbacks")
        trace.require(candidate_counts[0] <= outcome_counts[0] and candidate_counts[1] <= outcome_counts[1],
                      "candidate decisions exceed matching outcomes")
        digest = row["digest"]
        trace.require(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{16}", digest) is not None
                      and (queries > 0 or digest == FNV_OFFSET), "invalid outcome digest")
        timing_ns = row["timing_ns"]
        if clocked:
            trace.require(counter_list(timing_ns, 2) and (mode != "reference" or timing_ns[1] == 0)
                          and (queries > 0 or timing_ns == [0, 0]), "invalid diagnostic timing counters")
        else:
            trace.require(timing_ns is None, "unexpected per-call timing in an unclocked run")
    except FileNotFoundError as error:
        raise ValueError(f"{path.name}: missing engine statistics, so query coverage is unavailable") from error
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"{path.name}: {error}") from error
    return {**row, "candidate": dict(zip(CANDIDATE, candidate_counts, strict=True)),
            "outcomes": dict(zip(OUTCOMES, outcome_counts, strict=True))}


def measurement_host() -> dict:
    host = {"system": platform.system(), "release": platform.release(), "machine": platform.machine(),
            "logical_cpus": os.cpu_count(), "python": platform.python_version()}
    if hasattr(os, "sched_getaffinity"):
        host["cpu_affinity"] = sorted(os.sched_getaffinity(0))
    elif os.name == "nt":
        from conversion_trace_windows import processor_limits
        _, allowed, _ = processor_limits(1)
        host["cpu_affinity"] = [index for index in range(allowed.bit_length()) if allowed & (1 << index)]
    if sys.platform == "linux":
        membership = Path("/proc/self/cgroup")
        if membership.is_file():
            path = next((line[3:] for line in membership.read_text().splitlines() if line.startswith("0::/")), None)
            if path is not None and ".." not in Path(path).parts:
                group = Path("/sys/fs/cgroup") / path.lstrip("/")
                host["cgroup_v2"] = {field: (group / field).read_text().strip()
                                     for field in ("cpu.max", "memory.max", "memory.swap.max", "pids.max")
                                     if (group / field).is_file()}
    return host


def measure(root: Path, baseline: Path, instrumented: Path, output: Path, *,
            samples: int = 6, timeout: float = 120, memory_mib: int = 4096) -> dict:
    trace.require(trace.integer(samples, 1, MAX_SAMPLES), f"samples must be between 1 and {MAX_SAMPLES}")
    trace.require(0 < timeout <= MAX_TIMEOUT_S, f"timeout must be positive and at most {MAX_TIMEOUT_S} seconds")
    trace.require(trace.integer(memory_mib, 1, trace.MAX_INT), "a positive memory limit is required")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    report_path = output / "report.json"
    runs: dict[str, dict] = {}
    raw_samples: list[dict] = []
    report = {
        "kind": REPORT_KIND, "status": "failed", "root": str(root), "runs": runs, "samples": raw_samples,
        "limits": {"timeout_s": timeout, "memory_mib": memory_mib, "stats_bytes": MAX_STATS_BYTES,
                   "log_bytes_per_stream": trace.MAX_LOG_BYTES},
        "host": measurement_host(),
        "timing": {
            "scope": "Host wall time includes the bounded launcher, checker startup, source collection and check, "
                     "process exit and output capture.",
            "clock": "time.perf_counter", "sequential": True, "fresh_processes": True,
            "entry": "single-root", "tracing": False, "per_call_timing": False,
            "source_cache": "Shared private source copy with preflight reads and no cache flush.",
            "requested_samples": samples,
        },
    }
    phase = "input validation"
    try:
        root_name = trace.source_root_name(root)
        report["root"] = root_name
        baseline = baseline.resolve(strict=True)
        instrumented = instrumented.resolve(strict=True)
        for image in (baseline, instrumented):
            trace.require(image.is_file() and (os.name != "nt" or image.suffix.lower() not in {".bat", ".cmd"}),
                          f"expected a checker executable file ({image})")
        phase = "build provenance"
        build = trace.build_provenance(baseline, instrumented)
        report["build"] = build
        base_env = clean_env()
        expected_verdict = None
        expected_stats = None
        phase = "source snapshot"
        with TemporaryDirectory(prefix=".source-", dir=output) as temporary:
            staged = Path(temporary)
            closure = trace.source_snapshot(root_name, copy_to=staged)
            report["source_closure"] = closure
            trace.require(trace.source_snapshot(root_name, source_dir=staged) == closure,
                          "staged source closure differs")

            def check(label: str, mode: str, arguments: list[str], *, clocked: bool = False,
                      timed: bool = False) -> dict:
                nonlocal phase, expected_verdict
                phase = label
                env = base_env.copy()
                image = baseline if mode == "baseline" else instrumented
                stats_path = output / f"{label}.stats.json"
                if mode != "baseline":
                    env.update({ENGINE_ENV: mode, STATS_ENV: str(stats_path)})
                    if clocked:
                        env[TIMING_ENV] = "1"
                result = run_limited_bytes([str(image), *arguments], cwd=staged, env=env,
                                           timeout_s=timeout, memory_mb=memory_mib)
                record = {"mode": mode, "status": result.status, "returncode": result.returncode}
                runs[label] = record
                for stream, data in (("stdout", result.stdout), ("stderr", result.stderr)):
                    record[stream] = {"bytes": len(data), "sha256": sha256_bytes(data)}
                    if label == "baseline" and len(data) <= trace.MAX_LOG_BYTES:
                        stream_path = output / f"baseline.{stream}"
                        stream_path.write_bytes(data)
                        record[stream]["path"] = stream_path.name
                detail = result.stderr[:1024].decode("utf-8", errors="backslashreplace").strip()
                trace.require(result.status == "ok", f"checker {result.status} (exit {result.returncode}): {detail}")
                trace.require(result.returncode != 125, f"conversion engine failed (exit 125): {detail}")
                trace.require(max(len(result.stdout), len(result.stderr)) <= trace.MAX_LOG_BYTES,
                              "checker output exceeds the capture budget")
                trace.verify_run(label, {
                    "status": "ok" if result.returncode == 0 else "failed", "returncode": result.returncode,
                    "stdout": result.stdout.decode("utf-8", errors="surrogateescape"),
                    "stderr": result.stderr.decode("utf-8", errors="surrogateescape"), "output_truncated": False,
                }, record, root=root_name)
                verdict = result.returncode, result.stdout, result.stderr
                if expected_verdict is None:
                    expected_verdict = verdict
                else:
                    trace.require(verdict == expected_verdict, "checker return code, stdout or stderr differs from baseline")
                if mode != "baseline":
                    stats = engine_stats(stats_path, mode, clocked=clocked)
                    record["stats"] = stats
                    record["stats_path"] = stats_path.name
                    trace.require(stats["queries"] > 0, "zero conversion queries provide no coverage")
                    if expected_stats is not None:
                        for key in ("queries", "outcomes", "digest"):
                            trace.require(stats[key] == expected_stats[key], f"{key} differs from verified reference outcomes")
                        if mode != "reference":
                            trace.require(stats["candidate"] == expected_stats["candidate"],
                                          "candidate counters differ from verification")
                if timed or clocked:
                    trace.require(math.isfinite(result.elapsed_s) and result.elapsed_s > 0, "invalid wall time")
                    wall_ns = round(result.elapsed_s * 1_000_000_000)
                    trace.require(wall_ns > 0, "invalid wall time at nanosecond resolution")
                    record["wall_ns" if timed else "diagnostic_wall_ns"] = wall_ns
                return record

            normal = [root_name]
            guarded = ["--snapshot", root_name, *(file["path"] for file in closure["files"])]
            report["checker_exit"] = check("baseline", "baseline", normal)["returncode"]
            check("snapshot", "baseline", guarded)
            expected_stats = check("verify", "verify", normal)["stats"]
            check("diagnostic-reference", "reference", normal, clocked=True)
            check("diagnostic-verify", "verify", normal, clocked=True)

            for index in range(samples):
                order = ORDERS[index % len(ORDERS)]
                wall_ns = {}
                for mode in order:
                    label = f"sample-{index + 1:02d}-{mode}"
                    wall_ns[mode] = check(label, mode, normal, timed=True)["wall_ns"]
                raw_samples.append({"index": index + 1, "order": list(order), "wall_ns": wall_ns})

            phase = "input recheck"
            trace.require(trace.source_snapshot(root_name, source_dir=staged) == closure,
                          "staged source closure changed during the checks")
            trace.require(trace.source_snapshot(root_name) == closure, "source closure changed during the checks")
            trace.require(trace.build_provenance(baseline, instrumented) == build,
                          "build artifacts changed during the checks")

        candidate = expected_stats["candidate"]
        fallbacks = candidate["unsupported"] + candidate["exhausted"]
        queries = expected_stats["queries"]
        report["coverage"] = {
            "queries": queries, "candidate": candidate, "candidate_decisions_verified": queries - fallbacks,
            "hybrid_fallbacks": fallbacks, "hybrid_fallback_rate": fallbacks / queries,
            "outcomes": expected_stats["outcomes"], "outcome_digest": expected_stats["digest"],
        }
        report["median_wall_ns"] = {mode: median(sample["wall_ns"][mode] for sample in raw_samples) for mode in MODES}
        report["paired_hybrid_delta_ns"] = {}
        for control in ("baseline", "reference"):
            deltas = [sample["wall_ns"]["hybrid"] - sample["wall_ns"][control] for sample in raw_samples]
            report["paired_hybrid_delta_ns"][control] = {
                "median": median(deltas), "min": min(deltas), "max": max(deltas),
                "faster_rounds": sum(delta < 0 for delta in deltas),
            }
        report["status"] = "complete"
    except (OSError, ValueError, RuntimeError, SubprocessError) as error:
        report["error"] = {"phase": phase, "message": str(error)}
        write_json_atomic(report_path, report)
        raise ValueError(f"{report['root']} {phase}: {error}") from error
    write_json_atomic(report_path, report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--baseline", type=Path, required=True, help="uninstrumented checker executable")
    parser.add_argument("--instrumented", type=Path, required=True, help="checker executable with engine hooks")
    parser.add_argument("--root", type=Path, action="append", required=True, help="single repository Ouro root")
    parser.add_argument("--out", type=Path, required=True, help="fresh report directory")
    parser.add_argument("--samples", type=int, default=6, help=f"timed rounds across all three modes (1 to {MAX_SAMPLES})")
    parser.add_argument("--timeout", type=float, default=120, help=f"seconds per checker process (up to {MAX_TIMEOUT_S})")
    parser.add_argument("--memory-mib", type=int, default=4096, help="memory limit per checker process")
    args = parser.parse_args(argv)
    if len(args.root) != 1:
        parser.error("--root must be specified exactly once")
    try:
        measure(args.root[0], args.baseline, args.instrumented, args.out,
                samples=args.samples, timeout=args.timeout, memory_mib=args.memory_mib)
    except (OSError, ValueError) as error:
        print(f"CONVERSION_TRACE_E2E failed ({error})", file=sys.stderr)
        return 1
    print(f"CONVERSION_TRACE_E2E complete report={args.out / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
