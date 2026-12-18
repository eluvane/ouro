"""Report scheduled Full health and failed validation gates in GitHub Actions."""
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import re
import subprocess

from ci_plan import checked_commit, json_object, positive_id
from ci_results import REPORT_KIND, read_result
from ci_timing_report import document, identity, job_inventory, records, timestamp
from repo_support import hash_json

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ".github/workflows/ouro-nightly-full.yml"
PROOF_STEP = "Require exact coverage for both platforms"
MAX_AGE = timedelta(hours=48)
OPEN_STATES = {"requested", "waiting", "pending", "queued", "in_progress"}


def api(path: str, *fields: str, pages: bool = False, timeout: int = 45):
    command = ["gh", "api", "--method", "GET", path]
    for field in fields:
        command.extend(["-f", field])
    if pages:
        command.extend(["--paginate", "--slurp"])
    result = subprocess.run(command, capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        status = re.search(rb"\bHTTP ([0-9]{3})\b", result.stderr)
        reason = "HTTP " + status[1].decode("ascii") if status else f"gh exit {result.returncode}"
        raise ValueError(f"GitHub Actions query failed for {path} ({reason})")
    return json.loads(result.stdout)


def latest_run(query, repository: str, branch: str, workflow: str, event: str,
               *, status: str = "", sha: str = "") -> dict | None:
    endpoint = f"repos/{repository}/actions/workflows/{workflow.rsplit('/', 1)[1]}/runs"
    fields = [f"event={event}", f"branch={branch}", "per_page=1"]
    if sha:
        fields.append(f"head_sha={sha}")
    if status:
        fields.append(f"status={status}")
    result = document(query(endpoint, *fields), "workflow listing")
    rows = records(result.get("workflow_runs"), "workflow runs")
    total = result.get("total_count")
    if type(total) is not int or total < 0 or len(rows) != min(1, total):
        raise ValueError("the workflow listing is incomplete")
    if not rows:
        return None
    run = rows[0]
    identity(run, "id")
    if (run.get("event") != event or run.get("head_branch") != branch or (sha and run["head_sha"] != sha)
            or run.get("path") not in {workflow, f"{workflow}@{branch}", f"{workflow}@refs/heads/{branch}"}
            or any(not isinstance(run.get(key), dict) or run[key].get("full_name") != repository
                   for key in ("repository", "head_repository"))
            or (status == "completed" and run.get("status") != status)
            or (status == "success" and (run.get("status") != "completed" or run.get("conclusion") != "success"))):
        raise ValueError("GitHub returned a different workflow, repository, branch, event, commit or status")
    return run


def run_jobs(query, repository: str, run: dict):
    run_id, attempt, sha = identity(run, "id")
    endpoint = f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs"
    jobs, total = job_inventory(query(endpoint, "per_page=100", pages=True), (run_id, attempt, sha))
    if len(jobs) != total:
        raise ValueError(f"the job inventory is incomplete for {sha}, run {run_id}, attempt {attempt}")
    return jobs.values()


def observe(query, repository: str, branch: str, server: str, now: datetime) -> tuple[bool, list[str]]:
    def scheduled_run(status=""):
        return latest_run(query, repository, branch, WORKFLOW, "schedule", status=status)

    workflow_url = f"{server}/{repository}/actions/workflows/{WORKFLOW.rsplit('/', 1)[1]}"
    lines = [f"[Scheduled Full]({workflow_url}) on `{branch}`. Maximum age is 48 hours."]
    newest = scheduled_run()
    if newest is None:
        return False, [*lines, "**No scheduled Full run exists.**"]

    def run_link(run):
        return f"[run {run['id']}, attempt {run['run_attempt']}]({server}/{repository}/actions/runs/{run['id']}/attempts/{run['run_attempt']})"

    if newest.get("status") == "completed":
        complete = newest
    elif newest.get("status") in OPEN_STATES and newest.get("conclusion") is None:
        complete = scheduled_run("completed")
        if not complete or identity(complete, "id") != identity(newest, "id"):
            lines.append(f"The latest {run_link(newest)} for `{newest['head_sha']}` is **{newest['status']}**.")
        if complete is None:
            return False, [*lines, "**No scheduled Full has completed.**"]
    else:
        raise ValueError("the newest scheduled run has an unknown state")

    healthy = complete.get("conclusion") == "success"
    if not healthy:
        lines.append(f"**The latest completed {run_link(complete)} ended with `{complete.get('conclusion')}`** "
                     f"for `{complete['head_sha']}`.")
        terminal_jobs = run_jobs(query, repository, complete)
        finished = max((job["completed_at"] for job in terminal_jobs if job["completed_at"]), default=None)
        if finished:
            lines.append(f"Its last job completed at {finished.isoformat()} ({(now - finished).total_seconds() / 3600:.1f} hours ago).")
        for job in terminal_jobs:
            if job["conclusion"] not in {"success", "skipped", None}:
                url = f"{server}/{repository}/actions/runs/{complete['id']}/job/{job['id']}"
                lines.append(f"- [{job['name']}]({url}) ended with `{job['conclusion']}`.")
        complete = scheduled_run("success")
        if complete is None:
            return False, [*lines, "**No successful scheduled Full is available.**"]

    matches = [job for job in run_jobs(query, repository, complete) if job["name"] == "Full"]
    if len(matches) != 1 or matches[0]["status"] != "completed" or matches[0]["conclusion"] != "success":
        return False, [*lines, f"**Required Full aggregate is missing or unsuccessful** in {run_link(complete)}."]
    job = matches[0]
    proof = [step for step in (job["steps"] or []) if step["name"] == PROOF_STEP]
    if len(proof) != 1 or proof[0]["status"] != "completed" or proof[0]["conclusion"] != "success":
        return False, [*lines, f"**Missing successful coverage verification** in {run_link(complete)}."]
    created, finished = timestamp(complete, "created_at"), job["completed_at"]
    if created is None or finished is None or not created <= finished <= now:
        raise ValueError("the scheduled event or aggregate completion timestamp is invalid")
    hours = (now - finished).total_seconds() / 3600
    lines.append(f"Last verified {run_link(complete)} tested `{complete['head_sha']}`. "
                 f"It was scheduled at {created.isoformat()} and completed at {finished.isoformat()} ({hours:.1f} hours ago).")
    if now - created > MAX_AGE:
        return False, [*lines, "**The last verified scheduled event is older than 48 hours.**"]
    return healthy, lines


def report_log(row: dict, fallback: str) -> str:
    value = row.get("log")
    if isinstance(value, str) and re.fullmatch(r"_build/[a-zA-Z0-9._/-]+", value) and ".." not in value.split("/"):
        return value
    return fallback


def downloaded_failures(directory: Path, sha: str, needs: dict, plan_path: Path | None = None) -> list[str]:
    run_id = positive_id(os.environ["GITHUB_RUN_ID"])
    current = int(positive_id(os.environ["GITHUB_RUN_ATTEMPT"]))
    digest = os.environ.get("PLAN_DIGEST") or needs.get("paths", {}).get("outputs", {}).get("plan_digest")
    if plan_path is None:
        plan_path = directory.parent / "plan.json"
    if (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest) or directory.is_symlink()
            or not directory.is_dir() or plan_path.is_symlink() or not plan_path.is_file()):
        return []
    try:
        plan = read_result(plan_path)
    except (OSError, ValueError):
        return []
    if hash_json(plan) != digest or plan.get("tested_sha") != sha or not isinstance(plan.get("jobs"), dict):
        return []
    latest = {}
    for entry in directory.iterdir():
        match = re.fullmatch(r"ci-result-([1-9][0-9]*)-([a-z0-9][a-z0-9-]*)", entry.name)
        if match and match[2] in plan["jobs"]:
            attempt, job = int(match[1]), match[2]
            if attempt <= current and (job not in latest or attempt > latest[job][0]):
                latest[job] = (attempt, entry)
    lines = []
    for job, (attempt, entry) in sorted(latest.items()):
        scope = plan["jobs"][job]
        if not isinstance(scope, dict) or not isinstance(scope.get("gate_ids"), list):
            continue
        if needs.get(scope.get("workflow_job"), {}).get("result") not in {"failure", "cancelled"}:
            continue
        path = entry / "ci-summary.json"
        if entry.is_symlink() or not entry.is_dir() or path.is_symlink() or not path.is_file():
            continue
        try:
            report = read_result(path)
            build = report.get("build_identity")
            if (report.get("kind") != REPORT_KIND or report.get("job_id") != job or report.get("tested_sha") != sha
                    or report.get("plan_digest") != digest or not isinstance(build, dict) or build.get("run_id") != run_id
                    or build.get("run_attempt") != str(attempt) or report.get("pass") is not False):
                continue
            gates = records(report["gates"], "gates")
            preparation = records(report["preparation"], "preparation")
            failures = records(report["blocking_failures"], "blocking failures")
            observed = [row for row in failures if row.get("blocking") is True and row.get("status") == "fail"
                        and (row in preparation or (row in gates and row.get("name") in scope["gate_ids"]))]
            for row in observed:
                name = row["name"]
                if re.fullmatch(r"[a-z0-9-]+", name):
                    source = report_log(row, entry.name + "/ci-summary.json")
                    lines.append(f"- `{job}` attempt {attempt} recorded a failure in `{name}`. Report `{source}`.")
            if isinstance(missing := report.get("not_run"), list) and missing and all(gate in scope["gate_ids"] for gate in missing):
                lines.append(f"- `{job}` attempt {attempt} recorded no terminal result for {', '.join(missing)}.")
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return lines


