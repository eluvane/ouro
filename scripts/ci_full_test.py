"""Full admission tests using the current registry and synthetic gate results."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import ci_bootstrap_workers as workers
from ci_full import FULL_JOBS, ROOT, event_inputs, full_manifest, selection, verify_full
import ci_gate
import ci_policy_receipt
from ci_results import REPORT_KIND
from compiler_shards import fixture_plan
import kernel_scale
import quality_shadow
from repo_support import hash_json, sha256_file, write_json_atomic


class FullAdmissionTests(unittest.TestCase):
    def test_release_dispatch_options_do_not_change_full_coverage(self):
        sha = "a" * 40
        release = {"source_sha": sha, "package_only": True, "snapshot": False}
        for snapshot in (True, False):
            inputs = event_inputs(json.dumps(release | {"snapshot": snapshot}), "workflow_dispatch")
            self.assertEqual(selection(inputs, sha), selection({"source_sha": sha}, sha))
        for change in ({"source_sha": "b" * 40}, {"snapshot": "true"}, {"package_only": 0},
                       {"profile": "kernel"}, {"family": "trust"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                selection(event_inputs(json.dumps(release | change), "workflow_dispatch"), sha)
        with self.assertRaises(ValueError):
            selection(event_inputs(json.dumps(release), "push"), sha)

    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        cls.reports = root / "reports"
        cls.docker = root / "docker"
        cls.docker.mkdir()
        cls.sha = "a" * 40
        producer = {"key_Linux": "1" * 64, "sha256_Linux": "2" * 64,
                    "key_Windows": "3" * 64, "sha256_Windows": "4" * 64,
                    "production_lint_sha256_Linux": "6" * 64, "production_lint_sha256_Windows": "7" * 64}
        cls.reference_plan = full_manifest(cls.sha, producer, prepared_production_lint="true")
        cls.digest = hash_json(cls.reference_plan)
        cls.reference_needs = {name: {"result": "success", "outputs": {}} for name in FULL_JOBS}
        cls.reference_needs["groups"]["outputs"] = {"full": "true", "tested_sha": cls.sha, "prepared_production_lint": "true"}
        cls.reference_needs["host-compiler"]["outputs"] = producer
        cls.reference_needs["manifest"]["outputs"] = {"digest": cls.digest}
        cls.reference_needs["docker-site-editor"]["outputs"] = {"artifact": "full-docker-site-editor-17-1"}
        registry_commands = {registered.name: registered.cmd for registered in ci_gate.gates()}
        for job, coverage in cls.reference_plan["jobs"].items():
            if not coverage["gate_ids"]:
                continue
            platform, group = job.split("-", 1)
            report = {
                "kind": REPORT_KIND, "profile": "nightly", "group": group,
                "job_id": job, "tested_sha": cls.sha, "plan_digest": cls.digest,
                "build_identity": {"run_id": "17", "run_attempt": "1",
                                   "compiler_sha256": cls.reference_plan["compiler_sha256"][platform]},
                "pass": True, "not_run": [], "informational_skips": [], "blocking_failures": [], "preparation": [],
                "gates": [{"name": gate, "blocking": True, "status": "pass", "returncode": 0, "command": registry_commands[gate],
                           "fixture_ids": coverage["fixture_ids"] if gate.startswith("compiler-checking-") else []}
                          for gate in coverage["gate_ids"]],
            }
            if group.startswith("lint-production-"):
                archive = cls.reference_plan["production_lint_sha256"][platform]
                report["build_identity"]["prepared_tools"] = {"production-lint": archive}
            rows = {row["name"]: row for row in report["gates"]}
            for profile in ("scale", "depth"):
                gate = "compiler-" + profile
                if gate in rows:
                    python = r"C:\hosted\python.exe" if platform == "windows" else "/opt/hosted/python"
                    report["runner_python"] = python
                    rows[gate]["command"] = [python, "scripts/kernel_scale.py", "--profile", profile, "--out", f"_build/kernel_scale/{profile}"]
                    rows[gate]["kernel_scale_scope"] = {"kind": kernel_scale.REPORT_KIND, "profile": profile, "scope": "full",
                                                      "cases": [list(case) for case in kernel_scale.expected_cases(profile)],
                                                      "contract_cases": [list(case) for case in kernel_scale.expected_cases(profile, "contracts")],
                                                      "report_sha256": "5" * 64}
            if "lint-clippy" in rows:
                rows["lint-clippy"]["quality_cases"] = {
                    "kind": quality_shadow.REPORT_KIND, "suite": "lint", "profile": "clippy", "github_sha": cls.sha,
                    "status": "passed", "cases": {name: {"status": "passed", "expected_exit_code": code,
                                                         "actual_exit_code": code, "elapsed_ms": 1}
                                                  for name, code in quality_shadow.EXPECTED["lint"].items()},
                }
            children = rows.keys() & ci_policy_receipt.PROFILES.keys()
            if "host-bound-inventory" in rows and children:
                parent = "5" * 64
                rows["host-bound-inventory"]["native_policy_sha256"] = parent
                source = ci_policy_receipt.PARENT_REPORT.as_posix()
                for child in children:
                    rows[child]["command"] = [
                        "python", "scripts/ci_policy_receipt.py", "--gate", child, "--report", source,
                        "--sha256", parent, "--plan-digest", cls.digest, "--out", ci_policy_receipt.PROFILES[child][1],
                    ]
                    rows[child]["native_policy_source"] = {
                        "gate": "host-bound-inventory", "profile": ci_policy_receipt.PARENT_PROFILE, "report": source,
                        "report_sha256": parent, "tool_sha256": "6" * 64, "plan_digest": cls.digest,
                        "tested_sha": cls.sha, "run_id": "17", "run_attempt": "1",
                    }
            path = cls.reports / f"full-result-1-{job}" / "ci-summary.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(report), encoding="utf-8")
        for name in ("source-before", "source-after"):
            (cls.docker / (name + ".sha256")).write_bytes(b"fixture hash inventory\n")
        (cls.docker / "result.txt").write_text(f"returncode=0\nsource_commit={cls.sha}\nelapsed_s=2\n",
                                              encoding="utf-8")

    def setUp(self) -> None:
        self.plan = deepcopy(self.reference_plan)
        self.needs = deepcopy(self.reference_needs)

    def verify(self) -> str:
        return verify_full(self.plan, self.needs, self.reports, self.docker,
                           tested_sha=self.sha, run_id="17", run_attempt="2")

    def test_complete_prior_attempt(self) -> None:
        self.assertEqual(self.verify(), self.digest)

    def test_exact_production_lint_receipts_for_both_platforms(self) -> None:
        paths = list(self.reports.glob("*/ci-summary.json"))
        self.assertEqual(len(paths), 74)
        reports = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
        prepared = {report["job_id"]: report["build_identity"]["prepared_tools"] for report in reports
                    if "prepared_tools" in report["build_identity"]}
        self.assertEqual(prepared, {
            f"{platform}-lint-production-{index}": {"production-lint": digest}
            for platform, digest in self.plan["production_lint_sha256"].items() for index in range(1, 5)
        })
        self.assertEqual(len(prepared), 8)
        for platform, other in (("linux", "windows"), ("windows", "linux")):
            path = self.reports / f"full-result-1-{platform}-lint-production-1" / "ci-summary.json"
            original = path.read_bytes()
            self.addCleanup(path.write_bytes, original)
            report = json.loads(original)
            report["build_identity"]["prepared_tools"]["production-lint"] = self.plan["production_lint_sha256"][other]
            path.write_text(json.dumps(report), encoding="utf-8")
            with self.subTest(platform=platform), self.assertRaisesRegex(ValueError, "build identity"):
                self.verify()
            path.write_bytes(original)
        producer = self.needs["host-compiler"]["outputs"]
        producer.pop("production_lint_sha256_Windows")
        with self.assertRaisesRegex(ValueError, "Windows: missing or invalid prepared production lint archive digest"):
            self.verify()

    def test_disable_cache_retains_full_coverage_without_prepared_lint(self) -> None:
        selected = selection({"disable_cache": True}, self.sha)
        self.assertTrue(selected["full"])
        self.assertFalse(selected["prepared_production_lint"])
        self.assertEqual(selected["groups"], selection({}, self.sha)["groups"])
        self.needs["groups"]["outputs"]["prepared_production_lint"] = "false"
        producer = self.needs["host-compiler"]["outputs"]
        with self.assertRaisesRegex(ValueError, "unexpected prepared production lint archive digest"):
            self.verify()
        for platform in ("Linux", "Windows"):
            producer.pop(f"production_lint_sha256_{platform}")
        plan = full_manifest(self.sha, producer, prepared_production_lint="false")
        self.assertEqual(plan["production_lint_sha256"], {})
        self.assertEqual(plan["jobs"], self.plan["jobs"])
        digest = hash_json(plan)
        self.needs["manifest"]["outputs"]["digest"] = digest
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            for source in self.reports.glob("*/ci-summary.json"):
                report = json.loads(source.read_text(encoding="utf-8"))
                report["plan_digest"] = digest
                report["build_identity"].pop("prepared_tools", None)
                for gate in report["gates"]:
                    if "native_policy_source" in gate:
                        gate["native_policy_source"]["plan_digest"] = digest
                        command = gate["command"]
                        command[command.index("--plan-digest") + 1] = digest
                path = reports / source.parent.name / source.name
                path.parent.mkdir()
                path.write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(verify_full(plan, self.needs, reports, self.docker, tested_sha=self.sha,
                                         run_id="17", run_attempt="2"), digest)

    def test_missing_and_cancelled_jobs(self) -> None:
        for job in FULL_JOBS:
            for result in ("skipped", "failure", "cancelled"):
                with self.subTest(job=job, result=result), self.assertRaises(ValueError):
                    self.needs[job]["result"] = result
                    self.verify()
                self.needs[job]["result"] = "success"
        self.needs["groups"]["outputs"]["full"] = "false"
        with self.assertRaises(ValueError):
            self.verify()

    def test_incomplete_plan_or_changed_source(self) -> None:
        self.needs["groups"]["outputs"]["tested_sha"] = "b" * 40
        with self.assertRaises(ValueError):
            self.verify()
        self.needs["groups"]["outputs"]["tested_sha"] = self.sha
        self.plan["jobs"].pop("windows-trust")
        self.needs["manifest"]["outputs"]["digest"] = hash_json(self.plan)
        with self.assertRaises(ValueError):
            self.verify()

    def test_overlap_or_gap_in_fixture_assignment(self) -> None:
        shards = fixture_plan(ROOT)
        shards["compiler-checking-1"][0] = shards["compiler-checking-2"][0]
        with patch("ci_full.fixture_plan", return_value=shards), self.assertRaises(ValueError):
            full_manifest(self.sha, self.needs["host-compiler"]["outputs"], prepared_production_lint="true")

    def test_incomplete_or_replayed_group(self) -> None:
        job = "linux-compiler-1"
        path = self.reports / ("full-result-1-" + job) / "ci-summary.json"
        self.addCleanup(path.write_bytes, path.read_bytes())
        source = json.loads(path.read_text(encoding="utf-8"))
        changes = (
            {"not_run": ["compiler-checking-1"]}, {"informational_skips": ["unexpected"]}, {"gates": []},
            {"gates": [{**source["gates"][0], "fixture_ids": []}]}, {"tested_sha": "b" * 40},
            {"plan_digest": "0" * 64}, {"group": "compiler-2"},
            {"build_identity": {**source["build_identity"], "compiler_sha256": self.plan["compiler_sha256"]["windows"]}},
        )
        for change in changes:
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                path.write_text(json.dumps({**source, **change}), encoding="utf-8")
                self.verify()
        path.unlink()
        with self.assertRaises(ValueError):
            self.verify()

    def test_wrong_or_missing_docker_result(self) -> None:
        self.needs["docker-site-editor"]["outputs"]["artifact"] = "full-docker-site-editor-18-1"
        with self.assertRaises(ValueError):
            self.verify()
        self.needs["docker-site-editor"]["outputs"]["artifact"] = "full-docker-site-editor-17-1"
        path = self.docker / "result.txt"
        self.addCleanup(path.write_bytes, path.read_bytes())
        path.write_text("returncode=0\nsource_commit=other\nelapsed_s=2\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.verify()
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.verify()

class FullTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = (ROOT / ".github/workflows/ouro-nightly-full.yml").read_text(encoding="utf-8")

    def test_select_process_api_only_for_manual_windows_dispatch(self) -> None:
        sha = "a" * 40
        raw = '{"task":"process-api","platform":"windows"}'
        inputs = event_inputs(raw, "workflow_dispatch")
        for disable_cache in (False, True):
            selected = selection({**inputs, "disable_cache": disable_cache}, sha)
            self.assertEqual(selected, {
                "task": "process-api", "profile": "nightly", "groups": ["process-api"], "platforms": ["windows-latest"],
                "tested_sha": sha, "full": False, "prepared_production_lint": False, "docker": False,
            })
        for event in ("schedule", "push"):
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, "requires a manual dispatch"):
                event_inputs(raw, event)
        with self.assertRaisesRegex(ValueError, "platform=windows"):
            selection({"task": "process-api"}, sha)
        for extra in ({"platform": "linux"}, {"platform": "both"}, {"family": "lint"}, {"independent_bootstrap": True}):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "process-api requires"):
                selection({**inputs, **extra}, sha)
        with self.assertRaisesRegex(ValueError, "reusable Full"):
            selection({**inputs, "source_sha": sha}, sha)

    def test_process_api_uses_the_imported_windows_x64_host_compiler(self) -> None:
        job = ci_gate.workflow_job(self.workflow, "validation")
        field, step = ci_gate.workflow_field, ci_gate.workflow_step
        imported = step(job, "Verify and install host compiler")
        process_api = step(job, "Run bounded process API diagnostics")
        task = field(self.workflow.partition("\njobs:\n")[0], "task", 6)
        self.assertIn("process-api", field(task, "options", 0).strip("[]").split(", "))
        self.assertLess(job.index(imported), job.index(process_api))
        self.assertEqual(field(imported, "if", 8), "${{ !inputs.independent_bootstrap }}")
        self.assertEqual(field(process_api, "if", 8), "${{ needs.groups.outputs.task == 'process-api' }}")
        self.assertNotIn("continue-on-error", process_api)
        command = field(process_api, "run", 8)
        self.assertIn('[ "$RUNNER_OS/$RUNNER_ARCH" != Windows/X64 ]', command)
        self.assertIn("exit 1", command)
        self.assertEqual(command.splitlines()[-1], "python scripts/frontend_host_suite.py "
                         "--compiler _build/c/ouro1 --out _build/frontend_process_api --process-api-only --jobs auto")

    def test_compiler_download_finishes_before_authenticated_import(self):
        job = ci_gate.workflow_job(self.workflow, "validation")
        steps = re.findall(r"^      - name: (.+)$", job, re.MULTILINE)
        download = ci_gate.workflow_step(job, "Download host compiler")
        self.assertRegex(ci_gate.workflow_field(download, "uses", 8), r"^actions/download-artifact@[a-f0-9]{40}(?: #.*)?$")
        self.assertEqual(ci_gate.workflow_field(download, "with", 8),
                         "name: ${{ needs.host-compiler.outputs[format('artifact_{0}', runner.os)] }}\npath: _build/ci")
        self.assertEqual(ci_gate.workflow_field(download, "background", 8), "true")
        start = steps.index("Download host compiler")
        wait = steps.index("Wait for build downloads")
        self.assertLess(steps.index("Checkout"), start)
        for independent in ("Set up validation Python", "Restore cache", "Install check tools"):
            self.assertLess(start, steps.index(independent))
            self.assertLess(steps.index(independent), wait)
        self.assertEqual(ci_gate.workflow_step(job, steps[wait]).strip(), "wait-all:")
        self.assertEqual(steps[wait + 1], "Verify and install host compiler")

    def test_production_lint_producer_follows_the_verified_compiler(self) -> None:
        job = ci_gate.workflow_job(self.workflow, "host-compiler")
        field, step = ci_gate.workflow_field, ci_gate.workflow_step
        names = ("Select host compiler worker budget", "Export compiler with bootstrap evidence", "Restore production lint tools",
                 "Export verified production lint tools", "Wait for compiler upload and lint tool export",
                 "Bind production lint outputs to this OS and attempt", "Upload verified production lint tools",
                 "Save prepared production lint tools")
        positions = [job.index("- name: " + name + "\n") for name in names]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(field(step(job, names[0]), "run", 8), 'python scripts/ci_pr_resources.py >> "$GITHUB_ENV"')
        restore, export, wait, bind, upload, save = (step(job, name) for name in names[2:])
        for action in (restore, export):
            self.assertEqual(field(action, "if", 8), "${{ needs.groups.outputs.prepared_production_lint == 'true' }}")
        self.assertEqual(field(export, "background", 8), "true")
        self.assertEqual(wait.strip(), "wait-all:")
        self.assertEqual(field(export, "run", 8),
                         'python scripts/ci_prepared_tools.py export --family production-lint '
                         '--archive _build/ci/prepared/production-lint.zip --tested-sha "$TESTED_SHA" --github-output "$GITHUB_OUTPUT"')
        self.assertEqual(field(export, "TESTED_SHA", 10), "${{ needs.groups.outputs.tested_sha }}")
        self.assertEqual(field(export, "OURO_CACHE_DIR", 10), "_cache/lint")
        self.assertEqual(field(bind, "LINT_ARTIFACT", 10), "${{ steps.lint-bundle.outputs.artifact }}-${{ runner.os }}-${{ runner.arch }}")
        self.assertEqual(field(bind, "LINT_SHA256", 10), "${{ steps.lint-bundle.outputs.sha256 }}")
        for platform in ("Linux", "Windows"):
            for value in ("artifact", "sha256"):
                self.assertEqual(field(job, f"production_lint_{value}_{platform}", 6),
                                 "${{ steps.lint-producer.outputs." + f"{value}_{platform}" + " }}")
        self.assertEqual(field(upload, "name", 10), "${{ steps.lint-producer.outputs[format('artifact_{0}', runner.os)] }}")
        self.assertEqual(field(upload, "path", 10), "_build/ci/prepared/production-lint.zip")
        self.assertEqual(field(upload, "if-no-files-found", 10), "error")
        self.assertNotIn("restore-keys:", restore)
        self.assertEqual(field(restore, "key", 10), "ouro-full-lint-tools-v1-${{ runner.os }}-${{ runner.arch }}-"
                         "${{ steps.inputs.outputs.key }}-${{ needs.groups.outputs.suite_cache_digest }}")
        for action in (restore, save):
            self.assertEqual(field(action, "path", 10), "_cache/lint/native-tools")
        self.assertEqual(field(save, "if", 8),
                         "${{ steps.lint-producer.outcome == 'success' && !inputs.source_sha && "
                         "(github.event_name == 'schedule' || github.event_name == 'workflow_dispatch') && "
                         "(github.ref == 'refs/heads/main' || github.ref == 'refs/heads/master') && "
                         "steps.lint-tools-cache.outputs.cache-primary-key != '' && steps.lint-tools-cache.outputs.cache-matched-key == '' }}")
        self.assertEqual(field(save, "key", 10), "${{ steps.lint-tools-cache.outputs.cache-primary-key }}")

    def test_only_production_rows_install_the_same_run_packet(self) -> None:
        job = ci_gate.workflow_job(self.workflow, "validation")
        field, step = ci_gate.workflow_field, ci_gate.workflow_step
        names = ("Require this platform's production lint packet", "Download verified production lint tools", "Wait for build downloads",
                 "Verify and install host compiler", "Verify and install production lint tools", "Run profile")
        positions = [job.index("- name: " + name + "\n") for name in names]
        self.assertEqual(positions, sorted(positions))
        require, download, _wait, _compiler, install, run = (step(job, name) for name in names)
        self.assertEqual(field(require, "if", 8),
                         "${{ needs.groups.outputs.prepared_production_lint == 'true' && startsWith(matrix.group, 'lint-production-') }}")
        self.assertIn('prepared-production-lint-$GITHUB_RUN_ID-${BASH_REMATCH[1]}-$RUNNER_OS-$RUNNER_ARCH', field(require, "run", 8))
        self.assertIn('^full-host-compiler-$RUNNER_OS-$GITHUB_RUN_ID-([1-9][0-9]*)$', field(require, "run", 8))
        for action in (download, install):
            self.assertEqual(field(action, "if", 8), "${{ steps.lint-packet.outcome == 'success' }}")
            self.assertNotIn("continue-on-error", action)
        self.assertEqual(field(download, "background", 8), "true")
        self.assertEqual(field(download, "with", 8),
                         "name: ${{ needs.host-compiler.outputs[format('production_lint_artifact_{0}', runner.os)] }}\npath: _build/ci/prepared")
        self.assertEqual(field(install, "LINT_SHA256", 10),
                         "${{ needs.host-compiler.outputs[format('production_lint_sha256_{0}', runner.os)] }}")
        self.assertEqual(field(install, "GATE_NAMES", 10), '${{ format(\'["{0}"]\', matrix.group) }}')
        self.assertEqual(field(install, "TESTED_SHA", 10), "${{ needs.groups.outputs.tested_sha }}")
        self.assertEqual(field(install, "run", 8),
                         'python scripts/ci_prepared_tools.py import --family production-lint '
                         '--archive _build/ci/prepared/production-lint.zip --sha256 "$LINT_SHA256" '
                         '--gates-json "$GATE_NAMES" --tested-sha "$TESTED_SHA"')
        self.assertEqual(field(run, "OURO_CI_PREPARED_LINT", 10), "${{ steps.lint-import.outcome == 'success' && '1' || '0' }}")
        self.assertEqual(field(run, "if", 8), "${{ needs.groups.outputs.task == 'validate' }}")
        self.assertNotIn("_cache/lint/native-tools", job)

    def test_aggregate_downloads_are_isolated_and_join_before_verification(self):
        job = ci_gate.workflow_job(self.workflow, "full-validation")
        marker = "\n      - parallel:\n"
        self.assertEqual(job.count(marker), 1)
        before, children = job.split(marker)
        children, after = children.split("\n      - ", 1)
        self.assertLess(before.index("- name: Require completed Full jobs"), before.index("- name: Download required manifest"))
        self.assertTrue(after.startswith("name: Require exact coverage for both platforms\n"))
        steps = "\n".join(line[4:] for line in children.splitlines())
        expected = {"Download completed group results": "pattern: full-result-*\npath: _build/ci/full-results",
                    "Download Docker result": "name: ${{ needs.docker-site-editor.outputs.artifact }}\npath: _build/ci/full-docker"}
        self.assertCountEqual(re.findall(r"^      - (.+)$", steps, re.MULTILINE), ["name: " + name for name in expected])
        for name, inputs in expected.items():
            action = ci_gate.workflow_step(steps, name)
            fields = ("id", "uses", "with") if name == "Download completed group results" else ("uses", "with")
            self.assertCountEqual(re.findall(r"^        ([a-z-]+):", action, re.MULTILINE), fields)
            self.assertRegex(ci_gate.workflow_field(action, "uses", 8), r"^actions/download-artifact@[a-f0-9]{40}(?: #.*)?$")
            self.assertEqual(ci_gate.workflow_field(action, "with", 8), inputs)

    def test_scheduled_shard_measurements_follow_strict_verification(self):
        job = ci_gate.workflow_job(self.workflow, "full-validation")
        proof = ci_gate.workflow_step(job, "Require exact coverage for both platforms")
        incident = ci_gate.workflow_step(job, "Report incomplete Full")
        download = ci_gate.workflow_step(job, "Download Linux shard results for diagnostics")
        summary = ci_gate.workflow_step(job, "Report scheduled Linux shard measurements")
        order = [job.index(step) for step in (proof, incident, download, summary)]
        self.assertEqual(order, sorted(order))
        self.assertEqual(ci_gate.workflow_field(incident, "if", 8), "${{ failure() || cancelled() }}")
        self.assertEqual(ci_gate.workflow_field(download, "if", 8),
                         "${{ failure() && !cancelled() && github.event_name == 'schedule' && !inputs.source_sha && "
                         "steps.checkout.outcome == 'success' && steps.group-results.outcome != 'success' }}")
        self.assertEqual(ci_gate.workflow_field(download, "with", 8),
                         "pattern: full-result-${{ github.run_attempt }}-linux-compiler-*\npath: _build/ci/linux-shard-results")
        self.assertEqual(ci_gate.workflow_field(summary, "if", 8),
                         "${{ !cancelled() && github.event_name == 'schedule' && !inputs.source_sha }}")
        self.assertEqual(ci_gate.workflow_field(summary, "OURO_CI_PLAN_DIGEST", 10), "${{ needs.manifest.outputs.digest }}")
        self.assertEqual(ci_gate.workflow_field(summary, "OURO_CI_COMPILER_SHA256", 10),
                         "${{ needs.host-compiler.outputs.sha256_Linux }}")
        self.assertEqual(ci_gate.workflow_field(summary, "RESULTS_DIR", 10),
                         "${{ steps.group-results.outcome == 'success' && '_build/ci/full-results' || '_build/ci/linux-shard-results' }}")
        command = ci_gate.workflow_field(summary, "run", 8)
        self.assertIn('scripts/compiler_shards.py --collect-results "$RESULTS_DIR" --out "$path"', command)
        self.assertIn('"$GITHUB_STEP_SUMMARY"', command)


class PortableIntelTests(unittest.TestCase):
    def test_select_only_the_manual_intel_diagnostic(self) -> None:
        sha = "a" * 40
        raw = '{"task":"portable-intel"}'
        inputs = event_inputs(raw, "workflow_dispatch")
        self.assertEqual(selection(inputs, sha), {
            "task": "portable-intel", "profile": "nightly", "groups": [], "platforms": ["macos-26-intel"],
            "tested_sha": sha, "full": False, "prepared_production_lint": False, "docker": False,
        })
        for event in ("schedule", "push"):
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, "requires a manual dispatch"):
                event_inputs(raw, event)
        for extra in ({"source_sha": sha}, {"family": "trust"}, {"platform": "linux"}, {"platform": "windows"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                selection({**inputs, **extra}, sha)

    def test_intel_diagnostic_runs_the_portable_checks_at_the_triggering_commit(self) -> None:
        from ci_gate import workflow_field, workflow_job, workflow_needs, workflow_step

        full = (ROOT / ".github/workflows/ouro-nightly-full.yml").read_text(encoding="utf-8")
        ci = (ROOT / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8")
        diagnostic = workflow_job(full, "portable-intel")
        portable = workflow_job(ci, "portable-kernel-smoke")
        self.assertEqual(workflow_needs(diagnostic), {"groups"})
        self.assertEqual(workflow_field(diagnostic, "if", 4),
                         "${{ github.event_name == 'workflow_dispatch' && !inputs.source_sha && "
                         "inputs.task == 'portable-intel' && needs.groups.outputs.task == 'portable-intel' }}")
        self.assertEqual(workflow_field(diagnostic, "runs-on", 4), "macos-26-intel")
        self.assertEqual(workflow_field(diagnostic, "permissions", 4), "contents: read")
        self.assertEqual(workflow_field(diagnostic, "cache-mode", 4), "none")
        self.assertNotRegex(diagnostic, r"actions/cache|pr-compiler-cache|continue-on-error")
        self.assertNotIn("portable-intel", workflow_needs(workflow_job(full, "full-validation")))
        self.assertEqual(workflow_field(workflow_step(diagnostic, "Checkout"), "ref", 10), "${{ github.sha }}")
        identity = workflow_field(workflow_step(diagnostic, "Verify the Intel checkout"), "run", 8)
        for check in ("$RUNNER_ARCH != X64", "$(uname -m) != x86_64", '$(git rev-parse HEAD) != "$GITHUB_SHA"'):
            self.assertIn(check, identity)

        build = workflow_step(diagnostic, "Build and verify the portable compiler")
        suite = workflow_step(diagnostic, "Run portable kernel hardening")
        self.assertEqual(workflow_field(build, "OURO_CACHE", 10), '"0"')
        self.assertEqual(workflow_field(build, "run", 8),
                         workflow_field(workflow_step(portable, "Run checks"), "run", 8).splitlines()[-1])
        self.assertEqual(workflow_field(suite, "run", 8),
                         workflow_field(workflow_step(portable, "Run portable kernel hardening"), "run", 8))
        for step in (build, suite):
            self.assertEqual(workflow_field(step, "if", 8), "")
        budget = "Select macOS worker budget"
        self.assertEqual(workflow_step(diagnostic, budget).strip(), workflow_step(portable, budget).strip())
        self.assertEqual(workflow_field(workflow_step(diagnostic, "Upload portable reports"), "name", 10),
                         "portable-intel-${{ github.run_id }}-${{ github.run_attempt }}")


class BootstrapWorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}))
        self.sha = "a" * 40
        self.selected = {"fixture": "compiler inputs"}
        self.key = hash_json(self.selected)
        self.binary = "c" * 64
        self.dirs = [self.root / str(n) for n in workers.WORKERS]
        for directory, count in zip(self.dirs, workers.WORKERS, strict=True):
            stages = ["c0", "bridge", "bridge2", "p1", "p2"]
            phases = [{"phase": stage, "pass": True, "commands": [
                {"label": "frontend", "status": "ok", "returncode": 0, "started_s": i, "finished_s": i + 0.9}]} for i, stage in enumerate(stages)]
            if count == 4:
                phases[2]["commands"][0]["finished_s"] -= 0.2
                phases[3]["commands"][0]["started_s"] += 0.1
            probes = ["accept-" + Path(entry).stem for entry in workers.bootstrap.ACCEPTANCE_ROOTS]
            phases[-1]["commands"].extend({"label": name, "status": "ok", "returncode": int(name == "behavior-bad"),
                                          "started_s": 4.1, "finished_s": 4.8} for name in (*probes, "abi-laws", "behavior-good", "behavior-bad"))
            chain = {"kind": workers.bootstrap.KIND, "pass": True, "changed_inputs": [], "workers": count, "requested_workers": count,
                     "peak_allocated_workers": count, "key": self.key, "binary_sha256": self.binary, "elapsed_s": 5.0, "phases": phases,
                     "complete_generated_c_comparison": {name: {"p1_sha256": "d" * 64, "p2_sha256": "d" * 64}
                                                         for name in ("driver_u.c", "backend_u.c")}}
            cold = {"cache": "miss", "reason": "cache_disabled", "source": "bootstrap", "stage_span_s": 2.0, "verification_s": 0.05}
            timing = {"kind": "ouro.compiler-build-timing.v1", "status": "ok", "elapsed_s": 6.0 if count == 2 else 5.7, "build_s": 5.4,
                      "outer_cache_hit": False, "current": {**cold, "input_key": self.key, "binary_sha256": self.binary}, "historical": cold}
            write_json_atomic(directory / "chain/report.json", chain)
            write_json_atomic(directory / "build-timing.json", timing)
            sample = {"kind": workers.KIND, "status": "verified", "tested_sha": self.sha, "run_id": "17", "run_attempt": "3",
                      "workers": count, "available_workers": count, "phases": stages, "input_key": self.key, "historical_key": str(count) * 64,
                      "host": {"image": "20260101", "image_os": "ubuntu24"}, "arch": "X64", "cpu_capacity": 4, "cpu_model": "fixture CPU",
                      "resources": {"returncode": 0, "measurement": {"proc_tree_peak_kb": 2048 * count, "terminated_for_budget": False}},
                      "report_sha256": sha256_file(directory / "chain/report.json"), "timing_sha256": sha256_file(directory / "build-timing.json")}
            write_json_atomic(directory / "sample.json", sample)

    def test_pair_and_manual_routing(self):
        output = workers.compare(*self.dirs)
        for expected in ("| 2 | 6.00 |", "| 4 | 5.70 |", "| 4 minus 2 | -0.30 s (-5.0%) | -0.20 | -0.10 | +4.0 |", self.sha):
            self.assertIn(expected, output)
        for platform in ("both", "linux"):
            plan = selection({"task": "bootstrap-workers", "platform": platform}, self.sha)
            self.assertEqual((plan["full"], plan["docker"], plan["groups"], plan["platforms"]), (False, False, [], ["ubuntu-latest"]))
        for inputs in ({"source_sha": self.sha}, {"family": "trust"}, {"platform": "windows"}):
            with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                selection({"task": "bootstrap-workers", **inputs}, self.sha)
        with self.assertRaises(ValueError):
            event_inputs('{"task":"bootstrap-workers"}', "schedule")

    def test_cold_comparison_is_isolated_from_full_validation(self):
        from ci_gate import workflow_field, workflow_job, workflow_needs

        workflow = (ROOT / ".github/workflows/ouro-nightly-full.yml").read_text(encoding="utf-8")
        benchmark = workflow_job(workflow, "bootstrap-workers")
        self.assertEqual(workflow_field(benchmark, "if", 4),
                         "${{ github.event_name == 'workflow_dispatch' && !inputs.source_sha && needs.groups.outputs.task == 'bootstrap-workers' }}")
        self.assertEqual(workflow_field(benchmark, "workers", 8), "[2, 4]")
        self.assertEqual(workflow_field(benchmark, "OURO_CACHE", 6), '"0"')
        self.assertNotIn("actions/cache/", benchmark)
        self.assertEqual(workflow_needs(workflow_job(workflow, "bootstrap-comparison")), {"bootstrap-workers"})
        for job in ("host-compiler", "validation"):
            self.assertIn("needs.groups.outputs.groups != '[]'", workflow_field(workflow_job(workflow, job), "if", 4))

    def test_mismatched_sha_attempt_host_workers_and_cache(self):
        directory = self.dirs[1]
        sample_path = directory / "sample.json"
        sample = workers.read_result(sample_path)
        for change in ({"tested_sha": "0" * 40}, {"run_id": "18"}, {"run_attempt": "2"}, {"workers": 2}, {"available_workers": 2},
                       {"input_key": "0" * 64}, {"historical_key": "2" * 64}, {"cpu_capacity": 2}, {"cpu_model": "different"}, {"host": {"image": "other"}},
                       {"report_sha256": "0" * 64}, {"timing_sha256": "0" * 64}, {"status": "incomplete"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                write_json_atomic(sample_path, {**sample, **change})
                workers.compare(*self.dirs)
        write_json_atomic(sample_path, sample)
        timing_path = directory / "build-timing.json"
        timing = workers.read_result(timing_path)
        for changes in ({"outer_cache_hit": True}, {"status": "failed"}, {"current": {**timing["current"], "cache": "hit"}},
                        {"historical": {**timing["historical"], "reason": "verified"}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                write_json_atomic(timing_path, {**timing, **changes})
                write_json_atomic(sample_path, {**sample, "timing_sha256": sha256_file(timing_path)})
                workers.compare(*self.dirs)

    def test_missing_probes_wrong_effective_counts_and_c_drift(self):
        directory = self.dirs[1]
        sample = workers.read_result(directory / "sample.json")
        path = directory / "chain/report.json"
        chain = workers.read_result(path)
        incomplete = deepcopy(chain["phases"])
        incomplete[-1]["commands"].pop()
        different = {name: {"p1_sha256": "e" * 64, "p2_sha256": "e" * 64} for name in chain["complete_generated_c_comparison"]}
        for changes in ({"peak_allocated_workers": 2}, {"workers": 2}, {"requested_workers": 2}, {"pass": False},
                        {"phases": incomplete}, {"phases": chain["phases"][1:]}, {"complete_generated_c_comparison": different}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                write_json_atomic(path, {**chain, **changes})
                write_json_atomic(directory / "sample.json", {**sample, "report_sha256": sha256_file(path)})
                workers.compare(*self.dirs)
        path.unlink()
        with self.assertRaises(ValueError):
            workers.compare(*self.dirs)

    def test_capped_runner_fails_before_build(self):
        env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
               "GITHUB_SHA": self.sha, "GITHUB_RUN_ID": "17", "GITHUB_RUN_ATTEMPT": "3"}
        with (patch.dict(os.environ, env), patch.object(workers.sys, "platform", "linux"), patch.object(workers, "ROOT", self.root),
              patch.object(workers, "checked_commit", return_value=self.sha), patch.object(workers, "cpu_capacity", return_value=2),
              patch.object(workers, "host_identity", return_value={"image": "20260101", "image_os": "ubuntu24"}),
              patch.object(workers.ouro_build, "load_config", return_value=SimpleNamespace(values={"jobs": 4})),
              patch.object(workers.bootstrap, "bootstrap_worker_plan", return_value=(2, 2, None, None)),
              patch.object(workers, "run_measured") as build):
            with self.assertRaisesRegex(ValueError, "requested 4 workers but this runner grants 2"):
                workers.run(4)
            build.assert_not_called()
        self.assertEqual(workers.read_result(self.root / "_build/bootstrap/sample.json")["status"], "incomplete")

    def test_record_uses_verified_compiler_and_current_hosted_attempt(self):
        count = 2
        source = self.dirs[0]
        out = self.root / "_build/bootstrap"
        work = out / "chain"
        usage = workers.read_result(source / "sample.json")["resources"]
        host = {"image": "20260101", "image_os": "ubuntu24"}
        env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
               "GITHUB_SHA": self.sha, "GITHUB_RUN_ID": "17", "GITHUB_RUN_ATTEMPT": "3"}

        def fake_build(command, **kwargs):
            self.assertEqual(command[1:], ["scripts/ouro_build.py", "build", "--jobs", "2", "--no-cache", "--bootstrap-report", str(out / "build-timing.json")])
            self.assertEqual((kwargs["cwd"], kwargs["budget_kb"]), (self.root, None))
            write_json_atomic(work / "report.json", workers.read_result(source / "chain/report.json"))
            write_json_atomic(work / "inputs.json", {"roots": {"bridge2": "historical/bridge2"}})
            write_json_atomic(out / "build-timing.json", workers.read_result(source / "build-timing.json"))
            write_json_atomic(self.root / "_build/c/ouro1.bootstrap.json", {"work": str(work), "report_sha256": sha256_file(work / "report.json")})
            return usage

        with (patch.dict(os.environ, env), patch.object(workers.sys, "platform", "linux"), patch.object(workers, "ROOT", self.root),
              patch.object(workers, "checked_commit", return_value=self.sha), patch.object(workers, "cpu_capacity", return_value=4),
              patch.object(workers, "host_identity", return_value=host), patch.object(workers, "linux_cpu_model", return_value="fixture CPU"),
              patch.object(workers.ouro_build, "load_config", return_value=SimpleNamespace(values={"jobs": count})),
              patch.object(workers.bootstrap, "bootstrap_worker_plan", return_value=(count, count, None, None)),
              patch.object(workers.bootstrap, "current_inputs", return_value=self.selected),
              patch.object(workers.bootstrap, "historical_key", return_value="2" * 64) as key,
              patch.object(workers.bootstrap, "installed_current", return_value=True) as verified,
              patch.object(workers, "run_measured", side_effect=fake_build)):
            workers.run(count)
            self.assertIn("-0.30 s", workers.compare(out, self.dirs[1]))
            key.assert_called_once_with(self.selected, count, host=host)
            for other in ({"GITHUB_RUN_ID": "18"}, {"GITHUB_RUN_ATTEMPT": "4"}):
                with patch.dict(os.environ, other), self.assertRaisesRegex(ValueError, "this checkout and run attempt"):
                    workers.compare(out, self.dirs[1])
            verified.return_value = False
            with self.assertRaisesRegex(ValueError, "failed verification"):
                workers.run(count)
            self.assertEqual(workers.read_result(out / "sample.json")["status"], "incomplete")


def evidence_tests() -> None:
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(case)
                              for case in (FullAdmissionTests, FullTransferTests, PortableIntelTests, BootstrapWorkerTests))
    if not unittest.TextTestRunner(verbosity=0).run(suite).wasSuccessful():
        raise ValueError("Full admission self-tests failed")


if __name__ == "__main__":
    unittest.main()
