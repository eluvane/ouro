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
from argparse import Namespace

import ci_gate
import ci_prepared_tools as prepared
import native_tool_build as native
from repo_support import hash_json, sha256_bytes, sha256_file


class PreparedToolTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env = {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "10", "GITHUB_REPOSITORY_ID": "20",
                    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "a" * 40, "GITHUB_WORKFLOW_SHA": "b" * 40,
                    "GITHUB_REF": "refs/pull/41/merge",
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
            ci_gate.Gate("memory-budget", [], ("pr",)),
            *(ci_gate.Gate(f"lint-production-{index}", [], ("nightly",),
                           env=(("LINT_SUITE_OUT", f"_build/lint_suite-production-{index}"),)) for index in range(1, 5)),
        ]))
        from ourosmith.host import scheduled_tool_builds

        entries = {entry for family in prepared.FAMILIES for entry, _ in prepared.family_entries(family)}
        for entry in entries | {task.name for task, _, _ in scheduled_tool_builds()}:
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
        binary.write_bytes((b"fixture tool " + args.entry.encode()) * 400)
        binary.chmod(0o755)
        _, inputs = self.inputs(args.entry, self.compiler, 60000, None)
        receipt = {"kind": native.KIND, "key": hash_json(inputs), "inputs": inputs,
                   "cache": "miss", "binary_sha256": sha256_file(binary)}
        Path(str(args.output) + ".build.json").write_text(json.dumps(receipt), encoding="utf-8")
        Path(str(args.output) + ".sources").write_text(args.entry + "\n", encoding="utf-8")
        return receipt

    def build_family(self, args, **_kwargs):
        entry = self.root / args.entry
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(args.entry, encoding="utf-8")
        for companion, name in native.tool_companions(args.entry):
            self.build_family(prepared.tool_request(companion, args.output.parent / name, self.compiler))
        return self.build(args)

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
        for step in (download, verify):
            self.assertEqual(field(step, "if", 6), "${{ inputs.mode == 'producer' }}")
        self.assertIn('producer/test|producer/collector|producer/repo-gate|producer/smith|producer/production-lint|'
                      'producer/lint|producer/analyzer-drive)\n'
                      '    test -n "$COMPILER_ARTIFACT" ;;', field(mode, "run", 6))
        self.assertIn('test "${OURO_CI_VERIFIED_COMPILER_SHA256:-}" = "$COMPILER_SHA256"', field(mode, "run", 6))
        self.assertRegex(field(download, "uses", 6), r"^actions/download-artifact@[0-9a-f]{40}(?: # .+)?$")
        self.assertEqual(field(download, "name", 8), "${{ inputs.compiler-artifact }}")
        self.assertEqual(field(download, "path", 8), "_build/ci")
        self.assertEqual(field(verify, "COMPILER_SHA256", 8), "${{ inputs.compiler-sha256 }}")
        self.assertEqual(field(verify, "run", 6),
                         'python3 scripts/ci_gate.py --compiler-artifact import --compiler-sha256 "$COMPILER_SHA256"')
        self.assertEqual(field(inputs, "if", 6),
                         "${{ github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository && "
                         "inputs.family != 'smith' && inputs.family != 'production-lint' }}")
        self.assertNotIn("smith", prepared.CACHE_FAMILIES)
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
        self.assertEqual(field(upload, "if", 6),
                         "${{ inputs.mode == 'producer' || (inputs.mode == 'suite-producer' && steps.bundle.outputs.sha256 != '') }}")
        self.assertEqual(field(upload, "retention-days", 8), "${{ inputs.mode == 'producer' && 30 || 7 }}")
        self.assertEqual(field(upload, "name", 8), artifact)
        self.assertEqual(field(upload, "path", 8), "_build/ci/prepared/${{ inputs.family }}.zip")
        self.assertEqual(field(upload, "if-no-files-found", 8), "error")
        self.assertEqual(field(stage, "if", 6), "${{ steps.inputs.outputs.key != '' && steps.bundle.outputs.sha256 != '' }}")
        self.assertEqual(field(stage, "PR_TOOL_DIGEST", 8), "${{ steps.bundle.outputs.sha256 }}")
        self.assertEqual(field(marker, "if", 6), "${{ steps.staged.outputs.path != '' }}")
        self.assertEqual(field(marker, "name", 8), "${{ steps.inputs.outputs.marker }}")
        self.assertEqual(field(marker, "path", 8), "${{ steps.staged.outputs.path }}")
        workflow = source.parents[2] / "workflows/ouro-pr.yml"
        producer = ci_gate.workflow_job(workflow.read_text(encoding="utf-8"), "prepare-smith")
        self.assertEqual(ci_gate.workflow_needs(producer), {"paths", "host-compiler"})
        self.assertEqual(field(producer, "if", 4), "${{ needs.paths.outputs.prepare_smith == 'true' }}")
        self.assertEqual(field(producer, "cache-mode", 4), "none")
        prepare = ci_gate.workflow_step(producer, "Prepare verified tools")
        self.assertEqual(field(prepare, "uses", 8), "./.github/actions/prepare-tools")
        self.assertEqual(field(prepare, "with", 8), "family: smith\n"
                         "compiler-artifact: ${{ needs.host-compiler.outputs.artifact }}\n"
                         "compiler-sha256: ${{ needs.host-compiler.outputs.sha256 }}")
        self.assertEqual(field(producer, "outputs", 4), "artifact: ${{ steps.tools.outputs.artifact }}\n"
                         "sha256: ${{ steps.tools.outputs.sha256 }}")
        diagnostics = ci_gate.workflow_step(producer, "Upload Anvil build timings")
        self.assertLess(producer.index(prepare), producer.index(diagnostics))
        self.assertEqual(field(diagnostics, "if-no-files-found", 10), "error")
        self.assertEqual(field(diagnostics, "path", 10).splitlines(), ["_build/ci/prepared/smith-build/tool-schedule.json",
                                                                       "_build/ci/prepared/smith-build/tool-fingerprints.json"])

    def test_only_shared_selected_families_get_producers(self):
        jobs = {"tests": ["test", "runtime-io", "compiler-boundary"], "docs": ["github-workflow-gate"]}
        self.assertEqual(prepared.prepared_families(jobs), {"test": [], "collector": [],
                         "repo-gate": ["docs", "tests"], "smith": [], "production-lint": [], "lint": [], "analyzer-drive": []})
        jobs.update({"shard": ["compiler-checking-16"], "parity": ["parity"], "editor": [],
                     "analysis": ["analyze-precision"], "lint": ["lint-clippy"], "packages": ["pkg"],
                     "inventory": ["host-bound-inventory"]})
        self.assertEqual(prepared.prepared_families(jobs), {"test": ["shard", "tests"],
                         "collector": ["analysis", "lint", "packages", "parity", "shard", "tests"],
                         "repo-gate": ["docs", "inventory", "tests"], "smith": [], "production-lint": [], "lint": [], "analyzer-drive": []})
        jobs.update({"fix": ["fix"], "production": ["lint-production-1"]})
        self.assertEqual(prepared.prepared_families(jobs)["lint"], ["fix", "lint"])
        self.assertEqual(prepared.prepared_families(jobs)["analyzer-drive"], ["analysis", "fix"])
        jobs["smith"] = ["ouro-smith"]
        self.assertEqual(prepared.prepared_families(jobs, mode="with-smith")["smith"], [])
        jobs["trust"] = ["stage-loop-fixpoint-and-generated-drift", "ouro-smith-nightly"]
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(prepared.prepared_tools_mode(), "with-smith")
        self.assertEqual(prepared.prepared_families(jobs)["smith"], ["smith", "trust"])
        self.assertEqual(prepared.prepared_families(jobs, mode="enabled")["smith"], [])
        with patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": "disabled"}):
            self.assertEqual(prepared.prepared_families(jobs, mode=prepared.prepared_tools_mode()),
                             {"test": [], "collector": [], "repo-gate": [], "smith": [], "production-lint": [], "lint": [], "analyzer-drive": []})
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

    def test_smith_profiles_consume_one_source_bound_bundle_after_stage_admission(self):
        import anvil
        from ourosmith import host, provenance
        from ourosmith.report import Report
        from ourosmith.surface import parity

        self.compiler.write_bytes(b"compiler fixture" * 400)
        self.identity["binary_sha256"] = sha256_file(self.compiler)
        self.packet = self.packet.with_name("smith.zip")
        for module in (host, provenance, parity, anvil):
            self.enterContext(patch.object(module, "ROOT", self.root))

        def produce(_out, compiler):
            directory = self.root / "_build/smith-tools"
            directory.mkdir(exist_ok=True)
            for task, name, _ in host.scheduled_tool_builds():
                self.build(prepared.tool_request(task.name, directory / name, compiler))
            tools = {"ouro1": compiler, **{"ouro-" + tool: host.binary("ouro-" + tool, directory=directory)
                                          for tool in host.TOOLS}}
            return tools, host.toolchain_evidence(compiler, tools)

        with patch.object(host, "prepare_tools", side_effect=produce) as build:
            digest = self.export()
            build.assert_called_once()
        fingerprints = json.loads((self.packet.parent / "smith-build/tool-fingerprints.json").read_bytes())
        self.assertEqual((fingerprints["kind"], fingerprints["repository_id"], fingerprints["run_id"],
                          fingerprints["attempt"], fingerprints["tested_sha"], fingerprints["pull_request"]),
                         (prepared.SMITH_FINGERPRINTS, "20", "10", 1, "a" * 40, "41"))
        self.assertEqual(fingerprints["compiler_sha256"], self.identity["binary_sha256"])
        self.assertEqual(fingerprints["host_sha256"], hash_json(prepared.runtime_host(self.target)))
        with zipfile.ZipFile(self.packet) as archive:
            receipts = {path.removesuffix(".build.json"): json.loads(archive.read(path))
                        for path in archive.namelist() if path.endswith(".build.json")}
        self.assertEqual(fingerprints["members"], {name: {"build_key": row["key"], "binary_sha256": row["binary_sha256"]}
                                                   for name, row in receipts.items()})
        original_outputs = self.output.read_bytes()
        with (patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "2"}), patch.object(host, "prepare_tools", side_effect=produce),
              patch.object(prepared, "write_json_atomic", side_effect=OSError("fingerprint write failed"))):
            self.cli("export", "--github-output", str(self.output), expected=1, message="fingerprint write failed")
        self.assertEqual(sha256_file(self.packet), digest)
        self.assertEqual(self.output.read_bytes(), original_outputs)
        self.enterContext(patch.dict(os.environ, {"OURO_SMITH_TOOL_ARCHIVE_SHA256": digest}))
        rebuild = self.enterContext(patch.object(anvil, "prepare_tools", side_effect=AssertionError("unexpected rebuild")))
        stage = self.root / "_build/stage_loop"
        stage.mkdir()
        record = {"stages": 2, "gate": "stage_loop", "pass": True, "fixpoint": True, "frontend_eq": True, "backend_eq": True,
                  "artifacts": {"binary_sha256": self.identity["binary_sha256"]}}
        (stage / "ouro1_stage2").write_bytes(self.compiler.read_bytes())
        proof = stage / "result.json"
        proof.write_text(json.dumps(record))

        def consume(profile):
            report = Report(profile=profile, generator_hash="test", seeds=[1], command="test")
            report.sections["provenance"] = {"binaries": {}}
            args = Namespace(profile=profile, compiler=self.compiler)
            return anvil.surface_tools(args, self.root / profile, report), report

        ordinary, pr = consume("pr")
        nightly, extended = consume("nightly")
        self.assertFalse(pr.skips or extended.skips, (pr.skips, extended.skips))
        self.assertEqual(set(ordinary), {"ouro1", *("ouro-" + tool for tool in host.TOOLS)})
        self.assertEqual(ordinary, nightly)
        self.assertEqual(pr.sections["surface_toolchain"], extended.sections["surface_toolchain"])
        self.assertEqual(pr.sections["prepared_tool_archive_sha256"], digest)
        proof.write_text(json.dumps({**record, "frontend_eq": False}))
        self.assertIsNone(consume("nightly")[0])
        different = b"different valid stage"
        (stage / "ouro1_stage2").write_bytes(different)
        proof.write_text(json.dumps({**record, "artifacts": {"binary_sha256": sha256_bytes(different)}}))
        self.assertIn("differs from the Anvil tool producer", consume("nightly")[1].skips[0]["why"])
        filename = "ouro-fix-check" + (".exe" if os.name == "nt" else "")
        companion = ordinary["ouro-fix"].parent / filename
        companion.chmod(0o755)
        companion.write_bytes(b"changed companion")
        self.assertIsNone(consume("pr")[0])
        with patch.dict(os.environ, {"GITHUB_RUN_ID": "99"}):
            self.assertIn("workflow", consume("pr")[1].skips[0]["why"])
        rebuild.assert_not_called()

    def test_compare_smith_counts_distinct_run_inputs_outputs_and_missing_companions(self):
        from ourosmith.host import scheduled_tool_builds

        previous = self.root / "previous.json"
        current = self.root / "current.json"
        members = {name: {"build_key": "a" * 64, "binary_sha256": "b" * 64}
                   for _, name, _ in scheduled_tool_builds()}
        base = {"kind": prepared.SMITH_FINGERPRINTS, "repository_id": "17", "run_id": "21", "attempt": 1,
                "tested_sha": "e" * 40, "pull_request": "41", "compiler_key": "c" * 64, "members": members}
        previous.write_text(json.dumps(base))
        candidate = {**base, "run_id": "22", "pull_request": "42"}

        def compare(record, *, error=None):
            current.write_text(json.dumps(record))
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = prepared.main(["compare-smith", str(previous), str(current)])
            if error:
                self.assertEqual(code, 1)
                self.assertIn(error, stderr.getvalue())
                self.assertEqual(stdout.getvalue(), "")
                return None
            self.assertEqual(code, 0, stderr.getvalue())
            return json.loads(stdout.getvalue())

        full = compare(candidate)
        self.assertEqual(full["build_keys"]["overlap"], "full")
        self.assertEqual(len(full["build_keys"]["matched"]), 7)
        self.assertEqual(full["binary_hashes"]["overlap"], "full")
        self.assertEqual(full["producer"]["compiler_key"], "matched")
        self.assertEqual(full["producer"]["host_sha256"], "unknown")
        self.assertEqual([run["pull_request"] for run in full["runs"]], ["41", "42"])
        members["ouro-fix-check"]["build_key"] = "d" * 64
        members["ouro-test"]["binary_sha256"] = "f" * 64
        partial = compare(candidate)
        self.assertEqual(partial["build_keys"]["overlap"], "partial")
        self.assertEqual(set(partial["build_keys"]["different"]), {"fix", "fmt"})
        self.assertEqual(partial["binary_hashes"]["different"], ["test"])
        del members["ouro-fix-check"]
        incomplete = compare(candidate)
        self.assertEqual(incomplete["build_keys"]["overlap"], "incomplete")
        self.assertEqual(set(incomplete["build_keys"]["unknown"]), {"fix", "fmt"})
        self.assertEqual(incomplete["build_keys"]["missing_members"], ["ouro-fix-check"])
        self.assertEqual(len(incomplete["build_keys"]["matched"]), 5)
        for row in members.values():
            row["build_key"] = "0" * 64
        different = compare(candidate)["build_keys"]
        self.assertEqual(different["overlap"], "none")
        self.assertEqual(different["missing_members"], ["ouro-fix-check"])
        compare({**candidate, "run_id": 21, "attempt": 2}, error="distinct runs")
        compare({**candidate, "repository_id": "31"}, error="same repository")
        members["ouro-test"]["build_key"] = "bad"
        compare(candidate, error="invalid Anvil fingerprint digest: ouro-test")
        self.builder.assert_not_called()

    def test_failed_smith_export_removes_old_fingerprints(self):
        self.packet = self.packet.with_name("smith.zip")
        path = self.packet.parent / "smith-build/tool-fingerprints.json"
        path.parent.mkdir(parents=True)
        path.write_text("{}")
        with patch.object(prepared, "compiler_origin", side_effect=ValueError("wrong compiler")):
            self.cli("export", "--github-output", str(self.output), expected=1, message="wrong compiler")
        self.assertFalse(path.exists())
        self.assertFalse(self.output.exists())

    def test_oversized_archive_fails_before_unpack(self):
        self.export()
        with patch.object(prepared, "MAX_ARCHIVE_BYTES", self.packet.stat().st_size - 1):
            self.consume(expected=1, message="size limit")
        self.assertFalse((self.root / "job-env").exists())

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

    def test_memory_preparation_verifies_only_imports_for_its_compiler_directory(self):
        import memory_budget_suite as memory

        for family in ("collector", "repo-gate", "analyzer-drive"):
            self.packet = self.packet.with_name(family + ".zip")
            digest = self.export()
            options = ["--shared"] if family == "analyzer-drive" else []
            self.cli("import", "--gates-json", '["memory-budget"]', "--sha256", digest, *options)
        flags = dict(line.split("=", 1) for line in (self.root / "job-env").read_text().splitlines())
        cases = [case for case in memory.CASES if case.label in {
            "native-check-fmt", "analyzer-drive-largest-file", "docs-examples-gate", "tool-emission-analyze"}]
        result = Namespace(stdout="", stderr="", ok=True, classify=lambda: "pass", returncode=0, elapsed_s=0)
        shared = {"ouro-collect", "ouro-analyze-drive", "ouro-repo-gate"}
        env = {**flags, "OURO_C_BUILD_DIR": self.compiler.parent.as_posix()}
        with (patch.object(memory, "run_limited", return_value=result), patch.object(memory, "build_memory_mib", return_value=4096),
              patch.object(memory, "rel", side_effect=str), redirect_stdout(io.StringIO())):
            for change in ({}, {"OURO_CACHE": "0"}, {"OURO_C_BUILD_DIR": str(self.root)}, {"OURO1_COMPILER": "alternate"}):
                with self.subTest(change=change), patch.dict(os.environ, {**env, **change}, clear=True):
                    rows = memory.prepare_tools(cases, self.root)
                    self.assertEqual({row["tool"] for row in rows if "--verify-published" in row["command"]},
                                     set() if change else shared)
                    self.assertIn("tool-emission-analyze", [row["tool"] for row in rows])
            result.ok = False
            with patch.dict(os.environ, env, clear=True), self.assertRaisesRegex(SystemExit, "ouro-collect"):
                memory.prepare_tools(cases, self.root)

    def test_optional_suite_packets_verify_the_whole_tool_before_enabling_consumers(self):
        self.builder.side_effect = self.build_family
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
                environment.unlink()
                self.cli("import", "--gates-json", json.dumps([gate]), "--sha256", "0" * 64, "--shared",
                         expected=1, message="producer output")
                self.assertFalse(environment.exists())
                self.cli("import", "--gates-json", json.dumps([gate]), "--sha256", digest, "--shared")
                self.assertEqual(environment.read_text().splitlines(), [flag + "=" + self.compiler.parent.as_posix(),
                                                                         prepared.PREPARED_ENV[family] + "=" + digest])
                self.assertTrue(all((self.compiler.parent / member).is_file() for member in prepared.payload_files(entry, name)))
        self.assertEqual(self.builder.call_count, 2)

    def production_lint_packet(self):
        self.packet = self.packet.with_name("production-lint.zip")
        self.builder.side_effect = self.build_family
        return '_build/lint_suite-production-2', '["lint-production-2"]'

    def test_production_lint_round_trip_installs_five_tools_at_their_consumers(self):
        out, gates = self.production_lint_packet()
        self.assertNotIn("production-lint", prepared.CACHE_FAMILIES)
        rows = {"one": ["lint-production-1"], "two": ["lint-production-2"],
                "others": ["lint-fixtures", "lint-production-5", "lint-clippy"]}
        self.assertEqual(prepared.prepared_families(rows)["production-lint"], ["one", "two"])
        digest = self.export()
        self.assertEqual(self.output.read_text().splitlines(),
                         ["sha256=" + digest, "artifact=prepared-production-lint-10-1"])
        roots = [(row.args[0].entry, row.args[0].output.name) for row in self.builder.call_args_list]
        self.assertEqual(roots, [("tools/lint.ouro", "ouro-lint"), ("tools/pkg/main.ouro", "ouro-pkg")])
        suffix = ".exe" if os.name == "nt" else ""
        names = ("ouro-lint", "ouro-lint-style", "ouro-clippy-grade-firewall", "ouro-clippy-structural", "ouro-pkg")
        members = {info.filename: data for info, data in self.members()}
        self.assertEqual(set(members), {prepared.METADATA} | {
            name + extension for name in names for extension in (suffix, ".sources", ".build.json")})
        workflow = json.loads(members[prepared.METADATA])["origin"]["workflow"]
        self.assertEqual(workflow["tested_sha"], self.env["GITHUB_SHA"])
        with patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "2"}):
            self.consume(digest=digest, gates=gates)
        for name in names:
            directory = self.root / out if name == "ouro-pkg" else self.compiler.parent
            for extension in (suffix, ".sources", ".build.json"):
                filename = name + extension
                self.assertEqual((directory / filename).read_bytes(), members[filename])
            if suffix:
                self.assertFalse((directory / name).exists())
        self.assertFalse((self.compiler.parent / ("ouro-pkg" + suffix)).exists())
        self.assertFalse((self.root / "_build/lint_suite-production-1").exists())
        self.assertEqual((self.root / "job-env").read_text().splitlines(),
                         [f"OURO_CI_PREPARED_PRODUCTION_LINT_SHA256={digest}", "OURO_CI_PREPARED_LINT=1"])
        self.assertEqual(self.builder.call_count, 2)

    def test_production_lint_appends_flags_without_changing_existing_env_bytes(self):
        _out, gates = self.production_lint_packet()
        digest = self.export()
        environment = self.root / "job-env"
        existing = b"FIRST=keep\r\nSECOND=keep\nLAST=keep"
        environment.write_bytes(existing)
        self.consume(digest=digest, gates=gates)
        flags = f"OURO_CI_PREPARED_PRODUCTION_LINT_SHA256={digest}\nOURO_CI_PREPARED_LINT=1\n"
        self.assertEqual(environment.read_bytes(), existing + b"\n" + flags.encode("ascii"))

    def test_production_lint_seals_explicit_tested_commit_and_workflow_origin(self):
        _out, gates = self.production_lint_packet()
        event_sha, tested_commit = self.env["GITHUB_SHA"], "e" * 40
        other_tag, other_commit = "f" * 40, "d" * 40
        checkout = tested_commit

        def revision(command, **_kwargs):
            requested = command[-1].removesuffix("^{commit}")
            resolved = tested_commit if requested in (event_sha, other_tag) else requested
            return f"{checkout}\n{resolved}\n"

        with patch("ci_plan.subprocess.check_output", side_effect=revision):
            self.cli("export", "--github-output", str(self.output), "--tested-sha", tested_commit)
            digest = sha256_file(self.packet)
            record = json.loads({info.filename: data for info, data in self.members()}[prepared.METADATA])
            self.assertEqual(record["origin"]["workflow"]["tested_sha"], tested_commit)
            self.assertEqual(record["origin"]["workflow"]["GITHUB_SHA"], event_sha)
            for wrong_sha in (other_commit, other_tag, event_sha):
                with self.subTest(wrong_sha=wrong_sha):
                    self.cli("import", "--sha256", digest, "--gates-json", gates, "--tested-sha", wrong_sha,
                             expected=1, message="must match the resolved GitHub event commit")
            with patch.dict(os.environ, {"GITHUB_SHA": other_tag}):
                self.cli("import", "--sha256", digest, "--gates-json", gates, "--tested-sha", tested_commit,
                         expected=1, message="workflow or family differs")
            checkout = other_commit
            self.cli("export", "--github-output", str(self.output), "--tested-sha", other_commit,
                     expected=1, message="checked-out commit differs from the event commit")
            self.cli("import", "--sha256", digest, "--gates-json", gates, "--tested-sha", other_commit,
                     expected=1, message="checked-out commit differs from the event commit")
            self.assertEqual(sha256_file(self.packet), digest)
            self.assertFalse((self.root / "job-env").exists())
            checkout = tested_commit
            self.consume(digest=digest, gates=gates)
            self.packet = self.packet.with_name("test.zip")
            self.cli("export", "--github-output", str(self.output), expected=1,
                     message="checked out revision differs from the workflow SHA")
            self.cli("export", "--github-output", str(self.output), "--tested-sha", tested_commit,
                     expected=1, message="only supported by production-lint")
        self.assertEqual(self.builder.call_count, 2)

    def test_production_lint_refuses_tampering_and_rolls_back_both_install_targets(self):
        out, gates = self.production_lint_packet()
        digest = self.export()
        members = {info.filename: data for info, data in self.members()}
        previous = {}
        for name in members.keys() - {prepared.METADATA}:
            directory = self.root / out if name.startswith("ouro-pkg") else self.compiler.parent
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / name
            previous[path] = ("previous " + name).encode()
            path.write_bytes(previous[path])
        environment = self.root / "job-env"
        environment.write_text("OTHER=kept\n", encoding="utf-8")
        self.consume(digest="bad", gates=gates, expected=1, message="invalid prepared tool producer SHA-256")
        self.consume(digest=digest, gates='["test"]', expected=1, message="no selected gate")
        with patch.dict(self.target, {"platform": "win32"}):
            self.consume(digest=digest, gates=gates, expected=1, message="host ABI differs")
        with patch.dict(self.identity, {"receipt_sha256": "9" * 64}):
            self.consume(digest=digest, gates=gates, expected=1, message="compiler inputs, binary or receipt differ")
        raw = self.packet.read_bytes()
        metadata = json.loads(members[prepared.METADATA])
        name = "ouro-pkg.sources"
        members[name] = b"wrong package closure\n"
        metadata["files"][name] = sha256_bytes(members[name])
        members[prepared.METADATA] = json.dumps(metadata).encode()
        self.replace_members(members.items())
        self.consume(gates=gates, expected=1, message="prepared tool receipt differs")
        self.packet.write_bytes(raw)
        verify = native.verify_published_tool

        def fail_on_installed_package(args, **kwargs):
            if args.output == self.root / out / "ouro-pkg":
                raise ValueError("package changed after install")
            return verify(args, **kwargs)

        with patch.object(native, "verify_published_tool", side_effect=fail_on_installed_package):
            self.consume(digest=digest, gates=gates, expected=1, message="package changed after install")
        self.assertEqual({path: path.read_bytes() for path in previous}, previous)
        replace = Path.replace

        def fail_on_env_replace(path, target):
            if target == environment:
                raise OSError("job environment write failed")
            return replace(path, target)

        with patch.object(Path, "replace", fail_on_env_replace):
            self.consume(digest=digest, gates=gates, expected=1, message="job environment write failed")
        self.assertEqual({path: path.read_bytes() for path in previous}, previous)
        self.assertEqual(environment.read_text(), "OTHER=kept\n")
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
