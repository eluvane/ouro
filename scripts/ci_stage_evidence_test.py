"""Offline tests for the hosted stage-fixpoint handoff."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import ci_prepared_tools
import ci_stage_evidence as stage
from ourosmith.surface import parity
from repo_support import sha256_bytes, sha256_file, write_json_atomic


class StageEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source, self.dest = self.root / "producer", self.root / "consumer"
        self.payload = b"stage executable fixture"
        self.digest = sha256_bytes(self.payload)
        self.signature = "c" * 64
        self.compiler = {"key": "d" * 64, "receipt_sha256": "e" * 64, "binary_sha256": self.digest}
        self.env = {"GITHUB_JOB": "stage-fixpoint", stage.PLAN_ENV: "a" * 64, stage.COMPILER_ENV: "b" * 64,
                    stage.VERIFIED_COMPILER_ENV: "b" * 64, "GITHUB_ENV": str(self.root / "job.env")}
        self.enterContext(patch.dict(os.environ, self.env))
        self.workflow = {"GITHUB_RUN_ID": "7", "GITHUB_SHA": "f" * 40}
        self.attempt = 1
        self.enterContext(patch.object(stage, "workflow_origin", side_effect=lambda: (self.workflow, self.attempt)))
        self.enterContext(patch.object(stage, "compiler_origin", return_value=(self.source / "seed", self.compiler)))
        self.enterContext(patch.object(stage.stage_loop, "build_config"))
        self.enterContext(patch.object(stage.stage_loop, "stage_signature", return_value=(self.signature, {})))
        self.result = {"stages": 2, "gate": "stage_loop", "pass": True, "fixpoint": True, "frontend_eq": True,
                       "backend_eq": True, "input_signature": self.signature, "fast_path": False,
                       "artifacts": {"binary_sha256": self.digest, "frontend_sha256": "1" * 64, "backend_sha256": "2" * 64}}
        artifacts = {"driver_u.c": "1" * 64, "backend_u.c": "2" * 64}
        comparisons = [{"artifact": name, "pass": True, "reference_sha256": digest, "regenerated_sha256": digest,
                        "promotion_normalized_sha256": digest, "reference_promotion_normalized_sha256": digest}
                       for name, digest in artifacts.items()]
        self.report = {"kind": stage.REPORT_KIND, "mode": "stage-loop", "pass": True, "issues": [], "details": {
            "frontend_regeneration": {"command_rc": 0, "reference_sha256": "1" * 64, "promotion_normalized_sha256": "1" * 64,
                                      "reference_promotion_normalized_sha256": "1" * 64},
            "stage_loop": {"result": "_build/stage_loop/result.json", "command_rc": 0, "stage_loop": self.result,
                           "reference_artifact_comparisons": comparisons},
            "current_reference": {"key": self.compiler["key"], "sha256": artifacts,
                                  "evidence_sha256": {"binary": self.digest, "receipt": self.compiler["receipt_sha256"]}}}}
        write_json_atomic(self.source / stage.DRIFT, self.report)
        write_json_atomic(self.source / stage.STAGE / "result.json", self.result)
        (self.source / stage.STAGE / "ouro1_stage2").write_bytes(self.payload)
        self.relative = "_build/ci/fixpoint.zip"
        self.target = self.dest / self.relative
        self.target.parent.mkdir(parents=True)

    def cli(self, root, action, *args, expected=0):
        output, error = io.StringIO(), io.StringIO()
        with (patch.object(ci_prepared_tools, "ROOT", root), contextlib.redirect_stdout(output),
              contextlib.redirect_stderr(error)):
            status = stage.main([action, "--archive", self.relative, *args])
        self.assertEqual(status, expected, error.getvalue())
        return output.getvalue() if status == 0 else error.getvalue()

    def transfer(self):
        self.cli(self.source, "export")
        self.target.write_bytes((self.source / self.relative).read_bytes())
        os.environ["GITHUB_JOB"] = "prepared-nightly"

    def consume(self, *, digest=None, name="ci-fixpoint-7-1", expected=0):
        return self.cli(self.dest, "import", "--sha256", digest or sha256_file(self.target),
                        "--artifact", name, expected=expected)

    def test_exact_stage_roundtrip_and_partial_rerun(self):
        self.transfer()
        self.attempt = 2
        self.consume()
        self.consume()
        with patch.object(parity, "ROOT", self.dest):
            binary, digest = parity.verified_stage()
        self.assertEqual((binary.read_bytes(), digest), (self.payload, self.digest))
        self.assertEqual(Path(self.env["GITHUB_ENV"]).read_text().splitlines(),
                         ["OURO_CI_VERIFIED_STAGE_SHA256=" + sha256_file(self.target)] * 2)

    def test_changed_origin_archive_and_attempt_fail_before_install(self):
        self.transfer()
        for field, owner in (("GITHUB_SHA", self.workflow), ("GITHUB_RUN_ID", self.workflow),
                             (stage.PLAN_ENV, os.environ), (stage.COMPILER_ENV, os.environ),
                             (stage.VERIFIED_COMPILER_ENV, os.environ), ("key", self.compiler)):
            with self.subTest(field=field), patch.dict(owner, {field: "3" * 64}):
                self.consume(expected=1)
        self.consume(name="ci-fixpoint-7-2", expected=1)
        self.consume(digest="0" * 64, expected=1)
        self.assertFalse((self.dest / stage.STAGE).exists())
        self.assertFalse(Path(self.env["GITHUB_ENV"]).exists())

    def test_conflicting_stage_survives_failed_import(self):
        self.transfer()
        dest = self.dest / stage.STAGE
        dest.mkdir()
        (dest / "ouro1_stage2").write_bytes(b"prior stage")
        write_json_atomic(dest / "result.json", {"pass": False})
        self.consume(expected=1)
        self.assertEqual((dest / "ouro1_stage2").read_bytes(), b"prior stage")
        self.assertEqual(json.loads((dest / "result.json").read_bytes()), {"pass": False})
        self.assertFalse(Path(self.env["GITHUB_ENV"]).exists())

    def test_changed_stage_or_drift_blocks_export(self):
        with patch.dict(self.report["details"]["frontend_regeneration"], {"reference_sha256": "3" * 64}):
            write_json_atomic(self.source / stage.DRIFT, self.report)
            self.cli(self.source, "export", expected=1)
        for change in ({"fast_path": True}, {"pass": False}, {"input_signature": "3" * 64}, {"stages": True}):
            with self.subTest(change=change), patch.dict(self.result, change):
                write_json_atomic(self.source / stage.DRIFT, self.report)
                self.cli(self.source, "export", expected=1)
        write_json_atomic(self.source / stage.DRIFT, self.report)
        write_json_atomic(self.source / stage.STAGE / "result.json", {**self.result, "stages": 3})
        self.cli(self.source, "export", expected=1)
        write_json_atomic(self.source / stage.STAGE / "result.json", self.result)
        (self.source / stage.STAGE / "ouro1_stage2").write_bytes(b"different compiler")
        self.cli(self.source, "export", expected=1)

    def test_unexpected_member_and_changed_binary_block_even_with_new_archive_digest(self):
        self.transfer()
        with zipfile.ZipFile(self.target) as archive:
            manifest = archive.read("fixpoint.json")
        for other in ("unexpected", "compiler"):
            with self.subTest(other=other):
                with zipfile.ZipFile(self.target, "w") as archive:
                    archive.writestr("fixpoint.json", manifest)
                    archive.writestr(other, b"different compiler")
                self.consume(expected=1)
                self.assertFalse((self.dest / stage.STAGE).exists())
        with zipfile.ZipFile(self.target, "w") as archive:
            metadata = json.loads(manifest)
            metadata["attempt"] = 2
            archive.writestr("fixpoint.json", json.dumps(metadata))
            archive.writestr("compiler", self.payload)
        self.consume(name="ci-fixpoint-7-2", expected=1)


if __name__ == "__main__":
    unittest.main()
