#!/usr/bin/env python3
"""Verify and time two builds through the stock compiler CLI."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
from statistics import median
from subprocess import SubprocessError
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from conversion_stock_check import CAPTURE_FUEL, checked_output, read_hashed_object
import conversion_trace as trace
from conversion_trace_compare import local_path
from conversion_trace_e2e import MAX_SAMPLES, MAX_TIMEOUT_S, measurement_host
from repo_support import configure_native_stack, hash_json, sha256_file, write_json_atomic

RECEIPT = "conversion-resolver-build.json"
MODES = ("control", "treatment")
MIB = 1024 * 1024
MAX_ARTIFACT_MIB = trace.MAX_TRACE_BYTES // MIB
CHECK_ERRORS = (OSError, ValueError, RuntimeError, SubprocessError, KeyError, TypeError)


def build_inputs(directory: Path) -> tuple[dict, dict[str, Path]]:
    receipt = local_path(directory, RECEIPT)
    before = trace.stat_identity(receipt.stat())
    record, digest = read_hashed_object(receipt, trace.MAX_FILE_BYTES)
    trace.require(trace.stat_identity(receipt.stat()) == before, "resolver build receipt changed during reading")
    inputs = record.get("inputs")
    binaries = record.get("binaries")
    trace.require(record.get("kind") == "ouro.conversion-resolver-build.v1" and record.get("status") == "pass"
                  and isinstance(inputs, dict) and record.get("inputs_sha256") == hash_json(inputs)
                  and isinstance(binaries, dict), "incomplete resolver build receipt")
    build = {"receipt": str(receipt), "receipt_sha256": digest, "inputs_sha256": record["inputs_sha256"],
             "binaries": {}}
    images = {}
    for mode in MODES:
        name = f"resolver-{mode}" + (".exe" if os.name == "nt" else "")
        row = binaries.get(mode)
        image = local_path(directory, name)
        info = image.lstat()
        trace.require(isinstance(row, dict) and row.get("path") == name and trace.valid_digest(row.get("sha256"))
                      and stat.S_ISREG(info.st_mode) and info.st_size > 0 and sha256_file(image) == row["sha256"]
                      and trace.stat_identity(image.lstat()) == trace.stat_identity(info),
                      f"resolver {mode} image differs from receipt")
        images[mode] = image
        build["binaries"][mode] = {"path": name, "sha256": row["sha256"]}
    trace.require(build["binaries"]["control"]["sha256"] != build["binaries"]["treatment"]["sha256"],
                  "resolver image identities coincide")
    return build, images


def selected_build(options: argparse.Namespace) -> tuple[dict, dict[str, Path]]:
    if options.tools is not None:
        trace.require(all(value is None for value in (options.product_control, options.product_treatment,
                                                      options.product_control_source, options.product_treatment_source)),
                      "--tools cannot be combined with product build options")
        return build_inputs(options.tools.resolve(strict=True))
    trace.require(options.product_control is not None and options.product_treatment is not None,
                  "both --product-control and --product-treatment are required")
    from conversion_product_pair import product_pair

    return product_pair(options.product_control, options.product_treatment, control_source=options.product_control_source,
                        treatment_source=options.product_treatment_source)


def workload_root(root: Path, source_dir: Path | None) -> str:
    if source_dir is None:
        return trace.source_root_name(root)
    lexical = Path(os.path.abspath(source_dir / root))
    trace.require(lexical.is_relative_to(source_dir) and lexical.suffix == ".ouro",
                  "the workload root must be an Ouro file inside --source-dir")
    return lexical.relative_to(source_dir).as_posix()


def run_check(options: argparse.Namespace, output: Path, label: str, row: dict, image: Path,
              staged: Path, root: str, frozen: dict, *, flags: tuple[str, ...] = (),
              emit_c: bool = False, timed: bool = False) -> dict:
    artifact_limit = options.artifact_mib * MIB
    stdout_limit = artifact_limit if emit_c else trace.MAX_LOG_BYTES
    root_arg = f"./{root}" if root.startswith("-") else root
    row["status"] = "incomplete"
    started = perf_counter_ns() if timed else None
    try:
        closure = trace.source_snapshot(root, source_dir=staged)
        row["source_closure_sha256"] = closure["sha256"]
        trace.require(closure == frozen, "frozen source closure changed")
        units = [arg for file in closure["files"] for arg in ("--unit", file["path"])]
        args = [str(image), "check", root_arg, str(options.fuel), *flags, *units]
        row["argv"] = args
        result = trace.run_bounded(args, staged, timeout_seconds=options.timeout, memory_mib=options.memory_mib,
                                   max_output_bytes=stdout_limit + trace.MAX_LOG_BYTES, max_file_bytes=artifact_limit,
                                   capture_bytes=True)
    finally:
        if started is not None:
            row["wall_ns"] = perf_counter_ns() - started
    row.update(trace.record_run(output, label, result))
    row.update({key: result[key] for key in ("memory_enforced", "descendants_enforced", "file_size_enforced")})
    trace.require(row["memory_enforced"] is True and row["descendants_enforced"] is True,
                  "resolver check ran without required process limits")
    trace.require(row["status"] in {"ok", "failed"}, f"resolver check {row['status']} (exit {row['returncode']})")
    trace.require(type(row["returncode"]) is int and isinstance(result["stdout"], bytes)
                  and isinstance(result["stderr"], bytes), "invalid resolver check exit code or diagnostics")
    trace.require(row["output_truncated"] is False and row["stdout"]["bytes"] <= stdout_limit
                  and row["stderr"]["bytes"] <= trace.MAX_LOG_BYTES, "resolver check output exceeds its byte budget")
    return result


def verdict_bytes(result: dict) -> tuple:
    return result["status"], result["returncode"], result["stdout"], result["stderr"]


def emitted_c(output: Path, label: str, row: dict, result: dict) -> tuple:
    marker, newline, diagnostics = result["stderr"].partition(b"\n")
    source = result["stdout"]
    trace.require(row["status"] == "ok" and row["returncode"] == 0 and marker == b"CHECK_OK" and bool(newline)
                  and b"CHECK_OK" not in diagnostics.splitlines()
                  and source.startswith(b'#include "ouro_rt.h"\n') and source.endswith(b"}return 0;}\n"),
                  f"checked C emission did not complete (exit {row['returncode']})")
    stdout = row["stdout"]
    artifact = output / f"{label}.c"
    if "path" in stdout:
        (output / stdout["path"]).rename(artifact)
    else:
        artifact.write_bytes(source)
    stdout["path"] = artifact.name
    return stdout["bytes"], stdout["sha256"], result["stderr"]


def measure(options: argparse.Namespace) -> dict:
    output = options.out.resolve()
    output.mkdir(parents=True, exist_ok=False)
    report = {"kind": "ouro.conversion-resolver-e2e.v1", "status": "failed", "root": str(options.root),
              "fuel": options.fuel, "expected_verdict": options.expect, "emit_c": options.emit_c,
              "rounds": options.rounds, "runs": {}, "samples": [],
              "limits": {"timeout_s": options.timeout, "memory_mib": options.memory_mib,
                         "artifact_mib": options.artifact_mib, "log_bytes": trace.MAX_LOG_BYTES},
              "timing": {"clock": "perf_counter_ns", "start": "before ordered import collection and hashing of frozen sources",
                         "end": "after bounded stock check returns", "os_cache": "ordinary warm caches"}}
    phase = "inputs"
    try:
        trace.require(trace.integer(options.rounds, 2, MAX_SAMPLES) and options.rounds % 2 == 0,
                      f"rounds must be even and between 2 and {MAX_SAMPLES}")
        trace.require(trace.integer(options.timeout, 1, MAX_TIMEOUT_S), f"timeout must be at most {MAX_TIMEOUT_S} seconds")
        trace.require(trace.integer(options.memory_mib, 1, trace.MAX_INT), "a positive memory limit is required")
        trace.require(trace.integer(options.artifact_mib, 1, MAX_ARTIFACT_MIB),
                      f"artifact limit must be between 1 and {MAX_ARTIFACT_MIB} MiB")
        max_fuel = trace.MAX_LIMB if os.name == "nt" else trace.MAX_ORDINAL
        trace.require(trace.integer(options.fuel, 1, max_fuel), "fuel is outside the runtime integer range")
        source_dir = options.source_dir.resolve(strict=True) if options.source_dir is not None else None
        root = workload_root(options.root, source_dir)
        report["root"] = root
        if source_dir is not None:
            report["source_dir"] = str(source_dir)
        report["host"] = measurement_host()
        build, images = selected_build(options)
        report["build"] = build
        with TemporaryDirectory(prefix=".source-", dir=output) as temp:
            phase = "freeze sources"
            staged = Path(temp)
            frozen = trace.source_snapshot(root, source_dir=source_dir, copy_to=staged)
            report["source_closure"] = frozen
            expected_check = None
            for mode in MODES:
                phase = f"checked-{mode}"
                row = report["runs"].setdefault(phase, {})
                artifact = output / f"{mode}.checked-program"
                result = run_check(options, output, phase, row, images[mode], staged, root, frozen,
                                   flags=("--emit-checked-program", str(artifact)))
                outcome = checked_output(result, artifact, options.artifact_mib * MIB)
                row["outcome"] = outcome
                if outcome["verdict"] == "accept":
                    row["artifact"] = artifact.name
                signature = outcome, verdict_bytes(result)
                if expected_check is None:
                    expected_check = signature
                else:
                    trace.require(signature == expected_check, "resolver verdict, diagnostics or checked program differ")
            outcome, expected_bytes = expected_check
            verdict = outcome["verdict"]
            report["verdict"] = verdict
            phase = "checked verdict"
            trace.require(options.expect is None or verdict == options.expect, f"expected {options.expect}, got {verdict}")
            if options.emit_c:
                phase = "emit-c"
                trace.require(verdict == "accept", "--emit-c requires a checked source accepted by both builds")
                expected_c = None
                for mode in MODES:
                    phase = f"emit-c-{mode}"
                    row = report["runs"].setdefault(phase, {})
                    result = run_check(options, output, phase, row, images[mode], staged, root, frozen,
                                       flags=("--emit-c",), emit_c=True)
                    signature = emitted_c(output, phase, row, result)
                    if expected_c is None:
                        expected_c = signature
                    else:
                        trace.require(signature == expected_c, "generated C or emission diagnostics differ")
            for index in range(1, options.rounds + 1):
                order = MODES if index % 2 else MODES[::-1]
                sample = {"index": index, "order": list(order), "runs": {}}
                report["samples"].append(sample)
                for mode in order:
                    phase = f"sample-{index:02}-{mode}"
                    row = sample["runs"].setdefault(mode, {"image_sha256": build["binaries"][mode]["sha256"]})
                    result = run_check(options, output, phase, row, images[mode], staged, root, frozen, timed=True)
                    trace.require(verdict_bytes(result) == expected_bytes,
                                  "timed check verdict or diagnostic bytes differ from the checked run")
                sample["treatment_minus_control_ns"] = (sample["runs"]["treatment"]["wall_ns"]
                                                       - sample["runs"]["control"]["wall_ns"])
            phase = "input recheck"
            trace.require(trace.source_snapshot(root, source_dir=staged) == frozen
                          and trace.source_snapshot(root, source_dir=source_dir) == frozen,
                          "source closure changed during the checks")
            trace.require(selected_build(options)[0] == build, "compiler build receipts or images changed during the checks")
        samples = report["samples"]
        deltas = [sample["treatment_minus_control_ns"] for sample in samples]
        report["median_wall_ns"] = {mode: median(sample["runs"][mode]["wall_ns"] for sample in samples) for mode in MODES}
        report["paired_delta_ns"] = {"median": median(deltas), "min": min(deltas), "max": max(deltas),
                                     "treatment_faster_rounds": sum(delta < 0 for delta in deltas)}
        report["status"] = "complete"
    except CHECK_ERRORS as error:
        report["error"] = {"phase": phase, "message": str(error)}
        raise
    finally:
        write_json_atomic(output / "report.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    build = parser.add_mutually_exclusive_group(required=True)
    build.add_argument("--tools", type=Path, help="directory containing both resolver images and their build receipt")
    build.add_argument("--product-control", type=Path, help="installed control ouro1 from a verified bootstrap build")
    parser.add_argument("--product-treatment", type=Path, help="installed treatment ouro1 from a verified bootstrap build")
    parser.add_argument("--product-control-source", type=Path, help="control compiler source checkout")
    parser.add_argument("--product-treatment-source", type=Path, help="treatment compiler source checkout")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source-dir", type=Path, help="directory containing the shared workload source tree")
    parser.add_argument("--out", type=Path, required=True, help="new directory for artifacts, logs and report")
    parser.add_argument("--rounds", type=trace.positive_int, default=6, help="even number of paired rounds")
    parser.add_argument("--expect", choices=("accept", "reject"), help="required checker verdict")
    parser.add_argument("--emit-c", action="store_true", help="compare generated C for an accepted root outside timing")
    parser.add_argument("--fuel", type=trace.positive_int, default=CAPTURE_FUEL)
    parser.add_argument("--timeout", type=trace.positive_int, default=120, help="seconds per stock check")
    parser.add_argument("--memory-mib", type=trace.positive_int, default=3072)
    parser.add_argument("--artifact-mib", type=trace.positive_int, default=16)
    options = parser.parse_args(argv)
    if (options.product_control is None) != (options.product_treatment is None):
        parser.error("--product-control and --product-treatment are required together")
    if options.tools is not None and (options.product_control_source is not None or options.product_treatment_source is not None):
        parser.error("--product-control-source and --product-treatment-source require a product build pair")
    try:
        configure_native_stack()
        report = measure(options)
        print(f"RESOLVER_CONVERSION {report['status']} {report['verdict']} {options.out / 'report.json'}")
    except CHECK_ERRORS as error:
        print(f"resolver conversion {options.root}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
