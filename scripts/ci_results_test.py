"""Regression tests for the CI plan and result boundary."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ci_gate
from ci_plan import PR_MATRIX_OUTPUTS, PR_WORKFLOW_JOBS, pr_matrix_row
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

    def test_single_download_only_supplies_a_name_for_a_second_download(self):
        loose = self.directory / "ci-summary.json"
        loose.write_text(json.dumps(self.report), encoding="utf-8")
        artifact = f"ci-result-1-{self.group}"
        self.assertEqual(ci_results.single_download_name(self.directory), artifact)
        with self.assertRaisesRegex(ValueError, "invalid result artifact directory"):
            self.verify()
        loose.unlink()
        with self.assertRaisesRegex(ValueError, "gate report artifacts: missing"):
            self.verify()
        self.record(self.report)
        self.assertEqual(ci_results.single_download_name(self.directory), "")
        self.verify(attempt=2)
        self.record(dict(self.report, job_id="other"))
        with self.assertRaises(ValueError):
            self.verify()

    def test_single_download_rejects_mixed_layouts_and_invalid_names(self):
        loose = self.directory / "ci-summary.json"
        for report in (dict(self.report, job_id="../other"), dict(self.report, job_id="bad\nname"),
                       dict(self.report, build_identity={"run_attempt": "1/2"})):
            loose.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaises(ValueError):
                ci_results.single_download_name(self.directory)
        loose.write_text(json.dumps(self.report), encoding="utf-8")
        self.record(self.report)
        with self.assertRaisesRegex(ValueError, "single loose"):
            ci_results.single_download_name(self.directory)

    def test_kernel_downloads_single_report_by_name_from_its_own_run(self):
        job = ci_gate.workflow_job((ci_gate.ROOT / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8"),
                                   "native-kernel-regressions")
        identify = ci_gate.workflow_step(job, "Identify a single downloaded gate result")
        download = ci_gate.workflow_step(job, "Download single gate result by artifact name")
        wildcard = ci_gate.workflow_step(job, "Download gate results")
        self.assertEqual(ci_gate.workflow_field(identify, "id", 8), "single-result")
        self.assertIn("single-download-name --reports _build/ci/results", ci_gate.workflow_field(identify, "run", 8))
        name = "${{ steps.single-result.outputs.artifact }}"
        self.assertEqual(ci_gate.workflow_field(download, "uses", 8), ci_gate.workflow_field(wildcard, "uses", 8))
        self.assertEqual(ci_gate.workflow_field(download, "name", 10), name)
        self.assertEqual(ci_gate.workflow_field(download, "path", 10), "_build/ci/results/" + name)
        for key in ("run-id", "repository", "github-token"):
            self.assertFalse(ci_gate.workflow_field(download, key, 10))
        self.assertLess(job.index(wildcard), job.index(identify))
        self.assertLess(job.index(identify), job.index(download))
        self.assertLess(job.index(download), job.index(ci_gate.workflow_step(job, "Require every selected validation job")))

    def verify(self, *, plan=None, needs=None, attempt=1, digest=None, pull_request=False):
        ci_results.verify_plan(self.plan if plan is None else plan, self.needs if needs is None else needs,
                               self.directory, tested_sha=self.sha, digest=self.digest if digest is None else digest,
                               run_id="234", run_attempt=attempt, pull_request=pull_request)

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
        return {"kind": quality_shadow.REPORT_KIND, "suite": suite, "profile": "clippy" if gate == "lint-clippy" else "contracts", "github_sha": self.sha,
                "status": "passed", "cases": {name: {"status": "passed", "expected_exit_code": code, "actual_exit_code": code,
                                                     "elapsed_ms": 1} for name, code in expected.items()}}

    def test_docs_text_worker_command_is_accepted_on_push_and_pull_request(self):
        selected = ci_gate.hosted_pr_selection(["docs/tcb.md"], docs_text=True)
        for pr in (False, True):
            with self.subTest(pull_request=pr):
                plan, outputs = ci_gate.hosted_plan(selected, "d" * 40, self.sha, pr_head="e" * 40 if pr else None,
                                                     dependency_review=False, pull_request=pr)
                needs = {job: {"result": "success" if job in {"paths", "fast-host"} else "skipped"}
                         for job in plan["workflow_jobs"]}
                needs["paths"]["outputs"] = {name: value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
                                             for name, value in outputs.items()}
                group = "fast-host"
                gates = [g for g in [*ci_gate.gates(), *ci_gate.hosted_contract_gates(selected, pull_request=pr)]
                         if g.name in plan["jobs"][group]["gate_ids"]]
                rows = [dict(self.row, name=g.name, fixture_ids=[], command=g.cmd) for g in gates]
                report = dict(self.report, group=group, job_id=group, workflow_job=group, runner_python=sys.executable,
                              plan_digest=outputs["plan_digest"], gates=rows,
                              build_identity={"run_id": "234", "run_attempt": "1", "compiler_sha256": None})
                self.record(report, group=group)
                self.verify(plan=plan, needs=needs, digest=outputs["plan_digest"], pull_request=pr)
                for actual in (["/opt/other/python", "-B", "scripts/docs_text_gate.py"], ["sh", "-B", "scripts/docs_text_gate.py"],
                               [sys.executable, "scripts/docs_text_gate.py"],
                               [sys.executable, "-B", "scripts/other.py"]):
                    changed = [dict(row, command=actual) if row["name"] == "docs-text" else row for row in rows]
                    self.record(dict(report, gates=changed), group=group)
                    with self.assertRaisesRegex(ValueError, "executed command"):
                        self.verify(plan=plan, needs=needs, digest=outputs["plan_digest"], pull_request=pr)
                self.record(dict(report, runner_python="python"), group=group)
                with self.assertRaisesRegex(ValueError, "absolute Python interpreter"):
                    self.verify(plan=plan, needs=needs, digest=outputs["plan_digest"], pull_request=pr)

    def test_expanded_plan_runs_each_contract_under_one_owner(self):
        selected = ci_gate.hosted_pr_selection([])
        self.assertIn("compiler-depth", selected.gates)
        self.assertNotIn("compiler-depth-contracts", selected.gates)
        fixtures = {"scripts/ci_gate.py", "quality/clippy_grade_rules.json", "compiler/native/codegen.ouro"}
        with patch.object(ci_gate, "hosted_code_checks", return_value=({"compiler-depth", "lint-clippy"}, (), ())):
            selected = ci_gate.hosted_pr_selection([*fixtures, "future/diff-kind"])
        self.assertTrue(selected.expanded)
        for scoped, parent in ci_gate.HOSTED_CONTRACT_OWNERS.items():
            self.assertIn(parent, selected.gates)
            self.assertNotIn(scoped, selected.gates)
        self.assertEqual(ci_gate.hosted_gate_ids(set(ci_gate.HOSTED_CONTRACT_OWNERS)),
                         tuple(sorted(ci_gate.HOSTED_CONTRACT_OWNERS)))

    def parity_checkout(self, wrapper, direct):
        root = self.directory / "parity"
        scripts = root / "scripts"
        scripts.mkdir(parents=True)
        source = ci_gate.ROOT / "scripts"
        shutil.copytree(source / "ourosmith", scripts / "ourosmith", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("parity_suite.sh", "local_scheduler.py", "memory_watch.py", "repo_support.py"):
            shutil.copyfile(source / name, scripts / name)
        (scripts / "python.sh").write_bytes(b': "${PYTHON:?}"\n')
        (scripts / "anvil.py").write_text("", encoding="utf-8")
        (scripts / "ouro1.sh").write_bytes(wrapper)
        compiler = root / "_build/c/ouro1"
        compiler.parent.mkdir(parents=True)
        compiler.write_bytes(b'#!/bin/sh\n' + direct)
        compiler.chmod(0o755)
        return root

    def run_parity(self, root):
        from ourosmith.host import shell

        sh = shell()
        env = {**os.environ, "PYTHON": Path(sys.executable).as_posix(), "PARITY_OUT": "_build/parity",
               "PATH": os.pathsep.join([str(sh.parent), os.environ["PATH"]])}
        return subprocess.run([sh, "scripts/parity_suite.sh"], cwd=root, env=env, capture_output=True, timeout=30)

    def test_positive_parity_rows_require_one_success_verdict_from_each_compiler(self):
        root = self.parity_checkout(
            b'case "$1" in collect) printf "%s\\n" "$2";; check) cat "$2.host";; *) exit 2;; esac\n',
            b'cat "$2.direct"\n',
        )
        malformed = {
            "std/io.ouro": (b"", b""),
            "samples/examples/nat.ouro": (b"CHECK_FAIL\n", b"CHECK_FAIL\n"),
            "std/record_demo.ouro": (b"CHECK_OK\nCHECK_OK\n",) * 2,
            "std/import_alias_demo.ouro": (b"CHECK_FAIL: invalid\nCHECK_OK\n",) * 2,
            "compiler/extract.ouro": (b"CHECK_OK\n", b""),
        }
        control = "compiler/desugar_record.ouro"
        for path, (host, direct) in {**malformed, control: (b"CHECK_OK\r\n", b"CHECK_OK\n")}.items():
            fixture = root / path
            fixture.parent.mkdir(exist_ok=True, parents=True)
            fixture.touch()
            Path(str(fixture) + ".host").write_bytes(host)
            Path(str(fixture) + ".direct").write_bytes(direct)
        result = self.run_parity(root)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads((root / "_build/parity/result.json").read_bytes()),
                         {"pass": False, "rows": 6, "fail": 5})
        self.assertIn(f"PARITY_OK {control} status=0".encode(), result.stdout)
        for path in malformed:
            self.assertIn(f"PARITY_FAIL {path} ".encode(), result.stderr)

    def test_full_parity_preserves_unit_arguments_and_rejects_bad_collections(self):
        root = self.parity_checkout(
            b'case "$1" in check) echo CHECK_OK;; collect) cat "$2.units" || exit 1; '
            b'if [ "$2" = samples/examples/nat.ouro ] && [ -f "$2.args" ]; then '
            b'cp _build/stage_loop/ouro1_stage2 _build/stage_loop/ouro1_stage3 || exit 1; fi; '
            b'if [ -f "$2.fail" ]; then exit 7; fi;; *) exit 2;; esac\n',
            b'source=$2; shift 3; for arg do printf "%s\\n" "$arg"; done >>"$source.args"\necho CHECK_OK\n',
        )
        nat = "samples/examples/nat.ouro"
        effect = "std/import_alias_demo.ouro"
        plain = "std/io.ouro"
        failed = "compiler/extract.ouro"
        empty = "std/record_demo.ouro"
        wrong = "compiler/desugar_record.ouro"
        deps = ["with space.ouro", "literal[ab].ouro"]
        for path in [*deps, "literala.ouro"]:
            (root / path).touch()
        for path, units in {nat: [*deps, nat], effect: [effect], plain: [plain], failed: [failed],
                            empty: [], wrong: [plain]}.items():
            (root / path).parent.mkdir(exist_ok=True, parents=True)
            (root / path).write_bytes(b"effect Example\n" if path == effect else b"")
            (root / (path + ".units")).write_bytes(b"".join(u.encode() + b"\r\n" for u in units))
        (root / (failed + ".fail")).touch()
        stage = root / "_build/stage_loop"
        stage.mkdir()
        selected = stage / "ouro1_stage3"
        shutil.copy(root / "_build/c/ouro1", selected)
        (stage / "result.json").write_text(json.dumps({
            "gate": "stage_loop", "pass": True, "fixpoint": True, "frontend_eq": True, "backend_eq": True,
            "stages": 3, "artifacts": {"binary_sha256": sha256_bytes(selected.read_bytes())},
        }), encoding="utf-8")
        other = stage / "ouro1_stage2"
        other.write_bytes(b'#!/bin/sh\ntouch wrong-stage-ran\nexit 9\n')
        other.chmod(0o755)
        result = self.run_parity(root)
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        self.assertEqual(json.loads((root / "_build/parity/result.json").read_bytes()),
                         {"pass": False, "rows": 7, "fail": 3})
        for path, reason in [(failed, "collect failed status=7"), (empty, "invalid import closure"),
                             (wrong, "invalid import closure")]:
            self.assertIn(f"PARITY_FAIL {path} {reason}".encode(), result.stderr.splitlines())
            self.assertFalse((root / (path + ".args")).exists())
        expected = [arg for path in [*deps, nat] for arg in ("--unit", path)]
        for path, args in [(nat, expected * 3), (plain, []), (effect, ["--unit", effect])]:
            self.assertEqual((root / (path + ".args")).read_text(encoding="utf-8").splitlines(), args)
        self.assertEqual(selected.read_bytes(), other.read_bytes())
        self.assertFalse((root / "wrong-stage-ran").exists())

        result = self.run_parity(root)
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        self.assertIn(b"stage-fixpoint-proof", result.stderr)
        self.assertEqual(json.loads((root / "_build/parity/result.json").read_bytes()),
                         {"pass": False, "rows": 7, "fail": 4})
        self.assertFalse((root / "wrong-stage-ran").exists())
        self.assertFalse(list((root / "_build/parity").glob("stage.*")))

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
        group = "analyzer"
        command = ["sh", "scripts/analyze_precision_suite.sh", "--profile=contracts", "--family=trust",
                   "--family=errors", "--core=frontend_helpers"]
        row = dict(self.row, name=gate, fixture_ids=[], command=command, quality_cases=self.quality_report(gate, command))
        plan = dict(deepcopy(self.plan), selected_gate_ids=[gate], selected_fixture_ids=[], analyzer_families=["trust", "errors"],
                    analyzer_cores=["frontend_helpers"], lint_sources=[])
        job = plan["jobs"].pop(self.group)
        plan["jobs"][group] = job
        plan["required_jobs"] = list(plan["jobs"])
        job.update(gate_ids=[gate], fixture_ids=[], planned_commands={gate: command})
        def verify(candidate, result):
            digest = hash_json(candidate)
            needs = deepcopy(self.needs)
            needs["paths"]["outputs"]["plan_digest"] = digest
            self.publish_matrices(candidate, needs)
            self.record(dict(self.report, job_id=group, group=group, plan_digest=digest, gates=[result]), group=group)
            self.verify(plan=candidate, needs=needs, digest=digest)

        verify(plan, row)
        core_plan = deepcopy(plan)
        core_plan["analyzer_families"] = []
        core_command = [arg for arg in command if not arg.startswith("--family=")]
        core_plan["jobs"][group]["planned_commands"][gate] = core_command
        core_row = dict(row, command=core_command, quality_cases=self.quality_report(gate, core_command))
        verify(core_plan, core_row)
        with self.assertRaisesRegex(ValueError, "affected families or core fixtures"):
            verify({**core_plan, "analyzer_cores": []}, core_row)
        for key, values in (("analyzer_families", ["trust"]), ("analyzer_families", ["trust", "trust"]),
                            ("analyzer_cores", [])):
            with self.subTest(field=key, values=values), self.assertRaises(ValueError):
                verify({**plan, key: values}, row)
        for truncated in (command[:-1], [*command[:-2], command[-1]]):
            changed = deepcopy(plan)
            changed["jobs"][group]["planned_commands"][gate] = truncated
            with self.subTest(command=truncated), self.assertRaisesRegex(ValueError, "selected quality scope"):
                verify(changed, dict(row, command=truncated))

    def test_scoped_quality_reads_each_terminal_native_case(self):
        for gate, command, negative in (
            ("lint-clippy", ci_results.registered_commands()["lint-clippy"], "unresolved-callee"),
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
            planned = {gate: command} if gate in ci_results.SCOPED_PR_GATES else {}
            self.admit(row, planned)
            self.assertEqual(observed["cases"][negative]["actual_exit_code"], 1)
            if gate == "lint-clippy":
                unconfigured = {key: value for key, value in env.items() if key != "OURO_CI_SHADOW_REPORT"}
                self.assertEqual(ci_results.quality_report_path(self.directory, gate, unconfigured), path)
            other_profile = "contracts" if gate == "lint-clippy" else "clippy"
            changes = [{"github_sha": "f" * 40}, {"profile": other_profile}, {"status": "incomplete"}, {"cases": {}},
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
                    self.admit(dict(row, quality_cases=invalid), planned)
            with self.assertRaises(ValueError):
                self.admit(dict(row, quality_cases=None), planned)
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
            if scope == "full":
                evidence["contract_cases"] = [list(case) for case in kernel_scale.expected_cases(profile, "contracts")]
            for interpreter in ("/opt/python/bin/python", r"C:\hosted runner\Python.exe"):
                actual = [interpreter, *command[1:]]
                row = dict(self.row, name=gate, fixture_ids=[], command=actual, kernel_scale_scope=evidence)
                self.admit(row, planned, interpreter)
                if scope == "full":
                    for incomplete in ([], evidence["contract_cases"][1:]):
                        with self.assertRaisesRegex(ValueError, "contracts"):
                            self.admit(dict(row, kernel_scale_scope=dict(evidence, contract_cases=incomplete)), planned, interpreter)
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

    def test_docs_text_requires_matching_paths_evidence_and_a_compiler_free_plan(self):
        needs = deepcopy(self.needs)
        needs["paths"]["outputs"]["docs_text"] = "true"
        with self.assertRaisesRegex(ValueError, "docs_text"):
            self.verify(needs=needs)
        plan = deepcopy(self.plan)
        plan["selection_flags"]["docs_text"] = True
        with self.assertRaisesRegex(ValueError, "text-only"):
            self.verify(plan=plan, digest=hash_json(plan))
        selection = ci_gate.hosted_pr_selection(["AGENTS.md"], docs_text=True)
        plan, _ = ci_gate.hosted_plan(selection, "d" * 40, self.sha, pr_head=None, dependency_review=False)
        plan["selection_flags"]["docs_text"] = False
        with self.assertRaisesRegex(ValueError, "text-only"):
            self.verify(plan=plan, digest=hash_json(plan))

    def test_paths_matrices_require_exact_groups_gates_and_tool_flags(self):
        self.record(self.report)
        row = json.loads(self.needs["paths"]["outputs"]["direct_matrix"])["include"][0]
        for owner, matrix in (
            ("direct_matrix", {"include": []}), ("direct_matrix", {"include": [row, row]}),
            ("prepared_collector_matrix", {"include": [row]}), ("direct_matrix", {"include": [dict(row, group="compiler-2")]}),
            ("direct_matrix", {"include": [dict(row, gates=[])]}), ("direct_matrix", {"include": [dict(row, collector=True)]}),
            ("direct_matrix", {"include": [dict(row, test=0)]}), ("direct_matrix", {"include": [row], "extra": ["other"]}),
            ("direct_matrix", {"include": [dict(row, prepared_tools_mode="with-smith")]}),
        ):
            needs = deepcopy(self.needs)
            needs["paths"]["outputs"][owner] = json.dumps(matrix)
            with self.subTest(owner=owner, matrix=matrix), self.assertRaisesRegex(ValueError, owner):
                self.verify(needs=needs)
        for owner in PR_MATRIX_OUTPUTS:
            needs = deepcopy(self.needs)
            del needs["paths"]["outputs"][PR_MATRIX_OUTPUTS[owner]]
            with self.subTest(owner=owner), self.assertRaisesRegex(ValueError, "publish"):
                self.verify(needs=needs)
        plan, needs = deepcopy(self.plan), deepcopy(self.needs)
        plan["workflow_jobs"].remove("prepared-all")
        del needs["prepared-all"]
        digest = hash_json(plan)
        needs["paths"]["outputs"]["plan_digest"] = digest
        with self.assertRaisesRegex(ValueError, "registered PR workflow jobs"):
            self.verify(plan=plan, needs=needs, digest=digest)

    def test_pull_request_groups_keep_exact_gate_and_fixture_results(self):
        groups = {
            "fast-host": ["ci-runner-selftest", "smith-selftest"],
            "checks": ["structural-quality-suite", "syntax-quality-firewall"],
            "tests": ["frontend-security", "runtime-io", "test"],
            "checks-parity": ["parity"],
            "analyzer-lint": ["lint-changed-fast"],
            self.group: [self.gate],
        }
        source = "compiler/a b.ouro"
        lint = ["sh", "scripts/ouro1.sh", "lint", "--deny", "--family", "language"]
        selected = ci_gate.PathSelection("changed", True, False, False, False, (), reason="compiler change",
                                         gates=tuple(gate for group in groups.values() for gate in group),
                                         lint_sources=(source,))
        with (patch.object(ci_gate, "compiler_input_key", return_value=self.key),
              patch("ci_prepared_tools.prepared_tools_mode", return_value="with-smith")):
            original, _ = ci_gate.hosted_plan(selected, "d" * 40, self.sha, pr_head="e" * 40, dependency_review=False)
            plan, outputs = ci_gate.hosted_plan(selected, "d" * 40, self.sha, pr_head="e" * 40,
                                               dependency_review=False, pull_request=True)
        self.assertEqual(groups, {name: job["gate_ids"] for name, job in plan["jobs"].items() if job["gate_ids"]})
        self.assertEqual(plan["selected_gate_ids"], original["selected_gate_ids"])
        self.assertEqual(plan["selected_fixture_ids"], original["selected_fixture_ids"])
        self.assertEqual(len(plan["jobs"]), len(original["jobs"]) - 4)
        self.assertNotEqual(plan["selection_key"], original["selection_key"])
        self.assertEqual(plan["not_applicable_jobs"]["runtime-io"], "selected gates run in tests")
        self.assertEqual(plan["jobs"]["analyzer-lint"]["planned_commands"]["lint-changed-fast"],
                         [*lint, "--", source])
        self.assertEqual(original["jobs"]["analyzer-lint"]["planned_commands"]["lint-changed-fast"],
                         [*lint, "--family", "style", "--", source])

        needs = {name: {"result": "skipped"} for name in PR_WORKFLOW_JOBS}
        for job in plan["jobs"].values():
            needs[job["workflow_job"]] = {"result": "success"}
        needs["paths"]["outputs"] = {key: value if isinstance(value, str) else json.dumps(value)
                                     for key, value in outputs.items()}
        needs["host-compiler"]["outputs"] = {"key": self.key, "sha256": self.archive}
        for family, consumers in plan["prepared_consumers"].items():
            if consumers:
                needs[f"prepare-{family}"]["outputs"] = {"sha256": self.archive}
        reports = {}
        for name, gates in groups.items():
            job = plan["jobs"][name]
            identity = dict(self.report["build_identity"], compiler_sha256=self.archive if job["compiler_required"] else None)
            tools = {family: self.archive for family, consumers in plan["prepared_consumers"].items() if name in consumers}
            if tools:
                identity["prepared_tools"] = tools
            rows = [
                self.row if gate == self.gate else {"name": gate, "blocking": True, "returncode": 0, "status": "pass"}
                for gate in ci_results.registered_commands() if gate in gates
            ]
            rows.extend({"name": gate, "blocking": True, "returncode": 0, "status": "pass", "command": command}
                        for gate, command in job.get("planned_commands", {}).items())
            reports[name] = dict(self.report, job_id=name, workflow_job=job["workflow_job"], group=name,
                                 gates=rows, build_identity=identity, plan_digest=outputs["plan_digest"])
            self.record(reports[name], group=name)

        self.verify(plan=plan, needs=needs, digest=outputs["plan_digest"], pull_request=True)
        with self.assertRaisesRegex(ValueError, "planned commands differ"):
            self.verify(plan=plan, needs=needs, digest=outputs["plan_digest"])
        lint_report = reports["analyzer-lint"]
        row = dict(lint_report["gates"][0], command=[*lint, "--family", "style", "--", source])
        self.record(dict(lint_report, gates=[row]), group="analyzer-lint")
        with self.assertRaisesRegex(ValueError, "executed command"):
            self.verify(plan=plan, needs=needs, digest=outputs["plan_digest"], pull_request=True)
        self.record(lint_report, group="analyzer-lint")
        report = reports["tests"]
        rows = [row for row in report["gates"] if row["name"] != "runtime-io"]
        self.record(dict(report, gates=rows), group="tests")
        with self.assertRaisesRegex(ValueError, "tests gates: missing.*runtime-io"):
            self.verify(plan=plan, needs=needs, digest=outputs["plan_digest"], pull_request=True)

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

    def test_mixed_matrices_verify_only_their_own_producers(self):
        archives = {family: str(index) * 64 for index, family in enumerate(ci_results.FAMILIES, start=1)}
        gates = ("python-syntax", "fmt", "parity", "github-project-gate", "test", "compiler-boundary",
                 "compiler-checking-1", "compiler-checking-2", "lint-production-1", "lint-production-4")
        for with_pkg, checks_owner in ((False, "prepared-repo-gate"), (True, "prepared-collector-repo-gate")):
            selected = ci_gate.PathSelection("pr", True, False, False, False, (), reason="matrix contract",
                                             gates=(*gates, "pkg", "fix", "analyze-precision", "lint-fixtures", "lint-clippy")
                                             if with_pkg else gates)
            with patch.object(ci_gate, "compiler_input_key", return_value=self.key), patch("ci_plan.policy_digest", return_value=self.key), \
                    patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": "enabled"}):
                plan, outputs = ci_gate.hosted_plan(selected, "d" * 40, self.sha, pr_head=None, dependency_review=False)
            expected = {"fast-host": "fast-host", "checks-language-tools": "quick-firewall", "checks-parity": "prepared-collector",
                        "checks": checks_owner, "tests": "prepared-all", "compiler-1": "prepared-test-collector",
                        "compiler-2": "prepared-test-collector", "lint-production-1": "prepared-production-lint",
                        "lint-production-4": "prepared-production-lint"}
            if with_pkg:
                expected.update({"checks-language-tools": "prepared-language-tools", "analyzer": "prepared-analyzer-drive-collector",
                                 "lint-fixtures": "prepared-lint", "lint-clippy": "prepared-lint-collector"})
            self.assertEqual({name: row["workflow_job"] for name, row in plan["jobs"].items() if row["gate_ids"]}, expected)
            digest = hash_json(plan)
            needs = {name: {"result": "success" if name in {*expected.values(), "paths", "host-compiler"} else "skipped"}
                     for name in PR_WORKFLOW_JOBS}
            needs["paths"]["outputs"] = {name: value if isinstance(value, str) else json.dumps(value) for name, value in outputs.items()}
            needs["host-compiler"] = self.needs["host-compiler"]
            for family, consumers in plan["prepared_consumers"].items():
                if consumers:
                    needs["prepare-" + family] = {"result": "success", "outputs": {"sha256": archives[family]}}
            reports = {}
            for group, owner in expected.items():
                job = plan["jobs"][group]
                tool_hashes = {family: archives[family] for family, consumers in plan["prepared_consumers"].items() if group in consumers}
                build = dict(self.report["build_identity"], compiler_sha256=self.archive if job["compiler_required"] else None)
                if tool_hashes:
                    build["prepared_tools"] = tool_hashes
                rows = [dict(self.row, name=name, command=command, fixture_ids=self.inventory.get(name, []))
                        for name, command in ci_results.registered_commands().items() if name in job["gate_ids"]]
                for row in rows:
                    if row["name"] in ci_results.QUALITY_CASE_GATES:
                        row["quality_cases"] = self.quality_report(row["name"], row["command"])
                reports[group] = dict(self.report, job_id=group, workflow_job=owner, group=group, plan_digest=digest,
                                      gates=rows, build_identity=build)
                self.record(reports[group], group=group)
            with self.subTest(checks_owner=checks_owner):
                self.verify(plan=plan, needs=needs, digest=digest, attempt=2)
            if with_pkg:
                for family in ("lint", "analyzer-drive"):
                    producer = "prepare-" + family
                    wrong = {"result": "success", "outputs": {"sha256": archives["collector"]}}
                    with self.subTest(producer=producer), self.assertRaisesRegex(ValueError, "build identity|prepared"):
                        self.verify(plan=plan, needs={**needs, producer: wrong}, digest=digest, attempt=2)
            for producer in ({"result": "failure"}, {"result": "success", "outputs": {"sha256": ""}}):
                with self.subTest(producer=producer), self.assertRaisesRegex(ValueError, "prepare-production-lint"):
                    self.verify(plan=plan, needs={**needs, "prepare-production-lint": producer}, digest=digest)
            for owner in ci_results.PREPARED_JOB_FAMILIES:
                status = "skipped" if owner in expected.values() else "success"
                with self.subTest(owner=owner), self.assertRaisesRegex(ValueError, "GitHub result"):
                    self.verify(plan=plan, needs={**needs, owner: {"result": status}}, digest=digest)
            for group, change in (
                ("checks-parity", {"workflow_job": "prepared-all"}),
                ("tests", {"gates": list(reversed(reports["tests"]["gates"]))}),
                ("checks-parity", {"build_identity": {**reports["checks-parity"]["build_identity"], "prepared_tools": archives}}),
                ("lint-production-1", {"build_identity": {**reports["lint-production-1"]["build_identity"], "prepared_tools": {}}}),
                ("lint-production-4", {"build_identity": {**reports["lint-production-4"]["build_identity"],
                                                          "prepared_tools": {"production-lint": archives["collector"]}}}),
            ):
                self.record({**reports[group], **change}, group=group)
                with self.subTest(group=group, field=next(iter(change))), self.assertRaises(ValueError):
                    self.verify(plan=plan, needs=needs, digest=digest, attempt=2)
                self.record(reports[group], group=group)

    def test_plan_and_result_preserve_native_shard_order(self):
        native = [self.fixture, "tests/second.ouro"]
        self.inventory[self.gate] = native
        plan = deepcopy(self.plan)
        plan["selected_fixture_ids"] = sorted(native)
        for planned, observed in ((native, native), (native, native[::-1]), (native[::-1], native[::-1])):
            plan["jobs"][self.group]["fixture_ids"] = planned
            digest = hash_json(plan)
            needs = deepcopy(self.needs)
            needs["paths"]["outputs"]["plan_digest"] = digest
            self.record(dict(self.report, plan_digest=digest, gates=[dict(self.row, fixture_ids=observed)]))
            if planned == observed == native:
                self.verify(plan=plan, needs=needs, digest=digest)
            else:
                with self.subTest(planned=planned, observed=observed), self.assertRaisesRegex(ValueError, "order"):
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
        digest = hash_json(plan)
        needs["paths"]["outputs"].update(plan_digest=digest, **{k: json.dumps(v) for k, v in plan["selection_flags"].items()})
        self.publish_matrices(plan, needs)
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
                    with self.assertRaisesRegex(ValueError, "Anvil archive"):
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
        selection = ci_gate.PathSelection("pr", True, False, False, False, (), gates=gates,
                                          complete=True, reason="explicit full plan")
        with patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": "with-smith"}), patch.object(ci_gate, "compiler_input_key", return_value=self.key):
            plan, published = ci_gate.hosted_plan(selection, "d" * 40, self.sha, pr_head=None, dependency_review=False)
        needs = {job: {"result": "skipped"} for job in PR_WORKFLOW_JOBS}
        automatic = {**plan, "selection_flags": {**plan["selection_flags"], "full": False}}
        with self.assertRaisesRegex(ValueError, "Nightly Anvil requires an explicit full plan"):
            self.verify(plan=automatic, needs=needs, digest=hash_json(automatic))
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
                       {"workflow_job": "prepared-collector"}, {"workflow_job": None},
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
        self.assertEqual(ci_results.completed_fixture_report(shard, self.gate, paths, inventory, env), result)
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
