#!/usr/bin/env python3
"""Record observations from the contract cases selected in a quality gate."""
from __future__ import annotations

import argparse
import json
import os
import sys
from functools import cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from repo_support import write_json_atomic

if TYPE_CHECKING:
    from collections.abc import Iterable

REPORT_KIND = "ouro.quality-shadow.v1"
EXPECTED = {
    "lint": {"lsp-declarations-distinct": 0, "lsp-declarations-ambiguous": 1,
             "pure-parse-match": 0, "pure-parse-nat-discard": 1, "unresolved-callee": 1},
}
ANALYZER_MODULES = {
    name: (name,) for name in (
        "absint", "api_surface", "architecture", "capability", "cfg", "contracts", "dataflow", "deadcode",
        "duplication", "effects", "errors", "format", "naming", "perf", "property", "semantic", "simplify",
        "suppressions", "symexec", "taint", "trust",
    )
}
ANALYZER_MODULES.update(extract=("extract_leak",), match=("match_cover",), metrics=("complexity", "bounds", "minimal"))
EXTRA_CASES = {
    "architecture": {"grouped_imports_bad": 1},
    "deadcode": {"deadcode_ctor_bad": 1, "deadcode_ctor_good": 0, "deadcode_branch_bad": 1,
                 "deadcode_patterns_good": 0, "deadcode_module_bad": 1},
    "effects": {"runtime_effects_bad": 1, "runtime_effects_good": 0},
    "capability": {"runtime_capability_bad": 1, "runtime_capability_good": 0},
    "taint": {"runtime_taint_bad": 1, "runtime_taint_good": 0},
    "perf": {"repeated_match_call_requires_audit": 0},
}
ANALYZER_CORES = (
    "absint", "lint", "format_fix", "host", "style", "kernel_mirror", "frontend_helpers",
    "deadcode_patterns", "architecture", "imports", "bounded_report",
)


def analyzer_cases(families: Iterable[str], cores: Iterable[str] = ()) -> dict[str, int]:
    selected = set(families) | {"contracts", "trust"}
    unknown = selected - ANALYZER_MODULES.keys() - {"all"}
    if unknown:
        raise ValueError(f"unknown analyzer contract families: {', '.join(sorted(unknown))}")
    selected_cores = set(cores)
    if extra := selected_cores.difference(ANALYZER_CORES):
        raise ValueError(f"unknown analyzer precision cores: {', '.join(sorted(extra))}")
    expected = {"facts_dump_ok": 0, "native_incomplete_facts": 1}
    expected.update(("precision_run_" + core, 0) for core in sorted(selected_cores))
    for family in sorted(ANALYZER_MODULES if "all" in selected else selected):
        expected.update({family + "_bad": 1, family + "_good": 0})
        expected.update(EXTRA_CASES.get(family, {}))
    return expected


def analyzer_contract_cores(paths: Iterable[str]) -> tuple[str, ...]:
    root = Path(__file__).resolve().parents[1]
    selected: set[str] = set()
    for raw in paths:
        path = PurePosixPath(raw)
        if path.parts[:3] != ("tests", "analyze", "precision") or path.suffix != ".ouro":
            continue
        if len(path.parts) != 4 or path.stem not in (*ANALYZER_CORES, "assertions"):
            raise ValueError(f"unregistered analyzer precision core: {raw}")
        source = root / path
        if source.resolve() != source or not source.is_file():
            raise ValueError(f"missing or unsafe analyzer precision core: {raw}")
        selected.update(ANALYZER_CORES if path.stem == "assertions" else (path.stem,))
    return tuple(sorted(selected))


def verify_analyzer_core_inventory(directory: Path) -> None:
    expected = {*ANALYZER_CORES, "assertions"}
    actual = set()
    for source in directory.rglob("*.ouro"):
        if not source.is_file() or source.resolve() != source:
            raise ValueError(f"unsafe analyzer precision core: {source}")
        actual.add(source.relative_to(directory).with_suffix("").as_posix())
    if expected != actual:
        raise ValueError(f"analyzer precision inventory differs: missing={sorted(expected - actual)}, "
                         f"unregistered={sorted(actual - expected)}")


