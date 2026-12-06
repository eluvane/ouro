#!/usr/bin/env python3
"""Offline, bounded orchestration of existing redundant-work analyzers."""
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import math
import os
import shutil
import stat
import sys
import time
import tokenize
from pathlib import Path

from redundant_work_report import normalize_findings, summary, write_reports
from redundant_work_support import run_bounded


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()
KIND = "ouro.redundant-work-report.v1"
LANGUAGES = {".ouro": "Ouro", ".py": "Python", ".c": "C", ".h": "C",
             ".sh": "Shell", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
             ".ts": "TypeScript", ".tsx": "TypeScript", ".ml": "OCaml", ".mli": "OCaml"}
SKIP_DIRS = {".git", "_build", "_cache", "_opam", "_tools", "node_modules", "vendor", "third_party",
             "__pycache__", ".venv", "venv", ".tox", "dist", "build"}
GENERATED = ("compiler/stage0",)
LIMITATIONS = [
    "Only declared source suffixes are inventoried; generated trees, vendor dependencies and symlinks are excluded.",
    "Python rules use the existing structural analyzer's AST extension. Candidate assumptions are not semantic proofs.",
    "C checks consume GCC frontend diagnostics for its current host/preprocessor configuration; Clang AST, alias and allocation analysis are not implemented.",
    "Ouro analysis requires current prebuilt native analyzer receipts. No tool is compiled, installed or downloaded.",
    "Shell/JavaScript/TypeScript/OCaml adapters provide syntax coverage where a local parser is available, not redundant-work detection.",
    "No interprocedural purity, concurrency, authorization, ownership or cache invalidation proof is inferred from repeated source text.",
    "Only the Python literal-list concatenation certificate is eligible for automatic edits; native review diagnostics are never edit certificates.",
    "Tests and diagnostic fixtures are analyzed but are excluded from automatic edits to preserve their intended cases.",
    "Native Ouro locations can identify the owning definition rather than the exact repeated expression.",
    "Potential performance effects are unmeasured; finding counts are not a speedup estimate.",
]


def issue(file: str, phase: str, message: str) -> dict:
    return {"file": file, "phase": phase, "message": message}


def source_role(relative: str) -> str:
    parts = Path(relative).parts
    if "fixtures" in parts or "bad" in parts or "good" in parts:
        return "fixture"
    if parts[0] in {"tests", "test"} or Path(relative).stem.endswith(("_test", "_tests", "_suite", "_selftest")):
        return "test"
    return "production"


