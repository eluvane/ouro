"""Run the complete compiler suite using the native inventory's shards."""
from __future__ import annotations

import argparse
from contextlib import suppress
from heapq import nlargest
import json
import os
from pathlib import Path
import re
import shutil
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG
import subprocess
import sys
import tempfile
import time
from typing import TYPE_CHECKING

from local_scheduler import (
    Allocation, CheckoutSnapshot, DEFAULT_JOBS, JOBS_ENV, MEMORY_ENV, Task,
    available_memory_mib, bounded_jobs, positive_integer, run_tasks,
)
from repo_support import finite_number, hash_json, write_json_atomic

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

ROOT = Path(__file__).resolve().parents[1]
COMPILER_SHARDS = 16
SHARD_MEMORY_MIB = 3072
SHARD_PREWARM_MEMORY_MIB = 2 * SHARD_MEMORY_MIB
SHARD_PREWARM_ENV = "OURO_CI_COMPILER_SHARD_PREWARM"
# Match the compiler fixture timeout in tools/test/process_model.ouro.
SHARD_PREWARM_TIMEOUT_S = 1800
SHARD_REPORT_KIND = "ouro.compiler-shards.v1"
FIXTURE_REPORT_KIND = "ouro.compiler-shard-result.v1"
TIMING_REPORT_LIMIT = 8
TIMING_REPORT_MAX_BYTES = 256 * 1024


def fixture_plan(root: Path) -> dict[str, list[str]]:
    from ci_gate import compiler_fixture_roots, compiler_shard_entries

    inventory = compiler_fixture_roots(root)
    return {f"compiler-checking-{index}": compiler_shard_entries(inventory, index)
            for index in range(1, COMPILER_SHARDS + 1)}


def _balanced_fixture_shards(inventory: Sequence[str], costs: dict[str, int],
                             dependencies: dict[str, set[str]], shard_count: int) -> list[list[str]]:
    from ci_gate import compiler_shard_entries

    isolated = compiler_shard_entries(inventory, COMPILER_SHARDS)
    regular = inventory[:-1]
    regular_count = shard_count - 1
    if (not 1 <= regular_count <= len(regular) or len(inventory) != len(set(inventory))
            or set(inventory) != costs.keys() or set(inventory) != dependencies.keys()
            or any(type(cost) is not int or cost <= 0 for cost in costs.values())):
        raise ValueError("fixture costs must cover each current compiler fixture exactly once")
    if shard_count == COMPILER_SHARDS:
        previous = [compiler_shard_entries(inventory, index) for index in range(1, COMPILER_SHARDS)]
    else:
        previous = [list(regular[index::regular_count]) for index in range(regular_count)]
    capacities = [len(shard) for shard in previous]
    shards: list[list[str]] = [[] for _ in capacities]
    loads = [0] * len(shards)
    shared: list[set[str]] = [set() for _ in capacities]
    for path in sorted(regular, key=lambda entry: (-costs[entry], entry)):
        available = (i for i, shard in enumerate(shards) if len(shard) < capacities[i])
        selected = min(available, key=lambda i, path=path: (
            loads[i], -len(shared[i].intersection(dependencies[path])), len(shards[i]), i,
        ))
        shards[selected].append(path)
        loads[selected] += costs[path]
        shared[selected].update(dependencies[path])
    previous_loads = [sum(costs[path] for path in shard) for shard in previous]
    previous_imports = sum(len(set().union(*(dependencies[path] for path in shard))) for shard in previous)
    if (sorted(loads, reverse=True), sum(map(len, shared))) >= (sorted(previous_loads, reverse=True), previous_imports):
        return [*previous, isolated]
    return [*shards, isolated]


def balanced_fixture_order(inventory: Sequence[str], costs: dict[str, int],
                           dependencies: dict[str, set[str]]) -> list[str]:
    *regular, isolated = _balanced_fixture_shards(inventory, costs, dependencies, COMPILER_SHARDS)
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


