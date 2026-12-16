"""Verify hosted CI results against the plan for the checked-out commit."""
from __future__ import annotations

import argparse
from functools import cache
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import subprocess
import sys
from typing import TYPE_CHECKING

from ci_plan import (
    PREPARED_JOB_FAMILIES, PR_MATRIX_OUTPUTS, PR_WORKFLOW_JOBS, SCOPED_PR_GATES,
    checked_commit, compiler_workflow_job, coverage_jobs, json_object, planned_command, positive_id, pr_matrix_row,
    scoped_commands, smith_surface_cases,
)
import ci_policy_receipt
from ci_prepared_tools import FAMILIES, PREPARED_ENV, prepared_families
from repo_support import hash_json, sha256_bytes

if TYPE_CHECKING:
    from collections.abc import Mapping

REPORT_KIND = "ouro.ci-gate-report.v1"
PLAN_ENV = "OURO_CI_PLAN_DIGEST"
JOB_ENV = "OURO_CI_RESULT_JOB"
COMPILER_ENV = "OURO_CI_COMPILER_SHA256"
VERIFIED_COMPILER_ENV = "OURO_CI_VERIFIED_COMPILER_SHA256"
STAGE_ENV = "OURO_CI_STAGE_SHA256"
VERIFIED_STAGE_ENV = "OURO_CI_VERIFIED_STAGE_SHA256"
SELECTION_FLAGS = {
    "core", "docs", "docs_text", "kernel", "editor", "site", "host_compiler", "portable", "windows", "full", "dependency_manifests",
    "compiler_matrix_required", "prepared_required", "python_lint", "shell_lint",
    *(name.removesuffix("_matrix") + "_required" for name in PR_MATRIX_OUTPUTS.values()),
    *(f"prepare_{family.replace('-', '_')}" for family in FAMILIES),
    *(job.replace("-", "_") + "_required" for job in PREPARED_JOB_FAMILIES),
}
SHA256 = re.compile(r"[0-9a-f]{64}")
ROOT = Path(__file__).resolve().parents[1]
KERNEL_SCALE_GATES = {
    f"compiler-{profile}{suffix}": (profile, scope)
    for profile in ("scale", "depth") for suffix, scope in (("", "full"), ("-contracts", "contracts"))
}
QUALITY_CASE_GATES = {"lint-clippy": "lint", "lint-semantic-contracts": "lint", "analyze-precision-affected": "analyze-precision"}


def read_result(path: Path) -> dict:
    try:
        return json_object(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def report_identity(root: Path) -> dict:
    if not any(key in os.environ for key in (PLAN_ENV, JOB_ENV, COMPILER_ENV)):
        return {}
    digest, job = os.environ.get(PLAN_ENV, ""), os.environ.get(JOB_ENV, "")
    workflow_job = os.environ.get("GITHUB_JOB", "")
    compiler = os.environ.get(COMPILER_ENV) or None
    if not SHA256.fullmatch(digest) or not job or not job.isprintable():
        raise ValueError("hosted gate results require a plan digest and a logical job ID")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", workflow_job):
        raise ValueError("hosted gate results require the GitHub workflow job ID")
    prepared = {family: os.environ[key] for family, key in PREPARED_ENV.items() if os.environ.get(key)}
    if compiler != (os.environ.get(VERIFIED_COMPILER_ENV) or None):
        raise ValueError("the verified compiler import differs from the job's compiler archive")
    stage = os.environ.get(STAGE_ENV) or None
    if (stage != (os.environ.get(VERIFIED_STAGE_ENV) or None) or bool(stage) != (workflow_job == "prepared-nightly")
            or (stage and not SHA256.fullmatch(stage))):
        raise ValueError("the verified stage import differs from the planned fixpoint archive")
    if (compiler is not None and not SHA256.fullmatch(compiler)) or any(not SHA256.fullmatch(v) for v in prepared.values()):
        raise ValueError("invalid verified build archive SHA-256")
    return {
        "job_id": job, "workflow_job": workflow_job, "plan_digest": digest,
        "tested_sha": checked_commit(root, os.environ.get("GITHUB_SHA", "")),
        "build_identity": {"run_id": positive_id(os.environ.get("GITHUB_RUN_ID", "")),
                           "run_attempt": positive_id(os.environ.get("GITHUB_RUN_ATTEMPT", "")),
                           "compiler_sha256": compiler, **({"prepared_tools": prepared} if prepared else {}),
                           **({"stage_archive_sha256": stage} if stage else {})},
    }


def ids(values: object, label: str) -> set[str]:
    if not isinstance(values, list) or not all(isinstance(item, str) and item and item.isprintable() for item in values):
        raise ValueError(f"{label}: expected a list of IDs")
    unique = set(values)
    if len(unique) != len(values):
        raise ValueError(f"{label}: duplicate ID")
    return unique


def exact(actual: set[str], expected: set[str], label: str) -> None:
    if actual != expected:
        raise ValueError(f"{label}: missing {sorted(expected - actual)}, unexpected {sorted(actual - expected)}")


def completed_fixture_report(path: Path, gate: str, expected: list[str], inventory_digest: str,
                             env: dict[str, str]) -> dict:
    from compiler_shards import FIXTURE_REPORT_KIND

    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path}: missing native shard report")
    report = read_result(path)
    identity = {"run_id": env["GITHUB_RUN_ID"], "run_attempt": env["GITHUB_RUN_ATTEMPT"],
                "revision": env["GITHUB_SHA"], "plan_digest": env[PLAN_ENV], "inventory_sha256": inventory_digest}
    if (report.get("kind") != FIXTURE_REPORT_KIND or report.get("gate") != gate
            or any(report.get(key) != value for key, value in identity.items()) or not expected
            or type(report.get("returncode")) is not int or report["returncode"] != 0
            or report.get("status") != "pass" or report.get("fixture_ids") != expected):
        raise ValueError(f"{path}: shard did not pass its fixture inventory")
    completed = report.get("completed_fixture_ids")
    if completed != expected or len(ids(completed, str(path))) != len(expected):
        raise ValueError(f"{path}: incomplete or repeated native fixture results")
    return report


