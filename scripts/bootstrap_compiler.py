#!/usr/bin/env python3
"""Build a current C-hosted compiler from separately pinned historical inputs.

This host driver freezes bytes, invokes Ouro, compares complete generated C and
publishes the checked successor. It does not interpret or accept Ouro programs.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
from contextlib import contextmanager
from functools import cache
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import sysconfig
import tempfile
import threading
import time

import bootstrap_historical
import bootstrap_inputs
import compact_source
import frontend_regen as frontend
import repo_support
from local_scheduler import MEMORY_ENV, Allocation, available_memory_mib, positive_integer
from ourosmith.limits import RunBytesResult, RunResult, clean_env, run_limited, run_limited_bytes
from pack_frontend import hook_prelude_arithmetic
from repo_support import configure_native_stack, hash_json, memory_aware_jobs, read_json_object_or_none, sha256_file, write_json_atomic
from scoped_host_export_consumers import BACKEND_ROOT, current_backend_scoped_aliases
from selfhost_module_cache import cached_import_parser, quoted_import_targets

ROOT = Path(__file__).resolve().parents[1]
KIND = "ouro.current-c-bootstrap.v1"
FUEL = "999999"
MEMORY_MIB = 3072
WORKER_MEMORY_MIB = 1024
COMPILE_WORKER_MEMORY_MIB = 512
MEMORY_RESERVE_MIB = 1024
TIMEOUT_S = 900
SINGLE_COMMAND = Allocation(1, MEMORY_MIB)
LOCAL_CACHE_ENV = "OURO_CI_BOOTSTRAP_CACHE"
FRONTEND_ABI_SLOT_ENV = "OURO_BOOTSTRAP_FRONTEND_ABI_SLOT"
C_TOOLCHAIN_ENV_KEYS = ("CPATH", "C_INCLUDE_PATH", "LIBRARY_PATH", "SDKROOT",
                        "MACOSX_DEPLOYMENT_TARGET", "SOURCE_DATE_EPOCH")
CURRENT_EVIDENCE = ("report.json", "inputs.json",
                    *(f"out/{phase}/{name}" for phase in ("p1", "p2") for name in ("driver_u.c", "backend_u.c")))
HISTORICAL_HELPERS = (
    "scripts/bootstrap_compiler.py", "scripts/bootstrap_historical.py", "scripts/bootstrap_inputs.py", "scripts/compact_source.py", "scripts/ouro_build.py",
    "scripts/generated_c_shards.py", "scripts/frontend_regen.py", "scripts/selfhost_module_cache.py",
    "scripts/scoped_host_exports.py", "scripts/scoped_host_export_routes.py",
    "scripts/scoped_host_export_consumers.py", "scripts/structural_quality_legacy.py",
    "scripts/pack_frontend.py", "scripts/emit_frontend.sh", "scripts/stage_loop.py", "scripts/stage_loop.sh",
    "scripts/repo_support.py", "scripts/local_scheduler.py", "scripts/ouro_seal.py", "scripts/build_tool.sh",
    "scripts/python.sh", "scripts/ourosmith/__init__.py", "scripts/ourosmith/limits.py",
    "scripts/ourosmith/windows_job.py", "scripts/ourosmith/exec_child.py", "Ouro.seal",
)
HELPERS = (*HISTORICAL_HELPERS, "scripts/native_tool_build.py")
RUNTIME = (
    "runtime/bootstrap.c", "runtime/frontend_link.c", "runtime/ouro_rt.c", "runtime/ouro_rt.h",
    "runtime/ouro_host_values.h", "runtime/ouro_io.c", "runtime/ouro_io.h", "runtime/ouro_prog_main.c",
    "runtime/ouro_loopback.c", "runtime/ouro_loopback.h",
)
ABI_ROOT = "tests/compiler_abi_tests.ouro"
ABI_CHECK_LABEL = "accept-" + Path(ABI_ROOT).stem
_, PIPELINE_MODULE, PIPELINE_ROOT, _ = frontend.PIPELINE_TU
ACCEPTANCE_ROOTS = ("std/prelude.ouro", "std/data.ouro", "tools/collect.ouro", ABI_ROOT)
ABI_STDOUT = """PASS lexer/parser/resolver share declarations and intern state
PASS closed checked parser retains private metadata and AST projection
PASS private declaration metadata keeps its parsed member identity
PASS private effect metadata includes its operation
PASS lexer malformed result crosses parser callback
PASS lexer exhaustion crosses parser callback
PASS parser error crosses unit callback
PASS resolver error retains code and missing path
PASS 255 ordinary declarations retain the complete closure
PASS 256 ordinary declarations use only graph fuel
PASS large root and imported unit use only graph fuel
PASS interleaved imports retain dependency order and diamond deduplication
PASS zero graph fuel retains the entry path
PASS exhausted graph fuel retains the next import path
PASS exhausted nested graph retains the next import path
PASS graph cycle retains code and repeated path
PASS missing graph unit retains code and missing path
PASS compiler result retains named core
PASS checked emission retains exact bodies and requested order
PASS checked emission retains first definitions and ignores metadata
PASS checked emission rejects missing and bodyless declarations
PASS compiler error retains code and detail
PASS lower environment preserves constructor and hint fields
PASS import preprocessing retains registry values
PASS alias masking preserves byte offsets and qualified markers
PASS raw import alias preserves bytes and decoded module path
PASS record callback retains nested record model values
PASS record callback carries compiler-owned alias metadata
PASS text-only record wrapper cannot drop required alias metadata
PASS preprocessors share successful source value
PASS preprocessor error crosses pipeline callback
PASS checked erasure resolves a global universe alias
PASS checked erasure resolves a local universe alias
PASS checked erasure keeps Nat alias data binders
PASS checked erasure respects local universe alias shadowing
PASS checked erasure drops beta computed type arguments
PASS checked erasure drops let computed type arguments
PASS checked erasure drops closed case computed type arguments
PASS checked erasure retains beta computed data arguments
PASS checked erasure retains let computed data arguments
PASS checked erasure retains polymorphic functions as values
PASS checked erasure reports exhausted preparation
PASS checked erasure reports an unsupported residual type computation
PASS checked erasure resolves type cases controlled by local data
PASS checked erasure keeps repeated runtime lets without expansion
PASS checked erasure drops repeated type lets without expansion
PASS checked erasure bounds deferred type expansion
PASS checked erase application drops its witness and continuation closure
PASS checked erase application rejects runtime use of the witness
PASS checked erase application rejects witness capture
PASS checked erase application rejects a match on the witness
PASS checked erase application requires an inline continuation
PASS checked erase application rejects a transitive proof axiom
PASS checked erase application rejects an unused partial application
PASS checked named erasure projects dependent parameters and saturated calls
PASS checked named erasure rejects a runtime match
PASS checked named erasure rejects runtime closure capture
PASS checked named erasure rejects aliases
PASS checked named erasure rejects unused partial calls
PASS checked named erasure rejects a transitive witness axiom
PASS checked named erasure cannot serve as an unchecked C entry
PASS checked named erasure cannot serve as an unchecked C eval root
PASS checked execution selects a certified alternative only for emission
PASS checked C emission preserves the first body failure after classification
PASS checked execution retains calls without an admissible alternative
PASS checked execution retains the checked call when optional proof fuel runs out
PASS path-only DFS matches full closure order across diamond and duplicate edges
PASS path-only DFS keeps first duplicate unit lookup
PASS path-only DFS does not visit unreachable missing or cyclic units
PASS path-only DFS retains missing entry and dependency details
PASS path-only DFS retains self and nested cycle details
PASS path-only DFS preserves the first missing or cyclic sibling failure
PASS path-only DFS retains exact graph fuel transitions
PASS path-only visit checks fuel then imported paths before stack and lookup
PASS path-only import mode preserves nonimport and empty-mode fuel
PASS path-only DFS spends no extra graph fuel on 256 local declarations
PASS path-only DFS keeps root foreign and unreachable owner closures separate
PASS plain parsed import retains full-resolver path projection
PASS qualified parsed import retains full-resolver path projection
PASS selected imports and local opens retain full-resolver path projection
PASS successful path projection does not authorize a private selected member
COMPILER_ABI: PASS
"""
PROBE = '''import "std/data.ouro";
intrinsic String : Type := "ouro.string";
intrinsic prim_string_index : String -> String -> Maybe Nat := "ouro.string.index";
inductive IndexTag (value : Maybe Nat) : Type :=
  | IndexProof : IndexTag value;

def exact_index : IndexTag (prim_string_index "abc" "b") := IndexProof (Just Nat INDEX);
'''


def fail(message: str):
    raise RuntimeError("BOOTSTRAP: FAIL " + message)


def c_toolchain_environment() -> dict[str, str]:
    return {name: value for name in C_TOOLCHAIN_ENV_KEYS if (value := os.environ.get(name)) is not None}


def build_timing() -> dict:
    """Keep invocation diagnostics separate from the verified bootstrap evidence."""
    observation = {"cache": "not_checked", "source": None, "reason": "not_started",
                   "input_key": None, "verification_s": 0.0, "stage_span_s": None}
    return {"kind": "ouro.compiler-build-timing.v1", "status": "failed", "build_s": 0.0,
            "outer_cache_hit": {"true": True, "false": False, "": False}.get(os.environ.get("COMPILER_CACHE_HIT")),
            "current": {**observation, "binary_sha256": None},
            "historical": {**observation, "packet_sha256": None, "restored_bytes": 0, "saved_bytes": 0}}


@contextmanager
def measure_build_time(row: dict | None, field: str):
    if row is None:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        row[field] += time.perf_counter() - started


def current_inputs(root: Path, cfg, build, *, compact_sources: bool = False) -> dict:
    roots = [source for _tag, _module, source, _file in frontend.FRONTEND_TUS] + [BACKEND_ROOT]
    graph, captured = frontend.capture_unit_inputs([*roots, *ACCEPTANCE_ROOTS], source_root=root)
    if len(roots) != 15 or any(not units or units[-1] != source for source, units in graph.items()):
        fail("incomplete current source graph")
    paths = {*HELPERS, *RUNTIME, *(name for units in graph.values() for name in units),
             *(path.relative_to(root).as_posix() for path in (root / "runtime").glob("*.h"))}
    cc, location = build.locate_cc(cfg)
    cc_path = Path(location or cc).resolve()
    sources = {name: captured[name].sha256 if name in captured else sha256_file(root / name)
               for name in sorted(paths)}
    bridge2 = bootstrap_inputs.bridge2_inputs(root)
    return {"kind": KIND, "roots": roots, "unit_graph": graph, "sources": sources,
        **({"bridge2": bridge2} if bridge2 else {}),
        "source_form": compact_source.KIND if compact_sources else "original",
        "archive_sha256": sha256_file(root / bootstrap_inputs.ARCHIVE),
        "manifest_sha256": sha256_file(root / bootstrap_inputs.MANIFEST),
        "stage0": {name: sha256_file(root / name) for name in bootstrap_inputs.STAGE0},
        "cc": cc, "cc_executable": str(cc_path),
        "cc_id": build.compiler_id(cc, location=location or str(cc_path)), "cc_sha256": sha256_file(cc_path),
        "platform": sys.platform, "machine": sysconfig.get_platform(),
        "cflags": build.profile_cflags(cfg), "link_flags": build.host_link_flags(cfg),
        "environment": c_toolchain_environment()}


def historical_key(selected: dict, workers: int, *, host: dict | None = None) -> str:
    fields = ("kind", "archive_sha256", "manifest_sha256", "stage0", "roots", "cc", "cc_executable", "cc_id",
              "cc_sha256", "platform", "machine", "cflags", "link_flags", "environment")
    return hash_json({**{field: selected[field] for field in fields}, "format": bootstrap_historical.KIND,
                      **({"bridge2": selected["bridge2"]} if "bridge2" in selected else {}),
                      "workers": workers, "host": bootstrap_historical.host_identity() if host is None else host, "fuel": FUEL,
                      "helpers": {name: selected["sources"][name] for name in HISTORICAL_HELPERS}})


def copy_input(source: Path, destination: Path, expected: str, *additional_destinations: Path) -> None:
    data = source.read_bytes()
    if bootstrap_inputs.digest(data) != expected or sha256_file(source) != expected:
        fail("source changed while freezing " + str(source))
    for path in (destination, *additional_destinations):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)


def changed_inputs(work: Path, snapshot: dict) -> list[str]:
    return [name for name, digest in snapshot["inputs"].items()
            if not (work / name).is_file() or sha256_file(work / name) != digest]


def current_unchanged(root: Path, selected: dict) -> bool:
    names = {**selected["sources"], **selected["stage0"],
             bootstrap_inputs.ARCHIVE: selected["archive_sha256"], bootstrap_inputs.MANIFEST: selected["manifest_sha256"]}
    return (bootstrap_inputs.bridge2_inputs(root) == selected.get("bridge2", {})
            and all((root / name).is_file() and sha256_file(root / name) == digest for name, digest in names.items()))


def stage_graph(snapshot: dict, phase: str) -> dict:
    if phase == "bridge":
        return snapshot["bridge_graph"]
    if phase == "bridge2":
        return snapshot["bridge2_graph"]
    return snapshot["selected"]["unit_graph"]


def _checked_backend_exports(text: str, units: list[str], root: Path, digests: dict[str, str], *,
                             prefix: str = "", installed: bool = False) -> str:
    sources = {}

    def capture(data: bytes, name: str) -> list[str]:
        if repo_support.sha256_bytes(data) != digests.get(prefix + name):
            raise ValueError(f"backend export source changed: {name}")
        source = repo_support.decode_source_text(data)
        sources[name] = source
        return quoted_import_targets(source, name)

    try:
        if not text.startswith('#include "ouro_rt.h"'):
            raise ValueError("missing backend C header")
        canonical = frontend.collect_units_many([BACKEND_ROOT], parse_bytes=capture, source_root=root)[BACKEND_ROOT]
        if not installed:
            # Check the producer's own getters before driver aliases add duplicate getter IDs.
            hook_prelude_arithmetic(text, units, canonical, BACKEND_ROOT, sources, "_be", installed=True)
        return current_backend_scoped_aliases(text, units, canonical, sources, installed=installed)
    except (RuntimeError, SystemExit, ValueError) as error:
        raise RuntimeError(f"BOOTSTRAP: FAIL backend export validation: {error}") from error


def freeze(root: Path, work: Path, selected: dict, cfg) -> dict:
    import ouro_build as build

    requested, workers, budget, throttle_note = bootstrap_worker_plan(cfg.values, build)
    if throttle_note:
        build.log(cfg, "BOOTSTRAP: " + throttle_note)
    config = {**cfg.values, "jobs": workers}
    manifest = bootstrap_inputs.unpack(work / "historical", root)
    historical_roots = {"c0": "historical/c0", "bridge": "historical/bridge"}
    extra = {}
    if "bridge2" in selected:
        next_manifest = bootstrap_inputs.unpack(work / "historical/next", root, bridge2=True)
        if next_manifest["stage0"] != manifest["stage0"] or next_manifest["ordered_roots"] != selected["roots"]:
            fail("second bridge stage0 or ordered roots changed")
        historical_roots["bridge2"] = "historical/next/bridge2"
        extra["bridge2_graph"] = next_manifest["ordered_unit_graph"]
    original = work / "o"
    historical_destinations = {name: [] for name in selected["sources"]}
    for role in historical_roots.values():
        destination = work / role
        for name in HISTORICAL_HELPERS:
            historical_destinations[name].append(destination / name)
    for name, digest in selected["sources"].items():
        copy_input(root / name, original / name, digest, *historical_destinations[name])
    for name, digest in selected["stage0"].items():
        copy_input(root / name, work / "historical/c0" / name, digest)
    # The historical source archive is never copied over the current sources.
    if (original / "compiler/stage0").exists() or not current_unchanged(root, selected):
        fail("current source changed or historical stage0 entered current O")
    for name, value in (("good", "1"), ("bad", "2")):
        (original / ("bootstrap-" + name + ".ouro")).write_text(PROBE.replace("INDEX", value), encoding="utf-8", newline="\n")
    directories = [work / "historical", original]
    compaction = None
    if selected.get("source_form") == compact_source.KIND:
        compact = work / "compact"
        rows = {}
        for name, digest in selected["sources"].items():
            if not name.endswith(".ouro"):
                copy_input(original / name, compact / name, digest)
                continue
            source = (original / name).read_bytes()
            if bootstrap_inputs.digest(source) != digest:
                fail("original source changed before compaction: " + name)
            try:
                data = compact_source.compact_source(source)
            except ValueError as error:
                fail(name + ": " + str(error))
            destination = compact / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb") as stream:
                stream.write(data)
            rows[name] = {"original_sha256": digest, "compact_sha256": bootstrap_inputs.digest(data),
                          "original_bytes": len(source), "compact_bytes": len(data)}
        directories.append(compact)
        compaction = {"kind": compact_source.KIND, "files": rows,
                      "original_bytes": sum(row["original_bytes"] for row in rows.values()),
                      "compact_bytes": sum(row["compact_bytes"] for row in rows.values())}
    files = {path.relative_to(work).as_posix(): sha256_file(path)
             for directory in directories for path in sorted(directory.rglob("*")) if path.is_file()}
    snapshot = {"kind": KIND + ".inputs", "key": hash_json(selected), "selected": selected,
        "inputs": files, "config": config, "requested_workers": requested, "memory_budget_mib": budget,
        "bridge_graph": manifest["ordered_unit_graph"],
        "roots": {**historical_roots, "p1": "o", "p2": "compact" if compaction else "o"},
        **extra,
        "compaction": compaction,
        "current_o_projection": "None; every current source is copied byte for byte."}
    if config["cache_enabled"]:
        snapshot["historical_host"] = bootstrap_historical.host_identity()
    write_json_atomic(work / "inputs.json", snapshot)
    return snapshot


def source_checks(producer: Path, root: Path, roots: list[str], graph: dict, *, label: str = "check") -> list:
    tasks = []
    for index, source in enumerate(roots):
        units = [part for unit in graph[source] for part in ("--unit", unit)]
        name = "accept-" + Path(source).stem if label == "accept" else f"{label}-{index:02}"
        tasks.append((name, [str(producer), "check", source, FUEL, *units], root, source))
    return tasks


def strict_roots(tasks: list, jobs: int, memory_mib: int, execute, record, *,
                 emit_abi: bool = False, pipeline_root: Path | None = None,
                 elapsed=time.perf_counter) -> tuple[dict | None, dict | None]:
    if emit_abi and (not tasks or tasks[-1][0] != ABI_CHECK_LABEL or tasks[-1][3] != ABI_ROOT
                     or tasks[-1][1][1:3] != ["check", ABI_ROOT]):
        fail("checked ABI C requires the final compiler ABI source check")
    abi_index = len(tasks) - 1 if emit_abi else None
    retain_pipeline = emit_abi and (jobs > 1 or memory_mib >= 2 * MEMORY_MIB)
    pipeline_index = next((index for index, (_, _, root, source) in enumerate(tasks)
                           if root == pipeline_root and source == PIPELINE_ROOT), None) if retain_pipeline else None
    serial_pipeline = pipeline_index is not None and jobs == 1
    pipeline_wait = {}
    group_job = None
    if os.name == "nt" and (jobs > 1 or serial_pipeline):
        from ourosmith.windows_job import Job
        group_job = Job(memory_mib)
    readers, writers, grants = {}, {}, set()
    markers = {}
    checked = {}

    def close_writer(index, *, grant=False):
        fd = writers.pop(index, None)
        if fd is not None:
            if index == pipeline_index and pipeline_wait:
                pipeline_wait["worker_wait_finished_s"] = elapsed()
            try:
                if grant and os.write(fd, b"1") == 1:
                    grants.add(index)
            except BrokenPipeError:
                pass
            finally:
                os.close(fd)

    def check_memory():
        if group_job and group_job.memory()[0]:
            fail("parallel source checks exceeded their shared memory limit")

    try:
        scheduled = list(enumerate(tasks))
        if jobs > 1:
            @cache
            def unit_size(root: Path, path: str) -> int:
                return (root / path).stat().st_size

            scheduled.sort(key=lambda task:
                sum(unit_size(task[1][2], path) for path in task[1][1][5::2]), reverse=True)
        if pipeline_index is not None and jobs == 2:
            # Two waiting emitters would leave no slot to finish the other checks.
            scheduled.sort(key=lambda task: 0 if task[0] == abi_index else 2 if task[0] == pipeline_index else 1)
        for index in (pipeline_index, abi_index):
            if index is not None:
                readers[index], writers[index] = os.pipe()
                if pipeline_index is not None:
                    markers[index] = concurrent.futures.Future()

        def invoke(label, command, root, *, index, options):
            marker = markers.get(index)
            if marker is not None:
                options["on_stderr_line"] = marker.set_result
            try:
                return execute(label, command, root, allocation=SINGLE_COMMAND,
                               shared_job=group_job.name if group_job else None, **options)
            finally:
                if marker is not None and not marker.done():
                    marker.set_result(b"")

        # A thread observing the pipeline at its permission pipe holds memory and releases its CPU slot.
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs + int(serial_pipeline)) as pool:
            futures = {}

            def plain_accepts(result):
                return result.ok and result.stdout == "CHECK_OK\n" and not result.stderr

            def source_accepted(index):
                if index in markers:
                    accepted = markers[index].result() == b"CHECK_OK\n"
                    if accepted and serial_pipeline and index == pipeline_index and not pipeline_wait:
                        pipeline_wait["worker_wait_started_s"] = elapsed()
                    return accepted
                return plain_accepts(futures[index].result()[0])

            def record_check(index, outcome):
                result, row = outcome
                row["shared_memory_mib"] = memory_mib if group_job else None
                if index in readers and result.status == "ok" and result.returncode == 0:
                    # The writer is closed. An unread byte means the producer bypassed the barrier.
                    if index not in grants or os.read(readers[index], 1):
                        kind = "ABI" if index == abi_index else "pipeline"
                        fail(f"checked {kind} C completed without source-check permission")
                    check_memory()
                if index == pipeline_index:
                    row["pipeline_emission"] = True
                    row.update(pipeline_wait)
                record(result, row)
                accepted = row["source_accepted"] if index in readers else plain_accepts(result)
                if not accepted:
                    fail("strict check did not return clean CHECK_OK for " + tasks[index][3])
                if index in readers:
                    checked[index] = row

            try:
                for index, (label, argv, root, _source) in scheduled:
                    options = {}
                    command = argv
                    if index in readers:
                        command = [*argv, "--emit-c-after-checks"]
                        options["stdin_fd"] = readers[index]
                        if index == pipeline_index:
                            command.extend(("--module", PIPELINE_MODULE))
                            options["pipeline_emission"] = True
                    futures[index] = pool.submit(invoke, label, command, root, index=index, options=options)
                    if serial_pipeline and not source_accepted(index):
                        break
                if pipeline_index is None:
                    for index in range(len(tasks)):
                        if index == abi_index:
                            check_memory()
                            close_writer(index, grant=not futures[index].done())
                        record_check(index, futures[index].result())
                else:
                    # Keep source order even when one accepted check stays alive to emit its C.
                    for index in range(len(tasks)):
                        if not source_accepted(index):
                            for waiting in reversed(tuple(writers)):
                                close_writer(waiting)
                                if serial_pipeline and waiting in futures:
                                    concurrent.futures.wait([futures[waiting]])
                            for finished in range(index + 1):
                                record_check(finished, futures[finished].result())
                            fail("strict check did not return clean CHECK_OK for " + tasks[index][3])
                    check_memory()
                    for index in ((abi_index, pipeline_index) if serial_pipeline else readers):
                        close_writer(index, grant=not futures[index].done())
                        if serial_pipeline:
                            futures[index].result()
                    for index in range(len(tasks)):
                        record_check(index, futures[index].result())
                check_memory()
            except BaseException:
                for index in tuple(writers):
                    close_writer(index)
                for future in futures.values():
                    future.cancel()
                if group_job:
                    group_job.terminate()
                raise
    finally:
        for index in tuple(writers):
            close_writer(index)
        for fd in readers.values():
            os.close(fd)
        if group_job:
            group_job.close()
    return checked.get(abi_index), checked.get(pipeline_index)


def compare_generated(first: Path, second: Path) -> dict:
    result = {name: {"p1_sha256": sha256_file(first / name), "p2_sha256": sha256_file(second / name)}
              for name in ("driver_u.c", "backend_u.c")}
    if any(row["p1_sha256"] != row["p2_sha256"] for row in result.values()):
        fail("complete generated frontend/backend C differs between current P1 and P2")
    return result


def bootstrap_workers(config: dict, build) -> int:
    jobs = config["jobs"]
    if jobs != "auto" and (type(jobs) is not int or jobs < 1):
        fail("bootstrap jobs must be auto or a positive integer")
    return build.jobs_value(build.ResolvedConfig(config, {}))


def allocated_memory() -> int | None:
    value = os.environ.get(MEMORY_ENV)
    if value is not None and positive_integer(value, MEMORY_ENV) < MEMORY_MIB:
        fail(f"{MEMORY_ENV} must allow at least {MEMORY_MIB} MiB")
    memory = available_memory_mib(minimum_mib=MEMORY_MIB, only_if_limited=True)
    if memory is not None and memory < MEMORY_MIB:
        fail(f"bootstrap requires {MEMORY_MIB} MiB, effective memory budget is {memory} MiB")
    return memory


def bootstrap_resources(requested: int, *, worker_memory_mib: int = WORKER_MEMORY_MIB,
                        memory_budget_mib: int | None = None) -> tuple[int, int, str | None]:
    if type(requested) is not int or requested < 1:
        fail("frozen worker request must be a positive integer")
    if type(worker_memory_mib) is not int or not 1 <= worker_memory_mib <= MEMORY_MIB:
        fail("worker memory estimate must be within the command memory limit")
    if memory_budget_mib is None:
        workers, note = memory_aware_jobs(requested, per_worker_mb=worker_memory_mib,
            reserve_mb=MEMORY_RESERVE_MIB + MEMORY_MIB - worker_memory_mib)
    else:
        if type(memory_budget_mib) is not int or memory_budget_mib < MEMORY_MIB:
            fail(f"worker memory budget must allow at least {MEMORY_MIB} MiB")
        workers = min(requested, 1 + (memory_budget_mib - MEMORY_MIB) // worker_memory_mib)
        note = (f"allocated memory caps jobs {requested}->{workers} (budget={memory_budget_mib}MiB)"
                if workers < requested else None)
    memory = MEMORY_MIB + (workers - 1) * worker_memory_mib
    return workers, memory, note


def bootstrap_worker_plan(config: dict, build) -> tuple[int, int, int | None, str | None]:
    requested = bootstrap_workers(config, build)
    budget = allocated_memory()
    workers, _memory, note = bootstrap_resources(requested, memory_budget_mib=budget)
    return requested, workers, budget, note


def available_stage_memory(budget: int | None) -> int | None:
    available = repo_support.available_memory_mb()
    if available is not None:
        available -= MEMORY_RESERVE_MIB
    limit = available_memory_mib(only_if_limited=True)
    return min((value for value in (budget, available, limit) if value is not None), default=None)


def stage_lanes(requested: int, budget: int | None) -> tuple[Allocation, Allocation] | None:
    if requested <= 1:
        return None
    budget = available_stage_memory(budget)
    if budget is None:
        budget = 2 * MEMORY_MIB + (requested - 2) * WORKER_MEMORY_MIB
    if budget < 2 * MEMORY_MIB:
        return None
    abi_workers = requested // 2
    produce_workers = requested - abi_workers
    spare = budget - 2 * MEMORY_MIB
    abi_memory = MEMORY_MIB + min(spare // 2, (abi_workers - 1) * COMPILE_WORKER_MEMORY_MIB)
    produce_memory = budget - abi_memory
    return Allocation(abi_workers, abi_memory), Allocation(produce_workers, produce_memory)


def command_concurrency(phases: list[dict]) -> dict[str, int]:
    events = []
    for phase in phases:
        for row in phase["commands"] + phase.get("discarded_commands", []):
            if "started_s" in row and row["finished_s"] > row["started_s"]:
                events.extend(((row["started_s"], 1, row["workers"]),
                               (row["finished_s"], -1, -row["workers"])))
                if "worker_wait_finished_s" in row:
                    pause = max(row["worker_wait_started_s"], row["started_s"])
                    resume = min(row["worker_wait_finished_s"], row["finished_s"])
                    if pause < resume:
                        events.extend(((pause, 0, -1), (resume, 0, 1)))
                release = phase.get("frontend_slot_released_s")
                if row.get("wait_for_abi_slot") and release is not None and release < row["finished_s"]:
                    events.extend(((max(release, row["started_s"]), 0, 1), (row["finished_s"], 0, -1)))
    peak_commands = peak_workers = active_commands = active_workers = 0
    for _when, commands, workers in sorted(events):
        active_commands += commands
        active_workers += workers
        peak_commands = max(peak_commands, active_commands)
        peak_workers = max(peak_workers, active_workers)
    return {"peak_commands": peak_commands, "peak_allocated_workers": peak_workers}


def chain(work: Path, snapshot: dict, build, *, historical_cache: Path | None = None, historical_sha256: str | None = None,
          timing: dict | None = None) -> dict:
    workers = bootstrap_workers(snapshot["config"], build)
    requested = snapshot.get("requested_workers", workers)
    budget = snapshot["memory_budget_mib"] if "memory_budget_mib" in snapshot else allocated_memory()
    started = time.perf_counter()
    parallel_memory_mib = (MEMORY_MIB + (workers - 1) * WORKER_MEMORY_MIB) if os.name == "nt" else MEMORY_MIB
    report = {"kind": KIND, "key": snapshot["key"], "inputs_sha256": sha256_file(work / "inputs.json"),
        "workers": workers, "requested_workers": requested,
        "memory_mib": MEMORY_MIB, "parallel_memory_mib": parallel_memory_mib, "memory_budget_mib": budget,
        "timeout_s": TIMEOUT_S, "phases": [], "pass": False}
    selected, producers = snapshot["selected"], {}
    phase, out = "prepare", work

    def save():
        report["elapsed_s"] = time.perf_counter() - started
        report.update(command_concurrency(report["phases"]))
        write_json_atomic(work / "report.json", report)

    def store_output(row, result):
        for stream in ("stdout", "stderr"):
            path = out / (row["label"] + "." + stream)
            content = getattr(result, stream)
            if isinstance(content, bytes):
                if stream == "stdout" and not row["checked_c"]:
                    row["discarded_stdout_bytes"] = len(content)
                    content = b""
                path.write_bytes(content)
                digest = repo_support.sha256_bytes(content)
            else:
                path.write_text(content, encoding="utf-8", newline="\n")
                digest = sha256_file(path)
            row[stream], row[stream + "_sha256"] = path.relative_to(work).as_posix(), digest

    def finish(result, row, *, negative=False):
        failure_label = row["label"]
        failure_context = ""
        deferred_failure = False
        if isinstance(result, RunBytesResult):
            # The compiler writes the acceptance marker before any backend diagnostics.
            marker, newline, diagnostics = result.stderr.partition(b"\n")
            row["source_accepted"] = (marker == b"CHECK_OK" and bool(newline)
                                      and b"CHECK_OK" not in diagnostics.splitlines())
            row["checked_c"] = (row["source_accepted"] and result.status == "ok" and result.returncode == 0
                                and result.stdout.startswith(b'#include "ouro_rt.h"'))
            store_output(row, result)
            deferred_failure = row.get("pipeline_emission") and row["source_accepted"]
            if row["source_accepted"] and not row["checked_c"] and not deferred_failure:
                failure_label = "abi-build"
                failure_context = (f" in {row['label']} --emit-c-after-checks after CHECK_OK"
                                   f" ({row['discarded_stdout_bytes']} stdout bytes discarded)")
            stderr = repo_support.decode_source_text(result.stderr, errors="replace")
            result = RunResult(result.status, result.returncode, "", stderr, result.elapsed_s,
                               result.peak_rss_mb, result.argv)
        report["phases"][-1]["commands"].append(row)
        save()
        if deferred_failure:
            return result
        if not result.ok and not (negative and result.status == "ok" and result.returncode == 1):
            for stream in (result.stdout, result.stderr):
                if stream:
                    print(stream, end="" if stream.endswith("\n") else "\n", file=sys.stderr, flush=True)
            fail(f"{phase}/{failure_label}: {result.classify()} exit={result.returncode}{failure_context}; see {out}")
        if row.get("source_accepted") and not row["checked_c"]:
            fail(f"{phase}/abi-build: checked C emission produced invalid output{failure_context}; see {out}")
        return result

    def say(message):
        if snapshot["config"]["verbosity"] != "quiet":
            # One write per line keeps concurrent lane progress readable.
            print(message + "\n", end="", flush=True)

    def resources(workers, worker_memory_mib, memory_budget):
        count, memory, note = bootstrap_resources(workers, worker_memory_mib=worker_memory_mib,
                                                   memory_budget_mib=memory_budget)
        if note:
            say("BOOTSTRAP: " + note)
        return Allocation(count, memory)

    def execute(label, argv, root, *, allocation=SINGLE_COMMAND, shared_job=None, deadline_s=None, stdin_fd=None,
                frontend_slot_fd=None, pipeline_emission=False, on_stderr_line=None):
        if changed_inputs(work, snapshot):
            fail("frozen bootstrap inputs changed before " + label)
        if sha256_file(Path(selected["cc_executable"])) != selected["cc_sha256"]:
            fail("selected C compiler changed before " + label)
        if c_toolchain_environment() != selected["environment"]:
            fail("selected C toolchain environment changed before " + label)
        env = clean_env()
        for name in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
            if name in os.environ:
                env[name] = os.environ[name]
        for name in C_TOOLCHAIN_ENV_KEYS:
            env.pop(name, None)
        env.update(selected["environment"])
        command_workers = allocation.jobs
        memory_mib = allocation.memory_mib if os.name == "nt" else MEMORY_MIB
        values = {**snapshot["config"], "cc": selected["cc_executable"], "jobs": command_workers, "cache_enabled": False, "ccache": "disabled",
                  "build_dir": str(out / "b"), "c_build_dir": str(out / "c"), "cache_dir": str(out / "k")}
        for key, name in build.ENV_MAP.items():
            value = values[key]
            env[name] = ("1" if value else "0") if isinstance(value, bool) else str(value)
        env.update(allocation.environment(env), PYTHONDONTWRITEBYTECODE="1", OURO1_CHECK_FUEL=FUEL)
        if pipeline_emission:
            env["OURO_EMIT_SCOPED_ARITHMETIC"] = "1"
        elif stdin_fd is not None:
            from native_tool_build import emission_environment

            env.update(emission_environment(env))
        options = {"shared_job": shared_job} if shared_job is not None else {}
        if frontend_slot_fd is not None:
            env[FRONTEND_ABI_SLOT_ENV] = "1"
            options["stdin_fd"] = frontend_slot_fd
        command_started = time.perf_counter() - started
        timeout_s = TIMEOUT_S if deadline_s is None else deadline_s - command_started
        if timeout_s <= 0:
            fail(f"{phase}/{label}: timeout before launch; see {out}")
        if stdin_fd is not None:
            if on_stderr_line is not None:
                options["on_stderr_line"] = on_stderr_line
            captured = run_limited_bytes(argv, cwd=root, env=env, timeout_s=timeout_s, memory_mb=memory_mib,
                                         stdin_fd=stdin_fd, **options)
        else:
            captured = run_limited(argv, cwd=root, env=env, timeout_s=timeout_s, memory_mb=memory_mib, **options)
        row = {"label": label, "cwd": str(root), "workers": command_workers, "started_s": command_started,
               "finished_s": time.perf_counter() - started,
               "memory_mib": memory_mib, **dataclasses.asdict(captured)}
        if frontend_slot_fd is not None:
            row.update(workers=command_workers - 1, wait_for_abi_slot=True)
        if deadline_s is not None:
            row["timeout_s"] = timeout_s
        if stdin_fd is None:
            store_output(row, captured)
        return captured, row

    def run(label, argv, root, *, negative=False, shared_job=None):
        say(f"BOOTSTRAP: {phase}/{label}")
        return finish(*execute(label, argv, root, shared_job=shared_job), negative=negative)

    def worker(action, root, producer=None, *, allocation=None, shared_job=None, checked_c_sha256=None, deadline_s=None,
               frontend_slot_fd=None):
        jobs, memory = (requested, budget) if allocation is None else (allocation.jobs, allocation.memory_mib)
        limits = resources(jobs, WORKER_MEMORY_MIB if action == "frontend" else COMPILE_WORKER_MEMORY_MIB,
                           memory)
        argv = [sys.executable, "-B", str(root / "scripts/bootstrap_compiler.py"), "worker",
                "--snapshot", str(work / "inputs.json"), "--phase", phase, "--action", action,
                "--jobs", str(limits.jobs)]
        if producer is not None:
            argv.extend(["--producer", str(producer)])
        if checked_c_sha256 is not None:
            argv.extend(["--checked-c-sha256", checked_c_sha256,
                         "--producer-sha256", report["phases"][-1]["producer_sha256"]])
        say(f"BOOTSTRAP: {phase}/{action}")
        return execute(action, argv, root, allocation=limits, shared_job=shared_job, deadline_s=deadline_s,
                       frontend_slot_fd=frontend_slot_fd)

    def build_stage(root, producer, graph, checks):
        phase_row = report["phases"][-1]
        checked_c = checked_pipeline = None
        if checks:
            # POSIX has no shared job to enforce the sum of concurrent checks.
            estimate = COMPILE_WORKER_MEMORY_MIB if os.name == "nt" else MEMORY_MIB
            limits = resources(min(requested, len(checks)), estimate, budget)
            check_memory = limits.memory_mib
            if phase == "p2" and limits.jobs == 1 and PIPELINE_ROOT in selected["roots"]:
                available = available_stage_memory(budget)
                if available is not None and available >= 2 * MEMORY_MIB:
                    check_memory = 2 * MEMORY_MIB
                    phase_row["source_check_memory_mib"] = check_memory
                    report["parallel_memory_mib"] = max(report["parallel_memory_mib"], check_memory)
            say(f"BOOTSTRAP: {phase}/checks count={len(checks)} jobs={limits.jobs}")
            checked_c, checked_pipeline = strict_roots(checks, limits.jobs, check_memory, execute, finish,
                                                        emit_abi=phase == "p2", pipeline_root=root,
                                                        elapsed=lambda: time.perf_counter() - started)
            if checked_pipeline is not None:
                units = [part for name in graph[PIPELINE_ROOT] for part in ("--unit", name)]
                argv = [str(producer), "check", PIPELINE_ROOT, FUEL, *units,
                        "--emit-c-after-checks", "--module", PIPELINE_MODULE]
                if checked_pipeline["argv"] != argv:
                    fail("checked pipeline C command differs from the frozen source check")
            phase_row["all_current_roots_strictly_checked_before_use"] = True
            if root != work / "o":
                phase_row["all_compact_roots_strictly_checked_before_use"] = True

        allocations = stage_lanes(requested, budget) if phase == "p2" else None
        phase_row["overlap"] = allocations is not None
        parallel_memory = sum(lease.memory_mib for lease in allocations) if allocations else 0
        if allocations is not None:
            phase_row["concurrent_builds_memory_mib"] = parallel_memory
        stop, abi_done = threading.Event(), threading.Event()
        slot_read = slot_write = None
        group = None
        if allocations is not None and os.name == "nt":
            from ourosmith.windows_job import Job
            group = Job(parallel_memory)
        shared = group.name if group else None

        def produce_allocation():
            if allocations is None:
                return None
            if abi_done.is_set():
                return Allocation(requested, parallel_memory)
            return allocations[1]

        def produce():
            if stop.is_set():
                return [], False
            if checked_pipeline is not None and not checked_pipeline["checked_c"]:
                fail(f"{phase}/frontend: checked C emission for {PIPELINE_ROOT} "
                     f"status={checked_pipeline['status']} exit={checked_pipeline['returncode']}; "
                     f"see {work / checked_pipeline['stderr']}")
            frontend_allocation = (Allocation(allocations[1].jobs + 1, allocations[1].memory_mib)
                                   if slot_read is not None else produce_allocation())
            steps = [worker("frontend", root, producer, allocation=frontend_allocation, shared_job=shared,
                            checked_c_sha256=checked_pipeline["stdout_sha256"] if checked_pipeline else None,
                            frontend_slot_fd=slot_read)]
            if not steps[-1][0].ok or stop.is_set():
                return steps, False
            units = graph[BACKEND_ROOT]
            args = [part for unit in units for part in ("--unit", unit)]
            say(f"BOOTSTRAP: {phase}/backend")
            steps.append(execute("backend", [str(producer), "--module", "_be", BACKEND_ROOT, FUEL, *args],
                                 root, shared_job=shared))
            result = steps[-1][0]
            exported = result.stdout.startswith('#include "ouro_rt.h"') and "ouro_export_count_be" in result.stdout
            if not result.ok or not exported or stop.is_set():
                return steps, exported
            text = result.stdout
            if phase in {"p1", "p2"}:
                text = _checked_backend_exports(text, units, root, snapshot["inputs"],
                                                prefix=snapshot["roots"][phase] + "/")
            (out / "backend_u.c").write_text(text, encoding="utf-8", newline="\n")
            if checked_pipeline is not None and allocations is not None:
                abi_done.wait()
                if stop.is_set():
                    return steps, exported
            steps.append(worker("link", root, allocation=produce_allocation(), shared_job=shared))
            return steps, exported

        pool = production = None
        production_consumed = False
        try:
            if allocations is not None:
                frontend_lane = allocations[1]
                # The Windows job memory limit is fixed when the frontend starts.
                if frontend_lane.memory_mib >= MEMORY_MIB + frontend_lane.jobs * WORKER_MEMORY_MIB:
                    slot_read, slot_write = os.pipe()
                pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
                production = pool.submit(produce)
            if phase == "p2":
                finish(*worker("abi-build", root, producer,
                               allocation=allocations[0] if allocations else None, shared_job=shared,
                               checked_c_sha256=checked_c["stdout_sha256"], deadline_s=checked_c["started_s"] + TIMEOUT_S))
                law = out / ("abi.exe" if os.name == "nt" else "abi")
                result = run("abi-laws", [str(law)], root, shared_job=shared)
                if result.stderr or result.stdout != ABI_STDOUT:
                    fail("current P1 compiler ABI laws did not return the exact expected protocol")
                if slot_write is not None:
                    release = time.perf_counter() - started
                    os.write(slot_write, b"1")
                    phase_row["frontend_slot_released_s"] = release
                abi_done.set()
            production_consumed = True
            steps, exported = production.result() if production else produce()
            for index, step in enumerate(steps):
                finish(*step)
                if index == 1 and not exported:
                    fail("backend emission lacks its declared export table")
            if group and group.memory()[0]:
                fail("concurrent stage builds exceeded their shared memory limit")
        except BaseException:
            stop.set()
            abi_done.set()
            if group:
                group.terminate()
            raise
        finally:
            if slot_write is not None:
                os.close(slot_write)
            try:
                if pool is not None:
                    pool.shutdown(wait=True, cancel_futures=True)
                if (production is not None and not production_consumed and not production.cancelled()
                        and production.exception() is None):
                    phase_row["discarded_commands"] = [row for _result, row in production.result()[0]]
            finally:
                if slot_read is not None:
                    os.close(slot_read)
                if group:
                    group.close()

    try:
        configure_native_stack()
        packet = None
        historical = None
        prefix = timing["historical"] if timing is not None else None
        if prefix is not None and (historical_cache is None or not snapshot["config"]["cache_enabled"]):
            prefix.update(cache="miss", source="bootstrap",
                          reason="cache_unavailable" if snapshot["config"]["cache_enabled"] else "cache_disabled")
        if historical_cache is not None and snapshot["config"]["cache_enabled"]:
            with measure_build_time(prefix, "verification_s"):
                host = bootstrap_historical.host_identity()
                if snapshot.get("historical_host", host) != host:
                    fail("historical C toolchain changed after freezing")
                packet = historical_cache / (historical_key(selected, workers, host=host) + ".zip")
                if prefix is not None:
                    prefix["input_key"] = packet.stem
                historical = bootstrap_historical.restore(packet, work, snapshot, historical_key, expected_sha256=historical_sha256,
                                                           timing=prefix)
            if historical:
                report["historical_cache"] = historical
        historical_phases = bootstrap_historical.historical_phases(snapshot)
        for phase in (*historical_phases, "p1", "p2"):
            out = work / "out" / phase
            root = work / snapshot["roots"][phase]
            row = {"phase": phase, "source_root": snapshot["roots"][phase], "commands": [], "pass": False}
            report["phases"].append(row)
            if historical and phase in historical_phases:
                original = historical["phases"][len(report["phases"]) - 1]
                row.update(binary=original["binary"], binary_sha256=original["binary_sha256"], cache="hit", **{"pass": True})
                producers[phase] = work / original["binary"]
                if phase != "c0":
                    previous = report["phases"][-2]["phase"]
                    row.update(producer=str(producers[previous]), producer_sha256=original["producer_sha256"],
                               frontend_sha256=original["frontend_sha256"], backend_sha256=original["backend_sha256"])
                    if phase == "bridge2":
                        row["all_current_roots_strictly_checked_before_use"] = True
                save()
                continue
            out.mkdir(parents=True, exist_ok=False)
            if phase == "c0":
                finish(*worker("c0", root))
                binary = out / "c/ouro1"
            else:
                producer = producers[report["phases"][-2]["phase"]]
                producer_hash = sha256_file(producer)
                if producer_hash != report["phases"][-2]["binary_sha256"]:
                    fail("producer changed before " + phase)
                row.update(producer=str(producer), producer_sha256=producer_hash)
                graph = stage_graph(snapshot, phase)
                checks = []
                if phase == "bridge2":
                    checks = source_checks(producer, root, selected["roots"], graph)
                if phase in {"p1", "p2"}:
                    checks = source_checks(producer, work / "o", selected["roots"], graph)
                    if root != work / "o":
                        checks.extend(source_checks(producer, root, selected["roots"], graph, label="check-compact"))
                    if phase == "p2":
                        if root != work / "o":
                            checks.extend(source_checks(producer, work / "o", ACCEPTANCE_ROOTS, graph, label="accept-original"))
                        checks.extend(source_checks(producer, root, ACCEPTANCE_ROOTS, graph, label="accept"))
                build_stage(root, producer, graph, checks)
                binary = out / "ouro1"
                if sha256_file(producer) != producer_hash:
                    fail("producer changed during " + phase)
                row.update(frontend_sha256=sha256_file(out / "driver_u.c"), backend_sha256=sha256_file(out / "backend_u.c"))
            if not binary.is_file() or binary.stat().st_size <= 4096:
                fail("missing complete compiler output for " + phase)
            producers[phase] = binary
            row.update(binary=binary.relative_to(work).as_posix(), binary_sha256=sha256_file(binary), **{"pass": True})
            save()
        comparison = compare_generated(work / "out/p1", work / "out/p2")
        for stage_row in report["phases"][-2:]:
            stage = stage_row["phase"]
            for name, field in (("driver_u.c", "frontend_sha256"), ("backend_u.c", "backend_sha256")):
                if comparison[name][f"{stage}_sha256"] != stage_row[field]:
                    fail(f"complete generated C changed after {stage}: {name}")
        report["complete_generated_c_comparison"] = comparison
        producer = producers["p2"]
        p2_sha256 = report["phases"][-1]["binary_sha256"]
        if sha256_file(producer) != p2_sha256:
            fail("current P2 compiler changed before behavior probes")
        root = work / "o"
        for variant in ("good", "bad"):
            source = "bootstrap-" + variant + ".ouro"
            units = [*selected["unit_graph"]["std/data.ouro"], source]
            argv = [str(producer), "check", source, FUEL, *[part for unit in units for part in ("--unit", unit)]]
            result = run("behavior-" + variant, argv, root, negative=variant == "bad")
            if variant == "good" and (result.stdout != "CHECK_OK\n" or result.stderr):
                fail("current P2 positive behavior was not accepted")
            if variant == "bad":
                definition = PROBE.replace("INDEX", "2").splitlines()[6]
                expected = ("bootstrap-bad.ouro: type mismatch in exact_index\n\n"
                            " --> bootstrap-bad.ouro:7:1\n"
                            f"7 | {definition}\n  | {'^' * len(definition)} declaration\n"
                            "CHECK_FAIL: front end rejected the input\n"
                            "ouro1: CErr tag=0 n=1\nouro1: CErr code=41 det=82\n")
                if result.returncode != 1 or result.stdout or result.stderr != expected:
                    fail("current P2 negative behavior did not preserve the exact rejection")
            if sha256_file(producer) != p2_sha256:
                fail(f"current P2 compiler changed after behavior-{variant}")
        report.update(binary=producer.relative_to(work).as_posix(), binary_sha256=p2_sha256, **{"pass": True})
    except (OSError, RuntimeError, ValueError) as error:
        report["failure"] = str(error)
        raise
    finally:
        report["changed_inputs"] = changed_inputs(work, snapshot)
        report["pass"] = bool(report["pass"] and not report["changed_inputs"])
        save()
        if timing is not None:
            # Restored producers have command clocks from a different invocation.
            for name in ("historical", "current"):
                rows = [command for row in report["phases"] if (row["phase"] in {"p1", "p2"}) == (name == "current")
                        for command in (*row["commands"], *row.get("discarded_commands", []))]
                if rows:
                    timing[name]["stage_span_s"] = max(row["finished_s"] for row in rows) - min(row["started_s"] for row in rows)
    if not report["pass"]:
        fail("frozen inputs changed during bootstrap")
    if packet is not None and historical is None:
        try:
            if (historical_key(selected, workers) != packet.stem
                    or sha256_file(Path(selected["cc_executable"])) != selected["cc_sha256"]
                    or c_toolchain_environment() != selected["environment"]):
                fail("historical C toolchain changed before publication")
            digest = bootstrap_historical.publish(packet, work, report, timing=prefix)
            report["historical_cache"] = {"key": packet.stem, "sha256": digest}
            save()
        except OSError as error:
            report["historical_cache"] = {"error": str(error)}
            save()
        except (RuntimeError, ValueError) as error:
            report.update(failure=str(error), **{"pass": False})
            save()
            raise
    return report


def _installed_compiler_digest(binary: Path, data: dict | None, selected: dict, *,
                               source_root: Path | None = None) -> str | None:
    if data is None or data.get("kind") != KIND or data.get("key") != hash_json(selected) or data.get("selected") != selected:
        return None
    try:
        work = Path(data["work"])
        report_bytes = (work / "report.json").read_bytes()
        report = json.loads(report_bytes.decode("utf-8"))
        comparison = report.get("complete_generated_c_comparison") if isinstance(report, dict) else None
        if not (binary.is_file() and binary.stat().st_size > 4096 and sha256_file(binary) == data["binary_sha256"]
                and isinstance(report, dict) and report.get("kind") == KIND
                and report.get("pass") is True and report.get("key") == data["key"]
                and report.get("binary_sha256") == data["binary_sha256"]
                and repo_support.sha256_bytes(report_bytes) == data["report_sha256"]
                and sha256_file(work / "inputs.json") == report["inputs_sha256"]
                and isinstance(comparison, dict) and comparison.keys() == {"driver_u.c", "backend_u.c"}):
            return None
        backend: bytes
        for name, row in comparison.items():
            if sha256_file(work / "out/p1" / name) != row["p1_sha256"] or row["p1_sha256"] != row["p2_sha256"]:
                return None
            artifact = work / "out/p2" / name
            if name == "backend_u.c":
                backend = artifact.read_bytes()
                actual_digest = repo_support.sha256_bytes(backend)
            else:
                actual_digest = sha256_file(artifact)
            if actual_digest != row["p2_sha256"]:
                return None
        original = work / "o"
        # Transported evidence uses the checkout's hash-pinned source files for owner checks.
        root = original if original.is_dir() else (ROOT if source_root is None else source_root)
        _checked_backend_exports(repo_support.decode_source_text(backend), selected["unit_graph"][BACKEND_ROOT],
                                 root, selected["sources"], installed=True)
        return data["binary_sha256"]
    except (OSError, KeyError, RuntimeError, TypeError, ValueError):
        return None


def installed_current(binary: Path, receipt: Path, selected: dict, *, source_root: Path | None = None) -> bool:
    return _installed_compiler_digest(binary, read_json_object_or_none(receipt), selected,
                                      source_root=source_root) is not None


def local_bootstrap_cache(root: Path) -> Path | None:
    if os.environ.get(LOCAL_CACHE_ENV) != "1" or os.environ.get("GITHUB_ACTIONS") == "true":
        return None
    lane = root.parent
    build_dir = lane.parent
    if (build_dir.name != "_build"
            or not (lane.name == "ci-host" or (lane.name.startswith("ci-") and root.name == "source"))):
        fail("shared local bootstrap cache requires an isolated CI checkout")
    cache = build_dir / "ci-bootstrap"
    if cache.resolve() != cache:
        fail("shared local bootstrap cache must use its regular checkout path")
    return cache


def verify_current_inputs(root: Path, selected: dict) -> None:
    if not current_unchanged(root, selected) or sha256_file(Path(selected["cc_executable"])) != selected["cc_sha256"]:
        fail("current source changed before publication; preserving the existing compiler")
    if c_toolchain_environment() != selected["environment"]:
        fail("selected C toolchain environment changed before publication; preserving the existing compiler")


def copy_verified_compiler(root: Path, selected: dict, *, source: Path, source_build: Path,
                           output: Path, output_build: Path, optional_source: bool = False) -> dict | None:
    source_receipt = source.with_name("ouro1.bootstrap.json")
    try:
        if source.resolve() != source or source_receipt.resolve() != source_receipt:
            return None
        record = read_json_object_or_none(source_receipt)
        if record is None or not isinstance(record.get("work"), str):
            return None
        work = Path(record["work"])
        if work.parent != source_build / "bootstrap" or any(
                (work / name).resolve() != work / name for name in CURRENT_EVIDENCE):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    if _installed_compiler_digest(source, record, selected, source_root=root) is None:
        return None
    evidence = output_build / "bootstrap"
    if evidence.resolve() != evidence or output.parent.resolve() != output.parent:
        fail("shared bootstrap copy requires regular output directories")
    evidence.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    copied = Path(tempfile.mkdtemp(prefix=record["key"][:12] + "-", dir=evidence))
    published = False
    try:
        result = {**record, "work": str(copied)}
        with tempfile.TemporaryDirectory(prefix=".compiler-", dir=output.parent) as temporary:
            staging = Path(temporary)
            binary = staging / output.name
            receipt = staging / source_receipt.name
            files = [(work / name, copied / name) for name in CURRENT_EVIDENCE]
            files.append((source, binary))
            for original, target in files:
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(original, target)
                except FileNotFoundError:
                    return None
                except PermissionError as error:
                    # A Windows sharing error can omit the source path.
                    if not optional_source or error.filename == str(target):
                        raise
                    return None
            write_json_atomic(receipt, result)
            # The default checkout can replace its compiler or evidence during the copy.
            if not installed_current(binary, receipt, selected, source_root=root):
                return None
            verify_current_inputs(root, selected)
            # The receipt is the publication point. A partial copy cannot certify another binary.
            os.replace(binary, output)
            os.replace(receipt, output.with_name(source_receipt.name))
            published = True
    finally:
        if not published:
            if copied.resolve() != copied:
                fail(f"bootstrap copy evidence path changed before cleanup: {copied}")

            def retry_unlink(remove, path, error_info):
                error = error_info[1]
                if isinstance(error, FileNotFoundError):
                    return
                if os.name != "nt" or remove is not os.unlink or not isinstance(error, PermissionError):
                    raise error
                # copy2 preserves the read-only attribute on Windows.
                os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
                remove(path)

            shutil.rmtree(copied, onerror=retry_unlink)
    return result


def build_current_compiler(cfg, build, root: Path, selected: dict, *, historical_cache: Path | None,
                           historical_sha256: str | None, timing: dict | None = None) -> dict:
    output = cfg.path("c_build_dir") / "ouro1"
    receipt = output.with_name("ouro1.bootstrap.json")
    directory = cfg.path("build_dir") / "bootstrap"
    directory.mkdir(parents=True, exist_ok=True)
    key = hash_json(selected)
    if timing is not None:
        timing["current"]["input_key"] = key
    work = Path(tempfile.mkdtemp(prefix=key[:12] + "-", dir=directory))
    snapshot = freeze(root, work, selected, cfg)
    options = {"timing": timing} if timing is not None else {}
    report = chain(work, snapshot, build, historical_cache=historical_cache, historical_sha256=historical_sha256, **options)
    verify_current_inputs(root, selected)
    binary = work / report["binary"]
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".compiler-", dir=output.parent) as staging:
        temporary = Path(staging) / output.name
        shutil.copy2(binary, temporary)
        if sha256_file(temporary) != report["binary_sha256"]:
            fail("successor changed before publication")
        report_bytes = (work / "report.json").read_bytes()
        if hash_json(json.loads(report_bytes.decode("utf-8"))) != hash_json(report):
            fail("current bootstrap report changed before publication")
        result = {"kind": KIND, "key": hash_json(selected), "selected": selected, "work": str(work),
            "report_sha256": repo_support.sha256_bytes(report_bytes), "binary_sha256": report["binary_sha256"]}
        os.replace(temporary, output)
        write_json_atomic(receipt, result)
    build.log(cfg, "BOOTSTRAP: current P2 published after strict source checks, behavior checks and complete C equality")
    return result


def ensure_current_compiler(cfg, build, root: Path = ROOT, *, compact_sources: bool = False, timing: dict | None = None) -> dict:
    current = timing["current"] if timing is not None else None
    if current is not None:
        current["reason"] = "input_verification_incomplete"
    with measure_build_time(current, "verification_s"):
        manifest, _contents = bootstrap_inputs.read_bundle(root)
        bootstrap_inputs.verify_stage0(root, manifest)
        selected = current_inputs(root, cfg, build, compact_sources=compact_sources)
        build_dir = cfg.path("build_dir")
        output = cfg.path("c_build_dir") / "ouro1"
        receipt = output.with_name("ouro1.bootstrap.json")
        cache_enabled = cfg.get_bool("cache_enabled")
        record = read_json_object_or_none(receipt) if cache_enabled else None
        installed_digest = _installed_compiler_digest(output, record, selected, source_root=root) if cache_enabled else None

    def hit(source, key, digest):
        if timing is not None:
            current.update(cache="hit", source=source, reason="verified", input_key=key,
                           binary_sha256=digest, stage_span_s=0.0)
            timing["historical"]["reason"] = "current_reused"
        return {"cache": "hit", "binary": str(output), "binary_sha256": digest}

    def rebuild(cache, pin):
        options = {"timing": timing} if timing is not None else {}
        if current is not None:
            current["source"] = "bootstrap"
        with measure_build_time(timing, "build_s"):
            result = build_current_compiler(cfg, build, root, selected, historical_cache=cache, historical_sha256=pin, **options)
        if current is not None:
            current["binary_sha256"] = result["binary_sha256"]
        return result

    if installed_digest is not None:
        build.log(cfg, "BOOTSTRAP: current compiler unchanged; checked successor reused")
        return hit("installed", record["key"], installed_digest)
    if current is not None:
        if not cache_enabled:
            reason = "cache_disabled"
        elif record is None:
            reason = "receipt_missing_or_unreadable"
        elif record.get("kind") != KIND:
            reason = "receipt_kind_mismatch"
        elif record.get("selected") != selected:
            reason = "inputs_changed"
        else:
            reason = "evidence_invalid"
        current.update(cache="miss", reason=reason)
    shared = local_bootstrap_cache(root) if cache_enabled else None
    if shared is not None:
        if build_dir != root / "_build" or output.parent != build_dir / "c":
            fail("shared local bootstrap cache requires the isolated CI build directories")
        # Keep Windows paths short. The installed receipt still carries the full key and inputs.
        entry = shared / "current" / hash_json(selected)[:16]
        historical_cache = shared / "bootstrap-historical"
        if entry.resolve() != entry or historical_cache.resolve() != historical_cache:
            fail("shared bootstrap cache entries must use regular checkout paths")
        cached = entry / "c/ouro1"
        with build.cache_access(entry, exclusive=True):
            with measure_build_time(current, "verification_s"):
                restored = copy_verified_compiler(root, selected, source=cached, source_build=entry,
                                                  output=output, output_build=build_dir)
            if restored is not None:
                build.log(cfg, "BOOTSTRAP: checked successor restored from shared local cache")
                return hit("shared_local", restored["key"], restored["binary_sha256"])
            checkout_build = shared.parent
            with measure_build_time(current, "verification_s"):
                restored = copy_verified_compiler(root, selected, source=checkout_build / "c/ouro1",
                                                  source_build=checkout_build, output=output, output_build=build_dir,
                                                  optional_source=True)
            if restored is None:
                result = rebuild(historical_cache, None)
            else:
                build.log(cfg, "BOOTSTRAP: checked successor restored from the default checkout build")
                result = hit("default_checkout", restored["key"], restored["binary_sha256"])
            try:
                with measure_build_time(current, "verification_s"):
                    if copy_verified_compiler(root, selected, source=output, source_build=build_dir,
                                              output=cached, output_build=entry) is None:
                        fail("new compiler evidence differs before shared cache publication")
            except OSError as error:
                build.log(cfg, f"BOOTSTRAP: shared local cache publication failed: {error}")
            return result
    historical_cache = None
    historical_sha256 = None
    if cache_enabled:
        if os.environ.get("GITHUB_ACTIONS") != "true":
            historical_cache = build_dir / "bootstrap-historical"
        elif os.environ.get("RUNNER_TEMP"):
            runner_temp = Path(os.environ["RUNNER_TEMP"])
            if runner_temp.is_absolute() and not runner_temp.resolve().is_relative_to(root.resolve()):
                historical_cache = runner_temp / "bootstrap-historical"
                historical_sha256 = os.environ.get("OURO_BOOTSTRAP_HISTORY_SHA256", "")
    return rebuild(historical_cache, historical_sha256)


def worker(args) -> None:
    work = args.snapshot.resolve().parent
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    if ROOT != work / snapshot["roots"][args.phase] or changed_inputs(work, snapshot):
        fail("worker source root or frozen input mismatch")
    import ouro_build as build
    import stage_loop
    out = work / "out" / args.phase
    selected_jobs = getattr(args, "jobs", None)
    workers = bootstrap_workers({**snapshot["config"], "jobs": selected_jobs if selected_jobs is not None else snapshot["config"]["jobs"]}, build)
    ceiling = snapshot.get("requested_workers", bootstrap_workers(snapshot["config"], build))
    if type(ceiling) is not int or ceiling < 1:
        fail("frozen worker request must be a positive integer")
    if workers > ceiling:
        fail("worker count exceeds the frozen request")
    if sys.platform == "linux" and workers > 1:
        # Linux can inherit the launcher's native stack reserve as the pthread default.
        # Only the Python pool needs a smaller reservation.
        threading.stack_size(8 * 1024 * 1024)
    values = {**snapshot["config"], "cc": snapshot["selected"]["cc_executable"], "jobs": workers, "cache_enabled": False, "ccache": "disabled",
              "build_dir": str(out / "b"), "c_build_dir": str(out / "c"), "cache_dir": str(out / "k")}
    cfg = build.ResolvedConfig(values, {key: "frozen bootstrap invocation" for key in values})
    graph = stage_graph(snapshot, args.phase)
    if args.action == "c0":
        if args.phase != "c0":
            fail("historical C build requested for a current stage")
        build.build_c(cfg)
    elif args.action == "frontend":
        parse_bytes = cached_import_parser()
        for source, units in frontend.iter_unit_closures(snapshot["selected"]["roots"], parse_bytes=parse_bytes):
            if units != graph[source]:
                fail("worker ordered source closure changed")
        checked_pipeline = None
        checked_c_sha256 = getattr(args, "checked_c_sha256", None)
        producer_sha256 = getattr(args, "producer_sha256", None)
        if checked_c_sha256 is not None or producer_sha256 is not None:
            if args.phase != "p2" or not (checked_c_sha256 and producer_sha256 and args.producer):
                fail("checked pipeline C requires current P2, checked C and producer digests")
            source_root = snapshot["roots"][args.phase]
            label = "check" if source_root == "o" else "check-compact"
            index = snapshot["selected"]["roots"].index(PIPELINE_ROOT)
            unit_digests = tuple((name, snapshot["inputs"][f"{source_root}/{name}"]) for name in graph[PIPELINE_ROOT])
            checked_pipeline = frontend.CheckedPipelineEmission(out / f"{label}-{index:02}.stdout",
                checked_c_sha256, producer_sha256, unit_digests, FUEL)

        def read_abi_slot():
            return os.read(sys.stdin.fileno(), 1)

        deferred = os.environ.get(FRONTEND_ABI_SLOT_ENV) == "1"
        if deferred and (args.phase != "p2" or workers < 2):
            fail("deferred frontend slot requires parallel P2")
        frontend.regenerate(ouro1=args.producer, fuel=FUEL, out_c=out / "driver_u.c", work=out / "fe",
            cache_root=out / "k", cache_enabled=False, report_path=out / "frontend.json", jobs=workers,
            historical_bridge=args.phase == "bridge", bridge2=args.phase == "bridge2",
            wait_for_abi_slot=read_abi_slot if deferred else None,
            parse_bytes=parse_bytes, checked_pipeline=checked_pipeline)
    elif args.action == "link":
        if args.phase in {"p1", "p2"}:
            text = (out / "backend_u.c").read_text(encoding="utf-8")
            _checked_backend_exports(text, graph[BACKEND_ROOT], ROOT, snapshot["inputs"],
                                     prefix=snapshot["roots"][args.phase] + "/", installed=True)
        config = stage_loop.build_config(argparse.Namespace(promote=False))
        config.build_cfg = cfg
        config.work, config.cache_enabled = out / "b/stage_loop", False
        result = stage_loop.build_stage_binary(out / "driver_u.c", out / "backend_u.c", out / "ouro1", 1, config)
        write_json_atomic(out / "link.json", result)
    elif args.action == "abi-build":
        if args.phase != "p2":
            fail("ABI build requires current P2")
        from native_tool_build import BootstrapAbiEmission, _build_bootstrap_abi_tool

        if not (args.checked_c_sha256 and args.producer_sha256):
            fail("ABI build requires checked C and producer digests")
        units = tuple((name, snapshot["inputs"][f"{snapshot['roots'][args.phase]}/{name}"]) for name in graph[ABI_ROOT])
        checked_c = BootstrapAbiEmission(out / (ABI_CHECK_LABEL + ".stdout"), args.checked_c_sha256,
                                         args.producer_sha256, units, int(FUEL))
        law_args = argparse.Namespace(entry=ABI_ROOT, output=out / "abi", compiler=args.producer,
            fuel=int(FUEL), check=False, config=None, profile=None, opt_level="O0", jobs=workers, cc=values["cc"],
            ccache="disabled", cache_enabled=False, build_dir=str(out / "ab"), c_build_dir=str(out / "ac"),
            cache_dir=str(out / "ak"), reproducible=values["reproducible"], verbosity=values["verbosity"])
        result = _build_bootstrap_abi_tool(law_args, checked_c)
        write_json_atomic(out / "abi-build.json", result)
    else:
        fail("unknown bootstrap worker action")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    internal = sub.add_parser("worker", help=argparse.SUPPRESS)
    internal.add_argument("--snapshot", type=Path, required=True)
    internal.add_argument("--phase", choices=("c0", "bridge", "bridge2", "p1", "p2"), required=True)
    internal.add_argument("--action", choices=("c0", "frontend", "link", "abi-build"), required=True)
    internal.add_argument("--producer", type=Path)
    internal.add_argument("--checked-c-sha256")
    internal.add_argument("--producer-sha256")
    internal.add_argument("--jobs", type=int)
    args = parser.parse_args()
    try:
        worker(args)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, str(error) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