def _fixture_costs(shard: dict, expected: list[str], path: Path) -> dict[str, int]:
    samples = shard.get("fixture_costs")
    if not isinstance(samples, list) or len(samples) != len(expected):
        raise ValueError(f"{path}: missing compiler fixture measurements")
    costs = {}
    for entry, sample in zip(expected, samples, strict=True):
        if not isinstance(sample, dict) or sample.get("fixture") != entry:
            raise ValueError(f"{path}: invalid cost for {entry}")
        prepare, run = sample.get("prepare_ns"), sample.get("run_ns")
        if type(prepare) is not int or type(run) is not int or min(prepare, run) < 0:
            raise ValueError(f"{path}: invalid phase timing for {entry}")
        costs[entry] = prepare + run
    return costs


def _measured_fixtures(root: Path, paths: Sequence[Path]) -> tuple[list[str], dict[str, int], dict[str, set[str]]]:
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
    for path in paths:
        report = json.loads(path.read_bytes(), object_pairs_hook=_unique_timing_report_fields)
        if not isinstance(report, dict):
            raise ValueError(f"{path}: expected a compiler shard report")
        if report.get("kind") == SHARD_REPORT_KIND and len(paths) == 1:
            checks = {gate.rsplit("-", 1)[1]: [f"COMPILER_CHECK_OK {names[entry]}-run" for entry in entries]
                      for gate, entries in expected.items()}
            if (not isinstance(report.get("native"), bool)
                    or report.get("checkout_key") != CheckoutSnapshot(root).content_key()
                    or _matching_shard_timings(report, checks, digest, native=report["native"]) is None):
                raise ValueError(f"{path}: stale or incomplete local compiler run")
            for shard in report["shards"]:
                gate = f"compiler-checking-{shard['shard']}"
                costs.update(_fixture_costs(shard, expected[gate], path))
                remaining.remove(gate)
            break
        gate = report.get("gate")
        identity = tuple(report.get(key) for key in ("run_id", "run_attempt", "revision", "plan_digest"))
        if (not isinstance(gate, str) or gate not in remaining or report.get("kind") != FIXTURE_REPORT_KIND
                or report.get("status") != "pass" or report.get("inventory_sha256") != digest
                or type(report.get("returncode")) is not int or report["returncode"] != 0
                or report.get("fixture_ids") != expected[gate] or report.get("completed_fixture_ids") != expected[gate]
                or not all(isinstance(value, str) and value for value in identity)
                or (cohort is not None and identity != cohort)):
            raise ValueError(f"{path}: duplicate, stale, incomplete or incompatible compiler shard report")
        if cohort is None:
            checked_commit(root, identity[2])
            cohort = identity
        remaining.remove(gate)
        costs.update(_fixture_costs(report, expected[gate], path))
    if remaining:
        raise ValueError(f"missing compiler shard reports: {', '.join(sorted(remaining))}")
    dependencies = {entry: set(quoted_import_targets((root / entry).read_text(encoding="utf-8"), entry))
                    for entry in inventory}
    return inventory, costs, dependencies


def compare_shard_counts(root: Path, paths: Sequence[Path]) -> dict:
    from ci_gate import compiler_shard_entries

    inventory, costs, dependencies = _measured_fixtures(root, paths)

    def layout(shards: list[list[str]]) -> dict:
        groups = [{"fixture_ids": entries, "fixture_work_ns": sum(costs[entry] for entry in entries)}
                  for entries in shards]
        return {"shard_count": len(shards), "max_shard_fixture_work_ns": max(group["fixture_work_ns"] for group in groups),
                "shards": groups}

    registered = [compiler_shard_entries(inventory, index) for index in range(1, COMPILER_SHARDS + 1)]
    return {"kind": "ouro.compiler-shard-work-model.v1", "fixture_count": len(inventory),
            "total_fixture_work_ns": sum(costs.values()), "registered": layout(registered),
            "balanced": [layout(_balanced_fixture_shards(inventory, costs, dependencies, count))
                         for count in (8, 12, COMPILER_SHARDS)]}


