"""Reproduce a planned lint finding on one file using installed tools."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from ci_plan import scoped_commands
from ourosmith.limits import clean_env
from redundant_work_support import run_bounded
from repo_support import C_TOOLCHAIN_ENV_KEYS, decode_source_text, hash_json, read_json_object, sha256_file

ROOT = Path(__file__).resolve().parents[1]
GATE = "lint-changed-fast"
START = "CI_PREDICT_LINT_START "
ERROR = "CI_PREDICT_LINT_ERROR "
SPAWN_FAILED = "CI_PREDICT_LINT_SPAWN_FAILED"
HEADER = re.compile(r"(?P<path>.+):(?P<line>[1-9][0-9]{0,8}):(?P<column>[1-9][0-9]{0,8}): "
                    r"(?P<level>warning|warn|deny|forbid|info)\[(?P<code>OURO-[A-Z][A-Z0-9-]*[0-9])\] "
                    r"(?P<rule>[\w-]+/[\w-]+): (?P<message>.+)")


def _arguments(sources: list[str], pull_request: bool) -> list[str]:
    return scoped_commands([GATE], sources, [], pull_request=pull_request)[GATE]


def _native_path(directory: Path, name: str) -> Path:
    return directory / (name + ".exe" if os.name == "nt" else name)


def _verify_compiler(compiler: Path, cfg) -> str:
    import bootstrap_compiler as bootstrap
    import ouro_build as build
    from ci_gate import compiler_evidence_paths
    from ci_prepared_tools import build_path

    receipt = build_path(compiler.with_name("ouro1.bootstrap.json"))
    record = read_json_object(receipt)
    compiler_evidence_paths(ROOT, compiler, record)
    cc, location = build.locate_cc(cfg)
    program = Path(location or cc).resolve(strict=True)
    previous = record["selected"]
    if (program.is_relative_to(ROOT) or str(program) != previous["cc_executable"]
            or cc != previous["cc"] or sha256_file(program) != previous["cc_sha256"]):
        raise ValueError("the system C compiler differs from the installed bootstrap receipt")
    # The canonical input check queries CC for its version. Pin that program first.
    selected = bootstrap.current_inputs(ROOT, cfg, build)
    if not bootstrap.installed_current(compiler, receipt, selected) or record != read_json_object(receipt):
        raise ValueError("the installed compiler or its bootstrap evidence is stale")
    return record["binary_sha256"]


def _installed_lint(source: str, pull_request: bool) -> tuple[Path, str, str, str]:
    import native_tool_build as native
    import ouro_build as build
    from ci_prepared_tools import build_path, tool_request

    cfg = build.load_config(argparse.Namespace())
    directory = build_path(cfg.path("c_build_dir"))
    family = "none" if pull_request else "style"
    bundles = [(directory / "lint-families" / family, family), (directory, None)]
    available = [(path, mode) for path, mode in bundles if build_path(_native_path(path, "ouro-lint")).is_file()]
    if not available:
        raise ValueError(f"no installed lint bundle at {bundles[0][0]} or {directory}")
    compiler = build_path(directory / "ouro1")
    if os.name == "nt" and _native_path(directory, "ouro1").is_file():
        compiler = build_path(_native_path(directory, "ouro1"))
    compiler_digest = _verify_compiler(compiler, cfg)
    errors = []
    for path, mode in available:
        request = tool_request(native.LINT_ENTRY, path / "ouro-lint", compiler)
        executable = _native_path(path, "ouro-lint")
        try:
            # Bracket receipt verification and execution with the same input snapshot.
            inputs = lint_input_key(source, pull_request, executable)
            proof = native.verify_published_tool(request, lint_companions=mode)
            return executable, compiler_digest, proof["key"], inputs
        except (OSError, RuntimeError, ValueError) as error:
            errors.append(str(error))
    raise ValueError(" / ".join(errors))


def lint_input_key(source: str, pull_request: bool, executable: Path) -> str:
    from frontend_regen import capture_unit_inputs
    from selfhost_module_cache import quoted_import_targets

    def resolve(owner: str, spelling: str) -> str:
        if not spelling.isprintable() or "\\" in spelling or PureWindowsPath(spelling).anchor:
            raise ValueError(f"{owner}: expected a repository-relative import")
        candidate = (ROOT / owner).parent / spelling
        local = Path(os.path.normpath(candidate))
        if not local.is_relative_to(ROOT) or candidate.resolve(strict=True) != local:
            raise ValueError(f"{owner}: import is outside the checkout or through a link")
        return local.relative_to(ROOT).as_posix()

    def checked_bytes(path: Path) -> bytes:
        if not path.is_relative_to(ROOT) or path.resolve(strict=True) != path:
            raise ValueError(f"lint input must be a regular checkout path: {path}")
        return path.read_bytes()

    _, files = capture_unit_inputs([source], source_root=ROOT, read_source=checked_bytes,
                                   parse_bytes=lambda data, path: quoted_import_targets(decode_source_text(data),
                                                                                        path, resolve=resolve))
    inputs = {path: data.sha256 for path, data in files.items()}
    extra = [executable]
    if not pull_request:
        extra.extend((_native_path(executable.parent, "ouro-lint-style"), ROOT / "quality/diagnostics.json"))
    for path in extra:
        if path.resolve(strict=True) != path:
            raise ValueError(f"lint input path changed: {path}")
        inputs[path.relative_to(ROOT).as_posix()] = sha256_file(path)
    return hash_json(inputs)


def run_lint_file(source: str, pull_request: bool) -> int:
    from ci_gate import is_regular_repo_file, lint_changed_sources, valid_changed_path

    if (not valid_changed_path(source) or "\\" in source or not source.isprintable()
            or not is_regular_repo_file(source) or lint_changed_sources([source]) != [source]):
        raise ValueError("expected a selected production Ouro file under the repository root")
    executable, compiler, tool, inputs = _installed_lint(source, pull_request)
    argv = [str(executable), *_arguments([source], pull_request)[3:]]
    env = {**clean_env(), "OURO_ROOT": ROOT.as_posix()}
    if not pull_request:
        env["OURO_LINT_STYLE_EXE"] = str(_native_path(executable.parent, "ouro-lint-style"))
    print(START + json.dumps({"probe_argv": argv, "compiler_sha256": compiler,
                              "tool_key": tool, "input_key": inputs}), file=sys.stderr, flush=True)
    try:
        result = subprocess.run(argv, cwd=ROOT, env=env, check=False)
    except OSError:
        print(SPAWN_FAILED, file=sys.stderr)
        return 2
    if lint_input_key(source, pull_request, executable) != inputs:
        raise ValueError("the selected source, its imports or lint inputs changed during the probe")
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def _findings(stdout: str, source: str, style: bool) -> list[dict] | None:
    findings = []
    lines = iter(stdout.splitlines())
    witness = False
    for line in lines:
        if witness and line.startswith("  witness: "):
            witness = False
            continue
        match = HEADER.fullmatch(line)
        if match is None or match["path"] != source or not line.isprintable():
            return None
        finding = {**match.groupdict(), "line": int(match["line"]), "column": int(match["column"])}
        witness = match["level"] != "warning"
        if witness:
            fix = next(lines, "")
            if not style or not fix.startswith("  replacement: ") or not fix.isprintable():
                return None
            finding["replacement"] = fix.removeprefix("  replacement: ")
        findings.append(finding)
    return findings


def _verdict(capture: dict, source: str, pull_request: bool) -> dict:
    status, rc = capture["status"], capture["returncode"]
    stdout, stderr = capture["stdout"], capture["stderr"]
    first, _, tail = stderr.partition("\n")
    row = {"execution": "not_run", "evidence": "unknown", "result": "error",
           "probe_argv": [], "reason": status}
    if not first.startswith(START):
        if first.startswith(ERROR):
            row["reason"] = first.removeprefix(ERROR)
        elif status in {"ok", "failed"}:
            row["reason"] = "lint verification did not complete"
        return row
    try:
        metadata = json.loads(first.removeprefix(START))
        argv = metadata.get("probe_argv") if isinstance(metadata, dict) else None
        if (not isinstance(argv, list) or not argv or not isinstance(argv[0], str)
                or not Path(argv[0]).is_absolute()
                or argv[1:] != _arguments([source], pull_request)[3:]
                or not all(isinstance(metadata.get(key), str) and re.fullmatch("[0-9a-f]{64}", metadata[key])
                           for key in ("compiler_sha256", "tool_key", "input_key"))):
            raise ValueError("invalid probe metadata")
    except ValueError:
        return {**row, "reason": "invalid probe metadata"}
    row.update({key: metadata[key] for key in ("probe_argv", "compiler_sha256", "tool_key", "input_key")}, execution="ran")
    if capture["output_truncated"]:
        return {**row, "reason": "output-limit"}
    if status not in {"ok", "failed"}:
        return row
    if tail == SPAWN_FAILED + "\n" and rc == 2:
        return {**row, "execution": "not_run", "reason": "native lint could not be started"}
    if tail:
        return {**row, "reason": tail.removeprefix(ERROR).strip() if tail.startswith(ERROR) else "lint wrote to stderr"}
    if status == "ok" and rc == 0 and not stdout:
        return {**row, "result": "pass", "reason": "no findings in the selected file"}
    if status == "failed" and rc == 1:
        findings = _findings(stdout, source, style=not pull_request)
        if findings:
            return {**row, "result": "fail", "evidence": "reproduced",
                    "reason": "native lint reported diagnostics", "findings": findings}
    return {**row, "reason": f"unexpected native lint output or exit status {rc}"}


def probe_lint(command: list[str], source: str) -> dict:
    from ci_gate import valid_changed_path
    from ouro_build import ENV_MAP

    error = {"execution": "not_run", "result": "error", "evidence": "unknown", "probe_argv": []}
    if not isinstance(command, list) or not all(isinstance(arg, str) for arg in command) or "--" not in command:
        return {**error, "reason": "missing lint source list"}
    sources = command[command.index("--") + 1:]
    if (source not in sources or len(set(sources)) != len(sources) or
            any(not valid_changed_path(path) or not path.isprintable() or "\\" in path for path in sources)):
        return {**error, "reason": "invalid or unselected lint source"}
    pull_request = command == _arguments(sources, True)
    if not pull_request and command != _arguments(sources, False):
        return {**error, "reason": "command differs from the scoped lint gate"}
    worker = [sys.executable, "-B", str(Path(__file__).resolve()), "language" if pull_request else "style", source]
    env = {key: os.environ[key] for key in (*ENV_MAP.values(), *C_TOOLCHAIN_ENV_KEYS) if key in os.environ}
    with TemporaryDirectory(prefix="ouro-predict-") as directory:
        env.update(dict.fromkeys(("TMP", "TEMP", "TMPDIR"), directory))
        run = run_bounded(worker, ROOT, timeout_seconds=60, memory_mib=1024, max_output_bytes=256 * 1024, env=env)
    return _verdict(run, source, pull_request)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 3 or sys.argv[1] not in {"language", "style"}:
            raise ValueError("expected a lint family and source")
        status = run_lint_file(sys.argv[2], sys.argv[1] == "language")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, SystemExit) as exc:
        print(ERROR + " ".join(str(exc).splitlines())[:512], file=sys.stderr)
        status = 2
    raise SystemExit(status)
