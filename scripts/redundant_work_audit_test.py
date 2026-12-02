"""Audit scope, evidence, failure, and command-line acceptance tests."""
from __future__ import annotations

import copy
import hashlib
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import redundant_work_audit as audit
import redundant_work_report as reporting
from redundant_work_report import _code
from redundant_work_support import run_bounded


def finding(file="source.py", line=1, column=1, **changes):
    result = {
        "rule_id": "STRUCT_PY_TEST_EVIDENCE", "category": "traversal", "file": file,
        "line": line, "end_line": line, "column": column, "snippet": "value",
        "description": "An already available result could avoid repeated traversal.",
        "evidence": ["Fixture evidence requiring contract review."],
        "complexity_before": "O(n) traversal", "complexity_after": "O(1) access",
        "applicability": ["Input is unchanged and computation has no effects."],
        "potential_effect": "Unmeasured", "suggestion": "Reuse the available value.",
        "tests": ["Check mutation and effect ordering."], "confidence": "HIGH CONFIDENCE",
        "provenance": ["fixture-adapter"],
    }
    result.update(changes)
    return result


def unavailable_tools():
    return {name: {"status": "unavailable", "error": "test native tool unavailable", "path": None}
            for name in ("drive", "clippy")}


class EvidenceTests(unittest.TestCase):
    def test_dedup_merges_evidence_but_keeps_separate_locations(self):
        first = finding()
        duplicate = finding(evidence=["Second independent witness."], provenance=["second-adapter"])
        other_column = finding(column=8)
        other_line = finding(line=2)
        other_file = finding(file="other.py")
        original = copy.deepcopy([first, duplicate, other_column, other_line, other_file])
        rows = reporting.normalize_findings(original)
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({item["finding_id"] for item in rows}), 4)
        merged = next(item for item in rows if item["file"] == "source.py" and item["line"] == item["column"] == 1)
        self.assertEqual(set(merged["evidence"]), {first["evidence"][0], duplicate["evidence"][0]})
        self.assertEqual(merged["provenance"], ["fixture-adapter", "second-adapter"])
        self.assertEqual(original, [first, duplicate, other_column, other_line, other_file])

    def test_normalization_is_order_independent(self):
        values = [finding(column=8), finding(), finding(line=2), finding(file="other.py")]
        self.assertEqual(reporting.normalize_findings(values), reporting.normalize_findings(list(reversed(values))))

    def test_malformed_evidence_is_rejected(self):
        values = [None, {}, finding(line=True), finding(end_line=0), finding(category="unknown"),
                  finding(confidence="probably"), finding(rule_id=""), finding(file=""),
                  finding(file="../outside.py"), finding(file="/outside.py"),
                  finding(file="C:\\outside.py"), finding(file="C:/outside.py"),
                  finding(file="C:outside.py"), finding(file="a/../source.py"),
                  finding(evidence=[]), finding(provenance=[]), finding(evidence=[123]),
                  finding(column=[]), finding(column=0), finding(safe_fix=True),
                  finding(safe_fix={"start": 3, "end": 1, "expected": "", "replacement": "", "proof": "proof"})]
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                reporting.normalize_findings([value])

    def test_conflicting_same_location_is_not_silently_selected(self):
        with self.assertRaises(ValueError):
            reporting.normalize_findings([finding(), finding(description="Conflicting diagnosis.")])

    def test_duplicate_confidence_is_conservative(self):
        rows = reporting.normalize_findings([finding(confidence="PROVEN"), finding(confidence="PROFILE REQUIRED")])
        self.assertEqual(rows[0]["confidence"], "PROFILE REQUIRED")

    def test_markdown_preserves_fenced_snippets(self):
        source = "x = '```'\ny = '````'"
        escaped = _code(source, "python")
        lines = escaped.splitlines()
        self.assertTrue(lines[0].startswith("`````"))
        self.assertEqual(lines[-1], "`````")
        self.assertIn(source, escaped)


class TemporaryRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def write(self, relative, content):
        path = self.root / relative
        path.write_text(content, encoding="utf-8")
        return path

    def options(self, *extra):
        return audit.parse_args(["--root", str(self.root), *extra])

    def run_audit(self, *extra):
        with patch("redundant_work_ouro.discover_tools", return_value=unavailable_tools()):
            return audit.run(self.options(*extra))

    def test_inventory_prunes_generated_dependencies_and_symlinks(self):
        self.write("source.py", "value = 1\n")
        for relative in ("_build/generated.py", "_cache/generated.py", "vendor/vendor.py",
                         "node_modules/package/index.js", "compiler/stage0/generated.c", ".git/hooks/hook.py"):
            (self.root / relative).parent.mkdir(parents=True)
            self.write(relative, "deliberately invalid fixture input\n")
        (self.root / "other_checkout/nested").mkdir(parents=True)
        self.write("other_checkout/.git", "gitdir: metadata\n")
        self.write("other_checkout/nested/source.py", "values = [1] + [2]\n")
        alias = self.root / "alias.py"
        try:
            alias.symlink_to(self.root / "source.py")
        except OSError:
            alias = None
        files, excluded, issues = audit.inventory(self.root, [".", "source.py"], 100)
        self.assertEqual([item["file"] for item in files], ["source.py"])
        self.assertFalse(issues)
        names = {item["file"] for item in excluded}
        self.assertTrue({"_build", "_cache", "vendor", "node_modules", "compiler/stage0", ".git"}.issubset(names))
        if alias is not None:
            self.assertIn("alias.py", names)
        self.assertIn("other_checkout", names)
        files, excluded, issues = audit.inventory(self.root, ["source.py", "other_checkout/nested/source.py"], 100)
        self.assertEqual([item["file"] for item in files], ["source.py"])
        self.assertIn({"file": "other_checkout", "reason": "nested Git checkout"}, excluded)
        self.assertFalse(issues)

    def test_escaping_scope_and_inventory_limit_are_incomplete(self):
        self.write("a.py", "a = 1\n")
        self.write("b.py", "b = 1\n")
        files, _excluded, issues = audit.inventory(self.root, ["../"], 10)
        self.assertFalse(files)
        self.assertTrue(issues)
        files, _excluded, issues = audit.inventory(self.root, ["."], 1)
        self.assertLessEqual(len(files), 1)
        self.assertTrue(any("limit" in item["message"] for item in issues))

    def test_default_mode_reports_without_modifying_source(self):
        path = self.write("source.py", "values = [1] + [2, 3]\n")
        before = path.read_bytes()
        report, status = self.run_audit()
        self.assertEqual(status, 1)
        self.assertTrue(report["complete"])
        self.assertEqual(report["mode"], "report-only")
        self.assertEqual(report["summary"]["applied_fixes"], 0)
        self.assertEqual(report["summary"]["by_confidence"]["PROVEN"], 1)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(report["inventory"][0]["sha256"], hashlib.sha256(before).hexdigest())
        self.assertTrue((self.root / "_build/redundant-work/report.md").is_file())

    def test_reports_are_byte_identical_on_repeated_source_snapshot(self):
        self.write("source.py", "values = [1] + [2]\n")
        report1, status1 = self.run_audit()
        output = self.root / "_build/redundant-work"
        first = [(output / name).read_bytes() for name in ("report.json", "report.md")]
        report2, status2 = self.run_audit()
        second = [(output / name).read_bytes() for name in ("report.json", "report.md")]
        self.assertEqual((status1, report1), (status2, report2))
        self.assertEqual(first, second)

    def test_existing_markdown_temp_symlink_cannot_overwrite_source(self):
        path = self.write("source.py", "value = 1\n")
        before = path.read_bytes()
        output = self.root / "_build/redundant-work"
        output.mkdir(parents=True)
        try:
            (output / "report.md.tmp").symlink_to(path)
        except OSError as error:
            self.skipTest(f"fixture symlink unavailable: {error}")
        report, status = self.run_audit()
        self.assertEqual(status, 0)
        self.assertTrue(report["complete"])
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((output / "report.md").is_symlink())

    def test_python_parse_error_is_saved_and_returns_incomplete(self):
        self.write("broken.py", "def broken(:\n")
        report, status = self.run_audit()
        self.assertEqual(status, 2)
        self.assertFalse(report["complete"])
        self.assertEqual(report["summary"]["partial_files"], 1)
        self.assertTrue(any("SyntaxError" in item["message"] for item in report["issues"]))
        self.assertTrue((self.root / "_build/redundant-work/report.json").is_file())

    @unittest.skipUnless(shutil.which("gcc"), "GCC unavailable")
    def test_c_frontend_error_is_saved(self):
        self.write("broken.c", "int broken(void) { return unknown_value + ; }\n")
        report, status = self.run_audit()
        self.assertEqual(status, 2)
        self.assertEqual(report["summary"]["partial_files"], 1)
        self.assertTrue(any("parse/preprocessor error" in item["message"] for item in report["issues"]))

    def test_missing_native_analyzer_cannot_report_complete(self):
        self.write("source.ouro", "def value : Nat := 0;\n")
        report, status = self.run_audit()
        self.assertEqual(status, 2)
        self.assertFalse(report["complete"])
        self.assertEqual(report["summary"]["redundant_work_analyzed"], 0)
        self.assertEqual(report["summary"]["unavailable_or_skipped"], 1)

    def test_changed_source_discards_analysis_without_overwriting_writer(self):
        path = self.write("source.py", "value = 1\n")
        files, _excluded, _issues = audit.inventory(self.root, ["."], 10)

        def modified(*_args):
            path.write_text("value = 2\n", encoding="utf-8")
            return {"findings": [finding()], "status": "ok", "issues": [], "engine": "test"}

        with patch.object(audit, "analyze_one", side_effect=modified):
            findings, issues = audit.analyze_inventory(files, self.root, {}, self.options(), time.monotonic() + 3)
        self.assertEqual(findings, [])
        self.assertEqual(files[0]["status"], "partial")
        self.assertTrue(any("source changed" in item["message"] for item in issues))
        self.assertEqual(path.read_text(encoding="utf-8"), "value = 2\n")

    def test_wrong_source_location_is_not_published(self):
        self.write("source.py", "value = 1\n")
        files, _excluded, _issues = audit.inventory(self.root, ["."], 10)
        result = {"findings": [finding(file="other.py")], "issues": [], "status": "ok", "engine": "test"}
        with patch.object(audit, "analyze_one", return_value=result):
            findings, issues = audit.analyze_inventory(files, self.root, {}, self.options(), time.monotonic() + 3)
        self.assertEqual(findings, [])
        self.assertTrue(any("another source" in item["message"] for item in issues))

    def test_line_range_must_exist_in_current_source(self):
        self.write("source.py", "value = 1\n")
        for candidate in (finding(line=999), finding(end_line=2)):
            with self.subTest(candidate=candidate):
                files, _excluded, _issues = audit.inventory(self.root, ["."], 10)
                result = {"findings": [candidate], "issues": [], "status": "ok", "engine": "test"}
                with patch.object(audit, "analyze_one", return_value=result):
                    findings, issues = audit.analyze_inventory(files, self.root, {}, self.options(), time.monotonic() + 3)
                self.assertEqual(findings, [])
                self.assertEqual(files[0]["status"], "partial")
                self.assertTrue(issues)

    def test_source_and_evidence_budgets_fail_explicitly(self):
        self.write("source.py", "value = '" + "x" * 100 + "'\n")
        report, status = self.run_audit("--max-source-bytes", "32")
        self.assertEqual(status, 2)
        self.assertTrue(any("source exceeds" in item["message"] for item in report["issues"]))
        self.write("source.py", "values = [1] + [2]\n")
        report, status = self.run_audit("--max-evidence-bytes", "32")
        self.assertEqual(status, 2)
        self.assertEqual(report["findings"], [])
        self.assertTrue(any("evidence byte limit" in item["message"] for item in report["issues"]))

    def test_expired_budget_does_not_start_next_file(self):
        self.write("source.py", "value = 1\n")
        files, _excluded, _issues = audit.inventory(self.root, ["."], 10)
        with patch.object(audit, "analyze_one") as analyze:
            findings, issues = audit.analyze_inventory(files, self.root, {}, self.options(), time.monotonic() - 1)
        analyze.assert_not_called()
        self.assertEqual(findings, [])
        self.assertEqual(files[0]["status"], "skipped")
        self.assertTrue(any(item["phase"] == "budget" for item in issues))

    def test_actual_cli_reports_and_returns_expected_exit_code(self):
        self.write("source.py", "values = [1] + [2]\n")
        result = run_bounded([sys.executable, str(audit.SCRIPT), "--root", str(self.root), "--report-only"],
                             cwd=self.root, timeout_seconds=10, memory_mib=512)
        self.assertEqual(result["returncode"], 1, result["stderr"])
        self.assertIn("REDUNDANT_WORK complete=true files=1", result["stdout"])
        saved = json.loads((self.root / "_build/redundant-work/report.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["summary"]["remaining_findings"], 1)

    @unittest.skipUnless(sys.platform.startswith("linux"), "guarded file replacement currently supports Linux metadata")
    def test_actual_fix_cli_reanalyzes_and_converges(self):
        path = self.write("source.py", "values = [1] + [2]\n")
        command = [sys.executable, str(audit.SCRIPT), "--root", str(self.root), "--fix-safe"]
        result = run_bounded(command, cwd=self.root, timeout_seconds=10, memory_mib=512)
        self.assertEqual(result["returncode"], 0, result["stderr"])
        self.assertEqual(path.read_text(encoding="utf-8"), "values = [1, 2]\n")
        output = self.root / "_build/redundant-work/report.json"
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual((report["summary"]["initial_findings"], report["summary"]["remaining_findings"],
                          report["summary"]["applied_fixes"]), (1, 0, 1))
        self.assertEqual(report["inventory"][0]["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        second = run_bounded(command, cwd=self.root, timeout_seconds=10, memory_mib=512)
        self.assertEqual(second["returncode"], 0, second["stderr"])
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual((report["summary"]["initial_findings"], report["summary"]["applied_fixes"]), (0, 0))

    def test_fix_mode_preserves_intentional_test_fixtures(self):
        (self.root / "tests/fixtures").mkdir(parents=True)
        path = self.write("tests/fixtures/intentional.py", "values = [1] + [2]\n")
        original = path.read_bytes()
        report, status = self.run_audit("--fix-safe")
        self.assertEqual(status, 1)
        self.assertEqual(report["summary"]["applied_fixes"], 0)
        self.assertEqual(report["summary"]["by_role"], {"fixture": 1})
        self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
