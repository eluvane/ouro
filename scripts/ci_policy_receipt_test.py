"""Offline tests for policy coverage delegated to the host-bound gate."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ci_policy_receipt as receipt
from repo_support import sha256_file, write_json_atomic


class PolicyReceiptTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.commit = "a" * 40
        self.plan = "b" * 64
        self.enterContext(patch.object(receipt, "ROOT", self.root))
        self.enterContext(patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_SHA": self.commit,
                                                 "GITHUB_RUN_ID": "27", "GITHUB_RUN_ATTEMPT": "2",
                                                 "OURO_C_BUILD_DIR": "_build/c"}))
        self.check_commit = self.enterContext(patch.object(receipt, "checked_commit", return_value=self.commit))
        self.enterContext(patch.object(receipt, "configure_native_stack"))
        self.binary = self.root / "_build/c/ouro-repo-gate"
        self.binary.parent.mkdir(parents=True)
        self.binary.write_bytes(b"fixture policy tool")
        self.binary.chmod(0o700)
        self.lists = {
            "workflow-native": ["workflow-required-files", "workflow-dangerous-patterns", "workflow-permissions-sanity",
                                "workflow-policy-selftests", "fixture-new-policy"],
            "project-native": ["github-project-required-files", "version-baseline-parity"],
            "docs-native": ["canonical-docs", "markdown-inventory-parity"],
        }
        names = [name for checks in self.lists.values() for name in checks] + ["control-plane-inventory-consistency"]
        self.lists[receipt.PARENT_PROFILE] = names
        self.query = self.enterContext(patch.object(receipt.subprocess, "check_output", side_effect=self.listing))
        self.report = self.root / receipt.PARENT_REPORT
        self.parent_report = self.root / receipt.PARENT_DIRECTORY / "host-bound.json"
        self.parent = {"kind": "ouro.host-bound-control-plane-report.v3", "version": "3", "pass": True,
                       "validation": {"profile": receipt.PARENT_PROFILE, "status": "pass", "report": receipt.PARENT_REPORT.as_posix()}}
        write_json_atomic(self.parent_report, self.parent)
        self.native = {"kind": "ouro.repo-gate-report.v1", "version": "1", "profile": receipt.PARENT_PROFILE,
                       "execution_backend": "ouro-native-repo-gate", "execution_mode": "native", "pass": True, "issues": [],
                       "gates": [{"name": name, "blocking": True, "status": "pass", "issues": [],
                                  "metrics": [{"name": "observed", "value": name}]} for name in names]}
        write_json_atomic(self.report, self.native)
        self.digest = sha256_file(self.report)

    def listing(self, argv, *, cwd, text, timeout):
        self.assertEqual((argv[0], argv[1], argv[3:], cwd, text), (str(self.binary), "--profile", ["--list"], self.root, True))
        self.assertGreater(timeout, 0)
        return "".join(f"BLOCKING {name}\n" for name in self.lists[argv[2]])

    def cli(self, gate="github-workflow-gate", *, digest=None, source=receipt.PARENT_REPORT, expected=0, message=""):
        directory = Path(receipt.PROFILES[gate][1])
        output = self.root / directory / "repo-gate.json"
        if expected:
            write_json_atomic(output, {"pass": True})
        errors = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(errors):
            status = receipt.main(["--gate", gate, "--report", str(source), "--sha256", self.digest if digest is None else digest,
                                   "--plan-digest", self.plan, "--out", str(directory)])
        self.assertEqual(status, expected, errors.getvalue())
        self.assertIn(message, errors.getvalue())
        if expected:
            self.assertFalse(output.exists())
            return None
        return json.loads(output.read_text(encoding="utf-8"))

    def test_selected_profiles_preserve_real_rows_parity_and_provenance(self):
        for gate, (profile, _out, parity) in receipt.PROFILES.items():
            with self.subTest(gate=gate):
                result = self.cli(gate)
                expected = [row for row in self.native["gates"] if row["name"] in self.lists[profile]]
                self.assertEqual(result["gates"], expected)
                self.assertEqual(result["profile"], profile)
                self.assertIn(parity, [row["name"] for row in expected])
                self.assertEqual(result["delegated_from"], {
                    "gate": "host-bound-inventory", "profile": receipt.PARENT_PROFILE, "report": receipt.PARENT_REPORT.as_posix(),
                    "report_sha256": self.digest, "tool_sha256": sha256_file(self.binary), "plan_digest": self.plan,
                    "tested_sha": self.commit, "run_id": "27", "run_attempt": "2",
                })
        self.assertEqual(self.query.call_count, 6)
        self.check_commit.assert_called_with(self.root, self.commit)
        self.assertEqual(sha256_file(self.report), self.digest)

    def test_failed_parent_stale_or_wrong_checkout_cannot_supply_a_result(self):
        self.cli(digest="", expected=1, message="successful host-bound parent")
        with patch.object(self, "plan", ""):
            self.cli(expected=1, message="validation plan")
        self.cli(digest="0" * 64, expected=1, message="changed after")
        self.cli(source=self.parent_report, expected=1, message="in this checkout")
        write_json_atomic(self.parent_report, {**self.parent, "pass": False})
        self.cli(expected=1, message="parent did not accept")
        write_json_atomic(self.parent_report, {**self.parent, "validation": {**self.parent["validation"], "report": "elsewhere"}})
        self.cli(expected=1, message="parent did not accept")
        self.report.unlink()
        self.cli(expected=1, message="expected a regular file")
        self.query.assert_not_called()
        write_json_atomic(self.report, self.native)
        write_json_atomic(self.parent_report, self.parent)
        self.check_commit.side_effect = ValueError("checked-out commit differs from the event commit")
        self.cli(expected=1, message="checked-out commit differs")

    def test_malformed_and_partial_reports_never_publish_the_previous_success(self):
        rows = self.native["gates"]
        missing_parity = [row for row in rows if row["name"] != "workflow-policy-selftests"]
        for changes in ({"gates": missing_parity}, {"gates": rows + [rows[0]]}, {"gates": [*rows, {**rows[0], "name": "extra"}]},
                        {"profile": "workflow-native"}, {"execution_mode": "fallback"}, {"pass": False},
                        {"gates": [{**rows[0], "blocking": False}, *rows[1:]]},
                        {"gates": [{**rows[0], "status": "fail"}, *rows[1:]]}):
            with self.subTest(changes=changes):
                write_json_atomic(self.report, {**self.native, **changes})
                self.cli(digest=sha256_file(self.report), expected=1)
        self.report.write_text('{"pass":true,"pass":false}', encoding="utf-8")
        self.cli(digest=sha256_file(self.report), expected=1, message="duplicate JSON key")

    def test_native_list_must_be_complete_blocking_and_current(self):
        original = self.lists["workflow-native"]
        for names in ([], ["other-job"], original + ["other-job"], original + original,
                      [name for name in original if name != "workflow-policy-selftests"]):
            with self.subTest(names=names):
                self.lists["workflow-native"] = names
                self.cli(expected=1)
        self.lists["workflow-native"] = original
        self.query.side_effect = subprocess.CalledProcessError(1, ["ouro-repo-gate", "--list"])
        self.cli(expected=1, message="non-zero exit")

    def test_input_replacement_before_publication_is_detected(self):
        def changed(*args, **kwargs):
            listing = self.listing(*args, **kwargs)
            self.report.write_bytes(b"changed while listing")
            return listing

        self.query.side_effect = changed
        self.cli(expected=1, message="changed while listing")

        write_json_atomic(self.report, self.native)

        def replaced_binary(*args, **kwargs):
            listing = self.listing(*args, **kwargs)
            self.binary.write_bytes(b"different native policy tool")
            return listing

        self.query.side_effect = replaced_binary
        self.cli(expected=1, message="native tool changed")


if __name__ == "__main__":
    unittest.main()
