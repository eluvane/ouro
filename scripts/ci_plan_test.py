"""Exercise hosted plan selection without running the selected gates."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from textwrap import indent
from unittest.mock import patch

from ci_plan import PREPARED_JOB_FAMILIES, PR_MATRIX_OUTPUTS, compiler_workflow_job, coverage_jobs
from ci_prepared_tools import FAMILIES, consumes
from local_scheduler_test import scheduler_host
from repo_support import hash_json


def hosted_policy_scheduler_failures(ci) -> list[str]:
    failures = []
    gates = {gate.name: gate for gate in ci.gates()}
    parent = "host-bound-inventory"
    selected = [gates[name] for name in ("github-workflow-gate", "config-show", "github-project-gate", parent, "docs-examples")]
    with (scheduler_host(1), TemporaryDirectory() as temporary, patch.object(ci, "available_memory_mib", return_value=3072),
          patch.dict(os.environ, {"GITHUB_ACTIONS": "true", ci.ci_results.PLAN_ENV: "b" * 64})):
        root = Path(temporary).resolve()
        report = root / ci.HOST_BOUND_POLICY_REPORT
        report.parent.mkdir(parents=True)
        ordered, destinations = ci.hosted_policy_receipts(selected, "checks")
        for directory in destinations.values():
            (root / directory).mkdir(parents=True)
        for mode in ("success", "failed process", "missing report", "failed child"):
            observed = []
            report.write_bytes(b"old")
            for directory in destinations.values():
                (root / directory / "repo-gate.json").write_bytes(b"old")

            def probe(gate, *, workspace, mode=mode, observed=observed, capture_native_policy=False, **_kwargs):
                observed.append(gate.name)
                ok = True
                evidence = {}
                if gate.name == parent:
                    if report.exists() or any((root / directory / "repo-gate.json").exists() for directory in destinations.values()):
                        failures.append("previous policy evidence survived until the producer command")
                    if mode != "missing report":
                        report.write_bytes(b"fresh")
                    ok = mode != "failed process"
                    if ok and capture_native_policy:
                        try:
                            evidence["native_policy_sha256"] = ci.native_policy_report_digest(workspace)
                        except OSError:
                            ok = False
                elif gate.name in destinations:
                    digest = gate.cmd[gate.cmd.index("--sha256") + 1]
                    expected = ci.sha256_bytes(b"fresh") if mode in {"success", "failed child"} else ""
                    if (workspace != root or gate.cmd[1] != "scripts/ci_policy_receipt.py" or digest != expected
                            or gate.cmd[gate.cmd.index("--plan-digest") + 1] != "b" * 64):
                        failures.append("policy receipt did not use this checkout's successful parent")
                    ok = bool(digest) and not (mode == "failed child" and gate.name == "github-project-gate")
                return {"name": gate.name, "returncode": 0 if ok else 1, "blocking": True, "status": "pass" if ok else "fail", **evidence}

            with (patch.object(ci, "ROOT", root), patch.object(ci, "run_gate", side_effect=probe),
                  redirect_stdout(StringIO()), redirect_stderr(StringIO())):
                results, _ = ci.schedule_gates(selected, out=root / "reports", profile="pr", group="checks",
                                               jobs=1, fail_fast=False)
            expected_failed = {parent, *destinations} if mode in {"failed process", "missing report"} else set()
            if mode == "failed child":
                expected_failed.add("github-project-gate")
            if (observed != [gate.name for gate in ordered] or not observed or observed[0] != parent
                    or {name for name, row in results.items() if row["status"] != "pass"} != expected_failed):
                failures.append("host-bound co-selection lost ordering, failure, or unrelated coverage")
        if ci.hosted_policy_receipts(selected, None)[1] or ci.hosted_policy_receipts([gates["github-workflow-gate"]], "checks")[1]:
            failures.append("a different workspace or absent host-bound gate supplied reusable evidence")
        with patch.dict(os.environ, {ci.ci_results.PLAN_ENV: ""}):
            if ci.hosted_policy_receipts(selected, "checks")[1]:
                failures.append("a standalone policy gate consumed hosted evidence")
    return failures


def hosted_pr_cache_contract_failures(ci) -> list[str]:
    try:
        workflow = (ci.ROOT / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8")
        action = (ci.ROOT / ".github/actions/pr-compiler-cache/action.yml").read_text(encoding="utf-8")
    except OSError as error:
        return [f"cannot read the PR compiler cache contract: {error}"]

    field = ci.workflow_field
    uses = "./.github/actions/pr-compiler-cache"
    key = "${{ steps.inputs.outputs.key }}"
    history = "${{ steps.inputs.outputs.historical_key }}"
    scope = ("${{ github.event_name == 'pull_request' && github.event.pull_request.head.repo.id == github.event.repository.id"
             " && github.ref == format('refs/pull/{0}/merge', github.event.pull_request.number)"
             " && steps.compiler-cache.outputs.cache-hit != 'true' }}")
    miss = "${{ steps.pr-compiler-cache.outcome == 'success' && steps.pr-compiler-cache.outputs.verified != 'true' }}"

    def check_callers(content):
        issues = []
        if content.count("\n        uses: " + uses + "\n") != 6:
            issues.append("only the three PR compiler jobs may restore and publish this cache")
        for job_name, bundle in (("host-compiler", "bundle"), ("portable-kernel-smoke", "pr-bundle"),
                                 ("windows-validation", "pr-bundle")):
            job = ci.workflow_job(content, job_name)
            restore = ci.workflow_step(job, "Restore exact PR compiler")
            digest = "${{ steps." + bundle + ".outputs.sha256 }}"
            seal = ci.workflow_step(job, f"Seal PR compiler {key} {history} {digest}")
            if (set(field(job, "permissions", 4).splitlines()) != {"contents: read", "actions: read"}
                    or field(restore, "if", 8) != scope or field(restore, "id", 8) != "pr-compiler-cache"
                    or field(seal, "if", 8) != (miss if bundle == "bundle" else "${{ steps.pr-bundle.outcome == 'success' }}")
                    or field(seal, "compiler-sha256", 10) != digest):
                issues.append(f"{job_name}: PR cache restore or publication lost its producer scope")
            for step, mode in ((restore, "restore"), (seal, "save")):
                if (field(step, "uses", 8) != uses or field(step, "mode", 10) != mode
                        or field(step, "key", 10) != key or field(step, "historical-key", 10) != history):
                    issues.append(f"{job_name}: {mode} must bind both compiler keys to the local action")
            if bundle == "pr-bundle" and field(ci.workflow_step(job, "Export PR compiler"), "if", 8) != miss:
                issues.append(f"{job_name}: PR compiler export must require a scoped cache miss")
        for family in ("test", "collector", "repo-gate"):
            job = ci.workflow_job(content, "prepare-" + family)
            prepare = ci.workflow_action_step(job, "./.github/actions/prepare-tools")
            seal = ci.workflow_step(job, "Prepared tool cache ${{ steps.tools.outputs.input-key }} ${{ steps.tools.outputs.sha256 }}")
            if (field(job, "name", 4) != "Prepare " + family or field(prepare, "id", 8) != "tools"
                    or field(seal, "if", 8) != "${{ steps.tools.outputs.cache-published == 'true' }}"):
                issues.append(f"{family}: the producer must seal its tool input key and digest only after cache publication")
        return issues

    def check_action(content):
        issues = []
        runs = field(content, "runs", 0)
        steps = indent(field(runs, "steps", 0) + "\n", "      ")
        outputs = field(field(content, "outputs", 0), "verified", 0)
        if field(runs, "using", 0) != "composite" or field(outputs, "value", 0) != "${{ steps.imported.outputs.verified || 'false' }}":
            issues.append("the PR cache may report a hit only after verified import")
        lines = steps.splitlines()
        transports = [line.strip() for line in lines if line.startswith("        uses:")]
        if (len(transports) != 1 or not transports[0].startswith("uses: actions/upload-artifact@")
                or sum(line.startswith("        run:") for line in lines) != 3
                or any(line.lstrip().startswith(("restore-keys:", "pattern:")) for line in lines)):
            issues.append("only the verified artifact lookup may download a prior compiler")
        cli = "${{ runner.os == 'Windows' && 'python' || 'python3' }} scripts/ci_pr_compiler_cache.py "
        for name, step_id, operation, guard, digest in (
            ("Find a completed compiler producer", "origin", "lookup", "${{ inputs.mode == 'restore' }}", ""),
            ("Verify the compiler archive", "imported", "import", "${{ steps.origin.outputs.sha256 != '' }}", "${{ steps.origin.outputs.sha256 }}"),
            ("Stage the checked compiler export", "staged", "stage", "${{ inputs.mode == 'save' }}", "${{ inputs.compiler-sha256 }}"),
        ):
            step = ci.workflow_step(steps, name)
            if (field(step, "id", 8) != step_id or field(step, "run", 8) != cli + operation + ' >> "$GITHUB_OUTPUT"' or field(step, "if", 8) != guard
                    or field(step, "PR_COMPILER_KEY", 10) != "${{ inputs.key }}"
                    or field(step, "PR_HISTORICAL_KEY", 10) != "${{ inputs.historical-key }}"
                    or field(step, "OURO_CACHE_READ_TOKEN", 10) != ("${{ github.token }}" if operation == "lookup" else "")
                    or field(step, "PR_COMPILER_SHA256", 10) != digest):
                issues.append(f"PR compiler cache {operation} must use its sealed inputs and expected digest")
        marker = ci.workflow_step(steps, "Publish the compiler cache marker")
        if (not field(marker, "uses", 8).startswith("actions/upload-artifact@")
                or field(marker, "if", 8) != "${{ steps.staged.outputs.marker != '' }}"
                or field(marker, "name", 10) != "${{ steps.staged.outputs.marker }}"
                or field(marker, "path", 10) != "${{ steps.staged.outputs.payload }}"
                or field(marker, "if-no-files-found", 10) != "error"):
            issues.append("the compiler cache must publish the marker from its checked export")
        return issues

    def check_npm(content):
        issues = []
        same_repo = "${{ github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository }}"
        for job_name in ("site", "editor"):
            job = ci.workflow_job(content, job_name)
            restore = ci.workflow_step(job, "Restore PR npm downloads")
            save = ci.workflow_step(job, "Save PR npm downloads")
            save_guard = ("${{ steps.pr-npm-downloads.outputs.cache-primary-key != '' && steps.pr-npm-downloads.outputs.cache-hit != 'true'"
                          " && steps." + job_name + "-npm-cache.outputs.cache-hit != 'true' }}")
            if (field(restore, "id", 8) != "pr-npm-downloads" or field(restore, "if", 8) != same_repo or field(save, "if", 8) != save_guard
                    or field(save, "key", 10) != "${{ steps.pr-npm-downloads.outputs.cache-primary-key }}"
                    or any(field(step, "path", 10) != "~/.npm/_cacache" for step in (restore, save))):
                issues.append(f"{job_name}: only same-repository pull requests may restore and save npm downloads")
        editor = ci.workflow_job(content, "editor")
        for name, command in (("Install dependencies", "npm ci --prefer-offline --no-audit --no-fund"), ("Test", "npm test")):
            step = ci.workflow_step(editor, name)
            if field(step, "if", 8) or field(step, "run", 8) != command or field(step, "working-directory", 8) != "editors/vscode":
                issues.append(f"editor must always run {command} in its package")
        return issues

    issues = ci.workflow_regression_failures(check_callers, workflow, (
        ("host-compiler", "github.event.pull_request.head.repo.id == github.event.repository.id && ", ""),
        ("portable-kernel-smoke", "compiler-sha256: ${{ steps.pr-bundle.outputs.sha256 }}", "compiler-sha256: ${{ github.sha }}"),
        ("windows-validation", "steps.pr-bundle.outcome == 'success'", "always()"),
        ("prepare-collector", "steps.tools.outputs.cache-published == 'true'", "steps.tools.outcome == 'success'"),
        ("prepare-repo-gate", "Prepared tool cache ${{ steps.tools.outputs.input-key }}", "Prepared tool cache ${{ inputs.family }}"),
    ))
    issues.extend(ci.workflow_regression_failures(check_action, action, (
        ("", "steps.imported.outputs.verified || 'false'", "steps.origin.outputs.sha256 != ''"),
        ("", "PR_COMPILER_SHA256: ${{ steps.origin.outputs.sha256 }}", "PR_COMPILER_SHA256: ${{ inputs.compiler-sha256 }}"),
        ("", "    - name: Verify the compiler archive\n", "    - name: Restore by prefix\n      uses: actions/cache/restore@"
         + "a" * 40 + "\n      with:\n        restore-keys: ouro-pr-compiler-\n    - name: Verify the compiler archive\n"),
        ("", "    - name: Verify the compiler archive\n", "    - name: Unchecked restore\n      shell: bash\n"
         "      run: echo unverified\n    - name: Verify the compiler archive\n"),
        ("", "scripts/ci_pr_compiler_cache.py stage", "scripts/ci_pr_compiler_cache.py lookup"),
        ("", "name: ${{ steps.staged.outputs.marker }}", "name: ${{ github.sha }}"),
        ("", "path: ${{ steps.staged.outputs.payload }}", "path: _build/ci/**"),
    )))
    issues.extend(ci.workflow_regression_failures(check_npm, workflow, (
        ("editor", "github.event.pull_request.head.repo.full_name == github.repository", "true"),
        ("site", "path: ~/.npm/_cacache", "path: ~/.npm"),
        ("editor", "        run: npm test", "        if: false\n        run: npm test"),
    )))
    return issues


def prepared_group_contract_failures(ci) -> list[str]:
    failures = []
    gates = {gate for names in ci.HOSTED_PR_GROUPS.values() for gate in names}
    if any(consumes("test", gate) and not consumes("collector", gate) for gate in gates):
        failures.append("a test runner consumer has no collector dependency")
    empty_demand = dict.fromkeys(FAMILIES, ())
    for demand in ({family: () for family in FAMILIES if family != "smith"}, {**empty_demand, "unknown": ()}):
        try:
            compiler_workflow_job("tests", demand)
        except ValueError:
            continue
        failures.append("planner accepted a different prepared tool family inventory")
    for families in (("test",), ("test", "repo-gate")):
        demand = {family: ["tests"] if family in families else [] for family in FAMILIES}
        try:
            compiler_workflow_job("tests", demand)
        except ValueError:
            continue
        failures.append(f"planner accepted unsupported tools {families}")
    cases = (
        (("github-workflow-gate", "compiler-boundary", "test", "parity"), {
            "checks": "prepared-repo-gate", "tests": "prepared-collector-repo-gate", "checks-parity": "prepared-collector",
        }),
        (("github-workflow-gate", "pkg", "compiler-boundary", "test", "parity", "runtime-io", "memory-budget"), {
            "checks": "prepared-collector-repo-gate", "tests": "prepared-all", "checks-parity": "prepared-collector",
            "runtime-io": "prepared-test-collector", "analysis": "prepared-collector-repo-gate",
        }),
        (("memory-budget", "fix", "github-project-gate"), {
            "analysis": "prepared-analyzer-drive-repo-gate", "checks-language-tools": "prepared-analyzer-drive",
            "checks": "prepared-repo-gate",
        }),
        (("memory-budget", "analyze-precision", "github-project-gate"), {
            "analysis": "prepared-analyzer-drive-collector-repo-gate", "analyzer": "prepared-analyzer-drive-collector",
            "checks": "prepared-repo-gate",
        }),
        (("ouro-smith", "stage-loop-fixpoint-and-generated-drift", "ouro-smith-nightly"), {
            "smith": "quick-firewall", "trust": "quick-firewall",
        }),
        (("stage-loop-fixpoint-and-generated-drift", "ouro-smith-nightly"), {"trust": "quick-firewall"}),
        (("ouro-smith",), {"smith": "quick-firewall"}),
        (("lint-fixtures", "lint-clippy", "lint-semantic-contracts", "analyze-precision", "fix"), {
            "lint-fixtures": "prepared-lint", "lint-clippy": "prepared-lint-collector", "lint-contracts": "prepared-lint",
            "analyzer": "prepared-analyzer-drive-collector", "checks-language-tools": "prepared-language-tools",
        }),
        (("analyze-precision", "fix"), {
            "analyzer": "prepared-analyzer-drive", "checks-language-tools": "prepared-analyzer-drive",
        }),
        (("lint-production-1", "fmt"), {
            "lint-production-1": "quick-firewall", "checks-language-tools": "quick-firewall",
        }),
        (("lint-production-1", "lint-production-4", "lint-fixtures", "fmt"), {
            "lint-production-1": "prepared-production-lint", "lint-production-4": "prepared-production-lint",
            "lint-fixtures": "quick-firewall", "checks-language-tools": "quick-firewall",
        }),
    )
    for gates, expected in cases:
        selection = ci.PathSelection("pr", True, False, False, False, (), gates=(*gates, "ci-runner-selftest"))
        for mode in ("enabled", "with-smith", "disabled"):
            with patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": mode}), patch.object(ci, "compiler_input_key", return_value="b" * 64):
                plan, outputs = ci.hosted_plan(selection, "1" * 40, "2" * 40, pr_head=None, dependency_review=False)
            assigned = {}
            for owner, output in PR_MATRIX_OUTPUTS.items():
                rows = outputs[output]["include"]
                flag = output.removesuffix("_matrix") + "_required"
                if outputs[flag] is not bool(rows) or plan["selection_flags"][flag] is not bool(rows):
                    failures.append(f"{output}: wrong selection flag")
                for row in rows:
                    group = row["group"]
                    families = PREPARED_JOB_FAMILIES.get(owner, ())
                    if (group in assigned or plan["jobs"][group]["workflow_job"] != owner or row["gates"] != plan["jobs"][group]["gate_ids"]
                            or row["prepared_tools_mode"] != mode
                            or any(row[family.replace("-", "_")] is not (family in families)
                                   or (group in plan["prepared_consumers"][family]) != (family in families)
                                   for family in FAMILIES)):
                        failures.append(f"{group}: duplicate, misplaced or incomplete matrix row")
                    assigned[group] = owner
            routed = dict.fromkeys(expected, "quick-firewall") if mode == "disabled" else dict(expected)
            if mode == "with-smith" and "trust" in expected and "smith" in expected:
                del routed["trust"]
                routed.update({"smith": "prepared-smith", "stage-fixpoint": "stage-fixpoint", "smith-nightly": "prepared-nightly"})
            elif "trust" in expected and plan["jobs"]["trust"]["gate_ids"] != sorted(ci.NIGHTLY_GROUPS["trust"]):
                failures.append("a plan without a shared Anvil producer split the local stage and nightly checks")
            if assigned != {**routed, "fast-host": "fast-host"}:
                failures.append(f"wrong prepared-tool route for {gates} with sharing {mode}: {assigned}")
            lint = sorted(group for group, owner in routed.items() if owner == "prepared-production-lint")
            if (plan["prepared_consumers"]["production-lint"] != lint or outputs["prepare_production_lint"] is not bool(lint)
                    or ("prepare-production-lint" in plan["jobs"]) != bool(lint)):
                failures.append(f"wrong production lint producer demand for {gates} with sharing {mode}")
            if "trust" in expected:
                fixpoint, nightly = "stage-loop-fixpoint-and-generated-drift", "ouro-smith-nightly"
                workers = {"trust": [fixpoint, nightly]} if "trust" in routed else {"stage-fixpoint": [fixpoint], "smith-nightly": [nightly]}
                with patch.object(ci, "hosted_pr_selection", return_value=selection), patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": mode}):
                    for group, gate_ids in workers.items():
                        output = StringIO()
                        with redirect_stdout(output):
                            rc = ci.main(["--profile", "pr", "--group", group, "--hosted-plan", "--changed-paths-json", "[]",
                                          "--selection-key", plan["selection_key"], "--list"])
                        if rc or [line.split()[1] for line in output.getvalue().splitlines()] != gate_ids:
                            failures.append(f"{group}: worker did not select its planned trust gates in {mode} mode")
    return failures


def suite_cache_workflow_failures(ci) -> list[str]:
    github = ci.ROOT / ".github"
    pr = (github / "workflows/ouro-pr.yml").read_text(encoding="utf-8")
    full = (github / "workflows/ouro-nightly-full.yml").read_text(encoding="utf-8")
    compiler_action = (github / "actions/pr-compiler-group/action.yml").read_text(encoding="utf-8")
    compiler_steps = indent(ci.workflow_field(ci.workflow_field(compiler_action, "runs", 0), "steps", 0), "      ")
    failures = []
    for content, producer, checkout, select in (
        (pr, "paths", "Checkout", "Select jobs"),
        (full, "groups", "Checkout caller revision", "Resolve immutable commit and validation inventory"),
    ):
        job = ci.workflow_job(content, producer)
        digest = ci.workflow_step(job, "Hash tracked suite inputs")
        if (ci.workflow_field(job, "suite_cache_digest", 6) != "${{ steps.suite-cache.outputs.digest }}"
                or ci.workflow_field(digest, "id", 8) != "suite-cache"
                or ci.workflow_field(digest, "uses", 8) != "./.github/actions/suite-cache-key"
                or not job.find(ci.workflow_step(job, checkout)) < job.find(digest) < job.find(ci.workflow_step(job, select))):
            failures.append(f"{producer}: worker cache keys must use the shared digest from the tested checkout")
    for worker in sorted(PR_MATRIX_OUTPUTS.keys() - {"fast-host"}):
        action = ci.workflow_action_step(ci.workflow_job(pr, worker), "./.github/actions/pr-compiler-group")
        for field, value in (
            ("suite-cache-digest", "needs.paths.outputs.suite_cache_digest"),
            ("compiler-key", "needs.host-compiler.outputs.key"),
            ("worker-budget", "vars.OURO_PR_JOBS || 'auto'"),
        ):
            if ci.workflow_field(action, field, 10) != "${{ " + value + " }}":
                failures.append(f"{worker}: missing compiler action input {field}")
    budget = ci.workflow_step(compiler_steps, "Select Linux worker budget")
    if ci.workflow_field(budget, "OURO_JOBS", 10) != "${{ inputs.worker-budget }}":
        failures.append("Compiler worker budget must come from the workflow caller")
    pr_restore = ci.workflow_step(compiler_steps, "Restore cache")
    docs_restore = ci.workflow_step(ci.workflow_job(pr, "docs"), "Restore docs tools")
    kernel = ci.workflow_job(pr, "kernel-validation")
    kernel_restore = ci.workflow_step(kernel, "Restore cache")
    full_validation = ci.workflow_job(full, "validation")
    full_restore = ci.workflow_step(full_validation, "Restore cache")
    if ci.workflow_field(full_restore, "if", 8) != "${{ !inputs.disable_cache && !inputs.independent_bootstrap }}":
        failures.append("Full suite cache restore must respect cold runs")
    branch_miss = ("(github.ref == 'refs/heads/main' || github.ref == 'refs/heads/master')"
                   " && steps.ouro-cache.outputs.cache-hit != 'true'")
    for name, job, trigger in (
        ("kernel", kernel, "github.event_name == 'push'"),
        ("Full", full_validation, "!inputs.disable_cache && !inputs.independent_bootstrap && !inputs.source_sha &&"
         " (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')"),
    ):
        scan = ci.workflow_step(job, "Check suite cache files")
        save = ci.workflow_step(job, "Save cache")
        if (ci.workflow_field(scan, "if", 8) != "${{ " + trigger + " && " + branch_miss + " }}"
                or ci.workflow_field(scan, "id", 8) != "suite-cache-files"
                or ci.workflow_field(scan, "uses", 8) != "./.github/actions/suite-cache-files"
                or job.find(scan) >= job.find(save)
                or ci.workflow_field(save, "if", 8) != "${{ steps.suite-cache-files.outputs.present == 'true' }}"
                or ci.workflow_field(save, "path", 10) != "_cache/ouro"
                or ci.workflow_field(save, "key", 10) != "${{ steps.ouro-cache.outputs.cache-primary-key }}"):
            failures.append(f"{name}: suite cache writes require an allowed trigger, a cache miss and a populated cache")
    for name, restore, source, additional_prefix in (
        ("compiler validation", pr_restore, "inputs.suite-cache-digest", "\n${{ env.TESTS_CACHE_PREFIX }}"),
        ("docs", docs_restore, "needs.paths.outputs.suite_cache_digest", ""),
        ("kernel", kernel_restore, "needs.paths.outputs.suite_cache_digest", ""),
        ("Full", full_restore, "needs.groups.outputs.suite_cache_digest", ""),
    ):
        if (ci.workflow_field(restore, "key", 10) != "${{ env.SUITE_CACHE_PREFIX }}${{ " + source + " }}"
                or ci.workflow_field(restore, "restore-keys", 10) != "${{ env.SUITE_CACHE_PREFIX }}" + additional_prefix):
            failures.append(f"{name}: suite restore must use the exact source digest and scoped prefixes")
    pr_prefix = ci.workflow_field(pr_restore, "SUITE_CACHE_PREFIX", 10)
    tests_prefix = ci.workflow_field(pr_restore, "TESTS_CACHE_PREFIX", 10)
    pr_group = "${{ fromJSON(inputs.row).group }}"
    pr_host = "${{ inputs.compiler-key }}"
    linux_prefix = "ouro-pr-suite-v3-${{ runner.os }}-${{ runner.arch }}-"
    if (pr_prefix != linux_prefix + pr_group + "." + pr_host + "."
            or tests_prefix != ("${{ (fromJSON(inputs.row).group == 'runtime-io' || fromJSON(inputs.row).group == 'frontend-security')"
                                " && format('ouro-pr-suite-v3-{0}-{1}-tests.{2}.', runner.os, runner.arch, inputs.compiler-key) || '' }}")
            or ci.workflow_field(docs_restore, "SUITE_CACHE_PREFIX", 10) != linux_prefix + "checks.${{ needs.host-compiler.outputs.key }}."
            or ci.workflow_field(kernel_restore, "SUITE_CACHE_PREFIX", 10) != linux_prefix + "kernel.${{ needs.host-compiler.outputs.key }}."):
        failures.append("PR cache writers must use their own group and share only the intended fallback")
    full_prefix = ci.workflow_field(full_restore, "SUITE_CACHE_PREFIX", 10)
    group = "${{ matrix.group }}"
    host = "${{ needs.host-compiler.outputs[format('key_{0}', runner.os)] }}"
    if full_prefix != ("ouro-full-v2-${{ runner.os }}-${{ runner.arch }}-${{ needs.groups.outputs.profile }}."
                       + group + "." + host + "."):
        failures.append("Full cache fallback must use the current OS, architecture, profile, group and compiler input key")
    checks = full_prefix.replace(group, "checks").replace(host, "a" * 64)
    for changed in (
        full_prefix.replace(group, "checks-quality").replace(host, "a" * 64),
        full_prefix.replace(group, "checks").replace(host, "b" * 64),
    ):
        if changed.startswith(checks):
            failures.append("Full cache fallback can match a different group or compiler input key")
    return failures


def suite_cache_digest_failures(ci) -> list[str]:
    from ourosmith.host import shell
    from ourosmith.limits import clean_env

    action = (ci.ROOT / ".github/actions/suite-cache-key/action.yml").read_text(encoding="utf-8")
    steps = ci.workflow_field(ci.workflow_field(action, "runs", 0), "steps", 0)
    command = ci.workflow_field(steps, "run", 2)
    files = (".gitattributes", "Ouro.seal", "scripts/input.py", "compiler/input.ouro", "runtime/input.c", "tools/input.ouro",
             "tests/input.ouro", "std/input.ouro", "samples/examples/test_demo.ouro", "quality/smith/input.json",
             "docs/generated_artifact_hashes.sha256")
    failures = []
    env = clean_env()

    def git(directory, *args):
        command = ["git", "-c", "user.name=Suite cache fixture", "-c", "user.email=fixture@example.invalid",
                   "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args]
        return subprocess.run(command, cwd=directory, env=env, capture_output=True, timeout=15, check=True).stdout

    try:
        sh = shell()
        bash = sh.with_name("bash" + sh.suffix)
        env["PATH"] = str(bash.parent) + os.pathsep + env.get("PATH", "")
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            checkout, second = root / "first checkout", root / "second checkout"
            checkout.mkdir()
            git(checkout, "init", "--quiet", "--template=")

            def commit():
                git(checkout, "add", "-A")
                git(checkout, "commit", "--quiet", "-m", "Suite cache fixture")
                return git(checkout, "rev-parse", "HEAD").decode("ascii").strip()

            def digest(directory, head):
                output = root / "digest"
                output.unlink(missing_ok=True)
                result = subprocess.run([bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", command], cwd=directory,
                                        env=dict(env, GITHUB_SHA=head, GITHUB_OUTPUT=output.as_posix()),
                                        capture_output=True, text=True, timeout=15, check=False)
                return result, output.read_text(encoding="utf-8") if output.is_file() else ""

            contents = {".gitignore": b"__pycache__/\n", ".gitattributes": b"*.ouro text eol=lf\n"}
            for name in (*files, "docs/ignored.md", ".gitignore"):
                path = checkout / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(contents.get(name, b"initial\n"))
            head = commit()
            git(checkout, "tag", "-a", "-m", "Suite cache fixture", "release-fixture", head)
            tag_sha = git(checkout, "rev-parse", "refs/tags/release-fixture").decode("ascii").strip()
            git(checkout, "worktree", "add", "--quiet", "--detach", str(second), tag_sha)
            expected = "digest=" + sha256(git(checkout, "ls-tree", "-rz", head, "--", *files)).hexdigest() + "\n"
            for worktree in (checkout, second):
                result, output = digest(worktree, head)
                if result.returncode or output != expected:
                    return [f"Suite cache digest failed for {worktree.name}: {result.stderr.strip() or repr(output)}"]
            result, output = digest(second, tag_sha)
            if result.returncode or output != expected:
                failures.append(f"Annotated release tag did not yield its commit's suite digest: {result.stderr.strip()}")
            bytecode = second / "scripts/__pycache__/input.pyc"
            bytecode.parent.mkdir()
            bytecode.write_bytes(b"runner-specific bytecode")
            result, output = digest(second, head)
            if result.returncode or output != expected:
                failures.append("Ignored bytecode changed the suite input digest")
            (checkout / "docs/ignored.md").write_bytes(b"out of scope\n")
            result, output = digest(checkout, commit())
            if result.returncode or output != expected:
                failures.append("An unrelated tracked change changed the suite input digest")
            tracked = checkout / "scripts/input.py"
            renamed = checkout / "scripts/renamed input.py"
            for name, change in (
                ("sample edit", lambda: (checkout / "samples/examples/test_demo.ouro").write_bytes(b"changed sample\n")),
                ("attributes edit", lambda: (checkout / ".gitattributes").write_bytes(b"*.ouro text eol=crlf\n")),
                ("edit", lambda: tracked.write_bytes(b"changed input\n")),
                ("rename", lambda: tracked.rename(renamed)),
                ("deletion", renamed.unlink),
            ):
                change()
                result, output = digest(checkout, commit())
                if result.returncode or not re.fullmatch(r"digest=[a-f0-9]{64}\n", output) or output == expected:
                    failures.append(f"Tracked {name} did not produce a new suite input digest")
                expected = output
            result, output = digest(checkout, head)
            if result.returncode == 0 or output or "checkout does not match" not in result.stderr:
                failures.append("The suite digest accepted a checkout for a different commit")
            for event_sha in ("", "HEAD", "--help", "f" * 40):
                result, output = digest(checkout, event_sha)
                if result.returncode == 0 or output:
                    failures.append(f"The suite digest accepted an invalid event SHA: {event_sha!r}")
    except (OSError, subprocess.SubprocessError) as exc:
        failures.append(f"Suite cache digest test failed: {exc}")
    return failures


def suite_cache_files_failures(ci) -> list[str]:
    from ourosmith.host import shell
    from ourosmith.limits import clean_env

    action = (ci.ROOT / ".github/actions/suite-cache-files/action.yml").read_text(encoding="utf-8")
    steps = ci.workflow_field(ci.workflow_field(action, "runs", 0), "steps", 0)
    command = ci.workflow_field(steps, "run", 2)
    failures = []
    try:
        sh = shell()
        bash = sh.with_name("bash" + sh.suffix)
        env = clean_env()
        if os.name == "nt":
            git_bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
            if git_bash.is_file():
                bash = git_bash
            env["MSYS"] = "winsymlinks:sys"
        env["PATH"] = str(bash.parent) + os.pathsep + env.get("PATH", "")
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            cache = root / "_cache/ouro"
            output = root / "present"
            env["GITHUB_OUTPUT"] = output.as_posix()

            def run(script):
                return subprocess.run([bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                                      cwd=root, env=env, capture_output=True, text=True, timeout=15, check=False)

            def check(name, present, preamble=""):
                output.unlink(missing_ok=True)
                result = run(preamble + command)
                actual = output.read_text(encoding="utf-8") if output.is_file() else ""
                if result.returncode or actual != "present=" + present + "\n":
                    failures.append(f"Suite cache file check {name}: {result.stderr.strip() or repr(actual)}")

            check("without a directory", "false")
            nested = cache / "nested"
            nested.mkdir(parents=True)
            check("without files", "false")
            link = run("ln -s missing _cache/ouro/dangling && test -L _cache/ouro/dangling")
            if link.returncode:
                failures.append(f"Cannot create dangling suite cache fixture link: {link.stderr.strip()}")
            else:
                check("with only a dangling link", "false")
            (nested / "binary").write_bytes(b"regular cache file")
            check("with a regular file", "true")
            check("after a search error", "false", "find() { return 73; }\n")
    except (OSError, subprocess.SubprocessError) as exc:
        failures.append(f"Suite cache file check failed: {exc}")
    return failures


def hosted_plan_contract_failures(ci) -> list[str]:
    failures = hosted_policy_scheduler_failures(ci) + prepared_group_contract_failures(ci)
    failures.extend(hosted_pr_cache_contract_failures(ci))
    failures.extend(suite_cache_workflow_failures(ci))
    failures.extend(suite_cache_digest_failures(ci))
    failures.extend(suite_cache_files_failures(ci))
    base, tested, source = (digit * 40 for digit in "123")
    fast_inventory = [gate for names in ci.FAST_HOST_GROUPS.values() for gate in names]
    if len(fast_inventory) != len(set(fast_inventory)) or set(fast_inventory) != ci.PR_COMPILER_FREE_GATES:
        failures.append("Fast groups must partition all gates independent of the shared host compiler")
    cases = (
        ("AGENTS.md", {"fast-host"}, False, True),
        ("docs/tcb.md", {"fast-host"}, False, True),
        ("docs/getting_started.md", {"fast-host", "docs"}, False, False),
        ("docs/api/README.md", {"fast-host", "docs"}, False, False),
        ("site/package-lock.json", {"fast-host"}, True, False),
        ("quality/ruff.toml", {"fast-host"}, False, False),
        ("scripts/ourosmith/producer_selftest.py", {"fast-host", "host-smith"}, False, False),
    )
    with (patch.object(ci, "compiler_input_key", return_value="b" * 64),
          patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": "with-smith"})):
        for path, required, review, docs_text in cases:
            selected = ci.hosted_pr_selection([path], docs_text=docs_text)
            plan, outputs = ci.hosted_plan(selected, base, tested, pr_head=source, dependency_review=review)
            if (plan["tested_sha"] != tested or plan["base_sha"] != base or plan["pr_head_sha"] != source
                    or plan["selection_key"] != outputs["selection_key"] or hash_json(plan) != outputs["plan_digest"]):
                failures.append("plan digest or revisions differ for " + path)
            gate_jobs = {job for job, evidence in plan["jobs"].items() if evidence["gate_ids"]}
            if gate_jobs != required or plan["selected_gate_ids"].count("ci-runner-selftest") != 1:
                failures.append("incorrect gate owners for " + path)
            if ("dependency-review" in plan["jobs"]) != review or outputs["dependency_manifests"] != review:
                failures.append("incorrect dependency review status for " + path)
            if (outputs["compiler_matrix"]["include"] or any(plan["prepared_consumers"].values())
                    or "prepare-production-lint" in plan["jobs"] or outputs["prepare_production_lint"]):
                failures.append("small host or documentation plan requested a compiler matrix or unused tools")
            if outputs["docs_text"] is not docs_text or outputs["full"] or outputs["prepared_nightly_required"]:
                failures.append("incorrect hosted route output for " + path)
            if docs_text and (set(plan["selected_gate_ids"]) != {"docs-text", "ci-runner-selftest"}
                              or any(outputs[name] for name in ("core", "docs", "host_compiler", "portable", "windows"))
                              or plan["compiler_input_key"] is not None):
                failures.append("verified prose must use only the compiler-free documentation route: " + path)
            if "docs" in required and (not outputs["docs"] or not outputs["host_compiler"]
                                       or "api-baseline-drift" not in plan["jobs"]["fast-host"]["gate_ids"]
                                       or "api-baseline-drift" in plan["jobs"]["docs"]["gate_ids"]):
                failures.append("documentation examples and API checks require the Docs worker: " + path)
        for path in ("scripts/lint_shard_timing.py", "scripts/lint_shard_timing_test.py"):
            selection = ci.hosted_pr_selection([path])
            if selection.expanded or set(selection.gates) != {
                    "ci-runner-selftest", "host-bound-inventory", "structural-quality", "python-syntax", "python-lint"}:
                failures.append(f"lint timing changes must select their host inventory and self-test: {path}")
        for launcher, wrapper in (("scripts/shed.py", "scripts/clippy_grade_firewall.py"),
                                  ("scripts/anvil.py", "scripts/ouro_smith.py")):
            current = ci.hosted_pr_selection([launcher])
            previous = ci.hosted_pr_selection([wrapper])
            if current != replace(previous, paths=(launcher,)):
                failures.append(f"canonical and compatibility launcher routing differs: {launcher}, {wrapper}")
        production_gates = {gate for gate in ci.PR_FALLBACK_LINT_GROUPS if gate.startswith("lint-production-")}
        required_platforms = {"portable-kernel-smoke", "windows-validation"}
        guard = {"syntax-quality-firewall", "lint-semantic-contracts", "compiler-depth-contracts"}
        compiler = {"compiler-boundary", "frontend-security", "kernel-hardening", "runtime-io", "test",
                    "syntax-quality-firewall", "ouro-smith"}
        policy = {"python-lint", "ci-runner-selftest", "github-workflow-gate", "github-project-gate", "structural-quality"}
        bootstrap = {"stage-loop-fixpoint-and-generated-drift", "cache-parity-full", "selfhost-bootstrap-evidence"}
        scenarios = (
            ([], False, (guard - {"compiler-depth-contracts"}) | {"compiler-depth"} | policy | bootstrap, required_platforms, True),
            (["unclassified/input"], False, guard, set(), True),
            ([".github/workflows/ouro-pr.yml"], False, policy, set(), False),
            (["scripts/ci_gate.py"], False, policy, set(), False),
            (["scripts/ci_pr_resources.py"], False, policy, set(), False),
            (["compiler/ast.ouro"], False, compiler | {"parity-smoke"}, {"portable-kernel-smoke"}, True),
            (["compiler/stage0/backend_u.c"], False, compiler | bootstrap | {"parity"}, required_platforms, True),
            ([], True, {"ouro-smith-nightly", *production_gates}, required_platforms, True),
        )
        fixture_ids = ci.compiler_fixture_roots(ci.ROOT)
        for paths, full, minimum, platforms, shards_required in scenarios:
            with patch.object(ci, "affected_compiler_gates", return_value=set()):
                selected = ci.hosted_pr_selection(paths, full=full)
                plan, outputs = ci.hosted_plan(selected, base, tested, pr_head=source, dependency_review=True)
                worker = ci.hosted_pr_selection(outputs["changed_paths"], full=outputs["full"], docs_text=outputs["docs_text"])
            if (outputs["full"] is not full or outputs["docs_text"] or not outputs["host_compiler"]
                    or ci.hosted_selection_key(worker) != plan["selection_key"]):
                failures.append(f"hosted plan or worker replay differs for {paths}, full={full}")
            gates = set(plan["selected_gate_ids"])
            jobs = plan["jobs"]
            if not minimum <= gates or required_platforms.intersection(jobs) != platforms:
                failures.append(f"hosted plan changed gates {sorted(minimum - gates)} or platform scope for {paths}, full={full}")
            assigned = [name for job in jobs.values() for name in job["gate_ids"]]
            if sorted(assigned) != plan["selected_gate_ids"] or not set(selected.gates) <= gates:
                failures.append(f"hosted plan lost or duplicated selected gates for {paths}, full={full}")
            if plan["selected_fixture_ids"] != (sorted(fixture_ids) if shards_required else []):
                failures.append(f"incorrect selected fixture inventory for {paths}, full={full}")
            for index in range(1, ci.COMPILER_SHARDS + 1):
                shard = jobs.get(f"compiler-{index}", {}).get("fixture_ids")
                if shard != (ci.compiler_shard_entries(fixture_ids, index) if shards_required else None):
                    failures.append(f"compiler shard {index} differs from its ordered inventory for {paths}, full={full}")
            consumers = plan["prepared_consumers"]
            if full:
                full_selection, full_plan = selected, plan
                expected = {
                    *(name for names in ci.PR_GROUPS.values() for name in names if name not in ci.PATH_INPUT_GATES),
                    *(name for names in ci.PR_TRUST_GROUPS.values() for name in names),
                    *ci.PR_FALLBACK_LINT_GROUPS, "ouro-smith-kernel",
                } - {"lint", "strict-quality-firewall", "cache-parity-module"}
                if (gates != expected or not {"stage-fixpoint", "smith-nightly"} <= jobs.keys()
                        or not outputs["prepared_nightly_required"] or not outputs["prepared_nightly_matrix"]["include"]
                        or any(not family for family in consumers.values())
                        or consumers["production-lint"] != sorted(production_gates)):
                    failures.append("explicit Full must retain the full gate inventory and its verified Anvil evidence")
            elif (gates.intersection({"ouro-smith-nightly", *production_gates})
                  or {"stage-fixpoint", "smith-nightly", "prepare-production-lint"}.intersection(jobs)
                  or outputs["prepared_nightly_required"] or outputs["prepared_nightly_matrix"]["include"]):
                failures.append(f"ordinary CI selected Full-only gates or producers for {paths}")
            if paths and paths != ["compiler/stage0/backend_u.c"] and not full and gates.intersection(bootstrap):
                failures.append(f"ordinary CI ran bootstrap parity for unrelated paths {paths}")
            if paths == ["compiler/ast.ouro"] and "parity" in gates:
                failures.append("ordinary compiler changes must use parity smoke")
            prepared = [row for owner in PREPARED_JOB_FAMILIES for row in outputs[PR_MATRIX_OUTPUTS[owner]]["include"]]
            if outputs["prepared_matrix"]["include"] != prepared:
                failures.append("hosted plan changed the complete prepared matrix")
            for owner, matrix in PR_MATRIX_OUTPUTS.items():
                for row in outputs[matrix]["include"]:
                    group = row["group"]
                    consumers = {f for f in FAMILIES if group in plan["prepared_consumers"][f]}
                    if consumers != set(PREPARED_JOB_FAMILIES.get(owner, ())):
                        failures.append(f"{matrix}: wrong producer dependencies for {group}")
        for path, parity in (
            ("scripts/parity_suite.sh", {"parity", "parity-smoke"}),
            ("tests/native_build_collection/positive path/main.ouro", {"parity-smoke"}),
        ):
            gates = set(ci.hosted_pr_selection([path]).gates)
            if gates.intersection({"parity", "parity-smoke"}) != parity or gates.intersection(bootstrap):
                failures.append(f"incorrect parity scope for {path}")
        for path, required, unrelated in (
            ("tools/lsp.ouro", {"lsp", "lint-semantic-contracts"}, {"fmt", "fix", "pkg"}),
            ("tools/fmt.ouro", {"fmt", "lsp", "analyze-precision"}, {"fix"}),
            ("tools/fmt_paths.ouro", {"fmt", "fix", "lsp", "memory-budget", "language-speed-simplicity"}, {"analyze-precision"}),
            ("tools/fix/main.ouro", {"fix", "analyze-precision"}, {"fmt", "memory-budget", "lsp"}),
            ("tools/fix/basic_rules.ouro", {"fix", "analyze-precision-affected"},
             {"fmt", "lsp", "analyze-precision", "memory-budget", "language-speed-simplicity"}),
            ("tools/fix/lex.ouro", {"fmt", "fix", "lsp", "lint-fixtures", "compiler-boundary", "github-workflow-gate"},
             {"analyze-precision"}),
            ("tools/analyze/main.ouro", {"analyze-precision-affected", "fix", "memory-budget"}, {"fmt", "lsp"}),
            ("tools/analyze/errors.ouro", {"analyze-precision-affected"},
             {"fmt", "fix", "lsp", "analyze-precision", "memory-budget", "language-speed-simplicity"}),
        ):
            with patch.object(ci, "affected_compiler_gates", return_value={"compiler-checking-1"}):
                tool = ci.hosted_pr_selection([path])
                tool_plan, _ = ci.hosted_plan(tool, base, tested, pr_head=source, dependency_review=False)
                mixed = ci.hosted_pr_selection([path, "runtime/ouro_io.c"])
            expected_gates = required | {"compiler-checking-1", "lint-changed-fast", "ouro-smith", "syntax-quality-firewall"}
            if (not expected_gates <= set(tool_plan["selected_gate_ids"]) or unrelated & set(tool.gates)
                    or tool.expanded or tool.windows or tool.portable or "ouro-smith-nightly" in tool.gates):
                failures.append(f"incorrect affected tool route: {path}")
            if not mixed.windows or not mixed.portable or "runtime-io" not in mixed.gates:
                failures.append(f"tool routing masked mixed runtime changes: {path}")
        for path in ("tools/lint_host.ouro", "tools/lint_style.ouro"):
            with patch.object(ci, "affected_compiler_gates", return_value={"compiler-checking-1"}):
                lint = ci.hosted_pr_selection([path])
            if (not {"lint-fixtures", "lint-changed-fast", "compiler-checking-1"} <= set(lint.gates)
                    or {"lint-clippy", "fmt", "fix", "lsp", "ouro-smith-nightly"}.intersection(lint.gates)
                    or lint.expanded or lint.windows or lint.portable):
                failures.append(f"lint engine support module must retain its selected fixture coverage: {path}")
        clippy = ci.hosted_pr_selection(["tools/clippy/semantic_unit.ouro"])
        if "lint-clippy" not in clippy.gates or clippy.expanded or clippy.windows or clippy.portable:
            failures.append("semantic lint must retain its targeted phase when a native consumer changes")
        removed = ci.hosted_pr_selection(["tools/fix/routing_removed.ouro"])
        if (not {"fix", "compiler-depth-contracts", "syntax-quality-firewall"} <= set(removed.gates)
                or {"fmt", "lsp", "lint-changed-fast", "analyze-precision", "ouro-smith-nightly"}.intersection(removed.gates)
                or removed.expanded or removed.lint_sources):
            failures.append("a removed fixer module must keep its own tool check and exclude the missing lint source")
        support = ci.hosted_pr_selection(["tests/quality_fmt_test_support.ouro"])
        owning_shard = ci.compiler_fixture_input_gates()["tests/quality_fmt_regressions.ouro"]
        if (owning_shard not in support.gates or support.analyzer_cores != ("format_fix",)
                or {"fmt", "fix", "lsp", "analyze-precision"}.intersection(support.gates) or support.expanded):
            failures.append("shared formatting fixture support must select its compiler shard and analyzer core")
        for mode in ("disabled", "invalid"):
            with patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": mode}):
                try:
                    rollback, routed = ci.hosted_plan(full_selection, base, tested, pr_head=source, dependency_review=True)
                except ValueError:
                    if mode == "disabled":
                        failures.append("explicit prepared-tools rollback failed")
                    continue
            if (mode != "disabled" or rollback["prepared_tools_mode"] != mode
                    or any(rollback["prepared_consumers"].values()) or routed["prepared_required"]
                    or any(job.startswith("prepare-") for job in rollback["jobs"]) or hash_json(rollback) == hash_json(full_plan)
                    or any(rollback[field] != full_plan[field] for field in ("selected_gate_ids", "selected_fixture_ids", "smith_surface_seed_cases"))):
                failures.append("prepared-tools mode accepted an invalid setting or changed required coverage")
        with (patch.object(ci, "plan_pull_request", return_value=ci.PathSelection(
                "changed", True, False, False, False, ("tools/lines.ouro",), gates=("structural-quality",))),
              patch.object(ci, "workflow_scan_required", return_value=True)):
            selected = ci.hosted_pr_selection(["tools/lines.ouro"])
            owners = ci.hosted_gate_owners(selected)
            if "github-workflow-gate" not in owners.get("checks", ()) or not selected.host_compiler:
                failures.append("changed native workflow tool closure did not schedule its verified gate")
    for path in ("compiler/ast.ouro", "samples/bench/core_suite.ouro"):
        changed = ci.hosted_pr_selection(["scripts/ci_gate.py", path])
        complete = ci.hosted_pr_selection(["scripts/ci_gate.py", path], full=True)
        shards = {name for name in ci.PR_FALLBACK_LINT_GROUPS if name.startswith("lint-production-")}
        if (changed.lint_sources != (path,) or "lint-changed-fast" not in changed.gates or not shards.isdisjoint(changed.gates)
                or not shards.issubset(complete.gates) or "lint-changed-fast" in complete.gates or complete.lint_sources):
            failures.append("explicit full and known production inputs must each run a single production lint selection")
    failures.extend(hosted_quality_contract_failures(ci))
    failures.extend(hosted_docs_provenance_failures(ci, base, tested, source))
    failures.extend(hosted_docs_result_failures(ci, base, tested, source))
    for revisions, expected_paths, unavailable, review in (
        (([".github/workflows/ouro-pr.yml"], [".github/workflows/ouro-pr.yml"]), [".github/workflows/ouro-pr.yml"], False, False),
        ((["site/src/a.ts"], ["site/package.json"]), ["site/src/a.ts"], False, True),
        ((["site/src/a.ts"], []), ["site/src/a.ts"], True, True),
        ((["site/src/a.ts"], None), ["site/src/a.ts"], True, True),
        ((None,), [], True, True),
        ((["x" * 32769],), [], True, True),
    ):
        with patch.object(ci, "changed_paths", side_effect=[(paths, "") for paths in revisions]) as diff:
            paths, reason, manifests = ci.hosted_diff(base, tested, source)
        if (paths != expected_paths or bool(reason) != unavailable or manifests != review
                or [call.args for call in diff.call_args_list] != [(base, tested), (base, source)][:len(revisions)]):
            failures.append("CI lost the tested merge or original source dependency diff")
    for pr_head, expected_review in ((tested, True), (None, False)):
        with patch.object(ci, "changed_paths", return_value=(["site/package.json"], "")) as diff:
            paths, reason, review = ci.hosted_diff(base, tested, pr_head)
            if paths != ["site/package.json"] or reason or review != expected_review or diff.call_count != 1:
                failures.append("push or synthetic group did not use its exact base-to-head diff")
    with (TemporaryDirectory() as temp, patch.object(ci, "compiler_input_key", return_value="b" * 64),
          patch("ci_plan.checked_commit", return_value=tested), patch.object(ci, "contains_integration_base", return_value=True),
          patch.dict(os.environ, {"GITHUB_ACTIONS": "false", "GITHUB_EVENT_NAME": "pull_request", "GITHUB_STEP_SUMMARY": ""}),
          redirect_stdout(StringIO())):
        manifest = Path(temp) / "plan.json"
        workflow_path = ".github/workflows/ouro-pr.yml"
        cases = (
            ([[workflow_path], [workflow_path]], False, ()),
            ([[workflow_path], ["site/package.json"]], True, ()),
            ([[workflow_path, "tools/pkg/model.ouro"], None], True, ("tools/pkg/model.ouro",)),
            ([None], True, ()),
        )
        for revisions, review, lint_sources in cases:
            with patch.object(ci, "changed_paths", side_effect=[(paths, "") for paths in revisions]):
                status = ci.run_hosted_plan(base, tested, "", manifest, pr_head=source)
            plan = json.loads(manifest.read_text(encoding="utf-8"))
            if (status or plan["selection_flags"]["dependency_manifests"] != review
                    or ("dependency-review" in plan["jobs"]) != review or "github-workflow-gate" not in plan["selected_gate_ids"]
                    or plan["changed_paths"] != sorted(revisions[0] or []) or plan["lint_sources"] != list(lint_sources)
                    or plan["selection_flags"]["full"] or plan["selection_flags"]["prepared_nightly_required"]):
                failures.append("native workflow checks and dependency review must keep their ordinary routes")
        with (patch.object(ci, "changed_paths", return_value=(["site/src/a.ts"], "")),
              patch.object(ci, "contains_integration_base", return_value=False)):
            status = ci.run_hosted_plan(base, tested, "", manifest, pr_head=source)
            plan = json.loads(manifest.read_text(encoding="utf-8"))
            flags = plan["selection_flags"]
            if (status or plan["profile"] != "expanded-pr" or flags["full"] or flags["prepared_nightly_required"]
                    or not all(flags[name] for name in ("dependency_manifests", "host_compiler", "portable", "windows"))
                    or plan["changed_paths"] or "syntax-quality-firewall" not in plan["selected_gate_ids"]):
                failures.append("unverified merge base narrowed the integration fallback")
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "merge_group"}), redirect_stderr(StringIO()):
            if ci.run_hosted_plan(base, tested, "", Path(temp) / "wrong-sha", pr_head=source) == 0:
                failures.append("a different synthetic merge group head was accepted")
    selected = ci.hosted_pr_selection(["quality/ruff.toml"])
    args = ["--profile", "pr", "--group", "fast-host", "--hosted-plan", "--changed-paths-json",
            json.dumps(list(selected.paths)), "--selection-key", ci.hosted_selection_key(selected), "--list"]
    printed = StringIO()
    with redirect_stdout(printed):
        if ci.main(args):
            failures.append("hosted Fast worker rejected its own plan")
    if [line.split()[1] for line in printed.getvalue().splitlines()] != ["python-lint", "ci-runner-selftest"]:
        failures.append("Fast worker did not run exactly the selected gates")
    for owners, fixtures in (({"job": ["one", "one"]}, {}), ({"job": ["compiler-checking-1"]}, {}),
                             ({"job": ["compiler-checking-1"]}, {"compiler-checking-1": ["same", "same"]})):
        try:
            coverage_jobs(owners, fixtures)
        except ValueError:
            continue
        failures.append("invalid gate or fixture ownership passed plan validation")
    return failures


def hosted_docs_provenance_failures(ci, base: str, tested: str, source: str) -> list[str]:
    failures = []
    old_blob, new_blob = "a" * 40, "b" * 40
    entry = f":100644 100644 {old_blob} {new_blob} M\x00AGENTS.md\x00".encode("ascii")
    before = b"Old prose.\n\n```sh\ncommand example\n```\n"
    after = before.replace(b"Old prose.", b"New prose.")
    with (TemporaryDirectory() as temp, patch.object(ci, "compiler_input_key", return_value="b" * 64),
          patch("ci_plan.checked_commit", return_value=tested), patch.object(ci, "contains_integration_base", return_value=True),
          patch.dict(os.environ, {"GITHUB_ACTIONS": "false", "GITHUB_EVENT_NAME": "pull_request", "GITHUB_STEP_SUMMARY": ""}),
          redirect_stdout(StringIO())):
        manifest = Path(temp) / "plan.json"
        for paths, source_available, diff, updated, full, proof in (
            (["AGENTS.md"], True, entry, after, False, True),
            (["AGENTS.md"], True, entry, after.replace(b"command example", b"command other"), False, False),
            (["AGENTS.md"], True, entry.replace(b"AGENTS.md", b"README.md"), after, False, False),
            (["AGENTS.md", "compiler/ast.ouro"], True, entry, after, False, False),
            (["AGENTS.md"], False, entry, after, False, False),
            (["AGENTS.md"], True, entry, after, True, False),
        ):
            with (patch.object(ci, "changed_paths", side_effect=[(paths, ""), (paths if source_available else None, "")]),
                  patch("docs_text_gate._git", side_effect=[diff, before, updated]) as git):
                status = ci.run_hosted_plan(base, tested, "", manifest, pr_head=source, full=full)
            if status:
                failures.append(f"Paths could not produce a documentation decision for {paths}, full={full}")
                continue
            plan = json.loads(manifest.read_text(encoding="utf-8"))
            flags = plan["selection_flags"]
            if (flags["docs_text"] is not proof or flags["full"] is not full
                    or ("docs-text" in plan["selected_gate_ids"]) is not proof or flags["host_compiler"] is proof
                    or flags["dependency_manifests"] is source_available or plan["changed_paths"] != sorted(paths)):
                failures.append(f"invalid documentation provenance route for {paths}, full={full}")
            if proof and [call.args for call in git.call_args_list] != [
                (ci.ROOT, "diff-tree", "-r", "--raw", "--no-abbrev", "--no-renames", "-z", base, tested, "--"),
                (ci.ROOT, "cat-file", "blob", old_blob), (ci.ROOT, "cat-file", "blob", new_blob),
            ]:
                failures.append("documentation proof used the source branch instead of the tested integration commit")
    return failures


def hosted_docs_result_failures(ci, base: str, tested: str, source: str) -> list[str]:
    failures = []
    paths = ["AGENTS.md", "docs/tcb.md"]
    selected = ci.hosted_pr_selection(paths, docs_text=True)
    plan, outputs = ci.hosted_plan(selected, base, tested, pr_head=source, dependency_review=False)
    with TemporaryDirectory() as temp:
        needs = {job: {"result": "success" if job in {"paths", "fast-host"} else "skipped"} for job in plan["workflow_jobs"]}
        paths_outputs = {name: value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
                         for name, value in outputs.items()}
        needs["paths"]["outputs"] = paths_outputs
        for overrides, digest, error in (
            ({}, "e" * 64, "plan version, digest or tested commit differs"),
            ({"fast-host": {"result": "skipped"}}, outputs["plan_digest"], "fast-host: required GitHub result success"),
            ({"paths": {"result": "success", "outputs": {**paths_outputs, "docs_text": "false"}}},
             outputs["plan_digest"], "Paths output docs_text differs"),
            ({}, outputs["plan_digest"], "gate report artifacts: missing ['fast-host']"),
        ):
            try:
                ci.ci_results.verify_plan(plan, {**needs, **overrides}, Path(temp), digest=digest, tested_sha=tested,
                                          run_id=1, run_attempt=1)
            except ValueError as exc:
                if error in str(exc):
                    continue
                failures.append(f"wrong Kernel rejection for {error}: {exc}")
            else:
                failures.append(f"Kernel accepted invalid documentation evidence: {error}")
    args = ["--profile", "pr", "--group", "fast-host", "--hosted-plan", "--changed-paths-json", json.dumps(paths),
            "--selection-key", outputs["selection_key"], "--list"]
    printed = StringIO()
    with redirect_stdout(printed):
        status = ci.main([*args, "--docs-text"])
    if status or {line.split()[1] for line in printed.getvalue().splitlines()} != {"docs-text", "ci-runner-selftest"}:
        failures.append("documentation worker did not replay the exact compiler-free plan")
    for extra, error in (([], "routing decision differs"), (["--docs-text", "--full"], "--docs-text")):
        stderr = StringIO()
        with redirect_stderr(stderr), redirect_stdout(StringIO()):
            try:
                status = ci.main([*args, *extra])
            except SystemExit as exc:
                status = exc.code
        if status != 2 or error not in stderr.getvalue():
            failures.append(f"documentation worker accepted missing or contradictory route evidence: {extra}")
    return failures


def hosted_quality_contract_failures(ci) -> list[str]:
    from ci_plan import SCOPED_PR_GATES

    failures = []
    production = {name for name in ci.PR_FALLBACK_LINT_GROUPS if name.startswith("lint-production-")}
    extended = {"analyze-precision", "compiler-scale", "compiler-depth", *ci.PR_FALLBACK_LINT_GROUPS}
    fast = {"lint-changed-fast", "compiler-depth-contracts"}
    strict = {"lint-semantic-contracts", "analyze-precision-affected"}
    for paths, expected, families, cores in (
        (["tools/pkg/model.ouro"], fast, (), ()),
        (["tools/fix/basic_rules.ouro"], fast | {"analyze-precision-affected"}, (), ("format_fix",)),
        (["tools/analyze/errors.ouro"], fast | strict, ("errors",), ("host",)),
        (["tests/analyze/precision/imports.ouro"], {"compiler-depth-contracts", *strict}, ("all",), ("imports",)),
        (["tools/doc/model.ouro"], fast | {"lint-semantic-contracts"}, (), ()),
        (["quality/clippy_grade_rules.json"], {"compiler-depth-contracts", "lint-clippy"}, (), ()),
    ):
        selected = ci.hosted_pr_selection(paths)
        with patch.object(ci, "compiler_input_key", return_value="a" * 64):
            plan, outputs = ci.hosted_plan(selected, "1" * 40, "2" * 40, pr_head="3" * 40,
                                           dependency_review=False, pull_request=True)
        if (set(selected.gates).intersection(SCOPED_PR_GATES | extended) != expected or selected.analyzer_families != families
                or selected.analyzer_cores != cores or plan["analyzer_families"] != list(families) or plan["analyzer_cores"] != list(cores)):
            failures.append(f"incorrect production lint, analyzer or compiler scope for {paths}")
        planned = {name: argv for job in plan["jobs"].values() for name, argv in job.get("planned_commands", {}).items()}
        if planned.keys() != expected.intersection(SCOPED_PR_GATES):
            failures.append(f"missing active PR commands for {paths}")
        if "lint-changed-fast" in expected and planned.get("lint-changed-fast") != [
            "sh", "scripts/ouro1.sh", "lint", "--deny", "--family", "language", "--", *paths,
        ]:
            failures.append(f"fast production lint changed its families or sources for {paths}")
        if "analyze-precision-affected" in expected:
            if planned.get("analyze-precision-affected") != ["sh", "scripts/analyze_precision_suite.sh", "--profile=contracts",
                                                            *(f"--family={family}" for family in families), *(f"--core={core}" for core in cores)]:
                failures.append(f"affected precision changed its CLI for {paths}")
            printed = StringIO()
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request"}), redirect_stdout(printed):
                status = ci.main(["--profile", "pr", "--group", "analyzer", "--hosted-plan", "--changed-paths-json",
                                  json.dumps(paths), "--selection-key", outputs["selection_key"], "--list"])
            if status or printed.getvalue().split()[2:] != planned["analyze-precision-affected"]:
                failures.append(f"hosted analyzer worker differs from the plan for {paths}")
    guard = {"syntax-quality-firewall", "lint-semantic-contracts", "compiler-depth-contracts",
             *(f"compiler-checking-{index}" for index in range(1, ci.COMPILER_SHARDS + 1))}
    full_only = {"ouro-smith-nightly", "lint-fixtures", "lint-clippy", "analyze-precision", "compiler-depth", "compiler-scale", *production}
    for paths, sources in ((["new-feature/unknown"], ()),
                           (["tools/removed-module.ouro", "tools/pkg/model.ouro"], ("tools/pkg/model.ouro",))):
        selected = ci.hosted_pr_selection(paths)
        if (selected.complete or not guard <= set(selected.gates) or not full_only.isdisjoint(selected.gates)
                or ("lint-changed-fast" in selected.gates) is not bool(sources) or selected.lint_sources != sources):
            failures.append(f"unclassified or removed source lost bounded fallback coverage for {paths}")
    with patch("frontend_regen.collect_units_many", side_effect=ValueError("broken import")):
        try:
            ci.hosted_pr_selection(["compiler/ast.ouro"])
        except ValueError as exc:
            if "cannot determine the changed compiler and quality contracts: broken import" not in str(exc):
                failures.append(f"wrong failure for an unreadable dependency graph: {exc}")
        else:
            failures.append("hosted CI accepted an unreadable compiler dependency graph")
    return failures
