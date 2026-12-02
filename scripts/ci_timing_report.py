#!/usr/bin/env python3
"""Summarize saved CI evidence or observe completed default-branch CI attempts."""
from __future__ import annotations

import argparse
import base64
from collections import Counter
from contextlib import nullcontext
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
import html
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

from ci_plan import json_object
from repo_support import finite_number, parse_json_value, read_json_value, sha256_bytes


QUALITY_TIMING = re.compile(rb"QUALITY_TIMING suite=(\S+) phase=(prepare|run) case=(\S+) rc=(-?[0-9]+) elapsed_ms=([0-9]+)")
RUN_METRICS = ("admission_s", "wall_s", "runner_minutes")
GATE_REPORT_KIND = "ouro.ci-gate-report.v1"
# These workflows check out the event commit on direct runs. A pull request can check out a synthetic merge.
DIRECT_CHECKOUT_EVENTS = ("merge_group", "push", "schedule", "workflow_dispatch")
CI_WORKFLOW = ".github/workflows/ouro-pr.yml"
MATRIX_NAME = re.compile(r"(\$\{\{\s*matrix\.[a-zA-Z0-9_-]+\s*\}\})")
OBSERVATION_ERRORS = (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError)


def load(path):
    value, error = parse_json_value(sys.stdin.read()) if path == Path("-") else read_json_value(path)
    if error is not None:
        raise ValueError(f"{path}: {error}")
    return value


def load_object(path):
    return json_object(sys.stdin.read() if path == Path("-") else path.read_text(encoding="utf-8"))


def document(value, field):
    if not isinstance(value, dict):
        raise ValueError(f"{field}: expected a JSON object")
    return value


def records(value, field):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError(f"{field}: expected an array of objects")
    return value


def identity(row, id_field="run_id"):
    run_id, attempt, sha = row.get(id_field), row.get("run_attempt"), row.get("head_sha")
    if type(run_id) is not int or run_id < 1 or type(attempt) is not int or attempt < 1:
        raise ValueError(f"{id_field} and run_attempt must be positive integers")
    if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("head_sha must be a full GitHub commit SHA")
    return run_id, attempt, sha


