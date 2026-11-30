"""Read existing Ouro analyzer reports without building or parsing Ouro syntax.

Receipt checks establish current recorded inputs and binary identity, not
compiler acceptance. Import discovery reuses the build owner's scanner solely
to check the receipt's complete source closure. Diagnostic extraction uses the
existing text/JSON protocols; no diagnostic grants an automatic edit.
Host completion validation does not replace the native bounded-report gate.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

from analyze_bounded import MAX_DRIVE_FILE_BYTES
from redundant_work_support import run_bounded
from repo_support import hash_json

KIND = "ouro.native-tool-build.v1"
ENTRIES = {"drive": "tools/analyze/drive_main.ouro",
           "clippy": "tools/clippy/main.ouro",
           "structural": "tools/clippy/structural_main.ouro"}
NAMES = {"drive": "ouro-analyze-drive", "clippy": "ouro-clippy-grade-firewall",
         "structural": "ouro-clippy-structural"}
ENVIRONMENT = ("CPATH", "C_INCLUDE_PATH", "LIBRARY_PATH", "SDKROOT",
               "MACOSX_DEPLOYMENT_TARGET", "SOURCE_DATE_EPOCH")
INPUT_FIELDS = {"kind", "entry", "fuel", "compiler_sha256", "cc", "cc_sha256",
                "platform", "machine", "cflags", "link_flags", "environment", "sources"}
MAX_RECEIPT_BYTES = 8 * 1024 * 1024
MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_SOURCE_TOTAL = 128 * 1024 * 1024
MAX_SOURCE_FILES = 8192
MAX_CLIPPY_SOURCE_BYTES = 2 * 1024 * 1024
HASH_RE = re.compile(r"[0-9a-f]{64}")
DRIVE_BANNER = re.compile(
    r"ANALYZE_DRIVE files=([0-9]+) findings=([0-9]+) rejected=([0-9]+) families=perf\n")
DRIVE_RECORD = re.compile(
    r"(.+?):([1-9][0-9]*):([1-9][0-9]*): (warning|error)\[(OURO-PERF00[1-7])\] "
    r"perf/([^\n:]+): ([^\n]+)\n  hint: ([^\n]*)\n  witness: ([^\n]*)\n")
DRIVE_REJECTION = re.compile(r"(.+?): structured analyzer could not build the unit: ([^\n]+)\n")
REVIEW_LIMIT = ("The native finding is imported as review evidence. Its JSON/text "
                "does not carry a replayable semantic proof or an edit certificate.")


def _read_bytes(path: Path, limit: int) -> bytes:
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"missing, nonregular or oversized file: {path.name}")
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"file exceeded byte bound: {path.name}")
    return data


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _json(data: bytes) -> object:
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)


def _fingerprint(path: Path) -> list[int]:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"not a regular file: {path.name}")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _digest(path: Path, limit: int = MAX_SOURCE_BYTES, deadline: float | None = None) -> str:
    if path.stat().st_size > limit:
        raise ValueError(f"hash input exceeds byte bound: {path.name}")
    value = hashlib.sha256()
    consumed = 0
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            consumed += len(chunk)
            if consumed > limit or (deadline is not None and time.monotonic() > deadline):
                raise ValueError("receipt verification exceeded its byte or time bound")
            value.update(chunk)
    return value.hexdigest()


def _source_path(root: Path, name: str) -> Path:
    if not isinstance(name, str) or not name or "\\" in name or Path(name).is_absolute():
        raise ValueError("receipt source path is not a relative POSIX path")
    path = root / name
    if ".." in Path(name).parts or not path.resolve().is_relative_to(root):
        raise ValueError("receipt source path escapes the repository")
    return path


def _current_source_hashes(root: Path, entry: str) -> dict[str, str]:
    from frontend_regen import capture_unit_inputs
    from native_tool_build import BUILD_INPUTS, RUNTIME, tool_roots

    deadline = time.monotonic() + 20
    seen: dict[str, str] = {}
    total = 0

    def read_source(path: Path) -> bytes:
        nonlocal total
        if not path.resolve().is_relative_to(root):
            raise ValueError("tool source dependency escapes the repository")
        data = _read_bytes(path, MAX_SOURCE_BYTES)
        total += len(data)
        if len(seen) >= MAX_SOURCE_FILES or total > MAX_SOURCE_TOTAL or time.monotonic() > deadline:
            raise ValueError("tool source closure exceeds verification bounds")
        seen[path.relative_to(root).as_posix()] = hashlib.sha256(data).hexdigest()
        return data

    roots = tool_roots(entry)
    groups, _captured = capture_unit_inputs(roots, source_root=root, read_source=read_source)
    if not groups.get(entry) or groups[entry][-1] != entry:
        raise ValueError("tool source closure has no owning entry")
    names = dict.fromkeys([*groups[entry], *(name for companion in roots[1:] for name in groups[companion]),
                           *BUILD_INPUTS, *RUNTIME,
                           *(path.relative_to(root).as_posix()
                             for path in sorted((root / "runtime").glob("*.h")))])
    for name in names:
        if name not in seen:
            read_source(_source_path(root, name))
    return {name: seen[name] for name in names}


def _metadata_paths(binary: Path) -> list[tuple[Path, Path]]:
    paths = [(Path(str(binary) + ".build.json"), Path(str(binary) + ".sources"))]
    if binary.suffix == ".exe":
        paths.append((binary.with_suffix(".build.json"), binary.with_suffix(".sources")))
    return paths


def _receipt(binary: Path, root: Path, entry: str) -> dict:
    if not binary.resolve().is_relative_to(root):
        raise ValueError("native tool must be repository-local")
    pairs = [pair for pair in _metadata_paths(binary) if pair[0].is_file()]
    if not pairs:
        raise ValueError("native build receipt is missing; no build was started")
    receipt_path, manifest_path = pairs[0]
    initial = {str(path): _fingerprint(path) for path in (binary, receipt_path, manifest_path)}
    data = _json(_read_bytes(receipt_path, MAX_RECEIPT_BYTES))
    if not isinstance(data, dict) or data.get("kind") != KIND or data.get("cache") not in {"miss", "hit", "installed-hit"}:
        raise ValueError("native build receipt kind/cache is invalid")
    inputs = data.get("inputs")
    if not isinstance(inputs, dict) or set(inputs) != INPUT_FIELDS:
        raise ValueError("native build receipt input fields are incomplete or unknown")
    if inputs["kind"] != KIND or inputs["entry"] != entry or type(inputs["fuel"]) is not int or inputs["fuel"] <= 0:
        raise ValueError("native build receipt names a different entry or invalid fuel")
    if inputs["platform"] != sys.platform or inputs["machine"] != sysconfig.get_platform():
        raise ValueError("native build receipt targets another platform")
    if inputs["environment"] != {name: os.environ.get(name, "") for name in ENVIRONMENT}:
        raise ValueError("native build receipt environment differs")
    if any(not isinstance(inputs[key], str) or not HASH_RE.fullmatch(inputs[key])
           for key in ("compiler_sha256", "cc_sha256")):
        raise ValueError("native producer hashes are invalid")
    if not isinstance(inputs["cc"], str) or not inputs["cc"]:
        raise ValueError("native C compiler identity is missing")
    if any(not isinstance(inputs[key], list) or any(not isinstance(x, str) for x in inputs[key])
           for key in ("cflags", "link_flags")):
        raise ValueError("native build flags are malformed")
    if data.get("key") != hash_json(inputs):
        raise ValueError("native build key does not match its inputs")
    sources = inputs["sources"]
    if (not isinstance(sources, dict) or not sources or len(sources) > MAX_SOURCE_FILES
            or entry not in sources or any(not isinstance(v, str) or not HASH_RE.fullmatch(v) for v in sources.values())):
        raise ValueError("native source inventory is malformed or empty")
    for name in sources:
        _source_path(root, name)
    initial.update({str(root / name): _fingerprint(root / name) for name in sources})
    manifest = _read_bytes(manifest_path, 1024 * 1024).decode("utf-8").splitlines()
    if len(manifest) != len(sources) or set(manifest) != set(sources):
        raise ValueError("native .sources manifest differs from the receipt")
    current_sources = _current_source_hashes(root, entry)
    if current_sources != sources:
        raise ValueError("native receipt source closure is incomplete or stale")
    if manifest != list(current_sources):
        raise ValueError("native .sources manifest order differs from the build owner's closure")
    digest = _digest(binary, 512 * 1024 * 1024, time.monotonic() + 20)
    if data.get("binary_sha256") != digest:
        raise ValueError("native binary hash differs from its receipt")
    if any(_fingerprint(Path(name)) != before for name, before in initial.items()):
        raise ValueError("native tool inputs changed during receipt verification")
    return {"receipt": str(receipt_path), "build_key": data["key"], "binary_sha256": digest,
            "source_count": len(sources), "acceptance": "receipt-input-identity-only",
            "_fingerprints": initial}


def _candidate(root: Path, name: str, explicit: Path | None) -> Path | None:
    if explicit is not None:
        return (root / explicit).resolve() if not explicit.is_absolute() else explicit.resolve()
    directories = []
    if os.environ.get("OURO_C_BUILD_DIR"):
        configured = Path(os.environ["OURO_C_BUILD_DIR"])
        directories.append(configured if configured.is_absolute() else root / configured)
    directories.extend(root / rel for rel in ("_build/c", "_build/native", "_build/native-analyze-candidate"))
    suffixes = (".exe", "") if os.name == "nt" else ("",)
    return next((directory / (name + suffix) for directory in directories
                 for suffix in suffixes if (directory / (name + suffix)).is_file()), None)


def discover_tools(root: Path, drive: Path | None = None, clippy: Path | None = None) -> dict:
    """Validate available native tools once; never install or build a missing one."""
    root = root.resolve()
    result = {}
    for engine, explicit in (("drive", drive), ("clippy", clippy)):
        path = _candidate(root, NAMES[engine], Path(explicit) if explicit is not None else None)
        state = {"status": "unavailable", "path": str(path) if path else None,
                 "entry": ENTRIES[engine], "error": "prebuilt native tool unavailable; no build was started"}
        if path is not None:
            try:
                checked = _receipt(path, root, ENTRIES[engine])
                if engine == "clippy":
                    sibling = path.with_name(NAMES["structural"] + (".exe" if path.suffix == ".exe" else ""))
                    companion = _receipt(sibling, root, ENTRIES["structural"])
                    checked["_fingerprints"].update(companion["_fingerprints"])
                    registry = root / "quality/clippy_grade_rules.json"
                    checked["_fingerprints"][str(registry)] = _fingerprint(registry)
                state.update(checked, status="available", error="")
            except (OSError, ValueError, TypeError, KeyError, RecursionError, SystemExit) as error:
                state.update(status="unavailable", error=str(error))
        result[engine] = state
    return result


def _unchanged(state: dict) -> bool:
    try:
        return bool(state.get("_fingerprints")) and all(
            _fingerprint(Path(name)) == before for name, before in state["_fingerprints"].items())
    except (OSError, ValueError):
        return False


def _relative(path: str, root: Path) -> str:
    candidate = Path(path)
    candidate = candidate if candidate.is_absolute() else root / candidate
    return candidate.resolve().relative_to(root).as_posix()


def _text(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _location(path: str, line: int, column: int, root: Path, relative: str, lines: list[str]) -> None:
    if _relative(path, root) != relative or type(line) is not int or not 1 <= line <= len(lines):
        raise ValueError("native finding location is outside the selected source")
    if type(column) is not int or not 1 <= column <= len(lines[line - 1].encode("utf-8")) + 1:
        raise ValueError("native finding column is outside its source line")


def _base_finding(code: str, relative: str, line: int, column: int, lines: list[str],
                  message: str, witness: str, hint: str, engine: str) -> dict:
    category = "logic" if "-REDUNDANT-" in code else "traversal"
    confidence = "HIGH CONFIDENCE"
    if code in {"OURO-PERF001", "OURO-PERF005", "OURO-PERF007"}:
        category, confidence = "recomputation", "PROFILE REQUIRED"
    return {"rule_id": code, "category": category, "file": relative, "line": line,
            "end_line": line, "column": column, "snippet": lines[line - 1][:4000],
            "snippet_truncated": len(lines[line - 1]) > 4000,
            "description": message, "evidence": [witness, REVIEW_LIMIT],
            "complexity_before": "The native rule identifies repeated work; a workload-specific cost model is required.",
            "complexity_after": "Review the proposed transformation before asserting an asymptotic change.",
            "applicability": ["Preserve canonical callee identity, type/value identity, effects, branch state, ownership and error order.",
                              "Registered semantic proof premises or advisory shape evidence remain owned by the native analyzer."],
            "potential_effect": "Unmeasured; no numerical speedup or bottleneck claim.",
            "suggestion": hint, "tests": ["Run the existing precision fixtures and focused value/effect regressions before editing."],
            "confidence": confidence, "provenance": [engine],
            "location_precision": "definition-anchor" if engine == "ouro-perf" else "native-point-or-definition-anchor",
            "review_only": True}


def _parse_drive(result: dict, root: Path, relative: str, lines: list[str]) -> list[dict]:
    output, errors = _text(result["stdout"]), _text(result["stderr"])
    banners = list(DRIVE_BANNER.finditer(output))
    if len(banners) != 1 or banners[0].end() != len(output):
        raise ValueError("missing, repeated or nonfinal analyzer completion banner")
    banner = banners[0]
    files, count, rejected = map(int, banner.groups())
    if files != 1 or rejected not in {0, 1} or result["returncode"] != int(bool(count or rejected)):
        raise ValueError("analyzer file/rejection/exit counts disagree")
    body, records = output[:banner.start()], []
    cursor = 0
    for match in DRIVE_RECORD.finditer(body):
        if match.start() != cursor:
            raise ValueError("unreported analyzer output")
        cursor = match.end()
        path, line, column, _severity, code, _rule, message, hint, witness = match.groups()
        line, column = int(line), int(column)
        _location(path, line, column, root, relative, lines)
        records.append(_base_finding(code, relative, line, column, lines, message, witness, hint, "ouro-perf"))
    if cursor != len(body) or count != len(records):
        raise ValueError("analyzer finding count or record grammar disagrees")
    if len({(f["rule_id"], f["line"], f["column"], f["evidence"][0]) for f in records}) != len(records):
        raise ValueError("analyzer returned duplicate records")
    if rejected:
        failure = DRIVE_REJECTION.fullmatch(errors)
        if failure is None or _relative(failure[1], root) != relative or count:
            raise ValueError("analyzer rejection is missing or malformed")
        raise ValueError("native compiler frontend rejected source: " + failure[2])
    if errors:
        raise ValueError("unexpected analyzer stderr: " + errors[:1024])
    return records


def _clippy_text(row: dict) -> str:
    head = (f"{row['path']}:{row['line']}:{row['column']}: {row['severity']}[{row['rule_id']}] "
            f"{row['family']}/{row['title']}: {row['message']}\n  fix: {row['fix']}\n")
    return head + (f"  witness: {row['witness']}\n" if row["witness"] else "")


def _parse_clippy(data: object, result: dict, root: Path, relative: str,
                  lines: list[str], report: Path) -> list[dict]:
    if not isinstance(data, dict) or data.get("kind") != "ouro.clippy-grade-firewall-report.v1":
        raise ValueError("invalid Clippy report kind")
    if data.get("profile") != "project" or data.get("warn_only") is not False or data.get("files_scanned") != 1:
        raise ValueError("Clippy report profile or scope does not match the request")
    source_root = data.get("source_root")
    if (data.get("scopes") != [relative] or not isinstance(source_root, str)
            or _relative(source_root, root) != "."):
        raise ValueError("Clippy report source roots differ from the request")
    if data.get("validation_issues") != []:
        raise ValueError("Clippy rule inventory validation failed")
    for key in ("diagnostics_blocking", "diagnostics_total", "family_count", "rule_count", "files_scanned"):
        if type(data.get(key)) is not int or data[key] < 0:
            raise ValueError("Clippy completion count is malformed")
    if not data["rule_count"] or not data["family_count"]:
        raise ValueError("Clippy completed without a rule inventory")
    if type(data.get("pass")) is not bool or not isinstance(data.get("findings"), list):
        raise ValueError("Clippy report findings/pass are malformed")
    rows = data["findings"]
    strings = ("family", "fix", "message", "path", "rule_id", "severity", "title", "witness")
    for row in rows:
        if not isinstance(row, dict) or any(not isinstance(row.get(key), str) for key in strings):
            raise ValueError("malformed Clippy finding")
        if "suppressed_by" not in row or (row["suppressed_by"] is not None and not isinstance(row["suppressed_by"], str)):
            raise ValueError("malformed Clippy suppression")
        _location(row["path"], row.get("line"), row.get("column"), root, relative, lines)
        if row["severity"] not in {"allow", "info", "warn", "deny", "fatal"}:
            raise ValueError("unknown Clippy severity")
        if row["severity"] == "fatal" or row["rule_id"] == "OURO-CLIPPY-FRONTEND-001":
            raise ValueError("native Clippy frontend incomplete: " + row["message"])
    visible = [row for row in rows if row["suppressed_by"] is None]
    blocking = sum(row["severity"] == "deny" for row in visible)
    if (data["diagnostics_total"] != len(visible) or data["diagnostics_blocking"] != blocking
            or data["pass"] != (blocking == 0) or result["returncode"] != int(blocking > 0)):
        raise ValueError("Clippy diagnostics/pass/exit counts disagree")
    status = "FAIL" if blocking else "PASS"
    banner = (f"CLIPPY_GRADE_FIREWALL: {status} profile=project files=1 blocking={blocking} "
              f"rules={data['rule_count']} report={report.relative_to(root).as_posix()}\n")
    if _text(result["stderr"]) or _text(result["stdout"]) != "".join(_clippy_text(row) for row in visible) + banner:
        raise ValueError("Clippy text report is incomplete or differs from its JSON")
    findings = []
    for row in visible:
        if row["severity"] in {"allow", "info"}:
            continue
        if not re.fullmatch(r"OURO-CLIPPY-(?:PERF|REDUNDANT)-[0-9]{3}", row["rule_id"]):
            continue
        findings.append(_base_finding(row["rule_id"], relative, row["line"], row["column"],
                                     lines, row["message"], row["witness"], row["fix"], "ouro-clippy"))
    return findings


def analyze_source(path: Path, root: Path, tool_state: dict, timeout_seconds: float = 20,
                   max_output_bytes: int = 2 * 1024 * 1024, memory_mib: int = 512) -> dict:
    """Analyze one source with each available, receipt-checked existing engine."""
    root = root.resolve()
    path = path if path.is_absolute() else root / path
    report = {"findings": [], "issues": [], "status": "ok", "engines": {}}
    try:
        relative = path.resolve().relative_to(root).as_posix()
        if path.is_symlink() or path.suffix != ".ouro":
            raise ValueError("expected a regular repository Ouro source")
        source = _read_bytes(path, MAX_CLIPPY_SOURCE_BYTES)
        lines = source.decode("utf-8").splitlines()
    except (OSError, UnicodeError, ValueError) as error:
        report.update(status="incomplete")
        report["issues"].append({"file": str(path), "phase": "ouro", "message": str(error)})
        return report
    env = {"OURO_ROOT": str(root), "OURO_REPRODUCIBLE": "1"}
    for engine in ("drive", "clippy"):
        state = tool_state.get(engine, {})
        try:
            if state.get("status") != "available":
                report["engines"][engine] = "unavailable"
                raise ValueError(state.get("error", "prebuilt native tool unavailable"))
            if not _unchanged(state):
                raise ValueError("native tool or source inputs changed after receipt verification")
            if engine == "drive" and len(source) > MAX_DRIVE_FILE_BYTES:
                raise ValueError(f"source exceeds the existing drive limit of {MAX_DRIVE_FILE_BYTES} bytes")
            arguments = [str(state["path"])]
            scratch = root / "_build/redundant-work"
            scratch.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="native-", dir=scratch) as directory:
                report_path = Path(directory) / "clippy.json"
                if engine == "drive":
                    arguments.extend(["--enable-redundant-work", "--include-fixtures", "--scope", relative])
                else:
                    arguments.extend(["--profile", "project", "--include-fixtures", "--scope", relative,
                                      "--source-root", ".", "--report", str(report_path),
                                      "--sarif", str(Path(directory) / "clippy.sarif")])
                result = run_bounded(arguments, root, timeout_seconds, max_output_bytes, memory_mib, env=env)
                if (result["status"] not in {"ok", "failed"} or result.get("output_truncated")
                        or result["returncode"] not in {0, 1}):
                    raise ValueError(f"native worker did not complete: {result['status']} exit={result['returncode']}")
                if not _unchanged(state) or _read_bytes(path, MAX_CLIPPY_SOURCE_BYTES) != source:
                    raise ValueError("source or native input identity changed during analysis")
                found = (_parse_drive(result, root, relative, lines) if engine == "drive"
                         else _parse_clippy(_json(_read_bytes(report_path, max_output_bytes)),
                                            result, root, relative, lines, report_path))
            report["findings"].extend(found)
            report["engines"][engine] = "ok"
        except (OSError, UnicodeError, ValueError, TypeError, KeyError, RecursionError) as error:
            report["engines"].setdefault(engine, "incomplete")
            report["issues"].append({"file": relative, "phase": f"ouro-{engine}", "message": str(error)})
    if any(status != "ok" for status in report["engines"].values()):
        report["status"] = ("unavailable" if all(status == "unavailable" for status in report["engines"].values())
                            else "incomplete")
    return report
