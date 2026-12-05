#!/usr/bin/env python3
"""Capture and verify conversion queries from the source checker."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import conversion_trace as trace
from conversion_trace_replay import CANDIDATE_OUTCOMES, replay_trace
from repo_support import read_json_object, sha256_bytes, sha256_file, write_json_atomic


@dataclass(frozen=True)
class Case:
    root: str
    expected_exit: int
    cohort: str


CASES = (
    Case("samples/bench/core_suite.ouro", 0, "development"),
    Case("std/result.ouro", 0, "development"),
    Case("compiler/core.ouro", 0, "development"),
    Case("tests/native_build_collection/bad_import/main.ouro", 1, "development"),
    Case("compiler/lexer.ouro", 0, "scale"),
    Case("std/listx.ouro", 0, "holdout"),
    Case("compiler/token.ouro", 0, "holdout"),
    Case("tests/native_managed/reject_source_constructor.ouro", 1, "holdout"),
    Case("compiler/pipeline.ouro", 0, "scale"),
    Case("compiler/driver.ouro", 0, "scale"),
    Case("tools/native_build.ouro", 0, "scale"),
)
DEFAULT_MAX_WINDOWS = 16
MAX_WINDOWS = 64
POPULATION_FIELDS = ("queries", "declarations", "outcomes", "digest")


def build_images(directory: Path) -> tuple[dict[str, Path], dict]:
    suffix = ".exe" if os.name == "nt" else ""
    images = {name: (directory / (name + suffix)).resolve(strict=True)
              for name in ("baseline", "instrumented", "replay")}
    evidence = trace.build_provenance(images["baseline"], images["instrumented"])
    receipt = Path(evidence["receipt"])
    binaries = read_json_object(receipt).get("binaries")
    trace.require(sha256_file(receipt) == evidence["receipt_sha256"] and isinstance(binaries, dict),
                  "capture build receipt changed")
    record = binaries.get("replay")
    digest = sha256_file(images["replay"])
    trace.require(isinstance(record, dict) and record.get("path") == images["replay"].name
                  and record.get("sha256") == digest
                  and record.get("generated_sha256") == evidence["binaries"]["instrumented"]["generated_sha256"],
                  "replay executable differs from the capture build")
    return images, {**evidence, "replay_sha256": digest}


def write_sources(path: Path, sources: dict[str, dict]) -> str:
    with ZipFile(path, "x") as archive:
        for name, row in sorted(sources.items()):
            trace.require(trace.canonical_source_path(name), f"invalid archived source path ({name})")
            source = (trace.ROOT / name).resolve(strict=True)
            trace.require(source.is_relative_to(trace.ROOT) and source.is_file(), f"invalid archived source ({name})")
            with source.open("rb") as stream:
                data = stream.read(row["bytes"] + 1)
            trace.require(len(data) == row["bytes"] and sha256_bytes(data) == row["sha256"],
                          f"source changed before archiving ({name})")
            member = ZipInfo(name)
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, data, compress_type=ZIP_DEFLATED)
    return sha256_file(path)


def replay_part(directory: Path, executable: Path, saved: dict, options: argparse.Namespace) -> dict:
    trace_path = directory / saved["path"]
    replay_options = argparse.Namespace(samples=0, timeout=options.replay_timeout, memory_mib=options.replay_memory_mib)
    replay = replay_trace(executable, trace_path, replay_options)
    trace.require(saved["trace_sha256"] == replay["trace_sha256"] and
                  saved["query_count"] == replay["coverage"]["queries"] and saved["outcomes"] == replay["coverage"]["oracle"],
                  "replay population differs from the captured trace")
    write_json_atomic(directory / "replay.json", replay)
    return {
        "trace_sha256": saved["trace_sha256"],
        "wire_sha256": replay["wire_sha256"],
        "coverage": replay["coverage"],
    }


def extend_outcome_digest(path: Path, root: str, expected_sha256: str, digest: int) -> int:
    contents = sha256()

    def observe(query: trace.TraceQuery) -> None:
        nonlocal digest
        code = trace.ORACLE_CODES[query.fault or query.outcome]
        digest = ((digest ^ code) * trace.FNV_PRIME) & trace.MAX_ORDINAL

    for _ in trace.iter_trace(path, expected_root=root, on_bytes=contents.update, on_query=observe):
        pass
    trace.require(contents.hexdigest() == expected_sha256, f"trace changed while joining windows ({path})")
    return digest


def capture_case(case: Case, directory: Path, images: dict[str, Path], options: argparse.Namespace,
                 evidence: dict) -> tuple[dict, list]:
    window_size = options.window_size
    stride = options.query_stride
    expected_build = {key: value for key, value in evidence.items() if key != "replay_sha256"}
    population_required = window_size is not None or stride > 1 or expected_build.get("capture_coverage") == trace.COVERAGE_KIND
    parts = []
    expected_windows = 1
    reference = None
    queries = 0
    digest = trace.FNV_OFFSET
    recorded_outcomes = [0] * len(trace.ORACLE_OUTCOMES)
    for index in range(options.max_windows if window_size else 1):
        start = index * window_size + 1 if window_size else 1
        limit = window_size or 0
        relative = Path(f"window-{index + 1:03d}") if window_size else Path(".")
        part_dir = directory / relative
        capture = trace.capture(Path(case.root), images["baseline"], images["instrumented"], part_dir,
                                timeout=options.timeout, memory_mib=options.memory_mib, require_queries=True,
                                query_start=start, query_stride=stride, query_limit=limit)
        trace.require(capture["status"] == "complete", "capture did not complete")
        trace.require(capture["build"] == expected_build, "capture tools differ from the corpus build")
        trace.require(capture["checker_exit"] == case.expected_exit,
                      f"unexpected checker exit {capture['checker_exit']} (expected {case.expected_exit})")
        saved = capture["trace"]
        stats = capture.get("population")
        trace.require(stats is not None or not population_required, "capture population evidence is missing")
        population = {key: stats[key] for key in POPULATION_FIELDS} if stats is not None else None
        if reference is None:
            reference = (capture["source_closure"], capture["runs"], population)
            if window_size:
                expected_windows = (population["queries"] + window_size - 1) // window_size
                trace.require(expected_windows <= options.max_windows,
                              f"{population['queries']} queries need {expected_windows} windows; "
                              f"--max-windows is {options.max_windows}")
        else:
            trace.require(capture["source_closure"] == reference[0], "source closure changed between windows")
            trace.require(capture["runs"] == reference[1], "checker output changed between windows")
            trace.require(population == reference[2], "query population changed between windows")

        part_queries = saved["query_count"]
        if window_size:
            trace.require((stats["start"], stats["stride"], stats["limit"]) == (queries + 1, 1, window_size)
                          and stats["recorded"] == part_queries == min(window_size, population["queries"] - queries),
                          f"window gap or excess at query {queries + 1}")
            # A window's digest starts from the offset basis. Continue from the prior window instead.
            digest = extend_outcome_digest(part_dir / saved["path"], case.root, saved["trace_sha256"], digest)
            recorded_outcomes = [total + count for total, count in zip(recorded_outcomes, stats["recorded_outcomes"], strict=True)]
        part = replay_part(part_dir, images["replay"], saved, options)
        parts.append({"directory": relative.as_posix(), "start": start, "stride": stride, "limit": limit,
                      "outcome_digest": saved["outcome_digest"], **part})
        queries += part_queries
        if len(parts) == expected_windows:
            break

    closure, _, population = reference
    if window_size:
        trace.require(queries == population["queries"] and recorded_outcomes == population["outcomes"],
                      "joined window counts differ from the query population")
        trace.require(f"{digest:016x}" == population["digest"], "joined window oracle digest differs from the query population")
    result = {
        "status": "verified",
        "checker_exit": case.expected_exit,
        "closure_sha256": closure["sha256"],
        "source_files": len(closure["files"]),
        "queries": queries,
        "coverage_kind": "sample" if stride > 1 else "census",
        "population_queries": population["queries"] if population is not None else queries,
        "population": ({**population, "outcomes": dict(zip(trace.ORACLE_OUTCOMES, population["outcomes"], strict=True))}
                       if population is not None else None),
        "oracle": {key: sum(part["coverage"]["oracle"][key] for part in parts) for key in trace.OUTCOMES},
        "candidate": {key: sum(part["coverage"]["candidate"][key] for part in parts) for key in CANDIDATE_OUTCOMES},
        "parts": parts,
    }
    if len(parts) == 1:
        result.update((key, parts[0][key]) for key in ("trace_sha256", "wire_sha256"))
    return result, closure["files"]


def run(options: argparse.Namespace, cases: list[Case]) -> bool:
    images, evidence = build_images(options.tools)
    output = options.out.resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest = output / "corpus.json"
    sources: dict[str, dict] = {}
    report = {
        "kind": "ouro.conversion-corpus.v2" if options.window_size or options.query_stride > 1 else "ouro.conversion-corpus.v1",
        "status": "running", "build": evidence,
        "order": [case.root for case in cases], "roots": [],
        "selection": {"window_size": options.window_size, "query_stride": options.query_stride,
                      "max_windows": options.max_windows if options.window_size else None},
    }
    write_json_atomic(manifest, report)
    for case in cases:
        relative = Path("roots") / case.root
        row = {"root": case.root, "expected_exit": case.expected_exit, "cohort": case.cohort,
               "directory": relative.as_posix()}
        try:
            result, files = capture_case(case, output / relative, images, options, evidence)
            for file in files:
                name = file["path"]
                trace.require(sources.get(name, file) == file, f"source changed between roots ({name})")
            sources.update((file["path"], file) for file in files)
            row.update(result)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            row.update(status="failed", error=str(error))
        report["roots"].append(row)
        write_json_atomic(manifest, report)
        print(f"{row['status']} {case.root} {row.get('error', row.get('queries', 0))}", flush=True)

    try:
        trace.require(build_images(options.tools)[1] == evidence, "conversion tools changed during capture")
        archive = output / "sources.zip"
        report["sources"] = {"path": archive.name, "files": len(sources), "sha256": write_sources(archive, sources)}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        report["error"] = str(error)
    verified = [row for row in report["roots"] if row["status"] == "verified"]
    report["verified_totals"] = {
        "roots": len(verified), "queries": sum(row["queries"] for row in verified),
        "coverage_kind": "sample" if options.query_stride > 1 else "census",
        "population_queries": sum(row["population_queries"] for row in verified),
        "oracle": {key: sum(row["oracle"][key] for row in verified) for key in trace.OUTCOMES},
        "candidate": {key: sum(row["candidate"][key] for row in verified) for key in CANDIDATE_OUTCOMES},
    }
    complete = len(verified) == len(cases) and "error" not in report
    report["status"] = "verified" if complete else "failed"
    write_json_atomic(manifest, report)
    return complete


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, required=True, help="directory with the three built tools and receipt")
    parser.add_argument("--out", type=Path, required=True, help="new directory for the corpus and raw reports")
    parser.add_argument("--root", action="append", choices=[case.root for case in CASES],
                        help="select a root, repeat for more (default: development and holdout roots)")
    parser.add_argument("--timeout", type=trace.positive_int, default=180, help="seconds per checker process")
    parser.add_argument("--memory-mib", type=trace.positive_int, default=3072, help="checker memory limit")
    parser.add_argument("--replay-timeout", type=trace.positive_int, default=120, help="seconds per replay process")
    parser.add_argument("--replay-memory-mib", type=trace.positive_int, default=1024, help="replay memory limit")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--window-size", type=trace.positive_int, help="record at most this many queries per census window")
    selection.add_argument("--query-stride", type=trace.positive_int, default=1, help="record every Kth query, starting at query 1")
    parser.add_argument("--max-windows", type=trace.positive_int,
                        help=f"maximum windows per root (default {DEFAULT_MAX_WINDOWS}, cap {MAX_WINDOWS})")
    options = parser.parse_args(argv)
    if options.root and len(options.root) != len(set(options.root)):
        parser.error("each root may be selected once")
    if options.replay_timeout > 300 or not 32 <= options.replay_memory_mib <= 1024:
        parser.error("replay requires a timeout up to 300 seconds and 32 to 1024 MiB")
    if options.max_windows is not None and options.window_size is None:
        parser.error("--max-windows requires --window-size")
    if options.max_windows is not None and options.max_windows > MAX_WINDOWS:
        parser.error(f"--max-windows must be at most {MAX_WINDOWS}")
    if options.window_size is not None and options.window_size > trace.MAX_QUERIES:
        parser.error(f"--window-size must be at most {trace.MAX_QUERIES}")
    if options.query_stride > trace.MAX_ORDINAL:
        parser.error(f"--query-stride must be at most {trace.MAX_ORDINAL}")
    options.max_windows = options.max_windows or DEFAULT_MAX_WINDOWS
    cases = ([case for case in CASES if case.root in options.root] if options.root else
             [case for case in CASES if case.cohort != "scale"])
    try:
        return 0 if run(options, cases) else 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"conversion corpus {options.out}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
