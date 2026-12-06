#!/usr/bin/env python3

from argparse import Namespace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import conversion_stock_check as stock
import conversion_trace as trace
import conversion_trace_e2e as e2e
from conversion_capture_test import coverage_stats
from repo_support import hash_json, read_json_object, sha256_bytes, write_json_atomic


class CheckedOutputTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "checked"
        self.accept = {"status": "ok", "returncode": 0, "stdout": b"CHECK_OK\n", "stderr": b"",
                       "output_truncated": False}
        self.reject = {"status": "failed", "returncode": 1, "stdout": b"", "output_truncated": False,
                       "stderr": (b"source.ouro: type mismatch\nCHECK_FAIL: front end rejected the input\n"
                                  b"ouro1: CErr tag=0 n=1\nouro1: CErr code=41 det=15\n")}

    def test_hash_covers_complete_serialized_program(self):
        for data in (b"ouro.checked-program.v1\n1 0 \n", b"ouro.checked-program.v1\n1 1 \n"):
            self.path.write_bytes(data)
            self.assertEqual(stock.checked_output(self.accept, self.path, 1024),
                             {"verdict": "accept", "checked_program_bytes": len(data),
                              "checked_program_sha256": sha256_bytes(data)})

    def test_success_needs_complete_artifact_and_bounded_output(self):
        with self.assertRaises(FileNotFoundError):
            stock.checked_output(self.accept, self.path, 1024)
        self.path.write_bytes(b"ouro.checked-program.v1\n0 0 ")
        with self.assertRaisesRegex(ValueError, "snapshot"):
            stock.checked_output(self.accept, self.path, 1024)
        with self.assertRaisesRegex(ValueError, "size or type"):
            stock.checked_output(self.accept, self.path, 4)
        with self.assertRaisesRegex(ValueError, "stock check"):
            stock.checked_output({**self.accept, "output_truncated": True}, self.path, 1024)

    def test_typed_rejection_preserves_both_numbers_and_excludes_an_artifact(self):
        for stderr in (self.reject["stderr"], self.reject["stderr"].replace(b"\n", b"\r\n")):
            self.assertEqual(stock.checked_output({**self.reject, "stderr": stderr}, self.path, 1024),
                             {"verdict": "reject", "error_code": 41, "error_detail": 15})
        self.path.touch()
        with self.assertRaisesRegex(ValueError, "outside a typed"):
            stock.checked_output(self.reject, self.path, 1024)

    def test_partial_diagnostic_and_post_check_failures_are_distinct(self):
        for stderr in (b"ouro1: checked-program output failed\nouro1: CErr code=44 det=0\n",
                       self.reject["stderr"][:-1], self.reject["stderr"] + b"more\n"):
            with self.assertRaisesRegex(ValueError, "outside a typed"):
                stock.checked_output({**self.reject, "stderr": stderr}, self.path, 1024)

    def test_bad_result_types_and_out_of_range_detail_are_rejected(self):
        self.path.write_bytes(b"ouro.checked-program.v1\n1 0 \n")
        for field, value in (("returncode", False), ("stdout", "CHECK_OK\n")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "invalid stock checker result"):
                stock.checked_output({**self.accept, field: value}, self.path, 1024)
        self.path.unlink()
        stderr = self.reject["stderr"].replace(b"det=15", f"det={trace.MAX_ORDINAL + 1}".encode())
        with self.assertRaisesRegex(ValueError, "runtime integer range"):
            stock.checked_output({**self.reject, "stderr": stderr}, self.path, 1024)


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory(prefix="ouro-stock-check-test-")
        self.addCleanup(work.cleanup)
        self.work = Path(work.name).resolve()
        self.repo = self.work / "repo"
        self.repo.mkdir()
        self.root = "fixture.ouro"
        (self.repo / self.root).write_bytes(b"\n")
        tools = self.work / "tools"
        tools.mkdir()
        self.options = Namespace(tools=tools, root=Path(self.root), out=self.work / "out", capture=None, producer=None,
                                 fuel=stock.CAPTURE_FUEL, timeout=1, memory_mib=512, artifact_mib=1)
        self.receipt = tools / stock.RECEIPT
        binaries = {}
        for mode in ("baseline", "instrumented"):
            name = f"stock-{mode}{'.exe' if os.name == 'nt' else ''}"
            (tools / name).write_bytes(mode.encode())
            binaries[mode] = {"path": name, "sha256": sha256_bytes(mode.encode())}
        self.trace_build = {"receipt_sha256": "1" * 64, "inputs_sha256": "2" * 64, "compiler_sha256": "3" * 64,
                            "cc_sha256": "4" * 64, "emitted_sha256": "5" * 64, "entry": trace.ENTRY,
                            "capture_coverage": trace.COVERAGE_KIND,
                            "binaries": {"baseline": {"generated_sha256": "5" * 64, "sha256": "6" * 64},
                                         "instrumented": {"generated_sha256": "7" * 64, "sha256": "8" * 64}}}
        inputs = {"trace_build": {"sha256": "1" * 64, "inputs_sha256": "2" * 64}}
        write_json_atomic(self.receipt, {"kind": "ouro.conversion-stock-build.v1", "status": "pass",
                                         "trace_build_sha256": "1" * 64, "inputs": inputs,
                                         "inputs_sha256": hash_json(inputs), "binaries": binaries})
        self.program = b"ouro.checked-program.v1\n1 0 \n"
        self.producer_program = self.program
        self.stock_stderr = b""
        self.calls = []

    def compare(self):
        with (patch.object(trace, "ROOT", self.repo), patch.object(trace, "run_bounded", side_effect=self.check),
              patch.object(stock, "measurement_host", return_value={"system": "test"})):
            return stock.compare(self.options)

    def check(self, args, _cwd, *, env, max_output_bytes, max_file_bytes, **_kwargs):
        self.calls.append(args)
        self.assertEqual(max_output_bytes, 2 * trace.MAX_LOG_BYTES)
        self.assertEqual(max_file_bytes, trace.MAX_TRACE_BYTES if trace.TRACE_ENV in env else 1024 * 1024)
        artifact = Path(args[args.index("--emit-checked-program") + 1])
        if not self.stock_stderr:
            artifact.write_bytes(self.producer_program if args[0] == str(self.options.producer) else self.program)
        if trace.TRACE_ENV in env:
            capture = self.options.capture.parent
            Path(env[trace.TRACE_ENV]).write_bytes((capture / "trace.jsonl").read_bytes())
            Path(env[trace.COVERAGE_ENV]).write_bytes((capture / trace.COVERAGE_FILE).read_bytes())
        if e2e.ENGINE_ENV in env:
            stats = {"kind": e2e.STATS_KIND, "mode": env[e2e.ENGINE_ENV], "queries": 0, "reference_calls": 0,
                     "candidate": [0] * len(e2e.CANDIDATE), "outcomes": [0] * len(e2e.OUTCOMES),
                     "digest": e2e.FNV_OFFSET, "timing_ns": None}
            Path(env[e2e.STATS_ENV]).write_bytes(json.dumps(stats).encode() + b"\n")
        return {"status": "failed" if self.stock_stderr else "ok", "returncode": int(bool(self.stock_stderr)),
                "stdout": b"" if self.stock_stderr else b"CHECK_OK\n", "stderr": self.stock_stderr,
                "output_truncated": False, "memory_enforced": True, "descendants_enforced": True,
                "file_size_enforced": True}

    def saved_refusal(self):
        self.options.capture = self.work / "capture" / "report.json"
        directory = self.options.capture.parent
        directory.mkdir(exist_ok=True)
        raw = directory / "trace.jsonl"
        raw.write_bytes((json.dumps([trace.TRACE_KIND, 1, self.root.encode().hex()]) + '\n["complete",0,0]\n').encode())
        summary = trace.analyze_trace(raw, expected_root=self.root)
        summary["declaration_coverage"]["total_invocations"] = 0
        coverage = coverage_stats([], [], trace.DEFAULT_SELECTION, declarations=0)
        write_json_atomic(directory / trace.COVERAGE_FILE, coverage)
        diagnostic = f"{self.root}: type mismatch\n".encode()
        tail = f"conversion trace: {self.root}: compiler rejected code=41 detail=15\n".encode()
        result = {"status": "failed", "returncode": 1, "output_truncated": False, "stdout": b"",
                  "stderr": diagnostic + tail}
        with patch.object(trace, "ROOT", self.repo):
            closure = trace.source_snapshot(self.root)
        record = {"kind": trace.REPORT_KIND, "status": "complete", "root": self.root, "source_closure": closure,
                  "build": self.trace_build, "checker_exit": 1,
                  "limits": {"query_start": 1, "query_stride": 1, "query_limit": 0},
                  "trace": {"path": raw.name, **summary}, "population": coverage,
                  "runs": {mode: trace.record_run(directory, mode, result) for mode in ("baseline", "instrumented")}}
        write_json_atomic(self.options.capture, record)
        self.stock_stderr = (diagnostic + b"CHECK_FAIL: front end rejected the input\nouro1: CErr tag=0 n=1\n"
                             b"ouro1: CErr code=41 det=15\n").replace(b"\n", b"\r\n")
        return record

    def test_malformed_stock_receipt_fails_before_launch(self):
        receipt = read_json_object(self.receipt)
        receipt["inputs"]["trace_build"] = []
        receipt["inputs_sha256"] = hash_json(receipt["inputs"])
        write_json_atomic(self.receipt, receipt)
        with self.assertRaisesRegex(ValueError, "incomplete stock build receipt"):
            self.compare()
        self.assertEqual(self.calls, [])
        self.assertEqual(read_json_object(self.options.out / "report.json")["error"]["phase"], "inputs")

    def test_saved_capture_rejects_malformed_exit_build_or_source(self):
        for case, message in (("exit", "checker exit"), ("build", "another build"), ("source", "source closure")):
            with self.subTest(case=case):
                capture = self.saved_refusal()
                self.options.out = self.work / case
                if case == "exit":
                    capture["checker_exit"] = True
                elif case == "build":
                    capture["build"] = {**capture["build"], "inputs_sha256": "0" * 64}
                else:
                    capture["source_closure"]["files"][0]["bytes"] = True
                write_json_atomic(self.options.capture, capture)
                with self.assertRaisesRegex(ValueError, message):
                    self.compare()
                self.assertEqual(read_json_object(self.options.out / "report.json")["error"]["phase"], "saved capture")
        self.assertEqual(self.calls, [])

    def test_saved_capture_uses_fixed_fuel(self):
        self.saved_refusal()
        self.options.fuel -= 1
        with self.assertRaisesRegex(ValueError, "saved frontend capture uses fuel"):
            self.compare()
        self.assertEqual(self.calls, [])

    def test_saved_refusal_matches_but_different_code_or_diagnostic_fails(self):
        self.saved_refusal()
        self.assertEqual(self.compare()["status"], "verified")
        original = self.stock_stderr
        for index, (old, new) in enumerate(((b"det=15", b"det=16"), (b"type mismatch", b"different place"))):
            with self.subTest(old=old):
                self.options.out = self.work / f"mismatch-{index}"
                self.stock_stderr = original.replace(old, new)
                with self.assertRaisesRegex(ValueError, "differ in typed refusal or diagnostic"):
                    self.compare()
                failed = read_json_object(self.options.out / "report.json")
                self.assertEqual((failed["status"], failed["error"]["phase"]), ("failed", "capture"))
                self.assertIn("trace", failed["runs"]["capture"])

    def test_distinct_optional_producer_program_mismatch_is_retained(self):
        self.options.producer = self.work / "older-producer"
        self.options.producer.write_bytes(b"older producer fixture")
        self.producer_program = self.program.replace(b"1 0", b"1 1")
        with self.assertRaisesRegex(ValueError, "checked program differs"):
            self.compare()
        report = read_json_object(self.options.out / "report.json")
        self.assertEqual((report["status"], report["error"]["phase"]), ("failed", "producer"))
        self.assertEqual((self.options.out / "producer.checked-program").read_bytes(), self.producer_program)
        self.assertNotEqual(report["runs"]["baseline"]["outcome"], report["runs"]["producer"]["outcome"])

    def test_flag_like_root_is_passed_as_a_position(self):
        self.options.root = Path("-fixture.ouro")
        (self.repo / self.options.root).write_bytes(b"\n")
        report = self.compare()
        self.assertEqual(report["root"], "-fixture.ouro")
        self.assertEqual([args[2] for args in self.calls], ["./-fixture.ouro"] * 3)


if __name__ == "__main__":
    unittest.main()
