#!/usr/bin/env python3
"""Shed, the semantic lint adapter for Ouro source.

Production scans without report/query flags exec `ouro-lint --family semantic`
under the existing 3072 MiB `run_limited` cap. JSON/SARIF, `--print-files`,
`--list-rules`, `--validate-rules`, and fixture `--warn-only` still launch
`ouro-clippy-grade-firewall` directly. The 7200s timeout is a host safety
envelope, not a substitute for making the worker faster.
"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Optional, Sequence

from repo_support import write_json_atomic
from syntax_quality_fix import native_report_fields

ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_SCOPES = ["std", "compiler", "tools/analyze", "tools", "samples"]
_VALUE_FLAGS = {"--scope", "--profile", "--source-root", "--report", "--sarif"}
_SWITCHES = {"--lint-companion", "--list-rules", "--validate-rules", "--print-files", "--include-fixtures", "--warn-only"}
_REPORT_KIND = "ouro.clippy-grade-firewall-report.v1"


@dataclass(frozen=True)
class ScanPlan:
    files: list[str]
    scopes: list[str]
    source_root: str
    profile: str
    warn_only: bool
    rule_count: int
    family_count: int


def _native_env() -> dict[str, str]:
    env = dict(os.environ)
    env["OURO_ROOT"] = ROOT.as_posix()
    env["OURO_REPRODUCIBLE"] = "1"
    return env


def _int_env(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    value = int(raw)
    if value < minimum or value > maximum:
        raise ValueError(f"{name} must be in {minimum}..{maximum}")
    return value


def _options(argv: Sequence[str]) -> list[tuple[str, str | None]]:
    options = []
    words = iter(argv)
    for word in words:
        flag, equal, value = word.partition("=")
        if flag in _SWITCHES and not equal:
            options.append((flag, None))
        elif flag in _VALUE_FLAGS:
            if not equal:
                value = next(words, "")
            if not value:
                raise ValueError(f"{flag} needs a value")
            options.append((flag, value))
        else:
            raise ValueError(f"unknown Shed option {word!r}")
    return options


def _argv(options: list[tuple[str, str | None]]) -> list[str]:
    return [word for flag, value in options for word in ([flag] if value is None else [flag, value])]


def _process_exit(result) -> int:
    if result.status == "ok" and result.returncode is not None:
        return int(result.returncode)
    sys.stderr.write(f"CLIPPY_GRADE_FIREWALL: FAIL process {result.status} exit={result.returncode}\n")
    return int(result.returncode or 1)


def _scan_plan(executable: Path, args: list[str], options: list[tuple[str, str | None]], *, timeout_s: float,
               memory_mb: int) -> ScanPlan:
    result = _run_native(executable, ["--inventory-files", *args], timeout_s=timeout_s, memory_mb=memory_mb)
    if not result.ok or result.stderr:
        raise ValueError(f"native inventory {result.status} exit={result.returncode}: {result.stderr.strip()}")
    data = json.loads(result.stdout, object_pairs_hook=native_report_fields)
    scopes = [value for key, value in options if key == "--scope"] or _DEFAULT_SCOPES
    values = dict(options)
    profile = values.get("--profile", "project")
    warn_only = "--warn-only" in values
    if (not isinstance(data, dict) or data.get("kind") != "ouro.shed-inputs.v1" or data.get("scopes") != scopes
            or data.get("profile") != profile or data.get("warn_only") is not warn_only
            or not isinstance(data.get("source_root"), str) or not data["source_root"]):
        raise ValueError("native inventory differs from the requested scan")
    source_root = (ROOT / values.get("--source-root", ".")).resolve(strict=True)
    if (not source_root.is_relative_to(ROOT) or not source_root.is_dir()
            or (ROOT / data["source_root"]).resolve(strict=True) != source_root):
        raise ValueError("native inventory source root differs from the requested root")
    if (any(type(data.get(k)) is not int or data[k] <= 0 for k in ("rule_count", "family_count"))
            or data["family_count"] > data["rule_count"]):
        raise ValueError("native inventory has invalid rule or family counts")
    files = data.get("files")
    if (not isinstance(files, list) or not files or any(not isinstance(p, str) for p in files)
            or files != sorted(set(files))):
        raise ValueError("native inventory has missing, duplicated or unordered files")
    requested = [(ROOT / scope).resolve(strict=True) for scope in scopes]
    assigned = set(files)
    for path in requested:
        if path.is_file() and (not path.is_relative_to(source_root)
                or ("--include-fixtures" in values and path.suffix == ".ouro"
                    and path.relative_to(ROOT).as_posix() not in assigned)):
            raise ValueError(f"requested file is outside or absent from the native inventory: {path}")
    for name in files:
        path = (ROOT / name).resolve(strict=True)
        if (not path.is_relative_to(source_root) or name != path.relative_to(ROOT).as_posix()
                or not path.is_file() or path.suffix != ".ouro"
                or not any(path.is_relative_to(scope) for scope in requested)):
            raise ValueError(f"unexpected file in native inventory: {name}")
    return ScanPlan(files, scopes, data["source_root"], profile, warn_only, data["rule_count"], data["family_count"])


def _findings(report: dict, chunk: list[str]) -> tuple[list[dict], list[str]]:
    findings = report.get("findings")
    issues = report.get("validation_issues")
    if not isinstance(findings, list) or not isinstance(issues, list) or not all(isinstance(s, str) for s in issues):
        raise ValueError("invalid findings or validation issues")
    paths = set(chunk)
    levels = {"allow", "info", "warn", "deny", "fatal"}
    fields = ("family", "fix", "message", "path", "rule_id", "title", "witness", "severity")
    for row in findings:
        if (not isinstance(row, dict) or any(not isinstance(row.get(k), str) for k in fields)
                or row["path"] not in paths or row["severity"] not in levels
                or any(type(row.get(k)) is not int or row[k] < 1 for k in ("line", "column"))
                or "suppressed_by" not in row
                or (row["suppressed_by"] is not None and
                    (not isinstance(row["suppressed_by"], str) or not row["suppressed_by"]))):
            raise ValueError("invalid or unassigned finding in Shed report")
    return findings, issues


def _verdict(findings: list[dict], issues: list[str], warn_only: bool) -> tuple[int, int, bool, int]:
    visible = [row for row in findings if row["suppressed_by"] is None]
    blocking = sum(row["severity"] == "fatal" or (row["severity"] == "deny" and row["suppressed_by"] is None)
                   for row in findings)
    fatal = any(row["severity"] == "fatal" for row in findings)
    passed = not blocking and not issues
    return len(visible), blocking, passed, int(not passed and (not warn_only or fatal or bool(issues)))


def _sarif(findings: list[dict], source_root: str) -> dict:
    results = [{"ruleId": row["rule_id"], "level": "error" if row["severity"] in {"deny", "fatal"} else "warning",
                "message": {"text": row["message"] + " Fix: " + row["fix"]},
                "locations": [{"physicalLocation": {"artifactLocation": {"uri": row["path"]},
                                                    "region": {"startLine": row["line"], "startColumn": row["column"]}}}]}
               for row in findings if row["suppressed_by"] is None]
    return {"version": "2.1.0", "runs": [{"properties": {"sourceRoot": source_root}, "results": results,
                                          "tool": {"driver": {"name": "ouro-clippy-grade-firewall"}}}]}


def _checked_part(report: Path, sarif: Path, chunk: list[str], scopes: list[str],
                  result, plan: ScanPlan) -> tuple[list[dict], list[str]]:
    if result.status != "ok" or type(result.returncode) is not int or result.returncode not in {0, 1}:
        raise ValueError(f"Shed process {result.status} exit={result.returncode}")
    data = _load_json(report)
    if (data.get("kind") != _REPORT_KIND or data.get("profile") != plan.profile
            or data.get("source_root") != plan.source_root or data.get("warn_only") is not plan.warn_only
            or data.get("scopes") != scopes or data.get("files") != chunk):
        raise ValueError("Shed worker report differs from the assigned scan")
    findings, issues = _findings(data, chunk)
    total, blocking, passed, status = _verdict(findings, issues, plan.warn_only)
    counts = {"files_scanned": len(chunk), "family_count": plan.family_count, "rule_count": plan.rule_count,
              "diagnostics_total": total, "diagnostics_blocking": blocking}
    if (any(type(data.get(k)) is not int or data[k] != value for k, value in counts.items())
            or data.get("pass") is not passed or result.returncode != status):
        raise ValueError("Shed worker counts, verdict or exit status differ from its findings")
    observed = _load_json(sarif)
    if (observed != _sarif(findings, plan.source_root) or any(
            type(position) is not int for row in observed["runs"][0]["results"]
            for position in row["locations"][0]["physicalLocation"]["region"].values())):
        raise ValueError("Shed worker SARIF differs from its findings")
    return findings, issues


def _publish_results(plan: ScanPlan, report: Path, sarif: Path, findings: list[dict], issues: list[str]) -> int:
    findings.sort(key=lambda row: (row["path"], row["line"], row["column"], row["rule_id"]))
    total, blocked, passed, code = _verdict(findings, issues, plan.warn_only)
    data = {"kind": _REPORT_KIND, "diagnostics_blocking": blocked, "diagnostics_total": total,
            "family_count": plan.family_count, "findings": findings, "files_scanned": len(plan.files), "files": plan.files,
            "pass": passed, "profile": plan.profile, "rule_count": plan.rule_count, "scopes": plan.scopes,
            "source_root": plan.source_root, "validation_issues": issues, "warn_only": plan.warn_only}
    for row in findings:
        if row["suppressed_by"] is None:
            print(f"{row['path']}:{row['line']}:{row['column']}: {row['severity']}[{row['rule_id']}] "
                  f"{row['family']}/{row['title']}: {row['message']}\n  fix: {row['fix']}")
            if row["witness"]:
                print(f"  witness: {row['witness']}")
    write_json_atomic(sarif, _sarif(findings, plan.source_root))
    write_json_atomic(report, data)
    relative = report.relative_to(ROOT) if report.is_relative_to(ROOT) else report
    print(f"CLIPPY_GRADE_FIREWALL: {'PASS' if passed else 'FAIL'} profile={plan.profile} files={len(plan.files)} "
          f"blocking={blocked} rules={plan.rule_count} report={relative.as_posix()}", flush=True)
    return code


def _partition(files: list[str], jobs: int) -> list[list[str]]:
    count = min(len(files), jobs)
    width, extra = divmod(len(files), count)
    offsets = [i * width + min(i, extra) for i in range(count + 1)]
    return [files[start:stop] for start, stop in pairwise(offsets)]


def _run_native(executable: Path, argv: Sequence[str], *, timeout_s: float,
                memory_mb: int):
    from ourosmith.limits import run_limited

    return run_limited(
        [str(executable), *argv],
        cwd=ROOT, env=_native_env(), timeout_s=timeout_s, memory_mb=memory_mb,
    )


def _load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=native_report_fields)
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def _run_lint_semantic(argv: Sequence[str], *, timeout_s: float,
                       memory_mb: int) -> int:
    from ourosmith.host import prepare_entry
    from ourosmith.limits import run_limited

    options = _options(argv)
    scopes = [value for key, value in options if key == "--scope"]
    if not scopes:
        scopes = ["std", "compiler", "tools", "samples"]
    profile = dict(options).get("--profile", "project")
    lint = prepare_entry("tools/lint.ouro", "ouro-lint")
    semantic = _firewall_executable()
    env = _native_env()
    env["OURO_LINT_SEMANTIC_EXE"] = str(semantic)
    result = run_limited(
        [str(lint), "--deny", "--family", "semantic", "--profile", profile,
         *scopes],
        cwd=ROOT, env=env, timeout_s=timeout_s, memory_mb=memory_mb,
    )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    return _process_exit(result)


def _firewall_executable() -> Path:
    from argparse import Namespace
    from native_tool_build import verify_published_tool
    from ourosmith.host import binary, build_config, prepare_entry

    name = "ouro-clippy-grade-firewall"
    entry = "tools/clippy/main.ouro"
    directory = build_config().path("c_build_dir")
    compiler = Path(os.environ.get("OURO_BUILD_TOOL_COMPILER", directory / "ouro1"))
    try:
        path = binary(name, directory=directory)
        verify_published_tool(Namespace(entry=entry, output=directory / name, compiler=compiler, fuel=60000))
    except (OSError, ValueError, RuntimeError):
        return prepare_entry(entry, name)
    return path


def _run_report(executable: Path, options: list[tuple[str, str | None]], plan: ScanPlan, jobs: int,
                timeout_s: float, memory_mb: int) -> int:
    values = dict(options)
    report = ROOT / values.get("--report", "_build/quality/clippy-grade-firewall.json")
    sarif = ROOT / values.get("--sarif", "_build/quality/clippy-grade-firewall.sarif")
    if report.resolve() == sarif.resolve():
        raise ValueError("JSON and SARIF require separate output paths")
    base = _argv([(k, v) for k, v in options if k not in {"--scope", "--report", "--sarif"}])
    shards = _partition(plan.files, jobs)
    worker_scopes = [plan.scopes] if len(shards) == 1 else shards
    covered: set[str] = set()
    findings: list[dict] = []
    issues: list[str] = []
    failed = False
    with TemporaryDirectory(prefix="ouro-shed-") as directory:
        def run_shard(index: int, scopes: list[str]):
            part_report = Path(directory) / f"{index}.json"
            part_sarif = part_report.with_suffix(".sarif")
            args = [*base, *(word for path in scopes for word in ("--scope", path)),
                    "--report", str(part_report), "--sarif", str(part_sarif)]
            result = _run_native(executable, args, timeout_s=timeout_s, memory_mb=memory_mb)
            return result, part_report, part_sarif

        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            futures = [pool.submit(run_shard, index, scopes) for index, scopes in enumerate(worker_scopes)]
            for index, (chunk, future) in enumerate(zip(shards, futures, strict=True)):
                try:
                    result, part_report, part_sarif = future.result()
                    sys.stderr.write(result.stderr)
                    if result.returncode not in {0, 1} or result.status != "ok":
                        sys.stdout.write(result.stdout)
                    rows, problems = _checked_part(part_report, part_sarif, chunk, worker_scopes[index], result, plan)
                    if len(chunk) != len(set(chunk)) or not covered.isdisjoint(chunk):
                        raise ValueError("duplicate assignment")
                    covered.update(chunk)
                    findings.extend(rows)
                    issues.extend(problems)
                except (OSError, ValueError) as exc:
                    print(f"CLIPPY_GRADE_FIREWALL: FAIL shard {index}: {exc}", file=sys.stderr)
                    failed = True
    if failed:
        return 1
    if covered != set(plan.files):
        raise ValueError("completed Shed workers do not cover the requested inventory")
    return _publish_results(plan, report, sarif, findings, issues)


def _dispatch(argv: list[str]) -> int:
    from local_scheduler import MEMORY_ENV, available_memory_mib, bounded_jobs

    options = _options(argv)
    raw = _argv(options)
    flags = dict(options)
    timeout_s = _int_env("OURO_CLIPPY_TIMEOUT_S", 7200, minimum=1, maximum=86400)
    memory_mb = _int_env("OURO_CLIPPY_MEMORY_MB", 3072, minimum=512, maximum=12288)
    jobs = bounded_jobs(_int_env("OURO_CLIPPY_JOBS", 2, minimum=1, maximum=4))
    if MEMORY_ENV in os.environ:
        jobs = min(jobs, max(1, available_memory_mib() // memory_mb))
    if flags.keys() <= {"--profile", "--scope"}:
        return _run_lint_semantic(raw, timeout_s=timeout_s, memory_mb=memory_mb)
    executable = _firewall_executable()
    if flags.keys() & {"--list-rules", "--validate-rules", "--lint-companion"}:
        if "--print-files" in flags:
            raise ValueError("--print-files requires a scan scope")
        result = _run_native(executable, raw, timeout_s=timeout_s, memory_mb=memory_mb)
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        return _process_exit(result)
    args = _argv([(k, v) for k, v in options if k != "--print-files"])
    plan = _scan_plan(executable, args, options, timeout_s=timeout_s, memory_mb=memory_mb)
    if "--print-files" in flags:
        print("\n".join(plan.files))
        return 0
    return _run_report(executable, options, plan, jobs, timeout_s, memory_mb)


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        return _dispatch(list(sys.argv[1:] if argv is None else argv))
    except (OSError, ValueError) as exc:
        print(f"CLIPPY_GRADE_FIREWALL: FAIL {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
