#!/usr/bin/env python3
"""Profile selected compiler phases on one frozen source root."""
from __future__ import annotations

import argparse
from heapq import heappush, heappushpop
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
from subprocess import SubprocessError
import sys
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

import conversion_trace as trace
from conversion_trace_build import (
    GETTER, PHASE_HOOKS_V1, PHASE_HOOKS_V2, PHASE_HOOKS_V3, PHASE_HOOKS_V4,
    PHASE_PROFILE_V1, PHASE_PROFILE_V2, PHASE_PROFILE_V3, PHASE_PROFILE_V4, PHASE_WRAPPER_PREFIX,
)
from conversion_trace_e2e import measurement_host
from redundant_work_support import run_bounded
from repo_support import sha256_bytes, write_json_atomic

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

REPORT_KIND = "ouro.conversion-phase-profile.v1"
REPORT_KIND_V2 = "ouro.conversion-phase-profile.v2"
PHASE_ENV = "OURO_CONVERSION_PHASES"
MEMORY_ENV = "OURO_MEM_TRACE"
CHECK_PROFILE_ENV = "OURO_CONVERSION_CHECK_PROFILE"
MAX_SIDECAR_BYTES = 4096
MAX_SIDECAR_V2_BYTES = 16384
MAX_OUTPUT_MIB = 128
TOP_DECLARATIONS = 10
SIDECAR_HOOKS = {
    PHASE_PROFILE_V1: PHASE_HOOKS_V1,
    PHASE_PROFILE_V2: PHASE_HOOKS_V2,
    PHASE_PROFILE_V3: PHASE_HOOKS_V3,
    PHASE_PROFILE_V4: PHASE_HOOKS_V4,
}
PHASE_FIELDS = {"calls", "applications", "nested_applications", "inclusive_ns", "inclusive_allocated_bytes"}
PHASE_FIELDS_V2 = PHASE_FIELDS | {"arity", "max_depth", "exclusive_ns", "exclusive_allocated_bytes"}
MEMORY_PREFIX = b"OURO_MEM_HEAP"
MEMORY_LINE = re.compile(
    rb"OURO_MEM_HEAP label=([a-z0-9-]+) live_bytes=(\d{1,20}) phase_blocks=(\d{1,20})"
    rb" perm_blocks=(\d{1,20}) static_blocks=(\d{1,20}) total_alloc_bytes=(\d{1,20}) reclaimed_bytes=(\d{1,20})\n"
)
MEMORY_FIELDS = ("live_bytes", "phase_blocks", "perm_blocks", "static_blocks", "total_alloc_bytes", "reclaimed_bytes")
EARLY_REFUSALS = {
    "frontend-after-preprocess-unit-error": "frontend-after-preprocess-unit",
    "frontend-after-parse-unit-error": "frontend-after-parse-unit",
    "frontend-after-module-resolve-error": "frontend-after-resolve-imports",
    "frontend-after-resolve-error": "frontend-after-resolve-imports",
}
CHECK_SCOPES = ("lower-expr", "preflight", "fallback-elaborate")
CHECK_SCOPE_LINE = re.compile(
    rb"n1-host: check-profile phase=([a-z-]+) calls=(\d{1,20})(?: items=(\d{1,20}))?"
    rb" elapsed_s=(\d{1,20})\.(\d{6}) allocated_bytes=(\d{1,20})\n"
)
DECLARATION_START = re.compile(
    rb"n1-host: declaration-start ordinal=(\d{1,20}) mode=(source|exact) name_id=(\d{1,20})"
    rb" name=(.*) fuel=(\d{1,20})\n"
)
DECLARATION_END = re.compile(
    rb"n1-host: declaration-end ordinal=(\d{1,20}) result=(ok|refused)"
    rb" elapsed_s=(\d{1,20})\.(\d{6}) allocated_bytes=(\d{1,20})\n"
)


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    trace.require(len(fields) == len(pairs), "duplicate field in phase JSON")
    return fields


def checked_uint(value: int) -> int:
    trace.require(trace.integer(value, 0, trace.MAX_ORDINAL), "profile counter exceeds uint64")
    return value


def scope_values(seconds: bytes, microseconds: bytes, allocated: bytes) -> dict:
    return {"elapsed_ns": checked_uint(int(seconds) * 1_000_000_000 + int(microseconds) * 1_000),
            "allocated_bytes": checked_uint(int(allocated))}


