"""Run the complete compiler suite using the native inventory's shards."""
from __future__ import annotations

import argparse
from bisect import bisect_left
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from heapq import nlargest
from itertools import pairwise
import json
import os
from pathlib import Path
from queue import SimpleQueue
import re
import shutil
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from typing import TYPE_CHECKING

from local_scheduler import (
    Allocation, CheckoutSnapshot, DEFAULT_JOBS, JOBS_ENV, MEMORY_ENV, Task,
    available_memory_mib, bounded_jobs, positive_integer, run_tasks,
)
from repo_support import finite_number, hash_json, write_json_atomic

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from ourosmith.limits import RunBytesResult

ROOT = Path(__file__).resolve().parents[1]
COMPILER_SHARDS = 16
SHARD_MEMORY_MIB = 3072
SHARD_PREWARM_MEMORY_MIB = 2 * SHARD_MEMORY_MIB
SHARD_PREWARM_ENV = "OURO_CI_COMPILER_SHARD_PREWARM"
SUITE_CACHE_MISS_ENV = "OURO_CI_SUITE_CACHE_MISS"
# Match the compiler fixture timeout in tools/test/process_model.ouro.
SHARD_PREWARM_TIMEOUT_S = 1800
WINDOWS_PREWARM_TIMEOUT_S = 1200
SHARD_REPORT_KIND = "ouro.compiler-shards.v1"
FIXTURE_REPORT_KIND = "ouro.compiler-shard-result.v1"
PROFILE_KIND = "ouro.compiler-shard-profile.v1"
PROFILE_REPORT_KIND = PROFILE_KIND
PREPARATION_PHASE_FIELDS = ("prewarm_ns", "check_ns", "build_ns")
RSS_SAMPLE_INTERVAL_S = 0.5
TIMING_REPORT_LIMIT = 8
TIMING_REPORT_MAX_BYTES = 256 * 1024
# Allow one coarse last-write timestamp tick outside the monotonic sample windows.
PHASE_CLOCK_QUANTUM_NS = 20_000_000
PHASE_CLOCK_RETRY_WINDOW_NS = 1_000_000_000
PHASE_CLOCK_RETRY_DELAY_S = 0.01
PHASE_CLOCK_SAMPLE_INTERVAL_S = 30
# Bound the interval in which a filesystem clock adjustment can go unobserved.
PHASE_CLOCK_MAX_GAP_NS = 2 * PHASE_CLOCK_SAMPLE_INTERVAL_S * 1_000_000_000


@dataclass(frozen=True, slots=True)
class PhaseClockReading:
    mtime_ns: int
    before_ns: int
    after_ns: int
    device: int

    @property
    def midpoint_ns(self) -> int:
        return (self.before_ns + self.after_ns) // 2


@dataclass(slots=True)
class FixtureTiming:
    start: PhaseClockReading | None = None
    finish: PhaseClockReading | None = None
    checkpoints: list[PhaseClockReading] = field(default_factory=list)
    native_interval: tuple[int, int] | None = None
    previous_logs: dict[Path, tuple[int, int, int, int, int]] = field(default_factory=dict)
    error: str | None = None


def fixture_plan(root: Path) -> dict[str, list[str]]:
    from ci_gate import compiler_fixture_roots, compiler_shard_entries

    inventory = compiler_fixture_roots(root)
    return {f"compiler-checking-{index}": compiler_shard_entries(inventory, index)
            for index in range(1, COMPILER_SHARDS + 1)}


def _preprocess_allocations(entry: str, unit_count: int, trace: bytes) -> list[int]:
    before = b"before-unit-list"
    unit = b"frontend-after-preprocess-unit"
    after = b"frontend-after-preprocess"
    markers = []
    for line in trace.splitlines():
        match = re.fullmatch(rb"OURO_MEM_HEAP label=(\S+) .+ total_alloc_bytes=(\d+) reclaimed_bytes=\d+", line)
        if match is None:
            raise ValueError(f"{entry}: unexpected compiler trace: {line[:160]!r}")
        if match[1] in (before, unit, after):
            markers.append((match[1], int(match[2])))
        elif markers and markers[-1][0] != after:
            raise ValueError(f"{entry}: unexpected phase during preprocessing: {match[1]!r}")
    if [label for label, _ in markers] != [before, *([unit] * unit_count), after]:
        raise ValueError(f"{entry}: incomplete or out-of-order preprocessing trace for {unit_count} units")
    cumulative_bytes = [total for _, total in markers]
    allocated_bytes = [end - start for start, end in pairwise(cumulative_bytes)]
    if any(delta < 0 for delta in allocated_bytes):
        raise ValueError(f"{entry}: decreasing compiler allocation counter")
    # The final marker closes the trace after the last unit. Its delta has no unit.
    return allocated_bytes[:-1]


def profile_preprocessing(root: Path, compiler: Path, entries: Sequence[str]) -> dict:
    from frontend_regen import capture_unit_inputs, ouro1_cmd
    from ourosmith.limits import run_limited_bytes
    from repo_support import decode_source_text, sha256_file
    from selfhost_module_cache import quoted_import_targets

    entries = [Path(name.replace("\\", "/")).as_posix() for name in entries]
    if not entries or len(entries) != len(set(entries)):
        raise ValueError("provide each preprocessing root once")
    root = root.resolve()
    compiler = compiler.resolve(strict=True)
    compiler_hash = sha256_file(compiler)
    fuel = 999999
    visits: dict[str, list[int | None]] = {}
    fixtures = []
    with tempfile.TemporaryDirectory(prefix="ouro-preprocess-") as temporary:
        snapshot = Path(temporary)

        def read_source(path: Path) -> bytes:
            if not path.resolve().is_relative_to(root):
                raise ValueError(f"preprocessing source outside repository: {path}")
            return path.read_bytes()

        def freeze_source(data: bytes, name: str) -> list[str]:
            path = Path(name)
            if path.anchor or ".." in path.parts:
                raise ValueError(f"preprocessing profile requires a repository-relative source: {name}")
            target = snapshot / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return quoted_import_targets(decode_source_text(data), name)

        closures, sources = capture_unit_inputs(entries, source_root=root, parse_bytes=freeze_source, read_source=read_source)
        for entry, units in closures.items():
            command = [*ouro1_cmd(compiler), "check", entry, str(fuel)]
            for path in units:
                command.extend(("--unit", path))
            result = run_limited_bytes(command, cwd=snapshot, env={**os.environ, "OURO_MEM_TRACE": "1"},
                                       timeout_s=SHARD_PREWARM_TIMEOUT_S, memory_mb=SHARD_MEMORY_MIB)
            if result.status != "ok" or result.returncode != 0 or result.stdout != b"CHECK_OK\n":
                raise ValueError(f"{entry}: compiler check {result.status}, exit {result.returncode}: "
                                 f"{result.stdout[-160:]!r} {result.stderr[-320:]!r}")
            unit_allocated_bytes = _preprocess_allocations(entry, len(units), result.stderr)
            # The host preprocesses the last --unit first. That delta includes input-list construction and heap setup.
            for path, allocated_bytes in zip(reversed(units), [None, *unit_allocated_bytes[1:]], strict=True):
                visits.setdefault(path, []).append(allocated_bytes)
            fixtures.append({"fixture": entry, "unit_visits": len(units), "check_elapsed_s": result.elapsed_s,
                             "ordered_inputs_sha256": hash_json([(path, sources[path].sha256) for path in units]),
                             "setup_and_root_allocated_bytes": unit_allocated_bytes[0],
                             "imports_allocated_bytes": sum(unit_allocated_bytes[1:])})
        for path, digest in sources.items():
            if sha256_file(snapshot / path) != digest.sha256:
                raise ValueError(f"{path}: frozen preprocessing source changed during profiling")
    if sha256_file(compiler) != compiler_hash:
        raise ValueError("compiler changed during preprocessing profile")
    repeated = []
    for path, samples in visits.items():
        if len(samples) > 1:
            measured = [size for size in samples[1:] if size is not None]
            repeated.append({"unit": path, "source_sha256": sources[path].sha256, "visits": len(samples),
                             "measured_repeat_visits": len(measured), "repeat_allocated_bytes": sum(measured)})
    repeated.sort(key=lambda row: (-row["repeat_allocated_bytes"], row["unit"]))
    total = sum(map(len, visits.values()))
    return {"kind": "ouro.compiler-preprocess-profile.v1", "compiler_sha256": compiler_hash, "fuel": fuel,
            "unit_visits": total, "distinct_units": len(visits), "repeat_visits": total - len(visits),
            "measured_repeat_visits": sum(row["measured_repeat_visits"] for row in repeated),
            "repeat_allocated_bytes": sum(row["repeat_allocated_bytes"] for row in repeated),
            "fixtures": fixtures, "repeated_units": repeated}


