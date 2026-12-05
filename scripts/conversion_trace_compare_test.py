"""Exercise the saved corpus verifier with small trace and archive fixtures."""

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile, ZipInfo

import conversion_trace as trace
import conversion_trace_compare as compare
import conversion_trace_replay as replay
from repo_support import hash_json, read_json_object, sha256_bytes, sha256_file, write_json_atomic


CASE = next(case for case in compare.CASES if case.expected_exit == 1)
SOURCE = b"-- corpus fixture\n"


def trace_rows(levels):
    rows = [[trace.TRACE_KIND, 1, CASE.root.encode().hex()]]

    def node(tag, size, payload):
        index = len(rows)
        rows.append(["node", index, tag, size, payload])
        return index

    zero = node(0, 0, [])
    fuel = node(trace.NAT, 64, None)
    environment = node(0, 2, [zero, zero])
    equal = node(0, 1, [zero])
    operands = {level: node(1, 1, [node(trace.NAT, level, None)]) for level in sorted(set(levels))}
    trailer = ["complete", len(rows) - 1, len(levels)]
    rows.extend(["query", index, None, fuel, environment, operands[level], operands[level], equal]
                for index, level in enumerate(levels, 1))
    return [*rows, trailer]


def outcome_digest(count):
    digest = trace.FNV_OFFSET
    for _ in range(count):
        digest = (digest * trace.FNV_PRIME) & trace.MAX_ORDINAL
    return f"{digest:016x}"


def write_part(directory, levels, build, closure, stderr, selection, total, legacy):
    directory.mkdir(parents=True)
    path = directory / "trace.jsonl"
    path.write_bytes("".join(json.dumps(row) + "\n" for row in trace_rows(levels)).encode())
    summary = trace.analyze_trace(path, expected_root=CASE.root)
    with TemporaryDirectory() as work:
        encoded = replay.encode_trace(path, Path(work) / "wire")
    queries = len(levels)
    output = "".join(f"Q {index} 0 0\n" for index in range(1, queries + 1))
    output += f"DONE {encoded.nodes} {queries} {queries} 0 0 0\n"
    coverage, _counts = replay.verification(output, encoded)
    identity = {key: getattr(encoded, key) for key in ("trace_sha256", "wire_sha256")}
    write_json_atomic(directory / "replay.json", {
        "trace": str(path), "root_hex": encoded.root_hex, "nodes": encoded.nodes,
        "wire_bytes": encoded.wire_bytes, "coverage": coverage, **identity,
    })
    result = {"status": "failed", "returncode": 1, "output_truncated": False, "stdout": b"", "stderr": stderr}
    limits = {"require_queries": True}
    report = {"kind": trace.REPORT_KIND, "status": "complete", "root": CASE.root, "checker_exit": 1,
              "source_closure": closure, "build": build, "limits": limits,
              "runs": {mode: trace.record_run(directory, mode, result) for mode in compare.IMAGE_FIELDS},
              "trace": {"path": path.name, **summary}}
    if legacy:
        del report["trace"]["outcome_digest"]
    else:
        limits.update(zip(("query_start", "query_stride", "query_limit"), selection, strict=True))
        stats = {"kind": trace.COVERAGE_KIND, "queries": total, "recorded": queries, "declarations": 0,
                 "digest": outcome_digest(total), "recorded_digest": outcome_digest(queries),
                 "outcomes": [total, *([0] * (len(trace.ORACLE_OUTCOMES) - 1))],
                 "recorded_outcomes": [queries, *([0] * (len(trace.ORACLE_OUTCOMES) - 1))],
                 **dict(zip(compare.SELECTION_FIELDS, selection, strict=True))}
        write_json_atomic(directory / trace.COVERAGE_FILE, stats)
        report["population"] = stats
        report["trace"]["declaration_coverage"]["total_invocations"] = 0
    write_json_atomic(directory / "report.json", report)
    return {**identity, "outcome_digest": summary["outcome_digest"], "coverage": coverage}


