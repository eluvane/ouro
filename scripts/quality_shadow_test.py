#!/usr/bin/env python3
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import quality_shadow


class QualityShadowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "reports" / "shadow.json"
        self.arguments = [str(self.path), "lint", "clippy"]
        self.assertEqual(0, quality_shadow.main(self.arguments))

    def observe(self, case, status, code):
        with contextlib.redirect_stderr(io.StringIO()):
            return quality_shadow.main([*self.arguments, "--case", "lsp-declarations-" + case,
                                        "--status", status, "--exit-code", str(code), "--elapsed-ms", "5"])

    def report(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_partial_and_complete(self):
        initial = self.report()
        self.assertEqual("incomplete", initial["status"])
        self.assertTrue(all(row["status"] == "not_run" for row in initial["cases"].values()))
        self.assertEqual(0, self.observe("distinct", "passed", 0))
        partial = self.report()
        self.assertEqual("incomplete", partial["status"])
        self.assertEqual(1, self.observe("distinct", "passed", 0))
        self.assertEqual(1, self.observe("ambiguous", "passed", 0))
        self.assertEqual(partial, self.report())
        self.assertEqual(0, self.observe("ambiguous", "passed", 1))
        complete = self.report()
        self.assertEqual("passed", complete["status"])
        self.assertEqual(1, complete["cases"]["lsp-declarations-ambiguous"]["actual_exit_code"])

    def test_expected_exit_with_wrong_diagnostic(self):
        self.assertEqual(0, self.observe("ambiguous", "failed", 1))
        self.assertEqual(0, self.observe("distinct", "passed", 0))
        self.assertEqual("failed", self.report()["status"])
        self.assertEqual(0, quality_shadow.main(self.arguments))
        self.assertEqual("incomplete", self.report()["status"])


if __name__ == "__main__":
    unittest.main()