def inventory(root: Path, scopes: list[str], max_files: int) -> tuple[list[dict], list[dict], list[dict]]:
    files: dict[str, dict] = {}
    excluded: dict[str, str] = {}
    issues = []
    visited = set()
    entries_seen = 0

    def nested_checkout(path: Path) -> bool:
        if path == root:
            return False
        try:
            (path / ".git").lstat()
        except FileNotFoundError:
            return False
        return True

    def visit(path: Path) -> None:
        nonlocal entries_seen
        if entries_seen >= max_files * 8:
            raise ValueError("inventory directory-entry limit exceeded")
        entries_seen += 1
        relative = path.relative_to(root).as_posix()
        if relative in visited:
            return
        visited.add(relative)
        if path.is_symlink():
            excluded[relative] = "symlink"
            return
        if (any(part in SKIP_DIRS for part in Path(relative).parts)
                or any(relative == prefix or relative.startswith(prefix + "/") for prefix in GENERATED)):
            excluded[relative] = "generated or dependency directory"
            return
        try:
            metadata = path.stat()
            if stat.S_ISDIR(metadata.st_mode):
                if nested_checkout(path):
                    excluded[relative] = "nested Git checkout"
                    return
                children = []
                with os.scandir(path) as stream:
                    for entry in stream:
                        if len(children) + entries_seen >= max_files * 8:
                            raise ValueError("inventory directory-entry limit exceeded")
                        children.append(entry.name)
                for name in sorted(children):
                    visit(path / name)
            elif stat.S_ISREG(metadata.st_mode) and path.suffix in LANGUAGES:
                if len(files) >= max_files:
                    raise ValueError("inventory file limit exceeded")
                files[relative] = {"file": relative, "language": LANGUAGES[path.suffix],
                                   "bytes": metadata.st_size, "role": source_role(relative),
                                   "status": "skipped", "analysis": "none", "engines": []}
            elif path.suffix in LANGUAGES:
                excluded[relative] = "not a regular file"
        except OSError as error:
            issues.append(issue(relative, "inventory", str(error)))

    for raw in scopes:
        candidate = root / raw
        try:
            # abspath normalizes lexical '..' without silently following links.
            candidate = Path(os.path.abspath(candidate))
            candidate.relative_to(root)
            ancestors = [candidate, *candidate.parents]
            if any(parent.is_symlink() for parent in ancestors if parent != root and parent.is_relative_to(root)):
                raise ValueError("scope contains a symlink")
            if not candidate.exists():
                raise ValueError("scope does not exist")
            checkout = next((parent for parent in candidate.parents
                             if parent.is_relative_to(root) and nested_checkout(parent)), None)
            if checkout is not None:
                excluded[checkout.relative_to(root).as_posix()] = "nested Git checkout"
                continue
            visit(candidate)
        except (ValueError, OSError, RecursionError) as error:
            issues.append(issue(raw, "inventory", str(error)))
    if not files:
        issues.append(issue("repository", "inventory", "scope contains no supported source files"))
    return [files[key] for key in sorted(files)], [dict(file=key, reason=excluded[key]) for key in sorted(excluded)], issues


def read_source(path: Path, limit: int) -> tuple[bytes, str]:
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or path.is_symlink():
        raise ValueError("source is no longer a regular unaliased file")
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"source exceeds the {limit}-byte limit")
    return data, hashlib.sha256(data).hexdigest()


def python_worker(path: Path, relative: str, limit: int) -> dict:
    from structural_quality import python_redundant_work

    result = {"findings": [], "issues": [], "status": "ok", "engine": "python-ast"}
    try:
        data, digest = read_source(path, limit)
        encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
        source = data.decode(encoding)
        tree = ast.parse(source, filename=relative)
        if sum(1 for _ in ast.walk(tree)) > 150000:
            raise ValueError("Python AST node limit exceeded")
        result["findings"] = python_redundant_work(relative, source, tree=tree)
        result["source_sha256"] = digest
    except (OSError, ValueError, SyntaxError, UnicodeError, RecursionError, MemoryError) as error:
        result["status"] = "incomplete"
        line = getattr(error, "lineno", None)
        result["issues"].append(issue(relative, "python-ast", f"{type(error).__name__}: {error}" +
                                      (f" (line {line})" if line else "")))
    return result


def analyze_python(path: Path, relative: str, root: Path, options: argparse.Namespace) -> dict:
    command = [sys.executable, str(SCRIPT), "--python-worker", str(path), "--display-path", relative,
               "--max-source-bytes", str(options.max_source_bytes)]
    process = run_bounded(command, root, options.timeout_seconds, options.max_output_bytes, options.memory_mib)
    if process["status"] != "ok" or process["stderr"]:
        return {"findings": [], "status": "incomplete", "engine": "python-ast",
                "issues": [issue(relative, "python-ast", f"worker {process['status']}: {process['stderr'][:1000]}")]}
    try:
        result = json.loads(process["stdout"])
        if (not isinstance(result, dict) or not isinstance(result.get("findings"), list)
                or not isinstance(result.get("issues"), list) or result.get("status") not in {"ok", "incomplete"}):
            raise ValueError("invalid worker result")
        normalize_findings(result["findings"])
    except (ValueError, TypeError, KeyError) as error:
        return {"findings": [], "status": "incomplete", "engine": "python-ast",
                "issues": [issue(relative, "python-ast", f"invalid worker output: {error}")]}
    else:
        return result