def completed_fixtures(path: Path, gate: str, expected: list[str], inventory_digest: str, env: dict[str, str]) -> list[str]:
    return completed_fixture_report(path, gate, expected, inventory_digest, env)["completed_fixture_ids"]


def passed_gate(row: dict) -> bool:
    return (row.get("blocking") is True and row.get("status") == "pass"
            and type(row.get("returncode")) is int and row["returncode"] == 0)


def quality_report_path(workspace: Path, gate: str, env: Mapping[str, str]) -> Path:
    job = env.get(JOB_ENV, "")
    path = workspace.resolve() / "_build/ci" / f"shadow-{job}" / "contracts-shadow.json"
    requested = env.get("OURO_CI_SHADOW_REPORT", str(path) if gate == "lint-clippy" else "")
    if (gate not in QUALITY_CASE_GATES or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", job)
            or not SHA256.fullmatch(env.get(PLAN_ENV, "")) or Path(requested) != path
            or path.resolve() != path):
        raise ValueError(f"{gate}: invalid quality report path for the planned job")
    return path


def check_quality_cases(report: object, gate: str, command: list[str], tested_sha: str) -> None:
    import quality_shadow

    suite = QUALITY_CASE_GATES[gate]
    profile = "clippy" if gate == "lint-clippy" else "contracts"
    if (not isinstance(report, dict) or report.get("kind") != quality_shadow.REPORT_KIND
            or report.get("suite") != suite or report.get("profile") != profile
            or report.get("github_sha") != tested_sha or report.get("status") != "passed"
            or not isinstance(report.get("cases"), dict)):
        raise ValueError(f"{gate}: no passing case report for the selected scope and commit")
    cases = report["cases"]
    expected = quality_shadow.EXPECTED["lint"] if suite == "lint" else quality_shadow.analyzer_cases(
        [arg.removeprefix("--family=") for arg in command if arg.startswith("--family=")],
        [arg.removeprefix("--core=") for arg in command if arg.startswith("--core=")],
    )
    exact(set(cases), set(expected), f"{gate} native cases")
    for name, code in expected.items():
        row = cases[name]
        if (not isinstance(row, dict) or row.get("status") != "passed" or type(row.get("expected_exit_code")) is not int
                or type(row.get("actual_exit_code")) is not int or row["actual_exit_code"] != code or row["expected_exit_code"] != code
                or type(row.get("elapsed_ms")) is not int or row["elapsed_ms"] < 0):
            raise ValueError(f"{gate}/{name}: missing terminal observation with exit {code}")


def quality_case_results(workspace: Path, gate: str, command: list[str], env: Mapping[str, str]) -> dict:
    path = ci_policy_receipt.regular_file(quality_report_path(workspace, gate, env))
    report = read_result(path)
    tested_sha = env.get("GITHUB_SHA", "")
    if not re.fullmatch(r"[a-f0-9]{40}", tested_sha):
        raise ValueError(f"{gate}: missing tested commit for native cases")
    check_quality_cases(report, gate, command, tested_sha)
    return report


