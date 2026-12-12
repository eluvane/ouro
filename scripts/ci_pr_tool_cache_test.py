"""Offline tests for pull request native tool reuse."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import ci_pr_tool_cache as cache
import ci_prepared_tools as prepared
from ci_pr_compiler_cache import Context
import native_tool_build as native
from repo_support import hash_json, sha256_bytes, sha256_file


class PullRequestToolCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root, self.runner = temporary / "checkout", temporary / "runner"
        self.root.mkdir()
        self.runner.mkdir()
        self.output = temporary / "output"
        self.output.touch()
        self.env = {"RUNNER_TEMP": str(self.runner), "GITHUB_WORKSPACE": str(self.root),
                    "GITHUB_OUTPUT": str(self.output)}
        self.enterContext(patch.dict(os.environ, self.env))
        self.ctx = Context("owner/repo", 90, 159, 20, 2)
        self.enterContext(patch.object(cache, "context", return_value=self.ctx))
        self.enterContext(patch.object(prepared, "ROOT", self.root))
        self.compiler = self.root / "_build/c/ouro1"
        self.compiler.parent.mkdir(parents=True)
        self.compiler.write_bytes(b"fixture compiler")
        self.compiler.chmod(0o755)
        self.identity = {"key": "1" * 64, "binary_sha256": sha256_file(self.compiler), "receipt_sha256": "2" * 64,
                         "host": {"platform": "linux", "machine": "x86_64", "image_os": "ubuntu26",
                                  "libc": {"name": "glibc", "version": "2.43"}}}
        self.workflow = {"GITHUB_RUN_ID": "20", "GITHUB_REPOSITORY_ID": "90", "GITHUB_SHA": "a" * 40,
                         "GITHUB_WORKFLOW_SHA": "b" * 40, "GITHUB_WORKFLOW_REF":
                         "owner/repo/.github/workflows/ouro-pr.yml@refs/pull/159/merge"}
        self.enterContext(patch.object(prepared, "compiler_origin", return_value=(self.compiler, self.identity)))
        self.enterContext(patch.object(prepared, "workflow_origin", return_value=(self.workflow, 2)))
        self.enterContext(patch("ouro_build.load_config"))
        self.inputs = {"sources": {prepared.family_tool("test")[0]: "3" * 64}, "cc_sha256": "4" * 64}
        self.enterContext(patch.object(native, "tool_inputs", return_value=(list(self.inputs["sources"]), self.inputs)))
        self.key = cache.input_key("test", self.compiler, self.identity, None)
        self.producer_host = {"image": "earlier-image", "python": "3.14", "image_os": "ubuntu26",
                              "tools": {"as": "5" * 64, "ld": "6" * 64}}
        self.previous = {"workflow": {**self.workflow, "GITHUB_RUN_ID": "10", "GITHUB_SHA": "c" * 40,
                                      "GITHUB_WORKFLOW_SHA": "d" * 40},
                         "compiler": {**self.identity, "receipt_sha256": "7" * 64}, "family": "test"}

    def seed(self, *, attempt=1, claimed_binary=None):
        entry, name = prepared.family_tool("test")
        source = self.root / "_build/previous"
        source.mkdir(exist_ok=True)
        binary = source / (name + (".exe" if os.name == "nt" else ""))
        binary.write_bytes(b"fixture executable")
        receipt = {"kind": native.KIND, "key": hash_json(self.inputs), "inputs": self.inputs, "cache": "miss",
                   "binary_sha256": claimed_binary or sha256_file(binary)}
        (source / (name + ".sources")).write_text(entry + "\n", encoding="utf-8")
        (source / (name + ".build.json")).write_text(json.dumps(receipt), encoding="utf-8")
        path = cache.cache_directory("test") / "seed.zip"
        path.parent.mkdir(exist_ok=True)
        return prepared.write_packet(path, source, prepared.payload_files(entry, name), self.previous, attempt,
                                     producer_host=self.producer_host)

    def test_republish_rechecks_binary_and_keeps_its_build_host(self):
        digest = self.seed()
        with patch.object(native, "verify_published_tool", wraps=native.verify_published_tool) as verify:
            new_digest, name = cache.republish("test", "10-1", digest, self.key)
        self.assertEqual(name, "prepared-test-20-2")
        self.assertEqual(verify.call_count, 2)
        published = cache.packet_path("test")
        self.assertEqual(sha256_file(published), new_digest)
        self.assertNotEqual(digest, new_digest)
        with zipfile.ZipFile(published) as archive:
            record = json.loads(archive.read(prepared.METADATA))
        self.assertEqual(record["producer_host"], self.producer_host)
        self.assertEqual(record["origin"], {"workflow": self.workflow, "compiler": self.identity, "family": "test"})
        self.assertEqual(record["attempt"], 2)

    def test_current_or_wrong_run_attempt_and_unverified_bytes_leave_no_packet(self):
        digest = self.seed()
        for origin, seal, key in (("9-1", digest, self.key), ("10-2", digest, self.key), ("20-2", digest, self.key),
                                  ("10-1", "f" * 64, self.key), ("10-1", digest, "0" * 64)):
            with self.subTest(origin=origin, seal=seal, key=key), patch.dict(
                    os.environ, {"PR_TOOL_KEY": key, "PR_TOOL_ORIGIN": origin, "PR_TOOL_DIGEST": seal}), \
                    redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(cache.main(["reuse", "--family", "test"]), 0)
                self.assertEqual(self.output.read_text(), "")
                self.assertFalse(cache.packet_path("test").exists())

    def test_authenticated_archive_with_wrong_binary_receipt_is_rejected(self):
        digest = self.seed(claimed_binary=sha256_bytes(b"another program"))
        with self.assertRaisesRegex(ValueError, "receipt differs"):
            cache.republish("test", "10-1", digest, self.key)
        self.assertFalse(cache.packet_path("test").exists())

    def test_key_tracks_native_inputs_and_host_abi_across_bootstrap_receipts(self):
        def key(identity):
            return cache.input_key("test", self.compiler, identity, None)

        self.assertEqual(self.key, key({**self.identity, "receipt_sha256": "8" * 64}))
        self.assertNotEqual(self.key, key({**self.identity, "key": "9" * 64}))
        self.assertNotEqual(self.key, key({**self.identity, "host": {**self.identity["host"], "machine": "arm64"}}))
        with patch.dict(self.inputs["sources"], {prepared.family_tool("test")[0]: "a" * 64}):
            self.assertNotEqual(self.key, key(self.identity))
        with patch.dict(self.inputs, {"cc_sha256": "a" * 64}):
            self.assertNotEqual(self.key, key(self.identity))

    def test_earlier_attempt_of_current_run_can_be_verified(self):
        self.previous["workflow"] = self.workflow.copy()
        digest = self.seed()
        self.assertEqual(cache.republish("test", "20-1", digest, self.key)[1], "prepared-test-20-2")

    def test_lookup_only_accepts_named_producer_and_packet(self):
        from ci_gate import workflow_field, workflow_job

        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8")
        suites = {"analyzer-drive": ("analyzer", ("quick-firewall", "prepared-collector")),
                  "lint": ("lint-fixtures", ("quick-firewall",))}
        with patch.object(cache, "restore_packet", return_value=("10-1", "8" * 64)) as download:
            for family in prepared.CACHE_FAMILIES:
                marker = f"ouro-pr-tool-v1-90-159-{family}-{self.key}"
                with self.subTest(family=family):
                    self.assertEqual(cache.restore(family, self.key), ("10-1", "8" * 64))
                    if family in suites:
                        group, lanes = suites[family]
                        job = tuple(f"{workflow_field(workflow_job(workflow, lane), 'name', 4)} ({group})"
                                    for lane in lanes)
                        job += (workflow_field(workflow_job(workflow, "prepare-" + family), "name", 4),)
                        artifact = ""
                    else:
                        job = workflow_field(workflow_job(workflow, "prepare-" + family), "name", 4)
                        artifact = f"prepared-{family}-{{run_id}}-{{attempt}}"
                    download.assert_called_with(marker, job, f"Prepared tool cache {self.key} ", family + ".zip",
                                                self.runner / ("ouro-pr-tool-" + family) / "seed.zip", artifact_name=artifact)
            download.side_effect = OSError("offline")
            with patch.dict(os.environ, {"PR_TOOL_KEY": self.key}), redirect_stderr(io.StringIO()):
                self.assertEqual(cache.main(["lookup", "--family", "test"]), 0)
            self.assertEqual(self.output.read_text(), "")

    def test_stage_reuses_dedicated_artifact_and_only_uploads_suite_packet_once(self):
        for family in ("test", "analyzer-drive", "lint"):
            with self.subTest(family=family):
                packet = cache.packet_path(family)
                packet.parent.mkdir(exist_ok=True, parents=True)
                packet.write_bytes(b"current exported packet " + family.encode())
                digest = sha256_file(packet)
                key = cache.input_key(family, self.compiler, self.identity, None)
                marker = cache.stage_marker(family, key, digest)
                if family == "test":
                    self.assertEqual(marker, self.runner / "ouro-pr-tool-test/marker.txt")
                    self.assertEqual(marker.read_text(), f"test {key} {digest}\n")
                else:
                    self.assertEqual(marker, packet)
                with self.assertRaisesRegex(ValueError, "changed"):
                    cache.stage_marker(family, key, "f" * 64)

    def test_restored_bytes_must_be_outside_checkout(self):
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root / "runner")}):
            with self.assertRaisesRegex(ValueError, "outside the checkout"):
                cache.restore("test", self.key)


if __name__ == "__main__":
    unittest.main()
