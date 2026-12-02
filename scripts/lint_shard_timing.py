#!/usr/bin/env python3
"""Compare four production lint groups using measured native subshards."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from math import fsum
from pathlib import Path, PurePosixPath

from ci_gate import LINT_PRODUCTION_SHARDS
from ci_plan import json_object
from ci_results import REPORT_KIND, passed_gate
from compiler_shards import SHARD_MEMORY_MIB
from repo_support import finite_number, sha256_bytes


@dataclass(frozen=True)
class LintWorker:
    parent: int
    part: int
    parts: int
    elapsed_us: int
    peak_rss_mib: float


def measured_groups(report: dict) -> list[list[LintWorker]]:
    if (report.get("kind") != REPORT_KIND or report.get("profile") not in ("manual", "nightly")
            or report.get("group") not in ("lint-production", "lint", "all") or report.get("pass") is not True
            or report.get("not_run") != [] or report.get("blocking_failures") != []):
        raise ValueError("expected one completed local CI summary covering all four production lint shards")
    names = [f"lint-production-{i}" for i in range(1, LINT_PRODUCTION_SHARDS + 1)]
    gates = report.get("gates")
    if not isinstance(gates, list) or not all(isinstance(gate, dict) for gate in gates):
        raise ValueError("missing CI gate rows")
    production = [gate for gate in gates if isinstance(gate.get("name"), str) and gate["name"].startswith("lint-production-")]
    if ([gate["name"] for gate in production] != names
            or (report["group"] == "lint-production" and len(gates) != len(names))):
        raise ValueError("production lint gate inventory is incomplete, duplicated or out of order")

    groups = []
    checkout_parent = None
    for parent, gate in enumerate(production, 1):
        name = gate["name"]
        command = ["sh", "scripts/lint_suite.sh", "--phase=production", f"--shard={parent}/{LINT_PRODUCTION_SHARDS}"]
        rows = gate.get("lint_workers")
        workspace = gate.get("workspace")
        if (not passed_gate(gate) or gate.get("command") != command or gate.get("lint_workers_not_run") != []
                or not isinstance(rows, list) or not 1 <= len(rows) <= 128 or not isinstance(workspace, str)
                or not workspace or (groups and len(rows) != len(groups[0]))):
            raise ValueError(f"{name}: missing, failed or inconsistent native lint worker partition")
        parent_dir = PurePosixPath(workspace).parent
        if checkout_parent is not None and parent_dir != checkout_parent:
            raise ValueError(f"{name}: lint shard belongs to a different frozen CI checkout")
        checkout_parent = parent_dir
        workers = []
        for part, row in enumerate(rows, 1):
            worker = f"{name}-worker-{part}"
            if (not isinstance(row, dict) or not passed_gate(row) or row.get("name") != worker
                    or row.get("lint_subshard") != f"{part}/{len(rows)}" or row.get("command") != command
                    or row.get("workspace") != workspace or type(row.get("jobs")) is not int or row["jobs"] != 1
                    or type(row.get("memory_mib")) is not int or row["memory_mib"] != SHARD_MEMORY_MIB):
                raise ValueError(f"{worker}: missing native selector, passing verdict or worker allocation")
            start, finish, peak = row.get("started_s"), row.get("finished_s"), row.get("sampled_peak_rss_mib")
            if not finite_number(start) or not finite_number(finish) or finish <= start:
                raise ValueError(f"{worker}: missing or invalid process interval")
            if not finite_number(peak) or not 0 < peak <= SHARD_MEMORY_MIB:
                raise ValueError(f"{worker}: missing process-tree RSS sample or peak above the worker reservation")
            elapsed_us = round((finish - start) * 1_000_000)
            if elapsed_us < 1:
                raise ValueError(f"{worker}: process interval is below the reporting precision")
            workers.append(LintWorker(parent, part, len(rows), elapsed_us, peak))
        groups.append(workers)
    return groups


def layout(groups: list[list[LintWorker]]) -> dict:
    rows = []
    for index, workers in enumerate(groups, 1):
        selectors = sorted(workers, key=lambda worker: (worker.parent, worker.part))
        rows.append({"gate": f"lint-production-{index}",
                     "worker_us": sum(worker.elapsed_us for worker in workers),
                     "sampled_peak_rss_mib": max(worker.peak_rss_mib for worker in workers),
                     "native_selections": [{"shard": f"{worker.parent}/{LINT_PRODUCTION_SHARDS}",
                                            "subshard": f"{worker.part}/{worker.parts}"} for worker in selectors]})
    return {"max_group_worker_us": max(row["worker_us"] for row in rows),
            "sum_group_peak_rss_mib": fsum(row["sampled_peak_rss_mib"] for row in rows), "groups": rows}


def compare_lint_shards(report: dict) -> dict:
    current = measured_groups(report)
    proposed: list[list[LintWorker]] = [[] for _ in current]
    loads = [0] * len(current)
    peaks = [0.0] * len(current)
    workers = sorted((worker for group in current for worker in group),
                     key=lambda worker: (-worker.elapsed_us, -worker.peak_rss_mib, worker.parent, worker.part))
    for worker in workers:
        available = (i for i, group in enumerate(proposed) if len(group) < len(current[i]))
        target = min(available, key=lambda i, worker=worker: (loads[i], max(0, worker.peak_rss_mib - peaks[i]), i))
        proposed[target].append(worker)
        loads[target] += worker.elapsed_us
        peaks[target] = max(peaks[target], worker.peak_rss_mib)
    registered, balanced = layout(current), layout(proposed)
    # Each group runs its selected workers in sequence. Concurrent groups can each reach their largest worker peak.
    if (balanced["max_group_worker_us"] >= registered["max_group_worker_us"]
            or balanced["sum_group_peak_rss_mib"] > registered["sum_group_peak_rss_mib"]):
        balanced = registered
    return {"kind": "ouro.lint-shard-work-model.v1", "worker_count": len(workers),
            "worker_memory_mib": SHARD_MEMORY_MIB, "registered": registered, "proposed": balanced}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path, help="ci-summary.json from one local production lint run")
    args = parser.parse_args()
    try:
        data = args.summary.read_bytes()
        result = compare_lint_shards(json_object(data.decode("utf-8")))
    except (OSError, ValueError, OverflowError) as exc:
        parser.exit(2, f"{args.summary}: {exc}\n")
    print(json.dumps({**result, "summary_sha256": sha256_bytes(data)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
