#!/usr/bin/env python3

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import conversion_trace as trace
from conversion_trace_selftest import jsonl, synthetic_records
from redundant_work_support import run_bounded


PROBE = """
import json
from pathlib import Path
import sys

cwd, files, option, root, *units = sys.argv[1:]
expected = json.loads(files)
assert Path.cwd().samefile(cwd)
assert option == '--snapshot' and list(expected) == units and units[-1] == root
assert {path.as_posix(): path.read_bytes().hex()
        for path in Path('.').rglob('*') if path.is_file()} == expected
sys.stdout.buffer.write(b'CHECK_OK\\n')
"""

SAMPLE_CODES = (0, 1, 2, 3, 0)
POPULATION_CODES = (16, 0, 0, 1, 2, 2, 1, 3, 4, 0, 4, 5)
SELECTION = (2, 2, 5)


def oracle_digest(codes):
    value = 0xCBF29CE484222325
    for code in codes:
        value = ((value ^ code) * 0x100000001B3) % (1 << 64)
    return f"{value:016x}"


def coverage_stats(full, recorded, selection, declarations=1):
    start, stride, limit = selection
    return {
        "kind": trace.COVERAGE_KIND,
        "start": start, "stride": stride, "limit": limit,
        "queries": len(full), "recorded": len(recorded), "declarations": declarations,
        "outcomes": [full.count(code) for code in range(17)], "digest": oracle_digest(full),
        "recorded_outcomes": [recorded.count(code) for code in range(17)], "recorded_digest": oracle_digest(recorded),
    }


class CaptureTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.work = Path(resources.enter_context(TemporaryDirectory(prefix="ouro-conversion-capture-test-"))).resolve()
        self.repo = self.work / "repo"
        self.output = self.work / "output"
        self.root = "src/main.ouro"
        self.imported = "lib/types.ouro"
        self.sources = {
            self.imported: b"-- Dependency with CRLF\r\n",
            self.root: b'import r#"../lib\\types.ouro"#;\r\n-- Root with CRLF\r\n',
        }
        for name, data in self.sources.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.repo / "unused.ouro").write_bytes(b"-- Outside the import closure\n")
        self.baseline = self.work / "baseline"
        self.instrumented = self.work / "instrumented"
        for binary in (self.baseline, self.instrumented):
            binary.touch()
        self.build_evidence = {"fixture": True}
        resources.enter_context(patch.object(trace, "ROOT", self.repo))
        resources.enter_context(patch.object(trace, "build_provenance", return_value=self.build_evidence))

    def capture(self, output=None, **options):
        return trace.capture(Path(self.root), self.baseline, self.instrumented, output or self.output, **options)

    def report(self, output=None):
        return json.loads(((output or self.output) / "report.json").read_text(encoding="utf-8"))

    def assert_snapshot_removed(self, output=None):
        self.assertFalse(any((output or self.output).glob(".source-*")))

    def fixture_records(self):
        rows = synthetic_records()
        rows[0][2] = self.root.encode().hex()
        return rows

    def capture_fixture(self, rows, stats, *, selection=SELECTION, output=None, refused=False):
        self.build_evidence["capture_coverage"] = trace.COVERAGE_KIND

        def run(argv, _cwd, *, env, **_options):
            if argv[0] == str(self.instrumented):
                self.assertEqual(tuple(env[name] for name in trace.QUERY_ENV), tuple(map(str, selection)))
                if rows is not None:
                    Path(env[trace.TRACE_ENV]).write_bytes(jsonl(rows))
                if stats is not None:
                    Path(env[trace.COVERAGE_ENV]).write_bytes(json.dumps(stats).encode("ascii"))
            else:
                self.assertEqual(env, {})
            if refused:
                return {"status": "failed", "returncode": 1, "output_truncated": False, "stdout": b"",
                        "stderr": f"conversion trace: {self.root}: compiler rejected code=41 detail=15\n".encode()}
            return {"status": "ok", "returncode": 0, "output_truncated": False, "stdout": b"CHECK_OK\n", "stderr": b""}

        with patch.object(trace, "run_bounded", side_effect=run):
            return self.capture(output, query_start=selection[0], query_stride=selection[1], query_limit=selection[2])

    def test_pair_reads_the_same_private_files_from_its_working_directory(self):
        directories = []

        def run(argv, cwd, **options):
            directories.append(cwd)
            self.assertTrue(cwd.is_relative_to(self.output))
            self.assertNotEqual(cwd, self.repo)
            expected = json.dumps({path: data.hex() for path, data in self.sources.items()})
            result = run_bounded([sys.executable, "-c", PROBE, str(cwd), expected, *argv[1:]], cwd, **options)
            trace_name = options["env"].get(trace.TRACE_ENV)
            if trace_name is not None:
                records = [[trace.TRACE_KIND, 1, self.root.encode().hex()], ["complete", 0, 0]]
                Path(trace_name).write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in records))
            return result

        with patch.object(trace, "run_bounded", side_effect=run):
            report = self.capture()

        self.assertEqual(len(directories), 2)
        self.assertEqual(directories[0], directories[1])
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["checker_exit"], 0)
        self.assertEqual(report["source_closure"]["files"], [
            {"path": path, "bytes": len(data), "sha256": trace.sha256_bytes(data)}
            for path, data in self.sources.items()
        ])
        self.assert_snapshot_removed()

    @unittest.skipUnless(os.name == "posix", "uses a POSIX symbolic link")
    def test_root_symlink_keeps_its_lexical_import_directory(self):
        self.root = "a/main.ouro"
        for directory in (self.repo / "a", self.repo / "b"):
            directory.mkdir()
        (self.repo / self.root).symlink_to("../b/main.ouro")
        (self.repo / "b/main.ouro").write_bytes(b'import "types.ouro";\n')
        (self.repo / "a/types.ouro").write_bytes(b"-- expected dependency\n")
        (self.repo / "b/types.ouro").write_bytes(b"-- unused symlink target neighbor\n")

        def run(argv, cwd, *, env, **_options):
            self.assertEqual(argv[1:], ["--snapshot", self.root, "a/types.ouro", self.root])
            self.assertEqual((cwd / "a/types.ouro").read_bytes(), b"-- expected dependency\n")
            self.assertEqual((cwd / self.root).read_bytes(), b'import "types.ouro";\n')
            self.assertFalse((cwd / "b").exists())
            if env:
                rows = [[trace.TRACE_KIND, 1, self.root.encode().hex()], ["complete", 0, 0]]
                Path(env[trace.TRACE_ENV]).write_bytes(jsonl(rows))
            return {"status": "ok", "returncode": 0, "output_truncated": False, "stdout": b"CHECK_OK\n", "stderr": b""}

        self.assertEqual(trace.source_root_name(self.repo / self.root), self.root)
        with patch.object(trace, "run_bounded", side_effect=run):
            report = self.capture()
        self.assertEqual([row["path"] for row in report["source_closure"]["files"]], ["a/types.ouro", self.root])

    def test_owner_ordinal_cannot_change_mode_or_item(self):
        rows = self.fixture_records()
        queries = [row for row in rows if row[0] == "query"]
        ordinal, _mode, item = queries[1][2]
        queries[1][2] = [ordinal, rows[1][1], item]
        path = self.work / "conflicting-owners.jsonl"
        path.write_bytes(jsonl(rows))

        with self.assertRaisesRegex(ValueError, "conflicting declaration owner for ordinal 1"):
            list(trace.iter_trace(path))

    def test_sample_reports_complete_population_and_selected_oracle_results(self):
        stats = coverage_stats(POPULATION_CODES, SAMPLE_CODES, SELECTION, declarations=8)
        report = self.capture_fixture(self.fixture_records(), stats)

        self.assertEqual(report["population"], stats)
        self.assertEqual(report["population"]["queries"], 12)
        self.assertEqual(report["trace"]["query_count"], 5)
        self.assertEqual(report["trace"]["outcome_digest"], stats["recorded_digest"])
        self.assertEqual(report["trace"]["declaration_coverage"]["total_invocations"], 8)

    def test_changed_malformed_reason_invalidates_coverage(self):
        rows = self.fixture_records()
        malformed = next(row[-1] for row in rows if row[:2] == ["query", 4])
        rows[malformed][4] = [rows[2][1]]
        stats = coverage_stats(POPULATION_CODES, SAMPLE_CODES, SELECTION)

        with self.assertRaisesRegex(ValueError, "recorded oracle outcomes differ from the trace"):
            self.capture_fixture(rows, stats)

    def test_coverage_refuses_truncated_range_false_denominator_and_wrong_digest(self):
        for label, selection, replacement, diagnostic in (
            ("truncated", (2, 2, 0), {}, "differs from the requested sample"),
            ("denominator", SELECTION, {"queries": 13}, "invalid capture coverage outcomes totals"),
            ("declarations", SELECTION, {"declarations": 0}, "observed declaration owners exceed"),
            ("digest", SELECTION, {"recorded_digest": "0" * 16}, "recorded oracle digest differs"),
        ):
            with self.subTest(label=label):
                stats = coverage_stats(POPULATION_CODES, SAMPLE_CODES, selection)
                stats.update(replacement)
                with self.assertRaisesRegex(ValueError, diagnostic):
                    self.capture_fixture(self.fixture_records(), stats, selection=selection, output=self.work / label)

    def test_full_capture_checks_full_digest_independently(self):
        selection = trace.DEFAULT_SELECTION
        stats = coverage_stats(SAMPLE_CODES, SAMPLE_CODES, selection)
        stats["digest"] = "0" * 16
        with self.assertRaisesRegex(ValueError, "full capture oracle digest differs"):
            self.capture_fixture(self.fixture_records(), stats, selection=selection)

    def test_zero_query_refusal_requires_trace_and_coverage(self):
        stats = coverage_stats((), (), trace.DEFAULT_SELECTION, declarations=0)
        empty_trace = [[trace.TRACE_KIND, 1, self.root.encode().hex()], ["complete", 0, 0]]
        invalid_digest = {**stats, "recorded_digest": "0" * 16}
        for label, rows, evidence, diagnostic in (
            ("missing-coverage", empty_trace, None, "missing or invalid capture coverage sidecar"),
            ("missing-trace", None, stats, "required trace file is absent"),
            ("invalid-digest", empty_trace, invalid_digest, "recorded oracle digest differs"),
        ):
            with self.subTest(label=label):
                with self.assertRaisesRegex(ValueError, diagnostic):
                    self.capture_fixture(rows, evidence, selection=trace.DEFAULT_SELECTION,
                                         output=self.work / label, refused=True)

        report = self.capture_fixture(empty_trace, stats, selection=trace.DEFAULT_SELECTION, refused=True)
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["checker_exit"], 1)
        self.assertEqual(report["population"], stats)
        self.assertEqual(report["trace"]["declaration_coverage"]["total_invocations"], 0)

    def test_invalid_selection_and_legacy_sampling_never_start_a_checker(self):
        with patch.object(trace, "run_bounded") as launch:
            for name, value in (("query_start", 0), ("query_stride", 1 << 64), ("query_limit", False)):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "must be an integer"):
                    self.capture(**{name: value})
            with self.assertRaisesRegex(ValueError, "query sampling requires capture coverage"):
                self.capture(query_stride=2)

        launch.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_original_change_preserves_staged_bytes_and_fails_capture(self):
        def run(_argv, cwd, **_options):
            (self.repo / self.imported).write_bytes(b"-- Modified after staging\n")
            self.assertEqual((cwd / self.imported).read_bytes(), self.sources[self.imported])
            return {"status": "ok", "returncode": 0, "output_truncated": False, "stdout": "CHECK_OK\n", "stderr": ""}

        with patch.object(trace, "run_bounded", side_effect=run) as launch:
            with self.assertRaisesRegex(ValueError, "source closure changed during the baseline check"):
                self.capture()

        launch.assert_called_once()
        self.assertEqual(self.report()["status"], "failed")
        self.assert_snapshot_removed()

    def test_snapshot_failure_is_distinct_from_a_compiler_refusal(self):
        prefix = f"conversion trace: {self.root}: "
        for final, compiler_refusal in ((prefix + "snapshot unit list differs from collected paths", False),
                                        (prefix + "compiler rejected code=41 detail=15", True)):
            with self.subTest(final=final):
                result = {"status": "failed", "returncode": 1, "output_truncated": False, "stdout": "",
                          "stderr": "input: type mismatch\n" + final + "\n"}
                record = trace.record_run(self.work, "fixture", result)
                if compiler_refusal:
                    self.assertEqual(trace.verify_run("fixture", result, record, root=self.root)[0], 1)
                else:
                    with self.assertRaisesRegex(ValueError, "outside a compiler refusal"):
                        trace.verify_run("fixture", result, record, root=self.root)

    def test_refusal_retains_diagnostic_line_endings(self):
        trailer = f"conversion trace: {self.root}: compiler rejected code=41 detail=15\n".encode()
        def result(separator):
            return {"status": "failed", "returncode": 1, "output_truncated": False, "stdout": b"",
                    "stderr": b"type mismatch" + separator + trailer}

        with patch.object(trace, "run_bounded", side_effect=[result(b"\n"), result(b"\r\n")]):
            with self.assertRaisesRegex(ValueError, "output or exit differs"):
                self.capture()
        self.assertNotEqual((self.output / "baseline.stderr").read_bytes(),
                            (self.output / "instrumented.stderr").read_bytes())

    def test_checker_launch_failure_removes_private_files(self):
        result = {"status": "unavailable", "returncode": None, "output_truncated": False,
                  "stdout": "", "stderr": "process could not start"}
        with patch.object(trace, "run_bounded", return_value=result) as launch:
            with self.assertRaisesRegex(ValueError, "baseline checker has no exit code"):
                self.capture()

        launch.assert_called_once()
        self.assertEqual(self.report()["runs"]["baseline"]["status"], "unavailable")
        self.assert_snapshot_removed()

    def test_invalid_imports_never_start_a_checker(self):
        invalid = ("../../outside.ouro", "/absolute.ouro", "C:/drive.ouro", "../lib/missing.ouro")
        with patch.object(trace, "run_bounded") as launch:
            for index, spelling in enumerate(invalid):
                with self.subTest(spelling=spelling):
                    (self.repo / self.root).write_bytes(f'import "{spelling}";\n'.encode())
                    output = self.work / f"invalid-{index}"
                    with self.assertRaisesRegex(ValueError, "outside the snapshot|missing lib/missing.ouro"):
                        self.capture(output)
                    self.assertEqual(self.report(output)["status"], "failed")
                    self.assert_snapshot_removed(output)

        launch.assert_not_called()

    def test_snapshot_limits_never_start_a_checker(self):
        with patch.object(trace, "run_bounded") as launch:
            for limit, value in (("MAX_SOURCE_FILES", 1), ("MAX_SOURCE_BYTES", len(self.sources[self.root]))):
                with self.subTest(limit=limit), patch.object(trace, limit, value):
                    output = self.work / limit
                    with self.assertRaisesRegex(ValueError, "source closure.*budget exceeded"):
                        self.capture(output)
                    self.assert_snapshot_removed(output)

        launch.assert_not_called()


