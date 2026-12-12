"""Canonical inputs and coverage for hosted CI manifests."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from typing import TYPE_CHECKING

from repo_support import hash_json, sha256_file

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path


SCOPED_PR_GATES = frozenset({
    "lint-changed-fast", "lint-semantic-contracts", "analyze-precision-affected",
    "compiler-depth-contracts", "docs-text", "parity-smoke",
})

# Every group that consumes the test runner also consumes its collector.
PREPARED_JOB_FAMILIES = {
    "prepared-smith": ("smith",),
    "prepared-nightly": ("smith",),
    "prepared-production-lint": ("production-lint",),
    "prepared-lint": ("lint",),
    "prepared-lint-collector": ("lint", "collector"),
    "prepared-analyzer-drive": ("analyzer-drive",),
    "prepared-analyzer-drive-collector": ("analyzer-drive", "collector"),
    "prepared-analyzer-drive-repo-gate": ("analyzer-drive", "repo-gate"),
    "prepared-analyzer-drive-collector-repo-gate": ("analyzer-drive", "collector", "repo-gate"),
    "prepared-language-tools": ("lint", "analyzer-drive"),
    "prepared-collector": ("collector",),
    "prepared-repo-gate": ("repo-gate",),
    "prepared-test-collector": ("test", "collector"),
    "prepared-collector-repo-gate": ("collector", "repo-gate"),
    "prepared-all": ("test", "collector", "repo-gate"),
}
_PREPARED_FAMILIES = frozenset(family for families in PREPARED_JOB_FAMILIES.values() for family in families)
PR_MATRIX_OUTPUTS = {
    "fast-host": "fast_matrix", "quick-firewall": "direct_matrix", "stage-fixpoint": "stage_fixpoint_matrix",
    **{job: job.replace("-", "_") + "_matrix" for job in PREPARED_JOB_FAMILIES},
}
PR_WORKFLOW_JOBS = frozenset({
    "paths", "host-compiler", "dependency-review", "docs", "kernel-validation", "site", "editor",
    "portable-kernel-smoke", "windows-validation", *PR_MATRIX_OUTPUTS,
    *(f"prepare-{family}" for family in _PREPARED_FAMILIES),
})


def compiler_workflow_job(group: str, demand: Mapping[str, Sequence[str]]) -> str:
    if demand.keys() != _PREPARED_FAMILIES:
        raise ValueError(f"{group}: invalid prepared tool family inventory")
    families = {family for family, groups in demand.items() if group in groups}
    if not families:
        return "stage-fixpoint" if group == "stage-fixpoint" else "quick-firewall"
    if families == {"smith"}:
        return "prepared-nightly" if group == "smith-nightly" else "prepared-smith"
    for job, required in PREPARED_JOB_FAMILIES.items():
        if families == set(required):
            return job
    raise ValueError(f"{group}: unsupported prepared tool combination {sorted(families)}")


def pr_matrix_row(group: str, gate_ids: Sequence[str], demand: Mapping[str, Sequence[str]], mode: str) -> dict:
    return {"group": group, "gates": list(gate_ids), "prepared_tools_mode": mode,
            **{family.replace("-", "_"): group in groups for family, groups in demand.items()}}


def planned_command(command: Sequence[str]) -> list[str]:
    return ["python" if command[0] == sys.executable else command[0], *command[1:]]


def scoped_commands(gate_ids: Iterable[str], lint_sources: Sequence[str], analyzer_families: Sequence[str],
                    analyzer_cores: Sequence[str] = (), *, pull_request: bool = False) -> dict[str, list[str]]:
    lint_families = ["--family", "language"]
    if not pull_request:
        lint_families.extend(("--family", "style"))
    commands = {
        "docs-text": ["python", "-B", "scripts/docs_text_gate.py"],
        "parity-smoke": ["sh", "scripts/parity_suite.sh", "--smoke"],
        "lint-changed-fast": ["sh", "scripts/ouro1.sh", "lint", "--deny", *lint_families, "--", *lint_sources],
        "lint-semantic-contracts": ["sh", "scripts/lint_suite.sh", "--phase=contracts"],
        "analyze-precision-affected": ["sh", "scripts/analyze_precision_suite.sh", "--profile=contracts",
                                       *(f"--family={family}" for family in analyzer_families), *(f"--core={core}" for core in analyzer_cores)],
        "compiler-depth-contracts": ["python", "scripts/kernel_scale.py", "--profile", "depth", "--scope", "contracts",
                                     "--out", "_build/kernel_scale/depth-contracts"],
    }
    return {name: commands[name] for name in gate_ids if name in SCOPED_PR_GATES}


def json_object(text: str) -> dict:
    def unique_keys(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"duplicate JSON key {key!r}")
            obj[key] = value
        return obj

    value = json.loads(text, object_pairs_hook=unique_keys)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def checked_commit(root: Path, event_sha: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{40}", event_sha):
        raise ValueError("expected the full GitHub event SHA")
    # An annotated release tag can name a tag object. Compare the commits on both sides.
    commits = subprocess.check_output(
        ["git", "rev-parse", "HEAD^{commit}", event_sha + "^{commit}"], cwd=root, text=True, timeout=30,
    ).splitlines()
    if len(commits) != 2 or commits[0] != commits[1] or not re.fullmatch(r"[a-f0-9]{40}", commits[0]):
        raise ValueError("checked-out commit differs from the event commit")
    return commits[0]


def positive_id(value: str | int) -> str:
    if not re.fullmatch(r"[1-9][0-9]*", str(value)):
        raise ValueError("expected a positive GitHub run or attempt number")
    return str(value)


def policy_digest(root: Path, paths: Iterable[str]) -> str:
    return hash_json({path: sha256_file(root / path) for path in sorted(set(paths))})


def smith_surface_cases(gates: Iterable[str]) -> dict[str, list[str]]:
    selected = set(gates).intersection(("ouro-smith", "ouro-smith-nightly"))
    if not selected:
        return {}
    from anvil import PROFILES
    from ourosmith.surface.inventory import seed_case_ids

    cases = {}
    for gate in sorted(selected):
        profile = "pr" if gate == "ouro-smith" else "nightly"
        config = PROFILES[profile]
        seeds = range(config["seed_base"], config["seed_base"] + config["seeds"])
        cases[gate] = list(seed_case_ids(profile, seeds))
    return cases


def coverage_jobs(gate_owners: Mapping[str, Sequence[str]],
                  fixtures: Mapping[str, Sequence[str]]) -> dict[str, dict[str, list[str]]]:
    jobs = {}
    for job, gate_ids in gate_owners.items():
        if len(set(gate_ids)) != len(gate_ids):
            raise ValueError(f"{job}: duplicate gate in CI plan")
        selected = []
        for gate in gate_ids:
            if gate.startswith("compiler-checking-") and not fixtures.get(gate):
                raise ValueError(f"{job}: missing fixture inventory for {gate}")
            selected.extend(fixtures.get(gate, ()))
        if len(set(selected)) != len(selected):
            raise ValueError(f"{job}: duplicate fixture in CI plan")
        jobs[job] = {"gate_ids": sorted(gate_ids), "fixture_ids": selected}
    return jobs