def _p95(values: Sequence[int]) -> int:
    # Interpolate between adjacent ranks. With 16 shards, nearest rank would always be the maximum.
    ordered = sorted(values)
    low, fraction = divmod(95 * (len(ordered) - 1), 100)
    return ordered[low] + ((ordered[min(low + 1, len(ordered) - 1)] - ordered[low]) * fraction + 50) // 100


def _pair_peak(entries: Sequence[str], rss: dict[str, int]) -> int:
    return sum(nlargest(2, (rss[path] for path in entries)))


def _balanced_fixture_shards(inventory: Sequence[str], costs: dict[str, int],
                             dependencies: dict[str, set[str]], shard_count: int, rss: dict[str, int]) -> list[list[str]]:
    from ci_gate import compiler_shard_entries

    isolated = compiler_shard_entries(inventory, COMPILER_SHARDS)
    regular = inventory[:-1]
    regular_count = shard_count - 1
    if (not 1 <= regular_count <= len(regular) or len(inventory) != len(set(inventory))
            or set(inventory) != costs.keys() or set(inventory) != dependencies.keys()
            or any(type(cost) is not int or cost <= 0 for cost in costs.values())
            or (rss and (rss.keys() != costs.keys() or any(type(peak) is not int or peak <= 0 for peak in rss.values())))):
        raise ValueError("fixture costs must cover each current compiler fixture exactly once")
    if shard_count == COMPILER_SHARDS:
        previous = [compiler_shard_entries(inventory, index) for index in range(1, COMPILER_SHARDS)]
    else:
        previous = [list(regular[index::regular_count]) for index in range(regular_count)]
    capacities = [len(shard) for shard in previous]
    shards: list[list[str]] = [[] for _ in capacities]
    loads = [0] * len(shards)
    shared: list[set[str]] = [set() for _ in capacities]
    limit_kib = SHARD_PREWARM_MEMORY_MIB * 1024
    for path in sorted(regular, key=lambda entry: (-costs[entry], -rss.get(entry, 0), entry)):
        available = (i for i, shard in enumerate(shards) if len(shard) < capacities[i])

        def rank(i: int, entry: str = path) -> tuple:
            peak = _pair_peak([*shards[i], entry], rss) if rss else 0
            return (max(0, peak - limit_kib), loads[i], peak, -len(shared[i].intersection(dependencies[entry])), len(shards[i]), i)

        selected = min(available, key=rank)
        shards[selected].append(path)
        loads[selected] += costs[path]
        shared[selected].update(dependencies[path])
    previous_loads = [sum(costs[path] for path in shard) for shard in previous]
    previous_imports = sum(len(set().union(*(dependencies[path] for path in shard))) for shard in previous)
    peak = max((_pair_peak(group, rss) for group in shards), default=0) if rss else 0
    previous_peak = max((_pair_peak(group, rss) for group in previous), default=0) if rss else 0
    if (peak > previous_peak or (sorted(loads, reverse=True), peak, sum(map(len, shared)))
            >= (sorted(previous_loads, reverse=True), previous_peak, previous_imports)):
        return [*previous, isolated]
    return [*shards, isolated]


def balanced_fixture_order(inventory: Sequence[str], costs: dict[str, int],
                           dependencies: dict[str, set[str]], *, rss: dict[str, int] | None = None) -> list[str]:
    *regular, isolated = _balanced_fixture_shards(inventory, costs, dependencies, COMPILER_SHARDS, rss or {})
    # The native selector takes every fifteenth regular row from the committed inventory.
    return [shard[slot] for slot in range(max(map(len, regular))) for shard in regular if slot < len(shard)] + isolated