def gate_report_identity(report, run_id, attempt):
    if document(report, "gate report").get("kind") != GATE_REPORT_KIND:
        raise ValueError("--gate-report requires a hosted ci-summary.json")
    build = document(report.get("build_identity"), "gate report build_identity")
    if (build.get("run_id"), build.get("run_attempt")) != (str(run_id), str(attempt)):
        raise ValueError("gate report build_identity differs from the observed run_id or run_attempt")
    job, sha, digest = report.get("job_id"), report.get("tested_sha"), report.get("plan_digest")
    if (not isinstance(job, str) or not job or not job.isprintable()
            or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{40}", sha)
            or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError("gate report requires a logical job_id, tested_sha and plan_digest")
    return {"kind": GATE_REPORT_KIND, "job_id": job, "tested_sha": sha, "plan_digest": digest,
            "build_identity": {"run_id": build["run_id"], "run_attempt": build["run_attempt"]}}


def timestamp(row, field):
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            pass
        else:
            if parsed.utcoffset() is not None:
                return parsed
    raise ValueError(f"{field}: expected a timestamp with a UTC offset, got {value!r}")


def seconds_between(start, finish):
    if start is None or finish is None:
        return None
    if finish < start:
        raise ValueError(f"interval ends before it starts: {start} through {finish}")
    return (finish - start).total_seconds()


def timed_row(row):
    if not isinstance(row.get("name"), str) or not row["name"]:
        raise ValueError("each job or step needs a name")
    for field in ("status", "conclusion"):
        if row.get(field) is not None and not isinstance(row[field], str):
            raise ValueError(f"{row['name']}: {field} must be a string or null")
    executing = row.get("status") in ("in_progress", "completed") and row.get("conclusion") != "skipped"
    started = timestamp(row, "started_at") if executing else None
    finished = timestamp(row, "completed_at")
    return {"name": row["name"], "status": row.get("status"), "conclusion": row.get("conclusion"),
            "started_at": started, "completed_at": finished, "elapsed_s": seconds_between(started, finished)}


def job_inventory(pages, expected):
    jobs = {}
    total = None
    for page in records(pages if isinstance(pages, list) else [pages], "jobs pages"):
        count = page.get("total_count")
        if type(count) is not int or count < 0 or total not in (None, count):
            raise ValueError("jobs pages must agree on total_count")
        total = count
        for job in records(page.get("jobs"), "jobs"):
            job_id = job.get("id")
            if type(job_id) is not int or job_id < 1 or job_id in jobs:
                raise ValueError(f"invalid or duplicate job ID {job_id!r}")
            if identity(job) != expected:
                raise ValueError(f"job {job_id}: run_id, run_attempt or head_sha differs from the run")
            row = timed_row(job)
            created = timestamp(job, "created_at")
            steps = job.get("steps")
            labels = job.get("labels")
            if labels is not None and (not isinstance(labels, list) or not all(isinstance(label, str) for label in labels)):
                raise ValueError(f"job {job_id}: invalid runner labels")
            jobs[job_id] = {"id": job_id, **row, "created_at": created,
                            "wait_s": seconds_between(created, row["started_at"]),
                            "runner_labels": sorted(labels) if labels is not None else None,
                            "steps": [timed_row(step) for step in records(steps, "steps")] if steps is not None else None}
    if total is None or len(jobs) > total:
        raise ValueError("jobs pages do not match total_count")
    return jobs, total


def critical_path(jobs, needs, wall, notes):
    if needs is None:
        notes.append("No needs graph was supplied.")
        return None
    if needs.keys() != {str(job_id) for job_id in jobs}:
        notes.append("The needs graph does not cover exactly the observed jobs.")
        return None
    graph = {}
    for job_id in jobs:
        parents = needs[str(job_id)]
        if (not isinstance(parents, list) or any(type(parent) is not int or parent not in jobs for parent in parents)
                or len(parents) != len(set(parents))):
            raise ValueError(f"job {job_id}: needs must list distinct job IDs from this attempt")
        graph[job_id] = parents
    try:
        order = tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        raise ValueError("needs graph contains a cycle") from error
    if wall is None or any(job["elapsed_s"] is None and job["conclusion"] != "skipped" for job in jobs.values()):
        notes.append("A critical path needs complete run and job intervals.")
        return None
    depth = {}
    for job_id in order:
        parents = graph[job_id]
        job = jobs[job_id]
        start = job["completed_at"] if job["conclusion"] == "skipped" else job["started_at"]
        if any(jobs[parent]["completed_at"] > start for parent in parents):
            notes.append(f"Job {job_id} precedes completion of a declared dependency.")
            return None
        depth[job_id] = 1 + max((depth[parent] for parent in parents), default=0)

    def latest(candidates):
        return max(candidates, key=lambda job_id: (jobs[job_id]["completed_at"], depth[job_id], -job_id))

    # Job creation can overlap a dependency. Only the gap after its last dependency is on this path.
    chain = [latest(jobs)]
    while graph[chain[-1]]:
        chain.append(latest(graph[chain[-1]]))
    chain.reverse()
    execution = sum(jobs[job_id]["elapsed_s"] or 0 for job_id in chain)
    return {"job_ids": chain, "job_execution_s": execution, "outside_job_execution_s": wall - execution}


def github_timing(run, pages, plan=None, gate_report=None):
    document(run, "run")
    run_id, attempt, sha = identity(run, "id")
    jobs, total = job_inventory(pages, (run_id, attempt, sha))
    if plan is not None and (identity(document(plan, "needs file")) != (run_id, attempt, sha) or not isinstance(plan.get("needs"), dict)):
        raise ValueError("needs file must identify the same run_id, run_attempt and head_sha and contain needs")
    notes = []
    inventory = bool(jobs) and len(jobs) == total
    if not inventory:
        notes.append(f"Job inventory is empty or incomplete ({len(jobs)} of {total}).")
    if run.get("conclusion") != "success":
        notes.append(f"Workflow conclusion: {run.get('conclusion') or 'unavailable'}.")
    terminal = inventory and run.get("status") == "completed" and run.get("conclusion") is not None
    terminal = terminal and all(row["status"] == "completed" and row["conclusion"] for row in jobs.values())
    created = [row["created_at"] for row in jobs.values()]
    finishes = [row["completed_at"] for row in jobs.values()]
    # GitHub keeps run creation across retries. The retry response supplies its start, but no retry creation time.
    origin_field = "created_at" if attempt == 1 else "run_started_at"
    origin = timestamp(run, origin_field)
    if origin is not None and any(row["started_at"] is not None and row["started_at"] < origin for row in jobs.values()):
        raise ValueError(f"job execution starts before run {origin_field}")
    admission = seconds_between(origin, min(created)) if attempt == 1 and inventory and None not in created else None
    if admission is None:
        notes.append("Admission needs original attempt creation and all job creation times.")
    wall = seconds_between(origin, max(finishes)) if terminal and None not in finishes else None
    active = [row["elapsed_s"] for row in jobs.values() if row["conclusion"] != "skipped"]
    minutes = round(sum(active) / 60, 6) if terminal and None not in active else None
    if wall is None or minutes is None:
        notes.append("Run or job timings are incomplete.")
    path = critical_path(jobs, None if plan is None else plan["needs"], wall, notes)
    repository = run.get("repository")
    return {"kind": "ouro.ci-timing.v1", "run_id": run_id, "run_attempt": attempt, "head_sha": sha,
            "gate_report_identity": gate_report_identity(gate_report, run_id, attempt) if gate_report is not None else None,
            "repository_id": None if repository is None else document(repository, "repository").get("id"),
            "workflow_id": run.get("workflow_id"), "event": run.get("event"),
            "status": run.get("status"), "conclusion": run.get("conclusion"), "wall_origin": origin_field, "wall_from": origin,
            "admission_s": admission, "wall_s": wall, "runner_minutes": minutes, "critical_path": path,
            "total_count": total, "job_conclusions": dict(sorted(Counter(row["conclusion"] or "unavailable" for row in jobs.values()).items())),
            "jobs": [jobs[key] for key in sorted(jobs)], "diagnostics": notes}


def duration(row, field):
    value = row.get(field)
    if value is not None and not finite_number(value):
        raise ValueError(f"{field}: expected a nonnegative finite number")
    return value


def comparison_sample(report):
    if document(report, "run timing").get("kind") != "ouro.ci-timing.v1":
        raise ValueError("--compare requires two saved --run timing reports")
    run_id, attempt, sha = identity(report)
    labels = document(report.get("supplied_labels"), "caller-supplied run labels")
    change_class = labels.get("change_class")
    if not isinstance(change_class, str) or not change_class.strip() or labels.get("cache_state") not in ("warm", "cold", "mixed"):
        raise ValueError("comparison needs a change class and a known cache state on both observations")
    if (any(type(report.get(key)) is not int or report[key] < 1 for key in ("workflow_id", "repository_id"))
            or not isinstance(report.get("event"), str) or not report["event"]):
        raise ValueError("regenerate the timing report from a run with repository, workflow and event identity")
    jobs = records(report.get("jobs"), "jobs")
    if (report.get("status") != "completed" or not isinstance(report.get("conclusion"), str) or not report["conclusion"]
            or not jobs or type(report.get("total_count")) is not int or len(jobs) != report["total_count"]
            or any(job.get("status") != "completed" or not isinstance(job.get("conclusion"), str) or not job["conclusion"] for job in jobs)):
        raise ValueError("comparison requires completed attempts with complete job inventories and conclusions")
    if any(not isinstance(job.get("name"), str) or not job["name"] for job in jobs):
        raise ValueError("comparison requires named jobs")
    expected_origin = "created_at" if attempt == 1 else "run_started_at"
    if report.get("wall_origin") != expected_origin:
        raise ValueError(f"attempt {attempt}: expected wall_origin {expected_origin}")
    sample = {key: report[key] for key in ("repository_id", "workflow_id", "event", "wall_origin", "conclusion", "total_count")}
    sample.update(run_id=run_id, run_attempt=attempt, head_sha=sha, change_class=change_class, cache_state=labels["cache_state"])
    evidence = report.get("gate_report_identity")
    checkout = gate_report_identity(evidence, run_id, attempt) if evidence is not None else {}
    sample.update(tested_sha=checkout.get("tested_sha"), plan_digest=checkout.get("plan_digest"), gate_job_id=checkout.get("job_id"))
    sample.update({key: duration(report, key) for key in RUN_METRICS})
    return sample, Counter((job["name"], job["conclusion"]) for job in jobs)


def compare_runs(before, after):
    first, first_jobs = comparison_sample(before)
    second, second_jobs = comparison_sample(after)
    if (first["run_id"], first["run_attempt"]) == (second["run_id"], second["run_attempt"]):
        raise ValueError("comparison requires two distinct run attempts")
    if first["run_id"] == second["run_id"] and first["head_sha"] != second["head_sha"]:
        raise ValueError("attempts of one run cannot have different head SHAs")
    for key in ("repository_id", "workflow_id", "event", "change_class", "conclusion"):
        if first[key] != second[key]:
            raise ValueError(f"comparison {key} differs: {first[key]!r} and {second[key]!r}")
    cross_cache = first["cache_state"] != second["cache_state"]
    if cross_cache and (first["head_sha"] != second["head_sha"] or first_jobs != second_jobs):
        raise ValueError("cross-cache comparison needs the same head SHA, job names and outcomes")
    notes = []
    commits = [sample["tested_sha"] or (sample["head_sha"] if sample["event"] in DIRECT_CHECKOUT_EVENTS else None) for sample in (first, second)]
    if cross_cache and None in commits:
        raise ValueError(f"cross-cache {first['event']} comparison requires --gate-report from each run attempt")
    if None not in commits and commits[0] != commits[1]:
        if cross_cache:
            raise ValueError("cross-cache comparison has different tested checkout SHAs")
        notes.append("The tested checkout SHAs differ.")
    elif first["head_sha"] != second["head_sha"]:
        notes.append("The GitHub run head SHAs differ.")
    if first["plan_digest"] and second["plan_digest"] and first["plan_digest"] != second["plan_digest"]:
        if cross_cache and first["event"].startswith("pull_request"):
            raise ValueError("cross-cache pull request comparison has different plan digests")
        notes.append("The gate reports identify different plan digests.")
    if first_jobs != second_jobs:
        notes.append("The observed job names or outcomes differ.")
    if first["conclusion"] != "success":
        notes.append("Both attempts ended with a non-success conclusion.")
    deltas = {key: round(second[key] - first[key], 6) if None not in (first[key], second[key]) else None for key in RUN_METRICS}
    if first["wall_origin"] != second["wall_origin"]:
        deltas.update(wall_s=None, admission_s=None)
        notes.append("The wall-time origins differ between the original attempt and retry.")
    return {"kind": "ouro.ci-timing-comparison.v1", "before": first, "after": second,
            "after_minus_before": deltas, "diagnostics": notes}


def gate_rows(rows):
    timings = []
    for row in records(rows, "gate rows"):
        elapsed = duration(row, "elapsed_s")
        if elapsed is None and row.get("elapsed_ms") is not None:
            elapsed = duration(row, "elapsed_ms") / 1000
        timings.append({"name": row["name"], "status": row.get("status"), "elapsed_s": elapsed})
    return timings


def gate_timing(report):
    document(report, "gate report")
    if report.get("kind", GATE_REPORT_KIND) != GATE_REPORT_KIND:
        raise ValueError("expected a ci-summary.json gate report")
    skips = report.get("informational_skips")
    return {"source": "gate report", "profile": report.get("profile"), "group": report.get("group"),
            "reported_pass": report.get("pass"), "elapsed_s": duration(report, "elapsed_s"),
            "preparation": gate_rows(report["preparation"]) if "preparation" in report else None,
            "gates": gate_rows(report["gates"]), "not_run": report.get("not_run"),
            "informational_skips": [row["name"] for row in records(skips, "informational_skips")] if skips is not None else None}


def quality_timings(lines):
    measurements = []
    for line_number, line in enumerate(lines, start=1):
        if not line.startswith(b"QUALITY_TIMING"):
            continue
        record = line.rstrip(b"\r\n")
        if record.partition(b" ")[0] != b"QUALITY_TIMING":
            continue
        match = QUALITY_TIMING.fullmatch(record)
        if match is None:
            raise ValueError(f"line {line_number}: malformed QUALITY_TIMING record")
        suite, phase, case, raw_rc, elapsed = match.groups()
        measurements.append({"suite": suite.decode(), "phase": phase.decode(), "case": case.decode(),
                             "raw_rc": int(raw_rc), "elapsed_ms": int(elapsed)})
    return {"source": "quality log", "measurements": measurements,
            "diagnostics": [] if measurements else ["No QUALITY_TIMING records in the log."]}


def window(rows):
    starts = [duration(row, "started_s") for row in rows]
    finishes = [duration(row, "finished_s") for row in rows]
    if any(start is not None and finish is not None and finish < start for start, finish in zip(starts, finishes, strict=True)):
        raise ValueError("bootstrap command or phase ends before it starts")
    if not rows or None in starts or None in finishes:
        return {"started_s": None, "finished_s": None, "span_s": None}
    return {"started_s": min(starts), "finished_s": max(finishes), "span_s": max(finishes) - min(starts)}


def unattributed_time(parent, *children):
    used = math.fsum(value for value in children if value is not None)
    if used > parent and not math.isclose(used, parent, rel_tol=1e-12, abs_tol=1e-9):
        raise ValueError("recorded phase durations exceed their containing wall interval")
    return max(0.0, parent - used)


def bootstrap_timing(report):
    document(report, "bootstrap report")
    if report.get("kind") == "ouro.compiler-build-timing.v1":
        result = {"source": "compiler build timing", "status": report.get("status"), "elapsed_s": duration(report, "elapsed_s"),
                  "build_s": duration(report, "build_s"), "outer_cache_hit": report.get("outer_cache_hit")}
        for name in ("current", "historical"):
            section = report.get(name)
            if section is None:
                result[name] = None
                continue
            document(section, name)
            result[name] = {key: section[key] for key in ("cache", "source", "reason", "input_key", "binary_sha256",
                                                          "packet_sha256", "restored_bytes", "saved_bytes") if key in section}
            result[name].update(verification_s=duration(section, "verification_s"), stage_span_s=duration(section, "stage_span_s"))
        total, build = result["elapsed_s"], result["build_s"]
        result["exclusive_phases_s"] = None
        if total is not None and build is not None:
            current, historical = result["current"] or {}, result["historical"] or {}
            # Current compiler verification surrounds the bootstrap. Prefix verification and both stage windows run inside it.
            inside = {"historical_verification": historical.get("verification_s"), "historical_stage_window": historical.get("stage_span_s"),
                      "current_stage_window": current.get("stage_span_s")}
            verification = current.get("verification_s")
            result["exclusive_phases_s"] = {**inside, "unattributed_bootstrap": unattributed_time(build, *inside.values()),
                                            "current_verification": verification, "unattributed_outside_bootstrap": unattributed_time(total, build, verification)}
        return result
    if report.get("kind") != "ouro.current-c-bootstrap.v1":
        raise ValueError("expected a current C bootstrap report.json or compiler build-timing.json")
    # Restored receipts can contain command clocks from another build. Only the top-level phases use this clock.
    phases = [{"phase": row["phase"], "reported_pass": row.get("pass"), "cache": row.get("cache"),
               **window(records(row["commands"], "phase commands") + records(row.get("discarded_commands", []), "discarded commands"))}
              for row in records(report["phases"], "phases")]
    prefix = [row for row in phases if row["phase"] not in ("p1", "p2") and row["cache"] != "hit"]
    current = [row for row in phases if row["phase"] in ("p1", "p2")]
    prefix_window, current_window = window(prefix), window(current)
    if (prefix_window["finished_s"] is not None and current_window["started_s"] is not None
            and prefix_window["finished_s"] > current_window["started_s"]):
        raise ValueError("historical and current bootstrap stage windows overlap")
    total = duration(report, "elapsed_s")
    if total is not None and any(row["finished_s"] is not None and row["finished_s"] > total for row in phases):
        raise ValueError("bootstrap phase finishes outside the recorded wall interval")
    observed = {"historical_stage_window": prefix_window["span_s"], "current_stage_window": current_window["span_s"]}
    return {"source": "bootstrap report", "bootstrap_key": report.get("key"),
            "reported_pass": report.get("pass"), "failure": report.get("failure"),
            "workers": report.get("workers"), "elapsed_s": total, "phases": phases,
            "observed_prefix_span_s": prefix_window["span_s"], "observed_current_span_s": current_window["span_s"],
            "exclusive_phases_s": {**observed, "unattributed_bootstrap": unattributed_time(total, *observed.values())} if total is not None else None}


def workflow_job_graph(source, jobs):
    from ci_gate import workflow_field, workflow_job, workflow_needs

    ids = re.findall(r"^  ([a-zA-Z_][\w-]*):\s*$", source.partition("\njobs:\n")[2], re.MULTILINE)
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("unsupported or ambiguous workflow jobs declaration")
    needs, names = {}, {}
    for owner in ids:
        section = workflow_job(source, owner)
        if not section:
            raise ValueError(f"unsupported workflow job {owner}")
        needs[owner] = workflow_needs(section)
        if (re.search(r"^    needs:", section, re.MULTILINE) and not needs[owner]) or needs[owner].difference(ids):
            raise ValueError(f"unsupported needs declaration for {owner}")
        name = workflow_field(section, "name", 4) or owner
        parts = MATRIX_NAME.split(name)
        if any("${{" in literal for literal in parts[::2]):
            raise ValueError(f"unsupported job name expression for {owner}")
        pattern = r"[^()\r\n]*".join(re.escape(literal) for literal in parts[::2])
        if len(parts) == 1 and re.search(r"^      matrix:", section, re.MULTILINE):
            pattern += r"(?: \([^()\r\n]+\))?"
        names[owner] = re.compile(pattern)
    members = {owner: [] for owner in ids}
    owners = {}
    # The jobs API exposes display names but omits the workflow job ID.
    for job in jobs:
        matches = [owner for owner, pattern in names.items() if pattern.fullmatch(job["name"])]
        if job["conclusion"] == "skipped" and job["name"] in members and job["name"] not in matches:
            matches.append(job["name"])
        if len(matches) != 1:
            raise ValueError(f"no unique workflow job for {job['name']!r}")
        owners[job["id"]] = matches[0]
        members[matches[0]].append(job["id"])
    graph = {}
    for job_id, owner in owners.items():
        if any(not members[parent] for parent in needs[owner]):
            raise ValueError(f"a dependency of {owner} is absent from the attempt")
        graph[str(job_id)] = sorted(parent_id for parent in needs[owner] for parent_id in members[parent])
    return graph


def ci_observation(query, repository, run):
    run_id, attempt, sha = identity(run, "id")
    base = f"repos/{repository}"
    pages = query(f"{base}/actions/runs/{run_id}/attempts/{attempt}/jobs", "per_page=100", pages=True)
    observation = github_timing(run, pages)
    observation.update(workflow_sha256=None, path_notes=[])
    try:
        file = document(query(f"{base}/contents/{CI_WORKFLOW}", f"ref={sha}"), "workflow contents")
        if (file.get("type") != "file" or file.get("encoding") != "base64" or file.get("path") != CI_WORKFLOW
                or not isinstance(file.get("content"), str) or type(file.get("size")) is not int):
            raise ValueError("workflow source at the tested commit is unavailable")
        data = base64.b64decode("".join(file["content"].split()), validate=True)
        if len(data) != file.get("size"):
            raise ValueError("workflow file size differs from the response")
        observation["workflow_sha256"] = sha256_bytes(data)
        jobs = {row["id"]: row for row in observation["jobs"]}
        graph = workflow_job_graph(data.decode("utf-8-sig").replace("\r\n", "\n"), jobs.values())
        observation["critical_path"] = critical_path(jobs, graph, observation["wall_s"], observation["path_notes"])
    except OBSERVATION_ERRORS as error:
        observation["path_notes"].append(str(error))
    return observation


def comparison_gap(latest, previous):
    for key in ("repository_id", "workflow_id"):
        if type(latest[key]) is not int or latest[key] < 1 or latest[key] != previous[key]:
            return "Repository or workflow identity differs or is unavailable."
    if latest["conclusion"] != "success" or previous["conclusion"] != "success":
        return "One or both attempts did not complete successfully."
    if not latest["workflow_sha256"] or latest["workflow_sha256"] != previous["workflow_sha256"]:
        return "The workflow definitions differ or their identity is unavailable."
    inventories = []
    for run in (latest, previous):
        jobs = run["jobs"]
        names = {row["name"] for row in jobs}
        if (not jobs or len(names) != len(jobs) or len(jobs) != run["total_count"]
                or any(row["status"] != "completed" or not row["conclusion"] for row in jobs)):
            return "The job inventory is incomplete or job names are ambiguous."
        if any(row["conclusion"] != "skipped" and not row["runner_labels"] for row in jobs):
            return "Runner labels are unavailable for an executed job."
        inventories.append({row["name"]: (row["conclusion"], row["runner_labels"]) for row in jobs})
    if inventories[0] != inventories[1]:
        return "The job names, outcomes or runner labels differ."
    return None


def summary_code(value):
    escaped = html.escape(" ".join(str(value).splitlines()))
    return "<code>" + escaped.translate({ord(char): f"&#{ord(char)};" for char in r"[]|`\*_"}) + "</code>"


def observation_lines(latest, previous, gap):
    def amount(value, signed=False):
        return "unavailable" if value is None else format(value, "+.2f" if signed else ".2f")

    matched = previous is not None and gap is None
    lines = ["| Measure | Latest | Previous | Change |" if matched else "| Measure | Latest |",
             "| --- | ---: | ---: | ---: |" if matched else "| --- | ---: |"]
    for key, name in (("admission_s", "Admission (s)"), ("wall_s", "Wall (s)"), ("runner_minutes", "Runner minutes")):
        row = f"| {name} | {amount(latest[key])} |"
        if matched:
            comparable = key == "runner_minutes" or latest["wall_origin"] == previous["wall_origin"]
            delta = latest[key] - previous[key] if comparable and None not in (latest[key], previous[key]) else None
            row += f" {amount(previous[key])} | {amount(delta, signed=True)} |"
        lines.append(row)
    jobs = {row["id"]: row for row in latest["jobs"]}
    path = latest["critical_path"]
    if path:
        lines.extend(["", "Observed critical path " + " → ".join(summary_code(jobs[key]["name"]) for key in path["job_ids"]) + "."])
        lines.append(f"Jobs on the path ran for {amount(path['job_execution_s'])} s. A further {amount(path['outside_job_execution_s'])} s elapsed outside job execution.")
    else:
        lines.extend(["", "Critical path unavailable. " + summary_code(" ".join(latest["path_notes"]))])
    for key, label in (("wait_s", "job wait"), ("elapsed_s", "job execution")):
        observed = [row for row in jobs.values() if row[key] is not None]
        if observed:
            longest = max(observed, key=lambda row: (row[key], -row["id"]))
            lines.extend(["", f"The longest observed {label} was {amount(longest[key])} s for {summary_code(longest['name'])}."])
        else:
            lines.extend(["", f"The latest attempt has no measured {label} interval."])
        if matched:
            baseline = {row["name"]: row[key] for row in previous["jobs"]}
            changes = [(row[key] - baseline[row["name"]], row["name"]) for row in observed if baseline[row["name"]] is not None]
            if changes:
                change, name = max(changes)
                line = (f"The largest observed increase in {label} was {amount(change, signed=True)} s for {summary_code(name)}."
                        if change > 0 else f"No measured {label} interval increased among the matched jobs.")
                lines.extend(["", line])
    if gap:
        lines.extend(["", "Comparison unavailable. " + summary_code(gap)])
    elif matched:
        if latest["wall_origin"] != previous["wall_origin"]:
            lines.extend(["", "Wall and admission deltas are unavailable because the original attempt and retry have different origins."])
        lines.extend(["", "These deltas describe the two revisions. Cache state, workload and runner image can vary."])
    return lines


def observe_ci(query, repository, branch, server):
    listing = document(query(f"repos/{repository}/actions/workflows/ouro-pr.yml/runs", "event=push", f"branch={branch}",
                             "status=completed", "per_page=2"), "completed CI run listing")
    runs = records(listing.get("workflow_runs"), "completed CI runs")
    total = listing.get("total_count")
    if type(total) is not int or total < 0 or len(runs) != min(2, total):
        raise ValueError("incomplete completed CI run listing")
    lines = ["## CI timing", ""]
    if not runs:
        return [*lines, "No completed CI push is available on the default branch."]
    observations = []
    gap = "No earlier completed CI push is available." if len(runs) == 1 else None
    seen = set()
    for index, run in enumerate(runs):
        try:
            run_id, attempt, sha = identity(run, "id")
            if (run_id in seen or run.get("path") not in (CI_WORKFLOW, f"{CI_WORKFLOW}@{branch}", f"{CI_WORKFLOW}@refs/heads/{branch}")
                    or run.get("status") != "completed" or not run.get("conclusion") or run.get("event") != "push" or run.get("head_branch") != branch
                    or any(document(run.get(key), key).get("full_name") != repository for key in ("repository", "head_repository"))):
                raise ValueError("CI metadata identifies another workflow, repository, event or branch")
            seen.add(run_id)
            url = f"{server}/{repository}/actions/runs/{run_id}/attempts/{attempt}"
            lines.append(f"{'Latest' if index == 0 else 'Previous'} [run {run_id}, attempt {attempt}]({url}) at `{sha}` ended with {summary_code(run['conclusion'])}.")
            observations.append(ci_observation(query, repository, run))
        except OBSERVATION_ERRORS as error:
            if index == 0:
                return [*lines, "", "Latest CI timing unavailable. " + summary_code(error)]
            gap = str(error)
    latest = observations[0]
    previous = observations[1] if len(observations) == 2 else None
    if previous is not None:
        gap = comparison_gap(latest, previous)
    return [*lines, "", *observation_lines(latest, previous, gap)]


def hosted_ci_summary():
    from functools import partial

    from ci_full_health import api

    try:
        branch, repository = os.environ["DEFAULT_BRANCH"], os.environ["GITHUB_REPOSITORY"]
        if (not branch or not branch.isprintable() or os.environ.get("GITHUB_EVENT_NAME") != "schedule" or os.environ.get("GITHUB_REF") != "refs/heads/" + branch
                or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)):
            raise ValueError("CI observation requires a schedule on the default branch")
        lines = observe_ci(partial(api, timeout=6), repository, branch, os.environ["GITHUB_SERVER_URL"])
    except OBSERVATION_ERRORS as error:
        lines = ["## CI timing", "", "CI timing unavailable. " + summary_code(error)]
    summary = "\n".join(lines) + "\n"
    print(summary, end="")
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        try:
            with Path(path).open("a", encoding="utf-8") as output:
                output.write(summary)
        except OSError as error:
            print("CI timing remains in the step log. " + summary_code(error), file=sys.stderr)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, epilog="""\
Use the REST run attempt and its attempts/N/jobs pages (gh api --paginate --slurp).
List all matrix job IDs and their direct dependencies in the needs file, for example
  {"run_id": 9, "run_attempt": 1, "head_sha": "<full SHA>", "needs": {"101": [], "102": [101]}}

Wall time ends at the last job completion. A retry uses run_started_at as its origin.
Admission ends at first job creation. Per-job wait runs from creation to start.
Runner minutes sum measured job execution, including concurrent jobs. Billing uses different rules.
The observed critical path follows the last job and its latest finishing dependencies.
Gate and bootstrap receipts have independent clocks and can come from cache.
Only exclusive_phases_s partitions the compiler wall interval. Unattributed time includes unmeasured work.
Quality log rows record inclusive case durations and raw command exit codes.
Compare two labeled --run reports from the same workflow, event and class with matching outcomes.
A cross-cache pair uses the same head SHA, job names and outcomes. Deltas are after minus before.
Pull request cache comparisons also need a hosted --gate-report from each attempt with matching tested SHA and plan digest.
""")
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--run", type=Path, help="saved Actions run or run-attempt REST response")
    sources.add_argument("--gate", type=Path, help="local ci-summary.json or - for stdin")
    sources.add_argument("--bootstrap", type=Path, help="bootstrap report.json, compiler build-timing.json, or - for stdin")
    sources.add_argument("--quality-log", type=Path, help="gate.log with QUALITY_TIMING records, or - for stdin")
    sources.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"), help="compare two saved run timing reports from the same class")
    sources.add_argument("--observe-ci", action="store_true", help="write a scheduled advisory summary of the last two completed CI pushes")
    parser.add_argument("--jobs", type=Path, help="REST jobs page or array of pages from the same attempt")
    parser.add_argument("--needs", type=Path, help="JSON with run_id, run_attempt, head_sha and needs keyed by job ID")
    parser.add_argument("--gate-report", type=Path, help="hosted ci-summary.json identifying the checked-out SHA and plan for this attempt")
    parser.add_argument("--change-class", help="caller-supplied run class such as docs, tools, std/runtime, compiler or bootstrap")
    parser.add_argument("--cache-state", choices=("warm", "cold", "mixed", "unknown"), help="caller-supplied run cache state")
    args = parser.parse_args(argv)
    if bool(args.run) != bool(args.jobs) or ((args.needs or args.gate_report) and not args.run):
        parser.error("--run and --jobs are required together; --needs and --gate-report apply to that attempt")
    if (args.change_class or args.cache_state) and not args.run:
        parser.error("--change-class and --cache-state label a GitHub run")
    if args.observe_ci:
        return hosted_ci_summary()
    try:
        if args.run:
            plan = document(load(args.needs), "needs file") if args.needs else None
            gate_report = load_object(args.gate_report) if args.gate_report else None
            result = github_timing(load(args.run), load(args.jobs), plan, gate_report)
            if args.change_class or args.cache_state:
                result["supplied_labels"] = {"change_class": args.change_class, "cache_state": args.cache_state}
        elif args.compare:
            result = compare_runs(load_object(args.compare[0]), load_object(args.compare[1]))
        elif args.gate:
            result = gate_timing(load(args.gate))
        elif args.bootstrap:
            result = bootstrap_timing(load(args.bootstrap))
        else:
            with (nullcontext(sys.stdin.buffer) if args.quality_log == Path("-") else args.quality_log.open("rb")) as lines:
                result = quality_timings(lines)
    except (KeyError, OSError, OverflowError, ValueError) as error:
        paths = ", ".join(str(path) for path in (args.run, args.jobs, args.needs, args.gate_report, args.gate, args.bootstrap, args.quality_log, *(args.compare or [])) if path)
        parser.exit(2, f"{parser.prog}: {paths}: {error}\n")
    print(json.dumps(result, indent=2, default=datetime.isoformat))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