class SnapshotReaderTests(unittest.TestCase):
    checker: Path | None = None

    def test_checker_reads_only_paths_in_snapshot_list(self):
        if self.checker is None:
            self.skipTest("requires a built conversion trace checker")
        with TemporaryDirectory(prefix="ouro-snapshot-reader-test-") as temporary:
            cwd = Path(temporary)
            (cwd / "root.ouro").write_bytes(b'import "values.ouro";\ndef selected : SourceType := SourceValue;\n')
            (cwd / "values.ouro").write_bytes(b"inductive SourceType : Type := | SourceValue : SourceType;\n")
            command = [str(self.checker), "--snapshot", "root.ouro"]
            accepted = run_bounded([*command, "values.ouro", "root.ouro"], cwd, memory_mib=1024, capture_bytes=True)
            rejected = run_bounded([*command, "root.ouro"], cwd, memory_mib=1024, capture_bytes=True)

        self.assertEqual((accepted["status"], accepted["returncode"], accepted["stdout"], accepted["stderr"]),
                         ("ok", 0, b"CHECK_OK\n", b""))
        self.assertEqual((rejected["status"], rejected["returncode"], rejected["stdout"]), ("failed", 1, b""))
        self.assertIn(b"filesystem snapshot path check failed: values.ouro", rejected["stderr"])


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check trace capture and optionally exercise a built snapshot reader.")
    parser.add_argument("--checker", type=Path, help="built conversion trace checker")
    parser.add_argument("-v", "--verbose", action="store_true")
    options = parser.parse_args(argv)
    loader = unittest.defaultTestLoader
    suite = loader.loadTestsFromTestCase(CaptureTests)
    if options.checker is not None:
        SnapshotReaderTests.checker = options.checker.resolve(strict=True)
        suite.addTests(loader.loadTestsFromTestCase(SnapshotReaderTests))
    return 0 if unittest.TextTestRunner(verbosity=2 if options.verbose else 1).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