def phase_bindings(build: dict) -> tuple[str, dict]:
    path = Path(build["receipt"])
    with path.open("rb") as stream:
        data = stream.read(trace.MAX_FILE_BYTES + 1)
    trace.require(len(data) <= trace.MAX_FILE_BYTES and sha256_bytes(data) == build["receipt_sha256"],
                  "build receipt changed while checking phase capability")
    receipt = json.loads(data, object_pairs_hook=unique_fields)
    kind = receipt.get("phase_profile") if isinstance(receipt, dict) else None
    trace.require(isinstance(kind, str) and kind in SIDECAR_HOOKS,
                  "build receipt lacks the phase profile capability")
    hooks = receipt.get("hooks")
    trace.require(isinstance(hooks, dict), "build receipt lacks installed hooks")
    bindings = {}
    fields = {"owner", "getter", "wrapper"}
    if kind != PHASE_PROFILE_V1:
        fields.add("arity")
    for name, (owner, arity) in SIDECAR_HOOKS[kind].items():
        hook = hooks.get(name)
        trace.require(isinstance(hook, dict) and hook.keys() == fields
                      and hook["owner"] == owner and hook["wrapper"] == PHASE_WRAPPER_PREFIX + name
                      and isinstance(hook["getter"], str) and GETTER.fullmatch(hook["getter"]) is not None
                      and (kind == PHASE_PROFILE_V1 or trace.integer(hook["arity"], arity, arity)),
                      f"build receipt lacks the installed {name} hook")
        bindings[name] = hook
    traced = {name for name, hook in hooks.items() if isinstance(hook, dict)
              and isinstance(hook.get("wrapper"), str) and hook["wrapper"].startswith(PHASE_WRAPPER_PREFIX)}
    trace.require(traced == bindings.keys(), "build receipt has unexpected phase hooks")
    trace.require(len({hook["getter"] for hook in bindings.values()}) == len(bindings),
                  "build receipt aliases phase getters")
    return kind, bindings


def parse_phase_sidecar(data: bytes, *, expected_kind: str | None = None) -> dict:
    trace.require(data.endswith(b"\n") and data.count(b"\n") == 1, "incomplete phase sidecar JSON line")
    row = json.loads(data.decode("ascii"), parse_int=trace.parse_int, object_pairs_hook=unique_fields)
    kind = row.get("kind") if isinstance(row, dict) else None
    trace.require(isinstance(row, dict) and row.keys() == {"kind", "complete", "nesting", "phases"}
                  and isinstance(kind, str) and kind in SIDECAR_HOOKS and row["complete"] is True,
                  "invalid or incomplete phase sidecar")
    trace.require(expected_kind is None or kind == expected_kind, "phase sidecar kind differs from the build receipt")
    version_two = kind != PHASE_PROFILE_V1
    nesting = "inclusive-exclusive" if version_two else "inclusive"
    trace.require(row["nesting"] == nesting, "phase sidecar nesting differs")
    specs = SIDECAR_HOOKS[kind]
    phases = row["phases"]
    trace.require(isinstance(phases, dict) and phases.keys() == specs.keys(), "phase sidecar hooks differ")
    fields = PHASE_FIELDS_V2 if version_two else PHASE_FIELDS
    for name, (_, arity) in specs.items():
        counters = phases[name]
        trace.require(isinstance(counters, dict) and counters.keys() == fields
                      and all(trace.integer(value, 0, trace.MAX_ORDINAL) for value in counters.values()),
                      f"invalid {name} counters")
        calls = counters["calls"]
        applications = counters["applications"]
        nested = counters["nested_applications"]
        # A partial closure can supply the first arguments to more than one call.
        minimum_applications = calls + arity - 1 if calls else 0
        trace.require(minimum_applications <= applications and nested <= applications
                      and (applications > 0 or not any(value for field, value in counters.items() if field != "arity")),
                      f"inconsistent {name} counters")
        if version_two:
            depth = counters["max_depth"]
            trace.require(counters["arity"] == arity and (depth > 0) == (applications > 0)
                          and (depth > 1) == (nested > 0)
                          and counters["exclusive_ns"] <= counters["inclusive_ns"]
                          and counters["exclusive_allocated_bytes"] <= counters["inclusive_allocated_bytes"],
                          f"inconsistent {name} depth, arity or exclusive totals")
    return phases


