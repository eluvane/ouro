#!/usr/bin/env python3
"""Verify a saved conversion corpus and compare two verified captures offline."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipDecodeError

import conversion_trace as trace
from conversion_trace import integer, require
from conversion_trace_corpus import CASES, MAX_WINDOWS, POPULATION_FIELDS
from conversion_trace_replay import (
    CANDIDATE_OUTCOMES, MALFORMED_ORACLE_CODE, NODE_IDENTITIES, ORACLE_OUTCOMES, QUERY_PROFILE_ORACLE_OFFSET,
    QUERY_PROFILE_ROW, encode_trace, outcome_coverage, outcome_matrix,
)
from repo_support import hash_json, sha256_bytes


CORPUS_KINDS = ("ouro.conversion-corpus.v1", "ouro.conversion-corpus.v2")
REPORT_KIND = "ouro.conversion-corpus-comparison.v1"
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_BYTES = trace.MAX_SOURCE_BYTES + MAX_MANIFEST_BYTES
MAX_CORPUS_TRACE_BYTES = 4 * 1024**3
CASE_BY_ROOT = {case.root: case for case in CASES}
SELECTION_FIELDS = ("start", "stride", "limit")
IMAGE_FIELDS = ("baseline", "instrumented")
BUILD_DIGESTS = ("receipt_sha256", "inputs_sha256", "compiler_sha256", "cc_sha256", "emitted_sha256", "replay_sha256")


def local_path(directory: Path, relative: str) -> Path:
    require(trace.canonical_source_path(relative), f"invalid corpus path ({relative!r})")
    path = directory / relative
    require(path.resolve(strict=True) == path, f"linked corpus artifact ({path})")
    return path


def read_bounded(path: Path, limit: int) -> bytes:
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_size <= limit, f"invalid artifact size or type ({path})")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) == info.st_size, f"artifact changed during reading ({path})")
    return data


def read_object(path: Path, limit: int = trace.MAX_FILE_BYTES) -> dict:
    value = json.loads(read_bounded(path, limit), parse_int=trace.parse_int,
                       object_pairs_hook=trace.coverage_json_object)
    require(isinstance(value, dict), f"invalid JSON object ({path})")
    return value


def match(record: dict, expected: dict, reason: str) -> None:
    require(isinstance(record, dict) and expected.keys() <= record.keys()
            and hash_json({key: record[key] for key in expected}) == hash_json(expected), reason)


def verify_build(evidence: dict) -> None:
    require(evidence["entry"] == trace.ENTRY and isinstance(evidence["receipt"], str) and bool(evidence["receipt"])
            and all(trace.valid_digest(evidence[key]) for key in BUILD_DIGESTS),
            "invalid corpus build identifiers")
    images = evidence["binaries"]
    require(set(images) == set(IMAGE_FIELDS) and all(
        isinstance(images[name]["path"], str) and bool(images[name]["path"])
        and all(trace.valid_digest(images[name][key]) for key in ("generated_sha256", "sha256")) for name in IMAGE_FIELDS),
        "invalid corpus image identifiers")
    require(images["baseline"]["sha256"] != images["instrumented"]["sha256"]
            and images["baseline"]["generated_sha256"] == evidence["emitted_sha256"]
            and images["instrumented"]["generated_sha256"] != evidence["emitted_sha256"], "inconsistent corpus images")
    if "capture_coverage" in evidence:
        require(evidence["capture_coverage"] == trace.COVERAGE_KIND, "unknown capture coverage capability")


def checked_closure(root: str, closure: dict) -> list[dict]:
    files = closure["files"]
    require(isinstance(files, list) and 0 < len(files) <= trace.MAX_SOURCE_FILES, "invalid source closure size")
    names = [row["path"] for row in files]
    require(all(isinstance(name, str) and trace.canonical_source_path(name) for name in names)
            and len(set(names)) == len(names) and names[-1] == root, f"invalid source closure order ({root})")
    require(all(set(row) == {"path", "bytes", "sha256"} and integer(row["bytes"], 0, trace.MAX_FILE_BYTES)
                and trace.valid_digest(row["sha256"]) for row in files)
            and sum(row["bytes"] for row in files) <= trace.MAX_SOURCE_BYTES
            and closure["sha256"] == hash_json(files), f"invalid source closure digest ({root})")
    return files


def stream_identity(stream, limit: int, name: str) -> tuple[int, str]:
    total_bytes = 0
    digest = sha256()
    while data := stream.read(min(1024 * 1024, limit - total_bytes + 1)):
        total_bytes += len(data)
        require(total_bytes <= limit, f"artifact exceeds byte limit ({name})")
        digest.update(data)
    return total_bytes, digest.hexdigest()


def verify_archive(path: Path, record: dict, sources: dict[str, dict]) -> None:
    require(integer(record["files"], len(sources), len(sources))
            and len(sources) <= trace.MAX_SOURCE_FILES
            and sum(row["bytes"] for row in sources.values()) <= trace.MAX_SOURCE_BYTES,
            "source archive totals differ from the closures")
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_ARCHIVE_BYTES, "invalid source archive size or type")
    with path.open("rb") as stream:
        require(stream_identity(stream, info.st_size, str(path)) == (info.st_size, record["sha256"]),
                "source archive digest differs")
        with ZipFile(stream) as archive:
            members = archive.infolist()
            require(len(members) == len(sources) and {member.filename for member in members} == sources.keys(),
                    "source archive members differ from the closures")
            for member in members:
                row = sources[member.filename]
                mode = stat.S_IFMT(member.external_attr >> 16) if member.create_system == 3 else 0
                require(member.orig_filename == member.filename and not member.is_dir()
                        and mode in (0, stat.S_IFREG) and member.file_size == row["bytes"],
                        f"invalid source archive member ({member.filename})")
                with archive.open(member) as content:
                    require(stream_identity(content, row["bytes"], member.filename) == (row["bytes"], row["sha256"]),
                            f"source archive member digest differs ({member.filename})")
        require(trace.stat_identity(path.stat()) == trace.stat_identity(info),
                "source archive changed during verification")


def verify_runs(directory: Path, root: str, runs: dict, expected_exit: int) -> dict:
    results = []
    for mode in IMAGE_FIELDS:
        record = runs[mode]
        result = {key: record[key] for key in ("status", "returncode", "output_truncated")}
        for stream in ("stdout", "stderr"):
            row = record[stream]
            name = f"{mode}.{stream}"
            require(row["path"] == name and integer(row["bytes"], 0, trace.MAX_LOG_BYTES), f"invalid log record ({name})")
            data = read_bounded(local_path(directory, name), row["bytes"])
            require(len(data) == row["bytes"] and sha256_bytes(data) == row["sha256"], f"log differs from the report ({name})")
            result[stream] = data
        results.append(trace.verify_run(mode, result, record, root=root))
    require(results[0] == results[1] and results[0][0] == expected_exit, f"checker verdict or diagnostics differ ({root})")
    stderr = results[0][2].encode("utf-8")
    return {"stderr_sha256": sha256_bytes(stderr), "stderr_lf_sha256": sha256_bytes(stderr.replace(b"\r\n", b"\n"))}


def add_matrix(target: list[list[int]], source: list[list[int]]) -> None:
    for target_row, source_row in zip(target, source, strict=True):
        for index, count in enumerate(source_row):
            target_row[index] += count


def verify_replay_coverage(coverage: dict, profile: bytes, queries: int) -> None:
    expected = defaultdict(Counter)
    for left, right, same, code in QUERY_PROFILE_ROW.iter_unpack(profile):
        key = trace.CORE[left][0], trace.CORE[right][0], bool(same)
        expected[key][ORACLE_OUTCOMES[min(code, MALFORMED_ORACLE_CODE)]] += 1
    require(sum(sum(counts.values()) for counts in expected.values()) == queries, "invalid query profile size")
    total = outcome_matrix()
    by_identity = {name: outcome_matrix() for name in NODE_IDENTITIES}
    for row in coverage["by_constructor_pair"]:
        key = row["left"], row["right"], row["same_node"]
        require(type(key[2]) is bool and key in expected, "unexpected replay constructor group")
        matrix = [[row["by_oracle"][oracle][candidate] for candidate in CANDIDATE_OUTCOMES] for oracle in ORACLE_OUTCOMES]
        require(all(integer(value, 0, queries) for values in matrix for value in values)
                and all(not row[0] or index == 0 for index, row in enumerate(matrix))
                and all(not row[1] or index == 1 for index, row in enumerate(matrix)), "invalid replay candidate coverage")
        summary, _ = outcome_coverage(matrix)
        require(summary["oracle"] == trace.counts(expected.pop(key), ORACLE_OUTCOMES), "replay group differs from the trace")
        match(row, summary, "inconsistent replay constructor summary")
        add_matrix(total, matrix)
        add_matrix(by_identity[NODE_IDENTITIES[key[2]]], matrix)
    require(not expected, "missing replay constructor groups")
    summary, _ = outcome_coverage(total)
    summary["by_node_identity"] = {key: outcome_coverage(matrix)[0] for key, matrix in by_identity.items()}
    match(coverage, summary, "inconsistent replay totals")


def verify_part(directory: Path, case, build: dict, selection: tuple[int, int, int],
                legacy: bool, remaining_bytes: int) -> dict:
    report = read_object(local_path(directory, "report.json"))
    match(report, {"kind": trace.REPORT_KIND, "status": "complete", "root": case.root,
                   "checker_exit": case.expected_exit, "build": build}, f"invalid capture report ({directory})")
    limits = report["limits"]
    require(limits["require_queries"] is True, f"capture did not require queries ({directory})")
    if not legacy:
        match(limits, dict(zip(("query_start", "query_stride", "query_limit"), selection, strict=True)),
              f"capture limits differ from the part selection ({directory})")
    closure = report["source_closure"]
    checked_closure(case.root, closure)
    logs = verify_runs(directory, case.root, report["runs"], case.expected_exit)
    replay = read_object(local_path(directory, "replay.json"))
    path = local_path(directory, "trace.jsonl")
    size = path.stat().st_size
    require(0 < size <= min(trace.MAX_TRACE_BYTES, remaining_bytes), f"corpus trace byte budget exceeded ({path})")
    summary = trace.analyze_trace(path, expected_root=case.root)
    require(summary["query_count"] > 0, f"no queries in capture ({directory})")
    population = None
    if build.get("capture_coverage") == trace.COVERAGE_KIND:
        stats = trace.verify_capture_coverage(local_path(directory, trace.COVERAGE_FILE), selection, summary)
        match(report, {"population": stats}, f"capture population differs from the sidecar ({directory})")
        summary["declaration_coverage"]["total_invocations"] = stats["declarations"]
        population = {key: stats[key] for key in POPULATION_FIELDS}
    else:
        require(selection == trace.DEFAULT_SELECTION and "population" not in report,
                f"capture has no selection evidence ({directory})")
    saved = report["trace"]
    expected_summary = {"path": "trace.jsonl", **summary}
    if legacy and "outcome_digest" not in saved:
        del expected_summary["outcome_digest"]
    match(saved, expected_summary, f"capture summary differs from the trace ({directory})")
    with TemporaryDirectory(prefix="ouro-conversion-compare-") as temporary:
        encoded = encode_trace(path, Path(temporary) / "input.bin")
    require(path.stat().st_size == size and encoded.trace_sha256 == summary["trace_sha256"],
            f"trace changed while reconstructing the wire ({path})")
    match(replay, {key: getattr(encoded, key) for key in ("root_hex", "nodes", "trace_sha256", "wire_sha256", "wire_bytes")},
          f"replay identity differs from the trace or wire ({directory})")
    verify_replay_coverage(replay["coverage"], encoded.query_profile, encoded.queries)
    return {"trace_bytes": size, "closure": closure, "runs": report["runs"], "logs": logs, "population": population,
            "trace_sha256": encoded.trace_sha256, "wire_sha256": encoded.wire_sha256,
            "outcome_digest": summary["outcome_digest"], "coverage": replay["coverage"], "profile": encoded.query_profile}


def verify_root(directory: Path, row: dict, build: dict, strategy: dict, legacy: bool,
                remaining_bytes: int) -> tuple[dict, list[dict], int]:
    case = CASE_BY_ROOT[row["root"]]
    relative = f"roots/{case.root}"
    match(row, {"status": "verified", "cohort": case.cohort, "expected_exit": case.expected_exit,
                "checker_exit": case.expected_exit, "directory": relative}, f"invalid corpus root record ({case.root})")
    root_dir = local_path(directory, relative)
    window, stride = (strategy[key] for key in ("window_size", "query_stride"))
    plans = [row] if legacy else row["parts"]
    require(isinstance(plans, list) and 0 < len(plans) <= (strategy["max_windows"] if window else 1),
            f"invalid corpus part count ({case.root})")
    parts = []
    population = reference = None
    outcome_counts: Counter[int] = Counter()
    oracle: Counter[str] = Counter()
    candidate: Counter[str] = Counter()
    profile_hash = sha256()
    digest = trace.FNV_OFFSET
    byte_count = 0
    for index, plan in enumerate(plans):
        selection = (index * window + 1, 1, window) if window else (1, stride, 0)
        location = f"window-{index + 1:03d}" if window else "."
        selection_record = {"directory": location, **dict(zip(SELECTION_FIELDS, selection, strict=True))}
        if not legacy:
            match(plan, selection_record, f"invalid part position or selection ({case.root}, {location})")
        part_dir = local_path(root_dir, location) if window else root_dir
        part = verify_part(part_dir, case, build, selection, legacy, remaining_bytes - byte_count)
        identity = {key: part[key] for key in ("trace_sha256", "wire_sha256")}
        match(plan, identity, f"corpus trace or wire identity differs ({part_dir})")
        if not legacy:
            match(plan, {"coverage": part["coverage"], "outcome_digest": part["outcome_digest"]},
                  f"corpus part differs from capture or replay ({part_dir})")
        context = part["closure"], part["runs"], part["population"]
        if reference is None:
            reference = context
            population = part["population"]
            diagnostics = part["logs"]
        else:
            require(context == reference, f"sources, diagnostics or population differ between parts ({case.root})")
        byte_count += part["trace_bytes"]
        profile = part["profile"]
        profile_hash.update(profile)
        for code in profile[QUERY_PROFILE_ORACLE_OFFSET::QUERY_PROFILE_ROW.size]:
            outcome_counts[code] += 1
            digest = ((digest ^ code) * trace.FNV_PRIME) & trace.MAX_ORDINAL
        coverage = part["coverage"]
        oracle.update(coverage["oracle"])
        candidate.update(coverage["candidate"])
        parts.append({**selection_record, **identity, "queries": coverage["queries"]})

    closure, _, _ = reference
    queries = sum(outcome_counts.values())
    joined = {"queries": queries, "outcomes": [outcome_counts[code] for code in range(len(trace.ORACLE_OUTCOMES))],
              "digest": f"{digest:016x}"}
    if population is not None and stride == 1:
        match(population, joined, f"joined trace differs from the population ({case.root})")
    if len(parts) == 1:
        match(row, identity, f"flat trace or wire identity differs ({case.root})")
    scope = "sample" if stride > 1 else "census"
    # Older census captures recorded no declaration counter.
    census = population or {**joined, "declarations": None}
    population_summary = {**census, "outcomes": dict(zip(trace.ORACLE_OUTCOMES, census["outcomes"], strict=True))}
    summary = {"closure_sha256": closure["sha256"], "source_files": len(closure["files"]), "queries": queries,
               "oracle": trace.counts(oracle, trace.OUTCOMES), "candidate": trace.counts(candidate, CANDIDATE_OUTCOMES)}
    match(row, summary, f"corpus root totals differ ({case.root})")
    if not legacy:
        match(row, {"coverage_kind": scope, "population_queries": census["queries"],
                    "population": population_summary if population is not None else None},
              f"corpus population differs ({case.root})")
    return ({**summary, **diagnostics, "checker_exit": case.expected_exit, "coverage_kind": scope,
             "population": population_summary, "population_sidecar": population is not None,
             "query_profile_sha256": profile_hash.hexdigest(), "parts": parts}, closure["files"], byte_count)


def verify_corpus(directory: Path) -> dict:
    directory = directory.resolve(strict=True)
    manifest_path = local_path(directory, "corpus.json")
    manifest_data = read_bounded(manifest_path, MAX_MANIFEST_BYTES)
    manifest = json.loads(manifest_data, parse_int=trace.parse_int, object_pairs_hook=trace.coverage_json_object)
    require(manifest["kind"] in CORPUS_KINDS and manifest["status"] == "verified", f"incomplete corpus ({directory})")
    legacy = "selection" not in manifest
    require(not legacy or manifest["kind"] == CORPUS_KINDS[0], "missing corpus selection")
    strategy = manifest.get("selection", {"window_size": None, "query_stride": 1, "max_windows": None})
    window, stride, windows = (strategy[key] for key in ("window_size", "query_stride", "max_windows"))
    require(integer(stride, 1, trace.MAX_ORDINAL) and (
        (window is None and windows is None) or
        (integer(window, 1, trace.MAX_QUERIES) and stride == 1 and integer(windows, 1, MAX_WINDOWS))),
        "invalid corpus selection")
    order = manifest["order"]
    rows = manifest["roots"]
    require(isinstance(order, list) and 0 < len(order) <= len(CASES)
            and isinstance(rows, list) and len(rows) == len(order)
            and order == [case.root for case in CASES if case.root in order]
            and order == [row["root"] for row in rows], "invalid corpus root order")
    require(all(("parts" in row) != legacy for row in rows), "part records differ from the corpus selection scheme")
    build = manifest["build"]
    verify_build(build)
    capture_build = {key: value for key, value in build.items() if key != "replay_sha256"}
    roots = {}
    sources = {}
    byte_count = 0
    for row in rows:
        root = row["root"]
        summary, closure, size = verify_root(directory, row, capture_build, strategy, legacy,
                                             MAX_CORPUS_TRACE_BYTES - byte_count)
        roots[root] = summary
        byte_count += size
        for file in closure:
            name = file["path"]
            require(sources.setdefault(name, file) == file, f"source closures disagree ({name})")
    archive = manifest["sources"]
    require(archive["path"] == "sources.zip", "invalid source archive path")
    verify_archive(local_path(directory, archive["path"]), archive, sources)
    totals = {"roots": len(roots), "queries": sum(row["queries"] for row in roots.values())}
    for key, names in (("oracle", trace.OUTCOMES), ("candidate", CANDIDATE_OUTCOMES)):
        totals[key] = {name: sum(row[key][name] for row in roots.values()) for name in names}
    if not legacy:
        totals.update(coverage_kind="sample" if stride > 1 else "census",
                      population_queries=sum(row["population"]["queries"] for row in roots.values()))
    match(manifest["verified_totals"], totals, "invalid corpus population totals")
    return {"path": str(directory), "manifest_sha256": sha256_bytes(manifest_data), "strategy": strategy, "build": build,
            "source_archive_sha256": archive["sha256"], "roots": roots, "totals": totals}


def build_differences(left: dict, right: dict) -> dict:
    paths = ["receipt"] if left["receipt"] != right["receipt"] else []
    digests = [key for key in BUILD_DIGESTS if left[key] != right[key]]
    for image in IMAGE_FIELDS:
        a, b = left["binaries"][image], right["binaries"][image]
        if a["path"] != b["path"]:
            paths.append(f"{image}.path")
        digests.extend(f"{image}.{key}" for key in ("generated_sha256", "sha256") if a[key] != b[key])
    return {"paths": paths, "digests": digests}


def compare_corpora(left: dict, right: dict, roots: list[str] | None = None) -> dict:
    left_only = left["roots"].keys() - right["roots"].keys()
    right_only = right["roots"].keys() - left["roots"].keys()
    wanted = set(roots) if roots else left["roots"].keys() | right["roots"].keys()
    same_strategy = all(left["strategy"][key] == right["strategy"][key] for key in ("window_size", "query_stride"))
    comparisons = {}
    mismatch = False
    for root in sorted(wanted):
        a, b = left["roots"].get(root), right["roots"].get(root)
        if a is None or b is None:
            comparisons[root] = {"status": "mismatch", "differences": ["missing root"]}
            mismatch = True
            continue
        same_closure = a["closure_sha256"] == b["closure_sha256"]
        differences = []
        if not same_closure:
            differences.append("source closure")
        if a["stderr_lf_sha256"] != b["stderr_lf_sha256"]:
            differences.append("stderr diagnostics")
        if any(a["population"][key] != b["population"][key] for key in ("queries", "outcomes", "digest")):
            differences.append("oracle population")
        counts = a["population"]["declarations"], b["population"]["declarations"]
        if None not in counts and counts[0] != counts[1]:
            differences.append("declaration population")
        comparable = same_strategy and same_closure
        raw_equal = a["parts"] == b["parts"] if comparable else None
        # A profile preserves head and outcome order across window boundaries.
        profile_equal = (a["query_profile_sha256"] == b["query_profile_sha256"]
                         if comparable or (same_closure and a["coverage_kind"] == b["coverage_kind"] == "census") else None)
        if raw_equal is False or profile_equal is False:
            differences.append("ordered trace or wire")
        same_candidate = a["candidate"] == b["candidate"] if comparable else None
        if same_candidate is False:
            differences.append("replay candidate totals")
        mismatch |= bool(differences)
        comparisons[root] = {
            "status": "mismatch" if differences else "verified", "differences": differences,
            "same_closure": same_closure, "same_strategy": same_strategy,
            "trace_and_wire_sha256_equal": raw_equal, "query_profile_sha256_equal": profile_equal,
            "candidate_totals_equal": same_candidate,
            "stderr_only_line_endings_differ": (a["stderr_sha256"] != b["stderr_sha256"]
                                                and a["stderr_lf_sha256"] == b["stderr_lf_sha256"]),
        }
    return {"status": "mismatch" if mismatch else "verified", "same_strategy": same_strategy,
            "left_only_roots": sorted(left_only), "right_only_roots": sorted(right_only), "roots": comparisons,
            "source_archive_sha256_equal": left["source_archive_sha256"] == right["source_archive_sha256"],
            "build_metadata_differences": build_differences(left["build"], right["build"])}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path, help="saved corpus directory")
    parser.add_argument("right", type=Path, nargs="?", help="second saved corpus directory")
    parser.add_argument("--root", action="append", choices=list(CASE_BY_ROOT), help="limit comparison to this root")
    parser.add_argument("--out", type=Path, help="new JSON report file (default stdout)")
    args = parser.parse_args(argv)
    if args.root and args.right is None:
        parser.error("--root requires two corpora")
    try:
        left = verify_corpus(args.left)
        report = {"kind": REPORT_KIND, "status": "verified", "left": left}
        if args.right is not None:
            right = verify_corpus(args.right)
            comparison = compare_corpora(left, right, args.root)
            report.update(right=right, comparison=comparison, status=comparison["status"])
        data = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.out is None:
            sys.stdout.write(data)
        else:
            with args.out.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(data)
        return 0 if report["status"] == "verified" else 1
    except (OSError, ValueError, RuntimeError, BadZipFile, ZipDecodeError, KeyError, TypeError, AttributeError) as error:
        print(f"conversion corpus verification failed ({error})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