def kernel_scale_scope(workspace: Path, gate: str) -> dict:
    import kernel_scale

    profile, scope = KERNEL_SCALE_GATES[gate]
    path = workspace.resolve() / "_build/kernel_scale" / gate.removeprefix("compiler-") / "report.json"
    kind = kernel_scale.CONTRACT_KIND if scope == "contracts" else kernel_scale.REPORT_KIND
    try:
        data = ci_policy_receipt.regular_file(path).read_bytes()
        report = json_object(data.decode("utf-8"))
        evaluation = report["evaluation"]
        checks = evaluation["checks"]
        if (report.get("kind") != kind or report.get("profile") != profile or report.get("scope") != scope
                or report.get("pass") is not True or evaluation["pass"] is not True or evaluation["failures"] != []
                or not isinstance(checks, dict) or not {"report_domain", "current_inputs", "source_check", "actual_build"} <= checks.keys()
                or not all(value is True for value in checks.values())):
            raise ValueError("kernel profile, scope or terminal evaluation differs")
        executable = (workspace / report["build"]["executable"]).resolve()
        groups = [(report, scope)]
        if scope == "full":
            groups.append((report["contracts"], "contracts"))
        for group, group_scope in groups:
            probes = kernel_scale.probe_checks(group, profile, group_scope, executable)
            prefix = "" if group_scope == scope else "contracts_"
            failed = [key for key, passed in probes.items() if not passed or checks.get(prefix + key) is not True]
            if failed:
                raise ValueError(f"incomplete {group_scope} probes: {sorted(failed)}")
        evidence = {"kind": kind, "profile": profile, "scope": scope, "report_sha256": sha256_bytes(data),
                    "cases": [[row["operation"], row["depth"]] for row in report["rows"]]}
        if scope == "full":
            evidence["contract_cases"] = [[row["operation"], row["depth"]] for row in report["contracts"]["rows"]]
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError) as exc:
        raise ValueError(f"{path}: invalid native kernel evidence: {exc}") from exc
    return evidence


def check_kernel_scale_scope(row: dict) -> None:
    import kernel_scale

    gate = row["name"]
    profile, scope = KERNEL_SCALE_GATES[gate]
    kind = kernel_scale.CONTRACT_KIND if scope == "contracts" else kernel_scale.REPORT_KIND
    evidence = row.get("kernel_scale_scope")
    if (not isinstance(evidence, dict) or evidence.get("kind") != kind or evidence.get("scope") != scope
            or evidence.get("profile") != profile or not isinstance(evidence.get("report_sha256"), str)
            or not SHA256.fullmatch(evidence["report_sha256"])
            or evidence.get("cases") != [list(case) for case in kernel_scale.expected_cases(profile, scope)]
            or any(type(depth) is not int for _, depth in evidence["cases"])):
        raise ValueError(f"{gate}: missing or incomplete native {profile}/{scope} result")
    if scope == "full":
        contracts = evidence.get("contract_cases")
        if (contracts != [list(case) for case in kernel_scale.expected_cases(profile, "contracts")]
                or any(type(depth) is not int for _, depth in contracts)):
            raise ValueError(f"{gate}: missing or incomplete native {profile}/contracts result")


@cache
def registered_commands() -> dict[str, list[str]]:
    from ci_gate import gates

    return {gate.name: planned_command(gate.cmd) for gate in gates()}


def check_commands(gates: list[dict], planned: dict, runner_python: object, tested_sha: str) -> None:
    if not isinstance(planned, dict):
        raise ValueError("planned commands must map gate IDs to argument lists")
    exact(set(planned), {row["name"] for row in gates} & SCOPED_PR_GATES, "planned commands")
    for row in gates:
        gate = row["name"]
        if gate in planned:
            expected = planned[gate]
        elif gate in KERNEL_SCALE_GATES or gate == "analyze-precision" or gate.startswith("lint"):
            expected = registered_commands().get(gate)
        else:
            continue
        if not isinstance(expected, list) or not expected or not all(isinstance(arg, str) and arg for arg in expected):
            raise ValueError(f"{gate}: invalid planned command")
        actual = row.get("command")
        if gate in KERNEL_SCALE_GATES:
            check_kernel_scale_scope(row)
        if gate in KERNEL_SCALE_GATES or gate == "docs-text":
            if (expected[0] != "python" or not isinstance(runner_python, str)
                    or not (PurePosixPath(runner_python).is_absolute() or PureWindowsPath(runner_python).is_absolute())):
                raise ValueError(f"{gate}: missing absolute Python interpreter from the worker")
            expected = [runner_python, *expected[1:]]
        elif expected[0] != "sh":
            raise ValueError(f"{gate}: invalid shell in planned command")
        elif gate == "lint-changed":
            if not isinstance(actual, list) or not ids(actual[len(expected):], "changed lint sources"):
                raise ValueError(f"{gate}: missing changed lint sources")
            actual = actual[:len(expected)]
        if actual != expected:
            raise ValueError(f"{gate}: executed command differs from the planned arguments")
        if gate in QUALITY_CASE_GATES:
            check_quality_cases(row.get("quality_cases"), gate, expected, tested_sha)