def rebalance_from_reports(root: Path, paths: Sequence[Path], *, update_inventory: bool) -> dict[str, list[str]]:
    from ci_gate import compiler_shard_entries

    inventory, costs, dependencies = _measured_fixtures(root, paths)
    ordered = balanced_fixture_order(inventory, costs, dependencies)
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
        started_ns = finished_ns = native_ns = 0
        with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
            command = [str(runner), "--native-suite=compiler-checking", f"--out={artifacts.as_posix()}",
                       f"--shard={task.name}/{COMPILER_SHARDS}"]
            if probe_failure:
                command.append("--suite-probe-failure")
            try:
                snapshot.copy_to(checkout)
                env = shard_environment(checkout, artifacts, allocation, tools)
                started_ns = time.time_ns()
                native_start = time.perf_counter_ns()
                result = subprocess.run(command, cwd=checkout, env=env, stdout=stdout, stderr=stderr)
                native_ns = time.perf_counter_ns() - native_start
                finished_ns = time.time_ns()
            except (OSError, ValueError) as exc:
                stderr.write(f"COMPILER_CHECK_SUITE: shard {task.name}: {exc}\n".encode())
                returncode = 1
            else:
                returncode = result.returncode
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
                **fixture_metrics(checkout, artifacts, fixtures[task.name], passed=passed, started_ns=started_ns,
                                  finished_ns=finished_ns, native_ns=native_ns, prewarmed={}, prewarm_ns=0)}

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
    # Prioritize these cold builds only while they share a two-worker shard.
    if long_builds.issubset(names):
        return sorted(names, key=lambda name: name not in long_builds)
    return names


def _prewarm_fixtures(command: list[str], out: Path, index: int, env: dict[str, str], logs: Path) -> dict[str, int] | None:
    from ci_gate import compiler_fixture_rows, compiler_shard_entries
    from native_tool_build import COMPILER_SHARD_C_WORKERS_ENV
    from ourosmith.limits import run_limited_bytes

    compiler = ROOT / env["OURO_C_BUILD_DIR"] / "ouro1"
    if env.get("OURO_CI_PREPARED_TEST") != "1":
        verify = [sys.executable, "scripts/native_tool_build.py", "tools/test/main.ouro", command[0],
                  "--compiler", str(compiler), "--check"]
        with (logs / "runner-check.log").open("wb") as log:
            verified = subprocess.run(verify, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=60)
        if verified.returncode:
            raise ValueError("runner cache evidence differs")

    names = {path: name for name, path in compiler_fixture_rows(ROOT)}
    entries = compiler_shard_entries(list(names), index)
    listed = subprocess.run([*command, "--list"], cwd=ROOT, env=env, capture_output=True, timeout=30)
    if listed.returncode or listed.stderr or listed.stdout.decode("utf-8").splitlines() != entries:
        raise ValueError("runner fixture inventory differs")

    by_name = {names[path]: path for path in entries}

    def build_fixture(task: Task, allocation: Allocation) -> tuple[bool, int]:
        worker_env = {**env, **allocation.environment()}
        worker_env.pop(COMPILER_SHARD_C_WORKERS_ENV, None)
        name = task.name
        started = time.perf_counter_ns()
        result = run_limited_bytes(["sh", env["OURO_TEST_BUILD"], by_name[name], str(out / f"{name}.exe")],
                                   cwd=ROOT, env=worker_env, timeout_s=SHARD_PREWARM_TIMEOUT_S,
                                   memory_mb=allocation.memory_mib)
        elapsed = time.perf_counter_ns() - started
        (logs / f"{name}.stdout").write_bytes(result.stdout)
        (logs / f"{name}.stderr").write_bytes(result.stderr)
        return result.status != "ok" or result.returncode != 0, elapsed

    tasks = [Task(name, max_jobs=1, memory_mib=SHARD_MEMORY_MIB) for name in prewarm_fixture_order(list(by_name))]
    results, stats = run_tasks(tasks, jobs=2, memory_mib=SHARD_PREWARM_MEMORY_MIB, run=build_fixture,
                               stop=lambda result: result[0])
    write_json_atomic(logs / "prewarm.json", {
        "schedule": stats, "failed": [name for name in by_name if name in results and results[name][0]],
        "not_run": [name for name in by_name if name not in results],
        "fixture_prepare_ns": {by_name[name]: elapsed for name, (_, elapsed) in results.items()},
    })
    if len(results) != len(tasks) or any(failed for failed, _ in results.values()):
        return None
    return {by_name[name]: elapsed for name, (_, elapsed) in results.items()}


