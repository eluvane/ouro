"""Regression tests for the CI plan and result boundary."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ci_gate
import ci_policy_receipt
import ci_results
from compiler_shards import FIXTURE_REPORT_KIND
import kernel_scale
import quality_shadow
from repo_support import hash_json, sha256_bytes


class HostedResultTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.gate = "compiler-checking-1"
        self.fixture = "tests/fixture.ouro"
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
            "workflow_jobs": ["paths", "host-compiler", "quick-firewall", "site"],
            "not_applicable_jobs": {"site": "no site changes"}, "not_applicable_gates": {"fmt": "no formatter changes"},
        }
        self.digest = hash_json(self.plan)
        self.needs = {
            "paths": {"result": "success", "outputs": {
                "plan_digest": self.digest, "selection_key": self.plan["selection_key"], "compiler_input_key": self.key,
                **{name: json.dumps(value) for name, value in flags.items()},
            }},
            "host-compiler": {"result": "success", "outputs": {"key": self.key, "sha256": self.archive}},
            "quick-firewall": {"result": "success"}, "site": {"result": "skipped"},
        }
        self.row = {"name": self.gate, "blocking": True, "returncode": 0, "status": "pass", "fixture_ids": [self.fixture]}
        self.report = {
            "kind": ci_results.REPORT_KIND, "job_id": self.group, "group": self.group, "profile": "pr",
            "tested_sha": self.sha, "plan_digest": self.digest,
            "build_identity": {"run_id": "234", "run_attempt": "1", "compiler_sha256": self.archive},
            "pass": True, "not_run": [], "blocking_failures": [], "informational_skips": [], "preparation": [], "gates": [self.row],
        }

    def record(self, report, attempt=1, group=None):
        directory = self.directory / f"ci-result-{attempt}-{group or self.group}"
        directory.mkdir(exist_ok=True)
        (directory / "ci-summary.json").write_text(json.dumps(report), encoding="utf-8")

    def verify(self, *, plan=None, needs=None, attempt=1, digest=None):
        ci_results.verify_plan(self.plan if plan is None else plan, self.needs if needs is None else needs,
                               self.directory, tested_sha=self.sha, digest=self.digest if digest is None else digest,
                               run_id="234", run_attempt=attempt)

    def admit(self, row, planned=None, runner_python=None):
        ci_results.check_report(dict(self.report, gates=[row], runner_python=runner_python), self.group,
                                {"gate_ids": [row["name"]], "fixture_ids": [], "planned_commands": planned or {}},
                                tested_sha=self.sha, plan_digest=self.digest, run_id="234", run_attempt="1",
                                compiler_sha256=self.archive)

    def quality_report(self, gate, command):
        suite = ci_results.QUALITY_CASE_GATES[gate]
        expected = quality_shadow.EXPECTED["lint"] if suite == "lint" else quality_shadow.analyzer_cases(
            [arg.split("=", 1)[1] for arg in command if arg.startswith("--family=")],
            [arg.split("=", 1)[1] for arg in command if arg.startswith("--core=")],
        )
        return {"kind": quality_shadow.REPORT_KIND, "suite": suite, "profile": "contracts", "github_sha": self.sha,
                "status": "passed", "cases": {name: {"status": "passed", "expected_exit_code": code, "actual_exit_code": code,
                                                     "elapsed_ms": 1} for name, code in expected.items()}}

    def test_quality_commands_match_all_planned_sources_and_families(self):
        cases = {
            "lint-changed-fast": ["sh", "scripts/ouro1.sh", "lint", "--deny", "--family", "language", "--family", "style",
                                  "--", "tools/lint.ouro", "compiler/a b.ouro"],
            "lint-semantic-contracts": ["sh", "scripts/lint_suite.sh", "--phase=contracts"],
            "analyze-precision-affected": ["sh", "scripts/analyze_precision_suite.sh", "--profile=contracts",
                                          "--family=capability", "--family=trust", "--core=frontend_helpers"],
        }
        for gate, command in cases.items():
            row = dict(self.row, name=gate, command=command, fixture_ids=[])
            if gate in ci_results.QUALITY_CASE_GATES:
                row["quality_cases"] = self.quality_report(gate, command)
            planned = {gate: command}
            self.admit(row, planned)
            for other in (command[:-1], [*command, "--quiet"], [*command[:-2], *reversed(command[-2:])],
                          ["/opt/other/sh", *command[1:]], ["sh", "scripts/other.sh", *command[2:]]):
                with self.subTest(gate=gate, command=other), self.assertRaisesRegex(ValueError, "executed command"):
                    self.admit(dict(row, command=other), planned)
            for wrong_plan in ({}, {**planned, "fmt": command}, {gate: " ".join(command)}):
                with self.subTest(gate=gate, plan=wrong_plan), self.assertRaises(ValueError):
                    self.admit(row, wrong_plan)
        for gate, short in (("lint-clippy", "lint-semantic-contracts"), ("lint-fixtures", "lint-semantic-contracts"),
                            ("lint-production-1", "lint-semantic-contracts"), ("analyze-precision", "analyze-precision-affected"),
                            ("lint-changed", "lint-changed-fast")):
            row = dict(self.row, name=gate, fixture_ids=[], command=cases[short])
            with self.subTest(full_gate=gate, short=short), self.assertRaises(ValueError):
                self.admit(row)

    def test_quality_commands_in_the_manifest_match_its_scope(self):
        gate = "analyze-precision-affected"
        command = ["sh", "scripts/analyze_precision_suite.sh", "--profile=contracts", "--family=trust",
                   "--family=errors", "--core=frontend_helpers"]
        row = dict(self.row, name=gate, fixture_ids=[], command=command, quality_cases=self.quality_report(gate, command))
        plan = dict(deepcopy(self.plan), selected_gate_ids=[gate], selected_fixture_ids=[], analyzer_families=["trust", "errors"],
                    analyzer_cores=["frontend_helpers"], lint_sources=[])
        job = plan["jobs"][self.group]
        job.update(gate_ids=[gate], fixture_ids=[], planned_commands={gate: command})
        def verify(candidate, result):
            digest = hash_json(candidate)
            needs = deepcopy(self.needs)
            needs["paths"]["outputs"]["plan_digest"] = digest
            self.record(dict(self.report, plan_digest=digest, gates=[result]))
            self.verify(plan=candidate, needs=needs, digest=digest)

        verify(plan, row)
        for key, values in (("analyzer_families", ["trust"]), ("analyzer_families", ["trust", "trust"]),
                            ("analyzer_cores", [])):
            with self.subTest(field=key, values=values), self.assertRaises(ValueError):
                verify({**plan, key: values}, row)
        for truncated in (command[:-1], [*command[:-2], command[-1]]):
            changed = deepcopy(plan)
            changed["jobs"][self.group]["planned_commands"][gate] = truncated
            with self.subTest(command=truncated), self.assertRaisesRegex(ValueError, "selected quality scope"):
                verify(changed, dict(row, command=truncated))

    def test_scoped_quality_reads_each_terminal_native_case(self):
        for gate, command, negative in (
            ("lint-semantic-contracts", ["sh", "scripts/lint_suite.sh", "--phase=contracts"], "unresolved-callee"),
            ("analyze-precision-affected", ["sh", "scripts/analyze_precision_suite.sh", "--profile=contracts",
                                            "--family=errors", "--core=frontend_helpers"], "errors_bad"),
        ):
            path = self.directory.resolve() / "_build/ci" / f"shadow-{gate}" / "contracts-shadow.json"
            path.parent.mkdir(parents=True)
            env = {ci_results.JOB_ENV: gate, ci_results.PLAN_ENV: self.digest, "GITHUB_SHA": self.sha,
                   "OURO_CI_SHADOW_REPORT": str(path)}
            report = self.quality_report(gate, command)
            path.write_text(json.dumps(report), encoding="utf-8")
            observed = ci_results.quality_case_results(self.directory, gate, command, env)
            row = dict(self.row, name=gate, fixture_ids=[], command=command, quality_cases=observed)
            self.admit(row, {gate: command})
            self.assertEqual(observed["cases"][negative]["actual_exit_code"], 1)
            changes = [{"github_sha": "f" * 40}, {"profile": "extended"}, {"status": "incomplete"}, {"cases": {}},
                       {"cases": {**report["cases"], "extra": report["cases"][negative]}}]
            for wrong in ({"status": "not_run"}, {"expected_exit_code": 0}, {"actual_exit_code": 0},
                          {"actual_exit_code": True}, {"elapsed_ms": None}):
                observation = {**report["cases"][negative], **wrong}
                changes.append({"cases": {**report["cases"], negative: observation}})
            for change in changes:
                invalid = {**report, **change}
                path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.subTest(gate=gate, changed=change.keys()), self.assertRaises(ValueError):
                    ci_results.quality_case_results(self.directory, gate, command, env)
                with self.assertRaises(ValueError):
                    self.admit(dict(row, quality_cases=invalid), {gate: command})
            with self.assertRaises(ValueError):
                self.admit(dict(row, quality_cases=None), {gate: command})
            with self.assertRaisesRegex(ValueError, "path"):
                ci_results.quality_report_path(self.directory, gate, {**env, "OURO_CI_SHADOW_REPORT": str(path.parent / "other.json")})

    def test_kernel_commands_require_the_worker_interpreter_and_native_scope(self):
        for gate, (profile, scope) in ci_results.KERNEL_SCALE_GATES.items():
            if scope == "contracts" and gate not in ci_results.SCOPED_PR_GATES:
                continue
            command = ["python", "scripts/kernel_scale.py", "--profile", profile]
            if scope == "contracts":
                command.extend(("--scope", "contracts"))
            command.extend(("--out", f"_build/kernel_scale/{gate.removeprefix('compiler-')}"))
            planned = {gate: command} if scope == "contracts" else {}
            kind = kernel_scale.CONTRACT_KIND if scope == "contracts" else kernel_scale.REPORT_KIND
            cases = [list(case) for case in kernel_scale.expected_cases(profile, scope)]
            evidence = {"kind": kind, "profile": profile, "scope": scope, "report_sha256": self.key, "cases": cases}
            for interpreter in ("/opt/python/bin/python", r"C:\hosted runner\Python.exe"):
                actual = [interpreter, *command[1:]]
                row = dict(self.row, name=gate, fixture_ids=[], command=actual, kernel_scale_scope=evidence)
                self.admit(row, planned, interpreter)
                for other in ([*actual[:-1], "other"], [actual[0], *actual[2:]], command, ["/opt/other/python", *actual[1:]]):
                    with self.subTest(gate=gate, command=other), self.assertRaisesRegex(ValueError, "executed command"):
                        self.admit(dict(row, command=other), planned, interpreter)
                for invalid in ("python", None):
                    with self.subTest(gate=gate, interpreter=invalid), self.assertRaisesRegex(ValueError, "interpreter"):
                        self.admit(dict(row, command=[invalid, *actual[1:]]), planned, invalid)
                changes = ({"kind": "other"}, {"scope": "full" if scope == "contracts" else "contracts"},
                           {"profile": "depth" if profile == "scale" else "scale"}, {"cases": cases[:-1]},
                           {"report_sha256": ""})
                for changed in changes:
                    with self.subTest(gate=gate, changed=changed), self.assertRaisesRegex(ValueError, "native"):
                        self.admit(dict(row, kernel_scale_scope={**evidence, **changed}), planned, interpreter)
                with self.subTest(gate=gate), self.assertRaisesRegex(ValueError, "native"):
                    self.admit(dict(row, kernel_scale_scope=None), planned, interpreter)

    def test_kernel_scope_reads_the_completed_native_probes(self):
        from kernel_scale_test import KernelScaleTest

        executable = (self.directory / "probe").resolve()
        for gate in ("compiler-scale-contracts", "compiler-depth"):
            profile, scope = ci_results.KERNEL_SCALE_GATES[gate]
            kind = kernel_scale.CONTRACT_KIND if scope == "contracts" else kernel_scale.REPORT_KIND
            checks = dict.fromkeys(("report_domain", "current_inputs", "source_check", "actual_build"), True)
            native = {"profile": profile, "scope": scope, "kind": kind, "pass": True,
                      "evaluation": {"pass": True, "checks": checks, "failures": []},
                      "build": {"executable": executable.name},
                      **KernelScaleTest().probe_group(profile, scope, executable)}
            checks.update(kernel_scale.probe_checks(native, profile, scope, executable))
            if scope == "full":
                native["contracts"] = KernelScaleTest().probe_group(profile, "contracts", executable)
                checks.update(("contracts_" + name, passed) for name, passed in
                              kernel_scale.probe_checks(native["contracts"], profile, "contracts", executable).items())
            path = self.directory / "_build/kernel_scale" / gate.removeprefix("compiler-") / "report.json"
            path.parent.mkdir(parents=True)
            data = json.dumps(native).encode()
            path.write_bytes(data)
            evidence = ci_results.kernel_scale_scope(self.directory, gate)
            self.assertEqual(evidence["report_sha256"], sha256_bytes(data))
            self.assertEqual(evidence["cases"], [list(case) for case in kernel_scale.expected_cases(profile, scope)])
            for changed in ({"scope": "other"}, {"pass": False}, {"rows": native["rows"][:-1]},
                            {"evaluation": {"pass": True, "failures": [], "checks": {"operations": True}}},
                            {"evaluation": {"pass": False, "failures": ["source_check"], "checks": {"source_check": False}}}):
                path.write_text(json.dumps({**native, **changed}), encoding="utf-8")
                with self.subTest(gate=gate, field=next(iter(changed))), self.assertRaises(ValueError):
                    ci_results.kernel_scale_scope(self.directory, gate)
            probes = native["contracts"] if scope == "full" else native
            probes["rows"][-1]["process"]["returncode"] = 0
            path.write_text(json.dumps(native), encoding="utf-8")
            with self.subTest(gate=gate, case="negative"), self.assertRaisesRegex(ValueError, "operations"):
                ci_results.kernel_scale_scope(self.directory, gate)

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
        plan["jobs"][self.group]["workflow_job"] = "prepared-validation"
        second = "compiler-2"
        plan["jobs"][second] = dict(plan["jobs"][self.group], gate_ids=["compiler-checking-2"], fixture_ids=["tests/other.ouro"])
        plan["selected_gate_ids"].append("compiler-checking-2")
        plan["selected_fixture_ids"].append("tests/other.ouro")
        plan["workflow_jobs"].append("prepared-validation")
        needs["quick-firewall"]["result"] = "skipped"
        needs["prepared-validation"] = {"result": "success"}
        tools = {"test": "1" * 64, "collector": "2" * 64}
        for family, archive in tools.items():
            producer = f"prepare-{family}"
            plan["jobs"][producer] = dict(plan["jobs"]["host-compiler"], workflow_job=producer, compiler_required=True)
            plan["workflow_jobs"].append(producer)
            plan["prepared_consumers"][family] = [self.group, second]
            needs[producer] = {"result": "success", "outputs": {"sha256": archive}}
        plan["required_jobs"] = list(plan["jobs"])
        plan["selection_flags"].update(direct_required=False, prepared_required=True, prepare_test=True, prepare_collector=True)
        digest = hash_json(plan)
        needs["paths"]["outputs"].update(plan_digest=digest, **{k: json.dumps(v) for k, v in plan["selection_flags"].items()})
        for group in (self.group, second):
            entry = plan["jobs"][group]
            self.record(dict(self.report, job_id=group, group=group, plan_digest=digest,
                             gates=[dict(self.row, name=entry["gate_ids"][0], fixture_ids=entry["fixture_ids"])],
                             build_identity=dict(self.report["build_identity"], prepared_tools=tools)), group=group)
        self.verify(plan=plan, needs=needs, digest=digest, attempt=2)
        needs["prepare-test"]["outputs"]["sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "build identity"):
            self.verify(plan=plan, needs=needs, digest=digest, attempt=2)

    def test_result_uses_the_checked_out_commit(self):
        env = {ci_results.JOB_ENV: self.group, ci_results.PLAN_ENV: self.digest, ci_results.COMPILER_ENV: self.archive,
               ci_results.VERIFIED_COMPILER_ENV: self.archive,
               "GITHUB_SHA": "f" * 40, "GITHUB_RUN_ID": "234", "GITHUB_RUN_ATTEMPT": "1"}
        with (patch.dict(os.environ, env, clear=True), patch("ci_plan.subprocess.check_output") as rev_parse):
            rev_parse.return_value = f"{self.sha}\n{self.sha}\n"
            self.assertEqual(ci_results.report_identity(self.directory)["tested_sha"], self.sha)
            with patch.dict(os.environ, {ci_results.VERIFIED_COMPILER_ENV: ""}), self.assertRaisesRegex(ValueError, "import"):
                ci_results.report_identity(self.directory)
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
                       {"job_id": "other"}, {"tested_sha": "f" * 40}, {"plan_digest": "4" * 64},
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
