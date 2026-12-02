"""Compiler-backed positive/negative and failure tests for C discovery."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import c_redundant_work as detector
import c_static_analysis_suite as suite


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "quality/fixtures/c_static_analysis"


def completed(stderr: str, *, returncode: int = 0, status: str = "ok",
              output_truncated: bool = False) -> dict[str, object]:
    return {"status": status, "returncode": returncode, "stdout": "", "stderr": stderr,
            "output_truncated": output_truncated}


class ProtocolTests(unittest.TestCase):
    def run_with(self, result: dict[str, object]) -> dict[str, object]:
        with patch("redundant_work_support.run_bounded", return_value=result):
            return detector.analyze_source(FIXTURES / "redundant_good.c", ROOT,
                                           gcc="gcc", flags=[])

    def test_malformed_and_truncated_reports_are_incomplete(self) -> None:
        for result in (completed("not json"), completed("{}"), completed("[null]"),
                       completed("[]", status="timeout"),
                       completed("[]", output_truncated=True), completed("[]", returncode=2)):
            with self.subTest(result=result):
                report = self.run_with(result)
                self.assertEqual(report["status"], "incomplete")
                self.assertTrue(report["issues"])

    def test_missing_tool_is_not_a_pass(self) -> None:
        with patch("redundant_work_support.run_bounded") as run:
            report = detector.analyze_source(FIXTURES / "redundant_good.c", ROOT,
                                           gcc=None, flags=[])
        self.assertEqual(report["status"], "unavailable")
        run.assert_not_called()

    def test_outside_input_is_not_analyzed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "foreign.c"
            source.write_text("int value;\n", encoding="utf-8")
            with patch("redundant_work_support.run_bounded") as run:
                report = detector.analyze_source(source, ROOT, gcc="gcc", flags=[])
        self.assertEqual(report["status"], "incomplete")
        run.assert_not_called()

    def test_oversized_input_is_not_analyzed(self) -> None:
        with patch.object(detector, "MAX_SOURCE_BYTES", 4), patch("redundant_work_support.run_bounded") as run:
            report = detector.analyze_source(FIXTURES / "redundant_good.c", ROOT, gcc="gcc", flags=[])
        self.assertEqual(report["status"], "incomplete")
        run.assert_not_called()

    def test_invalid_location_cannot_become_a_finding(self) -> None:
        for locations in ([], [{"caret": {"file": "quality/fixtures/c_static_analysis/redundant_good.c", "line": 99999}}]):
            diagnostic = {"kind": "warning", "message": "duplicated if condition",
                          "option": "-Wduplicated-cond", "locations": locations}
            report = self.run_with(completed(json.dumps([diagnostic])))
            self.assertEqual(report["status"], "incomplete")
            self.assertEqual(report["findings"], [])

    def test_advisory_flags_do_not_change_strict_suite(self) -> None:
        with patch("c_static_analysis_suite.find_tool", return_value="gcc"), \
                patch("redundant_work_support.run_bounded", return_value=completed("[]")) as run:
            report = suite.analyze_redundant_work(ROOT / "runtime/module_pure_scope_selftest.c", ROOT)
        self.assertEqual(report["status"], "ok")
        command = run.call_args.args[0]
        self.assertIn("-Werror", suite.COMMON_FLAGS)
        self.assertNotIn("-Werror", command)
        self.assertIn("-DOURO_MODULE_PURE_SCOPES=1", command)
        self.assertIn("-fsyntax-only", command)
        self.assertEqual(command[command.index("-x") + 1], "c")


@unittest.skipUnless(shutil.which("gcc"), "GCC frontend is unavailable")
class CompilerTests(unittest.TestCase):
    def test_bad_fixture_reports_exact_rules_and_locations(self) -> None:
        report = suite.analyze_redundant_work(FIXTURES / "redundant_bad.c", ROOT)
        self.assertEqual(report["status"], "ok", report["issues"])
        self.assertEqual([(item["rule_id"], item["line"]) for item in report["findings"]],
                         [("OURO-RW-C-001", 5), ("OURO-RW-C-002", 12), ("OURO-RW-C-003", 20)])
        self.assertTrue(all(item["confidence"] == "HIGH CONFIDENCE" for item in report["findings"]))
        self.assertTrue(all(item["snippet"] for item in report["findings"]))
        self.assertTrue(report["findings"][0]["evidence"][1].endswith("(previously used here)."))

    def test_good_fixture_retains_effects_and_volatile_reads(self) -> None:
        report = suite.analyze_redundant_work(FIXTURES / "redundant_good.c", ROOT)
        self.assertEqual(report["status"], "ok", report["issues"])
        self.assertEqual(report["findings"], [])

    def test_syntax_error_is_recorded(self) -> None:
        report = suite.analyze_redundant_work(FIXTURES / "redundant_parse_error.c", ROOT)
        self.assertEqual(report["status"], "incomplete")
        self.assertTrue(any("parse/preprocessor error" in item["message"] for item in report["issues"]))

    def test_header_is_parsed_as_c(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = root / "redundant.h"
            header.write_text("static inline int same(int value) { return value && value; }\n", encoding="utf-8")
            report = suite.analyze_redundant_work(header, root)
        self.assertEqual(report["status"], "ok", report["issues"])
        self.assertEqual([item["rule_id"] for item in report["findings"]], ["OURO-RW-C-003"])

    def test_repeated_analysis_is_deterministic(self) -> None:
        first = suite.analyze_redundant_work(FIXTURES / "redundant_bad.c", ROOT)
        second = suite.analyze_redundant_work(FIXTURES / "redundant_bad.c", ROOT)
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