def _timing_candidates(out: Path) -> Iterator[tuple[int, str, Path]]:
    try:
        with os.scandir(out.parent) as entries:
            for entry in entries:
                if entry.name == out.name or not entry.name.startswith("run."):
                    continue
                try:
                    directory = entry.stat(follow_symlinks=False)
                    if (not S_ISDIR(directory.st_mode)
                            or getattr(directory, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
                        continue
                    path = Path(entry.path) / "shards.json"
                    info = path.lstat()
                except OSError:
                    continue
                if S_ISREG(info.st_mode) and info.st_size <= TIMING_REPORT_MAX_BYTES:
                    yield info.st_mtime_ns, entry.name, path
    except OSError:
        return


def _unique_timing_report_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate shard timing report field")
    return fields


def _fixture_costs(shard: dict, expected: list[str], path: Path, rss: dict[str, int]) -> dict[str, int]:
    samples = shard.get("fixture_costs")
    if not isinstance(samples, list) or len(samples) != len(expected):
        raise ValueError(f"{path}: missing compiler fixture measurements")
    costs = {}
    for entry, sample in zip(expected, samples, strict=True):
        if not isinstance(sample, dict) or sample.get("fixture") != entry:
            raise ValueError(f"{path}: invalid cost for {entry}")
        prepare_ns, run_ns = sample.get("prepare_ns"), sample.get("run_ns")
        if type(prepare_ns) is not int or type(run_ns) is not int or min(prepare_ns, run_ns) < 0 or prepare_ns + run_ns == 0:
            raise ValueError(f"{path}: invalid phase timing for {entry}")
        if any(field in sample for field in PREPARATION_PHASE_FIELDS):
            phase_durations_ns = [sample.get(field) for field in PREPARATION_PHASE_FIELDS]
            if any(type(value) is not int or value < 0 for value in phase_durations_ns) or sum(phase_durations_ns) != prepare_ns:
                raise ValueError(f"{path}: preparation phases differ from total for {entry}")
        costs[entry] = prepare_ns + run_ns
        peak_rss_kib = sample.get("sampled_peak_rss_kib")
        if peak_rss_kib is not None:
            if type(peak_rss_kib) is not int or peak_rss_kib <= 0:
                raise ValueError(f"{path}: invalid sampled peak RSS for {entry}")
            rss[entry] = peak_rss_kib
    return costs


def _measured_fixtures(
    root: Path, records: Sequence[tuple[Path, dict]],
) -> tuple[list[str], dict[str, int], dict[str, set[str]], dict[str, int]]:
    from ci_gate import compiler_fixture_rows
    from ci_results import checked_commit
    from selfhost_module_cache import quoted_import_targets

    rows = compiler_fixture_rows(root)
    names = {entry: name for name, entry in rows}
    inventory = list(names)
    digest = hash_json(rows)
    expected = fixture_plan(root)
    remaining = set(expected)
    cohort = None
    costs = {}
    rss = {}
    for path, report in records:
        if not isinstance(report, dict):
            raise ValueError(f"{path}: expected a compiler shard report")
        if report.get("kind") == SHARD_REPORT_KIND and len(records) == 1:
            checks = {gate.rsplit("-", 1)[1]: [f"COMPILER_CHECK_OK {names[entry]}-run" for entry in entries]
                      for gate, entries in expected.items()}
            if (not isinstance(report.get("native"), bool)
                    or report.get("checkout_key") != CheckoutSnapshot(root).content_key()
                    or _matching_shard_timings(report, checks, digest, native=report["native"]) is None):
                raise ValueError(f"{path}: stale or incomplete local compiler run")
            for shard in report["shards"]:
                gate = f"compiler-checking-{shard['shard']}"
                costs.update(_fixture_costs(shard, expected[gate], path, rss))
                remaining.remove(gate)
            break
        gate = report.get("gate")
        identity = tuple(report.get(key) for key in ("run_id", "run_attempt", "revision", "plan_digest"))
        if (not isinstance(gate, str) or gate not in remaining or report.get("kind") != FIXTURE_REPORT_KIND
                or report.get("status") != "pass" or report.get("inventory_sha256") != digest
                or type(report.get("returncode")) is not int or report["returncode"] != 0
                or report.get("fixture_ids") != expected[gate] or report.get("completed_fixture_ids") != expected[gate]
                or not all(isinstance(value, str) for value in identity)
                or not re.fullmatch(r"[a-f0-9]{40}", identity[2]) or not re.fullmatch(r"[a-f0-9]{64}", identity[3])
                or not all(re.fullmatch(r"[1-9][0-9]*", value) for value in identity[:2])
                or (cohort is not None and identity != cohort)):
            raise ValueError(f"{path}: duplicate, stale, incomplete or incompatible compiler shard report")
        if cohort is None:
            checked_commit(root, identity[2])
            cohort = identity
        remaining.remove(gate)
        costs.update(_fixture_costs(report, expected[gate], path, rss))
    if remaining:
        raise ValueError(f"missing compiler shard reports: {', '.join(sorted(remaining))}")
    dependencies = {entry: set(quoted_import_targets((root / entry).read_text(encoding="utf-8"), entry))
                    for entry in inventory}
    return inventory, costs, dependencies, rss


def _report_records(paths: Sequence[Path]) -> list[tuple[Path, dict]]:
    records = []
    for path in paths:
        report = json.loads(path.read_bytes(), object_pairs_hook=_unique_timing_report_fields)
        if isinstance(report, dict) and report.get("kind") == PROFILE_KIND:
            if (len(paths) != 1 or not isinstance(report.get("reports"), list) or len(report["reports"]) != COMPILER_SHARDS
                    or not isinstance(report.get("compiler_sha256"), str) or not re.fullmatch("[0-9a-f]{64}", report["compiler_sha256"])):
                raise ValueError(f"{path}: expected a single complete compiler shard profile")
            records.extend((path, shard) for shard in report["reports"])
        else:
            records.append((path, report))
    return records


def _work_model(root: Path, records: Sequence[tuple[Path, dict]]) -> dict:
    from ci_gate import compiler_shard_entries

    inventory, costs, dependencies, measured_rss = _measured_fixtures(root, records)
    rss = measured_rss if measured_rss.keys() == costs.keys() else {}

    def layout(shards: list[list[str]]) -> dict:
        groups = [{"fixture_ids": entries, "fixture_work_ns": sum(costs[entry] for entry in entries)}
                  for entries in shards]
        work = [group["fixture_work_ns"] for group in groups]
        pairs = [_pair_peak(entries, rss) for entries in shards[:-1]] if rss else []
        return {"shard_count": len(shards), "max_shard_fixture_work_ns": max(work), "p95_shard_fixture_work_ns": _p95(work),
                "max_prewarm_pair_sampled_rss_kib": max(pairs) if pairs else None, "shards": groups}

    registered = [compiler_shard_entries(inventory, index) for index in range(1, COMPILER_SHARDS + 1)]
    return {"kind": "ouro.compiler-shard-work-model.v1", "fixture_count": len(inventory),
            "measured_rss_fixtures": len(measured_rss), "total_fixture_work_ns": sum(costs.values()), "registered": layout(registered),
            "balanced": [layout(_balanced_fixture_shards(inventory, costs, dependencies, count, rss))
                         for count in (8, 12, COMPILER_SHARDS)]}


def compare_shard_counts(root: Path, paths: Sequence[Path]) -> dict:
    return _work_model(root, _report_records(paths))


def collect_results(root: Path, directory: Path, output: Path, env: Mapping[str, str] | None = None) -> str | int:
    from ci_results import REPORT_KIND, passed_gate

    if env is not None:
        return _collect_scheduled_results(root, directory, output, env)

    candidates = []
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"{directory}: expected a CI results directory")
    for entry in directory.iterdir():
        match = re.fullmatch(r"(ci-result|full-result)-([1-9][0-9]*)-(linux-)?compiler-([1-9][0-9]*)", entry.name)
        if match and bool(match[3]) == (match[1] == "full-result"):
            candidates.append((int(match[2]), int(match[4]), (match[3] or "") + f"compiler-{match[4]}", entry))
    attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT") or max((row[0] for row in candidates), default=1))
    cohort = sorted(row for row in candidates if row[0] == attempt)
    numbers = [row[1] for row in cohort]
    if len(numbers) != len(set(numbers)) or any(number > COMPILER_SHARDS for number in numbers):
        raise ValueError("duplicate or unknown compiler shard in the result cohort")
    if len(cohort) != COMPILER_SHARDS:
        return f"Compiler shard profile unavailable. This attempt has {len(cohort)}/{COMPILER_SHARDS} Linux shard receipts."
    records = []
    compiler_sha256 = None
    for _, number, owner, entry in cohort:
        path = entry / "ci-summary.json"
        if entry.is_symlink() or path.is_symlink() or not path.is_file():
            raise ValueError(f"{path}: expected a regular result receipt")
        with path.open("rb") as stream:
            raw = stream.read(TIMING_REPORT_MAX_BYTES + 1)
        if len(raw) > TIMING_REPORT_MAX_BYTES:
            raise ValueError(f"{path}: compiler measurement receipt exceeds size limit")
        receipt = json.loads(raw, object_pairs_hook=_unique_timing_report_fields)
        gate = f"compiler-checking-{number}"
        if not isinstance(receipt, dict):
            raise ValueError(f"{path}: expected an object result receipt")
        gates = receipt.get("gates")
        if (receipt.get("kind") != REPORT_KIND or receipt.get("job_id") != owner or receipt.get("pass") is not True
                or not isinstance(gates, list) or len(gates) != 1 or not isinstance(gates[0], dict)
                or not passed_gate(gates[0]) or gates[0]["name"] != gate or receipt.get("not_run") != []
                or receipt.get("blocking_failures") != []):
            raise ValueError(f"{path}: incomplete or mismatched compiler result")
        row = gates[0]
        shard = row.get("compiler_shard_profile")
        if not isinstance(shard, dict) or shard.get("fixture_costs") is None:
            return f"Compiler shard profile unavailable. {gate} has no complete fixture measurements."
        identity = receipt.get("build_identity")
        if (not isinstance(identity, dict) or shard.get("run_id") != identity.get("run_id") or shard.get("run_attempt") != str(attempt)
                or identity.get("run_attempt") != str(attempt) or shard.get("gate") != gate
                or shard.get("plan_digest") != receipt.get("plan_digest") or shard.get("revision") != receipt.get("tested_sha")
                or shard.get("completed_fixture_ids") != row.get("fixture_ids")
                or os.environ.get("GITHUB_RUN_ID", shard.get("run_id")) != shard.get("run_id")
                or os.environ.get("GITHUB_SHA", shard.get("revision")) != shard.get("revision")
                or not isinstance(identity.get("compiler_sha256"), str) or not re.fullmatch("[0-9a-f]{64}", identity["compiler_sha256"])
                or (compiler_sha256 is not None and identity["compiler_sha256"] != compiler_sha256)):
            raise ValueError(f"{path}: compiler shard and receipt origins differ")
        compiler_sha256 = identity["compiler_sha256"]
        records.append((path, {key: shard.get(key) for key in ("kind", "gate", "status", "returncode", "run_id", "run_attempt",
                                                                "revision", "plan_digest", "inventory_sha256", "fixture_ids",
                                                                "completed_fixture_ids", "fixture_costs")}))
    model = _work_model(root, records)
    cost_fields = ("fixture", *PREPARATION_PHASE_FIELDS, "prepare_ns", "run_ns", "sampled_peak_rss_kib")
    for _, shard in records:
        shard["fixture_costs"] = [{key: sample[key] for key in cost_fields if key in sample}
                                  for sample in shard["fixture_costs"]]
    write_json_atomic(output, {"kind": PROFILE_KIND, "compiler_sha256": compiler_sha256,
                               "reports": [shard for _, shard in records], "model": model})
    before, after = model["registered"], model["balanced"][-1]
    return (f"Compiler shard profile covers {COMPILER_SHARDS} Linux shards and {model['fixture_count']} fixtures. "
            f"Modeled p95 fixture work {before['p95_shard_fixture_work_ns'] / 1e9:.1f} "
            f"to {after['p95_shard_fixture_work_ns'] / 1e9:.1f} s, "
            f"maximum {before['max_shard_fixture_work_ns'] / 1e9:.1f} to {after['max_shard_fixture_work_ns'] / 1e9:.1f} s. "
            f"Sampled RSS is available for {model['measured_rss_fixtures']}/{model['fixture_count']} fixtures.")


def rebalance_from_reports(root: Path, paths: Sequence[Path], *, update_inventory: bool) -> dict[str, list[str]]:
    from ci_gate import compiler_shard_entries

    inventory, costs, dependencies, measured_rss = _measured_fixtures(root, _report_records(paths))
    ordered = balanced_fixture_order(inventory, costs, dependencies, rss=measured_rss if measured_rss.keys() == costs.keys() else {})
    if update_inventory:
        catalog = root / "tools/test/suites.ouro"
        source = catalog.read_bytes()
        pattern = rb'MkSuiteFixture "[a-z0-9_]+" "(tests/[^"\r\n]+\.ouro)" Z SuiteGolden(?:None|Required)'
        prefix, marker, listing = source.partition(b"def compiler_check_suite_fixtures : List SuiteFixture :=")
        fixtures = {match[1].decode("utf-8"): match[0] for match in re.finditer(pattern, listing)}
        if list(fixtures) != inventory or not marker:
            raise ValueError("compiler inventory changed while balancing fixtures")
        entries = iter(ordered)
        updated = prefix + marker + re.sub(pattern, lambda _: fixtures[next(entries)], listing)
        if updated != source:
            with tempfile.NamedTemporaryFile(dir=catalog.parent, delete=False) as tmp:
                temporary = Path(tmp.name)
            try:
                temporary.write_bytes(updated)
                shutil.copymode(catalog, temporary)
                os.replace(temporary, catalog)
            finally:
                temporary.unlink(missing_ok=True)
    return {f"compiler-checking-{index}": compiler_shard_entries(ordered, index)
            for index in range(1, COMPILER_SHARDS + 1)}


def _collect_scheduled_results(root: Path, directory: Path, output: Path, env: Mapping[str, str]) -> int:
    from ci_results import COMPILER_ENV, PLAN_ENV, SHA256, check_report, checked_commit, positive_id

    run_id = positive_id(env.get("GITHUB_RUN_ID", ""))
    attempt = positive_id(env.get("GITHUB_RUN_ATTEMPT", ""))
    revision = checked_commit(root, env.get("GITHUB_SHA", ""))
    digest, compiler = env.get(PLAN_ENV, ""), env.get(COMPILER_ENV, "")
    if not SHA256.fullmatch(digest) or not SHA256.fullmatch(compiler):
        raise ValueError("scheduled Linux compiler profile requires the Full plan and Linux compiler SHA-256")
    if directory.is_symlink():
        raise ValueError(f"{directory}: expected a results directory")
    expected = fixture_plan(root)
    receipts = {index: directory / f"full-result-{attempt}-linux-compiler-{index}" / "ci-summary.json"
                for index in range(1, COMPILER_SHARDS + 1)}
    missing = [str(index) for index, path in receipts.items() if not path.is_file()]
    if missing:
        raise ValueError(f"{COMPILER_SHARDS - len(missing)}/{COMPILER_SHARDS} Linux compiler shard receipts "
                         f"for attempt {attempt}; missing shards {', '.join(missing)}")
    identity = {"run_id": run_id, "run_attempt": attempt, "revision": revision, "plan_digest": digest}
    records = []
    for index, path in receipts.items():
        group = f"compiler-{index}"
        gate = f"compiler-checking-{index}"
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError(f"{path}: expected a regular result receipt")
        with path.open("rb") as stream:
            raw = stream.read(TIMING_REPORT_MAX_BYTES + 1)
        if len(raw) > TIMING_REPORT_MAX_BYTES:
            raise ValueError(f"{path}: result receipt exceeds size limit")
        report = json.loads(raw, object_pairs_hook=_unique_timing_report_fields)
        if (not isinstance(report, dict) or report.get("workflow_job") != "validation"
                or report.get("profile") != "nightly" or report.get("group") != group):
            raise ValueError(f"{path}: expected a nightly compiler group receipt")
        check_report(report, f"linux-{group}", {"gate_ids": [gate], "fixture_ids": expected[gate]},
                     tested_sha=revision, plan_digest=digest, run_id=run_id, run_attempt=attempt,
                     compiler_sha256=compiler)
        profile = report["gates"][0].get("compiler_shard_profile")
        if not isinstance(profile, dict) or any(profile.get(key) != value for key, value in identity.items()):
            raise ValueError(f"{path}: native shard report is missing or differs from the current attempt")
        if profile.get("gate") != gate:
            raise ValueError(f"{path}: native profile is for a different gate")
        if profile.get("timing_error") is not None:
            raise ValueError(f"{path}: native fixture timing failed: {profile['timing_error']}")
        if profile.get("fixture_costs") is None:
            raise ValueError(f"{path}: no complete native fixture timings")
        records.append((path, profile))
    model = _work_model(root, records)
    candidate = {f"compiler-checking-{index}": shard["fixture_ids"]
                 for index, shard in enumerate(model["balanced"][-1]["shards"], 1)}
    write_json_atomic(output, {"kind": PROFILE_REPORT_KIND, "platform": "Linux", **identity,
                               "compiler_sha256": compiler, "reports": [report for _, report in records],
                               "candidate": candidate, "model": model})
    return sum(map(len, expected.values()))


def _read_shard_timings(path: Path, checks: dict[str, list[str]], inventory_sha256: str,
                        *, native: bool) -> dict[str, float] | None:
    with path.open("rb") as stream:
        raw = stream.read(TIMING_REPORT_MAX_BYTES + 1)
    if len(raw) > TIMING_REPORT_MAX_BYTES:
        return None
    report = json.loads(raw, object_pairs_hook=_unique_timing_report_fields)
    return _matching_shard_timings(report, checks, inventory_sha256, native=native)


def _matching_shard_timings(report: object, checks: dict[str, list[str]], inventory_sha256: str,
                            *, native: bool) -> dict[str, float] | None:
    if (not isinstance(report, dict) or report.get("kind") != SHARD_REPORT_KIND
            or report.get("pass") is not True or report.get("inventory_sha256") != inventory_sha256
            or report.get("native") is not native):
        return None
    shards = report.get("shards")
    if not isinstance(shards, list) or len(shards) != len(checks):
        return None
    timings = {}
    for (name, expected), shard in zip(checks.items(), shards, strict=True):
        if not isinstance(shard, dict):
            return None
        index = shard.get("shard")
        returncode = shard.get("returncode")
        elapsed = shard.get("elapsed_s")
        if (type(index) is not int or index != int(name) or shard.get("pass") is not True
                or type(returncode) is not int or returncode != 0
                or shard.get("fixture_rows") != expected or shard.get("completed_rows") != expected
                or not finite_number(elapsed) or elapsed == 0):
            return None
        timings[name] = elapsed
    return timings


def recent_shard_timings(out: Path, checks: dict[str, list[str]], inventory_sha256: str,
                         *, native: bool) -> dict[str, float] | None:
    if out.name.startswith("run."):
        for _, _, path in nlargest(TIMING_REPORT_LIMIT, _timing_candidates(out)):
            try:
                timings = _read_shard_timings(path, checks, inventory_sha256, native=native)
            except (OSError, ValueError, RecursionError, OverflowError):
                continue
            if timings is not None:
                return timings
    return None


def freeze_host_tools(out: Path) -> tuple[Path, ...]:
    source = ROOT / os.environ.get("OURO_C_BUILD_DIR", "_build/c")
    host = out / "host"
    host.mkdir()
    tools = tuple(host / name for name in ("ouro1.exe", "ouro1", "ouro-collect.exe",
                                           "ouro-collect", "ouro1.bootstrap.json")
                  if (source / name).is_file())
    if not any(path.name in {"ouro1.exe", "ouro1"} for path in tools):
        raise ValueError(f"compiler unavailable in {source}")
    for path in tools:
        shutil.copy2(source / path.name, path)
    return tools


def shard_environment(checkout: Path, out: Path, allocation: Allocation,
                      tools: tuple[Path, ...]) -> dict[str, str]:
    build = checkout / "_build"
    c_build = build / "c"
    c_build.mkdir(parents=True)
    env = {
        **os.environ, **allocation.environment(),
        "OURO_ROOT": checkout.as_posix(),
        "OURO_BUILD_DIR": build.as_posix(),
        "OURO_C_BUILD_DIR": c_build.as_posix(),
        "OURO_CACHE_DIR": (checkout / "_cache").as_posix(),
        "OURO_TEST_SUITE_DISPLAY_OUT": out.as_posix(),
    }
    if tools:
        for tool in tools:
            shutil.copy2(tool, c_build / tool.name)
        wrapper = (checkout / "scripts/ouro1.sh").as_posix()
        env.update(OURO_TEST_CHECK=wrapper, OURO_HOSTED_COMPILER_WRAPPER=wrapper,
                   OURO_TEST_BUILD=(checkout / "scripts/build_tool.sh").as_posix())
        if env.get("OURO1_COMPILER"):
            env["OURO1_COMPILER"] = (ROOT / env["OURO1_COMPILER"]).resolve().as_posix()
    return env


def run_shards(runner: Path, out: Path, *, jobs: int, native: bool, probe_failure: bool) -> int:
    from ci_gate import compiler_fixture_rows, compiler_shard_entries

    rows = compiler_fixture_rows(ROOT)
    inventory_sha256 = hash_json(rows)
    inventory = [path for _, path in rows]
    names = {path: name for name, path in rows}
    fixtures = {str(index): {names[path]: path for path in compiler_shard_entries(inventory, index)}
                for index in range(1, COMPILER_SHARDS + 1)}
    checks = {index: [f"COMPILER_CHECK_OK {name}-run" for name in shard] for index, shard in fixtures.items()}
    snapshot = CheckoutSnapshot(ROOT)
    checkout_key = snapshot.content_key()
    tools = () if native else freeze_host_tools(out)
    started = time.perf_counter()

    def run(task: Task, allocation: Allocation) -> dict:
        shard_started = time.perf_counter()
        directory = out / task.name
        directory.mkdir()
        checkout = directory / "src"
        artifacts = checkout / "_build" / "tests"
        stdout_path, stderr_path = directory / "stdout.log", directory / "stderr.log"
        timing = FixtureTiming()
        rss_samples = []
        with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
            command = [str(runner), "--native-suite=compiler-checking", f"--out={artifacts.as_posix()}",
                       f"--shard={task.name}/{COMPILER_SHARDS}"]
            if probe_failure:
                command.append("--suite-probe-failure")
            try:
                snapshot.copy_to(checkout)
                env = shard_environment(checkout, artifacts, allocation, tools)
                with observe_fixture_timing(checkout, artifacts, fixtures[task.name]) as timing:
                    with subprocess.Popen(command, cwd=checkout, env=env, stdout=stdout, stderr=stderr) as process:
                        with _sample_tree(process.pid, rss_samples) if jobs == 1 else nullcontext():
                            returncode = process.wait()
            except (OSError, ValueError) as exc:
                stderr.write(f"COMPILER_CHECK_SUITE: shard {task.name}: {exc}\n".encode())
                returncode = 1
        expected = checks[task.name]
        printed = stdout_path.read_text(encoding="utf-8", errors="replace").splitlines()
        terminal = f"COMPILER_CHECK_SUITE: PASS rows={len(expected)} out={artifacts.as_posix()}"
        passed = returncode == 0 and printed == [*expected, terminal]
        return {"shard": int(task.name), "returncode": returncode, "pass": passed,
                "jobs": allocation.jobs, "memory_mib": allocation.memory_mib,
                "start_s": round(shard_started - started, 6),
                "elapsed_s": round(time.perf_counter() - shard_started, 6),
                "stdout": str(stdout_path), "stderr": str(stderr_path), "artifacts": str(artifacts),
                "fixture_rows": expected, "completed_rows": [row for row in printed if row in expected],
                **fixture_metrics(checkout, artifacts, fixtures[task.name], passed=passed, timing=timing,
                                  prewarmed={}, prewarm_ns=0, rss_samples=rss_samples)}

    tasks = [Task(name, max_jobs=1, memory_mib=SHARD_MEMORY_MIB) for name in checks]
    memory_mib = available_memory_mib()
    slots = jobs if memory_mib is None else min(jobs, memory_mib // SHARD_MEMORY_MIB)
    dispatch = tasks
    if 1 < slots < len(tasks):
        timings = recent_shard_timings(out, checks, inventory_sha256, native=native)
        if timings is not None:
            dispatch = sorted(tasks, key=lambda task: timings[task.name], reverse=True)
    results, schedule = run_tasks(dispatch, jobs=jobs, memory_mib=memory_mib, run=run)
    shards = [results[task.name] for task in tasks]
    passed = all(shard["pass"] for shard in shards)
    if passed and all(shard["fixture_costs"] is not None for shard in shards):
        if CheckoutSnapshot(ROOT).content_key() != checkout_key:
            checkout_key = None
    report = out / "shards.json"
    write_json_atomic(report, {
        "kind": SHARD_REPORT_KIND, "pass": passed, "schedule": schedule,
        "inventory_sha256": inventory_sha256, "checkout_key": checkout_key, "native": native,
        "elapsed_s": round(time.perf_counter() - started, 6), "shards": shards,
    })
    completed = {line for shard in shards for line in shard["completed_rows"]}
    for name, _ in rows:
        line = f"COMPILER_CHECK_OK {name}-run"
        if line in completed:
            print(line)
    sys.stdout.flush()
    for shard in shards:
        with Path(shard["stderr"]).open("rb") as stderr:
            shutil.copyfileobj(stderr, sys.stderr.buffer)
        if not shard["pass"] and shard["returncode"] == 0:
            print(f"COMPILER_CHECK_SUITE: shard {shard['shard']} returned an incomplete result",
                  file=sys.stderr)
    if passed:
        print(f"COMPILER_CHECK_SUITE: PASS rows={len(rows)} out={out.as_posix()}")
    else:
        print(f"COMPILER_CHECK_SUITE: FAIL report={report.as_posix()}", file=sys.stderr)
    return int(not passed)


def verify_prepared_runner(logical: Path, runner: Path, compiler: Path) -> None:
    import native_tool_build
    import ouro_build
    from ourosmith.native import receipt_for
    from selfhost_module_cache import cached_import_parser

    entry = "tools/test/main.ouro"
    parse_bytes = cached_import_parser()
    receipt, _, _ = receipt_for(runner, entry, compiler, parse_bytes=parse_bytes)
    cfg = ouro_build.load_config(argparse.Namespace())
    _, inputs = native_tool_build.tool_inputs(entry, compiler, 60000, cfg, parse_bytes=parse_bytes)
    manifest = logical.with_name(logical.name + ".sources")
    if receipt["inputs"] != inputs or manifest.read_text(encoding="utf-8").splitlines() != list(inputs["sources"]):
        raise ValueError("prepared test runner inputs differ from the current build configuration")


def prewarm_fixture_order(names: list[str]) -> list[str]:
    long_builds = {"native_source_debug", "native_codegen_phase", "compiler_abi", "source_origin"}
    return sorted(names, key=lambda name: name not in long_builds)


@contextmanager
def _sample_tree(pid: int, samples: list[tuple[int, int, int]]):
    from memory_watch import tree_rss_kb

    if os.name != "nt" and not Path("/proc").is_dir():
        yield
        return
    stopped = Event()

    def observe() -> None:
        while not stopped.wait(RSS_SAMPLE_INTERVAL_S):
            begin = time.perf_counter_ns()
            try:
                rss = tree_rss_kb(pid)
            except OSError:
                continue
            end = time.perf_counter_ns()
            if rss > 0 and end >= begin:
                samples.append((begin, end, rss))

    thread = Thread(target=observe, daemon=True)
    try:
        thread.start()
    except (OSError, RuntimeError):
        yield
        return
    try:
        yield
    finally:
        stopped.set()
        thread.join()


def prewarm_worker_count(jobs: int, memory_mib: int) -> int:
    return min(jobs, memory_mib // SHARD_MEMORY_MIB)


def windows_full_prewarm(env: Mapping[str, str], *, allocated: bool = False) -> bool:
    from ci_results import PLAN_ENV, SHA256, VERIFIED_COMPILER_ENV

    if env.get("RUNNER_OS") != "Windows" or env.get("GITHUB_JOB") != "validation":
        return False
    if PLAN_ENV in env:
        return SHA256.fullmatch(env[PLAN_ENV]) is not None
    expected = env.get("COMPILER_SHA256", "")
    # The scheduler verifies the import before reserving workers. Nested gates receive the reservation only.
    return (env.get("FULL") == "false" and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and SHA256.fullmatch(expected) is not None
            and (env.get(VERIFIED_COMPILER_ENV) == expected or (allocated and VERIFIED_COMPILER_ENV not in env)))


def prewarm_build_wrapper(env: Mapping[str, str], *, windows: bool) -> str | None:
    wrapper = env.get("OURO_TEST_BUILD", "")
    expected = ROOT / "scripts/build_tool.sh"
    if not windows:
        return wrapper if wrapper == expected.as_posix() else None
    try:
        return expected.as_posix() if Path(wrapper).resolve(strict=True) == expected else None
    except (OSError, ValueError):
        return None


def _windows_prewarm_command(argv: list[str], env: dict[str, str], output: Path, error: Path, *,
                             cpu_mask: int, deadline: float, timeout_s: float) -> RunBytesResult:
    from ourosmith.limits import LOG_STREAM_LIMIT, run_limited_bytes

    with output.open("w+b") as stdout, error.open("w+b") as stderr:
        remaining = min(timeout_s, deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError("Windows fixture prewarm deadline expired")
        result = run_limited_bytes(argv, cwd=ROOT, env=env, timeout_s=remaining, memory_mb=SHARD_MEMORY_MIB,
                                   windows_cpu_mask=cpu_mask, output_files=(stdout, stderr))
        stdout.write(result.stdout[:max(0, LOG_STREAM_LIMIT - stdout.tell())])
        stderr.write(result.stderr[:max(0, LOG_STREAM_LIMIT - stderr.tell())])
    return result


def _prewarm_fixtures(command: list[str], out: Path, index: int, env: dict[str, str], logs: Path,
                      workers: int, prewarm_rss: dict[str, int], *, deadline: float | None = None) -> dict[str, int] | None:
    from ci_gate import compiler_fixture_rows, compiler_shard_entries
    from native_tool_build import COMPILER_SHARD_C_WORKERS_ENV
    from ourosmith.limits import run_limited_bytes

    masks: tuple[int, ...] = ()
    if deadline is not None:
        from ourosmith.windows_job import cpu_affinity_masks

        masks = cpu_affinity_masks()[:workers]
        if len(masks) < 2:
            raise ValueError("fewer than two CPUs available for fixture prewarm")
        workers = len(masks)
    compiler = ROOT / env["OURO_C_BUILD_DIR"] / "ouro1"
    if env.get("OURO_CI_PREPARED_TEST") != "1":
        verify = [sys.executable, "scripts/native_tool_build.py", "tools/test/main.ouro", str(out / "ouro-test-suite"),
                  "--compiler", str(compiler), "--check"]
        output = logs / "runner-check.log"
        if deadline is None:
            with output.open("wb") as log:
                verified = subprocess.run(verify, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=60)
            if verified.returncode:
                raise ValueError("runner cache evidence differs")
        else:
            verify_env = {**env, **Allocation(1, SHARD_MEMORY_MIB).environment(env)}
            verify_env.pop(COMPILER_SHARD_C_WORKERS_ENV, None)
            checked = _windows_prewarm_command(verify, verify_env, output, logs / "runner-check.stderr",
                                               cpu_mask=masks[0], deadline=deadline, timeout_s=60)
            if checked.status != "ok" or checked.returncode != 0:
                raise ValueError(f"runner cache evidence differs ({checked.status}, rc={checked.returncode})")

    names = {path: name for name, path in compiler_fixture_rows(ROOT)}
    entries = compiler_shard_entries(list(names), index)
    inventory = [*command, "--list"]
    if deadline is None:
        listed = subprocess.run(inventory, cwd=ROOT, env=env, capture_output=True, timeout=30)
        valid = listed.returncode == 0 and not listed.stderr and listed.stdout.decode("utf-8").splitlines() == entries
    else:
        stdout, stderr = logs / "inventory.stdout", logs / "inventory.stderr"
        listing = _windows_prewarm_command(inventory, env, stdout, stderr,
                                           cpu_mask=masks[0], deadline=deadline, timeout_s=30)
        valid = (listing.status == "ok" and listing.returncode == 0 and stderr.stat().st_size == 0
                 and stdout.read_text(encoding="utf-8").splitlines() == entries)
    if not valid:
        raise ValueError("runner fixture inventory differs")

    by_name = {names[path]: path for path in entries}
    workers = min(workers, len(by_name))
    job_results: dict[str, dict] = {}
    cpus: SimpleQueue[int] = SimpleQueue()
    for mask in masks[:workers]:
        cpus.put(mask)

    def build_fixture(task: Task, allocation: Allocation) -> tuple[bool, int, int]:
        worker_env = {**env, **allocation.environment(env)}
        worker_env.pop(COMPILER_SHARD_C_WORKERS_ENV, None)
        name = task.name
        samples = []
        argv = ["sh", env["OURO_TEST_BUILD"], by_name[name], str(out / f"{name}.exe")]
        output, error = logs / f"{name}.stdout", logs / f"{name}.stderr"
        started = time.perf_counter_ns()
        if deadline is None:
            result = run_limited_bytes(argv, cwd=ROOT, env=worker_env, timeout_s=SHARD_PREWARM_TIMEOUT_S,
                                       memory_mb=allocation.memory_mib, observe_process=lambda pid: _sample_tree(pid, samples))
            elapsed = time.perf_counter_ns() - started
            output.write_bytes(result.stdout)
            error.write_bytes(result.stderr)
        else:
            mask = cpus.get_nowait()
            try:
                result = _windows_prewarm_command(argv, worker_env, output, error, cpu_mask=mask,
                                                  deadline=deadline, timeout_s=SHARD_PREWARM_TIMEOUT_S)
            finally:
                cpus.put(mask)
            elapsed = time.perf_counter_ns() - started
            status = "nonzero" if result.status == "ok" and result.returncode != 0 else result.status
            job_results[name] = {"status": status, "returncode": result.returncode, "cpu_mask": mask,
                                 "peak_job_commit_mib": result.peak_rss_mb}
        return result.status != "ok" or result.returncode != 0, elapsed, max((sample[2] for sample in samples), default=0)

    tasks = [Task(name, max_jobs=1, memory_mib=SHARD_MEMORY_MIB) for name in prewarm_fixture_order(list(by_name))]
    results, stats = run_tasks(tasks, jobs=workers, memory_mib=workers * SHARD_MEMORY_MIB, run=build_fixture,
                               stop=lambda result: result[0])
    write_json_atomic(logs / "prewarm.json", {
        "schedule": stats, "failed": [name for name in by_name if name in results and results[name][0]],
        "not_run": [name for name in by_name if name not in results],
        "fixture_prepare_ns": {by_name[name]: elapsed for name, (_, elapsed, _) in results.items()},
        **({"windows_jobs": job_results} if deadline is not None else {}),
    })
    if len(results) != len(tasks) or any(failed for failed, _, _ in results.values()):
        return None
    prewarm_rss.update((by_name[name], peak) for name, (_, _, peak) in results.items() if peak)
    return {by_name[name]: elapsed for name, (_, elapsed, _) in results.items()}


def fixture_log_paths(root: Path, out: Path, name: str, entry: str) -> tuple[Path, ...]:
    extensions = ("check", "build", "err")
    if (root / entry).with_suffix(".golden").is_file():
        extensions += ("diff",)
    return tuple(out / f"{name}.{extension}" for extension in extensions)


def fixture_log_stamp(path: Path) -> tuple[int, int, int, int, int]:
    info = path.stat(follow_symlinks=False)
    if not S_ISREG(info.st_mode):
        raise ValueError(f"{path}: expected a regular phase log")
    return info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino, info.st_size


def read_phase_clock(marker: Path) -> PhaseClockReading:
    before = time.perf_counter_ns()
    retry_deadline = None
    attempts = 0
    while retry_deadline is None or before < retry_deadline:
        attempts += 1
        marker.write_bytes(b"phase clock\n")
        after = time.perf_counter_ns()
        elapsed = after - before
        if elapsed < 0:
            raise ValueError(f"monotonic phase clock moved backwards by {-elapsed} ns")
        if elapsed <= PHASE_CLOCK_QUANTUM_NS:
            # Only the write sets the marker's modification time.
            info = marker.stat()
            return PhaseClockReading(info.st_mtime_ns, before, after, info.st_dev)
        if retry_deadline is None:
            retry_deadline = after + PHASE_CLOCK_RETRY_WINDOW_NS
        if after >= retry_deadline:
            break
        time.sleep(PHASE_CLOCK_RETRY_DELAY_S)
        before = time.perf_counter_ns()
    raise ValueError(f"imprecise monotonic phase clock reading (attempts={attempts}, "
                     f"last write {elapsed} ns, limit {PHASE_CLOCK_QUANTUM_NS} ns)")


@contextmanager
def observe_fixture_timing(root: Path, out: Path, fixtures: dict[str, str]) -> Iterator[FixtureTiming]:
    timing = FixtureTiming()
    marker = None
    stopped = Event()
    sampler = None
    try:
        try:
            out.mkdir(parents=True, exist_ok=True)
            for name, entry in fixtures.items():
                for path in fixture_log_paths(root, out, name, entry):
                    with suppress(FileNotFoundError):
                        timing.previous_logs[path] = fixture_log_stamp(path)
            descriptor, path = tempfile.mkstemp(prefix=".phase-clock-", dir=out)
            marker = Path(path)
            os.close(descriptor)
            timing.start = read_phase_clock(marker)

            def sample() -> None:
                while not stopped.wait(PHASE_CLOCK_SAMPLE_INTERVAL_S):
                    try:
                        timing.checkpoints.append(read_phase_clock(marker))
                    except (OSError, ValueError) as exc:
                        timing.error = f"fixture timing checkpoint: {exc}"
                        return

            sampler = Thread(target=sample, daemon=True)
            sampler.start()
        except (OSError, RuntimeError, ValueError) as exc:
            timing.error = f"fixture timing start: {exc}"
        started = time.perf_counter_ns()
        yield timing
        timing.native_interval = started, time.perf_counter_ns()
    finally:
        stopped.set()
        try:
            if sampler is not None and sampler.ident is not None:
                sampler.join()
            if marker is not None and timing.native_interval is not None and timing.error is None:
                try:
                    timing.finish = read_phase_clock(marker)
                except (OSError, ValueError) as exc:
                    timing.error = f"fixture timing finish: {exc}"
        finally:
            if marker is not None:
                try:
                    marker.unlink(missing_ok=True)
                except OSError as exc:
                    if timing.error is None:
                        timing.error = str(exc)


def _phase_clock_readings(timing: FixtureTiming) -> list[PhaseClockReading]:
    if timing.error is not None:
        raise ValueError(timing.error)
    start, finish = timing.start, timing.finish
    if start is None or finish is None:
        raise ValueError("missing filesystem clock readings")
    readings = [start, *timing.checkpoints, finish]
    if any(reading.device != start.device for reading in readings):
        raise ValueError("filesystem changed between phase clock readings")
    if any(not 0 <= reading.after_ns - reading.before_ns <= PHASE_CLOCK_QUANTUM_NS for reading in readings):
        raise ValueError("invalid or imprecise monotonic phase clock reading")
    for left, right in pairwise(readings):
        minimum = right.before_ns - left.after_ns
        maximum = right.after_ns - left.before_ns
        if minimum < 0:
            raise ValueError("monotonic phase clock readings are out of order")
        span = right.mtime_ns - left.mtime_ns
        if span < 0 or not minimum - PHASE_CLOCK_QUANTUM_NS <= span <= maximum + PHASE_CLOCK_QUANTUM_NS:
            raise ValueError(f"filesystem clock span {span} ns differs from monotonic interval {minimum}..{maximum} ns")
        if maximum > PHASE_CLOCK_MAX_GAP_NS:
            raise ValueError(f"missing phase clock checkpoint across {maximum} ns")
    return readings


def _monotonic_phase_time(stamp: int, readings: Sequence[PhaseClockReading], mtimes: Sequence[int]) -> int:
    index = bisect_left(mtimes, stamp)
    right = readings[index]
    if right.mtime_ns == stamp:
        return right.midpoint_ns
    left = readings[index - 1]
    position = stamp - left.mtime_ns
    span = right.mtime_ns - left.mtime_ns
    return left.midpoint_ns + position * (right.midpoint_ns - left.midpoint_ns) // span


def fixture_phase_costs(root: Path, out: Path, fixtures: dict[str, str], *, timing: FixtureTiming,
                        prewarmed: dict[str, int], prewarm_rss: dict[str, int] | None = None,
                        rss_samples: Sequence[tuple[int, int, int]] = ()) -> list[dict]:
    """Measure native phases at their log writes before artifact upload changes file timestamps."""
    readings = _phase_clock_readings(timing)
    start, finish = readings[0], readings[-1]
    if timing.native_interval is None:
        raise ValueError("missing native fixture interval")
    native_start, native_finish = timing.native_interval
    if not start.after_ns <= native_start <= native_finish <= finish.before_ns:
        raise ValueError("native fixture interval is outside the phase clock readings")
    mtimes = [reading.mtime_ns for reading in readings]
    earliest_offset = min(reading.before_ns - reading.mtime_ns for reading in readings) - PHASE_CLOCK_QUANTUM_NS
    latest_offset = max(reading.after_ns - reading.mtime_ns for reading in readings) + PHASE_CLOCK_QUANTUM_NS
    prewarm_rss = prewarm_rss or {}
    costs = []
    previous = start.mtime_ns
    previous_ns = latest_begin = native_start
    for name, entry in fixtures.items():
        stamps = []
        for path in fixture_log_paths(root, out, name, entry):
            stamp = fixture_log_stamp(path)
            if stamp[2] != start.device:
                raise ValueError(f"{entry}: phase log {path.name} is on a different filesystem")
            if timing.previous_logs.get(path) == stamp:
                raise ValueError(f"{entry}: reused phase log {path.name}")
            stamps.append(stamp[0])
        checked, built, completed, *goldens = stamps
        if goldens:
            if goldens[0] < completed:
                raise ValueError(f"{entry}: stale golden comparison")
            completed = goldens[0]
        if not previous <= checked <= built <= completed <= finish.mtime_ns:
            raise ValueError(f"{entry}: fixture log timestamps are stale or out of order")
        earliest_end = completed + earliest_offset
        if checked + latest_offset < native_start or earliest_end > native_finish:
            raise ValueError(f"{entry}: fixture log is outside the native interval")
        checked_ns, built_ns, completed_ns = (
            min(native_finish, max(native_start, _monotonic_phase_time(stamp, readings, mtimes)))
            for stamp in (checked, built, completed)
        )
        prewarm = prewarmed.get(entry, 0)
        if prewarm == 0 and completed_ns == previous_ns:
            raise ValueError(f"{entry}: no measurable fixture duration")
        # Attribute RSS only when the entire scan fits between both uncertain boundaries.
        native_peak = max((rss for begin, end, rss in rss_samples
                           if latest_begin <= begin <= end <= min(earliest_end, native_finish)), default=0)
        peak = max(native_peak, prewarm_rss.get(entry, 0))
        costs.append({"fixture": entry, "prewarm_ns": prewarm, "check_ns": checked_ns - previous_ns,
                      "build_ns": built_ns - checked_ns, "prepare_ns": prewarm + built_ns - previous_ns,
                      "run_ns": completed_ns - built_ns, **({"sampled_peak_rss_kib": peak} if peak else {})})
        previous = completed
        previous_ns = completed_ns
        latest_begin = max(native_start, completed + latest_offset)
    return costs


def fixture_metrics(root: Path, out: Path, fixtures: dict[str, str], *, passed: bool, timing: FixtureTiming,
                    prewarmed: dict[str, int] | None, prewarm_ns: int,
                    rss_samples: Sequence[tuple[int, int, int]] = (), prewarm_rss: dict[str, int] | None = None) -> dict:
    native_start, native_finish = timing.native_interval or (0, 0)
    report = {"fixture_costs": None, "prepare_s": None, "run_s": None, "timing_error": None,
              "prewarm_s": prewarm_ns / 1e9, "native_suite_s": (native_finish - native_start) / 1e9}
    if prewarmed is None:
        report["timing_error"] = "fixture prewarm did not complete"
    if passed:
        try:
            costs = fixture_phase_costs(root, out, fixtures, timing=timing, prewarmed=prewarmed or {},
                                        prewarm_rss=prewarm_rss if prewarmed is not None else None,
                                        rss_samples=rss_samples)
        except (OSError, ValueError) as exc:
            report["timing_error"] = str(exc)
        else:
            if prewarmed is None:
                native_fields = ("fixture", "check_ns", "build_ns", "run_ns", "sampled_peak_rss_kib")
                report["native_fixture_costs"] = [{key: row[key] for key in native_fields if key in row} for row in costs]
            else:
                # Fixture work can overlap during prewarm. The shard pays that elapsed time once.
                native_prepare = sum(row["prepare_ns"] - prewarmed.get(row["fixture"], 0) for row in costs)
                report.update(fixture_costs=costs, prepare_s=(prewarm_ns + native_prepare) / 1e9,
                              run_s=sum(row["run_ns"] for row in costs) / 1e9)
    return report


def execute_hosted_shard(command: list[str], out: Path, index: int, env: dict[str, str],
                         prepared: dict[str, int] | None, prewarm_ns: int, prewarm_rss: dict[str, int] | None = None) -> int:
    from ci_gate import compiler_fixture_rows, compiler_shard_entries

    rows = compiler_fixture_rows(ROOT)
    names = {path: name for name, path in rows}
    entries = compiler_shard_entries(list(names), index)
    fixtures = {names[path]: path for path in entries}
    protocol = {f"COMPILER_CHECK_OK {name}-run": path for name, path in fixtures.items()}
    terminal = f"COMPILER_CHECK_SUITE: PASS rows={len(entries)} out={env.get('OURO_TEST_SUITE_DISPLAY_OUT', out.as_posix())}"
    expected = [*protocol, terminal]
    completed = []
    printed = 0
    matched = True
    native_env = env.copy()
    native_env.pop("OURO_CI_PLAN_DIGEST", None)
    rss_samples = []
    with observe_fixture_timing(ROOT, out, fixtures) as timing:
        with (subprocess.Popen(command, cwd=ROOT, env=native_env, stdout=subprocess.PIPE) as process,
              _sample_tree(process.pid, rss_samples)):
            assert process.stdout is not None
            for line in process.stdout:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
                row = line.decode("utf-8", errors="replace").removesuffix("\n").removesuffix("\r")
                matched = matched and printed < len(expected) and row == expected[printed]
                printed += 1
                if row in protocol:
                    completed.append(protocol[row])
            code = process.wait()
    passed = code == 0 and matched and printed == len(expected)
    report = {
        "kind": FIXTURE_REPORT_KIND, "gate": f"compiler-checking-{index}", "status": "pass" if passed else "failed",
        "returncode": code, "inventory_sha256": hash_json(rows), "fixture_ids": entries,
        "completed_fixture_ids": completed,
        **fixture_metrics(ROOT, out, fixtures, passed=passed, timing=timing,
                          prewarmed=prepared, prewarm_ns=prewarm_ns, prewarm_rss=prewarm_rss, rss_samples=rss_samples),
        "run_id": env.get("GITHUB_RUN_ID"), "run_attempt": env.get("GITHUB_RUN_ATTEMPT"),
        "revision": env.get("GITHUB_SHA"), "plan_digest": env.get("OURO_CI_PLAN_DIGEST"),
    }
    write_json_atomic(out / "shard.json", report)
    if not passed and code == 0:
        print(f"COMPILER_CHECK_SUITE: FAIL compiler-checking-{index} returned unexpected or incomplete rows", file=sys.stderr)
        return 1
    return code if code >= 0 else 128 - code


def run_hosted_shard(runner: Path, out: Path, shard: str) -> int:
    from ouro_build import cache_build_access, load_config, trim_cache

    env = os.environ.copy()
    warm = env.pop(SHARD_PREWARM_ENV, None) == "1"
    cache_miss = env.pop(SUITE_CACHE_MISS_ENV, None) == "true"
    event = env.get("GITHUB_EVENT_NAME")
    command = [str(runner), "--native-suite=compiler-checking", f"--out={out}", f"--shard={shard}"]
    allowed = {f"{index}/{COMPILER_SHARDS}": index for index in range(1, COMPILER_SHARDS + 1)}
    index = allowed.get(shard)
    if index is None:
        status = subprocess.run(command, cwd=ROOT, env=env).returncode
        return status if status >= 0 else 128 - status
    (out / "shard.json").unlink(missing_ok=True)

    windows = sys.platform == "win32" and windows_full_prewarm(env, allocated=warm)
    logical_runner = out / "ouro-test-suite"
    expected_runner = logical_runner.with_suffix(".exe") if windows else logical_runner
    if (not warm or not cache_miss or index == COMPILER_SHARDS
            or (sys.platform != "linux" and not windows)
            or env.get("GITHUB_ACTIONS") != "true"
            or event not in {"pull_request", "push", "schedule", "workflow_call", "workflow_dispatch"}
            or JOBS_ENV not in env or MEMORY_ENV not in env
            or out != ROOT / "_build" / f"compiler_check_suite_{index}" or runner != expected_runner
            or (windows and env.get("OURO_CI_PREPARED_TEST") == "1")
            or env.get("OURO_BUILD_TOOL_MODE", "native") != "native"
            or not env.get("OURO_C_BUILD_DIR")):
        return execute_hosted_shard(command, out, index, env, {}, 0)
    wrapper = prewarm_build_wrapper(env, windows=windows)
    if wrapper is None:
        return execute_hosted_shard(command, out, index, env, {}, 0)

    deadline = time.monotonic() + WINDOWS_PREWARM_TIMEOUT_S if windows else None
    try:
        memory = available_memory_mib()
        jobs = bounded_jobs(positive_integer(env[JOBS_ENV], JOBS_ENV))
        workers = prewarm_worker_count(jobs, memory) if memory is not None else 0
        cfg = load_config(argparse.Namespace())
        eligible = (workers >= 2 and cfg.get_bool("cache_enabled")
                    and cfg.path("cache_dir").resolve().is_relative_to(ROOT / "_cache"))
        logs = Path(tempfile.mkdtemp(prefix="prewarm-", dir=out)) if eligible else None
    except (OSError, ValueError) as exc:
        print(f"COMPILER_CHECK_SUITE: prewarm unavailable: {exc}", file=sys.stderr)
        return execute_hosted_shard(command, out, index, env, None, 0)
    if logs is None:
        return execute_hosted_shard(command, out, index, env, {}, 0)

    started = time.perf_counter_ns()
    prewarm_rss = {}
    try:
        if env.get("OURO_CI_PREPARED_TEST") == "1":
            compiler = ROOT / env["OURO_C_BUILD_DIR"] / "ouro1"
            verify_prepared_runner(logical_runner, runner, compiler)
        try:
            # The verified runner primes shared runtime objects. Hold the lease to prevent eviction.
            with cache_build_access(cfg):
                prepared = _prewarm_fixtures(command, out, index, {**env, "OURO_TEST_BUILD": wrapper},
                                             logs, workers, prewarm_rss, deadline=deadline)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            prepared = None
            with suppress(OSError):
                (logs / "fallback.log").write_text(f"{exc}\n", encoding="utf-8")
        return execute_hosted_shard(command, out, index, env, prepared, time.perf_counter_ns() - started, prewarm_rss)
    finally:
        try:
            trim_cache(cfg)
        except OSError as exc:
            with suppress(OSError):
                (logs / "cache-trim.log").write_text(f"{exc}\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--runner", type=Path)
    modes.add_argument("--fixture-plan", action="store_true", help="print the repository's fixed fixture assignment")
    modes.add_argument("--profile-preprocess", nargs="+", metavar="SOURCE",
                       help="measure repeated source visits and preprocessing allocations during compiler checks")
    parser.add_argument("--compiler", type=Path, help="existing compiler for --profile-preprocess")
    modes.add_argument("--balance-reports", type=Path, nargs="+", metavar="REPORT",
                       help="balance from a full local shards.json or all sixteen hosted shard.json reports")
    modes.add_argument("--compare-shards", type=Path, nargs="+", metavar="REPORT",
                       help="compare measured fixture work for 8, 12 and 16 shards using the same reports")
    modes.add_argument("--collect-results", type=Path, metavar="DIR",
                       help="collect a single Linux cohort from PR or Full gate receipts")
    parser.add_argument("--update-inventory", action="store_true",
                        help="write the balanced order to the native fixture inventory")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--verify-with", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--prewarm-shard", help=argparse.SUPPRESS)
    parser.add_argument("--jobs", default="")
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--suite-probe-failure", action="store_true")
    args = parser.parse_args()
    if (args.profile_preprocess is None) != (args.compiler is None):
        parser.error("--profile-preprocess and --compiler must be used together")
    if args.update_inventory and not args.balance_reports:
        parser.error("--update-inventory requires --balance-reports")
    if args.collect_results is not None and args.out is None:
        parser.error("--collect-results requires --out")
    if args.runner is None and ((args.out is not None and args.collect_results is None)
                                or args.prewarm_shard is not None or args.verify_with is not None
                                or args.native or args.jobs or args.suite_probe_failure):
        mode = "preprocessing profile" if args.profile_preprocess else "fixture plan"
        parser.error(f"runner options cannot be combined with a {mode}")
    if args.prewarm_shard is not None and (args.verify_with is not None or args.native or args.suite_probe_failure
                                          or args.jobs):
        parser.error("--prewarm-shard cannot be combined with --verify-with, --native, --suite-probe-failure, or --jobs")
    try:
        if args.profile_preprocess:
            print(json.dumps(profile_preprocessing(ROOT, args.compiler, args.profile_preprocess), indent=2))
            return 0
        if args.collect_results is not None:
            from ci_results import COMPILER_ENV, PLAN_ENV

            env = os.environ
            if env.get("GITHUB_EVENT_NAME") == "schedule" or (PLAN_ENV in env and COMPILER_ENV in env):
                count = collect_results(ROOT, args.collect_results, args.out, env)
                print(f"Linux compiler shard profile covers {COMPILER_SHARDS} shards and {count} fixtures.")
            else:
                message = collect_results(ROOT, args.collect_results, args.out)
                print(message)
                if summary := env.get("GITHUB_STEP_SUMMARY"):
                    with Path(summary).open("a", encoding="utf-8") as stream:
                        stream.write("\n" + message + "\n\nReproduce on the tested checkout with "
                                     "`python3 scripts/compiler_shards.py --collect-results RESULTS --out profile.json`.\n")
            return 0
        if args.runner is None:
            if args.compare_shards:
                plan = compare_shard_counts(ROOT, args.compare_shards)
            elif args.balance_reports:
                plan = rebalance_from_reports(ROOT, args.balance_reports, update_inventory=args.update_inventory)
            else:
                plan = fixture_plan(ROOT)
            print(json.dumps(plan, indent=2))
            return 0
        requested = DEFAULT_JOBS
        if args.jobs == "auto":
            requested = os.cpu_count() or 1
        elif args.jobs:
            requested = positive_integer(args.jobs, "OURO_JOBS")
        runner = args.runner.resolve()
        if os.name == "nt" and not runner.is_file():
            runner = Path(f"{runner}.exe")
        if args.verify_with is not None:
            verify_prepared_runner(args.runner.resolve(), runner, args.verify_with.resolve())
            return 0
        if args.out is None:
            parser.error("--out is required when running shards")
        if args.prewarm_shard is not None:
            return run_hosted_shard(runner.resolve(strict=True), args.out.resolve(strict=True), args.prewarm_shard)
        return run_shards(runner.resolve(strict=True), args.out.resolve(strict=True),
                          jobs=bounded_jobs(requested), native=args.native,
                          probe_failure=args.suite_probe_failure)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"COMPILER_CHECK_SUITE: FAIL {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