def write_corpus(directory, *, levels=(0, 1), window=None, stride=1, windows_paths=False, modern=False):
    legacy = window is None and stride == 1 and not modern
    original = "C:/removed/build" if windows_paths else "/removed/build"
    build = {key: ("5" if windows_paths and key == "cc_sha256" else "1") * 64 for key in compare.BUILD_DIGESTS}
    build.update(entry=trace.ENTRY, receipt=f"{original}/conversion-trace-build.json", binaries={
        "baseline": {"path": f"{original}/baseline", "sha256": "3" * 64, "generated_sha256": "1" * 64},
        "instrumented": {"path": f"{original}/instrumented", "sha256": "4" * 64, "generated_sha256": "2" * 64},
    })
    if not legacy:
        build["capture_coverage"] = trace.COVERAGE_KIND
    files = [{"path": CASE.root, "bytes": len(SOURCE), "sha256": sha256_bytes(SOURCE)}]
    closure = {"files": files, "sha256": hash_json(files)}
    stderr = f"conversion trace: {CASE.root}: compiler rejected code=41 detail=15".encode()
    stderr += b"\r\n" if windows_paths else b"\n"
    location = f"roots/{CASE.root}"
    root = directory / location
    selected = levels[::stride]
    parts = []
    for index in range(0, len(selected), window or len(selected)):
        label = f"window-{len(parts) + 1:03d}" if window else "."
        selection = (index + 1, stride, window or 0)
        part = write_part(root / label, selected[index:index + (window or len(selected))],
                          {key: value for key, value in build.items() if key != "replay_sha256"},
                          closure, stderr, selection, len(levels), legacy)
        parts.append({"directory": label, **dict(zip(compare.SELECTION_FIELDS, selection, strict=True)), **part})
    recorded = Counter(equal=len(selected))
    totals = {"queries": len(selected), "oracle": trace.counts(recorded, trace.OUTCOMES),
              "candidate": trace.counts(recorded, replay.CANDIDATE_OUTCOMES)}
    row = {"root": CASE.root, "directory": location, "status": "verified", "cohort": CASE.cohort,
           "checker_exit": 1, "expected_exit": 1, "closure_sha256": closure["sha256"], "source_files": 1, **totals}
    if len(parts) == 1:
        row.update((key, parts[0][key]) for key in ("trace_sha256", "wire_sha256"))
    manifest = {"kind": compare.CORPUS_KINDS[1 if window or stride > 1 else 0], "status": "verified", "build": build,
                "roots": [row], "order": [CASE.root], "verified_totals": {"roots": 1, **totals}}
    if not legacy:
        counts = {"coverage_kind": "sample" if stride > 1 else "census", "population_queries": len(levels)}
        row.update(parts=parts, population={"queries": len(levels), "declarations": 0,
                                           "outcomes": trace.counts(Counter(equal=len(levels)), trace.ORACLE_OUTCOMES),
                                           "digest": outcome_digest(len(levels))}, **counts)
        manifest["verified_totals"].update(counts)
        manifest["selection"] = {"window_size": window, "query_stride": stride, "max_windows": 4 if window else None}
    archive_path = directory / "sources.zip"
    with ZipFile(archive_path, "x") as archive:
        archive.writestr(ZipInfo(CASE.root), SOURCE)
    manifest["sources"] = {"files": 1, "path": archive_path.name, "sha256": sha256_file(archive_path)}
    write_json_atomic(directory / "corpus.json", manifest)
    return root


class CorpusComparisonTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="ouro-conversion-compare-test-")
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.left = self.work / "left"
        self.right = self.work / "right"

    def report(self, *paths):
        output = StringIO()
        errors = StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = compare.main([str(path) for path in paths])
        return code, json.loads(output.getvalue()) if output.getvalue() else None, errors.getvalue()

    def test_compare_after_relocation_with_expected_platform_differences(self):
        original = self.work / "original"
        write_corpus(original)
        original.rename(self.left)
        write_corpus(self.right, windows_paths=True, modern=True)
        code, report, _ = self.report(self.left, self.right)
        self.assertEqual(code, 0)
        result = report["comparison"]
        self.assertTrue(result["roots"][CASE.root]["trace_and_wire_sha256_equal"])
        self.assertTrue(result["roots"][CASE.root]["stderr_only_line_endings_differ"])
        self.assertIn("cc_sha256", result["build_metadata_differences"]["digests"])

    def test_different_query_order_fails_even_with_identical_outcomes(self):
        write_corpus(self.left)
        write_corpus(self.right, levels=(1, 0))
        code, report, _ = self.report(self.left, self.right)
        self.assertEqual(code, 1)
        row = report["comparison"]["roots"][CASE.root]
        self.assertTrue(row["query_profile_sha256_equal"])
        self.assertFalse(row["trace_and_wire_sha256_equal"])

    def test_windowed_census_and_missing_part(self):
        write_corpus(self.left)
        root = write_corpus(self.right, window=1)
        code, report, _ = self.report(self.left, self.right)
        self.assertEqual(code, 0)
        row = report["comparison"]["roots"][CASE.root]
        self.assertFalse(row["same_strategy"])
        self.assertIsNone(row["trace_and_wire_sha256_equal"])
        self.assertTrue(row["query_profile_sha256_equal"])
        (root / "window-002" / "report.json").unlink()
        code, _, error = self.report(self.right)
        self.assertEqual(code, 1)
        self.assertIn("window-002", error)

    def test_sample_reports_recorded_and_population_counts(self):
        write_corpus(self.left, levels=(0, 1, 2), stride=2)
        code, report, _ = self.report(self.left)
        self.assertEqual(code, 0)
        self.assertEqual(report["left"]["totals"]["queries"], 2)
        self.assertEqual(report["left"]["totals"]["population_queries"], 3)

    def test_archive_members_are_checked_against_closure_even_after_rehash(self):
        write_corpus(self.left)
        manifest_path = self.left / "corpus.json"
        archive_path = self.left / "sources.zip"
        with ZipFile(archive_path, "w") as archive:
            archive.writestr(ZipInfo(CASE.root), SOURCE.replace(b"fixture", b"changed"))
        manifest = read_json_object(manifest_path)
        manifest["sources"]["sha256"] = sha256_file(archive_path)
        write_json_atomic(manifest_path, manifest)
        code, _, error = self.report(self.left)
        self.assertEqual(code, 1)
        self.assertIn("archive member digest differs", error)

    def test_recomputed_wire_rejects_bad_replay_identity(self):
        root = write_corpus(self.left)
        path = root / "replay.json"
        report = read_json_object(path)
        report["wire_sha256"] = "0" * 64
        write_json_atomic(path, report)
        code, _, error = self.report(self.left)
        self.assertEqual(code, 1)
        self.assertIn("replay identity differs", error)


if __name__ == "__main__":
    unittest.main()