def fixture_phase_costs(root: Path, out: Path, fixtures: dict[str, str], *, started_ns: int, finished_ns: int,
                        prewarmed: dict[str, int]) -> list[dict]:
    """Measure native phases at their log writes before artifact upload changes file timestamps."""
    costs = []
    previous = started_ns
    for name, entry in fixtures.items():
        checked, built, completed = ((out / f"{name}.{extension}").stat().st_mtime_ns
                                     for extension in ("check", "build", "err"))
        if (root / entry).with_suffix(".golden").is_file():
            golden = (out / f"{name}.diff").stat().st_mtime_ns
            if golden < completed:
                raise ValueError(f"{entry}: stale golden comparison")
            completed = golden
        if not previous <= checked <= built <= completed <= finished_ns:
            raise ValueError(f"{entry}: fixture log timestamps are stale or out of order")
        costs.append({"fixture": entry, "prepare_ns": prewarmed.get(entry, 0) + built - previous,
                      "run_ns": completed - built})
        previous = completed
    return costs


def fixture_metrics(root: Path, out: Path, fixtures: dict[str, str], *, passed: bool, started_ns: int,
                    finished_ns: int, native_ns: int, prewarmed: dict[str, int] | None, prewarm_ns: int) -> dict:
    report = {"fixture_costs": None, "prepare_s": None, "run_s": None, "timing_error": None,
              "prewarm_s": prewarm_ns / 1e9, "native_suite_s": native_ns / 1e9}
    if prewarmed is None:
        report["timing_error"] = "fixture prewarm did not complete"
    elif passed:
        try:
            costs = fixture_phase_costs(root, out, fixtures, started_ns=started_ns, finished_ns=finished_ns,
                                        prewarmed=prewarmed)
        except (OSError, ValueError) as exc:
            report["timing_error"] = str(exc)
        else:
            # Fixture work can overlap during prewarm. The shard pays that elapsed time once.
            native_prepare = sum(row["prepare_ns"] - prewarmed.get(row["fixture"], 0) for row in costs)
            report.update(fixture_costs=costs, prepare_s=(prewarm_ns + native_prepare) / 1e9,
                          run_s=sum(row["run_ns"] for row in costs) / 1e9)
    return report