def smith_bundle_result(path: Path, gate: str, digest: str) -> dict:
    from ourosmith.report import REPORT_KIND as SMITH_REPORT_KIND

    report = read_result(path)
    profile = "pr" if gate == "ouro-smith" else "nightly"
    sections = report.get("sections")
    if (report.get("kind") != SMITH_REPORT_KIND or report.get("profile") != profile or report.get("pass") is not True
            or not isinstance(sections, dict) or sections.get("prepared_tool_archive_sha256") != digest):
        raise ValueError(f"{path}: Anvil report differs from the selected profile or tool archive")
    observed = report
    for field in ("summary", "layers", "surface", "coverage", "seed_cases"):
        observed = observed.get(field) if isinstance(observed, dict) else None
    expected = smith_surface_cases([gate])[gate]
    if (not isinstance(observed, dict) or set(observed) != set(expected)
            or any(type(count) is not int or count != 1 for count in observed.values())):
        raise ValueError(f"{path}: Anvil report has missing, repeated or unexpected surface seed cases")
    return {"prepared_tool_archive_sha256": digest, "surface_seed_cases_sha256": hash_json(sorted(observed))}


def check_policy_sources(gates: list[dict], *, plan_digest: str, tested_sha: str, run_id: str, run_attempt: str) -> None:
    rows = {row["name"]: row for row in gates}
    parent = rows.get("host-bound-inventory")
    for gate, (_, out, _) in ci_policy_receipt.PROFILES.items():
        if gate not in rows:
            continue
        row = rows[gate]
        command = row.get("command")
        projected = isinstance(command, list) and command[1:2] == ["scripts/ci_policy_receipt.py"]
        if parent is None:
            if projected or "native_policy_source" in row:
                raise ValueError(f"{gate}: native policy result has no selected host-bound parent")
            continue
        digest = parent.get("native_policy_sha256")
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise ValueError(f"{gate}: missing digest from host-bound-inventory")
        report = ci_policy_receipt.PARENT_REPORT.as_posix()
        if not projected or command[2:] != [
            "--gate", gate, "--report", report, "--sha256", digest, "--plan-digest", plan_digest, "--out", out,
        ]:
            raise ValueError(f"{gate}: native policy command differs from its parent or plan")
        source = row.get("native_policy_source")
        origin = {"gate": "host-bound-inventory", "profile": ci_policy_receipt.PARENT_PROFILE, "report": report,
                  "report_sha256": digest, "plan_digest": plan_digest, "tested_sha": tested_sha,
                  "run_id": run_id, "run_attempt": run_attempt}
        if (not isinstance(source, dict) or any(source.get(key) != value for key, value in origin.items())
                or not isinstance(source.get("tool_sha256"), str) or not SHA256.fullmatch(source["tool_sha256"])):
            raise ValueError(f"{gate}: native subreport differs from its parent, plan or build identity")


