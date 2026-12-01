#!/usr/bin/env python3
"""Record observations from the contract cases selected in a quality gate."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from repo_support import write_json_atomic


EXPECTED = {
    "lint": {"lsp-declarations-distinct": 0, "lsp-declarations-ambiguous": 1},
    "analyze-precision": {"contracts_bad": 1, "contracts_good": 0, "trust_bad": 1, "trust_good": 0},
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("suite", choices=EXPECTED)
    parser.add_argument("profile")
    parser.add_argument("--case")
    parser.add_argument("--status", choices=("passed", "failed"))
    parser.add_argument("--exit-code", type=int)
    parser.add_argument("--elapsed-ms", type=int)
    args = parser.parse_args(argv)
    expected = EXPECTED[args.suite]
    identity = {"kind": "ouro.quality-shadow.v1", "suite": args.suite,
                "profile": args.profile, "github_sha": os.environ.get("GITHUB_SHA")}
    try:
        if args.case is None:
            if any(value is not None for value in (args.status, args.exit_code, args.elapsed_ms)):
                parser.error("case information requires --case")
            cases = {name: {"status": "not_run", "expected_exit_code": code,
                            "actual_exit_code": None, "elapsed_ms": None} for name, code in expected.items()}
            report = {**identity, "status": "incomplete", "cases": cases}
        else:
            if (args.case not in expected or args.status is None or args.exit_code is None
                    or args.elapsed_ms is None or args.elapsed_ms < 0):
                parser.error("record requires a selected case, status, exit code and elapsed time")
            report = json.loads(args.report.read_text(encoding="utf-8"))
            cases = report["cases"]
            if (any(report.get(key) != value for key, value in identity.items()) or set(cases) != set(expected)
                    or any(row["expected_exit_code"] != expected[name] for name, row in cases.items())
                    or cases[args.case]["status"] != "not_run"):
                raise ValueError(f"inconsistent or repeated shadow observation for {args.case}")
            if args.status == "passed" and args.exit_code != expected[args.case]:
                raise ValueError(f"unexpected exit for passing case {args.case}: {args.exit_code}")
            cases[args.case].update(status=args.status, actual_exit_code=args.exit_code, elapsed_ms=args.elapsed_ms)
            states = {row["status"] for row in cases.values()}
            if "failed" in states:
                report["status"] = "failed"
            elif states == {"passed"}:
                report["status"] = "passed"
            else:
                report["status"] = "incomplete"
        write_json_atomic(args.report, report)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"QUALITY_SHADOW_FAIL {args.report}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
