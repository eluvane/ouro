"""Preview hosted CI selection for the current checkout without building tools."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import ci_gate as ci
from ci_results import registered_commands
from fast_check import git

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "ouro.predict.v1"
LINT = "lint-changed-fast"


def resolve(ref: str) -> str:
    sha = git(ROOT, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
    if not ci.SHA40.fullmatch(sha):
        raise ValueError(f"expected a commit for {ref!r}")
    return sha


def local_changes() -> dict[str, list[str]]:
    layers = {"staged": [], "unstaged": [], "untracked": []}
    status = git(ROOT, "status", "--porcelain=v1", "--no-renames", "--untracked-files=all", "-z")
    for record in status.split("\0"):
        if not record:
            continue
        xy, path = record[:2], record[3:]
        if record[2:3] != " " or not ci.valid_changed_path(path) or "\\" in path:
            raise ValueError(f"invalid Git status entry {record!r}")
        if "U" in xy or xy in {"AA", "DD"}:
            raise ValueError(f"unresolved merge conflict in {path!r}")
        if xy == "??":
            layers["untracked"].append(path)
        else:
            if xy[0] != " ":
                layers["staged"].append(path)
            if xy[1] != " ":
                layers["unstaged"].append(path)
    return layers


def local_snapshot(layers):
    snapshot = {}
    for path in set().union(*layers.values()):
        try:
            info = (ROOT / path).lstat()
        except FileNotFoundError:
            snapshot[path] = None
        else:
            snapshot[path] = (info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return snapshot


def revisions(args: argparse.Namespace) -> tuple[str, str, str | None, list[str]]:
    base, head = resolve(args.base), resolve("HEAD")
    if args.head and resolve(args.head) != head:
        raise ValueError("--head must be the checked-out commit")
    source = resolve(args.pr_head) if args.pr_head else None
    gaps = []
    if args.event == "pull_request":
        if not args.head:
            if source and source != head:
                raise ValueError("check out the PR source or specify the checked-out merge with --head")
            source = head
            gaps.append("no tested merge SHA, using the PR source checkout")
        elif not source:
            raise ValueError("a tested pull request requires --pr-head")
        elif git(ROOT, "show", "-s", "--format=%P", head).split() != [base, source]:
            raise ValueError("merge parents differ from --base and --pr-head")
    elif args.event == "merge_group":
        if source and source != head:
            raise ValueError("merge group source must equal the tested commit")
        source = head
    elif source:
        raise ValueError("push has no --pr-head")
    return base, head, source, gaps


def selection_for_checkout(args, base, head, source, layers, gaps):
    if args.worktree:
        gaps.append("working tree preview includes local files, not a hosted commit")
        paths = git(ROOT, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base, "--")
        changed = sorted(set(paths.split("\0")).union(layers["untracked"]) - {""})
        if not changed or len(json.dumps(changed)) > 32768 or any(
            not ci.valid_changed_path(path) or "\\" in path for path in changed
        ):
            raise ValueError("working tree diff is empty, oversized or noncanonical")
        review = source is not None and not ci.DEPENDENCY_PATHS.isdisjoint(changed)
        return ci.hosted_pr_selection(changed), review
    if any(layers.values()):
        gaps.append("local changes excluded from committed paths but may affect policy and dependency resolution")
    selection, review, reason = ci.hosted_selection(base, head, source)
    if reason:
        gaps.append(reason)
    return selection, review


def workflow_conditions(workflow, owner):
    section = ci.workflow_job(workflow, owner)
    if not section:
        raise ValueError(f"missing workflow job {owner}")
    conditions = {"needs": sorted(ci.workflow_needs(section)), "if": ci.workflow_field(section, "if", 4) or "success()"}
    if matrix := ci.workflow_field(section, "matrix", 6):
        conditions["matrix_expression"] = matrix
    return conditions


def describe_jobs(plan, outputs):
    workflow = (ROOT / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8")
    commands = registered_commands()
    rows = {row["group"]: row for row in outputs["matrix"]["include"]}
    jobs = []
    for group in plan["required_jobs"]:
        item = plan["jobs"][group]
        owner = item["workflow_job"]
        argv = {**commands, **item.get("planned_commands", {})}
        missing = sorted(set(item["gate_ids"]) - argv.keys())
        if missing:
            raise ValueError(f"{group} has no registered command for {missing}")
        job = {
            **item, "group": group, "matrix": rows.get(group),
            **workflow_conditions(workflow, owner),
            "commands": {gate: argv[gate] for gate in item["gate_ids"]},
            "selection": "selected", "execution": "not_run", "evidence": "unknown",
        }
        if owner == "host-compiler":
            step = "Build and verify host compiler"
            body = ci.workflow_step(ci.workflow_job(workflow, owner), step)
            if not body:
                raise ValueError("missing host compiler build step")
            job.update(step=step, step_if=ci.workflow_field(body, "if", 8),
                       reason="build, cache receipts and generated frontend inputs have not been checked")
        if "parity" in item["gate_ids"] and {"scripts/ouro1.sh", "scripts/parity_suite.sh"}.intersection(plan["changed_paths"]):
            job.update(evidence="risk", reason="dispatcher or parity driver changed, compare collect output with the direct unit list")
        jobs.append(job)
    kernel = "native-kernel-regressions"
    aggregate = {"workflow_job": kernel, "result": "pending", **workflow_conditions(workflow, kernel)}
    return jobs, aggregate


def probe_files(report, probes, sources):
    from ci_predict_probe import probe_lint

    if report["gaps"]:
        report["gaps"].append("probe requires a complete diff and a clean checkout at the tested commit")
        return
    job = next((j for j in report["jobs"] if LINT in j["gate_ids"]), None)
    if not job or LINT not in job.get("planned_commands", {}):
        raise ValueError(f"{LINT} was not selected")
    command = job["planned_commands"][LINT]
    if len(set(sources)) != len(sources) or any(p not in report["plan"]["lint_sources"] for p in sources):
        raise ValueError("each probe requires a distinct file in the planned lint sources")
    records = []
    for gate, path in zip(probes, sources, strict=True):
        result = probe_lint(command, path)
        records.append({**result, "gate": gate, "path": path, "scope": "file"})
        if result["result"] == "error":
            report["gaps"].append(result["reason"])
            break
        if result["result"] == "fail" and result["evidence"] == "reproduced":
            job["evidence"] = "reproduced"
    job["probes"] = records


def predict(args):
    base, head, source, gaps = revisions(args)
    layers = local_changes()
    before = local_snapshot(layers)
    selection, review = selection_for_checkout(args, base, head, source, layers, gaps)
    if selection.reason.startswith("compiler dependency inventory unavailable"):
        gaps.append(selection.reason)
    plan, outputs = ci.hosted_job_plan(selection, base, head, pr_head=source, dependency_review=review,
                                       pull_request=args.event == "pull_request")
    jobs, aggregate = describe_jobs(plan, outputs)
    selection_state = "approximate" if gaps else "planned"
    tested = None if args.worktree or (args.event == "pull_request" and not args.head) else head
    report = {
        "schema": SCHEMA, "event": args.event, "base_sha": base, "pr_head_sha": source,
        "checkout_sha": head, "tested_sha": tested, "trigger": "assumed", "selection": selection_state,
        "local_changes": layers, "coverage": "partial", "gaps": gaps, "jobs": jobs,
        "plan": {k: v for k, v in plan.items() if k not in {"jobs", "tested_sha"}}, "aggregate": aggregate,
    }
    if args.impact:
        from ci_predict_imports import import_impact

        impact = import_impact(ROOT, base, plan["changed_paths"])
        report["impact"] = impact
        gaps.extend(impact["issues"])
    if args.probe:
        probe_files(report, args.probe, args.files)
    if revisions(args)[:3] != (base, head, source) or local_changes() != layers or before != local_snapshot(layers):
        raise ValueError("checkout changed during prediction")
    return report


def render(report):
    plan = report["plan"]
    print(f"CI_PREDICT {report['event']} {report['selection']} coverage=partial checkout={report['checkout_sha']}")
    print(f"Assuming workflow trigger. {len(report['jobs'])} jobs, {len(plan['selected_gate_ids'])} gates, "
          f"{len(plan['selected_fixture_ids'])} fixtures. Kernel pending.")
    print("Local changes " + " ".join(f"{key}={len(val)}" for key, val in report["local_changes"].items()))
    for job in report["jobs"]:
        name = job["workflow_job"] + (f"[{job['group']}]" if job["matrix"] else "")
        print(f"  {name}  {job['evidence']}  {', '.join(job['gate_ids'])}")
        if "reason" in job:
            print("    " + job["reason"])
        if LINT in job["commands"]:
            command = job["commands"][LINT]
            count = len(plan["lint_sources"])
            preview = command[:command.index("--") + 4]
            print("    " + shlex.join(preview) + (f" ... ({count} inputs, see --json)" if count > 3 else ""))
        for probe in job.get("probes", []):
            print(f"    {probe['path']} {probe['result']} {probe['reason']}")
            for finding in probe.get("findings", []):
                print(f"    {finding['path']}:{finding['line']}:{finding['column']} {finding['code']} {finding['message']}")
    if "impact" in report:
        print("Affected roots " + shlex.join(report["impact"]["roots"]))
    for gap in report["gaps"]:
        print(f"INCOMPLETE {gap}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="coil predict", allow_abbrev=False, description=__doc__)
    parser.add_argument("--event", required=True, choices=["pull_request", "push", "merge_group"])
    parser.add_argument("--base", required=True, help="base revision, or the previous ref for push")
    parser.add_argument("--head", help="tested revision checked out at HEAD")
    parser.add_argument("--pr-head", help="source revision before integration")
    parser.add_argument("--worktree", action="store_true", help="estimate the diff including uncommitted changes")
    parser.add_argument("--impact", action="store_true", help="also trace reverse imports")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--probe", choices=[LINT], action="append", default=[])
    parser.add_argument("files", nargs="*", help="one repository-relative path per --probe")
    args = parser.parse_args(argv)
    try:
        if len(args.probe) != len(args.files):
            raise ValueError("provide one file per --probe after --")
        if args.worktree and (args.probe or args.head):
            raise ValueError("--worktree cannot be combined with --head or --probe")
        report = predict(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        if args.json:
            print(json.dumps({"schema": SCHEMA, "coverage": "partial", "selection": "unknown", "gaps": [str(exc)]}))
        else:
            print(f"PREDICT_FAIL {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        render(report)
    if report["gaps"]:
        return 2
    return int(any(job["evidence"] == "reproduced" for job in report["jobs"]))


if __name__ == "__main__":
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    os.environ["GIT_NO_LAZY_FETCH"] = "1"
    os.environ["GIT_ALLOW_PROTOCOL"] = ""
    sys.exit(main())