def execute_hosted_shard(command: list[str], out: Path, index: int, env: dict[str, str],
                         prepared: dict[str, int] | None, prewarm_ns: int) -> int:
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
    started_ns = time.time_ns()
    started = time.perf_counter_ns()
    native_env = env.copy()
    native_env.pop("OURO_CI_PLAN_DIGEST", None)
    with subprocess.Popen(command, cwd=ROOT, env=native_env, stdout=subprocess.PIPE) as process:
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
    elapsed_ns = time.perf_counter_ns() - started
    finished_ns = time.time_ns()
    passed = code == 0 and matched and printed == len(expected)
    report = {
        "kind": FIXTURE_REPORT_KIND, "gate": f"compiler-checking-{index}", "status": "pass" if passed else "failed",
        "returncode": code, "inventory_sha256": hash_json(rows), "fixture_ids": entries,
        "completed_fixture_ids": completed,
        **fixture_metrics(ROOT, out, fixtures, passed=passed, started_ns=started_ns, finished_ns=finished_ns,
                          native_ns=elapsed_ns, prewarmed=prepared, prewarm_ns=prewarm_ns),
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
    command = [str(runner), "--native-suite=compiler-checking", f"--out={out}", f"--shard={shard}"]
    allowed = {f"{index}/{COMPILER_SHARDS}": index for index in range(1, COMPILER_SHARDS + 1)}
    index = allowed.get(shard)
    if index is None:
        status = subprocess.run(command, cwd=ROOT, env=env).returncode
        return status if status >= 0 else 128 - status
    (out / "shard.json").unlink(missing_ok=True)

    if (not warm or index == COMPILER_SHARDS or sys.platform != "linux"
            or env.get("GITHUB_ACTIONS") != "true" or env.get("GITHUB_EVENT_NAME") != "pull_request"
            or env.get(JOBS_ENV) != "2" or MEMORY_ENV not in env
            or out != ROOT / "_build" / f"compiler_check_suite_{index}" or runner != out / "ouro-test-suite"
            or env.get("OURO_TEST_BUILD") != (ROOT / "scripts/build_tool.sh").as_posix()
            or env.get("OURO_BUILD_TOOL_MODE", "native") != "native"
            or not env.get("OURO_C_BUILD_DIR")):
        return execute_hosted_shard(command, out, index, env, {}, 0)

    try:
        memory = available_memory_mib()
        cfg = load_config(argparse.Namespace())
        eligible = (bounded_jobs(2) == 2 and memory is not None and memory >= SHARD_PREWARM_MEMORY_MIB
                    and cfg.get_bool("cache_enabled") and cfg.path("cache_dir").resolve().is_relative_to(ROOT / "_cache"))
        logs = Path(tempfile.mkdtemp(prefix="prewarm-", dir=out)) if eligible else None
    except (OSError, ValueError) as exc:
        print(f"COMPILER_CHECK_SUITE: prewarm unavailable: {exc}", file=sys.stderr)
        return execute_hosted_shard(command, out, index, env, None, 0)
    if logs is None:
        return execute_hosted_shard(command, out, index, env, {}, 0)

    started = time.perf_counter_ns()
    try:
        if env.get("OURO_CI_PREPARED_TEST") == "1":
            compiler = ROOT / env["OURO_C_BUILD_DIR"] / "ouro1"
            verify_prepared_runner(out / "ouro-test-suite", runner, compiler)
        try:
            # The verified runner primes shared runtime objects. Hold the lease to prevent eviction.
            with cache_build_access(cfg):
                prepared = _prewarm_fixtures(command, out, index, env, logs)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            prepared = None
            with suppress(OSError):
                (logs / "fallback.log").write_text(f"{exc}\n", encoding="utf-8")
        return execute_hosted_shard(command, out, index, env, prepared, time.perf_counter_ns() - started)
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
    modes.add_argument("--balance-reports", type=Path, nargs="+", metavar="REPORT",
                       help="balance from a full local shards.json or all sixteen hosted shard.json reports")
    modes.add_argument("--compare-shards", type=Path, nargs="+", metavar="REPORT",
                       help="compare measured fixture work for 8, 12 and 16 shards using the same reports")
    parser.add_argument("--update-inventory", action="store_true",
                        help="write the balanced order to the native fixture inventory")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--verify-with", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--prewarm-shard", help=argparse.SUPPRESS)
    parser.add_argument("--jobs", default="")
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--suite-probe-failure", action="store_true")
    args = parser.parse_args()
    if args.update_inventory and not args.balance_reports:
        parser.error("--update-inventory requires --balance-reports")
    if args.runner is None and (args.out is not None or args.prewarm_shard is not None or args.verify_with is not None
                                or args.native or args.jobs or args.suite_probe_failure):
        parser.error("runner options cannot be combined with a fixture plan")
    if args.prewarm_shard is not None and (args.verify_with is not None or args.native or args.suite_probe_failure
                                          or args.jobs):
        parser.error("--prewarm-shard cannot be combined with --verify-with, --native, --suite-probe-failure, or --jobs")
    try:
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
