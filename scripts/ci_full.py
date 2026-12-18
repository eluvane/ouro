"""Select manual diagnostics and verify complete hosted Full evidence."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import ci_gate
from ci_plan import coverage_jobs, policy_digest
from ci_results import check_report, checked_commit, json_object, positive_id, read_result, result_files
from compiler_shards import fixture_plan
from repo_support import hash_json, sha256_file

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = {"linux": "ubuntu-latest", "windows": "windows-latest"}
FULL_JOBS = ("groups", "host-compiler", "manifest", "validation", "docker-site-editor")
POLICY_FILES = (
    ".github/workflows/ouro-nightly-full.yml", "scripts/ci_full.py", "scripts/ci_gate.py",
    "scripts/ci_plan.py", "scripts/ci_policy_receipt.py", "scripts/ci_prepared_tools.py", "scripts/ci_results.py", "scripts/ci_windows_gcc.sh",
    "scripts/compiler_shards.py", "scripts/kernel_scale.py", "scripts/test_suite.sh",
)


def event_inputs(raw: str, event: str) -> dict:
    if event == "schedule" and raw.strip() in {"", "null"}:
        return {}
    inputs = json_object(raw)
    # GitHub includes the caller's release options in the reusable workflow's inputs.
    if (event == "workflow_dispatch" and inputs.keys() == {"source_sha", "snapshot", "package_only"}
            and type(inputs["snapshot"]) is bool and type(inputs["package_only"]) is bool):
        return {"source_sha": inputs["source_sha"]}
    task = inputs.get("task")
    if task in ("bootstrap-workers", "portable-intel", "process-api") and event != "workflow_dispatch":
        raise ValueError(f"{task} requires a manual dispatch")
    if event not in {"schedule", "workflow_dispatch"} and "source_sha" not in inputs:
        raise ValueError("the calling workflow must supply its source commit")
    return inputs


def selection(inputs: dict, tested_sha: str) -> dict:
    # A reusable workflow inherits its caller's event. Only its input contract identifies the call.
    if "source_sha" in inputs and (set(inputs) != {"source_sha"} or inputs["source_sha"] != tested_sha):
        raise ValueError("the reusable Full requires exactly the caller's checked-out commit SHA")
    if set(inputs) - {"source_sha", "task", "profile", "family", "platform", "disable_cache", "independent_bootstrap"}:
        raise ValueError("unknown Full dispatch input")
    task = inputs.get("task", "validate")
    profile = inputs.get("profile", "nightly")
    family = inputs.get("family", "all")
    platform = inputs.get("platform", "both")
    independent = inputs.get("independent_bootstrap", False)
    disable_cache = inputs.get("disable_cache", False)
    if type(independent) is not bool:
        raise ValueError("independent_bootstrap must be a boolean")
    if type(disable_cache) is not bool:
        raise ValueError("disable_cache must be a boolean")
    if profile not in {"nightly", "manual", "kernel", "stage-loop"} or platform not in {"both", *PLATFORMS}:
        raise ValueError("unknown Full profile or platform")
    platforms = list(PLATFORMS.values()) if platform == "both" else [PLATFORMS[platform]]
    inventory = ci_gate.PROFILE_GROUPS[profile]
    if task == "validate":
        if family == "all":
            groups = list(inventory)
        elif family in {"lint", "lint-production"}:
            groups = [name for name in inventory if name.startswith(family + "-")]
        elif family in inventory:
            groups = [family]
        else:
            raise ValueError(f"{profile}: unknown validation family {family!r}")
        if not groups:
            raise ValueError(f"{profile}: family {family!r} selected no validation groups")
    elif task == "bootstrap-workers" and family == "all" and platform != "windows":
        groups, platforms = [], [PLATFORMS["linux"]]
    elif task == "portable-intel" and family == "all" and platform == "both":
        groups, platforms = [], ["macos-26-intel"]
    elif task == "process-api":
        if family != "all" or platform != "windows" or independent:
            raise ValueError("process-api requires family=all, platform=windows and independent_bootstrap=false")
        groups = [task]
    elif task in {"frontend-security", "clippy-laws", "clippy-precision", "smith-kernel", "api"} and family == "all":
        groups = [] if task == "api" else [task]
    else:
        raise ValueError(f"unknown task or inapplicable validation family: {task!r}, {family!r}")
    whole_profile = task == "validate" and family == "all"
    full = whole_profile and profile == "nightly" and platform == "both" and not independent
    return {
        "task": task, "profile": profile, "groups": groups,
        "platforms": platforms,
        "tested_sha": tested_sha,
        "full": full, "prepared_production_lint": full and not disable_cache,
        "docker": whole_profile and profile in {"manual", "nightly"} and platform != "windows",
    }


def full_manifest(tested_sha: str, producer: dict, *, prepared_production_lint: str) -> dict:
    if prepared_production_lint not in ("true", "false"):
        raise ValueError("Full requires a production lint preparation selection")
    groups = ci_gate.PROFILE_GROUPS["nightly"]
    ci_gate.validate_groups(ci_gate.gates(), "nightly", groups)
    trust_errors = ci_gate.nightly_trust_contract_failures(groups)
    if trust_errors:
        raise ValueError(", ".join(trust_errors))
    fixtures = fixture_plan(ROOT)
    gate_ids = sorted(gate for names in groups.values() for gate in names)
    fixture_ids = sorted(ci_gate.compiler_fixture_roots(ROOT))
    if (set(fixtures) != {gate for gate in gate_ids if gate.startswith("compiler-checking-")}
            or sorted(path for paths in fixtures.values() for path in paths) != fixture_ids):
        raise ValueError("Full compiler shards must partition the fixture inventory exactly once per OS")
    jobs = coverage_jobs({f"{os_name}-{group}": names for os_name in PLATFORMS
                          for group, names in groups.items()}, fixtures)
    compiler_keys, archives, lint_archives = {}, {}, {}
    services = {name: name for name in ("groups", "manifest", "docker-site-editor")}
    for os_name in PLATFORMS:
        runner_os = os_name.capitalize()
        key, archive = producer.get("key_" + runner_os), producer.get("sha256_" + runner_os)
        if not all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) for value in (key, archive)):
            raise ValueError(f"{runner_os}: incomplete host compiler input key or archive identity")
        compiler_keys[os_name], archives[os_name] = key, archive
        lint_archive = producer.get("production_lint_sha256_" + runner_os, "")
        if prepared_production_lint == "true":
            if not isinstance(lint_archive, str) or not re.fullmatch(r"[a-f0-9]{64}", lint_archive):
                raise ValueError(f"{runner_os}: missing or invalid prepared production lint archive digest")
            lint_archives[os_name] = lint_archive
        elif lint_archive != "":
            raise ValueError(f"{runner_os}: unexpected prepared production lint archive digest")
        services[f"{os_name}-host-compiler"] = "host-compiler"
        for group in groups:
            jobs[f"{os_name}-{group}"].update(workflow_job="validation", compiler_required=True)
    for job, owner in services.items():
        jobs[job] = {"workflow_job": owner, "compiler_required": False, "gate_ids": [], "fixture_ids": []}
    return {
        "schema_version": 1, "tested_sha": tested_sha, "base_sha": tested_sha,
        "policy_digest": policy_digest(ROOT, POLICY_FILES),
        "inventory_digest": hash_json({"groups": groups, "fixtures": fixtures}),
        "selection_reason": "Complete nightly registry on Linux and Windows",
        "selection_key": hash_json(jobs), "workflow_jobs": list(FULL_JOBS), "required_jobs": sorted(jobs),
        "jobs": jobs, "selected_gate_ids": gate_ids, "selected_fixture_ids": fixture_ids,
        "compiler_input_key": compiler_keys, "compiler_sha256": archives, "production_lint_sha256": lint_archives,
    }


def verify_full(plan: dict, needs: dict, reports: Path, docker: Path, *, tested_sha: str,
                run_id: str, run_attempt: str) -> str:
    if set(needs) != set(FULL_JOBS) or any(not isinstance(job, dict) or job.get("result") != "success"
                                           for job in needs.values()):
        raise ValueError("Full requires successful selection, both host compilers, manifest, validation and Docker")
    selected = needs["groups"]["outputs"]
    if selected.get("full") != "true" or selected.get("tested_sha") != tested_sha:
        raise ValueError("the selected task is not Full for the caller's commit")
    expected = full_manifest(tested_sha, needs["host-compiler"]["outputs"],
                             prepared_production_lint=selected.get("prepared_production_lint", ""))
    digest = hash_json(expected)
    if hash_json(plan) != digest or needs["manifest"]["outputs"].get("digest") != digest:
        raise ValueError("the Full manifest differs from the current policy, coverage, compiler inputs or commit")
    gate_jobs = {job for job, coverage in expected["jobs"].items() if coverage["gate_ids"]}
    reports_by_job = result_files(reports, gate_jobs, run_attempt, prefix="full-result")
    for job, (attempt, path) in reports_by_job.items():
        report = read_result(path)
        platform, group = job.split("-", 1)
        if report.get("profile") != "nightly" or report.get("group") != group:
            raise ValueError(f"{job}: wrong profile or group")
        lint_archive = expected["production_lint_sha256"].get(platform)
        prepared = {"production-lint": lint_archive} if lint_archive and group.startswith("lint-production-") else None
        check_report(report, job, expected["jobs"][job], tested_sha=tested_sha, plan_digest=digest,
                     run_id=run_id, run_attempt=attempt, compiler_sha256=expected["compiler_sha256"][platform],
                     prepared_tools=prepared)
    artifact = needs["docker-site-editor"]["outputs"].get("artifact", "")
    produced = re.fullmatch(rf"full-docker-site-editor-{positive_id(run_id)}-([1-9][0-9]*)", artifact)
    if not produced or int(produced[1]) > int(positive_id(run_attempt)):
        raise ValueError("Docker report is not from a completed attempt of this run")
    result = (docker / "result.txt").read_text(encoding="utf-8")
    before = (docker / "source-before.sha256").read_bytes()
    if (not re.fullmatch(rf"returncode=0\nsource_commit={tested_sha}\nelapsed_s=[0-9]+\n", result)
            or not before or before != (docker / "source-after.sha256").read_bytes()):
        raise ValueError("site/editor Docker result is incomplete or bound to different sources")
    return digest


def github_outputs(values: dict) -> None:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as target:
        for name, value in values.items():
            text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
            target.write(f"{name}={text}\n")


def self_test() -> None:
    from ci_full_test import evidence_tests

    sha = "a" * 40
    expected = selection({}, sha)
    if not expected["full"] or not expected["docker"] or expected != selection({"source_sha": sha}, sha):
        raise ValueError("schedule and reusable Full must select the same complete inventory")
    if expected["groups"] != list(ci_gate.NIGHTLY_GROUPS) or expected["platforms"] != list(PLATFORMS.values()):
        raise ValueError("Full did not select all groups and platforms")
    for inputs in ({"platform": "linux"}, {"profile": "kernel"}, {"family": "trust"},
                   {"task": "frontend-security"}, {"independent_bootstrap": True}):
        if selection(inputs, sha)["full"]:
            raise ValueError(f"narrow diagnostics selected Full: {inputs}")
    for inputs in ({"source_sha": ""}, {"source_sha": "b" * 40}, {"source_sha": sha, "profile": "kernel"}, {"ref": sha},
                   {"family": "missing"}, {"profile": "kernel", "family": "lint"}):
        try:
            selection(inputs, sha)
        except ValueError:
            continue
        raise ValueError(f"invalid selection accepted: {inputs}")
    for family in ("lint", "lint-production"):
        expected_lint = [name for name in ci_gate.NIGHTLY_GROUPS if name.startswith(family + "-")]
        if selection({"family": family}, sha)["groups"] != expected_lint:
            raise ValueError(f"{family}: incomplete diagnostic family")
    if event_inputs("null", "schedule") or event_inputs("", "schedule") or event_inputs("{}", "workflow_dispatch"):
        raise ValueError("scheduled and default manual dispatch must select the complete profile")
    if selection({"family": "smith-pr"}, sha)["groups"] != ["smith-pr"]:
        raise ValueError("Full must retain the release candidate's PR Anvil corpus")
    evidence_tests()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    for option in ("select", "manifest", "verify", "self-test"):
        action.add_argument("--" + option, dest="action", action="store_const", const=option)
    parser.add_argument("--plan", type=Path, default=Path("_build/ci/full-manifest.json"))
    parser.add_argument("--reports", type=Path, default=Path("_build/ci/full-results"))
    parser.add_argument("--docker", type=Path, default=Path("_build/ci/full-docker"))
    args = parser.parse_args(argv)
    try:
        if args.action == "self-test":
            self_test()
        else:
            sha = checked_commit(ROOT, os.environ["GITHUB_SHA"])
            if args.action == "select":
                inputs = event_inputs(os.environ.get("FULL_INPUTS", ""), os.environ["GITHUB_EVENT_NAME"])
                github_outputs(selection(inputs, sha))
            elif args.action == "manifest":
                plan = full_manifest(sha, json_object(os.environ["FULL_PRODUCER"]),
                                     prepared_production_lint=os.environ["FULL_PREPARED_PRODUCTION_LINT"])
                args.plan.parent.mkdir(parents=True, exist_ok=True)
                args.plan.write_bytes(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("ascii"))
                github_outputs({"digest": hash_json(plan)})
            else:
                digest = verify_full(read_result(args.plan),
                                     json_object(os.environ["FULL_NEEDS"]), args.reports, args.docker,
                                     tested_sha=sha, run_id=os.environ["GITHUB_RUN_ID"],
                                     run_attempt=os.environ["GITHUB_RUN_ATTEMPT"])
                if sha256_file(args.plan) != digest:
                    raise ValueError("downloaded Full manifest bytes differ from the producer digest")
                github_outputs({"complete": True, "tested_sha": sha, "manifest_sha256": digest})
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"CI_FULL: FAIL {exc}", file=sys.stderr)
        return 1
    print(f"CI_FULL: PASS {args.action}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