def check_report(report: dict, job_id: str, selected: dict, *, tested_sha: str, plan_digest: str,
                 run_id: str | int, run_attempt: str | int, compiler_sha256: str | None = None,
                 prepared_tools: dict[str, str] | None = None, surface_cases: dict[str, list[str]] | None = None,
                 stage_sha256: str | None = None) -> None:
    identity = {"run_id": positive_id(run_id), "run_attempt": positive_id(run_attempt),
                "compiler_sha256": compiler_sha256, **({"prepared_tools": prepared_tools} if prepared_tools else {}),
                **({"stage_archive_sha256": stage_sha256} if stage_sha256 else {})}
    if (report.get("kind") != REPORT_KIND or report.get("job_id") != job_id
            or report.get("tested_sha") != tested_sha or report.get("plan_digest") != plan_digest
            or report.get("build_identity") != identity):
        raise ValueError(f"{job_id}: wrong report kind, producer, commit, plan or build identity")
    if (report.get("pass") is not True or report.get("not_run") != [] or report.get("blocking_failures") != []
            or report.get("informational_skips") != []):
        raise ValueError(f"{job_id}: failed or incomplete gate report")
    gates, preparation = report.get("gates"), report.get("preparation")
    if not isinstance(gates, list) or not gates or not isinstance(preparation, list):
        raise ValueError(f"{job_id}: missing gate or preparation results")
    if not all(isinstance(row, dict) and passed_gate(row) for row in [*gates, *preparation]):
        raise ValueError(f"{job_id}: a required gate or preparation has no passing terminal result")
    gate_ids = ids([row.get("name") for row in gates], f"{job_id} gates")
    exact(gate_ids, ids(selected["gate_ids"], f"{job_id} planned gates"), f"{job_id} gates")
    check_commands(gates, selected.get("planned_commands", {}), report.get("runner_python"), tested_sha)
    if gate_ids.intersection(ids([row.get("name") for row in preparation], f"{job_id} preparation")):
        raise ValueError(f"{job_id}: a preparation repeated a selected gate ID")
    check_policy_sources(gates, plan_digest=plan_digest, tested_sha=tested_sha,
                         run_id=identity["run_id"], run_attempt=identity["run_attempt"])
    fixture_ids = []
    for row in gates:
        smith_archive = (prepared_tools or {}).get("smith") if row["name"] in {"ouro-smith", "ouro-smith-nightly"} else None
        if row.get("prepared_tool_archive_sha256") != smith_archive:
            raise ValueError(f"{job_id}/{row['name']}: Anvil archive differs from the planned producer")
        if smith_archive:
            expected_cases = (surface_cases or {}).get(row["name"])
            if not expected_cases or row.get("surface_seed_cases_sha256") != hash_json(sorted(expected_cases)):
                raise ValueError(f"{job_id}/{row['name']}: Anvil surface seed cases differ from the plan")
        observed = row.get("fixture_ids", [])
        observed_ids = ids(observed, f"{job_id}/{row['name']} fixtures")
        if row["name"].startswith("compiler-checking-") != bool(observed_ids):
            raise ValueError(f"{job_id}/{row['name']}: missing or misplaced compiler fixture results")
        fixture_ids.extend(observed)
    exact(ids(fixture_ids, f"{job_id} fixtures"), ids(selected["fixture_ids"], f"{job_id} planned fixtures"),
          f"{job_id} fixtures")
    if fixture_ids != selected["fixture_ids"]:
        raise ValueError(f"{job_id}: compiler fixture order differs from the plan")