def memory_profile(stderr: bytes, units: int, code: int) -> tuple[bytes, list[dict]]:
    expected = [
        *(["frontend-after-preprocess-unit"] * units), "frontend-after-preprocess",
        *(["frontend-after-parse-unit"] * units), "frontend-after-parse-units", "frontend-after-resolve-imports",
        "frontend-after-check-decls", "frontend-after-compile-from-decls",
    ]
    markers = []
    diagnostic = bytearray()
    for line in BytesIO(stderr):
        if not line.startswith(MEMORY_PREFIX):
            diagnostic.extend(line)
            continue
        trace.require(len(markers) < len(expected), "excess runtime memory markers for this closure")
        match = MEMORY_LINE.fullmatch(line)
        trace.require(match is not None, f"invalid runtime memory marker ({line[:160]!r})")
        label = match[1].decode("ascii")
        trace.require(label != "frontend-after-parse-unit-oom", "runtime reported allocation failure while parsing")
        fields = {key: checked_uint(int(value)) for key, value in zip(MEMORY_FIELDS, match.groups()[1:], strict=True)}
        previous = markers[-1] if markers else None
        delta = fields["total_alloc_bytes"] - previous["total_alloc_bytes"] if previous else None
        trace.require(delta is None or delta >= 0, f"runtime allocation counter moved backwards at {label}")
        markers.append({"label": label, **fields, "allocated_bytes_since_previous": delta})
    labels = [row["label"] for row in markers]
    trace.require(bool(labels), "runtime memory markers are missing")
    last = len(labels) - 1
    early_refusal = (code == 1 and last < len(expected) and labels[:-1] == expected[:last]
                     and EARLY_REFUSALS.get(labels[-1]) == expected[last])
    trace.require(labels == expected or early_refusal, "incomplete or out-of-order runtime memory markers")
    return bytes(diagnostic), markers


def native_check_profile(stderr: bytes, *, on_declaration: Callable[[dict], None] | None = None) -> tuple[bytes, dict]:
    diagnostic = bytearray()
    totals = {}
    active = first_refusal = None
    checked = refused = 0
    declaration_totals = {"elapsed_ns": 0, "allocated_bytes": 0}
    top = {field: [] for field in declaration_totals}
    for line in BytesIO(stderr):
        if line.startswith(b"n1-host: declaration-start"):
            match = DECLARATION_START.fullmatch(line)
            trace.require(match is not None and not totals and active is None and int(match[1]) == checked + 1,
                          "invalid declaration start or ordinal in check profile")
            active = {"ordinal": int(match[1]), "mode": match[2].decode("ascii"), "name_id": checked_uint(int(match[3])),
                      "name": match[4].decode("utf-8"), "fuel": checked_uint(int(match[5]))}
        elif line.startswith(b"n1-host: declaration-end"):
            match = DECLARATION_END.fullmatch(line)
            trace.require(match is not None and active is not None and int(match[1]) == active["ordinal"],
                          "invalid or missing declaration end measurements in check profile")
            interval = {**active, **scope_values(*match.groups()[2:]), "result": match[2].decode("ascii")}
            for field, heap in top.items():
                declaration_totals[field] += interval[field]
                entry = (interval[field], -interval["ordinal"], interval)
                if len(heap) == TOP_DECLARATIONS:
                    heappushpop(heap, entry)
                else:
                    heappush(heap, entry)
            if interval["result"] == "refused":
                refused += 1
                if first_refusal is None:
                    first_refusal = interval
            if on_declaration is not None:
                on_declaration(dict(interval))
            checked += 1
            active = None
        elif line.startswith(b"n1-host: check-profile"):
            match = CHECK_SCOPE_LINE.fullmatch(line)
            trace.require(match is not None and active is None, "invalid or unavailable native check-profile counters")
            phase = match[1].decode("ascii")
            trace.require(len(totals) < len(CHECK_SCOPES) and phase == CHECK_SCOPES[len(totals)]
                          and (match[3] is not None) == (phase == "preflight"),
                          "unexpected native check-profile scope or order")
            values = {"calls": checked_uint(int(match[2])), **scope_values(*match.groups()[3:])}
            if match[3] is not None:
                values["items"] = checked_uint(int(match[3]))
            totals[phase] = values
        else:
            diagnostic.extend(line)
    trace.require(active is None and tuple(totals) == CHECK_SCOPES, "incomplete native check-profile table")
    declarations = {"checked": checked, "refused": refused, "first_refusal": first_refusal, **declaration_totals}
    for field, heap in top.items():
        declarations[f"top_by_{field}"] = [interval for _, _, interval in sorted(heap, reverse=True)]
    return bytes(diagnostic), {"scopes": totals, "declarations": declarations}