def syntax_check(path: Path, relative: str, language: str, root: Path, options: argparse.Namespace) -> dict:
    command = None
    if language == "Shell":
        with path.open("rb") as handle:
            interpreter = "bash" if b"bash" in handle.readline(256) else "sh"
        if binary := shutil.which(interpreter):
            command = [binary, "-n", relative]
    elif language == "JavaScript":
        if binary := shutil.which("node"):
            # Syntax checking needs no JIT code range reservation.
            command = [binary, "--jitless", "--check", relative]
    elif language == "TypeScript":
        if binary := shutil.which("tsc"):
            command = [binary, "--noEmit", "--noResolve", "--skipLibCheck", relative]
    elif language == "OCaml":
        if binary := shutil.which("ocamlc"):
            command = [binary, "-stop-after", "parsing", "-intf" if path.suffix == ".mli" else "-impl", relative]
    if command is None:
        return {"findings": [], "status": "unavailable", "engine": "syntax-only",
                "issues": [issue(relative, "syntax-only", f"No local {language} parser is available; source was not parsed.")]}
    process = run_bounded(command, root, options.timeout_seconds, options.max_output_bytes, options.memory_mib)
    failures = [] if process["status"] == "ok" else [issue(relative, "syntax-only",
                  f"{Path(command[0]).name}: {process['status']}: {(process['stderr'] or process['stdout'])[:2000]}")]
    return {"findings": [], "status": "ok" if not failures else "incomplete", "issues": failures,
            "engine": Path(command[0]).name + "-syntax", "command": command}


def analyze_one(item: dict, root: Path, tools: dict, options: argparse.Namespace) -> dict:
    path, language = root / item["file"], item["language"]
    if language == "Python":
        return analyze_python(path, item["file"], root, options)
    if language == "C":
        from c_static_analysis_suite import analyze_redundant_work
        return analyze_redundant_work(path, root=root, timeout_seconds=options.timeout_seconds,
                                      max_output_bytes=options.max_output_bytes, memory_mib=options.memory_mib)
    if language == "Ouro":
        from redundant_work_ouro import analyze_source
        return analyze_source(path, root, tools, timeout_seconds=options.timeout_seconds,
                              max_output_bytes=options.max_output_bytes, memory_mib=options.memory_mib)
    return syntax_check(path, item["file"], language, root, options)


def analyze_inventory(items: list[dict], root: Path, tools: dict, options: argparse.Namespace,
                      deadline: float) -> tuple[list[dict], list[dict]]:
    findings, issues = [], []
    evidence_bytes = 0
    for position, item in enumerate(items):
        if time.monotonic() >= deadline:
            issues.append(issue("repository", "budget", f"Total audit time budget exhausted; {len(items) - position} files remain unprocessed."))
            break
        path = root / item["file"]
        try:
            source_bytes, source_sha256 = read_source(path, options.max_source_bytes)
            item["sha256"] = source_sha256
            remaining_seconds = deadline - time.monotonic()
            bounded_options = argparse.Namespace(**vars(options))
            bounded_options.timeout_seconds = min(options.timeout_seconds, max(0.01, remaining_seconds))
            result = analyze_one(item, root, tools, bounded_options)
            _, rechecked_sha256 = read_source(path, options.max_source_bytes)
            if rechecked_sha256 != source_sha256 or result.get("source_sha256", source_sha256) != source_sha256:
                raise ValueError("source changed during analysis; findings discarded")
            candidates = normalize_findings(result["findings"])
            for finding in candidates:
                if finding["file"] != item["file"]:
                    raise ValueError("analyzer attributed a finding to another source")
                if finding["end_line"] > max(1, len(source_bytes.splitlines())):
                    raise ValueError("analyzer location is beyond the current source")
                finding.update(role=item["role"], source_sha256=source_sha256)
            if len(findings) + len(candidates) > options.max_findings:
                raise ValueError("finding limit exceeded; this file's results were not retained")
            batch_bytes = len(json.dumps([candidates, result.get("issues", [])], ensure_ascii=True).encode())
            if evidence_bytes + batch_bytes > options.max_evidence_bytes:
                raise ValueError("cumulative evidence byte limit exceeded; this file's results were not retained")
            evidence_bytes += batch_bytes
            findings.extend(candidates)
            issues.extend(result.get("issues", []))
            status = result.get("status", "incomplete")
            item["status"] = {"ok": "analyzed", "unavailable": "unavailable", "skipped": "skipped"}.get(status, "partial")
            item["analysis"] = "redundant-work" if item["language"] in {"Ouro", "C", "Python"} else "syntax-only"
            item["engines"] = result.get("engines", [result.get("engine", "unknown")])
        except (OSError, ValueError, TypeError, KeyError, RecursionError, MemoryError) as error:
            item["status"] = "partial"
            issues.append(issue(item["file"], "analysis", f"{type(error).__name__}: {error}"))
    return normalize_findings(findings), issues


