"""Measure and compare cold bootstraps on standard hosted Linux runners."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

import bootstrap_compiler as bootstrap
from bootstrap_historical import historical_phases, host_identity
from ci_plan import checked_commit, positive_id
from ci_results import read_result
from ci_timing_report import bootstrap_timing, document, records
from local_scheduler import cpu_capacity
from memory_watch import run_measured
import ouro_build
from repo_support import finite_number, hash_json, sha256_file, write_json_atomic

ROOT = Path(__file__).resolve().parents[1]
KIND = "ouro.bootstrap-worker-sample.v1"
SHA256 = re.compile(r"[a-f0-9]{64}")
WORKERS = (2, 4)


def linux_cpu_model() -> str:
    model = re.search(r"^model name\s*:\s*(.+)$", Path("/proc/cpuinfo").read_text(encoding="utf-8"), re.MULTILINE)
    if not model:
        raise ValueError("Linux CPU model is missing from /proc/cpuinfo")
    return model[1].strip()


def run(workers: int) -> None:
    if (os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.environ.get("RUNNER_OS") != "Linux" or sys.platform != "linux"):
        raise ValueError("a new sample requires a manual dispatch on hosted Linux")
    out = ROOT / "_build/bootstrap"
    path = out / "sample.json"
    timing = out / "build-timing.json"
    cfg = ouro_build.load_config(argparse.Namespace(jobs=workers, cache_enabled=False))
    _, effective, memory, reason = bootstrap.bootstrap_worker_plan(cfg.values, ouro_build)
    host = host_identity()
    if not host["image"] or not host["image_os"]:
        raise ValueError("the hosted runner image and version are required")
    sample = {"kind": KIND, "status": "incomplete", "workers": workers,
              "tested_sha": checked_commit(ROOT, os.environ["GITHUB_SHA"]), "run_id": positive_id(os.environ["GITHUB_RUN_ID"]),
              "run_attempt": positive_id(os.environ["GITHUB_RUN_ATTEMPT"]), "host": host, "arch": os.environ["RUNNER_ARCH"],
              "cpu_capacity": cpu_capacity(), "available_workers": effective, "memory_budget_mib": memory}
    write_json_atomic(path, sample)
    if effective != workers:
        raise ValueError(f"requested {workers} workers but this runner grants {effective}: {reason or 'CPU or parent allocation'}")
    sample["cpu_model"] = linux_cpu_model()
    command = [sys.executable, "scripts/ouro_build.py", "build", "--jobs", str(workers), "--no-cache", "--bootstrap-report", str(timing)]
    usage = run_measured(command, cwd=ROOT, label="cold-bootstrap", budget_kb=None, sample_interval_s=2)
    sample["resources"] = usage
    write_json_atomic(path, sample)
    if usage["returncode"] != 0:
        raise ValueError(f"cold bootstrap with {workers} workers exited {usage['returncode']}")
    binary = ROOT / "_build/c/ouro1"
    receipt = binary.with_name("ouro1.bootstrap.json")
    selected = bootstrap.current_inputs(ROOT, cfg, ouro_build)
    record = read_result(receipt)
    if (not bootstrap.installed_current(binary, receipt, selected, source_root=ROOT) or read_result(receipt) != record
            or host_identity() != host):
        raise ValueError("built compiler failed verification against this checkout")
    work = Path(record["work"])
    if work.parent != out or work.resolve() != work:
        raise ValueError("compiler receipt points outside this job's bootstrap directory")
    sample.update(status="verified", input_key=hash_json(selected), historical_key=bootstrap.historical_key(selected, workers, host=host),
                  phases=[*historical_phases(read_result(work / "inputs.json")), "p1", "p2"],
                  report_sha256=record["report_sha256"], timing_sha256=sha256_file(timing))
    measurement(out, workers, sample=sample)
    write_json_atomic(path, sample)


def measurement(directory: Path, workers: int, *, sample: dict | None = None) -> dict:
    if sample is None:
        sample = read_result(directory / "sample.json")
    reports = list(directory.glob("*/report.json"))
    timing_path = directory / "build-timing.json"
    if (sample.get("kind") != KIND or sample.get("status") != "verified" or len(reports) != 1
            or sha256_file(reports[0]) != sample["report_sha256"] or sha256_file(timing_path) != sample["timing_sha256"]):
        raise ValueError(f"{directory}: missing, unverified or changed bootstrap evidence")
    chain, invocation = read_result(reports[0]), read_result(timing_path)
    counts = [sample.get("workers"), sample.get("available_workers"), *(chain.get(key) for key in ("requested_workers", "workers", "peak_allocated_workers"))]
    if any(type(count) is not int or count != workers for count in counts):
        raise ValueError(f"{directory}: bootstrap did not allocate the requested {workers} workers")
    current_timing = document(invocation.get("current"), "current compiler timing")
    historical_timing = document(invocation.get("historical"), "historical compiler timing")
    if (chain.get("kind") != bootstrap.KIND or chain.get("pass") is not True or chain.get("changed_inputs") != []
            or chain.get("key") != sample["input_key"] or not SHA256.fullmatch(sample["input_key"])
            or not SHA256.fullmatch(sample["historical_key"]) or invocation.get("kind") != "ouro.compiler-build-timing.v1"
            or invocation.get("status") != "ok" or invocation.get("outer_cache_hit") is not False
            or current_timing.get("input_key") != chain["key"] or current_timing.get("binary_sha256") != chain["binary_sha256"]
            or not SHA256.fullmatch(chain["binary_sha256"]) or any(
                (part.get("cache"), part.get("reason"), part.get("source"))
                != ("miss", "cache_disabled", "bootstrap") for part in (current_timing, historical_timing))):
        raise ValueError(f"{directory}: expected a passing cold bootstrap with the recorded compiler inputs")
    phases = records(chain["phases"], "bootstrap phases")
    if ([stage["phase"] for stage in phases] != sample["phases"] or sample["phases"][-2:] != ["p1", "p2"]
            or any(stage.get("pass") is not True or stage.get("cache") == "hit" for stage in phases)):
        raise ValueError(f"{directory}: incomplete or restored bootstrap stages")
    probes = {"accept-" + Path(entry).stem: 0 for entry in bootstrap.ACCEPTANCE_ROOTS}
    probes.update({"abi-laws": 0, "behavior-good": 0, "behavior-bad": 1})
    actual = [(row["label"], row["status"], row["returncode"]) for row in records(phases[-1]["commands"], "P2 commands") if row["label"] in probes]
    if sorted(actual) != sorted((name, "ok", code) for name, code in probes.items()):
        raise ValueError(f"{directory}: incomplete P2 source, ABI or positive/negative behavior probes")
    generated = document(chain["complete_generated_c_comparison"], "generated C comparison")
    if (set(generated) != {"driver_u.c", "backend_u.c"} or any(not SHA256.fullmatch(row["p1_sha256"])
            or row["p1_sha256"] != row["p2_sha256"] for row in generated.values())):
        raise ValueError(f"{directory}: generated C differs between bootstrap stages")
    measured = bootstrap_timing(chain)
    elapsed_s = bootstrap_timing(invocation)["elapsed_s"]
    historical_span_s, current_span_s = measured["observed_prefix_span_s"], measured["observed_current_span_s"]
    usage = sample["resources"]
    peak_rss_kib = usage["measurement"]["proc_tree_peak_kb"]
    if (any(not finite_number(value) or value <= 0 for value in (elapsed_s, historical_span_s, current_span_s, peak_rss_kib))
            or usage["returncode"] != 0 or usage["measurement"]["terminated_for_budget"] is not False):
        raise ValueError(f"{directory}: incomplete timing or Linux process-tree memory evidence")
    return {"sample": sample, "generated": generated, "elapsed_s": elapsed_s, "prefix_s": historical_span_s,
            "current_s": current_span_s, "sampled_peak_tree_rss_mib": peak_rss_kib / 1024}


def compare(two: Path, four: Path) -> str:
    rows = [measurement(directory, count) for directory, count in zip((two, four), WORKERS, strict=True)]
    left, right = (row["sample"] for row in rows)
    for key in ("tested_sha", "run_id", "run_attempt", "input_key", "host", "arch", "cpu_capacity", "cpu_model", "phases"):
        if left[key] != right[key]:
            raise ValueError(f"bootstrap samples differ in {key}")
    host = document(left["host"], "runner image")
    if (not re.fullmatch(r"[a-f0-9]{40}", left["tested_sha"]) or not host.get("image") or not host.get("image_os")
            or not left["arch"] or not left["cpu_model"] or type(left["cpu_capacity"]) is not int or left["cpu_capacity"] < max(WORKERS)
            or left["historical_key"] == right["historical_key"] or rows[0]["generated"] != rows[1]["generated"]):
        raise ValueError("bootstrap samples lack comparable runner identity, worker-specific keys or matching generated C")
    run_id, attempt = positive_id(left["run_id"]), positive_id(left["run_attempt"])
    if os.environ.get("GITHUB_ACTIONS") == "true" and (left["tested_sha"], run_id, attempt) != (
            checked_commit(ROOT, os.environ["GITHUB_SHA"]), os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]):
        raise ValueError("bootstrap measurements must belong to this checkout and run attempt")
    lines = [f"Cold bootstrap for `{left['tested_sha']}` on {left['host']['image_os']} {left['host']['image']} (run {run_id}, attempt {attempt}).",
             "", "| Workers | Build wall (s) | Historical span (s) | P1/P2 span (s) | Sampled peak tree RSS (MiB) |",
             "|---:|---:|---:|---:|---:|"]
    for count, row in zip(WORKERS, rows, strict=True):
        lines.append(f"| {count} | {row['elapsed_s']:.2f} | {row['prefix_s']:.2f} | {row['current_s']:.2f} | {row['sampled_peak_tree_rss_mib']:.1f} |")
    two_worker, four_worker = rows
    wall = four_worker["elapsed_s"] - two_worker["elapsed_s"]
    historical = four_worker["prefix_s"] - two_worker["prefix_s"]
    current = four_worker["current_s"] - two_worker["current_s"]
    rss = four_worker["sampled_peak_tree_rss_mib"] - two_worker["sampled_peak_tree_rss_mib"]
    lines.append(f"| 4 minus 2 | {wall:+.2f} s ({wall / two_worker['elapsed_s']:+.1%}) | {historical:+.2f} | {current:+.2f} | {rss:+.1f} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("run").add_argument("workers", type=int, choices=WORKERS)
    comparison = actions.add_parser("compare")
    comparison.add_argument("two", type=Path)
    comparison.add_argument("four", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "run":
            run(args.workers)
        else:
            summary = compare(args.two, args.four)
            print(summary, end="")
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as target:
                    target.write(summary)
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"BOOTSTRAP_WORKERS: FAIL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
