"""Exercise hosted plan selection without running the selected gates."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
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
from ci_prepared_tools import FAMILIES
from repo_support import hash_json


def hosted_policy_scheduler_failures(ci) -> list[str]:
    failures = []
    gates = {gate.name: gate for gate in ci.gates()}
    parent = "host-bound-inventory"
    selected = [gates[name] for name in ("github-workflow-gate", "config-show", "github-project-gate", parent, "docs-examples")]
    with TemporaryDirectory() as temporary, patch.dict(os.environ, {"GITHUB_ACTIONS": "true", ci.ci_results.PLAN_ENV: "b" * 64}):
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


def prepared_group_contract_failures(ci) -> list[str]:
    failures = []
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
            "runtime-io": "prepared-test-collector", "analysis": "quick-firewall",
        }),
        (("ouro-smith", "stage-loop-fixpoint-and-generated-drift", "ouro-smith-nightly"), {
            "smith": "quick-firewall", "trust": "quick-firewall",
        }),
        (("stage-loop-fixpoint-and-generated-drift", "ouro-smith-nightly"), {"trust": "quick-firewall"}),
        (("ouro-smith",), {"smith": "quick-firewall"}),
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
                            or any(row[f.replace('-', '_')] is not (f in families) for f in FAMILIES)):
                        failures.append(f"{group}: duplicate, misplaced or incomplete matrix row")
                    assigned[group] = owner
            routed = dict.fromkeys(expected, "quick-firewall") if mode == "disabled" else dict(expected)
            if mode == "with-smith" and "trust" in expected and "smith" in expected:
                del routed["trust"]
                routed.update({"smith": "prepared-smith", "stage-fixpoint": "stage-fixpoint", "smith-nightly": "prepared-nightly"})
            elif "trust" in expected and plan["jobs"]["trust"]["gate_ids"] != sorted(ci.NIGHTLY_GROUPS["trust"]):
                failures.append("a plan without a shared Smith producer split the local stage and nightly checks")
            if assigned != {**routed, "fast-host": "fast-host"}:
                failures.append(f"wrong prepared-tool route for {gates} with sharing {mode}: {assigned}")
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
    failures.extend(suite_cache_workflow_failures(ci))
    failures.extend(suite_cache_digest_failures(ci))
    failures.extend(suite_cache_files_failures(ci))
    base, tested, source = (digit * 40 for digit in "123")
    fast_inventory = [gate for names in ci.FAST_HOST_GROUPS.values() for gate in names]
    if len(fast_inventory) != len(set(fast_inventory)) or set(fast_inventory) != ci.PR_COMPILER_FREE_GATES:
        failures.append("Fast groups must partition all gates independent of the shared host compiler")
    cases = (
        (["docs/getting_started.md"], {"fast-host", "docs"}, False),
        (["AGENTS.md"], {"fast-host", "docs"}, False),
        (["docs/tcb.md"], {"fast-host", "docs"}, False),
        (["docs/api/README.md"], {"fast-host", "docs"}, False),
        (["site/package-lock.json"], {"fast-host"}, True),
        (["quality/ruff.toml"], {"fast-host"}, False),
    )
    with (patch.object(ci, "compiler_input_key", return_value="b" * 64),
          patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": "with-smith"})):
        for paths, required, review in cases:
            selected = ci.hosted_pr_selection(paths)
            plan, outputs = ci.hosted_plan(selected, base, tested, pr_head=source, dependency_review=review)
            if (plan["tested_sha"] != tested or plan["base_sha"] != base or plan["pr_head_sha"] != source
                    or plan["selection_key"] != outputs["selection_key"] or hash_json(plan) != outputs["plan_digest"]):
                failures.append("plan digest or revisions differ for " + paths[0])
            gate_jobs = {job for job, evidence in plan["jobs"].items() if evidence["gate_ids"]}
            if gate_jobs != required or plan["selected_gate_ids"].count("ci-runner-selftest") != 1:
                failures.append("incorrect gate owners for " + paths[0])
            if ("dependency-review" in plan["jobs"]) != review or outputs["dependency_manifests"] != review:
                failures.append("incorrect dependency review status for " + paths[0])
            if outputs["compiler_matrix"]["include"] or any(plan["prepared_consumers"].values()):
                failures.append("small host or documentation plan requested a compiler matrix or unused tools")
            if selected.docs and ("api-baseline-drift" not in plan["jobs"]["fast-host"]["gate_ids"]
                                  or "api-baseline-drift" in plan["jobs"]["docs"]["gate_ids"]):
                failures.append("docs-only API drift must run once before the compiler")
            if selected.docs and ("docs-examples" not in selected.gates
                                  or ("doc" in selected.gates) != paths[0].startswith("docs/api/")):
                failures.append("prose and generated API routes selected incorrect documentation checks")
        for paths, full, bootstrap in (([], False, True), (["unclassified/input"], False, False),
                                        (["compiler/stage0/ouro.c"], False, True), ([], True, True)):
            with (patch.object(ci, "affected_compiler_gates", return_value=set()),
                  patch.object(ci, "lint_changed_sources", return_value=[])):
                selected = ci.hosted_pr_selection(paths, full=full)
                plan, outputs = ci.hosted_plan(selected, base, tested, pr_head=source, dependency_review=True)
                worker = ci.hosted_pr_selection(paths, full=outputs["full"])
            if outputs["full"] != full or not outputs["windows"] or ci.hosted_selection_key(worker) != plan["selection_key"]:
                failures.append(f"expanded plan or consumer disagreement for {paths}, full={full}")
            required = {
                *(name for names in ci.PR_GROUPS.values() for name in names if name not in ci.PATH_INPUT_GATES),
                "ouro-smith-kernel",
            } - {"lint", "strict-quality-firewall"}
            if not paths:
                required.update(ci.PR_FALLBACK_LINT_GROUPS)
            if bootstrap:
                required.discard("cache-parity-module")
                required.update({"selfhost-bootstrap-evidence", "cache-parity-full", "stage-loop-fixpoint-and-generated-drift"})
            if full:
                required.add("ouro-smith-nightly")
            if not full and outputs["prepared_nightly_matrix"]["include"]:
                failures.append("ordinary PR requested the prepared nightly job")
            gates = [name for job in plan["jobs"].values() for name in job["gate_ids"]]
            fixture_ids = ci.compiler_fixture_roots(ci.ROOT)
            if sorted(gates) != sorted(required) or plan["selected_fixture_ids"] != sorted(fixture_ids):
                failures.append(f"expanded plan lost or duplicated gates or compiler fixtures for {paths}")
            if any(plan["jobs"][f"compiler-{index}"]["fixture_ids"] != ci.compiler_shard_entries(fixture_ids, index)
                   for index in range(1, ci.COMPILER_SHARDS + 1)):
                failures.append("a planned shard differs from its ordered native fixture inventory")
            if ({name for name, consumers in plan["prepared_consumers"].items() if consumers}
                    != (set(FAMILIES) if full else set(FAMILIES) - {"smith"})):
                failures.append("expanded plan selected incorrect shared tool producers")
            for owner, matrix in PR_MATRIX_OUTPUTS.items():
                for row in outputs[matrix]["include"]:
                    group = row["group"]
                    consumers = {f for f in FAMILIES if group in plan["prepared_consumers"][f]}
                    if consumers != set(PREPARED_JOB_FAMILIES.get(owner, ())):
                        failures.append(f"{matrix}: wrong producer dependencies for {group}")
        for path in (".github/workflows/ouro-pr.yml", "scripts/ci_gate.py"):
            with patch.object(ci, "affected_compiler_gates", return_value=set()):
                policy = ci.hosted_pr_selection([path])
            if (policy.expanded or policy.editor or policy.site or policy.windows or policy.portable
                    or "github-workflow-gate" not in policy.gates or "ci-runner-selftest" not in policy.gates):
                failures.append(f"CI policy edit lost its own checks or requested unrelated jobs: {path}")
        with patch.object(ci, "affected_compiler_gates", return_value=set()):
            lsp = ci.hosted_pr_selection(["tools/lsp.ouro"])
        if (not {"lsp", "lint-changed", "lint-clippy"} <= set(lsp.gates)
                or {"fix", "fmt", "pkg", "ouro-smith-nightly"} & set(lsp.gates)
                or lsp.windows or lsp.portable):
            failures.append("LSP route lost its own regression or selected unrelated suites")
        for path, required, unrelated in (
            ("tools/fmt.ouro", {"fmt", "lsp", "analyze-precision"}, {"fix"}),
            ("tools/fix/main.ouro", {"fix", "analyze-precision"}, {"fmt", "memory-budget", "lsp"}),
            ("tools/analyze/main.ouro", {"analyze-precision", "fix", "memory-budget"}, {"fmt", "lsp"}),
        ):
            with patch.object(ci, "affected_compiler_gates", return_value={"compiler-checking-1"}):
                tool = ci.hosted_pr_selection([path])
                mixed = ci.hosted_pr_selection([path, "runtime/ouro_io.c"])
            required |= {"compiler-checking-1", "lint-changed", "ouro-smith"}
            if (not required <= set(tool.gates) or unrelated & set(tool.gates)
                    or tool.expanded or tool.windows or tool.portable):
                failures.append(f"incorrect affected tool route: {path}")
            if not mixed.windows or not mixed.portable or "runtime-io" not in mixed.gates:
                failures.append(f"tool routing masked mixed runtime changes: {path}")
        for mode in ("disabled", "invalid"):
            with patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": mode}):
                try:
                    rollback, routed = ci.hosted_plan(selected, base, tested, pr_head=source, dependency_review=True)
                except ValueError:
                    if mode == "disabled":
                        failures.append("explicit prepared-tools rollback failed")
                    continue
            if (mode != "disabled" or rollback["prepared_tools_mode"] != mode
                    or any(rollback["prepared_consumers"].values()) or routed["prepared_required"]
                    or any(job.startswith("prepare-") for job in rollback["jobs"]) or hash_json(rollback) == hash_json(plan)
                    or any(rollback[field] != plan[field] for field in ("selected_gate_ids", "selected_fixture_ids", "smith_surface_seed_cases"))):
                failures.append("prepared-tools mode accepted an invalid setting or changed required coverage")
        with (patch.object(ci, "plan_pull_request", return_value=ci.PathSelection(
                "changed", True, False, False, False, ("tool-input.ouro",), gates=("structural-quality",))),
              patch.object(ci, "workflow_scan_required", return_value=True)):
            selected = ci.hosted_pr_selection(["tool-input.ouro"])
            owners = ci.hosted_gate_owners(selected)
            if "github-workflow-gate" not in owners.get("checks", ()) or not selected.host_compiler:
                failures.append("changed native workflow tool closure did not schedule its verified gate")
    for path in ("compiler/ast.ouro", "samples/bench/core_suite.ouro"):
        changed = ci.hosted_pr_selection(["scripts/ci_gate.py", path])
        complete = ci.hosted_pr_selection(["scripts/ci_gate.py", path], full=True)
        shards = {name for name in ci.PR_FALLBACK_LINT_GROUPS if name.startswith("lint-production-")}
        if (changed.lint_sources != (path,) or "lint-changed" not in changed.gates or not shards.isdisjoint(changed.gates)
                or not shards.issubset(complete.gates) or "lint-changed" in complete.gates or complete.lint_sources):
            failures.append("explicit full and known production inputs must each run a single production lint selection")
    for revisions, expected_paths, complete, review in (
        (([".github/workflows/ouro-pr.yml"], [".github/workflows/ouro-pr.yml"]), [".github/workflows/ouro-pr.yml"], False, False),
        ((["site/src/a.ts"], ["site/package.json"]), ["site/src/a.ts"], False, True),
        ((["site/src/a.ts"], []), ["site/src/a.ts"], True, True),
        ((["site/src/a.ts"], None), ["site/src/a.ts"], True, True),
        ((None,), [], True, True),
        ((["x" * 32769],), [], True, True),
    ):
        with patch.object(ci, "changed_paths", side_effect=[(paths, "") for paths in revisions]) as diff:
            paths, reason, manifests = ci.hosted_diff(base, tested, source)
        if (paths != expected_paths or bool(reason) != complete or manifests != review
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
        for revisions, review in (([[".github/workflows/ouro-pr.yml"]] * 2, False),
                                  ([[".github/workflows/ouro-pr.yml"], ["site/package.json"]], True), ([None], True)):
            with patch.object(ci, "changed_paths", side_effect=[(paths, "") for paths in revisions]):
                status = ci.run_hosted_plan(base, tested, "", manifest, pr_head=source)
            plan = json.loads(manifest.read_text(encoding="utf-8"))
            if (status or plan["selection_flags"]["dependency_manifests"] != review
                    or ("dependency-review" in plan["jobs"]) != review or "github-workflow-gate" not in plan["selected_gate_ids"]):
                failures.append("expanded native workflow checks and dependency manifest review must use independent scopes")
        with (patch.object(ci, "changed_paths", return_value=(["site/src/a.ts"], "")),
              patch.object(ci, "contains_integration_base", return_value=False)):
            status = ci.run_hosted_plan(base, tested, "", manifest, pr_head=source)
            plan = json.loads(manifest.read_text(encoding="utf-8"))
            if (status or plan["profile"] != "complete-critical" or plan["selection_flags"]["full"]
                    or not plan["selection_flags"]["dependency_manifests"]
                    or "stage-loop-fixpoint-and-generated-drift" not in plan["selected_gate_ids"]):
                failures.append("unverified merge base narrowed the integration plan or requested an explicit full run")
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
