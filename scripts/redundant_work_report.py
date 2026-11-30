"""Deterministic evidence normalization and reports for the work audit."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath, PureWindowsPath

from repo_support import write_json_atomic


CONFIDENCE = ("PROVEN", "HIGH CONFIDENCE", "PROFILE REQUIRED", "REJECTED")
CATEGORIES = ("algorithmic", "indexing", "traversal", "recomputation", "memory", "logic")
REQUIRED_TEXT = ("rule_id", "category", "file", "snippet", "description", "complexity_before",
                 "complexity_after", "potential_effect", "suggestion", "confidence")
REQUIRED_LISTS = ("evidence", "applicability", "tests", "provenance")


def normalize_findings(findings: list[dict]) -> list[dict]:
    """Deduplicate identical rule/location records, retaining all evidence."""
    indexed: dict[tuple, dict] = {}
    for source in findings:
        if (not isinstance(source, dict)
                or any(not isinstance(source.get(key), str) for key in REQUIRED_TEXT)
                or any(not isinstance(source.get(key), list) or not source[key]
                       or any(not isinstance(value, str) for value in source[key]) for key in REQUIRED_LISTS)
                or type(source.get("line")) is not int or type(source.get("end_line")) is not int
                or source["line"] < 1 or source["end_line"] < source["line"]
                or source["confidence"] not in CONFIDENCE or source["category"] not in CATEGORIES):
            raise ValueError("invalid redundant-work evidence record")
        filename = source["file"]
        path = PurePosixPath(filename)
        if (not source["rule_id"].strip() or not filename.strip() or not path.parts
                or path.is_absolute() or PureWindowsPath(filename).drive or ".." in path.parts
                or "\\" in filename or "\0" in filename or path.as_posix() != filename):
            raise ValueError("finding must identify a repository-relative file")
        for field in ("column", "end_column"):
            if field in source and (type(source[field]) is not int or source[field] < 1):
                raise ValueError("diagnostic columns must be positive integers")
        if "safe_fix" in source:
            edit = source["safe_fix"]
            if (source["confidence"] != "PROVEN" or not isinstance(edit, dict) or type(edit.get("start")) is not int
                    or type(edit.get("end")) is not int or edit["start"] < 0 or edit["end"] <= edit["start"]
                    or any(not isinstance(edit.get(field), str) for field in ("expected", "replacement", "proof"))
                    or not edit["proof"].strip() or len(edit["expected"]) != edit["end"] - edit["start"]):
                raise ValueError("malformed safe-fix certificate")
        item = dict(source)
        key = (item["rule_id"], item["file"], item["line"], item["end_line"], item.get("column", 0))
        if key in indexed:
            existing = indexed[key]
            if any(existing[field] != item[field] for field in REQUIRED_TEXT if field != "confidence"):
                raise ValueError("conflicting evidence for the same rule and source location")
            for field in REQUIRED_LISTS:
                existing[field] = sorted(set(existing[field]) | set(item[field]))
            if existing.get("safe_fix") != item.get("safe_fix"):
                existing.pop("safe_fix", None)
            existing["confidence"] = max((existing["confidence"], item["confidence"]), key=CONFIDENCE.index)
            if existing["confidence"] != "PROVEN":
                existing.pop("safe_fix", None)
            continue
        item["finding_id"] = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()[:20]
        item["priority_basis"] = "Evidence class, source role, then potential scaling; no measured speedup is implied."
        indexed[key] = item
    return sorted(indexed.values(), key=lambda item: (
        item.get("role", "production") != "production", CONFIDENCE.index(item["confidence"]),
        CATEGORIES.index(item["category"]), item["file"], item["line"], item.get("column", 0),
        item["end_line"], item["rule_id"]))


def summary(inventory: list[dict], initial: list[dict], findings: list[dict], fixes: list[dict]) -> dict:
    return {
        "inventoried_files": len(inventory),
        "languages": dict(sorted(Counter(item["language"] for item in inventory).items())),
        "redundant_work_analyzed": sum(item["status"] == "analyzed" and item["analysis"] == "redundant-work"
                                       for item in inventory),
        "syntax_only_analyzed": sum(item["status"] == "analyzed" and item["analysis"] == "syntax-only"
                                    for item in inventory),
        "partial_files": sum(item["status"] == "partial" for item in inventory),
        "unavailable_or_skipped": sum(item["status"] in {"unavailable", "skipped"} for item in inventory),
        "initial_findings": len(initial), "remaining_findings": len(findings),
        "by_category": {name: sum(item["category"] == name for item in findings) for name in CATEGORIES},
        "by_confidence": {name: sum(item["confidence"] == name for item in findings) for name in CONFIDENCE},
        "applied_fixes": len(fixes),
        "by_role": dict(sorted(Counter(item.get("role", "production") for item in findings).items())),
    }


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _code(text: str, language: str = "text") -> str:
    fence = "````" if "```" in text else "```"
    while fence in text:
        fence += "`"
    return fence + language + "\n" + text.rstrip() + "\n" + fence


def render_markdown(report: dict) -> str:
    stats = report["summary"]
    lines = ["# Redundant work audit", "", "## Coverage", "",
             f"Revision: `{report.get('revision', 'unavailable')}`. Mode: `{report['mode']}`.", "",
             f"Complete declared coverage: **{'yes' if report['complete'] else 'no'}**. "
             "Inventory is not evidence of successful semantic analysis.", "",
             f"Inventoried {stats['inventoried_files']} files in {len(stats['languages'])} languages. "
             f"Redundant-work checks completed for {stats['redundant_work_analyzed']} files; "
             f"syntax-only checks completed for {stats['syntax_only_analyzed']}. "
             f"Partial: {stats['partial_files']}; unavailable/skipped: {stats['unavailable_or_skipped']}.", "",
             "| Language | Files |", "| --- | ---: |"]
    lines.extend(f"| {_cell(name)} | {count} |" for name, count in stats["languages"].items())
    lines += ["", "## Findings", "",
              f"Initial: {stats['initial_findings']}. Remaining: {stats['remaining_findings']}. "
              f"Automatic fixes applied and rechecked: {stats['applied_fixes']}.", "",
              "| Confidence | Count |", "| --- | ---: |"]
    lines.extend(f"| {name} | {count} |" for name, count in stats["by_confidence"].items())
    lines += ["", "| Category | Count |", "| --- | ---: |"]
    lines.extend(f"| {name} | {count} |" for name, count in stats["by_category"].items())
    lines += ["", "Findings are ordered by evidence, source role, and potential scaling. "
              "All performance effects are unmeasured. Native Ouro locations may be "
              "owning-definition anchors; the location precision is retained below.", ""]
    groups: dict[str, list[dict]] = {}
    for finding in report["findings"]:
        groups.setdefault(finding["rule_id"], []).append(finding)
    for rule, members in groups.items():
        lines += [f"### {rule}", "", f"Locations: {len(members)}.", ""]
        for item in members:
            lines += [f"#### `{item['file']}:{item['line']}\u2013{item['end_line']}`", "",
                      f"**{item['confidence']}** · {item['category']} · {item.get('role', 'production')}", "",
                      item["description"], "", _code(item["snippet"]), "",
                      "Evidence: " + " ".join(item["evidence"]), "",
                      f"Location precision: {item.get('location_precision', 'source expression or compiler diagnostic')}.", "",
                      f"Cost before: {item['complexity_before']}", "",
                      f"Cost after: {item['complexity_after']}", "",
                      "Applicability: " + " ".join(item["applicability"]), "",
                      "Expected effect: " + item["potential_effect"], "",
                      "Proposed change: " + item["suggestion"], "",
                      "Validation: " + " ".join(item["tests"]), ""]
            if item.get("safe_fix"):
                lines += ["Certified local edit (subject to current-byte and reanalysis checks):", "",
                          _code(item["safe_fix"]["replacement"], "python"), ""]
    lines += ["## Applied fixes", ""]
    if not report["fixes"]:
        lines += ["No automatic source edits were applied by this run.", ""]
    for item in report["fixes"]:
        lines += [f"- `{item['file']}:{item['line']}` — `{item['rule_id']}`; "
                  "candidate parsed and affected source reanalyzed; original snapshot checked before replacement."]
    lines += ["", "## Limits and incomplete operations", ""]
    for note in report["limitations"]:
        lines += [f"- {note}"]
    if report["issues"]:
        lines += ["", "| File | Phase | Issue |", "| --- | --- | --- |"]
        lines.extend(f"| {_cell(item.get('file', 'repository'))} | {_cell(item.get('phase', 'audit'))} | "
                     f"{_cell(item['message'])} |" for item in report["issues"])
    else:
        lines += ["", "No operation failures were recorded within the declared scope."]
    lines += ["", "The JSON report retains every source, analyzer status, provenance, evidence record, "
              "initial finding, exclusion, and source hash. This advisory tool does not replace "
              "compiler acceptance, strict quality gates, or workload profiling.", ""]
    return "\n".join(lines)


def write_reports(output: Path, report: dict) -> None:
    output.mkdir(parents=True, exist_ok=True)
    write_json_atomic(output / "report.json", report)
    descriptor, name = tempfile.mkstemp(prefix="report-", suffix=".md.tmp", dir=output)
    candidate = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(render_markdown(report))
        candidate.replace(output / "report.md")
    finally:
        candidate.unlink(missing_ok=True)