def incident(report_path: Path | None, reports: Path | None = None, plan_path: Path | None = None) -> list[str]:
    event_sha = os.environ["GITHUB_SHA"]
    sha = checked_commit(ROOT, event_sha)
    group = os.environ.get("CHECK_GROUP", os.environ.get("GITHUB_JOB", "validation"))
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    lines = [f"**Validation failed or was interrupted** for `{sha}` in `{group}`. [Run logs and artifacts]({url})."]
    needs = json_object(os.environ.get("FULL_NEEDS") or "{}")
    if needs:
        failed_states = {"failure", "cancelled"}
        if os.environ.get("GITHUB_JOB") == "full-validation":
            failed_states.add("skipped")
        for job, result in needs.items():
            if result.get("result") in failed_states:
                lines.append(f"- `{job}` ended with `{result['result']}`.")
    if reports:
        try:
            details = downloaded_failures(reports, sha, needs, plan_path)
        except OSError:
            details = []
        lines.extend(details or ["See the `Require every selected validation job` step for the coverage verification result."])
    if report_path and report_path.is_file():
        report = json.loads(report_path.read_bytes())
        for row in records(report.get("blocking_failures", []), "blocking gates"):
            name = row.get("name", "")
            if not re.fullmatch(r"[a-z0-9-]+", name):
                raise ValueError("invalid gate name in CI failure report")
            log = report_log(row, (report_path.parent / name / "gate.log").as_posix())
            lines.append(f"- Gate `{name}` failed. Report log `{log}`.")
            if shard := re.fullmatch(r"compiler-checking-([1-9][0-9]*)", name):
                result = Path("_build") / f"compiler_check_suite_{shard[1]}" / "shard.json"
                if result.is_file():
                    data = json.loads(result.read_bytes())
                    if (data.get("gate") == name and data.get("revision") == event_sha
                            and data.get("run_id") == os.environ["GITHUB_RUN_ID"]
                            and data.get("run_attempt") == os.environ["GITHUB_RUN_ATTEMPT"]):
                        completed = set(data["completed_fixture_ids"])
                        missing = next((item for item in data["fixture_ids"] if item not in completed), None)
                        if missing and re.fullmatch(r"tests/[a-zA-Z0-9_/-]+\.ouro", missing):
                            lines.append(f"First fixture without a passing result was `{missing}`.")
        if skipped := report.get("not_run"):
            lines.append(f"{len(skipped)} selected gates had no terminal result.")
    if artifact := os.environ.get("REPORT_ARTIFACT"):
        lines.append(f"[Download validation reports]({artifact}).")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("observe", "incident"))
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--report", type=Path)
    sources.add_argument("--reports", type=Path)
    parser.add_argument("--plan", type=Path, help="validation plan for downloaded gate reports")
    args = parser.parse_args(argv)
    if args.plan is not None and (args.action != "incident" or args.reports is None):
        parser.error("--plan requires incident --reports")
    try:
        if args.action == "observe":
            if os.environ.get("GITHUB_EVENT_NAME") != "schedule":
                raise ValueError("the observer requires a scheduled workflow")
            repo = os.environ["GITHUB_REPOSITORY"]
            branch = os.environ.get("DEFAULT_BRANCH") or api(f"repos/{repo}").get("default_branch")
            if not isinstance(branch, str) or not branch:
                raise ValueError("the default branch is unavailable")
            if os.environ.get("GITHUB_REF") != "refs/heads/" + branch:
                raise ValueError("the scheduled observer requires a run on the default branch")
            healthy, lines = observe(api, repo, branch, os.environ["GITHUB_SERVER_URL"],
                                     datetime.now(UTC))
        else:
            healthy, lines = False, incident(args.report, args.reports, args.plan)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        message = "Full status unavailable" if args.action == "observe" else "Validation details unavailable"
        healthy, lines = False, [f"**{message}.** {error}"]
    summary = "\n\n".join(lines)
    print(summary)
    if target := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(target).open("a", encoding="utf-8") as handle:
            handle.write(summary + "\n")
    if not healthy:
        text = next((line for line in lines if line.startswith("**")), lines[-1])
        text = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", text).replace("**", "").replace("`", "")
        text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        title = "Scheduled Full health" if args.action == "observe" else "Validation failure"
        print(f"::error title={title}::{text}")
    return int(not healthy and args.action == "observe")


if __name__ == "__main__":
    raise SystemExit(main())
