"""Publish a native policy profile from the current host-bound validation."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

from ci_plan import checked_commit, json_object, positive_id
from repo_support import configure_native_stack, native_gate_report_errors, sha256_bytes, sha256_file, write_json_atomic

ROOT = Path(__file__).resolve().parents[1]
PARENT_PROFILE = "control-plane-native"
PARENT_DIRECTORY = Path("_build/ci/host-bound")
PARENT_REPORT = PARENT_DIRECTORY / "inventory-validation/repo-gate.json"
PROFILES = {
    "github-workflow-gate": ("workflow-native", "_build/github_workflow_gate/native-workflow", "workflow-policy-selftests"),
    "github-project-gate": ("project-native", "_build/github_project_gate/native-project", "version-baseline-parity"),
    "docs-examples": ("docs-native", "_build/docs_examples_gate/native-docs", "markdown-inventory-parity"),
}
SHA256 = re.compile(r"[a-f0-9]{64}")


def regular_file(path: Path) -> Path:
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"{path}: expected a regular file in this checkout")
    return path


def listed_checks(binary: Path, profile: str) -> list[str]:
    listing = subprocess.check_output(
        [str(binary), "--profile", profile, "--list"], cwd=ROOT, text=True, timeout=30,
    )
    names = []
    for row in listing.splitlines():
        check = re.fullmatch(r"BLOCKING ([a-z0-9][a-z0-9-]*)", row)
        if not check or check[1] in names:
            raise ValueError(f"{profile}: invalid or duplicate native inventory row {row!r}")
        names.append(check[1])
    if not names:
        raise ValueError(f"{profile}: empty native check inventory")
    return names


def write_profile(gate: str, report: Path, digest: str, plan_digest: str, out: Path) -> None:
    profile, expected_out, parity_check = PROFILES[gate]
    directory = ROOT / out
    if directory != ROOT / expected_out or directory.resolve() != directory:
        raise ValueError(f"{out}: expected the output directory for {gate}")
    output = directory / "repo-gate.json"
    output.unlink(missing_ok=True)
    if not SHA256.fullmatch(digest) or not SHA256.fullmatch(plan_digest):
        raise ValueError("the successful host-bound parent and validation plan must supply SHA-256 digests")
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise ValueError("host-bound report reuse requires a hosted validation job")
    source = ROOT / report
    if source != ROOT / PARENT_REPORT:
        raise ValueError(f"{report}: expected the host-bound report in this checkout")
    content = regular_file(source).read_bytes()
    if sha256_bytes(content) != digest:
        raise ValueError(f"{report}: report changed after host-bound validation")
    native = json_object(content.decode("utf-8"))
    errors = native_gate_report_errors(native, profile=PARENT_PROFILE, native_returncode=0)
    if errors:
        raise ValueError(f"{report}: " + "; ".join(errors))
    parent = json_object(regular_file(ROOT / PARENT_DIRECTORY / "host-bound.json").read_text(encoding="utf-8"))
    validation = parent.get("validation")
    if (parent.get("kind") != "ouro.host-bound-control-plane-report.v3" or parent.get("version") != "3"
            or parent.get("pass") is not True or not isinstance(validation, dict)
            or validation.get("profile") != PARENT_PROFILE or validation.get("status") != "pass"
            or not isinstance(validation.get("report"), str) or ROOT / validation["report"] != source):
        raise ValueError(f"{report}: host-bound parent did not accept this report")

    tools = ROOT / (os.environ.get("OURO_C_BUILD_DIR") or "_build/c")
    if not tools.is_relative_to(ROOT / "_build"):
        raise ValueError(f"{tools}: expected the tool in this checkout's build directory")
    binary = tools / "ouro-repo-gate"
    binary = regular_file(binary if binary.is_file() and os.access(binary, os.X_OK) else binary.with_suffix(".exe"))
    tool_digest = sha256_file(binary)
    configure_native_stack()
    # The executable lists its policy and parity checks without running them.
    inventory = set(listed_checks(binary, PARENT_PROFILE))
    checks = listed_checks(binary, profile)
    rows = {row["name"]: row for row in native["gates"]}
    if (len(rows) != len(native["gates"]) or set(rows) != inventory or parity_check not in checks or not set(checks) <= inventory
            or any(row["blocking"] is not True for row in rows.values())):
        raise ValueError(f"{report}: blocking check IDs differ from the native profile inventory for {profile}")
    if sha256_file(binary) != tool_digest:
        raise ValueError(f"{binary}: native tool changed while listing policy checks")
    origin = {
        "gate": "host-bound-inventory", "profile": PARENT_PROFILE, "report": PARENT_REPORT.as_posix(),
        "report_sha256": digest, "tool_sha256": tool_digest, "plan_digest": plan_digest,
        "tested_sha": checked_commit(ROOT, os.environ["GITHUB_SHA"]),
        "run_id": positive_id(os.environ["GITHUB_RUN_ID"]), "run_attempt": positive_id(os.environ["GITHUB_RUN_ATTEMPT"]),
    }
    if sha256_file(regular_file(source)) != digest:
        raise ValueError(f"{report}: host-bound report changed while listing policy checks")
    write_json_atomic(output, {**native, "profile": profile, "gates": [rows[name] for name in checks], "delegated_from": origin})
    print(f"CI_POLICY_RECEIPT {gate} source={PARENT_REPORT.as_posix()} sha256={digest} checks={len(checks)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gate", choices=PROFILES, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--plan-digest", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        write_profile(args.gate, args.report, args.sha256, args.plan_digest, args.out)
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"CI_POLICY_RECEIPT: FAIL {args.gate}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