def single_download_name(directory: Path) -> str:
    report = directory / "ci-summary.json"
    if directory.is_symlink() or report.is_symlink():
        raise ValueError(f"{directory}: unexpected result symlink")
    if not report.exists():
        return ""
    if not report.is_file() or list(directory.iterdir()) != [report]:
        raise ValueError(f"{directory}: expected a single loose ci-summary.json")
    data = read_result(report)
    job = data["job_id"]
    if not isinstance(job, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", job):
        raise ValueError(f"{report}: invalid artifact job ID")
    attempt = positive_id(data["build_identity"]["run_attempt"])
    return f"ci-result-{attempt}-{job}"


def result_files(directory: Path, expected: set[str], run_attempt: str | int, *,
                 prefix: str = "ci-result") -> dict[str, tuple[int, Path]]:
    latest = {}
    attempt = int(positive_id(run_attempt))
    if directory.is_symlink():
        raise ValueError(f"{directory}: expected a result directory")
    for entry in sorted(directory.iterdir()) if directory.exists() else ():
        match = re.fullmatch(re.escape(prefix) + r"-([1-9][0-9]*)-([a-z0-9][a-z0-9-]*)", entry.name)
        if not match or entry.is_symlink() or not entry.is_dir():
            raise ValueError(f"{entry.name}: invalid result artifact directory")
        generation, job = int(match[1]), match[2]
        if job not in expected or generation > attempt:
            raise ValueError(f"{entry.name}: unplanned job or future run attempt")
        # A partial rerun retains successful jobs from earlier attempts in this run.
        if job not in latest or generation > latest[job][0]:
            latest[job] = (generation, entry / "ci-summary.json")
    exact(set(latest), expected, "gate report artifacts")
    for _, path in latest.values():
        if path.is_symlink() or not path.is_file() or list(path.parent.iterdir()) != [path]:
            raise ValueError(f"{path.parent.name}: expected a single ci-summary.json")
    return latest


def check_pr_matrices(plan: dict, outputs: dict, demand: dict[str, list[str]], *, pull_request: bool) -> None:
    from ci_gate import FAST_HOST_GROUPS, HOSTED_PR_GROUPS, KERNEL_EXTRA_GROUPS, SHARED_TRUST_GROUPS, PathSelection, hosted_gate_owners
    from compiler_shards import fixture_plan

    flags = plan["selection_flags"]
    gates = set(plan["selected_gate_ids"])
    if flags["kernel"]:
        gates.difference_update(KERNEL_EXTRA_GROUPS["checks"])
    selection = PathSelection("pr", flags["core"], flags["docs"], flags["kernel"], flags["editor"], (),
                              gates=tuple(sorted(gates)), portable=flags["portable"], complete=flags["full"])
    if selection.host_compiler is not flags["host_compiler"]:
        raise ValueError("Host compiler selection differs from the planned gates")
    owners = hosted_gate_owners(selection, mode=plan["prepared_tools_mode"], pull_request=pull_request)
    services = {"paths": True, "host-compiler": selection.host_compiler, "dependency-review": flags["dependency_manifests"],
                "site": flags["site"], "editor": flags["editor"], "portable-kernel-smoke": flags["portable"],
                "windows-validation": flags["windows"], **{f"prepare-{family}": bool(groups) for family, groups in demand.items()}}
    fixtures = fixture_plan(ROOT) if any(name.startswith("compiler-checking-") for name in gates) else {}
    coverage = coverage_jobs({**owners, **{name: () for name, selected in services.items() if selected}}, fixtures)
    exact(set(plan["jobs"]), set(coverage), "logical PR jobs")
    matrices = {workflow: {} for workflow in PR_MATRIX_OUTPUTS}
    for name, expected in coverage.items():
        job = plan["jobs"][name]
        if any(job[key] != values for key, values in expected.items()):
            raise ValueError(f"{name}: gate or ordered fixture assignment differs from the registry")
        owner = name
        if name in HOSTED_PR_GROUPS or name in SHARED_TRUST_GROUPS:
            owner = compiler_workflow_job(name, demand)
            if name in FAST_HOST_GROUPS:
                if owner != "quick-firewall":
                    raise ValueError(f"{name}: Fast cannot consume prepared tools")
                owner = "fast-host"
            matrices[owner][name] = pr_matrix_row(name, expected["gate_ids"], demand, plan["prepared_tools_mode"])
        elif any(name in groups for groups in demand.values()):
            raise ValueError(f"{name}: prepared tool consumer has no matrix")
        compiler = (name in owners and name not in FAST_HOST_GROUPS) or name.startswith("prepare-")
        if job["workflow_job"] != owner or job["compiler_required"] is not compiler:
            raise ValueError(f"{name}: expected workflow job {owner} and compiler_required={compiler}")
    active = {owner for owner, rows in matrices.items() if rows}
    if (flags["prepared_required"] is not bool(active - {"fast-host", "quick-firewall", "stage-fixpoint"})
            or flags["compiler_matrix_required"] is not bool(active - {"fast-host"})):
        raise ValueError("compiler matrix selection differs from the selected groups")
    for owner, output in PR_MATRIX_OUTPUTS.items():
        if flags[output.removesuffix("_matrix") + "_required"] is not (owner in active):
            raise ValueError(f"{output}: required flag differs from the planned matrix")
        if not isinstance(outputs.get(output), str):
            raise ValueError(f"Paths did not publish {output}")
        matrix = json_object(outputs[output])
        rows = matrix.get("include")
        if set(matrix) != {"include"} or not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"{output}: expected only an include array")
        exact(ids([row.get("group") for row in rows], output), set(matrices[owner]), output)
        for row in rows:
            if hash_json(row) != hash_json(matrices[owner][row["group"]]):
                raise ValueError(f"{output}/{row['group']}: gates, order or tool dependencies differ from the plan")


