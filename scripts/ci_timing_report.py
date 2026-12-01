#!/usr/bin/env python3
"""Summarize saved GitHub job timestamps and Ouro timing reports offline."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import nullcontext
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
import re
import sys

from repo_support import finite_number, parse_json_value, read_json_value


QUALITY_TIMING = re.compile(rb"QUALITY_TIMING suite=(\S+) phase=(prepare|run) case=(\S+) rc=(-?[0-9]+) elapsed_ms=([0-9]+)")


def load(path):
    value, error = parse_json_value(sys.stdin.read()) if path == Path("-") else read_json_value(path)
    if error is not None:
        raise ValueError(f"{path}: {error}")
    return value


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
            jobs[job_id] = {"id": job_id, **row, "created_at": created,
                            "wait_s": seconds_between(created, row["started_at"]),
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


def github_timing(run, pages, plan=None):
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
    return {"kind": "ouro.ci-timing.v1", "run_id": run_id, "run_attempt": attempt, "head_sha": sha,
            "status": run.get("status"), "conclusion": run.get("conclusion"), "wall_origin": origin_field, "wall_from": origin,
            "admission_s": admission, "wall_s": wall, "runner_minutes": minutes, "critical_path": path,
            "total_count": total, "job_conclusions": dict(sorted(Counter(row["conclusion"] or "unavailable" for row in jobs.values()).items())),
            "jobs": [jobs[key] for key in sorted(jobs)], "diagnostics": notes}


def duration(row, field):
    value = row.get(field)
    if value is not None and not finite_number(value):
        raise ValueError(f"{field}: expected nonnegative finite seconds or milliseconds")
    return value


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
    if report.get("kind", "ouro.ci-gate-report.v1") != "ouro.ci-gate-report.v1":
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
        return result
    if report.get("kind") != "ouro.current-c-bootstrap.v1":
        raise ValueError("expected a current C bootstrap report.json or compiler build-timing.json")
    # Restored receipts can contain command clocks from another build. Only the top-level phases use this clock.
    phases = [{"phase": row["phase"], "reported_pass": row.get("pass"), "cache": row.get("cache"),
               **window(records(row["commands"], "phase commands"))} for row in records(report["phases"], "phases")]
    prefix = [row for row in phases if row["phase"] not in ("p1", "p2") and row["cache"] != "hit"]
    current = [row for row in phases if row["phase"] in ("p1", "p2")]
    return {"source": "bootstrap report", "bootstrap_key": report.get("key"),
            "reported_pass": report.get("pass"), "failure": report.get("failure"),
            "workers": report.get("workers"), "elapsed_s": duration(report, "elapsed_s"), "phases": phases,
            "observed_prefix_span_s": window(prefix)["span_s"], "observed_current_span_s": window(current)["span_s"]}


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
Quality log rows record inclusive case durations and raw command exit codes.
""")
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--run", type=Path, help="saved Actions run or run-attempt REST response")
    sources.add_argument("--gate", type=Path, help="local ci-summary.json or - for stdin")
    sources.add_argument("--bootstrap", type=Path, help="bootstrap report.json, compiler build-timing.json, or - for stdin")
    sources.add_argument("--quality-log", type=Path, help="gate.log with QUALITY_TIMING records, or - for stdin")
    parser.add_argument("--jobs", type=Path, help="REST jobs page or array of pages from the same attempt")
    parser.add_argument("--needs", type=Path, help="JSON with run_id, run_attempt, head_sha and needs keyed by job ID")
    parser.add_argument("--change-class", help="caller-supplied run class such as docs, tools, std/runtime, compiler or bootstrap")
    parser.add_argument("--cache-state", choices=("warm", "cold", "mixed", "unknown"), help="caller-supplied run cache state")
    args = parser.parse_args(argv)
    if bool(args.run) != bool(args.jobs) or (args.needs and not args.run):
        parser.error("--run and --jobs are required together; --needs applies to that attempt")
    if (args.change_class or args.cache_state) and not args.run:
        parser.error("--change-class and --cache-state label a GitHub run")
    try:
        if args.run:
            plan = document(load(args.needs), "needs file") if args.needs else None
            result = github_timing(load(args.run), load(args.jobs), plan)
            if args.change_class or args.cache_state:
                result["supplied_labels"] = {"change_class": args.change_class, "cache_state": args.cache_state}
        elif args.gate:
            result = gate_timing(load(args.gate))
        elif args.bootstrap:
            result = bootstrap_timing(load(args.bootstrap))
        else:
            with (nullcontext(sys.stdin.buffer) if args.quality_log == Path("-") else args.quality_log.open("rb")) as lines:
                result = quality_timings(lines)
    except (KeyError, OSError, OverflowError, ValueError) as error:
        paths = ", ".join(str(path) for path in (args.run, args.jobs, args.needs, args.gate, args.bootstrap, args.quality_log) if path)
        parser.exit(2, f"{parser.prog}: {paths}: {error}\n")
    print(json.dumps(result, indent=2, default=datetime.isoformat))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
