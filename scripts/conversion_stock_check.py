#!/usr/bin/env python3
"""Compare checked programs through the stock compiler's explicit-unit CLI."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
from subprocess import SubprocessError
import sys
from tempfile import TemporaryDirectory

import conversion_trace as trace
from conversion_trace_e2e import ENGINE_ENV, STATS_ENV, engine_stats, measurement_host
from conversion_trace_compare import MAX_MANIFEST_BYTES, local_path, match, read_bounded
from conversion_trace_owners import build_identity, verified_capture
from ourosmith.surface.run import checked_program_snapshot
from repo_support import configure_native_stack, hash_json, sha256_bytes, sha256_file, write_json_atomic

RECEIPT = "conversion-stock-build.json"
# trace.ouro uses the native build check fuel without a CLI override.
CAPTURE_FUEL = 16000
REFUSAL = re.compile(rb"CHECK_FAIL: front end rejected the input\r?\nouro1: CErr tag=0 n=1\r?\n"
                     rb"ouro1: CErr code=(0|[1-9][0-9]{0,19}) det=(0|[1-9][0-9]{0,19})\r?\n\Z")


def read_hashed_object(path: Path, limit: int) -> tuple[dict, str]:
    data = read_bounded(path, limit)
    record = json.loads(data, parse_int=trace.parse_int, object_pairs_hook=trace.coverage_json_object)
    trace.require(isinstance(record, dict), f"expected a JSON object ({path})")
    return record, sha256_bytes(data)


def build_inputs(directory: Path) -> tuple[dict, dict[str, Path]]:
    receipt = local_path(directory, RECEIPT)
    record, digest = read_hashed_object(receipt, trace.MAX_FILE_BYTES)
    inputs = record.get("inputs")
    trace_build = inputs.get("trace_build") if isinstance(inputs, dict) else None
    binaries = record.get("binaries")
    trace.require(record.get("kind") == "ouro.conversion-stock-build.v1" and record.get("status") == "pass"
                  and isinstance(inputs, dict) and record.get("inputs_sha256") == hash_json(inputs)
                  and isinstance(trace_build, dict) and trace.valid_digest(trace_build.get("inputs_sha256"))
                  and trace.valid_digest(record.get("trace_build_sha256"))
                  and trace_build.get("sha256") == record["trace_build_sha256"] and isinstance(binaries, dict),
                  "incomplete stock build receipt")
    images = {}
    hashes = {}
    for mode in ("baseline", "instrumented"):
        name = "stock-" + mode + (".exe" if os.name == "nt" else "")
        row = binaries.get(mode)
        path = local_path(directory, name)
        trace.require(isinstance(row, dict) and row.get("path") == name and path.is_file()
                      and sha256_file(path) == row.get("sha256"), f"stock {mode} image differs from receipt")
        images[mode] = path
        hashes[mode] = row["sha256"]
    trace.require(hashes["baseline"] != hashes["instrumented"], "stock image identities coincide")
    return {"receipt": str(receipt), "receipt_sha256": digest, "trace_build_sha256": record["trace_build_sha256"],
            "trace_build_inputs_sha256": trace_build["inputs_sha256"],
            "binaries": hashes}, images


def checked_output(result: dict, artifact: Path, limit: int) -> dict:
    trace.require(result["output_truncated"] is False and result["status"] in ("ok", "failed"),
                  f"stock check {result['status']} (exit {result['returncode']})")
    code = result["returncode"]
    trace.require(type(code) is int and isinstance(result["stdout"], bytes) and isinstance(result["stderr"], bytes),
                  "invalid stock checker result")
    if code == 0:
        trace.require(result["status"] == "ok" and result["stdout"] == b"CHECK_OK\n" and result["stderr"] == b"",
                      "stock checker returned an invalid success marker")
        info = artifact.lstat()
        trace.require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit, "invalid checked artifact size or type")
        checked_program_snapshot(artifact)
        digest = sha256_file(artifact)
        trace.require(trace.stat_identity(artifact.lstat()) == trace.stat_identity(info), "checked artifact changed")
        return {"verdict": "accept", "checked_program_bytes": info.st_size, "checked_program_sha256": digest}
    marker = REFUSAL.search(result["stderr"])
    trace.require(code == 1 and result["status"] == "failed" and result["stdout"] == b""
                  and marker is not None and (marker.start() == 0 or result["stderr"][marker.start() - 1] == 10)
                  and not os.path.lexists(artifact), "stock checker failed outside a typed source refusal")
    error_code, detail = (int(number) for number in marker.groups())
    trace.require(max(error_code, detail) <= trace.MAX_ORDINAL, "stock refusal exceeds the runtime integer range")
    return {"verdict": "reject", "error_code": error_code, "error_detail": detail}


def capture_stderr_sha256(root: str, stderr: bytes) -> str:
    # Both CLIs render the same frontend diagnostic and then add their own refusal trailer.
    def trailer(marker: re.Match[bytes]) -> bytes:
        return (b"conversion trace: %s: compiler rejected code=%s detail=%s\n"
                % (root.encode(), marker[1], marker[2]))

    return sha256_bytes(REFUSAL.sub(trailer, stderr).replace(b"\r\n", b"\n"))


def compare(options: argparse.Namespace) -> dict:
    directory = options.tools.resolve(strict=True)
    root = trace.source_root_name(options.root)
    output = options.out.resolve()
    output.mkdir(parents=True, exist_ok=False)
    path = output / "report.json"
    report = {"kind": "ouro.stock-conversion-check.v1", "status": "failed", "root": root, "fuel": options.fuel,
              "host": measurement_host(), "runs": {},
              "limits": {"timeout_s": options.timeout, "memory_mib": options.memory_mib,
                         "artifact_mib": options.artifact_mib, "log_bytes": trace.MAX_LOG_BYTES}}
    phase = "inputs"
    try:
        max_fuel = trace.MAX_LIMB if os.name == "nt" else trace.MAX_ORDINAL
        trace.require(trace.integer(options.fuel, 1, max_fuel), "stock fuel is outside the runtime integer range")
        trace.require(not options.capture or options.fuel == CAPTURE_FUEL,
                      f"saved frontend capture uses fuel {CAPTURE_FUEL}")
        build, images = build_inputs(directory)
        report["build"] = build
        producer = options.producer.resolve(strict=True) if options.producer else None
        if producer:
            trace.require(producer.is_file() and producer.suffix.lower() not in {".cmd", ".bat"}, "invalid producer")
            report["producer"] = {"path": str(producer), "sha256": sha256_file(producer)}
            trace.require(report["producer"]["sha256"] not in build["binaries"].values(), "producer matches a stock image")
        expected = reference_stats = None
        artifact_limit = options.artifact_mib * 1024 * 1024
        modes = ["baseline", "verify", "hybrid"]
        captured = None
        if producer:
            modes.append("producer")
        phase = "source snapshot"
        with TemporaryDirectory(prefix=".source-", dir=output) as temp:
            staged = Path(temp)
            closure = trace.source_snapshot(root, copy_to=staged)
            report["source_closure"] = closure
            trace.require(trace.source_snapshot(root, source_dir=staged) == closure, "staged source differs")
            if options.capture:
                phase = "saved capture"
                target = options.capture.resolve(strict=True)
                capture, capture_sha = read_hashed_object(target, MAX_MANIFEST_BYTES)
                match(capture, {"kind": trace.REPORT_KIND, "status": "complete", "root": root, "source_closure": closure},
                      "saved trace belongs to another root or source closure")
                capture_build = build_identity(capture["build"])
                trace.require(capture_build["receipt_sha256"] == build["trace_build_sha256"]
                              and capture_build["inputs_sha256"] == build["trace_build_inputs_sha256"],
                              "saved trace belongs to another build")
                trace.require(trace.integer(capture["checker_exit"], 0, 1), "invalid saved capture checker exit")
                captured, population, capture_logs = verified_capture(target, capture, root)
                selection = tuple(population[key] for key in ("start", "stride", "limit"))
                report["saved_capture"] = {"path": str(target), "sha256": capture_sha,
                                           "trace_sha256": captured["trace_sha256"], "selection": list(selection)}
                modes.insert(1, "capture")
            units = [arg for file in closure["files"] for arg in ("--unit", file["path"])]
            root_arg = f"./{root}" if root.startswith("-") else root
            for mode in modes:
                phase = mode
                artifact = output / (mode + ".checked-program")
                stats_path = output / (mode + ".stats.json")
                observed = mode in {"verify", "hybrid"}
                image = producer if mode == "producer" else images["baseline" if mode == "baseline" else "instrumented"]
                env = {ENGINE_ENV: mode, STATS_ENV: str(stats_path)} if observed else {}
                if mode == "capture":
                    env = {trace.TRACE_ENV: str(output / "stock-trace.jsonl"), trace.TRACE_ROOT_ENV: root,
                           trace.COVERAGE_ENV: str(output / trace.COVERAGE_FILE),
                           **dict(zip(trace.QUERY_ENV, map(str, selection), strict=True))}
                args = [str(image), "check", root_arg, str(options.fuel), "--emit-checked-program", str(artifact), *units]
                result = trace.run_bounded(args, staged, timeout_seconds=options.timeout, memory_mib=options.memory_mib,
                                           max_output_bytes=2 * trace.MAX_LOG_BYTES,
                                           max_file_bytes=max(artifact_limit, trace.MAX_TRACE_BYTES if mode == "capture" else 0),
                                           env=env, capture_bytes=True)
                run = trace.record_run(output, mode, result)
                report["runs"][mode] = run
                run["argv"] = args
                run.update({key: result.get(key) for key in ("memory_enforced", "descendants_enforced", "file_size_enforced")})
                trace.require(run["memory_enforced"] is True and run["descendants_enforced"] is True,
                              "stock checker ran without required process limits")
                trace.require(max(run["stdout"]["bytes"], run["stderr"]["bytes"]) <= trace.MAX_LOG_BYTES,
                              "stock diagnostic exceeds output budget")
                outcome = checked_output(result, artifact, artifact_limit)
                run["outcome"] = outcome
                if outcome["verdict"] == "accept":
                    run["artifact"] = artifact.name
                signature = (outcome, result["returncode"], result["stdout"], result["stderr"])
                if expected is None:
                    expected = signature
                else:
                    trace.require(signature == expected, "stock verdict, diagnostic bytes or checked program differs")
                if mode == "capture":
                    summary = trace.analyze_trace(local_path(output, "stock-trace.jsonl"), expected_root=root)
                    actual = trace.verify_capture_coverage(local_path(output, trace.COVERAGE_FILE), selection, summary)
                    run["trace"] = {"path": "stock-trace.jsonl", "sha256": summary["trace_sha256"],
                                    "queries": summary["query_count"], "population": actual}
                    trace.require(result["returncode"] == capture["checker_exit"]
                                  and actual == population and summary["trace_sha256"] == captured["trace_sha256"],
                                  "stock CLI and saved frontend capture differ in queries or population")
                    trace.require(capture_stderr_sha256(root, result["stderr"]) == capture_logs["stderr_lf_sha256"],
                                  "stock CLI and saved frontend capture differ in typed refusal or diagnostic")
                if observed:
                    stats = engine_stats(stats_path, mode, clocked=False)
                    run["stats"] = stats
                    run["stats_sha256"] = sha256_file(stats_path)
                    if captured is not None:
                        trace.require((stats["queries"], stats["digest"], list(stats["outcomes"].values()))
                                      == (population["queries"], population["digest"], population["outcomes"]),
                                      "live outcomes differ from the stock trace population")
                    if reference_stats is None:
                        reference_stats = stats
                    else:
                        for key in ("queries", "outcomes", "digest", "candidate"):
                            trace.require(stats[key] == reference_stats[key], f"{key} differs from live verification")
                trace.require(trace.source_snapshot(root, source_dir=staged) == closure, "staged sources changed")
        phase = "recheck"
        trace.require(trace.source_snapshot(root) == closure and build_inputs(directory)[0] == build,
                      "source closure or stock images changed")
        if producer:
            trace.require(sha256_file(producer) == report["producer"]["sha256"], "producer changed")
        report.update(status="verified", verdict=expected[0]["verdict"])
    except (OSError, ValueError, RuntimeError, SubprocessError, KeyError, TypeError) as error:
        report["error"] = {"phase": phase, "message": str(error)}
        write_json_atomic(path, report)
        raise
    write_json_atomic(path, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, required=True, help="stock experiment directory and build receipt")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="new directory for checked artifacts and report")
    parser.add_argument("--producer", type=Path, help="add this independent stock compiler to the comparison")
    parser.add_argument("--capture", type=Path, help="compare stock CLI queries with this saved frontend capture report")
    parser.add_argument("--fuel", type=trace.positive_int, default=CAPTURE_FUEL)
    parser.add_argument("--timeout", type=trace.positive_int, default=240, help="seconds per stock check")
    parser.add_argument("--memory-mib", type=trace.positive_int, default=3072)
    parser.add_argument("--artifact-mib", type=trace.positive_int, default=16)
    options = parser.parse_args(argv)
    try:
        configure_native_stack()
        report = compare(options)
    except (OSError, ValueError, RuntimeError, SubprocessError, KeyError, TypeError) as error:
        print(f"stock conversion {options.root}: {error}", file=sys.stderr)
        return 1
    print(f"STOCK_CONVERSION {report['status']} {report['verdict']} {options.out / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