def verify_plan(plan: dict, needs: dict, reports: Path, *, digest: str, tested_sha: str,
                run_id: str | int, run_attempt: str | int, pull_request: bool = False) -> None:
    if (type(plan.get("schema_version")) is not int or plan["schema_version"] != 1
            or plan.get("tested_sha") != tested_sha or hash_json(plan) != digest):
        raise ValueError("plan version, digest or tested commit differs")
    for field in ("policy_digest", "inventory_digest", "selection_key"):
        if not isinstance(plan.get(field), str) or not SHA256.fullmatch(plan[field]):
            raise ValueError(f"plan has invalid {field}")
    base = plan["base_sha"]
    if (base is not None and (not isinstance(base, str) or not re.fullmatch(r"[a-f0-9]{40}", base))) or not (
        isinstance(plan.get("selection_reason"), str) and plan["selection_reason"].strip()
    ):
        raise ValueError("plan has invalid base SHA or missing selection reason")
    jobs = plan["jobs"]
    if not isinstance(jobs, dict) or "paths" not in jobs:
        raise ValueError("plan is missing its Paths producer")
    exact(set(jobs), ids(plan["required_jobs"], "required jobs"), "planned jobs")
    workflow_jobs = ids(plan["workflow_jobs"], "workflow jobs")
    exact(workflow_jobs, PR_WORKFLOW_JOBS, "registered PR workflow jobs")
    exact(set(needs), workflow_jobs, "GitHub job results")
    required = set()
    gates, fixtures = [], []
    report_jobs = set()
    for name, job in jobs.items():
        if not isinstance(job, dict):
            raise ValueError(f"{name}: expected a planned job")
        owner = job["workflow_job"]
        if owner not in workflow_jobs or type(job["compiler_required"]) is not bool:
            raise ValueError(f"{name}: invalid workflow job or compiler requirement")
        required.add(owner)
        gate_ids = ids(job["gate_ids"], f"{name} planned gates")
        fixture_ids = ids(job["fixture_ids"], f"{name} planned fixtures")
        if fixture_ids and not gate_ids:
            raise ValueError(f"{name}: fixtures have no owning gate")
        if gate_ids:
            report_jobs.add(name)
        gates.extend(gate_ids)
        fixtures.extend(fixture_ids)
    for label, assigned in (("gate", gates), ("fixture", fixtures)):
        selected = ids(plan[f"selected_{label}_ids"], f"selected {label} IDs")
        exact(ids(assigned, f"assigned {label} IDs"), selected, f"planned {label} coverage")
    flags = plan["selection_flags"]
    if not isinstance(flags, dict):
        raise ValueError("plan has no selection flags")
    if "ouro-smith-nightly" in gates and flags.get("full") is not True:
        raise ValueError("Nightly Anvil requires an explicit full plan")
    if ("docs-text" in gates) != bool(flags.get("docs_text")) or (
        flags.get("docs_text") and (flags.get("full") or flags.get("host_compiler"))
    ):
        raise ValueError("a verified text-only change requires the compiler-free documentation check")
    scoped = SCOPED_PR_GATES.intersection(gates)
    if scoped:
        if flags.get("full") is not False:
            raise ValueError("the complete plan cannot use scoped PR quality checks")
        sources = plan.get("lint_sources", [])
        families = plan.get("analyzer_families", [])
        cores = plan["analyzer_cores"] if "analyze-precision-affected" in scoped else []
        if not ids(sources, "changed lint sources") and "lint-changed-fast" in scoped:
            raise ValueError("the scoped lint command requires changed sources")
        planned_families = ids(families, "affected analyzer families")
        planned_cores = ids(cores, "affected analyzer core fixtures")
        if "analyze-precision-affected" in scoped and not (planned_families or planned_cores):
            raise ValueError("the scoped analyzer command requires affected families or core fixtures")
        commands = scoped_commands(scoped, sources, families, cores, pull_request=pull_request)
    else:
        commands = {}
    for name, job in jobs.items():
        if job.get("planned_commands", {}) != {gate: commands[gate] for gate in job["gate_ids"] if gate in commands}:
            raise ValueError(f"{name}: planned commands differ from the selected quality scope")
    if plan.get("smith_surface_seed_cases", {}) != smith_surface_cases(gates):
        raise ValueError("planned Anvil surface seed cases differ from the selected profiles")
    for label, selected_ids in (("jobs", set(jobs)), ("gates", set(gates))):
        omitted = plan[f"not_applicable_{label}"]
        if (not isinstance(omitted, dict) or selected_ids.intersection(omitted)
                or not all(isinstance(reason, str) and reason.strip() for reason in omitted.values())):
            raise ValueError(f"invalid not-applicable {label} or missing selection reason")
    failures = []
    for name, job in needs.items():
        state = "success" if name in required else "skipped"
        result = job.get("result") if isinstance(job, dict) else None
        if result != state:
            failures.append(f"{name}: required GitHub result {state}, got {result!r}")
    if failures:
        raise ValueError("\n".join(failures))
    plan_outputs = needs["paths"].get("outputs")
    if (jobs["paths"]["workflow_job"] != "paths" or not isinstance(plan_outputs, dict)
            or plan_outputs.get("plan_digest") != digest or plan_outputs.get("selection_key") != plan["selection_key"]
            or plan_outputs.get("compiler_input_key", "") != (plan["compiler_input_key"] or "")):
        raise ValueError("Paths did not produce the selected plan")
    exact(set(flags), SELECTION_FLAGS, "selection flags")
    for name, selected in flags.items():
        if type(selected) is not bool or plan_outputs.get(name) != ("true" if selected else "false"):
            raise ValueError(f"Paths output {name} differs from its boolean selection flag")
    compiler = None
    if "host-compiler" in required:
        outputs = needs["host-compiler"].get("outputs")
        if not isinstance(outputs, dict):
            raise ValueError("Host compiler did not export its outputs")
        compiler = outputs.get("sha256")
        key = plan["compiler_input_key"]
        if (not isinstance(compiler, str) or not SHA256.fullmatch(compiler) or not isinstance(key, str)
                or not SHA256.fullmatch(key) or outputs.get("key") != key):
            raise ValueError("Host compiler did not export the planned inputs and archive digest")
    elif plan["compiler_input_key"] is not None or any(job["compiler_required"] for job in jobs.values()):
        raise ValueError("planned compiler has no successful producer")
    demand = prepared_families({name: job["gate_ids"] for name, job in jobs.items()}, mode=plan["prepared_tools_mode"])
    if plan["prepared_consumers"] != demand:
        raise ValueError("planned tool consumers differ from the selected gates")
    check_pr_matrices(plan, plan_outputs, demand, pull_request=pull_request)
    tools = {name: {} for name in report_jobs}
    for family, consumers in demand.items():
        producer = f"prepare-{family}"
        if bool(consumers) != (producer in required) or flags[f"prepare_{family.replace('-', '_')}"] is not bool(consumers):
            raise ValueError(f"{producer}: selected producer differs from tool demand")
        if consumers:
            outputs = needs[producer].get("outputs")
            archive = outputs.get("sha256") if isinstance(outputs, dict) else None
            if not isinstance(archive, str) or not SHA256.fullmatch(archive):
                raise ValueError(f"{producer}: missing tool archive digest")
            for consumer in consumers:
                tools[consumer][family] = archive
    files = result_files(reports, report_jobs, run_attempt)
    stage = None
    if "stage-fixpoint" in required:
        outputs = needs["stage-fixpoint"].get("outputs")
        stage_attempt = files["stage-fixpoint"][0]
        stage = outputs.get("sha256") if isinstance(outputs, dict) else None
        if (not isinstance(stage, str) or not SHA256.fullmatch(stage)
                or outputs.get("artifact") != f"ci-fixpoint-{positive_id(run_id)}-{stage_attempt}"
                or files["smith-nightly"][0] < stage_attempt):
            raise ValueError("stage-fixpoint did not export the archive for the reported producer attempt")
    for name, (attempt, path) in files.items():
        job = jobs[name]
        report = read_result(path)
        if report.get("workflow_job") != job["workflow_job"]:
            raise ValueError(f"{name}: report belongs to a different GitHub workflow job")
        profile, group = ("kernel-extra", "all") if name == "kernel-validation" else ("pr", name)
        if report.get("group") != group or report.get("profile") != profile:
            raise ValueError(f"{name}: result belongs to a different profile or group")
        check_report(report, name, job, tested_sha=tested_sha, plan_digest=digest, run_id=run_id,
                     run_attempt=attempt, compiler_sha256=compiler if job["compiler_required"] else None,
                     prepared_tools=tools[name], surface_cases=plan.get("smith_surface_seed_cases"),
                     stage_sha256=stage if job["workflow_job"] == "prepared-nightly" else None)
        selected = set(job["gate_ids"])
        # The plan sorts IDs. The runner appends scoped PR gates after the registry gates.
        gate_order = [gate for gate in registered_commands() if gate in selected]
        gate_order.extend(sorted(selected & SCOPED_PR_GATES))
        if [row["name"] for row in report["gates"]] != gate_order:
            raise ValueError(f"{name}: gate result order differs from the runner registry")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    single = actions.add_parser("single-download-name")
    single.add_argument("--reports", type=Path, required=True)
    verify = actions.add_parser("verify")
    verify.add_argument("--plan", type=Path, required=True)
    verify.add_argument("--reports", type=Path, required=True)
    verify.add_argument("--digest", required=True)
    verify.add_argument("--tested-sha", required=True)
    verify.add_argument("--needs-env", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "single-download-name":
            print(single_download_name(args.reports))
            return 0
        needs = json_object(os.environ[args.needs_env])
        paths = needs.get("paths")
        paths_result = paths.get("result") if isinstance(paths, dict) else None
        if paths_result != "success":
            raise ValueError(f"Paths did not succeed (result {paths_result!r})")
        plan = read_result(args.plan)
        verify_plan(plan, needs, args.reports, digest=args.digest, tested_sha=checked_commit(ROOT, args.tested_sha),
                    run_id=os.environ["GITHUB_RUN_ID"], run_attempt=os.environ["GITHUB_RUN_ATTEMPT"],
                    pull_request=os.environ.get("GITHUB_EVENT_NAME") == "pull_request")
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"CI_RESULTS: FAIL {exc}", file=sys.stderr)
        return 1
    print(f"CI_RESULTS: PASS {plan['tested_sha']} gates={len(plan['selected_gate_ids'])} "
          f"fixtures={len(plan['selected_fixture_ids'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
