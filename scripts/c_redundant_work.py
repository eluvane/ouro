"""GCC frontend diagnostics for the C-host redundant-work audit.

The C static-analysis suite owns compiler selection and flags. This adapter
consumes compiler JSON, never infers C semantics from source text, and emits
review candidates only. It does not replace the strict C-host gate.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence


ENGINE = "gcc-redundant-work"
MAX_SOURCE_BYTES = 2 * 1024 * 1024
RULES = {
    "-Wduplicated-cond": (
        "OURO-RW-C-001",
        "GCC identifies a repeated condition in the same if/else-if chain.",
        "Review whether the repeated branch is unreachable or the predicate is mistaken; preserve predicate effects.",
    ),
    "-Wduplicated-branches": (
        "OURO-RW-C-002",
        "GCC identifies identical conditional branches.",
        "Consolidate the common branch after preserving condition evaluation and any required effects.",
    ),
    "-Wlogical-op": (
        "OURO-RW-C-003",
        "GCC identifies a redundant or suspect logical operand.",
        "Check operand intent, short-circuit effects, volatile reads, and truth-value conversion before simplifying.",
    ),
}


def _relative(path: str, root: Path) -> str | None:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def _location(diagnostic: dict[str, Any], root: Path) -> tuple[str, int, int] | None:
    locations = diagnostic.get("locations")
    if not isinstance(locations, list) or not locations:
        return None
    first = locations[0]
    if not isinstance(first, dict) or not isinstance(first.get("caret"), dict):
        return None
    caret = first["caret"]
    name, line = caret.get("file"), caret.get("line")
    if not isinstance(name, str) or type(line) is not int or line < 1:
        return None
    path = _relative(name, root)
    if path is None:
        return None
    finish = first.get("finish", {})
    end = finish.get("line", line) if isinstance(finish, dict) else line
    if type(end) is not int or end < line:
        end = line
    return path, line, end


def _source_lines(source: Path) -> list[str]:
    with source.open("rb") as handle:
        data = handle.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError(f"source exceeds {MAX_SOURCE_BYTES} bytes")
    return data.decode("utf-8").splitlines()


def _finding(diagnostic: dict[str, Any], root: Path,
             location: tuple[str, int, int], lines: list[str]) -> dict[str, Any]:
    path, line, end_line = location
    rule_id, description, suggestion = RULES[diagnostic["option"]]
    evidence = [f"GCC frontend {diagnostic['option']}: {diagnostic['message']}"]
    children = diagnostic.get("children", [])
    if isinstance(children, list):
        for child in children:
            if isinstance(child, dict) and (related := _location(child, root)) is not None:
                evidence.append(f"Related compiler location: {related[0]}:{related[1]} ({child.get('message', 'note')}).")
    return {
        "rule_id": rule_id,
        "category": "logic",
        "file": path,
        "line": line,
        "end_line": end_line,
        "snippet": "\n".join(lines[line - 1:min(end_line, line + 5)]),
        "description": description,
        "evidence": evidence,
        "complexity_before": "Conditional expression/branch cost; no asymptotic claim.",
        "complexity_after": "Potentially fewer predicate evaluations or shared branch work; contract-dependent.",
        "applicability": [
            "Review the preprocessed target configuration and macro expansion.",
            "Preserve volatile/atomic reads, side effects, short-circuit order, errors, and safety checks.",
            "The optimizing compiler may already remove this work; inspect optimized output or profile before a speed claim.",
        ],
        "potential_effect": "Unmeasured; possible simplification or avoided predicate evaluation, not a proven runtime speedup.",
        "suggestion": suggestion,
        "tests": ["Cover both condition outcomes and any side-effect/volatile cases before applying a manual change."],
        "confidence": "HIGH CONFIDENCE",
        "provenance": [ENGINE, diagnostic["option"]],
    }


def analyze_source(source: Path, root: Path, *, gcc: str | None,
                   flags: Sequence[str], timeout_seconds: float = 20.0,
                   max_output_bytes: int = 1024 * 1024,
                   memory_mib: int = 768) -> dict[str, Any]:
    """Parse one translation unit with GCC; do not build or execute it."""
    from redundant_work_support import run_bounded

    root = root.resolve()
    source = source if source.is_absolute() else root / source
    relative = _relative(str(source), root)
    report: dict[str, Any] = {"findings": [], "issues": [], "status": "ok", "engine": ENGINE}

    def issue(message: str, status: str = "incomplete") -> None:
        report["issues"].append({"file": relative or str(source), "phase": ENGINE, "message": message})
        report["status"] = status

    if relative is None or source.is_symlink():
        issue("input is outside the repository or is a symlink")
        return report
    if gcc is None:
        issue("GCC is unavailable; C frontend redundancy checks were not run", "unavailable")
        return report
    try:
        lines = _source_lines(root / relative)
    except (OSError, UnicodeError, ValueError) as exc:
        issue(f"cannot read C input: {exc}")
        return report
    command = [gcc, *flags, "-fsyntax-only", "-x", "c", "-fdiagnostics-format=json",
               "-fdiagnostics-color=never", *RULES, relative]
    report["command"] = command
    result = run_bounded(command, cwd=root, timeout_seconds=timeout_seconds,
                         max_output_bytes=max_output_bytes, memory_mib=memory_mib)
    if result["status"] not in {"ok", "failed"} or result.get("output_truncated"):
        issue(f"C frontend did not complete: {result['status']}; output_truncated={bool(result.get('output_truncated'))}")
        return report
    if result["stdout"]:
        issue("GCC returned unexpected standard output alongside diagnostic JSON")
    try:
        diagnostics = json.loads(result["stderr"])
    except (TypeError, ValueError) as exc:
        issue(f"invalid GCC diagnostic JSON: {exc}; stderr: {str(result['stderr'])[:1000]}")
        return report
    if not isinstance(diagnostics, list):
        issue("GCC diagnostic JSON must be an array")
        return report
    for diagnostic in diagnostics:
        if (not isinstance(diagnostic, dict) or not isinstance(diagnostic.get("kind"), str)
                or not isinstance(diagnostic.get("message"), str)):
            issue("malformed GCC diagnostic record")
            continue
        kind = diagnostic["kind"]
        location = _location(diagnostic, root)
        if kind in {"error", "fatal error"}:
            where = f"{location[0]}:{location[1]}" if location else relative
            context = " (standalone header configuration; check its including translation unit)" if source.suffix == ".h" else ""
            issue(f"C parse/preprocessor error at {where}{context}: {diagnostic['message']}")
        if diagnostic.get("option") not in RULES:
            continue
        if location is None:
            issue(f"redundancy diagnostic lacks a repository source location: {diagnostic['message']}")
            continue
        if location[0] != relative:
            # A header is a separate inventory entry. Avoid attributing its
            # diagnostic to every translation unit that includes it.
            continue
        if location[1] > len(lines) or location[2] > len(lines):
            issue("GCC source location is outside the current input")
            continue
        report["findings"].append(_finding(diagnostic, root, location, lines))
    if result["returncode"] != 0 and report["status"] == "ok":
        issue(f"C frontend exited {result['returncode']} without a structured parse error")
    report["findings"].sort(key=lambda item: (item["file"], item["line"], item["rule_id"]))
    return report
