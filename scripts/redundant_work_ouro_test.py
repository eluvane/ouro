"""Protocol/receipt tests; fake records do not stand in for native acceptance."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import redundant_work_ouro as ouro
from redundant_work_ouro import _clippy_text, _json, _parse_clippy, _parse_drive, _receipt, _unchanged
from repo_support import hash_json


class OuroAdapterTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(prefix="ouro-rw-protocol-")
        self.root = Path(self.work.name).resolve()
        self.source = self.root / "sample.ouro"
        self.source.write_text("def sample (xs : List Nat) : Nat := length Nat xs;\n", encoding="utf-8")
        self.lines = self.source.read_text().splitlines()
        self.addCleanup(self.work.cleanup)

    def result(self, stdout="", stderr="", code=0, status=None):
        return {"status": status or ("failed" if code else "ok"), "stdout": stdout,
                "stderr": stderr, "returncode": code, "output_truncated": False}

    def drive_record(self):
        return ("sample.ouro:1:1: warning[OURO-PERF004] perf/repeated-conversion: repeated conversion\n"
                "  hint: Bind it once.\n  witness: def sample: length xs twice\n")

    def drive_output(self, records=1):
        return self.drive_record() * records + f"ANALYZE_DRIVE files=1 findings={records} rejected=0 families=perf\n"

    def receipt(self, *, engine="drive"):
        entry = ouro.ENTRIES[engine]
        source = self.root / entry
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("def main : Nat := 0;\n", encoding="utf-8")
        sources = {entry: hashlib.sha256(source.read_bytes()).hexdigest()}
        binary = self.root / "_build/c" / ouro.NAMES[engine]
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b"fixture-image")
        inputs = {"kind": ouro.KIND, "entry": entry, "fuel": 100, "compiler_sha256": "a" * 64,
                  "cc": "fixture-cc", "cc_sha256": "b" * 64, "platform": sys.platform,
                  "machine": sysconfig.get_platform(), "cflags": [], "link_flags": [],
                  "environment": {key: os.environ.get(key, "") for key in ouro.ENVIRONMENT}, "sources": sources}
        data = {"kind": ouro.KIND, "cache": "hit", "inputs": inputs,
                "key": hash_json(inputs), "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}
        path = Path(str(binary) + ".build.json")
        path.write_text(json.dumps(data), encoding="utf-8")
        Path(str(binary) + ".sources").write_text(entry + "\n", encoding="utf-8")
        return binary, data, path, sources

    def clippy_row(self, **extra):
        row = {"path": "sample.ouro", "line": 1, "column": 1, "family": "performance",
               "rule_id": "OURO-CLIPPY-PERF-001", "severity": "warn",
               "title": "repeated-pure-work", "message": "Repeated registered operation.",
               "fix": "Bind the pure result once.", "witness": "Same value and effect identities.",
               "suppressed_by": None}
        row.update(extra)
        return row

    def clippy(self, rows=None):
        rows = [self.clippy_row()] if rows is None else rows
        visible = [row for row in rows if row["suppressed_by"] is None]
        blocking = sum(row["severity"] in {"deny", "fatal"} for row in visible)
        report = self.root / "_build/redundant-work/fixture.json"
        data = {"kind": "ouro.clippy-grade-firewall-report.v1", "profile": "project",
                "warn_only": False, "files_scanned": 1, "scopes": ["sample.ouro"],
                "source_root": self.root.as_posix(), "validation_issues": [], "findings": rows,
                "diagnostics_total": len(visible), "diagnostics_blocking": blocking,
                "pass": not blocking, "family_count": 1, "rule_count": 1}
        status = "FAIL" if blocking else "PASS"
        output = "".join(_clippy_text(row) for row in visible)
        output += (f"CLIPPY_GRADE_FIREWALL: {status} profile=project files=1 blocking={blocking} "
                   "rules=1 report=_build/redundant-work/fixture.json\n")
        return data, self.result(output, code=int(bool(blocking))), report

    def parse_clippy(self, data, result, report):
        return _parse_clippy(data, result, self.root, "sample.ouro", self.lines, report)

    def test_drive_preserves_rule_and_review_boundary(self):
        found = _parse_drive(self.result(self.drive_output(), code=1), self.root, "sample.ouro", self.lines)
        self.assertEqual(found[0]["rule_id"], "OURO-PERF004")
        self.assertEqual(found[0]["location_precision"], "definition-anchor")
        self.assertTrue(found[0]["review_only"])
        self.assertNotIn("safe_fix", found[0])

    def test_drive_imports_repeated_recursive_length_as_review_advice(self):
        output = ("sample.ouro:1:1: warning[OURO-PERF006] perf/repeated-tail-length: "
                  "length scans the remaining list on a path that recurs on its tail\n"
                  "  hint: Carry the remaining length as a loop parameter.\n"
                  "  witness: def sample: length of xs repeated along a recursive list path in go\n"
                  "ANALYZE_DRIVE files=1 findings=1 rejected=0 families=perf\n")
        binary = "/fixture/unused"
        state = {"status": "available", "path": binary}
        with (
            patch.object(ouro, "_unchanged", return_value=True),
            patch.object(ouro, "run_bounded", return_value=self.result(output, code=1)) as run,
        ):
            report = ouro.analyze_source(self.source, self.root, {"drive": state})
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0],
                         [binary, "--enable-redundant-work", "--include-fixtures", "--scope", "sample.ouro"])
        self.assertEqual(report["engines"]["drive"], "ok")
        found = report["findings"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["rule_id"], "OURO-PERF006")
        self.assertEqual(found[0]["category"], "traversal")
        self.assertEqual(found[0]["confidence"], "HIGH CONFIDENCE")
        self.assertTrue(found[0]["review_only"])
        self.assertNotIn("safe_fix", found[0])

    def test_drive_clean_complete(self):
        found = _parse_drive(self.result(self.drive_output(0)), self.root, "sample.ouro", self.lines)
        self.assertEqual(found, [])

    def test_drive_repeated_call_requires_profiling(self):
        output = ("sample.ouro:1:1: warning[OURO-PERF007] perf/repeated-call: "
                  "the same call with the same written arguments can run more than once on one path\n"
                  "  hint: Check inferred arguments, purity and cost before binding and reusing the result.\n"
                  "  witness: def sample: scan with the same written arguments occurs 2 times on one path\n"
                  "ANALYZE_DRIVE files=1 findings=1 rejected=0 families=perf\n")
        found, = _parse_drive(self.result(output, code=1), self.root, "sample.ouro", self.lines)
        self.assertEqual(found["rule_id"], "OURO-PERF007")
        self.assertEqual(found["category"], "recomputation")
        self.assertEqual(found["confidence"], "PROFILE REQUIRED")
        self.assertTrue(found["review_only"])
        self.assertNotIn("safe_fix", found)

    def test_drive_rejects_incomplete_or_inconsistent_protocols(self):
        for output, error, code in (
            (self.drive_record(), "", 1),
            (self.drive_output().replace("findings=1", "findings=2"), "", 1),
            (self.drive_output(), "", 0),
            (self.drive_output().replace("files=1", "files=2"), "", 1),
            (self.drive_output() + "extra\n", "", 1),
            ("noise\n" + self.drive_output(), "", 1),
            (self.drive_output(), "unexpected error\n", 1),
            (self.drive_output().replace("sample.ouro:1:1:", "other.ouro:1:1:"), "", 1),
            (self.drive_output().replace(":1:1:", ":999:1:"), "", 1),
            (self.drive_output().replace("OURO-PERF004", "OURO-PERF008"), "", 1),
            (self.drive_output(2), "", 1),
        ):
            with self.subTest(output=output, error=error, code=code), self.assertRaises(ValueError):
                _parse_drive(self.result(output, error, code), self.root, "sample.ouro", self.lines)

    def test_drive_frontend_failure_is_not_clean(self):
        result = self.result("ANALYZE_DRIVE files=1 findings=0 rejected=1 families=perf\n",
                             "sample.ouro: structured analyzer could not build the unit: parse_failed\n", 1)
        with self.assertRaisesRegex(ValueError, "frontend rejected"):
            _parse_drive(result, self.root, "sample.ouro", self.lines)

    def test_clippy_imports_review_candidate(self):
        data, result, report = self.clippy()
        found = self.parse_clippy(data, result, report)
        self.assertEqual(found[0]["rule_id"], "OURO-CLIPPY-PERF-001")
        self.assertEqual(found[0]["confidence"], "HIGH CONFIDENCE")
        self.assertTrue(found[0]["review_only"])

    def test_clippy_native_equal_root_is_absolute(self):
        data, result, report = self.clippy()
        self.assertEqual(data["source_root"], self.root.as_posix())
        self.assertEqual(len(self.parse_clippy(data, result, report)), 1)

    def test_clippy_rejects_different_absolute_source_root(self):
        data, result, report = self.clippy()
        data["source_root"] = (self.root / "other").as_posix()
        with self.assertRaisesRegex(ValueError, "source roots"):
            self.parse_clippy(data, result, report)

    def test_clippy_respects_suppression(self):
        data, result, report = self.clippy([self.clippy_row(suppressed_by="reasoned-local-directive")])
        self.assertEqual(self.parse_clippy(data, result, report), [])

    def test_clippy_frontend_failure_is_not_clean(self):
        data, result, report = self.clippy([self.clippy_row(rule_id="OURO-CLIPPY-FRONTEND-001", severity="fatal")])
        with self.assertRaisesRegex(ValueError, "frontend incomplete"):
            self.parse_clippy(data, result, report)

    def test_clippy_rejects_count_scope_and_stdout_disagreements(self):
        for key, value in (("diagnostics_total", 2), ("files_scanned", True),
                           ("validation_issues", ["broken"]), ("pass", False),
                           ("profile", "strict"), ("scopes", ["other.ouro"])):
            data, result, report = self.clippy()
            data[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.parse_clippy(data, result, report)
        data, result, report = self.clippy()
        result["stdout"] += "unreported tail\n"
        with self.assertRaises(ValueError):
            self.parse_clippy(data, result, report)

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            _json(b'{"findings":[],"findings":[]}')

    def test_current_receipt_pins_inputs(self):
        binary, _data, _path, sources = self.receipt()
        with patch.object(ouro, "_current_source_hashes", return_value=sources):
            state = _receipt(binary, self.root, ouro.ENTRIES["drive"])
        self.assertTrue(_unchanged(state))
        (self.root / ouro.ENTRIES["drive"]).write_text("def changed : Nat := 1;\n", encoding="utf-8")
        self.assertFalse(_unchanged(state))

    def test_receipt_rejects_stale_binary(self):
        binary, _data, _path, sources = self.receipt()
        binary.write_bytes(b"another-image")
        with patch.object(ouro, "_current_source_hashes", return_value=sources), self.assertRaisesRegex(ValueError, "binary hash"):
            _receipt(binary, self.root, ouro.ENTRIES["drive"])

    def test_receipt_rejects_stale_or_incomplete_closure(self):
        binary, _data, _path, sources = self.receipt()
        changed = {**sources, "extra.ouro": "c" * 64}
        with patch.object(ouro, "_current_source_hashes", return_value=changed), self.assertRaisesRegex(ValueError, "incomplete or stale"):
            _receipt(binary, self.root, ouro.ENTRIES["drive"])

    def test_receipt_requires_manifest(self):
        binary, _data, _path, _sources = self.receipt()
        Path(str(binary) + ".sources").unlink()
        with self.assertRaises(OSError):
            _receipt(binary, self.root, ouro.ENTRIES["drive"])

    def test_receipt_rejects_platform_environment_and_key_changes(self):
        for field, value in (("platform", "other-os"), ("environment", {}), ("entry", "another.ouro")):
            binary, data, path, sources = self.receipt()
            data["inputs"][field] = value
            data["key"] = hash_json(data["inputs"])
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.subTest(field=field), patch.object(ouro, "_current_source_hashes", return_value=sources), self.assertRaises(ValueError):
                _receipt(binary, self.root, ouro.ENTRIES["drive"])
        binary, data, path, _sources = self.receipt()
        data["key"] = "0" * 64
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "build key"):
            _receipt(binary, self.root, ouro.ENTRIES["drive"])

    def test_absent_tools_do_not_launch_or_build(self):
        with patch.object(ouro, "run_bounded") as run:
            states = ouro.discover_tools(self.root)
            report = ouro.analyze_source(self.source, self.root, states)
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["findings"], [])
        self.assertEqual(len(report["issues"]), 2)
        run.assert_not_called()

    def test_timeout_and_output_limit_do_not_publish_findings(self):
        state = {"status": "available", "path": "/fixture/unused"}
        for status in ("timeout", "output-limit", "invalid-encoding"):
            failure = self.result(self.drive_output(), code=1, status=status)
            with self.subTest(status=status), patch.object(ouro, "_unchanged", return_value=True), patch.object(ouro, "run_bounded", return_value=failure):
                report = ouro.analyze_source(self.source, self.root, {"drive": state})
            self.assertEqual(report["findings"], [])
            self.assertEqual(report["engines"]["drive"], "incomplete")

    def test_drive_limit_checked_before_launch(self):
        self.source.write_bytes(b" " * (ouro.MAX_DRIVE_FILE_BYTES + 1))
        state = {"status": "available", "path": "/fixture/unused"}
        with patch.object(ouro, "_unchanged", return_value=True), patch.object(ouro, "run_bounded") as run:
            report = ouro.analyze_source(self.source, self.root, {"drive": state})
        self.assertEqual(report["engines"]["drive"], "incomplete")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