def compact_issues(issues: list[dict]) -> list[dict]:
    """Group issues by phase and message, retaining each distinct location."""
    groups = {}
    for item in issues:
        record = item if isinstance(item, dict) else issue("repository", "adapter", str(item))
        record.setdefault("file", "repository")
        record.setdefault("phase", "adapter")
        record.setdefault("message", str(record))
        groups.setdefault((record["phase"], record["message"]), []).append(record["file"])
    return [{"file": paths[0] if len(paths) == 1 else f"{len(set(paths))} files (see locations)",
             "phase": phase, "message": message, "locations": sorted(set(paths))}
            for (phase, message), paths in sorted(groups.items())]


def revision(root: Path) -> str:
    result = run_bounded(["git", "rev-parse", "HEAD"], root, 3, 4096, 256)
    value = result["stdout"].strip()
    return value if result["status"] == "ok" and len(value) in {40, 64} else "unavailable"


def run(options: argparse.Namespace) -> tuple[dict, int]:
    from redundant_work_ouro import discover_tools

    root = options.root.resolve()
    if not root.is_dir():
        raise ValueError("repository root is not an existing directory")
    output = options.out if options.out.is_absolute() else root / options.out
    output.mkdir(parents=True, exist_ok=True)
    # Native reports always use this excluded scratch tree, including --out elsewhere.
    (root / "_build").mkdir(exist_ok=True)
    start = time.monotonic()
    deadline = start + options.budget_seconds
    files, excluded, issues = inventory(root, options.scope or ["."], options.max_files)
    tools = discover_tools(root, drive=options.drive_bin, clippy=options.clippy_bin)
    initial, scan_issues = analyze_inventory(files, root, tools, options, deadline)
    issues.extend(scan_issues)
    findings, fixes = initial, []
    if options.fix_safe:
        from redundant_work_fix import apply_python_fixes
        changed = []
        candidates_by_file = {}
        for finding in initial:
            if finding.get("safe_fix"):
                candidates_by_file.setdefault(finding["file"], []).append(finding)
        for item in files:
            if item["language"] != "Python" or item["role"] != "production" or item["status"] != "analyzed":
                continue
            candidates = candidates_by_file.get(item["file"], [])
            if not candidates:
                continue
            if time.monotonic() >= deadline:
                issues.append(issue(item["file"], "fix-budget", "Audit dispatch budget exhausted before applying certified edits."))
                break
            result = apply_python_fixes(root / item["file"], root, item["sha256"], candidates,
                                        max_source_bytes=options.max_source_bytes)
            fixes.extend(result.get("fixes", []))
            issues.extend(result.get("issues", []))
            if result.get("changed"):
                changed.append(item)
        if changed:
            rechecked, recheck_issues = analyze_inventory(changed, root, tools, options, deadline)
            issues.extend(recheck_issues)
            paths = {item["file"] for item in changed}
            findings = normalize_findings([item for item in initial if item["file"] not in paths] + rechecked)
    issues = compact_issues(issues)
    limitations = list(LIMITATIONS)
    if os.name == "nt":
        limitations.append("Windows uses the existing OuroSmith Job Object for memory and descendant lifetime; POSIX CPU/file-size limits are unavailable. Native Windows execution is not established by Linux tests.")
    elif os.name != "posix":
        limitations.append("This host lacks the supported POSIX or Windows resource enforcement backend.")
    public_tools = {}
    for name, state in tools.items():
        public_tools[name] = {key: value for key, value in state.items() if not key.startswith("_")}
        for key in ("path", "receipt"):
            value = public_tools[name].get(key)
            if value and Path(value).is_relative_to(root):
                public_tools[name][key] = Path(value).relative_to(root).as_posix()
    report = {"kind": KIND, "revision": revision(root), "mode": "fix-safe" if options.fix_safe else "report-only",
              "complete": not issues and all(item["status"] == "analyzed" for item in files),
              "configuration": {"scope": options.scope or ["."], "max_source_bytes": options.max_source_bytes,
                                "timeout_seconds": options.timeout_seconds, "memory_mib": options.memory_mib,
                                "max_output_bytes": options.max_output_bytes, "max_files": options.max_files,
                                "max_evidence_bytes": options.max_evidence_bytes,
                                "max_findings": options.max_findings, "budget_seconds": options.budget_seconds},
              "summary": summary(files, initial, findings, fixes), "inventory": files,
              "excluded": excluded, "initial_findings": initial, "findings": findings, "fixes": fixes,
              "tools": public_tools, "issues": issues, "limitations": limitations}
    write_reports(output, report)
    # An incomplete operation is never a clean result, even with no findings.
    return report, 2 if not report["complete"] else (1 if findings else 0)


def positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def positive_float(value: str) -> float:
    number = float(value)
    if number <= 0 or not math.isfinite(number):
        raise argparse.ArgumentTypeError("must be finite and positive")
    return number


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--report-only", action="store_true", help="analyze without changing source files (default)")
    mode.add_argument("--fix-safe", action="store_true", help="apply only certified local edits and reanalyze changed files")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--scope", action="append", help="repository-relative file/directory; repeatable, default entire repository")
    parser.add_argument("--out", type=Path, default=Path("_build/redundant-work"))
    parser.add_argument("--drive-bin", type=Path, help="existing Ouro drive binary with a current build receipt")
    parser.add_argument("--clippy-bin", type=Path, help="existing semantic firewall binary and current companion receipts")
    parser.add_argument("--timeout-seconds", type=positive_float, default=20)
    parser.add_argument("--budget-seconds", type=positive_float, default=300)
    parser.add_argument("--memory-mib", type=positive_int, default=768)
    parser.add_argument("--max-source-bytes", type=positive_int, default=2 * 1024 * 1024)
    parser.add_argument("--max-output-bytes", type=positive_int, default=2 * 1024 * 1024)
    parser.add_argument("--max-files", type=positive_int, default=20000)
    parser.add_argument("--max-findings", type=positive_int, default=5000)
    parser.add_argument("--max-evidence-bytes", type=positive_int, default=16 * 1024 * 1024)
    parser.add_argument("--python-worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--display-path", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    options = parse_args(argv)
    if options.python_worker:
        result = python_worker(options.python_worker, options.display_path or options.python_worker.name,
                               options.max_source_bytes)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    try:
        report, status = run(options)
    except (OSError, ValueError) as error:
        print(f"REDUNDANT_WORK error: {error}", file=sys.stderr)
        return 2
    stats = report["summary"]
    print(f"REDUNDANT_WORK complete={str(report['complete']).lower()} files={stats['inventoried_files']} "
          f"findings={stats['remaining_findings']} fixed={stats['applied_fixes']}")
    print(f"Reports: {options.out}/report.json and {options.out}/report.md")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
