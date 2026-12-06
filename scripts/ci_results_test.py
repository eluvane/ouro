"""Regression tests for the CI plan and result boundary."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import ci_gate
from ci_plan import PR_MATRIX_OUTPUTS, PR_WORKFLOW_JOBS, pr_matrix_row
import ci_policy_receipt
import ci_results
from compiler_shards import FIXTURE_REPORT_KIND
from repo_support import hash_json


class HostedResultTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.gate = "compiler-checking-1"
        self.fixture = "tests/fixture.ouro"
        self.inventory = {self.gate: [self.fixture], "compiler-checking-2": ["tests/other.ouro"]}
        self.enterContext(patch("compiler_shards.fixture_plan", return_value=self.inventory))
        self.group = "compiler-1"
        self.sha = "a" * 40
        self.key = "b" * 64
        self.archive = "c" * 64
        jobs = {name: {"gate_ids": [], "fixture_ids": [], "workflow_job": name, "compiler_required": False}
                for name in ("paths", "host-compiler")}
        jobs[self.group] = {"gate_ids": [self.gate], "fixture_ids": [self.fixture],
                            "workflow_job": "quick-firewall", "compiler_required": True}
        flags = dict.fromkeys(ci_results.SELECTION_FLAGS, False)
        flags.update(core=True, host_compiler=True, compiler_matrix_required=True, direct_required=True)
        self.plan = {
            "schema_version": 1, "tested_sha": self.sha, "base_sha": "d" * 40, "policy_digest": "1" * 64,
            "inventory_digest": "2" * 64, "selection_key": "3" * 64, "selection_reason": "compiler fixture changed",
            "compiler_input_key": self.key, "selected_gate_ids": [self.gate], "selected_fixture_ids": [self.fixture],
            "required_jobs": list(jobs), "jobs": jobs, "selection_flags": flags,
            "prepared_tools_mode": "enabled", "prepared_consumers": {family: [] for family in ci_results.FAMILIES},
            "workflow_jobs": sorted(PR_WORKFLOW_JOBS),
            "not_applicable_jobs": {"site": "no site changes"}, "not_applicable_gates": {"fmt": "no formatter changes"},
        }
        self.digest = hash_json(self.plan)
        self.needs = {
            **{job: {"result": "skipped"} for job in PR_WORKFLOW_JOBS},
            "paths": {"result": "success", "outputs": {
                "plan_digest": self.digest, "selection_key": self.plan["selection_key"], "compiler_input_key": self.key,
                **{name: json.dumps(value) for name, value in flags.items()},
            }},
            "host-compiler": {"result": "success", "outputs": {"key": self.key, "sha256": self.archive}},
            "quick-firewall": {"result": "success"},
        }
        self.publish_matrices(self.plan, self.needs)
        self.row = {"name": self.gate, "blocking": True, "returncode": 0, "status": "pass", "fixture_ids": [self.fixture]}
        self.report = {
            "kind": ci_results.REPORT_KIND, "job_id": self.group, "workflow_job": "quick-firewall", "group": self.group, "profile": "pr",
            "tested_sha": self.sha, "plan_digest": self.digest,
            "build_identity": {"run_id": "234", "run_attempt": "1", "compiler_sha256": self.archive},
            "pass": True, "not_run": [], "blocking_failures": [], "informational_skips": [], "preparation": [], "gates": [self.row],
        }

    def publish_matrices(self, plan, needs):
        for owner, output in PR_MATRIX_OUTPUTS.items():
            rows = [pr_matrix_row(name, job["gate_ids"], plan["prepared_consumers"], plan["prepared_tools_mode"]) for name, job in plan["jobs"].items()
                    if job["workflow_job"] == owner]
            needs["paths"]["outputs"][output] = json.dumps({"include": rows})

    def record(self, report, attempt=1, group=None):
        directory = self.directory / f"ci-result-{attempt}-{group or self.group}"
        directory.mkdir(exist_ok=True)
        (directory / "ci-summary.json").write_text(json.dumps(report), encoding="utf-8")

    def verify(self, *, plan=None, needs=None, attempt=1, digest=None):
        ci_results.verify_plan(self.plan if plan is None else plan, self.needs if needs is None else needs,
                               self.directory, tested_sha=self.sha, digest=self.digest if digest is None else digest,
                               run_id="234", run_attempt=attempt)

    def test_selected_job_requires_an_artifact(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            self.verify()
        self.record(self.report)
        self.verify()
        self.record(self.report, group="other")
        with self.assertRaisesRegex(ValueError, "unplanned"):
            self.verify()

    def test_external_jobs_and_producer(self):
        self.record(self.report)
        for job, state in (("quick-firewall", "failure"), ("paths", "cancelled"), ("host-compiler", "skipped"),
                           ("quick-firewall", "timed_out"), ("quick-firewall", "unknown"), ("site", "success")):
            with self.subTest(job=job, state=state), self.assertRaisesRegex(ValueError, "GitHub result"):
                self.verify(needs={**self.needs, job: {"result": state}})
        with self.assertRaises(ValueError) as terminal:
            self.verify(needs={**self.needs, "host-compiler": {"result": "failure"}, "quick-firewall": {"result": "skipped"}})
        self.assertIn("host-compiler:", str(terminal.exception))
        self.assertIn("quick-firewall:", str(terminal.exception))
        missing = dict(self.needs)
        del missing["site"]
        with self.assertRaisesRegex(ValueError, "GitHub job results"):
            self.verify(needs=missing)
        for key in ("key", "sha256"):
            changed = deepcopy(self.needs)
            changed["host-compiler"]["outputs"][key] = "d" * 64
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.verify(needs=changed)

    def test_paths_outputs_must_include_exact_selection_flags(self):
        self.record(self.report)
        for value in (None, "true", "False", False, ""):
            needs = deepcopy(self.needs)
            if value is None:
                del needs["paths"]["outputs"]["site"]
            else:
                needs["paths"]["outputs"]["site"] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "site"):
                self.verify(needs=needs)

    def test_portable_plan_requires_a_successful_macos_job(self):
        selection = ci_gate.PathSelection("pr", True, False, False, False, (), portable=True,
                                          gates=("python-syntax", "kernel-hardening"), reason="portable kernel budgets")
        with patch.object(ci_gate, "compiler_input_key", return_value=self.key):
            plan, outputs = ci_gate.hosted_plan(selection, "d" * 40, self.sha, pr_head=None, dependency_review=False)
        needs = {name: {"result": "skipped"} for name in PR_WORKFLOW_JOBS}
        for name, job in plan["jobs"].items():
            needs[job["workflow_job"]] = {"result": "success"}
            if job["gate_ids"]:
                identity = dict(self.report["build_identity"], compiler_sha256=self.archive if job["compiler_required"] else None)
                rows = [{"name": gate, "blocking": True, "returncode": 0, "status": "pass"} for gate in job["gate_ids"]]
                self.record(dict(self.report, job_id=name, workflow_job=job["workflow_job"], group=name, gates=rows,
                                 build_identity=identity, plan_digest=outputs["plan_digest"]), group=name)
        needs["paths"]["outputs"] = {k: v if isinstance(v, str) else json.dumps(v) for k, v in outputs.items()}
        needs["host-compiler"]["outputs"] = {"key": self.key, "sha256": self.archive}
        self.verify(plan=plan, needs=needs, digest=outputs["plan_digest"])
        for result in ("abandoned", "failure", "timed_out", "cancelled", "skipped"):
            needs["portable-kernel-smoke"] = {"result": result}
            with self.subTest(result=result), self.assertRaisesRegex(ValueError, "portable-kernel-smoke: required GitHub result success"):
                self.verify(plan=plan, needs=needs, digest=outputs["plan_digest"])

    def test_matrices_require_exact_groups_gates_and_boolean_tool_flags(self):
        self.record(self.report)
        row = json.loads(self.needs["paths"]["outputs"]["direct_matrix"])["include"][0]
        for output, matrix in (
            ("direct_matrix", {"include": []}), ("direct_matrix", {"include": [row, row]}),
            ("prepared_collector_matrix", {"include": [row]}), ("direct_matrix", {"include": [dict(row, group="compiler-2")]}),
            ("direct_matrix", {"include": [dict(row, gates=[])]}), ("direct_matrix", {"include": [dict(row, test=0)]}),
            ("direct_matrix", {"include": [dict(row, collector=True)]}), ("direct_matrix", {"include": [row], "other": [1]}),
            ("direct_matrix", {"include": [dict(row, prepared_tools_mode="with-smith")]}),
        ):
            needs = deepcopy(self.needs)
            needs["paths"]["outputs"][output] = json.dumps(matrix)
            with self.subTest(output=output, matrix=matrix), self.assertRaisesRegex(ValueError, output):
                self.verify(needs=needs)
        for output in PR_MATRIX_OUTPUTS.values():
            needs = deepcopy(self.needs)
            del needs["paths"]["outputs"][output]
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, output):
                self.verify(needs=needs)

    def test_misrouted_plan_is_not_evidence_for_a_different_matrix(self):
        plan, needs = deepcopy(self.plan), deepcopy(self.needs)
        owner = "prepared-collector"
        plan["jobs"][self.group]["workflow_job"] = owner
        needs[owner], needs["quick-firewall"] = needs["quick-firewall"], needs[owner]
        plan["selection_flags"].update(direct_required=False, prepared_required=True, prepared_collector_required=True)
        digest = hash_json(plan)
        needs["paths"]["outputs"].update(plan_digest=digest, **{k: json.dumps(v) for k, v in plan["selection_flags"].items()})
        self.publish_matrices(plan, needs)
        self.record(dict(self.report, workflow_job=owner, plan_digest=digest))
        with self.assertRaisesRegex(ValueError, "expected workflow job quick-firewall"):
            self.verify(plan=plan, needs=needs, digest=digest)

    def test_native_fixture_assignment_is_independent_of_plan_and_report(self):
        self.inventory[self.gate] = ["tests/actual.ouro"]
        self.record(self.report)
        with self.assertRaisesRegex(ValueError, "ordered fixture"):
            self.verify()

    def test_projected_policy_requires_the_current_parent_and_plan(self):
        digest = "d" * 64
        job = "checks"
        child = "github-workflow-gate"
        path = ci_policy_receipt.PARENT_REPORT.as_posix()
        parent = {"name": "host-bound-inventory", "blocking": True, "status": "pass", "returncode": 0,
                  "native_policy_sha256": digest}
        command = ["python", "scripts/ci_policy_receipt.py", "--gate", child, "--report", path, "--sha256", digest,
                   "--plan-digest", self.digest, "--out", ci_policy_receipt.PROFILES[child][1]]
        origin = {"gate": parent["name"], "profile": ci_policy_receipt.PARENT_PROFILE, "report": path,
                  "report_sha256": digest, "tool_sha256": self.archive, "plan_digest": self.digest,
                  "tested_sha": self.sha, "run_id": "234", "run_attempt": "1"}
        result = {"name": child, "blocking": True, "status": "pass", "returncode": 0, "command": command,
                  "native_policy_source": origin}
        def verify(rows):
            ci_results.check_report(dict(self.report, job_id=job, gates=rows), job,
                                    {"gate_ids": [row["name"] for row in rows], "fixture_ids": []},
                                    tested_sha=self.sha, plan_digest=self.digest, run_id="234", run_attempt="1",
                                    compiler_sha256=self.archive)

        verify([parent, result])
        verify([{"name": child, "blocking": True, "status": "pass", "returncode": 0}])
        for rows in ([result], [dict(parent, native_policy_sha256=None), result], [parent, dict(result, command=[])],
                     [parent, dict(result, command=[*command[:7], "e" * 64, *command[8:]])],
                     [parent, dict(result, native_policy_source=None)],
                     [parent, dict(result, native_policy_source={**origin, "report_sha256": "e" * 64})],
                     [parent, dict(result, native_policy_source={**origin, "plan_digest": "e" * 64})],
                     [parent, dict(result, native_policy_source={**origin, "run_attempt": "2"})]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                verify(rows)

    def test_rerun_checks_prepared_archives(self):
        plan = deepcopy(self.plan)
        needs = deepcopy(self.needs)
        owner = "prepared-test-collector"
        plan["jobs"][self.group]["workflow_job"] = owner
        second = "compiler-2"
        plan["jobs"][second] = dict(plan["jobs"][self.group], gate_ids=["compiler-checking-2"], fixture_ids=["tests/other.ouro"])
        plan["selected_gate_ids"].append("compiler-checking-2")
        plan["selected_fixture_ids"].append("tests/other.ouro")
        needs["quick-firewall"]["result"] = "skipped"
        needs[owner] = {"result": "success"}
        tools = {"test": "1" * 64, "collector": "2" * 64}
        for family, archive in tools.items():
            producer = f"prepare-{family}"
            plan["jobs"][producer] = dict(plan["jobs"]["host-compiler"], workflow_job=producer, compiler_required=True)
            plan["prepared_consumers"][family] = [self.group, second]
            needs[producer] = {"result": "success", "outputs": {"sha256": archive}}
        plan["required_jobs"] = list(plan["jobs"])
        plan["selection_flags"].update(direct_required=False, prepared_required=True, prepared_test_collector_required=True,
                                       prepare_test=True, prepare_collector=True)
        self.publish_matrices(plan, needs)
        digest = hash_json(plan)
        needs["paths"]["outputs"].update(plan_digest=digest, **{k: json.dumps(v) for k, v in plan["selection_flags"].items()})
        for group in (self.group, second):
            entry = plan["jobs"][group]
            self.record(dict(self.report, job_id=group, workflow_job=owner, group=group, plan_digest=digest,
                             gates=[dict(self.row, name=entry["gate_ids"][0], fixture_ids=entry["fixture_ids"])],
                             build_identity=dict(self.report["build_identity"], prepared_tools=tools)), group=group)
        self.verify(plan=plan, needs=needs, digest=digest, attempt=2)
        for name, result in ((owner, "skipped"), (owner, "failure"), ("prepare-test", "skipped"), ("prepared-all", "success")):
            with self.subTest(name=name, result=result), self.assertRaisesRegex(ValueError, "GitHub result"):
                self.verify(plan=plan, needs={**needs, name: {"result": result}}, digest=digest, attempt=2)
        needs["prepare-test"]["outputs"]["sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "build identity"):
            self.verify(plan=plan, needs=needs, digest=digest, attempt=2)

    def test_smith_gate_must_report_the_archive_it_consumed(self):
        archive = "d" * 64
        for gate in ("ouro-smith", "ouro-smith-nightly"):
            with self.subTest(gate=gate):
                job = {"gate_ids": [gate], "fixture_ids": []}
                row = {"name": gate, "blocking": True, "returncode": 0, "status": "pass"}
                report = {**self.report, "gates": [row], "build_identity":
                          {**self.report["build_identity"], "prepared_tools": {"smith": archive}}}
                kwargs = dict(tested_sha=self.sha, plan_digest=self.digest, run_id="234", run_attempt="1",
                              compiler_sha256=self.archive, prepared_tools={"smith": archive},
                              surface_cases=ci_results.smith_surface_cases([gate]))
                for fields in ({}, {"prepared_tool_archive_sha256": "e" * 64}):
                    with self.assertRaisesRegex(ValueError, "Smith archive"):
                        ci_results.check_report(dict(report, gates=[{**row, **fields}]), self.group, job, **kwargs)
                row["prepared_tool_archive_sha256"] = archive
                with self.assertRaisesRegex(ValueError, "surface seed cases differ"):
                    ci_results.check_report(report, self.group, job, **kwargs)
                profile = "pr" if gate == "ouro-smith" else "nightly"
                cases = dict.fromkeys(kwargs["surface_cases"][gate], 1)
                native = {"kind": "ouro.smith-report.v1", "pass": True, "profile": profile,
                          "sections": {"prepared_tool_archive_sha256": archive},
                          "summary": {"layers": {"surface": {"coverage": {"seed_cases": cases}}}}}
                path = self.directory / "smith.json"
                path.write_text(json.dumps(native))
                row.update(ci_results.smith_bundle_result(path, gate, archive))
                ci_results.check_report(report, self.group, job, **kwargs)
                cases[next(iter(cases))] = 2
                path.write_text(json.dumps(native))
                with self.assertRaisesRegex(ValueError, "repeated"):
                    ci_results.smith_bundle_result(path, gate, archive)

    def test_only_nightly_consumes_the_reported_fixpoint_on_a_partial_rerun(self):
        gates = ("ouro-smith", "stage-loop-fixpoint-and-generated-drift", "ouro-smith-nightly")
        selection = ci_gate.PathSelection("pr", True, False, False, False, (), gates=gates, reason="shared Smith profiles")
        with patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": "with-smith"}), patch.object(ci_gate, "compiler_input_key", return_value=self.key):
            plan, published = ci_gate.hosted_plan(selection, "d" * 40, self.sha, pr_head=None, dependency_review=False)
        needs = {job: {"result": "skipped"} for job in PR_WORKFLOW_JOBS}
        needs.update({job["workflow_job"]: {"result": "success"} for job in plan["jobs"].values()})
        needs["paths"]["outputs"] = {k: v if isinstance(v, str) else json.dumps(v) for k, v in published.items()}
        needs["host-compiler"]["outputs"] = {"key": self.key, "sha256": self.archive}
        smith, stage = "e" * 64, "f" * 64
        needs["prepare-smith"]["outputs"] = {"sha256": smith}
        needs["stage-fixpoint"]["outputs"] = {"artifact": "ci-fixpoint-234-1", "sha256": stage}
        for group in ("smith", "stage-fixpoint", "smith-nightly"):
            job = plan["jobs"][group]
            gate, = job["gate_ids"]
            attempt = 2 if group == "smith-nightly" else 1
            identity = dict(self.report["build_identity"], run_attempt=str(attempt))
            row = {"name": gate, "blocking": True, "returncode": 0, "status": "pass"}
            if gate in plan["smith_surface_seed_cases"]:
                row.update(prepared_tool_archive_sha256=smith, surface_seed_cases_sha256=hash_json(sorted(plan["smith_surface_seed_cases"][gate])))
                identity["prepared_tools"] = {"smith": smith}
            if group == "smith-nightly":
                identity["stage_archive_sha256"] = stage
            self.record(dict(self.report, job_id=group, workflow_job=job["workflow_job"], group=group, gates=[row],
                             build_identity=identity, plan_digest=published["plan_digest"]), attempt, group)
        args = dict(plan=plan, needs=needs, digest=published["plan_digest"], attempt=2)
        self.verify(**args)
        for outputs in ({}, {"artifact": "ci-fixpoint-235-1", "sha256": stage}, {"artifact": "ci-fixpoint-234-2", "sha256": stage},
                        {"artifact": "ci-fixpoint-234-1", "sha256": smith}):
            with self.subTest(outputs=outputs), patch.dict(needs["stage-fixpoint"], {"outputs": outputs}), self.assertRaises(ValueError):
                self.verify(**args)
        for job in ("prepare-smith", "stage-fixpoint", "prepared-nightly"):
            with self.subTest(job=job), patch.dict(needs[job], {"result": "skipped"}), self.assertRaisesRegex(ValueError, "GitHub result"):
                self.verify(**args)
        latest = ci_results.read_result(self.directory / "ci-result-1-stage-fixpoint/ci-summary.json")
        latest["build_identity"]["run_attempt"] = "3"
        self.record(latest, 3, "stage-fixpoint")
        needs["stage-fixpoint"]["outputs"]["artifact"] = "ci-fixpoint-234-3"
        with self.assertRaisesRegex(ValueError, "producer attempt"):
            self.verify(**{**args, "attempt": 3})

    def test_smith_worker_requires_a_new_report_from_its_child(self):
        digest = "d" * 64
        cases = ci_results.smith_surface_cases(["ouro-smith"])["ouro-smith"]
        sample = {"kind": "ouro.smith-report.v1", "pass": True, "profile": "pr",
                  "sections": {"prepared_tool_archive_sha256": digest}, "summary": {"layers":
                  {"surface": {"coverage": {"seed_cases": dict.fromkeys(cases, 1)}}}}}
        (self.directory / "sample.json").write_text(json.dumps(sample), encoding="utf-8")
        work = self.directory / "run"
        work.mkdir()
        write_report = ("import os, shutil; "
                        f"assert os.environ['OURO_SMITH_TOOL_ARCHIVE_SHA256'] == '{digest}'; "
                        "shutil.copyfile('sample.json', 'run/report.json')")
        with patch.dict(os.environ, {ci_results.PREPARED_ENV["smith"]: digest}), redirect_stdout(StringIO()):
            for child, expected in ((write_report, "pass"), ("pass", "fail")):
                gate = ci_gate.Gate("ouro-smith", [sys.executable, "-c", child, "--profile", "pr", "--out", "run"], ("pr",))
                row = ci_gate.run_gate(gate, out=self.directory / "logs", workspace=self.directory,
                                       allocation=ci_gate.Allocation(1, 3072))
                self.assertEqual(row["status"], expected)
                self.assertEqual(row.get("prepared_tool_archive_sha256"), digest if expected == "pass" else None)
                self.assertEqual((work / "report.json").exists(), expected == "pass")

    def test_result_uses_the_checked_out_commit(self):
        env = {ci_results.JOB_ENV: self.group, ci_results.PLAN_ENV: self.digest, ci_results.COMPILER_ENV: self.archive,
               ci_results.VERIFIED_COMPILER_ENV: self.archive,
               "GITHUB_JOB": "quick-firewall", "GITHUB_SHA": "f" * 40, "GITHUB_RUN_ID": "234", "GITHUB_RUN_ATTEMPT": "1"}
        with (patch.dict(os.environ, env, clear=True), patch("ci_plan.subprocess.check_output") as rev_parse):
            rev_parse.return_value = f"{self.sha}\n{self.sha}\n"
            identity = ci_results.report_identity(self.directory)
            self.assertEqual(identity["tested_sha"], self.sha)
            self.assertEqual(identity["workflow_job"], "quick-firewall")
            with patch.dict(os.environ, {"GITHUB_JOB": ""}), self.assertRaisesRegex(ValueError, "workflow job ID"):
                ci_results.report_identity(self.directory)
            with patch.dict(os.environ, {ci_results.VERIFIED_COMPILER_ENV: ""}), self.assertRaisesRegex(ValueError, "import"):
                ci_results.report_identity(self.directory)
            stage = "e" * 64
            with patch.dict(os.environ, {"GITHUB_JOB": "prepared-nightly", ci_results.STAGE_ENV: stage}):
                with self.assertRaisesRegex(ValueError, "stage import"):
                    ci_results.report_identity(self.directory)
                with patch.dict(os.environ, {ci_results.VERIFIED_STAGE_ENV: stage}):
                    self.assertEqual(ci_results.report_identity(self.directory)["build_identity"]["stage_archive_sha256"], stage)
            rev_parse.return_value = f"{self.sha}\n{'e' * 40}\n"
            with self.assertRaisesRegex(ValueError, "checked-out commit"):
                ci_results.report_identity(self.directory)

    def test_only_a_verified_compiler_import_publishes_the_archive_digest(self):
        state = self.directory / "github-env"
        archive = self.directory / "host.tar.gz"
        with (patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_ENV": str(state)}, clear=True),
              patch("bootstrap_inputs.read_bundle", return_value=({}, b"")), patch("bootstrap_inputs.verify_stage0"),
              patch("bootstrap_compiler.current_inputs", return_value={}), patch("ouro_build.load_config") as config,
              patch.object(ci_gate, "import_compiler") as verify, redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            config.return_value.path.return_value = self.directory
            verify.side_effect = ValueError("archive digest mismatch")
            self.assertEqual(ci_gate.run_compiler_artifact("import", archive, self.archive), 1)
            self.assertFalse(state.exists())
            verify.side_effect = None
            self.assertEqual(ci_gate.run_compiler_artifact("import", archive, self.archive), 0)
        self.assertEqual(state.read_text(encoding="utf-8"), f"{ci_results.VERIFIED_COMPILER_ENV}={self.archive}\n")

    def test_report_requires_exact_gate_and_fixture_coverage(self):
        for gates in ([], [self.row, self.row], [self.row, dict(self.row, name="unknown")],
                      [dict(self.row, name="other")], [dict(self.row, fixture_ids=[])],
                      [dict(self.row, fixture_ids=[self.fixture, self.fixture])],
                      [dict(self.row, fixture_ids=[self.fixture, "tests/unplanned.ouro"])],
                      [dict(self.row, blocking=False)], [dict(self.row, returncode=False)],
                      [dict(self.row, status="cancelled")], [dict(self.row, status="skip")]):
            self.record(dict(self.report, gates=gates))
            with self.subTest(gates=gates), self.assertRaises(ValueError):
                self.verify()

    def test_receipt_identity_and_newest_attempt(self):
        self.record(self.report)
        self.verify(attempt=2)
        for fields in ({"pass": False}, {"not_run": [self.gate]}, {"blocking_failures": [self.row]},
                       {"informational_skips": [self.gate]}, {"group": "other"}, {"profile": "nightly"},
                       {"job_id": "other"}, {"workflow_job": "prepared-collector"}, {"tested_sha": "f" * 40}, {"plan_digest": "4" * 64},
                       {"build_identity": dict(self.report["build_identity"], run_id="235")},
                       {"build_identity": dict(self.report["build_identity"], compiler_sha256="e" * 64)}):
            newer = deepcopy(self.report)
            newer["build_identity"]["run_attempt"] = "2"
            newer.update(fields)
            self.record(newer, 2)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.verify(attempt=2)
        self.record(self.report, 2)
        with self.assertRaisesRegex(ValueError, "build identity"):
            self.verify(attempt=2)
        with self.assertRaisesRegex(ValueError, "future"):
            self.verify()

    def test_plan_cannot_omit_or_duplicate_assignments(self):
        self.record(self.report)
        for field in ("selected_gate_ids", "selected_fixture_ids", "required_jobs"):
            for values in ([], self.plan[field] * 2):
                plan = dict(self.plan, **{field: values})
                digest = hash_json(plan)
                needs = deepcopy(self.needs)
                needs["paths"]["outputs"]["plan_digest"] = digest
                with self.subTest(field=field, values=values), self.assertRaises(ValueError):
                    self.verify(plan=plan, digest=digest, needs=needs)
        with self.assertRaisesRegex(ValueError, "digest"):
            self.verify(digest="0" * 64)
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            ci_results.json_object('{"gates":[],"gates":[]}')

    def test_native_terminal_inventory(self):
        shard = self.directory / "shard.json"
        paths = [self.fixture]
        env = {"GITHUB_RUN_ID": "234", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": self.sha,
               ci_results.PLAN_ENV: self.digest}
        inventory = "4" * 64
        result = {"kind": FIXTURE_REPORT_KIND, "gate": self.gate, "status": "pass",
                  "fixture_ids": paths, "completed_fixture_ids": paths, "returncode": 0, "inventory_sha256": inventory,
                  "run_id": "234", "run_attempt": "1", "revision": self.sha, "plan_digest": self.digest}
        shard.write_text(json.dumps(result), encoding="utf-8")
        self.assertEqual(ci_results.completed_fixtures(shard, self.gate, paths, inventory, env), paths)
        for changed in ({"status": "failed"}, {"gate": "other"}, {"completed_fixture_ids": []},
                        {"completed_fixture_ids": paths * 2}, {"fixture_ids": ["tests/other.ouro"]},
                        {"run_attempt": "2"}, {"revision": "0" * 40}, {"inventory_sha256": "0" * 64}):
            shard.write_text(json.dumps({**result, **changed}), encoding="utf-8")
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                ci_results.completed_fixtures(shard, self.gate, paths, inventory, env)

    def test_local_summary_fails_for_an_unexecuted_gate(self):
        gate = ci_gate.Gate("expected", ["unused"], ("pr",))
        with (patch.dict(os.environ, clear=True), patch.object(ci_gate, "gates", return_value=[gate]),
              patch.object(ci_gate, "validate_groups"), patch.object(ci_gate, "schedule_gates", return_value=({}, {})),
              redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors):
            status = ci_gate.main(["--jobs", "1", "--out", str(self.directory)])
        report = json.loads((self.directory / "ci-summary.json").read_text(encoding="utf-8"))
        self.assertEqual(status, 1)
        self.assertIs(report["pass"], False)
        self.assertEqual(report["not_run"], ["expected"])
        self.assertIn("missing gate results: expected", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