def check_verdict(label: str, root: str, result: dict, stderr: bytes) -> tuple[int, bytes, bytes]:
    stdout = result["stdout"]
    record = {"stdout": {"bytes": len(stdout)}, "stderr": {"bytes": len(stderr)}}
    code = trace.verify_run(label, {**result, "stderr": stderr}, record, root=root)[0]
    return code, stdout, stderr


def profile(root: Path, baseline: Path, instrumented: Path, output: Path, *, timeout: float = 120,
            memory_mib: int = 4096, output_mib: int = 32, check_profile: bool = False) -> dict:
    trace.require(0 < timeout <= 3600 and trace.integer(memory_mib, 1, trace.MAX_INT),
                  "timeout must be positive and at most 3600 seconds, and memory limit must be positive")
    trace.require(trace.integer(output_mib, 1, MAX_OUTPUT_MIB), f"output limit must be 1 to {MAX_OUTPUT_MIB} MiB")
    output_bytes = output_mib * 1024 * 1024
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    report_path = output / "report.json"
    runs = {}
    report = {
        "kind": REPORT_KIND, "status": "failed", "root": str(root), "runs": runs,
        "limits": {"timeout_s": timeout, "memory_mib": memory_mib, "capture_bytes_per_run": output_bytes,
                   "sidecar_bytes": MAX_SIDECAR_BYTES},
        "measurement": {
            "scoped_phases": "Inclusive generated closure applications. Nested work can contribute to multiple totals.",
            "memory_intervals": "Process-wide heap allocation deltas between runtime markers in a separate check.",
            "native_check_profile": "Separate runtime checker diagnostics. Times have microsecond precision.",
            "baseline": "Ordinary checker verdict and diagnostic control.",
        },
    }
    phase = "host limits"
    try:
        report["host"] = measurement_host()
        phase = "input validation"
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
        kind, report["installed_hooks"] = phase_bindings(build)
        sidecar_limit = MAX_SIDECAR_BYTES
        if kind != PHASE_PROFILE_V1:
            sidecar_limit = MAX_SIDECAR_V2_BYTES
            report["kind"] = REPORT_KIND_V2
            report["limits"]["sidecar_bytes"] = sidecar_limit
            report["measurement"]["scoped_phases"] = (
                "Inclusive closure applications with exclusive totals and maximum measured call depth. "
                "Exclusive totals subtract timed child applications.")
        phase = "source snapshot"
        with TemporaryDirectory(prefix=".source-", dir=output) as temporary:
            staged = Path(temporary)
            closure = trace.source_snapshot(root_name, copy_to=staged)
            report["source_closure"] = closure
            trace.require(trace.source_snapshot(root_name, source_dir=staged) == closure, "staged source closure differs")
            normal = [root_name]
            guarded = ["--snapshot", root_name, *(file["path"] for file in closure["files"])]

            def run(label: str, image: Path, arguments: list[str], env: dict[str, str] | None = None) -> dict:
                nonlocal phase
                phase = label
                argv = [str(image), *arguments]
                result = run_bounded(argv, staged, timeout_seconds=timeout, memory_mib=memory_mib,
                                     max_output_bytes=output_bytes, env=env, capture_bytes=True)
                fields = ("status", "returncode", "output_truncated", "memory_enforced", "descendants_enforced")
                record = {"argv": argv, "environment": env or {}, **{key: result[key] for key in fields}}
                runs[label] = record
                for stream in ("stdout", "stderr"):
                    data = result[stream]
                    path = output / f"{label}.{stream}"
                    path.write_bytes(data)
                    record[stream] = {"path": path.name, "bytes": len(data), "sha256": sha256_bytes(data)}
                trace.require(result["status"] in {"ok", "failed"} and result["output_truncated"] is False,
                              f"checker {result['status']} (exit {result['returncode']})")
                trace.require(result["memory_enforced"] and result["descendants_enforced"],
                              "checker ran without required process limits")
                trace.require(result["returncode"] != 125, f"observer failed (exit 125): {result['stderr'][:1024]!r}")
                return result

            def match_baseline(label: str, result: dict, stderr: bytes) -> None:
                trace.require(check_verdict(label, root_name, result, stderr) == verdict,
                              "checker return code, stdout or diagnostic stderr differs from baseline")

            clean = run("baseline", baseline, normal)
            verdict = check_verdict("baseline", root_name, clean, clean["stderr"])
            report["checker"] = {"verdict": "accepted" if verdict[0] == 0 else "rejected", "returncode": verdict[0]}
            if verdict[0] == 1:
                report["checker"]["first_diagnostic_excerpt"] = verdict[2][:4096].partition(b"\n")[0].decode(
                    "utf-8", errors="replace")
            audit = run("snapshot", baseline, guarded)
            match_baseline("snapshot", audit, audit["stderr"])

            sidecar = output / "phases.json"
            scoped = run("phases", instrumented, normal, {PHASE_ENV: str(sidecar)})
            match_baseline("phases", scoped, scoped["stderr"])
            trace.require(sidecar.exists(), "phase sidecar is missing")
            info = sidecar.lstat()
            trace.require(stat.S_ISREG(info.st_mode) and info.st_size <= sidecar_limit,
                          "phase sidecar must be a regular file within the byte budget")
            with sidecar.open("rb") as stream:
                data = stream.read(sidecar_limit + 1)
            trace.require(len(data) == info.st_size and trace.stat_identity(info) == trace.stat_identity(sidecar.lstat()),
                          "phase sidecar changed during reading")
            report["sidecar"] = {"path": sidecar.name, "bytes": len(data), "sha256": sha256_bytes(data)}
            report["scoped_phases"] = parse_phase_sidecar(data, expected_kind=kind)

            memory = run("memory", instrumented, normal, {MEMORY_ENV: "1"})
            stderr, markers = memory_profile(memory["stderr"], len(closure["files"]), verdict[0])
            match_baseline("memory", memory, stderr)
            report["memory_intervals"] = markers
            reached = {row["label"] for row in markers}
            if "frontend-after-parse-units" in reached:
                expected_hooks = ["module_resolve_units"]
                if kind != PHASE_PROFILE_V1:
                    expected_hooks.append("module_validate_private")
                if "frontend-after-module-resolve-error" not in reached:
                    expected_hooks.extend(("unit_decl_names", "resolve_imports_with_sources"))
                    if kind != PHASE_PROFILE_V1:
                        expected_hooks.append("module_parallel_worker_resolve")
                for name in expected_hooks:
                    trace.require(report["scoped_phases"][name]["calls"] > 0, f"missing calls for reached phase {name}")

            if check_profile:
                native = run("check-profile", instrumented, normal, {CHECK_PROFILE_ENV: "1"})
                stderr, summary = native_check_profile(native["stderr"])
                match_baseline("check-profile", native, stderr)
                report["native_check_profile"] = summary

            phase = "input recheck"
            trace.require(trace.source_snapshot(root_name, source_dir=staged) == closure,
                          "staged source closure changed during profiling")
            trace.require(trace.source_snapshot(root_name) == closure, "source closure changed during profiling")
            trace.require(trace.build_provenance(baseline, instrumented) == build, "build artifacts changed during profiling")
        report["status"] = "complete"
    except (OSError, RecursionError, RuntimeError, SubprocessError, ValueError) as error:
        report["error"] = {"phase": phase, "message": str(error)}
        write_json_atomic(report_path, report)
        raise ValueError(f"{report['root']} {phase}: {error}") from error
    write_json_atomic(report_path, report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--baseline", type=Path, required=True, help="uninstrumented checker executable")
    parser.add_argument("--instrumented", type=Path, required=True, help="checker executable with phase hooks")
    parser.add_argument("--root", type=Path, action="append", required=True, help="single repository Ouro root")
    parser.add_argument("--out", type=Path, required=True, help="fresh report directory")
    parser.add_argument("--timeout", type=float, default=120, help="seconds per checker process")
    parser.add_argument("--memory-mib", type=int, default=4096, help="memory limit per checker process")
    parser.add_argument("--output-mib", type=int, default=32, help="combined stdout and stderr limit per process")
    parser.add_argument("--check-profile", action="store_true", help="collect the separate native checker profile")
    args = parser.parse_args(argv)
    if len(args.root) != 1:
        parser.error("--root must be specified exactly once")
    try:
        report = profile(args.root[0], args.baseline, args.instrumented, args.out, timeout=args.timeout,
                         memory_mib=args.memory_mib, output_mib=args.output_mib, check_profile=args.check_profile)
    except (OSError, ValueError) as error:
        print(f"CONVERSION_PHASE_PROFILE failed ({error})", file=sys.stderr)
        return 1
    print(f"CONVERSION_PHASE_PROFILE complete {report['checker']['verdict']} report={args.out / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
