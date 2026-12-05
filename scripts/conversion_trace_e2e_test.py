#!/usr/bin/env python3

from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import conversion_trace_e2e as e2e
from ourosmith.limits import RunBytesResult
from repo_support import hash_json, sha256_bytes


def statistics(mode, *, clocked=False):
    return {
        "kind": "ouro.conversion-engine-stats.v1", "mode": mode, "queries": 9,
        "reference_calls": 3 if mode == "hybrid" else 9,
        "candidate": [0, 0, 0, 0] if mode == "reference" else [4, 2, 2, 1],
        "outcomes": [4, 2, 1, 1, *([0] * 12), 1], "digest": "0011223344556677",
        "timing_ns": [1200, 0 if mode == "reference" else 500] if clocked else None,
    }


def save_stats(path, row):
    path.write_bytes(json.dumps(row).encode("ascii") + b"\n")


class E2eTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.work = Path(resources.enter_context(TemporaryDirectory(prefix="ouro-conversion-e2e-test-"))).resolve()
        self.repo = self.work / "repo"
        self.root = "src/main.ouro"
        self.sources = {
            "lib/types.ouro": b"-- Dependency with CRLF\r\n",
            self.root: b'import r#"../lib\\types.ouro"#;\r\n-- Root with CRLF\r\n',
        }
        for name, data in self.sources.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.repo / "unused.ouro").write_bytes(b"-- Outside the import closure\n")
        self.output = self.work / "out"
        self.baseline = self.work / "baseline"
        self.instrumented = self.work / "instrumented"
        inputs = {"entry": e2e.trace.ENTRY, "compiler_sha256": "1" * 64, "cc_sha256": "2" * 64}
        self.receipt = self.work / e2e.trace.BUILD_RECEIPT
        self.receipt.write_text(json.dumps({
            "kind": "ouro.conversion-trace-build.v1", "status": "pass", "inputs": inputs,
            "inputs_sha256": hash_json(inputs), "emitted_sha256": "3" * 64,
            "binaries": {
                "baseline": {"path": self.baseline.name, "sha256": sha256_bytes(b"baseline"),
                             "generated_sha256": "3" * 64},
                "instrumented": {"path": self.instrumented.name, "sha256": sha256_bytes(b"instrumented"),
                                 "generated_sha256": "4" * 64},
            },
        }), encoding="ascii")
        self.baseline.write_bytes(b"baseline")
        self.instrumented.write_bytes(b"instrumented")
        self.calls = []
        self.verdict = (0, b"CHECK_OK\n", b"")
        self.rewrite = None
        resources.enter_context(patch.object(e2e.trace, "ROOT", self.repo))
        resources.enter_context(patch.dict(os.environ, {
            "OURO_CONVERSION_ENGINE": "wrong", "OURO_CONVERSION_STATS": "wrong",
            "OURO_CONVERSION_TRACE": "wrong", "OURO_CONVERSION_TRACE_ROOT": "wrong",
            "OURO_CONVERSION_TIMING": "wrong",
        }))

    def checker(self, argv, *, cwd, env, timeout_s, memory_mb):
        self.assertTrue(cwd.is_relative_to(self.output))
        self.assertEqual({path.relative_to(cwd).as_posix(): path.read_bytes()
                          for path in cwd.rglob("*") if path.is_file()}, self.sources)
        self.assertEqual((timeout_s, memory_mb), (3.5, 96))
        self.assertNotIn("OURO_CONVERSION_TRACE", env)
        self.assertNotIn("OURO_CONVERSION_TRACE_ROOT", env)
        mode = env.get("OURO_CONVERSION_ENGINE", "baseline")
        self.assertEqual(argv[0], str(self.baseline if mode == "baseline" else self.instrumented))
        guarded = argv[1] == "--snapshot"
        self.assertEqual(argv[1:], ["--snapshot", self.root, *self.sources] if guarded else [self.root])
        clocked = "OURO_CONVERSION_TIMING" in env
        path = None
        if mode == "baseline":
            self.assertNotIn("OURO_CONVERSION_ENGINE", env)
            self.assertNotIn("OURO_CONVERSION_STATS", env)
            self.assertFalse(clocked)
        else:
            self.assertFalse(guarded)
            self.assertEqual(env.get("OURO_CONVERSION_TIMING"), "1" if clocked else None)
            path = Path(env["OURO_CONVERSION_STATS"])
            self.assertEqual(path.parent, self.output)
            self.assertFalse(path.exists())
            save_stats(path, statistics(mode, clocked=clocked))
        self.calls.append((mode, guarded, clocked, cwd))
        code, stdout, stderr = self.verdict
        elapsed = 2 if len(self.calls) <= 5 else len(self.calls) / 1000
        result = RunBytesResult("ok", code, stdout, stderr, elapsed, 0.0, argv)
        return result if self.rewrite is None else self.rewrite(result, cwd, path)

    def measure(self, samples=6):
        with patch.object(e2e, "run_limited_bytes", side_effect=self.checker):
            return e2e.measure(Path(self.root), self.baseline, self.instrumented, self.output,
                               samples=samples, timeout=3.5, memory_mib=96)

    def report(self):
        self.assertFalse(any(self.output.glob(".source-*")))
        return json.loads((self.output / "report.json").read_text(encoding="utf-8"))

    def test_matched_runs_use_one_snapshot_and_diagnostic_times_stay_separate(self):
        report = self.measure()
        self.assertEqual(report, self.report())
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["checker_exit"], 0)
        self.assertEqual((self.output / "baseline.stdout").read_bytes(), b"CHECK_OK\n")
        self.assertEqual(report["build"]["compiler_sha256"], "1" * 64)
        self.assertEqual(report["build"]["binaries"]["instrumented"]["sha256"], sha256_bytes(b"instrumented"))
        files = [{"path": name, "bytes": len(data), "sha256": sha256_bytes(data)} for name, data in self.sources.items()]
        self.assertEqual(report["source_closure"], {"files": files, "sha256": hash_json(files)})
        self.assertEqual(len({cwd for _, _, _, cwd in self.calls}), 1)
        self.assertEqual([call[:3] for call in self.calls[:5]], [
            ("baseline", False, False), ("baseline", True, False), ("verify", False, False),
            ("reference", False, True), ("verify", False, True),
        ])
        orders = [sample["order"] for sample in report["samples"]]
        self.assertEqual(len({tuple(order) for order in orders}), 6)
        self.assertEqual([order.index("reference") < order.index("hybrid") for order in orders], [True, False] * 3)
        for position in range(3):
            self.assertCountEqual([order[position] for order in orders[:3]], ["baseline", "reference", "hybrid"])
        self.assertEqual([call[:3] for call in self.calls[5:]],
                         [(mode, False, False) for order in orders for mode in order])
        for index, sample in enumerate(report["samples"], 1):
            self.assertEqual(sample["index"], index)
            self.assertEqual(sample["wall_ns"], {mode: (3 * index + 3 + offset) * 1_000_000
                                                for offset, mode in enumerate(sample["order"])})
        self.assertEqual(report["median_wall_ns"],
                         {"baseline": 15_500_000, "reference": 14_000_000, "hybrid": 14_000_000})
        self.assertEqual(report["paired_hybrid_delta_ns"]["reference"],
                         {"median": 0.0, "min": -2_000_000, "max": 2_000_000, "faster_rounds": 3})
        self.assertEqual(report["runs"]["diagnostic-reference"]["stats"]["timing_ns"], [1200, 0])
        self.assertEqual(report["runs"]["diagnostic-verify"]["stats"]["timing_ns"], [1200, 500])
        for run in report["runs"].values():
            if run["mode"] != "baseline" and run.get("wall_ns"):
                self.assertIsNone(run["stats"]["timing_ns"])
        self.assertNotIn("wall_ns", report["runs"]["diagnostic-reference"])
        self.assertNotIn("wall_ns", report["runs"]["diagnostic-verify"])
        self.assertEqual(report["runs"]["diagnostic-reference"]["diagnostic_wall_ns"], 2_000_000_000)
        self.assertEqual(report["coverage"], {
            "queries": 9, "candidate": {"equal": 4, "unequal": 2, "unsupported": 2, "exhausted": 1},
            "candidate_decisions_verified": 6, "hybrid_fallbacks": 3, "hybrid_fallback_rate": 1 / 3,
            "outcomes": dict(zip(e2e.OUTCOMES, statistics("verify")["outcomes"])),
            "outcome_digest": "0011223344556677",
        })

    def test_compiler_refusal_keeps_full_diagnostics(self):
        self.verdict = (1, b"", (f"lib/types.ouro: type mismatch\nconversion trace: {self.root}: "
                                 "compiler rejected code=41 detail=15\n").encode("utf-8"))
        report = self.measure(samples=1)
        self.assertEqual(report["checker_exit"], 1)
        self.assertEqual((self.output / "baseline.stderr").read_bytes(), self.verdict[2])
        self.assertEqual(report["coverage"]["queries"], 9)

    def test_guarded_output_must_match_exactly(self):
        self.verdict = (1, b"", (f"file: an error\nconversion trace: {self.root}: "
                                 "compiler rejected code=41 detail=15\n").encode("utf-8"))

        def rewrite(result, _cwd, _path):
            if len(self.calls) == 2:
                return replace(result, stderr=result.stderr.replace(b"an error", b"another error"))
            return result

        self.rewrite = rewrite
        with self.assertRaisesRegex(ValueError, "snapshot.*stderr differs from baseline"):
            self.measure()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.report()["error"]["phase"], "snapshot")

    def test_exit_one_from_collection_is_not_a_compiler_refusal(self):
        self.verdict = (1, b"", f"conversion trace: {self.root}: could not read input\n".encode("utf-8"))
        with self.assertRaisesRegex(ValueError, "failed outside a compiler refusal"):
            self.measure()
        self.assertEqual(self.report()["status"], "failed")

    def test_run_failures_and_oversized_output_are_reported(self):
        original_output = self.output
        cases = (
            ({"status": "timeout", "returncode": 1}, "timeout"),
            ({"status": "memory", "returncode": 1}, "memory"),
            ({"status": "spawn-error", "returncode": None}, "spawn-error"),
            ({"returncode": 125}, "engine failed"),
            ({"stdout": b"x" * (e2e.trace.MAX_LOG_BYTES + 1)}, "output exceeds"),
        )
        for index, (changes, reason) in enumerate(cases):
            with self.subTest(reason=reason):
                self.output = original_output.with_name(f"out-{index}")
                self.rewrite = lambda result, *_: replace(result, **changes)
                with self.assertRaisesRegex(ValueError, reason):
                    self.measure()
                report = self.report()
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["error"]["phase"], "baseline")
                self.assertNotIn("median_wall_ns", report)
                self.assertNotIn("coverage", report)

    def test_every_timed_hybrid_requires_the_verified_digest(self):
        def rewrite(result, _cwd, path):
            if path is not None and path.name == "sample-02-hybrid.stats.json":
                save_stats(path, {**statistics("hybrid"), "digest": "0011223344556678"})
            return result

        self.rewrite = rewrite
        with self.assertRaisesRegex(ValueError, "sample-02-hybrid.*digest differs"):
            self.measure()
        report = self.report()
        self.assertEqual(len(report["samples"]), 1)
        self.assertEqual(report["error"]["phase"], "sample-02-hybrid")
        self.assertNotIn("median_wall_ns", report)

    def test_zero_and_missing_statistics_cannot_complete(self):
        def rewrite(result, _cwd, path):
            if path is not None:
                if missing:
                    path.unlink()
                else:
                    save_stats(path, {**statistics("verify"), "queries": 0, "reference_calls": 0,
                                      "candidate": [0] * 4, "outcomes": [0] * 17,
                                      "digest": "cbf29ce484222325"})
            return result

        self.rewrite = rewrite
        for missing, reason in ((False, "zero conversion queries"), (True, "missing engine statistics")):
            with self.subTest(missing=missing):
                self.output = self.work / f"out-missing-{missing}"
                self.calls.clear()
                with self.assertRaisesRegex(ValueError, reason):
                    self.measure()
                report = self.report()
                self.assertEqual(report["error"]["phase"], "verify")
                self.assertNotIn("coverage", report)
                self.assertEqual(report["samples"], [])

    def test_binary_must_match_receipt_before_any_process_starts(self):
        self.instrumented.write_bytes(b"wrong binary")
        with self.assertRaisesRegex(ValueError, "instrumented binary differs from its build receipt"):
            self.measure()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.report()["error"]["phase"], "build provenance")

    def test_existing_output_directory_is_preserved(self):
        self.output.mkdir()
        sentinel = self.output / "report.json"
        sentinel.write_bytes(b"previous report")
        with self.assertRaises(FileExistsError):
            self.measure()
        self.assertEqual(sentinel.read_bytes(), b"previous report")
        self.assertEqual(self.calls, [])

    def test_source_changes_are_detected_before_a_complete_report(self):
        def rewrite(result, _cwd, _path):
            if len(self.calls) == 8:
                (self.repo / self.root).write_bytes(b"-- Modified after copying\n")
            return result

        self.rewrite = rewrite
        with self.assertRaisesRegex(ValueError, "source closure changed during the checks"):
            self.measure(samples=1)
        self.assertEqual(self.report()["error"]["phase"], "input recheck")

    def test_statistics_parser_rejects_bad_schema_arithmetic_and_timing(self):
        path = self.work / "stats.json"
        good = statistics("hybrid")
        cases = (
            ({"kind": "wrong"}, "kind"),
            ({"mode": "verify"}, "mode"),
            ({"queries": True}, "counters"),
            ({"queries": 2**64}, "counters"),
            ({"candidate": [4, 2, 3]}, "counters"),
            ({"outcomes": [4, 2, 1, 1, 1]}, "counters"),
            ({"candidate": [4, 2, 2, 0]}, "do not match engine mode"),
            ({"reference_calls": 2}, "do not match engine mode and fallbacks"),
            ({"candidate": [5, 1, 2, 1]}, "decisions exceed"),
            ({"outcomes": [0] * 17}, "do not sum to queries"),
            ({"digest": "001122334455AABB"}, "invalid outcome digest"),
            ({"timing_ns": [1200, 500]}, "unexpected per-call timing"),
        )
        for changes, reason in cases:
            with self.subTest(changes=changes):
                save_stats(path, {**good, **changes})
                with self.assertRaisesRegex(ValueError, reason):
                    e2e.engine_stats(path, "hybrid", clocked=False)
        save_stats(path, {**statistics("reference", clocked=True), "timing_ns": [1000, 10]})
        with self.assertRaisesRegex(ValueError, "diagnostic timing counters"):
            e2e.engine_stats(path, "reference", clocked=True)

    def test_statistics_parser_rejects_oversized_partial_and_duplicate_receipts(self):
        path = self.work / "stats.json"
        cases = (
            (b" " * (e2e.MAX_STATS_BYTES + 1), "byte budget"),
            (json.dumps(statistics("reference")).encode("ascii"), "complete JSON line"),
            (b'{"queries":1,"queries":1}\n', "duplicate statistics field"),
        )
        for data, reason in cases:
            with self.subTest(reason=reason):
                path.write_bytes(data)
                with self.assertRaisesRegex(ValueError, reason):
                    e2e.engine_stats(path, "reference", clocked=False)


if __name__ == "__main__":
    unittest.main()
