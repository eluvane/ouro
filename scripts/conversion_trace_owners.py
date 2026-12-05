#!/usr/bin/env python3
"""Bind captured conversion owners to a verified native checker profile."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import conversion_phase_profile as phase
import conversion_trace as trace
import conversion_trace_compare as compare
from conversion_trace import integer, require
from repo_support import sha256_bytes

REPORT_KIND = "ouro.conversion-trace-owners.v1"
NATIVE_MODES = {"CheckExactCore": "exact", "CheckSourceCore": "source"}


def build_identity(build: dict) -> dict:
    require(build["entry"] == trace.ENTRY and build["capture_coverage"] == trace.COVERAGE_KIND,
            "build lacks the capture coverage capability")
    digests = {key: build[key] for key in compare.BUILD_DIGESTS if key != "replay_sha256"}
    images = build["binaries"]
    require(isinstance(images, dict) and set(images) == set(compare.IMAGE_FIELDS), "invalid checker images")
    binaries = {name: {key: image[key] for key in ("generated_sha256", "sha256")}
                for name, image in images.items()}
    require(all(trace.valid_digest(value) for value in digests.values())
            and all(trace.valid_digest(value) for image in binaries.values() for value in image.values())
            and binaries["baseline"]["sha256"] != binaries["instrumented"]["sha256"]
            and binaries["baseline"]["generated_sha256"] == digests["emitted_sha256"]
            and binaries["instrumented"]["generated_sha256"] != digests["emitted_sha256"],
            "invalid checker build digests")
    return {**digests, "binaries": binaries}


def verified_capture(path: Path, capture: dict, root: str) -> tuple[dict, dict, dict]:
    limits = capture["limits"]
    selection = tuple(limits[f"query_{field}"] for field in compare.SELECTION_FIELDS)
    require(all(integer(value, minimum, trace.MAX_ORDINAL)
                for value, minimum in zip(selection, (1, 1, 0), strict=True)), "invalid capture selection")
    logs = compare.verify_runs(path.parent, root, capture["runs"], capture["checker_exit"])
    raw = compare.local_path(path.parent, "trace.jsonl")
    summary = trace.analyze_trace(raw, expected_root=root)
    population = trace.verify_capture_coverage(compare.local_path(path.parent, trace.COVERAGE_FILE), selection, summary)
    summary["declaration_coverage"]["total_invocations"] = population["declarations"]
    compare.match(capture, {"trace": {"path": raw.name, **summary}, "population": population},
                  "capture report differs from the trace or the coverage sidecar")
    return summary, population, logs


def checked_log(path: Path, report: dict, root: str) -> dict:
    budget = report["limits"]["capture_bytes_per_run"]
    require(integer(budget, 1, phase.MAX_OUTPUT_MIB * 1024 * 1024), "invalid phase log byte budget")
    run = report["runs"]["check-profile"]
    image = report["build"]["binaries"]["instrumented"]["path"]
    require(isinstance(image, str) and bool(image) and run["argv"] == [image, root]
            and run["environment"] == {phase.CHECK_PROFILE_ENV: "1"}
            and run["memory_enforced"] is True and run["descendants_enforced"] is True
            and run["output_truncated"] is False, "invalid check-profile run")
    result = {key: run[key] for key in ("status", "returncode", "output_truncated")}
    for stream in ("stdout", "stderr"):
        record = run[stream]
        name = f"check-profile.{stream}"
        require(record["path"] == name and integer(record["bytes"], 0, budget), f"invalid log record ({name})")
        data = compare.read_bounded(compare.local_path(path.parent, name), record["bytes"])
        require(len(data) == record["bytes"] and sha256_bytes(data) == record["sha256"],
                f"log differs from the phase report ({name})")
        budget -= len(data)
        result[stream] = data
    return result


def bind(capture_path: Path, phase_path: Path) -> dict:
    capture_path = capture_path.resolve(strict=True)
    phase_path = phase_path.resolve(strict=True)
    capture = compare.read_object(capture_path, compare.MAX_MANIFEST_BYTES)
    profile = compare.read_object(phase_path)
    compare.match(capture, {"kind": trace.REPORT_KIND, "status": "complete"}, "capture report is incomplete")
    compare.match(profile, {"kind": phase.REPORT_KIND, "status": "complete"}, "phase report is incomplete")
    root = capture["root"]
    code = capture["checker_exit"]
    require(isinstance(root, str) and root.endswith(".ouro") and trace.canonical_source_path(root) and integer(code, 0, 1),
            "invalid capture root or checker exit")
    closure = capture["source_closure"]
    files = compare.checked_closure(root, closure)
    checker = {"returncode": code, "verdict": "accepted" if code == 0 else "rejected"}
    compare.match(profile, {"root": root, "source_closure": closure}, "phase root or source closure differs from capture")
    compare.match(profile["checker"], checker, "phase checker verdict differs from capture")
    identity = build_identity(capture["build"])
    require(build_identity(profile["build"]) == identity, "phase checker build differs from capture")

    summary, population, capture_logs = verified_capture(capture_path, capture, root)
    native = checked_log(phase_path, profile, root)
    pending = {owner["ordinal"]: owner for owner in summary["declarations"]}
    joined = []

    def observe(interval: dict) -> None:
        ordinal = interval["ordinal"]
        owner = pending.pop(ordinal, None)
        if owner is None:
            return
        require(owner["name_id"] == interval["name_id"] and NATIVE_MODES[owner["mode"]] == interval["mode"],
                f"capture owner differs from the native declaration at ordinal {ordinal}")
        # The profile omits source slots. With one source unit, every source declaration belongs to it.
        source_unit = root if len(files) == 1 and interval["mode"] == "source" else None
        joined.append({
            **owner, "name": None if interval["name"] == "<unknown>" else interval["name"],
            "source_unit": source_unit, "source_unit_evidence": "single-source-closure" if source_unit else None,
            "check": {field: interval[field] for field in ("fuel", "result", "elapsed_ns", "allocated_bytes")},
        })

    diagnostic, native_profile = phase.native_check_profile(native["stderr"], on_declaration=observe)
    native_code, _, stderr = phase.check_verdict("check-profile", root, native, diagnostic)
    require(native_code == code and sha256_bytes(stderr) == capture_logs["stderr_sha256"],
            "native checker verdict or diagnostics differ from capture")
    compare.match(profile, {"native_check_profile": native_profile}, "native profile summary differs from the full log")
    checked = native_profile["declarations"]["checked"]
    require(checked == population["declarations"], "native declaration count differs from the capture population")
    require(not pending, "capture owner is missing from the native profile")
    return {
        "kind": REPORT_KIND, "status": "verified", "root": root, "checker": checker,
        "source_closure": closure,
        "evidence": {"build": identity, "trace_sha256": summary["trace_sha256"],
                     "check_profile_stderr_sha256": profile["runs"]["check-profile"]["stderr"]["sha256"]},
        "queries": {"population": population["queries"], "recorded": summary["query_count"],
                    "selection": {field: population[field] for field in compare.SELECTION_FIELDS}},
        "unowned": summary["unowned"], "declaration_coverage": summary["declaration_coverage"],
        "declarations": joined,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True, help="complete capture report.json with coverage")
    parser.add_argument("--phase", type=Path, required=True, help="complete phase report.json with --check-profile")
    parser.add_argument("--out", type=Path, required=True, help="new JSON report file")
    args = parser.parse_args(argv)
    try:
        report = bind(args.capture, args.phase)
        data = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(data)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        print(f"conversion owner binding failed ({args.capture}, {args.phase}): {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