def analyzer_contract_families(paths: Iterable[str]) -> tuple[str, ...]:
    families: set[str] = set()
    modules: set[str] = set()
    for raw in paths:
        path = PurePosixPath(raw)
        if path.parts[:2] == ("tools", "analyze"):
            modules.add(raw)
        elif path.parts[:2] == ("tests", "analyze"):
            if raw == "tests/analyze/api_surface.tsv":
                families.add("api_surface")
                continue
            if len(path.parts) != 4:
                return ("all",)
            case = path.stem if path.parent.name == "golden" else path.parent.name
            owners = {family for family in ANALYZER_MODULES if case in (family + "_good", family + "_bad")
                      or case in EXTRA_CASES.get(family, {})}
            if case in {"deadcode_bad_ctor", "deadcode_good_ctor", "deadcode_bad_branch",
                        "deadcode_bad_module", "deadcode_good_patterns"}:
                owners.add("deadcode")
            elif case == "runtime_capability_bad":
                owners.update(("capability", "effects"))
            elif case == "runtime_wrappers_good":
                owners.update(("capability", "effects", "taint"))
            if not owners:
                return ("all",)
            families.update(owners)
        elif raw in {"scripts/analyze_precision_suite.sh", "scripts/analyze_bounded.py", "scripts/analyze_core_checks.py",
                     "scripts/quality_shadow.py", "scripts/quality_timing.sh"}:
            return ("all",)
    if modules:
        from selfhost_module_cache import cached_import_parser, collect_units

        roots = {f"tools/analyze/{module}.ouro" for entries in ANALYZER_MODULES.values() for module in entries}
        if not modules <= roots:
            return ("all",)
        root = Path(__file__).resolve().parents[1]
        parse = cached_import_parser()

        @cache
        def analyzer_imports(unit: str) -> list[str]:
            source = root / unit
            if source.resolve() != source:
                raise ValueError(f"unsafe analyzer module: {unit}")
            return [dep for dep in parse(source.read_bytes(), unit) if dep.startswith("tools/analyze/")]

        matched: set[str] = set()
        try:
            for family, entries in ANALYZER_MODULES.items():
                for entry in entries:
                    hits = modules.intersection(collect_units(f"tools/analyze/{entry}.ouro", imports=analyzer_imports))
                    if hits:
                        matched.update(hits)
                        families.add(family)
        except (OSError, RuntimeError, SystemExit, TypeError, ValueError):
            return ("all",)
        if matched != modules:
            return ("all",)
    return tuple(sorted(families))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    families = os.environ.get("OURO_CI_ANALYZE_FAMILIES", "").split()
    cores = os.environ.get("OURO_CI_ANALYZE_CORES", "").split()
    if argv in (["--analyzer-cases"], ["--all-analyzer-cases"], ["--check-analyzer-cores"]):
        try:
            if argv != ["--analyzer-cases"]:
                verify_analyzer_core_inventory(Path(__file__).resolve().parents[1] / "tests/analyze/precision")
            if argv == ["--all-analyzer-cases"]:
                print(" ".join(analyzer_cases(["all"], ANALYZER_CORES)))
            elif argv == ["--analyzer-cases"]:
                print(" ".join(analyzer_cases(families, cores)))
        except ValueError as error:
            print(f"ANALYZE_SUITE_FAIL {error}", file=sys.stderr)
            return 2
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("suite", choices=(*EXPECTED, "analyze-precision"))
    parser.add_argument("profile")
    parser.add_argument("--case")
    parser.add_argument("--status", choices=("passed", "failed"))
    parser.add_argument("--exit-code", type=int)
    parser.add_argument("--elapsed-ms", type=int)
    args = parser.parse_args(argv)
    identity = {"kind": REPORT_KIND, "suite": args.suite,
                "profile": args.profile, "github_sha": os.environ.get("GITHUB_SHA")}
    try:
        expected = analyzer_cases(families, cores) if args.suite == "analyze-precision" else EXPECTED[args.suite]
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
