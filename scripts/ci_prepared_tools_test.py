"""Offline tests for same-run native tool preparation and installation."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

import ci_gate
import ci_prepared_tools as prepared
import native_tool_build as native
from repo_support import hash_json, sha256_bytes, sha256_file


class PreparedToolTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env = {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "10", "GITHUB_REPOSITORY_ID": "20",
                    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "a" * 40, "GITHUB_WORKFLOW_SHA": "b" * 40,
                    "GITHUB_WORKFLOW_REF": "owner/repo/.github/workflows/ouro-pr.yml@refs/heads/main",
                    "GITHUB_ENV": str(self.root / "job-env"), "ImageOS": "ubuntu26", "ImageVersion": "20261129.15.1"}
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(patch.object(prepared, "ROOT", self.root))
        self.enterContext(patch.object(ci_gate, "ROOT", self.root))
        self.enterContext(patch("ourosmith.native.ROOT", self.root))
        self.enterContext(patch("ourosmith.native.source_inputs", side_effect=self.sources))
        self.enterContext(patch.object(native, "tool_inputs", side_effect=self.inputs))
        self.enterContext(patch.object(prepared, "configure_native_stack"))
        self.enterContext(patch("ci_plan.subprocess.check_output", return_value=(self.env["GITHUB_SHA"] + "\n") * 2))
        self.compiler = self.root / "_build/c/ouro1"
        self.compiler.parent.mkdir(parents=True)
        self.compiler.write_bytes(b"fixture compiler")
        self.compiler.chmod(0o755)
        self.identity = {"key": "c" * 64, "binary_sha256": sha256_file(self.compiler), "receipt_sha256": "d" * 64}
        self.target = {"platform": "linux", "machine": "linux-x86_64"}
        self.enterContext(patch.object(prepared.platform, "libc_ver", return_value=("glibc", "2.43")))
        self.host = {"image": self.env["ImageVersion"], "image_os": "ubuntu26", "python": "3.14.4",
                     "tools": {"as": "1" * 64, "ld": "2" * 64}}
        self.enterContext(patch.object(prepared, "host_identity", return_value=self.host))
        self.enterContext(patch.object(prepared, "compiler_origin", side_effect=lambda:
                                      (self.compiler, {**self.identity, "host": prepared.runtime_host(self.target)})))
        self.cc_sha256 = "e" * 64
        self.builder = self.enterContext(patch.object(native, "build_tool", side_effect=self.build))
        self.enterContext(patch("ouro_build.load_config"))
        self.enterContext(patch.object(ci_gate, "gates", return_value=[
            ci_gate.Gate("test", [], ("pr",), env=(("TEST_SUITE_OUT", "_build/test_suite"),)),
            ci_gate.Gate("runtime-io", [], ("pr",), env=(("RUNTIME_IO_OUT", "_build/runtime_io"),)),
            ci_gate.Gate("parity", [], ("pr",)), ci_gate.Gate("compiler-boundary", [], ("pr",)),
        ]))
        for family in prepared.FAMILIES:
            entry, _ = prepared.family_tool(family)
            path = self.root / entry
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(entry, encoding="utf-8")
        self.output = self.root / "outputs"
        self.packet = self.root / "_build/ci/prepared/test.zip"

    def sources(self, entry, **_kwargs):
        return [entry], {entry: sha256_file(self.root / entry)}

    def inputs(self, entry, compiler, fuel, _cfg, **_kwargs):
        units, sources = self.sources(entry)
        return units, {"kind": native.KIND, "entry": entry, "fuel": fuel, "compiler_sha256": sha256_file(compiler),
                       "cc": "cc fixture", "cc_sha256": self.cc_sha256, "platform": "test", "machine": "test",
                       "cflags": [], "link_flags": [], "environment": {}, "sources": sources}

    def build(self, args, **_kwargs):
        binary = Path(str(args.output) + (".exe" if os.name == "nt" else ""))
        binary.write_bytes(b"fixture tool " + args.entry.encode())
        binary.chmod(0o755)
        _, inputs = self.inputs(args.entry, self.compiler, 60000, None)
        receipt = {"kind": native.KIND, "key": hash_json(inputs), "inputs": inputs,
                   "cache": "miss", "binary_sha256": sha256_file(binary)}
        Path(str(args.output) + ".build.json").write_text(json.dumps(receipt), encoding="utf-8")
        Path(str(args.output) + ".sources").write_text(args.entry + "\n", encoding="utf-8")
        return receipt

    def cli(self, action, *options, expected=0, message=""):
        error = io.StringIO()
        with redirect_stderr(error), redirect_stdout(io.StringIO()):
            status = prepared.main([action, "--family", self.packet.stem, "--archive", str(self.packet), *options])
        self.assertEqual(status, expected, error.getvalue())
        if message:
            self.assertIn(message, error.getvalue())

    def export(self):
        self.cli("export", "--github-output", str(self.output))
        return sha256_file(self.packet)

    def consume(self, *, digest=None, gates='["test"]', **kwargs):
        self.cli("import", "--sha256", sha256_file(self.packet) if digest is None else digest,
                 "--gates-json", gates, **kwargs)

    def members(self):
        with zipfile.ZipFile(self.packet) as bundle:
            return [(info, bundle.read(info)) for info in bundle.infolist()]

    def replace_members(self, members):
        with zipfile.ZipFile(self.packet, "w") as bundle, warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Duplicate name:", category=UserWarning)
            for name, data in members:
                bundle.writestr(name, data)

    def test_composite_consumes_only_this_run_and_publishes_the_verified_family(self):
        source = Path(__file__).resolve().parents[1] / ".github/actions/prepare-tools/action.yml"
        action = source.read_text(encoding="utf-8")
        field = ci_gate.workflow_field
        outputs = field(action, "outputs", 0)
        artifact = "${{ steps.reuse.outputs.artifact || steps.bundle.outputs.artifact }}"
        self.assertEqual(field(field(outputs, "artifact", 0), "value", 0),
                         "${{ inputs.mode == 'producer' && (steps.reuse.outputs.artifact || steps.bundle.outputs.artifact) || '' }}")
        self.assertEqual(field(field(outputs, "sha256", 0), "value", 0), "${{ steps.reuse.outputs.sha256 || steps.bundle.outputs.sha256 }}")
        self.assertEqual(field(field(outputs, "cache-published", 0), "value", 0), "${{ steps.marker.outcome == 'success' }}")
        self.assertNotRegex(action, r"(?m)^\s+(?:continue-on-error|run-id|github-token|repository|restore-keys):")
        self.assertNotIn("actions/cache/", action)
        steps = re.split(r"^    - name: [^\n]*\n", action, flags=re.MULTILINE)[1:]
        mode, download, verify, inputs, lookup, reuse, build, upload, stage, marker = steps
        for step in (download, verify, upload):
            self.assertEqual(field(step, "if", 6), "${{ inputs.mode == 'producer' }}")
        self.assertIn('test "${OURO_CI_VERIFIED_COMPILER_SHA256:-}" = "$COMPILER_SHA256"', field(mode, "run", 6))
        self.assertRegex(field(download, "uses", 6), r"^actions/download-artifact@[0-9a-f]{40}(?: # .+)?$")
        self.assertEqual(field(download, "name", 8), "${{ inputs.compiler-artifact }}")
        self.assertEqual(field(download, "path", 8), "_build/ci")
        self.assertEqual(field(verify, "COMPILER_SHA256", 8), "${{ inputs.compiler-sha256 }}")
        self.assertEqual(field(verify, "run", 6),
                         'python3 scripts/ci_gate.py --compiler-artifact import --compiler-sha256 "$COMPILER_SHA256"')
        self.assertEqual(field(inputs, "if", 6),
                         "${{ github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository }}")
        self.assertEqual(field(lookup, "if", 6), "${{ steps.inputs.outputs.key != '' }}")
        self.assertEqual(field(lookup, "OURO_CACHE_READ_TOKEN", 8), "${{ github.token }}")
        self.assertEqual(action.count("${{ github.token }}"), 1)
        self.assertEqual(field(reuse, "if", 6), "${{ steps.prior.outputs.origin != '' }}")
        self.assertEqual(field(reuse, "PR_TOOL_DIGEST", 8), "${{ steps.prior.outputs.sha256 }}")
        self.assertEqual(field(reuse, "PR_TOOL_ORIGIN", 8), "${{ steps.prior.outputs.origin }}")
        for step, command in ((inputs, "key"), (lookup, "lookup"), (reuse, "reuse"), (stage, "stage")):
            self.assertEqual(field(step, "run", 6), f'python3 scripts/ci_pr_tool_cache.py {command} --family "$FAMILY"')
        self.assertEqual(field(build, "id", 6), "bundle")
        self.assertEqual(field(build, "if", 6), "${{ steps.reuse.outputs.sha256 == '' && (inputs.mode == 'producer' || "
                         "(inputs.mode == 'suite-producer' && steps.inputs.outputs.key != '')) }}")
        self.assertEqual(field(build, "FAMILY", 8), "${{ inputs.family }}")
        self.assertEqual(field(build, "run", 6).splitlines(), [
            'OURO_CACHE_DIR=$(mktemp -d "$RUNNER_TEMP/ouro-pr-tool-build.XXXXXXXX")', "export OURO_CACHE_DIR",
            'python3 scripts/ci_prepared_tools.py export --family "$FAMILY" --archive "_build/ci/prepared/$FAMILY.zip" '
            '--github-output "$GITHUB_OUTPUT"'])
        self.assertRegex(field(upload, "uses", 6), r"^actions/upload-artifact@[0-9a-f]{40}(?: # .+)?$")
        self.assertEqual(field(upload, "name", 8), artifact)
        self.assertEqual(field(upload, "path", 8), "_build/ci/prepared/${{ inputs.family }}.zip")
        self.assertEqual(field(upload, "if-no-files-found", 8), "error")
        self.assertEqual(field(stage, "if", 6), "${{ steps.inputs.outputs.key != '' && steps.bundle.outputs.sha256 != '' }}")
        self.assertEqual(field(stage, "PR_TOOL_DIGEST", 8), "${{ steps.bundle.outputs.sha256 }}")
        self.assertEqual(field(marker, "if", 6), "${{ steps.staged.outputs.path != '' }}")
        self.assertEqual(field(marker, "name", 8), "${{ steps.inputs.outputs.marker }}")
        self.assertEqual(field(marker, "path", 8), "${{ steps.staged.outputs.path }}")

    def test_only_shared_selected_families_get_producers(self):
        jobs = {"tests": ["test", "runtime-io", "compiler-boundary"], "docs": ["github-workflow-gate"]}
        self.assertEqual(prepared.prepared_families(jobs), {"test": [], "collector": [], "repo-gate": ["docs", "tests"]})
        jobs.update({"shard": ["compiler-checking-16"], "parity": ["parity"], "editor": [],
                     "analysis": ["analyze-precision"], "lint": ["lint-clippy"], "packages": ["pkg"],
                     "inventory": ["host-bound-inventory"]})
        self.assertEqual(prepared.prepared_families(jobs), {"test": ["shard", "tests"],
                         "collector": ["analysis", "lint", "packages", "parity", "shard", "tests"],
                         "repo-gate": ["docs", "inventory", "tests"]})
        with patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": "disabled"}):
            self.assertEqual(prepared.prepared_families(jobs, mode=prepared.prepared_tools_mode()),
                             {"test": [], "collector": [], "repo-gate": []})
        with patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": "typo"}), self.assertRaises(ValueError):
            prepared.prepared_tools_mode()
        with self.assertRaises(ValueError):
            prepared.prepared_families(jobs, mode="typo")

    def test_partial_retry_uses_the_producer_attempt_and_installs_each_real_consumer(self):
        digest = self.export()
        self.assertEqual(self.output.read_text().splitlines(), ["sha256=" + digest, "artifact=prepared-test-10-1"])
        with patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "2"}):
            self.consume(gates='["runtime-io","test","parity"]')
        self.assertEqual((self.root / "job-env").read_text().splitlines(),
                         [f"OURO_CI_PREPARED_TEST_SHA256={digest}", "OURO_CI_PREPARED_TEST=1"])
        entry, name = prepared.family_tool("test")
        for filename in prepared.payload_files(entry, name):
            self.assertEqual((self.root / "_build/test_suite" / filename).read_bytes(),
                             (self.root / "_build/runtime_io" / filename).read_bytes())
        self.builder.assert_called_once()

    def test_collector_and_repo_gate_use_the_compiler_directory(self):
        fingerprints = []
        for family, gate in (("collector", "parity"), ("repo-gate", "compiler-boundary")):
            with self.subTest(family=family):
                self.packet = self.packet.with_name(family + ".zip")
                digest = self.export()
                fingerprints.append(f"OURO_CI_PREPARED_{family.replace('-', '_').upper()}_SHA256={digest}")
                self.consume(gates=json.dumps([gate]))
                entry, name = prepared.family_tool(family)
                self.assertTrue(all((self.compiler.parent / filename).is_file()
                                    for filename in prepared.payload_files(entry, name)))
        self.assertEqual((self.root / "job-env").read_text().splitlines(), fingerprints)

    def test_optional_suite_packets_verify_the_whole_tool_before_enabling_consumers(self):
        def build_family(args, **_kwargs):
            entry = self.root / args.entry
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text(args.entry, encoding="utf-8")
            for companion, name in native.tool_companions(args.entry):
                build_family(prepared.tool_request(companion, args.output.parent / name, self.compiler))
            return self.build(args)

        self.builder.side_effect = build_family
        environment = self.root / "job-env"
        for family, gate, flag in (("lint", "lint-fixtures", "OURO_PR_LINT_TOOLS"),
                                   ("analyzer-drive", "analyze-precision-affected", "OURO_PR_ANALYZER_DRIVE")):
            with self.subTest(family=family), patch.object(ci_gate, "gates", return_value=[
                    ci_gate.Gate("lint-fixtures", [], ("pr",)), ci_gate.Gate("compiler-checking-1", [], ("pr",))]):
                environment.unlink(missing_ok=True)
                self.packet = self.packet.with_name(family + ".zip")
                digest = self.export()
                self.consume(gates='["compiler-checking-1"]', expected=1, message="no selected gate")
                self.consume(gates=json.dumps([gate]), digest="0" * 64, expected=1, message="producer output")
                self.assertFalse(environment.exists())
                original = self.packet.read_bytes()
                members = {info.filename: data for info, data in self.members()}
                entry, name = prepared.family_tool(family)
                companion = next(reversed(prepared.payload_files(entry, name)))
                del members[companion]
                self.replace_members(members.items())
                self.consume(gates=json.dumps([gate]), expected=1)
                self.assertFalse(environment.exists())
                self.packet.write_bytes(original)
                self.consume(gates=json.dumps([gate]), digest=digest)
                self.assertEqual(environment.read_text().splitlines(), [flag + "=" + self.compiler.parent.as_posix()])
                self.assertTrue(all((self.compiler.parent / member).is_file() for member in prepared.payload_files(entry, name)))
        self.assertEqual(self.builder.call_count, 2)

    def test_foreign_revision_run_host_and_digest_cannot_install_or_rebuild(self):
        self.export()
        for key in ("GITHUB_RUN_ID", "GITHUB_REPOSITORY_ID", "GITHUB_WORKFLOW_REF", "GITHUB_WORKFLOW_SHA", "GITHUB_SHA"):
            value = "c" * 40 if "SHA" in key else "99"
            with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                self.consume(expected=1)
        with patch.dict(os.environ, {"ImageOS": "ubuntu24"}):
            self.consume(expected=1, message="host")
        with patch.dict(self.identity, {"receipt_sha256": "a" * 64}):
            self.consume(expected=1, message="compiler")
        self.consume(digest="0" * 64, expected=1, message="producer output")
        self.consume(digest="", expected=1, message="invalid prepared tool producer")
        self.consume(gates='["parity"]', expected=1, message="no selected gate")
        original = {info.filename: value for info, value in self.members()}
        metadata = {**json.loads(original[prepared.METADATA]), "attempt": 2}
        self.replace_members({**original, prepared.METADATA: json.dumps(metadata).encode()}.items())
        self.consume(expected=1, message="manifest differs")
        self.assertFalse((self.root / "_build/test_suite").exists())
        self.builder.assert_called_once()

    def test_patch_images_can_run_the_same_binary_but_a_different_abi_or_cc_cannot(self):
        digest = self.export()
        with zipfile.ZipFile(self.packet) as archive:
            metadata = json.loads(archive.read(prepared.METADATA))
        self.assertEqual(metadata["producer_host"], self.host)
        with (patch.dict(os.environ, {"ImageVersion": "20261122.9.1"}),
              patch.dict(self.host, {"image": "20261122.9.1", "tools": {"as": "3" * 64, "ld": "4" * 64}})):
            with patch.dict(self.target, {"platform": "darwin"}):
                self.consume(digest=digest, expected=1, message="host ABI")
            with patch.dict(self.target, {"machine": "linux-aarch64"}):
                self.consume(digest=digest, expected=1, message="host ABI")
            with patch.object(prepared.platform, "libc_ver", return_value=("glibc", "2.42")):
                self.consume(digest=digest, expected=1, message="host ABI")
            with patch.object(prepared.platform, "libc_ver", return_value=("", "")):
                self.consume(digest=digest, expected=1, message="C runtime version")
            with patch.object(self, "cc_sha256", "9" * 64):
                self.consume(digest=digest, expected=1, message="receipt differs")
            self.assertFalse((self.root / "job-env").exists())
            self.consume(digest=digest)
            self.packet = self.packet.with_name("collector.zip")
            collector_digest = self.export()
        self.consume(digest=collector_digest, gates='["parity"]')
        self.assertEqual(self.builder.call_count, 2)

    def test_producer_host_evidence_must_be_complete_and_stable_during_export(self):
        digest = self.export()
        original = self.packet.read_bytes()
        metadata = {info.filename: data for info, data in self.members()}
        row = json.loads(metadata[prepared.METADATA])
        del row["producer_host"]["tools"]["as"]
        self.replace_members({**metadata, prepared.METADATA: json.dumps(row).encode()}.items())
        self.consume(expected=1, message="producer host evidence")
        row["producer_host"]["tools"]["as"] = None
        self.replace_members({**metadata, prepared.METADATA: json.dumps(row).encode()}.items())
        self.consume(expected=1, message="producer as has no SHA-256")
        self.packet.write_bytes(original)
        output = self.output.read_bytes()
        with patch.object(prepared, "host_identity", side_effect=[self.host, {**self.host, "image": "changed"}]):
            self.cli("export", "--github-output", str(self.output), expected=1, message="host changed")
        self.assertEqual(self.output.read_bytes(), output)
        self.assertFalse((self.root / "job-env").exists())
        self.assertEqual(sha256_file(self.packet), digest)

    def test_exact_members_reject_missing_extra_duplicate_alias_and_symlink(self):
        self.export()
        members = self.members()
        first, data = members[0]
        link = zipfile.ZipInfo(first.filename)
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        replacements = (members[1:], [*members, ("unused.sources", b"x")], [*members, members[0]],
                        [("./" + first.filename, data), *members[1:]], [(link, data), *members[1:]])
        for index, replacement in enumerate(replacements):
            with self.subTest(index=index):
                self.replace_members(replacement)
                self.consume(expected=1, message="archive member")
        self.assertFalse((self.root / "_build/test_suite").exists())

    def test_hashes_source_closure_receipts_and_companions_are_current(self):
        self.export()
        members = self.members()
        first, data = members[0]
        self.replace_members([(first, data + b"changed"), *members[1:]])
        self.consume(expected=1, message="member hash differs")
        self.replace_members(members)
        entry, _ = prepared.family_tool("test")
        with patch.object(native, "tool_companions", side_effect=lambda owner:
                          (("tools/collect.ouro", "ouro-collect"),) if owner == entry else ()):
            self.consume(expected=1, message="archive member")
        receipt_name = "ouro-test-suite.build.json"
        original = {info.filename: value for info, value in members}
        for field in ("key", "binary_sha256", "kind", "inputs"):
            with self.subTest(field=field):
                receipt = json.loads(original[receipt_name])
                receipt[field] = {} if field == "inputs" else "wrong"
                changed = json.dumps(receipt).encode()
                metadata = json.loads(original[prepared.METADATA])
                metadata["files"][receipt_name] = sha256_bytes(changed)
                self.replace_members({**original, receipt_name: changed,
                                      prepared.METADATA: json.dumps(metadata).encode()}.items())
                self.consume(expected=1, message="receipt differs")
        source_manifest = "ouro-test-suite.sources"
        changed = b"tools/unrelated.ouro\n"
        metadata = json.loads(original[prepared.METADATA])
        metadata["files"][source_manifest] = sha256_bytes(changed)
        self.replace_members({**original, source_manifest: changed, prepared.METADATA: json.dumps(metadata).encode()}.items())
        self.consume(expected=1, message="receipt differs")
        self.replace_members(members)
        self.compiler.write_bytes(b"different compiler")
        self.consume(expected=1, message="receipt differs")
        self.assertFalse((self.root / "job-env").exists())

    def test_source_change_during_export_preserves_original_archive_and_outputs(self):
        digest = self.export()
        old_output = self.output.read_bytes()
        write_packet = prepared.write_packet

        def change_source(*args, **kwargs):
            result = write_packet(*args, **kwargs)
            (self.root / "tools/test/main.ouro").write_text("changed", encoding="utf-8")
            return result

        with patch.object(prepared, "write_packet", side_effect=change_source):
            self.cli("export", "--github-output", str(self.output), expected=1, message="receipt differs")
        self.assertEqual(sha256_file(self.packet), digest)
        self.assertEqual(self.output.read_bytes(), old_output)

    def test_export_binds_the_entire_receipt_returned_by_the_builder(self):
        digest = self.export()
        write_packet = prepared.write_packet

        def change_receipt(packet, source, *args, **kwargs):
            receipt = source / "ouro-test-suite.build.json"
            row = json.loads(receipt.read_text(encoding="utf-8"))
            receipt.write_text(json.dumps({**row, "generated_sha256": "wrong"}), encoding="utf-8")
            return write_packet(packet, source, *args, **kwargs)

        with patch.object(prepared, "write_packet", side_effect=change_receipt):
            self.cli("export", "--github-output", str(self.output), expected=1, message="receipt changed")
        self.assertEqual(sha256_file(self.packet), digest)

    def test_failed_install_restores_the_original_executable(self):
        self.export()
        target = self.root / "_build/test_suite"
        (target / "ouro-test-suite.sources").mkdir(parents=True)
        name = "ouro-test-suite" + (".exe" if os.name == "nt" else "")
        (target / name).write_bytes(b"original")
        self.consume(expected=1, message="not a regular file")
        self.assertEqual((target / name).read_bytes(), b"original")
        self.assertFalse((self.root / "job-env").exists())


if __name__ == "__main__":
    unittest.main()
